# -*- coding: utf-8 -*-
"""CollectorManager 多账号隔离回归测试 (假 store/supervisor, 不发网络请求)。"""
from __future__ import annotations

import time
import unittest
from types import SimpleNamespace

from console.collector import CollectorManager, RoomCollector


class FakeLimiters:
    async def get(self, key: str = "default"):
        return SimpleNamespace(key=key)


class FakeSupervisor:
    def __init__(self) -> None:
        self.spawned = {}
        self.stopped = []
        self.stop_all_calls = 0
        self.limiters = FakeLimiters()

    def spawn(self, name, factory):
        self.spawned[name] = factory
        return SimpleNamespace(name=name)

    async def stop_one(self, name: str, timeout: float = 5.0) -> bool:
        self.stopped.append(name)
        return self.spawned.pop(name, None) is not None

    async def stop_prefix(self, prefix: str, timeout: float = 8.0) -> int:
        names = [n for n in list(self.spawned) if n.startswith(prefix)]
        for name in names:
            await self.stop_one(name, timeout=timeout)
        return len(names)

    async def stop_all(self, timeout: float = 8.0) -> int:
        self.stop_all_calls += 1
        return len(self.spawned)


class FakeSettings:
    revision = 1

    def get(self, key, default=None):
        return {
            "scheduler.max_rooms": 20,
            "room.poll_interval_s": 10.0,
            "room.chat_window_s": 15.0,
        }.get(key, default)

    def category(self, name):
        return {}


class FakeStore:
    def __init__(self) -> None:
        self.task_rows = []
        self.samples = []
        self.task_writes = []
        self.task_updates = []
        self.room_samples = []
        self.danmaku = []
        self.gifts = []
        self.ranks = []
        self.lotteries = []
        self.events = []

    async def submit(self, sql, args=()):
        if "INSERT OR REPLACE INTO collection_tasks" in sql:
            self.task_writes.append(tuple(args))
        elif "UPDATE collection_tasks" in sql:
            self.task_updates.append(tuple(args))

    def query(self, sql, args=()):
        if "collection_tasks" not in sql:
            return []
        rows = [dict(r) for r in self.task_rows]
        if "state='running'" in sql:
            rows = [r for r in rows if r.get("state") == "running"]
        if "account_id IS NULL" in sql:
            rows = [r for r in rows if r.get("account_id") is None]
        elif "account_id=?" in sql:
            rows = [r for r in rows if r.get("account_id") == args[-1]]
        return rows

    def query_one(self, sql, args=()):
        if "room_samples" not in sql:
            return None
        rows = [s for s in self.samples if s.get("room_id") == args[0]]
        if "account_id=?" in sql:
            rows = [s for s in rows if s.get("account_id") == args[1]]
        if not rows:
            return None
        return max(rows, key=lambda s: s.get("ts") or 0)

    async def write_room_sample(self, s):
        self.room_samples.append(dict(s))

    async def write_danmaku(self, rows):
        self.danmaku.extend(dict(r) for r in rows)

    async def write_gift_events(self, rows):
        self.gifts.extend(dict(r) for r in rows)

    async def write_rank_snapshot(self, room_id, rank_type, users,
                                  account_id=None):
        self.ranks.append((room_id, rank_type, account_id, list(users)))

    async def write_lottery(self, room_id, lottery_id, data,
                            account_id=None):
        self.lotteries.append((room_id, lottery_id, account_id, data))

    async def log_event(self, topic, payload, room_id=None, source="core",
                        account_id=None):
        self.events.append((topic, room_id, source, account_id, payload))


class MultiAccountCollectorTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.store = FakeStore()
        self.cfg = FakeSettings()
        self.sup = FakeSupervisor()
        self.http = object()
        self.client_a = object()
        self.client_b = object()
        self.acct_a = SimpleNamespace(account_id="A")
        self.acct_b = SimpleNamespace(account_id="B")
        self.mgr_a = CollectorManager(self.store, self.cfg, self.sup,
                                      self.http, account_id="A")
        self.mgr_b = CollectorManager(self.store, self.cfg, self.sup,
                                      self.http, account_id="B")
        self.mgr_a.bind(self.client_a, self.acct_a)
        self.mgr_b.bind(self.client_b, self.acct_b)

    async def test_same_room_coexists_per_account(self) -> None:
        res_a = await self.mgr_a.add_room("100")
        res_b = await self.mgr_b.add_room("100")

        self.assertTrue(res_a["ok"])
        self.assertTrue(res_b["ok"])
        self.assertEqual(res_a["task"], "room:A:100")
        self.assertEqual(res_b["task"], "room:B:100")
        self.assertIn("room:A:100", self.sup.spawned)
        self.assertIn("room:B:100", self.sup.spawned)
        self.assertIsNot(self.mgr_a.rooms["100"], self.mgr_b.rooms["100"])
        self.assertEqual(self.mgr_a.rooms["100"].owner_account_id, "A")
        self.assertEqual(self.mgr_b.rooms["100"].owner_account_id, "B")
        self.assertEqual(self.mgr_a.rooms["100"].public()["account_id"], "A")
        self.assertEqual(self.mgr_b.rooms["100"].public()["account_id"], "B")
        self.assertEqual(self.mgr_a.status()["account_id"], "A")

        persisted = {(row[0], row[3]) for row in self.store.task_writes}
        self.assertIn(("room:A:100", "A"), persisted)
        self.assertIn(("room:B:100", "B"), persisted)

    async def test_stop_all_only_stops_own_account(self) -> None:
        await self.mgr_a.add_room("100")
        await self.mgr_b.add_room("100")
        self.sup.stopped.clear()
        self.store.task_updates.clear()

        stopped = await self.mgr_a.stop_all()

        self.assertEqual(stopped, 1)
        self.assertEqual(self.sup.stop_all_calls, 0)
        self.assertNotIn("room:A:100", self.sup.spawned)
        self.assertIn("room:B:100", self.sup.spawned)
        self.assertEqual(self.mgr_a.rooms, {})
        self.assertIn("100", self.mgr_b.rooms)
        self.assertEqual(
            [(row[1], row[2]) for row in self.store.task_updates],
            [("room:A:100", "A")])

    async def test_restore_only_own_account_running_rows(self) -> None:
        self.store.task_rows = [
            {"task_id": "room:A:1", "kind": "room", "target": "1",
             "account_id": "A", "state": "running"},
            {"task_id": "room:B:2", "kind": "room", "target": "2",
             "account_id": "B", "state": "running"},
        ]

        res = await self.mgr_a.restore()

        self.assertEqual(res["restored"], 1)
        self.assertEqual(set(self.mgr_a.rooms), {"1"})
        self.assertIn("room:A:1", self.sup.spawned)
        self.assertNotIn("room:B:2", self.sup.spawned)

    async def test_remove_room_does_not_touch_other_account(self) -> None:
        await self.mgr_a.add_room("100")
        await self.mgr_b.add_room("100")
        self.sup.stopped.clear()
        self.store.task_updates.clear()

        res = await self.mgr_a.remove_room("100")

        self.assertTrue(res["ok"])
        self.assertNotIn("100", self.mgr_a.rooms)
        self.assertIn("100", self.mgr_b.rooms)
        self.assertNotIn("room:A:100", self.sup.spawned)
        self.assertIn("room:B:100", self.sup.spawned)
        self.assertEqual(
            [(row[1], row[2]) for row in self.store.task_updates],
            [("room:A:100", "A")])

    async def test_rebind_rejects_cross_account(self) -> None:
        await self.mgr_a.add_room("100")
        rc = self.mgr_a.rooms["100"]

        with self.assertRaises(ValueError):
            self.mgr_a.rebind(self.client_b, self.acct_b)

        self.assertIs(self.mgr_a.client, self.client_a)
        self.assertIs(self.mgr_a.acct, self.acct_a)
        self.assertIs(rc.client, self.client_a)
        self.assertIs(rc.acct, self.acct_a)
        self.assertEqual(rc.owner_account_id, "A")

        # 同一账号重新登录仍允许热替换
        self.mgr_a.rebind(self.client_a, self.acct_a)
        self.assertIs(rc.acct, self.acct_a)

    async def test_latest_status_scoped_by_account(self) -> None:
        self.store.samples = [
            {"room_id": "100", "account_id": "A", "ts": 1.0, "status": 2},
            {"room_id": "100", "account_id": "B", "ts": 2.0, "status": 4},
        ]

        self.assertEqual(self.mgr_a._latest_status("100"), 2)
        self.assertEqual(self.mgr_b._latest_status("100"), 4)

    async def test_persist_writes_carry_account_id(self) -> None:
        rc = RoomCollector(self.mgr_a, "100", self.client_a, self.acct_a)
        rc.title = "t"
        out = {"room": {"status": 2}}
        rep = {
            "room_stats": {"online_user_count": 5},
            "total": 1,
            "speech_total": 1,
            "messages": [{
                "ts": time.time(), "msg_id": "m1", "user_id": "u1",
                "nickname": "n1", "content": "hi [Gift]",
            }],
            "bracket_tokens": {"Gift": 2},
        }
        catalog = {
            "trigger_word_map": {"Gift": "Gift"},
            "gifts": [{"name": "Gift", "id": 7, "diamond_count": 3}],
        }

        await rc._persist_chat(rep, catalog, out)
        await rc._write_store("write_rank_snapshot", "100", "30",
                              [{"user_id": "u1"}])
        await rc._write_store("write_lottery", "100", "lot-1", {})

        self.assertEqual(self.store.room_samples[-1]["account_id"], "A")
        self.assertEqual(self.store.danmaku[-1]["account_id"], "A")
        self.assertEqual(self.store.gifts[-1]["account_id"], "A")
        self.assertEqual(self.store.ranks[-1][2], "A")
        self.assertEqual(self.store.lotteries[-1][2], "A")
        self.assertTrue(all(e[3] == "A" for e in self.store.events))


if __name__ == "__main__":
    unittest.main()
