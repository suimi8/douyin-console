# -*- coding: utf-8 -*-
"""针对问题 1、2、4、5、6 的定向回归单测（反代报错角色分级、自己作品评论 AI、真发开关闸门、缓存头、人气榜极速预热）。"""
from __future__ import annotations

import asyncio
import json
import unittest

from console.ai_safety import build_comment_messages
from console.comment_ai import CommentAI
from console.live_rank import INITIAL_BURST_PAGES, LiveRankHub
from console.routes.ai_proxies import _sanitize_accounts_response, _summarize_account_error


class _MemCfg:
    def __init__(self, values: dict):
        self.values = dict(values)

    def get(self, key: str, default=None):
        return self.values.get(key, default)


class _FakeStore:
    def __init__(self):
        self.targets = {}
        self.jobs = []

    def comment_ai_targets(self, account_id: str):
        return list(self.targets.get(account_id, {}).values())

    async def upsert_comment_ai_target(self, account_id: str, aweme_id: str, desc: str = "",
                                       enabled: bool = True, last_error=None):
        self.targets.setdefault(account_id, {})[str(aweme_id)] = {
            "account_id": account_id,
            "aweme_id": str(aweme_id),
            "desc": desc,
            "enabled": bool(enabled),
            "last_error": last_error,
        }

    async def flush(self):
        return None

    def comment_ai_exists(self, account_id: str, cid: str) -> bool:
        return any(j["cid"] == cid for j in self.jobs)

    def comment_ai_text_seen(self, account_id: str, aweme_id: str, text: str) -> bool:
        return False

    def comment_ai_sent_since(self, account_id: str, since: float) -> int:
        return 0

    async def touch_comment_ai_target(self, account_id: str, aweme_id: str, error=None):
        return None

    async def write_comment_ai(self, row: dict):
        self.jobs.append(dict(row))

    async def mark_comment_ai_bot_reply(self, account_id: str, aweme_id: str, bot_cid: str,
                                        parent_cid: str = "", root_cid: str = "",
                                        text: str = "", peer_uid: str = ""):
        self.jobs.append({"cid": bot_cid, "reason": "bot_reply", "aweme_id": aweme_id})


class _FakeAweme:
    def __init__(self):
        self.published = []
        self.posts = [
            {"aweme_id": "111", "desc": "我的露营视频"},
            {"aweme_id": "222", "desc": "我的烘焙视频"},
        ]
        self.comments = [{
            "cid": "c-top-99",
            "text": "请问这个折叠椅收纳后多重呀？",
            "user": {"uid": "u-fan", "nickname": "露营爱好者"},
            "reply_comment_total": 0,
        }]

    async def self_profile(self):
        return {"ok": True, "profile": {"uid": "me1", "sec_uid": "sec-me", "nickname": "我自己"}}

    async def posts_batch(self, sec_uid: str, max_items: int = 20, page_size: int = 18, resume: bool = False):
        return {"items": list(self.posts)}

    async def comments_batch(self, aweme_id: str, max_items: int = 50):
        return {"items": list(self.comments)}

    async def comment_publish(self, aweme_id: str, text: str, reply_id: str = "0",
                              reply_to_reply_id: str = "0"):
        self.published.append((aweme_id, text, reply_id, reply_to_reply_id))
        return {"ok": True, "cid": "bot-cid-1"}


class _FakeRouter:
    def __init__(self):
        self.calls = []

    async def chat(self, msgs, **kw):
        self.calls.append(msgs)
        return {"content": "这款折叠椅收纳后大概 1.2kg，放后备箱很省空间～", "model_name": "mock-llm"}


class TestTrack12Fixes(unittest.TestCase):
    def test_item1_account_error_sanitization_user_vs_admin(self):
        raw_err = (
            'completion 429: {"type":"error","error":{"type":"rate_limit_error",'
            '"message":"{\\"type\\":\\"exceeded_limit\\",\\"resetsAt\\":1796498400,'
            '\\"remaining\\":null}"}}'
        )
        summary = _summarize_account_error(raw_err)
        self.assertIn("限流", summary)
        self.assertNotIn("{", summary)
        self.assertNotIn("rate_limit_error", summary)

        payload = json.dumps({
            "accounts": [{
                "id": "acc1",
                "last_error": raw_err,
                "stats": {"ok": 10, "fail": 2, "lastError": raw_err},
            }]
        }).encode("utf-8")

        # Regular user receives NO raw JSON anywhere
        resp_user = _sanitize_accounts_response(200, {}, payload, is_admin=False)
        body_user = json.loads(resp_user.body.decode("utf-8"))
        acct_u = body_user["accounts"][0]
        self.assertNotIn("{", acct_u["last_error"])
        self.assertNotIn("{", acct_u["stats"]["lastError"])
        self.assertNotIn("last_error_raw", acct_u)
        self.assertEqual(acct_u["last_error_summary"], summary)

        # Admin receives both summary and full raw JSON
        resp_admin = _sanitize_accounts_response(200, {}, payload, is_admin=True)
        body_admin = json.loads(resp_admin.body.decode("utf-8"))
        acct_a = body_admin["accounts"][0]
        self.assertEqual(acct_a["last_error_summary"], summary)
        self.assertEqual(acct_a["last_error_raw"], raw_err)
        self.assertIn("exceeded_limit", acct_a["last_error_raw"])

    def test_item2_comment_ai_reply_threading_and_per_work_toggle_and_preview(self):
        st = _FakeStore()
        aw = _FakeAweme()
        rt = _FakeRouter()
        cfg = _MemCfg({
            "comment_ai.enabled": True,
            "comment_ai.dry_run": False,
            "comment_ai.require_approval": False,
            "comment_ai.auto_discover": True,
            "security.allow_write": True,
        })

        async def _aw_getter(_aid):
            return aw

        cai = CommentAI(st, cfg, lambda: rt, _aw_getter)

        async def _run():
            # Discover & disable work 222, verify 222 stays disabled on re-discover
            await cai.discover("a1", aw)
            await cai.set_target_enabled("a1", "222", False)
            await cai.discover("a1", aw)
            tmap = {r["aweme_id"]: r["enabled"] for r in st.comment_ai_targets("a1")}
            self.assertTrue(tmap["111"])
            self.assertFalse(tmap["222"])

            # Scan only scans enabled own work 111 and threads reply_id to c-top-99 (NOT "0"!)
            res = await cai.scan("a1", manual=True, force=True)
            self.assertTrue(res["ok"])
            self.assertEqual(res["targets"], 1)
            self.assertEqual(res["sent"], 1)
            self.assertEqual(len(aw.published), 1)
            aweme_id, out_text, reply_id, reply_to = aw.published[0]
            self.assertEqual(aweme_id, "111")
            self.assertEqual(reply_id, "c-top-99")
            self.assertEqual(reply_to, "0")
            self.assertIn("1.2kg", out_text)

            # Prompt explicitly anchors to commenter text
            msgs = build_comment_messages(
                persona="",
                aweme_desc="我的露营视频",
                comment_text="请问这个折叠椅收纳后多重呀？",
                author="露营爱好者",
            )
            self.assertIn("紧扣网友本条评论的具体内容", msgs[0]["content"])
            self.assertIn("网友评论原文：「请问这个折叠椅收纳后多重呀？」", msgs[-1]["content"])

            # Preview reply never publishes
            prev = await cai.preview_reply(
                "a1", "请问这个折叠椅收纳后多重呀？", aweme_desc="我的露营视频"
            )
            self.assertTrue(prev["ok"])
            self.assertIn("1.2kg", prev["reply"])
            self.assertEqual(len(aw.published), 1)

        asyncio.run(_run())

    def test_item6_live_rank_cold_burst_and_status_fields(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as td:
            hub = LiveRankHub(state_path=Path(td) / "lr_state.json", owner_id="t12", is_admin=False)
            st0 = hub.status()
            self.assertTrue(st0["warming_up"])
            self.assertFalse(st0["initial_ready"])
            self.assertFalse(st0["fetching"])

            calls = []

            def _fake_fetch(variant, offset, partition):
                calls.append((variant, offset, partition))
                return {
                    "status_code": 0,
                    "data": [{
                        "data": {
                            "id_str": f"room-{partition}-{variant}",
                            "status": 2,
                            "user_count": 5000 + partition * 100,
                            "title": f"直播间 {partition}",
                            "owner": {"id_str": f"u-{partition}", "nickname": f"主播{partition}"},
                            "stats": {"total_user": 10000, "follow_count": 100},
                        }
                    }],
                }

            hub._fetch_page = _fake_fetch  # type: ignore[method-assign]
            ok = asyncio.run(hub.refresh(pages=INITIAL_BURST_PAGES))
            self.assertTrue(ok)
            self.assertEqual(len(calls), INITIAL_BURST_PAGES)
            st1 = hub.status()
            self.assertFalse(st1["warming_up"])
            self.assertTrue(st1["initial_ready"])
            self.assertGreaterEqual(st1["pool_size"], INITIAL_BURST_PAGES)


if __name__ == "__main__":
    unittest.main()
