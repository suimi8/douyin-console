# -*- coding: utf-8 -*-
"""AI 出站载荷白名单 (design §2.2.2-4)。

两个纯函数, 零网络、零 I/O:

* :func:`scan_credentials` —— ``prompt`` 命中凭据字段名即拒绝外发;
  只回字段名, 不回值, 不做任何值回显。
* :func:`build_aweme_digest` —— 从 ``slim_aweme`` 抽 ≤8 项白名单摘要;
  禁完整 payload、禁直链 URL 原文 (链接替换为 ``[链接]``)。
"""
from __future__ import annotations

import re
from typing import Any, Dict, Mapping, Tuple

# 命中字段的规范名 (与 design 字面量一致), 顺序固定便于断言。
_CREDENTIAL_PATTERNS: Tuple[Tuple[str, "re.Pattern[str]"], ...] = (
    ("cookie", re.compile(r"cookie", re.IGNORECASE)),
    ("sessionid", re.compile(r"sessionid", re.IGNORECASE)),
    ("session_id", re.compile(r"session_id", re.IGNORECASE)),
    ("ticket", re.compile(r"ticket", re.IGNORECASE)),
    ("authorization", re.compile(r"authorization", re.IGNORECASE)),
    ("passport_csrf_token", re.compile(r"passport_csrf_token", re.IGNORECASE)),
    ("msToken", re.compile(r"mstoken", re.IGNORECASE)),
    ("a_bogus", re.compile(r"a_bogus", re.IGNORECASE)),
    ("X-Bogus", re.compile(r"x-bogus", re.IGNORECASE)),
)

# 白名单字段 (≤8 项): 键名供前端回显, 不含 fields 自身。
DIGEST_WHITELIST: Tuple[str, ...] = (
    "aweme_id",
    "desc",
    "statistics",
    "duration",
    "author.nickname",
    "has_images",
    "has_play_url",
)

DESC_LIMIT = 200
NICKNAME_LIMIT = 80

_STAT_KEYS = ("digg_count", "comment_count", "share_count",
              "collect_count", "play_count")

_URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)
_WWW_RE = re.compile(r"\bwww\.\S+", re.IGNORECASE)


def scan_credentials(text: str) -> Tuple[str, ...]:
    """返回 ``text`` 中命中的凭据字段名 (大小写不敏感, 去重, 顺序固定)。

    只回字段名, 不回值; 空输入返回空元组。纯函数、无 I/O。
    """
    raw = str(text or "")
    if not raw:
        return ()
    return tuple(name for name, pat in _CREDENTIAL_PATTERNS
                 if pat.search(raw))


def _clean_text(value: Any, limit: int) -> str:
    """去 URL 原文并截断: ``desc``/昵称不得携带直链。"""
    text = str(value or "").strip()
    if not text:
        return ""
    text = _URL_RE.sub("[链接]", text)
    text = _WWW_RE.sub("[链接]", text)
    return text[:limit]


def _statistics(slim: Mapping[str, Any]) -> Dict[str, Any]:
    """5 个计数 + ``meta`` (仅状态与字段路径, 无 URL/签名)。"""
    raw = slim.get("statistics")
    st = raw if isinstance(raw, Mapping) else {}
    out: Dict[str, Any] = {key: st.get(key) for key in _STAT_KEYS}
    meta = slim.get("statistics_meta")
    if isinstance(meta, Mapping):
        out["meta"] = {
            str(k): (dict(v) if isinstance(v, Mapping) else v)
            for k, v in meta.items()
        }
    return out


def build_aweme_digest(slim_aweme: Mapping[str, Any]) -> Dict[str, Any]:
    """把 ``slim_aweme`` 收敛为 ≤8 键的白名单摘要。

    输出键固定为: ``aweme_id`` / ``desc`` / ``statistics`` / ``duration`` /
    ``author`` / ``has_images`` / ``has_play_url`` / ``fields``。``fields``
    是白名单字段路径清单, 供前端展示"本次外发哪些字段"。
    """
    slim = slim_aweme if isinstance(slim_aweme, Mapping) else {}
    author = slim.get("author")
    au = author if isinstance(author, Mapping) else {}
    play_url = slim.get("play_url")
    digest: Dict[str, Any] = {
        "aweme_id": str(slim.get("aweme_id") or ""),
        "desc": _clean_text(slim.get("desc"), DESC_LIMIT),
        "statistics": _statistics(slim),
        "duration": slim.get("duration"),
        "author": {"nickname": _clean_text(au.get("nickname"),
                                           NICKNAME_LIMIT)},
        "has_images": bool(slim.get("has_images")),
        "has_play_url": bool(str(play_url or "").strip()),
    }
    digest["fields"] = list(DIGEST_WHITELIST)
    return digest