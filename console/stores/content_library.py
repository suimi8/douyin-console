# -*- coding: utf-8 -*-
"""我的内容缓存、本地资料库、用户批量采集快照与博主分析快照。"""
from __future__ import annotations

import json
import os
import time
import uuid
from typing import Any, Dict, List, Optional

class ContentLibraryMixin:
    """我的内容缓存、本地资料库、用户批量采集快照与博主分析快照。"""

    # ------------------------------------------------------------ 我的内容缓存
    async def my_content_upsert_many(self, account_id: str, kind: str,
                                     rows: List[Dict[str, Any]]) -> int:
        now = time.time()
        n = 0
        for r in rows or []:
            iid = str(r.get("aweme_id") or r.get("item_id") or "")
            if not iid:
                continue
            await self.submit(
                "INSERT INTO my_content(account_id,kind,item_id,title,payload,"
                "updated_at) VALUES(__PH__) "
                "ON CONFLICT(account_id,kind,item_id) DO UPDATE SET "
                "title=excluded.title,payload=excluded.payload,"
                "updated_at=excluded.updated_at",
                (account_id, kind, iid, str(r.get("desc") or r.get("title") or "")[:300],
                 json.dumps(r, ensure_ascii=False, default=str)[:200000], now))
            n += 1
        if n:
            await self.flush()
        return n

    def my_content_list(self, account_id: str, kind: str,
                        limit: int = 200) -> List[Dict[str, Any]]:
        rows = self.query(
            "SELECT payload FROM my_content WHERE account_id=? AND kind=? "
            "ORDER BY updated_at DESC LIMIT ?", (account_id, kind, int(limit)))
        out = []
        for r in rows:
            try:
                out.append(json.loads(r["payload"]))
            except Exception:
                pass
        return out

    async def my_content_clear(self, account_id: str, kind: Optional[str] = None) -> None:
        if kind:
            await self.submit("DELETE FROM my_content WHERE account_id=? AND kind=?",
                              (account_id, kind))
        else:
            await self.submit("DELETE FROM my_content WHERE account_id=?", (account_id,))

    def _current_owner(self) -> Optional[str]:
        """当前租户的 owner_id (写入新列用)。无租户上下文时返回 None。"""
        scope = self.tenant_scope
        if scope is None:
            return None
        return scope.owner_id

    # ------------------------------------------------------------ 本地资料库
    def library_upsert_sync(self, kind: str, item_id: str, title: str,
                            payload: Any, source: str = "",
                            platform: str = "douyin") -> None:
        """同步写入（供 sync def 路由用，走同一把锁）。"""
        now = time.time()
        plat = (str(platform or "").strip().lower()) or "douyin"
        sql = ("INSERT INTO library_items(kind,item_id,title,payload,source,"
               "owner_id,platform,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?) "
               "ON CONFLICT(owner_id,kind,item_id) DO UPDATE SET "
               "title=excluded.title,payload=excluded.payload,"
               "source=excluded.source,platform=excluded.platform,"
               "updated_at=excluded.updated_at")
        with self._lock:
            cur = self._conn.cursor()
            cur.execute(sql, (kind, str(item_id), title or "",
                              json.dumps(payload, ensure_ascii=False,
                                         default=str)[:200000],
                              source, self._current_owner(), plat, now, now))
            self._conn.commit()
            cur.close()

    async def library_upsert(self, kind: str, item_id: str, title: str,
                             payload: Any, source: str = "",
                             platform: str = "douyin") -> None:
        """按 (owner_id,kind,item_id) 幂等写入；同一作品重复解析只更新时间。"""
        now = time.time()
        plat = (str(platform or "").strip().lower()) or "douyin"
        await self.submit(
            "INSERT INTO library_items(kind,item_id,title,payload,source,"
            "owner_id,platform,created_at,updated_at) VALUES(__PH__) "
            "ON CONFLICT(owner_id,kind,item_id) DO UPDATE SET "
            "title=excluded.title,payload=excluded.payload,"
            "source=excluded.source,platform=excluded.platform,"
            "updated_at=excluded.updated_at",
            (kind, str(item_id), title or "",
             json.dumps(payload, ensure_ascii=False, default=str)[:200000],
             source, self._current_owner(), plat, now, now))

    async def library_upsert_many(self, kind: str, rows: List[Dict[str, Any]],
                                  source: str = "",
                                  platform: str = "douyin") -> int:
        n = 0
        for r in rows or []:
            iid = str(r.get("item_id") or r.get("aweme_id") or r.get("sec_uid")
                      or r.get("mix_id") or "")
            if not iid:
                continue
            row_plat = str(r.get("platform") or platform or "douyin")
            await self.library_upsert(kind, iid, str(r.get("title") or ""),
                                      r.get("payload") or r, source,
                                      platform=row_plat)
            n += 1
        return n

    def library_list(self, kind: Optional[str] = None, q: Optional[str] = None,
                     limit: int = 100, offset: int = 0,
                     since: Optional[float] = None,
                     user: Optional[str] = None,
                     platform: Optional[str] = None) -> List[Dict[str, Any]]:
        sql = "SELECT * FROM library_items"
        where, args = [], []
        if kind:
            where.append("kind=?")
            args.append(kind)
        if q:
            where.append("(title LIKE ? OR item_id LIKE ?)")
            args += ["%" + q + "%", "%" + q + "%"]
        if since:
            where.append("updated_at>=?")
            args.append(float(since))
        if user:
            where.append("(payload LIKE ? OR item_id=?)")
            args += ["%" + user + "%", user]
        plat = (str(platform).strip().lower()) if platform is not None else ""
        if plat and plat != "all":
            where.append("platform=?")
            args.append(plat)
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY updated_at DESC LIMIT ? OFFSET ?"
        args += [max(1, min(int(limit), 1000)), max(0, int(offset))]
        rows = self.query(sql, tuple(args))
        for r in rows:
            try:
                r["payload"] = json.loads(r["payload"])
            except Exception:
                pass
            if not r.get("platform"):
                r["platform"] = "douyin"
        return rows

    def library_count(self, kind: Optional[str] = None, q: Optional[str] = None,
                      since: Optional[float] = None,
                      user: Optional[str] = None,
                      platform: Optional[str] = None) -> int:
        sql = "SELECT COUNT(*) c FROM library_items"
        where, args = [], []
        if kind:
            where.append("kind=?")
            args.append(kind)
        if q:
            where.append("(title LIKE ? OR item_id LIKE ?)")
            args += ["%" + q + "%", "%" + q + "%"]
        if since:
            where.append("updated_at>=?")
            args.append(float(since))
        if user:
            where.append("(payload LIKE ? OR item_id=?)")
            args += ["%" + user + "%", user]
        plat = (str(platform).strip().lower()) if platform is not None else ""
        if plat and plat != "all":
            where.append("platform=?")
            args.append(plat)
        if where:
            sql += " WHERE " + " AND ".join(where)
        row = self.query_one(sql, tuple(args))
        return int((row or {}).get("c") or 0)

    def library_get(self, rid: int) -> Optional[Dict[str, Any]]:
        r = self.query_one("SELECT * FROM library_items WHERE id=?", (int(rid),))
        if r:
            try:
                r["payload"] = json.loads(r["payload"])
            except Exception:
                pass
        return r

    def library_stats(self) -> Dict[str, Any]:
        by = {}
        for r in self.query(
                "SELECT kind, COUNT(*) n FROM library_items GROUP BY kind"):
            by[str(r["kind"])] = int(r["n"])
        total = sum(by.values())
        return {"total": total, "by_kind": by,
                "db_path": self.path,
                "db_bytes": os.path.getsize(self.path) if os.path.exists(self.path) else 0}

    async def library_delete(self, rid: int) -> bool:
        scope = self.tenant_scope
        if scope is not None and not scope.is_admin:
            oid = (scope.owner_id or "").strip()
            if not oid:
                return False
            # 先确认该行归属当前租户再删，禁止越权删除他人资料库记录
            row = self.query_one(
                "SELECT id FROM library_items WHERE id=? AND owner_id=?",
                (int(rid), oid),
            )
            if not row:
                return False
            await self.submit(
                "DELETE FROM library_items WHERE id=? AND owner_id=?",
                (int(rid), oid),
            )
            return True
        await self.submit("DELETE FROM library_items WHERE id=?", (int(rid),))
        return True

    async def library_delete_many(self, ids: List[int]) -> int:
        """批量删除（任务 9：点选删除）。非法 id 静默忽略；非管理员严格限定本租户 owner_id。"""
        good: List[int] = []
        for i in ids:
            try:
                good.append(int(i))
            except (TypeError, ValueError):
                continue
        if not good:
            return 0
        scope = self.tenant_scope
        n = len(good)
        ph = ",".join("?" * n)
        if scope is not None and not scope.is_admin:
            oid = (scope.owner_id or "").strip()
            if not oid:
                return 0
            own_rows = self.query(
                "SELECT id FROM library_items WHERE id IN (%s) AND owner_id=?" % ph,
                tuple(good) + (oid,),
            )
            own_ids = [int(r["id"]) for r in own_rows]
            if not own_ids:
                return 0
            ph2 = ",".join("?" * len(own_ids))
            await self.submit(
                "DELETE FROM library_items WHERE id IN (%s) AND owner_id=?" % ph2,
                tuple(own_ids) + (oid,),
            )
            await self.log_event("library.delete_many",
                                 {"ids": len(own_ids), "first": own_ids[:20], "owner_id": oid})
            return len(own_ids)
        await self.submit(
            "DELETE FROM library_items WHERE id IN (%s)" % ph,
            tuple(good))
        # 审计: 谁在什么时间清掉了哪些记录必须可回溯
        await self.log_event("library.delete_many",
                             {"ids": n, "first": good[:20]})
        return n

    async def library_clear(self, kind: Optional[str] = None) -> None:
        scope = self.tenant_scope
        if scope is not None and not scope.is_admin:
            oid = (scope.owner_id or "").strip()
            if not oid:
                return
            if kind:
                await self.submit(
                    "DELETE FROM library_items WHERE kind=? AND owner_id=?",
                    (kind, oid),
                )
            else:
                await self.submit(
                    "DELETE FROM library_items WHERE owner_id=?",
                    (oid,),
                )
            await self.log_event("library.clear", {"kind": kind or "", "owner_id": oid})
            return
        if kind:
            await self.submit("DELETE FROM library_items WHERE kind=?", (kind,))
        else:
            await self.submit("DELETE FROM library_items", ())
        await self.log_event("library.clear", {"kind": kind or ""})

    # ------------------------------------------------------ 用户批量采集任务快照
    _UB_TASK_FIELDS = (
        "task_id", "batch_id", "account_id", "target", "sec_uid", "nickname",
        "display_id", "state", "posts_state", "fav_state", "mix_state",
        "posts_count", "fav_count", "mix_count", "posts_claimed", "posts_diff",
        "posts_limit_hit", "over_claimed", "mix_truncated", "err_posts",
        "err_fav", "err_mix", "err", "started_at", "finished_at", "elapsed_ms",
        "created_at", "updated_at")

    def user_batch_put(self, task: Dict[str, Any],
                       items: Optional[Dict[str, List[str]]] = None
                       ) -> Dict[str, Any]:
        """原子写任务快照与三类明细集合。

        - ``started_at`` 首次写入后不再覆盖；
        - ``finished_at`` 只在首次进入终态时落值, 已非空则不覆盖；
        - 同一 ``(task_id, kind)`` 的明细整体替换, 不做增量合并；
        - 单次 commit, 明细写失败整体回滚。
        """
        tid = str(task.get("task_id") or "").strip()
        if not tid:
            return {"ok": False, "conflict": False, "row": {}, "reason": "task_id 不能为空"}
        now = time.time()
        state = str(task.get("state") or "running")
        terminal = state in ("done", "partial", "failed")
        fin = task.get("finished_at")
        fin = float(fin) if fin is not None else (now if terminal else None)
        row: Dict[str, Any] = {c: task.get(c) for c in self._UB_TASK_FIELDS}
        row.update({
            "task_id": tid,
            "batch_id": str(task.get("batch_id") or ""),
            "account_id": str(task.get("account_id") or ""),
            "target": str(task.get("target") or ""),
            "state": state,
            "posts_limit_hit": int(bool(task.get("posts_limit_hit"))),
            "over_claimed": int(bool(task.get("over_claimed"))),
            "mix_truncated": int(bool(task.get("mix_truncated"))),
            "started_at": float(task.get("started_at") or now),
            "finished_at": fin,
            "created_at": float(task.get("created_at") or now),
            "updated_at": now,
        })
        cols = self._UB_TASK_FIELDS
        set_cols = [c for c in cols
                    if c not in ("task_id", "started_at", "finished_at", "created_at")]
        assign = ",".join("%s=excluded.%s" % (c, c) for c in set_cols)
        assign += (",finished_at=COALESCE(user_batch_tasks.finished_at,"
                   "excluded.finished_at)")
        sql = ("INSERT INTO user_batch_tasks(%s) VALUES(%s) "
               "ON CONFLICT(task_id) DO UPDATE SET %s"
               % (",".join(cols), ",".join("?" * len(cols)), assign))
        with self._lock:
            cur = self._conn.cursor()
            try:
                cur.execute(
                    "SELECT account_id,batch_id,started_at,finished_at "
                    "FROM user_batch_tasks WHERE task_id=?", (tid,))
                old = cur.fetchone()
                if old is not None:
                    old_acc = str(old[0] or "")
                    old_batch = str(old[1] or "")
                    if (old_acc and row["account_id"] and old_acc != row["account_id"]) \
                            or (old_batch and row["batch_id"] and old_batch != row["batch_id"]):
                        return {"ok": False, "conflict": True, "row": {},
                                "reason": "task_id 已被其他账号或批次占用"}
                    row["started_at"] = float(old[2] or row["started_at"])
                    if old[3]:
                        row["finished_at"] = float(old[3])
                cur.execute(sql, tuple(row[c] for c in cols))
                for kind, ids in (items or {}).items():
                    if kind not in ("post", "favorite", "mix"):
                        continue
                    cur.execute("DELETE FROM user_batch_results "
                                "WHERE task_id=? AND kind=?", (tid, kind))
                    for pos, iid in enumerate(ids or []):
                        iid = str(iid or "").strip()
                        if not iid:
                            continue
                        cur.execute(
                            "INSERT OR IGNORE INTO user_batch_results"
                            "(task_id,kind,item_id,position,created_at,owner_id) "
                            "VALUES(?,?,?,?,?,?)",
                            (tid, kind, iid, pos, now, self._current_owner()))
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
            finally:
                cur.close()
        return {"ok": True, "conflict": False, "row": row}

    def user_batch_tasks_list(self, account_id: Optional[str] = None,
                              task_id: str = "", sec_uid: str = "",
                              batch_id: str = "", hours: float = 0.0,
                              states: Optional[List[str]] = None,
                              limit: int = 100,
                              offset: int = 0) -> Dict[str, Any]:
        """结果列表查询: 仅终态入列, 时间窗只作用于 finished_at。"""
        good = [s for s in (states or []) if s in ("done", "partial", "failed")]
        if not good:
            good = ["done", "partial", "failed"]
        where = ["state IN (%s)" % ",".join("?" * len(good))]
        args: List[Any] = list(good)
        if account_id is not None:
            where.append("account_id=?")
            args.append(str(account_id))
        if task_id:
            where.append("task_id=?")
            args.append(str(task_id))
        if sec_uid:
            where.append("sec_uid=?")
            args.append(str(sec_uid))
        if batch_id:
            where.append("batch_id=?")
            args.append(str(batch_id))
        cut = 0.0
        if hours and hours > 0:
            cut = time.time() - float(hours) * 3600.0
            where.append("finished_at IS NOT NULL AND finished_at>=?")
            args.append(cut)
        cond = " AND ".join(where)
        total = int((self.query_one(
            "SELECT COUNT(*) c FROM user_batch_tasks WHERE " + cond,
            tuple(args)) or {}).get("c") or 0)
        rows = self.query(
            "SELECT %s FROM user_batch_tasks WHERE %s "
            "ORDER BY finished_at DESC, task_id ASC LIMIT ? OFFSET ?"
            % (",".join(self._UB_TASK_FIELDS), cond),
            tuple(args) + (int(limit), int(offset)))
        rw = ["state IN ('pending','running')"]
        rargs: List[Any] = []
        if account_id is not None:
            rw.append("account_id=?")
            rargs.append(str(account_id))
        if cut:
            rw.append("created_at>=?")
            rargs.append(cut)
        running = int((self.query_one(
            "SELECT COUNT(*) c FROM user_batch_tasks WHERE " + " AND ".join(rw),
            tuple(rargs)) or {}).get("c") or 0)
        return {"rows": [self._ub_row(r) for r in rows], "total": total,
                "running_excluded": running}

    def user_batch_task_get(self, task_id: str) -> Optional[Dict[str, Any]]:
        """按 task_id 取单条快照（不判账号, 便于区分 403 与 404）。"""
        r = self.query_one(
            "SELECT %s FROM user_batch_tasks WHERE task_id=?"
            % ",".join(self._UB_TASK_FIELDS), (str(task_id),))
        return self._ub_row(r) if r else None

    def user_batch_items(self, task_id: str, kind: str,
                         limit: int = 50, offset: int = 0) -> Dict[str, Any]:
        """明细读取: 按 position 升序, 左连 library_items 取正文。"""
        lk = {"post": "post", "favorite": "favorite", "mix": "mix"}[kind]
        base = ("FROM user_batch_results r "
                "LEFT JOIN library_items li ON li.kind=? AND li.item_id=r.item_id "
                "WHERE r.task_id=? AND r.kind=?")
        total = int((self.query_one("SELECT COUNT(*) c " + base,
                                    (lk, str(task_id), kind)) or {}).get("c") or 0)
        missing = int((self.query_one(
            "SELECT COUNT(*) c " + base + " AND li.item_id IS NULL",
            (lk, str(task_id), kind)) or {}).get("c") or 0)
        rows = self.query(
            "SELECT r.item_id AS item_id, li.title AS title, li.payload AS payload "
            + base + " ORDER BY r.position ASC LIMIT ? OFFSET ?",
            (lk, str(task_id), kind, int(limit), int(offset)))
        items = []
        for r in rows:
            payload = None
            miss = True
            if r.get("payload"):
                try:
                    payload = json.loads(str(r["payload"]))
                    miss = payload is None
                except Exception:                        # noqa: BLE001
                    miss = True
            items.append({"item_id": str(r.get("item_id") or ""),
                          "title": r.get("title"),
                          "payload": payload,
                          "payload_missing": bool(miss)})
        return {"items": items, "total": total, "missing": missing}

    def user_batch_legacy_scan(self, limit: int = 100) -> List[Dict[str, Any]]:
        """存量 user_batch 数据派生视图: 三态 unknown、差额 not_comparable。

        仅用于新表为空时的降级展示, 计数为下界（可能被 /parse 覆盖 source）。
        """
        rows = self.query(
            "SELECT item_id, payload, updated_at FROM library_items "
            "WHERE kind='user' AND source='user_batch' "
            "ORDER BY updated_at DESC LIMIT ?", (int(limit),))
        out: List[Dict[str, Any]] = []
        for r in rows:
            su = str(r.get("item_id") or "")
            if not su:
                continue
            ts = float(r.get("updated_at") or 0.0)
            claimed = None
            if r.get("payload"):
                try:
                    obj = json.loads(str(r["payload"]))
                    if isinstance(obj, dict):
                        claimed = obj.get("aweme_count")
                except Exception:                        # noqa: BLE001
                    claimed = None
            counts = {}
            for kind in ("post", "favorite", "mix"):
                counts[kind] = int((self.query_one(
                    "SELECT COUNT(*) c FROM library_items "
                    "WHERE kind=? AND source='user_batch' AND payload LIKE ?",
                    (kind, '%' + su + '%')) or {}).get("c") or 0)
            out.append({
                "task_id": "legacy:%s:%d" % (su, int(ts)),
                "batch_id": "",
                "target": su,
                "sec_uid": su,
                "nickname": None,
                "display_id": None,
                "state": "done",
                "posts_state": "unknown",
                "fav_state": "unknown",
                "mix_state": "unknown",
                "posts_count": counts["post"],
                "fav_count": counts["favorite"],
                "mix_count": counts["mix"],
                "posts_claimed": int(claimed) if isinstance(claimed, (int, float)) else None,
                "posts_diff": "not_comparable",
                "posts_limit_hit": False,
                "over_claimed": False,
                "mix_truncated": False,
                "err_posts": None,
                "err_fav": None,
                "err_mix": None,
                "err": None,
                "elapsed_ms": None,
                "started_at": ts,
                "finished_at": ts,
                "legacy": True,
                "legacy_note": "存量派生: 计数为下界, 时间取最后写入时刻",
            })
        return out

    @staticmethod
    def _ub_row(r: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        """把 DDL 行转成对外规范化结构（布尔位转 bool）。"""
        if not r:
            return {}
        out = dict(r)
        for c in ("posts_limit_hit", "over_claimed", "mix_truncated"):
            out[c] = bool(out.get(c))
        out.setdefault("legacy", False)
        return out

    # ------------------------------------------------------------ 抖音博主分析历史快照 (按 owner_id 隔离)
    #
    # 只落**精简后的公开字段** (profile 摘要 + posts 摘要 + 派生指标):
    # Cookie / Authorization / 原始上游响应 / 任何密钥一律不进这张表。
    @staticmethod
    def _creator_snapshot_row(row: Dict[str, Any]) -> Dict[str, Any]:
        try:
            payload = json.loads(row.get("payload") or "{}")
        except Exception:
            payload = {}
        try:
            metrics = json.loads(row.get("metrics") or "{}")
        except Exception:
            metrics = {}
        return {
            "id": str(row.get("id") or ""),
            "owner_id": str(row.get("owner_id") or ""),
            "account_id": str(row.get("account_id") or ""),
            "sec_uid": str(row.get("sec_uid") or ""),
            "nickname": str(row.get("nickname") or ""),
            "created_at": float(row.get("created_at") or 0),
            "max_items": int(row.get("max_items") or 0),
            "payload": payload if isinstance(payload, dict) else {},
            "metrics": metrics if isinstance(metrics, dict) else {},
        }

    async def creator_snapshot_save(
        self,
        owner_id: str,
        *,
        account_id: str = "",
        sec_uid: str = "",
        nickname: str = "",
        max_items: int = 0,
        payload: Optional[Dict[str, Any]] = None,
        metrics: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """落一条博主分析快照。owner_id 为空直接拒收 (fail-closed)。"""
        oid = str(owner_id or "").strip()
        if not oid:
            raise ValueError("owner_id 不能为空")
        sid = "cs_" + uuid.uuid4().hex[:16]
        now = time.time()
        await self.execute_write(
            "INSERT INTO creator_snapshots"
            "(id, owner_id, account_id, sec_uid, nickname, created_at, max_items, "
            "payload, metrics) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                sid,
                oid,
                str(account_id or "").strip()[:128],
                str(sec_uid or "").strip()[:256],
                str(nickname or "").strip()[:120],
                now,
                max(0, int(max_items or 0)),
                json.dumps(payload if isinstance(payload, dict) else {},
                           ensure_ascii=False),
                json.dumps(metrics if isinstance(metrics, dict) else {},
                           ensure_ascii=False),
            ),
        )
        return {
            "id": sid,
            "owner_id": oid,
            "account_id": str(account_id or ""),
            "sec_uid": str(sec_uid or ""),
            "nickname": str(nickname or ""),
            "created_at": now,
            "max_items": max(0, int(max_items or 0)),
        }

    def creator_snapshots_list(
        self, owner_id: str, *, sec_uid: str = "",
        limit: int = 20, offset: int = 0,
    ) -> List[Dict[str, Any]]:
        """按属主分页列出快照 (可按 sec_uid 过滤)。"""
        oid = str(owner_id or "").strip()
        if not oid:
            return []
        lim = max(1, min(int(limit or 20), 100))
        off = max(0, int(offset or 0))
        cond = "owner_id=?"
        args: List[Any] = [oid]
        sid = str(sec_uid or "").strip()
        if sid:
            cond += " AND sec_uid=?"
            args.append(sid)
        args.extend([lim, off])
        rows = self.query(
            "SELECT id, owner_id, account_id, sec_uid, nickname, created_at, "
            "max_items, payload, metrics FROM creator_snapshots WHERE %s "
            "ORDER BY created_at DESC LIMIT ? OFFSET ?" % cond,
            tuple(args),
        )
        return [self._creator_snapshot_row(r) for r in rows]

    def creator_snapshots_count(
        self, owner_id: str, *, sec_uid: str = ""
    ) -> int:
        """统计当前属主 (可按 sec_uid 过滤) 的快照总数。"""
        oid = str(owner_id or "").strip()
        if not oid:
            return 0
        cond = "owner_id=?"
        args: List[Any] = [oid]
        sid = str(sec_uid or "").strip()
        if sid:
            cond += " AND sec_uid=?"
            args.append(sid)
        row = self.query_one(
            "SELECT COUNT(*) AS c FROM creator_snapshots WHERE %s" % cond,
            tuple(args),
        )
        try:
            return int((row or {}).get("c") or 0)
        except (TypeError, ValueError):
            return 0

    def creator_snapshot_get(
        self, owner_id: str, snapshot_id: str
    ) -> Optional[Dict[str, Any]]:
        """取单条快照详情 (跨租户不可见)。"""
        oid = str(owner_id or "").strip()
        sid = str(snapshot_id or "").strip()
        if not oid or not sid:
            return None
        row = self.query_one(
            "SELECT id, owner_id, account_id, sec_uid, nickname, created_at, "
            "max_items, payload, metrics FROM creator_snapshots "
            "WHERE id=? AND owner_id=?", (sid, oid),
        )
        return self._creator_snapshot_row(row) if row else None

    async def creator_snapshot_delete(
        self, owner_id: str, snapshot_id: str
    ) -> bool:
        """删除快照 (仅限本人)。"""
        oid = str(owner_id or "").strip()
        sid = str(snapshot_id or "").strip()
        if not oid or not sid:
            return False
        row = self.query_one(
            "SELECT id FROM creator_snapshots WHERE id=? AND owner_id=?",
            (sid, oid),
        )
        if not row:
            return False
        await self.execute_write(
            "DELETE FROM creator_snapshots WHERE id=? AND owner_id=?", (sid, oid))
        return True

__all__ = [
    "ContentLibraryMixin",
]
