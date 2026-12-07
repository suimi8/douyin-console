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
import json
import logging
import os
import secrets
import shutil
import signal
import socket
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, AsyncIterator, Deque, Dict, List, Optional, Set, Tuple

import httpx

from .cryptobox import secure_file_permissions

_log = logging.getLogger("console.ai_proxy_manager")

_REPO_ROOT = Path(__file__).resolve().parent.parent
_PLUGINS_ROOT = _REPO_ROOT / "console" / "plugins"
_DEFAULT_DATA_ROOT = _REPO_ROOT / "console" / "data" / "plugins"

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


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
}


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
            try:
                os.killpg(pgid, signal.SIGTERM)
            except ProcessLookupError:
                return
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(pgid, signal.SIGKILL)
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
    """带线程安全日志环形缓冲的单个受管子进程句柄。"""

    def __init__(self, name: str, max_logs: int = 240) -> None:
        self.name = name
        self.proc: Optional[subprocess.Popen] = None
        self.started_at: Optional[float] = None
        self.last_exit_code: Optional[int] = None
        self.last_error: str = ""
        self._logs: Deque[str] = collections.deque(maxlen=max_logs)
        self._log_lock = threading.Lock()
        self._reader_thread: Optional[threading.Thread] = None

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
        self.proc = proc
        self.started_at = time.time()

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
                except Exception:
                    pass

        t = threading.Thread(target=_pump, name=f"sidecar-log-{self.name}", daemon=True)
        t.start()
        self._reader_thread = t

    def stop(self) -> None:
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
        self._proc = _ManagedProc("claude")
        self._lock = asyncio.Lock()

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
        accts_count = 0
        accts_file = self.data_dir / "accounts.json"
        if accts_file.is_file():
            try:
                raw = json.loads(accts_file.read_text(encoding="utf-8"))
                if isinstance(raw, dict) and isinstance(raw.get("accounts"), list):
                    accts_count = len(raw["accounts"])
                elif isinstance(raw, list):
                    accts_count = len(raw)
            except Exception:
                pass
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

    async def start(self, port: Optional[int] = None) -> Dict[str, Any]:
        async with self._lock:
            if port is not None and int(port) > 0:
                new_port = int(port)
                if new_port != self.port and self._proc.is_running():
                    await asyncio.to_thread(self._proc.stop)
                self.port = new_port
            if self._proc.is_running():
                return self.status()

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
                raise RuntimeError(f"Claude 反代启动失败: {err}")
            self._ensure_admin_key_in_config()
            _log.info("[claude-sidecar] started on %s (pid=%s)", self.base_url, self._proc.pid)
            return self.status()

    async def stop(self) -> Dict[str, Any]:
        async with self._lock:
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
        async with httpx.AsyncClient(trust_env=False, timeout=timeout) as client:
            resp = await client.request(
                method.upper(),
                url,
                params=params,
                json=json_body if raw_body is None else None,
                content=raw_body,
                headers=headers,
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
            async with httpx.AsyncClient(trust_env=False, timeout=timeout) as client:
                async with client.stream(
                    method.upper(),
                    url,
                    params=params,
                    json=json_body,
                    headers=headers,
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
        self._proxy_proc = _ManagedProc("mistral-proxy")
        self._gui_proc = _ManagedProc("mistral-gui")
        self._lock = asyncio.Lock()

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

    async def start(
        self,
        proxy_port: Optional[int] = None,
        gui_port: Optional[int] = None,
        *,
        start_proxy: bool = True,
        start_gui: bool = True,
    ) -> Dict[str, Any]:
        async with self._lock:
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
                "MISTRAL_ALLOW_EMPTY_POOL": "1",
            })

            if start_proxy and not self._proxy_proc.is_running():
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
                    raise RuntimeError(f"Mistral 反代服务启动失败: {err}")

            if start_gui and not self._gui_proc.is_running():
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
                    raise RuntimeError(f"Mistral 任务引擎启动失败: {err}")

            _log.info(
                "[mistral-sidecar] started proxy=%s (pid=%s) gui=%s (pid=%s)",
                self.proxy_base_url, self._proxy_proc.pid, self.gui_base_url, self._gui_proc.pid,
            )
            return self.status()

    async def stop(self) -> Dict[str, Any]:
        async with self._lock:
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
        async with httpx.AsyncClient(trust_env=False, timeout=timeout) as client:
            resp = await client.request(
                method.upper(),
                url,
                params=params,
                json=json_body if raw_body is None else None,
                content=raw_body,
                headers=headers,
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
            async with httpx.AsyncClient(trust_env=False, timeout=timeout) as client:
                async with client.stream(method.upper(), url, json=json_body, headers=headers) as resp:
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
        async with httpx.AsyncClient(trust_env=False, timeout=timeout) as client:
            resp = await client.request(
                method.upper(),
                url,
                params=params,
                json=json_body,
                headers=headers,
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
            async with httpx.AsyncClient(trust_env=False, timeout=timeout) as client:
                async with client.stream("GET", url, headers=headers) as resp:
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
# 统一管理器单例
# ==============================================================================
class AIProxyManager:
    def __init__(self) -> None:
        self.claude = ClaudeSidecar()
        self.mistral = MistralSidecar()

    async def shutdown_all(self) -> None:
        await asyncio.gather(
            self.claude.stop(),
            self.mistral.stop(),
            return_exceptions=True,
        )


_MANAGER: Optional[AIProxyManager] = None


def get_ai_proxy_manager() -> AIProxyManager:
    global _MANAGER
    if _MANAGER is None:
        _MANAGER = AIProxyManager()
    return _MANAGER


async def shutdown_all() -> None:
    if _MANAGER is not None:
        await _MANAGER.shutdown_all()
