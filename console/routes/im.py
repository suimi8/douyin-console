"""IM 域路由（从 console.api 抽出）。"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
import uuid
from typing import Annotated, Any, Awaitable, Dict, List, Optional

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, BeforeValidator, Field

from ..boolq import bool_parser
from ..store import StoreWriteError

router = APIRouter()
logger = logging.getLogger("console.api")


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


def _im_owner_id(account_id: Optional[str] = None) -> str:
    try:
        owner_id = str(_h()._tenant_scope()[0] or "")
        if owner_id:
            return owner_id
    except Exception:
        pass
    if account_id:
        try:
            acct = _h().store().get(account_id)
            return str(getattr(acct, "owner_id", "") or "")
        except Exception:
            pass
    return ""


async def _persist_im(write: Awaitable[int]) -> int:
    """不能确认完整提交时停止后续清理和事件派发，不泄漏数据库错误细节。"""
    try:
        return await write
    except asyncio.TimeoutError:
        raise HTTPException(status_code=503, detail="IM 写入确认超时，提交结果未知") from None
    except StoreWriteError:
        raise HTTPException(status_code=503, detail="IM 写入未全部提交，请稍后重试") from None


def _h():
    """运行期取宿主模块：测试 monkeypatch apimod 的全局名必须生效。"""
    from .. import api as _api
    return _api


__all__ = [
    "IMSyncIn",
    "IMPinIn",
    "IMDeleteIn",
    "IMSyncConvIn",
    "_default_im_account",
    "_auto_replier",
    "_im_cleanup_conversations",
    "AutoReplyIn",
    "AutoReplyResolveIn",
    "_AUTO_REPLY_FIELD_GLOBAL_PATH",
    "_validate_auto_reply_fields",
    "AutoReplyRunIn",
    "ImResolveIn",
    "StrangerCreateProbeIn",
    "BulkSendIn",
    "_send_blockers",
    "ImWsStartIn",
    "_im_ws_client",
    "ImSessionImportStrong",
    "im_accounts",
    "im_conversations",
    "im_conversation_pin",
    "im_conversation_delete",
    "im_sync_conversation",
    "im_messages",
    "im_sync",
    "im_auto_reply",
    "im_auto_reply_set",
    "im_auto_reply_pending",
    "im_auto_reply_run",
    "im_auto_reply_dry_run",
    "im_auto_reply_resolve",
    "im_send",
    "im_dm_stats",
    "im_resolve_peers",
    "im_send_to_uid",
    "im_stranger_create_probe",
    "im_send_bulk",
    "im_send_gates",
    "im_ws_start",
    "im_ws_stop",
    "im_ws_status",
    "im_session_import_any",
]


def _bool_parser_optional(field: str):
    """三态布尔字段的严格解析器 (ADR-B)；运行期委托宿主模块 as_bool。"""
    def _parse(value: Any) -> Optional[bool]:
        if value is None:
            return None
        return _h().as_bool(value, field, False)
    return _parse


class IMSyncIn(BaseModel):
    account_id: Optional[str] = None      # 缺省用第一个账号
    conversations: int = 100              # 拉多少会话（要覆盖消息里的 short_id）
    messages: int = 50                    # 每会话拉多少消息 (0=不拉)
    persist: bool = True                  # 是否落库
    max_pages: int = 6                    # get_by_user 消息分页上限 (默认不变)
    max_conv_pages: int = 10              # 会话列表分页上限


class IMPinIn(BaseModel):
    account_id: Optional[str] = None
    conversation_id: str
    pinned: bool = True


class IMDeleteIn(BaseModel):
    account_id: Optional[str] = None
    conversation_ids: List[str] = Field(default_factory=list)
    with_messages: bool = True


class IMSyncConvIn(BaseModel):
    account_id: Optional[str] = None
    conversation_id: str
    limit: int = 200
    max_pages: int = 20
    persist: bool = True


@router.get("/api/im/accounts")
def im_accounts() -> Dict[str, Any]:
    """列出可查询私信的账号及其本地库内已同步数量。按当前租户隔离。"""
    from ..auth import get_current_user
    u = get_current_user()
    is_admin = (u.get("role") == "admin")
    # 遗留②: 同 _im_clients —— 匿名空 id 不再兜底成 admin, fail-closed 空集。
    user_id = str(u.get("id") or "")
    st = _h()._store()
    from ..session_guard import get_session_health
    return {"accounts": [
        {"account_id": a.account_id, "label": a.label,
         "uid": str(a.sign_material.get("uid") or ""),
         "enabled": bool(a.enabled),
         "is_default": bool(_h().store().is_default(a.account_id, owner_id=user_id, is_admin=is_admin)),
         "session_health": get_session_health(a.account_id),
         **st.im_counts(a.account_id)}
        for a in _h().store().list(owner_id=user_id, is_admin=is_admin)]}


def _default_im_account() -> str:
    return _h()._account_or_409(None).account_id


def _auto_replier():
    r = _h()._state.get("auto_replier")
    if r is None:
        r = _h().AutoReplier(_h()._store(), _h()._settings())
        _h()._state["auto_replier"] = r
    return r


@router.get("/api/im/conversations")
def im_conversations(account_id: Optional[str] = None,
                     limit: int = 100, offset: int = 0,
                     source: str = "db",
                     inactive_days: int = 30,
                     include_pinned: bool = True) -> Dict[str, Any]:
    """查询会话列表。source=db 读本地库; source=live 走服务端。"""
    st = _h()._store()
    account_id = _h()._account_or_409(account_id).account_id
    inactive_days = max(0, min(3650, int(inactive_days)))
    if source == "live":
        aid, client = _h()._im_clients(account_id)

        async def _run():
            async with client:
                single = await client.conversations(limit=limit or 20,
                                                    con_type=1)
                try:
                    groups = await client.conversations(limit=limit or 20,
                                                        con_type=2)
                except Exception:                        # noqa: BLE001
                    groups = {"conversations": []}
                convs = list(groups.get("conversations") or []) + list(
                    single.get("conversations") or [])
                return {**single, "conversations": convs,
                        "count": len(convs)}
        res = asyncio.run(_run())
        return {"account_id": account_id, "source": "live",
                "inactive_days": inactive_days, **res}
    rows = st.im_conversations(account_id, limit, offset, inactive_days,
                               include_pinned=include_pinned)
    return {"account_id": account_id, "source": "db",
            "conversations": rows, "count": len(rows),
            "hidden_count": st.im_conversations_hidden_count(
                account_id, inactive_days),
            "inactive_days": inactive_days,
            "total": st.im_counts(account_id)["conversations"]}


@router.post("/api/im/conversations/pin")
def im_conversation_pin(b: IMPinIn) -> Dict[str, Any]:
    """本地置顶/取消置顶（服务端未下发 #51 设置信息时兜底）。"""
    aid = _h()._account_or_409(b.account_id).account_id
    ok = asyncio.run(_h()._store().set_im_conv_pinned(
        aid, b.conversation_id, b.pinned))
    if not ok:
        raise HTTPException(status_code=404, detail="会话不存在")
    return {"ok": True, "account_id": aid,
            "conversation_id": b.conversation_id, "pinned": b.pinned}


@router.post("/api/im/conversations/delete")
def im_conversation_delete(b: IMDeleteIn) -> Dict[str, Any]:
    """直接删除会话记录（含置顶行）；默认同时删除该会话消息。"""
    aid = _h()._account_or_409(b.account_id).account_id
    res = _h()._store().delete_im_conversations(
        aid, b.conversation_ids,
        with_messages=_h()._as_bool_or_400(b.with_messages, "with_messages", True))
    return {"ok": True, "account_id": aid, **res}


@router.post("/api/im/sync_conversation")
async def im_sync_conversation(b: IMSyncConvIn) -> Dict[str, Any]:
    """按会话拉取完整历史（服务端分页）并落库。

    全局 ``/api/im/sync`` 只拉最近若干页；老会话的历史需要单独按
    conversation_short_id 调 ``/v1/message/get_by_conversation``。
    """
    aid, client = _h()._im_clients(b.account_id)
    st = _h()._store()
    row = st.query_one(
        "SELECT conversation_short_id, peer_uid, conv_type FROM im_conversations "
        "WHERE account_id=? AND conversation_id=?",
        (aid, b.conversation_id))
    sid = (row or {}).get("conversation_short_id")
    peer = str((row or {}).get("peer_uid") or "")
    conv_type = int((row or {}).get("conv_type") or 1)
    all_msgs: List[Dict[str, Any]] = []
    seen: set = set()
    cursor = 0
    pages = 0
    has_more = False
    source = "conversation"

    def _merge(msgs: List[Dict[str, Any]]) -> int:
        new = [m for m in msgs
               if str(m.get("server_message_id") or "") not in seen]
        for m in new:
            seen.add(str(m.get("server_message_id") or ""))
        all_msgs.extend(new)
        return len(new)

    try:
        async with client:
            try:
                for _ in range(max(1, min(int(b.max_pages or 20), 100))):
                    page = await client.messages(
                        b.conversation_id,
                        limit=max(1, min(int(b.limit or 200), 200)),
                        anchor_index=cursor,
                        conversation_short_id=sid,
                        conversation_type=conv_type)
                    n = _merge(page.get("messages") or [])
                    pages += 1
                    has_more = bool(page.get("has_more"))
                    nc = int(page.get("next_cursor") or 0)
                    if not has_more or not n or nc == cursor:
                        break
                    cursor = nc
                    await asyncio.sleep(0.4)
            except Exception as e1:                        # noqa: BLE001
                # 部分账号/会话 get_by_conversation 会返回 {14:99}；
                # 回退到 get_by_user（按 peer 过滤）仍能拉到历史。
                if not peer:
                    raise
                source = "user_fallback"
                cursor = 0
                pages = 0
                for _ in range(max(1, min(int(b.max_pages or 20), 100))):
                    page = await client.messages_by_user(
                        peer, limit=max(1, min(int(b.limit or 200), 200)),
                        cursor=cursor)
                    n = _merge(page.get("messages") or [])
                    pages += 1
                    has_more = bool(page.get("has_more"))
                    nc = int(page.get("next_cursor") or 0)
                    if not has_more or not n or nc == cursor:
                        break
                    cursor = nc
                    await asyncio.sleep(0.4)
                all_msgs.append({"_fallback_from": str(e1)[:120]})
    except Exception as e:                                  # noqa: BLE001
        msg = "%s: %s" % (type(e).__name__, e)
        if ("unexepcted session length" in msg
                or "{14: 99}" in msg or "{14:99}" in msg):
            return {"ok": False, "code": "im_session_invalid",
                    "error": msg,
                    "hint": ("当前网页登录态不被 IM HTTP 接口接受。"
                             "本地已同步的消息仍可查看；可点「启动实时收信」接收新私信。"
                             "拉取历史请在「账号」页点「从 PC 客户端导入」。")}
        if "conversation not found" in msg:
            return {"ok": False, "code": "conversation_not_found",
                    "error": msg,
                    "hint": ("该会话在抖音服务端已不存在（或本地 short_id 已过期）。"
                             "可在会话列表点 🗑 删除本地记录。")}
        raise HTTPException(status_code=502,
                            detail="上游 IM 历史接口失败: %s" % msg)
    all_msgs = [m for m in all_msgs if not m.get("_fallback_from")]
    persisted = 0
    if b.persist and all_msgs:
        persisted = await _persist_im(st.write_im_messages(aid, all_msgs, strict=True))
    return {"ok": True, "account_id": aid,
            "conversation_id": b.conversation_id,
            "fetched": len(all_msgs), "persisted": persisted,
            "pages": pages, "has_more": has_more,
            "next_cursor": cursor, "source": source}


@router.get("/api/im/messages")
def im_messages(account_id: Optional[str] = None,
                conversation_id: Optional[str] = None,
                limit: int = 100, offset: int = 0,
                since: Optional[float] = None,
                before: Optional[float] = None,
                before_smi: Optional[str] = None,
                source: str = "db") -> Dict[str, Any]:
    """查询消息记录 (对话记录)。每条消息附加 ``parsed`` 结构
    (kind/text/images/emoji/...) 供 UI 直渲染, 参见 im.parse_message。
    ``before`` (毫秒): 只取早于该 create_time 的更早一页 —— 前端翻历史页
    用它锚定边界, 避免 offset 在新消息到达后漂移 (漏/重)。配
    ``before_smi`` 组成复合键集锚 (create_time, server_message_id),
    同毫秒消息按 smi 续翻。``since`` 同为毫秒游标 (传秒会自动 ×1000,
    仅返回 create_time>=since 的行, 增量拉取用)。"""
    st = _h()._store()
    account_id = _h()._account_or_409(account_id).account_id
    from ..im import parse_message as _im_parse, IMError
    if source == "live":
        aid, client = _h()._im_clients(account_id)
        # get_by_conversation 服务端主要认 conversation_short_id
        # (实测只传 conv_id 会 status=4 conversation not found),
        # 从本地会话表查一次 short_id 传过去。
        sid = None
        ctype = 1
        if conversation_id:
            # 内部查 short_id 不受用户侧「隐藏超期会话」过滤影响。
            for r in st.im_conversations(aid, 500, 0, 0):
                if r.get("conversation_id") == conversation_id:
                    sid = r.get("conversation_short_id")
                    ctype = int(r.get("conv_type") or 1)
                    break

        async def _run():
            async with client:
                if conversation_id:
                    return await client.messages(conversation_id,
                                                 limit=limit or 30,
                                                 conversation_short_id=sid,
                                                 conversation_type=ctype)
                return await client.messages_by_user("", limit=limit or 30)
        try:
            res = asyncio.run(_run())
        except IMError as e:
            raise HTTPException(status_code=502,
                                detail="上游 IM 接口失败: %s" % e)
        msgs = []
        for m in (res.get("messages") or []):
            d = dict(m)
            d["parsed"] = _im_parse(d)
            # 巨型原始载荷不下发 (27 类图片 inline base64 可达数十 KB,
            # parsed 里已经带了 UI 要用的 URL/data-uri)
            d.pop("content_obj", None)
            msgs.append(d)
        return {"account_id": aid, "source": "live",
                "messages": msgs, "count": len(msgs),
                "has_more": res.get("has_more"),
                "next_cursor": res.get("next_cursor")}
    rows = st.im_messages(account_id, conversation_id, limit, offset, since,
                          before, before_smi)
    out_rows = []
    for r in rows:
        d = dict(r)
        d["parsed"] = _im_parse(d)
        d.pop("content_obj", None)
        out_rows.append(d)
    return {"account_id": account_id, "source": "db", "messages": out_rows,
            "count": len(out_rows),
            "total": st.im_counts(account_id)["messages"]}


def _im_cleanup_conversations(st, account_id: str) -> int:
    """清理历史 sync 故障落下的坏/重复会话行, 返回删除行数。

    背景 (2026-10-19): 旧版 _norm_conv 用通用 pb_decode 解会话条目, 把
    ``"0:1:<uid>:<uid>"`` 形态的 conv_id 二次解包成 ``{6: 58}`` 碎片落库,
    又因 sender 兜底固定 self 在前, 与服务端规范 id (按 uid 升序)
    不一致, 同一 peer 会产生两行。

    规则 (保守, 只动无消息或可搬家的行):
    1. 形状非 ``0:`` 前缀的行: 若存在同 short_id 的规范行, 先把消息搬过去;
       然后删除 (有消息且无处可搬的行保留, 宁可不清也不丢数据)。
    2. 形状正常但 short_id 为 NULL、且无消息的行: 若同一 peer 已有带
       short_id 的新行 (规范行), 视为旧版重复, 删除。
    """
    n = 0
    with st._lock:
        cur = st._conn.cursor()
        # -- 1) 碎片行 ----------------------------------------------------
        # 注意: 群聊 conversation_id 是纯数字 group_id (如 7627132529182589499) 且 conv_type=2, 绝不能删!
        bad = [r["conversation_id"] for r in st.query(
            "SELECT conversation_id, conv_type FROM im_conversations WHERE account_id=?",
            (account_id,))
            if r.get("conversation_id")
            and r.get("conv_type") != 2
            and not r["conversation_id"].startswith("0:")
            and not str(r["conversation_id"]).isdigit()]
        for cid in bad:
            cur.execute(
                "SELECT conversation_short_id FROM im_conversations "
                "WHERE account_id=? AND conversation_id=?",
                (account_id, cid))
            row = cur.fetchone()
            sid = row["conversation_short_id"] if row else None
            canon = None
            if sid is not None:
                cur.execute(
                    "SELECT conversation_id FROM im_conversations "
                    "WHERE account_id=? AND conversation_short_id=? "
                    "AND conversation_id<>? LIMIT 1",
                    (account_id, sid, cid))
                hit = cur.fetchone()
                canon = hit["conversation_id"] if hit else None
            if canon:
                cur.execute(
                    "UPDATE im_messages SET conversation_id=? "
                    "WHERE account_id=? AND conversation_id=?",
                    (canon, account_id, cid))
            cur.execute(
                "DELETE FROM im_conversations WHERE account_id=? "
                "AND conversation_id=? AND NOT EXISTS ("
                "  SELECT 1 FROM im_messages m WHERE m.account_id=?"
                "    AND m.conversation_id=im_conversations.conversation_id)",
                (account_id, cid, account_id))
            n += cur.rowcount
        # -- 2) 规范形状的 legacy 重复行 ----------------------------------
        cur.execute(
            "DELETE FROM im_conversations WHERE account_id=? "
            "  AND conversation_id LIKE '0:%' "
            "  AND conversation_short_id IS NULL "
            "  AND peer_uid IS NOT NULL AND peer_uid<>'' "
            "  AND NOT EXISTS (SELECT 1 FROM im_messages m"
            "        WHERE m.account_id=im_conversations.account_id"
            "          AND m.conversation_id=im_conversations.conversation_id)"
            "  AND EXISTS (SELECT 1 FROM im_conversations c2"
            "        WHERE c2.account_id=im_conversations.account_id"
            "          AND c2.peer_uid=im_conversations.peer_uid"
            "          AND c2.conversation_short_id IS NOT NULL)",
            (account_id,))
        n += cur.rowcount
        # -- 3) 带消息的 legacy 行: 消息搬到同 peer 的规范行 ---------------
        # 实测消息 content 里的 conversation_id 固定 self 在前, 而会话列表
        # 下发的规范 id 有 self 在后 (0:1:<小uid>:<大uid>) 的形态; 消息
        # 自带的 id 会落到一行无 short_id 的"影子"上, 按 short_id JOIN 的
        # 查询看不到这些消息。同 peer 存在规范行时, 把消息搬过去并删影子。
        cur.execute(
            "SELECT c.conversation_id, c.peer_uid FROM im_conversations c "
            "WHERE c.account_id=? AND c.conversation_id LIKE '0:%' "
            "  AND c.peer_uid IS NOT NULL AND c.peer_uid<>'' "
            "  AND EXISTS (SELECT 1 FROM im_messages m"
            "        WHERE m.account_id=c.account_id"
            "          AND m.conversation_id=c.conversation_id)"
            "  AND EXISTS (SELECT 1 FROM im_conversations c2"
            "        WHERE c2.account_id=c.account_id"
            "          AND c2.peer_uid=c.peer_uid"
            "          AND c2.conversation_short_id IS NOT NULL"
            "          AND c2.conversation_id<>c.conversation_id)",
            (account_id,))
        legacy = cur.fetchall()
        for row in legacy:
            cur.execute(
                "SELECT conversation_id FROM im_conversations "
                "WHERE account_id=? AND peer_uid=? "
                "AND conversation_short_id IS NOT NULL "
                "AND conversation_id<>? "
                "ORDER BY synced_at DESC LIMIT 1",
                (account_id, row["peer_uid"], row["conversation_id"]))
            hit = cur.fetchone()
            if not hit:
                continue
            canon = hit["conversation_id"]
            cur.execute(
                "UPDATE im_messages SET conversation_id=? "
                "WHERE account_id=? AND conversation_id=?",
                (canon, account_id, row["conversation_id"]))
            cur.execute(
                "DELETE FROM im_conversations WHERE account_id=? "
                "AND conversation_id=?",
                (account_id, row["conversation_id"]))
            n += 1
        st._conn.commit()
        cur.close()
    return n


def _infer_uid_from_convs_list(convs: List[Dict[str, Any]]) -> str:
    """从单聊会话列表 (0:1:<u1>:<u2>) 中反推出本账号自身的 self_uid。"""
    counts: Dict[str, int] = {}
    for c in convs or []:
        cid = str((c or {}).get("conversation_id") or "")
        parts = cid.split(":")
        if len(parts) != 4 or parts[0] != "0" or parts[1] != "1":
            continue
        peer_u = str((c or {}).get("peer_uid") or "").strip()
        for cand in (parts[2], parts[3]):
            if cand.isdigit():
                if peer_u and cand == peer_u:
                    continue
                counts[cand] = counts.get(cand, 0) + 1
    if not counts:
        return ""
    # 至少出现 2 次，或单条会话已排除 peer_uid 后唯一剩余
    best_uid, best_cnt = max(counts.items(), key=lambda kv: kv[1])
    if best_cnt >= 2 or len(counts) == 1:
        return best_uid
    return ""


async def _ensure_account_uid(
    acct: Any,
    *,
    conversation_id: str = "",
    peer_uid: str = "",
) -> tuple[Dict[str, str], str]:
    """解析并自动持久化账号 UID（解决 Cookie 导入后缺 UID 报 409 的问题）。

    解析顺序：
      1. 账号库 sign_material.uid / _im_account_cookies 返回的 uid
      2. Cookie 字段反推 (uid_from_cookies)
      3. 本地已同步的 im_conversations 表反推（或当前 0:1:A:B 减去 peer_uid）
      4. 实时只读 IMClient.ensure_self_uid() 兜底
    一旦解析到即回写 accounts.json，后续请求零开销。
    """
    cookies, uid_im = _h()._im_account_cookies(acct)
    uid = str((getattr(acct, "sign_material", {}) or {}).get("uid") or "").strip() or str(uid_im or "").strip()
    if uid:
        return cookies, uid

    # 2. 从 Cookie 反推
    try:
        from ..pc_session import uid_from_cookies
        uid = str(uid_from_cookies(getattr(acct, "cookies", {}) or {}) or "").strip()
    except Exception:                                       # noqa: BLE001
        uid = ""

    # 3. 从本地 im_conversations 表 / 当前会话 ID 反推（零网络耗时）
    if not uid:
        try:
            st = _h()._store()
            rows = st.query(
                "SELECT conversation_id, peer_uid FROM im_conversations "
                "WHERE account_id=? AND conversation_id LIKE '0:1:%' LIMIT 30",
                (acct.account_id,),
            )
            uid = _infer_uid_from_convs_list(list(rows or []))
        except Exception:                                   # noqa: BLE001
            uid = ""
    if not uid and conversation_id and peer_uid:
        parts = str(conversation_id).split(":")
        if len(parts) == 4 and parts[0] == "0" and parts[1] == "1":
            for cand in (parts[2], parts[3]):
                if cand.isdigit() and cand != str(peer_uid).strip():
                    uid = cand
                    break

    # 4. 实时只读 IMClient.ensure_self_uid() 兜底
    if not uid and cookies:
        try:
            from ..im import IMClient as _IMC
            async with _IMC(cookies, "") as _ic:
                uid = str(await _ic.ensure_self_uid() or "").strip()
        except Exception:                                   # noqa: BLE001
            uid = ""

    if uid:
        try:
            _h().store().update(acct.account_id, uid=uid)
        except Exception:                                   # noqa: BLE001
            pass
    return cookies, uid


@router.post("/api/im/sync")
async def im_sync(b: IMSyncIn) -> Dict[str, Any]:
    """拉取会话 + 消息并落库 (每账号独立)。"""
    aid, client = _h()._im_clients(b.account_id)
    st = _h()._store()
    out: Dict[str, Any] = {"account_id": aid}
    async with client:
        # 会话分页拉取：服务端单页最多 ~20，直接传 100 会返回空。
        # 消息里的 conversation_short_id 只有拿到对应会话才能映射成 conv_id。
        want = max(1, int(b.conversations or 20))
        all_convs: List[Dict[str, Any]] = []
        conv_pages = 0
        # 1. 独立拉取群聊 (ctype=2)：群聊数量少而重要 (含置顶群聊)，独立拉取，不占单聊配额
        g_cursor = 0
        for _ in range(max(1, int(b.max_conv_pages or 5))):
            page = await client.conversations(limit=20, cursor=g_cursor, con_type=2)
            conv_pages += 1
            all_convs.extend(page.get("conversations") or [])
            if not page.get("has_more"):
                break
            g_cursor = int(page.get("next_cursor") or 0)
            if not g_cursor:
                break

        # 2. 拉取单聊 (ctype=1)：按 want 数量拉取
        single_convs: List[Dict[str, Any]] = []
        s_cursor = 0
        for _ in range(max(1, int(b.max_conv_pages or 10))):
            page = await client.conversations(
                limit=max(1, min(20, want - len(single_convs))),
                cursor=s_cursor, con_type=1)
            conv_pages += 1
            single_convs.extend(page.get("conversations") or [])
            if not page.get("has_more") or len(single_convs) >= want:
                break
            s_cursor = int(page.get("next_cursor") or 0)
            if not s_cursor:
                break
        all_convs.extend(single_convs)
        # 同步会话后如解析出 self_uid 且账号物料缺失 uid，立即持久化回账号库，
        # 避免 Cookie 导入的账号在后续发私信/自动回复时报「账号缺少 UID」。
        resolved_self_uid = str(getattr(client, "self_uid", "") or "").strip()
        if not resolved_self_uid:
            resolved_self_uid = _infer_uid_from_convs_list(all_convs)
        if resolved_self_uid:
            try:
                _acct_cur = _h().store().get(aid)
                if not str((getattr(_acct_cur, "sign_material", {}) or {}).get("uid") or "").strip():
                    _h().store().update(aid, uid=resolved_self_uid)
                    out["uid_backfilled"] = resolved_self_uid
            except Exception:                               # noqa: BLE001
                pass
        conv = {"conversations": all_convs, "count": len(all_convs),
                "has_more": len(all_convs) < want}
        out["conversations"] = conv["count"]
        out["has_more"] = conv["has_more"]
        out["conversation_pages"] = conv_pages
        if b.persist:
            out["conversations_persisted"] = await _persist_im(
                st.write_im_conversations(aid, conv["conversations"], strict=True))
        if b.messages:
            # 消息也分页：单页只有 ~190 条，不翻页会导致大量会话没有消息。
            # 分页上限配置化 (IMSyncIn.max_pages, 默认 6 保持旧行为)；
            # 实测 206 条消息第 5 页 has_more=false，6 页足够覆盖全量。
            all_msgs: List[Dict[str, Any]] = []
            seen_ids = set()
            mcursor = 0
            has_more = False
            msg_pages = 0
            for _page_no in range(max(1, int(b.max_pages or 6))):
                page = await client.messages_by_user(
                    "", limit=b.messages, cursor=mcursor)
                for m in (page.get("messages") or []):
                    mid = str(m.get("server_message_id") or "")
                    if mid and mid in seen_ids:
                        continue
                    if mid:
                        seen_ids.add(mid)
                    all_msgs.append(m)
                has_more = bool(page.get("has_more"))
                mcursor = int(page.get("next_cursor") or 0)
                msg_pages += 1
                if not has_more or not mcursor:
                    break
            msgs = {"messages": all_msgs, "count": len(all_msgs),
                    "has_more": has_more}
            out["messages"] = msgs["count"]
            out["has_more_messages"] = msgs["has_more"]
            out["message_pages"] = msg_pages
            if b.persist:
                rows = msgs["messages"]
                # 文本消息体不带 conversation_id，只有 short_id；
                # 先用本轮会话清单回填，再落库，最后兜底回填历史 NULL。
                short_map = {
                    str(c.get("conversation_short_id")): c.get("conversation_id")
                    for c in (conv.get("conversations") or [])
                    if c.get("conversation_short_id") is not None
                    and c.get("conversation_id")
                }
                for m in rows:
                    if not m.get("conversation_id") and m.get("conversation_short_id") is not None:
                        m["conversation_id"] = short_map.get(
                            str(m.get("conversation_short_id")))
                    # 兜底：1:1 消息没有 short_id 映射时，用 sender 反推。
                    # 实测服务端 conv_id 按 uid 升序 (0:1:<小uid>:<大uid>)，
                    # 旧版固定 self 在前，对 uid < self 的 peer 会得到非规范 id。
                    if not m.get("conversation_id"):
                        su = str(m.get("sender_uid") or "")
                        me = str(getattr(client, "self_uid", "") or "")
                        if su and me and su != me:
                            a_, b_ = sorted((me, su), key=lambda x: (len(x), x))
                            m["conversation_id"] = "0:1:%s:%s" % (a_, b_)
                    # 1:1 会话统一按 uid 升序，避免 self-first 的消息 id 与
                    # 会话列表的 peer-first id 对不上，被空壳清理误删。
                    cid0 = str(m.get("conversation_id") or "")
                    pp = cid0.split(":")
                    if len(pp) == 4 and pp[0] == "0" and pp[1] == "1":
                        a_, b_ = sorted((pp[2], pp[3]), key=lambda x: (len(x), x))
                        m["conversation_id"] = "0:1:%s:%s" % (a_, b_)
                # 只在本轮会话、消息都确认提交后才允许回填和清理。
                out["messages_persisted"] = await _persist_im(
                    st.write_im_messages(aid, rows, strict=True))
                out["conversation_ids_backfilled"] = st.im_backfill_conversation_ids(aid)
                # 清理历史 sync 故障落下的碎片会话行 (形状 {..} 的 conv_id)
                out["conversations_cleaned"] = _im_cleanup_conversations(st, aid)
                try:
                    ar = await _auto_replier().handle_rows(
                        aid, rows, limit=3, time_budget_s=15.0)
                    if ar:
                        out["auto_replies"] = ar
                except Exception as e:                      # noqa: BLE001
                    out["auto_reply_error"] = "%s: %s" % (type(e).__name__, e)
                # P4: 逐条发事件给插件; 上限 50 条/轮, 防插件把总线打爆
                for m in rows[:50]:
                    _h().emit_event("im.message",
                                    {"account_id": aid,
                                     "conversation_id": m.get("conversation_id"),
                                     "server_message_id": m.get("server_message_id"),
                                     "sender_uid": m.get("sender_uid"),
                                     "message_type": m.get("message_type"),
                                     "content": m.get("content"),
                                     "create_time": m.get("create_time")},
                                    source="im", account_id=aid)
        out["client_stats"] = client.stats
    # 自动补全会话昵称/头像：会话接口不下发昵称，但行里有 peer_sec_uid，
    # 用用户资料接口反查即可。每轮同步顺带补 15 条（带 0.4s 间隔，防风控），
    # 几轮同步后就能补完，不再需要手动点「补全昵称」。
    try:
        from ..im_peers import resolve_peers
        ac, _c, _a = await _h()._aw(aid)
        r = await resolve_peers(st, ac, aid, limit=15, delay=0.4)
        out["nicknames_resolved"] = r.get("resolved")
        out["nicknames_remaining"] = r.get("remaining")
    except Exception as e:                                  # noqa: BLE001
        out["nicknames_error"] = "%s: %s" % (type(e).__name__, e)
    _h().emit_event("im.sync",
                    {"account_id": aid, "conversations": out.get("conversations"),
                     "messages": out.get("messages"),
                     "has_more": out.get("has_more")},
                    source="im", account_id=aid)
    await st.log_event("im.sync", {k: v for k, v in out.items()
                                   if k != "client_stats"})
    return out


class AutoReplyIn(BaseModel):
    account_id: Optional[str] = None
    enabled: Annotated[Optional[bool], BeforeValidator(
        _bool_parser_optional("enabled"))] = None
    engine: Optional[str] = None
    persona: Optional[str] = None
    prompt: Optional[str] = None
    max_per_hour: Optional[int] = None
    peer_cooldown_s: Optional[int] = None
    max_chars: Optional[int] = None
    context_turns: Optional[int] = None
    allow_refusal: Annotated[Optional[bool], BeforeValidator(
        _bool_parser_optional("allow_refusal"))] = None
    whitelist: Optional[str] = None
    # 账号级干跑开关 (im.accounts.<aid>.auto_reply_dry_run): 三态, None = 本次不修改
    dry_run: Annotated[Optional[bool], BeforeValidator(
        _bool_parser_optional("dry_run"))] = None


class AutoReplyResolveIn(BaseModel):
    """自动回复人工确认（ADR-B 兼容式严格解析，OpenAPI 仍为 boolean）。

    缺省语义：``dry_run: bool = True``、``confirm: bool = False``。
    """

    action: str = "dismiss"          # send | dismiss
    text: str = ""
    dry_run: Annotated[bool, BeforeValidator(
        bool_parser("dry_run", True))] = True
    confirm: Annotated[bool, BeforeValidator(
        bool_parser("confirm", False))] = False


@router.get("/api/im/auto_reply")
def im_auto_reply(account_id: Optional[str] = None) -> Dict[str, Any]:
    aid = _h()._account_or_409(account_id).account_id
    return {"account_id": aid, **_auto_replier().status(aid)}


# 每账号覆写字段 → 对应全局 im.* 字段路径 (BOUNDS/ENUMS 同规)。
# per-account 路径 (im.accounts.<aid>.<field>) 只拼出 name 而不在
# BOUNDS/ENUMS 里, 逐路径查找会全部落空 → 越界值/非法枚举绕过校验落库
# (负冷却 = 冷却失效, 越界 max_chars/turns 直接进发送链)。这里显式映射,
# PATCH 前统一预检, 还避免部分字段写库后才失败的"半截写入"。
_AUTO_REPLY_FIELD_GLOBAL_PATH = {
    "engine": "im.auto_reply_engine",
    "max_per_hour": "im.auto_reply_max_per_hour",
    "peer_cooldown_s": "im.auto_reply_peer_cooldown_s",
    "max_chars": "im.auto_reply_max_chars",
    "context_turns": "im.auto_reply_context_turns",
}


def _validate_auto_reply_fields(vals: Dict[str, Any]) -> Optional[str]:
    """按全局 im.auto_reply_* 的 BOUNDS/ENUMS 预检 per-account 覆写值。

    返回 None=全部合法; 否则返回可直接展示的错误文案 (400)。
    """
    for field, path in _AUTO_REPLY_FIELD_GLOBAL_PATH.items():
        if field not in vals or vals[field] is None:
            continue
        value = vals[field]
        en = _h().SETTINGS_ENUMS.get(path)
        if en is not None and value not in en:
            return "%s 取值非法, 允许: %s" % (field, list(en))
        b = _h().SETTINGS_BOUNDS.get(path)
        if b is not None:
            lo, hi = b
            if not (lo <= value <= hi):
                return "%s 须在 [%s, %s] 内" % (field, lo, hi)
    return None


@router.patch("/api/im/auto_reply")
async def im_auto_reply_set(b: AutoReplyIn) -> Dict[str, Any]:
    _h()._require_feature("im_bot")
    aid = _h()._account_or_409(b.account_id).account_id
    sg = _h()._settings()
    base = "im.accounts.%s" % aid
    vals: Dict[str, Any] = {
        "enabled": (b.enabled, base + ".auto_reply_enabled"),
        "engine": (b.engine, base + ".auto_reply_engine"),
        "persona": (b.persona, base + ".auto_reply_persona"),
        "prompt": (b.prompt, base + ".auto_reply_prompt"),
        "max_per_hour": (b.max_per_hour, base + ".auto_reply_max_per_hour"),
        "peer_cooldown_s": (b.peer_cooldown_s,
                            base + ".auto_reply_peer_cooldown_s"),
        "max_chars": (b.max_chars, base + ".auto_reply_max_chars"),
        "context_turns": (b.context_turns,
                          base + ".auto_reply_context_turns"),
        "allow_refusal": (b.allow_refusal,
                          base + ".auto_reply_allow_refusal"),
        "whitelist": (b.whitelist, base + ".auto_reply_whitelist"),
        "dry_run": (b.dry_run, base + ".auto_reply_dry_run"),
    }
    # 预检在**任何写入**之前: 校验不过一次报全, 不产生半截写入。
    bad = _validate_auto_reply_fields({k: v[0] for k, v in vals.items()})
    if bad:
        raise HTTPException(status_code=400, detail=bad)
    changed = []
    for _k, (val, path) in vals.items():
        if val is None:
            continue
        r = await sg.set(path, val, by="api")
        if not r.get("ok"):
            raise HTTPException(status_code=400, detail=r.get("error") or "设置失败")
        changed.append(path)
    return {"ok": True, "changed": changed,
            **_auto_replier().status(aid)}


@router.get("/api/im/auto_reply/pending")
def im_auto_reply_pending(account_id: Optional[str] = None,
                          limit: int = 100) -> Dict[str, Any]:
    aid = _h()._account_or_409(account_id).account_id
    rows = _h()._store().auto_replies(aid, status="pending", limit=limit)
    return {"account_id": aid, "count": len(rows), "items": rows}


class AutoReplyRunIn(BaseModel):
    account_id: Optional[str] = None
    limit: int = 3


@router.post("/api/im/auto_reply/run")
async def im_auto_reply_run(b: AutoReplyRunIn) -> Dict[str, Any]:
    """F3: **手动触发**自动回复 —— 处理已落库的最近入站消息 (不重拉服务端)。

    与 ``/api/im/sync`` 落库后的既有挂点同数据源 (`store.im_messages`),
    决策由 AutoReplier.should_reply 统一裁定:
    enabled / kill_switch / im.mode / 白名单(陌生人仅 auto_full) / 冷却 /
    每小时限额 / 同会话防重水位。
    """
    _h()._require_feature("im_bot")
    aid = _h()._account_or_409(b.account_id).account_id
    ar = _auto_replier()
    decisions = await ar.run_recent(aid, limit=max(1, min(int(b.limit or 3), 20)))
    st = _h()._store()
    sent_cnt = sum(1 for d in decisions if d.get("ok"))
    await st.log_event("im.auto_reply.run", {
        "account_id": aid, "limit": int(b.limit or 3),
        "handled": len(decisions),
        "sent": sent_cnt})
    if decisions:
        _notify(
            _im_owner_id(aid),
            "success",
            "engagement",
            "私信自动回复执行完成",
            "账号 %s 共处理 %d 条会话，成功发送 %d 条" % (aid, len(decisions), sent_cnt),
            payload={"account_id": aid, "handled": len(decisions), "sent": sent_cnt,
                     "mode": ar.cfg(aid)["mode"]},
        )
    return {"account_id": aid, "decisions": decisions,
            "mode": ar.cfg(aid)["mode"], "engine": ar.cfg(aid)["engine"]}


@router.post("/api/im/auto_reply/dry_run")
async def im_auto_reply_dry_run(b: AutoReplyRunIn) -> Dict[str, Any]:
    """F3: **演练** —— 只返回决策 (can_reply / reason_code / draft), 不发送、不落账。

    engine=template 会给出草稿全文; engine=ai 不调用 LLM, 只判可达性。
    """
    _h()._require_feature("im_bot")
    aid = _h()._account_or_409(b.account_id).account_id
    ar = _auto_replier()
    cfg = ar.cfg(aid)
    decisions = await ar.dry_run_recent(
        aid, limit=max(1, min(int(b.limit or 10), 50)))
    return {"account_id": aid, "dry_run": True, "sent": False,
            "decisions": decisions, "mode": cfg["mode"],
            "engine": cfg["engine"], "llm_ready": ar.status(aid)["llm_ready"]}


@router.post("/api/im/auto_reply/pending/{rid}/resolve")
async def im_auto_reply_resolve(rid: int, b: AutoReplyResolveIn) -> Dict[str, Any]:
    st = _h()._store()
    row = st.query_one("SELECT * FROM im_auto_replies WHERE id=?", (rid,))
    if not row:
        raise HTTPException(status_code=404, detail="记录不存在")
    if b.action == "send" and not b.dry_run and not b.confirm:
        await _h()._log_im_send_blocked(
            "confirm", str(row.get("account_id") or ""),
            "im.auto_reply.resolve",
            "真实发送需要 dry_run=false 且 confirm=true")
        raise HTTPException(
            status_code=400,
            detail="真实发送需要 dry_run=false 且 confirm=true；缺省只在本地预览")
    acct = _h()._account_or_409(row.get("account_id"))
    if b.action != "send":
        if str(row.get("status") or "") in ("sent", "sending"):
            raise HTTPException(status_code=409, detail="该记录已发送或正在发送中，无法忽略")
        await st.resolve_auto_reply(rid, "skipped", by="api")
        return {"ok": True, "id": rid, "status": "skipped"}
    text = (b.text or row.get("out_text") or "").strip()
    if not text:
        raise HTTPException(status_code=400, detail="没有可发送的文本")
    from ..im_send import IMSender
    cookies, uid = await _ensure_account_uid(acct)
    if not uid:
        raise HTTPException(status_code=409, detail="账号缺少 UID, 无法发送")
    sender = IMSender(cookies, self_uid=uid,
                      settings_get=_h()._settings().get,
                      account_id=acct.account_id)
    if b.dry_run:
        try:
            res = await sender.send_text(
                peer_uid=row.get("peer_uid") or "", text=text,
                conversation_id_=row.get("conversation_id") or None,
                dry_run=True, confirm=b.confirm)
        except Exception as e:                                  # noqa: BLE001
            raise HTTPException(status_code=400, detail="%s: %s" % (type(e).__name__, e))
        return {"ok": True, "id": rid, "dry_run": True, "sent": False,
                "status": "pending", "result": res,
                "next_step": "确认无误后传 dry_run=false 且 confirm=true 才会真正发送"}
    orig_status = str(row.get("status") or "pending")
    if hasattr(st, "claim_auto_reply") and not st.claim_auto_reply(rid):
        raise HTTPException(status_code=409, detail="该记录已处理或正在发送中")
    sent_done = False
    try:
        res = await sender.send_text(
            peer_uid=row.get("peer_uid") or "", text=text,
            conversation_id_=row.get("conversation_id") or None,
            dry_run=False, confirm=b.confirm)
        ok = bool((res or {}).get("server_message_id"))
        sent_done = ok
        await st.resolve_auto_reply(rid, "sent" if ok else "failed", text, by="api")
        return {"ok": ok, "id": rid, "dry_run": False, "sent": ok, "result": res}
    except asyncio.CancelledError:
        if not sent_done:
            try:
                await asyncio.shield(st.resolve_auto_reply(rid, orig_status, "", by="api"))
            except Exception:
                pass
        raise
    except Exception as e:                                  # noqa: BLE001
        await st.resolve_auto_reply(rid, "failed", text, by="api")
        raise HTTPException(status_code=400, detail="%s: %s" % (type(e).__name__, e))


@router.post("/api/im/send")
async def im_send(body: Dict[str, Any]) -> Dict[str, Any]:
    """发送私信。

    **默认 dry_run=True, 只构建帧并返回预览, 不会发出任何数据。**
    真实发送需要显式传 dry_run=false 且 confirm=true, 并且:
      - security.allow_write = true
      - im.mode 切出 draft (auto_whitelist / auto_full)
      - im.kill_switch = false
      - 未超出 im.rate_limit_per_min
    任一不满足返回 403 并说明被哪一层拦住。
    """
    from ..im_send import IMSender, SendBlocked, SendError

    account_id = body.get("account_id")
    peer_uid = str(body.get("peer_uid") or "")
    text = str(body.get("text") or "")
    # 缺省对齐 send_to_uid / bulk / auto_reply_resolve: 仅预览, 真发必须
    # 显式 dry_run=false + confirm=true (README「安全默认值」/ ADR-A)。
    dry_run = _h()._as_bool_or_400(body.get("dry_run"), "dry_run", True)
    confirm = _h()._as_bool_or_400(body.get("confirm"), "confirm", False)
    if not text:
        raise HTTPException(status_code=400, detail="text 不能为空")
    # ADR-A 三层闸门: 真发在解析账号/建会话之前就被拦下, 不触发任何外发。
    await _h()._enforce_im_send_gate(
        _h()._im_send_gate(dry_run=dry_run, confirm=confirm),
        account_id=str(account_id or ""), action="im.send")

    def _get(path, default=None):
        return _h()._settings().get(path, default)

    pending: List[Dict[str, Any]] = []
    audit_account = {"id": ""}

    def _audit(action, ok, detail=None):
        # Store.submit 是协程, 发送链路是同步回调, 先收集, finally 再 await 落库
        pending.append({"action": action, "ok": ok, "detail": detail or {}})

    async def _flush_audit() -> None:
        st = _h()._store()
        for ev in pending:
            try:
                await st.submit(
                    "INSERT INTO event_log(ts,topic,payload,source,account_id)"
                    " VALUES(__PH__)",
                    (time.time(), ev["action"],
                     json.dumps({"ok": ev["ok"], **ev["detail"]},
                                ensure_ascii=False, default=str)[:4000], "im",
                     audit_account["id"]))
            except Exception:                               # noqa: BLE001
                pass
        pending.clear()
        try:
            await st.flush()
        except Exception:                                   # noqa: BLE001
            pass

    async def _run():
        # 租户隔离: 走 _account_or_409 统一收口, 跨租户账号直接 403。
        acct = _h()._account_or_409(account_id)
        audit_account["id"] = acct.account_id
        cookies, uid = await _ensure_account_uid(
            acct, conversation_id=str(body.get("conversation_id") or ""),
            peer_uid=peer_uid,
        )
        if not uid:
            raise HTTPException(status_code=409,
                                detail="账号缺少 UID, 请先点击「同步当前账号」或重新导入账号")
        sender = IMSender(cookies, uid,
                          settings_get=_get, audit=_audit,
                          account_id=acct.account_id)
        res = await sender.send_text(
            peer_uid, text,
            conversation_id_=body.get("conversation_id"),
            ticket=body.get("ticket") or "",
            conversation_short_id=body.get("conversation_short_id"),
            conversation_type=int(body.get("conversation_type") or 1),
            auto_ticket=_h()._as_bool_or_400(body.get("auto_ticket"),
                                             "auto_ticket", True),
            dry_run=dry_run, confirm=confirm,
            human_confirm=bool(confirm),
            peer_sec_uid=str(body.get("peer_sec_uid") or ""),
            peer_nickname=str(body.get("peer_nickname") or ""))
        # 真发成功后立刻写入本地 im_messages，让聊天窗口无需等待下一次全量同步即刻回显
        if (not dry_run) and res.get("ok") and res.get("server_message_id"):
            try:
                now_ms = int(time.time() * 1000)
                await _h()._store().upsert_im_messages(acct.account_id, [{
                    "server_message_id": str(res["server_message_id"]),
                    "conversation_id": str(res.get("conversation_id") or body.get("conversation_id") or ""),
                    "conversation_short_id": res.get("conversation_short_id") or body.get("conversation_short_id") or 0,
                    "message_type": 7,
                    "sender_uid": str(uid),
                    "sec_sender": str((acct.sign_material or {}).get("sec_uid") or ""),
                    "content": json.dumps({"aweType": 700, "type": 0, "richTextInfos": [], "text": text}, ensure_ascii=False),
                    "ext": json.dumps({"transport": res.get("transport") or "unknown"}, ensure_ascii=False),
                    "create_time": now_ms,
                    "msg_version": 0,
                    "status": 0,
                }])
            except Exception:                               # noqa: BLE001
                pass
        return res

    try:
        return await _run()
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except SendBlocked as e:
        _notify(
            _im_owner_id(audit_account["id"] or account_id),
            "warn",
            "engagement",
            "私信发送被安全闸门拦截",
            "拦截层：%s，原因：%s" % (getattr(e, "layer", "") or "gate", str(getattr(e, "reason", e))[:120]),
            payload={"account_id": audit_account["id"] or str(account_id or ""),
                     "layer": getattr(e, "layer", ""), "reason": str(getattr(e, "reason", e))[:200]},
            dedup_key="im_blocked:%s:%s" % (audit_account["id"] or str(account_id or ""), getattr(e, "layer", "")),
        )
        raise HTTPException(status_code=403, detail=e.to_dict())
    except SendError as e:
        raise HTTPException(status_code=502, detail={"error": str(e)})
    finally:
        await _flush_audit()


class ImResolveIn(BaseModel):
    account_id: Optional[str] = None
    limit: int = 30
    force: Annotated[bool, BeforeValidator(
        bool_parser("force", False))] = False


@router.get("/api/im/dm_stats")
def im_dm_stats(peer_uid: Optional[str] = None,
                hours: int = 24,
                account_id: Optional[str] = None) -> Dict[str, Any]:
    """私信发送统计（从 event_log 的 im.send.ok / im.send.dry_run 聚合）。

    给「直播间 → 私信用户」面板用：按 peer 汇总今日发送条数与最近发送时间，
    避免发了多少条心里没数。
    """
    st = _h()._store()
    since = time.time() - max(1, int(hours)) * 3600
    where = "topic IN ('im.send.ok','im.send.dry_run') AND ts>=?"
    args: List[Any] = [float(since)]
    if account_id is not None:
        where += " AND account_id=?"
        args.append(str(account_id))
    sql_payload = "payload"
    if peer_uid:
        # P2-7 (2026-11-06): peer_uid 拼进 LIKE 前转义通配符 —— 原
        # ``?peer_uid=%`` 会匹配全部行, event_log 63MB 全表扫描 DoS 面。
        where += " AND payload LIKE ? ESCAPE '\\'"
        args.append('%"peer": "' + _h()._escape_like(str(peer_uid)) + '"%')
    total = st.query_one(
        "SELECT COUNT(*) c FROM event_log WHERE " + where, tuple(args))
    by_peer = st.query(
        "SELECT topic, payload FROM event_log WHERE " + where +
        " ORDER BY ts DESC LIMIT 500", tuple(args))
    peers: Dict[str, Dict[str, Any]] = {}
    for r in by_peer:
        try:
            p = json.loads(r["payload"])
        except Exception:
            continue
        uid = str(p.get("peer") or "")
        if not uid:
            continue
        e = peers.setdefault(uid, {"peer_uid": uid, "sent": 0})
        if r["topic"] == "im.send.ok":
            e["sent"] += 1
    last = st.query_one(
        "SELECT ts FROM event_log WHERE " + where +
        " ORDER BY ts DESC LIMIT 1", tuple(args))
    return {"ok": True, "hours": int(hours),
            "total": int((total or {}).get("c") or 0),
            "last_ts": (last or {}).get("ts"),
            "peers": sorted(peers.values(),
                            key=lambda x: -x["sent"])[:50]}


@router.post("/api/im/resolve_peers")
async def im_resolve_peers(b: ImResolveIn) -> Dict[str, Any]:
    """反查会话对方昵称/头像并回填到 im_conversations。

    抖音会话接口本身不下发昵称（实测 cmd=2006 条目里没有该字段），但会话行带
    ``peer_sec_uid``，用 ``AwemeClient.profile(sec_uid)`` 即可拿到
    ``user.nickname`` 与头像。只读查询，不发消息。
    """
    from ..im_peers import resolve_peers
    aid = _h()._account_or_409(b.account_id).account_id
    ac, _c, _a = await _h()._aw(aid)
    out = await resolve_peers(_h()._store(), ac, aid,
                              limit=max(1, min(int(b.limit or 30), 100)),
                              force=_h()._as_bool_or_400(b.force, "force", False))
    out["account_id"] = aid
    return out


@router.post("/api/im/send_to_uid")
async def im_send_to_uid(body: Dict[str, Any]) -> Dict[str, Any]:
    """按**对方 uid** 发私信 (直播间观众只有 uid, 没有 conversation_id)。

    **默认 dry_run=true, 一个字节都不发出。**
    真实发送必须 ``dry_run=false`` + ``confirm=true``, 并复用
    :class:`console.im_send.SendGate` 的既有闸门
    (kill_switch / allow_write / im.mode / 分钟限流 / 日限额)。

    流程: 先 ``IMClient.resolve_conversation(peer_uid)`` 解析出
    conversation_id + short_id + ticket, 再走 ``im_send.send_text``。

    实测卡点 (2026-10-19): 与对方**已有**会话时, get_info_list 直接返回
    ticket, 链路通; 与对方**没有**会话时 get_info_list 返回 ``[]``, 而
    ``/v2/conversation/create`` 回 ``status=1 invalid access param`` ——
    陌生人首次私信仍然打不通, 接口会如实返回 ``unresolved`` 与原始错误。
    """
    from ..im import IMClient
    from ..im_send import IMSender, SendBlocked, SendError

    account_id = body.get("account_id")
    peer_uid = str(body.get("peer_uid") or "").strip()
    text = str(body.get("text") or "")
    dry_run = _h()._as_bool_or_400(body.get("dry_run"), "dry_run", True)
    confirm = _h()._as_bool_or_400(body.get("confirm"), "confirm", False)
    allow_create = _h()._as_bool_or_400(body.get("allow_create"),
                                        "allow_create", False)
    if not peer_uid:
        raise HTTPException(status_code=400, detail="peer_uid 不能为空")
    if not text:
        raise HTTPException(status_code=400, detail="text 不能为空")
    # ADR-A 三层闸门: 在 resolve_conversation 等上游调用之前拦截。
    await _h()._enforce_im_send_gate(
        _h()._im_send_gate(dry_run=dry_run, confirm=confirm),
        account_id=str(account_id or ""), action="im.send_to_uid")

    def _get(path, default=None):
        return _h()._settings().get(path, default)

    # 审计: store.submit 是协程, im_send 的 audit 回调是同步的, 所以这里先
    # 收集, 再在 finally 里 await 落库 (不丢事件, 也不产生 "never awaited")。
    pending: List[Dict[str, Any]] = []
    audit_account = {"id": ""}

    def _audit(action, ok, detail=None):
        pending.append({"action": action, "ok": ok, "detail": detail or {}})

    async def _flush_audit() -> None:
        st = _h()._store()
        for ev in pending:
            try:
                await st.submit(
                    "INSERT INTO event_log(ts,topic,payload,source,account_id)"
                    " VALUES(__PH__)",
                    (time.time(), ev["action"],
                     json.dumps({"ok": ev["ok"], **ev["detail"]},
                                ensure_ascii=False, default=str)[:4000], "im",
                     audit_account["id"]))
            except Exception:                               # noqa: BLE001
                pass
        pending.clear()
        try:
            await st.flush()          # 立即落盘 (writer 未启动时为 no-op)
        except Exception:                                   # noqa: BLE001
            pass

    async def _run():
        # 租户隔离: 走 _account_or_409 统一收口, 跨租户账号直接 403。
        acct = _h()._account_or_409(account_id)
        audit_account["id"] = acct.account_id
        cookies, uid = _h()._im_account_cookies(acct)
        async with IMClient(cookies, uid) as ic:
            conv = await ic.resolve_conversation(peer_uid, create=allow_create)
        if not conv.get("ok"):
            # F3 (2026-10-21): 结构化 unresolved —— 诚实声明"无法给陌生人建会话",
            # 不伪造成功。回复型流量(对方先来信后回)不受此影响, 会话已由对方建立。
            return {"ok": False, "resolved": False, "dry_run": dry_run,
                    "peer_uid": peer_uid, "self_uid": conv.get("self_uid"),
                    "conversation_id": conv.get("conversation_id"),
                    "reason_code": "stranger_no_conversation",
                    "reason": conv.get("reason"),
                    "create_error": conv.get("create_error") or None,
                    "hint": ("等对方先发来一条后可回复 — 自动回复会在"
                             "对方消息建立会话后于原 conversation 上发送; "
                             "当前通道无法主动向陌生人首信。"),
                    "next_step": ("该 uid 与当前账号还没有会话; "
                                  "/v2/conversation/create 需要 access 凭证 "
                                  "(实测 invalid access param)。"
                                  "可先用 /api/im/conversations?source=live "
                                  "确认是否已有会话。")}
        sender = IMSender(cookies, uid or conv.get("self_uid") or "",
                          settings_get=_get, audit=_audit,
                          account_id=acct.account_id)
        res = await sender.send_text(
            peer_uid=peer_uid, text=text,
            conversation_id_=conv["conversation_id"],
            ticket=conv["ticket"],
            conversation_short_id=conv["conversation_short_id"],
            dry_run=dry_run, confirm=confirm, auto_ticket=False)
        res["resolved"] = True
        res["self_uid"] = conv.get("self_uid")
        res["recipient_is_self"] = str(peer_uid) == str(conv.get("self_uid"))
        res["conversation_source"] = conv.get("source")
        return res

    try:
        return await _run()
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except SendBlocked as e:
        _notify(
            _im_owner_id(audit_account["id"] or account_id),
            "warn",
            "engagement",
            "私信发送被安全闸门拦截",
            "拦截层：%s，原因：%s" % (getattr(e, "layer", "") or "gate", str(getattr(e, "reason", e))[:120]),
            payload={"account_id": audit_account["id"] or str(account_id or ""),
                     "layer": getattr(e, "layer", ""), "reason": str(getattr(e, "reason", e))[:200]},
            dedup_key="im_blocked:%s:%s" % (audit_account["id"] or str(account_id or ""), getattr(e, "layer", "")),
        )
        raise HTTPException(status_code=403, detail=e.to_dict())
    except SendError as e:
        raise HTTPException(status_code=502, detail={"error": str(e)})
    finally:
        await _flush_audit()


class StrangerCreateProbeIn(BaseModel):
    account_id: Optional[str] = None
    peer_uids: List[str] = Field(default_factory=list)
    probe_v1_path: bool = False        # /v1/conversation/create 对照 (额外 1 次)
    probe_ticket: bool = True          # create 后用 get_info_list 复查 (只读)


@router.post("/api/im/stranger/create_probe")
async def im_stranger_create_probe(b: StrangerCreateProbeIn) -> Dict[str, Any]:
    """陌生人会话 create 空会话级探测 (零消息, 审计先行)。

    目的 (W4b): 用已验证的有效会话源对 ``conversation/create`` 做协议
    辨识 —— 每次 create 都是要么建「跟自己的空会话探测口径」要么诚实
    拒绝; **绝不发送任何消息**给对方。允许的探测 uid: ≤3 个/次
    (默认, 可用 ``im.create.probe_max_uids`` 调到 ≤5), 来源应为直播间
    弹幕 user_id。每次探测前先写审计 ``im.create.probe`` (stage=begin),
    结束后写 stage=done —— 网络行为与其记录一一对应。
    已知形态 (2026-10-19/21 实测): ``status=1 invalid access param``,
    即 create 通道需要 access 凭证; 探测把它映射为 ``invalid_access``,
    其余按上游报错归 ``im_session_invalid`` / ``upstream``。
    """
    from ..im import (IMClient, conversation_id, envelope, f_str, f_varint,
                      pb_decode)

    if bool(_h()._settings().get("im.kill_switch", False)):
        return {"ok": False, "code": "kill_switch_on",
                "hint": "kill_switch 开启, 禁止一切 create 探测"}
    raw_uids = []
    seen = set()
    for raw in (b.peer_uids or []):
        u = re.sub(r"\D", "", str(raw or ""))
        if u and u not in seen:
            seen.add(u)
            raw_uids.append(u)
    if not raw_uids:
        raise HTTPException(status_code=400, detail="peer_uids 不能为空")
    max_uids = max(1, min(5, int(_h()._settings().get(
        "im.create.probe_max_uids", 3) or 3)))
    skipped = raw_uids[max_uids:]
    uids = raw_uids[:max_uids]

    st = _h()._store()
    pending: List[Dict[str, Any]] = []
    aid: str = str(b.account_id or "")

    def _audit(detail: Dict[str, Any]) -> None:
        pending.append(detail)

    async def _flush() -> None:
        if not pending:
            return
        resolved_aid = aid or str(b.account_id or "")
        if not resolved_aid:
            # 租户隔离: 默认账号也必须限定在本租户内, 否则普通租户会
            # 借用全局默认账号(通常是管理员的)去发探测请求。
            a = _h()._account_or_409(None)
            resolved_aid = a.account_id if a else ""
        for ev in pending:
            try:
                await st.submit(
                    "INSERT INTO event_log(ts,topic,payload,source,account_id)"
                    " VALUES(__PH__)",
                    (time.time(), "im.create.probe",
                     json.dumps(ev, ensure_ascii=False, default=str)[:2000],
                     "im", resolved_aid))
            except Exception:                               # noqa: BLE001
                pass
        pending.clear()
        try:
            await st.flush()
        except Exception:                                   # noqa: BLE001
            pass

    def _code(ok: bool, err: str) -> str:
        if ok:
            return "ok"
        s = str(err)
        if "unexepcted session length" in s:
            return "im_session_invalid"
        if "invalid access param" in s:
            return "invalid_access"
        if "empty body" in s:
            return "empty_body"
        return "upstream"

    aid, client = _h()._im_clients(b.account_id)
    rows: List[Dict[str, Any]] = []
    try:
        async with client as ic:
            for uid in uids:
                row: Dict[str, Any] = {"peer_uid": uid, "attempts": [],
                                       "created": False, "code": ""}
                # 审计先行: begin 先落事件, 网络动作在其后执行。
                _audit({"stage": "begin", "account_id": aid,
                        "peer_uid": uid,
                        "variants": ["v2"] + (["v1"] if b.probe_v1_path else [])
                        + (["get_info_list(ticket)"] if b.probe_ticket else []),
                        "no_message": True})
                try:
                    r2 = await ic.create_conversation(uid)
                    attempts2 = {"variant": "v2", "ok": bool(r2.get("ok")),
                                 "status": r2.get("status"),
                                 "code": _code(bool(r2.get("ok")),
                                               r2.get("error") or "")}
                    row["attempts"].append(attempts2)
                except Exception as e:                      # noqa: BLE001
                    msg = "%s: %s" % (type(e).__name__, e)
                    row["attempts"].append({"variant": "v2", "ok": False,
                                            "status": None,
                                            "code": _code(False, msg),
                                            "error": msg[:160]})
                if b.probe_v1_path:
                    try:
                        inner = (f_varint(1, 1) + f_varint(2, int(uid))
                                 + f_varint(3, 1) + f_str(4, uuid.uuid4().hex))
                        raw = await ic._rpc_raw(
                            "/v1/conversation/create",
                            envelope(609, inner, 609))
                        d = pb_decode(raw)
                        url_ok = int(d.get(3, 0)) == 0
                        attempt = {"variant": "v1", "ok": url_ok,
                                   "status": d.get(3),
                                   "code": _code(url_ok, str(d.get(4, "")))}
                    except Exception as e:                  # noqa: BLE001
                        msg = "%s: %s" % (type(e).__name__, e)
                        attempt = {"variant": "v1", "ok": False,
                                   "status": None, "code": _code(False, msg),
                                   "error": msg[:160]}
                    row["attempts"].append(attempt)
                if b.probe_ticket:
                    cid = conversation_id(uid, str(ic.self_uid or ""))
                    try:
                        hits = await ic.ticket_from_conversation(
                            conversation_ids=[cid])
                        hit = next((h for h in hits
                                    if h.get("conversation_id") == cid
                                    and h.get("ticket")), None)
                        row["attempts"].append(
                            {"variant": "get_info_list(ticket)", "ok": bool(hit),
                             "code": "ticket_returned" if hit else "no_ticket"})
                        if hit:
                            row["created"] = True
                            row["conversation_id"] = cid
                            row["conversation_short_id"] = hit.get(
                                "conversation_short_id") or 0
                    except Exception as e:                  # noqa: BLE001
                        msg = "%s: %s" % (type(e).__name__, e)
                        row["attempts"].append(
                            {"variant": "get_info_list(ticket)", "ok": False,
                             "code": _code(False, msg), "error": msg[:160]})
                codes = [a.get("code") for a in row["attempts"]]
                row["code"] = ("created" if row["created"] else
                               (codes[0] if codes else "no_attempt"))
                rows.append(row)
                _audit({"stage": "done", "account_id": aid, "peer_uid": uid,
                        "codes": codes, "created": row["created"]})
        summary_codes: Dict[str, int] = {}
        for r in rows:
            summary_codes[r.get("code") or ""] = \
                summary_codes.get(r.get("code") or "", 0) + 1
        out = {"ok": True, "account_id": aid, "rows": rows,
               "skipped_over_budget": skipped, "budget": max_uids,
               "summary": summary_codes,
               "no_message_sent": True,
               "hint": ("零消息探测: 只做 create 空会话协议辨识。"
                        "invalid_access = 通道需要 access 凭证的既知拒绝形态")}
        return out
    finally:
        await _flush()


class BulkSendIn(BaseModel):
    peer_uids: List[str] = Field(default_factory=list)
    text: str = ""
    room_id: Optional[str] = None
    account_id: Optional[str] = None
    dry_run: Annotated[bool, BeforeValidator(
        bool_parser("dry_run", True))] = True
    confirm: Annotated[bool, BeforeValidator(
        bool_parser("confirm", False))] = False
    allow_create: Annotated[bool, BeforeValidator(
        bool_parser("allow_create", False))] = False
    exclude_uids: List[str] = Field(default_factory=list)
    exclude_anchor: bool = True
    exclude_admins: bool = True
    max_targets: int = 20


@router.post("/api/im/send_bulk")
async def im_send_bulk(b: BulkSendIn) -> Dict[str, Any]:
    """批量私信直播间高频发言用户 (默认 dry-run, 不发送)。

    安全边界:
      - 默认 ``dry_run=true``; 真实发送必须 ``dry_run=false + confirm=true``;
      - 复用 ``SendGate`` (kill_switch / allow_write / im.mode / 限额);
      - 服务端按 ``room_info`` 排除主播和房管, 不依赖前端勾选;
      - 逐用户解析会话, 无会话的陌生人如实标记 ``unresolved``
        (当前 ``/v2/conversation/create`` 仍返回 invalid access param);
      - 不自动重试, 避免"可能已发出"被重复发送。
    """
    from ..im import IMClient
    from ..im_send import IMSender, SendBlocked, SendError, SendGate

    text = str(b.text or "")
    if not text.strip():
        raise HTTPException(status_code=400, detail="text 不能为空")
    if len(text) > 2000:
        raise HTTPException(status_code=400, detail="text 过长 (最多 2000 字)")
    dry_run = _h()._as_bool_or_400(b.dry_run, "dry_run", True)
    confirm = _h()._as_bool_or_400(b.confirm, "confirm", False)
    # ADR-A 三层闸门: 与 im_send / im_send_to_uid 共用同一判定。
    await _h()._enforce_im_send_gate(
        _h()._im_send_gate(dry_run=dry_run, confirm=confirm),
        account_id=str(b.account_id or ""), action="im.send_bulk")
    max_targets = max(1, min(int(b.max_targets or 20), 50))

    # 租户隔离: 走 _account_or_409 统一收口, 跨租户账号直接 403。
    acct = _h()._account_or_409(b.account_id)
    aid = acct.account_id
    self_uid_hint = str((acct.sign_material or {}).get("uid") or "")
    cookies, self_uid_hint = _h()._im_account_cookies(acct)

    def _get(path, default=None):
        return _h()._settings().get(path, default)

    pending: List[Dict[str, Any]] = []

    def _audit(action, ok, detail=None):
        pending.append({"action": action, "ok": ok, "detail": detail or {}})

    async def _flush_audit() -> None:
        st = _h()._store()
        for ev in pending:
            try:
                await st.submit(
                    "INSERT INTO event_log(ts,topic,payload,source,account_id)"
                    " VALUES(__PH__)",
                    (time.time(), ev["action"],
                     json.dumps({"ok": ev["ok"], **ev["detail"]},
                                ensure_ascii=False, default=str)[:8000], "im",
                     aid))
            except Exception:                               # noqa: BLE001
                pass
        pending.clear()
        try:
            await st.flush()
        except Exception:                                   # noqa: BLE001
            pass

    batch_id = uuid.uuid4().hex
    excluded: List[Dict[str, str]] = []
    # SEC-57: 限制传入列表上限，并使用 set 进行 O(1) 去重，杜绝计算复杂度 DoS
    if len(b.peer_uids or []) > 1000:
        raise HTTPException(status_code=400, detail="peer_uids 数量超出限制 (最多 1000)")
    seen_raw = set()
    raw: List[str] = []
    for v in b.peer_uids or []:
        s = str(v or "").strip()
        if s and s not in seen_raw:
            seen_raw.add(s)
            raw.append(s)
            if len(raw) >= max_targets:
                break
    requested = len(raw)
    truncated = max(0, len(raw) - max_targets)
    targets = raw[:max_targets]

    def _drop(uid: str, reason: str) -> None:
        excluded.append({"user_id": uid, "reason": reason})

    drop_set = {str(v or "").strip() for v in (b.exclude_uids or [])}
    kept: List[str] = []
    for uid in targets:
        if uid in drop_set:
            _drop(uid, "requested_exclude")
        elif self_uid_hint and uid == self_uid_hint:
            _drop(uid, "self")
        else:
            kept.append(uid)
    targets = kept

    guards: Dict[str, Any] = {"anchor_id": "", "admin_ids": [],
                              "source": "none", "error": ""}
    if b.room_id and (b.exclude_anchor or b.exclude_admins):
        guards = await asyncio.to_thread(_h()._room_guard_uids, b.room_id, aid)
    guard_set = set()
    if b.exclude_anchor and guards.get("anchor_id"):
        guard_set.add(str(guards["anchor_id"]))
    if b.exclude_admins:
        guard_set.update(str(x) for x in (guards.get("admin_ids") or []))
    if guard_set:
        kept = []
        for uid in targets:
            if uid in guard_set:
                _drop(uid, "anchor" if uid == str(guards.get("anchor_id"))
                      else "admin")
            else:
                kept.append(uid)
        targets = kept

    gate = SendGate(_get, audit=_audit)
    try:
        gate_st = gate.check(dry_run=dry_run, confirm=confirm)
    except SendBlocked as e:
        _notify(
            _im_owner_id(aid),
            "warn",
            "engagement",
            "批量私信被安全闸门拦截",
            "拦截层：%s，原因：%s" % (getattr(e, "layer", "") or "gate", str(getattr(e, "reason", e))[:120]),
            payload={"account_id": aid, "batch_id": batch_id,
                     "layer": getattr(e, "layer", ""), "reason": str(getattr(e, "reason", e))[:200]},
            dedup_key="im_bulk_blocked:%s:%s" % (aid, getattr(e, "layer", "")),
        )
        raise HTTPException(status_code=403, detail=e.to_dict())

    _audit("im.bulk.start", True,
           {"batch_id": batch_id, "requested": requested,
            "targets": len(targets), "dry_run": dry_run,
            "room_id": b.room_id, "guards": guards})
    results: List[Dict[str, Any]] = []
    counts = {"sent": 0, "dry_run": 0, "unresolved": 0, "blocked": 0,
              "failed": 0, "skipped": 0}

    def _count(status: str) -> None:
        counts[status] = int(counts.get(status, 0)) + 1

    try:
        async with IMClient(cookies, self_uid_hint) as ic:
            self_uid = await ic.ensure_self_uid()
            if self_uid:
                kept = []
                for uid in targets:
                    if uid == str(self_uid):
                        _drop(uid, "self")
                    else:
                        kept.append(uid)
                targets = kept
            for idx, uid in enumerate(targets):
                conv = await ic.resolve_conversation(
                    uid, create=_h()._as_bool_or_400(b.allow_create,
                                                     "allow_create", False))
                if not conv.get("ok"):
                    results.append({
                        "user_id": uid, "status": "unresolved",
                        "resolved": False,
                        "reason_code": "stranger_no_conversation",
                        "conversation_id": conv.get("conversation_id"),
                        "reason": conv.get("reason") or "no conversation",
                        "create_error": conv.get("create_error") or "",
                    })
                    _count("unresolved")
                    continue
                sender = IMSender(
                    cookies, self_uid or conv.get("self_uid") or "",
                    settings_get=_get, audit=_audit, account_id=aid)
                try:
                    res = await sender.send_text(
                        peer_uid=uid, text=text,
                        conversation_id_=conv.get("conversation_id"),
                        ticket=conv.get("ticket") or "",
                        conversation_short_id=conv.get("conversation_short_id"),
                        dry_run=dry_run, confirm=confirm, auto_ticket=False)
                    status = "dry_run" if res.get("dry_run") else "sent"
                    row: Dict[str, Any] = {
                        "user_id": uid, "status": status,
                        "resolved": True,
                        "conversation_id": conv.get("conversation_id"),
                        "server_message_id": res.get("server_message_id"),
                    }
                    if status == "dry_run":
                        row["preview"] = res.get("message_preview")
                    results.append(row)
                    _count(status)
                except SendBlocked as e:
                    results.append({
                        "user_id": uid, "status": "blocked",
                        "resolved": True, "reason": e.reason,
                        "layer": e.layer,
                    })
                    _count("blocked")
                    # 配额/总开关被拦后继续只会重复失败; 明确标记剩余未执行。
                    if e.layer in ("limits", "kill_switch", "allow_write",
                                   "im_mode", "confirm"):
                        for rest in targets[idx + 1:]:
                            results.append({
                                "user_id": rest, "status": "skipped",
                                "resolved": False,
                                "reason": "batch stopped: %s" % e.reason,
                            })
                            _count("skipped")
                        break
                except SendError as e:
                    results.append({
                        "user_id": uid, "status": "failed",
                        "resolved": True, "reason": str(e)[:400],
                    })
                    _count("failed")
                except Exception as e:                      # noqa: BLE001
                    results.append({
                        "user_id": uid, "status": "failed",
                        "resolved": True,
                        "reason": ("%s: %s" % (type(e).__name__, e))[:400],
                    })
                    _count("failed")
    finally:
        _audit("im.bulk.done", True,
               {"batch_id": batch_id, "counts": counts,
                "excluded": len(excluded)})
        await _flush_audit()

    if (not dry_run) or counts["blocked"] > 0:
        if counts["blocked"] > 0:
            lvl, title = "warn", "批量私信触发安全闸门拦截"
        elif counts["failed"] > 0:
            lvl, title = "warn", "批量私信完成（含失败项）"
        else:
            lvl, title = "success", "批量私信发送完成"
        _notify(
            _im_owner_id(aid),
            lvl,
            "engagement",
            title,
            "账号 %s：目标 %d，已发 %d，拦截 %d，失败 %d，未建会话 %d" % (
                aid, len(targets), counts["sent"], counts["blocked"],
                counts["failed"], counts["unresolved"]),
            payload={"account_id": aid, "batch_id": batch_id,
                     "dry_run": dry_run, "counts": counts},
        )

    return {
        "ok": counts["failed"] == 0 and counts["blocked"] == 0,
        "batch_id": batch_id,
        "account_id": aid,
        "room_id": b.room_id,
        "dry_run": dry_run,
        "requested": requested,
        "targets": len(targets),
        "truncated": truncated,
        "excluded": excluded,
        "guards": guards,
        "gates": gate_st,
        "counts": counts,
        "results": results,
        "next_step": ("这是演练结果, 未发送任何消息。真实发送需 dry_run=false + "
                      "confirm=true 且发送闸门全开。"
                      if dry_run else
                      "unresolved 表示对方与当前账号没有会话; "
                      "当前通道无法给陌生人创建会话, 不要自动重试。"),
    }


@router.get("/api/im/send/gates")
def im_send_gates(request: Request = None) -> Dict[str, Any]:
    """查看发送闸门当前状态 (不发送任何东西)，并返回真实发送综合生效状态（含协议发信授权）。"""
    from ..im_send import SendGate
    sg = _h()._settings()
    g = SendGate(lambda p, d=None: sg.get(p, d))
    st = g.check(dry_run=True, confirm=False)
    auto_enabled = bool(sg.get("im.auto_reply_enabled", False))
    auto_dry_run = bool(sg.get("im.auto_reply_dry_run", True))
    allow_protocol = bool(sg.get("im.allow_protocol_send", False))
    st["im.auto_reply_enabled"] = auto_enabled
    st["im.auto_reply_dry_run"] = auto_dry_run
    st["im.allow_protocol_send"] = allow_protocol
    blockers = _send_blockers(st)
    real_dm_enabled = (
        bool(st.get("security.allow_write"))
        and not bool(st.get("im.kill_switch"))
        and str(st.get("im.mode") or "draft") != "draft"
        and allow_protocol
        and not bool(st.get("im.require_human_confirm"))
    )
    auto_reply_real = bool(real_dm_enabled and auto_enabled and not auto_dry_run)
    # 探测当前可用真实发信传输通道（不启动浏览器、不发网络请求）
    browser_st: Dict[str, Any] = {"available": False, "reason": ""}
    desktop_st: Dict[str, Any] = {"has_state": False, "matched_uid": False}
    try:
        from .. import douyin_browser_channel as _dbc
        browser_st = _dbc.browser_channel_status()
    except Exception:
        pass
    try:
        from .. import im_desktop as _idd
        desktop_st = _idd.desktop_im_status()
    except Exception:
        pass
    if browser_st.get("available"):
        active_transport = "browser_web_ui"
        active_label = "官方浏览器通道（Chrome/Edge · 防 KICK）"
    elif desktop_st.get("has_state"):
        active_transport = "desktop"
        active_label = "桌面 IM 通道（aid=339757 · 零 KICK）"
    else:
        active_transport = "protocol_only"
        active_label = "仅纯协议兜底（存在 KICK 掉线风险）"
    from ..session_guard import all_session_health
    sh = all_session_health()
    u = _h()._current_user(request) if request is not None else _h().get_current_user()
    if (u or {}).get("role") != "admin":
        uid = str((u or {}).get("id") or "").strip()
        if not uid:
            sh = {}
        else:
            owned_aids = {
                a.account_id
                for a in _h().store().list(owner_id=uid, is_admin=False)
            }
            sh = {aid: info for aid, info in sh.items() if aid in owned_aids}
    return {
        "gates": st,
        "blocked_reasons": blockers,
        "real_dm_send_enabled": real_dm_enabled,
        "auto_reply_enabled": auto_enabled,
        "auto_reply_dry_run": auto_dry_run,
        "auto_reply_real_send_enabled": auto_reply_real,
        "session_health": sh,
        "transport_status": {
            "active_transport": active_transport,
            "active_label": active_label,
            "browser_channel": browser_st,
            "desktop_im": desktop_st,
        },
    }


def _send_blockers(st: Dict[str, Any]) -> List[str]:
    out = []
    if st.get("im.kill_switch"):
        out.append("私信急停开关 (im.kill_switch) 已开启")
    if not st.get("security.allow_write"):
        out.append("写操作总开关 (security.allow_write) 未开启")
    if st.get("im.mode") == "draft":
        out.append("私信模式 (im.mode=draft) 当前仅允许草稿")
    if not st.get("im.allow_protocol_send"):
        out.append("纯协议发信授权开关 (im.allow_protocol_send) 未开启")
    if st.get("im.require_human_confirm"):
        out.append("需人工确认凭证 (im.require_human_confirm=true)")
    if st.get("im.auto_reply_dry_run"):
        out.append("私信自动回复处于试跑模式 (im.auto_reply_dry_run=true)")
    return out


# ---------------- X1: IM WS 收信客户端 (默认不自动启动) ----------------

class ImWsStartIn(BaseModel):
    account_id: Optional[str] = None
    channel: str = "frontier-im"          # frontier-im | frontier-pc
    first_frame_hex: Optional[str] = None  # 可配置首帧 (十六进制)
    subscribe: bool = False                # 发送 77B subscribe 探针
    heartbeat_interval: float = 25.0
    max_retries: int = 8


def _im_ws_client(account_id: Optional[str] = None):
    from ..im_ws import get_ws_client
    return get_ws_client(account_id)


@router.post("/api/im/ws/start")
def im_ws_start(b: Optional[ImWsStartIn] = None) -> Dict[str, Any]:
    """启动后台 IM WS 收信 (只读)。默认不自动启动, 需显式调用。"""
    b = b or ImWsStartIn()
    if b.channel not in ("frontier-im", "frontier-pc"):
        raise HTTPException(status_code=400,
                            detail="channel 必须是 frontier-im 或 frontier-pc")
    hexstr = (b.first_frame_hex or "").strip()
    if hexstr:
        try:
            bytes.fromhex(hexstr)
        except ValueError:
            raise HTTPException(status_code=400,
                                detail="first_frame_hex 不是合法十六进制")
    aid = _h()._account_or_409(b.account_id).account_id
    client = _im_ws_client(aid)
    st = client.status()
    if st.get("running"):
        return {"ok": True, "already_running": True, "status": st}
    out = client.start(
        account_id=aid, channel=b.channel,
        first_frame_hex=hexstr or None, subscribe=b.subscribe,
        heartbeat_interval=b.heartbeat_interval, max_retries=b.max_retries)
    return {"ok": True, "already_running": False, "status": out}


@router.post("/api/im/ws/stop")
def im_ws_stop(account_id: Optional[str] = None) -> Dict[str, Any]:
    """停止指定账号的后台 IM WS 收信。"""
    from ..im_ws import stop_ws_client
    aid = _h()._account_or_409(account_id).account_id
    return {"ok": True, "account_id": aid,
            "status": stop_ws_client(aid)}


@router.get("/api/im/ws/status")
def im_ws_status(account_id: Optional[str] = None,
                 all_clients: bool = False) -> Dict[str, Any]:
    """收到帧数 / 解析成功数 / 落库数 / 最后错误等运行态。"""
    if all_clients:
        from ..im_ws import all_ws_clients
        owner_id, is_admin = _h()._tenant_scope()
        clients = all_ws_clients()
        if not is_admin:
            allowed_aids = {
                a.account_id
                for a in _h().store().list(owner_id=owner_id, is_admin=False)
            }
            return {
                "clients": [
                    st for c in clients
                    for st in (c.status(),)
                    if str(st.get("account_id") or "") in allowed_aids
                ]
            }
        return {"clients": [c.status() for c in clients]}
    aid = _h()._account_or_409(account_id).account_id
    return _im_ws_client(aid).status()


class ImSessionImportStrong(BaseModel):
    content: str = ""
    account_id: Optional[str] = None
    create: Annotated[bool, BeforeValidator(
        bool_parser("create", True))] = True
    label: str = ""
    dry_run: Annotated[bool, BeforeValidator(
        bool_parser("dry_run", True))] = False


@router.post("/api/im/session_import")
async def im_session_import_any(b: ImSessionImportStrong, request: Request) -> Dict[str, Any]:
    u = _h()._current_user(request)
    uid = str((u or {}).get("id") or "").strip()
    is_admin = ((u or {}).get("role") == "admin")
    if not is_admin and not uid:
        raise HTTPException(status_code=401, detail="需要登录")
    if b.account_id and b.account_id != "new":
        try:
            _h().store().get(b.account_id)
        except KeyError:
            pass
        else:
            _h()._verify_account_owner(b.account_id, request)
    """粘贴导入 IM 会话 — 支持「导入到现号」与「导入即建号」(账号库为空的
    唯一免扫码兜底入口, W4b)。目标账号按优先级: 显式 account_id →
    IM 探测 self uid 匹配的现号 → create 允许时建新号。"""
    try:
        return await _h()._im_session_import_core(
            b.content, account_id=b.account_id or "",
            create=_h()._as_bool_or_400(b.create, "create", True),
            label=b.label or "",
            dry_run=_h()._as_bool_or_400(b.dry_run, "dry_run", True),
            owner_id=(uid or "admin"),
            is_admin=is_admin)
    except KeyError as e:
        raise HTTPException(status_code=404, detail=str(e))
