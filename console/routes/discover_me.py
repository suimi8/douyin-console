"""发现推荐流、搜索、热搜、作品详情与我的内容/能力探针路由（从 console.api 抽出）。"""
from __future__ import annotations

import asyncio
import logging
from collections import OrderedDict
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException, Request

router = APIRouter()


def _h():
    """Run-time host module lookup so monkeypatch on console.api stays effective."""
    from .. import api as _api
    return _api

__all__ = [
    "_FEED_CACHE",
    "_FEED_CACHE_MAX",
    "_FEED_CACHE_TTL",
    "feed",
    "search",
    "hot_search",
    "aweme_comments",
    "me_identity",
    "me_content",
    "capability_live",
    "capability_probe_run",
    "me_cached",
]

_FEED_CACHE: "OrderedDict[str, Any]" = OrderedDict()
_FEED_CACHE_MAX = 256
_FEED_CACHE_TTL = 45.0


@router.get("/api/feed")
async def feed(n: int = 16, rounds: int = 2,
               account_id: Optional[str] = None) -> Dict[str, Any]:
    """推荐流 (含轻量前置缓存与异常自愈，秒级响应)。"""
    import time as _t
    target = max(4, min(int(n) or 16, 200))
    if account_id:
        peeked = _h()._peek_account(account_id)
        plat = _h()._account_platform(peeked)
        if plat != "douyin":
            return {
                "count": 0,
                "items": [],
                "rounds": 0,
                "requested": target,
                "platform": plat,
                "unsupported_platform": True,
                "hint": f"当前账号为{_h()._platform_label(plat)}平台账号，抖音推荐流仅支持抖音账号。",
            }
    try:
        ac, _c, _a = await _h()._aw(account_id)
    except HTTPException as exc:
        if exc.status_code == 403:
            raise
        import logging
        logging.getLogger("douyin.feed").warning("Feed _aw init failed: %s", exc.detail)
        return {"count": 0, "items": [], "rounds": 0, "requested": n, "hint": str(exc.detail)}
    except Exception as e:
        import logging
        logging.getLogger("douyin.feed").warning("Feed _aw init failed: %s", e)
        return {"count": 0, "items": [], "rounds": 0, "requested": n, "hint": str(e)}

    cache_key = f"{getattr(_a, 'owner_id', 'admin')}:{_a.account_id}:{target}"
    now = _t.time()
    cached = _FEED_CACHE.get(cache_key)
    if cached and (now - cached.get("ts", 0) < _FEED_CACHE_TTL) and cached.get("items"):
        _FEED_CACHE.move_to_end(cache_key)
        return {
            "count": len(cached["items"]),
            "items": cached["items"],
            "rounds": cached.get("rounds", 1),
            "requested": target,
            "cached": True
        }

    # 控制在 1~2 轮，首轮拿到即走，消除无意义的 16s 超长等待
    max_rounds = min(max(int(rounds) or 1, 1), 3)
    got: List[Dict[str, Any]] = []
    used_rounds = 0
    try:
        for _ in range(max_rounds):
            try:
                r = await ac.feed_batch(n=max(6, target - len(got)), rounds=1)
                used_rounds += 1
                batch_items = r.get("items") or []
                got.extend(batch_items)
                if len(got) >= target or len(batch_items) == 0:
                    break
            except Exception as loop_e:
                import logging
                logging.getLogger("douyin.feed").warning("Feed loop error: %s", loop_e)
                break
            await asyncio.sleep(0.3)
    except Exception as exc:
        import logging
        logging.getLogger("douyin.feed").warning("Feed outer error: %s", exc)

    seen = set()
    uniq = []
    for a in got:
        aid = str(a.get("aweme_id") or "")
        if aid and aid in seen:
            continue
        seen.add(aid)
        uniq.append(a)
    items = [_h().awamod.slim_aweme(a) for a in uniq][:200]
    out = {"count": len(items), "items": items,
           "rounds": used_rounds, "requested": target}
    if items:
        now = _t.time()
        expired = [k for k, v in _FEED_CACHE.items() if now - v.get("ts", 0) >= _FEED_CACHE_TTL]
        for k in expired:
            _FEED_CACHE.pop(k, None)
        _FEED_CACHE[cache_key] = {"ts": now, "items": items, "rounds": used_rounds}
        _FEED_CACHE.move_to_end(cache_key)
        while len(_FEED_CACHE) > _FEED_CACHE_MAX:
            _FEED_CACHE.popitem(last=False)
    return out


@router.get("/api/search")
async def search(keyword: str, n: int = 30, rounds: int = 2,
                 account_id: Optional[str] = None) -> Dict[str, Any]:
    """搜索。

    任务 8 (2026-10-20): ``nil_info=verify_check`` = 抖音对本账号/本 IP
    要求二次验证 (风控), 不是参数错。之前直接把空结果丢给 UI。
    现在: 未显式指定账号时, 自动用**其它已启用账号**各重试一次 (最多 2
    个); 全都被 verify_check 拦下时如实说明 —— 这时唯一出路是换 IP/
    走浏览器通道, 不再暗示是关键词问题。
    """
    if account_id:
        peeked = _h()._peek_account(account_id)
        plat = _h()._account_platform(peeked)
        if plat != "douyin":
            return {
                "keyword": keyword,
                "count": 0,
                "items": [],
                "platform": plat,
                "unsupported_platform": True,
                "accounts_tried": [],
                "hint": f"当前账号为{_h()._platform_label(plat)}平台账号，抖音关键词搜索仅支持抖音账号。",
            }
    ac, _c, _a = await _h()._aw(account_id)
    r = await ac.search_batch(keyword, n=n, rounds=rounds)
    tried: List[str] = [str(_a.account_id)]
    nil_info = r.get("nil_info")
    if (not (r.get("items") or [])) and nil_info in ("verify_check",) \
            and account_id in (None, ""):
        others = [a.account_id for a in _h().store().list()
                  if bool(a.enabled)
                  and _h()._account_platform(a) == "douyin"
                  and str(a.account_id) != str(_a.account_id)]
        for other in others[:2]:
            try:
                ac2, _c2, a2 = await _h()._aw(other)
                r2 = await ac2.search_batch(keyword, n=n, rounds=1)
            except Exception:                              # noqa: BLE001
                continue
            tried.append(str(getattr(a2, "account_id", other)))
            if r2.get("items"):
                r = {**r2, "failover": True}
                nil_info = None
                break
            nil_info = r2.get("nil_info") or nil_info
    items = [_h().awamod.slim_aweme(a) for a in r["items"]][:200]
    out: Dict[str, Any] = {"keyword": keyword, "count": len(items), "items": items,
                           "status_code": r.get("status_code"),
                           "nil_info": r.get("nil_info") or nil_info,
                           "accounts_tried": tried}
    if not items:
        if r.get("status_code") not in (0, None):
            out["hint"] = ("搜索失败：抖音返回 status_code=%s，可能触发风控/需要验证"
                           % r.get("status_code"))
        elif nil_info == "verify_check":
            out["verify_check"] = True
            out["need_verify"] = True
            out["hint"] = (
                "抖音对本环境要求安全验证（verify_check），触发平台滑块/验证码风控。"
                "请点击下方「手动过滑块验证」完成拼图，验证通过后系统将自动恢复搜索。"
            )
        elif nil_info:
            out["hint"] = ("搜索返回空：抖音要求二次验证（%s），换账号/换 IP 或稍后再试；"
                           "热榜与推荐流不受影响" % nil_info)
        else:
            out["hint"] = "没有搜到结果，换个关键词试试"
    return out


@router.get("/api/hot_search")
async def hot_search(account_id: Optional[str] = None) -> Dict[str, Any]:
    if account_id:
        peeked = _h()._peek_account(account_id)
        plat = _h()._account_platform(peeked)
        if plat != "douyin":
            return {
                "ok": True,
                "account_id": peeked.account_id,
                "platform": plat,
                "word_list": [],
                "items": [],
                "count": 0,
                "unsupported_platform": True,
                "hint": f"当前账号为{_h()._platform_label(plat)}平台账号，抖音热搜榜仅支持抖音账号。",
            }
    r = await (await _h()._aw(account_id))[0].hot_search()
    return r


@router.get("/api/aweme/comments")
async def aweme_comments(aweme_id: str, max_items: int = 100, limit: int = 20,
                         sort: str = "digg", since: Optional[int] = None,
                         account_id: Optional[str] = None) -> Dict[str, Any]:
    """评论：默认按点赞降序取前 limit 条，支持继续加载（limit 递增）。

    max_items 控制后端实际抓取量（上限 200）；limit 控制本次返回条数。
    since 为秒级时间游标：给定时只返回 create_time 严格大于它的「新评论」（轮询
    增量补拉用），同时返回 newest_time（本次抓取批次的最新 create_time，
    在按 since 过滤之前计算，游标可以一直推进）。
    """
    cap = max(1, min(int(max_items), 200))
    if account_id:
        peeked = _h()._peek_account(account_id)
        plat = _h()._account_platform(peeked)
        if plat != "douyin":
            return {
                "aweme_id": aweme_id,
                "total_fetched": 0,
                "count": 0,
                "has_more": False,
                "newest_time": 0,
                "sort": sort,
                "pages": 0,
                "cap": cap,
                "items": [],
                "platform": plat,
                "unsupported_platform": True,
                "hint": f"当前账号为{_h()._platform_label(plat)}平台账号，抖音作品评论抓取仅支持抖音账号。",
            }
    ac, _c, _a = await _h()._aw(account_id)
    want = max(1, min(int(limit), cap))
    # 只抓「本次要显示的条数」：一次抓 100 条要 6 页 × 1.5s ≈ 60s，UI 会像卡死。
    r = await ac.comments_batch(aweme_id, max_items=want)
    items = list(r.get("items") or [])
    newest_time = max((int(x.get("create_time") or 0) for x in items), default=0)
    since_v = None
    if since is not None:
        since_v = int(since)
        items = [x for x in items
                 if int(x.get("create_time") or 0) > since_v]
    if sort == "digg":
        items.sort(key=lambda x: -(int(x.get("digg_count") or 0)))
    elif sort == "time":
        items.sort(key=lambda x: -(int(x.get("create_time") or 0)))
    total = len(items)
    n = max(1, min(int(limit), 200))
    page = items[:n]
    has_more = bool(r.get("has_more")) or (want < cap and total >= want)
    return {"aweme_id": aweme_id, "total_fetched": total,
            "count": len(page), "has_more": has_more,
            "newest_time": newest_time,
            "sort": sort, "pages": r.get("pages"), "cap": cap,
            "items": [{"cid": x.get("cid"), "text": x.get("text"),
                       "digg": x.get("digg_count"),
                       "user": ((x.get("user") or {}).get("nickname")),
                       "reply_count": x.get("reply_comment_total"),
                       "create_time": x.get("create_time")}
                      for x in page]}


# ---------------- 我的内容：作品/日常/推荐/收藏/喜欢/足迹 ----------------

@router.get("/api/me/identity")
async def me_identity(account_id: Optional[str] = None,
                      refresh: bool = False) -> Dict[str, Any]:
    peeked = _h()._peek_account(account_id)
    plat = _h()._account_platform(peeked)
    if plat != "douyin":
        plat_name = _h()._platform_label(plat)
        return {
            "ok": True,
            "account_id": peeked.account_id,
            "platform": plat,
            "profile": _h()._account_basic_identity(peeked),
            "unsupported_platform": True,
            "hint": f"当前账号为{plat_name}平台账号，已返回本地同步的基础个人资料。",
        }
    ac, _c, a = await _h()._aw(peeked.account_id)
    ca = _h()._state.get("comment_ai")
    if ca is not None:
        r = await ca.identity(a.account_id, ac, refresh=refresh)
    else:
        r = await ac.self_profile()
    if r.get("ok"):
        uid = str((r.get("profile") or {}).get("uid") or "")
        if uid and str((a.sign_material or {}).get("uid") or "") != uid:
            try:
                _h().store().update(a.account_id, uid=uid)
            except Exception:
                pass
    return {"account_id": a.account_id, **r}


@router.get("/api/me/content")
async def me_content(kind: str = "posts", max_items: int = 60,
                     page_size: int = 18, account_id: Optional[str] = None
                     ) -> Dict[str, Any]:
    """登录账号自己的六类内容。

    kind: posts | daily | recommend | favorites(收藏) | likes(喜欢) | history(足迹)
    """
    peeked = _h()._peek_account(account_id)
    plat = _h()._account_platform(peeked)
    if plat != "douyin":
        kind_norm = (kind or "posts").strip().lower()
        plat_name = _h()._platform_label(plat)
        return {
            "ok": True,
            "account_id": peeked.account_id,
            "platform": plat,
            "kind": kind_norm,
            "identity": _h()._account_basic_identity(peeked),
            "count": 0,
            "items": [],
            "unsupported_platform": True,
            "hint": f"当前选中账号属于{plat_name}平台，抖音「我的内容」仅支持抖音账号；请切换至抖音账号或在对应平台工作台查看作品。",
        }
    ac, _c, a = await _h()._aw(peeked.account_id)
    ca = _h()._state.get("comment_ai")
    ident = (await ca.identity(a.account_id, ac)) if ca is not None \
        else await ac.self_profile()
    if not ident.get("ok"):
        # 登录态失效时不要直接把页面变成 409 空白：先回本地缓存，
        # 前端再显示“请重新扫码”的明确提示。缓存 key 是账号级+kind。
        kind_norm = (kind or "posts").strip().lower()
        limit = max(1, min(int(max_items or 60), 200))
        cached = _h()._store().my_content_list(a.account_id, kind_norm, limit=limit)
        return {
            "ok": False,
            "account_id": a.account_id,
            "kind": kind_norm,
            "identity": {},
            "count": len(cached),
            "items": cached,
            "cached": True,
            "hint": ident.get("hint") or "登录态可能已失效，请重新扫码登录",
            "status_code": ident.get("status_code"),
            "status_msg": ident.get("status_msg"),
        }
    prof = ident.get("profile") or {}
    sec = str(prof.get("sec_uid") or "")
    uid = str(prof.get("uid") or "")
    if uid and str((a.sign_material or {}).get("uid") or "") != uid:
        try:
            _h().store().update(a.account_id, uid=uid)
        except Exception:
            pass
    n = max(1, min(int(max_items or 60), 200))
    ps = max(1, min(int(page_size or 18), 50))
    kind = (kind or "posts").strip().lower()
    if kind == "posts":
        r = await ac.posts_batch(sec, max_items=n, page_size=ps, resume=False)
        items = [_h().awamod.slim_aweme(x) for x in (r.get("items") or [])]
        meta = {"pages": r.get("pages"), "done": r.get("done"),
                "error": r.get("error")}
    elif kind == "daily":
        r = await ac.daily_batch(sec, max_items=n, page_size=ps)
        items = [_h().awamod.slim_aweme(x) for x in (r.get("items") or [])]
        meta = {"unsupported": r.get("unsupported"), "hint": r.get("hint"),
                "error": r.get("error")}
    elif kind == "recommend":
        r = await ac.feed_batch(n=n, rounds=2)
        items = [_h().awamod.slim_aweme(x) for x in (r.get("items") or [])]
        meta = {"rounds": r.get("rounds")}
    elif kind in ("favorites", "collection", "collections"):
        r = await ac.collections_batch(max_items=n, page_size=ps)
        items = [_h().awamod.slim_aweme(x) for x in (r.get("items") or [])]
        meta = {"status_code": r.get("status_code"),
                "status_msg": r.get("status_msg"),
                "signed": r.get("signed"),
                "error": r.get("error")}
    elif kind in ("likes", "favorite"):
        r = await ac.favorites_batch(sec, max_items=n, page_size=ps,
                                     resume=False)
        items = [_h().awamod.slim_aweme(x) for x in (r.get("items") or [])]
        meta = {"pages": r.get("pages"), "done": r.get("done"),
                "error": r.get("error")}
    elif kind in ("history", "footprint", "footprints"):
        r = await ac.history_batch(max_items=n, page_size=ps)
        items = []
        for x in (r.get("items") or []):
            s = _h().awamod.slim_aweme(x)
            if x.get("_history_time"):
                s["history_time"] = x["_history_time"]
            items.append(s)
        meta = {"status_code": r.get("status_code"),
                "status_msg": r.get("status_msg")}
    else:
        raise HTTPException(status_code=400, detail="未知 kind: %s" % kind)

    try:
        await _h()._store().my_content_upsert_many(a.account_id, kind, items)
    except Exception:
        pass
    return {"ok": True, "account_id": a.account_id, "kind": kind,
            "identity": {k: prof.get(k) for k in
                         ("uid", "sec_uid", "nickname", "aweme_count",
                          "follower_count", "following_count",
                          "collect_count", "watchlater_count")},
            "count": len(items), "items": items, **meta}


@router.get("/api/capability/live")
async def capability_live(request: Request) -> Dict[str, Any]:
    """运维面板「逆向探针」实时运行态数据汇总（仅管理员）。"""
    _h()._require_admin(request)
    from ..capability_probe import collect_live_capability
    return collect_live_capability(_h()._settings(), run_sign_probe=False)


@router.post("/api/capability/probe")
async def capability_probe_run(request: Request) -> Dict[str, Any]:
    """运维面板触发一次真实的 a_bogus + web_sign + X-Bogus 签名自检（仅管理员）。"""
    _h()._require_admin(request)
    from ..capability_probe import collect_live_capability
    return await asyncio.to_thread(
        collect_live_capability, _h()._settings(), run_sign_probe=True
    )


@router.get("/api/me/cached")
async def me_cached(kind: str = "posts", limit: int = 200,
                    account_id: Optional[str] = None) -> Dict[str, Any]:
    """读取上次抓取的缓存（离线可看）。"""
    a = _h()._account_or_409(account_id)
    items = _h()._store().my_content_list(a.account_id, kind, limit=limit)
    return {"account_id": a.account_id, "kind": kind,
            "count": len(items), "items": items}

