# -*- coding: utf-8 -*-
"""P0 地基 1/3: SQLite 持久化层。

设计要点
--------
* WAL 模式 + 单写协程: SQLite 写并发是瓶颈, 因此所有写操作走
  ``Store.writer_loop()`` 这一条 asyncio 队列, 避免 "database is locked"。
* 批量提交: 高频写入 (弹幕/采样) 先进入内存批缓冲, 攒够 batch 或超时间
  再一次性 executemany, 显著降低 fsync 次数。
* 原始表 + 聚合表双写: 原始数据保留 30 天, 1 分钟聚合保留 1 年,
  兼顾"全量留痕供 AI 分析"与长期存储成本。
* 全表统一 ``ts`` (epoch 秒), 便于时序查询。

所有对外方法都是 async, 由调用方 await。
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import sqlite3
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Dict, FrozenSet, Iterable, List, Optional, Sequence, Tuple

from .db_paths import console_db_path
from .stores.schema import (
    _LEGACY_ACCOUNT_SECRET_COLUMNS,
    SCHEMA,
    ACCOUNT_INDEXES,
    _ACCOUNT_TABLE_DDL,
    _ACCOUNT_TABLE_PK,
    _ACCOUNT_INDEX_NAMES,
    _PLATFORM_MIGRATE_TABLES,
    _PLATFORM_INDEX_TABLES,
    SchemaMigrationMixin,
)
from .stores.tenant import (
    _TENANT_EXEMPT_TABLES,
    TenantScope,
    _NO_SCOPE,
    _tenant_scope_var,
    _SQL_TOKEN_RE,
    _SQL_FROM_STOP_WORDS,
    _sql_tokens,
    _unquote_ident,
    _quote_alias,
    _SQL_TRIVIA,
    _find_table_refs,
    _extract_referenced_tables,
    _rewrite_tenant_sql,
    TenantMixin,
)
from .stores.live_ops import LiveOpsMixin
from .stores.im_lead import ImLeadMixin
from .stores.ai_interaction import AiInteractionMixin
from .stores.content_library import ContentLibraryMixin
from .stores.plugins_commerce import PluginsCommerceMixin
from .stores.media_assets import MediaAssetsMixin
from .stores.publishing import PublishingMixin
from .stores.auto_edit import AutoEditMixin

log = logging.getLogger("console.store")

# 批量提交阈值
BATCH_SIZE = 200
BATCH_LINGER = 1.0  # 秒
_WRITE_TIMEOUT = 15.0


class StoreWriteError(RuntimeError):
    """请求的写入未全部提交。"""


@dataclass
class _Barrier:
    future: asyncio.Future
    reported_errors: int
    # 普通 flush 不带数据；需要回执的请求独占自己的事务，不能与相邻请求合批。
    chunks: Optional[List[Tuple[str, List[tuple]]]] = None


class Store(
    SchemaMigrationMixin,
    TenantMixin,
    LiveOpsMixin,
    ImLeadMixin,
    AiInteractionMixin,
    ContentLibraryMixin,
    PluginsCommerceMixin,
    MediaAssetsMixin,
    PublishingMixin,
    AutoEditMixin,
):
    """单库单写协程封装。"""

    def __init__(self, path: Optional[str] = None):
        raw_path = path if path is not None else os.environ.get("DY_CONSOLE_DB")
        if raw_path and self._is_memory_path(str(raw_path)):
            self.path = str(raw_path).strip()
        else:
            db_path = console_db_path(path)
            db_path.parent.mkdir(parents=True, exist_ok=True)
            self.path = str(db_path)
        self._lock = threading.RLock()
        self._closed = False
        self._read_tls = threading.local()
        self._read_conns: List[sqlite3.Connection] = []
        self._read_pool_lock = threading.Lock()
        self._use_read_pool = False
        self._conn = sqlite3.connect(self.path, timeout=30.0, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        # 租户隔离: 请求级上下文已迁到模块级 ContextVar (_tenant_scope_var,
        # 按 asyncio context 隔离, 并发请求互不覆盖 —— 见其定义处说明);
        # 实例上只剩表列缓存 (进程内, 读写都在 self._lock 保护下, 无并发问题)。
        self._cols_cache: Dict[str, FrozenSet[str]] = {}
        self._conn.executescript(SCHEMA)
        self._migrate_account_dimension()
        self._migrate_library_owner_unique()
        self._conn.executescript(ACCOUNT_INDEXES)
        # 轻量迁移: 老库补列 (列已存在则忽略)
        for _sql in (
            "ALTER TABLE llm_probe_log ADD COLUMN step TEXT",
            # 2026-10-18: 累计点赞 (只有 /webcast/room/enter/ 下发)
            "ALTER TABLE room_samples ADD COLUMN like_count INTEGER",
            # 2026-10-19: 会话对方昵称/头像（由 peer_sec_uid 反查后回填）
            "ALTER TABLE im_conversations ADD COLUMN nickname TEXT",
            "ALTER TABLE im_conversations ADD COLUMN avatar TEXT",
            "ALTER TABLE im_conversations ADD COLUMN profile_at REAL",
            # 2026-10-21: 服务端会话设置 (#51 ConversationSettingInfo) + 本地置顶
            "ALTER TABLE im_conversations ADD COLUMN pinned INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE im_conversations ADD COLUMN pinned_at REAL",
            "ALTER TABLE im_conversations ADD COLUMN muted INTEGER",
            "ALTER TABLE im_conversations ADD COLUMN favorite INTEGER",
            # 2026-10-21: 消息完整内容 JSON (旧版在 _norm_msg 抽平面文本时,
            # 图片/表情/卡片的 URL 结构被丢弃, UI 显示不出图 —— 补存原始
            # content 解码产物; 旧数据该列为 NULL, 解析时诚实降级)
            "ALTER TABLE im_messages ADD COLUMN content_obj TEXT",
            "ALTER TABLE event_log ADD COLUMN account_id TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE self_products ADD COLUMN delivery_type TEXT DEFAULT 'express'",
            "ALTER TABLE self_products ADD COLUMN delivery_note TEXT DEFAULT ''",
            "ALTER TABLE self_products ADD COLUMN platform TEXT DEFAULT 'Telegram私域'",
            "ALTER TABLE self_products ADD COLUMN contact_tg TEXT DEFAULT '@suimigg'",
            # 2026-11-05: 多租户隔离 —— 5 张不含 account_id 的用户数据表补
            # owner_id 列。旧行该列为 NULL, 读取时按"不可见"处理但不删除。
            "ALTER TABLE library_items ADD COLUMN owner_id TEXT",
            "ALTER TABLE aweme_stats ADD COLUMN owner_id TEXT",
            "ALTER TABLE user_profiles ADD COLUMN owner_id TEXT",
            "ALTER TABLE user_batch_results ADD COLUMN owner_id TEXT",
            "ALTER TABLE ai_chat_messages ADD COLUMN owner_id TEXT",
            # Lead Radar 兼容补列 (同时满足 store.SCHEMA 与 LeadRadarService)
            "ALTER TABLE lead_campaigns ADD COLUMN status TEXT NOT NULL DEFAULT 'active'",
            "ALTER TABLE lead_campaigns ADD COLUMN reply_prompt TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE lead_campaigns ADD COLUMN city TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE lead_campaigns ADD COLUMN min_score INTEGER NOT NULL DEFAULT 20",
            "ALTER TABLE lead_campaigns ADD COLUMN last_error TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE lead_campaigns ADD COLUMN auto_reply_enabled INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE lead_campaigns ADD COLUMN enabled INTEGER NOT NULL DEFAULT 1",
            "ALTER TABLE lead_campaigns ADD COLUMN topic TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE lead_campaigns ADD COLUMN reply_mode TEXT NOT NULL DEFAULT 'ai_topic'",
            "ALTER TABLE lead_campaigns ADD COLUMN script_templates_json TEXT NOT NULL DEFAULT '[]'",
            "ALTER TABLE lead_captures ADD COLUMN aweme_author TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE lead_captures ADD COLUMN comment_id TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE lead_captures ADD COLUMN peer_nickname TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE lead_captures ADD COLUMN score INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE lead_captures ADD COLUMN score_reason TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE lead_captures ADD COLUMN draft_reply TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE lead_captures ADD COLUMN draft_model TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE lead_captures ADD COLUMN dm_inbound INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE lead_captures ADD COLUMN dm_inbound_at REAL",
            "ALTER TABLE lead_captures ADD COLUMN converted_at REAL",
            "ALTER TABLE lead_captures ADD COLUMN note TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE lead_captures ADD COLUMN cid TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE lead_captures ADD COLUMN peer_name TEXT DEFAULT ''",
            "ALTER TABLE lead_captures ADD COLUMN intent_score INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE lead_captures ADD COLUMN intent_reason TEXT DEFAULT ''",
            "ALTER TABLE lead_captures ADD COLUMN reply_draft TEXT DEFAULT ''",
            "ALTER TABLE lead_captures ADD COLUMN like_status TEXT NOT NULL DEFAULT 'not_supported'",
            "ALTER TABLE lead_captures ADD COLUMN aweme_author_sec_uid TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE lead_captures ADD COLUMN aweme_cover TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE lead_captures ADD COLUMN aweme_create_time REAL",
            "ALTER TABLE lead_captures ADD COLUMN aweme_comment_count INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE lead_captures ADD COLUMN aweme_digg_count INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE lead_captures ADD COLUMN peer_ip_label TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE lead_captures ADD COLUMN comment_digg_count INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE lead_captures ADD COLUMN comment_create_time REAL",
            "ALTER TABLE lead_captures ADD COLUMN intent_tags_json TEXT NOT NULL DEFAULT '[]'",
            "ALTER TABLE lead_captures ADD COLUMN recommended_action TEXT NOT NULL DEFAULT 'reply'",
            "ALTER TABLE lead_captures ADD COLUMN video_relevance_score INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE media_assets ADD COLUMN sha256 TEXT NOT NULL DEFAULT ''",
            # 2026-12-11: 抖音博主分析历史快照 (creator_snapshots)。
            #   新表由 SCHEMA 的 CREATE TABLE IF NOT EXISTS 负责, 这里只补列:
            #   旧库若已存在同名表但缺列, 幂等补齐 (列已存在则 OperationalError 被吞)。
            "ALTER TABLE creator_snapshots ADD COLUMN owner_id TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE creator_snapshots ADD COLUMN account_id TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE creator_snapshots ADD COLUMN sec_uid TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE creator_snapshots ADD COLUMN nickname TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE creator_snapshots ADD COLUMN created_at REAL NOT NULL DEFAULT 0",
            "ALTER TABLE creator_snapshots ADD COLUMN max_items INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE creator_snapshots ADD COLUMN payload TEXT NOT NULL DEFAULT '{}'",
            "ALTER TABLE creator_snapshots ADD COLUMN metrics TEXT NOT NULL DEFAULT '{}'",
        ):
            try:
                self._conn.execute(_sql)
                self._conn.commit()
            except sqlite3.OperationalError:
                pass
        for _idx_sql in (
            "CREATE INDEX IF NOT EXISTS ix_evt_account ON event_log(account_id, ts)",
            "CREATE INDEX IF NOT EXISTS ix_media_assets_owner_sha256 ON media_assets(owner_id, sha256)",
            # 2026-12-11: 抖音博主分析历史快照索引 (放在迁移之后, 缺列则跳过)
            "CREATE INDEX IF NOT EXISTS ix_creator_snap_owner_ts "
            "ON creator_snapshots(owner_id, created_at DESC)",
            "CREATE INDEX IF NOT EXISTS ix_creator_snap_owner_sec "
            "ON creator_snapshots(owner_id, sec_uid)",
        ):
            try:
                self._conn.execute(_idx_sql)
                self._conn.commit()
            except sqlite3.OperationalError:
                pass
        self._migrate_platform_dimension()
        self._conn.commit()
        # 旧版 collector 把表情当礼物写入 gift_name=NULL 的脏行；没有名字的行
        # 无法参与礼物榜/音币统计，启动时清掉（collector 已修，不再产生）。
        try:
            self._conn.execute("DELETE FROM gift_events WHERE gift_name IS NULL")
            self._conn.commit()
        except sqlite3.OperationalError:
            pass
        self._scan_legacy_accounts()
        self._seed_default_ads_and_products()
        self._use_read_pool = self._can_use_wal_read_pool()
        # SEC-23: 设置队列容量上限 10000，提供自然异步背压，防止 OOM
        self._q: "asyncio.Queue[Optional[tuple | _Barrier]]" = asyncio.Queue(maxsize=10000)
        self._submit_lock = asyncio.Lock()
        self._writer: Optional[asyncio.Task] = None
        self._started = False
        self._reported_errors = 0
        self._accepting = True
        self._buf: List[tuple] = []
        self.stats = {"writes": 0, "batches": 0, "errors": 0}
        self.last_error: Optional[str] = None

    # ---------------------------------------------------------------- 写协程
    def _ensure_writer(self) -> None:
        if self._writer is None or self._writer.done():
            self._writer = asyncio.create_task(self._writer_loop())

    async def start(self) -> "Store":
        self._migrate_platform_dimension()
        self._started = True
        self._ensure_writer()
        return self

    async def close(self) -> None:
        """停止接收新写入，排空队列并关闭连接。

        关键点：哨兵必须排在所有已入队写入之后，且写协程不能因为
        ``_closed`` 提前退出；否则停机时最后一批事件会被静默丢弃。
        """
        if self._closed:
            return
        # 与 submit 使用同一把锁: 保证哨兵之后不会再有写入插队。
        async with self._submit_lock:
            self._accepting = False
            if self._q.full():
                self._ensure_writer()
            await self._q.put(None)
            self._ensure_writer()
        if self._writer:
            try:
                await asyncio.wait_for(self._writer, timeout=15)
            except (asyncio.TimeoutError, asyncio.CancelledError):
                self._writer.cancel()
                try:
                    await self._writer
                except (asyncio.CancelledError, Exception):
                    pass
        self._flush()
        with self._read_pool_lock:
            self._closed = True
            read_conns = list(self._read_conns)
            self._read_conns.clear()
        for rc in read_conns:
            try:
                rc.close()
            except Exception:
                pass
        try:
            if hasattr(self._read_tls, "conn"):
                delattr(self._read_tls, "conn")
        except Exception:
            pass
        try:
            with self._lock:
                self._conn.commit()
                self._conn.close()
        except Exception:
            pass

    async def _writer_loop(self) -> None:
        # 未显式 start 的脚本也走同一个写协程，队列排空后不常驻。
        while self._started or not self._q.empty():
            timed_out = False
            try:
                if not self._q.empty():
                    item = self._q.get_nowait()
                else:
                    item = await asyncio.wait_for(self._q.get(), timeout=BATCH_LINGER)
            except asyncio.TimeoutError:
                item = None
                timed_out = True
            except asyncio.CancelledError:
                break
            if isinstance(item, tuple):
                self._buf.append(item)
                if len(self._buf) < BATCH_SIZE and (self._started or not self._q.empty()):
                    continue
            if self._buf:
                # SQLite 等锁、重试与死信 I/O 不得阻塞事件循环或超时计时器。
                await asyncio.to_thread(self._flush)
            if isinstance(item, _Barrier):
                if item.chunks is not None:
                    affected = await asyncio.to_thread(self._write_chunks, item.chunks)
                    if not item.future.done():
                        item.future.set_result(affected)
                elif not item.future.done():
                    # 包括先前达到阈值或空闲自动提交的失败。超时的屏障不能吞掉错误。
                    errors = self.stats["errors"]
                    item.future.set_result(errors == item.reported_errors)
                    self._reported_errors = errors
            if item is None and not timed_out:
                break
        if self._buf:
            await asyncio.to_thread(self._flush)

    def _dead_letter(self, stmt: str, rows: List[tuple], exc: Exception) -> None:
        """把无法写入的批次落旁路日志，避免静默丢失且不阻塞后续写入。"""
        try:
            path = self.path + ".deadletter.jsonl"
            with open(path, "a", encoding="utf-8") as f:
                for args in rows:
                    f.write(json.dumps({"ts": time.time(), "sql": stmt,
                                        "args": list(args),
                                        "error": "%s: %s" % (
                                            type(exc).__name__, exc)},
                                       ensure_ascii=False, default=str) + "\n")
        except Exception as write_exc:  # noqa: BLE001
            self.last_error = "deadletter: %s: %s" % (
                type(write_exc).__name__, write_exc)

    def _flush(self) -> None:
        """按连续相同模板与参数个数分块，保持跨语句的时序因果一致性。"""
        if not self._buf:
            return
        pending = self._buf
        self._buf = []
        chunks: List[Tuple[str, List[tuple]]] = []
        for stmt, args in pending:
            if (chunks and chunks[-1][0] == stmt
                    and len(chunks[-1][1][0]) == len(args)):
                chunks[-1][1].append(args)
            else:
                chunks.append((stmt, [args]))
        self._write_chunks(chunks)

    def _write_chunks(self, chunks: List[Tuple[str, List[tuple]]]) -> int:
        """只累计 commit 后的实际影响行数；失败组回滚并落死信。"""
        affected = 0
        dead_letters: List[Tuple[str, List[tuple], Exception]] = []
        with self._lock:
            cur = self._conn.cursor()
            for stmt, rows in chunks:
                ph = ",".join("?" * len(rows[0]))
                full_sql = stmt.replace("__PH__", ph)
                success = False
                last_exc = None
                # SEC-17: 遇到 transient locked 增加轻量重试 (最多 3 次)
                for attempt in range(3):
                    try:
                        cur.executemany(full_sql, rows)
                        self._conn.commit()
                        affected += max(0, cur.rowcount)
                        self.stats["batches"] += 1
                        self.stats["writes"] += len(rows)
                        success = True
                        break
                    except sqlite3.OperationalError as exc:
                        last_exc = exc
                        if "locked" in str(exc).lower() or "busy" in str(exc).lower():
                            try:
                                self._conn.rollback()
                            except Exception:
                                pass
                            time.sleep(0.05 * (attempt + 1))
                            continue
                        else:
                            break
                    except Exception as exc:  # noqa: BLE001
                        last_exc = exc
                        break
                if not success and last_exc is not None:
                    self.stats["errors"] += 1
                    self.last_error = "%s: %s" % (type(last_exc).__name__, last_exc)
                    try:
                        self._conn.rollback()
                    except Exception:
                        pass
                    # SEC-41: 死信写盘移出核心数据库锁，防止锁内文件 I/O 阻塞主线程
                    dead_letters.append((stmt, rows, last_exc))
            try:
                cur.close()
            except Exception:
                pass
        for stmt, rows, exc in dead_letters:
            self._dead_letter(stmt, rows, exc)
        return affected

    async def _enqueue(self, item: tuple | _Barrier) -> None:
        async with self._submit_lock:
            if not self._accepting:
                raise StoreWriteError("Store 已关闭，拒绝新的写入")
            if self._q.full():
                self._ensure_writer()
            await self._q.put(item)
            if isinstance(item, _Barrier):
                self._ensure_writer()

    async def submit(self, sql: str, args: Sequence[Any]) -> None:
        """投递一条写操作。sql 里的每组值用 __PH__ 占位。"""
        await self._enqueue((sql, tuple(args)))

    async def submit_many(self, sql: str, rows: Iterable[Sequence[Any]]) -> int:
        n = 0
        for r in rows:
            await self.submit(sql, r)
            n += 1
        return n

    async def _wait_barrier(self, barrier: _Barrier) -> int | bool:
        await self._enqueue(barrier)
        # 不持有 _submit_lock 等回执；超时只取消等待，已入队写入仍按序完成。
        return await barrier.future

    async def flush(self, timeout: Optional[float] = _WRITE_TIMEOUT) -> bool:
        """上次确认至本屏障之间有失败、超时或已停止接收时返回 False。"""
        barrier = _Barrier(asyncio.get_running_loop().create_future(), self._reported_errors)
        try:
            return bool(await asyncio.wait_for(self._wait_barrier(barrier), timeout))
        except (asyncio.TimeoutError, StoreWriteError):
            return False

    async def _write_confirmed(self, groups: List[Tuple[str, List[tuple]]], *,
                               timeout: Optional[float], strict: bool) -> int:
        chunks = [(sql, rows[i:i + BATCH_SIZE]) for sql, rows in groups
                  for i in range(0, len(rows), BATCH_SIZE)]
        barrier = _Barrier(asyncio.get_running_loop().create_future(),
                           self._reported_errors, chunks)
        count = await asyncio.wait_for(self._wait_barrier(barrier), timeout)
        if strict and count != sum(len(rows) for _, rows in groups):
            raise StoreWriteError("写入未全部提交")
        return count

    # ---------------------------------------------------------------- 读 (WAL 只读连接池)
    @staticmethod
    def _is_memory_path(path: str) -> bool:
        p = (path or "").strip().lower()
        return (not p) or p == ":memory:" or ":memory:" in p or "mode=memory" in p

    def _can_use_wal_read_pool(self) -> bool:
        if self._is_memory_path(self.path):
            return False
        try:
            row = self._conn.execute("PRAGMA journal_mode").fetchone()
            mode = str(row[0]).strip().lower() if row and row[0] else ""
            return mode == "wal"
        except Exception:
            return False

    def _read_conn(self) -> sqlite3.Connection:
        """返回当前线程专属的只读 WAL 连接；内存库或非 WAL 库回退主连接。"""
        if self._closed or not self._use_read_pool:
            return self._conn
        conn = getattr(self._read_tls, "conn", None)
        if conn is not None:
            return conn
        conn = sqlite3.connect(
            self.path,
            timeout=10.0,
            check_same_thread=False,
            isolation_level=None,
        )
        try:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA query_only = ON")
            conn.execute("PRAGMA busy_timeout = 5000")
            conn.execute("PRAGMA temp_store = MEMORY")
        except Exception:
            try:
                conn.close()
            except Exception:
                pass
            raise
        with self._read_pool_lock:
            if self._closed:
                try:
                    conn.close()
                except Exception:
                    pass
                return self._conn
            self._read_conns.append(conn)
            self._read_tls.conn = conn
        return conn

    @contextmanager
    def read_connection(self):
        """获取只读连接上下文：磁盘 WAL 库无锁复用线程本地只读连接，内存/非 WAL 库加锁回退主连接。"""
        if self._use_read_pool and not self._closed:
            yield self._read_conn()
        else:
            with self._lock:
                yield self._conn

    def query(self, sql: str, args: Sequence[Any] = ()) -> List[Dict[str, Any]]:
        with self.read_connection() as conn:
            sql2, args2 = self._apply_tenant(sql, args)
            return [dict(r) for r in conn.execute(sql2, tuple(args2)).fetchall()]

    def query_authorized(
        self,
        sql: str,
        args: Sequence[Any] = (),
        authorizer: Optional[Any] = None,
    ) -> List[Dict[str, Any]]:
        """在只读连接上先完成租户改写 (含 PRAGMA table_info 缓存填充), 再安装临时 SQLite authorizer 执行只读查询。"""
        with self.read_connection() as conn:
            sql2, args2 = self._apply_tenant(sql, args)
            if authorizer is None:
                return [dict(r) for r in conn.execute(sql2, tuple(args2)).fetchall()]
            conn.set_authorizer(authorizer)
            try:
                return [dict(r) for r in conn.execute(sql2, tuple(args2)).fetchall()]
            finally:
                conn.set_authorizer(None)

    def query_one(self, sql: str, args: Sequence[Any] = ()) -> Optional[Dict[str, Any]]:
        with self.read_connection() as conn:
            sql2, args2 = self._apply_tenant(sql, args)
            r = conn.execute(sql2, tuple(args2)).fetchone()
            return dict(r) if r else None

    # ---------------------------------------------------------------- 设置
    async def set_setting(self, key: str, value: Any, by: str = "api") -> None:
        await self.submit(
            "INSERT INTO settings(key,value,updated_at,updated_by) VALUES(__PH__) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value,"
            "updated_at=excluded.updated_at, updated_by=excluded.updated_by",
            (key, json.dumps(value, ensure_ascii=False), time.time(), by))
        # SEC-43: 即时刷盘，保证设置读写因果一致性
        await self.flush()

    def get_setting(self, key: str, default: Any = None) -> Any:
        r = self.query_one("SELECT value FROM settings WHERE key=?", (key,))
        if not r:
            return default
        try:
            return json.loads(r["value"])
        except Exception:
            return default

    def all_settings(self) -> Dict[str, Any]:
        out = {}
        for r in self.query("SELECT key,value,updated_at,updated_by FROM settings"):
            try:
                out[r["key"]] = json.loads(r["value"])
            except Exception:
                out[r["key"]] = r["value"]
        return out

    # ---------------------------------------------------------------- 游标
    async def save_cursor(self, key: str, value: Any,
                          account_id: str = "") -> None:
        await self.submit(
            "INSERT INTO cursors(account_id,key,value,updated_at) "
            "VALUES(__PH__) "
            "ON CONFLICT(account_id,key) DO UPDATE SET "
            "value=excluded.value, updated_at=excluded.updated_at",
            (str(account_id or ""), key,
             json.dumps(value, ensure_ascii=False), time.time()))
        # SEC-43: 即时刷盘，保证游标读写因果一致性
        await self.flush()

    def load_cursor(self, key: str, default: Any = None,
                    account_id: str = "") -> Any:
        r = self.query_one(
            "SELECT value FROM cursors WHERE account_id=? AND key=?",
            (str(account_id or ""), key))
        if not r:
            return default
        try:
            return json.loads(r["value"])
        except Exception:
            return default

    @staticmethod
    def account_sql(alias: str = "", account_id: str = "") -> tuple:
        """返回 ``("alias.account_id=?", (account_id,))`` 只读过滤片段。

        账号维度改造后, 历史 analytics 查询仍在按 room_id 聚合; 新增只读
        查询应使用本辅助函数显式限定账号, 避免不同账号的数据串在一起。
        """
        prefix = (str(alias).strip() + ".") if alias else ""
        return ("%saccount_id=?" % prefix, (str(account_id or ""),))



_store: Optional[Store] = None


def get_store() -> Store:
    global _store
    if _store is None:
        _store = Store()
    return _store

__all__ = [
    "Store",
    "StoreWriteError",
    "get_store",
    "BATCH_SIZE",
    "BATCH_LINGER",
    "_WRITE_TIMEOUT",
    "_Barrier",
    "_store",
    "console_db_path",
    "log",
    "FrozenSet",
    "Iterable",
    "_LEGACY_ACCOUNT_SECRET_COLUMNS",
    "SCHEMA",
    "ACCOUNT_INDEXES",
    "_ACCOUNT_TABLE_DDL",
    "_ACCOUNT_TABLE_PK",
    "_ACCOUNT_INDEX_NAMES",
    "_PLATFORM_MIGRATE_TABLES",
    "_PLATFORM_INDEX_TABLES",
    "_TENANT_EXEMPT_TABLES",
    "TenantScope",
    "_NO_SCOPE",
    "_tenant_scope_var",
    "_SQL_TOKEN_RE",
    "_SQL_FROM_STOP_WORDS",
    "_sql_tokens",
    "_unquote_ident",
    "_quote_alias",
    "_SQL_TRIVIA",
    "_find_table_refs",
    "_extract_referenced_tables",
    "_rewrite_tenant_sql",
]
