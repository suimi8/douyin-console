# -*- coding: utf-8 -*-
"""IM 会话置顶 / 静音 / 超期隐藏的持久化与查询测试."""
from __future__ import annotations

import os
import sqlite3
import tempfile
import time
import unittest

from console.im import IMClient, f_msg, f_str, f_varint
from console.store import Store


class ImPinnedStoreTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "console.db")
        self.st = Store(self.path)
        await self.st.start()
        self.account = "acct-test"
        self.now = time.time()

    async def asyncTearDown(self):
        await self.st.close()
        self.tmp.cleanup()

    async def _write_conv(self, cid: str, **extra):
        row = {
            "conversation_id": cid,
            "update_time": self.now - 2 * 86400,
            "create_time": self.now - 3 * 86400,
        }
        row.update(extra)
        await self.st.write_im_conversations(self.account, [row])
        await self.st.flush()

    async def _write_msg(self, cid: str, mid: str, days_old: float):
        await self.st.write_im_messages(self.account, [{
            "server_message_id": mid,
            "conversation_id": cid,
            "create_time": (self.now - days_old * 86400) * 1000.0,
        }])
        await self.st.flush()

    async def test_schema_and_write_setting_columns(self):
        cols = {r["name"] for r in self.st.query(
            "PRAGMA table_info(im_conversations)")}
        self.assertTrue({"pinned", "pinned_at", "muted", "favorite"} <= cols)

        pinned_at = self.now - 123
        await self._write_conv(
            "c1", pinned=True, pinned_at=pinned_at, muted=1, favorite=1)
        row = self.st.query_one(
            "SELECT pinned, pinned_at, muted, favorite FROM im_conversations "
            "WHERE account_id=? AND conversation_id=?",
            (self.account, "c1"))
        self.assertEqual(row["pinned"], 1)
        self.assertAlmostEqual(row["pinned_at"], pinned_at)
        self.assertEqual(row["muted"], 1)
        self.assertEqual(row["favorite"], 1)

        # 服务端未下发 setting：新行 pinned 仍是旧库兼容的默认 0。
        await self._write_conv("c2", pinned=None, muted=None, favorite=None)
        row2 = self.st.query_one(
            "SELECT pinned, pinned_at FROM im_conversations "
            "WHERE account_id=? AND conversation_id=?",
            (self.account, "c2"))
        self.assertEqual(row2["pinned"], 0)
        self.assertIsNone(row2["pinned_at"])

    async def test_legacy_rows_get_default_pin(self):
        legacy_path = os.path.join(self.tmp.name, "legacy.db")
        conn = sqlite3.connect(legacy_path)
        conn.execute(
            "CREATE TABLE im_conversations ("
            "account_id TEXT NOT NULL, conversation_id TEXT NOT NULL,"
            "peer_uid TEXT, peer_sec_uid TEXT, conversation_short_id INTEGER,"
            "conv_type INTEGER, ext TEXT, create_time REAL, update_time REAL,"
            "synced_at REAL NOT NULL, nickname TEXT, avatar TEXT,"
            "profile_at REAL, PRIMARY KEY(account_id, conversation_id))")
        conn.execute(
            "INSERT INTO im_conversations(account_id, conversation_id, "
            "synced_at) VALUES ('acct-test', 'legacy-conv', ?)", (self.now,))
        conn.commit()
        conn.close()

        st = Store(legacy_path)
        try:
            row = st.query_one(
                "SELECT pinned, pinned_at, muted, favorite "
                "FROM im_conversations WHERE conversation_id='legacy-conv'")
            self.assertEqual(row["pinned"], 0)
            self.assertIsNone(row["pinned_at"])
            self.assertIsNone(row["muted"])
            self.assertIsNone(row["favorite"])
        finally:
            await st.close()

    async def test_resync_none_preserves_pin_and_false_clears(self):
        pinned_at = self.now - 500
        await self._write_conv(
            "c1", pinned=True, pinned_at=pinned_at, muted=1, favorite=1)

        await self._write_conv("c1", pinned=None, muted=None, favorite=None)
        row = self.st.query_one(
            "SELECT pinned, pinned_at, muted, favorite FROM im_conversations "
            "WHERE account_id=? AND conversation_id=?",
            (self.account, "c1"))
        self.assertEqual(row["pinned"], 1)
        self.assertAlmostEqual(row["pinned_at"], pinned_at)
        self.assertEqual(row["muted"], 1)
        self.assertEqual(row["favorite"], 1)

        await self._write_conv("c1", pinned=False)
        row = self.st.query_one(
            "SELECT pinned FROM im_conversations "
            "WHERE account_id=? AND conversation_id=?",
            (self.account, "c1"))
        self.assertEqual(row["pinned"], 0)

    async def test_inactive_filter_and_order(self):
        await self._write_conv(
            "old", update_time=self.now - 90 * 86400)
        await self._write_conv(
            "recent", update_time=self.now - 10 * 86400)
        await self._write_conv(
            "pinned-old", pinned=True, pinned_at=self.now - 1000,
            update_time=self.now - 120 * 86400)
        await self._write_msg("old", "m-old", 40)
        await self._write_msg("recent", "m-recent", 2)
        await self._write_msg("pinned-old", "m-pinned", 80)

        visible = self.st.im_conversations(self.account)
        self.assertEqual([r["conversation_id"] for r in visible],
                         ["pinned-old", "recent"])
        self.assertEqual(self.st.im_conversations_hidden_count(
            self.account, 30), 1)
        self.assertAlmostEqual(visible[0]["last_active_at"],
                               (self.now - 80 * 86400), delta=2)
        self.assertAlmostEqual(visible[1]["last_active_at"],
                               (self.now - 2 * 86400), delta=2)

        all_rows = self.st.im_conversations(self.account, inactive_days=0)
        self.assertEqual([r["conversation_id"] for r in all_rows],
                         ["pinned-old", "recent", "old"])
        self.assertEqual(self.st.im_conversations_hidden_count(
            self.account, 0), 0)

    async def test_set_pin_and_hidden_count(self):
        await self._write_conv("old", update_time=self.now - 60 * 86400)
        self.assertEqual(self.st.im_conversations_hidden_count(
            self.account, 30), 1)

        self.assertTrue(await self.st.set_im_conv_pinned(
            self.account, "old", True))
        row = self.st.query_one(
            "SELECT pinned, pinned_at FROM im_conversations "
            "WHERE account_id=? AND conversation_id=?",
            (self.account, "old"))
        self.assertEqual(row["pinned"], 1)
        self.assertIsNotNone(row["pinned_at"])
        self.assertEqual(self.st.im_conversations_hidden_count(
            self.account, 30), 0)
        self.assertEqual(
            [r["conversation_id"] for r in self.st.im_conversations(
                self.account)],
            ["old"])

        self.assertTrue(await self.st.set_im_conv_pinned(
            self.account, "old", False))
        row = self.st.query_one(
            "SELECT pinned, pinned_at FROM im_conversations "
            "WHERE account_id=? AND conversation_id=?",
            (self.account, "old"))
        self.assertEqual(row["pinned"], 0)
        self.assertIsNone(row["pinned_at"])
        self.assertEqual(self.st.im_conversations_hidden_count(
            self.account, 30), 1)
        self.assertFalse(await self.st.set_im_conv_pinned(
            self.account, "missing", True))

    def test_norm_conv_parses_setting_info(self):
        client = IMClient({}, self_uid="1")
        setting = (f_varint(6, 1) + f_varint(7, 1) + f_varint(11, 1)
                   + f_varint(12, 1700000000123))
        # 也覆盖 _conv_item_dict: conv_id 字符串与 #51 嵌套设置都不能被破坏。
        raw = IMClient._conv_item_dict(
            f_str(1, "0:1:1:2") + f_varint(2, 1234567890123456789)
            + f_msg(51, setting))
        conv = client._norm_conv(raw)
        self.assertEqual(conv["conversation_id"], "0:1:1:2")
        self.assertTrue(conv["pinned"])
        self.assertAlmostEqual(conv["pinned_at"], 1700000000.123)
        self.assertEqual(conv["muted"], 1)
        self.assertEqual(conv["favorite"], 1)

        missing = client._norm_conv({
            1: "0:1:1:2",
            6: {1: [{1: "2"}]},
            50: {12: "1"},
        })
        self.assertIsNone(missing["pinned"])
        self.assertIsNone(missing["pinned_at"])
        self.assertIsNone(missing["muted"])
        self.assertIsNone(missing["favorite"])


if __name__ == "__main__":
    unittest.main()
