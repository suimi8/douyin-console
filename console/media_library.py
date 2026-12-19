# -*- coding: utf-8 -*-
"""全平台统一多租户媒体素材库底层服务（支持图片与视频，内置 SHA-256 去重与秒传）。

设计目标：
- **一次入库、全平台共享**：Muse 反代生成的图片/视频、小红书上传/AI 生图/文字封面、
  抖音上传的本地视频与图片，均写入同一个按 ``owner_id`` 严格隔离的租户媒体资产库；
- **全链路防重复上传（SHA-256 原子去重）**：
  - 所有素材按内容 ``sha256`` 归档并在租户内按 ``(owner_id, sha256)`` 串行加锁，
    避免并发上传或反复点击产生重复文件与重复数据库行；
  - 支持 ``check_existing_hashes`` 上传前预检，已存在素材零字节秒传复用；
  - 对历史上未写 ``sha256`` 的旧素材，在命中同字节大小时惰性补算哈希并回填，同样防重复；
- **安全与隔离**：
  - 所有文件经魔数校验（PNG/JPEG/WebP/GIF + MP4/MOV/M4V/WebM），拒绝伪装扩展名与脚本文件；
  - 物理路径固定落盘在 ``console/data/media_assets/<safe_owner_id>/<asset_id>.<ext>``；
  - 读取、删除、引用发布前全部执行 ``owner_id`` 强校验与目录逃逸防护；
- **向后兼容**：``resolve_any_media_for_owner`` 同时兼容统一素材库 ``/api/media_assets/<id>/file``、
  纯 ``asset_id``，以及小红书历史图库 ``/api/platforms/xiaohongshu/media/<file_id>``。
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import os
import re
import shutil
import subprocess
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote

from . import ffmpeg_utils
from . import store as store_mod
from . import user_auth as user_auth_mod
from .platforms import xhs_protocol, xhs_studio

REPO_ROOT = Path(__file__).resolve().parent.parent
MEDIA_ASSETS_ROOT = REPO_ROOT / "console" / "data" / "media_assets"

MAX_IMAGE_BYTES = 20 * 1024 * 1024    # 20 MB
MAX_AUDIO_BYTES = 50 * 1024 * 1024    # 50 MB
MAX_VIDEO_BYTES = 200 * 1024 * 1024   # 200 MB（浏览器直传视频上限）
MAX_LOCAL_ARCHIVE_VIDEO_BYTES = 2 * 1024 * 1024 * 1024  # 2 GB（本地 1080p 自动剪辑成片归档上限）

_SAFE_OWNER_RE = re.compile(r"[^a-zA-Z0-9._-]")
_ASSET_ID_RE = re.compile(r"^ma_[a-f0-9]{12,24}$")
_SHA256_RE = re.compile(r"^[a-f0-9]{64}$")
_ASSET_URL_RE = re.compile(r"^/api/media_assets/(ma_[a-f0-9]{12,24})/file(?:\?.*)?$")
_XHS_MEDIA_URL_RE = re.compile(r"^/api/platforms/xiaohongshu/media/(img_[a-f0-9]{8,32}\.[a-z0-9]{2,5})$")

ASSET_CATEGORIES = ("ai", "recording", "manual")
_AI_SOURCES = {"muse_image", "muse_video", "xhs_ai", "xhs_cover", "auto_edit", "ai", "ai_image", "ai_video", "ai_generated"}


def resolve_asset_category(source: str = "", category: str = "", file_name: str = "") -> str:
    """将素材归类为三大物理目录与逻辑分类：``ai``（AI素材）/ ``recording``（录像素材）/ ``manual``（手动上传）。"""
    c = str(category or "").strip().lower()
    if c in ASSET_CATEGORIES:
        return c
    fn = str(file_name or "").replace("\\", "/").strip().lower()
    for prefix in ASSET_CATEGORIES:
        if fn.startswith(f"{prefix}/"):
            return prefix
    src = str(source or "").strip().lower()
    if src in _AI_SOURCES or src.startswith(("muse_", "ai_", "auto_edit")):
        return "ai"
    if "record" in src or src.startswith("live_"):
        return "recording"
    return "manual"

# 按 (owner_id, sha256) 维度的并发写入锁，杜绝同一租户并发上传相同文件产生双份写入
_DEDUP_LOCKS: Dict[Tuple[str, str], asyncio.Lock] = {}


def _get_dedup_lock(owner_id: str, sha256: str) -> asyncio.Lock:
    key = (owner_id, sha256)
    lock = _DEDUP_LOCKS.get(key)
    if lock is None:
        # 温和清理空闲锁，防止长周期运行无界增长
        if len(_DEDUP_LOCKS) > 2048:
            idle = [k for k, lk in _DEDUP_LOCKS.items() if not lk.locked()]
            for k in idle[:1024]:
                _DEDUP_LOCKS.pop(k, None)
        lock = asyncio.Lock()
        _DEDUP_LOCKS[key] = lock
    return lock


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fp:
        while True:
            chunk = fp.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _read_head_bytes(path: Path, n: int = 64) -> bytes:
    with path.open("rb") as fp:
        return fp.read(n)


def sign_media_access(owner_id: str, asset_id: str, ttl_s: int = 3600) -> Dict[str, Any]:
    """为受租户隔离的媒体文件/封面生成有时效的 HMAC-SHA256 签名访问参数（供 <img>/<video> 直连）。"""
    uid = str(owner_id or "").strip()
    aid = str(asset_id or "").strip()
    exp = int(time.time()) + max(1, int(ttl_s))
    msg = f"media:{uid}:{aid}:{exp}".encode("utf-8")
    sig = hmac.new(user_auth_mod._get_secret_key(), msg, hashlib.sha256).hexdigest()
    return {"uid": uid, "exp": exp, "sig": sig}


def verify_media_access(owner_id: str, asset_id: str, exp: int, sig: str) -> bool:
    """校验媒体签名访问参数（严格校验过期时间与常量时间 HMAC 比对）。"""
    uid = str(owner_id or "").strip()
    aid = str(asset_id or "").strip()
    sig_s = str(sig or "").strip()
    if not uid or not aid or not sig_s:
        return False
    try:
        exp_i = int(exp)
    except (TypeError, ValueError):
        return False
    if exp_i <= time.time():
        return False
    msg = f"media:{uid}:{aid}:{exp_i}".encode("utf-8")
    expected = hmac.new(user_auth_mod._get_secret_key(), msg, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, sig_s)


def attach_signed_urls(item: Dict[str, Any], owner_id: str, ttl_s: int = 3600) -> Dict[str, Any]:
    """返回素材记录副本并附加短期签名播放/预览 URL 与标准化分类 ``category``。"""
    out = dict(item)
    meta = out.get("meta") if isinstance(out.get("meta"), dict) else {}
    out["category"] = resolve_asset_category(
        str(out.get("source") or ""),
        str(out.get("category") or meta.get("category") or ""),
        str(out.get("file_name") or ""),
    )
    aid = str(out.get("id") or "").strip()
    uid = str(owner_id or "").strip()
    if aid and uid:
        signed = sign_media_access(uid, aid, ttl_s=ttl_s)
        qs = f"uid={quote(uid, safe='')}&exp={signed['exp']}&sig={signed['sig']}"
        out["signed_url"] = f"/api/media_assets/{aid}/file?{qs}"
        if out.get("kind") == "video":
            out["poster_url"] = f"/api/media_assets/{aid}/poster?{qs}"
    return out


def safe_owner_dir(owner_id: str) -> Path:
    safe = _SAFE_OWNER_RE.sub("_", (owner_id or "anon").strip())[:64] or "anon"
    d = (MEDIA_ASSETS_ROOT / safe).resolve()
    root = MEDIA_ASSETS_ROOT.resolve()
    if root not in d.parents and d != root:
        raise ValueError("非法租户目录")
    d.mkdir(parents=True, exist_ok=True)
    return d


def detect_media_kind_mime_ext(data: bytes, filename: str = "") -> Tuple[str, str, str]:
    """按文件魔数识别图片/视频/音频，返回 ``(kind, mime, ext)``；非法文件抛出 ``ValueError``。"""
    if not data or len(data) < 12:
        raise ValueError("文件内容为空或已损坏")

    ext_hint = Path(filename or "").suffix.lower()

    # 1) 图片魔数
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image", "image/png", ".png"
    if data[:3] == b"\xff\xd8\xff":
        return "image", "image/jpeg", ".jpg"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image", "image/gif", ".gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image", "image/webp", ".webp"

    # 2) 视频 / ISO BMFF 容器魔数
    # ISO BMFF (MP4 / MOV / M4V / M4A): bytes 4..8 == b'ftyp'
    if data[4:8] == b"ftyp":
        brand = data[8:12]
        if brand in (b"M4A ", b"M4B ", b"M4P ") or ext_hint in (".m4a", ".m4b", ".aac"):
            return "audio", "audio/mp4", ".m4a"
        if brand in (b"qt  ",) or ext_hint == ".mov":
            return "video", "video/quicktime", ".mov"
        return "video", "video/mp4", ".mp4"
    # Matroska / WebM EBML header
    if data[:4] == b"\x1a\x45\xdf\xa3":
        if b"webm" in data[:64].lower() or ext_hint == ".webm":
            return "video", "video/webm", ".webm"
        return "video", "video/x-matroska", ".mkv"

    # 3) 音频魔数（MP3/ID3/MPEG sync、ADTS AAC、WAV、OGG、FLAC）
    if data[:4] == b"RIFF" and data[8:12] == b"WAVE":
        return "audio", "audio/wav", ".wav"
    if data[:4] == b"fLaC":
        return "audio", "audio/flac", ".flac"
    if data[:4] == b"OggS":
        return "audio", "audio/ogg", ".ogg"
    if data[:3] == b"ID3":
        return "audio", "audio/mpeg", ".mp3"
    # ADTS AAC sync word: 0xFFF0 / 0xFFF1 / 0xFFF8 / 0xFFF9 (layer bits == 00)
    if data[0] == 0xFF and (data[1] & 0xF6) == 0xF0:
        return "audio", "audio/aac", ".aac"
    # MPEG Audio frame sync (MP3/MP2/MP1): 11-bit sync, valid version (!= 01), valid layer (!= 00)
    if data[0] == 0xFF and (data[1] & 0xE0) == 0xE0:
        mpeg_ver = (data[1] >> 3) & 0x03
        layer = (data[1] >> 1) & 0x03
        if mpeg_ver != 0x01 and layer != 0x00:
            return "audio", "audio/mpeg", ".mp3"

    raise ValueError(
        "不支持的媒体格式，仅允许 PNG / JPG / WebP / GIF 图片、MP4 / MOV / WebM 视频或 MP3 / WAV / M4A / AAC / OGG / FLAC 音频"
    )


async def check_existing_hashes(owner_id: str, hashes: List[str]) -> Dict[str, Dict[str, Any]]:
    """按 ``owner_id`` 严格隔离批量检查已入库素材 SHA-256，用于前端上传前零流量秒传去重。"""
    clean = [
        h.strip().lower()
        for h in (hashes or [])
        if isinstance(h, str) and _SHA256_RE.fullmatch(h.strip().lower())
    ]
    if not clean:
        return {}
    st = store_mod.get_store()
    found = st.media_assets_find_by_sha256_batch(owner_id, clean)
    if not found:
        return {}
    out_dir = safe_owner_dir(owner_id)
    verified: Dict[str, Dict[str, Any]] = {}
    for digest, item in found.items():
        fname = str(item.get("file_name") or "").strip()
        if not fname:
            continue
        fp = (out_dir / fname).resolve()
        if out_dir in fp.parents and fp.is_file():
            verified[digest] = {**item, "deduplicated": True}
    return verified


async def save_media_asset(
    owner_id: str,
    data: bytes,
    filename: str = "",
    *,
    title: str = "",
    tags: Optional[List[str]] = None,
    source: str = "manual",
    source_platform: str = "global",
    prompt: str = "",
    meta: Optional[Dict[str, Any]] = None,
    sha256: str = "",
) -> Dict[str, Any]:
    """校验字节魔数、SHA-256 租户内去重、安全写入租户目录并登记到 ``media_assets`` 表。"""
    kind, mime, ext = detect_media_kind_mime_ext(data, filename)
    if kind == "video":
        limit, label = MAX_VIDEO_BYTES, "视频"
    elif kind == "audio":
        limit, label = MAX_AUDIO_BYTES, "音频"
    else:
        limit, label = MAX_IMAGE_BYTES, "图片"
    if len(data) > limit:
        raise ValueError(f"{label}大小超过上限（最大 {limit // (1024 * 1024)} MB）")

    digest = (sha256 or "").strip().lower()
    if not _SHA256_RE.fullmatch(digest):
        digest = await asyncio.to_thread(_sha256_bytes, data)

    st = store_mod.get_store()
    out_dir = safe_owner_dir(owner_id)
    lock = _get_dedup_lock(owner_id, digest)

    async with lock:
        # 1) 优先按 sha256 精确命中同租户已有素材（零重复落盘、零重复入库）
        existing = st.media_asset_find_by_sha256(owner_id, digest)

        # 2) 兼容老数据：对 sha256 为空且字节数相同的历史素材惰性回填哈希并判重
        if not existing:
            candidates = st.media_assets_list_unhashed_by_size(owner_id, len(data), limit=20)
            for cand in candidates:
                cfname = str(cand.get("file_name") or "").strip()
                if not cfname:
                    continue
                cfp = (out_dir / cfname).resolve()
                if out_dir not in cfp.parents or not cfp.is_file():
                    continue
                try:
                    c_digest = await asyncio.to_thread(_sha256_file, cfp)
                except Exception:
                    continue
                await st.media_asset_set_sha256(owner_id, cand["id"], c_digest)
                if c_digest == digest:
                    cand["sha256"] = c_digest
                    existing = cand
                    break

        if existing:
            efname = str(existing.get("file_name") or "").strip()
            efp = (out_dir / efname).resolve() if efname else None
            if efp is not None and out_dir in efp.parents:
                if not efp.is_file():
                    # 若物理文件曾意外缺失，自动修复写回，避免返回失效链接
                    def _repair() -> None:
                        efp.parent.mkdir(parents=True, exist_ok=True)
                        tmp = efp.with_suffix(efp.suffix + ".tmp")
                        tmp.write_bytes(data)
                        tmp.replace(efp)
                        try:
                            os.chmod(efp, 0o600)
                        except Exception:
                            pass

                    await asyncio.to_thread(_repair)
                cat_ex = resolve_asset_category(str(existing.get("source") or ""), str((existing.get("meta") or {}).get("category") or ""), efname)
                return {**existing, "category": cat_ex, "sha256": digest, "deduplicated": True}

        # 3) 全新素材：按分类（ai / recording / manual）异步落盘并登记入库
        width, height = (0, 0)
        duration_s = 0.0
        if kind == "image":
            try:
                width, height = await asyncio.to_thread(xhs_protocol.read_image_size, data)
            except Exception:
                width, height = (0, 0)

        cat = resolve_asset_category(source, str((meta or {}).get("category") or ""))
        asset_id = "ma_" + uuid.uuid4().hex[:16]
        fname = f"{cat}/{asset_id}{ext}"
        out_path = (out_dir / fname).resolve()
        if out_dir not in out_path.parents:
            raise ValueError("非法文件路径")

        def _write() -> None:
            out_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = out_path.with_suffix(ext + ".tmp")
            tmp.write_bytes(data)
            tmp.replace(out_path)
            try:
                os.chmod(out_path, 0o600)
            except Exception:
                pass

        await asyncio.to_thread(_write)

        if kind in ("video", "audio"):
            try:
                probed = await asyncio.to_thread(ffmpeg_utils.probe_media, out_path)
                if probed.get("ok"):
                    if kind == "video":
                        width = int(probed.get("width") or 0)
                        height = int(probed.get("height") or 0)
                    duration_s = float(probed.get("duration_s") or 0.0)
            except Exception:
                width, height, duration_s = (0, 0, 0.0)

        clean_title = (title or "").strip()
        if not clean_title:
            stem = Path(filename or "").stem.strip()
            default_label = "视频素材" if kind == "video" else ("音频素材" if kind == "audio" else "图片素材")
            clean_title = stem[:80] if stem else f"{default_label} {asset_id[-6:]}"
        clean_tags = [str(t).strip().lstrip("#") for t in (tags or []) if str(t).strip()][:15]

        inserted = await st.media_asset_insert(
            owner_id,
            asset_id=asset_id,
            kind=kind,
            title=clean_title,
            tags=clean_tags,
            source=source,
            source_platform=source_platform,
            file_name=fname,
            mime=mime,
            size_bytes=len(data),
            width=width,
            height=height,
            duration_s=duration_s,
            prompt=prompt,
            meta={**(meta or {}), "category": cat},
            sha256=digest,
        )
        return {**inserted, "category": cat, "deduplicated": False}


async def save_media_asset_from_file(
    owner_id: str,
    temp_path: Path,
    filename: str = "",
    *,
    sha256: str = "",
    size_bytes: int = 0,
    title: str = "",
    tags: Optional[List[str]] = None,
    source: str = "manual",
    source_platform: str = "global",
    prompt: str = "",
    meta: Optional[Dict[str, Any]] = None,
    max_bytes: Optional[int] = None,
) -> Dict[str, Any]:
    """零全量内存缓冲版本：直接从流式落盘的临时文件校验魔数、按 SHA-256 去重并原子归档入库。"""
    src_path = Path(temp_path)
    if not src_path.is_file():
        raise ValueError("上传临时文件不存在")
    actual_size = int(size_bytes) if int(size_bytes or 0) > 0 else src_path.stat().st_size
    if actual_size <= 0:
        raise ValueError("文件内容为空或已损坏")

    head = await asyncio.to_thread(_read_head_bytes, src_path, 64)
    kind, mime, ext = detect_media_kind_mime_ext(head, filename)
    if kind == "video":
        limit, label = (int(max_bytes) if max_bytes and max_bytes > 0 else MAX_VIDEO_BYTES), "视频"
    elif kind == "audio":
        limit, label = (int(max_bytes) if max_bytes and max_bytes > 0 else MAX_AUDIO_BYTES), "音频"
    else:
        limit, label = (int(max_bytes) if max_bytes and max_bytes > 0 else MAX_IMAGE_BYTES), "图片"
    if actual_size > limit:
        raise ValueError(f"{label}大小超过上限（最大 {limit // (1024 * 1024)} MB）")

    digest = (sha256 or "").strip().lower()
    if not _SHA256_RE.fullmatch(digest):
        digest = await asyncio.to_thread(_sha256_file, src_path)

    st = store_mod.get_store()
    out_dir = safe_owner_dir(owner_id)
    lock = _get_dedup_lock(owner_id, digest)

    def _move_file(src: Path, dst: Path) -> None:
        dst.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.replace(str(src), str(dst))
        except OSError:
            shutil.move(str(src), str(dst))
        try:
            os.chmod(dst, 0o600)
        except Exception:
            pass

    def _unlink_silent(p: Path) -> None:
        try:
            if p.is_file():
                p.unlink()
        except OSError:
            pass

    async with lock:
        existing = st.media_asset_find_by_sha256(owner_id, digest)

        if not existing:
            candidates = st.media_assets_list_unhashed_by_size(owner_id, actual_size, limit=20)
            for cand in candidates:
                cfname = str(cand.get("file_name") or "").strip()
                if not cfname:
                    continue
                cfp = (out_dir / cfname).resolve()
                if out_dir not in cfp.parents or not cfp.is_file():
                    continue
                try:
                    c_digest = await asyncio.to_thread(_sha256_file, cfp)
                except Exception:
                    continue
                await st.media_asset_set_sha256(owner_id, cand["id"], c_digest)
                if c_digest == digest:
                    cand["sha256"] = c_digest
                    existing = cand
                    break

        if existing:
            efname = str(existing.get("file_name") or "").strip()
            efp = (out_dir / efname).resolve() if efname else None
            if efp is not None and out_dir in efp.parents:
                if not efp.is_file():
                    await asyncio.to_thread(_move_file, src_path, efp)
                else:
                    await asyncio.to_thread(_unlink_silent, src_path)
                cat_ex = resolve_asset_category(str(existing.get("source") or ""), str((existing.get("meta") or {}).get("category") or ""), efname)
                return {**existing, "category": cat_ex, "sha256": digest, "deduplicated": True}

        width, height = (0, 0)
        duration_s = 0.0
        if kind == "image":
            try:
                img_bytes = await asyncio.to_thread(src_path.read_bytes)
                width, height = await asyncio.to_thread(xhs_protocol.read_image_size, img_bytes)
            except Exception:
                width, height = (0, 0)

        cat = resolve_asset_category(source, str((meta or {}).get("category") or ""))
        asset_id = "ma_" + uuid.uuid4().hex[:16]
        fname = f"{cat}/{asset_id}{ext}"
        out_path = (out_dir / fname).resolve()
        if out_dir not in out_path.parents:
            raise ValueError("非法文件路径")

        await asyncio.to_thread(_move_file, src_path, out_path)

        if kind in ("video", "audio"):
            try:
                probed = await asyncio.to_thread(ffmpeg_utils.probe_media, out_path)
                if probed.get("ok"):
                    if kind == "video":
                        width = int(probed.get("width") or 0)
                        height = int(probed.get("height") or 0)
                    duration_s = float(probed.get("duration_s") or 0.0)
            except Exception:
                width, height, duration_s = (0, 0, 0.0)

        clean_title = (title or "").strip()
        if not clean_title:
            stem = Path(filename or "").stem.strip()
            default_label = "视频素材" if kind == "video" else ("音频素材" if kind == "audio" else "图片素材")
            clean_title = stem[:80] if stem else f"{default_label} {asset_id[-6:]}"
        clean_tags = [str(t).strip().lstrip("#") for t in (tags or []) if str(t).strip()][:15]

        try:
            inserted = await st.media_asset_insert(
                owner_id,
                asset_id=asset_id,
                kind=kind,
                title=clean_title,
                tags=clean_tags,
                source=source,
                source_platform=source_platform,
                file_name=fname,
                mime=mime,
                size_bytes=actual_size,
                width=width,
                height=height,
                duration_s=duration_s,
                prompt=prompt,
                meta={**(meta or {}), "category": cat},
                sha256=digest,
            )
        except Exception:
            await asyncio.to_thread(_unlink_silent, out_path)
            raise
        return {**inserted, "category": cat, "deduplicated": False}


def _find_ffmpeg_bin() -> Optional[str]:
    return ffmpeg_utils.find_ffmpeg()


async def ensure_video_poster(owner_id: str, asset_id: str) -> Optional[Path]:
    """为视频素材按需提取并缓存首帧 JPEG 缩略图（``<asset_id>.poster.jpg``）。"""
    meta, video_fp = resolve_asset_path(owner_id, asset_id)
    if str(meta.get("kind") or "") != "video":
        return None
    aid = str(meta.get("id") or asset_id).strip()
    out_dir = safe_owner_dir(owner_id)
    poster_fp = (out_dir / f"{aid}.poster.jpg").resolve()
    if out_dir not in poster_fp.parents:
        raise ValueError("非法封面路径")
    if poster_fp.is_file() and poster_fp.stat().st_size > 0:
        return poster_fp

    ffmpeg_bin = _find_ffmpeg_bin()
    if not ffmpeg_bin:
        return None

    def _extract() -> Optional[Path]:
        if poster_fp.is_file() and poster_fp.stat().st_size > 0:
            return poster_fp
        tmp_fp = out_dir / f"{aid}.poster.{uuid.uuid4().hex[:8]}.tmp.jpg"
        cflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        try:
            for seek in ("00:00:00.5", "00:00:00"):
                cmd = [
                    ffmpeg_bin,
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-ss",
                    seek,
                    "-i",
                    str(video_fp),
                    "-vframes",
                    "1",
                    "-vf",
                    "scale=480:-2",
                    "-q:v",
                    "4",
                    "-y",
                    str(tmp_fp),
                ]
                try:
                    res = subprocess.run(
                        cmd,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        timeout=15,
                        creationflags=cflags,
                        check=False,
                    )
                except subprocess.TimeoutExpired:
                    return None
                if res.returncode == 0 and tmp_fp.is_file() and tmp_fp.stat().st_size > 0:
                    os.replace(str(tmp_fp), str(poster_fp))
                    try:
                        os.chmod(poster_fp, 0o600)
                    except Exception:
                        pass
                    return poster_fp
            return None
        except Exception:
            return None
        finally:
            try:
                if tmp_fp.is_file():
                    tmp_fp.unlink()
            except OSError:
                pass

    return await asyncio.to_thread(_extract)


def resolve_asset_path(owner_id: str, asset_id: str) -> Tuple[Dict[str, Any], Path]:
    """按 ``owner_id + asset_id`` 严格解析素材元数据与本机绝对路径。"""
    aid = (asset_id or "").strip()
    if not _ASSET_ID_RE.fullmatch(aid):
        raise ValueError(f"非法素材 ID：{aid}")
    meta = store_mod.get_store().media_asset_get(owner_id, aid)
    if not meta:
        raise FileNotFoundError("素材不存在或无权访问")
    out_dir = safe_owner_dir(owner_id)
    fp = (out_dir / meta["file_name"]).resolve()
    if out_dir not in fp.parents or not fp.is_file():
        raise FileNotFoundError("素材物理文件缺失")
    return meta, fp


def resolve_any_media_for_owner(owner_id: str, ref: str) -> Tuple[str, Path]:
    """统一解析任意受支持的素材引用，返回 ``(kind, Path)``（严格隔离在当前 ``owner_id``）。

    支持：
    - ``ma_xxxxxxxxxxxxxxxx``
    - ``/api/media_assets/ma_xxxxxxxxxxxxxxxx/file``
    - ``/api/platforms/xiaohongshu/media/img_xxx.png``
    - ``img_xxx.png``
    """
    s = (ref or "").strip()
    if not s:
        raise ValueError("素材引用不能为空")
    m_url = _ASSET_URL_RE.match(s)
    if m_url:
        meta, fp = resolve_asset_path(owner_id, m_url.group(1))
        return str(meta.get("kind") or "image"), fp
    if _ASSET_ID_RE.fullmatch(s):
        meta, fp = resolve_asset_path(owner_id, s)
        return str(meta.get("kind") or "image"), fp
    m_xhs = _XHS_MEDIA_URL_RE.match(s)
    if m_xhs:
        return "image", xhs_studio.resolve_tenant_image_path(owner_id, m_xhs.group(1))
    return "image", xhs_studio.resolve_tenant_image_path(owner_id, s)


async def delete_media_asset(owner_id: str, asset_id: str) -> bool:
    aid = (asset_id or "").strip()
    if not _ASSET_ID_RE.fullmatch(aid):
        raise ValueError(f"非法素材 ID：{aid}")
    removed = await store_mod.get_store().media_asset_delete(owner_id, aid)
    if not removed:
        return False
    try:
        out_dir = safe_owner_dir(owner_id)
        fp = (out_dir / removed["file_name"]).resolve()
        if out_dir in fp.parents and fp.is_file():
            await asyncio.to_thread(fp.unlink)
        poster_fp = (out_dir / f"{aid}.poster.jpg").resolve()
        if out_dir in poster_fp.parents and poster_fp.is_file():
            await asyncio.to_thread(poster_fp.unlink)
    except Exception:
        pass
    return True
