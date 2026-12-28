# -*- coding: utf-8 -*-
"""P4 事件钩子系统: 全进程唯一的异步事件总线。

为什么需要
----------
插件要挂钩宿主的采集/告警/分析动作, 但绝不能反向侵入宿主代码。为此宿主把所有
关键动作收敛成"发布事件", 插件只订阅。事件统一用带命名空间的点分命名
(``room.sample`` / ``alert.fired`` / ``ai.report``), 前缀即领域, 便于按域授权与排错。

设计要点
--------
* **事件登记表 ``EVENTS``**: 名称 + 说明 + payload 字段清单。manifest 里声明的
  ``event_subscriptions`` 直接拿这张表做校验, 拼错的事件名在安装期就被拒绝,
  不会等到运行时才发现收不到。
* **发布零成本**: ``publish()`` 先查订阅者, 没有订阅者直接计数返回, 连环形缓冲
  都不写 (可用 ``plugins.record_unwatched_events`` 打开调试留痕)。宿主热路径
  (每轮采集 / 每条告警) 因此不会因为"装了插件框架"而变慢。
* **异常隔离**: 每个订阅者独立 try/except。同步 handler 就地捕获, 异步 handler
  放进独立 task 里捕获。任何一个订阅者抛异常都不影响其它订阅者, 更不影响发布方。
* **环形缓冲**: ``recent()`` 固定条数, 给前端调试面板 / ``GET /api/plugins/events``
  用, 不做无界增长。
* **命名空间通配**: 支持 ``room.*`` 前缀订阅, 免去插件为每个子事件各写一遍。

设计取舍
--------
* 事件**同步分发**而不是排队: 采集主循环是"尽快把这一轮吐出去"的设计, 引入队列
  会让插件的事件滞后且难背压。代价是同步 handler 会占用发布方的栈, 因此 handler
  里禁止做阻塞 IO; 耗时逻辑应写成 ``async def`` (会被丢进 task, 不阻塞发布方)。
* 事件**不落库**。审计另有 ``event_log`` 表 (``store.log_event``) 负责, 这里只管
  内存分发, 两套机制各自清晰。
* ``publish`` 返回**同步 int** 而不是 await: 宿主调用点遍布热路径, 同步接口最不容易
  被误写成阻塞等待。需要等待异步 handler 收敛时用 ``await bus.drain()``。
"""
from __future__ import annotations

import asyncio
import inspect
import logging
import os
import re
import threading
import time
from collections import deque
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, Callable, Deque, Dict, List, Optional, Set

_log = logging.getLogger("console.events")
_PUBLISH_DEPTH: ContextVar[int] = ContextVar("_eventbus_publish_depth", default=0)
MAX_PUBLISH_DEPTH = 16

# ====================================================================== 登记表
# payload: 约定字段名 (不是强 schema, 只是给插件作者看的契约 + 前端展示用)
EVENTS: Dict[str, Dict[str, Any]] = {
    # ---------------------------------------------------------- 直播采集
    "room.sample": {
        "desc": "一个直播间完成一轮采集 (在线人数/弹幕速率/礼物合计)",
        "payload": ["room_id", "ts", "title", "anchor_id", "anchor_name",
                    "online_user_count", "danmaku_total", "danmaku_speech",
                    "danmaku_rate_per_min", "unique_speakers", "errors"],
        "high_rate": True,
    },
    "room.danmaku": {
        "desc": "采集窗口内新增的弹幕 (已排除福袋口令的场景请用 room.sample 汇总)",
        "payload": ["room_id", "msg_id", "user_id", "nickname", "content",
                    "is_lottery", "tokens"],
        "high_rate": True,
    },
    "room.gift": {
        "desc": "采集窗口内解析出的礼物 (由弹幕口令 + 礼物目录映射)",
        "payload": ["room_id", "gift_name", "gift_id", "diamond_count",
                    "diamond_total", "nickname", "user_id"],
    },
    "room.rank": {
        "desc": "观众榜/贡献榜快照",
        "payload": ["room_id", "rank_type", "count", "users"],
    },
    "room.lottery": {
        "desc": "福袋状态与当前账号参与资格",
        "payload": ["room_id", "lottery_id", "status", "candidate_num",
                    "my_has_command"],
    },
    "room.lottery_push": {
        "desc": "LuckyBoxMessage 推送发现的新福袋 (id 经 check_user_right 核验)",
        "payload": ["room_id", "lottery_id"],
    },
    "room.like": {
        "desc": "窗口内某个用户的点赞 (服务端会把连击合并成一条, count 为该条点赞数)",
        "payload": ["room_id", "user_id", "nickname", "count", "total"],
        "high_rate": True,
    },
    "room.member": {
        "desc": "观众进场/关注 (action 为原始枚举值, action_desc 为服务端描述串)",
        "payload": ["room_id", "user_id", "nickname", "action",
                    "action_desc", "member_count"],
        "high_rate": True,
    },
    "room.social": {
        "desc": "观众分享/关注行为 (action 为原始枚举值, share_type 为分享渠道)",
        "payload": ["room_id", "user_id", "nickname", "action",
                    "action_desc", "share_type"],
        "high_rate": True,
    },

    # ---------------------------------------------------------- 业务事件
    "gift.received": {
        "desc": "单个礼物送出 (弹幕口令命中礼物目录)",
        "payload": ["room_id", "gift_name", "diamond_total", "nickname", "user_id"],
    },
    "rank.changed": {
        "desc": "榜单较上次快照发生变动 (新进/掉榜/名次变化)",
        "payload": ["room_id", "rank_type", "entered", "left", "moved"],
    },
    "alert.fired": {
        "desc": "告警规则命中并真正投递 (被冷却抑制的不发)",
        "payload": ["key", "label", "severity", "value", "threshold",
                    "room_id", "metric", "unit"],
    },
    "im.message": {
        "desc": "私信同步到的新消息 (只读链路)",
        "payload": ["account_id", "conversation_id", "server_message_id",
                    "sender_uid", "message_type", "content", "create_time"],
        "high_rate": True,
    },
    "im.sync": {
        "desc": "一轮私信同步结束 (会话数/消息数/落库数)",
        "payload": ["account_id", "conversations", "messages", "has_more"],
    },
    "ai.report": {
        "desc": "AI 分析产出一份报告",
        "payload": ["report_id", "task", "room_id", "account_id", "model",
                    "provider", "summary", "output_format", "from_cache"],
    },
    "llm.alert": {
        "desc": "LLM 路由侧异常 (兜底失败/额度/超时)",
        "payload": ["severity", "key", "message", "extra"],
    },

    # ---------------------------------------------------------- 运行时
    "plugin.state": {
        "desc": "插件生命周期状态变化 (loaded/enabled/disabled/crashed/restarted)",
        "payload": ["plugin_id", "state", "version", "error", "restarts"],
    },
    "task.state": {
        "desc": "受监管任务状态变化 (采集房间 / 插件 / 定时分析)",
        "payload": ["task", "state", "restarts", "last_error"],
    },
    "collector.changed": {
        "desc": "采集房间增删",
        "payload": ["room_id", "action", "active_rooms"],
    },
    "settings.changed": {
        "desc": "设置项热更新",
        "payload": ["path", "old", "new"],
        "platform": "global",
    },
    # ---------------------------------------------------------- 多平台内置事件（小红书 / B站）
    "xhs.note.captured": {
        "desc": "小红书笔记解析或采集事件",
        "payload": ["note_id", "title", "author", "likes", "collects", "comments"],
        "platform": "xiaohongshu",
    },
    "xhs.comment.received": {
        "desc": "小红书评论区新增或捕获评论",
        "payload": ["note_id", "comment_id", "user_id", "nickname", "content"],
        "platform": "xiaohongshu",
    },
    "bilibili.video.captured": {
        "desc": "B站视频解析或采集事件",
        "payload": ["bvid", "aid", "title", "author", "view", "like", "coin"],
        "platform": "bilibili",
    },
    "bilibili.live.danmaku": {
        "desc": "B站直播间弹幕事件",
        "payload": ["room_id", "uid", "uname", "content"],
        "platform": "bilibili",
        "high_rate": True,
    },
    "bilibili.comment.received": {
        "desc": "B站评论区新增或捕获评论",
        "payload": ["bvid", "rpid", "uid", "uname", "content"],
        "platform": "bilibili",
    },
}

# 默认平台归属标注 (向后兼容：未标明 platform 的历史直播/私信事件默认归属 douyin，系统/AI/插件事件归属 global)
_GLOBAL_EVENT_PREFIXES = ("alert.", "ai.", "llm.", "plugin.", "task.", "settings.")
for _ev_name, _ev_meta in EVENTS.items():
    if "platform" not in _ev_meta:
        _ev_meta["platform"] = (
            "global" if _ev_name.startswith(_GLOBAL_EVENT_PREFIXES) else "douyin"
        )

_EVENTS_LOCK = threading.RLock()
_EVENT_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}(?:\.[a-z0-9][a-z0-9_-]{0,31}){1,3}$")

WILDCARD = "*"


def register_event(
    name: str,
    desc: str,
    payload: Optional[List[str]] = None,
    *,
    platform: str = "global",
    high_rate: bool = False,
) -> Dict[str, Any]:
    """动态注册平台/插件自定义事件到全局事件登记表 (幂等、线程安全)。

    新平台适配器 (如 xiaohongshu / bilibili / kuaishou) 在启动注册时调用本函数，
    即可使其命名空间事件 (如 ``xhs.note.captured`` / ``xhs.*``) 通过 manifest 校验
    并出现在 ``GET /api/plugins/events`` 事件目录中。
    """
    key = str(name or "").strip()
    if not _EVENT_NAME_RE.match(key):
        raise ValueError(
            "事件名格式非法 %r (需点分小写标识，如 xhs.note.captured)" % name
        )
    plat = str(platform or "global").strip().lower() or "global"
    meta: Dict[str, Any] = {
        "desc": str(desc or key),
        "payload": [str(x) for x in (payload or [])],
        "platform": plat,
    }
    if high_rate:
        meta["high_rate"] = True
    with _EVENTS_LOCK:
        EVENTS[key] = meta
    return dict(meta)


def known_event(name: str) -> bool:
    """事件名是否在登记表中 (支持 ``room.*`` / ``xhs.*`` 前缀通配)。"""
    if not isinstance(name, str) or not name:
        return False
    with _EVENTS_LOCK:
        if name in EVENTS:
            return True
        if name.endswith("." + WILDCARD):
            ns = name[:-2]                       # "room.*" -> "room"
            return any(n.startswith(ns + ".") for n in EVENTS)
    return False


def namespaces() -> List[str]:
    """所有事件命名空间 (不带事件名)。"""
    out = set()
    with _EVENTS_LOCK:
        for n in EVENTS:
            if "." in n:
                out.add(n.rsplit(".", 1)[0])
    return sorted(out)


def event_registry(platform: Optional[str] = None) -> List[Dict[str, Any]]:
    """导出全部登记事件（可按平台过滤：返回目标平台 + global 事件）。"""
    plat = str(platform or "").strip().lower()
    with _EVENTS_LOCK:
        items = list(EVENTS.items())
    out: List[Dict[str, Any]] = []
    for k, meta in items:
        ev_plat = str(meta.get("platform") or "global")
        if plat and plat != "all" and ev_plat not in (plat, "global"):
            continue
        out.append({
            "name": k,
            "desc": meta.get("desc", ""),
            "payload": list(meta.get("payload") or []),
            "high_rate": bool(meta.get("high_rate")),
            "namespace": k.rsplit(".", 1)[0] if "." in k else "",
            "platform": ev_plat,
        })
    return out


# ====================================================================== 事件
@dataclass
class Event:
    """一次事件。字段固定, 便于插件无脑读, 也便于审计快照。"""

    name: str
    payload: Dict[str, Any] = field(default_factory=dict)
    ts: float = field(default_factory=time.time)
    source: str = "host"
    account_id: Optional[str] = None
    room_id: Optional[str] = None

    @classmethod
    def make(cls, name: str, payload: Optional[Dict[str, Any]] = None,
             source: str = "host", account_id: Optional[str] = None,
             room_id: Optional[str] = None) -> "Event":
        """便捷构造: 第二个位置参数是 payload, 其余关键字可选。"""
        return cls(name=name, payload=dict(payload or {}), source=source,
                   account_id=account_id, room_id=room_id)

    def to_dict(self) -> Dict[str, Any]:
        return {"name": self.name, "ts": self.ts, "source": self.source,
                "account_id": self.account_id, "room_id": self.room_id,
                "payload": self.payload}

    def get(self, key: str, default: Any = None) -> Any:
        return (self.payload or {}).get(key, default)


Handler = Callable[[Event], Any]


@dataclass
class Subscription:
    """一条订阅记录 (含投递计数, 供健康视图用)。"""

    event: str
    handler: Handler
    plugin_id: Optional[str] = None
    label: str = ""
    delivered: int = 0
    errors: int = 0
    last_error: Optional[str] = None
    last_error_at: Optional[float] = None
    dropped: bool = False

    def public(self) -> Dict[str, Any]:
        return {"event": self.event, "plugin_id": self.plugin_id,
                "handler": self.label or getattr(self.handler, "__name__", "?"),
                "delivered": self.delivered, "errors": self.errors,
                "last_error": self.last_error, "last_error_at": self.last_error_at}


# ====================================================================== 总线
class CursorError(ValueError):
    """事件游标过期或超前异常（明确报错而非静默丢事件）。"""

    def __init__(self, code: str, message: str, *, earliest: int = 0, latest: int = 0):
        super().__init__(message)
        self.code = code
        self.earliest = earliest
        self.latest = latest


class EventBus:
    """异步事件总线 (同步分发 + 异常隔离 + 环形缓冲 + 单调递增游标)。"""

    def __init__(self, maxlen: int = 500, record_unwatched: bool = False,
                 on_handler_error: Optional[Callable[[Subscription, Event,
                                                      BaseException], Any]] = None):
        self._subs: Dict[str, List[Subscription]] = {}
        self._recent: Deque[Dict[str, Any]] = deque(maxlen=max(1, int(maxlen)))
        self._seq: int = 0
        self._pending: Set[asyncio.Task] = set()
        # SEC-53: 异步处理最大任务上限，防止慢速 handler 造成任务无限堆积
        self.max_pending: int = int(os.environ.get("EVENT_BUS_MAX_PENDING", 500))
        self.record_unwatched = bool(record_unwatched)
        self.on_handler_error = on_handler_error
        self.stats: Dict[str, Any] = {
            "published": 0, "delivered": 0, "errors": 0,
            "unwatched": 0, "buffered": 0, "by_event": {},
        }

    # ------------------------------------------------------------ 订阅
    def subscribe(self, name: str, handler: Handler,
                  plugin_id: Optional[str] = None,
                  label: str = "") -> Subscription:
        """订阅事件。返回句柄, 便于精确取消。"""
        sub = Subscription(event=str(name), handler=handler,
                           plugin_id=plugin_id,
                           label=label or getattr(handler, "__name__", ""))
        self._subs.setdefault(sub.event, []).append(sub)
        return sub

    def unsubscribe(self, event: Optional[str] = None,
                    handler: Optional[Handler] = None,
                    plugin_id: Optional[str] = None,
                    sub: Optional[Subscription] = None) -> int:
        """取消订阅。缺省条件为"全部"。返回取消条数。"""
        if sub is not None:
            bucket = self._subs.get(sub.event) or []
            if sub in bucket:
                bucket.remove(sub)
                sub.dropped = True
                return 1
            return 0
        names = [event] if event else list(self._subs.keys())
        n = 0
        for nm in names:
            bucket = self._subs.get(nm)
            if not bucket:
                continue
            keep = [s for s in bucket
                    if not ((handler is None or s.handler is handler)
                            and (plugin_id is None or s.plugin_id == plugin_id))]
            n += len(bucket) - len(keep)
            for s in bucket:
                if s not in keep:
                    s.dropped = True
            if keep:
                self._subs[nm] = keep
            else:
                self._subs.pop(nm, None)
        return n

    def unsubscribe_plugin(self, plugin_id: str) -> int:
        """一次性摘掉某个插件的全部订阅 (禁用/卸载时调用)。"""
        return self.unsubscribe(plugin_id=plugin_id)

    def subscriptions(self, name: Optional[str] = None) -> List[Dict[str, Any]]:
        if name:
            return [s.public() for s in self._subs.get(name, [])]
        return [s.public() for b in self._subs.values() for s in b]

    def subscribers(self, name: str) -> int:
        """某个事件的订阅者数量 (精确名 + 命名空间通配)。"""
        n = len(self._subs.get(name, ()))
        if "." in name:
            n += len(self._subs.get(name.rsplit(".", 1)[0] + "." + WILDCARD, ()))
        return n

    def has_subscribers(self, name: str) -> bool:
        return self.subscribers(name) > 0

    # ------------------------------------------------------------ 分发
    def _match(self, name: str) -> List[Subscription]:
        out = list(self._subs.get(name, ()))
        if "." in name:
            out += list(self._subs.get(name.rsplit(".", 1)[0] + "." + WILDCARD, ()))
        return out

    def publish(self, event: Any, payload: Optional[Dict[str, Any]] = None,
                **kw: Any) -> int:
        """发布事件。返回被调度的订阅者数。

        ``event`` 可以是 :class:`Event`, 也可以直接给事件名字符串 (payload 等
        走关键字)。零订阅者时立即返回, 不抛异常、不分配 handler。
        """
        depth = _PUBLISH_DEPTH.get()
        if depth >= MAX_PUBLISH_DEPTH:
            _log.warning("EventBus.publish max recursion depth (%d) exceeded: %s",
                         MAX_PUBLISH_DEPTH, getattr(event, "name", event))
            return 0
        if not isinstance(event, Event):
            event = Event.make(str(event), payload, **kw)
        st = self.stats
        st["published"] += 1
        st["by_event"][event.name] = st["by_event"].get(event.name, 0) + 1
        subs = self._match(event.name)
        if not subs:
            st["unwatched"] += 1
            if self.record_unwatched:
                self._buffer(event)
            return 0
        self._buffer(event)
        n = 0
        token = _PUBLISH_DEPTH.set(depth + 1)
        try:
            for sub in subs:
                n += 1
                sub.delivered += 1
                try:
                    r = sub.handler(event)
                except Exception as exc:                      # 同步 handler 就地隔离
                    self._note_error(sub, event, exc)
                    continue
                if inspect.isawaitable(r):
                    self._spawn(r, sub, event)
        finally:
            _PUBLISH_DEPTH.reset(token)
        st["delivered"] += n
        return n

    def _buffer(self, ev: Event) -> None:
        self._seq += 1
        row = ev.to_dict()
        row["sequence"] = self._seq
        self._recent.append(row)
        self.stats["buffered"] = len(self._recent)

    def _note_error(self, sub: Subscription, ev: Event, exc: BaseException) -> None:
        sub.errors += 1
        sub.last_error = "%s: %s" % (type(exc).__name__, exc)
        sub.last_error_at = time.time()
        self.stats["errors"] += 1
        if self.on_handler_error is not None:
            try:
                self.on_handler_error(sub, ev, exc)
            except Exception:
                pass

    def _spawn(self, coro: Any, sub: Subscription, ev: Event) -> None:
        """把异步 handler 丢进独立 task, 不阻塞发布方。"""
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            # 没有事件循环 (同步上下文/关停中): 显式关闭协程避免 RuntimeWarning
            try:
                coro.close()
            except Exception:
                pass
            sub.errors += 1
            sub.last_error = "no running event loop"
            self.stats["errors"] += 1
            return
        # SEC-53: 任务数达到上限时丢弃并记录限流，防止内存与协程堆积
        if len(self._pending) >= self.max_pending:
            try:
                coro.close()
            except Exception:
                pass
            sub.errors += 1
            sub.last_error = f"pending tasks limit reached ({self.max_pending})"
            self.stats["errors"] += 1
            return
        t = asyncio.create_task(self._guard(coro, sub, ev))
        self._pending.add(t)
        t.add_done_callback(self._pending.discard)

    async def _guard(self, coro: Any, sub: Subscription, ev: Event) -> None:
        try:
            await coro
        except asyncio.CancelledError:
            raise
        except Exception as exc:                          # 异步 handler 隔离
            self._note_error(sub, ev, exc)

    async def drain(self, timeout: float = 5.0) -> int:
        """等待在途的异步 handler 收敛 (测试/关停用)。"""
        if not self._pending:
            return 0
        pend = list(self._pending)
        try:
            await asyncio.wait_for(
                asyncio.gather(*pend, return_exceptions=True), timeout=timeout)
        except (asyncio.TimeoutError, asyncio.CancelledError):
            return -1
        return len(pend)

    # ------------------------------------------------------------ 环形缓冲 & 游标快照
    def snapshot(
        self,
        cursor: Optional[int] = None,
        limit: int = 200,
        name: Optional[str] = None,
    ) -> Dict[str, Any]:
        """按单调游标返回增量事件快照；游标过期或超前时抛 CursorError。"""
        latest = self._seq
        rows = list(self._recent)
        earliest = int(rows[0]["sequence"]) if rows else latest
        if cursor is not None:
            cur = int(cursor)
            if cur < 0 or cur > latest:
                raise CursorError(
                    "cursor_future",
                    f"事件游标超前或无效: cursor={cur}, latest={latest}",
                    earliest=earliest,
                    latest=latest,
                )
            if rows and cur < earliest - 1:
                raise CursorError(
                    "cursor_expired",
                    f"事件游标已过期（缓冲最早序号为 {earliest}）: cursor={cur}",
                    earliest=earliest,
                    latest=latest,
                )
            rows = [r for r in rows if int(r.get("sequence") or 0) > cur]
        if name:
            rows = [r for r in rows if r.get("name") == name]
        sliced = rows[: max(1, int(limit))]
        next_cursor = int(sliced[-1]["sequence"]) if sliced else (int(cursor) if cursor is not None else latest)
        return {
            "cursor": next_cursor,
            "latest": latest,
            "events": sliced,
        }

    def recent(self, limit: int = 50, name: Optional[str] = None) -> List[Dict[str, Any]]:
        rows = list(self._recent)
        if name:
            rows = [r for r in rows if r.get("name") == name]
        rows.reverse()                       # 最新的在前
        return rows[:max(1, int(limit))]

    def status(self) -> Dict[str, Any]:
        by_plugin: Dict[str, int] = {}
        for b in self._subs.values():
            for s in b:
                if s.plugin_id:
                    by_plugin[s.plugin_id] = by_plugin.get(s.plugin_id, 0) + 1
        return {
            "subscriptions": sum(len(b) for b in self._subs.values()),
            "by_plugin": by_plugin,
            "buffered": len(self._recent),
            "in_flight": len(self._pending),
            "record_unwatched": self.record_unwatched,
            "stats": dict(self.stats),
            "registry_size": len(EVENTS),
        }


# ====================================================================== 进程单例
_bus: Optional[EventBus] = None


def get_bus() -> EventBus:
    """取全局总线 (没有就建一个空的)。"""
    global _bus
    if _bus is None:
        _bus = EventBus()
    return _bus


def set_bus(bus: Optional[EventBus]) -> None:
    global _bus
    _bus = bus


def emit(name: str, payload: Optional[Dict[str, Any]] = None, **kw: Any) -> int:
    """进程级便捷发布。宿主各模块用它发事件, 未初始化总线时静默返回 0。"""
    if _bus is None:
        return 0
    try:
        return _bus.publish(name, payload, **kw)
    except Exception:
        # 事件总线永远不能把宿主带崩 —— 这是框架级兜底
        return 0