# -*- coding: utf-8 -*-
"""Agent-Native 多平台母稿编译、Scoped PAT 管理与隔离演示沙箱路由。

本模块仅导出 ``router = APIRouter(tags=["manifest-pat-demo"])``，由宿主统一挂载。
"""
from __future__ import annotations

import os
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from .. import auth as auth_mod
from .. import demo_sandbox as demo_mod
from .. import manifest_compiler as mc_mod
from .. import user_auth as ua_mod

router = APIRouter(tags=["manifest-pat-demo"])


def _require_actor(request: Request) -> tuple[str, bool]:
    u = auth_mod.current_user_var.get()
    if not u and request is not None:
        try:
            u = request.scope.get("state", {}).get("user")
        except Exception:
            u = None
    if not isinstance(u, dict):
        raise HTTPException(status_code=401, detail="请先登录账号")
    role = str(u.get("role") or "").strip().lower()
    uid = str(u.get("id") or "").strip()
    is_admin = role == "admin"
    if not uid and is_admin:
        uid = "admin"
    if not uid and not is_admin:
        raise HTTPException(status_code=401, detail="请先登录账号")
    return uid, is_admin


class ManifestCompileIn(BaseModel):
    title: str = ""
    body: str = ""
    tags: Optional[List[str]] = None
    markdown_brief: str = ""
    platforms: Optional[List[str]] = None
    media_refs: List[str] = Field(default_factory=list)
    cover_ref: str = ""
    schedule_at: str = ""
    publish_type: str = "video"


class CreatePatIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=64)
    scopes: List[str] = Field(..., min_length=1)
    expires_days: Optional[int] = 30


class SeedDemoIn(BaseModel):
    reset: bool = False


@router.post("/api/manifest/compile")
def api_compile_manifest(body: ManifestCompileIn, request: Request) -> Dict[str, Any]:
    """将统一母稿/字段确定性编译为所选平台的合规则发布包。"""
    owner_id, is_admin = _require_actor(request)
    try:
        return mc_mod.compile_multiplatform_manifest(
            owner_id=owner_id,
            title=body.title,
            body=body.body,
            tags=body.tags,
            markdown_brief=body.markdown_brief,
            platforms=body.platforms,
            media_refs=body.media_refs,
            cover_ref=body.cover_ref,
            schedule_at=body.schedule_at,
            publish_type=body.publish_type,
            allow_local_paths=is_admin,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/api/auth/pats")
def api_list_pats(request: Request) -> Dict[str, Any]:
    """查询当前登录用户自己的 Scoped PAT 列表（仅返回元数据，不含明文与哈希）。"""
    owner_id, _is_admin = _require_actor(request)
    return {
        "ok": True,
        "items": ua_mod.list_pats(owner_id),
        "valid_scopes": list(ua_mod.VALID_PAT_SCOPES),
    }


@router.post("/api/auth/pats")
def api_create_pat(body: CreatePatIn, request: Request) -> Dict[str, Any]:
    """为当前登录用户签发新的 Scoped PAT（明文令牌仅在此响应中返回一次）。"""
    owner_id, _is_admin = _require_actor(request)
    try:
        pat = ua_mod.create_pat(
            user_id=owner_id,
            name=body.name,
            scopes=body.scopes,
            expires_days=body.expires_days,
        )
        return {"ok": True, "pat": pat}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.delete("/api/auth/pats/{token_id}")
def api_revoke_pat(token_id: str, request: Request) -> Dict[str, Any]:
    """撤销当前登录用户自己的指定 Scoped PAT。"""
    owner_id, _is_admin = _require_actor(request)
    revoked = ua_mod.revoke_pat(owner_id, token_id)
    if not revoked:
        raise HTTPException(status_code=404, detail="未找到可撤销的 PAT 或该令牌已失效")
    return {"ok": True, "token_id": token_id, "revoked": True}


def _is_demo_mode_enabled() -> bool:
    return os.environ.get("CONSOLE_DEMO_MODE", "").strip().lower() in ("1", "true", "yes", "on")


@router.get("/api/demo/status")
def api_demo_sandbox_status(request: Request) -> Dict[str, Any]:
    """查询隔离演示沙箱当前状态（只读，不创建或污染真实业务库）。"""
    _require_actor(request)
    db_path = demo_mod.resolve_demo_db_path()
    seeded = db_path.exists() and db_path.stat().st_size > 0
    counts: Dict[str, int] = {}
    if seeded:
        import sqlite3
        try:
            conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=2.0)
            try:
                for tbl, key in (
                    ("accounts", "accounts"),
                    ("content_episodes", "episodes"),
                    ("publish_jobs", "publish_jobs"),
                    ("attribution_events", "funnel_records"),
                    ("account_follower_daily", "daily_metrics"),
                ):
                    row = conn.execute(
                        "SELECT name FROM sqlite_master WHERE type='table' AND name=?", (tbl,)
                    ).fetchone()
                    if row:
                        counts[key] = int(conn.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0])
            finally:
                conn.close()
        except Exception:
            counts = {}
    demo_mode = _is_demo_mode_enabled()
    return {
        "ok": True,
        "active": bool(demo_mode and seeded),
        "enabled": bool(demo_mode),
        "demo_mode": bool(demo_mode),
        "seeded": bool(seeded),
        "db_path": str(db_path),
        "counts": counts,
    }


@router.post("/api/demo/seed-sandbox")
def api_seed_demo_sandbox(body: SeedDemoIn, request: Request) -> Dict[str, Any]:
    """在隔离 SQLite 路径播种/重置演示沙箱库（仅管理员或 CONSOLE_DEMO_MODE=1 时允许）。"""
    _owner_id, is_admin = _require_actor(request)
    if not is_admin and not _is_demo_mode_enabled():
        raise HTTPException(status_code=403, detail="仅管理员或开启 CONSOLE_DEMO_MODE=1 时允许操作演示沙箱")
    try:
        return demo_mod.seed_demo_database(reset=body.reset)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
