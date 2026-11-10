"""纯函数: 统计计数四态判定 (design §2.7)。

状态含义:

* ``not_applicable`` —— 图文作品, 统计数无意义 (优先级高于 ``zero``)
* ``unknown``        —— 缺键或值为 ``null`` / 非数字 / 负数, 前端显示「—」
* ``zero``           —— 上游显式返回 ``0`` (可能未公开)
* ``known``          —— ``> 0``

``decide`` 逐项返回 5 个计数 (``play_count`` / ``digg_count`` /
``comment_count`` / ``collect_count`` / ``share_count``) 的
``{"state", "source"}``; ``source`` 只记录字段路径, 不含签名/URL 等敏感内容。
本模块无 I/O。
"""
from __future__ import annotations

from typing import Any, Dict

KNOWN = "known"
ZERO = "zero"
UNKNOWN = "unknown"
NOT_APPLICABLE = "not_applicable"

_STATES = (KNOWN, ZERO, UNKNOWN, NOT_APPLICABLE)

_STAT_KEYS = ("play_count", "digg_count", "comment_count",
              "collect_count", "share_count")

_PLAY_COUNT_PATH = "statistics.play_count"
_IMAGES_PATH = "aweme.images"


def _as_number(value: Any) -> int | float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return value
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            return int(text)
        except ValueError:
            try:
                return float(text)
            except ValueError:
                return None
    return None


def _decide_one(statistics: Dict[str, Any], key: str) -> Dict[str, str]:
    """Return ``{"state", "source"}`` for one statistic field."""
    path = "statistics." + key
    if key not in statistics or statistics.get(key) is None:
        return {"state": UNKNOWN, "source": path}

    value = _as_number(statistics.get(key))
    if value is None or value < 0:
        return {"state": UNKNOWN, "source": path}
    if value == 0:
        return {"state": ZERO, "source": path}
    return {"state": KNOWN, "source": path}


def has_images_of(aweme: Any) -> bool:
    """统一的图文判定: ``aweme_type``/``media_type`` 为 68 或任一类图片集合非空。

    两处 ``slim_aweme`` 必须共用本函数，避免 ``aweme_type`` 与 ``media_type``
    各自判定导致统计口径漂移（P1-04）。
    """
    if not isinstance(aweme, dict):
        return False
    if aweme.get("aweme_type") == 68 or aweme.get("media_type") == 68:
        return True
    return bool(aweme.get("images") or aweme.get("image_infos")
                or aweme.get("original_images"))


def decide(statistics: Any, has_images: bool) -> Dict[str, Dict[str, str]]:
    """Return per-field ``{"state", "source"}`` for the five counters.

    Image posts get ``not_applicable`` for every counter (their source is
    ``aweme.images``); text/video posts get ``known`` / ``zero`` / ``unknown``
    per field, with ``source`` naming the upstream field path only.
    """
    if has_images:
        return {key: {"state": NOT_APPLICABLE, "source": _IMAGES_PATH}
                for key in _STAT_KEYS}

    st = statistics if isinstance(statistics, dict) else {}
    return {key: _decide_one(st, key) for key in _STAT_KEYS}