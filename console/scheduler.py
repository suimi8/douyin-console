# -*- coding: utf-8 -*-
"""P0 地基 3/3: 任务监管器 + 限流器 + 背压队列。

目标 (对应用户要求"多开且互相不占用 / 不卡顿 / 不崩溃")
--------------------------------------------------------
* ``RateLimiter``      每账号令牌桶, QPS 由设置热更新
* ``BoundedQueue``     有界队列 + 背压策略, 防止内存被打爆
* ``TaskSupervisor``   命名任务监管: 自动重启 + 指数退避 + 重启预算,
                       单个任务崩溃不会影响其它任务
* ``Supervisor.status()`` 统一健康视图, 供设置面板与前端展示
"""
from __future__ import annotations

import asyncio
import time
from typing import Any, Awaitable, Callable, Dict, List, Optional

from .settings import Settings
from .store import Store


# ====================================================================== 限流
class RateLimiter:
    """每账号令牌桶。"""

    def __init__(self, qps: float = 2.0, burst: Optional[float] = None):
        self.qps = max(0.05, float(qps))
        self.capacity = float(burst if burst is not None else max(1.0, self.qps))
        self.tokens = self.capacity
        self.ts = time.monotonic()
        self._lock = asyncio.Lock()
        self.granted = 0
        self.waited = 0.0

    def configure(self, qps: float) -> None:
        with_cap = max(0.05, float(qps))
        if abs(with_cap - self.qps) > 1e-9:
            self.qps = with_cap
            self.capacity = max(1.0, self.qps)
            self.tokens = min(self.tokens, self.capacity)

    async def acquire(self, cost: float = 1.0) -> float:
        """取一个令牌; 返回实际等待秒数。"""
        waited = 0.0
        while True:
            async with self._lock:
                now = time.monotonic()
                self.tokens = min(self.capacity,
                                  self.tokens + (now - self.ts) * self.qps)
                self.ts = now
                if self.tokens >= cost:
                    self.tokens -= cost
                    self.granted += 1
                    return waited
                deficit = cost - self.tokens
                delay = deficit / self.qps
            await asyncio.sleep(delay)
            waited += delay
            self.waited += delay


class LimiterPool:
    """按 key (通常是 account_id) 分配限流器。"""

    def __init__(self, qps: float = 2.0):
        self.qps = qps
        self._pool: Dict[str, RateLimiter] = {}
        self._lock = asyncio.Lock()

    def configure(self, qps: float) -> None:
        self.qps = qps
        for rl in self._pool.values():
            rl.configure(qps)

    async def get(self, key: str = "default") -> RateLimiter:
        rl = self._pool.get(key)
        if rl is None:
            async with self._lock:
                rl = self._pool.get(key)
                if rl is None:
                    rl = RateLimiter(self.qps)
                    self._pool[key] = rl
        return rl

    def peek(self, key: str = "default") -> Optional[RateLimiter]:
        """同步取已存在的 limiter, 不存在返回 None (不创建)。"""
        return self._pool.get(key)

    def snapshot(self) -> Dict[str, Any]:
        return {k: {"qps": round(v.qps, 3), "tokens": round(v.tokens, 2),
                    "granted": v.granted, "waited_s": round(v.waited, 2)}
                for k, v in self._pool.items()}


# ====================================================================== 队列
class BoundedQueue:
    """有界队列 + 背压。

    overflow:
      drop_oldest  丢最旧 (保最新, 适合实时面板)
      drop_newest  丢最新 (保完整, 适合落库)
      block        阻塞生产者 (保完整但可能拖慢上游)
    """

    def __init__(self, maxsize: int = 5000, overflow: str = "drop_oldest"):
        self.maxsize = max(1, int(maxsize))
        self.overflow = overflow
        self._q: "asyncio.Queue[Any]" = asyncio.Queue(maxsize=self.maxsize)
        self.dropped = 0
        self.pushed = 0

    def configure(self, maxsize: Optional[int] = None,
                  overflow: Optional[str] = None) -> None:
        if maxsize and int(maxsize) != self.maxsize:
            self.maxsize = max(1, int(maxsize))
            # SEC-40: 同步更新底层 asyncio.Queue 的 _maxsize 属性
            if hasattr(self._q, "_maxsize"):
                self._q._maxsize = self.maxsize
        if overflow:
            self.overflow = overflow

    @property
    def qsize(self) -> int:
        return self._q.qsize()

    async def push(self, item: Any, timeout: float = 2.0) -> bool:
        if not self._q.full():
            self._q.put_nowait(item)
            self.pushed += 1
            return True
        if self.overflow == "block":
            try:
                await asyncio.wait_for(self._q.put(item), timeout=timeout)
                self.pushed += 1
                return True
            except asyncio.TimeoutError:
                self.dropped += 1
                return False
        if self.overflow == "drop_newest":
            self.dropped += 1
            return False
        # drop_oldest
        try:
            self._q.get_nowait()
        except asyncio.QueueEmpty:
            pass
        self._q.put_nowait(item)
        self.pushed += 1
        self.dropped += 1
        return True

    async def get(self) -> Any:
        return await self._q.get()

    def get_nowait(self) -> Any:
        return self._q.get_nowait()

    def snapshot(self) -> Dict[str, Any]:
        return {"size": self.qsize, "maxsize": self.maxsize, "overflow": self.overflow,
                "dropped": self.dropped, "pushed": self.pushed}


# ====================================================================== 监管器
TaskFn = Callable[[], Awaitable[None]]


class TaskRecord:
    __slots__ = ("name", "task", "factory", "restarts", "restarts_window",
                 "last_error", "state", "started_at", "next_start_at", "timeout")

    def __init__(self, name: str, factory: TaskFn, timeout: Optional[float] = None):
        self.name = name
        self.factory = factory
        self.task: Optional[asyncio.Task] = None
        self.restarts = 0
        self.restarts_window: List[float] = []
        self.last_error: Optional[str] = None
        self.state = "new"
        self.started_at: Optional[float] = None
        self.next_start_at = 0.0
        self.timeout = float(timeout) if timeout is not None else None

    def public(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "state": self.state,
            "restarts": self.restarts,
            "last_error": self.last_error,
            "started_at": self.started_at,
            "uptime_s": (round(time.time() - self.started_at, 1)
                         if self.started_at else None),
            "next_start_at": self.next_start_at,
        }


class TaskSupervisor:
    """命名任务监管: 自动重启 + 指数退避 + 重启预算。"""

    def __init__(self, store: Store, settings: Settings):
        self.store = store
        self.cfg = settings
        self.limiters = LimiterPool(qps=settings.get("scheduler.per_account_qps", 2.0))
        self.queue = BoundedQueue(
            maxsize=settings.get("scheduler.queue_maxsize", 5000),
            overflow=settings.get("scheduler.queue_overflow", "drop_oldest"))
        self._records: Dict[str, TaskRecord] = {}
        self._stop = asyncio.Event()
        # SEC-52: 设置托管任务上限，防止动态注册耗尽内存
        self.max_tasks: int = int(settings.get("scheduler.max_tasks", 1000) or 1000)
        # P4: 任务状态变化的旁路回调 (事件总线用)。挂不挂都不影响监管器本身。
        self.on_state: Optional[Callable[[TaskRecord, str], Any]] = None

    def _notify(self, rec: TaskRecord, state: str) -> None:
        """通知外部状态变化; 回调异常绝不能影响监管流程。"""
        if self.on_state is None:
            return
        try:
            r = self.on_state(rec, state)
            if asyncio.iscoroutine(r):
                r.close()
        except Exception:                               # noqa: BLE001
            pass

    def get(self, name: str) -> Optional[TaskRecord]:
        """按名字取任务记录 (插件健康视图等外部只读访问用)。"""
        return self._records.get(name)

    # ---------------------------------------------------------------- 配置
    def apply_settings(self) -> None:
        self.limiters.configure(self.cfg.get("scheduler.per_account_qps", 2.0))
        self.queue.configure(
            maxsize=self.cfg.get("scheduler.queue_maxsize", 5000),
            overflow=self.cfg.get("scheduler.queue_overflow", "drop_oldest"))

    async def limiter(self, account_id: str = "default") -> RateLimiter:
        return await self.limiters.get(account_id)

    # ---------------------------------------------------------------- 任务
    def spawn(self, name: str, factory: TaskFn, timeout: Optional[float] = None) -> TaskRecord:
        # stop_all() 会置位 _stop; 这里必须复位, 否则"停一次就再也起不来"
        self._stop.clear()
        if name not in self._records and len(self._records) >= self.max_tasks:
            # 清理已结束的陈旧记录
            for k in list(self._records.keys()):
                r = self._records[k]
                if r.state in ("done", "cancelled") and (r.task is None or r.task.done()):
                    self._records.pop(k, None)
        if name not in self._records and len(self._records) >= self.max_tasks:
            raise RuntimeError(f"调度器托管任务数达到上限 ({self.max_tasks})，拒绝新增任务")
        rec = self._records.get(name) or TaskRecord(name, factory, timeout=timeout)
        rec.factory = factory
        if timeout is not None:
            rec.timeout = float(timeout)
        self._records[name] = rec
        old = rec.task
        if old is not None and not old.done():
            old.cancel()                         # 同名任务只保留一个
        rec.task = asyncio.create_task(self._run(rec), name="task:" + name)
        return rec

    def spawn_many(self, factory_with_name) -> int:
        n = 0
        for name in factory_with_name.names():
            self.spawn(name, lambda n=name: factory_with_name.make(n))
            n += 1
        return n

    async def _run(self, rec: TaskRecord) -> None:
        base = self.cfg.get("scheduler.restart_backoff_base", 5.0)
        cap = self.cfg.get("scheduler.restart_backoff_max", 300.0)
        budget = self.cfg.get("scheduler.max_restarts_per_hour", 20)
        delay = base
        while not self._stop.is_set():
            rec.state = "running"
            rec.started_at = time.time()
            self._notify(rec, "running")
            try:
                # SEC-48: 支持单次任务执行看门狗超时
                t_out = rec.timeout if rec.timeout is not None else float(self.cfg.get("scheduler.task_timeout_s", 0) or 0)
                if t_out > 0:
                    await asyncio.wait_for(rec.factory(), timeout=t_out)
                else:
                    await rec.factory()
                # SEC-42: 仅当当前任务仍是 rec 的活跃任务时更新完成状态
                if rec.task is asyncio.current_task():
                    rec.state = "done"
                    self._notify(rec, "done")
                return                      # 正常结束不再重启
            except asyncio.CancelledError:
                # SEC-42: 被替代的旧任务在取消退出时禁止篡改新任务的 running 状态
                if rec.task is asyncio.current_task():
                    rec.state = "cancelled"
                    self._notify(rec, "cancelled")
                raise
            except Exception as exc:
                rec.last_error = "%s: %s" % (type(exc).__name__, exc)
                rec.state = "error"
                self._notify(rec, "error")
                now = time.time()
                rec.restarts_window = [t for t in rec.restarts_window if now - t < 3600]
                if len(rec.restarts_window) >= budget:
                    rec.state = "quarantined"
                    self._notify(rec, "quarantined")
                    await self.store.log_event(
                        "task.quarantined",
                        {"task": rec.name, "restarts_1h": len(rec.restarts_window),
                         "error": rec.last_error})
                    return
                rec.restarts_window.append(now)
                rec.restarts += 1
                rec.next_start_at = now + delay
                await self.store.log_event(
                    "task.restart",
                    {"task": rec.name, "attempt": rec.restarts,
                     "delay_s": delay, "error": rec.last_error})
                try:
                    await asyncio.wait_for(self._stop.wait(), timeout=delay)
                    return
                except asyncio.TimeoutError:
                    pass
                delay = min(cap, delay * 2)

    async def stop_one(self, name: str, timeout: float = 5.0) -> bool:
        rec = self._records.get(name)
        if not rec or not rec.task:
            return False
        rec.task.cancel()
        try:
            await asyncio.wait_for(rec.task, timeout=timeout)
        except (asyncio.CancelledError, asyncio.TimeoutError):
            pass
        rec.state = "cancelled"
        self._notify(rec, "cancelled")
        return True

    async def stop_prefix(self, prefix: str, timeout: float = 8.0) -> int:
        """只停止名字以 ``prefix`` 开头的任务 (多账号互不影响)。

        与 :meth:`stop_all` 不同, 这里不会置位全局 ``_stop``, 因此其它账号/
        插件的任务仍可继续运行或被重新 spawn。
        """
        names = [n for n in list(self._records.keys())
                 if str(n).startswith(str(prefix))]
        for n in names:
            await self.stop_one(n, timeout=timeout)
        return len(names)

    async def stop_by_prefix(self, prefix: str, timeout: float = 8.0) -> int:
        """``stop_prefix`` 的别名。"""
        return await self.stop_prefix(prefix, timeout=timeout)

    async def stop_all(self, timeout: float = 8.0) -> int:
        self._stop.set()
        names = list(self._records.keys())
        for n in names:
            await self.stop_one(n, timeout=timeout)
        return len(names)

    # ---------------------------------------------------------------- 状态
    def status(self) -> Dict[str, Any]:
        recs = [r.public() for r in self._records.values()]
        by_state: Dict[str, int] = {}
        for r in recs:
            by_state[r["state"]] = by_state.get(r["state"], 0) + 1
        return {
            "tasks_total": len(recs),
            "by_state": by_state,
            "unhealthy": [r["name"] for r in recs
                          if r["state"] in ("error", "quarantined")],
            "tasks": recs,
            "limiters": self.limiters.snapshot(),
            "queue": self.queue.snapshot(),
            "settings_revision": self.cfg.revision,
        }


_sup: Optional[TaskSupervisor] = None


def get_supervisor() -> TaskSupervisor:
    global _sup
    if _sup is None:
        from .store import get_store
        st = get_store()
        sg = Settings(st).load()
        _sup = TaskSupervisor(st, sg)
    return _sup