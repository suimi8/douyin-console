"""直播间采集管理、定时调度与维护循环路由（从 console.api 抽出）。"""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException, Request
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
    "AddRoomIn",
    "collector_status",
    "collector_rooms",
    "collector_add",
    "collector_del",
    "DefaultRoomsIn",
    "collector_default_rooms",
    "collector_set_default_rooms",
    "collector_healthcheck",
    "_follow_feed_once",
    "collector_start_feed",
    "collector_stop_all",
    "collector_purge_offline",
    "ScheduleIn",
    "_schedule_path",
    "_schedule_cfg",
    "_sched_runtime",
    "_schedule_state",
    "schedule_status",
    "schedule_set",
    "schedule_run_now",
    "_maintenance_loop",
    "_schedule_loop",
]

class AddRoomIn(BaseModel):
    room_id: str
    lottery_id: Optional[str] = None
    anchor_id: Optional[str] = None
    sec_anchor_id: Optional[str] = None
    account_id: Optional[str] = None


@router.get("/api/collector/status")
def collector_status(account_id: Optional[str] = None) -> Dict[str, Any]:
    try:
        a = _h()._account_or_409(account_id)
    except HTTPException:
        return {"bound": False, "active_rooms": 0, "rooms": []}
    m = _h().get_manager(a.account_id)
    return {"account_id": a.account_id, "bound": bool(m and m.client),
            **(m.status() if m else {})}


@router.get("/api/collector/rooms")
def collector_rooms(account_id: Optional[str] = None) -> Dict[str, Any]:
    a = _h()._account_or_409(account_id)
    m = _h().get_manager(a.account_id)
    return (m.status() if m else {"account_id": a.account_id,
                                  "rooms": [], "active_rooms": 0})


@router.post("/api/collector/rooms")
async def collector_add(body: AddRoomIn,
                        account_id: Optional[str] = None) -> Dict[str, Any]:
    m = _h()._mgr(body.account_id or account_id)
    return await m.add_room(body.room_id, body.lottery_id, body.anchor_id,
                            body.sec_anchor_id)


@router.delete("/api/collector/rooms/{room_id}")
async def collector_del(room_id: str,
                        account_id: Optional[str] = None) -> Dict[str, Any]:
    m = _h()._mgr(account_id)
    return await m.remove_room(room_id)


# ---------------- 默认监控房间 + 自检 ----------------

class DefaultRoomsIn(BaseModel):
    # 兼容三种字段名: 前端统一用 room_ids, 旧脚本可能用 rooms/default_rooms。
    room_ids: Optional[List[str]] = None
    rooms: Optional[List[str]] = None
    default_rooms: Optional[List[str]] = None
    account_id: Optional[str] = None


@router.get("/api/collector/default_rooms")
def collector_default_rooms(account_id: Optional[str] = None) -> Dict[str, Any]:
    a = _h()._account_or_409(account_id)
    ids = _h()._default_rooms_ids(a.account_id)
    m = _h().get_manager(a.account_id)
    return {"ok": True, "account_id": a.account_id,
            "room_ids": ids, "count": len(ids),
            "active_rooms": (m.status()["active_rooms"] if m else 0)}


@router.put("/api/collector/default_rooms")
async def collector_set_default_rooms(body: DefaultRoomsIn,
                                      account_id: Optional[str] = None
                                      ) -> Dict[str, Any]:
    raw = body.room_ids
    if raw is None:
        raw = body.rooms
    if raw is None:
        raw = body.default_rooms
    a = _h()._account_or_409(body.account_id or account_id)
    ids = _h().normalize_room_ids(raw or [])
    sg = _h()._settings()
    r = await sg.set(_h()._default_rooms_key(a.account_id), ids, by="api")
    if not r.get("ok"):
        raise HTTPException(status_code=400, detail=r.get("error") or "保存失败")
    m = _h().get_manager(a.account_id)
    if not m or not m.client:
        return {"ok": True, "account_id": a.account_id, "room_ids": ids,
                "applied": False,
                "note": "采集器未绑定账号, 已保存配置, 下次启动生效"}
    res = await m.apply_default_rooms(ids, remove_missing=True)
    return {"ok": True, "account_id": a.account_id, **res}


@router.post("/api/collector/healthcheck")
async def collector_healthcheck(account_id: Optional[str] = None) -> Dict[str, Any]:
    """对每个在采房间做一次轻量 room_info 请求, 返回状态/标题/延迟。"""
    m = _h()._mgr(account_id)
    return await m.healthcheck()


async def _follow_feed_once(limit: int = 0,
                            account_id: Optional[str] = None) -> Dict[str, Any]:
    """拉取「关注」里正在播的房间并挂到采集器（API 与定时任务共用）。"""
    m = _h()._mgr(account_id)
    w, _c, _a = await _h()._wa(m.account_id)
    r = await w.follow_feed()
    rooms = ((r.get("data") or {}).get("data") or [])
    ids = [(it.get("room") or {}).get("id_str") for it in rooms]
    ids = [x for x in ids if x]
    if limit:
        ids = ids[:limit]
    ok, errs = 0, []
    for rid in ids:
        res = await m.add_room(rid)
        if res.get("ok"):
            ok += 1
        else:
            errs.append({"room_id": rid, "error": res.get("error")})
    return {"account_id": m.account_id, "candidates": len(ids),
            "added": ok, "errors": errs,
            "active_rooms": m.status()["active_rooms"]}


@router.post("/api/collector/start_feed")
async def collector_start_feed(limit: int = 0,
                               account_id: Optional[str] = None) -> Dict[str, Any]:
    """一键开始: 拉取开播列表并全部挂载。"""
    return await _follow_feed_once(limit, account_id)


@router.post("/api/collector/stop_all")
async def collector_stop_all(request: Request,
                             account_id: Optional[str] = None,
                             all_accounts: bool = False) -> Dict[str, Any]:
    # SEC-11: 全局停止所有采集器需管理员权限；单账号需租户归属校验
    if all_accounts:
        _h()._require_admin(request)
        out = []
        total = 0
        for m in _h().all_managers():
            n = await m.stop_all()
            total += n
            out.append({"account_id": m.account_id, "stopped": n})
        return {"stopped": total, "accounts": out}
    m = _h()._mgr(account_id)
    _h()._verify_account_owner(m.account_id, request)
    return {"account_id": m.account_id, "stopped": await m.stop_all()}


@router.post("/api/collector/purge_offline")
async def collector_purge_offline(account_id: Optional[str] = None) -> Dict[str, Any]:
    """清理已下播/连续离线的房间（避免 0 值样本污染列表与趋势）。"""
    m = _h()._mgr(account_id)
    n = await m.purge_offline()
    return {"account_id": m.account_id, "removed": n,
            "active_rooms": m.status()["active_rooms"]}


class ScheduleIn(BaseModel):
    follow_enabled: Optional[bool] = None
    follow_interval_min: Optional[int] = None
    follow_limit: Optional[int] = None
    account_id: Optional[str] = None


def _schedule_path(account_id: str, field: str) -> str:
    return "%s.%s" % (_h()._acct_setting_path("schedule", account_id), field)


def _schedule_cfg(account_id: str) -> Dict[str, Any]:
    sg = _h()._settings()

    def _get(field: str, default: Any) -> Any:
        value = sg.get(_schedule_path(account_id, field))
        if value is None:
            value = sg.get("schedule.%s" % field)
        return default if value is None else value

    return {
        "follow_enabled": bool(_get("follow_enabled", False)),
        "follow_interval_min": int(_get("follow_interval_min", 30) or 30),
        "follow_limit": int(_get("follow_limit", 0) or 0),
    }


def _sched_runtime(account_id: str) -> Dict[str, Any]:
    rt = _h()._state.setdefault("schedule_runtime", {})
    return rt.setdefault(account_id, {})


def _schedule_state(account_id: Optional[str] = None) -> Dict[str, Any]:
    a = _h()._account_or_409(account_id)
    m = _h().get_manager(a.account_id)
    ai = _h()._state.get("ai_scheduler")
    cfg = _schedule_cfg(a.account_id)
    rt = _sched_runtime(a.account_id)
    return {
        "account_id": a.account_id,
        **cfg,
        "last_run": rt.get("last_run"),
        "last_result": rt.get("last_result"),
        "last_error": rt.get("last_error"),
        "collector": m.status() if m else None,
        "ai": ai.status() if ai is not None else None,
    }


@router.get("/api/schedule")
def schedule_status(account_id: Optional[str] = None) -> Dict[str, Any]:
    return _schedule_state(account_id)


@router.patch("/api/schedule")
async def schedule_set(b: ScheduleIn,
                       account_id: Optional[str] = None) -> Dict[str, Any]:
    a = _h()._account_or_409(b.account_id or account_id)
    sg = _h()._settings()
    mapping = {
        "follow_enabled": b.follow_enabled,
        "follow_interval_min": b.follow_interval_min,
        "follow_limit": b.follow_limit,
    }
    changed = []
    for field, val in mapping.items():
        if val is None:
            continue
        if field.endswith("_min"):
            val = max(5, min(240, int(val)))
        if field.endswith("_limit"):
            val = max(0, min(50, int(val)))
        path = _schedule_path(a.account_id, field)
        r = await sg.set(path, val, by="api")
        if not r.get("ok"):
            raise HTTPException(status_code=400, detail=r.get("error") or "设置失败")
        changed.append(path)
    return {"ok": True, "changed": changed, **_schedule_state(a.account_id)}


@router.post("/api/schedule/run_now")
async def schedule_run_now(account_id: Optional[str] = None) -> Dict[str, Any]:
    a = _h()._account_or_409(account_id)
    cfg = _schedule_cfg(a.account_id)
    owner_id = str(getattr(a, "owner_id", "") or "")
    try:
        res = await _follow_feed_once(cfg["follow_limit"], a.account_id)
    except Exception as exc:                              # noqa: BLE001
        _notify(
            owner_id,
            "error",
            "parse_collect",
            "定时采集立即执行失败",
            "账号 %s 执行异常：%s: %s" % (a.account_id, type(exc).__name__, str(exc)[:120]),
            payload={"account_id": a.account_id, "error": str(exc)[:200]},
            dedup_key="sched_run_err:%s" % a.account_id,
        )
        raise
    rt = _sched_runtime(a.account_id)
    rt["last_run"] = time.time()
    rt["last_result"] = {"ts": time.time(), **res}
    rt["last_error"] = None
    errs = res.get("errors") or []
    _notify(
        owner_id,
        "warn" if errs else "success",
        "parse_collect",
        "定时采集执行完成（含异常）" if errs else "定时采集执行完成",
        "账号 %s 候选 %d 个，成功挂载 %d 个，异常 %d 个" % (
            a.account_id, int(res.get("candidates") or 0),
            int(res.get("added") or 0), len(errs)),
        payload={"account_id": a.account_id, "candidates": res.get("candidates"),
                 "added": res.get("added"), "errors_count": len(errs)},
    )
    return {"ok": True, **res}


async def _maintenance_loop() -> None:
    """周期性数据治理: 聚合 + 清理。

    之前 store.rollup_room_1m() 与 store.prune() **都没有调用点** ——
    意味着: (1) room_1m 聚合表永远是空的 (死表); (2) room_samples /
    danmaku / gift_events / event_log 无限增长 (实测库已 63MB 且在涨)。

    ⚠ **顺序不能反**: 必须先 rollup 把 room_samples 聚合进 room_1m,
    再 prune 删原始行。反了的话聚合的数据源已经被删, 历史趋势就断了。

    保留策略 (沿用 store.prune 的既定语义, 见其 docstring):
      * 原始采样数据 (room_samples / danmaku / gift_events / aweme_stats): 30 天
      * 事件日志 (event_log): 90 天 (raw_days * 3)
      * 聚合数据 (room_1m): 365 天
    """
    # 启动后先等一会儿, 让采集器把数据写进来再聚合
    await asyncio.sleep(120)
    last_rollup = 0.0
    last_prune = 0.0
    while True:
        try:
            now = time.time()
            st = _h()._store()
            # rollup: 每 10 分钟一次
            if now - last_rollup >= 600:
                last_rollup = now
                try:
                    n = st.rollup_room_1m()
                    if n:
                        logging.getLogger(__name__).info(
                            "[maint] room_1m 聚合 %d 行", n)
                except Exception as exc:
                    logging.getLogger(__name__).warning(
                        "[maint] rollup 失败: %s: %s",
                        type(exc).__name__, exc)
            # prune: 每天一次
            if now - last_prune >= 86400:
                last_prune = now
                try:
                    out = st.prune(raw_days=30)
                    logging.getLogger(__name__).info(
                        "[maint] 清理完成: %s",
                        {k: v for k, v in out.items() if v})
                except Exception as exc:
                    logging.getLogger(__name__).warning(
                        "[maint] prune 失败: %s: %s",
                        type(exc).__name__, exc)
        except Exception as exc:                          # noqa: BLE001
            logging.getLogger(__name__).warning(
                "[maint] 维护循环异常: %s: %s", type(exc).__name__, exc)
        await asyncio.sleep(60)


async def _schedule_loop() -> None:
    """定时追更：每个启用账号按各自的间隔追「关注」在播房间。"""
    while True:
        await asyncio.sleep(20)
        for acct in _h().store().list():
            if not acct.enabled:
                continue
            try:
                cfg = _schedule_cfg(acct.account_id)
                if not cfg["follow_enabled"]:
                    continue
                interval = max(5, min(240, cfg["follow_interval_min"])) * 60
                rt = _sched_runtime(acct.account_id)
                last = float(rt.get("last_run", 0) or 0)
                if time.time() - last < interval:
                    continue
                rt["last_run"] = time.time()
                res = await _follow_feed_once(cfg["follow_limit"],
                                              acct.account_id)
                rt["last_result"] = {"ts": time.time(), **res}
                rt["last_error"] = None
                await _h()._store().log_event("schedule.follow", res,
                                         source="schedule")
                errs = res.get("errors") or []
                _notify(
                    str(getattr(acct, "owner_id", "") or ""),
                    "warn" if errs else "success",
                    "parse_collect",
                    "定时采集任务完成（含异常）" if errs else "定时采集任务完成",
                    "账号 %s 候选 %d 个，成功挂载 %d 个，异常 %d 个" % (
                        acct.account_id, int(res.get("candidates") or 0),
                        int(res.get("added") or 0), len(errs)),
                    payload={"account_id": acct.account_id, "candidates": res.get("candidates"),
                             "added": res.get("added"), "errors_count": len(errs)},
                    dedup_key="sched_loop_ok:%s:%d" % (acct.account_id, int(time.time() // 60)),
                )
            except Exception as e:                          # noqa: BLE001
                _sched_runtime(acct.account_id)["last_error"] = \
                    "%s: %s" % (type(e).__name__, e)
                _notify(
                    str(getattr(acct, "owner_id", "") or ""),
                    "error",
                    "parse_collect",
                    "定时采集任务执行失败",
                    "账号 %s 定时采集异常：%s: %s" % (acct.account_id, type(e).__name__, str(e)[:120]),
                    payload={"account_id": acct.account_id, "error": str(e)[:200]},
                    dedup_key="sched_loop_err:%s" % acct.account_id,
                )

