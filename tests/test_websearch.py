# -*- coding: utf-8 -*-
"""DuckDuckGo 解析/缓存/格式化离线测试。"""
import unittest

from console.websearch import (SearchResult, WebSearcher, _real_url,
                               parse_html, parse_instant_answer)


HTML = """
<html><body>
<div class="result">
  <a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.com%2Fa&amp;rut=1">Example <b>A</b></a>
  <a class="result__snippet">这是 <b>示例</b> 摘要一。</a>
</div>
<div class="result">
  <a class="result__a" href="https://example.org/b">Example B</a>
  <a class="result__snippet">摘要二 &amp; 更多。</a>
</div>
</body></html>
"""


class WebSearchTest(unittest.TestCase):
    def test_real_url(self):
        self.assertEqual(
            _real_url("//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.com%2Fa"),
            "https://example.com/a")
        self.assertEqual(_real_url("https://example.com/x"),
                         "https://example.com/x")

    def test_parse_html(self):
        rs = parse_html(HTML)
        self.assertEqual(len(rs), 2)
        self.assertEqual(rs[0].url, "https://example.com/a")
        self.assertEqual(rs[0].title, "Example A")
        self.assertIn("示例", rs[0].snippet)
        self.assertEqual(rs[1].url, "https://example.org/b")

    def test_parse_instant_answer(self):
        data = {"AbstractText": "抽象说明", "AbstractURL": "https://ex.com",
                "Heading": "标题",
                "RelatedTopics": [{"Text": "相关 - 说明",
                                   "FirstURL": "https://ex.com/2"}]}
        rs = parse_instant_answer(data)
        self.assertGreaterEqual(len(rs), 2)
        self.assertEqual(rs[0].url, "https://ex.com")

    def test_format_context(self):
        s = WebSearcher.format_context([
            SearchResult("T1", "https://a", "S1"),
            SearchResult("T2", "https://b", "S2")])
        self.assertIn("1. T1", s)
        self.assertIn("来源: https://a", s)
        self.assertIn("2. T2", s)

    def test_cache(self):
        s = WebSearcher()
        s._cache_put("q", [SearchResult("T", "https://a", "S")])
        hit = s._cache_get("q")
        self.assertIsNotNone(hit)
        self.assertEqual(hit[0].title, "T")
        self.assertEqual(s.stats["cache_hits"], 1)
        self.assertIsNone(s._cache_get("missing"))


if __name__ == "__main__":
    unittest.main()
