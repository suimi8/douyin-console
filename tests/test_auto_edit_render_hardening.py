# -*- coding: utf-8 -*-
"""自动剪辑渲染加固与进程守护单元测试（离线快速回归）。"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from collections import namedtuple
from pathlib import Path
from unittest.mock import patch

import pytest

from console.auto_edit import process_guard as pg
from console.auto_edit import renderer as renderer_mod

_DiskUsage = namedtuple("usage", ["total", "used", "free"])


def test_ensure_disk_headroom_ok_and_low(tmp_path: Path):
    nested = tmp_path / "nonexistent" / "sub" / "out.mp4"
    with patch("console.auto_edit.process_guard.shutil.disk_usage", return_value=_DiskUsage(10**11, 10**10, 2 * 1024**3)):
        free_mb = pg.ensure_disk_headroom(nested, min_mb=512)
        assert free_mb >= 2000.0

    with patch("console.auto_edit.process_guard.shutil.disk_usage", return_value=_DiskUsage(10**11, 10**11 - 100 * 1024**2, 100 * 1024**2)):
        with pytest.raises(RuntimeError, match="磁盘可用空间不足"):
            pg.ensure_disk_headroom(nested, min_mb=512)


def test_safe_local_input_flags_returns_fresh_whitelist():
    f1 = pg.safe_local_input_flags()
    assert f1 == ["-protocol_whitelist", "file,pipe"]
    f1.append("mutated")
    assert pg.safe_local_input_flags() == ["-protocol_whitelist", "file,pipe"]


def test_fingerprint_and_reusable_segment_hit_and_miss(tmp_path: Path):
    src = tmp_path / "src.mp4"
    src.write_bytes(b"fake-video-bytes")
    fp1 = pg.compute_segment_fingerprint(src, 1.0, 5.5, "1080x1920@30|blur_bg")
    fp2 = pg.compute_segment_fingerprint(src, 1.0, 5.5, "1080x1920@30|blur_bg")
    fp3 = pg.compute_segment_fingerprint(src, 1.5, 5.5, "1080x1920@30|blur_bg")
    assert fp1 == fp2
    assert fp1 != fp3
    assert fp1.startswith("autoedit-v1-") and len(fp1) == len("autoedit-v1-") + 64

    out_seg = tmp_path / "norm_000.mov"
    assert pg.find_reusable_segment(out_seg, fp1) is None  # missing
    out_seg.write_bytes(b"")
    assert pg.find_reusable_segment(out_seg, fp1) is None  # empty
    out_seg.write_bytes(b"non-empty-mov")

    class _FakeRun:
        def __init__(self, rc: int, comment: str):
            self.returncode = rc
            self.stdout = json.dumps({"format": {"tags": {"comment": comment}}})
            self.stderr = ""

    with patch("console.auto_edit.process_guard.subprocess.run", return_value=_FakeRun(0, fp1)):
        assert pg.find_reusable_segment(out_seg, fp1, ffprobe_bin="ffprobe-test") == out_seg

    with patch("console.auto_edit.process_guard.subprocess.run", return_value=_FakeRun(0, fp3)):
        assert pg.find_reusable_segment(out_seg, fp1, ffprobe_bin="ffprobe-test") is None


def test_attach_to_kill_job_safe_calls():
    assert pg.attach_to_kill_job(None) is None
    assert pg.attach_to_kill_job(object()) is None

    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(0.2)"])
    try:
        res = pg.attach_to_kill_job(proc)
        assert res is None or isinstance(res, int)
    finally:
        proc.wait(timeout=5)

    with patch("console.auto_edit.process_guard.os.name", "posix"):
        assert pg.attach_to_kill_job(proc) is None


def test_verify_rendered_mp4_success_and_failure_branches(tmp_path: Path):
    mp4 = tmp_path / "out.mp4"
    ok, reason = pg.verify_rendered_mp4(mp4)
    assert not ok and reason == "file_missing_or_empty"

    mp4.write_bytes(b"fake-mp4-data")

    class _Proc:
        def __init__(self, rc: int, stdout: str = "", stderr: str = ""):
            self.returncode = rc
            self.stdout = stdout
            self.stderr = stderr

    good_probe = json.dumps({"format": {"duration": "4.2"}, "streams": [{"codec_type": "video", "width": 720, "height": 1280}]})
    no_vid_probe = json.dumps({"format": {"duration": "4.2"}, "streams": [{"codec_type": "audio"}]})

    with patch("console.auto_edit.process_guard.subprocess.run", side_effect=[_Proc(0, good_probe), _Proc(0)]) as m_run:
        ok, reason = pg.verify_rendered_mp4(mp4, ffmpeg_bin="ff-test", ffprobe_bin="fp-test")
        assert ok and reason == "ok"
        dec_cmd = m_run.call_args_list[1].args[0]
        assert "-xerror" in dec_cmd and "-map" in dec_cmd and "0:V:0" in dec_cmd and "0:a:0?" in dec_cmd

    with patch("console.auto_edit.process_guard.subprocess.run", return_value=_Proc(0, no_vid_probe)):
        ok, reason = pg.verify_rendered_mp4(mp4, ffmpeg_bin="ff-test", ffprobe_bin="fp-test")
        assert not ok and reason == "no_video_stream"

    with patch("console.auto_edit.process_guard.subprocess.run", side_effect=[_Proc(0, good_probe), _Proc(1, stderr="corrupt nal unit")]):
        ok, reason = pg.verify_rendered_mp4(mp4, ffmpeg_bin="ff-test", ffprobe_bin="fp-test")
        assert not ok and "decode_failed" in reason


def test_detect_leading_picture_gap_shift_and_normal(tmp_path: Path):
    vid = tmp_path / "rec.mp4"
    vid.write_bytes(b"rec")

    class _Proc:
        def __init__(self, packets):
            self.returncode = 0
            self.stdout = json.dumps({"packets": packets})
            self.stderr = ""

    # 有明显开头缺帧（前置关键帧 9.0 + 切点后首帧 10.65 > 10.0 + 0.25）
    late_pkts = [{"pts_time": "9.000"}, {"pts_time": "10.650"}, {"pts_time": "10.690"}]
    with patch("console.auto_edit.process_guard.subprocess.run", return_value=_Proc(late_pkts)):
        shifted = pg.detect_leading_picture_gap(vid, 10.0, ffprobe_bin="fp-test", gap_threshold_s=0.25)
        assert shifted == 10.65

    # 正常视频首帧在阈值内 -> 不顺延
    norm_pkts = [{"pts_time": "9.980"}, {"pts_time": "10.020"}, {"pts_time": "10.060"}]
    with patch("console.auto_edit.process_guard.subprocess.run", return_value=_Proc(norm_pkts)):
        assert pg.detect_leading_picture_gap(vid, 10.0, ffprobe_bin="fp-test", gap_threshold_s=0.25) is None


def test_renderer_nvenc_verify_fail_falls_back_to_libx264(tmp_path: Path):
    src = tmp_path / "clip.mp4"
    src.write_bytes(b"src-bytes")
    out = tmp_path / "final.mp4"
    edl = {"clips": [{"source": str(src), "trim_start": 0.0, "trim_end": 3.0}], "engine": "ffmpeg"}

    captured_cmds = []

    def _fake_ffmpeg(cmd, cwd=None, **_kw):
        captured_cmds.append(list(cmd))
        target = Path(cmd[-1])
        if not target.is_absolute() and cwd:
            target = Path(cwd) / target
        target.write_bytes(b"rendered-bytes")
        return 0, ""

    fake_probe = {"ok": True, "duration_s": 3.0, "width": 720, "height": 1280, "has_video": True, "has_audio": True, "size_bytes": 14}
    verify_results = iter([(False, "decode_failed(rc=1): nvenc corrupt"), (True, "ok")])

    with (
        patch.object(renderer_mod, "ensure_disk_headroom", return_value=4096.0) as m_disk,
        patch.object(renderer_mod, "probe_media", return_value=fake_probe),
        patch.object(renderer_mod, "detect_leading_picture_gap", return_value=None),
        patch.object(renderer_mod, "find_reusable_segment", return_value=None),
        patch.object(renderer_mod, "detect_video_encoders", return_value={"preferred": "h264_nvenc"}),
        patch.object(renderer_mod, "run_ffmpeg_with_progress", side_effect=_fake_ffmpeg),
        patch.object(renderer_mod, "verify_rendered_mp4", side_effect=lambda *_a, **_k: next(verify_results)),
    ):
        res = renderer_mod.render_edl_project(edl, out, work_dir=tmp_path, quality="proxy")

    assert m_disk.called
    assert res["ok"] and res["encoder"] == "libx264" and res["fallback_used"] is True
    assert out.is_file()
    # 第 1 条命令为片段归一化（48kHz PCM + 安全输入白名单 + 指纹）
    norm_cmd = captured_cmds[0]
    assert "-protocol_whitelist" in norm_cmd and "pcm_s16le" in norm_cmd and "48000" in norm_cmd
    # 第 2 条为 nvenc（验真失败），第 3 条为 libx264 回退（带 comment 指纹与 48000 采样率）
    assert len(captured_cmds) == 3
    assert "h264_nvenc" in captured_cmds[1]
    assert "libx264" in captured_cmds[2]
    assert "-metadata" in captured_cmds[2]
    meta_val = captured_cmds[2][captured_cmds[2].index("-metadata") + 1]
    assert meta_val.startswith("comment=autoedit-v1-")
