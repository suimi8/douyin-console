# -*- coding: utf-8 -*-
"""直播直推 API：推流地址解析、音频设备枚举、ffmpeg 起停与状态。

路由前缀 ``/api/live_push``；全部走本机 127.0.0.1 + 控制台 token 鉴权。
"""

from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from . import live_push


def _require_admin(request: Request) -> Dict[str, Any]:
    """HIGH-03: 宿主机直播直推控制仅对系统管理员开放。"""
    u = getattr(getattr(request, "state", None), "user", None)
    if not (u and isinstance(u, dict)):
        from .auth import get_current_user
        u = get_current_user()
    if (u or {}).get("role") != "admin":
        raise HTTPException(status_code=403, detail="宿主机直播直推仅限系统管理员操作")
    return u


router = APIRouter(
    prefix="/api/live_push",
    tags=["live_push"],
    dependencies=[Depends(_require_admin)],
)


class PushStartIn(BaseModel):
    window_title: str = Field(default=live_push.DEFAULT_WINDOW_TITLE, max_length=120)
    audio_device: Optional[str] = Field(default=None, max_length=200)
    fps: int = Field(default=live_push.DEFAULT_FPS, ge=5, le=60)
    bitrate_kbps: int = Field(default=live_push.DEFAULT_BITRATE_KBPS, ge=500, le=20000)
    dry_run: bool = False


@router.get("/url")
def live_push_url() -> Dict[str, Any]:
    """解析直播伴侣本地 store 的推流地址（脱敏视图，不含明文 push_url）。"""
    target = live_push.public_target(live_push.read_push_target())
    target["ffmpeg"] = live_push.ffmpeg_path() or ""
    return target


@router.get("/devices")
def live_push_devices() -> Dict[str, Any]:
    """枚举 dshow 音频设备（虚拟声卡/立体声混音优先由后端自动挑选）。"""
    return live_push.list_audio_devices()


@router.post("/start")
def live_push_start(payload: PushStartIn) -> Dict[str, Any]:
    svc = live_push.get_service()
    try:
        return svc.start(
            window_title=payload.window_title,
            audio_device=payload.audio_device,
            fps=payload.fps,
            bitrate_kbps=payload.bitrate_kbps,
            dry_run=payload.dry_run,
        )
    except ValueError as exc:
        # P3-14: 设备名枚举/白名单校验失败 → 400 参数错误, 而不是 500。
        raise HTTPException(status_code=400, detail=str(exc)) from None


@router.post("/stop")
def live_push_stop() -> Dict[str, Any]:
    return live_push.get_service().stop()


@router.post("/oneclick")
def live_push_oneclick(payload: PushStartIn) -> Dict[str, Any]:
    """一键开播：拉起/校正推流窗口并起推（前提是直播伴侣已开播）。"""
    try:
        return live_push.one_click(
            window_title=payload.window_title,
            audio_device=payload.audio_device,
            fps=payload.fps,
            bitrate_kbps=payload.bitrate_kbps,
        )
    except ValueError as exc:
        # P3-14: 同 /start —— 设备名校验失败统一 400。
        raise HTTPException(status_code=400, detail=str(exc)) from None


@router.get("/status")
def live_push_status() -> Dict[str, Any]:
    return live_push.get_service().status()