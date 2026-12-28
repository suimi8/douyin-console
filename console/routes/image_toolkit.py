# -*- coding: utf-8 -*-
"""全平台本地图片批处理工具箱 API 路由（``/api/image_toolkit``）。

与统一媒体素材库 ``media_assets`` 深度集成：
- 严格按登录租户 ``owner_id`` 隔离读写素材
- 预览接口不落盘，实时返回体积预估与压缩比
- 批量处理结果写回统一素材库时自动走 SHA-256 原子去重
"""
from __future__ import annotations

import asyncio
import base64
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from .. import auth as auth_mod
from .. import image_toolkit as it_mod
from .. import media_library as ml_mod

router = APIRouter(prefix="/api/image_toolkit", tags=["image_toolkit"])

MAX_BATCH_ITEMS = 50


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


def _require_owner(request: Request) -> Tuple[str, bool]:
    u = auth_mod.current_user_var.get()
    if not u and request is not None:
        try:
            u = request.scope.get("state", {}).get("user")
        except Exception:
            u = None
    if not isinstance(u, dict):
        raise HTTPException(status_code=401, detail="需要登录后才能使用图片工具箱")
    role = str(u.get("role") or "").strip().lower()
    uid = str(u.get("id") or "").strip()
    is_admin = role == "admin"
    if not uid and is_admin:
        uid = "admin"
    if not uid and not is_admin:
        raise HTTPException(status_code=401, detail="需要登录后才能使用图片工具箱")
    return uid, is_admin


def _decode_b64_image(raw_b64: str) -> bytes:
    s = (raw_b64 or "").strip()
    if not s:
        raise ValueError("图片 Base64 数据为空")
    if s.startswith("data:") and "," in s:
        s = s.split(",", 1)[1]
    try:
        data = base64.b64decode(s, validate=False)
    except Exception:
        raise ValueError("图片 Base64 解码失败")
    if len(data) > ml_mod.MAX_IMAGE_BYTES:
        raise ValueError("图片超过单张体积上限（20 MB）")
    return data


class GradeParams(BaseModel):
    brightness: float = Field(default=1.0, ge=0.2, le=2.5)
    contrast: float = Field(default=1.0, ge=0.2, le=2.5)
    saturation: float = Field(default=1.0, ge=0.0, le=2.5)
    sharpness: float = Field(default=1.0, ge=0.0, le=3.0)
    warmth: float = Field(default=0.0, ge=-1.0, le=1.0)


class WatermarkParams(BaseModel):
    text: str = Field(default="", max_length=120)
    position: str = Field(default="bottom_right")
    mode: str = Field(default="single")
    opacity: float = Field(default=0.35, ge=0.05, le=1.0)
    font_size: int = Field(default=28, ge=10, le=256)
    angle: float = Field(default=-25.0, ge=-180.0, le=180.0)
    color: str = Field(default="#FFFFFF", max_length=16)
    margin: int = Field(default=24, ge=0, le=500)
    tile_gap: int = Field(default=180, ge=24, le=1200)


class CompressParams(BaseModel):
    format: str = Field(default="JPEG")
    quality: int = Field(default=82, ge=1, le=100)
    max_width: int = Field(default=0, ge=0, le=12000)
    target_kb: int = Field(default=0, ge=0, le=50000)


class PreviewRequest(BaseModel):
    asset_id: str = ""
    image_b64: str = ""
    grade: Optional[GradeParams] = None
    watermark: Optional[WatermarkParams] = None
    compress: Optional[CompressParams] = None


class BatchProcessRequest(BaseModel):
    asset_ids: List[str] = Field(default_factory=list)
    grade: Optional[GradeParams] = None
    watermark: Optional[WatermarkParams] = None
    compress: Optional[CompressParams] = None
    save_to_library: bool = True
    title_suffix: str = Field(default="_已处理", max_length=40)
    tags: List[str] = Field(default_factory=list)


def _dump_opt(model: Optional[BaseModel]) -> Optional[Dict[str, Any]]:
    if model is None:
        return None
    return model.model_dump() if hasattr(model, "model_dump") else model.dict()


@router.get("/capabilities")
def image_toolkit_capabilities(request: Request) -> Dict[str, Any]:
    _require_owner(request)
    return {"ok": True, **it_mod.get_capabilities()}


@router.post("/preview")
async def image_toolkit_preview(body: PreviewRequest, request: Request) -> Dict[str, Any]:
    owner_id, _ = _require_owner(request)
    if not it_mod.HAS_PILLOW:
        raise HTTPException(status_code=503, detail="服务器未安装 Pillow，无法执行图片处理")

    raw_bytes: bytes
    aid = (body.asset_id or "").strip()
    if aid:
        try:
            meta, fp = ml_mod.resolve_asset_path(owner_id, aid)
        except (ValueError, FileNotFoundError) as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        if str(meta.get("kind") or "") != "image":
            raise HTTPException(status_code=400, detail="仅支持对图片素材进行预览处理")
        raw_bytes = await asyncio.to_thread(fp.read_bytes)
    elif (body.image_b64 or "").strip():
        try:
            raw_bytes = _decode_b64_image(body.image_b64)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
    else:
        raise HTTPException(status_code=400, detail="请提供 asset_id 或 image_b64")

    try:
        res = await asyncio.to_thread(
            it_mod.process_pipeline,
            raw_bytes,
            grade=_dump_opt(body.grade),
            watermark=_dump_opt(body.watermark),
            compress=_dump_opt(body.compress),
        )
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"图片处理失败: {exc}")

    b64_str = base64.b64encode(res["bytes"]).decode("ascii")
    return {
        "ok": True,
        "preview_b64": f"data:{res['mime']};base64,{b64_str}",
        "format": res["format"],
        "mime": res["mime"],
        "width": res["width"],
        "height": res["height"],
        "orig_bytes": res["orig_bytes"],
        "out_bytes": res["out_bytes"],
        "ratio": res["ratio"],
        "quality_used": res["quality_used"],
    }


@router.post("/batch_process")
async def image_toolkit_batch_process(body: BatchProcessRequest, request: Request) -> Dict[str, Any]:
    owner_id, _ = _require_owner(request)
    if not it_mod.HAS_PILLOW:
        raise HTTPException(status_code=503, detail="服务器未安装 Pillow，无法执行批量图片处理")

    ids = [str(x).strip() for x in (body.asset_ids or []) if str(x).strip()]
    if not ids:
        raise HTTPException(status_code=400, detail="请至少选择一个图片素材")
    if len(ids) > MAX_BATCH_ITEMS:
        raise HTTPException(status_code=400, detail=f"单次批量处理最多支持 {MAX_BATCH_ITEMS} 张图片")

    grade_d = _dump_opt(body.grade)
    wm_d = _dump_opt(body.watermark)
    comp_d = _dump_opt(body.compress)
    extra_tags = [str(x).strip().lstrip("#") for x in (body.tags or []) if str(x).strip()][:10]

    results: List[Dict[str, Any]] = []
    succeeded = 0
    failed = 0

    for aid in ids:
        try:
            meta, fp = ml_mod.resolve_asset_path(owner_id, aid)
            if str(meta.get("kind") or "") != "image":
                raise ValueError("仅支持处理图片类型素材")
            raw_bytes = await asyncio.to_thread(fp.read_bytes)
            proc = await asyncio.to_thread(
                it_mod.process_pipeline,
                raw_bytes,
                grade=grade_d,
                watermark=wm_d,
                compress=comp_d,
            )
            item_out: Dict[str, Any] = {
                "ok": True,
                "source_asset_id": aid,
                "format": proc["format"],
                "width": proc["width"],
                "height": proc["height"],
                "orig_bytes": proc["orig_bytes"],
                "out_bytes": proc["out_bytes"],
                "ratio": proc["ratio"],
                "quality_used": proc["quality_used"],
            }
            if body.save_to_library:
                orig_title = str(meta.get("title") or Path(fp.name).stem).strip()
                suffix = (body.title_suffix or "").strip()
                new_title = f"{orig_title}{suffix}"[:80] if suffix else orig_title[:80]
                merged_tags = list(dict.fromkeys(["image_toolkit", *extra_tags]))
                saved = await ml_mod.save_media_asset(
                    owner_id,
                    proc["bytes"],
                    filename=f"{new_title}{proc['ext']}",
                    title=new_title,
                    tags=merged_tags,
                    source="image_toolkit",
                    source_platform="global",
                    meta={
                        "category": "manual",
                        "source_asset_id": aid,
                        "format": proc["format"],
                        "ratio": proc["ratio"],
                        "quality_used": proc["quality_used"],
                    },
                )
                saved = ml_mod.attach_signed_urls(saved, owner_id)
                item_out["saved_asset"] = saved
                item_out["deduplicated"] = bool(saved.get("deduplicated"))
            else:
                b64_str = base64.b64encode(proc["bytes"]).decode("ascii")
                item_out["preview_b64"] = f"data:{proc['mime']};base64,{b64_str}"
            results.append(item_out)
            succeeded += 1
        except Exception as exc:
            failed += 1
            results.append({
                "ok": False,
                "source_asset_id": aid,
                "error": str(exc),
            })

    lvl = "success" if failed == 0 else ("warn" if succeeded > 0 else "error")
    _notify(
        owner_id,
        lvl,
        "media_assets",
        f"图片批处理完成（成功 {succeeded}/{len(ids)}）",
        f"共处理 {len(ids)} 张图片：成功 {succeeded} 张，失败 {failed} 张"
        + ("，结果已写入素材库" if body.save_to_library else ""),
        payload={"total": len(ids), "succeeded": succeeded, "failed": failed, "save_to_library": bool(body.save_to_library)},
    )

    return {
        "ok": True,
        "total": len(ids),
        "succeeded": succeeded,
        "failed": failed,
        "results": results,
    }
