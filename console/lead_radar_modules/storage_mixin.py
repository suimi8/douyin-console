# -*- coding: utf-8 -*-
"""Database schema setup, SQL helpers, and campaign/lead record normalization."""
from __future__ import annotations

import json
import sqlite3
from typing import Any, Dict, List, Optional, Sequence

from .copywriting import build_dm_opener
from .extractors import _safe_int, _safe_ts
from .presets import VALID_REPLY_MODES
from .scoring import classify_comment_intent


class LeadStorageMixin:
    """SQLite/Store persistence helpers and entity normalizers for LeadRadarService."""

    def _has_sql_conn(self) -> bool:
        return hasattr(self.store, "_conn") and hasattr(self.store, "_lock")

    def _ensure_tables(self) -> None:
        """幂等建表与轻量列迁移，与 console/store.py DDL 完全兼容。"""
        if not self._has_sql_conn():
            return
        ddl = """
        CREATE TABLE IF NOT EXISTS lead_campaigns (
            id TEXT PRIMARY KEY,
            owner_id TEXT NOT NULL DEFAULT '',
            account_id TEXT NOT NULL DEFAULT '',
            name TEXT NOT NULL,
            industry TEXT NOT NULL DEFAULT 'ride_hailing',
            status TEXT NOT NULL DEFAULT 'active',
            keywords_json TEXT NOT NULL DEFAULT '[]',
            exclude_keywords_json TEXT NOT NULL DEFAULT '[]',
            source_modes_json TEXT NOT NULL DEFAULT '["video_search","live_danmaku"]',
            target_aweme_ids_json TEXT NOT NULL DEFAULT '[]',
            profile_hook TEXT NOT NULL DEFAULT '',
            reply_style TEXT NOT NULL DEFAULT 'peer_helper',
            reply_prompt TEXT NOT NULL DEFAULT '',
            topic TEXT NOT NULL DEFAULT '',
            reply_mode TEXT NOT NULL DEFAULT 'ai_topic',
            script_templates_json TEXT NOT NULL DEFAULT '[]',
            city TEXT NOT NULL DEFAULT '',
            max_per_hour INTEGER NOT NULL DEFAULT 8,
            max_per_day INTEGER NOT NULL DEFAULT 30,
            max_per_video INTEGER NOT NULL DEFAULT 2,
            min_interval_s REAL NOT NULL DEFAULT 25.0,
            max_interval_s REAL NOT NULL DEFAULT 55.0,
            min_score INTEGER NOT NULL DEFAULT 20,
            dry_run INTEGER NOT NULL DEFAULT 1,
            auto_reply_enabled INTEGER NOT NULL DEFAULT 0,
            enabled INTEGER NOT NULL DEFAULT 1,
            last_scan_at REAL,
            last_error TEXT NOT NULL DEFAULT '',
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL
        );
        CREATE INDEX IF NOT EXISTS ix_lead_camp_owner ON lead_campaigns(owner_id, account_id, enabled);
        CREATE INDEX IF NOT EXISTS ix_lead_camp_acct ON lead_campaigns(account_id, updated_at);

        CREATE TABLE IF NOT EXISTS lead_captures (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            owner_id TEXT NOT NULL DEFAULT '',
            account_id TEXT NOT NULL DEFAULT '',
            campaign_id TEXT NOT NULL DEFAULT '',
            source_type TEXT NOT NULL DEFAULT 'video_search',
            aweme_id TEXT NOT NULL DEFAULT '',
            aweme_desc TEXT DEFAULT '',
            aweme_author TEXT NOT NULL DEFAULT '',
            aweme_author_sec_uid TEXT NOT NULL DEFAULT '',
            aweme_cover TEXT NOT NULL DEFAULT '',
            aweme_create_time REAL,
            aweme_comment_count INTEGER NOT NULL DEFAULT 0,
            aweme_digg_count INTEGER NOT NULL DEFAULT 0,
            room_id TEXT DEFAULT '',
            cid TEXT NOT NULL DEFAULT '',
            comment_id TEXT NOT NULL DEFAULT '',
            root_cid TEXT DEFAULT '',
            parent_cid TEXT DEFAULT '',
            peer_uid TEXT DEFAULT '',
            peer_sec_uid TEXT DEFAULT '',
            peer_name TEXT DEFAULT '',
            peer_nickname TEXT NOT NULL DEFAULT '',
            peer_ip_label TEXT NOT NULL DEFAULT '',
            comment_text TEXT NOT NULL DEFAULT '',
            comment_digg_count INTEGER NOT NULL DEFAULT 0,
            comment_create_time REAL,
            matched_keywords_json TEXT NOT NULL DEFAULT '[]',
            intent_score INTEGER NOT NULL DEFAULT 0,
            intent_reason TEXT DEFAULT '',
            intent_tags_json TEXT NOT NULL DEFAULT '[]',
            recommended_action TEXT NOT NULL DEFAULT 'reply',
            video_relevance_score INTEGER NOT NULL DEFAULT 0,
            score INTEGER NOT NULL DEFAULT 0,
            score_reason TEXT NOT NULL DEFAULT '',
            reply_draft TEXT DEFAULT '',
            draft_reply TEXT NOT NULL DEFAULT '',
            draft_model TEXT NOT NULL DEFAULT '',
            reply_status TEXT NOT NULL DEFAULT 'new',
            like_status TEXT NOT NULL DEFAULT 'not_supported',
            reply_cid TEXT DEFAULT '',
            reply_error TEXT DEFAULT '',
            dm_inbound INTEGER NOT NULL DEFAULT 0,
            dm_conversation_id TEXT DEFAULT '',
            dm_inbound_at REAL,
            converted_at REAL,
            note TEXT NOT NULL DEFAULT '',
            created_at REAL NOT NULL,
            replied_at REAL,
            updated_at REAL NOT NULL,
            UNIQUE(campaign_id, comment_id)
        );
        CREATE UNIQUE INDEX IF NOT EXISTS ux_lead_cap_cid
            ON lead_captures(owner_id, account_id, source_type, aweme_id, cid)
            WHERE cid <> '';
        CREATE INDEX IF NOT EXISTS ix_lead_cap_owner_status ON lead_captures(owner_id, account_id, reply_status, created_at);
        CREATE INDEX IF NOT EXISTS ix_lead_cap_camp ON lead_captures(campaign_id, score DESC, created_at DESC);
        CREATE INDEX IF NOT EXISTS ix_lead_cap_peer ON lead_captures(account_id, peer_uid, peer_sec_uid);
        """
        alters = (
            "ALTER TABLE lead_campaigns ADD COLUMN status TEXT NOT NULL DEFAULT 'active'",
            "ALTER TABLE lead_campaigns ADD COLUMN reply_prompt TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE lead_campaigns ADD COLUMN city TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE lead_campaigns ADD COLUMN target_rooms_json TEXT NOT NULL DEFAULT '[]'",
            "ALTER TABLE lead_campaigns ADD COLUMN min_score INTEGER NOT NULL DEFAULT 20",
            "ALTER TABLE lead_campaigns ADD COLUMN last_error TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE lead_campaigns ADD COLUMN auto_reply_enabled INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE lead_campaigns ADD COLUMN enabled INTEGER NOT NULL DEFAULT 1",
            "ALTER TABLE lead_campaigns ADD COLUMN topic TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE lead_campaigns ADD COLUMN reply_mode TEXT NOT NULL DEFAULT 'ai_topic'",
            "ALTER TABLE lead_campaigns ADD COLUMN script_templates_json TEXT NOT NULL DEFAULT '[]'",
            "ALTER TABLE lead_captures ADD COLUMN aweme_author TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE lead_captures ADD COLUMN comment_id TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE lead_captures ADD COLUMN peer_nickname TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE lead_captures ADD COLUMN score INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE lead_captures ADD COLUMN score_reason TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE lead_captures ADD COLUMN draft_reply TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE lead_captures ADD COLUMN draft_model TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE lead_captures ADD COLUMN dm_inbound INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE lead_captures ADD COLUMN dm_inbound_at REAL",
            "ALTER TABLE lead_captures ADD COLUMN converted_at REAL",
            "ALTER TABLE lead_captures ADD COLUMN note TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE lead_captures ADD COLUMN cid TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE lead_captures ADD COLUMN peer_name TEXT DEFAULT ''",
            "ALTER TABLE lead_captures ADD COLUMN intent_score INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE lead_captures ADD COLUMN intent_reason TEXT DEFAULT ''",
            "ALTER TABLE lead_captures ADD COLUMN reply_draft TEXT DEFAULT ''",
            "ALTER TABLE lead_captures ADD COLUMN like_status TEXT NOT NULL DEFAULT 'not_supported'",
            "ALTER TABLE lead_captures ADD COLUMN aweme_author_sec_uid TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE lead_captures ADD COLUMN aweme_cover TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE lead_captures ADD COLUMN aweme_create_time REAL",
            "ALTER TABLE lead_captures ADD COLUMN aweme_comment_count INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE lead_captures ADD COLUMN aweme_digg_count INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE lead_captures ADD COLUMN peer_ip_label TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE lead_captures ADD COLUMN comment_digg_count INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE lead_captures ADD COLUMN comment_create_time REAL",
            "ALTER TABLE lead_captures ADD COLUMN intent_tags_json TEXT NOT NULL DEFAULT '[]'",
            "ALTER TABLE lead_captures ADD COLUMN recommended_action TEXT NOT NULL DEFAULT 'reply'",
            "ALTER TABLE lead_captures ADD COLUMN video_relevance_score INTEGER NOT NULL DEFAULT 0",
        )
        with self.store._lock:
            self.store._conn.executescript(ddl)
            for sql in alters:
                try:
                    self.store._conn.execute(sql)
                except sqlite3.OperationalError:
                    pass
            self.store._conn.commit()
            cache = getattr(self.store, "_cols_cache", None)
            if isinstance(cache, dict):
                cache.pop("lead_campaigns", None)
                cache.pop("lead_captures", None)

    def _raw_query(self, sql: str, args: Sequence[Any] = ()) -> List[Dict[str, Any]]:
        if self._has_sql_conn():
            with self.store._lock:
                rows = self.store._conn.execute(sql, tuple(args)).fetchall()
                return [dict(r) for r in rows]
        return list(self.store.query(sql, tuple(args)))

    def _raw_query_one(self, sql: str, args: Sequence[Any] = ()) -> Optional[Dict[str, Any]]:
        if self._has_sql_conn():
            with self.store._lock:
                row = self.store._conn.execute(sql, tuple(args)).fetchone()
                return dict(row) if row else None
        return self.store.query_one(sql, tuple(args))

    def _get_router(self) -> Any:
        rg = self._router_getter
        if callable(rg):
            try:
                return rg()
            except Exception:
                return None
        return rg

    def _router_ready(self, rt: Any) -> bool:
        if rt is None:
            return False
        reg = getattr(rt, "reg", None)
        if reg is None:
            return hasattr(rt, "chat")
        try:
            return bool(reg.resolve_chain(None))
        except Exception:
            return False

    def _setting(self, path: str, default: Any = None) -> Any:
        if self.settings is None:
            return default
        try:
            return self.settings.get(path, default)
        except Exception:
            return default

    @staticmethod
    def _decode_json_list(raw: Any) -> List[str]:
        if isinstance(raw, list):
            return [str(x) for x in raw if str(x).strip()]
        if not raw:
            return []
        try:
            val = json.loads(str(raw))
            if isinstance(val, list):
                return [str(x) for x in val if str(x).strip()]
        except Exception:
            pass
        return []

    def _norm_campaign(self, row: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        if not row:
            return None
        out = dict(row)
        keywords = self._decode_json_list(out.pop("keywords_json", "[]"))
        exclude_keywords = self._decode_json_list(out.pop("exclude_keywords_json", "[]"))
        target_aweme_ids = self._decode_json_list(out.pop("target_aweme_ids_json", "[]"))
        target_rooms = self._decode_json_list(out.pop("target_rooms_json", "[]"))
        source_modes = self._decode_json_list(
            out.pop("source_modes_json", '["video_search","video_targets"]')
        )
        script_templates = self._decode_json_list(out.pop("script_templates_json", "[]"))
        topic = str(out.get("topic") or "").strip()
        raw_reply_mode = str(out.get("reply_mode") or "ai_topic").strip().lower()
        reply_mode = raw_reply_mode if raw_reply_mode in VALID_REPLY_MODES else "ai_topic"
        enabled = bool(out.get("enabled", 1))
        dry_run = bool(out.get("dry_run", 1))
        max_hr = int(out.get("max_per_hour") or 8)
        max_day = int(out.get("max_per_day") or 30)
        max_vid = int(out.get("max_per_video") or 2)
        min_ivl = float(out.get("min_interval_s") if out.get("min_interval_s") is not None else 25.0)
        max_ivl = float(out.get("max_interval_s") if out.get("max_interval_s") is not None else 55.0)
        min_score = int(out.get("min_score") if out.get("min_score") is not None else 20)

        out["keywords"] = keywords
        out["exclude_keywords"] = exclude_keywords
        out["target_aweme_ids"] = target_aweme_ids
        out["target_awemes"] = target_aweme_ids
        out["target_rooms"] = target_rooms
        out["source_modes"] = source_modes
        out["sources"] = source_modes
        out["preset_key"] = out.get("industry") or "ride_hailing"
        out["enabled"] = enabled
        out["status"] = "active" if enabled else "paused"
        out["auto_reply_enabled"] = bool(out.get("auto_reply_enabled", 0))
        out["dry_run"] = dry_run
        out["max_per_hour"] = max_hr
        out["max_per_day"] = max_day
        out["max_per_video"] = max_vid
        out["min_interval_s"] = min_ivl
        out["max_interval_s"] = max_ivl
        out["min_score"] = min_score
        out["persona"] = str(out.get("reply_prompt") or "")
        out["topic"] = topic
        out["reply_mode"] = reply_mode
        out["script_templates"] = script_templates
        out["risk_config"] = {
            "min_interval_s": min_ivl,
            "max_interval_s": max_ivl,
            "hourly_limit": max_hr,
            "daily_limit": max_day,
            "max_per_video": max_vid,
            "dry_run": dry_run,
        }
        return out

    def _norm_lead(self, row: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        if not row:
            return None
        out = dict(row)
        raw_kw = out.get("matched_keywords_json") or "[]"
        matched = self._decode_json_list(raw_kw)
        out["matched_keywords"] = matched
        out["matched_keywords_json"] = (
            raw_kw if isinstance(raw_kw, str) else json.dumps(matched, ensure_ascii=False)
        )
        # 兼容 store.py 原生列名与对外别名
        cid_val = str(out.get("cid") or out.get("comment_id") or "")
        peer_name = str(out.get("peer_name") or out.get("peer_nickname") or "")
        score_val = int(out.get("intent_score") or out.get("score") or 0)
        reason_val = str(out.get("intent_reason") or out.get("score_reason") or "")
        draft_val = str(out.get("reply_draft") or out.get("draft_reply") or "")
        status_val = str(out.get("reply_status") or "new")

        out["cid"] = cid_val
        out["comment_id"] = cid_val
        out["peer_name"] = peer_name
        out["peer_nickname"] = peer_name
        out["intent_score"] = score_val
        out["score"] = score_val
        out["intent_reason"] = reason_val
        out["score_reason"] = reason_val
        out["reply_draft"] = draft_val
        out["draft_reply"] = draft_val
        out["reply_status"] = status_val
        out["status"] = status_val
        out["dm_inbound"] = bool(out.get("dm_inbound")) or status_val in ("dm_inbound", "converted")

        aweme_id_val = str(out.get("aweme_id") or "").strip()
        aweme_author_val = str(out.get("aweme_author") or "").strip()
        aweme_author_sec_uid = str(out.get("aweme_author_sec_uid") or "").strip()
        peer_sec_uid_val = str(out.get("peer_sec_uid") or "").strip()

        out["aweme_author"] = aweme_author_val
        out["aweme_author_sec_uid"] = aweme_author_sec_uid
        out["aweme_cover"] = str(out.get("aweme_cover") or "").strip()
        out["aweme_create_time"] = _safe_ts(out.get("aweme_create_time"))
        out["aweme_comment_count"] = max(0, _safe_int(out.get("aweme_comment_count"), 0))
        out["aweme_digg_count"] = max(0, _safe_int(out.get("aweme_digg_count"), 0))
        out["peer_ip_label"] = str(out.get("peer_ip_label") or "").strip()
        out["comment_digg_count"] = max(0, _safe_int(out.get("comment_digg_count"), 0))
        out["comment_create_time"] = _safe_ts(out.get("comment_create_time"))
        out["video_url"] = f"https://www.douyin.com/video/{aweme_id_val}" if aweme_id_val else ""
        out["author_url"] = (
            f"https://www.douyin.com/user/{aweme_author_sec_uid}" if aweme_author_sec_uid else ""
        )
        out["peer_url"] = (
            f"https://www.douyin.com/user/{peer_sec_uid_val}" if peer_sec_uid_val else ""
        )

        raw_tags = out.get("intent_tags_json")
        decoded_tags = self._decode_json_list(raw_tags)
        raw_action = str(out.get("recommended_action") or "").strip()
        need_lazy_intent = (not decoded_tags) or (raw_action not in ("reply_and_dm", "reply", "observe"))
        if need_lazy_intent:
            ci = classify_comment_intent(
                str(out.get("comment_text") or ""),
                matched,
                ip_label=out["peer_ip_label"],
                score=score_val,
            )
            if not decoded_tags:
                decoded_tags = ci["intent_tags"]
            if (raw_action not in ("reply_and_dm", "reply", "observe")) or (
                not self._decode_json_list(raw_tags) and raw_action == "reply"
            ):
                raw_action = ci["recommended_action"]

        out["intent_tags"] = decoded_tags
        out["intent_tags_json"] = json.dumps(decoded_tags, ensure_ascii=False)
        out["recommended_action"] = raw_action
        out["relevance_level"] = (
            "high" if score_val >= 75 else ("medium" if score_val >= 55 else "normal")
        )
        out["video_relevance_score"] = max(0, _safe_int(out.get("video_relevance_score"), 0))
        out["dm_opener"] = build_dm_opener(out)
        return out

    def _safe_self_uid(self, ac: Any) -> str:
        try:
            sm = getattr(getattr(ac, "acct", None), "sign_material", None) or {}
            uid = str(sm.get("uid") or "").strip()
            if uid:
                return uid
        except Exception:
            pass
        return ""
