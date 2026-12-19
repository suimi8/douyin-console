# -*- coding: utf-8 -*-
"""Comment reply publishing, rate-limit guardrails, and batch audit logging."""
from __future__ import annotations

import json
import sqlite3
from typing import Any, Dict, List, Optional, Sequence, Tuple

from ._runtime import _AsyncioTimeoutError, _wait_for, asyncio, random, safety, time


class LeadOutreachMixin:
    """Publish lead comment replies with safety/cooldown enforcement."""

    def _video_reply_count(self, account_id: str, aweme_id: str) -> int:
        if not aweme_id:
            return 0
        row = self._raw_query_one(
            "SELECT COUNT(*) AS n FROM lead_captures "
            "WHERE account_id=? AND aweme_id=? "
            "AND (reply_status='replied' OR (replied_at IS NOT NULL AND replied_at>0))",
            (str(account_id), str(aweme_id)),
        )
        cnt = int((row or {}).get("n") or 0)
        try:
            ev = self._raw_query_one(
                "SELECT COUNT(*) AS n FROM event_log "
                "WHERE topic='leads.video_batch_comment' AND account_id=? AND room_id=?",
                (str(account_id), str(aweme_id)),
            )
            cnt += int((ev or {}).get("n") or 0)
        except Exception:
            pass
        return cnt

    def _record_video_batch_audit(
        self,
        *,
        account_id: str,
        owner_id: str,
        campaign_id: str,
        aweme_id: str,
        reply_cid: str,
        topic: str,
        mode: str,
        ok: bool,
        error: str = "",
    ) -> None:
        if not self._has_sql_conn():
            return
        payload = json.dumps(
            {
                "owner_id": owner_id,
                "campaign_id": campaign_id,
                "aweme_id": aweme_id,
                "reply_cid": reply_cid,
                "topic": topic[:120],
                "mode": mode,
                "ok": bool(ok),
                "error": error[:200],
            },
            ensure_ascii=False,
        )
        try:
            with self.store._lock:
                self.store._conn.execute(
                    "INSERT INTO event_log(ts,topic,room_id,payload,source,account_id) "
                    "VALUES(?,?,?,?,?,?)",
                    (
                        time.time(),
                        "leads.video_batch_comment" if ok else "leads.video_batch_comment_failed",
                        str(aweme_id or ""),
                        payload,
                        "leads",
                        str(account_id or ""),
                    ),
                )
                self.store._conn.commit()
        except sqlite3.OperationalError:
            pass

    async def publish_leads(
        self,
        owner_id: str,
        is_admin: bool,
        lead_ids: Sequence[int],
        confirm: bool = False,
        dry_run_override: Optional[bool] = None,
        pace_sleep: bool = True,
    ) -> Dict[str, Any]:
        ids: List[int] = []
        seen: set = set()
        for x in (lead_ids or ()):
            v = int(x)
            if v not in seen:
                seen.add(v)
                ids.append(v)
        if not ids:
            raise ValueError("请至少选择一条线索")

        leads: List[Optional[Dict[str, Any]]] = [
            self._get_lead_checked(lid, owner_id, is_admin) for lid in ids
        ]

        camp_cache: Dict[str, Dict[str, Any]] = {}
        for ld in leads:
            if ld is None:
                continue
            cid_camp = str(ld.get("campaign_id") or "")
            if cid_camp not in camp_cache:
                camp_cache[cid_camp] = self._norm_campaign(
                    self._raw_query_one("SELECT * FROM lead_campaigns WHERE id=?", (cid_camp,))
                ) or {
                    "id": cid_camp,
                    "dry_run": True,
                    "max_per_hour": 8,
                    "max_per_day": 30,
                    "max_per_video": 2,
                    "min_interval_s": 25.0,
                    "max_interval_s": 55.0,
                }

        allow_write = bool(self._setting("security.allow_write", False))
        comment_ai_dry_run = bool(self._setting("comment_ai.dry_run", False))

        will_real_post = False
        for ld in leads:
            if ld is None:
                continue
            camp = camp_cache[str(ld.get("campaign_id") or "")]
            eff_dry = (
                bool(dry_run_override)
                if dry_run_override is not None
                else bool(camp.get("dry_run", True))
            )
            if not eff_dry:
                will_real_post = True
                break

        if will_real_post and not bool(confirm):
            return {
                "ok": False,
                "blocked": True,
                "blocked_reason": "confirm_required",
                "error": "真实发布评论需要显式确认 confirm=true（默认仅允许 dry_run 预览）",
                "sent": 0,
                "published": 0,
                "dry_run_count": 0,
                "skipped": 0,
                "failed": 0,
                "results": [],
            }
        if will_real_post and not allow_write:
            return {
                "ok": False,
                "blocked": True,
                "blocked_reason": "allow_write_disabled",
                "error": "发布已被安全总闸 (security.allow_write=false) 拦截",
                "sent": 0,
                "published": 0,
                "dry_run_count": 0,
                "skipped": 0,
                "failed": 0,
                "results": [],
            }
        if will_real_post and comment_ai_dry_run:
            return {
                "ok": False,
                "blocked": True,
                "blocked_reason": "comment_real_send_disabled",
                "error": "评论真实发送总开关当前为关闭状态（comment_ai.dry_run=true），已拦截真实发评",
                "sent": 0,
                "published": 0,
                "dry_run_count": 0,
                "skipped": 0,
                "failed": 0,
                "results": [],
            }

        sent = 0
        dry_run_count = 0
        skipped = 0
        failed = 0
        results: List[Dict[str, Any]] = []
        ac_cache: Dict[str, Any] = {}
        acct_usage_cache: Dict[str, Tuple[int, int]] = {}
        video_usage_cache: Dict[Tuple[str, str], int] = {}
        real_attempts = 0

        for idx, lid in enumerate(ids):
            ld = leads[idx]
            if ld is None:
                skipped += 1
                results.append({"id": lid, "lead_id": lid, "ok": False, "status": "skipped", "reason": "not_found"})
                continue
            camp = camp_cache[str(ld.get("campaign_id") or "")]
            eff_dry = (
                bool(dry_run_override)
                if dry_run_override is not None
                else bool(camp.get("dry_run", True))
            )
            eff_acct = str(ld.get("account_id") or camp.get("account_id") or "").strip()
            aweme_id = str(ld.get("aweme_id") or "").strip()
            src_type = str(ld.get("source_type") or "")

            if not aweme_id:
                skipped += 1
                reason_code = (
                    "live_danmaku_no_comment_target"
                    if src_type == "live_danmaku"
                    else "missing_aweme_id"
                )
                results.append(
                    {
                        "id": lid,
                        "lead_id": lid,
                        "ok": False,
                        "status": "skipped",
                        "reason": reason_code,
                        "detail": "直播间弹幕线索无关联作品 aweme_id，无法调用 comment_publish，仅支持主页/私信转化",
                    }
                )
                continue

            if ld.get("reply_status") in ("replied", "sending") or (
                ld.get("replied_at") and float(ld["replied_at"]) > 0
            ):
                skipped += 1
                results.append({"id": lid, "lead_id": lid, "ok": False, "status": "skipped", "reason": "already_replied"})
                continue

            draft = str(ld.get("reply_draft") or ld.get("draft_reply") or "").strip()
            if not draft:
                skipped += 1
                results.append({"id": lid, "lead_id": lid, "ok": False, "status": "skipped", "reason": "empty_draft"})
                continue

            verdict = safety.classify_output(draft, max_chars=120)
            if not verdict.ok:
                skipped += 1
                results.append(
                    {
                        "id": lid,
                        "lead_id": lid,
                        "ok": False,
                        "status": "skipped",
                        "reason": "unsafe_draft: %s" % verdict.reason,
                    }
                )
                continue

            cid_val = str(ld.get("cid") or ld.get("comment_id") or "").strip()
            root_cid = str(ld.get("root_cid") or "").strip()
            if not root_cid or root_cid == "0":
                root_cid = cid_val or "0"
            reply_to = cid_val if (cid_val and root_cid != cid_val) else "0"

            if eff_dry:
                dry_run_count += 1
                results.append(
                    {
                        "id": lid,
                        "lead_id": lid,
                        "aweme_id": aweme_id,
                        "ok": True,
                        "status": "dry_run",
                        "dry_run": True,
                        "draft": draft,
                        "reply_text": draft,
                        "reply_id": root_cid,
                        "reply_to_reply_id": reply_to,
                    }
                )
                continue

            if eff_acct not in acct_usage_cache:
                acct_usage_cache[eff_acct] = self._usage_counts(
                    account_id=eff_acct or None,
                    campaign_id=None if eff_acct else camp.get("id"),
                    owner_id=owner_id,
                    is_admin=is_admin,
                )
            hr_used, day_used = acct_usage_cache[eff_acct]
            max_hr = max(1, int(camp.get("max_per_hour") or 8))
            max_day = max(1, int(camp.get("max_per_day") or 30))
            max_vid = max(1, int(camp.get("max_per_video") or 2))

            if hr_used >= max_hr:
                skipped += 1
                results.append({"id": lid, "lead_id": lid, "ok": False, "status": "skipped", "reason": "hourly_cap_reached"})
                continue
            if day_used >= max_day:
                skipped += 1
                results.append({"id": lid, "lead_id": lid, "ok": False, "status": "skipped", "reason": "daily_cap_reached"})
                continue
            vkey = (eff_acct, aweme_id)
            if vkey not in video_usage_cache:
                video_usage_cache[vkey] = self._video_reply_count(eff_acct, aweme_id)
            if video_usage_cache[vkey] >= max_vid:
                skipped += 1
                results.append({"id": lid, "lead_id": lid, "ok": False, "status": "skipped", "reason": "video_cap_reached"})
                continue

            if eff_acct not in ac_cache:
                if self._aw_getter is None:
                    failed += 1
                    results.append({"id": lid, "lead_id": lid, "ok": False, "status": "failed", "error": "aw_getter 未配置"})
                    continue
                try:
                    ac_cache[eff_acct] = await self._aw_getter(eff_acct or None)
                except Exception as exc:
                    err = str(getattr(exc, "detail", None) or exc)[:240]
                    now = time.time()
                    with self.store._lock:
                        self.store._conn.execute(
                            "UPDATE lead_captures SET reply_status='failed', reply_error=?, updated_at=? WHERE id=?",
                            (err, now, lid),
                        )
                        self.store._conn.commit()
                    failed += 1
                    results.append({"id": lid, "lead_id": lid, "ok": False, "status": "failed", "error": err})
                    continue

            ac = ac_cache[eff_acct]
            orig_status = str(ld.get("reply_status") or "draft")
            if self._has_sql_conn():
                claim_ts = time.time()
                with self.store._lock:
                    cur = self.store._conn.execute(
                        "UPDATE lead_captures SET reply_status='sending', updated_at=? "
                        "WHERE id=? AND reply_status NOT IN ('replied','sending') "
                        "AND (replied_at IS NULL OR replied_at <= 0)",
                        (claim_ts, lid),
                    )
                    self.store._conn.commit()
                    claimed = bool(cur.rowcount and cur.rowcount > 0)
            else:
                claimed = True
            if not claimed:
                skipped += 1
                results.append({
                    "id": lid,
                    "lead_id": lid,
                    "ok": False,
                    "status": "skipped",
                    "reason": "already_replied_or_sending",
                })
                continue

            published_ok = False
            try:
                if real_attempts > 0 and pace_sleep:
                    min_s = max(0.0, float(camp.get("min_interval_s") if camp.get("min_interval_s") is not None else 25.0))
                    max_s = max(min_s, float(camp.get("max_interval_s") if camp.get("max_interval_s") is not None else 55.0))
                    delay = min(120.0, random.uniform(min_s, max_s))
                    if delay > 0:
                        await asyncio.sleep(delay)

                real_attempts += 1
                try:
                    res = await _wait_for(
                        ac.comment_publish(
                            aweme_id,
                            draft,
                            reply_id=root_cid,
                            reply_to_reply_id=reply_to,
                        ),
                        timeout=40.0,
                    )
                except _AsyncioTimeoutError:
                    res = {"ok": False, "status_msg": "发布评论超时 (40s)"}
                except Exception as exc:
                    res = {"ok": False, "status_msg": "%s: %s" % (type(exc).__name__, exc)}

                now = time.time()
                if res and res.get("ok"):
                    published_ok = True
                    reply_cid = str(res.get("cid") or "")
                    if self._has_sql_conn():
                        with self.store._lock:
                            self.store._conn.execute(
                                "UPDATE lead_captures SET reply_status='replied', reply_cid=?, "
                                "replied_at=?, reply_error='', updated_at=? WHERE id=?",
                                (reply_cid, now, now, lid),
                            )
                            self.store._conn.commit()
                    acct_usage_cache[eff_acct] = (hr_used + 1, day_used + 1)
                    video_usage_cache[vkey] = video_usage_cache[vkey] + 1
                    sent += 1
                    results.append(
                        {
                            "id": lid,
                            "lead_id": lid,
                            "aweme_id": aweme_id,
                            "ok": True,
                            "dry_run": False,
                            "status": "replied",
                            "reply_cid": reply_cid,
                            "reply_text": draft,
                            "replied_at": now,
                        }
                    )
                else:
                    err_msg = str(
                        (res or {}).get("status_msg")
                        or ("status_code=%s" % (res or {}).get("status_code"))
                        or "发布失败"
                    )[:300]
                    if self._has_sql_conn():
                        with self.store._lock:
                            self.store._conn.execute(
                                "UPDATE lead_captures SET reply_status='failed', reply_error=?, updated_at=? WHERE id=?",
                                (err_msg, now, lid),
                            )
                            self.store._conn.commit()
                    failed += 1
                    results.append(
                        {
                            "id": lid,
                            "lead_id": lid,
                            "aweme_id": aweme_id,
                            "ok": False,
                            "status": "failed",
                            "error": err_msg,
                            "status_code": (res or {}).get("status_code"),
                        }
                    )
            except BaseException:
                if not published_ok and self._has_sql_conn():
                    try:
                        with self.store._lock:
                            self.store._conn.execute(
                                "UPDATE lead_captures SET reply_status=?, updated_at=? "
                                "WHERE id=? AND reply_status='sending'",
                                (orig_status, time.time(), lid),
                            )
                            self.store._conn.commit()
                    except Exception:
                        pass
                raise

        return {
            "ok": True,
            "blocked": False,
            "dry_run": bool(dry_run_override) if dry_run_override is not None else (not will_real_post),
            "sent": sent,
            "published": sent,
            "dry_run_count": dry_run_count,
            "simulated": dry_run_count,
            "skipped": skipped,
            "failed": failed,
            "results": results,
        }

    publish_replies = publish_leads
