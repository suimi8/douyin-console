# -*- coding: utf-8 -*-
"""电商带货与数据洞察套件 (commerce.insights.suite)。

四合一整合：
- 直播小黄车全量商品销量排行与带货分析 (live.cart.ranker)
- 智能直播与作品全维度 AI 诊断周报 (ai.analytics.report)
- 全网爆款热点与创作灵感雷达 (trending.discover)
- 16688 商家与自动供货对接 (merchant.16688)
"""
from __future__ import annotations

import asyncio
from typing import Any, Dict

from .merchant_16688 import Plugin as Merchant16688Plugin


class CommerceInsightsSuitePlugin:
    """统一承载电商小黄车排行、AI 复盘、热点灵感与 16688 供货对接。"""

    def __init__(self, ctx: Any):
        self.ctx = ctx
        self._merchant = Merchant16688Plugin(ctx)
        self.ctx.log("commerce.insights.suite 四合一电商洞察套件初始化完成")

    def on_load(self) -> None:
        self._merchant.on_load()

    def on_enable(self) -> None:
        self._merchant.on_enable()

    def on_disable(self) -> None:
        self._merchant.on_disable()

    def on_unload(self) -> None:
        self.ctx.log("commerce.insights.suite 已卸载")

    async def run(self) -> None:
        while True:
            try:
                await asyncio.sleep(60)
            except asyncio.CancelledError:
                break

    def on_room_sample(self, _ev: Any) -> None:
        return None

    def on_ai_report(self, _ev: Any) -> None:
        return None

    # ---------------------------------------------------------------- 16688 声明式面板数据源
    async def kpi_status(self, ctx: Any = None) -> Dict[str, Any]:
        return await self._merchant.kpi_status(ctx)

    async def kpi_balance(self, ctx: Any = None) -> Dict[str, Any]:
        return await self._merchant.kpi_balance(ctx)

    def form_values(self, ctx: Any = None) -> Dict[str, Any]:
        return self._merchant.form_values(ctx)

    async def goods_rows(self, ctx: Any = None) -> Any:
        return await self._merchant.goods_rows(ctx)

    def __getattr__(self, name: str) -> Any:
        if hasattr(self._merchant, name):
            return getattr(self._merchant, name)
        raise AttributeError(name)


Plugin = CommerceInsightsSuitePlugin


def create_plugin(ctx: Any) -> CommerceInsightsSuitePlugin:
    return CommerceInsightsSuitePlugin(ctx)
