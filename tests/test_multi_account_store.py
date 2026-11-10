# -*- coding: utf-8 -*-
"""SQLite 账号维度隔离与旧库迁移回归。"""
from __future__ import annotations

import os
import sqlite3
import tempfile
import unittest

from console.store import Store

OLD_SCHEMA = """
CREATE TABLE room_samples (
    room_id TEXT NOT NULL, ts REAL NOT NULL, title TEXT, anchor_id TEXT,
    anchor_name TEXT, status INTEGER, online_user_count INTEGER,
    online_bucket TEXT, stat_unlabeled_6 INTEGER, danmaku_total INTEGER,
    danmaku_speech INTEGER, danmaku_rate_per_min REAL,
    unique_speakers INTEGER, show_cart INTEGER, like_count INTEGER,
    PRIMARY KEY (room_id, ts)
);
CREATE TABLE danmaku (
    room_id TEXT NOT NULL, msg_id TEXT NOT NULL, ts REAL NOT NULL,
    user_id TEXT, nickname TEXT, content TEXT,
    is_lottery INTEGER NOT NULL DEFAULT 0, tokens TEXT,
    PRIMARY KEY (room_id, msg_id)
);
CREATE TABLE gift_events (
    room_id TEXT NOT NULL, ts REAL NOT NULL, token TEXT NOT NULL,
    gift_name TEXT, gift_id INTEGER, diamond_count INTEGER,
    diamond_total INTEGER, nickname TEXT, user_id TEXT,
    PRIMARY KEY (room_id, ts, token, user_id)
);
CREATE TABLE rank_snapshots (
    room_id TEXT NOT NULL, rank_type TEXT NOT NULL, collected_at REAL NOT NULL,
    rank_index INTEGER, user_id TEXT, nickname TEXT, score REAL,
    display_id TEXT, sec_uid TEXT, raw TEXT,
    PRIMARY KEY (room_id, rank_type, collected_at, user_id)
);
CREATE TABLE lottery_snapshots (
    room_id TEXT NOT NULL, lottery_id TEXT NOT NULL,
    collected_at REAL NOT NULL, status INTEGER, start_time REAL,
    draw_time REAL, count_down INTEGER, candidate_num INTEGER,
    my_has_command INTEGER, my_is_watching INTEGER, my_has_follow INTEGER,
    my_has_gift INTEGER, raw TEXT,
    PRIMARY KEY (room_id, lottery_id, collected_at)
);
CREATE TABLE room_1m (
    room_id TEXT NOT NULL, bucket INTEGER NOT NULL,
    online_avg REAL, online_max INTEGER, online_min INTEGER,
    online_samples INTEGER, danmaku_total INTEGER, danmaku_speech INTEGER,
    unique_speakers INTEGER, gift_diamond_total INTEGER,
    PRIMARY KEY (room_id, bucket)
);
CREATE TABLE cursors (
    key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at REAL NOT NULL
);
"""

ACCOUNT_TABLES = ("room_samples", "danmaku", "gift_events",
                  "rank_snapshots", "lottery_snapshots", "room_1m",
                  "cursors")


def _make_old_db(path: str) -> None:
    con = sqlite3.connect(path)
    try:
        con.executescript(OLD_SCHEMA)
        con.execute(
            "INSERT INTO room_samples(room_id,ts,title) VALUES('r',60,'old')")
        con.execute(
            "INSERT INTO danmaku(room_id,msg_id,ts,content) "
            "VALUES('r','m',60,'old')")
        con.execute(
            "INSERT INTO gift_events(room_id,ts,token,gift_name,user_id) "
            "VALUES('r',60,'t','gift','u')")
        con.execute(
            "INSERT INTO rank_snapshots(room_id,rank_type,collected_at,"
            "user_id,nickname) VALUES('r','rt',60,'u','old')")
        con.execute(
            "INSERT INTO lottery_snapshots(room_id,lottery_id,collected_at) "
            "VALUES('r','l',60)")
        con.execute("INSERT INTO room_1m(room_id,bucket) VALUES('r',60)")
        con.execute(
            "INSERT INTO cursors(key,value,updated_at) VALUES('k','{}',60)")
        con.commit()
    finally:
        con.close()


def _pk_columns(st: Store, table: str) -> tuple:
    info = st.query("PRAGMA table_info(%s)" % table)
    return tuple(r["name"] for r in sorted(
        (r for r in info if r["pk"]), key=lambda r: r["pk"]))


class MultiAccountStoreTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "console.db")

    async def asyncTearDown(self) -> None:
        self.tmp.cleanup()

    async def test_two_accounts_do_not_overwrite_each_other(self) -> None:
        st = Store(self.path)
        await st.start()
        try:
            for aid in ("a", "b"):
                await st.write_room_sample({
                    "account_id": aid, "room_id": "r", "ts": 60.0,
                    "title": "title-" + aid})
                await st.write_danmaku([{
                    "account_id": aid, "room_id": "r", "msg_id": "m",
                    "ts": 60.0, "content": "dmk-" + aid}])
                await st.write_gift_events([{
                    "account_id": aid, "room_id": "r", "ts": 60.0,
                    "token": "t", "gift_name": "gift", "user_id": "u",
                    "diamond_total": 10}])
                await st.write_rank_snapshot(
                    "r", "rt", [{"rank": 1, "user_id": "u",
                                 "nickname": "rank-" + aid}], account_id=aid)
                await st.write_lottery(
                    "r", "l", {"lottery": {"status": 1}}, account_id=aid)
                await st.save_cursor("posts:sec", {"cursor": aid},
                                     account_id=aid)

            # 缺省 account_id 的老调用仍然可用, 落到 '' 维度。
            await st.write_room_sample({"room_id": "r", "ts": 60.0,
                                        "title": "legacy"})
            await st.write_danmaku([{"room_id": "r", "msg_id": "m",
                                     "ts": 60.0, "content": "legacy"}])
            await st.write_gift_events([{
                "room_id": "r", "ts": 60.0, "token": "t",
                "gift_name": "gift", "user_id": "u"}])
            await st.write_rank_snapshot(
                "r", "rt", [{"rank": 1, "user_id": "u"}])
            await st.write_lottery("r", "l", {"lottery": {"status": 1}})
            await st.save_cursor("posts:sec", {"cursor": "legacy"})
            await st.flush()

            st.rollup_room_1m()

            samples = st.query(
                "SELECT account_id,title FROM room_samples ORDER BY account_id")
            self.assertEqual([(r["account_id"], r["title"]) for r in samples],
                             [("", "legacy"), ("a", "title-a"),
                              ("b", "title-b")])
            self.assertEqual(st.query_one(
                "SELECT COUNT(*) c FROM danmaku")["c"], 3)
            self.assertEqual(st.query_one(
                "SELECT COUNT(*) c FROM gift_events")["c"], 3)
            self.assertEqual(st.query_one(
                "SELECT COUNT(*) c FROM rank_snapshots")["c"], 3)
            self.assertEqual(st.query_one(
                "SELECT COUNT(*) c FROM lottery_snapshots")["c"], 3)
            self.assertEqual(st.query_one(
                "SELECT COUNT(*) c FROM room_1m")["c"], 3)
            self.assertEqual(st.query_one(
                "SELECT COUNT(*) c FROM cursors")["c"], 3)

            self.assertEqual(st.load_cursor("posts:sec", account_id="a"),
                             {"cursor": "a"})
            self.assertEqual(st.load_cursor("posts:sec", account_id="b"),
                             {"cursor": "b"})
            self.assertEqual(st.load_cursor("posts:sec"),
                             {"cursor": "legacy"})
            self.assertEqual(st.load_cursor("missing", default="d",
                                            account_id="a"), "d")
            self.assertEqual(st.account_sql("s", "a"),
                             ("s.account_id=?", ("a",)))
        finally:
            await st.close()

    async def test_old_schema_is_migrated_idempotently(self) -> None:
        _make_old_db(self.path)

        expected_pk = {
            "room_samples": ("account_id", "room_id", "ts"),
            "danmaku": ("account_id", "room_id", "msg_id"),
            "gift_events": ("account_id", "room_id", "ts", "token",
                            "user_id"),
            "rank_snapshots": ("account_id", "room_id", "rank_type",
                               "collected_at", "user_id"),
            "lottery_snapshots": ("account_id", "room_id", "lottery_id",
                                  "collected_at"),
            "room_1m": ("account_id", "room_id", "bucket"),
            "cursors": ("account_id", "key"),
        }

        st = Store(self.path)
        try:
            for table in ACCOUNT_TABLES:
                self.assertEqual(_pk_columns(st, table), expected_pk[table])
                row = st.query_one("SELECT * FROM %s" % table)
                self.assertIsNotNone(row)
                self.assertEqual(row["account_id"], "")

            await st.start()
            try:
                await st.write_room_sample({
                    "account_id": "x", "room_id": "r", "ts": 60.0,
                    "title": "new"})
                await st.write_danmaku([{
                    "account_id": "x", "room_id": "r", "msg_id": "m",
                    "ts": 60.0, "content": "new"}])
                await st.write_gift_events([{
                    "account_id": "x", "room_id": "r", "ts": 60.0,
                    "token": "t", "gift_name": "gift", "user_id": "u"}])
                await st.write_rank_snapshot(
                    "r", "rt", [{"rank": 1, "user_id": "u"}],
                    account_id="x")
                await st.write_lottery(
                    "r", "l", {"lottery": {"status": 2}}, account_id="x")
                await st.save_cursor("k", {"cursor": "new"},
                                     account_id="x")
                await st.flush()
                st.rollup_room_1m()
                for table in ACCOUNT_TABLES:
                    self.assertEqual(st.query_one(
                        "SELECT COUNT(*) c FROM %s" % table)["c"], 2, table)
            finally:
                await st.close()

            # 再次打开: 不再重建, 数据仍完整。
            st2 = Store(self.path)
            try:
                self.assertEqual(st2.query_one(
                    "SELECT COUNT(*) c FROM room_samples")["c"], 2)
                self.assertEqual(st2.query_one(
                    "SELECT title FROM room_samples WHERE account_id=''"
                )["title"], "old")
                self.assertEqual(st2.load_cursor("k", account_id=""),
                                 {})
                self.assertEqual(st2.load_cursor("k", account_id="x"),
                                 {"cursor": "new"})
            finally:
                await st2.close()
        finally:
            if not st._closed:
                await st.close()


if __name__ == "__main__":
    unittest.main()
