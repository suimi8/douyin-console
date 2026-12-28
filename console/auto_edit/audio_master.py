# -*- coding: utf-8 -*-
"""母带级音频混音引擎（干声母版保留 + 人声侧链闪避 + EBU R128 响度标准化 + 2秒无损换 BGM）。"""
from __future__ import annotations

import logging
import os
import shutil
import subprocess
import uuid
from pathlib import Path
from typing import Any, Dict, Optional, Tuple, Union

from console.ffmpeg_utils import find_ffmpeg, probe_media

_log = logging.getLogger("console.auto_edit.audio_master")
_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0


def _run_ff(cmd: list[str], timeout_s: float) -> Tuple[int, str]:
    res = subprocess.run(
        cmd,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=max(10.0, float(timeout_s)),
        creationflags=_CREATE_NO_WINDOW,
        check=False,
    )
    return res.returncode, (res.stderr or "")[-400:]


def mix_bgm_with_sidechain_ducking(
    dry_video: Union[str, Path],
    bgm_path: Optional[Union[str, Path]],
    out_video: Union[str, Path],
    *,
    bgm_volume: float = 0.22,
    target_lufs: float = -16.0,
    timeout_s: float = 180.0,
) -> Dict[str, Any]:
    """基于干声母版 `dry_video` 做视频流无损直拷 + 人声侧链闪避混 BGM + EBU R128 响度标准化。"""
    src = Path(dry_video)
    dst = Path(out_video)
    if not src.is_file():
        return {"ok": False, "error": f"干声母版不存在: {src}"}
    dst.parent.mkdir(parents=True, exist_ok=True)
    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        shutil.copy2(src, dst)
        return {"ok": True, "mode": "copy_no_ffmpeg", "output_path": str(dst)}

    vol = max(0.02, min(0.85, float(bgm_volume)))
    lufs = max(-24.0, min(-10.0, float(target_lufs)))
    bgm = Path(bgm_path) if bgm_path else None
    has_bgm = bool(bgm and bgm.is_file())
    tmp = dst.with_name(f".{dst.stem}.{uuid.uuid4().hex[:6]}.tmp.mp4")

    try:
        if has_bgm:
            fc_duck = (
                f"[0:a]aformat=sample_rates=48000:channel_layouts=stereo,asplit=2[v_main][v_sc];"
                f"[1:a]aformat=sample_rates=48000:channel_layouts=stereo,volume={vol:.3f}[bgm_raw];"
                f"[bgm_raw][v_sc]sidechaincompress=threshold=0.025:ratio=6:attack=25:release=320[bgm_duck];"
                f"[v_main][bgm_duck]amix=inputs=2:duration=first:dropout_transition=2:normalize=0,"
                f"loudnorm=I={lufs:.1f}:TP=-1.5:LRA=11[aout]"
            )
            cmd = [
                ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
                "-i", str(src), "-stream_loop", "-1", "-i", str(bgm),
                "-filter_complex", fc_duck,
                "-map", "0:v:0", "-map", "[aout]",
                "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
                "-movflags", "+faststart", "-shortest", str(tmp),
            ]
            rc, err = _run_ff(cmd, timeout_s)
            mode = "sidechain_ducking_r128"
            if rc != 0 or not tmp.is_file():
                fc_fb = (
                    f"[0:a]aformat=sample_rates=48000:channel_layouts=stereo[v_main];"
                    f"[1:a]aformat=sample_rates=48000:channel_layouts=stereo,volume={vol:.3f}[bgm];"
                    f"[v_main][bgm]amix=inputs=2:duration=first:dropout_transition=2:normalize=0,"
                    f"loudnorm=I={lufs:.1f}:TP=-1.5:LRA=11[aout]"
                )
                cmd[cmd.index(fc_duck)] = fc_fb
                rc, err = _run_ff(cmd, timeout_s)
                mode = "amix_r128_fallback"
        else:
            cmd = [
                ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
                "-i", str(src),
                "-af", f"loudnorm=I={lufs:.1f}:TP=-1.5:LRA=11",
                "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
                "-movflags", "+faststart", str(tmp),
            ]
            rc, err = _run_ff(cmd, timeout_s)
            mode = "voice_only_r128"

        if rc != 0 or not tmp.is_file() or tmp.stat().st_size < 1024:
            shutil.copy2(src, dst)
            return {"ok": True, "mode": "copy_fallback", "warning": err, "output_path": str(dst)}
        os.replace(str(tmp), str(dst))
        info = probe_media(dst)
        return {"ok": True, "mode": mode, "output_path": str(dst), "duration_s": float(info.get("duration_s") or 0.0)}
    finally:
        if tmp.is_file():
            try:
                tmp.unlink()
            except OSError:
                pass


def swap_bgm_fast(
    dry_video: Union[str, Path],
    bgm_path: Optional[Union[str, Path]],
    out_video: Union[str, Path],
    *,
    bgm_volume: float = 0.22,
    target_lufs: float = -16.0,
) -> Dict[str, Any]:
    """2 秒极速无损替换 BGM（强制从 *_dry.mp4 干声母版重混，绝不叠播）。"""
    return mix_bgm_with_sidechain_ducking(
        dry_video, bgm_path, out_video, bgm_volume=bgm_volume, target_lufs=target_lufs, timeout_s=60.0
    )
