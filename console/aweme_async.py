# -*- coding: utf-8 -*-
"""P1: 用户侧异步批量采集 (作品/图文/喜欢/合集/主页/推荐/搜索/评论)。

与 ``douyin_client_v5.py`` 的关系
---------------------------------
参数拼装 **直接复用 v5 的常量与签名路径**, 保证签名兼容:

* ``CLIENT_PARAMS`` / ``ENDPOINTS`` / ``HOST_HJ`` / ``UA`` / ``SECSDK_PATHS``
* ``urlencode(q, safe="|")`` —— v5 用 ``safe="|"``, 改了会签名不匹配
* ``web_sign`` 附加 ``x-secsdk-web-signature``

区别只在: 发送用 ``httpx.AsyncClient``, 并且分页游标**落库**, 支持
中断续采。

分类口径
--------
``media_type`` 实测取值: ``0`` 视频 / ``4`` 长视频 / ``68`` 图文。
本模块统一给出 ``kind`` 字段: ``video`` / ``image_text``, 便于前端分类。
"""
from __future__ import annotations

import asyncio
import json
import re
import time
import urllib.parse
from typing import Any, Dict, List, Optional

from protocol import douyin_client_v5 as V
from protocol.douyin_client_v5 import CLIENT_PARAMS, ENDPOINTS, SECSDK_PATHS

from . import play_candidates, stat_meta
from .http import DouyinHttp, build_url, get_http, sign_params

_MS_CACHE: Dict[str, Any] = {"ts": 0.0, "v": ""}

# ==================================================================== W3: detail 兜底链
# 2026-10-21 全样本取证 (D:\Downloads\抖音逆向 console 解析链):
#   * multi/aweme/detail (HOST_MAIN/HJ、request_source 600/3/0、origin_type
#     quick_player/General/general/chat、msToken 有/无、a_bogus 有/无、POST)
#     服务端一律 200 + 0 字节 —— 判定为 Janus 风控空壳 (X-Janus-Info 响应头)。
#   * aweme/detail 单数路径 (web_sign 后): 200 + 0 字节, 且 X-Vc-Bdturing-
#     Parameters: {"code":"10000","type":"verify","subtype":"slide"} 人机验证。
#   * 同一会话 hot_search / feed / comment_list / profile(other) 均 sc=0 正常 =>
#     cookie 与 a_bogus 链路本身健康, 是 **Web 登录态失效** (notice_count/
#     profile/self/history_read 均 sc=8 “用户未登录”), 平台对登录态缺失的
#     detail 族直接回空壳/滑块, 而不是可解析的 sc 错误。
# 因此本区实现: multi_detail 双 host -> 单数 detail (web_sign) 兜底链,
# 逐跳 classify 上游形态, 失败时把 reason_code/hop 证据落 parse.detail.fail
# 审计, 并以 ok=False + status_code/status_msg 失败形态返回 (兼容 _require_aweme)。
_DETAIL_AUDIT_TOPIC = "parse.detail.fail"
_REASON_MULTI_EMPTY = "multi_detail_empty"      # 200+0B Janus 空壳
_REASON_NON_JSON = "non_json"                   # 非静默: 响应不是 JSON
_REASON_BDTURING = "slide_verify"               # 人机验证滑块挑战
_REASON_LOGIN_INVALID = "web_login_invalid"     # login-only 族 sc=8
_REASON_FILTER = "filter"                       # filter_list reason
# 登录态检测: 轻量 notice_count (~110B), 结论缓存 60s
_LOGIN_STATE: Dict[str, Any] = {"ts": 0.0, "state": None, "sc": None}
# 每个 reason_code 的用户可读指引 (502 detail / 前端 hint 通用)
_REASON_HINTS: Dict[str, str] = {
    _REASON_MULTI_EMPTY:
        "上游未返回详情(空壳响应)，常见为 Web 登录态失效或作品被风控；"
        "请到「账号」页重新扫码登录后重试，或用已登录抖音 PC 客户端导入的"
        "账号（「从 PC 客户端导入」）再试",
    _REASON_NON_JSON:
        "上游返回非 JSON（可能被风控拦截）；请稍后重试或到「账号」页重新扫码",
    _REASON_BDTURING:
        "平台下发了人机验证(滑块)，本会话无法继续解析；请在浏览器完成验证后"
        "重新扫码登录账号",
    _REASON_LOGIN_INVALID:
        "Web 登录态已失效 (status_code=8 用户未登录)，请到「账号」页重新扫码"
        "登录，或用已登录抖音 PC 客户端导入的账号（「从 PC 客户端导入」）再试",
    _REASON_FILTER:
        "该作品被服务端过滤（可能已删除、私密或地区限制）；换一条分享链接测试",
    "upstream_error":
        "上游接口异常（status_code 非 0）；请稍后重试，若持续请重新扫码登录账号",
}


def reason_hint(reason_code: Any) -> str:
    try:
        return _REASON_HINTS.get(str(reason_code or ""), "")
    except Exception:
        return ""


def _ensure_detail_endpoints() -> None:
    """注册兜底链用的端点名 (运行时注入, 不改 protocol 源)。"""
    if "aweme_detail_single" not in ENDPOINTS:
        ENDPOINTS["aweme_detail_single"] = ("/aweme/v1/web/aweme/detail/",
                                            "170400")


def classify_detail_headers(headers: Any) -> Optional[str]:
    """有 X-Vc-Bdturing-Parameters 人机验证头时归类滑块挑战。"""
    try:
        raw = headers.get("X-Vc-Bdturing-Parameters") \
              or headers.get("x-vc-bdturing-parameters") or ""
    except Exception:
        raw = ""
    if not raw:
        return None
    low = str(raw).lower()
    if '"type":"verify"' in low and '"code":"10000"' in low:
        return _REASON_BDTURING
    return None


def classify_detail_json(j: Any) -> str:
    """把 detail 族 JSON 归成 reason_code。"""
    if not isinstance(j, dict):
        return _REASON_NON_JSON
    if j.get("ok") is False:
        return _REASON_NON_JSON
    sc = j.get("status_code")
    fl = j.get("filter_list")
    if isinstance(fl, list) and fl:
        return _REASON_FILTER
    if sc in (None, 0):
        d = j.get("aweme_details") or j.get("aweme_detail")
        if isinstance(d, list) and d:
            return "ok"
        if isinstance(d, dict) and d:
            return "ok"
        return _REASON_MULTI_EMPTY
    if int(sc) == 8:
        return _REASON_LOGIN_INVALID
    if int(sc) in (20403, 403):
        return _REASON_LOGIN_INVALID
    return _REASON_MULTI_EMPTY


def classify_detail_nonjson(http_status: Any,
                            body_head: str = "") -> str:
    """非 JSON 形态分类 (0 字节空壳 / 文本拒绝等)。"""
    if http_status == 200 and not body_head.strip():
        return _REASON_MULTI_EMPTY
    return _REASON_NON_JSON


def _detail_probe_login(c: Any) -> tuple:
    """用轻量 notice_count 判 Web 登录态 (60s 缓存, 非登录态重探以免缓存误判)。

    返回 (state, status_code)。state ∈ 'logged' / 'invalid' / 'unknown'。
    结论只在内存缓存，绝不回显 cookie/token 明文。
    """
    ramp = float(_LOGIN_STATE.get("ts") or 0)
    state = _LOGIN_STATE.get("state")
    if state == "logged" and time.time() - ramp < 60:
        return "logged", _LOGIN_STATE.get("sc")
    if state == "invalid" and time.time() - ramp < 30:
        return "invalid", _LOGIN_STATE.get("sc")
    try:
        j = c.request("notice_count", {}, host=V.HOST_HJ, raw=True,
                      label="login-probe")
    except Exception:
        j = None
    sc = (j or {}).get("status_code") if isinstance(j, dict) else None
    if isinstance(sc, int) and sc == 0:
        state, _LOGIN_STATE["ts"] = "logged", time.time()
    elif sc is not None:
        state, _LOGIN_STATE["ts"] = "invalid", time.time()
    else:
        state, _LOGIN_STATE["ts"] = "unknown", time.time()
    _LOGIN_STATE["state"], _LOGIN_STATE["sc"] = state, sc
    return state, sc


async def _detail_probe_login_async(c: Any) -> tuple:
    """异步侧登录态探测 (AwemeClient.get + _LOGIN_STATE 缓存)。"""
    ramp = float(_LOGIN_STATE.get("ts") or 0)
    state = _LOGIN_STATE.get("state")
    if state == "logged" and time.time() - ramp < 60:
        return "logged", _LOGIN_STATE.get("sc")
    if state == "invalid" and time.time() - ramp < 30:
        return "invalid", _LOGIN_STATE.get("sc")
    try:
        j = await c.get("notice_count", {}, host=V.HOST_HJ)
    except Exception:
        j = None
    sc = (j or {}).get("status_code") if isinstance(j, dict) else None
    if isinstance(sc, int) and sc == 0:
        state, _LOGIN_STATE["ts"] = "logged", time.time()
    elif sc is not None:
        state, _LOGIN_STATE["ts"] = "invalid", time.time()
    else:
        state, _LOGIN_STATE["ts"] = "unknown", time.time()
    _LOGIN_STATE["state"], _LOGIN_STATE["sc"] = state, sc
    return state, sc


def _detail_sync_chain(c: Any, aweme_id: str,
                       req_comment: Optional[Dict[str, Any]] = None
                       ) -> Dict[str, Any]:
    """同步侧解析兜底链 (api.parse 系路由用)。

    跳序: multi_detail@main -> multi_detail@hj -> aweme/detail 单数(web_sign)。
    备用面已实测穷尽 (2026-10-21 登录面+游客面 Janus 0B 空壳同形):
    request_source 0/2156、去 origin_type、version_code=170400、
    long/video/detail 全部同形空壳 —— 不再加第四跳, 避免无效打点。
    成功: 正常返回 aweme dict。
    失败: {"ok": False, "status_code": …, "status_msg": …,
           "reason_code": …, "hops": [...], "login_state": …}
    """
    hops: List[Dict[str, Any]] = []
    base = {"aweme_ids": "[%s]" % aweme_id,
            "request_source": "600", "origin_type": "quick_player"}
    shapes = (
        ("multi_detail", dict(base), V.HOST_MAIN, "multi_main"),
        ("multi_detail", dict(base), V.HOST_HJ, "multi_hj"),
        ("aweme_detail_single", {"aweme_id": str(aweme_id)},
         V.HOST_MAIN, "single_web_sign"),
    )
    _ensure_detail_endpoints()
    saw_filter = None
    last_sc = None
    for name, extra, host, shape_label in shapes:
        try:
            j = c.request(name, extra, host=host, raw=True,
                          label="detail-chain:%s" % shape_label)
        except Exception as e:                                  # noqa: BLE001
            j = None
            hops.append({"hop": shape_label, "error": "%s: %s"
                         % (type(e).__name__, str(e)[:120])})
            continue
        reason = classify_detail_json(j)
        hop_sc = (j or {}).get("status_code") if isinstance(j, dict) else None
        if isinstance(hop_sc, int):
            last_sc = hop_sc
        fl = (j or {}).get("filter_list") if isinstance(j, dict) else None
        if isinstance(fl, list) and fl and saw_filter is None:
            saw_filter = fl[0].get("reason") if isinstance(fl[0], dict) else None
        hops.append({"hop": shape_label,
                     "http_resp": "json" if isinstance(j, dict) else "empty",
                     "sc": hop_sc,
                     "reason_code": reason})
        if reason == "ok":
            d = j.get("aweme_details")
            a0 = None
            if isinstance(d, list) and d:
                a0 = d[0]
                if isinstance(a0, dict) and "aweme_info" in a0:
                    a0 = a0.get("aweme_info") or {}
            if a0 is None:
                a0 = j.get("aweme_detail")
            if isinstance(a0, dict) and a0.get("aweme_id"):
                return a0
        if reason == _REASON_FILTER:
            # filter_list 证据充分: 作品被上游主动过滤, 其余跳不会更好
            break
        if hop_sc == 8:
            # sc=8 (未登录): 上游对登录态直接拒绝，其余跳不会更好
            break
    state, sc_login = _detail_probe_login(c)
    reason_code = _REASON_MULTI_EMPTY
    if saw_filter is not None:
        reason_code = _REASON_FILTER
    elif any(h.get("reason_code") == _REASON_BDTURING for h in hops):
        reason_code = _REASON_BDTURING
    elif sc_login == 8 or state == "invalid":
        reason_code = _REASON_LOGIN_INVALID
    elif hops and hops[0].get("reason_code") == _REASON_NON_JSON:
        reason_code = _REASON_NON_JSON
    status_code = sc_login if sc_login is not None else last_sc
    return {"ok": False,
            "status_code": status_code,
            "status_msg": "detail 链失败 (hops=%d, login=%s%s)"
                          % (len(hops), state,
                             (", filter_reason=%s" % saw_filter)
                             if saw_filter is not None else ""),
            "reason_code": reason_code,
            "hint": reason_hint(reason_code),
            "filter_reason": saw_filter,
            "hops": hops,
            "login_state": state}



def _cached_ms_token() -> str:
    """账号物料没有 msToken 时，用控制台 mstoken 缓存兜底（60s 内存缓存）。"""
    now = time.time()
    if now - float(_MS_CACHE.get("ts") or 0) < 60:
        return str(_MS_CACHE.get("v") or "")
    v = ""
    try:
        from .mstoken import cache_token
        v = str(cache_token() or "")
    except Exception:
        v = ""
    _MS_CACHE["ts"] = now
    _MS_CACHE["v"] = v
    return v


def kind_of(aweme: Dict[str, Any]) -> str:
    """统一作品类型: video / image_text（判定口径与 parse_media 共用）。"""
    return "image_text" if stat_meta.has_images_of(aweme) else "video"


def slim_aweme(a: Dict[str, Any]) -> Dict[str, Any]:
    """裁剪成落库/前端需要的字段。"""
    st = a.get("statistics") or {}
    au = a.get("author") or {}
    va = a.get("video") or {}
    imgs = a.get("images") or []
    return {
        "aweme_id": a.get("aweme_id"),
        "kind": kind_of(a),
        "media_type": a.get("media_type"),
        "desc": (a.get("desc") or "")[:500],
        "create_time": a.get("create_time"),
        "duration_ms": va.get("duration"),
        "author": {"uid": au.get("uid"), "sec_uid": au.get("sec_uid"),
                   "nickname": au.get("nickname")},
        "stats": {
            "digg_count": st.get("digg_count"),
            "comment_count": st.get("comment_count"),
            "share_count": st.get("share_count"),
            "collect_count": st.get("collect_count"),
            "play_count": st.get("play_count"),
            "download_count": st.get("download_count"),
            "forward_count": st.get("forward_count"),
        },
        "statistics_meta": stat_meta.decide(
            st, kind_of(a) == "image_text"),
        "play_candidates": ([] if kind_of(a) == "image_text"
                            else play_candidates.build(va)),
        "image_count": len(imgs),
        "cover": ((va.get("cover") or {}).get("url_list") or [None])[0],
        "share_url": a.get("share_url") or "",
    }


def slim_user(u: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "uid": u.get("uid"),
        "sec_uid": u.get("sec_uid"),
        "short_id": u.get("short_id"),
        "display_id": u.get("unique_id") or u.get("short_id"),
        "nickname": u.get("nickname"),
        "signature": (u.get("signature") or "")[:300],
        "avatar": (((u.get("avatar_larger") or u.get("avatar_thumb") or {})
                    .get("url_list")) or [None])[0],
        "aweme_count": u.get("aweme_count"),
        "follower_count": u.get("follower_count"),
        "following_count": u.get("following_count"),
        "total_favorited": u.get("total_favorited"),
        "ip_location": u.get("ip_location"),
        "is_verified": u.get("enterprise_verify_reason") or u.get("custom_verify"),
        "room_id": u.get("room_id"),
    }


class AwemeClient:
    """异步作品/用户侧客户端。"""

    def __init__(self, client, acct, http: Optional[DouyinHttp] = None,
                 limiter: Any = None, store: Any = None):
        from .http import get_http_for_account
        self.client = client
        self.acct = acct
        self.http = http or get_http_for_account(acct)
        self.limiter = limiter
        self.store = store
        self.calls = 0
        self.errors = 0

    # ------------------------------------------------------------ 底层
    async def _capture_cookies(self, resp: Any) -> None:
        """从响应 Set-Cookie 捕获 UIFID / msToken 并回写账号物料。

        扫码后浏览器常常只先种 ``UIFID_TEMP``；正式 ``UIFID`` 会在后续
        受保护请求的响应头里下发。这里捕获并持久化，避免账号一直显示
        “物料缺失 / Sign Invalid”。
        """
        try:
            raw = (resp.headers.get("set-cookie")
                   or resp.headers.get("Set-Cookie") or "")
        except Exception:
            raw = ""
        if not raw:
            return
        found: Dict[str, str] = {}
        for name in ("UIFID", "msToken"):
            m = re.search(r"(?:^|[,\s])%s=([^;,\s]+)" % name, raw)
            if m:
                found[name] = m.group(1)
        if not found:
            return
        changed = False
        for k, v in found.items():
            if not v:
                continue
            if self.acct.cookies.get(k) != v:
                self.acct.cookies[k] = v
                changed = True
            sig_key = "uifid" if k == "UIFID" else "msToken"
            if self.acct.sign_material.get(sig_key) != v:
                self.acct.sign_material[sig_key] = v
                changed = True
        if not changed:
            return
        try:
            from .accounts import store as account_store
            await asyncio.to_thread(
                account_store().update, self.acct.account_id,
                cookies=dict(self.acct.cookies),
                uid=self.acct.sign_material.get("uid"))
        except Exception:
            pass

    async def get(self, name: str, extra: Optional[Dict[str, Any]] = None,
                  timeout: float = 30.0,
                  host: Optional[str] = None) -> Dict[str, Any]:
        if name not in ENDPOINTS:
            raise KeyError("未知接口: %s" % name)
        path, vcode = ENDPOINTS[name]
        host = host or V.HOST_HJ
        sm = self.acct.sign_material
        try:
            from .accounts import _sign_material_with_cache_fallback
            sm = _sign_material_with_cache_fallback(sm, self.acct.cookies)
        except Exception:
            pass
        q = dict(CLIENT_PARAMS)
        q["version_code"] = vcode
        q["webid"] = sm.get("webid") or ""
        for k in ("uifid", "fp", "verifyFp", "msToken"):
            if sm.get(k):
                q[k] = sm[k]
        if extra:
            q.update(extra)
        qs = urllib.parse.urlencode(q, safe="|")
        sig = self.client.signer.sign(qs)
        sig_headers = {"X-MS-STUB": sig["msStub"]}
        bridge = getattr(self.client, "abogus", None)
        if bridge is None:
            try:
                bridge = V._get_abogus_bridge()
            except Exception:
                bridge = None
        url = ""
        if bridge is not None:
            try:
                r = bridge.sign("https://%s%s?%s" % (host, path, qs),
                                method="GET")
                ab = r.get("a_bogus") or ""
                if ab:
                    url = "https://%s%s?%s&a_bogus=%s" % (
                        host, path, qs, urllib.parse.quote(ab, safe=""))
            except Exception:
                url = ""
        if not url:
            sig_headers["X-Bogus"] = sig["X-Bogus"]
            url = build_url(host, path, qs, sig["X-Bogus"])

        ck = "; ".join("%s=%s" % (k, v) for k, v in self.acct.cookies.items())
        h = {
            "User-Agent": V.UA,
            "Referer": "https://%s/" % host,
            "Origin": "https://www.douyin.com",
            "Cookie": ck,
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "zh-CN,zh;q=0.9",
            "x-tt-passport-csrf-token": self.acct.cookies.get("passport_csrf_token", ""),
        }
        h.update(sig_headers)
        if path in SECSDK_PATHS:
            try:
                from protocol.douyin_client_v5 import web_sign
                url, s2, eh = web_sign(url, ck)
                if s2:
                    h["x-secsdk-web-signature"] = s2
                    h["x-secsdk-web-expire"] = eh.get("x-secsdk-web-expire", "")
                    if eh.get("uifid"):
                        h["uifid"] = eh.get("uifid")
            except Exception:
                pass

        self.calls += 1
        try:
            resp = await self.http.fetch(url, headers=h, timeout=timeout,
                                         limiter=self.limiter)
        except Exception:
            self.errors += 1
            raise
        await self._capture_cookies(resp)
        try:
            return resp.json()
        except Exception:
            self.errors += 1
            # 非静默失败：把非 JSON 响应的证据落事件审计（此前这里是裸 return {}）
            head = ""
            try:
                raw_body = getattr(resp, "body", b"") or b""
                head = raw_body[:120].decode("utf-8", "ignore")
            except Exception:
                head = ""
            reason = classify_detail_nonjson(
                getattr(resp, "status", None), head)
            slide = classify_detail_headers(resp.headers)
            try:
                from .store import store as _store_factory
                await _store_factory().log_event(
                    "aweme.non_json",
                    {"name": name, "host": host,
                     "http_status": getattr(resp, "status", None),
                     "reason_code": slide or reason,
                     "head": head},
                )
            except Exception:
                pass
            # 非 JSON ≠ 解析失败：回传结构化上游证据，身份仍由调用方保留。
            return {"upstream_status": "non_json",
                    "reason_code": slide or reason or _REASON_NON_JSON,
                    "http_status": getattr(resp, "status", None),
                    "name": name}

    async def post(self, name: str, body: Dict[str, Any],
                   extra: Optional[Dict[str, Any]] = None,
                   timeout: float = 30.0,
                   host: Optional[str] = None) -> Dict[str, Any]:
        """带 body 的 POST（用于评论发布 / 收藏平铺等写读接口）。

        与 :meth:`get` 共用公共参数、cookie 与 secsdk 头；区别是：
        * body 用 ``application/x-www-form-urlencoded``；
        * a_bogus 必须把 **body** 一起签（``abogus_bridge.sign(url, method, body)``）。
          没有 bdms 桥时退回 X-Bogus（读接口可过，写接口可能被 Argus 拒绝）。
        """
        if name not in ENDPOINTS:
            raise KeyError("未知接口: %s" % name)
        path, vcode = ENDPOINTS[name]
        host = host or V.HOST_HJ
        sm = self.acct.sign_material
        try:
            from .accounts import _sign_material_with_cache_fallback
            sm = _sign_material_with_cache_fallback(sm, self.acct.cookies)
        except Exception:
            pass
        q = dict(CLIENT_PARAMS)
        q["version_code"] = vcode
        q["webid"] = sm.get("webid") or ""
        for k in ("uifid", "fp", "verifyFp", "msToken"):
            if sm.get(k):
                q[k] = sm[k]
        if extra:
            q.update(extra)
        q.setdefault("timestamp", int(time.time()))
        qs = urllib.parse.urlencode(q, safe="|")
        body_str = urllib.parse.urlencode(body or {}, safe="|")

        ck = "; ".join("%s=%s" % (k, v) for k, v in self.acct.cookies.items())
        h = {
            "User-Agent": V.UA,
            # 写接口由 www.douyin.com 页面发起；参考页固定用主站，
            # 不要用 www-hj 的 API host 作为 Referer（平台 WAF 会 403）。
            "Referer": "https://www.douyin.com/",
            "Origin": "https://www.douyin.com",
            "Cookie": ck,
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "zh-CN,zh;q=0.9",
            "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
            "x-tt-passport-csrf-token": self.acct.cookies.get("passport_csrf_token", ""),
            "x-secsdk-csrf-token": "DOWNGRADE",
        }
        if name == "comment_publish":
            import hashlib as _hl
            _uid = str((self.acct.sign_material or {}).get("uid") or "")
            if _uid:
                q["uid"] = _hl.md5(_uid.encode()).hexdigest()
            for _k, _v in self.acct.cookies.items():
                if _k.startswith("bd_ticket_guard_") and _v:
                    h[_k] = _v
        url = "https://%s%s?%s" % (host, path, qs)
        # 先补 secsdk 签名（会往 query 追加 timestamp/uifid/x-secsdk-web-signature），
        # 再算 a_bogus —— 顺序反了 a_bogus 覆盖不到最终 query，写接口会 sc=8。
        if path in SECSDK_PATHS:
            try:
                from protocol.douyin_client_v5 import web_sign
                url, s2, eh = web_sign(url, ck)
                if s2:
                    h["x-secsdk-web-signature"] = s2
                    h["x-secsdk-web-expire"] = eh.get("x-secsdk-web-expire", "")
                    if eh.get("uifid"):
                        h["uifid"] = eh.get("uifid")
            except Exception:
                pass
        bridge = getattr(self.client, "abogus", None)
        if bridge is None:
            try:
                bridge = V._get_abogus_bridge()
            except Exception:
                bridge = None
        signed = False
        if bridge is not None:
            try:
                r = bridge.sign(url, method="POST", body=body_str)
                ab = r.get("a_bogus") or ""
                if ab:
                    url = url + "&a_bogus=" + urllib.parse.quote(ab, safe="")
                    signed = True
            except Exception:
                signed = False
        if not signed and getattr(self.client, "signer", None) is not None:
            final_q = urllib.parse.urlsplit(url).query
            sig = self.client.signer.sign(final_q)
            h["X-Bogus"] = sig["X-Bogus"]
            h["X-MS-STUB"] = sig["msStub"]
            url = url + "&a_bogus=" + urllib.parse.quote(sig["X-Bogus"], safe="")

        self.calls += 1
        try:
            resp = await self.http.fetch(
                url, method="POST", headers=h, body=body_str.encode("utf-8"),
                timeout=timeout, limiter=self.limiter)
        except Exception:
            self.errors += 1
            raise
        await self._capture_cookies(resp)
        try:
            j = resp.json()
        except Exception:
            self.errors += 1
            return {"status_code": -1, "status_msg": "non-json",
                    "_http_status": getattr(resp, "status", None),
                    "raw": (resp.body or b"")[:500].decode("utf-8", "replace")}
        j["_post_signed"] = signed
        j["_http_status"] = getattr(resp, "status", None)
        return j

    # ------------------------------------------------------------ 身份解析
    async def resolve(self, target: str) -> Dict[str, Any]:
        """把多种写法解析成 sec_uid + 基础档案。

        支持: sec_uid(MS4wLjAB...) / aweme_id(纯数字) / 短链 / 用户主页链接。
        识别统一走 ``console.target_resolve.resolve_one(entry="user")``；
        短链展开只在命中短链域时经 ``expand=`` 注入一次（受短链域守卫），
        失败以 ``reason_code`` 结构化回传，不再裸抛“短链展开失败”。
        """
        from .target_resolve import resolve_one

        t = (target or "").strip()
        if not t:
            raise ValueError("target 不能为空")

        def _expand(url: str):
            from protocol.douyin_client_v5 import resolve_short_url
            return resolve_short_url(url)

        def _cand(c):
            if c is None:
                return None
            return {"kind": c.kind, "value": c.value,
                    "source": c.source, "field": c.field}

        match = resolve_one(t, "user", expand=_expand)
        trace = {"matched": [_cand(c) for c in match.matched],
                 "chosen": _cand(match.chosen),
                 "reason": match.reason,
                 "alt": _cand(match.alt)}

        # 用户主页链接 / 裸 sec_uid -> 档案（路径值置于 slim 展开之后，必赢 None）
        if match.sec_uid:
            j = await self.profile(match.sec_uid)
            u = (j.get("user") or {})
            via = ("user_url" if match.chosen is not None
                   and match.chosen.source == "path" else "sec_uid")
            out = {"input": t, "via": via,
                   **slim_user(u),
                   "sec_uid": match.sec_uid,
                   **trace}
            # 上游证据回传（空档案/非 JSON 时也保留 sec_uid，不再静默）
            up = rc = hs = None
            if isinstance(j, dict):
                up = j.get("upstream_status")
                rc = j.get("reason_code")
                hs = j.get("http_status")
            if not up:
                up = "ok" if (isinstance(j, dict) and (j.get("user") or {})) else "empty_body"
            out["upstream_status"] = up
            if rc:
                out["reason_code"] = rc
            if hs not in (None, ""):
                out["http_status"] = hs
            return out

        # 作品 id / 作品链接 / 短链跳转结果 -> 作者
        if match.aweme_id:
            a = await self.aweme_detail(match.aweme_id)
            via = ("short_url" if match.chosen is not None
                   and match.chosen.source == "short_redirect" else "aweme_id")
            return {"input": t, "via": via,
                    **slim_user(a.get("author") or {}),
                    **trace}

        reason_code = match.reason_code or "unresolved_target"
        detail = (match.detail or t)[:40]
        raise ValueError("解析失败: reason_code=%s detail=%s"
                         % (reason_code, detail))

    async def aweme_detail(self, aweme_id: str) -> Dict[str, Any]:
        """作品详情 (注意 aweme_ids 要用 [id] 方括号格式)。

        兜底链: multi_detail@main -> multi_detail@hj ->
        aweme/detail 单数(web_sign)。全部失败返回失败 dict (含
        ok=False / status_code / reason_code / hops)，
        失败证据同步落 parse.detail.fail 审计（有 store 时）。
        """
        _ensure_detail_endpoints()
        hops: List[Dict[str, Any]] = []
        base = {"aweme_ids": "[%s]" % aweme_id,
                "request_source": "600", "origin_type": "quick_player"}
        shapes = (
            ("multi_detail", dict(base), V.HOST_MAIN, "multi_main"),
            ("multi_detail", dict(base), V.HOST_HJ, "multi_hj"),
            ("aweme_detail_single", {"aweme_id": str(aweme_id)},
             V.HOST_MAIN, "single_web_sign"),
        )
        saw_filter = None
        for name, extra, host, shape_label in shapes:
            j = await self.get(name, extra, host=host)
            reason = classify_detail_json(j)
            hop_sc = j.get("status_code") if isinstance(j, dict) else None
            fl = j.get("filter_list") if isinstance(j, dict) else None
            if isinstance(fl, list) and fl and saw_filter is None:
                saw_filter = fl[0].get("reason") if isinstance(fl[0], dict) \
                    else None
            hops.append({"hop": shape_label,
                         "http_resp": "json" if isinstance(j, dict) else "empty",
                         "sc": hop_sc,
                         "reason_code": reason})
            if reason == "ok":
                d = j.get("aweme_details")
                if isinstance(d, list) and d:
                    a0 = d[0]
                    if isinstance(a0, dict) and "aweme_info" in a0:
                        a0 = a0.get("aweme_info") or {}
                    if isinstance(a0, dict) and a0.get("aweme_id"):
                        return a0
            if hop_sc == 8:
                break
        state, sc_login = await _detail_probe_login_async(self)
        reason_code = _REASON_MULTI_EMPTY
        if saw_filter is not None:
            reason_code = _REASON_FILTER
        elif sc_login == 8 or state == "invalid":
            reason_code = _REASON_LOGIN_INVALID
        status = sc_login if sc_login is not None else \
            (hops[0].get("sc") if hops and isinstance(hops[0].get("sc"), int)
             else None)
        fail = {"ok": False,
                "status_code": status,
                "status_msg": "detail 链失败 (hops=%d, login=%s%s)"
                              % (len(hops), state,
                                 (", filter_reason=%s" % saw_filter)
                                 if saw_filter is not None else ""),
                "reason_code": reason_code,
                "hint": reason_hint(reason_code),
                "filter_reason": saw_filter,
                "hops": hops,
                "login_state": state}
        if self.store is not None:
            try:
                await self.store.log_event(
                    _DETAIL_AUDIT_TOPIC,
                    {"aweme_id": str(aweme_id),
                     "via": "async",
                     "reason_code": reason_code,
                     "status_code": status, "hops": hops})
            except Exception:
                pass
        return fail

    # ------------------------------------------------------------ 单次
    async def profile(self, sec_uid: str) -> Dict[str, Any]:
        return await self.get("profile", {"sec_user_id": sec_uid}, host=V.HOST_MAIN)

    # ------------------------------------------------------------ 批量
    def _account_id(self) -> str:
        return str(getattr(self.acct, "account_id", "") or "")

    async def _paged(self, ep: str, key: str, sec_uid: str, max_items: int,
                     page_size: int, extra_base: Optional[Dict[str, Any]] = None,
                     resume: bool = True, delay: float = 2.0,
                     progress=None) -> Dict[str, Any]:
        """游标分页 + 落库游标 + 去重。"""
        ck_key = "%s:%s" % (key, sec_uid)
        aid = self._account_id()
        saved = None
        if self.store and resume:
            try:
                saved = self.store.load_cursor(ck_key, account_id=aid)
            except TypeError:
                # 兼容旧 Store / 测试替身的两参签名。
                saved = self.store.load_cursor(ck_key)
        cursor = int((saved or {}).get("cursor") or 0)
        seen = set((saved or {}).get("seen") or [])
        done = bool((saved or {}).get("done")) if saved else False
        items: List[Dict[str, Any]] = []
        pages = 0
        err: Optional[str] = None
        # 防御服务端重复页 + 游标前进导致的无限翻页。正常账号远达不到该上限。
        page_cap = max(20, (int(max_items) // max(1, int(page_size)) + 1) * 4)

        if done:
            return {"target": sec_uid, "kind": key, "items": items,
                    "new": 0, "total_known": len(seen), "pages": 0,
                    "done": True, "resumed": True, "cursor": cursor,
                    "error": None}

        while len(items) < max_items and not done:
            if pages >= page_cap:
                err = "page_cap=%d reached (server keeps returning pages)" % page_cap
                break
            extra = dict(extra_base or {})
            extra.update({"sec_user_id": sec_uid, "max_cursor": cursor,
                          "count": page_size})
            j = None
            last_exc = None
            for attempt in range(3):
                try:
                    j = await self.get(ep, extra)
                    if j and isinstance(j, dict) and (j.get("aweme_list") is not None or not j.get("has_more")):
                        last_exc = None
                        break
                except Exception as e:
                    last_exc = e
                    await asyncio.sleep(0.6 * (attempt + 1))
            if j is None or last_exc is not None:
                return {"target": sec_uid, "kind": key, "items": items,
                        "new": len(items), "total_known": len(seen), "pages": pages,
                        "done": False, "resumed": bool(saved), "cursor": cursor,
                        "error": "%s: %s" % (type(last_exc).__name__, last_exc) if last_exc else "请求无响应"}
            pages += 1
            lst = j.get("aweme_list") or []
            new = [a for a in lst if a.get("aweme_id") not in seen]
            for a in new:
                seen.add(a.get("aweme_id"))
                items.append(a)
            # 关键顺序: 先落作品, 再存游标。旧实现先存 seen/cursor, 一旦
            # 进程在写作品前退出, 这批作品会被永久跳过。
            if self.store and new:
                await self.store.write_aweme_stats(
                    [{"aweme_id": a.get("aweme_id"), "author": a.get("author"),
                      "media_type": a.get("media_type"), "desc": a.get("desc"),
                      "create_time": a.get("create_time"),
                      "video": a.get("video"),
                      "statistics": a.get("statistics"),
                      "collected_at": time.time()} for a in new])
            has_more = bool(j.get("has_more"))
            nc = j.get("max_cursor")
            stalled = (not nc) or (nc == cursor)
            # 仅当服务端明确没有下一页, 或游标没有前进时才结束;
            # "这一页全是已见作品"不代表已经翻到底。
            done = (not has_more) or stalled
            if nc:
                cursor = nc
            if progress:
                progress(len(items), pages, done)
            if self.store:
                payload = {"cursor": cursor, "done": done,
                           "seen": list(seen)[-5000:]}
                try:
                    coro = self.store.save_cursor(ck_key, payload,
                                                  account_id=aid)
                except TypeError:
                    coro = self.store.save_cursor(ck_key, payload)
                await coro
            if done:
                break
            await asyncio.sleep(delay)

        kinds: Dict[str, int] = {}
        for a in items:
            k = kind_of(a)
            kinds[k] = kinds.get(k, 0) + 1
        return {"target": sec_uid, "kind": key, "items": items,
                "new": len(items), "total_known": len(seen), "pages": pages,
                "done": done, "resumed": bool(saved), "cursor": cursor,
                "kinds": kinds, "error": err}

    async def posts_batch(self, sec_uid: str, max_items: int = 200,
                          page_size: int = 24, resume: bool = True,
                          progress=None) -> Dict[str, Any]:
        """全部作品 (视频 + 图文)。"""
        return await self._paged(
            "aweme_post", "posts", sec_uid, max_items, page_size,
            extra_base={"locate_item_id": "",
                        "show_live_replay_strategy": "1",
                        "need_time_list": "0", "time_list_query": "0",
                        "from_user_page": "0"},
            resume=resume, progress=progress)

    async def favorites_batch(self, sec_uid: str, max_items: int = 200,
                              page_size: int = 18, resume: bool = True,
                              progress=None) -> Dict[str, Any]:
        """喜欢/收藏 (私密号可能为空)。"""
        return await self._paged(
            "aweme_favorite", "favorites", sec_uid, max_items, page_size,
            extra_base={"min_cursor": 0}, resume=resume, progress=progress)

    async def profile_batch(self, target: str) -> Dict[str, Any]:
        """主页档案 + 可选一次性作品采样。

        空档案 ≠ 解析失败：``upstream_status`` / ``reason_code`` 回传上游证据，
        ``aweme_count`` 保持 ``None``（不写 0 兜底），``identity`` 始终保留身份。
        """
        ident = await self.resolve(target)
        j = await self.profile(ident["sec_uid"])
        u = j.get("user") or {}
        slim = slim_user(u)
        if self.store and slim.get("uid"):
            await self.store.write_user_profile(str(slim["uid"]), slim)
        sc = j.get("status_code")
        upstream_status = j.get("upstream_status")
        if not upstream_status:
            if sc == 0:
                upstream_status = "ok"
            elif sc is None:
                upstream_status = "empty_body" if not j else "unknown"
            else:
                upstream_status = "upstream_error"
        reason_code = j.get("reason_code")
        if not reason_code:
            if sc != 0:
                reason_code = ("profile_empty" if not u
                               else "profile_status_%s" % sc)
            elif not u:
                reason_code = "profile_empty"
        return {"identity": ident, "profile": slim,
                "aweme_count": slim.get("aweme_count"),
                "status_code": sc,
                "upstream_status": upstream_status,
                "reason_code": reason_code}

    async def mixes(self, sec_uid: str, count: int = 20) -> List[Dict[str, Any]]:
        j = await self.get("mix_list",
                           {"sec_user_id": sec_uid, "cursor": 0,
                            "count": count, "req_from": "channel_pc_web"})
        return (j.get("mix_infos") or [])

    async def mix_videos_batch(self, mix_id: str, max_items: int = 100,
                               page_size: int = 20) -> Dict[str, Any]:
        out, cursor, seen, pages = [], 0, set(), 0
        while len(out) < max_items:
            j = await self.get("mix_aweme", {"mix_id": mix_id,
                                             "cursor": cursor,
                                             "count": page_size})
            pages += 1
            lst = j.get("aweme_list") or []
            new = [a for a in lst if a.get("aweme_id") not in seen]
            for a in new:
                seen.add(a.get("aweme_id"))
            out.extend(new)
            if not j.get("has_more") or not new:
                break
            cursor = j.get("cursor") or j.get("max_cursor") or cursor
            if not cursor:
                break
            await asyncio.sleep(2.0)
        return {"mix_id": mix_id, "items": out, "new": len(out), "pages": pages}

    async def feed_batch(self, n: int = 40, rounds: int = 3) -> Dict[str, Any]:
        """推荐流 (多次拉取去重)。"""
        out, seen = [], set()
        for _ in range(max(1, rounds)):
            try:
                j = await self.get("feed", {"count": n})
            except Exception as e:
                import logging
                logging.getLogger("douyin.feed").warning("feed_batch error: %s", e)
                break
            lst = j.get("aweme_list") or []
            new = [a for a in lst if a.get("aweme_id") not in seen]
            for a in new:
                seen.add(a.get("aweme_id"))
            out.extend(new)
            if not lst:
                break
            await asyncio.sleep(1.0)
        if self.store and out:
            await self.store.write_aweme_stats(
                [{"aweme_id": a.get("aweme_id"), "author": a.get("author"),
                  "media_type": a.get("media_type"), "desc": a.get("desc"),
                  "create_time": a.get("create_time"), "video": a.get("video"),
                  "statistics": a.get("statistics"),
                  "collected_at": time.time()} for a in out])
        return {"items": out, "new": len(out), "rounds": rounds}

    async def search_batch(self, keyword: str, n: int = 30,
                           rounds: int = 3) -> Dict[str, Any]:
        """搜索。"""
        out, seen = [], set()
        last_sc, nil_info = None, None
        for i in range(max(1, rounds)):
            j = await self.get("search",
                               {"keyword": keyword, "offset": i * n, "count": n,
                                "search_source": "normal_search", "search_channel": "aweme_general",
                                "query_correct_type": 1, "is_filter_search": 0})
            last_sc = j.get("status_code")
            nil_info = (j.get("search_nil_info") or {}).get("search_nil_type")
            if last_sc not in (0, None):
                break
            for it in (j.get("data") or []):
                a = it.get("aweme_info") or it
                if a.get("aweme_id") and a["aweme_id"] not in seen:
                    seen.add(a["aweme_id"])
                    out.append(a)
            if not j.get("has_more"):
                break
            await asyncio.sleep(1.5)
        return {"keyword": keyword, "items": out, "new": len(out),
                "status_code": last_sc, "nil_info": nil_info}

    async def hot_search(self) -> Dict[str, Any]:
        j = await self.get("hot_search", {})
        data = j.get("data") or {}
        words = data.get("word_list") or data.get("words") or []
        if not words and isinstance(data, list):
            words = data
        return {"items": words, "total": len(words)}

    async def comments_batch(self, aweme_id: str, max_items: int = 100,
                             page_size: int = 20) -> Dict[str, Any]:
        out, cursor, seen, pages, has_more = [], 0, set(), 0, False
        while len(out) < max_items:
            j = await self.get("comment_list",
                               {"aweme_id": aweme_id, "cursor": cursor,
                                "count": page_size, "item_type": 0,
                                "cut_version": 1, "whale_cut_token": "",
                                "pc_img_format": "webp"})
            pages += 1
            lst = j.get("comments") or []
            new = [x for x in lst if x.get("cid") not in seen]
            for x in new:
                seen.add(x.get("cid"))
            out.extend(new)
            has_more = bool(j.get("has_more"))
            if not has_more or not new:
                break
            cursor = j.get("cursor") or cursor
            if not cursor:
                break
            await asyncio.sleep(1.5)
        return {"aweme_id": aweme_id, "items": out, "new": len(out),
                "pages": pages, "has_more": has_more, "next_cursor": cursor}

    # ------------------------------------------------------------ 我的内容
    async def self_profile(self) -> Dict[str, Any]:
        """当前登录账号自己的档案（uid + sec_uid）。

        ``/aweme/v1/web/user/profile/self/`` 只需要公共参数，返回
        ``{user, user_collect_count, user_watchlater_count}``。
        """
        j = await self.get("profile_self", {}, host=V.HOST_MAIN)
        u = j.get("user") or {}
        if not u:
            return {"ok": False, "status_code": j.get("status_code"),
                    "status_msg": j.get("status_msg"),
                    "hint": "profile/self 未返回 user（登录态可能失效/被风控）"}
        slim = slim_user(u)
        collect = (j.get("user_collect_count") or {}).get("collect_count_list") or []
        collect_count = 0
        if collect and isinstance(collect[0], dict):
            collect_count = int(collect[0].get("collect_count") or 0)
        slim["collect_count"] = collect_count
        slim["watchlater_count"] = int(
            (j.get("user_watchlater_count") or {}).get("watch_later_count")
            or (j.get("user_watchlater_count") or {}).get("count") or 0)
        if self.store and slim.get("uid"):
            try:
                await self.store.write_user_profile(str(slim["uid"]), slim)
            except Exception:
                pass
        return {"ok": True, "profile": slim,
                "collect_count": collect_count,
                "watchlater_count": slim["watchlater_count"],
                "status_code": j.get("status_code")}

    async def daily_batch(self, sec_uid: str, max_items: int = 100,
                          page_size: int = 18) -> Dict[str, Any]:
        """日常（best-effort）。

        PC Web 没有独立的「日常」Tab/端点；这里复用作品流并按
        ``is_story`` / ``is_moment_history`` 过滤。若账号的日常不在作品流里，
        返回空并带 ``unsupported`` 说明，前端不要当成错误。
        """
        r = await self.posts_batch(sec_uid, max_items=max_items,
                                   page_size=page_size, resume=False)
        items = [a for a in (r.get("items") or [])
                 if int(a.get("is_story") or 0) == 1
                 or int(a.get("is_moment_history") or 0) == 1
                 or int(a.get("story_type") or 0) > 0]
        return {"target": sec_uid, "kind": "daily", "items": items,
                "new": len(items), "pages": r.get("pages"),
                "done": r.get("done"), "error": r.get("error"),
                "unsupported": not items,
                "hint": ("PC Web 未暴露独立「日常」端点；已按作品流中的 "
                         "is_story/is_moment_history 过滤，当前账号为空。"
                         if not items else None)}

    async def collections_batch(self, max_items: int = 100,
                                page_size: int = 18) -> Dict[str, Any]:
        """收藏（平铺作品）。优先 GET，失败降级 POST 表单。"""
        out, cursor, seen, pages = [], 0, set(), 0
        last: Dict[str, Any] = {}
        while len(out) < max_items:
            j = await self.get("listcollection",
                               {"cursor": cursor, "count": page_size},
                               host=V.HOST_MAIN)
            if (j.get("status_code") not in (0, None)
                    or not (j.get("aweme_list") or [])):
                j = await self.post("listcollection", {"cursor": cursor,
                                                       "count": page_size},
                                    host=V.HOST_MAIN)
            last = j or {}
            lst = j.get("aweme_list") or []
            new = [a for a in lst if a.get("aweme_id") not in seen]
            for a in new:
                seen.add(a.get("aweme_id"))
            out.extend(new)
            pages += 1
            if not j.get("has_more") or not new:
                break
            nc = j.get("cursor") or j.get("max_cursor") or 0
            if not nc or nc == cursor:
                break
            cursor = nc
            await asyncio.sleep(1.5)
        return {"items": out[:max_items], "new": len(out[:max_items]),
                "pages": pages, "has_more": bool(last.get("has_more")),
                "status_code": last.get("status_code"),
                "status_msg": last.get("status_msg"),
                "signed": last.get("_post_signed")}

    async def history_batch(self, max_items: int = 100,
                            page_size: int = 20) -> Dict[str, Any]:
        """足迹（观看历史）。响应 aweme_date 是 {aweme_id: 观看时间}。"""
        out, cursor, seen, pages = [], 0, set(), 0
        dates: Dict[str, Any] = {}
        last: Dict[str, Any] = {}
        while len(out) < max_items:
            j = await self.get("history_read",
                               {"max_cursor": cursor, "count": page_size,
                                "status": 0, "category": 0, "directory": 0},
                               host=V.HOST_MAIN)
            last = j or {}
            lst = j.get("aweme_list") or []
            new = [a for a in lst if a.get("aweme_id") not in seen]
            for a in new:
                seen.add(a.get("aweme_id"))
            out.extend(new)
            try:
                dates.update(j.get("aweme_date") or {})
            except Exception:
                pass
            pages += 1
            if not j.get("has_more") or not new:
                break
            nc = j.get("max_cursor") or 0
            if not nc or nc == cursor:
                break
            cursor = nc
            await asyncio.sleep(1.5)
        for a in out:
            ts = dates.get(str(a.get("aweme_id")))
            if ts:
                a["_history_time"] = ts
        return {"items": out[:max_items], "new": len(out[:max_items]),
                "pages": pages, "has_more": bool(last.get("has_more")),
                "status_code": last.get("status_code"),
                "status_msg": last.get("status_msg")}

    async def comment_replies_batch(self, aweme_id: str, comment_id: str,
                                    max_items: int = 100,
                                    page_size: int = 20) -> Dict[str, Any]:
        """某条一级评论下的回复列表。"""
        out, cursor, seen, pages = [], 0, set(), 0
        last: Dict[str, Any] = {}
        while len(out) < max_items:
            j = await self.get("comment_reply_list",
                               {"item_id": str(aweme_id),
                                "comment_id": str(comment_id),
                                "cursor": cursor, "count": page_size,
                                "item_type": 0, "cut_version": 1},
                               host=V.HOST_MAIN)
            last = j or {}
            lst = j.get("comments") or []
            new = [x for x in lst if x.get("cid") not in seen]
            for x in new:
                seen.add(x.get("cid"))
            out.extend(new)
            pages += 1
            if not j.get("has_more") or not new:
                break
            nc = j.get("cursor")
            if not nc or nc == cursor:
                break
            cursor = nc
            await asyncio.sleep(1.2)
        return {"aweme_id": aweme_id, "comment_id": comment_id,
                "items": out[:max_items], "new": len(out[:max_items]),
                "pages": pages, "has_more": bool(last.get("has_more"))}

    async def comment_publish(self, aweme_id: str, text: str,
                              reply_id: str = "0",
                              reply_to_reply_id: str = "0",
                              text_extra: Optional[List[Dict[str, Any]]] = None
                              ) -> Dict[str, Any]:
        """发布评论/回复（真实写操作，调用方必须先过写闸门）。

        成功判据：``status_code == 0`` 且响应 ``comment.cid`` 非空。
        """
        body = {
            "aweme_id": str(aweme_id),
            "text": str(text or ""),
            "text_extra": json.dumps(text_extra or [], ensure_ascii=False),
            "comment_send_celltime": "0",
            "comment_video_celltime": "0",
        }
        # 前端 JS 里 reply_id/reply_to_reply_id 未传时会被 qs.stringify 省略；
        # 服务端把显式的 "0" 当成非法 cid（sc=8）。一级评论必须不带这两个字段。
        rid = str(reply_id or "").strip()
        rrid = str(reply_to_reply_id or "").strip()
        if rid and rid != "0":
            body["reply_id"] = rid
        if rrid and rrid != "0":
            body["reply_to_reply_id"] = rrid
        j = await self.post("comment_publish", body,
                            extra={"app_name": "aweme",
                                   "enter_from": "personal_homepage",
                                   "previous_page": "personal_homepage"},
                            host=V.HOST_HJ, timeout=40.0)
        c = (j or {}).get("comment") or {}
        return {
            "ok": (j or {}).get("status_code") == 0 and bool(c.get("cid")),
            "status_code": (j or {}).get("status_code"),
            "status_msg": (j or {}).get("status_msg"),
            "cid": c.get("cid"),
            "comment": c,
            "signed": (j or {}).get("_post_signed"),
            "raw": None if (j or {}).get("status_code") == 0 else j,
        }


def make(client, acct, http: Optional[DouyinHttp] = None,
         limiter: Any = None, store: Any = None) -> AwemeClient:
    from .http import get_http_for_account
    h = http or get_http_for_account(acct)
    return AwemeClient(client, acct, http=h, limiter=limiter, store=store)