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
import json
import logging
import time
from typing import Any, Callable, Dict, List, Optional
from urllib.parse import urlparse

from . import netguard
from .analytics import DEFAULT_RULES, AlertRule, RoomAnalytics, evaluate
from .events import emit as _emit
from .store import Store

_log = logging.getLogger("console.alerting")
SEVERITY_ORDER = {"critical": 0, "warn": 1, "info": 2}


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
    async def _post_webhook(self, item: Dict[str, Any]) -> None:
        if not self.webhook_url:
            return
        try:
            import httpx
            parsed = urlparse(self.webhook_url)
            host = (parsed.hostname or "").strip()
            if parsed.scheme.lower() not in ("http", "https") or not host:
                self.errors += 1
                _log.warning("alert webhook blocked: invalid url %r", self.webhook_url)
                return
            lit = netguard.literal_ip_ok(host)
            if lit is not None:
                ok, why = lit
            else:
                ok, why = await asyncio.to_thread(netguard.resolved_ips_ok, host)
            if not ok:
                self.errors += 1
                _log.warning("alert webhook SSRF blocked (%s): %s", host, why)
                return
            payload = {k: v for k, v in item.items() if k != "summary"}
            payload["summary"] = {k: v for k, v in (item.get("summary") or {}).items()
                                  if not isinstance(v, (list, dict))}
            async with httpx.AsyncClient(timeout=8.0, follow_redirects=False, trust_env=False) as cl:
                await cl.post(self.webhook_url, json=payload)
        except Exception:                               # noqa: BLE001
            self.errors += 1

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