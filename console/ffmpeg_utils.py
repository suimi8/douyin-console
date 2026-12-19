# -*- coding: utf-8 -*-
"""全仓统一 FFmpeg / FFprobe / GPU 编码器探活 / CUDA DLL 注册 / 进度执行基座。

设计要点
--------
* **成对发现 FFmpeg & FFprobe**：优先 ``DY_FFMPEG`` / ``DY_FFPROBE`` 环境变量，
  其次优先选择 ``PATH`` 上成对完整（同目录同时存在 ``ffmpeg`` 与 ``ffprobe``）的目录，
  最后兼容项目内置 ``tools/ffmpeg/bin/ffmpeg(.exe)`` 并自动从 ``PATH`` 补齐 ``ffprobe``。
* **标准化媒体探测** (``probe_media``)：安全解析视频/音频流元数据，正确处理
  ``side_data_list`` 与 ``tags.rotate`` 的 90°/270° 旋转宽高互换，永不抛未捕获异常。
* **真实黑屏编码器探活** (``detect_video_encoders``)：真实跑 3 帧 256×256 黑屏编码
  实测 ``h264_nvenc`` / ``h264_qsv`` / ``h264_amf`` / ``libx264`` 并进程内缓存结果。
* **Windows 孤儿进程防护**：复用 ``JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`` 语义，主进程
  意外崩溃或退出时自动销毁所有关联 FFmpeg 子进程。
* **流式进度执行** (``run_ffmpeg_with_progress``)：后台线程异步排空 ``stderr`` 防死锁，
  独立 watchdog 线程实时响应 ``cancel_event`` 与 ``timeout_s``（先优雅 ``terminate()``，
  2s 后强杀 ``kill()``）。
"""
from __future__ import annotations

import json
import logging
import math
import os
import shutil
import site
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple, Union

_log = logging.getLogger("console.ffmpeg_utils")

REPO_ROOT = Path(__file__).resolve().parent.parent
_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0

_ENCODER_PRIORITY: Tuple[str, ...] = (
    "h264_nvenc",
    "h264_qsv",
    "h264_amf",
    "libx264",
)

# ------------------------------------------------------------------ 进程内缓存与状态
_ENCODER_CACHE_LOCK = threading.Lock()
_ENCODER_CACHE: Optional[Dict[str, Any]] = None

_CUDA_DLL_LOCK = threading.Lock()
_CUDA_DLL_HANDLES: List[Any] = []
_CUDA_DLL_PATHS: List[str] = []

_WIN_JOB_LOCK = threading.Lock()
_WIN_JOB_INIT_DONE = False
_WIN_JOB_HANDLE: Optional[int] = None
_WIN_KERNEL32: Any = None


# ------------------------------------------------------------------ Windows Job Object
def _ensure_windows_job() -> Optional[int]:
    """懒初始化带有 JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE 的 Windows Job Object。"""
    global _WIN_JOB_INIT_DONE, _WIN_JOB_HANDLE, _WIN_KERNEL32
    if os.name != "nt":
        return None
    if _WIN_JOB_INIT_DONE:
        return _WIN_JOB_HANDLE
    with _WIN_JOB_LOCK:
        if _WIN_JOB_INIT_DONE:
            return _WIN_JOB_HANDLE
        _WIN_JOB_INIT_DONE = True
        try:
            import ctypes
            from ctypes import wintypes

            class _JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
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

            class _JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
                _fields_ = [
                    ("BasicLimitInformation", _JOBOBJECT_BASIC_LIMIT_INFORMATION),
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
                wintypes.HANDLE,
                ctypes.c_int,
                ctypes.c_void_p,
                wintypes.DWORD,
            ]
            k32.SetInformationJobObject.restype = wintypes.BOOL
            k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
            k32.AssignProcessToJobObject.restype = wintypes.BOOL
            k32.CloseHandle.argtypes = [wintypes.HANDLE]
            k32.CloseHandle.restype = wintypes.BOOL

            job = k32.CreateJobObjectW(None, None)
            if not job:
                return None
            info = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
            # JobObjectExtendedLimitInformation = 9, JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
            info.BasicLimitInformation.LimitFlags = 0x2000
            if not k32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)):
                k32.CloseHandle(job)
                return None
            _WIN_KERNEL32 = k32
            _WIN_JOB_HANDLE = int(job)
        except Exception as exc:
            _log.debug("[ffmpeg-job] init Windows Job Object skipped: %s", exc)
            _WIN_JOB_HANDLE = None
        return _WIN_JOB_HANDLE


def assign_proc_to_windows_job(proc: subprocess.Popen) -> bool:
    """将子进程绑定到 KILL_ON_JOB_CLOSE Job Object，防主进程退出残留孤儿 FFmpeg。"""
    if os.name != "nt":
        return False
    job = _ensure_windows_job()
    if not job or _WIN_KERNEL32 is None:
        return False
    try:
        handle = getattr(proc, "_handle", None)
        if not handle:
            return False
        ok = bool(_WIN_KERNEL32.AssignProcessToJobObject(job, int(handle)))
        if not ok:
            import ctypes
            err_code = ctypes.get_last_error()
            _log.debug(
                "[ffmpeg-job] AssignProcessToJobObject returned 0 (pid=%s, err=%s)",
                proc.pid,
                err_code,
            )
        return ok
    except Exception as exc:
        _log.debug("[ffmpeg-job] AssignProcessToJobObject ignored (pid=%s): %s", proc.pid, exc)
        return False


# ------------------------------------------------------------------ 二进制发现
def _exe_name(base: str) -> str:
    return f"{base}.exe" if os.name == "nt" else base


def _find_in_tools(base: str) -> Optional[str]:
    exe = _exe_name(base)
    direct = REPO_ROOT / "tools" / "ffmpeg" / "bin" / exe
    if direct.is_file():
        return str(direct)
    for root in (REPO_ROOT / "tools" / "ffmpeg", REPO_ROOT / "tools"):
        if not root.is_dir():
            continue
        try:
            for cand in root.rglob(exe):
                if cand.is_file():
                    return str(cand)
        except OSError:
            continue
    return None


def find_ffmpeg() -> Optional[str]:
    """定位 FFmpeg 可执行文件。

    优先级：
    1. ``DY_FFMPEG`` 环境变量；
    2. ``PATH`` 上成对完整的目录（同目录同时存在 ``ffmpeg`` 与 ``ffprobe``）；
    3. 项目目录 ``tools/ffmpeg/bin/ffmpeg(.exe)``；
    4. ``PATH`` 单独命中的 ``ffmpeg`` 或 Linux 常见系统路径。
    """
    env = (os.environ.get("DY_FFMPEG") or "").strip()
    if env and os.path.isfile(env):
        return env

    which_ff = shutil.which("ffmpeg")
    if which_ff:
        sibling_probe = Path(which_ff).resolve().parent / _exe_name("ffprobe")
        if sibling_probe.is_file():
            return which_ff

    in_tools = _find_in_tools("ffmpeg")
    if in_tools:
        return in_tools

    if which_ff:
        return which_ff

    if os.name != "nt":
        for sys_p in ("/usr/bin/ffmpeg", "/usr/local/bin/ffmpeg"):
            if os.path.isfile(sys_p):
                return sys_p
    return None


def find_ffprobe() -> Optional[str]:
    """定位 FFprobe 可执行文件。

    优先级：
    1. ``DY_FFPROBE`` 环境变量；
    2. ``DY_FFMPEG`` 同目录伴生 ``ffprobe``；
    3. ``PATH`` 上成对完整的目录（``shutil.which("ffmpeg")`` 同目录 ``ffprobe``）；
    4. ``PATH`` 上的 ``shutil.which("ffprobe")``（当 ``ffmpeg`` 来自 ``tools/`` 时自动补齐）；
    5. 项目目录 ``tools/ffmpeg/bin/ffprobe(.exe)`` 或 Linux 常见系统路径。
    """
    env = (os.environ.get("DY_FFPROBE") or "").strip()
    if env and os.path.isfile(env):
        return env

    env_ff = (os.environ.get("DY_FFMPEG") or "").strip()
    if env_ff and os.path.isfile(env_ff):
        sib = Path(env_ff).resolve().parent / _exe_name("ffprobe")
        if sib.is_file():
            return str(sib)

    which_ff = shutil.which("ffmpeg")
    if which_ff:
        sib = Path(which_ff).resolve().parent / _exe_name("ffprobe")
        if sib.is_file():
            return str(sib)

    which_probe = shutil.which("ffprobe")
    if which_probe:
        return which_probe

    in_tools = _find_in_tools("ffprobe")
    if in_tools:
        return in_tools

    if os.name != "nt":
        for sys_p in ("/usr/bin/ffprobe", "/usr/local/bin/ffprobe"):
            if os.path.isfile(sys_p):
                return sys_p
    return None


def find_cjk_font() -> Optional[str]:
    """按平台自动查找可用的中文字体，返回绝对路径或 None。"""
    candidates: List[Path] = []
    if os.name == "nt":
        windir = os.environ.get("WINDIR") or r"C:\Windows"
        font_dirs = [Path(windir) / "Fonts"]
        local_app = os.environ.get("LOCALAPPDATA")
        if local_app:
            font_dirs.append(Path(local_app) / "Microsoft" / "Windows" / "Fonts")
        win_names = (
            "msyhbd.ttc",
            "msyh.ttc",
            "simhei.ttf",
            "simsun.ttc",
            "Dengb.ttf",
            "Deng.ttf",
            "msjhbd.ttc",
            "msjh.ttc",
        )
        for fd in font_dirs:
            for name in win_names:
                candidates.append(fd / name)
    elif sys.platform == "darwin":
        candidates.extend([
            Path("/System/Library/Fonts/PingFang.ttc"),
            Path("/System/Library/Fonts/STHeiti Medium.ttc"),
            Path("/System/Library/Fonts/Hiragino Sans GB.ttc"),
            Path("/Library/Fonts/Arial Unicode.ttf"),
        ])
    else:
        candidates.extend([
            Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc"),
            Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"),
            Path("/usr/share/fonts/noto-cjk/NotoSansCJK-Bold.ttc"),
            Path("/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc"),
            Path("/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc"),
            Path("/usr/share/fonts/truetype/wqy/wqy-microhei.ttc"),
            Path("/usr/share/fonts/wqy-zenhei/wqy-zenhei.ttc"),
            Path("/usr/share/fonts/wqy-microhei/wqy-microhei.ttc"),
        ])

    for cand in candidates:
        try:
            if cand.is_file():
                return str(cand.resolve())
        except OSError:
            continue

    if os.name != "nt":
        for root_str in ("/usr/share/fonts", "/usr/local/share/fonts"):
            root = Path(root_str)
            if not root.is_dir():
                continue
            for pat in ("*NotoSansCJK*", "*SourceHanSans*", "*WenQuanYi*", "*wqy*"):
                try:
                    for match in root.rglob(pat):
                        if match.is_file() and match.suffix.lower() in (".ttc", ".ttf", ".otf"):
                            return str(match.resolve())
                except OSError:
                    continue
    return None


# ------------------------------------------------------------------ 媒体探测
def _safe_float(val: Any, default: float = 0.0) -> float:
    try:
        f = float(val)
        if math.isfinite(f):
            return f
    except (TypeError, ValueError):
        pass
    return default


def _safe_int(val: Any, default: int = 0) -> int:
    try:
        return int(round(float(val)))
    except (TypeError, ValueError):
        return default


def _parse_fps(raw: Any) -> float:
    if raw is None:
        return 0.0
    text = str(raw).strip()
    if not text or text in ("0/0", "N/A"):
        return 0.0
    if "/" in text:
        parts = text.split("/", 1)
        num = _safe_float(parts[0], 0.0)
        den = _safe_float(parts[1], 0.0)
        if den <= 0.0 or num <= 0.0:
            return 0.0
        val = num / den
    else:
        val = _safe_float(text, 0.0)
    if not math.isfinite(val) or val <= 0.0 or val > 240.0:
        return 0.0
    return round(val, 3)


def _extract_rotation(vstream: Dict[str, Any]) -> int:
    """提取视频流旋转角度（优先 side_data_list，其次 tags.rotate），归一化到 0..359。"""
    raw_rot: Optional[float] = None
    side_data = vstream.get("side_data_list")
    if isinstance(side_data, list):
        for item in side_data:
            if isinstance(item, dict) and item.get("rotation") is not None:
                val = _safe_float(item.get("rotation"), math.nan)
                if math.isfinite(val):
                    raw_rot = val
                    break
    if raw_rot is None:
        tags = vstream.get("tags")
        if isinstance(tags, dict):
            for key in ("rotate", "ROTATE", "Rotate"):
                if tags.get(key) is not None:
                    val = _safe_float(tags.get(key), math.nan)
                    if math.isfinite(val):
                        raw_rot = val
                        break
    if raw_rot is None:
        return 0
    return int(round(raw_rot)) % 360


def probe_media(path: Union[str, Path]) -> Dict[str, Any]:
    """调用 ``ffprobe`` 探测媒体文件元数据，返回标准化字典；失败时优雅降级不抛异常。"""
    base: Dict[str, Any] = {
        "ok": False,
        "width": 0,
        "height": 0,
        "duration_s": 0.0,
        "duration": 0.0,
        "fps": 0.0,
        "vcodec": "",
        "acodec": "",
        "has_video": False,
        "has_audio": False,
        "bitrate": 0,
        "size_bytes": 0,
        "rotation": 0,
        "sample_rate": 0,
        "channels": 0,
        "channel_layout": "",
        "pix_fmt": "",
        "color_transfer": "",
        "sar": "",
        "is_vfr": False,
        "error": "",
    }
    try:
        p = Path(path)
        if not p.is_file():
            base["error"] = f"文件不存在: {p}"
            return base
        try:
            base["size_bytes"] = int(p.stat().st_size)
        except OSError:
            pass

        ffprobe = find_ffprobe()
        if not ffprobe:
            base["error"] = "未找到可用的 ffprobe 可执行文件"
            return base

        cmd = [
            ffprobe,
            "-v",
            "error",
            "-print_format",
            "json",
            "-show_format",
            "-show_streams",
            str(p),
        ]
        res = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
            creationflags=_CREATE_NO_WINDOW,
            check=False,
        )
        if res.returncode != 0 or not (res.stdout or "").strip():
            err_msg = (res.stderr or "").strip() or f"ffprobe 退出码 {res.returncode}"
            base["error"] = err_msg[:500]
            return base

        try:
            data = json.loads(res.stdout)
        except json.JSONDecodeError as exc:
            base["error"] = f"ffprobe JSON 解析失败: {exc}"
            return base
        if not isinstance(data, dict):
            base["error"] = "ffprobe 返回结构异常"
            return base

        streams = data.get("streams") if isinstance(data.get("streams"), list) else []
        fmt = data.get("format") if isinstance(data.get("format"), dict) else {}

        vstream: Optional[Dict[str, Any]] = None
        fallback_vstream: Optional[Dict[str, Any]] = None
        astream: Optional[Dict[str, Any]] = None
        for s in streams:
            if not isinstance(s, dict):
                continue
            ctype = str(s.get("codec_type") or "").lower()
            if ctype == "video":
                disp = s.get("disposition") if isinstance(s.get("disposition"), dict) else {}
                if fallback_vstream is None:
                    fallback_vstream = s
                if vstream is None and not int(disp.get("attached_pic") or 0):
                    vstream = s
            elif ctype == "audio" and astream is None:
                astream = s
        if vstream is None:
            vstream = fallback_vstream

        has_video = vstream is not None
        has_audio = astream is not None
        width = 0
        height = 0
        fps = 0.0
        vcodec = ""
        rotation = 0
        pix_fmt = ""
        color_transfer = ""
        sar = ""
        is_vfr = False
        if vstream is not None:
            width = max(0, _safe_int(vstream.get("width"), 0))
            height = max(0, _safe_int(vstream.get("height"), 0))
            rotation = _extract_rotation(vstream)
            if rotation % 180 == 90:
                width, height = height, width
            vcodec = str(vstream.get("codec_name") or "").strip()
            avg_fps = _parse_fps(vstream.get("avg_frame_rate"))
            r_fps = _parse_fps(vstream.get("r_frame_rate"))
            fps = avg_fps if avg_fps > 0.0 else r_fps
            if avg_fps > 0.0 and r_fps > 0.0:
                diff = abs(avg_fps - r_fps)
                if diff > 0.5 and (diff / max(avg_fps, r_fps)) > 0.02:
                    is_vfr = True
            pix_fmt = str(vstream.get("pix_fmt") or "").strip()
            color_transfer = str(vstream.get("color_transfer") or "").strip()
            raw_sar = str(vstream.get("sample_aspect_ratio") or "").strip()
            if raw_sar and raw_sar not in ("0:1", "N/A"):
                sar = raw_sar

        acodec = str(astream.get("codec_name") or "").strip() if astream is not None else ""
        sample_rate = max(0, _safe_int(astream.get("sample_rate"), 0)) if astream is not None else 0
        channels = max(0, _safe_int(astream.get("channels"), 0)) if astream is not None else 0
        channel_layout = str(astream.get("channel_layout") or "").strip() if astream is not None else ""

        duration_s = max(0.0, _safe_float(fmt.get("duration"), 0.0))
        if duration_s <= 0.0 and vstream is not None:
            duration_s = max(0.0, _safe_float(vstream.get("duration"), 0.0))
        if duration_s <= 0.0 and astream is not None:
            duration_s = max(0.0, _safe_float(astream.get("duration"), 0.0))

        size_bytes = max(0, _safe_int(fmt.get("size"), base["size_bytes"]))
        if size_bytes <= 0:
            size_bytes = base["size_bytes"]

        bitrate = max(0, _safe_int(fmt.get("bit_rate"), 0))
        if bitrate <= 0 and vstream is not None:
            bitrate = max(0, _safe_int(vstream.get("bit_rate"), 0))
        if bitrate <= 0 and size_bytes > 0 and duration_s > 0.0:
            bitrate = int(round((size_bytes * 8.0) / duration_s))

        dur_rounded = round(duration_s, 3)
        ok = bool(has_video or has_audio or duration_s > 0.0)
        return {
            "ok": ok,
            "width": width,
            "height": height,
            "duration_s": dur_rounded,
            "duration": dur_rounded,
            "fps": fps,
            "vcodec": vcodec,
            "acodec": acodec,
            "has_video": has_video,
            "has_audio": has_audio,
            "bitrate": bitrate,
            "size_bytes": size_bytes,
            "rotation": rotation,
            "sample_rate": sample_rate,
            "channels": channels,
            "channel_layout": channel_layout,
            "pix_fmt": pix_fmt,
            "color_transfer": color_transfer,
            "sar": sar,
            "is_vfr": is_vfr,
            "error": "" if ok else "未探测到有效音视频流",
        }
    except Exception as exc:
        base["error"] = f"媒体探测异常: {exc}"
        return base


# ------------------------------------------------------------------ 硬件编码器实测探活
def _test_encoder(ffmpeg: str, encoder: str) -> bool:
    cmd = [
        ffmpeg,
        "-nostdin",
        "-hide_banner",
        "-loglevel",
        "error",
        "-f",
        "lavfi",
        "-i",
        "color=c=black:s=256x256:d=0.1",
        "-frames:v",
        "3",
        "-pix_fmt",
        "yuv420p",
        "-c:v",
        encoder,
        "-f",
        "null",
        "-",
    ]
    try:
        res = subprocess.run(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=10,
            creationflags=_CREATE_NO_WINDOW,
            check=False,
        )
        return res.returncode == 0
    except Exception:
        return False


def detect_video_encoders(force: bool = False) -> Dict[str, Any]:
    """真实运行 3 帧黑屏测试探活视频编码器，并进程内缓存结果。"""
    global _ENCODER_CACHE
    with _ENCODER_CACHE_LOCK:
        if not force and _ENCODER_CACHE is not None:
            return {
                "encoders": dict(_ENCODER_CACHE["encoders"]),
                "preferred": _ENCODER_CACHE["preferred"],
                "ffmpeg": _ENCODER_CACHE["ffmpeg"],
                "ffprobe": _ENCODER_CACHE["ffprobe"],
            }

    ffmpeg = find_ffmpeg()
    ffprobe = find_ffprobe()
    encoders: Dict[str, bool] = {enc: False for enc in _ENCODER_PRIORITY}
    if ffmpeg:
        for enc in _ENCODER_PRIORITY:
            encoders[enc] = _test_encoder(ffmpeg, enc)

    preferred = "libx264"
    for enc in _ENCODER_PRIORITY:
        if encoders.get(enc):
            preferred = enc
            break

    result = {
        "encoders": encoders,
        "preferred": preferred,
        "ffmpeg": ffmpeg,
        "ffprobe": ffprobe,
    }
    with _ENCODER_CACHE_LOCK:
        _ENCODER_CACHE = {
            "encoders": dict(encoders),
            "preferred": preferred,
            "ffmpeg": ffmpeg,
            "ffprobe": ffprobe,
        }
    return result


# ------------------------------------------------------------------ CUDA DLL 目录注册
def register_cuda_dlls() -> List[str]:
    """Windows 下自动扫描 ``site-packages/nvidia/*/bin`` 并调用 ``os.add_dll_directory()`` 注册。"""
    if os.name != "nt" or not hasattr(os, "add_dll_directory"):
        return []

    with _CUDA_DLL_LOCK:
        candidate_roots: List[Path] = [
            Path(sys.prefix) / "Lib" / "site-packages" / "nvidia",
        ]
        if sys.base_prefix and sys.base_prefix != sys.prefix:
            candidate_roots.append(Path(sys.base_prefix) / "Lib" / "site-packages" / "nvidia")
        try:
            for sp in site.getsitepackages():
                candidate_roots.append(Path(sp) / "nvidia")
        except Exception:
            pass

        seen_norm = {os.path.normcase(os.path.normpath(p)) for p in _CUDA_DLL_PATHS}
        current_path_entries = {
            os.path.normcase(os.path.normpath(entry))
            for entry in (os.environ.get("PATH") or "").split(os.pathsep)
            if entry.strip()
        }
        added_to_env: List[str] = []

        for nv_root in candidate_roots:
            if not nv_root.is_dir():
                continue
            try:
                children = sorted(nv_root.iterdir())
            except OSError:
                continue
            for pkg_dir in children:
                bin_dir = pkg_dir / "bin"
                if not bin_dir.is_dir():
                    continue
                resolved_str = str(bin_dir.resolve())
                norm = os.path.normcase(os.path.normpath(resolved_str))
                if norm in seen_norm:
                    continue
                try:
                    handle = os.add_dll_directory(resolved_str)
                    _CUDA_DLL_HANDLES.append(handle)
                    _CUDA_DLL_PATHS.append(resolved_str)
                    seen_norm.add(norm)
                    if norm not in current_path_entries:
                        added_to_env.append(resolved_str)
                        current_path_entries.add(norm)
                except OSError as exc:
                    _log.debug("[cuda-dll] add_dll_directory skipped (%s): %s", resolved_str, exc)

        if added_to_env:
            prev_path = os.environ.get("PATH") or ""
            os.environ["PATH"] = os.pathsep.join(added_to_env) + (
                os.pathsep + prev_path if prev_path else ""
            )

        return list(_CUDA_DLL_PATHS)


# ------------------------------------------------------------------ 带进度的 FFmpeg 执行
def _parse_out_time_s(kv: Dict[str, str]) -> Optional[float]:
    for key in ("out_time_us", "out_time_ms"):
        raw = kv.get(key)
        if raw is not None and raw != "N/A":
            val = _safe_float(raw, math.nan)
            if math.isfinite(val) and val >= 0.0:
                # FFmpeg -progress pipe:1 中 out_time_us 与 out_time_ms 实际均为微秒
                return val / 1_000_000.0
    raw_t = kv.get("out_time")
    if raw_t and raw_t != "N/A" and ":" in raw_t:
        parts = raw_t.strip().split(":")
        if len(parts) == 3:
            h = _safe_float(parts[0], math.nan)
            m = _safe_float(parts[1], math.nan)
            s = _safe_float(parts[2], math.nan)
            if math.isfinite(h) and math.isfinite(m) and math.isfinite(s):
                return max(0.0, h * 3600.0 + m * 60.0 + s)
    return None


def _graceful_terminate(proc: subprocess.Popen, grace_s: float = 2.0) -> None:
    if proc.poll() is not None:
        return
    try:
        proc.terminate()
    except OSError:
        return
    deadline = time.monotonic() + max(0.1, grace_s)
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            return
        time.sleep(0.05)
    if proc.poll() is None:
        try:
            proc.kill()
        except OSError:
            pass
        if os.name == "nt":
            try:
                proc.wait(timeout=0.5)
            except Exception:
                pass
            if proc.poll() is None and getattr(proc, "pid", None):
                try:
                    subprocess.run(
                        ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        timeout=5,
                        creationflags=_CREATE_NO_WINDOW,
                        check=False,
                    )
                except Exception:
                    pass


def run_ffmpeg_with_progress(
    args: List[str],
    *,
    cwd: Optional[Union[str, Path]] = None,
    duration_s: float = 0.0,
    on_progress: Optional[Callable[[float, Dict[str, str]], None]] = None,
    cancel_event: Optional[threading.Event] = None,
    timeout_s: float = 1800.0,
) -> Tuple[int, str]:
    """执行 FFmpeg 并流式上报 ``0.0~1.0`` 进度，支持取消、超时、防死锁与 Job Object 托管。

    ``args`` 可传纯参数列表（如 ``["-y", "-i", "in.mp4", "out.mp4"]``），
    若首位已是 ``ffmpeg`` 路径则自动去重后再统一追加标准进度参数。
    """
    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        return (-1, "未找到可用的 ffmpeg 可执行文件")

    if cancel_event is not None and cancel_event.is_set():
        return (-2, "任务已取消")

    rest = [str(a) for a in (args or [])]
    if rest:
        first_stem = Path(rest[0]).stem.lower()
        if rest[0] == ffmpeg or first_stem == "ffmpeg":
            rest = rest[1:]

    cmd = [
        ffmpeg,
        "-nostdin",
        "-hide_banner",
        "-loglevel",
        "error",
        "-progress",
        "pipe:1",
        *rest,
    ]

    try:
        proc = subprocess.Popen(
            cmd,
            cwd=str(cwd) if cwd is not None else None,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            creationflags=_CREATE_NO_WINDOW,
        )
    except OSError as exc:
        return (-1, f"ffmpeg 启动失败: {exc}")

    assign_proc_to_windows_job(proc)

    head_limit = 8 * 1024
    tail_limit = 56 * 1024
    stderr_head = bytearray()
    stderr_tail = bytearray()
    stderr_truncated = False

    def _drain_stderr() -> None:
        nonlocal stderr_truncated
        if proc.stderr is None:
            return
        try:
            for raw in proc.stderr:
                if not raw:
                    continue
                if len(stderr_head) < head_limit:
                    rem = head_limit - len(stderr_head)
                    if len(raw) <= rem:
                        stderr_head.extend(raw)
                        continue
                    stderr_head.extend(raw[:rem])
                    raw = raw[rem:]
                stderr_tail.extend(raw)
                if len(stderr_tail) > tail_limit:
                    del stderr_tail[:-tail_limit]
                    stderr_truncated = True
        except Exception:
            pass

    stderr_thread = threading.Thread(
        target=_drain_stderr,
        name=f"ffmpeg-stderr-{proc.pid}",
        daemon=True,
    )
    stderr_thread.start()

    done_event = threading.Event()
    state = {"cancelled": False, "timed_out": False}
    start_ts = time.monotonic()

    def _watchdog() -> None:
        while not done_event.wait(0.2):
            if cancel_event is not None and cancel_event.is_set():
                state["cancelled"] = True
                _graceful_terminate(proc, grace_s=2.0)
                return
            if timeout_s > 0 and (time.monotonic() - start_ts) >= timeout_s:
                state["timed_out"] = True
                _graceful_terminate(proc, grace_s=2.0)
                return

    watchdog_thread = threading.Thread(
        target=_watchdog,
        name=f"ffmpeg-watchdog-{proc.pid}",
        daemon=True,
    )
    watchdog_thread.start()

    last_pct = 0.0
    kv: Dict[str, str] = {}
    dur = max(0.0, float(duration_s or 0.0))

    try:
        if proc.stdout is not None:
            for raw in proc.stdout:
                line = raw.decode("utf-8", "replace").strip()
                if not line or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                k = k.strip()
                v = v.strip()
                kv[k] = v
                if k == "progress":
                    if v == "end":
                        pct = 1.0
                    else:
                        out_s = _parse_out_time_s(kv)
                        if dur > 0.0 and out_s is not None:
                            pct = max(last_pct, min(0.999, out_s / dur))
                        else:
                            pct = last_pct
                    last_pct = max(0.0, min(1.0, pct))
                    if on_progress is not None:
                        try:
                            on_progress(last_pct, dict(kv))
                        except Exception:
                            pass
                    kv = {}
    except Exception:
        pass
    finally:
        done_event.set()
        try:
            proc.wait(timeout=5.0)
        except subprocess.TimeoutExpired:
            _graceful_terminate(proc, grace_s=1.0)
            try:
                proc.wait(timeout=2.0)
            except Exception:
                pass
        watchdog_thread.join(timeout=2.0)
        stderr_thread.join(timeout=2.0)
        for pipe in (proc.stdout, proc.stderr):
            if pipe is not None:
                try:
                    pipe.close()
                except Exception:
                    pass

    if stderr_truncated:
        stderr_text = (
            stderr_head.decode("utf-8", "replace")
            + "\n... [stderr truncated] ...\n"
            + stderr_tail.decode("utf-8", "replace")
        ).strip()
    else:
        stderr_text = (bytes(stderr_head) + bytes(stderr_tail)).decode("utf-8", "replace").strip()
    if state["cancelled"]:
        rc = proc.returncode if proc.returncode not in (None, 0) else -2
        msg = "任务已取消" if not stderr_text else f"任务已取消: {stderr_text}"
        return (int(rc), msg)
    if state["timed_out"]:
        rc = proc.returncode if proc.returncode not in (None, 0) else -3
        msg = f"ffmpeg 执行超时 (>{int(timeout_s)}s)"
        if stderr_text:
            msg = f"{msg}: {stderr_text}"
        return (int(rc), msg)

    rc = int(proc.returncode if proc.returncode is not None else -1)
    if rc == 0 and on_progress is not None and last_pct < 1.0:
        try:
            on_progress(1.0, {"progress": "end"})
        except Exception:
            pass
    return (rc, stderr_text)


__all__ = [
    "find_ffmpeg",
    "find_ffprobe",
    "find_cjk_font",
    "probe_media",
    "detect_video_encoders",
    "register_cuda_dlls",
    "run_ffmpeg_with_progress",
    "assign_proc_to_windows_job",
]
