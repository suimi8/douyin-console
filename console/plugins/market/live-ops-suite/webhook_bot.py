# -*- coding: utf-8 -*-
"""Telegram与企业微信开播告警推送机器人插件。

监听系统内部告警 (alert.fired) 与直播间采样 (room.sample) 事件，
支持按企业微信、飞书、Telegram 机器人协议转换消息格式，
并通过异步 HTTP 线程/连接池推送到指定通道。
"""
from __future__ import annotations

import asyncio
from collections import deque
import ipaddress
import logging
import time
from typing import Any, Deque, Dict, List, Optional, Tuple
import urllib.parse

from console import netguard

logger = logging.getLogger("plugin.live.webhook.bot")

_MAX_KNOWN_ROOMS = 2000
_MAX_COOLDOWN_KEYS = 4000
_MAX_WEBHOOK_RESP_BYTES = 64 * 1024  # 64 KB 响应读取上限


def _unwrap_event(ev: Any) -> Optional[Dict[str, Any]]:
    """兼容 dict 与 Event dataclass (提取 ev.payload 并补齐 room_id)。"""
    if isinstance(ev, dict):
        return ev
    payload = getattr(ev, "payload", None)
    if isinstance(payload, dict):
        data = dict(payload)
        if not data.get("room_id") and getattr(ev, "room_id", None):
            data["room_id"] = ev.room_id
        return data
    return None


def _mask_webhook_url(raw: str) -> str:
    """对 Webhook URL / Telegram Token 脱敏，避免泄露查询密钥或 Bot Token。"""
    s = str(raw or "").strip()
    if not s:
        return ""
    try:
        u = urllib.parse.urlparse(s)
        if u.scheme in ("http", "https") and u.netloc:
            return f"{u.scheme}://{u.netloc}/***"
    except Exception:
        pass
    if len(s) <= 8:
        return "***"
    return s[:4] + "***" + s[-4:]


def _check_peer_addr(extensions: Any) -> Tuple[bool, str]:
    """连接后复检 peer IP (fail-closed: 无法核验真实对端 IP 时一律拒绝)。"""
    try:
        if not isinstance(extensions, dict):
            return False, "无法获取连接扩展信息以核验对端 IP"
        ns = extensions.get("network_stream")
        if ns is None:
            return False, "缺少 network_stream，无法核验真实对端 IP"
        peer = ns.get_extra_info("server_addr")
        if not peer:
            return False, "缺少 server_addr，无法核验真实对端 IP"
        ip_s = peer[0] if isinstance(peer, (tuple, list)) else peer
        ip = ipaddress.ip_address(str(ip_s).strip("[]"))
        return netguard.is_public_ip(ip)
    except Exception as exc:
        return False, f"对端 IP 复检异常 ({type(exc).__name__})"


class LiveWebhookBotPlugin:
    """开播与告警推送机器人插件核心实现。"""

    def __init__(self, ctx: Any):
        self.ctx = ctx
        self.started_at = time.time()
        self._pushed_count = 0
        self._logs: Deque[Dict[str, Any]] = deque(maxlen=200)
        self._known_rooms: Dict[str, Dict[str, Any]] = {}
        self._cooldown: Dict[str, float] = {}

        # 预设初始化日志
        self._add_log("info", "live.webhook.bot 插件已初始化，准备监听 alert.fired 与 room.sample 事件")
        self.ctx.log("live.webhook.bot 插件初始化完成，权限: %s" % sorted(getattr(self.ctx, "permissions", [])))

    def _is_admin_caller(self) -> bool:
        """检查当前调用者是否为系统管理员 (通过安全宿主门面读取 current_user_var)。"""
        actor_fn = getattr(self.ctx, "current_actor", None)
        if callable(actor_fn):
            actor = actor_fn()
        else:
            from console.plugin_host import current_actor_info
            actor = current_actor_info()
        return bool((actor or {}).get("is_admin"))

    # ---------------------------------------------------------------- 生命周期
    def on_load(self) -> None:
        self._add_log("info", "插件已加载至运行时 (on_load)")
        self.ctx.log("on_load: live.webhook.bot 插件已就绪")

    def on_enable(self) -> None:
        self.started_at = time.time()
        self._add_log("info", "推送通道服务已启用 (on_enable)")
        self.ctx.log("on_enable: 推送机器人服务处于监听状态")

    def on_disable(self) -> None:
        self._add_log("warn", "推送机器人服务已暂停 (on_disable)")
        self.ctx.log("on_disable: 机器人停止投递")

    def on_unload(self) -> None:
        self._add_log("info", "推送机器人插件卸载释放 (on_unload)")
        self.ctx.log("on_unload: 资源释放")

    async def run(self) -> None:
        """后台常驻任务：定期检查心跳与清理过期冷却记录。"""
        while True:
            await asyncio.sleep(60)
            now = time.time()
            expired = [k for k, exp in self._cooldown.items() if now > exp]
            for k in expired:
                self._cooldown.pop(k, None)

    # ---------------------------------------------------------------- 事件监听
    def on_alert_fired(self, ev: Any) -> None:
        """监听系统内部告警触发事件并异步外发。"""
        data = _unwrap_event(ev)
        if not data:
            return
        severity = str(data.get("severity") or "warn").lower()
        key = data.get("key") or "alert"
        label = data.get("label") or "指标异常告警"
        room_id = data.get("room_id") or "全局"
        val = data.get("value")
        threshold = data.get("threshold")
        unit = data.get("unit") or ""

        # 冷却控制 (同一告警 key 在 60 秒内只发一次，防刷屏)
        cd_key = f"alert:{key}:{room_id}"
        if self._in_cooldown(cd_key, 60.0):
            self._add_log("info", f"[冷却抑制] 告警 '{label}' (房间: {room_id}) 在冷却期内，本次跳过推送")
            return

        icon = "🚨" if severity == "critical" else ("⚠️" if severity == "warn" else "ℹ️")
        title = f"{icon} 【抖音监控告警】{label}"
        text_lines = [
            f"**告警级别**: `{severity.upper()}`",
            f"**监控房间**: `{room_id}`",
            f"**触发规则**: {label} (`{key}`)",
            f"**当前数值**: **{val}{unit}** (阈值: {threshold}{unit})",
            f"**触发时间**: {time.strftime('%Y-%m-%d %H:%M:%S')}",
        ]
        content = "\n".join(text_lines)

        self._add_log("warn", f"捕获系统告警: [{severity.upper()}] {label} (房间: {room_id})，准备投递...")
        self._dispatch_async(title, content, data)

    def on_room_sample(self, ev: Any) -> None:
        """监听直播间采集采样事件，识别开播/下播与大额打赏。"""
        data = _unwrap_event(ev)
        if not data:
            return
        cfg = getattr(self.ctx, "config", {}) or {}
        notify_live = cfg.get("notify_on_live", True)
        notify_gift = cfg.get("notify_on_large_gift", True)

        room_id = str(data.get("room_id") or "")
        if not room_id:
            return

        anchor = data.get("anchor_name") or data.get("anchor_id") or "未知主播"
        title = data.get("title") or "抖音直播"
        online = int(data.get("online_user_count") or 0)
        danmaku_total = int(data.get("danmaku_total") or 0)

        prev = self._known_rooms.get(room_id)
        now = time.time()

        # 1. 开播检测
        if notify_live and (prev is None or prev.get("online", 0) == 0) and online > 0:
            cd_key = f"live_start:{room_id}"
            if not self._in_cooldown(cd_key, 300.0):
                msg_title = "🎉 【主播开播提醒】"
                content = (
                    f"**主播昵称**: **{anchor}**\n"
                    f"**直播主题**: {title}\n"
                    f"**房间号**: `{room_id}`\n"
                    f"**当前在线**: `{online} 人` | **累计弹幕**: `{danmaku_total}`\n"
                    f"**开播时间**: {time.strftime('%Y-%m-%d %H:%M:%S')}"
                )
                self._add_log("info", f"检测到主播 [{anchor}] 开播 (在线: {online}人)，触发开播推送")
                self._dispatch_async(msg_title, content, data)

        # 2. 大额打赏或流量爆发检测
        if notify_gift:
            danmaku_rate = float(data.get("danmaku_rate_per_min") or 0)
            if danmaku_rate >= 120.0:  # 弹幕速率突增飙升
                cd_key = f"burst:{room_id}"
                if not self._in_cooldown(cd_key, 180.0):
                    msg_title = "🔥 【直播间高频互动爆发】"
                    content = (
                        f"**房间号**: `{room_id}` ({anchor})\n"
                        f"**弹幕速率**: **{danmaku_rate:.1f} 条/分** (高热度)\n"
                        f"**当前在线**: `{online} 人`\n"
                        f"**提醒说明**: 直播间互动热烈，可能存在高价值礼物赠送或上热门放量。"
                    )
                    self._add_log("info", f"直播间 [{room_id}] 互动爆发 ({danmaku_rate}/分)，触发推送")
                    self._dispatch_async(msg_title, content, data)

        # 更新房间状态 (严格限制 _known_rooms 容量上限防内存膨胀)
        if room_id not in self._known_rooms and len(self._known_rooms) >= _MAX_KNOWN_ROOMS:
            oldest_k = min(
                self._known_rooms,
                key=lambda k: float(self._known_rooms[k].get("last_ts") or 0.0),
            )
            self._known_rooms.pop(oldest_k, None)
        self._known_rooms[room_id] = {
            "anchor": anchor,
            "title": title,
            "online": online,
            "last_ts": now,
        }

    # ---------------------------------------------------------------- Webhook 格式转换与推送
    def _dispatch_async(self, title: str, text: str, data: Dict[str, Any]) -> None:
        """通过事件循环或任务调度发起异步推送。"""
        try:
            loop = asyncio.get_running_loop()
            loop.create_task(self.push_webhook(title, text, data))
        except RuntimeError:
            # 当前无 running loop 时在守护线程运行
            import threading
            threading.Thread(target=lambda: asyncio.run(self.push_webhook(title, text, data)), daemon=True).start()

    async def push_webhook(self, title: str, text: str, data: Optional[Dict[str, Any]] = None) -> bool:
        """根据当前配置的 Webhook 格式发送 HTTP 请求 (强制全链路 SSRF 闸 + 流式读取上限)。"""
        cfg = getattr(self.ctx, "config", {}) or {}
        bot_type = str(cfg.get("webhook_type") or "wechat").lower()
        webhook_url = str(cfg.get("webhook_url") or "").strip()
        tg_chat_id = str(cfg.get("tg_chat_id") or "").strip()

        # 未配置有效 URL 时的模拟模式
        if not webhook_url:
            self._pushed_count += 1
            self._add_log(
                "info",
                f"[模拟投递成功] 通道: {bot_type.upper()} | 标题: '{title}' | 提示: 请在配置表单中填写真实 Webhook 地址",
            )
            return True

        # 安全防护：统一走宿主 _host_permissions_ok (覆盖 http/https、localhost、高危端口、字面 IP 与 DNS 校验)
        target_url = webhook_url
        if bot_type == "telegram" and not webhook_url.startswith("http"):
            # Telegram 允许直接填写 Bot Token
            target_url = f"https://api.telegram.org/bot{webhook_url}/sendMessage"

        try:
            from console.plugin_host import _host_permissions_ok
            ok_url, why_url = await asyncio.to_thread(_host_permissions_ok, target_url, True)
            if not ok_url:
                raise ValueError(why_url)
        except Exception as e:
            self._add_log("error", f"Webhook 地址安全校验未通过: {e}")
            return False

        # 组装对应平台的 Payload
        headers = {"Content-Type": "application/json; charset=utf-8"}
        payload_dict: Dict[str, Any] = {}

        if bot_type == "wechat":
            # 企业微信群机器人 Markdown 格式
            md_content = f"### {title}\n{text}\n\n> *来自 抖音监控控制台*"
            payload_dict = {
                "msgtype": "markdown",
                "markdown": {"content": md_content},
            }
        elif bot_type == "feishu":
            # 飞书机器人交互卡片或富文本
            payload_dict = {
                "msg_type": "interactive",
                "card": {
                    "config": {"wide_screen_mode": True},
                    "header": {
                        "title": {"tag": "plain_text", "content": title},
                        "template": "orange" if "告警" in title else "blue",
                    },
                    "elements": [
                        {"tag": "div", "text": {"tag": "lark_md", "content": text}},
                        {"tag": "hr"},
                        {"tag": "note", "elements": [{"tag": "plain_text", "content": "抖音监控数据控制台自动化推送"}]},
                    ],
                },
            }
        elif bot_type == "telegram":
            # Telegram Bot API sendMessage
            tg_text = f"*{title}*\n\n{text}"
            payload_dict = {
                "chat_id": tg_chat_id,
                "text": tg_text,
                "parse_mode": "Markdown",
            }
        else:
            # 默认标准 JSON
            payload_dict = {"title": title, "content": text, "timestamp": time.time(), "extra": data or {}}

        # 发送异步流式 HTTP 请求 (先复检真实对端 IP 再限长读取响应体)
        try:
            import httpx
            async with httpx.AsyncClient(
                timeout=10.0,
                follow_redirects=False,
                trust_env=False,
            ) as client:
                async with client.stream("POST", target_url, json=payload_dict, headers=headers) as resp:
                    peer_ok, peer_why = _check_peer_addr(getattr(resp, "extensions", None))
                    if not peer_ok:
                        self._add_log("error", f"Webhook 地址安全校验未通过 (连接后复检): {peer_why}")
                        return False
                    sc = resp.status_code
                    chunks: List[bytes] = []
                    total = 0
                    async for chunk in resp.aiter_bytes(4096):
                        if total < _MAX_WEBHOOK_RESP_BYTES:
                            take = chunk[: _MAX_WEBHOOK_RESP_BYTES - total]
                            chunks.append(take)
                            total += len(take)
                        if total >= _MAX_WEBHOOK_RESP_BYTES:
                            break
                    resp_text = b"".join(chunks).decode("utf-8", errors="ignore")[:200]
                    if 200 <= sc < 300:
                        self._pushed_count += 1
                        self._add_log("info", f"[投递成功] 已向 {bot_type.upper()} 发送消息: '{title}' (HTTP {sc})")
                        return True
                    else:
                        self._add_log("warn", f"[投递响应异常] {bot_type.upper()} 返回 HTTP {sc}: {resp_text}")
                        return False
        except Exception as e:
            self._add_log("error", f"[网络异常] 向 {bot_type.upper()} 推送失败: {e}")
            return False

    def _in_cooldown(self, key: str, duration_s: float) -> bool:
        now = time.time()
        exp = self._cooldown.get(key, 0.0)
        if now < exp:
            return True
        if len(self._cooldown) >= _MAX_COOLDOWN_KEYS:
            expired = [k for k, v in self._cooldown.items() if now > v]
            for k in expired:
                self._cooldown.pop(k, None)
            if len(self._cooldown) >= _MAX_COOLDOWN_KEYS:
                oldest = min(self._cooldown, key=self._cooldown.get)  # type: ignore[arg-type]
                self._cooldown.pop(oldest, None)
        self._cooldown[key] = now + duration_s
        return False

    def _add_log(self, level: str, message: str) -> None:
        item = {
            "ts": int(time.time()),
            "level": level,
            "message": str(message),
        }
        self._logs.appendleft(item)

    # ================================================================== UI 数据源
    def kpi_pushed_count(self, ctx=None) -> Dict[str, Any]:
        """展示已成功外发的累计告警与通知总数。"""
        return {
            "value": self._pushed_count,
            "label": "累计投递次数",
            "unit": "次",
            "delta": "+1" if self._pushed_count > 0 else "0",
            "hint": "企业微信 / 飞书 / Telegram 全通道聚合",
        }

    def kpi_bot_status(self, ctx=None) -> Dict[str, Any]:
        """展示当前机器人配置与连接就绪状态。"""
        cfg = getattr(self.ctx, "config", {}) or {}
        bot_type = cfg.get("webhook_type") or "wechat"
        url = (cfg.get("webhook_url") or "").strip()
        is_ready = bool(url)

        return {
            "value": "运行中 (已就绪)" if is_ready else "待完善配置",
            "label": "通道就绪度",
            "delta": "在线" if is_ready else "模拟模式",
            "hint": f"当前生效通道: {bot_type.upper()}" + ("" if is_ready else " (未配置 Webhook URL)"),
        }

    def webhook_config_form(self, ctx=None) -> Dict[str, Any]:
        """回填当前机器人推送规则配置项 (非管理员脱敏隐藏 webhook_url; 管理员亦仅展示脱敏提示)。"""
        cfg = getattr(self.ctx, "config", {}) or {}
        raw_url = str(cfg.get("webhook_url") or "").strip()
        if not self._is_admin_caller():
            return {
                "webhook_type": cfg.get("webhook_type", "wechat"),
                "webhook_url": "",
                "webhook_configured": bool(raw_url),
                "tg_chat_id": "",
                "notify_on_live": bool(cfg.get("notify_on_live", True)),
                "notify_on_large_gift": bool(cfg.get("notify_on_large_gift", True)),
                "admin_only": True,
            }
        return {
            "webhook_type": cfg.get("webhook_type", "wechat"),
            "webhook_url": "",
            "webhook_url_masked": _mask_webhook_url(raw_url),
            "webhook_configured": bool(raw_url),
            "tg_chat_id": cfg.get("tg_chat_id", ""),
            "notify_on_live": bool(cfg.get("notify_on_live", True)),
            "notify_on_large_gift": bool(cfg.get("notify_on_large_gift", True)),
        }

    def bot_event_logs(self, ctx=None) -> List[Dict[str, Any]]:
        """返回实时推送日志流 (仅管理员可见)。"""
        if not self._is_admin_caller():
            return []
        return list(self._logs)
