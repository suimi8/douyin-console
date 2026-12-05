# -*- coding: utf-8 -*-
"""线索雷达与 AI 外呼中心 (growth.outbound.suite)。

二合一整合：
- 网约车线索雷达与私信获客 (lead.growth.radar)
- 网约车司机 CRM & AI 语音外呼 (ai.outbound.bot)
"""
from __future__ import annotations

import asyncio
from typing import Any, Dict


class GrowthOutboundSuitePlugin:
    """统一承载全网线索雷达获客、司机 CRM 与 5 阶段拟人 AI 语音外呼。"""

    def __init__(self, ctx: Any):
        self.ctx = ctx
        cfg = getattr(ctx, "config", {}) or {}
        self.dry_run: bool = bool(cfg.get("dry_run", True))
        self.default_mode: str = str(cfg.get("default_mode") or "simulator")
        self.test_dry_run: bool = bool(cfg.get("test_dry_run", True))
        self.call_window_start: str = str(cfg.get("call_window_start") or "09:00")
        self.call_window_end: str = str(cfg.get("call_window_end") or "20:00")
        self.cooldown_days: int = max(0, int(cfg.get("cooldown_days") if cfg.get("cooldown_days") is not None else 3))
        self.event_hits: int = 0
        self.ctx.log(
            "growth.outbound.suite 初始化完成: dry_run=%s, outbound_mode=%s"
            % (self.dry_run, self.default_mode)
        )

    def on_load(self) -> None:
        self.ctx.log("on_load: 线索雷达与 AI 外呼中心已装载")

    def on_enable(self) -> None:
        self.ctx.log("on_enable: 线索雷达与 AI 外呼闭环已启用")

    def on_disable(self) -> None:
        self.ctx.log("on_disable: 线索雷达与 AI 外呼闭环已停用")

    def on_unload(self) -> None:
        self.ctx.log("on_unload: 资源已释放")

    def on_im_message(self, _ev: Any = None) -> None:
        self.event_hits += 1

    def on_room_danmaku(self, _ev: Any = None) -> None:
        self.event_hits += 1

    async def run(self) -> None:
        while True:
            try:
                await asyncio.sleep(30)
            except asyncio.CancelledError:
                break

    def _query_lead_stats(self) -> Dict[str, int]:
        out = {"total": 0, "dm_inbound": 0, "converted": 0}
        try:
            if hasattr(self.ctx, "store_query"):
                rows = self.ctx.store_query(
                    "SELECT COUNT(*) AS total, "
                    "SUM(CASE WHEN dm_inbound=1 OR reply_status IN ('dm_inbound','converted') THEN 1 ELSE 0 END) AS dm_cnt, "
                    "SUM(CASE WHEN reply_status='converted' THEN 1 ELSE 0 END) AS conv_cnt "
                    "FROM lead_captures"
                )
                if rows:
                    r = rows[0]
                    out["total"] = int(r.get("total") or 0)
                    out["dm_inbound"] = int(r.get("dm_cnt") or 0)
                    out["converted"] = int(r.get("conv_cnt") or 0)
        except Exception:
            pass
        return out

    def kpi_mode(self) -> Dict[str, Any]:
        allow_write = False
        try:
            if hasattr(self.ctx, "read_setting"):
                allow_write = bool(self.ctx.read_setting("security.allow_write", False))
        except Exception:
            allow_write = False
        radar = "测试演练" if self.dry_run else ("实发就绪" if allow_write else "实发待开写闸")
        return {
            "value": f"{radar} / {self.default_mode}",
            "hint": f"线索默认{'演练' if self.dry_run else '实发'} · 外呼模式 {self.default_mode} · 冷却 {self.cooldown_days} 天",
        }

    def kpi_captured(self) -> Dict[str, Any]:
        st = self._query_lead_stats()
        return {
            "value": st["total"],
            "hint": f"私信承接 {st['dm_inbound']} · 已转化 {st['converted']}",
        }

    def kpi_window(self) -> Dict[str, Any]:
        return {
            "value": f"{self.call_window_start}~{self.call_window_end}",
            "hint": "非此时段自动拦截外呼（测试可显式勾选忽略）",
        }

    def guide_markdown(self) -> Dict[str, Any]:
        return {
            "markdown": (
                "### 📡 线索雷达与 AI 外呼中心\n\n"
                "- **线索雷达获客**：全网关键词抓取视频评论与直播弹幕高意向线索，顶部强显切换 `测试演练 / 真实发评` 模式。\n"
                "- **司机 CRM & AI 外呼**：支持 CSV/XLSX 导入脱敏去重、5 阶段拟人 AI 试拨舱，以及 `模拟测试 / 人工坐席 / 外部外呼网关` 一键切换。"
            )
        }


Plugin = GrowthOutboundSuitePlugin


def create_plugin(ctx: Any) -> GrowthOutboundSuitePlugin:
    return GrowthOutboundSuitePlugin(ctx)
