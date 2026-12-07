# -*- coding: utf-8 -*-
"""直播人气榜 API。

路由故意保持无状态：真正的轮询任务由 ``LiveRankHub`` 在首次访问时惰性启动。
阈值参数单位是「人」（例如 100000 = 10 万），不是万。
"""

from __future__ import annotations

from fastapi import APIRouter

from .live_rank import get_hub

router = APIRouter(prefix="/api/live_rank", tags=["live_rank"])


@router.get("/top")
async def live_rank_top(threshold: int = 100_000, limit: int = 20):
    """返回当前在线人数榜；默认 10 万人，0 表示全部。冷启动首轮有界等待以尽快返回数据。"""
    hub = get_hub()
    await hub.ensure_started()
    st = hub.status()
    if st.get("warming_up") and not st.get("last_error"):
        await hub.wait_initial(timeout=3.5)
    return hub.top(threshold, limit)


@router.get("/room")
async def live_rank_room(room_id: str):
    """单房间人气榜数据（直播间页联动用）。"""
    hub = get_hub()
    await hub.ensure_started()
    row = hub.room(room_id)
    if row is None:
        return {"ok": False, "room_id": room_id, "error": "人气榜暂未收录该房间"}
    return {"ok": True, **row}


@router.get("/status")
async def live_rank_status():
    """返回轮询任务状态与最近一次错误。"""
    hub = get_hub()
    await hub.ensure_started()
    return hub.status()


@router.post("/refresh")
async def live_rank_refresh(threshold: int = 100_000, limit: int = 20):
    """强制立即刷新一轮（冷启动时并发 6 页加速），然后返回同一套榜单结果。"""
    from .live_rank import INITIAL_BURST_PAGES
    hub = get_hub()
    await hub.ensure_started()
    st = hub.status()
    await hub.refresh(pages=INITIAL_BURST_PAGES if st.get("pool_size", 0) == 0 else None)
    return hub.top(threshold, limit)
