# -*- coding: utf-8 -*-
"""推流画面控制 API：背景、纯净锁定、鼠标隐藏时长与画面重载。

推流专用页（``/live/whale-cast``）不再自带任何控件：它只轮询本接口读取状态，
所有操作集中在控制台「直播」页完成，保证推出去的画面绝对干净。

路由前缀 ``/api/live_cast``；状态仅存进程内存（重启回到默认值），不落盘。
"""

from __future__ import annotations

import threading
import time
from typing import Any, Dict, Optional

from fastapi import APIRouter
from pydantic import BaseModel, Field

router = APIRouter(prefix="/api/live_cast", tags=["live_cast"])

BG_OPTIONS = ("whale_page", "green", "blue", "black", "white")

_lock = threading.Lock()
_state: Dict[str, Any] = {
    "bg": "whale_page",
    "lock_clean": False,
    "idle_hide_sec": 2,
    "reload_seq": 0,
    "updated_at": 0.0,
}


def _snapshot() -> Dict[str, Any]:
    with _lock:
        return dict(_state)


class CastStateIn(BaseModel):
    bg: Optional[str] = Field(default=None, max_length=20)
    lock_clean: Optional[bool] = None
    idle_hide_sec: Optional[int] = Field(default=None, ge=1, le=10)


@router.get("/state")
def get_state() -> Dict[str, Any]:
    """推流页轮询用：返回当前画面控制状态。"""
    return _snapshot()


@router.put("/state")
def put_state(payload: CastStateIn) -> Dict[str, Any]:
    with _lock:
        if payload.bg is not None and payload.bg in BG_OPTIONS:
            _state["bg"] = payload.bg
        if payload.lock_clean is not None:
            _state["lock_clean"] = bool(payload.lock_clean)
        if payload.idle_hide_sec is not None:
            _state["idle_hide_sec"] = int(payload.idle_hide_sec)
        _state["updated_at"] = time.time()
        return dict(_state)


@router.post("/reload")
def post_reload() -> Dict[str, Any]:
    """让推流页重建 iframe（画面卡死/白屏时用）。"""
    with _lock:
        _state["reload_seq"] = int(_state["reload_seq"]) + 1
        _state["updated_at"] = time.time()
        return dict(_state)