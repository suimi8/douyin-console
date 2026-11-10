# -*- coding: utf-8 -*-
"""IM 内联表情: parse_message 的 inline_emoji 产物 + 当名字形态。"""
from __future__ import annotations

import unittest

from console import im_emoji
from console.im import parse_message


def _row(mt: int, co: dict, **kw) -> dict:
    row = {"message_type": mt, "content_obj": co, "content": "",
           "content_text": None, "ext": None}
    row.update(kw)
    return row


class InlineEmojiTest(unittest.TestCase):
    def setUp(self) -> None:
        self.count = im_emoji.emoji_count()

    def test_map_loads_from_asset(self) -> None:
        if self.count == 0:
            self.skipTest("emoji 资产不在位 (console/data/im_emoji_map.json)")
        self.assertGreater(self.count, 300)
        urls = im_emoji.urls_for("[捂脸]")
        self.assertTrue(urls, "[捂脸] 应有映射")
        self.assertTrue(urls[0].startswith("https://"))

    def test_text_inline_emoji_output(self) -> None:
        if self.count == 0:
            self.skipTest("emoji 资产不在位")
        p = parse_message(_row(7, {"aweType": 700, "text": "[666][666][捂脸] 好"}))
        self.assertEqual(p["kind"], "text")
        self.assertEqual([e["name"] for e in p["inline_emoji"]],
                         ["[666]", "[捂脸]"])
        for e in p["inline_emoji"]:
            self.assertTrue(e["url"].startswith("https://"))

    def test_unmapped_mark_stays_literal(self) -> None:
        if self.count == 0:
            self.skipTest("emoji 资产不在位")
        p = parse_message(_row(7, {"text": "拉下v[人脸不存在名] [机智]"}))
        names = [e["name"] for e in p["inline_emoji"]]
        self.assertEqual(names, ["[机智]"])     # 未映射名绝不进 inline_emoji

    def test_no_marks_gives_empty_list(self) -> None:
        p = parse_message(_row(7, {"text": "普通文本没有表情"}))
        self.assertEqual(p["inline_emoji"], [])

    def test_scan_grupo(self) -> None:
        if self.count == 0:
            self.skipTest("emoji 资产不在位")
        got = im_emoji.scan("[赞][赞] [不存在名]")
        self.assertEqual([g["name"] for g in got], ["[赞]"])
        self.assertEqual(im_emoji.scan(""), [])
        self.assertEqual(im_emoji.scan("no brackets"), [])

    def test_other_kinds_untouched(self) -> None:
        p = parse_message(_row(5, {"url": {"url_list": ["https://x/y.webp"]},
                                   "keyword": "哈哈"}))
        self.assertEqual(p["kind"], "sticker")
        self.assertEqual(p["inline_emoji"], [])
        self.assertTrue(p["images"])


if __name__ == "__main__":
    unittest.main()
