# -*- coding: utf-8 -*-
"""P4 (2026-11-06): **按需开启**的插件子进程隔离 (opt-in)。

默认关闭。只有同时满足下面两条才由 :mod:`console.plugin_host` 拉起本模块:

* manifest 显式声明 ``"isolation": "subprocess"``;
* 设置 ``plugins.sandbox_enabled=true``。

其余全部走原来的同进程 :class:`~console.plugin_host.PluginContext` —— 现有插件
零感知, 行为一行不变。

协议 (stdin/stdout 上的 JSON Lines; **日志只准写 stderr**)
----------------------------------------------------------
子 -> 父::

    {"id": n, "op": "ctx_call", "method": "...", "args": [...], "kwargs": {...}}
    {"id": n, "op": "reply", "ok": true, "result": ...}
    {"op": "event", "event": "plugin.log"|"plugin.permission_denied", "payload": {...}}
    {"op": "crash", "error": "..."}

父 -> 子::

    {"id": n, "op": "ctx_result", "ok": bool, "result"/"error": {...}}
    {"id": n, "op": "lifecycle", "hook": "on_load", "args": [...]}
    {"op": "event", "name": "...", "payload": {...}, "source": "..."}
    {"op": "shutdown"}

每条**请求**都带 ``id``: 子进程的 ``ctx_call`` 由父进程回 ``ctx_result``; 父进程的
``lifecycle`` 由子进程回 ``reply``。父进程用 ``pending: Dict[int, Future]`` 等回包,
超时统一取 ``plugins.sandbox_timeout_s``, 到期即杀子进程 (真执行, 非声明)。

权限模型 (不降级)
------------------
* 子进程的 :class:`SandboxContext` 每次调用先按 manifest 声明的权限做本地闸门,
  拒绝时把 ``plugin.permission_denied`` 事件发给父进程落审计;
* 父进程再经**真正的** :class:`PluginContext` 执行一次 —— 权限、``PROTECTED_SETTINGS``
  (``guard_setting``)、写总开关 (``guard_write``)、SSRF 闸门全部原样复用。
  高危动作 (write:store / net:http / llm:call / settings:write) 因此被校验两次。

Windows 限制
------------
``plugins.sandbox_mem_mb`` 只是 **Advisory**: Windows 没有 ``setrlimit``, 本模块
**不声称**已强制执行内存上限, 该值只出现在 health / 审计文案里。超时是真执行的。

独立运行 (父进程用这个命令拉起)::

    python -m console.plugin_sandbox --plugin-dir <dir> --entry <entrypoint> \
        --plugin-id <id> --manifest '<json>'
"""
from __future__ import annotations

import argparse
import asyncio
import concurrent.futures
import importlib
import importlib.util
import inspect
import itertools
import json
import os
import re
import sys
import threading
import time
import types
from collections import deque
from pathlib import Path
from typing import Any, Callable, Deque, Dict, List, Optional, Tuple

from .events import Event
from .plugin_host import (ENTRY_CANDIDATES, RUN_HOOKS, PluginContext,
                          PluginError, PluginLoadError,
                          PluginPermissionError, call_maybe_await, wants_ctx)

REPO_ROOT = Path(__file__).resolve().parent.parent

#: 子进程就绪等待下限 (与 sandbox_timeout_s 解耦: 测试里超时会被调成 0.2s,
#: 但 Python 解释器 + 模块导入在 Windows 上本来就要几百毫秒)。
READY_TIMEOUT_MIN_S = 10.0

#: stderr 只保留尾部若干行给审计 (不能无界)。
_STDERR_LINES = 50

#: CRIT-06: 子进程最小允许继承的环境变量白名单 (显式剥离所有凭据/代理/部署密钥)
_SANDBOX_SAFE_ENV_KEYS = frozenset({
    "PATH", "SYSTEMROOT", "WINDIR", "PATHEXT", "COMSPEC",
    "TEMP", "TMP", "TMPDIR", "HOME", "USERPROFILE",
    "HOMEDRIVE", "HOMEPATH", "SYSTEMDRIVE", "OS",
    "LANG", "LC_ALL", "LC_CTYPE",
    "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE",
    "PYTHONUTF8", "PYTHONPATH",
})

#: CRIT-06: 子进程并发 ctx_call 并发度与等待队列上限
_MAX_CONCURRENT_CTX_CALLS = 16
_MAX_PENDING_CTX_TASKS = 64

#: CRIT-06: 子进程自定义审计/事件 topic 格式与宿主保留事件黑名单
_CHILD_EVENT_TOPIC_RE = re.compile(r"^plugin\.[a-z0-9_.-]{1,64}$")
_RESERVED_HOST_PLUGIN_EVENTS = frozenset({
    "plugin.state",
    "plugin.installed",
    "plugin.uninstalled",
    "plugin.enabled",
    "plugin.disabled",
    "plugin.reloaded",
    "plugin.sandbox_started",
    "plugin.sandbox_ready",
    "plugin.permission_denied",
    "plugin.write_blocked",
    "plugin.setting_blocked",
    "plugin.invalid_manifest",
    "plugin.load_failed",
    "plugin.crashed",
})


# ====================================================================== 错误
class SandboxTimeout(PluginError):
    """子进程调用超时 (父进程已杀进程)。"""


class SandboxHookError(PluginError):
    """子进程里钩子抛异常, 但进程仍然存活 (不是崩溃)。"""


def _jsonable(value: Any) -> Any:
    """把返回值压成可 JSON 化的结构; 序列化不了时退化成 repr。"""
    try:
        json.dumps(value, ensure_ascii=False)
        return value
    except (TypeError, ValueError):
        return repr(value)


def _error_payload(exc: BaseException) -> Dict[str, Any]:
    out = {"type": type(exc).__name__,
           "message": "%s: %s" % (type(exc).__name__, exc)}
    if isinstance(exc, PluginPermissionError):
        out.update({"permission": exc.permission, "action": exc.action,
                    "reason": exc.reason})
    return out


def _exception_from(err: Any, plugin_id: str) -> Exception:
    """把子进程回包里的 error 还原成宿主侧异常。"""
    if not isinstance(err, dict):
        return PluginError(str(err or "插件子进程错误"))
    name = str(err.get("type") or "PluginError")
    msg = str(err.get("message") or name)
    if name == "PluginPermissionError":
        return PluginPermissionError(plugin_id,
                                     str(err.get("permission") or "?"),
                                     str(err.get("action") or ""),
                                     str(err.get("reason") or ""))
    if name == "PluginLoadError":
        return PluginLoadError(msg)
    return PluginError(msg)


# ====================================================================== 子进程
_OUT_LOCK = threading.Lock()


def _write_line(obj: Dict[str, Any]) -> None:
    """向 stdout 写一行 JSON (线程安全; stdout 只准出现 JSON)。"""
    data = (json.dumps(obj, ensure_ascii=True, default=str) + "\n").encode("utf-8")
    with _OUT_LOCK:
        buf = getattr(sys.stdout, "buffer", None)
        if buf is None:                        # 极端情况: 无 buffer 的伪 stdout
            sys.stdout.write(data.decode("utf-8"))
            sys.stdout.flush()
            return
        buf.write(data)
        buf.flush()


class _Reply:
    __slots__ = ("ok", "result", "error")

    def __init__(self, ok: bool, result: Any = None, error: Any = None):
        self.ok = bool(ok)
        self.result = result
        self.error = error


class _ChildRuntime:
    """子进程侧的协议泵: stdin 读线程 + asyncio 主循环。"""

    def __init__(self, plugin_id: str, manifest: Dict[str, Any],
                 timeout: float, full_trust: bool):
        self.plugin_id = plugin_id
        self.manifest = manifest
        self.timeout = float(timeout or 30.0)
        self.full_trust = bool(full_trust)
        self.loop: Optional[asyncio.AbstractEventLoop] = None
        self.instance: Any = None
        self.exit_code = 0
        self.dynamic_subs: Dict[str, Callable] = {}
        self._lock = threading.Lock()
        self._pending: Dict[int, concurrent.futures.Future] = {}
        self._ids = itertools.count(1)
        self._bg: set = set()
        self._shutdown: Optional[asyncio.Event] = None
        self._run_task: Optional[asyncio.Task] = None

    # ------------------------------------------------------------ 主流程
    async def run(self) -> int:
        self.loop = asyncio.get_running_loop()
        self._shutdown = asyncio.Event()
        threading.Thread(target=self._read_stdin, name="plugin-sandbox-stdin",
                         daemon=True).start()
        ctx = SandboxContext(self, self.plugin_id, self.manifest)
        root = Path(os.environ.get("DY_PLUGIN_SANDBOX_DIR") or ".")
        self.instance = _load_plugin(self.plugin_id, root,
                                     str(self.manifest.get("entrypoint") or ""), ctx)
        _write_line({"op": "event", "event": "plugin.sandbox_ready",
                     "payload": {"plugin_id": self.plugin_id,
                                 "pid": os.getpid()}})
        await self._shutdown.wait()
        for task in list(self._bg):
            task.cancel()
        if self._run_task is not None and not self._run_task.done():
            self._run_task.cancel()
        return self.exit_code

    # ------------------------------------------------------------ 输出/请求
    def send(self, obj: Dict[str, Any]) -> None:
        _write_line(obj)

    def reply(self, rid: Any, ok: bool, result: Any = None,
              error: Any = None) -> None:
        msg: Dict[str, Any] = {"id": rid, "op": "reply", "ok": bool(ok)}
        if ok:
            msg["result"] = _jsonable(result)
        else:
            msg["error"] = error or {"type": "PluginError", "message": "未知错误"}
        self.send(msg)

    def request(self, method: str, args: Tuple[Any, ...],
                kwargs: Dict[str, Any]) -> concurrent.futures.Future:
        rid = next(self._ids)
        fut: concurrent.futures.Future = concurrent.futures.Future()
        with self._lock:
            self._pending[rid] = fut
        self.send({"id": rid, "op": "ctx_call", "method": method,
                   "args": [_jsonable(a) for a in args],
                   "kwargs": {k: _jsonable(v) for k, v in kwargs.items()}})
        return fut

    # ------------------------------------------------------------ 读线程
    def _read_stdin(self) -> None:
        stream = getattr(sys.stdin, "buffer", sys.stdin)
        try:
            while True:
                line = stream.readline()
                if not line:
                    break
                line = line.strip()
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                except Exception:
                    continue
                if not isinstance(msg, dict):
                    continue
                if msg.get("op") == "ctx_result":
                    self._resolve(msg)
                else:
                    self._post(self._handle, msg)
        finally:
            self._post(self._on_eof)

    def _post(self, fn: Callable, *args: Any) -> None:
        loop = self.loop
        if loop is None or loop.is_closed():
            return
        try:
            loop.call_soon_threadsafe(self._spawn, fn, *args)
        except RuntimeError:                    # 循环已关闭
            pass

    def _spawn(self, fn: Callable, *args: Any) -> None:
        task = asyncio.create_task(fn(*args))
        self._bg.add(task)
        task.add_done_callback(self._bg.discard)

    def _resolve(self, msg: Dict[str, Any]) -> None:
        rid = msg.get("id")
        with self._lock:
            fut = self._pending.pop(rid, None)
        if fut is None or fut.done():
            return
        fut.set_result(_Reply(msg.get("ok"), msg.get("result"),
                              msg.get("error")))

    def _on_eof(self) -> None:
        """父进程关掉了 stdin (正常关停或父进程消失) —— 退出。"""
        if self._shutdown is not None:
            self._shutdown.set()

    # ------------------------------------------------------------ 消息处理
    async def _handle(self, msg: Dict[str, Any]) -> None:
        op = msg.get("op")
        if op == "shutdown":
            if self._shutdown is not None:
                self._shutdown.set()
            return
        if op == "lifecycle":
            await self._handle_lifecycle(msg)
            return
        if op == "event":
            await self._handle_event(msg)
            return

    async def _handle_lifecycle(self, msg: Dict[str, Any]) -> None:
        hook = str(msg.get("hook") or "")
        args = list(msg.get("args") or [])
        rid = msg.get("id")
        try:
            if hook == "on_enable":
                await self._call_hook(hook, args)
                self._start_run()
            elif hook == "on_disable":
                self._stop_run()
                await self._call_hook(hook, args)
            else:
                await self._call_hook(hook, args)
        except Exception as exc:                # 回包必须是异常描述, 不能裸抛
            self.reply(rid, False, error=_error_payload(exc))
            return
        self.reply(rid, True, None)

    async def _call_hook(self, name: str, args: List[Any]) -> Any:
        fn = getattr(self.instance, name, None)
        if fn is None or not callable(fn):
            return None
        return await call_maybe_await(fn, *args)

    async def _handle_event(self, msg: Dict[str, Any]) -> None:
        name = str(msg.get("name") or "")
        payload = msg.get("payload")
        if not isinstance(payload, dict):
            payload = {}
        inst = self.instance
        if inst is None or not name:
            return
        attr = "on_" + name.replace(".", "_").replace("*", "all")
        fn = getattr(inst, attr, None)
        if not callable(fn):
            fn = getattr(inst, "on_event", None)
        if not callable(fn):
            fn = self._local_handler(name)
        if not callable(fn):
            return
        ev = Event.make(name, payload, source=str(msg.get("source") or "host"),
                        account_id=msg.get("account_id"),
                        room_id=msg.get("room_id"))
        try:
            await call_maybe_await(fn, ev)
        except Exception as exc:
            # 回调异常只上报计数, 不升级成崩溃 (与同进程语义一致)
            self.send({"op": "event", "event": "plugin.handler_error",
                       "payload": {"event": name,
                                   "error": "%s: %s" % (type(exc).__name__, exc)}})

    def _local_handler(self, name: str) -> Optional[Callable]:
        fn = self.dynamic_subs.get(name)
        if callable(fn):
            return fn
        if "." in name:
            return self.dynamic_subs.get(name.rsplit(".", 1)[0] + ".*")
        return None

    # ------------------------------------------------------------ 长驻任务
    def _start_run(self) -> None:
        if self._run_task is not None and not self._run_task.done():
            return
        inst = self.instance
        fn = None
        for name in RUN_HOOKS:
            cand = getattr(inst, name, None)
            if callable(cand):
                fn = cand
                break
        if fn is None:
            return

        async def _runner() -> None:
            r = fn()
            if inspect.isawaitable(r):
                await r

        self._run_task = asyncio.create_task(_runner())
        self._run_task.add_done_callback(self._on_run_done)

    def _stop_run(self) -> None:
        if self._run_task is not None and not self._run_task.done():
            self._run_task.cancel()
        self._run_task = None

    def _on_run_done(self, task: asyncio.Task) -> None:
        if task.cancelled():
            return
        exc = task.exception()
        if exc is None:
            return
        self.send({"op": "crash",
                   "error": "%s: %s" % (type(exc).__name__, exc)})
        self.exit_code = 1
        if self._shutdown is not None:
            self._shutdown.set()


# ====================================================================== ctx
class SandboxContext:
    """子进程里的 :class:`PluginContext` 替身: 每个方法都转成 RPC。

    同步方法阻塞等 ``ctx_result`` (插件常见写法是同步调用); 异步方法 await 同一
    机制。方法名与权限表**对齐** :attr:`PluginContext.CAPABILITIES`, 并保留
    ``get_setting`` / ``set_setting`` / ``publish`` / ``emit`` 这几个别名。
    """

    CAPABILITIES = PluginContext.CAPABILITIES

    def __init__(self, runtime: _ChildRuntime, plugin_id: str,
                 manifest: Dict[str, Any], config: Optional[Dict[str, Any]] = None):
        self._rt = runtime
        self.plugin_id = plugin_id
        self.manifest = manifest
        self.config = dict(config or manifest.get("config") or {})
        self._permissions: frozenset[str] = frozenset(manifest.get("permissions") or [])
        self.denied: List[Dict[str, Any]] = []
        self.calls: Dict[str, int] = {}
        self.stats: Dict[str, Any] = {"calls": 0, "denied": 0,
                                      "llm_calls": 0, "http_calls": 0,
                                      "store_writes": 0, "events": 0}

    @property
    def permissions(self) -> frozenset[str]:
        """已声明的权限集合 (只读不可变 frozenset, 防止子进程内插件篡改提权)。"""
        return self._permissions

    # ------------------------------------------------------------ 闸门
    @property
    def full_trust(self) -> bool:
        """启动时的信任模式快照 (宿主侧会再按实时值校验一次)。"""
        return bool(self._rt.full_trust)

    def granted(self, permission: str) -> bool:
        return permission in self.permissions or self.full_trust

    def require(self, permission: str, action: str = "") -> None:
        if self.granted(permission):
            return
        self._deny(permission, action)

    def _deny(self, permission: str, action: str, reason: str = "") -> None:
        self.stats["denied"] += 1
        if len(self.denied) < 100:
            self.denied.append({"ts": time.time(), "permission": permission,
                                "action": action})
        # 审计不能只在子进程内存里: 上报父进程, 由宿主照旧写 event_log。
        self._rt.send({"op": "event", "event": "plugin.permission_denied",
                       "payload": {"permission": permission,
                                   "action": action}})
        raise PluginPermissionError(self.plugin_id, permission, action, reason)

    def _note(self, name: str) -> None:
        self.stats["calls"] += 1
        self.calls[name] = self.calls.get(name, 0) + 1

    def permissions_public(self) -> List[Dict[str, Any]]:
        return [{"name": p, "declared": p in self.permissions,
                 "granted": self.granted(p)}
                for p in sorted(self.permissions)]

    # ------------------------------------------------------------ RPC
    def _sync(self, method: str, *args: Any, **kw: Any) -> Any:
        fut = self._rt.request(method, args, kw)
        try:
            reply = fut.result(timeout=self._rt.timeout + 5)
        except concurrent.futures.TimeoutError:
            fut.cancel()
            raise PluginError("ctx 调用超时: %s" % method)
        if not reply.ok:
            raise _exception_from(reply.error, self.plugin_id)
        return reply.result

    async def _async(self, method: str, *args: Any, **kw: Any) -> Any:
        fut = self._rt.request(method, args, kw)
        try:
            reply = await asyncio.wait_for(asyncio.wrap_future(fut),
                                           timeout=self._rt.timeout + 5)
        except (asyncio.TimeoutError, TimeoutError):
            raise PluginError("ctx 调用超时: %s" % method)
        if not reply.ok:
            raise _exception_from(reply.error, self.plugin_id)
        return reply.result

    # ------------------------------------------------------------ 日志
    def log(self, message: str, level: str = "info") -> None:
        self._rt.send({"op": "event", "event": "plugin.log",
                       "payload": {"level": level,
                                   "message": str(message)[:500]}})

    def audit_extra(self, topic: str, payload: Any) -> None:
        self._rt.send({"op": "event", "event": "plugin.audit_extra",
                       "payload": {"topic": topic, "payload": payload}})

    # ------------------------------------------------------------ 设置
    def read_setting(self, path: str, default: Any = None) -> Any:
        self.require("settings:read", "read_setting:%s" % path)
        self._note("read_setting")
        return self._sync("read_setting", path, default)

    async def write_setting(self, path: str, value: Any) -> Dict[str, Any]:
        self.require("settings:write", "write_setting:%s" % path)
        self._note("write_setting")
        return await self._async("write_setting", path, value)

    def get_setting(self, path: str, default: Any = None) -> Any:
        return self.read_setting(path, default)

    async def set_setting(self, path: str, value: Any) -> Dict[str, Any]:
        return await self.write_setting(path, value)

    # ------------------------------------------------------------ 事件
    def emit_event(self, name: str, payload: Optional[Dict[str, Any]] = None,
                   **kw: Any) -> int:
        self.require("events:publish", "emit_event:%s" % name)
        self.stats["events"] += 1
        self._note("emit_event")
        return int(self._sync("emit_event", name, payload, **kw) or 0)

    def publish(self, name: str, payload: Optional[Dict[str, Any]] = None,
                **kw: Any) -> int:
        return self.emit_event(name, payload, **kw)

    def emit(self, name: str, payload: Optional[Dict[str, Any]] = None,
             **kw: Any) -> int:
        return self.emit_event(name, payload, **kw)

    def subscribe(self, event: str, handler: Callable, label: str = "") -> Any:
        self.require("events:subscribe", "subscribe:%s" % event)
        self._note("subscribe")
        self._rt.dynamic_subs[str(event)] = handler
        self._sync("subscribe", event, label)
        return str(event)

    def unsubscribe(self, sub: Any = None, event: Optional[str] = None) -> int:
        self.require("events:subscribe", "unsubscribe")
        self._note("unsubscribe")
        names = [str(event)] if event else list(self._rt.dynamic_subs)
        for n in names:
            self._rt.dynamic_subs.pop(n, None)
        self._sync("unsubscribe", event)
        return 1

    # ------------------------------------------------------------ LLM / 网络
    async def call_llm(self, messages: List[Dict[str, str]],
                       **kw: Any) -> Dict[str, Any]:
        self.require("llm:call", "call_llm")
        self.stats["llm_calls"] += 1
        self._note("call_llm")
        return await self._async("call_llm", messages, **kw)

    async def http_get(self, url: str, params: Optional[Dict[str, Any]] = None,
                       headers: Optional[Dict[str, str]] = None,
                       timeout: Optional[float] = None) -> Dict[str, Any]:
        self.require("net:http", "http_get")
        self.stats["http_calls"] += 1
        self._note("http_get")
        return await self._async("http_get", url, params=params,
                                 headers=headers, timeout=timeout)

    def read_accounts(self) -> List[Dict[str, Any]]:
        self.require("read:accounts", "read_accounts")
        self._note("read_accounts")
        return self._sync("read_accounts")

    # ------------------------------------------------------------ 数据
    def store_query(self, sql: str, args: Any = ()) -> List[Dict[str, Any]]:
        self.require("read:store", "store_query")
        self._note("store_query")
        return self._sync("store_query", sql, list(args or ()))

    async def store_event(self, topic: str, payload: Any,
                          room_id: Optional[str] = None) -> None:
        self.stats["store_writes"] += 1
        self._note("store_event")
        await self._async("store_event", topic, payload, room_id=room_id)

    async def store_room_sample(self, sample: Dict[str, Any]) -> None:
        self.require("write:store", "store_room_sample")
        self.stats["store_writes"] += 1
        self._note("store_room_sample")
        await self._async("store_room_sample", sample)

    # ------------------------------------------------------------ 分析
    def analytics_series(self, room_id: str, minutes: int = 30,
                         bucket_s: int = 60) -> Dict[str, Any]:
        self.require("analytics:read", "analytics_series")
        self._note("analytics_series")
        return self._sync("analytics_series", room_id, minutes, bucket_s)

    def analytics_summary(self, room_id: str, minutes: int = 60) -> Dict[str, Any]:
        self.require("analytics:read", "analytics_summary")
        self._note("analytics_summary")
        return self._sync("analytics_summary", room_id, minutes)

    def analytics_top_speakers(self, room_id: str, minutes: int = 30,
                               limit: int = 20) -> List[Dict[str, Any]]:
        self.require("analytics:read", "analytics_top_speakers")
        self._note("analytics_top_speakers")
        return self._sync("analytics_top_speakers", room_id, minutes, limit)

    # ------------------------------------------------------------ 杂项
    def info(self) -> Dict[str, Any]:
        return {"plugin_id": self.plugin_id, "full_trust": self.full_trust,
                "permissions": sorted(self.permissions),
                "capabilities": self.CAPABILITIES,
                "stats": dict(self.stats), "denied": len(self.denied),
                "isolation": "subprocess"}


# ====================================================================== 装载
def _re_sub(value: str) -> str:
    return "".join(c if (c.isalnum() or c == "_") else "_" for c in value)


def _entry_path(root: Path, entrypoint: str) -> Path:
    mod = entrypoint.split(":", 1)[0]
    cand = (root / mod).resolve()
    if not str(cand).startswith(str(root.resolve()) + os.sep):
        raise PluginLoadError("entrypoint 越界: %s" % entrypoint)
    if not cand.exists():
        raise PluginLoadError("entrypoint 文件不存在: %s" % cand)
    return cand


def _build_instance(mod: Any, attr: Optional[str], ctx: SandboxContext) -> Any:
    """与 ``plugin_host._build_instance`` 同款探测顺序 (模块/类/工厂 + ctx)。"""
    cands: List[Any] = []
    if attr:
        if not hasattr(mod, attr):
            raise PluginLoadError("入口属性 %r 在模块里不存在" % attr)
        cands.append(getattr(mod, attr))
    else:
        for c in ENTRY_CANDIDATES:
            if hasattr(mod, c):
                cands.append(getattr(mod, c))
        cands.append(mod)
    last: Optional[BaseException] = None
    for cand in cands:
        try:
            if isinstance(cand, types.ModuleType):
                return cand
            if inspect.isclass(cand):
                init = cand.__dict__.get("__init__")
                if init is None or not wants_ctx(init):
                    return cand()
                return cand(ctx)
            if callable(cand):
                r = cand(ctx) if wants_ctx(cand) else cand()
                return r if r is not None else cand
            return cand
        except TypeError as exc:
            last = exc
            continue
    raise PluginLoadError("入口不可用: %s" % (last or "没有可用入口"))


def _load_plugin(plugin_id: str, root: Path, entry: str,
                 ctx: SandboxContext) -> Any:
    """与 ``plugin_host._import_entry`` 等价的加载逻辑 (文件 / 点分模块)。"""
    mod_path, attr = entry.split(":", 1) if ":" in entry else (entry, None)
    mod_name = "dyplugin_%s" % _re_sub(plugin_id)
    if mod_path.endswith(".py"):
        f = _entry_path(root, mod_path)
        spec = importlib.util.spec_from_file_location(mod_name, f)
        if spec is None or spec.loader is None:
            raise PluginLoadError("无法为 %s 创建 import spec" % f)
        mod = importlib.util.module_from_spec(spec)
        sys.modules[mod_name] = mod
        try:
            spec.loader.exec_module(mod)
        except BaseException:
            sys.modules.pop(mod_name, None)
            raise
    else:
        pkg_name = mod_name + "_pkg"
        pkg = types.ModuleType(pkg_name)
        pkg.__path__ = [str(root)]              # type: ignore[attr-defined]
        pkg.__package__ = pkg_name
        sys.modules[pkg_name] = pkg
        full = "%s.%s" % (pkg_name, mod_path)
        try:
            mod = importlib.import_module(full)
        except BaseException:
            sys.modules.pop(pkg_name, None)
            sys.modules.pop(full, None)
            raise
    return _build_instance(mod, attr, ctx)


# ====================================================================== 父进程
class SandboxProcess:
    """父进程侧的子进程句柄: 启动 / 转发事件 / 代执行 ctx / 超时杀进程。"""

    def __init__(self, manager: Any, plugin_id: str, root: Path,
                 manifest: Dict[str, Any], ctx: PluginContext,
                 timeout: float = 30.0, mem_mb: int = 256,
                 python: Optional[str] = None,
                 fs_guard_spec: Optional[Dict[str, Any]] = None):
        self._manager = manager
        # 强制隔离 (enforce 模式): 文件系统白名单 spec, 由子进程侧装审计钩子。
        # None = 不装 (audit 模式 / 官方插件), 子进程行为与今天完全一致。
        self.fs_guard_spec = fs_guard_spec
        self.plugin_id = plugin_id
        self.root = Path(root)
        self.manifest = dict(manifest or {})
        self.ctx = ctx
        self.timeout = float(timeout or 30.0)
        # SEC-54: 支持 Windows 平台物理内存监控与超限查杀
        self.mem_mb = int(mem_mb or 256)
        self._python = python or sys.executable
        self._proc: Optional[asyncio.subprocess.Process] = None
        self._reader: Optional[asyncio.Task] = None
        self._err_reader: Optional[asyncio.Task] = None
        self._watcher: Optional[asyncio.Task] = None
        self._ready = asyncio.Event()
        self._exited = asyncio.Event()
        self._wlock = asyncio.Lock()
        self._ctx_sem: Optional[asyncio.Semaphore] = None
        self._pending: Dict[int, asyncio.Future] = {}
        self._tasks: set = set()
        self._ids = itertools.count(1)
        self._stderr: Deque[str] = deque(maxlen=_STDERR_LINES)
        self.returncode: Optional[int] = None
        self.killed = False
        self.kill_reason = ""
        self.started_at = 0.0
        self.ready_info: Dict[str, Any] = {}

    # ------------------------------------------------------------ 属性
    @property
    def pid(self) -> Optional[int]:
        return self._proc.pid if self._proc is not None else None

    @property
    def is_running(self) -> bool:
        return self._proc is not None and self._proc.returncode is None

    @property
    def stderr_tail(self) -> str:
        return "".join(self._stderr)

    def public(self) -> Dict[str, Any]:
        return {"pid": self.pid, "returncode": self.returncode,
                "running": self.is_running, "killed": self.killed,
                "kill_reason": self.kill_reason,
                "isolation": "subprocess",
                # Advisory: 仅声明, 未强制执行 (Windows 无 setrlimit)
                "mem_limit_advisory_mb": self.mem_mb,
                "mem_limit_enforced": False,
                "uptime_s": (round(time.time() - self.started_at, 1)
                             if self.started_at else None),
                "stderr_tail": self.stderr_tail}

    # ------------------------------------------------------------ 启动
    def _argv(self) -> List[str]:
        return [
            self._python, "-m", "console.plugin_sandbox",
            "--plugin-dir", str(self.root),
            "--entry", str(self.manifest.get("entrypoint") or ""),
            "--plugin-id", self.plugin_id,
            "--manifest", json.dumps(self.manifest, ensure_ascii=True),
            "--timeout", str(self.timeout),
            "--mem-mb", str(self.mem_mb),
            "--full-trust", "1" if self._manager.full_trust() else "0",
        ]

    @staticmethod
    def _build_safe_env(plugin_root: Path) -> Dict[str, str]:
        """构造最小白名单环境变量, 显式剥离 DY_CONSOLE_TOKEN / API Key / 代理密钥等敏感变量。"""
        env: Dict[str, str] = {}
        for k, v in os.environ.items():
            ku = k.upper()
            if ku in _SANDBOX_SAFE_ENV_KEYS:
                env[k] = v
        # 统一规范 PYTHONPATH / Python 编码与沙箱目录
        prev_pp = env.pop("PYTHONPATH", "") or env.pop("pythonpath", "")
        env["PYTHONPATH"] = os.pathsep.join(
            [str(REPO_ROOT)] + ([prev_pp] if prev_pp else [])
        )
        env["PYTHONUTF8"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONUNBUFFERED"] = "1"
        env["DY_PLUGIN_SANDBOX_DIR"] = str(plugin_root)
        return env

    async def start(self) -> "SandboxProcess":
        if self.is_running:
            return self
        env = self._build_safe_env(self.root)
        # 强制隔离 (enforce 模式): 文件系统白名单 spec 走环境变量传给子进程,
        # 子进程侧装审计钩子 (真执行)。audit 模式 / 官方插件不传 = 行为不变。
        if self.fs_guard_spec:
            env["DY_PLUGIN_FS_GUARD"] = json.dumps(self.fs_guard_spec,
                                                   ensure_ascii=True)
        self._ctx_sem = asyncio.Semaphore(_MAX_CONCURRENT_CTX_CALLS)
        self._ready = asyncio.Event()
        self._exited = asyncio.Event()
        self._stderr.clear()
        self.returncode = None
        self.started_at = time.time()
        self._proc = await asyncio.create_subprocess_exec(
            *self._argv(), stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            cwd=str(REPO_ROOT), env=env)
        self._reader = asyncio.create_task(self._read_stdout())
        self._err_reader = asyncio.create_task(self._read_stderr())
        self._watcher = asyncio.create_task(self._watch_exit())

        ready_task = asyncio.create_task(self._ready.wait())
        exit_task = asyncio.create_task(self._exited.wait())
        wait_s = max(READY_TIMEOUT_MIN_S, self.timeout)
        done, _ = await asyncio.wait({ready_task, exit_task}, timeout=wait_s,
                                     return_when=asyncio.FIRST_COMPLETED)
        for t in (ready_task, exit_task):
            if not t.done():
                t.cancel()
        if not self._ready.is_set():
            tail = self.stderr_tail
            await self.kill(reason="启动失败")
            raise PluginLoadError(
                "插件子进程启动失败 (returncode=%r): %s"
                % (self.returncode, tail.strip()[-500:] or "无 stderr 输出"))
        return self

    # ------------------------------------------------------------ 退出
    def _get_proc_memory_mb(self) -> float:
        if self._proc is None or self._proc.returncode is not None:
            return 0.0
        try:
            import os
            if os.name == "nt":
                import ctypes
                from ctypes import wintypes
                class PROCESS_MEMORY_COUNTERS(ctypes.Structure):
                    _fields_ = [
                        ('cb', wintypes.DWORD), ('PageFaultCount', wintypes.DWORD),
                        ('PeakWorkingSetSize', ctypes.c_size_t), ('WorkingSetSize', ctypes.c_size_t),
                        ('QuotaPeakPagedPoolUsage', ctypes.c_size_t), ('QuotaPagedPoolUsage', ctypes.c_size_t),
                        ('QuotaPeakNonPagedPoolUsage', ctypes.c_size_t), ('QuotaNonPagedPoolUsage', ctypes.c_size_t),
                        ('PagefileUsage', ctypes.c_size_t), ('PeakPagefileUsage', ctypes.c_size_t),
                    ]
                h = ctypes.windll.kernel32.OpenProcess(0x0410, False, self._proc.pid)
                if h:
                    try:
                        c = PROCESS_MEMORY_COUNTERS()
                        c.cb = ctypes.sizeof(PROCESS_MEMORY_COUNTERS)
                        if ctypes.windll.psapi.GetProcessMemoryInfo(h, ctypes.byref(c), c.cb):
                            return c.WorkingSetSize / (1024 * 1024)
                    finally:
                        ctypes.windll.kernel32.CloseHandle(h)
            else:
                try:
                    with open(f"/proc/{self._proc.pid}/status", "r", encoding="utf-8") as f:
                        for line in f:
                            if line.startswith("VmRSS:"):
                                parts = line.split()
                                if len(parts) >= 2:
                                    return float(parts[1]) / 1024.0
                except Exception:
                    pass
        except Exception:
            pass
        return 0.0

    async def _watch_exit(self) -> None:
        proc = self._proc
        if proc is None:
            return
        try:
            # SEC-54: 循环监控子进程内存，超出 mem_mb 阈值主动强杀
            while proc.returncode is None:
                try:
                    await asyncio.wait_for(proc.wait(), timeout=3.0)
                    break
                except asyncio.TimeoutError:
                    used = self._get_proc_memory_mb()
                    if used > self.mem_mb > 0:
                        await self.kill(reason=f"内存占用超限 ({used:.1f}MB > {self.mem_mb}MB)")
                        break
            rc = proc.returncode
        except asyncio.CancelledError:
            raise
        self.returncode = rc
        await self._drain_readers()
        msg = ("插件子进程被终止: %s (returncode=%r)"
               % (self.kill_reason, rc) if self.killed
               else "插件子进程已退出 (returncode=%r)" % (rc,))
        self._fail_all(msg)
        self._exited.set()

    async def _drain_readers(self, timeout: float = 2.0) -> None:
        pend = [t for t in (self._reader, self._err_reader) if t is not None]
        if not pend:
            return
        try:
            await asyncio.wait_for(
                asyncio.gather(*pend, return_exceptions=True), timeout=timeout)
        except (asyncio.TimeoutError, TimeoutError):
            pass

    async def wait(self) -> int:
        if self._proc is None:
            raise PluginError("插件子进程尚未启动")
        await self._exited.wait()
        return int(self.returncode or 0)

    async def kill(self, reason: str = "timeout") -> None:
        self.killed = True
        self.kill_reason = reason
        proc = self._proc
        if proc is None or proc.returncode is not None:
            return
        try:
            proc.kill()
        except (ProcessLookupError, PermissionError):
            pass
        except Exception:                       # noqa: BLE001 (杀进程失败也要继续)
            pass

    async def stop(self, timeout: float = 3.0) -> Optional[int]:
        if not self.is_running:
            return self.returncode
        try:
            await self._send({"op": "shutdown"})
            await asyncio.wait_for(self.wait(), timeout=timeout)
        except (asyncio.TimeoutError, TimeoutError):
            await self.kill(reason="stop 超时")
            try:
                await asyncio.wait_for(self.wait(), timeout=1.0)
            except (asyncio.TimeoutError, TimeoutError):
                pass
        except Exception:                       # 管道已断 = 进程已在退出
            pass
        return self.returncode

    def _fail_all(self, message: str) -> None:
        exc = SandboxTimeout(message) if self.killed else PluginError(message)
        for fut in list(self._pending.values()):
            if not fut.done():
                fut.set_exception(exc)
        self._pending.clear()

    # ------------------------------------------------------------ 收发
    async def _send(self, obj: Dict[str, Any]) -> None:
        proc = self._proc
        if proc is None or proc.stdin is None or proc.returncode is not None:
            raise PluginError("插件子进程未运行 (returncode=%r)"
                              % (None if proc is None else proc.returncode))
        data = (json.dumps(obj, ensure_ascii=False, default=str) + "\n").encode("utf-8")
        async with self._wlock:
            try:
                proc.stdin.write(data)
                await proc.stdin.drain()
            except (BrokenPipeError, ConnectionResetError) as exc:
                raise PluginError("插件子进程管道已关闭: %s" % exc)

    async def _read_stdout(self) -> None:
        proc = self._proc
        if proc is None or proc.stdout is None:
            return
        while True:
            try:
                line = await proc.stdout.readline()
            except (ValueError, asyncio.LimitOverrunError):
                continue
            except asyncio.CancelledError:
                raise
            if not line:
                break
            line = line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except Exception:
                self._stderr.append("[non-json stdout] %s\n"
                                    % line.decode("utf-8", "replace")[:200])
                continue
            if not isinstance(msg, dict):
                continue
            op = msg.get("op")
            if op == "reply":
                self._resolve_reply(msg)
            elif op == "ctx_call":
                if len(self._tasks) >= _MAX_PENDING_CTX_TASKS:
                    await self._send_or_ignore({
                        "id": msg.get("id"), "op": "ctx_result", "ok": False,
                        "error": {"type": "PluginError",
                                  "message": "ctx 并发请求过多，已限流拒绝"}})
                    continue
                task = asyncio.create_task(self._serve_ctx(msg))
                self._tasks.add(task)          # 保留强引用, 防止任务被 GC
                task.add_done_callback(self._tasks.discard)
            elif op == "event":
                await self._on_child_event(msg)
            elif op == "crash":
                self._stderr.append("[child crash] %s\n"
                                    % str(msg.get("error") or "")[:300])

    async def _read_stderr(self) -> None:
        proc = self._proc
        if proc is None or proc.stderr is None:
            return
        while True:
            try:
                line = await proc.stderr.readline()
            except asyncio.CancelledError:
                raise
            if not line:
                break
            text = line.decode("utf-8", "replace")
            self._stderr.append(text)
            sys.stderr.write("[plugin:%s] %s" % (self.plugin_id, text))

    def _resolve_reply(self, msg: Dict[str, Any]) -> None:
        rid = msg.get("id")
        fut = self._pending.pop(rid, None)
        if fut is not None and not fut.done():
            fut.set_result(_Reply(msg.get("ok"), msg.get("result"),
                                  msg.get("error")))

    async def request(self, payload: Dict[str, Any],
                      timeout: Optional[float] = None) -> _Reply:
        """父 -> 子的带 id 请求; 超时/崩溃一律杀进程并抛 PluginError 家族。"""
        if not self.is_running:
            raise PluginError("插件子进程未运行")
        rid = next(self._ids)
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        self._pending[rid] = fut
        msg = dict(payload)
        msg["id"] = rid
        wait_s = self.timeout if timeout is None else float(timeout)
        try:
            await self._send(msg)
            return await asyncio.wait_for(fut, timeout=wait_s)
        except (asyncio.TimeoutError, TimeoutError):
            await self.kill(reason="超时 (%.2fs)" % wait_s)
            raise SandboxTimeout(
                "插件 %s 子进程调用超时 (%.2fs), 已终止进程" % (self.plugin_id, wait_s))
        finally:
            self._pending.pop(rid, None)

    # ------------------------------------------------------------ 对外 API
    async def call_lifecycle(self, hook: str, *args: Any,
                             timeout: Optional[float] = None) -> Any:
        reply = await self.request({"op": "lifecycle", "hook": str(hook),
                                    "args": [_jsonable(a) for a in args]},
                                   timeout=timeout)
        if reply.ok:
            return reply.result
        if isinstance(reply.error, dict):
            text = str(reply.error.get("message")
                       or reply.error.get("type") or "钩子失败")
            perm = reply.error.get("permission")
            if perm:
                text = "%s (permission=%s)" % (text, perm)
        else:
            text = str(reply.error or "钩子失败")
        raise SandboxHookError("插件钩子 %s 失败: %s" % (hook, text))

    async def send_event(self, name: str, payload: Optional[Dict[str, Any]] = None,
                         **meta: Any) -> None:
        msg: Dict[str, Any] = {"op": "event", "name": str(name),
                               "payload": _jsonable(payload or {})}
        for key in ("source", "account_id", "room_id"):
            if meta.get(key) is not None:
                msg[key] = meta[key]
        await self._send(msg)

    async def call_ctx(self, method: str, args: Any = (),
                       kwargs: Optional[Dict[str, Any]] = None) -> Any:
        """在**宿主进程**里执行一次 ctx 方法 (权限/审计/高危闸门全部原样复用)。"""
        kwargs = dict(kwargs or {})
        if method in ("subscribe", "unsubscribe"):
            # 动态订阅在子进程本地登记, 宿主侧只做权限闸门 + 审计
            if method == "subscribe":
                event = str(args[0] if args else kwargs.get("event") or "")
                self.ctx.require("events:subscribe", "subscribe:%s" % event)
                self.ctx._note("subscribe")
                return {"ok": True, "event": event}
            self.ctx.require("events:subscribe", "unsubscribe")
            self.ctx._note("unsubscribe")
            return 1
        if method == "log":
            self.ctx.log(*args, **kwargs)
            return None
        if method == "audit_extra":
            self.ctx.audit_extra(*args, **kwargs)
            return None
        if method not in self._allowed_methods():
            raise PluginError("子进程请求了不支持的 ctx 方法: %r" % method)
        fn = getattr(self.ctx, method)
        r = fn(*list(args or ()), **kwargs)
        if inspect.isawaitable(r):
            r = await r
        return r

    @staticmethod
    def _allowed_methods() -> set:
        return (set(PluginContext.CAPABILITIES)
                | {"log", "store_event", "audit_extra", "info",
                   "subscribe", "unsubscribe"})

    async def _serve_ctx(self, msg: Dict[str, Any]) -> None:
        rid = msg.get("id")
        method = str(msg.get("method") or "")
        args = list(msg.get("args") or [])
        kwargs = dict(msg.get("kwargs") or {})
        if self._ctx_sem is None:
            self._ctx_sem = asyncio.Semaphore(_MAX_CONCURRENT_CTX_CALLS)
        try:
            async with self._ctx_sem:
                result = await asyncio.wait_for(
                    self.call_ctx(method, args, kwargs), timeout=self.timeout)
            await self._send({"id": rid, "op": "ctx_result", "ok": True,
                              "result": _jsonable(result)})
        except (asyncio.TimeoutError, TimeoutError):
            await self.kill(reason="ctx 调用超时 (%.2fs)" % self.timeout)
            await self._send_or_ignore({
                "id": rid, "op": "ctx_result", "ok": False,
                "error": {"type": "SandboxTimeout",
                          "message": "ctx 调用超时: %s" % method}})
        except Exception as exc:                # noqa: BLE001
            await self._send_or_ignore({"id": rid, "op": "ctx_result",
                                        "ok": False,
                                        "error": _error_payload(exc)})

    async def _send_or_ignore(self, obj: Dict[str, Any]) -> None:
        try:
            await self._send(obj)
        except Exception:                       # 进程已死, 无需回包
            pass

    async def _on_child_event(self, msg: Dict[str, Any]) -> None:
        name = str(msg.get("event") or "").strip()
        payload = msg.get("payload")
        if not isinstance(payload, dict):
            payload = {}
        if name == "plugin.sandbox_ready":
            self.ready_info = payload
            self._ready.set()
            return
        if name == "plugin.permission_denied":
            self._manager.stats["denied"] += 1
            if self._manager.cfg("plugins.audit_denied", True):
                await self._manager.audit(self.plugin_id,
                                          "plugin.permission_denied",
                                          payload, blocking=True)
            return
        if name == "plugin.handler_error":
            await self._manager.audit(self.plugin_id, "plugin.handler_error",
                                      payload, blocking=True)
            return
        if name == "plugin.log":
            clean_log = {
                "level": str(payload.get("level") or "info")[:20],
                "message": str(payload.get("message") or "")[:500],
            }
            await self._manager.audit(self.plugin_id, "plugin.log",
                                      clean_log, blocking=True)
            return
        if name == "plugin.audit_extra":
            topic = str(payload.get("topic") or "plugin.audit").strip()
            if (not _CHILD_EVENT_TOPIC_RE.match(topic)
                    or topic in _RESERVED_HOST_PLUGIN_EVENTS):
                self._manager.on_permission_denied(
                    self.plugin_id, "write:store",
                    "child_event:invalid_topic:%s" % topic[:64])
                return
            try:
                self._manager.guard_write(self.plugin_id, "audit_extra:%s" % topic)
            except PluginPermissionError:
                return
            await self._manager.audit(self.plugin_id, topic,
                                      payload.get("payload"), blocking=True)
            return
        # CRIT-06: 其余任意子进程事件必须校验 topic 白名单并强制过 guard_write
        if (not _CHILD_EVENT_TOPIC_RE.match(name)
                or name in _RESERVED_HOST_PLUGIN_EVENTS):
            self._manager.on_permission_denied(
                self.plugin_id, "write:store",
                "child_event:invalid_topic:%s" % name[:64])
            return
        try:
            self._manager.guard_write(self.plugin_id, "child_event:%s" % name)
        except PluginPermissionError:
            return
        await self._manager.audit(self.plugin_id, name, payload, blocking=True)


# ====================================================================== 入口
def _build_arg_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="console.plugin_sandbox",
                                 description="插件子进程隔离执行器")
    ap.add_argument("--plugin-dir", required=True)
    ap.add_argument("--entry", required=True)
    ap.add_argument("--plugin-id", required=True)
    ap.add_argument("--manifest", default="{}")
    ap.add_argument("--timeout", type=float, default=30.0)
    ap.add_argument("--mem-mb", type=int, default=256)
    ap.add_argument("--full-trust", default="0")
    ap.add_argument("--fs-guard", default="",
                    help="强制隔离的文件系统白名单 spec (JSON)")
    return ap


async def _amain(args: argparse.Namespace) -> int:
    try:
        manifest = json.loads(args.manifest or "{}")
    except Exception:
        manifest = {}
    if not isinstance(manifest, dict):
        manifest = {}
    manifest.setdefault("entrypoint", args.entry)
    # 强制隔离 (enforce 模式): 装文件系统白名单审计钩子 (真执行, 不是声明)。
    # spec 由父进程经环境变量 DY_PLUGIN_FS_GUARD 传入; audit 模式 / 官方插件
    # 不传 -> 不装钩子, 子进程行为与今天完全一致。
    spec = _load_fs_guard_spec(args)
    if spec:
        from . import plugin_isolation as piso
        piso.install_fs_guard(spec)
    runtime = _ChildRuntime(args.plugin_id, manifest, args.timeout,
                            str(args.full_trust).lower() in ("1", "true", "yes"))
    os.environ["DY_PLUGIN_SANDBOX_DIR"] = args.plugin_dir
    return await runtime.run()


def _load_fs_guard_spec(args: argparse.Namespace) -> Dict[str, Any]:
    """读取父进程下发的文件系统白名单 spec (环境变量优先, 兼容 --fs-guard)。"""
    raw = os.environ.get("DY_PLUGIN_FS_GUARD") or (getattr(args, "fs_guard", "") or "")
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def main(argv: Optional[List[str]] = None) -> int:
    args = _build_arg_parser().parse_args(argv)
    try:
        return asyncio.run(_amain(args))
    except Exception as exc:                    # 启动失败: stderr 留证, 非 0 退出
        sys.stderr.write("plugin_sandbox 启动失败: %s: %s\n"
                         % (type(exc).__name__, exc))
        return 2


if __name__ == "__main__":
    code = main()
    # 必须 os._exit: stdin 读线程可能正阻塞在 BufferedReader.readline() 里,
    # 走正常解释器收尾会报 "could not acquire lock for BufferedReader ... at
    # interpreter shutdown" 并变成非预期退出码 (Windows 上还是访问冲突)。
    try:
        sys.stdout.flush()
        sys.stderr.flush()
    except Exception:
        pass
    os._exit(int(code or 0))
