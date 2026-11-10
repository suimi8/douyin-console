# -*- coding: utf-8 -*-
"""live_bus 实时事件总线 + 采集器 WS 接线 (任务 4)。"""
import asyncio
import unittest
from types import SimpleNamespace

from console.collector import RoomCollector
from console.live_bus import LiveEventBus


class BusBehaviorTest(unittest.TestCase):
    def setUp(self):
        self.bus = LiveEventBus()

    def test_keys_normalise_none_and_str(self):
        self.bus.publisher_open(None, "123")
        self.assertTrue(self.bus.has_publisher(None, 123))
        self.assertTrue(self.bus.has_publisher("default", "123"))
        self.bus.publisher_close(None, "123")
        self.assertFalse(self.bus.has_publisher(None, "123"))

    def test_pubsub_deliver_and_filter(self):
        q = self.bus.subscribe("acct", "123")
        self.assertEqual(self.bus.subscriber_count("acct", "123"), 1)
        self.bus.publish("acct", "123", {"kind": "chat", "content": "hi"})
        ev = q.get_nowait()
        self.assertEqual(ev["content"], "hi")
        # 其它房间/其它账号收不到
        q2 = self.bus.subscribe("acct", "999")
        self.bus.publish("acct", "123", {"kind": "chat", "content": "x2"})
        self.assertEqual(q2.qsize(), 0)
        self.assertEqual(q.qsize(), 1)
        self.assertEqual(self.bus.subscriber_count("acct", "123"), 1)

    def test_unsubscribe_removes(self):
        q = self.bus.subscribe("acct", "123")
        self.bus.unsubscribe("acct", "123", q)
        self.assertEqual(self.bus.subscriber_count("acct", "123"), 0)
        # 再发布不报错 (没有订阅者 = 零开销)
        self.bus.publish("acct", "123", {"kind": "chat", "content": "gone"})

    def test_publisher_rooms(self):
        self.bus.publisher_open("acct", "123")
        self.bus.publisher_open("acct", "456")
        self.bus.publisher_open("other", "789")
        self.assertEqual(sorted(self.bus.publisher_rooms("acct")),
                         ["123", "456"])
        # 关闭其中一个
        self.bus.publisher_close("acct", "123")
        self.assertEqual(self.bus.publisher_rooms("acct"), ["456"])


class _FakeCfg:
    def category(self, name):
        return {}

    def get(self, key, default=None):
        return default


class _FakeStream:
    """模拟 WSRoomStream.run: 先 ready, 再吐事件。"""

    def __init__(self, evs):
        self.evs = evs

    async def run(self, on_event, on_ready, on_box=None):
        await on_ready()
        for e in self.evs:
            await on_event(e)


class CollectorBusTest(unittest.TestCase):
    """RoomCollector._run_ws 必须把聊天事件即时发到总线。"""

    def _run(self, evs):
        bus = LiveEventBus()
        mgr = SimpleNamespace(store=None, cfg=_FakeCfg(), sup=None,
                              http=None, account_id="acct", live_bus=bus)
        acct = SimpleNamespace(account_id="acct")
        rc = RoomCollector(mgr, "123", None, acct)
        q = bus.subscribe("acct", "123")

        async def go():
            await rc._run_ws(_FakeStream(evs))

        asyncio.run(go())
        return bus, q

    def test_event_is_published_immediately(self):
        evs = [
            {"msg_id": "m1", "user_id": "1001", "nickname": "小明",
             "content": "主播666", "ts": 1792450000000},
            {"msg_id": "m2", "user_id": "", "nickname": "低置信",
             "content": "uid 缺省也要广播", "ts": 1792450000001},
        ]
        bus, q = self._run(evs)
        chats = 0
        ready = 0
        gone = False
        while q.qsize():
            ev = q.get_nowait()
            if ev.get("kind") == "ws_ready":
                ready += 1
            elif ev.get("kind") == "ws_off":
                gone = True
            elif ev.get("kind") == "chat":
                chats += 1
                self.assertEqual(ev["source"], "ws")
        self.assertEqual(ready, 1)   # on_ready 广播 ws_ready 帧
        self.assertEqual(gone, True)  # run 已结束 -> 自动注销 + ws_off
        self.assertEqual(chats, 2)   # uid 缺省行也广播 (SSE 展示用)
        self.assertFalse(bus.has_publisher("acct", "123"))


if __name__ == "__main__":
    unittest.main()
