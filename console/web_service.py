"""Interactive web-service lifecycle control (python -m console.web_service).

The singleton byte-range lock is the source of truth, not a guessed port or a
process-name search. Lock metadata is read after byte 32. Never unlink a lock,
kill a port's owner, or stop a PID from unlocked/stale metadata.
"""
from __future__ import annotations

import argparse
import ctypes
import datetime as dt
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import threading
import time
from typing import Any
import urllib.request
import uuid

from . import run, singleton

ROOT = Path(__file__).resolve().parent.parent

# 热更新开关: run_web.cmd 默认打开; 设置 DY_CONSOLE_RELOAD=0 可关闭。
RELOAD_ENV = "DY_CONSOLE_RELOAD"
WEB_BUILD_ENV = "DY_CONSOLE_RELOAD_WEB"


def _reload_enabled() -> bool:
    return os.environ.get(RELOAD_ENV, "1") != "0"


def _web_build_enabled() -> bool:
    explicit = os.environ.get(WEB_BUILD_ENV)
    if explicit is not None:
        return explicit != "0"
    return _reload_enabled()


class ServiceError(RuntimeError):
    pass


def inspect_lock(path: Path) -> dict[str, Any]:
    """Probe the actual OS lock without creating it or rewriting its metadata."""
    try:
        holder = singleton.locked_holder(path)
        if holder is None:
            holder = singleton.locked_holder(singleton.backend_path(path))
    except OSError as exc:
        raise ServiceError(f"Cannot inspect singleton lock: {exc}") from exc
    return {"locked": holder is not None, "holder": holder or {}}


def _read_json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_json(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        temp.write_text(json.dumps(value), encoding="utf-8")
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def _health(host: str, port: int) -> bool:
    host = "127.0.0.1" if host in {"0.0.0.0", "localhost"} else host
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(f"http://{host}:{port}/api/health", timeout=1) as response:
            body = json.loads(response.read(1024 * 1024))
            return response.status == 200 and isinstance(body, dict) and body.get("ok") is True and "version" in body
    except (OSError, ValueError):
        return False


def _port_open(host: str, port: int) -> bool:
    host = "127.0.0.1" if host in {"0.0.0.0", "localhost"} else host
    try:
        with socket.create_connection((host, port), timeout=0.3):
            return True
    except OSError:
        return False


def _validate_process(holder: dict[str, Any], created: float, image: str, command: str) -> None:
    """Reject stale/PID-reused metadata before acquiring termination authority."""
    try:
        started = dt.datetime.fromisoformat(str(holder["started_at"])).timestamp()
    except (KeyError, TypeError, ValueError) as exc:
        raise ServiceError("Missing/invalid lock timestamp; refusing to stop a process") from exc
    if created > started + 2:
        raise ServiceError("Recorded PID has been reused; refusing to stop that process")
    name = Path(image).name.lower()
    if not re.fullmatch(r"python(?:w|\d+(?:\.\d+)*)?(?:\.exe)?", name):
        raise ServiceError(f"Unexpected lock-holder executable {name!r}; refusing to stop it")
    normalized = command.replace('"', '').replace("\\", "/").lower()
    module_entry = re.search(r"(?:^|\s)-m\s+(?:console\.(?:run|web_service|desktop)(?:\s|$)|uvicorn\s+console\.api:app(?:\s|$))", normalized)
    script_entry = any(str(ROOT / "console" / filename).replace("\\", "/").lower() in normalized
                       for filename in ("run.py", "desktop.py"))
    if not module_entry and not script_entry:
        raise ServiceError("Lock PID is not a recognized console entrypoint; refusing to stop it")


class _WindowsProcess:
    """Pin the verified process by kernel handle, avoiding PID-reuse races."""
    def __init__(self, holder: dict[str, Any]):
        from ctypes import wintypes as w
        try:
            self.pid = int(holder["pid"])
            if self.pid <= 0 or self.pid == os.getpid():
                raise ValueError("unsafe PID")
        except (KeyError, TypeError, ValueError) as exc:
            raise ServiceError("Invalid singleton holder PID") from exc
        self.k = ctypes.WinDLL("kernel32", use_last_error=True)
        self.k.OpenProcess.argtypes = [w.DWORD, w.BOOL, w.DWORD]
        self.k.OpenProcess.restype = w.HANDLE
        self.k.CloseHandle.argtypes = [w.HANDLE]
        self.k.CloseHandle.restype = w.BOOL
        self.k.WaitForSingleObject.argtypes = [w.HANDLE, w.DWORD]
        self.k.WaitForSingleObject.restype = w.DWORD
        self.k.TerminateProcess.argtypes = [w.HANDLE, w.UINT]
        self.k.TerminateProcess.restype = w.BOOL
        self.k.GetProcessTimes.argtypes = [w.HANDLE] + [ctypes.POINTER(w.FILETIME)] * 4
        self.k.GetProcessTimes.restype = w.BOOL
        self.k.QueryFullProcessImageNameW.argtypes = [w.HANDLE, w.DWORD, w.LPWSTR, ctypes.POINTER(w.DWORD)]
        self.k.QueryFullProcessImageNameW.restype = w.BOOL
        self.handle = self.k.OpenProcess(0x1000 | 0x100000 | 0x0001, False, self.pid)
        if not self.handle:
            raise ServiceError(f"Cannot access lock holder PID={self.pid}: {ctypes.WinError(ctypes.get_last_error())}")
        try:
            times = [w.FILETIME() for _ in range(4)]
            if not self.k.GetProcessTimes(self.handle, *(ctypes.byref(t) for t in times)):
                raise ctypes.WinError(ctypes.get_last_error())
            created = ((times[0].dwHighDateTime << 32) | times[0].dwLowDateTime) / 10_000_000 - 11644473600
            buf, size = ctypes.create_unicode_buffer(32768), w.DWORD(32768)
            if not self.k.QueryFullProcessImageNameW(self.handle, 0, buf, ctypes.byref(size)):
                raise ctypes.WinError(ctypes.get_last_error())
            _validate_process(holder, created, buf.value, self._command_line())
        except BaseException:
            self.close()
            raise

    def _command_line(self) -> str:
        from ctypes import wintypes as w

        class UnicodeString(ctypes.Structure):
            _fields_ = [("length", w.USHORT), ("maximum", w.USHORT), ("buffer", ctypes.c_void_p)]

        query = ctypes.WinDLL("ntdll").NtQueryInformationProcess
        query.argtypes = [w.HANDLE, w.ULONG, ctypes.c_void_p, w.ULONG, ctypes.POINTER(w.ULONG)]
        query.restype = w.LONG
        size = w.ULONG()
        query(self.handle, 60, None, 0, ctypes.byref(size))
        if not 0 < size.value <= 1024 * 1024:
            raise ServiceError("Cannot verify lock-holder command line; refusing to stop it")
        buffer = ctypes.create_string_buffer(size.value)
        if query(self.handle, 60, buffer, size.value, ctypes.byref(size)) != 0:
            raise ServiceError("Cannot read lock-holder command line; refusing to stop it")
        text = UnicodeString.from_buffer(buffer)
        return ctypes.wstring_at(text.buffer, text.length // 2) if text.buffer else ""

    def alive(self) -> bool:
        result = self.k.WaitForSingleObject(self.handle, 0)
        if result not in {0, 258}:
            raise ServiceError("Cannot determine whether the verified process exited")
        return result == 258

    def terminate(self) -> None:
        if self.alive() and not self.k.TerminateProcess(self.handle, 1):
            raise ServiceError(f"Failed to terminate PID={self.pid}: {ctypes.WinError(ctypes.get_last_error())}")
        if self.k.WaitForSingleObject(self.handle, 5000) != 0:
            raise ServiceError(f"PID={self.pid} has not exited")

    def close(self) -> None:
        if self.handle:
            self.k.CloseHandle(self.handle)
            self.handle = None


def _rotate_log_if_needed(
    log_path: Path,
    max_bytes: int = 10 * 1024 * 1024,
    keep: int = 3,
) -> None:
    """Rotate log_path (.1 .. .keep) when size >= max_bytes; silently ignores errors."""
    try:
        env_limit = os.environ.get("DY_WEB_LOG_MAX_BYTES", "").strip()
        if env_limit:
            try:
                parsed = int(env_limit)
                if parsed > 0:
                    max_bytes = parsed
            except ValueError:
                pass
        if max_bytes <= 0 or keep <= 0:
            return
        if not log_path.exists() or log_path.stat().st_size < max_bytes:
            return
        oldest = log_path.with_name(f"{log_path.name}.{keep}")
        oldest.unlink(missing_ok=True)
        for idx in range(keep - 1, 0, -1):
            src = log_path.with_name(f"{log_path.name}.{idx}")
            if src.exists():
                dst = log_path.with_name(f"{log_path.name}.{idx + 1}")
                os.replace(src, dst)
        os.replace(log_path, log_path.with_name(f"{log_path.name}.1"))
    except OSError:
        pass


class ServiceController:
    def __init__(self, root: Path = ROOT, host: str = run.DEFAULT_HOST, port: int = run.DEFAULT_PORT):
        self.root, self.host, self.port = Path(root), host, port
        self.data = self.root / "console" / "data"
        self.lock_path = self.data / "console.lock"
        self.state_path = self.data / "web_service.json"
        self.stop_path = self.data / "web_service.stop.json"
        self.worker_stop_path = self.data / "web_service.worker_stop.json"
        self.log_path = self.root / "web_server.log"

    def status(self) -> dict[str, Any]:
        result = inspect_lock(self.lock_path)
        holder = result["holder"]
        state = _read_json(self.state_path)
        port = holder.get("port")
        if result["locked"] and state.get("pid") == holder.get("pid"):
            port = port or state.get("port")
        try:
            port = int(port or self.port)
        except (TypeError, ValueError):
            port = self.port
        result.update(port=port, ready=result["locked"] and _health(self.host, port))
        return result

    def show_status(self) -> None:
        state = self.status()
        if state["locked"]:
            label = "RUNNING" if state["ready"] else "LOCK HELD / NOT READY"
            print(f"[status] {label} pid={state['holder'].get('pid', '?')} port={state['port']}", flush=True)
        else:
            print("[status] NOT RUNNING (no active singleton lock)", flush=True)

    def show_log(self) -> None:
        from .logcfg import redact_text
        if not self.log_path.exists():
            print("[log] no server log yet", flush=True)
            return
        # Read a bounded tail and redact before displaying any existing log.
        with self.log_path.open("rb") as stream:
            stream.seek(0, os.SEEK_END)
            stream.seek(max(0, stream.tell() - 32768))
            lines = stream.read().decode("utf-8", errors="replace").splitlines()[-30:]
        for line in lines:
            print(redact_text(line), flush=True)

    def start(self, timeout: float = 90) -> None:
        state = self.status()
        if state["locked"]:
            print(f"[start] existing instance pid={state['holder'].get('pid', '?')} port={state['port']}; use Restart to replace it", flush=True)
            return
        if _port_open(self.host, self.port):
            raise ServiceError(f"Port {self.port} is occupied by another process; it will NOT be stopped")
        self.data.mkdir(parents=True, exist_ok=True)
        instance = uuid.uuid4().hex
        command = [sys.executable, "-X", "utf8", "-m", "console.web_service", "serve",
                   "--host", self.host, "--port", str(self.port), "--instance", instance]
        env = dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
        flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS if os.name == "nt" else 0
        print(f"[start] starting http://{self.host}:{self.port} "
              f"(hot reload {'on' if _reload_enabled() else 'off'}) ...", flush=True)
        _rotate_log_if_needed(self.log_path)
        with self.log_path.open("ab", buffering=0) as log:
            log.write(f"\n--- web start {dt.datetime.now().isoformat(timespec='seconds')} ---\n".encode())
            child = subprocess.Popen(command, cwd=self.root, env=env, stdin=subprocess.DEVNULL,
                                     stdout=log, stderr=subprocess.STDOUT, close_fds=True,
                                     creationflags=flags, start_new_session=os.name != "nt")
        deadline = time.monotonic() + timeout
        tick = time.monotonic()
        while time.monotonic() < deadline:
            code = child.poll()
            if code is not None:
                self.show_log()
                raise ServiceError(f"Server exited before becoming ready (exit={code})")
            current = self.status()
            if current["locked"] and current["holder"].get("pid") == child.pid and current["ready"]:
                print(f"[start] OK pid={child.pid} http://{self.host}:{self.port} (HTTP health=200)", flush=True)
                return
            if time.monotonic() - tick >= 5:
                print(f"[start] waiting for startup, pid={child.pid} ...", flush=True)
                tick = time.monotonic()
            threading.Event().wait(0.3)
        raise ServiceError(f"Startup timed out; PID={child.pid} was left running. Check Status/Logs before retrying")

    def stop(self, timeout: float = 20) -> None:
        state = inspect_lock(self.lock_path)
        if not state["locked"]:
            print("[stop] not running; stale lock metadata is ignored", flush=True)
            return
        holder = state["holder"]
        if os.name != "nt":
            raise ServiceError("Process stop is implemented for Windows only")
        target = _WindowsProcess(holder)
        try:
            # Recheck after opening the stable process handle, before any action.
            current = inspect_lock(self.lock_path)
            if not current["locked"]:
                print("[stop] service already exited", flush=True)
                return
            if current["holder"] != holder:
                raise ServiceError("Lock holder changed; retry Stop instead of targeting a different instance")
            saved = _read_json(self.state_path)
            managed = (saved.get("pid") == holder.get("pid")
                       and saved.get("started_at") == holder.get("started_at")
                       and bool(saved.get("instance")))
            if managed:
                print(f"[stop] requesting graceful shutdown pid={target.pid} ...", flush=True)
                _write_json(self.stop_path, {"pid": target.pid, "instance": saved["instance"]})
                deadline = time.monotonic() + timeout
                while target.alive() and time.monotonic() < deadline:
                    threading.Event().wait(0.2)
            if target.alive():
                print(f"[stop] terminating verified lock holder pid={target.pid}" + (" (shutdown timeout)" if managed else " (legacy launcher)"), flush=True)
                target.terminate()
            current = inspect_lock(self.lock_path)
            if current["locked"]:
                raise ServiceError("A singleton lock is still held; refusing to report Stop as successful")
            print(f"[stop] OK pid={target.pid} exited; singleton lock released", flush=True)
        finally:
            target.close()

    def perform(self, action: str) -> None:
        if action in {"status", "logs"}:
            self.show_status() if action == "status" else self.show_log()
            return
        guard = singleton.acquire(self.data / "web_service.control.lock")
        if not guard.ok:
            raise ServiceError("Another Start/Stop/Restart is in progress; wait for it to finish")
        try:
            if action in {"stop", "restart", "close"}:
                self.stop()
            if action in {"start", "restart"}:
                self.start()
        finally:
            guard.release()

    def menu(self) -> int:
        actions = {"1": "start", "2": "restart", "3": "stop", "4": "logs"}
        while True:
            print("\n================================================")
            print(f"  Douyin Web Console   {self.host}:{self.port}")
            try:
                self.show_status()
            except ServiceError as exc:
                print(f"[status] ERROR: {exc}")
            print("================================================")
            print("  [1] Start service\n  [2] Restart service\n  [3] Stop service\n  [4] Show server log\n  [0] Exit menu (keep service running)")
            try:
                choice = input("Select: ").strip()
            except (EOFError, KeyboardInterrupt):
                print("\n[menu] closed; service left unchanged")
                return 0
            if choice == "0":
                print("[menu] closed; service left unchanged")
                return 0
            action = actions.get(choice)
            if not action:
                print("Invalid choice")
                continue
            try:
                self.perform(action)
            except (ServiceError, OSError) as exc:
                print(f"[error] {exc}", flush=True)


class _Worker:
    """实际跑 HTTP 的 worker 进程；单实例锁由监督进程持有。"""

    def __init__(self, control: "ServiceController", host: str, port: int, instance: str):
        self.control = control
        self.host, self.port, self.instance = host, port, instance
        self.proc: subprocess.Popen | None = None
        self.log = None

    def start(self) -> None:
        env = dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
        env.pop("DY_DISABLE_SINGLETON_LOCK", None)
        command = [sys.executable, "-X", "utf8", "-m", "console.web_service", "worker",
                   "--host", self.host, "--port", str(self.port), "--instance", self.instance]
        _rotate_log_if_needed(self.control.log_path)
        self.log = self.control.log_path.open("ab", buffering=0)
        self.log.write(("\n--- worker start %s ---\n"
                        % dt.datetime.now().isoformat(timespec="seconds")).encode())
        flags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
        self.proc = subprocess.Popen(command, cwd=ROOT, env=env, stdin=subprocess.DEVNULL,
                                     stdout=self.log, stderr=subprocess.STDOUT,
                                     close_fds=True, creationflags=flags,
                                     start_new_session=os.name != "nt")

    def request_stop(self) -> None:
        if self.proc is None:
            return
        _write_json(self.control.worker_stop_path,
                    {"pid": self.proc.pid, "instance": self.instance})

    def stop(self, timeout: float = 12) -> None:
        if self.proc is None:
            return
        if self.proc.poll() is None:
            self.request_stop()
            try:
                self.proc.wait(timeout)
            except subprocess.TimeoutExpired:
                self.proc.terminate()
                try:
                    self.proc.wait(5)
                except subprocess.TimeoutExpired:
                    self.proc.kill()
        self.proc = None
        if self.log:
            try:
                self.log.close()
            except OSError:
                pass
            self.log = None

    def wait_ready(self, timeout: float = 60) -> bool:
        """等待新 worker 通过 HTTP health 自检；worker 提前退出则立即返回 False。"""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.proc is not None and self.proc.poll() is not None:
                return False
            if _health(self.host, self.port):
                return True
            threading.Event().wait(0.4)
        return False

    def restart(self) -> None:
        self.stop()
        _rotate_log_if_needed(self.control.log_path)
        self.start()


def _build_frontend() -> bool:
    """前端改动后重新构建静态产物（vite build -> console/static）。"""
    import shutil

    web_dir = ROOT / "web"
    if not (web_dir / "node_modules").is_dir():
        print("[reload] web/node_modules 缺失，跳过前端构建", flush=True)
        return False
    npm = shutil.which("npm") or shutil.which("npm.cmd")
    if not npm:
        print("[reload] 未找到 npm，跳过前端构建", flush=True)
        return False
    print("[reload] 前端源码变更，执行 npm run build ...", flush=True)
    proc = subprocess.run('"%s" run build' % npm, shell=True, cwd=str(web_dir),
                          capture_output=True, text=True, encoding="utf-8", errors="replace")
    if proc.returncode == 0:
        print("[reload] 前端构建完成", flush=True)
        return True
    print("[reload] 前端构建失败 rc=%s" % proc.returncode, flush=True)
    tail = (proc.stdout or "")[-1500:]
    if tail.strip():
        print(tail, flush=True)
    return False


def _supervise(control: "ServiceController", host: str, port: int,
               instance: str, finished: threading.Event) -> int:
    """监督进程：监听源码变化并重启 worker。"""
    try:
        import watchfiles
    except ImportError:
        print("[reload] 未安装 watchfiles，热更新不可用（pip install watchfiles）", flush=True)
        return 1

    worker = _Worker(control, host, port, instance)
    worker.start()
    backend_root = str(ROOT / "console")
    web_root = ROOT / "web" / "src"
    roots = [backend_root] + ([str(web_root)] if web_root.is_dir() else [])

    def watch_stop() -> None:
        while not finished.wait(0.25):
            request = _read_json(control.stop_path)
            if request.get("pid") == os.getpid() and request.get("instance") == instance:
                print("[server] 收到停止请求，正在关闭 worker ...", flush=True)
                finished.set()
                return

    threading.Thread(target=watch_stop, name="web-service-stop", daemon=True).start()
    print("[reload] 热更新已开启：监听 %s" % ", ".join(roots), flush=True)
    try:
        for changes in watchfiles.watch(*roots, stop_event=finished,
                                         watch_filter=watchfiles.DefaultFilter(),
                                         rust_timeout=800, yield_on_timeout=True):
            if finished.is_set():
                break
            if not changes:
                _rotate_log_if_needed(control.log_path)
                continue
            paths = [str(path) for _change, path in changes]
            if any(path.endswith(".py") for path in paths):
                print("[reload] 后端源码变更 (%s)，重启 worker ..." % paths[0], flush=True)
                _rotate_log_if_needed(control.log_path)
                worker.restart()
                if worker.wait_ready():
                    print("[reload] worker 已重启并通过健康检查", flush=True)
                else:
                    print("[reload] worker 重启后未通过健康检查，请查看 web_server.log", flush=True)
            if _web_build_enabled() and any(
                    path.startswith(str(web_root)) and
                    path.rsplit(".", 1)[-1] in {"ts", "tsx", "css", "json"}
                    for path in paths):
                _build_frontend()
    finally:
        worker.stop()
    return 0


def _serve_http(host: str, port: int, instance: str, stop_path: Path) -> int:
    import uvicorn

    app = run.prepare_app(host)
    server = uvicorn.Server(uvicorn.Config(app, host=host, port=port,
                                          timeout_graceful_shutdown=8))
    finished = threading.Event()

    def watch_stop() -> None:
        while not finished.wait(0.25):
            request = _read_json(stop_path)
            if request.get("pid") == os.getpid() and request.get("instance") == instance:
                server.should_exit = True
                return

    threading.Thread(target=watch_stop, name="web-service-stop", daemon=True).start()
    try:
        server.run()
        return 0 if server.started else 1
    finally:
        finished.set()


def worker(host: str, port: int, instance: str) -> int:
    """监督进程跨重启持主锁；worker 独占后端锁，禁止脱离监督进程启动。"""
    with singleton.acquire_backend(port, instance) as lock:
        if not lock:
            print(f"[worker] cannot acquire backend lock: {lock.describe()}", flush=True)
            return 2
        control = ServiceController(host=host, port=port)
        return _serve_http(host, port, instance, control.worker_stop_path)


def serve(host: str, port: int, instance: str) -> int:
    """监督进程：持有单实例锁，必要时拉起并重启 worker。"""
    control = ServiceController(host=host, port=port)
    reload_enabled = _reload_enabled()
    lock = singleton.acquire(port=port, launch_id=instance if reload_enabled else None)
    if not lock.ok:
        print(f"[server] another instance holds the lock: {lock.describe()}", flush=True)
        return 2
    finished = threading.Event()
    try:
        _write_json(control.state_path, {"pid": os.getpid(), "host": host, "port": port,
                                        "instance": instance,
                                        "started_at": lock.holder["started_at"],
                                        "supervisor": True})
        if reload_enabled:
            return _supervise(control, host, port, instance, finished)
        return _serve_http(host, port, instance, control.stop_path)
    finally:
        finished.set()
        try:
            for path in (control.state_path, control.stop_path, control.worker_stop_path):
                if _read_json(path).get("instance") == instance:
                    path.unlink(missing_ok=True)
        finally:
            lock.release()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", nargs="?", default="menu",
                        choices=["menu", "start", "stop", "restart", "status", "logs",
                                 "close", "serve", "worker"])
    run.add_bind_arguments(parser)
    parser.add_argument("--instance", default="")
    args = parser.parse_args(argv)
    try:
        if args.action == "serve":
            return serve(args.host, args.port, args.instance or uuid.uuid4().hex)
        if args.action == "worker":
            return worker(args.host, args.port, args.instance or uuid.uuid4().hex)
        control = ServiceController(host=args.host, port=args.port)
        if args.action == "menu":
            return control.menu()
        control.perform(args.action)
        return 0
    except (ServiceError, OSError) as exc:
        print(f"[error] {exc}", file=sys.stderr, flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
