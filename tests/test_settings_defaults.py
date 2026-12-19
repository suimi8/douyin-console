# -*- coding: utf-8 -*-
"""安全默认值的两个方向性迁移。

F2 (2026-10-21) v2 迁移: 真发/参与类功能默认 ON —— 为「本机单人部署」设计。
   它把存量保守值也主动翻成 ON (allow_write 旧 False 也覆盖)。

V3 (2026-11-05) v3 迁移: **方向相反** —— 多租户 SaaS 定位下, 把危险
   默认值拉回安全。只改「当前存值恰好等于旧(危险)默认」的键, 用户自定义
   值不动; 与 v2 完全同构、同样幂等。

覆盖:
* 全新空库: 默认值即安全组合 (allow_write=False / kill_switch=True /
  mode=draft / auto_reply 关闭 / comment_ai 关闭+需审批+只出草稿);
* v2 迁移: 旧默认存值 -> ON + 审计 (old->new + by) + 幂等;
* v3 迁移: 危险存值 -> 安全 + 审计 + 幂等 + 自定义值不被覆盖;
* security.allow_order 两个迁移都绝不动;
* v3 的迁移方向与 v2 相反 (v2 翻成 ON, v3 翻回 OFF)。
"""
from __future__ import annotations

import json
import os
import tempfile
import unittest

from console import live as livemod
from console.settings import (MIGRATE_BY, MIGRATE_BY_V3, MIGRATE_FLAG_KEY,
                              MIGRATE_FLAG_KEY_V3, Settings, _MIGRATE_ON_V2,
                              _MIGRATE_ON_V3)
from console.store import Store

# v2 的旧默认 (保守) -> 新默认 (ON)
_OLD_DEFAULTS = {
    "cfg.security.allow_write": False,
    "cfg.im.kill_switch": True,
    "cfg.im.auto_reply_enabled": False,
    "cfg.im.mode": "draft",
    "cfg.live.autodm.enabled": False,
    "cfg.live.lottery.enabled": False,
}

_PATHS = {
    "cfg.security.allow_write": ("security.allow_write", True),
    "cfg.im.kill_switch": ("im.kill_switch", False),
    "cfg.im.auto_reply_enabled": ("im.auto_reply_enabled", True),
    "cfg.im.mode": ("im.mode", "auto_full"),
    "cfg.live.autodm.enabled": ("live.autodm.enabled", True),
    "cfg.live.lottery.enabled": ("live.lottery.enabled", True),
}

# v3 的旧默认 (危险) -> 新默认 (安全)
# (P3-9 2026-11-06: 补齐 v2 翻 ON 但 v3 漏收的 3 键)
_DANGEROUS_DEFAULTS = {
    "cfg.security.allow_write": True,
    "cfg.im.kill_switch": False,
    "cfg.im.mode": "auto_full",
    "cfg.im.auto_reply_enabled": True,
    "cfg.live.autodm.enabled": True,
    "cfg.live.lottery.enabled": True,
    "cfg.comment_ai.enabled": True,
    "cfg.comment_ai.dry_run": False,
    "cfg.comment_ai.auto_send": True,
    "cfg.comment_ai.require_approval": False,
}

_V3_PATHS = {
    "cfg.security.allow_write": ("security.allow_write", False),
    "cfg.im.kill_switch": ("im.kill_switch", True),
    "cfg.im.mode": ("im.mode", "draft"),
    "cfg.im.auto_reply_enabled": ("im.auto_reply_enabled", False),
    "cfg.live.autodm.enabled": ("live.autodm.enabled", False),
    "cfg.live.lottery.enabled": ("live.lottery.enabled", False),
    "cfg.comment_ai.enabled": ("comment_ai.enabled", False),
    "cfg.comment_ai.dry_run": ("comment_ai.dry_run", True),
    "cfg.comment_ai.auto_send": ("comment_ai.auto_send", False),
    "cfg.comment_ai.require_approval": ("comment_ai.require_approval", True),
}


class DefaultsBase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.dir = tempfile.mkdtemp(prefix="dy-defv3-")
        self.st = Store(os.path.join(self.dir, "console.db"))
        await self.st.start()
        self.sg = Settings(self.st).load()

    async def asyncTearDown(self):
        await self.st.close()

    async def _flush(self):
        await self.st.flush()

    async def _migrated_events(self):
        await self._flush()
        rows = self.st.query(
            "SELECT payload FROM event_log WHERE topic=?",
            ("settings.defaults_migrated",))
        return [json.loads(r["payload"]) for r in rows]

    async def _events(self, topic):
        await self._flush()
        return self.st.query("SELECT payload FROM event_log WHERE topic=?",
                             (topic,))


class FreshEmptyStoreSafeDefaults(DefaultsBase):
    """全新空库: 默认值必须是**安全**组合 (2026-11-05 起)。"""

    async def test_safe_defaults_combo_and_gates(self):
        sg = self.sg
        # 写操作总开关默认关
        self.assertIs(sg.get("security.allow_write"), False)
        # 私信: 禁止发送 + draft 模式 + 自动回复关
        self.assertIs(sg.get("im.kill_switch"), True)
        self.assertEqual(sg.get("im.mode"), "draft")
        self.assertIs(sg.get("im.auto_reply_enabled"), False)
        # 纯协议发信是危险开关, 默认必须关
        self.assertIs(sg.get("im.allow_protocol_send"), False)
        # 评论 AI: 关 + 只出草稿 + 需人工审批
        self.assertIs(sg.get("comment_ai.enabled"), False)
        self.assertIs(sg.get("comment_ai.dry_run"), True)
        self.assertIs(sg.get("comment_ai.require_approval"), True)
        # 闸门: 写关 -> 发送/下单一律拒
        self.assertFalse(sg.write_allowed())
        self.assertFalse(sg.can_send_im())
        self.assertFalse(sg.order_allowed())   # allow_order 仍默认关

    async def test_live_engine_defaults_unchanged(self):
        # live.* 不在 DEFAULTS 里 (走 cfg. 前缀落库), 其默认值不受本轮收紧影响
        self.assertTrue(livemod.live_cfg(self.sg.get, "autodm")["enabled"])
        self.assertTrue(livemod.live_cfg(self.sg.get, "lottery")["enabled"])

    async def test_danger_switches_flagged_in_panel(self):
        """危险开关必须在设置面板被标 danger, 否则前端不会二次确认。"""
        paths = set()
        for cat in self.sg.as_panel():
            for f in cat["fields"]:
                if f.get("danger"):
                    paths.add(f["path"])
        for p in ("security.allow_write", "security.allow_order",
                  "plugins.full_trust", "im.kill_switch",
                  "im.allow_protocol_send", "comment_ai.enabled",
                  "comment_ai.dry_run", "comment_ai.require_approval"):
            self.assertIn(p, paths, p)


class MigrationV2FlipsOldDefaultsOn(DefaultsBase):
    """v2 迁移语义保持不变 (本机部署定位时翻成 ON)。"""

    async def test_old_defaults_flipped_with_audit(self):
        for key, val in _OLD_DEFAULTS.items():
            await self.st.set_setting(key, val, by="api")
        # 干扰项: 用户自定义值, 不该被碰
        await self.st.set_setting("cfg.room.poll_interval_s", 7.0, by="api")
        await self.st.set_setting("cfg.security.allow_order", False, by="api")
        await self._flush()
        self.assertEqual(self.st.query_one(
            "SELECT COUNT(*) c FROM settings WHERE key=?",
            (MIGRATE_FLAG_KEY,))["c"], 0)

        changes = await self.sg.migrate_defaults_on_v2()
        self.assertEqual(
            [c["path"] for c in changes],
            [p for p, _o, _n in _MIGRATE_ON_V2])
        await self._flush()

        for key, (path, new) in _PATHS.items():
            self.assertEqual(self.st.get_setting(key), new, key)
        self.assertEqual(self.st.get_setting("cfg.security.allow_order"),
                         False)      # 绝不动
        self.assertEqual(self.st.get_setting("cfg.room.poll_interval_s"),
                         7.0)
        self.assertIs(self.st.get_setting(MIGRATE_FLAG_KEY), True)

        rows = await self._migrated_events()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["by"], MIGRATE_BY)
        self.assertEqual(
            rows[0]["changes"],
            [{"path": p, "old": o, "new": n} for p, o, n in _MIGRATE_ON_V2])
        self.assertNotIn("security.allow_order",
                         [c["path"] for c in rows[0]["changes"]])
        for key in _PATHS:
            row = self.st.query_one(
                "SELECT updated_by FROM settings WHERE key=?", (key,))
            self.assertEqual(row["updated_by"], MIGRATE_BY, key)

    async def test_idempotent_second_run_no_duplicate_audit(self):
        for key, val in _OLD_DEFAULTS.items():
            await self.st.set_setting(key, val, by="api")
        await self._flush()
        await self.sg.migrate_defaults_on_v2()
        # 不 flush, 立即重跑: 标记键已随首次迁移强落库, 必须跳过
        second = await self.sg.migrate_defaults_on_v2()
        self.assertEqual(second, [])
        first_changed = await self._events("settings.changed")
        first_migrated = await self._migrated_events()
        self.assertEqual(len(first_migrated), 1)
        self.assertEqual(len(first_changed), 6)

    async def test_custom_values_not_overwritten_allow_order_untouched(self):
        await self.st.set_setting("cfg.im.mode", "auto_whitelist", by="api")
        await self.st.set_setting(
            "cfg.security.allow_write", True, by="confirmed")   # 已是 ON
        await self.st.set_setting("cfg.live.autodm.enabled",
                                  False, by="api")                # 旧默认
        await self.st.set_setting("cfg.security.allow_order", False, by="api")
        await self._flush()
        await self.sg.migrate_defaults_on_v2()
        await self._flush()
        self.assertEqual(self.st.get_setting("cfg.im.mode"),
                         "auto_whitelist")                        # 自定义保留
        self.assertEqual(self.st.get_setting("cfg.live.autodm.enabled"), True)
        # allow_order: 即使被显式存过 False, 迁移也不写它
        row = self.st.query_one(
            "SELECT updated_by FROM settings WHERE key=?",
            ("cfg.security.allow_order",))
        self.assertEqual(row["updated_by"], "api")


class MigrationV3PullsDangerousDefaultsBack(DefaultsBase):
    """v3 迁移: 把危险存值拉回安全 —— 与 v2 方向相反。"""

    async def test_dangerous_defaults_flipped_to_safe_with_audit(self):
        for key, val in _DANGEROUS_DEFAULTS.items():
            await self.st.set_setting(key, val, by="api")
        await self.st.set_setting("cfg.room.poll_interval_s", 7.0, by="api")
        await self.st.set_setting("cfg.security.allow_order", False, by="api")
        await self._flush()
        self.assertEqual(self.st.query_one(
            "SELECT COUNT(*) c FROM settings WHERE key=?",
            (MIGRATE_FLAG_KEY_V3,))["c"], 0)

        changes = await self.sg.migrate_defaults_on_v3()
        self.assertEqual(
            [c["path"] for c in changes],
            [p for p, _o, _n in _MIGRATE_ON_V3])
        await self._flush()

        for key, (path, new) in _V3_PATHS.items():
            self.assertEqual(self.st.get_setting(key), new, key)
        # allow_order 两个迁移都绝不动
        self.assertEqual(self.st.get_setting("cfg.security.allow_order"), False)
        # 无关自定义值不动
        self.assertEqual(self.st.get_setting("cfg.room.poll_interval_s"), 7.0)
        self.assertIs(self.st.get_setting(MIGRATE_FLAG_KEY_V3), True)

        rows = await self._migrated_events()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["by"], MIGRATE_BY_V3)
        self.assertEqual(
            rows[0]["changes"],
            [{"path": p, "old": o, "new": n} for p, o, n in _MIGRATE_ON_V3])
        self.assertNotIn("security.allow_order",
                         [c["path"] for c in rows[0]["changes"]])
        for key in _V3_PATHS:
            row = self.st.query_one(
                "SELECT updated_by FROM settings WHERE key=?", (key,))
            self.assertEqual(row["updated_by"], MIGRATE_BY_V3, key)

        # 迁移后重读生效: 写闸门关, 发送闸门关
        self.assertFalse(self.sg.write_allowed())
        self.assertFalse(self.sg.can_send_im())

    async def test_idempotent_second_run_no_duplicate_audit(self):
        for key, val in _DANGEROUS_DEFAULTS.items():
            await self.st.set_setting(key, val, by="api")
        await self._flush()
        await self.sg.migrate_defaults_on_v3()
        second = await self.sg.migrate_defaults_on_v3()
        self.assertEqual(second, [])
        first_migrated = await self._migrated_events()
        self.assertEqual(len(first_migrated), 1)

    async def test_custom_values_not_overwritten(self):
        # 用户自定义成 auto_whitelist / allow_write=False -> 不动
        await self.st.set_setting("cfg.im.mode", "auto_whitelist", by="api")
        await self.st.set_setting("cfg.security.allow_write", False, by="api")
        await self.st.set_setting("cfg.im.kill_switch", True, by="api")
        await self._flush()
        changes = await self.sg.migrate_defaults_on_v3()
        self.assertEqual(changes, [])
        await self._flush()
        self.assertEqual(self.st.get_setting("cfg.im.mode"), "auto_whitelist")
        self.assertEqual(self.st.get_setting("cfg.security.allow_write"), False)
        self.assertEqual(self.st.get_setting("cfg.im.kill_switch"), True)

    async def test_v3_direction_is_opposite_of_v2(self):
        """v3 的每个键都必须是"放开值 -> 保守值"。

        kill_switch 语义是反的 (True = 禁止发送), 所以布尔方向与其他键
        相反 —— 这里按每个键的语义单独断言, 不做通用布尔取反。
        comment_ai.* 从未出现在 v2 里 (v2 只覆盖 im/security/live),
        所以不与 v2 做配对, 直接断言它的目标值是保守值。
        """
        expected = {
            "security.allow_write": (True, False),   # 写总开关: 开 -> 关
            "im.kill_switch": (False, True),         # 禁止发送: 关 -> 开
            "im.mode": ("auto_full", "draft"),       # 全自动 -> 草稿
            "im.auto_reply_enabled": (True, False),  # P3-9: 自动回复收回
            "live.autodm.enabled": (True, False),    # P3-9: 直播自动私信收回
            "live.lottery.enabled": (True, False),   # P3-9: 直播抽奖收回
            "comment_ai.enabled": (True, False),
            "comment_ai.dry_run": (False, True),
            "comment_ai.auto_send": (True, False),
            "comment_ai.require_approval": (False, True),
        }
        self.assertEqual(
            {p: (o, n) for p, o, n in _MIGRATE_ON_V3}, expected)
        # v3 与 v2 在重叠键上方向相反 (kill_switch 端点互换)
        v2_by_path = {p: (o, n) for p, o, n in _MIGRATE_ON_V2}
        for path in ("security.allow_write", "im.kill_switch", "im.mode",
                     "im.auto_reply_enabled", "live.autodm.enabled",
                     "live.lottery.enabled"):
            self.assertIn(path, v2_by_path, path)   # P3-9: v2/v3 必须成对出现
            v2_old, v2_new = v2_by_path[path]
            v3_old, v3_new = expected[path]
            self.assertEqual(v3_old, v2_new, path)   # v3 接着 v2 之后跑
            self.assertEqual(v3_new, v2_old, path)   # 完全反向


if __name__ == "__main__":
    unittest.main()
