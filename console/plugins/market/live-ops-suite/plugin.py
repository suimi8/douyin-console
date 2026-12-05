# -*- coding: utf-8 -*-
"""直播全能运维套件 (live.ops.suite)。

五合一整合：
- 直播伴侣免装推流 (live.direct.push)
- 直播自动录制切片 (live.recorder)
- 直播人气榜投屏与 TTS 播报 (live.rank.cast)
- 直播间弹幕抽奖与守护 (danmaku.lottery)
- 企业微信 / 飞书 / Telegram 开播告警机器人 (live.webhook.bot)
"""
from __future__ import annotations

import asyncio
from typing import Any, Dict

from .danmaku_lottery import DanmakuLotteryPlugin
from .webhook_bot import LiveWebhookBotPlugin


class LiveOpsSuitePlugin:
    """统一承载直播间推流、录制、人气榜、弹幕抽奖与告警推送。"""

    def __init__(self, ctx: Any):
        self.ctx = ctx
        self._lottery = DanmakuLotteryPlugin(ctx)
        self._webhook = LiveWebhookBotPlugin(ctx)
        self.ctx.log("live.ops.suite 五合一直播运维套件初始化完成")

    # ---------------------------------------------------------------- 生命周期
    def on_load(self) -> None:
        for mod in (self._lottery, self._webhook):
            fn = getattr(mod, "on_load", None)
            if callable(fn):
                fn()

    def on_enable(self) -> None:
        for mod in (self._lottery, self._webhook):
            fn = getattr(mod, "on_enable", None)
            if callable(fn):
                fn()

    def on_disable(self) -> None:
        for mod in (self._lottery, self._webhook):
            fn = getattr(mod, "on_disable", None)
            if callable(fn):
                fn()

    def on_unload(self) -> None:
        for mod in (self._lottery, self._webhook):
            fn = getattr(mod, "on_unload", None)
            if callable(fn):
                fn()

    async def run(self) -> None:
        """并行运行弹幕抽奖倒计时守护与告警推送冷却清理循环。"""
        tasks = []
        for mod in (self._lottery, self._webhook):
            fn = getattr(mod, "run", None)
            if callable(fn):
                tasks.append(asyncio.create_task(fn()))
        if not tasks:
            while True:
                await asyncio.sleep(30)
        try:
            await asyncio.gather(*tasks)
        except asyncio.CancelledError:
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            return

    # ---------------------------------------------------------------- 事件监听
    def on_room_danmaku(self, ev: Any) -> None:
        fn = getattr(self._lottery, "on_room_danmaku", None)
        if callable(fn):
            fn(ev)

    def on_room_sample(self, ev: Any) -> None:
        for mod in (self._lottery, self._webhook):
            fn = getattr(mod, "on_room_sample", None)
            if callable(fn):
                try:
                    fn(ev)
                except Exception:
                    pass

    def on_room_lottery(self, ev: Any) -> None:
        fn = getattr(self._lottery, "on_room_lottery", None)
        if callable(fn):
            fn(ev)

    def on_alert_fired(self, ev: Any) -> None:
        fn = getattr(self._webhook, "on_alert_fired", None)
        if callable(fn):
            fn(ev)

    def on_room_rank(self, _ev: Any) -> None:
        return None

    def on_rank_changed(self, _ev: Any) -> None:
        return None

    # ---------------------------------------------------------------- Webhook 声明式面板数据源
    def kpi_pushed_count(self) -> Dict[str, Any]:
        return self._webhook.kpi_pushed_count()

    def kpi_bot_status(self) -> Dict[str, Any]:
        return self._webhook.kpi_bot_status()

    def webhook_config_form(self) -> Dict[str, Any]:
        return self._webhook.webhook_config_form()

    def bot_event_logs(self) -> Dict[str, Any]:
        return self._webhook.bot_event_logs()

    # ---------------------------------------------------------------- 弹幕抽奖全部动作透传
    def __getattr__(self, name: str) -> Any:
        if hasattr(self._lottery, name):
            return getattr(self._lottery, name)
        if hasattr(self._webhook, name):
            return getattr(self._webhook, name)
        raise AttributeError(name)


Plugin = LiveOpsSuitePlugin


def create_plugin(ctx: Any) -> LiveOpsSuitePlugin:
    return LiveOpsSuitePlugin(ctx)
