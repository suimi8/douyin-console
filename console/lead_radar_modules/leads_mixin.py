# -*- coding: utf-8 -*-
"""Lead pool filtering, pagination, status transitions, and funnel analytics."""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from ._runtime import safety, time
from .extractors import _escape_like, _matches_ip_filter, _safe_int
from .presets import VALID_LEAD_STATUSES


class LeadPoolMixin:
    """Query, update, and summarize captured leads."""

    def _build_leads_where(
        self,
        owner_id: str,
        is_admin: bool,
        campaign_id: Optional[str] = None,
        account_id: Optional[str] = None,
        status: Optional[str] = None,
        q: Optional[str] = None,
        aweme_id: Optional[str] = None,
        min_score: Optional[int] = None,
    ) -> Optional[Tuple[List[str], List[Any]]]:
        where: List[str] = []
        args: List[Any] = []
        if not is_admin:
            oid = str(owner_id or "").strip()
            if not oid:
                return None
            where.append("owner_id=?")
            args.append(oid)
        if campaign_id:
            where.append("campaign_id=?")
            args.append(str(campaign_id))
        if account_id:
            where.append("account_id=?")
            args.append(str(account_id))
        if aweme_id and str(aweme_id).strip():
            where.append("aweme_id=?")
            args.append(str(aweme_id).strip())
        if status:
            st = str(status).strip()
            if st == "dm_inbound":
                where.append("(reply_status='dm_inbound' OR COALESCE(dm_inbound,0)=1)")
            elif st in ("new", "captured"):
                where.append("reply_status IN ('new','captured')")
            elif st in ("draft", "drafted"):
                where.append("reply_status IN ('draft','drafted')")
            else:
                where.append("reply_status=?")
                args.append(st)
        if min_score is not None:
            ms = max(0, min(_safe_int(min_score, 0), 100))
            where.append("COALESCE(intent_score, score, 0) >= ?")
            args.append(ms)
        if q and str(q).strip():
            like = f"%{_escape_like(str(q).strip())}%"
            where.append(
                "(comment_text LIKE ? ESCAPE '\\' OR peer_name LIKE ? ESCAPE '\\' "
                "OR aweme_desc LIKE ? ESCAPE '\\' OR aweme_author LIKE ? ESCAPE '\\' "
                "OR peer_ip_label LIKE ? ESCAPE '\\' OR matched_keywords_json LIKE ? ESCAPE '\\')"
            )
            args.extend([like, like, like, like, like, like])
        return where, args

    def list_leads_page(
        self,
        owner_id: str,
        is_admin: bool,
        campaign_id: Optional[str] = None,
        account_id: Optional[str] = None,
        status: Optional[str] = None,
        q: Optional[str] = None,
        limit: int = 100,
        aweme_id: Optional[str] = None,
        offset: int = 0,
        min_score: Optional[int] = None,
        recommended_action: Optional[str] = None,
        intent_tag: Optional[str] = None,
        ip_filter: Optional[str] = None,
    ) -> Tuple[List[Dict[str, Any]], int]:
        built = self._build_leads_where(
            owner_id,
            is_admin,
            campaign_id=campaign_id,
            account_id=account_id,
            status=status,
            q=q,
            aweme_id=aweme_id,
            min_score=min_score,
        )
        if built is None:
            return [], 0
        where, args = built
        lim = max(1, min(_safe_int(limit, 100), 500))
        off = max(0, _safe_int(offset, 0))
        rec_f = str(recommended_action or "").strip()
        tag_f = str(intent_tag or "").strip()
        ip_f = str(ip_filter or "").strip()

        cond = (" WHERE " + " AND ".join(where)) if where else ""
        if not (rec_f or tag_f or ip_f):
            cnt_row = self._raw_query_one(
                f"SELECT COUNT(*) AS n FROM lead_captures{cond}", args
            )
            total = int((cnt_row or {}).get("n") or 0)
            sql = (
                f"SELECT * FROM lead_captures{cond} "
                "ORDER BY intent_score DESC, created_at DESC, id DESC LIMIT ? OFFSET ?"
            )
            rows = self._raw_query(sql, [*args, lim, off])
            items = [x for x in (self._norm_lead(r) for r in rows) if x is not None]
            return items, total

        sql = (
            f"SELECT * FROM lead_captures{cond} "
            "ORDER BY intent_score DESC, created_at DESC, id DESC"
        )
        rows = self._raw_query(sql, args)
        filtered: List[Dict[str, Any]] = []
        for r in rows:
            item = self._norm_lead(r)
            if item is None:
                continue
            if rec_f and item.get("recommended_action") != rec_f:
                continue
            if tag_f and tag_f not in (item.get("intent_tags") or ()):
                continue
            if ip_f and not _matches_ip_filter(str(item.get("peer_ip_label") or ""), ip_f):
                continue
            filtered.append(item)
        total = len(filtered)
        return filtered[off:off + lim], total

    def count_leads(
        self,
        owner_id: str,
        is_admin: bool,
        campaign_id: Optional[str] = None,
        account_id: Optional[str] = None,
        status: Optional[str] = None,
        q: Optional[str] = None,
        aweme_id: Optional[str] = None,
        min_score: Optional[int] = None,
        recommended_action: Optional[str] = None,
        intent_tag: Optional[str] = None,
        ip_filter: Optional[str] = None,
    ) -> int:
        _items, total = self.list_leads_page(
            owner_id,
            is_admin,
            campaign_id=campaign_id,
            account_id=account_id,
            status=status,
            q=q,
            limit=1,
            aweme_id=aweme_id,
            offset=0,
            min_score=min_score,
            recommended_action=recommended_action,
            intent_tag=intent_tag,
            ip_filter=ip_filter,
        )
        return total

    def list_leads(
        self,
        owner_id: str,
        is_admin: bool,
        campaign_id: Optional[str] = None,
        account_id: Optional[str] = None,
        status: Optional[str] = None,
        q: Optional[str] = None,
        limit: int = 100,
        aweme_id: Optional[str] = None,
        offset: int = 0,
        min_score: Optional[int] = None,
        recommended_action: Optional[str] = None,
        intent_tag: Optional[str] = None,
        ip_filter: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        items, _total = self.list_leads_page(
            owner_id,
            is_admin,
            campaign_id=campaign_id,
            account_id=account_id,
            status=status,
            q=q,
            limit=limit,
            aweme_id=aweme_id,
            offset=offset,
            min_score=min_score,
            recommended_action=recommended_action,
            intent_tag=intent_tag,
            ip_filter=ip_filter,
        )
        return items

    def _get_lead_checked(
        self,
        lead_id: int,
        owner_id: str,
        is_admin: bool,
    ) -> Optional[Dict[str, Any]]:
        row = self._raw_query_one(
            "SELECT * FROM lead_captures WHERE id=?", (int(lead_id),)
        )
        if row is None:
            return None
        if not is_admin:
            oid = str(owner_id or "").strip()
            if not oid or str(row.get("owner_id") or "") != oid:
                raise PermissionError("无权操作其他用户的线索")
        return self._norm_lead(row)

    def update_lead_status(
        self,
        lead_id: int,
        owner_id: str,
        is_admin: bool,
        status: str,
        note: Optional[str] = None,
        draft_reply: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        lead = self._get_lead_checked(lead_id, owner_id, is_admin)
        if lead is None:
            return None
        st = str(status or "").strip()
        if st not in VALID_LEAD_STATUSES:
            raise ValueError("status 非法，允许值: %s" % list(VALID_LEAD_STATUSES))
        if st == "captured":
            st = "new"
        elif st == "drafted":
            st = "draft"
        now = time.time()
        sets = ["reply_status=?", "updated_at=?"]
        args: List[Any] = [st, now]
        if st == "dm_inbound":
            sets.append("dm_inbound=1")
            if not lead.get("dm_inbound_at"):
                sets.append("dm_inbound_at=?")
                args.append(now)
        elif st == "converted":
            sets.append("dm_inbound=1")
            if not lead.get("dm_inbound_at"):
                sets.append("dm_inbound_at=?")
                args.append(now)
            sets.append("converted_at=?")
            args.append(now)
        elif st == "replied" and not lead.get("replied_at"):
            sets.append("replied_at=?")
            args.append(now)
        if note is not None:
            sets.append("note=?")
            args.append(str(note)[:500])
        if draft_reply is not None:
            clean, verdict = safety.sanitize_reply(str(draft_reply), max_chars=200)
            if not verdict.ok:
                raise ValueError("回复草稿安全检查未通过: %s" % verdict.reason)
            sets.extend(["reply_draft=?", "draft_reply=?"])
            args.extend([clean, clean])
        args.append(int(lead_id))
        with self.store._lock:
            self.store._conn.execute(
                "UPDATE lead_captures SET %s WHERE id=?" % ",".join(sets),
                tuple(args),
            )
            self.store._conn.commit()
        return self._get_lead_checked(lead_id, owner_id, is_admin)

    def funnel_summary(
        self,
        owner_id: str,
        is_admin: bool,
        account_id: Optional[str] = None,
        campaign_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        where: List[str] = []
        args: List[Any] = []
        if not is_admin:
            oid = str(owner_id or "").strip()
            if not oid:
                return {
                    "total": 0, "captured": 0, "new": 0, "draft": 0, "replied": 0,
                    "dm_inbound": 0, "converted": 0, "failed": 0, "skipped": 0,
                    "reply_rate": 0.0, "dm_rate": 0.0, "conversion_rate": 0.0,
                    "by_source": {},
                    "risk": self.risk_assessment(
                        account_id, None, owner_id=owner_id, is_admin=is_admin
                    ),
                }
            where.append("owner_id=?")
            args.append(oid)
        if account_id:
            where.append("account_id=?")
            args.append(str(account_id))
        if campaign_id:
            where.append("campaign_id=?")
            args.append(str(campaign_id))

        cond = (" WHERE " + " AND ".join(where)) if where else ""
        agg = self._raw_query_one(
            "SELECT "
            "  COUNT(*) AS total, "
            "  SUM(CASE WHEN reply_status IN ('new','captured') THEN 1 ELSE 0 END) AS pending_draft, "
            "  SUM(CASE WHEN COALESCE(NULLIF(reply_draft,''),draft_reply,'')<>'' OR reply_status IN ('draft','drafted') THEN 1 ELSE 0 END) AS drafted, "
            "  SUM(CASE WHEN reply_status='replied' OR (replied_at IS NOT NULL AND replied_at>0) THEN 1 ELSE 0 END) AS replied, "
            "  SUM(CASE WHEN COALESCE(dm_inbound,0)=1 OR reply_status IN ('dm_inbound','converted') THEN 1 ELSE 0 END) AS dm_inbound, "
            "  SUM(CASE WHEN reply_status='converted' OR (converted_at IS NOT NULL AND converted_at>0) THEN 1 ELSE 0 END) AS converted, "
            "  SUM(CASE WHEN reply_status='failed' THEN 1 ELSE 0 END) AS failed, "
            "  SUM(CASE WHEN reply_status IN ('skipped','ignored') THEN 1 ELSE 0 END) AS skipped "
            f"FROM lead_captures{cond}",
            args,
        ) or {}
        total = int(agg.get("total") or 0)
        pending_draft = int(agg.get("pending_draft") or 0)
        drafted = int(agg.get("drafted") or 0)
        replied = int(agg.get("replied") or 0)
        dm_inbound = int(agg.get("dm_inbound") or 0)
        converted = int(agg.get("converted") or 0)
        failed = int(agg.get("failed") or 0)
        skipped = int(agg.get("skipped") or 0)

        src_rows = self._raw_query(
            f"SELECT source_type, COUNT(*) AS n FROM lead_captures{cond} GROUP BY source_type",
            args,
        )
        by_source = {str(r["source_type"]): int(r["n"] or 0) for r in src_rows}

        camp = None
        if campaign_id:
            try:
                camp = self.get_campaign(campaign_id, owner_id, is_admin)
            except Exception:
                camp = None

        return {
            "total": total,
            "captured": total,
            "new": pending_draft,
            "pending_draft": pending_draft,
            "draft": drafted,
            "replied": replied,
            "dm_inbound": dm_inbound,
            "converted": converted,
            "failed": failed,
            "skipped": skipped,
            "reply_rate": round(replied * 100.0 / total, 1) if total else 0.0,
            "dm_rate": round(dm_inbound * 100.0 / max(1, replied), 1) if replied else 0.0,
            "conversion_rate": round(converted * 100.0 / total, 1) if total else 0.0,
            "by_source": by_source,
            "risk": self.risk_assessment(
                account_id, camp, owner_id=owner_id, is_admin=is_admin
            ),
        }
