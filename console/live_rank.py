# -*- coding: utf-8 -*-
"""直播人气榜的进程内数据中心。

数据源是抖音网页版「热门直播」流（``live.douyin.com/webcast/feed/``）：
它每次调用只返回约 6 个房间，和传入的 ``count`` 基本无关；不同 ``offset``
与不同 ``partition`` 才会拿到不同房间。2026-10-21 实测确认：

* ``partition`` 0..40 都有数据，且同一 offset 下不同分区几乎不重复；
* ``offset`` 0, 6, 12, 18, 24, 30 都还能拿到新房间；
* 三组 feed 参数（普通 web_live、web_home、web 端 load_more）也各自打开
  不同的候选面。

因此 Hub 每个 tick 发 **两页**请求，按「先 offset=0 铺满所有分区，再逐步加深
offset」的顺序轮换，5 分钟能积累数百个不同房间。这个流是个性化的，并不是
官方全站榜单，UI 上必须诚实标注为「抖音热门直播流候选池」。

口径说明：
* ``user_count`` = 当前在线人数（榜单大数字 / 阈值比较的唯一依据）；
* ``stats.total_user`` = 累计观看人次（页面上的「观」）；
* 顶层 ``like_count`` = 本场点赞数（「赞」）；
* ``stats.follow_count`` = 本场新增粉丝（「粉」）。

质量标记：
* ``status==2`` 且带 ``stats`` 的是完整房间，赞/观/粉才有意义；
* ``status==0`` 的热门流「预览卡片」只提供在线人数，赞/观/粉一律视为未知，
  不能把 0 伪装成真实值。
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import tempfile
import threading
import time
import urllib.parse
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Deque, Dict, Iterator, List, Optional, Tuple

from . import accounts as accounts_mod
from . import live as livemod

# 与其他页面一致，状态只写 console/data 下的单个 JSON，不建数据库表。
DEFAULT_STATE_PATH = Path(__file__).resolve().parent / "data" / "live_rank_state.json"
OFFSETS: Tuple[int, ...] = (0, 6, 12, 18, 24, 30)
PARTITIONS: Tuple[int, ...] = tuple(range(0, 41))
FEED_VARIANTS: Tuple[int, ...] = (0, 1, 2)
PAGES_PER_TICK = 2
INITIAL_BURST_PAGES = 6

# 样本元组：(采样时间, 当前在线人数, 累计赞 or None, 累计新增粉 or None)。
# None 表示该次采样没有可信的累计值（例如预览卡片 / room_info 没有累计赞）。
Sample = Tuple[float, int, Optional[int], Optional[int]]


def build_feed_params(
    variant: int,
    offset: int,
    partition: int = 0,
    now_ms: Optional[int] = None,
) -> Tuple[Dict[str, str], str]:
    """构造一组已实测的 feed 参数，返回 ``(params, device_platform)``。

    三组参数来自不同 web 入口，单次都只回约 6 个房间；再叠加 partition 与
    offset 轮换，才能把候选池铺开。第三组是 web 首页 load_more，需要
    ``device_platform=web`` 且带毫秒级 ``max_time``，少一个都可能拿不到
    同一批数据。
    """
    variant = variant % len(FEED_VARIANTS)
    offset = max(0, int(offset))
    partition = max(0, int(partition))
    if variant == 0:
        return (
            {
                "count": "20",
                "offset": str(offset),
                "partition": str(partition),
                "req_from": "web_live",
            },
            "webapp",
        )
    if variant == 1:
        return (
            {
                "count": "20",
                "offset": str(offset),
                "partition": str(partition),
                "req_from": "web_home",
            },
            "webapp",
        )
    stamp = int(time.time() * 1000) if now_ms is None else int(now_ms)
    return (
        {
            "device_platform": "web",
            "request_tag_from": "web",
            "need_map": "1",
            "app_name": "douyin_web",
            "live_id": "1",
            "language": "zh-CN",
            "is_draw": "1",
            "inner_from_drawer": "0",
            "custom_count": "50",
            "action": "load_more",
            "action_type": "loadmore",
            "enter_source": "web_homepage_hot_web_live_cell",
            "source_key": "web_homepage_hot_web_live_cell",
            "partition": str(partition),
            "offset": str(offset),
            "max_time": str(stamp),
        },
        "web",
    )


def _as_int(value: Any, default: int = 0) -> int:
    """把来源不可信的数字字段尽力转成 int，不做负数修正。"""
    if value is None or isinstance(value, bool):
        return default
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        try:
            return int(float(str(value).strip()))
        except (TypeError, ValueError, OverflowError):
            return default


def _as_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError, OverflowError):
        return default


def _text(value: Any) -> str:
    return str(value).strip() if value is not None else ""


def _first_url(value: Any) -> str:
    """安全读取 ``{"url_list": ["https://..."]}`` 中的第一张图。"""
    if not isinstance(value, dict):
        return ""
    urls = value.get("url_list")
    if not isinstance(urls, list):
        return ""
    for url in urls:
        if isinstance(url, str) and url.strip():
            return url.strip()
    return ""


def _room_url(web_rid: str, room_id: str) -> str:
    rid = web_rid or room_id
    return "https://live.douyin.com/" + urllib.parse.quote(rid, safe="")


def _clean_tags(value: Any) -> List[str]:
    tags: List[str] = []
    if isinstance(value, list):
        for tag in value:
            text = _text(tag)
            if text and text not in tags:
                tags.append(text)
    return tags


def parse_feed_item(item: Any, now: Optional[float] = None) -> Optional[Dict[str, Any]]:
    """把一条 ``/webcast/feed/`` 返回项解析成榜单行（纯函数、无网络）。

    ``now`` 目前只作为兼容参数保留；房间采样时间由 Hub 在入库时统一记录，
    这样同一批数据在测试里可以稳定复现。
    """
    del now  # 纯解析不依赖当前时间，保留参数方便调用方/测试显式传时钟。
    if not isinstance(item, dict):
        return None
    data = item.get("data")
    if not isinstance(data, dict):
        return None

    room_id = _text(data.get("id_str")) or _text(data.get("id"))
    if not room_id:
        return None

    # 注意：不能只看 finish_time —— 它有时是「计划结束时间」，直播中也会存在。
    # status=2 是完整房间；热门流里的 status=0 是「预览卡片」，同样带
    # room_view_stats.display_long = "N 在线观众"（2026-10-21 实测），
    # 不能直接丢弃，否则会损失一半候选池。只有明确已结束(4)等状态才排除。
    status_raw = data.get("status")
    status: Optional[int] = None
    if status_raw is not None:
        try:
            status = int(status_raw)
        except (TypeError, ValueError, OverflowError):
            return None
        if status not in (0, 2):
            return None

    user_count = _as_int(data.get("user_count"))
    if user_count <= 0:
        return None

    owner = data.get("owner")
    if not isinstance(owner, dict):
        owner = {}
    raw_stats = data.get("stats")
    stats: Dict[str, Any] = raw_stats if isinstance(raw_stats, dict) else {}

    # status==0 或完全没有 stats 的卡片只提供在线人数；不能把缺失的赞/观/粉
    # 当成 0，否则前端会出现看似真实的「0 赞」。
    preview = status == 0 or not stats
    quality = "preview" if preview else "full"

    web_rid = _text(owner.get("web_rid")) or _text(owner.get("short_id")) or room_id
    started_at = _as_int(data.get("start_time"))
    if started_at <= 0:
        started_at = _as_int(data.get("create_time"))

    category: Optional[int] = None
    for key in ("base_category", "category"):
        value = data.get(key)
        if value is not None:
            category = _as_int(value, -1)
            if category < 0:
                category = None
            else:
                break

    tags = _clean_tags(data.get("tags"))

    return {
        "room_id": room_id,
        "web_rid": web_rid,
        "url": _room_url(web_rid, room_id),
        "title": _text(data.get("title")),
        "anchor_id": _text(owner.get("id_str")) or _text(owner.get("id")),
        "anchor_name": _text(owner.get("nickname")),
        "avatar": _first_url(owner.get("avatar_thumb")),
        "cover": _first_url(data.get("cover")),
        "user_count": user_count,
        "total_user": _as_int(stats.get("total_user")),
        "like_count": _as_int(data.get("like_count")),
        "follow_count": _as_int(stats.get("follow_count")),
        "started_at": started_at,
        "category": category,
        "tags": tags,
        "live": True,
        "preview": preview,
        "quality": quality,
    }


def _state_record(record: Dict[str, Any], last_seen: Optional[float] = None) -> Dict[str, Any]:
    """把一条内部记录/房间快照规范成可持久化的 JSON 结构。"""
    quality = _text(record.get("quality"))
    preview = bool(record.get("preview")) or quality == "preview"
    if preview:
        quality = "preview"
    elif not quality:
        quality = "full"

    category: Optional[int] = None
    if record.get("category") is not None and record.get("category") != "":
        value = _as_int(record.get("category"), -1)
        if value >= 0:
            category = value

    return {
        "peak_all": max(0, _as_int(record.get("peak_all"))),
        "peak_session": max(0, _as_int(record.get("peak_session"))),
        "title": _text(record.get("title")),
        "anchor_name": _text(record.get("anchor_name")),
        "last_seen": _as_float(
            record.get("last_seen") if last_seen is None else last_seen
        ),
        "user_count": max(0, _as_int(record.get("user_count"))),
        "like_count": max(0, _as_int(record.get("like_count"))),
        "total_user": max(0, _as_int(record.get("total_user"))),
        "follow_count": max(0, _as_int(record.get("follow_count"))),
        "started_at": max(0, _as_int(record.get("started_at"))),
        "web_rid": _text(record.get("web_rid")),
        "url": _text(record.get("url")),
        "avatar": _text(record.get("avatar")),
        "cover": _text(record.get("cover")),
        "anchor_id": _text(record.get("anchor_id")),
        "category": category,
        "tags": _clean_tags(record.get("tags")),
        "preview": preview,
        "quality": quality,
    }


@dataclass
class RoomState:
    """一个直播间在内存里的当前快照与峰值/采样状态。"""

    info: Dict[str, Any]
    first_seen: float
    last_seen: float
    peak_session: int
    session_started_at: int
    peak_all: int
    samples: Deque[Sample] = field(default_factory=lambda: deque(maxlen=60))


# ------------------------------------------------------------------ 租户作用域


def _current_tenant() -> Tuple[str, bool]:
    """当前请求的租户作用域 ``(owner_id, is_admin)``。

    与 console/api.py::_tenant_scope 同源：鉴权中间件把租户身份写进
    auth.current_user_var；没有请求上下文（进程启动预热、后台线程）时
    兜底成 admin —— 与平台其它模块保持一致。
    """
    from .auth import get_current_user

    u = get_current_user() or {}
    is_admin = (u.get("role") == "admin")
    return (str(u.get("id") or "admin"), is_admin)


@contextlib.contextmanager
def _as_tenant(owner_id: str, is_admin: bool) -> Iterator[None]:
    """把租户身份写进 auth 的 ContextVar。

    ``accounts.client_for(account_id)`` 的 owner 校验读的就是这个
    ContextVar。后台轮询任务没有请求上下文（或者残留着**别的**租户的
    上下文），必须显式绑定本租户，否则校验会拿错人比。
    """
    from .auth import current_user_var

    token = current_user_var.set({
        "id": owner_id,
        "username": owner_id,
        "role": "admin" if is_admin else "user",
        "status": "active",
    })
    try:
        yield
    finally:
        current_user_var.reset(token)


def _tenant_client(owner_id: str, is_admin: bool) -> Tuple[Any, Any]:
    """取本租户用的采集客户端（账号 + 已签名客户端）。

    * 账号解析用 ``store().default(owner_id=..., is_admin=False)``：只取**本
      租户名下**的账号。原来的 ``client_for()`` 走的是"当前请求用户"的默认
      账号，而后台轮询任务没有请求上下文，会兜底成 admin —— 于是普通租户
      借用了管理员的默认账号去采集榜单。
    * 客户端构造仍走 ``client_for(account_id)``，复用它自带的 owner 校验
      （越权抛 PermissionError）；为此先把 ContextVar 绑成本租户。
    """
    st = accounts_mod.store()
    acct = st.default(owner_id=owner_id, is_admin=False)
    if acct is None:
        raise RuntimeError("当前租户没有可用账号, 请先在「账号」页导入 Cookie")
    with _as_tenant(owner_id, is_admin):
        client, acct = accounts_mod.client_for(acct.account_id)
    return client, acct


def _tenant_state_path(owner_id: str) -> Path:
    """租户各自的榜单状态文件。

    榜单是**按账号个性化**采集的：共用一份文件会让 A 租户采到的候选池/
    峰值出现在 B 租户的页面上。按 owner 分文件即可隔离。
    """
    if owner_id == "admin":
        return DEFAULT_STATE_PATH      # 兼容既有 admin 状态文件
    safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", owner_id)[:64] or "tenant"
    return DEFAULT_STATE_PATH.parent / ("live_rank_state_%s.json" % safe)


class LiveRankHub:
    """**单个租户**的人气榜数据中心：轮询候选池、维护房间状态、计算榜单与速率。

    每个租户一份实例（见 :class:`LiveRankHubs`）：采集用**本租户自己的
    账号**，榜单状态也各存各的文件，互不串数据。
    """

    SAMPLE_WINDOW_S = 300.0
    MIN_RATE_SPAN_S = 5.0
    LIVE_GAP_S = 900.0
    STALE_AFTER_S = 90.0
    STATE_RETENTION_S = 7 * 24 * 3600
    MAX_STATE_ROOMS = 2000
    MAX_RESTORED_ROOMS = 300
    SAVE_EVERY_S = 60.0
    TOP_REFRESH_INTERVAL_S = 30.0
    TOP_REFRESH_ROOMS = 6
    TOP_REFRESH_GAP_S = 0.4
    MAX_ERROR_LEN = 300
    #: 租户多久没访问榜单就停掉它的轮询任务（每个租户一个后台任务，
    #: 长期无人访问的租户留着空转既浪费账号配额也占资源）。
    IDLE_STOP_S = 900.0

    def __init__(
        self,
        interval_s: float = 6.0,
        state_path: Optional[os.PathLike[str] | str] = None,
        owner_id: Optional[str] = None,
        is_admin: Optional[bool] = None,
    ) -> None:
        if owner_id is None or is_admin is None:
            cur_owner, cur_admin = _current_tenant()
            owner_id = cur_owner if owner_id is None else owner_id
            is_admin = cur_admin if is_admin is None else is_admin
        self.owner_id = str(owner_id)
        self.is_admin = bool(is_admin)
        self.interval_s = max(3.0, min(120.0, _as_float(interval_s, 6.0)))
        if state_path is not None:
            self.state_path = Path(state_path)
        else:
            self.state_path = _tenant_state_path(self.owner_id)
        self._rooms: Dict[str, RoomState] = {}
        self._peaks: Dict[str, Dict[str, Any]] = self._load_state()
        self._restore_recent_rooms()
        self._last_state_save = 0.0
        self._last_top_refresh = 0.0
        # 排序原则：先 offset=0 铺满 0..40 分区，再逐步加深 offset。
        # 每个 tick 取其中连续两页，因此 5 分钟能扫过约 100 页。
        self._poll_specs: Tuple[Tuple[int, int, int], ...] = tuple(
            (variant, offset, partition)
            for offset in OFFSETS
            for partition in PARTITIONS
            for variant in FEED_VARIANTS
        )
        self._poll_index = 0
        self._cycles = 0
        self._requests = 0
        self._last_ok: Optional[float] = None
        self._last_error: Optional[str] = None
        self._next_poll_at = 0.0
        self._fetching = False
        self._first_cycle_done: Optional[asyncio.Event] = None
        self._task: Optional[asyncio.Task[None]] = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._lock = asyncio.Lock()
        # 最后一次被访问的时间；超过 IDLE_STOP_S 没有访问就停掉轮询任务。
        self._last_access = time.time()

    # ------------------------------------------------------------------ 生命周期
    def touch(self) -> None:
        """标记"本租户刚用过榜单"，续活后台轮询任务。"""
        self._last_access = time.time()

    async def ensure_started(self) -> None:
        """在当前事件循环上惰性启动唯一轮询任务；重复调用无副作用。"""
        loop = asyncio.get_running_loop()
        self.touch()
        if self._task is not None and not self._task.done() and self._loop is loop:
            return
        self._loop = loop
        self._first_cycle_done = asyncio.Event()
        if self._cycles > 0 or self._rooms:
            self._first_cycle_done.set()
        self._next_poll_at = time.time()
        self._task = asyncio.create_task(self._poll_loop(), name="live-rank-hub")

    async def wait_initial(self, timeout: float = 3.5) -> bool:
        """冷启动首轮并发拉取的有界等待，避免首次打开看到空白骨架屏，也绝不卡死请求。"""
        if self._cycles > 0 or self._rooms:
            return True
        ev = self._first_cycle_done
        if ev is None:
            return False
        try:
            await asyncio.wait_for(ev.wait(), timeout=max(0.2, float(timeout)))
            return True
        except asyncio.TimeoutError:
            return False

    async def stop(self) -> None:
        """停止轮询并把峰值状态落盘（供进程退出/测试显式调用）。"""
        task = self._task
        self._task = None
        if task is not None and not task.done():
            task.cancel()
            if task is not asyncio.current_task():
                try:
                    await task
                except (asyncio.CancelledError, Exception):
                    pass
        self._save_state()

    async def _poll_loop(self) -> None:
        """常驻轮询循环：单次失败只记录错误并退避，绝不把任务抛死。"""
        failures = 0
        while True:
            if time.time() - self._last_access > self.IDLE_STOP_S:
                # 租户长时间不用榜单：主动收工，别空占账号配额。
                self._task = None
                self._save_state()
                return
            ok = False
            try:
                is_cold = self._cycles == 0 and len(self._rooms) == 0
                ok = await self.refresh(
                    pages=INITIAL_BURST_PAGES if is_cold else PAGES_PER_TICK
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # 兜底：刷新函数本身也不应让任务退出
                self._last_error = self._short_error(exc)
            if ok:
                failures = 0
                delay = self.interval_s
            else:
                failures = min(6, failures + 1)
                # 指数退避，最长 60 秒；第一档也从 interval_s 起算。
                delay = min(60.0, self.interval_s * (2 ** failures))
            self._next_poll_at = time.time() + delay
            await asyncio.sleep(delay)

    async def refresh(self, *, pages: Optional[int] = None) -> bool:
        """立即并发轮询；默认两页（冷启动首轮由 _poll_loop 传入 INITIAL_BURST_PAGES 以大幅提速）。"""
        async with self._lock:
            self._fetching = True
            try:
                is_cold = self._cycles == 0 and len(self._rooms) == 0
                page_count = max(1, int(pages if pages is not None else PAGES_PER_TICK))
                self._cycles += 1
                specs: List[Tuple[int, int, int]] = []
                for _ in range(page_count):
                    specs.append(self._poll_specs[self._poll_index])
                    self._poll_index = (self._poll_index + 1) % len(self._poll_specs)
                self._requests += len(specs)

                results = await asyncio.gather(
                    *(
                        asyncio.to_thread(self._fetch_page, variant, offset, partition)
                        for variant, offset, partition in specs
                    ),
                    return_exceptions=True,
                )

                now = time.time()
                ok_pages = 0
                errors: List[str] = []
                for (variant, offset, partition), resp in zip(specs, results):
                    label = "variant=%s, offset=%s, partition=%s" % (
                        variant,
                        offset,
                        partition,
                    )
                    if isinstance(resp, BaseException):
                        if isinstance(resp, asyncio.CancelledError):
                            raise resp
                        errors.append("%s: %s" % (label, self._short_error(resp)))
                        continue
                    if not isinstance(resp, dict) or resp.get("status_code") != 0:
                        errors.append("%s: %s" % (label, self._response_error(resp)))
                        continue
                    data = resp.get("data")
                    if not isinstance(data, list) or not data:
                        errors.append("%s: 热门直播流返回空数据" % label)
                        continue
                    try:
                        self._ingest_items(data, now=now)
                        ok_pages += 1
                    except Exception as exc:  # 单页解析失败不影响另一页
                        errors.append("%s: %s" % (label, self._short_error(exc)))

                if ok_pages <= 0:
                    self._last_error = self._short_error(
                        "本轮 %d 页均刷新失败: " % len(specs) + ("; ".join(errors[:2]) or "无有效响应")
                    )
                    return False

                self._prune(now)
                self._last_ok = now
                self._last_error = None
                try:
                    # 冷启动首轮优先把热门流数据立刻呈现给用户，跳过串行 6 次 room_info 补采样阻塞
                    if not is_cold:
                        await self._refresh_top_rooms(now)
                except asyncio.CancelledError:
                    raise
                except Exception:
                    # top 房间补采样失败不影响 feed 主流程，也不要每 tick 重试打爆。
                    self._last_top_refresh = time.time()
                    self._last_error = None
                if time.time() - self._last_state_save >= self.SAVE_EVERY_S:
                    self._save_state()
                return True
            finally:
                self._fetching = False
                if self._first_cycle_done is not None:
                    self._first_cycle_done.set()

    # ------------------------------------------------------------------ 网络
    def _fetch_page(self, variant: int, offset: int, partition: int) -> Dict[str, Any]:
        """阻塞抓取一页；在线程里执行，客户端必须在 finally 关闭。"""
        client = None
        try:
            client, acct = self._client_for_tenant()
            params, device_platform = build_feed_params(variant, offset, partition)
            return livemod._fetch_json(
                client,
                acct,
                "live.douyin.com",
                "/webcast/feed/",
                params,
                device_platform=device_platform,
            )
        finally:
            if client is not None:
                try:
                    client.close()
                except Exception:
                    pass

    def _client_for_tenant(self) -> Tuple[Any, Any]:
        """取本租户账号对应的采集客户端。

        绝不走 client_for() 的"全局默认账号"分支：榜单轮询跑在后台任务
        里，auth.current_user_var 未必属于发起请求的租户，直接用会把
        管理员（或别的租户）的默认账号借去采集。这里显式带上租户作用域。
        """
        return _tenant_client(self.owner_id, self.is_admin)

    def _fetch_room_info(self, room_id: str) -> Dict[str, Any]:
        """阻塞抓取单个房间的 info_by_scene；在线程里执行。"""
        client = None
        try:
            client, acct = self._client_for_tenant()
            return livemod.room_info(client, acct, str(room_id))
        finally:
            if client is not None:
                try:
                    client.close()
                except Exception:
                    pass

    @staticmethod
    def _response_error(resp: Any) -> str:
        if not isinstance(resp, dict):
            return "热门直播流响应类型异常: %s" % type(resp).__name__
        parts: List[str] = []
        for key in ("verdict", "http", "status_code", "snippet", "error"):
            value = resp.get(key)
            if value not in (None, "", []):
                parts.append("%s=%s" % (key, value))
        return "热门直播流刷新失败: " + ("; ".join(parts) or repr(resp))

    def _short_error(self, exc: Any) -> str:
        text = str(exc).strip() or type(exc).__name__
        return text[: self.MAX_ERROR_LEN]

    # ------------------------------------------------------------------ top 房间补采样
    async def _refresh_top_rooms(self, now: Optional[float] = None) -> int:
        """每 30 秒给当前在线前 6 名补一次 room_info 采样。

        ``room_info`` 没有累计 ``like_count``（web 观众恒为 0），所以只会追加
        viewer 采样；赞速仍然只依赖 feed 里完整房间的 like_count 变化。
        串行请求，间隔 0.4s，避免瞬时并发触发风控。
        """
        clock = time.time() if now is None else float(now)
        if clock - self._last_top_refresh < self.TOP_REFRESH_INTERVAL_S:
            return 0
        states = sorted(
            self._rooms.values(),
            key=lambda state: (
                -_as_int(state.info.get("user_count")),
                _text(state.info.get("room_id")),
            ),
        )[: self.TOP_REFRESH_ROOMS]
        updated = 0
        for index, state in enumerate(states):
            if index > 0:
                await asyncio.sleep(self.TOP_REFRESH_GAP_S)
            room_id = _text(state.info.get("room_id"))
            if not room_id:
                continue
            try:
                resp = await asyncio.to_thread(self._fetch_room_info, room_id)
            except asyncio.CancelledError:
                raise
            except Exception:
                continue
            data = resp.get("data") if isinstance(resp, dict) else None
            if not isinstance(data, dict):
                continue
            if self._merge_room_info(state, data):
                updated += 1
        self._last_top_refresh = time.time()
        return updated

    def _merge_room_info(self, state: RoomState, data: Dict[str, Any]) -> bool:
        """把 room_info 的实时字段合并进 state，并追加一条 viewer 采样。"""
        user_count = _as_int(data.get("user_count"))
        if user_count <= 0:
            return False
        sample_now = time.time()
        owner = data.get("owner")
        if not isinstance(owner, dict):
            owner = {}
        info = state.info
        info["user_count"] = user_count
        title = _text(data.get("title"))
        if title:
            info["title"] = title
        anchor_name = _text(owner.get("nickname"))
        if anchor_name:
            info["anchor_name"] = anchor_name
        avatar = (
            _first_url(owner.get("avatar_thumb"))
            or _first_url(owner.get("avatar_large"))
            or _first_url(owner.get("avatar_medium"))
        )
        if avatar:
            info["avatar"] = avatar
        cover = _first_url(data.get("cover"))
        if cover:
            info["cover"] = cover
        started_at = _as_int(data.get("start_time")) or _as_int(data.get("create_time"))
        if started_at > 0:
            if state.session_started_at > 0 and started_at != state.session_started_at:
                state.session_started_at = started_at
                state.peak_session = user_count
                state.samples.clear()
            else:
                state.session_started_at = started_at
            info["started_at"] = started_at
        web_rid = _text(owner.get("web_rid"))
        if web_rid:
            info["web_rid"] = web_rid
            info["url"] = _room_url(web_rid, _text(info.get("room_id")))
        anchor_id = _text(owner.get("id_str")) or _text(owner.get("id"))
        if anchor_id:
            info["anchor_id"] = anchor_id

        state.peak_session = max(state.peak_session, user_count)
        state.peak_all = max(state.peak_all, user_count)
        state.last_seen = max(state.last_seen, sample_now)
        # room_info 的 like/follow 对 web 观众不可信，置 None 表示本次未知。
        state.samples.append((sample_now, user_count, None, None))
        return True

    # ------------------------------------------------------------------ 入库/采样
    def _ingest_items(self, items: List[Any], now: Optional[float] = None) -> int:
        """解析并入库一页原始 feed items，返回有效房间数。"""
        rows = [row for row in (parse_feed_item(item, now) for item in items) if row]
        self._ingest_rows(rows, now=now)
        return len(rows)

    def _ingest_rows(
        self, rows: List[Dict[str, Any]], now: Optional[float] = None
    ) -> None:
        """把已解析行写入内存（测试可直接用它注入状态，无需启动轮询）。"""
        clock = time.time() if now is None else float(now)
        for raw_row in rows:
            room_id = _text(raw_row.get("room_id"))
            if not room_id:
                continue
            user_count = max(0, _as_int(raw_row.get("user_count")))
            if user_count <= 0:
                continue

            row = dict(raw_row)
            preview = bool(row.get("preview")) or _text(row.get("quality")) == "preview"
            row["preview"] = preview
            row["quality"] = "preview" if preview else "full"
            row["user_count"] = user_count
            if preview:
                # 预览卡片没有累计赞/观众/粉丝；统一归零，前端显示 —。
                row["like_count"] = 0
                row["total_user"] = 0
                row["follow_count"] = 0

            started_at = _as_int(row.get("started_at"))
            # 预览卡片没有累计赞/粉；None 表示「本次采样未知」，绝不写 0。
            like_count: Optional[int] = None if preview else _as_int(row.get("like_count"))
            follow_count: Optional[int] = (
                None if preview else _as_int(row.get("follow_count"))
            )

            state = self._rooms.get(room_id)
            if state is None:
                loaded = self._peaks.get(room_id) or {}
                info = dict(row)
                for key in (
                    "title",
                    "anchor_name",
                    "avatar",
                    "cover",
                    "web_rid",
                    "url",
                    "anchor_id",
                ):
                    if not info.get(key) and loaded.get(key):
                        info[key] = loaded[key]
                if not info.get("tags"):
                    info["tags"] = _clean_tags(loaded.get("tags"))
                peak_all = max(_as_int(loaded.get("peak_all")), user_count)
                state = RoomState(
                    info=info,
                    first_seen=clock,
                    last_seen=clock,
                    peak_session=user_count,
                    session_started_at=started_at,
                    peak_all=peak_all,
                )
                state.samples.append((clock, user_count, like_count, follow_count))
                self._rooms[room_id] = state
                continue

            # 同一场直播：峰值单调递增。只有两边都有可信 started_at 且确实
            # 不同，才说明主播重新开播；预览卡片缺 start_time 时不能误判。
            if (
                started_at > 0
                and state.session_started_at > 0
                and started_at != state.session_started_at
            ):
                state.peak_session = user_count
                state.session_started_at = started_at
                state.samples.clear()
            else:
                if started_at > 0 and state.session_started_at <= 0:
                    state.session_started_at = started_at
                state.peak_session = max(state.peak_session, user_count)
            state.peak_all = max(state.peak_all, user_count)
            state.info = self._merge_feed_row_info(state.info, row)
            state.last_seen = max(state.last_seen, clock)
            if not state.samples or clock - state.samples[-1][0] >= 2.0:
                state.samples.append((clock, user_count, like_count, follow_count))

    @staticmethod
    def _merge_feed_row_info(
        old: Dict[str, Any], row: Dict[str, Any]
    ) -> Dict[str, Any]:
        """合并 feed 行；预览卡片不能覆盖已知的完整房间指标。"""
        incoming = dict(row)
        if incoming.get("preview") and _text(old.get("quality")) == "full":
            merged = dict(old)
            merged["user_count"] = incoming.get("user_count", old.get("user_count"))
            for key in (
                "title",
                "anchor_name",
                "avatar",
                "cover",
                "web_rid",
                "url",
                "anchor_id",
            ):
                if incoming.get(key):
                    merged[key] = incoming[key]
            if not merged.get("tags"):
                merged["tags"] = _clean_tags(incoming.get("tags"))
            return merged

        merged = dict(old)
        merged.update(incoming)
        for key in (
            "title",
            "anchor_name",
            "avatar",
            "cover",
            "web_rid",
            "url",
            "anchor_id",
        ):
            if not merged.get(key) and old.get(key):
                merged[key] = old[key]
        if _as_int(merged.get("started_at")) <= 0 and _as_int(old.get("started_at")) > 0:
            merged["started_at"] = old["started_at"]
        if merged.get("category") is None and old.get("category") is not None:
            merged["category"] = old["category"]
        if not merged.get("tags") and old.get("tags"):
            merged["tags"] = _clean_tags(old.get("tags"))
        return merged

    def _prune(self, now: Optional[float] = None) -> None:
        """超过 15 分钟没再出现的房间移出实时池，但峰值仍留在持久状态。"""
        clock = time.time() if now is None else float(now)
        for room_id, state in list(self._rooms.items()):
            if clock - state.last_seen > self.LIVE_GAP_S:
                self._remember_peak(state)
                self._rooms.pop(room_id, None)

    # ------------------------------------------------------------------ 指标
    def _metrics(self, state: RoomState, now: float) -> Dict[str, int]:
        """窗口内至少两次有效采样才计算速率，否则返回 0（前端显示 —）。"""
        window = [
            sample
            for sample in state.samples
            if 0 <= now - sample[0] <= self.SAMPLE_WINDOW_S
        ]

        def points(index: int):
            return [
                (sample[0], sample[index])
                for sample in window
                if len(sample) > index and sample[index] is not None
            ]

        def rate(index: int) -> int:
            pts = points(index)
            if len(pts) < 2:
                return 0
            span = pts[-1][0] - pts[0][0]
            # 两次采样挨得太近时，任何微小抖动都会被放大成夸张的「每分钟」值。
            if span < self.MIN_RATE_SPAN_S:
                return 0
            return int(round(max(0, pts[-1][1] - pts[0][1]) * 60.0 / span))

        def ready(index: int) -> bool:
            pts = points(index)
            return len(pts) >= 2 and (pts[-1][0] - pts[0][0]) >= self.MIN_RATE_SPAN_S

        rates = {
            "likes_per_min": rate(2),
            "follows_per_min": rate(3),
            "viewers_per_min": rate(1),
            # 0 也可能是真实速率（例如在线人数没变）；前端用 ready 区分
            # “算出来就是 0”与“样本不足，无法计算”。
            "likes_rate_ready": ready(2),
            "follows_rate_ready": ready(3),
            "viewers_rate_ready": ready(1),
        }
        started_at = _as_int(state.info.get("started_at"))
        duration_s = max(0, int(now - started_at)) if 0 < started_at <= now else 0
        like_count = max(0, _as_int(state.info.get("like_count")))
        # 实时赞速需要两次 like 采样；没有时用“累计赞 / 开播时长”给一个
        # 明确标注为估算的平均赞速，避免完整房间也长期显示 —。
        likes_avg_per_min = (
            int(round(like_count * 60.0 / duration_s))
            if duration_s >= 60 and like_count > 0 else 0
        )
        return {
            **rates,
            "duration_s": duration_s,
            "likes_avg_per_min": likes_avg_per_min,
            "peak_session": max(0, state.peak_session),
            "peak_all": max(0, state.peak_all, state.peak_session),
        }

    def _public_row(self, state: RoomState, now: float) -> Dict[str, Any]:
        row = dict(state.info)
        row.update(self._metrics(state, now))
        row["last_seen"] = state.last_seen
        age_s = max(0, int(now - state.last_seen))
        row["age_s"] = age_s
        row["stale"] = age_s > self.STALE_AFTER_S
        preview = bool(row.get("preview")) or _text(row.get("quality")) == "preview"
        row["preview"] = preview
        if preview:
            row["quality"] = "preview"
        elif not row.get("quality"):
            row["quality"] = "full"
        row["rank"] = 0
        return row

    # ------------------------------------------------------------------ 查询
    def room(self, room_id: str) -> Optional[Dict[str, Any]]:
        """单房间人气榜数据（排名/在线/涨速）；未收录返回 None。"""
        rid = _text(room_id)
        state = self._rooms.get(rid)
        if state is None:
            return None
        now = time.time()
        rows = sorted(
            self._rooms.values(),
            key=lambda st: (-_as_int(st.info.get("user_count")), _text(
                st.info.get("room_id"))))
        rank = 0
        for index, st in enumerate(rows, 1):
            if st is state:
                rank = index
                break
        row = self._public_row(state, now)
        row["rank"] = rank
        row["pool_size"] = len(rows)
        return row

    def top(self, threshold: int, limit: int = 20) -> Dict[str, Any]:
        """按当前在线人数排序。阈值单位是人，0 表示不设阈值。"""
        threshold_i = max(0, min(10_000_000, _as_int(threshold)))
        limit_i = max(1, min(100, _as_int(limit, 20)))
        now = time.time()
        rows = [self._public_row(state, now) for state in self._rooms.values()]
        rows.sort(key=lambda row: (-_as_int(row.get("user_count")), _text(row.get("room_id"))))
        for index, row in enumerate(rows, 1):
            row["rank"] = index

        if threshold_i > 0:
            qualified = [row for row in rows if _as_int(row.get("user_count")) >= threshold_i]
            candidates = [row for row in rows if _as_int(row.get("user_count")) < threshold_i][:10]
            visible = qualified[:limit_i]
        else:
            qualified = rows
            candidates = []
            visible = rows[:limit_i]

        full_count = sum(1 for row in rows if not row.get("preview"))
        preview_count = len(rows) - full_count
        max_user_count = max((_as_int(row.get("user_count")) for row in rows), default=0)
        updated_at = self._last_ok
        if updated_at is None and rows:
            updated_at = max(state.last_seen for state in self._rooms.values())
        return {
            "threshold": threshold_i,
            "updated_at": updated_at,
            "pool_size": len(rows),
            "qualified_count": len(qualified),
            "full_count": full_count,
            "preview_count": preview_count,
            "max_user_count": max_user_count,
            "rooms": visible,
            "candidates": candidates,
            "status": self.status(),
        }

    def status(self) -> Dict[str, Any]:
        """任务/轮询状态；next_poll_in 为距离下一轮的秒数。"""
        running = self._task is not None and not self._task.done()
        next_in = 0.0
        if running and self._next_poll_at:
            next_in = round(max(0.0, self._next_poll_at - time.time()), 1)
        return {
            "running": running,
            "fetching": self._fetching,
            "warming_up": bool(self._cycles == 0 and len(self._rooms) == 0),
            "initial_ready": bool(self._cycles > 0 or len(self._rooms) > 0),
            "account_missing": bool(self._last_error and "没有可用账号" in self._last_error),
            "interval_s": self.interval_s,
            "last_ok": self._last_ok,
            "last_error": self._last_error,
            "cycles": self._cycles,
            "requests": self._requests,
            "pool_size": len(self._rooms),
            "next_poll_in": next_in,
        }

    # ------------------------------------------------------------------ 峰值持久化
    def _remember_peak(self, state: RoomState, last_seen: Optional[float] = None) -> None:
        info = state.info
        room_id = _text(info.get("room_id"))
        if not room_id:
            return
        record = _state_record(
            {
                "peak_all": max(0, state.peak_all, state.peak_session),
                "peak_session": max(0, state.peak_session),
                "title": info.get("title"),
                "anchor_name": info.get("anchor_name"),
                "last_seen": state.last_seen if last_seen is None else last_seen,
                "user_count": info.get("user_count"),
                "like_count": info.get("like_count"),
                "total_user": info.get("total_user"),
                "follow_count": info.get("follow_count"),
                "started_at": info.get("started_at"),
                "web_rid": info.get("web_rid"),
                "url": info.get("url"),
                "avatar": info.get("avatar"),
                "cover": info.get("cover"),
                "anchor_id": info.get("anchor_id"),
                "category": info.get("category"),
                "tags": info.get("tags"),
                "preview": info.get("preview"),
                "quality": info.get("quality"),
            }
        )
        self._peaks[room_id] = record

    def _load_state(self) -> Dict[str, Dict[str, Any]]:
        """读取史峰文件；文件不存在/损坏时静默从空状态开始。"""
        path = self.state_path
        if not isinstance(path, Path):
            path = Path(path)
        try:
            with path.open("r", encoding="utf-8") as handle:
                payload = json.load(handle)
        except (FileNotFoundError, OSError, ValueError, TypeError):
            return {}
        rooms = payload.get("rooms") if isinstance(payload, dict) else None
        if not isinstance(rooms, dict):
            return {}
        cutoff = time.time() - self.STATE_RETENTION_S
        peaks: Dict[str, Dict[str, Any]] = {}
        for room_id, record in rooms.items():
            if not isinstance(record, dict):
                continue
            last_seen = _as_float(record.get("last_seen"))
            if last_seen < cutoff:
                continue
            key = _text(room_id)
            if not key:
                continue
            peaks[key] = _state_record(record, last_seen=last_seen)
        return peaks

    def _restore_recent_rooms(self, now: Optional[float] = None) -> int:
        """从持久状态恢复 15 分钟内仍有在线人数的房间，避免重启榜单清空。"""
        clock = time.time() if now is None else float(now)
        cutoff = clock - self.LIVE_GAP_S
        candidates: List[Tuple[float, str, Dict[str, Any]]] = []
        for room_id, record in self._peaks.items():
            user_count = _as_int(record.get("user_count"))
            last_seen = _as_float(record.get("last_seen"))
            if user_count <= 0 or last_seen < cutoff:
                continue
            candidates.append((last_seen, room_id, record))
        candidates.sort(key=lambda item: item[0], reverse=True)

        for last_seen, room_id, record in candidates[: self.MAX_RESTORED_ROOMS]:
            user_count = _as_int(record.get("user_count"))
            preview = bool(record.get("preview")) or _text(record.get("quality")) == "preview"
            quality = "preview" if preview else "full"
            web_rid = _text(record.get("web_rid")) or room_id
            info: Dict[str, Any] = {
                "room_id": room_id,
                "web_rid": web_rid,
                "url": _text(record.get("url")) or _room_url(web_rid, room_id),
                "title": _text(record.get("title")),
                "anchor_id": _text(record.get("anchor_id")),
                "anchor_name": _text(record.get("anchor_name")),
                "avatar": _text(record.get("avatar")),
                "cover": _text(record.get("cover")),
                "user_count": user_count,
                "total_user": _as_int(record.get("total_user")),
                "like_count": _as_int(record.get("like_count")),
                "follow_count": _as_int(record.get("follow_count")),
                "started_at": _as_int(record.get("started_at")),
                "category": record.get("category"),
                "tags": _clean_tags(record.get("tags")),
                "live": True,
                "preview": preview,
                "quality": quality,
            }
            peak_session = max(_as_int(record.get("peak_session")), user_count)
            peak_all = max(_as_int(record.get("peak_all")), peak_session, user_count)
            state = RoomState(
                info=info,
                first_seen=last_seen,
                last_seen=last_seen,
                peak_session=peak_session,
                session_started_at=_as_int(record.get("started_at")),
                peak_all=peak_all,
            )
            # 用持久快照初始化一条 sample；赞/粉只有在完整房间时才可信。
            likes = None if preview else _as_int(record.get("like_count"))
            follows = None if preview else _as_int(record.get("follow_count"))
            state.samples.append((last_seen, user_count, likes, follows))
            self._rooms[room_id] = state
        return len(self._rooms)

    def _save_state(self, now: Optional[float] = None) -> None:
        """原子写峰值文件：temp + os.replace；只保留 7 天/最多 2000 间房。"""
        clock = time.time() if now is None else float(now)
        for state in self._rooms.values():
            self._remember_peak(state)
        cutoff = clock - self.STATE_RETENTION_S
        recent = [
            (room_id, record)
            for room_id, record in self._peaks.items()
            if _as_float(record.get("last_seen")) >= cutoff
        ]
        recent.sort(key=lambda pair: _as_float(pair[1].get("last_seen")), reverse=True)
        rooms = {
            room_id: _state_record(record)
            for room_id, record in recent[: self.MAX_STATE_ROOMS]
        }
        self._peaks = {room_id: dict(record) for room_id, record in rooms.items()}
        self._last_state_save = clock

        temp_path: Optional[str] = None
        try:
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            fd, temp_path = tempfile.mkstemp(
                prefix=".live_rank_state.", suffix=".tmp", dir=str(self.state_path.parent)
            )
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(
                    {"rooms": rooms},
                    handle,
                    ensure_ascii=False,
                    indent=1,
                    sort_keys=True,
                )
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_path, self.state_path)
            temp_path = None
        except OSError as exc:
            self._last_error = self._short_error("状态保存失败: %s" % exc)
        finally:
            if temp_path:
                try:
                    os.unlink(temp_path)
                except OSError:
                    pass


_HUBS: Optional["LiveRankHubs"] = None


class LiveRankHubs:
    """按租户分发的人气榜 Hub 集合。

    每个租户一份 :class:`LiveRankHub`：

    * 采集只用**本租户自己名下的账号**（绝不借用管理员/其它租户的默认账号）；
    * 峰值状态各存各的文件，候选池/峰值互不串。

    对外仍只有一个入口 :func:`get_hub`，调用时按**当前请求的租户**路由。
    """

    def __init__(self) -> None:
        self._hubs: Dict[str, LiveRankHub] = {}
        self._lock = threading.Lock()

    def hub_for(self, owner_id: str, is_admin: bool = False) -> LiveRankHub:
        """取（或创建）指定租户的 Hub。"""
        with self._lock:
            hub = self._hubs.get(owner_id)
            if hub is None:
                hub = LiveRankHub(owner_id=owner_id, is_admin=is_admin)
                self._hubs[owner_id] = hub
            elif hub.is_admin != bool(is_admin):
                # 角色变了（提权/降权）要同步，否则采集用的账号范围会过期。
                hub.is_admin = bool(is_admin)
            return hub

    def _current(self) -> LiveRankHub:
        owner_id, is_admin = _current_tenant()
        hub = self.hub_for(owner_id, is_admin)
        hub.touch()
        return hub

    # ---------------------------------------------------------- 对外接口
    async def ensure_started(self) -> None:
        await self._current().ensure_started()

    async def wait_initial(self, timeout: float = 3.5) -> bool:
        return await self._current().wait_initial(timeout=timeout)

    async def refresh(self, *, pages: Optional[int] = None) -> bool:
        return await self._current().refresh(pages=pages)

    def top(self, threshold: int, limit: int = 20) -> Dict[str, Any]:
        return self._current().top(threshold, limit)

    def room(self, room_id: str) -> Optional[Dict[str, Any]]:
        return self._current().room(room_id)

    def status(self) -> Dict[str, Any]:
        return self._current().status()

    async def stop(self) -> None:
        """停掉所有租户的 Hub（进程退出时用，避免残留后台任务）。"""
        with self._lock:
            hubs = list(self._hubs.values())
            self._hubs.clear()
        for hub in hubs:
            try:
                await hub.stop()
            except Exception:                             # noqa: BLE001
                pass


def get_hub() -> LiveRankHubs:
    """进程级单例；首次调用时创建，不启动任务。

    返回的是**按租户分发**的集合，方法内部按当前请求的租户上下文路由，
    因此普通租户不会用到管理员的默认账号去采集。
    """
    global _HUBS
    if _HUBS is None:
        _HUBS = LiveRankHubs()
    return _HUBS
