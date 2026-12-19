# -*- coding: utf-8 -*-
"""B站平台适配器 (`platform_id = "bilibili"`)。

提供：
  * ``BILIBILI_SPEC`` — 平台声明式规格 (``status="active"``);
  * ``resolve_bilibili_target`` — 识别 BV 号、av 号、视频/直播间 URL 与 ``b23.tv`` 短链
    （短链展开内置 ``console.netguard`` SSRF 校验与逐跳域名白名单）;
  * ``BilibiliClient`` — 基于 ``httpx.Client`` 的真实协议客户端（支持匿名公网查询与带
    Cookie/代理账号查询），实现 ``parse_content()`` 与 ``check_account()``;
  * ``BilibiliPlatformAdapter`` — 标准 ``PlatformAdapter``，含平台事件注册与凭据健康体检。
"""
from __future__ import annotations

import re
from typing import Any, Dict, Optional, Tuple
from urllib.parse import urljoin, urlsplit

import httpx

from .. import netguard
from .base import PlatformAdapter, PlatformSpec

BILIBILI_SPEC = PlatformSpec(
    platform_id="bilibili",
    name="B站",
    name_en="Bilibili",
    icon="📺",
    color="#00a1d6",
    status="active",
    description="B站视频/直播解析、UP 主监控、直播弹幕分析与评论区 AI 互动",
    description_en="Bilibili video/live parsing, creator tracking, live danmaku & comment AI",
    auth_methods=("cookie", "qr"),
    capabilities=("parse", "live_monitor", "comment_ai", "analytics"),
    required_cookies=("SESSDATA", "bili_jct"),
    optional_cookies=("DedeUserID", "buvid3", "buvid4"),
    api_prefix="/api/platforms/bilibili",
    plugin_namespace="bilibili",
    sort_order=30,
)

BILIBILI_API_VIEW = "https://api.bilibili.com/x/web-interface/view"
BILIBILI_API_LIVE_INFO = "https://api.live.bilibili.com/room/v1/Room/get_info"
BILIBILI_API_NAV = "https://api.bilibili.com/x/web-interface/nav"
BILIBILI_API_CARD = "https://api.bilibili.com/x/web-interface/card"

_PINNED_API_HOSTS = ("api.bilibili.com", "api.live.bilibili.com")
_ALLOWED_REDIRECT_DOMAINS = ("b23.tv", "bili2233.cn", "bilibili.com")

DEFAULT_BILIBILI_HEADERS: Dict[str, str] = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Referer": "https://www.bilibili.com/",
    "Origin": "https://www.bilibili.com",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
}

_LIVE_URL_RE = re.compile(
    r"https?://live\.bilibili\.com/(?:(?:blanc|h5)/)?(\d+)",
    re.IGNORECASE,
)
_VIDEO_BV_URL_RE = re.compile(
    r"https?://(?:www\.|m\.)?bilibili\.com/video/(BV[0-9A-Za-z]{10})",
    re.IGNORECASE,
)
_VIDEO_AV_URL_RE = re.compile(
    r"https?://(?:www\.|m\.)?bilibili\.com/video/av(\d+)",
    re.IGNORECASE,
)
_SHORT_URL_RE = re.compile(
    r"(?:https?://)?((?:b23\.tv|bili2233\.cn)/[0-9A-Za-z_\-/.]+)",
    re.IGNORECASE,
)
_BARE_BV_RE = re.compile(r"\b(BV[0-9A-Za-z]{10})\b")
_BARE_AV_RE = re.compile(r"^(?:av|AV)(\d+)$")


def _safe_int(value: Any, default: int = 0) -> int:
    try:
        if value is None or isinstance(value, bool):
            return default
        return int(value)
    except (TypeError, ValueError):
        return default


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
        raise ValueError(f"SSRF 拦截: 禁止直连 IP ({why_lit or host})" if not ok_lit else f"SSRF 拦截: 不允许 IP 跳转 ({host})")
    if not _host_matches_domains(host, _ALLOWED_REDIRECT_DOMAINS):
        raise ValueError(f"SSRF 拦截: 非 B站 域名 ({host})")
    ok_dns, why_dns = netguard.resolved_ips_ok(host)
    if not ok_dns:
        raise ValueError(f"SSRF 拦截: {why_dns}")
    return url


def _normalize_bv(raw_bv: str) -> str:
    return "BV" + raw_bv[2:] if raw_bv[:2].lower() == "bv" else raw_bv


def _extract_direct_bilibili_target(text: str) -> Dict[str, str]:
    """纯本地识别 B站 视频/直播间目标（不发任何网络请求）。"""
    s = (text or "").strip()
    if not s:
        return {}

    m = _LIVE_URL_RE.search(s)
    if m:
        rid = m.group(1)
        return {
            "kind": "live",
            "room_id": rid,
            "url": f"https://live.bilibili.com/{rid}",
        }

    m = _VIDEO_BV_URL_RE.search(s)
    if m:
        bvid = _normalize_bv(m.group(1))
        return {
            "kind": "video",
            "bvid": bvid,
            "url": f"https://www.bilibili.com/video/{bvid}",
        }

    m = _VIDEO_AV_URL_RE.search(s)
    if m:
        aid = m.group(1)
        return {
            "kind": "video",
            "aid": aid,
            "url": f"https://www.bilibili.com/video/av{aid}",
        }

    m = _BARE_BV_RE.search(s)
    if m:
        bvid = _normalize_bv(m.group(1))
        return {
            "kind": "video",
            "bvid": bvid,
            "url": f"https://www.bilibili.com/video/{bvid}",
        }

    m = _BARE_AV_RE.match(s)
    if m:
        aid = m.group(1)
        return {
            "kind": "video",
            "aid": aid,
            "url": f"https://www.bilibili.com/video/av{aid}",
        }

    return {}


def _expand_b23_short_url(
    short_url: str,
    *,
    proxy_url: Optional[str] = None,
    timeout: float = 5.0,
    max_hops: int = 5,
) -> str:
    """安全展开 b23.tv 短链（逐跳校验 SSRF + 5s 超时）。"""
    url = short_url.strip()
    if not url.lower().startswith(("http://", "https://")):
        url = "https://" + url

    client_kw: Dict[str, Any] = {
        "headers": dict(DEFAULT_BILIBILI_HEADERS),
        "timeout": float(timeout),
        "follow_redirects": False,
    }
    if proxy_url:
        client_kw["proxy"] = proxy_url

    current = url
    with httpx.Client(**client_kw) as client:
        for _ in range(max_hops):
            _assert_safe_redirect_url(current)
            resp = client.get(current)
            loc = resp.headers.get("location") or resp.headers.get("Location") or ""
            if resp.status_code in (301, 302, 303, 307, 308) and loc:
                next_url = urljoin(current, loc.strip())
                _assert_safe_redirect_url(next_url)
                if _extract_direct_bilibili_target(next_url):
                    return next_url
                current = next_url
                continue
            final_url = str(resp.url or current)
            return final_url
    return current


def resolve_bilibili_target(
    raw: str,
    *,
    proxy_url: Optional[str] = None,
    timeout: float = 5.0,
) -> Dict[str, str]:
    """识别 B站 BV号 / av号 / 视频链接 / 直播间链接 / b23.tv 短链。"""
    text = (raw or "").strip()
    if not text:
        return {}

    direct = _extract_direct_bilibili_target(text)
    if direct:
        return direct

    m = _SHORT_URL_RE.search(text)
    if m:
        short_part = m.group(1).rstrip(").,;!?】」》\"'")
        short_url = "https://" + short_part
        expanded = _expand_b23_short_url(
            short_url,
            proxy_url=proxy_url,
            timeout=timeout,
        )
        direct_after = _extract_direct_bilibili_target(expanded)
        if direct_after:
            direct_after["expanded_from"] = short_url
            return direct_after

    return {}


class BilibiliClient:
    """B站公开内容解析与登录态检测客户端（支持匿名与托管账号双模式）。"""

    def __init__(
        self,
        account: Any = None,
        *,
        proxy_url: Optional[str] = None,
        cookies: Optional[Dict[str, str]] = None,
        timeout: float = 10.0,
        **kw: Any,
    ) -> None:
        self.platform = "bilibili"
        self.spec = BILIBILI_SPEC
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

    def _build_http_client(self, timeout: Optional[float] = None) -> httpx.Client:
        kw: Dict[str, Any] = {
            "headers": dict(DEFAULT_BILIBILI_HEADERS),
            "timeout": float(timeout if timeout is not None else self.timeout),
            "follow_redirects": False,
        }
        if self.cookies:
            kw["cookies"] = dict(self.cookies)
        if self.proxy_url:
            kw["proxy"] = self.proxy_url
        return httpx.Client(**kw)

    def _get_json(self, url: str, params: Optional[Dict[str, Any]] = None) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
        _assert_pinned_https_url(url, _PINNED_API_HOSTS)
        try:
            with self._build_http_client() as client:
                resp = client.get(url, params=params)
        except httpx.TimeoutException:
            return None, "请求 B站接口超时，请稍后重试"
        except httpx.HTTPError as exc:
            return None, f"请求 B站接口网络错误 ({type(exc).__name__})"
        except Exception as exc:
            return None, f"请求 B站接口异常 ({type(exc).__name__})"

        if resp.status_code >= 400:
            return None, f"B站接口返回 HTTP {resp.status_code}"
        try:
            payload = resp.json()
        except ValueError:
            return None, "B站接口返回非 JSON 响应"
        if not isinstance(payload, dict):
            return None, "B站接口返回结构异常"
        return payload, None

    def parse_content(self, target: str) -> Dict[str, Any]:
        """解析 B站 视频 (BV/av/b23.tv) 或直播间信息为统一内容模型。"""
        try:
            resolved = resolve_bilibili_target(target, proxy_url=self.proxy_url, timeout=5.0)
        except ValueError as exc:
            return {
                "ok": False,
                "platform": "bilibili",
                "error": str(exc),
            }
        except httpx.TimeoutException:
            return {
                "ok": False,
                "platform": "bilibili",
                "error": "展开 b23.tv 短链超时",
            }
        except Exception as exc:
            return {
                "ok": False,
                "platform": "bilibili",
                "error": f"短链解析失败 ({type(exc).__name__})",
            }

        if not resolved:
            return {
                "ok": False,
                "platform": "bilibili",
                "error": "无法识别 B站链接或 ID（支持 BV号 / av号 / bilibili.com/video / live.bilibili.com / b23.tv）",
            }

        kind = resolved.get("kind")
        if kind == "live":
            return self._parse_live(resolved["room_id"])
        return self._parse_video(bvid=resolved.get("bvid", ""), aid=resolved.get("aid", ""))

    def _parse_video(self, *, bvid: str = "", aid: str = "") -> Dict[str, Any]:
        params: Dict[str, Any] = {"bvid": bvid} if bvid else {"aid": aid}
        payload, err = self._get_json(BILIBILI_API_VIEW, params=params)
        if err or payload is None:
            return {
                "ok": False,
                "platform": "bilibili",
                "content_type": "video",
                "item_id": bvid or (f"av{aid}" if aid else ""),
                "error": err or "未知错误",
                "raw_code": None,
            }

        code = payload.get("code")
        data = payload.get("data")
        if code != 0 or not isinstance(data, dict):
            return {
                "ok": False,
                "platform": "bilibili",
                "content_type": "video",
                "item_id": bvid or (f"av{aid}" if aid else ""),
                "error": str(payload.get("message") or f"B站视频接口错误 (code={code})"),
                "raw_code": code,
            }

        item_bvid = str(data.get("bvid") or bvid or "")
        item_aid = _safe_int(data.get("aid"), _safe_int(aid, 0))
        owner = data.get("owner") if isinstance(data.get("owner"), dict) else {}
        stat = data.get("stat") if isinstance(data.get("stat"), dict) else {}
        item_id = item_bvid or (f"av{item_aid}" if item_aid else "")
        canonical_url = (
            f"https://www.bilibili.com/video/{item_bvid}"
            if item_bvid
            else f"https://www.bilibili.com/video/av{item_aid}"
        )

        return {
            "ok": True,
            "platform": "bilibili",
            "content_type": "video",
            "item_id": item_id,
            "bvid": item_bvid,
            "aid": item_aid,
            "title": str(data.get("title") or ""),
            "desc": str(data.get("desc") or ""),
            "cover": str(data.get("pic") or ""),
            "url": canonical_url,
            "duration_s": _safe_int(data.get("duration"), 0),
            "created_at": _safe_int(data.get("pubdate") or data.get("ctime"), 0),
            "tname": str(data.get("tname") or ""),
            "author": {
                "uid": str(owner.get("mid") or ""),
                "name": str(owner.get("name") or ""),
                "avatar": str(owner.get("face") or ""),
            },
            "stats": {
                "views": _safe_int(stat.get("view"), 0),
                "likes": _safe_int(stat.get("like"), 0),
                "comments": _safe_int(stat.get("reply"), 0),
                "favorites": _safe_int(stat.get("favorite"), 0),
                "shares": _safe_int(stat.get("share"), 0),
                "coins": _safe_int(stat.get("coin"), 0),
                "danmaku": _safe_int(stat.get("danmaku"), 0),
            },
            "raw_code": code,
        }

    def _parse_live(self, room_id: str) -> Dict[str, Any]:
        payload, err = self._get_json(BILIBILI_API_LIVE_INFO, params={"room_id": room_id})
        if err or payload is None:
            return {
                "ok": False,
                "platform": "bilibili",
                "content_type": "live",
                "item_id": str(room_id),
                "error": err or "未知错误",
                "raw_code": None,
            }

        code = payload.get("code")
        data = payload.get("data")
        if code != 0 or not isinstance(data, dict):
            return {
                "ok": False,
                "platform": "bilibili",
                "content_type": "live",
                "item_id": str(room_id),
                "error": str(payload.get("message") or payload.get("msg") or f"B站直播接口错误 (code={code})"),
                "raw_code": code,
            }

        real_room_id = str(data.get("room_id") or room_id)
        live_status = _safe_int(data.get("live_status"), 0)
        online = _safe_int(data.get("online"), 0)

        return {
            "ok": True,
            "platform": "bilibili",
            "content_type": "live",
            "item_id": real_room_id,
            "room_id": real_room_id,
            "short_id": _safe_int(data.get("short_id"), 0),
            "title": str(data.get("title") or ""),
            "desc": str(data.get("description") or ""),
            "cover": str(data.get("user_cover") or data.get("keyframe") or ""),
            "url": f"https://live.bilibili.com/{real_room_id}",
            "live_status": live_status,
            "is_live": live_status == 1,
            "online": online,
            "area_name": str(data.get("area_name") or ""),
            "parent_area_name": str(data.get("parent_area_name") or ""),
            "live_time": str(data.get("live_time") or ""),
            "author": {
                "uid": str(data.get("uid") or ""),
                "name": "",
                "avatar": "",
            },
            "stats": {
                "online": online,
                "attention": _safe_int(data.get("attention"), 0),
            },
            "raw_code": code,
        }

    def check_account(self) -> Dict[str, Any]:
        """调用 /x/web-interface/nav 检测 B站 Cookie 登录态（绝不泄露 Cookie 原文）。"""
        payload, err = self._get_json(BILIBILI_API_NAV)
        if err or payload is None:
            return {
                "ok": False,
                "platform": "bilibili",
                "logged_in": False,
                "uid": "",
                "nickname": "",
                "avatar": "",
                "vip_label": "",
                "message": err or "检测失败",
            }

        code = payload.get("code")
        data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
        logged_in = bool(code == 0 and data.get("isLogin"))
        vip_label_obj = data.get("vip_label")
        if not isinstance(vip_label_obj, dict):
            vip_obj = data.get("vip") if isinstance(data.get("vip"), dict) else {}
            vip_label_obj = vip_obj.get("label") if isinstance(vip_obj.get("label"), dict) else {}
        vip_label = str((vip_label_obj or {}).get("text") or "")

        if logged_in:
            uid = str(data.get("mid") or "").strip()
            desc = ""
            follower_count: Optional[int] = None
            following_count: Optional[int] = None
            if uid:
                try:
                    card_payload, card_err = self._get_json(BILIBILI_API_CARD, params={"mid": uid})
                    if not card_err and isinstance(card_payload, dict) and card_payload.get("code") == 0:
                        card_data = card_payload.get("data") if isinstance(card_payload.get("data"), dict) else {}
                        card_obj = card_data.get("card") if isinstance(card_data.get("card"), dict) else {}
                        desc = str(card_obj.get("sign") or "").strip()
                        raw_followers = card_data.get("follower")
                        if raw_followers in (None, ""):
                            raw_followers = card_obj.get("fans")
                        if raw_followers not in (None, "") and not isinstance(raw_followers, bool):
                            try:
                                follower_count = max(0, int(raw_followers))
                            except (TypeError, ValueError):
                                follower_count = None
                        raw_following = card_obj.get("attention")
                        if raw_following not in (None, "") and not isinstance(raw_following, bool):
                            try:
                                following_count = max(0, int(raw_following))
                            except (TypeError, ValueError):
                                following_count = None
                except Exception:  # noqa: BLE001
                    pass
            return {
                "ok": True,
                "platform": "bilibili",
                "logged_in": True,
                "uid": uid,
                "nickname": str(data.get("uname") or ""),
                "avatar": str(data.get("face") or ""),
                "vip_label": vip_label,
                "desc": desc,
                "signature": desc,
                "followers": follower_count,
                "follower_count": follower_count,
                "following": following_count,
                "following_count": following_count,
                "message": "登录有效",
            }

        msg = str(payload.get("message") or "").strip() or "未登录或 SESSDATA 已失效"
        return {
            "ok": False,
            "platform": "bilibili",
            "logged_in": False,
            "uid": "",
            "nickname": "",
            "avatar": "",
            "vip_label": "",
            "message": msg,
        }


class BilibiliPlatformAdapter(PlatformAdapter):
    """B站官方一级平台适配器。"""

    spec = BILIBILI_SPEC

    def register_events(self) -> None:
        from .. import events as ev_mod

        ev_mod.register_event(
            "bilibili.video.captured",
            "B站视频数据采集",
            ["account_id", "bvid", "aid", "title"],
            platform="bilibili",
            high_rate=False,
        )
        ev_mod.register_event(
            "bilibili.live.danmaku",
            "B站直播间弹幕事件",
            ["account_id", "room_id", "uid", "content"],
            platform="bilibili",
            high_rate=True,
        )
        ev_mod.register_event(
            "bilibili.comment.received",
            "B站评论区新回复",
            ["account_id", "oid", "rpid", "content"],
            platform="bilibili",
            high_rate=True,
        )

    def derive_sign_material(
        self,
        cookies: Dict[str, str],
        uid: Any = None,
    ) -> Dict[str, str]:
        ck = cookies or {}
        sm: Dict[str, str] = {}
        eff_uid = str(uid or ck.get("DedeUserID") or "").strip()
        if eff_uid:
            sm["uid"] = eff_uid
        if ck.get("bili_jct"):
            sm["csrf"] = str(ck["bili_jct"])
        return sm

    def material_report(self, account: Any) -> Dict[str, Any]:
        ck = getattr(account, "cookies", None) or {}
        checked_keys = ("SESSDATA", "bili_jct", "DedeUserID", "buvid3", "buvid4")
        missing = [k for k in self.spec.required_cookies if not ck.get(k)]
        usable = bool(ck.get("SESSDATA") and ck.get("bili_jct"))
        rep: Dict[str, Any] = {
            "platform": "bilibili",
            "platform_status": self.spec.status,
            "cookie_count": len(ck),
            "cookies": {k: bool(ck.get(k)) for k in checked_keys},
            "missing_required": list(missing),
            "missing_cookies": list(missing),
            "missing_sign": [],
            "usable": usable,
            "ready": usable,
        }
        for k in ("SESSDATA", "bili_jct", "DedeUserID", "buvid3"):
            v = str(ck.get(k) or "")
            rep[k] = {"present": bool(v), "len": len(v)}
        return rep

    def build_client(self, account: Any = None, **kw: Any) -> BilibiliClient:
        return BilibiliClient(account=account, **kw)
