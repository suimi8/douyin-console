"""离线回归：只在临时目录中使用合成 SQLite 表和消息。"""
from __future__ import annotations

import asyncio
import os
import sqlite3
import tempfile
import threading
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from console import store, user_auth
from console.db_paths import console_db_path
from console.store import Store, StoreWriteError


class StoreRegression(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        env = patch.dict(os.environ, DY_CONSOLE_DB=str(self.root / 'sub' / 'test.db'))
        env.start()
        self.addCleanup(env.stop)
        self.st = Store()
        self.addAsyncCleanup(self.st.close)

    async def test_database_path_resolution(self):
        expected = (self.root / 'sub' / 'test.db').resolve()
        self.assertEqual(Path(self.st.path).resolve(), expected)
        self.assertEqual(user_auth._user_db_path().resolve(), expected)
        with closing(user_auth._get_conn()) as conn:
            self.assertEqual(Path(conn.execute('PRAGMA database_list').fetchone()[2]).resolve(), expected)
        other = (self.root / 'override.db').resolve()
        self.assertEqual(console_db_path(str(other)).resolve(), other)
        with patch.object(user_auth, 'DB_PATH', other):
            self.assertEqual(user_auth._user_db_path().resolve(), other)
        with patch.dict(os.environ, DY_CONSOLE_DB=''):
            default = Path(store.__file__).resolve().parent / 'data' / 'console.db'
            self.assertEqual(console_db_path(), default)
            self.assertEqual(user_auth._user_db_path(), default)

    async def test_no_writer_flush_and_commit_visibility(self):
        await self.st.submit('INSERT INTO missing VALUES(__PH__)', (1,))
        self.assertFalse(await self.st.flush())
        self.assertTrue(await self.st.flush())
        rows = [{}, {'server_message_id': 'a', 'content': 'one'}]
        self.assertEqual(await self.st.write_im_messages('test', rows), 1)
        rows[1]['content'] = 'two'
        self.assertEqual(await self.st.write_im_messages('test', rows), 1)
        with closing(sqlite3.connect(self.st.path)) as conn:
            self.assertEqual(conn.execute('SELECT content FROM im_messages').fetchall(), [('two',)])
        self.assertEqual(await self.st.write_im_conversations('test', [
            {'conversation_id': 'a'}, {'conversation_id': 'b', 'pinned': True},
        ], strict=True), 2)

    async def test_background_failure_survives_successful_im_receipt(self):
        await self.st.start()
        with patch.object(store, 'BATCH_SIZE', 1):
            await self.st.submit('INSERT INTO missing VALUES(__PH__)', (0,))
            # 先等待阈值触发的后台批次结束，不能只看 flush 当下的缓冲区。
            async def wait_for_failure():
                while not self.st.stats['errors']:
                    await asyncio.sleep(0.001)
            await asyncio.wait_for(wait_for_failure(), 2)
        self.assertEqual(await self.st.write_im_messages(
            'test', [{'server_message_id': 'ok'}], strict=True), 1)
        self.assertFalse(await self.st.flush())
        self.assertTrue(await self.st.flush())

    async def test_concurrent_identical_sql_receipts_stay_separate(self):
        await self.st.start()
        ok = [{'server_message_id': 'a'}]
        bad = [{'server_message_id': 'b'}, {'server_message_id': 'c', 'content': []}]
        self.assertEqual(await asyncio.gather(
            self.st.write_im_messages('ok', ok, strict=True),
            self.st.write_im_messages('bad', bad),
            self.st.write_im_messages('other', ok, strict=True),
        ), [1, 0, 1])
        self.assertEqual(self.st.query('SELECT account_id FROM im_messages ORDER BY account_id'),
                         [{'account_id': 'ok'}, {'account_id': 'other'}])
        self.assertEqual(await asyncio.gather(self.st.flush(), self.st.flush()), [False, False])
        self.assertTrue(await self.st.flush())

    async def test_partial_batches_and_ignored_rows(self):
        await self.st.start()
        rows = [{'server_message_id': str(i)} for i in range(5)]
        rows[2]['content'] = []  # 合成不可绑定参数，回滚所在的整个分块
        with patch.object(store, 'BATCH_SIZE', 2):
            self.assertEqual(await self.st.write_im_messages('test', rows), 3)
            with self.assertRaises(StoreWriteError):
                await self.st.write_im_messages('test', rows, strict=True)
        self.assertFalse(await self.st.flush())
        self.st._conn.execute('CREATE TRIGGER skip BEFORE INSERT ON im_messages '
                              'BEGIN SELECT RAISE(IGNORE); END')
        self.assertEqual(await self.st.write_im_messages('test', rows[:1]), 0)
        with self.assertRaises(StoreWriteError):
            await self.st.write_im_messages('test', rows[:1], strict=True)

    async def test_timeout_does_not_hold_producer_lock_or_consume_failure(self):
        await self.st.start()
        started = asyncio.Event()
        release = threading.Event()
        loop = asyncio.get_running_loop()
        write = self.st._write_chunks

        def delayed(chunks):
            loop.call_soon_threadsafe(started.set)
            release.wait(3)
            return write(chunks)

        with patch.object(self.st, '_write_chunks', delayed):
            task = asyncio.create_task(self.st.write_im_messages(
                'test', [{'server_message_id': 'late', 'content': []}], timeout=0.1))
            try:
                await asyncio.wait_for(started.wait(), 1)
                await asyncio.wait_for(self.st.log_event('test', {}), 0.5)
                self.assertFalse(await self.st.flush(timeout=0.01))
                with self.assertRaises(asyncio.TimeoutError):
                    await task
            finally:
                release.set()
        self.assertFalse(await self.st.flush())
        self.assertTrue(await self.st.flush())
        self.assertEqual(len(self.st.query('SELECT 1 FROM event_log')), 1)
        self.assertEqual(await self.st.write_im_messages('test', [{'server_message_id': 'ok'}]), 1)

    async def test_route_rejects_failed_or_unconfirmed_writes(self):
        from console.routes.im import HTTPException, _persist_im

        bad = [{'server_message_id': 'synthetic', 'content': []}]
        with self.assertRaises(HTTPException) as failure:
            await _persist_im(self.st.write_im_messages('test', bad, strict=True))
        self.assertEqual(failure.exception.status_code, 503)
        self.assertNotIn('synthetic', failure.exception.detail)
        with self.assertRaises(HTTPException) as timeout:
            await _persist_im(self.st.write_im_messages('test', bad, timeout=0, strict=True))
        self.assertEqual(timeout.exception.status_code, 503)
        self.assertIn('未知', timeout.exception.detail)

    async def test_close_drains_then_refuses_barriers(self):
        await self.st.log_event('test', {})
        await self.st.close()
        self.assertFalse(await self.st.flush())
        with self.assertRaises(RuntimeError):
            await self.st.write_im_messages('test', [{'server_message_id': 'a'}])
        with closing(sqlite3.connect(self.st.path)) as conn:
            self.assertEqual(conn.execute('SELECT COUNT(*) FROM event_log').fetchone()[0], 1)
