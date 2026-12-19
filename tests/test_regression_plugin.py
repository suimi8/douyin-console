"""插件生命周期回归：仅用内存记录和模拟进程，不发现或运行已安装插件。"""
import asyncio
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, Mock, call

from console.plugin_host import PluginManager, PluginRecord


class PluginTeardownTests(IsolatedAsyncioTestCase):
    def setUp(self):
        self.events = []
        self.pid = "demo.lifecycle"
        self.pm = PluginManager(
            store=Mock(_conn=None, log_event=AsyncMock()), settings={},
            bus=Mock(drain=AsyncMock()), supervisor=Mock(stop_one=AsyncMock()))
        self.pm._persist = AsyncMock()
        self.pm._drop_modules = Mock()
        self.pm.load = AsyncMock(side_effect=AssertionError("unexpected discovery"))
        self.pm._make_sandbox = Mock(side_effect=AssertionError("unexpected spawn"))
        self.rec = self._record("old", enabled=True)
        self.proc = self.rec.sandbox

    def _record(self, label, *, enabled, pid=None):
        rec = PluginRecord(pid or self.pid, {"isolation": "subprocess"}, "directory", "")
        rec.state = "enabled" if enabled else "loaded"
        rec.enabled = enabled
        proc = Mock(is_running=True)

        async def lifecycle(hook, *, timeout):
            self.events.append((label, hook, proc.is_running))

        async def stop():
            self.events.append((label, "stop", proc.is_running))
            proc.is_running = False

        proc.call_lifecycle = AsyncMock(side_effect=lifecycle)
        proc.stop = AsyncMock(side_effect=stop)
        rec.sandbox = proc
        self.pm.records[rec.plugin_id] = rec
        return rec

    def assert_closed_once(self):
        self.assertEqual(self.events, [("old", name, True) for name in
                                       ("on_disable", "on_unload", "stop")])
        self.proc.stop.assert_awaited_once()
        self.assertFalse(self.proc.is_running)

    async def test_unload_enabled_then_unload_again(self):
        self.rec.subs = ["static"]
        self.rec.dynamic_subs = ["dynamic"]
        result = await self.pm.unload(self.pid)
        await self.pm.unload(self.pid)
        self.assert_closed_once()
        self.assertEqual(result["state"], "unloaded")
        self.assertFalse(self.rec.enabled)
        self.assertTrue(self.rec.stop_event.is_set())
        self.assertIsNone(self.rec.sandbox)
        self.pm.sup.stop_one.assert_awaited_once()
        self.pm.bus.unsubscribe.assert_has_calls([call(sub="static"), call(sub="dynamic")])
        self.assertFalse(self.rec.subs or self.rec.dynamic_subs)
        self.pm._persist.assert_not_awaited()

    async def _load_replacement(self, pid):
        self.assertNotIn(pid, self.pm.records)
        rec = self._record("new", enabled=False)
        await self.pm._call_hook(rec, "on_load")
        return self.pm.summary(rec)

    async def test_reload_finishes_old_process_before_enabling_new_one(self):
        self.pm.load.side_effect = self._load_replacement
        result = await self.pm.reload(self.pid)
        self.assertEqual(self.events, [
            ("old", "on_disable", True), ("old", "on_unload", True),
            ("old", "stop", True), ("new", "on_load", True), ("new", "on_enable", True)])
        self.assertTrue(result["enabled"])
        self.assertIsNone(self.rec.sandbox)
        self.assertTrue(self.pm.records[self.pid].sandbox.is_running)

    async def test_disable_then_unload_does_not_restart_or_repeat_hooks(self):
        await self.pm.disable(self.pid)
        self.assertEqual(self.rec.state, "disabled")
        self.assert_closed_once()
        self.pm._persist.assert_awaited_once_with(self.rec, state="disabled")
        await self.pm.unload(self.pid)
        self.assert_closed_once()
        self.pm._make_sandbox.assert_not_called()
        self.assertIsNone(self.rec.sandbox)

    async def test_reload_disabled_does_not_enable_replacement(self):
        await self.pm.disable(self.pid, persist=False)
        await self.pm.disable(self.pid)
        self.pm._persist.assert_awaited_once_with(self.rec, state="disabled")
        self.pm.load.side_effect = self._load_replacement
        result = await self.pm.reload(self.pid)
        self.assertFalse(result["enabled"])
        self.assertEqual(self.events.pop(), ("new", "on_load", True))
        self.assert_closed_once()

    async def test_overlapping_disable_and_unload_share_one_teardown(self):
        self.pm.sup.stop_one.side_effect = self._yield_once
        await asyncio.gather(self.pm.disable(self.pid), self.pm.unload(self.pid))
        self.assert_closed_once()
        self.assertEqual(self.rec.state, "unloaded")
        self.assertIsNone(self.rec.sandbox)

    @staticmethod
    async def _yield_once(*args, **kwargs):
        await asyncio.sleep(0)

    async def test_loaded_but_never_enabled_still_stops_supervisor(self):
        self.rec.enabled = False
        self.rec.state = "loaded"
        await self.pm.unload(self.pid)
        self.assertEqual(self.events, [("old", "on_unload", True), ("old", "stop", True)])
        self.pm.sup.stop_one.assert_awaited_once()

    async def test_stop_all_reclaims_enabled_and_loaded_without_persisting(self):
        idle = self._record("idle", enabled=False, pid="demo.idle")
        self.assertEqual(await self.pm.stop_all(timeout=2), 2)
        self.pm.bus.drain.assert_awaited_once_with(timeout=2)
        self.assertEqual(await self.pm.stop_all(), 0)
        self.assertEqual(self.events, [
            ("old", "on_disable", True), ("old", "on_unload", True), ("old", "stop", True),
            ("idle", "on_unload", True), ("idle", "stop", True)])
        for rec in (self.rec, idle):
            self.assertTrue(rec.stop_event.is_set())
            self.assertIsNone(rec.sandbox)
        self.assertEqual(self.pm.sup.stop_one.await_count, 2)
        self.pm._persist.assert_not_awaited()

    async def test_stop_all_skips_already_stopped_and_inactive_local_plugins(self):
        await self.pm.disable(self.pid, persist=False)
        local = PluginRecord("demo.local", {}, "directory", "")
        local.state = "loaded"
        local.instance = Mock(on_disable=AsyncMock(), on_unload=AsyncMock())
        self.pm.records[local.plugin_id] = local
        self.assertEqual(await self.pm.stop_all(), 0)
        self.assert_closed_once()
        local.instance.on_disable.assert_not_awaited()
        local.instance.on_unload.assert_not_awaited()
        self.pm._persist.assert_not_awaited()

    async def test_failed_hooks_do_not_skip_next_hook_or_stop(self):
        self.proc.call_lifecycle.side_effect = RuntimeError("mock failure")
        await self.pm.unload(self.pid)
        self.assertEqual([c.args[0] for c in self.proc.call_lifecycle.await_args_list],
                         ["on_disable", "on_unload"])
        self.assertIn("on_unload", self.rec.last_error)
        self.proc.stop.assert_awaited_once()
        self.assertIsNone(self.rec.sandbox)

    async def test_cancelled_unload_still_stops_process_and_propagates(self):
        self.proc.call_lifecycle.side_effect = [None, asyncio.CancelledError()]
        with self.assertRaises(asyncio.CancelledError):
            await self.pm.unload(self.pid)
        self.proc.stop.assert_awaited_once()
        self.assertFalse(self.proc.is_running)

    async def test_stop_timeout_uses_kill_fallback(self):
        self.proc.stop.side_effect = asyncio.TimeoutError()
        self.proc.kill = AsyncMock()
        await self.pm.unload(self.pid)
        self.proc.kill.assert_awaited_once()
        self.assertIsNone(self.rec.sandbox)

    async def test_dead_sandbox_never_falls_back_to_host(self):
        self.proc.is_running = False
        self.rec.instance = Mock(on_disable=AsyncMock(), on_unload=AsyncMock())
        instance = self.rec.instance
        await self.pm.unload(self.pid)
        self.proc.call_lifecycle.assert_not_awaited()
        instance.on_disable.assert_not_awaited()
        instance.on_unload.assert_not_awaited()
        self.pm._make_sandbox.assert_not_called()

    async def test_inprocess_disable_does_not_destroy_instance(self):
        # 清单虽声明 subprocess，但沙箱开关关闭时按实际同进程实例处理。
        self.rec.sandbox = None
        self.rec.instance = Mock(on_disable=AsyncMock(), on_unload=AsyncMock())
        instance = self.rec.instance
        await self.pm.disable(self.pid)
        instance.on_disable.assert_awaited_once()
        instance.on_unload.assert_not_awaited()
        await self.pm.unload(self.pid)
        instance.on_unload.assert_awaited_once()
        self.assertIsNone(self.rec.instance)
