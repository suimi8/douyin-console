# -*- coding: utf-8 -*-
"""P0-e: webcast 异步客户端。

与 ``live.py`` 的关系
--------------------
* **参数拼装完全复用** ``live.py`` 的 ``WEB_COMMON`` / ``LIVE_PC_COMMON`` /
  ``GIFT_PC`` 常量, 以及下面同名的纯函数, 保证同步与异步发出的请求
  字节级一致 (可用 ``selftest`` 断言)。
* 只把"发送"从 ``urllib`` 换成 ``httpx.AsyncClient``, 从而支持
  多房间并发 + 连接复用 + 账号级令牌桶限流。
* 返回结构与同步版一致 (含 ``ok`` / ``data`` / ``bytes`` / ``status_code``),
  便于上层无差别使用。
"""
from __future__ import annotations

import asyncio
import json
import time
import urllib.parse
from typing import Any, Dict, List, Mapping, Optional

from . import live as _sync
from .http import (DEFAULT_UA, DouyinHttp, build_url, cookie_header,
                   get_http, sign_params, web_headers)

WEB_COMMON = _sync.WEB_COMMON
LIVE_PC_COMMON = _sync.LIVE_PC_COMMON
GIFT_PC = _sync.GIFT_PC
CAPTURED_MS_TOKEN = _sync.CAPTURED_MS_TOKEN


# ====================================================================== 纯函数
def build_web_params(acct, extra: Dict[str, Any],
                     device_platform: str = "web") -> Dict[str, Any]:
    """aweme/follow 系端点参数 (对应 live._fetch_json)。"""
    sm = acct.sign_material
    q = dict(WEB_COMMON)
    q["device_platform"] = device_platform
    q["webid"] = sm.get("webid") or ""
    q["device_id"] = q["webid"]
    for k in ("uifid", "verifyFp", "fp"):
        if sm.get(k):
            q[k] = sm[k]
    q["msToken"] = sm.get("msToken") or CAPTURED_MS_TOKEN
    q.update({k: v for k, v in extra.items() if v is not None})
    return q


def build_pc_params(acct, extra: Dict[str, Any],
                    drop: Optional[List[str]] = None,
                    base: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """live_pc 系端点参数 (对应 live._fetch_pc)。"""
    sm = acct.sign_material
    q = dict(WEB_COMMON)
    q.update(base if base is not None else LIVE_PC_COMMON)
    for k in (drop or ()):
        q.pop(k, None)
    q["webid"] = sm.get("webid") or ""
    q["device_id"] = q["webid"]
    for k in ("uifid", "verifyFp", "fp"):
        if sm.get(k):
            q[k] = sm[k]
    q["msToken"] = sm.get("msToken") or CAPTURED_MS_TOKEN
    q.update({k: v for k, v in extra.items() if v is not None})
    return q


def build_chat_params(acct, room_id: str, internal_src: Optional[str] = None
                      ) -> Dict[str, Any]:
    """弹幕长轮询参数 (对应 chat.ChatPoller._params)。"""
    sm = acct.sign_material
    return {
        "resp_content_type": "protobuf",
        "did_rule": "3",
        "device_id": "",
        "app_name": "douyin_web",
        "endpoint": "live_pc",
        "support_wrds": "1",
        "user_unique_id": sm.get("webid") or "",
        "room_id": str(room_id),
        "identity": "audience",
        "need_persist_msg_count": "15",
        "insert_task_id": "0",
        "live_reason": "",
        "version_code": "180800",
        "last_rtt": "0",
        "live_id": "1",
        "aid": "6383",
        "fetch_rule": "1",
        "cursor": "",
        "internal_ext": internal_src or "",
        "device_platform": "web",
        "cookie_enabled": "true",
        "screen_width": "1707",
        "screen_height": "1067",
        "browser_language": "zh-CN",
        "browser_platform": "Win32",
        "browser_online": "true",
        "tz_name": "Asia/Shanghai",
        "update_version_code": "807000",
        "pc_client_type": "2",
        "msToken": sm.get("msToken") or CAPTURED_MS_TOKEN,
        "verifyFp": sm.get("verifyFp") or "",
        "fp": sm.get("fp") or "",
        "webid": sm.get("webid") or "",
        "uifid": sm.get("uifid") or "",
    }


# ====================================================================== 客户端
class WebcastAsync:
    """异步 webcast 客户端。绑定一个账号的 cookie 与签名器。"""

    def __init__(self, client, acct, http: Optional[DouyinHttp] = None,
                 limiter: Any = None):
        self.client = client
        self.acct = acct
        self.http = http or get_http()
        self.limiter = limiter

    # ---------------------------------------------------------- 底层发送
    async def _send(self, host: str, path: str, params: Dict[str, Any],
                    timeout: Optional[float] = None,
                    accept: str = "application/json, text/plain, */*",
                    *, guest: bool = False) -> Any:
        qs, sig_headers = sign_params(self.client.signer, params)
        url = build_url(host, path, qs, sig_headers["X-Bogus"])
        h = web_headers(self.acct.cookies, sig_headers,
                        "https://%s/" % host, guest=guest)
        h["Accept"] = accept
        return await self.http.fetch(url, headers=h, timeout=timeout,
                                     limiter=self.limiter)

    async def _json(self, host: str, path: str, params: Dict[str, Any],
                    timeout: Optional[float] = None,
                    *, guest: bool = False) -> Dict[str, Any]:
        try:
            resp = await self._send(host, path, params, timeout=timeout, guest=guest)
        except Exception as exc:                       # noqa: BLE001
            return {"ok": False, "host": host, "path": path,
                    "verdict": "exception", "error": "%s: %s" % (type(exc).__name__, exc)}
        if not resp.body:
            return {"ok": False, "host": host, "path": path, "http": resp.status,
                    "bytes": 0, "verdict": "empty_body"}
        try:
            obj = resp.json()
        except Exception:
            return {"ok": False, "host": host, "path": path, "http": resp.status,
                    "bytes": len(resp.body), "verdict": "non_json"}
        if not isinstance(obj, dict):
            return {"ok": False, "host": host, "path": path, "http": resp.status,
                    "bytes": len(resp.body), "verdict": "non_object"}
        status_code = obj.get("status_code")
        ok = (resp.status < 400
              and (status_code is None or status_code == 0))
        out = {"ok": ok, "host": host, "path": path, "http": resp.status,
               "bytes": len(resp.body), "status_code": status_code,
               "data": obj.get("data"), "extra": obj.get("extra")}
        if not ok:
            out["verdict"] = ("http_error" if resp.status >= 400
                              else "api_error")
            out["error"] = str(obj.get("status_msg")
                               or obj.get("message") or status_code or "")
        return out

    # ---------------------------------------------------------- 端点
    async def follow_feed(self) -> Dict[str, Any]:
        return await self._json(
            "www.douyin.com", "/webcast/web/feed/follow/",
            build_web_params(self.acct, {"scene": "aweme_pc_follow_top",
                                         "update_version_code": "805301"},
                             device_platform="webapp"))

    async def room_info(self, room_id: str,
                        timeout: Optional[float] = None) -> Dict[str, Any]:
        return await self._json(
            "live.douyin.com", "/webcast/room/info_by_scene/",
            build_web_params(self.acct, {"room_id": room_id, "live_id": "1",
                                         "scene": "aweme_video_feed_pc"}),
            timeout=timeout, guest=True)

    async def user_live_status(self, user_id: str) -> Dict[str, Any]:
        return await self._json(
            "live.douyin.com", "/webcast/distribution/check_user_live_status/",
            build_web_params(self.acct, {"user_ids": user_id,
                                         "distribution_scenes": "2"},
                             device_platform="webapp"),
            guest=True)

    async def live_setting(self) -> Dict[str, Any]:
        return await self._json("live.douyin.com", "/webcast/setting/",
                                build_web_params(self.acct, {}), timeout=45, guest=True)

    async def dress_list(self) -> Dict[str, Any]:
        return await self._json("live.douyin.com", "/webcast/dress/list/",
                                build_web_params(self.acct, {}), timeout=60, guest=True)

    async def room_enter(self, web_rid: str) -> Dict[str, Any]:
        return await self._json(
            "live.douyin.com", "/webcast/room/web/enter/",
            build_web_params(self.acct, {"web_rid": web_rid, "enter_type": "1",
                                         "is_need_double_stream": "true"}))

    async def room_enter_by_room_id(self, room_id: str) -> Dict[str, Any]:
        """按 room_id 进房: ``/webcast/room/enter/`` (注意不是上面的 */web/enter/*)。

        2026-10-18 实测: 这是唯一下发**累计点赞数**的接口。
        * ``/webcast/room/info_by_scene/`` 的 ``like_count`` /
          ``stats.like_count`` / ``stats.digg_count`` 对 web 观众**恒为 0**
          (stats.id 都被抹成 0), 是本通道服务端下调, 不是取错字段;
        * ``/webcast/room/web/enter/`` 在带 web_rid 时返回 **空 body**;
        * 本端点返回 ~72 KB 完整 room, 顶层 ``like_count`` 是房间累计点赞,
          实测 12k 在线房间每 2 秒涨 12~25, 单调递增。
        参数用 room_id + 空 web_rid, enter_type=1 (与网页进房一致)。
        """
        return await self._json(
            "live.douyin.com", "/webcast/room/enter/",
            build_web_params(self.acct, {"room_id": str(room_id),
                                         "web_rid": "", "enter_type": "1",
                                         "live_id": "1",
                                         "is_need_double_stream": "true"}))

    # ---------------------------------------------------------- live_pc 系
    async def _pc(self, path: str, extra: Dict[str, Any],
                  timeout: Optional[float] = None,
                  base: Optional[Dict[str, Any]] = None,
                  *, guest: bool = False) -> Dict[str, Any]:
        return await self._json("live.douyin.com", path,
                                build_pc_params(self.acct, extra, base=base),
                                timeout=timeout, guest=guest)

    async def audience_ranklist(self, room_id: str, anchor_id: str,
                                sec_anchor_id: Optional[str] = None,
                                rank_type: str = "30") -> Dict[str, Any]:
        r = await self._pc("/webcast/ranklist/audience/",
                           {"room_id": room_id, "rank_type": rank_type,
                            "anchor_id": anchor_id, "sec_anchor_id": sec_anchor_id},
                           timeout=60, guest=True)
        if not r.get("ok"):
            return r
        d = r.get("data") or {}
        ranks = d.get("ranks") or []
        r["count"] = len(ranks)
        r["users"] = [_slim_rank(it) for it in ranks]
        return r

    async def lottery_rights(self, room_id: str, lottery_id: str,
                             anchor_id: str) -> Dict[str, Any]:
        return await self._pc("/webcast/lottery/melon/check_user_right/",
                              {"room_id": room_id, "lottery_id": lottery_id,
                               "anchor_id": anchor_id})

    async def paygrade_seats(self, room_id: str,
                             seats_type: str = "2") -> Dict[str, Any]:
        return await self._pc("/webcast/ranklist/paygrade_seats/",
                              {"room_id": room_id, "seats_type": seats_type})

    async def interaction_info(self, room_id: str,
                               scene: str = "10") -> Dict[str, Any]:
        return await self._pc("/webcast/room/interaction/info/",
                              {"room_id": room_id, "scene": scene})

    async def gift_catalog(self, room_id: str = "") -> Dict[str, Any]:
        sm = self.acct.sign_material
        extra = dict(GIFT_PC)
        extra["user_unique_id"] = sm.get("webid") or ""
        extra["room_id"] = room_id
        r = await self._pc("/webcast/gift/list/", extra, timeout=90)
        if not r.get("ok"):
            return r
        d = r.get("data") or {}
        pages = d.get("pages") or []
        gifts = [_slim_gift(g, p) for p in pages for g in (p.get("gifts") or [])]
        r["gift_count"] = len(gifts)
        r["gifts"] = gifts
        r["pages"] = [{"page_type": p.get("page_type"),
                       "page_name": p.get("page_name"),
                       "count": len(p.get("gifts") or [])} for p in pages]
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
        return r


def _slim_rank(it: Mapping[str, Any]) -> Dict[str, Any]:
    u = it.get("user") or {}
    return {
        "rank": it.get("rank"),
        "user_id": u.get("id_str"),
        "nickname": u.get("nickname"),
        "sec_uid": u.get("sec_uid"),
        "display_id": u.get("display_id"),
        "avatar": (((u.get("avatar_thumb") or {}).get("url_list")) or [None])[0],
        "score": it.get("score"),
        "exactly_score": it.get("exactly_score"),
        "delta": it.get("delta"),
        "first_gift": (it.get("first_gift") or {}).get("name"),
        "score_description": it.get("score_description"),
    }


def _slim_gift(g: Mapping[str, Any], page: Mapping[str, Any]) -> Dict[str, Any]:
    return {
        "id": g.get("id"),
        "name": g.get("name"),
        "describe": g.get("describe"),
        "diamond_count": g.get("diamond_count"),
        "combo": g.get("combo"),
        "trigger_words": g.get("trigger_words"),
        "duration": g.get("duration"),
        "gift_scene": g.get("gift_scene"),
        "page_type": page.get("page_type"),
        "page_name": page.get("page_name"),
        "icon": (((g.get("icon") or {}).get("url_list")) or [None])[0],
    }


def make(client, acct, http: Optional[DouyinHttp] = None,
         limiter: Any = None) -> WebcastAsync:
    return WebcastAsync(client, acct, http=http, limiter=limiter)