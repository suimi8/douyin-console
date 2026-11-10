# -*- coding: utf-8 -*-
"""16688 开放平台插件入口。

实现 schema 驱动的 UI data sources:
- kpi_status: 网关接入与凭证配置状态
- kpi_balance: 实时商户钱包余额
- form_values: 网关、app_id、secret 默认表单值
- goods_rows: 16688 商品列表行
"""
from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional
from console.merchant_16688 import Client16688, DEFAULT_GATEWAY

logger = logging.getLogger("plugin.merchant_16688")


class Plugin:
    """16688 商家与自动供货对接插件实例。"""

    def __init__(self, ctx: Any):
        self.ctx = ctx
        self._cached_balance: Optional[Dict[str, Any]] = None
        self._cached_goods: List[Dict[str, Any]] = []

    def _get_client(self) -> Client16688:
        cfg = getattr(self.ctx, "config", {}) or {}
        gateway = cfg.get("gateway_url") or DEFAULT_GATEWAY
        app_id = cfg.get("app_id") or ""
        secret = cfg.get("secret") or ""
        return Client16688(gateway_url=gateway, app_id=app_id, secret=secret)

    def on_load(self):
        logger.info("[16688 Plugin] loaded, config=%s", getattr(self.ctx, "config", {}))

    def on_enable(self):
        logger.info("[16688 Plugin] enabled")

    def on_disable(self):
        logger.info("[16688 Plugin] disabled")

    # ================= UI 数据源 =================
    def kpi_status(self, ctx=None) -> Dict[str, Any]:
        """展示接入就绪状态与网关地址。"""
        client = self._get_client()
        if not client.is_configured():
            return {
                "value": "待配置",
                "delta": "请先填写 app_id 与 secret",
                "hint": f"当前网关: {client.gateway_url}",
            }
        
        # 探测网关
        test_res = client.test_connection()
        if test_res.get("ok"):
            return {
                "value": "已连接 (就绪)",
                "delta": f"延迟 {test_res.get('latency_ms')} ms",
                "hint": f"网关正常响应: {client.gateway_url}",
            }
        return {
            "value": "通信异常" if not test_res.get("reachable") else "凭证待验证",
            "delta": test_res.get("msg") or "无法通过鉴权",
            "hint": f"网关: {client.gateway_url}",
        }

    def kpi_balance(self, ctx=None) -> Dict[str, Any]:
        """展示商户钱包余额。"""
        client = self._get_client()
        if not client.is_configured():
            return {"value": "0.00", "hint": "未配置凭证"}

        try:
            res = client.get_balance()
            if res.get("code") == 1 and res.get("data"):
                data = res["data"]
                bal = data.get("balance") or data.get("money") or data.get("wallet") or 0
                return {
                    "value": f"¥{float(bal):.2f}",
                    "hint": "16688 商户可用运营钱包",
                }
            return {
                "value": "--",
                "hint": res.get("msg") or "查询失败",
            }
        except Exception as e:
            return {"value": "0.00", "hint": f"请求失败: {e}"}

    def form_values(self, ctx=None) -> Dict[str, Any]:
        """回填当前已保存的插件配置项。"""
        cfg = getattr(self.ctx, "config", {}) or {}
        return {
            "gateway_url": cfg.get("gateway_url", DEFAULT_GATEWAY),
            "app_id": cfg.get("app_id", ""),
            "secret": cfg.get("secret", ""),
        }

    def goods_rows(self, ctx=None) -> List[Dict[str, Any]]:
        """展示 16688 供货商品列表。"""
        client = self._get_client()
        if not client.is_configured():
            return []

        try:
            res = client.get_goods_list(page_no=1, page_size=20)
            if res.get("code") == 1 and isinstance(res.get("data"), dict):
                items = res["data"].get("list") or res["data"].get("items") or []
                rows = []
                for it in items:
                    rows.append({
                        "goods_no": it.get("goods_no", "--"),
                        "name": it.get("name", "未命名商品"),
                        "price": f"¥{it.get('price', 0)}",
                        "available_quantity": it.get("available_quantity", 0),
                    })
                return rows
        except Exception:
            pass
        return []
