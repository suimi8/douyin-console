# -*- coding: utf-8 -*-
"""综合反馈指数（CES）：点赞/评论/转发/收藏加权。"""
from __future__ import annotations

from typing import Any, Mapping, Sequence

from ._util import pick, valid_posts

# 转发与收藏代表更强的主动反馈，权重更高
WEIGHTS = {"likes": 0.2, "comments": 0.3, "shares": 0.3, "collects": 0.2}

_ANCHOR = 100_000.0  # 10 万加权反馈量视为满分


def compute_ces(posts: Sequence[Mapping[str, Any]] | None,
                metrics: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """返回 CES 总分（0-100）与各分项明细。无数据时总分 0。"""
    metrics = metrics if isinstance(metrics, Mapping) else {}
    items = valid_posts(posts)

    def _sum(*names: str) -> float:
        # 用同一窗口内的原始计数求和，避免均值反推总数时丢失精度。
        if items:
            return sum(pick(p, *names) for p in items)
        return pick(metrics.get("averages") or {}, names[0]) * pick(metrics, "post_count")

    likes = _sum("likes", "like_count", "digg_count")
    comments = _sum("comments", "comment_count")
    shares = _sum("shares", "share_count")
    collects = _sum("collects", "收藏", "collect_count")

    raw = (WEIGHTS["likes"] * likes + WEIGHTS["comments"] * comments
           + WEIGHTS["shares"] * shares + WEIGHTS["collects"] * collects)
    total = likes + comments + shares + collects
    score = min(100.0, round(raw / _ANCHOR * 100.0, 1)) if raw > 0 else 0.0

    parts: dict[str, dict[str, Any]] = {}
    for key, value in (("likes", likes), ("comments", comments),
                       ("shares", shares), ("collects", collects)):
        parts[key] = {
            "weight": WEIGHTS[key],
            "count": value,
            "share_pct": round(value / total * 100.0, 1) if total else 0.0,
            "weighted": round(value * WEIGHTS[key], 1),
        }
    return {"score": score, "total_interactions": int(total),
            "weighted_total": round(raw, 1), "parts": parts,
            "post_count": len(items) or int(metrics.get("post_count") or 0)}
