"""异步并发探针、运行时观测、系统设置面板与事件流路由（从 console.api 抽出）。"""
from __future__ import annotations

import asyncio
import json
import time
from typing import Annotated, Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, BeforeValidator
from ..boolq import bool_parser

router = APIRouter()


def _h():
    """Run-time host module lookup so monkeypatch on console.api stays effective."""
    from .. import api as _api
    return _api

__all__ = [
    "async_room_info",
    "async_rooms",
    "async_chat_batch",
    "runtime_http",
    "SettingsPatch",
    "settings_panel",
    "settings_get",
    "settings_patch",
    "settings_reset",
    "runtime_status",
    "runtime_queue",
    "runtime_limiters",
    "events",
    "events_coverage",
]

@router.get("/api/async/room_info")
async def async_room_info(room_id: str, account_id: Optional[str] = None) -> Dict[str, Any]:
    """异步版直播间信息 (走共享连接池)。"""
    try:
        w, _c, _a = await _h()._wa(account_id)
    except RuntimeError as e:
        raise HTTPException(status_code=409, detail=str(e))
    r = await w.room_info(room_id)
    d = r.get("data") or {}
    return {"ok": r.get("ok"), "bytes": r.get("bytes"),
            "status_code": r.get("status_code"), "verdict": r.get("verdict"),
            "error": r.get("error"), "top_level_fields": len(d),
            "room_slim": _h()._slim_room(d) if d else None}


@router.get("/api/async/rooms")
async def async_rooms(room_ids: str, rounds: int = 2,
                      account_id: Optional[str] = None) -> Dict[str, Any]:
    """**多房间并发** 批量拉取直播间信息。

    room_ids 逗号分隔。返回每房间延迟与总墙钟, 用于验证并发放大倍数。
    """
    try:
        w, _c, _a = await _h()._wa(account_id)
    except RuntimeError as e:
        raise HTTPException(status_code=409, detail=str(e))
    ids = [x.strip() for x in room_ids.split(",") if x.strip()][:50]
    if not ids:
        raise HTTPException(status_code=400, detail="room_ids 不能为空")
    rounds = max(1, min(int(rounds), 10))

    import time as _t
    lat: List[int] = []

    async def one(rid: str):
        t0 = _t.monotonic()
        r = await w.room_info(rid)
        d = r.get("data") or {}
        ms = int((_t.monotonic() - t0) * 1000)
        if r.get("ok"):
            lat.append(ms)
        return {"room_id": rid, "ok": bool(r.get("ok")), "ms": ms,
                "bytes": r.get("bytes"),
                "online_user_count": d.get("user_count"),
                "title": (d.get("title") or "")[:24]}

    t0 = _t.monotonic()
    tasks = [one(rid) for _ in range(rounds) for rid in ids]
    results = await asyncio.gather(*tasks, return_exceptions=True)
    wall = _t.monotonic() - t0
    rows = []
    exc = 0
    for r in results:
        if isinstance(r, Exception):
            exc += 1
        else:
            rows.append(r)
    lat.sort()
    serial = sum(lat) / 1000.0 * len(lat) if lat else 0.0
    return {
        "requests": len(tasks), "ok": sum(1 for r in rows if r["ok"]),
        "exceptions": exc,
        "wall_s": round(wall, 3),
        "serial_estimate_s": round(serial, 3),
        "speedup": round(serial / wall, 2) if wall > 0 else None,
        "latency_p50_ms": lat[len(lat) // 2] if lat else None,
        "latency_p95_ms": lat[int(len(lat) * 0.95)] if lat else None,
        "latency_max_ms": lat[-1] if lat else None,
        "results": rows,
    }


@router.get("/api/async/chat_batch")
async def async_chat_batch(room_ids: str, seconds: float = 10.0,
                           account_id: Optional[str] = None) -> Dict[str, Any]:
    """**多房间并发** 弹幕采集 (各房间独立长轮询, 互不阻塞)。"""
    try:
        _w, c, a = await _h()._wa(account_id)
    except RuntimeError as e:
        raise HTTPException(status_code=409, detail=str(e))
    ids = [x.strip() for x in room_ids.split(",") if x.strip()][:30]
    if not ids:
        raise HTTPException(status_code=400, detail="room_ids 不能为空")
    h = _h()._state.get("http") or _h().get_http()
    limiter = await _h()._sup().limiters.get(a.account_id)
    secs = max(5.0, min(seconds, 60.0))

    import time as _t
    t0 = _t.monotonic()

    async def one(rid: str):
        return await _h().chatamod.collect_async(c, a, rid, seconds=secs,
                                            interval=2.6, http=h, limiter=limiter)

    rows = await asyncio.gather(*[one(r) for r in ids], return_exceptions=True)
    wall = _t.monotonic() - t0
    good = [r for r in rows if isinstance(r, dict)]
    return {
        "rooms": len(ids), "succeeded": len(good),
        "exceptions": len(rows) - len(good),
        "wall_s": round(wall, 2),
        "serial_estimate_s": round(secs * len(ids), 2),
        "total_danmaku": sum(r["total"] for r in good),
        "rooms_detail": [{
            "room_id": r["room_id"], "chats": r["total"],
            "speech": r["speech_total"], "speakers": r["unique_speakers"],
            "online": r["room_stats"]["online_user_count"],
            "rate_per_min": r["danmaku_rate_per_min"],
            "errors": r["errors"],
        } for r in good],
    }


@router.get("/api/runtime/http")
def runtime_http(request: Request) -> Dict[str, Any]:
    """HTTP 连接池指标 (请求数/成功率/延迟/重试)。"""
    _h()._require_admin(request)
    return (_h()._state.get("http") or _h().get_http()).stats()


# ---------------- P0: 设置面板 / 运行时 / 存储 ----------------

class SettingsPatch(BaseModel):
    patch: Dict[str, Any]
    confirm: Annotated[bool, BeforeValidator(
        bool_parser("confirm", False))] = False


@router.get("/api/settings/panel")
def settings_panel() -> Dict[str, Any]:
    """设置面板结构 (按分类, 含类型与取值范围)。前端直接渲染。"""
    sg = _h()._settings()
    return {"revision": sg.revision, "categories": sg.as_panel(),
            "danger_flags": sg.snapshot()["danger_flags"]}


@router.get("/api/settings")
def settings_get(category: Optional[str] = None) -> Dict[str, Any]:
    sg = _h()._settings()
    return {"revision": sg.revision,
            "values": sg.category(category) if category else sg.all()}


@router.patch("/api/settings")
async def settings_patch(body: SettingsPatch) -> Dict[str, Any]:
    """热更新设置。高危开关 (allow_write / allow_order / full_trust) 需 confirm=true。"""
    sg = _h()._settings()
    by = "confirmed" if body.confirm else "api"
    results = await sg.set_many(body.patch, by=by)
    ok = [r for r in results if r.get("ok")]
    bad = [r for r in results if not r.get("ok")]
    return {"revision": sg.revision, "applied": len(ok),
            "rejected": len(bad), "results": results}


@router.post("/api/settings/reset/{category}")
async def settings_reset(category: str) -> Dict[str, Any]:
    return await _h()._settings().reset_category(category)


@router.get("/api/runtime/status")
def runtime_status(request: Request) -> Dict[str, Any]:
    """运行时健康总览: 任务、限流器、队列、数据库。"""
    _h()._require_admin(request)
    sup = _h()._sup()
    st = _h()._store()
    from .. import live_browser
    return {
        "supervisor": sup.status(),
        "settings": _h()._settings().snapshot(),
        "http": (_h()._state.get("http") or _h().get_http()).stats(),
        "memory": live_browser.stats(),
        "store": {"path": st.path, "disk_bytes": st.disk_bytes(),
                  "counts": st.table_counts(), "stats": st.stats,
                  "last_error": st.last_error},
    }


@router.get("/api/runtime/queue")
def runtime_queue(request: Request) -> Dict[str, Any]:
    _h()._require_admin(request)
    return _h()._sup().queue.snapshot()


@router.get("/api/runtime/limiters")
def runtime_limiters(request: Request) -> Dict[str, Any]:
    _h()._require_admin(request)
    return _h()._sup().limiters.snapshot()


@router.get("/api/events")
def events(topic: Optional[str] = None, room_id: Optional[str] = None,
           limit: int = 100,
           account_id: Optional[str] = None) -> Dict[str, Any]:
    """事件总线审计日志 (插件事件等)。"""
    limit = max(1, min(int(limit), 2000))
    where, args = [], []
    if topic:
        # P2-7: topic 是前缀匹配语义 —— 只转义用户输入部分, 保留尾部
        # 通配 ``%``; 配 ESCAPE '\\' 让输入里的 %/_ 按字面匹配。
        where.append("topic LIKE ? ESCAPE '\\'")
        args.append(_h()._escape_like(topic) + "%")
    if room_id:
        where.append("room_id = ?")
        args.append(room_id)
    if account_id is not None:
        where.append("account_id = ?")
        args.append(str(account_id))
    sql = ("SELECT id,ts,topic,room_id,payload,source,account_id "
           "FROM event_log")
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY id DESC LIMIT ?"
    args.append(limit)
    rows = _h()._store().query(sql, args)
    for r in rows:
        try:
            r["payload"] = json.loads(r["payload"])
        except Exception:
            pass
    return {"count": len(rows), "events": rows}


@router.get("/api/events/coverage")
def events_coverage(room_id: Optional[str] = None,
                    minutes: int = 30,
                    account_id: Optional[str] = None) -> Dict[str, Any]:
    """最近 N 分钟事件覆盖：哪些 topic 真的在下发、各多少条。

    用于回答「直播 Like/Member/Social 到底有没有数据」—— 不猜，看库。
    """
    mins = max(1, min(int(minutes), 1440))
    since = time.time() - mins * 60
    where = "ts >= ?"
    args: List[Any] = [since]
    if room_id:
        where += " AND room_id = ?"
        args.append(room_id)
    if account_id is not None:
        where += " AND account_id = ?"
        args.append(str(account_id))
    rows = _h()._store().query(
        "SELECT topic, COUNT(*) n, MAX(ts) last_ts FROM event_log "
        "WHERE " + where + " GROUP BY topic ORDER BY n DESC", tuple(args))
    return {"minutes": mins, "topics": [
        {"topic": r["topic"], "count": r["n"], "last_ts": r["last_ts"]}
        for r in rows], "count": len(rows)}

