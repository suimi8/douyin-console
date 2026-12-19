# -*- coding: utf-8 -*-
"""第三方插件**强制隔离** (console/plugin_isolation.py) 的离线测试。

覆盖 4 组:
1. **audit 模式不阻断** (默认): 非官方插件没声明 isolation 时照旧加载成功,
   只写 ``plugin.isolation_unclassified`` 审计事件, 不产生阻断事件;
2. **enforce 模式阻断**: 非官方插件没声明 isolation -> fail-closed ——
   加载抛 ``PluginLoadError``, record 状态 ``blocked``, 写
   ``plugin.isolation_blocked`` 审计; 声明了 ``inprocess`` (无进程边界)
   同样阻断; 沙箱总开关关闭时也阻断 (绝不降级放行);
3. **官方插件不受影响**: 市场根目录下的官方插件 (未声明 isolation) 在
   enforce 模式下照旧加载成功, 不被阻断, 也不写阻断审计;
4. **纯函数判定**: ``piso.evaluate`` 的白名单/数据目录校验 (绝对路径 /
   ``..`` 穿越 / 敏感目录 / 符号链接逃逸) 与 fs guard spec 构造。

全部离线: 用临时目录 + 临时 manifest, 不依赖真实插件目录, 不触网。
"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from console import plugin_isolation as piso
from console.events import EventBus
from console.plugin_host import PluginLoadError, PluginManager
from console.scheduler import TaskSupervisor
from console.settings import Settings
from console.store import Store

PID = "iso.demo"
OFFICIAL_PID = "official.demo"

SRC = '''
class Plugin:
    def __init__(self, ctx):
        self.ctx = ctx

    async def on_load(self):
        return None
'''


def _manifest(plugin_id=PID, isolation=None, data_dirs=None):
    m = {
        "plugin_id": plugin_id,
        "name": "Isolation Demo",
        "version": "0.1.0",
        "author": "iso-harness",
        "description": "isolation enforcement fixture",
        "entrypoint": "plugin.py",
        "permissions": [],
        "event_subscriptions": [],
        "config": {},
        "requires": {"platform": "1.3.0"},
        "ui": [],
    }
    if isolation is not None:
        m["isolation"] = isolation
    if data_dirs is not None:
        m["data_dirs"] = list(data_dirs)
    return m


def _write_plugin(root: str, plugin_id: str, manifest: dict) -> str:
    d = os.path.join(root, plugin_id)
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, "manifest.json"), "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False)
    with open(os.path.join(d, "plugin.py"), "w", encoding="utf-8",
              newline="\n") as f:
        f.write(SRC)
    return d


# ---------------------------------------------------------------- 基类
class IsolationTestBase(unittest.TestCase):
    """每个用例一个独立事件循环 + 临时安装目录/市场目录。"""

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
        self.dir = tempfile.mkdtemp(prefix="dy-iso-")
        self.install_dir = os.path.join(self.dir, "installed")
        self.market_dir = os.path.join(self.dir, "market")
        os.makedirs(self.install_dir, exist_ok=True)
        os.makedirs(self.market_dir, exist_ok=True)
        self.st = Store(os.path.join(self.dir, "console.db"))
        await self.st.start()
        self.sg = Settings(self.st).load()
        self.bus = EventBus()
        self.sup = TaskSupervisor(self.st, self.sg)
        self.pm = PluginManager(self.st, self.sg, self.bus, self.sup,
                                install_dir=self.install_dir)
        self._tune("plugins.market_dir", self.market_dir)
        self._tune("plugins.install_dir", self.install_dir)
        self._tune("plugins.sandbox_enabled", True)
        self._tune("plugins.enforce_isolation", "audit")

    async def _teardown(self) -> None:
        for pid in list(self.pm.records):
            try:
                await self.pm.unload(pid)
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
        """测试里直接改 Settings 缓存 (绕过 BOUNDS/ENUMS 的写入校验)。"""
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


# ------------------------------------------------------------ 1. audit 模式
class AuditModeTests(IsolationTestBase):
    def test_audit_mode_does_not_block(self):
        self.run_case(self._case_audit_mode_does_not_block)

    async def _case_audit_mode_does_not_block(self):
        _write_plugin(self.install_dir, PID, _manifest())
        out = await self.pm.load(PID)
        self.assertTrue(out.get("ok"))
        rec = self.pm.records[PID]
        self.assertEqual(rec.state, "loaded")
        self.assertIsNotNone(rec.module)

        # 只写审计, 不阻断
        blocked = await self._rows("plugin.isolation_blocked")
        self.assertEqual(blocked, [])
        unclassified = await self._rows("plugin.isolation_unclassified")
        self.assertTrue(unclassified, "audit 模式应写 isolation_unclassified 审计")

    def test_audit_mode_default_value(self):
        """默认 (未配置) 就是 audit 模式 —— 不阻断。"""
        from console.settings import DEFAULTS
        self.assertEqual(DEFAULTS["plugins"]["enforce_isolation"], "audit")


# ------------------------------------------------------------ 2. enforce 模式
class EnforceModeTests(IsolationTestBase):
    def test_enforce_blocks_undeclared_isolation(self):
        self.run_case(self._case_enforce_blocks_undeclared)

    async def _case_enforce_blocks_undeclared(self):
        self._tune("plugins.enforce_isolation", "enforce")
        _write_plugin(self.install_dir, PID, _manifest())
        with self.assertRaises(PluginLoadError) as cm:
            await self.pm.load(PID)
        self.assertIn("isolation", str(cm.exception).lower())

        rec = self.pm.records[PID]
        self.assertEqual(rec.state, "blocked")
        self.assertIsNone(rec.module, "被阻断的插件绝不能被执行")

        rows = await self._rows("plugin.isolation_blocked")
        self.assertEqual(len(rows), 1)
        self.assertIn("isolation_undeclared", rows[0]["payload"])

    def test_enforce_blocks_inprocess_declaration(self):
        """显式声明 inprocess = 明确要同进程裸跑 -> enforce 下拒绝。"""
        self.run_case(self._case_enforce_blocks_inprocess)

    async def _case_enforce_blocks_inprocess(self):
        self._tune("plugins.enforce_isolation", "enforce")
        _write_plugin(self.install_dir, PID, _manifest(isolation="inprocess"))
        with self.assertRaises(PluginLoadError):
            await self.pm.load(PID)
        rec = self.pm.records[PID]
        self.assertEqual(rec.state, "blocked")
        self.assertIsNone(rec.module)
        rows = await self._rows("plugin.isolation_blocked")
        self.assertTrue(rows)
        self.assertIn("isolation_not_bounded", rows[0]["payload"])

    def test_enforce_blocks_when_sandbox_disabled(self):
        """沙箱总开关关闭时 enforce 仍阻断 (fail-closed, 不降级同进程)。"""
        self.run_case(self._case_enforce_blocks_when_sandbox_disabled)

    async def _case_enforce_blocks_when_sandbox_disabled(self):
        self._tune("plugins.enforce_isolation", "enforce")
        self._tune("plugins.sandbox_enabled", False)
        _write_plugin(self.install_dir, PID, _manifest(isolation="subprocess"))
        with self.assertRaises(PluginLoadError):
            await self.pm.load(PID)
        rec = self.pm.records[PID]
        self.assertEqual(rec.state, "blocked")
        self.assertIsNone(rec.module)
        rows = await self._rows("plugin.isolation_blocked")
        self.assertTrue(rows)
        self.assertIn("sandbox_disabled", rows[0]["payload"])

    def test_enforce_blocks_invalid_data_dirs(self):
        """数据目录声明非法 (指向敏感目录) -> 直接阻断, 不静默丢弃。"""
        self.run_case(self._case_enforce_blocks_invalid_data_dirs)

    async def _case_enforce_blocks_invalid_data_dirs(self):
        self._tune("plugins.enforce_isolation", "enforce")
        _write_plugin(self.install_dir, PID,
                      _manifest(isolation="subprocess", data_dirs=[".ssh/keys"]))
        with self.assertRaises(PluginLoadError):
            await self.pm.load(PID)
        rec = self.pm.records[PID]
        self.assertEqual(rec.state, "blocked")
        rows = await self._rows("plugin.isolation_blocked")
        self.assertTrue(rows)

    def test_enforce_allows_declared_subprocess(self):
        """声明了可验证的隔离模型 + 沙箱开启 -> 判定放行 (不阻断)。"""
        self.run_case(self._case_enforce_allows_declared_subprocess)

    async def _case_enforce_allows_declared_subprocess(self):
        self._tune("plugins.enforce_isolation", "enforce")
        root = _write_plugin(self.install_dir, PID,
                             _manifest(isolation="subprocess",
                                       data_dirs=["data"]))
        os.makedirs(os.path.join(root, "data"), exist_ok=True)
        rec = self.pm.records.get(PID)
        dec = piso.evaluate(_manifest(isolation="subprocess",
                                      data_dirs=["data"]),
                            root, policy="enforce",
                            official=False, plugin_id=PID,
                            sandbox_enabled=True)
        self.assertTrue(dec.allowed)
        self.assertEqual(dec.reason_code, "")
        # 白名单 = 插件自身目录 + 声明的数据目录
        self.assertTrue(any(p.endswith("data") for p in dec.allowed_paths))
        self.assertIsNone(rec)


# ------------------------------------------------------------ 3. 官方插件
class OfficialPluginTests(IsolationTestBase):
    def test_official_plugin_not_blocked_in_enforce(self):
        self.run_case(self._case_official_not_blocked)

    async def _case_official_not_blocked(self):
        self._tune("plugins.enforce_isolation", "enforce")
        # 官方市场插件 = 市场根目录下的条目 (非 imported/)
        official_dir = os.path.join(self.market_dir, "official-demo")
        os.makedirs(official_dir, exist_ok=True)
        with open(os.path.join(official_dir, "manifest.json"), "w",
                  encoding="utf-8") as f:
            json.dump(_manifest(plugin_id=OFFICIAL_PID), f, ensure_ascii=False)
        # 装一份到 install_dir (宿主只从 install_dir 加载)
        _write_plugin(self.install_dir, OFFICIAL_PID,
                      _manifest(plugin_id=OFFICIAL_PID))

        self.assertTrue(self.pm._is_official_market_plugin(OFFICIAL_PID))
        out = await self.pm.load(OFFICIAL_PID)
        self.assertTrue(out.get("ok"))
        rec = self.pm.records[OFFICIAL_PID]
        self.assertEqual(rec.state, "loaded")
        self.assertIsNotNone(rec.module)

        blocked = await self._rows("plugin.isolation_blocked")
        self.assertEqual(blocked, [], "官方插件不得被强制隔离策略阻断")

    def test_imported_plugin_is_not_official(self):
        """导入到 market/imported/ 的第三方插件 **不算** 官方。"""
        self.run_case(self._case_imported_not_official)

    async def _case_imported_not_official(self):
        imported = os.path.join(self.market_dir, "imported")
        os.makedirs(imported, exist_ok=True)
        d = os.path.join(imported, "third-party")
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "manifest.json"), "w",
                  encoding="utf-8") as f:
            json.dump(_manifest(plugin_id="third.party"), f, ensure_ascii=False)
        self.assertFalse(self.pm._is_official_market_plugin("third.party"))


# ------------------------------------------------------------ 4. 纯函数判定
class EvaluateUnitTests(unittest.TestCase):
    def test_audit_mode_never_blocks(self):
        d = piso.evaluate({}, ".", policy="audit", official=False,
                          plugin_id="x")
        self.assertTrue(d.allowed)
        self.assertEqual(d.reason_code, "")

    def test_official_exempt(self):
        d = piso.evaluate({}, ".", policy="enforce", official=True,
                          plugin_id="x")
        self.assertTrue(d.allowed)
        self.assertEqual(d.reason_code, "official_exempt")

    def test_data_dir_validation(self):
        self.assertEqual(piso.data_dir_error("data"), "")
        self.assertEqual(piso.data_dir_error("data/sub"), "")
        self.assertTrue(piso.data_dir_error(""))
        self.assertTrue(piso.data_dir_error("/etc/passwd"))
        self.assertTrue(piso.data_dir_error("C:/Windows"))
        self.assertTrue(piso.data_dir_error(".."))
        self.assertTrue(piso.data_dir_error("../evil"))
        self.assertTrue(piso.data_dir_error("~/.ssh"))
        self.assertTrue(piso.data_dir_error(".ssh/keys"))

    def test_rejected_data_dirs_are_listed(self):
        d = piso.evaluate({"data_dirs": ["../evil"]}, ".", policy="audit",
                          official=False, plugin_id="x")
        self.assertTrue(d.allowed)
        self.assertIn("../evil", d.rejected_data_dirs)

    def test_fs_guard_spec_only_in_enforce(self):
        self.assertIsNone(piso.build_fs_guard_spec({}, ".", policy="audit"))
        self.assertIsNone(piso.build_fs_guard_spec(
            {"isolation": "inprocess"}, ".", policy="enforce"))
        spec = piso.build_fs_guard_spec({"isolation": "subprocess"}, ".",
                                        policy="enforce")
        self.assertIsInstance(spec, dict)
        self.assertIn("write", spec)
        self.assertIn("deny", spec)

    def test_declared_isolation(self):
        self.assertEqual(piso.declared_isolation({}),
                         (piso.ISOLATION_INPROCESS, False))
        self.assertEqual(piso.declared_isolation({"isolation": "subprocess"}),
                         ("subprocess", True))


# ------------------------------------------------- 5. 子进程侧文件系统白名单
class FsGuardSubprocessTests(unittest.TestCase):
    """子进程侧白名单是**真执行** (sys.addaudithook), 审计钩子一旦装上就不可
    撤销, 装在本 pytest 进程里会污染同进程内的其它用例 —— 一律用独立子进程
    验证。"""

    def _run_guard(self, write_root: str, target: str) -> str:
        repo = str(Path(__file__).resolve().parent.parent)
        script = (
            "import os,sys\n"
            "sys.path.insert(0, %r)\n"
            "from console import plugin_isolation as piso\n"
            "spec = {'write': [%r], 'deny': [], 'deny_segments': [],"
            " 'read_extra': []}\n"
            "piso.install_fs_guard(spec)\n"
            "try:\n"
            "    open(%r, 'w')\n"
            "    print('ALLOWED')\n"
            "except PermissionError:\n"
            "    print('DENIED')\n" % (repo, write_root, target))
        env = dict(os.environ)
        env.pop("PYTHONPATH", None)
        proc = subprocess.run([sys.executable, "-I", "-c", script],
                              capture_output=True, env=env)
        return (proc.stdout or b"").decode("utf-8", "replace")

    def test_write_inside_plugin_root_is_allowed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = os.path.join(tmp, "plugindir")
            os.makedirs(root, exist_ok=True)
            out = self._run_guard(root, os.path.join(root, "x.txt"))
            self.assertIn("ALLOWED", out)

    def test_write_outside_whitelist_is_denied(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = os.path.join(tmp, "plugindir")
            outside = os.path.join(tmp, "outside")
            os.makedirs(root, exist_ok=True)
            os.makedirs(outside, exist_ok=True)
            out = self._run_guard(root, os.path.join(outside, "x.txt"))
            self.assertIn("DENIED", out)

    def test_subprocess_creation_is_denied(self):
        """插件沙箱禁止创建子进程 / 执行外部命令。"""
        repo = str(Path(__file__).resolve().parent.parent)
        script = (
            "import subprocess,sys\n"
            "sys.path.insert(0, %r)\n"
            "from console import plugin_isolation as piso\n"
            "piso.install_fs_guard({'write': [], 'deny': [],"
            " 'deny_segments': [], 'read_extra': []})\n"
            "try:\n"
            "    subprocess.Popen(['echo', 'hi'])\n"
            "    print('ALLOWED')\n"
            "except PermissionError:\n"
            "    print('DENIED')\n" % (repo,))
        env = dict(os.environ)
        env.pop("PYTHONPATH", None)
        proc = subprocess.run([sys.executable, "-I", "-c", script],
                              capture_output=True, env=env)
        out = (proc.stdout or b"").decode("utf-8", "replace")
        self.assertIn("DENIED", out)


if __name__ == "__main__":
    unittest.main()
