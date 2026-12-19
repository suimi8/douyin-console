# -*- coding: utf-8 -*-
"""评论 AI 自动回复任务与 AI Web 助手会话历史。"""
from __future__ import annotations

import json
import time
from typing import Any, Dict, List, Optional

class AiInteractionMixin:
    """评论 AI 自动回复任务与 AI Web 助手会话历史。"""

    # ------------------------------------------------------------ 评论 AI
    def comment_ai_exists(self, account_id: str, cid: str) -> bool:
        row = self.query_one(
            "SELECT status, created_at FROM comment_ai_jobs "
            "WHERE account_id=? AND cid=? ORDER BY id DESC LIMIT 1",
            (account_id, str(cid or "")))
        if not row:
            return False
        # 发布失败不能永久占坑：等 10 分钟后允许重新尝试，
        # 否则用户重新登录/修复网络后这条评论永远被跳过。
        if str(row.get("status") or "") == "failed":
            try:
                return (time.time() - float(row.get("created_at") or 0)) < 600
            except Exception:
                return False
        return True

    def comment_ai_get(self, account_id: str, cid: str) -> Optional[Dict[str, Any]]:
        return self.query_one(
            "SELECT * FROM comment_ai_jobs WHERE account_id=? AND cid=?",
            (account_id, str(cid or "")))

    def comment_ai_text_seen(self, account_id: str, aweme_id: str,
                             text: str) -> bool:
        """该作品下是否已经发过一模一样的回复（防自循环兜底）。"""
        t = str(text or "").strip()
        if not t:
            return False
        row = self.query_one(
            "SELECT 1 AS hit FROM comment_ai_jobs WHERE account_id=? "
            "AND aweme_id=? AND out_text=? AND status='sent' LIMIT 1",
            (account_id, str(aweme_id or ""), t))
        return bool(row)

    async def mark_comment_ai_bot_reply(self, account_id: str, aweme_id: str,
                                        bot_cid: str, *, parent_cid: Optional[str],
                                        root_cid: str, text: str,
                                        peer_uid: str = "") -> None:
        """把机器人自己发出的回复 cid 记入已处理表，避免下一轮自问自答。"""
        if not bot_cid:
            return
        now = time.time()
        await self.write_comment_ai({
            "account_id": account_id, "aweme_id": str(aweme_id or ""),
            "aweme_desc": "", "cid": str(bot_cid),
            "parent_cid": parent_cid, "root_cid": root_cid,
            "peer_uid": peer_uid or "", "peer_name": "碎米",
            "in_text": "", "out_text": text, "status": "sent",
            "reason": "bot_reply", "model": "", "error": None,
            "created_at": now, "sent_at": now,
        })

    async def write_comment_ai(self, row: Dict[str, Any]) -> None:
        now = time.time()
        await self.submit(
            "INSERT INTO comment_ai_jobs(account_id,aweme_id,aweme_desc,cid,"
            "parent_cid,root_cid,peer_uid,peer_name,in_text,out_text,status,"
            "reason,model,error,created_at,sent_at,resolved_at,resolved_by)"
            " VALUES(__PH__) "
            "ON CONFLICT(account_id,cid) DO UPDATE SET "
            "out_text=COALESCE(excluded.out_text,comment_ai_jobs.out_text),"
            "status=excluded.status,reason=excluded.reason,model=excluded.model,"
            "error=excluded.error,sent_at=COALESCE(excluded.sent_at,comment_ai_jobs.sent_at)",
            (row.get("account_id"), str(row.get("aweme_id") or ""),
             (row.get("aweme_desc") or "")[:300], str(row.get("cid") or ""),
             row.get("parent_cid"), row.get("root_cid"), row.get("peer_uid"),
             (row.get("peer_name") or "")[:80], (row.get("in_text") or "")[:2000],
             row.get("out_text"), row.get("status") or "pending",
             row.get("reason"), row.get("model"), row.get("error"),
             row.get("created_at") or now, row.get("sent_at"),
             row.get("resolved_at"), row.get("resolved_by")))
        await self.flush()

    def comment_ai_job(self, rid: int) -> Optional[Dict[str, Any]]:
        return self.query_one("SELECT * FROM comment_ai_jobs WHERE id=?", (int(rid),))

    def comment_ai_jobs(self, account_id: str, status: Optional[str] = None,
                        limit: int = 100) -> List[Dict[str, Any]]:
        sql = "SELECT * FROM comment_ai_jobs WHERE account_id=?"
        args: List[Any] = [account_id]
        if status:
            sql += " AND status=?"
            args.append(status)
        sql += " ORDER BY created_at DESC, id DESC LIMIT ?"
        args.append(int(limit))
        return self.query(sql, tuple(args))

    def comment_ai_stats(self, account_id: str) -> Dict[str, int]:
        out: Dict[str, int] = {}
        for r in self.query(
                "SELECT status, COUNT(*) n FROM comment_ai_jobs "
                "WHERE account_id=? GROUP BY status", (account_id,)):
            out[str(r["status"])] = int(r["n"])
        return out

    def comment_ai_sent_since(self, account_id: str, since: float) -> int:
        row = self.query_one(
            "SELECT COUNT(*) AS n FROM comment_ai_jobs WHERE account_id=? "
            "AND status='sent' AND COALESCE(sent_at, created_at)>=?",
            (account_id, float(since)))
        return int((row or {}).get("n") or 0)

    def comment_ai_peer_last(self, account_id: str, peer_uid: str) -> float:
        row = self.query_one(
            "SELECT MAX(COALESCE(sent_at, created_at)) AS t FROM comment_ai_jobs "
            "WHERE account_id=? AND peer_uid=? AND status='sent'",
            (account_id, str(peer_uid or "")))
        return float((row or {}).get("t") or 0.0)

    def claim_comment_ai(self, rid: int) -> bool:
        """SEC-20: 原子 CAS 认领一条待处理任务: 将 status 从 pending/draft 更新为 sending"""
        with self._lock:
            cur = self._conn.cursor()
            cur.execute(
                "UPDATE comment_ai_jobs SET status='sending' "
                "WHERE id=? AND status IN ('pending', 'draft')",
                (int(rid),)
            )
            self._conn.commit()
            affected = cur.rowcount
            try:
                cur.close()
            except Exception:
                pass
            return affected > 0

    async def resolve_comment_ai(self, rid: int, status: str,
                                 out_text: str = "", by: str = "api") -> bool:
        await self.submit(
            "UPDATE comment_ai_jobs SET status=?,"
            " out_text=COALESCE(NULLIF(?,''),out_text),"
            " resolved_at=?,resolved_by=? WHERE id=?",
            (status, out_text, time.time(), by, int(rid)))
        await self.flush()
        return True

    async def prune_comment_ai(self, days: int = 90) -> None:
        """清理过期审计记录；pending 永久保留供人工处理。"""
        cutoff = time.time() - max(1, int(days)) * 86400
        await self.submit(
            "DELETE FROM comment_ai_jobs WHERE created_at<? AND status<>'pending'",
            (cutoff,))
        await self.flush()

    def comment_ai_targets(self, account_id: str) -> List[Dict[str, Any]]:
        return self.query(
            "SELECT * FROM comment_ai_targets WHERE account_id=? "
            "ORDER BY last_scan_at DESC", (account_id,))

    async def upsert_comment_ai_target(self, account_id: str, aweme_id: str,
                                       desc: str = "", enabled: bool = True,
                                       last_error: Optional[str] = None) -> None:
        await self.submit(
            "INSERT INTO comment_ai_targets(account_id,aweme_id,desc,enabled,"
            "last_scan_at,last_error) VALUES(__PH__) "
            "ON CONFLICT(account_id,aweme_id) DO UPDATE SET "
            "desc=excluded.desc,enabled=excluded.enabled,"
            "last_error=excluded.last_error",
            (account_id, str(aweme_id), (desc or "")[:300], int(bool(enabled)),
             time.time(), last_error))

    async def touch_comment_ai_target(self, account_id: str, aweme_id: str,
                                      error: Optional[str] = None) -> None:
        await self.submit(
            "UPDATE comment_ai_targets SET last_scan_at=?,last_error=? "
            "WHERE account_id=? AND aweme_id=?",
            (time.time(), error, account_id, str(aweme_id)))

    # ------------------------------------------------------------ AI Web 助手
    def ai_chat_session(self, user_key: str) -> Optional[Dict[str, Any]]:
        return self.query_one(
            "SELECT * FROM ai_chat_sessions WHERE user_key=?", (user_key,))

    def ai_chat_sessions(self, limit: int = 100) -> List[Dict[str, Any]]:
        return self.query(
            "SELECT * FROM ai_chat_sessions ORDER BY updated_at DESC LIMIT ?",
            (int(limit),))

    async def ai_chat_touch(self, user_key: str, title: str = "") -> None:
        now = time.time()
        await self.submit(
            "INSERT INTO ai_chat_sessions(user_key,title,created_at,updated_at,"
            "message_count,reset_at) VALUES(__PH__) "
            "ON CONFLICT(user_key) DO UPDATE SET "
            "title=CASE WHEN excluded.title<>'' THEN excluded.title ELSE ai_chat_sessions.title END,"
            "updated_at=excluded.updated_at,"
            "message_count=ai_chat_sessions.message_count+1",
            (user_key, (title or "")[:120], now, now, 1, None))
        await self.flush()

    async def ai_chat_append(self, user_key: str, role: str, content: str,
                             meta: Optional[Dict[str, Any]] = None) -> None:
        now = time.time()
        await self.submit(
            "INSERT INTO ai_chat_messages(user_key,role,content,meta,created_at,owner_id)"
            " VALUES(__PH__)",
            (user_key, role, content, json.dumps(meta or {}, ensure_ascii=False,
                                                 default=str), now,
             self._current_owner()))
        await self.flush()

    def ai_chat_messages(self, user_key: str, limit: int = 100) -> List[Dict[str, Any]]:
        rows = self.query(
            "SELECT * FROM ai_chat_messages WHERE user_key=? "
            "ORDER BY id DESC LIMIT ?", (user_key, int(limit)))
        rows.reverse()
        return rows

    async def ai_chat_trim(self, user_key: str, keep: int = 200) -> None:
        """每个用户只保留最近 N 条消息，避免 Web 端历史无限增长。"""
        keep = max(10, int(keep))
        await self.submit(
            "DELETE FROM ai_chat_messages WHERE user_key=? AND id NOT IN ("
            " SELECT id FROM ai_chat_messages WHERE user_key=? "
            " ORDER BY id DESC LIMIT ?)",
            (user_key, user_key, keep))
        await self.flush()

    async def ai_chat_clear(self, user_key: str) -> int:
        row = self.query_one(
            "SELECT COUNT(*) n FROM ai_chat_messages WHERE user_key=?", (user_key,))
        await self.submit("DELETE FROM ai_chat_messages WHERE user_key=?", (user_key,))
        await self.submit("DELETE FROM ai_chat_sessions WHERE user_key=?", (user_key,))
        await self.flush()
        return int((row or {}).get("n") or 0)

    def ai_chat_stats(self) -> Dict[str, int]:
        s = self.query_one("SELECT COUNT(*) n FROM ai_chat_sessions") or {}
        m = self.query_one("SELECT COUNT(*) n FROM ai_chat_messages") or {}
        return {"sessions": int(s.get("n") or 0), "messages": int(m.get("n") or 0)}

__all__ = [
    "AiInteractionMixin",
]
