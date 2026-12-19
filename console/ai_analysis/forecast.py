# -*- coding: utf-8 -*-
"""趋势预测：按作品时间序列的线性回归 + 移动平均，预测下次发布数据区间。

纯离线计算，输出预测值、置信区间与免责说明；不依赖外网。
"""
from __future__ import annotations

import math
from typing import Any, Mapping, Sequence

from ._util import post_date, post_engagement, post_views, valid_posts


def _linear_fit(ys: list[float]) -> tuple[float, float, float]:
    """最小二乘拟合 y = a + b*i（i 为序号），返回 (a, b, 残差标准差)。"""
    n = len(ys)
    if n == 0:
        return 0.0, 0.0, 0.0
    if n == 1:
        return ys[0], 0.0, 0.0
    xs = list(range(n))
    mx = sum(xs) / n
    my = sum(ys) / n
    denom = sum((x - mx) ** 2 for x in xs)
    b = sum((xs[i] - mx) * (ys[i] - my) for i in range(n)) / denom if denom else 0.0
    a = my - b * mx
    resid = [ys[i] - (a + b * xs[i]) for i in range(n)]
    std = math.sqrt(sum(r * r for r in resid) / max(1, n - 2)) if n > 2 else math.sqrt(sum(r * r for r in resid) / n)
    return a, b, std


def forecast_next(posts: Sequence[Mapping[str, Any]] | None,
                  metric: str = "engagement") -> dict[str, Any]:
    """预测下次发布的 engagement/views 区间（95% 置信）+ 移动平均对照。"""
    items = sorted(
        [(post_date(p), p) for p in valid_posts(posts) if post_date(p) is not None],
        key=lambda x: x[0],
    )
    series = [post_engagement(p) for _dt, p in items]
    views_series = [post_views(p) for _dt, p in items]
    n = len(series)
    disclaimer = ("本预测基于历史作品的简单线性回归与移动平均，仅供趋势参考，"
                   "不构成任何发布效果保证；样本越小不确定性越大。")
    if n < 3:
        return {"ok": False, "reason": "样本不足（需至少 3 篇带时间戳作品）",
                "sample_count": n, "metric": metric, "disclaimer": disclaimer}

    def _predict(ys: list[float]) -> dict[str, Any]:
        a, b, std = _linear_fit(ys)
        pred = max(0.0, a + b * n)
        margin = 1.96 * std
        ma3 = sum(ys[-3:]) / 3
        return {
            "predicted": round(pred, 1),
            "lower": round(max(0.0, pred - margin), 1),
            "upper": round(pred + margin, 1),
            "trend": "up" if b > 0.05 * (sum(ys) / n or 1) else "down" if b < -0.05 * (sum(ys) / n or 1) else "flat",
            "slope": round(b, 2),
            "moving_avg_3": round(ma3, 1),
        }

    return {
        "ok": True,
        "metric": metric,
        "sample_count": n,
        "engagement": _predict(series),
        "views": _predict(views_series),
        "method": "最小二乘线性回归 + 3 点移动平均",
        "confidence": "95%",
        "disclaimer": disclaimer,
    }