# -*- coding: utf-8 -*-
"""P2: 告警投递器。

特性
-----
* **去重 + 冷却**: 同一 (rule, room) 在 ``cooldown_s`` 内只发一次, 避免刷屏。
* **多通道**: ``log`` / ``db`` / ``webhook``(POST JSON)。
* **失败隔离**: 单个通道异常不影响其它通道, 也绝不影响采集主循环。
* **全程审计**: 每次投递写 ``event_log``。
"""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import urlparse

from . import netguard
from .analytics import DEFAULT_RULES, AlertRule, RoomAnalytics, evaluate
from .events import emit as _emit
from .store import Store

_log = logging.getLogger("console.alerting")
SEVERITY_ORDER = {"critical": 0, "warn": 1, "info": 2}

_FEISHU_COLORS = {
    "critical": "red",
    "bad": "red",
    "error": "red",
    "warn": "orange",
    "warning": "orange",
    "ok": "green",
    "success": "green",
    "resolved": "green",
}


def detect_webhook_channel(url: str) -> str:
    """根据 Webhook URL 主机名识别通道类型：feishu / dingtalk / wecom / generic。"""
    parsed = urlparse((url or "").strip())
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if host in ("open.feishu.cn", "open.larksuite.com"):
        return "feishu"
    if host == "oapi.dingtalk.com":
        return "dingtalk"
    if host == "qyapi.weixin.qq.com":
        return "wecom"
    return "generic"


def _format_alert_fields(item: Dict[str, Any]) -> Dict[str, str]:
    """提取告警条目的通用展示字段（标题、级别、时间、正文/指标详情）。"""
    title = str(item.get("title") or item.get("label") or item.get("key") or "系统告警").strip()
    sev = str(item.get("severity") or "info").strip().lower()
    raw_ts = item.get("ts") or item.get("timestamp")
    if isinstance(raw_ts, (int, float)) and raw_ts > 0:
        ts_str = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(float(raw_ts)))
    elif isinstance(raw_ts, str) and raw_ts.strip():
        ts_str = raw_ts.strip()
    else:
        ts_str = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime())

    lines: List[str] = []
    body_text = str(item.get("content") or item.get("message") or item.get("detail") or "").strip()
    if body_text:
        lines.append(body_text)
    if item.get("room_id"):
        lines.append(f"房间: {item['room_id']}")
    if item.get("account_id"):
        lines.append(f"账号: {item['account_id']}")
    if item.get("value") is not None:
        unit = f" {item['unit']}" if item.get("unit") else ""
        thr = f" (阈值: {item['threshold']}{unit})" if item.get("threshold") is not None else ""
        lines.append(f"指标值: {item['value']}{unit}{thr}")
    summary = item.get("summary")
    if isinstance(summary, dict):
        scalar_parts = [
            f"{k}={v}" for k, v in summary.items()
            if not isinstance(v, (list, dict)) and v not in (None, "")
        ]
        if scalar_parts:
            lines.append("摘要: " + ", ".join(scalar_parts[:8]))
    detail = "\n".join(lines) if lines else title
    return {"title": title, "severity": sev, "ts_str": ts_str, "detail": detail}


def build_feishu_text_fallback(item: Dict[str, Any]) -> Dict[str, Any]:
    """飞书卡片被拒时的纯文本降级载荷。"""
    f = _format_alert_fields(item)
    text = f"[{f['severity'].upper()}] {f['title']}\n时间: {f['ts_str']}\n{f['detail']}"
    return {"msg_type": "text", "content": {"text": text}}


def build_webhook_payload(channel: str, item: Dict[str, Any]) -> Dict[str, Any]:
    """按通道构造 Webhook 请求体；generic 保持与历史 JSON 结构完全一致。"""
    ch = (channel or "generic").strip().lower()
    if ch == "feishu":
        f = _format_alert_fields(item)
        color = _FEISHU_COLORS.get(f["severity"], "blue")
        md_content = (
            f"**级别**: {f['severity'].upper()}\n"
            f"**时间**: {f['ts_str']}\n"
            f"**详情**:\n{f['detail']}"
        )
        return {
            "msg_type": "interactive",
            "card": {
                "config": {"wide_screen_mode": True},
                "header": {
                    "template": color,
                    "title": {"tag": "plain_text", "content": f["title"]},
                },
                "elements": [
                    {"tag": "markdown", "content": md_content},
                    {
                        "tag": "note",
                        "elements": [
                            {"tag": "plain_text", "content": f"Severity: {f['severity'].upper()} | {f['ts_str']}"}
                        ],
                    },
                ],
            },
        }
    if ch == "dingtalk":
        f = _format_alert_fields(item)
        md_text = f"### [{f['severity'].upper()}] {f['title']}\n\n- **时间**: {f['ts_str']}\n\n{f['detail']}"
        return {"msgtype": "markdown", "markdown": {"title": f["title"], "text": md_text}}
    if ch == "wecom":
        f = _format_alert_fields(item)
        md_text = f"### [{f['severity'].upper()}] {f['title']}\n> 时间: {f['ts_str']}\n\n{f['detail']}"
        return {"msgtype": "markdown", "markdown": {"content": md_text}}

    payload = {k: v for k, v in item.items() if k != "summary"}
    payload["summary"] = {
        k: v for k, v in (item.get("summary") or {}).items()
        if not isinstance(v, (list, dict))
    }
    return payload


async def _validate_webhook_url(url: str) -> Tuple[bool, str]:
    """执行 Webhook URL 协议检查与 netguard SSRF 双重校验。"""
    parsed = urlparse((url or "").strip())
    host = (parsed.hostname or "").strip()
    if parsed.scheme.lower() not in ("http", "https") or not host:
        return False, f"invalid url: {url!r}"
    low = host.lower().rstrip(".")
    if low == "localhost" or low.endswith((".localhost", ".local", ".internal")):
        return False, f"禁止本机/内网域名: {host}"
    lit = netguard.literal_ip_ok(host)
    if lit is not None:
        return lit
    return await asyncio.to_thread(netguard.resolved_ips_ok, host)


def _response_error_detail(channel: str, resp: Any) -> Tuple[bool, str]:
    """检查上游响应是否失败；返回 ``(is_ok, detail)``。"""
    status = int(getattr(resp, "status_code", 0) or 0)
    data: Optional[Dict[str, Any]] = None
    try:
        parsed = resp.json()
        if isinstance(parsed, dict):
            data = parsed
    except Exception:
        data = None

    if status < 200 or status >= 300:
        msg = ""
        if data:
            msg = str(data.get("msg") or data.get("errmsg") or data.get("StatusMessage") or "")
        return False, f"HTTP {status}" + (f": {msg}" if msg else "")

    if channel == "feishu" and data is not None:
        code = data.get("code")
        sc = data.get("StatusCode")
        if code not in (None, 0, "0"):
            return False, f"feishu code={code}: {data.get('msg') or ''}".strip(": ")
        if sc not in (None, 0, "0"):
            return False, f"feishu StatusCode={sc}: {data.get('StatusMessage') or ''}".strip(": ")
    elif channel in ("dingtalk", "wecom") and data is not None:
        ec = data.get("errcode")
        if ec not in (None, 0, "0"):
            return False, f"{channel} errcode={ec}: {data.get('errmsg') or ''}".strip(": ")
    return True, "ok"


class Alerter:
    def __init__(self, store: Store, settings: Any = None):
        self.store = store
        self.cfg = settings
        self._last: Dict[str, float] = {}
        self._hooks: List[Callable[[Dict[str, Any]], Any]] = []
        self.webhook_url: Optional[str] = None
        self.sent = 0
        self.suppressed = 0
        self.errors = 0
        self.recent: List[Dict[str, Any]] = []
        self.rules: Optional[List[AlertRule]] = None

    # ------------------------------------------------------------ 钩子
    def on_alert(self, cb: Callable[[Dict[str, Any]], Any]) -> None:
        """注册回调 (供 SSE 推前端 / 插件消费)。"""
        self._hooks.append(cb)

    # ------------------------------------------------------------ 冷却
    def _allowed(self, item: Dict[str, Any]) -> bool:
        k = "%s|%s|%s" % (item.get("account_id"), item.get("key"),
                          item.get("room_id"))
        now = time.time()
        cd = float(item.get("cooldown_s") or 300)
        if len(self._last) > 2000:
            expired = [ek for ek, ts in self._last.items() if now - ts >= cd]
            for ek in expired:
                self._last.pop(ek, None)
        last = self._last.get(k, 0.0)
        if now - last < cd:
            self.suppressed += 1
            return False
        self._last[k] = now
        return True

    # ------------------------------------------------------------ 投递
    async def _send_webhook_request(
        self, target_url: str, item: Dict[str, Any]
    ) -> Dict[str, Any]:
        """校验目标地址并投递格式化后的 Webhook（飞书卡片被拒时自动纯文本重试一次）。"""
        url = (target_url or "").strip()
        channel = detect_webhook_channel(url)
        ok_url, why = await _validate_webhook_url(url)
        if not ok_url:
            return {
                "ok": False,
                "channel": channel,
                "status_code": 0,
                "latency_ms": 0,
                "fallback_used": False,
                "detail": f"SSRF/URL 拦截: {why}",
            }

        import httpx

        payload = build_webhook_payload(channel, item)
        fallback_used = False
        t0 = time.monotonic()
        try:
            async with httpx.AsyncClient(
                timeout=8.0, follow_redirects=False, trust_env=False
            ) as cl:
                resp = await cl.post(url, json=payload)
                is_ok, detail = _response_error_detail(channel, resp)
                status_code = int(getattr(resp, "status_code", 0) or 0)
                if channel == "feishu" and not is_ok:
                    fb_payload = build_feishu_text_fallback(item)
                    fallback_used = True
                    resp2 = await cl.post(url, json=fb_payload)
                    is_ok, detail2 = _response_error_detail(channel, resp2)
                    status_code = int(getattr(resp2, "status_code", 0) or 0)
                    detail = detail2 if is_ok else f"卡片失败({detail}); 降级失败({detail2})"
        except Exception as exc:                        # noqa: BLE001
            latency_ms = int((time.monotonic() - t0) * 1000)
            return {
                "ok": False,
                "channel": channel,
                "status_code": 0,
                "latency_ms": latency_ms,
                "fallback_used": fallback_used,
                "detail": f"请求异常 ({type(exc).__name__}): {str(exc)[:180]}",
            }
        latency_ms = int((time.monotonic() - t0) * 1000)
        return {
            "ok": is_ok,
            "channel": channel,
            "status_code": status_code,
            "latency_ms": latency_ms,
            "fallback_used": fallback_used,
            "detail": detail,
        }

    async def _post_webhook(self, item: Dict[str, Any]) -> None:
        if not self.webhook_url:
            return
        try:
            res = await self._send_webhook_request(self.webhook_url, item)
            if not res.get("ok"):
                self.errors += 1
                _log.warning(
                    "alert webhook failed (%s): %s",
                    res.get("channel"),
                    res.get("detail"),
                )
        except Exception:                               # noqa: BLE001
            self.errors += 1

    async def test_webhook(
        self,
        url: Optional[str] = None,
        title: str = "",
        content: str = "",
    ) -> Dict[str, Any]:
        """发送一条测试告警，走 netguard SSRF 校验并返回投递诊断结果。"""
        target_url = (url or "").strip() or (self.webhook_url or "").strip()
        if not target_url:
            return {
                "ok": False,
                "channel": "generic",
                "status_code": 0,
                "latency_ms": 0,
                "fallback_used": False,
                "detail": "未配置 Webhook 地址",
            }
        t_str = (title or "").strip() or "告警通道连通性测试"
        c_str = (content or "").strip() or "这是一条 Webhook 连通性测试消息，通道配置正常。"
        test_item = {
            "key": "webhook_test",
            "label": t_str,
            "title": t_str,
            "severity": "ok",
            "content": c_str,
            "ts": time.time(),
            "summary": {"source": "test_webhook"},
        }
        return await self._send_webhook_request(target_url, test_item)

    async def emit(self, item: Dict[str, Any]) -> bool:
        """投递一条告警。返回是否真正发出 (False = 被冷却抑制)。"""
        if not self._allowed(item):
            return False
        self.sent += 1
        self.recent.insert(0, item)
        del self.recent[200:]
        # 1) 内存
        for cb in list(self._hooks):
            try:
                r = cb(item)
                if asyncio.iscoroutine(r):
                    await r
            except Exception:                            # noqa: BLE001
                self.errors += 1
        # 2) 库
        try:
            await self.store.log_event(
                "alert.%s" % item.get("key", "unknown"),
                {k: v for k, v in item.items() if k not in ("summary", "context")},
                item.get("room_id"), source="alerter",
                account_id=item.get("account_id"))
        except Exception:                                # noqa: BLE001
            self.errors += 1
        # 3) webhook
        await self._post_webhook(item)
        # 4) P4 事件总线 (被冷却抑制的不发, 与"真正投递"语义一致)
        try:
            _emit("alert.fired",
                  {k: v for k, v in item.items() if k not in ("summary", "context")},
                  source="alerter", room_id=item.get("room_id"))
        except Exception:
            pass
        # 5) 控制台
        print("[ALERT:%s] %s room=%s value=%s%s"
              % (item.get("severity", "?").upper(), item.get("label", ""),
                 str(item.get("room_id"))[-6:], item.get("value"),
                 (" " + item.get("unit", "")) if item.get("unit") else ""))
        return True

    async def scan(self, room_ids: List[str], minutes: int = 5,
                   rules: Optional[List[AlertRule]] = None,
                   account_id: Optional[str] = None) -> Dict[str, Any]:
        """扫描一批房间并投递告警。

        rules 省略时用自定义规则 (若已通过 set_rules 设置), 否则用默认规则。
        """
        rules = rules if rules is not None else (self.rules or DEFAULT_RULES)
        an = RoomAnalytics(self.store)
        hits: List[Dict[str, Any]] = []
        for rid in room_ids:
            try:
                for item in evaluate(an, rid, rules=rules, minutes=minutes,
                                     account_id=account_id):
                    if item.get("key") == "rule_unresolved":
                        # 配置问题不投递为告警, 只记录
                        self._last.setdefault("__unresolved__", time.time())
                        continue
                    hits.append(item)
                    await self.emit(item)
            except Exception as e:                        # noqa: BLE001
                self.errors += 1
        hits.sort(key=lambda x: SEVERITY_ORDER.get(x.get("severity", "info"), 9))
        return {"scanned": len(room_ids), "matched": len(hits),
                "sent": self.sent, "suppressed": self.suppressed,
                "errors": self.errors, "items": hits[:50]}

    def set_rules(self, rules: List[Dict[str, Any]]) -> List[AlertRule]:
        """从 API 传入的 JSON 配置构造规则 (热生效, 无需重启)。"""
        out: List[AlertRule] = []
        for r in rules or []:
            out.append(AlertRule(
                key=r.get("key") or "custom", label=r.get("label") or "自定义",
                severity=r.get("severity") or "info",
                threshold=float(r.get("threshold") or 0),
                window_s=float(r.get("window_s") or 60),
                cooldown_s=float(r.get("cooldown_s") or 300),
                comparator=r.get("comparator") or "gt",
                unit=r.get("unit") or "",
                metric=r.get("metric") or ""))
        self.rules = out
        self._last.clear()
        return out

    def rules_public(self) -> List[Dict[str, Any]]:
        rs = self.rules or DEFAULT_RULES
        return [{"key": r.key, "label": r.label, "severity": r.severity,
                 "threshold": r.threshold, "window_s": r.window_s,
                 "cooldown_s": r.cooldown_s, "comparator": r.comparator,
                 "unit": r.unit, "metric": r.metric,
                 "custom": bool(self.rules)} for r in rs]

    # ------------------------------------------------------------ 状态
    def status(self) -> Dict[str, Any]:
        return {"sent": self.sent, "suppressed": self.suppressed,
                "errors": self.errors,
                "webhook": bool(self.webhook_url),
                "cooldown_keys": len(self._last),
                "recent": self.recent[:20]}


_alerter: Optional[Alerter] = None


def get_alerter() -> Optional[Alerter]:
    return _alerter


def set_alerter(a: Optional[Alerter]) -> None:
    global _alerter
    _alerter = a