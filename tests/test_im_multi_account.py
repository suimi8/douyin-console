# -*- coding: utf-8 -*-
"""IM 多账号隔离: 配额、自动回复、WS 帧与 WS 客户端都按 account_id 分开."""
from __future__ import annotations

import os
import sqlite3
import tempfile
import time
import unittest
from unittest import mock

from console import im_limits, im_ws, im_ws_store
from console.im_reply import AutoReplier
from console.im_store import IMMessageStore, local_date
from console.store import Store


def _noon(days=0):
    """Local noon so day-limit tests never straddle midnight."""
    lt = time.localtime()
    return time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday + days,
                        12, 0, 0, 0, 0, -1))


class _Cfg:
    def __init__(self, values):
        self.values = values

    def get(self, key, default=None):
        return self.values.get(key, default)


class ImQuotaAccountIsolationTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = IMMessageStore(os.path.join(self.tmp.name, "im.db"))

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def test_day_limit_isolated_per_account(self):
        now = _noon()
        ok, reason, rid, _ = im_limits.reserve(
            1, 10, store=self.store, now=now, account_id="a")
        self.assertTrue(ok, reason)
        im_limits.commit(rid, store=self.store, account_id="a")

        ok, reason, rid, counts = im_limits.reserve(
            1, 10, store=self.store, now=now + 1, account_id="a")
        self.assertFalse(ok)
        self.assertEqual(reason, "day_limit")
        self.assertEqual(rid, 0)
        self.assertEqual(counts["day_used"], 1)

        ok, reason, rid_b, counts_b = im_limits.reserve(
            1, 10, store=self.store, now=now + 1, account_id="b")
        self.assertTrue(ok, reason)
        self.assertEqual(counts_b["day_used"], 1)
        im_limits.commit(rid_b, store=self.store, account_id="b")
        self.assertEqual(self.store.status_counts(now + 2, "a"), (1, 1))
        self.assertEqual(self.store.status_counts(now + 2, "b"), (1, 1))

    def test_minute_window_isolated_per_account(self):
        now = _noon()
        for i in range(2):
            ok, reason, rid, _ = im_limits.reserve(
                10, 2, store=self.store, now=now + i, account_id="a")
            self.assertTrue(ok, reason)
            im_limits.commit(rid, store=self.store, account_id="a")

        ok, reason, _, counts = im_limits.reserve(
            10, 2, store=self.store, now=now + 2, account_id="a")
        self.assertFalse(ok)
        self.assertEqual(reason, "minute_limit")
        self.assertEqual(counts["minute_used"], 2)

        ok, reason, rid_b, _ = im_limits.reserve(
            10, 2, store=self.store, now=now + 2, account_id="b")
        self.assertTrue(ok, reason)
        im_limits.commit(rid_b, store=self.store, account_id="b")
        self.assertEqual(self.store.minute_count(now + 2, "a"), 2)
        self.assertEqual(self.store.minute_count(now + 2, "b"), 1)

    def test_send_log_stats_are_per_account(self):
        now = _noon()
        for i in range(2):
            self.store.record("ok", now + i, conv_key="a%d" % i,
                              account_id="a")
        self.store.record("ok", now + 1, conv_key="b0", account_id="b")
        self.store.record("ok", now + 1, conv_key="legacy")
        date = local_date(now)

        self.assertEqual(self.store.day_count(date, "ok", "a"), 2)
        self.assertEqual(self.store.day_count(date, "ok", "b"), 1)
        self.assertEqual(self.store.day_count(date, "ok", ""), 1)
        self.assertEqual(self.store.minute_count(now + 2, "a"), 2)
        self.assertEqual(self.store.minute_count(now + 2, "b"), 1)
        self.assertEqual(self.store.status_counts(now + 2, "a"), (2, 2))
        self.assertEqual(self.store.status_counts(now + 2, "b"), (1, 1))
        self.assertEqual(self.store.status_counts(now + 2, ""), (1, 1))
        self.assertEqual(self.store.last_sent_ts("a"), now + 1)
        self.assertEqual(self.store.last_sent_ts("b"), now + 1)
        self.assertEqual(self.store.last_sent_ts("missing"), None)

    def test_legacy_schema_is_migrated_idempotently(self):
        path = os.path.join(self.tmp.name, "legacy.db")
        now = _noon()
        conn = sqlite3.connect(path)
        conn.execute(
            "CREATE TABLE im_send_log (id INTEGER PRIMARY KEY AUTOINCREMENT,"
            " date TEXT NOT NULL, ts REAL NOT NULL,"
            " conv_key TEXT NOT NULL DEFAULT '',"
            " conv_id_hash TEXT NOT NULL DEFAULT '',"
            " status TEXT NOT NULL, reason TEXT NOT NULL DEFAULT '',"
            " chars INTEGER NOT NULL DEFAULT 0)")
        conn.execute(
            "INSERT INTO im_send_log(date, ts, status)"
            " VALUES (?, ?, 'ok')", (local_date(now), now))
        conn.commit()
        conn.close()

        first = IMMessageStore(path)
        try:
            self.assertEqual(first.status_counts(now, ""), (1, 1))
            self.assertEqual(first.day_count(local_date(now), "ok", ""), 1)
            ok, reason, rid, _ = im_limits.reserve(
                5, 5, store=first, now=now, account_id="a")
            self.assertTrue(ok, reason)
            im_limits.commit(rid, store=first, account_id="a")
        finally:
            first.close()

        second = IMMessageStore(path)
        try:
            cols = {r[1] for r in second._conn.execute(
                "PRAGMA table_info(im_send_log)")}
            self.assertIn("account_id", cols)
            self.assertEqual(second.status_counts(now, "a"), (1, 1))
        finally:
            second.close()

    def test_sender_passes_account_id_into_quota_protocol(self):
        from console import im_send

        class _Settings:
            def __init__(self, values):
                self.values = values

            def get(self, key, default=None):
                return self.values.get(key, default)

        class _FakeClient:
            def __init__(self, *args, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def send(self, **kwargs):
                return {"server_message_id": "srv-1"}

        cfg = _Settings({
            "security.allow_write": True,
            "im.kill_switch": False,
            "im.mode": "auto_full",
            "im.rate_limit_per_min": 3,
            "im.daily_limit": 50,
            "im.require_human_confirm": False,
            # 2026-10-23 新闸门: 纯协议直发默认禁用(KICK 风险), 本测试模拟
            # 传输层并显式选择加入 —— 与生产开关语义一致。
            "im.allow_protocol_send": True,
        })
        sender = im_send.IMSender({"sid": "x"}, self_uid="me",
                                  settings_get=cfg.get, account_id="acct-a")
        with mock.patch.object(im_send, "IMClient", _FakeClient), \
                mock.patch.object(im_limits, "reserve",
                                  return_value=(True, "", 77, {})) as res, \
                mock.patch.object(im_limits, "commit") as com, \
                mock.patch.object(im_limits, "release") as rel:
            import asyncio
            out = asyncio.run(sender.send_text(
                peer_uid="peer", text="hi", conversation_id_="0:1:1:2",
                ticket="ticket", conversation_short_id=1,
                dry_run=False, confirm=True, auto_ticket=False))
        self.assertTrue(out["sent"])
        self.assertEqual(res.call_args.kwargs["account_id"], "acct-a")
        self.assertEqual(com.call_args.kwargs["account_id"], "acct-a")
        self.assertFalse(rel.called)


class AutoReplyAccountIsolationTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        path = os.path.join(tempfile.mkdtemp(prefix="dy-ar-ma-"), "c.db")
        self.st = Store(path)
        await self.st.start()
        self.cfg_values = {
            "im.auto_reply_enabled": True,
            "im.kill_switch": False,
            "im.auto_reply_whitelist": "",
            "im.auto_reply_max_per_hour": 1,
            "im.auto_reply_peer_cooldown_s": 60,
            "im.auto_reply_max_chars": 200,
        }
        self.ar = AutoReplier(self.st, _Cfg(self.cfg_values))

    async def asyncTearDown(self):
        await self.st.close()

    async def test_hourly_limit_does_not_leak_across_accounts(self):
        now = time.time()
        self.ar._sent["a"] = [now]
        self.assertEqual(self.ar._allowed("a", "peer-x", self.ar.cfg()),
                         "每小时自动回复上限")
        self.assertIsNone(self.ar._allowed("b", "peer-x", self.ar.cfg()))

    async def test_persisted_hourly_rows_do_not_leak_across_accounts(self):
        now = time.time()
        await self.st.write_auto_reply({
            "account_id": "a", "peer_uid": "p", "status": "sent",
            "created_at": now, "sent_at": now,
        })
        await self.st.flush()
        fresh = AutoReplier(self.st, _Cfg(self.cfg_values))
        self.assertEqual(fresh._allowed("a", "new-peer", fresh.cfg()),
                         "每小时自动回复上限")
        self.assertIsNone(fresh._allowed("b", "new-peer", fresh.cfg()))


class ImWsStoreAccountIsolationTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "frames.sqlite3")

    def tearDown(self):
        im_ws_store.close(self.path)
        self.tmp.cleanup()

    @staticmethod
    def _row(account_id, ts, msg_id):
        return {
            "ts": ts, "wall": "t", "channel": "frontier-im", "dir": "RECV",
            "command": "push:pb", "service": 5, "msg_id": msg_id,
            "body_json": "{}", "payload_b64": "", "raw_len": 1,
            "account_id": account_id,
        }

    def test_query_count_and_prune_are_per_account(self):
        now = time.time()
        old = now - 30 * 86400.0
        rows = [
            self._row("a", now, "a-new"),
            self._row("a", old, "a-old"),
            self._row("b", now, "b-new"),
            self._row("b", old, "b-old"),
            self._row("", old, "legacy-old"),
        ]
        self.assertEqual(im_ws_store.submit(self.path, rows), len(rows))
        im_ws_store.flush(self.path, timeout=5)

        self.assertEqual(im_ws_store.count(self.path, "a"), 2)
        self.assertEqual(im_ws_store.count(self.path, "b"), 2)
        self.assertEqual(im_ws_store.count(self.path, ""), 1)
        self.assertEqual([r["msg_id"] for r in im_ws_store.tail(
            self.path, 10, "a")], ["a-old", "a-new"])
        self.assertTrue(all(r["account_id"] == "a"
                            for r in im_ws_store.tail(self.path, 10, "a")))

        im_ws_store.prune(self.path, "a")
        self.assertEqual(im_ws_store.count(self.path, "a"), 1)
        self.assertEqual(im_ws_store.count(self.path, "b"), 2)
        self.assertEqual(im_ws_store.count(self.path, ""), 1)

        im_ws_store.prune(self.path, "")
        self.assertEqual(im_ws_store.count(self.path, ""), 0)
        self.assertEqual(im_ws_store.count(self.path, "b"), 2)

    def test_legacy_frame_schema_is_migrated(self):
        conn = sqlite3.connect(self.path)
        conn.execute(
            "CREATE TABLE im_ws_frames (ts REAL NOT NULL, wall TEXT,"
            " channel TEXT, dir TEXT, command TEXT, service TEXT,"
            " msg_id TEXT, body_json TEXT, payload_b64 TEXT, raw_len INTEGER)")
        conn.execute(
            "INSERT INTO im_ws_frames(ts, msg_id) VALUES (?, 'legacy')",
            (time.time(),))
        conn.commit()
        conn.close()

        self.assertEqual(im_ws_store.count(self.path, ""), 1)
        self.assertEqual(im_ws_store.submit(
            self.path, [self._row("a", time.time(), "new-a")]), 1)
        im_ws_store.flush(self.path, timeout=5)
        self.assertEqual(im_ws_store.count(self.path, "a"), 1)
        self.assertEqual(im_ws_store.count(self.path, ""), 1)
        cols = {r[1] for r in im_ws_store._handle(self.path).execute(
            "PRAGMA table_info(im_ws_frames)")}
        self.assertIn("account_id", cols)


class ImWsClientRegistryTest(unittest.TestCase):
    def setUp(self):
        im_ws.stop_all_clients()
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        im_ws.stop_all_clients()
        self.tmp.cleanup()

    def test_clients_are_independent_per_account(self):
        store_a = os.path.join(self.tmp.name, "a.sqlite3")
        store_b = os.path.join(self.tmp.name, "b.sqlite3")
        a = im_ws.get_ws_client("acct-a", store_path=store_a)
        b = im_ws.get_ws_client("acct-b", store_path=store_b)
        self.assertIsNot(a, b)
        self.assertIs(a, im_ws.get_ws_client("acct-a"))
        self.assertIs(b, im_ws.get_ws_client("acct-b"))
        self.assertEqual(a.status()["account_id"], "acct-a")
        self.assertEqual(b.status()["account_id"], "acct-b")
        clients = im_ws.all_ws_clients()
        self.assertIn(a, clients)
        self.assertIn(b, clients)
        self.assertIs(im_ws._CLIENT, None)

        self.assertEqual(im_ws.stop_all_clients(), 2)
        self.assertEqual(im_ws.all_ws_clients(), [])
        c = im_ws.get_ws_client("acct-a", store_path=store_a)
        self.assertIsNot(c, a)


if __name__ == "__main__":
    unittest.main()
