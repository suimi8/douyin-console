# -*- coding: utf-8 -*-
"""Store 可靠性回归: close 排空、flush 真实生效、关闭后拒写。"""
from __future__ import annotations

import asyncio
import os
import tempfile
import unittest

from console.store import Store


class StoreReliabilityTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "console.db")

    async def asyncTearDown(self) -> None:
        self.tmp.cleanup()

    async def test_close_drains_queued_writes(self) -> None:
        st = Store(self.path)
        await st.start()
        for i in range(25):
            await st.log_event("test.event", {"i": i})
        await st.close()

        st2 = Store(self.path)
        await st2.start()
        try:
            row = st2.query_one(
                "SELECT COUNT(*) AS c FROM event_log WHERE topic='test.event'")
            self.assertEqual(int(row["c"]), 25)
        finally:
            await st2.close()

    async def test_flush_waits_for_commit(self) -> None:
        st = Store(self.path)
        await st.start()
        try:
            await st.log_event("test.flush", {"ok": True})
            await st.flush()
            row = st.query_one(
                "SELECT COUNT(*) AS c FROM event_log WHERE topic='test.flush'")
            self.assertEqual(int(row["c"]), 1)
        finally:
            await st.close()

    async def test_submit_after_close_is_rejected(self) -> None:
        st = Store(self.path)
        await st.start()
        await st.close()
        with self.assertRaises(RuntimeError):
            await st.submit(
                "INSERT INTO event_log(ts,topic,payload,source) VALUES(__PH__)",
                (0.0, "test.after_close", "{}", "test"))

    async def test_writer_keeps_running_after_idle(self) -> None:
        st = Store(self.path)
        await st.start()
        try:
            await st.log_event("test.idle.one", {})
            await asyncio.sleep(1.2)
            self.assertFalse(st._writer.done(), "writer died after idle")
            await st.log_event("test.idle.two", {})
            await asyncio.sleep(1.2)
            row = st.query_one(
                "SELECT COUNT(*) AS c FROM event_log "
                "WHERE topic LIKE 'test.idle.%'")
            self.assertEqual(int(row["c"]), 2)
        finally:
            await st.close()


if __name__ == "__main__":
    unittest.main()
