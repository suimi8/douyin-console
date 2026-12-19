# -*- coding: utf-8 -*-
"""Analytics read-side account isolation regression."""
from __future__ import annotations

import os
import tempfile
import time
import unittest

from console.analytics import (AlertRule, RoomAnalytics, evaluate,
                               latest_rank)
from console.store import Store


class AnalyticsAccountIsolationTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.st = Store(os.path.join(self.tmp.name, "console.db"))
        await self.st.start()
        # 固定分钟中段, 避免 -- ts 越过分钟界导致聚合落到 2 个 bucket
        # (之前 sampled ts 越过分钟界会使 series[-1] 落在空 bucket).
        now = (int(time.time() // 60) * 60) + 30
        for aid, online, diamond in (("a", 10, 100), ("b", 99, 900)):
            await self.st.write_room_sample({
                "account_id": aid, "room_id": "r", "ts": now - 10,
                "title": "title-" + aid, "online_user_count": online,
                "danmaku_total": online, "danmaku_speech": online - 1,
            })
            await self.st.write_danmaku([{
                "account_id": aid, "room_id": "r", "msg_id": "m-" + aid,
                "ts": now - 5,
                "user_id": "1001" if aid == "a" else "1002",
                "nickname": "nick-" + aid, "content": "hi-" + aid,
            }])
            await self.st.write_gift_events([{
                "account_id": aid, "room_id": "r", "ts": now - 5,
                "token": "t-" + aid, "gift_name": "g-" + aid,
                "user_id": "u-" + aid, "diamond_total": diamond,
            }])
            await self.st.write_rank_snapshot(
                "r", "30", [{"rank": 1, "user_id": "u-" + aid,
                             "nickname": "nick-" + aid, "score": diamond}],
                account_id=aid)
            await self.st.write_lottery(
                "r", "lot-" + aid, {"lottery": {"status": online}},
                account_id=aid)
        await self.st.flush()
        self.an = RoomAnalytics(self.st)

    async def asyncTearDown(self) -> None:
        await self.st.close()
        self.tmp.cleanup()

    async def test_series_and_summary_are_account_scoped(self) -> None:
        a = self.an.series("r", minutes=30, account_id="a")["series"]
        b = self.an.series("r", minutes=30, account_id="b")["series"]
        self.assertEqual(a[-1]["online"], 10)
        self.assertEqual(b[-1]["online"], 99)
        self.assertEqual(a[-1]["danmaku"], 10)
        self.assertEqual(b[-1]["danmaku"], 99)

        sa = self.an.summary("r", minutes=30, account_id="a")
        sb = self.an.summary("r", minutes=30, account_id="b")
        self.assertEqual(sa["gift_events"], 1)
        self.assertEqual(sa["diamond_total"], 100)
        self.assertEqual(sb["diamond_total"], 900)

    async def test_rank_speakers_gifts_lottery_are_account_scoped(self) -> None:
        r = latest_rank(self.st, "r", "30", account_id="a")
        self.assertEqual([x["nickname"] for x in r], ["nick-a"])
        self.assertEqual(self.an.top_speakers(
            "r", minutes=30, account_id="b")[0]["user_id"], "1002")
        gifts = self.an.top_gifts("r", minutes=30, account_id="b")
        self.assertEqual([x["token"] for x in gifts], ["t-b"])
        self.assertEqual(self.an.lottery_now("r", account_id="a")["lottery_id"],
                         "lot-a")

    async def test_alert_evaluation_uses_account_scope(self) -> None:
        rule = AlertRule("gift_test", "gift", "warn", 500.0,
                         metric="diamond_total")
        hits_a = evaluate(self.an, "r", rules=[rule], minutes=30,
                          account_id="a")
        hits_b = evaluate(self.an, "r", rules=[rule], minutes=30,
                          account_id="b")
        self.assertEqual(hits_a, [])
        self.assertEqual(len(hits_b), 1)
        self.assertEqual(hits_b[0]["account_id"], "b")
        self.assertEqual(hits_b[0]["value"], 900)

    async def test_no_cross_account_mix_for_rank_and_series(self) -> None:
        b = self.an.series("r", minutes=30, account_id="b")["series"]
        self.assertNotIn(10, [p["online"] for p in b])
        a = latest_rank(self.st, "r", "30", account_id="a")
        self.assertNotIn("nick-b", [x["nickname"] for x in a])


if __name__ == "__main__":
    unittest.main()
