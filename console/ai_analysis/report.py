# -*- coding: utf-8 -*-
"""AI 报告摘要：把雷达/CES/诊断/题材/发布建议/预测组装成结构化中文诊断报告。

预留可选 LLM 接口：llm_summary 直接传入，或 llm_call 回调生成；
未配置或调用失败时回退模板文本，不强依赖外网。
"""
from __future__ import annotations

import time
from typing import Any, Callable, Mapping, Sequence

from .ces import compute_ces
from .diagnosis import diagnose
from .forecast import forecast_next
from .radar import compute_radar
from .schedule import compute_schedule
from .topic_cluster import cluster_topics

DISCLAIMER = ("本报告由 AI 基于历史快照数据自动生成，仅代表统计意义上的参考结论，"
              "不构成任何运营或投资建议；数据可能存在采集延迟或缺失。")


def _template_summary(radar: Mapping[str, Any], ces: Mapping[str, Any],
                      diag: Mapping[str, Any]) -> str:
    if not radar.get("has_data"):
        return "当前无可用作品数据，暂无法生成诊断结论，请先采集博主作品。"
    overall = radar.get("overall", 0.0)
    strengths = "、".join(d.get("label", "") for d in (diag.get("strengths") or [])) or "暂无"
    weaknesses = "、".join(d.get("label", "") for d in (diag.get("weaknesses") or [])) or "暂无"
    return ("该博主综合能力得分 %.1f 分（满分 100）。优势维度：%s；短板维度：%s。"
            "综合反馈指数（CES）为 %.1f 分，窗口内共产生 %d 次互动。"
            "建议优先补强短板维度，并延续优势题材与最佳发布时段。"
            % (overall, strengths, weaknesses,
               ces.get("score", 0.0), int(ces.get("total_interactions", 0))))


def build_report(profile: Mapping[str, Any] | None,
                 posts: Sequence[Mapping[str, Any]] | None,
                 metrics: Mapping[str, Any] | None = None,
                 window_days: int = 30,
                 llm_summary: str | None = None,
                 llm_call: Callable[[str], str] | None = None) -> dict[str, Any]:
    """组装完整结构化报告 JSON（总览/雷达/CES/诊断/题材/发布建议/预测/免责声明）。"""
    radar = compute_radar(profile, posts, metrics)
    ces = compute_ces(posts, metrics)
    diag = diagnose(profile, posts, metrics, radar)
    topics = cluster_topics(posts)
    schedule = compute_schedule(posts)
    forecast = forecast_next(posts)

    template_text = _template_summary(radar, ces, diag)
    summary = llm_summary
    source = "template"
    if summary is None and llm_call is not None:
        try:
            candidate = llm_call(template_text)
            if isinstance(candidate, str) and candidate.strip():
                summary = candidate
                source = "llm"
        except Exception:
            summary = None
    if not summary:
        summary = template_text
    elif llm_summary:
        source = "llm"

    return {
        "generated_at": time.time(),
        "window_days": window_days,
        "overview": {
            "nickname": (profile or {}).get("nickname") or (profile or {}).get("name") or "",
            "followers": (profile or {}).get("followers") or (profile or {}).get("fans") or 0,
            "post_count": (metrics or {}).get("post_count", len([p for p in (posts or []) if isinstance(p, Mapping)])),
            "overall_score": radar.get("overall", 0.0),
            "ces_score": ces.get("score", 0.0),
            "summary": summary,
            "summary_source": source,
        },
        "radar": radar,
        "ces": ces,
        "diagnosis": diag,
        "topics": topics,
        "schedule": schedule,
        "forecast": forecast,
        "disclaimer": DISCLAIMER,
    }
