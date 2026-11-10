"""直播间弹幕的**全站共享轮询枢纽** (LiveHub)。

## 为什么必须有这个 (2026-10-18)

之前的实现是「每个 SSE 连接各自起一个 `AsyncChatPoller`，各自按 2.6 秒
轮询 `/webcast/im/fetch/preview/`」。看板上开 9 个直播间时:

    9 个流 × 每 2.6 秒 = 全局 3.46 QPS ≈ 208 请求/分钟

而账号风控阈值约 2.0 QPS。结果就是用户看到的「这列重试中 → 恢复 →
那列又重试中」的波轮 —— 请求总量超了，谁的 room_info 撞上限流谁亮橙标。

## 方案

全站**只有一个** Hub 后台任务在轮询，SSE 连接退化成纯粹的「订阅者」:

    ┌─────────────── LiveHub (单例) ───────────────┐
    │  每 2.0s 取最多 2 个房间 poll_once (轮转)     │   全局 ≤1 QPS
    │  增量事件 → 广播给该房间的所有订阅者队列       │
    └──────────┬─────────┬─────────┬──────────────┘
               │         │         │
            SSE 列1    SSE 列2   SSE 列3   (只读自己的队列)

9 个房间 → 每个房间 9 秒拿到一次增量（弹幕延迟 ~9s，稳定不风控）;
3 个房间 → 每房间 3s（和原来几乎一样快）。

## 房间生命周期

* `ensure(rid)`: SSE handler 进来先调 —— 注册房间（懒建 poller）
* `subscribe(rid)`: 领一个 `asyncio.Queue`
* 无订阅者的房间在 30 秒后被回收（poller 关闭、状态丢弃）
* 账号: 一账号一 Hub（``LiveHub.for_account``），同一账号内的房间共享轮询；
  ``instance()`` 仅为旧调用保留，不会把已绑定账号的 Hub 切到别的账号。
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Dict, List, Optional, Tuple

from . import chat as chatmod
from .chat_async import AsyncChatPoller

logger = logging.getLogger(__name__)

# 每个轮转 tick 处理的房间数 / tick 间隔
#   全局 QPS = BATCH / INTERVAL = 2/2.0 = 1.0  (账号阈值 2.0 的一半)
TICK_INTERVAL = 2.0
BATCH = 2
# 无订阅者多久后回收房间
ROOM_TTL = 30.0
# 单房间连续失败多少次后暂停轮询一段时间 (退避)
FAIL_BACKOFF_AFTER = 3
# 订阅者多久没有取过消息就判定为"客户端已失联"并摘除。
# SSE 端每 5 秒就会 get() 一次, 所以 90 秒没有任何 get 意味着那个
# 连接已经死掉 (但它的 finally 没能执行) —— 不摘掉的话这个房间
# 永远算"有人订阅", 既不会被 TTL 回收, 还会一直占着账号额度轮询。
SUBSCRIBER_STALE_S = 90.0


class _TrackedQueue(asyncio.Queue):
    """带"最后消费时间"的订阅队列。

    用来识别失联订阅者: SSE 断开时如果 ``finally`` 没能跑到 (连接被
    强杀 / 生成器被丢弃), 队列会一直挂在房间上, 让房间既不被回收也
    不停轮询。这里记录最后一次 ``get()`` 的时间, 供 Hub 判活。
    """

    def __init__(self) -> None:
        super().__init__(maxsize=500)
        self.last_get = time.time()

    async def get(self):                             # type: ignore[override]
        self.last_get = time.time()
        return await super().get()


class _HubRoom:
    def __init__(self, rid: str, poller: AsyncChatPoller):
        self.rid = rid
        self.poller = poller
        # 订阅队列 -> 最后消费时间 (字典: 便于 O(1) 摘除失联订阅者)
        self.subs: Dict[asyncio.Queue, float] = {}
        self.last_active = time.time()
        self.fail_streak = 0
        self.paused_until = 0.0

    @property
    def alive(self) -> bool:
        return bool(self.subs)

    def prune_subs(self, now: float) -> int:
        """摘除长时间没有消费的订阅者, 返回摘除数量。"""
        stale = []
        for q, ts in list(self.subs.items()):
            last = float(getattr(q, "last_get", ts) or ts)
            if now - last > SUBSCRIBER_STALE_S:
                stale.append(q)
        for q in stale:
            self.subs.pop(q, None)
        return len(stale)


def _hub_key(account_id: Optional[str]) -> str:
    return "" if account_id is None else str(account_id)


class LiveHub:
    """一账号一 Hub; 新代码用 :meth:`for_account` 取实例。"""

    _instances: Dict[str, "LiveHub"] = {}
    _default_hub: Optional["LiveHub"] = None

    @classmethod
    def for_account(cls, account_id: Optional[str]) -> "LiveHub":
        """按账号懒建独立 Hub (同账号复用同一个实例)。"""
        key = _hub_key(account_id)
        hub = cls._instances.get(key)
        if hub is not None:
            return hub
        default = cls._default_hub
        adopted = default is not None \
            and default.account_id is None \
            and not any(h is default for h in cls._instances.values())
        if adopted:
            hub = default
            hub.account_id = account_id
        else:
            hub = cls(account_id=account_id)
        cls._instances[key] = hub
        if cls._default_hub is None:
            cls._default_hub = hub
        return hub

    @classmethod
    def instance(cls) -> "LiveHub":
        """兼容旧调用: 返回默认 Hub; 没有账号时返回未绑定 Hub。"""
        if cls._default_hub is not None:
            return cls._default_hub
        if len(cls._instances) == 1:
            cls._default_hub = next(iter(cls._instances.values()))
            return cls._default_hub
        hub = cls()
        cls._default_hub = hub
        return hub

    @classmethod
    async def stop_all_hubs(cls) -> int:
        """停止并清空所有账号的 Hub (进程退出/账号整体切换时用)。"""
        hubs: List["LiveHub"] = list(cls._instances.values())
        if cls._default_hub is not None:
            hubs.append(cls._default_hub)
        seen = set()
        unique: List["LiveHub"] = []
        for h in hubs:
            if id(h) in seen:
                continue
            seen.add(id(h))
            unique.append(h)
        for h in unique:
            try:
                await h.stop()
            except Exception:                             # noqa: BLE001
                pass
        cls._instances.clear()
        cls._default_hub = None
        return len(unique)

    def __init__(self, account_id: Optional[str] = None) -> None:
        self.account_id = account_id
        self._rooms: Dict[str, _HubRoom] = {}
        self._rr = 0                       # round-robin 指针
        self._task: Optional[asyncio.Task] = None
        #: 已取消但还没 await 收尾的任务 (bind 是同步方法, 只能先 cancel)。
        self._orphan: Optional[asyncio.Task] = None
        self._stop = asyncio.Event()
        self._client = None
        self._acct = None
        self._limiter = None
        self.stats = {"ticks": 0, "polls": 0, "events": 0, "errors": 0,
                      "rooms": 0, "subs": 0}

    def _task_name(self) -> str:
        return "live-hub:%s" % (self.account_id or "default")

    def _register(self) -> None:
        key = _hub_key(self.account_id)
        other = type(self)._instances.get(key)
        if other is not None and other is not self:
            raise ValueError(
                "账号 %s 已存在 LiveHub 实例, 不能重复绑定" % self.account_id)
        type(self)._instances[key] = self
        if type(self)._default_hub is None:
            type(self)._default_hub = self

    def _unregister(self) -> None:
        """从注册表摘除本 Hub (账号被删除/停用时用)。

        不摘除的话, ``_instances`` 会随着账号增删无限增长, 而且被删
        账号的 Hub 还留在里面, 下次 ``for_account()`` 会把它捞回来
        继续用 —— 拿着已删除账号的凭据。
        """
        cls = type(self)
        key = _hub_key(self.account_id)
        if cls._instances.get(key) is self:
            cls._instances.pop(key, None)
        if cls._default_hub is self:
            cls._default_hub = None

    # ------------------------------------------------------------ 账号绑定
    def bind(self, client: Any, acct: Any, limiter: Any = None) -> None:
        """由 api 层注入该 Hub 所属账号的客户端; 拒绝跨账号切换。"""
        new_id = getattr(acct, "account_id", None) if acct is not None else None
        if acct is not None and new_id is not None:
            if self.account_id is not None \
                    and str(new_id) != str(self.account_id):
                raise ValueError(
                    "LiveHub 已绑定账号 %s, 不能切换到账号 %s"
                    % (self.account_id, new_id))
            if self.account_id is None:
                self.account_id = new_id
            self._register()
        old_id = self.account_id
        old_client = self._client
        self._client = client
        self._acct = acct
        self._limiter = limiter
        if client is None or acct is None:
            # 账号被删除/导入失败: 立刻停止使用旧凭据继续轮询。
            # 原来只丢弃房间却不取消后台任务 —— 轮询协程还活着, 拿着
            # 旧 client 继续跑, 账号删除后仍在消耗对方的额度, 也占着
            # 一个永不结束的后台任务。这里必须把任务一并停掉。
            self._rooms.clear()
            self.stats["rooms"] = 0
            self.stats["subs"] = 0
            self._cancel_task()
            # 释放凭据引用: 账号没了, Hub 不该继续攥着它的 cookie。
            self._client = None
            self._acct = None
            self._limiter = None
            self._unregister()
            return
        if old_id == new_id and client is old_client:
            for room in self._rooms.values():
                try:
                    room.poller.limiter = limiter
                except Exception:
                    pass
            return
        for rid, room in self._rooms.items():
            try:
                room.poller = AsyncChatPoller(
                    client, acct, rid, interval=2.6, limiter=limiter)
                room.fail_streak = 0
                room.paused_until = 0.0
            except Exception:
                pass

    # ------------------------------------------------------------ 订阅
    async def ensure(self, rid: str) -> None:
        """保证该房间在轮转队列里 (懒建 poller)。"""
        room = self._rooms.get(rid)
        if room is None:
            if self._client is None or self._acct is None:
                raise RuntimeError("LiveHub 未绑定账号 (bind)")
            poller = AsyncChatPoller(self._client, self._acct, rid,
                                     interval=2.6, limiter=self._limiter)
            room = _HubRoom(rid, poller)
            self._rooms[rid] = room
            logger.info("[live-hub] room + %s (%d rooms)", rid, len(self._rooms))
        room.last_active = time.time()
        self._start()

    def subscribe(self, rid: str) -> asyncio.Queue:
        """领订阅队列。每条增量事件 (dict) 会投到这个队列。"""
        room = self._rooms[rid]
        q: asyncio.Queue = _TrackedQueue()
        room.subs[q] = time.time()
        return q

    def unsubscribe(self, rid: str, q: asyncio.Queue) -> None:
        room = self._rooms.get(rid)
        if room:
            room.subs.pop(q, None)

    # ------------------------------------------------------------ 轮询循环
    def _start(self) -> None:
        if self._task is None or self._task.done():
            self._stop.clear()
            self._task = asyncio.create_task(
                self._loop(), name=self._task_name())

    async def stop(self) -> None:
        """停止 Hub: 取消后台任务 + 关闭房间 poller + 释放账号凭据。

        三个容易漏的边界:
        1. **自 await**: ``stop()`` 若在 Hub 自己的协程里被调用,
           ``await self._task`` 会死锁 (自己等自己)。
        2. **跨事件循环**: ``_task`` 属于创建它的那个 loop; 在另一个
           loop 里 await 会抛 ``RuntimeError``。此时只 cancel 不 await。
        3. **凭据释放**: 停掉后必须丢掉 ``_client`` / ``_acct``, 否则
           Hub 一直持有该账号的 cookie 引用。
        """
        self._stop.set()
        await self._cancel_and_wait()
        for room in list(self._rooms.values()):
            await self._close_room(room)
        self._rooms.clear()
        self.stats["rooms"] = 0
        self.stats["subs"] = 0
        # 释放账号凭据引用 (cookie / signer), 别让 Hub 长期攥着。
        self._client = None
        self._acct = None
        self._limiter = None

    async def _cancel_and_wait(self) -> None:
        """取消后台轮询任务并等待其真正结束 (含自 await / 跨 loop 保护)。"""
        task = self._task
        orphan = self._orphan
        self._task = None
        self._orphan = None
        for t in (task, orphan):
            if t is None or t.done():
                continue
            # 自 await: 自己等自己必然死锁。更重要的是**不能 cancel 自己** ——
            # 那会把调用方 (Hub 自己的协程) 一起干掉。直接跳过。
            try:
                current = asyncio.current_task()
            except RuntimeError:
                current = None
            if current is t:
                continue
            try:
                t.cancel()
            except Exception:                             # noqa: BLE001
                pass
            # 跨事件循环: 只能取消, 不能 await (会抛 RuntimeError)。
            try:
                loop = t.get_loop()
                running = asyncio.get_running_loop()
            except Exception:                             # noqa: BLE001
                continue
            if loop is not running:
                continue
            try:
                await t
            except (asyncio.CancelledError, Exception):
                pass

    def _cancel_task(self) -> None:
        """同步取消后台任务 (供 ``bind()`` 这类非 async 场景使用)。"""
        task = self._task
        self._task = None
        if task is None:
            return
        try:
            task.cancel()
        except Exception:                                 # noqa: BLE001
            return
        if not task.done():
            # 还没真正结束: 留给 stop() 里的 _cancel_and_wait 收尾。
            self._orphan = task

    @staticmethod
    async def _close_room(room: _HubRoom) -> None:
        """关闭房间的 poller。

        ``AsyncChatPoller`` 目前没有 ``aclose()``, 它自己也不持有独立
        socket (http 是进程级单例), 所以这里做两件事:
        1. 若将来 poller 提供了 ``aclose``, 正常调用;
        2. 无论有没有, 都把 poller 持有的 client/acct 引用断开,
           防止房间回收后凭据还被挂着。
        """
        poller = room.poller
        if poller is None:
            return
        aclose = getattr(poller, "aclose", None)
        if callable(aclose):
            try:
                await aclose()
            except Exception:                             # noqa: BLE001
                pass
        try:
            poller.client = None
            poller.acct = None
        except Exception:                                 # noqa: BLE001
            pass

    def _pick_batch(self) -> List[_HubRoom]:
        """round-robin 挑最多 BATCH 个可轮询的房间。

        跳过: 没有订阅者的、退避中的、以及(无谓地)本来就没 failures 的冷房间 ——
        冷房间照常轮, 因为在线人数也来自这条通道 (RoomStats)。
        """
        now = time.time()
        rooms = [r for r in self._rooms.values() if r.alive]
        if not rooms:
            return []
        out: List[_HubRoom] = []
        n = len(rooms)
        last = None
        start = self._rr % max(n, 1)
        for i in range(n):
            idx = (start + i) % n
            r = rooms[idx]
            if r.paused_until > now:
                continue
            out.append(r)
            last = idx
            if len(out) >= BATCH:
                break
        # 从最后一个被选中的房间之后继续; 旧实现减 1 会让同一房间连续
        # 占两个 tick, 其它房间的延迟被拉长。
        self._rr = (last + 1) % n if last is not None else (start + 1) % n
        return out

    async def _poll_one(self, room: _HubRoom) -> None:
        try:
            events, _meta = await room.poller.poll_once()
            room.fail_streak = 0
            self.stats["events"] += len(events)
            if not events:
                return
            for q in list(room.subs):
                for e in events:
                    try:
                        q.put_nowait(e)
                    except asyncio.QueueFull:
                        # 订阅者消费太慢: 丢最旧的保新的, 宁可缺弹幕不能堵全局
                        try:
                            q.get_nowait()
                            q.put_nowait(e)
                        except Exception:
                            pass
        except Exception as e:                                 # noqa: BLE001
            room.fail_streak += 1
            self.stats["errors"] += 1
            if room.fail_streak >= FAIL_BACKOFF_AFTER:
                # 退避 20 秒, 别把风控越撞越死
                room.paused_until = time.time() + 20.0
                room.fail_streak = 0
                err = {"kind": "error", "room_id": room.rid,
                       "error": "%s: %s" % (type(e).__name__, e)}
                for q in list(room.subs):
                    try:
                        q.put_nowait(err)
                    except Exception:
                        pass

    async def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                now = time.time()
                # 摘除失联订阅者: 客户端断开但 finally 没跑到时,
                # 队列会一直挂着, 房间永远算"有人", 既不回收也不停轮询。
                for room in list(self._rooms.values()):
                    try:
                        if room.prune_subs(now):
                            logger.info("[live-hub] prune stale subs %s (%d)",
                                        room.rid, len(room.subs))
                    except Exception:                     # noqa: BLE001
                        pass
                # 回收没人的房间
                for rid in [r for r, v in self._rooms.items()
                            if not v.alive and now - v.last_active > ROOM_TTL]:
                    room = self._rooms.pop(rid, None)
                    if room:
                        await self._close_room(room)
                        logger.info("[live-hub] room - %s (%d rooms)",
                                    rid, len(self._rooms))

                batch = self._pick_batch()
                self.stats["rooms"] = len(self._rooms)
                self.stats["subs"] = sum(len(r.subs) for r in self._rooms.values())
                if not batch:
                    await asyncio.sleep(1.0)
                    continue
                self.stats["ticks"] += 1
                # 单 tick 内并发 (BATCH 很小, 有超时), 避免一个慢房间拖住
                # 其它房间; 全局 QPS 仍由 BATCH / TICK_INTERVAL 控制。
                self.stats["polls"] += len(batch)
                results = await asyncio.gather(
                    *(asyncio.wait_for(self._poll_one(room), timeout=12.0)
                      for room in batch),
                    return_exceptions=True)
                for room, res in zip(batch, results):
                    room.last_active = now
                    if isinstance(res, Exception) and not isinstance(
                            res, asyncio.CancelledError):
                        if isinstance(res, asyncio.TimeoutError):
                            room.fail_streak += 1
                            self.stats["errors"] += 1
                            if room.fail_streak >= FAIL_BACKOFF_AFTER:
                                room.paused_until = time.time() + 20.0
                                room.fail_streak = 0
                        logger.debug("[live-hub] poll %s: %s", room.rid, res)
            except asyncio.CancelledError:
                raise
            except Exception as e:                             # noqa: BLE001
                logger.warning("[live-hub] loop error: %s", e)
                await asyncio.sleep(2.0)
            await asyncio.sleep(TICK_INTERVAL)

    # ------------------------------------------------------------ 只读状态
    def public(self) -> Dict[str, Any]:
        # 注意: self.stats 里也有 rooms/subs 计数，不能覆盖下面的 rooms 明细。
        base = {k: v for k, v in self.stats.items()
                if k not in ("rooms", "subs")}
        return {
            **base,
            "account_id": self.account_id,
            "room_count": len(self._rooms),
            "sub_count": sum(len(r.subs) for r in self._rooms.values()),
            "rooms": {rid: {"subs": len(r.subs),
                            "fails": r.fail_streak,
                            "paused": r.paused_until > time.time()}
                      for rid, r in self._rooms.items()},
        }
