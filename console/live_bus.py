"""WS 采集器的**实时事件总线** (2026-10-20, 任务 4)。

## 背景

`/api/live/chat_stream` (SSE) 之前只订阅 LiveHub —— 一个全局轮询器
(所有房间轮转 fetch/preview, ~1 QPS)。当监看房间很多时, 单个房间的
弹幕延迟 = 房间数 x 2s (9 房 ≈ 9s), 用户看到的现象就是
「console 的弹幕比手机慢很多」。

但采集器里其实**已经有一条真推送通道**: `webcast_ws` 任务
(`WSRoomStream`) 收到的是抖音服务端推的 protobuf, 延迟 < 1s。
问题只是这条通道只往 sqlite 写盘, SSE 拿不到。

## 方案

- 每个账号一个 `LiveEventBus`; WS 事件解析处 (`collector._run_ws.on_event`)
  直接 `publish()` 到总线。
- SSE handler 优先订阅总线 (实时); 没有 publishers 的房间自动回退到
  LiveHub 轮询 —— 两条路径对前端完全透明。
- 惰性生命周期: `publisher_open()` 只在 WS 任务启动/首次事件时登记;
  WS 任务退出 `publisher_close()` 清理, 订阅队列由 SSE 的 finally 释放。
- 慢消费者保护: 队列满时丢最旧保最新 (与 LiveHub 同策略), 宁缺不堵。
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import OrderedDict
from typing import Any, Dict, FrozenSet, Iterable, List, Optional, Tuple

logger = logging.getLogger(__name__)

Key = Tuple[str, str]          # (account_id, room_id)
MAX_QUEUE = 2000

_HIGH_SIGNAL_LIVE_KINDS: Dict[str, Tuple[str, str]] = {
    "live_start": ("info", "直播间开播通知"),
    "room_live_start": ("info", "直播间开播通知"),
    "live_end": ("warn", "直播间下播通知"),
    "room_live_end": ("warn", "直播间下播通知"),
    "stream_end": ("warn", "直播流已结束"),
    "stream_error": ("error", "直播流采集异常"),
    "ws_error": ("error", "直播连接异常"),
    "alert": ("warn", "直播告警触发"),
    "alert_trigger": ("warn", "直播告警触发"),
}


def _bridge_high_signal_live_event(account_id: Any, room_id: Any,
                                   event: Dict[str, Any]) -> None:
    """将高价值直播事件桥接至统一通知中心（120s 防刷屏去重，永不抛异常）。"""
    if not isinstance(event, dict):
        return
    kind = str(event.get("kind") or "").strip().lower()
    meta = _HIGH_SIGNAL_LIVE_KINDS.get(kind)
    if meta is None:
        return
    default_level, default_title = meta
    try:
        from . import notify_hub
        aid = _hub_key(account_id)
        rid = str(room_id)
        owner_id = str(event.get("owner_id") or "").strip() or "admin"
        level = str(event.get("level") or default_level).strip().lower()
        title = str(event.get("title") or f"{default_title} ({rid})").strip()
        message = str(
            event.get("message")
            or event.get("text")
            or event.get("reason")
            or f"账号 {aid} / 房间 {rid} 触发事件 {kind}"
        ).strip()
        notify_hub.safe_emit(
            owner_id,
            level,
            "live",
            title,
            message,
            payload={"account_id": aid, "room_id": rid, "kind": kind},
            dedup_key=f"live:{aid}:{rid}:{kind}",
            dedup_window_s=120,
        )
    except Exception:
        pass


def _hub_key(account_id: Any) -> str:
    """统一账号键: None -> 'default', 其余转字符串。"""
    if account_id is None:
        return "default"
    return str(account_id)


class LiveEventBus:
    """``publish`` / ``subscribe`` 的极简单播; 一账号一实例。"""

    def __init__(self) -> None:
        self._subs: Dict[Key, Dict[asyncio.Queue, Optional[FrozenSet[str]]]] = {}
        # 发布者登记表: key -> 最近活跃时间 (供 /api/collector/status 用)
        self._publishers: "OrderedDict[Key, float]" = OrderedDict()

    # ------------------------------------------------------------ 发布者
    def publisher_open(self, account_id: Any, room_id: Any) -> None:
        key = (_hub_key(account_id), str(room_id))
        self._publishers[key] = time.time()
        self._publishers.move_to_end(key)     # LRU 顺序, 方便诊断

    def publisher_close(self, account_id: Any, room_id: Any) -> None:
        self._publishers.pop((_hub_key(account_id), str(room_id)), None)

    def has_publisher(self, account_id: Any, room_id: Any) -> bool:
        return (_hub_key(account_id), str(room_id)) in self._publishers

    def publisher_rooms(self, account_id: Any) -> List[str]:
        aid = _hub_key(account_id)
        return [k[1] for k in self._publishers if k[0] == aid]

    # ------------------------------------------------------------ 发布
    def publish(self, account_id: Any, room_id: Any,
                event: Dict[str, Any]) -> None:
        """把事件投给该房间的所有订阅者; 没有订阅者时零开销。"""
        _bridge_high_signal_live_event(account_id, room_id, event)
        key = (_hub_key(account_id), str(room_id))
        subs = self._subs.get(key)
        if not subs:
            return
        for q, kinds in list(subs.items()):
            if kinds is not None and event.get("kind") not in kinds:
                continue
            if q.full():
                # 消费太慢: 丢最旧的保新事件, 和 LiveHub 同一策略
                try:
                    q.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            try:
                q.put_nowait(event)
            except Exception:
                pass

    # ------------------------------------------------------------ 订阅
    def subscribe(self, account_id: Any, room_id: Any, *,
                  kinds: Optional[Iterable[str]] = None) -> asyncio.Queue:
        """默认接收全部事件；按类型在入队前隔离，缩略图专用队列只留最新帧。"""
        key = (_hub_key(account_id), str(room_id))
        accepted = frozenset(kinds) if kinds is not None else None
        q: asyncio.Queue = asyncio.Queue(maxsize=1 if accepted == {"thumb"} else MAX_QUEUE)
        self._subs.setdefault(key, {})[q] = accepted
        return q

    def unsubscribe(self, account_id: Any, room_id: Any,
                    q: asyncio.Queue) -> None:
        key = (_hub_key(account_id), str(room_id))
        subs = self._subs.get(key)
        if subs and q in subs:
            del subs[q]
            if not subs:
                self._subs.pop(key, None)

    def subscriber_count(self, account_id: Any, room_id: Any) -> int:
        return len(self._subs.get((_hub_key(account_id), str(room_id)), {}))

    # ------------------------------------------------------------ 诊断
    def public(self) -> Dict[str, Any]:
        return {
            "publishers": {"%s|%s" % (k[0], k[1]): v
                           for k, v in self._publishers.items()},
            "subscribers": {"%s|%s" % (k[0], k[1]): len(v)
                            for k, v in self._subs.items() if v},
        }
