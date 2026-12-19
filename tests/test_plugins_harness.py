# -*- coding: utf-8 -*-
"""W2 (2026-10-21): 插件 + 高危安全闸 全链离线易验证 (不允许执行真第三方码)。

覆盖:
* 权限闸: 声明内放行 / 未声明拒绝 (full_trust=false) + plugin.permission_denied 审计;
  full_trust=true (确认后热翻) 时未声明 http 放行, 只读 SQL 闸仍然不可逾越;
* 写闸: store_event 受 security.allow_write 总闸 (false 时 plugin.write_blocked);
* 市场闸: trust_source 层级闸 / require_ai_review 闸 / 静态检查失败兜底
  (zip 无 manifest 不炸也不装) / 远端索引失败挂在 remote_meta 上不静默;
* 市场安装响应带 manifest_plugin_id (目录名与 manifest id 对齐的分摊);
* 卸载残留清理: cfg.plugin_config.<id> / plugins 表行 / 产品目录。
"""
from __future__ import annotations

import os
import tempfile
import unittest
import zipfile

from console.events import EventBus
from console.plugin_host import PluginManager
from console.plugin_market import PluginMarket
from console.settings import Settings
from console.store import Store

MANIFEST = {
    "plugin_id": "w2.demo", "name": "W2 Harness", "version": "0.1.0",
    "author": "w2-harness", "description": "offline gates fixture",
    "entrypoint": "plugin.py",
    "permissions": ["read:store", "settings:read"],
    "event_subscriptions": [], "config": {},
    "requires": {"platform": "1.0.0"}, "ui": [],
    # CRIT-06: manifest.json 严禁自声明内部保留字段 installer_owner;
    # 安装者归属由宿主通过 set_pending_owner / set_installer_owner 授信登记。
}

PLUGIN_SRC = '''
class Plugin:
    def __init__(self, ctx):
        self.ctx = ctx
        self.results = {}

    async def on_enable(self):
        out = self.results
        try:
            out["read_setting"] = str(
                self.ctx.read_setting("plugins.enabled", None))
        except Exception as e:
            out["read_setting"] = "DENIED:%s" % type(e).__name__
        try:
            # 2026-11-06 P1-6: SSRF 闸改为永远执行 (full_trust 只豁免权限
            # 声明)。假域名 harness.local 会因 DNS 解析失败被拒, 测试桩
            # 场景换用字面公网 IP (字面判定放行, 不触网, fake getter 应答)。
            await self.ctx.http_get("http://93.184.216.34/probe")
            out["http"] = "ALLOWED"
        except Exception as e:
            out["http"] = "DENIED:%s" % type(e).__name__
        try:
            rows = self.ctx.store_query("SELECT 1")
            out["select"] = "ROWS:%d" % len(rows)
        except Exception as e:
            out["select"] = "DENIED:%s" % type(e).__name__
        try:
            self.ctx.store_query(
                "UPDATE plugins SET label='x' WHERE 1=0")
            out["update"] = "OK"
        except Exception as e:
            out["update"] = "DENIED:%s" % type(e).__name__
        try:
            await self.ctx.store_event("w2.harness", {"v": 1})
            out["store_event"] = "OK"
        except Exception as e:
            out["store_event"] = "DENIED:%s" % type(e).__name__

    def on_disable(self):
        pass


def setup(ctx):
    return Plugin(ctx)
'''


async def _fake_http_getter(url, params=None, headers=None, timeout=None):
    return {"status": 200, "ok": True, "bytes": 2, "content_type": "text/plain",
            "text": "ok"}


class _FakeSupervisor:
    stats: dict = {}

    @staticmethod
    def spawn(*a, **k):
        return None

    @staticmethod
    async def stop_one(*a, **k):
        return None

    def status(self):
        return {}

    def get(self, *a, **k):
        return None


def _write_plugin(root: str, dir_id: str, manifest: dict, src: str = PLUGIN_SRC) -> str:
    d = os.path.join(root, dir_id)
    os.makedirs(d, exist_ok=True)
    import json
    with open(os.path.join(d, "manifest.json"), "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False)
    with open(os.path.join(d, "plugin.py"), "w", encoding="utf-8",
              newline="\n") as f:
        f.write(src)
    return d


class GateHarness(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.dir = tempfile.mkdtemp(prefix="dy-w2gates-")
        self.st = Store(os.path.join(self.dir, "console.db"))
        await self.st.start()
        self.sg = Settings(self.st).load()
        self.pm = PluginManager(self.st, self.sg, EventBus(), _FakeSupervisor(),
                                install_dir=self.dir,
                                http_getter=_fake_http_getter)

    async def asyncTearDown(self):
        await self.st.close()

    async def _install_enable(self):
        _write_plugin(self.dir, "w2.demo", MANIFEST)
        self.pm.set_pending_owner("w2.demo", "admin")
        await self.pm.install(dict(MANIFEST), None, enable=True)
        return self.pm.records["w2.demo"]

    async def _flush(self):
        await self.st.flush()

    async def _deny_topics(self):
        await self._flush()
        rows = self.st.query("SELECT topic, source, payload FROM event_log",
                             ())
        return rows

    async def test_declared_allowed_undeclared_denied_with_audit(self):
        # 本用例验证的是**权限模型**(声明内放行 / 未声明拒绝 + 审计),
        # 不是写闸门默认值。2026-11-05 起 security.allow_write 默认 False
        # (多租户 SaaS 收紧), 插件写事件会被写闸门拦下 —— 这里显式打开,
        # 让 store_event 走通, 与写闸门相关的断言由
        # test_store_event_blocked_by_allow_write_gate 单独覆盖。
        await self.sg.set("security.allow_write", True, by="confirmed")
        rec = await self._install_enable()
        out = rec.instance.results
        ctx = rec.ctx
        self.assertEqual(ctx.permissions,
                         {"read:store", "settings:read"})
        self.assertFalse(ctx.full_trust)
        self.assertTrue(out["read_setting"].startswith("True"))
        self.assertTrue(out["select"].startswith("ROWS:"))
        self.assertTrue(out["http"].startswith("DENIED:PluginPermissionError"))
        self.assertTrue(out["update"].startswith("DENIED:PluginPermissionError"))
        self.assertEqual(out["store_event"], "OK")
        self.assertEqual(ctx.denied[0]["permission"], "net:http")
        self.assertEqual(ctx.denied[1]["permission"], "read:store")
        rows = await self._deny_topics()
        denied = [r for r in rows if r["topic"] == "plugin.permission_denied"]
        self.assertEqual(len(denied), 2)
        self.assertTrue(all(r["source"] == "plugin:w2.demo" for r in denied))
        enabled = [r for r in rows if r["topic"] == "plugin.enabled"]
        self.assertTrue(len(enabled) >= 1)

    async def test_full_trust_flip_allows_http_but_not_sql_writes(self):
        rec = await self._install_enable()
        await self.pm.disable("w2.demo")
        await self.sg.set("plugins.full_trust", True, by="confirmed")
        await self.pm.enable("w2.demo")
        out = self.pm.records["w2.demo"].instance.results
        self.assertEqual(out["http"], "ALLOWED")
        self.assertTrue(out["update"].startswith("DENIED:PluginPermissionError"))
        await self.pm.disable("w2.demo")
        self.assertEqual(self.pm.records["w2.demo"].state, "disabled")

    async def test_store_event_blocked_by_allow_write_gate(self):
        rec = await self._install_enable()
        await self.pm.disable("w2.demo")
        await self.sg.set("security.allow_write", False, by="confirmed")
        await self.pm.enable("w2.demo")
        out = self.pm.records["w2.demo"].instance.results
        self.assertTrue(out["store_event"].startswith(
            "DENIED:PluginPermissionError"))
        await self._flush()
        blocked = self.st.query(
            "SELECT payload FROM event_log WHERE topic=?",
            ("plugin.write_blocked",))
        self.assertGreaterEqual(len(blocked), 1)

    async def test_installed_dir_tolerates_internal_owner_on_load(self):
        legacy_mf = dict(MANIFEST, plugin_id="legacy.demo", installer_owner="admin")
        _write_plugin(self.dir, "legacy.demo", legacy_mf)
        self.pm.set_pending_owner("legacy.demo", "admin")
        res = await self.pm.load("legacy.demo")
        self.assertEqual(res["state"], "loaded")
        self.assertNotIn("installer_owner", self.pm.records["legacy.demo"].manifest)


OFFICIAL_MF = dict(MANIFEST, plugin_id="a.official.demo",
                   name="Official Entry")
IMPORTED_MF = dict(MANIFEST, plugin_id="b.imported.demo",
                   name="Imported Entry")


class MarketGates(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.dir = tempfile.mkdtemp(prefix="dy-w2mkt-")
        self.mkt_dir = os.path.join(self.dir, "market")
        os.makedirs(os.path.join(self.mkt_dir, "imported"), exist_ok=True)
        self.st = Store(os.path.join(self.dir, "console.db"))
        await self.st.start()
        self.sg = Settings(self.st).load()
        _write_plugin(self.mkt_dir, "a.official.demo", OFFICIAL_MF)
        _write_plugin(os.path.join(self.mkt_dir, "imported"),
                      "b.imported.demo", IMPORTED_MF)
        # 静态坏 zip: 无 manifest.json —— 检查必须兜底成错误信息不炸
        zp = os.path.join(self.mkt_dir, "c.bad.zip")
        with zipfile.ZipFile(zp, "w") as zf:
            zf.writestr("plugin.py", "raise SystemExit(1)\n")
        self.mk = PluginMarket(self.sg.get, self.st)
        self.install_dir = os.path.join(self.dir, "installed")
        await self.sg.set("plugins.install_dir", self.install_dir, by="api")
        await self.sg.set("plugins.market_dir", self.mkt_dir, by="api")
        await self.sg.set("plugins.require_ai_review", False, by="api")
        self.mk2 = PluginMarket(self.sg.get, self.st)

    async def asyncTearDown(self):
        await self.st.close()

    async def test_bad_zip_falls_back_to_error(self):
        chk = self.mk2.static_check("c.bad.zip")
        self.assertFalse(chk["ok"])
        self.assertTrue("zip 内没有 manifest.json" in " ".join(chk["errors"]))

    async def test_trust_source_blocks_imported_until_relaxed(self):
        r = self.mk2.install_from_market("b.imported.demo")
        self.assertFalse(r["ok"])
        self.assertTrue("信任级别" in " ".join(r["errors"]))
        await self.sg.set("plugins.trust_source", "community", by="confirmed")
        r = self.mk2.install_from_market("b.imported.demo")
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["manifest_plugin_id"], "b.imported.demo")
        self.assertEqual(r["tier"], "imported")

    async def test_require_ai_review_gate_then_relaxed_install(self):
        await self.sg.set("plugins.require_ai_review", True, by="api")
        r = self.mk2.install_from_market("a.official.demo")
        self.assertFalse(r["ok"])
        self.assertTrue("AI 研判" in " ".join(r["errors"]))
        await self.sg.set("plugins.require_ai_review", False, by="api")
        r = self.mk2.install_from_market("a.official.demo")
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["manifest_plugin_id"], "a.official.demo")
        self.assertEqual(r["tier"], "official")

    async def test_remote_index_failure_falls_back_not_silent(self):
        self.mk2.last_remote_error = None
        await self.sg.set("plugins.allow_remote_index", True, by="confirmed")
        await self.sg.set("plugins.market_index_url",
                          "http://127.0.0.1:9/idx.json", by="api")
        entries = self.mk2.index()
        self.assertIn("a.official.demo", [e["plugin_id"] for e in entries])
        meta = self.mk2.remote_meta()
        self.assertTrue(meta["remote_index_error"])
        self.assertTrue(meta["allow_remote_index"])


class UninstallCleanup(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.dir = tempfile.mkdtemp(prefix="dy-w2unl-")
        self.st = Store(os.path.join(self.dir, "console.db"))
        await self.st.start()
        self.sg = Settings(self.st).load()
        self.pm = PluginManager(self.st, self.sg, EventBus(), _FakeSupervisor(),
                                install_dir=self.dir)

    async def asyncTearDown(self):
        await self.st.close()

    async def test_uninstall_removes_files_rows_and_config(self):
        _write_plugin(self.dir, "w2.demo", MANIFEST)
        self.pm.set_pending_owner("w2.demo", "admin")
        await self.pm.install(dict(MANIFEST), None, enable=True)
        await self.sg.set("plugin_config.w2.demo", {"note": "w2"}, by="api")
        await self.st.flush()
        self.assertTrue(os.path.isdir(os.path.join(self.dir, "w2.demo")))
        r = await self.pm.uninstall("w2.demo")
        self.assertTrue(r["ok"], r)
        await self.st.flush()
        self.assertFalse(os.path.exists(os.path.join(self.dir, "w2.demo")))
        self.assertNotIn("w2.demo", self.pm.records)
        rows = self.st.query(
            "SELECT key FROM settings WHERE key LIKE '%w2.demo'", ())
        self.assertEqual(rows, [])
        self.assertEqual(self.st.query(
            "SELECT COUNT(*) c FROM plugins", ())[0]["c"], 0)


if __name__ == "__main__":
    unittest.main()
