# -*- coding: utf-8 -*-
"""发布日历、反幻觉经营洞察、同龄复盘与本地非破坏性档案笔记引擎。

设计约束：
1. 严格按 ``owner_id`` 多租户隔离，fail-closed（空 ``owner_id`` 拒绝返回数据）。
2. 严格按 ``platform`` 过滤：当 ``platform != 'all'`` 时绝不混入或提及任何其他平台。
3. 严守反幻觉口径：样本不足时绝不虚构环比/增长率；严格区分「尚未到发布时间」与「发布失败」。
4. 归档笔记采用非破坏性修订 + SHA-256 ``revision`` 乐观锁，传 ``None`` 即恢复原文。
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from .db_paths import console_db_path

TZ_CN = timezone(timedelta(hours=8))
_WEEKDAYS_ZH = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")
_UNSET: Any = object()

_PLATFORM_ALIASES: Dict[str, str] = {
    "xhs": "xiaohongshu",
    "red": "xiaohongshu",
    "dy": "douyin",
    "bili": "bilibili",
    "ks": "kuaishou",
    "wx": "wechat_channels",
    "wechat": "wechat_channels",
}

_PLATFORM_LABELS: Dict[str, str] = {
    "all": "全平台",
    "douyin": "抖音",
    "xiaohongshu": "小红书",
    "bilibili": "B站",
    "kuaishou": "快手",
    "wechat_channels": "视频号",
}

_ARCHIVE_NOTES_DDL = """
CREATE TABLE IF NOT EXISTS publish_archive_notes (
    item_key       TEXT NOT NULL,
    owner_id       TEXT NOT NULL,
    platform       TEXT NOT NULL DEFAULT '',
    series         TEXT NOT NULL DEFAULT '',
    episode_no     TEXT NOT NULL DEFAULT '',
    review_note    TEXT NOT NULL DEFAULT '',
    edited_title   TEXT,
    edited_content TEXT,
    revision       TEXT NOT NULL DEFAULT '',
    updated_at     REAL NOT NULL DEFAULT 0,
    PRIMARY KEY (owner_id, item_key)
);
CREATE INDEX IF NOT EXISTS ix_pub_archive_notes_owner_plat
    ON publish_archive_notes(owner_id, platform, updated_at DESC);
"""


def normalize_scope_platform(platform: Optional[str] = "all") -> str:
    """规范化视图平台标识；空值或 ``all`` 返回 ``all``。"""
    raw = str(platform or "").strip().lower()
    if not raw or raw == "all":
        return "all"
    return _PLATFORM_ALIASES.get(raw, raw)


def platform_label(platform: str) -> str:
    """返回平台中文展示名。"""
    pid = normalize_scope_platform(platform)
    return _PLATFORM_LABELS.get(pid, pid)


def _require_owner_id(owner_id: str) -> str:
    oid = str(owner_id or "").strip()
    if not oid:
        raise ValueError("owner_id 不能为空")
    return oid


def _connect(db_path: Optional[str] = None) -> sqlite3.Connection:
    path = console_db_path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=10.0)
    conn.row_factory = sqlite3.Row
    return conn


def ensure_archive_notes_table(conn: sqlite3.Connection) -> None:
    """懒初始化本地档案笔记表 ``publish_archive_notes``。"""
    conn.executescript(_ARCHIVE_NOTES_DDL)


def _table_exists(conn: sqlite3.Connection, table_name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (table_name,),
    ).fetchone()
    return row is not None


def _now_cn(override: Optional[datetime] = None) -> datetime:
    if override is None:
        return datetime.now(TZ_CN)
    if override.tzinfo is None:
        return override.replace(tzinfo=TZ_CN)
    return override.astimezone(TZ_CN)


def _parse_dt(raw: Any) -> Optional[datetime]:
    if raw is None:
        return None
    if isinstance(raw, (int, float)):
        val = float(raw)
        if val <= 0:
            return None
        if val > 1e12:
            val /= 1000.0
        return datetime.fromtimestamp(val, tz=TZ_CN)
    s = str(raw).strip()
    if not s:
        return None
    try:
        num = float(s)
        if num > 0:
            return _parse_dt(num)
    except ValueError:
        pass
    iso_s = s.replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(iso_s)
        return dt.replace(tzinfo=TZ_CN) if dt.tzinfo is None else dt.astimezone(TZ_CN)
    except ValueError:
        pass
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y/%m/%d %H:%M:%S", "%Y/%m/%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(s, fmt).replace(tzinfo=TZ_CN)
        except ValueError:
            continue
    return None


def _classify_history_status(
    ok_flag: int,
    sched_dt: Optional[datetime],
    created_dt: Optional[datetime],
    detail: str,
    now_dt: datetime,
) -> Tuple[str, Optional[datetime], str]:
    det = str(detail or "").strip()
    if ok_flag:
        if sched_dt is not None and sched_dt > now_dt:
            return "scheduled", sched_dt, ""
        return "published", (sched_dt or created_dt), ""
    low = det.lower()
    if sched_dt is not None and sched_dt > now_dt and (
        not det or any(k in low for k in ("pending", "scheduled", "定时", "待发布"))
    ):
        return "scheduled", sched_dt, ""
    return "failed", (sched_dt or created_dt), (det or "发布未成功")


def _load_publish_records(
    conn: sqlite3.Connection,
    owner_id: str,
    platform: str,
    now_dt: datetime,
    *,
    include_drafts: bool = True,
) -> List[Dict[str, Any]]:
    """统一读取当前租户与当前平台的发布/定时/草稿记录，严格平台隔离。"""
    records: List[Dict[str, Any]] = []
    if platform in ("all", "douyin") and _table_exists(conn, "douyin_publish_history"):
        rows = conn.execute(
            "SELECT id, account_id, publish_type, title, content, is_daily, "
            "schedule_at, ok, aweme_id, share_link, detail, created_at "
            "FROM douyin_publish_history WHERE owner_id=? ORDER BY created_at DESC",
            (owner_id,),
        ).fetchall()
        for r in rows:
            sched_dt, created_dt = _parse_dt(r["schedule_at"]), _parse_dt(r["created_at"])
            status, event_dt, err = _classify_history_status(
                int(r["ok"] or 0), sched_dt, created_dt, str(r["detail"] or ""), now_dt
            )
            ptype = "daily" if int(r["is_daily"] or 0) else str(r["publish_type"] or "video")
            records.append({
                "item_key": f"douyin:{r['id']}",
                "platform": "douyin",
                "account_id": str(r["account_id"] or ""),
                "title": str(r["title"] or ""),
                "content": str(r["content"] or ""),
                "status": status,
                "event_dt": event_dt,
                "publish_type": ptype,
                "external_id": str(r["aweme_id"] or ""),
                "share_link": str(r["share_link"] or ""),
                "error": err,
            })
    return _append_xhs_and_draft_records(conn, owner_id, platform, now_dt, records, include_drafts)


def _append_xhs_and_draft_records(
    conn: sqlite3.Connection,
    owner_id: str,
    platform: str,
    now_dt: datetime,
    records: List[Dict[str, Any]],
    include_drafts: bool,
) -> List[Dict[str, Any]]:
    if platform in ("all", "xiaohongshu") and _table_exists(conn, "xhs_publish_history"):
        rows = conn.execute(
            "SELECT id, account_id, title, content, schedule_at, via, ok, "
            "note_id, share_link, detail, created_at "
            "FROM xhs_publish_history WHERE owner_id=? ORDER BY created_at DESC",
            (owner_id,),
        ).fetchall()
        for r in rows:
            sched_dt, created_dt = _parse_dt(r["schedule_at"]), _parse_dt(r["created_at"])
            status, event_dt, err = _classify_history_status(
                int(r["ok"] or 0), sched_dt, created_dt, str(r["detail"] or ""), now_dt
            )
            via = str(r["via"] or "").lower()
            ptype = "video" if "video" in via else "image"
            records.append({
                "item_key": f"xiaohongshu:{r['id']}",
                "platform": "xiaohongshu",
                "account_id": str(r["account_id"] or ""),
                "title": str(r["title"] or ""),
                "content": str(r["content"] or ""),
                "status": status,
                "event_dt": event_dt,
                "publish_type": ptype,
                "external_id": str(r["note_id"] or ""),
                "share_link": str(r["share_link"] or ""),
                "error": err,
            })
    if include_drafts:
        _append_draft_table(conn, owner_id, platform, "douyin", "douyin_drafts", records)
        _append_draft_table(conn, owner_id, platform, "xiaohongshu", "xhs_drafts", records)
    return records


def _append_draft_table(
    conn: sqlite3.Connection,
    owner_id: str,
    scope_platform: str,
    target_platform: str,
    table_name: str,
    records: List[Dict[str, Any]],
) -> None:
    if scope_platform not in ("all", target_platform) or not _table_exists(conn, table_name):
        return
    has_ptype = target_platform == "douyin"
    cols = "id, title, content, schedule_at, created_at, updated_at" + (", publish_type, is_daily" if has_ptype else "")
    rows = conn.execute(f"SELECT {cols} FROM {table_name} WHERE owner_id=?", (owner_id,)).fetchall()
    for r in rows:
        event_dt = _parse_dt(r["schedule_at"]) or _parse_dt(r["updated_at"]) or _parse_dt(r["created_at"])
        ptype = ("daily" if int(r["is_daily"] or 0) else str(r["publish_type"] or "video")) if has_ptype else "image"
        records.append({
            "item_key": f"{target_platform}:draft:{r['id']}",
            "platform": target_platform,
            "account_id": "",
            "title": str(r["title"] or ""),
            "content": str(r["content"] or ""),
            "status": "draft",
            "event_dt": event_dt,
            "publish_type": ptype,
            "external_id": "",
            "share_link": "",
            "error": "",
        })


def _infer_platform_from_key(item_key: str) -> str:
    if ":" in item_key:
        prefix = item_key.split(":", 1)[0].strip().lower()
        norm = normalize_scope_platform(prefix)
        if norm != "all":
            return norm
    return ""


def _load_original_text(
    conn: sqlite3.Connection, owner_id: str, item_key: str
) -> Tuple[str, str]:
    """按 owner_id 从发布历史/草稿表反查原始标题与正文。"""
    parts = item_key.split(":")
    if len(parts) == 2:
        plat, rec_id = normalize_scope_platform(parts[0]), parts[1]
        tbl = "douyin_publish_history" if plat == "douyin" else ("xhs_publish_history" if plat == "xiaohongshu" else "")
    elif len(parts) == 3 and parts[1] == "draft":
        plat, rec_id = normalize_scope_platform(parts[0]), parts[2]
        tbl = "douyin_drafts" if plat == "douyin" else ("xhs_drafts" if plat == "xiaohongshu" else "")
    else:
        return "", ""
    if not tbl or not _table_exists(conn, tbl):
        return "", ""
    row = conn.execute(
        f"SELECT title, content FROM {tbl} WHERE owner_id=? AND id=?",
        (owner_id, rec_id),
    ).fetchone()
    if row is None:
        return "", ""
    return str(row["title"] or ""), str(row["content"] or "")


def _load_aweme_metrics(
    conn: sqlite3.Connection, owner_id: str, aweme_ids: List[str]
) -> Dict[str, Dict[str, int]]:
    """读取抖音作品最新互动快照（仅限当前 owner_id）。"""
    ids = [a for a in aweme_ids if a]
    if not ids or not _table_exists(conn, "aweme_stats"):
        return {}
    placeholders = ",".join("?" for _ in ids)
    rows = conn.execute(
        "SELECT aweme_id, play_count, digg_count, comment_count, share_count, collect_count, collected_at "
        f"FROM aweme_stats WHERE owner_id=? AND aweme_id IN ({placeholders}) ORDER BY collected_at DESC",
        (owner_id, *ids),
    ).fetchall()
    out: Dict[str, Dict[str, int]] = {}
    for r in rows:
        aid = str(r["aweme_id"])
        if aid in out:
            continue
        out[aid] = {
            "play_count": int(r["play_count"] or 0),
            "digg_count": int(r["digg_count"] or 0),
            "comment_count": int(r["comment_count"] or 0),
            "share_count": int(r["share_count"] or 0),
            "collect_count": int(r["collect_count"] or 0),
        }
    return out


def _compute_note_revision(payload: Dict[str, Any]) -> str:
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _row_to_note_dict(row: sqlite3.Row) -> Dict[str, Any]:
    return {
        "item_key": str(row["item_key"]),
        "owner_id": str(row["owner_id"]),
        "platform": str(row["platform"] or ""),
        "series": str(row["series"] or ""),
        "episode_no": str(row["episode_no"] or ""),
        "review_note": str(row["review_note"] or ""),
        "edited_title": row["edited_title"],
        "edited_content": row["edited_content"],
        "revision": str(row["revision"] or ""),
        "updated_at": float(row["updated_at"] or 0.0),
    }


def _validate_item_key(item_key: str) -> str:
    key = str(item_key or "").strip()
    if not key or len(key) > 200 or any(ord(c) < 32 for c in key):
        raise ValueError("item_key 无效")
    return key


def get_archive_note(
    owner_id: str,
    item_key: str,
    *,
    db_path: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """读取当前租户对某条作品的本地非破坏性档案笔记；不存在返回 ``None``。"""
    oid = _require_owner_id(owner_id)
    key = _validate_item_key(item_key)
    with _connect(db_path) as conn:
        ensure_archive_notes_table(conn)
        row = conn.execute(
            "SELECT * FROM publish_archive_notes WHERE owner_id=? AND item_key=?",
            (oid, key),
        ).fetchone()
        if row is None:
            return None
        note = _row_to_note_dict(row)
        orig_title, orig_content = _load_original_text(conn, oid, key)
        note["original_title"] = orig_title
        note["original_content"] = orig_content
        return note


def save_archive_note(
    owner_id: str,
    item_key: str,
    *,
    platform: Any = _UNSET,
    series: Any = _UNSET,
    episode_no: Any = _UNSET,
    review_note: Any = _UNSET,
    edited_title: Any = _UNSET,
    edited_content: Any = _UNSET,
    expected_revision: Optional[str] = None,
    db_path: Optional[str] = None,
) -> Dict[str, Any]:
    """非破坏性保存本地归档笔记；``edited_title=None`` 或 ``edited_content=None`` 恢复原文。"""
    oid = _require_owner_id(owner_id)
    key = _validate_item_key(item_key)
    with _connect(db_path) as conn:
        ensure_archive_notes_table(conn)
        existing = conn.execute(
            "SELECT * FROM publish_archive_notes WHERE owner_id=? AND item_key=?",
            (oid, key),
        ).fetchone()
        cur_rev = str(existing["revision"]) if existing is not None else ""
        if expected_revision is not None:
            exp = str(expected_revision).strip()
            if (existing is None and exp) or (existing is not None and exp != cur_rev):
                raise ValueError("revision_conflict")

        cur = _row_to_note_dict(existing) if existing is not None else {
            "platform": _infer_platform_from_key(key),
            "series": "",
            "episode_no": "",
            "review_note": "",
            "edited_title": None,
            "edited_content": None,
        }
        new_plat = cur["platform"] if platform is _UNSET else (
            "" if not str(platform or "").strip() else normalize_scope_platform(str(platform))
        )
        if new_plat == "all":
            new_plat = _infer_platform_from_key(key)
        new_series = cur["series"] if series is _UNSET else str(series or "").strip()
        new_ep = cur["episode_no"] if episode_no is _UNSET else str(episode_no or "").strip()
        new_note = cur["review_note"] if review_note is _UNSET else str(review_note or "")
        new_title = cur["edited_title"] if edited_title is _UNSET else (
            None if edited_title is None else str(edited_title)
        )
        new_content = cur["edited_content"] if edited_content is _UNSET else (
            None if edited_content is None else str(edited_content)
        )
        now_ts = time.time()
        rev = _compute_note_revision({
            "prev_revision": cur_rev,
            "owner_id": oid,
            "item_key": key,
            "platform": new_plat,
            "series": new_series,
            "episode_no": new_ep,
            "review_note": new_note,
            "edited_title": new_title,
            "edited_content": new_content,
            "updated_at_ns": time.time_ns(),
        })
        conn.execute(
            "INSERT INTO publish_archive_notes "
            "(item_key, owner_id, platform, series, episode_no, review_note, "
            "edited_title, edited_content, revision, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(owner_id, item_key) DO UPDATE SET "
            "platform=excluded.platform, series=excluded.series, episode_no=excluded.episode_no, "
            "review_note=excluded.review_note, edited_title=excluded.edited_title, "
            "edited_content=excluded.edited_content, revision=excluded.revision, "
            "updated_at=excluded.updated_at",
            (key, oid, new_plat, new_series, new_ep, new_note, new_title, new_content, rev, now_ts),
        )
        conn.commit()
        orig_title, orig_content = _load_original_text(conn, oid, key)
        return {
            "item_key": key,
            "owner_id": oid,
            "platform": new_plat,
            "series": new_series,
            "episode_no": new_ep,
            "review_note": new_note,
            "edited_title": new_title,
            "edited_content": new_content,
            "revision": rev,
            "updated_at": now_ts,
            "original_title": orig_title,
            "original_content": orig_content,
        }


def _detect_day_conflict(day_records: List[Dict[str, Any]]) -> Tuple[bool, str]:
    """同平台同日排期 >=3 或同时段（30 分钟内）冲突标记 conflict。"""
    by_plat: Dict[str, List[Dict[str, Any]]] = {}
    for rec in day_records:
        if rec["status"] in ("scheduled", "published"):
            by_plat.setdefault(rec["platform"], []).append(rec)
    for plat, items in by_plat.items():
        if len(items) >= 3:
            return True, f"{platform_label(plat)}单日排期达 {len(items)} 条（建议分散发布）"
        ts_list = sorted(
            r["event_dt"].timestamp() for r in items if isinstance(r.get("event_dt"), datetime)
        )
        for idx in range(1, len(ts_list)):
            if abs(ts_list[idx] - ts_list[idx - 1]) < 1800:
                return True, f"{platform_label(plat)}存在 30 分钟内同时段排期冲突"
    return False, ""


def build_publish_calendar(
    owner_id: str,
    is_admin: bool = False,
    platform: str = "all",
    days_back: int = 7,
    days_forward: int = 14,
    *,
    now: Optional[datetime] = None,
    db_path: Optional[str] = None,
) -> Dict[str, Any]:
    """构建指定时间窗内的跨平台/单平台分发日历（严格按 owner_id 与 platform 隔离）。"""
    _ = is_admin
    oid = _require_owner_id(owner_id)
    plat = normalize_scope_platform(platform)
    back = max(0, min(int(days_back), 90))
    fwd = max(0, min(int(days_forward), 90))
    now_dt = _now_cn(now)
    today_d: date = now_dt.date()
    start_d: date = today_d - timedelta(days=back)
    end_d: date = today_d + timedelta(days=fwd)

    with _connect(db_path) as conn:
        records = _load_publish_records(conn, oid, plat, now_dt, include_drafts=True)

    buckets: Dict[str, List[Dict[str, Any]]] = {}
    for rec in records:
        dt = rec.get("event_dt")
        if not isinstance(dt, datetime):
            continue
        d = dt.date()
        if start_d <= d <= end_d:
            buckets.setdefault(d.isoformat(), []).append(rec)

    summary = {"total": 0, "published": 0, "scheduled": 0, "failed": 0, "draft": 0, "conflict_days": 0}
    days: List[Dict[str, Any]] = []
    cur_d = start_d
    while cur_d <= end_d:
        iso = cur_d.isoformat()
        raw_items = sorted(buckets.get(iso, []), key=lambda x: x["event_dt"].timestamp())
        conflict, conflict_reason = _detect_day_conflict(raw_items)
        if conflict:
            summary["conflict_days"] += 1
        day_items: List[Dict[str, Any]] = []
        for rec in raw_items:
            st = rec["status"]
            summary["total"] += 1
            if st in summary:
                summary[st] += 1
            day_items.append({
                "item_key": rec["item_key"],
                "platform": rec["platform"],
                "account_id": rec["account_id"],
                "title": rec["title"] or "(无标题)",
                "status": st,
                "time_str": rec["event_dt"].strftime("%H:%M"),
                "publish_type": rec["publish_type"],
                "share_link": rec["share_link"],
                "error": rec["error"],
            })
        days.append({
            "date": iso,
            "weekday": _WEEKDAYS_ZH[cur_d.weekday()],
            "is_today": cur_d == today_d,
            "items": day_items,
            "conflict": conflict,
            "conflict_reason": conflict_reason,
        })
        cur_d += timedelta(days=1)

    return {
        "platform": plat,
        "range": {"start_date": start_d.isoformat(), "end_date": end_d.isoformat(), "today": today_d.isoformat()},
        "summary": summary,
        "days": days,
    }


def _accounts_route(plat: str) -> str:
    return "/user/accounts" if plat == "all" else f"/user/accounts/{plat}"


def _publish_route(plat: str) -> str:
    if plat == "xiaohongshu":
        return "/platform-hub?tab=editor"
    if plat in ("all", "douyin"):
        return "/content"
    return "/platform-hub"


def _count_scoped_accounts(owner_id: str, is_admin: bool, plat: str) -> Tuple[int, int]:
    try:
        from . import accounts as acc_mod

        accts = acc_mod.store().list(
            owner_id=owner_id,
            is_admin=is_admin,
            platform=None if plat == "all" else plat,
        )
        usable = sum(1 for a in accts if getattr(a, "cookies", None))
        return len(accts), usable
    except Exception:
        return 0, 0


def _append_account_card(
    cards: List[Dict[str, Any]], plat: str, scope_label: str, total_accts: int, usable_accts: int
) -> None:
    if total_accts == 0:
        cards.append({
            "id": "account_missing",
            "tone": "warn",
            "title": f"尚未绑定{scope_label}托管账号",
            "detail": f"完成{scope_label}账号扫码或凭证导入后，即可解锁发布排期与自动复盘。",
            "metric_badge": "0 账号",
            "action_route": _accounts_route(plat),
        })
    elif usable_accts < total_accts:
        expired = total_accts - usable_accts
        cards.append({
            "id": "account_cookie_expired",
            "tone": "warn",
            "title": f"{scope_label}有 {expired} 个账号凭据待续期",
            "detail": f"当前共托管 {total_accts} 个{scope_label}账号，其中 {usable_accts} 个登录态有效，建议及时续期避免定时发布中断。",
            "metric_badge": f"{usable_accts}/{total_accts} 可用",
            "action_route": _accounts_route(plat),
        })


def _append_baseline_card(
    cards: List[Dict[str, Any]], plat: str, scope_label: str, published_cnt: int, recent_7d: int
) -> None:
    if published_cnt == 0:
        cards.append({
            "id": "baseline_empty",
            "tone": "info",
            "title": f"{scope_label}暂无已发布基线",
            "detail": f"当前尚无{scope_label}已发布记录，不生成环比或增长推算；完成首篇发布后将自动建立复盘基线。",
            "metric_badge": "0 篇已发",
            "action_route": _publish_route(plat),
        })
    elif published_cnt == 1:
        cards.append({
            "id": "baseline_single",
            "tone": "info",
            "title": f"{scope_label}尚缺对比基线",
            "detail": f"当前仅有 1 篇{scope_label}已发布记录，尚缺对比基线，再发 1 篇后将自动开启同龄对比。",
            "metric_badge": "1 篇已发",
            "action_route": _publish_route(plat),
        })
    else:
        cards.append({
            "id": "publish_cadence",
            "tone": "ok" if recent_7d > 0 else "info",
            "title": f"{scope_label}近 7 天已发布 {recent_7d} 篇",
            "detail": f"当前累计 {published_cnt} 篇{scope_label}已发布作品，已具备同龄复盘基线，可结合 D+1/D+3/D+7 节点追踪表现。",
            "metric_badge": f"累计 {published_cnt} 篇",
            "action_route": _publish_route(plat),
        })


def build_dashboard_insights(
    owner_id: str,
    is_admin: bool = False,
    platform: str = "all",
    *,
    now: Optional[datetime] = None,
    db_path: Optional[str] = None,
) -> Dict[str, Any]:
    """生成 2-4 条严格反幻觉、严格平台隔离的大白话经营结论卡片。"""
    oid = _require_owner_id(owner_id)
    plat = normalize_scope_platform(platform)
    scope_label = platform_label(plat)
    now_dt = _now_cn(now)
    total_accts, usable_accts = _count_scoped_accounts(oid, is_admin, plat)

    with _connect(db_path) as conn:
        records = _load_publish_records(conn, oid, plat, now_dt, include_drafts=True)
        aweme_ids = [r["external_id"] for r in records if r["platform"] == "douyin" and r["external_id"]]
        metrics_map = _load_aweme_metrics(conn, oid, aweme_ids) if plat in ("all", "douyin") else {}

    published = [r for r in records if r["status"] == "published"]
    scheduled = [r for r in records if r["status"] == "scheduled"]
    failed = [r for r in records if r["status"] == "failed"]
    drafts = [r for r in records if r["status"] == "draft"]
    cutoff_7d = now_dt - timedelta(days=7)
    recent_7d = sum(1 for r in published if isinstance(r.get("event_dt"), datetime) and r["event_dt"] >= cutoff_7d)
    attempts = len(published) + len(failed)
    failure_rate = round(len(failed) / attempts, 4) if attempts > 0 else 0.0

    cal = build_publish_calendar(oid, is_admin=is_admin, platform=plat, days_back=0, days_forward=14, now=now_dt, db_path=db_path)
    conflict_days = int(cal["summary"]["conflict_days"])
    cards: List[Dict[str, Any]] = []
    _append_account_card(cards, plat, scope_label, total_accts, usable_accts)
    _append_baseline_card(cards, plat, scope_label, len(published), recent_7d)

    if failed:
        pct = round(failure_rate * 100.0, 1)
        sched_note = f"另有 {len(scheduled)} 条尚未到发布时间，不计入失败。" if scheduled else "建议核对账号登录态与素材规范后重试。"
        cards.append({
            "id": "publish_failures",
            "tone": "bad" if pct >= 30.0 else "warn",
            "title": f"{scope_label}有 {len(failed)} 条发布失败记录",
            "detail": f"在 {attempts} 条已到点执行记录中失败 {len(failed)} 条（失败率 {pct}%）；{sched_note}",
            "metric_badge": f"失败率 {pct}%",
            "action_route": _publish_route(plat),
        })
    elif scheduled:
        conflict_tip = f"，其中 {conflict_days} 天排期较密集或存在同时段冲突，建议错峰" if conflict_days else "，排期分布均匀"
        cards.append({
            "id": "schedule_queue",
            "tone": "warn" if conflict_days else "ok",
            "title": f"{scope_label}有 {len(scheduled)} 条待到点定时发布",
            "detail": f"这 {len(scheduled)} 条作品尚未到发布时间（正常待发，并非发布失败）{conflict_tip}。",
            "metric_badge": f"{len(scheduled)} 篇待发",
            "action_route": _publish_route(plat),
        })
    elif published:
        cards.append({
            "id": "publish_healthy",
            "tone": "ok",
            "title": f"{scope_label}发布执行无失败记录",
            "detail": f"已记录的 {len(published)} 条{scope_label}发布均成功完成，当前未出现发布失败。",
            "metric_badge": "0 失败",
            "action_route": _publish_route(plat),
        })

    if len(cards) < 4 and metrics_map:
        tot_play = sum(m["play_count"] for m in metrics_map.values())
        tot_digg = sum(m["digg_count"] for m in metrics_map.values())
        cards.append({
            "id": "engagement_snapshot",
            "tone": "info",
            "title": f"{scope_label}已采集 {len(metrics_map)} 篇互动快照",
            "detail": f"已归档快照累计播放 {tot_play}、点赞 {tot_digg}，可在同龄复盘中对比各期表现。",
            "metric_badge": f"{tot_digg} 赞",
            "action_route": _publish_route(plat),
        })
    if len(cards) < 2:
        cards.append({
            "id": "draft_or_ready",
            "tone": "info",
            "title": f"{scope_label}有 {len(drafts)} 篇草稿待完善" if drafts else f"{scope_label}排期与账号准备就绪",
            "detail": (
                f"当前存有 {len(drafts)} 篇{scope_label}草稿，可直接补全素材并设置定时发布。"
                if drafts else f"当前已绑定 {usable_accts}/{total_accts} 个可用{scope_label}账号，可在工作台安排新内容。"
            ),
            "metric_badge": f"{len(drafts)} 篇草稿" if drafts else f"{usable_accts} 账号就绪",
            "action_route": _publish_route(plat),
        })

    return {
        "platform": plat,
        "scope_label": scope_label,
        "stats": {
            "accounts": total_accts,
            "usable_accounts": usable_accts,
            "published": len(published),
            "scheduled": len(scheduled),
            "failed": len(failed),
            "draft": len(drafts),
            "failure_rate": failure_rate,
            "conflict_days": conflict_days,
        },
        "insights": cards[:4],
    }


def _milestone_for_age(age_days: int) -> Tuple[str, str]:
    if age_days <= 0:
        return "D+0", "D+0 新发布"
    if age_days < 3:
        return "D+1", "D+1 首日复盘"
    if age_days < 7:
        return "D+3", "D+3 发酵期"
    return "D+7", "D+7 完整复盘"


def _load_notes_map(
    conn: sqlite3.Connection, owner_id: str, item_keys: List[str]
) -> Dict[str, Dict[str, Any]]:
    if not item_keys:
        return {}
    ensure_archive_notes_table(conn)
    placeholders = ",".join("?" for _ in item_keys)
    rows = conn.execute(
        f"SELECT * FROM publish_archive_notes WHERE owner_id=? AND item_key IN ({placeholders})",
        (owner_id, *item_keys),
    ).fetchall()
    return {str(r["item_key"]): _row_to_note_dict(r) for r in rows}


def _build_peer_comparison(
    cur_metrics: Optional[Dict[str, int]],
    prev_item: Optional[Dict[str, Any]],
    prev_metrics: Optional[Dict[str, int]],
) -> Dict[str, Any]:
    if prev_item is None:
        return {
            "available": False,
            "prev_item_key": "",
            "prev_title": "",
            "summary": "尚缺上一期同平台作品基线，再发 1 篇后将自动开启同龄对比",
        }
    prev_title = prev_item["title"] or "(无标题)"
    if not cur_metrics or not prev_metrics:
        return {
            "available": False,
            "prev_item_key": prev_item["item_key"],
            "prev_title": prev_title,
            "summary": f"上一期为《{prev_title}》，当前缺少双方互动快照数据，暂不估算涨跌幅",
        }
    play_delta = cur_metrics["play_count"] - prev_metrics["play_count"]
    digg_delta = cur_metrics["digg_count"] - prev_metrics["digg_count"]
    comment_delta = cur_metrics["comment_count"] - prev_metrics["comment_count"]

    def _fmt_delta(n: int) -> str:
        return f"+{n}" if n > 0 else str(n)

    return {
        "available": True,
        "prev_item_key": prev_item["item_key"],
        "prev_title": prev_title,
        "play_delta": play_delta,
        "digg_delta": digg_delta,
        "comment_delta": comment_delta,
        "summary": (
            f"对比上一期《{prev_title}》：播放 {_fmt_delta(play_delta)}，"
            f"点赞 {_fmt_delta(digg_delta)}，评论 {_fmt_delta(comment_delta)}"
        ),
    }


def build_episode_review(
    owner_id: str,
    is_admin: bool = False,
    platform: str = "all",
    limit: int = 12,
    *,
    now: Optional[datetime] = None,
    db_path: Optional[str] = None,
) -> Dict[str, Any]:
    """构建 D+0/D+1/D+3/D+7 同龄复盘列表，挂载同平台上一期对比与本地归档笔记。"""
    _ = is_admin
    oid = _require_owner_id(owner_id)
    plat = normalize_scope_platform(platform)
    cap = max(1, min(int(limit), 100))
    now_dt = _now_cn(now)

    with _connect(db_path) as conn:
        records = _load_publish_records(conn, oid, plat, now_dt, include_drafts=False)
        published = [r for r in records if r["status"] == "published" and isinstance(r.get("event_dt"), datetime)]
        published.sort(key=lambda x: x["event_dt"].timestamp(), reverse=True)
        selected = published[:cap]
        # 额外保留每个平台紧邻上一期（即使刚好超出 limit 1 条）用于同平台基线对比
        all_keys = [r["item_key"] for r in selected]
        notes_map = _load_notes_map(conn, oid, all_keys)
        aweme_ids = [r["external_id"] for r in published[: cap + 5] if r["platform"] == "douyin" and r["external_id"]]
        metrics_map = _load_aweme_metrics(conn, oid, aweme_ids) if plat in ("all", "douyin") else {}

    episodes: List[Dict[str, Any]] = []
    for idx, rec in enumerate(selected):
        pub_dt: datetime = rec["event_dt"]
        age_days = max(0, (now_dt.date() - pub_dt.date()).days)
        milestone, milestone_label = _milestone_for_age(age_days)
        prev_same = next((cand for cand in published[idx + 1 :] if cand["platform"] == rec["platform"]), None)
        cur_m = metrics_map.get(rec["external_id"]) if rec["platform"] == "douyin" else None
        prev_m = metrics_map.get(prev_same["external_id"]) if (prev_same and prev_same["platform"] == "douyin") else None
        note = notes_map.get(rec["item_key"])
        orig_title = rec["title"]
        orig_content = rec["content"]
        eff_title = note["edited_title"] if (note and note["edited_title"] is not None) else orig_title
        eff_content = note["edited_content"] if (note and note["edited_content"] is not None) else orig_content
        episodes.append({
            "item_key": rec["item_key"],
            "platform": rec["platform"],
            "account_id": rec["account_id"],
            "publish_type": rec["publish_type"],
            "external_id": rec["external_id"],
            "share_link": rec["share_link"],
            "published_at": pub_dt.isoformat(),
            "published_date": pub_dt.date().isoformat(),
            "age_days": age_days,
            "milestone": milestone,
            "milestone_label": milestone_label,
            "original_title": orig_title,
            "original_content": orig_content,
            "effective_title": eff_title,
            "effective_content": eff_content,
            "metrics": cur_m,
            "peer_comparison": _build_peer_comparison(cur_m, prev_same, prev_m),
            "note": note,
        })

    return {"platform": plat, "total": len(episodes), "episodes": episodes}
