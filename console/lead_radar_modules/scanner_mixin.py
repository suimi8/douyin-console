# -*- coding: utf-8 -*-
"""Campaign scanning workflow: fetch video comments, score intent, and capture leads."""
from __future__ import annotations

import hashlib
import inspect
import json
from typing import Any, Dict, List, Optional, Sequence

from ._runtime import _AsyncioTimeoutError, _to_thread, _wait_for, asyncio, time
from .extractors import (
    _extract_aweme_meta,
    _matches_ip_filter,
    _safe_int,
    _safe_ts,
    extract_aweme_ids,
)
from .presets import VALID_MATCH_MODES
from .scoring import classify_comment_intent, score_video_comment, score_video_relevance


class LeadScannerMixin:
    """Comment scanning pipeline for LeadRadarService."""

    async def scan_campaign(
        self,
        cid: str,
        owner_id: str,
        is_admin: bool,
        account_id: Optional[str] = None,
        max_keywords: int = 5,
        max_videos_per_kw: int = 6,
        comments_per_video: int = 25,
        room_id: Optional[str] = None,
        selected_aweme_ids: Optional[Sequence[str]] = None,
        video_meta: Optional[Dict[str, Dict[str, Any]]] = None,
        match_mode: Optional[str] = None,
        ip_filter: Optional[str] = None,
        time_budget_s: float = 75.0,
        only_high_relevance: bool = False,
        min_relevance_score: int = 65,
        comment_cursors: Optional[Dict[str, int]] = None,
        auto_generate_drafts: bool = False,
    ) -> Dict[str, Any]:
        t0 = time.monotonic()
        partial = False
        ip_filtered = 0
        budget_s = max(5.0, min(float(time_budget_s if time_budget_s is not None else 75.0), 110.0))
        eff_rel_cutoff = max(0, min(_safe_int(min_relevance_score, 65), 100))

        camp = self.get_campaign(cid, owner_id, is_admin)
        if camp is None:
            return {"ok": False, "not_found": True, "error": "获客任务不存在"}

        selected_ids = (
            await _to_thread(extract_aweme_ids, selected_aweme_ids)
            if selected_aweme_ids
            else []
        )
        has_selected = bool(selected_ids)

        raw_mm = str(match_mode or "").strip().lower()
        if not raw_mm:
            eff_match_mode = "intent" if has_selected else "keyword"
        elif raw_mm in VALID_MATCH_MODES:
            eff_match_mode = raw_mm
        else:
            raise ValueError("match_mode 仅支持 keyword / intent / all")

        eff_ip_filter = str(ip_filter or "").strip()
        eff_account_id = str(account_id or camp.get("account_id") or "").strip()
        camp_owner = str(camp.get("owner_id") or owner_id or "")
        camp_industry = str(camp.get("industry") or "ride_hailing").strip() or "ride_hailing"
        camp_city = str(camp.get("city") or "").strip()
        keywords = list(camp.get("keywords") or [])
        exclude_keywords = list(camp.get("exclude_keywords") or [])
        source_modes = list(camp.get("source_modes") or ["video_search", "video_targets"])
        min_score = int(camp.get("min_score") or 20)
        explicit_room_id = str(room_id or "").strip() or None
        eff_room_id = explicit_room_id or (str((camp.get("target_rooms") or [""])[0]).strip() or None)

        need_aweme = has_selected or any(m in ("video_search", "video_targets") for m in source_modes)
        ac = None
        errors: List[str] = []
        warnings: List[str] = []
        verify_check = False

        if need_aweme and self._aw_getter is not None:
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

        if ac is None and need_aweme and (has_selected or "live_danmaku" not in source_modes):
            return {
                "ok": False,
                "campaign_id": cid,
                "account_id": eff_account_id,
                "error": errors[0] if errors else "未绑定可用账号",
                "errors": errors,
            }

        my_uid = self._safe_self_uid(ac) if ac is not None else ""
        target_videos: Dict[str, Dict[str, Any]] = {}
        sources_summary: Dict[str, Any] = {}

        if has_selected:
            vmeta_map = video_meta if isinstance(video_meta, dict) else {}
            for aid in selected_ids:
                raw_m = vmeta_map.get(aid) if isinstance(vmeta_map.get(aid), dict) else {}
                v_entry = {
                    "aweme_id": aid,
                    "desc": str(raw_m.get("desc") or raw_m.get("aweme_desc") or "").strip(),
                    "author": str(
                        raw_m.get("author_name") or raw_m.get("author") or raw_m.get("aweme_author") or ""
                    ).strip(),
                    "author_sec_uid": str(
                        raw_m.get("author_sec_uid") or raw_m.get("aweme_author_sec_uid") or ""
                    ).strip(),
                    "cover": str(raw_m.get("cover") or raw_m.get("aweme_cover") or "").strip(),
                    "create_time": _safe_ts(
                        raw_m.get("create_time")
                        if raw_m.get("create_time") is not None
                        else raw_m.get("aweme_create_time")
                    ),
                    "comment_count": max(
                        0,
                        _safe_int(
                            raw_m.get("comment_count")
                            if raw_m.get("comment_count") is not None
                            else raw_m.get("aweme_comment_count"),
                            0,
                        ),
                    ),
                    "digg_count": max(
                        0,
                        _safe_int(
                            raw_m.get("digg_count")
                            if raw_m.get("digg_count") is not None
                            else raw_m.get("aweme_digg_count"),
                            0,
                        ),
                    ),
                    "source_type": str(raw_m.get("source_type") or "video_targets").strip() or "video_targets",
                }
                if raw_m.get("relevance_score") is not None:
                    v_entry["relevance_score"] = max(0, min(_safe_int(raw_m.get("relevance_score"), 0), 100))
                elif v_entry["desc"] or v_entry["author"]:
                    v_entry["relevance_score"] = score_video_relevance(
                        v_entry, keywords, exclude_keywords=exclude_keywords, industry=camp_industry
                    )["relevance_score"]
                else:
                    v_entry["relevance_score"] = 0
                target_videos[aid] = v_entry
            sources_summary["selected_videos"] = {"videos": len(selected_ids)}
        else:
            if "video_targets" in source_modes:
                explicit_ids = await _to_thread(
                    extract_aweme_ids, camp.get("target_aweme_ids") or []
                )
                for aid in explicit_ids:
                    target_videos.setdefault(
                        aid,
                        {
                            "aweme_id": aid,
                            "desc": "",
                            "author": "",
                            "author_sec_uid": "",
                            "cover": "",
                            "create_time": None,
                            "comment_count": 0,
                            "digg_count": 0,
                            "relevance_score": 0,
                            "source_type": "video_targets",
                        },
                    )
                sources_summary["video_targets"] = {"videos": len(explicit_ids)}

            if "video_search" in source_modes:
                search_videos = 0
                search_kws = 0
                if ac is None:
                    warnings.append("账号客户端不可用，跳过关键词视频搜索")
                elif not keywords:
                    warnings.append("任务未配置关键词，跳过关键词视频搜索")
                else:
                    kw_cap = max(1, min(int(max_keywords or 5), 20))
                    vid_cap = max(1, min(int(max_videos_per_kw or 6), 30))
                    for idx, kw in enumerate(keywords[:kw_cap]):
                        if idx > 0:
                            if time.monotonic() - t0 >= budget_s:
                                partial = True
                                warnings.append(
                                    "已达单次扫描安全时长上限（%.0fs），已提前结束关键词搜索，继续处理已发现视频"
                                    % budget_s
                                )
                                break
                            await asyncio.sleep(0.25)
                        search_kws += 1
                        rem_t = max(1.0, min(15.0, budget_s - (time.monotonic() - t0)))
                        try:
                            sr = await _wait_for(
                                ac.search_batch(kw, n=12, rounds=1),
                                timeout=rem_t,
                            )
                        except _AsyncioTimeoutError:
                            errors.append("搜索「%s」超时 (%.0fs)" % (kw, rem_t))
                            continue
                        except Exception as exc:
                            errors.append("搜索「%s」失败: %s" % (kw, str(exc)[:160]))
                            continue
                        nil_info = (sr or {}).get("nil_info")
                        sc = (sr or {}).get("status_code")
                        items = list((sr or {}).get("items") or [])
                        if nil_info == "verify_check" or (not items and sc not in (0, None)):
                            if nil_info == "verify_check":
                                verify_check = True
                                warnings.append(
                                    "关键词「%s」触发平台 verify_check 验证风控，已保留其余可用来源结果" % kw
                                )
                                break
                            warnings.append("关键词「%s」搜索受限 (status_code=%s)" % (kw, sc))
                            continue
                        for a in items[:vid_cap]:
                            meta = _extract_aweme_meta(a, source_type="video_search")
                            if not meta:
                                continue
                            aid = meta["aweme_id"]
                            rel_s = score_video_relevance(
                                {**meta, "matched_keywords": [kw]},
                                keywords,
                                exclude_keywords=exclude_keywords,
                                industry=camp_industry,
                            )["relevance_score"]
                            if aid not in target_videos:
                                search_videos += 1
                                target_videos[aid] = {
                                    "aweme_id": aid,
                                    "desc": meta["desc"],
                                    "author": meta["author_name"],
                                    "author_sec_uid": meta["author_sec_uid"],
                                    "cover": meta["cover"],
                                    "create_time": meta["create_time"],
                                    "comment_count": meta["comment_count"],
                                    "digg_count": meta["digg_count"],
                                    "relevance_score": rel_s,
                                    "source_type": "video_search",
                                }
                            else:
                                cur = target_videos[aid]
                                if not cur.get("desc") and meta["desc"]:
                                    cur["desc"] = meta["desc"]
                                if not cur.get("author") and meta["author_name"]:
                                    cur["author"] = meta["author_name"]
                                if not cur.get("author_sec_uid") and meta["author_sec_uid"]:
                                    cur["author_sec_uid"] = meta["author_sec_uid"]
                                if not cur.get("cover") and meta["cover"]:
                                    cur["cover"] = meta["cover"]
                                if not cur.get("create_time") and meta["create_time"]:
                                    cur["create_time"] = meta["create_time"]
                                if not cur.get("comment_count") and meta["comment_count"]:
                                    cur["comment_count"] = meta["comment_count"]
                                if not cur.get("digg_count") and meta["digg_count"]:
                                    cur["digg_count"] = meta["digg_count"]
                                if rel_s > int(cur.get("relevance_score") or 0):
                                    cur["relevance_score"] = rel_s
                sources_summary["video_search"] = {
                    "keywords_tried": search_kws,
                    "videos_discovered": search_videos,
                    "verify_check": verify_check,
                }

        scanned_videos = 0
        scanned_comments = 0
        scanned_danmaku = 0
        matched_count = 0
        inserted_count = 0
        duplicate_count = 0
        excluded_count = 0
        high_relevance_inserted = 0
        filtered_low_relevance = 0
        out_comment_cursors: Dict[str, Dict[str, Any]] = {}
        new_lead_ids: List[int] = []
        auto_drafted = 0

        def _process_candidate(
            *,
            source_type: str,
            aweme_id: str,
            aweme_desc: str,
            aweme_author: str,
            aweme_author_sec_uid: str = "",
            aweme_cover: str = "",
            aweme_create_time: Optional[float] = None,
            aweme_comment_count: int = 0,
            aweme_digg_count: int = 0,
            video_relevance_score: int = 0,
            room_id_val: str,
            comment_id: str,
            parent_cid: str,
            root_cid: str,
            peer_uid: str,
            peer_sec_uid: str,
            peer_name: str,
            peer_ip_label: str = "",
            comment_text: str,
            comment_digg_count: int = 0,
            comment_create_time: Optional[float] = None,
        ) -> None:
            nonlocal matched_count, inserted_count, duplicate_count, excluded_count
            nonlocal ip_filtered, high_relevance_inserted, filtered_low_relevance
            if my_uid and peer_uid and peer_uid == my_uid:
                return
            if eff_ip_filter and source_type != "live_danmaku":
                if not _matches_ip_filter(peer_ip_label, eff_ip_filter):
                    ip_filtered += 1
                    return
            matched_kws, score, reason = score_video_comment(
                comment_text, keywords, exclude_keywords, match_mode=eff_match_mode
            )
            if score == 0:
                if "命中排除词" in reason:
                    excluded_count += 1
                return

            ci = classify_comment_intent(
                comment_text,
                matched_kws,
                ip_label=peer_ip_label,
                city=camp_city,
                score=score,
            )
            if video_relevance_score >= 70 and (ci["has_question"] or ci["intent_tags"]):
                score = min(100, score + 5)
                ci = classify_comment_intent(
                    comment_text,
                    matched_kws,
                    ip_label=peer_ip_label,
                    city=camp_city,
                    score=score,
                )

            if only_high_relevance:
                if score < eff_rel_cutoff:
                    filtered_low_relevance += 1
                    return
            elif eff_match_mode != "all" and score < min_score:
                return

            matched_count += 1
            cid_val = comment_id
            if not cid_val:
                cid_val = "syn:" + hashlib.sha256(
                    f"{source_type}|{aweme_id}|{room_id_val}|{peer_uid}|{comment_text}".encode(
                        "utf-8", "ignore"
                    )
                ).hexdigest()[:16]
            new_id = self._insert_lead_capture_id(
                {
                    "campaign_id": cid,
                    "owner_id": camp_owner,
                    "account_id": eff_account_id,
                    "source_type": source_type,
                    "aweme_id": aweme_id,
                    "aweme_desc": aweme_desc,
                    "aweme_author": aweme_author,
                    "aweme_author_sec_uid": aweme_author_sec_uid,
                    "aweme_cover": aweme_cover,
                    "aweme_create_time": aweme_create_time,
                    "aweme_comment_count": aweme_comment_count,
                    "aweme_digg_count": aweme_digg_count,
                    "room_id": room_id_val,
                    "cid": cid_val,
                    "parent_cid": parent_cid,
                    "root_cid": root_cid,
                    "peer_uid": peer_uid,
                    "peer_sec_uid": peer_sec_uid,
                    "peer_name": peer_name,
                    "peer_ip_label": peer_ip_label,
                    "comment_text": comment_text,
                    "comment_digg_count": comment_digg_count,
                    "comment_create_time": comment_create_time,
                    "matched_keywords_json": json.dumps(matched_kws, ensure_ascii=False),
                    "intent_score": score,
                    "intent_reason": reason,
                    "intent_tags_json": json.dumps(ci["intent_tags"], ensure_ascii=False),
                    "recommended_action": ci["recommended_action"],
                    "video_relevance_score": video_relevance_score,
                }
            )
            if new_id is not None:
                inserted_count += 1
                new_lead_ids.append(new_id)
                if score >= eff_rel_cutoff or ci["recommended_action"] == "reply_and_dm":
                    high_relevance_inserted += 1
            else:
                duplicate_count += 1

        if ac is not None and target_videos:
            c_limit = max(1, min(int(comments_per_video or 25), 200))
            in_cursors = comment_cursors if isinstance(comment_cursors, dict) else {}
            try:
                cb_sig = inspect.signature(ac.comments_batch)
                cb_accepts_start_cursor = "start_cursor" in cb_sig.parameters or any(
                    p.kind == inspect.Parameter.VAR_KEYWORD for p in cb_sig.parameters.values()
                )
            except (TypeError, ValueError):
                cb_accepts_start_cursor = False

            for v_idx, (aid, vmeta) in enumerate(target_videos.items()):
                if v_idx > 0:
                    if time.monotonic() - t0 >= budget_s:
                        partial = True
                        warnings.append(
                            "已达单次扫描安全时长上限（%.0fs），已保存前 %d 个视频的线索，剩余视频可分批继续抓取"
                            % (budget_s, scanned_videos)
                        )
                        break
                    await asyncio.sleep(0.15)
                start_cur = max(0, _safe_int(in_cursors.get(aid), 0))
                try:
                    if start_cur > 0 and cb_accepts_start_cursor:
                        cm = await _wait_for(
                            ac.comments_batch(aid, max_items=c_limit, start_cursor=start_cur),
                            timeout=15.0,
                        )
                    else:
                        cm = await _wait_for(
                            ac.comments_batch(aid, max_items=c_limit),
                            timeout=15.0,
                        )
                except TypeError:
                    try:
                        cm = await _wait_for(
                            ac.comments_batch(aid, max_items=c_limit),
                            timeout=15.0,
                        )
                    except _AsyncioTimeoutError:
                        errors.append("拉取视频 %s 评论超时 (15s)" % aid)
                        continue
                    except Exception as exc:
                        errors.append("拉取视频 %s 评论失败: %s" % (aid, str(exc)[:160]))
                        continue
                except _AsyncioTimeoutError:
                    errors.append("拉取视频 %s 评论超时 (15s)" % aid)
                    continue
                except Exception as exc:
                    errors.append("拉取视频 %s 评论失败: %s" % (aid, str(exc)[:160]))
                    continue
                scanned_videos += 1
                out_comment_cursors[aid] = {
                    "next_cursor": max(0, _safe_int((cm or {}).get("next_cursor"), start_cur)),
                    "has_more": bool((cm or {}).get("has_more")),
                }
                aweme_desc = str(vmeta.get("desc") or "")
                aweme_author = str(vmeta.get("author") or "")
                aweme_author_sec_uid = str(vmeta.get("author_sec_uid") or "")
                aweme_cover = str(vmeta.get("cover") or "")
                aweme_create_time = _safe_ts(vmeta.get("create_time"))
                aweme_comment_count = max(0, _safe_int(vmeta.get("comment_count"), 0))
                aweme_digg_count = max(0, _safe_int(vmeta.get("digg_count"), 0))
                vid_rel_score = max(0, min(_safe_int(vmeta.get("relevance_score"), 0), 100))
                src_type = str(vmeta.get("source_type") or "video_search")
                for c in (cm or {}).get("items") or []:
                    if not isinstance(c, dict):
                        continue
                    scanned_comments += 1
                    u = c.get("user") or {}
                    c_cid = str(c.get("cid") or "").strip()
                    c_root = str(c.get("reply_id") or "").strip()
                    c_parent = str(c.get("reply_to_reply_id") or "").strip()
                    if not c_root or c_root == "0":
                        c_root = c_cid
                    _process_candidate(
                        source_type=src_type,
                        aweme_id=aid,
                        aweme_desc=aweme_desc,
                        aweme_author=aweme_author,
                        aweme_author_sec_uid=aweme_author_sec_uid,
                        aweme_cover=aweme_cover,
                        aweme_create_time=aweme_create_time,
                        aweme_comment_count=aweme_comment_count,
                        aweme_digg_count=aweme_digg_count,
                        video_relevance_score=vid_rel_score,
                        room_id_val="",
                        comment_id=c_cid,
                        parent_cid="" if c_parent in ("", "0") else c_parent,
                        root_cid=c_root,
                        peer_uid=str(u.get("uid") or "").strip(),
                        peer_sec_uid=str(u.get("sec_uid") or "").strip(),
                        peer_name=str(u.get("nickname") or "").strip(),
                        peer_ip_label=str(c.get("ip_label") or "").strip(),
                        comment_text=str(c.get("text") or "").strip(),
                        comment_digg_count=max(0, _safe_int(c.get("digg_count"), 0)),
                        comment_create_time=_safe_ts(c.get("create_time")),
                    )
                    for rep in c.get("reply_comment") or []:
                        if not isinstance(rep, dict):
                            continue
                        scanned_comments += 1
                        ru = rep.get("user") or {}
                        r_cid = str(rep.get("cid") or "").strip()
                        _process_candidate(
                            source_type=src_type,
                            aweme_id=aid,
                            aweme_desc=aweme_desc,
                            aweme_author=aweme_author,
                            aweme_author_sec_uid=aweme_author_sec_uid,
                            aweme_cover=aweme_cover,
                            aweme_create_time=aweme_create_time,
                            aweme_comment_count=aweme_comment_count,
                            aweme_digg_count=aweme_digg_count,
                            video_relevance_score=vid_rel_score,
                            room_id_val="",
                            comment_id=r_cid,
                            parent_cid=c_cid,
                            root_cid=c_cid or r_cid,
                            peer_uid=str(ru.get("uid") or "").strip(),
                            peer_sec_uid=str(ru.get("sec_uid") or "").strip(),
                            peer_name=str(ru.get("nickname") or "").strip(),
                            peer_ip_label=str(rep.get("ip_label") or "").strip(),
                            comment_text=str(rep.get("text") or "").strip(),
                            comment_digg_count=max(0, _safe_int(rep.get("digg_count"), 0)),
                            comment_create_time=_safe_ts(rep.get("create_time")),
                        )

        run_live_danmaku = ("live_danmaku" in source_modes) and (
            bool(explicit_room_id) if has_selected else True
        )
        if run_live_danmaku:
            dmk_rows: List[Dict[str, Any]] = []
            try:
                d_where = ["COALESCE(is_lottery,0)=0", "COALESCE(content,'')<>''"]
                d_args: List[Any] = []
                if eff_account_id:
                    d_where.append("account_id=?")
                    d_args.append(eff_account_id)
                if eff_room_id:
                    d_where.append("room_id=?")
                    d_args.append(eff_room_id)
                d_sql = (
                    "SELECT account_id, room_id, msg_id, ts, user_id, nickname, content "
                    "FROM danmaku WHERE "
                    + " AND ".join(d_where)
                    + " ORDER BY ts DESC LIMIT 300"
                )
                dmk_rows = list(self.store.query(d_sql, tuple(d_args)))
            except Exception as exc:
                errors.append("扫描直播弹幕失败: %s" % str(exc)[:160])

            for dr in dmk_rows:
                scanned_danmaku += 1
                rid_val = str(dr.get("room_id") or "").strip()
                mid_val = str(dr.get("msg_id") or "").strip()
                d_cid = f"dmk:{rid_val}:{mid_val}" if mid_val else ""
                _process_candidate(
                    source_type="live_danmaku",
                    aweme_id="",
                    aweme_desc=(f"直播间 {rid_val}" if rid_val else "直播间弹幕"),
                    aweme_author="",
                    room_id_val=rid_val,
                    comment_id=d_cid,
                    parent_cid="",
                    root_cid="",
                    peer_uid=str(dr.get("user_id") or "").strip(),
                    peer_sec_uid="",
                    peer_name=str(dr.get("nickname") or "").strip(),
                    comment_text=str(dr.get("content") or "").strip(),
                )
            sources_summary["live_danmaku"] = {"scanned": scanned_danmaku}

        if auto_generate_drafts and new_lead_ids:
            try:
                rem_budget = max(8.0, min(25.0, budget_s - (time.monotonic() - t0)))
                dr = await self.generate_drafts(
                    camp_owner,
                    is_admin=True,
                    campaign_id=cid,
                    lead_ids=new_lead_ids[:12],
                    time_budget_s=rem_budget,
                )
                auto_drafted = int((dr or {}).get("generated") or 0)
            except Exception as exc:
                warnings.append("自动生成回复草稿失败: %s" % str(exc)[:140])

        now = time.time()
        last_err = (errors[0] if errors and inserted_count == 0 else "")[:300]
        if self._has_sql_conn():
            with self.store._lock:
                self.store._conn.execute(
                    "UPDATE lead_campaigns SET last_scan_at=?, last_error=?, updated_at=? WHERE id=?",
                    (now, last_err, now, cid),
                )
                self.store._conn.commit()

        elapsed_s = round(max(0.0, time.monotonic() - t0), 2)
        return {
            "ok": True,
            "campaign_id": cid,
            "account_id": eff_account_id,
            "source_modes": source_modes,
            "match_mode": eff_match_mode,
            "scanned_videos": scanned_videos,
            "scanned_comments": scanned_comments,
            "scanned_danmaku": scanned_danmaku,
            "matched": matched_count,
            "inserted": inserted_count,
            "high_relevance_inserted": high_relevance_inserted,
            "filtered_low_relevance": filtered_low_relevance,
            "duplicates": duplicate_count,
            "excluded": excluded_count,
            "ip_filtered": ip_filtered,
            "comment_cursors": out_comment_cursors,
            "auto_drafted": auto_drafted,
            "partial": partial,
            "elapsed_s": elapsed_s,
            "verify_check": verify_check,
            "warnings": warnings,
            "errors": errors,
            "sources": sources_summary,
        }
