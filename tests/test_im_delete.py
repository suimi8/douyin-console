"""IM 会话删除 / 置顶年龄过滤的离线测试。"""

from __future__ import annotations

import tempfile
import time
import unittest

from console.store import Store


class TestImConversationDelete(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        self.tmp.close()
        self.st = Store(self.tmp.name)
        await self.st.start()
        old = time.time() - 40 * 86400
        await self.st.write_im_conversations("a", [{
            "conversation_id": "0:1:1:2",
            "peer_uid": "2",
            "update_time": old,
            "pinned": True,
            "type": 1,
        }])
        await self.st.flush()

    async def asyncTearDown(self) -> None:
        await self.st.close()

    async def test_pinned_can_be_hidden_by_age(self) -> None:
        kept = self.st.im_conversations(
            "a", inactive_days=30, include_pinned=True)
        hidden = self.st.im_conversations(
            "a", inactive_days=30, include_pinned=False)
        self.assertEqual(len(kept), 1)
        self.assertEqual(len(hidden), 0)

    async def test_delete_pinned_conversation(self) -> None:
        res = self.st.delete_im_conversations("a", ["0:1:1:2"])
        self.assertEqual(res["conversations"], 1)
        rows = self.st.im_conversations("a", inactive_days=0)
        self.assertEqual(rows, [])
