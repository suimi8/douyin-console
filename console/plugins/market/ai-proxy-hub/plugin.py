# -*- coding: utf-8 -*-
"""AI 反代网关中心插件 (ai.proxy.hub)。

四合一整合：
- Claude 反代网关 (claude.free.proxy)
- Mistral 反代网关 (mistral.pool.proxy)
- DeepSeek 反代网关 (deepseek.web.proxy)
- Muse 多模态反代网关 (muse.pool.proxy / muse2api)
"""
from __future__ import annotations

import asyncio
from typing import Any, Dict


class AIProxyHubPlugin:
    """统一管理 Claude / Mistral / DeepSeek / Muse 四大反代引擎的生命周期与监控指标。"""

    def __init__(self, ctx: Any):
        self.ctx = ctx
        self.ctx.log("ai.proxy.hub 四合一 AI 反代网关中心初始化完成")

    def on_load(self) -> None:
        self.ctx.log("on_load: ai.proxy.hub 已装载")

    def on_enable(self) -> None:
        self.ctx.log("on_enable: ai.proxy.hub 已启用（四大引擎独立启停就绪）")

    async def on_disable(self) -> None:
        self.ctx.log("on_disable: 正在优雅停止托管中的 Claude / Mistral / Muse Sidecar")
        try:
            from console.ai_proxy_manager import get_ai_proxy_manager
            mgr = get_ai_proxy_manager()
            if mgr.claude._proc.is_running():
                await mgr.claude.stop()
            if mgr.mistral._proxy_proc.is_running() or mgr.mistral._gui_proc.is_running():
                await mgr.mistral.stop()
            if hasattr(mgr, "muse") and mgr.muse._proc.is_running():
                await mgr.muse.stop()
        except Exception as exc:
            self.ctx.log(f"on_disable stop sidecars warn: {exc}")

    async def on_unload(self) -> None:
        await self.on_disable()
        self.ctx.log("on_unload: ai.proxy.hub 资源已释放")

    async def run(self) -> None:
        while True:
            try:
                await asyncio.sleep(30)
            except asyncio.CancelledError:
                break

    def kpi_claude(self) -> Dict[str, Any]:
        try:
            from console.ai_proxy_manager import get_ai_proxy_manager
            st = get_ai_proxy_manager().claude.status()
            running = bool(st.get("running"))
            return {
                "value": f"运行中 (:{st.get('port')})" if running else "未启动",
                "hint": "支持 OpenAI / Responses / Anthropic 三协议 + DuckDuckGo 联网",
            }
        except Exception as exc:
            return {"value": "待初始化", "hint": str(exc)[:80]}

    def kpi_mistral(self) -> Dict[str, Any]:
        try:
            from console.ai_proxy_manager import get_ai_proxy_manager
            st = get_ai_proxy_manager().mistral.status()
            running = bool(st.get("proxy_running"))
            return {
                "value": f"运行中 (:{st.get('proxy_port')})" if running else "未启动",
                "hint": "Pro/Free 混合轮询账号池 + 多模态工具桥接",
            }
        except Exception as exc:
            return {"value": "待初始化", "hint": str(exc)[:80]}

    def kpi_deepseek(self) -> Dict[str, Any]:
        try:
            from console import api as apimod
            ready = apimod._state.get("ds_web") is not None
            return {
                "value": "PoW 就绪" if ready else "待初始化",
                "hint": "DeepSeek 网页端 PoW WASM + 本地反代集群 (:8761)",
            }
        except Exception as exc:
            return {"value": "待初始化", "hint": str(exc)[:80]}

    def kpi_muse(self) -> Dict[str, Any]:
        try:
            from console.ai_proxy_manager import get_ai_proxy_manager
            st = get_ai_proxy_manager().muse.status()
            running = bool(st.get("running"))
            drv = str(st.get("driver") or "browser")
            return {
                "value": f"运行中 (:{st.get('port')} · {drv})" if running else f"未启动 ({drv})",
                "hint": "muse.ai 对话 / 文生图 / 文生视频多模态 OpenAI 兼容反代池",
            }
        except Exception as exc:
            return {"value": "待初始化", "hint": str(exc)[:80]}

    def guide_markdown(self) -> Dict[str, Any]:
        return {
            "markdown": (
                "### 🤖 AI 反代网关中心（四合一独立多 Tab 工作台）\n\n"
                "- **🧠 Claude 反代网关**：多账号池、三协议反代、API Key、DuckDuckGo 联网（过 CF 与热更新仅管理员可见）。\n"
                "- **🌪️ Mistral 反代网关**：Pro/Free 轮询池、多模型多模态对话与用量看板（批量注册、接码、卡池与本地文件 MCP 仅管理员可见）。\n"
                "- **🐳 DeepSeek 反代网关**：Token/密码/短信三种接入、R1 深度思考与多租户上游会话树（本地集群配置与底座同步仅管理员可见）。\n"
                "- **🎨 Muse 多模态反代网关 (muse2api)**：muse.ai 对话、文生图、参考图编辑与文生视频异步任务网关，内置 Chromium CDP / Mock 双驱动与多账号 Cookie 池（号池、驱动配置与底座同步仅管理员可见）。"
            )
        }


Plugin = AIProxyHubPlugin


def create_plugin(ctx: Any) -> AIProxyHubPlugin:
    return AIProxyHubPlugin(ctx)
