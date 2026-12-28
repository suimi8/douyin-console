# -*- coding: utf-8 -*-
"""运维/个人/创作三面板 13 项修复的后端回归单元测试。"""
from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path

from console.capability_probe import collect_live_capability, probe_abogus_live
from console.im_send import SendGate
from console.settings import Settings
from console.store import Store


class TestPanelFixesBackend(unittest.TestCase):
    def test_settings_set_errors_always_include_path(self):
        async def _run():
            with tempfile.TemporaryDirectory() as td:
                st = Store(Path(td) / "test.db")
                await st.start()
                try:
                    sg = Settings(st).load()

                    # Dangerous target without confirm -> must include "path"
                    r1 = await sg.set("im.auto_reply_enabled", True, by="api")
                    self.assertFalse(r1["ok"])
                    self.assertEqual(r1.get("path"), "im.auto_reply_enabled")
                    self.assertIn("危险方向", r1.get("error", ""))

                    # Invalid bounds -> must include "path"
                    r2 = await sg.set("im.rate_limit_per_min", 999999, by="api")
                    self.assertFalse(r2["ok"])
                    self.assertEqual(r2.get("path"), "im.rate_limit_per_min")

                    # Invalid enum -> must include "path"
                    r3 = await sg.set("im.mode", "invalid_mode", by="api")
                    self.assertFalse(r3["ok"])
                    self.assertEqual(r3.get("path"), "im.mode")

                    # Confirmed dangerous target -> succeeds with path
                    r4 = await sg.set("im.auto_reply_enabled", True, by="confirmed")
                    self.assertTrue(r4["ok"])
                    self.assertEqual(r4.get("path"), "im.auto_reply_enabled")
                finally:
                    await st.close()

        asyncio.run(_run())

    def test_send_gate_includes_allow_protocol_send(self):
        cfg = {
            "security.allow_write": True,
            "security.allow_order": False,
            "im.kill_switch": False,
            "im.mode": "auto_full",
            "im.allow_protocol_send": False,
            "im.require_human_confirm": False,
        }
        g = SendGate(lambda k, d=None: cfg.get(k, d))
        st = g.check(dry_run=True, confirm=False)
        self.assertIn("im.allow_protocol_send", st)
        self.assertFalse(st["im.allow_protocol_send"])

        cfg["im.allow_protocol_send"] = True
        st2 = g.check(dry_run=True, confirm=False)
        self.assertTrue(st2["im.allow_protocol_send"])

    def test_live_capability_probe_reports_real_bdms_version_and_gates(self):
        from pathlib import Path

        sig = probe_abogus_live()
        self.assertEqual(sig["bdms_version"], "1.0.1.20")
        has_sdk = (Path(__file__).resolve().parent.parent / "out" / "sdksrc" / "1_0_0_53_webmssdk.es5.js").is_file()
        if has_sdk:
            self.assertTrue(sig["web_sign_ok"])
            self.assertTrue(sig["xbogus_ok"])
            self.assertTrue(sig["desktop_abogus_ok"])

        snap = collect_live_capability(None, run_sign_probe=False)
        self.assertTrue(snap["ok"])
        self.assertGreaterEqual(len(snap["channels"]), 4)
        self.assertGreaterEqual(len(snap["capabilities"]), 6)
        self.assertIn("im_allow_protocol_send", snap["gates"])
        self.assertIn("im_blockers", snap["gates"])


if __name__ == "__main__":
    unittest.main()
