# -*- coding: utf-8 -*-
"""全平台统一媒体素材库 API 路由（``/api/media_assets``）。

覆盖：
- 列表/搜索/统计（图片 + 视频，严格按 ``owner_id`` 多租户隔离）
- JSON Base64 上传（图片与小片段）与 Multipart 流式大文件上传（支持最高 200MB 视频）
- 一键从 Muse 反代（文生图/文生视频结果）永久归档至统一素材库
- 重命名/标签编辑、删除、支持 HTTP Range 206 的鉴权文件流（流畅播放视频）
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import re
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field

from .. import auth as auth_mod
from .. import media_library as ml_mod
from .. import muse_creator as muse_cr
from .. import store as store_mod
from ..ai_proxy_manager import get_ai_proxy_manager

router = APIRouter(prefix="/api/media_assets", tags=["media_assets"])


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

_MUSE_MEDIA_NAME_RE = re.compile(r"^(?:/api/ai_proxies/muse/v1/media/|/v1/media/)?([A-Za-z0-9._-]{1,128})$")
_RANGE_RE = re.compile(r"^bytes=(\d*)-(\d*)$")
_MAX_RANGE_BYTES = 4 * 1024 * 1024  # 4 MB per HTTP Range slice


def _resolve_media_owner(request: Request, asset_id: str) -> str:
    """媒体文件/封面鉴权：支持正常登录态，或带有效短期 HMAC 签名的 ``?uid=&exp=&sig=`` 直连参数。"""
    qp = request.query_params
    q_uid = (qp.get("uid") or "").strip()
    q_exp = (qp.get("exp") or "").strip()
    q_sig = (qp.get("sig") or "").strip()
    if q_uid and q_exp and q_sig:
        try:
            exp_i = int(q_exp)
        except ValueError:
            exp_i = 0
        if ml_mod.verify_media_access(q_uid, asset_id, exp_i, q_sig):
            return q_uid
    owner_id, _ = _require_owner(request)
    return owner_id


def _require_owner(request: Request) -> Tuple[str, bool]:
    u = auth_mod.current_user_var.get()
    if not u and request is not None:
        try:
            u = request.scope.get("state", {}).get("user")
        except Exception:
            u = None
    if not isinstance(u, dict):
        raise HTTPException(status_code=401, detail="需要登录后才能访问素材库")
    role = str(u.get("role") or "").strip().lower()
    uid = str(u.get("id") or "").strip()
    is_admin = role == "admin"
    if not uid and is_admin:
        uid = "admin"
    if not uid and not is_admin:
        raise HTTPException(status_code=401, detail="需要登录后才能访问素材库")
    return uid, is_admin


def _decode_b64(raw_b64: str) -> bytes:
    s = (raw_b64 or "").strip()
    if not s:
        raise ValueError("文件内容为空")
    if s.startswith("data:") and "," in s:
        s = s.split(",", 1)[1]
    try:
        return base64.b64decode(s, validate=False)
    except Exception:
        raise ValueError("Base64 文件解码失败")


class AssetUploadItem(BaseModel):
    filename: str = ""
    data_b64: str = ""
    title: str = ""
    tags: List[str] = Field(default_factory=list)
    source: str = "manual"
    source_platform: str = "global"
    prompt: str = ""


class AssetUploadRequest(BaseModel):
    filename: str = ""
    data_b64: str = ""
    title: str = ""
    tags: List[str] = Field(default_factory=list)
    source: str = "manual"
    source_platform: str = "global"
    prompt: str = ""
    files: List[AssetUploadItem] = Field(default_factory=list)


class AssetUpdateRequest(BaseModel):
    title: Optional[str] = None
    tags: Optional[List[str]] = None


class CheckHashRequest(BaseModel):
    sha256: str = ""
    hashes: List[str] = Field(default_factory=list)


class ImportFromMuseRequest(BaseModel):
    media_url: str = ""
    b64_json: str = ""
    kind: str = ""
    title: str = ""
    prompt: str = ""
    tags: List[str] = Field(default_factory=list)


class MuseOneClickImageTextRequest(BaseModel):
    platform: str = "xiaohongshu"  # xiaohongshu | douyin
    topic: str = Field(..., min_length=1, max_length=200)
    style: str = ""
    extra: str = ""
    image_count: int = Field(default=3, ge=1, le=6)
    image_size: str = "3:4"
    ref_asset_id: str = ""
    word_count: int = Field(default=300, ge=50, le=2000)
    audience: str = ""
    emoji_level: str = "medium"


class MuseOneClickVideoRequest(BaseModel):
    platform: str = "douyin"  # douyin | xiaohongshu
    topic: str = Field(..., min_length=1, max_length=200)
    style: str = ""
    extra: str = ""
    video_size: str = "9:16"
    duration: Optional[int] = Field(default=None, ge=1)
    generate_cover: bool = True
    cover_size: str = "3:4"


@router.get("")
def media_assets_list(
    request: Request,
    kind: str = "",
    source: str = "",
    category: str = "",
    platform: str = "",
    q: str = "",
    limit: int = 80,
    offset: int = 0,
) -> Dict[str, Any]:
    owner_id, _ = _require_owner(request)
    st = store_mod.get_store()
    items = st.media_assets_list(
        owner_id,
        kind=kind,
        source=source,
        category=category,
        platform=platform,
        q=q,
        limit=limit,
        offset=offset,
    )
    items = [ml_mod.attach_signed_urls(it, owner_id) for it in items]
    stats = st.media_assets_stats(owner_id)
    return {"ok": True, "items": items, "total": len(items), "stats": stats}


@router.get("/stats")
def media_assets_stats(request: Request) -> Dict[str, Any]:
    owner_id, _ = _require_owner(request)
    return {"ok": True, **store_mod.get_store().media_assets_stats(owner_id)}


@router.post("/check_hash")
async def media_assets_check_hash(body: CheckHashRequest, request: Request) -> Dict[str, Any]:
    """上传前 SHA-256 秒传查重预检（严格按登录租户隔离，已存在素材零流量直接复用）。"""
    owner_id, _ = _require_owner(request)
    hashes: List[str] = list(body.hashes or [])
    if body.sha256.strip():
        hashes.append(body.sha256.strip())
    if len(hashes) > 100:
        raise HTTPException(status_code=400, detail="单次最多查重 100 个哈希")
    existing = await ml_mod.check_existing_hashes(owner_id, hashes)
    existing = {k: ml_mod.attach_signed_urls(v, owner_id) for k, v in existing.items()}
    return {"ok": True, "existing": existing, "matched_count": len(existing)}


@router.post("/upload")
async def media_assets_upload(body: AssetUploadRequest, request: Request) -> Dict[str, Any]:
    """JSON Base64 上传图片或小视频至当前用户的统一素材库（内置 SHA-256 去重）。"""
    owner_id, _ = _require_owner(request)
    batch: List[AssetUploadItem] = list(body.files or [])
    if not batch and body.data_b64:
        batch = [
            AssetUploadItem(
                filename=body.filename,
                data_b64=body.data_b64,
                title=body.title,
                tags=body.tags,
                source=body.source,
                source_platform=body.source_platform,
                prompt=body.prompt,
            )
        ]
    if not batch:
        raise HTTPException(status_code=400, detail="请选择至少一个文件")
    if len(batch) > 20:
        raise HTTPException(status_code=400, detail="单次最多上传 20 个文件")

    saved: List[Dict[str, Any]] = []
    for item in batch:
        try:
            raw = _decode_b64(item.data_b64)
            meta = await ml_mod.save_media_asset(
                owner_id,
                raw,
                item.filename,
                title=item.title,
                tags=item.tags,
                source=item.source or "manual",
                source_platform=item.source_platform or "global",
                prompt=item.prompt,
            )
        except ValueError as exc:
            _notify(
                owner_id,
                "error",
                "media_assets",
                "素材上传失败",
                str(exc)[:200],
                payload={"filename": item.filename, "error": str(exc)[:300]},
            )
            raise HTTPException(status_code=400, detail=str(exc))
        saved.append(ml_mod.attach_signed_urls(meta, owner_id))
    dedup_cnt = sum(1 for x in saved if x.get("deduplicated"))
    if len(saved) > 1:
        _notify(
            owner_id,
            "success",
            "media_assets",
            f"批量素材上传完成（共 {len(saved)} 项）",
            f"成功入库 {len(saved)} 项素材（其中去重复用 {dedup_cnt} 项）",
            payload={"total": len(saved), "deduplicated_count": dedup_cnt},
        )
    return {
        "ok": True,
        "items": saved,
        "item": saved[0],
        "deduplicated": bool(saved[0].get("deduplicated")),
        "deduplicated_count": dedup_cnt,
    }


@router.post("/upload_raw")
async def media_assets_upload_raw(
    request: Request,
    file: UploadFile = File(...),
    title: str = Form(default=""),
    tags: str = Form(default=""),
    source: str = Form(default="manual"),
    source_platform: str = Form(default="global"),
    prompt: str = Form(default=""),
) -> Dict[str, Any]:
    """Multipart 二进制分块直传（支持最大 200MB 视频与高清图片，流式算 SHA-256 去重入库）。"""
    owner_id, _ = _require_owner(request)
    owner_dir = ml_mod.safe_owner_dir(owner_id)
    hasher = hashlib.sha256()
    max_total = ml_mod.MAX_VIDEO_BYTES
    total_size = 0
    tmp_path: Optional[Path] = None
    tmp_fp = None
    try:
        tmp_fp = tempfile.NamedTemporaryFile(
            dir=str(owner_dir),
            prefix=".upload_",
            suffix=".tmp",
            delete=False,
        )
        tmp_path = Path(tmp_fp.name)
        while True:
            chunk = await file.read(1024 * 1024)
            if not chunk:
                break
            total_size += len(chunk)
            if total_size > max_total:
                msg = f"文件大小超过上限（最大 {max_total // (1024 * 1024)} MB）"
                _notify(owner_id, "error", "media_assets", "大文件素材上传失败", msg, payload={"filename": file.filename or "", "size_bytes": total_size})
                raise HTTPException(
                    status_code=413,
                    detail=msg,
                )
            hasher.update(chunk)
            await asyncio.to_thread(tmp_fp.write, chunk)
        await asyncio.to_thread(tmp_fp.flush)
        tmp_fp.close()
        tmp_fp = None

        if total_size <= 0:
            raise HTTPException(status_code=400, detail="上传文件为空")

        digest = hasher.hexdigest()
        tag_list = [x.strip().lstrip("#") for x in re.split(r"[,，\s]+", tags or "") if x.strip()]
        try:
            meta = await ml_mod.save_media_asset_from_file(
                owner_id,
                tmp_path,
                file.filename or "upload.bin",
                sha256=digest,
                size_bytes=total_size,
                title=title,
                tags=tag_list,
                source=source or "manual",
                source_platform=source_platform or "global",
                prompt=prompt,
            )
        except ValueError as exc:
            _notify(
                owner_id,
                "error",
                "media_assets",
                "大文件素材上传失败",
                str(exc)[:200],
                payload={"filename": file.filename or "", "error": str(exc)[:300]},
            )
            raise HTTPException(status_code=400, detail=str(exc))
        meta = ml_mod.attach_signed_urls(meta, owner_id)
        return {
            "ok": True,
            "item": meta,
            "items": [meta],
            "deduplicated": bool(meta.get("deduplicated")),
        }
    finally:
        if tmp_fp is not None:
            try:
                tmp_fp.close()
            except Exception:
                pass
        if tmp_path is not None:
            try:
                if tmp_path.exists():
                    tmp_path.unlink()
            except OSError:
                pass
        try:
            await file.close()
        except Exception:
            pass


@router.post("/import_from_muse")
async def media_assets_import_from_muse(
    body: ImportFromMuseRequest, request: Request
) -> Dict[str, Any]:
    """将 Muse 反代生成的图片或视频永久存入当前用户的统一媒体素材库。"""
    owner_id, _ = _require_owner(request)
    raw: Optional[bytes] = None
    fname = "muse_asset.png"

    if body.b64_json.strip():
        try:
            raw = _decode_b64(body.b64_json)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
    elif body.media_url.strip():
        m = _MUSE_MEDIA_NAME_RE.match(body.media_url.strip())
        if not m:
            raise HTTPException(status_code=400, detail="无效的 Muse 媒体地址")
        safe_name = m.group(1)
        if ".." in safe_name or "/" in safe_name or "\\" in safe_name:
            raise HTTPException(status_code=400, detail="非法的 Muse 媒体文件名")
        fname = safe_name
        # 优先直接读本机 Muse data/media 目录（零网络延迟，且即使 Muse 已停止也可归档）；
        # 若不在磁盘则回退经 Muse Sidecar 拉取。
        muse_sc = get_ai_proxy_manager().muse
        local_dir = (muse_sc.data_dir / "media").resolve()
        local_fp = (local_dir / safe_name).resolve()
        if local_dir in local_fp.parents and local_fp.is_file():
            raw = await asyncio.to_thread(local_fp.read_bytes)
        else:
            code, _hdrs, content = await muse_sc.request(
                "GET", f"/v1/media/{safe_name}", timeout=60.0, auto_start=False
            )
            if code != 200 or not content:
                raise HTTPException(status_code=404, detail="Muse 媒体文件不存在或已过期清理")
            raw = content
    else:
        raise HTTPException(status_code=400, detail="请提供 media_url 或 b64_json")

    try:
        kind, _mime, _ext = ml_mod.detect_media_kind_mime_ext(raw, fname)
        src_tag = "muse_video" if kind == "video" else "muse_image"
        auto_title = body.title.strip() or (body.prompt.strip()[:40] if body.prompt.strip() else f"Muse {'视频' if kind == 'video' else '图片'}")
        tags = list(body.tags or [])
        if "Muse" not in tags:
            tags.append("Muse")
        meta = await ml_mod.save_media_asset(
            owner_id,
            raw,
            fname,
            title=auto_title,
            tags=tags,
            source=src_tag,
            source_platform="muse",
            prompt=body.prompt.strip(),
            meta={"origin_media_url": body.media_url.strip()},
        )
    except ValueError as exc:
        _notify(owner_id, "error", "media_assets", "Muse 素材归档失败", str(exc)[:200], payload={"media_url": body.media_url.strip(), "error": str(exc)[:300]})
        raise HTTPException(status_code=400, detail=str(exc))
    _notify(
        owner_id,
        "success",
        "media_assets",
        f"Muse 素材归档完成：{auto_title[:30]}",
        f"已将 Muse {kind} 素材永久存入统一素材库",
        payload={"asset_id": str(meta.get("id") or ""), "kind": kind, "source": src_tag},
        dedup_key=f"media:muse_import:{meta.get('id', '')}",
    )
    return {"ok": True, "item": ml_mod.attach_signed_urls(meta, owner_id)}


@router.get("/muse/readiness")
def media_assets_muse_readiness(request: Request) -> Dict[str, Any]:
    """探测 Muse 反代就绪状态（账号数、运行态、驱动模式），绝不自动拉起空反代。"""
    _require_owner(request)
    return muse_cr.get_muse_readiness()


@router.post("/muse/generate_image_text")
async def media_assets_muse_generate_image_text(
    body: MuseOneClickImageTextRequest, request: Request
) -> Dict[str, Any]:
    """使用 Muse 一键生成完整图文包（标题 + 正文 + 话题 + 多张 Muse AI 配图并永久存入素材库）。"""
    owner_id, _ = _require_owner(request)
    try:
        return await muse_cr.muse_generate_image_text_bundle(
            owner_id,
            platform=body.platform,
            topic=body.topic,
            style=body.style,
            extra=body.extra,
            image_count=body.image_count,
            image_size=body.image_size,
            ref_asset_id=body.ref_asset_id,
            word_count=body.word_count,
            audience=body.audience,
            emoji_level=body.emoji_level,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc))


@router.post("/muse/generate_video")
async def media_assets_muse_generate_video(
    body: MuseOneClickVideoRequest, request: Request
) -> Dict[str, Any]:
    """使用 Muse 一键生成完整视频包（标题 + 正文 + 话题 + 异步视频任务 + 可选匹配封面入库）。"""
    owner_id, _ = _require_owner(request)
    try:
        return await muse_cr.muse_start_video_bundle(
            owner_id,
            platform=body.platform,
            topic=body.topic,
            style=body.style,
            extra=body.extra,
            video_size=body.video_size,
            duration=body.duration,
            generate_cover=body.generate_cover,
            cover_size=body.cover_size,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc))


@router.get("/muse/video_job/{task_id}")
async def media_assets_muse_video_job(task_id: str, request: Request) -> Dict[str, Any]:
    """轮询 Muse 一键视频任务进度，渲染完成后自动幂等归档 MP4 至当前租户素材库。"""
    owner_id, is_admin = _require_owner(request)
    try:
        return await muse_cr.muse_poll_video_job(owner_id, task_id, is_admin=is_admin)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc))
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc))


@router.post("/muse/video_job/{task_id}/cancel")
async def media_assets_muse_video_job_cancel(task_id: str, request: Request) -> Dict[str, Any]:
    """手动取消进行中的 Muse 一键视频任务。"""
    owner_id, is_admin = _require_owner(request)
    try:
        return await muse_cr.muse_cancel_video_job(owner_id, task_id, is_admin=is_admin)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc))


@router.patch("/{asset_id}")
async def media_asset_update(
    asset_id: str, body: AssetUpdateRequest, request: Request
) -> Dict[str, Any]:
    owner_id, _ = _require_owner(request)
    updated = await store_mod.get_store().media_asset_update(
        owner_id, asset_id, title=body.title, tags=body.tags
    )
    if not updated:
        raise HTTPException(status_code=404, detail="素材不存在或无权操作")
    return {"ok": True, "item": ml_mod.attach_signed_urls(updated, owner_id)}


@router.delete("/{asset_id}")
async def media_asset_delete(asset_id: str, request: Request) -> Dict[str, Any]:
    owner_id, _ = _require_owner(request)
    try:
        ok = await ml_mod.delete_media_asset(owner_id, asset_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if not ok:
        raise HTTPException(status_code=404, detail="素材不存在或无权操作")
    return {"ok": True, "id": asset_id}


@router.get("/{asset_id}/poster")
async def media_asset_poster(asset_id: str, request: Request) -> Response:
    """租户隔离的视频首帧封面（支持登录态或短期 HMAC 签名直连，自动缓存为 JPEG）。"""
    owner_id = _resolve_media_owner(request, asset_id)
    try:
        poster_fp = await ml_mod.ensure_video_poster(owner_id, asset_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="素材不存在或无权访问")
    if poster_fp is None or not poster_fp.is_file():
        raise HTTPException(status_code=404, detail="视频封面不可用")
    return FileResponse(
        path=str(poster_fp),
        media_type="image/jpeg",
        headers={
            "Cache-Control": "private, max-age=86400",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get("/{asset_id}/file")
async def media_asset_serve(asset_id: str, request: Request) -> Response:
    """租户隔离的媒体文件读取（支持 HTTP Range 206 与短期 HMAC 签名播放，单次分片上限 4MB）。"""
    owner_id = _resolve_media_owner(request, asset_id)
    try:
        meta, fp = ml_mod.resolve_asset_path(owner_id, asset_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="素材不存在或无权访问")

    size = fp.stat().st_size
    mime = str(meta.get("mime") or "application/octet-stream")
    range_hdr = (request.headers.get("range") or "").strip()

    if range_hdr:
        m = _RANGE_RE.match(range_hdr)
        if m:
            s_str, e_str = m.groups()
            if not s_str and e_str:
                suffix = min(int(e_str), size, _MAX_RANGE_BYTES)
                if suffix <= 0 or size <= 0:
                    return Response(status_code=416, headers={"Content-Range": f"bytes */{size}"})
                start = max(0, size - suffix)
                end = size - 1
            else:
                start = int(s_str) if s_str else 0
                end = int(e_str) if e_str else min(size - 1, start + 2 * 1024 * 1024 - 1)
                if start >= size or start < 0 or end < start:
                    return Response(status_code=416, headers={"Content-Range": f"bytes */{size}"})
                end = min(end, size - 1, start + _MAX_RANGE_BYTES - 1)
            length = end - start + 1

            def _read_slice() -> bytes:
                with open(fp, "rb") as f:
                    f.seek(start)
                    return f.read(length)

            chunk = await asyncio.to_thread(_read_slice)
            return Response(
                content=chunk,
                status_code=206,
                media_type=mime,
                headers={
                    "Content-Range": f"bytes {start}-{end}/{size}",
                    "Accept-Ranges": "bytes",
                    "Content-Length": str(len(chunk)),
                    "Cache-Control": "private, max-age=3600",
                    "X-Content-Type-Options": "nosniff",
                },
            )

    return FileResponse(
        path=str(fp),
        media_type=mime,
        headers={
            "Accept-Ranges": "bytes",
            "Cache-Control": "private, max-age=3600",
            "X-Content-Type-Options": "nosniff",
        },
    )
