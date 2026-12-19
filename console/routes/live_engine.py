"""直播间共享格式化助手与直播引擎后台循环（从 console.api 抽出）。"""
from __future__ import annotations

import asyncio
import json
import time
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException

router = APIRouter()


def _h():
    """Run-time host module lookup so monkeypatch on console.api stays effective."""
    from .. import api as _api
    return _api

__all__ = [
    "_first_url",
    "_slim_aweme",
    "_live_call",
    "_room_guard_uids",
    "_slim_room",
    "_LIKE_CACHE",
    "_LIKE_TTL",
    "_merge_like_count",
    "_RANK_DEMO_USERS",
    "_thumb_room",
    "_GIFT_CAT_CACHE",
    "_GIFT_CAT_TTL",
    "_gift_catalog_cached",
    "_enrich_gift",
    "_recorder",
    "_link_anchor",
    "_anchor_live_room",
    "_le_cfg",
    "_le_cfg_effective",
    "_le_should_log",
    "_le_managers_rooms",
    "_le_wa",
    "_le_rights_data",
    "_le_meta",
    "_le_refresh_moderators",
    "_le_lottery_step",
    "_le_autodm_send",
    "_le_autodm_step",
    "_le_room_tick",
    "_le_engine_loop",
]

def _first_url(obj: Any) -> str:
    """从抖音的 ``{"url_list": [...]}`` 结构里取第一个可用 URL。"""
    if isinstance(obj, dict):
        lst = obj.get("url_list") or []
        for u in lst:
            if isinstance(u, str) and u.startswith("http"):
                return u
    elif isinstance(obj, list):
        for u in obj:
            if isinstance(u, str) and u.startswith("http"):
                return u
    return ""


def _slim_aweme(aw: Any) -> Dict[str, Any]:
    """裁剪响应, 只回 UI 需要的字段, 避免几百 KB 灌进前端。

    真正的字段归一在 :mod:`console.parse_media`:
    * 图文的 ``images`` 一定是 ``string[]``（旧版把 pick_images 的元组直接
      下发, React 会渲染成 ``1original....jpeghttps://...`` 的坏 URL）；
    * 图文作品的 ``video.play_addr`` 实际是**背景音乐**, 不能当视频直链,
      因此图文 ``play_url`` 恒为空, 音乐放到 ``music.play_url``。
    """
    return _h().parse_media.slim_aweme(aw)


# ---------------- 直播间 (2026-10-16 实测可用) ----------------

def _live_call(fn, account_id: Optional[str], *args):
    try:
        c, a = _h().client_for(account_id)
    except RuntimeError as e:
        raise HTTPException(status_code=409, detail=str(e))
    try:
        return {"account": a.account_id, **fn(c, a, *args)}
    except Exception as e:
        raise HTTPException(status_code=502, detail="%s: %s" % (type(e).__name__, e))


def _room_guard_uids(room_id: str,
                     account_id: Optional[str] = None) -> Dict[str, Any]:
    """取房间主播/房管 uid (批量私信服务端排除用)。

    优先实时 room_info; 失败时退回 room_samples 里的 anchor_id。
    不返回原始响应, 只返回 uid 列表和来源, 避免把 71 KB 数据带进日志。
    """
    out: Dict[str, Any] = {"anchor_id": "", "admin_ids": [],
                           "source": "none", "error": ""}
    room: Dict[str, Any] = {}
    try:
        c, a = _h().client_for(account_id)
        r = _h().livemod.room_info(c, a, room_id)
        room = r.get("data") or {}
        out["source"] = "room_info"
    except Exception as e:                                  # noqa: BLE001
        out["error"] = "%s: %s" % (type(e).__name__, str(e)[:160])
    if room:
        owner = room.get("owner") or {}
        out["anchor_id"] = str(room.get("owner_user_id")
                               or owner.get("id") or "")
        admins: List[str] = []
        for key in ("admin_user_ids", "fans_group_admin_user_ids"):
            vals = room.get(key) or []
            if isinstance(vals, (str, int)):
                vals = [vals]
            for v in vals:
                s = str(v or "").strip()
                if s and s not in admins:
                    admins.append(s)
        out["admin_ids"] = admins
        return out
    # room_info 拿不到时用库里的采样兜底; 管理员列表只能为空。
    try:
        where = "room_id=?"
        args: List[Any] = [str(room_id)]
        if account_id is not None:
            where += " AND account_id=?"
            args.append(str(account_id))
        row = _h()._store().query_one(
            "SELECT anchor_id FROM room_samples WHERE " + where +
            " ORDER BY ts DESC LIMIT 1", tuple(args))
        if row:
            out["anchor_id"] = str(row.get("anchor_id") or "")
            out["source"] = "room_samples"
    except Exception:                                       # noqa: BLE001
        pass
    return out


def _slim_room(room: Dict[str, Any]) -> Dict[str, Any]:
    """裁剪房间对象, 只回 UI 需要的字段。"""
    owner = room.get("owner") or {}
    su = room.get("stream_url") or {}
    ec = room.get("ecom_data") or {}
    cart = ec.get("room_cart_v2") or {}
    admins: List[str] = []
    for key in ("admin_user_ids", "fans_group_admin_user_ids"):
        vals = room.get(key) or []
        if isinstance(vals, (str, int)):
            vals = [vals]
        for v in vals:
            s = str(v or "").strip()
            if s and s not in admins:
                admins.append(s)
    return {
        "room_id": room.get("id_str") or room.get("id"),
        "status": room.get("status"),
        "title": room.get("title"),
        "user_count": room.get("user_count"),
        "like_count": room.get("like_count"),
        "owner": {"uid": room.get("owner_user_id") or owner.get("id"),
                  "nickname": owner.get("nickname"),
                  "sec_uid": owner.get("sec_uid")},
        "admins": admins,
        "stream": {"id_str": su.get("id_str"),
                   "default_resolution": su.get("default_resolution")},
        "cart": {"show_cart": cart.get("show_cart"),
                 "has_commerce_goods": room.get("has_commerce_goods")},
        "luckymoney_num": room.get("luckymoney_num"),
        "cover": ((room.get("cover") or {}).get("url_list") or [None])[0],
    }


# 累计点赞缓存: room_id -> (ts, like_count)
#
# 为什么要缓存: ``/webcast/room/enter/`` 返回 ~72 KB, 而多列看板每 12 秒
# 轮询一次 room_info。6 列 = 每 12 秒 6 次 72 KB ≈ 130 MB/小时, 带宽和风控
# 都受不了。累计点赞是**单调递增**的慢变量, 60 秒 TTL 完全够用。
_LIKE_CACHE: Dict[str, Any] = {}
_LIKE_TTL = 60.0


def _merge_like_count(room_id: str, slim: Dict[str, Any],
                      account_id: Optional[str] = None) -> None:
    """用 ``/webcast/room/enter/`` 补真实累计点赞数。

    ⚠ 这事必须做, 否则界面上「点赞」永远是 0 —— 而且**不是我们取错字段**:
    ``/webcast/room/info_by_scene/`` 的 ``like_count`` / ``stats.like_count`` /
    ``stats.digg_count`` 对 web 观众**恒为 0**(服务端把 stats.id 都抹了)。
    唯一的下发点是 ``/webcast/room/enter/``(注意不是 ``/webcast/room/web/enter/``,
    那个带 web_rid 会返回空 body)。详见 ``webcast_async.room_enter_by_room_id``
    的 docstring —— 实测 12k 在线房间每 2 秒涨 12~25, 单调递增。
    """
    if slim.get("like_count"):
        return
    now = time.time()
    hit = _LIKE_CACHE.get(room_id)
    if hit and now - hit[0] < _LIKE_TTL:
        slim["like_count"] = hit[1]
        slim["like_source"] = "cache"
        return
    try:
        c, a = _h().client_for(account_id)
        r = _h().livemod.room_enter(c, a, room_id)
        lc = (r.get("data") or {}).get("like_count")
        if isinstance(lc, int) and lc >= 0:
            _LIKE_CACHE[room_id] = (now, lc)
            slim["like_count"] = lc
            slim["like_source"] = "room_enter"
    except Exception:
        # 拿不到就让 like_count 保持 0, 前端显示 "—" (不编造)
        pass


_RANK_DEMO_USERS = [
    {"nickname": "排练观众%d" % i, "uid": "demo-%d" % i,
     "pay_level": (11 - i) if i <= 3 else None,
     "fans_level": (i % 3) + 1,
     "diamond_total": (11 - i) * 120}
    for i in range(1, 11)
]


# ---------------- 任务 17: 缩略窗在线播放 (CDP 像素流, 只读) ----------------

async def _thumb_room(account_id: Optional[str], room_id: str) -> Dict[str, Any]:
    """在采集器房间里查 web_rid; 没有就 409 提示。"""
    a = _h()._account_or_409(account_id)
    m = _h().get_manager(a.account_id)
    try:
        for st in (m.status() if m else {}).get("rooms", []):
            if str(st.get("room_id")) == str(room_id):
                wr = str(st.get("web_rid") or "")
                if wr:
                    return {"account": a.account_id, "web_rid": wr, "rid": st}
                raise HTTPException(
                    status_code=409,
                    detail="该房间 web_rid 尚未解析 (采集器需 1 个采样周期); 共 %d 间" %
                    len((m.status() if m else {}).get("rooms", [])))
    except HTTPException:
        raise
    except Exception as e:                                  # noqa: BLE001
        raise HTTPException(status_code=502, detail="thumb_room: %s: %s"
                            % (type(e).__name__, str(e)[:120]))
    raise HTTPException(status_code=404,
                        detail="房间 %s 不在该账号采集器里" % room_id)


# ---------------------------------------------------------------- 礼物实时识别
#
# 关键事实: 抖音**没有**独立的"送礼"IM 消息走这条通道。
# 送礼在 `fetch/preview` 里表现为**一条带方括号的普通聊天**,
# 例如「[小心心]」/「[玫瑰]」。所以只能拿 gift_catalog 的
# `trigger_word_map` 把方括号口令反查成礼物名 + 音币。
#
# `console/collector.py` 的 `_persist_chat` 早就这么干了(写 gift_events 表),
# 但 API 层没做, 所以前端只能画礼物目录 —— 用户要的恰恰是实时礼物流。
_GIFT_CAT_CACHE: Dict[str, Any] = {}
_GIFT_CAT_TTL = 3600.0          # 目录 ~3.6 MB / 1200 项, 一小时拉一次足够


def _gift_catalog_cached(room_id: str,
                         account_id: Optional[str] = None) -> Dict[str, Any]:
    """带缓存的礼物目录。没有缓存时**不阻塞**主流程(拿不到就返回 {})."""
    now = time.time()
    hit = _GIFT_CAT_CACHE.get(room_id)
    if hit and now - hit[0] < _GIFT_CAT_TTL:
        return hit[1]
    try:
        c, a = _h().client_for(account_id)
        cat = _h().livemod.gift_catalog(c, a, room_id)
        if cat.get("ok"):
            _GIFT_CAT_CACHE[room_id] = (now, cat)
            return cat
    except Exception:
        pass
    return {}


def _enrich_gift(msg: Dict[str, Any], cat: Dict[str, Any]) -> Dict[str, Any]:
    """把一条聊天里的方括号口令翻成礼物名 + 音币。

    ⚠ **只认 ``trigger_word_map`` 里有的口令, 不做 fallback 到礼物名**。
    这条踩过坑: 抖音的**表情**也是方括号(``[捂脸]`` ``[看]`` ``[暗中观察]``),
    旧逻辑 ``by_name.get(wmap.get(tok) or tok)`` 会在礼物目录里撞到同名条目,
    把表情当礼物写进 ``gift_events`` —— 那个表 199 行里 ``gift_name`` 全是
    None、``diamond_total`` 全是 0, 就是这么来的。

    另一个坑: ``NON_GIFT_TOKENS`` 只列了 8 个常见表情, 不可能穷举。
    所以判定必须以**口令表**为准 —— 表里有才叫礼物, 没有就当普通聊天。

    :returns: 原消息(不是礼物)或加上 ``is_gift/gifts/gift_name/diamond`` 的副本
    """
    if not cat:
        return msg
    txt = str(msg.get("content") or "")
    if not txt or "[" not in txt:
        return msg
    wmap = cat.get("trigger_word_map") or {}
    if not wmap:
        return msg
    by_name = {g.get("name"): g for g in (cat.get("gifts") or [])}
    hits: List[Dict[str, Any]] = []
    for tok in _h().chatmod.BRACKET_RE.findall(txt):
        if tok in _h().chatmod.NON_GIFT_TOKENS:
            continue
        gname = wmap.get(tok)
        if not gname:
            continue                     # 不在口令表里 -> 不是礼物(大概率是表情)
        g = by_name.get(gname) or {}
        hits.append({"name": g.get("name") or gname,
                     "diamond": int(g.get("diamond_count") or 0),
                     "count": 1})
    if not hits:
        return msg
    out = dict(msg)
    out["is_gift"] = True
    out["gifts"] = hits
    out["gift_name"] = hits[0]["name"]
    out["diamond"] = sum(h["diamond"] for h in hits)
    return out


def _recorder():
    rec = _h()._state.get("recorder")
    if rec is None:
        raise HTTPException(status_code=503, detail="录像器未初始化")
    return rec


# ---------------------------------------------------------------- 录像库
# 录像白名单: 只有手动加入这里的直播间才允许录制；监控/关注都不再直接起录。
def _link_anchor(account_id: str, anchor_id: str, nickname: str = "",
                 room_id: str = "", web_rid: str = "") -> None:
    """把主播写进关注表，保证开播检测/监控/历史等直播能力全部可用。"""
    try:
        st = _h()._store()
        st.upsert_followed(account_id, anchor_id, nickname, "", web_rid, True)
        if room_id:
            st.update_followed(account_id, anchor_id, room_id=str(room_id))
    except Exception:                                # noqa: BLE001
        pass


async def _anchor_live_room(account_id: str, anchor_id: str) -> tuple:
    """用 uid 查一次开播状态，返回 ``(live, room_id)``。"""
    try:
        from ..accounts import client_for
        from ..live_follow import _parse_live
        client, acct = client_for(account_id)
        try:
            resp = await asyncio.to_thread(
                _h().livemod.user_live_status, client, acct, str(anchor_id))
        finally:
            try:
                client.close()
            except Exception:                        # noqa: BLE001
                pass
        live, rid, _err = _parse_live(resp, str(anchor_id))
        return bool(live), str(rid or "")
    except Exception:                                # noqa: BLE001
        return False, ""



def _le_cfg(group: str) -> Dict[str, Any]:
    return _h().livemod.live_cfg(_h()._settings().get, group)


def _le_cfg_effective(group: str) -> Dict[str, Any]:
    """出口有效配置：自动私信默认关闭 + dry_run（不改 live.py 默认表）。"""
    cfg = dict(_h()._le_cfg(group))
    if group != "autodm":
        return cfg
    try:
        raw_enabled = _h()._settings().get("live.autodm.enabled", None)
        raw_dry = _h()._settings().get("live.autodm.dry_run", None)
    except Exception:                                       # noqa: BLE001
        raw_enabled, raw_dry = None, None
    cfg["enabled"] = bool(raw_enabled) if raw_enabled is not None else False
    cfg["dry_run"] = bool(raw_dry) if raw_dry is not None else True
    return cfg


def _le_should_log(key: str, min_gap: float) -> bool:
    """同 key 同间隔只允许写一条 (审计节流)。"""
    memo = _h()._LE_STATE["memo"]
    now = time.time()
    try:
        prev = float(memo.get(key) or 0.0)
    except (TypeError, ValueError):
        prev = 0.0
    if now - prev < max(0.0, min_gap):
        return False
    memo[key] = now
    return True


def _le_managers_rooms() -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    seen = set()
    for mgr in _h().all_managers():
        acct_id = str(getattr(mgr, "account_id", "") or "")
        for room_id, rc in list(getattr(mgr, "rooms", {}).items()):
            key = (acct_id, str(room_id))
            if key in seen:
                continue
            seen.add(key)
            out.append({"mgr": mgr, "rc": rc, "account_id": acct_id,
                        "room_id": str(room_id)})
    return out


async def _le_wa(mgr: Any) -> Any:
    """给引擎一个 (按账号缓存的) WebcastAsync 通道, 带账号限流器。"""
    key = "wa:%s" % (getattr(mgr, "account_id", "") or "")
    wa = _h()._LE_STATE["memo"].get(key)
    if wa is None:
        limiter = None
        try:
            limiter = await mgr.sup.limiters.get(
                getattr(mgr, "account_id", "") or "")
        except Exception:                                   # noqa: BLE001
            limiter = None
        wa = _h().wamod.make(mgr.client, mgr.acct, http=mgr.http, limiter=limiter)
        _h()._LE_STATE["memo"][key] = wa
    return wa


def _le_rights_data(r: Any) -> Dict[str, Any]:
    """check_user_right 响应 -> lottery_info/user_condition 数据体。
    兼容两种形态: wa (原始含 data) 与 livemod (lottery + my_rights 槽位)。"""
    if not isinstance(r, dict) or not r.get("ok"):
        return {}
    data = r.get("data")
    if isinstance(data, dict):
        return data
    mr = r.get("my_rights") or {}
    if isinstance(mr, dict):
        return {
            "lottery_info": r.get("lottery") or {},
            "user_condition": mr.get("user_condition") or {},
            "candidate_user_num": mr.get("candidate_user_num"),
            "has_wish_gift": mr.get("has_wish_gift"),
            "hit_black_list": mr.get("hit_black_list")}
    return {}


def _le_meta(r: Any) -> Dict[str, Any]:
    if not isinstance(r, dict):
        return {}
    keys = ("ok", "method", "status_code", "get_status_code",
            "post_status_code", "verdict", "post_verdict", "http", "error")
    return {k: r.get(k) for k in keys if r.get(k) is not None}


# --------------------------------------------------------------------- R7
async def _le_refresh_moderators(room_id: str, account_id: str = "",
                                 wa: Any = None) -> Dict[str, Any]:
    """room_info 实测身份字段 -> live_moderators; 失败时 room_samples 推断层。

    WS 通道不解析房管/进出场消息 (collector 只收 chat + lucky box),
    所以蹲点端点只有 room_info(info_by_scene) 的 admin_user_ids /
    fans_group_admin_user_ids —— api._slim_room 早已消费同字段, 是仓库里
    唯一实测的房管数据源。room_info 拿不到时用 collector 已知的 anchor_id
    兜底 (inferred=1, 只保证主播身份, 绝不推断房管)。
    """
    st = _h()._store()
    data: Dict[str, Any] = {}
    note = ""
    if wa is not None:
        try:
            r = await wa.room_info(str(room_id), timeout=15.0)
            data = (r.get("data") or {}) if (r.get("ok") and
                                             isinstance(r.get("data"), dict)) else {}
        except Exception as exc:                            # noqa: BLE001
            note = "room_info_error:%s:%s" % (
                type(exc).__name__, str(exc)[:120])
    else:
        loop = asyncio.get_running_loop()
        try:
            c, a = _h().client_for(account_id or None)
            r = await loop.run_in_executor(
                None, lambda: _h().livemod.room_info(c, a, str(room_id)))
            data = (r.get("data") or {}) if (r.get("ok") and
                                             isinstance(r.get("data"), dict)) else {}
        except Exception as exc:                            # noqa: BLE001
            note = "room_info_error:%s:%s" % (
                type(exc).__name__, str(exc)[:160])
    rows = _h().livemod.moderator_rows_from_roominfo(data)
    fallback = False
    if not rows:
        try:
            srow = st.query_one(
                "SELECT anchor_id, anchor_name FROM room_samples"
                " WHERE room_id=? AND COALESCE(anchor_id,'')<>''" +
                (" AND account_id=?" if account_id else "") +
                " ORDER BY ts DESC LIMIT 1",
                tuple([str(room_id)] + ([str(account_id)] if account_id else [])))
        except Exception:                                   # noqa: BLE001
            srow = None
        if srow and srow.get("anchor_id"):
            fallback = True
            rows = [{
                "user_id": str(srow["anchor_id"]), "role": "anchor",
                "nickname": srow.get("anchor_name"),
                "source": "room_samples.anchor_id(推断; WS 通道不解析房管消息)",
                "inferred": 1,
                "evidence": {"room_id": str(room_id),
                             "sample_ts": srow.get("ts")}}]
    if rows:
        await st.upsert_moderators(str(room_id), rows,
                                   account_id=str(account_id or ""))
    return {"user_count": len(rows), "fallback": fallback,
            "room_info_ok": bool(data), "note": note,
            "source": ("room_info.owner_user_id/admin_user_ids"
                       if not fallback else "room_samples.anchor_id(推断)")}


# --------------------------------------------------------------------- R9
async def _le_lottery_step(rc: Any, account_id: str) -> Dict[str, Any]:
    """引擎步: check_user_right -> 纯判定 -> (可选) 参与 + 审计。"""
    st = _h()._store()
    room_id = str(rc.room_id)
    lot = str(rc.lottery_id or "")
    lcfg = _h()._le_cfg("lottery")
    if not lot:
        return {"decision": "skip:no_lottery_id"}
    wa = await _h()._le_wa(rc.mgr)
    try:
        r = await wa.lottery_rights(room_id, lot, str(rc.anchor_id or ""))
    except Exception as exc:                                # noqa: BLE001
        r = {"ok": False,
             "error": "%s: %s" % (type(exc).__name__, str(exc)[:160])}
    data = _h()._le_rights_data(r)
    last = st.lottery_last_log(account_id, room_id, lot) or {}

    def _row(decision: str, reasons: List[str], gathers: Dict[str, Any] = None,
             status_code: Any = None) -> Dict[str, Any]:
        return {"account_id": account_id, "room_id": room_id,
                "lottery_id": lot, "decision": decision,
                "reasons": [str(x) for x in (reasons or [])[:12]],
                "gathers": gathers or {}, "ts": time.time(),
                "status_code": status_code}

    if not data:
        # HTTP 200 + ok 也可能空壳 (43913 服务端业务码坑, live.py L494 实测)
        reasons = [json.dumps(_h()._le_meta(r), ensure_ascii=False, default=str)[:500]]
        if str(last.get("decision") or "") != "blocked:no_data" or \
                _le_should_log("le_lot_blocked:%s" % lot, 600.0):
            await st.write_lottery_log(_row(
                "blocked:no_data", reasons, {"meta": _h()._le_meta(r)},
                (r or {}).get("status_code")))
        return {"decision": "blocked:no_data",
                "status_code": (r or {}).get("status_code")}
    flat = _h().livemod.lottery_decode(data)
    already = str(last.get("decision") or "") in ("joined", "join_attempted")
    dec = _h().livemod.lottery_decide(
        flat, monitor_grace_s=float(lcfg.get("monitor_grace_s") or 420.0),
        already_joined=already)
    decision = dec["decision"]
    reasons = dec["reasons"]
    status_code = (r or {}).get("status_code")
    if decision == "join_allowed":
        if not lcfg.get("enabled"):
            decision = "pending:master_off"
            reasons.append("live.lottery.enabled=False -> 只审计不参与 (开关可在面板打开)")
        elif not bool(_h()._settings().get("security.allow_write", False)):
            decision = "pending:allow_write_off"
            reasons.append("security.allow_write=False -> 不参与")
        else:
            loop = asyncio.get_running_loop()
            try:
                res = await loop.run_in_executor(
                    None, lambda: _h().livemod.lottery_record(
                        rc.mgr.client, rc.mgr.acct, room_id, lot,
                        str(rc.anchor_id or "")))
            except Exception as exc:                        # noqa: BLE001
                res = {"ok": False,
                       "error": "%s: %s" % (type(exc).__name__, str(exc)[:160])}
            reasons.append("lottery_record: " + json.dumps(
                _h()._le_meta(res), ensure_ascii=False, default=str)[:400])
            decision = "joined" if res.get("ok") else "join_attempted"
    fresh = str(last.get("decision") or "") != decision
    if fresh or _le_should_log("le_lot:%s:%s" % (lot, decision), 600.0):
        await st.write_lottery_log(_row(
            decision, reasons,
            {"flat": flat, "meta": _h()._le_meta(r)}, status_code))
    return {"decision": decision, "lottery_id": lot,
            "draw_time": flat.get("draw_time"), "status_code": status_code}


# --------------------------------------------------------------------- R1
async def _le_autodm_send(mgr: Any, account_id: str,
                          d: Dict[str, Any]) -> Dict[str, str]:
    """真实发送 (仅引擎; master ON + 闸门全开才会到这里)。

    链路与 api.im_send_to_uid 相同: IMClient.resolve_conversation(peer,
    create=False) -> IMSender.send_text(dry_run=False, confirm=True,
    auto_ticket=False)。会话解析失败的账号消耗 0 次配额 (skipped 不计次)。
    """
    from ..im import IMClient
    from ..im_send import IMSender, SendBlocked, SendError

    acct = mgr.acct
    peer = str(d.get("user_id") or "")
    text = str(d.get("text") or "")
    try:
        cookies, uid = _h()._im_account_cookies(acct)
        if not uid:
            return {"decision": "failed", "reason": "account_no_uid"}
        async with IMClient(cookies, uid) as ic:
            conv = await ic.resolve_conversation(peer, create=False)
        if not conv.get("ok"):
            return {"decision": "skipped", "reason": "unresolved_conv"}
        sender = IMSender(cookies, uid or str(conv.get("self_uid") or ""),
                          settings_get=lambda p, dv=None:
                              _h()._settings().get(p, dv),
                          audit=None, account_id=str(account_id or ""))
        rr = await sender.send_text(
            peer_uid=peer, text=text,
            conversation_id_=conv["conversation_id"],
            ticket=conv["ticket"],
            conversation_short_id=conv["conversation_short_id"],
            dry_run=False, confirm=True, auto_ticket=False)
        if rr.get("ok"):
            return {"decision": "sent", "reason": "sent:%s" %
                    str(rr.get("message_id") or "")[:48]}
        return {"decision": "failed", "reason": "send_not_ok"}
    except SendBlocked as e:
        return {"decision": "skipped", "reason": "gate:%s" %
                (getattr(e, "layer", "") or "send_gate")}
    except SendError as e:
        return {"decision": "failed", "reason": "send_error:%s" %
                str(e)[:120]}
    except Exception as e:                                  # noqa: BLE001
        return {"decision": "failed", "reason": "%s:%s" %
                (type(e).__name__, str(e)[:120])}


async def _le_autodm_step(rc: Any, account_id: str,
                          acfg: Dict[str, Any]) -> List[Dict[str, Any]]:
    """引擎步: 发言榜 -> 决策 -> (would_send 时) 真发送 + 逐条审计。"""
    st = _h()._store()
    room_id = str(rc.room_id)
    acct_id = str(account_id or "")
    rows = _h().livemod.hot_speaker_rows(
        st, room_id, minutes=int(acfg.get("window_minutes") or 30),
        limit=50, account_id=acct_id)
    if not rows:
        return []
    mods: Dict[str, str] = {}
    try:
        for m in st.live_moderators_list(room_id, acct_id):
            mods.setdefault(str(m["user_id"]), str(m["role"]))
    except Exception:                                       # noqa: BLE001
        mods = {}
    threshold = max(1, int(acfg.get("threshold") or 3))
    cand = [r for r in rows
            if int(r.get("speech") or 0) >= threshold]
    if not cand:
        return []
    act = {str(r["user_id"]) for r in cand
           if st.autodm_actioned(acct_id, room_id, str(r["user_id"]))}
    sent_hr = st.autodm_sent_recent(acct_id, 60)
    decisions = _h().livemod.auto_dm_decide(
        cand, cfg=acfg, room_id=room_id,
        anchor_id=str(rc.anchor_id or ""),
        anchor_name=str(rc.anchor_name or ""), moderators=mods,
        actioned=act, sent_last_hour=sent_hr)
    logs: List[Dict[str, Any]] = []
    for d in decisions:
        item = {"account_id": acct_id, "room_id": room_id,
                "user_id": d["user_id"], "nickname": d.get("nickname"),
                "speech_count": d.get("speech_count"),
                "threshold": d.get("threshold"), "ts": time.time()}
        if d["decision"] == "would_send":
            item["text_preview"] = d.get("text")
            res = await _le_autodm_send(rc.mgr, acct_id, d)
            item["decision"] = res["decision"]
            item["reason"] = res["reason"]
        else:
            item["decision"] = "skipped"
            item["reason"] = d.get("reason")
        try:
            await st.write_autodm_log(item)
        except Exception:                                   # noqa: BLE001
            pass
        logs.append(item)
    return logs


# ------------------------------------------------------------------ 引擎心跳
async def _le_room_tick(item: Dict[str, Any]) -> Dict[str, Any]:
    mgr, rc = item["mgr"], item["rc"]
    account_id, room_id = str(item["account_id"] or ""), str(item["room_id"])
    st = _h()._store()
    memo = _h()._LE_STATE["rooms"].setdefault(
        room_id, {"room_id": room_id, "account_id": account_id})
    now = time.time()
    live_now = rc.room_status in (None, 2)
    # ---- R5 礼物流水 (任何状态都收, 断点游标续扫)
    if bool(_h()._le_cfg("gifts").get("enabled", True)):
        try:
            catalog = await rc.gift_catalog()
            if not (catalog or {}).get("trigger_word_map"):
                catalog = None
            res = await _h().livemod.gift_ingest_scan(
                st, room_id, account_id, catalog,
                max_rows=int(_h()._le_cfg("engine").get(
                    "gift_ingest_max_rows") or 400))
            memo.update(gift_ts=now, gift_last=res)
        except Exception as exc:                            # noqa: BLE001
            memo["err_gift"] = "%s: %s" % (type(exc).__name__, str(exc)[:160])
    if not live_now:
        return {"room_id": room_id, "live_now": False}
    # ---- R7 房管阵容 (长周期刷新)
    ecfg = _h()._le_cfg("engine")
    if now - float(memo.get("mod_ts") or 0.0) >= \
            float(ecfg.get("moderators_refresh_s") or 300.0):
        try:
            wa = await _h()._le_wa(mgr)
            res = await _h()._le_refresh_moderators(room_id, account_id, wa=wa)
            memo.update(mod_ts=now, mod_last=res)
        except Exception as exc:                            # noqa: BLE001
            memo["err_mod"] = "%s: %s" % (type(exc).__name__, str(exc)[:160])
    # ---- R9 福袋资格
    if rc.lottery_id:
        if now - float(memo.get("lot_ts") or 0.0) >= \
                float(_h()._le_cfg("lottery").get("interval_s") or 60.0):
            memo["lot_ts"] = now
            try:
                memo["lot_last"] = await _le_lottery_step(rc, account_id)
            except Exception as exc:                        # noqa: BLE001
                memo["err_lot"] = "%s: %s" % (type(exc).__name__, str(exc)[:160])
    # ---- R1 自动私信
    acfg = _h()._le_cfg_effective("autodm")
    if acfg.get("enabled") and not bool(acfg.get("dry_run", True)):
        if now - float(memo.get("adm_ts") or 0.0) >= 15.0:
            memo["adm_ts"] = now
            try:
                logs = await _le_autodm_step(rc, account_id, acfg)
                memo.update(adm_last={"logged": len(logs), "ts": now})
                if logs:
                    memo["adm_logs"] = logs[-5:]
            except Exception as exc:                        # noqa: BLE001
                memo["err_adm"] = "%s: %s" % (type(exc).__name__, str(exc)[:160])
    return {"room_id": room_id}


async def _le_engine_loop() -> None:
    while True:
        t0 = time.time()
        try:
            for item in _h()._le_managers_rooms():
                await _le_room_tick(item)
        except asyncio.CancelledError:
            raise
        except Exception as exc:                            # noqa: BLE001
            _h()._LE_STATE["last_error"] = "%s: %s" % (
                type(exc).__name__, str(exc)[:200])
        _h()._LE_STATE["ticks"] = int(_h()._LE_STATE.get("ticks") or 0) + 1
        _h()._LE_STATE["last_tick"] = time.time()
        # 子步骤异常已各自捕获, 心跳间隔按配置, 5-120s 之间兜底
        try:
            await asyncio.sleep(max(3.0, min(
                float(_h()._le_cfg("engine").get("interval_s") or 10.0), 120.0)))
        except asyncio.CancelledError:
            raise

