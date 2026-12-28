# -*- coding: utf-8 -*-
"""AI 自动剪辑工坊 API 路由（``/api/auto_edit``）。

覆盖：
- 能力探测（FFmpeg/FFprobe/硬软编码器/ASR/TTS/中文字体）
- 租户素材源聚合（统一素材库视频/音频 + 直播录播分段，强校验 owner_id）
- 自动剪辑工程 CRUD（严格多租户隔离，带短期 HMAC 签名预览/成片地址）
- 异步 AI 分析、Edge-TTS 旁白合成、双档（540p 代理 / 1080p 成片）FFmpeg 渲染
- 后台任务列表/详情/秒级取消
- HTTP Range 206 分片预览（支持短期 HMAC 签名免主 Token 直连）
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import importlib.util
import json
import os
import re
import secrets
import shutil
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlencode

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field

from .. import auth as auth_mod
from .. import ffmpeg_utils as ff_utils
from .. import media_library as ml_mod
from .. import store as store_mod
from ..cryptobox import secure_file_permissions
from ..db_paths import console_db_path

router = APIRouter(prefix="/api/auto_edit", tags=["auto_edit"])

_RANGE_RE = re.compile(r"^bytes=(\d*)-(\d*)$")
_MAX_RANGE_BYTES = 4 * 1024 * 1024
_SAFE_SEG_RE = re.compile(r"[^a-zA-Z0-9._-]")
_SIGNED_URL_TTL_S = 3600
_PREVIEW_HMAC_LOCK = threading.Lock()
_PREVIEW_HMAC_CACHE: Dict[str, bytes] = {}
_PREVIEW_HMAC_FALLBACK: Optional[bytes] = None


def _get_preview_hmac_secret() -> bytes:
    """获取预览签名密钥：环境变量优先，其次读取或持久化 media_sign.secret (0600)，只读环境回退进程随机密钥。"""
    global _PREVIEW_HMAC_FALLBACK
    env_secret = (
        os.environ.get("DY_MEDIA_SIGN_SECRET")
        or os.environ.get("DY_SESSION_SECRET")
        or ""
    ).strip()
    if env_secret:
        return env_secret.encode("utf-8")

    secret_path = console_db_path().parent / "media_sign.secret"
    cache_key = str(secret_path)
    cached = _PREVIEW_HMAC_CACHE.get(cache_key)
    if cached is not None:
        return cached

    with _PREVIEW_HMAC_LOCK:
        cached = _PREVIEW_HMAC_CACHE.get(cache_key)
        if cached is not None:
            return cached
        try:
            if secret_path.is_file():
                raw = secret_path.read_text(encoding="utf-8").strip()
                if raw:
                    key_bytes = raw.encode("utf-8")
                    _PREVIEW_HMAC_CACHE[cache_key] = key_bytes
                    return key_bytes
            hex_key = secrets.token_hex(32)
            secret_path.parent.mkdir(parents=True, exist_ok=True)
            tmp_path = secret_path.with_suffix(f".secret.{os.getpid()}.tmp")
            fd = os.open(str(tmp_path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            try:
                os.write(fd, hex_key.encode("utf-8"))
            finally:
                os.close(fd)
            secure_file_permissions(tmp_path)
            os.replace(str(tmp_path), str(secret_path))
            secure_file_permissions(secret_path)
            key_bytes = hex_key.encode("utf-8")
            _PREVIEW_HMAC_CACHE[cache_key] = key_bytes
            return key_bytes
        except OSError:
            if _PREVIEW_HMAC_FALLBACK is None:
                _PREVIEW_HMAC_FALLBACK = secrets.token_bytes(32)
            return _PREVIEW_HMAC_FALLBACK


def _safe_seg(raw: str, fallback: str = "item") -> str:
    s = _SAFE_SEG_RE.sub("_", str(raw or "").strip())[:64]
    return s or fallback


def _require_owner(request: Request) -> Tuple[str, bool]:
    u = auth_mod.current_user_var.get()
    if not u and request is not None:
        try:
            u = request.scope.get("state", {}).get("user")
        except Exception:
            u = None
    if not isinstance(u, dict):
        raise HTTPException(status_code=401, detail="需要登录后才能访问自动剪辑工坊")
    role = str(u.get("role") or "").strip().lower()
    uid = str(u.get("id") or "").strip()
    is_admin = role == "admin"
    if not uid and is_admin:
        uid = "admin"
    if not uid and not is_admin:
        raise HTTPException(status_code=401, detail="需要登录后才能访问自动剪辑工坊")
    return uid, is_admin


def _sign_preview_token(owner_id: str, project_id: str, kind: str, filename: str, exp: int) -> str:
    msg = f"{owner_id}:{project_id}:{kind}:{filename}:{exp}".encode("utf-8")
    return hmac.new(_get_preview_hmac_secret(), msg, hashlib.sha256).hexdigest()[:32]


def _verify_preview_token(owner_id: str, project_id: str, kind: str, filename: str, exp: int, sig: str) -> bool:
    if exp < int(time.time()):
        return False
    expected = _sign_preview_token(owner_id, project_id, kind, filename, exp)
    return hmac.compare_digest(expected, str(sig or ""))


def _build_preview_signed_url(owner_id: str, project_id: str, kind: str, filename: str = "") -> str:
    exp = int(time.time()) + _SIGNED_URL_TTL_S
    sig = _sign_preview_token(owner_id, project_id, kind, filename, exp)
    params = {"kind": kind, "uid": owner_id, "exp": str(exp), "sig": sig}
    if filename:
        params["file"] = filename
    return f"/api/auto_edit/projects/{project_id}/preview?{urlencode(params)}"


def _resolve_preview_owner(request: Request, project_id: str, kind: str, filename: str) -> str:
    qp = request.query_params
    q_uid = (qp.get("uid") or "").strip()
    q_exp = (qp.get("exp") or "").strip()
    q_sig = (qp.get("sig") or "").strip()
    if q_uid and q_exp and q_sig:
        try:
            exp_i = int(q_exp)
        except ValueError:
            exp_i = 0
        if _verify_preview_token(q_uid, project_id, kind, filename, exp_i, q_sig):
            return q_uid
    owner_id, _ = _require_owner(request)
    return owner_id


def _parse_json_field(raw: Any, default: Any) -> Any:
    if raw is None:
        return default
    if isinstance(raw, (dict, list)):
        return raw
    if isinstance(raw, str):
        s = raw.strip()
        if not s:
            return default
        try:
            return json.loads(s)
        except Exception:
            return default
    return default


def _project_work_dir(owner_id: str, project_id: str) -> Path:
    from ..auto_edit.manager import AUTO_EDIT_DATA_ROOT

    d = (AUTO_EDIT_DATA_ROOT / _safe_seg(owner_id, "anon") / _safe_seg(project_id, "proj")).resolve()
    d.mkdir(parents=True, exist_ok=True)
    return d


def _serialize_project(proj: Dict[str, Any], owner_id: str) -> Dict[str, Any]:
    pid = str(proj.get("id") or "")
    edl = _parse_json_field(proj.get("edl_json"), {})
    if not isinstance(edl, dict):
        edl = {}
    platform = str(edl.get("platform") or "douyin").strip() or "douyin"
    reframe_mode = str(edl.get("reframe_mode") or (edl.get("reframe") or {}).get("mode") or "blur_bg").strip()
    duration_s = float(proj.get("duration_s") or edl.get("duration_s") or edl.get("duration") or 0.0)
    output_asset_id = str(proj.get("output_asset_id") or "").strip()
    proxy_path = str(proj.get("proxy_path") or "").strip()
    output_path = str(proj.get("output_path") or "").strip()

    proxy_signed_url = ""
    if proxy_path and Path(proxy_path).is_file():
        proxy_signed_url = _build_preview_signed_url(owner_id, pid, "proxy")

    output_signed_url = ""
    if output_asset_id:
        try:
            st = store_mod.get_store()
            asset = st.media_asset_get(owner_id, output_asset_id)
            if asset:
                enriched = ml_mod.attach_signed_urls(dict(asset), owner_id)
                output_signed_url = str(enriched.get("signed_url") or enriched.get("url") or "")
        except Exception:
            output_signed_url = ""
    if not output_signed_url and output_path and Path(output_path).is_file():
        output_signed_url = _build_preview_signed_url(owner_id, pid, "output")

    return {
        "id": pid,
        "project_id": pid,
        "owner_id": str(proj.get("owner_id") or owner_id),
        "title": str(proj.get("title") or edl.get("title") or "未命名剪辑工程"),
        "mode": str(proj.get("mode") or edl.get("mode") or "highlight"),
        "platform": platform,
        "reframe_mode": reframe_mode,
        "status": str(proj.get("status") or "draft"),
        "duration_s": round(duration_s, 3),
        "duration_sec": round(duration_s, 3),
        "edl": edl,
        "source_summary": str(proj.get("source_summary") or ""),
        "output_asset_id": output_asset_id,
        "proxy_url": proxy_signed_url,
        "proxy_signed_url": proxy_signed_url,
        "output_url": output_signed_url,
        "output_signed_url": output_signed_url,
        "error": str(proj.get("error") or ""),
        "created_at": proj.get("created_at"),
        "updated_at": proj.get("updated_at"),
    }


def _serialize_job(job: Dict[str, Any], owner_id: str) -> Dict[str, Any]:
    detail = _parse_json_field(job.get("detail_json"), {})
    if not isinstance(detail, dict):
        detail = {}
    pid = str(job.get("project_id") or "")
    kind = str(job.get("kind") or "render")
    output_asset_id = str(job.get("output_asset_id") or "").strip()
    output_path = str(job.get("output_path") or "").strip()

    output_signed_url = ""
    if output_asset_id:
        try:
            st = store_mod.get_store()
            asset = st.media_asset_get(owner_id, output_asset_id)
            if asset:
                enriched = ml_mod.attach_signed_urls(dict(asset), owner_id)
                output_signed_url = str(enriched.get("signed_url") or enriched.get("url") or "")
        except Exception:
            output_signed_url = ""
    if not output_signed_url and output_path and Path(output_path).is_file() and pid:
        preview_kind = "proxy" if "proxy" in kind else "output"
        output_signed_url = _build_preview_signed_url(owner_id, pid, preview_kind)

    return {
        "id": str(job.get("id") or ""),
        "job_id": str(job.get("id") or ""),
        "project_id": pid,
        "owner_id": str(job.get("owner_id") or owner_id),
        "kind": kind,
        "status": str(job.get("status") or "queued"),
        "stage": str(job.get("stage") or ""),
        "progress": float(job.get("progress") or 0.0),
        "message": str(job.get("message") or ""),
        "detail": detail,
        "detail_json": detail,
        "output_asset_id": output_asset_id,
        "output_url": output_signed_url,
        "output_signed_url": output_signed_url,
        "error": str(job.get("error") or ""),
        "created_at": job.get("created_at"),
        "updated_at": job.get("updated_at"),
        "finished_at": job.get("finished_at"),
    }


def _resolve_owner_source_path(
    owner_id: str,
    *,
    asset_id: str = "",
    segment_id: str = "",
    tts_file: str = "",
    project_id: str = "",
) -> Tuple[Path, Dict[str, Any]]:
    """严格按 owner_id 解析素材本地路径，严禁接受前端传入任意本机绝对路径。"""
    aid = str(asset_id or "").strip()
    if aid:
        try:
            meta, fp = ml_mod.resolve_asset_path(owner_id, aid)
            return fp, {"kind": "media_asset", "asset_id": aid, "meta": meta}
        except FileNotFoundError:
            raise HTTPException(status_code=404, detail=f"素材 {aid} 不存在或无权访问")
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    sid = str(segment_id or "").strip()
    if sid:
        st = store_mod.get_store()
        segs = st.list_recording_segments(owner_id=owner_id, limit=500)
        for seg in segs:
            if str(seg.get("id") or "") == sid:
                if str(seg.get("owner_id") or "").strip() != owner_id:
                    raise HTTPException(status_code=403, detail="无权访问该录播分段")
                fp = Path(str(seg.get("file_path") or "")).resolve()
                if not fp.is_file():
                    raise HTTPException(status_code=404, detail="录播分段文件已不存在")
                return fp, {"kind": "recording_segment", "segment_id": sid, "meta": seg}
        raise HTTPException(status_code=404, detail=f"录播分段 {sid} 不存在或无权访问")

    tfile = str(tts_file or "").strip()
    if tfile and project_id:
        safe_name = Path(tfile).name
        if safe_name != tfile or ".." in tfile:
            raise HTTPException(status_code=400, detail="非法的 TTS 音频文件名")
        work_dir = _project_work_dir(owner_id, project_id)
        tts_base = (work_dir / "tts").resolve()
        fp = (tts_base / safe_name).resolve()
        if not fp.is_relative_to(tts_base) or not fp.is_file():
            raise HTTPException(status_code=404, detail="TTS 旁白音频不存在")
        return fp, {"kind": "tts", "tts_file": safe_name}

    raise HTTPException(status_code=400, detail="缺少合法的素材标识（asset_id / segment_id）")


def _hydrate_edl_paths(owner_id: str, project_id: str, edl: Dict[str, Any]) -> Dict[str, Any]:
    """把前端提交的 EDL 中的 asset_id/segment_id 安全解析为内部执行路径，剥离前端不可信路径。"""
    hydrated = json.loads(json.dumps(edl or {}))
    clips = hydrated.get("clips")
    if isinstance(clips, list):
        safe_clips: List[Dict[str, Any]] = []
        for raw_clip in clips:
            if not isinstance(raw_clip, dict):
                continue
            clip = dict(raw_clip)
            # 严禁信任客户端传入的本机路径字段
            for bad_k in ("path", "source", "src", "file_path"):
                clip.pop(bad_k, None)
            aid = str(clip.get("asset_id") or "").strip()
            sid = str(clip.get("segment_id") or "").strip()
            if aid or sid:
                fp, _ = _resolve_owner_source_path(owner_id, asset_id=aid, segment_id=sid)
                clip["path"] = str(fp)
                clip["source"] = str(fp)
            safe_clips.append(clip)
        hydrated["clips"] = safe_clips

    # BGM 素材解析
    bgm = hydrated.get("bgm")
    if isinstance(bgm, dict):
        bgm = dict(bgm)
        for bad_k in ("path", "source", "src", "file_path"):
            bgm.pop(bad_k, None)
        bgm_aid = str(bgm.get("asset_id") or "").strip()
        if bgm_aid:
            fp, _ = _resolve_owner_source_path(owner_id, asset_id=bgm_aid)
            bgm["path"] = str(fp)
        hydrated["bgm"] = bgm

    # TTS 旁白解析
    tts = hydrated.get("tts")
    if isinstance(tts, dict):
        tts = dict(tts)
        for bad_k in ("path", "source", "src", "file_path"):
            tts.pop(bad_k, None)
        tts_aid = str(tts.get("asset_id") or "").strip()
        tts_file = str(tts.get("tts_file") or "").strip()
        if tts_aid or tts_file:
            fp, _ = _resolve_owner_source_path(
                owner_id, asset_id=tts_aid, tts_file=tts_file, project_id=project_id
            )
            tts["path"] = str(fp)
        hydrated["tts"] = tts

    return hydrated


def _strip_internal_paths_from_edl(edl: Dict[str, Any]) -> Dict[str, Any]:
    """入库保存前剥离本机绝对路径，仅持久化安全引用 ID 与时间轴元数据。"""
    cleaned = json.loads(json.dumps(edl or {}))
    if isinstance(cleaned.get("clips"), list):
        for c in cleaned["clips"]:
            if isinstance(c, dict):
                for k in ("path", "source", "src", "file_path"):
                    c.pop(k, None)
    for sec in ("bgm", "tts"):
        if isinstance(cleaned.get(sec), dict):
            for k in ("path", "source", "src", "file_path"):
                cleaned[sec].pop(k, None)
    return cleaned


class ProjectCreatePayload(BaseModel):
    title: str = "未命名剪辑工程"
    mode: str = "highlight"
    platform: str = "douyin"
    reframe_mode: str = "blur_bg"
    source_summary: str = ""
    edl: Dict[str, Any] = Field(default_factory=dict)


class ProjectUpdatePayload(BaseModel):
    title: Optional[str] = None
    mode: Optional[str] = None
    platform: Optional[str] = None
    reframe_mode: Optional[str] = None
    status: Optional[str] = None
    source_summary: Optional[str] = None
    edl: Optional[Dict[str, Any]] = None


class AnalyzePayload(BaseModel):
    mode: Optional[str] = None
    edl: Optional[Dict[str, Any]] = None


class RenderPayload(BaseModel):
    quality: str = "proxy_540p"
    force_software: bool = False
    edl: Optional[Dict[str, Any]] = None


class TtsPayload(BaseModel):
    text: str
    voice: str = "zh-CN-XiaoxiaoNeural"
    rate: str = "+0%"


_CAPS_CACHE_LOCK = threading.Lock()
_CAPS_CACHE_TS: float = 0.0
_CAPS_STATIC_CACHE: Optional[Dict[str, Any]] = None
_CAPS_CACHE_TTL_SEC: float = 300.0


def _probe_static_caps(force_refresh: bool = False) -> Dict[str, Any]:
    """探测宿主机 FFmpeg/编码器/ASR/TTS/字体能力，带进程内 300s TTL 缓存。"""
    global _CAPS_CACHE_TS, _CAPS_STATIC_CACHE
    now = time.monotonic()
    if not force_refresh:
        with _CAPS_CACHE_LOCK:
            if _CAPS_STATIC_CACHE is not None and (now - _CAPS_CACHE_TS) < _CAPS_CACHE_TTL_SEC:
                return dict(_CAPS_STATIC_CACHE)

    ffmpeg_bin = ff_utils.find_ffmpeg()
    ffprobe_bin = ff_utils.find_ffprobe()
    enc_info = ff_utils.detect_video_encoders()
    cjk_font = ff_utils.find_cjk_font()
    asr_ok = importlib.util.find_spec("faster_whisper") is not None
    tts_ok = importlib.util.find_spec("edge_tts") is not None
    static_caps: Dict[str, Any] = {
        "ok": True,
        "ffmpeg": bool(ffmpeg_bin),
        "ffmpeg_available": bool(ffmpeg_bin),
        "ffprobe": bool(ffprobe_bin),
        "encoders": dict(enc_info.get("encoders") or {}),
        "preferred_encoder": str(enc_info.get("preferred") or "libx264"),
        "asr_available": asr_ok,
        "tts_available": tts_ok,
        "cjk_font": bool(cjk_font),
        "cjk_font_name": Path(cjk_font).name if cjk_font else "",
        "modes": ["highlight", "oral_cut", "mashup", "three_stage"],
        "reframe_modes": ["auto", "crop_fill", "blur_bg", "three_stage", "fit_black"],
        "aspect_ratios": ["auto", "9:16", "16:9", "3:4", "1:1"],
        "platforms": ["douyin", "xiaohongshu", "bilibili", "kuaishou", "wechat_channels"],
    }
    with _CAPS_CACHE_LOCK:
        _CAPS_STATIC_CACHE = static_caps
        _CAPS_CACHE_TS = time.monotonic()
    return dict(static_caps)


@router.get("/capabilities")
async def auto_edit_capabilities(request: Request, refresh: bool = False) -> Dict[str, Any]:
    """探测本机自动剪辑运行能力（FFmpeg/编码器/ASR/TTS/中文字体，静态项 300s TTL 缓存）。"""
    _require_owner(request)

    def _probe_caps() -> Dict[str, Any]:
        from ..auto_edit.concat_bridge import get_concat_sidecar

        data = _probe_static_caps(force_refresh=bool(refresh))
        concat_st = get_concat_sidecar().status(probe=False)
        data.update(
            {
                "concat_available": bool(concat_st.get("available")),
                "concat_running": bool(concat_st.get("running")),
                "concat_version": str(concat_st.get("version") or ""),
                "concat_packages": int(concat_st.get("total_packages") or 0),
            }
        )
        return data

    return await asyncio.to_thread(_probe_caps)


@router.get("/concat/status")
async def auto_edit_concat_status(request: Request, probe: bool = True) -> Dict[str, Any]:
    """查询内置独立 Concat GPU 引擎运行状态与内置特效统计。"""
    _require_owner(request)
    from ..auto_edit.concat_bridge import get_concat_sidecar

    st = await asyncio.to_thread(get_concat_sidecar().status, probe)
    return {"ok": True, **st}


@router.get("/concat/effects")
async def auto_edit_concat_effects(request: Request, kind: str = "") -> Dict[str, Any]:
    """列出内置 Concat GPU 引擎全部转场、画面特效、滤镜与音频处理包。"""
    _require_owner(request)
    from ..auto_edit.concat_bridge import get_concat_sidecar

    sidecar = get_concat_sidecar()
    if not sidecar.is_available():
        return {"ok": True, "available": False, "items": [], "grouped": {}}

    def _fetch() -> Dict[str, Any]:
        pkgs = sidecar.list_catalogue(kind=kind or None)
        grouped: Dict[str, List[Dict[str, Any]]] = {
            "transition": [],
            "effect": [],
            "filter": [],
            "audio": [],
            "generator": [],
        }
        for p in pkgs:
            k = str(p.get("kind") or "effect").lower()
            grouped.setdefault(k, []).append({
                "id": p.get("id"),
                "name": p.get("name"),
                "kind": k,
                "category": p.get("category") or "",
                "description": p.get("description") or "",
            })
        return {"ok": True, "available": True, "total": len(pkgs), "items": pkgs, "grouped": grouped}

    return await asyncio.to_thread(_fetch)


@router.get("/sources")
async def auto_edit_sources(
    request: Request,
    kind: str = "",
    q: str = "",
    limit: int = 80,
) -> Dict[str, Any]:
    """聚合当前租户可用的统一素材库（视频/音频）与录播分段。"""
    owner_id, _ = _require_owner(request)
    st = store_mod.get_store()
    lim = max(1, min(int(limit or 80), 200))
    kw = (q or "").strip().lower()
    kind_filter = (kind or "").strip().lower()

    items: List[Dict[str, Any]] = []

    # 1) 统一素材库（视频 + 音频）
    if kind_filter in ("", "all", "video", "audio"):
        media_kind = kind_filter if kind_filter in ("video", "audio") else ""
        raw_assets = st.media_assets_list(owner_id, kind=media_kind, q=q, limit=lim)
        for a in raw_assets or []:
            k = str(a.get("kind") or "")
            if k not in ("video", "audio"):
                continue
            enriched = ml_mod.attach_signed_urls(dict(a), owner_id)
            items.append({
                "source_type": "media_asset",
                "asset_id": str(enriched.get("id") or ""),
                "segment_id": "",
                "kind": k,
                "title": str(enriched.get("title") or enriched.get("filename") or "未命名素材"),
                "width": int(enriched.get("width") or 0),
                "height": int(enriched.get("height") or 0),
                "duration_s": float(enriched.get("duration_s") or 0.0),
                "size_bytes": int(enriched.get("size_bytes") or 0),
                "signed_url": str(enriched.get("signed_url") or ""),
                "poster_url": str(enriched.get("poster_url") or ""),
                "created_at": enriched.get("created_at"),
            })

    # 2) 直播录播分段（严格按 owner_id 过滤）
    if kind_filter in ("", "all", "recording", "video"):
        segs = st.list_recording_segments(owner_id=owner_id, limit=lim)
        for seg in segs or []:
            if str(seg.get("owner_id") or "").strip() != owner_id:
                continue
            title = str(seg.get("title") or seg.get("room_title") or Path(str(seg.get("file_path") or "录播片段")).name)
            if kw and kw not in title.lower():
                continue
            fp = str(seg.get("file_path") or "")
            if not fp or not Path(fp).is_file():
                continue
            items.append({
                "source_type": "recording_segment",
                "asset_id": "",
                "segment_id": str(seg.get("id") or ""),
                "kind": "video",
                "title": title,
                "width": int(seg.get("width") or 0),
                "height": int(seg.get("height") or 0),
                "duration_s": float(seg.get("duration_s") or 0.0),
                "size_bytes": int(seg.get("size_bytes") or 0),
                "signed_url": "",
                "poster_url": "",
                "created_at": seg.get("created_at"),
            })

    return {"ok": True, "items": items, "total": len(items)}


@router.get("/projects")
async def list_projects(request: Request, limit: int = 50) -> Dict[str, Any]:
    owner_id, _ = _require_owner(request)
    st = store_mod.get_store()
    rows = st.list_auto_edit_projects(owner_id, limit=max(1, min(int(limit or 50), 200)))
    items = [_serialize_project(r, owner_id) for r in rows]
    return {"ok": True, "projects": items, "items": items, "total": len(items)}


@router.post("/projects")
async def create_project(payload: ProjectCreatePayload, request: Request) -> Dict[str, Any]:
    owner_id, _ = _require_owner(request)
    st = store_mod.get_store()
    edl = _strip_internal_paths_from_edl(payload.edl or {})
    edl.setdefault("title", payload.title)
    edl.setdefault("platform", payload.platform or "douyin")
    edl.setdefault("reframe_mode", payload.reframe_mode or "blur_bg")
    edl.setdefault("mode", payload.mode or "highlight")
    edl.setdefault("clips", [])
    edl.setdefault("subtitles", [])

    proj = st.upsert_auto_edit_project(
        owner_id=owner_id,
        title=payload.title or "未命名剪辑工程",
        mode=payload.mode or "highlight",
        status="draft",
        edl_json=edl,
        source_summary=payload.source_summary or "",
    )
    out = _serialize_project(proj, owner_id)
    return {"ok": True, "id": out["id"], "project_id": out["id"], "project": out}


@router.get("/projects/{project_id}")
async def get_project(project_id: str, request: Request) -> Dict[str, Any]:
    owner_id, _ = _require_owner(request)
    st = store_mod.get_store()
    proj = st.get_auto_edit_project(project_id, owner_id=owner_id)
    if not proj:
        raise HTTPException(status_code=404, detail="剪辑工程不存在或无权访问")
    out = _serialize_project(proj, owner_id)
    return {"ok": True, "project": out, **out}


@router.patch("/projects/{project_id}")
@router.put("/projects/{project_id}")
async def update_project(project_id: str, payload: ProjectUpdatePayload, request: Request) -> Dict[str, Any]:
    owner_id, _ = _require_owner(request)
    st = store_mod.get_store()
    existing = st.get_auto_edit_project(project_id, owner_id=owner_id)
    if not existing:
        raise HTTPException(status_code=404, detail="剪辑工程不存在或无权访问")

    cur_edl = _parse_json_field(existing.get("edl_json"), {})
    if not isinstance(cur_edl, dict):
        cur_edl = {}
    if payload.edl is not None:
        cur_edl = _strip_internal_paths_from_edl(payload.edl)
    if payload.platform is not None:
        cur_edl["platform"] = payload.platform
    if payload.reframe_mode is not None:
        cur_edl["reframe_mode"] = payload.reframe_mode
    if payload.title is not None:
        cur_edl["title"] = payload.title

    updated = st.upsert_auto_edit_project(
        owner_id=owner_id,
        project_id=project_id,
        title=payload.title if payload.title is not None else existing.get("title"),
        mode=payload.mode if payload.mode is not None else existing.get("mode"),
        status=payload.status if payload.status is not None else existing.get("status"),
        edl_json=cur_edl,
        source_summary=payload.source_summary if payload.source_summary is not None else existing.get("source_summary"),
    )
    out = _serialize_project(updated, owner_id)
    return {"ok": True, "project": out, **out}


@router.delete("/projects/{project_id}")
async def delete_project(project_id: str, request: Request) -> Dict[str, Any]:
    owner_id, _ = _require_owner(request)
    st = store_mod.get_store()
    existing = st.get_auto_edit_project(project_id, owner_id=owner_id)
    if not existing:
        raise HTTPException(status_code=404, detail="剪辑工程不存在或无权访问")

    # 取消活跃任务
    try:
        from ..auto_edit import get_auto_edit_manager

        mgr = get_auto_edit_manager()
        jobs = st.list_auto_edit_jobs(owner_id, project_id=project_id, limit=50)
        for j in jobs:
            if str(j.get("status") or "") in ("queued", "running"):
                mgr.cancel_job(str(j.get("id") or ""), owner_id=owner_id)
    except Exception:
        pass

    # 清理工程磁盘目录
    try:
        work_dir = _project_work_dir(owner_id, project_id)
        if work_dir.is_dir():
            shutil.rmtree(work_dir, ignore_errors=True)
    except Exception:
        pass

    ok = st.delete_auto_edit_project(project_id, owner_id=owner_id)
    if not ok:
        raise HTTPException(status_code=404, detail="剪辑工程不存在或无权访问")
    return {"ok": True, "deleted": True, "project_id": project_id}


@router.post("/projects/{project_id}/analyze")
async def analyze_project(project_id: str, payload: AnalyzePayload, request: Request) -> Dict[str, Any]:
    owner_id, _ = _require_owner(request)
    st = store_mod.get_store()
    existing = st.get_auto_edit_project(project_id, owner_id=owner_id)
    if not existing:
        raise HTTPException(status_code=404, detail="剪辑工程不存在或无权访问")

    edl_raw = payload.edl if payload.edl is not None else _parse_json_field(existing.get("edl_json"), {})
    if not isinstance(edl_raw, dict):
        edl_raw = {}
    cleaned = _strip_internal_paths_from_edl(edl_raw)
    mode = str(payload.mode or existing.get("mode") or cleaned.get("mode") or "highlight")
    st.upsert_auto_edit_project(owner_id, project_id=project_id, mode=mode, edl_json=cleaned)

    hydrated = _hydrate_edl_paths(owner_id, project_id, cleaned)
    from ..auto_edit import get_auto_edit_manager

    mgr = get_auto_edit_manager()
    job = await mgr.submit_analyze_job(owner_id, project_id, hydrated, mode=mode)
    out_job = _serialize_job(job, owner_id)
    return {"ok": True, "job_id": out_job["id"], "job": out_job}


@router.post("/projects/{project_id}/render")
async def render_project(project_id: str, payload: RenderPayload, request: Request) -> Dict[str, Any]:
    owner_id, _ = _require_owner(request)
    st = store_mod.get_store()
    existing = st.get_auto_edit_project(project_id, owner_id=owner_id)
    if not existing:
        raise HTTPException(status_code=404, detail="剪辑工程不存在或无权访问")

    edl_raw = payload.edl if payload.edl is not None else _parse_json_field(existing.get("edl_json"), {})
    if not isinstance(edl_raw, dict):
        edl_raw = {}
    cleaned = _strip_internal_paths_from_edl(edl_raw)
    st.upsert_auto_edit_project(owner_id, project_id=project_id, edl_json=cleaned)

    hydrated = _hydrate_edl_paths(owner_id, project_id, cleaned)
    clips = hydrated.get("clips") or []
    if not clips or not any(isinstance(c, dict) and c.get("path") for c in clips):
        raise HTTPException(status_code=400, detail="工程中尚未包含有效的视频素材片段")

    from ..auto_edit import get_auto_edit_manager

    mgr = get_auto_edit_manager()
    job = await mgr.submit_render_job(
        owner_id,
        project_id,
        hydrated,
        quality=payload.quality or "proxy_540p",
        force_software=bool(payload.force_software),
    )
    out_job = _serialize_job(job, owner_id)
    return {"ok": True, "job_id": out_job["id"], "job": out_job}


@router.post("/projects/{project_id}/tts")
async def generate_project_tts(project_id: str, payload: TtsPayload, request: Request) -> Dict[str, Any]:
    owner_id, _ = _require_owner(request)
    st = store_mod.get_store()
    existing = st.get_auto_edit_project(project_id, owner_id=owner_id)
    if not existing:
        raise HTTPException(status_code=404, detail="剪辑工程不存在或无权访问")

    text = (payload.text or "").strip()
    if not text:
        raise HTTPException(status_code=400, detail="旁白文案不能为空")

    tts_dir = _project_work_dir(owner_id, project_id) / "tts"
    tts_dir.mkdir(parents=True, exist_ok=True)
    fname = f"tts_{int(time.time() * 1000)}.mp3"
    out_fp = (tts_dir / fname).resolve()

    from ..auto_edit import synthesize_tts_audio

    try:
        res = await synthesize_tts_audio(
            text=text,
            output_path=str(out_fp),
            voice=payload.voice or "zh-CN-XiaoxiaoNeural",
            rate=payload.rate or "+0%",
        )
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"TTS 旁白合成失败: {exc}")

    signed_url = _build_preview_signed_url(owner_id, project_id, "tts", fname)
    return {
        "ok": True,
        "tts_file": fname,
        "signed_url": signed_url,
        "audio_url": signed_url,
        "duration_s": float(res.get("duration_s") or 0.0),
        "words": res.get("words") or [],
    }


@router.get("/projects/{project_id}/preview")
async def preview_project_media(
    project_id: str,
    request: Request,
    kind: str = "proxy",
    file: str = "",
) -> Response:
    """支持 HTTP Range 206 与短期 HMAC 签名的工程代理/成片/TTS 预览流。"""
    k = (kind or "proxy").strip().lower()
    fname = (file or "").strip()
    owner_id = _resolve_preview_owner(request, project_id, k, fname)

    st = store_mod.get_store()
    proj = st.get_auto_edit_project(project_id, owner_id=owner_id)
    if not proj:
        raise HTTPException(status_code=404, detail="剪辑工程不存在或无权访问")

    fp: Optional[Path] = None
    mime = "video/mp4"
    if k == "proxy":
        p = str(proj.get("proxy_path") or "").strip()
        fp = Path(p).resolve() if p else None
    elif k == "output":
        p = str(proj.get("output_path") or "").strip()
        fp = Path(p).resolve() if p else None
    elif k == "tts":
        safe_name = Path(fname).name
        if not safe_name or safe_name != fname or ".." in fname:
            raise HTTPException(status_code=400, detail="非法音频文件名")
        tts_dir = (_project_work_dir(owner_id, project_id) / "tts").resolve()
        cand = (tts_dir / safe_name).resolve()
        if cand.is_relative_to(tts_dir):
            fp = cand
        mime = "audio/mpeg"
    else:
        raise HTTPException(status_code=400, detail="不支持的预览类型")

    if fp is None or not fp.is_file():
        raise HTTPException(status_code=404, detail="预览文件尚未生成或已清理")

    size = fp.stat().st_size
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
                    "Cache-Control": "private, max-age=600",
                    "X-Content-Type-Options": "nosniff",
                },
            )

    return FileResponse(
        path=str(fp),
        media_type=mime,
        headers={
            "Accept-Ranges": "bytes",
            "Cache-Control": "private, max-age=600",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get("/jobs")
async def list_jobs(request: Request, project_id: str = "", limit: int = 50) -> Dict[str, Any]:
    owner_id, _ = _require_owner(request)
    st = store_mod.get_store()
    rows = st.list_auto_edit_jobs(
        owner_id,
        project_id=(project_id or "").strip() or None,
        limit=max(1, min(int(limit or 50), 200)),
    )
    items = [_serialize_job(r, owner_id) for r in rows]
    return {"ok": True, "jobs": items, "items": items, "total": len(items)}


@router.get("/jobs/{job_id}")
async def get_job(job_id: str, request: Request) -> Dict[str, Any]:
    owner_id, _ = _require_owner(request)
    st = store_mod.get_store()
    job = st.get_auto_edit_job(job_id, owner_id=owner_id)
    if not job:
        raise HTTPException(status_code=404, detail="任务不存在或无权访问")
    out = _serialize_job(job, owner_id)
    return {"ok": True, "job": out, **out}


@router.post("/jobs/{job_id}/cancel")
async def cancel_job(job_id: str, request: Request) -> Dict[str, Any]:
    owner_id, _ = _require_owner(request)
    st = store_mod.get_store()
    job = st.get_auto_edit_job(job_id, owner_id=owner_id)
    if not job:
        raise HTTPException(status_code=404, detail="任务不存在或无权访问")

    from ..auto_edit import get_auto_edit_manager

    mgr = get_auto_edit_manager()
    mgr.cancel_job(job_id, owner_id=owner_id)
    refreshed = st.get_auto_edit_job(job_id, owner_id=owner_id) or job
    out = _serialize_job(refreshed, owner_id)
    return {"ok": True, "canceled": True, "job": out}


# =====================================================================
# 直播无人值守全自动切片闭环（开播自动录 → 分段自动判断 → 自动 1080p 成片）
# =====================================================================


class AutopilotConfigPayload(BaseModel):
    enabled: Optional[bool] = None
    auto_record_on_live: Optional[bool] = None
    auto_edit_on_segment: Optional[bool] = None
    mode: Optional[str] = None
    platform: Optional[str] = None
    aspect_ratio: Optional[str] = None
    reframe_mode: Optional[str] = None
    engine: Optional[str] = None
    subtitle_style: Optional[str] = None
    banner_enabled: Optional[bool] = None
    banner_style: Optional[str] = None
    bgm_asset_id: Optional[str] = None
    bgm_volume: Optional[float] = None
    auto_bgm: Optional[bool] = None
    auto_cover: Optional[bool] = None
    watch_dir: Optional[str] = None
    auto_queue_publish: Optional[bool] = None
    publish_account_id: Optional[str] = None
    publish_delay_minutes: Optional[int] = None
    min_segment_s: Optional[float] = None
    min_speech_ratio: Optional[float] = None
    min_speech_chars: Optional[int] = None
    force_software: Optional[bool] = None


class AutopilotTriggerPayload(BaseModel):
    segment_id: str = ""
    asset_id: str = ""
    anchor: str = ""
    room_id: str = ""


class AutopilotBatchTriggerPayload(BaseModel):
    items: List[AutopilotTriggerPayload] = Field(default_factory=list)


class AutopilotRetryPayload(BaseModel):
    force_software: Optional[bool] = None


@router.get("/autopilot/config")
async def get_autopilot_config(request: Request) -> Dict[str, Any]:
    owner_id, _ = _require_owner(request)
    st = store_mod.get_store()
    cfg = st.get_autopilot_rule(owner_id)
    rec_running = 0
    try:
        from ..live_recorder import get_recorder
        rec = get_recorder()
        if rec is not None:
            rec_running = sum(1 for s in rec.sessions.values() if s.running())
    except Exception:
        pass
    return {"ok": True, "config": cfg, "recorder_running": rec_running}


@router.put("/autopilot/config")
async def update_autopilot_config(payload: AutopilotConfigPayload, request: Request) -> Dict[str, Any]:
    owner_id, _ = _require_owner(request)
    st = store_mod.get_store()
    patch = {k: v for k, v in payload.model_dump().items() if v is not None}
    cfg = st.upsert_autopilot_rule(owner_id, patch)
    return {"ok": True, "config": cfg}


@router.get("/autopilot/runs")
async def list_autopilot_runs(request: Request, limit: int = 50) -> Dict[str, Any]:
    owner_id, _ = _require_owner(request)
    st = store_mod.get_store()
    rows = st.list_autopilot_runs(owner_id, limit=limit)
    items: List[Dict[str, Any]] = []
    for r in rows:
        item = dict(r)
        detail = _parse_json_field(item.get("detail_json"), {})
        if not isinstance(detail, dict):
            detail = {}
        jid = str(detail.get("job_id") or "").strip()
        if jid:
            jrow = st.get_auto_edit_job(jid, owner_id=owner_id)
            if jrow:
                item["job_progress"] = float(jrow.get("progress") or 0.0)
                item["job_stage"] = str(jrow.get("stage") or "")
                item["job_message"] = str(jrow.get("message") or "")
        item["detail"] = detail
        out_aid = str(item.get("output_asset_id") or "").strip()
        signed_url = ""
        if out_aid:
            asset = st.media_asset_get(owner_id, out_aid)
            if asset:
                signed_url = str(ml_mod.attach_signed_urls(dict(asset), owner_id).get("signed_url") or "")
        item["output_signed_url"] = signed_url
        items.append(item)
    return {"ok": True, "runs": items, "items": items, "total": len(items)}


@router.post("/autopilot/trigger")
async def trigger_autopilot_once(payload: AutopilotTriggerPayload, request: Request) -> Dict[str, Any]:
    """对指定录播分段或素材库视频立即执行一次完整的「自动判断 → AI 分析 → 自动 1080p 成片」。"""
    owner_id, _ = _require_owner(request)
    fp, meta = _resolve_owner_source_path(
        owner_id, asset_id=payload.asset_id, segment_id=payload.segment_id
    )
    sid = payload.segment_id or payload.asset_id or f"manual_{int(time.time())}"
    m = meta.get("meta") if isinstance(meta.get("meta"), dict) else {}
    anchor = payload.anchor or str(m.get("anchor") or m.get("title") or fp.stem)
    room_id = payload.room_id or str(m.get("room_id") or "")

    from ..auto_edit import get_autopilot

    ap = get_autopilot()
    ap.bind_loop(asyncio.get_running_loop())
    run_id = ap.schedule_segment(
        owner_id,
        segment_id=sid,
        file_path=str(fp),
        room_id=room_id,
        anchor=anchor,
        force=True,
    )
    if not run_id:
        raise HTTPException(status_code=409, detail="该分段当前已在自动剪辑队列中处理中")
    return {"ok": True, "run_id": run_id, "segment_id": sid}


@router.post("/autopilot/batch_trigger")
async def batch_trigger_autopilot(payload: AutopilotBatchTriggerPayload, request: Request) -> Dict[str, Any]:
    """批量将多个素材/录播分段一键投递到全自动 AI 剪辑流水线（免手动逐个操作）。"""
    owner_id, _ = _require_owner(request)
    if not payload.items:
        raise HTTPException(status_code=400, detail="请至少选择一个视频素材或录播分段")
    from ..auto_edit import get_autopilot
    ap = get_autopilot()
    ap.bind_loop(asyncio.get_running_loop())
    queued: List[Dict[str, Any]] = []
    skipped: List[Dict[str, Any]] = []
    for it in payload.items[:20]:
        try:
            fp, meta = _resolve_owner_source_path(owner_id, asset_id=it.asset_id, segment_id=it.segment_id)
            sid = it.segment_id or it.asset_id or f"batch_{int(time.time())}"
            m = meta.get("meta") if isinstance(meta.get("meta"), dict) else {}
            anchor = it.anchor or str(m.get("anchor") or m.get("title") or fp.stem)
            room_id = it.room_id or str(m.get("room_id") or "")
            rid = ap.schedule_segment(
                owner_id, segment_id=sid, file_path=str(fp),
                room_id=room_id, anchor=anchor, force=True,
            )
            if rid:
                queued.append({"run_id": rid, "segment_id": sid, "anchor": anchor})
            else:
                skipped.append({"segment_id": sid, "reason": "已在队列处理中"})
        except Exception as exc:
            skipped.append({"segment_id": it.segment_id or it.asset_id, "reason": str(exc)[:120]})
    return {"ok": True, "queued": queued, "skipped": skipped, "queued_count": len(queued)}


@router.post("/autopilot/scan_now")
async def scan_autopilot_now(request: Request) -> Dict[str, Any]:
    """立即执行一次全盘巡检（未处理录播分段 + 监控目录新视频 + 失败任务自动重试）。"""
    owner_id, _ = _require_owner(request)
    from ..auto_edit import get_autopilot
    ap = get_autopilot()
    ap.bind_loop(asyncio.get_running_loop())
    summary = await ap.scan_once(only_owner_id=owner_id)
    return {"ok": True, **summary}


@router.post("/autopilot/runs/{run_id}/retry")
async def retry_autopilot_run(
    run_id: str,
    request: Request,
    payload: Optional[AutopilotRetryPayload] = None,
) -> Dict[str, Any]:
    """一键重试失败或跳过的全自动剪辑流水线任务。"""
    owner_id, _ = _require_owner(request)
    st = store_mod.get_store()
    row = st.get_autopilot_run(run_id, owner_id=owner_id)
    if not row:
        raise HTTPException(status_code=404, detail="未找到该自动流水线记录")
    src_path = str(row.get("source_path") or "").strip()
    if not src_path or not Path(src_path).is_file():
        raise HTTPException(status_code=400, detail="原始视频文件已不存在，无法重试")
    if payload and payload.force_software is not None:
        st.upsert_autopilot_rule(owner_id, {"force_software": bool(payload.force_software)})
    from ..auto_edit import get_autopilot
    ap = get_autopilot()
    ap.bind_loop(asyncio.get_running_loop())
    new_rid = ap.schedule_segment(
        owner_id,
        segment_id=str(row.get("segment_id") or f"retry_{run_id[-6:]}"),
        file_path=src_path,
        room_id=str(row.get("room_id") or ""),
        anchor=str(row.get("anchor") or Path(src_path).stem),
        force=True,
    )
    if not new_rid:
        raise HTTPException(status_code=409, detail="该视频当前已在自动剪辑队列中处理中")
    return {"ok": True, "run_id": new_rid, "retried_from": run_id}


class PushProjectToPublishPayload(BaseModel):
    account_id: str = ""
    platform: str = "douyin"
    sku_code: str = ""
    title_override: str = ""
    topics: Optional[List[str]] = None


@router.get("/lanes/status")
async def get_auto_edit_lanes_status(request: Request) -> Dict[str, Any]:
    """查询 5 泳道 SQLite 租约调度器状态与常驻 Whisper ASR 模型池统计。"""
    owner_id, is_admin = _require_owner(request)
    from ..auto_edit import asr_pool as asr_pool_mod
    from ..auto_edit import lane_scheduler as lane_mod

    scope_owner = None if is_admin else owner_id
    return {
        "ok": True,
        "lanes": lane_mod.lanes_summary(owner_id=scope_owner),
        "asr_pool": asr_pool_mod.pool_stats(),
    }


@router.post("/projects/{project_id}/push_to_publish")
async def push_project_to_publish(
    project_id: str,
    payload: PushProjectToPublishPayload,
    request: Request,
) -> Dict[str, Any]:
    """将已渲染成片的自动剪辑工程一键推送至发布队列（附带标题、话题标签与可选商品 SKU）。"""
    owner_id, _ = _require_owner(request)
    from ..auto_edit import clip_publish_bridge as bridge_mod

    try:
        res = bridge_mod.push_project_to_publish_queue(
            owner_id=owner_id,
            project_id=project_id,
            account_id=payload.account_id,
            platform=payload.platform,
            sku_code=payload.sku_code,
            title_override=payload.title_override,
            topics=payload.topics,
        )
        return res
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc))
    except (ValueError, FileNotFoundError) as exc:
        raise HTTPException(status_code=400, detail=str(exc))
