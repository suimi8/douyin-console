# -*- coding: utf-8 -*-
"""受管 AI 反代 Node.js Sidecar 生命周期与代理转发器。

统一托管两大内置 AI 反代插件的 Node.js 子进程：
1. ``claude.free.proxy``  (默认端口 8787, 入口 ``sidecar.mjs``)
2. ``mistral.pool.proxy`` (默认反代端口 8799 ``reverse_proxy.mjs`` + 任务引擎端口 8790 ``gui.mjs``)

安全与隔离约定：
- 所有运行时私有数据文件（``accounts.json`` / ``config.json`` / ``cards.txt`` /
  ``feimao_tokens.txt`` / ``cookies/`` / ``usage/`` / ``proxy_key.txt``）全部隔离在
  ``console/data/plugins/<plugin_id>/`` 下，绝不污染代码仓库。
- 所有对本机 Sidecar 的 HTTP 转发显式使用 ``httpx.AsyncClient(trust_env=False)``，
  避免宿主机全局 HTTP_PROXY / HTTPS_PROXY 劫持 ``127.0.0.1`` 回环通信。
- 仅在 127.0.0.1 回环监听；鉴权与管理员权限边界由 FastAPI 路由与 Zero-Trust 中间件双重强制执行。
"""
from __future__ import annotations

import asyncio
import collections
import csv
import io
import json
import logging
import os
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, AsyncIterator, Deque, Dict, List, Optional, Set, Tuple

import httpx

from .cryptobox import secure_file_permissions

_log = logging.getLogger("console.ai_proxy_manager")


def _notify(owner_id, level, category, title, message, payload=None, dedup_key=""):
    try:
        from console import notify_hub
        fn = getattr(notify_hub, "safe_emit", None)
        if fn:
            fn(owner_id or "", level, category, title, message, payload=payload, dedup_key=dedup_key)
        else:
            notify_hub.emit_notification(owner_id or "", level, category, title, message, payload=payload, dispatch_webhooks=False)
    except Exception:
        pass

_REPO_ROOT = Path(__file__).resolve().parent.parent
_PLUGINS_ROOT = _REPO_ROOT / "console" / "plugins"
_DEFAULT_DATA_ROOT = _REPO_ROOT / "console" / "data" / "plugins"

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

# Windows Job Object: 保证主进程崩溃 / 被 SIGKILL / 任务管理器结束时，所有受管 Sidecar
# （含 Node 反代与 Muse Chromium 子进程树）由内核自动清理，彻底杜绝孤儿进程与端口漂移。
_WIN_JOB_LOCK = threading.Lock()
_WIN_JOB_HANDLE: Optional[int] = None
_WIN_JOB_INIT_DONE = False
_WIN_KERNEL32: Any = None


def _ensure_windows_job() -> Optional[int]:
    global _WIN_JOB_HANDLE, _WIN_JOB_INIT_DONE, _WIN_KERNEL32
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
            _log.debug("[sidecar-job] init Windows Job Object skipped: %s", exc)
            _WIN_JOB_HANDLE = None
        return _WIN_JOB_HANDLE


def _assign_proc_to_windows_job(proc: subprocess.Popen) -> None:
    if os.name != "nt":
        return
    job = _ensure_windows_job()
    if not job or _WIN_KERNEL32 is None:
        return
    try:
        handle = getattr(proc, "_handle", None)
        if handle:
            _WIN_KERNEL32.AssignProcessToJobObject(job, int(handle))
    except Exception as exc:
        _log.debug("[sidecar-job] AssignProcessToJobObject ignored (pid=%s): %s", proc.pid, exc)


def _kill_pid_tree(pid: int) -> None:
    if pid <= 1 or pid == os.getpid():
        return
    try:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(pid)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=_CREATE_NO_WINDOW,
                timeout=8,
                check=False,
            )
        else:
            try:
                pgid = os.getpgid(pid)
                my_pgid = os.getpgrp()
            except ProcessLookupError:
                return
            use_pg = (pgid != my_pgid and pgid > 1)
            try:
                if use_pg:
                    os.killpg(pgid, signal.SIGTERM)
                else:
                    os.kill(pid, signal.SIGTERM)
            except ProcessLookupError:
                return
            except PermissionError:
                try:
                    os.kill(pid, signal.SIGTERM)
                except OSError:
                    return
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline:
                try:
                    os.kill(pid, 0)
                except ProcessLookupError:
                    return
                except PermissionError:
                    break
                time.sleep(0.1)
            try:
                if use_pg:
                    os.killpg(pgid, signal.SIGKILL)
                else:
                    os.kill(pid, signal.SIGKILL)
            except OSError:
                try:
                    os.kill(pid, signal.SIGKILL)
                except OSError:
                    pass
    except Exception:
        pass


def _pid_matches_sidecar(pid: int, cmd_hint: str = "") -> bool:
    """确认 PID 仍存活且其可执行名/命令行属于受管 Sidecar（node / python），防止误杀复用 PID。"""
    if pid <= 1 or pid == os.getpid():
        return False
    hint = (cmd_hint or "").strip().lower()
    hint_stem = Path(hint).stem if hint else ""
    expected_tokens = {"node", "python", "python3"}
    if hint_stem and len(hint_stem) >= 3:
        expected_tokens.add(hint_stem)

    if os.name == "nt":
        try:
            r = subprocess.run(
                ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=_CREATE_NO_WINDOW,
                timeout=5,
                check=False,
            )
            out = (r.stdout or "").strip()
            if not out or out.startswith("INFO:"):
                return False
            for row in csv.reader(io.StringIO(out)):
                if len(row) >= 2 and row[1].strip() == str(pid):
                    image = row[0].strip().lower()
                    return any(tok in image for tok in expected_tokens)
            return False
        except Exception:
            return False

    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return False
    except OSError:
        return False

    proc_cmdline = Path(f"/proc/{pid}/cmdline")
    if proc_cmdline.is_file():
        try:
            raw = proc_cmdline.read_bytes().replace(b"\x00", b" ").decode("utf-8", errors="replace").lower()
            return any(tok in raw for tok in expected_tokens)
        except Exception:
            pass
    try:
        r = subprocess.run(
            ["ps", "-p", str(pid), "-o", "comm=,args="],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
            check=False,
        )
        line = (r.stdout or "").strip().lower()
        return bool(line) and any(tok in line for tok in expected_tokens)
    except Exception:
        return False


def _new_sidecar_http_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        trust_env=False,
        limits=httpx.Limits(max_keepalive_connections=20, max_connections=50),
        timeout=httpx.Timeout(connect=10.0, read=120.0, write=30.0, pool=10.0),
    )


def _find_node_bin() -> str:
    node = shutil.which("node")
    if node:
        return node
    for cand in (
        r"C:\Program Files\nodejs\node.exe",
        r"C:\Program Files (x86)\nodejs\node.exe",
    ):
        if Path(cand).is_file():
            return cand
    raise RuntimeError("未检测到 Node.js 可执行文件，请先安装 Node.js >= 20")


_HUB_SUBDIR_MAP = {
    "claude-free-proxy": "claude",
    "claude": "claude",
    "mistral-pool-proxy": "mistral",
    "mistral": "mistral",
    "muse-pool-proxy": "muse",
    "muse": "muse",
}


def _find_chromium_bin(configured: str = "") -> str:
    """跨平台探测可用 Chromium/Chrome/Edge 可执行文件（优先使用用户显式配置与 Playwright Chromium）。"""
    cands: List[str] = []
    if configured and configured.strip():
        cands.append(configured.strip())
    if os.name == "nt":
        local_app = os.environ.get("LOCALAPPDATA", "")
        prog_files = os.environ.get("PROGRAMFILES", r"C:\Program Files")
        prog_x86 = os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)")
        cands.extend([
            str(Path(prog_files) / "Google" / "Chrome" / "Application" / "chrome.exe"),
            str(Path(prog_x86) / "Google" / "Chrome" / "Application" / "chrome.exe"),
            str(Path(local_app) / "Google" / "Chrome" / "Application" / "chrome.exe") if local_app else "",
            str(Path(prog_files) / "Microsoft" / "Edge" / "Application" / "msedge.exe"),
            str(Path(prog_x86) / "Microsoft" / "Edge" / "Application" / "msedge.exe"),
        ])
        if local_app:
            pw_root = Path(local_app) / "ms-playwright"
            if pw_root.is_dir():
                for ch in sorted(pw_root.glob("chromium-*/chrome-win64/chrome.exe"), reverse=True):
                    cands.append(str(ch))
                for ch in sorted(pw_root.glob("chromium-*/chrome-win/chrome.exe"), reverse=True):
                    cands.append(str(ch))
    else:
        cands.extend([
            "/usr/bin/chromium",
            "/usr/bin/chromium-browser",
            "/usr/bin/google-chrome",
            "/snap/bin/chromium",
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        ])
    cands.extend(["chromium", "chromium-browser", "google-chrome", "google-chrome-stable", "chrome", "msedge"])
    for c in cands:
        if not c:
            continue
        if os.path.isfile(c):
            return c
        found = shutil.which(c)
        if found:
            return found
    return ""


def _build_python_env(runtime_dir: Path, extra: Dict[str, str]) -> Dict[str, str]:
    env: Dict[str, str] = {}
    for key in _SAFE_SIDECAR_ENV_KEYS:
        val = os.environ.get(key)
        if val is not None:
            env[key] = val
    src_dir = (runtime_dir / "src").resolve()
    py_paths = [str(src_dir)] if src_dir.is_dir() else [str(runtime_dir.resolve())]
    existing = os.environ.get("PYTHONPATH", "")
    if existing:
        py_paths.append(existing)
    env["PYTHONPATH"] = os.pathsep.join(py_paths)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUNBUFFERED"] = "1"
    env.update(extra)
    return env


def _ensure_installed_node_modules() -> None:
    """确保 console/plugins/installed/node_modules 包含公共 ESM 依赖 (undici)，
    即使 ai-proxy-hub 被卸载重装，Node ESM 向上遍历父目录依然可秒级解析依赖。"""
    src = _DEFAULT_DATA_ROOT / "node_modules"
    dst = _PLUGINS_ROOT / "installed" / "node_modules"
    if src.is_dir() and not dst.is_dir():
        try:
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copytree(src, dst)
        except Exception:
            pass


def _resolve_runtime_dir(slug: str) -> Path:
    _ensure_installed_node_modules()
    sub = _HUB_SUBDIR_MAP.get(slug)
    if sub:
        for bucket in ("installed", "market"):
            p = _PLUGINS_ROOT / bucket / "ai-proxy-hub" / "runtime" / sub
            if p.is_dir():
                return p
    for bucket in ("installed", "market"):
        p = _PLUGINS_ROOT / bucket / slug / "runtime"
        if p.is_dir():
            return p
    raise FileNotFoundError(f"找不到插件 {slug} 的 runtime 目录")


_SAFE_SIDECAR_ENV_KEYS = (
    "PATH",
    "SYSTEMROOT",
    "COMSPEC",
    "PATHEXT",
    "WINDIR",
    "TEMP",
    "TMP",
    "HOME",
    "USERPROFILE",
    "APPDATA",
    "LOCALAPPDATA",
    "LANG",
    "LC_ALL",
    "TZ",
    "NODE_ENV",
    "NODE_OPTIONS",
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "NO_PROXY",
    "http_proxy",
    "https_proxy",
    "all_proxy",
    "no_proxy",
)


def _build_node_env(runtime_dir: Path, extra: Dict[str, str]) -> Dict[str, str]:
    _ensure_installed_node_modules()
    env: Dict[str, str] = {}
    for key in _SAFE_SIDECAR_ENV_KEYS:
        val = os.environ.get(key)
        if val is not None:
            env[key] = val
    node_paths: List[str] = []
    for cand in (
        runtime_dir / "node_modules",
        _PLUGINS_ROOT / "installed" / "node_modules",
        _PLUGINS_ROOT / "installed" / runtime_dir.parent.name / "runtime" / "node_modules",
        _DEFAULT_DATA_ROOT / "node_modules",
    ):
        if cand.is_dir():
            s = str(cand.resolve())
            if s not in node_paths:
                node_paths.append(s)
    existing_np = os.environ.get("NODE_PATH", "")
    if existing_np:
        node_paths.append(existing_np)
    if node_paths:
        env["NODE_PATH"] = os.pathsep.join(node_paths)
    env.update(extra)
    return env


def _is_port_free(host: str, port: int) -> bool:
    """检查回环端口是否真正空闲：先探测监听，再执行独占 bind 校验（规避 Windows 保留端口段/复用）。"""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.settimeout(0.3)
            if probe.connect_ex((host, port)) == 0:
                return False
    except OSError:
        return False
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            s.bind((host, port))
            return True
    except OSError:
        return False


def _choose_free_port(
    host: str,
    preferred: int,
    step: int = 1,
    max_tries: int = 15,
    *,
    exclude: Optional[Set[int]] = None,
    min_port: int = 1024,
    max_port: int = 65535,
) -> int:
    blocked: Set[int] = set(exclude) if exclude else set()
    lo = max(1024, int(min_port))
    hi = min(65535, int(max_port))
    seen: Set[int] = set()
    candidates: List[int] = []
    for i in range(max_tries):
        cand = preferred + i * step
        if lo <= cand <= hi and cand not in seen:
            seen.add(cand)
            candidates.append(cand)
    if lo <= preferred <= hi and step != 0:
        for i in range(1, max_tries):
            cand = preferred - i * step
            if lo <= cand <= hi and cand not in seen:
                seen.add(cand)
                candidates.append(cand)
    for cand in candidates:
        if cand in blocked:
            continue
        if _is_port_free(host, cand):
            return cand
    raise RuntimeError(
        f"端口 {preferred} 及邻近区间 [{lo}..{hi}] 无可用空闲端口（排除: {sorted(blocked)}）"
    )


def _kill_process_tree(proc: Optional[subprocess.Popen]) -> None:
    if proc is None:
        return
    pid = proc.pid
    if proc.poll() is not None:
        return
    try:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(pid)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=_CREATE_NO_WINDOW,
                timeout=8,
                check=False,
            )
        else:
            pgid = os.getpgid(pid)
            use_pg = (pgid != os.getpgrp() and pgid > 1)
            try:
                if use_pg:
                    os.killpg(pgid, signal.SIGTERM)
                else:
                    os.kill(pid, signal.SIGTERM)
            except ProcessLookupError:
                return
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                try:
                    if use_pg:
                        os.killpg(pgid, signal.SIGKILL)
                    else:
                        os.kill(pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass
    try:
        proc.wait(timeout=3)
    except Exception:
        pass


class _ManagedProc:
    """带线程安全日志环形缓冲、PID 落盘防孤儿与 Windows Job Object 托管的单个受管子进程句柄。"""

    def __init__(self, name: str, max_logs: int = 240, *, pid_dir: Optional[Path] = None) -> None:
        self.name = name
        self.proc: Optional[subprocess.Popen] = None
        self.started_at: Optional[float] = None
        self.last_exit_code: Optional[int] = None
        self.last_error: str = ""
        self._stopping: bool = False
        self._logs: Deque[str] = collections.deque(maxlen=max_logs)
        self._log_lock = threading.Lock()
        self._reader_thread: Optional[threading.Thread] = None
        self._pid_dir: Path = (pid_dir if pid_dir is not None else _DEFAULT_DATA_ROOT).resolve()

    @property
    def pid_file(self) -> Path:
        return self._pid_dir / f"{self.name}.pid"

    def _write_pid_file(self, pid: int, cmd: List[str]) -> None:
        try:
            self._pid_dir.mkdir(parents=True, exist_ok=True)
            cmd_hint = Path(cmd[0]).name if cmd else self.name
            payload = {
                "pid": int(pid),
                "cmd_hint": cmd_hint,
                "created_at": float(self.started_at or time.time()),
            }
            pf = self.pid_file
            tmp = pf.with_suffix(".pid.tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            os.replace(str(tmp), str(pf))
        except Exception as exc:
            _log.debug("[sidecar-pid] write %s failed: %s", self.name, exc)

    def _remove_pid_file(self) -> None:
        try:
            pf = self.pid_file
            if pf.is_file():
                pf.unlink()
        except OSError:
            pass

    def cleanup_stale_pid(self) -> bool:
        """检查残留 PID 文件：若旧 Sidecar 仍存活则整树清理，避免端口漂移或 Chromium Profile 锁死。"""
        pf = self.pid_file
        if not pf.is_file():
            return False
        killed = False
        try:
            raw = json.loads(pf.read_text(encoding="utf-8"))
            pid = int(raw.get("pid") or 0) if isinstance(raw, dict) else 0
            cmd_hint = str(raw.get("cmd_hint") or "") if isinstance(raw, dict) else ""
            if pid > 1 and pid != os.getpid() and (self.proc is None or self.proc.pid != pid):
                if _pid_matches_sidecar(pid, cmd_hint):
                    _log.warning(
                        "[sidecar-pid] 检测到残留孤儿进程 %s (pid=%d, cmd=%s)，正在整树清理",
                        self.name, pid, cmd_hint,
                    )
                    _kill_pid_tree(pid)
                    killed = True
        except Exception as exc:
            _log.debug("[sidecar-pid] cleanup_stale_pid(%s) ignored: %s", self.name, exc)
        finally:
            self._remove_pid_file()
        return killed

    def is_running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    @property
    def pid(self) -> Optional[int]:
        if self.is_running() and self.proc is not None:
            return self.proc.pid
        return None

    def recent_logs(self, limit: int = 80) -> List[str]:
        with self._log_lock:
            items = list(self._logs)
        return items[-max(1, limit):]

    def _append_log(self, line: str) -> None:
        text = line.rstrip("\r\n")
        if not text:
            return
        with self._log_lock:
            self._logs.append(text)

    def spawn(self, cmd: List[str], cwd: Path, env: Dict[str, str]) -> None:
        self.stop()
        self.cleanup_stale_pid()
        self._stopping = False
        self.last_error = ""
        self.last_exit_code = None
        kwargs: Dict[str, Any] = {
            "cwd": str(cwd),
            "env": env,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.STDOUT,
            "stdin": subprocess.DEVNULL,
            "bufsize": 1,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
        }
        if os.name == "nt":
            kwargs["creationflags"] = _CREATE_NO_WINDOW
        else:
            kwargs["start_new_session"] = True
        proc = subprocess.Popen(cmd, **kwargs)
        _assign_proc_to_windows_job(proc)
        self.proc = proc
        self.started_at = time.time()
        self._write_pid_file(proc.pid, cmd)

        def _pump() -> None:
            stream = proc.stdout
            if stream is None:
                return
            try:
                for line in stream:
                    self._append_log(line)
            except Exception:
                pass
            finally:
                try:
                    stream.close()
                except Exception:
                    pass
                try:
                    rc = proc.wait(timeout=1)
                    self.last_exit_code = rc
                    if not self._stopping:
                        tail = " | ".join(self.recent_logs(4))
                        _notify(
                            "", "error", "ai_proxy",
                            f"AI 反代进程异常退出 ({self.name})",
                            f"Sidecar {self.name} 意外终止 (exit={rc})：{tail[:180] or '无日志'}",
                            payload={"sidecar": self.name, "exit_code": rc},
                            dedup_key=f"proxy_err:{self.name}",
                        )
                except Exception:
                    pass

        t = threading.Thread(target=_pump, name=f"sidecar-log-{self.name}", daemon=True)
        t.start()
        self._reader_thread = t

    def stop(self) -> None:
        self._stopping = True
        proc = self.proc
        if proc is not None:
            _kill_process_tree(proc)
            self.last_exit_code = proc.poll()
            self.proc = None
        reader = self._reader_thread
        if reader is not None and reader.is_alive() and reader is not threading.current_thread():
            try:
                reader.join(timeout=1.5)
            except Exception:
                pass
        self._reader_thread = None
        if proc is not None and proc.stdout is not None and not getattr(proc.stdout, "closed", False):
            try:
                proc.stdout.close()
            except Exception:
                pass
        self._remove_pid_file()


async def _wait_http_ready(
    url: str,
    timeout_s: float = 12.0,
    proc: Optional[_ManagedProc] = None,
    headers: Optional[Dict[str, str]] = None,
) -> Tuple[bool, str]:
    deadline = time.monotonic() + timeout_s
    last_err = ""
    async with httpx.AsyncClient(trust_env=False, timeout=2.0) as client:
        while time.monotonic() < deadline:
            if proc is not None and not proc.is_running():
                tail = " | ".join(proc.recent_logs(6))
                return False, f"子进程提前退出 (code={proc.last_exit_code}): {tail}"
            try:
                r = await client.get(url, headers=headers)
                if r.status_code < 500:
                    return True, ""
                last_err = f"HTTP {r.status_code}"
            except Exception as exc:
                last_err = f"{type(exc).__name__}: {exc}"
            await asyncio.sleep(0.25)
    return False, last_err or "探活超时"


# ==============================================================================
# Claude Free Proxy Sidecar
# ==============================================================================
class ClaudeSidecar:
    """托管 ``claude-free-proxy`` 的 Node Sidecar。"""

    def __init__(
        self,
        *,
        data_dir: Optional[Path] = None,
        runtime_dir: Optional[Path] = None,
        port: int = 8787,
    ) -> None:
        self.plugin_id = "claude.free.proxy"
        self.slug = "claude-free-proxy"
        self.host = "127.0.0.1"
        self.port = int(port)
        self.data_dir = (data_dir or (_DEFAULT_DATA_ROOT / self.plugin_id)).resolve()
        self._runtime_override = runtime_dir.resolve() if runtime_dir else None
        self._proc = _ManagedProc("claude", pid_dir=None if data_dir is None else self.data_dir)
        self._lock = asyncio.Lock()
        self._http_client: Optional[httpx.AsyncClient] = None

    def _get_http_client(self) -> httpx.AsyncClient:
        if self._http_client is None or self._http_client.is_closed:
            self._http_client = _new_sidecar_http_client()
        return self._http_client

    async def _close_http_client(self) -> None:
        client = self._http_client
        self._http_client = None
        if client is not None and not client.is_closed:
            try:
                await client.aclose()
            except Exception:
                pass

    @property
    def runtime_dir(self) -> Path:
        if self._runtime_override is not None:
            return self._runtime_override
        return _resolve_runtime_dir(self.slug)

    @property
    def base_url(self) -> str:
        return f"http://{self.host}:{self.port}"

    def _read_config(self) -> Dict[str, Any]:
        cfg_file = self.data_dir / "config.json"
        if not cfg_file.is_file():
            return {}
        try:
            return json.loads(cfg_file.read_text(encoding="utf-8"))
        except Exception:
            return {}

    def _ensure_admin_key_in_config(self) -> Optional[str]:
        cfg_file = self.data_dir / "config.json"
        if not cfg_file.is_file():
            return None
        try:
            cfg = json.loads(cfg_file.read_text(encoding="utf-8"))
        except Exception:
            return None
        keys = cfg.get("keys")
        if not isinstance(keys, list):
            keys = []
            cfg["keys"] = keys
        for k in keys:
            if isinstance(k, dict) and k.get("role") == "admin" and k.get("enabled", True) and k.get("key"):
                return str(k["key"])
        new_key = "sk-" + secrets.token_hex(18)
        new_id = "k_" + secrets.token_hex(4)
        keys.append({
            "id": new_id,
            "name": "管理 Key (控制台托管)",
            "role": "admin",
            "key": new_key,
            "enabled": True,
            "createdAt": int(time.time() * 1000),
            "expiresAt": None,
            "models": [],
            "rpm": 0,
            "tpm": 0,
            "ipWhitelist": [],
            "quota": {"limitTokens": 0, "usedTokens": 0, "limitRequests": 0, "usedRequests": 0},
        })
        tmp = cfg_file.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        tmp.replace(cfg_file)
        secure_file_permissions(cfg_file)
        return new_key

    def get_admin_key(self) -> str:
        cfg = self._read_config()
        keys = cfg.get("keys") or []
        for k in keys:
            if isinstance(k, dict) and k.get("role") == "admin" and k.get("enabled", True) and k.get("key"):
                return str(k["key"])
        ensured = self._ensure_admin_key_in_config()
        return ensured or ""

    def get_inference_key(self) -> str:
        cfg = self._read_config()
        keys = cfg.get("keys") or []
        for k in keys:
            if isinstance(k, dict) and k.get("role") != "admin" and k.get("enabled", True) and k.get("key"):
                return str(k["key"])
        return self.get_admin_key()

    def is_admin_key_id(self, key_id: str) -> bool:
        cfg = self._read_config()
        for k in cfg.get("keys") or []:
            if isinstance(k, dict) and str(k.get("id") or "") == str(key_id):
                return k.get("role") == "admin"
        return False

    def accounts_count(self) -> int:
        accts_file = self.data_dir / "accounts.json"
        if not accts_file.is_file():
            return 0
        try:
            raw = json.loads(accts_file.read_text(encoding="utf-8"))
            if isinstance(raw, dict) and isinstance(raw.get("accounts"), list):
                return len(raw["accounts"])
            if isinstance(raw, list):
                return len(raw)
        except Exception:
            pass
        return 0

    def offline_list_accounts(self) -> Dict[str, Any]:
        accts_file = self.data_dir / "accounts.json"
        accts: List[Dict[str, Any]] = []
        if accts_file.is_file():
            try:
                raw = json.loads(accts_file.read_text(encoding="utf-8"))
                rows = raw.get("accounts") if isinstance(raw, dict) else raw
                if isinstance(rows, list):
                    for a in rows:
                        if not isinstance(a, dict):
                            continue
                        accts.append({
                            "id": str(a.get("id") or ""),
                            "label": str(a.get("label") or a.get("id") or ""),
                            "org": str(a.get("org") or ""),
                            "enabled": a.get("enabled", True) is not False,
                            "source": str(a.get("source") or "manual"),
                            "has_cf_clearance": "cf_clearance=" in str(a.get("cookie") or ""),
                        })
            except Exception:
                pass
        return {"accounts": accts, "offline": True}

    def offline_add_account(self, body: Dict[str, Any]) -> Dict[str, Any]:
        """反代未启动时直接将首个/新增 Claude 账号原子写入 accounts.json。"""
        sk = str(body.get("sessionKey") or body.get("session_key") or "").strip()
        cookie = str(body.get("cookie") or "").strip()
        if not sk and cookie:
            import re as _re
            m = _re.search(r"sessionKey=([^;\s]+)", cookie)
            if m:
                sk = m.group(1).strip()
        if not sk:
            raise ValueError("缺少 sessionKey（需以 sk-ant-sid 开头，或提供含 sessionKey= 的 Cookie）")
        org = str(body.get("org") or "").strip()
        label = str(body.get("label") or f"claude-{secrets.token_hex(3)}").strip()
        self.data_dir.mkdir(parents=True, exist_ok=True)
        accts_file = self.data_dir / "accounts.json"
        doc: Dict[str, Any] = {"strategy": "least-loaded", "accounts": []}
        if accts_file.is_file():
            try:
                raw = json.loads(accts_file.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    doc = raw
                    if not isinstance(doc.get("accounts"), list):
                        doc["accounts"] = []
                elif isinstance(raw, list):
                    doc["accounts"] = raw
            except Exception:
                pass
        aid = "acc_" + secrets.token_hex(5)
        rec = {
            "id": aid,
            "label": label,
            "sessionKey": sk,
            "cookie": cookie,
            "org": org,
            "enabled": True,
            "source": "manual",
            "createdAt": int(time.time() * 1000),
        }
        doc["accounts"].append(rec)
        tmp = accts_file.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        tmp.replace(accts_file)
        secure_file_permissions(accts_file)
        return {"ok": True, "offline": True, "account": {"id": aid, "label": label, "org": org, "enabled": True}}

    def status(self) -> Dict[str, Any]:
        rt_ok = False
        rt_path = ""
        try:
            rt = self.runtime_dir
            rt_ok = (rt / "sidecar.mjs").is_file()
            rt_path = str(rt)
        except Exception:
            pass
        cfg = self._read_config()
        keys = cfg.get("keys") or []
        accts_count = self.accounts_count()
        return {
            "service": "claude.free.proxy",
            "running": self._proc.is_running(),
            "pid": self._proc.pid,
            "host": self.host,
            "port": self.port,
            "base_url": f"{self.base_url}/v1",
            "openai_base_url": f"{self.base_url}/v1",
            "anthropic_base_url": self.base_url,
            "data_dir": str(self.data_dir),
            "runtime_ready": rt_ok,
            "runtime_dir": rt_path,
            "started_at": self._proc.started_at,
            "last_exit_code": self._proc.last_exit_code,
            "last_error": self._proc.last_error,
            "accounts_count": accts_count,
            "keys_count": len(keys),
            "logs_tail": self._proc.recent_logs(40),
        }

    async def start(self, port: Optional[int] = None, *, allow_empty: bool = False) -> Dict[str, Any]:
        async with self._lock:
            if not allow_empty and self.accounts_count() <= 0:
                raise ValueError("Claude 号池尚未绑定任何账号，请先导入账号或从本机目录迁移后再启动反代")
            if port is not None and int(port) > 0:
                new_port = int(port)
                if new_port != self.port and self._proc.is_running():
                    await asyncio.to_thread(self._proc.stop)
                self.port = new_port
            if self._proc.is_running():
                return self.status()

            if await asyncio.to_thread(self._proc.cleanup_stale_pid):
                await asyncio.sleep(0.25)

            if not _is_port_free(self.host, self.port):
                alt = _choose_free_port(self.host, self.port, step=1, exclude={8790, 8799})
                _log.warning("[claude-sidecar] 端口 %d 已被本机其他进程占用，自动顺延至 %d", self.port, alt)
                self.port = alt

            self.data_dir.mkdir(parents=True, exist_ok=True)
            rt = self.runtime_dir
            entry = rt / "sidecar.mjs"
            if not entry.is_file():
                raise RuntimeError(f"Claude Sidecar 入口不存在: {entry}")
            node_bin = _find_node_bin()
            env = _build_node_env(rt, {
                "HOST": self.host,
                "PORT": str(self.port),
                "DATA_DIR": str(self.data_dir),
                "GATEWAY_UPDATE_CHECK": "0",
            })
            await asyncio.to_thread(self._proc.spawn, [node_bin, str(entry)], rt, env)
            ok, err = await _wait_http_ready(f"{self.base_url}/readyz", timeout_s=14.0, proc=self._proc)
            if not ok:
                self._proc.last_error = err
                await asyncio.to_thread(self._proc.stop)
                _notify("", "error", "ai_proxy", "Claude 反代启动失败", str(err)[:200], payload={"sidecar": "claude"}, dedup_key="proxy_err:claude")
                raise RuntimeError(f"Claude 反代启动失败: {err}")
            self._ensure_admin_key_in_config()
            _log.info("[claude-sidecar] started on %s (pid=%s)", self.base_url, self._proc.pid)
            return self.status()

    async def stop(self) -> Dict[str, Any]:
        async with self._lock:
            await self._close_http_client()
            await asyncio.to_thread(self._proc.stop)
            _log.info("[claude-sidecar] stopped")
            return self.status()

    async def restart(self, port: Optional[int] = None) -> Dict[str, Any]:
        await self.stop()
        return await self.start(port=port)

    async def ensure_running(self) -> None:
        if not self._proc.is_running():
            await self.start()

    def _auth_headers(self, use_admin: bool = True, extra: Optional[Dict[str, str]] = None) -> Dict[str, str]:
        headers: Dict[str, str] = {}
        key = self.get_admin_key() if use_admin else self.get_inference_key()
        if key:
            headers["Authorization"] = f"Bearer {key}"
        if extra:
            headers.update(extra)
        return headers

    async def request(
        self,
        method: str,
        path: str,
        *,
        params: Optional[Dict[str, Any]] = None,
        json_body: Any = None,
        raw_body: Optional[bytes] = None,
        content_type: Optional[str] = None,
        use_admin: bool = True,
        timeout: float = 120.0,
        auto_start: bool = True,
    ) -> Tuple[int, Dict[str, str], bytes]:
        if auto_start:
            await self.ensure_running()
        elif not self._proc.is_running():
            return 503, {"content-type": "application/json"}, json.dumps(
                {"error": {"message": "Claude 反代服务未启动，请先点击「启动服务」"}}
            ).encode("utf-8")

        url = f"{self.base_url}{path}"
        headers = self._auth_headers(use_admin=use_admin)
        if content_type:
            headers["Content-Type"] = content_type
        client = self._get_http_client()
        resp = await client.request(
            method.upper(),
            url,
            params=params,
            json=json_body if raw_body is None else None,
            content=raw_body,
            headers=headers,
            timeout=timeout,
        )
        out_headers = {
            k.lower(): v
            for k, v in resp.headers.items()
            if k.lower() in ("content-type", "retry-after", "x-request-id")
        }
        return resp.status_code, out_headers, resp.content

    async def stream_request(
        self,
        method: str,
        path: str,
        *,
        params: Optional[Dict[str, Any]] = None,
        json_body: Any = None,
        use_admin: bool = False,
        timeout: float = 300.0,
    ) -> AsyncIterator[bytes]:
        try:
            await self.ensure_running()
            url = f"{self.base_url}{path}"
            headers = self._auth_headers(use_admin=use_admin)
            client = self._get_http_client()
            async with client.stream(
                method.upper(),
                url,
                params=params,
                json=json_body,
                headers=headers,
                timeout=timeout,
            ) as resp:
                if resp.status_code >= 400:
                    body = await resp.aread()
                    err_text = body.decode("utf-8", errors="replace")
                    yield f"data: {json.dumps({'error': {'status': resp.status_code, 'message': err_text}}, ensure_ascii=False)}\n\n".encode("utf-8")
                    yield b"data: [DONE]\n\n"
                    return
                async for chunk in resp.aiter_bytes():
                    if chunk:
                        yield chunk
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            _log.warning("[claude-sidecar] stream_request error (%s %s): %s", method, path, exc)
            yield f"data: {json.dumps({'error': {'message': f'Claude 反代流式通信中断: {exc}'}}, ensure_ascii=False)}\n\n".encode("utf-8")
            yield b"data: [DONE]\n\n"

    async def sync_to_llm_registry(self, reg: Any) -> Dict[str, Any]:
        if reg is None:
            raise RuntimeError("控制台 LLMRegistry 未就绪")
        await self.ensure_running()
        pid = "claude_free_proxy"
        base_url = f"{self.base_url}/v1"
        p = reg.get_provider(pid)
        if not p:
            await reg.add_provider(
                "Claude 反代网关 (内置插件)",
                base_url,
                kind="openai_compatible",
                provider_id=pid,
                note=f"内置插件 claude.free.proxy 本地网关 (端口 {self.port})",
                enabled=True,
                probe_mode="chat",
            )
        else:
            await reg.update_provider(pid, {"base_url": base_url, "enabled": True})

        # 读取可用模型列表
        models_to_add = [
            ("claude-sonnet-4-5", "Claude Sonnet 4.5 (反代)", 95),
            ("claude-opus-4-5", "Claude Opus 4.5 (反代)", 90),
            ("claude-haiku-4-5", "Claude Haiku 4.5 (反代)", 85),
        ]
        try:
            code, _, body = await self.request("GET", "/v1/models", use_admin=False, timeout=10.0)
            if code == 200:
                data = json.loads(body.decode("utf-8"))
                fetched = [m.get("id") for m in (data.get("data") or []) if isinstance(m, dict) and m.get("id")]
                if fetched:
                    models_to_add = [
                        (mid, f"{mid} (Claude 反代)", max(50, 100 - idx * 5))
                        for idx, mid in enumerate(fetched[:12])
                    ]
        except Exception:
            pass

        existing = {m["model_name"] for m in reg.list_models(pid, with_stats=False)}
        added_models: List[str] = []
        for mid, display, prio in models_to_add:
            if mid not in existing:
                await reg.add_model(
                    pid,
                    mid,
                    display_name=display,
                    enabled=True,
                    priority=prio,
                    max_tokens=4096,
                    temperature=0.6,
                    note="来自内置 claude.free.proxy 插件",
                )
                added_models.append(mid)

        key = self.get_inference_key()
        cred_synced = False
        if key:
            existing_creds = reg.list_credentials(pid)
            matched = next(
                (c for c in existing_creds if c.get("label") == "Claude-Proxy-Plugin-Key" or c.get("secret_tail") == key[-4:]),
                None,
            )
            if matched:
                await reg.replace_credential(matched["id"], key)
            else:
                await reg.add_credential(pid, key, label="Claude-Proxy-Plugin-Key")
            cred_synced = True

        return {
            "ok": True,
            "provider_id": pid,
            "base_url": base_url,
            "added_models": added_models,
            "credential_synced": cred_synced,
        }

    async def import_from_local_dir(self, source_dir: str) -> Dict[str, Any]:
        src = Path(source_dir).expanduser().resolve()
        if not src.is_dir():
            raise FileNotFoundError(f"源目录不存在: {src}")
        self.data_dir.mkdir(parents=True, exist_ok=True)
        was_running = self._proc.is_running()
        if was_running:
            await self.stop()

        copied: List[str] = []
        ts = time.strftime("%Y%m%d_%H%M%S")
        backup_dir = self.data_dir / f"_backup_{ts}"
        for fname in ("accounts.json", "config.json"):
            s_file = src / fname
            if not s_file.is_file():
                continue
            d_file = self.data_dir / fname
            if d_file.is_file():
                backup_dir.mkdir(parents=True, exist_ok=True)
                shutil.copy2(d_file, backup_dir / fname)
            shutil.copy2(s_file, d_file)
            secure_file_permissions(d_file)
            copied.append(fname)

        for dname in ("usage", "logs"):
            s_dir = src / dname
            if s_dir.is_dir():
                shutil.copytree(s_dir, self.data_dir / dname, dirs_exist_ok=True)
                copied.append(f"{dname}/")

        # 迁移完强制确保有 admin key（兼容旧 config.json）
        self._ensure_admin_key_in_config()
        if was_running:
            await self.start()
        return {
            "ok": True,
            "source_dir": str(src),
            "data_dir": str(self.data_dir),
            "copied": copied,
            "restarted": was_running,
        }


# ==============================================================================
# Mistral Pool Proxy Sidecar (reverse_proxy :8799 + gui engine :8790)
# ==============================================================================
class MistralSidecar:
    """托管 Mistral 反代池 (``reverse_proxy.mjs``) 与任务引擎 (``gui.mjs``) 双子进程。"""

    def __init__(
        self,
        *,
        data_dir: Optional[Path] = None,
        runtime_dir: Optional[Path] = None,
        proxy_port: int = 8799,
        gui_port: int = 8790,
    ) -> None:
        self.plugin_id = "mistral.pool.proxy"
        self.slug = "mistral-pool-proxy"
        self.host = "127.0.0.1"
        self.proxy_port = int(proxy_port)
        self.gui_port = int(gui_port)
        self.data_dir = (data_dir or (_DEFAULT_DATA_ROOT / self.plugin_id)).resolve()
        self._runtime_override = runtime_dir.resolve() if runtime_dir else None
        _pid_dir = None if data_dir is None else self.data_dir
        self._proxy_proc = _ManagedProc("mistral-proxy", pid_dir=_pid_dir)
        self._gui_proc = _ManagedProc("mistral-gui", pid_dir=_pid_dir)
        self._lock = asyncio.Lock()
        self._http_client: Optional[httpx.AsyncClient] = None

    def _get_http_client(self) -> httpx.AsyncClient:
        if self._http_client is None or self._http_client.is_closed:
            self._http_client = _new_sidecar_http_client()
        return self._http_client

    async def _close_http_client(self) -> None:
        client = self._http_client
        self._http_client = None
        if client is not None and not client.is_closed:
            try:
                await client.aclose()
            except Exception:
                pass

    @property
    def runtime_dir(self) -> Path:
        if self._runtime_override is not None:
            return self._runtime_override
        return _resolve_runtime_dir(self.slug)

    @property
    def proxy_base_url(self) -> str:
        return f"http://{self.host}:{self.proxy_port}"

    @property
    def gui_base_url(self) -> str:
        return f"http://{self.host}:{self.gui_port}"

    def ensure_proxy_key(self) -> str:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        kf = self.data_dir / "proxy_key.txt"
        if kf.is_file():
            val = kf.read_text(encoding="utf-8", errors="replace").strip()
            if val:
                return val
        key = "sk-mistral-" + secrets.token_hex(16)
        kf.write_text(key + "\n", encoding="utf-8")
        secure_file_permissions(kf)
        return key

    def get_proxy_key(self) -> str:
        kf = self.data_dir / "proxy_key.txt"
        if kf.is_file():
            val = kf.read_text(encoding="utf-8", errors="replace").strip()
            if val:
                return val
        return self.ensure_proxy_key()

    def _auth_headers(self, extra: Optional[Dict[str, str]] = None) -> Dict[str, str]:
        headers: Dict[str, str] = {}
        if extra:
            headers.update(extra)
        headers["Authorization"] = f"Bearer {self.get_proxy_key()}"
        return headers

    def status(self) -> Dict[str, Any]:
        rt_ok = False
        rt_path = ""
        try:
            rt = self.runtime_dir
            rt_ok = (rt / "reverse_proxy.mjs").is_file() and (rt / "gui.mjs").is_file()
            rt_path = str(rt)
        except Exception:
            pass
        accts_count = 0
        pro_count = 0
        af = self.data_dir / "accounts.json"
        if af.is_file():
            try:
                raw = json.loads(af.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    accts_count = len(raw)
                    pro_count = sum(1 for v in raw.values() if isinstance(v, dict) and v.get("pro") is True)
            except Exception:
                pass
        return {
            "service": "mistral.pool.proxy",
            "running": self._proxy_proc.is_running() or self._gui_proc.is_running(),
            "proxy_running": self._proxy_proc.is_running(),
            "gui_running": self._gui_proc.is_running(),
            "proxy_pid": self._proxy_proc.pid,
            "gui_pid": self._gui_proc.pid,
            "host": self.host,
            "proxy_port": self.proxy_port,
            "gui_port": self.gui_port,
            "base_url": f"{self.proxy_base_url}/v1",
            "mcp_url": f"{self.proxy_base_url}/mcp",
            "data_dir": str(self.data_dir),
            "runtime_ready": rt_ok,
            "runtime_dir": rt_path,
            "accounts_count": accts_count,
            "pro_accounts_count": pro_count,
            "proxy_started_at": self._proxy_proc.started_at,
            "gui_started_at": self._gui_proc.started_at,
            "proxy_last_error": self._proxy_proc.last_error,
            "gui_last_error": self._gui_proc.last_error,
            "proxy_logs_tail": self._proxy_proc.recent_logs(40),
            "gui_logs_tail": self._gui_proc.recent_logs(40),
        }

    def accounts_count(self) -> int:
        af = self.data_dir / "accounts.json"
        if not af.is_file():
            return 0
        try:
            raw = json.loads(af.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                return len(raw)
            if isinstance(raw, list):
                return len(raw)
        except Exception:
            pass
        return 0

    async def start(
        self,
        proxy_port: Optional[int] = None,
        gui_port: Optional[int] = None,
        *,
        start_proxy: bool = True,
        start_gui: bool = True,
        allow_empty: bool = False,
    ) -> Dict[str, Any]:
        async with self._lock:
            if start_proxy and not allow_empty and self.accounts_count() <= 0:
                raise ValueError("Mistral 号池尚未绑定任何账号，请先导入账号或批量注册后再启动反代")
            if proxy_port is not None and int(proxy_port) > 0:
                np = int(proxy_port)
                if np != self.proxy_port and self._proxy_proc.is_running():
                    await asyncio.to_thread(self._proxy_proc.stop)
                self.proxy_port = np
            if gui_port is not None and int(gui_port) > 0:
                ng = int(gui_port)
                if ng != self.gui_port and self._gui_proc.is_running():
                    await asyncio.to_thread(self._gui_proc.stop)
                self.gui_port = ng

            self.data_dir.mkdir(parents=True, exist_ok=True)
            self.ensure_proxy_key()
            rt = self.runtime_dir
            node_bin = _find_node_bin()
            common_env = _build_node_env(rt, {
                "MISTRAL_DATA_DIR": str(self.data_dir),
                "MISTRAL_PROXY_PORT": str(self.proxy_port),
                **({"MISTRAL_ALLOW_EMPTY_POOL": "1"} if allow_empty else {}),
            })

            if start_proxy and not self._proxy_proc.is_running():
                if await asyncio.to_thread(self._proxy_proc.cleanup_stale_pid):
                    await asyncio.sleep(0.25)
                if self.proxy_port == self.gui_port or not _is_port_free(self.host, self.proxy_port):
                    in_default_band = 8790 <= self.proxy_port <= 8809
                    alt = _choose_free_port(
                        self.host,
                        max(8791, self.proxy_port) if in_default_band else self.proxy_port,
                        step=-1,
                        max_tries=20,
                        exclude={self.gui_port, 8790},
                        min_port=8791 if in_default_band else 1024,
                        max_port=8809 if in_default_band else 65535,
                    )
                    _log.warning("[mistral-sidecar] 反代端口 %d 已被本机其他进程占用或冲突，自动顺延至 %d", self.proxy_port, alt)
                    self.proxy_port = alt
                    common_env["MISTRAL_PROXY_PORT"] = str(self.proxy_port)
                proxy_entry = rt / "reverse_proxy.mjs"
                if not proxy_entry.is_file():
                    raise RuntimeError(f"Mistral 反代入口不存在: {proxy_entry}")
                await asyncio.to_thread(
                    self._proxy_proc.spawn,
                    [
                        node_bin,
                        str(proxy_entry),
                        "--data-dir", str(self.data_dir),
                        "--port", str(self.proxy_port),
                        "--host", self.host,
                        "--allow-empty-pool",
                    ],
                    self.data_dir,
                    common_env,
                )
                ok, err = await _wait_http_ready(
                    f"{self.proxy_base_url}/health", timeout_s=12.0, proc=self._proxy_proc
                )
                if not ok:
                    self._proxy_proc.last_error = err
                    await asyncio.to_thread(self._proxy_proc.stop)
                    _notify("", "error", "ai_proxy", "Mistral 反代服务启动失败", str(err)[:200], payload={"sidecar": "mistral-proxy"}, dedup_key="proxy_err:mistral-proxy")
                    raise RuntimeError(f"Mistral 反代服务启动失败: {err}")

            if start_gui and not self._gui_proc.is_running():
                if await asyncio.to_thread(self._gui_proc.cleanup_stale_pid):
                    await asyncio.sleep(0.25)
                if self.gui_port == self.proxy_port or not _is_port_free(self.host, self.gui_port):
                    alt = _choose_free_port(
                        self.host,
                        self.gui_port,
                        step=1,
                        max_tries=20,
                        exclude={self.proxy_port, 8787},
                    )
                    _log.warning("[mistral-sidecar] 任务引擎端口 %d 已被本机其他进程占用或冲突，自动顺延至 %d", self.gui_port, alt)
                    self.gui_port = alt
                gui_entry = rt / "gui.mjs"
                if not gui_entry.is_file():
                    raise RuntimeError(f"Mistral 任务引擎入口不存在: {gui_entry}")
                await asyncio.to_thread(
                    self._gui_proc.spawn,
                    [
                        node_bin,
                        str(gui_entry),
                        "--port", str(self.gui_port),
                        "--no-open",
                        "--no-autostart",
                    ],
                    self.data_dir,
                    common_env,
                )
                ok, err = await _wait_http_ready(
                    f"{self.gui_base_url}/api/overview",
                    timeout_s=12.0,
                    proc=self._gui_proc,
                    headers=self._auth_headers(),
                )
                if not ok:
                    self._gui_proc.last_error = err
                    await asyncio.to_thread(self._gui_proc.stop)
                    _notify("", "error", "ai_proxy", "Mistral 任务引擎启动失败", str(err)[:200], payload={"sidecar": "mistral-gui"}, dedup_key="proxy_err:mistral-gui")
                    raise RuntimeError(f"Mistral 任务引擎启动失败: {err}")

            _log.info(
                "[mistral-sidecar] started proxy=%s (pid=%s) gui=%s (pid=%s)",
                self.proxy_base_url, self._proxy_proc.pid, self.gui_base_url, self._gui_proc.pid,
            )
            return self.status()

    async def stop(self) -> Dict[str, Any]:
        async with self._lock:
            await self._close_http_client()
            await asyncio.gather(
                asyncio.to_thread(self._proxy_proc.stop),
                asyncio.to_thread(self._gui_proc.stop),
            )
            _log.info("[mistral-sidecar] stopped")
            return self.status()

    async def restart(self, proxy_port: Optional[int] = None, gui_port: Optional[int] = None) -> Dict[str, Any]:
        await self.stop()
        return await self.start(proxy_port=proxy_port, gui_port=gui_port)

    async def ensure_proxy_running(self) -> None:
        if not self._proxy_proc.is_running():
            await self.start(start_proxy=True, start_gui=False)

    async def ensure_gui_running(self) -> None:
        if not self._gui_proc.is_running():
            await self.start(start_proxy=False, start_gui=True)

    async def ensure_all_running(self) -> None:
        if not (self._proxy_proc.is_running() and self._gui_proc.is_running()):
            await self.start(start_proxy=True, start_gui=True)

    async def proxy_request(
        self,
        method: str,
        path: str,
        *,
        params: Optional[Dict[str, Any]] = None,
        json_body: Any = None,
        raw_body: Optional[bytes] = None,
        extra_headers: Optional[Dict[str, str]] = None,
        timeout: float = 120.0,
        auto_start: bool = True,
    ) -> Tuple[int, Dict[str, str], bytes]:
        if auto_start:
            await self.ensure_proxy_running()
        elif not self._proxy_proc.is_running():
            return 503, {"content-type": "application/json"}, json.dumps(
                {"error": {"message": "Mistral 反代服务未启动，请先点击「启动服务」"}}
            ).encode("utf-8")

        url = f"{self.proxy_base_url}{path}"
        headers = self._auth_headers(extra_headers)
        client = self._get_http_client()
        resp = await client.request(
            method.upper(),
            url,
            params=params,
            json=json_body if raw_body is None else None,
            content=raw_body,
            headers=headers,
            timeout=timeout,
        )
        out_headers = {
            k.lower(): v
            for k, v in resp.headers.items()
            if k.lower() in ("content-type", "mcp-session-id")
        }
        return resp.status_code, out_headers, resp.content

    async def proxy_stream(
        self,
        method: str,
        path: str,
        *,
        json_body: Any = None,
        timeout: float = 300.0,
    ) -> AsyncIterator[bytes]:
        try:
            await self.ensure_proxy_running()
            url = f"{self.proxy_base_url}{path}"
            headers = self._auth_headers()
            client = self._get_http_client()
            async with client.stream(
                method.upper(), url, json=json_body, headers=headers, timeout=timeout
            ) as resp:
                if resp.status_code >= 400:
                    body = await resp.aread()
                    err_text = body.decode("utf-8", errors="replace")
                    yield f"data: {json.dumps({'error': {'status': resp.status_code, 'message': err_text}}, ensure_ascii=False)}\n\n".encode("utf-8")
                    yield b"data: [DONE]\n\n"
                    return
                async for chunk in resp.aiter_bytes():
                    if chunk:
                        yield chunk
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            _log.warning("[mistral-sidecar] proxy_stream error (%s %s): %s", method, path, exc)
            yield f"data: {json.dumps({'error': {'message': f'Mistral 反代流式通信中断: {exc}'}}, ensure_ascii=False)}\n\n".encode("utf-8")
            yield b"data: [DONE]\n\n"

    async def gui_request(
        self,
        method: str,
        path: str,
        *,
        params: Optional[Dict[str, Any]] = None,
        json_body: Any = None,
        timeout: float = 60.0,
        auto_start: bool = True,
    ) -> Tuple[int, Dict[str, str], bytes]:
        if auto_start:
            await self.ensure_gui_running()
        elif not self._gui_proc.is_running():
            return 503, {"content-type": "application/json"}, json.dumps(
                {"error": "Mistral 任务引擎未启动，请先点击「启动服务」"}
            ).encode("utf-8")

        url = f"{self.gui_base_url}{path}"
        headers = self._auth_headers()
        client = self._get_http_client()
        resp = await client.request(
            method.upper(),
            url,
            params=params,
            json=json_body,
            headers=headers,
            timeout=timeout,
        )
        out_headers = {
            k.lower(): v
            for k, v in resp.headers.items()
            if k.lower() in ("content-type",)
        }
        return resp.status_code, out_headers, resp.content

    async def gui_sse_stream(self, path: str, timeout: float = 3600.0) -> AsyncIterator[bytes]:
        try:
            await self.ensure_gui_running()
            url = f"{self.gui_base_url}{path}"
            headers = self._auth_headers()
            client = self._get_http_client()
            async with client.stream("GET", url, headers=headers, timeout=timeout) as resp:
                if resp.status_code >= 400:
                    body = await resp.aread()
                    err_text = body.decode("utf-8", errors="replace")
                    yield f"data: {json.dumps({'error': {'status': resp.status_code, 'message': err_text}}, ensure_ascii=False)}\n\n".encode("utf-8")
                    yield b"data: [DONE]\n\n"
                    return
                async for chunk in resp.aiter_bytes():
                    if chunk:
                        yield chunk
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            _log.warning("[mistral-sidecar] gui_sse_stream error (%s): %s", path, exc)
            yield f"data: {json.dumps({'error': {'message': f'Mistral 任务流中断: {exc}'}}, ensure_ascii=False)}\n\n".encode("utf-8")
            yield b"data: [DONE]\n\n"

    async def trigger_proxy_reload(self) -> None:
        if self._proxy_proc.is_running():
            try:
                await self.proxy_request("POST", "/admin/reload", timeout=5.0, auto_start=False)
            except Exception:
                pass

    async def sync_to_llm_registry(self, reg: Any) -> Dict[str, Any]:
        if reg is None:
            raise RuntimeError("控制台 LLMRegistry 未就绪")
        await self.ensure_proxy_running()
        pid = "mistral_pool_proxy"
        base_url = f"{self.proxy_base_url}/v1"
        p = reg.get_provider(pid)
        if not p:
            await reg.add_provider(
                "Mistral 反代池 (内置插件)",
                base_url,
                kind="openai_compatible",
                provider_id=pid,
                note=f"内置插件 mistral.pool.proxy 本地反代池 (端口 {self.proxy_port})",
                enabled=True,
                probe_mode="chat",
            )
        else:
            await reg.update_provider(pid, {"base_url": base_url, "enabled": True})

        models_to_add = [
            ("mistral-large-4-0", "Mistral Large 4.0 (反代)", 95),
            ("mistral-medium-latest", "Mistral Medium Latest (反代)", 90),
            ("mistral-small-latest", "Mistral Small Latest (反代)", 85),
            ("zai-glm-5-3", "ZAI GLM 5.3 (Mistral反代)", 80),
            ("deepseek-v4.1-flash", "DeepSeek V4.1 Flash (Mistral反代)", 75),
        ]
        try:
            code, _, body = await self.proxy_request("GET", "/v1/models", timeout=10.0)
            if code == 200:
                data = json.loads(body.decode("utf-8"))
                fetched = [m.get("id") for m in (data.get("data") or []) if isinstance(m, dict) and m.get("id")]
                if fetched:
                    models_to_add = [
                        (mid, f"{mid} (Mistral 反代)", max(50, 95 - idx * 5))
                        for idx, mid in enumerate(fetched[:12])
                    ]
        except Exception:
            pass

        existing = {m["model_name"] for m in reg.list_models(pid, with_stats=False)}
        added_models: List[str] = []
        for mid, display, prio in models_to_add:
            if mid not in existing:
                await reg.add_model(
                    pid,
                    mid,
                    display_name=display,
                    enabled=True,
                    priority=prio,
                    max_tokens=4096,
                    temperature=0.6,
                    note="来自内置 mistral.pool.proxy 插件",
                )
                added_models.append(mid)

        key = self.get_proxy_key()
        existing_creds = reg.list_credentials(pid)
        matched = next(
            (c for c in existing_creds if c.get("label") == "Mistral-Proxy-Plugin-Key" or c.get("secret_tail") == key[-4:]),
            None,
        )
        if matched:
            await reg.replace_credential(matched["id"], key)
        else:
            await reg.add_credential(pid, key, label="Mistral-Proxy-Plugin-Key")
        return {
            "ok": True,
            "provider_id": pid,
            "base_url": base_url,
            "added_models": added_models,
            "credential_synced": True,
        }

    async def import_from_local_dir(self, source_dir: str) -> Dict[str, Any]:
        src = Path(source_dir).expanduser().resolve()
        if not src.is_dir():
            raise FileNotFoundError(f"源目录不存在: {src}")
        self.data_dir.mkdir(parents=True, exist_ok=True)
        ts = time.strftime("%Y%m%d_%H%M%S")
        backup_dir = self.data_dir / f"_backup_{ts}"

        copied: List[str] = []
        allow_files = {
            "accounts.json",
            "cards.txt",
            "feimao_tokens.txt",
            "feimao_tokens_state.json",
            "proxy_key.txt",
            "client_profile.txt",
            "pool_strategy.txt",
            "usage_stats.json",
            "inspect_report.json",
            "batch_results.json",
            "mistral_config.json",
            "test_pipe_config.json",
        }
        # 也支持复制 test_*_config.json 与 used_cards*.json / cookies / batch_logs / batch_configs 目录
        for item in src.iterdir():
            name = item.name
            if item.is_file() and (
                name in allow_files
                or (name.startswith("test_") and name.endswith("_config.json"))
                or (name.startswith("used_cards") and name.endswith(".json"))
            ):
                dst = self.data_dir / name
                if dst.is_file():
                    backup_dir.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(dst, backup_dir / name)
                shutil.copy2(item, dst)
                if name in ("accounts.json", "cards.txt", "feimao_tokens.txt", "proxy_key.txt", "mistral_config.json", "test_pipe_config.json") or name.endswith("_config.json"):
                    secure_file_permissions(dst)
                copied.append(name)
            elif item.is_dir() and name in ("cookies", "batch_logs", "batch_configs"):
                dst_dir = self.data_dir / name
                shutil.copytree(item, dst_dir, dirs_exist_ok=True)
                copied.append(f"{name}/")

        await self.trigger_proxy_reload()
        return {
            "ok": True,
            "source_dir": str(src),
            "data_dir": str(self.data_dir),
            "copied": copied,
        }


# ==============================================================================
# Muse Multi-Modal Proxy Sidecar (muse2api: Chat / Text-to-Image / Text-to-Video)
# ==============================================================================
class MuseSidecar:
    """托管 ``muse2api`` Python 异步反代 Sidecar（支持 muse.ai 对话 / 文生图 / 文生视频）。"""

    _DEFAULT_CONFIG: Dict[str, Any] = {
        "driver": "browser",
        "headless": True,
        "chromium_path": "",
        "browser_proxy": "",
        "warm_threads": 0,
        "account_max_concurrency": 2,
        "pool_strategy": "affinity",
        "keepalive_enabled": True,
        "media_retention_days": 14,
        "request_log_retention_days": 14,
        "port": 18610,
        "cdp_port": 19210,
    }

    def __init__(
        self,
        *,
        data_dir: Optional[Path] = None,
        runtime_dir: Optional[Path] = None,
        port: int = 18610,
        cdp_port: int = 19210,
    ) -> None:
        self.plugin_id = "muse.pool.proxy"
        self.slug = "muse-pool-proxy"
        self.host = "127.0.0.1"
        self.data_dir = (data_dir or (_DEFAULT_DATA_ROOT / self.plugin_id)).resolve()
        self._runtime_override = runtime_dir.resolve() if runtime_dir else None
        cfg = self._load_config()
        self.port = int(cfg.get("port") or port)
        self.cdp_port = int(cfg.get("cdp_port") or cdp_port)
        self._proc = _ManagedProc("muse", pid_dir=None if data_dir is None else self.data_dir)
        self._lock = asyncio.Lock()
        self._http_client: Optional[httpx.AsyncClient] = None

    def _get_http_client(self) -> httpx.AsyncClient:
        if self._http_client is None or self._http_client.is_closed:
            self._http_client = _new_sidecar_http_client()
        return self._http_client

    async def _close_http_client(self) -> None:
        client = self._http_client
        self._http_client = None
        if client is not None and not client.is_closed:
            try:
                await client.aclose()
            except Exception:
                pass

    @property
    def runtime_dir(self) -> Path:
        if self._runtime_override is not None:
            return self._runtime_override
        return _resolve_runtime_dir(self.slug)

    @property
    def base_url(self) -> str:
        return f"http://{self.host}:{self.port}"

    def _config_file(self) -> Path:
        return self.data_dir / "runtime_config.json"

    def _load_config(self) -> Dict[str, Any]:
        cfg = dict(self._DEFAULT_CONFIG)
        fp = self._config_file()
        if fp.is_file():
            try:
                raw = json.loads(fp.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    cfg.update(raw)
            except Exception:
                pass
        if str(cfg.get("driver") or "") not in ("browser", "mock", "http"):
            cfg["driver"] = "browser"
        if str(cfg.get("pool_strategy") or "") not in ("affinity", "lru", "round_robin"):
            cfg["pool_strategy"] = "affinity"
        return cfg

    def get_config(self) -> Dict[str, Any]:
        cfg = self._load_config()
        detected = _find_chromium_bin(str(cfg.get("chromium_path") or ""))
        return {
            **cfg,
            "port": self.port,
            "cdp_port": self.cdp_port,
            "chromium_detected": detected,
        }

    def save_config(self, patch: Dict[str, Any]) -> Dict[str, Any]:
        cfg = self._load_config()
        if "driver" in patch:
            drv = str(patch["driver"] or "").strip().lower()
            if drv not in ("browser", "mock", "http"):
                raise ValueError("driver 仅支持 browser / mock / http")
            cfg["driver"] = drv
        if "headless" in patch:
            cfg["headless"] = bool(patch["headless"])
        if "chromium_path" in patch:
            cfg["chromium_path"] = str(patch["chromium_path"] or "").strip()
        if "browser_proxy" in patch:
            bp = str(patch["browser_proxy"] or "").strip()
            if bp and not bp.lower().startswith(("http://", "https://", "socks5://", "socks5h://")):
                raise ValueError("browser_proxy 必须以 http:// / https:// / socks5:// 开头")
            cfg["browser_proxy"] = bp
        if "warm_threads" in patch:
            cfg["warm_threads"] = max(0, min(8, int(patch["warm_threads"])))
        if "account_max_concurrency" in patch:
            cfg["account_max_concurrency"] = max(1, min(16, int(patch["account_max_concurrency"])))
        if "pool_strategy" in patch:
            ps = str(patch["pool_strategy"] or "").strip().lower()
            if ps not in ("affinity", "lru", "round_robin"):
                raise ValueError("pool_strategy 仅支持 affinity / lru / round_robin")
            cfg["pool_strategy"] = ps
        if "keepalive_enabled" in patch:
            cfg["keepalive_enabled"] = bool(patch["keepalive_enabled"])
        if "media_retention_days" in patch:
            cfg["media_retention_days"] = max(0, min(365, int(patch["media_retention_days"])))
        if "request_log_retention_days" in patch:
            cfg["request_log_retention_days"] = max(1, min(365, int(patch["request_log_retention_days"])))
        if "port" in patch and patch["port"]:
            p = int(patch["port"])
            if not (1024 <= p <= 65535):
                raise ValueError("port 必须在 1024..65535 之间")
            cfg["port"] = p
            if not self._proc.is_running():
                self.port = p
        if "cdp_port" in patch and patch["cdp_port"]:
            cp = int(patch["cdp_port"])
            if not (1024 <= cp <= 65535):
                raise ValueError("cdp_port 必须在 1024..65535 之间")
            cfg["cdp_port"] = cp
            if not self._proc.is_running():
                self.cdp_port = cp

        self.data_dir.mkdir(parents=True, exist_ok=True)
        fp = self._config_file()
        tmp = fp.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        tmp.replace(fp)
        secure_file_permissions(fp)
        return self.get_config()

    def ensure_api_key(self) -> str:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        kf = self.data_dir / "api_key"
        if kf.is_file():
            key = kf.read_text(encoding="utf-8", errors="replace").strip()
            if key:
                return key
        key = "m2a-" + secrets.token_urlsafe(24)
        kf.write_text(key + "\n", encoding="utf-8")
        secure_file_permissions(kf)
        return key

    def get_api_key(self) -> str:
        return self.ensure_api_key()

    def _auth_headers(self, extra: Optional[Dict[str, str]] = None) -> Dict[str, str]:
        headers: Dict[str, str] = {"Authorization": f"Bearer {self.get_api_key()}"}
        if extra:
            headers.update(extra)
        return headers

    def accounts_count(self) -> int:
        accts_file = self.data_dir / "accounts.json"
        if not accts_file.is_file():
            return 0
        try:
            raw = json.loads(accts_file.read_text(encoding="utf-8"))
            if isinstance(raw, list):
                return len(raw)
            if isinstance(raw, dict) and isinstance(raw.get("accounts"), list):
                return len(raw["accounts"])
        except Exception:
            pass
        return 0

    @staticmethod
    def _parse_muse_cookies(value: Any) -> Tuple[Dict[str, str], Dict[str, int]]:
        if isinstance(value, dict):
            return {str(k): str(v) for k, v in value.items() if str(k).strip() and str(v or "").strip()}, {}
        if isinstance(value, str):
            cookies: Dict[str, str] = {}
            for part in value.split(";"):
                part = part.strip()
                if not part or "=" not in part:
                    continue
                name, _, val = part.partition("=")
                name = name.strip()
                val = val.strip()
                if name and val:
                    cookies[name] = val
            return cookies, {}
        if isinstance(value, list):
            cookies_l: Dict[str, str] = {}
            expires: Dict[str, int] = {}
            for i, entry in enumerate(value):
                if not isinstance(entry, dict) or not entry.get("name"):
                    raise ValueError(f"cookies[{i}] 必须包含 name 与 value 字段")
                name = str(entry["name"]).strip()
                val = str(entry.get("value") or "").strip()
                if name and val:
                    cookies_l[name] = val
                    exp = entry.get("expirationDate")
                    if exp is not None:
                        try:
                            expires[name] = int(float(exp))
                        except (TypeError, ValueError):
                            pass
            return cookies_l, expires
        raise ValueError("cookies 必须为原始 Cookie 字符串、字典或 EditThisCookie JSON 数组")

    def _read_muse_accounts_raw(self) -> List[Dict[str, Any]]:
        fp = self.data_dir / "accounts.json"
        if not fp.is_file():
            return []
        try:
            raw = json.loads(fp.read_text(encoding="utf-8"))
            return [x for x in raw if isinstance(x, dict)] if isinstance(raw, list) else []
        except Exception:
            return []

    def _write_muse_accounts_raw(self, rows: List[Dict[str, Any]]) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        fp = self.data_dir / "accounts.json"
        tmp = fp.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(rows, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        tmp.replace(fp)
        secure_file_permissions(fp)

    @staticmethod
    def _public_muse_account(a: Dict[str, Any]) -> Dict[str, Any]:
        cks = a.get("cookies") if isinstance(a.get("cookies"), dict) else {}
        masked = {k: ("***" if len(str(v)) <= 8 else f"{str(v)[:4]}...{str(v)[-4:]}") for k, v in cks.items()}
        out = dict(a)
        out["cookies"] = masked
        out["cookie_names"] = sorted(cks.keys())
        return out

    def offline_list_accounts(self) -> Dict[str, Any]:
        return {"data": [self._public_muse_account(a) for a in self._read_muse_accounts_raw()], "offline": True}

    def offline_add_account(self, body: Dict[str, Any]) -> Dict[str, Any]:
        cookies, expires = self._parse_muse_cookies(body.get("cookies"))
        if not cookies:
            raise ValueError("cookies 不能为空")
        extra_exp = body.get("cookie_expires") if isinstance(body.get("cookie_expires"), dict) else {}
        for k, v in extra_exp.items():
            if k in cookies:
                try:
                    expires[str(k)] = int(v)
                except (TypeError, ValueError):
                    pass
        label = str(body.get("label") or "muse").strip() or "muse"
        enabled = bool(body.get("enabled", True))
        rec = {
            "id": "acc_" + secrets.token_hex(5),
            "label": label,
            "enabled": enabled,
            "status": "active",
            "cookies": cookies,
            "cookie_expires": expires,
            "created_at": time.time(),
            "last_used_at": 0.0,
            "cooldown_until": 0.0,
            "last_error": None,
            "success_count": 0,
            "fail_count": 0,
            "meta": {},
        }
        rows = self._read_muse_accounts_raw()
        rows.append(rec)
        self._write_muse_accounts_raw(rows)
        missing = [k for k in ("hatch_sess", "hatch_native_auth_device") if k not in cookies]
        return {"account": self._public_muse_account(rec), "missing_cookies": missing, "offline": True}

    def offline_import_accounts(self, body: Dict[str, Any]) -> Dict[str, Any]:
        items = body.get("accounts") if isinstance(body.get("accounts"), list) else []
        results: List[Dict[str, Any]] = []
        for idx, item in enumerate(items):
            if not isinstance(item, dict):
                results.append({"index": idx, "ok": False, "error": "条目格式无效"})
                continue
            try:
                res = self.offline_add_account(item)
                results.append({"index": idx, "ok": True, "account": res["account"], "missing_cookies": res["missing_cookies"]})
            except Exception as exc:
                results.append({"index": idx, "ok": False, "error": str(exc)})
        return {"data": results, "offline": True}

    def offline_update_account(self, account_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
        rows = self._read_muse_accounts_raw()
        target = next((r for r in rows if str(r.get("id") or "") == account_id), None)
        if target is None:
            raise FileNotFoundError(f"账号 '{account_id}' 不存在")
        if body.get("label") is not None:
            target["label"] = str(body["label"]).strip()
        if body.get("enabled") is not None:
            target["enabled"] = bool(body["enabled"])
        if body.get("cookies") is not None:
            cks, exps = self._parse_muse_cookies(body["cookies"])
            if not cks:
                raise ValueError("cookies 不能为空")
            target["cookies"] = cks
            if exps:
                target["cookie_expires"] = exps
            target["status"] = "active"
            target["last_error"] = None
        self._write_muse_accounts_raw(rows)
        return {"account": self._public_muse_account(target), "offline": True}

    def offline_delete_account(self, account_id: str) -> Dict[str, Any]:
        rows = self._read_muse_accounts_raw()
        kept = [r for r in rows if str(r.get("id") or "") != account_id]
        if len(kept) == len(rows):
            raise FileNotFoundError(f"账号 '{account_id}' 不存在")
        self._write_muse_accounts_raw(kept)
        return {"deleted": account_id, "offline": True}

    def offline_extension_zip(self) -> bytes:
        import io as _io
        import zipfile as _zipfile

        ext_dir = self.runtime_dir / "src" / "muse2api" / "web" / "extension"
        if not ext_dir.is_dir():
            raise FileNotFoundError("未找到内置 Muse Chrome 扩展目录")
        buf = _io.BytesIO()
        with _zipfile.ZipFile(buf, "w", _zipfile.ZIP_DEFLATED) as zf:
            for f in sorted(ext_dir.rglob("*")):
                if f.is_file() and not f.is_symlink() and not any(p.startswith(".") for p in f.relative_to(ext_dir).parts):
                    zf.write(f, f"muse2api-extension/{f.relative_to(ext_dir).as_posix()}")
        return buf.getvalue()

    def status(self) -> Dict[str, Any]:
        rt_ok = False
        rt_path = ""
        try:
            rt = self.runtime_dir
            rt_ok = (rt / "src" / "muse2api" / "__main__.py").is_file()
            rt_path = str(rt)
        except Exception:
            pass
        cfg = self.get_config()
        accts_count = self.accounts_count()
        keys_count = 0
        keys_file = self.data_dir / "keys.json"
        if keys_file.is_file():
            try:
                raw_k = json.loads(keys_file.read_text(encoding="utf-8"))
                if isinstance(raw_k, list):
                    keys_count = len(raw_k)
            except Exception:
                pass
        return {
            "service": "muse.pool.proxy",
            "running": self._proc.is_running(),
            "pid": self._proc.pid,
            "host": self.host,
            "port": self.port,
            "cdp_port": self.cdp_port,
            "driver": cfg.get("driver", "browser"),
            "headless": bool(cfg.get("headless", True)),
            "chromium_detected": cfg.get("chromium_detected", ""),
            "base_url": f"{self.base_url}/v1",
            "openai_base_url": f"{self.base_url}/v1",
            "data_dir": str(self.data_dir),
            "runtime_ready": rt_ok,
            "runtime_dir": rt_path,
            "started_at": self._proc.started_at,
            "last_exit_code": self._proc.last_exit_code,
            "last_error": self._proc.last_error,
            "accounts_count": accts_count,
            "keys_count": keys_count,
            "config": cfg,
            "logs_tail": self._proc.recent_logs(50),
        }

    async def start(
        self,
        *,
        port: Optional[int] = None,
        driver: Optional[str] = None,
        allow_empty: bool = False,
    ) -> Dict[str, Any]:
        async with self._lock:
            if not allow_empty and self.accounts_count() <= 0:
                raise ValueError("Muse 号池尚未绑定任何账号，请先在「👥 Muse 账号池」导入 Cookie 或迁移数据后再启动反代")
            cfg = self._load_config()
            if driver is not None and str(driver).strip():
                drv = str(driver).strip().lower()
                if drv not in ("browser", "mock", "http"):
                    raise ValueError("driver 仅支持 browser / mock / http")
                if drv != cfg.get("driver"):
                    cfg["driver"] = drv
                    self.save_config({"driver": drv})
                    if self._proc.is_running():
                        await asyncio.to_thread(self._proc.stop)

            if port is not None and int(port) > 0:
                new_port = int(port)
                if new_port != self.port and self._proc.is_running():
                    await asyncio.to_thread(self._proc.stop)
                self.port = new_port
            if self._proc.is_running():
                return self.status()

            if await asyncio.to_thread(self._proc.cleanup_stale_pid):
                await asyncio.sleep(0.3)

            in_default_band = 18610 <= self.port <= 18629
            if not _is_port_free(self.host, self.port):
                alt = _choose_free_port(
                    self.host,
                    self.port,
                    step=1,
                    max_tries=20,
                    exclude={8787, 8790, 8799, 8848},
                    min_port=18610 if in_default_band else 1024,
                    max_port=18629 if in_default_band else 65535,
                )
                _log.warning("[muse-sidecar] 端口 %d 已被占用，自动顺延至 %d", self.port, alt)
                self.port = alt

            if not _is_port_free(self.host, self.cdp_port):
                alt_cdp = _choose_free_port(
                    self.host,
                    self.cdp_port,
                    step=1,
                    max_tries=30,
                    exclude={self.port, 8787, 8790, 8799, 8848},
                    min_port=19210,
                    max_port=19299,
                )
                self.cdp_port = alt_cdp

            self.data_dir.mkdir(parents=True, exist_ok=True)
            api_key = self.ensure_api_key()
            rt = self.runtime_dir
            pkg_entry = rt / "src" / "muse2api" / "__main__.py"
            if not pkg_entry.is_file():
                raise RuntimeError(f"Muse2API Sidecar 入口不存在: {pkg_entry}")

            eff_driver = str(cfg.get("driver") or "browser")
            chromium = _find_chromium_bin(str(cfg.get("chromium_path") or ""))
            if eff_driver == "browser" and not chromium:
                raise RuntimeError(
                    "未检测到本机 Chrome/Chromium/Edge，请先在「引擎配置」填写 Chromium 路径，或切换为 mock 离线演示模式"
                )

            env_extra = {
                "MUSE2API_HOST": self.host,
                "MUSE2API_PORT": str(self.port),
                "MUSE2API_DATA_DIR": str(self.data_dir),
                "MUSE2API_API_KEY": api_key,
                "MUSE2API_ADMIN_KEY": api_key,
                "MUSE2API_DRIVER": eff_driver,
                "MUSE2API_CHROMIUM_PATH": chromium,
                "MUSE2API_CDP_PORT": str(self.cdp_port),
                "MUSE2API_HEADLESS": "true" if cfg.get("headless", True) else "false",
                "MUSE2API_BROWSER_PROXY": str(cfg.get("browser_proxy") or ""),
                "MUSE2API_WARM_THREADS": str(int(cfg.get("warm_threads") or 0)),
                "MUSE2API_ACCOUNT_MAX_CONCURRENCY": str(int(cfg.get("account_max_concurrency") or 2)),
                "MUSE2API_POOL_STRATEGY": str(cfg.get("pool_strategy") or "affinity"),
                "MUSE2API_KEEPALIVE_ENABLED": "true" if cfg.get("keepalive_enabled", True) else "false",
                "MUSE2API_MEDIA_RETENTION_DAYS": str(int(cfg.get("media_retention_days", 14))),
                "MUSE2API_REQUEST_LOG_RETENTION_DAYS": str(int(cfg.get("request_log_retention_days", 14))),
                "MUSE2API_LOG_LEVEL": "INFO",
            }
            env = _build_python_env(rt, env_extra)
            await asyncio.to_thread(
                self._proc.spawn,
                [sys.executable, "-m", "muse2api"],
                self.data_dir,
                env,
            )
            timeout_wait = 28.0 if eff_driver == "browser" else 16.0
            ok, err = await _wait_http_ready(
                f"{self.base_url}/healthz", timeout_s=timeout_wait, proc=self._proc
            )
            if not ok:
                self._proc.last_error = err
                await asyncio.to_thread(self._proc.stop)
                _notify("", "error", "ai_proxy", "Muse 反代启动失败", str(err)[:200], payload={"sidecar": "muse"}, dedup_key="proxy_err:muse")
                raise RuntimeError(f"Muse 反代启动失败: {err}")
            _log.info("[muse-sidecar] started on %s (pid=%s, driver=%s)", self.base_url, self._proc.pid, eff_driver)
            return self.status()

    async def stop(self) -> Dict[str, Any]:
        async with self._lock:
            await self._close_http_client()
            await asyncio.to_thread(self._proc.stop)
            _log.info("[muse-sidecar] stopped")
            return self.status()

    async def restart(self, *, port: Optional[int] = None, driver: Optional[str] = None) -> Dict[str, Any]:
        await self.stop()
        return await self.start(port=port, driver=driver)

    async def ensure_running(self) -> None:
        if not self._proc.is_running():
            await self.start()

    async def request(
        self,
        method: str,
        path: str,
        *,
        params: Optional[Dict[str, Any]] = None,
        json_body: Any = None,
        raw_body: Optional[bytes] = None,
        content_type: Optional[str] = None,
        timeout: float = 240.0,
        auto_start: bool = True,
    ) -> Tuple[int, Dict[str, str], bytes]:
        if auto_start:
            await self.ensure_running()
        elif not self._proc.is_running():
            return 503, {"content-type": "application/json"}, json.dumps(
                {"error": {"message": "Muse 反代服务未启动，请先点击「启动服务」"}}
            ).encode("utf-8")

        url = f"{self.base_url}{path}"
        headers = self._auth_headers()
        if content_type:
            headers["Content-Type"] = content_type
        client = self._get_http_client()
        resp = await client.request(
            method.upper(),
            url,
            params=params,
            json=json_body if raw_body is None else None,
            content=raw_body,
            headers=headers,
            timeout=timeout,
        )
        out_headers = {
            k.lower(): v
            for k, v in resp.headers.items()
            if k.lower() in ("content-type", "content-disposition", "cache-control", "retry-after")
        }
        return resp.status_code, out_headers, resp.content

    async def stream_request(
        self,
        method: str,
        path: str,
        *,
        json_body: Any = None,
        timeout: float = 300.0,
    ) -> AsyncIterator[bytes]:
        try:
            await self.ensure_running()
            url = f"{self.base_url}{path}"
            headers = self._auth_headers()
            client = self._get_http_client()
            async with client.stream(
                method.upper(), url, json=json_body, headers=headers, timeout=timeout
            ) as resp:
                if resp.status_code >= 400:
                    body = await resp.aread()
                    err_text = body.decode("utf-8", errors="replace")
                    yield f"data: {json.dumps({'error': {'status': resp.status_code, 'message': err_text}}, ensure_ascii=False)}\n\n".encode("utf-8")
                    yield b"data: [DONE]\n\n"
                    return
                async for chunk in resp.aiter_bytes():
                    if chunk:
                        yield chunk
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            _log.warning("[muse-sidecar] stream_request error (%s %s): %s", method, path, exc)
            yield f"data: {json.dumps({'error': {'message': f'Muse 反代流式通信中断: {exc}'}}, ensure_ascii=False)}\n\n".encode("utf-8")
            yield b"data: [DONE]\n\n"

    async def sync_to_llm_registry(self, reg: Any) -> Dict[str, Any]:
        if reg is None:
            raise RuntimeError("控制台 LLMRegistry 未就绪")
        await self.ensure_running()
        pid = "muse_pool_proxy"
        base_url = f"{self.base_url}/v1"
        p = reg.get_provider(pid)
        if not p:
            await reg.add_provider(
                "Muse 多模态反代池 (内置插件)",
                base_url,
                kind="openai_compatible",
                provider_id=pid,
                note=f"内置插件 muse.pool.proxy (muse2api · 端口 {self.port})",
                enabled=True,
                probe_mode="models",
            )
        else:
            await reg.update_provider(pid, {"base_url": base_url, "enabled": True})

        existing = {m["model_name"] for m in reg.list_models(pid, with_stats=False)}
        added_models: List[str] = []
        for mid, display, prio in (
            ("muse-chat", "Muse Chat (muse.ai 反代)", 88),
        ):
            if mid not in existing:
                await reg.add_model(
                    pid,
                    mid,
                    display_name=display,
                    enabled=True,
                    priority=prio,
                    max_tokens=4096,
                    temperature=0.6,
                    note="来自内置 muse.pool.proxy (muse2api) 插件",
                )
                added_models.append(mid)

        key = self.get_api_key()
        existing_creds = reg.list_credentials(pid)
        matched = next(
            (c for c in existing_creds if c.get("label") == "Muse-Proxy-Plugin-Key" or c.get("secret_tail") == key[-4:]),
            None,
        )
        if matched:
            await reg.replace_credential(matched["id"], key)
        else:
            await reg.add_credential(pid, key, label="Muse-Proxy-Plugin-Key")
        return {
            "ok": True,
            "provider_id": pid,
            "base_url": base_url,
            "added_models": added_models,
            "credential_synced": True,
        }

    async def import_from_local_dir(self, source_dir: str) -> Dict[str, Any]:
        """从本机 muse2api-companion 数据目录迁移账号与客户端 Key（自动备份并加固权限）。"""
        raw_dir = (source_dir or "").strip()
        if not raw_dir:
            local_app = os.environ.get("LOCALAPPDATA", "")
            raw_dir = str(Path(local_app) / "muse2api-companion" / "data") if local_app else ""
        if not raw_dir:
            raise ValueError("请提供源数据目录路径")
        src = Path(raw_dir).expanduser().resolve()
        if not src.is_dir():
            raise FileNotFoundError(f"源目录不存在: {src}")
        self.data_dir.mkdir(parents=True, exist_ok=True)
        ts = time.strftime("%Y%m%d_%H%M%S")
        backup_dir = self.data_dir / f"_backup_{ts}"
        copied: List[str] = []
        for name in ("accounts.json", "keys.json"):
            fp = src / name
            if fp.is_file():
                dst = self.data_dir / name
                if dst.is_file():
                    backup_dir.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(dst, backup_dir / name)
                shutil.copy2(fp, dst)
                secure_file_permissions(dst)
                copied.append(name)
        was_running = self._proc.is_running()
        if was_running and copied:
            await self.restart()
        return {
            "ok": True,
            "source_dir": str(src),
            "data_dir": str(self.data_dir),
            "copied": copied,
            "restarted": bool(was_running and copied),
        }


# ==============================================================================
# 统一管理器单例
# ==============================================================================
class AIProxyManager:
    def __init__(self) -> None:
        self.claude = ClaudeSidecar()
        self.mistral = MistralSidecar()
        self.muse = MuseSidecar()

    async def auto_start_bound_proxies(self) -> Dict[str, Dict[str, Any]]:
        """项目启动时自动拉起所有【已绑定账号】的反代服务；0 账号反代严格跳过不启动。"""
        async def _boot_one(name: str, svc: Any) -> Tuple[str, Dict[str, Any]]:
            try:
                cnt = int(svc.accounts_count())
            except Exception as exc:
                _log.warning("[ai_proxy_autostart] %s 统计账号数失败，跳过自启: %s", name, exc)
                return name, {"status": "skipped", "reason": f"count_error: {exc}", "accounts_count": 0}
            if cnt <= 0:
                _log.info("[ai_proxy_autostart] %s 未绑定账号 (0 个)，按策略跳过启动", name)
                return name, {"status": "skipped", "reason": "no_accounts", "accounts_count": 0}
            try:
                st = await svc.start()
                _log.info(
                    "[ai_proxy_autostart] %s 已自动启动 (accounts=%d, running=%s, port=%s)",
                    name,
                    cnt,
                    st.get("running"),
                    st.get("port"),
                )
                return name, {
                    "status": "started" if st.get("running") else "failed",
                    "accounts_count": cnt,
                    "port": st.get("port"),
                }
            except Exception as exc:
                _log.warning("[ai_proxy_autostart] %s 自动启动失败（不阻断主服务）: %s", name, exc)
                _notify("", "error", "ai_proxy", f"{name} 反代自动启动失败", str(exc)[:200], payload={"sidecar": name}, dedup_key=f"proxy_err:{name}")
                return name, {"status": "failed", "accounts_count": cnt, "error": str(exc)}

        pairs = await asyncio.gather(
            _boot_one("claude", self.claude),
            _boot_one("mistral", self.mistral),
            _boot_one("muse", self.muse),
        )
        return dict(pairs)

    async def shutdown_all(self) -> None:
        await asyncio.gather(
            self.claude.stop(),
            self.mistral.stop(),
            self.muse.stop(),
            return_exceptions=True,
        )


_MANAGER: Optional[AIProxyManager] = None


def get_ai_proxy_manager() -> AIProxyManager:
    global _MANAGER
    if _MANAGER is None:
        _MANAGER = AIProxyManager()
    return _MANAGER


async def auto_start_bound_proxies() -> Dict[str, Dict[str, Any]]:
    return await get_ai_proxy_manager().auto_start_bound_proxies()


async def shutdown_all() -> None:
    if _MANAGER is not None:
        await _MANAGER.shutdown_all()
