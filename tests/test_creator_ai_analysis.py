# -*- coding: utf-8 -*-
"""console.ai_analysis 离线测试：雷达 / CES / 诊断 / 题材 / 发布建议 / 预测 / 报告。"""
from datetime import datetime, timedelta, timezone

from console.ai_analysis import (build_report, cluster_topics, compute_ces,
                                  compute_radar, compute_schedule, diagnose,
                                  forecast_next)
from console.creator_metrics import compute_creator_metrics

NOW = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)

PROFILE = {"nickname": "测试博主", "followers": 50000, "likes": 1_000_000}


def _post(i, hours_ago, title, likes=100, comments=10, shares=5, collects=3, views=5000):
    return {
        "aweme_id": f"aweme_{i}", "id": f"aweme_{i}", "type": "video",
        "title": title, "likes": likes, "comments": comments,
        "shares": shares, "collects": collects, "views": views,
        "created_at": (NOW - timedelta(hours=hours_ago)).isoformat(),
    }


POSTS = [
    _post(1, 2, "美食探店：这家火锅店太绝了", likes=1000, comments=100, shares=50, collects=30, views=20000),
    _post(2, 26, "美食教程：三分钟早餐", likes=800, comments=80, shares=40, collects=20, views=15000),
    _post(3, 50, "火锅店隐藏吃法", likes=500, comments=50, shares=20, collects=10, views=10000),
    _post(4, 74, "旅行vlog：川西环线", likes=200, comments=20, shares=5, collects=2, views=5000),
    _post(5, 98, "旅行vlog：川西美食", likes=300, comments=30, shares=8, collects=5, views=6000),
]

METRICS = compute_creator_metrics(PROFILE, POSTS, window_days=30)


def test_radar_normalization_and_empty_edges():
    radar = compute_radar(PROFILE, POSTS, METRICS)
    keys = [d["key"] for d in radar["dimensions"]]
    assert keys == ["reach", "quality", "interaction", "commerce", "loyalty", "growth"]
    for d in radar["dimensions"]:
        assert 0.0 <= d["score"] <= 100.0
        assert d["evidence"]
    assert 0.0 <= radar["overall"] <= 100.0

    # 0 粉丝 + 无作品边界：全零但不报错
    empty = compute_radar({}, [], {})
    assert all(d["score"] == 0.0 for d in empty["dimensions"])
    assert empty["overall"] == 0.0
    assert empty["has_data"] is False

    # 满分锚点不越界
    huge = compute_radar({"followers": 10_000_000},
                         [_post(99, 1, "爆款", likes=10_000_000, comments=1_000_000,
                                shares=100_000, collects=100_000, views=100_000_000)],
                         compute_creator_metrics({"followers": 10_000_000},
                                                 [_post(99, 1, "爆款", likes=10_000_000,
                                                        comments=1_000_000, shares=100_000,
                                                        collects=100_000, views=100_000_000)], 30))
    assert all(d["score"] <= 100.0 for d in huge["dimensions"])


def test_ces_computation():
    ces = compute_ces(POSTS, METRICS)
    total_likes = sum(p["likes"] for p in POSTS)
    total_comments = sum(p["comments"] for p in POSTS)
    total_shares = sum(p["shares"] for p in POSTS)
    total_collects = sum(p["collects"] for p in POSTS)
    assert ces["total_interactions"] == total_likes + total_comments + total_shares + total_collects
    assert 0.0 <= ces["score"] <= 100.0
    assert set(ces["parts"]) == {"likes", "comments", "shares", "collects"}
    assert abs(sum(p["share_pct"] for p in ces["parts"].values()) - 100.0) < 0.5
    assert ces["weighted_total"] > 0

    empty = compute_ces([], {})
    assert empty["score"] == 0.0
    assert empty["total_interactions"] == 0


def test_diagnosis_structure():
    radar = compute_radar(PROFILE, POSTS, METRICS)
    diag = diagnose(PROFILE, POSTS, METRICS, radar)
    assert set(diag) >= {"strengths", "weaknesses", "dimension_evidence", "audience_profile", "has_data"}
    assert diag["has_data"] is True
    # 证据作品结构：aweme_id + 标题 + 关键数据
    for key, ev in diag["dimension_evidence"].items():
        assert ev["posts"]
        for ref in ev["posts"]:
            assert ref["aweme_id"].startswith("aweme_")
            assert "title" in ref and "engagement" in ref
    audience = diag["audience_profile"]
    assert audience["sampled_posts"] == len(POSTS)
    assert audience["peak_hours"]
    assert audience["concentration"]["level"] in ("high", "medium", "low")

    # 空输入：结构完整、无报错
    empty = diagnose({}, [], {})
    assert empty["has_data"] is False
    assert empty["audience_profile"]["sampled_posts"] == 0


def test_topic_cluster():
    topics = cluster_topics(POSTS)
    assert topics["has_data"] is True
    assert topics["cluster_count"] >= 1
    # 「火锅」出现在两篇标题里，应形成簇（2-gram 含「火锅」）
    all_topic_names = [c["topic"] for c in topics["clusters"]]
    assert any("火锅" in t for t in all_topic_names)
    for c in topics["clusters"]:
        assert c["post_count"] >= 1
        assert c["avg_engagement"] >= 0
    high = topics["high_performance"]
    low = topics["low_performance"]
    if high and low:
        assert high[0]["avg_engagement"] >= low[0]["avg_engagement"]

    empty = cluster_topics([])
    assert empty["has_data"] is False
    assert empty["clusters"] == []


def test_schedule_recommendation():
    schedule = compute_schedule(POSTS)
    assert schedule["has_data"] is True
    assert schedule["sampled_posts"] == len(POSTS)
    assert schedule["recommended_windows"]
    assert schedule["best_window"] is not None
    # 推荐窗口应为互动率最高的时段
    candidates = [r for r in schedule["hour_slots"] if r["post_count"] >= 2]
    best = max(candidates, key=lambda r: r["engagement_rate"])
    assert schedule["best_window"]["key"] == best["key"]
    assert schedule["weekday_slots"]

    empty = compute_schedule([])
    assert empty["has_data"] is False
    assert "晚间" in empty["recommended_windows"][0]  # 通用建议回退


def test_forecast_output():
    forecast = forecast_next(POSTS)
    assert forecast["ok"] is True
    assert forecast["sample_count"] == len(POSTS)
    for series in (forecast["engagement"], forecast["views"]):
        assert series["lower"] <= series["predicted"] <= series["upper"]
        assert series["trend"] in ("up", "down", "flat")
        assert series["moving_avg_3"] >= 0
    assert forecast["confidence"] == "95%"
    assert "免责" in forecast["disclaimer"] or "参考" in forecast["disclaimer"]

    short = forecast_next(POSTS[:2])
    assert short["ok"] is False
    assert "样本不足" in short["reason"]


def test_report_assembly():
    report = build_report(PROFILE, POSTS, METRICS, window_days=30)
    for section in ("overview", "radar", "ces", "diagnosis", "topics",
                    "schedule", "forecast", "disclaimer"):
        assert section in report, f"缺少分节: {section}"
    assert report["overview"]["nickname"] == "测试博主"
    assert report["overview"]["summary_source"] == "template"
    assert "综合能力得分" in report["overview"]["summary"]
    assert report["disclaimer"]

    # LLM 回调：正常注入 + 异常回退
    llm_report = build_report(PROFILE, POSTS, METRICS, llm_summary="LLM 定制摘要")
    assert llm_report["overview"]["summary"] == "LLM 定制摘要"
    assert llm_report["overview"]["summary_source"] == "llm"
    fallback = build_report(PROFILE, POSTS, METRICS, llm_call=lambda _t: (_ for _ in ()).throw(RuntimeError("boom")))
    assert fallback["overview"]["summary_source"] == "template"

    empty_report = build_report(None, [], None)
    assert "无可用作品数据" in empty_report["overview"]["summary"]
