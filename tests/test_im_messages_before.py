# -*- coding: utf-8 -*-
"""im_messages 的 before (毫秒, 早于该时刻) 分页边界回归。

背景: 前端翻历史页原来用 ORDER BY create_time DESC + offset, 新消息到达后
offset 边界会漂移 (漏/重); before 锚定在"当前最旧一条"上就不会漂。
"""
from __future__ import annotations

import os
import tempfile
import unittest

from console.store import Store


def _msg(i: int, cid: str = "0:1:A:B"):
    return {"server_message_id": "m%d" % i, "conversation_id": cid,
            "message_type": 7, "sender_uid": "1", "sec_sender": {},
            "content": "hello %d" % i, "ext": {},
            "create_time": float(1700000000000 + i * 1000), "version": 1,
            "status": 0, "content_obj": None}


class ImMessagesBeforeTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "console.db")
        self.st = Store(self.path)
        await self.st.start()
        rows = [_msg(i) for i in range(10)]
        await self.st.write_im_messages("acc", rows)
        await self.st.flush()

    async def asyncTearDown(self) -> None:
        await self.st.close()
        self.tmp.cleanup()

    def test_before_returns_strictly_older(self) -> None:
        # 最新 3 条
        latest = self.st.im_messages("acc", "0:1:A:B", limit=3, offset=0)
        self.assertEqual(len(latest), 3)
        b = latest[-1]["create_time"]        # 库里存的是毫秒, 输出已是秒
        # before 传毫秒: 只许返回严格早于该时刻的行
        out = self.st.im_messages("acc", "0:1:A:B",
                                  limit=10, offset=0, before=b * 1000.0)
        self.assertTrue(out)
        for r in out:
            self.assertLess(r["create_time"], b,
                            "before 边界必须严格成立 (create_time < before)")
        # 不含边界本身 → 总数应为 10-3=7
        self.assertEqual(len(out), 7)

    def test_before_merges_pages_without_overlap(self) -> None:
        seen: set = set()
        covered = 0
        before = None
        for _ in range(5):
            rows = self.st.im_messages("acc", "0:1:A:B", limit=4, offset=0,
                                       before=before)
            ids = {r["server_message_id"] for r in rows}
            self.assertFalse(ids & seen, "翻页不允许重复 (offset 漂移回归)")
            seen |= ids
            covered += len(rows)
            if len(rows) < 4:
                break
            before = min(r["create_time"] for r in rows) * 1000.0
        self.assertEqual(covered, 10, "分页应当不重不漏覆盖全部消息")

    def test_no_before_untouched(self) -> None:
        rows = self.st.im_messages("acc", "0:1:A:B", limit=100, offset=0)
        self.assertEqual(len(rows), 10)
        # 输出的 create_time 已归一成秒
        for r in rows:
            self.assertLess(float(r["create_time"]), 1e12)

    async def test_keyset_cursor_covers_same_ms_ties(self) -> None:
        """前端翻页锚 = 复合键 (create_time, server_message_id)。

        同毫秒伴行 (50001 已读同步突发常见) 按编译序续翻: 组比页大也
        单调推进, 不丢行、不死循环。本测试按前端翻页算法走全程。
        """
        tie_ms = 1700000005000.0
        tied = [
            {"server_message_id": "tieA", "conversation_id": "0:1:A:B",
             "message_type": 50001, "sender_uid": "1", "sec_sender": {},
             "content": "", "ext": {}, "create_time": tie_ms, "version": 1,
             "status": 0, "content_obj": None},
            {"server_message_id": "tieB", "conversation_id": "0:1:A:B",
             "message_type": 50001, "sender_uid": "1", "sec_sender": {},
             "content": "", "ext": {}, "create_time": tie_ms, "version": 1,
             "status": 0, "content_obj": None},
        ]
        await self.st.write_im_messages("acc", tied)
        await self.st.flush()
        # tie_ms 落在原 10 行 (1700000000000..1700000009000) 之间:
        # 同毫秒组 = m5 + tieA + tieB 共 3 条 > 页大小 2 (回归死循环)
        seen: set = set()
        before = None
        bsmi = None
        hops = 0
        while hops < 30:
            hops += 1
            rows = self.st.im_messages("acc", "0:1:A:B", limit=2, offset=0,
                                       before=before, before_smi=bsmi)
            if not rows:
                break
            for r in rows:
                seen.add(r["server_message_id"])
            last = rows[-1]
            before = float(last["create_time"]) * 1000.0
            bsmi = str(last["server_message_id"])
        self.assertLessEqual(hops, 12, "键集翻页必须单调推进")
        self.assertEqual(len(seen), 12,
                         "同毫秒伴行不允许被翻页边界永久跳过")


if __name__ == "__main__":
    unittest.main()
