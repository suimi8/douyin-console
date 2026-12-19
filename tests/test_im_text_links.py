# -*- coding: utf-8 -*-
"""文本消息超链提取 (parse_message 的 links 产物)。

背景: 私信正文里用户粘贴的分享链接 (https://v.douyin.com/ 短链、www 链接)
要能点击打开; URL 全部来自文本本体实测, 中文全角标点尾巴单独剥掉。
"""
from __future__ import annotations

import unittest

from console.im import parse_message


def _row(mt: int, co: dict, **kw) -> dict:
    row = {"message_type": mt, "content_obj": co, "content": "",
           "content_text": None, "ext": None}
    row.update(kw)
    return row


class ImTextLinksTest(unittest.TestCase):
    def test_short_link_and_full_url_extracted(self) -> None:
        text = ("复制打开抖音 https://v.douyin.com/iAkrTwS/ 直接看,"
                " 完整版 https://www.douyin.com/video/7690579281039632118。")
        p = parse_message(_row(7, {"aweType": 700, "text": text}))
        self.assertEqual(p["kind"], "text")
        urls = [l["url"] for l in (p["links"] or [])]
        self.assertEqual(urls, [
            "https://v.douyin.com/iAkrTwS/",
            "https://www.douyin.com/video/7690579281039632118",
        ])

    def test_chinese_punct尾巴不污染链接(self) -> None:
        text = "链接在句尾 https://v.douyin.com/iAkrTwS/。去看看"
        p = parse_message(_row(7, {"aweType": 700, "text": text}))
        urls = [l["url"] for l in (p["links"] or [])]
        self.assertEqual(urls, ["https://v.douyin.com/iAkrTwS/"])

    def test_dup_and_limit_and_no_url(self) -> None:
        p = parse_message(_row(7, {"aweType": 700,
                                   "text": "没有链接的普通文本 [捂脸]"}))
        self.assertEqual(p["links"], [])
        dup = ("https://v.douyin.com/iAkrTwS/ 又 https://v.douyin.com/iAkrTwS/"
               " 再 https://v.douyin.com/iAkrTwS/")
        p2 = parse_message(_row(7, {"aweType": 700, "text": dup}))
        self.assertEqual(len(p2["links"]), 1, "同一 URL 去重")

    def test_non_text_kind_no_links(self) -> None:
        # 卡片/系统等不走文本 links (卡片跳转走 link 字典, 不混用)
        p = parse_message(_row(1, {"command_type": 123}))
        self.assertFalse(p.get("links"))


if __name__ == "__main__":
    unittest.main()
