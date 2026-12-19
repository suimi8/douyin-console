# -*- coding: utf-8 -*-
"""发布时间优化：按时段 / 星期聚合互动率，输出推荐发布窗口。"""
from __future__ import annotations

from collections import defaultdict
from typing import Any, Mapping, Sequence

from ._util import post_date, post_engagement, post_views, ratio, valid_posts

_WEEKDAYS = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")


def _slot(hour: int) -> str:
    if 6 <= hour < 9:
        return "早间 06-09"
    if 9 <= hour < 12:
        return "上午 09-12"
    if 12 <= hour < 14:
        return "午间 12-14"
    if 14 <= hour < 18:
        return "下午 14-18"
    if 18 <= hour < 21:
        return "晚间 18-21"
    if 21 <= hour < 24:
        return "深夜 21-24"
    return "凌晨 00-06"


def compute_schedule(posts: Sequence[Mapping[str, Any]] | None) -> dict[str, Any]:
    """聚合各时段/星期的作品数、互动率，输出推荐发布窗口。"""
    items = valid_posts(posts)
    slot_stats: dict[str, list[float]] = defaultdict(lambda: [0.0, 0.0, 0.0])  # posts, eng, views
    weekday_stats: dict[int, list[float]] = defaultdict(lambda: [0.0, 0.0, 0.0])
    dated = 0
    for p in items:
        dt = post_date(p)
        if dt is None:
            continue
        dated += 1
        eng, views = post_engagement(p), post_views(p)
        s = slot_stats[_slot(dt.hour)]
        s[0] += 1
        s[1] += eng
        s[2] += views
        w = weekday_stats[dt.weekday()]
        w[0] += 1
        w[1] += eng
        w[2] += views

    def _er(stats: dict) -> list[dict[str, Any]]:
        out = []
        for key, (count, eng, views) in sorted(stats.items()):
            out.append({
                "key": key,
                "post_count": int(count),
                "avg_engagement": round(eng / count, 1) if count else 0.0,
                "engagement_rate": round(ratio(eng, views) * 100.0, 2) if views else 0.0,
            })
        return out

    hour_table = _er(slot_stats)
    weekday_table = [{**row, "weekday": _WEEKDAYS[row["key"]]} for row in _er(weekday_stats)]

    # 推荐窗口：样本 >=2 的时段中互动率最高者；样本不足时给出通用建议
    candidates = [r for r in hour_table if r["post_count"] >= 2]
    ranked = sorted(candidates, key=lambda r: r["engagement_rate"], reverse=True)
    if ranked:
        best = ranked[0]
        recommended = [r["key"] for r in ranked[:3]]
        note = f"基于 {dated} 篇带时间戳作品的互动率聚合"
    else:
        best = None
        recommended = ["晚间 18-21", "午间 12-14"]
        note = "样本不足（需至少 2 篇同时段作品），以下为平台通用高峰时段建议"
    return {
        "hour_slots": hour_table,
        "weekday_slots": weekday_table,
        "recommended_windows": recommended,
        "best_window": best,
        "sampled_posts": dated,
        "note": note,
        "has_data": dated > 0,
    }