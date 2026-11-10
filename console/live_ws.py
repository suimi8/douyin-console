# -*- coding: utf-8 -*-
"""Real-UID live chat over the browser WebSocket push channel.

The ``/webcast/im/fetch/preview/`` HTTP endpoint intentionally masks viewer
identity: every chat user arrives as ``user_id=111111`` / ``nick***``.  The
page's ``/webcast/im/push/v2/`` WebSocket, however, carries the real numeric
uid, nickname and sec_uid.  This module opens a headless Chromium page (the
page creates the room-bound signature itself), listens to that WebSocket and
turns ``WebcastChatMessage`` frames into the same event dicts the HTTP chat
decoder produces.

It is deliberately read-only: no chat/DM is sent, only frames are observed.
"""
from __future__ import annotations

import asyncio
import gzip
import io
import time
from typing import Any, AsyncIterator, Callable, Dict, List, Optional, Tuple

from . import chat as _chat

# 2026-10-20 实测部分房间的 WS Chat 用户是低置信度 (仅 f1 短 id + f2 short_id,
# 无 f38/sec_uid, f2 字符串也不像 uid). 对这类房间:
#   - 默认丢弃 row, 避免上游拿'疑似 uid'当作真实用户
#   - 但如确有需要可加入 REAL_UID_ROOMS 允许低置信度字段进入 db
REAL_UID_ROOMS: "frozenset[str]" = frozenset({
    "7698038577816800041",   # 2026-10-19 WS 抓包: 真实 SEC_UID 100% 可读
    "7698634242217397046",   # 2026-10-20 ws_capture_live.py 真实 uid+sec_uid
})


def _varint(buf: bytes, i: int) -> Tuple[int, int]:
    r = s = 0
    while i < len(buf):
        b = buf[i]
        i += 1
        r |= (b & 0x7F) << s
        s += 7
        if not b & 0x80:
            return r, i
    return r, i


def parse_push_frame(buf: bytes) -> Tuple[Optional[int], Dict[str, str],
                                          str, bytes]:
    """PushFrame -> (seq, headers, payload_type, payload).

    The live ``push/v2`` channel stores payload_type in f7 and payload in f8;
    the old preview channel used f6/f7.  Both are accepted.
    """
    fields = _chat._fields(bytes(buf))
    headers: Dict[str, str] = {}
    for fn, wt, v in fields:
        if fn == 5 and wt == 2:
            hs = _chat._fields(bytes(v))
            k = _chat._get(hs, 1, 2)
            val = _chat._get(hs, 2, 2)
            if isinstance(k, (bytes, bytearray)):
                headers[k.decode("utf-8", "replace")] = (
                    val.decode("utf-8", "replace")
                    if isinstance(val, (bytes, bytearray)) else "")
    p7 = _chat._get(fields, 7, 2)
    p6 = _chat._get(fields, 6, 2)
    pt7 = p7.decode("utf-8", "replace") if isinstance(p7, (bytes, bytearray)) else ""
    pt6 = p6.decode("utf-8", "replace") if isinstance(p6, (bytes, bytearray)) else ""
    if pt7 in ("msg", "hb", "ack"):
        pt = pt7
        payload = _chat._get(fields, 8, 2)
    elif pt6 in ("msg", "hb", "ack"):
        pt = pt6
        payload = _chat._get(fields, 7, 2)
    else:
        pt = pt6 or pt7
        payload = (_chat._get(fields, 8, 2)
                   or _chat._get(fields, 7, 2) or b"")
    seq = _chat._get(fields, 1, 0)
    return (seq if isinstance(seq, int) else None), headers, pt, bytes(payload or b"")


def parse_response(buf: bytes) -> List[Tuple[str, bytes]]:
    """Response -> [(method, message_payload), ...]."""
    out: List[Tuple[str, bytes]] = []
    for fn, wt, v in _chat._fields(bytes(buf)):
        if fn != 1 or wt != 2:
            continue
        ms = _chat._fields(bytes(v))
        method = _chat._get(ms, 1, 2)
        payload = _chat._get(ms, 2, 2)
        if isinstance(method, (bytes, bytearray)):
            out.append((method.decode("utf-8", "replace"),
                        bytes(payload or b"")))
    return out


def decode_frame(frame: bytes) -> List[Tuple[str, bytes]]:
    """Decode one WebSocket frame into ``(method, protobuf payload)`` pairs."""
    _seq, _headers, pt, payload = parse_push_frame(frame)
    if pt != "msg" or not payload:
        return []
    if payload[:2] == b"\x1f\x8b":
        try:
            payload = gzip.GzipFile(fileobj=io.BytesIO(payload)).read()
        except Exception:
            return []
    return parse_response(payload)


def _msg_id(wrapper: Any) -> str:
    if not isinstance(wrapper, (bytes, bytearray)):
        return ""
    fs = _chat._fields(bytes(wrapper))
    mid = _chat._get(fs, 2, 0)
    return str(mid) if isinstance(mid, int) else ""


def parse_chat_payload(buf: bytes, *,
                       real_uid_ok: bool = False) -> Optional[Dict[str, Any]]:
    """Parse either WS-direct or HTTP-wrapper ChatMessage payload.

    WS direct layout (observed 2026-10-20)::

        f1 = {f1: "WebcastChatMessage", f2: msg_id}
        f2 = User
        f3 = text
        f15 = timestamp(sec)

    HTTP preview layout: f1 = "WebcastChatMessage", f2 = inner payload, where
    the inner payload has f1 = msg_id, f2 = User, f3 = text, f15 = timestamp.

    ``real_uid_ok`` 允许低置信度 uid (f1/f2 字符串) 进入返回值; 默认关闭
    (只把「有 f38 或 sec_uid 的用户」当作真实用户, 避免上游误判).
    """
    fields = _chat._fields(bytes(buf))
    head = _chat._u8(_chat._get(fields, 1, 2) or b"")
    if head and head != "WebcastChatMessage":
        return None

    direct = _chat._get(fields, 3, 2) is not None
    if direct:
        user = _chat._sub(_chat._get(fields, 2, 2))
        text = _chat._u8(_chat._get(fields, 3, 2) or b"") or ""
        ts = _chat._get(fields, 15, 0)
        mid = _msg_id(_chat._get(fields, 1, 2))
    else:
        inner = _chat._sub(_chat._get(fields, 2, 2))
        if not inner:
            return None
        user = _chat._sub(_chat._get(inner, 2, 2))
        text = _chat._u8(_chat._get(inner, 3, 2) or b"") or ""
        ts = _chat._get(inner, 15, 0)
        mid = _msg_id(_chat._get(inner, 1, 2))
    if not user:
        return None

    nickname = (_chat._u8(_chat._get(user, 3, 2) or b"")
                or _chat._u8(_chat._get(user, 68, 2) or b"") or "")
    # 身份可信度: f38 (任意字符串) 或 sec_uid 存在 = 高置信度;
    # 只有 f2/f1 数字 sla 没有 sec_uid/f38 = 低置信度, 默认 (real_uid_ok=False)
    # 直接丢弃 row, 避免上游把疑似 uid 当真实用户.
    def _s(fn: int, wt: int) -> str:
        val = _chat._get(user, fn, wt)
        if wt == 2 and isinstance(val, (bytes, bytearray)):
            return _chat._u8(val)
        if wt == 0 and isinstance(val, int):
            return str(val)
        return ""

    f38_s = _s(38, 2)
    f2_s = _s(2, 0)
    f1_s = _s(1, 0)
    sec_uid = _chat._u8(_chat._get(user, 46, 2) or b"") or ""
    strong = bool(f38_s or sec_uid)
    uid = ""
    for cand in (f38_s, f2_s, f1_s):
        if cand.isdigit() and cand not in ("0", "111111"):
            uid = cand
            break
    if not uid and real_uid_ok:
        # 允许列表 rooms: f38 可能是字母 salted id (如 WNN_WINONA), 而
        # 数字 f2 / f1 也常见于 "长安浥" 这类低置信度消息 —— 拿到哪
        # 种都可以给上游 (真实用户提供手工排查).
        for cand in (f38_s, f2_s, f1_s):
            if cand and cand not in ("0", "111111"):
                uid = cand
                break
    if not strong and not real_uid_ok:
        uid = ""
    try:
        ts_i = float(ts or 0)
    except (TypeError, ValueError):
        ts_i = 0.0
    if ts_i > 1e12:
        ts_i /= 1000.0
    if not text and not nickname:
        return None
    is_lottery = any(h in text for h in _chat.LOTTERY_HINTS)
    return {
        "kind": "chat",
        "nickname": nickname,
        "content": text,
        "user_id": uid,
        "sec_uid": sec_uid,
        "ts": int(ts_i) if ts_i else 0,
        "msg_id": mid,
        "is_lottery": is_lottery,
        "tokens": _chat.BRACKET_RE.findall(text),
        "source": "ws",
    }


async def _maybe_call(cb: Callable[[bytes], Any], payload: bytes) -> None:
    """Await plain or coroutine callbacks uniformly."""
    res = cb(payload)
    if asyncio.iscoroutine(res):
        await res


class WSRoomStream:
    """Reconnectable browser-backed real-UID chat stream for one room."""

    def __init__(self, acct: Any, room_id: str, web_rid: str,
                 retry_s: float = 5.0, idle_s: float = 120.0,
                 real_uid_ok: Optional[bool] = None):
        self.acct = acct
        self.room_id = str(room_id)
        self.web_rid = str(web_rid)
        # 房间允许列表: 给线上实测过的房间打开"低置信度 uid 也收"开关.
        # 调用方可用 real_uid_ok 显式覆盖.
        self.real_uid_ok = (self.room_id in REAL_UID_ROOMS
                            if real_uid_ok is None else bool(real_uid_ok))
        self.retry_s = max(1.0, float(retry_s))
        self.idle_s = max(30.0, float(idle_s))
        self.connected = False
        self.frames = 0
        self.chats = 0
        self.last_frame_ts = 0.0
        self.last_error = ""

    async def _run_once(self,
                        on_event: Callable[[Dict[str, Any]], Any],
                        on_ready: Optional[Callable[[], Any]] = None,
                        on_box: Optional[Callable[[bytes], Any]] = None) -> None:
        from . import live_browser

        # 共享同一个 Chromium: 每房间只建一个隔离 context。
        try:
            context = await live_browser.new_context(acct=self.acct)
        except Exception as exc:                         # noqa: BLE001
            raise RuntimeError("browser unavailable: %s" % exc)
        async with live_browser.guard(context):
            try:
                page = await context.new_page()
                queue: asyncio.Queue = asyncio.Queue(maxsize=2000)
                ready = asyncio.Event()
                holder: Dict[str, Any] = {}

                def put(item: Any) -> None:
                    try:
                        queue.put_nowait(item)
                    except asyncio.QueueFull:
                        pass

                def on_ws(ws: Any) -> None:
                    if "/im/push" not in (ws.url or ""):
                        return
                    holder["ws"] = ws

                    def on_frame(payload: Any) -> None:
                        if isinstance(payload, str):
                            payload = payload.encode("utf-8", "replace")
                        put(bytes(payload))

                    ws.on("framereceived", on_frame)
                    ws.on("close", lambda *_: put(None))
                    ready.set()

                page.on("websocket", on_ws)
                target = "https://live.douyin.com/%s" % self.web_rid
                await page.goto(target, wait_until="domcontentloaded",
                                timeout=45000)
                try:
                    await asyncio.wait_for(ready.wait(), timeout=30.0)
                except asyncio.TimeoutError:
                    raise RuntimeError("no live push websocket")
                self.connected = True
                self.last_error = ""
                if on_ready is not None:
                    res = on_ready()
                    if asyncio.iscoroutine(res):
                        await res
                last = time.time()
                while True:
                    try:
                        item = await asyncio.wait_for(queue.get(), timeout=5.0)
                    except asyncio.TimeoutError:
                        if time.time() - last > self.idle_s:
                            raise RuntimeError("websocket idle")
                        continue
                    if item is None:
                        raise RuntimeError("websocket closed")
                    self.frames += 1
                    self.last_frame_ts = time.time()
                    last = self.last_frame_ts
                    for method, payload in decode_frame(item):
                        if method == "LuckyBoxMessage" and on_box is not None:
                            try:
                                await _maybe_call(on_box, payload)
                            except Exception:                      # noqa: BLE001
                                pass
                            continue
                        if method != "WebcastChatMessage":
                            continue
                        ev = parse_chat_payload(payload,
                                                real_uid_ok=self.real_uid_ok)
                        if not ev:
                            continue
                        ev["room_id"] = self.room_id
                        self.chats += 1
                        res = on_event(ev)
                        if asyncio.iscoroutine(res):
                            await res
            finally:
                self.connected = False

    async def run(self,
                  on_event: Callable[[Dict[str, Any]], Any],
                  on_ready: Optional[Callable[[], Any]] = None,
                  on_box: Optional[Callable[[bytes], Any]] = None) -> None:
        backoff = self.retry_s
        while True:
            started = time.time()
            try:
                await self._run_once(on_event, on_ready, on_box)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.last_error = "%s: %s" % (type(exc).__name__, exc)
                if time.time() - started > 60.0:
                    backoff = self.retry_s
                await asyncio.sleep(backoff)
                backoff = min(60.0, backoff * 2.0)
            else:
                backoff = self.retry_s
                await asyncio.sleep(self.retry_s)
