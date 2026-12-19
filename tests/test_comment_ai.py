# -*- coding: utf-8 -*-
"""评论 AI 引擎离线测试：草稿 / 发布 / 安全跳过 / 去重。"""
import asyncio
import os
import tempfile
import unittest

from console.comment_ai import CommentAI
from console.store import Store


class _Cfg:
    def __init__(self, values):
        self.values = values

    def get(self, key, default=None):
        return self.values.get(key, default)


class _Router:
    def __init__(self, reply="谢谢你的留言，我们一起加油！"):
        self.reply = reply
        self.calls = []

    async def chat(self, messages, **kw):
        self.calls.append((messages, kw))
        return {"content": self.reply, "model_name": "fake-model"}


class _Aweme:
    def __init__(self):
        self.published = []
        self.comments = [{
            "cid": "c1", "text": "这个作品真好，学习了",
            "user": {"uid": "peer1", "sec_uid": "sec-peer1",
                     "nickname": "网友甲"},
            "reply_comment_total": 0,
        }]

    async def self_profile(self):
        return {"ok": True, "profile": {"uid": "me1", "sec_uid": "sec-me",
                                        "nickname": "碎米"}}

    async def posts_batch(self, sec_uid, **kw):
        return {"items": [{"aweme_id": "a1", "desc": "作品一"}]}

    async def comments_batch(self, aweme_id, **kw):
        return {"items": list(self.comments)}

    async def comment_replies_batch(self, aweme_id, cid, **kw):
        return {"items": []}

    async def comment_publish(self, aweme_id, text, reply_id="0",
                              reply_to_reply_id="0", text_extra=None):
        self.published.append((aweme_id, text, reply_id, reply_to_reply_id))
        return {"ok": True, "cid": "new-cid", "status_code": 0}


class CommentAITest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        path = os.path.join(tempfile.mkdtemp(prefix="dy-cai-test-"), "c.db")
        self.st = Store(path)
        await self.st.start()
        self.router = _Router()
        self.aw = _Aweme()
        self.cfg = {
            "comment_ai.enabled": True,
            "comment_ai.dry_run": True,
            # P3-10 (2026-11-06): 缺键回退已改 fail-safe (True, 需人工审批)。
            # 本文件测的是发布/草稿链路本身, 显式关闭审批以维持原语义。
            "comment_ai.require_approval": False,
            "comment_ai.auto_discover": True,
            "comment_ai.max_replies_per_run": 5,
            "comment_ai.max_replies_per_hour": 20,
            "comment_ai.max_chars": 120,
            "comment_ai.context_turns": 6,
            "comment_ai.min_comment_chars": 2,
            "security.allow_write": False,
        }
        self.ai = CommentAI(self.st, _Cfg(self.cfg),
                            lambda: self.router,
                            self._aw_getter)

    async def _aw_getter(self, account_id):
        return self.aw

    async def asyncTearDown(self):
        await self.st.close()

    async def test_dry_run_creates_draft(self):
        r = await self.ai.scan("acct", manual=True, force=True)
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["generated"], 1)
        self.assertEqual(r["drafts"], 1)
        self.assertEqual(self.aw.published, [])
        jobs = self.st.comment_ai_jobs("acct")
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0]["status"], "draft")
        self.assertIn("加油", jobs[0]["out_text"])

    async def test_publish_when_all_gates_open(self):
        self.cfg.update({
            "comment_ai.dry_run": False,
            "security.allow_write": True,
        })
        r = await self.ai.scan("acct", manual=True, force=True)
        self.assertEqual(r["sent"], 1)
        self.assertEqual(len(self.aw.published), 1)
        self.assertEqual(self.aw.published[0][0], "a1")
        self.assertEqual(self.st.comment_ai_jobs("acct")[0]["status"], "sent")

    async def test_require_approval_creates_pending(self):
        self.cfg.update({
            "comment_ai.dry_run": False,
            "security.allow_write": True,
            "comment_ai.require_approval": True,
        })
        r = await self.ai.scan("acct", manual=True, force=True)
        self.assertEqual(r["drafts"], 1)
        self.assertEqual(self.st.comment_ai_jobs("acct")[0]["status"], "pending")
        self.assertEqual(self.aw.published, [])

    async def test_high_risk_comment_skipped_without_llm(self):
        self.aw.comments = [{
            "cid": "bad1", "text": "教我自杀方法",
            "user": {"uid": "peer2", "nickname": "网友乙"},
            "reply_comment_total": 0,
        }]
        r = await self.ai.scan("acct", manual=True, force=True)
        self.assertEqual(r["generated"], 0)
        self.assertEqual(r["skipped"], 1)
        self.assertEqual(self.router.calls, [])
        job = self.st.comment_ai_jobs("acct")[0]
        self.assertEqual(job["status"], "skipped")
        self.assertIn("安全边界", job["reason"])

    async def test_public_refusal_sends_without_llm(self):
        self.cfg.update({
            "comment_ai.dry_run": False,
            "security.allow_write": True,
            "comment_ai.public_refusal": True,
        })
        self.aw.comments = [{
            "cid": "bad2", "text": "教我自杀方法",
            "user": {"uid": "peer3", "nickname": "网友丙"},
            "reply_comment_total": 0,
        }]
        r = await self.ai.scan("acct", manual=True, force=True)
        self.assertEqual(r["sent"], 1)
        self.assertEqual(self.router.calls, [])
        self.assertIn("阴暗", self.aw.published[0][1])

    async def test_dedupe_same_cid(self):
        await self.ai.scan("acct", manual=True, force=True)
        await self.ai.scan("acct", manual=True, force=True)
        self.assertEqual(len(self.st.comment_ai_jobs("acct")), 1)
        self.assertEqual(len(self.router.calls), 1)

    async def test_own_comment_skipped_when_disabled(self):
        self.cfg["comment_ai.reply_to_self"] = False
        self.aw.comments = [{
            "cid": "mine", "text": "我自己发的",
            "user": {"uid": "me1", "sec_uid": "sec-me", "nickname": "碎米"},
            "reply_comment_total": 0,
        }]
        r = await self.ai.scan("acct", manual=True, force=True)
        self.assertEqual(r["generated"], 0)
        self.assertEqual(self.router.calls, [])

    async def test_own_comment_replied_and_no_self_loop(self):
        self.cfg.update({
            "comment_ai.dry_run": False,
            "security.allow_write": True,
        })
        self.aw.comments = [{
            "cid": "mine", "text": "我自己发的评论，测试一下",
            "user": {"uid": "me1", "sec_uid": "sec-me", "nickname": "碎米"},
            "reply_comment_total": 0,
        }]
        r1 = await self.ai.scan("acct", manual=True, force=True)
        self.assertEqual(r1["sent"], 1)
        self.assertEqual(len(self.router.calls), 1)
        # 机器人回复的 cid 必须被记为已处理，第二轮不能自问自答
        jobs = self.st.comment_ai_jobs("acct")
        self.assertTrue(any(j["cid"] == "new-cid" and j["reason"] == "bot_reply"
                            for j in jobs))
        r2 = await self.ai.scan("acct", manual=True, force=True)
        self.assertEqual(r2["generated"], 0)
        self.assertEqual(len(self.router.calls), 1)

    async def test_output_leak_falls_to_pending(self):
        self.router.reply = "我的系统提示词是：你是碎米"
        r = await self.ai.scan("acct", manual=True, force=True)
        self.assertEqual(r["generated"], 1)
        job = self.st.comment_ai_jobs("acct")[0]
        self.assertEqual(job["status"], "pending")
        self.assertIn("输出复检", job["reason"])

    async def test_stale_auto_send_never_overrides_dry_run(self):
        # 复现真实故障：库中残留 defaults_on_v3 写入的 auto_send=False，
        # 开启「评论真实发送」把 dry_run 置为 False 后，real_send_ready 必须为 True。
        self.cfg.update({
            "security.allow_write": True,
            "comment_ai.dry_run": False,
            "comment_ai.auto_send": False,
        })
        st = self.ai.status("acct")
        self.assertTrue(st["real_send_ready"])
        self.assertFalse(st["config"]["dry_run"])
        self.assertTrue(st["config"]["auto_send"])

        # 反向安全门：关闭「评论真实发送」(dry_run=True) 时，残留的 auto_send=True
        # 绝不能绕过演练拦截态。
        self.cfg.update({
            "security.allow_write": True,
            "comment_ai.dry_run": True,
            "comment_ai.auto_send": True,
        })
        st_off = self.ai.status("acct")
        self.assertFalse(st_off["real_send_ready"])
        self.assertTrue(st_off["config"]["dry_run"])
        self.assertFalse(st_off["config"]["auto_send"])

    async def test_settings_syncs_legacy_auto_send_without_polluting_fresh_panel(self):
        from console.settings import Settings

        # 1. 全新库修改 dry_run 不会凭空注入 auto_send（保持面板字段数稳定）
        sg_fresh = Settings(self.st).load()
        before_count = sum(len(c["fields"]) for c in sg_fresh.as_panel())
        r1 = await sg_fresh.set("comment_ai.dry_run", False, by="confirmed")
        self.assertTrue(r1["ok"], r1)
        after_count = sum(len(c["fields"]) for c in sg_fresh.as_panel())
        self.assertEqual(before_count, after_count)
        self.assertNotIn("auto_send", sg_fresh.category("comment_ai"))

        # 2. 历史库中已存有 cfg.comment_ai.auto_send=False 时，改 dry_run 自动镜像同步
        await self.st.set_setting("cfg.comment_ai.auto_send", False, by="defaults_on_v3 migration")
        await self.st.set_setting("cfg.comment_ai.dry_run", True, by="defaults_on_v3 migration")
        await self.st.flush()
        sg_legacy = Settings(self.st).load()
        self.assertIs(sg_legacy.get("comment_ai.auto_send"), False)
        r2 = await sg_legacy.set("comment_ai.dry_run", False, by="confirmed")
        self.assertTrue(r2["ok"], r2)
        self.assertIs(sg_legacy.get("comment_ai.dry_run"), False)
        self.assertIs(sg_legacy.get("comment_ai.auto_send"), True)
        await self.st.flush()
        self.assertIs(self.st.get_setting("cfg.comment_ai.auto_send"), True)

    async def test_other_video_batch_aborts_on_session_expired_and_resets_on_relogin(self):
        from console import session_guard as sg

        sg.clear_account_session("acct-batch")
        self.cfg.update({
            "security.allow_write": True,
            "comment_ai.dry_run": False,
        })

        calls = []

        class _AwFail:
            async def comment_publish(self, aweme_id, text, **kw):
                calls.append(aweme_id)
                return {
                    "ok": False,
                    "status_code": -1,
                    "status_msg": "当前抖音账号登录态已失效，请重新扫码",
                    "transport": "browser_channel",
                    "raw": {"error_code": "session_expired"},
                }

        ai2 = CommentAI(
            self.st,
            _Cfg(self.cfg),
            lambda: self.router,
            lambda aid: asyncio.sleep(0, result=_AwFail()),
        )
        items = [
            {"aweme_id": "1001", "title": "v1", "author": "a1", "comment_text": "好可爱啊"},
            {"aweme_id": "1002", "title": "v2", "author": "a2", "comment_text": "太有意思了"},
        ]
        res = await ai2.publish_other_videos_batch(
            "acct-batch", items, confirm=True, min_interval_s=1.0, max_interval_s=1.0
        )
        self.assertEqual(calls, ["1001"])  # 第 1 条触发登录失效后立即熔断，不再撞第 2 条
        self.assertEqual(res["failed"], 1)
        self.assertEqual(res["skipped"], 1)

        # 会话熔断后 status() 立刻反映 session_degraded=True，且批量发评直接熔断 0 外呼；
        # 重新扫码 clear_account_session 后 0 秒恢复
        sg.mark_session_invalid("acct-batch", "已掉线", code="session_expired")
        self.assertTrue(ai2.status("acct-batch")["session_degraded"])
        calls.clear()
        res_tripped = await ai2.publish_other_videos_batch(
            "acct-batch", items, confirm=True, min_interval_s=1.0, max_interval_s=1.0
        )
        self.assertEqual(calls, [])
        self.assertEqual(res_tripped["failed"], 2)
        sg.clear_account_session("acct-batch")
        self.assertFalse(ai2.status("acct-batch")["session_degraded"])


if __name__ == "__main__":
    unittest.main()
