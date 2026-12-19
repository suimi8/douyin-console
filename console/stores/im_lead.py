# -*- coding: utf-8 -*-
"""私信会话/消息落库、IM 自动回复、会话级防重记账与线索获客。"""
from __future__ import annotations

import json
import time
from typing import Any, Dict, List, Optional, Sequence

_WRITE_TIMEOUT = 15.0

class ImLeadMixin:
    """私信会话/消息落库、IM 自动回复、会话级防重记账与线索获客。"""

    # --------------------------------------------------------------- IM 落库
    async def write_im_conversations(self, account_id: str,
                                     rows: List[Dict[str, Any]], *,
                                     timeout: Optional[float] = _WRITE_TIMEOUT,
                                     strict: bool = False) -> int:
        """按 account_id + conversation_id 幂等写入，返回已提交的 UPSERT 数。"""
        if not rows:
            return 0
        now = time.time()
        # pinned 列 NOT NULL: 服务端没下发 setting 的行不能显式插 NULL。把
        # 这两类拆开写：未下发时 INSERT 省略 pinned（新行走 DEFAULT 0，
        # 冲突时完全不碰 pinned）；明确下发时才用 excluded.pinned 覆盖。
        unpinned_payload = []
        pinned_payload = []
        for r in rows:
            if not r.get("conversation_id"):
                continue
            pin = r.get("pinned")
            if pin is not None:
                pin = 1 if pin else 0
            common = (
                account_id, r.get("conversation_id") or "", r.get("peer_uid"),
                r.get("peer_sec_uid"), r.get("conversation_short_id"),
                r.get("conv_type") or r.get("type"),
                json.dumps(r.get("ext") or {},
                           ensure_ascii=False, default=str),
                r.get("create_time"), r.get("update_time"), now,
                r.get("nickname"), r.get("avatar"),
                r.get("pinned_at"), r.get("muted"), r.get("favorite"),
            )
            if pin is None:
                unpinned_payload.append(common)
            else:
                pinned_payload.append(common[:12] + (pin,) + common[12:])
        if not unpinned_payload and not pinned_payload:
            return 0

        common_update = (
            # 保留已解析的 nickname/avatar：重同步不能把昵称冲掉，群名直接保留
            # 设置类字段只在服务端本轮明确下发时才覆盖本地值。
            "ON CONFLICT(account_id,conversation_id) DO UPDATE SET "
            "peer_uid=excluded.peer_uid,"
            "peer_sec_uid=COALESCE(NULLIF(excluded.peer_sec_uid,''),"
            "                     im_conversations.peer_sec_uid),"
            "conversation_short_id=COALESCE(excluded.conversation_short_id,"
            "                     im_conversations.conversation_short_id),"
            "conv_type=excluded.conv_type,ext=excluded.ext,"
            "create_time=COALESCE(im_conversations.create_time,"
            "                     excluded.create_time),"
            "update_time=COALESCE(excluded.update_time,"
            "                     im_conversations.update_time),"
            "nickname=COALESCE(NULLIF(excluded.nickname,''),"
            "                  im_conversations.nickname),"
            "avatar=COALESCE(NULLIF(excluded.avatar,''),"
            "                im_conversations.avatar),"
            "pinned_at=COALESCE(excluded.pinned_at,"
            "                   im_conversations.pinned_at),"
            "muted=COALESCE(excluded.muted, im_conversations.muted),"
            "favorite=COALESCE(excluded.favorite, im_conversations.favorite),"
            "synced_at=excluded.synced_at")
        insert = (
            "INSERT INTO im_conversations(account_id,"
            "conversation_id,peer_uid,peer_sec_uid,conversation_short_id,"
            "conv_type,ext,create_time,update_time,synced_at,nickname,avatar,")
        return await self._write_confirmed([
            (insert + "pinned_at,muted,favorite) VALUES(__PH__) " + common_update,
             unpinned_payload),
            (insert + "pinned,pinned_at,muted,favorite) VALUES(__PH__) " + common_update +
             ",pinned=COALESCE(excluded.pinned, im_conversations.pinned)",
             pinned_payload),
        ], timeout=timeout, strict=strict)

    async def im_update_conv_profile(self, account_id: str,
                                     conversation_id: str,
                                     nickname: Optional[str],
                                     avatar: Optional[str]) -> None:
        """回填会话对方昵称/头像（profile_at 记录解析时间）。"""
        await self.submit(
            "UPDATE im_conversations SET nickname=?, avatar=?, profile_at=? "
            "WHERE account_id=? AND conversation_id=?",
            (nickname, avatar, time.time(), account_id, conversation_id))

    async def set_im_conv_pinned(self, account_id: str,
                                 conversation_id: str,
                                 pinned: bool) -> bool:
        """本地置顶/取消置顶；返回是否命中了已有会话。

        服务端 #51 设置信息缺失时由控制台补位。直接执行 + commit（不走
        写协程）以便把 rowcount 同步返回给 API；锁与写协程保持一致。
        """
        pinned_at = time.time() if pinned else None
        with self._lock:
            cur = self._conn.execute(
                "UPDATE im_conversations SET pinned=?, pinned_at=? "
                "WHERE account_id=? AND conversation_id=?",
                (1 if pinned else 0, pinned_at, account_id, conversation_id))
            n = cur.rowcount
            self._conn.commit()
            cur.close()
        return bool(n > 0)

    def delete_im_conversations(self, account_id: str,
                                conversation_ids: List[str],
                                with_messages: bool = True) -> Dict[str, int]:
        """直接删除会话记录（含置顶行）；可选同时删除该会话消息。"""
        ids = [str(x) for x in (conversation_ids or []) if str(x).strip()]
        if not ids:
            return {"conversations": 0, "messages": 0}
        # SQLite 变量上限保守处理
        ids = ids[:400]
        qs = ",".join("?" for _ in ids)
        with self._lock:
            cur = self._conn.execute(
                "DELETE FROM im_conversations WHERE account_id=? "
                "AND conversation_id IN (%s)" % qs,
                [account_id] + ids)
            n_conv = cur.rowcount
            n_msg = 0
            if with_messages:
                cur2 = self._conn.execute(
                    "DELETE FROM im_messages WHERE account_id=? "
                    "AND conversation_id IN (%s)" % qs,
                    [account_id] + ids)
                n_msg = cur2.rowcount
                cur2.close()
            self._conn.commit()
            cur.close()
        return {"conversations": int(n_conv), "messages": int(n_msg)}

    def im_convs_missing_profile(self, account_id: str,
                                 limit: int = 50,
                                 force: bool = False,
                                 only_with_messages: bool = False) -> List[Dict[str, Any]]:
        """找出「有 peer_sec_uid 但还没有昵称」的会话，供反查。"""
        sql = ("SELECT conversation_id, peer_uid, peer_sec_uid FROM im_conversations "
               "WHERE account_id=? AND peer_sec_uid IS NOT NULL "
               "AND peer_sec_uid <> ''")
        if only_with_messages:
            sql += (" AND EXISTS (SELECT 1 FROM im_messages m"
                    " WHERE m.account_id=im_conversations.account_id"
                    " AND m.conversation_id=im_conversations.conversation_id)")
        if not force:
            sql += " AND (nickname IS NULL OR nickname = '')"
        sql += " ORDER BY COALESCE(update_time, create_time) DESC LIMIT ?"
        return self.query(sql, (account_id, int(limit)))

    async def write_im_messages(self, account_id: str,
                                rows: List[Dict[str, Any]], *,
                                timeout: Optional[float] = _WRITE_TIMEOUT,
                                strict: bool = False) -> int:
        """返回本次已提交的 UPSERT 数（含更新，不是新增或入队数）。

        strict 模式下有批次回滚或被忽略就报错；超时无法确认结果，抛 TimeoutError。
        """
        if not rows:
            return 0
        now = time.time()
        payload = [
            (account_id, str(r.get("server_message_id") or ""),
             r.get("conversation_id"), r.get("conversation_short_id"),
             r.get("message_type"), r.get("sender_uid"),
             json.dumps(r.get("sec_sender") or {}, ensure_ascii=False,
                        default=str),
             r.get("content"),
             json.dumps(r.get("ext") or {}, ensure_ascii=False, default=str),
             r.get("create_time"), r.get("version"), r.get("status"), now,
             # content_obj: 完整内容 JSON (dict→json; 缺失为 NULL)
             json.dumps(r.get("content_obj"),
                        ensure_ascii=False, default=str)
             if isinstance(r.get("content_obj"), dict) else None)
            for r in rows if r.get("server_message_id")]
        if not payload:
            return 0
        sql = (
            "INSERT INTO im_messages(account_id,server_message_id,"
            "conversation_id,conversation_short_id,message_type,sender_uid,"
            "sec_sender,content,ext,create_time,msg_version,status,synced_at,"
            "content_obj)"
            " VALUES(__PH__)"
            " ON CONFLICT(account_id,server_message_id) DO UPDATE SET"
            " conversation_id=COALESCE(excluded.conversation_id,"
            "                          im_messages.conversation_id),"
            " conversation_short_id=COALESCE(excluded.conversation_short_id,"
            "                                im_messages.conversation_short_id),"
            " message_type=COALESCE(excluded.message_type,"
            "                       im_messages.message_type),"
            " sender_uid=COALESCE(excluded.sender_uid,"
            "                     im_messages.sender_uid),"
            " content=COALESCE(excluded.content, im_messages.content),"
            " create_time=COALESCE(excluded.create_time,"
            "                      im_messages.create_time),"
            " msg_version=COALESCE(excluded.msg_version,"
            "                      im_messages.msg_version),"
            " status=COALESCE(excluded.status, im_messages.status),"
            " content_obj=COALESCE(excluded.content_obj,"
            "                      im_messages.content_obj),"
            " synced_at=excluded.synced_at")
        return await self._write_confirmed([(sql, payload)], timeout=timeout, strict=strict)

    def im_conversations(self, account_id: str, limit: int = 100,
                         offset: int = 0,
                         inactive_days: int = 30,
                         include_pinned: bool = True) -> List[Dict[str, Any]]:
        """会话列表：置顶优先，其次按最近活跃倒序。

        时间戳单位实测不统一：会话表的 update_time/create_time 是**秒**
        （服务端下发），消息表的 create_time 是**毫秒**。
        ``last_active`` 统一为秒：最新消息时间 > 会话 update/create > synced_at。
        ``inactive_days > 0`` 时用 HAVING 过滤超期会话；``include_pinned=False``
        时置顶会话也按同一时间窗隐藏。
        """
        cutoff = time.time() - int(inactive_days) * 86400 if inactive_days > 0 else None
        sql = (
            "SELECT c.*, "
            "  MAX(m.create_time) AS _max_msg_ms, "
            "  COUNT(m.server_message_id) AS _msg_count, "
            "  COALESCE(MAX(m.create_time) / 1000.0, c.update_time, "
            "           c.create_time, c.synced_at) AS _last_active "
            "FROM im_conversations c "
            "LEFT JOIN im_messages m ON m.account_id = c.account_id "
            " AND m.conversation_id = c.conversation_id "
            "WHERE c.account_id=? "
            "GROUP BY c.account_id, c.conversation_id ")
        args: List[Any] = [account_id]
        # 2026-10-28: 不再用「必须有本地消息」过滤。消息窗口只覆盖最近
        # 148 条，按它过滤会把服务端 100 个会话砍到 6 个；空壳/陈旧会话
        # 交给 inactive_days 时间窗隐藏。
        having = []
        if cutoff is not None:
            having.append("(_last_active >= ?"
                          + (" OR c.pinned = 1" if include_pinned else "") + ")")
            args.append(cutoff)
        if having:
            sql += "HAVING " + " AND ".join(having) + " "
        sql += (
            "ORDER BY c.pinned DESC, "
            # pinned_at 只对置顶行有意义；取消置顶/服务端未回传时间时不能
            # 让残留的旧 pinned_at 把普通会话顶到最近会话前面。
            "  CASE WHEN c.pinned = 1 THEN COALESCE(c.pinned_at, 0) ELSE 0 END DESC, "
            "  _last_active DESC, c.synced_at DESC "
            "LIMIT ? OFFSET ?")
        args += [int(limit), int(offset)]
        rows = self.query(sql, tuple(args))
        for r in rows:
            r.pop("_max_msg_ms", None)
            last_active = r.pop("_last_active", None)
            cnt = r.pop("_msg_count", None)
            r["msg_count"] = int(cnt or 0)
            r["last_active_at"] = (float(last_active)
                                   if last_active is not None else None)
            r["pinned"] = int(r.get("pinned") or 0)
            # 规范化成秒（防毫秒混入）
            for k in ("update_time", "create_time"):
                v = r.get(k)
                if v and float(v) > 1e12:
                    r[k] = float(v) / 1000.0
            # 若是群聊但 nickname 为空，以群聊 short_id 作为默认展示名
            if r.get("conv_type") == 2 and not r.get("nickname"):
                r["nickname"] = "群聊 " + str(r.get("conversation_short_id") or r.get("conversation_id") or "")
        return rows

    def im_conversations_hidden_count(self, account_id: str,
                                      inactive_days: int = 30) -> int:
        """统计被 ``inactive_days`` 年龄过滤掉的非置顶会话数。"""
        if inactive_days <= 0:
            return 0
        cutoff = time.time() - int(inactive_days) * 86400
        row = self.query_one(
            "SELECT COUNT(*) AS c FROM ("
            "  SELECT c.conversation_id, "
            "    COALESCE(MAX(m.create_time) / 1000.0, c.update_time, "
            "             c.create_time, c.synced_at) AS last_active "
            "  FROM im_conversations c "
            "  LEFT JOIN im_messages m ON m.account_id = c.account_id "
            "   AND m.conversation_id = c.conversation_id "
            "  WHERE c.account_id=? AND COALESCE(c.pinned, 0) = 0 "
            "  GROUP BY c.account_id, c.conversation_id "
            "  HAVING last_active < ?"
            ") x", (account_id, cutoff))
        return int((row or {}).get("c") or 0)

    def im_messages(self, account_id: str,
                    conversation_id: Optional[str] = None,
                    limit: int = 100, offset: int = 0,
                    since: Optional[float] = None,
                    before: Optional[float] = None,
                    before_smi: Optional[str] = None) -> List[Dict[str, Any]]:
        # 文本消息体不带 conversation_id，按 short_id 关联会话表兜底，
        # 这样历史 NULL 行也能在会话详情/摘要里出现。
        sql = ("SELECT m.*, COALESCE(m.conversation_id, c.conversation_id) "
               "AS conversation_id FROM im_messages m "
               "LEFT JOIN im_conversations c ON c.account_id=m.account_id "
               "AND c.conversation_short_id=m.conversation_short_id "
               "WHERE m.account_id=?")
        args: List[Any] = [account_id]
        if conversation_id:
            sql += " AND COALESCE(m.conversation_id, c.conversation_id)=?"
            args.append(conversation_id)
        if since:
            # 实测接口俯拾单位混用: before 是毫秒游标, 而输出行 create_time
            # 已归一成秒。since 也统一按毫秒比较, 秒级输入 (<1e11) 自动 ×1000,
            # 避免调用方传秒时毫秒比较恒真 → since 过滤静默失效。
            sv = float(since)
            if 0 < sv < 1e11:
                sv = sv * 1000.0
            sql += " AND m.create_time>=?"
            args.append(sv)
        if before:
            # 2026-10-21: 翻历史页用 (毫秒, 早于该时刻) 过滤, 不用 offset ——
            # ORDER BY create_time DESC + offset 在有新消息到达后边界会漂移
            # (漏/重), before 锚在"当前最旧一条"上就永不漂。
            # 配 before_smi 组成复合键集锚 (ct, smi): 同毫秒伴行 (50001 已读
            # 突发常见) 按 server_message_id 续翻, 组比页大也不死循环;
            # CAST(INTEGER) 抵抗秒→毫秒往返的浮点噪声。无 smi 时退回纯毫秒。
            if before_smi:
                sql += (" AND (m.create_time < CAST(? AS INTEGER) OR "
                        "(CAST(m.create_time AS INTEGER) = CAST(? AS INTEGER) "
                        "AND m.server_message_id < ?))")
                args += [float(before), float(before), str(before_smi)]
            else:
                sql += " AND m.create_time < CAST(? AS INTEGER)"
                args.append(float(before))
        sql += (" ORDER BY m.create_time DESC, m.server_message_id DESC "
                "LIMIT ? OFFSET ?")
        args += [int(limit), int(offset)]
        rows = self.query(sql, tuple(args))
        for r in rows:
            # 消息 create_time 实测是毫秒；统一换算成秒给前端，
            # 否则时间列显示成几万年后、ago() 也不对。
            v = r.get("create_time")
            if v and float(v) > 1e12:
                r["create_time"] = float(v) / 1000.0
        return rows

    def im_counts(self, account_id: str) -> Dict[str, int]:
        return {
            "conversations": (self.query_one(
                "SELECT count(*) c FROM im_conversations WHERE account_id=?",
                (account_id,)) or {}).get("c", 0),
            "messages": (self.query_one(
                "SELECT count(*) c FROM im_messages WHERE account_id=?",
                (account_id,)) or {}).get("c", 0),
        }

    # ---------------------------------------------------- IM 自动回复 (P7)
    async def write_auto_reply(self, row: Dict[str, Any]) -> None:
        await self.submit(
            "INSERT INTO im_auto_replies(account_id,conversation_id,peer_uid,"
            "in_message_id,in_text,out_text,status,reason,model,error,"
            "created_at,sent_at) VALUES(__PH__)",
            (row.get("account_id"), row.get("conversation_id"),
             row.get("peer_uid"), row.get("in_message_id"),
             row.get("in_text"), row.get("out_text"),
             row.get("status") or "pending", row.get("reason"),
             row.get("model"), row.get("error"),
             row.get("created_at") or time.time(), row.get("sent_at")))

    def auto_reply_exists(self, account_id: str,
                          in_message_id: Any) -> bool:
        """是否已处理过同一条入站消息（跨重启去重）。"""
        mid = str(in_message_id or "")
        if not mid:
            return False
        row = self.query_one(
            "SELECT 1 AS hit FROM im_auto_replies"
            " WHERE account_id=? AND in_message_id=? LIMIT 1",
            (account_id, mid))
        return bool(row)

    def auto_replies(self, account_id: str, status: Optional[str] = None,
                     limit: int = 100) -> List[Dict[str, Any]]:
        sql = "SELECT * FROM im_auto_replies WHERE account_id=?"
        args: List[Any] = [account_id]
        if status:
            sql += " AND status=?"
            args.append(status)
        sql += " ORDER BY created_at DESC, id DESC LIMIT ?"
        args.append(int(limit))
        return self.query(sql, tuple(args))

    def auto_reply_peer_last(self, account_id: str, peer_uid: str) -> float:
        """该会话最近一次成功自动回复的时间 (跨重启冷却)。"""
        row = self.query_one(
            "SELECT MAX(COALESCE(sent_at, created_at)) AS t FROM im_auto_replies"
            " WHERE account_id=? AND peer_uid=? AND status='sent'",
            (account_id, str(peer_uid or "")))
        return float((row or {}).get("t") or 0.0)

    def auto_reply_sent_since(self, account_id: str, since: float) -> int:
        """指定时间后成功发送的自动回复数 (跨重启小时限额)。"""
        row = self.query_one(
            "SELECT COUNT(*) AS n FROM im_auto_replies"
            " WHERE account_id=? AND status='sent'"
            " AND COALESCE(sent_at, created_at) >= ?",
            (account_id, float(since)))
        return int((row or {}).get("n") or 0)

    def auto_reply_stats(self, account_id: str) -> Dict[str, int]:
        out: Dict[str, int] = {}
        for r in self.query(
                "SELECT status, COUNT(*) n FROM im_auto_replies "
                "WHERE account_id=? GROUP BY status", (account_id,)):
            out[str(r["status"])] = int(r["n"])
        return out

    def claim_auto_reply(self, rid: int) -> bool:
        """原子 CAS 认领一条待发送的私信自动回复记录，防止并发双发。"""
        with self._lock:
            cur = self._conn.cursor()
            cur.execute(
                "UPDATE im_auto_replies SET status='sending' "
                "WHERE id=? AND status IN ('pending', 'draft', 'failed', 'dry_run')",
                (int(rid),),
            )
            self._conn.commit()
            affected = cur.rowcount
            try:
                cur.close()
            except Exception:
                pass
            return affected > 0

    async def resolve_auto_reply(self, rid: int, status: str,
                                 out_text: str = "", by: str = "api") -> bool:
        await self.submit(
            "UPDATE im_auto_replies SET status=?, out_text=COALESCE(NULLIF(?,''),out_text),"
            " resolved_at=?, resolved_by=? WHERE id=?",
            (status, out_text, time.time(), by, int(rid)))
        await self.flush()
        return True

    # ------------------------------------------------ F3: 会话级防重记账
    def im_reply_seen(self, account_id: str, conversation_id: str,
                      msg_id: str) -> bool:
        """该入站消息在本会话里是否已被 AutoReplier 处理过 (跨重启防重)。"""
        mid = str(msg_id or "")
        cid = str(conversation_id or "")
        if not mid or not cid:
            return False
        row = self.query_one(
            "SELECT 1 AS hit FROM im_reply_log"
            " WHERE account_id=? AND conversation_id=? AND msg_id=? LIMIT 1",
            (account_id, cid, mid))
        return bool(row)

    def im_reply_watermark(self, account_id: str, conversation_id: str) -> float:
        """本会话已记账的最新入站消息 create_time (秒)。0 = 还没记过账。"""
        row = self.query_one(
            "SELECT MAX(in_create_time) AS t FROM im_reply_log"
            " WHERE account_id=? AND conversation_id=?",
            (account_id, str(conversation_id or "")))
        return float((row or {}).get("t") or 0.0)

    def im_reply_log(self, account_id: str,
                     limit: int = 100) -> List[Dict[str, Any]]:
        rows = self.query(
            "SELECT * FROM im_reply_log WHERE account_id=?"
            " ORDER BY created_at DESC, msg_id DESC LIMIT ?",
            (account_id, int(limit)))
        return rows

    async def write_im_reply_log(self, row: Dict[str, Any]) -> None:
        await self.submit(
            "INSERT OR REPLACE INTO im_reply_log(account_id,conversation_id,"
            "msg_id,in_create_time,engine,text_hash,status,sent_at,created_at)"
            " VALUES(__PH__)",
            (row.get("account_id"), row.get("conversation_id"),
             row.get("msg_id"), row.get("in_create_time"),
             row.get("engine"), row.get("text_hash"),
             row.get("status") or "skipped", row.get("sent_at"),
             row.get("created_at") or time.time()))

    def im_backfill_conversation_ids(self, account_id: str) -> int:
        """用 im_conversations 的 short_id 映射回填消息缺失的 conversation_id。

        /v1/message/get_user_message 的文本消息体不带 conversation_id，
        只有 conversation_short_id；不回填的话按会话查询永远查不到这些消息。
        """
        with self._lock:
            cur = self._conn.cursor()
            cur.execute(
                "UPDATE im_messages SET conversation_id = ("
                "  SELECT c.conversation_id FROM im_conversations c"
                "   WHERE c.account_id=im_messages.account_id"
                "     AND c.conversation_short_id=im_messages.conversation_short_id"
                ") WHERE account_id=? "
                "  AND (conversation_id IS NULL OR conversation_id='') "
                "  AND conversation_short_id IS NOT NULL",
                (account_id,))
            n = cur.rowcount
            self._conn.commit()
            cur.close()
            return int(n or 0)

    # ------------------------------------------------- 通用单写封装 & 获客线索辅助
    async def execute_write(self, sql: str, args: Sequence[Any] = ()) -> None:
        """通用异步写操作：投递单写队列并立即刷盘。"""
        await self.submit(sql, tuple(args or ()))
        await self.flush()

    def lead_context_for_peer(self, account_id: str, peer_uid: str = "",
                              peer_sec_uid: str = "") -> Optional[Dict[str, Any]]:
        """按 peer_uid / peer_sec_uid 查询最近一条获客线索上下文（供私信跟进联动）。"""
        aid = str(account_id or "").strip()
        puid = str(peer_uid or "").strip()
        psec = str(peer_sec_uid or "").strip()
        if not aid or (not puid and not psec):
            return None
        conds: List[str] = []
        args: List[Any] = [aid]
        if puid:
            conds.append("c.peer_uid=?")
            args.append(puid)
        if psec:
            conds.append("c.peer_sec_uid=?")
            args.append(psec)
        row = self.query_one(
            "SELECT c.*, g.name AS campaign_name, g.industry AS campaign_industry, "
            "g.profile_hook AS campaign_profile_hook, g.reply_style AS campaign_reply_style, "
            "g.topic AS campaign_topic "
            "FROM lead_captures c "
            "LEFT JOIN lead_campaigns g ON g.id = c.campaign_id "
            "WHERE c.account_id=? AND (" + " OR ".join(conds) + ") "
            "ORDER BY c.created_at DESC, c.id DESC LIMIT 1",
            tuple(args),
        )
        if not row:
            return None
        try:
            row["matched_keywords"] = json.loads(row.get("matched_keywords_json") or "[]")
        except Exception:
            row["matched_keywords"] = []
        return row

    async def lead_mark_dm_inbound(self, account_id: str, peer_uid: str = "",
                                     conversation_id: str = "",
                                     peer_sec_uid: str = "",
                                     dm_conversation_id: str = "") -> int:
        """评论区触达用户进线私信后，关联会话 ID 并更新状态为 dm_inbound。"""
        aid = str(account_id or "").strip()
        puid = str(peer_uid or "").strip()
        psec = str(peer_sec_uid or "").strip()
        cid = str(conversation_id or dm_conversation_id or "").strip()
        if not aid or (not puid and not psec):
            return 0
        conds: List[str] = []
        match_args: List[Any] = [aid]
        if puid:
            conds.append("peer_uid=?")
            match_args.append(puid)
        if psec:
            conds.append("peer_sec_uid=?")
            match_args.append(psec)
        where = "account_id=? AND (" + " OR ".join(conds) + ")"
        hits = self.query("SELECT id FROM lead_captures WHERE " + where, tuple(match_args))
        if not hits:
            return 0
        now = time.time()
        await self.execute_write(
            "UPDATE lead_captures SET "
            "dm_conversation_id=CASE WHEN ?<>'' THEN ? ELSE dm_conversation_id END, "
            "dm_inbound=1, "
            "dm_inbound_at=COALESCE(dm_inbound_at, ?), "
            "reply_status=CASE WHEN reply_status IN ('new','captured','draft','sent','replied','pending') "
            "THEN 'dm_inbound' ELSE reply_status END, "
            "updated_at=? WHERE " + where,
            tuple([cid, cid, now, now] + match_args),
        )
        return len(hits)

__all__ = [
    "ImLeadMixin",
]
