# -*- coding: utf-8 -*-
"""本地替身 (stub): 用脱敏的固定 JSON 模拟抖音上游响应。

用途
----
在**不触碰真实外网**的前提下, 跑通 ``resolve → profile → posts → metrics``
整条采集链路, 并验证错误分支 (上游限流 / 无效 Cookie) 是 fail-closed 的:
上游失败时绝不伪造"成功档案"或"0作品数"。

启用条件 (fail-closed)
-----------------------
:func:`stub_enabled` 只在下列两种情形返回 True:

1. 显式开关 ``AWEME_STUB=1`` (任何环境);
2. 进程处于 pytest 测试环境 (且 ``AWEME_STUB`` 未显式设置)。

生产路径 (无开关、且不在测试进程) 下 ``stub_enabled()`` 恒为 False,
``console.aweme_async.AwemeClient`` 保留真实 HTTP 池 —— 替身**绝不静默生效**。
``AWEME_STUB=0`` 可在任何环境强制关闭 (含测试环境)。

数据
----
全部为手工构造的脱敏固定 JSON: 头像/封面/播放地址一律使用
``https://example.invalid/...`` 占位域名, 不含任何真实账号、真实 Cookie
或可访问资源。作品时间戳按"距今天数"相对生成 (形状固定, 值随当前时间平移),
以便 ``creator_metrics`` 的时间窗统计有意义。
"""
from __future__ import annotations

import json
import os
import sys
import time
from typing import Any, Dict, List, Mapping, Optional
from urllib.parse import parse_qs, urlsplit

from .http import Resp

__all__ = [
    "STUB_SEC_UID",
    "STUB_UID",
    "STUB_AWEME_ID",
    "StubTransport",
    "stub_enabled",
    "stub_reason",
    "profile_payload",
    "posts_payload",
    "detail_payload",
]

# ---- 脱敏常量 (占位, 非真实账号) -----------------------------------------
STUB_SEC_UID = "MS4wLjAB" + "STUB" + "0" * 44          # 56 字符, 满足 sec_uid 形状
STUB_UID = "9000000000000000001"
STUB_AWEME_ID = "7300000000000000001"
STUB_NICKNAME = "替身测试博主"
_PLACEHOLDER = "https://example.invalid"

# 上游"限流"与"未登录"使用真实出现过的 status_code 语义:
#   2154 -> 请求过于频繁 (风控限流)
#   8    -> 用户未登录 (登录态失效)
SC_RATE_LIMITED = 2154
SC_LOGIN_INVALID = 8

# 固定分页游标 (与真实上游一样单调递增, 供 _paged 判定翻页终止)
_PAGE_CURSOR = 1700000000000


def _ago(days: float) -> int:
    """距今 days天的 epoch 秒 (形状固定, 相对当前时间平移)。"""
    return int(time.time() - days * 86400)


def _author() -> Dict[str, Any]:
    return {"uid": STUB_UID, "sec_uid": STUB_SEC_UID, "nickname": STUB_NICKNAME}


def _video_aweme(idx: int, desc: str, days_ago: float,
                 digg: int, comment: int, share: int,
                 collect: int, play: int) -> Dict[str, Any]:
    return {
        "aweme_id": "%s00%d" % (STUB_AWEME_ID[:-2], idx),
        "desc": desc,
        "create_time": _ago(days_ago),
        "media_type": 0,
        "aweme_type": 0,
        "author": _author(),
        "statistics": {
            "digg_count": digg, "comment_count": comment,
            "share_count": share, "collect_count": collect,
            "play_count": play,
        },
        "video": {
            "duration": 15000,
            "cover": {"url_list": ["%s/cover%d.jpg" % (_PLACEHOLDER, idx)]},
            "play_addr": {"url_list": ["%s/play%d.mp4" % (_PLACEHOLDER, idx)],
                          "data_size": 1024 * idx},
        },
        "share_url": "%s/share/%d" % (_PLACEHOLDER, idx),
    }


def _image_aweme(idx: int, desc: str, days_ago: float,
                 digg: int, comment: int, share: int,
                 collect: int) -> Dict[str, Any]:
    return {
        "aweme_id": "%s00%d" % (STUB_AWEME_ID[:-2], idx),
        "desc": desc,
        "create_time": _ago(days_ago),
        "media_type": 68,
        "aweme_type": 68,
        "author": _author(),
        "statistics": {
            "digg_count": digg, "comment_count": comment,
            "share_count": share, "collect_count": collect,
 },
        "images": [{"url_list": ["%s/img%d.jpg" % (_PLACEHOLDER, idx)]}],
        "video": {"duration": 0,
                  "cover": {"url_list": ["%s/cover%d.jpg" % (_PLACEHOLDER, idx)]}},
        "share_url": "%s/share/%d" % (_PLACEHOLDER, idx),
    }


# 三条固定作品: 2 条视频 + 1 条图文 (覆盖 kind 两种取值)
POSTS: List[Dict[str, Any]] = [
    _video_aweme(1, "替身作品一 (视频)", 2.0, 1200, 88, 30, 45, 98000),
    _video_aweme(2, "替身作品二 (视频)", 5.0, 640, 41, 12, 20, 52000),
    _image_aweme(3, "替身作品三 (图文)", 9.0, 300, 25, 6, 11),
]


def profile_payload(scenario: str = "ok") -> Dict[str, Any]:
    """``/aweme/v1/web/user/profile/other/`` 的替身响应。"""
    if scenario == "rate_limited":
        return {"status_code": SC_RATE_LIMITED,
                "status_msg": "请求过于频繁，请稍后再试"}
    if scenario == "invalid_cookie":
        return {"status_code": SC_LOGIN_INVALID, "status_msg": "用户未登录"}
    if scenario == "empty":
        return {"status_code": 0, "status_msg": "", "user": {}}
    return {
        "status_code": 0,
        "status_msg": "",
        "user": {
            "uid": STUB_UID,
            "sec_uid": STUB_SEC_UID,
            "short_id": "888888888",
            "unique_id": "stub_creator",
            "nickname": STUB_NICKNAME,
            "signature": "本地替身固定档案 (脱敏)",
            "avatar_larger": {"url_list": ["%s/avatar.jpg" % _PLACEHOLDER]},
            "aweme_count": len(POSTS),
            "follower_count": 12345,
            "following_count": 67,
            "total_favorited": 890,
            "ip_location": "IP属地：测试",
            "enterprise_verify_reason": "",
            "custom_verify": "",
            "room_id": "",
        },
    }


def posts_payload(query: Optional[Mapping[str, List[str]]] = None,
                  scenario: str = "ok") -> Dict[str, Any]:
    """``/aweme/v1/web/aweme/post/`` 的替身响应 (按 max_cursor 分页)。"""
    if scenario == "rate_limited":
        return {"status_code": SC_RATE_LIMITED,
                "status_msg": "请求过于频繁，请稍后再试"}
    if scenario == "invalid_cookie":
        return {"status_code": SC_LOGIN_INVALID, "status_msg": "用户未登录"}
    if scenario == "empty":
        return {"status_code": 0, "aweme_list": [], "has_more": 0,
                "max_cursor": 0}
    cursor = 0
    try:
        raw = (query or {}).get("max_cursor") or ["0"]
        cursor = int(raw[0] or 0)
    except (TypeError, ValueError):
        cursor = 0
    if cursor <= 0:
        return {"status_code": 0, "aweme_list": POSTS[:2], "has_more": 1,
                "max_cursor": _PAGE_CURSOR}
    return {"status_code": 0, "aweme_list": POSTS[2:], "has_more": 0,
            "max_cursor": _PAGE_CURSOR + 1}


def detail_payload(scenario: str = "ok") -> Dict[str, Any]:
    """``/aweme/v1/web/multi/aweme/detail/`` 的替身响应。"""
    if scenario == "rate_limited":
        return {"status_code": SC_RATE_LIMITED,
                "status_msg": "请求过于频繁，请稍后再试"}
    if scenario == "invalid_cookie":
        return {"status_code": SC_LOGIN_INVALID, "status_msg": "用户未登录"}
    return {"status_code": 0, "aweme_details": [POSTS[0]]}


def _cookie_header(headers: Optional[Mapping[str, Any]]) -> str:
    """取请求里的原始 Cookie 头 (只留内存, 绝不落日志/落盘)。"""
    for hk, hv in (headers or {}).items():
        if str(hk).lower() == "cookie":
            return str(hv or "")
    return ""


def _cookie_value(headers: Optional[Mapping[str, Any]], key: str) -> str:
    raw = _cookie_header(headers)
    for part in raw.split(";"):
        name, _, value = part.strip().partition("=")
        if name.strip() == key:
            return value.strip()
    return ""


class StubTransport:
    """替身传输层: 只按"路径 + 场景"返回固定 JSON, 永不联网。

    场景由账号 Cookie 里的 ``stub_scenario`` 决定 (测试专用标记),
    取值: ``ok`` / ``rate_limited`` / ``invalid_cookie`` / ``empty``。
    """

    def __init__(self, default_scenario: str = "ok") -> None:
        self.default_scenario = default_scenario
        self.calls: List[Dict[str, Any]] = []

    # 生命周期占位 (与 DouyinHttp 同形, 便于替换)
    async def open(self) -> "StubTransport":
        return self

    async def close(self) -> None:
        return None

    async def fetch(self, url: str, *, method: str = "GET",
                    headers: Optional[Mapping[str, Any]] = None,
                    params: Optional[Mapping[str, Any]] = None,
                    body: Optional[bytes] = None,
                    timeout: Optional[float] = None,
                    limiter: Any = None) -> Resp:
        parts = urlsplit(url)
        path = parts.path
        query = parse_qs(parts.query)
        scenario = (_cookie_value(headers, "stub_scenario")
                    or self.default_scenario)
        self.calls.append({
            "host": parts.netloc,
            "path": path,
            "scenario": scenario,
            # Cookie 头只留在内存 (用于断言"每账号 Cookie 隔离"), 绝不落盘/落日志
            "cookie": _cookie_header(headers),
            "query": {k: (v[0] if v else "") for k, v in query.items()},
        })
        payload = self._route(path, query, scenario)
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        return Resp(200, raw,
                    {"content-type": "application/json; charset=utf-8"},
                    0.001, url)

    def _route(self, path: str, query: Mapping[str, List[str]],
               scenario: str) -> Dict[str, Any]:
        if path.endswith("/user/profile/other/"):
            return profile_payload(scenario)
        if path.endswith("/aweme/post/"):
            return posts_payload(query, scenario)
        if path.endswith("/aweme/favorite/"):
            return {"status_code": 0, "aweme_list": [], "has_more": 0,
                    "max_cursor": 0}
        if path.endswith("/multi/aweme/detail/") or \
                path.endswith("/aweme/detail/"):
            return detail_payload(scenario)
        if path.endswith("/notice/count/"):
            return {"status_code": (SC_LOGIN_INVALID
 if scenario == "invalid_cookie" else 0),
                    "data": {"total": 0}}
        return {"status_code": 0}


def _env_flag() -> Optional[bool]:
    raw = (os.environ.get("AWEME_STUB") or "").strip().lower()
    if raw in ("1", "true", "yes", "on"):
        return True
    if raw in ("0", "false", "no", "off"):
        return False
    return None


def _in_pytest() -> bool:
    if "pytest" in sys.modules:
        return True
    return "PYTEST_CURRENT_TEST" in os.environ


def stub_enabled() -> bool:
    """替身是否生效。生产路径恒为 False (fail-closed)。"""
    flag = _env_flag()
    if flag is not None:
        return flag
    return _in_pytest()


def stub_reason() -> str:
    """当前替身生效原因 (供日志/诊断, 不含敏感信息)。"""
    flag = _env_flag()
    if flag is True:
        return "AWEME_STUB=1"
    if flag is False:
        return "AWEME_STUB=0"
    return "pytest" if _in_pytest() else "disabled"
