# -*- coding: utf-8 -*-
"""小黄车价格补全 / 库存状态归一回归。"""
from __future__ import annotations

import unittest
from unittest.mock import patch

from console import live


class _Acct:
    sign_material = {}
    cookies = {}


class LiveCartPriceTest(unittest.TestCase):
    def setUp(self) -> None:
        live._PRICE_CACHE.clear()
        self.calls = []

    def _fetch(self, client, acct, host, path, extra, body=b"{}",
               method="POST", ctype="", timeout=30):
        self.calls.append(path)
        if path.endswith("/live/promotions/page/"):
            return {"ok": True, "data": {
                "total": 3, "next_offset": 3,
                "promotions": [
                    {"index": 1, "product_id": "p1", "promotion_id": "p1",
                     "title": "one", "min_price": -1, "max_price": -1,
                     "stock_num": 0, "in_stock": True, "can_sold": True},
                    {"index": 2, "product_id": "p2", "promotion_id": "p2",
                     "title": "two", "min_price": -1, "max_price": -1,
                     "stock_num": 0, "in_stock": False, "can_sold": True},
                    {"index": 3, "product_id": "p3", "promotion_id": "p3",
                     "title": "three", "min_price": -1, "max_price": -1,
                     "stock_num": 0, "in_stock": True, "can_sold": False},
                ],
            }}
        if path.endswith("/related_video"):
            pid = extra["product_id"]
            if pid == "p2":
                return {"ok": True, "data": {"product_card": {"name": "two"}}}
            if pid == "p3":
                raise RuntimeError("boom")
            return {"ok": True, "data": {"product_card": {
                "product_id": pid, "price": 12345, "sales": 7,
                "name": "one", "product_url": "https://example/item/p1",
            }}}
        raise AssertionError(path)

    def test_price_enrichment_and_stock_state(self) -> None:
        with patch.object(live, "_fetch_bff", side_effect=self._fetch):
            out = live.cart_list(object(), _Acct(), "r1", author_id="a1")

        self.assertTrue(out["ok"])
        self.assertEqual(out["price_enriched"], 1)
        p1, p2, p3 = out["products"]
        self.assertEqual(p1["price"], 12345)
        self.assertEqual(p1["min_price"], 12345)
        self.assertEqual(p1["price_str"], "¥123.45")
        self.assertEqual(p1["price_source"], "seo_related_video")
        self.assertEqual(p1["stock_state"], "in_stock")
        self.assertIsNone(p2["price"])
        self.assertEqual(p2["stock_state"], "out_of_stock")
        self.assertIsNone(p3["price"])
        self.assertEqual(p3["stock_state"], "stopped")
        self.assertEqual(len([p for p in self.calls if p.endswith("related_video")]), 3)

    def test_price_cache_avoids_refetch(self) -> None:
        with patch.object(live, "_fetch_bff", side_effect=self._fetch):
            live.cart_list(object(), _Acct(), "r1", author_id="a1")
            n = len([p for p in self.calls if p.endswith("related_video")])
            live.cart_list(object(), _Acct(), "r1", author_id="a1")
            n2 = len([p for p in self.calls if p.endswith("related_video")])
        self.assertEqual(n, 3)
        self.assertEqual(n2, 3)

    def test_with_price_false_skips_related_video(self) -> None:
        with patch.object(live, "_fetch_bff", side_effect=self._fetch):
            out = live.cart_list(object(), _Acct(), "r1", author_id="a1",
                                 with_price=False)
        self.assertTrue(out["ok"])
        self.assertEqual(out["price_enriched"], 0)
        self.assertFalse(any(p.endswith("related_video") for p in self.calls))


if __name__ == "__main__":
    unittest.main()
