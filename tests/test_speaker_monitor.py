# -*- coding: utf-8 -*-
"""高频发言监控: 账号隔离、福袋排除、完整消息落库。"""
from __future__ import annotations

import os
import tempfile
import time
import unittest
from types import SimpleNamespace

from console.ai_context import ContextBuilder
from console.analytics import RoomAnalytics
from console.chat_async import summarize
from console.collector import RoomCollector
from console.store import Store


def _chat(uid: str, nick: str, text: str, *, lottery: bool = False) -> dict:
    return {"kind": "chat", "room_id": "r", "msg_id": "%s-%s" % (uid, text),
            "ts": time.time(), "user_id": uid, "nickname": nick,
            "content": text, "is_lottery": lottery}


class SpeakerMonitorTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.st = Store(os.path.join(self.tmp.name, "console.db"))
        await self.st.start()
        now = time.time()
        rows = [
            ("a", "10001", "小明", "这个多少钱", 0),
            ("a", "10001", "小明", "主播讲讲", 0),
            ("a", "10001", "小明", "想要链接", 0),
            ("a", "10001", "小明", "福袋口令", 1),
            ("a", "10002", "抽奖号", "福袋口令", 1),
            ("a", "10003", "小红", "已关注", 0),
            ("a", "10003", "小红", "什么时候发货", 0),
            ("b", "10009", "别人家", "账号隔离", 0),
            ("b", "10009", "别人家", "账号隔离2", 0),
        ]
        for i, (aid, uid, nick, text, lottery) in enumerate(rows):
            await self.st.write_danmaku([{
                "account_id": aid, "room_id": "r", "msg_id": "m%d" % i,
                "ts": now - i, "user_id": uid, "nickname": nick,
                "content": text, "is_lottery": bool(lottery),
            }])
        await self.st.flush()

    async def asyncTearDown(self) -> None:
        await self.st.close()
        self.tmp.cleanup()

    async def test_top_speakers_exclude_lottery_and_are_account_scoped(self):
        an = RoomAnalytics(self.st)
        a = an.top_speakers("r", minutes=30, account_id="a")
        self.assertEqual([x["user_id"] for x in a], ["10001", "10003"])
        self.assertEqual(a[0]["speech"], 3)
        self.assertEqual(a[0]["lottery_count"], 1)
        self.assertNotIn("10002", [x["user_id"] for x in a])
        b = an.top_speakers("r", minutes=30, account_id="b")
        self.assertEqual([x["user_id"] for x in b], ["10009"])
        self.assertEqual(b[0]["speech"], 2)

    async def test_context_speakers_have_nickname_examples_and_scope(self):
        cb = ContextBuilder(self.st, room_id="r", account_id="a", minutes=30)
        d = cb.speakers()
        self.assertEqual(d["total_messages"], 7)
        self.assertEqual(d["speech_messages"], 5)
        self.assertEqual(d["lottery_excluded"], 2)
        self.assertEqual([x["user_id"] for x in d["speakers"]],
                         ["10001", "10003"])
        self.assertEqual(d["speakers"][0]["nickname"], "小明")
        self.assertEqual(len(d["speakers"][0]["examples"]), 3)
        self.assertTrue(all("text" in e for e in d["speakers"][0]["examples"]))

    async def test_summarize_returns_all_messages_and_speech_ranking(self):
        events = [_chat("10001", "小明", "发言%d" % i) for i in range(35)]
        events += [_chat("10002", "福袋", "福袋口令", lottery=True)
                   for _ in range(5)]
        rep = summarize(events, "r", window_seconds=15)
        self.assertEqual(len(rep["all_messages"]), 40)
        self.assertEqual(len(rep["messages"]), 30)
        self.assertEqual(rep["top_speakers"][0]["count"], 35)
        self.assertEqual(rep["unique_speakers"], 1)
        self.assertTrue(rep["all_messages"][-1]["is_lottery"])
        self.assertTrue(rep["messages"][-1]["is_lottery"])

    async def test_collector_persists_all_messages_and_lottery_flag(self):
        await self.st.submit("DELETE FROM danmaku WHERE account_id='a'", ())
        await self.st.flush()
        mgr = SimpleNamespace(store=self.st, account_id="a")
        acct = SimpleNamespace(account_id="a")
        rc = RoomCollector(mgr, "r", None, acct)
        rep = {
            "room_stats": {"online_user_count": 1}, "total": 32,
            "speech_total": 31, "messages": [],
            "all_messages": ([_chat("10001", "小明", "发言%d" % i)
                              for i in range(31)]
                             + [_chat("10002", "福袋", "福袋口令", lottery=True)]),
        }
        await rc._persist_chat(rep, None, {"room": {"status": 2}})
        await self.st.flush()
        row = self.st.query_one(
            "SELECT COUNT(*) c, SUM(is_lottery) lot FROM danmaku "
            "WHERE account_id='a' AND room_id='r'")
        self.assertEqual(row["c"], 32)
        self.assertEqual(row["lot"], 1)

    async def test_ws_chat_wins_over_masked_http_rows(self):
        await self.st.submit("DELETE FROM danmaku WHERE account_id='a'", ())
        await self.st.flush()
        mgr = SimpleNamespace(store=self.st, account_id="a")
        acct = SimpleNamespace(account_id="a")
        rc = RoomCollector(mgr, "r", None, acct)
        rc._ws_ready = True
        rc._ws_pending = [{
            "room_id": "r", "account_id": "a", "msg_id": "ws-1",
            "ts": time.time(), "user_id": "10001", "nickname": "小明",
            "content": "真实弹幕", "is_lottery": False, "tokens": []}]
        await rc._flush_ws_chats()
        rep = {
            "room_stats": {"online_user_count": 1}, "total": 2,
            "speech_total": 2, "messages": [],
            "all_messages": [
                _chat("", "哦***", "脱敏弹幕"),
                _chat("10001", "小明", "重复真实弹幕"),
            ],
        }
        await rc._persist_chat(rep, None, {"room": {"status": 2}})
        await self.st.flush()
        rows = self.st.query(
            "SELECT user_id, content FROM danmaku "
            "WHERE account_id='a' AND room_id='r'")
        self.assertEqual({(r["user_id"], r["content"]) for r in rows},
                         {("10001", "重复真实弹幕"), ("10001", "真实弹幕")})
        self.assertEqual(rc.stats["danmaku"], 3)


if __name__ == "__main__":
    unittest.main()
