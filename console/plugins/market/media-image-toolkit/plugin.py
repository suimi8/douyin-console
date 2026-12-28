# -*- coding: utf-8 -*-
"""全局图片批处理工坊插件 (media.image.toolkit)。

提供统一素材库图片规模与本机 Pillow 引擎能力总览 KPI，
交互工作台由宿主 ``/api/image_toolkit/*`` 路由与前端 ``ImageToolkitWorkbench`` 承载。
"""
from __future__ import annotations

import asyncio
from typing import Any, Dict


class MediaImageToolkitPlugin:
    """全局图片批处理工坊生命周期与总览 KPI 插件。"""

    def __init__(self, ctx: Any):
        self.ctx = ctx
        self._enabled = False
        self.ctx.log("media.image.toolkit 全局图片批处理工坊初始化完成")

    def on_load(self) -> None:
        self.ctx.log("on_load: media.image.toolkit 已装载")

    def on_enable(self) -> None:
        self._enabled = True
        self.ctx.log("on_enable: media.image.toolkit 已启用")

    def on_disable(self) -> None:
        self._enabled = False
        self.ctx.log("on_disable: media.image.toolkit 已停用")

    def on_unload(self) -> None:
        self._enabled = False
        self.ctx.log("on_unload: media.image.toolkit 资源已释放")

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

    def kpi_assets(self) -> Dict[str, Any]:
        total = self._query_count(
            "SELECT COUNT(*) AS cnt FROM media_assets WHERE kind = 'image'"
        )
        processed = self._query_count(
            "SELECT COUNT(*) AS cnt FROM media_assets "
            "WHERE kind = 'image' AND source = 'image_toolkit'"
        )
        return {
            "value": total,
            "hint": f"其中经图片工坊批处理归档 {processed} 张（按租户严格隔离）",
        }

    def kpi_capabilities(self) -> Dict[str, Any]:
        try:
            from console import image_toolkit

            caps = image_toolkit.get_capabilities()
            if not caps.get("pillow_available"):
                return {
                    "value": "未安装 Pillow",
                    "hint": "请在虚拟环境安装 Pillow 以启用本地图片批处理",
                }
            ver = str(caps.get("pillow_version") or "ready")
            fmts = ", ".join(caps.get("supported_formats") or [])
            return {
                "value": f"Pillow {ver}",
                "hint": f"支持格式: {fmts} | 目标 KB 二分压缩 + 平铺水印 + 调色",
            }
        except Exception as exc:
            return {"value": "待探测", "hint": str(exc)[:80]}

    def guide_markdown(self) -> Dict[str, Any]:
        return {
            "markdown": (
                "### 全局图片批处理工坊 (media.image.toolkit)\n\n"
                "- **统一素材库直连**：直接勾选当前账号租户下的图片素材，无需重复下载再上传。\n"
                "- **调色微调**：支持亮度、对比度、饱和度、锐度、冷暖色温滑块及 5 套商业调色预设。\n"
                "- **单点 / 平铺水印**：支持自定义文字、位置、透明度、旋转角度、字号与平铺间距。\n"
                "- **体积预估与目标 KB 压缩**：支持 JPEG/PNG/WEBP 转换、最大宽度等比缩放，以及二分搜索最优质量逼近目标 KB。\n"
                "- **SHA-256 防重入库**：批量处理结果写回统一素材库时自动按内容哈希去重，避免冗余占用。\n"
            )
        }

    def status(self) -> Dict[str, Any]:
        return {
            "ok": True,
            "plugin_id": "media.image.toolkit",
            "enabled": self._enabled,
            "assets": self.kpi_assets(),
            "capabilities": self.kpi_capabilities(),
        }
