# -*- coding: utf-8 -*-
"""综合评判输入组装（纯函数、离线可测）。

把 profile（粉丝/获赞/作品数/关注）+ 核心指标 + 逐作品字段
（类型/点赞/评论/分享/收藏/播放/互动均值/发布时间/文案）组装成
供 LLM 评判的输入 payload，含去重与数据质量标注。
复用 creator_metrics / _util 的口径（字段别名、互动定义）。
"""
from __future__ import annotations

from datetime import timezone
from typing import Any, Mapping, Sequence

from ..creator_metrics import normalize_posts, normalize_profile
from ._util import num, pick, post_date, post_engagement, post_views


def _caption(post: Mapping[str, Any], limit: int = 200) -> str:
    raw = post.get("desc", post.get("caption", post.get("title", "")))
    return str(raw or "").strip()[:limit]


def build_judge_payload(profile: Mapping[str, Any] | None,
                        posts: Sequence[Mapping[str, Any]] | None,
                        metrics: Mapping[str, Any] | None = None,
                        window_days: int = 30) -> dict[str, Any]:
    """组装综合评判输入 payload（JSON 友好，纯函数不修改输入）。"""
    profile = normalize_profile(profile)
    metrics = metrics if isinstance(metrics, Mapping) else {}
    unique, duplicates = normalize_posts(posts)
    duplicates = duplicates or int(metrics.get('duplicates_removed') or 0)

    avg_eng = num((metrics.get("averages") or {}).get("engagement"))
    items: list[dict[str, Any]] = []
    quality = {"missing_views": 0, "missing_publish_time": 0,
               "missing_caption": 0, "unknown_type": 0}
    for p in unique:
        date = post_date(p)
        if date is None:
            quality["missing_publish_time"] += 1
        views = post_views(p)
        if views <= 0:
            quality["missing_views"] += 1
        if not _caption(p):
            quality["missing_caption"] += 1
        kind = p["type"]
        if kind == "unknown":
            quality["unknown_type"] += 1
        eng = post_engagement(p)
        items.append({
            "id": str(p.get("aweme_id", p.get("id", "")) or ""),
            "type": kind,
            "likes": pick(p, "likes", "like_count", "digg_count"),
            "comments": pick(p, "comments", "comment_count"),
            "shares": pick(p, "shares", "share_count"),
            "collects": pick(p, "collects", "收藏", "collect_count"),
            "views": views,
            "engagement": eng,
            "engagement_vs_avg": (eng / avg_eng) if avg_eng > 0 else None,
            "publish_time": date.astimezone(timezone.utc).isoformat() if date else None,
            "caption": _caption(p),
        })

    averages = metrics.get("averages") or {}
    medians = metrics.get("medians") or {}
    content_mix = metrics.get("content_mix") or {}
    notes: list[str] = []
    if unique and quality["missing_views"] >= len(unique):
        notes.append("作品级播放量缺失，engagement_rate 以粉丝数为分母（口径降级）")
    if duplicates:
        notes.append("已按作品 ID/文案+时间去重 %d 条" % duplicates)

    return {
        "profile": {
            "nickname": profile["nickname"],
            "followers": num(profile["followers"]),
            "total_likes": num(profile["likes"]),
            "post_count": num(profile["post_count"]),
            "following": num(profile["following"]),
        },
        "core_metrics": {
            "window_days": num(metrics.get("window_days", window_days)),
            "post_count": num(metrics.get("post_count", len(unique))),
            "avg_likes": num(averages.get("likes")),
            "median_likes": num(medians.get("likes")),
            "avg_comments": num(averages.get("comments")),
            "avg_shares": num(averages.get("shares")),
            "avg_collects": (num(content_mix.get("avg_collects"))
                             if content_mix.get("avg_collects") is not None
                             else (num(averages.get("collects"))
                                   if averages.get("collects") is not None
                                   else None)),
            "avg_views": num(averages.get("views")),
            "avg_engagement": num(averages.get("engagement")),
            "median_engagement": num(medians.get("engagement")),
            "engagement_rate": num(metrics.get("engagement_rate")),
            "viral_rate": num(metrics.get("viral_rate")),
            "posts_per_day": num(metrics.get("posts_per_day")),
            "content_mix": {
                "video_ratio": num(content_mix.get("video_ratio")),
                "image_ratio": num(content_mix.get("image_ratio")),
            },
        },
        "posts": items,
        "data_quality": {
            "total_input_posts": len(unique) + duplicates,
            "deduplicated_posts": len(unique),
            "duplicates_removed": duplicates,
            "quality_flags": quality,
            "notes": notes,
        },
    }
