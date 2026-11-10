# -*- coding: utf-8 -*-
"""AI 分析上下文采集 —— 把系统里所有已采集数据汇总成结构化快照。

只读。不做任何写操作。
"""
from __future__ import annotations

import json
import time
from typing import Any, Dict, List, Optional

MAX_ITEMS = 400          # 每个列表最多给模型的条数
MAX_TEXT = 4000          # 弹幕/评论正文总长度上限 (防 prompt 爆炸)


def _clip(s: Any, n: int = 300) -> str:
    s = "" if s is None else str(s)
    return s if len(s) <= n else s[:n] + "…"


class ContextBuilder:
    """从 Store 汇总所有可分析数据。"""

    def __init__(self, store, room_id: Optional[str] = None,
                 account_id: Optional[str] = None,
                 minutes: int = 1440,
                 max_items: int = MAX_ITEMS):
        self.st = store
        self.room_id = room_id
        self.account_id = account_id
        self.minutes = minutes
        self.max_items = max_items
        self.since = time.time() - minutes * 60

    # ------------------------------------------------------------------ 全量
    def build_all(self) -> Dict[str, Any]:
        return {
            "generated_at": time.time(),
            "scope": {
                "room_id": self.room_id,
                "account_id": self.account_id,
                "minutes": self.minutes,
            },
            "rooms": self.rooms(),
            "live": self.live_sample(),
            "danmaku": self.danmaku(),
            "speakers": self.speakers(),
            "gifts": self.gifts(),
            "ranks": self.ranks(),
            "lottery": self.lottery(),
            "works": self.works(),
            "users": self.users(),
            "im": self.im(),
            "alerts": self.alerts(),
            "runtime": self.runtime(),
            "stats": self.counts(),
        }

    # ------------------------------------------------------------------ 直播
    def _scope(self, where: str, args: List[Any],
               column: str = "account_id") -> tuple:
        """给直播类查询追加账号过滤 (多账号数据绝不能混在一起)。"""
        if self.account_id is not None:
            where += " AND %s=?" % column
            args.append(str(self.account_id))
        return where, args

    def rooms(self) -> List[Dict[str, Any]]:
        where = "ts>=?"
        args: List[Any] = [self.since]
        where, args = self._scope(where, args)
        rows = self.st.query(
            "SELECT DISTINCT room_id, max(ts) last_ts, count(*) n "
            "FROM room_samples WHERE " + where + " GROUP BY room_id "
            "ORDER BY last_ts DESC LIMIT ?", tuple(args + [self.max_items]))
        return [{"room_id": r["room_id"], "samples": r["n"],
                 "last_seen": r["last_ts"]} for r in rows]

    def live_sample(self) -> List[Dict[str, Any]]:
        """每个房间取最新一条采样 + 窗口聚合。"""
        where = "ts>=?"
        args: List[Any] = [self.since]
        if self.room_id:
            where += " AND room_id=?"
            args.append(self.room_id)
        where, args = self._scope(where, args)
        rows = self.st.query(
            "SELECT room_id, title, anchor_name, online_user_count, "
            "danmaku_rate_per_min, status, ts, unique_speakers, "
            "show_cart FROM room_samples WHERE " + where +
            " ORDER BY ts DESC LIMIT ?", tuple(args + [self.max_items]))
        latest: Dict[str, Dict[str, Any]] = {}
        for r in rows:
            latest.setdefault(r["room_id"], r)
        agg_where = "ts>=?"
        agg_args: List[Any] = [self.since]
        if self.room_id:
            agg_where += " AND room_id=?"
            agg_args.append(self.room_id)
        agg_where, agg_args = self._scope(agg_where, agg_args)
        agg = self.st.query(
            "SELECT room_id, count(*) n, avg(online_user_count) avg_online, "
            "max(online_user_count) max_online, "
            "min(online_user_count) min_online, "
            "sum(danmaku_total) dm, max(danmaku_rate_per_min) rate_max, "
            "max(unique_speakers) speakers FROM room_samples "
            "WHERE " + agg_where + " GROUP BY room_id",
            tuple(agg_args))
        agg_map = {a["room_id"]: a for a in agg}
        out = []
        for rid, r in latest.items():
            a = agg_map.get(rid, {})
            out.append({
                "room_id": rid,
                "title": _clip(r.get("title"), 120),
                "anchor": _clip(r.get("anchor_name"), 60),
                "online_now": r.get("online_user_count"),
                "online_avg": round(a.get("avg_online") or 0, 1),
                "online_max": a.get("max_online"),
                "online_min": a.get("min_online"),
                "samples": a.get("n"),
                "danmaku_window": a.get("dm"),
                "danmaku_rate_max": a.get("rate_max"),
                "unique_speakers_max": a.get("speakers"),
                "show_cart": r.get("show_cart"),
                "status": r.get("status"),
                "last_seen": r.get("ts"),
            })
        out.sort(key=lambda x: -(x.get("online_now") or 0))
        return out[:self.max_items]

    def _danmaku_where(self, speech_only: bool = True) -> tuple:
        where = "ts>=?"
        args: List[Any] = [self.since]
        if self.room_id:
            where += " AND room_id=?"
            args.append(self.room_id)
        if speech_only:
            where += " AND COALESCE(is_lottery,0)=0"
        where, args = self._scope(where, args)
        return where, args

    def danmaku(self) -> Dict[str, Any]:
        """高频发言用户 + 关键词 + 样例 (正文截断, 总量受控)。"""
        where, args = self._danmaku_where(speech_only=False)
        top = self.st.query(
            "SELECT room_id, user_id, MAX(nickname) nickname, count(*) n "
            "FROM danmaku WHERE %s AND COALESCE(is_lottery,0)=0 "
            "AND COALESCE(user_id,'')<>'' "
            "GROUP BY room_id, user_id ORDER BY n DESC LIMIT ?"
            % where, tuple(args + [self.max_items]))
        rows = self.st.query(
            "SELECT ts, room_id, user_id, nickname, content FROM danmaku "
            "WHERE %s ORDER BY ts DESC LIMIT ?" % where,
            tuple(args + [self.max_items]))
        budget = MAX_TEXT
        samples = []
        for r in rows:
            c = _clip(r.get("content"), 200)
            if len(c) > budget:
                break
            budget -= len(c)
            samples.append({"ts": r["ts"], "room": r["room_id"],
                            "user": r.get("user_id"),
                            "nick": _clip(r.get("nickname"), 40),
                            "text": c})
        total = sum(t["n"] for t in top)
        return {
            "total_shown": total,
            "distinct_users": len({t["user_id"] for t in top}),
            "top_speakers": [{"room": t["room_id"], "user": t["user_id"],
                              "nick": _clip(t.get("nickname"), 40),
                              "count": t["n"]} for t in top[:60]],
            "recent_samples": samples,
        }

    def speakers(self) -> Dict[str, Any]:
        """高频发言榜 (给 AI 做用户画像/引流建议)。

        与 analytics.top_speakers 的口径一致: 只算真实发言, 排除福袋口令,
        并且按 account_id 隔离。每个用户附最近 3 条发言作为兴趣线索。
        """
        where, args = self._danmaku_where(speech_only=True)
        top = self.st.query(
            "SELECT user_id, MAX(nickname) nickname, COUNT(*) speech, "
            "MAX(ts) last_ts FROM danmaku WHERE " + where +
            " AND COALESCE(user_id,'')<>'' "
            " AND user_id NOT GLOB '*[^0-9]*' AND user_id<>'111111' "
            "GROUP BY user_id "
            "ORDER BY speech DESC, last_ts DESC LIMIT ?",
            tuple(args + [min(self.max_items, 60)]))
        all_where, all_args = self._danmaku_where(speech_only=False)
        total_row = self.st.query_one(
            "SELECT COUNT(*) total, "
            "SUM(CASE WHEN COALESCE(is_lottery,0)=1 THEN 1 ELSE 0 END) lottery "
            "FROM danmaku WHERE " + all_where, tuple(all_args)) or {}
        recent = self.st.query(
            "SELECT ts, user_id, content FROM danmaku WHERE " + where +
            " AND COALESCE(user_id,'')<>'' "
            " AND user_id NOT GLOB '*[^0-9]*' AND user_id<>'111111' "
            "ORDER BY ts DESC LIMIT ?",
            tuple(args + [min(self.max_items * 4, 1200)]))
        examples: Dict[str, List[Dict[str, Any]]] = {}
        for r in recent:
            uid = str(r.get("user_id") or "")
            bucket = examples.setdefault(uid, [])
            if len(bucket) < 3:
                bucket.append({"ts": r.get("ts"),
                               "text": _clip(r.get("content"), 160)})
        return {
            "room_id": self.room_id,
            "minutes": self.minutes,
            "total_messages": int(total_row.get("total") or 0),
            "speech_messages": int(total_row.get("total") or 0)
            - int(total_row.get("lottery") or 0),
            "lottery_excluded": int(total_row.get("lottery") or 0),
            "unique_speakers": len(top),
            "speakers": [{
                "user_id": str(r.get("user_id") or ""),
                "nickname": _clip(r.get("nickname"), 40),
                "speech": r.get("speech"),
                "last_ts": r.get("last_ts"),
                "examples": examples.get(str(r.get("user_id") or ""), []),
            } for r in top],
            "note": "福袋口令已排除; 样例仅用于判断兴趣, 不代表完整发言",
        }

    def gifts(self) -> Dict[str, Any]:
        where = "ts>=?"
        args: List[Any] = [self.since]
        if self.room_id:
            where += " AND room_id=?"
            args.append(self.room_id)
        where, args = self._scope(where, args)
        rows = self.st.query(
            "SELECT room_id, gift_id, gift_name, count(*) n, "
            "sum(diamond_total) dia, max(ts) last_ts FROM gift_events "
            "WHERE %s GROUP BY room_id, gift_id ORDER BY n DESC LIMIT ?"
            % where, tuple(args + [self.max_items]))
        total = sum(r["dia"] or 0 for r in rows)
        return {
            "diamond_total": total,
            "gift_kinds": len(rows),
            "top": [{"room": r["room_id"], "gift_id": r["gift_id"],
                     "name": _clip(r.get("gift_name"), 40), "count": r["n"],
                     "diamond": r["dia"], "last_ts": r["last_ts"]}
                    for r in rows[:60]],
            "caveat": "礼物来自弹幕 token 映射, 非结构化送礼事件, "
                      "音币为估算值",
        }

    def ranks(self) -> Dict[str, Any]:
        where = "collected_at>=?"
        args: List[Any] = [self.since]
        if self.room_id:
            where += " AND room_id=?"
            args.append(self.room_id)
        where, args = self._scope(where, args)
        latest = self.st.query(
            "SELECT rank_type, count(*) n FROM rank_snapshots WHERE %s "
            "GROUP BY rank_type" % where, tuple(args))
        return {"rank_types": {r["rank_type"]: r["n"] for r in latest},
                "note": "榜单差分请用 GET /api/analytics/rank_diff"}

    def lottery(self) -> List[Dict[str, Any]]:
        where = "collected_at>=?"
        args: List[Any] = [self.since]
        if self.room_id:
            where += " AND room_id=?"
            args.append(self.room_id)
        where, args = self._scope(where, args)
        rows = self.st.query(
            "SELECT room_id, lottery_id, status, count_down, candidate_num, "
            "my_has_command, my_is_watching, my_has_follow, my_has_gift, "
            "collected_at FROM lottery_snapshots WHERE %s "
            "ORDER BY collected_at DESC LIMIT 200" % where, tuple(args))
        return [{"room": r["room_id"], "lottery": r["lottery_id"],
                 "status": r["status"], "countdown": r["count_down"],
                 "candidates": r["candidate_num"],
                 "my_command": r["my_has_command"],
                 "watching": r["my_is_watching"],
                 "followed": r["my_has_follow"], "gift": r["my_has_gift"],
                 "ts": r["collected_at"]}
                for r in rows[:60]]

    # ------------------------------------------------------------------ 作品
    def works(self) -> Dict[str, Any]:
        rows = self.st.query(
            "SELECT aweme_id, author_id, nickname, title, create_time, "
            "media_type, collected_at FROM aweme_stats "
            "ORDER BY collected_at DESC LIMIT ?", (self.max_items * 2,))
        latest: Dict[str, Dict[str, Any]] = {}
        for r in rows:
            latest.setdefault(r["aweme_id"], r)
        stat_rows = self.st.query(
            "SELECT aweme_id, digg_count, comment_count, share_count, "
            "collect_count, play_count, duration_ms FROM aweme_stats "
            "ORDER BY collected_at DESC LIMIT ?", (self.max_items * 2,))
        stat_map: Dict[str, Dict[str, Any]] = {}
        for s in stat_rows:
            stat_map.setdefault(s["aweme_id"], s)
        out = []
        for aid, w in latest.items():
            s = stat_map.get(aid, {})
            mt = w.get("media_type")
            out.append({
                "aweme_id": aid,
                "author_id": w.get("author_id"),
                "nickname": _clip(w.get("nickname"), 50),
                "title": _clip(w.get("title"), 160),
                "media_type": mt,
                "is_image_text": (mt == 68 or mt == "68"),
                "duration_ms": s.get("duration_ms"),
                "create_time": w.get("create_time"),
                "digg": s.get("digg_count"),
                "comment": s.get("comment_count"),
                "share": s.get("share_count"),
                "collect": s.get("collect_count"),
                "play": s.get("play_count"),
            })
        out.sort(key=lambda x: -(x.get("digg") or 0))
        return {"count": len(out), "items": out[:self.max_items]}

    def users(self) -> List[Dict[str, Any]]:
        rows = self.st.query(
            "SELECT user_id, sec_uid, nickname, signature, aweme_count, "
            "follower_count, following_count, total_favorited, ip_location, "
            "collected_at FROM user_profiles ORDER BY collected_at DESC "
            "LIMIT ?", (self.max_items,))
        return [{"uid": r.get("user_id"), "sec_uid": _clip(r.get("sec_uid"), 60),
                 "nickname": _clip(r.get("nickname"), 60),
                 "desc": _clip(r.get("signature"), 160),
                 "aweme_count": r.get("aweme_count"),
                 "followers": r.get("follower_count"),
                 "following": r.get("following_count"),
                 "total_favorited": r.get("total_favorited"),
                 "ip_location": _clip(r.get("ip_location"), 30),
                 "collected_at": r.get("collected_at")}
                for r in rows]

    # ------------------------------------------------------------------ IM
    def im(self) -> Dict[str, Any]:
        if not self.account_id:
            rows = self.st.query(
                "SELECT account_id, count(*) convs FROM im_conversations "
                "GROUP BY account_id")
            if not rows:
                return {"accounts": [], "note": "尚未同步私信"}
            self.account_id = rows[0]["account_id"]
        convs = self.st.query(
            "SELECT conversation_id, peer_uid, update_time FROM "
            "im_conversations WHERE account_id=? "
            "ORDER BY COALESCE(update_time,0) DESC LIMIT 60",
            (self.account_id,))
        msgs = self.st.query(
            "SELECT ts, content, sender_uid, message_type, conversation_id "
            "FROM (SELECT create_time AS ts, content, sender_uid, "
            "message_type, conversation_id FROM im_messages "
            "WHERE account_id=? ORDER BY create_time DESC LIMIT ?) "
            "ORDER BY ts DESC", (self.account_id, self.max_items))
        counts = self.st.im_counts(self.account_id)
        budget = MAX_TEXT
        samples = []
        for m in msgs:
            c = _clip(m.get("content"), 200)
            if len(c) > budget:
                break
            budget -= len(c)
            samples.append({"ts": m["ts"], "conv": m["conversation_id"],
                            "from": m.get("sender_uid"),
                            "type": m.get("message_type"), "text": c})
        return {
            "account_id": self.account_id,
            "conversation_total": counts["conversations"],
            "message_total": counts["messages"],
            "conversations": [{"id": c["conversation_id"],
                               "peer": c["peer_uid"],
                               "updated": c["update_time"]}
                              for c in convs[:30]],
            "recent_messages": samples,
        }

    # ------------------------------------------------------------------ 其它
    def alerts(self) -> List[Dict[str, Any]]:
        rows = self.st.query(
            "SELECT payload FROM event_log WHERE topic='llm.alert' "
            "ORDER BY ts DESC LIMIT 50")
        out = []
        for r in rows:
            try:
                out.append(json.loads(r["payload"]))
            except Exception:
                continue
        return out[:50]

    def runtime(self) -> Dict[str, Any]:
        rows = self.st.query(
            "SELECT * FROM event_log ORDER BY ts DESC LIMIT 30")
        return {"recent_events": [{"ts": r["ts"], "topic": r["topic"]}
                                  for r in rows]}

    def counts(self) -> Dict[str, Any]:
        c = self.st.table_counts()
        keys = ["room_samples", "danmaku", "gift_events", "rank_snapshots",
                "lottery_snapshots", "aweme_stats", "user_profiles",
                "im_conversations", "im_messages", "event_log"]
        return {k: c.get(k, 0) for k in keys if k in c}

    # ------------------------------------------------------------------ 文本
    def to_prompt_block(self, data: Optional[Dict[str, Any]] = None
                        ) -> str:
        """转成给模型看的紧凑 JSON (受长度约束)。"""
        d = data or self.build_all()
        blob = json.dumps(d, ensure_ascii=False, default=str)
        if len(blob) > 60000:
            blob = blob[:30000] + "\n...[截断]...\n" + blob[-30000:]
        return blob
