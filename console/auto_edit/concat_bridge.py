# -*- coding: utf-8 -*-
"""独立内置 Concat GPU 剪辑引擎桥接层（零外部工具依赖）。

职责：
1. 发现并托管插件内置的 `runtime/concat/concat-cli.exe`（附带同目录 FFmpeg & DirectML DLL）。
2. 提供线程安全的 JSON-RPC 2.0 TCP 客户端（首帧 auth 握手 + 导出进度轮询/取消）。
3. 提供全项目共享的自适应画幅解析（`aspect_ratio="auto"` 跟随原视频方向满屏输出）。
4. 将 EDL 工程转译为 Concat 时间轴并执行 GPU 合成导出，任意异常时允许无缝回退 FFmpeg。
"""
from __future__ import annotations

import atexit
import json
import logging
import os
import secrets
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple, Union

from console.ffmpeg_utils import find_ffmpeg, probe_media

_log = logging.getLogger("console.auto_edit.concat_bridge")
REPO_ROOT = Path(__file__).resolve().parent.parent.parent
CONCAT_RUNTIME_DIR = (
    REPO_ROOT / "console" / "plugins" / "installed" / "video-auto-editor" / "runtime" / "concat"
)
AUTO_EDIT_DATA_ROOT = REPO_ROOT / "console" / "data" / "auto_edit"


def _even(val: int, minimum: int = 16) -> int:
    v = max(minimum, int(val))
    return v if v % 2 == 0 else v - 1


def _safe_float(val: Any, default: float = 0.0) -> float:
    try:
        return float(val)
    except (TypeError, ValueError):
        return default


def find_concat_cli() -> Optional[Path]:
    """仅查找项目内置 runtime 目录下的独立 concat-cli（支持显式环境变量覆盖）。"""
    env_bin = str(os.environ.get("AUTO_EDIT_CONCAT_CLI") or "").strip()
    if env_bin:
        p = Path(env_bin)
        if p.is_file():
            return p.resolve()
    for name in ("concat-cli.exe", "concat-cli"):
        cand = CONCAT_RUNTIME_DIR / name
        if cand.is_file():
            return cand.resolve()
    return None


def resolve_output_dimensions(
    edl: Dict[str, Any],
    clips: List[Dict[str, Any]],
    quality: str,
) -> Tuple[int, int, str, str]:
    """解析目标画幅尺寸与适配模式，返回 (width, height, resolved_aspect, resolved_reframe)。

    默认 `aspect_ratio="auto"` 时严格跟随首个有效素材的原始横竖方向满屏输出：
    - 竖屏素材（如 1080x1920）→ 9:16 满屏（540x960 / 1080x1920）
    - 横屏素材（如 1920x1080 直播/游戏）→ 16:9 满屏（960x540 / 1920x1080），绝不强行缩成小条。
    """
    q = str(quality or edl.get("quality") or "proxy").strip().lower()
    is_proxy = q in ("proxy", "proxy_540p", "540p", "low")
    canvas = edl.get("canvas") if isinstance(edl.get("canvas"), dict) else {}
    raw_aspect = str(edl.get("aspect_ratio") or canvas.get("aspect_ratio") or "auto").strip().lower()
    reframe_cfg = edl.get("reframe") if isinstance(edl.get("reframe"), dict) else {}
    raw_reframe = str(
        edl.get("reframe_mode") or edl.get("landscape_mode") or reframe_cfg.get("mode") or "auto"
    ).strip().lower()

    src_w, src_h = 0, 0
    for c in clips:
        raw_src = c.get("source") or c.get("path") or c.get("src") or ""
        if raw_src and Path(str(raw_src)).is_file():
            info = probe_media(Path(str(raw_src)))
            if info.get("ok") and info.get("width") and info.get("height"):
                src_w, src_h = int(info["width"]), int(info["height"])
                break

    if raw_aspect in ("", "auto", "native", "original", "source"):
        if src_w > 0 and src_h > 0:
            if src_w > src_h * 1.05:
                aspect = "16:9"
            elif src_h > src_w * 1.05:
                aspect = "9:16"
            else:
                aspect = "1:1"
        else:
            aspect = "9:16"
    else:
        aspect = raw_aspect

    presets = {
        "9:16": (540, 960) if is_proxy else (1080, 1920),
        "16:9": (960, 540) if is_proxy else (1920, 1080),
        "3:4": (540, 720) if is_proxy else (1080, 1440),
        "1:1": (540, 540) if is_proxy else (1080, 1080),
    }
    default_w, default_h = presets.get(aspect, (540, 960) if is_proxy else (1080, 1920))
    width = _even(int(edl.get("width") or canvas.get("width") or default_w))
    height = _even(int(edl.get("height") or canvas.get("height") or default_h))

    if raw_reframe in ("", "auto", "native"):
        same_orient = (
            src_w > 0 and src_h > 0 and ((src_w >= src_h) == (width >= height))
        )
        reframe = "crop_fill" if same_orient else "blur_bg"
    else:
        reframe = raw_reframe
    return width, height, aspect, reframe


class ConcatRpcError(RuntimeError):
    """Concat JSON-RPC 错误封装。"""


class ConcatRpcClient:
    """面向 concat-cli JSON-RPC 2.0 TCP 服务的单连接客户端（首帧自动 auth）。"""

    def __init__(self, host: str, port: int, token: str, timeout: float = 30.0) -> None:
        self._host = host
        self._port = int(port)
        self._token = token
        self._timeout = float(timeout)
        self._sock: Optional[socket.socket] = None
        self._rfile: Any = None
        self._req_id = 0
        self._lock = threading.Lock()

    def connect(self) -> None:
        s = socket.create_connection((self._host, self._port), timeout=self._timeout)
        s.settimeout(self._timeout)
        self._sock = s
        self._rfile = s.makefile("r", encoding="utf-8", newline="\n")
        self.call("auth", {"token": self._token}, timeout=10.0)

    def close(self) -> None:
        for obj in (self._rfile, self._sock):
            if obj is not None:
                try:
                    obj.close()
                except Exception:
                    pass
        self._rfile = None
        self._sock = None

    def __enter__(self) -> "ConcatRpcClient":
        self.connect()
        return self

    def __exit__(self, *_exc: Any) -> None:
        self.close()

    def call(
        self,
        method: str,
        params: Optional[Dict[str, Any]] = None,
        *,
        timeout: Optional[float] = None,
        on_event: Optional[Callable[[str, Dict[str, Any]], None]] = None,
    ) -> Any:
        with self._lock:
            if self._sock is None or self._rfile is None:
                raise ConcatRpcError("Concat RPC 客户端未连接")
            self._req_id += 1
            rid = self._req_id
            payload: Dict[str, Any] = {"jsonrpc": "2.0", "id": rid, "method": method}
            if params is not None:
                payload["params"] = params
            raw = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
            self._sock.settimeout(timeout if timeout is not None else self._timeout)
            self._sock.sendall(raw)
            while True:
                line = self._rfile.readline()
                if not line:
                    raise ConcatRpcError(f"Concat RPC 连接已断开 (method={method})")
                line = line.strip()
                if not line:
                    continue
                msg = json.loads(line)
                if "id" not in msg or msg.get("id") is None:
                    ev_name = str(msg.get("method") or "")
                    ev_params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
                    if on_event is not None and ev_name:
                        try:
                            on_event(ev_name, ev_params)
                        except Exception:
                            pass
                    continue
                if msg.get("id") != rid:
                    continue
                if "error" in msg and msg["error"] is not None:
                    err = msg["error"]
                    emsg = err.get("message") if isinstance(err, dict) else str(err)
                    ecode = err.get("code") if isinstance(err, dict) else ""
                    raise ConcatRpcError(f"Concat RPC 拒绝 ({method}, code={ecode}): {emsg}")
                return msg.get("result")


def _alloc_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class ConcatSidecarManager:
    """托管插件内置的 `concat-cli.exe serve --json` 本地常驻引擎。"""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._proc: Optional[subprocess.Popen] = None
        self._port: int = 0
        self._token: str = ""
        self._version_info: Optional[Dict[str, Any]] = None
        self._catalogue_cache: Optional[List[Dict[str, Any]]] = None
        self._caption_styles_cache: Optional[List[Dict[str, Any]]] = None
        self._last_error: str = ""
        atexit.register(self.stop)

    def binary_path(self) -> Optional[Path]:
        return find_concat_cli()

    def is_available(self) -> bool:
        return self.binary_path() is not None

    def _is_alive_locked(self) -> bool:
        return self._proc is not None and self._proc.poll() is None and self._port > 0

    def ensure_started(self, timeout_s: float = 12.0) -> Tuple[str, int, str]:
        with self._lock:
            if self._is_alive_locked():
                return ("127.0.0.1", self._port, self._token)
            exe = self.binary_path()
            if exe is None:
                self._last_error = f"内置 Concat 引擎缺失: {CONCAT_RUNTIME_DIR / 'concat-cli.exe'}"
                raise FileNotFoundError(self._last_error)

            self.stop()
            port = _alloc_free_port()
            token = secrets.token_hex(16)
            root_dir = (AUTO_EDIT_DATA_ROOT / "concat_workspace").resolve()
            root_dir.mkdir(parents=True, exist_ok=True)

            env = dict(os.environ)
            exe_dir = str(exe.parent)
            env["PATH"] = exe_dir + os.pathsep + env.get("PATH", "")

            creationflags = 0x08000000 if os.name == "nt" else 0
            cmd = [
                str(exe), "serve",
                "--json", f"127.0.0.1:{port}",
                "--token", token,
                "--root", str(root_dir),
            ]
            self._proc = subprocess.Popen(
                cmd,
                cwd=exe_dir,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                creationflags=creationflags,
            )
            self._port = port
            self._token = token
            self._last_error = ""

            deadline = time.monotonic() + timeout_s
            last_exc: Optional[Exception] = None
            while time.monotonic() < deadline:
                if self._proc.poll() is not None:
                    err_txt = ""
                    try:
                        err_txt = (self._proc.stderr.read() or b"").decode("utf-8", errors="ignore")[:300]
                    except Exception:
                        pass
                    self._last_error = f"Concat 引擎启动即退出 (rc={self._proc.returncode}): {err_txt}"
                    self.stop()
                    raise RuntimeError(self._last_error)
                try:
                    with ConcatRpcClient("127.0.0.1", port, token, timeout=3.0) as cli:
                        ver = cli.call("version", timeout=3.0)
                        if isinstance(ver, dict):
                            self._version_info = ver
                    _log.info("[concat_bridge] sidecar started on 127.0.0.1:%d ver=%s", port, self._version_info)
                    return ("127.0.0.1", port, token)
                except Exception as exc:
                    last_exc = exc
                    time.sleep(0.18)

            self._last_error = f"Concat 引擎启动超时: {last_exc}"
            self.stop()
            raise RuntimeError(self._last_error)

    def connect(self, timeout: float = 30.0) -> ConcatRpcClient:
        host, port, token = self.ensure_started()
        cli = ConcatRpcClient(host, port, token, timeout=timeout)
        cli.connect()
        return cli

    def stop(self) -> None:
        with self._lock:
            proc = self._proc
            self._proc = None
            self._port = 0
            self._token = ""
            if proc is not None and proc.poll() is None:
                try:
                    proc.terminate()
                    proc.wait(timeout=3.0)
                except Exception:
                    try:
                        proc.kill()
                    except Exception:
                        pass

    def list_catalogue(self, kind: Optional[str] = None, force_refresh: bool = False) -> List[Dict[str, Any]]:
        with self._lock:
            if self._catalogue_cache is None or force_refresh:
                with self.connect(timeout=15.0) as cli:
                    res = cli.call("catalogue.list", {}, timeout=15.0)
                    self._catalogue_cache = res if isinstance(res, list) else []
            items = list(self._catalogue_cache or [])
        if kind:
            k = str(kind).strip().lower()
            return [x for x in items if isinstance(x, dict) and str(x.get("kind") or "").lower() == k]
        return items

    def list_caption_styles(self, language: str = "zh-Hans") -> List[Dict[str, Any]]:
        with self._lock:
            if self._caption_styles_cache is None:
                with self.connect(timeout=15.0) as cli:
                    res = cli.call("captions.styles", {"language": language}, timeout=15.0)
                    self._caption_styles_cache = res if isinstance(res, list) else []
            return list(self._caption_styles_cache or [])

    def status(self, probe: bool = False) -> Dict[str, Any]:
        exe = self.binary_path()
        info: Dict[str, Any] = {
            "available": exe is not None,
            "running": self._is_alive_locked(),
            "binary_path": str(exe) if exe else "",
            "runtime_dir": str(CONCAT_RUNTIME_DIR),
            "version": (self._version_info or {}).get("concat") or (self._version_info or {}).get("version") or "",
            "effects_count": 0,
            "transitions_count": 0,
            "filters_count": 0,
            "audio_effects_count": 0,
            "total_packages": 0,
            "error": self._last_error,
        }
        if exe is None:
            return info
        if probe or self._is_alive_locked():
            try:
                pkgs = self.list_catalogue()
                info["running"] = self._is_alive_locked()
                info["version"] = (self._version_info or {}).get("concat") or (self._version_info or {}).get("version") or ""
                info["total_packages"] = len(pkgs)
                info["effects_count"] = sum(1 for p in pkgs if p.get("kind") == "effect")
                info["transitions_count"] = sum(1 for p in pkgs if p.get("kind") == "transition")
                info["filters_count"] = sum(1 for p in pkgs if p.get("kind") == "filter")
                info["audio_effects_count"] = sum(1 for p in pkgs if p.get("kind") == "audio")
                info["error"] = ""
            except Exception as exc:
                info["error"] = str(exc)
        return info


_sidecar_singleton: Optional[ConcatSidecarManager] = None


def get_concat_sidecar() -> ConcatSidecarManager:
    global _sidecar_singleton
    if _sidecar_singleton is None:
        _sidecar_singleton = ConcatSidecarManager()
    return _sidecar_singleton


def _emit_progress(
    cb: Optional[Callable[..., Any]],
    pct: float,
    stage: str,
    message: str = "",
) -> None:
    if cb is None:
        return
    clamped = max(0.0, min(1.0, float(pct)))
    try:
        cb(clamped, stage, message)
    except TypeError:
        try:
            cb(clamped, {"stage": stage, "message": message})
        except Exception:
            pass
    except Exception:
        pass

def _extract_timeline_and_track(view: Dict[str, Any]) -> Tuple[str, str]:
    """从 EditorView.project 中提取当前激活的 timelineId 与主视频 trackId。"""
    proj = view.get("project") if isinstance(view, dict) else None
    if not isinstance(proj, dict):
        return "", ""
    seq_id = ""
    v_obj = proj.get("view")
    if isinstance(v_obj, dict):
        seq_id = str(v_obj.get("showing") or v_obj.get("sequence") or "").strip()
    seqs = proj.get("sequences")
    if not seq_id and isinstance(seqs, dict) and seqs:
        seq_id = str(next(iter(seqs.keys())))
    lanes = proj.get("lanes")
    track_id = ""
    if isinstance(lanes, dict):
        for lid, ldata in lanes.items():
            if not isinstance(ldata, dict):
                continue
            if seq_id and str(ldata.get("sequence") or "") not in ("", seq_id):
                continue
            track_id = str(lid)
            break
        if not track_id and lanes:
            track_id = str(next(iter(lanes.keys())))
    return seq_id, track_id


_TRANSITION_ALIASES: Dict[str, str] = {
    "flash": "concat.flash-transition",
    "fade": "concat.fade-black",
    "fade_white": "concat.fade-white",
    "dissolve": "concat.dissolve",
    "zoom": "concat.zoom-transition",
    "glitch": "concat.glitch-transition",
    "slide": "concat.slide-transition",
    "wipe": "concat.clock-wipe",
    "burn": "concat.film-burn",
    "blur": "concat.blur-dissolve",
}


def _resolve_transition_id(raw_name: str, known_ids: set) -> Optional[str]:
    t = str(raw_name or "").strip().lower()
    if not t or t in ("none", "cut", "off"):
        return None
    if t in known_ids:
        return t
    mapped = _TRANSITION_ALIASES.get(t)
    if mapped and (not known_ids or mapped in known_ids):
        return mapped
    for kid in known_ids:
        if t in kid.lower():
            return kid
    return None


def _build_caption_look(style_name: str, *, is_landscape: bool, platform: str) -> Dict[str, Any]:
    s = str(style_name or "viral_yellow").strip().lower()
    if s in ("douyin_white", "clean_white"):
        color, stroke = "#ffffff", "#000000"
    elif s in ("cyan_tech", "tech_blue"):
        color, stroke = "#38bdf8", "#0f172a"
    elif s in ("viral_red", "hook_red"):
        color, stroke = "#ff4d4f", "#ffffff"
    else:
        color, stroke = "#ffe033", "#000000"
    font_size = 0.044 if is_landscape else 0.042
    # 横屏上移至 0.34 避开游戏技能栏；竖屏保留抖音底部安全区。纯透背景+加粗描边，彻底去除全屏丑陋灰底大长条
    offset_y = 0.34 if is_landscape else (0.31 if platform == "douyin" else 0.34)
    return {
        "offsetY": offset_y,
        "style": {
            "content": "",
            "fontFamily": "Microsoft YaHei",
            "fontSize": font_size,
            "fontWeight": 900.0,
            "color": color,
            "opacity": 1.0,
            "align": "center",
            "lineHeight": 1.22,
            "maxWidth": 0.78 if is_landscape else 0.86,
            "strokeColor": stroke,
            "strokeWidth": 0.0056,
            "shadow": True,
        },
    }


def _resolve_audio_ref(cfg: Any) -> Optional[Path]:
    if not isinstance(cfg, dict) or cfg.get("enabled") is False:
        return None
    for key in ("path", "source", "src", "file_path"):
        val = cfg.get(key)
        if val:
            p = Path(str(val))
            if p.is_file():
                return p
    return None


def _build_banner_text_style(title: str, subtitle: str, *, is_landscape: bool) -> Dict[str, Any]:
    content = title
    return {
        "content": content,
        "fontFamily": "Microsoft YaHei",
        "fontSize": 0.028 if is_landscape else 0.028,
        "fontWeight": 900.0,
        "color": "#ffe033",
        "opacity": 1.0,
        "align": "center",
        "lineHeight": 1.22,
        "maxWidth": 0.56 if is_landscape else 0.74,
        "strokeColor": "#000000",
        "strokeWidth": 0.0044,
        "shadow": True,
    }


def _build_callout_text_style(text: str, *, is_landscape: bool, is_hook: bool = False) -> Dict[str, Any]:
    return {
        "content": text,
        "fontFamily": "Microsoft YaHei",
        "fontSize": (0.044 if is_hook else 0.038) if is_landscape else (0.042 if is_hook else 0.036),
        "fontWeight": 900.0,
        "color": "#ff4d4f" if is_hook else "#ffe033",
        "opacity": 1.0,
        "align": "center",
        "lineHeight": 1.16,
        "maxWidth": 0.40 if is_landscape else 0.62,
        "strokeColor": "#000000",
        "strokeWidth": 0.0060,
        "shadow": True,
    }


def _ensure_sfx_wav(sfx_kind: str) -> Optional[Path]:
    """懒生成并缓存 0.32s 导演转场/重击音效 WAV，供 Concat 独立音轨精确卡点混音。"""
    k = str(sfx_kind or "").strip().lower()
    if k not in ("impact", "whoosh", "ding"):
        return None
    cache_dir = (AUTO_EDIT_DATA_ROOT / "sfx_cache").resolve()
    cache_dir.mkdir(parents=True, exist_ok=True)
    out = cache_dir / f"sfx_{k}.wav"
    if out.is_file() and out.stat().st_size > 1024:
        return out
    ff = find_ffmpeg()
    if not ff:
        return None
    if k == "ding":
        expr = "0.28*sin(2*PI*1046.5*t)*exp(-10*t)+0.18*sin(2*PI*1567.98*t)*exp(-14*t)"
    elif k == "whoosh":
        expr = "0.22*(random(0)*2-1)*sin(PI*t/0.25)*exp(-4*t)"
    else:
        expr = "0.38*sin(2*PI*(120-70*t)*t)*exp(-9*t)+0.16*sin(2*PI*660*t)*exp(-16*t)"
    try:
        subprocess.run(
            [
                ff, "-y", "-nostdin", "-hide_banner", "-loglevel", "error",
                "-f", "lavfi", "-t", "0.32", "-i", f"aevalsrc={expr}:s=44100:c=stereo",
                str(out),
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=15,
            creationflags=0x08000000 if os.name == "nt" else 0,
            check=False,
        )
        return out if out.is_file() and out.stat().st_size > 1024 else None
    except Exception:
        return None


def render_edl_with_concat(
    edl: Dict[str, Any],
    output_path: Union[str, Path],
    work_dir: Optional[Union[str, Path]] = None,
    quality: str = "proxy",
    progress_cb: Optional[Callable[..., Any]] = None,
    cancel_event: Optional[threading.Event] = None,
) -> Dict[str, Any]:
    """使用内置独立 Concat GPU 引擎将 EDL 工程渲染为目标 MP4（原子落盘）。"""
    t0 = time.monotonic()
    raw_clips = edl.get("clips") or []
    clips = [
        c for c in raw_clips
        if isinstance(c, dict) and not c.get("deleted") and c.get("enabled") is not False
    ]
    if not clips:
        raise ValueError("EDL 中没有保留的有效片段")

    q = str(quality or edl.get("quality") or "proxy").strip().lower()
    is_proxy = q in ("proxy", "proxy_540p", "540p", "low")
    width, height, resolved_aspect, resolved_reframe = resolve_output_dimensions(edl, clips, q)
    is_landscape = width >= height
    fps_int = max(15, min(60, int(round(_safe_float(edl.get("fps") or 30.0, 30.0)))))
    platform = str(edl.get("platform") or "douyin").strip().lower()

    out_p = Path(output_path).resolve()
    out_p.parent.mkdir(parents=True, exist_ok=True)
    target_part_p = out_p.with_name(f"{out_p.stem}.{uuid.uuid4().hex[:8]}.part.mp4")

    sidecar = get_concat_sidecar()
    root_ws = (AUTO_EDIT_DATA_ROOT / "concat_workspace").resolve()
    root_ws.mkdir(parents=True, exist_ok=True)
    proj_name = f"job_{uuid.uuid4().hex[:10]}"
    proj_dir = (root_ws / proj_name).resolve()
    part_p = (root_ws / f"{proj_name}_out.mp4").resolve()

    _emit_progress(progress_cb, 0.03, "concat_init", "启动内置 Concat GPU 剪辑引擎")
    pkgs = sidecar.list_catalogue()
    known_transitions = {str(p.get("id")) for p in pkgs if p.get("kind") == "transition"}
    known_effects = {str(p.get("id")) for p in pkgs if p.get("kind") in ("effect", "filter")}
    known_audio = {str(p.get("id")) for p in pkgs if p.get("kind") == "audio"}

    concat_cfg = edl.get("concat") if isinstance(edl.get("concat"), dict) else {}
    global_transition = str(concat_cfg.get("transition") or edl.get("transition") or "").strip()
    global_filter = str(concat_cfg.get("filter") or concat_cfg.get("effect") or "").strip()
    enhance_voice = bool(concat_cfg.get("enhance_voice", False))

    media_ids: Dict[str, str] = {}
    media_durs: Dict[str, float] = {}
    total_dur = 0.0

    try:
        with sidecar.connect(timeout=60.0) as cli:
            view = cli.call("project.create", {
                "location": str(root_ws),
                "name": proj_name,
                "video": {"width": width, "height": height, "rateNum": fps_int, "rateDen": 1},
            }, timeout=30.0)
            proj_path = str(proj_dir)
            seq_id, main_track_id = _extract_timeline_and_track(view)
            if not main_track_id:
                v2 = cli.call("edit.apply", {"path": proj_path, "command": {"op": "addTrack"}}, timeout=15.0)
                main_track_id = str(v2.get("createdId") or "")
            if seq_id:
                bg_obj: Dict[str, Any] = (
                    {"kind": "blur", "amount": 0.65}
                    if resolved_reframe in ("blur_bg", "three_stage")
                    else {"kind": "none"}
                )
                try:
                    cli.call("edit.apply", {
                        "path": proj_path,
                        "command": {"op": "setTimelineBackground", "timelineId": seq_id, "background": bg_obj},
                    }, timeout=15.0)
                except Exception:
                    pass

            _emit_progress(progress_cb, 0.12, "concat_timeline", f"编排 {len(clips)} 个视频片段到 Concat 时间轴")
            cursor_t = 0.0
            callout_events: List[Tuple[float, float, str, bool]] = []
            sfx_events: List[Tuple[float, str]] = []
            for idx, clip in enumerate(clips):
                if cancel_event is not None and cancel_event.is_set():
                    raise RuntimeError("任务已取消")
                raw_src = clip.get("source") or clip.get("path") or clip.get("src") or ""
                src_p = Path(str(raw_src)).resolve()
                if not src_p.is_file():
                    raise FileNotFoundError(f"素材片段 #{idx + 1} 不存在: {src_p}")
                src_key = str(src_p)
                if src_key not in media_ids:
                    info = probe_media(src_p)
                    if not info.get("ok"):
                        raise RuntimeError(f"素材探测失败: {src_p}")
                    imp = cli.call("media.import", {"path": proj_path, "file": src_key}, timeout=60.0)
                    mid = str(imp.get("createdId") or "")
                    if not mid:
                        m_tbl = (imp.get("project") or {}).get("media") or {}
                        for k_mid, m_row in m_tbl.items():
                            if isinstance(m_row, dict) and Path(str(m_row.get("path") or "")).resolve() == src_p:
                                mid = str(k_mid)
                                break
                    if not mid:
                        raise RuntimeError(f"Concat media.import 未返回 mediaId: {src_p}")
                    media_ids[src_key] = mid
                    media_durs[src_key] = max(0.1, float(info.get("duration_s") or 0.0))

                mid = media_ids[src_key]
                src_dur = media_durs[src_key]
                t_start = max(0.0, _safe_float(clip.get("trim_start", clip.get("start", 0.0)), 0.0))
                t_end = _safe_float(clip.get("trim_end", clip.get("end", 0.0)), 0.0)
                if t_end <= t_start or t_end > src_dur + 0.05:
                    t_end = src_dur
                raw_dur = max(0.1, t_end - t_start)
                # Concat 0.2.14 的 setClipSpeed 与 trimClip 组合易导致导出子进程异常退出，
                # 在 Concat GPU 管线中统一保持原速时间轴以确保推镜/转场/滤镜/音效/花字 100% 稳定渲染。
                eff_dur = max(0.1, raw_dur)

                added = cli.call("edit.apply", {
                    "path": proj_path,
                    "command": {"op": "addClip", "mediaId": mid, "trackId": main_track_id, "start": cursor_t},
                }, timeout=30.0)
                cid = str(added.get("createdId") or "")
                if not cid:
                    raise RuntimeError(f"Concat addClip 失败 (片段 #{idx + 1})")

                cmds: List[Dict[str, Any]] = []
                if t_start > 0.02:
                    cmds.append({"op": "trimClip", "clipId": cid, "edge": "start", "delta": t_start})
                    cmds.append({"op": "moveClips", "moves": [{"clipId": cid, "start": cursor_t}]})
                tail_cut = src_dur - t_end
                if tail_cut > 0.02:
                    cmds.append({"op": "trimClip", "clipId": cid, "edge": "end", "delta": -tail_cut})

                clip_reframe = str(clip.get("reframe_mode") or resolved_reframe).strip().lower()
                framing = "fit" if is_landscape else ("fill" if clip_reframe == "crop_fill" else "fit")
                cmds.append({"op": "frameClip", "clipId": cid, "framing": framing})
                # 横屏界面强制保持 1.0 完整画面，杜绝任何放大裁切顶部贴片/技能栏/小地图/主播人脸
                zoom = 1.0 if is_landscape else max(1.0, min(1.12, _safe_float(clip.get("zoom", 1.0), 1.0)))
                if zoom > 1.01:
                    cmds.append({"op": "setClipTransform", "clipId": cid, "scale": zoom})

                patch: Dict[str, Any] = {
                    "volume": max(0.0, min(4.0, _safe_float(clip.get("volume", 1.0), 1.0))),
                    "fadeIn": 0.20 if (idx > 0 and eff_dur > 1.0) else (0.03 if eff_dur > 0.3 else 0.0),
                    "fadeOut": max(0.20 if eff_dur > 1.0 else 0.04, min(eff_dur * 0.4, _safe_float(clip.get("fade_out", 0.20), 0.20))) if eff_dur > 0.3 else 0.0,
                }
                raw_tr = str(clip.get("transition_in") or (global_transition if idx > 0 else "")).strip()
                tr_id = _resolve_transition_id(raw_tr, known_transitions) if idx > 0 else None
                if tr_id:
                    default_tr_d = 0.65 if raw_tr.lower() in ("dissolve", "fade", "blur", "fade_white") else 0.35
                    tr_dur = _safe_float(clip.get("transition_duration", default_tr_d), default_tr_d)
                    patch["transitionIn"] = {"id": tr_id, "duration": min(tr_dur, eff_dur * 0.35), "params": {}}

                vfx: List[Dict[str, Any]] = []
                clip_fx = str(clip.get("effect") or clip.get("filter") or global_filter).strip()
                if clip_fx and (not known_effects or clip_fx in known_effects):
                    vfx.append({"id": clip_fx, "enabled": True, "params": {}})
                if vfx:
                    patch["videoEffects"] = vfx

                afx: List[Dict[str, Any]] = []
                if enhance_voice and ("concat.loudness" in known_audio or not known_audio):
                    afx.append({"id": "concat.loudness", "enabled": True, "params": {}})
                if afx:
                    patch["filters"] = afx

                cmds.append({"op": "updateClip", "clipId": cid, "patch": patch})
                cli.call("edit.apply", {"path": proj_path, "command": {"op": "batch", "commands": cmds}}, timeout=30.0)

                callout_txt = str(clip.get("callout") or "").strip()
                if callout_txt:
                    c_dur = round(min(2.0, max(0.8, eff_dur * 0.72)), 3)
                    callout_events.append((round(cursor_t + 0.05, 3), c_dur, callout_txt, str(clip.get("role") or "") == "hook"))
                sfx_kind = str(clip.get("sfx") or "").strip().lower()
                if sfx_kind in ("impact", "whoosh", "ding"):
                    sfx_events.append((round(cursor_t, 3), sfx_kind))
                cursor_t += eff_dur

            total_dur = max(0.1, cursor_t)

            # 字幕轨（按时间排序并严格截断重叠区间，杜绝同屏双字幕叠加）
            raw_subs = edl.get("subtitles") or []
            parsed_subs: List[Tuple[float, float, str]] = []
            for s in raw_subs:
                if not isinstance(s, dict) or s.get("deleted") or s.get("enabled") is False:
                    continue
                txt = str(s.get("text") or "").strip()
                if not txt:
                    continue
                st_s = max(0.0, _safe_float(s.get("start"), 0.0))
                en_s = max(st_s + 0.15, _safe_float(s.get("end"), st_s + 1.2))
                parsed_subs.append((st_s, en_s, txt))
            parsed_subs.sort(key=lambda x: x[0])
            sub_cues: List[Dict[str, Any]] = []
            for idx_s, (st_s, en_s, txt) in enumerate(parsed_subs):
                if idx_s + 1 < len(parsed_subs):
                    nxt_st = parsed_subs[idx_s + 1][0]
                    if en_s > nxt_st - 0.03:
                        en_s = max(st_s + 0.12, nxt_st - 0.03)
                sub_cues.append({"start": round(st_s, 3), "duration": round(max(0.12, en_s - st_s), 3), "text": txt})
            if sub_cues:
                look = _build_caption_look(
                    str(edl.get("subtitle_style") or edl.get("style") or "viral_yellow"),
                    is_landscape=is_landscape,
                    platform=platform,
                )
                cli.call("edit.apply", {
                    "path": proj_path,
                    "command": {"op": "placeCaptions", "look": look, "cues": sub_cues},
                }, timeout=30.0)

            # 顶部爆款标题横幅（仅三段式竖屏常驻；全屏横屏游戏/直播画面自带顶部贴片，默认不叠加防止压字）
            banner_cfg = edl.get("banner") if isinstance(edl.get("banner"), dict) else {}
            banner_end_t = 0.0
            if bool(banner_cfg.get("enabled")) and (resolved_reframe == "three_stage" or not is_landscape):
                b_title = str(banner_cfg.get("title") or edl.get("title") or "").strip()
                b_sub = str(banner_cfg.get("subtitle") or "").strip()
                if b_title:
                    b_dur = total_dur if resolved_reframe == "three_stage" else min(total_dur, 2.6)
                    banner_end_t = b_dur
                    cli.call("edit.apply", {
                        "path": proj_path,
                        "command": {
                            "op": "addTextClip",
                            "start": 0.0,
                            "duration": max(0.5, b_dur),
                            "above": True,
                            "offsetY": -0.42 if not is_landscape else -0.42,
                            "style": _build_banner_text_style(b_title, b_sub, is_landscape=is_landscape),
                        },
                    }, timeout=30.0)

            # 导演分段动态花字（严格与顶部横幅时间错峰，杜绝同屏文字重叠）
            last_callout_end = banner_end_t + 0.35 if (banner_end_t > 0.0 and resolved_reframe != "three_stage") else 0.0
            for c_st, c_dur, c_txt, c_hook in callout_events[:8]:
                if c_st < last_callout_end:
                    continue
                try:
                    cli.call("edit.apply", {
                        "path": proj_path,
                        "command": {
                            "op": "addTextClip",
                            "start": c_st,
                            "duration": c_dur,
                            "above": True,
                            "offsetX": -0.33 if is_landscape else 0.0,
                            "offsetY": -0.22 if not is_landscape else -0.30,
                            "style": _build_callout_text_style(c_txt, is_landscape=is_landscape, is_hook=c_hook),
                        },
                    }, timeout=20.0)
                    last_callout_end = c_st + c_dur + 0.5
                except Exception:
                    pass

            # 片尾总结卡片（居中展示最终战果总览与互动收尾，避免突兀结束）
            outro_cfg = edl.get("outro") if isinstance(edl.get("outro"), dict) else {}
            if bool(outro_cfg.get("enabled")):
                o_title = str(outro_cfg.get("title") or "整晚最终战果总结").strip()
                o_body = str(outro_cfg.get("body") or outro_cfg.get("subtitle") or "").strip()
                o_dur = max(2.5, min(total_dur * 0.35, _safe_float(outro_cfg.get("duration_s", 7.0), 7.0)))
                o_start = max(0.0, round(total_dur - o_dur, 3))
                if o_title or o_body:
                    o_content = f"{o_title}\n{o_body}" if (o_title and o_body) else (o_title or o_body)
                    o_style = {
                        "content": o_content,
                        "fontFamily": "Microsoft YaHei",
                        "fontSize": 0.031 if is_landscape else 0.028,
                        "fontWeight": 800.0,
                        "color": "#fff6d6",
                        "opacity": 1.0,
                        "align": "center",
                        "lineHeight": 1.42,
                        "maxWidth": 0.76 if is_landscape else 0.86,
                        "strokeColor": "#000000",
                        "strokeWidth": 0.0026,
                        "shadow": True,
                        "background": "#0b1120e6",
                        "backgroundPaddingX": 0.026,
                        "backgroundPaddingY": 0.018,
                        "backgroundRadius": 0.016,
                    }
                    try:
                        cli.call("edit.apply", {
                            "path": proj_path,
                            "command": {
                                "op": "addTextClip",
                                "start": o_start,
                                "duration": o_dur,
                                "above": True,
                                "offsetY": -0.06,
                                "style": o_style,
                            },
                        }, timeout=20.0)
                    except Exception as o_exc:
                        _log.warning("[concat_bridge] outro card skipped: %s", o_exc)

            # 导演转场/重击音效独立轨（impact / whoosh / ding）
            if sfx_events:
                try:
                    sfx_tr = cli.call("edit.apply", {"path": proj_path, "command": {"op": "addTrack", "bottom": True}}, timeout=15.0)
                    sfx_tid = str((sfx_tr or {}).get("createdId") or "")
                    sfx_mids: Dict[str, str] = {}
                    if sfx_tid:
                        for s_st, s_kind in sfx_events[:12]:
                            if s_kind not in sfx_mids:
                                wav_p = _ensure_sfx_wav(s_kind)
                                if wav_p is not None:
                                    imp_s = cli.call("media.import", {"path": proj_path, "file": str(wav_p)}, timeout=20.0)
                                    sfx_mids[s_kind] = str((imp_s or {}).get("createdId") or "")
                            s_mid = sfx_mids.get(s_kind) or ""
                            if s_mid:
                                sc = cli.call("edit.apply", {
                                    "path": proj_path,
                                    "command": {"op": "addClip", "mediaId": s_mid, "trackId": sfx_tid, "start": s_st},
                                }, timeout=15.0)
                                s_cid = str((sc or {}).get("createdId") or "")
                                if s_cid:
                                    cli.call("edit.apply", {
                                        "path": proj_path,
                                        "command": {"op": "updateClip", "clipId": s_cid, "patch": {"volume": 0.45}},
                                    }, timeout=15.0)
                except Exception as sfx_exc:
                    _log.debug("[concat_bridge] sfx track skipped: %s", sfx_exc)

            # BGM / TTS 独立音轨
            for sec_name, default_vol in (("bgm", 0.22), ("tts", 1.0)):
                sec_cfg = edl.get(sec_name) if isinstance(edl.get(sec_name), dict) else {}
                aud_p = _resolve_audio_ref(sec_cfg)
                if aud_p is None:
                    continue
                imp_a = cli.call("media.import", {"path": proj_path, "file": str(aud_p.resolve())}, timeout=30.0)
                a_mid = str(imp_a.get("createdId") or "")
                if not a_mid:
                    continue
                tr_res = cli.call("edit.apply", {"path": proj_path, "command": {"op": "addTrack", "bottom": True}}, timeout=15.0)
                a_tid = str(tr_res.get("createdId") or "")
                if not a_tid:
                    continue
                a_start = max(0.0, _safe_float(sec_cfg.get("start", 0.0), 0.0)) if sec_name == "tts" else 0.0
                ac_res = cli.call("edit.apply", {
                    "path": proj_path,
                    "command": {"op": "addClip", "mediaId": a_mid, "trackId": a_tid, "start": a_start},
                }, timeout=20.0)
                a_cid = str(ac_res.get("createdId") or "")
                if a_cid:
                    a_info = probe_media(aud_p)
                    a_dur = float(a_info.get("duration_s") or total_dur)
                    a_cmds: List[Dict[str, Any]] = []
                    if sec_name == "bgm" and a_dur > total_dur + 0.05:
                        a_cmds.append({"op": "trimClip", "clipId": a_cid, "edge": "end", "delta": -(a_dur - total_dur)})
                    a_vol = max(0.0, min(4.0, _safe_float(sec_cfg.get("volume", default_vol), default_vol)))
                    a_fade_out = max(0.2, min(total_dur * 0.4, _safe_float(sec_cfg.get("fade_out", 1.2), 1.2))) if sec_name == "bgm" else 0.05
                    a_cmds.append({"op": "updateClip", "clipId": a_cid, "patch": {"volume": a_vol, "fadeOut": a_fade_out}})
                    cli.call("edit.apply", {"path": proj_path, "command": {"op": "batch", "commands": a_cmds}}, timeout=20.0)

            _emit_progress(progress_cb, 0.25, "concat_export", "Concat GPU 管线正在渲染导出")
            exp_res = cli.call("export.run", {
                "path": proj_path,
                "output": str(part_p),
                "crf": 25 if is_proxy else 20,
                "preset": "veryfast" if is_proxy else "medium",
                "width": width,
                "height": height,
                "rateNum": fps_int,
                "rateDen": 1,
                "codec": "h264",
                "colorRange": "limited",
            }, timeout=30.0)
            job_id = str((exp_res or {}).get("job") or "")
            if not job_id:
                raise ConcatRpcError(f"Concat export.run 未返回 job ID: {exp_res}")

            while True:
                if cancel_event is not None and cancel_event.is_set():
                    try:
                        cli.call("export.cancel", {"job": job_id}, timeout=5.0)
                    except Exception:
                        pass
                    raise RuntimeError("任务已取消")
                st = cli.call("export.status", {"job": job_id}, timeout=15.0)
                state = str((st or {}).get("state") or "").lower()
                frac = max(0.0, min(1.0, _safe_float((st or {}).get("fraction"), 0.0)))
                stage = str((st or {}).get("stage") or "rendering")
                _emit_progress(progress_cb, 0.25 + 0.72 * frac, f"concat_{stage}", f"Concat GPU {stage} ({int(frac * 100)}%)")
                if state == "done":
                    break
                if state in ("failed", "cancelled"):
                    err_obj = (st or {}).get("error") or {}
                    err_msg = err_obj.get("message") if isinstance(err_obj, dict) else str(err_obj)
                    raise RuntimeError(f"Concat 导出{state}: {err_msg or '未知错误'}")
                time.sleep(0.35)

            try:
                cli.call("project.close", {"path": proj_path}, timeout=10.0)
            except Exception:
                pass

        if not part_p.is_file() or part_p.stat().st_size <= 0:
            raise RuntimeError("Concat 导出产物不存在或为空")
        probed_out = probe_media(part_p)
        if not probed_out.get("ok"):
            raise RuntimeError(f"Concat 导出产物校验失败: {probed_out.get('error')}")

        shutil.move(str(part_p), str(target_part_p))
        os.replace(str(target_part_p), str(out_p))
        _emit_progress(progress_cb, 1.0, "done", "Concat GPU 渲染完成")
        return {
            "ok": True,
            "engine": "concat",
            "output_path": str(out_p),
            "width": int(probed_out.get("width") or width),
            "height": int(probed_out.get("height") or height),
            "aspect_ratio": resolved_aspect,
            "reframe_mode": resolved_reframe,
            "duration_s": float(probed_out.get("duration_s") or total_dur),
            "duration": float(probed_out.get("duration_s") or total_dur),
            "has_video": bool(probed_out.get("has_video")),
            "has_audio": bool(probed_out.get("has_audio")),
            "size_bytes": int(probed_out.get("size_bytes") or out_p.stat().st_size),
            "encoder": "concat_gpu",
            "fallback_used": False,
            "quality": q,
            "elapsed_s": round(time.monotonic() - t0, 3),
        }
    finally:
        for p_tmp in (part_p, target_part_p):
            try:
                if p_tmp.is_file():
                    p_tmp.unlink()
            except OSError:
                pass
        shutil.rmtree(proj_dir, ignore_errors=True)


__all__ = [
    "CONCAT_RUNTIME_DIR",
    "ConcatRpcClient",
    "ConcatRpcError",
    "ConcatSidecarManager",
    "find_concat_cli",
    "get_concat_sidecar",
    "render_edl_with_concat",
    "resolve_output_dimensions",
]
