# -*- coding: utf-8 -*-
"""六维能力雷达模型：基于 metrics 加权归一化到 0-100。

维度：传播影响力 / 内容质量 / 互动表现 / 商业价值 / 粉丝忠诚度 / 成长潜力
纯函数、离线可测，每个维度输出得分与证据说明。
"""
from __future__ import annotations

from typing import Any, Mapping, Sequence

from ._util import log_score, num, post_date, post_engagement, ratio, valid_posts

# 对数标尺的满分锚点（量级基准）
_ANCHOR_VIEWS = 1_000_000.0
_ANCHOR_LIKES = 100_000.0
_ANCHOR_COMMENTS = 10_000.0
_ANCHOR_FOLLOWERS = 1_000_000.0

DIMENSIONS = ("reach", "quality", "interaction", "commerce", "loyalty", "growth")

_LABELS = {
    "reach": "传播影响力",
    "quality": "内容质量",
    "interaction": "互动表现",
    "commerce": "商业价值",
    "loyalty": "粉丝忠诚度",
    "growth": "成长潜力",
}


def _score_reach(metrics: Mapping[str, Any]) -> tuple[float, str]:
    avg_views = num((metrics.get("averages") or {}).get("views"))
    score = log_score(avg_views, _ANCHOR_VIEWS)
    return score, "篇均播放 %.0f（对数基准 %.0f）" % (avg_views, _ANCHOR_VIEWS)


def _score_quality(metrics: Mapping[str, Any]) -> tuple[float, str]:
    mix = metrics.get("content_mix") or {}
    viral = num(metrics.get("viral_rate"))
    video_ratio = num(mix.get("video_ratio"))
    score = min(100.0, viral * 70.0 + video_ratio * 30.0)
    return score, "爆款率 %.1f%%，视频占比 %.0f%%" % (viral * 100, video_ratio * 100)


def _score_interaction(metrics: Mapping[str, Any]) -> tuple[float, str]:
    avg = metrics.get("averages") or {}
    avg_likes = num(avg.get("likes"))
    avg_comments = num(avg.get("comments"))
    score = min(100.0, 0.6 * log_score(avg_likes, _ANCHOR_LIKES)
                + 0.4 * log_score(avg_comments, _ANCHOR_COMMENTS))
    return score, "篇均点赞 %.0f，篇均评论 %.0f" % (avg_likes, avg_comments)


def _score_commerce(metrics: Mapping[str, Any]) -> tuple[float, str]:
    followers = num(metrics.get("followers"))
    er = num(metrics.get("engagement_rate"))
    fan_score = log_score(followers, _ANCHOR_FOLLOWERS)
    er_score = min(100.0, er * 1000.0)  # 10% 互动率视为满分
    score = min(100.0, 0.5 * fan_score + 0.5 * er_score)
    return score, "粉丝 %.0f，互动率 %.2f%%" % (followers, er * 100)


def _score_loyalty(metrics: Mapping[str, Any]) -> tuple[float, str]:
    followers = num(metrics.get("followers"))
    avg_eng = num((metrics.get("averages") or {}).get("engagement"))
    per_1k = ratio(avg_eng * 1_000.0, followers)  # 篇均每千粉互动
    score = min(100.0, log_score(per_1k * 10.0, 1_000.0))
    return score, "篇均每千粉互动 %.1f" % per_1k


def _score_growth(metrics: Mapping[str, Any], posts: Sequence[Mapping[str, Any]]) -> tuple[float, str]:
    freq = num(metrics.get("posts_per_day"))
    freq_score = min(100.0, freq / 1.0 * 60.0)  # 日更 1 篇即 60 分
    items = [p for p in valid_posts(posts) if post_date(p)]
    items.sort(key=post_date)
    trend_score = 0.0
    if len(items) >= 4:
        half = len(items) // 2
        first = sum(post_engagement(p) for p in items[:half]) / max(1, half)
        second = sum(post_engagement(p) for p in items[half:]) / max(1, len(items) - half)
        if second > first:
            trend_score = 40.0
        elif second == first and first > 0:
            trend_score = 20.0
    score = min(100.0, freq_score + trend_score)
    trend_label = "上升" if trend_score >= 40 else "持平" if trend_score == 20 else "待提升"
    return score, "更新频率 %.2f 篇/天，互动趋势%s" % (freq, trend_label)


def compute_radar(profile: Mapping[str, Any] | None, posts: Sequence[Mapping[str, Any]] | None,
                  metrics: Mapping[str, Any] | None) -> dict[str, Any]:
    """输出六维得分（0-100）+ 证据说明。空输入返回全 0 维度而非报错。"""
    m = dict(metrics) if isinstance(metrics, Mapping) else {}
    if not m.get("followers") and isinstance(profile, Mapping):
        for key in ("followers", "fans", "follower_count"):
            if num(profile.get(key)):
                m["followers"] = num(profile.get(key))
                break
    items = valid_posts(posts)
    scorers = {
        "reach": lambda: _score_reach(m),
        "quality": lambda: _score_quality(m),
        "interaction": lambda: _score_interaction(m),
        "commerce": lambda: _score_commerce(m),
        "loyalty": lambda: _score_loyalty(m),
        "growth": lambda: _score_growth(m, items),
    }
    dimensions = []
    for key in DIMENSIONS:
        raw_score, evidence = scorers[key]()
        score = max(0.0, min(100.0, round(raw_score, 1)))
        dimensions.append({"key": key, "label": _LABELS[key], "score": score, "evidence": evidence})
    overall = round(sum(d["score"] for d in dimensions) / len(dimensions), 1)
    return {"dimensions": dimensions, "overall": overall,
            "has_data": bool(m) or bool(items)}
