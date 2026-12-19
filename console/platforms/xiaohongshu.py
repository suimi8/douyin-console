# -*- coding: utf-8 -*-
"""小红书平台适配器 (`platform_id = "xiaohongshu"`)。

提供：
  * ``XIAOHONGSHU_SPEC`` — 平台声明式规格 (``status="active"``);
  * ``resolve_xhs_target`` — 识别 ``explore`` / ``discovery/item`` / ``user/profile`` 链接、
    24 位 hex 笔记 ID 及 ``xhslink.com`` 短链（短链展开内置 ``console.netguard`` SSRF 校验），
    自动提取 ``note_id``、``xsec_token``、``xsec_source``;
  * ``XiaohongshuClient`` — 真实协议客户端，解析 ``window.__INITIAL_STATE__``（安全处理 JS
    ``undefined``）并在受风控/门禁时平滑降级到 OpenGraph ``<meta>`` 标签解析，支持
    ``edith.xiaohongshu.com/api/sns/web/v2/user/me`` 账号登录态探测;
  * ``XiaohongshuPlatformAdapter`` — 标准 ``PlatformAdapter``，含平台事件注册与凭据健康体检。
"""
from __future__ import annotations

import html as html_lib
import json
import re
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit

import httpx

from .. import http_impersonate, netguard
from .base import PlatformAdapter, PlatformSpec

_REAL_HTTPX_CLIENT = httpx.Client
_REAL_HTTPX_ASYNC_CLIENT = httpx.AsyncClient

XIAOHONGSHU_SPEC = PlatformSpec(
    platform_id="xiaohongshu",
    name="小红书",
    name_en="Xiaohongshu",
    icon="📕",
    color="#ff2442",
    status="active",
    description="小红书协议扫码登录、AI 选题与图文成稿、定时协议发布、笔记解析与私域获客",
    description_en="Xiaohongshu protocol QR login, AI note studio, scheduled protocol publishing & note parsing",
    auth_methods=("cookie", "qr", "protocol"),
    capabilities=("parse", "publish", "ai_studio", "qrcode_login", "comment_ai", "im_bot", "lead_radar", "analytics"),
    required_cookies=("a1", "web_session"),
    optional_cookies=("webId", "gid", "xsecappid"),
    api_prefix="/api/platforms/xiaohongshu",
    plugin_namespace="xiaohongshu",
    sort_order=20,
)

XHS_EXPLORE_BASE = "https://www.xiaohongshu.com/explore/"
XHS_API_USER_ME = "https://edith.xiaohongshu.com/api/sns/web/v2/user/me"

_PINNED_XHS_HOSTS = ("www.xiaohongshu.com", "edith.xiaohongshu.com")
_ALLOWED_REDIRECT_DOMAINS = ("xhslink.com", "xiaohongshu.com")

DEFAULT_XHS_HTML_HEADERS: Dict[str, str] = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Referer": "https://www.xiaohongshu.com/",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
}

DEFAULT_XHS_API_HEADERS: Dict[str, str] = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Referer": "https://www.xiaohongshu.com/",
    "Origin": "https://www.xiaohongshu.com",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
}

_XHS_URL_RE = re.compile(
    r"https?://(?:www\.|m\.)?xiaohongshu\.com/"
    r"(?:explore|discovery/item|user/profile/[0-9a-fA-F]{16,32})/([0-9a-fA-F]{24})([^\s\"'<>】」》]*)",
    re.IGNORECASE,
)
_XHS_SHORT_URL_RE = re.compile(
    r"(?:https?://)?(xhslink\.com/[0-9A-Za-z_\-/.?=&%]+)",
    re.IGNORECASE,
)
_BARE_NOTE_ID_RE = re.compile(r"^([0-9a-fA-F]{24})$")
_INITIAL_STATE_START_RE = re.compile(r"window\.__INITIAL_STATE__\s*=\s*")
_JS_STR_OR_UNDEF_RE = re.compile(r'"(?:\\.|[^"\\])*"|\bundefined\b')
_META_TAG_RE = re.compile(r"<meta\b[^>]*>", re.IGNORECASE)
_META_ATTR_RE = re.compile(
    r'([a-zA-Z_:][-a-zA-Z0-9_:.]*)\s*=\s*(?:"([^"]*)"|\'([^\']*)\'|([^\s"\'=<>`]+))',
    re.IGNORECASE,
)


def _host_matches_domains(host: str, domains: Tuple[str, ...]) -> bool:
    h = (host or "").strip().lower().rstrip(".")
    if not h:
        return False
    for d in domains:
        if h == d or h.endswith("." + d):
            return True
    return False


def _assert_pinned_https_url(url: str, allowed_hosts: Tuple[str, ...]) -> None:
    parsed = urlsplit(url)
    if parsed.scheme.lower() != "https":
        raise ValueError(f"拒绝非 HTTPS 请求: {url!r}")
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host or host not in allowed_hosts:
        raise ValueError(f"目标域名不在受信任白名单内: {host!r}")
    lit = netguard.literal_ip_ok(host)
    if lit is not None:
        raise ValueError(f"拒绝直连 IP 地址: {host!r}")


def _assert_safe_redirect_url(url: str) -> str:
    """校验短链与重定向目标 URL（域名白名单 + console.netguard 公网校验）。"""
    parsed = urlsplit(url)
    if parsed.scheme.lower() not in ("http", "https"):
        raise ValueError(f"非法协议: {parsed.scheme!r}")
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host:
        raise ValueError("URL 缺少主机名")
    lit = netguard.literal_ip_ok(host)
    if lit is not None:
        ok_lit, why_lit = lit
        raise ValueError(
            f"SSRF 拦截: 禁止直连 IP ({why_lit or host})"
            if not ok_lit
            else f"SSRF 拦截: 不允许 IP 跳转 ({host})"
        )
    if not _host_matches_domains(host, _ALLOWED_REDIRECT_DOMAINS):
        raise ValueError(f"SSRF 拦截: 非小红书域名 ({host})")
    ok_dns, why_dns = netguard.resolved_ips_ok(host)
    if not ok_dns:
        raise ValueError(f"SSRF 拦截: {why_dns}")
    return url


def _build_canonical_note_url(
    note_id: str,
    xsec_token: str = "",
    xsec_source: str = "",
) -> str:
    base = f"{XHS_EXPLORE_BASE}{note_id}"
    params: Dict[str, str] = {}
    if xsec_token:
        params["xsec_token"] = xsec_token
    if xsec_source:
        params["xsec_source"] = xsec_source
    if params:
        return f"{base}?{urlencode(params)}"
    return base


def _extract_direct_xhs_target(text: str) -> Dict[str, str]:
    """纯本地识别小红书笔记 URL 或 24 位 hex ID（不发网络请求）。"""
    s = (text or "").strip()
    if not s:
        return {}

    m = _XHS_URL_RE.search(s)
    if m:
        note_id = m.group(1).lower()
        tail = (m.group(2) or "").rstrip(").,;!?")
        qs_part = ""
        if "?" in tail:
            qs_part = tail.split("?", 1)[1].split("#", 1)[0]
        qs = parse_qs(qs_part, keep_blank_values=False)
        xsec_token = str((qs.get("xsec_token") or [""])[0]).strip()
        xsec_source = str((qs.get("xsec_source") or [""])[0]).strip()
        res: Dict[str, str] = {
            "kind": "note",
            "note_id": note_id,
            "url": _build_canonical_note_url(note_id, xsec_token, xsec_source),
        }
        if xsec_token:
            res["xsec_token"] = xsec_token
        if xsec_source:
            res["xsec_source"] = xsec_source
        return res

    m = _BARE_NOTE_ID_RE.match(s)
    if m:
        note_id = m.group(1).lower()
        return {
            "kind": "note",
            "note_id": note_id,
            "url": _build_canonical_note_url(note_id),
        }

    return {}


def _build_xhs_sync_client(
    *,
    headers: Dict[str, str],
    timeout: float,
    cookies: Optional[Dict[str, str]] = None,
    proxy_url: Optional[str] = None,
) -> Any:
    """构造小红书同步客户端：优先 curl_cffi Chrome 指纹，不可用或单测拦截 httpx 时回退 httpx.Client。"""
    if httpx.Client is _REAL_HTTPX_CLIENT and http_impersonate.has_curl_cffi():
        return http_impersonate.sync_client(
            headers=dict(headers),
            cookies=dict(cookies) if cookies else None,
            proxy=proxy_url,
            timeout=float(timeout),
            impersonate="chrome",
            follow_redirects=False,
            trust_env=False,
        )
    kw: Dict[str, Any] = {
        "headers": dict(headers),
        "timeout": float(timeout),
        "follow_redirects": False,
        "trust_env": False,
    }
    if cookies:
        kw["cookies"] = dict(cookies)
    if proxy_url:
        kw["proxy"] = proxy_url
    return httpx.Client(**kw)


def _build_xhs_async_client(
    *,
    headers: Dict[str, str],
    timeout: float,
    cookies: Optional[Dict[str, str]] = None,
    proxy_url: Optional[str] = None,
) -> Any:
    """构造小红书异步客户端：优先 curl_cffi AsyncSession，不可用或单测拦截 httpx 时回退 httpx.AsyncClient。"""
    if httpx.AsyncClient is _REAL_HTTPX_ASYNC_CLIENT and http_impersonate.has_curl_cffi():
        return http_impersonate.async_client(
            headers=dict(headers),
            cookies=dict(cookies) if cookies else None,
            proxy=proxy_url,
            timeout=float(timeout),
            impersonate="chrome",
            follow_redirects=False,
            trust_env=False,
        )
    kw: Dict[str, Any] = {
        "headers": dict(headers),
        "timeout": float(timeout),
        "follow_redirects": False,
        "trust_env": False,
    }
    if cookies:
        kw["cookies"] = dict(cookies)
    if proxy_url:
        kw["proxy"] = proxy_url
    return httpx.AsyncClient(**kw)


def _expand_xhs_short_url(
    short_url: str,
    *,
    proxy_url: Optional[str] = None,
    timeout: float = 5.0,
    max_hops: int = 5,
) -> str:
    """安全展开 xhslink.com 短链（逐跳校验 SSRF + 5s 超时）。"""
    url = short_url.strip()
    if not url.lower().startswith(("http://", "https://")):
        url = "https://" + url

    current = url
    with _build_xhs_sync_client(
        headers=dict(DEFAULT_XHS_HTML_HEADERS),
        timeout=float(timeout),
        proxy_url=proxy_url,
    ) as client:
        for _ in range(max_hops):
            _assert_safe_redirect_url(current)
            resp = client.get(current)
            loc = resp.headers.get("location") or resp.headers.get("Location") or ""
            if resp.status_code in (301, 302, 303, 307, 308) and loc:
                next_url = urljoin(current, loc.strip())
                _assert_safe_redirect_url(next_url)
                if _extract_direct_xhs_target(next_url):
                    return next_url
                current = next_url
                continue
            return str(resp.url or current)
    return current


def resolve_xhs_target(
    raw: str,
    *,
    proxy_url: Optional[str] = None,
    timeout: float = 5.0,
) -> Dict[str, str]:
    """识别小红书笔记链接 / 24 位 hex ID / xhslink.com 短链，并提取 xsec_token。"""
    text = (raw or "").strip()
    if not text:
        return {}

    direct = _extract_direct_xhs_target(text)
    if direct:
        return direct

    m = _XHS_SHORT_URL_RE.search(text)
    if m:
        short_part = m.group(1).rstrip(").,;!?】」》\"'")
        short_url = "https://" + short_part
        expanded = _expand_xhs_short_url(
            short_url,
            proxy_url=proxy_url,
            timeout=timeout,
        )
        direct_after = _extract_direct_xhs_target(expanded)
        if direct_after:
            direct_after["expanded_from"] = short_url
            return direct_after

    return {}


def _parse_cn_count(value: Any) -> int:
    """将小红书互动计数（含 '1.2万' / '3千' / '100+' / 整数）规整为 int。"""
    if value is None or isinstance(value, bool):
        return 0
    if isinstance(value, (int, float)):
        return max(0, int(value))
    s = str(value).strip().replace(",", "").replace("+", "")
    if not s:
        return 0
    try:
        if s.endswith(("万", "w", "W")):
            return max(0, int(round(float(s[:-1]) * 10000)))
        if s.endswith(("千", "k", "K")):
            return max(0, int(round(float(s[:-1]) * 1000)))
        return max(0, int(float(s)))
    except ValueError:
        return 0


def _extract_balanced_json_object(text: str, start_idx: int) -> Optional[str]:
    n = len(text)
    if start_idx >= n or text[start_idx] != "{":
        return None
    depth = 0
    in_str = False
    escaped = False
    for i in range(start_idx, n):
        ch = text[i]
        if in_str:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[start_idx : i + 1]
    return None


def _js_undefined_to_null(raw_js: str) -> str:
    """安全将 JS 字面量 undefined 替换为 JSON null（绝不误改双引号字符串内部）。"""
    return _JS_STR_OR_UNDEF_RE.sub(
        lambda m: m.group(0) if m.group(0).startswith('"') else "null",
        raw_js,
    )


def _extract_initial_state(html_text: str) -> Optional[Dict[str, Any]]:
    if not html_text:
        return None
    m = _INITIAL_STATE_START_RE.search(html_text)
    if not m:
        return None
    brace_idx = html_text.find("{", m.end())
    if brace_idx < 0:
        return None
    raw_obj = _extract_balanced_json_object(html_text, brace_idx)
    if not raw_obj:
        return None
    sanitized = _js_undefined_to_null(raw_obj)
    try:
        parsed = json.loads(sanitized)
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None


def _extract_note_dict_from_state(state: Dict[str, Any], note_id: str) -> Optional[Dict[str, Any]]:
    note_section = state.get("note")
    if not isinstance(note_section, dict):
        return None
    detail_map = note_section.get("noteDetailMap")
    if isinstance(detail_map, dict):
        # 优先精确匹配 note_id
        entry = detail_map.get(note_id)
        if isinstance(entry, dict) and isinstance(entry.get("note"), dict) and entry["note"]:
            return entry["note"]
        # 大小写或单键兜底
        for k, v in detail_map.items():
            if isinstance(v, dict) and isinstance(v.get("note"), dict) and v["note"]:
                if str(k).lower() == note_id.lower() or len(detail_map) == 1:
                    return v["note"]
    direct_note = note_section.get("note")
    if isinstance(direct_note, dict) and direct_note:
        return direct_note
    return None


def _extract_og_meta(html_text: str) -> Dict[str, str]:
    """解析 HTML 中的 OpenGraph (<meta property="og:*">) 与基础 meta 标签。"""
    out: Dict[str, str] = {}
    if not html_text:
        return out
    for tag in _META_TAG_RE.findall(html_text):
        attrs: Dict[str, str] = {}
        for m in _META_ATTR_RE.finditer(tag):
            k = (m.group(1) or "").strip().lower()
            v = m.group(2) if m.group(2) is not None else (
                m.group(3) if m.group(3) is not None else (m.group(4) or "")
            )
            attrs[k] = html_lib.unescape(v.strip())
        key = (attrs.get("property") or attrs.get("name") or "").lower()
        content = attrs.get("content") or ""
        if key and content and key not in out:
            out[key] = content
    return out


def _extract_image_urls(image_list: Any) -> List[str]:
    urls: List[str] = []
    if not isinstance(image_list, list):
        return urls
    for item in image_list:
        if isinstance(item, str) and item.strip():
            urls.append(item.strip())
            continue
        if not isinstance(item, dict):
            continue
        url = (
            item.get("urlDefault")
            or item.get("urlPre")
            or item.get("url")
            or ""
        )
        if not url and isinstance(item.get("infoList"), list) and item["infoList"]:
            first = item["infoList"][0]
            if isinstance(first, dict):
                url = first.get("url") or ""
        url = str(url or "").strip()
        if url and url not in urls:
            urls.append(url)
    return urls


class XiaohongshuClient:
    """小红书笔记解析与登录态检测客户端（支持带 Cookie 或公开降级模式）。"""

    def __init__(
        self,
        account: Any = None,
        *,
        proxy_url: Optional[str] = None,
        cookies: Optional[Dict[str, str]] = None,
        timeout: float = 10.0,
        **kw: Any,
    ) -> None:
        self.platform = "xiaohongshu"
        self.spec = XIAOHONGSHU_SPEC
        self._account = account
        acct_cookies = dict(getattr(account, "cookies", None) or {}) if account is not None else {}
        if cookies:
            acct_cookies.update(cookies)
        self.cookies: Dict[str, str] = acct_cookies
        self.sign_material: Dict[str, str] = (
            dict(getattr(account, "sign_material", None) or {}) if account is not None else {}
        )
        acct_proxy = (
            account.get_proxy_url()
            if (account is not None and hasattr(account, "get_proxy_url"))
            else getattr(account, "proxy_url", None)
        )
        self.proxy_url: Optional[str] = proxy_url or acct_proxy or None
        self.timeout: float = float(timeout)
        self.options: Dict[str, Any] = dict(kw)

    def _build_http_client(
        self,
        headers: Dict[str, str],
        timeout: Optional[float] = None,
    ) -> Any:
        return _build_xhs_sync_client(
            headers=headers,
            timeout=float(timeout if timeout is not None else self.timeout),
            cookies=self.cookies or None,
            proxy_url=self.proxy_url,
        )

    def _build_async_http_client(
        self,
        headers: Dict[str, str],
        timeout: Optional[float] = None,
    ) -> Any:
        return _build_xhs_async_client(
            headers=headers,
            timeout=float(timeout if timeout is not None else self.timeout),
            cookies=self.cookies or None,
            proxy_url=self.proxy_url,
        )

    def parse_content(self, target: str) -> Dict[str, Any]:
        """解析小红书笔记（优先 __INITIAL_STATE__，风控/门禁时平滑降级到 OpenGraph）。"""
        try:
            resolved = resolve_xhs_target(target, proxy_url=self.proxy_url, timeout=5.0)
        except ValueError as exc:
            return {
                "ok": False,
                "platform": "xiaohongshu",
                "error": str(exc),
                "hint": "请检查分享链接域名是否合法",
            }
        except httpx.TimeoutException:
            return {
                "ok": False,
                "platform": "xiaohongshu",
                "error": "展开 xhslink.com 短链超时",
                "hint": "请稍后重试或直接粘贴完整小红书笔记链接",
            }
        except Exception as exc:
            return {
                "ok": False,
                "platform": "xiaohongshu",
                "error": f"短链解析失败 ({type(exc).__name__})",
                "hint": "请检查网络/代理配置后重试",
            }

        if not resolved or not resolved.get("note_id"):
            return {
                "ok": False,
                "platform": "xiaohongshu",
                "error": "无法识别小红书笔记链接或 24 位笔记 ID（支持 explore / discovery/item / xhslink.com / 24 位 hex ID）",
                "hint": "请粘贴完整的小红书笔记链接或 24 位笔记 ID",
            }

        note_id = resolved["note_id"]
        xsec_token = resolved.get("xsec_token", "")
        xsec_source = resolved.get("xsec_source", "")
        canonical_url = _build_canonical_note_url(note_id, xsec_token, xsec_source)

        fetch_url = f"{XHS_EXPLORE_BASE}{note_id}"
        _assert_pinned_https_url(fetch_url, _PINNED_XHS_HOSTS)
        params: Dict[str, str] = {}
        if xsec_token:
            params["xsec_token"] = xsec_token
        if xsec_source:
            params["xsec_source"] = xsec_source

        try:
            with self._build_http_client(DEFAULT_XHS_HTML_HEADERS) as client:
                resp = client.get(fetch_url, params=params or None)
        except httpx.TimeoutException:
            return {
                "ok": False,
                "platform": "xiaohongshu",
                "content_type": "image_text",
                "item_id": note_id,
                "url": canonical_url,
                "error": "请求小红书页面超时",
                "hint": "请检查网络或代理连通性后重试",
            }
        except httpx.HTTPError as exc:
            return {
                "ok": False,
                "platform": "xiaohongshu",
                "content_type": "image_text",
                "item_id": note_id,
                "url": canonical_url,
                "error": f"请求小红书页面网络错误 ({type(exc).__name__})",
                "hint": "请检查网络或代理设置",
            }
        except Exception as exc:
            return {
                "ok": False,
                "platform": "xiaohongshu",
                "content_type": "image_text",
                "item_id": note_id,
                "url": canonical_url,
                "error": f"请求小红书页面异常 ({type(exc).__name__})",
                "hint": "请稍后重试",
            }

        if resp.status_code in (301, 302, 303, 307, 308):
            loc = resp.headers.get("location") or resp.headers.get("Location") or ""
            return {
                "ok": False,
                "platform": "xiaohongshu",
                "content_type": "image_text",
                "item_id": note_id,
                "title": "",
                "desc": "",
                "cover": "",
                "images": [],
                "tags": [],
                "url": canonical_url,
                "author": {"uid": "", "name": "", "avatar": ""},
                "stats": {"likes": 0, "comments": 0, "favorites": 0, "shares": 0},
                "error": f"小红书触发页面重定向 (HTTP {resp.status_code})",
                "hint": (
                    "触发登录或安全验证门禁，请绑定有效小红书 Cookie (a1 + web_session) "
                    "并附带包含 xsec_token 的分享链接"
                    + ("（目标跳转至验证页）" if ("captcha" in loc.lower() or "login" in loc.lower()) else "")
                ),
            }

        if resp.status_code in (401, 403, 461, 471):
            return {
                "ok": False,
                "platform": "xiaohongshu",
                "content_type": "image_text",
                "item_id": note_id,
                "title": "",
                "desc": "",
                "cover": "",
                "images": [],
                "tags": [],
                "url": canonical_url,
                "author": {"uid": "", "name": "", "avatar": ""},
                "stats": {"likes": 0, "comments": 0, "favorites": 0, "shares": 0},
                "error": f"小红书风控拦截 (HTTP {resp.status_code})",
                "hint": "请绑定有效小红书 Cookie (a1 + web_session) 或配置住宅代理后重试",
            }

        if resp.status_code >= 400:
            return {
                "ok": False,
                "platform": "xiaohongshu",
                "content_type": "image_text",
                "item_id": note_id,
                "url": canonical_url,
                "error": f"小红书页面返回 HTTP {resp.status_code}",
                "hint": "请确认笔记 ID 是否存在或已被作者删除",
            }

        html_text = resp.text or ""

        # 1) 主路径: 解析 window.__INITIAL_STATE__
        state = _extract_initial_state(html_text)
        note_obj = _extract_note_dict_from_state(state, note_id) if state else None
        if note_obj:
            return self._normalize_initial_state_note(note_obj, note_id, canonical_url)

        # 2) 降级路径: 解析 OpenGraph <meta> 标签
        og = _extract_og_meta(html_text)
        og_title = og.get("og:title") or ""
        og_desc = og.get("og:description") or og.get("description") or ""
        og_image = og.get("og:image") or ""
        og_type = og.get("og:type") or ""
        keywords_raw = og.get("keywords") or ""
        og_tags = [t.strip() for t in re.split(r"[,，]", keywords_raw) if t.strip()]

        if og_title or og_desc or og_image:
            content_type = "video" if "video" in og_type.lower() else "image_text"
            return {
                "ok": True,
                "platform": "xiaohongshu",
                "content_type": content_type,
                "item_id": note_id,
                "title": og_title,
                "desc": og_desc,
                "cover": og_image,
                "images": [og_image] if og_image else [],
                "tags": og_tags,
                "url": canonical_url,
                "author": {"uid": "", "name": "", "avatar": ""},
                "stats": {"likes": 0, "comments": 0, "favorites": 0, "shares": 0},
                "hint": "未获取到完整 __INITIAL_STATE__，已降级提取 OpenGraph 元信息；绑定有效 Cookie 及 xsec_token 可获得完整互动数据",
                "source": "og_meta",
            }

        return {
            "ok": False,
            "platform": "xiaohongshu",
            "content_type": "image_text",
            "item_id": note_id,
            "title": "",
            "desc": "",
            "cover": "",
            "images": [],
            "tags": [],
            "url": canonical_url,
            "author": {"uid": "", "name": "", "avatar": ""},
            "stats": {"likes": 0, "comments": 0, "favorites": 0, "shares": 0},
            "error": "小红书页面未包含可解析的笔记数据（可能触发风控或需要登录）",
            "hint": "请绑定有效小红书 Cookie (a1 + web_session) 并携带完整分享链接 (含 xsec_token) 后重试",
        }

    def _normalize_initial_state_note(
        self,
        note: Dict[str, Any],
        note_id: str,
        canonical_url: str,
    ) -> Dict[str, Any]:
        raw_type = str(note.get("type") or "").strip().lower()
        has_video = bool(note.get("video")) and raw_type == "video"
        content_type = "video" if (raw_type == "video" or has_video) else "image_text"

        images = _extract_image_urls(note.get("imageList") or note.get("image_list"))
        cover = images[0] if images else ""
        if not cover and isinstance(note.get("cover"), dict):
            cover = str(note["cover"].get("urlDefault") or note["cover"].get("url") or "")

        tags: List[str] = []
        for tag in note.get("tagList") or note.get("tag_list") or []:
            if isinstance(tag, dict) and tag.get("name"):
                name = str(tag["name"]).strip()
                if name and name not in tags:
                    tags.append(name)
            elif isinstance(tag, str) and tag.strip():
                if tag.strip() not in tags:
                    tags.append(tag.strip())

        user = note.get("user") if isinstance(note.get("user"), dict) else {}
        interact = (
            note.get("interactInfo")
            if isinstance(note.get("interactInfo"), dict)
            else (note.get("interact_info") if isinstance(note.get("interact_info"), dict) else {})
        )

        resolved_id = str(note.get("noteId") or note.get("note_id") or note_id).strip() or note_id

        return {
            "ok": True,
            "platform": "xiaohongshu",
            "content_type": content_type,
            "item_id": resolved_id,
            "title": str(note.get("title") or ""),
            "desc": str(note.get("desc") or ""),
            "cover": cover,
            "images": images,
            "tags": tags,
            "url": canonical_url,
            "author": {
                "uid": str(user.get("userId") or user.get("user_id") or ""),
                "name": str(user.get("nickname") or ""),
                "avatar": str(user.get("avatar") or ""),
            },
            "stats": {
                "likes": _parse_cn_count(interact.get("likedCount") or interact.get("liked_count")),
                "comments": _parse_cn_count(interact.get("commentCount") or interact.get("comment_count")),
                "favorites": _parse_cn_count(interact.get("collectedCount") or interact.get("collected_count")),
                "shares": _parse_cn_count(interact.get("shareCount") or interact.get("share_count")),
            },
            "hint": "",
            "source": "initial_state",
        }

    def check_account(self) -> Dict[str, Any]:
        """调用 edith.xiaohongshu.com/api/sns/web/v2/user/me 检测账号登录态（绝不泄露 Cookie）。"""
        _assert_pinned_https_url(XHS_API_USER_ME, _PINNED_XHS_HOSTS)
        try:
            with self._build_http_client(DEFAULT_XHS_API_HEADERS) as client:
                resp = client.get(XHS_API_USER_ME)
        except httpx.TimeoutException:
            return {
                "ok": False,
                "platform": "xiaohongshu",
                "logged_in": False,
                "uid": "",
                "nickname": "",
                "avatar": "",
                "hint": "检测小红书账号登录态超时，请检查网络/代理后重试",
            }
        except httpx.HTTPError as exc:
            return {
                "ok": False,
                "platform": "xiaohongshu",
                "logged_in": False,
                "uid": "",
                "nickname": "",
                "avatar": "",
                "hint": f"请求小红书接口网络异常 ({type(exc).__name__})",
            }
        except Exception as exc:
            return {
                "ok": False,
                "platform": "xiaohongshu",
                "logged_in": False,
                "uid": "",
                "nickname": "",
                "avatar": "",
                "hint": f"检测异常 ({type(exc).__name__})",
            }

        if resp.status_code in (461, 471):
            return {
                "ok": False,
                "platform": "xiaohongshu",
                "logged_in": False,
                "uid": "",
                "nickname": "",
                "avatar": "",
                "hint": f"触发小红书安全验证/风控 (HTTP {resp.status_code})，请稍后或更换代理并在浏览器刷新 Cookie",
            }
        if resp.status_code in (401, 403):
            return {
                "ok": False,
                "platform": "xiaohongshu",
                "logged_in": False,
                "uid": "",
                "nickname": "",
                "avatar": "",
                "hint": f"小红书 Cookie 已失效或无权限 (HTTP {resp.status_code})，请重新导入 a1 与 web_session",
            }

        try:
            payload = resp.json()
        except ValueError:
            return {
                "ok": False,
                "platform": "xiaohongshu",
                "logged_in": False,
                "uid": "",
                "nickname": "",
                "avatar": "",
                "hint": f"小红书接口返回非 JSON 响应 (HTTP {resp.status_code})，可能触发风控验证",
            }

        if not isinstance(payload, dict):
            return {
                "ok": False,
                "platform": "xiaohongshu",
                "logged_in": False,
                "uid": "",
                "nickname": "",
                "avatar": "",
                "hint": "小红书接口返回结构异常",
            }

        data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
        is_guest = bool(data.get("guest"))
        uid = str(data.get("user_id") or data.get("userId") or data.get("red_id") or "").strip()
        success = payload.get("success") is not False and payload.get("code") in (0, None)
        logged_in = bool(resp.status_code == 200 and success and not is_guest and uid)

        if logged_in:
            desc_val = str(data.get("desc") or "").strip()
            red_id_val = str(data.get("red_id") or "").strip()
            avatar_val = str(data.get("imageb") or data.get("images") or data.get("avatar") or "").strip()
            ip_loc = str(data.get("ip_location") or "").strip()
            prof: Dict[str, Any] = {
                "uid": uid,
                "nickname": str(data.get("nickname") or ""),
                "avatar_url": avatar_val,
                "handle": red_id_val,
                "red_id": red_id_val,
                "desc": desc_val,
                "signature": desc_val,
                "ip_location": ip_loc,
            }
            # 尽力补拉一次 otherinfo（获取更完整个人简介 desc、粉丝/关注/获赞与收藏）
            try:
                other_resp = self._http_get(
                    f"https://edith.xiaohongshu.com/api/sns/web/v1/user/otherinfo?target_user_id={uid}",
                    extra_headers={
                        "Accept": "application/json, text/plain, */*",
                        "Origin": "https://www.xiaohongshu.com",
                        "Referer": f"https://www.xiaohongshu.com/user/profile/{uid}",
                    },
                )
                if other_resp.status_code == 200:
                    op = other_resp.json()
                    od = op.get("data") if isinstance(op, dict) and isinstance(op.get("data"), dict) else {}
                    basic = od.get("basic_info") if isinstance(od.get("basic_info"), dict) else {}
                    if basic:
                        if basic.get("desc") and str(basic.get("desc")).strip():
                            desc_val = str(basic.get("desc")).strip()
                            prof["desc"] = desc_val
                            prof["signature"] = desc_val
                        if basic.get("red_id"):
                            red_id_val = str(basic.get("red_id")).strip()
                            prof["handle"] = red_id_val
                            prof["red_id"] = red_id_val
                        if basic.get("imageb") or basic.get("images"):
                            avatar_val = str(basic.get("imageb") or basic.get("images")).strip()
                            prof["avatar_url"] = avatar_val
                        if basic.get("ip_location"):
                            prof["ip_location"] = str(basic.get("ip_location")).strip()
                    for it in (od.get("interactions") if isinstance(od.get("interactions"), list) else []):
                        if not isinstance(it, dict):
                            continue
                        itype = str(it.get("type") or "").strip().lower()
                        raw_c = str(it.get("count") or "").strip().lower().replace(",", "").replace("+", "")
                        if not raw_c:
                            continue
                        try:
                            if raw_c.endswith("万") or raw_c.endswith("w"):
                                c_int = int(float(raw_c[:-1]) * 10000)
                            elif raw_c.endswith("千") or raw_c.endswith("k"):
                                c_int = int(float(raw_c[:-1]) * 1000)
                            else:
                                c_int = int(float(raw_c))
                        except (TypeError, ValueError):
                            continue
                        if itype == "fans":
                            prof["follower_count"] = c_int
                        elif itype == "follows":
                            prof["following_count"] = c_int
                        elif itype == "interaction":
                            prof["favorited_count"] = c_int
            except Exception:
                pass
            return {
                "ok": True,
                "platform": "xiaohongshu",
                "logged_in": True,
                "uid": uid,
                "nickname": prof["nickname"],
                "avatar": avatar_val,
                "red_id": red_id_val,
                "desc": desc_val,
                "profile": prof,
                "hint": "",
            }

        upstream_msg = str(payload.get("msg") or payload.get("message") or "").strip()
        if is_guest:
            hint = "当前 Cookie 仅处于游客态 (guest=true)，请重新登录并更新 web_session"
        elif upstream_msg:
            hint = f"小红书登录态校验未通过: {upstream_msg}"
        else:
            hint = "小红书登录态已失效，请重新导入有效 Cookie (a1 + web_session)"

        return {
            "ok": False,
            "platform": "xiaohongshu",
            "logged_in": False,
            "uid": "",
            "nickname": "",
            "avatar": "",
            "hint": hint,
        }


class XiaohongshuPlatformAdapter(PlatformAdapter):
    """小红书官方一级平台适配器。"""

    spec = XIAOHONGSHU_SPEC

    def register_events(self) -> None:
        from .. import events as ev_mod

        ev_mod.register_event(
            "xhs.note.captured",
            "小红书笔记采集命中",
            ["account_id", "note_id", "title", "author_id"],
            platform="xiaohongshu",
            high_rate=False,
        )
        ev_mod.register_event(
            "xhs.comment.received",
            "小红书笔记新评论",
            ["account_id", "note_id", "comment_id", "content"],
            platform="xiaohongshu",
            high_rate=True,
        )
        ev_mod.register_event(
            "xhs.im.message",
            "小红书私信新消息",
            ["account_id", "conversation_id", "sender_id", "content"],
            platform="xiaohongshu",
            high_rate=True,
        )

    def derive_sign_material(
        self,
        cookies: Dict[str, str],
        uid: Any = None,
    ) -> Dict[str, str]:
        ck = cookies or {}
        sm: Dict[str, str] = {}
        if uid is not None and str(uid).strip():
            sm["uid"] = str(uid).strip()
        if ck.get("a1"):
            sm["a1_present"] = "1"
        if ck.get("webId"):
            sm["webId"] = str(ck["webId"])
        return sm

    def material_report(self, account: Any) -> Dict[str, Any]:
        ck = getattr(account, "cookies", None) or {}
        checked_keys = ("a1", "web_session", "webId", "gid", "xsecappid")
        missing = [k for k in self.spec.required_cookies if not ck.get(k)]
        usable = bool(ck.get("a1") and ck.get("web_session"))
        rep: Dict[str, Any] = {
            "platform": "xiaohongshu",
            "platform_status": self.spec.status,
            "cookie_count": len(ck),
            "cookies": {k: bool(ck.get(k)) for k in checked_keys},
            "missing_required": list(missing),
            "missing_cookies": list(missing),
            "missing_sign": [],
            "usable": usable,
            "ready": usable,
        }
        for k in ("a1", "web_session", "webId", "gid"):
            v = str(ck.get(k) or "")
            rep[k] = {"present": bool(v), "len": len(v)}
        return rep

    def build_client(self, account: Any = None, **kw: Any) -> XiaohongshuClient:
        return XiaohongshuClient(account=account, **kw)
