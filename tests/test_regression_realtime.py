"""采集意图与实时流回归：内存 SQLite、假调度器、合成事件，不启动服务。"""
import asyncio
import sqlite3
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from console.collector import CollectorManager
from console.live_bus import LiveEventBus
from console.routes import live


class CollectorIntentTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.row_factory = sqlite3.Row
        db.execute("CREATE TABLE collection_tasks (task_id TEXT PRIMARY KEY, kind, "
                   "target, account_id, state, error, stats, started_at, updated_at)")

        async def submit(sql, args):
            db.execute(sql.replace("__PH__", ",".join("?" * len(args))), args)

        self.store = SimpleNamespace(
            submit=submit, log_event=AsyncMock(),
            query=lambda sql, args=(): [dict(row) for row in db.execute(sql, args)],
            query_one=lambda *_: {"status": 4},  # 最后一次采样已下播
        )
        self.sup = SimpleNamespace(spawn=Mock(), stop_prefix=AsyncMock(), stop_one=AsyncMock())
        self.enterContext(patch("console.live_recorder.get_recorder", return_value=None))
        self.enterContext(patch("console.collector._emit"))

    def manager(self, aid="a"):
        mgr = CollectorManager(self.store, {}, self.sup, None, account_id=aid)
        mgr.bind(object(), SimpleNamespace(account_id=aid))
        return mgr

    async def test_shutdown_restores_once_and_user_stop_survives_defaults(self):
        mgr = self.manager()
        await mgr.add_room("101")
        await mgr.add_room("202")
        await mgr.remove_room("202")
        rc = mgr.rooms["101"]
        self.assertEqual(await mgr.stop_all(preserve_tasks=True), 1)
        self.assertTrue(rc.stop_event.is_set())
        self.assertFalse(mgr.rooms)
        self.sup.stop_prefix.assert_awaited_once_with("room:a:")

        self.sup.spawn.reset_mock()
        mgr = self.manager()
        self.assertEqual((await mgr.restore())["restored"], 1)
        self.assertEqual((await mgr.restore())["errors"], [])
        self.store.query_one = lambda *_: {"status": 2}
        await mgr.apply_default_rooms(["202"], startup=True)
        self.assertEqual(set(mgr.rooms), {"101"})
        self.sup.spawn.assert_called_once()

        await mgr.stop_all()
        mgr = self.manager()
        self.assertEqual((await mgr.restore())["restored"], 0)
        await mgr.apply_default_rooms(["101", "202"], startup=True)
        self.assertFalse(mgr.rooms)
        self.assertTrue((await mgr.add_room("101"))["ok"])

    async def test_legacy_running_rows_do_not_duplicate_or_revive_stopped_rooms(self):
        for key, rid, aid in [("old-1", "101", "a"), ("old-2", "101", "a"),
                              ("old-3", "101", "b"), ("old-4", "303", None)]:
            await self.store.submit("INSERT INTO collection_tasks "
                                    "(task_id,kind,target,account_id,state) VALUES(__PH__)",
                                    (key, "room", rid, aid, "running"))
        mgr = self.manager()
        result = await mgr.restore()
        self.assertEqual(result["errors"], [])
        self.assertEqual(set(mgr.rooms), {"101"})
        self.sup.spawn.assert_called_once()
        self.sup.stop_one.side_effect = asyncio.CancelledError
        with self.assertRaises(asyncio.CancelledError):
            await mgr.remove_room("101")
        self.assertEqual((await self.manager().restore())["restored"], 0)
        self.assertFalse(self.store.query("SELECT * FROM collection_tasks "
                                          "WHERE account_id='a' AND state='running'"))
        self.assertEqual((await self.manager("b").restore())["restored"], 1)
        self.assertEqual((await self.manager(None).restore())["restored"], 1)

    async def test_shutdown_during_snapshot_does_not_write_stopping(self):
        mgr = self.manager()
        await mgr.add_room("101")
        await mgr.add_room("202")
        submit = self.store.submit

        async def interrupted(sql, args):
            await submit(sql, args)
            if args[2] == "101":
                await mgr.stop_all(preserve_tasks=True)

        self.store.submit = interrupted
        await mgr._persist_tasks()
        self.assertEqual(mgr._saved_room_states(), {"101": "running", "202": "running"})

    async def test_cancel_joins_ws_cleanup(self):
        mgr = self.manager()
        await mgr.add_room("101")
        rc = mgr.rooms["101"]
        ready = asyncio.Event()
        cleaned = asyncio.Event()

        async def child():
            try:
                ready.set()
                await asyncio.Event().wait()
            finally:
                await asyncio.sleep(0)
                await asyncio.sleep(0)
                cleaned.set()

        async def run_loop():
            rc._ws_task = asyncio.create_task(child())
            await asyncio.Event().wait()

        rc._run_loop = run_loop
        task = asyncio.create_task(rc.run())
        await asyncio.wait_for(ready.wait(), 1)
        rc.stop()
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertTrue(cleaned.is_set())
        self.assertIsNone(rc._ws_task)


class LiveStreamTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.bus = LiveEventBus()
        self.poll = asyncio.Queue()
        self.hub = SimpleNamespace(bind=Mock(), ensure=AsyncMock(),
                                   subscribe=Mock(return_value=self.poll), unsubscribe=Mock())
        manager = SimpleNamespace(live_bus=self.bus)
        account = SimpleNamespace(account_id="a")
        host = SimpleNamespace(
            _state={"manager": manager}, _mgr=lambda _: manager, get_manager=lambda _: manager,
            _account_or_409=lambda _: account, client_for=lambda _: (object(), account),
            LiveHub=SimpleNamespace(for_account=lambda _: self.hub),
            _enrich_gift=lambda event, _: dict(event),
        )
        self.enterContext(patch.object(live, "_h", return_value=host))

    def test_thumb_burst_cannot_evict_chat_or_ws_off(self):
        chat = self.bus.subscribe("a", "101", kinds={"chat", "ws_off"})
        legacy = self.bus.subscribe("a", "101")
        self.bus.publish("a", "101", {"kind": "chat"})
        self.bus.publish("a", "101", {"kind": "ws_off"})
        for _ in range(chat.maxsize):
            self.bus.publish("a", "101", {"kind": "thumb"})
        self.assertEqual([chat.get_nowait()["kind"] for _ in range(chat.qsize())],
                         ["chat", "ws_off"])
        self.assertEqual(legacy.get_nowait()["kind"], "thumb")

    async def test_thumb_does_not_block_poll_and_ws_switches_without_duplicates(self):
        response = await live.live_chat_stream("101", with_gifts=False)
        stream = response.body_iterator
        self.assertEqual(self.bus.subscriber_count("a", "101"), 0)
        first = asyncio.create_task(anext(stream))
        await asyncio.sleep(0)
        for _ in range(50):
            self.bus.publish("a", "101", {"kind": "thumb", "b64": "frame"})
        chat = {"kind": "chat", "msg_id": "m1"}
        self.poll.put_nowait(chat)
        self.assertIn('"source": "poll"', await asyncio.wait_for(first, 1))
        self.bus.publisher_open("a", "101")
        self.bus.publish("a", "101", {"kind": "ws_ready"})
        self.bus.publish("a", "101", chat)
        self.bus.publish("a", "101", {"kind": "chat", "msg_id": "m2"})
        self.assertIn('"m2"', await asyncio.wait_for(anext(stream), 1))
        self.hub.unsubscribe.assert_called_once_with("101", self.poll)
        self.bus.publisher_close("a", "101")
        self.bus.publish("a", "101", {"kind": "ws_off"})
        self.poll.put_nowait({"kind": "chat", "msg_id": "m3"})
        self.assertIn('"m3"', await asyncio.wait_for(anext(stream), 1))
        await stream.aclose()
        self.assertEqual(self.hub.unsubscribe.call_count, 2)
        self.assertEqual(self.bus.subscriber_count("a", "101"), 0)

    async def test_cancel_during_poll_releases_both_subscriptions(self):
        response = await live.live_chat_stream("101", with_gifts=False)
        pending = asyncio.create_task(anext(response.body_iterator))
        await asyncio.sleep(0)
        self.hub.subscribe.assert_called_once_with("101")
        pending.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await pending
        self.hub.unsubscribe.assert_called_once_with("101", self.poll)
        self.assertEqual(self.bus.subscriber_count("a", "101"), 0)

    async def test_thumbnail_stream_only_queues_latest_frame(self):
        response = await live.live_thumb_frames("101")
        stream = response.body_iterator
        self.assertEqual(self.bus.subscriber_count("a", "101"), 0)
        pending = asyncio.create_task(anext(stream))
        await asyncio.sleep(0)
        for frame in ("old", "latest"):
            self.bus.publish("a", "101", {"kind": "thumb", "b64": frame})
        self.bus.publish("a", "101", {"kind": "chat"})
        self.assertIn('"latest"', await asyncio.wait_for(pending, 1))
        await stream.aclose()
        self.assertEqual(self.bus.subscriber_count("a", "101"), 0)
