# -*- coding: utf-8 -*-
"""AI 智能诊断分析模块（纯函数、离线可测）。

参考 BiliPulse 风格洞察工作台：雷达 / CES / 诊断 / 题材聚类 /
发布时间优化 / 趋势预测 / 结构化中文报告。
"""

from .radar import compute_radar
from .ces import compute_ces
from .diagnosis import diagnose
from .topic_cluster import cluster_topics
from .schedule import compute_schedule
from .forecast import forecast_next
from .report import build_report

__all__ = [
    "compute_radar",
    "compute_ces",
    "diagnose",
    "cluster_topics",
    "compute_schedule",
    "forecast_next",
    "build_report",
]
