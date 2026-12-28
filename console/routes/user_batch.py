"""UID/抖音号解析与用户批量采集任务路由（从 console.api 抽出）。"""
from __future__ import annotations

import asyncio
import json
import re
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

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
    "_SEC_UID_PREFIX",
    "_BARE_IDENT_RE",
    "_UID_MAP_FILE",
    "_uid_map_path",
    "_load_uid_map",
    "_save_uid_map",
    "_resolve_target",
    "user_resolve",
    "user_profile",
    "creator_history_api",
    "user_posts",
    "user_favorites",
    "user_mixes",
    "_UB_MAX_ITEMS",
    "_UB_TERMINAL",
    "UbItemIn",
    "UbTaskIn",
    "UbTasksIn",
    "_ub_item_state",
    "_ub_posts_diff",
    "_ub_task_state",
    "_ub_flatten",
    "_ub_out",
    "user_batch_tasks_upsert",
    "user_batch_tasks_query",
    "user_batch_task_items",
]

# ---------------------------------------------- UID / 抖音号 -> sec_uid 解析
_SEC_UID_PREFIX = "MS4wLjAB"
_BARE_IDENT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._\-]{0,63}$")
_UID_MAP_FILE = "creator_uid_map.json"


def _uid_map_path() -> str:
    base = Path(_h()._state.get("_data_dir") or "console/data").resolve()
    return str(base / _UID_MAP_FILE)


def _load_uid_map() -> Dict[str, str]:
    """ident -> sec_uid 缓存（内存优先, 首次从 data/creator_uid_map.json 载入）。"""
    m = _h()._state.get("_uid_map")
    if m is not None:
        return m
    m: Dict[str, str] = {}
    try:
        with open(_uid_map_path(), "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            m = {str(k): str(v) for k, v in data.items()
                 if isinstance(k, str) and isinstance(v, str)}
    except Exception:                                       # noqa: BLE001
        m = {}
    _h()._state["_uid_map"] = m
    return m


def _save_uid_map(m: Dict[str, str]) -> None:
    """落盘到 data/creator_uid_map.json（失败静默, 不影响主链路）。"""
    try:
        p = Path(_uid_map_path())
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "w", encoding="utf-8") as f:
            json.dump(m, f, ensure_ascii=False, indent=2)
    except Exception:                                       # noqa: BLE001
        pass


async def _resolve_target(target: str, ac: Any = None) -> str:
    """归一化 target：纯数字 UID / 抖音号 -> sec_uid。

    * 裸 sec_uid / 链接（含短链）原样返回，交给下游统一识别层；
    * 裸标识符（数字 UID / unique_id / short_id）优先走内存+文件缓存，
      未命中复用 ``routes.creator_insights`` 的本地反查
      （user_profiles / library_items / im_conversations，零外网）；
    * 本地把该数字记成作品 ID -> 422 明确拒绝；本地无记录 -> 422。
    协议层当前没有可靠的用户搜索端点（与 creator_insights 的结论一致），
    因此不做外网搜索，失败一律返回明确的 4xx。
    """
    t = (target or "").strip()
    if not t:
        raise HTTPException(status_code=422, detail="target 不能为空")
    if (t.startswith(_SEC_UID_PREFIX) or "://" in t
            or re.match(r"^(?:www\.|v\.)douyin\.com/", t, re.I)):
        return t
    if not _BARE_IDENT_RE.match(t):
        return t                                            # 其他形态交下游
    cached = _load_uid_map().get(t)
    if cached:
        return cached
    from ..routes.creator_insights import (_is_known_aweme_id,
                                          _local_identity,
                                          MSG_IS_AWEME, MSG_NO_HISTORY)
    try:
        store = _h()._store()
    except Exception:                                       # noqa: BLE001
        store = None
    hit = _local_identity(store, t)
    if hit and hit.get("sec_uid"):
        sec = str(hit["sec_uid"])
        _load_uid_map()[t] = sec
        _save_uid_map(_h()._state.get("_uid_map") or {})
        return sec
    if store is not None and _is_known_aweme_id(store, t):
        raise HTTPException(status_code=422, detail=MSG_IS_AWEME)
    raise HTTPException(status_code=422, detail=MSG_NO_HISTORY)


@router.get("/api/user/resolve")
async def user_resolve(target: str, account_id: Optional[str] = None) -> Dict[str, Any]:
    """身份解析: 支持 sec_uid / 作品id / 短链 / 用户主页链接。"""
    ac, _c, _a = await _h()._aw(account_id)
    try:
        out = await ac.resolve(target)
    except Exception as e:                                # noqa: BLE001
        raise HTTPException(status_code=400, detail="%s: %s" % (type(e).__name__, e))
    if isinstance(out, dict):
        out.update(_h()._resolve_diag(target, resp=out))
        return {"ok": True, **out}
    return {"ok": True, "result": out, **_h()._resolve_diag(target, resp=out)}


def _resolve_route_owner() -> Tuple[str, bool]:
    """HTTP 请求中严格要求已登录租户（匿名一律 401）；仅无 HTTP 请求链且未设 ContextVar 的离线直调放行。"""
    from ..auth import current_user_var as _cuv, in_http_request_var as _ihrv
    owner_id, is_admin = _h()._tenant_scope()
    if owner_id:
        return owner_id, is_admin
    if _cuv.get() is not None or _ihrv.get():
        raise HTTPException(status_code=401, detail="需要登录")
    return "", True


@router.get("/api/user/profile")
async def user_profile(target: str, account_id: Optional[str] = None) -> Dict[str, Any]:
    """用户主页档案 (昵称/粉丝/获赞/作品数/IP 属地)。

    target 支持: sec_uid / 主页链接 / 短链 / **纯数字 UID / 抖音号**
    （后者经 ``_resolve_target`` 本地反查+缓存解析成 sec_uid）。
    """
    owner_id, _is_admin = _resolve_route_owner()
    ac, _c, _a = await _h()._aw(account_id)
    target = await _resolve_target(target, ac)
    try:
        out = await ac.profile_batch(target)
    except Exception as e:                                # noqa: BLE001
        raise HTTPException(status_code=400, detail="%s: %s" % (type(e).__name__, e))
    try:
        ident = out.get("identity") or {}
        prof = out.get("profile") or {}
        if ident.get("sec_uid"):
            payload = dict(out)
            payload.setdefault("upstream_status",
                               out.get("upstream_status") or "ok")
            payload.setdefault("reason_code", out.get("reason_code"))
            payload.setdefault("aweme_count_known",
                               out.get("aweme_count") is not None)
            await _h()._store().library_upsert(
                "user", str(ident["sec_uid"]),
                str(prof.get("nickname") or ""), payload, "user_batch")
    except Exception:
        pass
    if isinstance(out, dict):
        out.update(_h()._resolve_diag(target, resp=out))
    # P1: append-only 历史快照（失败静默, 绝不影响档案主链路）
    try:
        from .. import creator_history
        creator_history.record_from_profile(out, source="profile", owner_id=owner_id)
    except Exception:                                       # noqa: BLE001
        pass
    return out


@router.get("/api/creator/history")
async def creator_history_api(target: str) -> Dict[str, Any]:
    owner_id, _is_admin = _h()._tenant_scope()
    if not owner_id:
        raise HTTPException(status_code=401, detail="需要登录")
    """博主历史快照（append-only JSONL）+ follower 增长差分。

    ``target`` 应为 sec_uid（纯数字 UID / 抖音号同样支持：先经
    ``_resolve_target`` 本地反查解析成 sec_uid）。快照在每次
    /api/user/profile 与作品列表拉取成功后自动落盘。
    """
    sec_uid = await _resolve_target(target)
    from .. import creator_history
    return {"ok": True, **creator_history.history_with_diffs(sec_uid, owner_id=owner_id)}


@router.get("/api/user/posts")
async def user_posts(target: str, max_items: int = 100, page_size: int = 24,
                     resume: bool = True, with_items: bool = False,
                     account_id: Optional[str] = None) -> Dict[str, Any]:
    """全部作品 (视频+图文), 游标落库可断点续采。"""
    owner_id, _is_admin = _resolve_route_owner()
    _flim = _h()._require_feature("batch_scrape", count=max_items)
    if _flim.get("batch_max_items"):
        max_items = min(max_items, int(_flim["batch_max_items"]))
    ac, _c, _a = await _h()._aw(account_id)
    try:
        ident = await ac.resolve(target)
    except Exception as e:                                # noqa: BLE001
        raise HTTPException(status_code=400, detail="解析用户失败: %s: %s"
                            % (type(e).__name__, e))
    r = await ac.posts_batch(ident["sec_uid"], max_items=max_items,
                             page_size=page_size, resume=resume)
    if with_items:
        slimmed = [_h().awamod.slim_aweme(x) for x in (r.get("items") or [])]
        r["items"] = slimmed
        try:
            await _h()._store().library_upsert_many(
                "post",
                [{"item_id": x.get("aweme_id"), "title": x.get("desc") or "",
                  "payload": x} for x in slimmed],
                "user_batch")
        except Exception:
            pass
    else:
        r.pop("items", None)
        r["items"] = []
    r["identity"] = ident
    # P1: 作品拉取成功也落一条轻量历史快照（identity 含 slim 字段）
    try:
        from .. import creator_history
        creator_history.record_from_identity(ident, source="posts", owner_id=owner_id)
    except Exception:                                       # noqa: BLE001
        pass
    r.update(_h()._resolve_diag(target, resp=r))
    return r


@router.get("/api/user/favorites")
async def user_favorites(target: str, max_items: int = 100,
                         page_size: int = 18, resume: bool = True,
                         with_items: bool = False,
                         account_id: Optional[str] = None) -> Dict[str, Any]:
    """喜欢/收藏 (私密号可能为空)。with_items=true 时返回作品列表。"""
    ac, _c, _a = await _h()._aw(account_id)
    try:
        ident = await ac.resolve(target)
    except Exception as e:                                # noqa: BLE001
        raise HTTPException(status_code=400, detail="解析用户失败: %s: %s"
                            % (type(e).__name__, e))
    r = await ac.favorites_batch(ident["sec_uid"], max_items=max_items,
                                 page_size=page_size, resume=resume)
    if with_items:
        slimmed = [_h().awamod.slim_aweme(x) for x in (r.get("items") or [])]
        r["items"] = slimmed
        try:
            await _h()._store().library_upsert_many(
                "favorite",
                [{"item_id": x.get("aweme_id"), "title": x.get("desc") or "",
                  "payload": x} for x in slimmed],
                "user_batch")
        except Exception:
            pass
    else:
        r["items"] = []
    r["identity"] = ident
    r.update(_h()._resolve_diag(target, resp=r))
    return r


@router.get("/api/user/mixes")
async def user_mixes(target: str, account_id: Optional[str] = None) -> Dict[str, Any]:
    ac, _c, _a = await _h()._aw(account_id)
    try:
        ident = await ac.resolve(target)
        mx = await ac.mixes(ident["sec_uid"])
    except Exception as e:                                # noqa: BLE001
        raise HTTPException(status_code=400, detail="解析用户失败: %s: %s"
                            % (type(e).__name__, e))
    mixes = [{"mix_id": m.get("mix_id"), "name": m.get("mix_name"),
              "cover": (((m.get("cover") or {}).get("url_list")) or [None])[0],
              "video_count": (m.get("statis") or {}).get("video_cnt_disp")
              or m.get("statis_vv_stc")} for m in mx]
    try:
        await _h()._store().library_upsert_many(
            "mix",
            [{"item_id": x.get("mix_id"), "title": x.get("name") or "",
              "payload": {**x, "sec_uid": ident["sec_uid"]}} for x in mixes],
            "user_batch")
    except Exception:
        pass
    return {"sec_uid": ident["sec_uid"], "count": len(mixes), "mixes": mixes,
            **_h()._resolve_diag(target, resp={"mixes": mixes})}


# ------------------------------------------------- 用户批量采集结果（只读本地）
_UB_MAX_ITEMS = 100
_UB_TERMINAL = ("done", "partial", "failed")


class UbItemIn(BaseModel):
    """单个分类的采集结果（前端 collectOne 上报）。"""
    state: Optional[str] = None
    count: Optional[int] = None
    claimed: Optional[int] = None
    done: Optional[bool] = None
    total_known: Optional[int] = None
    truncated: Optional[bool] = None
    error: Optional[str] = None
    items: List[str] = Field(default_factory=list)


class UbTaskIn(BaseModel):
    task_id: str = ""
    batch_id: str = ""
    target: str = ""
    sec_uid: Optional[str] = None
    nickname: Optional[str] = None
    display_id: Optional[str] = None
    state: str = "running"
    started_at: Optional[float] = None
    finished_at: Optional[float] = None
    elapsed_ms: Optional[int] = None
    posts: Optional[UbItemIn] = None
    favorite: Optional[UbItemIn] = None
    mix: Optional[UbItemIn] = None


class UbTasksIn(BaseModel):
    tasks: List[UbTaskIn] = Field(default_factory=list)


def _ub_item_state(resp: Optional[UbItemIn], kind: str = "posts"
                   ) -> Dict[str, Any]:
    """三态判定（design 2.2.3(2)）：0 与「未采集」永不混同。"""
    if resp is None:
        return {"state": "not_collected", "count": None, "error": "",
                "items": [], "truncated": False}
    items = [str(x) for x in (resp.items or []) if str(x).strip()]
    n = len(items)
    err = (resp.error or "").strip()
    declared = str(resp.state or "").strip()
    if declared == "failed":
        return {"state": "failed", "count": None, "error": err or "请求失败",
                "items": items, "truncated": False}
    if err and n == 0:
        return {"state": "not_collected", "count": None, "error": err,
                "items": items, "truncated": False}
    if err:
        return {"state": "collected", "count": n, "error": err,
                "items": items, "truncated": kind == "mix" and n >= 20}
    if n == 0:
        return {"state": "empty", "count": 0, "error": "", "items": [],
                "truncated": False}
    return {"state": "collected", "count": n, "error": "",
            "items": items, "truncated": kind == "mix" and n >= 20}


def _ub_posts_diff(posts: Dict[str, Any], claimed: Optional[int],
                   done: Optional[bool]) -> Dict[str, Any]:
    """差额归因（design 2.2.3(3)）：优先级自上而下命中即停。"""
    state = posts["state"]
    n = posts["count"]
    err = posts["error"]
    if state in ("failed", "not_collected"):
        return {"diff": "not_comparable", "limit_hit": False, "over": False}
    if claimed is None:
        return {"diff": "not_comparable", "limit_hit": False, "over": False}
    if n is not None and n >= _UB_MAX_ITEMS:
        return {"diff": "reached_limit", "limit_hit": True, "over": False}
    if n is not None and n < claimed and err:
        return {"diff": "mid_error", "limit_hit": False, "over": False}
    if n is not None and n < claimed and not err and done:
        return {"diff": "no_more_pages", "limit_hit": False, "over": False}
    if n is not None and n < claimed and not done:
        return {"diff": "unexplained", "limit_hit": False, "over": False}
    if n is not None and n > claimed:
        return {"diff": "unexplained", "limit_hit": False, "over": True}
    return {"diff": None, "limit_hit": False, "over": False}


def _ub_task_state(sec_uid: Optional[str], posts: Dict[str, Any],
                   fav: Dict[str, Any], mix: Dict[str, Any],
                   diff: Optional[str]) -> str:
    """任务状态机（design 2.2.3(1)）：完成 ≠ 完整。"""
    if not str(sec_uid or "").strip():
        return "failed"
    states = [posts["state"], fav["state"], mix["state"]]
    if all(s == "failed" for s in states):
        return "failed"
    if any(s in ("not_collected", "failed") for s in states):
        return "partial"
    if posts["error"] or fav["error"] or mix["error"]:
        return "partial"
    if diff in ("mid_error", "unexplained"):
        return "partial"
    return "done"


def _ub_flatten(t: UbTaskIn, account_id: str, now: float
                ) -> Tuple[Dict[str, Any], Dict[str, List[str]]]:
    """把上报项展开成落库行 + 明细集合。"""
    state = str(t.state or "running")
    if state not in ("running", "done", "partial", "failed"):
        raise ValueError("state")
    row: Dict[str, Any] = {
        "task_id": str(t.task_id).strip(), "batch_id": str(t.batch_id or ""),
        "account_id": account_id, "target": str(t.target or ""),
        "sec_uid": t.sec_uid, "nickname": t.nickname, "display_id": t.display_id,
        "state": "running" if state == "running" else state,
        "started_at": float(t.started_at or now),
        "finished_at": float(t.finished_at) if t.finished_at else None,
        "elapsed_ms": t.elapsed_ms,
    }
    if state not in _UB_TERMINAL:
        return row, {}
    posts = _ub_item_state(t.posts, "posts")
    fav = _ub_item_state(t.favorite, "favorite")
    mix = _ub_item_state(t.mix, "mix")
    claimed = t.posts.claimed if t.posts is not None else None
    done = t.posts.done if t.posts is not None else None
    d = _ub_posts_diff(posts, claimed, done)
    row.update({
        "state": _ub_task_state(t.sec_uid, posts, fav, mix, d["diff"]),
        "posts_state": posts["state"], "posts_count": posts["count"],
        "posts_claimed": claimed, "posts_diff": d["diff"],
        "posts_limit_hit": d["limit_hit"], "over_claimed": d["over"],
        "fav_state": fav["state"], "fav_count": fav["count"],
        "mix_state": mix["state"], "mix_count": mix["count"],
        "mix_truncated": mix["truncated"],
        "err_posts": posts["error"] or None, "err_fav": fav["error"] or None,
        "err_mix": mix["error"] or None,
        "finished_at": float(t.finished_at or now),
        "elapsed_ms": t.elapsed_ms or int(max(0, (now - row["started_at"])) * 1000),
    })
    if row["state"] == "failed" and not str(t.sec_uid or "").strip():
        items: Dict[str, List[str]] = {}
    else:
        items = {"post": posts["items"], "favorite": fav["items"],
                 "mix": mix["items"]}
    return row, items


def _ub_out(row: Dict[str, Any]) -> Dict[str, Any]:
    """对外规范化结构（POST 响应与 GET tasks[] 完全同构）。"""
    keys = ("task_id", "batch_id", "target", "sec_uid", "nickname",
            "display_id", "state", "posts_state", "posts_count",
            "posts_claimed", "posts_diff", "posts_limit_hit", "over_claimed",
            "fav_state", "fav_count", "mix_state", "mix_count",
            "mix_truncated", "err_posts", "err_fav", "err_mix", "err",
            "elapsed_ms", "started_at", "finished_at")
    out = {k: row.get(k) for k in keys}
    for k in ("posts_limit_hit", "over_claimed", "mix_truncated"):
        out[k] = bool(out.get(k))
    if row.get("legacy"):
        out["legacy"] = True
        out["legacy_note"] = row.get("legacy_note")
    return out


@router.post("/api/user/batch/tasks")
async def user_batch_tasks_upsert(b: UbTasksIn,
                                  account_id: Optional[str] = None
                                  ) -> Dict[str, Any]:
    """任务快照上报：只写本地 SQLite，零上游请求。"""
    _h()._require_feature("batch_scrape")
    if not b.tasks:
        raise HTTPException(status_code=400, detail="tasks 不能为空")
    acc = str(account_id or "")
    now = time.time()
    st = _h()._store()
    written = 0
    conflicts: List[str] = []
    skipped: List[Dict[str, Any]] = []
    for t in b.tasks:
        tid = str(t.task_id or "").strip()
        if not tid:
            raise HTTPException(status_code=400, detail="task_id 不能为空")
        try:
            row, items = _ub_flatten(t, acc, now)
        except ValueError:
            raise HTTPException(status_code=400, detail="state 非法")
        for ids in items.values():
            if len(ids) > 3000:
                raise HTTPException(status_code=413,
                                    detail="items 超过 3000 条")
        try:
            res = await asyncio.to_thread(st.user_batch_put, row, items)
        except Exception as exc:                            # noqa: BLE001
            skipped.append({"task_id": tid, "reason": str(exc)[:160]})
            continue
        if res.get("conflict"):
            conflicts.append(tid)
            continue
        if res.get("ok"):
            written += 1
        else:
            skipped.append({"task_id": tid,
                            "reason": str(res.get("reason") or "写入失败")})
    out_rows = []
    seen: List[str] = []
    for t in b.tasks:
        tid = str(t.task_id or "").strip()
        if tid in seen:
            continue
        seen.append(tid)
        got = await asyncio.to_thread(st.user_batch_task_get, tid)
        if got:
            out_rows.append(_ub_out(got))
    term_rows = [r for r in out_rows if r.get("state") in _UB_TERMINAL]
    if term_rows and written > 0:
        done_cnt = sum(1 for r in term_rows if r.get("state") == "done")
        partial_cnt = sum(1 for r in term_rows if r.get("state") == "partial")
        failed_cnt = sum(1 for r in term_rows if r.get("state") == "failed")
        try:
            owner_id = str(_h()._tenant_scope()[0] or "")
        except Exception:
            owner_id = ""
        if failed_cnt > 0 and done_cnt == 0 and partial_cnt == 0:
            lvl, title = "error", "用户批量采集任务失败"
        elif failed_cnt > 0 or partial_cnt > 0:
            lvl, title = "warn", "用户批量采集完成（含部分/失败）"
        else:
            lvl, title = "success", "用户批量采集任务完成"
        _notify(
            owner_id,
            lvl,
            "parse_collect",
            title,
            "上报终态 %d 条：完成 %d，部分 %d，失败 %d" % (
                len(term_rows), done_cnt, partial_cnt, failed_cnt),
            payload={"account_id": acc, "written": written,
                     "done": done_cnt, "partial": partial_cnt, "failed": failed_cnt},
        )
    return {"ok": True, "written": written, "conflicts": conflicts,
            "skipped": skipped, "tasks": out_rows}


@router.get("/api/user/batch/tasks")
async def user_batch_tasks_query(task_id: str = "", sec_uid: str = "",
                                hours: float = 0, batch_id: str = "",
                                state: str = "", limit: int = 100,
                                offset: int = 0, include_legacy: int = 1,
                                account_id: Optional[str] = None
                                ) -> Dict[str, Any]:
    """结果列表查询：仅终态入列，纯本地只读。"""
    if hours < 0:
        raise HTTPException(status_code=400, detail="hours 不能为负")
    if limit <= 0 or limit > 1000:
        raise HTTPException(status_code=400, detail="limit 需在 1..1000")
    if offset < 0:
        raise HTTPException(status_code=400, detail="offset 不能为负")
    if state and state not in _UB_TERMINAL:
        raise HTTPException(status_code=400, detail="state 非法")
    from ..auth import current_user_var as _cuv, in_http_request_var as _ihrv
    st = _h()._store()
    owner_id, is_admin = _h()._tenant_scope()
    enforced = (_cuv.get() is not None) or _ihrv.get()
    acc = str(account_id or "").strip()
    if acc and enforced and not is_admin:
        _h()._account_or_409(acc)
    elif not acc and enforced and not is_admin:
        # 非管理员无 account_id 时仅允许看到自己名下账号的任务；无任何账号直接返回空集，绝不落入全表/legacy 扫描
        owned_ids = [a.account_id for a in _h().store().list(owner_id=owner_id, is_admin=False)]
        if not owned_ids:
            return {"ok": True, "account_scoped": False, "count": 0,
                    "total": 0, "limit": int(limit), "offset": int(offset),
                    "running_excluded": 0, "legacy": False,
                    "legacy_unscoped": False, "tasks": []}
    res = await asyncio.to_thread(
        st.user_batch_tasks_list, acc or None, task_id, sec_uid, batch_id,
        float(hours), [state] if state else None, int(limit), int(offset))
    rows = list(res.get("rows") or [])
    # include_legacy: 仅管理员（或无 HTTP 上下文的内部调用）允许扫描未归属账号的历史存量行，非管理员严格隔离
    legacy_used = False
    legacy_unscoped = False
    can_legacy = (is_admin or not enforced) and bool(include_legacy) and (not acc or include_legacy == 2)
    if not rows and can_legacy and not task_id and not sec_uid:
        legacy = await asyncio.to_thread(st.user_batch_legacy_scan, int(limit))
        rows = list(legacy)
        legacy_used = bool(rows)
        legacy_unscoped = legacy_used and bool(acc)
    out_rows: List[Dict[str, Any]] = []
    for r in rows:
        item = _ub_out(r)
        if legacy_unscoped:
            item["legacy_unscoped"] = True
        out_rows.append(item)
    return {"ok": True, "account_scoped": bool(acc), "count": len(rows),
            "total": int(res.get("total") or len(rows)),
            "limit": int(limit), "offset": int(offset),
            "running_excluded": int(res.get("running_excluded") or 0),
            "legacy": legacy_used,
            "legacy_unscoped": legacy_unscoped,
            "tasks": out_rows}


@router.get("/api/user/batch/tasks/{task_id}/items")
async def user_batch_task_items(task_id: str, kind: str, limit: int = 50,
                                offset: int = 0,
                                account_id: Optional[str] = None,
                                request: Request = None
                                ) -> Dict[str, Any]:
    """结果明细查询：计数先取快照，正文 join library_items。"""
    if kind not in ("post", "favorite", "mix"):
        raise HTTPException(status_code=400, detail="kind 非法")
    if limit <= 0 or limit > 200:
        raise HTTPException(status_code=400, detail="limit 需在 1..200")
    if offset < 0:
        raise HTTPException(status_code=400, detail="offset 不能为负")
    tid = str(task_id or "")
    if tid.startswith("legacy:"):
        return {"ok": True, "task_id": tid, "kind": kind,
                "snapshot_count": None, "total": 0, "count": 0,
                "limit": int(limit), "offset": int(offset), "missing": 0,
                "items": [], "legacy": True}
    st = _h()._store()
    task = await asyncio.to_thread(st.user_batch_task_get, tid)
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")
    acc = str(account_id or "")
    owner = str(task.get("account_id") or "")
    # SEC-34: 严格校验任务归属与当前用户租户权限，防止省略 account_id 时的跨租户越权
    if owner and request is not None:
        _h()._verify_account_owner(owner, request)
    if owner and acc and owner != acc:
        raise HTTPException(status_code=403, detail="无权访问该任务")
    col = {"post": "posts_count", "favorite": "fav_count",
           "mix": "mix_count"}[kind]
    res = await asyncio.to_thread(st.user_batch_items, tid, kind,
                                  int(limit), int(offset))
    items = list(res.get("items") or [])
    return {"ok": True, "task_id": tid, "kind": kind,
            "snapshot_count": task.get(col),
            "total": int(res.get("total") or 0), "count": len(items),
            "limit": int(limit), "offset": int(offset),
            "missing": int(res.get("missing") or 0), "items": items}

