# -*- coding: utf-8 -*-
"""任务3回归：官方观众榜诚实解析 + 本地贡献榜(top_givers)。"""
from __future__ import annotations

import os
import shutil
import tempfile
import time
import unittest

from console import live as livemod
from console.analytics import RoomAnalytics
from console.store import Store


class AudienceParseTest(unittest.TestCase):
    """直接喂样例 ranks[i]，验证摊平字段与诚实标记。"""

    def test_parse_audience_user_fields(self) -> None:
        it = {
            "rank": 7,
            "score": 1,
            "delta": 1,
            "first_gift": {"name": "玫瑰"},
            "user": {
                "id_str": "2515283451316864",
                "nickname": "遇清竹",
                "sec_uid": "sec-abc",
                "display_id": "dy123",
                "avatar_thumb": {"url_list": ["https://img.example/a.png"]},
                "is_follower": 1,
                "is_following": 0,
                "ticket_count": 3,
                "fan_ticket_count": 5,
                "watch_duration_month": 120,
                "pay_grade": {
                    "level": 11,
                    "new_im_icon_with_level": {"url_list": ["https://img.example/lv.png"]},
                },
                "fans_club": {"data": {"level": 3, "club_name": "粉丝会"}},
            },
        }
        row = livemod._parse_audience_user(it)
        self.assertEqual(row["rank"], 7)
        self.assertEqual(row["user_id"], "2515283451316864")
        self.assertEqual(row["nickname"], "遇清竹")
        self.assertEqual(row["pay_level"], 11)
        self.assertEqual(row["pay_level_icon"], "https://img.example/lv.png")
        self.assertEqual(row["fans_level"], 3)
        self.assertEqual(row["fans_club_name"], "粉丝会")
        self.assertTrue(row["is_follower"])
        self.assertFalse(row["is_following"])
        self.assertEqual(row["first_gift"], "玫瑰")

    def test_flags_masked_and_score_stub(self) -> None:
        rows = [
            {"user_id": "111111", "score": 1, "exactly_score": "", "nickname": "龙***"},
            {"user_id": "111111", "score": 0, "exactly_score": "", "nickname": "青***"},
            {"user_id": "", "score": 0, "exactly_score": "", "nickname": "张***"},
        ]
        flags = livemod._audience_flags(rows)
        self.assertEqual(flags["masked_count"], 3)
        self.assertTrue(flags["masked"])
        self.assertTrue(flags["score_is_stub"])

        rows2 = [
            {"user_id": "4202463874", "score": 0, "exactly_score": ""},
            {"user_id": "10125648", "score": 0, "exactly_score": ""},
        ]
        flags2 = livemod._audience_flags(rows2)
        self.assertEqual(flags2["masked_count"], 0)
        self.assertFalse(flags2["masked"])
        self.assertTrue(flags2["score_is_stub"])

        flags3 = livemod._audience_flags(
            [{"user_id": "4202463874", "score": 9999, "exactly_score": "9999 音浪"}])
        self.assertFalse(flags3["score_is_stub"])


class TopGiversTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.st = Store(os.path.join(self.tmp.name, "console.db"))
        await self.st.start()
        self.now = time.time()
        await self.st.write_gift_events([
            # 大贡献 + longtime
            {"account_id": "a1", "room_id": "r", "ts": self.now - 60,
             "token": "t1", "gift_name": "跑车",
             "user_id": "4202463874", "nickname": "大 哥",
             "diamond_total": 15000},
            {"account_id": "a1", "room_id": "r", "ts": self.now - 50,
             "token": "t2", "gift_name": "小心心",
             "user_id": "10125648", "nickname": "QQ糖",
             "diamond_total": 1},
            {"account_id": "a1", "room_id": "r", "ts": self.now - 40,
             "token": "t3", "gift_name": "小心心",
             "user_id": "10125648", "nickname": "QQ糖",
             "diamond_total": 1},
            # 脱敏行 → 应被过滤
            {"account_id": "a1", "room_id": "r", "ts": self.now - 30,
             "token": "t4", "gift_name": "玫瑰",
             "user_id": "111111", "nickname": "脱敏",
             "diamond_total": 99},
            # 账号隔离行
            {"account_id": "a2", "room_id": "r", "ts": self.now - 20,
             "token": "t5", "gift_name": "嘉年华",
             "user_id": "81803888066", "nickname": "他人",
             "diamond_total": 30000},
        ])
        await self.st.flush()
        self.an = RoomAnalytics(self.st)

    async def test_top_givers_order_and_scope(self) -> None:
        rows = self.an.top_givers("r", minutes=60, account_id="a1")
        self.assertEqual([r["user_id"] for r in rows], ["4202463874", "10125648"])
        self.assertEqual(rows[0]["diamond_total"], 15000)
        self.assertEqual(rows[1]["gifts"], 2)

        rows_b = self.an.top_givers("r", minutes=60, account_id="a2")
        self.assertEqual([r["user_id"] for r in rows_b], ["81803888066"])

        rows_all = self.an.top_givers("r", minutes=60)            # 不带账号
        self.assertEqual(len(rows_all), 3)

    async def asyncTearDown(self) -> None:
        await self.st.close()
        try:                                # Windows 上 sqlite 句柄偶发延迟释放
            self.tmp.cleanup()
        except PermissionError:
            shutil.rmtree(self.tmp.name, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
