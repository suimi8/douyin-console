# -*- coding: utf-8 -*-
"""作品分页回归: 必须先写作品再存游标, 且不能因整页重复提前收工。"""
from __future__ import annotations

import unittest

from console.aweme_async import AwemeClient


class _FakeStore:
    def __init__(self) -> None:
        self.ops: list[tuple] = []

    def load_cursor(self, key: str):
        return None

    async def write_aweme_stats(self, rows) -> None:
        self.ops.append(("write", [r["aweme_id"] for r in rows]))

    async def save_cursor(self, key: str, value) -> None:
        self.ops.append(("cursor", value["cursor"], value["done"],
                         list(value["seen"])))


class AwemePaginationTest(unittest.IsolatedAsyncioTestCase):
    async def test_write_precedes_cursor_and_duplicate_page_continues(self) -> None:
        store = _FakeStore()
        client = AwemeClient(None, None, http=object(), store=store)
        pages = [
            {"aweme_list": [{"aweme_id": "1"}], "has_more": True,
             "max_cursor": 100},
            # 整页都是已见作品, 但游标前进且还有下一页: 不能提前 done
            {"aweme_list": [{"aweme_id": "1"}], "has_more": True,
             "max_cursor": 200},
            {"aweme_list": [{"aweme_id": "2"}], "has_more": False,
             "max_cursor": 300},
        ]
        calls = {"n": 0}

        async def fake_get(ep, extra):
            i = calls["n"]
            calls["n"] += 1
            return pages[i]

        client.get = fake_get  # type: ignore[assignment]
        out = await client._paged("aweme_post", "posts", "sec", 10, 2,
                                  delay=0)
        self.assertTrue(out["done"])
        self.assertEqual([x["aweme_id"] for x in out["items"]], ["1", "2"])
        self.assertEqual(calls["n"], 3)

        # 每页顺序: write -> cursor; 且第一页的游标在写入 1 之后
        first_write = next(i for i, op in enumerate(store.ops)
                           if op[0] == "write")
        first_cursor = next(i for i, op in enumerate(store.ops)
                            if op[0] == "cursor")
        self.assertLess(first_write, first_cursor)
        final_cursor = [op for op in store.ops if op[0] == "cursor"][-1]
        self.assertTrue(final_cursor[2])
        self.assertEqual(final_cursor[1], 300)


if __name__ == "__main__":
    unittest.main()
