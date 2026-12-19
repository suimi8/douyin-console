"""直播间(webcast)客户端 —— 探测与实现层。

现状: 本地抓取清单只确认了 6 条 webcast 路径, 核心直播间 API 族
(room/web/enter、comment/list、user_list、gift/list、product/list、web_socket)
在仓库中从未实现, 签名是否被接受也未验证。

因此本模块的核心价值是 probe_targets(): 用一个真实 room_id 把整族端点
逐个试一遍, 用实测结果决定哪些功能可以点亮 —— 而不是先写实现再猜。
"""
from __future__ import annotations

import json
import os
import ssl
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .accounts import client_for
from .features import KNOWN_WEBCAST_PATHS, PROBE_TARGETS

LIVE_HOST = "live.douyin.com"
# 备用 host (去重: 不要再包含 LIVE_HOST 本身)
ALT_HOSTS = ("webcast.amemv.com",)


def _opener_for_account(acct: Any):
    """获取与账号全局代理严格绑定的 urllib OpenerDirector。"""
    if acct is not None and hasattr(acct, "get_urllib_opener"):
        return acct.get_urllib_opener()
    proxy = None
    if acct is not None:
        proxy = (getattr(acct, "proxy_url", None) or "").strip() or None
    ctx = ssl.create_default_context()
    if proxy:
        handler = urllib.request.ProxyHandler({"http": proxy, "https": proxy})
        return urllib.request.build_opener(handler, urllib.request.HTTPSHandler(context=ctx))
    return urllib.request.build_opener(urllib.request.HTTPSHandler(context=ctx))


def _ensure_endpoints() -> None:
    """把 webcast 路径注入 v5 的 ENDPOINTS 表 (运行时, 不改源码)。"""
    from protocol import douyin_client_v5 as v5
    for name, path, _desc in KNOWN_WEBCAST_PATHS + PROBE_TARGETS:
        if name not in v5.ENDPOINTS:
            v5.ENDPOINTS[name] = (path, "170400")
        else:
            v5.ENDPOINTS[name] = (path, v5.ENDPOINTS[name][1])


# v5 的写操作熔断按路径子串匹配, /webcast/web/feed/follow/ 是只读接口, 需放行
def _allow_readonly_webcast() -> None:
    from protocol import douyin_client_v5 as v5
    global _WRITE_OPS_PATCHED
    if not _WRITE_OPS_PATCHED:
        v5.WRITE_OPS = tuple(w for w in v5.WRITE_OPS
                             if w not in ("/follow", "/feed"))
        _WRITE_OPS_PATCHED = True


_WRITE_OPS_PATCHED = False

# 这些 key 说明响应里有真实业务数据
_DATA_KEYS = ("room", "data", "users", "comments", "gifts", "products", "ranks",
              "lotteries", "shares", "user_list", "comment_list", "gift_list",
              "product_list", "web_socket", "anchor", "room_id", "status")


def _classify(obj: Any) -> str:
    """把已解析的 JSON 响应归类。"""
    if obj is None:
        return "none_response"
    if not isinstance(obj, dict):
        return "non_dict"
    txt = json.dumps(obj, ensure_ascii=False)
    if "ArgusSecurityPlugin" in txt or "Sign Invalid" in txt:
        return "signature_blocked"
    if "Uifid Not Found" in txt:
        return "uifid_missing"
    sc = obj.get("status_code")
    if sc is None:
        # 没有 status_code: 看是否有业务数据
        if any(k in obj for k in _DATA_KEYS):
            return "data_no_status"
        return "json_unknown"
    if sc == 0:
        return "empty_shell" if not any(
            k in obj for k in _DATA_KEYS if k != "status") else "data"
    # status_code != 0: 非零但仍可能有数据(如 8xxx 成功码)
    for k in _DATA_KEYS:
        v = obj.get(k)
        if v not in (None, [], {}, ""):
            return "data"
    return "sc_error"


def probe_targets(room_id: str, account_id: Optional[str] = None,
                  only: Optional[List[str]] = None,
                  include_alt_host: bool = True) -> List[Dict[str, Any]]:
    """用真实 room_id 探测整族 webcast 端点。

    返回每个目标的: 端点名 / 路径 / host / HTTP 状态 / 分类 / 响应片段 / 耗时。
    不做任何写操作。
    """
    _ensure_endpoints()
    _allow_readonly_webcast()
    client, acct = client_for(account_id, sign=True, delay=2.0,
                              verbose=False, allow_write=False)
    results: List[Dict[str, Any]] = []
    targets = PROBE_TARGETS + [(n, p, d) for n, p, d in KNOWN_WEBCAST_PATHS]
    if only:
        targets = [t for t in targets if t[0] in only]

    for name, path, desc in targets:
        hosts = [LIVE_HOST] + list(ALT_HOSTS)
        for host in hosts:
            t0 = time.time()
            rec: Dict[str, Any] = {
                "key": name, "path": path, "desc": desc, "host": host,
                "room_id": room_id, "account": acct.account_id,
            }
            try:
                # v5 request(raw=True) 返回的是已解析的 JSON 对象
                obj = client.request(name, extra={"room_id": room_id,
                                                  "web_rid": room_id},
                                     host=host, raw=True)
                rec["verdict"] = _classify(obj)
                rec["status_code"] = (obj.get("status_code")
                                      if isinstance(obj, dict) else None)
                rec["resp_keys"] = (sorted(obj.keys())[:18]
                                    if isinstance(obj, dict) else None)
                rec["bytes"] = len(json.dumps(obj, ensure_ascii=False)) if obj is not None else 0
                rec["snippet"] = json.dumps(obj, ensure_ascii=False)[:300]
            except Exception as e:
                rec["verdict"] = "exception"
                rec["status_code"] = None
                rec["bytes"] = 0
                rec["snippet"] = "%s: %s" % (type(e).__name__, str(e))[:200]
            rec["elapsed_ms"] = int((time.time() - t0) * 1000)
            results.append(rec)
            if rec["verdict"] in ("data", "data_no_status"):
                break
    return results


def summarize(results: List[Dict[str, Any]]) -> Dict[str, Any]:
    ok = [r for r in results if r["verdict"] == "data"]
    blocked = [r for r in results if r["verdict"] in
               ("signature_blocked", "uifid_missing", "empty_shell", "http_403")]
    return {
        "total": len(results),
        "with_data": len(ok),
        "blocked": len(blocked),
        "working_keys": [r["key"] for r in ok],
        "blocked_keys": sorted({r["key"] for r in blocked}),
        "verdict_histogram": _histogram(results),
    }


def _histogram(results: List[Dict[str, Any]]) -> Dict[str, int]:
    h: Dict[str, int] = {}
    for r in results:
        h[r["verdict"]] = h.get(r["verdict"], 0) + 1
    return h


# ---------------------------------------------------------------------------
# 按真实客户端抓包模板发 webcast 请求
#
# 依据 out/cacheurls/all_urls.txt 里客户端实际请求的完整 query:
#   live.douyin.com/webcast/room/info_by_scene/?aid=6383&app_name=douyin_web
#       &live_id=1&device_platform=web&...&room_id=<RID>&scene=aweme_video_feed_pc
#       &channel=channel_pc_web&region=cn&device_id=<webid>&device_type=windows_device
#       &version_code=807000&webcast_sdk_version=2450&ignoreToast=true&msToken=...
#   www.douyin.com/webcast/web/feed/follow/?device_platform=webapp&...
#       &pc_client_type=2&pc_libra_divert=Windows&platform=PC&downlink=...
#
# 与 v5 的 aweme 公共参数有实质差异 (device_platform / pc_client_type /
# app_name / webcast_sdk_version / 网络参数等), 混用会被服务端静默丢弃。
# ---------------------------------------------------------------------------

WEB_COMMON = {
    "aid": "6383",
    "channel": "channel_pc_web",
    "cookie_enabled": "true",
    "screen_width": "1707",
    "screen_height": "1067",
    "browser_language": "zh-CN",
    "browser_platform": "Win32",
    "browser_name": "Chrome",
    "browser_version": "136.0.7103.59",
    "browser_online": "true",
    "engine_name": "Blink",
    "engine_version": "136.0.7103.59",
    "os_name": "Windows",
    "os_version": "10",
    "platform": "PC",
    "downlink": "1.55",
    "effective_type": "4g",
    "round_trip_time": "0",
    "device_memory": "8",
    "cpu_core_num": "20",
    "support_h265": "1",
    "support_dash": "1",
    "pc_libra_divert": "Windows",
    "pc_client_type": "2",
    "version_code": "807000",
    "language": "zh-CN",
    "region": "cn",
    "app_name": "douyin_web",
    "device_type": "windows_device",
    "webcast_sdk_version": "2450",
    "ignoreToast": "true",
}

# 不再内置抓包 msToken: 它属于特定账号且会过期。优先用账号自己的
# sign_material/cookie; 调试时可用 DOUYIN_MS_TOKEN 环境变量临时注入。
CAPTURED_MS_TOKEN = ""


def webreq(client, acct, host: str, path: str, extra: Optional[Dict[str, Any]] = None,
           device_platform: str = "webapp", use_ms_token: bool = True,
           timeout: int = 25, include_json: bool = False,
           *, guest: bool = False) -> Dict[str, Any]:
    """按真实抓包模板拼 query -> a_bogus 签名 -> 发请求, 返回判定与原文。"""
    import urllib.error
    import urllib.parse
    import urllib.request
    import ssl

    sm = acct.sign_material
    q: Dict[str, str] = dict(WEB_COMMON)
    q["device_platform"] = device_platform
    q["webid"] = sm.get("webid") or acct.cookies.get("webid", "")
    q["device_id"] = q["webid"]
    if sm.get("uifid"):
        q["uifid"] = sm["uifid"]
    for k in ("verifyFp", "fp"):
        if sm.get(k):
            q[k] = sm[k]
    if use_ms_token:
        tok = (sm.get("msToken") or acct.cookies.get("msToken")
               or os.environ.get("DOUYIN_MS_TOKEN") or "")
        if tok:
            q["msToken"] = tok
    if extra:
        q.update({k: v for k, v in extra.items() if v is not None})

    qs = urllib.parse.urlencode(q, safe="|")
    sig = client.signer.sign(qs) if client.signer else None
    url = "https://%s%s?%s" % (host, path, qs)
    if sig:
        url += "&a_bogus=" + urllib.parse.quote(sig["X-Bogus"], safe="")

    from .http import strip_login_cookies
    eff_cookies = strip_login_cookies(acct.cookies) if guest else acct.cookies
    ck = "; ".join("%s=%s" % (k, v) for k, v in eff_cookies.items())
    headers = {
        "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                       "(KHTML, like Gecko) Chrome/136.0.7103.59 Safari/537.36"),
        "Referer": "https://%s/" % host,
        "Origin": "https://%s" % host,
        "Cookie": ck,
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "zh-CN,zh;q=0.9",
    }
    if not guest and eff_cookies.get("passport_csrf_token"):
        headers["x-tt-passport-csrf-token"] = eff_cookies["passport_csrf_token"]
    if sig:
        headers["X-Bogus"] = sig["X-Bogus"]
        headers["X-MS-STUB"] = sig["msStub"]

    out: Dict[str, Any] = {"host": host, "path": path, "url_len": len(url),
                           "params": len(q)}
    try:
        rq = urllib.request.Request(url, headers=headers)
        with _opener_for_account(acct).open(rq, timeout=timeout) as r:
            body = r.read()
            out["http"] = r.status
    except urllib.error.HTTPError as e:
        body = e.read()
        out["http"] = e.code
    except Exception as e:
        out["http"] = None
        out["verdict"] = "exception"
        out["snippet"] = "%s: %s" % (type(e).__name__, str(e))[:200]
        return out

    out["bytes"] = len(body)
    out["snippet"] = body[:260].decode("utf-8", "replace")
    if not body:
        out["verdict"] = "empty_body"
        return out
    try:
        obj = json.loads(body.decode("utf-8", "replace"))
        out["verdict"] = _classify(obj)
        out["status_code"] = obj.get("status_code")
        out["resp_keys"] = sorted(obj.keys())[:18]
        if include_json:
            out["_json"] = obj
    except Exception:
        out["verdict"] = "non_json"
    return out


# ---------------------------------------------------------------------------
# 已实测可用的直播间服务 (2026-10-16, room_id=7697264865148144424 等)
#
#   follow_feed()      www.douyin.com  1.2 MB  关注开播列表   ✅
#   room_info()        live.douyin.com 61-71 KB 直播间完整信息 ✅
#   user_live_status() live.douyin.com sc=0    开播状态       ✅
#   live_setting()     live.douyin.com 584 KB  全局配置       ✅
#   dress_list()       live.douyin.com 1.4 MB  装扮列表       ✅
#
#   room_enter()       live.douyin.com 200/0B  仍阻塞
# ---------------------------------------------------------------------------

WEB_HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/136.0.7103.59 Safari/537.36"),
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "zh-CN,zh;q=0.9",
}


def _fetch_json(client, acct, host: str, path: str, extra: Dict[str, Any],
                device_platform: str = "web", *, guest: bool = False) -> Dict[str, Any]:
    """webreq 的 JSON 版: 直接返回解析后的 dict (失败时返回带 error 的 dict)。"""
    r = webreq(client, acct, host, path, extra,
               device_platform=device_platform, include_json=True, guest=guest)
    if r.get("verdict") in ("data", "data_no_status", "json_unknown"):
        obj = r.get("_json")
        if isinstance(obj, dict):
            return {"ok": True, "host": host, "path": path,
                    "status_code": obj.get("status_code"), "data": obj.get("data")}
    return {"ok": False, "host": host, "path": path, "verdict": r.get("verdict"),
            "http": r.get("http"), "bytes": r.get("bytes"), "snippet": r.get("snippet")}


def follow_feed(client, acct) -> Dict[str, Any]:
    """关注的主播开播列表 (实测 1.2 MB)。"""
    return _fetch_json(client, acct, "www.douyin.com", "/webcast/web/feed/follow/",
                       {"scene": "aweme_pc_follow_top",
                        "update_version_code": "805301"},
                       device_platform="webapp")


def room_info(client, acct, room_id: str) -> Dict[str, Any]:
    """直播间完整信息 (实测 61-71 KB, 161 个顶层字段)。

    含: owner(主播) / user_count(在线) / stream_url(流地址) /
        ecom_data.room_cart_v2.show_cart(小黄车标志) / status(2=直播中) 等。
    """
    return _fetch_json(client, acct, "live.douyin.com", "/webcast/room/info_by_scene/",
                       {"room_id": room_id, "live_id": "1",
                        "scene": "aweme_video_feed_pc"},
                       device_platform="web", guest=True)


def user_live_status(client, acct, user_id: str) -> Dict[str, Any]:
    """判断指定 uid 是否在直播 (实测 sc=0)。"""
    return _fetch_json(client, acct, "live.douyin.com",
                       "/webcast/distribution/check_user_live_status/",
                       {"user_ids": user_id, "distribution_scenes": "2"},
                       device_platform="webapp", guest=True)


def live_setting(client, acct) -> Dict[str, Any]:
    """直播全局配置 (实测 584 KB)。"""
    return _fetch_json(client, acct, "live.douyin.com", "/webcast/setting/", {}, guest=True)


def dress_list(client, acct) -> Dict[str, Any]:
    """直播装扮列表 (实测 1.4 MB)。"""
    return _fetch_json(client, acct, "live.douyin.com", "/webcast/dress/list/", {}, guest=True)


def room_enter(client, acct, room_id: str) -> Dict[str, Any]:
    """进入直播间 —— **这是唯一能拿到累计点赞数的接口**。

    ⚠ 2026-10-18 修正: 旧实现打的是 ``/webcast/room/web/enter/``, 那个端点
    带 ``web_rid`` 时返回 **200 + 0 字节**, 所以一直"待攻"。真正的端点是
    ``/webcast/room/enter/``(少了 ``/web``), 返回 ~72 KB 完整 room。

    为什么必须用它拿点赞:
      · ``/webcast/room/info_by_scene/``(即 :func:`room_info`) 的
        ``like_count`` / ``stats.like_count`` / ``stats.digg_count``
        对 web 观众**恒为 0**(服务端把 stats.id 都抹成 0), 不是取错字段;
      · 本端点顶层 ``like_count`` 是房间累计点赞, 实测 12k 在线房间
        每 2 秒涨 12~25, 单调递增。

    参数用 ``room_id`` + **空 web_rid** + ``enter_type=1``, 与网页进房一致。
    异步版见 :meth:`console.webcast_async.WebcastAsync.room_enter_by_room_id`。
    """
    return _fetch_json(client, acct, "live.douyin.com", "/webcast/room/enter/",
                       {"room_id": str(room_id), "web_rid": "",
                        "enter_type": "1", "live_id": "1",
                        "is_need_double_stream": "true"})


# ---------------------------------------------------------------------------
# 2026-10-16 二次抓包 (客户端在直播间内) 新解锁的端点
# 来源: _work/snap2  730 MB 缓存全量普查
# ---------------------------------------------------------------------------

LIVE_PC_COMMON = {
    "aid": "6383",
    "app_name": "douyin_web",
    "device_platform": "web",
    "language": "zh-CN",
    "live_id": "1",
    "enter_from": "web_live",
    "version_code": "251700",
    "browser_name": "Chrome",
    "browser_version": "136.0.7103.59",
    "os_name": "Windows",
    "os_version": "10",
    "cookie_enabled": "true",
    "ignoreToast": "true",
    "webcast_sdk_version": "2450",
}


def _fetch_pc(client, acct, path: str, extra: Dict[str, Any],
              drop: Optional[Sequence[str]] = None,
              method: str = "GET",
              form: Optional[Dict[str, Any]] = None,
              *, guest: bool = False) -> Dict[str, Any]:
    """live_pc 主参数集请求 (区别于 WEB_COMMON 的 aweme 参数集)。

    drop: 需要从 LIVE_PC_COMMON 里剔除的键 (不同端点用的字段集并不相同)。
    method="POST" 时用 form 字段作为 application/x-www-form-urlencoded 请求体。
    """
    import urllib.parse
    import urllib.request
    import ssl

    sm = acct.sign_material
    q = dict(WEB_COMMON)
    q.update(LIVE_PC_COMMON)
    for k in (drop or ()):
        q.pop(k, None)
    q["webid"] = sm.get("webid") or ""
    q["device_id"] = q["webid"]
    for k in ("uifid", "verifyFp", "fp"):
        if sm.get(k):
            q[k] = sm[k]
    q["msToken"] = sm.get("msToken") or CAPTURED_MS_TOKEN
    body_bytes = None
    if form:
        extra = dict(extra or {})
        extra.update(form)
    q.update({k: v for k, v in extra.items() if v is not None})

    qs = urllib.parse.urlencode(q)
    sig = client.signer.sign(qs)
    url = "https://live.douyin.com%s?%s&a_bogus=%s" % (
        path, qs, urllib.parse.quote(sig["X-Bogus"], safe=""))
    from .http import strip_login_cookies
    eff_cookies = strip_login_cookies(acct.cookies) if guest else acct.cookies
    ck = "; ".join("%s=%s" % (k, v) for k, v in eff_cookies.items())
    h = dict(WEB_HEADERS)
    h["Referer"] = "https://live.douyin.com/"
    h["Cookie"] = ck
    h["X-Bogus"] = sig["X-Bogus"]
    h["X-MS-STUB"] = sig["msStub"]
    if method == "POST":
        h["Content-Type"] = "application/x-www-form-urlencoded"
        body_bytes = urllib.parse.urlencode(
            {k: v for k, v in (form or {}).items() if v is not None}
        ).encode("utf-8")
    req = urllib.request.Request(url, headers=h, data=body_bytes,
                                 method=method)
    try:
        with _opener_for_account(acct).open(req, timeout=30) as resp:
            body = resp.read()
    except urllib.error.HTTPError as e:
        return {"ok": False, "path": path, "http": e.code,
                "error": e.read()[:200].decode("utf-8", "replace")}
    if not body:
        return {"ok": False, "path": path, "http": 200, "bytes": 0,
                "verdict": "empty_body"}
    try:
        obj = json.loads(body.decode("utf-8", "replace"))
    except Exception:
        return {"ok": False, "path": path, "bytes": len(body), "verdict": "non_json"}
    sc = obj.get("status_code")
    # 实测 /webcast/lottery/... 会回 200 + ok 但 status_code=43913；
    # 只看 HTTP 200 会把错误当成功，前端拿到一堆 null。
    ok = sc in (0, None)
    return {"ok": ok, "path": path, "bytes": len(body),
            "status_code": sc, "data": obj.get("data"),
            "extra": obj.get("extra"),
            "verdict": None if ok else ("status_%s" % sc)}


def _parse_audience_user(it: Dict[str, Any]) -> Dict[str, Any]:
    """把 audience ranklist 的一个 ranks[i] 摊平成展示行。

    实证 (HAR + 自抓)：官方在线观众榜 item.score 恒为 0/1 哑值，真实可用字段是
    user 里的 pay_grade.level (消费等级)、fans_club (粉丝团)、follow 状态。
    """
    u = it.get("user") or {}
    pg = u.get("pay_grade") or {}
    fans = (u.get("fans_club") or {}).get("data") or {}
    badge = pg.get("new_im_icon_with_level") or {}
    return {
        "rank": it.get("rank"),
        "user_id": u.get("id_str") or u.get("id"),
        "nickname": u.get("nickname"),
        "sec_uid": u.get("sec_uid"),
        "display_id": u.get("display_id"),
        "avatar": (((u.get("avatar_thumb") or {}).get("url_list") or [None])[0]),
        "pay_level": pg.get("level"),
        "pay_level_icon": (((badge or {}).get("url_list") or [None])[0]),
        "fans_level": fans.get("level"),
        "fans_club_name": fans.get("club_name") or "",
        "is_follower": bool(u.get("is_follower")),
        "is_following": bool(u.get("is_following")),
        "ticket_count": u.get("ticket_count"),
        "fan_ticket_count": u.get("fan_ticket_count"),
        "watch_duration_month": u.get("watch_duration_month"),
        "score": it.get("score"),
        "exactly_score": it.get("exactly_score"),
        "delta": it.get("delta"),
        "first_gift": (it.get("first_gift") or {}).get("name")
                      if isinstance(it.get("first_gift"), dict) else False,
        "score_description": it.get("score_description"),
    }


def _audience_flags(users: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """对摊平后的观众行给出诚实标记。"""
    uids = [str(u.get("user_id") or "") for u in users]
    masked = sum(1 for x in uids if x in ("111111", "0", ""))
    # 哑值判定: score 全落在 {0,1} 且 exactly_score 全空 —— 官方观众榜实测如此
    score_stub = bool(users) and all(
        (u.get("score") or 0) in (0, 1) and not (u.get("exactly_score") or "")
        for u in users)
    return {
        "masked_count": masked,
        "masked": masked * 2 > len(users) if users else False,
        "score_is_stub": score_stub,
    }


def audience_ranklist(client, acct, room_id: str, anchor_id: str,
                      sec_anchor_id: Optional[str] = None,
                      rank_type: str = "30") -> Dict[str, Any]:
    """在线观众榜 / 贡献榜 (实测 1.4 MB, 200 个用户)。

    rank_type=30 为观众榜; 字段实证 (HAR 抓包 2026-10-20):
        ranks[i].user.id_str / nickname / sec_uid / display_id / avatar_thumb
        ranks[i].item.score 恒为 0/1 (官方哑值) —— 真实信息在 user 里:
        pay_grade.level (真实消费等级 23/15/...), fans_club.level,
        follow 状态, ticket 计数。
    观众信息可能被服务端脱敏 (id=111111, 昵称 龙***) —— 用 masked 标记。
    """
    r = _fetch_pc(client, acct, "/webcast/ranklist/audience/",
                  {"room_id": room_id, "rank_type": rank_type,
                   "anchor_id": anchor_id, "sec_anchor_id": sec_anchor_id},
                  guest=True)
    if not r.get("ok"):
        return r
    d = r.get("data") or {}
    ranks = d.get("ranks") or []
    r["count"] = len(ranks)
    r["total"] = d.get("total")
    r["has_more"] = d.get("has_more")
    r["label"] = d.get("label")
    r["user_count_desc"] = d.get("user_count_desc")
    users = [_parse_audience_user(it) for it in ranks]
    r.update(_audience_flags(users))
    r["users"] = users
    r.pop("data", None)
    return r


def lottery_rights(client, acct, room_id: str, lottery_id: str,
                   anchor_id: str) -> Dict[str, Any]:
    """福袋信息 + 当前账号参与资格 (实测 2767 B)。

    实测字段:
        lottery_info.lottery_id / status / start_time / draw_time /
                     count_down / candidate_num / conditions
        candidate_user_num / has_wish_gift / hit_black_list
        user_condition.{is_watching, has_command, has_follow,
                        is_fansclub_member, has_gift, fans_level, has_shared,
                        has_help_wish}
    其中 has_command 即"是否已发过福袋口令", 是发言频次统计需要排除的口令来源。
    """
    r = _fetch_pc(client, acct, "/webcast/lottery/melon/check_user_right/",
                  {"room_id": room_id, "lottery_id": lottery_id,
                   "anchor_id": anchor_id})
    if not r.get("ok"):
        return r
    d = r.get("data") or {}
    info = d.get("lottery_info") or {}
    r["lottery"] = {
        "lottery_id": info.get("lottery_id"),
        "status": info.get("status"),
        "start_time": info.get("start_time"),
        "draw_time": info.get("draw_time"),
        "count_down": info.get("count_down"),
        "current_time": info.get("current_time"),
        "candidate_num": info.get("candidate_num"),
        "extra_award_lucky_count": info.get("extra_award_lucky_count"),
        "conditions": info.get("conditions"),
    }
    r["my_rights"] = {
        "candidate_user_num": d.get("candidate_user_num"),
        "has_wish_gift": d.get("has_wish_gift"),
        "hit_black_list": d.get("hit_black_list"),
        "user_condition": d.get("user_condition"),
    }
    r.pop("data", None)
    return r


def lottery_record(client, acct, room_id: str, lottery_id: str,
                   anchor_id: str) -> Dict[str, Any]:
    """参与福袋 (record_room) —— GET 优先, 失败再用 POST form 重试一次。

    该端点没有出现在 730 MB 抓包 corpus 里 (PROBE_RESULT 7.1 节只收录了
    check_user_right), 参数契约按同族端点推导。不论 GET/POST 结果如何都
    原样上报 status_code / verdict / data, 不本地判定成功。
    """
    base = {"room_id": room_id, "lottery_id": lottery_id,
            "anchor_id": anchor_id}
    g = _fetch_pc(client, acct, "/webcast/lottery/melon/record_room/", base)
    if g.get("ok") or g.get("status_code") in (2,):
        return {"ok": bool(g.get("ok")), "method": "GET",
                "status_code": g.get("status_code"),
                "data": g.get("data"), "verdict": g.get("verdict"),
                "http": g.get("http"), "error": g.get("error")}
    p = _fetch_pc(client, acct, "/webcast/lottery/melon/record_room/", base,
                  method="POST", form=base)
    return {"ok": bool(p.get("ok")), "method": "POST",
            "get_status_code": g.get("status_code"),
            "post_status_code": p.get("status_code"),
            "post_verdict": p.get("verdict") or p.get("error"),
            "data": p.get("data"),
            "http": p.get("http"), "error": p.get("error")}


def fansclub_homepage(client, acct, room_id: str,
                      anchor_id: Optional[str] = None) -> Dict[str, Any]:
    """粉丝团首页信息 (端点来自二次抓包, 参数待补)。"""
    return _fetch_pc(client, acct, "/webcast/fansclub/homepage/",
                     {"room_id": room_id, "anchor_id": anchor_id})


def lottery_info(client, acct, room_id: str, lottery_id: str,
                 anchor_id: str) -> Dict[str, Any]:
    """福袋详情 (melon 同族, PROBE_RESULT 7.1 端点确认)。

    与 check_user_right 同域同参; 分组结果不做本地改写, 原样上报。
    """
    return _fetch_pc(client, acct, "/webcast/lottery/melon/lottery_info/",
                     {"room_id": room_id, "lottery_id": lottery_id,
                      "anchor_id": anchor_id})


def wish_list(client, acct, room_id: str,
              anchor_id: Optional[str] = None) -> Dict[str, Any]:
    """心愿单 (端点确认, 字段未实证 —— 原样透传 data, 不挑字段)。"""
    return _fetch_pc(client, acct, "/webcast/wish/list/",
                     {"room_id": room_id, "anchor_id": anchor_id})


# gift/list 在 251700 下实测可用; 抓包 URL 里的 170400 亦可, 但勿与
# LIVE_PC_COMMON 的其它字段混用 (实测会返回空 gifts)。
GIFT_PC = {
    "channel": "channel_pc_web",
    "platform": "PC",
    "engine_name": "Blink",
    "engine_version": "136.0.7103.59",
    "device_memory": "8",
    "cpu_core_num": "20",
    "downlink": "10",
    "effective_type": "4g",
    "round_trip_time": "100",
    "browser_online": "true",
    "user_unique_id": "",
}


def gift_catalog(client, acct, room_id: str = "") -> Dict[str, Any]:
    """礼物全量目录 (实测 3.6 MB, 1221 个礼物, 14 个 page 分组)。

    实测结构: data.pages[].gifts[], 每个礼物 68 个字段。
    关键字段:
        id / name / describe / diamond_count(音币) / combo(连击) /
        icon / webp_image / gift_scene / duration / group_info /
        trigger_words(触发口令, 对应弹幕正文里的 [礼物名]) /
        for_fansclub / sort_score / is_locked / vip_level / honor_level
    """
    extra = dict(GIFT_PC)
    extra.pop("user_unique_id", None)
    sm = acct.sign_material
    extra["user_unique_id"] = sm.get("webid") or ""
    extra["room_id"] = room_id
    r = _fetch_pc(client, acct, "/webcast/gift/list/", extra)
    if not r.get("ok"):
        return r
    d = r.get("data") or {}
    pages = d.get("pages") or []
    gifts = []
    for p in pages:
        for g in (p.get("gifts") or []):
            gifts.append({
                "id": g.get("id"),
                "name": g.get("name"),
                "describe": g.get("describe"),
                "diamond_count": g.get("diamond_count"),
                "combo": g.get("combo"),
                "trigger_words": g.get("trigger_words"),
                "duration": g.get("duration"),
                "gift_scene": g.get("gift_scene"),
                "page_type": p.get("page_type"),
                "page_name": p.get("page_name"),
                "icon": (((g.get("icon") or {}).get("url_list")) or [None])[0],
            })
    r["gift_count"] = len(gifts)
    r["pages"] = [{"page_type": p.get("page_type"), "page_name": p.get("page_name"),
                   "count": len(p.get("gifts") or []), "display": p.get("display")}
                  for p in pages]
    r["gifts"] = gifts
    priced = sorted([g for g in gifts
                     if isinstance(g.get("diamond_count"), int) and g["diamond_count"] > 0],
                    key=lambda x: -x["diamond_count"])
    r["top_priced"] = priced[:20]
    tmap: Dict[str, str] = {}
    for g in gifts:
        tw = g.get("trigger_words")
        if isinstance(tw, str) and tw:
            tmap[tw] = g.get("name")
        elif isinstance(tw, list):
            for t in tw:
                if isinstance(t, str) and t:
                    tmap.setdefault(t, g.get("name"))
    r["trigger_word_map"] = tmap
    gi = d.get("gifts_info") or {}
    r["gift_groups"] = gi.get("gift_group_infos") or []
    r.pop("data", None)
    return r


def paygrade_seats(client, acct, room_id: str,
                   seats_type: str = "2") -> Dict[str, Any]:
    """付费贡献榜席位 (实测 21 KB, stalls[])。"""
    r = _fetch_pc(client, acct, "/webcast/ranklist/paygrade_seats/",
                  {"room_id": room_id, "seats_type": seats_type})
    if not r.get("ok"):
        return r
    d = r.get("data") or {}
    stalls = d.get("stalls") or []
    r["seat_count"] = len(stalls)
    r["seats"] = [{
        "index": s.get("index"),
        "stall_desc": s.get("stall_desc"),
        "user_id": (s.get("stall_audience") or {}).get("user_id")
                   or s.get("user_id"),
        "nickname": (s.get("stall_audience") or {}).get("nickname")
                    or s.get("nickname"),
        "score": s.get("score"),
        "gift_count": s.get("gift_count"),
    } for s in stalls]
    r.pop("data", None)
    return r


def interaction_info(client, acct, room_id: str,
                     scene: str = "10") -> Dict[str, Any]:
    """直播间互动配置 (实测 5.5 KB, 含点赞图标与互动玩法开关)。"""
    r = _fetch_pc(client, acct, "/webcast/room/interaction/info/",
                  {"room_id": room_id, "scene": scene})
    if not r.get("ok"):
        return r
    d = r.get("data") or {}
    r["keys"] = sorted(d.keys())
    r["like_icon"] = [((i.get("url_list")) or [None])[0]
                      for i in (((d.get("like_icon_info") or {}).get("icons")) or [])]
    r.pop("data", None)
    return r


# ---------------------------------------------------------------- 官方榜探测
#
# 「官方全站榜」此前 0 代码。这里不给猜测结果 —— 对一组候选 ranklist 路径
# 各打一次真实请求，把「哪条通、哪条 4xx/风控」如实报给前端。
# 已知可用的 /webcast/ranklist/audience/ 需要 room_id+anchor_id（走 rank_room）。

RANK_PROBE_TARGETS = [
    {"path": "/webcast/ranklist/room/", "extra": {}},
    {"path": "/webcast/ranklist/hour/", "extra": {}},
    {"path": "/webcast/ranklist/live/", "extra": {}},
    {"path": "/webcast/ranklist/ranklist/", "extra": {}},
    {"path": "/webcast/ranklist/contribution/", "extra": {}},
    {"path": "/webcast/ranklist/global/", "extra": {}},
]


def probe_rank_endpoints(client, acct, room_id: str = "",
                         anchor_id: str = "") -> Dict[str, Any]:
    """逐条探测候选官方榜路径，返回可通/不可通清单。只读，无写操作。"""
    out = []
    for t in RANK_PROBE_TARGETS:
        extra = dict(t["extra"])
        if room_id:
            extra["room_id"] = room_id
        if anchor_id:
            extra["anchor_id"] = anchor_id
        try:
            r = _fetch_pc(client, acct, t["path"], extra)
        except Exception as e:                              # noqa: BLE001
            r = {"ok": False, "path": t["path"],
                 "error": "%s: %s" % (type(e).__name__, e)}
        out.append({
            "path": t["path"],
            "ok": bool(r.get("ok")),
            "http": r.get("http"),
            "status_code": r.get("status_code"),
            "bytes": r.get("bytes"),
            "verdict": r.get("verdict") or r.get("error") or None,
            "data_keys": sorted((r.get("data") or {}).keys())[:12]
            if isinstance(r.get("data"), dict) else None,
        })
    usable = [x for x in out if x["ok"] and x["data_keys"]]
    return {"probed": len(out), "usable": len(usable),
            "results": out,
            "summary": ("可用: %s" % ", ".join(x["path"] for x in usable))
            if usable else "没有直接可用的全站榜路径 —— 榜单大概率需要 room_id/anchor_id"}


# ---------------------------------------------------------------------------
# 小黄车 (直播电商): 商品列表 + 商品详情
#
# 端点不是猜的, 是从官方 web 包里读出来的
# (``_work/im_capture/im_proto_bundle.js`` 模块 35040 / 9090):
#
#   列表  POST /live/promotions/page/           (live.douyin.com BFF)
#         query: room_id / author_id / offset / limit (+ 最小公共参数)
#         返回 101 个商品 (total), 字段 product_id / promotion_id / title /
#         cover / detail_url / stock_num / min_price ...
#   详情  POST /aweme/v2/shop/promotion/pack/detail/   (www.douyin.com)
#         query: is_h5=1 & origin_type=638301
#         body : **form-urlencoded** (不是 JSON 字符串!)
#                is_h5=1 & bff_type=2 & origin_type=638301 & promotion_id=<id>
#         返回 detail_info: 48 张详情图 + product_format(品牌/备案号/功效…)
#
# 两个"坑"都是实测出来的, 写在这里避免重走:
#   1. 列表端点 **不能带 a_bogus** —— 带上 (无论 16 字符 X-Bogus 还是
#      192 字符真 a_bogus) 服务端都回 200 + **0 字节**; 不带反而回 7 KB
#      gzip 的 JSON。不带签名的对照组还会回 ``10001010A 当前环境存在风险``,
#      说明路由存在、风控只看"有没有签名/签名是否匹配"。
#   2. 详情端点 body 必须是 **urlencode**, 传 JSON 字符串会回
#      ``14001006 参数不合法``。
#
# 拿不到的东西也写清楚: ``/ecom/product/detail/saas/pc/`` (带价格/库存的
# 商城详情) 对当前账号恒回 200 + 0 字节; ``/aweme/v1/web/ecom/product/sku/
# list/`` 回 403 (Argus 拦)。列表自身下发的 ``min_price`` 恒为 -1、
# ``stock_num`` 恒为 0, 但 ``in_stock`` / ``can_sold`` 可用。
#
# 价格兜底 (2026-10-20 实测): SEO 商品卡的
# ``GET /aweme/v1/web/seo/ecom/detail/related_video`` 不需要签名, 单个
# product_id 即可返回真实 ``price`` (分) / sales / 商品名。它是公开商品价,
# 可能与直播间专享价略有差异; 拿不到价格时保留 —, 不让列表整体失败。
# ---------------------------------------------------------------------------

BFF_COMMON = {
    "device_platform": "webapp",
    "aid": "6383",
    "channel": "channel_pc_web",
    "version_code": "320100",
    "version_name": "32.1.0",
}

# 直播间商品详情的 origin_type (由列表项 detail_url 里的 origin_type 实测得出)
LIVE_ORIGIN_TYPE = "638301"


def _fetch_bff(client, acct, host: str, path: str, extra: Dict[str, Any],
               body: bytes = b"{}", method: str = "POST",
               ctype: str = "application/x-www-form-urlencoded; charset=UTF-8",
               timeout: int = 30) -> Dict[str, Any]:
    """live.douyin.com / www.douyin.com 的 BFF 端点 (实测**不需要 a_bogus**)。

    与 :func:`_fetch_pc` 的区别:
      * 参数集是最小公共参数 (BFF 对多余参数敏感, 带全量 webcast 参数会被
        静默丢弃/回空);
      * 响应是 **gzip**, 必须解压后才能 json.loads;
      * 不注入 a_bogus (实测注入反而 200+0B)。
    """
    import gzip
    import urllib.error
    import urllib.parse
    import urllib.request
    import ssl

    sm = acct.sign_material
    q = dict(BFF_COMMON)
    q["webid"] = sm.get("webid") or ""
    q["uifid"] = sm.get("uifid") or ""
    q.update({k: v for k, v in extra.items() if v is not None})
    qs = urllib.parse.urlencode(q)
    url = "https://%s%s?%s" % (host, path, qs)
    ck = "; ".join("%s=%s" % (k, v) for k, v in acct.cookies.items())
    h = dict(WEB_HEADERS)
    h.update({"Referer": "https://%s/" % host, "Origin": "https://%s" % host,
              "Cookie": ck, "Accept-Encoding": "gzip",
              "x-tt-passport-csrf-token":
                  acct.cookies.get("passport_csrf_token", "")})
    if method == "POST":
        h["Content-Type"] = ctype
        rq = urllib.request.Request(url, data=body, headers=h, method="POST")
    else:
        rq = urllib.request.Request(url, headers=h, method="GET")
    try:
        with _opener_for_account(acct).open(rq, timeout=timeout) as resp:
            raw, http, enc = resp.read(), resp.status, resp.headers.get(
                "Content-Encoding")
    except urllib.error.HTTPError as e:
        raw, http, enc = e.read(), e.code, e.headers.get("Content-Encoding")
    except Exception as e:                                   # noqa: BLE001
        return {"ok": False, "host": host, "path": path, "verdict": "exception",
                "error": "%s: %s" % (type(e).__name__, str(e)[:160])}
    if raw[:2] == b"\x1f\x8b" or "gzip" in (enc or ""):
        try:
            raw = gzip.decompress(raw)
        except Exception:
            pass
    if not raw:
        return {"ok": False, "host": host, "path": path, "http": http,
                "bytes": 0, "verdict": "empty_body"}
    try:
        obj = json.loads(raw.decode("utf-8", "replace"))
    except Exception:
        return {"ok": False, "host": host, "path": path, "http": http,
                "bytes": len(raw), "verdict": "non_json"}
    # 抖音 BFF 有两种错误信封:
    #   1) 老式 ``{"status_code": 10011, "data": ...}`` —— status_code 非 0 即失败;
    #   2) 新式 ``{"code": "10001010A", "data": null, "msg": "用户未登录..."}`` ——
    #      **没有 status_code 字段**。旧实现只看 status_code, 于是把第 2 种
    #      (账号未登录 / 风控) 判成 ok=True, 上层拿到 data=None 后静默显示空列表,
    #      用户只看到"待验证/没商品", 看不到真正原因。
    sc = obj.get("status_code")
    code = obj.get("code") if sc is None or sc == 0 else None
    ok = sc in (0, None)
    if ok and code is not None:
        ok = str(code).strip() in ("", "0")
    return {"ok": ok, "host": host, "path": path, "http": http,
            "bytes": len(raw), "status_code": sc, "code": code,
            "msg": str(obj.get("msg") or obj.get("message") or ""),
            "verdict": None if ok else (
                "status_%s" % sc if sc not in (0, None) else "code_%s" % code),
            "data": obj.get("data") if "data" in obj else obj,
            "raw_keys": sorted(obj.keys())[:24]}


_PRICE_CACHE: Dict[str, Tuple[float, Dict[str, Any]]] = {}
_PRICE_CACHE_LOCK = threading.Lock()
_PRICE_TTL_OK = 600.0
_PRICE_TTL_FAIL = 60.0


def _format_price(cents: Any) -> Optional[str]:
    try:
        n = int(cents)
    except (TypeError, ValueError):
        return None
    if n < 0:
        return None
    return "¥%.2f" % (n / 100.0)


def product_price(client, acct, product_id: str,
                  timeout: int = 10) -> Dict[str, Any]:
    """公开商品卡价格 (分)。

    端点 ``GET www.douyin.com/aweme/v1/web/seo/ecom/detail/related_video``,
    不需要 a_bogus。返回 ``{ok, product_id, price, price_str, sales,
    name, product_url, source}``。价格是公开商品价, 不保证等于直播间
    专享价; 调用方应允许它失败而不影响商品列表。
    """
    pid = str(product_id or "").strip()
    if not pid:
        return {"ok": False, "product_id": pid, "verdict": "no_product_id"}
    now = time.time()
    with _PRICE_CACHE_LOCK:
        hit = _PRICE_CACHE.get(pid)
        if hit and now < hit[0]:
            return dict(hit[1])
    try:
        r = _fetch_bff(client, acct, "www.douyin.com",
                       "/aweme/v1/web/seo/ecom/detail/related_video",
                       {"product_id": pid, "item_id": pid,
                        "need_product_card": "1"},
                       method="GET", timeout=timeout)
        if not r.get("ok"):
            out = {"ok": False, "product_id": pid,
                   "http": r.get("http"), "bytes": r.get("bytes"),
                   "verdict": r.get("verdict") or "price_unavailable"}
        else:
            body = r.get("data") or {}
            card = body.get("product_card") or {}
            price = card.get("price")
            out = {
                "ok": isinstance(price, int) and price >= 0,
                "product_id": pid,
                "price": price if isinstance(price, int) and price >= 0 else None,
                "price_str": _format_price(price),
                "sales": card.get("sales"),
                "name": card.get("name"),
                "product_url": card.get("product_url"),
                "source": "seo_related_video",
                "verdict": None if isinstance(price, int) and price >= 0
                else "no_price_in_card",
            }
    except Exception as e:                                    # noqa: BLE001
        out = {"ok": False, "product_id": pid, "verdict": "exception",
               "error": "%s: %s" % (type(e).__name__, e)}
    ttl = _PRICE_TTL_OK if out.get("ok") else _PRICE_TTL_FAIL
    with _PRICE_CACHE_LOCK:
        _PRICE_CACHE[pid] = (now + ttl, out)
    return dict(out)


def _stock_state(it: Dict[str, Any]) -> str:
    """把列表里的库存字段归一成 UI 可本地化的状态。"""
    if it.get("can_sold") is False:
        return "stopped"
    if it.get("in_stock") is False:
        return "out_of_stock"
    try:
        n = int(it.get("stock_num") or 0)
    except (TypeError, ValueError):
        n = 0
    if n > 0 or it.get("in_stock") is True:
        return "in_stock"
    return "unknown"


def _enrich_prices(client, acct, products: List[Dict[str, Any]],
                   workers: int = 4) -> int:
    """并发补价格; 任一商品失败都不影响整页列表。"""
    todo = [p for p in products if p.get("product_id") and not p.get("price_source")]
    if not todo:
        return 0

    def work(p: Dict[str, Any]) -> Tuple[Dict[str, Any], Dict[str, Any]]:
        try:
            return p, product_price(client, acct, p["product_id"])
        except Exception as e:                                # noqa: BLE001
            return p, {"ok": False, "verdict": "exception",
                       "error": "%s: %s" % (type(e).__name__, e)}

    n = 0
    with ThreadPoolExecutor(max_workers=max(1, min(workers, len(todo)))) as ex:
        for p, price in ex.map(work, todo):
            if not price.get("ok"):
                continue
            p["price"] = price.get("price")
            p["price_str"] = price.get("price_str")
            p["price_source"] = price.get("source")
            if price.get("sales") is not None:
                p["sales"] = price.get("sales")
            if not (isinstance(p.get("min_price"), int) and p["min_price"] >= 0):
                p["min_price"] = price.get("price")
            n += 1
    return n


def _bff_login_hint(r: Dict[str, Any]) -> str:
    """BFF 未登录/风控错误的可执行提示 (只做翻译, 不改上游原始字段)。"""
    code = str(r.get("code") or "")
    msg = str(r.get("msg") or "")
    if code == "10001010A" or "未登录" in msg:
        return ("账号网页登录态已失效（%s%s）。请到「账号」页重新扫码登录；"
                "小黄车/关注列表/私信/我的内容等依赖登录的能力会全部失败。"
                % (code or "code", (" " + msg) if msg else ""))
    if "风险" in msg:
        return ("请求被风控拦截（%s）。可稍后重试或换登录态正常的账号。"
                % (code or msg))
    return ""


def cart_list(client, acct, room_id: str,
              author_id: Optional[str] = None,
              offset: int = 0, limit: int = 20,
              with_price: bool = True) -> Dict[str, Any]:
    """小黄车商品列表 (实测 101 个商品 / 每页 20)。

    :param author_id: 主播 uid。留空时自动用 ``room_info`` 的
        ``owner_user_id`` 补全 —— 该参数**必需**, 传错会得到 total=None/0 条。

    返回 ``{ok, total, next_offset, count, products[], shop{...}, verdict}``。
    每个商品保留: index / product_id / promotion_id / title / cover /
    min_price / max_price / price / price_str / price_source / stock_num /
    stock_state / in_stock / can_sold / detail_url / shop_id / price_header。

    ⚠ 价格与库存: 服务端在本账号下发的 ``min_price`` 恒为 -1、
    ``stock_num`` 恒为 0、``has_price_module=false``, 这不是解析错误。
    ``with_price=True`` 时用 SEO 商品卡补公开价; 库存只能用
    ``in_stock`` / ``can_sold`` 归一成 ``stock_state``。
    """
    def _clean_uid(v) -> str:
        s = str(v or "").strip()
        return "" if s in ("", "0", "None") else s

    if not author_id:
        info = room_info(client, acct, room_id)
        d = info.get("data") or {}
        owner = d.get("owner") or {}
        author_id = (_clean_uid(d.get("owner_user_id"))
                     or _clean_uid(owner.get("id"))
                     or _clean_uid(owner.get("id_str"))
                     or _clean_uid(owner.get("uid")))
        if not author_id:
            # room_info 对未开播/已下播的直播间只返回极简结构（无 owner），
            # 这不是解析失败，报"拿不到 owner_user_id"会让人误以为代码坏了。
            msg = d.get("message") or d.get("prompts") or ""
            offline = (not d) or (d.get("status") is not None and int(d.get("status") or 0) != 2) or bool(msg)
            return {"ok": False, "room_id": room_id, "verdict": "no_author_id",
                    "error": ("该直播间当前未开播或已下播，无法抓取小黄车"
                              + ("（抖音返回：%s）" % msg if msg else "")),
                    "diagnosis": {
                        "room_status": d.get("status"),
                        "data_empty": not d,
                        "owner_present": bool(owner),
                        "owner_keys": sorted(owner.keys())[:20],
                        "sample_keys": sorted(d.keys())[:40],
                        "upstream_message": msg,
                        "offline": bool(offline),
                        "hint": "data_empty=True 或 status!=2 多为该直播间未开播/已下播；owner_present=True 但 keys 里没有 id/uid 则是抖音字段改名，需更新解析"}}
    r = _fetch_bff(client, acct, "live.douyin.com", "/live/promotions/page/",
                   {"room_id": room_id, "author_id": author_id,
                    "offset": offset, "limit": limit})
    if not r.get("ok"):
        return {"ok": False, "room_id": room_id, "author_id": author_id,
                "http": r.get("http"), "bytes": r.get("bytes"),
                "code": r.get("code"), "status_code": r.get("status_code"),
                "verdict": r.get("verdict"),
                "error": r.get("msg")
                or "小黄车列表请求失败 (%s)" % (r.get("verdict") or "unknown"),
                "hint": _bff_login_hint(r)}
    body = r.get("data") or {}
    promos = body.get("promotions") or []
    products = [{
        "index": it.get("index"),
        "product_id": str(it.get("product_id") or ""),
        "promotion_id": str(it.get("promotion_id") or ""),
        "title": it.get("elastic_title") or it.get("title") or "",
        "cover": it.get("cover"),
        "min_price": it.get("min_price"),
        "max_price": it.get("max_price"),
        "price": None,
        "price_str": None,
        "price_source": None,
        "price_header": it.get("price_header"),
        "has_price_module": it.get("has_price_module"),
        "stock_num": it.get("stock_num"),
        "stock_state": _stock_state(it),
        "in_stock": it.get("in_stock"),
        "can_sold": it.get("can_sold"),
        "shop_id": it.get("shop_id"),
        "detail_url": it.get("detail_url"),
    } for it in promos]
    for p in products:
        if isinstance(p.get("min_price"), int) and p["min_price"] >= 0:
            p["price"] = p["min_price"]
            p["price_str"] = _format_price(p["min_price"])
            p["price_source"] = "live_list"
    enriched = _enrich_prices(client, acct, products) if with_price else 0
    header = body.get("page_header") or {}
    shop = header.get("author_shop_info") or {}
    return {"ok": True, "room_id": room_id, "author_id": author_id,
            "total": body.get("total"), "next_offset": body.get("next_offset"),
            "count": len(products), "products": products,
            "price_enriched": enriched,
            "shop": {"shop_id": shop.get("shop_id"), "name": shop.get("name"),
                     "reputation": (shop.get("reputation") or {}).get("score")},
            "price_note": ("列表 min_price/stock_num 服务端下发 -1/0; "
                           "price 为 SEO 公开商品价 (参考价), stock_state "
                           "由 in_stock/can_sold 归一, 均非解析错误"),
            "log_id": body.get("log_id")}


def product_detail(client, acct, room_id: str, product_id: str,
                   promotion_id: Optional[str] = None,
                   origin_type: str = LIVE_ORIGIN_TYPE) -> Dict[str, Any]:
    """直播间商品详情 (实测 45 KB: 48 张详情图 + 商品属性表)。

    端点 ``/aweme/v2/shop/promotion/pack/detail/`` (www.douyin.com),
    body 必须 **urlencode**; 传 JSON 字符串会得到
    ``14001006 参数不合法`` (实测)。

    :param promotion_id: 留空时用 ``product_id`` —— 实测直播间商品的
        ``product_id`` 与 ``promotion_id`` 是同一个 19 位数字。
    """
    promo = str(promotion_id or product_id or "")
    if not promo:
        return {"ok": False, "verdict": "no_promotion_id"}
    form = urllib_parse_urlencode({
        "is_h5": 1, "bff_type": 2, "origin_type": int(origin_type),
        "promotion_id": promo,
    })
    r = _fetch_bff(client, acct, "www.douyin.com",
                   "/aweme/v2/shop/promotion/pack/detail/",
                   {"is_h5": "1", "origin_type": origin_type}, body=form)
    if not r.get("ok"):
        return {"ok": False, "product_id": product_id, "promotion_id": promo,
                "http": r.get("http"), "bytes": r.get("bytes"),
                "code": r.get("code"), "status_code": r.get("status_code"),
                "verdict": r.get("verdict"),
                "error": r.get("msg")
                or "商品详情请求失败 (%s)" % (r.get("verdict") or "unknown"),
                "hint": _bff_login_hint(r)}
    body = r.get("data") or {}
    info = body.get("detail_info") or {}
    imgs = [((im.get("url_list") or [None])[0])
            for im in (info.get("detail_imgs") or []) if isinstance(im, dict)]
    attrs: List[Dict[str, Any]] = []
    for grp in (info.get("product_format") or []):
        for f in (grp.get("format") or []):
            vals = [m.get("desc") for m in (f.get("message") or [])
                    if isinstance(m, dict)]
            attrs.append({"name": f.get("name"), "value": "、".join(
                [v for v in vals if v])})
    return {
        "ok": True, "room_id": room_id, "product_id": product_id,
        "promotion_id": promo, "origin_type": origin_type,
        "image_count": len(imgs), "images": imgs[:60],
        "attributes": attrs[:40], "attribute_count": len(attrs),
        "jump_url": info.get("jump_url"),
        "log_id": (body.get("log_id") or (body.get("log_pb") or {}).get("impr_id")),
        "title": None, "price": None, "stock": None,
        "missing_note": ("该端点只下发图文详情与属性; 价格由 cart_list 的 "
                         "SEO 公开商品卡补全 (参考价), 库存只有 "
                         "in_stock/can_sold 状态, 没有具体库存数"),
    }


def urllib_parse_urlencode(d: Dict[str, Any]) -> bytes:
    """urlencode -> bytes (商品详情 body 必须是 urlencoded)。"""
    import urllib.parse
    return urllib.parse.urlencode(d).encode()


# ---------------------------------------------------------------------------
# 直播间分享
#
# 实测 (2026-10-19, room_id=7698123265408666418):
#   room_info.data.share_url                 = ""   (空串)
#   room_info.data.anchor_share_text         = ""
#   room_info.data.user_share_text           = ""
#   room_info.data.owner.share_qrcode_uri    = ""
#   → room 级 4 个分享字段**全部为空**, 与能力页的结论一致。
#
#   /webcast/room/share/          真实存在, 但任何参数组合都回
#                                 status_code=10011 "Request params error"
#   /webcast/subscribe/subscribe_card_gen_share_url/  sc=0 但只回
#                                 {index_id_str:"", privilege_num:0} (粉丝团卡片)
#
# 因此 share_url 只能由 ``owner.web_rid`` 推导 —— 这不是编造:
# 抖音直播间的规范分享地址就是 ``https://live.douyin.com/<web_rid>``,
# 而 web_rid 是 room_info 里真实下发的 (实测 36430498450)。
# ---------------------------------------------------------------------------

SHARE_ROOM_PATH = "/webcast/room/share/"


def share_info(client, acct, room_id: str) -> Dict[str, Any]:
    """直播间分享信息。

    返回 ``{share_url, share_text, qr_url, source, ok, verdict}``。

    * ``share_url``: room_info 的 ``share_url`` 优先; 为空时用
      ``https://live.douyin.com/<owner.web_rid>`` 推导 (source=derived:web_rid);
    * ``share_text`` / ``qr_url``: 只回服务端真实下发的值, 拿不到就是空串,
      **不拼文案**;
    * ``verdict`` 写明每一步的真实返回, 便于 UI 直接展示卡点。
    """
    info = room_info(client, acct, room_id)
    if not info.get("ok"):
        return {"ok": False, "room_id": room_id, "share_url": "",
                "share_text": "", "qr_url": "", "source": "none",
                "verdict": "room_info 失败: %s" % (info.get("verdict")
                                                   or info.get("error"))}
    d = info.get("data") or {}
    owner = d.get("owner") or {}
    raw_url = str(d.get("share_url") or "")
    raw_text = str(d.get("anchor_share_text") or "")
    raw_user_text = str(d.get("user_share_text") or "")
    raw_qr = str(owner.get("share_qrcode_uri") or "")
    web_rid = str(owner.get("web_rid") or "")

    share_url, source = raw_url, "room_info.share_url"
    if not share_url and web_rid:
        share_url = "https://live.douyin.com/%s" % web_rid
        source = "derived:owner.web_rid"

    # /webcast/room/share/ 也打一次, 把真实返回写进 verdict (不静默吞掉)
    probe_note = ""
    try:
        pr = _fetch_pc(client, acct, SHARE_ROOM_PATH,
                       {"room_id": room_id,
                        "anchor_id": str(d.get("owner_user_id") or "")})
        probe_note = ("; %s -> status_code=%s %s" % (
            SHARE_ROOM_PATH, pr.get("status_code"),
            ((pr.get("data") or {}).get("message")
             if isinstance(pr.get("data"), dict) else "")))
    except Exception as e:                                   # noqa: BLE001
        probe_note = "; %s -> %s" % (SHARE_ROOM_PATH, str(e)[:80])

    empty_fields = [k for k, v in (
        ("share_url", raw_url), ("anchor_share_text", raw_text),
        ("user_share_text", raw_user_text),
        ("owner.share_qrcode_uri", raw_qr)) if not v]
    verdict = ("room_info 分享字段全为空: %s%s" % (
        ",".join(empty_fields), probe_note)) if empty_fields else \
        ("room_info 下发分享字段: 非空 %s" % ",".join(
            k for k in ("share_url", "anchor_share_text", "user_share_text",
                        "owner.share_qrcode_uri") if k not in empty_fields))
    if source.startswith("derived"):
        verdict += "; share_url 由 owner.web_rid=%s 推导" % web_rid
    return {"ok": bool(share_url), "room_id": room_id,
            "share_url": share_url,
            "share_text": raw_text or raw_user_text,
            "qr_url": raw_qr, "web_rid": web_rid,
            "source": source, "verdict": verdict,
            "empty_fields": empty_fields,
            "raw": {"share_url": raw_url, "anchor_share_text": raw_text,
                    "user_share_text": raw_user_text,
                    "owner.share_qrcode_uri": raw_qr}}


# ---------------------------------------------------------------------------
# 直播引擎核心规则 (R1 自动私信 / R5 礼物流水 / R7 房管阵容 / R9 福袋自动化)
#
# 本节只放「判定与模板渲染的纯函数 + 配置默认值」—— 不发请求、不落库。
# 网络调用 / 定时循环 / HTTP handler 都在 console/api.py 的
# "live-engine extensions" 区。所有判定只核对已实测字段:
#   * check_user_right 的 lottery_info / user_condition (live.lottery_rights,
#     实测字段清单见上方 L584 docstring);
#   * room_info(info_by_scene) 的 owner / owner_user_id / admin_user_ids
#     ("_slim_room" 已消费 admin_user_ids, 见 api.py)。
#   * 未知字段一律进 gathers/evidence, 不臆造语义。
# ---------------------------------------------------------------------------
AUTO_DM_DEFAULTS: Dict[str, Any] = {
    # 2026-10-21 F2: 真发类默认 ON (本机部署定位); 面板开关可随时回关。
    "enabled": True,
    "threshold": 3,            # 触发阈值: 窗口内真实发言条数 (排除福袋口令)
    "window_minutes": 30,      # 发言统计窗口
    "template": "Hi {nickname}, 在 {room} 看到你聊「{text}」, 方便私信确认下需求吗",
    "max_chars": 500,          # 渲染后文本长度上限
    "max_per_hour": 6,         # 引擎整点真实发送上限 (跨房间共享)
    "room_scope": "all",       # all = 所有人过阈值就触发; 预留 per-room 白名单
}

LOTTERY_DEFAULTS: Dict[str, Any] = {
    # 2026-10-21 F2: 真发类默认 ON (本机部署定位); 面板开关可随时回关。
    # 注意: 真参与仍需 security.allow_write=True (api.py evaluate 闸门)。
    "enabled": True,
    "interval_s": 60.0,        # 福袋资格轮询间隔
    "monitor_grace_s": 420.0,  # draw_time 之后继续盯这么久才算开奖结束
}

GIFTS_DEFAULTS: Dict[str, Any] = {"enabled": True}

ENGINE_DEFAULTS: Dict[str, Any] = {
    "interval_s": 10.0,        # 引擎心跳
    "gift_ingest_max_rows": 400,
    "moderators_refresh_s": 300.0,
}

_DEFAULT_DIR: Dict[str, Dict[str, Any]] = {
    "autodm": AUTO_DM_DEFAULTS,
    "lottery": LOTTERY_DEFAULTS,
    "gifts": GIFTS_DEFAULTS,
    "engine": ENGINE_DEFAULTS,
}


def live_cfg(settings_get: Any, group: str) -> Dict[str, Any]:
    """读取 live.<group>.* 设置: 默认值 <- settings 覆盖。

    settings_get(path, default) 支持 console.settings.Settings.get;
    测试里传 lambda。未配置的键回落到上面 <>_DEFAULTS。
    """
    out = dict(_DEFAULT_DIR.get(group, {}))
    for k in out:
        try:
            v = settings_get("live.%s.%s" % (group, k), None)
        except Exception:
            v = None
        if v is not None:
            out[k] = v
    return out


def render_auto_dm_text(template: Any, nickname: Any, room: Any, text: Any,
                        max_chars: int = 500) -> str:
    """填模板。{nickname}/{room}/{text} 三个占位符; 其它大括号原样保留
    (绝不走 str.format —— 用户模板里出现 JSON 是合法输入)。"""
    out = str(template or "")
    for ph, val in (("{nickname}", nickname), ("{room}", room), ("{text}", text)):
        out = out.replace(ph, str(val if val is not None else ""))
    return out[:max(1, int(max_chars or 500))]


def hot_speaker_rows(store: Any, room_id: str, minutes: int = 30,
                     limit: int = 50, account_id: str = "") -> List[Dict[str, Any]]:
    """danmaku 表的高频发言聚合 —— 口径与 analytics.top_speakers 一致:
    只算真实发言 (is_lottery=0), 只收纯数字且非 111111 的 uid, 账号隔离。"""
    since = time.time() - max(1, int(minutes)) * 60
    where = "room_id=? AND ts>=?"
    args: List[Any] = [str(room_id), since]
    if account_id:
        where += " AND account_id=?"
        args.append(str(account_id))
    rows = store.query(
        "SELECT t.user_id, MAX(t.nickname) nickname, COUNT(*) cnt,"
        " SUM(CASE WHEN COALESCE(t.is_lottery,0)=1 THEN 1 ELSE 0 END) lottery_c,"
        " SUM(CASE WHEN COALESCE(t.is_lottery,0)=0 THEN 1 ELSE 0 END) speech,"
        " MAX(t.ts) last_ts,"
        " (SELECT x.content FROM danmaku x WHERE x.room_id=t.room_id"
        "   AND x.user_id=t.user_id AND COALESCE(x.is_lottery,0)=0"
        "   AND x.ts>=? ORDER BY x.ts DESC LIMIT 1) content"
        " FROM danmaku t WHERE t.room_id=? AND t.ts>=?" +
        (" AND t.account_id=?" if account_id else "") +
        " AND COALESCE(t.user_id,'')<>''"
        " AND t.user_id NOT GLOB '*[^0-9]*' AND t.user_id<>'111111'"
        " GROUP BY t.user_id"
        " HAVING SUM(CASE WHEN COALESCE(t.is_lottery,0)=0 THEN 1 ELSE 0 END)>0"
        " ORDER BY speech DESC, last_ts DESC LIMIT ?",
        tuple([since, str(room_id), since]
              + ([str(account_id)] if account_id else [])
              + [max(1, int(limit))]))
    return [dict(r) for r in rows]


def auto_dm_decide(rows: List[Dict[str, Any]], *, cfg: Dict[str, Any],
                   room_id: str = "", anchor_id: str = "",
                   anchor_name: str = "",
                   moderators: Optional[Dict[str, str]] = None,
                   actioned: Optional[set] = None,
                   sent_last_hour: int = 0) -> List[Dict[str, Any]]:
    """R1 决策: 把达到阈值的发言用户转成「将发 / 跳过」决策列表。

    只返回 **达到阈值** 的候选 (未达阈值不算决策, 避免审计噪声)。
    跳过判定优先级 (同时命中取最先):
        is_anchor > anchor_nickname > moderator > already_sent >
        rate_limited > would_send

    anchor_id 只覆盖 room_info 身份空间; 直播间 WS 弹幕的 user_id 是
    **web uid 空间** (console/chat.py User f38/f2), 两者无本地映射 ——
    实测 (2026-10, 房间 7698918714862734130) 主播以弹幕身份发言时
    uid=610521233 与 anchor 95715658015 对不上, 会穿过 is_anchor 成为
    would_send 候选。anchor_name (取自 room_info.owner.nickname, 与
    弹幕 nickname 同属显示名空间, 可比) 作第二道保守护栏:
    昵称精确匹配即跳过。极端同名观众会被误伤 (宁可少发)。
    本函数绝不发送, 也不产生网络调用 —— 真发送由编排层 (api.py) 负责。
    """
    threshold = max(1, int(cfg.get("threshold") or 3))
    template = cfg.get("template") or AUTO_DM_DEFAULTS["template"]
    max_chars = int(cfg.get("max_chars") or 500)
    mod_map = moderators or {}
    act = actioned or set()
    quota_used = int(sent_last_hour or 0)
    quota_max = max(0, int(cfg.get("max_per_hour") or 0))
    a_name = str(anchor_name or "").strip()
    out: List[Dict[str, Any]] = []
    ordered = sorted(rows, key=lambda r: (-(int(r.get("speech") or 0)),
                                          -(float(r.get("last_ts") or 0))))
    for r in ordered:
        speech = int(r.get("speech") or 0)
        if speech < threshold:
            break                     # rows 已按 speech 降序
        uid = str(r.get("user_id") or "")
        item = {"user_id": uid, "nickname": r.get("nickname"),
                "speech_count": speech, "threshold": threshold}
        if anchor_id and uid == str(anchor_id):
            item.update(decision="skipped", reason="is_anchor")
        elif a_name and str(r.get("nickname") or "").strip() == a_name:
            item.update(decision="skipped", reason="anchor_nickname")
        elif uid in mod_map:
            item.update(decision="skipped", reason="moderator")
        elif uid in act:
            item.update(decision="skipped", reason="already_sent")
        elif quota_max and quota_used >= quota_max:
            item.update(decision="skipped", reason="rate_limited")
        else:
            quota_used += 1
            item.update(
                decision="would_send",
                reason="threshold_met:%d" % threshold,
                text=render_auto_dm_text(
                    template, item.get("nickname"), room_id,
                    (r.get("content") or "").strip() if "content" in r else ""))
        out.append(item)
    return out


def moderator_rows_from_roominfo(d: Dict[str, Any]) -> List[Dict[str, Any]]:
    """R7: room_info(info_by_scene) 实测身份字段 -> live_moderators 行。

    已知真实字段 (api.py _slim_room 已消费):
        data.owner_user_id / data.owner.id   -> anchor
        data.admin_user_ids                  -> moderator (实测下发, 个别房间可能为空)
        data.fans_group_admin_user_ids       -> moderator (word 层, 留证据)
    只在下发非空时写行; 全空则返回 anchor 一行 (owner 一定有, 主播即房间 owner),
    其余空缺由调用方走 collector.anchor_id 推断层兜底。
    """
    d = d or {}
    rows: List[Dict[str, Any]] = []
    owner = d.get("owner") or {}
    anchor_uid = str(d.get("owner_user_id") or (owner.get("id_str")
                    or owner.get("id") or "") or "")
    if anchor_uid:
        rows.append({"user_id": anchor_uid, "role": "anchor",
                     "nickname": owner.get("nickname"),
                     "source": "room_info.owner_user_id", "inferred": 0,
                     "evidence": {"field": "owner_user_id",
                                  "owner.id_str": str(owner.get("id_str") or "")}})
    for key in ("admin_user_ids", "fans_group_admin_user_ids"):
        vals = d.get(key) or []
        if isinstance(vals, (str, int)):
            vals = [vals]
        for v in vals:
            s = str(v or "").strip()
            if not s or s in ("0", "111111"):
                continue
            rows.append({"user_id": s, "role": "moderator",
                         "source": "room_info.%s" % key, "inferred": 0,
                         "evidence": {"field": key}})
    return rows


def gift_rows_from_chat(rows: List[Dict[str, Any]],
                        catalog: Optional[Dict[str, Any]],
                        room_id: str, account_id: str = ""
                        ) -> List[Dict[str, Any]]:
    """R5: 弹幕行 (WS 通道带 uid 的) -> live_gifts 流水行。

    口径与 collector._persist_chat 一致: 只认 gift_catalog.trigger_word_map
    里有的元素; 普通表情不进礼物表。is_lottery=1 (福袋口令行) 直接跳过。
    低置信 uid (非纯数字 / 111111) 保留行但 user_id 置空 —— 进流水,
    不进贡献榜 (与发言榜同口径)。
    """
    if not catalog:
        return []
    wmap = catalog.get("trigger_word_map") or {}
    if not wmap:
        return []
    by_name = {g.get("name"): g for g in (catalog.get("gifts") or [])}
    out: List[Dict[str, Any]] = []
    for m in rows:
        if m.get("is_lottery"):
            continue
        raw_uid = str(m.get("user_id") or "")
        uid = raw_uid if (raw_uid.isdigit() and raw_uid != "111111") else ""
        toks = m.get("tokens")
        if isinstance(toks, str):
            try:
                toks = json.loads(toks)
            except Exception:
                toks = []
        toks = [t for t in (toks or []) if isinstance(t, str) and t]
        for tok in dict.fromkeys(toks):            # 同 token 只记一行, qty 记次数
            name = wmap.get(tok)
            if not name:
                continue                            # 不在口令表 -> 表情/普通弹幕
            g = by_name.get(name) or {}
            out.append({
                "account_id": str(account_id or ""), "room_id": str(room_id),
                "msg_id": str(m.get("msg_id") or ""),
                "ts": m.get("ts") if isinstance(m.get("ts"), (int, float))
                else time.time(),
                "user_id": uid, "nickname": m.get("nickname"),
                "token": tok, "gift_name": name,
                "gift_id": g.get("id") if isinstance(g.get("id"), int) else None,
                "diamond_count": g.get("diamond_count")
                if isinstance(g.get("diamond_count"), int) else None,
                "qty": toks.count(tok)})
    return out


async def gift_ingest_scan(store: Any, room_id: str, account_id: str,
                           catalog: Optional[Dict[str, Any]],
                           max_rows: int = 400,
                           cursor_key: str = "") -> Dict[str, Any]:
    """R5 引擎步: 按游标扫 danmaku 表新行 -> live_gifts 流水。

    游标存 store.save_cursor/load_cursor (per account+room), 重启续扫。
    返回 {"new_rows": n, "scanned": n, "cursor": ts, "built_rows": n,
    "catalog_ok": bool}。数据先写、游标后存 (同一 FIFO 写队列, 断点不会丢行
    最多重扫一段已处理区间的行, 由 (account, room, msg_id, token) 主键幂等)。
    """
    key = cursor_key or "live_gift_ingest:%s" % str(room_id)
    last = store.load_cursor(key, 0.0, account_id=str(account_id or ""))
    try:
        last = float(last or 0.0)
    except (TypeError, ValueError):
        last = 0.0
    stored = store.query(
        "SELECT msg_id,ts,user_id,nickname,content,is_lottery,tokens"
        " FROM danmaku WHERE room_id=? AND ts>?" +
        (" AND account_id=?" if (account_id or "") else "") +
        " ORDER BY ts ASC LIMIT ?",
        tuple([str(room_id), last]
              + ([str(account_id)] if (account_id or "") else [])
              + [max(1, int(max_rows))]))
    rows = []
    scanned = 0
    new_cursor = last
    for r in stored:
        scanned += 1
        try:
            ts = float(r["ts"] or 0)
        except (TypeError, ValueError):
            ts = time.time()
        if ts > new_cursor:
            new_cursor = ts
        rows.append({"room_id": str(room_id), "account_id": str(account_id or ""),
                     "msg_id": r["msg_id"], "ts": ts, "user_id": r["user_id"],
                     "nickname": r["nickname"], "tokens": r["tokens"],
                     "is_lottery": r["is_lottery"], "content": r["content"]})
    built = gift_rows_from_chat(rows, catalog, room_id, account_id)
    if built:
        await store.write_live_gifts(built)
    if rows:
        await store.save_cursor(key, new_cursor, account_id=str(account_id or ""))
    return {"new_rows": len(built), "scanned": scanned, "cursor": new_cursor,
            "built_rows": len(built), "catalog_ok": bool(catalog)}


# ---------------------------- R9 福袋自动化 -----------------------------
_LOTTERY_CONDITION_CMD_KEYS = ("command", "keyword", "command_str")
_LOTTERY_FANS_TOKENS = ("fan", "club")
_LOTTERY_FOLLOW_TOKENS = ("follow",)


def _lottery_scan_conditions(node: Any, tokens: Sequence[str],
                             seen: Optional[int] = None) -> List[str]:
    """递归收集 conditions 子树里「路径 -> 值文本」证据 (只挑已知语义键)。"""
    if seen is None:
        seen = 0
    if seen > 4:
        return []
    hits: List[str] = []
    if isinstance(node, dict):
        for k, v in node.items():
            kl = str(k).lower()
            match = any(t in kl for t in tokens)
            if match:
                hits.append("%s=%s" % (k, json.dumps(
                    v, ensure_ascii=False, default=str)[:200]))
            else:
                hits.extend(_lottery_scan_conditions(v, tokens, seen + 1))
    elif isinstance(node, (list, tuple)):
        for v in node:
            hits.extend(_lottery_scan_conditions(v, tokens, seen + 1))
    return hits


def lottery_decode(data: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """check_user_right 的 data -> 扁平摘要 (只认 live.py L584 实测字段)。"""
    d = data or {}
    lot = d.get("lottery_info") or {}
    uc = (d.get("user_condition") or {}) if isinstance(
        d.get("user_condition"), dict) else {}
    flat = {
        "lottery_id": str(lot.get("lottery_id") or ""),
        "status": lot.get("status"),
        "start_time": lot.get("start_time"),
        "draw_time": lot.get("draw_time"),
        "count_down": lot.get("count_down"),
        "candidate_num": lot.get("candidate_num"),
        "candidate_user_num": d.get("candidate_user_num"),
        "hit_black_list": d.get("hit_black_list"),
        "user_condition": {k: uc.get(k) for k in (
            "is_watching", "has_command", "has_follow", "is_fansclub_member",
            "fans_level", "has_gift", "has_shared", "has_help_wish")},
    }
    # conditions 只保留原样 (语义未实测, 摘要/拦截都在它上面做字节证据)
    flat["conditions"] = lot.get("conditions")
    flat["raw_lottery_keys"] = sorted(lot.keys())[:24]
    return flat


def lottery_decide(flat: Dict[str, Any], *, now: Optional[float] = None,
                   monitor_grace_s: float = 420.0,
                   already_joined: bool = False) -> Dict[str, Any]:
    """R9 决策 (纯判定, 不发请求)。

    决策集合: blocked:no_data / skip:hit_black_list / skip:fansclub_not_met /
      skip:command_unsupported / join_allowed / monitoring / draw_window_over
    reasons 里给出证据 (字段名 + 值), 逐条落 live_lottery_log。

    只对 conditions 子树做 fans/club/command 键名证据扫描 ——
    user_condition 里的 has_command / is_fansclub_member / fans_level
    自带这些词, 绝不并在一起扫 (否则永远"要求粉丝团/口令", 属于臆造)。
    """
    reasons: List[str] = []
    now = float(now if now is not None else time.time())
    lot_id = str(flat.get("lottery_id") or "")
    lottery_status = flat.get("status")
    draw_time = flat.get("draw_time")
    if not lot_id and lottery_status is None:
        return {"decision": "blocked:no_data",
                "reasons": ["check_user_right 未下发 lottery_info"]}

    mine: Dict[str, Any] = flat.get("user_condition") or {}

    if flat.get("hit_black_list"):
        reasons.append("hit_black_list 下发为真")
        return {"decision": "skip:hit_black_list", "reasons": reasons}

    cond = flat.get("conditions")
    cond_text = json.dumps(cond, ensure_ascii=False, default=str)[:1200]
    fans_hits = _lottery_scan_conditions(cond, _LOTTERY_FANS_TOKENS)
    if fans_hits and not mine.get("is_fansclub_member"):
        reasons.append("conditions 证据提示需要粉丝团: %s" % fans_hits[:2])
        reasons.append("user_condition.is_fansclub_member=%s "
                       "fans_level=%s -> 账号未达标, 不参与"
                       % (mine.get("is_fansclub_member"),
                          mine.get("fans_level")))
        return {"decision": "skip:fansclub_not_met", "reasons": reasons}

    cmd_required = _lottery_scan_conditions(
        cond, _LOTTERY_CONDITION_CMD_KEYS)
    if cmd_required and not mine.get("has_command"):
        reasons.append("conditions 证据检测到口令字段: %s" % cmd_required[:2])
        reasons.append("user_condition.has_command=%s -> 账号尚未发过口令; "
                       "本仓库没有直播间发言(弹幕)发送能力, 不能替发口令"
                       % mine.get("has_command"))
        return {"decision": "skip:command_unsupported", "reasons": reasons}

    if mine.get("has_command") is True:
        reasons.append("user_condition.has_command=True (口令已发过)")

    dt = None
    if isinstance(draw_time, (int, float)) and draw_time > 1e6:
        dt = draw_time / 1000.0 if draw_time > 1e12 else float(draw_time)
    if already_joined:
        if dt and now > dt + monitor_grace_s:
            reasons.append("draw_time=%.0f + 宽限 %.0fs 已过, 停止监控"
                           % (dt, monitor_grace_s))
            return {"decision": "draw_window_over", "reasons": reasons}
        reasons.append("已参与, 监控开奖 (draw_time=%s, 剩余 %.0fs)"
                       % (draw_time, (dt - now) if dt else float("nan")))
        return {"decision": "monitoring", "reasons": reasons}

    if dt and now > dt + monitor_grace_s:
        reasons.append("draw_time 已过且未参与过: 本期结束, 标记不重试")
        return {"decision": "draw_window_over", "reasons": reasons}

    reasons.append("资格证据: user_condition(sample)=%s"
                   % json.dumps({k: mine.get(k) for k in (
                       "has_follow", "is_fansclub_member", "fans_level",
                       "has_gift", "has_shared")}, ensure_ascii=False))
    reasons.append("conditions 原样: %s" % cond_text)
    reasons.append("lottery_info.conditions 字段语义未实测 (enum 未解码), "
                   "未命中 fans/club/command 已知键则不据此拦截")
    return {"decision": "join_allowed", "reasons": reasons}
