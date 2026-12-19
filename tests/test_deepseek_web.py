# -*- coding: utf-8 -*-
"""DeepSeek 网页端适配层离线测试（不触网）。"""
import os
import tempfile
import unittest

from console.deepseek_web import sessions as dss
from console.deepseek_web.adapter import (DeepSeekWebAdapter, _classify_exc,
                                          _flatten, map_model_type)
from console.deepseek_web.client import DeepSeekError
from console.deepseek_web.pow import get_solver
from console.deepseek_web.sse import (extract_text_and_reasoning,
                                      extract_total_tokens)
from console.store import Store

SAMPLE = os.path.join(os.path.dirname(__file__), "data", "ds_sse_sample.txt")


class PowTest(unittest.TestCase):
    def test_har_cases(self):
        s = get_solver()
        self.assertEqual(s.solve(
            "13551ed92357015e21f803489dcea0f807d9e67f16b577499f5eb40ca5a0a79d",
            "ebf0613a4819141dfbe8", 1786820226224), 58998)
        self.assertEqual(s.solve(
            "394fc96f037046b415e79220ad3f306da6bc65bc9c17adf4db63faf897fb4901",
            "6db88bca145d9d40b5b7", 1786820279429), 6029)


class SSETest(unittest.TestCase):
    def test_extract(self):
        with open(SAMPLE, "r", encoding="utf-8") as f:
            text = f.read()
        content, reasoning = extract_text_and_reasoning(text)
        self.assertEqual(len(content), 724)
        self.assertEqual(len(reasoning), 177)
        self.assertEqual(extract_total_tokens(text), 1120)


class MappingTest(unittest.TestCase):
    def test_model(self):
        self.assertEqual(map_model_type("deepseek-chat"), "default")
        self.assertEqual(map_model_type("deepseek-reasoner"), "expert")
        self.assertEqual(map_model_type("vision"), "vision")
        self.assertEqual(map_model_type("custom"), "custom")

    def test_classify(self):
        self.assertEqual(_classify_exc(DeepSeekError("x", 429, "", "rate_limited"))[0],
                         "rate_limit")
        self.assertEqual(_classify_exc(DeepSeekError("x", 401, "", "invalid_token"))[0],
                         "auth")
        self.assertEqual(_classify_exc(DeepSeekError("x", 403, "", "banned"))[0],
                         "auth")
        self.assertEqual(_classify_exc(DeepSeekError("x", 500, "", "other"))[0],
                         "server")

    def test_flatten(self):
        s = _flatten([{"role": "system", "content": "S"},
                      {"role": "user", "content": "U"},
                      {"role": "assistant", "content": "A"},
                      {"role": "user", "content": "U2"}])
        self.assertIn("【系统设定】", s)
        self.assertIn("【助手】", s)
        self.assertTrue(s.endswith("U2"))


class SessionTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        path = os.path.join(tempfile.mkdtemp(prefix="dy-ds-test-"), "c.db")
        self.st = Store(path)
        await self.st.start()
        dss.ensure_schema(self.st)

    async def asyncTearDown(self):
        await self.st.close()

    async def test_save_get_delete(self):
        await dss.save(self.st, "p1", "u1", "c1", "sess-1", 12, 1,
                       "sig", "sys", title="t", model="default")
        row = dss.get(self.st, "p1", "u1")
        self.assertEqual(row["chat_session_id"], "sess-1")
        self.assertEqual(row["sent_user_count"], 1)
        self.assertEqual(dss.stats(self.st, "p1")["sessions"], 1)
        await dss.delete(self.st, "p1", "u1")
        self.assertIsNone(dss.get(self.st, "p1", "u1"))

    async def test_prune(self):
        for i in range(5):
            await dss.save(self.st, "p1", "u%d" % i, "c", "s%d" % i, 1, 1,
                           "sig", "sys")
        removed = await dss.prune(self.st, max_rows=2, ttl_days=0)
        self.assertEqual(len(removed), 3)
        self.assertEqual(dss.stats(self.st, "p1")["sessions"], 2)

    def test_can_reuse(self):
        row = {"chat_session_id": "s", "credential_id": "c",
               "system_sig": "sys", "sent_user_count": 2,
               "history_sig": "prev"}
        self.assertTrue(DeepSeekWebAdapter._can_reuse(
            row, "c", "sys", "prev", 3))
        self.assertFalse(DeepSeekWebAdapter._can_reuse(
            row, "c2", "sys", "prev", 3))
        self.assertFalse(DeepSeekWebAdapter._can_reuse(
            row, "c", "sys2", "prev", 3))
        self.assertFalse(DeepSeekWebAdapter._can_reuse(
            row, "c", "sys", "other", 3))


if __name__ == "__main__":
    unittest.main()
