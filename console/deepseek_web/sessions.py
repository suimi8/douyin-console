# -*- coding: utf-8 -*-
"""DeepSeek Web 会话持久化：**每个用户只保留一条会话**。

为什么需要
----------
DeepSeek 网页端每次 ``chat_session/create`` 都会在账号里留下一条对话记录。
如果每个 API 请求都新建会话，账号的「历史对话」会迅速膨胀。本模块按
``(provider_id, user_key)`` 只保留一条记录，并复用上游 ``chat_session_id``；
用户主动「新对话」时才删除旧会话并重建。

表结构
------
``ds_web_sessions``
    provider_id / user_key / credential_id / chat_session_id /
    last_message_id / sent_user_count / history_sig / title / model /
    created_at / updated_at

``history_sig`` 是「除最后一条用户消息以外的历史」的哈希。调用方每次传入
完整 messages；签名不变说明是同一轮续聊，直接复用上游会话；签名变化
（编辑/重置/换话题）则重建会话并重放。
"""
from __future__ import annotations

import hashlib
import json
import time
from typing import Any, Dict, List, Optional

DDL = """
CREATE TABLE IF NOT EXISTS ds_web_sessions (
    provider_id     TEXT NOT NULL,
    user_key        TEXT NOT NULL,
    credential_id   TEXT,
    chat_session_id TEXT,
    last_message_id INTEGER,
    sent_user_count INTEGER NOT NULL DEFAULT 0,
    history_sig     TEXT,
    system_sig      TEXT,
    title           TEXT,
    model           TEXT,
    created_at      REAL NOT NULL,
    updated_at      REAL NOT NULL,
    PRIMARY KEY (provider_id, user_key)
);
CREATE INDEX IF NOT EXISTS ix_ds_web_updated
    ON ds_web_sessions(updated_at);
"""


def ensure_schema(store: Any) -> None:
    """幂等建表（在 lifespan 中调用一次；失败不阻断启动）。"""
    lock = getattr(store, "_lock", None)
    try:
        if lock is not None:
            with lock:
                store._conn.executescript(DDL)
                store._conn.commit()
        else:
            store._conn.executescript(DDL)
            store._conn.commit()
    except Exception:
        # Store 内部实现变化时退化为逐条执行，仍保持幂等。
        for stmt in [s.strip() for s in DDL.split(";") if s.strip()]:
            try:
                if lock is not None:
                    with lock:
                        store._conn.execute(stmt)
                        store._conn.commit()
                else:
                    store._conn.execute(stmt)
                    store._conn.commit()
            except Exception:
                pass
    # 旧库补列（CREATE TABLE IF NOT EXISTS 不会加列）。
    try:
        cols = {r["name"] for r in store.query("PRAGMA table_info(ds_web_sessions)")}
        if "system_sig" not in cols:
            with lock:
                store._conn.execute(
                    "ALTER TABLE ds_web_sessions ADD COLUMN system_sig TEXT")
                store._conn.commit()
    except Exception:
        pass


def history_signature(messages: List[Dict[str, str]]) -> str:
    """计算「历史部分」签名：忽略最后一条 user，只看之前的消息。"""
    prior = []
    for m in messages or []:
        role = str(m.get("role") or "")
        if role not in ("system", "user", "assistant"):
            continue
        prior.append([role, str(m.get("content") or "")])
    if prior and prior[-1][0] == "user":
        prior = prior[:-1]
    raw = json.dumps(prior, ensure_ascii=False, sort_keys=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


def last_user_text(messages: List[Dict[str, str]]) -> str:
    for m in reversed(messages or []):
        if str(m.get("role") or "") == "user":
            return str(m.get("content") or "")
    return ""


def get(store: Any, provider_id: str, user_key: str) -> Optional[Dict[str, Any]]:
    return store.query_one(
        "SELECT * FROM ds_web_sessions WHERE provider_id=? AND user_key=?",
        (provider_id, user_key))


def list_sessions(store: Any, provider_id: Optional[str] = None,
                  limit: int = 200) -> List[Dict[str, Any]]:
    if provider_id:
        return store.query(
            "SELECT * FROM ds_web_sessions WHERE provider_id=? "
            "ORDER BY updated_at DESC LIMIT ?", (provider_id, int(limit)))
    return store.query(
        "SELECT * FROM ds_web_sessions ORDER BY updated_at DESC LIMIT ?",
        (int(limit),))


async def save(store: Any, provider_id: str, user_key: str,
               credential_id: str, chat_session_id: str,
               last_message_id: Optional[int], sent_user_count: int,
               history_sig: str, system_sig: str = "", title: str = "",
               model: str = "") -> None:
    now = time.time()
    await store.submit(
        "INSERT INTO ds_web_sessions(provider_id,user_key,credential_id,"
        "chat_session_id,last_message_id,sent_user_count,history_sig,"
        "system_sig,title,model,created_at,updated_at) VALUES(__PH__) "
        "ON CONFLICT(provider_id,user_key) DO UPDATE SET "
        "credential_id=excluded.credential_id,"
        "chat_session_id=excluded.chat_session_id,"
        "last_message_id=excluded.last_message_id,"
        "sent_user_count=excluded.sent_user_count,"
        "history_sig=excluded.history_sig,"
        "system_sig=excluded.system_sig,"
        "title=CASE WHEN excluded.title<>'' THEN excluded.title ELSE title END,"
        "model=excluded.model,updated_at=excluded.updated_at",
        (provider_id, user_key, credential_id, chat_session_id,
         int(last_message_id) if last_message_id is not None else None,
         int(sent_user_count), history_sig, system_sig or "", title or "",
         model or "", now, now))
    await store.flush()


async def touch(store: Any, provider_id: str, user_key: str) -> None:
    await store.submit(
        "UPDATE ds_web_sessions SET updated_at=? WHERE provider_id=? AND user_key=?",
        (time.time(), provider_id, user_key))
    await store.flush()


async def delete(store: Any, provider_id: str, user_key: str) -> Optional[Dict[str, Any]]:
    row = get(store, provider_id, user_key)
    await store.submit(
        "DELETE FROM ds_web_sessions WHERE provider_id=? AND user_key=?",
        (provider_id, user_key))
    await store.flush()
    return row


async def delete_provider(store: Any, provider_id: str) -> List[Dict[str, Any]]:
    rows = list_sessions(store, provider_id, limit=100000)
    await store.submit("DELETE FROM ds_web_sessions WHERE provider_id=?",
                       (provider_id,))
    await store.flush()
    return rows


async def prune(store: Any, max_rows: int = 500,
                ttl_days: float = 30.0) -> List[Dict[str, Any]]:
    """限制会话总数与 TTL，返回被清理的行（调用方可删除上游会话）。"""
    removed: List[Dict[str, Any]] = []
    now = time.time()
    if ttl_days > 0:
        cutoff = now - ttl_days * 86400
        old = store.query(
            "SELECT * FROM ds_web_sessions WHERE updated_at<? LIMIT 200",
            (cutoff,))
        for r in old:
            removed.append(r)
            await store.submit(
                "DELETE FROM ds_web_sessions WHERE provider_id=? AND user_key=?",
                (r["provider_id"], r["user_key"]))
    total = store.query_one("SELECT COUNT(*) n FROM ds_web_sessions")["n"]
    if max_rows > 0 and total > max_rows:
        extra = store.query(
            "SELECT * FROM ds_web_sessions ORDER BY updated_at ASC LIMIT ?",
            (int(total - max_rows),))
        for r in extra:
            if any(x["provider_id"] == r["provider_id"]
                   and x["user_key"] == r["user_key"] for x in removed):
                continue
            removed.append(r)
            await store.submit(
                "DELETE FROM ds_web_sessions WHERE provider_id=? AND user_key=?",
                (r["provider_id"], r["user_key"]))
    if removed:
        await store.flush()
    return removed


def stats(store: Any, provider_id: Optional[str] = None) -> Dict[str, Any]:
    if provider_id:
        row = store.query_one(
            "SELECT COUNT(*) n, COALESCE(SUM(sent_user_count),0) turns "
            "FROM ds_web_sessions WHERE provider_id=?", (provider_id,))
    else:
        row = store.query_one(
            "SELECT COUNT(*) n, COALESCE(SUM(sent_user_count),0) turns "
            "FROM ds_web_sessions")
    return {"sessions": int(row["n"] or 0), "turns": int(row["turns"] or 0)}
