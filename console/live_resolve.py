# -*- coding: utf-8 -*-
"""把 live.douyin.com/<web_rid> 短链与任意直播间链接解析成真实 19 位 room_id。

抖音网页版直播间 URL 路径里的 6~12 位数字通常是 ``web_rid``，而不是 ``room_id``。
大多数 webcast 接口（room_info / enter / chat / ranklist / cart）必须使用 19 位的 ``room_id``。
直接拿 web_rid 或 anchor_id 去请求会得到 30001 或空数据，表现为“未开播”。

本模块采用两级极速解析架构：
1. 优先采用轻量级 HTTP GET 探针 (300ms)，直接从 PC SSR HTML 中正则抽取活跃 ``roomId``。
2. 缓存命中保护机制 (TTL 6 小时)，避免重复解析。
3. 统一入参归一器 ``resolve_any_live_input``，无论是分享链接、root/live 链接、web_rid 还是 room_id，一键获得真实 19 位 room_id 与 anchor_id。
"""
from __future__ import annotations

import asyncio
import re
import ssl
import time
import urllib.request
from typing import Any, Dict, Optional

_CACHE: Dict[str, Dict[str, Any]] = {}
_CACHE_TTL_S = 6 * 3600

_ROOM_ID_RE = re.compile(r"room_id=(\d{15,})")
_ID_STR_RE = re.compile(r'["\']id_str["\']\s*:\s*["\'](\d{15,})["\']')
_ROOM_ID_JSON_RE = re.compile(r'roomId[\\"\']+\s*:\s*[\\"\']+(\d{15,})[\\"\']+')
_WEB_RID_RE = re.compile(r"^\d{6,15}$")

# 直播间链接的多种形态（分享链接 / 关注页 / 发现页 / 短链 / 根路径）
_WEB_RID_PATTERNS = (
    re.compile(r"live\.douyin\.com/(\d{6,15})"),
    re.compile(r"douyin\.com/(?:follow|discover|root|webcast)/live/(\d{6,15})"),
    re.compile(r"douyin\.com/live/(\d{6,15})"),
)
_ANCHOR_RE = re.compile(r"[?&]anchor_id=(\d{6,25})")
_ROOM_ID_Q_RE = re.compile(r"[?&]room_id=(\d{15,25})")
# 手机端抖音分享短链（v.douyin.com/xxxx）及 302 跳转后的 reflow/share 直播页链接
_SHORT_URL_RE = re.compile(r"https?://v\.douyin\.com/[A-Za-z0-9_-]+/?")
_REFLOW_ROOM_RE = re.compile(r"(?:webcast/reflow|share/live|webcast/room)/(\d{15,25})")
# 直播间推荐页 / 列表页把 web_rid 放在查询参数里, 路径是根路径 "/":
#   https://live.douyin.com/?activity_name=&anchor_id=9397334925419
#       &live_web_rid=566373024423&page_type=live_main_page
# 上面按路径匹配的规则会整个漏掉, 必须单独识别 live_web_rid 参数。
_LIVE_WEB_RID_Q_RE = re.compile(r"[?&]live_web_rid=(\d{6,15})")


def expand_short_live_url(raw: str) -> str:
    """将手机分享口令中的 ``https://v.douyin.com/xxxx/`` 极速 302 展开为真实跳转 URL（带缓存）。"""
    m = _SHORT_URL_RE.search(str(raw or ""))
    if not m:
        return ""
    short_url = m.group(0)
    ckey = f"short:{short_url}"
    cached = _CACHE.get(ckey)
    if cached and time.time() - float(cached.get("at") or 0) < _CACHE_TTL_S:
        return str(cached.get("target") or "")

    class _NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            return None

    target = ""
    try:
        ctx = ssl.create_default_context()
        opener = urllib.request.build_opener(
            urllib.request.HTTPSHandler(context=ctx),
            _NoRedirect(),
        )
        req = urllib.request.Request(
            short_url,
            headers={
                "User-Agent": (
                    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
                    "AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148"
                )
            },
        )
        try:
            with opener.open(req, timeout=6) as resp:
                target = str(resp.geturl() or "")
        except urllib.error.HTTPError as exc:
            target = str(exc.headers.get("Location") or "")
    except Exception:
        target = ""

    if target:
        _CACHE[ckey] = {"target": target, "at": time.time()}
    return target


def web_rid_from_input(raw: str) -> str:
    """从分享链接/纯数字里提取 web_rid；已经是 19 位 room_id 时返回空。"""
    s = str(raw or "").strip()
    if not s:
        return ""
    for pattern in _WEB_RID_PATTERNS:
        m = pattern.search(s)
        if m:
            return m.group(1)
    m = _LIVE_WEB_RID_Q_RE.search(s)
    if m:
        return m.group(1)
    if _WEB_RID_RE.match(s) and len(s) < 15:
        return s
    return ""


def parse_live_url(raw: str) -> Dict[str, str]:
    """解析直播间链接里的 web_rid / room_id / anchor_id（兼容 PC 链接、手机分享口令与 v.douyin.com 短链）。"""
    s = str(raw or "").strip()
    out = {"web_rid": "", "room_id": "", "anchor_id": ""}
    if not s:
        return out

    def _scan(text: str) -> None:
        if not out["web_rid"]:
            out["web_rid"] = web_rid_from_input(text)
        if not out["room_id"]:
            m_q = _ROOM_ID_Q_RE.search(text)
            if m_q:
                out["room_id"] = m_q.group(1)
            else:
                m_r = _REFLOW_ROOM_RE.search(text)
                if m_r:
                    out["room_id"] = m_r.group(1)
        if not out["anchor_id"]:
            m_a = _ANCHOR_RE.search(text)
            if m_a:
                out["anchor_id"] = m_a.group(1)

    _scan(s)
    if not out["room_id"] and not out["web_rid"] and _SHORT_URL_RE.search(s):
        expanded = expand_short_live_url(s)
        if expanded:
            _scan(expanded)
    if s.isdigit():
        if len(s) >= 18:
            out["room_id"] = s
        elif len(s) == 16:
            # 16位通常为主播 anchor_id/uid
            out["anchor_id"] = s
        elif 6 <= len(s) < 16:
            out["web_rid"] = s
    return out


def _extract_room_id_from_html(text: str) -> str:
    """从 HTML / JSON 文本中提取真实 19 位 room_id。"""
    for pattern in (_ROOM_ID_JSON_RE, _ID_STR_RE, _ROOM_ID_RE):
        m = pattern.search(text or "")
        if m:
            return m.group(1)
    return ""


def _fast_http_probe(web_rid: str) -> Optional[Dict[str, str]]:
    """极速无头 HTTP GET 探针 (耗时仅 200~500ms)。"""
    url = f"https://live.douyin.com/{web_rid}"
    ctx = ssl.create_default_context()

    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
        ),
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Cookie": "__ac_nonce=0123456789abcdef;",
    }
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, context=ctx, timeout=6) as resp:
            html = resp.read().decode("utf-8", errors="ignore")
            rid = _extract_room_id_from_html(html)
            if rid:
                title = ""
                title_m = re.search(r"<title[^>]*>(.*?)</title>", html, re.S | re.I)
                if title_m:
                    title = re.sub(r"\s+", " ", title_m.group(1)).strip()[:100]
                    title = title.replace(" - 抖音直播", "").replace("【", "").replace("】", "")
                return {"room_id": rid, "title": title}
    except Exception:
        pass
    return None


async def resolve_web_rid(web_rid: str, account_id: Optional[str] = None) -> Dict[str, Any]:
    """将 6~12 位 web_rid 秒级解析为 19 位真实 room_id。
    
    返回 ``{ok, web_rid, room_id, title, url, error}``。
    """
    wr = str(web_rid or "").strip()
    if not _WEB_RID_RE.match(wr):
        return {"ok": False, "web_rid": wr, "room_id": "", "error": "web_rid 格式不正确"}

    cached = _CACHE.get(wr)
    if cached and time.time() - float(cached.get("at") or 0) < _CACHE_TTL_S:
        return {**cached, "cached": True}

    # 1. 优先使用极速轻量 HTTP 探针
    fast_res = await asyncio.to_thread(_fast_http_probe, wr)
    if fast_res and fast_res.get("room_id"):
        record = {
            "ok": True,
            "web_rid": wr,
            "room_id": fast_res["room_id"],
            "title": fast_res.get("title") or "",
            "url": f"https://live.douyin.com/{wr}",
            "at": time.time(),
        }
        _CACHE[wr] = record
        return {**record, "cached": False}

    # 2. 备用：Playwright 浏览器兜底
    try:
        from . import live_browser
        from .accounts import client_for

        client = acct = None
        try:
            client, acct = client_for(account_id)
        except Exception:
            pass

        captured: list[str] = []
        context = await live_browser.new_context(acct=acct, viewport={"width": 1280, "height": 800})
        async with live_browser.guard(context):
            page = await context.new_page()

            async def on_response(resp):
                if "/webcast/room/web/enter/" not in resp.url:
                    return
                try:
                    body = await resp.text()
                except Exception:
                    return
                rid = _extract_room_id_from_html(body)
                if rid and rid not in captured:
                    captured.append(rid)

            page.on("response", lambda resp: asyncio.create_task(on_response(resp)))
            await page.goto(f"https://live.douyin.com/{wr}", wait_until="domcontentloaded", timeout=15000)
            await page.wait_for_timeout(3000)
            html = await page.content()
            rid = captured[0] if captured else _extract_room_id_from_html(html)
            if not rid:
                return {
                    "ok": False,
                    "web_rid": wr,
                    "room_id": "",
                    "error": "页面里没有解析到 room_id（可能链接无效或当前未开播）",
                }
            title = ""
            m = re.search(r"<title[^>]*>(.*?)</title>", html, re.S | re.I)
            if m:
                title = re.sub(r"\s+", " ", m.group(1)).strip()[:100]
            record = {
                "ok": True,
                "web_rid": wr,
                "room_id": rid,
                "title": title,
                "url": f"https://live.douyin.com/{wr}",
                "at": time.time(),
            }
            _CACHE[wr] = record
            return {**record, "cached": False}
    except Exception as exc:
        return {
            "ok": False,
            "web_rid": wr,
            "room_id": "",
            "error": f"直播间解析失败: {exc}",
        }


async def _anchor_live_room(anchor_id: str, account_id: Optional[str] = None) -> Dict[str, Any]:
    """用 anchor_id 查开播状态。

    返回 ``{"room_id": str, "offline": bool, "title": str, "error": str}``：
    · 在播 -> room_id 是 19 位真实房间号
    · 未播 -> offline=True（抖音直播状态接口 user_live 为空）
    """
    out: Dict[str, Any] = {"room_id": "", "offline": False, "title": "", "error": ""}
    aid = str(anchor_id or "").strip()
    if not aid:
        return out
    try:
        from .accounts import client_for
        from .live import user_live_status

        def _probe() -> Dict[str, Any]:
            c, a = client_for(account_id)
            return user_live_status(c, a, aid)

        st = await asyncio.to_thread(_probe)
        data = st.get("data")
        groups = data if isinstance(data, list) else [data]
        for grp in groups:
            if not isinstance(grp, dict):
                continue
            for row in (grp.get("user_live") or []):
                if not isinstance(row, dict):
                    continue
                rid = str(row.get("room_id") or row.get("room_id_str")
                          or row.get("id_str") or "")
                if rid.isdigit() and len(rid) >= 15:
                    out["room_id"] = rid
                    out["title"] = str(row.get("title") or "")
                    return out
        out["offline"] = True
    except Exception as exc:  # noqa: BLE001
        out["error"] = "%s: %s" % (type(exc).__name__, str(exc)[:120])
    return out


async def resolve_any_live_input(raw: str, account_id: Optional[str] = None) -> Dict[str, Any]:
    """通用直播间入参智能归一解析器。
    
    自动识别：
    - 完整直播链接 (如 https://www.douyin.com/root/live/84864309638?anchor_id=4068657889033740...)
    - 网页短链 (如 https://live.douyin.com/272138639768)
    - 纯数字 web_rid (如 84864309638)
    - 真实 19 位 room_id (如 7706042832947317554)
    - 主播 anchor_id (如 4068657889033740)
    
    返回统一结构：
    ``{"ok": bool, "room_id": str, "web_rid": str, "anchor_id": str, "title": str, "error": str}``
    """
    s = str(raw or "").strip()
    if not s:
        return {"ok": False, "error": "请输入直播间链接或房间号"}

    parsed = parse_live_url(s)
    web_rid = parsed.get("web_rid") or ""
    room_id = parsed.get("room_id") or ""
    anchor_id = parsed.get("anchor_id") or ""

    # 若已直接包含 19 位真实 room_id
    if room_id and len(room_id) >= 18:
        return {
            "ok": True,
            "room_id": room_id,
            "web_rid": web_rid,
            "anchor_id": anchor_id,
            "title": "",
            "error": "",
        }

    # 若有 web_rid，发起秒级解析
    if web_rid:
        res = await resolve_web_rid(web_rid, account_id=account_id)
        if res.get("ok"):
            return {
                "ok": True,
                "room_id": str(res.get("room_id") or ""),
                "web_rid": web_rid,
                "anchor_id": anchor_id,
                "title": str(res.get("title") or ""),
                "error": "",
            }
        else:
            # web_rid 解析失败时，用 anchor_id 判断"在播 / 未播"，
            # 避免把"主播没开播"报成"无法解析链接"。
            if anchor_id:
                fb = await _anchor_live_room(anchor_id, account_id)
                if fb.get("room_id"):
                    return {
                        "ok": True,
                        "room_id": str(fb["room_id"]),
                        "web_rid": web_rid,
                        "anchor_id": anchor_id,
                        "title": str(fb.get("title") or ""),
                        "error": "",
                    }
                if fb.get("offline"):
                    return {
                        "ok": False,
                        "room_id": "",
                        "web_rid": web_rid,
                        "anchor_id": anchor_id,
                        "title": "",
                        "error": "该主播当前未开播（抖音直播状态接口无数据），开播后重新抓取即可",
                    }
            return {
                "ok": False,
                "room_id": "",
                "web_rid": web_rid,
                "anchor_id": anchor_id,
                "title": "",
                "error": res.get("error") or "无法解析 web_rid 对应的直播间",
            }

    # 若仅有 anchor_id (如 4068657889033740)，尝试从关注列表或已知精选拉取活跃 room_id
    if anchor_id:
        try:
            from .accounts import client_for
            from .live import follow_feed

            def _fetch_follow_feed() -> Dict[str, Any]:
                c, a = client_for(account_id)
                return follow_feed(c, a)

            ff = await asyncio.to_thread(_fetch_follow_feed)
            for item in ((ff.get("data") or {}).get("data") or []):
                rm = item.get("room") or {}
                owner = rm.get("owner") or {}
                if str(owner.get("id_str") or owner.get("id") or "") == anchor_id:
                    rid = str(rm.get("id_str") or rm.get("id") or "")
                    if rid:
                        return {
                            "ok": True,
                            "room_id": rid,
                            "web_rid": str(owner.get("web_rid") or ""),
                            "anchor_id": anchor_id,
                            "title": rm.get("title") or "",
                            "error": "",
                        }
        except Exception:
            pass

    return {
        "ok": False,
        "room_id": "",
        "web_rid": "",
        "anchor_id": anchor_id,
        "title": "",
        "error": f"无法从输入内容提取到有效的直播房间号: {s}",
    }
