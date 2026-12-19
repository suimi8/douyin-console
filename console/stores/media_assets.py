# -*- coding: utf-8 -*-
"""全平台统一媒体素材库（SHA-256 防重、检索、统计与增删改）。"""
from __future__ import annotations

import json
import time
from typing import Any, Dict, List, Optional

class MediaAssetsMixin:
    """全平台统一媒体素材库（SHA-256 防重、检索、统计与增删改）。"""

    # ------------------------------------------------------------ 全平台统一媒体素材库 (严格按 owner_id 隔离)
    @staticmethod
    def _row_to_media_asset(r: Dict[str, Any]) -> Dict[str, Any]:
        def _j(raw: Any, default: Any) -> Any:
            try:
                val = json.loads(raw or "")
                return val if isinstance(val, type(default)) else default
            except Exception:
                return default

        aid = str(r.get("id") or "")
        return {
            "id": aid,
            "owner_id": str(r.get("owner_id") or ""),
            "kind": str(r.get("kind") or "image"),
            "title": str(r.get("title") or ""),
            "tags": _j(r.get("tags_json"), []),
            "source": str(r.get("source") or "manual"),
            "source_platform": str(r.get("source_platform") or "global"),
            "file_name": str(r.get("file_name") or ""),
            "mime": str(r.get("mime") or "application/octet-stream"),
            "size_bytes": int(r.get("size_bytes") or 0),
            "width": int(r.get("width") or 0),
            "height": int(r.get("height") or 0),
            "duration_s": float(r.get("duration_s") or 0),
            "prompt": str(r.get("prompt") or ""),
            "meta": _j(r.get("meta_json"), {}),
            "sha256": str(r.get("sha256") or ""),
            "url": f"/api/media_assets/{aid}/file",
            "created_at": float(r.get("created_at") or 0),
        }

    def media_assets_list(
        self,
        owner_id: str,
        *,
        kind: str = "",
        source: str = "",
        category: str = "",
        platform: str = "",
        q: str = "",
        limit: int = 80,
        offset: int = 0,
    ) -> List[Dict[str, Any]]:
        oid = str(owner_id or "").strip()
        if not oid:
            return []
        conds = ["owner_id=?"]
        args: List[Any] = [oid]
        if kind in ("image", "video", "audio"):
            conds.append("kind=?")
            args.append(kind)
        if source.strip():
            conds.append("source=?")
            args.append(source.strip())
        cat = str(category or "").strip().lower()
        _ai_cond = "(file_name LIKE 'ai/%' OR source IN ('muse_image','muse_video','xhs_ai','xhs_cover','auto_edit','ai','ai_image','ai_video','ai_generated') OR source LIKE 'muse_%' OR source LIKE 'ai_%' OR source LIKE 'auto_edit%')"
        _rec_cond = "(file_name LIKE 'recording/%' OR source LIKE '%record%' OR source LIKE 'live_%')"
        if cat == "ai":
            conds.append(_ai_cond)
        elif cat == "recording":
            conds.append(_rec_cond)
        elif cat == "manual":
            conds.append(f"(file_name LIKE 'manual/%' OR (NOT {_ai_cond} AND NOT {_rec_cond}))")
        if platform.strip():
            conds.append("source_platform=?")
            args.append(platform.strip())
        if q.strip():
            like = f"%{q.strip()}%"
            conds.append("(title LIKE ? OR tags_json LIKE ? OR prompt LIKE ? OR file_name LIKE ?)")
            args.extend([like, like, like, like])
        lim = max(1, min(int(limit or 80), 200))
        off = max(0, int(offset or 0))
        sql = (
            "SELECT id, owner_id, kind, title, tags_json, source, source_platform, file_name, "
            "mime, size_bytes, width, height, duration_s, prompt, meta_json, sha256, created_at "
            f"FROM media_assets WHERE {' AND '.join(conds)} ORDER BY created_at DESC LIMIT ? OFFSET ?"
        )
        args.extend([lim, off])
        return [self._row_to_media_asset(r) for r in self.query(sql, tuple(args))]

    def media_assets_stats(self, owner_id: str) -> Dict[str, Any]:
        oid = str(owner_id or "").strip()
        empty_cats = {"ai": 0, "recording": 0, "manual": 0}
        if not oid:
            return {"total": 0, "images": 0, "videos": 0, "total_bytes": 0, "by_source": {}, "by_category": dict(empty_cats), "bytes_by_category": dict(empty_cats)}
        rows = self.query(
            "SELECT kind, source, file_name, COUNT(*) AS cnt, COALESCE(SUM(size_bytes), 0) AS bytes "
            "FROM media_assets WHERE owner_id=? GROUP BY kind, source, CASE "
            "WHEN file_name LIKE 'ai/%' THEN 'ai' "
            "WHEN file_name LIKE 'recording/%' THEN 'recording' "
            "WHEN file_name LIKE 'manual/%' THEN 'manual' ELSE '' END",
            (oid,),
        )
        images = 0
        videos = 0
        audios = 0
        total_bytes = 0
        by_source: Dict[str, int] = {}
        by_category: Dict[str, int] = dict(empty_cats)
        bytes_by_category: Dict[str, int] = dict(empty_cats)
        _ai_srcs = {"muse_image", "muse_video", "xhs_ai", "xhs_cover", "auto_edit", "ai", "ai_image", "ai_video", "ai_generated"}
        for r in rows:
            cnt = int(r.get("cnt") or 0)
            b = int(r.get("bytes") or 0)
            k = str(r.get("kind") or "image")
            src = str(r.get("source") or "manual")
            fn = str(r.get("file_name") or "").replace("\\", "/").lower()
            src_l = src.lower()
            if fn.startswith("ai/") or src_l in _ai_srcs or src_l.startswith(("muse_", "ai_", "auto_edit")):
                cat = "ai"
            elif fn.startswith("recording/") or "record" in src_l or src_l.startswith("live_"):
                cat = "recording"
            else:
                cat = "manual"
            if k == "video":
                videos += cnt
            elif k == "audio":
                audios += cnt
            else:
                images += cnt
            total_bytes += b
            by_source[src] = by_source.get(src, 0) + cnt
            by_category[cat] = by_category.get(cat, 0) + cnt
            bytes_by_category[cat] = bytes_by_category.get(cat, 0) + b
        return {
            "total": images + videos + audios,
            "images": images,
            "videos": videos,
            "audios": audios,
            "total_bytes": total_bytes,
            "by_source": by_source,
            "by_category": by_category,
            "bytes_by_category": bytes_by_category,
        }

    def media_asset_get(self, owner_id: str, asset_id: str) -> Optional[Dict[str, Any]]:
        oid = str(owner_id or "").strip()
        aid = str(asset_id or "").strip()
        if not oid or not aid:
            return None
        row = self.query_one(
            "SELECT id, owner_id, kind, title, tags_json, source, source_platform, file_name, "
            "mime, size_bytes, width, height, duration_s, prompt, meta_json, sha256, created_at "
            "FROM media_assets WHERE id=? AND owner_id=?",
            (aid, oid),
        )
        return self._row_to_media_asset(row) if row else None

    def media_asset_find_by_sha256(self, owner_id: str, sha256: str) -> Optional[Dict[str, Any]]:
        oid = str(owner_id or "").strip()
        digest = str(sha256 or "").strip().lower()
        if not oid or not digest:
            return None
        row = self.query_one(
            "SELECT id, owner_id, kind, title, tags_json, source, source_platform, file_name, "
            "mime, size_bytes, width, height, duration_s, prompt, meta_json, sha256, created_at "
            "FROM media_assets WHERE owner_id=? AND sha256=? ORDER BY created_at DESC LIMIT 1",
            (oid, digest),
        )
        return self._row_to_media_asset(row) if row else None

    def media_assets_find_by_sha256_batch(
        self, owner_id: str, hashes: List[str]
    ) -> Dict[str, Dict[str, Any]]:
        oid = str(owner_id or "").strip()
        clean = list(dict.fromkeys(str(h or "").strip().lower() for h in (hashes or []) if str(h or "").strip()))
        if not oid or not clean:
            return {}
        out: Dict[str, Dict[str, Any]] = {}
        # 分批查询，避免超长 IN 子句
        for i in range(0, len(clean), 50):
            chunk = clean[i : i + 50]
            placeholders = ",".join(["?"] * len(chunk))
            rows = self.query(
                "SELECT id, owner_id, kind, title, tags_json, source, source_platform, file_name, "
                "mime, size_bytes, width, height, duration_s, prompt, meta_json, sha256, created_at "
                f"FROM media_assets WHERE owner_id=? AND sha256 IN ({placeholders}) ORDER BY created_at DESC",
                tuple([oid] + chunk),
            )
            for r in rows:
                item = self._row_to_media_asset(r)
                h = item.get("sha256") or ""
                if h and h not in out:
                    out[h] = item
        return out

    def media_assets_list_unhashed_by_size(
        self, owner_id: str, size_bytes: int, limit: int = 20
    ) -> List[Dict[str, Any]]:
        oid = str(owner_id or "").strip()
        if not oid or int(size_bytes or 0) <= 0:
            return []
        rows = self.query(
            "SELECT id, owner_id, kind, title, tags_json, source, source_platform, file_name, "
            "mime, size_bytes, width, height, duration_s, prompt, meta_json, sha256, created_at "
            "FROM media_assets WHERE owner_id=? AND (sha256 IS NULL OR sha256='') AND size_bytes=? "
            "ORDER BY created_at DESC LIMIT ?",
            (oid, int(size_bytes), max(1, min(int(limit or 20), 50))),
        )
        return [self._row_to_media_asset(r) for r in rows]

    async def media_asset_set_sha256(self, owner_id: str, asset_id: str, sha256: str) -> None:
        oid = str(owner_id or "").strip()
        aid = str(asset_id or "").strip()
        digest = str(sha256 or "").strip().lower()
        if not oid or not aid or not digest:
            return
        await self.execute_write(
            "UPDATE media_assets SET sha256=? WHERE id=? AND owner_id=?",
            (digest, aid, oid),
        )

    async def media_asset_insert(
        self,
        owner_id: str,
        *,
        asset_id: str,
        kind: str,
        title: str,
        tags: Optional[List[str]],
        source: str,
        source_platform: str,
        file_name: str,
        mime: str,
        size_bytes: int,
        width: int = 0,
        height: int = 0,
        duration_s: float = 0.0,
        prompt: str = "",
        meta: Optional[Dict[str, Any]] = None,
        sha256: str = "",
    ) -> Dict[str, Any]:
        oid = str(owner_id or "").strip()
        now = time.time()
        await self.execute_write(
            "INSERT INTO media_assets"
            "(id, owner_id, kind, title, tags_json, source, source_platform, file_name, "
            "mime, size_bytes, width, height, duration_s, prompt, meta_json, sha256, created_at) "
            "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                asset_id,
                oid,
                kind if kind in ("video", "audio") else "image",
                str(title or "")[:120],
                json.dumps(tags or [], ensure_ascii=False),
                str(source or "manual")[:40],
                str(source_platform or "global")[:32],
                str(file_name),
                str(mime or "application/octet-stream")[:80],
                int(size_bytes or 0),
                int(width or 0),
                int(height or 0),
                float(duration_s or 0.0),
                str(prompt or "")[:1000],
                json.dumps(meta or {}, ensure_ascii=False),
                str(sha256 or "").strip().lower()[:64],
                now,
            ),
        )
        got = self.media_asset_get(oid, asset_id)
        return got or {"id": asset_id, "owner_id": oid, "sha256": str(sha256 or "").strip().lower(), "url": f"/api/media_assets/{asset_id}/file"}

    async def media_asset_update(
        self,
        owner_id: str,
        asset_id: str,
        *,
        title: Optional[str] = None,
        tags: Optional[List[str]] = None,
    ) -> Optional[Dict[str, Any]]:
        oid = str(owner_id or "").strip()
        aid = str(asset_id or "").strip()
        cur = self.media_asset_get(oid, aid)
        if not cur:
            return None
        new_title = cur["title"] if title is None else str(title).strip()[:120]
        new_tags = cur["tags"] if tags is None else [str(t).strip().lstrip("#") for t in tags if str(t).strip()][:15]
        await self.execute_write(
            "UPDATE media_assets SET title=?, tags_json=? WHERE id=? AND owner_id=?",
            (new_title, json.dumps(new_tags, ensure_ascii=False), aid, oid),
        )
        return self.media_asset_get(oid, aid)

    async def media_asset_delete(self, owner_id: str, asset_id: str) -> Optional[Dict[str, Any]]:
        oid = str(owner_id or "").strip()
        aid = str(asset_id or "").strip()
        cur = self.media_asset_get(oid, aid)
        if not cur:
            return None
        await self.execute_write(
            "DELETE FROM media_assets WHERE id=? AND owner_id=?",
            (aid, oid),
        )
        return cur

__all__ = [
    "MediaAssetsMixin",
]
