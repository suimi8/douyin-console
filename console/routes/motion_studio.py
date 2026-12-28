# -*- coding: utf-8 -*-
"""Leo-Style 动效科普短视频工厂 API 路由（``/api/auto_edit/motion``，按 owner_id 严格隔离）。"""
from __future__ import annotations

import asyncio
import shutil
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from .. import auth as auth_mod
from .. import media_library as ml_mod
from .. import store as store_mod
from ..auto_edit import motion_studio as ms_mod
from ..auto_edit.audio_master import swap_bgm_fast
from ..db_paths import console_db_path

router = APIRouter(prefix="/api/auto_edit/motion", tags=["auto_edit_motion"])

_JOBS: Dict[str, Dict[str, Any]] = {}


def _notify(owner_id: str, level: str, category: str, title: str, message: str, payload: Optional[Dict[str, Any]] = None, dedup_key: str = "") -> None:
    try:
        from console import notify_hub
        fn = getattr(notify_hub, "safe_emit", None)
        if fn:
            fn(owner_id or "", level, category, title, message, payload=payload, dedup_key=dedup_key)
        else:
            notify_hub.emit_notification(owner_id or "", level, category, title, message, payload=payload, dispatch_webhooks=False)
    except Exception:
        pass


def _require_owner(request: Request) -> str:
    u = auth_mod.current_user_var.get()
    if isinstance(u, dict) and u.get("id"):
        return str(u["id"])
    return "admin"


def _motion_root(owner_id: str) -> Path:
    safe_uid = "".join(c for c in str(owner_id) if c.isalnum() or c in ("_", "-")) or "admin"
    return console_db_path().parent / "motion_studio" / safe_uid


class MotionScriptPayload(BaseModel):
    topic: str = Field(..., min_length=1, max_length=160)
    context_text: str = Field(default="", max_length=2000)
    platform: str = Field(default="douyin")
    theme: str = Field(default="dark_yellow")


class MotionRenderPayload(BaseModel):
    script: Dict[str, Any]
    voice: str = Field(default="zh-CN-YunxiNeural")
    rate: str = Field(default="+18%")
    bgm_asset_id: str = Field(default="")
    bgm_volume: float = Field(default=0.22, ge=0.02, le=0.8)


class MotionSwapBgmPayload(BaseModel):
    job_id: str
    bgm_asset_id: str = Field(default="")
    bgm_volume: float = Field(default=0.22, ge=0.02, le=0.8)


@router.get("/templates")
async def list_motion_templates(request: Request) -> Dict[str, Any]:
    owner_id = _require_owner(request)
    st = store_mod.get_store()
    audio_rows = st.media_assets_list(owner_id, kind="audio", limit=40)
    bgms = [
        {"asset_id": str(r.get("id") or ""), "title": str(r.get("title") or r.get("file_name") or "音频素材")}
        for r in (audio_rows or [])
    ]
    return {
        "ok": True,
        "themes": list(ms_mod.MOTION_THEMES.values()),
        "scene_templates": ms_mod.SCENE_TEMPLATES,
        "voices": ms_mod.VOICE_PRESETS,
        "bgms": bgms,
    }


@router.post("/script")
async def create_motion_script(payload: MotionScriptPayload, request: Request) -> Dict[str, Any]:
    owner_id = _require_owner(request)
    script = await ms_mod.generate_motion_script(
        payload.topic,
        platform=payload.platform,
        theme=payload.theme,
        context_text=payload.context_text,
        owner_id=owner_id,
    )
    return {"ok": True, "script": script}


def _public_job(job: Dict[str, Any], owner_id: str) -> Dict[str, Any]:
    out = {k: v for k, v in job.items() if not k.startswith("_")}
    st = store_mod.get_store()
    for field_id, url_key in (("output_asset_id", "output_signed_url"), ("cover_asset_id", "cover_signed_url")):
        aid = str(out.get(field_id) or "").strip()
        if aid:
            row = st.media_asset_get(owner_id, aid)
            if row:
                out[url_key] = str(ml_mod.attach_signed_urls(dict(row), owner_id).get("signed_url") or "")
    return out


async def _run_render_job(job_id: str, owner_id: str, payload: MotionRenderPayload) -> None:
    job = _JOBS[job_id]
    work_dir = _motion_root(owner_id) / job_id
    bgm_path: Optional[Path] = None
    if payload.bgm_asset_id:
        try:
            _row, bgm_path = ml_mod.resolve_asset_path(owner_id, payload.bgm_asset_id)
        except Exception:
            bgm_path = None

    def _on_prog(pct: float, stage: str, msg: str) -> None:
        job["progress"] = round(max(0.0, min(1.0, float(pct))), 3)
        job["stage"] = stage
        job["message"] = msg
        job["updated_at"] = time.time()

    try:
        job["status"] = "running"
        res = await ms_mod.render_motion_episode(
            payload.script, work_dir,
            voice=payload.voice, rate=payload.rate,
            bgm_path=bgm_path, bgm_volume=payload.bgm_volume,
            progress_cb=_on_prog,
        )
        title = str(res.get("publish_title") or payload.script.get("title") or "动效科普成片")[:60]
        final_copy = work_dir / f"import_{uuid.uuid4().hex[:6]}.mp4"
        shutil.copy2(res["final_path"], final_copy)
        vid_asset = await ml_mod.save_media_asset_from_file(
            owner_id, final_copy, filename=f"{res['slug']}_final.mp4",
            title=title, tags=list(res.get("hashtags") or [])[:6],
            source="ai_motion", source_platform=str(payload.script.get("platform") or "douyin"),
        )
        cover_copy = work_dir / f"import_{uuid.uuid4().hex[:6]}.jpg"
        shutil.copy2(res["cover_path"], cover_copy)
        cov_asset = await ml_mod.save_media_asset_from_file(
            owner_id, cover_copy, filename=f"{res['slug']}_cover.jpg",
            title=f"{title} 封面", tags=["动效封面"],
            source="ai_motion", source_platform=str(payload.script.get("platform") or "douyin"),
        )
        job.update({
            "status": "done", "stage": "done", "progress": 1.0, "message": "成片与 9:16 封面已入库素材库",
            "output_asset_id": str(vid_asset.get("id") or ""), "cover_asset_id": str(cov_asset.get("id") or ""),
            "duration_s": res["duration_s"], "audio_mode": res["audio_mode"], "elapsed_s": res["elapsed_s"],
            "publish_title": res["publish_title"], "publish_desc": res["publish_desc"], "hashtags": res["hashtags"],
            "can_swap_bgm": Path(res["dry_path"]).is_file(), "_dry_path": res["dry_path"], "_work_dir": str(work_dir),
            "updated_at": time.time(),
        })
        _notify(
            owner_id,
            "success",
            "auto_edit",
            f"动效科普视频渲染完成：{title[:30]}",
            f"任务 {job_id} 渲染完成（时长 {res['duration_s']}s），成片与封面已自动入库素材库",
            payload={"job_id": job_id, "title": title, "platform": job.get("platform", ""), "output_asset_id": job["output_asset_id"], "cover_asset_id": job["cover_asset_id"], "duration_s": res["duration_s"]},
            dedup_key=f"motion:done:{job_id}",
        )
    except Exception as exc:
        job.update({"status": "error", "stage": "error", "error": str(exc)[:300], "message": str(exc)[:200], "updated_at": time.time()})
        _notify(
            owner_id,
            "error",
            "auto_edit",
            f"动效科普视频渲染失败：{str(job.get('title') or job_id)[:30]}",
            str(exc)[:200],
            payload={"job_id": job_id, "error": str(exc)[:300]},
            dedup_key=f"motion:err:{job_id}",
        )


@router.post("/render")
async def start_motion_render(payload: MotionRenderPayload, request: Request) -> Dict[str, Any]:
    owner_id = _require_owner(request)
    job_id = f"mjob_{uuid.uuid4().hex[:12]}"
    now = time.time()
    _JOBS[job_id] = {
        "id": job_id, "owner_id": owner_id, "status": "queued", "stage": "queued",
        "progress": 0.0, "message": "已加入动效渲染队列", "error": "",
        "title": str(payload.script.get("title") or "动效科普视频"),
        "platform": str(payload.script.get("platform") or "douyin"),
        "output_asset_id": "", "cover_asset_id": "", "can_swap_bgm": False,
        "created_at": now, "updated_at": now,
    }
    asyncio.create_task(_run_render_job(job_id, owner_id, payload))
    return {"ok": True, "job_id": job_id, "job": _public_job(_JOBS[job_id], owner_id)}


@router.get("/jobs")
async def list_motion_jobs(request: Request, limit: int = 20) -> Dict[str, Any]:
    owner_id = _require_owner(request)
    rows = [j for j in _JOBS.values() if j.get("owner_id") == owner_id]
    rows.sort(key=lambda x: float(x.get("created_at") or 0.0), reverse=True)
    return {"ok": True, "jobs": [_public_job(j, owner_id) for j in rows[: max(1, min(limit, 50))]]}


@router.get("/jobs/{job_id}")
async def get_motion_job(job_id: str, request: Request) -> Dict[str, Any]:
    owner_id = _require_owner(request)
    job = _JOBS.get(job_id)
    if not job or job.get("owner_id") != owner_id:
        raise HTTPException(status_code=404, detail="动效渲染任务不存在")
    return {"ok": True, "job": _public_job(job, owner_id)}


@router.post("/swap_bgm")
async def swap_motion_bgm(payload: MotionSwapBgmPayload, request: Request) -> Dict[str, Any]:
    owner_id = _require_owner(request)
    job = _JOBS.get(payload.job_id)
    if not job or job.get("owner_id") != owner_id:
        raise HTTPException(status_code=404, detail="动效渲染任务不存在")
    dry_path = Path(str(job.get("_dry_path") or ""))
    if not dry_path.is_file():
        raise HTTPException(status_code=400, detail="干声母版不存在，无法无损换 BGM")
    bgm_path: Optional[Path] = None
    if payload.bgm_asset_id:
        _row, bgm_path = ml_mod.resolve_asset_path(owner_id, payload.bgm_asset_id)
    work_dir = Path(str(job.get("_work_dir") or dry_path.parent))
    swapped = work_dir / f"swap_{uuid.uuid4().hex[:6]}.mp4"
    res = await asyncio.to_thread(swap_bgm_fast, dry_path, bgm_path, swapped, bgm_volume=payload.bgm_volume)
    if not res.get("ok") or not swapped.is_file():
        raise HTTPException(status_code=500, detail=f"换 BGM 失败: {res.get('error')}")
    asset = await ml_mod.save_media_asset_from_file(
        owner_id, swapped, filename=f"{job['id']}_bgm.mp4",
        title=f"{job.get('title') or '动效成片'}（换BGM）",
        tags=list(job.get("hashtags") or [])[:6],
        source="ai_motion", source_platform=str(job.get("platform") or "douyin"),
    )
    job["output_asset_id"] = str(asset.get("id") or "")
    job["audio_mode"] = res.get("mode", "")
    job["updated_at"] = time.time()
    return {"ok": True, "job": _public_job(job, owner_id)}
