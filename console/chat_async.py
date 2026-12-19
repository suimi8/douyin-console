# -*- coding: utf-8 -*-
"""P0-e: 异步弹幕采集器。

与 ``chat.py`` 的 ``ChatPoller`` 共用同一套 protobuf 解码函数
(``walk_messages`` / ``_extract_chat`` / ``_extract_stats``), 因此
同步与异步解出的结构完全一致。

并发模型
--------
``AsyncChatStream.astream()`` 是一个 ``async generator``, 每个房间一个
独立实例; 房间之间通过 asyncio 协作, 不会互相阻塞。配合
``scheduler.RateLimiter`` 可做到账号级限速, 避免风控。
"""
from __future__ import annotations

import asyncio
import re
import time
from typing import Any, AsyncIterator, Dict, List, Optional

from . import chat as _sync
from .http import DouyinHttp, build_url, get_http, sign_params, web_headers
from .webcast_async import build_chat_params

CHAT_PATH = "/webcast/im/fetch/preview/"
BRACKET_RE = _sync.BRACKET_RE
LOTTERY_HINTS = _sync.LOTTERY_HINTS


class AsyncChatPoller:
    """``/webcast/im/fetch/preview/`` 异步增量长轮询 (只读)。"""

    def __init__(self, client, acct, room_id: str,
                 http: Optional[DouyinHttp] = None,
                 limiter: Any = None, interval: float = 2.6,
                 timeout: float = 25.0,
                 state: Optional[Dict[str, Any]] = None):
        self.client = client
        self.acct = acct
        self.room_id = str(room_id)
        self.http = http or get_http()
        self.limiter = limiter
        self.interval = max(1.5, float(interval))
        self.timeout = timeout
        # 跨采集窗口复用的游标状态 (collector 每个房间持有一份):
        # internal_src 就是服务端下发的增量游标 (internal_ext), 之前每 15 秒
        # 新建 poller 都会丢掉它, 只能从空游标重新拉; 持久化后窗口之间连续。
        # 传 None 时行为与旧版完全一致 (live_hub 等单次调用不受影响)。
        self._state = state
        base = state or {}
        self.internal_src: Optional[str] = base.get("internal_src") or None
        self.seq = int(base.get("seq") or 1)
        self.wrds_v = str(base.get("wrds_v") or "")
        seen = base.get("seen")
        self._seen: set = seen if isinstance(seen, set) else set()
        self.polls = 0
        self.bytes_total = 0
        self.errors = 0

    def _sync_state(self) -> None:
        """把本窗口更新过的游标写回共享 state (无 state 时零开销)。"""
        if self._state is None:
            return
        self._state["internal_src"] = self.internal_src
        self._state["seq"] = self.seq
        self._state["wrds_v"] = self.wrds_v
        self._state["seen"] = self._seen
        # 去重集合只在短窗口内有意义, 无上限会随运行时长一直涨。
        if len(self._seen) > 4000:
            self._seen.clear()

    async def poll_once(self) -> tuple[List[Dict[str, Any]], Dict[str, Any]]:
        params = build_chat_params(self.acct, self.room_id, self.internal_src)
        qs, sig_headers = sign_params(self.client.signer, params)
        url = build_url("live.douyin.com", CHAT_PATH, qs, sig_headers["X-Bogus"])
        h = web_headers(self.acct.cookies, sig_headers, "https://live.douyin.com/", guest=True)
        h["Accept"] = "*/*"
        resp = await self.http.fetch(url, headers=h, timeout=self.timeout,
                                     limiter=self.limiter)
        self.polls += 1
        self.bytes_total += len(resp.body)
        body = resp.body

        m = re.search(rb"internal_src:[\x20-\x7e]{20,240}", body)
        if m:
            self.internal_src = m.group().decode("ascii", "replace")
        m = re.search(rb"seq:(\d+)", body)
        if m:
            self.seq = int(m.group(1))
        m = re.search(rb"wrds_v:(\d+)", body)
        if m:
            self.wrds_v = m.group(1).decode()
        self._sync_state()

        meta = {"bytes": len(body), "poll": self.polls, "seq": self.seq,
                "content_type": resp.headers.get("content-type"),
                "elapsed_ms": int(resp.elapsed * 1000)}
        return self._decode(body), meta

    def _decode(self, body: bytes) -> List[Dict[str, Any]]:
        # 通道限制 (2026-10-18 实测, 不要据此判断代码是否有 bug):
        # `/webcast/im/fetch/preview/` + identity=audience **不下发**
        # WebcastLikeMessage / WebcastMemberMessage / WebcastSocialMessage。
        # 实测条件: 4 个真实开播房间 (最高 1.09 万在线) 累计约 4 分钟,
        # 外加 need_persist_msg_count=100 / fetch_rule=2 / identity=user /
        # 去掉 preview 走 /webcast/im/fetch/ 四种变体, 三类消息命中数全为 0。
        # 所以下面 `_sync.EVENT_PARSERS` 那三个解析器在当前通道上是
        # "结构正确但拿不到数据", 将来 WS 通道打通后无需改这里即可直接生效。
        events: List[Dict[str, Any]] = []
        try:
            msgs = _sync.walk_messages(body)
        except Exception:
            return events
        seen_types = []
        for m in msgs:
            t = m["type"]
            seen_types.append(t)
            if t == "WebcastChatMessage":
                d = _sync._extract_chat(m["node"])
                if not d.get("content") and not d.get("nickname"):
                    continue
                mid = d.get("msg_id") or (
                    d.get("user_id", "") + "|" + d.get("content", ""))
                if mid in self._seen:
                    continue
                self._seen.add(mid)
                txt = d.get("content") or ""
                events.append({
                    "kind": "chat", "room_id": self.room_id, **d,
                    "tokens": BRACKET_RE.findall(txt),
                    "is_lottery": any(h in txt for h in LOTTERY_HINTS),
                })
            elif t == "WebcastRoomStatsMessage":
                st = _sync._extract_stats(m["node"])
                if st.get("online_user_count") is not None:
                    events.append({"kind": "stats", "room_id": self.room_id, **st})
            elif t in _sync.EVENT_PARSERS:
                # 点赞/进场/分享: 复用 chat.py 的解析器, 避免两份逻辑各写一遍走样。
                # 解析失败时 extract_event 返回 kind="event" + fields 形状, 不会冒充成功。
                ev = _sync.extract_event(t, m["node"])
                if ev:
                    ev.setdefault("room_id", self.room_id)
                    events.append(ev)
            else:
                events.append({"kind": "event", "room_id": self.room_id, "type": t})
        for t in dict.fromkeys(seen_types):
            events.append({"kind": "type_seen", "type": t})
        return events

    async def astream(self, seconds: float = 15.0,
                      stop: Optional[asyncio.Event] = None) -> AsyncIterator[Dict[str, Any]]:
        """持续产出事件; ``stop`` 可外部中断。"""
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if stop is not None and stop.is_set():
                yield {"kind": "stopped"}
                return
            try:
                events, meta = await self.poll_once()
                yield {"kind": "poll", "room_id": self.room_id, **meta}
                for e in events:
                    yield e
            except asyncio.CancelledError:
                raise
            except Exception as exc:                  # noqa: BLE001
                self.errors += 1
                yield {"kind": "error", "room_id": self.room_id,
                       "error": "%s: %s" % (type(exc).__name__, exc)}
            await asyncio.sleep(self.interval)


# ====================================================================== 汇总
def summarize(events: List[Dict[str, Any]], room_id: str,
              window_seconds: float = 0.0) -> Dict[str, Any]:
    """把一批事件聚合成窗口报告 (与 chat.collect 的输出对齐)。"""
    chats = [e for e in events if e.get("kind") == "chat"]
    speech = [c for c in chats if not c.get("is_lottery")]
    stats = [e for e in events if e.get("kind") == "stats"]
    # 点赞/进场/分享: 原样带出, 由 collector 决定聚合与 emit (不落库)
    room_events = [e for e in events
                   if e.get("kind") in ("like", "member", "social")]
    types: Dict[str, int] = {}
    bracket: Dict[str, int] = {}
    by_user: Dict[str, Dict[str, Any]] = {}
    plain = 0
    for e in events:
        if e.get("kind") == "event":
            types[e.get("type", "?")] = types.get(e.get("type", "?"), 0) + 1
        elif e.get("kind") == "type_seen":
            types.setdefault(e["type"], 0)
    # 高频发言只统计真实发言; 福袋口令不能算"活跃", 否则抽奖机器人会霸榜。
    for c in speech:
        k = c.get("user_id") or c.get("nickname") or "?"
        rec = by_user.setdefault(k, {"user_id": c.get("user_id", ""),
                                     "nickname": c.get("nickname", ""),
                                     "count": 0, "contents": []})
        rec["count"] += 1
        if len(rec["contents"]) < 3:
            rec["contents"].append(c.get("content", ""))
    for c in chats:
        toks = BRACKET_RE.findall(c.get("content") or "")
        if toks:
            for t in toks:
                bracket[t] = bracket.get(t, 0) + 1
        else:
            plain += 1
    top = sorted(by_user.values(), key=lambda x: -x["count"])[:20]
    online = [s["online_user_count"] for s in stats
              if s.get("online_user_count") is not None]
    latest = stats[-1] if stats else {}
    messages = [{"nickname": c.get("nickname"),
                 "content": c.get("content"),
                 "ts": c.get("ts"), "user_id": c.get("user_id"),
                 "msg_id": c.get("msg_id"),
                 "is_lottery": bool(c.get("is_lottery")),
                 "tokens": c.get("tokens") or []}
                for c in chats]
    return {
        "room_id": room_id,
        "window_seconds": round(window_seconds, 1),
        "total": len(chats),
        "plain_text": plain,
        "speech_total": len(speech),
        "lottery_excluded": len(chats) - len(speech),
        "unique_speakers": len(by_user),
        "top_speakers": top,
        "bracket_tokens": dict(sorted(bracket.items(), key=lambda x: -x[1])[:20]),
        "danmaku_rate_per_min": (round(len(chats) / window_seconds * 60, 2)
                                 if window_seconds > 0 else None),
        "room_stats": {
            "online_user_count": latest.get("online_user_count"),
            "online_bucket": latest.get("online_bucket"),
            "online_label": latest.get("online_label"),
            "stat_unlabeled_6": latest.get("stat_unlabeled_6"),
            "online_series": online,
        },
        "types_seen": types,
        "room_events": room_events,
        # messages 保持最近 30 条的旧契约 (前端/API 兼容);
        # all_messages 给采集器落库, 否则高频统计永远只有最后一小段。
        "messages": messages[-30:],
        "all_messages": messages,
    }


async def collect_async(client, acct, room_id: str, seconds: float = 15.0,
                        interval: float = 2.6,
                        http: Optional[DouyinHttp] = None,
                        limiter: Any = None,
                        state: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """异步采集一个窗口并汇总。``state`` 用于跨窗口复用 chat 游标。"""
    p = AsyncChatPoller(client, acct, room_id, http=http, limiter=limiter,
                        interval=interval, state=state)
    events: List[Dict[str, Any]] = []
    t0 = time.monotonic()
    async for ev in p.astream(seconds=seconds):
        events.append(ev)
    el = time.monotonic() - t0
    out = summarize(events, room_id, window_seconds=el)
    out["polls"] = p.polls
    out["bytes"] = p.bytes_total
    out["errors"] = p.errors
    return out