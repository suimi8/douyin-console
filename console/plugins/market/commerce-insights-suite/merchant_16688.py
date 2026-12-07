# -*- coding: utf-8 -*-
"""16688 开放平台插件入口。

实现 schema 驱动的 UI data sources:
- kpi_status: 网关接入与凭证配置状态
- kpi_balance: 实时商户钱包余额
- form_values: 网关、app_id、secret 默认表单值 (绝不回显明文 secret)
- goods_rows: 16688 商品列表行
"""
from __future__ import annotations

import asyncio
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

    def _is_admin_caller(self) -> bool:
        """检查当前调用者是否为系统管理员 (通过安全宿主门面读取 current_user_var)。"""
        actor_fn = getattr(self.ctx, "current_actor", None)
        if callable(actor_fn):
            actor = actor_fn()
        else:
            from console.plugin_host import current_actor_info
            actor = current_actor_info()
        return bool((actor or {}).get("is_admin"))

    def _get_client(self) -> Client16688:
        cfg = getattr(self.ctx, "config", {}) or {}
        gateway = cfg.get("gateway_url") or DEFAULT_GATEWAY
        app_id = cfg.get("app_id") or ""
        secret = cfg.get("secret") or ""
        return Client16688(gateway_url=gateway, app_id=app_id, secret=secret)

    def on_load(self):
        cfg = getattr(self.ctx, "config", {}) or {}
        # HIGH-05: 绝不记录明文 ctx.config (含 secret), 仅记录键名与配置就绪态
        logger.info(
            "[16688 Plugin] loaded, keys=%s, app_id_configured=%s, secret_configured=%s",
            sorted(str(k) for k in cfg.keys()),
            bool(str(cfg.get("app_id") or "").strip()),
            bool(str(cfg.get("secret") or "").strip()),
        )

    def on_enable(self):
        logger.info("[16688 Plugin] enabled")

    def on_disable(self):
        logger.info("[16688 Plugin] disabled")

    # ================= UI 数据源 =================
    async def kpi_status(self, ctx=None) -> Dict[str, Any]:
        """展示接入就绪状态与网关地址 (仅管理员可执行远端连通性探测)。"""
        if not self._is_admin_caller():
            return {
                "value": "仅管理员可见",
                "delta": "",
                "hint": "需要系统管理员权限查看 16688 网关状态",
            }
        client = self._get_client()
        if not client.is_configured():
            return {
                "value": "待配置",
                "delta": "请先填写 app_id 与 secret",
                "hint": f"当前网关: {client.gateway_url}",
            }

        # 在线程池中探测网关，避免阻塞事件循环
        test_res = await asyncio.to_thread(client.test_connection)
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

    async def kpi_balance(self, ctx=None) -> Dict[str, Any]:
        """展示商户钱包余额 (仅管理员可见)。"""
        if not self._is_admin_caller():
            return {"value": "--", "hint": "仅系统管理员可查看商户钱包余额"}

        client = self._get_client()
        if not client.is_configured():
            return {"value": "0.00", "hint": "未配置凭证"}

        try:
            res = await asyncio.to_thread(client.get_balance)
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
        """回填当前已保存的插件配置项 (非管理员返回空; 管理员亦绝不回显明文 secret)。"""
        if not self._is_admin_caller():
            return {}
        cfg = getattr(self.ctx, "config", {}) or {}
        return {
            "gateway_url": cfg.get("gateway_url", DEFAULT_GATEWAY),
            "app_id": cfg.get("app_id", ""),
            "secret": "",
            "secret_configured": bool(str(cfg.get("secret") or "").strip()),
        }

    def action_save_config(
        self,
        gateway_url: str = "",
        app_id: str = "",
        secret: str = "",
        enabled: bool = True,
    ) -> Dict[str, Any]:
        """管理员保存 16688 内存配置: 若提交的 secret 为空则保留已有 secret。"""
        if not self._is_admin_caller():
            return {"ok": False, "error": "仅系统管理员有权修改 16688 对接配置"}
        cur = dict(getattr(self.ctx, "config", {}) or {})
        new_secret = str(secret or "").strip() or str(cur.get("secret") or "").strip()
        updated = {
            **cur,
            "gateway_url": str(gateway_url or cur.get("gateway_url") or DEFAULT_GATEWAY).strip(),
            "app_id": str(app_id if app_id is not None else cur.get("app_id", "")).strip(),
            "secret": new_secret,
            "enabled": 1 if enabled else 0,
        }
        if hasattr(self.ctx, "config"):
            self.ctx.config = updated
        return {
            "ok": True,
            "config": {
                "gateway_url": updated["gateway_url"],
                "app_id": updated["app_id"],
                "secret": "",
                "secret_configured": bool(new_secret),
                "enabled": updated["enabled"],
            },
        }

    async def goods_rows(self, ctx=None) -> List[Dict[str, Any]]:
        """展示 16688 供货商品列表 (仅管理员可见)。"""
        if not self._is_admin_caller():
            return []

        client = self._get_client()
        if not client.is_configured():
            return []

        try:
            res = await asyncio.to_thread(client.get_goods_list, 1, 20)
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
