# -*- coding: utf-8 -*-
"""自动剪辑进程守护、磁盘水位预检、指纹幂等续跑与成品解码验真。"""
from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import shutil
import subprocess
import threading
from pathlib import Path
from typing import Any, List, Optional, Tuple, Union

from console.ffmpeg_utils import find_ffmpeg, find_ffprobe

_log = logging.getLogger("console.auto_edit.process_guard")
_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0

_JOB_LOCK = threading.Lock()
_JOB_HANDLE: Optional[int] = None
_JOB_INIT_DONE = False
_KERNEL32: Any = None


def _resolve_bin(bin_name: str, default_kind: str) -> str:
    b = str(bin_name or "").strip()
    if b and b not in ("ffmpeg", "ffprobe"):
        return b
    if default_kind == "ffmpeg":
        return find_ffmpeg() or b or "ffmpeg"
    return find_ffprobe() or b or "ffprobe"


def _init_kill_job() -> Optional[int]:
    global _JOB_INIT_DONE, _JOB_HANDLE, _KERNEL32
    if os.name != "nt":
        return None
    if _JOB_INIT_DONE:
        return _JOB_HANDLE
    with _JOB_LOCK:
        if _JOB_INIT_DONE:
            return _JOB_HANDLE
        _JOB_INIT_DONE = True
        try:
            import ctypes
            from ctypes import wintypes

            class _BASIC_LIMIT(ctypes.Structure):
                _fields_ = [
                    ("PerProcessUserTimeLimit", ctypes.c_int64),
                    ("PerJobUserTimeLimit", ctypes.c_int64),
                    ("LimitFlags", wintypes.DWORD),
                    ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t),
                    ("ActiveProcessLimit", wintypes.DWORD),
                    ("Affinity", ctypes.c_size_t),
                    ("PriorityClass", wintypes.DWORD),
                    ("SchedulingClass", wintypes.DWORD),
                ]

            class _IO_COUNTERS(ctypes.Structure):
                _fields_ = [
                    ("ReadOperationCount", ctypes.c_uint64),
                    ("WriteOperationCount", ctypes.c_uint64),
                    ("OtherOperationCount", ctypes.c_uint64),
                    ("ReadTransferCount", ctypes.c_uint64),
                    ("WriteTransferCount", ctypes.c_uint64),
                    ("OtherTransferCount", ctypes.c_uint64),
                ]

            class _EXTENDED_LIMIT(ctypes.Structure):
                _fields_ = [
                    ("BasicLimitInformation", _BASIC_LIMIT),
                    ("IoInfo", _IO_COUNTERS),
                    ("ProcessMemoryLimit", ctypes.c_size_t),
                    ("JobMemoryLimit", ctypes.c_size_t),
                    ("PeakProcessMemoryUsed", ctypes.c_size_t),
                    ("PeakJobMemoryUsed", ctypes.c_size_t),
                ]

            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
            k32.CreateJobObjectW.restype = wintypes.HANDLE
            k32.SetInformationJobObject.argtypes = [
                wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
            ]
            k32.SetInformationJobObject.restype = wintypes.BOOL
            k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
            k32.AssignProcessToJobObject.restype = wintypes.BOOL
            k32.CloseHandle.argtypes = [wintypes.HANDLE]
            k32.CloseHandle.restype = wintypes.BOOL

            job = k32.CreateJobObjectW(None, None)
            if not job:
                return None
            info = _EXTENDED_LIMIT()
            # JobObjectExtendedLimitInformation=9, JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE=0x2000
            info.BasicLimitInformation.LimitFlags = 0x2000
            if not k32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)):
                k32.CloseHandle(job)
                return None
            _KERNEL32 = k32
            _JOB_HANDLE = int(job)
        except Exception as exc:
            _log.debug("[process_guard] init Windows Job Object skipped: %s", exc)
            _JOB_HANDLE = None
        return _JOB_HANDLE


def attach_to_kill_job(proc: Any) -> Optional[int]:
    """将子进程挂载到 Windows KILL_ON_JOB_CLOSE Job Object；非 Windows 或失败静默返回 None。"""
    if os.name != "nt" or proc is None:
        return None
    job = _init_kill_job()
    if not job or _KERNEL32 is None:
        return None
    try:
        handle = getattr(proc, "_handle", None)
        if not handle:
            return None
        ok = bool(_KERNEL32.AssignProcessToJobObject(job, int(handle)))
        if not ok:
            return None
        return job
    except Exception as exc:
        _log.debug("[process_guard] attach_to_kill_job skipped: %s", exc)
        return None


def ensure_disk_headroom(target_path: Union[str, Path], min_mb: int = 512) -> float:
    """检查目标落盘路径所在磁盘剩余空间，低于 min_mb 时抛出 RuntimeError。"""
    p = Path(target_path).resolve()
    probe_dir = p if p.is_dir() else p.parent
    while not probe_dir.exists() and probe_dir.parent != probe_dir:
        probe_dir = probe_dir.parent
    usage = shutil.disk_usage(str(probe_dir))
    free_mb = usage.free / (1024.0 * 1024.0)
    if free_mb < float(min_mb):
        raise RuntimeError(
            f"磁盘可用空间不足：{probe_dir} 仅剩 {free_mb:.1f} MB，低于安全阈值 {min_mb} MB"
        )
    return round(free_mb, 2)


def safe_local_input_flags() -> List[str]:
    """仅限本地文件输入使用的 FFmpeg 协议白名单参数。"""
    return ["-protocol_whitelist", "file,pipe"]


def compute_segment_fingerprint(
    source_path: Union[str, Path],
    start_s: float,
    end_s: float,
    profile_sig: Any,
) -> str:
    """基于源文件元信息、起止时间与编码配置生成稳定 MP4 comment 指纹标签。"""
    src = Path(source_path)
    try:
        st = src.stat()
        size_part = str(st.st_size)
        mtime_part = str(st.st_mtime_ns)
        norm_path = str(src.resolve())
    except OSError:
        size_part = "0"
        mtime_part = "0"
        norm_path = str(src)
    sig_str = (
        profile_sig
        if isinstance(profile_sig, str)
        else json.dumps(profile_sig, sort_keys=True, ensure_ascii=False, default=str)
    )
    payload = f"{norm_path}|{size_part}|{mtime_part}|{float(start_s):.3f}|{float(end_s):.3f}|{sig_str}"
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    return f"autoedit-v1-{digest}"


def find_reusable_segment(
    out_path: Union[str, Path],
    expected_tag: str,
    ffprobe_bin: str = "ffprobe",
) -> Optional[Path]:
    """通过 ffprobe 读取 format.tags.comment，命中预期指纹且文件非空可读时返回该路径。"""
    tag = str(expected_tag or "").strip()
    if not tag:
        return None
    p = Path(out_path)
    try:
        if not p.is_file() or p.stat().st_size <= 0:
            return None
    except OSError:
        return None
    probe_exe = _resolve_bin(ffprobe_bin, "ffprobe")
    cmd = [
        probe_exe, "-v", "error",
        "-show_entries", "format_tags=comment",
        "-of", "json",
        str(p),
    ]
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
            creationflags=_CREATE_NO_WINDOW,
        )
        if proc.returncode != 0:
            return None
        data = json.loads(proc.stdout or "{}")
        tags = (data.get("format") or {}).get("tags") or {}
        if not isinstance(tags, dict):
            return None
        comment = ""
        for k, v in tags.items():
            if str(k).lower() == "comment":
                comment = str(v or "").strip()
                break
        if comment == tag:
            return p
    except Exception as exc:
        _log.debug("[process_guard] find_reusable_segment failed for %s: %s", p, exc)
    return None


def verify_rendered_mp4(
    mp4_path: Union[str, Path],
    ffmpeg_bin: str = "ffmpeg",
    ffprobe_bin: str = "ffprobe",
    timeout_s: float = 45.0,
) -> Tuple[bool, str]:
    """双阶段验真成品 MP4：先 ffprobe 校验有效视频流与正时长，再 ffmpeg -xerror 完整解码校验。"""
    p = Path(mp4_path)
    try:
        if not p.is_file() or p.stat().st_size <= 0:
            return False, "file_missing_or_empty"
    except OSError as exc:
        return False, f"stat_error: {exc}"

    probe_exe = _resolve_bin(ffprobe_bin, "ffprobe")
    probe_cmd = [
        probe_exe, "-v", "error",
        "-show_entries", "format=duration:stream=codec_type,width,height,duration",
        "-of", "json",
        str(p),
    ]
    try:
        pr = subprocess.run(
            probe_cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=min(15.0, float(timeout_s)), creationflags=_CREATE_NO_WINDOW,
        )
        if pr.returncode != 0:
            return False, f"ffprobe_failed(rc={pr.returncode}): {(pr.stderr or '').strip()[:200]}"
        info = json.loads(pr.stdout or "{}")
        streams = info.get("streams") or []
        v_streams = [s for s in streams if isinstance(s, dict) and s.get("codec_type") == "video"]
        if not v_streams:
            return False, "no_video_stream"
        dur_raw = (info.get("format") or {}).get("duration") or v_streams[0].get("duration")
        dur = float(dur_raw or 0.0)
        if not math.isfinite(dur) or dur <= 0.0:
            return False, f"invalid_duration({dur_raw})"
    except Exception as exc:
        return False, f"ffprobe_error: {exc}"

    ff_exe = _resolve_bin(ffmpeg_bin, "ffmpeg")
    dec_cmd = [
        ff_exe, "-v", "error", "-xerror",
        "-i", str(p),
        "-map", "0:V:0", "-map", "0:a:0?",
        "-f", "null", "-",
    ]
    try:
        dr = subprocess.run(
            dec_cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=float(timeout_s), creationflags=_CREATE_NO_WINDOW,
        )
        if dr.returncode != 0:
            return False, f"decode_failed(rc={dr.returncode}): {(dr.stderr or '').strip()[:240]}"
        return True, "ok"
    except subprocess.TimeoutExpired:
        return False, f"decode_timeout({timeout_s}s)"
    except Exception as exc:
        return False, f"decode_error: {exc}"


def detect_leading_picture_gap(
    video_path: Union[str, Path],
    start_s: float,
    ffprobe_bin: str = "ffprobe",
    gap_threshold_s: float = 0.25,
) -> Optional[float]:
    """探测切点附近视频首帧 PTS；若首帧晚于 start_s + gap_threshold_s 则返回建议顺延秒数。"""
    p = Path(video_path)
    if not p.is_file():
        return None
    s0 = max(0.0, float(start_s))
    probe_exe = _resolve_bin(ffprobe_bin, "ffprobe")
    cmd = [
        probe_exe, "-v", "error",
        "-select_streams", "v:0",
        "-show_entries", "packet=pts_time,dts_time",
        "-read_intervals", f"{s0:.3f}%+3",
        "-of", "json",
        str(p),
    ]
    try:
        proc = subprocess.run(
            cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=10.0, creationflags=_CREATE_NO_WINDOW,
        )
        if proc.returncode != 0:
            return None
        data = json.loads(proc.stdout or "{}")
        packets = data.get("packets") or []
        pts_list: List[float] = []
        for pkt in packets:
            if not isinstance(pkt, dict):
                continue
            raw_t = pkt.get("pts_time") if pkt.get("pts_time") not in (None, "", "N/A") else pkt.get("dts_time")
            try:
                val = float(raw_t)
            except (TypeError, ValueError):
                continue
            if math.isfinite(val) and val >= s0 - 0.05:
                pts_list.append(val)
        if not pts_list:
            return None
        first_pts = min(pts_list)
        if first_pts > s0 + float(gap_threshold_s):
            return round(first_pts, 3)
    except Exception as exc:
        _log.debug("[process_guard] detect_leading_picture_gap skipped: %s", exc)
    return None


__all__ = [
    "attach_to_kill_job",
    "ensure_disk_headroom",
    "safe_local_input_flags",
    "compute_segment_fingerprint",
    "find_reusable_segment",
    "verify_rendered_mp4",
    "detect_leading_picture_gap",
]
