# -*- coding: utf-8 -*-
"""抖音私域互动获客套件 (douyin.engagement.suite)。

二合一整合：
- 直播间在线观众获客与批量私信 (live.audience.messenger)
- 评论区 AI 智能互动机器人 (comment.ai.bot)
"""
from __future__ import annotations

import asyncio
from typing import Any, Dict

from .audience_messenger import LiveAudienceMessengerPlugin


class DouyinEngagementSuitePlugin:
    """统一承载直播间在线观众采集群发私信与作品评论区 AI 互动。"""

    def __init__(self, ctx: Any):
        self.ctx = ctx
        self._audience = LiveAudienceMessengerPlugin(ctx)
        self.ctx.log("douyin.engagement.suite 二合一抖音私域互动套件初始化完成")

    def on_load(self) -> None:
        self._audience.on_load()

    def on_enable(self) -> None:
        self._audience.on_enable()

    def on_disable(self) -> None:
        self._audience.on_disable()

    def on_unload(self) -> None:
        self._audience.on_unload()

    async def run(self) -> None:
        await self._audience.run()

    def on_room_sample(self, ev: Any) -> None:
        self._audience.on_room_sample(ev)

    def kpi_sent_count(self) -> Dict[str, Any]:
        return {
            "value": int(getattr(self._audience, "sent_count", 0)),
            "hint": "本轮会话累计批量私信触达人数",
        }

    def kpi_audience_cached(self) -> Dict[str, Any]:
        return {
            "value": len(getattr(self._audience, "last_audience", []) or []),
            "hint": f"最近房间: {(getattr(self._audience, 'last_room_info', {}) or {}).get('room_id') or '未采集'}",
        }

    def guide_markdown(self) -> Dict[str, Any]:
        return {
            "markdown": (
                "### 🎯 抖音私域互动获客套件\n\n"
                "- **直播间观众私信**：实时抓取 200+ 在线观众，支持按消费等级/粉丝团筛选、个性化宏模板群发与安全演练模式。\n"
                "- **评论区 AI 互动**：结合自定义 Persona 人设智能回复高意向粉丝，支持自动拦截高危词与草稿二次审校。"
            )
        }

    def __getattr__(self, name: str) -> Any:
        if hasattr(self._audience, name):
            return getattr(self._audience, name)
        raise AttributeError(name)


Plugin = DouyinEngagementSuitePlugin


def create_plugin(ctx: Any) -> DouyinEngagementSuitePlugin:
    return DouyinEngagementSuitePlugin(ctx)
