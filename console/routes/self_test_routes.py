# -*- coding: utf-8 -*-
"""系统一键全栈自检 API 路由（``/api/system/self_test``）。"""
from __future__ import annotations

import asyncio
from typing import Any, Dict

from fastapi import APIRouter, HTTPException, Request

from .. import auth as auth_mod
from .. import self_test as self_test_mod

router = APIRouter(prefix="/api/system", tags=["system_self_test"])


def _require_authenticated(request: Request) -> Dict[str, Any]:
    u = auth_mod.current_user_var.get()
    if not u and request is not None:
        try:
            u = request.scope.get("state", {}).get("user")
        except Exception:
            u = None
    if not isinstance(u, dict) or not (u.get("id") or str(u.get("role") or "").lower() == "admin"):
        raise HTTPException(status_code=401, detail="需要登录后才能执行系统自检")
    return u


@router.get("/self_test")
async def get_system_self_test(request: Request) -> Dict[str, Any]:
    """执行全栈健康自检并返回每项检查状态、修复建议及 ASR/5 泳道实时指标。"""
    u = _require_authenticated(request)
    owner_id = str(u.get("id") or u.get("username") or "").strip()
    return await asyncio.to_thread(self_test_mod.run_self_test, owner_id=owner_id)
