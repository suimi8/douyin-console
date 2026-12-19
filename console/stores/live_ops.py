# -*- coding: utf-8 -*-
"""直播监控采样、打赏/场控/自动私信/抽奖、关注主播、开播场次与聚合清理。"""
from __future__ import annotations

import json
import os
import sqlite3
import time
from typing import Any, Dict, List, Optional

class LiveOpsMixin:
    """直播监控采样、打赏/场控/自动私信/抽奖、关注主播、开播场次与聚合清理。"""

    # ---------------------------------------------------------------- 业务写入
    async def write_aweme_stats(self, rows: List[Dict[str, Any]]) -> None:
        if not rows:
            return
        sql = ("INSERT OR REPLACE INTO aweme_stats"
               "(aweme_id,collected_at,author_id,nickname,media_type,title,create_time,"
               "duration_ms,digg_count,comment_count,share_count,collect_count,play_count,"
               "download_count,forward_count,owner_id) VALUES(__PH__)")
        now = time.time()
        for r in rows:
            st = r.get("statistics") or {}
            aw = r.get("aweme") or r
            await self.submit(sql, (
                str(r.get("aweme_id") or aw.get("aweme_id")),
                r.get("collected_at") or now,
                str((r.get("author") or aw.get("author") or {}).get("uid")
                    or aw.get("author_id") or ""),
                (r.get("author") or aw.get("author") or {}).get("nickname") or aw.get("nickname"),
                r.get("media_type") if r.get("media_type") is not None
                else aw.get("media_type"),
                (aw.get("desc") or aw.get("title") or "")[:500],
                aw.get("create_time"),
                aw.get("duration"),
                st.get("digg_count"), st.get("comment_count"), st.get("share_count"),
                st.get("collect_count"), st.get("play_count"),
                st.get("download_count"), st.get("forward_count"),
                self._current_owner(),
            ))

    async def write_room_sample(self, s: Dict[str, Any]) -> None:
        ts = s.get("ts") or time.time()
        account_id = str(s.get("account_id") or "")
        await self.submit(
            "INSERT OR REPLACE INTO room_samples"
            "(account_id,room_id,ts,title,anchor_id,anchor_name,status,"
            " online_user_count,online_bucket,stat_unlabeled_6,danmaku_total,"
            " danmaku_speech,danmaku_rate_per_min,unique_speakers,show_cart,"
            " like_count) VALUES(__PH__)",
            (account_id, str(s.get("room_id")), ts, s.get("title"),
             s.get("anchor_id"), s.get("anchor_name"), s.get("status"),
             s.get("online_user_count"), s.get("online_bucket"),
             s.get("stat_unlabeled_6"), s.get("danmaku_total"),
             s.get("danmaku_speech"), s.get("danmaku_rate_per_min"),
             s.get("unique_speakers"), s.get("show_cart"), s.get("like_count")))

    async def write_danmaku(self, rows: List[Dict[str, Any]]) -> None:
        if not rows:
            return
        sql = ("INSERT OR REPLACE INTO danmaku"
               "(account_id,room_id,msg_id,ts,user_id,nickname,content,"
               " is_lottery,tokens) VALUES(__PH__)")
        for m in rows:
            await self.submit(sql, (
                str(m.get("account_id") or ""),
                str(m.get("room_id")), str(m.get("msg_id")),
                m.get("ts") or time.time(), m.get("user_id"), m.get("nickname"),
                m.get("content"), 1 if m.get("is_lottery") else 0,
                json.dumps(m.get("tokens") or [], ensure_ascii=False)))

    async def write_gift_events(self, rows: List[Dict[str, Any]]) -> None:
        if not rows:
            return
        sql = ("INSERT OR REPLACE INTO gift_events"
               "(account_id,room_id,ts,token,gift_name,gift_id,diamond_count,"
               " diamond_total,nickname,user_id) VALUES(__PH__)")
        for g in rows:
            await self.submit(sql, (
                str(g.get("account_id") or ""),
                str(g.get("room_id")), g.get("ts") or time.time(),
                g.get("token"), g.get("gift_name"), g.get("gift_id"),
                g.get("diamond_count"), g.get("diamond_total"),
                g.get("nickname"), g.get("user_id")))

    async def write_rank_snapshot(self, room_id: str, rank_type: str,
                                  users: List[Dict[str, Any]],
                                  account_id: str = "") -> None:
        if not users:
            return
        now = time.time()
        aid = str(account_id or "")
        sql = ("INSERT OR REPLACE INTO rank_snapshots"
               "(account_id,room_id,rank_type,collected_at,rank_index,user_id,"
               " nickname,score,display_id,sec_uid,raw) VALUES(__PH__)")
        for u in users:
            await self.submit(sql, (
                aid, str(room_id), rank_type, now, u.get("rank"), u.get("user_id"),
                u.get("nickname"), u.get("score"), u.get("display_id"),
                u.get("sec_uid"), json.dumps(u, ensure_ascii=False)[:2000]))

    async def write_lottery(self, room_id: str, lottery_id: str,
                            d: Dict[str, Any], account_id: str = "") -> None:
        lot = d.get("lottery") or {}
        mine = d.get("my_rights") or {}
        uc = mine.get("user_condition") or {}
        await self.submit(
            "INSERT OR REPLACE INTO lottery_snapshots"
            "(account_id,room_id,lottery_id,collected_at,status,start_time,"
            " draw_time,count_down,candidate_num,my_has_command,my_is_watching,"
            " my_has_follow,my_has_gift,raw) VALUES(__PH__)",
            (str(account_id or ""), str(room_id), str(lottery_id), time.time(),
             lot.get("status"), lot.get("start_time"), lot.get("draw_time"),
             lot.get("count_down"), lot.get("candidate_num"),
             1 if uc.get("has_command") else 0, 1 if uc.get("is_watching") else 0,
             1 if uc.get("has_follow") else 0, 1 if uc.get("has_gift") else 0,
             json.dumps(d, ensure_ascii=False)[:4000]))

    # ------------------------------------------- 直播引擎: R5/R7/R9/R1 落库
    async def write_live_gifts(self, rows: List[Dict[str, Any]]) -> int:
        """礼物流水 (一条弹幕里识别出的每个口令一行)。msg_id 兜底去重。"""
        n = 0
        sql = ("INSERT OR REPLACE INTO live_gifts"
               "(account_id,room_id,msg_id,ts,user_id,nickname,token,"
               " gift_name,gift_id,diamond_count,qty) VALUES(__PH__)")
        for g in rows:
            if not g.get("msg_id") or not g.get("token"):
                continue
            await self.submit(sql, (
                str(g.get("account_id") or ""), str(g.get("room_id")),
                str(g.get("msg_id")), g.get("ts") or time.time(),
                str(g.get("user_id") or ""), g.get("nickname"),
                str(g.get("token")), g.get("gift_name"),
                g.get("gift_id") if isinstance(g.get("gift_id"), int) else None,
                g.get("diamond_count")
                if isinstance(g.get("diamond_count"), int) else None,
                max(1, int(g.get("qty") or 1))))
            n += 1
        return n

    def live_gifts_recent(self, room_id: str, minutes: int = 0,
                          account_id: str = "", limit: int = 60) -> List[Dict[str, Any]]:
        """原始流水 (倒序)。minutes=0 -> 自监控开始的全量 (长程)。"""
        where = "room_id=?"
        args: List[Any] = [str(room_id)]
        if minutes > 0:
            where += " AND ts>=?"
            args.append(time.time() - minutes * 60)
        if account_id:
            where += " AND account_id=?"
            args.append(str(account_id))
        args.append(max(1, int(limit)))
        return self.query(
            "SELECT * FROM live_gifts WHERE " + where +
            " ORDER BY ts DESC LIMIT ?", tuple(args))

    def live_gifts_rank(self, room_id: str, minutes: int = 0,
                        account_id: str = "", limit: int = 50) -> List[Dict[str, Any]]:
        """按用户聚合的本地贡献榜 (只认真实数字 uid, 同发言榜口径)。"""
        where = ("room_id=? AND COALESCE(user_id,'')<>''"
                 " AND user_id NOT GLOB '*[^0-9]*' AND user_id<>'111111'")
        args: List[Any] = [str(room_id)]
        if minutes > 0:
            where += " AND ts>=?"
            args.append(time.time() - minutes * 60)
        if account_id:
            where += " AND account_id=?"
            args.append(str(account_id))
        rows = self.query(
            "SELECT user_id, "
            " (SELECT nickname FROM live_gifts x WHERE x.room_id=live_gifts.room_id"
            "   AND x.user_id=live_gifts.user_id"
            "   AND COALESCE(x.nickname,'')<>'' ORDER BY x.ts DESC LIMIT 1) nickname,"
            " COUNT(*) cnt, SUM(COALESCE(qty,1)) qty_total,"
            " SUM(COALESCE(diamond_count,0)*COALESCE(qty,1)) diamond_total,"
            " MIN(ts) first_ts, MAX(ts) last_ts,"
            " GROUP_CONCAT(DISTINCT gift_name) gift_names"
            " FROM live_gifts WHERE " + where +
            " GROUP BY user_id"
            " ORDER BY diamond_total DESC, qty_total DESC, last_ts DESC LIMIT ?",
            tuple(args + [max(1, int(limit))]))
        out = []
        for r in rows:
            d = dict(r)
            d["gifts"] = [
                {"gift_name": gr["gift_name"],
                 "gift_id": gr.get("gift_id"),
                 "qty": int(gr.get("qty") or 0),
                 "diamond_total": int(gr.get("d") or 0),
                 "events": int(gr.get("c") or 0),
                 "last_ts": gr.get("last_ts")}
                for gr in self.query(
                    "SELECT gift_name, MAX(gift_id) gift_id, SUM(COALESCE(qty,1)) qty,"
                    " SUM(COALESCE(diamond_count,0)*COALESCE(qty,1)) d,"
                    " COUNT(*) c, MAX(ts) last_ts"
                    " FROM live_gifts WHERE room_id=? AND user_id=?" +
                    (" AND account_id=?" if account_id else "") +
                    " GROUP BY gift_name ORDER BY d DESC",
                    tuple([str(room_id), str(r["user_id"])]
                          + ([str(account_id)] if account_id else [])))]
            out.append(d)
        return out

    def live_gifts_totals(self, room_id: str, minutes: int = 0,
                          account_id: str = "") -> Dict[str, Any]:
        where = "room_id=?"
        args: List[Any] = [str(room_id)]
        if minutes > 0:
            where += " AND ts>=?"
            args.append(time.time() - minutes * 60)
        if account_id:
            where += " AND account_id=?"
            args.append(str(account_id))
        r = self.query_one(
            "SELECT COUNT(*) event_rows,"
            " SUM(COALESCE(qty,1)) qty_total,"
            " SUM(COALESCE(diamond_count,0)*COALESCE(qty,1)) diamond_total,"
            " COUNT(DISTINCT CASE WHEN COALESCE(user_id,'')<>''"
            "   AND user_id NOT GLOB '*[^0-9]*' AND user_id<>'111111'"
            "   THEN user_id END) real_users,"
            " COUNT(DISTINCT gift_name) gift_kinds,"
            " MIN(ts) since_ts, MAX(ts) last_ts"
            " FROM live_gifts WHERE " + where, tuple(args))
        return dict(r or {})

    async def upsert_moderators(self, room_id: str,
                                users: List[Dict[str, Any]],
                                account_id: str = "") -> None:
        """房间身份名单 (主播/房管)。同 (account,room,user,role) 覆盖更新。"""
        if not users:
            return
        now = time.time()
        sql = ("INSERT OR REPLACE INTO live_moderators"
               "(account_id,room_id,user_id,role,nickname,source,inferred,"
               " evidence,updated_at) VALUES(__PH__)")
        for u in users:
            if not u.get("user_id") or not u.get("role"):
                continue
            await self.submit(sql, (
                str(account_id or ""), str(room_id), str(u["user_id"]),
                str(u["role"]), u.get("nickname"), str(u.get("source") or ""),
                1 if u.get("inferred") else 0,
                json.dumps(u.get("evidence") or {}, ensure_ascii=False,
                           default=str)[:2000], now))

    def live_moderators_list(self, room_id: str, account_id: str = ""
                             ) -> List[Dict[str, Any]]:
        return self.query(
            "SELECT * FROM live_moderators WHERE room_id=?" +
            (" AND account_id=?" if account_id else "") +
            " ORDER BY role, updated_at DESC",
            tuple([str(room_id)] + ([str(account_id)] if account_id else [])))

    async def write_autodm_log(self, row: Dict[str, Any]) -> int:
        """自动私信审计: 每次触发决策 / 发送 / 跳过原因一行。"""
        await self.submit(
            "INSERT INTO live_autodm_log"
            "(account_id,room_id,user_id,nickname,decision,reason,"
            " speech_count,threshold,text_preview,ts) VALUES(__PH__)",
            (str(row.get("account_id") or ""), str(row.get("room_id")),
             str(row.get("user_id") or ""), row.get("nickname"),
             str(row.get("decision") or ""), str(row.get("reason") or ""),
             row.get("speech_count")
             if isinstance(row.get("speech_count"), int) else None,
             row.get("threshold")
             if isinstance(row.get("threshold"), int) else None,
             str(row.get("text_preview") or "")[:500],
             row.get("ts") or time.time()))
        return 1

    def autodm_actioned(self, account_id: str, room_id: str,
                        user_id: str) -> Optional[Dict[str, Any]]:
        """该用户是否已被私信过 (含真实发出后的失败, 失败也计次防重复打扰)。
        skipped/dry_run 不算 —— 闸门问题解除后仍可补发一次。"""
        return self.query_one(
            "SELECT * FROM live_autodm_log WHERE account_id=? AND room_id=?"
            " AND user_id=? AND decision IN ('sent','failed')"
            " ORDER BY ts DESC LIMIT 1",
            (str(account_id), str(room_id), str(user_id)))

    def autodm_sent_recent(self, account_id: str, minutes: int = 60) -> int:
        """近 N 分钟真实发送条数 (分钟/小时限流用, 全房间共享配额)。"""
        r = self.query_one(
            "SELECT COUNT(*) c FROM live_autodm_log WHERE account_id=?"
            " AND decision='sent' AND ts>=?",
            (str(account_id), time.time() - minutes * 60))
        return int((r or {}).get("c") or 0)

    def autodm_logs(self, room_id: Optional[str] = None,
                    account_id: Optional[str] = None,
                    limit: int = 100) -> List[Dict[str, Any]]:
        where = "1=1"
        args: List[Any] = []
        if room_id:
            where += " AND room_id=?"
            args.append(str(room_id))
        if account_id:
            where += " AND account_id=?"
            args.append(str(account_id))
        args.append(max(1, int(limit)))
        return self.query(
            "SELECT * FROM live_autodm_log WHERE " + where +
            " ORDER BY ts DESC LIMIT ?", tuple(args))

    def autodm_stats(self, account_id: Optional[str] = None
                     ) -> Dict[str, int]:
        where = ("WHERE account_id=?" if account_id else "")
        args = (str(account_id),) if account_id else ()
        rows = self.query(
            "SELECT decision, COUNT(*) c FROM live_autodm_log " + where +
            " GROUP BY decision", args)
        return {r["decision"]: int(r["c"] or 0) for r in rows}

    async def write_lottery_log(self, row: Dict[str, Any]) -> int:
        """福袋自动化决策审计 (43913 / 条件缺失 / 口令能力缺失 / 参与 / 监控)。"""
        await self.submit(
            "INSERT INTO live_lottery_log"
            "(account_id,room_id,lottery_id,decision,reasons,gathers,"
            " status_code,ts) VALUES(__PH__)",
            (str(row.get("account_id") or ""), str(row.get("room_id")),
             str(row.get("lottery_id") or ""),
             str(row.get("decision") or ""),
             json.dumps(row.get("reasons") or [], ensure_ascii=False,
                        default=str)[:3000],
             json.dumps(row.get("gathers") or {}, ensure_ascii=False,
                        default=str)[:4000],
             row.get("status_code")
             if isinstance(row.get("status_code"), int) else None,
             row.get("ts") or time.time()))
        return 1

    def lottery_log_list(self, room_id: Optional[str] = None,
                         account_id: Optional[str] = None,
                         limit: int = 100) -> List[Dict[str, Any]]:
        where = "1=1"
        args: List[Any] = []
        if room_id:
            where += " AND room_id=?"
            args.append(str(room_id))
        if account_id:
            where += " AND account_id=?"
            args.append(str(account_id))
        args.append(max(1, int(limit)))
        return self.query(
            "SELECT * FROM live_lottery_log WHERE " + where +
            " ORDER BY ts DESC LIMIT ?", tuple(args))

    def lottery_last_log(self, account_id: str, room_id: str,
                         lottery_id: str) -> Optional[Dict[str, Any]]:
        return self.query_one(
            "SELECT * FROM live_lottery_log WHERE account_id=? AND room_id=?"
            " AND lottery_id=? ORDER BY ts DESC LIMIT 1",
            (str(account_id), str(room_id), str(lottery_id)))

    async def write_user_profile(self, uid: str, p: Dict[str, Any]) -> None:
        await self.submit(
            "INSERT OR REPLACE INTO user_profiles"
            "(user_id,collected_at,sec_uid,nickname,signature,aweme_count,follower_count,"
            " following_count,total_favorited,ip_location,raw,owner_id) VALUES(__PH__)",
            (str(uid), time.time(), p.get("sec_uid"), p.get("nickname"), p.get("signature"),
             p.get("aweme_count"), p.get("follower_count"), p.get("following_count"),
             p.get("total_favorited"), p.get("ip_location"),
             json.dumps(p, ensure_ascii=False)[:8000],
             self._current_owner()))

    async def log_event(self, topic: str, payload: Any, room_id: Optional[str] = None,
                        source: str = "core",
                        account_id: Optional[str] = None) -> None:
        await self.submit(
            "INSERT INTO event_log(ts,topic,room_id,payload,source,account_id)"
            " VALUES(__PH__)",
            (time.time(), topic, room_id,
             json.dumps(payload, ensure_ascii=False, default=str)[:8000], source,
             str(account_id or "")))

    # ---------------------------------------------------- 关注主播 (直播开播)
    def list_followed(self, account_id: str) -> List[Dict[str, Any]]:
        return self.query(
            "SELECT * FROM followed_anchors WHERE account_id=? "
            "ORDER BY live_status DESC, COALESCE(last_live_at,0) DESC, "
            "COALESCE(nickname,anchor_id)", (account_id,))

    def get_followed(self, account_id: str, anchor_id: str) -> Optional[Dict[str, Any]]:
        return self.query_one(
            "SELECT * FROM followed_anchors WHERE account_id=? AND anchor_id=?",
            (account_id, str(anchor_id)))

    def upsert_followed(self, account_id: str, anchor_id: str,
                        nickname: str = "", avatar: str = "",
                        web_rid: str = "", auto_record: bool = True) -> None:
        now = time.time()
        with self._lock:
            self._conn.execute(
                "INSERT INTO followed_anchors(account_id,anchor_id,nickname,"
                "avatar,web_rid,room_id,auto_record,enabled,live_status,"
                "created_at) VALUES(?,?,?,?,?,NULL,?,?,NULL,?) "
                "ON CONFLICT(account_id,anchor_id) DO UPDATE SET "
                "nickname=COALESCE(NULLIF(excluded.nickname,''),"
                "                 followed_anchors.nickname),"
                "avatar=COALESCE(NULLIF(excluded.avatar,''),"
                "                followed_anchors.avatar),"
                "web_rid=COALESCE(NULLIF(excluded.web_rid,''),"
                "                 followed_anchors.web_rid),"
                "auto_record=excluded.auto_record,"
                "enabled=1",
                (account_id, str(anchor_id), nickname or "", avatar or "",
                 web_rid or "", 1 if auto_record else 0, 1, now))
            self._conn.commit()

    def delete_followed(self, account_id: str, anchor_id: str) -> int:
        with self._lock:
            cur = self._conn.execute(
                "DELETE FROM followed_anchors WHERE account_id=? AND anchor_id=?",
                (account_id, str(anchor_id)))
            n = cur.rowcount
            self._conn.commit()
        return int(n)

    _FOLLOW_FIELDS = ("auto_record", "enabled", "nickname", "avatar",
                      "web_rid", "room_id", "live_status", "last_check",
                      "last_live_at", "last_error")

    def update_followed(self, account_id: str, anchor_id: str,
                        **fields: Any) -> None:
        cols = [k for k in fields if k in self._FOLLOW_FIELDS]
        if not cols:
            return
        sql = ("UPDATE followed_anchors SET " +
               ",".join("%s=?" % k for k in cols) +
               " WHERE account_id=? AND anchor_id=?")
        args = [fields[k] for k in cols]
        args += [account_id, str(anchor_id)]
        with self._lock:
            self._conn.execute(sql, tuple(args))
            self._conn.commit()

    # ------------------------------------------------ 开播场次历史 (时间线)
    def open_live_session(self, account_id: str, anchor_id: str,
                          room_id: str = "", nickname: str = "",
                          recorded: bool = False) -> int:
        """开播：写入场次并返回 id（同一主播已有未结束场次则复用）。"""
        now = time.time()
        with self._lock:
            row = self._conn.execute(
                "SELECT id FROM anchor_live_sessions WHERE account_id=? "
                "AND anchor_id=? AND ended_at IS NULL ORDER BY id DESC LIMIT 1",
                (account_id, str(anchor_id))).fetchone()
            if row:
                self._conn.execute(
                    "UPDATE anchor_live_sessions SET room_id=COALESCE(NULLIF(?,''),"
                    "room_id), nickname=COALESCE(NULLIF(?,''),nickname) WHERE id=?",
                    (room_id, nickname, row["id"]))
                self._conn.commit()
                return int(row["id"])
            cur = self._conn.execute(
                "INSERT INTO anchor_live_sessions(account_id,anchor_id,nickname,"
                "room_id,started_at,recorded) VALUES(?,?,?,?,?,?)",
                (account_id, str(anchor_id), nickname or "", room_id or "",
                 now, 1 if recorded else 0))
            self._conn.commit()
            return int(cur.lastrowid or 0)

    def close_live_session(self, account_id: str, anchor_id: str,
                           room_id: str = "", recorded: Optional[bool] = None) -> int:
        """下播：关闭最近一个未结束场次，返回更新的行数。"""
        now = time.time()
        with self._lock:
            row = self._conn.execute(
                "SELECT id, started_at FROM anchor_live_sessions WHERE account_id=? "
                "AND anchor_id=? AND ended_at IS NULL ORDER BY id DESC LIMIT 1",
                (account_id, str(anchor_id))).fetchone()
            if not row:
                return 0
            dur = max(0.0, now - float(row["started_at"] or now))
            sets = "ended_at=?, duration_s=?"
            args: List[Any] = [now, dur]
            if recorded is not None:
                sets += ", recorded=?"
                args.append(1 if recorded else 0)
            if room_id:
                sets += ", room_id=?"
                args.append(room_id)
            args.append(int(row["id"]))
            self._conn.execute(
                "UPDATE anchor_live_sessions SET %s WHERE id=?" % sets, tuple(args))
            self._conn.commit()
        return 1

    def mark_live_session_recorded(self, account_id: str, anchor_id: str) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE anchor_live_sessions SET recorded=1 WHERE account_id=? "
                "AND anchor_id=? AND ended_at IS NULL", (account_id, str(anchor_id)))
            self._conn.commit()

    def list_live_sessions(self, account_id: str, anchor_id: Optional[str] = None,
                           limit: int = 100) -> List[Dict[str, Any]]:
        sql = ("SELECT * FROM anchor_live_sessions WHERE account_id=?")
        args: List[Any] = [account_id]
        if anchor_id:
            sql += " AND anchor_id=?"
            args.append(str(anchor_id))
        sql += " ORDER BY started_at DESC LIMIT ?"
        args.append(max(1, min(int(limit or 100), 1000)))
        return self.query(sql, args)

    # ---------------------------------------------------- 录像库 (录制白名单)
    def list_library(self, account_id: str) -> List[Dict[str, Any]]:
        return self.query(
            "SELECT * FROM recording_library WHERE account_id=? "
            "ORDER BY created_at DESC", (account_id,))

    def get_library(self, account_id: str,
                    anchor_id: str) -> Optional[Dict[str, Any]]:
        return self.query_one(
            "SELECT * FROM recording_library WHERE account_id=? AND anchor_id=?",
            (account_id, str(anchor_id)))

    def upsert_library(self, account_id: str, anchor_id: str,
                       nickname: str = "", room_id: str = "",
                       web_rid: str = "", enabled: bool = True) -> None:
        now = time.time()
        with self._lock:
            self._conn.execute(
                "INSERT INTO recording_library(account_id,anchor_id,nickname,"
                "room_id,web_rid,enabled,created_at) VALUES(?,?,?,?,?,?,?) "
                "ON CONFLICT(account_id,anchor_id) DO UPDATE SET "
                "nickname=COALESCE(NULLIF(excluded.nickname,''),"
                "                 recording_library.nickname),"
                "room_id=COALESCE(NULLIF(excluded.room_id,''),"
                "                recording_library.room_id),"
                "web_rid=COALESCE(NULLIF(excluded.web_rid,''),"
                "                recording_library.web_rid),"
                "enabled=excluded.enabled",
                (account_id, str(anchor_id), nickname or "", room_id or "",
                 web_rid or "", 1 if enabled else 0, now))
            self._conn.commit()

    def update_library(self, account_id: str, anchor_id: str,
                       **fields: Any) -> None:
        cols = [k for k in fields
                if k in ("enabled", "room_id", "web_rid", "nickname")]
        if not cols:
            return
        sql = ("UPDATE recording_library SET " +
               ",".join("%s=?" % k for k in cols) +
               " WHERE account_id=? AND anchor_id=?")
        args = [fields[k] for k in cols]
        args += [account_id, str(anchor_id)]
        with self._lock:
            self._conn.execute(sql, tuple(args))
            self._conn.commit()

    def delete_library(self, account_id: str, anchor_id: str) -> int:
        with self._lock:
            cur = self._conn.execute(
                "DELETE FROM recording_library WHERE account_id=? AND anchor_id=?",
                (account_id, str(anchor_id)))
            n = cur.rowcount
            self._conn.commit()
        return int(n)

    # ---------------------------------------------------------------- 聚合
    def rollup_room_1m(self, since_ts: Optional[float] = None) -> int:
        """把 room_samples 聚合成 1 分钟桶，并同步聚合 gift_events / live_gifts 填充 gift_diamond_total。"""
        where = "WHERE ts >= ?" if since_ts is not None else ""
        args = (since_ts,) if since_ts is not None else ()
        sql_samples = f"""
        INSERT INTO room_1m
            (account_id,room_id,bucket,online_avg,online_max,online_min,
             online_samples,danmaku_total,danmaku_speech,unique_speakers,
             gift_diamond_total)
        SELECT account_id,
               room_id,
               CAST(ts/60 AS INTEGER)*60 AS bucket,
               AVG(online_user_count), MAX(online_user_count), MIN(online_user_count),
               COUNT(*),
               SUM(COALESCE(danmaku_total,0)), SUM(COALESCE(danmaku_speech,0)),
               MAX(COALESCE(unique_speakers,0)),
               0
        FROM room_samples {where}
        GROUP BY account_id, room_id, bucket
        ON CONFLICT(account_id, room_id, bucket) DO UPDATE SET
            online_avg=excluded.online_avg,
            online_max=excluded.online_max,
            online_min=excluded.online_min,
            online_samples=excluded.online_samples,
            danmaku_total=excluded.danmaku_total,
            danmaku_speech=excluded.danmaku_speech,
            unique_speakers=excluded.unique_speakers
        """
        sql_gifts = f"""
        WITH ge AS (
            SELECT account_id,
                   room_id,
                   CAST(ts/60 AS INTEGER)*60 AS bucket,
                   SUM(COALESCE(diamond_total, diamond_count, 0)) AS diamonds
            FROM gift_events {where}
            GROUP BY account_id, room_id, bucket
        ),
        lg AS (
            SELECT account_id,
                   room_id,
                   CAST(ts/60 AS INTEGER)*60 AS bucket,
                   SUM(COALESCE(diamond_count, 0) * COALESCE(qty, 1)) AS diamonds
            FROM live_gifts {where}
            GROUP BY account_id, room_id, bucket
        ),
        keys AS (
            SELECT account_id, room_id, bucket FROM ge
            UNION
            SELECT account_id, room_id, bucket FROM lg
        )
        INSERT INTO room_1m (account_id, room_id, bucket, gift_diamond_total)
        SELECT k.account_id,
               k.room_id,
               k.bucket,
               MAX(COALESCE(ge.diamonds, 0), COALESCE(lg.diamonds, 0))
        FROM keys k
        LEFT JOIN ge
            ON ge.account_id = k.account_id
           AND ge.room_id = k.room_id
           AND ge.bucket = k.bucket
        LEFT JOIN lg
            ON lg.account_id = k.account_id
           AND lg.room_id = k.room_id
           AND lg.bucket = k.bucket
        ON CONFLICT(account_id, room_id, bucket) DO UPDATE SET
            gift_diamond_total = excluded.gift_diamond_total
        """
        with self._lock:
            cur = self._conn.cursor()
            cur.execute(sql_samples, args)
            n = cur.rowcount
            try:
                cur.execute(sql_gifts, args * 2 if since_ts is not None else ())
            except sqlite3.OperationalError:
                pass
            self._conn.commit()
            cur.close()
            return n

    def prune(self, raw_days: int = 30) -> Dict[str, int]:
        """原始数据保留 raw_days 天; room_1m 保留 365 天;
        llm_probe_log 保留 7 天且最多 5,000 条;
        event_log 保留 30 天且最多 10,000 条;
        audit_logs 保留 90 天且最多 50,000 条。"""
        now = time.time()
        cut_raw = now - raw_days * 86400
        cut_agg = now - 365 * 86400
        event_days = min(max(1, int(raw_days)), 30)
        with self._lock:
            cur = self._conn.cursor()
            out: Dict[str, int] = {}
            for tbl, col, cut in (("room_samples", "ts", cut_raw),
                                  ("danmaku", "ts", cut_raw),
                                  ("gift_events", "ts", cut_raw),
                                  ("room_1m", "bucket", cut_agg)):
                assert cut <= now, f"cut timestamp {cut} cannot be in the future (now={now})"
                cur.execute(f"DELETE FROM {tbl} WHERE {col} < ?", (cut,))
                out[tbl] = cur.rowcount
            assert cut_raw <= now
            cur.execute("DELETE FROM aweme_stats WHERE collected_at < ?", (cut_raw,))
            out["aweme_stats"] = cur.rowcount

            def _prune_bounded(tbl: str, time_col: str, days: int, max_rows: int) -> int:
                exists = cur.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                    (tbl,),
                ).fetchone()
                if not exists:
                    return 0
                cut_ts = now - max(1, int(days)) * 86400
                assert cut_ts <= now, f"cut timestamp {cut_ts} cannot be in the future (now={now})"
                cur.execute(f"DELETE FROM {tbl} WHERE {time_col} < ?", (cut_ts,))
                removed = max(0, int(cur.rowcount or 0))
                cnt_row = cur.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()
                total = int(cnt_row[0]) if cnt_row else 0
                if total > max_rows:
                    cur.execute(
                        f"DELETE FROM {tbl} WHERE id NOT IN ("
                        f"SELECT id FROM {tbl} ORDER BY {time_col} DESC, id DESC LIMIT ?"
                        f")",
                        (int(max_rows),),
                    )
                    removed += max(0, int(cur.rowcount or 0))
                return removed

            out["llm_probe_log"] = _prune_bounded("llm_probe_log", "ts", 7, 5_000)
            out["event_log"] = _prune_bounded("event_log", "ts", event_days, 10_000)
            out["audit_logs"] = _prune_bounded("audit_logs", "created_at", 90, 50_000)

            self._conn.commit()
            cur.close()
            return out

    def table_counts(self) -> Dict[str, int]:
        tabs = [r["name"] for r in self.query(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
        return {t: (self.query_one(f"SELECT COUNT(*) c FROM {t}") or {}).get("c", 0)
                for t in tabs}

    def disk_bytes(self) -> int:
        tot = 0
        for suffix in ("", "-wal", "-shm"):
            p = self.path + suffix
            if os.path.exists(p):
                tot += os.path.getsize(p)
        return tot

__all__ = [
    "LiveOpsMixin",
]
