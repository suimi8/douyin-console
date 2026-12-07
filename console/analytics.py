# -*- coding: utf-8 -*-
"""P2: 数据分析层 —— 排行增量对比 / 时序趋势 / 告警规则。

三块能力
--------
1. **排行增量对比** ``diff_rank()``
   把两次 ``rank_snapshots`` 对比出: 新进榜 / 掉榜 / 名次变化 / 分数增量。
2. **时序查询** ``RoomAnalytics``
   从 SQLite 取房间在线人数、弹幕速率、礼物消耗、发言榜的窗口序列,
   供前端画趋势图与 AI 分析。
3. **告警规则** ``AlertRule`` / ``evaluate()``
   内置: 弹幕刷屏 / 礼物爆发 / 在线突增 / 在线暴跌 / 福袋开启 / 高频发言。
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

# ====================================================================== 排行对比
def diff_rank(prev: List[Dict[str, Any]], cur: List[Dict[str, Any]]
              ) -> Dict[str, Any]:
    """对比两次榜单快照。

    输入为 ``rank_snapshots`` 行或已裁剪的 users 列表 (需含
    ``user_id`` / ``rank`` / ``score``)。
    """
    def idx(rows: List[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
        out: Dict[str, Dict[str, Any]] = {}
        for r in rows or []:
            uid = str(r.get("user_id") or r.get("target") or "")
            if not uid:
                continue
            out[uid] = r
        return out

    p, c = idx(prev), idx(cur)
    new, dropped, moved, score_up = [], [], [], []
    for uid, row in c.items():
        if uid not in p:
            new.append({"user_id": uid, "nickname": row.get("nickname"),
                        "rank": row.get("rank"), "score": row.get("score")})
        else:
            pr = p[uid].get("rank")
            cr = row.get("rank")
            ps = p[uid].get("score") or 0
            cs = row.get("score") or 0
            if pr is not None and cr is not None and cr != pr:
                moved.append({"user_id": uid, "nickname": row.get("nickname"),
                              "from": pr, "to": cr, "delta": cr - pr})
            if cs - ps:
                score_up.append({"user_id": uid, "nickname": row.get("nickname"),
                                 "from": ps, "to": cs, "delta": cs - ps})
    for uid, row in p.items():
        if uid not in c:
            dropped.append({"user_id": uid, "nickname": row.get("nickname"),
                            "rank": row.get("rank"), "score": row.get("score")})
    moved.sort(key=lambda x: x["delta"])
    score_up.sort(key=lambda x: -(x["delta"] or 0))
    return {"new": new, "dropped": dropped, "moved": moved[:50],
            "score_up": score_up[:50],
            "counts": {"prev": len(p), "cur": len(c),
                       "new": len(new), "dropped": len(dropped),
                       "moved": len(moved), "score_up": len(score_up)}}


def latest_rank(store, room_id: str, rank_type: str = "30",
                account_id: Optional[str] = None) -> List[Dict[str, Any]]:
    """取最近一次榜单快照。"""
    where = "room_id=? AND rank_type=?"
    args: List[Any] = [str(room_id), rank_type]
    if account_id is not None:
        where += " AND account_id=?"
        args.append(str(account_id))
    row = store.query_one(
        "SELECT MAX(collected_at) t FROM rank_snapshots WHERE " + where,
        tuple(args))
    if not row or not row.get("t"):
        return []
    rows = store.query(
        "SELECT * FROM rank_snapshots WHERE " + where +
        " AND collected_at=? ORDER BY rank_index",
        tuple(args + [row["t"]]))
    out = []
    for r in rows:
        try:
            raw = json.loads(r.get("raw") or "{}")
        except Exception:
            raw = {}
        out.append({"user_id": r.get("user_id"), "rank": r.get("rank_index"),
                    "score": r.get("score"), "nickname": r.get("nickname"),
                    "display_id": r.get("display_id")})
        out[-1].update({k: v for k, v in raw.items() if k not in out[-1]})
    return out


def prev_rank(store, room_id: str, rank_type: str = "30",
              skip_latest: bool = True,
              account_id: Optional[str] = None) -> List[Dict[str, Any]]:
    """取上一次 (非最新) 榜单快照, 用于差分。"""
    where = "room_id=? AND rank_type=?"
    args: List[Any] = [str(room_id), rank_type]
    if account_id is not None:
        where += " AND account_id=?"
        args.append(str(account_id))
    rows = store.query(
        "SELECT DISTINCT collected_at FROM rank_snapshots WHERE " + where +
        " ORDER BY collected_at DESC LIMIT 2", tuple(args))
    if len(rows) < 2:
        return []
    t = rows[1]["collected_at"]
    out = []
    for r in store.query(
            "SELECT * FROM rank_snapshots WHERE " + where +
            " AND collected_at=? ORDER BY rank_index",
            tuple(args + [t])):
        out.append({"user_id": r.get("user_id"), "rank": r.get("rank_index"),
                    "score": r.get("score"), "nickname": r.get("nickname")})
    return out


# ====================================================================== 时序
class RoomAnalytics:
    """房间级时序查询 (全部只读 SQLite, 不额外发请求)。"""

    def __init__(self, store):
        self.store = store

    def series(self, room_id: str, minutes: int = 30,
               bucket_s: int = 60,
               account_id: Optional[str] = None) -> Dict[str, Any]:
        """在线人数 / 弹幕速率 / 礼物消耗的时间序列。"""
        bucket_s = max(1, int(bucket_s or 60))
        since = time.time() - minutes * 60
        where = "room_id=? AND ts>=?"
        args: List[Any] = [str(room_id), since]
        if account_id is not None:
            where += " AND account_id=?"
            args.append(str(account_id))
        rows = self.store.query(
            "SELECT * FROM room_samples WHERE " + where + " ORDER BY ts",
            tuple(args))
        buckets: Dict[int, Dict[str, Any]] = {}
        for r in rows:
            b = int(r["ts"] // bucket_s) * bucket_s
            d = buckets.setdefault(b, {
                "ts": b, "online": [], "danmaku": 0, "speech": 0,
                "speakers": [], "diamond": 0})
            if r.get("online_user_count") is not None:
                d["online"].append(r["online_user_count"])
            d["danmaku"] += r.get("danmaku_total") or 0
            d["speech"] += r.get("danmaku_speech") or 0
            if r.get("unique_speakers") is not None:
                d["speakers"].append(r["unique_speakers"])
        # 礼物单独聚合 (按桶)
        gwhere = "room_id=? AND ts>=?"
        gargs: List[Any] = [str(room_id), since]
        if account_id is not None:
            gwhere += " AND account_id=?"
            gargs.append(str(account_id))
        grows = self.store.query(
            "SELECT ts, COALESCE(diamond_total,0) d, COUNT(*) c FROM gift_events "
            "WHERE " + gwhere + " GROUP BY CAST(ts/? AS INTEGER)",
            tuple(gargs + [bucket_s]))
        for g in grows:
            b = int(g["ts"] // bucket_s) * bucket_s
            if b not in buckets:
                buckets[b] = {
                    "ts": b, "online": [], "danmaku": 0, "speech": 0,
                    "speakers": [], "diamond": 0}
            buckets[b]["diamond"] += g["d"] or 0

        out = []
        for b in sorted(buckets):
            d = buckets[b]
            on = d["online"]
            out.append({
                "ts": b,
                "online": int(sum(on) / len(on)) if on else None,
                "online_max": max(on) if on else None,
                "danmaku": d["danmaku"],
                "speech": d["speech"],
                "speakers": int(sum(d["speakers"]) / len(d["speakers"]))
                if d["speakers"] else None,
                "rate_per_min": round(d["danmaku"] * 60.0 / bucket_s, 2),
                "diamond": d["diamond"],
            })
        return {"room_id": str(room_id), "minutes": minutes,
                "bucket_s": bucket_s, "points": len(out), "series": out}

    def summary(self, room_id: str, minutes: int = 60,
                account_id: Optional[str] = None) -> Dict[str, Any]:
        """窗口汇总 (给 AI 分析与告警判断)。"""
        s = self.series(room_id, minutes=minutes, bucket_s=60,
                        account_id=account_id)
        pts = s["series"]
        onl = [p["online"] for p in pts if p["online"] is not None]
        dm = [p["danmaku"] for p in pts]
        dia = sum(p["diamond"] for p in pts)
        return {
            "room_id": str(room_id), "minutes": minutes, "samples": len(pts),
            "online_now": onl[-1] if onl else None,
            "online_max": max(onl) if onl else None,
            "online_min": min(onl) if onl else None,
            "online_avg": int(sum(onl) / len(onl)) if onl else None,
            "online_delta": (onl[-1] - onl[0]) if len(onl) > 1 else None,
            "online_delta_pct": (round((onl[-1] - onl[0]) * 100.0 / onl[0], 2)
                                 if len(onl) > 1 and onl[0] else None),
            "danmaku_total": sum(dm),
            "danmaku_rate_now": round(dm[-1], 2) if dm else None,
            "danmaku_rate_max": max(dm) if dm else None,
            "diamond_total": dia,
            "gift_events": (self.store.query_one(
                "SELECT COUNT(*) c FROM gift_events WHERE room_id=? AND ts>=?"
                + (" AND account_id=?" if account_id is not None else ""),
                tuple([str(room_id), time.time() - minutes * 60]
                      + ([str(account_id)] if account_id is not None else []))
            ) or {}).get("c", 0),
        }

    def top_speakers(self, room_id: str, minutes: int = 30,
                     limit: int = 20,
                     account_id: Optional[str] = None,
                     offset: int = 0) -> List[Dict[str, Any]]:
        """高频发言用户 (排除福袋口令)。"""
        since = time.time() - minutes * 60
        where = "room_id=? AND ts>=?"
        args: List[Any] = [str(room_id), since]
        if account_id is not None:
            where += " AND account_id=?"
            args.append(str(account_id))
        rows = self.store.query(
            "SELECT user_id, MAX(nickname) nickname, COUNT(*) c, "
            "  SUM(CASE WHEN COALESCE(is_lottery,0)=1 THEN 1 ELSE 0 END)"
            "    lottery_c, "
            "  SUM(CASE WHEN COALESCE(is_lottery,0)=0 THEN 1 ELSE 0 END)"
            "    speech, MAX(ts) last_ts "
            "FROM danmaku WHERE " + where +
            " AND COALESCE(user_id,'')<>'' "
            " AND user_id NOT GLOB '*[^0-9]*' AND user_id<>'111111' "
            "GROUP BY user_id "
            "HAVING SUM(CASE WHEN COALESCE(is_lottery,0)=0 THEN 1 ELSE 0 END)>0 "
            "ORDER BY speech DESC, last_ts DESC LIMIT ? OFFSET ?",
            tuple(args + [limit, max(0, int(offset))]))
        return [{"user_id": r["user_id"], "nickname": r["nickname"],
                 "count": r["speech"], "lottery_count": r.get("lottery_c") or 0,
                 "speech": r["speech"],
                 "last_ts": r["last_ts"]} for r in rows]

    def top_gifts(self, room_id: str, minutes: int = 30,
                  limit: int = 20,
                  account_id: Optional[str] = None) -> List[Dict[str, Any]]:
        since = time.time() - minutes * 60
        where = "room_id=? AND ts>=?"
        args: List[Any] = [str(room_id), since]
        if account_id is not None:
            where += " AND account_id=?"
            args.append(str(account_id))
        rows = self.store.query(
            "SELECT token, gift_name, COUNT(*) c, "
            "  SUM(COALESCE(diamond_total,0)) d, MAX(diamond_count) unit "
            "FROM gift_events WHERE " + where +
            " GROUP BY token ORDER BY d DESC, c DESC LIMIT ?",
            tuple(args + [limit]))
        return [{"token": r["token"], "gift_name": r["gift_name"],
                 "count": r["c"], "diamond_total": r["d"],
                 "diamond_unit": r["unit"]} for r in rows]

    def top_givers(self, room_id: str, minutes: int = 30,
                   limit: int = 30,
                   account_id: Optional[str] = None) -> List[Dict[str, Any]]:
        """本地贡献榜：按 gift_events 聚合真实送礼用户 (音浪/次数)。

        只认数字且非脱敏 (111111) 的 user_id —— 与发言榜同一口径。
        """
        since = time.time() - minutes * 60
        where = ("room_id=? AND ts>=? AND user_id IS NOT NULL AND user_id!=''"
                 " AND user_id NOT GLOB '*[^0-9]*' AND user_id<>'111111'")
        args: List[Any] = [str(room_id), since]
        if account_id is not None:
            where += " AND account_id=?"
            args.append(str(account_id))
        rows = self.store.query(
            "SELECT user_id, MAX(COALESCE(nickname,'')) AS nick,"
            "  COUNT(*) AS gifts,"
            "  SUM(COALESCE(diamond_total,0)) AS diamond_total,"
            "  MAX(ts) AS last_ts"
            " FROM gift_events WHERE " + where +
            " GROUP BY user_id ORDER BY diamond_total DESC, gifts DESC LIMIT ?",
            tuple(args + [limit]))
        return [
            {"rank": i + 1, "user_id": r["user_id"],
             "nickname": r["nick"] or "",
             "gifts": r["gifts"], "diamond_total": r["diamond_total"],
             "last_ts": r["last_ts"]}
            for i, r in enumerate(rows)]

    def lottery_now(self, room_id: str,
                    account_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
        where = "room_id=?"
        args: List[Any] = [str(room_id)]
        if account_id is not None:
            where += " AND account_id=?"
            args.append(str(account_id))
        row = self.store.query_one(
            "SELECT * FROM lottery_snapshots WHERE " + where +
            " ORDER BY collected_at DESC LIMIT 1", tuple(args))
        return row

    def rank_diff(self, room_id: str, rank_type: str = "30",
                  account_id: Optional[str] = None) -> Dict[str, Any]:
        return diff_rank(
            prev_rank(self.store, room_id, rank_type,
                      account_id=account_id),
            latest_rank(self.store, room_id, rank_type,
                        account_id=account_id))

    def growth(self, room_id: str, minutes: int = 60,
               limit: int = 20) -> List[Dict[str, Any]]:
        """作品维度增长 (最近 N 分钟 vs 之前)。"""
        now = time.time()
        recent = self.store.query(
            "SELECT aweme_id, MAX(digg_count) d, MAX(collect_count) co, "
            "  MAX(share_count) sh, MAX(comment_count) cm, "
            "  MIN(collected_at) first_ts "
            "FROM aweme_stats WHERE collected_at>=? "
            "GROUP BY aweme_id HAVING first_ts>=? "
            "ORDER BY d DESC LIMIT ?",
            (now, now - minutes * 60, limit))
        out = []
        for r in recent:
            out.append({"aweme_id": r["aweme_id"], "digg": r["d"],
                        "collect": r["co"], "share": r["sh"],
                        "comment": r["cm"]})
        return out


# ====================================================================== 告警
@dataclass
class AlertRule:
    key: str
    label: str
    severity: str                      # info / warn / critical
    threshold: float
    window_s: float = 60.0
    cooldown_s: float = 300.0
    comparator: str = "gt"             # gt / gte / lt / pct_change
    unit: str = ""
    metric: str = ""                   # 见 METRICS; 空则回退按 key 前缀推断


# 规则可用的指标 (evaluate 按此分发, 保证自定义规则也能生效)
METRICS = ("danmaku_rate_max", "diamond_total", "gift_events",
           "online_delta_pct", "hot_speaker", "rank_churn")


DEFAULT_RULES: List[AlertRule] = [
    AlertRule("danmaku_flood", "弹幕刷屏", "warn", 120.0, 60, 300, "gt", "条/分",
              "danmaku_rate_max"),
    AlertRule("danmaku_flood_critical", "弹幕刷屏(严重)", "critical",
              400.0, 60, 180, "gt", "条/分", "danmaku_rate_max"),
    AlertRule("gift_burst", "礼物爆发", "warn", 5000.0, 300, 300, "gt", "音币",
              "diamond_total"),
    AlertRule("gift_event_burst", "礼物频次异常", "warn", 20.0, 60, 300, "gt",
              "次/分", "gift_events"),
    AlertRule("online_spike", "在线突增", "warn", 30.0, 300, 600, "pct_change",
              "%", "online_delta_pct"),
    AlertRule("online_crash", "在线暴跌", "critical", -30.0, 300, 600,
              "pct_change", "%", "online_delta_pct"),
    AlertRule("hot_speaker", "高频发言用户", "info", 8.0, 300, 600, "gt", "条",
              "hot_speaker"),
    AlertRule("rank_churn", "榜单剧烈变动", "info", 40.0, 600, 900, "gt", "人",
              "rank_churn"),
]


def _metric_of(rule: AlertRule) -> str:
    if rule.metric:
        return rule.metric
    k = rule.key
    if k.startswith("danmaku_flood"):
        return "danmaku_rate_max"
    if k == "gift_burst":
        return "diamond_total"
    if k == "gift_event_burst":
        return "gift_events"
    if k in ("online_spike", "online_crash"):
        return "online_delta_pct"
    if k == "hot_speaker":
        return "hot_speaker"
    if k == "rank_churn":
        return "rank_churn"
    return ""


def evaluate(analytics: RoomAnalytics, room_id: str,
             rules: Optional[List[AlertRule]] = None,
             minutes: int = 5,
             account_id: Optional[str] = None) -> List[Dict[str, Any]]:
    """对单个房间跑一遍全部规则, 返回命中的告警列表。"""
    rules = rules if rules is not None else DEFAULT_RULES
    summ = analytics.summary(room_id, minutes=minutes,
                             account_id=account_id)
    speakers = analytics.top_speakers(room_id, minutes, 3,
                                      account_id=account_id)
    churn = analytics.rank_diff(room_id,
                                account_id=account_id)["counts"]["new"] + \
        analytics.rank_diff(room_id,
                            account_id=account_id)["counts"]["dropped"]
    values = {
        "danmaku_rate_max": summ.get("danmaku_rate_max") or 0.0,
        "diamond_total": summ.get("diamond_total") or 0.0,
        "gift_events": summ.get("gift_events") or 0,
        "online_delta_pct": summ.get("online_delta_pct"),
        "hot_speaker": speakers[0]["speech"] if speakers else 0,
        "rank_churn": churn,
    }
    extras = {
        "hot_speaker": {"top": speakers},
        "rank_churn": None,
        "diamond_total": {"top": analytics.top_gifts(
            room_id, minutes, 3, account_id=account_id)},
        "online_delta_pct": {"online_now": summ.get("online_now"),
                             "online_delta": summ.get("online_delta")},
    }
    out: List[Dict[str, Any]] = []
    now = time.time()
    unresolved: List[str] = []
    for rule in rules:
        metric = _metric_of(rule)
        val = values.get(metric) if metric else None
        if not metric or val is None:
            unresolved.append("%s(metric=%s)" % (rule.key, metric or "<未指定>"))
            continue
        fired = False
        if rule.comparator == "pct_change":
            fired = ((rule.threshold >= 0 and val >= rule.threshold) or
                     (rule.threshold < 0 and val <= rule.threshold))
        elif rule.comparator == "lt":
            fired = val < rule.threshold
        elif rule.comparator == "gte":
            fired = val >= rule.threshold
        else:
            fired = val > rule.threshold
        if not fired:
            continue
        out.append({"key": rule.key, "label": rule.label,
                    "severity": rule.severity, "metric": metric,
                    "account_id": account_id,
                    "value": round(float(val), 2), "threshold": rule.threshold,
                    "unit": rule.unit, "room_id": str(room_id), "ts": now,
                    "window_s": rule.window_s, "cooldown_s": rule.cooldown_s,
                    "context": extras.get(metric) or {},
                    "summary": summ})
    if unresolved:
        # 配置问题要显式暴露, 而不是静默跳过
        out.append({"key": "rule_unresolved", "label": "规则指标未指定",
                    "severity": "info", "metric": "", "value": 0,
                    "account_id": account_id,
                    "threshold": 0, "unit": "", "room_id": str(room_id),
                    "ts": now, "window_s": 0, "cooldown_s": 0,
                    "context": {"unresolved": unresolved,
                                "valid_metrics": list(METRICS)},
                    "summary": summ})
    return out


def evaluate_all(store, room_ids: List[str], minutes: int = 5,
                 account_id: Optional[str] = None) -> Dict[str, Any]:
    an = RoomAnalytics(store)
    res: List[Dict[str, Any]] = []
    for rid in room_ids:
        try:
            res.extend(evaluate(an, rid, minutes=minutes,
                                account_id=account_id))
        except Exception as e:                            # noqa: BLE001
            res.append({"key": "eval_error", "severity": "info",
                        "room_id": rid, "error": str(e)[:120]})
    sev_order = {"critical": 0, "warn": 1, "info": 2}
    res.sort(key=lambda x: sev_order.get(x.get("severity", "info"), 9))
    return {"rooms": len(room_ids), "alerts": len(res), "items": res}