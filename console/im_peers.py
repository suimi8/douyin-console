# -*- coding: utf-8 -*-
"""会话对方昵称/头像反查。

背景
----
``im_conversations`` 表只有 ``peer_uid`` / ``peer_sec_uid``，抖音会话接口本身
**不下发昵称**（实测 cmd=2006 的会话条目里没有 nickname 字段）。前端因此只能
显示一串 19 位 uid，用户根本认不出是谁。

解法
----
会话表里 95/98 条都带 ``peer_sec_uid``，用现有的
``AwemeClient.profile(sec_uid)`` 就能拿到 ``user.nickname`` + 头像 URL，
回填到 ``im_conversations.nickname / avatar``。

注意
----
- 这是**只读**的用户资料查询，不涉及任何写操作/发消息。
- 每条之间 sleep 0.5s，避免触发风控；默认一次最多 30 条。
- 重同步不会覆盖已回填的昵称（store 用 ON CONFLICT DO UPDATE 且不含这两列）。
"""
from __future__ import annotations

import asyncio
from typing import Any, Dict, List, Optional


def _first_url(obj: Any) -> str:
    """从 {url_list:[...]} / [url...] / "url" 里取第一个 http(s) 地址。"""
    if isinstance(obj, str):
        return obj if obj.startswith("http") else ""
    if isinstance(obj, dict):
        return _first_url(obj.get("url_list") or obj.get("url") or "")
    if isinstance(obj, list):
        for x in obj:
            u = _first_url(x)
            if u:
                return u
    return ""


def _avatar_of(user: Dict[str, Any]) -> str:
    for k in ("avatar_thumb", "avatar_168x168", "avatar_medium",
              "avatar_larger", "avatar_300x300"):
        u = _first_url(user.get(k))
        if u:
            return u
    return ""


async def resolve_peers(store: Any, aweme: Any, account_id: str,
                        limit: int = 30, force: bool = False,
                        delay: float = 0.5) -> Dict[str, Any]:
    """反查并回填会话昵称/头像。

    :param store: ``console.store.Store``
    :param aweme: ``console.aweme_async.AwemeClient``
    :param account_id: 账号 id
    :param limit: 本次最多处理多少条
    :param force: True = 连已有昵称的也重新查
    :returns: ``{"resolved":n,"failed":n,"skipped":n,"remaining":n,"items":[...]}``
    """
    rows: List[Dict[str, Any]] = store.im_convs_missing_profile(
        account_id, limit=max(1, int(limit)), force=force,
        only_with_messages=True)
    out: Dict[str, Any] = {"resolved": 0, "failed": 0, "skipped": 0,
                           "items": [], "errors": []}
    for r in rows:
        sec = (r.get("peer_sec_uid") or "").strip()
        cid = r.get("conversation_id") or ""
        if not sec or not cid:
            out["skipped"] += 1
            continue
        try:
            j = await aweme.profile(sec)
            u = (j or {}).get("user") or {}
            nick = (u.get("nickname") or "").strip()
            if not nick:
                sc = (j or {}).get("status_code")
                # 3170 = 用户不存在/已注销。写一个占位昵称并记录 profile_at，
                # 否则每次补全都会把这条重新查一遍，永远补不完。
                if sc not in (0, None):
                    await store.im_update_conv_profile(
                        account_id, cid, "(用户不存在)", "")
                    out["resolved"] += 1
                    out["items"].append({"conversation_id": cid,
                                         "nickname": "(用户不存在)"})
                else:
                    out["failed"] += 1
                    out["errors"].append("%s: 资料里没有 nickname (status=%s)"
                                         % (cid, sc))
            else:
                await store.im_update_conv_profile(
                    account_id, cid, nick, _avatar_of(u))
                out["resolved"] += 1
                if len(out["items"]) < 20:
                    out["items"].append({"conversation_id": cid, "nickname": nick})
        except Exception as e:                              # noqa: BLE001
            out["failed"] += 1
            out["errors"].append("%s: %s: %s" % (cid, type(e).__name__, e))
        await asyncio.sleep(delay)
    try:
        await store.flush()
    except Exception:
        pass
    try:
        out["remaining"] = len(store.im_convs_missing_profile(
            account_id, 1000, only_with_messages=True))
    except Exception:
        out["remaining"] = None
    return out


async def resolve_one(store: Any, aweme: Any, account_id: str,
                      conversation_id: str) -> Optional[str]:
    """只解析单个会话的昵称（发送前补标题用），返回昵称或 None。"""
    row = store.query_one(
        "SELECT peer_sec_uid FROM im_conversations "
        "WHERE account_id=? AND conversation_id=?",
        (account_id, conversation_id))
    sec = ((row or {}).get("peer_sec_uid") or "").strip()
    if not sec:
        return None
    try:
        j = await aweme.profile(sec)
        u = (j or {}).get("user") or {}
        nick = (u.get("nickname") or "").strip()
        if nick:
            await store.im_update_conv_profile(
                account_id, conversation_id, nick, _avatar_of(u))
            return nick
    except Exception:                                       # noqa: BLE001
        return None
    return None