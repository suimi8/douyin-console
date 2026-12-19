# -*- coding: utf-8 -*-
"""插件域安全加固回归 (2026-11-06 审计第三轮, 离线全真)。

覆盖:
* P1-4  插件 store_query 租户绑定: 有 owner 过滤到本租户 / None 拒绝 /
        admin 全量 / 查询后 scope 恢复;
* P1-5  只读 SQL 闸补词: load_extension / writefile / readfile /
        fts3_tokenizer (含函数调用形态), 字符串不误伤 + 连接层扩展加载禁用;
* P1-6  full_trust=true 时 SSRF 闸仍然执行 (只豁免权限声明, 不豁免 URL 闸);
* P1-7  连接后 peer IP 复检 (_peer_addr_ok 各分支);
* P1-9  _extract_zip 对 plugin_id 的 ID_RE 白名单 (盘符/绝对路径/.. 拒);
* P2-9  市场远端索引 URL 过 SSRF 闸;
* P2-10 zip 炸弹: 总量/文件数/单文件上限 + 失败清理半成品;
* P2-11 exec_module 线程池化 + 超时 (顶层阻塞代码不再卡死事件循环);
* P2-15 netguard 统一黑名单 (NAT64 / IPv4-mapped / CGNAT) + websearch 委托;
* P3-3  _cols_of 表名 token 校验 (恶意 token 不抛异常, 查询被拒)。

全部用例离线: 不发真实网络请求 (字面 IP 判定不触 DNS), 不触发 IM 发送。
"""
from __future__ import annotations

import asyncio
import ipaddress
import json
import os
import sqlite3
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from console import netguard, plugin_host
from console.events import EventBus
from console.plugin_host import PluginError, PluginLoadError, PluginManager
from console.plugin_market import PluginMarket
from console.settings import Settings
from console.store import Store
from console.websearch import _is_public_host

MANIFEST = {
    "plugin_id": "t.demo", "name": "Hardening Harness", "version": "0.1.0",
    "author": "hardening", "description": "offline gates fixture",
    "entrypoint": "plugin.py",
    "permissions": ["read:store", "settings:read"],
    "event_subscriptions": [], "config": {},
    "requires": {"platform": "1.0.0"}, "ui": [],
}

# 最简插件体: 无顶层副作用, on_enable 空操作 (不触网不写库)
SRC_MIN = '''
class Plugin:
    def __init__(self, ctx):
        self.ctx = ctx

    def on_enable(self):
        pass
'''

# P2-11 用: 顶层同步阻塞 (与 while True 等价地占死线程, 但线程能自然
# 结束 —— 不可强杀线程里的 while True 会让测试进程收尾卡死, 这是测试
# 侧的等价替身, 阻塞语义相同: 事件循环在超时后已不再等它)
SRC_SLOW = '''
import time
time.sleep(1.2)

class Plugin:
    def __init__(self, ctx):
        self.ctx = ctx
'''


class _FakeSupervisor:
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


async def _fake_http_getter(url, params=None, headers=None, timeout=None):
    return {"status": 200, "ok": True, "bytes": 2, "content_type": "text/plain",
            "text": "ok"}


def _write_plugin(root: str, dir_id: str, manifest: dict, src: str = SRC_MIN
                  ) -> str:
    d = os.path.join(root, dir_id)
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, "manifest.json"), "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False)
    with open(os.path.join(d, "plugin.py"), "w", encoding="utf-8",
              newline="\n") as f:
        f.write(src)
    return d


# ====================================================================== P1-5
class SqlGateForbiddenFuncs(unittest.TestCase):
    """只读闸补词: 危险函数以调用形态出现也必须拒。"""

    def test_forbidden_funcs_rejected_as_calls(self):
        for sql in ("SELECT load_extension('evil')",
                    "select READFILE('/etc/passwd')",
                    "SELECT writefile('/tmp/x', x'00')",
                    "SELECT fts3_tokenizer('simple')",
                    "WITH c AS (SELECT 1) SELECT load_extension('x')"):
            ok, why = plugin_host._read_only_sql(sql)
            self.assertFalse(ok, sql)
            self.assertTrue(why)

    def test_benign_function_call_still_allowed(self):
        ok, why = plugin_host._read_only_sql(
            "SELECT replace('a','b','c') AS r FROM library_items")
        self.assertTrue(ok, why)

    def test_names_inside_literals_not_flagged(self):
        # 词法切分: 字符串/注释里的同名词是文本, 不是函数 —— 不误伤
        ok, why = plugin_host._read_only_sql(
            "SELECT 'load_extension' AS w FROM library_items")
        self.assertTrue(ok, why)


class ConnExtensionHardening(unittest.IsolatedAsyncioTestCase):
    """P1-5 连接层: PluginManager 装配点显式关闭扩展加载 (哨兵回归)。"""

    async def asyncSetUp(self):
        self.dir = tempfile.mkdtemp(prefix="dy-hardconn-")
        self.st = Store(os.path.join(self.dir, "console.db"))
        await self.st.start()
        self.sg = Settings(self.st).load()

    async def asyncTearDown(self):
        await self.st.close()

    async def test_load_extension_unavailable_after_manager_init(self):
        PluginManager(self.st, self.sg, EventBus(), _FakeSupervisor(),
                      install_dir=self.dir)
        with self.assertRaises(sqlite3.Error):
            self.st._conn.execute("SELECT load_extension('x')")

    async def test_harden_is_idempotent(self):
        pm = PluginManager(self.st, self.sg, EventBus(), _FakeSupervisor(),
                           install_dir=self.dir)
        pm._harden_store_conn()      # 再调一次不炸 (幂等)
        pm._harden_store_conn()


# ====================================================================== P1-9
class ExtractZipPluginIdGate(unittest.IsolatedAsyncioTestCase):
    """plugin_id 白名单: 盘符/绝对路径/.. 一律拒 (P1-9 任意目录 rmtree)。"""

    async def asyncSetUp(self):
        self.dir = tempfile.mkdtemp(prefix="dy-zipid-")
        self.st = Store(os.path.join(self.dir, "console.db"))
        await self.st.start()
        self.sg = Settings(self.st).load()
        self.pm = PluginManager(self.st, self.sg, EventBus(), _FakeSupervisor(),
                                install_dir=self.dir)
        zp = os.path.join(self.dir, "t.demo.zip")
        with zipfile.ZipFile(zp, "w") as zf:
            zf.writestr("t.demo/manifest.json",
                        json.dumps(MANIFEST, ensure_ascii=False))
            zf.writestr("t.demo/plugin.py", "x = 1\n")
        self.zp = zp

    async def asyncTearDown(self):
        await self.st.close()

    async def test_absolute_and_traversal_ids_rejected(self):
        for bad in ("C:/x", "C:\\x", "..\\x", "../x", "/abs", "//unc/x",
                    "..", ".", "X.DEMO", "a/b", ""):
            with self.assertRaises(PluginLoadError, msg=repr(bad)):
                self.pm._extract_zip(Path(self.zp), bad)

    async def test_valid_id_still_extracts(self):
        dest = self.pm._extract_zip(Path(self.zp), "t.demo")
        self.assertTrue((dest / "manifest.json").is_file())
        self.assertTrue((dest / "plugin.py").is_file())


# ====================================================================== P2-10
class ZipBombBudget(unittest.IsolatedAsyncioTestCase):
    """zip 炸弹预判: 总量/文件数/单文件上限 + 失败清理半成品目录。"""

    async def asyncSetUp(self):
        self.dir = tempfile.mkdtemp(prefix="dy-zbomb-")
        self.st = Store(os.path.join(self.dir, "console.db"))
        await self.st.start()
        self.sg = Settings(self.st).load()
        self.pm = PluginManager(self.st, self.sg, EventBus(), _FakeSupervisor(),
                                install_dir=self.dir)

    async def asyncTearDown(self):
        await self.st.close()

    def _mk_zip(self, name: str, n_files: int = 2) -> str:
        zp = os.path.join(self.dir, name)
        with zipfile.ZipFile(zp, "w") as zf:
            zf.writestr("b.demo/manifest.json",
                        json.dumps(MANIFEST, ensure_ascii=False))
            for i in range(n_files - 1):
                zf.writestr("b.demo/data_%d.bin" % i,
                            "0123456789" * 8)
        return zp

    def _dest(self) -> str:
        return os.path.join(self.dir, "b.demo")

    async def test_total_bytes_limit(self):
        zp = self._mk_zip("t1.zip")
        with mock.patch.object(plugin_host, "_ZIP_MAX_TOTAL_BYTES", 10):
            with self.assertRaises(PluginLoadError):
                self.pm._extract_zip(Path(zp), "b.demo")
        self.assertFalse(os.path.exists(self._dest()), "失败后须清理半成品")

    async def test_file_count_limit(self):
        zp = self._mk_zip("t2.zip", n_files=4)
        with mock.patch.object(plugin_host, "_ZIP_MAX_FILES", 2):
            with self.assertRaises(PluginLoadError):
                self.pm._extract_zip(Path(zp), "b.demo")
        self.assertFalse(os.path.exists(self._dest()))

    async def test_single_file_limit(self):
        zp = self._mk_zip("t3.zip")
        with mock.patch.object(plugin_host, "_ZIP_MAX_FILE_BYTES", 10):
            with self.assertRaises(PluginLoadError):
                self.pm._extract_zip(Path(zp), "b.demo")
        self.assertFalse(os.path.exists(self._dest()))

    async def test_normal_zip_within_defaults(self):
        zp = self._mk_zip("t4.zip")
        dest = self.pm._extract_zip(Path(zp), "b.demo")
        self.assertTrue((dest / "manifest.json").is_file())


# ====================================================================== P1-6
class FullTrustDoesNotSkipSsrfGate(unittest.IsolatedAsyncioTestCase):
    """full_trust 只豁免权限声明, URL 闸永远执行。"""

    async def asyncSetUp(self):
        self.dir = tempfile.mkdtemp(prefix="dy-ftssrf-")
        self.st = Store(os.path.join(self.dir, "console.db"))
        await self.st.start()
        self.sg = Settings(self.st).load()
        self.pm = PluginManager(self.st, self.sg, EventBus(), _FakeSupervisor(),
                                install_dir=self.dir,
                                http_getter=_fake_http_getter)
        mf = dict(MANIFEST, plugin_id="ft.demo", permissions=["net:http"])
        _write_plugin(self.dir, "ft.demo", mf)
        await self.pm.install(dict(mf), None, enable=True)
        await self.sg.set("plugins.full_trust", True, by="confirmed")

    async def asyncTearDown(self):
        await self.st.close()

    async def test_internal_urls_rejected_even_full_trust(self):
        ctx = self.pm.records["ft.demo"].ctx
        self.assertTrue(ctx.full_trust)
        for url in ("http://169.254.169.254/latest/meta-data/",
                    "http://127.0.0.1:8848/api/health",
                    "http://100.64.1.1/x",
                    "http://[::1]/x"):
            with self.assertRaises(PluginError, msg=url):
                await ctx.http_get(url)


# ====================================================================== P1-7
class _FakeNetStream:
    """模拟 httpcore 的 network_stream: get_extra_info('server_addr')。"""

    def __init__(self, addr):
        self._addr = addr

    def get_extra_info(self, key, default=None):
        if key == "server_addr":
            if isinstance(self._addr, Exception):
                raise self._addr
            return self._addr
        return default


class PeerAddrRecheck(unittest.TestCase):
    """连接后 peer IP 复检的各分支 (P1-7 TOCTOU 兜底)。"""

    def test_private_peer_rejected(self):
        ok, why = plugin_host._peer_addr_ok(
            {"network_stream": _FakeNetStream(("127.0.0.1", 8080))})
        self.assertFalse(ok)
        self.assertTrue(why)

    def test_cgnat_and_nat64_peers_rejected(self):
        for peer in (("100.64.1.1", 443), ("64:ff9b::7f00:1", 80),
                     ("::ffff:127.0.0.1", 80)):
            ok, _ = plugin_host._peer_addr_ok(
                {"network_stream": _FakeNetStream(peer)})
            self.assertFalse(ok, str(peer))

    def test_public_peer_allowed(self):
        ok, _ = plugin_host._peer_addr_ok(
            {"network_stream": _FakeNetStream(("8.8.8.8", 443))})
        self.assertTrue(ok)

    def test_missing_stream_or_peer_allowed(self):
        # MockTransport/无 network_stream/无 server_addr: 无从复检, 放行
        # (前置闸兜底) —— 武断拒绝会误杀合法后端。
        for ext in ({}, {"network_stream": _FakeNetStream(None)}, None):
            ok, _ = plugin_host._peer_addr_ok(ext)
            self.assertTrue(ok)

    def test_extra_info_error_allowed(self):
        ok, _ = plugin_host._peer_addr_ok(
            {"network_stream": _FakeNetStream(RuntimeError("boom"))})
        self.assertTrue(ok)


# ====================================================================== P2-9
class MarketIndexSsrfGate(unittest.IsolatedAsyncioTestCase):
    """市场远端索引 URL 拉取前必须过 SSRF 闸。"""

    async def asyncSetUp(self):
        self.dir = tempfile.mkdtemp(prefix="dy-mktssrf-")
        self.st = Store(os.path.join(self.dir, "console.db"))
        await self.st.start()
        self.sg = Settings(self.st).load()
        self.mk = PluginMarket(self.sg.get, self.st)

    async def asyncTearDown(self):
        await self.st.close()

    async def test_loopback_index_url_rejected(self):
        await self.sg.set("plugins.allow_remote_index", True, by="confirmed")
        await self.sg.set("plugins.market_index_url",
                          "http://127.0.0.1:9/idx.json", by="confirmed")
        entries = self.mk.index()
        self.assertEqual([e for e in entries if e.get("remote_only")], [])
        self.assertTrue(self.mk.last_remote_error)
        self.assertIn("SSRF", self.mk.last_remote_error)

    async def test_metadata_ip_index_url_rejected(self):
        await self.sg.set("plugins.allow_remote_index", True, by="confirmed")
        await self.sg.set("plugins.market_index_url",
                          "http://169.254.169.254/latest/meta-data/",
                          by="confirmed")
        self.mk.index()
        self.assertIn("SSRF", self.mk.last_remote_error or "")


# ====================================================================== P1-4
class PluginTenantScope(unittest.IsolatedAsyncioTestCase):
    """store_query 按安装者租户过滤: 过滤 / None 拒 / admin 全量 / 恢复。"""

    async def asyncSetUp(self):
        self.dir = tempfile.mkdtemp(prefix="dy-tenantscope-")
        self.st = Store(os.path.join(self.dir, "console.db"))
        await self.st.start()
        self.sg = Settings(self.st).load()
        self.pm = PluginManager(self.st, self.sg, EventBus(), _FakeSupervisor(),
                                install_dir=self.dir)
        for owner, iid in (("tenant-a", "i-a"), ("tenant-b", "i-b")):
            await self.st.submit(
                "INSERT INTO library_items(kind,item_id,payload,"
                "created_at,updated_at,owner_id) VALUES(__PH__)",
                ("video", iid, "{}", 1.0, 1.0, owner))
        await self.st.flush()

    async def asyncTearDown(self):
        await self.st.close()

    async def test_owner_scoped_query_and_scope_restored(self):
        mf = dict(MANIFEST)
        _write_plugin(self.dir, "t.demo", mf)
        self.pm.set_pending_owner("t.demo", "tenant-a")
        await self.pm.install(dict(mf), None, enable=True)
        rec = self.pm.records["t.demo"]
        self.assertEqual(rec.installer_owner, "tenant-a")
        rows = rec.ctx.store_query("SELECT owner_id FROM library_items")
        self.assertEqual({r["owner_id"] for r in rows}, {"tenant-a"})
        # set → query → finally 恢复: 查询后回到哨兵 (后台任务语义), 不泄漏
        self.assertIsNone(self.st.tenant_scope)

    async def test_manifest_installer_owner_spoofing_rejected(self):
        # CRIT-06: 禁止在不可信 manifest.json 中声明内部保留字段 installer_owner
        from console.plugin_manifest import ManifestError
        mf = dict(MANIFEST, plugin_id="spoof.demo", installer_owner="admin")
        _write_plugin(self.dir, "spoof.demo", mf)
        with self.assertRaises(ManifestError):
            await self.pm.install(dict(mf), None, enable=True)

    async def test_none_owner_rejected(self):
        mf = dict(MANIFEST, plugin_id="n.demo")
        _write_plugin(self.dir, "n.demo", mf)
        await self.pm.install(dict(mf), None, enable=True)
        ctx = self.pm.records["n.demo"].ctx
        self.assertIsNone(ctx.installer_owner)
        with self.assertRaises(PluginError):
            ctx.store_query("SELECT 1")

    async def test_admin_owner_sees_all(self):
        # 本地单管理员模式: 宿主通过 set_pending_owner 指定 admin → is_admin → 全量
        mf = dict(MANIFEST, plugin_id="a.demo")
        _write_plugin(self.dir, "a.demo", mf)
        self.pm.set_pending_owner("a.demo", "admin")
        await self.pm.install(dict(mf), None, enable=True)
        ctx = self.pm.records["a.demo"].ctx
        rows = ctx.store_query("SELECT owner_id FROM library_items")
        self.assertEqual({r["owner_id"] for r in rows},
                         {"tenant-a", "tenant-b"})

    async def test_set_installer_owner_after_install(self):
        # 契约: api.py (波 2) 在 install 后补写归属 → ctx 动态读, 即刻生效
        mf = dict(MANIFEST, plugin_id="l.demo")
        _write_plugin(self.dir, "l.demo", mf)
        await self.pm.install(dict(mf), None, enable=True)
        ctx = self.pm.records["l.demo"].ctx
        with self.assertRaises(PluginError):
            ctx.store_query("SELECT owner_id FROM library_items")
        self.pm.set_installer_owner("l.demo", "tenant-b")
        rows = ctx.store_query("SELECT owner_id FROM library_items")
        self.assertEqual({r["owner_id"] for r in rows}, {"tenant-b"})


# ====================================================================== P2-11
class ExecModuleTimeout(unittest.IsolatedAsyncioTestCase):
    """模块顶层阻塞代码 → 线程池 + 超时, 事件循环不死。"""

    async def asyncSetUp(self):
        self.dir = tempfile.mkdtemp(prefix="dy-execto-")
        self.st = Store(os.path.join(self.dir, "console.db"))
        await self.st.start()
        self.sg = Settings(self.st).load()
        self.pm = PluginManager(self.st, self.sg, EventBus(), _FakeSupervisor(),
                                install_dir=self.dir)
        await self.sg.set("plugin.load_timeout_s", 0.2, by="api")

    async def asyncTearDown(self):
        await self.st.close()

    async def test_blocking_top_level_rejected_and_loop_alive(self):
        mf = dict(MANIFEST, plugin_id="slow.demo")
        _write_plugin(self.dir, "slow.demo", mf, SRC_SLOW)
        with self.assertRaises(PluginLoadError) as ctx:
            await self.pm.install(dict(mf), None)
        self.assertIn("加载超时", str(ctx.exception))
        rec = self.pm.records["slow.demo"]
        self.assertEqual(rec.state, "broken", "超时插件须标记 broken")
        # 事件循环仍然活着: 阻塞代码只占线程, 不再占循环
        t0 = time.monotonic()
        await asyncio.sleep(0.05)
        self.assertLess(time.monotonic() - t0, 0.4)

    async def test_fast_plugin_loads_normally(self):
        mf = dict(MANIFEST, plugin_id="fast.demo")
        _write_plugin(self.dir, "fast.demo", mf)
        r = await self.pm.install(dict(mf), None, enable=True)
        self.assertTrue(r["ok"], r)


# ====================================================================== P2-15
class NetguardBlacklist(unittest.TestCase):
    """统一黑名单: NAT64 / IPv4-mapped / CGNAT / 元数据 / 公网放行。"""

    def test_is_public_ip_verdicts(self):
        reject = ("64:ff9b::7f00:1",        # NAT64 内嵌 127.0.0.1
                  "100.64.1.1",             # CGNAT
                  "::ffff:127.0.0.1",       # IPv4-mapped loopback
                  "::ffff:8.8.8.8",         # mapped 公网也整段拒 (双重保险)
                  "169.254.169.254",        # 云元数据
                  "127.0.0.1", "10.0.0.1", "192.168.1.1", "::1", "fe80::1")
        for s in reject:
            ok, why = netguard.is_public_ip(ipaddress.ip_address(s))
            self.assertFalse(ok, "%s 应被拒 (%s)" % (s, why))
        ok, why = netguard.is_public_ip(ipaddress.ip_address("8.8.8.8"))
        self.assertTrue(ok, why)

    def test_plugin_host_delegates_to_netguard(self):
        # 两处函数签名不变, 内部委托: 同一 IP 结论必须一致
        ok1, _ = plugin_host._host_permissions_ok("http://64:ff9b::7f00:1/x")
        ok2, _ = netguard.is_public_ip(ipaddress.ip_address("64:ff9b::7f00:1"))
        self.assertFalse(ok1)
        self.assertFalse(ok2)

    def test_websearch_delegation(self):
        # 字面 IP 无需 DNS, 断言离线可跑
        self.assertFalse(_is_public_host("127.0.0.1"))
        self.assertFalse(_is_public_host("169.254.169.254"))
        self.assertFalse(_is_public_host("100.64.1.1"))
        self.assertFalse(_is_public_host("64:ff9b::7f00:1"))
        self.assertTrue(_is_public_host("8.8.8.8"))

    def test_websearch_private_nets_alias_kept(self):
        # 兼容别名指向统一总表, 且包含补齐的 CGNAT 段
        from console import websearch
        self.assertIs(websearch._PRIVATE_NETS, netguard.PRIVATE_NETS)
        self.assertIn(ipaddress.ip_network("100.64.0.0/10"),
                      netguard.PRIVATE_NETS)


# ====================================================================== P3-3
class StoreTableTokenGuard(unittest.IsolatedAsyncioTestCase):
    """_cols_of 表名 token 校验: 非法 token 不拼 PRAGMA, 查询被拒。"""

    async def asyncSetUp(self):
        self.dir = tempfile.mkdtemp(prefix="dy-tokguard-")
        self.st = Store(os.path.join(self.dir, "console.db"))
        await self.st.start()

    async def asyncTearDown(self):
        await self.st.close()

    async def test_malicious_token_returns_empty_without_raising(self):
        for bad in ('x"; DROP TABLE users--', "a b", "a'b", "t-1", "t(1)"):
            self.assertEqual(self.st._cols_of(bad), frozenset(), bad)

    async def test_real_table_still_resolved(self):
        self.assertTrue(self.st._cols_of("library_items"))

    async def test_malicious_table_query_rejected_not_crashing(self):
        # 不抛校验异常; 表不存在 → 执行被 SQLite 拒绝 (fail-closed 不变)
        with self.assertRaises(sqlite3.Error):
            self.st.query('SELECT * FROM "x; DROP TABLE users--"')


if __name__ == "__main__":
    unittest.main()