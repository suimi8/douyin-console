# -*- coding: utf-8 -*-
"""直播直推：从直播伴侣本地 store 取推流地址，用 ffmpeg 直推「大肥鱼推流页」。

设计要点（见 docs/直播伴侣推流地址逆向报告_20261030.md）：

* 地址唯一真源是 ``roomStore.settings.stream_url``；本项目只读不改。
* 窗口采集优先按窗口客户区矩形（gdigrab + offset/video_size），
  避免 ffmpeg ``title=`` 在中文标题上的编码问题，也不会带进标题栏。
* 音频设备按「虚拟声卡 > 立体声混音」择一；都找不到时退回 ``-an``，
  状态里明确记录 ``audio="none"``，绝不静默假装有声音。
* 日志与错误一律脱敏 ``sign`` / ``t_id``，完整地址只在本地 API 返回。
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, urlsplit

# ------------------------------------------------------------------ 常量

#: 房间状态枚举（直播间伴侣 ``ROOM_STATUS``）。
ROOM_STATUS = {1: "prepare", 2: "living", 3: "pause", 4: "finished"}

#: 默认窗口标题（推流页 ``document.title``）。
DEFAULT_WINDOW_TITLE = "鲸鱼娘推流画面"

#: 默认抓取帧率与码率。
DEFAULT_FPS = 30
DEFAULT_BITRATE_KBPS = 4000

#: 音频设备偏好顺序（子串匹配，小写比较）。
_AUDIO_PREFER = ("virtual-audio-capturer", "stereo mix", "立体声混音", "what u hear")

#: P3-14: dshow 设备名字符白名单 —— 中文/字母/数字/空格/括号/(@)。
#: 显式拒绝 dshow 子选项分隔符 ``:``、引号 ``"`` 等（\w 在 Unicode 模式下
#: 已覆盖中文与各语言字母，这里再补齐设备名常见符号）。
_AUDIO_NAME_OK = re.compile(r"^[\w ()（）\[\]【】@＠-]+$")

#: 需要在文本里抹掉的 query 参数名（推流地址的鉴权参数）。
_SECRET_QUERY = ("sign", "t_id", "session_id", "sessionid", "token", "key")

#: 文本中任意位置的 URL（含大小写混排的 scheme）。
_URL_IN_TEXT_RE = re.compile(r"(?i)\b(?:rtmps?|https?)://[^\s'\"<>]+")

#: 裸的 key=value 片段（不在 URL 里也会出现，如 ffmpeg 的 "sign=deadbeef"）。
_SECRET_KV_RE = re.compile(
    r"(?i)\b(%s)\s*=\s*([^\s&;'\"\\]+)" % "|".join(re.escape(k) for k in _SECRET_QUERY)
)

_URL_RE = re.compile(r"^(rtmps?)://", re.I)
_STATS_RE = re.compile(
    r"frame=\s*(?P<frame>\d+)\s+fps=\s*(?P<fps>[\d.]+)\s+.*?"
    r"(?:bitrate=\s*(?P<bitrate>[\d.]+\w*/\w+))?",
    re.S,
)

_FFMPEG_CANDIDATES = (
    "tools/ffmpeg/bin/ffmpeg.exe",
    "tools/ffmpeg/ffmpeg.exe",
)


def _project_root() -> Path:
    return Path(__file__).resolve().parent.parent


def ffmpeg_path() -> Optional[str]:
    """``LIVE_PUSH_FFMPEG`` > 项目内 tools/ffmpeg > PATH。"""
    override = os.environ.get("LIVE_PUSH_FFMPEG", "").strip()
    if override and Path(override).is_file():
        return override
    for rel in _FFMPEG_CANDIDATES:
        p = _project_root() / rel
        if p.is_file():
            return str(p)
    import shutil

    return shutil.which("ffmpeg")


# ------------------------------------------------------------------ 地址解析


def store_path() -> Path:
    """直播伴侣 roomStore 落盘路径（``LIVE_MATE_STORE`` 可覆盖）。"""
    override = os.environ.get("LIVE_MATE_STORE", "").strip()
    if override:
        return Path(override)
    appdata = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
    return Path(appdata) / "webcast_mate" / "WBStore" / "roomStore.json"


def _hex_expire(url: str) -> Optional[int]:
    """解析推流地址里的 ``expire``（十六进制 Unix 秒），失败返回 None。"""
    if not url:
        return None
    try:
        qs = parse_qs(urlsplit(url).query)
    except ValueError:
        return None
    raw = (qs.get("expire") or [""])[0]
    if not raw:
        return None
    try:
        return int(raw, 16)
    except ValueError:
        return None


def mask_url(url: str) -> str:
    """脱敏：只保留协议、主机、路径与参数名，值替换为 ``***``。"""
    if not url:
        return ""
    try:
        parts = urlsplit(url)
    except ValueError:
        return "***"
    if not parts.query:
        return "%s://%s%s" % (parts.scheme, parts.netloc, parts.path)
    pairs = []
    for chunk in parts.query.split("&"):
        name = chunk.split("=", 1)[0]
        pairs.append(name + "=***")
    return "%s://%s%s?%s" % (parts.scheme, parts.netloc, parts.path, "&".join(pairs))


def redact(text: str) -> str:
    """把任意文本里的凭据抹成 ``***``（推流地址、Cookie、token 等）。

    ``mask_url`` 只能处理"整条就是 URL"的输入；ffmpeg 的 stderr 会把
    推流地址夹在句子中间，甚至以 ``sign=xxx`` 的裸键值形式出现。这里
    按 URL 片段 + 敏感键值两种模式分别脱敏，保证**任何**日志/错误
    消息都不会把凭据带出去。
    """
    if not text:
        return ""
    out = _URL_IN_TEXT_RE.sub(lambda m: mask_url(m.group(0)), str(text))
    out = _SECRET_KV_RE.sub(lambda m: "%s=***" % m.group(1), out)
    return out


def _pick_handler(url: str) -> bool:
    return bool(_URL_RE.match(url or ""))


def _public_target(target: Dict[str, Any]) -> Dict[str, Any]:
    """推流目标的**对外视图**：不含任何可用凭据。

    推流地址里的 sign/t_id 就是推流凭据 —— 拿到就能替运营者往直播间推流。
    因此凡是要回给前端/其它租户的响应体，都只能带脱敏视图
    （``masked`` / ``rtmps_masked``），明文地址只留在本机 ffmpeg 进程里。
    """
    if not isinstance(target, dict):
        return {}
    return {
        k: v for k, v in target.items()
        if k not in ("push_url", "rtmps_push_url", "push_urls", "rtmp_push_url")
    }


def public_target(target: Dict[str, Any]) -> Dict[str, Any]:
    """对外公开的推流目标视图（给 api 层用）。

    ``console/live_push_api.py`` 的 ``/api/live_push/url`` 端点目前直接
    返回 ``read_push_target()`` 的完整结果（含明文 push_url），那是**跨
    文件残余风险**：本文件不在本次可改范围内。改那一行时用这个函数即可：
    ``return live_push.public_target(live_push.read_push_target())``。
    """
    return _public_target(target)


def _load_store(path: Path, attempts: int = 3) -> Tuple[Optional[Dict[str, Any]], str]:
    """读取 store；文件正被伴侣写入时重试，最终失败返回 ``(None, 原因)``。"""
    last = ""
    for i in range(max(1, attempts)):
        try:
            raw = path.read_text(encoding="utf-8", errors="replace")
        except FileNotFoundError:
            return None, "store_missing"
        except OSError as exc:
            last = "%s: %s" % (type(exc).__name__, exc)
            time.sleep(0.15)
            continue
        try:
            obj = json.loads(raw)
        except ValueError:
            last = "store_not_json"
            time.sleep(0.15)
            continue
        room = obj.get("roomStore") if isinstance(obj, dict) else None
        if isinstance(room, dict):
            return room, ""
        last = "store_shape_invalid"
    return None, last or "store_unreadable"


def read_push_target() -> Dict[str, Any]:
    """返回推流目标信息（地址完整，供本机 API 使用；日志请用 :func:`mask_url`）。"""
    override = os.environ.get("LIVE_PUSH_URL", "").strip()
    if override:
        expired = _hex_expire(override) or 0
        now = int(time.time())
        return {
            "ok": _pick_handler(override),
            "source": "env",
            "push_url": override,
            "masked": mask_url(override),
            "room_id": "",
            "title": "",
            "status": "",
            "living": False,
            "expire_at": expired or None,
            "expired": bool(expired and expired < now),
            "fetched_at": now,
            "store": "",
            "error": "",
        }

    path = store_path()
    room, why = _load_store(path)
    if room is None:
        return {
            "ok": False,
            "source": "store",
            "push_url": "",
            "masked": "",
            "room_id": "",
            "title": "",
            "status": "",
            "living": False,
            "expire_at": None,
            "expired": False,
            "fetched_at": int(time.time()),
            "store": str(path),
            "error": why,
        }

    settings = room.get("settings") if isinstance(room.get("settings"), dict) else {}
    stream = settings.get("stream_url") if isinstance(settings.get("stream_url"), dict) else {}
    rtmp = str(stream.get("rtmp_push_url") or "").strip()
    rtmps = str(stream.get("rtmps_push_url") or "").strip()
    primary = rtmp or rtmps
    expire_at = _hex_expire(primary) or _hex_expire(rtmps) or 0
    now = int(time.time())
    status_raw = room.get("status")
    try:
        status_num = int(status_raw)
    except (TypeError, ValueError):
        status_num = 0

    push_urls: List[str] = []
    for row in stream.get("push_urls") or []:
        if isinstance(row, dict):
            u = str(row.get("rtmp_push_url") or "")
            if u:
                push_urls.append(u)

    return {
        "ok": bool(primary) and _pick_handler(primary),
        "source": "store",
        "push_url": primary,
        "masked": mask_url(primary),
        "rtmps_push_url": rtmps,
        "rtmps_masked": mask_url(rtmps),
        "push_urls": push_urls,
        "room_id": str(settings.get("id_str") or settings.get("id") or ""),
        "title": str(settings.get("title") or ""),
        "status": ROOM_STATUS.get(status_num, str(status_raw or "")),
        "living": status_num == 2,
        "start_time": settings.get("start_time"),
        "finish_time": settings.get("finish_time"),
        "expire_at": expire_at or None,
        "expired": bool(expire_at and expire_at < now),
        "fetched_at": now,
        "store": str(path),
        "error": "" if primary else "stream_url_missing",
    }


# ------------------------------------------------------------------ 窗口定位

_DPI_READY = False


def _enable_dpi_awareness() -> None:
    """让 GetClientRect 返回物理像素，避免 125% 缩放下抓错区域。"""
    global _DPI_READY
    if _DPI_READY or os.name != "nt":
        return
    try:
        import ctypes

        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass
    _DPI_READY = True


def _find_hwnd(title: str) -> int:
    """按标题找顶层窗口句柄；找不到返回 0。"""
    if os.name != "nt" or not title:
        return 0
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        hwnd = user32.FindWindowW(None, title)
        if hwnd:
            return int(hwnd)
        found: List[int] = []

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def _enum(h, _lp):  # noqa: ANN001
            buf = ctypes.create_unicode_buffer(512)
            user32.GetWindowTextW(h, buf, 512)
            if title in buf.value and user32.IsWindowVisible(h):
                found.append(int(h))
                return False
            return True

        user32.EnumWindows(_enum, 0)
        return found[0] if found else 0
    except Exception:
        return 0


def pin_window(title: str) -> bool:
    """恢复并置顶目标窗口。

    gdigrab 抓的是屏幕像素，窗口被遮挡/最小化时推出去的就是错误画面，
    因此起推前必须把推流页拉到最前（不抢焦点）。
    """
    if os.name != "nt" or not title:
        return False
    _enable_dpi_awareness()
    hwnd = _find_hwnd(title)
    if not hwnd:
        return False
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        # 显式声明原型：句柄按指针宽度传，hWndInsertAfter 传 HWND(-1)=HWND_TOPMOST
        user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int,
                                        ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                        ctypes.c_uint]
        user32.SetWindowPos.restype = wintypes.BOOL
        user32.ShowWindow(hwnd, 9)  # SW_RESTORE
        SWP_NOSIZE, SWP_NOMOVE, SWP_NOACTIVATE, SWP_SHOWWINDOW = 0x0001, 0x0002, 0x0010, 0x0040
        user32.SetWindowPos(hwnd, -1, 0, 0, 0, 0,
                            SWP_NOSIZE | SWP_NOMOVE | SWP_NOACTIVATE | SWP_SHOWWINDOW)
        return True
    except Exception:
        return False


def find_window_rect(title: str) -> Optional[Dict[str, int]]:
    """按标题找窗口，返回客户区 ``{x, y, w, h}``；找不到返回 None。"""
    if os.name != "nt" or not title:
        return None
    _enable_dpi_awareness()
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        hwnd = _find_hwnd(title)
        if not hwnd:
            return None
        rect = wintypes.RECT()
        if not user32.GetClientRect(hwnd, ctypes.byref(rect)):
            return None
        w, h = rect.right - rect.left, rect.bottom - rect.top
        if w <= 0 or h <= 0:
            return None
        pt = wintypes.POINT(0, 0)
        user32.ClientToScreen(hwnd, ctypes.byref(pt))
        return {"x": int(pt.x), "y": int(pt.y), "w": int(w), "h": int(h)}
    except Exception:
        return None


def list_audio_devices() -> Dict[str, Any]:
    """枚举 dshow 音频设备；ffmpeg 缺失或有误时返回空列表并说明原因。"""
    exe = ffmpeg_path()
    if not exe:
        return {"ok": False, "devices": [], "error": "ffmpeg_missing"}
    try:
        out = subprocess.run(
            [exe, "-hide_banner", "-list_devices", "true", "-f", "dshow", "-i", "dummy"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
            creationflags=int(getattr(subprocess, "CREATE_NO_WINDOW", 0)),
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return {"ok": False, "devices": [], "error": "%s: %s" % (type(exc).__name__, exc)}
    devices: List[str] = []
    for line in (out.stderr or "").splitlines():
        m = re.search(r'"([^"]+)"\s*\(audio\)', line)
        if m:
            name = m.group(1).strip()
            if name and name not in devices:
                devices.append(name)
    return {"ok": True, "devices": devices, "error": ""}


def validate_audio_device(name: Optional[str]) -> Optional[str]:
    """校验调用方传入的 dshow 音频设备名（2026-11-06 审计 P3-14）。

    双闸设计：
    1. 设备枚举命中 → 直接放行；
    2. 枚举未命中（含 ffmpeg 不可用/设备瞬时缺失）→ 字符白名单兜底 ——
       允许中文/字母/数字/空格/括号/@，拒绝 ``:`` / ``"`` 等 dshow 子选项
       分隔符与引号（设备名拼进 ``audio=<name>``，任何选项篡改都离不开
       ``:``，白名单即阻断），非法则抛 :class:`ValueError` 由 API 层转 400。

    枚举未命中不直接拒绝的原因：``virtual-audio-capturer`` 等虚拟声卡
    是合法的显式目标（_AUDIO_PREFER 首选），未装驱动/枚举瞬时缺失时
    硬拒会误伤正常用法；防注入由白名单独立保证。
    """
    if name is None:
        return None
    s = str(name).strip()
    if not s:
        return None
    got = list_audio_devices()
    if got.get("ok") and s in (got.get("devices") or []):
        return s
    # \w 在 Unicode 模式下已覆盖中文/字母/数字/下划线, 再补设备名常见符号。
    if not _AUDIO_NAME_OK.fullmatch(s):
        raise ValueError(
            "音频设备名含不允许的字符（拒绝 dshow 语法字符 : 与 \" 等）: %r"
            % s[:80])
    return s


def _auto_audio_device() -> Optional[str]:
    env = os.environ.get("LIVE_PUSH_AUDIO", "").strip()
    if env:
        return env
    got = list_audio_devices()
    names = got.get("devices") or []
    for want in _AUDIO_PREFER:
        for name in names:
            if want in name.lower():
                return name
    return None


# ------------------------------------------------------------------ 推流服务


class LivePushService:
    """单例推流服务：一个 ffmpeg 子进程 + 状态快照。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._proc: Optional[subprocess.Popen] = None
        self._cmd: List[str] = []
        self._started_at = 0.0
        self._status = "idle"
        self._error = ""
        self._tail: List[str] = []
        self._stats = {"frame": 0, "fps": "", "bitrate": ""}
        self._reader: Optional[threading.Thread] = None
        self._audio = "none"
        self._region: Dict[str, int] = {}
        self._dry_run = False

    # ------------------------------------------------------------ 命令构建
    def build_command(self, target: Dict[str, Any], *,
                      window_title: str = DEFAULT_WINDOW_TITLE,
                      region: Optional[Dict[str, int]] = None,
                      audio_device: Optional[str] = None,
                      fps: int = DEFAULT_FPS,
                      bitrate_kbps: int = DEFAULT_BITRATE_KBPS,
                      dry_run: bool = False) -> Tuple[List[str], Dict[str, Any]]:
        exe = ffmpeg_path()
        if not exe:
            raise RuntimeError("ffmpeg 不可用：请放到 tools/ffmpeg/bin/ffmpeg.exe")
        url = str(target.get("push_url") or "")
        if not url and not dry_run:
            raise RuntimeError("没有推流地址：请先在直播伴侣开播一次")

        rect = region or find_window_rect(window_title)
        if not rect:
            raise RuntimeError(
                "未找到窗口「%s」：请用 --app 打开 /live/whale-cast 后重试" % window_title)

        w = max(2, int(rect["w"]) // 2 * 2)
        h = max(2, int(rect["h"]) // 2 * 2)
        fps = max(5, min(60, int(fps or DEFAULT_FPS)))
        bitrate_kbps = max(500, min(20000, int(bitrate_kbps or DEFAULT_BITRATE_KBPS)))

        cmd: List[str] = [
            exe, "-hide_banner", "-loglevel", "info", "-stats",
            "-f", "gdigrab", "-framerate", str(fps),
            "-offset_x", str(rect["x"]), "-offset_y", str(rect["y"]),
            "-video_size", "%dx%d" % (w, h), "-i", "desktop",
        ]

        if audio_device is not None:
            # P3-14: API 显式传入的设备名必须过枚举/白名单校验, 防注入
            # dshow 子选项 (非法值抛 ValueError, API 层转 400)。
            audio = validate_audio_device(audio_device)
        else:
            audio = _auto_audio_device()
        if audio:
            cmd += ["-f", "dshow", "-i", "audio=%s" % audio]

        cmd += [
            "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2",
            "-c:v", "libx264", "-preset", "veryfast", "-tune", "zerolatency",
            "-pix_fmt", "yuv420p",
            "-b:v", "%dk" % bitrate_kbps, "-maxrate", "%dk" % bitrate_kbps,
            "-bufsize", "%dk" % (bitrate_kbps * 2),
            "-g", str(fps * 2), "-keyint_min", str(fps * 2), "-sc_threshold", "0",
        ]
        if audio:
            cmd += ["-c:a", "aac", "-b:a", "128k", "-ar", "48000", "-ac", "2"]
        else:
            cmd += ["-an"]

        output = url
        if dry_run:
            out_file = _project_root() / "_work" / "live_push_preview.flv"
            out_file.parent.mkdir(parents=True, exist_ok=True)
            output = str(out_file)

        cmd += ["-f", "flv", "-flvflags", "no_duration_filesize", "-y", output]
        info = {"region": rect, "audio": audio or "none", "fps": fps,
                "bitrate_kbps": bitrate_kbps, "dry_run": dry_run,
                "masked_url": mask_url(url)}
        return cmd, info

    # ------------------------------------------------------------ 生命周期
    def start(self, window_title: str = DEFAULT_WINDOW_TITLE,
              audio_device: Optional[str] = None,
              fps: int = DEFAULT_FPS, bitrate_kbps: int = DEFAULT_BITRATE_KBPS,
              dry_run: bool = False) -> Dict[str, Any]:
        with self._lock:
            if self._proc is not None and self._proc.poll() is None:
                return {"ok": False, "error": "already_running", "status": self.status_locked()}

            target = read_push_target()
            if not target.get("ok") and not dry_run:
                return {"ok": False,
                        "error": target.get("error") or "推流地址不可用",
                        "target": _public_target(target)}
            if target.get("expired") and not dry_run:
                return {"ok": False, "error": "push_url_expired",
                        "target": _public_target(target)}

            # gdigrab 抓屏幕：先恢复并置顶推流页，否则抓到的是遮挡物或最小化坐标
            pin_window(window_title)

            try:
                cmd, info = self.build_command(
                    target, window_title=window_title, audio_device=audio_device,
                    fps=fps, bitrate_kbps=bitrate_kbps, dry_run=dry_run)
            except RuntimeError as exc:
                return {"ok": False, "error": str(exc)}

            try:
                proc = subprocess.Popen(
                    cmd,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.PIPE,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    bufsize=1,
creationflags=int(getattr(subprocess, "DETACHED_PROCESS", 0)),
                )
            except OSError as exc:
                return {"ok": False, "error": "%s: %s" % (type(exc).__name__, exc)}

            self._proc = proc
            # 命令行里带明文推流地址, 回给前端前统一脱敏 (凭据不能出本机)。
            self._cmd = [redact(c) if _URL_RE.match(c) else c for c in cmd]
            self._started_at = time.time()
            self._status = "starting"
            self._error = ""
            self._tail = []
            self._stats = {"frame": 0, "fps": "", "bitrate": ""}
            self._audio = info["audio"]
            self._region = info["region"]
            self._dry_run = dry_run

            self._reader = threading.Thread(target=self._read_stderr, args=(proc,),
                                            name="live-push-stderr", daemon=True)
            self._reader.start()
            return {"ok": True, "command": self._cmd, "info": info,
                    "target": _public_target(target)}

    def stop(self) -> Dict[str, Any]:
        with self._lock:
            proc = self._proc
            if proc is None:
                return {"ok": True, "stopped": False}
            self._status = "stopping"
        try:
            if proc.stdin and not proc.stdin.closed:
                proc.stdin.write("q\n")
                proc.stdin.flush()
        except (OSError, ValueError):
            pass
        try:
            proc.wait(timeout=6)
        except subprocess.TimeoutExpired:
            proc.kill()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                pass
        with self._lock:
            self._proc = None
            self._status = "idle"
        return {"ok": True, "stopped": True}

    def status(self) -> Dict[str, Any]:
        with self._lock:
            return self.status_locked()

    def status_locked(self) -> Dict[str, Any]:
        proc = self._proc
        alive = bool(proc is not None and proc.poll() is None)
        if proc is not None and not alive and self._status not in ("idle", "error"):
            self._status = "error"
            if not self._error:
                self._error = "ffmpeg_exited_%s" % proc.returncode
        return {
            "running": alive,
            "status": self._status if proc is not None else "idle",
            "error": self._error,
            "audio": self._audio,
            "region": dict(self._region),
            "dry_run": self._dry_run,
            "uptime_s": round(time.time() - self._started_at, 1) if alive else 0,
            "fps": self._stats["fps"],
            "bitrate": self._stats["bitrate"],
            "frame": self._stats["frame"],
            "command": list(self._cmd),
            "tail": list(self._tail[-12:]),
        }

    # ------------------------------------------------------------ 日志
    def _read_stderr(self, proc: subprocess.Popen) -> None:
        stream = proc.stderr
        if stream is None:
            return
        for line in stream:
            text = line.rstrip()
            if not text:
                continue
            # ffmpeg 会把输出地址连同 sign/t_id 打到 stderr, 这里必须逐行
            # 脱敏 —— 之前的 mask_url(整行) 既会漏 (行内没有 "rtmp" 时原样留存),
            # 又会把整行截断成 "://Output "。
            masked = redact(text)
            m = _STATS_RE.search(text)
            with self._lock:
                if m:
                    self._stats["frame"] = int(m.group("frame") or 0)
                    self._stats["fps"] = m.group("fps") or ""
                    self._stats["bitrate"] = m.group("bitrate") or ""
                    if self._status == "starting":
                        self._status = "running"
                self._tail.append(masked[-300:])
                if len(self._tail) > 40:
                    self._tail.pop(0)
                if "Error" in text or "error" in text:
                    self._error = self._error or masked[-200:]
        with self._lock:
            if self._status in ("starting", "running"):
                self._status = "error"
                self._error = self._error or "ffmpeg_exited"


_SERVICE: Optional[LivePushService] = None
_SERVICE_LOCK = threading.Lock()


def get_service() -> LivePushService:
    global _SERVICE
    if _SERVICE is None:
        with _SERVICE_LOCK:
            if _SERVICE is None:
                _SERVICE = LivePushService()
    return _SERVICE

# ------------------------------------------------------------------ 一键开播
#: 推流页地址（与控制台同源，token 由页面注入或 localStorage 提供）。
CAST_URL = "http://127.0.0.1:8848/#/live/whale-cast"
CAST_ASPECT = 9.0 / 16.0
_EDGE_CANDIDATES = (
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
)


def edge_exe() -> str:
    """返回 Edge 可执行文件路径；找不到返回空串。"""
    for path in _EDGE_CANDIDATES:
        if os.path.isfile(path):
            return path
    return ""


def _window_rect(hwnd: int) -> Optional[Dict[str, int]]:
    """整个窗口矩形（含边框），用于换算客户区与目标尺寸的比例。"""
    if os.name != "nt" or not hwnd:
        return None
    try:
        import ctypes
        from ctypes import wintypes

        rect = wintypes.RECT()
        if not ctypes.windll.user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            return None
        return {"x": int(rect.left), "y": int(rect.top),
                "w": int(rect.right - rect.left), "h": int(rect.bottom - rect.top)}
    except Exception:
        return None


def ensure_cast_window(window_title: str = DEFAULT_WINDOW_TITLE,
                       timeout: float = 30.0) -> Dict[str, Any]:
    """确保推流页窗口存在：已存在则复用，否则拉起 ``--app`` 窗口并等它出现。"""
    if _find_hwnd(window_title):
        return {"ok": True, "launched": False, "detail": "existing"}
    exe = edge_exe()
    if not exe:
        return {"ok": False, "launched": False, "detail": "edge_not_found"}
    try:
        subprocess.Popen(
            [exe, "--app=%s" % CAST_URL, "--window-size=540,960",
             "--window-position=40,20", "--no-first-run", "--no-default-browser-check"],
            creationflags=int(getattr(subprocess, "DETACHED_PROCESS", 0)),
        )
    except OSError as exc:
        return {"ok": False, "launched": False,
                "detail": "%s: %s" % (type(exc).__name__, exc)}
    deadline = time.time() + timeout
    while time.time() < deadline:
        time.sleep(0.5)
        if _find_hwnd(window_title):
            return {"ok": True, "launched": True, "detail": "launched"}
    return {"ok": False, "launched": True, "detail": "window_timeout"}


def fit_cast_window(window_title: str = DEFAULT_WINDOW_TITLE,
                    margin: int = 20) -> Optional[Dict[str, int]]:
    """把窗口校正成 9:16、移回屏幕内并置顶；返回校正后的客户区矩形。

    ``--app`` 窗口无标题栏，客户区即推流画面；MoveWindow 的像素会受 DPI
    虚拟化影响，因此按实测比例迭代收敛，而不是一次性硬算。
    """
    if os.name != "nt":
        return None
    _enable_dpi_awareness()
    hwnd = _find_hwnd(window_title)
    if not hwnd:
        return None
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        user32.MoveWindow.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_int,
                                      ctypes.c_int, ctypes.c_int, wintypes.BOOL]
        user32.MoveWindow.restype = wintypes.BOOL
        user32.ShowWindow(hwnd, 9)
        screen_w = int(user32.GetSystemMetrics(0))
        screen_h = int(user32.GetSystemMetrics(1))
        target_h = min(int(screen_h * 0.86), screen_h - 2 * margin)
        target_w = max(2, int(round(target_h * CAST_ASPECT)) & ~1)
        pos_x, pos_y = 40, max(margin, (screen_h - target_h) // 2)
        for _ in range(4):
            client = find_window_rect(window_title)
            outer = _window_rect(hwnd)
            if not client or not outer or not client["w"] or not client["h"]:
                return None
            rx, ry = target_w / float(client["w"]), target_h / float(client["h"])
            if abs(rx - 1) < 0.01 and abs(ry - 1) < 0.01:
                break
            user32.MoveWindow(hwnd, pos_x, pos_y,
                              max(2, int(outer["w"] * rx)), max(2, int(outer["h"] * ry)), True)
            time.sleep(0.35)
        pin_window(window_title)
        return find_window_rect(window_title)
    except Exception:
        return None


def one_click(window_title: str = DEFAULT_WINDOW_TITLE,
              audio_device: Optional[str] = None,
              fps: int = DEFAULT_FPS,
              bitrate_kbps: int = DEFAULT_BITRATE_KBPS) -> Dict[str, Any]:
    """一键开播：校验房间 → 拉起/校正推流窗口 → 起推 → 验证。

    前提是直播伴侣已开播（推流地址由它产生）；伴侣自己占着推流会话时，
    起推会被服务端以 ``duplicate`` 拒绝，这里把该情况翻译成可操作提示。
    """
    svc = get_service()
    steps: List[Dict[str, Any]] = []

    def step(name: str, ok: bool, detail: str = "") -> None:
        steps.append({"name": name, "ok": bool(ok), "detail": detail})

    current = svc.status()
    if current.get("running"):
        step("push", True, "already_running")
        return {"ok": True, "already": True, "steps": steps, "status": current}

    target = read_push_target()
    # 一键开播只回脱敏视图：完整推流地址不允许经本接口外泄
    public = _public_target(target)
    if not target.get("ok"):
        step("target", False, target.get("error") or "no_push_url")
        return {"ok": False, "error": "no_push_url", "steps": steps, "target": public}
    if not target.get("living"):
        step("target", False, "room_not_living")
        return {"ok": False, "error": "room_not_living", "steps": steps, "target": public}
    if target.get("expired"):
        step("target", False, "push_url_expired")
        return {"ok": False, "error": "push_url_expired", "steps": steps, "target": public}
    step("target", True, target.get("status") or "")

    win = ensure_cast_window(window_title)
    step("window", win.get("ok", False), str(win.get("detail") or ""))
    if not win.get("ok"):
        return {"ok": False, "error": "cast_window_failed", "steps": steps, "target": public}

    rect = fit_cast_window(window_title)
    step("geometry", bool(rect), "%sx%s" % (rect["w"], rect["h"]) if rect else "")
    if not rect:
        return {"ok": False, "error": "cast_window_unavailable", "steps": steps, "target": public}

    # 等推流页加载完（app 窗口 + 内嵌大肥鱼 iframe）
    time.sleep(4.0)

    started = svc.start(window_title=window_title, audio_device=audio_device,
                        fps=fps, bitrate_kbps=bitrate_kbps)
    step("push", started.get("ok", False), str(started.get("error") or ""))
    if not started.get("ok"):
        return {"ok": False, "error": started.get("error") or "push_failed",
                "steps": steps, "target": public, "status": svc.status()}

    for _ in range(10):
        time.sleep(2.0)
        live = svc.status()
        if live.get("status") == "error":
            err = str(live.get("error") or "")
            step("verify", False, err[:160])
            hint = "duplicate" if "duplicate" in err else ""
            return {"ok": False, "error": err, "hint": hint, "steps": steps,
                    "target": public, "status": live}
        if live.get("running") and int(live.get("frame") or 0) > 30:
            step("verify", True, "%s fps" % (live.get("fps") or "-"))
            return {"ok": True, "steps": steps, "target": public, "status": live}

    final = svc.status()
    ok = bool(final.get("running")) and int(final.get("frame") or 0) > 0
    step("verify", ok, "%s fps" % (final.get("fps") or "-"))
    return {"ok": ok, "steps": steps, "target": public, "status": final}