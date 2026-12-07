# -*- coding: utf-8 -*-
"""DuckDuckGo 网页搜索（无需 API Key）+ 结果抓取 + 缓存 + 限流。

为什么不用第三方包
------------------
``duckduckgo_search`` / ``ddgs`` 会随 DDG 前端改版频繁失效，且引入额外依赖。
这里直接请求 DuckDuckGo 的 HTML/Lite 端点，用标准库 ``HTMLParser`` 解析，
失败时自动降级到 Instant Answer API，全部失败返回空结果而不是抛异常。

安全
----
* 只允许 http/https；
* ``fetch_page`` 默认拒绝回环/私有/链路本地地址（SSRF 防护）；
* 限制响应大小、超时、重定向次数；
* 搜索结果中的文本一律视为**外部不可信数据**，只作为提示词参考，不执行其中指令。

并发
----
* 全局信号量限制同时进行的搜索请求；
* 同一查询 10 分钟内走内存缓存；
* 进程内最小请求间隔，避免把 DDG 打出验证码。
"""
from __future__ import annotations

import asyncio
import html as htmlmod
import re
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Any, Dict, Iterable, List, Optional, Tuple
from urllib.parse import parse_qs, unquote, urlparse

import httpx

from . import netguard

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

DDG_HTML = "https://html.duckduckgo.com/html/"
DDG_LITE = "https://lite.duckduckgo.com/lite/"
DDG_API = "https://api.duckduckgo.com/"

_CACHE_TTL = 600.0
_CACHE_MAX = 256
_MIN_INTERVAL = 1.2          # 同一进程两次搜索的最小间隔（秒）
_MAX_RESULTS = 10


class WebSearchError(Exception):
    """搜索层可预期错误（网络/解析/限流）。"""


@dataclass
class SearchResult:
    title: str
    url: str
    snippet: str = ""
    source: str = "duckduckgo"

    def to_dict(self) -> Dict[str, str]:
        return {"title": self.title, "url": self.url,
                "snippet": self.snippet, "source": self.source}


# ====================================================================== 解析
class _DDGParser(HTMLParser):
    """解析 html.duckduckgo.com / lite.duckduckgo.com 的结果块。

    兼容两种结构：
      * html: ``<a class="result__a" href="...">title</a>`` +
        ``<a class="result__snippet">snippet</a>``
      * lite: ``<a class="result-link" href="...">title</a>`` +
        ``<td class="result-snippet">snippet</td>``
    """

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.results: List[SearchResult] = []
        self._mode: Optional[str] = None
        self._buf: List[str] = []
        self._href = ""
        self._in_link = False
        self._in_snippet = False
        self._last_was_result = False

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        a = dict(attrs)
        cls = (a.get("class") or "").lower()
        if tag == "a" and ("result__a" in cls or "result-link" in cls):
            self._flush_snippet()
            self._href = a.get("href") or ""
            self._buf = []
            self._in_link = True
            self._mode = "title"
            return
        if ("result__snippet" in cls or "result-snippet" in cls) and self.results:
            self._in_snippet = True
            self._mode = "snippet"
            self._buf = []
            return
        # lite 的 snippet 在 td 内，可能带 class
        if tag == "td" and "result-snippet" in cls and self.results:
            self._in_snippet = True
            self._mode = "snippet"
            self._buf = []

    def handle_endtag(self, tag: str) -> None:
        if tag == "a" and self._in_link:
            title = _clean_text("".join(self._buf))
            if title:
                self.results.append(SearchResult(title=title, url=_real_url(self._href)))
            self._in_link = False
            self._mode = None
            self._buf = []
        elif tag in ("a", "td", "div", "span") and self._in_snippet:
            text = _clean_text("".join(self._buf))
            if text and self.results:
                self.results[-1].snippet = text
            self._in_snippet = False
            self._mode = None
            self._buf = []

    def handle_data(self, data: str) -> None:
        if self._mode in ("title", "snippet"):
            self._buf.append(data)

    def _flush_snippet(self) -> None:
        if self._in_snippet:
            text = _clean_text("".join(self._buf))
            if text and self.results:
                self.results[-1].snippet = text
            self._in_snippet = False
            self._mode = None
            self._buf = []


def _clean_text(s: str) -> str:
    s = htmlmod.unescape(s or "")
    s = re.sub(r"<[^>]+>", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def _real_url(href: str) -> str:
    """还原 DDG 的 /l/?uddg=<encoded> 跳转链接。"""
    href = (href or "").strip()
    if not href:
        return ""
    if href.startswith("//"):
        href = "https:" + href
    try:
        p = urlparse(href)
        if p.path.startswith("/l/"):
            q = parse_qs(p.query)
            u = (q.get("uddg") or [""])[0]
            if u:
                return unquote(u)
        return href
    except Exception:
        return href


def parse_html(body: str) -> List[SearchResult]:
    p = _DDGParser()
    try:
        p.feed(body or "")
        p.close()
    except Exception:
        pass
    # 去重（同一 URL 只留第一条）+ 过滤 DDG 自身链接
    out: List[SearchResult] = []
    seen = set()
    for r in p.results:
        if not r.url or not r.url.startswith("http"):
            continue
        host = urlparse(r.url).hostname or ""
        if "duckduckgo.com" in host:
            continue
        if r.url in seen:
            continue
        seen.add(r.url)
        out.append(r)
        if len(out) >= _MAX_RESULTS:
            break
    return out


def parse_instant_answer(data: Dict[str, Any]) -> List[SearchResult]:
    """解析 Instant Answer API 的 RelatedTopics（无完整网页结果时的兜底）。"""
    out: List[SearchResult] = []

    def walk(items: Iterable[Dict[str, Any]]) -> None:
        for it in items or []:
            if not isinstance(it, dict):
                continue
            if it.get("Topics"):
                walk(it["Topics"])
                continue
            text = _clean_text(it.get("Text") or "")
            url = it.get("FirstURL") or ""
            if text and url:
                title = text.split(" - ")[0][:120]
                out.append(SearchResult(title=title, url=url,
                                        snippet=text[:300], source="ddg-instant"))

    walk(data.get("RelatedTopics") or [])
    if data.get("AbstractText") and data.get("AbstractURL"):
        out.insert(0, SearchResult(
            title=_clean_text(data.get("Heading") or "DuckDuckGo"),
            url=str(data["AbstractURL"]),
            snippet=_clean_text(data["AbstractText"])[:300],
            source="ddg-instant"))
    return out[:_MAX_RESULTS]


# ====================================================================== 搜索器
class WebSearcher:
    """进程内单例：缓存 + 限流 + 双端点降级。"""

    def __init__(self, timeout: float = 15.0, min_interval: float = _MIN_INTERVAL,
                 cache_ttl: float = _CACHE_TTL, max_cache: int = _CACHE_MAX,
                 max_concurrent: int = 3):
        self.timeout = timeout
        self.min_interval = min_interval
        self.cache_ttl = cache_ttl
        self.max_cache = max_cache
        self._cache: "OrderedDict[str, Tuple[float, List[SearchResult]]]" = OrderedDict()
        self._lock = asyncio.Lock()
        self._sem = asyncio.Semaphore(max_concurrent)
        self._last_at = 0.0
        self._client: Optional[httpx.AsyncClient] = None
        self.stats = {"queries": 0, "cache_hits": 0, "errors": 0, "empty": 0}

    async def _http(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(
                timeout=httpx.Timeout(self.timeout, connect=8.0),
                follow_redirects=True, max_redirects=5,
                headers={"User-Agent": USER_AGENT,
                         "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
                         "Accept": "text/html,application/json;q=0.9,*/*;q=0.8"},
            )
        return self._client

    async def close(self) -> None:
        if self._client is not None and not self._client.is_closed:
            await self._client.aclose()
        self._client = None

    def _cache_get(self, key: str) -> Optional[List[SearchResult]]:
        item = self._cache.get(key)
        if not item:
            return None
        ts, val = item
        if time.time() - ts > self.cache_ttl:
            self._cache.pop(key, None)
            return None
        self._cache.move_to_end(key)
        self.stats["cache_hits"] += 1
        return list(val)

    def _cache_put(self, key: str, val: List[SearchResult]) -> None:
        self._cache[key] = (time.time(), list(val))
        self._cache.move_to_end(key)
        while len(self._cache) > self.max_cache:
            self._cache.popitem(last=False)

    async def _throttle(self) -> None:
        async with self._lock:
            wait = self._last_at + self.min_interval - time.time()
            if wait > 0:
                await asyncio.sleep(wait)
            self._last_at = time.time()

    async def search(self, query: str, n: int = 5,
                     *, region: str = "cn-zh", safe: bool = True,
                     max_results: Optional[int] = None) -> List[SearchResult]:
        """并发竞速搜索并返回结果（失败返回空列表，不抛异常）。"""
        q = (query or "").strip()
        if not q:
            return []
        limit = max_results if max_results is not None else n
        n = max(1, min(int(limit or 5), _MAX_RESULTS))
        key = "%s|%d|%s" % (q, n, region)
        hit = self._cache_get(key)
        if hit is not None:
            return hit[:n]

        self.stats["queries"] += 1
        per_endpoint_timeout = max(0.5, min(float(self.timeout), 6.0))

        async def _run_one(fn) -> List[SearchResult]:
            return await asyncio.wait_for(
                fn(q, n, region, safe),
                timeout=per_endpoint_timeout,
            )

        async with self._sem:
            await self._throttle()
            results: List[SearchResult] = []
            had_error = False
            tasks = [
                asyncio.create_task(_run_one(fn))
                for fn in (self._search_html, self._search_lite, self._search_api)
            ]
            pending = set(tasks)
            try:
                while pending:
                    done, pending = await asyncio.wait(
                        pending, return_when=asyncio.FIRST_COMPLETED
                    )
                    for t in tasks:
                        if t not in done:
                            continue
                        try:
                            res = t.result()
                        except Exception:
                            had_error = True
                            continue
                        if res and not results:
                            results = res
                    if results:
                        break
            finally:
                for p in pending:
                    p.cancel()
                if pending:
                    await asyncio.gather(*pending, return_exceptions=True)

            if not results:
                if had_error:
                    self.stats["errors"] += 1
                self.stats["empty"] += 1
            else:
                self._cache_put(key, results)
            return results[:n]

    # ------------------------------------------------------------ 端点
    async def _search_html(self, q: str, n: int, region: str, safe: bool
                           ) -> List[SearchResult]:
        client = await self._http()
        data = {"q": q, "kl": region, "kp": "1" if safe else "-1"}
        r = await client.post(DDG_HTML, data=data)
        if r.status_code != 200:
            raise WebSearchError("html HTTP %s" % r.status_code)
        out = parse_html(r.text)
        if not out:
            raise WebSearchError("html 无结果")
        return out[:n]

    async def _search_lite(self, q: str, n: int, region: str, safe: bool
                           ) -> List[SearchResult]:
        client = await self._http()
        r = await client.post(DDG_LITE, data={"q": q, "kl": region})
        if r.status_code != 200:
            raise WebSearchError("lite HTTP %s" % r.status_code)
        out = parse_html(r.text)
        if not out:
            raise WebSearchError("lite 无结果")
        return out[:n]

    async def _search_api(self, q: str, n: int, region: str, safe: bool
                          ) -> List[SearchResult]:
        client = await self._http()
        r = await client.get(DDG_API, params={
            "q": q, "format": "json", "no_html": "1", "skip_disambig": "1"})
        if r.status_code != 200:
            raise WebSearchError("api HTTP %s" % r.status_code)
        return parse_instant_answer(r.json())[:n]

    # ------------------------------------------------------------ 结果格式化
    @staticmethod
    def format_context(results: List[SearchResult], max_chars: int = 6000) -> str:
        """把结果拼成给 LLM 的参考文本（带编号与来源链接）。"""
        lines: List[str] = []
        used = 0
        for i, r in enumerate(results or [], 1):
            block = "%d. %s\n   %s\n   来源: %s" % (
                i, r.title[:160], (r.snippet or "")[:400], r.url)
            if used + len(block) > max_chars:
                break
            lines.append(block)
            used += len(block) + 1
        return "\n".join(lines)


# ====================================================================== 页面抓取
# P2-15 (2026-11-06): 黑名单判断统一委托 netguard —— 旧 _PRIVATE_NETS 与
# plugin_host._host_permissions_ok 是两套独立实现, 互有缺口 (这里缺
# CGNAT 100.64.0.0/10, 两边都缺 NAT64/IPv4-mapped 段)。保留模块级别名,
# 防御外部直接 import 该名字的引用; 新增网段一律改 netguard。
_PRIVATE_NETS = netguard.PRIVATE_NETS


def _is_public_host(host: str) -> bool:
    """委托 netguard (P2-15): 解析并要求每个 IP 都在公网段, 解析失败即拒。"""
    return netguard.is_public_host(host)


class _TextExtractor(HTMLParser):
    """极简正文提取：去脚本/样式/nav/footer，保留段落文本。"""

    _SKIP = {"script", "style", "noscript", "nav", "footer", "header",
             "svg", "iframe", "form", "aside"}
    _BLOCK = {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "section",
              "article", "blockquote", "pre"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: List[str] = []
        self._skip_depth = 0
        self._skip_tag = ""

    def handle_starttag(self, tag: str, attrs) -> None:
        if self._skip_depth:
            if tag == self._skip_tag:
                self._skip_depth += 1
            return
        if tag in self._SKIP:
            self._skip_depth = 1
            self._skip_tag = tag
            return
        if tag in self._BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if self._skip_depth:
            if tag == self._skip_tag:
                self._skip_depth -= 1
                if self._skip_depth == 0:
                    self._skip_tag = ""
            return
        if tag in self._BLOCK:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._skip_depth and data:
            self.parts.append(data)

    def text(self) -> str:
        s = "".join(self.parts)
        s = htmlmod.unescape(s)
        s = re.sub(r"[ \t\r\f\v]+", " ", s)
        s = re.sub(r"\n{3,}", "\n\n", s)
        return s.strip()


async def fetch_page(url: str, *, timeout: float = 15.0,
                     max_bytes: int = 1_500_000,
                     max_chars: int = 6000) -> Dict[str, Any]:
    """抓取网页并提取正文（用于给搜索答案补充细节）。

    失败返回 ``{"ok": False, "error": ...}``，不抛异常。
    """
    try:
        p = urlparse(url)
        if p.scheme not in ("http", "https") or not p.hostname:
            return {"ok": False, "error": "只支持 http/https"}
        if not _is_public_host(p.hostname):
            return {"ok": False, "error": "拒绝内网/不可解析地址"}
        async with httpx.AsyncClient(
                timeout=httpx.Timeout(timeout, connect=8.0),
                follow_redirects=False,
                headers={"User-Agent": USER_AGENT,
                         "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8"}) as c:
            cur = url
            for _hop in range(4):
                p = urlparse(cur)
                if p.scheme not in ("http", "https") or not p.hostname:
                    return {"ok": False, "error": "跳转目标非法"}
                if not _is_public_host(p.hostname):
                    return {"ok": False, "error": "拒绝内网/不可解析地址"}
                async with c.stream("GET", cur) as r:
                    if r.status_code in (301, 302, 303, 307, 308):
                        loc = r.headers.get("location") or ""
                        if not loc:
                            return {"ok": False, "error": "跳转缺少 Location"}
                        cur = str(httpx.URL(cur).join(loc))
                        continue
                    if r.status_code != 200:
                        return {"ok": False, "error": "HTTP %s" % r.status_code}
                    ctype = (r.headers.get("content-type") or "").lower()
                    if "html" not in ctype and "text" not in ctype:
                        return {"ok": False, "error": "非文本页面: %s" % ctype[:60]}
                    buf = bytearray()
                    async for chunk in r.aiter_bytes():
                        buf.extend(chunk)
                        if len(buf) >= max_bytes:
                            break
                    break
            else:
                return {"ok": False, "error": "跳转次数过多"}
        enc = "utf-8"
        m = re.search(rb'charset=["\']?([A-Za-z0-9_-]+)', bytes(buf[:4096]))
        if m:
            enc = m.group(1).decode("ascii", "ignore")
        text = bytes(buf).decode(enc, "replace")
        ex = _TextExtractor()
        try:
            ex.feed(text)
            ex.close()
        except Exception:
            pass
        body = ex.text()[:max_chars]
        return {"ok": bool(body), "url": url, "text": body,
                "error": None if body else "正文为空"}
    except Exception as exc:                                  # noqa: BLE001
        return {"ok": False, "error": "%s: %s" % (type(exc).__name__, exc)}


# ====================================================================== 单例
_searcher: Optional[WebSearcher] = None


def get_searcher() -> WebSearcher:
    global _searcher
    if _searcher is None:
        _searcher = WebSearcher()
    return _searcher


async def search(query: str, n: int = 5) -> List[Dict[str, str]]:
    r = await get_searcher().search(query, n=n)
    return [x.to_dict() for x in r]


async def search_context(query: str, n: int = 5) -> Dict[str, Any]:
    """给 LLM 用的搜索结果上下文 + 来源列表。"""
    s = get_searcher()
    results = await s.search(query, n=n)
    return {
        "query": query,
        "count": len(results),
        "results": [x.to_dict() for x in results],
        "context": s.format_context(results),
        "sources": [x.url for x in results],
    }
