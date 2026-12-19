"""LIVE 域路由（从 console.api 抽出）。"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from typing import Annotated, Any, Dict, List, Optional, Union

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, BeforeValidator

from ..boolq import bool_parser

router = APIRouter()
logger = logging.getLogger("console.api")


def _h():
    """运行期取宿主模块：测试 monkeypatch apimod 的全局名必须生效。"""
    from .. import api as _api
    return _api


__all__ = [
    # ---- 模型 (随路由独占, 一并搬出) ----
    "LiveResolveIn",
    "RankCastIn",
    "LotteryJoinIn",
    "SpeakerAnalyzeIn",
    "RecordStartIn",
    "RecordStopIn",
    "RecordDeleteIn",
    "RecordCleanupIn",
    "RecordMergeIn",
    "FollowImportIn",
    "LibraryAddIn",
    "LibraryUpdateIn",
    "LibraryRemoveIn",
    "LibraryStartIn",
    "LibraryImportIn",
    "FollowAddIn",
    "FollowUpdateIn",
    "FollowRemoveIn",
    "AutoDmCfgIn",
    "AutoDmDryRunIn",
    "LotteryEvaluateIn",
    # ---- 路由 ----
    "live_resolve_room",
    "live_follow_feed",
    "live_room_info",
    "live_user_status",
    "live_setting",
    "live_gift_catalog",
    "live_paygrade_seats",
    "live_interaction_info",
    "live_audience_rank",
    "live_rank_cast_start",
    "live_rank_cast_status",
    "live_rank_cast_stop",
    "live_lottery",
    "live_lottery_auto",
    "live_lottery_join",
    "live_lottery_info",
    "live_wish_list",
    "live_dress_list",
    "live_share_info",
    "live_thumb_start",
    "live_thumb_stop",
    "live_thumb_status",
    "live_thumb_frames",
    "live_speakers",
    "live_speakers_analyze",
    "live_cart",
    "live_product",
    "live_cart_analytics",
    "live_cart_export",
    "live_record_status",
    "live_record_start",
    "live_record_stop",
    "live_record_files",
    "live_record_file",
    "live_record_delete",
    "live_record_cleanup",
    "live_record_sessions",
    "live_record_merge",
    "live_follow_list",
    "live_follow_add",
    "live_follow_remove",
    "live_follow_update",
    "live_follow_check",
    "live_follow_import",
    "live_follow_history",
    "live_library",
    "live_library_add",
    "live_library_update",
    "live_library_remove",
    "live_library_import",
    "live_library_start",
    "live_play_url",
    "live_chat",
    "live_chat_stream",
    "le_live_moderators",
    "le_live_gifts",
    "le_auto_dm_get",
    "le_auto_dm_put",
    "le_auto_dm_dry_run",
    "le_lottery_log",
    "le_lottery_evaluate",
    "le_engine_status",
    "le_lottery_auto_put",
    "live_chat_send",
]


class LiveResolveIn(BaseModel):
    url: str = ""
    account_id: Optional[str] = None


@router.post("/api/live/resolve_room")
async def live_resolve_room(b: LiveResolveIn) -> Dict[str, Any]:
    """把 live.douyin.com/<web_rid> 分享链接解析成真实 room_id。

    直播间监控的 URL 输入框收到的是 web_rid（10~12 位），不是 webcast
    接口需要的 19 位 room_id；直接拿 web_rid 请求会显示“未开播”。
    """
    from ..live_resolve import resolve_any_live_input
    raw = (b.url or "").strip()
    if not raw:
        raise HTTPException(status_code=400, detail="需要直播间 URL 或 web_rid")
    res = await resolve_any_live_input(raw, b.account_id)
    if not res.get("ok"):
        raise HTTPException(status_code=400, detail=res.get("error") or "无法从输入中识别直播间")
    return res


@router.get("/api/live/follow_feed")
def live_follow_feed(account_id: Optional[str] = None) -> Dict[str, Any]:
    """关注开播列表 (实测 1.2 MB / 21 个房间)。"""
    r = _h()._live_call(_h().livemod.follow_feed, account_id)
    rooms = ((r.get("data") or {}).get("data") or [])
    r["room_count"] = len(rooms)
    r["rooms_slim"] = [_h()._slim_room(it.get("room") or {}) for it in rooms[:50]]
    r.pop("data", None)
    return r


@router.get("/api/live/room_info")
def live_room_info(room_id: str, account_id: Optional[str] = None) -> Dict[str, Any]:
    """直播间完整信息 (实测 71 KB / 161 字段)。

    ``room_slim.like_count`` 会额外用 ``/webcast/room/enter/`` 补真实累计点赞
    (原接口恒为 0), 见 :func:`_merge_like_count`。
    """
    r = _h()._live_call(_h().livemod.room_info, account_id, room_id)
    d = r.get("data") or {}
    if d:
        r["room_slim"] = _h()._slim_room(d)
        r["top_level_field_count"] = len(d)
        _h()._merge_like_count(room_id, r["room_slim"], account_id)
    r.pop("data", None)
    return r


@router.get("/api/live/user_status")
def live_user_status(user_id: str, account_id: Optional[str] = None) -> Dict[str, Any]:
    """开播状态检测 (实测 sc=0, 返回 user_live 明细)。"""
    r = _h()._live_call(_h().livemod.user_live_status, account_id, user_id)
    r.pop("data", None)
    return r


@router.get("/api/live/setting")
def live_setting(account_id: Optional[str] = None) -> Dict[str, Any]:
    r = _h()._live_call(_h().livemod.live_setting, account_id)
    d = r.get("data")
    r["config_key_count"] = len(d) if isinstance(d, dict) else 0
    r["config_sample"] = (dict(list(d.items())[:20]) if isinstance(d, dict) else None)
    r.pop("data", None)
    return r


@router.get("/api/live/gift_catalog")
def live_gift_catalog(room_id: str = "",
                     account_id: Optional[str] = None) -> Dict[str, Any]:
    """礼物全量目录 (实测 3.6 MB / 1221 个礼物 / 14 个分组)。

    关键字段: diamond_count(音币) / trigger_words(触发口令) / combo(连击)。
    """
    r = _h()._live_call(_h().livemod.gift_catalog, account_id, room_id)
    if r.get("gifts"):
        r["gifts"] = r["gifts"][:2000]
    return r


@router.get("/api/live/paygrade_seats")
def live_paygrade_seats(room_id: str, seats_type: str = "2",
                        account_id: Optional[str] = None) -> Dict[str, Any]:
    """付费贡献榜席位 (实测 21 KB)。"""
    return _h()._live_call(_h().livemod.paygrade_seats, account_id, room_id, seats_type)


@router.get("/api/live/interaction_info")
def live_interaction_info(room_id: str, scene: str = "10",
                          account_id: Optional[str] = None) -> Dict[str, Any]:
    """直播间互动配置 (实测 5.5 KB)。"""
    return _h()._live_call(_h().livemod.interaction_info, account_id, room_id, scene)


@router.get("/api/live/audience_rank")
def live_audience_rank(room_id: str, anchor_id: str,
                       sec_anchor_id: Optional[str] = None,
                       rank_type: str = "30",
                       account_id: Optional[str] = None) -> Dict[str, Any]:
    """在线观众榜 / 贡献榜 (实测 1.4 MB, 200 个用户)。"""
    r = _h()._live_call(_h().livemod.audience_ranklist, account_id,
                        room_id, anchor_id, sec_anchor_id, rank_type)
    if r.get("users"):
        r["users"] = r["users"][:200]
    return r


class RankCastIn(BaseModel):
    """人气榜播报入参：``anchor_id`` 缺省时由 room_info 反查。"""
    room_id: str = ""
    anchor_id: Optional[str] = None
    account_id: Optional[str] = None
    limit: int = 10
    speak: bool = True
    trigger: str = "manual"
    #: 排练模式：不拉真实榜单，用占位数据验证全屏层与回切（状态里带 demo=true）。
    demo: bool = False


@router.post("/api/live_rank/cast/start")
def live_rank_cast_start(payload: RankCastIn) -> Dict[str, Any]:
    """拉本场人气榜 TopN → 大肥鱼播报 → 全屏榜单层（播完自动回切）。"""
    room_id = str(payload.room_id or "").strip()
    if payload.demo:
        rows = _h().live_rank_cast.normalize_rows(_h()._RANK_DEMO_USERS,
                                                  max(1, min(50, int(payload.limit))))
        st = _h().live_rank_cast.get_service().start(
            rows, speak=payload.speak, trigger=payload.trigger or "demo")
        return {"ok": True, "count": len(rows), "demo": True, **st}
    if not room_id:
        raise HTTPException(status_code=400, detail="room_id 不能为空")
    anchor = str(payload.anchor_id or "").strip()
    if not anchor:
        guard = _h()._room_guard_uids(room_id, payload.account_id)
        anchor = str(guard.get("anchor_id") or "")
    if not anchor:
        raise HTTPException(status_code=409, detail="缺少 anchor_id：等房间信息加载后再试")
    r = _h()._live_call(_h().livemod.audience_ranklist, payload.account_id,
                        room_id, anchor, None, "30")
    rows = _h().live_rank_cast.normalize_rows(r.get("users") or [],
                                              max(1, min(50, int(payload.limit))))
    if not rows:
        return {"ok": False, "error": "榜单为空",
                "verdict": r.get("verdict") or "",
                **_h().live_rank_cast.get_service().status()}
    st = _h().live_rank_cast.get_service().start(
        rows, speak=payload.speak, trigger=payload.trigger)
    return {"ok": True, "count": len(rows), "masked": bool(r.get("masked")), **st}


@router.get("/api/live_rank/cast/status")
def live_rank_cast_status() -> Dict[str, Any]:
    """榜单层状态：``active`` 为假即表示已回切到大肥鱼画面。"""
    return _h().live_rank_cast.get_service().status()


@router.post("/api/live_rank/cast/stop")
def live_rank_cast_stop() -> Dict[str, Any]:
    return _h().live_rank_cast.get_service().stop()


@router.get("/api/live/lottery")
def live_lottery(room_id: str, lottery_id: str, anchor_id: str,
                 account_id: Optional[str] = None) -> Dict[str, Any]:
    """福袋信息 + 当前账号参与资格 (实测 2767 B)。

    lottery.count_down / candidate_num / status 为福袋核心字段;
    my_rights.user_condition.has_command 指示是否已发过福袋口令。
    """
    r = _h()._live_call(_h().livemod.lottery_rights, account_id,
                        room_id, lottery_id, anchor_id)
    return r


@router.get("/api/live/lottery/auto")
async def live_lottery_auto(room_id: str,
                            account_id: Optional[str] = None) -> Dict[str, Any]:
    """福袋自动发现: 采集器已捕获的 lottery_id (经 LuckyBoxMessage 推送) + 资格。"""
    room = str(room_id)
    a = _h()._account_or_409(account_id)
    m = _h().get_manager(a.account_id)
    found: Optional[Dict[str, Any]] = None
    try:
        for st in (m.status() if m else {}).get("rooms", []):
            if str(st.get("room_id")) != room:
                continue
            lid = st.get("lottery_id")
            if lid:
                found = st
                break
    except Exception:                                       # noqa: BLE001
        found = None
    if not found:
        return {"lottery_id": None,
                "note": "该房间暂未捕获到福袋推送 (需采集器运行且房间出现 LuckyBoxMessage, "
                        "或手动填入 lottery_id)"}
    try:
        c, ac = _h().client_for(a.account_id)
    except RuntimeError as e:
        raise HTTPException(status_code=409, detail=str(e))
    r = await asyncio.to_thread(
        _h().livemod.lottery_rights, c, ac, room, str(found.get("lottery_id")),
        str(found.get("anchor_id") or ""))
    return {"lottery_id": found.get("lottery_id"),
            "anchor_id": found.get("anchor_id"), **r}


class LotteryJoinIn(BaseModel):
    room_id: str
    lottery_id: str
    anchor_id: str
    confirm: Annotated[bool, BeforeValidator(
        bool_parser("confirm", False))] = False  # 必须 True 才发 record_room
    account_id: Optional[str] = None


@router.post("/api/live/lottery/join")
async def live_lottery_join(b: LotteryJoinIn) -> Dict[str, Any]:
    """参与福袋。

    confirm=false 时只做资格预检 (check_user_right, 不产生参与行为);
    confirm=true 时真正调用 record_room。无论结果如何都原样上报,
    成功与否由服务端 status_code 判定, 前端不得把 2xx 当成功。
    """
    try:
        c, a = _h().client_for(b.account_id)
    except RuntimeError as e:
        raise HTTPException(status_code=409, detail=str(e))
    if not b.confirm:
        r = await asyncio.to_thread(
            _h().livemod.lottery_rights, c, a, b.room_id, b.lottery_id, b.anchor_id)
        return {"phase": "precheck", "account": a.account_id, **r}
    out = await asyncio.to_thread(
        _h().livemod.lottery_record, c, a, b.room_id, b.lottery_id, b.anchor_id)
    out["account"] = a.account_id
    out["phase"] = "join"
    try:
        await _h()._store().log_event(
            "live.lottery_join",
            {"room_id": b.room_id, "lottery_id": b.lottery_id,
             "ok": out.get("ok"), "method": out.get("method"),
             "status_code": out.get("status_code") or out.get("post_status_code"),
             "account": a.account_id})
    except Exception:                                       # noqa: BLE001
        pass
    return out


@router.get("/api/live/lottery/info")
def live_lottery_info(room_id: str, lottery_id: str = "",
                      anchor_id: str = "",
                      account_id: Optional[str] = None) -> Dict[str, Any]:
    """福袋详情 (PROBE_RESULT 7.1 端点确认; melon 同族, 原样上报)。"""
    room = str(room_id)
    aid = anchor_id.strip()
    lid = lottery_id.strip()
    if not lid or not aid:
        m = _h().get_manager(_h()._account_or_409(account_id).account_id)
        try:
            for st in (m.status() if m else {}).get("rooms", []):
                if str(st.get("room_id")) != room:
                    continue
                lid = lid or str(st.get("lottery_id") or "")
                aid = aid or str(st.get("anchor_id") or "")
        except Exception:                                   # noqa: BLE001
            pass
    if not lid or not aid:
        raise HTTPException(
            status_code=400,
            detail="缺少 lottery_id/anchor_id, 且采集器未捕获到该房间的福袋推送")
    r = _h()._live_call(
        lambda c, a: _h().livemod.lottery_info(c, a, room, lid, aid), account_id)
    r["lottery_id"] = lid
    r["anchor_id"] = aid
    return r


@router.get("/api/live/wish/list")
def live_wish_list(room_id: str, anchor_id: str = "",
                   account_id: Optional[str] = None) -> Dict[str, Any]:
    """心愿单 (端点确认, 字段未实证 —— data 原样透传, 不做字段挑拣)。"""
    room = str(room_id)
    aid = anchor_id.strip()
    if not aid:
        row = _h()._store().query_one(
            "SELECT anchor_id FROM room_samples WHERE room_id=? "
            "AND anchor_id IS NOT NULL AND anchor_id!='' "
            "ORDER BY ts DESC LIMIT 1", (room,))
        aid = str((row or {}).get("anchor_id") or "")
    r = _h()._live_call(
        lambda c, a: _h().livemod.wish_list(c, a, room, aid or None), account_id)
    r["data_note"] = ("抓包仅确认端点存活; data 为服务端原样下发, 字段未实证")
    return r


@router.get("/api/live/dress_list")
def live_dress_list(account_id: Optional[str] = None) -> Dict[str, Any]:
    r = _h()._live_call(_h().livemod.dress_list, account_id)
    data = r.get("data")
    r["has_data"] = bool(data) and r.get("status_code") == 0
    r.pop("data", None)
    return r


@router.get("/api/live/share_info")
def live_share_info(room_id: str, account_id: Optional[str] = None) -> Dict[str, Any]:
    """直播间分享信息 ``{share_url, share_text, qr_url, source, ok, verdict}``。

    实测 (2026-10-19): room_info 的 ``share_url`` / ``anchor_share_text`` /
    ``user_share_text`` / ``owner.share_qrcode_uri`` **全是空串**;
    ``/webcast/room/share/`` 恒回 ``status_code=10011 Request params error``。
    所以 ``share_url`` 由 ``owner.web_rid`` 推导
    (``https://live.douyin.com/<web_rid>``, source=derived:owner.web_rid),
    ``share_text`` / ``qr_url`` 只回服务端真实下发的值 (拿不到就是空串,
    不拼文案)。
    """
    return _h()._live_call(_h().livemod.share_info, account_id, room_id)


@router.post("/api/live/thumb/{room_id}/start")
async def live_thumb_start(room_id: str,
                           account_id: Optional[str] = None) -> Dict[str, Any]:
    """起缩略窗像素流 (CDP screencast -> live_event_bus kind=thumb)。"""
    try:
        from .. import live_thumb as lt
    except Exception as e:                                  # noqa: BLE001
        raise HTTPException(status_code=502, detail="live_thumb: %s" % e)
    info = await _h()._thumb_room(account_id, room_id)
    a = _h()._account_or_409(account_id)
    acct = a
    feed = lt.get_feed(a.account_id, room_id)
    if feed is None:
        feed = lt.ThumbFeed(acct, room_id, info["web_rid"])
        lt.put_feed(a.account_id, room_id, feed)

    bus = None
    m = _h().get_manager(a.account_id)
    if m is not None:
        bus = getattr(m, "live_bus", None)
    if bus is None:
        await feed.stop()
        raise HTTPException(status_code=502, detail="live_bus 不可用 (采集器未初始化)")

    async def on_frame(b64: str) -> None:
        bus.publish(a.account_id, str(room_id),
                    {"kind": "thumb", "room_id": str(room_id),
                     "b64": b64, "ts": time.time()})

    st = await feed.start(on_frame)
    return {"ok": True, "account": a.account_id, **st}


@router.post("/api/live/thumb/{room_id}/stop")
async def live_thumb_stop(room_id: str,
                          account_id: Optional[str] = None) -> Dict[str, Any]:
    try:
        from .. import live_thumb as lt
    except Exception as e:                                  # noqa: BLE001
        raise HTTPException(status_code=502, detail="live_thumb: %s" % e)
    a = _h()._account_or_409(account_id)
    feed = lt.get_feed(a.account_id, room_id)
    if feed is None:
        return {"ok": True, "note": "no feed", "status": None}
    st = await feed.stop()
    lt.remove_feed(a.account_id, room_id)
    return {"ok": True, "account": a.account_id, "status": st}


@router.get("/api/live/thumb/{room_id}/status")
def live_thumb_status(room_id: str,
                      account_id: Optional[str] = None) -> Dict[str, Any]:
    try:
        from .. import live_thumb as lt
    except Exception as e:                                  # noqa: BLE001
        raise HTTPException(status_code=502, detail="live_thumb: %s" % e)
    a = _h()._account_or_409(account_id)
    feed = lt.get_feed(a.account_id, room_id)
    return {"account": a.account_id, "status": feed.status() if feed else None}


@router.get("/api/live/thumb/{room_id}/frames")
async def live_thumb_frames(room_id: str, seconds: float = 120.0,
                            account_id: Optional[str] = None):
    """缩略窗帧 SSE: 订阅 live_event_bus, 只转发 kind=thumb (JPEG base64)。"""
    a = _h()._account_or_409(account_id)
    m = _h().get_manager(a.account_id)
    bus = getattr(m, "live_bus", None) if m is not None else None
    if bus is None:
        raise HTTPException(status_code=502, detail="live_bus 不可用")

    async def gen():
        deadline = time.time() + max(10.0, min(float(seconds or 120), 1800.0))
        q = bus.subscribe(a.account_id, str(room_id), kinds={"thumb"})
        try:
            while time.time() < deadline:
                try:
                    ev = await asyncio.wait_for(q.get(), timeout=5.0)
                except asyncio.TimeoutError:
                    # 缩略图与 WS 弹幕的发布者生命周期相互独立。
                    yield ": keepalive\n\n"
                    continue
                yield "event: thumb\ndata: %s\n\n" % json.dumps(
                    {"b64": ev.get("b64"), "ts": ev.get("ts")},
                    ensure_ascii=False)
        finally:
            bus.unsubscribe(a.account_id, str(room_id), q)

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache",
                                      "X-Accel-Buffering": "no"})


@router.get("/api/live/speakers")
def live_speakers(room_id: str, minutes: int = 30, limit: int = 20,
                  offset: int = 0,
                  account_id: Optional[str] = None) -> Dict[str, Any]:
    """直播间高频发言榜 (只算真实发言, 排除福袋口令)。

    数据来自采集器落库的 ``danmaku``; 若要"持续监控", 请确认房间在采集器
    里运行。``minutes`` 是滑动窗口, 前端每 15 秒刷新一次即可。
    """
    mins = max(1, min(int(minutes or 30), 1440))
    lim = max(1, min(int(limit or 20), 5000))
    off = max(0, min(int(offset or 0), 100000))
    since = time.time() - mins * 60
    where = "room_id=? AND ts>=?"
    args: List[Any] = [str(room_id), since]
    if account_id is not None:
        where += " AND account_id=?"
        args.append(str(account_id))
    dm_where = (where + " AND COALESCE(user_id,'')<>'' "
                "AND user_id NOT GLOB '*[^0-9]*' AND user_id<>'111111'")
    counts = _h()._store().query_one(
        "SELECT COUNT(*) total, "
        "SUM(CASE WHEN COALESCE(is_lottery,0)=0 THEN 1 ELSE 0 END) speech, "
        "SUM(CASE WHEN COALESCE(is_lottery,0)=1 THEN 1 ELSE 0 END) lottery, "
        "COUNT(DISTINCT CASE WHEN COALESCE(is_lottery,0)=0 "
        "  THEN NULLIF(user_id,'') END) speakers "
        "FROM danmaku WHERE " + dm_where, tuple(args)) or {}
    latest = _h()._store().query_one(
        "SELECT anchor_id, anchor_name, online_user_count, ts "
        "FROM room_samples WHERE " + where +
        " ORDER BY ts DESC LIMIT 1", tuple(args)) or {}
    speakers = _h()._an().top_speakers(room_id, minutes=mins, limit=lim,
                                       account_id=account_id, offset=off)
    return {
        "ok": True,
        "room_id": str(room_id),
        "account_id": account_id,
        "minutes": mins,
        "window_since": since,
        "total_messages": int(counts.get("total") or 0),
        "speech_messages": int(counts.get("speech") or 0),
        "lottery_excluded": int(counts.get("lottery") or 0),
        "unique_speakers": int(counts.get("speakers") or 0),
        "online_user_count": latest.get("online_user_count"),
        "anchor_id": str(latest.get("anchor_id") or ""),
        "anchor_name": latest.get("anchor_name") or "",
        "last_sample_ts": latest.get("ts"),
        "speakers": speakers,
        "note": ("只统计采集器已落库的弹幕; 福袋口令已排除。"
                 "首次使用先让采集器跑满一个统计窗口。"),
    }


class SpeakerAnalyzeIn(BaseModel):
    room_id: str
    account_id: Optional[str] = None
    minutes: int = 30
    limit: int = 20
    prompt: Optional[str] = None


@router.post("/api/live/speakers/analyze")
async def live_speakers_analyze(b: SpeakerAnalyzeIn) -> Dict[str, Any]:
    """调用已配置的 LLM 分析高频发言用户, 给出互动/引流建议。

    未配置模型时返回 503 (LLMCallError), 前端应引导用户去设置页配置;
    不会用规则冒充 AI。分析结果默认不落库, 避免每次刷新产生垃圾报告。
    """
    rid = str(b.room_id or "").strip()
    if not rid:
        raise HTTPException(status_code=400, detail="room_id 不能为空")
    mins = max(1, min(int(b.minutes or 30), 1440))
    lim = max(5, min(int(b.limit or 20), 50))
    prompt = (b.prompt or "").strip() or (
        "请分析本直播间最近 %d 分钟发言最多的前 %d 名用户。\n"
        "输出: 1) 整体互动氛围; 2) 每位高价值用户的一句话画像/兴趣点; "
        "3) 适合的开场白和私信切入角度; 4) 不建议私信的用户类型。\n"
        "只依据数据中出现的昵称、发言内容和频次, 不要编造消费/身份信息。"
        % (mins, lim))
    try:
        res = await _h()._analyzer().run_custom(
            prompt=prompt, scope="live", room_id=rid,
            account_id=b.account_id or None, minutes=mins,
            persist=False, title="直播间高频发言用户分析")
    except _h().LLMCallError as e:
        raise HTTPException(status_code=503, detail=e.to_dict())
    except Exception as e:                                  # noqa: BLE001
        raise HTTPException(status_code=500,
                            detail=("%s: %s" % (type(e).__name__, e))[:300])
    return {
        "ok": True,
        "room_id": rid,
        "account_id": b.account_id,
        "minutes": mins,
        "text": res.get("text") or res.get("rendered") or "",
        "summary": res.get("summary"),
        "model": res.get("model"),
        "provider": res.get("provider"),
        "elapsed_ms": res.get("elapsed_ms"),
        "injection_flags": res.get("injection_flags") or [],
        "context_bytes": res.get("context_bytes"),
        "note": "分析结果仅供参考; 真实私信需先确认会话可达与发送闸门。",
    }


@router.get("/api/live/cart")
def live_cart(room_id: str, offset: int = 0, limit: int = 20,
              author_id: Optional[str] = None,
              include_price: bool = True,
              account_id: Optional[str] = None) -> Dict[str, Any]:
    """小黄车商品列表 (实测 101 个商品 / 每页 20)。

    端点 ``POST live.douyin.com/live/promotions/page/`` (从官方 JS 读出)。
    ``author_id`` 省略时用 room_info 的 ``owner_user_id`` 自动补全。
    ``include_price=True`` 时并用 SEO 商品卡补公开价 (参考价), 失败不报错。
    """
    return _h()._live_call(_h().livemod.cart_list, account_id, room_id,
                           author_id, offset, limit, include_price)


@router.get("/api/live/product")
def live_product(room_id: str, product_id: str,
                 promotion_id: Optional[str] = None,
                 sample: bool = False,
                 account_id: Optional[str] = None) -> Dict[str, Any]:
    """直播间商品详情 (官方 Web BFF 专有通道: 48 张高清图 + 商品属性表，真实数据)。"""
    room_id = str(room_id or "").strip()
    product_id = str(product_id or "").strip()
    if not product_id or product_id.startswith("36800") or str(room_id).startswith("sample"):
        return {
            "ok": False,
            "error": "已停用模拟演示数据，仅支持查询真实商品规格与图册",
            "product_id": product_id,
        }
    try:
        c, a = _h().client_for(account_id)
        res = _h().livemod.product_detail(c, a, room_id, product_id, promotion_id)
        if not res.get("ok"):
            return {
                "ok": False,
                "error": res.get("error") or res.get("verdict") or "官方未返回该商品扩展图文或规格属性",
                "room_id": room_id,
                "product_id": product_id,
                "promotion_id": promotion_id,
            }
        res["channel"] = "official_bff_web"
        res["channel_name"] = "官方云端专有通道"
        return {"account": a.account_id, **res}
    except Exception as e:
        return {
            "ok": False,
            "error": f"获取商品详情异常: {e}",
            "room_id": room_id,
            "product_id": product_id,
            "promotion_id": promotion_id,
        }


@router.get("/api/live/cart/analytics")
async def live_cart_analytics(room_id: str,
                              author_id: Optional[str] = None,
                              max_products: int = 300,
                              sample: bool = False,
                              account_id: Optional[str] = None) -> Dict[str, Any]:
    """小黄车全量商品 (200+ 链接) 深度分析与销量排行榜 (真实数据，零模拟)。"""
    from .. import live_cart_ranker as lcr
    clean_rid = str(room_id or "").strip()
    if not clean_rid or clean_rid.startswith("sample") or clean_rid == "demo":
        return {
            "ok": False,
            "error": "已停用模拟演示数据，请输入真实带货直播间链接/ID，或从关注主播列表中选取",
            "room_id": clean_rid,
            "products": [],
            "total_products": 0,
        }

    # 自动解析 URL 或 10~12 位 web_rid 到 19 位真实 room_id
    resolve_error = ""
    if "douyin.com" in clean_rid or (clean_rid.isdigit() and len(clean_rid) < 15):
        try:
            from ..live_resolve import resolve_web_rid, parse_live_url
            parsed = parse_live_url(clean_rid)
            # anchor_id 是小黄车接口的必需参数, 链接里带了就直接用,
            # 省掉一次 room_info 往返 (room_info 对未开播房间不返回 owner)。
            if parsed.get("anchor_id") and not author_id:
                author_id = str(parsed["anchor_id"])
            if parsed.get("room_id"):
                clean_rid = parsed["room_id"]
            elif parsed.get("web_rid"):
                wr_res = await resolve_web_rid(parsed["web_rid"], account_id)
                if wr_res.get("ok") and wr_res.get("room_id"):
                    clean_rid = str(wr_res["room_id"])
                else:
                    resolve_error = str(wr_res.get("error") or "无法解析 web_rid 对应的直播间")
            else:
                resolve_error = ("链接里没有 room_id / web_rid, "
                                 "请粘贴完整的 live.douyin.com/<数字> 分享链接")
        except Exception as exc:  # noqa: BLE001
            resolve_error = "直播间链接解析失败: %s" % exc

    # 解析后仍不是纯数字 room_id 时, 用 anchor_id 兜底查开播状态:
    #   · 在播 -> live status 直接下发真实 room_id, 继续抓;
    #   · 未播 -> 明确告诉用户"未开播", 而不是含糊的"拿不到 owner_user_id"。
    anchor_offline = False
    if (not clean_rid.isdigit() or len(clean_rid) < 15) and author_id:
        try:
            c, a = _h().client_for(account_id)
            st = _h().livemod.user_live_status(c, a, str(author_id))
            data = st.get("data")
            groups = data if isinstance(data, list) else [data]
            for grp in groups:
                if not isinstance(grp, dict):
                    continue
                rows = grp.get("user_live") or []
                if not isinstance(rows, list):
                    continue
                for row in rows:
                    if not isinstance(row, dict):
                        continue
                    rid = str(row.get("room_id") or row.get("room_id_str")
                              or row.get("id_str") or "")
                    if rid.isdigit() and len(rid) >= 15:
                        clean_rid = rid
                        resolve_error = ""
                        break
                if clean_rid.isdigit() and len(clean_rid) >= 15:
                    break
            if not (clean_rid.isdigit() and len(clean_rid) >= 15):
                # user_live 为空 = 该主播当前没有直播间在播
                anchor_offline = True
        except Exception:  # noqa: BLE001
            pass

    # 仍不是纯数字 room_id 就不要再往下打接口了 ——
    # 把整条 URL 当 room_id 传下去必然取不到主播, 且错误信息误导。
    if not clean_rid.isdigit() or len(clean_rid) < 15:
        detail = resolve_error or ""
        if anchor_offline:
            message = "该主播当前未开播（抖音直播间接口无数据），开播后重新抓取即可"
            if detail and "解析到 room_id" not in detail:
                message += "（%s）" % detail
        else:
            message = detail or "无法从输入中提取到有效的直播间 Room ID"
            if author_id:
                message += "；请确认链接完整，或该主播当前正在直播"
        return {
            "ok": False,
            "error": message,
            "detail": detail,
            "room_id": clean_rid,
            "web_rid": parsed.get("web_rid") if isinstance(locals().get("parsed"), dict) else "",
            "anchor_id": str(author_id or ""),
            "anchor_offline": anchor_offline,
            "products": [],
            "total_products": 0,
        }

    try:
        def _fetch_cart() -> Dict[str, Any]:
            c, a = _h().client_for(account_id)
            return lcr.fetch_all_cart_products(
                c, a, clean_rid, author_id=author_id, max_products=max_products
            )

        return await asyncio.to_thread(_fetch_cart)
    except Exception as exc:
        return {
            "ok": False,
            "error": f"抓取直播间小黄车失败: {exc}",
            "room_id": clean_rid,
            "products": [],
            "total_products": 0,
        }


@router.get("/api/live/cart/export")
def live_cart_export(room_id: str,
                     author_id: Optional[str] = None,
                     max_products: int = 300,
                     sample: bool = False,
                     account_id: Optional[str] = None):
    """一键导出小黄车全量 200+ 商品销量排行 CSV 报表 (真实数据导出)。"""
    from .. import live_cart_ranker as lcr
    from fastapi.responses import Response
    clean_rid = str(room_id or "").strip()
    if not clean_rid or clean_rid.startswith("sample") or clean_rid == "demo":
        raise HTTPException(status_code=400, detail="已停用模拟演练数据，仅支持导出真实直播间数据")
    c, a = _h().client_for(account_id)
    data = lcr.fetch_all_cart_products(c, a, clean_rid, author_id=author_id, max_products=max_products)
    if not data.get("ok"):
        raise HTTPException(status_code=400, detail=data.get("error") or "获取直播间小黄车数据失败，无法导出")
    products = data.get("products") or []
    csv_content = lcr.generate_cart_csv_content(products)
    # P3-19 (2026-11-06): room_id 未经清洗直接拼进 filename —— 恶意
    # room_id 携带 ``"` `` 等字符可闭合 Content-Disposition 的引号注入
    # 响应头。只保留 word 字符与 "-", 其余替换为 "_"。
    safe_rid = re.sub(r"[^\w-]", "_", str(clean_rid))[:64]
    filename = f"live_cart_rank_{safe_rid}_{int(time.time())}.csv"
    return Response(
        content=csv_content.encode("utf-8"),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Access-Control-Expose-Headers": "Content-Disposition",
        },
    )


class RecordStartIn(BaseModel):
    room_ids: Optional[List[str]] = None
    account_id: Optional[str] = None


class RecordStopIn(BaseModel):
    room_ids: Optional[List[str]] = None
    account_id: Optional[str] = None


@router.get("/api/live/record/status")
def live_record_status(account_id: Optional[str] = None) -> Dict[str, Any]:
    """录像状态: 配置、磁盘余量、每路进程与最近错误。"""
    return _h()._recorder().status(account_id)


@router.post("/api/live/record/start")
async def live_record_start(b: RecordStartIn) -> Dict[str, Any]:
    """手动开始录制。必须显式指定 room_ids。"""
    _h()._require_feature("live_record")
    rec = _h()._recorder()
    ids = [str(x).strip() for x in (b.room_ids or []) if str(x).strip()]
    if not ids:
        raise HTTPException(
            status_code=400,
            detail="必须显式指定 room_ids: 录像只能手动启动，不再支持自动批量策略")
    return await rec.start_rooms(ids, b.account_id, source="manual")


@router.post("/api/live/record/stop")
async def live_record_stop(b: RecordStopIn) -> Dict[str, Any]:
    """停止录制。不传 room_ids = 停止全部。"""
    rec = _h()._recorder()
    ids = [str(x) for x in b.room_ids] if b.room_ids else None
    return await rec.stop_rooms(ids, b.account_id, reason="manual")


@router.get("/api/live/record/files")
def live_record_files(limit: int = 500) -> Dict[str, Any]:
    """录像文件清单 (相对路径)，按修改时间倒序。"""
    return _h()._recorder().list_files(limit)


@router.get("/api/live/record/file")
def live_record_file(path: str = ""):
    """播放/下载单个录像文件；<video> 不能带自定义头，token 走查询参数。"""
    rec = _h()._recorder()
    target = rec.resolve_file(path)
    if target is None:
        raise HTTPException(status_code=404, detail="录像文件不存在")
    # MED-01: 强制按解析后的规范相对路径校验顶层目录归属，阻止跨租户下载
    try:
        rel_norm = str(target.relative_to(rec.out_root().resolve())).replace("\\", "/")
    except ValueError:
        raise HTTPException(status_code=404, detail="录像文件不存在")
    if not rec._path_allowed(rec._rel_top(rel_norm)):
        raise HTTPException(status_code=403, detail="无权访问其他租户的录像文件")
    return FileResponse(str(target), media_type="video/mp4")


class RecordDeleteIn(BaseModel):
    paths: List[str] = []


class RecordCleanupIn(BaseModel):
    paths: List[str] = []
    anchor: Optional[str] = None
    account_id: Optional[str] = None
    before: Optional[float] = None      # Unix 秒；删 mtime < before
    after: Optional[float] = None       # Unix 秒；删 mtime >= after


class RecordMergeIn(BaseModel):
    paths: List[str] = []
    anchor: Optional[str] = None
    room_id: Optional[str] = None
    account_id: Optional[str] = None
    delete_parts: bool = False
    all: bool = True                    # 不指定 paths 时合并所有可识别场次


class FollowImportIn(BaseModel):
    account_id: Optional[str] = None
    source: str = "monitored"           # monitored | rank | follow_feed
    limit: int = 50
    auto_record: bool = True


class LibraryAddIn(BaseModel):
    account_id: Optional[str] = None
    anchor_id: Optional[str] = None
    room_id: Optional[str] = None
    url: Optional[str] = None
    web_rid: Optional[str] = None
    nickname: Optional[str] = None
    enabled: bool = True
    # 默认不自动开录：加入录像库只是"允许录像"，起录必须手动点开始。
    auto_start: bool = False


class LibraryUpdateIn(BaseModel):
    account_id: Optional[str] = None
    anchor_id: str
    enabled: Optional[bool] = None
    nickname: Optional[str] = None


class LibraryRemoveIn(BaseModel):
    account_id: Optional[str] = None
    anchor_id: str


class LibraryStartIn(BaseModel):
    account_id: Optional[str] = None
    anchor_id: Optional[str] = None
    anchor_ids: List[str] = []          # 批量: 指定的多个主播
    all: bool = False                   # True = 录像库里所有在播主播
    stop: bool = False                  # True = 停止录制


class LibraryImportIn(BaseModel):
    account_id: Optional[str] = None
    source: str = "followed"            # followed | rank | monitored
    limit: int = 50


class FollowAddIn(BaseModel):
    account_id: Optional[str] = None
    anchor_id: Optional[str] = None
    room_id: Optional[str] = None
    url: Optional[str] = None
    web_rid: Optional[str] = None
    nickname: Optional[str] = None
    avatar: Optional[str] = None
    auto_record: bool = True


class FollowUpdateIn(BaseModel):
    account_id: Optional[str] = None
    anchor_id: str
    auto_record: Optional[bool] = None
    enabled: Optional[bool] = None
    nickname: Optional[str] = None


class FollowRemoveIn(BaseModel):
    account_id: Optional[str] = None
    anchor_id: str


@router.post("/api/live/record/delete")
def live_record_delete(b: RecordDeleteIn) -> Dict[str, Any]:
    """永久删除录像文件；正在写入的文件会拒绝。"""
    return _h()._recorder().delete_files(b.paths)


@router.post("/api/live/record/cleanup")
def live_record_cleanup(b: RecordCleanupIn) -> Dict[str, Any]:
    """批量清理：显式路径 / 按主播清空 / 按日期区间。"""
    rec = _h()._recorder()
    account = rec.account_dir_name(b.account_id) if b.account_id else None
    return rec.cleanup_files(paths=b.paths, anchor=b.anchor,
                             account=account, before=b.before, after=b.after)


@router.get("/api/live/record/sessions")
def live_record_sessions(anchor: Optional[str] = None,
                         room_id: Optional[str] = None,
                         account_id: Optional[str] = None) -> Dict[str, Any]:
    """可合并的连续分段场次（一键成片候选）。"""
    rec = _h()._recorder()
    account = rec.account_dir_name(account_id) if account_id else None
    sessions = rec.group_sessions(anchor=anchor, account=account,
                                  room_id=room_id)
    return {"ok": True, "sessions": sessions}


@router.post("/api/live/record/merge")
async def live_record_merge(b: RecordMergeIn) -> Dict[str, Any]:
    """一键成片：把 10 分钟分段拼成完整场次 MP4（-c copy，不转码）。"""
    rec = _h()._recorder()
    if b.paths:
        return await rec.merge_session(b.paths, b.delete_parts)
    account = rec.account_dir_name(b.account_id) if b.account_id else None
    groups = rec.group_sessions(anchor=b.anchor, account=account,
                                room_id=b.room_id)
    if not groups:
        raise HTTPException(status_code=400,
                            detail="没有可合并的连续分段（至少 2 段）")
    if not b.all:
        groups = groups[:1]
    results = []
    for group in groups:
        item = await rec.merge_session(group["paths"], b.delete_parts)
        item["anchor"] = group.get("anchor")
        item["room_id"] = group.get("room_id")
        results.append(item)
    return {"ok": all(r.get("ok") for r in results),
            "merged": sum(1 for r in results if r.get("ok")),
            "results": results}


@router.get("/api/live/follow/list")
def live_follow_list(account_id: Optional[str] = None) -> Dict[str, Any]:
    a = _h()._account_or_409(account_id)
    rows = _h()._store().list_followed(a.account_id)
    return {"ok": True, "account_id": a.account_id, "items": rows}


@router.post("/api/live/follow/add")
async def live_follow_add(b: FollowAddIn) -> Dict[str, Any]:
    """关注主播：支持主播 uid、room_id、live.douyin.com 分享链接。"""
    a = _h()._account_or_409(b.account_id)
    aid = a.account_id
    anchor = str(b.anchor_id or "").strip()
    nickname = str(b.nickname or "").strip()
    avatar = str(b.avatar or "").strip()
    web_rid = str(b.web_rid or "").strip()
    room_id = str(b.room_id or "").strip()
    if not anchor:
        raw_input = str(b.url or "").strip()
        from ..live_resolve import parse_live_url
        parsed = parse_live_url(raw_input or web_rid)
        if not room_id:
            room_id = parsed.get("room_id") or ""
        if not web_rid:
            web_rid = parsed.get("web_rid") or ""
        # 分享链接里常直接带 anchor_id= 参数（关注页/直播分享），
        # 有它就不必再启动浏览器解析 web_rid，速度更快也不受风控影响。
        if not anchor:
            anchor = parsed.get("anchor_id") or ""
        if not room_id and (b.url or web_rid):
            from ..live_resolve import resolve_web_rid
            wr = web_rid
            if not wr:
                raise HTTPException(status_code=400,
                                    detail="无法从输入中识别直播间链接")
            rr = await resolve_web_rid(wr, aid)
            if not rr.get("ok") or not rr.get("room_id"):
                raise HTTPException(status_code=400,
                                    detail=rr.get("error") or "直播间解析失败")
            room_id = str(rr.get("room_id") or "")
        if not anchor and not room_id:
            raise HTTPException(status_code=400,
                                detail="需要主播 uid，或直播间链接/room_id")
        if room_id:
            try:
                client, acct = _h().client_for(aid)
                try:
                    info = await asyncio.to_thread(
                        _h().livemod.room_info, client, acct, room_id)
                finally:
                    try:
                        client.close()
                    except Exception:                # noqa: BLE001
                        pass
            except Exception as exc:                 # noqa: BLE001
                # 链接里已带 anchor_id 时，room_info 失败不阻断关注。
                if not anchor:
                    raise HTTPException(status_code=502,
                                        detail="room_info: %s: %s"
                                               % (type(exc).__name__, exc))
                info = {}
            data = (info or {}).get("data") or {}
            owner = data.get("owner") or {}
            anchor = str(owner.get("id_str") or owner.get("id") or anchor)
            nickname = str(owner.get("nickname") or nickname)
            avatar = str(((owner.get("avatar_thumb") or {}).get("url_list")
                          or [""])[0] or avatar)
            web_rid = str(owner.get("web_rid") or web_rid)
    if not anchor:
        raise HTTPException(status_code=400, detail="无法识别主播 uid")
    _h()._store().upsert_followed(aid, anchor, nickname, avatar, web_rid,
                                  _h()._as_bool_or_400(b.auto_record, "auto_record", True))
    # 联动：若该主播已在录像库，补全昵称/房间号，避免两处信息不一致。
    lib = _h()._store().get_library(aid, anchor)
    if lib:
        fields: Dict[str, Any] = {}
        if nickname:
            fields["nickname"] = nickname
        if web_rid:
            fields["web_rid"] = web_rid
        if room_id:
            fields["room_id"] = room_id
        if fields:
            _h()._store().update_library(aid, anchor, **fields)
    check = None
    fol = _h()._state.get("follow")
    if fol is not None:
        try:
            check = await fol.check_anchor(aid, anchor)
        except Exception as exc:                     # noqa: BLE001
            check = {"ok": False, "error": "%s: %s"
                     % (type(exc).__name__, exc)}
    return {"ok": True, "account_id": aid, "anchor_id": anchor,
            "check": check, "item": _h()._store().get_followed(aid, anchor)}


@router.post("/api/live/follow/remove")
def live_follow_remove(b: FollowRemoveIn) -> Dict[str, Any]:
    a = _h()._account_or_409(b.account_id)
    n = _h()._store().delete_followed(a.account_id, b.anchor_id)
    return {"ok": bool(n), "removed": n}


@router.patch("/api/live/follow/update")
def live_follow_update(b: FollowUpdateIn) -> Dict[str, Any]:
    a = _h()._account_or_409(b.account_id)
    fields: Dict[str, Any] = {}
    if b.auto_record is not None:
        fields["auto_record"] = 1 if b.auto_record else 0
    if b.enabled is not None:
        fields["enabled"] = 1 if b.enabled else 0
    if b.nickname is not None:
        fields["nickname"] = b.nickname
    if fields:
        _h()._store().update_followed(a.account_id, b.anchor_id, **fields)
    return {"ok": True, "item": _h()._store().get_followed(a.account_id,
                                                           b.anchor_id)}


@router.post("/api/live/follow/check")
async def live_follow_check(account_id: Optional[str] = None) -> Dict[str, Any]:
    fol = _h()._state.get("follow")
    if fol is None:
        raise HTTPException(status_code=503, detail="关注管理器未初始化")
    return await fol.check_all(account_id)


@router.post("/api/live/follow/import")
async def live_follow_import(b: FollowImportIn) -> Dict[str, Any]:
    """从监控房间 / 人气榜 / 抖音关注列表批量导入关注主播。"""
    a = _h()._account_or_409(b.account_id)
    fol = _h()._state.get("follow")
    if fol is None:
        raise HTTPException(status_code=503, detail="关注管理器未初始化")
    source = str(b.source or "monitored")
    if source not in ("monitored", "rank", "follow_feed"):
        raise HTTPException(status_code=400, detail="source 仅支持 monitored / rank / follow_feed")
    return await fol.import_anchors(a.account_id, source=source,
                                    limit=b.limit, auto_record=b.auto_record)


@router.get("/api/live/follow/history")
def live_follow_history(account_id: Optional[str] = None,
                        anchor_id: Optional[str] = None,
                        limit: int = 100) -> Dict[str, Any]:
    """关注主播的开播历史时间线（开播/下播时间与时长）。"""
    a = _h()._account_or_409(account_id)
    rows = _h()._store().list_live_sessions(a.account_id, anchor_id, limit)
    return {"ok": True, "account_id": a.account_id, "items": rows}


@router.get("/api/live/library")
def live_library(account_id: Optional[str] = None) -> Dict[str, Any]:
    a = _h()._account_or_409(account_id)
    return {"ok": True, "account_id": a.account_id,
            "items": _h()._recorder().library_view(a.account_id)}


@router.post("/api/live/library/add")
async def live_library_add(b: LibraryAddIn) -> Dict[str, Any]:
    from ..live_resolve import parse_live_url, resolve_web_rid
    a = _h()._account_or_409(b.account_id)
    aid = a.account_id
    anchor = str(b.anchor_id or "").strip()
    room_id = str(b.room_id or "").strip()
    web_rid = str(b.web_rid or "").strip()
    nickname = str(b.nickname or "").strip()
    raw = str(b.url or "").strip()
    parsed = parse_live_url(raw or web_rid)
    room_id = room_id or str(parsed.get("room_id") or "")
    web_rid = web_rid or str(parsed.get("web_rid") or "")
    anchor = anchor or str(parsed.get("anchor_id") or "")
    if not room_id and web_rid:
        rr = await resolve_web_rid(web_rid, aid)
        if rr.get("ok") and rr.get("room_id"):
            room_id = str(rr.get("room_id") or "")
        else:
            raise HTTPException(status_code=400,
                                detail=rr.get("error") or "直播间解析失败")
    # 裸数字歧义：19 位既可能是 room_id 也可能是主播 UID。先按 room_id
    # 解析，解析不到再回退成 UID（用户直接粘贴 UID 很常见）。
    if room_id and (not anchor or not nickname):
        try:
            client, acct = _h().client_for(aid)
            try:
                info = await asyncio.to_thread(
                    _h().livemod.room_info, client, acct, room_id)
            finally:
                try:
                    client.close()
                except Exception:                    # noqa: BLE001
                    pass
            owner = ((info or {}).get("data") or {}).get("owner") or {}
            got = str(owner.get("id_str") or owner.get("id") or "")
            if got:
                anchor = anchor or got
                nickname = nickname or str(owner.get("nickname") or "")
                web_rid = web_rid or str(owner.get("web_rid") or "")
            elif not anchor:
                anchor, room_id = room_id, ""
        except Exception:                            # noqa: BLE001
            if anchor:
                info = {}
            else:
                anchor, room_id = room_id, ""
    # 只有 UID / 没有房间时：查一次开播状态，在播就补上 room_id。
    if anchor and not room_id:
        _live, rid = await _h()._anchor_live_room(aid, anchor)
        if rid:
            room_id = rid
            if not nickname:
                try:
                    client, acct = _h().client_for(aid)
                    try:
                        info = await asyncio.to_thread(
                            _h().livemod.room_info, client, acct, room_id)
                    finally:
                        try:
                            client.close()
                        except Exception:            # noqa: BLE001
                            pass
                    owner = ((info or {}).get("data") or {}).get("owner") or {}
                    nickname = str(owner.get("nickname") or "")
                    web_rid = web_rid or str(owner.get("web_rid") or "")
                except Exception:                    # noqa: BLE001
                    pass
    if not anchor:
        raise HTTPException(status_code=400,
                            detail="无法识别主播 uid；请提供主播 UID、直播间链接或 room_id")
    _h()._store().upsert_library(aid, anchor, nickname, room_id, web_rid,
                                 _h()._as_bool_or_400(b.enabled, "enabled", True))
    # 联动：加入录像库的主播同时进入关注表，开播检测/监控/历史全部可用。
    _h()._link_anchor(aid, anchor, nickname, room_id, web_rid)
    # 加入采集监控，后续开播检测/自动补录都靠它。
    if room_id:
        try:
            from ..collector import get_manager
            manager = get_manager(aid)
            if manager is not None:
                await manager.add_room(room_id, anchor_id=anchor)
        except Exception:                            # noqa: BLE001
            pass
    # 加入录像库只授予"允许录像"资格，绝不自动开录。
    return {"ok": True, "item": _h()._store().get_library(aid, anchor),
            "start": None}


@router.patch("/api/live/library/update")
async def live_library_update(b: LibraryUpdateIn) -> Dict[str, Any]:
    a = _h()._account_or_409(b.account_id)
    fields: Dict[str, Any] = {}
    if b.enabled is not None:
        fields["enabled"] = 1 if b.enabled else 0
    if b.nickname is not None:
        fields["nickname"] = b.nickname
    if fields:
        _h()._store().update_library(a.account_id, b.anchor_id, **fields)
    if b.enabled is False:
        row = _h()._store().get_library(a.account_id, b.anchor_id)
        if row and row.get("room_id"):
            try:
                await _h()._recorder().stop_rooms([str(row["room_id"])],
                                                  a.account_id,
                                                  reason="library_disabled")
            except Exception:                        # noqa: BLE001
                pass
    return {"ok": True, "item": _h()._store().get_library(a.account_id,
                                                         b.anchor_id)}


@router.post("/api/live/library/remove")
async def live_library_remove(b: LibraryRemoveIn) -> Dict[str, Any]:
    a = _h()._account_or_409(b.account_id)
    row = _h()._store().get_library(a.account_id, b.anchor_id)
    n = _h()._store().delete_library(a.account_id, b.anchor_id)
    if row and row.get("room_id"):
        try:
            await _h()._recorder().stop_rooms([str(row["room_id"])],
                                              a.account_id,
                                              reason="library_removed")
        except Exception:                            # noqa: BLE001
            pass
    return {"ok": bool(n), "removed": n}


@router.post("/api/live/library/import")
async def live_library_import(b: LibraryImportIn) -> Dict[str, Any]:
    """从「关注主播 / 人气榜 / 监控房间」一键加入录像库。"""
    a = _h()._account_or_409(b.account_id)
    aid = a.account_id
    source = str(b.source or "followed")
    cap = max(1, min(int(b.limit or 50), 200))
    items: List[Dict[str, Any]] = []
    if source == "rank":
        try:
            from ..live_rank import get_hub
            hub = get_hub()
            await hub.ensure_started()
            data = hub.top(0, cap)
        except Exception as exc:                     # noqa: BLE001
            raise HTTPException(status_code=502,
                                detail="人气榜不可用: %s" % exc)
        for row in (data.get("rooms") or []):
            items.append({"anchor_id": row.get("anchor_id"),
                          "nickname": row.get("anchor_name"),
                          "room_id": row.get("room_id"),
                          "web_rid": row.get("web_rid")})
    elif source == "monitored":
        for rid, info in _h()._recorder()._monitored().items():
            if str(info.get("account_id") or "") != aid:
                continue
            items.append({"anchor_id": info.get("anchor_id"),
                          "room_id": str(rid)})
    else:
        for row in _h()._store().list_followed(aid):
            items.append({"anchor_id": row.get("anchor_id"),
                          "nickname": row.get("nickname"),
                          "room_id": row.get("room_id"),
                          "web_rid": row.get("web_rid")})
    imported: List[Dict[str, Any]] = []
    skipped = 0
    for item in items[:cap]:
        anchor = str(item.get("anchor_id") or "")
        if not anchor or _h()._store().get_library(aid, anchor):
            skipped += 1
            continue
        nickname = str(item.get("nickname") or "")
        room_id = str(item.get("room_id") or "")
        web_rid = str(item.get("web_rid") or "")
        _h()._store().upsert_library(aid, anchor, nickname, room_id, web_rid, True)
        _h()._link_anchor(aid, anchor, nickname, room_id, web_rid)
        imported.append({"anchor_id": anchor, "nickname": nickname,
                         "room_id": room_id})
    return {"ok": True, "source": source, "imported": len(imported),
            "skipped": skipped, "items": imported}


@router.post("/api/live/library/start")
async def live_library_start(b: LibraryStartIn) -> Dict[str, Any]:
    """手动开始/停止录像库录制。

    * ``all=true``：处理录像库里所有启用的主播（在播的逐个开录）。
    * ``anchor_id``：只处理指定主播。
    * ``stop=true``：停止对应录像。
    """
    if not b.stop:
        _h()._require_feature("live_record")
    a = _h()._account_or_409(b.account_id)
    rec = _h()._recorder()
    if b.stop:
        if b.all:
            res = await rec.stop_rooms(None, a.account_id, reason="manual")
            return {"ok": True, "stopped": res.get("stopped", 0),
                    "running": rec._running_count()}
        anchors = set(b.anchor_ids or
                      ([b.anchor_id] if b.anchor_id else []))
        if not anchors:
            raise HTTPException(status_code=400, detail="请指定要停止的主播")
        rows = [r for r in _h()._store().list_library(a.account_id)
                if str(r.get("anchor_id") or "") in anchors]
        room_ids = {str(r.get("room_id") or "") for r in rows if r.get("room_id")}
        rids = [s.room_id for s in rec.sessions.values()
                if s.account_id == a.account_id and
                (str(s.anchor_id or "") in anchors or s.room_id in room_ids)]
        if not rids:
            return {"ok": True, "stopped": 0,
                    "running": rec._running_count()}
        res = await rec.stop_rooms(rids, a.account_id, reason="manual")
        return {"ok": True, "stopped": res.get("stopped", 0),
                "running": rec._running_count()}
    if b.all:
        rows = _h()._store().list_library(a.account_id)
    elif b.anchor_ids:
        wanted = set(b.anchor_ids)
        rows = [r for r in _h()._store().list_library(a.account_id)
                if str(r.get("anchor_id") or "") in wanted]
    else:
        rows = [_h()._store().get_library(a.account_id, str(b.anchor_id or ""))]
    rows = [r for r in rows if r and int(r.get("enabled") or 0)]
    if not rows:
        raise HTTPException(status_code=400, detail="录像库中没有可录制的条目")
    results = []
    for row in rows:
        anchor = str(row.get("anchor_id") or "")
        _live, rid = await _h()._anchor_live_room(a.account_id, anchor)
        if not rid:
            rid = str(row.get("room_id") or "")
        if not rid:
            results.append({"ok": False, "anchor_id": anchor,
                            "error": "主播当前未开播"})
            continue
        _h()._store().update_library(a.account_id, anchor, room_id=rid)
        try:
            res = await rec.start_rooms([rid], a.account_id,
                                        source="library")
        except Exception as exc:                     # noqa: BLE001
            results.append({"ok": False, "anchor_id": anchor,
                            "error": "%s: %s" % (type(exc).__name__, exc)})
            continue
        for item in (res.get("results") or []):
            item["anchor_id"] = anchor
        results.extend(res.get("results") or [])
    ok = any(r.get("ok") for r in results)
    return {"ok": ok, "results": results,
            "message": "" if ok else "录像库中没有正在直播的房间",
            "running": rec._running_count()}


@router.get("/api/live/play_url")
async def live_play_url(room_id: str, quality: Optional[str] = None,
                        account_id: Optional[str] = None,
                        force: bool = False) -> Dict[str, Any]:
    """播放器用的拉流地址 (FLV 优先, HLS 兜底)，60 秒缓存。"""
    rec = _h()._recorder()
    return await asyncio.to_thread(rec.resolve_stream, account_id,
                                   str(room_id), quality, force)


@router.get("/api/live/chat")
def live_chat(room_id: str, seconds: float = 15.0, with_gifts: bool = True,
              account_id: Optional[str] = None) -> Dict[str, Any]:
    """实时弹幕采集窗 (实测可用)。

    走 `/webcast/im/fetch/preview/` 增量长轮询 + protobuf 解码。
    同时返回派生指标: 发言频次(已排除福袋口令) 与高频发言用户。

    ``with_gifts`` 默认改为 **True**: 每条消息会被 :func:`_enrich_gift` 标注
    是否送礼(``is_gift`` / ``gift_name`` / ``diamond``)。礼物目录有 1 小时缓存,
    不会每次重拉。
    """
    _h()._require_feature("live_monitor")
    try:
        c, a = _h().client_for(account_id)
    except RuntimeError as e:
        raise HTTPException(status_code=409, detail=str(e))
    secs = max(5.0, min(seconds, 60.0))
    catalog = None
    if with_gifts:
        cat = _h()._gift_catalog_cached(room_id, account_id)
        if cat:
            catalog = cat
    try:
        r = _h().chatmod.collect(c, a, room_id, seconds=secs, interval=2.6,
                                 gift_catalog_data=catalog)
    except Exception as e:
        raise HTTPException(status_code=502, detail="%s: %s" % (type(e).__name__, e))
    r["account"] = a.account_id
    r["gift_catalog_loaded"] = bool(catalog)
    return r


@router.get("/api/live/chat_stream")
async def live_chat_stream(room_id: str, seconds: float = 15.0,
                           with_gifts: bool = True,
                           account_id: Optional[str] = None):
    """弹幕 SSE 流: 逐条推送, 供前端实时面板消费。

    ⚠ 2026-10-18 改为**订阅 LiveHub** (见 console/live_hub.py):
    之前每个 SSE 各自起一个 poller 按 2.6s 轮询 fetch/preview,
    9 个直播间 = 全局 3.46 QPS ≈ 208 请求/分, 直接把账号风控打爆
    (表现: room_info 「重试中」波轮)。现在全站只有一个 Hub 在轮
    (≤1 QPS), SSE 退化为订阅者, 多列再也不会互相把对方挤进限流。

    ⚠ 任务 4 (2026-10-20): 若采集器已为该房间建立 **WS 推送通道**
    (``collector._run_ws`` 的事件总线 ``LiveEventBus``), 订阅者直接
    从总线收事件 —— 抖音服务端推 proto 的延迟 <1s, 只有轮询的
    1/5~1/9。房间没有实时发布者(WS 未启用/未就绪/推送断开)时自动
    回退 LiveHub 轮询; 同一条流里 WS 中途断开也会热切到轮询。

    两路并存期间按 ``msg_id`` (缺省时 uid+content+ts) 去重,
    防止总线与轮询重复投递同一条弹幕。每条 ``chat`` 帧仍会被
    :func:`_enrich_gift` 标注是否送礼 (``is_gift`` / ``gift_name`` /
    ``diamond`` / ``gifts[]``), 并带 ``source`` (ws/poll) 供前端展示。
    """
    try:
        c, a = _h().client_for(account_id)
    except RuntimeError as e:
        raise HTTPException(status_code=409, detail=str(e))

    bus = None
    if _h()._state.get("manager") is not None:
        try:
            m = _h()._mgr(a.account_id)
            bus = getattr(m, "live_bus", None)
        except HTTPException:
            bus = None

    cat = _h()._gift_catalog_cached(room_id, account_id) if with_gifts else {}

    def dup_key(e: Dict[str, Any]) -> str:
        mid = str(e.get("msg_id") or "")
        if mid:
            return mid
        return "%s|%s|%s" % (e.get("user_id"), e.get("content"), e.get("ts"))

    async def gen():
        hub_obj = _h().LiveHub.for_account(a.account_id)
        try:
            limiter = await _h()._state["supervisor"].limiters.get(a.account_id)
        except Exception:
            limiter = None
        deadline = time.time() + max(5.0, min(seconds, 300.0))
        seen: Dict[str, float] = {}
        hub_q = bus_q = None
        try:
            if bus is not None:
                bus_q = bus.subscribe(a.account_id, room_id, kinds={
                    "ws_ready", "ws_off", "chat", "event", "error"})
            while time.time() < deadline:
                # 订阅不等于有弹幕发布者。无 WS 时立即走 Hub，保留总线订阅以便重连。
                ws_live = bus is not None and bus.has_publisher(a.account_id, room_id)
                if ws_live and hub_q is not None:
                    hub_obj.unsubscribe(room_id, hub_q)
                    hub_q = None
                if bus_q is not None and (ws_live or not bus_q.empty()):
                    q, src = bus_q, "bus"
                else:
                    if hub_q is None:
                        hub_obj.bind(c, a, limiter=limiter)
                        await hub_obj.ensure(room_id)
                        hub_q = hub_obj.subscribe(room_id)
                    q, src = hub_q, "poll"
                try:
                    got = await asyncio.wait_for(q.get(), timeout=2.0 if bus else 5.0)
                except asyncio.TimeoutError:
                    if bus is not None and bus.has_publisher(a.account_id, room_id) != ws_live:
                        continue
                    yield ": keepalive\n\n"
                    continue
                kind = got.get("kind")
                if kind in ("ws_ready", "ws_off"):
                    continue
                if kind == "error":
                    yield "event: error\ndata: %s\n\n" % json.dumps(
                        got, ensure_ascii=False)
                    continue
                if kind == "chat":
                    k = dup_key(got)
                    now = time.time()
                    if len(seen) > 4096:
                        seen = {}
                    if seen.get(k) and now - seen[k] < 600:
                        continue                      # 双源重复
                    seen[k] = now
                    got = _h()._enrich_gift(got, cat)
                    got.setdefault("source", "ws" if src == "bus" else "poll")
                if kind in ("chat", "event"):
                    yield "event: %s\ndata: %s\n\n" % (
                        kind, json.dumps(got, ensure_ascii=False))
            yield "event: done\ndata: {}\n\n"
        finally:
            if bus_q is not None and bus is not None:
                bus.unsubscribe(a.account_id, room_id, bus_q)
            if hub_q is not None:
                hub_obj.unsubscribe(room_id, hub_q)

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache",
                                      "X-Accel-Buffering": "no"})


class AutoDmCfgIn(BaseModel):
    enabled: Optional[bool] = None
    threshold: Optional[int] = None
    window_minutes: Optional[int] = None
    template: Optional[str] = None
    max_chars: Optional[int] = None
    max_per_hour: Optional[int] = None
    room_scope: Optional[Union[str, List[str]]] = None


class AutoDmDryRunIn(BaseModel):
    room_id: str = ""
    account_id: Optional[str] = None
    peer_uid: Optional[str] = None
    threshold: Optional[int] = None
    window_minutes: Optional[int] = None
    template: Optional[str] = None
    max_chars: Optional[int] = None


class LotteryEvaluateIn(BaseModel):
    room_id: str = ""
    lottery_id: str = ""
    account_id: Optional[str] = None
    anchor_id: Optional[str] = None
    perform: Annotated[bool, BeforeValidator(
        bool_parser("perform", False))] = False


@router.get("/api/live/moderators")
async def le_live_moderators(room_id: str, account_id: Optional[str] = None,
                             refresh: bool = False):
    """R7: 房间身份名单 (anchor/moderator), 数据源与推断口径见
    _le_refresh_moderators docstring。refresh=1 走一次实时 room_info。"""
    st = _h()._store()
    refreshed = None
    if refresh:
        wa = None
        item = next((x for x in _h()._le_managers_rooms()
                     if x["room_id"] == str(room_id)), None)
        if item is not None and (item["account_id"] or "") == \
                str(account_id or ""):
            wa = await _h()._le_wa(item["mgr"])
            account_id = account_id or item["account_id"]
        refreshed = await _h()._le_refresh_moderators(
            room_id, str(account_id or ""), wa=wa)
    rows = st.live_moderators_list(str(room_id), str(account_id or ""))
    for r in rows:
        r["inferred"] = bool(r.get("inferred"))
    return {"room_id": str(room_id), "account_id": account_id or "",
            "list": rows, "refresh": refreshed,
            "source_note": ("实测源 room_info(info_by_scene).admin_user_ids/"
                            "fans_group_admin_user_ids/owner_user_id; "
                            "WS 通道不解析房管消息, room_info 拿不到时仅"
                            "用 room_samples.anchor_id 推断主播 (inferred=1), "
                            "绝不臆造房管")}


@router.get("/api/live/gifts")
def le_live_gifts(room_id: str, minutes: int = 0,
                  account_id: Optional[str] = None,
                  users_limit: int = 50, recent_limit: int = 50):
    """R5: 本地贡献榜 (长程落库)。minutes=0 -> 自监控开始累计。"""
    st = _h()._store()
    aid = str(account_id or "")
    m = max(0, int(minutes or 0))
    return {
        "room_id": str(room_id), "minutes": m, "account_id": aid,
        "totals": st.live_gifts_totals(str(room_id), minutes=m, account_id=aid),
        "users": st.live_gifts_rank(str(room_id), minutes=m, account_id=aid,
                                    limit=max(1, min(200, int(users_limit or 50)))),
        "recent": st.live_gifts_recent(str(room_id), minutes=m, account_id=aid,
                                       limit=max(1, min(200, int(recent_limit or 50)))),
        "source_note": ("弹幕口令 x gift_catalog.trigger_word_map (与 "
                        "collector._persist_chat 同口径); collector 的 "
                        "gift_events 表无用户归因, 本榜来自 live_gifts 流水;"
                        " WS 通道不解析 WebcastGiftMessage (如实标注)"),
        "user_schema": ({"user_id", "nickname", "cnt", "qty_total",
                         "diamond_total", "first_ts", "last_ts", "gifts"})}


@router.get("/api/live/auto_dm")
def le_auto_dm_get(room_id: Optional[str] = None,
                   account_id: Optional[str] = None, limit: int = 100):
    """R1: 配置 + 决策审计。默认 enabled=False, 不做任何发送。"""
    st = _h()._store()
    return {
        "config": _h()._le_cfg_effective("autodm"),
        "logs": st.autodm_logs(room_id=room_id, account_id=account_id,
                               limit=max(1, min(500, int(limit or 100)))),
        "stats": st.autodm_stats(account_id=account_id),
        "note": ("decision IN ('sent','failed') 才算已打扰用户;"
                 " skipped/dry_run 不消耗配额")}


@router.put("/api/live/auto_dm")
async def le_auto_dm_put(body: AutoDmCfgIn):
    """R1 配置热更。只写 live.autodm.* (settings.set 对未知路径直接落库)。"""
    sg = _h()._settings()
    res = []
    checks = ((("threshold", body.threshold, 1, 200),
               ("window_minutes", body.window_minutes, 1, 1440),
               ("max_chars", body.max_chars, 50, 2000),
               ("max_per_hour", body.max_per_hour, 0, 100)))
    for name, val, lo, hi in checks:
        if val is None:
            continue
        if not (lo <= val <= hi):
            raise HTTPException(status_code=400,
                                detail="%s 需在 [%d, %d]" % (name, lo, hi))
    if body.template is not None and len(body.template) > 2000:
        raise HTTPException(status_code=400, detail="template 过长 (<=2000)")
    if body.room_scope is not None:
        scope = body.room_scope
        if not (isinstance(scope, str) and scope == "all"):
            raise HTTPException(
                status_code=400,
                detail="room_scope 仅支持 'all'（房间白名单未实现，列表输入同样拒绝）")
    for name, val, lo, hi in checks:
        if val is None:
            continue
        res.append(await sg.set("live.autodm.%s" % name, val, by="api"))
    for name in ("enabled", "template", "room_scope"):
        val = getattr(body, name)
        if val is None:
            continue
        res.append(await sg.set("live.autodm.%s" % name, val, by="api"))
    if any(not r.get("ok") for r in res):
        raise HTTPException(status_code=400,
                            detail="部分设置更新失败: %s" % json.dumps(
                                [r for r in res if not r.get("ok")],
                                ensure_ascii=False))
    return {"ok": True, "results": res, "config": _h()._le_cfg_effective("autodm")}


@router.post("/api/live/auto_dm/dry_run")
async def le_auto_dm_dry_run(body: AutoDmDryRunIn):
    """R1 dry-run: 跑真实决策链但【绝不发送】(不 import IMSender)。
    候选来自 danmaku 真实发言聚合; 决策一律记 decision='dry_run' 审计
    (skipped 原因也记录)。peer_uid 传目标时 = 强制单人自检 (绕过阈值,
    但 anchor/房管/去重仍生效)。"""
    st = _h()._store()
    room_id = str(body.room_id or "").strip()
    if not room_id:
        raise HTTPException(status_code=400, detail="room_id 不能为空")
    acct_id = str(body.account_id or "")
    item = next((x for x in _h()._le_managers_rooms()
                 if x["room_id"] == room_id), None)
    if item is not None and not acct_id:
        acct_id = str(item["account_id"] or "")
    acfg = _h()._le_cfg("autodm")
    if body.threshold is not None:
        if not (1 <= body.threshold <= 200):
            raise HTTPException(status_code=400, detail="threshold 越界")
        acfg["threshold"] = body.threshold
    if body.window_minutes is not None:
        if not (1 <= body.window_minutes <= 1440):
            raise HTTPException(status_code=400, detail="window_minutes 越界")
        acfg["window_minutes"] = body.window_minutes
    if body.template is not None:
        if len(body.template) > 2000:
            raise HTTPException(status_code=400, detail="template 过长")
        acfg["template"] = body.template
    if body.max_chars is not None:
        if not (50 <= body.max_chars <= 2000):
            raise HTTPException(status_code=400, detail="max_chars 越界")
        acfg["max_chars"] = body.max_chars
    threshold = max(1, int(acfg.get("threshold") or 3))
    anchor_id = ""
    anchor_name = ""
    mods: Dict[str, str] = {}
    for m in st.live_moderators_list(room_id, acct_id):
        if not anchor_id and str(m["role"]) == "anchor":
            anchor_id = str(m["user_id"])
            anchor_name = str(m.get("nickname") or "")
        mods.setdefault(str(m["user_id"]), str(m["role"]))
    if item is not None:
        # 名单未及时刷新 (新房间) 时用房上下文补齐, 与引擎步同源
        anchor_id = anchor_id or str(item["rc"].anchor_id or "")
        anchor_name = anchor_name or str(item["rc"].anchor_name or "")
    if body.peer_uid and acct_id:
        uid = str(body.peer_uid)
        row = st.query_one(
            "SELECT user_id, COALESCE(nickname,'') nickname, MAX(ts) last_ts,"
            " (SELECT content FROM danmaku d2 WHERE d2.room_id=d1.room_id"
            "   AND d2.user_id=d1.user_id AND COALESCE(d2.is_lottery,0)=0"
            "   ORDER BY d2.ts DESC LIMIT 1) content"
            " FROM danmaku d1 WHERE d1.room_id=? AND d1.user_id=?"
            " AND COALESCE(d1.is_lottery,0)=0" +
            (" AND d1.account_id=?" if acct_id else "") +
            " GROUP BY d1.user_id LIMIT 1",
            tuple([room_id, uid] + ([acct_id] if acct_id else [])))
        cand = [{
            "user_id": uid,
            "nickname": (row or {}).get("nickname") or "",
            "speech": threshold,
            "last_ts": float((row or {}).get("last_ts") or time.time()),
            "content": (row or {}).get("content") or "",
        }]
    else:
        cand = [r for r in _h().livemod.hot_speaker_rows(
                    st, room_id, minutes=int(acfg.get("window_minutes") or 30),
                    limit=50, account_id=acct_id)
                if int(r.get("speech") or 0) >= threshold]
    act = {str(r["user_id"]) for r in cand
           if st.autodm_actioned(acct_id, room_id, str(r["user_id"]))}
    decisions = _h().livemod.auto_dm_decide(
        cand, cfg=acfg, room_id=room_id, anchor_id=anchor_id,
        anchor_name=anchor_name, moderators=mods, actioned=act,
        sent_last_hour=st.autodm_sent_recent(acct_id, 60))
    logged = 0
    for d in decisions:
        await st.write_autodm_log({
            "account_id": acct_id, "room_id": room_id,
            "user_id": d["user_id"], "nickname": d.get("nickname"),
            "decision": "dry_run", "reason": d.get("reason"),
            "speech_count": d.get("speech_count"),
            "threshold": d.get("threshold"), "text_preview": d.get("text"),
            "ts": time.time()})
        logged += 1
    return {"room_id": room_id, "dry_run": True, "sent": False,
            "config": acfg, "decisions": decisions, "logged": logged}


@router.get("/api/live/lottery_log")
def le_lottery_log(room_id: Optional[str] = None,
                   account_id: Optional[str] = None, limit: int = 100):
    """R9 审计: 每期决策/43913 空壳/口令能力缺失 都在这。"""
    return {"list": _h()._store().lottery_log_list(
        room_id=room_id, account_id=account_id,
        limit=max(1, min(500, int(limit or 100))))}


@router.post("/api/live/lottery/auto/evaluate")
async def le_lottery_evaluate(body: LotteryEvaluateIn):
    """R9 单次评估 (默认只判定+审计)。perform=True + master 开 +
    security.allow_write 才会真正调 record_room。"""
    st = _h()._store()
    room_id = str(body.room_id or "").strip()
    lot = str(body.lottery_id or "").strip()
    account_id = str(body.account_id or "")
    if not room_id or not lot:
        raise HTTPException(status_code=400,
                            detail="room_id 和 lottery_id 都必填")
    item = next((x for x in _h()._le_managers_rooms()
                 if x["room_id"] == room_id and
                 (not account_id or x["account_id"] == account_id)), None)
    anchor_id = str(body.anchor_id or "")
    if item is not None:
        account_id = account_id or str(item["account_id"] or "")
        anchor_id = anchor_id or str(item["rc"].anchor_id or "")
    lmeta: Dict[str, Any] = {}
    if item is not None:
        wa = await _h()._le_wa(item["mgr"])
        try:
            r = await wa.lottery_rights(room_id, lot, anchor_id)
        except Exception as exc:                            # noqa: BLE001
            r = {"ok": False,
                 "error": "%s: %s" % (type(exc).__name__, str(exc)[:160])}
        data = _h()._le_rights_data(r)
        lmeta = _h()._le_meta(r)
    else:
        loop = asyncio.get_running_loop()
        try:
            c, a = _h().client_for(account_id or None)
            r = await loop.run_in_executor(
                None, lambda: _h().livemod.lottery_rights(c, a, room_id, lot,
                                                          anchor_id))
        except RuntimeError as e:
            raise HTTPException(status_code=409, detail=str(e))
        except Exception as exc:                            # noqa: BLE001
            r = {"ok": False,
                 "error": "%s: %s" % (type(exc).__name__, str(exc)[:160])}
        data = _h()._le_rights_data(r)
        lmeta = _h()._le_meta(r)
    if not data:
        await st.write_lottery_log(
            {"account_id": account_id, "room_id": room_id, "lottery_id": lot,
             "decision": "blocked:no_data",
             "reasons": [json.dumps(lmeta, ensure_ascii=False, default=str)[:500]],
             "gathers": {"meta": lmeta}, "status_code": lmeta.get("status_code")})
        return {"decision": "blocked:no_data", "reasons": lmeta,
                "note": ("HTTP 200 + ok 也可能空壳 (43913 服务端业务码, "
                         "live.py L494 实测), 见 /api/live/lottery_log")}
    flat = _h().livemod.lottery_decode(data)
    last = st.lottery_last_log(account_id, room_id, lot) or {}
    dec = _h().livemod.lottery_decide(
        flat, monitor_grace_s=float(_h()._le_cfg("lottery").get(
            "monitor_grace_s") or 420.0),
        already_joined=str(last.get("decision") or "") in
        ("joined", "join_attempted"))
    decision = dec["decision"]
    reasons = dec["reasons"]
    res = None
    if decision == "join_allowed" and body.perform:
        lcfg = _h()._le_cfg("lottery")
        if not lcfg.get("enabled") or \
                not bool(_h()._settings().get("security.allow_write", False)):
            raise HTTPException(
                status_code=403,
                detail="真实参与要求 live.lottery.enabled=True 且 "
                       "security.allow_write=True (F2 后默认均为 True, "
                       "被手动关闭时需在面板重新打开)")
        loop = asyncio.get_running_loop()
        try:
            if item is not None:
                res = await loop.run_in_executor(
                    None, lambda: _h().livemod.lottery_record(
                        item["mgr"].client, item["mgr"].acct,
                        room_id, lot, anchor_id))
                res = _h()._le_meta(res)
            else:
                c, a = _h().client_for(account_id or None)
                res2 = await loop.run_in_executor(
                    None, lambda: _h().livemod.lottery_record(
                        c, a, room_id, lot, anchor_id))
                res = _h()._le_meta(res2)
        except Exception as exc:                            # noqa: BLE001
            res = {"ok": False,
                   "error": "%s: %s" % (type(exc).__name__, str(exc)[:160])}
        reasons.append("lottery_record: " + json.dumps(
            res, ensure_ascii=False, default=str)[:400])
        decision = "joined" if res.get("ok") else "join_attempted"
    await st.write_lottery_log(
        {"account_id": account_id, "room_id": room_id, "lottery_id": lot,
         "decision": decision, "reasons": reasons,
         "gathers": {"flat": flat, "meta": lmeta,
                     "perform": _h()._as_bool_or_400(body.perform, "perform", False)},
         "status_code": lmeta.get("status_code")})
    return {"decision": decision, "reasons": reasons, "flat": flat,
            "meta": lmeta, "perform_result": res}


@router.get("/api/live/engine/status")
def le_engine_status():
    t = _h()._LE_STATE.get("task")
    return {
        "running": bool(t is not None and not t.done()),
        "started": _h()._LE_STATE.get("started"), "ticks": _h()._LE_STATE.get("ticks"),
        "last_tick": _h()._LE_STATE.get("last_tick"),
        "last_error": _h()._LE_STATE.get("last_error"),
        "rooms": {rid: dict(memo) for rid, memo in
                  list(_h()._LE_STATE["rooms"].items())},
        "config": {"engine": _h()._le_cfg("engine"),
                   "autodm": _h()._le_cfg_effective("autodm"),
                   "lottery": _h()._le_cfg("lottery"),
                   "gifts": _h()._le_cfg("gifts")},
        "notes": {"autodm": "decision IN ('sent','failed') 才算已打扰",
                  "lottery": "43913 空壳如实审计; 口令要求固定 skip:"
                             "command_unsupported (仓库无直播间弹幕发送能力)",
                  "gifts": "数据源=WS 弹幕口令 x gift_catalog (WebcastGiftMessage "
                           "不经过 WSRoomStream)"}}


@router.put("/api/live/lottery/auto")
async def le_lottery_auto_put(body: Dict[str, Any]) -> Dict[str, Any]:
    """R9: live.lottery.enabled 总开关热更 (真参与还需 security.allow_write,
    由 /api/live/lottery/auto/evaluate perform=True 时按闸门判定)."""
    enabled = _h()._as_bool_or_400(body.get("enabled"), "enabled", False)
    r = await _h()._settings().set("live.lottery.enabled", enabled, by="api")
    if not r.get("ok"):
        raise HTTPException(
            status_code=400, detail=json.dumps(r, ensure_ascii=False))
    return {"ok": True, "config": _h()._le_cfg("lottery")}


@router.post("/api/live/chat/send")
async def live_chat_send(body: Dict[str, Any]) -> Dict[str, Any]:
    """向直播间发送评论/弹幕（带用户强制审批确认机制）。"""
    room_id = str(body.get("room_id") or "").strip()
    text = str(body.get("text") or "").strip()
    account_id = body.get("account_id")
    confirm = _h()._as_bool_or_400(body.get("confirm"), "confirm", False)
    if not room_id or not text:
        raise HTTPException(status_code=400, detail="room_id 和 text 不能为空")

    req_approval = bool(_h()._settings().get("live.require_comment_approval", True))
    if req_approval and not confirm:
        cid = "live_cmt_%d" % int(time.time() * 1000)
        return {
            "ok": True,
            "status": "pending_approval",
            "need_confirm": True,
            "comment_id": cid,
            "room_id": room_id,
            "text": text,
            "message": "直播间发言涉及公网互动，需经您显式同意后方可发送",
        }

    # P2-12 (2026-11-06): 接入与 IM 发送同层的真发闸门 (层序 ADR-A)。
    # confirm 层由上面的 pending_approval 分支承担; 这里判定
    # allow_write / kill_switch / authorization 三层, 任一不满足即
    # 403/428 + 拦截审计 —— 防止未来接入真实弹幕通道时本端点成为
    # "没过闸就发" 的绕过点。
    await _h()._enforce_im_send_gate(
        _h()._im_send_gate(dry_run=False, confirm=confirm),
        account_id=str(account_id or ""), action="live.chat_send")

    try:
        c, a = _h().client_for(account_id)
        # P2-12: 当前**没有任何真实弹幕发送实现** —— 原实现却记
        # ``status: "sent"`` 且 text 明文入库, 等于往审计流灌假记录。
        # 现在如实标 audit_only, 审计只记长度不记正文。
        await _h()._store().log_event(
            "live.chat_send",
            {"room_id": room_id, "text_len": len(text),
             "account_id": a.account_id, "status": "audit_only",
             "note": "直播间弹幕真实发送未实现, 本端点仅记录审计, "
                     "未产生任何对外发送"})
        return {"ok": True, "status": "audit_only", "room_id": room_id,
                "text": text,
                "message": "弹幕真实发送未实现 (audit_only): "
                           "请求已通过发送闸门并留审计, 但未对外发送"}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

