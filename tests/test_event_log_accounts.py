# -*- coding: utf-8 -*-
"""Event log account dimension regression."""
from __future__ import annotations

import os
import sqlite3
import tempfile
import unittest

from console.store import Store


class EventLogAccountTest(unittest.IsolatedAsyncioTestCase):
    async def test_event_log_keeps_account_id(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            st = Store(os.path.join(d, "console.db"))
            await st.start()
            try:
                await st.log_event("im.send.ok", {"peer": "p"},
                                   source="im", account_id="a")
                await st.log_event("im.send.ok", {"peer": "p"},
                                   source="im", account_id="b")
                await st.log_event("legacy", {}, source="test")
                await st.flush()
                rows = st.query(
                    "SELECT topic,account_id FROM event_log ORDER BY id")
                self.assertEqual([(r["topic"], r["account_id"]) for r in rows],
                                 [("im.send.ok", "a"),
                                  ("im.send.ok", "b"),
                                  ("legacy", "")])
            finally:
                await st.close()

    async def test_old_event_log_table_is_migrated(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "console.db")
            con = sqlite3.connect(path)
            con.executescript(
                "CREATE TABLE event_log ("
                "id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL,"
                "topic TEXT NOT NULL, room_id TEXT, payload TEXT NOT NULL,"
                "source TEXT);"
                "INSERT INTO event_log(ts,topic,payload) "
                "VALUES(1.0,'old','{}');")
            con.commit()
            con.close()
            st = Store(path)
            try:
                row = st.query_one("SELECT account_id FROM event_log")
                self.assertEqual(row["account_id"], "")
                cols = [r["name"] for r in st.query(
                    "PRAGMA table_info(event_log)")]
                self.assertIn("account_id", cols)
                idx = [r["name"] for r in st.query(
                    "PRAGMA index_list(event_log)")]
                self.assertIn("ix_evt_account", idx)
            finally:
                st._conn.close()


if __name__ == "__main__":
    unittest.main()
