# -*- coding: utf-8 -*-
"""P1-b: 多直播间常驻采集器。

对应需求
--------
* 「每个直播间支持多开且互相不占用」 -> 每个房间一个独立 asyncio task,
  共享 HTTP 连接池与账号令牌桶, 互不阻塞。
* 「动态更新不占用主线程、不崩溃」 -> 任务由 ``TaskSupervisor`` 托管,
  异常自动重启 + 指数退避 + 重启预算熔断。
* 「动态可控」 -> 采集内容开关、轮询间隔全部走 ``Settings``, 热更新后
  下一个周期即生效, 无需重启。
* 「记录所有数据供 AI 分析」 -> 全量落 SQLite。

每个房间采集: 房间信息 / 在线人数 / 弹幕 / 礼物(经目录映射) /
观众榜 / 福袋(需已知 lottery_id)。
"""
from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import re
import time
import uuid
from collections import deque
from typing import Any, Deque, Dict, List, Optional

from . import chat_async as chatamod
from . import webcast_async as wamod
from .aweme_async import kind_of
from .events import emit as _emit
from .live_bus import LiveEventBus
from .scheduler import TaskSupervisor
from .settings import Settings
from .store import Store

BRACKET_RE = chatamod.BRACKET_RE


def normalize_room_ids(values: Any) -> List[str]:
    """把前端/配置里的房间列表归一化: 去空白、去重、兼容整条直播间链接。

    ``room.default_rooms`` 落库的是 room_id 字符串数组, 但用户可能从浏览器
    地址栏直接粘贴 ``https://live.douyin.com/123456789``, 所以这里取最后一段
    5 位以上的数字; 解析不出来就原样保留 (交给采集器报错, 不静默丢数据)。
    """
    if isinstance(values, str):
        values = [values]
    if not isinstance(values, (list, tuple)):
        return []
    out: List[str] = []
    for v in values:
        s = str(v or "").strip()
        if not s:
            continue
        nums = re.findall(r"\d{5,}", s)
        rid = nums[-1] if nums else s
        if rid not in out:
            out.append(rid)
        if len(out) >= 200:
            break
    return out



def _accepts_account_kwarg(fn: Any) -> bool:
    """``fn`` 是否接受 ``account_id`` 关键字 (旧 store 兼容探针)。"""
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return False
    if "account_id" in params:
        return True
    return any(p.kind == inspect.Parameter.VAR_KEYWORD
               for p in params.values())


def _sample_payload(rc: "RoomCollector", out: Dict[str, Any]) -> Dict[str, Any]:
    """把一轮采集结果压成 room.sample 事件的 payload (只取插件常用字段)。"""
    chat = out.get("chat") or {}
    room = out.get("room") or {}
    return {"room_id": rc.room_id, "account_id": rc.owner_account_id,
            "ts": time.time(), "title": rc.title,
            "anchor_id": rc.anchor_id, "anchor_name": rc.anchor_name,
            "status": room.get("status"), "online_user_count": chat.get("online"),
            "like_count": room.get("like_count"),
            "danmaku_total": chat.get("total"),
            "danmaku_speech": chat.get("speech"),
            "danmaku_rate_per_min": chat.get("rate"),
            "unique_speakers": chat.get("speakers"),
            "cycles": rc.cycles, "errors": out.get("errors") or []}


# --------------------------------------------------------------------------
# P3: 点赞 / 进场 / 分享 -> room.like / room.member / room.social
# --------------------------------------------------------------------------
# 为什么要在这里聚合而不是逐条 emit:
# 点赞是洪峰消息 (一次连击就是几十上百条), 逐条 emit 会把插件总线打爆;
# 所以按用户把 count 累加、total 取最新值, 一个窗口一个用户只发一条。
# 进场/分享量级小得多, 但同样设上限 (LIKE_/MEMBER_/SOCIAL_CAP) 防止刷屏房间
# 单窗口几千条把同步 handler 拖死。
LIKE_EMIT_CAP = 50
MEMBER_EMIT_CAP = 20
SOCIAL_EMIT_CAP = 20


def _room_event_payloads(rc: "RoomCollector",
                         out: Dict[str, Any]) -> List[tuple]:
    """把一轮里的 like/member/social 事件转成 [(事件名, payload), ...]。

    数据来源是 ``chat.ChatPoller._decode`` 解出的事件; 本通道 (preview +
    audience) 实测并不下发这三类消息, 所以通常返回空列表 —— 这是"服务端没给",
    不是解析失败。解析失败会在 chat 层变成 ``kind="event"`` + ``fields`` 形状,
    不会流到这里冒充成功。
    """
    rows = out.get("room_events") or []
    if not rows:
        return []
    rid = rc.room_id
    picks: List[tuple] = []

    # 1) 点赞: 按用户聚合计次
    likes: Dict[str, Dict[str, Any]] = {}
    for e in rows:
        if e.get("kind") != "like":
            continue
        k = e.get("user_id") or e.get("nickname") or "?"
        rec = likes.setdefault(k, {"user_id": e.get("user_id") or "",
                                   "nickname": e.get("nickname") or "",
                                   "count": 0, "total": 0})
        rec["count"] += int(e.get("count") or 1)
        tot = int(e.get("total") or 0)
        if tot:
            rec["total"] = tot
    for rec in sorted(likes.values(), key=lambda x: -x["count"])[:LIKE_EMIT_CAP]:
        picks.append(("room.like", {"room_id": rid, "user_id": rec["user_id"],
                                    "nickname": rec["nickname"],
                                    "count": rec["count"],
                                    "total": rec["total"] or rec["count"]}))

    # 2) 进场 / 3) 分享: 保序截断
    for kind, name, cap in (("member", "room.member", MEMBER_EMIT_CAP),
                            ("social", "room.social", SOCIAL_EMIT_CAP)):
        n = 0
        for e in rows:
            if e.get("kind") != kind or n >= cap:
                continue
            payload = {"room_id": rid, "user_id": e.get("user_id") or "",
                       "nickname": e.get("nickname") or "",
                       "action": e.get("action") or 0,
                       "action_desc": e.get("action_desc") or ""}
            if kind == "member":
                payload["member_count"] = e.get("member_count")
            else:
                payload["share_type"] = e.get("share_type")
            picks.append((name, payload))
            n += 1
    return picks


class RoomCollector:
    """单个直播间的常驻采集循环。"""

    def __init__(self, mgr: "CollectorManager", room_id: str, client, acct):
        self.mgr = mgr
        self.room_id = str(room_id)
        self.client = client
        self.acct = acct
        # 固定归属账号: 运行期间不再随 manager 的绑定热切换。
        self.owner_account_id = (
            getattr(mgr, "account_id", None)
            or getattr(acct, "account_id", None))
        self.stop_event = asyncio.Event()
        self.cycles = 0
        self.errors = 0
        self.last_error: Optional[str] = None
        self.last_ts: Optional[float] = None
        # ---- 稳定性指标 (供 /api/collector/status 与前端健康列) ----
        # consecutive_errors: 连续「整轮没有有效数据」的次数, 成功一轮即清零。
        # last_ok_ts: 最近一次拿到有效数据的时刻 (epoch 秒)。
        # restarts: 本房间因自愈/异常被重启的次数。
        self.consecutive_errors = 0
        self.last_ok_ts: Optional[float] = None
        self.restarts = 0
        # chat 游标跨采集窗口复用; 自愈时清空 (等价于「重置 chat 游标」)。
        self._chat_state: Dict[str, Any] = {}
        self._last_heal_ts = 0.0
        self.stats: Dict[str, Any] = {
            "samples": 0, "danmaku": 0, "gifts": 0, "ranks": 0,
            "lottery": 0, "errors": 0,
        }
        self.title: Optional[str] = None
        self.anchor_id: Optional[str] = None
        self.anchor_name: Optional[str] = None
        self.lottery_id: Optional[str] = None
        self._box_at: float = 0.0
        self.sec_anchor_id: Optional[str] = None
        self.room_status: Optional[int] = None
        self.offline_cycles = 0
        self._gift_catalog: Optional[Dict[str, Any]] = None
        self._gift_catalog_ts = 0.0
        self._wa: Optional[wamod.WebcastAsync] = None
        self.web_rid: Optional[str] = None
        self._ws_stream: Any = None
        self._ws_task: Optional[asyncio.Task] = None
        self._ws_ready = False
        self._ws_last_chat_ts = 0.0
        self._ws_pending: List[Dict[str, Any]] = []
        self._ws_flush_lock = asyncio.Lock()
        self._ws_speakers: Dict[str, float] = {}
        # WS 实时统计: 本轮条数 / 60 秒速率窗口 (HTTP 15s 窗跳过时使用)。
        self._ws_cycle_chats = 0
        self._ws_cycle_speech = 0
        self._ws_chat_times: Deque[float] = deque(maxlen=5000)

    # ------------------------------------------------------------ 工具
    def _cfg(self) -> Settings:
        return self.mgr.cfg

    async def _log_event(self, topic: str, payload: Any,
                         room_id: Optional[str] = None,
                         source: str = "collector") -> None:
        """写事件日志; 只有 store 支持 account_id 时才传。"""
        kwargs: Dict[str, Any] = {"source": source}
        if _accepts_account_kwarg(self.mgr.store.log_event):
            kwargs["account_id"] = self.owner_account_id
        await self.mgr.store.log_event(topic, payload, room_id, **kwargs)

    async def _write_store(self, method: str, *args, **kwargs) -> Any:
        """调用 store 写方法; 支持 account_id 时自动带上。"""
        fn = getattr(self.mgr.store, method)
        if _accepts_account_kwarg(fn):
            kwargs.setdefault("account_id", self.owner_account_id)
        else:
            kwargs.pop("account_id", None)
        return await fn(*args, **kwargs)

    async def _web(self) -> wamod.WebcastAsync:
        if self._wa is None:
            limiter = await self.mgr.sup.limiters.get(self.acct.account_id)
            self._wa = wamod.make(self.client, self.acct,
                                  http=self.mgr.http, limiter=limiter)
        return self._wa

    def _ensure_ws_task(self) -> None:
        if self._ws_task is not None and not self._ws_task.done():
            return
        if not self.web_rid:
            return
        from .live_ws import WSRoomStream
        try:
            ws_rooms = self._cfg().category("room").get(
                "ws_real_uid_rooms") or []
        except Exception:
            ws_rooms = []
        self._ws_stream = WSRoomStream(self.acct, self.room_id, self.web_rid,
                                       real_uid_ok=self.room_id in ws_rooms)
        self._ws_task = asyncio.create_task(
            self._run_ws(self._ws_stream),
            name="ws-chat-%s" % self.room_id)

    def _stop_ws_task(self) -> None:
        # 保留引用，直到子任务注销发布者并刷完缓存；不能二次取消其 finally。
        task = self._ws_task
        self._ws_ready = False
        if task is not None and not task.done() and not task.cancelling():
            task.cancel()

    async def _flush_ws_chats(self) -> None:
        async with self._ws_flush_lock:
            rows = self._ws_pending
            self._ws_pending = []
        # 低置信度 uid (比如 长安浥 这类房间只给 f2 short_id) 不落库,
        # 避免上游把疑似 uid 当成真实用户 / 撞掉同名 msg_id 真行.
        rows = [r for r in rows if str(r.get("user_id") or "").strip()
                and str(r.get("user_id") or "").isdigit()
                and r["user_id"] != "111111"]
        if not rows:
            return
        if self.mgr.store:
            await self.mgr.store.write_danmaku(rows)
            grows = await self._ws_gift_rows(rows)
            if grows:
                await self.mgr.store.write_gift_events(grows)
                self.stats["gifts"] += sum(g.get("qty", 1) for g in grows)
        self.stats["danmaku"] += len(rows)

    async def _ws_gift_rows(self, rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """把 WS 弹幕里的 ``[礼物口令]`` 映射成 gift_events。

        HTTP 15 秒窗在 WS 就绪后会被跳过；礼物统计不能跟着断，所以这里
        复用同一份礼物目录 (trigger_word_map + diamond_count) 落库。
        """
        if not any(r.get("tokens") for r in rows):
            return []
        try:
            if not self._cfg().category("room").get("capture_gift", True):
                return []
        except Exception:                                # noqa: BLE001
            pass
        try:
            cat = await self.gift_catalog()
        except Exception:                                # noqa: BLE001
            return []
        gifts = (cat or {}).get("gifts") or []
        if not gifts:
            return []
        by_name = {g.get("name"): g for g in gifts if isinstance(g, dict)}
        wmap = (cat or {}).get("trigger_word_map") or {}
        out: List[Dict[str, Any]] = []
        for row in rows:
            toks = row.get("tokens") or []
            if not toks:
                continue
            counts: Dict[str, int] = {}
            for tok in toks:
                counts[tok] = counts.get(tok, 0) + 1
            for tok, qty in counts.items():
                mapped = wmap.get(tok)
                gift = by_name.get(mapped or tok)
                if not gift:
                    continue
                dia = gift.get("diamond_count")
                out.append({
                    "room_id": self.room_id,
                    "account_id": self.owner_account_id,
                    "ts": row.get("ts") or time.time(),
                    "token": tok,
                    "gift_name": gift.get("name") or mapped,
                    "gift_id": gift.get("id"),
                    "diamond_count": dia,
                    "diamond_total": (dia or 0) * qty,
                    "qty": qty,
                })
        return out

    async def _run_ws(self, stream: Any) -> None:
        bus = getattr(self.mgr, "live_bus", None)

        async def on_ready() -> None:
            self._ws_ready = True
            if bus is not None:
                # 登记为发布者: 之后 SSE 订阅时优先走这条实时通道
                bus.publisher_open(self.owner_account_id, self.room_id)
                bus.publish(self.owner_account_id, self.room_id,
                            {"kind": "ws_ready", "room_id": self.room_id,
                             "web_rid": self.web_rid})
            try:
                await self._log_event(
                    "collector.ws_ready",
                    {"room_id": self.room_id, "web_rid": self.web_rid},
                    self.room_id)
            except Exception:
                pass

        async def on_event(ev: Dict[str, Any]) -> None:
            self._ws_ready = True
            now = time.time()
            self._ws_last_chat_ts = now
            uid = str(ev.get("user_id") or "")
            content = ev.get("content") or ""
            ets = ev.get("ts") or now
            try:
                ets = float(ets)
            except (TypeError, ValueError):
                ets = now
            if not (1e9 < ets < 1e10):
                ets = now
            if bus is not None:
                # 先广播再入库: SSE 面板按 <1s 延迟接收 (任务 4)
                bus.publish(self.owner_account_id, self.room_id, {
                    "kind": "chat", "room_id": self.room_id,
                    "msg_id": str(ev.get("msg_id") or ""),
                    "ts": ets, "user_id": uid,
                    "nickname": ev.get("nickname") or "",
                    "content": content,
                    "is_lottery": bool(ev.get("is_lottery")),
                    "source": "ws"})
            if not uid:
                return
            self._ws_speakers[uid] = now
            if len(self._ws_speakers) > 2000:
                cutoff = now - 600
                self._ws_speakers = {
                    k: ts for k, ts in self._ws_speakers.items()
                    if ts >= cutoff}
            ts = ets
            mid = str(ev.get("msg_id") or "")
            if not mid:
                mid = "%s-%s" % (self.room_id, hashlib.sha1(
                    ("%s|%s|%s" % (uid, content, ts)).encode("utf-8")
                ).hexdigest()[:20])
            self._ws_pending.append({
                "room_id": self.room_id,
                "account_id": self.owner_account_id,
                "msg_id": mid, "ts": ts, "user_id": uid,
                "nickname": ev.get("nickname") or "",
                "content": content,
                "is_lottery": bool(ev.get("is_lottery")),
                "tokens": ev.get("tokens") or BRACKET_RE.findall(content)})
            if len(self._ws_pending) >= 20:
                await self._flush_ws_chats()
            self._ws_cycle_chats += 1
            if not ev.get("is_lottery"):
                self._ws_cycle_speech += 1
            self._ws_chat_times.append(now)

        async def on_box(payload: bytes) -> None:
            """LuckyBoxMessage 透传: 提取 17-20 位候选 lottery 并核验后锁定。"""
            now = time.time()
            try:                                            # noqa: BLE001
                text = payload.decode("utf-8", "replace")
            except Exception:
                return
            cands = set(re.findall(r"\b(\d{17,20})\b", text)) or set(
                re.findall(r"\b(\d{15,20})\b", text))
            if not cands:
                return
            # 核验: 候选 id 逐个过 check_user_right, ok 才采纳 (不虚构契约)
            try:
                wa = await self._web()
            except Exception:                              # noqa: BLE001
                wa = None
            if wa is None:
                return
            for cand in sorted(cands)[:3]:
                try:
                    lr = await wa.lottery_rights(
                        self.room_id, cand, self.anchor_id or "")
                except Exception:                          # noqa: BLE001
                    lr = None
                if lr and (lr.get("ok") or lr.get("status_code") == 0):
                    self.lottery_id = cand
                    self._box_at = now
                    try:
                        await self._log_event(
                            "collector.lottery_push",
                            {"room_id": self.room_id, "lottery_id": cand},
                            self.room_id)
                    except Exception:                      # noqa: BLE001
                        pass
                    if bus is not None:
                        bus.publish(self.owner_account_id, self.room_id, {
                            "kind": "lottery_push", "room_id": self.room_id,
                            "lottery_id": cand})
                    break

        try:
            await stream.run(on_event, on_ready, on_box)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self._ws_ready = False
            self.last_error = "ws:%s" % type(exc).__name__
            try:
                await self._log_event(
                    "collector.ws_error",
                    {"room_id": self.room_id, "error": str(exc)[:300]},
                    self.room_id)
            except Exception:
                pass
        finally:
            self._ws_ready = False
            if bus is not None:
                bus.publisher_close(self.owner_account_id, self.room_id)
                bus.publish(self.owner_account_id, self.room_id,
                            {"kind": "ws_off", "room_id": self.room_id})
            await self._flush_ws_chats()

    async def gift_catalog(self, max_age: float = 3600.0) -> Optional[Dict[str, Any]]:
        """礼物目录缓存 (1 小时内复用, 避免每房间都拉 3.6 MB)。"""
        now = time.time()
        if self._gift_catalog and now - self._gift_catalog_ts < max_age:
            return self._gift_catalog
        shared = await self.mgr.shared_gift_catalog(max_age)
        self._gift_catalog = shared
        self._gift_catalog_ts = now
        return shared

    def stop(self) -> None:
        self.stop_event.set()
        self._stop_ws_task()

    # ------------------------------------------------------------ 健康 / 自愈
    def _error_threshold(self) -> int:
        try:
            return max(1, int(self._cfg().get("room.error_threshold", 5)))
        except Exception:                                # noqa: BLE001
            return 5

    def _stale_timeout(self) -> float:
        try:
            return max(30.0, float(self._cfg().get("room.stale_timeout_s", 300.0)))
        except Exception:                                # noqa: BLE001
            return 300.0

    def reset_chat_cursor(self) -> None:
        """清空本房间的 chat 游标 (internal_src / seq / 去重集合)。

        下一轮 collect_async 会从空游标重新建连, 用于「长时间无数据」自愈。
        """
        self._chat_state.clear()

    def health(self) -> str:
        """ok / degraded / down —— 只做本地判定, 不发请求。"""
        if self.stop_event.is_set() or self.offline_cycles >= 3:
            return "down"
        if self.consecutive_errors >= self._error_threshold():
            return "down"
        if self.consecutive_errors > 0 or self.last_error:
            return "degraded"
        # 直播中却长时间没有有效数据: 自愈之前先标降级, 让 UI 能看见。
        ref = self.last_ok_ts or getattr(self, "started_at", None)
        if self.room_status == 2 and ref and \
                time.time() - float(ref) > self._stale_timeout():
            return "degraded"
        return "ok"

    async def _self_heal_stale(self) -> None:
        """长时间无数据: 重新拉一次 room_info 并重置 chat 游标。"""
        now = time.time()
        ref = self.last_ok_ts or getattr(self, "started_at", None) or now
        err: Optional[str] = None
        info_ok = False
        try:
            wa = await self._web()
            r = await wa.room_info(self.room_id, timeout=15.0)
            d = r.get("data") or {}
            if d:
                info_ok = True
                self.title = d.get("title") or self.title
                self.anchor_id = str(d.get("owner_user_id") or "") or self.anchor_id
                self.anchor_name = (d.get("owner") or {}).get("nickname") or self.anchor_name
                self.room_status = d.get("status")
            else:
                err = "room_info:%s" % (r.get("verdict") or r.get("error") or "empty")
        except Exception as e:                            # noqa: BLE001
            err = "%s: %s" % (type(e).__name__, e)
        self.reset_chat_cursor()
        self._last_heal_ts = time.time()
        try:
            await self._log_event(
                "collector.self_heal",
                {"room_id": self.room_id, "action": "stale",
                 "ok": info_ok, "status": self.room_status,
                 "title": self.title, "last_ok_ts": self.last_ok_ts,
                 "silent_s": round(now - float(ref), 1),
                 "stale_timeout_s": self._stale_timeout(),
                 "error": err},
                self.room_id)
        except Exception:                                # noqa: BLE001
            pass

    async def _self_restart(self, reason: str) -> None:
        """重建客户端 + 清 chat 游标, 然后由调用方抛错交给 supervisor 重启。"""
        errors_before = self.consecutive_errors
        self._wa = None
        self.reset_chat_cursor()
        self.restarts += 1
        self._last_heal_ts = time.time()
        try:
            await self._log_event(
                "collector.self_heal",
                {"room_id": self.room_id, "action": "restart",
                 "reason": reason, "consecutive_errors": errors_before,
                 "restarts": self.restarts, "last_error": self.last_error,
                 "threshold": self._error_threshold()},
                self.room_id)
        except Exception:                                # noqa: BLE001
            pass
        self.consecutive_errors = 0

    # ------------------------------------------------------------ 单轮
    async def _cycle_once(self) -> Dict[str, Any]:
        cfg = self._cfg()
        rc = cfg.category("room")
        wa = await self._web()
        room_id = self.room_id
        out: Dict[str, Any] = {"room_id": room_id, "ts": time.time(),
                               "errors": []}

        # 1) 房间信息 (在线人数 / 标题 / 主播 / 小黄车标志)
        if rc.get("capture_roominfo", True):
            try:
                r = await wa.room_info(room_id)
                d = r.get("data") or {}
                if d:
                    self.title = d.get("title")
                    owner = d.get("owner") or {}
                    self.web_rid = (str(owner.get("web_rid") or "")
                                    or self.web_rid)
                    self.anchor_id = str(d.get("owner_user_id") or "") or None
                    self.anchor_name = owner.get("nickname")
                    # 房间状态：2=直播中，4=已结束。已下播的房间继续轮询只会
                    # 产生一堆 0 值样本，让 UI 看起来"什么都采不到"。
                    self.room_status = d.get("status")
                    if self.room_status == 2:
                        self.offline_cycles = 0
                        if rc.get("capture_ws_chat", True) and \
                                rc.get("capture_danmaku", True):
                            self._ensure_ws_task()
                    else:
                        self._stop_ws_task()
                        self.offline_cycles += 1
                        # SEC-50: 主播下播时不终止任务，保留协程进入低频探活模式等待重新开播
                    out["room"] = {
                        "status": d.get("status"),
                        "title": self.title,
                        "user_count": d.get("user_count"),
                        "show_cart": (((d.get("ecom_data") or {})
                                       .get("room_cart_v2") or {})
                                      .get("show_cart")),
                        "like_count": d.get("like_count"),
                        "has_commerce_goods": d.get("has_commerce_goods"),
                    }
                    self.stats["samples"] += 1
                    # like_count: /webcast/room/enter/ 需携带登录态，为防高频进房触发主号风控
                    # (status_code=8)，严格节流为至少每 60 秒才调用一次（而非每轮 4~10 秒反复进房）。
                    now_like = time.monotonic()
                    last_like = float(getattr(self, "_last_like_enter_ts", 0.0) or 0.0)
                    if not out["room"].get("like_count") and \
                            rc.get("capture_like", True) and \
                            (now_like - last_like >= 60.0):
                        self._last_like_enter_ts = now_like
                        try:
                            er = await wa.room_enter_by_room_id(room_id)
                            ec = (er.get("data") or {}).get("like_count")
                            if isinstance(ec, int):
                                out["room"]["like_count"] = ec
                        except Exception as e:            # noqa: BLE001
                            self.errors += 1
                            out["errors"].append("like:%s" % type(e).__name__)
                else:
                    out["errors"].append("room_info:%s" % r.get("verdict"))
            except Exception as e:                        # noqa: BLE001
                self.errors += 1
                out["errors"].append("room_info:%s" % type(e).__name__)

        # 2) 弹幕窗 (在线人数 + 礼物 + 高频发言)
        # WS 实时通道已就绪时不再跑 15 秒 HTTP 窗: 弹幕/礼物由 WS 推送，
        # 在线人数用 room_info 的 user_count；高频发言仍由 WS uid 统计。
        if rc.get("capture_danmaku", True):
            ws_live = bool(self._ws_ready and getattr(
                self._ws_stream, "connected", False))
            if ws_live:
                await self._persist_ws_cycle(out)
            else:
                try:
                    win = float(rc.get("chat_window_s", 15))
                    cat = None
                    if rc.get("capture_gift", True):
                        cat = await self.gift_catalog()
                    rep = await chatamod.collect_async(
                        self.client, self.acct, room_id, seconds=win,
                        interval=2.6, http=self.mgr.http,
                        limiter=await self.mgr.sup.limiters.get(self.acct.account_id),
                        state=self._chat_state)
                    await self._persist_chat(rep, cat, out)
                except Exception as e:                    # noqa: BLE001
                    self.errors += 1
                    out["errors"].append("chat:%s" % type(e).__name__)

        # 3) 观众榜
        if rc.get("capture_rank", True) and self.anchor_id:
            try:
                rt = (rc.get("rank_types") or ["30"])[0]
                rr = await wa.audience_ranklist(room_id, self.anchor_id,
                                                self.sec_anchor_id, rt)
                users = rr.get("users") or []
                if users:
                    await self._write_store("write_rank_snapshot",
                                            room_id, rt, users)
                    self.stats["ranks"] += len(users)
                    out["rank"] = {"type": rt, "count": len(users)}
            except Exception as e:                        # noqa: BLE001
                self.errors += 1
                out["errors"].append("rank:%s" % type(e).__name__)

        # 4) 福袋 (必须已知 lottery_id; 服务端未提供发现接口)
        if rc.get("capture_lottery", True) and self.lottery_id:
            try:
                lr = await wa.lottery_rights(room_id, self.lottery_id,
                                            self.anchor_id or "")
                if lr.get("ok") and lr.get("data"):
                    await self._write_store("write_lottery",
                                            room_id, self.lottery_id, lr)
                    self.stats["lottery"] += 1
                    out["lottery"] = (lr["data"].get("lottery_info") or {}).get("status")
            except Exception as e:                        # noqa: BLE001
                self.errors += 1
                out["errors"].append("lottery:%s" % type(e).__name__)

        return out

    async def _persist_ws_cycle(self, out: Dict[str, Any]) -> None:
        """WS 通道就绪时的本轮落库：采样 + 弹幕速率，跳过 15 秒 HTTP 窗。"""
        await self._flush_ws_chats()
        now = time.time()
        self._ws_speakers = {
            k: ts for k, ts in self._ws_speakers.items()
            if now - ts <= 300}
        while self._ws_chat_times and self._ws_chat_times[0] < now - 60:
            self._ws_chat_times.popleft()
        chats = self._ws_cycle_chats
        speech = self._ws_cycle_speech
        self._ws_cycle_chats = 0
        self._ws_cycle_speech = 0
        room = out.get("room") or {}
        online = room.get("user_count")
        store = self.mgr.store
        if store and (online is not None or chats):
            await store.write_room_sample({
                "room_id": self.room_id,
                "account_id": self.owner_account_id,
                "ts": time.time(),
                "title": self.title, "anchor_id": self.anchor_id,
                "anchor_name": self.anchor_name,
                "status": room.get("status"),
                "online_user_count": online,
                "online_bucket": None,
                "stat_unlabeled_6": None,
                "danmaku_total": chats,
                "danmaku_speech": speech,
                "danmaku_rate_per_min": len(self._ws_chat_times),
                "unique_speakers": len(self._ws_speakers),
                "show_cart": room.get("show_cart"),
            })
            self.stats["samples"] += 1
        out["chat"] = {"total": chats, "speech": speech,
                       "speakers": len(self._ws_speakers),
                       "online": online,
                       "rate": len(self._ws_chat_times),
                       "ws_ready": True}
        out["room_events"] = []

    async def _persist_chat(self, rep: Dict[str, Any],
                            catalog: Optional[Dict[str, Any]],
                            out: Dict[str, Any]) -> None:
        store = self.mgr.store
        room_id = self.room_id
        now = time.time()
        self._ws_speakers = {
            k: ts for k, ts in self._ws_speakers.items()
            if now - ts <= 300}
        ws_unique = len(self._ws_speakers)
        ws_live = bool(self._ws_ready)
        # 房间采样
        rs = rep.get("room_stats") or {}
        if store and (rs.get("online_user_count") is not None
                      or rep.get("total") is not None):
            await store.write_room_sample({
                "room_id": room_id, "account_id": self.owner_account_id,
                "ts": time.time(),
                "title": self.title, "anchor_id": self.anchor_id,
                "anchor_name": self.anchor_name,
                "status": (out.get("room") or {}).get("status"),
                "online_user_count": rs.get("online_user_count"),
                "online_bucket": rs.get("online_bucket"),
                "stat_unlabeled_6": rs.get("stat_unlabeled_6"),
                "danmaku_total": rep.get("total"),
                "danmaku_speech": rep.get("speech_total"),
                "danmaku_rate_per_min": rep.get("danmaku_rate_per_min"),
                "unique_speakers": max(rep.get("unique_speakers") or 0,
                                       ws_unique),
                "show_cart": (out.get("room") or {}).get("show_cart"),
            })
        # 弹幕
        wmap: Dict[str, Any] = {}
        if catalog:
            wmap = catalog.get("trigger_word_map") or {}
        dm_rows = []
        # all_messages 是完整窗口; 旧 messages 只保留 30 条, 只用于兼容 API。
        for m in (rep.get("all_messages") or rep.get("messages") or []):
            # WS 实时通道已接管时, HTTP preview 的弹幕 uid/昵称是脱敏的,
            # 继续落库会覆盖同 msg_id 的真实 uid; 只保留 WS 未覆盖的字段。
            # uid 需要纯数字, 否则 (长安浥 这类房间返回 f38 字母 salted id)
            # 会把低置信度 uid 写进 db.
            raw_uid = str(m.get("user_id") or "").strip()
            if ws_live and not raw_uid.isdigit() or raw_uid == "111111":
                continue
            ts = m.get("ts") or 0
            try:
                ts = float(ts)
            except (TypeError, ValueError):
                ts = 0.0
            if ts > 1e12:                 # 毫秒时间戳
                ts /= 1000.0
            if not (1e9 < ts < 1e10):     # 无时间/异常时间 -> 以落库时间为准
                ts = time.time()
            content = m.get("content") or ""
            mid = str(m.get("msg_id") or "")
            if not mid:
                # 没有服务端 ID 时用内容+用户+时间做稳定兜底, 避免同秒同用户
                # 的条数覆盖成同一主键 (旧实现直接用 room-ts-user, 必撞)。
                mid = "%s-%s" % (room_id, hashlib.sha1(
                    ("%s|%s|%s|%s" % (m.get("user_id"), content, m.get("ts"),
                                      m.get("nickname"))).encode("utf-8")
                ).hexdigest()[:20])
            dm_rows.append({"room_id": room_id,
                            "account_id": self.owner_account_id,
                            "msg_id": mid,
                            "ts": ts, "user_id": m.get("user_id"),
                            "nickname": m.get("nickname"), "content": content,
                            "is_lottery": bool(m.get("is_lottery")),
                            "tokens": m.get("tokens")
                            or BRACKET_RE.findall(content)})
        if store and dm_rows:
            await store.write_danmaku(dm_rows)
        self.stats["danmaku"] += rep.get("total", 0)
        # 礼物
        if store and catalog and rep.get("bracket_tokens"):
            by_name = {g.get("name"): g for g in (catalog.get("gifts") or [])}
            grows = []
            for tok, cnt in rep["bracket_tokens"].items():
                # 只认礼物口令表里有的 token；普通表情/弹幕口令不进礼物表。
                # 旧逻辑 `by_name.get(wmap.get(tok) or tok) or {}` 会把表情
                # 当成礼物写入 gift_name=None，库里 85% 脏数据就是这么来的。
                mapped = wmap.get(tok)
                g = by_name.get(mapped or tok)
                if not g and not mapped:
                    continue
                g = g or {}
                dia = g.get("diamond_count")
                grows.append({"room_id": room_id,
                              "account_id": self.owner_account_id,
                              "ts": time.time(), "token": tok,
                              "gift_name": g.get("name") or mapped,
                              "gift_id": g.get("id"),
                              "diamond_count": dia,
                              "diamond_total": (dia or 0) * cnt})
            if grows:
                await store.write_gift_events(grows)
            self.stats["gifts"] += sum(rep["bracket_tokens"].values())
        # 事件总线 (供 P4 插件消费)
        if store and rep.get("messages"):
            for m in rep["messages"][-5:]:
                toks = BRACKET_RE.findall(m.get("content") or "")
                await self._log_event("danmaku.received",
                                      {"nickname": m.get("nickname"),
                                       "content": m.get("content"),
                                       "tokens": toks}, room_id)
                for t in toks:
                    gift_name = wmap.get(t)
                    if not gift_name:
                        continue      # 只有目录里确认过的礼物口令才发事件
                    await self._log_event("gift.detected",
                                          {"token": t, "gift_name": gift_name},
                                          room_id)
        out["chat"] = {"total": rep.get("total"),
                       "speech": rep.get("speech_total"),
                       "speakers": max(rep.get("unique_speakers") or 0,
                                       ws_unique),
                       "online": rs.get("online_user_count"),
                       "rate": rep.get("danmaku_rate_per_min"),
                       "ws_ready": ws_live}
        # P3: 点赞/进场/分享 (chat 层解出的原始事件, 仅用于本轮 emit, 不落库)
        # 说明: chat_async.summarize 目前不产出 room_events, 所以这里通常是空列表;
        # 一旦解码层把这三类消息带上来, collector 侧无需再改。
        out["room_events"] = rep.get("room_events") or []

    # ------------------------------------------------------------ 主循环
    async def run(self) -> None:
        """被 supervisor 调用的入口; 正常返回即视为任务结束。"""
        try:
            await self._run_loop()
        finally:
            self._stop_ws_task()
            if self._ws_task is not None:
                await asyncio.gather(self._ws_task, return_exceptions=True)
                self._ws_task = None
            await self._flush_ws_chats()

    async def _run_loop(self) -> None:
        while not self.stop_event.is_set():
            # 自愈 ①: 直播中但长时间没有有效数据 -> 重拉 room_info + 重置游标。
            # 冷却时间 = stale_timeout, 避免每个周期都重复打接口。
            if self.room_status == 2 and not self.stop_event.is_set():
                ref = self.last_ok_ts or getattr(self, "started_at", None)
                now = time.time()
                if ref and now - float(ref) > self._stale_timeout() and \
                        now - self._last_heal_ts > self._stale_timeout():
                    await self._self_heal_stale()

            t0 = time.monotonic()
            try:
                out = await self._cycle_once()
                self.cycles += 1
                self.last_ts = time.time()
                self.last_error = ("; ".join(out["errors"]) or None)
                if out["errors"]:
                    self.stats["errors"] += len(out["errors"])
                # 有效数据: 房间信息 / 弹幕窗口 / 榜单 / 福袋任一成功。
                # consecutive_errors 只统计「核心采集失败」(room_info / chat),
                # 榜单/福袋这类可选通道偶发失败不应触发客户端重建;
                # 若本轮没有任何错误, 即使采集开关全关也算正常。
                got_data = bool(out.get("room") or out.get("chat")
                                or out.get("rank") or out.get("lottery"))
                core_failed = any(
                    str(e).startswith(("room_info:", "chat:"))
                    for e in (out.get("errors") or []))
                if (got_data and not core_failed) or not out["errors"]:
                    self.last_ok_ts = time.time()
                    self.consecutive_errors = 0
                else:
                    self.consecutive_errors += 1
                await self.mgr.dispatch_cycle(self, out)
            except asyncio.CancelledError:
                raise
            except Exception as e:                        # noqa: BLE001
                self.errors += 1
                self.restarts += 1
                self.last_error = "%s: %s" % (type(e).__name__, e)
                self.stats["errors"] += 1
                raise                     # 交给 supervisor 退避重启

            # 自愈 ②: 连续失败达到阈值 -> 重建客户端 + 清 chat 游标, 抛错让
            # supervisor 按既有退避策略重启本房间 (不影响其它房间)。
            threshold = self._error_threshold()
            if self.consecutive_errors >= threshold and not self.stop_event.is_set():
                reason = "consecutive_errors=%d>=%d" % (
                    self.consecutive_errors, threshold)
                await self._self_restart(reason)
                raise RuntimeError("collector self-heal restart: " + reason)

            # 热更新间隔 - SEC-50: 离线时拉长轮询间隔至 60 秒探活，开播时恢复 10 秒
            if self.offline_cycles >= 3:
                interval = float(self._cfg().get("room.offline_poll_interval_s", 60.0) or 60.0)
            else:
                interval = max(12.0, float(self._cfg().get("room.poll_interval_s", 15.0) or 15.0))
            wait = max(3.0, interval - (time.monotonic() - t0))
            try:
                await asyncio.wait_for(self.stop_event.wait(), timeout=wait)
                return
            except asyncio.TimeoutError:
                pass

    def public(self) -> Dict[str, Any]:
        return {"room_id": self.room_id,
                "account_id": self.owner_account_id,
                "title": self.title,
                "anchor_id": self.anchor_id, "anchor_name": self.anchor_name,
                "cycles": self.cycles, "errors": self.errors,
                "last_error": self.last_error,
                "last_ts": self.last_ts,
                "status": self.room_status,
                "offline": self.offline_cycles >= 3,
                # ---- 稳定性 ----
                "consecutive_errors": self.consecutive_errors,
                "restarts": self.restarts,
                "last_ok_ts": self.last_ok_ts,
                "health": self.health(),
                "uptime_s": round(time.time() - self.started_at, 1)
                if hasattr(self, "started_at") and self.started_at else None,
                "stats": dict(self.stats),
                "lottery_id": self.lottery_id,
                "web_rid": self.web_rid,
                "ws_ready": self._ws_ready,
                "ws_chats": getattr(self._ws_stream, "chats", 0),
                "ws_error": getattr(self._ws_stream, "last_error", ""),
                "stopping": self.stop_event.is_set()}


class CollectorManager:
    """房间采集任务总管。"""

    def __init__(self, store: Store, cfg: Settings, sup: TaskSupervisor,
                 http: Any, account_id: Optional[str] = None):
        self.store = store
        self.cfg = cfg
        self.sup = sup
        self.http = http
        # 多账号隔离的根: 本 manager 只服务这一个账号 (None 表示尚未绑定)。
        self.account_id = account_id
        self.rooms: Dict[str, RoomCollector] = {}
        self.client = None
        self.acct = None
        self._gift_catalog: Optional[Dict[str, Any]] = None
        self._gift_ts = 0.0
        self._cycle_cb = None
        self.alerter: Any = None
        # 实时总线 (任务 4): WS 收到的弹幕即时广播给 SSE 订阅者
        self.live_bus = LiveEventBus()

    def _room_task_name(self, room_id: str) -> str:
        return "room:%s:%s" % (self.account_id or "", str(room_id))

    def _task_prefix(self) -> str:
        return "room:%s:" % (self.account_id or "")

    def bind(self, client, acct) -> None:
        """由 API 生命周期注入已登录的账号客户端。"""
        self.rebind(client, acct)

    def rebind(self, client, acct) -> None:
        """同一账号内热替换客户端; 跨账号直接拒绝。

        运行中的 RoomCollector 每个周期重新读取 ``self.client``; 这里同时
        丢弃它们缓存的 WebcastAsync 与 chat 游标, 避免旧 cookie 继续请求。
        已有房间的归属账号不会再被换到别的账号上。
        """
        new_id = getattr(acct, "account_id", None) if acct is not None else None
        if self.account_id is not None and new_id is not None \
                and str(new_id) != str(self.account_id):
            raise ValueError(
                "CollectorManager 已绑定账号 %s, 不能切换到账号 %s"
                % (self.account_id, new_id))
        if client is None or acct is None:
            # 账号全部删除/导入失败: 主动停止采集, 否则旧任务会用 None
            # 客户端反复抛错并触发 supervisor 重启风暴。
            for rc in list(self.rooms.values()):
                try:
                    rc.stop()
                except Exception:
                    pass
            self.client = None
            self.acct = None
            self._gift_catalog = None
            self._gift_ts = 0.0
            return
        if self.account_id is None and new_id is not None:
            self.account_id = new_id
        self.client = client
        self.acct = acct
        self._gift_catalog = None
        self._gift_ts = 0.0
        for rc in list(self.rooms.values()):
            # 已有房间固定归属, 这里只换同一账号的新客户端。
            rc.client = client
            rc.acct = acct
            rc.owner_account_id = self.account_id
            rc._wa = None
            rc._gift_catalog = None
            rc._gift_catalog_ts = 0.0
            rc._chat_state = {}

    async def _log_event(self, topic: str, payload: Any,
                         room_id: Optional[str] = None,
                         source: str = "collector") -> None:
        """写事件日志; 只有 store 支持 account_id 时才传。"""
        kwargs: Dict[str, Any] = {"source": source}
        if _accepts_account_kwarg(self.store.log_event):
            kwargs["account_id"] = self.account_id
        await self.store.log_event(topic, payload, room_id, **kwargs)

    async def shared_gift_catalog(self, max_age: float = 3600.0) -> Optional[Dict[str, Any]]:
        now = time.time()
        if self._gift_catalog and now - self._gift_ts < max_age:
            return self._gift_catalog
        if self.client is None:
            return None
        try:
            limiter = await self.sup.limiters.get(self.acct.account_id)
            wa = wamod.make(self.client, self.acct, http=self.http, limiter=limiter)
            cat = await wa.gift_catalog("")
            if cat.get("ok"):
                self._gift_catalog = cat
                self._gift_ts = now
                return cat
        except Exception:
            return None
        return None

    def on_cycle(self, cb) -> None:
        """注册每轮采集完成后的回调 (可选, 用于 UI 推送)。"""
        self._cycle_cb = cb

    async def dispatch_cycle(self, rc: "RoomCollector",
                             out: Dict[str, Any]) -> None:
        """内部: 分发一轮结果 + 持久化任务列表 + (可选)告警扫描。"""
        if self._cycle_cb:
            try:
                self._cycle_cb(rc, out)
            except Exception:
                pass
        await self._persist_tasks()
        # P4: 一轮采集 = 一个 room.sample 事件 (插件挂钩点)
        try:
            _emit("room.sample", _sample_payload(rc, out),
                  source="collector", room_id=rc.room_id)
        except Exception:
            pass
        # P3: 点赞 / 进场 / 分享 (不落库, 只 emit; 无订阅者时 emit 本身几乎零成本)
        try:
            for name, payload in _room_event_payloads(rc, out):
                _emit(name, payload, source="collector", room_id=rc.room_id)
        except Exception:
            pass
        # 告警扫描 (失败绝不影响采集)
        if self.alerter is not None and \
                self.cfg.get("alerts.enabled", True) and \
                self.cfg.get("alerts.scan_on_cycle", True):
            try:
                await self.alerter.scan(
                    [rc.room_id],
                    minutes=int(self.cfg.get("alerts.scan_window_min", 5)),
                    account_id=self.account_id)
            except Exception:
                pass

    # ------------------------------------------------------------ 房间管理
    async def add_room(self, room_id: str, lottery_id: Optional[str] = None,
                       anchor_id: Optional[str] = None,
                       sec_anchor_id: Optional[str] = None,
                       task_name: Optional[str] = None) -> Dict[str, Any]:
        if self.client is None:
            raise RuntimeError("CollectorManager 未绑定账号")
        room_id = str(room_id)
        if room_id in self.rooms and not self.rooms[room_id].stop_event.is_set():
            return {"ok": False, "room_id": room_id, "error": "房间已在采集中"}
        max_rooms = int(self.cfg.get("scheduler.max_rooms", 20))
        active = [r for r in self.rooms.values() if not r.stop_event.is_set()]
        if len(active) >= max_rooms:
            return {"ok": False, "room_id": room_id,
                    "error": "已达上限 scheduler.max_rooms=%d" % max_rooms}
        rc = RoomCollector(self, room_id, self.client, self.acct)
        rc.lottery_id = lottery_id
        rc.anchor_id = anchor_id
        rc.sec_anchor_id = sec_anchor_id
        rc.started_at = time.time()
        # 任务名统一带账号, 避免两个账号采同一房间时互相取消/覆盖。
        name = self._room_task_name(room_id)
        self.sup.spawn(name, rc.run)
        self.rooms[room_id] = rc
        await self._persist_tasks()
        await self._log_event("collector.added", {"room_id": room_id},
                              room_id)
        # 自动录像: 加入监控即启动 (record.auto 可关)。
        try:
            from .live_recorder import get_recorder
            rec = get_recorder()
            if rec is not None:
                await rec.on_collector_added(self.account_id, room_id)
        except Exception:                            # noqa: BLE001
            pass
        try:
            _emit("collector.changed",
                  {"room_id": room_id, "account_id": self.account_id,
                   "action": "added",
                   "active_rooms": len(active) + 1},
                  source="collector", room_id=room_id)
        except Exception:
            pass
        return {"ok": True, "room_id": room_id, "account_id": self.account_id,
                "task": name, "active_rooms": len(active) + 1}

    async def remove_room(self, room_id: str) -> Dict[str, Any]:
        rc = self.rooms.pop(str(room_id), None)
        if not rc:
            return {"ok": False, "error": "房间未在采集中"}
        rid = str(room_id)
        rc.stop()
        try:
            await self.sup.stop_one(self._room_task_name(rid))
        finally:
            # 即使等待任务退出时被取消，也要保留用户的移除意图。
            await self._mark_tasks_stopped([rid])
        await self._persist_tasks()
        await self._log_event("collector.removed", {"room_id": room_id}, rid)
        # 移除监控 -> 停止该房间的录像 (手动录制的也停，避免无人看管)。
        try:
            from .live_recorder import get_recorder
            rec = get_recorder()
            if rec is not None:
                await rec.on_collector_removed(self.account_id, rid)
        except Exception:                            # noqa: BLE001
            pass
        try:
            _emit("collector.changed",
                  {"room_id": rid, "account_id": self.account_id,
                   "action": "removed",
                   "active_rooms": len(self.rooms)},
                  source="collector", room_id=rid)
        except Exception:
            pass
        return {"ok": True, "room_id": room_id,
                "account_id": self.account_id}

    async def stop_all(self, *, preserve_tasks: bool = False) -> int:
        """默认持久化用户停止意图；进程退出仅回收运行时，保留 running 供恢复。"""
        # 先摘掉快照再 await：add_room 可能在 await 期间往 self.rooms 里塞新房间，
        # 旧实现 await 后 clear() 会把它变成没人管的孤儿任务。
        items = list(self.rooms.items())
        self.rooms.clear()
        for _rid, rc in items:
            rc.stop()
        # 只停本账号的 room:<aid>:<rid> 任务; 绝不调用 sup.stop_all,
        # 否则会误停插件任务和其它账号的采集。
        stop_prefix = getattr(self.sup, "stop_prefix", None)
        try:
            if stop_prefix is not None and self.account_id is not None:
                await stop_prefix(self._task_prefix())
            else:
                # 未绑定账号时不能用 "room:" 前缀 (会误伤其它账号), 逐个停。
                for rid, _rc in items:
                    await self.sup.stop_one(self._room_task_name(rid))
        finally:
            if not preserve_tasks:
                await self._mark_tasks_stopped([rid for rid, _rc in items])
        try:
            from .live_recorder import get_recorder
            rec = get_recorder()
            if rec is not None:
                await rec.stop_rooms([rid for rid, _rc in items],
                                     self.account_id,
                                     reason="collector_stop_all")
        except Exception:                            # noqa: BLE001
            pass
        return len(items)

    # ------------------------------------------------------------ 任务持久化
    async def _mark_tasks_stopped(self, room_ids: List[str]) -> None:
        """把指定房间的持久化任务行标成 stopped (restore 只捞 running)。"""
        now = time.time()
        for rid in room_ids:
            if rid in self.rooms:  # 等待旧任务退出期间用户已重新添加
                continue
            try:
                # 同步停掉同账号、同房间的旧 task_id，避免留下第二条 running。
                await self.store.submit(
                    "UPDATE collection_tasks SET state='stopped', updated_at=? "
                    "WHERE kind='room' AND ((task_id=? AND account_id IS ?) "
                    "OR (target=? AND account_id IS ?))",
                    (now, self._room_task_name(rid), self.account_id, rid, self.account_id))
            except Exception:                            # noqa: BLE001
                pass

    async def _persist_tasks(self) -> None:
        now = time.time()
        for rid, rc in list(self.rooms.items()):
            # 前一个 submit 可能让出执行权；关机/移除后不能再用旧快照覆盖任务状态。
            if self.rooms.get(rid) is not rc:
                continue
            await self.store.submit(
                "INSERT OR REPLACE INTO collection_tasks"
                "(task_id,kind,target,account_id,state,error,stats,started_at,updated_at)"
                " VALUES(__PH__)",
                (self._room_task_name(rid), "room", rid,
                 self.account_id,
                 "stopping" if rc.stop_event.is_set() else "running",
                 rc.last_error, json.dumps(rc.stats, ensure_ascii=False),
                 getattr(rc, "started_at", now), now))

    def _latest_status(self, room_id: str) -> Optional[int]:
        """读本账号该房间最近一条采样的开播状态 (2=直播, 4=下播, None=未知)。"""
        try:
            sql = "SELECT status FROM room_samples WHERE room_id=?"
            args: List[Any] = [room_id]
            if self.account_id is not None:
                sql += " AND account_id=?"
                args.append(self.account_id)
            sql += " ORDER BY ts DESC LIMIT 1"
            s = self.store.query_one(sql, tuple(args))
            st = (s or {}).get("status")
            return int(st) if st is not None else None
        except Exception:                                # noqa: BLE001
            return None

    def _saved_room_states(self) -> Dict[str, str]:
        """同账号同房间只认一条意图；新任务名优先，避免旧 running 覆盖主动停止。"""
        sql = "SELECT task_id,target,state FROM collection_tasks WHERE kind='room' AND "
        if self.account_id is None:
            rows = self.store.query(sql + "account_id IS NULL ORDER BY updated_at DESC")
        else:
            rows = self.store.query(sql + "account_id=? ORDER BY updated_at DESC",
                                    (self.account_id,))
        states: Dict[str, str] = {}
        for row in rows:
            rid = str(row["target"])
            if rid not in states or row.get("task_id") == self._room_task_name(rid):
                states[rid] = row["state"]
        return states

    async def restore(self) -> Dict[str, Any]:
        """恢复本账号仍需监控的房间；旧下播样本不能阻止常驻任务等待复播。"""
        ok = 0
        errs: List[str] = []
        for rid, state in self._saved_room_states().items():
            if state != "running" or rid in self.rooms:
                continue
            try:
                res = await self.add_room(rid)
                ok += 1 if res.get("ok") else 0
                if not res.get("ok"):
                    errs.append("%s:%s" % (rid, res.get("error")))
            except Exception as e:                        # noqa: BLE001
                errs.append("%s:%s" % (rid, e))
        return {"restored": ok, "skipped_offline": 0, "errors": errs}

    async def apply_default_rooms(self, room_ids: Any,
                                  startup: bool = False,
                                  remove_missing: bool = True) -> Dict[str, Any]:
        """把 ``room.default_rooms`` 落到采集器。

        * ``startup=True``: 只新增，不摘掉已恢复房间，也不重启用户已停止的任务。
        * ``remove_missing=True``: 保存默认列表时, 把不在列表里的在采房间停掉。
        * 新增默认房间按 ``_latest_status`` 跳过已下播的房间。
        """
        ids = normalize_room_ids(room_ids)
        res: Dict[str, Any] = {"room_ids": ids, "added": [], "removed": [],
                               "skipped_offline": [], "errors": [],
                               "applied": False}
        if self.client is None:
            res["error"] = "采集器未绑定账号"
            return res

        saved = self._saved_room_states() if startup else {}
        if remove_missing and not startup:
            for rid in list(self.rooms.keys()):
                if rid in ids:
                    continue
                try:
                    r = await self.remove_room(rid)
                    if r.get("ok"):
                        res["removed"].append(rid)
                    else:
                        res["errors"].append("%s:%s" % (rid, r.get("error")))
                except Exception as e:                    # noqa: BLE001
                    res["errors"].append("%s:%s" % (rid, e))

        for rid in ids:
            if saved.get(rid) in ("stopped", "stopping"):
                continue
            rc = self.rooms.get(rid)
            if rc is not None and not rc.stop_event.is_set():
                continue
            st = self._latest_status(rid)
            if st is not None and int(st) != 2:
                res["skipped_offline"].append(rid)
                continue
            try:
                r = await self.add_room(rid)
                if r.get("ok"):
                    res["added"].append(rid)
                else:
                    res["errors"].append("%s:%s" % (rid, r.get("error")))
            except Exception as e:                        # noqa: BLE001
                res["errors"].append("%s:%s" % (rid, e))

        res["applied"] = True
        res["active_rooms"] = self.status()["active_rooms"]
        try:
            await self._log_event(
                "collector.default_rooms_applied",
                {"startup": startup, "remove_missing": remove_missing,
                 "room_ids": ids, "added": res["added"],
                 "removed": res["removed"],
                 "skipped_offline": res["skipped_offline"],
                 "errors": res["errors"],
                 "active_rooms": res["active_rooms"],
                 "account_id": self.account_id})
        except Exception:                                # noqa: BLE001
            pass
        return res

    async def healthcheck(self, timeout: float = 8.0) -> Dict[str, Any]:
        """对每个在采房间做一次轻量 room_info 探测 (并发上限 4)。"""
        rooms = [(rid, rc) for rid, rc in list(self.rooms.items())
                 if not rc.stop_event.is_set()]
        sem = asyncio.Semaphore(4)

        async def _one(rid: str, rc: "RoomCollector") -> Dict[str, Any]:
            async with sem:
                t0 = time.monotonic()
                try:
                    wa = await rc._web()
                    r = await wa.room_info(rid, timeout=timeout)
                    d = r.get("data") or {}
                    ok = bool(r.get("ok") and d)
                    return {
                        "room_id": rid, "ok": ok,
                        "status": d.get("status") if d else rc.room_status,
                        "title": d.get("title") if d else rc.title,
                        "latency_ms": int((time.monotonic() - t0) * 1000),
                        "health": rc.health(),
                        "error": None if ok else (
                            r.get("verdict") or r.get("error") or "empty_data"),
                    }
                except Exception as e:                # noqa: BLE001
                    return {
                        "room_id": rid, "ok": False,
                        "status": rc.room_status, "title": rc.title,
                        "latency_ms": int((time.monotonic() - t0) * 1000),
                        "health": rc.health(),
                        "error": "%s: %s" % (type(e).__name__, e),
                    }

        items = await asyncio.gather(*[_one(rid, rc) for rid, rc in rooms]) \
            if rooms else []
        return {"ok": all(i["ok"] for i in items) if items else True,
                "checked": len(items), "items": list(items),
                "ts": time.time()}


    async def purge_offline(self) -> int:
        """移除已下播（status!=2）或连续 3 轮离线的房间。"""
        ids = [rid for rid, rc in list(self.rooms.items())
               if rc.offline_cycles >= 3
               or (rc.room_status is not None and rc.room_status != 2)]
        for rid in ids:
            try:
                await self.remove_room(rid)
            except Exception:
                pass
        return len(ids)

    # ------------------------------------------------------------ 状态
    def status(self) -> Dict[str, Any]:
        rooms = [rc.public() for rc in self.rooms.values()]
        return {
            "account_id": self.account_id,
            "active_rooms": len([r for r in rooms if not r["stopping"]]),
            "max_rooms": int(self.cfg.get("scheduler.max_rooms", 20)),
            "poll_interval_s": self.cfg.get("room.poll_interval_s", 10.0),
            "chat_window_s": self.cfg.get("room.chat_window_s", 15.0),
            "switches": {k: self.cfg.get("room.%s" % k)
                         for k in ("capture_danmaku", "capture_gift",
                                   "capture_rank", "capture_lottery",
                                   "capture_roominfo")},
            "gift_catalog_cached": bool(self._gift_catalog),
            "rooms": rooms,
        }


_mgrs: Dict[str, CollectorManager] = {}
_default_mgr: Optional[CollectorManager] = None


def _mgr_key(account_id: Optional[str]) -> str:
    return "" if account_id is None else str(account_id)


def get_manager(account_id: Optional[str] = None) -> Optional[CollectorManager]:
    """按账号取 manager; 不传 account_id 时兼容旧的「默认 manager」用法。"""
    if account_id is not None:
        return _mgrs.get(_mgr_key(account_id))
    if _default_mgr is not None:
        return _default_mgr
    if len(_mgrs) == 1:
        return next(iter(_mgrs.values()))
    return None


def set_manager(m: Optional[CollectorManager]) -> None:
    """注册 manager 并设为默认; ``None`` 清空所有账号注册表。"""
    global _default_mgr
    if m is None:
        _mgrs.clear()
        _default_mgr = None
        return
    _mgrs[_mgr_key(m.account_id)] = m
    _default_mgr = m


def all_managers() -> List[CollectorManager]:
    """返回已注册的全部 manager (按注册顺序, 去重)。"""
    out: List[CollectorManager] = []
    seen = set()
    for m in _mgrs.values():
        if id(m) in seen:
            continue
        seen.add(id(m))
        out.append(m)
    return out


def remove_manager(account_id: Optional[str]) -> Optional[CollectorManager]:
    """注销指定账号的 manager (不影响其它账号)。"""
    global _default_mgr
    m = _mgrs.pop(_mgr_key(account_id), None)
    if m is not None and _default_mgr is m:
        _default_mgr = None
    return m