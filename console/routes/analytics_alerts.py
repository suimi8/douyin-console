"""经营分析、跨房排行与告警规则路由（从 console.api 抽出）。"""
from __future__ import annotations

import time
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

router = APIRouter()


def _notify(owner_id, level, category, title, message, payload=None, dedup_key=""):
    try:
        from console import notify_hub
        fn = getattr(notify_hub, "safe_emit", None)
        if fn:
            fn(owner_id or "", level, category, title, message, payload=payload, dedup_key=dedup_key)
        else:
            notify_hub.emit_notification(owner_id or "", level, category, title, message, payload=payload, dispatch_webhooks=False)
    except Exception:
        pass


def _h():
    """Run-time host module lookup so monkeypatch on console.api stays effective."""
    from .. import api as _api
    return _api

__all__ = [
    "_an",
    "analytics_series",
    "rank_cross_room",
    "rank_room",
    "rank_probe",
    "analytics_summary",
    "analytics_rank_diff",
    "analytics_top_speakers",
    "analytics_top_gifts",
    "rank_gifts",
    "analytics_growth",
    "_al",
    "RulesIn",
    "alerts_rules",
    "alerts_set_rules",
    "alerts_sync_defaults",
    "alerts_scan",
    "alerts_status",
    "alerts_recent",
]

# ---------------- P2: 分析 + 告警 ----------------

def _an():
    from ..analytics import RoomAnalytics
    return RoomAnalytics(_h()._store())


@router.get("/api/analytics/series")
def analytics_series(room_id: str, minutes: int = 30,
                     bucket_s: int = 60,
                     account_id: Optional[str] = None) -> Dict[str, Any]:
    """房间时序: 在线人数 / 弹幕速率 / 礼物消耗。"""
    return _h()._an().series(room_id, minutes=minutes, bucket_s=bucket_s,
                        account_id=account_id)


@router.get("/api/rank/cross_room")
def rank_cross_room(minutes: int = 60, limit: int = 50,
                    account_id: Optional[str] = None) -> Dict[str, Any]:
    """跨房间横向排行：在线峰值/均值、弹幕、礼物音币。

    只读 room_samples / gift_events，不额外打抖音接口。
    """
    mins = max(1, min(int(minutes), 1440))
    since = time.time() - mins * 60
    where = "s.ts>=?"
    args: List[Any] = [since]
    if account_id is not None:
        where += " AND s.account_id=?"
        args.append(str(account_id))
    rows = _h()._store().query(
        "SELECT s.account_id, s.room_id,"
        "  (SELECT title FROM room_samples x WHERE x.room_id=s.room_id"
        "    AND x.account_id=s.account_id"
        "    ORDER BY x.ts DESC LIMIT 1) AS title,"
        "  (SELECT anchor_name FROM room_samples x WHERE x.room_id=s.room_id"
        "    AND x.account_id=s.account_id"
        "    ORDER BY x.ts DESC LIMIT 1) AS anchor_name,"
        "  MAX(s.online_user_count) AS online_peak,"
        "  AVG(s.online_user_count) AS online_avg,"
        "  COALESCE(SUM(s.danmaku_total),0) AS danmaku,"
        "  COALESCE(SUM(s.danmaku_speech),0) AS speech,"
        "  COALESCE((SELECT SUM(g.diamond_total) FROM gift_events g"
        "    WHERE g.room_id=s.room_id AND g.account_id=s.account_id"
        "    AND g.ts>=?),0) AS gift_diamond"
        " FROM room_samples s WHERE " + where +
        " GROUP BY s.account_id, s.room_id"
        " ORDER BY online_peak DESC, danmaku DESC LIMIT ?",
        tuple([since] + args + [max(1, min(int(limit), 200))]))
    out = []
    for r in rows:
        d = dict(r)
        d["online_avg"] = round(float(d.get("online_avg") or 0), 1)
        out.append(d)
    return {"minutes": mins, "count": len(out), "rooms": out}


@router.get("/api/rank/room")
def rank_room(room_id: str, rank_type: str = "30", anchor_id: str = "",
              account_id: Optional[str] = None) -> Dict[str, Any]:
    """单房间官方榜。

    rank_type: 30=在线观众 / 31=贡献榜 / hour=小时榜 / popularity=人气榜 /
               linkmic=连麦小时榜
    后三种来自 T2 挖掘的 JS 证据端点（_work/agent_notes/T2_rank_probe_results.json），
    实测均返回 100 个真实排名。
    """
    aid = (anchor_id or "").strip()
    if not aid:
        row = _h()._store().query_one(
            "SELECT anchor_id FROM room_samples WHERE room_id=? "
            "AND anchor_id IS NOT NULL AND anchor_id!='' "
            "ORDER BY ts DESC LIMIT 1", (room_id,))
        aid = str((row or {}).get("anchor_id") or "")
    if not aid:
        raise HTTPException(status_code=400, detail="缺少 anchor_id，且本地没有该房间的采样记录")

    owner_rank = None
    extra: Dict[str, Any] = {}
    if rank_type == "hour":
        path = "/webcast/ranklist/hour_detail/"
        extra = {"room_id": room_id, "anchor_id": aid}
    elif rank_type == "popularity":
        path = "/webcast/ranklist/popularity/"
        extra = {"room_id": room_id, "anchor_id": aid}
    elif rank_type == "linkmic":
        path = "/webcast/linkmic_profit/hour_ranklist/"
        extra = {"room_id": room_id, "anchor_id": aid}
    else:
        path = "/webcast/ranklist/audience/"

    if path == "/webcast/ranklist/audience/":
        r = _h()._live_call(
            lambda c, a: _h().livemod.audience_ranklist(
                c, a, room_id, aid, rank_type=str(rank_type)),
            account_id)
        if not r.get("ok"):
            return {"room_id": room_id, "anchor_id": aid,
                    "rank_type": str(rank_type),
                    "ok": False, "status_code": r.get("status_code"),
                    "count": 0, "ranks": [],
                    "verdict": r.get("verdict") or r.get("error")}
        # audience_ranklist 已经摊平 users；回 API 语义 (ranks=行, 附诚实标记)
        out = []
        for x in r.get("users") or []:
            out.append({
                "rank": x.get("rank"),
                "user_id": x.get("user_id"),
                "nickname": x.get("nickname"),
                "sec_uid": x.get("sec_uid"),
                "score": x.get("score"),
                "delta": x.get("delta"),
                "avatar": x.get("avatar"),
                "pay_level": x.get("pay_level"),
                "fans_level": x.get("fans_level"),
                "is_following": x.get("is_following"),
                "is_follower": x.get("is_follower"),
            })
        return {"room_id": room_id, "anchor_id": aid,
                "rank_type": str(rank_type),
                "ok": True, "status_code": r.get("status_code"),
                "count": len(out), "ranks": out,
                "masked_count": r.get("masked_count", 0),
                "masked": r.get("masked", False),
                "score_is_stub": r.get("score_is_stub", False),
                "owner_rank": None}

    # 全站系榜单 (小时榜/人气榜/连麦小时榜)：语义不变，附真实分（score 为
    # ranks[i].score, 真实值；score_is_stub 仅适用于观众榜）。
    r = _h()._live_call(
        lambda c, a: _h().livemod._fetch_pc(c, a, path, dict(extra)),
        account_id)
    if not r.get("ok"):
        return {"room_id": room_id, "anchor_id": aid, "rank_type": str(rank_type),
                "ok": False, "status_code": r.get("status_code"),
                "count": 0, "ranks": [],
                "verdict": r.get("verdict") or r.get("error")}
    data = r.get("data") or {}
    ranks = data.get("ranks") or data.get("rank_list") or []
    out = []
    for x in ranks:
        u = x.get("user") or {}
        av = ((u.get("avatar_thumb") or {}).get("url_list") or [None])[0]
        out.append({
            "rank": x.get("rank"),
            "user_id": u.get("id_str") or u.get("id"),
            "nickname": u.get("nickname"),
            "sec_uid": u.get("sec_uid"),
            "score": x.get("score"),
            "delta": x.get("delta"),
            "avatar": av,
        })
    od = data.get("owner_rank")
    if isinstance(od, dict):
        ou = od.get("user") or {}
        owner_rank = {"rank": od.get("rank"), "nickname": ou.get("nickname"),
                      "score": od.get("score")}
    return {"room_id": room_id, "anchor_id": aid, "rank_type": str(rank_type),
            "ok": True, "status_code": r.get("status_code"),
            "count": len(out), "ranks": out, "owner_rank": owner_rank,
            "masked_count": 0, "masked": False, "score_is_stub": False}


@router.get("/api/rank/probe")
def rank_probe(room_id: str = "", anchor_id: str = "",
               account_id: Optional[str] = None) -> Dict[str, Any]:
    """官方全站榜探测：逐条试候选 ranklist 路径，只读。"""
    return _h()._live_call(
        lambda c, a: _h().livemod.probe_rank_endpoints(c, a, room_id, anchor_id),
        account_id)


@router.get("/api/analytics/summary")
def analytics_summary(room_id: str, minutes: int = 60,
                      account_id: Optional[str] = None) -> Dict[str, Any]:
    return _h()._an().summary(room_id, minutes=minutes, account_id=account_id)


@router.get("/api/analytics/rank_diff")
def analytics_rank_diff(room_id: str, rank_type: str = "30",
                        account_id: Optional[str] = None) -> Dict[str, Any]:
    """最近两次榜单快照差分 (新进/掉榜/名次变化/分数增量)。"""
    return _h()._an().rank_diff(room_id, rank_type, account_id=account_id)


@router.get("/api/analytics/top_speakers")
def analytics_top_speakers(room_id: str, minutes: int = 30,
                           limit: int = 20,
                           account_id: Optional[str] = None) -> Dict[str, Any]:
    """高频发言用户 (已排除福袋口令)。"""
    return {"room_id": room_id, "speakers": _h()._an().top_speakers(
        room_id, minutes=minutes, limit=limit, account_id=account_id)}


@router.get("/api/analytics/top_gifts")
def analytics_top_gifts(room_id: str, minutes: int = 30,
                        limit: int = 20,
                        account_id: Optional[str] = None) -> Dict[str, Any]:
    return {"room_id": room_id, "gifts": _h()._an().top_gifts(
        room_id, minutes=minutes, limit=limit, account_id=account_id)}


@router.get("/api/rank/gifts")
def rank_gifts(room_id: str, minutes: int = 60, limit: int = 30,
               account_id: Optional[str] = None) -> Dict[str, Any]:
    """本地贡献榜：真实送礼用户 (自有 gift_events 聚合, 无官方模拟分)。

    口径与 /api/live/speakers 一致: 只收数字 uid 且非 111111 脱敏行。
    """
    users = _h()._an().top_givers(room_id, minutes=int(minutes), limit=limit,
                             account_id=account_id)
    return {"room_id": room_id, "minutes": int(minutes),
            "count": len(users), "users": users}


@router.get("/api/analytics/growth")
def analytics_growth(room_id: str, minutes: int = 60,
                     limit: int = 20) -> Dict[str, Any]:
    """最近 N 分钟出现且增长最快的作品。"""
    return {"items": _h()._an().growth(room_id, minutes=minutes, limit=limit)}


def _al():
    from ..alerting import get_alerter
    return get_alerter()


class RulesIn(BaseModel):
    rules: List[Dict[str, Any]]


@router.get("/api/alerts/rules")
def alerts_rules() -> Dict[str, Any]:
    al = _h()._al()
    if not al:
        return {"rules": [], "active": False}
    return {"rules": al.rules_public(), "active": True,
            "valid_metrics": list(_h().ANALYTICS_METRICS)}


@router.put("/api/alerts/rules")
async def alerts_set_rules(body: RulesIn) -> Dict[str, Any]:
    """热替换告警规则 (阈值改动立即生效, 清空冷却)。"""
    al = _h()._al()
    if not al:
        raise HTTPException(status_code=409, detail="告警器未初始化")
    out = al.set_rules(body.rules)
    try:
        await _h()._settings().set("alerts.rules", body.rules, by="api")
    except Exception:
        pass
    await _h()._store().log_event("alerts.rules_updated",
                             {"count": len(out), "keys": [r.key for r in out]})
    return {"ok": True, "count": len(out), "rules": al.rules_public()}


@router.post("/api/alerts/sync_defaults")
async def alerts_sync_defaults() -> Dict[str, Any]:
    """按设置面板里的阈值重建规则 (弹幕刷屏/礼物爆发/在线突增...)。"""
    al = _h()._al()
    if not al:
        raise HTTPException(status_code=409, detail="告警器未初始化")
    sg = _h()._settings()
    cd = float(sg.get("alerts.default_cooldown_s", 300))
    out = al.set_rules([
        {"key": "danmaku_flood", "label": "弹幕刷屏", "severity": "warn",
         "threshold": sg.get("alerts.danmaku_flood_per_min", 120.0),
         "cooldown_s": cd, "unit": "条/分", "metric": "danmaku_rate_max"},
        {"key": "danmaku_flood_critical", "label": "弹幕刷屏(严重)",
         "severity": "critical",
         "threshold": sg.get("alerts.danmaku_flood_per_min", 120.0) * 3,
         "cooldown_s": cd, "unit": "条/分", "metric": "danmaku_rate_max"},
        {"key": "gift_burst", "label": "礼物爆发", "severity": "warn",
         "threshold": sg.get("alerts.gift_burst_diamond", 5000.0),
         "cooldown_s": cd, "unit": "音币", "metric": "diamond_total"},
        {"key": "gift_event_burst", "label": "礼物频次异常", "severity": "warn",
         "threshold": sg.get("alerts.gift_event_burst_per_min", 20),
         "cooldown_s": cd, "unit": "次/分", "metric": "gift_events"},
        {"key": "online_spike", "label": "在线突增", "severity": "warn",
         "threshold": sg.get("alerts.online_spike_pct", 30.0),
         "cooldown_s": cd, "comparator": "pct_change", "unit": "%",
         "metric": "online_delta_pct"},
        {"key": "online_crash", "label": "在线暴跌", "severity": "critical",
         "threshold": sg.get("alerts.online_crash_pct", -30.0),
         "cooldown_s": cd, "comparator": "pct_change", "unit": "%",
         "metric": "online_delta_pct"},
        {"key": "hot_speaker", "label": "高频发言用户", "severity": "info",
         "threshold": sg.get("alerts.hot_speaker_count", 8),
         "cooldown_s": cd, "unit": "条", "metric": "hot_speaker"},
        {"key": "rank_churn", "label": "榜单剧烈变动", "severity": "info",
         "threshold": sg.get("alerts.rank_churn", 40),
         "cooldown_s": cd, "unit": "人", "metric": "rank_churn"},
    ])
    try:
        await _h()._settings().set("alerts.rules", al.rules_public(), by="api")
    except Exception:
        pass
    return {"ok": True, "count": len(out), "rules": al.rules_public()}


@router.post("/api/alerts/scan")
async def alerts_scan(minutes: int = 5, room_ids: Optional[str] = None,
                      account_id: Optional[str] = None) -> Dict[str, Any]:
    """手动触发告警扫描。"""
    al = _h()._al()
    if not al:
        raise HTTPException(status_code=409, detail="告警器未初始化")
    if room_ids:
        ids = [x.strip() for x in room_ids.split(",") if x.strip()]
    else:
        m = _h()._mgr(account_id)
        ids = list(m.rooms.keys())
    if not ids:
        return {"scanned": 0, "matched": 0, "items": [],
                "hint": "没有在采集的房间, 请先 POST /api/collector/rooms"}
    res = await al.scan(ids, minutes=max(1, min(minutes, 240)),
                        account_id=account_id)
    if isinstance(res, dict):
        matched = int(res.get("matched") or 0)
        items = list(res.get("items") or [])
        if matched > 0 or items:
            try:
                owner_id, _ = _h()._tenant_scope()
            except Exception:
                owner_id = ""
            labels = [str(it.get("label") or it.get("key") or "告警") for it in items[:3]]
            _notify(
                owner_id,
                "warn",
                "live",
                "直播告警规则触发（%d 条）" % (matched or len(items)),
                "命中规则：%s" % ("、".join(labels) if labels else "请查看告警记录"),
                payload={"matched": matched or len(items), "scanned": res.get("scanned"),
                         "account_id": account_id or "", "labels": labels},
                dedup_key="alerts_scan:%s:%d" % (account_id or "", matched or len(items)),
            )
    return res


@router.get("/api/alerts/status")
def alerts_status(account_id: Optional[str] = None) -> Dict[str, Any]:
    owner_id, is_admin = _h()._tenant_scope()
    if not is_admin and not owner_id:
        return {"active": False, "recent": []}
    al = _h()._al()
    if not al:
        return {"active": False, "recent": []}
    if account_id is not None:
        _h()._account_or_409(account_id)
    st = dict(al.status())
    if account_id is not None:
        st["recent"] = [x for x in al.recent
                        if x.get("account_id") == account_id][:20]
    elif not is_admin:
        owned_ids = {a.account_id for a in _h().store().list(owner_id=owner_id, is_admin=False)}
        st["recent"] = [x for x in al.recent
                        if x.get("account_id") in owned_ids][:20]
    return st


@router.get("/api/alerts/recent")
def alerts_recent(limit: int = 50,
                  account_id: Optional[str] = None) -> Dict[str, Any]:
    owner_id, is_admin = _h()._tenant_scope()
    if not is_admin and not owner_id:
        return {"items": []}
    al = _h()._al()
    items = al.recent if al else []
    if account_id is not None:
        _h()._account_or_409(account_id)
        items = [x for x in items if x.get("account_id") == account_id]
    elif not is_admin:
        owned_ids = {a.account_id for a in _h().store().list(owner_id=owner_id, is_admin=False)}
        items = [x for x in items if x.get("account_id") in owned_ids]
    return {"items": items[:limit]}

