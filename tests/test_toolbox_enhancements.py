# -*- coding: utf-8 -*-
"""全方位工程增强项的零外网离线回归测试。"""
from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest

from console.atomic_io import atomic_write_json
from console.auto_edit import clip_guard
from console.browser_evidence import BatchAuditJournal, DOUYIN_EVIDENCE_JS, UNIQUE_INPUT_JS
from console.events import CursorError, EventBus
from console.live_stream_quality import (
    StreamCandidate,
    collect_stream_candidates,
    parse_ffprobe_measurement,
    probe_stream_url,
    select_best_stream,
    validate_live_stream_url,
)
from console.media_preflight import estimate_compression_size


def test_live_stream_ssrf_and_cdn_whitelist():
    good = "https://pull.douyincdn.com/live/stream.flv?sign=secret123"
    assert validate_live_stream_url(good, enforce_cdn_whitelist=True) == good

    bad_urls = [
        "file:///etc/passwd",
        "https://127.0.0.1/live.flv",
        "https://192.168.1.5/live.flv",
        "https://localhost/live.flv",
        "https://douyincdn.com.evil.tld/live.flv",
        "https://user:pass@pull.douyincdn.com/live.flv",
        "https://pull.douyincdn.com:8888/live.flv",
        "https://pull.douyincdn.com/live.flv\r\nX-Injected: 1",
    ]
    for u in bad_urls:
        with pytest.raises(RuntimeError):
            validate_live_stream_url(u, enforce_cdn_whitelist=True)


def test_collect_candidates_and_redact_repr():
    sdk_json = json.dumps({
        "data": {
            "uhd_4K": {
                "main": {"hls": "https://pull.douyinliving.com/live/4k.m3u8?auth=tok"},
                "backup": [{"flv": "https://pull.douyincdn.com/live/4k_bak.flv?auth=tok"}],
            }
        }
    })
    su = {
        "flv_pull_url": {"HD1": "https://pull.douyincdn.com/live/hd.flv?sig=abc"},
        "live_core_sdk_data": {"pull_data": {"stream_data": sdk_json}},
    }
    cands = collect_stream_candidates(su, enforce_cdn_whitelist=True)
    assert len(cands) == 3
    assert cands[0].quality == "4K" and not cands[0].backup
    assert "sig=abc" not in repr(cands)
    assert "auth=tok" not in repr(cands)


def test_ffprobe_measurement_prefers_fps_and_binds_hls_audio():
    audio = {"index": 1, "codec_type": "audio"}
    slow_hi_bps = {"streams": [{"index": 0, "codec_type": "video", "width": 1080, "height": 1920, "avg_frame_rate": "22/1", "bit_rate": "6000000"}, audio]}
    fast_lo_bps = {"streams": [{"index": 0, "codec_type": "video", "width": 1080, "height": 1920, "avg_frame_rate": "30000/1001", "bit_rate": "2200000"}, audio]}
    bad_tb = {"streams": [{"index": 0, "codec_type": "video", "width": 1080, "height": 1920, "avg_frame_rate": "1000/1", "bit_rate": "9000000"}, audio]}

    m_slow = parse_ffprobe_measurement(slow_hi_bps)
    m_fast = parse_ffprobe_measurement(fast_lo_bps)
    m_bad = parse_ffprobe_measurement(bad_tb)
    assert m_fast and m_slow and m_bad
    assert m_fast.score() > m_slow.score()
    assert m_fast.score() > m_bad.score()

    hls_multi = {
        "streams": [
            {"index": 0, "codec_type": "video", "width": 720, "height": 1280, "avg_frame_rate": "30/1", "bit_rate": "2000000"},
            {"index": 1, "codec_type": "audio"},
            {"index": 2, "codec_type": "video", "width": 720, "height": 1280, "avg_frame_rate": "60/1", "bit_rate": "5000000"},
        ],
        "programs": [
            {"streams": [{"index": 0}, {"index": 1}]},
            {"streams": [{"index": 2}]},
        ],
    }
    m_hls = parse_ffprobe_measurement(hls_multi, is_hls=True)
    assert m_hls and m_hls.has_audio and m_hls.video_index == 0 and m_hls.audio_index == 1


def test_probe_stream_url_sanitizes_env_and_protocol_whitelist():
    cand = StreamCandidate("https://pull.douyincdn.com/live/ok.flv", "flv", "HD1")
    fake_out = json.dumps({"streams": [{"index": 0, "codec_type": "video", "width": 720, "height": 1280, "avg_frame_rate": "30/1"}]}).encode()

    class _FakeCompleted:
        returncode = 0
        stdout = fake_out

    with patch("console.live_stream_quality.subprocess.run", return_value=_FakeCompleted()) as m_run:
        best, meas = select_best_stream([cand], ffprobe_bin="ffprobe-test")
    assert best == cand and meas is not None and meas.width == 720
    cmd = m_run.call_args.args[0]
    wl = cmd[cmd.index("-protocol_whitelist") + 1]
    assert "file" not in wl.split(",")
    assert "COOKIE" not in str(m_run.call_args.kwargs.get("env") or "").upper()


def test_clip_guard_think_strip_privacy_block_and_grounding():
    parsed = clip_guard.strip_thinking_and_parse_json("<think>分析中...</think>\n```json\n{\"segments\": []}\n```")
    assert parsed == {"segments": []}

    transcript = [
        {"start": 0.0, "end": 3.0, "text": "这款夹克面料非常扎实"},
        {"start": 3.2, "end": 6.0, "text": "它的内里做了防风处理。"},
        {"start": 6.5, "end": 9.0, "text": "加我手机号13812345678私下聊"},
        {"start": 9.5, "end": 12.0, "text": "正常讲解最后一段。"},
    ]
    blocked = clip_guard.build_blocked_spans(transcript, hard_exclude_keywords=("违规词",))
    assert len(blocked) == 1 and blocked[0] == (6.5, 9.0)

    safe_rows = clip_guard.filter_transcript_for_llm(transcript, blocked)
    assert [r["idx"] for r in safe_rows] == [1, 2, 4]

    grounded = clip_guard.ground_and_filter_segments(
        [
            {"start_idx": 1, "end_idx": 1, "reason": "面料讲解"},  # 应自动补齐第 2 句承接话术
            {"start_idx": 2, "end_idx": 4, "reason": "跨越隐私号"},  # 跨越 blocked 应被拒
        ],
        transcript,
        blocked,
    )
    assert len(grounded) == 1
    assert grounded[0]["start"] == 0.0 and grounded[0]["end"] == 6.0


def test_atomic_io_journal_events_cursor_and_media_estimate(tmp_path: Path):
    p = atomic_write_json(tmp_path / "state.json", {"ok": True})
    assert json.loads(p.read_text(encoding="utf-8"))["ok"] is True

    journal = BatchAuditJournal(tmp_path / "journal.json", max_history=2)
    assert "ready" in DOUYIN_EVIDENCE_JS and "HTMLInputElement.prototype" in UNIQUE_INPUT_JS
    for i in range(4):
        journal.begin("owner1", [f"item-{i}"])
        assert journal.record_attempt(f"item-{i}") == 1
        journal.record_outcome(f"item-{i}", status="done", stage="submit", message="ok")
        journal.finish()
    data = journal.load()
    assert len(data["run_history"]) == 2

    bus = EventBus(maxlen=3, record_unwatched=True)
    for i in range(5):
        bus.publish("task.state", {"i": i})
    snap = bus.snapshot(cursor=3)
    assert snap["cursor"] == 5 and [e["sequence"] for e in snap["events"]] == [4, 5]
    with pytest.raises(CursorError) as e_exp:
        bus.snapshot(cursor=1)
    assert e_exp.value.code == "cursor_expired"
    with pytest.raises(CursorError) as e_fut:
        bus.snapshot(cursor=99)
    assert e_fut.value.code == "cursor_future"

    img = tmp_path / "sample.png"
    img.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 40000)
    est = estimate_compression_size(str(img))
    assert est["ok"] is True and est["media_type"] == "image" and est["estimated_bytes"] < est["original_bytes"]


def test_conftest_production_data_redline():
    import conftest

    repo_root = Path(__file__).resolve().parent.parent
    prod_db = repo_root / "console" / "data" / "console.db"
    with pytest.raises(RuntimeError):
        conftest.assert_not_production_data_path(str(prod_db))
    with pytest.raises(RuntimeError):
        conftest.assert_not_production_data_path(f"\\\\?\\{prod_db}")
    with pytest.raises(RuntimeError):
        conftest.assert_not_production_data_path(str(repo_root / "console" / "PROGRA~1" / "console.db"))


def test_ass_keyword_emphasis_and_motion_frame(tmp_path: Path):
    from console.auto_edit.ass_builder import generate_ass_file
    from console.auto_edit.motion_studio import MOTION_THEMES, _fallback_motion_script, _render_scene_frame

    ass_out = tmp_path / "kw.ass"
    generate_ass_file(
        [
            {"start": 0.0, "end": 2.5, "text": "效率提升三倍但容易理解反了", "emphasis": ["三倍"], "red_words": ["理解反了"]},
            {"start": 2.0, "end": 4.0, "text": "第二句自动截断不重叠"},
        ],
        ass_out,
    )
    txt = ass_out.read_text(encoding="utf-8-sig")
    assert r"\fscx118\fscy118}三" in txt
    assert r"\fscx122\fscy122}理" in txt

    script = _fallback_motion_script("AI 动效工厂测试", "douyin", "dark_yellow")
    assert len(script["scenes"]) >= 4
    cov = _render_scene_frame(
        script["scenes"][0], theme=MOTION_THEMES["dark_yellow"],
        scene_idx=0, total_scenes=4, out_png=tmp_path / "cover.jpg", is_cover=True,
    )
    assert cov.is_file() and cov.stat().st_size > 8000
