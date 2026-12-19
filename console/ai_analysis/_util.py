# -*- coding: utf-8 -*-
"""AI 分析模块共享的纯工具函数（与 creator_metrics 语义保持一致）。"""
from __future__ import annotations

import math
from typing import Any, Mapping, Sequence

from ..creator_metrics import post_date as post_date


def num(value: Any, default: float = 0.0) -> float:
    if isinstance(value, bool):
        return default
    try:
        result = float(value)
    except (TypeError, ValueError):
        return default
    if result != result or result in (float("inf"), float("-inf")):
        return default
    return result


def ratio(numerator: float, denominator: float) -> float:
    return numerator / denominator if denominator else 0.0


def pick(post: Mapping[str, Any], *names: str) -> float:
    for name in names:
        if name in post and post[name] is not None:
            return num(post[name])
    return 0.0


def post_engagement(post: Mapping[str, Any]) -> float:
    return (pick(post, "likes", "like_count", "digg_count")
            + pick(post, "comments", "comment_count")
            + pick(post, "shares", "share_count")
            + pick(post, "collects", "收藏", "collect_count"))


def post_views(post: Mapping[str, Any]) -> float:
    return pick(post, "views", "view_count", "play_count")


def log_score(value: float, anchor: float) -> float:
    """对数标尺归一化到 0-100，anchor 为期望的满分基准量级。"""
    if value <= 0 or anchor <= 0:
        return 0.0
    return min(100.0, 100.0 * math.log1p(value) / math.log1p(anchor))


def valid_posts(posts: Sequence[Mapping[str, Any]] | None) -> list[Mapping[str, Any]]:
    return [p for p in (posts or ()) if isinstance(p, Mapping)]