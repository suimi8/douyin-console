import os
import tempfile
import time
import unittest

from console.im_reply import AutoReplier
from console.store import Store


class _Cfg:
    def __init__(self, values):
        self.values = values

    def get(self, key, default=None):
        return self.values.get(key, default)


class AutoReplyGuardTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        path = os.path.join(tempfile.mkdtemp(prefix="dy-ar-test-"), "c.db")
        self.st = Store(path)
        await self.st.start()
        self.ar = AutoReplier(self.st, _Cfg({
            "im.auto_reply_enabled": True,
            "im.kill_switch": False,
            "im.auto_reply_whitelist": "",
            "im.auto_reply_max_per_hour": 20,
            "im.auto_reply_peer_cooldown_s": 60,
            "im.auto_reply_max_chars": 200,
        }))

    async def asyncTearDown(self):
        await self.st.close()

    async def test_cooldown_survives_process_restart(self):
        now = time.time()
        await self.st.write_auto_reply({
            "account_id": "a", "peer_uid": "p", "status": "sent",
            "created_at": now, "sent_at": now,
        })
        await self.st.flush()
        self.assertFalse(self.ar._allowed("a", "p", self.ar.cfg()) is None)
        self.assertEqual(self.ar._allowed("a", "p", self.ar.cfg()),
                         "同一会话冷却中")

    async def test_hourly_limit_counts_persisted_rows(self):
        now = time.time()
        for i in range(20):
            await self.st.write_auto_reply({
                "account_id": "a", "peer_uid": "u%d" % i, "status": "sent",
                "created_at": now, "sent_at": now,
            })
        await self.st.flush()
        self.assertEqual(self.ar._allowed("a", "new-peer", self.ar.cfg()),
                         "每小时自动回复上限")


if __name__ == "__main__":
    unittest.main()
