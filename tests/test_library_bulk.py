# -*- coding: utf-8 -*-
"""任务 9: 资料库批量删除/清空 (library_delete_many / library_clear) 行为。"""
from __future__ import annotations

import os
import tempfile
import unittest

from console.store import Store


class LibraryBulkTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "console.db")
        self.st = Store(self.path)
        await self.st.start()

    async def asyncTearDown(self) -> None:
        await self.st.close()
        self.tmp.cleanup()

    async def _seed(self, kind: str, n: int) -> None:
        for i in range(n):
            await self.st.library_upsert(
                kind, f"{kind}_id_{i}", f"{kind} {i}", {}, "task9test")

    async def _stats(self) -> dict:
        """提交完队列再读, 避免 submit 仅入队的时序差异。"""
        await self.st.flush()
        return dict(self.st.library_stats())

    async def test_delete_many_and_ignore_bad_ids(self) -> None:
        await self._seed("video", 5)
        await self.st.flush()
        ids = [r["id"] for r in self.st.query(
            "SELECT id FROM library_items ORDER BY id LIMIT 2")]
        self.assertEqual(len(ids), 2)
        n = await self.st.library_delete_many([ids[0], ids[1], "bad"])
        st = await self._stats()
        self.assertEqual(n, 2)
        self.assertEqual(int(st["by_kind"].get("video", 0)), 3)
        # 空数组无害
        self.assertEqual(await self.st.library_delete_many([]), 0)

    async def test_clear_kind_keeps_other_kinds(self) -> None:
        await self._seed("video", 3)
        await self._seed("user", 2)
        await self.st.library_clear("video")
        st = await self._stats()
        self.assertEqual(int(st["by_kind"].get("video", 0)), 0)
        self.assertEqual(int(st["by_kind"].get("user", 0)), 2)
        self.assertEqual(int(st["total"]), 2)

    async def test_clear_all(self) -> None:
        await self._seed("video", 2)
        await self._seed("post", 3)
        await self.st.library_clear(None)
        st = await self._stats()
        self.assertEqual(int(st["total"]), 0)


if __name__ == "__main__":
    unittest.main()
