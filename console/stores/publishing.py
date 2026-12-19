# -*- coding: utf-8 -*-
"""小红书创作工坊/生图服务/草稿/发布历史与抖音草稿/发布历史。"""
from __future__ import annotations

import json
import time
import uuid
from typing import Any, Dict, List, Optional, Sequence

class PublishingMixin:
    """小红书创作工坊/生图服务/草稿/发布历史与抖音草稿/发布历史。"""

    # ------------------------------------------------------------ 小红书创作工坊 & 发布历史 (按 owner_id 隔离)
    def xhs_ideas_list(
        self, owner_id: str, *, status: Optional[str] = None, limit: int = 200
    ) -> List[Dict[str, Any]]:
        oid = str(owner_id or "").strip()
        if not oid:
            return []
        lim = max(1, min(int(limit or 200), 500))
        if status and status in ("new", "used", "published"):
            rows = self.query(
                "SELECT id, owner_id, domain, style, title, hook, points_json, tags_json, status, created_at "
                "FROM xhs_ideas WHERE owner_id=? AND status=? ORDER BY created_at DESC LIMIT ?",
                (oid, status, lim),
            )
        else:
            rows = self.query(
                "SELECT id, owner_id, domain, style, title, hook, points_json, tags_json, status, created_at "
                "FROM xhs_ideas WHERE owner_id=? ORDER BY created_at DESC LIMIT ?",
                (oid, lim),
            )
        out: List[Dict[str, Any]] = []
        for r in rows:
            try:
                pts = json.loads(r.get("points_json") or "[]")
            except Exception:
                pts = []
            try:
                tags = json.loads(r.get("tags_json") or "[]")
            except Exception:
                tags = []
            out.append(
                {
                    "id": str(r.get("id") or ""),
                    "owner_id": str(r.get("owner_id") or ""),
                    "domain": str(r.get("domain") or ""),
                    "style": str(r.get("style") or ""),
                    "title": str(r.get("title") or ""),
                    "hook": str(r.get("hook") or ""),
                    "points": pts if isinstance(pts, list) else [],
                    "tags": tags if isinstance(tags, list) else [],
                    "status": str(r.get("status") or "new"),
                    "created_at": float(r.get("created_at") or 0),
                }
            )
        return out

    async def xhs_ideas_insert_many(
        self, owner_id: str, ideas: Sequence[Dict[str, Any]]
    ) -> int:
        oid = str(owner_id or "").strip()
        if not oid or not ideas:
            return 0
        now = time.time()
        inserted = 0
        for it in ideas:
            iid = str(it.get("id") or ("i" + uuid.uuid4().hex[:10]))
            await self.execute_write(
                "INSERT OR REPLACE INTO xhs_ideas"
                "(id, owner_id, domain, style, title, hook, points_json, tags_json, status, created_at) "
                "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    iid,
                    oid,
                    str(it.get("domain") or "")[:80],
                    str(it.get("style") or "")[:40],
                    str(it.get("title") or "")[:80],
                    str(it.get("hook") or "")[:200],
                    json.dumps(it.get("points") or [], ensure_ascii=False),
                    json.dumps(it.get("tags") or [], ensure_ascii=False),
                    str(it.get("status") or "new"),
                    float(it.get("created_at") or now),
                ),
            )
            inserted += 1
        return inserted

    async def xhs_ideas_mark(
        self, owner_id: str, idea_id: str, status: str
    ) -> bool:
        oid = str(owner_id or "").strip()
        iid = str(idea_id or "").strip()
        st = status if status in ("new", "used", "published") else "used"
        row = self.query_one(
            "SELECT id FROM xhs_ideas WHERE id=? AND owner_id=?",
            (iid, oid),
        )
        if not row:
            return False
        await self.execute_write(
            "UPDATE xhs_ideas SET status=? WHERE id=? AND owner_id=?",
            (st, iid, oid),
        )
        return True

    async def xhs_ideas_delete(self, owner_id: str, idea_id: str) -> bool:
        oid = str(owner_id or "").strip()
        iid = str(idea_id or "").strip()
        row = self.query_one(
            "SELECT id FROM xhs_ideas WHERE id=? AND owner_id=?",
            (iid, oid),
        )
        if not row:
            return False
        await self.execute_write(
            "DELETE FROM xhs_ideas WHERE id=? AND owner_id=?",
            (iid, oid),
        )
        return True

    async def xhs_publish_history_add(
        self,
        owner_id: str,
        *,
        account_id: str = "",
        title: str = "",
        content: str = "",
        tags: Optional[List[str]] = None,
        images: Optional[List[str]] = None,
        visibility: str = "公开可见",
        is_original: bool = True,
        schedule_at: str = "",
        via: str = "protocol",
        ok: bool = False,
        note_id: str = "",
        share_link: str = "",
        detail: str = "",
    ) -> Dict[str, Any]:
        oid = str(owner_id or "").strip()
        rid = "pub_" + uuid.uuid4().hex[:12]
        now = time.time()
        await self.execute_write(
            "INSERT INTO xhs_publish_history"
            "(id, owner_id, account_id, title, content, tags_json, images_json, visibility, "
            "is_original, schedule_at, via, ok, note_id, share_link, detail, created_at) "
            "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                rid,
                oid,
                str(account_id or ""),
                str(title or "")[:100],
                str(content or "")[:2000],
                json.dumps(tags or [], ensure_ascii=False),
                json.dumps(images or [], ensure_ascii=False),
                str(visibility or "公开可见")[:32],
                1 if is_original else 0,
                str(schedule_at or "")[:40],
                str(via or "protocol")[:24],
                1 if ok else 0,
                str(note_id or "")[:64],
                str(share_link or "")[:300],
                str(detail or "")[:500],
                now,
            ),
        )
        return {
            "id": rid,
            "owner_id": oid,
            "account_id": str(account_id or ""),
            "title": str(title or "")[:100],
            "visibility": str(visibility or "公开可见")[:32],
            "is_original": bool(is_original),
            "schedule_at": str(schedule_at or ""),
            "via": str(via or "protocol"),
            "ok": bool(ok),
            "note_id": str(note_id or ""),
            "share_link": str(share_link or ""),
            "detail": str(detail or ""),
            "created_at": now,
        }

    def xhs_publish_history_list(
        self, owner_id: str, *, limit: int = 50
    ) -> List[Dict[str, Any]]:
        oid = str(owner_id or "").strip()
        if not oid:
            return []
        lim = max(1, min(int(limit or 50), 200))
        rows = self.query(
            "SELECT id, owner_id, account_id, title, content, tags_json, images_json, "
            "visibility, is_original, schedule_at, via, ok, note_id, share_link, detail, created_at "
            "FROM xhs_publish_history WHERE owner_id=? ORDER BY created_at DESC LIMIT ?",
            (oid, lim),
        )
        out: List[Dict[str, Any]] = []
        for r in rows:
            try:
                tags = json.loads(r.get("tags_json") or "[]")
            except Exception:
                tags = []
            try:
                imgs = json.loads(r.get("images_json") or "[]")
            except Exception:
                imgs = []
            out.append(
                {
                    "id": str(r.get("id") or ""),
                    "owner_id": str(r.get("owner_id") or ""),
                    "account_id": str(r.get("account_id") or ""),
                    "title": str(r.get("title") or ""),
                    "content": str(r.get("content") or ""),
                    "tags": tags if isinstance(tags, list) else [],
                    "images": imgs if isinstance(imgs, list) else [],
                    "visibility": str(r.get("visibility") or ""),
                    "is_original": bool(r.get("is_original", 1)),
                    "schedule_at": str(r.get("schedule_at") or ""),
                    "via": str(r.get("via") or "protocol"),
                    "ok": bool(r.get("ok", 0)),
                    "note_id": str(r.get("note_id") or ""),
                    "share_link": str(r.get("share_link") or ""),
                    "detail": str(r.get("detail") or ""),
                    "created_at": float(r.get("created_at") or 0),
                }
            )
        return out

    # ------------------------------------------------------------ 小红书生图服务配置 (按 owner_id 隔离 + Key 密文落库)
    def xhs_image_services_list(
        self, owner_id: str, *, include_secret: bool = False
    ) -> List[Dict[str, Any]]:
        oid = str(owner_id or "").strip()
        if not oid:
            return []
        rows = self.query(
            "SELECT id, owner_id, name, protocol, base_url, api_key_enc, api_key_mask, "
            "model, size, ref_image, is_default, created_at, updated_at "
            "FROM xhs_image_services WHERE owner_id=? "
            "ORDER BY is_default DESC, updated_at DESC",
            (oid,),
        )
        box = None
        if include_secret:
            try:
                from ..cryptobox import get_box

                box = get_box()
            except Exception:
                box = None
        out: List[Dict[str, Any]] = []
        for r in rows:
            sid = str(r.get("id") or "")
            item: Dict[str, Any] = {
                "id": sid,
                "owner_id": str(r.get("owner_id") or ""),
                "name": str(r.get("name") or "生图服务"),
                "protocol": str(r.get("protocol") or ""),
                "base_url": str(r.get("base_url") or ""),
                "api_key_masked": str(r.get("api_key_mask") or ""),
                "has_api_key": bool(r.get("api_key_enc")),
                "model": str(r.get("model") or ""),
                "size": str(r.get("size") or ""),
                "ref_image": str(r.get("ref_image") or ""),
                "is_default": bool(r.get("is_default", 0)),
                "created_at": float(r.get("created_at") or 0),
                "updated_at": float(r.get("updated_at") or 0),
            }
            if include_secret and box is not None and r.get("api_key_enc"):
                try:
                    item["api_key"] = box.open(str(r["api_key_enc"]), f"xhs_img:{sid}")
                except Exception:
                    item["api_key"] = ""
            elif include_secret:
                item["api_key"] = ""
            out.append(item)
        return out

    def xhs_image_service_get(
        self, owner_id: str, service_id: str, *, include_secret: bool = False
    ) -> Optional[Dict[str, Any]]:
        sid = str(service_id or "").strip()
        for item in self.xhs_image_services_list(owner_id, include_secret=include_secret):
            if item["id"] == sid:
                return item
        return None

    async def xhs_image_service_upsert(
        self,
        owner_id: str,
        *,
        service_id: Optional[str] = None,
        name: str = "生图服务",
        protocol: str = "",
        base_url: str = "",
        api_key: str = "",
        model: str = "",
        size: str = "",
        ref_image: str = "",
    ) -> Dict[str, Any]:
        from ..cryptobox import get_box, mask_secret

        oid = str(owner_id or "").strip()
        now = time.time()
        box = get_box()
        sid = (service_id or "").strip()

        if sid:
            existing = self.query_one(
                "SELECT id, api_key_enc, api_key_mask, is_default, created_at "
                "FROM xhs_image_services WHERE id=? AND owner_id=?",
                (sid, oid),
            )
            if not existing:
                raise KeyError("生图服务不存在或无权操作")
            if (api_key or "").strip():
                key_clean = api_key.strip()
                key_enc = box.seal(key_clean, f"xhs_img:{sid}")
                key_mask = mask_secret(key_clean)
            else:
                key_enc = str(existing.get("api_key_enc") or "")
                key_mask = str(existing.get("api_key_mask") or "")
            await self.execute_write(
                "UPDATE xhs_image_services SET name=?, protocol=?, base_url=?, "
                "api_key_enc=?, api_key_mask=?, model=?, size=?, ref_image=?, updated_at=? "
                "WHERE id=? AND owner_id=?",
                (
                    (name or "生图服务").strip()[:60],
                    (protocol or "").strip()[:24],
                    (base_url or "").strip()[:300],
                    key_enc,
                    key_mask,
                    (model or "").strip()[:120],
                    (size or "").strip()[:32],
                    (ref_image or "").strip()[:200],
                    now,
                    sid,
                    oid,
                ),
            )
        else:
            sid = "is" + uuid.uuid4().hex[:10]
            key_clean = (api_key or "").strip()
            key_enc = box.seal(key_clean, f"xhs_img:{sid}") if key_clean else ""
            key_mask = mask_secret(key_clean) if key_clean else ""
            # 新建服务自动设为默认（方便立即使用）
            await self.execute_write(
                "UPDATE xhs_image_services SET is_default=0 WHERE owner_id=?",
                (oid,),
            )
            await self.execute_write(
                "INSERT INTO xhs_image_services"
                "(id, owner_id, name, protocol, base_url, api_key_enc, api_key_mask, "
                "model, size, ref_image, is_default, created_at, updated_at) "
                "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)",
                (
                    sid,
                    oid,
                    (name or "生图服务").strip()[:60],
                    (protocol or "").strip()[:24],
                    (base_url or "").strip()[:300],
                    key_enc,
                    key_mask,
                    (model or "").strip()[:120],
                    (size or "").strip()[:32],
                    (ref_image or "").strip()[:200],
                    now,
                    now,
                ),
            )
        res = self.xhs_image_service_get(oid, sid, include_secret=False)
        assert res is not None
        return res

    async def xhs_image_service_delete(self, owner_id: str, service_id: str) -> bool:
        oid = str(owner_id or "").strip()
        sid = str(service_id or "").strip()
        row = self.query_one(
            "SELECT id, is_default FROM xhs_image_services WHERE id=? AND owner_id=?",
            (sid, oid),
        )
        if not row:
            return False
        await self.execute_write(
            "DELETE FROM xhs_image_services WHERE id=? AND owner_id=?",
            (sid, oid),
        )
        if row.get("is_default"):
            nxt = self.query_one(
                "SELECT id FROM xhs_image_services WHERE owner_id=? ORDER BY updated_at DESC LIMIT 1",
                (oid,),
            )
            if nxt and nxt.get("id"):
                await self.execute_write(
                    "UPDATE xhs_image_services SET is_default=1 WHERE id=? AND owner_id=?",
                    (str(nxt["id"]), oid),
                )
        return True

    async def xhs_image_service_set_default(self, owner_id: str, service_id: str) -> bool:
        oid = str(owner_id or "").strip()
        sid = str(service_id or "").strip()
        row = self.query_one(
            "SELECT id FROM xhs_image_services WHERE id=? AND owner_id=?",
            (sid, oid),
        )
        if not row:
            return False
        await self.execute_write(
            "UPDATE xhs_image_services SET is_default=0 WHERE owner_id=?",
            (oid,),
        )
        await self.execute_write(
            "UPDATE xhs_image_services SET is_default=1, updated_at=? WHERE id=? AND owner_id=?",
            (time.time(), sid, oid),
        )
        return True

    # ------------------------------------------------------------ 小红书笔记草稿箱 (按 owner_id 严格隔离)
    def xhs_drafts_list(self, owner_id: str, *, limit: int = 50) -> List[Dict[str, Any]]:
        oid = str(owner_id or "").strip()
        if not oid:
            return []
        lim = max(1, min(int(limit or 50), 200))
        rows = self.query(
            "SELECT id, owner_id, title, content, tags_json, images_json, image_prompts_json, "
            "visibility, is_original, schedule_at, meta_json, created_at, updated_at "
            "FROM xhs_drafts WHERE owner_id=? ORDER BY updated_at DESC LIMIT ?",
            (oid, lim),
        )
        out: List[Dict[str, Any]] = []
        for r in rows:
            def _j(raw: Any, default: Any) -> Any:
                try:
                    val = json.loads(raw or "")
                    return val if isinstance(val, type(default)) else default
                except Exception:
                    return default

            out.append(
                {
                    "id": str(r.get("id") or ""),
                    "owner_id": str(r.get("owner_id") or ""),
                    "title": str(r.get("title") or ""),
                    "content": str(r.get("content") or ""),
                    "tags": _j(r.get("tags_json"), []),
                    "images": _j(r.get("images_json"), []),
                    "image_prompts": _j(r.get("image_prompts_json"), []),
                    "visibility": str(r.get("visibility") or "仅自己可见"),
                    "is_original": bool(r.get("is_original", 1)),
                    "schedule_at": str(r.get("schedule_at") or ""),
                    "meta": _j(r.get("meta_json"), {}),
                    "created_at": float(r.get("created_at") or 0),
                    "updated_at": float(r.get("updated_at") or 0),
                }
            )
        return out

    async def xhs_draft_upsert(
        self,
        owner_id: str,
        *,
        draft_id: Optional[str] = None,
        title: str = "",
        content: str = "",
        tags: Optional[List[str]] = None,
        images: Optional[List[Any]] = None,
        image_prompts: Optional[List[str]] = None,
        visibility: str = "仅自己可见",
        is_original: bool = True,
        schedule_at: str = "",
        meta: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        oid = str(owner_id or "").strip()
        now = time.time()
        did = (draft_id or "").strip()
        if did:
            row = self.query_one(
                "SELECT id FROM xhs_drafts WHERE id=? AND owner_id=?",
                (did, oid),
            )
            if not row:
                raise KeyError("草稿不存在或无权操作")
            await self.execute_write(
                "UPDATE xhs_drafts SET title=?, content=?, tags_json=?, images_json=?, "
                "image_prompts_json=?, visibility=?, is_original=?, schedule_at=?, meta_json=?, updated_at=? "
                "WHERE id=? AND owner_id=?",
                (
                    str(title or "")[:100],
                    str(content or "")[:2500],
                    json.dumps(tags or [], ensure_ascii=False),
                    json.dumps(images or [], ensure_ascii=False),
                    json.dumps(image_prompts or [], ensure_ascii=False),
                    str(visibility or "仅自己可见")[:32],
                    1 if is_original else 0,
                    str(schedule_at or "")[:40],
                    json.dumps(meta or {}, ensure_ascii=False),
                    now,
                    did,
                    oid,
                ),
            )
        else:
            did = "dr_" + uuid.uuid4().hex[:10]
            await self.execute_write(
                "INSERT INTO xhs_drafts"
                "(id, owner_id, title, content, tags_json, images_json, image_prompts_json, "
                "visibility, is_original, schedule_at, meta_json, created_at, updated_at) "
                "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    did,
                    oid,
                    str(title or "")[:100],
                    str(content or "")[:2500],
                    json.dumps(tags or [], ensure_ascii=False),
                    json.dumps(images or [], ensure_ascii=False),
                    json.dumps(image_prompts or [], ensure_ascii=False),
                    str(visibility or "仅自己可见")[:32],
                    1 if is_original else 0,
                    str(schedule_at or "")[:40],
                    json.dumps(meta or {}, ensure_ascii=False),
                    now,
                    now,
                ),
            )
        for item in self.xhs_drafts_list(oid, limit=200):
            if item["id"] == did:
                return item
        return {"id": did, "owner_id": oid, "title": title, "updated_at": now}

    async def xhs_draft_delete(self, owner_id: str, draft_id: str) -> bool:
        oid = str(owner_id or "").strip()
        did = str(draft_id or "").strip()
        row = self.query_one(
            "SELECT id FROM xhs_drafts WHERE id=? AND owner_id=?",
            (did, oid),
        )
        if not row:
            return False
        await self.execute_write(
            "DELETE FROM xhs_drafts WHERE id=? AND owner_id=?",
            (did, oid),
        )
        return True

    # ------------------------------------------------------------ 抖音发布历史 & 草稿箱 (按 owner_id 严格隔离)
    def douyin_publish_history_list(self, owner_id: str, *, limit: int = 50) -> List[Dict[str, Any]]:
        oid = str(owner_id or "").strip()
        if not oid:
            return []
        lim = max(1, min(int(limit or 50), 200))
        rows = self.query(
            "SELECT id, owner_id, account_id, publish_type, title, content, tags_json, "
            "media_ids_json, visibility, is_daily, schedule_at, via, ok, aweme_id, share_link, detail, created_at "
            "FROM douyin_publish_history WHERE owner_id=? ORDER BY created_at DESC LIMIT ?",
            (oid, lim),
        )
        out: List[Dict[str, Any]] = []
        for r in rows:
            def _jl(raw: Any) -> List[Any]:
                try:
                    v = json.loads(raw or "[]")
                    return v if isinstance(v, list) else []
                except Exception:
                    return []

            out.append({
                "id": str(r.get("id") or ""),
                "owner_id": str(r.get("owner_id") or ""),
                "account_id": str(r.get("account_id") or ""),
                "publish_type": str(r.get("publish_type") or "video"),
                "title": str(r.get("title") or ""),
                "content": str(r.get("content") or ""),
                "tags": _jl(r.get("tags_json")),
                "media_ids": _jl(r.get("media_ids_json")),
                "visibility": str(r.get("visibility") or "公开可见"),
                "is_daily": bool(r.get("is_daily", 0)),
                "schedule_at": str(r.get("schedule_at") or ""),
                "via": str(r.get("via") or "creator_web"),
                "ok": bool(r.get("ok", 0)),
                "aweme_id": str(r.get("aweme_id") or ""),
                "share_link": str(r.get("share_link") or ""),
                "detail": str(r.get("detail") or ""),
                "created_at": float(r.get("created_at") or 0),
            })
        return out

    async def douyin_publish_history_add(
        self,
        owner_id: str,
        *,
        account_id: str,
        publish_type: str,
        title: str,
        content: str,
        tags: List[str],
        media_ids: List[str],
        visibility: str,
        is_daily: bool,
        schedule_at: str,
        via: str,
        ok: bool,
        aweme_id: str = "",
        share_link: str = "",
        detail: str = "",
    ) -> Dict[str, Any]:
        oid = str(owner_id or "").strip()
        rid = "dyp_" + uuid.uuid4().hex[:10]
        now = time.time()
        await self.execute_write(
            "INSERT INTO douyin_publish_history"
            "(id, owner_id, account_id, publish_type, title, content, tags_json, media_ids_json, "
            "visibility, is_daily, schedule_at, via, ok, aweme_id, share_link, detail, created_at) "
            "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                rid,
                oid,
                str(account_id or ""),
                str(publish_type or "video"),
                str(title or "")[:120],
                str(content or "")[:2500],
                json.dumps(tags or [], ensure_ascii=False),
                json.dumps(media_ids or [], ensure_ascii=False),
                str(visibility or "公开可见")[:32],
                1 if is_daily else 0,
                str(schedule_at or "")[:40],
                str(via or "creator_web")[:32],
                1 if ok else 0,
                str(aweme_id or "")[:64],
                str(share_link or "")[:300],
                str(detail or "")[:1000],
                now,
            ),
        )
        return {
            "id": rid,
            "owner_id": oid,
            "account_id": account_id,
            "publish_type": publish_type,
            "title": title,
            "content": content,
            "tags": tags,
            "media_ids": media_ids,
            "visibility": visibility,
            "is_daily": is_daily,
            "schedule_at": schedule_at,
            "via": via,
            "ok": ok,
            "aweme_id": aweme_id,
            "share_link": share_link,
            "detail": detail,
            "created_at": now,
        }

    def douyin_drafts_list(self, owner_id: str, *, limit: int = 50) -> List[Dict[str, Any]]:
        oid = str(owner_id or "").strip()
        if not oid:
            return []
        lim = max(1, min(int(limit or 50), 200))
        rows = self.query(
            "SELECT id, owner_id, publish_type, title, content, tags_json, media_ids_json, "
            "visibility, is_daily, schedule_at, meta_json, created_at, updated_at "
            "FROM douyin_drafts WHERE owner_id=? ORDER BY updated_at DESC LIMIT ?",
            (oid, lim),
        )
        out: List[Dict[str, Any]] = []
        for r in rows:
            def _j(raw: Any, default: Any) -> Any:
                try:
                    v = json.loads(raw or "")
                    return v if isinstance(v, type(default)) else default
                except Exception:
                    return default

            out.append({
                "id": str(r.get("id") or ""),
                "owner_id": str(r.get("owner_id") or ""),
                "publish_type": str(r.get("publish_type") or "video"),
                "title": str(r.get("title") or ""),
                "content": str(r.get("content") or ""),
                "tags": _j(r.get("tags_json"), []),
                "media_ids": _j(r.get("media_ids_json"), []),
                "visibility": str(r.get("visibility") or "公开可见"),
                "is_daily": bool(r.get("is_daily", 0)),
                "schedule_at": str(r.get("schedule_at") or ""),
                "meta": _j(r.get("meta_json"), {}),
                "created_at": float(r.get("created_at") or 0),
                "updated_at": float(r.get("updated_at") or 0),
            })
        return out

    async def douyin_draft_upsert(
        self,
        owner_id: str,
        *,
        draft_id: Optional[str] = None,
        publish_type: str = "video",
        title: str = "",
        content: str = "",
        tags: Optional[List[str]] = None,
        media_ids: Optional[List[str]] = None,
        visibility: str = "公开可见",
        is_daily: bool = False,
        schedule_at: str = "",
        meta: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        oid = str(owner_id or "").strip()
        now = time.time()
        did = (draft_id or "").strip()
        if did:
            row = self.query_one("SELECT id FROM douyin_drafts WHERE id=? AND owner_id=?", (did, oid))
            if not row:
                raise KeyError("草稿不存在或无权操作")
            await self.execute_write(
                "UPDATE douyin_drafts SET publish_type=?, title=?, content=?, tags_json=?, "
                "media_ids_json=?, visibility=?, is_daily=?, schedule_at=?, meta_json=?, updated_at=? "
                "WHERE id=? AND owner_id=?",
                (
                    str(publish_type or "video")[:24],
                    str(title or "")[:120],
                    str(content or "")[:2500],
                    json.dumps(tags or [], ensure_ascii=False),
                    json.dumps(media_ids or [], ensure_ascii=False),
                    str(visibility or "公开可见")[:32],
                    1 if is_daily else 0,
                    str(schedule_at or "")[:40],
                    json.dumps(meta or {}, ensure_ascii=False),
                    now,
                    did,
                    oid,
                ),
            )
        else:
            did = "dyd_" + uuid.uuid4().hex[:10]
            await self.execute_write(
                "INSERT INTO douyin_drafts"
                "(id, owner_id, publish_type, title, content, tags_json, media_ids_json, "
                "visibility, is_daily, schedule_at, meta_json, created_at, updated_at) "
                "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    did,
                    oid,
                    str(publish_type or "video")[:24],
                    str(title or "")[:120],
                    str(content or "")[:2500],
                    json.dumps(tags or [], ensure_ascii=False),
                    json.dumps(media_ids or [], ensure_ascii=False),
                    str(visibility or "公开可见")[:32],
                    1 if is_daily else 0,
                    str(schedule_at or "")[:40],
                    json.dumps(meta or {}, ensure_ascii=False),
                    now,
                    now,
                ),
            )
        for item in self.douyin_drafts_list(oid, limit=200):
            if item["id"] == did:
                return item
        return {"id": did, "owner_id": oid, "title": title, "updated_at": now}

    async def douyin_draft_delete(self, owner_id: str, draft_id: str) -> bool:
        oid = str(owner_id or "").strip()
        did = str(draft_id or "").strip()
        row = self.query_one("SELECT id FROM douyin_drafts WHERE id=? AND owner_id=?", (did, oid))
        if not row:
            return False
        await self.execute_write("DELETE FROM douyin_drafts WHERE id=? AND owner_id=?", (did, oid))
        return True

__all__ = [
    "PublishingMixin",
]
