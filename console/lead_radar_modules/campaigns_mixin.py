# -*- coding: utf-8 -*-
"""Campaign CRUD, owner isolation, usage quotas, and risk control assessment."""
from __future__ import annotations

import json
import uuid
from typing import Any, Dict, List, Optional, Tuple

from ._runtime import time
from .extractors import _clean_script_templates, _clean_str_list, extract_aweme_ids
from .presets import LEAD_PRESETS, VALID_REPLY_MODES, VALID_SOURCE_MODES


class LeadCampaignsMixin:
    """Campaign lifecycle management and rate-limit/risk guardrails."""

    def _usage_counts(
        self,
        account_id: Optional[str] = None,
        campaign_id: Optional[str] = None,
        owner_id: Optional[str] = None,
        is_admin: bool = True,
    ) -> Tuple[int, int]:
        """从 lead_captures 统计近 1 小时与近 24 小时已真实回复条数。"""
        now = time.time()
        where = ["(reply_status='replied' OR (replied_at IS NOT NULL AND replied_at > 0))"]
        args: List[Any] = []
        if not is_admin:
            oid = str(owner_id or "").strip()
            if owner_id is not None and not oid:
                return 0, 0
            if oid:
                where.append("owner_id=?")
                args.append(oid)
        if account_id:
            where.append("account_id=?")
            args.append(str(account_id))
        elif campaign_id:
            where.append("campaign_id=?")
            args.append(str(campaign_id))
        cond = " AND ".join(where)
        r_hour = self._raw_query_one(
            f"SELECT COUNT(*) AS n FROM lead_captures WHERE {cond} "
            "AND COALESCE(replied_at, updated_at, created_at) >= ?",
            tuple(args) + (now - 3600.0,),
        )
        r_day = self._raw_query_one(
            f"SELECT COUNT(*) AS n FROM lead_captures WHERE {cond} "
            "AND COALESCE(replied_at, updated_at, created_at) >= ?",
            tuple(args) + (now - 86400.0,),
        )
        hr_cnt = int((r_hour or {}).get("n") or 0)
        day_cnt = int((r_day or {}).get("n") or 0)
        if account_id:
            try:
                ev_hr = self._raw_query_one(
                    "SELECT COUNT(*) AS n FROM event_log "
                    "WHERE topic='leads.video_batch_comment' AND account_id=? AND ts >= ?",
                    (str(account_id), now - 3600.0),
                )
                ev_day = self._raw_query_one(
                    "SELECT COUNT(*) AS n FROM event_log "
                    "WHERE topic='leads.video_batch_comment' AND account_id=? AND ts >= ?",
                    (str(account_id), now - 86400.0),
                )
                hr_cnt += int((ev_hr or {}).get("n") or 0)
                day_cnt += int((ev_day or {}).get("n") or 0)
            except Exception:
                pass
        return hr_cnt, day_cnt

    def risk_assessment(
        self,
        account_id: Optional[str] = None,
        campaign: Optional[Dict[str, Any]] = None,
        owner_id: Optional[str] = None,
        is_admin: bool = True,
    ) -> Dict[str, Any]:
        """诚实透明的能力边界与防封风控状态评估。"""
        camp = campaign or {}
        eff_acct = str(account_id or camp.get("account_id") or "").strip()
        camp_id = str(camp.get("id") or "").strip() or None
        hourly_used, daily_used = self._usage_counts(
            account_id=eff_acct or None,
            campaign_id=None if eff_acct else camp_id,
            owner_id=owner_id,
            is_admin=is_admin,
        )
        max_hr = max(1, int(camp.get("max_per_hour") or 8))
        max_day = max(1, int(camp.get("max_per_day") or 30))
        max_vid = max(1, int(camp.get("max_per_video") or 2))
        min_ivl = max(
            0.0,
            float(camp.get("min_interval_s") if camp.get("min_interval_s") is not None else 25.0),
        )
        max_ivl = max(
            min_ivl,
            float(camp.get("max_interval_s") if camp.get("max_interval_s") is not None else 55.0),
        )

        rem_hr = max(0, max_hr - hourly_used)
        rem_day = max(0, max_day - daily_used)
        allow_write = bool(self._setting("security.allow_write", False))
        comment_ai_dry_run = bool(self._setting("comment_ai.dry_run", False))
        comment_real_send_enabled = bool(allow_write and (not comment_ai_dry_run))
        dry_run = bool(camp.get("dry_run", True)) if camp else True
        can_live_publish = bool(
            comment_real_send_enabled and (not dry_run) and rem_hr > 0 and rem_day > 0
        )

        risk_level = "low"
        if not can_live_publish:
            risk_level = "guarded"
        elif min_ivl < 15.0 or max_hr > 15 or max_day > 60:
            risk_level = "elevated"

        return {
            "account_id": eff_acct,
            "comment_publish_ready": True,
            "comment_publish_endpoint": "/aweme/v1/web/comment/publish",
            "comment_real_send_enabled": comment_real_send_enabled,
            "comment_ai_dry_run": comment_ai_dry_run,
            "comment_digg_supported": False,
            "comment_digg_explanation": (
                "PC Web comment/digg 接口未验证且极易触发 status_code=8 风控；"
                "系统优先采用「低频语境化评论回复 + 主页简介钩子 + 被动私信承接」"
                "转化链路，避免高风险批量点赞或主动陌生人私信打扰。"
            ),
            "stranger_dm_create_supported": False,
            "stranger_dm_explanation": (
                "抖音服务端拦截陌生人主动建会话 (/v2/conversation/create)；"
                "请通过评论区同行答疑 + 主页简介钩子吸引司机主动发私信，由私信 AI 自动衔接。"
            ),
            "usage": {
                "hourly_used": hourly_used,
                "hourly_limit": max_hr,
                "daily_used": daily_used,
                "daily_limit": max_day,
                "max_per_hour": max_hr,
                "max_per_day": max_day,
                "max_per_video": max_vid,
            },
            "remaining_safe_budget": {
                "hourly": rem_hr,
                "daily": rem_day,
                "effective": min(rem_hr, rem_day),
            },
            "safety_gates": {
                "security_allow_write": allow_write,
                "comment_ai_dry_run": comment_ai_dry_run,
                "comment_real_send_enabled": comment_real_send_enabled,
                "campaign_dry_run": dry_run,
                "confirm_required": True,
                "can_live_publish": can_live_publish,
                "pacing_interval_s": {"min": min_ivl, "max": max_ivl},
            },
            "risk_level": risk_level,
            "recommendations": [
                "建议单号控制在每小时 <= 8 条、每天 <= 30 条回复，单视频 <= 2 条，间隔 25-60 秒。",
                "评论区仅以同行/调度口吻答疑并引导看主页或私信，勿直接留微信号/手机号/外链。",
                "若搜索触发 verify_check，可切换为「指定视频链接」或「直播间弹幕」线索来源。",
            ],
        }

    def _assert_owner_for_campaign(
        self,
        row: Optional[Dict[str, Any]],
        owner_id: str,
        is_admin: bool,
    ) -> Optional[Dict[str, Any]]:
        if row is None:
            return None
        if not is_admin:
            oid = str(owner_id or "").strip()
            if not oid or str(row.get("owner_id") or "") != oid:
                raise PermissionError("无权访问其他用户的获客任务")
        return row

    def list_campaigns(
        self,
        owner_id: str,
        is_admin: bool,
        account_id: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        where: List[str] = []
        args: List[Any] = []
        if not is_admin:
            oid = str(owner_id or "").strip()
            if not oid:
                return []
            where.append("owner_id=?")
            args.append(oid)
        if account_id is not None and str(account_id).strip():
            where.append("account_id=?")
            args.append(str(account_id).strip())
        sql = "SELECT * FROM lead_campaigns"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY updated_at DESC, created_at DESC"
        rows = self._raw_query(sql, args)
        return [c for c in (self._norm_campaign(r) for r in rows) if c is not None]

    def get_campaign(
        self,
        cid: str,
        owner_id: str,
        is_admin: bool,
    ) -> Optional[Dict[str, Any]]:
        row = self._raw_query_one(
            "SELECT * FROM lead_campaigns WHERE id=?", (str(cid or "").strip(),)
        )
        row = self._assert_owner_for_campaign(row, owner_id, is_admin)
        return self._norm_campaign(row)

    def create_campaign(self, owner_id: str, data: Dict[str, Any]) -> Dict[str, Any]:
        oid = str(owner_id or "").strip()
        if not oid:
            raise ValueError("owner_id 不能为空")
        d = dict(data or {})
        name = str(d.get("name") or "").strip()
        if not name:
            raise ValueError("任务名称 name 不能为空")
        raw_ind = str(d.get("industry") or d.get("preset_key") or "ride_hailing").strip() or "ride_hailing"
        industry = raw_ind if raw_ind in LEAD_PRESETS else ("ride_hailing" if "ride" in raw_ind.lower() else "general")
        preset = LEAD_PRESETS[industry]

        if "keywords" in d and d.get("keywords") is not None:
            keywords = _clean_str_list(d.get("keywords"))
        else:
            keywords = list(preset["keywords"])

        if "exclude_keywords" in d and d.get("exclude_keywords") is not None:
            exclude_keywords = _clean_str_list(d.get("exclude_keywords"))
        else:
            exclude_keywords = list(preset["exclude_keywords"])

        raw_targets = d.get("target_aweme_ids") if d.get("target_aweme_ids") is not None else d.get("target_awemes")
        target_aweme_ids = extract_aweme_ids(raw_targets)
        target_rooms = _clean_str_list(d.get("target_rooms"))

        raw_modes = d.get("source_modes") if d.get("source_modes") is not None else d.get("sources")
        if raw_modes is None:
            source_modes = ["video_search", "video_targets"]
        else:
            source_modes = [m for m in _clean_str_list(raw_modes) if m in VALID_SOURCE_MODES]
            if not source_modes:
                raise ValueError("source_modes 至少包含一个有效来源: %s" % list(VALID_SOURCE_MODES))

        if d.get("enabled") is not None:
            enabled = bool(d.get("enabled"))
        elif d.get("status") is not None:
            st = str(d.get("status") or "active").strip()
            if st not in ("active", "paused"):
                raise ValueError("status 仅支持 active / paused")
            enabled = st == "active"
        else:
            enabled = True

        rcfg = d.get("risk_config") if isinstance(d.get("risk_config"), dict) else {}
        dry_run = bool(
            d.get("dry_run")
            if d.get("dry_run") is not None
            else rcfg.get("dry_run", True)
        )
        max_per_hour = max(
            1,
            min(int(d.get("max_per_hour") or rcfg.get("hourly_limit") or 8), 60),
        )
        max_per_day = max(
            1,
            min(int(d.get("max_per_day") or rcfg.get("daily_limit") or 30), 200),
        )
        max_per_video = max(
            1,
            min(int(d.get("max_per_video") or rcfg.get("max_per_video") or 2), 20),
        )
        min_ivl_raw = (
            d.get("min_interval_s")
            if d.get("min_interval_s") is not None
            else rcfg.get("min_interval_s", 25.0)
        )
        max_ivl_raw = (
            d.get("max_interval_s")
            if d.get("max_interval_s") is not None
            else rcfg.get("max_interval_s", 55.0)
        )
        min_interval_s = max(0.0, min(float(min_ivl_raw), 600.0))
        max_interval_s = max(min_interval_s, min(float(max_ivl_raw), 900.0))
        min_score = max(0, min(int(d.get("min_score") if d.get("min_score") is not None else 20), 100))

        cid = str(d.get("id") or "").strip() or uuid.uuid4().hex[:12]
        account_id = str(d.get("account_id") or "").strip()
        reply_style = str(d.get("reply_style") or preset["default_reply_style"]).strip()
        reply_prompt = str(d.get("reply_prompt") or d.get("persona") or "").strip()
        raw_hook = d.get("profile_hook")
        if isinstance(raw_hook, dict):
            profile_hook = str(raw_hook.get("bio") or preset["default_profile_hook"]).strip()
        elif raw_hook is not None:
            profile_hook = str(raw_hook).strip()
        else:
            profile_hook = preset["default_profile_hook"]
        city = str(d.get("city") or "").strip()
        topic = str(d.get("topic") or "").strip()[:200]
        raw_rm = str(d.get("reply_mode") or "ai_topic").strip().lower()
        if raw_rm not in VALID_REPLY_MODES:
            raise ValueError("reply_mode 仅支持 ai_topic / template_batch")
        script_templates = _clean_script_templates(d.get("script_templates"))
        auto_reply_enabled = 1 if bool(d.get("auto_reply_enabled", False)) else 0
        now = time.time()

        status_str = "active" if enabled else "paused"
        vals = (
            cid, oid, account_id, name[:120], industry, status_str,
            json.dumps(keywords, ensure_ascii=False),
            json.dumps(exclude_keywords, ensure_ascii=False),
            json.dumps(source_modes, ensure_ascii=False),
            json.dumps(target_aweme_ids, ensure_ascii=False),
            profile_hook[:1000], reply_style[:64],
            max_per_hour, max_per_day, max_per_video,
            min_interval_s, max_interval_s,
            1 if dry_run else 0, auto_reply_enabled, 1 if enabled else 0,
            None, now, now,
            reply_prompt[:2000], city[:64], json.dumps(target_rooms, ensure_ascii=False),
            min_score, "",
            topic, raw_rm, json.dumps(script_templates, ensure_ascii=False),
        )
        sql = (
            "INSERT INTO lead_campaigns("
            "id,owner_id,account_id,name,industry,status,"
            "keywords_json,exclude_keywords_json,source_modes_json,target_aweme_ids_json,"
            "profile_hook,reply_style,"
            "max_per_hour,max_per_day,max_per_video,min_interval_s,max_interval_s,"
            "dry_run,auto_reply_enabled,enabled,last_scan_at,created_at,updated_at,"
            "reply_prompt,city,target_rooms_json,min_score,last_error,"
            "topic,reply_mode,script_templates_json"
            ") VALUES(%s)" % ",".join("?" * len(vals))
        )
        if self._has_sql_conn():
            with self.store._lock:
                self.store._conn.execute(sql, vals)
                self.store._conn.commit()
        else:
            raise RuntimeError("Store 不支持同步 SQLite 写入")

        created = self.get_campaign(cid, oid, is_admin=True)
        assert created is not None
        return created

    def update_campaign(
        self,
        cid: str,
        owner_id: str,
        is_admin: bool,
        data: Dict[str, Any],
    ) -> Optional[Dict[str, Any]]:
        existing = self.get_campaign(cid, owner_id, is_admin)
        if existing is None:
            return None
        d = dict(data or {})
        rcfg = d.get("risk_config") if isinstance(d.get("risk_config"), dict) else {}
        sets: List[str] = []
        args: List[Any] = []

        if "name" in d and d["name"] is not None:
            nm = str(d["name"]).strip()
            if not nm:
                raise ValueError("任务名称不能为空")
            sets.append("name=?")
            args.append(nm[:120])
        if "account_id" in d and d["account_id"] is not None:
            sets.append("account_id=?")
            args.append(str(d["account_id"]).strip())
        if "industry" in d and d["industry"] is not None:
            ind = str(d["industry"]).strip()
            sets.append("industry=?")
            args.append(ind if ind in LEAD_PRESETS else "general")
        if "enabled" in d and d["enabled"] is not None:
            en_v = bool(d["enabled"])
            sets.extend(["enabled=?", "status=?"])
            args.extend([1 if en_v else 0, "active" if en_v else "paused"])
        elif "status" in d and d["status"] is not None:
            st = str(d["status"]).strip()
            if st not in ("active", "paused"):
                raise ValueError("status 仅支持 active / paused")
            sets.extend(["enabled=?", "status=?"])
            args.extend([1 if st == "active" else 0, st])
        if "keywords" in d and d["keywords"] is not None:
            sets.append("keywords_json=?")
            args.append(json.dumps(_clean_str_list(d["keywords"]), ensure_ascii=False))
        if "exclude_keywords" in d and d["exclude_keywords"] is not None:
            sets.append("exclude_keywords_json=?")
            args.append(json.dumps(_clean_str_list(d["exclude_keywords"]), ensure_ascii=False))
        raw_targets = d.get("target_aweme_ids") if d.get("target_aweme_ids") is not None else d.get("target_awemes")
        if raw_targets is not None:
            sets.append("target_aweme_ids_json=?")
            args.append(json.dumps(extract_aweme_ids(raw_targets), ensure_ascii=False))
        if "target_rooms" in d and d["target_rooms"] is not None:
            sets.append("target_rooms_json=?")
            args.append(json.dumps(_clean_str_list(d["target_rooms"]), ensure_ascii=False))
        raw_modes = d.get("source_modes") if d.get("source_modes") is not None else d.get("sources")
        if raw_modes is not None:
            modes = [m for m in _clean_str_list(raw_modes) if m in VALID_SOURCE_MODES]
            if not modes:
                raise ValueError("source_modes 不能为空")
            sets.append("source_modes_json=?")
            args.append(json.dumps(modes, ensure_ascii=False))
        if "reply_style" in d and d["reply_style"] is not None:
            sets.append("reply_style=?")
            args.append(str(d["reply_style"]).strip()[:64])
        raw_prompt = d.get("reply_prompt") if d.get("reply_prompt") is not None else d.get("persona")
        if raw_prompt is not None:
            sets.append("reply_prompt=?")
            args.append(str(raw_prompt).strip()[:2000])
        if "profile_hook" in d and d["profile_hook"] is not None:
            hk = d["profile_hook"]
            hk_s = str(hk.get("bio") or "") if isinstance(hk, dict) else str(hk)
            sets.append("profile_hook=?")
            args.append(hk_s.strip()[:1000])
        if "city" in d and d["city"] is not None:
            sets.append("city=?")
            args.append(str(d["city"]).strip()[:64])
        if "topic" in d and d["topic"] is not None:
            sets.append("topic=?")
            args.append(str(d["topic"]).strip()[:200])
        if "reply_mode" in d and d["reply_mode"] is not None:
            rm_val = str(d["reply_mode"]).strip().lower()
            if rm_val not in VALID_REPLY_MODES:
                raise ValueError("reply_mode 仅支持 ai_topic / template_batch")
            sets.append("reply_mode=?")
            args.append(rm_val)
        if "script_templates" in d and d["script_templates"] is not None:
            sets.append("script_templates_json=?")
            args.append(json.dumps(_clean_script_templates(d["script_templates"]), ensure_ascii=False))

        dry_val = d.get("dry_run") if d.get("dry_run") is not None else rcfg.get("dry_run")
        if dry_val is not None:
            sets.append("dry_run=?")
            args.append(1 if bool(dry_val) else 0)
        hr_val = d.get("max_per_hour") if d.get("max_per_hour") is not None else rcfg.get("hourly_limit")
        if hr_val is not None:
            sets.append("max_per_hour=?")
            args.append(max(1, min(int(hr_val), 60)))
        day_val = d.get("max_per_day") if d.get("max_per_day") is not None else rcfg.get("daily_limit")
        if day_val is not None:
            sets.append("max_per_day=?")
            args.append(max(1, min(int(day_val), 200)))
        vid_val = d.get("max_per_video") if d.get("max_per_video") is not None else rcfg.get("max_per_video")
        if vid_val is not None:
            sets.append("max_per_video=?")
            args.append(max(1, min(int(vid_val), 20)))

        new_min = existing["min_interval_s"]
        new_max = existing["max_interval_s"]
        min_val = d.get("min_interval_s") if d.get("min_interval_s") is not None else rcfg.get("min_interval_s")
        max_val = d.get("max_interval_s") if d.get("max_interval_s") is not None else rcfg.get("max_interval_s")
        if min_val is not None:
            new_min = max(0.0, min(float(min_val), 600.0))
            sets.append("min_interval_s=?")
            args.append(new_min)
        if max_val is not None:
            new_max = max(new_min, min(float(max_val), 900.0))
            sets.append("max_interval_s=?")
            args.append(new_max)
        elif min_val is not None and new_max < new_min:
            sets.append("max_interval_s=?")
            args.append(new_min)
        if "min_score" in d and d["min_score"] is not None:
            sets.append("min_score=?")
            args.append(max(0, min(int(d["min_score"]), 100)))

        if not sets:
            return existing
        sets.append("updated_at=?")
        args.append(time.time())
        args.append(str(cid))
        with self.store._lock:
            self.store._conn.execute(
                "UPDATE lead_campaigns SET %s WHERE id=?" % ",".join(sets),
                tuple(args),
            )
            self.store._conn.commit()
        return self.get_campaign(cid, owner_id, is_admin)

    def delete_campaign(self, cid: str, owner_id: str, is_admin: bool) -> bool:
        existing = self.get_campaign(cid, owner_id, is_admin)
        if existing is None:
            return False
        with self.store._lock:
            self.store._conn.execute("DELETE FROM lead_captures WHERE campaign_id=?", (str(cid),))
            cur = self.store._conn.execute("DELETE FROM lead_campaigns WHERE id=?", (str(cid),))
            self.store._conn.commit()
            return bool(cur.rowcount > 0)

    get_risk_status = risk_assessment
