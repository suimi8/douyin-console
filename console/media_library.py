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
import os
import re
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from . import store as store_mod
from .platforms import xhs_protocol, xhs_studio

REPO_ROOT = Path(__file__).resolve().parent.parent
MEDIA_ASSETS_ROOT = REPO_ROOT / "console" / "data" / "media_assets"

MAX_IMAGE_BYTES = 20 * 1024 * 1024    # 20 MB
MAX_VIDEO_BYTES = 200 * 1024 * 1024   # 200 MB

_SAFE_OWNER_RE = re.compile(r"[^a-zA-Z0-9._-]")
_ASSET_ID_RE = re.compile(r"^ma_[a-f0-9]{12,24}$")
_SHA256_RE = re.compile(r"^[a-f0-9]{64}$")
_ASSET_URL_RE = re.compile(r"^/api/media_assets/(ma_[a-f0-9]{12,24})/file(?:\?.*)?$")
_XHS_MEDIA_URL_RE = re.compile(r"^/api/platforms/xiaohongshu/media/(img_[a-f0-9]{8,32}\.[a-z0-9]{2,5})$")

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


def safe_owner_dir(owner_id: str) -> Path:
    safe = _SAFE_OWNER_RE.sub("_", (owner_id or "anon").strip())[:64] or "anon"
    d = (MEDIA_ASSETS_ROOT / safe).resolve()
    root = MEDIA_ASSETS_ROOT.resolve()
    if root not in d.parents and d != root:
        raise ValueError("非法租户目录")
    d.mkdir(parents=True, exist_ok=True)
    return d


def detect_media_kind_mime_ext(data: bytes, filename: str = "") -> Tuple[str, str, str]:
    """按文件魔数识别图片/视频，返回 ``(kind, mime, ext)``；非法文件抛出 ``ValueError``。"""
    if not data or len(data) < 12:
        raise ValueError("文件内容为空或已损坏")

    # 1) 图片魔数
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image", "image/png", ".png"
    if data[:3] == b"\xff\xd8\xff":
        return "image", "image/jpeg", ".jpg"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image", "image/gif", ".gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image", "image/webp", ".webp"

    # 2) 视频魔数
    # ISO BMFF (MP4 / MOV / M4V): bytes 4..8 == b'ftyp'
    if data[4:8] == b"ftyp":
        brand = data[8:12]
        ext_hint = Path(filename or "").suffix.lower()
        if brand in (b"qt  ",) or ext_hint == ".mov":
            return "video", "video/quicktime", ".mov"
        return "video", "video/mp4", ".mp4"
    # Matroska / WebM EBML header
    if data[:4] == b"\x1a\x45\xdf\xa3":
        if b"webm" in data[:64].lower() or Path(filename or "").suffix.lower() == ".webm":
            return "video", "video/webm", ".webm"
        return "video", "video/x-matroska", ".mkv"

    raise ValueError("不支持的媒体格式，仅允许 PNG / JPG / WebP / GIF 图片或 MP4 / MOV / WebM 视频")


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
    limit = MAX_VIDEO_BYTES if kind == "video" else MAX_IMAGE_BYTES
    if len(data) > limit:
        raise ValueError(
            f"{'视频' if kind == 'video' else '图片'}大小超过上限（最大 {limit // (1024 * 1024)} MB）"
        )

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
                        tmp = efp.with_suffix(efp.suffix + ".tmp")
                        tmp.write_bytes(data)
                        tmp.replace(efp)
                        try:
                            os.chmod(efp, 0o600)
                        except Exception:
                            pass

                    await asyncio.to_thread(_repair)
                return {**existing, "sha256": digest, "deduplicated": True}

        # 3) 全新素材：异步落盘并登记入库
        width, height = (0, 0)
        if kind == "image":
            try:
                width, height = await asyncio.to_thread(xhs_protocol.read_image_size, data)
            except Exception:
                width, height = (0, 0)

        asset_id = "ma_" + uuid.uuid4().hex[:16]
        fname = f"{asset_id}{ext}"
        out_path = (out_dir / fname).resolve()
        if out_dir not in out_path.parents:
            raise ValueError("非法文件路径")

        def _write() -> None:
            tmp = out_path.with_suffix(ext + ".tmp")
            tmp.write_bytes(data)
            tmp.replace(out_path)
            try:
                os.chmod(out_path, 0o600)
            except Exception:
                pass

        await asyncio.to_thread(_write)

        clean_title = (title or "").strip()
        if not clean_title:
            stem = Path(filename or "").stem.strip()
            clean_title = stem[:80] if stem else (f"视频素材 {asset_id[-6:]}" if kind == "video" else f"图片素材 {asset_id[-6:]}")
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
            duration_s=0.0,
            prompt=prompt,
            meta=meta or {},
            sha256=digest,
        )
        return {**inserted, "deduplicated": False}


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
    except Exception:
        pass
    return True
