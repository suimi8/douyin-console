# -*- coding: utf-8 -*-
"""SQLite WAL 线程本地只读连接池测试。"""
from __future__ import annotations

import os
import shutil
import sqlite3
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor

from console.store import Store, TenantScope


class StoreWalReadPoolTests(unittest.IsolatedAsyncioTestCase):
    async def test_disk_wal_read_connection_is_query_only_and_reused(self):
        tmpdir = tempfile.mkdtemp(prefix="dy-wal-pool-")
        db_path = os.path.join(tmpdir, "console.db")
        st = Store(db_path)
        try:
            self.assertTrue(st._use_read_pool)
            self.assertEqual(len(st._read_conns), 0)

            with st.read_connection() as conn1:
                self.assertIsNot(conn1, st._conn)
                self.assertEqual(conn1.execute("PRAGMA query_only").fetchone()[0], 1)
                self.assertEqual(conn1.execute("PRAGMA busy_timeout").fetchone()[0], 5000)
                self.assertEqual(conn1.execute("PRAGMA temp_store").fetchone()[0], 2)
                with self.assertRaises(sqlite3.OperationalError):
                    conn1.execute(
                        "INSERT INTO settings(key,value,updated_at,updated_by) "
                        "VALUES('k','1',1.0,'test')"
                    )
                self.assertFalse(conn1.in_transaction)

            with st.read_connection() as conn2:
                self.assertIs(conn2, conn1)
            self.assertEqual(len(st._read_conns), 1)
        finally:
            await st.close()
            shutil.rmtree(tmpdir, ignore_errors=False)

    async def test_concurrent_reads_do_not_block_when_write_lock_held(self):
        tmpdir = tempfile.mkdtemp(prefix="dy-wal-conc-")
        db_path = os.path.join(tmpdir, "console.db")
        st = Store(db_path)
        await st.start()
        try:
            await st.set_setting("wal.flag", {"ok": True}, by="test")
            await st.submit(
                "INSERT INTO room_samples(account_id,room_id,ts,online_user_count) VALUES(__PH__)",
                ("acct-1", "room-1", 1000.0, 88),
            )
            await st.write_live_gifts([
                {
                    "account_id": "acct-1",
                    "room_id": "room-1",
                    "msg_id": "m1",
                    "ts": 1001.0,
                    "user_id": "123456",
                    "nickname": "Alice",
                    "token": "[rose]",
                    "gift_name": "Rose",
                    "gift_id": 1,
                    "diamond_count": 10,
                    "qty": 2,
                }
            ])
            await st.write_im_conversations("acct-1", [{"conversation_id": "conv-1", "peer_uid": "p1"}])
            st.set_tenant_scope(TenantScope(account_ids=("acct-1",), owner_id="u1", is_admin=False))
            await st.library_upsert("video", "aweme-1", "Sample", {"v": 1})
            await st.douyin_publish_history_add(
                "u1",
                account_id="acct-1",
                publish_type="video",
                title="DY Title",
                content="body",
                tags=[],
                media_ids=[],
                visibility="公开可见",
                is_daily=False,
                schedule_at="",
                via="creator_web",
                ok=True,
            )
            await st.xhs_publish_history_add("u1", account_id="acct-1", title="XHS Title", ok=True)
            await st.creator_snapshot_save(
                "u1",
                account_id="acct-1",
                sec_uid="sec-1",
                nickname="CreatorA",
                payload={"x": 1},
                metrics={"m": 2},
            )
            await st.flush()
            st.clear_tenant_scope()

            lock_acquired = threading.Event()
            release_lock = threading.Event()

            def _hold_write_lock():
                with st._lock:
                    lock_acquired.set()
                    release_lock.wait(timeout=10.0)

            holder = threading.Thread(target=_hold_write_lock, daemon=True)
            holder.start()
            self.assertTrue(lock_acquired.wait(timeout=2.0))

            try:
                def _reader_worker(idx: int) -> int:
                    st.set_tenant_scope(TenantScope(account_ids=("acct-1",), owner_id="u1", is_admin=False))
                    try:
                        for _ in range(10):
                            with st.read_connection() as c:
                                self.assertIsNot(c, st._conn)
                            self.assertEqual(st.get_setting("wal.flag"), {"ok": True})
                            self.assertEqual(len(st.query("SELECT room_id FROM room_samples")), 1)
                            self.assertIsNotNone(st.query_one("SELECT room_id FROM room_samples LIMIT 1"))
                            self.assertEqual(len(st.query_authorized("SELECT room_id FROM room_samples")), 1)
                            self.assertEqual(len(st.live_gifts_recent("room-1", account_id="acct-1")), 1)
                            self.assertEqual(st.live_gifts_totals("room-1", account_id="acct-1")["event_rows"], 1)
                            self.assertEqual(len(st.im_conversations("acct-1")), 1)
                            self.assertEqual(st.im_counts("acct-1")["conversations"], 1)
                            self.assertEqual(len(st.library_list(kind="video")), 1)
                            self.assertEqual(st.library_count(kind="video"), 1)
                            self.assertEqual(len(st.douyin_publish_history_list("u1")), 1)
                            self.assertEqual(len(st.xhs_publish_history_list("u1")), 1)
                            self.assertEqual(len(st.creator_snapshots_list("u1")), 1)
                        return idx
                    finally:
                        st.clear_tenant_scope()

                t0 = time.monotonic()
                with ThreadPoolExecutor(max_workers=6) as pool:
                    results = list(pool.map(_reader_worker, range(6)))
                elapsed = time.monotonic() - t0
                self.assertEqual(results, list(range(6)))
                self.assertLess(elapsed, 5.0)
                self.assertGreaterEqual(len(st._read_conns), 1)
            finally:
                release_lock.set()
                holder.join(timeout=5.0)
        finally:
            await st.close()
            shutil.rmtree(tmpdir, ignore_errors=False)

    async def test_memory_db_falls_back_to_main_connection_safely(self):
        st = Store(":memory:")
        await st.start()
        try:
            self.assertFalse(st._use_read_pool)
            await st.set_setting("mem.key", "ok", by="test")
            await st.submit(
                "INSERT INTO room_samples(account_id,room_id,ts) VALUES(__PH__)",
                ("acct-m", "room-m", 1234.0),
            )
            await st.flush()

            with st.read_connection() as conn:
                self.assertIs(conn, st._conn)
            self.assertEqual(len(st._read_conns), 0)
            self.assertEqual(st.get_setting("mem.key"), "ok")
            rows = st.query("SELECT room_id FROM room_samples WHERE account_id=?", ("acct-m",))
            self.assertEqual(rows, [{"room_id": "room-m"}])
            self.assertEqual(st.query_one("SELECT COUNT(*) AS c FROM room_samples")["c"], 1)
        finally:
            await st.close()

    async def test_close_releases_all_read_connections_and_windows_file_handles(self):
        tmpdir = tempfile.mkdtemp(prefix="dy-wal-close-")
        db_path = os.path.join(tmpdir, "console.db")
        st = Store(db_path)
        await st.start()
        try:
            await st.set_setting("cleanup.test", 1, by="test")
            barrier = threading.Barrier(4)
            created_conns: list[sqlite3.Connection] = []
            conns_lock = threading.Lock()

            def _touch_read_conn(_: int) -> None:
                with st.read_connection() as c:
                    c.execute("SELECT 1").fetchone()
                    with conns_lock:
                        created_conns.append(c)
                barrier.wait(timeout=5.0)

            with ThreadPoolExecutor(max_workers=4) as pool:
                list(pool.map(_touch_read_conn, range(4)))

            self.assertGreaterEqual(len(st._read_conns), 4)
            await st.close()
            self.assertEqual(len(st._read_conns), 0)

            for rc in created_conns:
                with self.assertRaises(sqlite3.ProgrammingError):
                    rc.execute("SELECT 1")

            with st.read_connection() as closed_conn:
                self.assertIs(closed_conn, st._conn)
                with self.assertRaises(sqlite3.ProgrammingError):
                    closed_conn.execute("SELECT 1")
            self.assertEqual(len(st._read_conns), 0)

            os.unlink(db_path)
            for suffix in ("-wal", "-shm"):
                sidecar = db_path + suffix
                if os.path.exists(sidecar):
                    os.unlink(sidecar)
            self.assertFalse(os.path.exists(db_path))
        finally:
            if not st._closed:
                await st.close()
            if os.path.exists(tmpdir):
                shutil.rmtree(tmpdir, ignore_errors=False)


if __name__ == "__main__":
    unittest.main()
