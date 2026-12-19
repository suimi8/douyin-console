# -*- coding: utf-8 -*-
"""AI 自动剪辑工坊官方全局插件 (video.auto.editor)。

提供全平台共享的剪辑工程、异步任务队列与 FFmpeg 编码能力总览 KPI，
完整交互工作台由宿主 ``/api/auto_edit/*`` 路由与前端剪辑工坊承载。
"""
from __future__ import annotations

import asyncio
from typing import Any, Dict


class VideoAutoEditorPlugin:
    """AI 自动剪辑工坊生命周期与总览 KPI 插件。"""

    def __init__(self, ctx: Any):
        self.ctx = ctx
        self._enabled = False
        self.ctx.log("video.auto.editor AI 自动剪辑工坊初始化完成")

    def on_load(self) -> None:
        self.ctx.log("on_load: video.auto.editor 已装载")

    def on_enable(self) -> None:
        self._enabled = True
        self.ctx.log("on_enable: video.auto.editor 已启用")

    def on_disable(self) -> None:
        self._enabled = False
        self.ctx.log("on_disable: video.auto.editor 已停用")

    def on_unload(self) -> None:
        self._enabled = False
        self.ctx.log("on_unload: video.auto.editor 资源已释放")

    async def run(self) -> None:
        while True:
            try:
                await asyncio.sleep(30)
            except asyncio.CancelledError:
                break

    def _query_count(self, sql: str) -> int:
        try:
            rows = self.ctx.store_query(sql)
            if rows and isinstance(rows, list):
                first = rows[0]
                if isinstance(first, dict):
                    val = next(iter(first.values()), 0)
                    return int(val or 0)
        except Exception:
            return 0
        return 0

    def kpi_projects(self) -> Dict[str, Any]:
        total = self._query_count("SELECT COUNT(*) AS cnt FROM auto_edit_projects")
        done = self._query_count(
            "SELECT COUNT(*) AS cnt FROM auto_edit_projects "
            "WHERE status IN ('rendered', 'done', 'completed')"
        )
        return {
            "value": total,
            "hint": f"已完成渲染 {done} 个工程（严格按租户隔离）",
        }

    def kpi_jobs(self) -> Dict[str, Any]:
        active = self._query_count(
            "SELECT COUNT(*) AS cnt FROM auto_edit_jobs "
            "WHERE status IN ('queued', 'running')"
        )
        total = self._query_count("SELECT COUNT(*) AS cnt FROM auto_edit_jobs")
        return {
            "value": f"{active} 运行中" if active > 0 else "空闲",
            "hint": f"累计历史分析/渲染任务 {total} 次",
        }

    def kpi_encoder(self) -> Dict[str, Any]:
        try:
            from console import ffmpeg_utils

            info = ffmpeg_utils.detect_video_encoders()
            preferred = str(info.get("preferred") or "libx264")
            has_ff = bool(info.get("ffmpeg"))
            encoders = info.get("encoders") or {}
            avail = [k for k, v in encoders.items() if v]
            if not has_ff:
                return {
                    "value": "未检测到 FFmpeg",
                    "hint": "请安装 FFmpeg 或配置 DY_FFMPEG 环境变量",
                }
            return {
                "value": preferred,
                "hint": f"可用编码器: {', '.join(avail) if avail else preferred}",
            }
        except Exception as exc:
            return {"value": "待探测", "hint": str(exc)[:80]}

    def guide_markdown(self) -> Dict[str, Any]:
        return {
            "markdown": (
                "### AI 自动剪辑工坊 (video.auto.editor)\n\n"
                "- **多源素材接入**：支持全平台统一素材库（视频/音频）、直播录制切片与内置 BGM。\n"
                "- **智能分析与文字驱动剪辑**：ASR 逐词时间戳 + AI 高光编排，勾选删除台词即可实时更新 EDL 时间线。\n"
                "- **全平台构图与安全区字幕**：支持横屏转 9:16 竖屏（高斯模糊背景 / 三段式标题横幅）与 UTF-8 BOM 逐词高亮 ASS 字幕。\n"
                "- **双档渲染与秒级预览**：先出 `proxy_540p` 代理视频流畅预览（HTTP Range 206），确认后再导出 `master_1080p` 归档至素材库。\n"
            )
        }

    def status(self) -> Dict[str, Any]:
        return {
            "ok": True,
            "plugin_id": "video.auto.editor",
            "enabled": self._enabled,
            "projects": self.kpi_projects(),
            "jobs": self.kpi_jobs(),
            "encoder": self.kpi_encoder(),
        }
