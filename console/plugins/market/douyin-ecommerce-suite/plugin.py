# -*- coding: utf-8 -*-
"""抖店商品与千川投流套件 (douyin.ecommerce.suite)。

严格限定于抖音平台（platform="douyin"），持久化逻辑位于 ``console.ecommerce_suite``，
路由位于 ``console.routes.ecommerce_suite``，本插件入口保持零高危导入以通过 AST 审计。
"""
from __future__ import annotations

from typing import Any, Dict

from console import ecommerce_suite as es


class DouyinEcommerceSuitePlugin:
    """抖音小店商品库、挂车配额与巨量千川投流复盘插件。"""

    def __init__(self, ctx: Any):
        self.ctx = ctx
        self._enabled = False
        self._owner_hint = str(getattr(ctx, "owner_id", "") or "admin")
        if hasattr(ctx, "log"):
            ctx.log("douyin.ecommerce.suite 抖店与千川套件初始化完成")

    def on_load(self) -> None:
        if hasattr(self.ctx, "log"):
            self.ctx.log("douyin.ecommerce.suite loaded")

    def on_enable(self) -> None:
        self._enabled = True
        if hasattr(self.ctx, "log"):
            self.ctx.log("douyin.ecommerce.suite enabled")

    def on_disable(self) -> None:
        self._enabled = False
        if hasattr(self.ctx, "log"):
            self.ctx.log("douyin.ecommerce.suite disabled")

    def on_unload(self) -> None:
        self._enabled = False

    def kpi_products(self) -> Dict[str, Any]:
        try:
            report = es.compute_coverage_report(self._owner_hint)
            return {
                "value": int(report.get("total_products", 0)),
                "hint": (
                    f"在售 {report.get('total_on_sale_skus', 0)} 个，"
                    f"千川覆盖率 {report.get('coverage_rate', 0)}%"
                ),
            }
        except Exception:
            return {"value": 0, "hint": "暂无商品数据，请在工作台导入 CSV"}

    def kpi_qianchuan(self) -> Dict[str, Any]:
        try:
            report = es.compute_coverage_report(self._owner_hint)
            return {
                "value": float(report.get("overall_roi", 0.0)),
                "hint": (
                    f"计划 {report.get('total_plans', 0)} 条 | "
                    f"总消耗 ¥{report.get('total_spend_yuan', 0)} | "
                    f"GMV ¥{report.get('total_gmv_yuan', 0)}"
                ),
            }
        except Exception:
            return {"value": 0.0, "hint": "暂无千川计划数据"}

    def guide_markdown(self) -> Dict[str, Any]:
        return {
            "markdown": (
                "### 🛒 抖店商品与千川投流套件（抖音专属）\n\n"
                "- **抖店商品库与挂车规则**：支持 CSV 批量导入商品 SKU、缺货/下架自动兜底匹配备用商品，以及按达人粉丝量分档计算每日挂车配额。\n"
                "- **巨量千川投流与 ROI 复盘**：管理多千川广告主账户与投流计划、自动核查在售 SKU 投流覆盖缺口，并支持两份 CSV 导出表对比消耗与 ROI 变化。"
            )
        }


Plugin = DouyinEcommerceSuitePlugin


def create_plugin(ctx: Any) -> DouyinEcommerceSuitePlugin:
    return DouyinEcommerceSuitePlugin(ctx)
