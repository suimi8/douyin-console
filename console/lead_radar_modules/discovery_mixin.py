# -*- coding: utf-8 -*-
"""Video discovery, relevance ranking, and lead capture persistence helpers."""
from __future__ import annotations

import json
from typing import Any, Dict, List, Optional, Sequence

from ._runtime import _AsyncioTimeoutError, _to_thread, _wait_for, asyncio, time
from .extractors import (
    _clean_str_list,
    _extract_aweme_meta,
    _safe_int,
    _safe_ts,
    extract_aweme_ids,
)
from .presets import LEAD_PRESETS
from .scoring import score_video_relevance


class LeadDiscoveryMixin:
    """Discover candidate videos and insert captured leads."""

    def _insert_lead_capture_id(self, row: Dict[str, Any]) -> Optional[int]:
        """幂等写入获客线索并返回新插入行 id（重复冲突返回 None，保留原有状态与草稿）。"""
        now = time.time()
        sql = (
            "INSERT INTO lead_captures("
            "owner_id,account_id,campaign_id,source_type,aweme_id,aweme_desc,"
            "aweme_author,aweme_author_sec_uid,aweme_cover,aweme_create_time,"
            "aweme_comment_count,aweme_digg_count,room_id,cid,comment_id,root_cid,parent_cid,"
            "peer_uid,peer_sec_uid,peer_name,peer_nickname,peer_ip_label,comment_text,"
            "comment_digg_count,comment_create_time,"
            "matched_keywords_json,intent_score,intent_reason,"
            "intent_tags_json,recommended_action,video_relevance_score,"
            "score,score_reason,"
            "reply_status,like_status,created_at,updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT DO NOTHING"
        )
        cid_val = str(row.get("cid") or row.get("comment_id") or "")
        peer_name = str(row.get("peer_name") or row.get("peer_nickname") or "")[:80]
        score_val = int(row.get("intent_score") if row.get("intent_score") is not None else (row.get("score") or 0))
        reason_val = str(row.get("intent_reason") or row.get("score_reason") or "")[:300]
        raw_tags = row.get("intent_tags_json")
        if raw_tags is None and row.get("intent_tags") is not None:
            raw_tags = json.dumps(list(row.get("intent_tags") or []), ensure_ascii=False)
        tags_json = str(raw_tags or "[]")
        rec_action = str(row.get("recommended_action") or "reply").strip() or "reply"
        if rec_action not in ("reply_and_dm", "reply", "observe"):
            rec_action = "reply"
        vid_rel = max(0, min(_safe_int(row.get("video_relevance_score"), 0), 100))
        vals = (
            str(row.get("owner_id") or ""),
            str(row.get("account_id") or ""),
            str(row["campaign_id"]),
            str(row.get("source_type") or "video_search"),
            str(row.get("aweme_id") or ""),
            str(row.get("aweme_desc") or "")[:300],
            str(row.get("aweme_author") or "")[:120],
            str(row.get("aweme_author_sec_uid") or "")[:160],
            str(row.get("aweme_cover") or "")[:1000],
            _safe_ts(row.get("aweme_create_time")),
            max(0, _safe_int(row.get("aweme_comment_count"), 0)),
            max(0, _safe_int(row.get("aweme_digg_count"), 0)),
            str(row.get("room_id") or ""),
            cid_val,
            cid_val,
            str(row.get("root_cid") or ""),
            str(row.get("parent_cid") or ""),
            str(row.get("peer_uid") or ""),
            str(row.get("peer_sec_uid") or ""),
            peer_name,
            peer_name,
            str(row.get("peer_ip_label") or "").strip()[:64],
            str(row.get("comment_text") or "")[:2000],
            max(0, _safe_int(row.get("comment_digg_count"), 0)),
            _safe_ts(row.get("comment_create_time")),
            str(row.get("matched_keywords_json") or "[]"),
            score_val,
            reason_val,
            tags_json,
            rec_action,
            vid_rel,
            score_val,
            reason_val,
            "new",
            "not_supported",
            now,
            now,
        )
        with self.store._lock:
            cur = self.store._conn.execute(sql, vals)
            self.store._conn.commit()
            if cur.rowcount and cur.rowcount > 0:
                return int(cur.lastrowid)
            return None

    def _insert_lead_capture(self, row: Dict[str, Any]) -> bool:
        """幂等写入获客线索（同时兼容 campaign_id+comment_id 与 ux_lead_cap_cid 唯一约束），已存在时保留原有状态与草稿。"""
        return self._insert_lead_capture_id(row) is not None

    def _video_captured_counts(
        self,
        owner_id: str,
        is_admin: bool,
        account_id: str,
        campaign_id: str,
        aweme_ids: Sequence[str],
    ) -> Dict[str, int]:
        ids = [str(x).strip() for x in (aweme_ids or ()) if str(x).strip()]
        if not ids:
            return {}
        placeholders = ",".join("?" * len(ids))
        where = [f"aweme_id IN ({placeholders})"]
        args: List[Any] = list(ids)
        if campaign_id:
            where.append("campaign_id=?")
            args.append(str(campaign_id))
        else:
            if account_id:
                where.append("account_id=?")
                args.append(str(account_id))
            if not is_admin:
                oid = str(owner_id or "").strip()
                if not oid:
                    return {}
                where.append("owner_id=?")
                args.append(oid)
        rows = self._raw_query(
            f"SELECT aweme_id, COUNT(*) AS n FROM lead_captures WHERE {' AND '.join(where)} GROUP BY aweme_id",
            args,
        )
        return {str(r["aweme_id"]): int(r.get("n") or 0) for r in rows}

    async def discover_videos(
        self,
        owner_id: str,
        is_admin: bool,
        *,
        account_id: Optional[str] = None,
        campaign_id: Optional[str] = None,
        keywords: Optional[Sequence[str]] = None,
        target_aweme_ids: Optional[Sequence[str]] = None,
        max_keywords: int = 4,
        max_videos_per_kw: int = 8,
        sort_by: str = "comments",
        min_comments: int = 0,
        days: int = 0,
        min_relevance: int = 0,
        page: int = 1,
        page_size: int = 12,
        cursor: Optional[Dict[str, Any]] = None,
        seen_aweme_ids: Optional[Sequence[str]] = None,
        industry: Optional[str] = None,
    ) -> Dict[str, Any]:
        """两段式获客第一阶段：按关键词与指定链接动态游标分页发现候选视频、评估关联度并返回已抓取状态。"""
        camp = None
        camp_id_s = str(campaign_id or "").strip()
        if camp_id_s:
            camp = self.get_campaign(camp_id_s, owner_id, is_admin)
            if camp is None:
                return {"ok": False, "not_found": True, "error": "获客任务不存在"}

        eff_account_id = str(account_id or (camp or {}).get("account_id") or "").strip()
        eff_industry = str(industry or (camp or {}).get("industry") or "ride_hailing").strip() or "ride_hailing"
        exclude_keywords = list(
            (camp or {}).get("exclude_keywords")
            or (LEAD_PRESETS.get(eff_industry) or {}).get("exclude_keywords")
            or []
        )
        explicit_ids = (
            await _to_thread(extract_aweme_ids, target_aweme_ids)
            if target_aweme_ids
            else []
        )
        explicit_id_set = set(explicit_ids)

        if keywords is not None:
            all_keywords = _clean_str_list(keywords)
            if not all_keywords and not explicit_ids and camp is not None:
                all_keywords = list(camp.get("keywords") or [])
        elif camp is not None:
            all_keywords = list(camp.get("keywords") or [])
        else:
            all_keywords = []

        # 恢复游标分页状态
        cur_obj = cursor if isinstance(cursor, dict) else {}
        kw_offsets: Dict[str, int] = {}
        raw_offs = cur_obj.get("kw_offsets")
        if isinstance(raw_offs, dict):
            for k, v in raw_offs.items():
                ks = str(k or "").strip()
                if ks:
                    kw_offsets[ks] = max(0, _safe_int(v, 0))
        exhausted_set: set = {
            str(x).strip() for x in (cur_obj.get("exhausted_kws") or ()) if str(x).strip()
        }
        kw_round_index = max(0, _safe_int(cur_obj.get("kw_round_index"), 0))
        seen_list: List[str] = []
        seen_set: set = set()
        for raw_s in (*(cur_obj.get("seen_aweme_ids") or ()), *(seen_aweme_ids or ())):
            s = str(raw_s or "").strip()
            if s and s not in seen_set:
                seen_set.add(s)
                seen_list.append(s)

        cur_page = max(1, _safe_int(page, 1))
        if cursor and cur_page == 1 and _safe_int(cur_obj.get("page"), 0) >= 1:
            cur_page = _safe_int(cur_obj.get("page"), 1) + 1
        eff_page_size = max(4, min(_safe_int(page_size, 12), 40))
        is_paginating = bool(cursor) or cur_page > 1

        errors: List[str] = []
        warnings: List[str] = []
        verify_check = False
        ac = None

        if self._aw_getter is not None:
            try:
                ac = await self._aw_getter(eff_account_id or None)
                if not eff_account_id and ac is not None:
                    eff_account_id = str(
                        getattr(getattr(ac, "acct", None), "account_id", "") or ""
                    ).strip()
            except Exception as exc:
                detail = getattr(exc, "detail", None) or str(exc) or type(exc).__name__
                errors.append("账号客户端不可用: %s" % str(detail)[:200])
                ac = None

        if ac is None:
            return {
                "ok": False,
                "account_id": eff_account_id,
                "campaign_id": camp_id_s,
                "error": errors[0] if errors else "未绑定可用账号",
                "errors": errors,
            }

        video_map: Dict[str, Dict[str, Any]] = {}
        tried_kws: List[str] = []
        raw_kw_cap = max(1, min(_safe_int(max_keywords, 4), 10))
        kw_cap = min(raw_kw_cap, 3) if is_paginating else raw_kw_cap
        vid_cap = max(1, min(_safe_int(max_videos_per_kw, 8), 30))

        # 轮转选取未耗尽关键词，支持翻页持续加载
        picked_kws: List[str] = []
        n_all = len(all_keywords)
        next_round_index = kw_round_index
        if n_all > 0:
            start_i = kw_round_index % n_all
            checked = 0
            pos = start_i
            while checked < n_all and len(picked_kws) < kw_cap:
                kw_cand = all_keywords[pos]
                pos = (pos + 1) % n_all
                checked += 1
                if kw_cand not in exhausted_set:
                    picked_kws.append(kw_cand)
                    next_round_index = pos

        has_search_page = hasattr(ac, "search_page") and callable(getattr(ac, "search_page"))

        for idx, kw in enumerate(picked_kws):
            if idx > 0:
                await asyncio.sleep(0.25)
            tried_kws.append(kw)
            cur_off = max(0, _safe_int(kw_offsets.get(kw, 0), 0))
            try:
                if has_search_page:
                    sr = await _wait_for(
                        ac.search_page(kw, offset=cur_off, count=vid_cap),
                        timeout=15.0,
                    )
                else:
                    sr = await _wait_for(
                        ac.search_batch(kw, n=12, rounds=1),
                        timeout=15.0,
                    )
            except _AsyncioTimeoutError:
                errors.append("搜索「%s」超时 (15s)" % kw)
                continue
            except Exception as exc:
                errors.append("搜索「%s」失败: %s" % (kw, str(exc)[:160]))
                continue
            nil_info = (sr or {}).get("nil_info")
            sc = (sr or {}).get("status_code")
            items = list((sr or {}).get("items") or [])
            if nil_info == "verify_check":
                verify_check = True
                warnings.append(
                    "关键词「%s」触发平台 verify_check 验证风控，已保留已发现的视频结果" % kw
                )
                break
            if not items and sc not in (0, None):
                warnings.append("关键词「%s」搜索受限 (status_code=%s)" % (kw, sc))
                continue

            if has_search_page:
                next_off = _safe_int((sr or {}).get("next_offset"), 0)
                if next_off <= cur_off:
                    next_off = cur_off + max(len(items), vid_cap)
                kw_offsets[kw] = next_off
                sr_has_more = bool((sr or {}).get("has_more"))
                if (not sr_has_more) or next_off >= 200 or (not items):
                    exhausted_set.add(kw)
            else:
                kw_offsets[kw] = cur_off + max(len(items), vid_cap)
                exhausted_set.add(kw)

            for a in items[:vid_cap]:
                meta = _extract_aweme_meta(a, source_type="video_search")
                if not meta:
                    continue
                aid = meta["aweme_id"]
                if aid in seen_set:
                    continue
                if aid in video_map:
                    existing = video_map[aid]
                    mk = existing.setdefault("matched_keywords", [])
                    if kw not in mk:
                        mk.append(kw)
                    for fkey in ("desc", "author_name", "author_uid", "author_sec_uid", "cover", "author_url"):
                        if not existing.get(fkey) and meta.get(fkey):
                            existing[fkey] = meta[fkey]
                    if not existing.get("create_time") and meta.get("create_time"):
                        existing["create_time"] = meta["create_time"]
                    for skey in ("comment_count", "digg_count", "share_count", "collect_count"):
                        if int(meta.get(skey) or 0) > int(existing.get(skey) or 0):
                            existing[skey] = meta[skey]
                else:
                    meta["matched_keywords"] = [kw]
                    video_map[aid] = meta

        has_detail_fn = hasattr(ac, "aweme_detail") and callable(getattr(ac, "aweme_detail"))
        detail_calls = 0
        for aid in explicit_ids:
            if aid in video_map or aid in seen_set:
                continue
            detail_obj = None
            if has_detail_fn:
                if detail_calls > 0:
                    await asyncio.sleep(0.15)
                detail_calls += 1
                try:
                    cand = await _wait_for(ac.aweme_detail(aid), timeout=15.0)
                    if isinstance(cand, dict) and cand.get("ok") is not False and cand.get("aweme_id"):
                        detail_obj = cand
                except _AsyncioTimeoutError:
                    warnings.append("获取指定视频 %s 详情超时 (15s)，已按基础条目保留" % aid)
                except Exception as exc:
                    warnings.append("获取指定视频 %s 详情失败，已按基础条目保留: %s" % (aid, str(exc)[:120]))
            if detail_obj is not None:
                meta = _extract_aweme_meta(detail_obj, source_type="video_targets")
                if meta is not None:
                    if not meta["desc"]:
                        meta["desc"] = f"指定视频 {aid}"
                    meta["matched_keywords"] = []
                    video_map[aid] = meta
                    continue
            video_map[aid] = {
                "aweme_id": aid,
                "desc": f"指定视频 {aid}",
                "author_name": "",
                "author_uid": "",
                "author_sec_uid": "",
                "cover": "",
                "create_time": None,
                "comment_count": 0,
                "digg_count": 0,
                "share_count": 0,
                "collect_count": 0,
                "matched_keywords": [],
                "video_url": f"https://www.douyin.com/video/{aid}",
                "author_url": "",
                "source_type": "video_targets",
            }

        if not all_keywords and not explicit_ids:
            warnings.append("未提供搜索关键词或指定视频链接")

        # 记录本轮检查过的所有视频 ID，跨页去重
        for aid in video_map.keys():
            if aid not in seen_set:
                seen_set.add(aid)
                seen_list.append(aid)

        # 逐条执行关联度二次确认评分
        for v in video_map.values():
            rel = score_video_relevance(
                v,
                all_keywords,
                exclude_keywords=exclude_keywords,
                industry=eff_industry,
            )
            v["relevance_score"] = rel["relevance_score"]
            v["relevance_tier"] = rel["relevance_tier"]
            v["is_relevant"] = rel["is_relevant"]
            v["relevance_reason"] = rel["relevance_reason"]
            v["relevance_matched_keywords"] = rel["relevance_matched_keywords"]
            v["relevance_excluded_hit"] = rel["relevance_excluded_hit"]

        min_c = max(0, _safe_int(min_comments, 0))
        days_n = max(0, _safe_int(days, 0))
        min_rel = max(0, min(_safe_int(min_relevance, 0), 100))
        cutoff = (time.time() - days_n * 86400.0) if days_n > 0 else 0.0
        filtered_irrelevant = 0

        videos: List[Dict[str, Any]] = []
        for aid, v in video_map.items():
            is_target = (v.get("source_type") == "video_targets") or (aid in explicit_id_set)
            if not is_target:
                if min_c > 0 and int(v.get("comment_count") or 0) < min_c:
                    continue
                ct = v.get("create_time")
                if days_n > 0 and ct and float(ct) < cutoff:
                    continue
                if min_rel > 0 and int(v.get("relevance_score") or 0) < min_rel:
                    filtered_irrelevant += 1
                    continue
            videos.append(v)

        sort_key = str(sort_by or "comments").strip().lower()
        if sort_key == "relevance":
            videos.sort(
                key=lambda x: (
                    -int(x.get("relevance_score") or 0),
                    -int(x.get("comment_count") or 0),
                    -int(x.get("digg_count") or 0),
                )
            )
        elif sort_key == "diggs":
            videos.sort(
                key=lambda x: (
                    -int(x.get("digg_count") or 0),
                    -int(x.get("comment_count") or 0),
                    -float(x.get("create_time") or 0),
                )
            )
        elif sort_key == "newest":
            videos.sort(
                key=lambda x: (
                    -float(x.get("create_time") or 0),
                    -int(x.get("comment_count") or 0),
                )
            )
        else:
            videos.sort(
                key=lambda x: (
                    -int(x.get("comment_count") or 0),
                    -int(x.get("digg_count") or 0),
                    -float(x.get("create_time") or 0),
                )
            )

        if len(videos) > eff_page_size:
            target_vids = [
                v for v in videos
                if (v.get("source_type") == "video_targets") or (v["aweme_id"] in explicit_id_set)
            ]
            search_vids = [
                v for v in videos
                if not ((v.get("source_type") == "video_targets") or (v["aweme_id"] in explicit_id_set))
            ]
            if len(target_vids) >= eff_page_size:
                videos = target_vids
            else:
                keep_search = search_vids[: eff_page_size - len(target_vids)]
                keep_ids = {v["aweme_id"] for v in (*target_vids, *keep_search)}
                videos = [v for v in videos if v["aweme_id"] in keep_ids]

        captured_map = self._video_captured_counts(
            owner_id,
            is_admin,
            eff_account_id,
            camp_id_s,
            [v["aweme_id"] for v in videos],
        )
        for v in videos:
            aid = v["aweme_id"]
            v["captured_count"] = int(captured_map.get(aid, 0))
            v["replied_count"] = self._video_reply_count(eff_account_id, aid)

        high_relevance_count = sum(1 for v in videos if v.get("relevance_tier") == "high")
        exhausted_in_all = [kw for kw in all_keywords if kw in exhausted_set]
        has_more = bool((not verify_check) and any(kw not in exhausted_set for kw in all_keywords))
        next_cursor = {
            "kw_offsets": kw_offsets,
            "exhausted_kws": sorted(exhausted_set),
            "kw_round_index": next_round_index,
            "seen_aweme_ids": seen_list[-1500:],
            "page": cur_page,
        }

        return {
            "ok": True,
            "account_id": eff_account_id,
            "campaign_id": camp_id_s,
            "keywords_tried": tried_kws,
            "count": len(videos),
            "videos": videos,
            "verify_check": verify_check,
            "warnings": warnings,
            "errors": errors,
            "page": cur_page,
            "page_size": eff_page_size,
            "has_more": has_more,
            "next_cursor": next_cursor,
            "total_keywords": len(all_keywords),
            "exhausted_keywords_count": len(exhausted_in_all),
            "high_relevance_count": high_relevance_count,
            "filtered_irrelevant": filtered_irrelevant,
        }
