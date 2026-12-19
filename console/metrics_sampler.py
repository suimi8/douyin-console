# -*- coding: utf-8 -*-
"""72h 每 6h 加密采样 + 30d 日更抓数 + React Fiber/DOM 低风控只读提取引擎。

严格遵循多租户（owner_id）与单平台（platform）隔离，以及抓取出错/空值绝不归零旧快照原则。
"""
from __future__ import annotations

import math
import os
import re
import sqlite3
import threading
import time
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from . import attribution_graph as ag_mod

HOT_WINDOW_SECONDS = 72 * 3600
HOT_INTERVAL_SECONDS = 6 * 3600
LONG_TAIL_END_SECONDS = 30 * 24 * 3600
DAILY_INTERVAL_SECONDS = 24 * 3600

_ACTIVE_PUB_STATES = ("published", "done", "success", "")
_ACCOUNT_THROTTLE_LOCK = threading.Lock()
_ACCOUNT_LAST_CALL: Dict[Tuple[str, str, str], float] = {}
_STATUS_LOCK = threading.Lock()
_LAST_RUN_BY_SCOPE: Dict[Tuple[str, str], Dict[str, Any]] = {}


def evaluate_sampling_schedule(
    published_at: Optional[float],
    last_sampled_at: Optional[float],
    now: Optional[float] = None,
) -> Dict[str, Any]:
    """判定作品当前所属采样窗口与是否到期。

    规则：
    - 发布后 0~72h（热窗期 bucket="6h"）：每 6 小时采一次；
    - 发布后 72h~30d（长尾期 bucket="daily"）：每 24 小时采一次；
    - 超过 30 天：active=False，停止自动周期采样（人工触发不受限）；
    - 在有效周期内若从未采样（last_sampled_at is None），立即到期。
    """
    now_ts = float(now) if now is not None else time.time()
    pub_ts = float(published_at) if published_at is not None and float(published_at) > 0 else now_ts
    age_seconds = max(0.0, now_ts - pub_ts)
    age_hours = round(age_seconds / 3600.0, 2)

    if age_seconds > LONG_TAIL_END_SECONDS:
        return {
            "active": False,
            "due": False,
            "bucket": "daily",
            "granularity": "daily",
            "age_hours": age_hours,
            "interval_seconds": DAILY_INTERVAL_SECONDS,
            "next_due_at": None,
            "reason": "expired_30d",
        }

    if age_seconds <= HOT_WINDOW_SECONDS:
        bucket = "6h"
        interval = HOT_INTERVAL_SECONDS
    else:
        bucket = "daily"
        interval = DAILY_INTERVAL_SECONDS

    if last_sampled_at is None:
        return {
            "active": True,
            "due": True,
            "bucket": bucket,
            "granularity": bucket,
            "age_hours": age_hours,
            "interval_seconds": interval,
            "next_due_at": now_ts,
            "reason": "never_sampled",
        }

    last_ts = float(last_sampled_at)
    next_due = last_ts + interval
    is_due = (now_ts - last_ts) >= interval
    return {
        "active": True,
        "due": is_due,
        "bucket": bucket,
        "granularity": bucket,
        "age_hours": age_hours,
        "interval_seconds": interval,
        "next_due_at": next_due,
        "reason": "interval_elapsed" if is_due else "not_due_yet",
    }


# ------------------------------------------------------------------
# 低风控页面只读提取器（零额外私域 API / fetch / XHR 请求）
# ------------------------------------------------------------------
DOUYIN_FIBER_STATS_JS = r"""
(() => {
  const out = [];
  const seen = new Set();
  const cards = document.querySelectorAll('[class*="video-card"],[class*="item-card"],[data-aweme-id],li,article');
  for (const el of cards) {
    const fKey = Object.keys(el).find(k => k.startsWith('__reactFiber') || k.startsWith('__reactInternalInstance'));
    if (!fKey) continue;
    let node = el[fKey];
    for (let depth = 0; node && depth < 16; depth += 1, node = node.return) {
      const p = node.memoizedProps || node.pendingProps || {};
      const item = p.item || p.aweme || p.video || p.data || p;
      const aid = String(item?.aweme_id || item?.item_id || item?.itemId || '').trim();
      if (!aid || seen.has(aid)) continue;
      const st = item?.statistics || item?.metrics || item?.stat || item;
      if (st && (st.play_count != null || st.digg_count != null || st.comment_count != null)) {
        seen.add(aid);
        out.push({
          aweme_id: aid,
          play_count: st.play_count ?? st.view_count ?? null,
          digg_count: st.digg_count ?? st.like_count ?? null,
          comment_count: st.comment_count ?? null,
          collect_count: st.collect_count ?? st.favorite_count ?? null,
          share_count: st.share_count ?? null,
        });
        break;
      }
    }
  }
  return out;
})();
""".strip()

XHS_DOM_STATS_JS = r"""
(() => {
  const out = [];
  const seen = new Set();
  const cards = document.querySelectorAll('.note-card, [class*="note-card"]');
  const pickNum = (root, selectors) => {
    for (const sel of selectors) {
      const n = root.querySelector(sel);
      if (n && n.textContent) return n.textContent.trim();
    }
    return null;
  };
  for (const card of cards) {
    const link = card.querySelector('a[href*="/explore/"], a[href*="note_id="], a[href*="id="]');
    const rawId = card.getAttribute('data-note-id') || card.getAttribute('data-id') || (link ? link.getAttribute('href') : '') || '';
    const m = rawId.match(/(?:explore\/|note_id=|id=)([0-9a-zA-Z]{8,32})/);
    const noteId = (m ? m[1] : rawId).trim();
    if (!noteId || seen.has(noteId)) continue;
    seen.add(noteId);
    const nums = Array.from(card.querySelectorAll('[class*="count"],[class*="num"],[class*="metric"]')).map(x => (x.textContent || '').trim()).filter(Boolean);
    out.push({
      note_id: noteId,
      views: pickNum(card, ['[class*="view"]', '[class*="read"]', '[class*="impression"]']) ?? nums[0] ?? null,
      likes: pickNum(card, ['[class*="like"]', '[class*="digg"]']) ?? nums[1] ?? null,
      comments: pickNum(card, ['[class*="comment"]']) ?? nums[2] ?? null,
      collects: pickNum(card, ['[class*="collect"]', '[class*="fav"]']) ?? nums[3] ?? null,
      shares: pickNum(card, ['[class*="share"]']) ?? nums[4] ?? null,
    });
  }
  return out;
})();
""".strip()

KUAISHOU_VUE_STATS_JS = r"""
(() => {
  const out = [];
  const seen = new Set();
  const nodes = document.querySelectorAll('[class*="video-item"],[class*="work-card"],[class*="photo-card"],li');
  for (const el of nodes) {
    const vm = el.__vue__ || el.__vueParentComponent?.proxy;
    if (!vm) continue;
    const src = vm.item || vm.photo || vm.work || vm.data || vm.$props?.item || vm;
    const pid = String(src?.photoId || src?.photo_id || src?.workId || src?.id || '').trim();
    if (!pid || seen.has(pid)) continue;
    seen.add(pid);
    out.push({
      photo_id: pid,
      views: src.viewCount ?? src.playCount ?? src.play_count ?? null,
      likes: src.likeCount ?? src.like_count ?? null,
      comments: src.commentCount ?? src.comment_count ?? null,
      collects: src.collectCount ?? src.collect_count ?? null,
      shares: src.shareCount ?? src.share_count ?? null,
    });
  }
  return out;
})();
""".strip()

_EXTRACTOR_JS_MAP: Dict[str, str] = {
    "douyin": DOUYIN_FIBER_STATS_JS,
    "xiaohongshu": XHS_DOM_STATS_JS,
    "kuaishou": KUAISHOU_VUE_STATS_JS,
}


def get_extractor_script(platform: str) -> Optional[str]:
    """返回指定平台的页面只读提取脚本（零额外私域 API 请求）。"""
    plat = ag_mod.normalize_platform(platform, allow_all=False)
    return _EXTRACTOR_JS_MAP.get(plat)


_CN_NUM_RE = re.compile(r"^\s*([+-]?\d+(?:\.\d+)?)\s*([万wW亿kK]?)\s*\+?\s*$")
_UNIT_MULT = {"": 1.0, "k": 1_000.0, "w": 10_000.0, "万": 10_000.0, "亿": 100_000_000.0}

_EXT_ID_KEYS = ("external_id", "aweme_id", "note_id", "photo_id", "item_id", "work_id", "bvid", "id")
_METRIC_KEY_MAP: Dict[str, Tuple[str, ...]] = {
    "views": ("views", "play_count", "view_count", "read_count", "watch_count", "playCount", "viewCount"),
    "likes": ("likes", "digg_count", "liked_count", "like_count", "diggCount", "likeCount", "likedCount"),
    "comments": ("comments", "comment_count", "commentCount"),
    "collects": ("collects", "collect_count", "collected_count", "favorite_count", "collectCount", "collectedCount"),
    "shares": ("shares", "share_count", "forward_count", "shareCount"),
}


def _parse_metric_int(value: Any) -> Optional[int]:
    """将 Fiber/DOM 原始值清洗为非负整数；负数、空值、NaN、布尔或乱码返回 None。"""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        if math.isnan(value) or math.isinf(value) or value < 0:
            return None
        return int(round(value))
    raw = str(value).strip().replace(",", "").replace(" ", "")
    if not raw or raw in ("-", "--", "null", "none", "nan", "N/A", "暂无"):
        return None
    m = _CN_NUM_RE.match(raw)
    if not m:
        return None
    num = float(m.group(1))
    if math.isnan(num) or math.isinf(num) or num < 0:
        return None
    unit = m.group(2).lower()
    return int(round(num * _UNIT_MULT.get(unit, 1.0)))


def _pick_first_present(raw: Dict[str, Any], keys: Tuple[str, ...]) -> Tuple[bool, Any]:
    for k in keys:
        if k in raw:
            return True, raw[k]
    return False, None


def normalize_extracted_metrics(
    platform: str,
    raw_items: Optional[Iterable[Any]],
) -> List[Dict[str, Any]]:
    """统一清洗 Fiber/DOM/Vue 提取结果，过滤负数与空值，仅保留可信记录。"""
    plat = ag_mod.normalize_platform(platform, allow_all=False)
    if raw_items is None:
        return []
    seq = [raw_items] if isinstance(raw_items, dict) else list(raw_items)
    normalized: List[Dict[str, Any]] = []
    for entry in seq:
        if not isinstance(entry, dict):
            continue
        ext_id = ""
        for k in _EXT_ID_KEYS:
            val = entry.get(k)
            if val is not None and str(val).strip():
                ext_id = str(val).strip()
                break
        parsed: Dict[str, Optional[int]] = {}
        filtered_fields: List[str] = []
        valid_count = 0
        for field_name, aliases in _METRIC_KEY_MAP.items():
            present, raw_val = _pick_first_present(entry, aliases)
            clean_val = _parse_metric_int(raw_val) if present else None
            if present and raw_val is not None and clean_val is None:
                filtered_fields.append(field_name)
            parsed[field_name] = clean_val
            if clean_val is not None:
                valid_count += 1
        if valid_count == 0:
            continue
        normalized.append({
            "platform": plat,
            "external_id": ext_id,
            "views": parsed["views"] if parsed["views"] is not None else 0,
            "likes": parsed["likes"] if parsed["likes"] is not None else 0,
            "comments": parsed["comments"] if parsed["comments"] is not None else 0,
            "collects": parsed["collects"] if parsed["collects"] is not None else 0,
            "shares": parsed["shares"] if parsed["shares"] is not None else 0,
            "valid_fields": [k for k, v in parsed.items() if v is not None],
            "filtered_fields": filtered_fields,
        })
    return normalized


def _resolve_optional_platform(platform: Optional[str]) -> Optional[str]:
    if platform is None or not str(platform).strip():
        return None
    norm = ag_mod.normalize_platform(platform, allow_all=True)
    return None if norm == "all" else norm


def list_due_publications(
    *,
    owner_id: Optional[str] = None,
    platform: Optional[str] = None,
    db_path: Optional[str] = None,
    now: Optional[float] = None,
    limit: int = 20,
) -> List[Dict[str, Any]]:
    """按 owner_id 与可选单平台筛选当前到期需采样的已发布作品（严格隔离）。"""
    now_ts = float(now) if now is not None else time.time()
    plat = _resolve_optional_platform(platform)
    oid = str(owner_id).strip() if owner_id is not None and str(owner_id).strip() else None
    cap = max(1, min(int(limit), 500))

    sql = (
        "SELECT p.*, "
        "(SELECT MAX(s.bucket_ts) FROM publication_metric_samples s "
        " WHERE s.owner_id=p.owner_id AND s.publication_id=p.id AND s.active=1) AS last_sampled_at "
        "FROM episode_publications p WHERE COALESCE(p.state, 'published') IN ('published', 'done', 'success', '')"
    )
    params: List[Any] = []
    if oid is not None:
        sql += " AND p.owner_id=?"
        params.append(oid)
    if plat is not None:
        sql += " AND p.platform=?"
        params.append(plat)
    sql += " ORDER BY COALESCE(p.published_at, p.created_at) DESC"

    with ag_mod._connect(db_path) as conn:
        ag_mod.ensure_attribution_schema(conn)
        rows = conn.execute(sql, params).fetchall()

    due_items: List[Dict[str, Any]] = []
    for row in rows:
        pub_ts = row["published_at"] if row["published_at"] is not None else row["created_at"]
        last_ts = float(row["last_sampled_at"]) if row["last_sampled_at"] is not None else None
        sched = evaluate_sampling_schedule(pub_ts, last_ts, now=now_ts)
        if not (sched["active"] and sched["due"]):
            continue
        due_items.append({
            "id": str(row["id"]),
            "publication_id": str(row["id"]),
            "owner_id": str(row["owner_id"]),
            "episode_id": str(row["episode_id"]),
            "platform": str(row["platform"]),
            "account_id": str(row["account_id"]),
            "publish_type": str(row["publish_type"] or ""),
            "state": str(row["state"] or ""),
            "external_id": str(row["external_id"] or ""),
            "share_link": str(row["share_link"] or ""),
            "published_at": float(pub_ts) if pub_ts is not None else None,
            "last_sampled_at": last_ts,
            "schedule": sched,
        })

    due_items.sort(
        key=lambda x: (
            0 if x["last_sampled_at"] is None else 1,
            float(x["schedule"]["next_due_at"] or 0.0),
            float(x["published_at"] or 0.0),
        )
    )
    return due_items[:cap]


def _throttle_account(
    owner_id: str,
    platform: str,
    account_id: str,
    min_interval_s: float = 0.02,
) -> None:
    """按 (owner_id, platform, account_id) 做轻量节流，避免集中突发触发风控。"""
    if min_interval_s <= 0:
        return
    key = (owner_id, platform, account_id)
    with _ACCOUNT_THROTTLE_LOCK:
        prev = _ACCOUNT_LAST_CALL.get(key, 0.0)
        now = time.monotonic()
        wait_s = min_interval_s - (now - prev)
        if wait_s > 0:
            time.sleep(min(wait_s, 1.0))
        _ACCOUNT_LAST_CALL[key] = time.monotonic()


def _default_publication_fetcher(
    pub: Dict[str, Any],
    *,
    db_path: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """默认只读通道：优先读取同租户本地 aweme_stats 只读快照；账号离线或无数据时返回 None 安全跳过。"""
    ext_id = str(pub.get("external_id") or "").strip()
    oid = str(pub.get("owner_id") or "").strip()
    plat = str(pub.get("platform") or "").strip()
    if not ext_id or not oid or plat != "douyin":
        return None
    try:
        with ag_mod._connect(db_path) as conn:
            if not ag_mod._table_exists(conn, "aweme_stats"):
                return None
            row = conn.execute(
                "SELECT aweme_id, play_count, digg_count, comment_count, collect_count, share_count, collected_at "
                "FROM aweme_stats WHERE owner_id=? AND aweme_id=? "
                "ORDER BY collected_at DESC LIMIT 1",
                (oid, ext_id),
            ).fetchone()
    except sqlite3.Error:
        return None
    if row is None:
        return None
    last_ts = pub.get("last_sampled_at")
    if last_ts is not None and float(row["collected_at"] or 0) <= float(last_ts):
        return None
    return {
        "aweme_id": str(row["aweme_id"]),
        "play_count": row["play_count"],
        "digg_count": row["digg_count"],
        "comment_count": row["comment_count"],
        "collect_count": row["collect_count"],
        "share_count": row["share_count"],
        "source": "aweme_stats_readonly",
    }


def _match_normalized_metric(
    pub: Dict[str, Any],
    raw_result: Any,
) -> Optional[Dict[str, Any]]:
    """将 fetcher 返回的单条或批量 Fiber/DOM 原始数据归一化并匹配到当前作品。"""
    if raw_result is None:
        return None
    plat = str(pub["platform"])
    items = normalize_extracted_metrics(plat, raw_result)
    if not items:
        return None
    ext_id = str(pub.get("external_id") or "").strip()
    if len(items) == 1 and (not ext_id or not items[0]["external_id"] or items[0]["external_id"] == ext_id):
        return items[0]
    if ext_id:
        for item in items:
            if item["external_id"] == ext_id:
                return item
        return None
    return items[0]


def _get_latest_active_sample(
    owner_id: str,
    publication_id: str,
    *,
    db_path: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    with ag_mod._connect(db_path) as conn:
        ag_mod.ensure_attribution_schema(conn)
        row = conn.execute(
            "SELECT * FROM publication_metric_samples "
            "WHERE owner_id=? AND publication_id=? AND active=1 "
            "ORDER BY bucket_ts DESC, id DESC LIMIT 1",
            (owner_id, publication_id),
        ).fetchone()
    return ag_mod._sample_row_to_dict(row) if row is not None else None


def sample_due_publications(
    *,
    owner_id: Optional[str] = None,
    platform: Optional[str] = None,
    db_path: Optional[str] = None,
    limit: int = 15,
    fetcher: Optional[Callable[[Dict[str, Any]], Any]] = None,
    now: Optional[float] = None,
    min_interval_per_account_s: float = 0.02,
) -> Dict[str, Any]:
    """扫描到期作品并执行采样写入；抓取出错、返回空或归零退化时绝不覆盖旧快照。"""
    now_ts = float(now) if now is not None else time.time()
    due_pubs = list_due_publications(
        owner_id=owner_id, platform=platform, db_path=db_path, now=now_ts, limit=limit
    )
    sampled = skipped = failed = 0
    items: List[Dict[str, Any]] = []
    errors: List[Dict[str, Any]] = []

    for pub in due_pubs:
        oid = str(pub["owner_id"])
        plat = str(pub["platform"])
        acc = str(pub["account_id"])
        pid = str(pub["publication_id"])
        _throttle_account(oid, plat, acc, min_interval_s=min_interval_per_account_s)
        try:
            raw = fetcher(pub) if fetcher is not None else _default_publication_fetcher(pub, db_path=db_path)
        except Exception as exc:  # noqa: BLE001
            failed += 1
            errors.append({"publication_id": pid, "platform": plat, "error": str(exc)[:200]})
            continue

        metric = _match_normalized_metric(pub, raw)
        if metric is None:
            skipped += 1
            continue

        total_signal = (
            metric["views"] + metric["likes"] + metric["comments"] + metric["collects"] + metric["shares"]
        )
        if total_signal == 0:
            prev = _get_latest_active_sample(oid, pid, db_path=db_path)
            if prev is not None and (
                int(prev["views"]) + int(prev["likes"]) + int(prev["comments"])
                + int(prev["collects"]) + int(prev["shares"])
            ) > 0:
                skipped += 1
                continue

        granularity = str(pub["schedule"]["bucket"])
        pub_ts = float(pub.get("published_at") or 0.0)
        bucket_ts = max(now_ts, pub_ts) if pub_ts > 0 else now_ts
        try:
            saved = ag_mod.record_metric_sample_atomic(
                owner_id=oid,
                publication_id=pid,
                granularity=granularity,
                bucket_ts=bucket_ts,
                platform=plat,
                views=metric["views"],
                likes=metric["likes"],
                comments=metric["comments"],
                collects=metric["collects"],
                shares=metric["shares"],
                extra={
                    "valid_fields": metric["valid_fields"],
                    "filtered_fields": metric["filtered_fields"],
                },
                db_path=db_path,
            )
        except Exception as exc:  # noqa: BLE001
            failed += 1
            errors.append({"publication_id": pid, "platform": plat, "error": str(exc)[:200]})
            continue

        sampled += 1
        items.append({
            "publication_id": pid,
            "owner_id": oid,
            "platform": plat,
            "granularity": granularity,
            "bucket_ts": saved["bucket_ts"],
            "views": saved["views"],
            "likes": saved["likes"],
        })

    return {
        "checked": len(due_pubs),
        "sampled": sampled,
        "skipped": skipped,
        "failed": failed,
        "items": items,
        "errors": errors[:20],
        "ran_at": now_ts,
    }


def _discover_active_accounts(
    *,
    owner_id: Optional[str] = None,
    platform: Optional[str] = None,
    db_path: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """按租户与平台发现活跃账号（仅读目标库与显式生产账号库，绝不跨租户或跨平台泄露）。"""
    oid = str(owner_id).strip() if owner_id is not None and str(owner_id).strip() else None
    plat = _resolve_optional_platform(platform)
    seen: Dict[Tuple[str, str, str], Dict[str, Any]] = {}

    with ag_mod._connect(db_path) as conn:
        ag_mod.ensure_attribution_schema(conn)
        for sql_base in (
            "SELECT DISTINCT owner_id, platform, account_id FROM episode_publications "
            "WHERE COALESCE(state, 'published') IN ('published', 'done', 'success', '')",
            "SELECT DISTINCT owner_id, platform, account_id FROM account_follower_daily WHERE 1=1",
        ):
            sql = sql_base
            params: List[Any] = []
            if oid is not None:
                sql += " AND owner_id=?"
                params.append(oid)
            if plat is not None:
                sql += " AND platform=?"
                params.append(plat)
            for r in conn.execute(sql, params).fetchall():
                key = (str(r["owner_id"]), str(r["platform"]), str(r["account_id"]))
                if all(key) and key not in seen:
                    seen[key] = {
                        "owner_id": key[0],
                        "platform": key[1],
                        "account_id": key[2],
                        "profile": {},
                    }

    # 仅在未指定临时测试库时，合并本地托管账号库中已启用账号的缓存 profile（只读）
    if db_path is None and not os.environ.get("DY_CONSOLE_DB"):
        try:
            from .accounts import AccountStore

            store = AccountStore()
            for acc in store.list(owner_id=oid, is_admin=(oid is None), platform=plat):
                if not getattr(acc, "enabled", True):
                    continue
                a_oid = str(getattr(acc, "owner_id", "") or "").strip()
                a_plat = ag_mod.normalize_platform(getattr(acc, "platform", "douyin"), allow_all=False)
                a_id = str(getattr(acc, "account_id", "") or "").strip()
                if not (a_oid and a_id):
                    continue
                if oid is not None and a_oid != oid:
                    continue
                if plat is not None and a_plat != plat:
                    continue
                key = (a_oid, a_plat, a_id)
                entry = seen.setdefault(
                    key,
                    {"owner_id": a_oid, "platform": a_plat, "account_id": a_id, "profile": {}},
                )
                prof = getattr(acc, "profile", None)
                if isinstance(prof, dict):
                    entry["profile"] = dict(prof)
        except Exception:  # noqa: BLE001
            pass

    return list(seen.values())


def _default_follower_fetcher(account: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """默认粉丝只读通道：仅从已持久化的账号 profile 读取粉丝/获赞，离线或无数据时返回 None。"""
    prof = account.get("profile")
    if not isinstance(prof, dict) or not prof:
        return None
    total = None
    for k in ("follower_count", "fans_count", "followers", "fans", "mplatform_followers_count"):
        if k in prof:
            total = _parse_metric_int(prof.get(k))
            if total is not None:
                break
    if total is None:
        return None
    likes = None
    for k in ("total_favorited", "likes_count", "likes", "liked_count"):
        if k in prof:
            likes = _parse_metric_int(prof.get(k))
            if likes is not None:
                break
    return {"total": total, "likes": likes, "source": "profile_cache"}


def _parse_follower_payload(raw: Any) -> Optional[Dict[str, Any]]:
    if not isinstance(raw, dict):
        return None
    total = None
    for k in ("total", "follower_count", "fans_count", "followers", "fans"):
        if k in raw:
            total = _parse_metric_int(raw.get(k))
            if total is not None:
                break
    if total is None:
        return None
    gain = _parse_metric_int(raw.get("gain")) if "gain" in raw else None
    loss = _parse_metric_int(raw.get("loss")) if "loss" in raw else None
    source = str(raw.get("source") or "live").strip() or "live"
    return {"total": total, "gain": gain, "loss": loss, "source": source}


def sample_account_followers_daily(
    *,
    owner_id: Optional[str] = None,
    platform: Optional[str] = None,
    db_path: Optional[str] = None,
    fetcher: Optional[Callable[[Dict[str, Any]], Any]] = None,
    now: Optional[float] = None,
) -> Dict[str, Any]:
    """扫描活跃账号，按日补采粉丝数写入 account_follower_daily；异常账号跳过绝不归零。"""
    now_ts = float(now) if now is not None else time.time()
    day = time.strftime("%Y-%m-%d", time.localtime(now_ts))
    accounts = _discover_active_accounts(owner_id=owner_id, platform=platform, db_path=db_path)
    sampled = skipped = failed = 0
    items: List[Dict[str, Any]] = []
    errors: List[Dict[str, Any]] = []

    for acc in accounts:
        oid, plat, acc_id = acc["owner_id"], acc["platform"], acc["account_id"]
        with ag_mod._connect(db_path) as conn:
            ag_mod.ensure_attribution_schema(conn)
            today_row = conn.execute(
                "SELECT 1 FROM account_follower_daily "
                "WHERE owner_id=? AND platform=? AND account_id=? AND day=?",
                (oid, plat, acc_id, day),
            ).fetchone()
            if today_row is not None:
                skipped += 1
                continue
            prev_row = conn.execute(
                "SELECT total FROM account_follower_daily "
                "WHERE owner_id=? AND platform=? AND account_id=? AND day<? "
                "ORDER BY day DESC LIMIT 1",
                (oid, plat, acc_id, day),
            ).fetchone()
        prev_total = int(prev_row["total"]) if prev_row is not None else None
        try:
            raw = fetcher(acc) if fetcher is not None else _default_follower_fetcher(acc)
        except Exception as exc:  # noqa: BLE001
            failed += 1
            errors.append({"account_id": acc_id, "platform": plat, "error": str(exc)[:200]})
            continue
        parsed = _parse_follower_payload(raw)
        if parsed is None or (parsed["total"] == 0 and prev_total is not None and prev_total > 0):
            skipped += 1
            continue
        gain = parsed["gain"]
        loss = parsed["loss"]
        if gain is None or loss is None:
            if prev_total is not None:
                delta = parsed["total"] - prev_total
                gain = max(0, delta) if gain is None else gain
                loss = max(0, -delta) if loss is None else loss
            else:
                gain = 0 if gain is None else gain
                loss = 0 if loss is None else loss
        saved = ag_mod.upsert_account_follower_daily(
            oid, plat, acc_id, day,
            total=parsed["total"], gain=gain, loss=loss,
            source=parsed["source"], updated_at=now_ts, db_path=db_path,
        )
        sampled += 1
        items.append(saved)

    return {
        "day": day, "checked": len(accounts), "sampled": sampled,
        "skipped": skipped, "failed": failed, "items": items,
        "errors": errors[:20], "ran_at": now_ts,
    }


def _scope_key(owner_id: Optional[str], platform: Optional[str]) -> Tuple[str, str]:
    oid = str(owner_id).strip() if owner_id is not None and str(owner_id).strip() else "__all__"
    plat = _resolve_optional_platform(platform) or "all"
    return (oid, plat)


def run_metrics_sampling_tick(
    *,
    owner_id: Optional[str] = None,
    platform: Optional[str] = None,
    db_path: Optional[str] = None,
    pub_fetcher: Optional[Callable[[Dict[str, Any]], Any]] = None,
    follower_fetcher: Optional[Callable[[Dict[str, Any]], Any]] = None,
    now: Optional[float] = None,
    limit: int = 15,
) -> Dict[str, Any]:
    """统一周期采样入口：依次执行作品到期采样与账号日粉丝采样，供 TaskSupervisor 或手动触发调用。"""
    now_ts = float(now) if now is not None else time.time()
    norm_plat = _resolve_optional_platform(platform)
    pub_summary = sample_due_publications(
        owner_id=owner_id,
        platform=norm_plat,
        db_path=db_path,
        limit=limit,
        fetcher=pub_fetcher,
        now=now_ts,
    )
    follower_summary = sample_account_followers_daily(
        owner_id=owner_id,
        platform=norm_plat,
        db_path=db_path,
        fetcher=follower_fetcher,
        now=now_ts,
    )
    result: Dict[str, Any] = {
        "owner_id": str(owner_id).strip() if owner_id else None,
        "platform": norm_plat or "all",
        "ran_at": now_ts,
        "publications": pub_summary,
        "followers": follower_summary,
    }
    key = _scope_key(owner_id, norm_plat)
    with _STATUS_LOCK:
        _LAST_RUN_BY_SCOPE[key] = {
            "platform": result["platform"],
            "ran_at": now_ts,
            "publications_checked": pub_summary["checked"],
            "publications_sampled": pub_summary["sampled"],
            "publications_skipped": pub_summary["skipped"],
            "publications_failed": pub_summary["failed"],
            "followers_checked": follower_summary["checked"],
            "followers_sampled": follower_summary["sampled"],
            "followers_skipped": follower_summary["skipped"],
            "followers_failed": follower_summary["failed"],
        }
    return result


def get_sampler_status(
    owner_id: Optional[str] = None,
    *,
    platform: Optional[str] = None,
    db_path: Optional[str] = None,
    now: Optional[float] = None,
) -> Dict[str, Any]:
    """返回采样节奏规则、当前待采队列统计与最近一次采样摘要（严格按 owner_id 与 platform 隔离）。"""
    now_ts = float(now) if now is not None else time.time()
    norm_plat = _resolve_optional_platform(platform)
    oid = str(owner_id).strip() if owner_id is not None and str(owner_id).strip() else None

    sql = (
        "SELECT p.id, p.published_at, p.created_at, "
        "(SELECT MAX(s.bucket_ts) FROM publication_metric_samples s "
        " WHERE s.owner_id=p.owner_id AND s.publication_id=p.id AND s.active=1) AS last_sampled_at "
        "FROM episode_publications p WHERE COALESCE(p.state, 'published') IN ('published', 'done', 'success', '')"
    )
    params: List[Any] = []
    if oid is not None:
        sql += " AND p.owner_id=?"
        params.append(oid)
    if norm_plat is not None:
        sql += " AND p.platform=?"
        params.append(norm_plat)

    with ag_mod._connect(db_path) as conn:
        ag_mod.ensure_attribution_schema(conn)
        rows = conn.execute(sql, params).fetchall()

    due_6h = due_daily = expired_30d = active_waiting = 0
    for row in rows:
        pub_ts = row["published_at"] if row["published_at"] is not None else row["created_at"]
        last_ts = float(row["last_sampled_at"]) if row["last_sampled_at"] is not None else None
        sched = evaluate_sampling_schedule(pub_ts, last_ts, now=now_ts)
        if not sched["active"]:
            expired_30d += 1
        elif sched["due"]:
            if sched["bucket"] == "6h":
                due_6h += 1
            else:
                due_daily += 1
        else:
            active_waiting += 1

    key = _scope_key(oid, norm_plat)
    with _STATUS_LOCK:
        last_run = dict(_LAST_RUN_BY_SCOPE[key]) if key in _LAST_RUN_BY_SCOPE else None

    return {
        "platform": norm_plat or "all",
        "schedule_policy": {
            "hot_window_hours": 72,
            "hot_interval_hours": 6,
            "long_tail_days": 30,
            "long_tail_interval_hours": 24,
            "stop_after_days": 30,
            "manual_trigger_allowed": True,
        },
        "extractors": sorted(_EXTRACTOR_JS_MAP.keys()),
        "queue": {
            "total_publications": len(rows),
            "due_now": due_6h + due_daily,
            "due_6h": due_6h,
            "due_daily": due_daily,
            "active_waiting": active_waiting,
            "expired_30d": expired_30d,
        },
        "last_run": last_run,
    }
