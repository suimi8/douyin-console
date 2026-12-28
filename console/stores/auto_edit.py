# -*- coding: utf-8 -*-
"""录像分段索引、自动剪辑项目/异步任务与直播无人值守规则流水。"""
from __future__ import annotations

import json
import time
import uuid
from typing import Any, Dict, List, Optional

class AutoEditMixin:
    """录像分段索引、自动剪辑项目/异步任务与直播无人值守规则流水。"""

    # ------------------------------------------------------------ 录像分段索引 (recording_segments)
    @staticmethod
    def _json_str(val: Any, default: str = "{}") -> str:
        if val is None:
            return default
        if isinstance(val, str):
            return val
        try:
            return json.dumps(val, ensure_ascii=False)
        except Exception:
            return default

    def upsert_recording_segment(
        self,
        owner_id: str = "",
        account_id: str = "",
        room_id: str = "",
        anchor: str = "",
        file_path: str = "",
        started_at: float = 0.0,
        ended_at: float = 0.0,
        duration_s: float = 0.0,
        size_bytes: int = 0,
        width: int = 0,
        height: int = 0,
        *,
        segment_id: Optional[str] = None,
        id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """按 file_path 幂等写入或更新一条录像分段索引记录。"""
        fp = str(file_path or "").strip()
        if not fp:
            raise ValueError("file_path 不能为空")
        sid = str(segment_id or id or "").strip() or ("rseg_" + uuid.uuid4().hex[:16])
        oid = str(owner_id or "").strip()
        aid = str(account_id or "").strip()
        rid = str(room_id or "").strip()
        anc = str(anchor or "").strip()
        st_at = max(0.0, float(started_at or 0.0))
        ed_at = max(0.0, float(ended_at or 0.0))
        dur = max(0.0, float(duration_s or 0.0))
        sz = max(0, int(size_bytes or 0))
        w = max(0, int(width or 0))
        h = max(0, int(height or 0))
        now = time.time()
        with self._lock:
            self._conn.execute(
                "INSERT INTO recording_segments"
                "(id, owner_id, account_id, room_id, anchor, file_path, "
                " started_at, ended_at, duration_s, size_bytes, width, height, created_at) "
                "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(file_path) DO UPDATE SET "
                "owner_id = CASE WHEN excluded.owner_id <> '' THEN excluded.owner_id ELSE recording_segments.owner_id END, "
                "account_id = CASE WHEN excluded.account_id <> '' THEN excluded.account_id ELSE recording_segments.account_id END, "
                "room_id = CASE WHEN excluded.room_id <> '' THEN excluded.room_id ELSE recording_segments.room_id END, "
                "anchor = CASE WHEN excluded.anchor <> '' THEN excluded.anchor ELSE recording_segments.anchor END, "
                "started_at = CASE WHEN excluded.started_at > 0 THEN excluded.started_at ELSE recording_segments.started_at END, "
                "ended_at = CASE WHEN excluded.ended_at > 0 THEN excluded.ended_at ELSE recording_segments.ended_at END, "
                "duration_s = CASE WHEN excluded.duration_s > 0 THEN excluded.duration_s ELSE recording_segments.duration_s END, "
                "size_bytes = CASE WHEN excluded.size_bytes > 0 THEN excluded.size_bytes ELSE recording_segments.size_bytes END, "
                "width = CASE WHEN excluded.width > 0 THEN excluded.width ELSE recording_segments.width END, "
                "height = CASE WHEN excluded.height > 0 THEN excluded.height ELSE recording_segments.height END",
                (sid, oid, aid, rid, anc, fp, st_at, ed_at, dur, sz, w, h, now),
            )
            self._conn.commit()
            row = self._conn.execute(
                "SELECT * FROM recording_segments WHERE file_path=?", (fp,)
            ).fetchone()
            return dict(row) if row else {
                "id": sid, "owner_id": oid, "account_id": aid, "room_id": rid,
                "anchor": anc, "file_path": fp, "started_at": st_at,
                "ended_at": ed_at, "duration_s": dur, "size_bytes": sz,
                "width": w, "height": h, "created_at": now,
            }

    def list_recording_segments(
        self,
        owner_id: str,
        room_id: Optional[str] = None,
        limit: int = 100,
    ) -> List[Dict[str, Any]]:
        """按租户（及可选房间号）倒序列出录像分段索引。"""
        oid = str(owner_id or "").strip()
        if not oid:
            return []
        lim = max(1, min(int(limit or 100), 1000))
        rid = str(room_id or "").strip()
        if rid:
            return self.query(
                "SELECT * FROM recording_segments "
                "WHERE owner_id=? AND room_id=? "
                "ORDER BY started_at DESC, created_at DESC LIMIT ?",
                (oid, rid, lim),
            )
        return self.query(
            "SELECT * FROM recording_segments "
            "WHERE owner_id=? "
            "ORDER BY started_at DESC, created_at DESC LIMIT ?",
            (oid, lim),
        )

    # ------------------------------------------------------------ 自动剪辑项目 (auto_edit_projects)
    def upsert_auto_edit_project(
        self,
        owner_id: str,
        title: Optional[str] = None,
        mode: Optional[str] = None,
        status: Optional[str] = None,
        edl_json: Any = None,
        source_summary: Any = None,
        proxy_path: Optional[str] = None,
        output_path: Optional[str] = None,
        output_asset_id: Optional[str] = None,
        duration_s: Optional[float] = None,
        error: Optional[str] = None,
        *,
        project_id: Optional[str] = None,
        id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """创建或更新自动剪辑项目（严格按 owner_id 隔离，防止跨租户覆盖）。"""
        oid = str(owner_id or "").strip()
        if not oid:
            raise ValueError("owner_id 不能为空")
        pid = str(project_id or id or "").strip()
        now = time.time()
        with self._lock:
            existing = None
            if pid:
                row = self._conn.execute(
                    "SELECT * FROM auto_edit_projects WHERE id=?", (pid,)
                ).fetchone()
                if row is not None:
                    existing = dict(row)
                    if str(existing.get("owner_id") or "") != oid:
                        raise PermissionError("无权修改其他租户的剪辑项目")
            if existing is not None:
                sets: List[str] = []
                params: List[Any] = []
                if title is not None:
                    sets.append("title=?")
                    params.append(str(title)[:200])
                if mode is not None:
                    sets.append("mode=?")
                    params.append(str(mode)[:32])
                if status is not None:
                    sets.append("status=?")
                    params.append(str(status)[:32])
                if edl_json is not None:
                    sets.append("edl_json=?")
                    params.append(self._json_str(edl_json, "{}"))
                if source_summary is not None:
                    sets.append("source_summary=?")
                    params.append(self._json_str(source_summary, "{}"))
                if proxy_path is not None:
                    sets.append("proxy_path=?")
                    params.append(str(proxy_path))
                if output_path is not None:
                    sets.append("output_path=?")
                    params.append(str(output_path))
                if output_asset_id is not None:
                    sets.append("output_asset_id=?")
                    params.append(str(output_asset_id)[:64])
                if duration_s is not None:
                    sets.append("duration_s=?")
                    params.append(max(0.0, float(duration_s or 0.0)))
                if error is not None:
                    sets.append("error=?")
                    params.append(str(error)[:2000])
                sets.append("updated_at=?")
                params.append(now)
                params.extend([pid, oid])
                self._conn.execute(
                    "UPDATE auto_edit_projects SET " + ", ".join(sets) +
                    " WHERE id=? AND owner_id=?",
                    tuple(params),
                )
            else:
                pid = pid or ("aep_" + uuid.uuid4().hex[:14])
                self._conn.execute(
                    "INSERT INTO auto_edit_projects"
                    "(id, owner_id, title, mode, status, edl_json, source_summary, "
                    " proxy_path, output_path, output_asset_id, duration_s, error, "
                    " created_at, updated_at) "
                    "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        pid,
                        oid,
                        str(title or "")[:200],
                        str(mode or "highlight")[:32],
                        str(status or "draft")[:32],
                        self._json_str(edl_json, "{}"),
                        self._json_str(source_summary, "{}"),
                        str(proxy_path or ""),
                        str(output_path or ""),
                        str(output_asset_id or "")[:64],
                        max(0.0, float(duration_s or 0.0)),
                        str(error or "")[:2000],
                        now,
                        now,
                    ),
                )
            self._conn.commit()
            saved = self._conn.execute(
                "SELECT * FROM auto_edit_projects WHERE id=? AND owner_id=?",
                (pid, oid),
            ).fetchone()
            return dict(saved) if saved else {"id": pid, "owner_id": oid, "updated_at": now}

    def get_auto_edit_project(
        self,
        project_id: str,
        owner_id: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """获取单个自动剪辑项目（传入 owner_id 时强制校验属主）。"""
        pid = str(project_id or "").strip()
        if not pid:
            return None
        if owner_id is not None:
            oid = str(owner_id).strip()
            if not oid:
                return None
            return self.query_one(
                "SELECT * FROM auto_edit_projects WHERE id=? AND owner_id=?",
                (pid, oid),
            )
        return self.query_one(
            "SELECT * FROM auto_edit_projects WHERE id=?",
            (pid,),
        )

    def list_auto_edit_projects(
        self,
        owner_id: str,
        limit: int = 50,
    ) -> List[Dict[str, Any]]:
        """按更新时间倒序列出指定租户的自动剪辑项目。"""
        oid = str(owner_id or "").strip()
        if not oid:
            return []
        lim = max(1, min(int(limit or 50), 200))
        return self.query(
            "SELECT * FROM auto_edit_projects WHERE owner_id=? "
            "ORDER BY updated_at DESC LIMIT ?",
            (oid, lim),
        )

    def delete_auto_edit_project(self, project_id: str, owner_id: str) -> bool:
        """删除指定租户的自动剪辑项目，并同步级联删除其关联任务记录。"""
        pid = str(project_id or "").strip()
        oid = str(owner_id or "").strip()
        if not pid or not oid:
            return False
        with self._lock:
            cur = self._conn.execute(
                "DELETE FROM auto_edit_projects WHERE id=? AND owner_id=?",
                (pid, oid),
            )
            deleted = cur.rowcount > 0
            if deleted:
                self._conn.execute(
                    "DELETE FROM auto_edit_jobs WHERE project_id=? AND owner_id=?",
                    (pid, oid),
                )
            self._conn.commit()
            return deleted

    async def recover_stale_auto_edit_jobs(self) -> int:
        """服务启动时将遗留的 queued/running 自动剪辑任务与僵尸 Autopilot 流水线标记为可重试中断态。"""
        now = time.time()
        with self._lock:
            cur = self._conn.execute(
                "UPDATE auto_edit_jobs "
                "SET status='failed', "
                "    error='服务重启导致任务中断，请重新发起', "
                "    finished_at=COALESCE(finished_at, ?), "
                "    updated_at=? "
                "WHERE status IN ('queued', 'running')",
                (now, now),
            )
            recovered = int(cur.rowcount or 0)
            cur_ap = self._conn.execute(
                "UPDATE auto_edit_autopilot_runs "
                "SET status='failed', "
                "    decision_reason='服务重启导致自动流水线中断，可一键重试', "
                "    updated_at=? "
                "WHERE status IN ('queued', 'judging', 'analyzing', 'rendering')",
                (now,),
            )
            recovered += int(cur_ap.rowcount or 0)
            self._conn.commit()
            return recovered

    # ------------------------------------------------------------ 自动剪辑异步任务 (auto_edit_jobs)
    def create_auto_edit_job(
        self,
        owner_id: str,
        project_id: str = "",
        kind: str = "render",
        status: str = "queued",
        stage: str = "",
        progress: float = 0.0,
        message: str = "",
        detail_json: Any = None,
        output_path: str = "",
        output_asset_id: str = "",
        error: str = "",
        *,
        job_id: Optional[str] = None,
        id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """创建一条自动剪辑后台任务记录。"""
        oid = str(owner_id or "").strip()
        if not oid:
            raise ValueError("owner_id 不能为空")
        jid = str(job_id or id or "").strip() or ("aej_" + uuid.uuid4().hex[:14])
        st = str(status or "queued")[:32]
        prog = max(0.0, min(1.0, float(progress or 0.0)))
        now = time.time()
        fin = now if st in ("done", "succeeded", "completed", "failed", "cancelled", "canceled") else None
        with self._lock:
            self._conn.execute(
                "INSERT INTO auto_edit_jobs"
                "(id, project_id, owner_id, kind, status, stage, progress, message, "
                " detail_json, output_path, output_asset_id, error, "
                " created_at, updated_at, finished_at) "
                "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    jid,
                    str(project_id or "").strip()[:64],
                    oid,
                    str(kind or "render")[:32],
                    st,
                    str(stage or "")[:64],
                    prog,
                    str(message or "")[:500],
                    self._json_str(detail_json, "{}"),
                    str(output_path or ""),
                    str(output_asset_id or "")[:64],
                    str(error or "")[:2000],
                    now,
                    now,
                    fin,
                ),
            )
            self._conn.commit()
            row = self._conn.execute(
                "SELECT * FROM auto_edit_jobs WHERE id=?", (jid,)
            ).fetchone()
            return dict(row) if row else {"id": jid, "owner_id": oid, "status": st}

    def update_auto_edit_job(
        self,
        job_id: str,
        *,
        status: Optional[str] = None,
        stage: Optional[str] = None,
        progress: Optional[float] = None,
        message: Optional[str] = None,
        detail_json: Any = None,
        output_path: Optional[str] = None,
        output_asset_id: Optional[str] = None,
        error: Optional[str] = None,
        finished_at: Optional[float] = None,
        owner_id: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """更新自动剪辑任务进度/阶段/状态/产物（终态自动补齐 finished_at）。"""
        jid = str(job_id or "").strip()
        if not jid:
            return None
        now = time.time()
        sets: List[str] = []
        params: List[Any] = []
        if status is not None:
            st = str(status)[:32]
            sets.append("status=?")
            params.append(st)
            if finished_at is None and st in (
                "done", "succeeded", "completed", "failed", "cancelled", "canceled"
            ):
                sets.append("finished_at=COALESCE(finished_at, ?)")
                params.append(now)
        if stage is not None:
            sets.append("stage=?")
            params.append(str(stage)[:64])
        if progress is not None:
            sets.append("progress=?")
            params.append(max(0.0, min(1.0, float(progress))))
        if message is not None:
            sets.append("message=?")
            params.append(str(message)[:500])
        if detail_json is not None:
            sets.append("detail_json=?")
            params.append(self._json_str(detail_json, "{}"))
        if output_path is not None:
            sets.append("output_path=?")
            params.append(str(output_path))
        if output_asset_id is not None:
            sets.append("output_asset_id=?")
            params.append(str(output_asset_id)[:64])
        if error is not None:
            sets.append("error=?")
            params.append(str(error)[:2000])
        if finished_at is not None:
            sets.append("finished_at=?")
            params.append(float(finished_at))
        sets.append("updated_at=?")
        params.append(now)

        where = "WHERE id=?"
        params.append(jid)
        if owner_id is not None:
            oid = str(owner_id).strip()
            if not oid:
                return None
            where += " AND owner_id=?"
            params.append(oid)

        with self._lock:
            cur = self._conn.execute(
                "UPDATE auto_edit_jobs SET " + ", ".join(sets) + " " + where,
                tuple(params),
            )
            self._conn.commit()
            if cur.rowcount <= 0:
                return None
            row = self._conn.execute(
                "SELECT * FROM auto_edit_jobs WHERE id=?", (jid,)
            ).fetchone()
            return dict(row) if row else None

    def get_auto_edit_job(
        self,
        job_id: str,
        owner_id: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """获取单条自动剪辑任务详情（传入 owner_id 时强制校验属主）。"""
        jid = str(job_id or "").strip()
        if not jid:
            return None
        if owner_id is not None:
            oid = str(owner_id).strip()
            if not oid:
                return None
            return self.query_one(
                "SELECT * FROM auto_edit_jobs WHERE id=? AND owner_id=?",
                (jid, oid),
            )
        return self.query_one(
            "SELECT * FROM auto_edit_jobs WHERE id=?",
            (jid,),
        )

    def list_auto_edit_jobs(
        self,
        owner_id: str,
        project_id: Optional[str] = None,
        limit: int = 50,
    ) -> List[Dict[str, Any]]:
        """按创建时间倒序列出指定租户（及可选项目）的自动剪辑任务。"""
        oid = str(owner_id or "").strip()
        if not oid:
            return []
        lim = max(1, min(int(limit or 50), 200))
        pid = str(project_id or "").strip()
        if pid:
            return self.query(
                "SELECT * FROM auto_edit_jobs "
                "WHERE owner_id=? AND project_id=? "
                "ORDER BY created_at DESC LIMIT ?",
                (oid, pid, lim),
            )
        return self.query(
            "SELECT * FROM auto_edit_jobs "
            "WHERE owner_id=? "
            "ORDER BY created_at DESC LIMIT ?",
            (oid, lim),
        )

    # ------------------------------------------------------------ 直播无人值守自动剪辑规则与决策流水
    def get_autopilot_rule(self, owner_id: str) -> Dict[str, Any]:
        oid = str(owner_id or "").strip()
        defaults: Dict[str, Any] = {
            "owner_id": oid,
            "enabled": False,
            "auto_record_on_live": True,
            "auto_edit_on_segment": True,
            "mode": "highlight",
            "platform": "douyin",
            "aspect_ratio": "9:16",
            "reframe_mode": "three_stage",
            "engine": "ffmpeg",
            "subtitle_style": "viral_yellow",
            "banner_enabled": True,
            "banner_style": "viral_gold",
            "bgm_asset_id": "",
            "bgm_volume": 0.18,
            "auto_bgm": False,
            "auto_cover": True,
            "watch_dir": "",
            "auto_queue_publish": False,
            "publish_account_id": "",
            "publish_delay_minutes": 15,
            "min_segment_s": 12.0,
            "min_speech_ratio": 0.15,
            "min_speech_chars": 10,
            "force_software": False,
            "updated_at": 0.0,
        }
        if not oid:
            return defaults
        row = self.query_one(
            "SELECT owner_id, enabled, config_json, updated_at FROM auto_edit_autopilot_rules WHERE owner_id=?",
            (oid,),
        )
        if not row:
            return defaults
        try:
            cfg = json.loads(row.get("config_json") or "{}")
            if isinstance(cfg, dict):
                defaults.update(cfg)
        except Exception:
            pass
        defaults["owner_id"] = oid
        defaults["enabled"] = bool(int(row.get("enabled") or 0))
        defaults["updated_at"] = float(row.get("updated_at") or 0.0)
        return defaults

    def upsert_autopilot_rule(self, owner_id: str, config: Dict[str, Any]) -> Dict[str, Any]:
        oid = str(owner_id or "").strip()
        if not oid:
            raise ValueError("owner_id 不能为空")
        cur = self.get_autopilot_rule(oid)
        merged = {**cur, **(config or {})}
        enabled = 1 if merged.get("enabled") else 0
        now = time.time()
        save_cfg = {k: v for k, v in merged.items() if k not in ("owner_id", "enabled", "updated_at")}
        with self._lock:
            self._conn.execute(
                "INSERT INTO auto_edit_autopilot_rules(owner_id, enabled, config_json, updated_at) "
                "VALUES(?, ?, ?, ?) ON CONFLICT(owner_id) DO UPDATE SET "
                "enabled=excluded.enabled, config_json=excluded.config_json, updated_at=excluded.updated_at",
                (oid, enabled, json.dumps(save_cfg, ensure_ascii=False), now),
            )
            self._conn.commit()
        return self.get_autopilot_rule(oid)

    def get_autopilot_run(self, run_id: str, owner_id: str = "") -> Optional[Dict[str, Any]]:
        rid = str(run_id or "").strip()
        if not rid:
            return None
        if owner_id:
            return self.query_one(
                "SELECT * FROM auto_edit_autopilot_runs WHERE id=? AND owner_id=?",
                (rid, str(owner_id).strip()),
            )
        return self.query_one("SELECT * FROM auto_edit_autopilot_runs WHERE id=?", (rid,))

    def get_autopilot_run_by_segment(self, owner_id: str, segment_id: str) -> Optional[Dict[str, Any]]:
        oid = str(owner_id or "").strip()
        sid = str(segment_id or "").strip()
        if not oid or not sid:
            return None
        return self.query_one(
            "SELECT * FROM auto_edit_autopilot_runs WHERE owner_id=? AND segment_id=? ORDER BY created_at DESC LIMIT 1",
            (oid, sid),
        )

    def create_autopilot_run(
        self, owner_id: str, *, segment_id: str = "", room_id: str = "", anchor: str = "",
        source_path: str = "", status: str = "queued", decision_reason: str = "",
    ) -> Dict[str, Any]:
        oid = str(owner_id or "").strip()
        rid = f"apr_{uuid.uuid4().hex[:14]}"
        now = time.time()
        with self._lock:
            self._conn.execute(
                "INSERT INTO auto_edit_autopilot_runs"
                "(id, owner_id, segment_id, room_id, anchor, source_path, status, score, decision_reason, "
                " project_id, output_asset_id, duration_s, subtitles_count, detail_json, created_at, updated_at) "
                "VALUES(?, ?, ?, ?, ?, ?, ?, 0, ?, '', '', 0, 0, '{}', ?, ?)",
                (rid, oid, str(segment_id or ""), str(room_id or ""), str(anchor or ""),
                 str(source_path or ""), str(status or "queued"), str(decision_reason or ""), now, now),
            )
            self._conn.commit()
        return self.query_one("SELECT * FROM auto_edit_autopilot_runs WHERE id=?", (rid,)) or {"id": rid}

    def update_autopilot_run(self, run_id: str, **fields: Any) -> Optional[Dict[str, Any]]:
        allowed = {
            "status", "score", "decision_reason", "project_id",
            "output_asset_id", "duration_s", "subtitles_count", "detail_json",
        }
        sets: List[str] = ["updated_at=?"]
        args: List[Any] = [time.time()]
        for k, v in fields.items():
            if k not in allowed:
                continue
            if k == "detail_json" and not isinstance(v, str):
                v = json.dumps(v or {}, ensure_ascii=False)
            sets.append(f"{k}=?")
            args.append(v)
        args.append(str(run_id or ""))
        with self._lock:
            self._conn.execute(f"UPDATE auto_edit_autopilot_runs SET {', '.join(sets)} WHERE id=?", tuple(args))
            self._conn.commit()
        return self.query_one("SELECT * FROM auto_edit_autopilot_runs WHERE id=?", (str(run_id or ""),))

    def list_enabled_autopilot_rules(self) -> List[Dict[str, Any]]:
        rows = self.query("SELECT owner_id FROM auto_edit_autopilot_rules WHERE enabled=1")
        return [self.get_autopilot_rule(str(r.get("owner_id") or "")) for r in rows if r.get("owner_id")]

    def list_autopilot_runs(self, owner_id: str, limit: int = 50) -> List[Dict[str, Any]]:
        oid = str(owner_id or "").strip()
        if not oid:
            return []
        lim = max(1, min(int(limit or 50), 200))
        return self.query(
            "SELECT * FROM auto_edit_autopilot_runs WHERE owner_id=? ORDER BY created_at DESC LIMIT ?",
            (oid, lim),
        )

__all__ = [
    "AutoEditMixin",
]
