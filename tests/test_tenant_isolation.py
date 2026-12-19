# -*- coding: utf-8 -*-
"""数据层多租户隔离。

背景: 44 张表原本**全部没有 owner 列** —— 任何登录租户查询数据表都拿到
全量数据 (含他人私信原文)。修复分两层:

  * 带 account_id 列的表 → 按本租户名下账号过滤;
  * 不带 account_id 的 PII 表 → 新增 owner_id 列, 按属主过滤。

本文件覆盖:
  1. 非 admin 只能看到自己账号的数据
  2. 看不到别人的账号数据
  3. admin 看全量
  4. 无账号的租户 → 返回空集 (不是全量!)
  5. owner_id 表的跨租户不可见
  6. 系统表 (settings/plugins) 不受影响
  7. 过滤不会破坏 ORDER BY / GROUP BY / LIMIT 语义
  8. SQL 注入尝试 (参数化绑定) 不会绕过过滤
"""
from __future__ import annotations

import os
import tempfile
import unittest

from console.store import Store, TenantScope


class TenantIsolationBase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.dir = tempfile.mkdtemp(prefix="dy-tenant-")
        self.st = Store(os.path.join(self.dir, "console.db"))
        await self.st.start()

    async def asyncTearDown(self):
        self.st.clear_tenant_scope()
        await self.st.close()

    def _scope(self, account_ids, owner_id="tenant-a", is_admin=False):
        self.st.set_tenant_scope(TenantScope(
            account_ids=tuple(account_ids),
            owner_id=owner_id,
            is_admin=is_admin,
        ))

    async def _seed(self):
        """写入两个租户的数据。"""
        await self.st.submit(
            "INSERT INTO room_samples(account_id,room_id,ts,online_user_count) "
            "VALUES(__PH__)", ("acct-a", "room-1", 1000.0, 10))
        await self.st.submit(
            "INSERT INTO room_samples(account_id,room_id,ts,online_user_count) "
            "VALUES(__PH__)", ("acct-b", "room-2", 2000.0, 20))
        # im_conversations.synced_at 是 NOT NULL 且无默认值 —— 必须给,
        # 否则插入失败, 而写入队列会把异常吞掉 (静默丢数据)。
        await self.st.submit(
            "INSERT INTO im_conversations"
            "(account_id,conversation_id,peer_uid,synced_at) "
            "VALUES(__PH__)", ("acct-a", "conv-a", "peer-a", 1000.0))
        await self.st.submit(
            "INSERT INTO im_conversations"
            "(account_id,conversation_id,peer_uid,synced_at) "
            "VALUES(__PH__)", ("acct-b", "conv-b", "peer-b", 2000.0))
        await self.st.flush()


class AccountScopedTables(TenantIsolationBase):
    """带 account_id 列的表: 按租户名下账号过滤。"""

    async def test_own_data_visible(self):
        await self._seed()
        self._scope(["acct-a"])
        rows = self.st.query("SELECT account_id, room_id FROM room_samples")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["account_id"], "acct-a")

    async def test_other_tenant_data_hidden(self):
        await self._seed()
        self._scope(["acct-b"])
        rows = self.st.query("SELECT account_id, room_id FROM room_samples")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["account_id"], "acct-b")

    async def test_admin_sees_everything(self):
        await self._seed()
        self._scope(["acct-a"], is_admin=True)
        rows = self.st.query("SELECT account_id FROM room_samples")
        self.assertEqual(len(rows), 2)

    async def test_tenant_with_no_accounts_gets_empty_not_everything(self):
        """★ 最关键的一条: 没有账号的租户必须拿到空集, 不能退化成全量。"""
        await self._seed()
        self._scope([])
        rows = self.st.query("SELECT account_id FROM room_samples")
        self.assertEqual(rows, [], "无账号租户看到 %d 行 —— 隔离失效!" % len(rows))
        rows2 = self.st.query("SELECT conversation_id FROM im_conversations")
        self.assertEqual(rows2, [])

    async def test_no_scope_means_no_filter(self):
        """进程级操作 (启动自愈 / 后台任务) 不带租户上下文 → 不过滤。"""
        await self._seed()
        self.st.clear_tenant_scope()
        rows = self.st.query("SELECT account_id FROM room_samples")
        self.assertEqual(len(rows), 2)

    async def test_multiple_accounts_same_tenant(self):
        await self._seed()
        await self.st.submit(
            "INSERT INTO room_samples(account_id,room_id,ts) VALUES(__PH__)",
            ("acct-a2", "room-3", 3000.0))
        await self.st.submit(
            "INSERT INTO room_samples(account_id,room_id,ts) VALUES(__PH__)",
            ("acct-b", "room-4", 4000.0))
        await self.st.flush()
        self._scope(["acct-a", "acct-a2"])
        rows = self.st.query("SELECT account_id FROM room_samples ORDER BY ts")
        self.assertEqual([r["account_id"] for r in rows], ["acct-a", "acct-a2"])


class OwnerScopedTables(TenantIsolationBase):
    """不含 account_id 的 PII 表: 新增 owner_id 列, 按属主过滤。"""

    async def test_owner_scoped_write_and_read(self):
        self._scope(["acct-a"], owner_id="tenant-a")
        await self.st.library_upsert("video", "aweme-1", "标题", {"x": 1})
        await self.st.flush()
        rows = self.st.query("SELECT kind,item_id,owner_id FROM library_items")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["owner_id"], "tenant-a")

        # 换租户 → 看不到
        self._scope(["acct-a"], owner_id="tenant-b")
        rows_b = self.st.query("SELECT kind,item_id FROM library_items")
        self.assertEqual(rows_b, [], "跨租户读到了别人的 library_items")

    async def test_same_item_id_two_tenants_coexist(self):
        """联合唯一 (owner_id,kind,item_id): 两租户存同一 aweme_id 不互相覆盖。"""
        self._scope(["acct-a"], owner_id="tenant-a")
        await self.st.library_upsert("video", "same-id", "甲的作品", {"v": "a"})
        await self.st.flush()
        self._scope(["acct-b"], owner_id="tenant-b")
        await self.st.library_upsert("video", "same-id", "乙的作品", {"v": "b"})
        await self.st.flush()

        self._scope(["acct-a"], owner_id="tenant-a")
        a = self.st.query("SELECT title FROM library_items")
        self.assertEqual([r["title"] for r in a], ["甲的作品"])
        self._scope(["acct-b"], owner_id="tenant-b")
        b = self.st.query("SELECT title FROM library_items")
        self.assertEqual([r["title"] for r in b], ["乙的作品"])

    async def test_ai_chat_messages_owner_scoped(self):
        self._scope(["acct-a"], owner_id="tenant-a")
        await self.st.ai_chat_append("k1", "user", "甲的私密对话")
        await self.st.flush()
        self._scope(["acct-a"], owner_id="tenant-b")
        rows = self.st.query("SELECT content FROM ai_chat_messages")
        self.assertEqual(rows, [])


class SystemTablesUnaffected(TenantIsolationBase):
    """系统/共享表永远不过滤。"""

    async def test_settings_not_filtered(self):
        await self.st.set_setting("security.allow_write", False, by="test")
        await self.st.flush()
        self._scope(["acct-a"])
        self.assertIs(self.st.get_setting("security.allow_write"), False)
        self.assertIsNotNone(self.st.get_setting("security.allow_write"))

    async def test_admin_only_tables_unfiltered(self):
        """users / audit_logs 是平台级表, 不按租户过滤。

        注意: 这两张表由 audit_log.py / user_auth.py 各自建表, 不在
        store.py 的 SCHEMA 里, 所以临时库里可能不存在 —— 存在才断言。
        """
        self._scope(["acct-a"])
        cols = self.st._cols_of("audit_logs")
        if not cols:
            self.skipTest("audit_logs 表不在 store 的 SCHEMA 中")
        rows = self.st.query("SELECT COUNT(*) c FROM audit_logs")
        self.assertEqual(len(rows), 1)


class SqlRewriteRobustness(TenantIsolationBase):
    """过滤不能破坏既有 SQL 语义, 也不能被注入绕过。"""

    async def test_order_by_limit_preserved(self):
        """★ ORDER BY + LIMIT 必须在过滤**之后**生效。

        若把过滤包在语句外层, LIMIT 会先截断未过滤的行 → 结果不完整。
        """
        for i in range(5):
            await self.st.submit(
                "INSERT INTO room_samples(account_id,room_id,ts) VALUES(__PH__)",
                ("acct-a", "r%d" % i, 1000.0 + i))
        for i in range(5):
            await self.st.submit(
                "INSERT INTO room_samples(account_id,room_id,ts) VALUES(__PH__)",
                ("acct-b", "x%d" % i, 2000.0 + i))
        await self.st.flush()

        self._scope(["acct-a"])
        rows = self.st.query(
            "SELECT room_id, ts FROM room_samples ORDER BY ts DESC LIMIT 3")
        self.assertEqual(len(rows), 3)
        for r in rows:
            self.assertTrue(r["room_id"].startswith("r"),
                            "LIMIT 截到了未过滤的行: %r" % (dict(r),))

    async def test_group_by_preserved(self):
        await self._seed()
        self._scope(["acct-a"])
        rows = self.st.query(
            "SELECT account_id, COUNT(*) c FROM room_samples GROUP BY account_id")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["account_id"], "acct-a")
        self.assertEqual(rows[0]["c"], 1)

    async def test_join_across_tables_filtered(self):
        await self._seed()
        self._scope(["acct-a"])
        # 用 account_id 做 JOIN 键, 避免 room_id 列名歧义
        rows = self.st.query(
            "SELECT s.room_id, c.conversation_id FROM room_samples s "
            "JOIN im_conversations c ON c.account_id = s.account_id")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["room_id"], "room-1")

    async def test_parameterized_values_not_interpolated(self):
        """过滤参数必须走 ? 绑定, 不能把值拼进 SQL。"""
        await self._seed()
        self._scope(["acct-a"])
        # 试图用 account_id 参数绕过: 传别人的账号 id 也拿不到
        rows = self.st.query(
            "SELECT room_id FROM room_samples WHERE account_id = ?",
            ("acct-b",))
        self.assertEqual(rows, [])

    async def test_write_statement_passes_through(self):
        """写语句不做改写 (否则会破坏 INSERT/UPDATE 的参数绑定)。

        注意语义: **写**路径不受租户过滤 (写隔离由调用方保证),
        但**读**路径受过滤 —— 所以 UPDATE 确实生效了, 只是随后
        按 tenant-a 的作用域读不到 acct-b 那行。
        """
        await self._seed()
        self._scope(["acct-a"])
        await self.st.submit(
            "UPDATE room_samples SET online_user_count=999 "
            "WHERE account_id='acct-b'", ())
        await self.st.flush()
        # 读路径受过滤: acct-b 的行对 acct-a 不可见
        rows = self.st.query(
            "SELECT online_user_count FROM room_samples WHERE account_id='acct-b'")
        self.assertEqual(len(rows), 0)
        # 切到能看到它的作用域, 确认写入真的生效了
        self._scope(["acct-b"])
        rows_b = self.st.query(
            "SELECT online_user_count FROM room_samples WHERE account_id='acct-b'")
        self.assertEqual(len(rows_b), 1)
        self.assertEqual(rows_b[0]["online_user_count"], 999)

    async def test_query_one_respects_filter(self):
        await self._seed()
        self._scope(["acct-a"])
        row = self.st.query_one(
            "SELECT account_id FROM room_samples ORDER BY ts LIMIT 1")
        self.assertEqual(row["account_id"], "acct-a")
        self._scope([])
        self.assertIsNone(
            self.st.query_one("SELECT account_id FROM room_samples LIMIT 1"))


class ScopeLifecycle(TenantIsolationBase):
    """租户上下文是请求级的 —— 设置与清除必须成对。"""

    async def test_clear_resets(self):
        await self._seed()
        self._scope(["acct-a"])
        self.assertEqual(len(self.st.query("SELECT 1 FROM room_samples")), 1)
        self.st.clear_tenant_scope()
        self.assertEqual(len(self.st.query("SELECT 1 FROM room_samples")), 2)

    async def test_scope_property_readable(self):
        self.assertIsNone(self.st.tenant_scope)
        self._scope(["acct-a"], owner_id="tenant-a")
        sc = self.st.tenant_scope
        self.assertIsNotNone(sc)
        self.assertEqual(sc.account_ids, ("acct-a",))
        self.assertEqual(sc.owner_id, "tenant-a")
        self.assertFalse(sc.is_admin)


if __name__ == "__main__":
    unittest.main()
