# -*- coding: utf-8 -*-
"""大肥鱼（Whale）进程托管桥。

只做一件事：**控制 :8017 是否可用**，不参与大肥鱼内部业务。

状态机::

    idle ──ensure()──> starting ──健康──> running
      │                    │              │
      │                    ├─超时/退出──> error
      │                    └─取消──────> idle
      ├──端口已监听──> external（只读对端 PID，永不 terminate）
      └──崩溃重启 ≥3 次──> degraded

设计约束（design §2.5.2 / tasks T1-8）:

* **探测优先**：先 ``socket`` 连通再 ``GET /api/health`` 判 ``status == "ok"``；
* **外部实例不接管**：端口已被占用即 ``external``，不拉起、不终止；
* **关闭即停**：``stop()`` 只对 ``managed`` 进程生效；
* **崩溃退避**：非 0 退出 → 1/2/4 s 重启，≤3 次后 ``degraded``；
* **禁** ``--reload``：它会 fork 监护进程，父死孙存，破坏「不孤儿」；
* **禁** 默认 ``sys.executable``：本仓 venv(Py3.13) 无 pywin32 COM，大肥鱼需自带
  ``.venv``（解析顺序 ``WHALE_PYTHON`` → <鱼>/.venv/Scripts/python.exe → PATH ``python``）；
* 零新依赖：``subprocess`` / ``socket`` / ``urllib`` / ``netstat`` / ``tasklist``；
  ``psutil`` 仅可选（用于 RSS/CPU 采样），缺失时回落 ``tasklist`` 只测 RSS。

运行态（已 gitignore）: ``console/data/live_bridge.json``、``console/data/live_bridge.log``。
JSON 只记 ``pid/port/external/started_at/state/restarts``，**不落 token**。
"""
from __future__ import annotations

import csv

import http.client
import json
import logging
import os
import re
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from collections import deque
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Deque, Dict, List, Literal, Optional, Tuple

logger = logging.getLogger("console.live_bridge")

State = Literal["idle", "starting", "running", "external", "error", "degraded"]

HOST = "127.0.0.1"
PORT = 8017
HEALTH_URL = "http://%s:%d/api/health" % (HOST, PORT)

# 健康轮询: 200 ms × 40 次 (≤8 s)
HEALTH_INTERVAL_S = 0.2
HEALTH_TRIES = 40
# 崩溃退避 (秒) 与最大重启次数
BACKOFFS: Tuple[float, ...] = (1.0, 2.0, 4.0)
MAX_RESTARTS = 3
# 进程退出后保留的日志行数 (脱敏后)
TAIL_LINES = 20
# 资源告警阈值 (design §2.5.2)
RSS_LIMIT_MB = 600.0
CPU_LIMIT_PCT = 8.0
RESOURCE_CHECK_S = 10.0
# 日志轮转
MAX_LOG_BYTES = 2 * 1024 * 1024
LOG_KEEP_LINES = 400
MAX_LINE_CHARS = 800
MAX_ERROR_CHARS = 200

DATA_DIR = Path(__file__).resolve().parent / "data"
STATE_PATH = DATA_DIR / "live_bridge.json"
LOG_PATH = DATA_DIR / "live_bridge.log"

DEFAULT_WHALE_ROOT = Path.home() / "Desktop" / "大肥鱼"

# 凭据脱敏: ``token=xxx`` / ``"stream_key": "xxx"`` / ``Cookie: xxx`` / ``Bearer xxx``
#   另含直播侧的签名参数 (``sign`` / ``t_id`` / ``sessionid``) —— 大肥鱼
#   转发直播请求时会把这些参数打进日志, 不脱敏就等于把推流凭据落盘。
_SECRET_PAIR_RE = re.compile(
    r"(?i)\b(token|access_token|refresh_token|stream_?key|cookie|authorization"
    r"|secret|password|passwd|api_?key|sign|t_id|session_?id)\b"
    r"[\"']?\s*[:=]\s*(?:bearer\s+\S+|\"[^\"]*\"|'[^']*'|[^\s,;&\"'}]+)"
)
_SECRET_BEARER_RE = re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._\-]{6,}")
# 环境变量风格的凭据 (``WHALE_CONSOLE_TOKEN=xxx`` / ``CONSOLE_GATEWAY_TOKEN=xxx``)。
# 上面那个 ``\btoken\b`` 匹配不到 ``XXX_TOKEN`` (下划线是单词字符, 没有词边界),
# 所以要单独按"整个环境变量名"来判定。
_SECRET_ENV_RE = re.compile(
    r"(?i)\b([A-Za-z0-9_]{2,})\s*=\s*([^\s,;&\"'}\]]+)")
_SECRET_NAME_HINTS = (
    "token", "secret", "password", "passwd", "apikey", "api_key", "key",
    "sign", "sessionid", "session_id", "t_id", "cookie", "auth",
)
_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")

_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


# ---------------------------------------------------------------- 基础工具
def _looks_secret(name: str) -> bool:
    """环境变量名是否含凭据语义（``WHALE_CONSOLE_TOKEN`` 之类）。

    按 ``_`` 切词后逐段比对，避免 ``DESIGN`` / ``ASSIGN`` 这类含
    "sign" 子串的普通变量名被误判（误脱敏会让日志变得没法看）。
    """
    raw = str(name or "").lower()
    if not raw:
        return False
    parts = [p for p in re.split(r"[^a-z0-9]+", raw) if p]
    if not parts:
        return False
    for part in parts:
        if part in _SECRET_NAME_HINTS:
            return True
    return False


def _redact(text: Any) -> str:
    """把 token / stream_key / cookie 的值替换为 ``***``（日志与 error 必过此处）。"""
    s = _CTRL_RE.sub("", str(text or ""))
    s = _SECRET_PAIR_RE.sub(lambda m: m.group(1) + "=***", s)
    s = _SECRET_BEARER_RE.sub(r"\1***", s)
    # 环境变量形式的凭据: ``CONSOLE_GATEWAY_TOKEN=xxx``。
    s = _SECRET_ENV_RE.sub(
        lambda m: (m.group(1) + "=***") if _looks_secret(m.group(1))
        else m.group(0), s)
    return s


def _clip(text: str, limit: int) -> str:
    text = text.strip()
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _creationflags() -> int:
    # 实测：无控制台的父进程用 CREATE_NO_WINDOW 仍会拉起 conhost.exe（多一个黑窗口），
    # DETACHED_PROCESS 才是真正「无窗口」。管道通信不受影响。
    return int(getattr(subprocess, "DETACHED_PROCESS", 0)) if os.name == "nt" else 0


def _whale_root() -> Path:
    """大肥鱼根目录: ``WHALE_ROOT`` 环境变量 > 默认 ``~/Desktop/大肥鱼``。"""
    raw = os.environ.get("WHALE_ROOT", "").strip()
    return Path(raw) if raw else DEFAULT_WHALE_ROOT


def _resolve_python() -> Tuple[Optional[str], str]:
    """解析大肥鱼解释器，返回 ``(路径, 来源)``。

    顺序: ``WHALE_PYTHON`` → ``<鱼>/.venv/Scripts/python.exe`` → PATH ``python``。
    **绝不**回落 ``sys.executable``（本仓 venv 3.13 无 COM）。
    """
    override = os.environ.get("WHALE_PYTHON", "").strip()
    if override:
        return override, "env:WHALE_PYTHON"

    venv_py = _whale_root() / ".venv" / "Scripts" / "python.exe"
    if venv_py.is_file():
        return str(venv_py), "whale:.venv"

    for name in ("python.exe", "python"):
        found = _which(name)
        if found:
            return found, "path"
    return None, "missing"


def _which(name: str) -> Optional[str]:
    """跨平台 PATH 查找（不依赖 shutil.which 的 Windows 扩展名细节）。"""
    exts = [""]
    if os.name == "nt":
        exts = [".exe", ".bat", ".cmd", ""] if not name.lower().endswith(".exe") else [""]
    for raw in os.environ.get("PATH", "").split(os.pathsep):
        base = raw.strip('"').strip()
        if not base:
            continue
        for ext in exts:
            cand = Path(base) / (name + ext)
            if cand.is_file():
                return str(cand)
    return None


def _port_pid(port: int = PORT) -> Optional[int]:
    """反查监听 8017 的 PID（``netstat -ano``），仅读取不干预。"""
    args = ["netstat", "-ano", "-p", "TCP"]
    try:
        out = subprocess.run(args, capture_output=True, text=True, timeout=2.5,
                             errors="replace", creationflags=_creationflags())
    except (OSError, subprocess.SubprocessError):
        return None
    for line in (out.stdout or "").splitlines():
        parts = line.split()
        if len(parts) < 5 or parts[0].upper() != "TCP":
            continue
        if not parts[1].endswith(":%d" % port):
            continue
        if parts[3].upper() not in ("LISTENING", "LISTEN"):
            continue
        if parts[-1].isdigit():
            return int(parts[-1])
    return None


def _load_saved_state() -> Dict[str, Any]:
    """读取上次落盘的托管状态（只读；损坏时返回空字典）。"""
    try:
        obj = json.loads(STATE_PATH.read_text(encoding="utf-8"))
        return obj if isinstance(obj, dict) else {}
    except (OSError, ValueError):
        return {}


def _port_listening(port: int = PORT) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.2):
            return True
    except OSError:
        return False


def _wait_port_free(timeout_s: float = 3.0) -> bool:
    """等待端口释放（最多 ``timeout_s``），返回是否已空闲。"""
    deadline = time.monotonic() + max(0.0, timeout_s)
    while time.monotonic() < deadline:
        if not _port_listening():
            return True
        time.sleep(0.1)
    return not _port_listening()


def _http_health(timeout_s: float) -> bool:
    """``GET /api/health`` 且 ``status == "ok"``；禁走代理（本机回环）。"""
    if timeout_s <= 0:
        return False
    req = urllib.request.Request(HEALTH_URL, headers={"Accept": "application/json"})
    try:
        with _OPENER.open(req, timeout=timeout_s) as resp:
            if getattr(resp, "status", 0) != 200:
                return False
            raw = resp.read(4096)
        payload = json.loads(raw.decode("utf-8", "replace"))
    except (OSError, ValueError, http.client.HTTPException, urllib.error.URLError):
        return False
    return isinstance(payload, dict) and payload.get("status") == "ok"


def _rss_mb(pid: int) -> Optional[float]:
    """进程 RSS(MB)：``psutil`` 优先，缺失时用 ``tasklist`` 反查（零新依赖）。"""
    try:
        import psutil  # noqa: F401  # 可选依赖，缺失时回落 tasklist
    except ImportError:
        psutil = None
    if psutil is not None:
        try:
            return float(psutil.Process(pid).memory_info().rss) / (1024.0 * 1024.0)
        except (psutil.Error, OSError):
            return None

    args = ["tasklist", "/FI", "PID eq %d" % pid, "/FO", "CSV", "/NH"]
    try:
        out = subprocess.run(args, capture_output=True, text=True, timeout=2.5,
                             errors="replace", creationflags=_creationflags())
    except (OSError, subprocess.SubprocessError):
        return None
    for row in csv.reader((out.stdout or "").splitlines()):
        if len(row) < 2:
            continue
        m = re.search(r"([\d\.,\s]+)\s*K", row[-1], re.I)
        if not m:
            continue
        digits = re.sub(r"[^\d]", "", m.group(1))
        if digits:
            return float(int(digits)) / 1024.0
    return None


def _python_version(python: str) -> str:
    """探测目标解释器版本（供 COM 判定；失败不影响启动）。"""
    try:
        out = subprocess.run(
            [python, "-c", "import sys;print('%d.%d.%d %s' % (sys.version_info[0], sys.version_info[1], sys.version_info[2], '64bit' if sys.maxsize > 2**32 else '32bit'))"],
            capture_output=True, text=True, timeout=5.0, errors="replace",
            creationflags=_creationflags(),
        )
    except (OSError, subprocess.SubprocessError):
        return "unknown"
    text = (out.stdout or "").strip()
    return text.splitlines()[-1] if text else "unknown"


def _console_token() -> Optional[str]:
    """本项目控制台 token（注入大肥鱼 ``WHALE_CONSOLE_TOKEN``）；不打印。"""
    try:
        from .auth import get_token
        return get_token()
    except Exception as exc:  # noqa: BLE001 - token 缺失不应阻断托管
        logger.debug("live_bridge: token 读取失败: %s", _redact(exc))
        return None


# ---------------------------------------------------------------- 状态快照
@dataclass(frozen=True)
class HostState:
    state: State = "idle"
    port: int = PORT
    pid: Optional[int] = None
    external: bool = False
    restarts: int = 0
    started_ms: int = 0
    error: str = ""


# ---------------------------------------------------------------- 托管主体
class Host:
    """大肥鱼进程生命周期管理（单实例，线程安全）。"""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._log_lock = threading.Lock()
        self._closing = threading.Event()
        self._proc: Optional[subprocess.Popen] = None
        self._supervisor: Optional[threading.Thread] = None
        self._pump_thread: Optional[threading.Thread] = None
        self._state: State = "idle"
        self._pid: Optional[int] = None
        self._external = False
        self._restarts = 0
        self._started_ms = 0
        self._started_at = 0.0
        self._error = ""
        self._tail: Deque[str] = deque(maxlen=TAIL_LINES)
        self._banner_done = False
        self._cpu_proc: Any = None
        self._last_resource_check = 0.0


    # ------------------------------------------------------------ 只读视图
    def state(self) -> HostState:
        with self._lock:
            return self._snapshot()

    def _snapshot(self) -> HostState:
        error = _redact(self._error) if self._error else ""
        return HostState(
            state=self._state,
            port=PORT,
            pid=self._pid,
            external=self._external,
            restarts=self._restarts,
            started_ms=self._started_ms,
            error=_clip(error, MAX_ERROR_CHARS),
        )

    # ------------------------------------------------------------ 探活
    def probe(self, timeout_s: float = 0.4) -> bool:
        """端口可连 + ``/api/health`` 返回 ``status=ok``。总耗时 ≤ ``timeout_s``。"""
        budget = max(0.05, float(timeout_s))
        started = time.monotonic()
        try:
            with socket.create_connection((HOST, PORT), timeout=budget):
                pass
        except OSError:
            return False
        remain = budget - (time.monotonic() - started)
        return _http_health(max(0.05, remain))

    # ------------------------------------------------------------ 幂等启动
    def ensure(self) -> HostState:
        """幂等：已监听 → ``external``；本模块已拉起 → 原状态；否则拉起 ``managed``。"""
        with self._lock:
            if self._closing.is_set():
                return self._snapshot()

            proc = self._proc
            if proc is not None:
                if proc.poll() is None:
                    return self._snapshot()
                # 进程已退出但监管线程还没落地状态：先就地纠正，避免重复拉起。
                if self._state in ("running", "starting"):
                    self._state = "error"
                    self._error = "process_exited"
                    self._pid = None
                self._proc = None

            t0 = time.monotonic()
            if self.probe(0.4):
                pid = _port_pid()
                saved = _load_saved_state()
                # 上次本项目拉起、但父进程被强杀（如 taskkill /F）导致未回收的孤儿：
                # 先回收再按 managed 重新拉起；对真正的用户外部实例仍只登记不接管。
                if (pid and saved.get("pid") == pid
                        and not saved.get("external")
                        and saved.get("state") in ("running", "starting")):
                    self._log("ensure: 回收上次遗留的托管进程 pid=%d" % pid)
                    self._kill_tree(int(pid))
                    _wait_port_free(3.0)
                if self.probe(0.4):
                    self._enter_external(int((time.monotonic() - t0) * 1000))
                    return self._snapshot()

            self._reset_runtime()
            self._state = "starting"
            self._write_state()
            ok = self._spawn()
            if ok:
                self._start_supervisor()
            return self._snapshot()

    def _enter_external(self, elapsed_ms: int) -> None:
        """端口已有人监听：只登记对端 PID，不接管、不终止。"""
        pid = _port_pid()
        self._external = True
        self._pid = pid
        self._state = "external"
        self._error = ""
        self._restarts = 0
        self._started_ms = elapsed_ms
        self._started_at = time.time()
        self._write_state()
        self._log("external: 8017 已被占用 pid=%s（不接管）" % (pid if pid else "unknown"))

    # ------------------------------------------------------------ 关闭
    def stop(self, wait_s: float = 5.0) -> None:
        """仅对 ``managed``：``terminate()`` → 超时 ``taskkill /T /F /PID``。"""
        self._closing.set()
        try:
            with self._lock:
                proc = self._proc
                if self._external and proc is None:
                    self._log("stop: external 实例跳过（不终止对端）")
                    return
                if proc is None:
                    self._state = "idle"
                    self._pid = None
                    self._error = ""
                    self._write_state()
                    return
                pid = proc.pid
                self._log("stop: terminate pid=%d" % pid)
                try:
                    proc.terminate()
                except OSError:
                    pass
                try:
                    proc.wait(timeout=max(0.1, float(wait_s)))
                except subprocess.TimeoutExpired:
                    self._log("stop: 超时，强杀 pid=%d" % pid)
                    self._kill_tree(pid)
                    try:
                        proc.wait(timeout=2.0)
                    except subprocess.TimeoutExpired:
                        self._log("stop: 强杀后仍未退出 pid=%d" % pid)
                except OSError as exc:
                    self._log("stop: 等待异常 %s" % exc)
                self._proc = None
                self._pid = None
                self._cpu_proc = None
                self._state = "idle"
                self._error = ""
                self._started_ms = 0
                self._started_at = 0.0
                self._restarts = 0
                self._write_state()
                self._log("stop: 8017 已释放")
        finally:
            # 线程收尾: 监管线程与日志泵线程必须退出, 否则会留下拿着
            # 旧 stdout 管道的孤儿线程 (进程已被杀, 管道 EOF, 线程空转)。
            # 注意要在 ``_closing.clear()`` **之前** join —— 监管线程靠
            # ``_closing`` 退出, 先清掉标志它就永远不会停。
            self._stop_threads()
            self._closing.clear()

    def _stop_threads(self, timeout: float = 3.0) -> None:
        """收尾后台线程：监管线程 + 日志泵线程。

        ``_closing`` 必须在 join 之前保持置位（监管线程靠它退出），
        所以本方法在 ``stop()`` 的 finally 里、``_closing.clear()`` 之前调用。
        """
        th = self._supervisor
        if th is not None and th.is_alive():
            th.join(timeout)
        self._supervisor = None
        self._drain_pump(timeout)
        self._pump_thread = None

    def _kill_tree(self, pid: int) -> None:
        """终止进程树。

        Windows 用 ``taskkill /T /F``; POSIX 下 ``taskkill`` 不存在, 必须
        自己按进程组杀 —— 否则容器/Docker 部署时子进程会变成孤儿, 继续
        占着 8017 端口, 下一个实例起不来。
        """
        if os.name == "nt":
            args = ["taskkill", "/T", "/F", "/PID", str(pid)]
            try:
                subprocess.run(args, capture_output=True, text=True, timeout=5.0,
                               errors="replace", creationflags=_creationflags())
            except (OSError, subprocess.SubprocessError) as exc:
                self._log("taskkill: 失败 %s" % exc)
            return
        # POSIX: 先杀进程组 (start_new_session 建的组), 再兜底杀单个进程。
        # SIGKILL 在部分平台不存在, 逐个探测。
        for name in ("SIGTERM", "SIGKILL"):
            sig = getattr(signal, name, None)
            if sig is None:
                continue
            try:
                os.killpg(os.getpgid(pid), sig)
                break
            except (OSError, ProcessLookupError):
                continue
        else:
            try:
                os.kill(pid, signal.SIGTERM)
            except OSError as exc:
                self._log("kill: 失败 %s" % exc)

    # ------------------------------------------------------------ 拉起
    def _spawn(self) -> bool:
        """启动 uvicorn 并等待健康；返回是否成功。调用方需持有锁。"""
        python, source = _resolve_python()
        if not python:
            return self._fail("interpreter_missing",
                              "未找到大肥鱼解释器（WHALE_PYTHON / .venv / PATH 均无）")

        backend = _whale_root() / "backend"
        if not (backend / "app" / "main.py").is_file():
            return self._fail("whale_root_missing",
                              "大肥鱼入口不存在: %s" % (backend / "app" / "main.py"))

        env = os.environ.copy()
        env["PYTHONUNBUFFERED"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        token = _console_token()
        if token:
            env["WHALE_CONSOLE_TOKEN"] = token
            # 大肥鱼 config 的字段是 console_gateway_token,
            # pydantic-settings 只认 CONSOLE_GATEWAY_TOKEN 这个环境变量名。
            env["CONSOLE_GATEWAY_TOKEN"] = token

        args = [python, "-m", "uvicorn", "app.main:app",
                "--host", HOST, "--port", str(PORT)]
        # 禁止追加 --reload: 会 fork 监护进程，父死孙存，破坏「不孤儿」。

        self._log_banner(python, source)
        self._log("spawn: %s (cwd=%s)" % (" ".join(args), backend))
        t0 = time.monotonic()
        # POSIX 下必须新建会话: 否则子进程与本进程同属一个进程组,
        # ``_kill_tree`` 的 killpg 会把控制台自己一起杀掉。
        spawn_kwargs: Dict[str, Any] = {}
        if os.name != "nt":
            spawn_kwargs["start_new_session"] = True
        try:
            proc = subprocess.Popen(
                args, cwd=str(backend), env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, encoding="utf-8", errors="replace", bufsize=1,
                creationflags=_creationflags(),
                **spawn_kwargs,
            )
        except (OSError, ValueError) as exc:
            return self._fail("spawn_failed", "进程创建失败: %s" % exc)

        self._proc = proc
        self._pid = proc.pid
        self._external = False
        self._state = "starting"
        self._write_state()
        self._pump_into(proc)

        try:
            outcome = self._wait_healthy()
        except Exception as exc:                         # noqa: BLE001
            # 等待健康检查时抛异常 (如 health 探测未预期的错误): 必须把
            # 子进程收掉, 否则它已经占着 8017 端口却没人管 —— 孤儿进程,
            # 下次 ensure() 会因端口被占而误判成 external。
            self._log("spawn: 健康检查异常 %s" % _redact(exc))
            self._shutdown_proc_locked(proc, "health_check_exception")
            self._drain_pump()
            return self._fail("spawn_failed",
                              "健康检查异常: %s" % exc)
        elapsed_ms = int((time.monotonic() - t0) * 1000)
        if outcome == "ok":
            self._state = "running"
            self._started_ms = elapsed_ms
            self._started_at = time.time()
            self._error = ""
            self._write_state()
            self._log("running: 8017 健康，启动耗时 %d ms" % elapsed_ms)
            self._init_cpu_probe(proc.pid)
            self._check_resources(force=True)
            return True
        if outcome == "cancelled":
            self._shutdown_proc_locked(proc, "cancelled")
            self._drain_pump()
            self._state = "idle"
            self._error = ""
            self._write_state()
            return False
        if outcome == "exited":
            self._drain_pump()
            rc = proc.poll()
            detail = "进程启动即退出 rc=%s；末 %d 行:\n%s" % (
                rc, TAIL_LINES, self._tail_text())
            self._shutdown_proc_locked(proc, "")
            return self._fail("spawn_failed", detail)
        self._shutdown_proc_locked(proc, "health_timeout")
        self._drain_pump()
        budget_s = HEALTH_INTERVAL_S * HEALTH_TRIES
        return self._fail("health_timeout",
                          "%g s 内未返回 status=ok；末 %d 行:\n%s" % (
                              budget_s, TAIL_LINES, self._tail_text()))

    def _fail(self, code: str, detail: str) -> bool:
        self._state = "error"
        self._error = "%s: %s" % (code, _redact(detail))
        self._pid = None
        self._started_ms = 0
        self._write_state()
        self._log("error: %s" % self._error)
        return False

    def _wait_healthy(self) -> str:
        """200 ms × 40（≤8 s）轮询；返回 ok / exited / timeout / cancelled。"""
        deadline = time.monotonic() + HEALTH_INTERVAL_S * HEALTH_TRIES
        for _ in range(HEALTH_TRIES):
            if self._closing.is_set():
                return "cancelled"
            proc = self._proc
            if proc is not None and proc.poll() is not None:
                return "exited"
            cycle = time.monotonic()
            if self.probe(HEALTH_INTERVAL_S):
                return "ok"
            remain = deadline - time.monotonic()
            if remain <= 0:
                break
            idle = min(HEALTH_INTERVAL_S - (time.monotonic() - cycle), remain)
            if idle > 0:
                self._closing.wait(idle)
        return "timeout"

    def _shutdown_proc_locked(self, proc: Optional[subprocess.Popen], reason: str) -> None:
        """清理半死进程（仅 managed）。调用方需持有锁。"""
        if proc is None:
            return
        try:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=3.0)
                except subprocess.TimeoutExpired:
                    self._kill_tree(proc.pid)
                    try:
                        proc.wait(timeout=2.0)
                    except subprocess.TimeoutExpired:
                        self._log("清理: 强杀后仍未退出 pid=%d" % proc.pid)
        except OSError as exc:
            self._log("清理: 异常 %s" % exc)
        self._proc = None
        self._pid = None
        self._cpu_proc = None
        # 注意: 这里**不要**清 ``_pump_thread`` —— 日志泵线程还在读旧
        # stdout, 清掉引用后 ``_drain_pump()`` 就找不到它了, 末 20 行
        # 日志会缺失。线程由 ``_drain_pump()`` 负责收尾。
        if reason:
            self._log("清理: %s" % reason)

    # ------------------------------------------------------------ 崩溃重启
    def _start_supervisor(self) -> None:
        th = self._supervisor
        if th is not None and th.is_alive():
            return
        th = threading.Thread(target=self._supervise, name="whale-host-supervisor",
                              daemon=True)
        self._supervisor = th
        th.start()

    def _supervise(self) -> None:
        """运行态监控：崩溃 → 退避重启 ≤3 次；超过 → degraded；周期资源采样。"""
        try:
            while not self._closing.is_set():
                proc = self._proc
                if proc is None:
                    return
                rc = proc.poll()
                if rc is None:
                    self._check_resources()
                    self._closing.wait(1.0)
                    continue
                if self._closing.is_set():
                    return

                self._proc = None
                if rc == 0:
                    with self._lock:
                        if self._state == "running":
                            self._state = "idle"
                            self._pid = None
                            self._write_state()
                    self._log("supervisor: 进程正常退出")
                    return

                self._log("supervisor: 进程崩溃 rc=%s；末 %d 行:\n%s" % (
                    rc, TAIL_LINES, self._tail_text()))
                if not self._restart_with_backoff():
                    return
        except Exception as exc:  # noqa: BLE001 - 监管线程绝不能把异常抛给主流程
            self._log("supervisor: 异常退出 %s" % _redact(exc))

    def _restart_with_backoff(self) -> bool:
        """按 1/2/4 s 退避重启；返回 False 表示已放弃（degraded）。"""
        while self._restarts < MAX_RESTARTS:
            delay = BACKOFFS[min(self._restarts, len(BACKOFFS) - 1)]
            self._restarts += 1
            with self._lock:
                self._state = "starting"
                self._error = "restarting: 第 %d 次，退避 %.0fs" % (self._restarts, delay)
                self._write_state()
            self._log("restart: 第 %d/%d 次，退避 %.0fs" % (
                self._restarts, MAX_RESTARTS, delay))
            if self._closing.wait(delay):
                return False
            with self._lock:
                if self._closing.is_set():
                    return False
                self._state = "starting"
                ok = self._spawn()
                if ok:
                    return True
            self._log("restart: 第 %d 次失败（%s）" % (self._restarts, _redact(self._error)))
        with self._lock:
            self._state = "degraded"
            self._error = "unhealthy: 连续 %d 次重启失败" % self._restarts
            self._pid = None
            self._write_state()
        self._log("degraded: 已停止自动重启")
        return False

    # ------------------------------------------------------------ 资源
    def _init_cpu_probe(self, pid: int) -> None:
        self._last_resource_check = 0.0
        try:
            import psutil  # noqa: F401  # 可选依赖，缺失时回落 tasklist
        except ImportError:
            self._cpu_proc = None
            return
        try:
            self._cpu_proc = psutil.Process(pid)
            self._cpu_proc.cpu_percent(None)
        except (psutil.Error, OSError):
            self._cpu_proc = None

    def _check_resources(self, force: bool = False) -> None:
        """RSS > 600 MB 或 CPU > 8% → WARNING + ``error=resource_limit``（不改状态机）。"""
        proc = self._proc
        if proc is None or self._external:
            return
        now = time.monotonic()
        if not force and now - self._last_resource_check < RESOURCE_CHECK_S:
            return
        self._last_resource_check = now

        pid = proc.pid
        rss = _rss_mb(pid)
        cpu: Optional[float] = None
        if self._cpu_proc is not None:
            try:
                cpu = float(self._cpu_proc.cpu_percent(None))
            except (OSError, RuntimeError):
                cpu = None

        over: List[str] = []
        if rss is not None and rss > RSS_LIMIT_MB:
            over.append("rss=%.0fMB>%.0fMB" % (rss, RSS_LIMIT_MB))
        if cpu is not None and cpu > CPU_LIMIT_PCT:
            over.append("cpu=%.1f%%>%.0f%%" % (cpu, CPU_LIMIT_PCT))


        with self._lock:
            if over:
                self._error = "resource_limit: " + " ".join(over)
                logger.warning("live_bridge: %s", _redact(self._error))
                self._log("warn: %s" % " ".join(over))
            elif self._error.startswith("resource_limit"):
                self._error = ""
        self._write_state()

    # ------------------------------------------------------------ 日志
    def _log_banner(self, python: str, source: str) -> None:
        """首行记解释器版本（COM 判定依据）+ 本项目宿主版本。"""
        if self._banner_done:
            return
        self._banner_done = True
        self.rotate_logs()
        self._log("bridge: host_python=%s %d.%d.%d" % (
            sys.executable, sys.version_info[0], sys.version_info[1], sys.version_info[2]))
        self._log("bridge: whale_python=%s (%s) version=%s" % (
            python, source, _python_version(python)))

    def _log(self, line: str) -> None:
        text = _clip(_redact(line), MAX_LINE_CHARS)
        with self._log_lock:
            self._tail.append(text)
            try:
                DATA_DIR.mkdir(parents=True, exist_ok=True)
                with LOG_PATH.open("a", encoding="utf-8", errors="replace") as fh:
                    fh.write("%s %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), text))
            except OSError as exc:
                logger.debug("live_bridge: 日志写入失败: %s", _redact(exc))

    def _pump_into(self, proc: subprocess.Popen) -> None:
        """子进程 stdout/stderr 合流 → 脱敏写日志 + 环形 20 行。"""
        stream = proc.stdout
        if stream is None:
            return

        def run() -> None:
            try:
                for raw in stream:
                    line = raw.rstrip("\r\n")
                    if not line.strip():
                        continue
                    self._log(line)
            except (OSError, ValueError) as exc:
                self._log("pump: 读取中断 %s" % _redact(exc))
            finally:
                try:
                    stream.close()
                except OSError:
                    pass

        th = threading.Thread(target=run, name="whale-host-pump", daemon=True)
        self._pump_thread = th
        th.start()

    def _drain_pump(self, timeout: float = 0.5) -> None:
        """等 stderr 读取线程收尾，保证错误信息里的末 20 行完整。"""
        th = self._pump_thread
        if th is not None and th.is_alive():
            th.join(timeout)
        self._pump_thread = None

    def _tail_text(self) -> str:
        with self._log_lock:
            lines = list(self._tail)[-TAIL_LINES:]
        return "\n".join(lines) if lines else "(无输出)"

    def rotate_logs(self) -> None:
        """日志超 2 MB 时截断为末 400 行；写回前逐行脱敏。"""
        with self._log_lock:
            try:
                if not LOG_PATH.is_file():
                    return
                if LOG_PATH.stat().st_size <= MAX_LOG_BYTES:
                    return
                kept = LOG_PATH.read_text(encoding="utf-8", errors="replace").splitlines()
                kept = [_redact(x) for x in kept[-LOG_KEEP_LINES:]]
                LOG_PATH.write_text("\n".join(kept) + "\n", encoding="utf-8")
            except OSError as exc:
                logger.debug("live_bridge: 日志轮转失败: %s", _redact(exc))

    # ------------------------------------------------------------ 运行态
    def _write_state(self) -> None:
        """写 ``console/data/live_bridge.json``（**不含 token**，原子替换）。"""
        payload: Dict[str, Any] = {
            "pid": self._pid,
            "port": PORT,
            "external": bool(self._external),
            "started_at": int(self._started_at * 1000) if self._started_at else 0,
            "state": self._state,
            "restarts": self._restarts,
            "started_ms": self._started_ms,
            "updated_at": int(time.time() * 1000),
        }
        try:
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            tmp = STATE_PATH.with_name(STATE_PATH.name + ".tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, STATE_PATH)
        except OSError as exc:
            logger.debug("live_bridge: 状态写入失败: %s", _redact(exc))

    def _reset_runtime(self) -> None:
        self._external = False
        self._pid = None
        self._restarts = 0
        self._started_ms = 0
        self._started_at = 0.0
        self._error = ""

        self._cpu_proc = None
        # 先把上一轮的日志泵线程收尾再丢引用: 直接置 None 会让线程变成
        # 孤儿 (还在读旧 stdout 的管道)。
        self._drain_pump()
        self._tail.clear()


_host: Optional[Host] = None
_host_lock = threading.Lock()


def get_host() -> Host:
    """全局单例（懒建）。"""
    global _host
    with _host_lock:
        if _host is None:
            _host = Host()
        return _host