# -*- coding: utf-8 -*-
"""创作与受众智能诊断：优势/短板维度、代表作品证据、受众互动画像。"""
from __future__ import annotations

from collections import Counter
from typing import Any, Mapping, Sequence

from ._util import pick, post_date, post_engagement, post_views, ratio, valid_posts
from .radar import DIMENSIONS, _LABELS


def _post_ref(post: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "aweme_id": str(post.get("aweme_id") or post.get("id") or ""),
        "title": str(post.get("title") or post.get("desc") or "")[:80],
        "likes": post.get("likes", post.get("like_count", post.get("digg_count", 0))),
        "comments": post.get("comments", post.get("comment_count", 0)),
        "shares": post.get("shares", post.get("share_count", 0)),
        "views": post.get("views", post.get("view_count", post.get("play_count", 0))),
        "engagement": round(post_engagement(post)),
    }


def _dim_evidence_posts(items: list[Mapping[str, Any]], key: str) -> list[dict[str, Any]]:
    if not items:
        return []
    if key == "reach":
        ranked = sorted(items, key=post_views, reverse=True)
    elif key == "interaction":
        ranked = sorted(items, key=lambda p: pick_comments(p), reverse=True)
    else:
        ranked = sorted(items, key=post_engagement, reverse=True)
    return [_post_ref(p) for p in ranked[:3]]


def pick_comments(p: Mapping[str, Any]) -> float:
    # 互动非点赞部分 = engagement - likes；两者都必须走 num 强转，
    # 否则 likes 为字符串/None 时直接算术运算会抛 TypeError（脏数据容错）。
    return post_engagement(p) - pick(p, "likes", "like_count", "digg_count")


def _audience_profile(items: list[Mapping[str, Any]]) -> dict[str, Any]:
    hour_dist: Counter[int] = Counter()
    weekday_dist: Counter[int] = Counter()
    dated = 0
    for p in items:
        dt = post_date(p)
        if dt is None:
            continue
        dated += 1
        hour_dist[dt.hour] += 1
        weekday_dist[dt.weekday()] += 1
    total_eng = sum(post_engagement(p) for p in items)
    sorted_eng = sorted((post_engagement(p) for p in items), reverse=True)
    top3_share = ratio(sum(sorted_eng[:3]), total_eng) if total_eng else 0.0
    return {
        "sampled_posts": dated,
        "active_hours": [
            {"hour": h, "count": c,
             "pct": round(c / dated * 100.0, 1) if dated else 0.0}
            for h, c in sorted(hour_dist.items())
        ],
        "peak_hours": [h for h, _ in hour_dist.most_common(3)],
        "weekday_dist": [
            {"weekday": w, "count": c,
             "pct": round(c / dated * 100.0, 1) if dated else 0.0}
            for w, c in sorted(weekday_dist.items())
        ],
        "concentration": {
            "top3_engagement_share": round(top3_share * 100.0, 1),
            "level": "high" if top3_share >= 0.7 else "medium" if top3_share >= 0.4 else "low",
            "note": "Top3 作品贡献全部互动的占比，越高说明流量越集中在少数爆款",
        },
    }


def diagnose(profile: Mapping[str, Any] | None, posts: Sequence[Mapping[str, Any]] | None,
              metrics: Mapping[str, Any] | None,
              radar: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """输出优势维度、短板维度、各维度代表作品与受众互动画像。"""
    items = valid_posts(posts)
    dims = list((radar or {}).get("dimensions") or [])
    if not dims:
        from .radar import compute_radar
        dims = compute_radar(profile, posts, metrics)["dimensions"]
    ranked = sorted(dims, key=lambda d: d.get("score", 0), reverse=True)
    strengths = [d for d in ranked if d.get("score", 0) >= 60][:3]
    weaknesses = [d for d in ranked if d.get("score", 0) < 60][-3:]
    weaknesses.sort(key=lambda d: d.get("score", 0))
    evidence = {}
    for d in dims:
        key = str(d.get("key"))
        evidence[key] = {
            "label": d.get("label"),
            "score": d.get("score"),
            "posts": _dim_evidence_posts(items, key),
        }
    return {
        "strengths": [{"key": d["key"], "label": d["label"], "score": d["score"],
                        "evidence": d.get("evidence")} for d in strengths],
        "weaknesses": [{"key": d["key"], "label": d["label"], "score": d["score"],
                         "evidence": d.get("evidence")} for d in weaknesses],
        "dimension_evidence": evidence,
        "audience_profile": _audience_profile(items),
        "has_data": bool(items) or bool(metrics),
    }
