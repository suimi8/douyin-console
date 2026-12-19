# -*- coding: utf-8 -*-
"""P4 (2026-11-06): opt-in 插件子进程隔离 (console/plugin_sandbox.py) 的离线测试。

覆盖 6 类:
1. 默认路径不变: 未开 ``plugins.sandbox_enabled`` 或 manifest 没声明 isolation,
   插件仍与宿主同进程, 且 ``SandboxProcess`` 从未被创建;
2. opt-in 子进程加载: manifest ``isolation="subprocess"`` + 开关打开 -> 子进程
   加载、on_load 执行、``ctx.get_setting`` 经 RPC 拿回宿主设置值;
3. 权限拒绝: 子进程里调用未声明权限的 ctx 方法 -> ``PluginPermissionError``,
   父进程审计里有 ``plugin.permission_denied``;
4. 崩溃重启: ``run()`` 立即 raise -> 子进程非 0 退出, 既有 TaskSupervisor 记录
   重启 (测试用极短退避);
5. 超时杀进程: ctx 调用超过 ``sandbox_timeout_s`` -> 子进程被杀, 调用方拿到
   超时错误;
6. 内存上限只是 Advisory: health 有 ``mem_limit_advisory_mb``, 且模块里没有
   ``resource``/``setrlimit`` 调用。

全部用临时目录 + 临时 manifest, 不依赖真实插件目录, 不触网。
"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from console import plugin_sandbox as sbx
from console.events import EventBus
from console.plugin_host import PluginError, PluginManager
from console.scheduler import TaskSupervisor
from console.settings import Settings
from console.store import Store

PID = "sbx.demo"


# ---------------------------------------------------------------- 插件样例
BASIC_SRC = '''
import asyncio


class Plugin:
    def __init__(self, ctx):
        self.ctx = ctx
        self.loads = 0

    def on_load(self):
        self.loads += 1
        v = self.ctx.get_setting("plugins.enabled", None)
        self.ctx.log("LOADED setting=%s" % (v,))

    async def run(self):
        while True:
            await asyncio.sleep(1)
'''

CRASH_SRC = '''
class Plugin:
    def __init__(self, ctx):
        self.ctx = ctx

    async def run(self):
        raise RuntimeError("boom")
'''

DENY_SRC = '''
class Plugin:
    def __init__(self, ctx):
        self.ctx = ctx

    def on_load(self):
        # manifest 只声明 settings:read -> read:store 必须被拒
        self.ctx.store_query("SELECT 1")
'''

SLOW_SRC = '''
class Plugin:
    def __init__(self, ctx):
        self.ctx = ctx

    async def on_load(self):
        await self.ctx.call_llm([{"role": "user", "content": "slow"}])
'''

PING_SRC = '''
class Plugin:
    def __init__(self, ctx):
        self.ctx = ctx

    def on_alert_fired(self, ev):
        self.ctx.log("PING %s" % (ev.payload.get("n"),))
'''


class _SlowRouter:
    """假 LLM 路由: 故意睡 1s, 用来触发子进程 ctx 调用超时。"""

    async def chat(self, messages, **kw):
        await asyncio.sleep(1.0)
        return {"text": "late"}


def _manifest(isolation=None, permissions=None, subs=None, ui=None):
    m = {
        "plugin_id": PID,
        "name": "Sandbox Demo",
        "version": "0.1.0",
        "author": "sbx-harness",
        "description": "subprocess isolation fixture",
        "entrypoint": "plugin.py",
        "permissions": list(permissions or []),
        "event_subscriptions": list(subs or []),
        "config": {},
        "requires": {"platform": "1.3.0"},
        "ui": list(ui or []),
    }
    if isolation is not None:
        m["isolation"] = isolation
    return m


def _write_plugin(root: str, src: str, manifest: dict) -> str:
    d = os.path.join(root, PID)
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, "manifest.json"), "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False)
    with open(os.path.join(d, "plugin.py"), "w", encoding="utf-8",
              newline="\n") as f:
        f.write(src)
    return d


# ---------------------------------------------------------------- 基类
class SandboxTestBase(unittest.TestCase):
    """每个用例一个独立事件循环; Windows 上强制 Proactor (子进程需要)。

    (不用 IsolatedAsyncioTestCase: 它的事件循环由全局 policy 决定, 而仓库里
    另一个测试模块会把 policy 改成 Selector —— Selector 在 Windows 上不支持
    ``create_subprocess_exec``。这里用 asyncio.run + 局部 policy, 用完复原。)
    """

    def run_case(self, body) -> None:
        async def _main():
            await self._setup()
            try:
                await body()
            finally:
                await self._teardown()

        old = asyncio.get_event_loop_policy()
        try:
            if sys.platform == "win32":
                asyncio.set_event_loop_policy(
                    asyncio.WindowsProactorEventLoopPolicy())
            asyncio.run(_main())
        finally:
            asyncio.set_event_loop_policy(old)

    async def _setup(self) -> None:
        self.dir = tempfile.mkdtemp(prefix="dy-sbx-")
        self.st = Store(os.path.join(self.dir, "console.db"))
        await self.st.start()
        self.sg = Settings(self.st).load()
        self.bus = EventBus()
        self.sup = TaskSupervisor(self.st, self.sg)
        self.pm = PluginManager(self.st, self.sg, self.bus, self.sup,
                                install_dir=self.dir,
                                llm_getter=lambda: _SlowRouter())
        # CRIT-06: 归属租户仅由宿主显式注册，禁止由 manifest.json 声明
        self.pm.set_pending_owner(PID, "admin")
        # 默认在用例里显式打开开关; 单测 1 会再关掉验证默认路径。
        self._tune("plugins.sandbox_enabled", True)
        self._tune("plugins.sandbox_timeout_s", 30.0)
        self._tune("plugins.sandbox_mem_mb", 256)
        # supervisor 退避参数压到极短, 避免崩溃重启用例变慢
        self._tune("scheduler.restart_backoff_base", 0.1)
        self._tune("scheduler.restart_backoff_max", 0.5)

    async def _teardown(self) -> None:
        for pid in list(self.pm.records):
            rec = self.pm.records[pid]
            try:
                if rec.enabled:
                    await self.pm.disable(pid, persist=False)
            except Exception:
                pass
            if rec.sandbox is not None:
                try:
                    await rec.sandbox.stop(timeout=2.0)
                except Exception:
                    pass
        try:
            await self.st.flush()
        except Exception:
            pass
        await self.st.close()
        shutil.rmtree(self.dir, ignore_errors=True)

    # ------------------------------------------------------------ 工具
    def _tune(self, path: str, value) -> None:
        """测试里直接改 Settings 缓存 (BOUNDS 不允许 0.2s / 0.1s 这类值)。"""
        node = self.sg._cache
        parts = path.split(".")
        for p in parts[:-1]:
            node = node.setdefault(p, {})
        node[parts[-1]] = value

    async def _rows(self, topic: str):
        await self.st.flush()
        return self.st.query(
            "SELECT topic, source, payload FROM event_log WHERE topic=?",
            (topic,))

    async def _wait_until(self, predicate, timeout: float = 10.0) -> bool:
        deadline = time.time() + timeout
        while time.time() < deadline:
            if predicate():
                return True
            await asyncio.sleep(0.05)
        return predicate()

    async def _load(self, src: str, manifest: dict):
        _write_plugin(self.dir, src, manifest)
        await self.pm.load(PID)
        return self.pm.records[PID]


# ---------------------------------------------------------------- 1. 默认不变
class DefaultInProcessTests(SandboxTestBase):
    def test_default_is_in_process(self):
        self.run_case(self._case_default_is_in_process)

    async def _case_default_is_in_process(self):
        # (a) 开关打开但 manifest 没写 isolation -> 同进程
        with mock.patch.object(sbx, "SandboxProcess",
                               side_effect=AssertionError("不应创建 SandboxProcess")):
            rec = await self._load(BASIC_SRC, _manifest())
        self.assertIsNone(rec.sandbox)
        self.assertIsNotNone(rec.instance)
        self.assertEqual(rec.isolation, "inprocess")
        mod_name = type(rec.instance).__module__
        self.assertTrue(mod_name.startswith("dyplugin_"), mod_name)
        self.assertIn(mod_name, sys.modules)
        self.assertIn("isolation", rec.public())

        # (b) manifest 声明 subprocess 但总开关关闭 -> 仍然同进程
        await self.pm.unload(PID)
        self.pm.records.pop(PID, None)
        self._tune("plugins.sandbox_enabled", False)
        with mock.patch.object(sbx, "SandboxProcess",
                               side_effect=AssertionError("不应创建 SandboxProcess")):
            rec = await self._load(BASIC_SRC, _manifest(isolation="subprocess"))
        self.assertIsNone(rec.sandbox)
        self.assertIsNotNone(rec.instance)
        self.assertEqual(rec.isolation, "subprocess")
        self.assertFalse(self.pm._use_sandbox(rec))
        self.assertIsNone(self.pm.health(PID)["mem_limit_advisory_mb"])

        # (c) 开关关闭时 enable() 也不能拉起子进程, 且同进程钩子照常执行。
        # 回归: _call_hook / _make_handler / _spawn_task 曾只判 isolation,
        # 导致清单声明 subprocess 的插件在开关关闭时仍被分叉。
        with mock.patch.object(sbx, "SandboxProcess",
                               side_effect=AssertionError("不应创建 SandboxProcess")):
            await self.pm.enable(PID)
        rec = self.pm.records[PID]
        self.assertIsNone(rec.sandbox)
        self.assertTrue(rec.enabled)
        self.assertIsNotNone(rec.instance)
        # BASIC_SRC 的 on_load 会把 loads 自增: 证明同进程钩子没被跳过。
        self.assertEqual(getattr(rec.instance, "loads", 0), 1)


# ---------------------------------------------------------------- 2. opt-in
class SubprocessLoadTests(SandboxTestBase):
    def test_opt_in_subprocess_load_and_ctx_rpc(self):
        self.run_case(self._case_opt_in_subprocess_load_and_ctx_rpc)

    async def _case_opt_in_subprocess_load_and_ctx_rpc(self):
        rec = await self._load(BASIC_SRC,
                               _manifest(isolation="subprocess",
                                         permissions=["settings:read"]))
        self.assertEqual(rec.isolation, "subprocess")
        self.assertIsNone(rec.instance)          # 子进程里, 宿主不反射对象
        self.assertIsNotNone(rec.sandbox)
        self.assertTrue(rec.sandbox.is_running)
        self.assertEqual(rec.state, "loaded")
        self.assertIn("pid", rec.sandbox.ready_info)

        logs = await self._rows("plugin.log")
        self.assertTrue(any("LOADED setting=True" in r["payload"] for r in logs),
                        [r["payload"] for r in logs])
        started = await self._rows("plugin.sandbox_started")
        self.assertEqual(len(started), 1)
        self.assertIn('"mem_limit_enforced": false', started[0]["payload"])

    def test_panel_structure_still_resolves(self):
        self.run_case(self._case_panel_structure_still_resolves)

    async def _case_panel_structure_still_resolves(self):
        ui = [{"key": "overview", "title": "概览",
               "components": [{"type": "card", "key": "n", "title": "n",
                               "props": {}, "data_source": "stats"}]}]
        rec = await self._load(BASIC_SRC,
                               _manifest(isolation="subprocess", ui=ui,
                                         permissions=["ui:panel"]))
        panel = await self.pm.resolve_panel(PID, "overview")
        self.assertTrue(panel["ok"])
        self.assertEqual(panel["panel_key"], "overview")
        self.assertEqual(rec.state, "loaded")


class EventForwardTests(SandboxTestBase):
    def test_host_event_is_forwarded_to_child(self):
        self.run_case(self._case_host_event_is_forwarded_to_child)

    async def _case_host_event_is_forwarded_to_child(self):
        rec = await self._load(PING_SRC,
                               _manifest(isolation="subprocess",
                                         subs=["alert.fired"]))
        await self.pm.enable(PID)
        self.assertEqual(self.bus.publish("alert.fired", {"n": 7},
                                          source="host"), 1)
        logs = []
        for _ in range(40):
            logs = await self._rows("plugin.log")
            if any("PING 7" in r["payload"] for r in logs):
                break
            await asyncio.sleep(0.05)
        self.assertTrue(any("PING 7" in r["payload"] for r in logs), logs)
        self.assertEqual(rec.handler_errors, 0)


# ---------------------------------------------------------------- 3. 权限
class PermissionDeniedTests(SandboxTestBase):
    def test_undeclared_ctx_is_denied_and_audited(self):
        self.run_case(self._case_undeclared_ctx_is_denied_and_audited)

    async def _case_undeclared_ctx_is_denied_and_audited(self):
        rec = await self._load(DENY_SRC,
                               _manifest(isolation="subprocess",
                                         permissions=["settings:read"]))
        # 钩子异常不等于加载失败 (与同进程语义一致), 但错误必须留痕
        self.assertEqual(rec.state, "loaded")
        self.assertIn("PluginPermissionError", rec.last_error or "")
        rows = await self._rows("plugin.permission_denied")
        self.assertEqual(len(rows), 1, rows)
        self.assertEqual(rows[0]["source"], "plugin:%s" % PID)
        self.assertIn('"permission": "read:store"', rows[0]["payload"])


# ---------------------------------------------------------------- 4. 崩溃
class CrashRestartTests(SandboxTestBase):
    def test_run_crash_goes_through_supervisor_restart(self):
        self.run_case(self._case_run_crash_goes_through_supervisor_restart)

    async def _case_run_crash_goes_through_supervisor_restart(self):
        rec = await self._load(CRASH_SRC, _manifest(isolation="subprocess"))
        first = rec.sandbox
        await self.pm.enable(PID)
        self.assertTrue(rec.enabled)

        ok = await self._wait_until(
            lambda: (self.sup.get(rec.task_name) is not None
                     and self.sup.get(rec.task_name).restarts >= 1), 10.0)
        self.assertTrue(ok, "supervisor 未记录重启")
        self.assertTrue(await self._wait_until(
            lambda: first.returncode is not None, 5.0))
        self.assertNotEqual(first.returncode, 0)
        self.assertEqual(first.returncode, 1)
        self.assertGreaterEqual(rec.crashes, 1)
        crashes = await self._rows("plugin.crashed")
        self.assertTrue(any('"isolation": "subprocess"' in r["payload"]
                            for r in crashes), crashes)
        restarts = await self._rows("task.restart")
        self.assertTrue(any(PID in r["payload"] for r in restarts), restarts)

        await self.pm.disable(PID, persist=False)
        self.assertEqual(rec.state, "disabled")


# ---------------------------------------------------------------- 5. 超时
class TimeoutKillTests(SandboxTestBase):
    def test_ctx_timeout_kills_child(self):
        self.run_case(self._case_ctx_timeout_kills_child)

    async def _case_ctx_timeout_kills_child(self):
        self._tune("plugins.sandbox_timeout_s", 0.2)
        _write_plugin(self.dir, SLOW_SRC,
                      _manifest(isolation="subprocess", permissions=["llm:call"]))
        with self.assertRaises(PluginError) as cm:
            await self.pm.load(PID)
        self.assertIn("超时", str(cm.exception))

        rec = self.pm.records[PID]
        self.assertEqual(rec.state, "broken")
        proc = rec.sandbox
        self.assertIsNotNone(proc)
        self.assertTrue(proc.killed)
        self.assertTrue(await self._wait_until(
            lambda: proc.returncode is not None, 5.0))
        self.assertFalse(proc.is_running)
        failed = await self._rows("plugin.load_failed")
        self.assertTrue(any("超时" in r["payload"] for r in failed), failed)


# ---------------------------------------------------------------- 6. Advisory
class MemoryAdvisoryTests(SandboxTestBase):
    def test_mem_limit_is_advisory_only(self):
        self.run_case(self._case_mem_limit_is_advisory_only)

    async def _case_mem_limit_is_advisory_only(self):
        if sys.platform != "win32":
            self.skipTest("本用例验证 Windows 无 setrlimit 的降级语义")
        with self.assertRaises(ImportError):
            import resource                    # noqa: F401
        src = Path(sbx.__file__).read_text(encoding="utf-8")
        self.assertNotIn("setrlimit(", src)    # 没有真执行内存上限的调用
        self.assertNotIn("import resource", src)

        rec = await self._load(BASIC_SRC, _manifest(isolation="subprocess"))
        h = self.pm.health(PID)
        self.assertEqual(h["isolation"], "subprocess")
        self.assertEqual(h["mem_limit_advisory_mb"], 256)
        self.assertFalse(h["mem_limit_enforced"])
        self.assertEqual(h["sandbox"]["mem_limit_advisory_mb"], 256)
        self.assertFalse(h["sandbox"]["mem_limit_enforced"])
        self.assertEqual(rec.sandbox.mem_mb, 256)
