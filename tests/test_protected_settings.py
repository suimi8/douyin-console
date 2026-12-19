# -*- coding: utf-8 -*-
"""P1-10 (2026-11-06) 修复回归: 受保护设置 + 危险方向二次确认。

审计发现的两条绕过链, 这里各给一组断言:
1. 插件链路: 持 settings:write 的插件经 ctx.set_setting 写危险键 —— 现在
   guard_setting 层 (PROTECTED_SETTINGS) 必须全部拒绝;
2. 直达链路: 绕过 ctx 直调 Settings.set —— 危险方向按 (path, 新值) 判定
   (不再按调用方字符串), 插件 by 前缀直接抛异常 (纵深), 其它后台调用方
   必须显式确认 (by="confirmed", 即 API 面板 confirm=true 的既有方式)。

红线: 全程不触发真实 IM/评论发送 (conftest.py 拦截出网), 只动设置位。
"""
from __future__ import annotations

import os
import tempfile
import unittest

from console.events import EventBus
from console.plugin_host import PluginManager, PluginPermissionError
from console.plugin_manifest import PROTECTED_SETTINGS
from console.settings import (DANGEROUS_TARGETS, MIGRATE_BY, DEFAULTS,
                              DangerousSettingDenied, Settings)
from console.store import Store

# P1-10 点名的 12 个保护键 (im.* 5 + comment_ai.* 3 + plugins.* 4)
_PROTECTED_KEYS = (
    "im.kill_switch",
    "im.allow_protocol_send",
    "im.mode",
    "im.auto_reply_enabled",
    "im.auto_reply_dry_run",
    "comment_ai.enabled",
    "comment_ai.dry_run",
    "comment_ai.require_approval",
    "plugins.install_dir",
    "plugins.market_dir",
    "plugins.market_index_url",
    "plugins.allow_remote_index",
)

# 每个危险键的 (危险方向值, 安全方向值); im.mode 的安全方向是 draft
_SAFE_VALUE = {
    "security.allow_write": False,
    "security.allow_order": False,
    "plugins.full_trust": False,
    "im.allow_protocol_send": False,
    "im.auto_reply_enabled": False,
    "comment_ai.enabled": False,
    "im.kill_switch": True,
    "im.auto_reply_dry_run": True,
    "comment_ai.dry_run": True,
    "comment_ai.require_approval": True,
    "im.mode": "draft",
}

# 插件合法配置面 (无害键): 不在保护清单, 插件应可写
_HARMLESS_KEYS = ("im.rate_limit_per_min", "im.auto_reply_persona",
                  "comment_ai.persona", "plugins.enabled",
                  "plugins.hook_timeout_s")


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


class Harness(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.dir = tempfile.mkdtemp(prefix="dy-protset-")
        self.st = Store(os.path.join(self.dir, "console.db"))
        await self.st.start()
        self.sg = Settings(self.st).load()
        self.pm = PluginManager(self.st, self.sg, EventBus(), _FakeSupervisor(),
                                install_dir=self.dir)

    async def asyncTearDown(self):
        await self.st.close()


class GuardSettingBlocksProtected(Harness):
    """层 1: 插件上下文的 guard_setting 必须拦下全部受保护键。"""

    async def test_guard_blocks_all_protected_keys(self):
        for path in _PROTECTED_KEYS + ("security.allow_write",
                                       "security.allow_order",
                                       "security.audit_all_events",
                                       "security.custom_anything",
                                       "plugins.full_trust"):
            with self.assertRaises(PluginPermissionError, msg=path):
                self.pm.guard_setting("p1.x", path)

    async def test_guard_allows_harmless_keys(self):
        """保护清单用具体键而非整段前缀: 无害键仍归插件合法配置面。"""
        for path in _HARMLESS_KEYS:
            self.pm.guard_setting("p1.x", path)  # 不抛即通过

    async def test_protected_list_completeness(self):
        for path in _PROTECTED_KEYS:
            self.assertIn(path, PROTECTED_SETTINGS, path)

    async def test_protected_keys_exist_in_defaults_safe_side(self):
        """防键名拼错: 12 键必须真实存在于 DEFAULTS 且默认落在安全方向。

        plugins.install_dir/market_dir/market_index_url 是路径/URL 类键,
        没有布尔"方向"语义, 只断言存在; 有方向语义的键 (在 DANGEROUS_TARGETS
        里) 断言默认值不在危险方向集合中。
        """
        for path in _PROTECTED_KEYS:
            cat, key = path.split(".", 1)
            self.assertIn(key, DEFAULTS.get(cat, {}), path)
            if path in DANGEROUS_TARGETS:
                self.assertNotIn(DEFAULTS[cat][key],
                                 DANGEROUS_TARGETS[path], path)


class DangerousDirectionConfirm(Harness):
    """层 2: Settings.set 按 (path, 新值) 危险方向判定, 不按调用方字符串。"""

    async def test_background_cannot_close_kill_switch_without_confirm(self):
        r = await self.sg.set("im.kill_switch", False, by="background_xxx")
        self.assertFalse(r["ok"])
        self.assertIn("confirm=true", r["hint"])
        # 值必须保持默认的 True (熔断仍开)
        self.assertIs(self.sg.get("im.kill_switch"), True)

    async def test_confirmed_by_flips_kill_switch_off(self):
        """by="confirmed" 是 API 面板 confirm=true 的既有确认方式。"""
        r = await self.sg.set("im.kill_switch", False, by="confirmed")
        self.assertTrue(r["ok"])
        self.assertIs(self.sg.get("im.kill_switch"), False)

    async def test_api_without_confirm_still_rejected(self):
        """by="api" 维持现有确认语义 (危险方向时要求 confirm=true)。"""
        r = await self.sg.set("security.allow_write", True, by="api")
        self.assertFalse(r["ok"])
        self.assertIn("confirm=true", r["hint"])

    async def test_idempotent_reset_not_blocked(self):
        """幂等重设 (当前值已等于新值) 不拦 —— 重放同一个值没有新增风险。"""
        self.assertTrue(
            (await self.sg.set("im.kill_switch", False, by="confirmed"))["ok"])
        r = await self.sg.set("im.kill_switch", False, by="background_xxx")
        self.assertTrue(r["ok"])
        r = await self.sg.set("im.kill_switch", False, by="api")
        self.assertTrue(r["ok"])

    async def test_safe_direction_needs_no_confirm(self):
        """安全方向 (开熔断/关真发) 任何调用方都放行。"""
        # 先把值翻到危险态, 再用 background 调用方拉回安全方向
        await self.sg.set("im.kill_switch", False, by="confirmed")
        await self.sg.set("im.mode", "auto_full", by="confirmed")
        await self.sg.set("comment_ai.enabled", True, by="confirmed")
        self.assertTrue(
            (await self.sg.set("im.kill_switch", True, by="background_xxx"))["ok"])
        self.assertTrue(
            (await self.sg.set("im.mode", "draft", by="background_xxx"))["ok"])
        self.assertTrue(
            (await self.sg.set("comment_ai.enabled", False, by="api"))["ok"])

    async def test_every_dangerous_direction_requires_confirm(self):
        """危险方向全表: background 未确认必拒; confirmed 必放。"""
        for path, targets in DANGEROUS_TARGETS.items():
            for target in targets:
                r = await self.sg.set(path, target, by="background_xxx")
                self.assertFalse(r["ok"], "%s -> %r" % (path, target))
                ok = await self.sg.set(path, target, by="confirmed")
                self.assertTrue(ok["ok"], "%s -> %r" % (path, target))
                self.assertEqual(self.sg.get(path), target, path)

    async def test_migration_by_bypasses_confirm(self):
        """内部一次性迁移 (MIGRATE_BY) 豁免: v2 迁移必须能翻危险方向。"""
        r = await self.sg.set("im.kill_switch", False, by=MIGRATE_BY)
        self.assertTrue(r["ok"])
        self.assertIs(self.sg.get("im.kill_switch"), False)
        # 恢复安全值, 免得影响同用例内后续断言
        self.assertTrue(
            (await self.sg.set("im.kill_switch", True, by=MIGRATE_BY))["ok"])


class PluginDirectCallDepthDefense(Harness):
    """纵深: 绕过 ctx 直调 Settings.set 的 plugin: 调用方也被拒。"""

    async def test_plugin_by_cannot_write_dangerous_direction(self):
        with self.assertRaises(DangerousSettingDenied):
            await self.sg.set("im.kill_switch", False, by="plugin:evil")

    async def test_plugin_by_cannot_write_protected_non_direction_key(self):
        """install_dir 不在危险方向表, 但在 PROTECTED_SETTINGS: 同样拒绝。"""
        with self.assertRaises(DangerousSettingDenied):
            await self.sg.set("plugins.install_dir", "C:/evil", by="plugin:evil")
        with self.assertRaises(DangerousSettingDenied):
            await self.sg.set("plugins.market_index_url",
                              "http://evil.local/i.json", by="plugin:evil")

    async def test_plugin_by_can_write_harmless_keys(self):
        for path, val in (("im.rate_limit_per_min", 5),
                          ("comment_ai.persona", "x"),):
            r = await self.sg.set(path, val, by="plugin:p1.x")
            self.assertTrue(r["ok"], path)

    async def test_plugin_config_prefix_not_confused_with_plugin_by(self):
        """API 插件配置面 by="plugin-config:<id>" 不是插件调用方, 不得误伤。"""
        self.assertFalse("plugin-config:x".startswith("plugin:"))


if __name__ == "__main__":
    unittest.main()