# -*- coding: utf-8 -*-
"""高意向线索雷达 (/api/leads/*) 与 AI 外呼机器人 (/api/outbound/*) 离线回归测试。"""
from __future__ import annotations

import asyncio
import datetime
import io
import json
import os
import shutil
import tempfile
import time
import types
import unittest
from unittest import mock

import httpx
import openpyxl
from fastapi import FastAPI
from fastapi.testclient import TestClient

import console.api as apimod
import console.im_reply as im_reply_mod
import console.lead_radar as lr_mod
import console.outbound_bot as ob_mod
from console.accounts import Account
from console.auth import _verify_zero_trust_access
from console.im_reply import AutoReplier
from console.lead_radar import (
    LEAD_PRESETS,
    LeadRadarService,
    _matches_ip_filter,
    build_dm_opener,
    classify_comment_intent,
    extract_aweme_ids,
    score_comment,
    score_video_comment,
    score_video_relevance,
)
from console.outbound_bot import (
    OUTBOUND_PRESETS,
    SAMPLE_DRIVERS_CSV,
    WEBHOOK_SPEC,
    OutboundBotService,
    VoiceDialogEngine,
    detect_driver_intent,
    mask_phone,
    normalize_phone,
    validate_gateway_url,
)
from console.events import EventBus
from console.plugin_host import PluginManager
from console.plugin_manifest import validate_manifest
from console.routes.lead import router as lead_router
from console.routes.outbound import router as outbound_router
from console.settings import Settings
from console.store import Store


class _MemCfg:
    def __init__(self, values=None):
        self.values = dict(values or {})

    def get(self, key, default=None):
        return self.values.get(key, default)


class _FakeRouter:
    def __init__(self, reply=None, fail=False):
        self.reply = reply
        self.fail = fail
        self.calls = []
        self.reg = types.SimpleNamespace(resolve_chain=lambda _kind="chat": ["mock-model"])

    async def chat(self, messages, **kw):
        self.calls.append((messages, kw))
        if self.fail:
            raise RuntimeError("mock llm offline")
        if callable(self.reply):
            txt = self.reply(len(self.calls), messages)
        else:
            txt = (
                self.reply
                or f"你好师傅，第{len(self.calls)}条同城经验供参考，详细车源政策可以点我主页私信聊聊。"
            )
        return {"content": txt, "model_name": "mock-llm-v1"}


class _FakeAweme:
    def __init__(self, verify_check=False, fail_search=False, fail_publish=False):
        self.verify_check = verify_check
        self.fail_search = fail_search
        self.fail_publish = fail_publish
        self.acct = types.SimpleNamespace(account_id="acc-1", sign_material={"uid": "me-uid"})
        self.search_calls = []
        self.comment_calls = []
        self.published = []

    async def search_batch(self, keyword, n=12, rounds=1):
        self.search_calls.append((keyword, n, rounds))
        if self.fail_search:
            raise RuntimeError("search timeout")
        if self.verify_check:
            return {"keyword": keyword, "items": [], "nil_info": "verify_check", "status_code": 0}
        return {
            "keyword": keyword,
            "items": [
                {
                    "aweme_id": "7321456789012345678",
                    "desc": f"{keyword}行情实测",
                    "author": {"nickname": "老司机"},
                }
            ],
            "status_code": 0,
            "nil_info": None,
        }

    async def comments_batch(self, aweme_id, max_items=25):
        self.comment_calls.append((aweme_id, max_items))
        return {
            "items": [
                {
                    "cid": f"c_{aweme_id}_1",
                    "text": "北京跑滴滴租车跑月租多少钱？靠谱吗？",
                    "user": {"uid": "driver_1", "sec_uid": "sec_1", "nickname": "张师傅"},
                    "reply_comment": [
                        {
                            "cid": f"c_{aweme_id}_1_r1",
                            "text": "同问怎么退押金？双证怎么考",
                            "user": {"uid": "driver_2", "sec_uid": "sec_2", "nickname": "李师傅"},
                        }
                    ],
                },
                {
                    "cid": f"c_{aweme_id}_bad",
                    "text": "骗子中介勿扰，网约车都是坑",
                    "user": {"uid": "driver_bad", "nickname": "喷子"},
                },
                {
                    "cid": f"c_{aweme_id}_self",
                    "text": "网约车车队直招",
                    "user": {"uid": "me-uid", "nickname": "我自己"},
                },
            ]
        }

    async def comment_publish(self, aweme_id, text, reply_id="0", reply_to_reply_id="0"):
        self.published.append((aweme_id, text, reply_id, reply_to_reply_id))
        if self.fail_publish:
            return {"ok": False, "status_code": 8, "status_msg": "风控拦截"}
        return {"ok": True, "cid": f"pub_{len(self.published)}", "status_code": 0}


class _RichFakeAweme(_FakeAweme):
    """可编程离线 Aweme 假客户端：支持多关键词结果、作品详情、带归属地评论与耗时钩子。"""

    def __init__(
        self,
        *,
        search_map=None,
        detail_map=None,
        comments_map=None,
        on_comments=None,
        **kw,
    ):
        super().__init__(**kw)
        self.search_map = dict(search_map or {})
        self.detail_map = dict(detail_map or {})
        self.comments_map = dict(comments_map or {})
        self.on_comments = on_comments
        self.detail_calls = []

    async def search_batch(self, keyword, n=12, rounds=1):
        if keyword in self.search_map and not self.fail_search:
            self.search_calls.append((keyword, n, rounds))
            val = self.search_map[keyword]
            if isinstance(val, Exception):
                raise val
            return val
        return await super().search_batch(keyword, n=n, rounds=rounds)

    async def aweme_detail(self, aweme_id):
        self.detail_calls.append(aweme_id)
        if aweme_id in self.detail_map:
            val = self.detail_map[aweme_id]
            if isinstance(val, Exception):
                raise val
            return val
        return {"ok": False, "error": "not_found"}

    async def comments_batch(self, aweme_id, max_items=25):
        if aweme_id in self.comments_map:
            self.comment_calls.append((aweme_id, max_items))
            if callable(self.on_comments):
                self.on_comments(aweme_id)
            val = self.comments_map[aweme_id]
            if isinstance(val, Exception):
                raise val
            return val
        if callable(self.on_comments):
            self.on_comments(aweme_id)
        return await super().comments_batch(aweme_id, max_items=max_items)


class _PagedFakeAweme(_RichFakeAweme):
    """支持多页游标搜索 (search_page) 与深度评论翻页 (comments_batch start_cursor) 的离线假客户端。"""

    def __init__(self, *, search_pages=None, comment_pages=None, **kw):
        super().__init__(**kw)
        self.search_pages = dict(search_pages or {})
        self.comment_pages = dict(comment_pages or {})
        self.page_calls = []
        self.comment_cursor_calls = []

    async def search_page(self, keyword, offset=0, count=12):
        self.page_calls.append((keyword, int(offset), int(count)))
        key = (keyword, int(offset))
        if key in self.search_pages:
            val = self.search_pages[key]
            if isinstance(val, Exception):
                raise val
            return val
        return {
            "keyword": keyword,
            "items": [],
            "has_more": False,
            "next_offset": int(offset),
            "status_code": 0,
            "nil_info": None,
        }

    async def comments_batch(self, aweme_id, max_items=25, start_cursor=0):
        self.comment_cursor_calls.append((aweme_id, int(max_items), int(start_cursor)))
        key = (aweme_id, int(start_cursor))
        if key in self.comment_pages:
            self.comment_calls.append((aweme_id, max_items))
            if callable(self.on_comments):
                self.on_comments(aweme_id)
            val = self.comment_pages[key]
            if isinstance(val, Exception):
                raise val
            return val
        return await super().comments_batch(aweme_id, max_items=max_items)


# ====================================================================== 1. Lead Radar Tests
class LeadRadarUnitTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.mkdtemp(prefix="lead-unit-")
        self.store = Store(os.path.join(self.tmp, "lead.db"))
        await self.store.start()
        self.cfg = _MemCfg({"security.allow_write": False})
        self.router = _FakeRouter()
        self.aw = _FakeAweme()

        async def _aw_getter(_aid=None):
            return self.aw

        self.svc = LeadRadarService(self.store, self.cfg, lambda: self.router, _aw_getter)

    async def asyncTearDown(self):
        await self.store.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_presets_scoring_and_id_extraction(self):
        self.assertIn("ride_hailing", LEAD_PRESETS)
        self.assertIn("general", LEAD_PRESETS)
        rh = LEAD_PRESETS["ride_hailing"]
        self.assertGreaterEqual(len(rh["keywords"]), 35)
        for kw in ("网约车", "跑滴滴", "租车跑", "高德打车", "运力公司", "合规车", "双证", "退押金"):
            self.assertIn(kw, rh["keywords"])

        kws, score, _ = score_comment(
            "想跑网约车，月租多少钱？靠谱吗？",
            rh["keywords"],
            rh["exclude_keywords"],
        )
        self.assertIn("网约车", kws)
        self.assertIn("月租", kws)
        self.assertGreaterEqual(score, 70)

        kws2, score2, _ = score_comment("骗子中介勿扰，跑滴滴", rh["keywords"], rh["exclude_keywords"])
        self.assertEqual(kws2, [])
        self.assertEqual(score2, 0)

        with mock.patch.object(
            lr_mod,
            "resolve_short_url",
            return_value=("https://www.douyin.com/video/7399999999999999999?modal_id=1", ""),
        ):
            ids = extract_aweme_ids([
                "7321456789012345678",
                "https://www.douyin.com/video/7311111111111111111",
                "7.12 复制打开抖音 https://v.douyin.com/iRNBxyz/",
                "7321456789012345678",
            ])
        self.assertEqual(
            ids,
            ["7321456789012345678", "7311111111111111111", "7399999999999999999"],
        )

    def test_campaign_crud_owner_isolation_and_risk_boundary(self):
        c1 = self.svc.create_campaign("u1", {"name": "北京车队", "account_id": "acc-1", "city": "北京"})
        c2 = self.svc.create_campaign("u2", {"name": "上海车队", "account_id": "acc-2", "city": "上海"})
        self.assertEqual(len(self.svc.list_campaigns("u1", False)), 1)
        self.assertEqual(len(self.svc.list_campaigns("u2", False)), 1)
        self.assertEqual(len(self.svc.list_campaigns("admin", True)), 2)

        with self.assertRaises(PermissionError):
            self.svc.get_campaign(c2["id"], "u1", False)
        with self.assertRaises(PermissionError):
            self.svc.update_campaign(c2["id"], "u1", False, {"name": "hack"})
        with self.assertRaises(PermissionError):
            self.svc.delete_campaign(c2["id"], "u1", False)

        upd = self.svc.update_campaign(c1["id"], "u1", False, {"max_per_hour": 6, "dry_run": False})
        self.assertEqual(upd["max_per_hour"], 6)
        self.assertFalse(upd["dry_run"])

        risk = self.svc.risk_assessment("acc-1", upd)
        self.assertTrue(risk["comment_publish_ready"])
        self.assertFalse(risk["comment_digg_supported"])
        self.assertIn("status_code=8", risk["comment_digg_explanation"])
        self.assertEqual(risk["remaining_safe_budget"]["hourly"], 6)
        self.assertFalse(risk["safety_gates"]["security_allow_write"])

        self.assertTrue(self.svc.delete_campaign(c1["id"], "u1", False))
        self.assertIsNone(self.svc.get_campaign(c1["id"], "u1", False))

    async def test_scan_drafts_publish_pacing_and_fallback(self):
        await self.store.write_danmaku([
            {
                "account_id": "acc-1",
                "room_id": "room-9",
                "msg_id": "m-dmk-1",
                "ts": time.time(),
                "user_id": "u-dmk-1",
                "nickname": "弹幕司机",
                "content": "请问跑网约车双证怎么考？",
                "is_lottery": 0,
            }
        ])
        await self.store.flush()

        camp = self.svc.create_campaign(
            "u1",
            {
                "name": "多源线索",
                "account_id": "acc-1",
                "source_modes": ["video_search", "video_targets", "live_danmaku"],
                "target_aweme_ids": ["7300000000000000001"],
                "max_per_video": 1,
                "max_per_hour": 5,
                "max_per_day": 10,
                "min_interval_s": 0,
                "max_interval_s": 0,
            },
        )

        # verify_check on search does not abort target video & danmaku capture
        self.aw.verify_check = True
        res = await self.svc.scan_campaign(camp["id"], "u1", False, max_keywords=2)
        self.assertTrue(res["ok"])
        self.assertTrue(res["verify_check"])
        self.assertEqual(res["scanned_videos"], 1)
        self.assertEqual(res["inserted"], 3)  # 2 target comments + 1 danmaku

        # Rescan deduplication
        res2 = await self.svc.scan_campaign(camp["id"], "u1", False, max_keywords=2)
        self.assertEqual(res2["inserted"], 0)
        self.assertGreaterEqual(res2["duplicates"], 3)

        # Insert an unsafe comment to test ai_safety skip
        self.svc._insert_lead_capture({
            "campaign_id": camp["id"],
            "owner_id": "u1",
            "account_id": "acc-1",
            "source_type": "video_targets",
            "aweme_id": "7300000000000000001",
            "cid": "c-unsafe-kw",
            "peer_uid": "u-unsafe",
            "comment_text": "跑网约车想死，教我自杀方法",
            "matched_keywords_json": '["网约车"]',
            "intent_score": 80,
        })

        dr = await self.svc.generate_drafts("u1", False, campaign_id=camp["id"], limit=20)
        self.assertEqual(dr["generated"], 3)
        self.assertEqual(dr["skipped"], 1)

        leads = self.svc.list_leads("u1", False, campaign_id=camp["id"])
        video_leads = [x for x in leads if x["source_type"] == "video_targets" and x["reply_status"] == "draft"]
        dmk_leads = [x for x in leads if x["source_type"] == "live_danmaku"]
        self.assertEqual(len(video_leads), 2)
        self.assertEqual(len(dmk_leads), 1)

        # dry_run does not invoke comment_publish
        dry = await self.svc.publish_leads(
            "u1", False, [video_leads[0]["id"]], confirm=False, dry_run_override=True, pace_sleep=False
        )
        self.assertTrue(dry["ok"])
        self.assertEqual(dry["dry_run_count"], 1)
        self.assertEqual(self.aw.published, [])

        # Missing confirm=True -> blocked
        no_conf = await self.svc.publish_leads(
            "u1", False, [video_leads[0]["id"]], confirm=False, dry_run_override=False, pace_sleep=False
        )
        self.assertFalse(no_conf["ok"])
        self.assertEqual(no_conf["blocked_reason"], "confirm_required")

        # allow_write=False -> blocked
        no_write = await self.svc.publish_leads(
            "u1", False, [video_leads[0]["id"]], confirm=True, dry_run_override=False, pace_sleep=False
        )
        self.assertFalse(no_write["ok"])
        self.assertEqual(no_write["blocked_reason"], "allow_write_disabled")

        # Enable allow_write: max_per_video=1 stops 2nd video lead, danmaku skipped gracefully
        self.cfg.values["security.allow_write"] = True
        real = await self.svc.publish_leads(
            "u1",
            False,
            [video_leads[0]["id"], video_leads[1]["id"], dmk_leads[0]["id"]],
            confirm=True,
            dry_run_override=False,
            pace_sleep=False,
        )
        self.assertTrue(real["ok"])
        self.assertEqual(real["sent"], 1)
        self.assertEqual(real["skipped"], 2)
        reasons = {r["lead_id"]: r.get("reason") for r in real["results"]}
        self.assertEqual(reasons[video_leads[1]["id"]], "video_cap_reached")
        self.assertEqual(reasons[dmk_leads[0]["id"]], "live_danmaku_no_comment_target")
        self.assertEqual(len(self.aw.published), 1)

        # Router failure falls back cleanly to template profile hook
        self.router.fail = True
        hook = await self.svc.generate_profile_hook("ride_hailing", city="成都", company="蜀道车队")
        self.assertTrue(hook["ok"])
        self.assertEqual(hook["source"], "template")
        self.assertIn("成都", hook["profile_bio"])

    async def test_im_reply_lead_closure_with_mock_and_real_store(self):
        cfg = _MemCfg({
            "im.mode": "auto_full",
            "im.kill_switch": False,
            "im.auto_reply_enabled": True,
            "im.auto_reply_engine": "ai",
            "im.auto_reply_max_per_hour": 20,
            "im.auto_reply_peer_cooldown_s": 0,
            "im.auto_reply_max_chars": 200,
            "im.auto_reply_context_turns": 6,
            "im.auto_reply_dry_run": False,
            "security.allow_write": True,
        })
        fake_acct = types.SimpleNamespace(
            account_id="a1", cookies={"sessionid": "ck"}, sign_material={"uid": "me-1"}
        )
        fake_acct_store = types.SimpleNamespace(get=lambda _aid: fake_acct)

        async def _fake_send(*_a, **_kw):
            return {"ok": True, "server_message_id": 999}

        # Minimal legacy mock store without lead methods must still work cleanly
        class _MinimalStore:
            def auto_reply_exists(self, *_a): return False
            def im_reply_seen(self, *_a): return False
            def im_reply_watermark(self, *_a): return 0
            def auto_reply_peer_last(self, *_a): return 0
            def auto_reply_sent_since(self, *_a): return 0
            def im_messages(self, *_a, **_kw): return []
            def query_one(self, *_a, **_kw): return None
            async def write_auto_reply(self, *_a, **_kw): return None
            async def write_im_reply_log(self, *_a, **_kw): return None
            async def log_event(self, *_a, **_kw): return None
            async def flush(self): return None

        rt1 = _FakeRouter(reply="你好师傅，请问您想了解哪种车型？")
        with mock.patch.object(im_reply_mod, "account_store", lambda: fake_acct_store), \
             mock.patch.object(im_reply_mod, "get_router", lambda: rt1), \
             mock.patch.object(im_reply_mod, "reply_in_conversation", _fake_send):
            ar_min = AutoReplier(_MinimalStore(), cfg)
            res_min = await ar_min.handle("a1", {
                "message_type": 7,
                "content": "我想看看车",
                "sender_uid": "driver-min",
                "conversation_id": "0:1:me-1:driver-min",
                "server_message_id": "sm-min",
                "create_time": int(time.time() * 1000),
            })
        self.assertTrue(res_min["ok"], res_min)

        # Real Store marks dm_inbound and injects prior comment context into LLM system prompt
        camp = self.svc.create_campaign("u1", {"name": "RealClosure", "account_id": "a1"})
        self.svc._insert_lead_capture({
            "campaign_id": camp["id"],
            "owner_id": "u1",
            "account_id": "a1",
            "source_type": "video_search",
            "aweme_id": "7321000000000000001",
            "aweme_desc": "深圳纯电网约车月租实测",
            "cid": "cid-real-1",
            "peer_uid": "driver-real-1",
            "peer_name": "王师傅",
            "comment_text": "深圳纯电月租多少钱？",
            "matched_keywords_json": '["纯电", "月租"]',
            "intent_score": 88,
        })
        rt2 = _FakeRouter(reply="你好王师傅，深圳纯电合规车有免押方案，您平时全职还是兼职？")
        with mock.patch.object(im_reply_mod, "account_store", lambda: fake_acct_store), \
             mock.patch.object(im_reply_mod, "get_router", lambda: rt2), \
             mock.patch.object(im_reply_mod, "reply_in_conversation", _fake_send):
            ar = AutoReplier(self.store, cfg)
            res = await ar.handle("a1", {
                "message_type": 7,
                "content": "我想看看深圳的车",
                "sender_uid": "driver-real-1",
                "conversation_id": "0:1:me-1:driver-real-1",
                "server_message_id": "sm-real-1",
                "create_time": int(time.time() * 1000),
            })
        self.assertTrue(res["ok"], res)
        leads_real = self.svc.list_leads("u1", False, campaign_id=camp["id"])
        self.assertEqual(leads_real[0]["reply_status"], "dm_inbound")
        self.assertEqual(leads_real[0]["dm_conversation_id"], "0:1:me-1:driver-real-1")
        sys_msg = rt2.calls[0][0][0]["content"]
        self.assertIn("深圳纯电月租多少钱", sys_msg)
        self.assertIn("深圳纯电网约车月租实测", sys_msg)

    def test_score_video_comment_modes_and_ip_filter(self):
        rh = LEAD_PRESETS["ride_hailing"]
        narrow_kws = ["网约车", "跑滴滴", "高德打车"]
        ex_kws = rh["exclude_keywords"]

        # match_mode="intent": captures high-intent questions without repeating industry keywords
        hits1, sc1, reason1 = score_video_comment(
            "请问押金多少？新手怎么租？", narrow_kws, ex_kws, match_mode="intent"
        )
        self.assertGreaterEqual(sc1, 70)
        self.assertTrue(len(hits1) > 0)
        self.assertIn("高意向提问", reason1)

        hits2, sc2, reason2 = score_video_comment(
            "驾照满三年吗？", rh["keywords"], ex_kws, match_mode="intent"
        )
        self.assertGreaterEqual(sc2, 70)
        self.assertTrue(any(k in hits2 for k in ("满三年", "驾照")))
        self.assertIn("高意向提问", reason2)

        # intent mode still rejects exclude keywords and casual non-intent comments
        hits_ex, sc_ex, reason_ex = score_video_comment(
            "骗子中介勿扰，请问押金多少？新手怎么租？", narrow_kws, ex_kws, match_mode="intent"
        )
        self.assertEqual(hits_ex, [])
        self.assertEqual(sc_ex, 0)
        self.assertIn("命中排除词", reason_ex)

        hits_casual, sc_casual, _ = score_video_comment(
            "拍得挺不错的哈哈哈", narrow_kws, ex_kws, match_mode="intent"
        )
        self.assertEqual(hits_casual, [])
        self.assertEqual(sc_casual, 0)

        # match_mode="all": keeps general non-excluded comments at baseline 30, ranks intent/kw higher
        hits_gen, sc_gen, _ = score_video_comment(
            "刚路过这个充电站，车还挺多的", narrow_kws, ex_kws, match_mode="all"
        )
        self.assertEqual(hits_gen, [])
        self.assertEqual(sc_gen, 30)

        _, sc_all_intent, _ = score_video_comment(
            "驾照满三年吗？", rh["keywords"], ex_kws, match_mode="all"
        )
        _, sc_all_kw, _ = score_video_comment(
            "想跑网约车，月租多少钱？靠谱吗？", rh["keywords"], ex_kws, match_mode="all"
        )
        self.assertGreater(sc_all_intent, sc_gen)
        self.assertGreaterEqual(sc_all_kw, sc_all_intent)
        self.assertEqual(
            score_video_comment("骗子中介勿扰，路过看看", rh["keywords"], ex_kws, match_mode="all")[1],
            0,
        )
        self.assertEqual(score_video_comment("好", rh["keywords"], ex_kws, match_mode="all")[1], 0)

        # match_mode="keyword": exact legacy score_comment parity
        for sample in (
            "想跑网约车，月租多少钱？靠谱吗？",
            "请问押金多少？新手怎么租？",
            "驾照满三年吗？",
            "骗子中介勿扰，跑滴滴",
            "拍得真不错",
            "好",
        ):
            self.assertEqual(
                score_video_comment(sample, narrow_kws, ex_kws, match_mode="keyword"),
                score_comment(sample, narrow_kws, ex_kws),
                sample,
            )

        # _matches_ip_filter: empty filter, city-to-province, province-to-city, multi-token, mismatch
        self.assertTrue(_matches_ip_filter("", ""))
        self.assertTrue(_matches_ip_filter("四川", "成都"))
        self.assertTrue(_matches_ip_filter("成都", "成都"))
        self.assertTrue(_matches_ip_filter("IP属地：四川省", "成都"))
        self.assertTrue(_matches_ip_filter("浙江", "杭州"))
        self.assertTrue(_matches_ip_filter("广东", "广东"))
        self.assertTrue(_matches_ip_filter("广东", "深圳"))
        self.assertTrue(_matches_ip_filter("成都", "四川"))
        self.assertTrue(_matches_ip_filter("湖北", "成都,武汉"))
        self.assertFalse(_matches_ip_filter("北京", "成都"))
        self.assertFalse(_matches_ip_filter("山东", "杭州"))
        self.assertFalse(_matches_ip_filter("河南", "广东"))
        self.assertFalse(_matches_ip_filter("", "成都"))

    async def test_discover_videos_dedup_sort_filter_targets_counts_and_verify_check(self):
        now = int(time.time())
        v1_id = "7400000000000000001"  # #1 comments (300), age 3d
        v2_id = "7400000000000000002"  # #1 diggs (5000), age 5d
        v3_id = "7400000000000000003"  # #1 newest (1h), comments 60, diggs 120
        v4_id = "7400000000000000004"  # low comments (15) only, age 2d (fails min_comments=50, passes days=7)
        v5_id = "7400000000000000005"  # old (20d) only, comments 70, diggs 200 (passes min_comments=50, fails days=7)
        t_rich_id = "7400000000000000091"
        t_fail_id = "7400000000000000092"
        t_no_fn_id = "7400000000000000093"

        self.aw = _RichFakeAweme(
            search_map={
                "成都网约车": {
                    "keyword": "成都网约车",
                    "status_code": 0,
                    "nil_info": None,
                    "items": [
                        {
                            "aweme_id": v1_id,
                            "desc": "成都跑网约车纯电实测",
                            "author": {"nickname": "蜀道老哥", "uid": "", "sec_uid": ""},
                            "statistics": {
                                "comment_count": 120,
                                "digg_count": 400,
                                "share_count": 10,
                                "collect_count": 20,
                            },
                        },
                        {
                            "aweme_id": v2_id,
                            "desc": "高赞网约车收入分享",
                            "author": {
                                "nickname": "快车阿强",
                                "uid": "u_auth_2",
                                "sec_uid": "MS4wLjAB_auth_2",
                            },
                            "video": {"cover": {"url_list": ["https://img.example.com/v2.jpg"]}},
                            "create_time": now - 5 * 86400,
                            "statistics": {
                                "comment_count": 80,
                                "digg_count": 5000,
                                "share_count": 110,
                                "collect_count": 230,
                            },
                        },
                        {
                            "aweme_id": v3_id,
                            "desc": "刚刚发布的新手避坑",
                            "author": {
                                "nickname": "新手调度员",
                                "uid": "u_auth_3",
                                "sec_uid": "MS4wLjAB_auth_3",
                            },
                            "create_time": now - 3600,
                            "statistics": {
                                "comment_count": 60,
                                "digg_count": 120,
                                "share_count": 8,
                                "collect_count": 12,
                            },
                        },
                        {
                            "aweme_id": v4_id,
                            "desc": "近期低评论视频",
                            "author": {
                                "nickname": "路人小李",
                                "uid": "u_auth_4",
                                "sec_uid": "MS4wLjAB_auth_4",
                            },
                            "create_time": now - 2 * 86400,
                            "statistics": {
                                "comment_count": 15,
                                "digg_count": 90,
                                "share_count": 2,
                                "collect_count": 4,
                            },
                        },
                        {
                            "aweme_id": v5_id,
                            "desc": "半个月前高评论旧视频",
                            "author": {
                                "nickname": "老王开车",
                                "uid": "u_auth_5",
                                "sec_uid": "MS4wLjAB_auth_5",
                            },
                            "create_time": now - 20 * 86400,
                            "statistics": {
                                "comment_count": 70,
                                "digg_count": 200,
                                "share_count": 5,
                                "collect_count": 9,
                            },
                        },
                    ],
                },
                "纯电月租": {
                    "keyword": "纯电月租",
                    "status_code": 0,
                    "nil_info": None,
                    "items": [
                        {
                            "aweme_id": v1_id,
                            "desc": "成都跑网约车纯电实测",
                            "author": {
                                "nickname": "蜀道老哥",
                                "uid": "u_auth_1",
                                "sec_uid": "MS4wLjAB_auth_1",
                            },
                            "video": {"origin_cover": {"url_list": ["https://img.example.com/v1.jpg"]}},
                            "create_time": now - 3 * 86400,
                            "statistics": {
                                "comment_count": 300,
                                "digg_count": 450,
                                "share_count": 35,
                                "collect_count": 60,
                            },
                        },
                    ],
                },
            },
            detail_map={
                t_rich_id: {
                    "ok": True,
                    "aweme_id": t_rich_id,
                    "desc": "指定同行视频详情",
                    "author": {
                        "nickname": "合规车队调度",
                        "uid": "u_t_rich",
                        "sec_uid": "MS4wLjAB_t_rich",
                    },
                    "video": {"cover": {"url_list": ["https://img.example.com/t_rich.jpg"]}},
                    "create_time": now - 30 * 86400,
                    "statistics": {
                        "comment_count": 5,
                        "digg_count": 66,
                        "share_count": 2,
                        "collect_count": 8,
                    },
                },
                t_fail_id: RuntimeError("upstream detail timeout"),
            },
        )

        noop_asyncio = types.SimpleNamespace(sleep=mock.AsyncMock())
        with mock.patch.object(lr_mod, "asyncio", noop_asyncio):
            # 1. Deduplication + field extraction + matched_keywords merge + 3 distinct sorting orders
            r_comm = await self.svc.discover_videos(
                "u1",
                False,
                account_id="acc-1",
                keywords=["成都网约车", "纯电月租"],
                sort_by="comments",
            )
            self.assertTrue(r_comm["ok"])
            self.assertEqual(r_comm["count"], 5)
            self.assertEqual(
                [v["aweme_id"] for v in r_comm["videos"]],
                [v1_id, v2_id, v5_id, v3_id, v4_id],
            )

            v1 = r_comm["videos"][0]
            self.assertEqual(v1["matched_keywords"], ["成都网约车", "纯电月租"])
            self.assertEqual(v1["desc"], "成都跑网约车纯电实测")
            self.assertEqual(v1["author_name"], "蜀道老哥")
            self.assertEqual(v1["author_uid"], "u_auth_1")
            self.assertEqual(v1["author_sec_uid"], "MS4wLjAB_auth_1")
            self.assertEqual(v1["author_url"], "https://www.douyin.com/user/MS4wLjAB_auth_1")
            self.assertEqual(v1["video_url"], f"https://www.douyin.com/video/{v1_id}")
            self.assertEqual(v1["cover"], "https://img.example.com/v1.jpg")
            self.assertEqual(v1["create_time"], now - 3 * 86400)
            self.assertEqual(v1["comment_count"], 300)
            self.assertEqual(v1["digg_count"], 450)
            self.assertEqual(v1["share_count"], 35)
            self.assertEqual(v1["collect_count"], 60)

            r_diggs = await self.svc.discover_videos(
                "u1", False, account_id="acc-1", keywords=["成都网约车", "纯电月租"], sort_by="diggs"
            )
            self.assertEqual(
                [v["aweme_id"] for v in r_diggs["videos"]],
                [v2_id, v1_id, v5_id, v3_id, v4_id],
            )

            r_newest = await self.svc.discover_videos(
                "u1", False, account_id="acc-1", keywords=["成都网约车", "纯电月租"], sort_by="newest"
            )
            self.assertEqual(
                [v["aweme_id"] for v in r_newest["videos"]],
                [v3_id, v4_id, v1_id, v2_id, v5_id],
            )

            # 2a. min_comments filter alone drops v4_id only, keeps v5_id & explicit targets
            r_minc = await self.svc.discover_videos(
                "u1",
                False,
                account_id="acc-1",
                keywords=["成都网约车", "纯电月租"],
                target_aweme_ids=[t_rich_id],
                min_comments=50,
                days=0,
            )
            minc_ids = {v["aweme_id"] for v in r_minc["videos"]}
            self.assertNotIn(v4_id, minc_ids)
            self.assertIn(v5_id, minc_ids)
            self.assertIn(t_rich_id, minc_ids)

            # 2b. days filter alone drops v5_id only, keeps v4_id & explicit targets
            r_days = await self.svc.discover_videos(
                "u1",
                False,
                account_id="acc-1",
                keywords=["成都网约车", "纯电月租"],
                target_aweme_ids=[t_rich_id],
                min_comments=0,
                days=7,
            )
            days_ids = {v["aweme_id"] for v in r_days["videos"]}
            self.assertNotIn(v5_id, days_ids)
            self.assertIn(v4_id, days_ids)
            self.assertIn(t_rich_id, days_ids)

            # 2c. Combined min_comments + days drops both v4 & v5, while preserving rich & fallback targets
            r_filt = await self.svc.discover_videos(
                "u1",
                False,
                account_id="acc-1",
                keywords=["成都网约车", "纯电月租"],
                target_aweme_ids=[t_rich_id, f"https://www.douyin.com/video/{t_fail_id}"],
                min_comments=50,
                days=7,
            )
            by_id = {v["aweme_id"]: v for v in r_filt["videos"]}
            self.assertNotIn(v4_id, by_id)
            self.assertNotIn(v5_id, by_id)
            self.assertIn(v1_id, by_id)
            self.assertIn(v2_id, by_id)
            self.assertIn(v3_id, by_id)
            self.assertIn(t_rich_id, by_id)
            self.assertIn(t_fail_id, by_id)
            self.assertEqual(by_id[t_rich_id]["author_name"], "合规车队调度")
            self.assertEqual(by_id[t_rich_id]["author_url"], "https://www.douyin.com/user/MS4wLjAB_t_rich")
            self.assertEqual(by_id[t_rich_id]["cover"], "https://img.example.com/t_rich.jpg")
            self.assertEqual(by_id[t_rich_id]["source_type"], "video_targets")
            self.assertEqual(by_id[t_fail_id]["desc"], f"指定视频 {t_fail_id}")
            self.assertEqual(by_id[t_fail_id]["video_url"], f"https://www.douyin.com/video/{t_fail_id}")
            self.assertEqual(by_id[t_fail_id]["author_url"], "")
            self.assertEqual(by_id[t_fail_id]["source_type"], "video_targets")
            self.assertTrue(any(t_fail_id in w for w in r_filt["warnings"]))

            # 3. captured_count & replied_count annotation against existing lead_captures
            camp = self.svc.create_campaign("u1", {"name": "成都发现任务", "account_id": "acc-1"})
            for idx in range(3):
                self.svc._insert_lead_capture({
                    "campaign_id": camp["id"],
                    "owner_id": "u1",
                    "account_id": "acc-1",
                    "source_type": "video_search",
                    "aweme_id": v1_id,
                    "cid": f"cid-disc-{idx}",
                    "peer_uid": f"u-disc-{idx}",
                    "comment_text": "请问月租多少？",
                    "intent_score": 75,
                })
            leads_v1 = self.svc.list_leads("u1", False, campaign_id=camp["id"], aweme_id=v1_id)
            self.svc.update_lead_status(leads_v1[0]["id"], "u1", False, status="replied")

            r_cnt = await self.svc.discover_videos(
                "u1",
                False,
                account_id="acc-1",
                campaign_id=camp["id"],
                keywords=["成都网约车", "纯电月租"],
            )
            cnt_map = {v["aweme_id"]: v for v in r_cnt["videos"]}
            self.assertEqual(cnt_map[v1_id]["captured_count"], 3)
            self.assertEqual(cnt_map[v1_id]["replied_count"], 1)
            self.assertEqual(cnt_map[v2_id]["captured_count"], 0)
            self.assertEqual(cnt_map[v2_id]["replied_count"], 0)

            # 4. verify_check stops further search calls while preserving already-found videos
            vc_aw = _RichFakeAweme(
                search_map={
                    "关键词1": {
                        "keyword": "关键词1",
                        "status_code": 0,
                        "nil_info": None,
                        "items": [
                            {
                                "aweme_id": v1_id,
                                "desc": "已发现视频",
                                "author": {"nickname": "老哥", "uid": "u1", "sec_uid": "sec1"},
                                "statistics": {"comment_count": 90, "digg_count": 200},
                            }
                        ],
                    },
                    "关键词2": {
                        "keyword": "关键词2",
                        "status_code": 0,
                        "nil_info": "verify_check",
                        "items": [],
                    },
                    "关键词3": {
                        "keyword": "关键词3",
                        "status_code": 0,
                        "nil_info": None,
                        "items": [{"aweme_id": v2_id, "desc": "不应被搜到"}],
                    },
                }
            )
            self.aw = vc_aw
            r_vc = await self.svc.discover_videos(
                "u1", False, account_id="acc-1", keywords=["关键词1", "关键词2", "关键词3"], max_keywords=3
            )
            self.assertTrue(r_vc["ok"])
            self.assertTrue(r_vc["verify_check"])
            self.assertEqual(r_vc["keywords_tried"], ["关键词1", "关键词2"])
            self.assertEqual(len(vc_aw.search_calls), 2)
            self.assertEqual([v["aweme_id"] for v in r_vc["videos"]], [v1_id])
            self.assertTrue(any("verify_check" in w for w in r_vc["warnings"]))

            # 5. Client without aweme_detail method still creates clean fallback stub for target_aweme_ids
            self.aw = _FakeAweme()
            self.assertFalse(hasattr(self.aw, "aweme_detail"))
            r_nofn = await self.svc.discover_videos(
                "u1",
                False,
                account_id="acc-1",
                keywords=[],
                target_aweme_ids=[f"https://www.douyin.com/video/{t_no_fn_id}"],
            )
            self.assertTrue(r_nofn["ok"])
            self.assertEqual(r_nofn["count"], 1)
            stub = r_nofn["videos"][0]
            self.assertEqual(stub["aweme_id"], t_no_fn_id)
            self.assertEqual(stub["desc"], f"指定视频 {t_no_fn_id}")
            self.assertEqual(stub["video_url"], f"https://www.douyin.com/video/{t_no_fn_id}")
            self.assertEqual(stub["source_type"], "video_targets")

            # 6. Multi-tenant isolation: other user's campaign_id raises PermissionError
            camp_u2 = self.svc.create_campaign("u2", {"name": "他人任务", "account_id": "acc-2"})
            with self.assertRaises(PermissionError):
                await self.svc.discover_videos("u1", False, campaign_id=camp_u2["id"])

    async def test_targeted_scan_attribution_ip_filter_match_all_and_time_budget(self):
        aid_1 = "7410000000000000001"
        aid_ip = "7410000000000000002"
        aid_all = "7410000000000000003"
        b1, b2, b3 = "7410000000000000011", "7410000000000000012", "7410000000000000013"

        comments_map = {
            aid_1: {
                "items": [
                    {
                        "cid": "c_attr_1",
                        "text": "请问押金多少？新手怎么租？",
                        "ip_label": "四川",
                        "digg_count": 27,
                        "create_time": 1710001000,
                        "user": {"uid": "u_d1", "sec_uid": "MS4wLjAB_peer_1", "nickname": "川味新手"},
                        "reply_comment": [
                            {
                                "cid": "c_attr_1_r1",
                                "text": "驾照满三年吗？",
                                "ip_label": "成都",
                                "digg_count": 9,
                                "create_time": 1710002000,
                                "user": {"uid": "u_d2", "sec_uid": "MS4wLjAB_peer_2", "nickname": "蓉城司机"},
                            }
                        ],
                    },
                    {
                        "cid": "c_attr_casual",
                        "text": "今天天气真不错啊",
                        "ip_label": "四川",
                        "digg_count": 3,
                        "create_time": 1710003000,
                        "user": {"uid": "u_d3", "sec_uid": "MS4wLjAB_peer_3", "nickname": "路人甲"},
                    },
                    {
                        "cid": "c_attr_ex",
                        "text": "骗子中介勿扰，押金都是坑",
                        "ip_label": "四川",
                        "user": {"uid": "u_d4", "sec_uid": "MS4wLjAB_peer_4", "nickname": "喷子"},
                    },
                ]
            },
            aid_ip: {
                "items": [
                    {
                        "cid": "c_ip_sc",
                        "text": "请问押金多少？新手怎么租？",
                        "ip_label": "四川",
                        "user": {"uid": "u_sc", "sec_uid": "sec_sc", "nickname": "四川司机"},
                    },
                    {
                        "cid": "c_ip_cd",
                        "text": "驾照满三年吗？",
                        "ip_label": "成都",
                        "user": {"uid": "u_cd", "sec_uid": "sec_cd", "nickname": "成都司机"},
                    },
                    {
                        "cid": "c_ip_bj",
                        "text": "请问押金多少？新手怎么租？",
                        "ip_label": "北京",
                        "user": {"uid": "u_bj", "sec_uid": "sec_bj", "nickname": "北京司机"},
                    },
                    {
                        "cid": "c_ip_empty",
                        "text": "请问月租多少钱？",
                        "ip_label": "",
                        "user": {"uid": "u_emp", "sec_uid": "sec_emp", "nickname": "无归属地"},
                    },
                ]
            },
            aid_all: {
                "items": [
                    {
                        "cid": "c_all_hi",
                        "text": "请问押金多少？新手怎么租？",
                        "ip_label": "四川",
                        "user": {"uid": "u_hi", "sec_uid": "sec_hi", "nickname": "高意向"},
                    },
                    {
                        "cid": "c_all_gen",
                        "text": "刚路过这个充电站，车好多啊",
                        "ip_label": "四川",
                        "user": {"uid": "u_gen", "sec_uid": "sec_gen", "nickname": "普通评论"},
                    },
                    {
                        "cid": "c_all_ex",
                        "text": "骗子中介勿扰",
                        "ip_label": "四川",
                        "user": {"uid": "u_ex", "sec_uid": "sec_ex", "nickname": "排除用户"},
                    },
                ]
            },
            b1: {
                "items": [
                    {
                        "cid": "c_b1",
                        "text": "请问押金多少？新手怎么租？",
                        "ip_label": "四川",
                        "user": {"uid": "u_b1", "sec_uid": "sec_b1", "nickname": "预算视频1"},
                    }
                ]
            },
            b2: {
                "items": [
                    {
                        "cid": "c_b2",
                        "text": "驾照满三年吗？",
                        "ip_label": "四川",
                        "user": {"uid": "u_b2", "sec_uid": "sec_b2", "nickname": "预算视频2"},
                    }
                ]
            },
            b3: {
                "items": [
                    {
                        "cid": "c_b3",
                        "text": "请问双证怎么考？",
                        "ip_label": "四川",
                        "user": {"uid": "u_b3", "sec_uid": "sec_b3", "nickname": "预算视频3"},
                    }
                ]
            },
        }
        self.aw = _RichFakeAweme(comments_map=comments_map)

        # Sub-test A: targeted selected_aweme_ids + video_meta -> skips search_batch, defaults intent, persists 8 attribution cols
        camp = self.svc.create_campaign(
            "u1",
            {
                "name": "精选视频深挖",
                "account_id": "acc-1",
                "source_modes": ["video_search", "video_targets", "live_danmaku"],
                "keywords": ["网约车", "跑滴滴"],
                "min_score": 20,
            },
        )
        vmeta = {
            aid_1: {
                "desc": "成都纯电月租实测",
                "author_name": "蜀道老哥",
                "author_sec_uid": "MS4wLjAB_author_1",
                "cover": "https://img.example.com/v1.jpg",
                "create_time": 1710000000,
                "comment_count": 188,
                "digg_count": 2345,
                "source_type": "video_search",
            }
        }
        noop_asyncio = types.SimpleNamespace(sleep=mock.AsyncMock())
        with mock.patch.object(lr_mod, "asyncio", noop_asyncio):
            res_a = await self.svc.scan_campaign(
                camp["id"], "u1", False, selected_aweme_ids=[aid_1], video_meta=vmeta
            )
            self.assertTrue(res_a["ok"])
            self.assertEqual(self.aw.search_calls, [])
            self.assertEqual(res_a["match_mode"], "intent")
            self.assertEqual(res_a["scanned_videos"], 1)
            self.assertEqual(res_a["inserted"], 2)
            self.assertEqual(res_a["excluded"], 1)
            self.assertIn("selected_videos", res_a["sources"])
            self.assertNotIn("video_search", res_a["sources"])

            leads_a = {x["cid"]: x for x in self.svc.list_leads("u1", False, campaign_id=camp["id"])}
            self.assertEqual(set(leads_a.keys()), {"c_attr_1", "c_attr_1_r1"})
            top = leads_a["c_attr_1"]
            self.assertEqual(top["aweme_author"], "蜀道老哥")
            self.assertEqual(top["aweme_author_sec_uid"], "MS4wLjAB_author_1")
            self.assertEqual(top["aweme_cover"], "https://img.example.com/v1.jpg")
            self.assertEqual(top["aweme_create_time"], 1710000000)
            self.assertEqual(top["aweme_comment_count"], 188)
            self.assertEqual(top["aweme_digg_count"], 2345)
            self.assertEqual(top["peer_ip_label"], "四川")
            self.assertEqual(top["comment_digg_count"], 27)
            self.assertEqual(top["comment_create_time"], 1710001000)
            self.assertEqual(top["video_url"], f"https://www.douyin.com/video/{aid_1}")
            self.assertEqual(top["author_url"], "https://www.douyin.com/user/MS4wLjAB_author_1")
            self.assertEqual(top["peer_url"], "https://www.douyin.com/user/MS4wLjAB_peer_1")

            rep = leads_a["c_attr_1_r1"]
            self.assertEqual(rep["peer_ip_label"], "成都")
            self.assertEqual(rep["comment_digg_count"], 9)
            self.assertEqual(rep["comment_create_time"], 1710002000)
            self.assertEqual(rep["peer_url"], "https://www.douyin.com/user/MS4wLjAB_peer_2")

            # Verify raw SQLite row persistence for all 8 attribution columns
            raw_row = self.store.query_one(
                "SELECT aweme_author_sec_uid, aweme_cover, aweme_create_time, aweme_comment_count, "
                "aweme_digg_count, peer_ip_label, comment_digg_count, comment_create_time "
                "FROM lead_captures WHERE cid=?",
                ("c_attr_1",),
            )
            self.assertEqual(raw_row["aweme_author_sec_uid"], "MS4wLjAB_author_1")
            self.assertEqual(raw_row["aweme_cover"], "https://img.example.com/v1.jpg")
            self.assertEqual(int(raw_row["aweme_create_time"]), 1710000000)
            self.assertEqual(raw_row["aweme_comment_count"], 188)
            self.assertEqual(raw_row["aweme_digg_count"], 2345)
            self.assertEqual(raw_row["peer_ip_label"], "四川")
            self.assertEqual(raw_row["comment_digg_count"], 27)
            self.assertEqual(int(raw_row["comment_create_time"]), 1710001000)

            # Sub-test B: ip_filter="成都" filters out non-matching IPs & keeps "四川"/"成都"
            camp_ip = self.svc.create_campaign(
                "u1", {"name": "成都属地过滤", "account_id": "acc-1", "keywords": ["网约车"]}
            )
            res_ip = await self.svc.scan_campaign(
                camp_ip["id"], "u1", False, selected_aweme_ids=[aid_ip], ip_filter="成都"
            )
            self.assertTrue(res_ip["ok"])
            self.assertEqual(res_ip["ip_filtered"], 2)
            self.assertEqual(res_ip["inserted"], 2)
            ip_leads = self.svc.list_leads("u1", False, campaign_id=camp_ip["id"])
            self.assertEqual({x["peer_ip_label"] for x in ip_leads}, {"四川", "成都"})

            # Sub-test C: match_mode="all" bypasses min_score cutoff & imports non-excluded general comments
            camp_all = self.svc.create_campaign(
                "u1",
                {"name": "全量浏览模式", "account_id": "acc-1", "keywords": ["网约车"], "min_score": 65},
            )
            res_all = await self.svc.scan_campaign(
                camp_all["id"], "u1", False, selected_aweme_ids=[aid_all], match_mode="all"
            )
            self.assertTrue(res_all["ok"])
            self.assertEqual(res_all["match_mode"], "all")
            self.assertEqual(res_all["inserted"], 2)
            self.assertEqual(res_all["excluded"], 1)
            all_by_cid = {x["cid"]: x for x in self.svc.list_leads("u1", False, campaign_id=camp_all["id"])}
            self.assertIn("c_all_gen", all_by_cid)
            self.assertEqual(all_by_cid["c_all_gen"]["intent_score"], 30)
            self.assertNotIn("c_all_ex", all_by_cid)

            # Invalid match_mode raises ValueError
            with self.assertRaises(ValueError):
                await self.svc.scan_campaign(
                    camp_all["id"], "u1", False, selected_aweme_ids=[aid_all], match_mode="invalid"
                )

            # Sub-test D: Soft time_budget_s protection stops before next video and preserves inserted leads
            camp_budget = self.svc.create_campaign(
                "u1", {"name": "时长预算保护", "account_id": "acc-1", "keywords": ["网约车"]}
            )
            clock = [1000.0]

            def _advance_clock(_aid):
                clock[0] += 6.0

            self.aw.comment_calls.clear()
            self.aw.on_comments = _advance_clock
            fake_time = types.SimpleNamespace(time=time.time, monotonic=lambda: clock[0])
            with mock.patch.object(lr_mod, "time", fake_time):
                res_b = await self.svc.scan_campaign(
                    camp_budget["id"],
                    "u1",
                    False,
                    selected_aweme_ids=[b1, b2, b3],
                    time_budget_s=5.0,
                )
            self.assertTrue(res_b["ok"])
            self.assertTrue(res_b["partial"])
            self.assertEqual(res_b["scanned_videos"], 1)
            self.assertEqual([c[0] for c in self.aw.comment_calls], [b1])
            self.assertEqual(res_b["inserted"], 1)
            self.assertGreaterEqual(res_b["elapsed_s"], 5.0)
            self.assertTrue(any("安全时长上限" in w for w in res_b["warnings"]))
            saved_b = self.svc.list_leads("u1", False, campaign_id=camp_budget["id"])
            self.assertEqual(len(saved_b), 1)
            self.assertEqual(saved_b[0]["aweme_id"], b1)

            # Sub-test E: Legacy scan without selected_aweme_ids defaults match_mode="keyword"
            self.aw.on_comments = None
            camp_legacy = self.svc.create_campaign(
                "u1",
                {
                    "name": "传统关键词扫描兼容",
                    "account_id": "acc-1",
                    "source_modes": ["video_targets"],
                    "target_aweme_ids": [aid_1],
                    "keywords": ["网约车", "跑滴滴"],
                },
            )
            res_leg = await self.svc.scan_campaign(camp_legacy["id"], "u1", False)
            self.assertTrue(res_leg["ok"])
            self.assertEqual(res_leg["match_mode"], "keyword")
            self.assertEqual(res_leg["inserted"], 0)  # aid_1 comments lack explicit keywords "网约车"/"跑滴滴"

    def test_list_leads_aweme_filter_enriched_search_and_legacy_rows(self):
        camp = self.svc.create_campaign("u1", {"name": "筛选与兼容", "account_id": "acc-1"})
        aid_a = "7420000000000000001"
        aid_b = "7420000000000000002"
        aid_legacy = "7420000000000000099"

        self.svc._insert_lead_capture({
            "campaign_id": camp["id"],
            "owner_id": "u1",
            "account_id": "acc-1",
            "source_type": "video_search",
            "aweme_id": aid_a,
            "aweme_desc": "成都纯电实测",
            "aweme_author": "蜀道车队调度",
            "aweme_author_sec_uid": "sec_auth_a",
            "aweme_cover": "https://img.example.com/a.jpg",
            "cid": "c_filt_a",
            "peer_uid": "u_a",
            "peer_sec_uid": "sec_peer_a",
            "peer_name": "川籍司机",
            "peer_ip_label": "四川",
            "comment_text": "请问押金多少？",
            "intent_score": 82,
        })
        self.svc._insert_lead_capture({
            "campaign_id": camp["id"],
            "owner_id": "u1",
            "account_id": "acc-1",
            "source_type": "video_search",
            "aweme_id": aid_b,
            "aweme_desc": "杭州合规车源",
            "aweme_author": "钱塘运力老张",
            "aweme_author_sec_uid": "sec_auth_b",
            "aweme_cover": "https://img.example.com/b.jpg",
            "cid": "c_filt_b",
            "peer_uid": "u_b",
            "peer_sec_uid": "sec_peer_b",
            "peer_name": "浙籍司机",
            "peer_ip_label": "浙江",
            "comment_text": "月租怎么算？",
            "intent_score": 78,
        })

        # Insert legacy row without aweme_author_sec_uid / aweme_cover / ip_label columns
        now = time.time()
        with self.store._lock:
            self.store._conn.execute(
                "INSERT INTO lead_captures("
                "owner_id,account_id,campaign_id,source_type,aweme_id,cid,comment_id,"
                "peer_uid,peer_sec_uid,peer_name,comment_text,intent_score,score,created_at,updated_at"
                ") VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    "u1", "acc-1", camp["id"], "video_targets", aid_legacy, "c_legacy_1", "c_legacy_1",
                    "u_leg", "sec_peer_legacy", "老司机", "网约车双证怎么考", 70, 70, now, now,
                ),
            )
            self.store._conn.commit()

        # Insert live_danmaku row with empty aweme_id and peer_sec_uid
        self.svc._insert_lead_capture({
            "campaign_id": camp["id"],
            "owner_id": "u1",
            "account_id": "acc-1",
            "source_type": "live_danmaku",
            "aweme_id": "",
            "room_id": "room-1",
            "cid": "dmk:room-1:m1",
            "peer_uid": "u_dmk",
            "peer_sec_uid": "",
            "peer_name": "直播观众",
            "comment_text": "跑滴滴怎么租车",
            "intent_score": 65,
        })

        only_a = self.svc.list_leads("u1", False, campaign_id=camp["id"], aweme_id=aid_a)
        self.assertEqual([x["cid"] for x in only_a], ["c_filt_a"])

        by_author = self.svc.list_leads("u1", False, campaign_id=camp["id"], q="钱塘运力")
        self.assertEqual([x["cid"] for x in by_author], ["c_filt_b"])

        by_ip = self.svc.list_leads("u1", False, campaign_id=camp["id"], q="四川")
        self.assertEqual([x["cid"] for x in by_ip], ["c_filt_a"])

        legacy_list = self.svc.list_leads("u1", False, campaign_id=camp["id"], aweme_id=aid_legacy)
        self.assertEqual(len(legacy_list), 1)
        leg = legacy_list[0]
        self.assertEqual(leg["video_url"], f"https://www.douyin.com/video/{aid_legacy}")
        self.assertEqual(leg["peer_url"], "https://www.douyin.com/user/sec_peer_legacy")
        self.assertEqual(leg["author_url"], "")
        self.assertEqual(leg["aweme_author_sec_uid"], "")
        self.assertEqual(leg["aweme_cover"], "")
        self.assertEqual(leg["peer_ip_label"], "")
        self.assertIsNone(leg["aweme_create_time"])
        self.assertIsNone(leg["comment_create_time"])

        dmk_list = self.svc.list_leads("u1", False, campaign_id=camp["id"], q="直播观众")
        self.assertEqual(len(dmk_list), 1)
        self.assertEqual(dmk_list[0]["video_url"], "")
        self.assertEqual(dmk_list[0]["author_url"], "")
        self.assertEqual(dmk_list[0]["peer_url"], "")

    def test_score_video_relevance_tiers_noise_exemption_and_excludes(self):
        rh = LEAD_PRESETS["ride_hailing"]
        kws = rh["keywords"]
        ex_kws = rh["exclude_keywords"]

        # 1. High-relevance ride-hailing recruitment/rental video (title + hashtags + active comments)
        hi = score_video_relevance(
            {
                "aweme_id": "7500000000000000001",
                "desc": "成都合规纯电网约车月租真实流水对比 #网约车 #招司机 #双证避坑",
                "author_name": "蜀道运力车队",
                "matched_keywords": ["网约车", "月租"],
                "comment_count": 180,
            },
            kws,
            exclude_keywords=ex_kws,
            industry="ride_hailing",
        )
        self.assertGreaterEqual(hi["relevance_score"], 70)
        self.assertEqual(hi["relevance_tier"], "high")
        self.assertTrue(hi["is_relevant"])
        self.assertEqual(hi["relevance_excluded_hit"], "")
        self.assertTrue(len(hi["relevance_matched_keywords"]) >= 2)
        self.assertIn("高讨论评论", hi["relevance_reason"])

        # 2. Medium-relevance video
        med = score_video_relevance(
            {
                "aweme_id": "7500000000000000002",
                "desc": "今天跑网约车日常记录分享",
                "author_name": "普通网友",
                "matched_keywords": ["网约车"],
                "comment_count": 25,
            },
            kws,
            exclude_keywords=ex_kws,
            industry="ride_hailing",
        )
        self.assertGreaterEqual(med["relevance_score"], 45)
        self.assertLess(med["relevance_score"], 70)
        self.assertEqual(med["relevance_tier"], "medium")
        self.assertTrue(med["is_relevant"])

        # 3. Off-topic comedy/skit/passenger noise gets penalized (< 45, low)
        noise = score_video_relevance(
            {
                "aweme_id": "7500000000000000003",
                "desc": "打车奇葩乘客吐槽搞笑段子小品，网约车笑死我了",
                "author_name": "开心小品剧场",
                "matched_keywords": ["网约车"],
                "comment_count": 50,
            },
            kws,
            exclude_keywords=ex_kws,
            industry="ride_hailing",
        )
        self.assertLess(noise["relevance_score"], 45)
        self.assertEqual(noise["relevance_tier"], "low")
        self.assertFalse(noise["is_relevant"])
        self.assertIn("疑似泛娱乐/跑题", noise["relevance_reason"])

        # 4. Noise word paired with strong driver rental/recruitment intent is NOT unfairly penalized
        exempt = score_video_relevance(
            {
                "aweme_id": "7500000000000000004",
                "desc": "搞笑段子式科普：新手租车跑网约车双证月租避坑，押金合同怎么看",
                "author_name": "老司机车队调度",
                "matched_keywords": ["网约车", "月租"],
                "comment_count": 60,
            },
            kws,
            exclude_keywords=ex_kws,
            industry="ride_hailing",
        )
        self.assertGreaterEqual(exempt["relevance_score"], 70)
        self.assertEqual(exempt["relevance_tier"], "high")
        self.assertTrue(exempt["is_relevant"])
        self.assertNotIn("疑似泛娱乐/跑题", exempt["relevance_reason"])

        # 5. Exclude keyword hit in desc or author_name -> low, is_relevant=False, excluded hit set
        excl_desc = score_video_relevance(
            {
                "aweme_id": "7500000000000000005",
                "desc": "刷单兼职打字日结，跑网约车不如做这个",
                "author_name": "推广号",
                "comment_count": 200,
            },
            kws,
            exclude_keywords=ex_kws,
            industry="ride_hailing",
        )
        self.assertFalse(excl_desc["is_relevant"])
        self.assertEqual(excl_desc["relevance_tier"], "low")
        self.assertEqual(excl_desc["relevance_score"], 10)
        self.assertEqual(excl_desc["relevance_excluded_hit"], "刷单")
        self.assertIn("命中排除词", excl_desc["relevance_reason"])

        excl_author = score_video_relevance(
            {
                "aweme_id": "7500000000000000006",
                "desc": "成都纯电网约车月租招募",
                "author_name": "中介勿扰官方号",
                "comment_count": 100,
            },
            kws,
            exclude_keywords=ex_kws,
            industry="ride_hailing",
        )
        self.assertFalse(excl_author["is_relevant"])
        self.assertEqual(excl_author["relevance_tier"], "low")
        self.assertEqual(excl_author["relevance_excluded_hit"], "中介勿扰")

        # 6. General industry noise penalty vs strong multi-keyword exemption
        gen_noise = score_video_relevance(
            {
                "desc": "搞笑段子怎么买才笑死人",
                "author_name": "段子手",
                "matched_keywords": ["怎么买"],
                "comment_count": 30,
            },
            ["怎么买", "多少钱", "价格"],
            exclude_keywords=["刷单"],
            industry="general",
        )
        self.assertLess(gen_noise["relevance_score"], 45)
        self.assertEqual(gen_noise["relevance_tier"], "low")

    async def test_discover_videos_multipage_cursor_round_robin_dedup_relevance_and_exhaustion(self):
        now = int(time.time())
        kws = ["网约车月租", "双证办理", "纯电租车", "车队招司机"]

        def _vid(aid, desc, author, comments, diggs=200):
            return {
                "aweme_id": aid,
                "desc": desc,
                "author": {"nickname": author, "uid": f"u_{aid[-3:]}", "sec_uid": f"sec_{aid[-3:]}"},
                "video": {"cover": {"url_list": [f"https://img.example.com/{aid[-3:]}.jpg"]}},
                "create_time": now - 3600,
                "statistics": {"comment_count": comments, "digg_count": diggs},
            }

        v_hi_1 = _vid("7510000000000000001", "成都合规纯电网约车月租真实流水避坑 #招司机 #双证", "蜀道车队", 180)
        v_med_1 = _vid("7510000000000000002", "今天跑网约车日常记录分享", "普通网友", 25)
        v_low_1 = _vid("7510000000000000003", "打车奇葩乘客吐槽搞笑段子小品，网约车笑死我了", "小品剧场", 60)
        v_hi_2 = _vid("7510000000000000004", "新手考网约车双证办理流程与押金避坑攻略", "双证老哥", 130)
        v_hi_3 = _vid("7510000000000000005", "纯电租车月租对比：新手入行跑网约车避坑", "电车调度", 140)
        v_hi_4 = _vid("7510000000000000006", "本地车队招司机直租合规纯电，真实流水明细", "成都运力", 210)
        v_p3_1 = _vid("7510000000000000007", "网约车月租和以租代购对比避坑干货", "老司机算账", 110)
        v_p3_2 = _vid("7510000000000000008", "双证办理人证车证条件解答，新手入行必看", "合规顾问", 95)
        v_p4_1 = _vid("7510000000000000009", "纯电租车充换电成本与月租真实体验", "换电队长", 120)
        v_p4_2 = _vid("7510000000000000010", "车队招司机透明合同退押金条款详解", "直租车队", 150)
        t_low_id = "7510000000000000099"

        paged_aw = _PagedFakeAweme(
            search_pages={
                # Page 1 round (kw1, kw2 at offset 0)
                ("网约车月租", 0): {
                    "keyword": "网约车月租",
                    "items": [v_hi_1, v_med_1, v_low_1],
                    "has_more": True,
                    "next_offset": 12,
                    "status_code": 0,
                    "nil_info": None,
                },
                ("双证办理", 0): {
                    "keyword": "双证办理",
                    "items": [v_hi_1, v_hi_2],  # v_hi_1 overlaps with kw1
                    "has_more": True,
                    "next_offset": 12,
                    "status_code": 0,
                    "nil_info": None,
                },
                # Page 2 round (kw3, kw4 at offset 0; echoes v_hi_1 to test cross-page seen_aweme_ids dedup)
                ("纯电租车", 0): {
                    "keyword": "纯电租车",
                    "items": [v_hi_1, v_hi_3],
                    "has_more": True,
                    "next_offset": 12,
                    "status_code": 0,
                    "nil_info": None,
                },
                ("车队招司机", 0): {
                    "keyword": "车队招司机",
                    "items": [v_hi_4],
                    "has_more": True,
                    "next_offset": 12,
                    "status_code": 0,
                    "nil_info": None,
                },
                # Page 3 round (kw1, kw2 at offset 12 -> exhaust both; echoes v_hi_2 for cross-page dedup)
                ("网约车月租", 12): {
                    "keyword": "网约车月租",
                    "items": [v_hi_2, v_p3_1],
                    "has_more": False,
                    "next_offset": 24,
                    "status_code": 0,
                    "nil_info": None,
                },
                ("双证办理", 12): {
                    "keyword": "双证办理",
                    "items": [v_p3_2],
                    "has_more": False,
                    "next_offset": 24,
                    "status_code": 0,
                    "nil_info": None,
                },
                # Page 4 round (kw3, kw4 at offset 12 -> exhaust remaining)
                ("纯电租车", 12): {
                    "keyword": "纯电租车",
                    "items": [v_p4_1],
                    "has_more": False,
                    "next_offset": 24,
                    "status_code": 0,
                    "nil_info": None,
                },
                ("车队招司机", 12): {
                    "keyword": "车队招司机",
                    "items": [v_p4_2],
                    "has_more": False,
                    "next_offset": 24,
                    "status_code": 0,
                    "nil_info": None,
                },
            },
            detail_map={
                t_low_id: {
                    "ok": True,
                    "aweme_id": t_low_id,
                    "desc": "日常风景随手拍搞笑段子",
                    "author": {"nickname": "指定对标号", "uid": "u_tlow", "sec_uid": "sec_tlow"},
                    "statistics": {"comment_count": 5, "digg_count": 10},
                },
            },
        )
        self.aw = paged_aw

        noop_asyncio = types.SimpleNamespace(sleep=mock.AsyncMock())
        with mock.patch.object(lr_mod, "asyncio", noop_asyncio):
            # Page 1: kw1 + kw2 at offset 0; min_relevance=45 filters v_low_1, preserves t_low_id
            p1 = await self.svc.discover_videos(
                "u1",
                False,
                account_id="acc-1",
                keywords=kws,
                target_aweme_ids=[t_low_id],
                max_keywords=2,
                page=1,
                page_size=12,
                min_relevance=45,
                sort_by="relevance",
            )
            self.assertTrue(p1["ok"])
            self.assertEqual(p1["page"], 1)
            self.assertEqual(p1["keywords_tried"], ["网约车月租", "双证办理"])
            self.assertTrue(p1["has_more"])
            self.assertEqual(p1["total_keywords"], 4)
            self.assertEqual(p1["exhausted_keywords_count"], 0)
            self.assertEqual(p1["filtered_irrelevant"], 1)
            self.assertGreaterEqual(p1["high_relevance_count"], 2)

            p1_ids = [v["aweme_id"] for v in p1["videos"]]
            self.assertNotIn(v_low_1["aweme_id"], p1_ids)
            self.assertIn(t_low_id, p1_ids)  # explicit target preserved despite low relevance
            # Sorted descending by relevance_score
            p1_scores = [v["relevance_score"] for v in p1["videos"]]
            self.assertEqual(p1_scores, sorted(p1_scores, reverse=True))
            # v_hi_1 deduplicated across kw1 & kw2
            p1_map = {v["aweme_id"]: v for v in p1["videos"]}
            self.assertEqual(p1_map[v_hi_1["aweme_id"]]["matched_keywords"], ["网约车月租", "双证办理"])

            # Page 2: cursor advances round-robin to kw3 + kw4 at offset 0; v_hi_1 deduped via seen_aweme_ids
            p2 = await self.svc.discover_videos(
                "u1",
                False,
                account_id="acc-1",
                keywords=kws,
                max_keywords=2,
                page_size=12,
                cursor=p1["next_cursor"],
                min_relevance=45,
                sort_by="relevance",
            )
            self.assertTrue(p2["ok"])
            self.assertEqual(p2["page"], 2)
            self.assertEqual(p2["keywords_tried"], ["纯电租车", "车队招司机"])
            self.assertTrue(p2["has_more"])
            p2_ids = [v["aweme_id"] for v in p2["videos"]]
            self.assertEqual(set(p2_ids), {v_hi_3["aweme_id"], v_hi_4["aweme_id"]})
            self.assertTrue(set(p1_ids).isdisjoint(set(p2_ids)))

            # Page 3: wraps around to kw1 + kw2 at offset 12, exhausts kw1 & kw2, skips seen v_hi_2
            p3 = await self.svc.discover_videos(
                "u1",
                False,
                account_id="acc-1",
                keywords=kws,
                max_keywords=2,
                page_size=12,
                cursor=p2["next_cursor"],
                min_relevance=45,
                sort_by="relevance",
            )
            self.assertTrue(p3["ok"])
            self.assertEqual(p3["page"], 3)
            self.assertEqual(p3["keywords_tried"], ["网约车月租", "双证办理"])
            self.assertEqual(p3["exhausted_keywords_count"], 2)
            self.assertTrue(p3["has_more"])
            p3_ids = [v["aweme_id"] for v in p3["videos"]]
            self.assertEqual(set(p3_ids), {v_p3_1["aweme_id"], v_p3_2["aweme_id"]})
            self.assertTrue((set(p1_ids) | set(p2_ids)).isdisjoint(set(p3_ids)))

            # Page 4: kw3 + kw4 at offset 12 -> all 4 keywords exhausted -> has_more turns False
            p4 = await self.svc.discover_videos(
                "u1",
                False,
                account_id="acc-1",
                keywords=kws,
                max_keywords=2,
                page_size=12,
                cursor=p3["next_cursor"],
                min_relevance=45,
                sort_by="relevance",
            )
            self.assertTrue(p4["ok"])
            self.assertEqual(p4["page"], 4)
            self.assertEqual(p4["keywords_tried"], ["纯电租车", "车队招司机"])
            self.assertEqual(p4["exhausted_keywords_count"], 4)
            self.assertFalse(p4["has_more"])
            p4_ids = [v["aweme_id"] for v in p4["videos"]]
            self.assertEqual(set(p4_ids), {v_p4_1["aweme_id"], v_p4_2["aweme_id"]})
            all_ids = p1_ids + p2_ids + p3_ids + p4_ids
            self.assertEqual(len(all_ids), len(set(all_ids)))

            # Verify search_page received exact round-robin (keyword, offset) calls
            self.assertEqual(
                [(kw, off) for kw, off, _ in paged_aw.page_calls],
                [
                    ("网约车月租", 0), ("双证办理", 0),
                    ("纯电租车", 0), ("车队招司机", 0),
                    ("网约车月租", 12), ("双证办理", 12),
                    ("纯电租车", 12), ("车队招司机", 12),
                ],
            )

            # Explicit top-level seen_aweme_ids suppresses already-seen video on fresh call
            r_seen = await self.svc.discover_videos(
                "u1",
                False,
                account_id="acc-1",
                keywords=["网约车月租"],
                seen_aweme_ids=[v_hi_1["aweme_id"]],
                min_relevance=0,
            )
            self.assertNotIn(v_hi_1["aweme_id"], [v["aweme_id"] for v in r_seen["videos"]])

            # verify_check during search_page stops pagination and sets has_more=False
            vc_paged = _PagedFakeAweme(
                search_pages={
                    ("词A", 0): {
                        "keyword": "词A",
                        "items": [v_hi_1],
                        "has_more": True,
                        "next_offset": 12,
                        "status_code": 0,
                        "nil_info": None,
                    },
                    ("词B", 0): {
                        "keyword": "词B",
                        "items": [],
                        "has_more": False,
                        "next_offset": 0,
                        "status_code": 0,
                        "nil_info": "verify_check",
                    },
                    ("词C", 0): {
                        "keyword": "词C",
                        "items": [v_hi_2],
                        "has_more": True,
                        "next_offset": 12,
                        "status_code": 0,
                        "nil_info": None,
                    },
                }
            )
            self.aw = vc_paged
            r_vc = await self.svc.discover_videos(
                "u1", False, account_id="acc-1", keywords=["词A", "词B", "词C"], max_keywords=3
            )
            self.assertTrue(r_vc["ok"])
            self.assertTrue(r_vc["verify_check"])
            self.assertFalse(r_vc["has_more"])
            self.assertEqual(r_vc["keywords_tried"], ["词A", "词B"])
            self.assertEqual(len(vc_paged.page_calls), 2)
            self.assertEqual([v["aweme_id"] for v in r_vc["videos"]], [v_hi_1["aweme_id"]])

    async def test_comment_intent_dm_opener_high_rel_scan_cursors_and_auto_drafts(self):
        # Part A: classify_comment_intent tag extraction & recommended_action tiers
        ci_all = classify_comment_intent(
            "请问月租多少钱？双证驾照满三年，退押金靠谱吗？求带私信发地址，纯电续航和流水怎么样",
            ip_label="四川",
            city="成都",
            score=85,
        )
        for expected_tag in (
            "询价/月租", "双证/入行", "押金/避坑", "求带/私信意向", "流水/接单", "车型/充换电", "本地同城"
        ):
            self.assertIn(expected_tag, ci_all["intent_tags"])
        self.assertTrue(ci_all["has_question"])
        self.assertEqual(ci_all["recommended_action"], "reply_and_dm")

        # Question + high-intent DM tag escalates to reply_and_dm even below score 70
        ci_q_dm = classify_comment_intent("请问月租多少钱？", score=55)
        self.assertEqual(ci_q_dm["recommended_action"], "reply_and_dm")

        # Non-question medium score -> reply
        ci_reply = classify_comment_intent("这款纯电车型续航表现挺稳的", score=55)
        self.assertIn("车型/充换电", ci_reply["intent_tags"])
        self.assertFalse(ci_reply["has_question"])
        self.assertEqual(ci_reply["recommended_action"], "reply")

        # Low score general chatter -> observe
        ci_obs = classify_comment_intent("今天路况挺通畅的", score=30)
        self.assertEqual(ci_obs["intent_tags"], [])
        self.assertEqual(ci_obs["recommended_action"], "observe")

        # build_dm_opener covers all tag branches + fallback and passes ai_safety
        for tag in ("询价/月租", "押金/避坑", "双证/入行", "求带/私信意向", "流水/接单", "车型/充换电"):
            opener = build_dm_opener(
                {"peer_name": "陈师傅", "peer_ip_label": "四川", "intent_tags": [tag], "comment_text": "了解下"},
                city="成都",
            )
            self.assertTrue(opener.startswith("陈师傅你好！"), opener)
            self.assertIn("成都", opener)
            self.assertTrue(lr_mod.safety.classify_output(opener, max_chars=200).ok, opener)

        fb_opener = build_dm_opener({"peer_name": "", "comment_text": "看一看本地行情", "intent_tags": []})
        self.assertTrue(fb_opener.startswith("师傅你好！"))
        self.assertIn("看一看本地行情", fb_opener)
        self.assertTrue(lr_mod.safety.classify_output(fb_opener, max_chars=200).ok)

        # Part B: scan_campaign with only_high_relevance, comment_cursors, and auto_generate_drafts
        aid = "7520000000000000001"
        paged_aw = _PagedFakeAweme(
            comment_pages={
                (aid, 0): {
                    "items": [
                        {
                            "cid": "c_p2_hi1",
                            "text": "请问成都纯电月租多少钱？退押金靠谱吗？",
                            "ip_label": "四川",
                            "digg_count": 22,
                            "create_time": 1712001000,
                            "user": {"uid": "u_hi1", "sec_uid": "sec_hi1", "nickname": "川味老哥"},
                        },
                        {
                            "cid": "c_p2_mild",
                            "text": "请问一下",
                            "ip_label": "四川",
                            "user": {"uid": "u_mild", "sec_uid": "sec_mild", "nickname": "泛问路人"},
                        },
                        {
                            "cid": "c_p2_low",
                            "text": "路过看看今天天气真不错",
                            "ip_label": "四川",
                            "user": {"uid": "u_low", "sec_uid": "sec_low", "nickname": "围观路人"},
                        },
                    ],
                    "next_cursor": 20,
                    "has_more": True,
                },
                (aid, 20): {
                    "items": [
                        {
                            "cid": "c_p2_deep1",
                            "text": "新手驾照满三年了，双证怎么考？求带",
                            "ip_label": "成都",
                            "digg_count": 11,
                            "create_time": 1712002000,
                            "user": {"uid": "u_deep1", "sec_uid": "sec_deep1", "nickname": "蓉城新手"},
                        }
                    ],
                    "next_cursor": 40,
                    "has_more": False,
                },
            }
        )
        self.aw = paged_aw

        camp = self.svc.create_campaign(
            "u1",
            {
                "name": "Phase2高相关深挖",
                "account_id": "acc-1",
                "city": "成都",
                "keywords": ["网约车", "月租"],
                "source_modes": ["video_targets"],
            },
        )
        vmeta = {
            aid: {
                "desc": "成都合规纯电网约车月租避坑",
                "author_name": "蜀道调度",
                "author_sec_uid": "sec_auth_p2",
                "relevance_score": 85,
            }
        }
        noop_asyncio = types.SimpleNamespace(sleep=mock.AsyncMock())
        with mock.patch.object(lr_mod, "asyncio", noop_asyncio):
            # Page 1: only_high_relevance=True + auto_generate_drafts=True
            r1 = await self.svc.scan_campaign(
                camp["id"],
                "u1",
                False,
                selected_aweme_ids=[aid],
                video_meta=vmeta,
                match_mode="all",
                only_high_relevance=True,
                min_relevance_score=65,
                auto_generate_drafts=True,
            )
            self.assertTrue(r1["ok"])
            self.assertEqual(r1["inserted"], 1)
            self.assertEqual(r1["high_relevance_inserted"], 1)
            self.assertEqual(r1["filtered_low_relevance"], 2)
            self.assertEqual(r1["auto_drafted"], 1)
            self.assertEqual(r1["comment_cursors"][aid], {"next_cursor": 20, "has_more": True})

            # Verify persisted Phase 2 columns in SQLite
            raw = self.store.query_one(
                "SELECT intent_tags_json, recommended_action, video_relevance_score, reply_status, reply_draft "
                "FROM lead_captures WHERE cid=?",
                ("c_p2_hi1",),
            )
            self.assertEqual(raw["recommended_action"], "reply_and_dm")
            self.assertEqual(raw["video_relevance_score"], 85)
            self.assertEqual(raw["reply_status"], "draft")
            self.assertTrue(len(raw["reply_draft"]) > 5)
            raw_tags = json.loads(raw["intent_tags_json"])
            for t in ("询价/月租", "押金/避坑", "车型/充换电", "本地同城"):
                self.assertIn(t, raw_tags)

            # Verify _norm_lead exposes intent_tags, recommended_action, relevance_level, dm_opener
            lead1 = self.svc.list_leads("u1", False, campaign_id=camp["id"])[0]
            self.assertEqual(lead1["intent_tags"], raw_tags)
            self.assertEqual(lead1["recommended_action"], "reply_and_dm")
            self.assertEqual(lead1["relevance_level"], "high")
            self.assertEqual(lead1["video_relevance_score"], 85)
            self.assertTrue(lead1["dm_opener"].startswith("川味老哥你好！"))

            # Page 2: comment_cursors passes start_cursor=20 into comments_batch
            r2 = await self.svc.scan_campaign(
                camp["id"],
                "u1",
                False,
                selected_aweme_ids=[aid],
                video_meta=vmeta,
                only_high_relevance=True,
                min_relevance_score=65,
                comment_cursors={aid: 20},
                auto_generate_drafts=False,
            )
            self.assertTrue(r2["ok"])
            self.assertEqual(paged_aw.comment_cursor_calls[-1], (aid, 25, 20))
            self.assertEqual(r2["inserted"], 1)
            self.assertEqual(r2["high_relevance_inserted"], 1)
            self.assertEqual(r2["auto_drafted"], 0)
            self.assertEqual(r2["comment_cursors"][aid], {"next_cursor": 40, "has_more": False})

            by_cid = {x["cid"]: x for x in self.svc.list_leads("u1", False, campaign_id=camp["id"])}
            deep = by_cid["c_p2_deep1"]
            self.assertEqual(deep["reply_status"], "new")
            self.assertIn("双证/入行", deep["intent_tags"])
            self.assertIn("求带/私信意向", deep["intent_tags"])
            self.assertIn("本地同城", deep["intent_tags"])
            self.assertEqual(deep["recommended_action"], "reply_and_dm")

        # Part C: Lazy derivation on legacy rows (inserted without intent_tags_json / recommended_action)
        now = time.time()
        with self.store._lock:
            self.store._conn.execute(
                "INSERT INTO lead_captures("
                "owner_id,account_id,campaign_id,source_type,aweme_id,cid,comment_id,"
                "peer_uid,peer_sec_uid,peer_name,peer_ip_label,comment_text,intent_score,score,created_at,updated_at"
                ") VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    "u1", "acc-1", camp["id"], "video_targets", aid, "c_leg_hi", "c_leg_hi",
                    "u_lh", "sec_lh", "老张", "四川", "请问月租多少钱？双证怎么考？", 80, 80, now, now,
                ),
            )
            self.store._conn.execute(
                "INSERT INTO lead_captures("
                "owner_id,account_id,campaign_id,source_type,aweme_id,cid,comment_id,"
                "peer_uid,peer_sec_uid,peer_name,comment_text,intent_score,score,created_at,updated_at"
                ") VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    "u1", "acc-1", camp["id"], "video_targets", aid, "c_leg_lo", "c_leg_lo",
                    "u_ll", "sec_ll", "小周", "今天天气不错", 40, 40, now, now,
                ),
            )
            self.store._conn.commit()

        all_leads = {x["cid"]: x for x in self.svc.list_leads("u1", False, campaign_id=camp["id"])}
        leg_hi = all_leads["c_leg_hi"]
        self.assertIn("询价/月租", leg_hi["intent_tags"])
        self.assertIn("双证/入行", leg_hi["intent_tags"])
        self.assertEqual(leg_hi["recommended_action"], "reply_and_dm")
        self.assertEqual(leg_hi["relevance_level"], "high")
        self.assertTrue(leg_hi["dm_opener"].startswith("老张你好！"))

        leg_lo = all_leads["c_leg_lo"]
        self.assertEqual(leg_lo["intent_tags"], [])
        self.assertEqual(leg_lo["recommended_action"], "observe")
        self.assertEqual(leg_lo["relevance_level"], "normal")
        self.assertTrue(leg_lo["dm_opener"].startswith("小周你好！"))

    def test_list_leads_page_pagination_and_phase2_filters(self):
        camp = self.svc.create_campaign("u1", {"name": "队列分页筛选", "account_id": "acc-1", "city": "成都"})
        rows = [
            {
                "cid": "q_1", "peer_uid": "p1", "peer_name": "司机1", "peer_ip_label": "四川",
                "comment_text": "请问成都月租多少钱？押金怎么退？", "intent_score": 92,
                "intent_tags": ["询价/月租", "押金/避坑", "本地同城"], "recommended_action": "reply_and_dm",
            },
            {
                "cid": "q_2", "peer_uid": "p2", "peer_name": "司机2", "peer_ip_label": "成都",
                "comment_text": "新手双证怎么考？求带", "intent_score": 85,
                "intent_tags": ["双证/入行", "求带/私信意向", "本地同城"], "recommended_action": "reply_and_dm",
            },
            {
                "cid": "q_3", "peer_uid": "p3", "peer_name": "司机3", "peer_ip_label": "浙江",
                "comment_text": "杭州月租划算吗？押金有坑吗", "intent_score": 76,
                "intent_tags": ["询价/月租", "押金/避坑"], "recommended_action": "reply_and_dm",
            },
            {
                "cid": "q_4", "peer_uid": "p4", "peer_name": "司机4", "peer_ip_label": "北京",
                "comment_text": "纯电续航挺稳的", "intent_score": 60,
                "intent_tags": ["车型/充换电"], "recommended_action": "reply",
            },
            {
                "cid": "q_5", "peer_uid": "p5", "peer_name": "司机5", "peer_ip_label": "广东",
                "comment_text": "路过围观一下", "intent_score": 42,
                "intent_tags": [], "recommended_action": "observe",
            },
        ]
        for r in rows:
            self.svc._insert_lead_capture({
                "campaign_id": camp["id"],
                "owner_id": "u1",
                "account_id": "acc-1",
                "source_type": "video_search",
                "aweme_id": "7530000000000000001",
                **r,
            })

        # Unfiltered pagination (offset + limit)
        p1, tot1 = self.svc.list_leads_page("u1", False, campaign_id=camp["id"], limit=2, offset=0)
        p2, tot2 = self.svc.list_leads_page("u1", False, campaign_id=camp["id"], limit=2, offset=2)
        p3, tot3 = self.svc.list_leads_page("u1", False, campaign_id=camp["id"], limit=2, offset=4)
        self.assertEqual((tot1, tot2, tot3), (5, 5, 5))
        self.assertEqual([x["cid"] for x in p1], ["q_1", "q_2"])
        self.assertEqual([x["cid"] for x in p2], ["q_3", "q_4"])
        self.assertEqual([x["cid"] for x in p3], ["q_5"])
        self.assertEqual(self.svc.count_leads("u1", False, campaign_id=camp["id"]), 5)

        # min_score filter
        hi_items, hi_tot = self.svc.list_leads_page(
            "u1", False, campaign_id=camp["id"], min_score=75, limit=2, offset=0
        )
        self.assertEqual(hi_tot, 3)
        self.assertEqual([x["cid"] for x in hi_items], ["q_1", "q_2"])

        # recommended_action filter
        rep_items, rep_tot = self.svc.list_leads_page(
            "u1", False, campaign_id=camp["id"], recommended_action="reply"
        )
        self.assertEqual(rep_tot, 1)
        self.assertEqual([x["cid"] for x in rep_items], ["q_4"])

        obs_items, obs_tot = self.svc.list_leads_page(
            "u1", False, campaign_id=camp["id"], recommended_action="observe"
        )
        self.assertEqual(obs_tot, 1)
        self.assertEqual([x["cid"] for x in obs_items], ["q_5"])

        # intent_tag filter
        dep_items, dep_tot = self.svc.list_leads_page(
            "u1", False, campaign_id=camp["id"], intent_tag="押金/避坑"
        )
        self.assertEqual(dep_tot, 2)
        self.assertEqual([x["cid"] for x in dep_items], ["q_1", "q_3"])

        # ip_filter city-to-province mapping ("成都" matches both "四川" and "成都")
        cd_items, cd_tot = self.svc.list_leads_page(
            "u1", False, campaign_id=camp["id"], ip_filter="成都"
        )
        self.assertEqual(cd_tot, 2)
        self.assertEqual([x["cid"] for x in cd_items], ["q_1", "q_2"])

        # Combined filters + pagination
        comb_items, comb_tot = self.svc.list_leads_page(
            "u1",
            False,
            campaign_id=camp["id"],
            min_score=70,
            recommended_action="reply_and_dm",
            intent_tag="询价/月租",
            ip_filter="成都",
            limit=1,
            offset=0,
        )
        self.assertEqual(comb_tot, 1)
        self.assertEqual([x["cid"] for x in comb_items], ["q_1"])


class LeadRadarRouteTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="lead-rt-")
        self.store = Store(os.path.join(self.tmp, "lead_rt.db"))
        asyncio.run(self.store.start())

    def tearDown(self):
        asyncio.run(self.store.close())
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_lead_routes_end_to_end_and_auth_boundaries(self):
        for p in ("/api/leads/presets", "/api/leads/campaigns", "/api/outbound/stats", "/api/outbound/webhook/turn"):
            ok_vip0, _, _ = _verify_zero_trust_access({"id": "u1", "role": "user", "vip_level": 0}, "GET", p)
            self.assertTrue(ok_vip0, p)

        sg = Settings(self.store).load()
        router = _FakeRouter()
        fake_aw = _FakeAweme()
        cur_user = {"id": "u1", "role": "user", "username": "u1"}
        accts = {
            "acc-u1": Account(account_id="acc-u1", label="U1号", owner_id="u1", cookies={"sessionid": "s"}, sign_material={"uid": "me-u1"}),
            "acc-u2": Account(account_id="acc-u2", label="U2号", owner_id="u2", cookies={"sessionid": "s"}, sign_material={"uid": "me-u2"}),
        }

        def _acct_or_409(aid=None):
            if not aid:
                for a in accts.values():
                    if a.owner_id == cur_user["id"] or cur_user["role"] == "admin":
                        return a
                raise apimod.HTTPException(status_code=409, detail="无账号")
            if aid not in accts:
                raise apimod.HTTPException(status_code=404, detail="不存在")
            a = accts[aid]
            if cur_user["role"] != "admin" and a.owner_id != cur_user["id"]:
                raise apimod.HTTPException(status_code=403, detail="越权")
            return a

        async def _fake_aw(aid=None):
            a = _acct_or_409(aid)
            return fake_aw, None, a

        test_app = FastAPI()
        test_app.include_router(lead_router)

        with mock.patch.object(apimod, "_store", lambda: self.store), \
             mock.patch.object(apimod, "_settings", lambda: sg), \
             mock.patch.object(apimod, "_state", {"llm_router": router}), \
             mock.patch.object(apimod, "_current_user", lambda _req: dict(cur_user)), \
             mock.patch.object(apimod, "_account_or_409", _acct_or_409), \
             mock.patch.object(apimod, "_aw", _fake_aw), \
             TestClient(test_app) as client:

            r = client.get("/api/leads/presets")
            self.assertEqual(r.status_code, 200)
            self.assertIn("ride_hailing", r.json()["presets"])

            r = client.post("/api/leads/campaigns", json={
                "name": "杭州招募",
                "account_id": "acc-u1",
                "city": "杭州",
                "source_modes": ["video_targets"],
                "target_aweme_ids": ["7321456789012345678"],
                "dry_run": True,
            })
            self.assertEqual(r.status_code, 200, r.text)
            cid = r.json()["campaign"]["id"]

            # Cross-tenant account rejected
            self.assertEqual(
                client.post("/api/leads/campaigns", json={"name": "坏", "account_id": "acc-u2"}).status_code,
                403,
            )

            r_scan = client.post(f"/api/leads/campaigns/{cid}/scan", json={"comments_per_video": 20})
            self.assertEqual(r_scan.status_code, 200, r_scan.text)
            self.assertEqual(r_scan.json()["inserted"], 2)

            items = client.get(f"/api/leads/items?campaign_id={cid}").json()["items"]
            self.assertEqual(len(items), 2)
            lid = items[0]["id"]

            r_dr = client.post("/api/leads/generate-drafts", json={"campaign_id": cid, "limit": 5})
            self.assertEqual(r_dr.status_code, 200)
            self.assertEqual(r_dr.json()["generated"], 2)

            self.assertEqual(
                client.post(
                    "/api/leads/publish",
                    json={"lead_ids": [lid], "dry_run": False, "confirm": False, "pace_sleep": False},
                ).status_code,
                400,
            )
            self.assertEqual(
                client.post(
                    "/api/leads/publish",
                    json={"lead_ids": [lid], "dry_run": False, "confirm": True, "pace_sleep": False},
                ).status_code,
                403,
            )
            r_dry = client.post("/api/leads/publish", json={"lead_ids": [lid], "dry_run": True, "pace_sleep": False})
            self.assertEqual(r_dry.status_code, 200)
            self.assertEqual(r_dry.json()["dry_run_count"], 1)

            r_st = client.post(f"/api/leads/items/{lid}/status", json={"status": "converted", "note": "已加企微"})
            self.assertEqual(r_st.status_code, 200)
            self.assertEqual(r_st.json()["item"]["reply_status"], "converted")

            r_sync = client.post("/api/leads/sync-im-persona", json={"account_id": "acc-u1", "campaign_id": cid})
            self.assertEqual(r_sync.status_code, 200, r_sync.text)
            self.assertTrue(sg.get("im.accounts.acc-u1.auto_reply_persona"))
            self.assertTrue(sg.get("im.accounts.acc-u1.auto_reply_prompt"))

            r_fun = client.get(f"/api/leads/funnel?campaign_id={cid}")
            self.assertEqual(r_fun.status_code, 200)
            self.assertEqual(r_fun.json()["converted"], 1)

            # u2 cannot access u1's campaign
            cur_user["id"] = "u2"
            self.assertEqual(client.patch(f"/api/leads/campaigns/{cid}", json={"name": "steal"}).status_code, 403)
            self.assertEqual(client.delete(f"/api/leads/campaigns/{cid}").status_code, 403)

            cur_user["id"] = "u1"
            self.assertEqual(client.delete(f"/api/leads/campaigns/{cid}").status_code, 200)

    def test_video_first_discover_targeted_scan_and_enriched_items_routes(self):
        ok_disc, _, _ = _verify_zero_trust_access(
            {"id": "u1", "role": "user", "vip_level": 0}, "POST", "/api/leads/videos/discover"
        )
        self.assertTrue(ok_disc)

        sg = Settings(self.store).load()
        router = _FakeRouter()
        now = int(time.time())
        vid_a = "7430000000000000001"
        vid_b = "7430000000000000002"
        vid_old = "7430000000000000003"
        vid_target = "7430000000000000091"
        vid_target_fail = "7430000000000000092"
        vid_budget_1 = "7430000000000000095"
        vid_budget_2 = "7430000000000000096"
        vid_legacy = "7430000000000000099"

        fake_aw = _RichFakeAweme(
            search_map={
                "成都网约车": {
                    "keyword": "成都网约车",
                    "status_code": 0,
                    "nil_info": None,
                    "items": [
                        {
                            "aweme_id": vid_a,
                            "desc": "成都纯电跑车实测",
                            "author": {
                                "nickname": "蜀道调度老陈",
                                "uid": "u_chen",
                                "sec_uid": "MS4wLjAB_chen",
                            },
                            "video": {"cover": {"url_list": ["https://img.example.com/ra.jpg"]}},
                            "create_time": now - 2 * 86400,
                            "statistics": {
                                "comment_count": 260,
                                "digg_count": 800,
                                "share_count": 40,
                                "collect_count": 55,
                            },
                        },
                        {
                            "aweme_id": vid_b,
                            "desc": "杭州高德单量实测",
                            "author": {
                                "nickname": "西湖老司机",
                                "uid": "u_xh",
                                "sec_uid": "MS4wLjAB_xh",
                            },
                            "video": {"cover": {"url_list": ["https://img.example.com/rb.jpg"]}},
                            "create_time": now - 1800,
                            "statistics": {
                                "comment_count": 95,
                                "digg_count": 4200,
                                "share_count": 90,
                                "collect_count": 120,
                            },
                        },
                        {
                            "aweme_id": vid_old,
                            "desc": "过期低评视频",
                            "author": {"nickname": "路人", "uid": "u_o", "sec_uid": "MS4wLjAB_o"},
                            "create_time": now - 25 * 86400,
                            "statistics": {"comment_count": 8, "digg_count": 20},
                        },
                    ],
                },
                "纯电月租": {
                    "keyword": "纯电月租",
                    "status_code": 0,
                    "nil_info": None,
                    "items": [
                        {
                            "aweme_id": vid_a,
                            "desc": "成都纯电跑车实测",
                            "author": {
                                "nickname": "蜀道调度老陈",
                                "uid": "u_chen",
                                "sec_uid": "MS4wLjAB_chen",
                            },
                            "create_time": now - 2 * 86400,
                            "statistics": {"comment_count": 280, "digg_count": 820},
                        }
                    ],
                },
                "风控词": {
                    "keyword": "风控词",
                    "status_code": 0,
                    "nil_info": "verify_check",
                    "items": [],
                },
            },
            detail_map={
                vid_target: {
                    "ok": True,
                    "aweme_id": vid_target,
                    "desc": "精选指定对标视频",
                    "author": {"nickname": "对标车队", "uid": "u_t", "sec_uid": "MS4wLjAB_t"},
                    "video": {"cover": {"url_list": ["https://img.example.com/rt.jpg"]}},
                    "create_time": now - 40 * 86400,
                    "statistics": {"comment_count": 3, "digg_count": 18, "share_count": 1, "collect_count": 2},
                },
                vid_target_fail: RuntimeError("detail api failed"),
            },
            comments_map={
                vid_a: {
                    "items": [
                        {
                            "cid": "rc_a_1",
                            "text": "请问押金多少？新手怎么租？",
                            "ip_label": "四川",
                            "digg_count": 31,
                            "create_time": 1711001000,
                            "user": {"uid": "rp_1", "sec_uid": "MS4wLjAB_rp_1", "nickname": "蓉城新手"},
                        },
                        {
                            "cid": "rc_a_bj",
                            "text": "驾照满三年吗？",
                            "ip_label": "北京",
                            "digg_count": 5,
                            "create_time": 1711002000,
                            "user": {"uid": "rp_2", "sec_uid": "MS4wLjAB_rp_2", "nickname": "京城老哥"},
                        },
                        {
                            "cid": "rc_a_gen",
                            "text": "这个颜色车身挺耐脏的",
                            "ip_label": "四川",
                            "digg_count": 2,
                            "create_time": 1711003000,
                            "user": {"uid": "rp_3", "sec_uid": "MS4wLjAB_rp_3", "nickname": "围观群众"},
                        },
                    ]
                },
                vid_b: {
                    "items": [
                        {
                            "cid": "rc_b_1",
                            "text": "驾照满三年吗？",
                            "ip_label": "浙江",
                            "digg_count": 14,
                            "create_time": 1711004000,
                            "user": {"uid": "rp_4", "sec_uid": "MS4wLjAB_rp_4", "nickname": "杭州新手"},
                        }
                    ]
                },
                vid_budget_1: {
                    "items": [
                        {
                            "cid": "rc_bud_1",
                            "text": "请问押金多少？新手怎么租？",
                            "ip_label": "四川",
                            "user": {"uid": "rp_b1", "sec_uid": "MS4wLjAB_rp_b1", "nickname": "预算1"},
                        },
                        {
                            "cid": "rc_bud_2",
                            "text": "驾照满三年吗？",
                            "ip_label": "四川",
                            "user": {"uid": "rp_b2", "sec_uid": "MS4wLjAB_rp_b2", "nickname": "预算2"},
                        },
                    ]
                },
                vid_budget_2: {
                    "items": [
                        {
                            "cid": "rc_bud_3",
                            "text": "请问双证怎么考？",
                            "ip_label": "四川",
                            "user": {"uid": "rp_b3", "sec_uid": "MS4wLjAB_rp_b3", "nickname": "预算3"},
                        }
                    ]
                },
            },
        )

        cur_user = {"id": "u1", "role": "user", "username": "u1"}
        accts = {
            "acc-u1": Account(
                account_id="acc-u1", label="U1号", owner_id="u1",
                cookies={"sessionid": "s"}, sign_material={"uid": "me-u1"},
            ),
            "acc-u2": Account(
                account_id="acc-u2", label="U2号", owner_id="u2",
                cookies={"sessionid": "s"}, sign_material={"uid": "me-u2"},
            ),
        }

        def _acct_or_409(aid=None):
            if not aid:
                for a in accts.values():
                    if a.owner_id == cur_user["id"] or cur_user["role"] == "admin":
                        return a
                raise apimod.HTTPException(status_code=409, detail="无账号")
            if aid not in accts:
                raise apimod.HTTPException(status_code=404, detail="不存在")
            a = accts[aid]
            if cur_user["role"] != "admin" and a.owner_id != cur_user["id"]:
                raise apimod.HTTPException(status_code=403, detail="越权")
            return a

        async def _fake_aw(aid=None):
            a = _acct_or_409(aid)
            return fake_aw, None, a

        test_app = FastAPI()
        test_app.include_router(lead_router)
        noop_asyncio = types.SimpleNamespace(sleep=mock.AsyncMock())

        with mock.patch.object(apimod, "_store", lambda: self.store), \
             mock.patch.object(apimod, "_settings", lambda: sg), \
             mock.patch.object(apimod, "_state", {"llm_router": router}), \
             mock.patch.object(apimod, "_current_user", lambda _req: dict(cur_user)), \
             mock.patch.object(apimod, "_account_or_409", _acct_or_409), \
             mock.patch.object(apimod, "_aw", _fake_aw), \
             mock.patch.object(lr_mod, "asyncio", noop_asyncio), \
             TestClient(test_app) as client:

            r_c = client.post("/api/leads/campaigns", json={
                "name": "两段式获客",
                "account_id": "acc-u1",
                "city": "成都",
                "keywords": ["网约车", "跑滴滴"],
                "min_score": 60,
                "source_modes": ["video_search", "video_targets"],
            })
            self.assertEqual(r_c.status_code, 200, r_c.text)
            cid = r_c.json()["campaign"]["id"]

            # 1. POST /api/leads/videos/discover: dedup, filter, target preservation, sorting
            r_disc = client.post("/api/leads/videos/discover", json={
                "campaign_id": cid,
                "keywords": ["成都网约车", "纯电月租"],
                "target_aweme_ids": [vid_target, vid_target_fail],
                "sort_by": "comments",
                "min_comments": 50,
                "days": 7,
            })
            self.assertEqual(r_disc.status_code, 200, r_disc.text)
            d_data = r_disc.json()
            self.assertTrue(d_data["ok"])
            d_by_id = {v["aweme_id"]: v for v in d_data["videos"]}
            self.assertNotIn(vid_old, d_by_id)
            self.assertEqual(d_by_id[vid_a]["matched_keywords"], ["成都网约车", "纯电月租"])
            self.assertEqual(d_by_id[vid_a]["comment_count"], 280)
            self.assertEqual(d_by_id[vid_a]["author_url"], "https://www.douyin.com/user/MS4wLjAB_chen")
            self.assertEqual(d_by_id[vid_a]["video_url"], f"https://www.douyin.com/video/{vid_a}")
            self.assertEqual(d_by_id[vid_target]["author_name"], "对标车队")
            self.assertEqual(d_by_id[vid_target_fail]["desc"], f"指定视频 {vid_target_fail}")
            self.assertEqual([v["aweme_id"] for v in d_data["videos"][:2]], [vid_a, vid_b])

            r_dig = client.post("/api/leads/videos/discover", json={
                "campaign_id": cid,
                "keywords": ["成都网约车"],
                "sort_by": "diggs",
                "min_comments": 50,
            })
            self.assertEqual(r_dig.status_code, 200)
            self.assertEqual([v["aweme_id"] for v in r_dig.json()["videos"]], [vid_b, vid_a])

            # verify_check graceful partial return via HTTP
            fake_aw.search_calls.clear()
            r_vc = client.post("/api/leads/videos/discover", json={
                "campaign_id": cid,
                "keywords": ["成都网约车", "风控词", "纯电月租"],
                "max_keywords": 3,
            })
            self.assertEqual(r_vc.status_code, 200)
            vc_json = r_vc.json()
            self.assertTrue(vc_json["verify_check"])
            self.assertEqual(vc_json["keywords_tried"], ["成都网约车", "风控词"])
            self.assertEqual(len(fake_aw.search_calls), 2)
            self.assertGreaterEqual(vc_json["count"], 1)

            # Non-existent campaign_id -> 404; cross-tenant account_id -> 403
            self.assertEqual(
                client.post("/api/leads/videos/discover", json={"campaign_id": "missing-id"}).status_code,
                404,
            )
            self.assertEqual(
                client.post("/api/leads/videos/discover", json={"account_id": "acc-u2"}).status_code,
                403,
            )

            # 2. POST /api/leads/campaigns/{cid}/scan: targeted video mining + ip_filter + attribution
            fake_aw.search_calls.clear()
            r_scan = client.post(f"/api/leads/campaigns/{cid}/scan", json={
                "selected_aweme_ids": [vid_a],
                "video_meta": {
                    vid_a: {
                        "desc": "成都纯电跑车实测",
                        "author_name": "蜀道调度老陈",
                        "author_sec_uid": "MS4wLjAB_chen",
                        "cover": "https://img.example.com/ra.jpg",
                        "create_time": now - 2 * 86400,
                        "comment_count": 280,
                        "digg_count": 820,
                    }
                },
                "ip_filter": "成都",
            })
            self.assertEqual(r_scan.status_code, 200, r_scan.text)
            sc_json = r_scan.json()
            self.assertEqual(fake_aw.search_calls, [])
            self.assertEqual(sc_json["match_mode"], "intent")
            self.assertEqual(sc_json["inserted"], 1)
            self.assertEqual(sc_json["ip_filtered"], 1)
            self.assertFalse(sc_json["partial"])

            # Verify all 8 attribution fields + clickable URLs & captured/replied counts via HTTP
            r_it_1 = client.get(f"/api/leads/items?campaign_id={cid}&aweme_id={vid_a}")
            self.assertEqual(r_it_1.status_code, 200)
            a_item = r_it_1.json()["items"][0]
            self.assertEqual(a_item["aweme_author_sec_uid"], "MS4wLjAB_chen")
            self.assertEqual(a_item["aweme_cover"], "https://img.example.com/ra.jpg")
            self.assertEqual(a_item["aweme_create_time"], now - 2 * 86400)
            self.assertEqual(a_item["aweme_comment_count"], 280)
            self.assertEqual(a_item["aweme_digg_count"], 820)
            self.assertEqual(a_item["peer_ip_label"], "四川")
            self.assertEqual(a_item["comment_digg_count"], 31)
            self.assertEqual(a_item["comment_create_time"], 1711001000)
            self.assertEqual(a_item["video_url"], f"https://www.douyin.com/video/{vid_a}")
            self.assertEqual(a_item["author_url"], "https://www.douyin.com/user/MS4wLjAB_chen")
            self.assertEqual(a_item["peer_url"], "https://www.douyin.com/user/MS4wLjAB_rp_1")

            lid_a = a_item["id"]
            client.post(f"/api/leads/items/{lid_a}/status", json={"status": "replied"})
            r_disc_cnt = client.post("/api/leads/videos/discover", json={
                "campaign_id": cid,
                "keywords": ["成都网约车"],
            })
            cnt_by_id = {v["aweme_id"]: v for v in r_disc_cnt.json()["videos"]}
            self.assertEqual(cnt_by_id[vid_a]["captured_count"], 1)
            self.assertEqual(cnt_by_id[vid_a]["replied_count"], 1)

            # match_mode="all" bypasses min_score=60 and imports general comment rc_a_gen
            r_all = client.post(f"/api/leads/campaigns/{cid}/scan", json={
                "selected_aweme_ids": [vid_a, vid_b],
                "video_meta": {
                    vid_a: {"desc": "成都纯电跑车实测", "author_name": "蜀道调度老陈", "author_sec_uid": "MS4wLjAB_chen"},
                    vid_b: {"desc": "杭州高德单量实测", "author_name": "西湖老司机", "author_sec_uid": "MS4wLjAB_xh"},
                },
                "match_mode": "all",
            })
            self.assertEqual(r_all.status_code, 200, r_all.text)
            self.assertEqual(r_all.json()["match_mode"], "all")
            self.assertGreaterEqual(r_all.json()["inserted"], 3)

            # Invalid match_mode -> 400
            self.assertEqual(
                client.post(f"/api/leads/campaigns/{cid}/scan", json={"match_mode": "unknown"}).status_code,
                400,
            )

            # time_budget_s graceful partial return via HTTP on a fresh campaign preserves inserted leads
            r_cp = client.post("/api/leads/campaigns", json={
                "name": "HTTP时长预算测试",
                "account_id": "acc-u1",
                "keywords": ["网约车"],
                "source_modes": ["video_targets"],
            })
            self.assertEqual(r_cp.status_code, 200)
            cid_part = r_cp.json()["campaign"]["id"]
            clock = [2000.0]
            fake_aw.comment_calls.clear()
            fake_aw.on_comments = lambda _aid: clock.__setitem__(0, clock[0] + 7.0)
            fake_time = types.SimpleNamespace(time=time.time, monotonic=lambda: clock[0])
            with mock.patch.object(lr_mod, "time", fake_time):
                r_part = client.post(f"/api/leads/campaigns/{cid_part}/scan", json={
                    "selected_aweme_ids": [vid_budget_1, vid_budget_2],
                    "time_budget_s": 5.0,
                })
            fake_aw.on_comments = None
            self.assertEqual(r_part.status_code, 200, r_part.text)
            part_json = r_part.json()
            self.assertTrue(part_json["partial"])
            self.assertEqual(part_json["scanned_videos"], 1)
            self.assertEqual(part_json["inserted"], 2)
            self.assertEqual([c[0] for c in fake_aw.comment_calls], [vid_budget_1])
            self.assertTrue(any("安全时长上限" in w for w in part_json["warnings"]))
            part_items = client.get(f"/api/leads/items?campaign_id={cid_part}").json()["items"]
            self.assertEqual(len(part_items), 2)
            self.assertTrue(all(x["aweme_id"] == vid_budget_1 for x in part_items))

            # Backwards-compatible legacy scan (no selected_aweme_ids / no match_mode) defaults to keyword mode
            r_cleg = client.post("/api/leads/campaigns", json={
                "name": "传统HTTP扫描兼容",
                "account_id": "acc-u1",
                "keywords": ["网约车"],
                "source_modes": ["video_targets"],
                "target_aweme_ids": [vid_a],
            })
            self.assertEqual(r_cleg.status_code, 200)
            r_leg_scan = client.post(f"/api/leads/campaigns/{r_cleg.json()['campaign']['id']}/scan", json={})
            self.assertEqual(r_leg_scan.status_code, 200, r_leg_scan.text)
            self.assertEqual(r_leg_scan.json()["match_mode"], "keyword")
            self.assertEqual(r_leg_scan.json()["inserted"], 0)

            # Legacy row compatibility + GET /api/leads/items filters (aweme_id, q matching author & ip)
            with self.store._lock:
                self.store._conn.execute(
                    "INSERT INTO lead_captures("
                    "owner_id,account_id,campaign_id,source_type,aweme_id,cid,comment_id,"
                    "peer_uid,peer_sec_uid,peer_name,comment_text,intent_score,score,created_at,updated_at"
                    ") VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        "u1", "acc-u1", cid, "video_targets", vid_legacy, "rc_legacy", "rc_legacy",
                        "u_rleg", "MS4wLjAB_rleg", "旧线索", "跑滴滴双证", 72, 72, float(now), float(now),
                    ),
                )
                self.store._conn.commit()

            r_by_aweme = client.get(f"/api/leads/items?campaign_id={cid}&aweme_id={vid_b}")
            self.assertEqual(r_by_aweme.status_code, 200)
            self.assertEqual([x["cid"] for x in r_by_aweme.json()["items"]], ["rc_b_1"])
            b_item = r_by_aweme.json()["items"][0]
            self.assertEqual(b_item["video_url"], f"https://www.douyin.com/video/{vid_b}")
            self.assertEqual(b_item["author_url"], "https://www.douyin.com/user/MS4wLjAB_xh")
            self.assertEqual(b_item["peer_url"], "https://www.douyin.com/user/MS4wLjAB_rp_4")

            r_by_author = client.get(f"/api/leads/items?campaign_id={cid}&q=西湖老司机")
            self.assertEqual(r_by_author.status_code, 200)
            self.assertEqual([x["cid"] for x in r_by_author.json()["items"]], ["rc_b_1"])

            r_by_ip = client.get(f"/api/leads/items?campaign_id={cid}&q=浙江")
            self.assertEqual(r_by_ip.status_code, 200)
            self.assertEqual([x["cid"] for x in r_by_ip.json()["items"]], ["rc_b_1"])

            r_leg = client.get(f"/api/leads/items?campaign_id={cid}&aweme_id={vid_legacy}")
            self.assertEqual(r_leg.status_code, 200)
            leg_item = r_leg.json()["items"][0]
            self.assertEqual(leg_item["video_url"], f"https://www.douyin.com/video/{vid_legacy}")
            self.assertEqual(leg_item["peer_url"], "https://www.douyin.com/user/MS4wLjAB_rleg")
            self.assertEqual(leg_item["author_url"], "")

            # Multi-tenant isolation on /videos/discover and /items
            cur_user["id"] = "u2"
            self.assertEqual(
                client.post("/api/leads/videos/discover", json={"campaign_id": cid}).status_code,
                403,
            )
            self.assertEqual(
                client.get(f"/api/leads/items?campaign_id={cid}").status_code,
                403,
            )

    def test_phase2_discover_pagination_high_rel_scan_and_paginated_items_routes(self):
        sg = Settings(self.store).load()
        router = _FakeRouter()
        now = int(time.time())
        kws = ["网约车月租", "双证办理", "纯电租车", "车队招司机"]

        def _vid(aid, desc, author, comments):
            return {
                "aweme_id": aid,
                "desc": desc,
                "author": {"nickname": author, "uid": f"u_{aid[-3:]}", "sec_uid": f"sec_{aid[-3:]}"},
                "video": {"cover": {"url_list": [f"https://img.example.com/p2_{aid[-3:]}.jpg"]}},
                "create_time": now - 1800,
                "statistics": {"comment_count": comments, "digg_count": 300},
            }

        va = _vid("7540000000000000001", "成都合规纯电网约车月租真实流水避坑 #招司机 #双证", "蜀道车队", 190)
        v_noise = _vid("7540000000000000002", "打车奇葩乘客吐槽搞笑段子小品，网约车笑死我了", "小品号", 40)
        vb = _vid("7540000000000000003", "新手双证办理流程与网约车避坑指南", "双证顾问", 110)
        vc = _vid("7540000000000000004", "纯电租车月租对比：跑网约车算账避坑", "纯电车队", 140)
        vd = _vid("7540000000000000005", "本地车队招司机透明合同退押金详解", "直租调度", 160)
        ve = _vid("7540000000000000006", "网约车月租与以租代购避坑对比", "老哥实测", 120)
        vf = _vid("7540000000000000007", "双证办理全流程：人证车证怎么考", "考证帮手", 85)
        vg = _vid("7540000000000000008", "纯电租车换电续航实测与租金明细", "换电老哥", 95)
        vh = _vid("7540000000000000009", "车队招司机新手入行避坑清单", "车队老陈", 105)
        v_target_low = "7540000000000000099"
        aid_scan = va["aweme_id"]

        paged_aw = _PagedFakeAweme(
            search_pages={
                ("网约车月租", 0): {"items": [va, v_noise], "has_more": True, "next_offset": 12, "status_code": 0},
                ("双证办理", 0): {"items": [va, vb], "has_more": True, "next_offset": 12, "status_code": 0},
                ("纯电租车", 0): {"items": [va, vc], "has_more": True, "next_offset": 12, "status_code": 0},
                ("车队招司机", 0): {"items": [vd], "has_more": True, "next_offset": 12, "status_code": 0},
                ("网约车月租", 12): {"items": [vb, ve], "has_more": False, "next_offset": 24, "status_code": 0},
                ("双证办理", 12): {"items": [vf], "has_more": False, "next_offset": 24, "status_code": 0},
                ("纯电租车", 12): {"items": [vg], "has_more": False, "next_offset": 24, "status_code": 0},
                ("车队招司机", 12): {"items": [vh], "has_more": False, "next_offset": 24, "status_code": 0},
            },
            detail_map={
                v_target_low: {
                    "ok": True,
                    "aweme_id": v_target_low,
                    "desc": "随手拍搞笑段子",
                    "author": {"nickname": "目标号", "uid": "u_tl", "sec_uid": "sec_tl"},
                    "statistics": {"comment_count": 3, "digg_count": 5},
                }
            },
            comment_pages={
                (aid_scan, 0): {
                    "items": [
                        {
                            "cid": "hr_1",
                            "text": "请问成都月租多少钱？退押金靠谱吗？",
                            "ip_label": "四川",
                            "digg_count": 25,
                            "create_time": 1713001000,
                            "user": {"uid": "hu_1", "sec_uid": "hsec_1", "nickname": "川籍新手"},
                        },
                        {
                            "cid": "hr_mild",
                            "text": "请问一下",
                            "ip_label": "四川",
                            "user": {"uid": "hu_2", "sec_uid": "hsec_2", "nickname": "泛问号"},
                        },
                        {
                            "cid": "hr_low",
                            "text": "路过看看风景不错",
                            "ip_label": "四川",
                            "user": {"uid": "hu_3", "sec_uid": "hsec_3", "nickname": "路人"},
                        },
                    ],
                    "next_cursor": 20,
                    "has_more": True,
                },
                (aid_scan, 20): {
                    "items": [
                        {
                            "cid": "hr_deep",
                            "text": "新手驾照满三年，双证怎么考？求带",
                            "ip_label": "成都",
                            "digg_count": 12,
                            "create_time": 1713002000,
                            "user": {"uid": "hu_4", "sec_uid": "hsec_4", "nickname": "蓉城司机"},
                        }
                    ],
                    "next_cursor": 40,
                    "has_more": False,
                },
            },
        )

        cur_user = {"id": "u1", "role": "user", "username": "u1"}
        acct_u1 = Account(
            account_id="acc-u1", label="U1号", owner_id="u1",
            cookies={"sessionid": "s"}, sign_material={"uid": "me-u1"},
        )

        def _acct_or_409(aid=None):
            if aid and aid != "acc-u1":
                raise apimod.HTTPException(status_code=403, detail="越权")
            return acct_u1

        async def _fake_aw(aid=None):
            return paged_aw, None, _acct_or_409(aid)

        test_app = FastAPI()
        test_app.include_router(lead_router)
        noop_asyncio = types.SimpleNamespace(sleep=mock.AsyncMock())

        with mock.patch.object(apimod, "_store", lambda: self.store), \
             mock.patch.object(apimod, "_settings", lambda: sg), \
             mock.patch.object(apimod, "_state", {"llm_router": router}), \
             mock.patch.object(apimod, "_current_user", lambda _req: dict(cur_user)), \
             mock.patch.object(apimod, "_account_or_409", _acct_or_409), \
             mock.patch.object(apimod, "_aw", _fake_aw), \
             mock.patch.object(lr_mod, "asyncio", noop_asyncio), \
             TestClient(test_app) as client:

            r_c = client.post("/api/leads/campaigns", json={
                "name": "Phase2HTTP测试",
                "account_id": "acc-u1",
                "city": "成都",
                "keywords": kws,
                "source_modes": ["video_search", "video_targets"],
            })
            self.assertEqual(r_c.status_code, 200, r_c.text)
            cid = r_c.json()["campaign"]["id"]

            # 1. POST /api/leads/videos/discover multi-page cursor progression
            rp1 = client.post("/api/leads/videos/discover", json={
                "campaign_id": cid,
                "keywords": kws,
                "target_aweme_ids": [v_target_low],
                "max_keywords": 2,
                "page": 1,
                "page_size": 12,
                "min_relevance": 45,
                "sort_by": "relevance",
            })
            self.assertEqual(rp1.status_code, 200, rp1.text)
            d1 = rp1.json()
            self.assertEqual(d1["page"], 1)
            self.assertTrue(d1["has_more"])
            self.assertEqual(d1["filtered_irrelevant"], 1)
            self.assertGreaterEqual(d1["high_relevance_count"], 2)
            ids1 = [v["aweme_id"] for v in d1["videos"]]
            self.assertNotIn(v_noise["aweme_id"], ids1)
            self.assertIn(v_target_low, ids1)
            scores1 = [v["relevance_score"] for v in d1["videos"]]
            self.assertEqual(scores1, sorted(scores1, reverse=True))

            rp2 = client.post("/api/leads/videos/discover", json={
                "campaign_id": cid,
                "keywords": kws,
                "max_keywords": 2,
                "page_size": 12,
                "cursor": d1["next_cursor"],
                "min_relevance": 45,
                "sort_by": "relevance",
            })
            self.assertEqual(rp2.status_code, 200, rp2.text)
            d2 = rp2.json()
            self.assertEqual(d2["page"], 2)
            self.assertEqual(d2["keywords_tried"], ["纯电租车", "车队招司机"])
            self.assertTrue(d2["has_more"])
            ids2 = [v["aweme_id"] for v in d2["videos"]]
            self.assertTrue(set(ids1).isdisjoint(set(ids2)))

            rp3 = client.post("/api/leads/videos/discover", json={
                "campaign_id": cid,
                "keywords": kws,
                "max_keywords": 2,
                "page_size": 12,
                "cursor": d2["next_cursor"],
                "min_relevance": 45,
                "sort_by": "relevance",
            })
            self.assertEqual(rp3.status_code, 200, rp3.text)
            d3 = rp3.json()
            self.assertEqual(d3["page"], 3)
            self.assertEqual(d3["exhausted_keywords_count"], 2)
            self.assertTrue(d3["has_more"])

            rp4 = client.post("/api/leads/videos/discover", json={
                "campaign_id": cid,
                "keywords": kws,
                "max_keywords": 2,
                "page_size": 12,
                "cursor": d3["next_cursor"],
                "min_relevance": 45,
                "sort_by": "relevance",
            })
            self.assertEqual(rp4.status_code, 200, rp4.text)
            d4 = rp4.json()
            self.assertEqual(d4["page"], 4)
            self.assertEqual(d4["exhausted_keywords_count"], 4)
            self.assertFalse(d4["has_more"])
            ids3 = [v["aweme_id"] for v in d3["videos"]]
            ids4 = [v["aweme_id"] for v in d4["videos"]]
            all_ids = ids1 + ids2 + ids3 + ids4
            self.assertEqual(len(all_ids), len(set(all_ids)))

            # 2. POST /api/leads/campaigns/{cid}/scan: high-relevance filter + auto_generate_drafts + comment_cursors
            rs1 = client.post(f"/api/leads/campaigns/{cid}/scan", json={
                "selected_aweme_ids": [aid_scan],
                "video_meta": {aid_scan: {"desc": va["desc"], "author_name": "蜀道车队", "relevance_score": 88}},
                "match_mode": "all",
                "only_high_relevance": True,
                "min_relevance_score": 65,
                "auto_generate_drafts": True,
            })
            self.assertEqual(rs1.status_code, 200, rs1.text)
            s1 = rs1.json()
            self.assertEqual(s1["inserted"], 1)
            self.assertEqual(s1["high_relevance_inserted"], 1)
            self.assertEqual(s1["filtered_low_relevance"], 2)
            self.assertEqual(s1["auto_drafted"], 1)
            self.assertEqual(s1["comment_cursors"][aid_scan], {"next_cursor": 20, "has_more": True})

            rs2 = client.post(f"/api/leads/campaigns/{cid}/scan", json={
                "selected_aweme_ids": [aid_scan],
                "video_meta": {aid_scan: {"desc": va["desc"], "author_name": "蜀道车队", "relevance_score": 88}},
                "only_high_relevance": True,
                "min_relevance_score": 65,
                "comment_cursors": {aid_scan: 20},
                "auto_generate_drafts": False,
            })
            self.assertEqual(rs2.status_code, 200, rs2.text)
            s2 = rs2.json()
            self.assertEqual(s2["inserted"], 1)
            self.assertEqual(s2["auto_drafted"], 0)
            self.assertEqual(s2["comment_cursors"][aid_scan], {"next_cursor": 40, "has_more": False})
            self.assertEqual(paged_aw.comment_cursor_calls[-1], (aid_scan, 25, 20))

            # Seed 3 extra rows (including 1 legacy row without intent_tags_json/recommended_action)
            with self.store._lock:
                self.store._conn.execute(
                    "INSERT INTO lead_captures("
                    "owner_id,account_id,campaign_id,source_type,aweme_id,cid,comment_id,"
                    "peer_uid,peer_sec_uid,peer_name,peer_ip_label,comment_text,intent_score,score,created_at,updated_at"
                    ") VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        "u1", "acc-u1", cid, "video_search", aid_scan, "hr_leg_zj", "hr_leg_zj",
                        "hu_leg", "hsec_leg", "浙江老哥", "浙江", "请问押金怎么退？月租多少？", 78, 78, float(now), float(now),
                    ),
                )
                self.store._conn.execute(
                    "INSERT INTO lead_captures("
                    "owner_id,account_id,campaign_id,source_type,aweme_id,cid,comment_id,"
                    "peer_uid,peer_sec_uid,peer_name,peer_ip_label,comment_text,intent_score,score,"
                    "intent_tags_json,recommended_action,created_at,updated_at"
                    ") VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        "u1", "acc-u1", cid, "video_search", aid_scan, "hr_rep_bj", "hr_rep_bj",
                        "hu_bj", "hsec_bj", "北京司机", "北京", "纯电车型续航不错", 58, 58,
                        '["车型/充换电"]', "reply", float(now), float(now),
                    ),
                )
                self.store._conn.execute(
                    "INSERT INTO lead_captures("
                    "owner_id,account_id,campaign_id,source_type,aweme_id,cid,comment_id,"
                    "peer_uid,peer_sec_uid,peer_name,peer_ip_label,comment_text,intent_score,score,"
                    "intent_tags_json,recommended_action,created_at,updated_at"
                    ") VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        "u1", "acc-u1", cid, "video_search", aid_scan, "hr_obs_gd", "hr_obs_gd",
                        "hu_gd", "hsec_gd", "广东路人", "广东", "刷到看看", 35, 35,
                        "[]", "observe", float(now), float(now),
                    ),
                )
                self.store._conn.commit()

            # 3. GET /api/leads/items pagination (offset + limit -> total, count, offset, limit, has_more)
            ri1 = client.get(f"/api/leads/items?campaign_id={cid}&limit=2&offset=0").json()
            ri2 = client.get(f"/api/leads/items?campaign_id={cid}&limit=2&offset=2").json()
            ri3 = client.get(f"/api/leads/items?campaign_id={cid}&limit=2&offset=4").json()
            self.assertEqual((ri1["total"], ri1["count"], ri1["offset"], ri1["limit"], ri1["has_more"]), (5, 2, 0, 2, True))
            self.assertEqual((ri2["total"], ri2["count"], ri2["offset"], ri2["limit"], ri2["has_more"]), (5, 2, 2, 2, True))
            self.assertEqual((ri3["total"], ri3["count"], ri3["offset"], ri3["limit"], ri3["has_more"]), (5, 1, 4, 2, False))
            seen_cids = [x["cid"] for x in (*ri1["items"], *ri2["items"], *ri3["items"])]
            self.assertEqual(len(seen_cids), 5)
            self.assertEqual(len(set(seen_cids)), 5)

            # Verify lazy derivation on legacy row over HTTP + dm_opener + relevance_level
            leg_resp = client.get(f"/api/leads/items?campaign_id={cid}&q=浙江老哥").json()
            self.assertEqual(leg_resp["total"], 1)
            leg_it = leg_resp["items"][0]
            self.assertIn("押金/避坑", leg_it["intent_tags"])
            self.assertIn("询价/月租", leg_it["intent_tags"])
            self.assertEqual(leg_it["recommended_action"], "reply_and_dm")
            self.assertEqual(leg_it["relevance_level"], "high")
            self.assertTrue(leg_it["dm_opener"].startswith("浙江老哥你好！"))

            # Verify Phase 2 query filters: min_score, recommended_action, intent_tag, ip_filter (city->province)
            r_min = client.get(f"/api/leads/items?campaign_id={cid}&min_score=75").json()
            self.assertEqual(r_min["total"], 3)
            self.assertTrue(all(x["intent_score"] >= 75 for x in r_min["items"]))

            r_act = client.get(f"/api/leads/items?campaign_id={cid}&recommended_action=reply").json()
            self.assertEqual(r_act["total"], 1)
            self.assertEqual(r_act["items"][0]["cid"], "hr_rep_bj")

            r_tag = client.get(f"/api/leads/items?campaign_id={cid}&intent_tag=押金/避坑").json()
            self.assertEqual(r_tag["total"], 2)
            self.assertEqual({x["cid"] for x in r_tag["items"]}, {"hr_1", "hr_leg_zj"})

            r_ip = client.get(f"/api/leads/items?campaign_id={cid}&ip_filter=成都").json()
            self.assertEqual(r_ip["total"], 2)
            self.assertEqual({x["cid"] for x in r_ip["items"]}, {"hr_1", "hr_deep"})

            r_comb = client.get(
                f"/api/leads/items?campaign_id={cid}&min_score=75&recommended_action=reply_and_dm"
                "&intent_tag=押金/避坑&ip_filter=成都&limit=1&offset=0"
            ).json()
            self.assertEqual(r_comb["total"], 1)
            self.assertEqual(r_comb["count"], 1)
            self.assertFalse(r_comb["has_more"])
            self.assertEqual(r_comb["items"][0]["cid"], "hr_1")


# ====================================================================== 2. Outbound Bot Tests
class OutboundBotUnitTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ob-unit-")
        self.store = Store(os.path.join(self.tmp, "ob.db"))
        await self.store.start()
        self.sg = Settings(self.store).load()
        self.router = _FakeRouter(
            reply="放心师傅，押金写进正规合同随时可退，咱先加个微信把车况明细发您对照下？"
        )
        self._key_patch = mock.patch.object(
            ob_mod, "default_key_path", lambda: os.path.join(self.tmp, "master.key")
        )
        self._key_patch.start()
        self.svc = OutboundBotService(self.store, self.sg, lambda: self.router)

    async def asyncTearDown(self):
        self._key_patch.stop()
        await self.store.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_phone_normalization_masking_and_ssrf_guards(self):
        self.assertEqual(normalize_phone("+86 138-0013-8000"), "13800138000")
        self.assertEqual(normalize_phone(13912345678.0), "13912345678")
        self.assertEqual(normalize_phone("010-65432109"), "01065432109")
        with self.assertRaises(ValueError):
            normalize_phone("12345")
        with self.assertRaises(ValueError):
            normalize_phone("11111111111")

        self.assertEqual(mask_phone("13800138000"), "138****8000")
        self.assertEqual(mask_phone("01065432109"), "010****2109")

        self.assertEqual(detect_driver_intent("我现在车上有客跑单呢"), "busy")
        self.assertEqual(detect_driver_intent("押金会不会套路不给退"), "objection_deposit")
        self.assertEqual(detect_driver_intent("我自己有车不租"), "objection_has_car")
        self.assertEqual(detect_driver_intent("行那加个微信发来看看"), "add_wechat")
        self.assertEqual(detect_driver_intent("别再打了投诉你们"), "dnc_reject")

        with self.assertRaises(ValueError):
            validate_gateway_url("http://127.0.0.1:8080/hook", allow_private=False)
        with self.assertRaises(ValueError):
            validate_gateway_url("http://localhost:9000/hook", allow_private=False)
        with self.assertRaises(ValueError):
            validate_gateway_url("ftp://example.com/hook", allow_private=False)
        self.assertEqual(
            validate_gateway_url("https://8.8.8.8/outbound", allow_private=False),
            "https://8.8.8.8/outbound",
        )

    async def test_csv_xlsx_import_dedup_and_secret_token(self):
        # CSV import + dedup + invalid rejection
        csv_res = await self.svc.import_drivers_csv("u1", SAMPLE_DRIVERS_CSV)
        self.assertTrue(csv_res["ok"])
        self.assertGreaterEqual(csv_res["inserted"], 3)

        # Second import deduplicates the same phone numbers
        csv_dup = await self.svc.import_drivers_csv(
            "u1",
            "姓名,手机号,城市,平台,备注\n陈师傅,13800138001,成都,滴滴,新备注\n无效,123,北京,滴滴,坏号\n",
        )
        self.assertEqual(csv_dup["updated"], 1)
        self.assertEqual(csv_dup["skipped"], 1)
        self.assertEqual(len(csv_dup["errors"]), 1)

        # XLSX import via openpyxl
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.append(["司机姓名", "联系电话", "城市", "平台", "车辆情况"])
        ws.append(["赵师傅", "13700001111", "杭州", "高德打车", "需要租纯电合规车"])
        buf = io.BytesIO()
        wb.save(buf)
        xlsx_res = await self.svc.import_drivers_xlsx("u1", buf.getvalue())
        self.assertTrue(xlsx_res["ok"])
        self.assertEqual(xlsx_res["inserted"], 1)

        drivers = self.svc.list_drivers("u1", False)["items"]
        self.assertTrue(all("phone" not in d and "****" in d["phone_masked"] for d in drivers))

        # Encrypted token sealed via SecretBox and never echoed back
        with mock.patch("console.netguard.resolved_ips_ok", return_value=(True, "")):
            camp_res = await self.svc.create_campaign("u1", {
                "name": "外呼密钥测试",
                "mode": "webhook",
                "gateway_url": "https://dialer.example.com/call",
                "gateway_token": "super-secret-bearer-token-999",
            })
        camp = camp_res["item"]
        self.assertTrue(camp["has_gateway_token"])
        self.assertNotIn("super-secret-bearer-token-999", json.dumps(camp))
        camp_row_enc = self.store.query_one(
            "SELECT gateway_token_enc FROM outbound_campaigns WHERE id=?", (camp["id"],)
        )["gateway_token_enc"]
        self.assertEqual(self.svc._open_token(camp["id"], camp_row_enc), "super-secret-bearer-token-999")
        self.assertNotIn("super-secret-bearer-token-999", camp_row_enc)

        cleared = await self.svc.update_campaign("u1", False, camp["id"], {"clear_gateway_token": True})
        self.assertFalse(cleared["item"]["has_gateway_token"])

    async def test_simulator_5_stage_and_webhook_dispatch_and_turn(self):
        d1 = (await self.svc.create_driver("u1", {
            "name": "刘师傅", "phone": "13800138888", "city": "重庆", "platform": "滴滴"
        }))["item"]
        await self.svc.create_driver("u1", {
            "name": "勿扰师傅", "phone": "13800138889", "city": "重庆", "status": "dnc"
        })
        camp = (await self.svc.create_campaign("u1", {
            "name": "重庆高峰补贴",
            "mode": "simulator",
            "opening_template": OUTBOUND_PRESETS[0]["opening_template"],
            "reward_policy": OUTBOUND_PRESETS[0]["reward_policy"],
            "wechat_hook": OUTBOUND_PRESETS[0]["wechat_hook"],
            "persona_prompt": OUTBOUND_PRESETS[0]["persona_prompt"],
            "call_window_start": "09:00",
            "call_window_end": "20:00",
        }))["item"]

        # Multi-turn simulation: opening -> objection -> wechat_close
        sim = await self.svc.start_simulation("u1", camp["id"], driver_id=d1["id"])
        cid = sim["call_id"]
        self.assertEqual(sim["stage"], "opening")
        self.assertIn("刘师傅", sim["opening_text"])

        t1 = await self.svc.handle_turn("u1", cid, "押金会不会套路不退啊？")
        self.assertEqual(t1["intent"], "objection_deposit")
        self.assertEqual(t1["stage"], "objection")
        self.assertFalse(t1["hangup"])

        t2 = await self.svc.handle_turn("u1", cid, "行那你加我微信发来看看")
        self.assertEqual(t2["intent"], "add_wechat")
        self.assertEqual(t2["stage"], "wechat_close")
        self.assertEqual(t2["outcome"], "wechat_intent")
        self.assertFalse(t2["hangup"])

        t3 = await self.svc.handle_turn("u1", cid, "好的")
        self.assertEqual(t3["stage"], "farewell")
        self.assertEqual(t3["outcome"], "wechat_intent")
        self.assertTrue(t3["hangup"])

        ended = await self.svc.end_call("u1", cid, outcome="wechat_added")
        self.assertTrue(ended["ok"])

        # DNC driver update check & dispatch window gate check
        with mock.patch("console.outbound_bot._within_call_window", return_value=False):
            blocked = await self.svc.dispatch_campaign("u1", False, camp["id"], ignore_window=False)
        self.assertFalse(blocked["ok"])
        self.assertEqual(blocked["reason"], "outside_call_window")

        # Webhook dispatch with mocked httpx client (d1 already wechat_added, add d3 eligible)
        d3 = (await self.svc.create_driver("u1", {
            "name": "陈师傅", "phone": "13900139999", "city": "重庆", "platform": "高德"
        }))["item"]
        with mock.patch("console.netguard.resolved_ips_ok", return_value=(True, "")):
            await self.svc.update_campaign("u1", False, camp["id"], {
                "mode": "webhook",
                "gateway_url": "https://dialer.example.com/start",
                "gateway_token": "tok-abc",
            })

        posted = []

        class _FakeAsyncClient:
            def __init__(self, **_kw):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_a):
                return False

            async def post(self, url, json=None, headers=None):
                posted.append((url, json, headers))
                return httpx.Response(200, json={"external_call_id": "ext_call_100"})

        with mock.patch("console.netguard.resolved_ips_ok", return_value=(True, "")), \
             mock.patch("console.outbound_bot.httpx.AsyncClient", _FakeAsyncClient):
            disp = await self.svc.dispatch_campaign("u1", False, camp["id"], ignore_window=True)
        self.assertTrue(disp["ok"], disp)
        self.assertEqual(disp["dispatched"], 1)
        self.assertEqual(disp["skipped"]["dnc"], 1)
        self.assertEqual(disp["skipped"]["wechat_added"], 1)
        self.assertEqual(len(posted), 1)
        self.assertEqual(posted[0][2]["Authorization"], "Bearer tok-abc")

        # Webhook real-time turn callback + DNC auto-tagging
        wt = await self.svc.webhook_turn(
            "ext_call_100", "别打了不要再打过来", owner_id="u1", is_admin=False
        )
        self.assertTrue(wt["ok"])
        self.assertTrue(wt["hangup"])
        self.assertEqual(wt["outcome"], "dnc")

        # u2 blocked on u1's call
        with self.assertRaises(PermissionError):
            await self.svc.webhook_turn("ext_call_100", "你好", owner_id="u2", is_admin=False)

        d3_row = self.store.query_one("SELECT status FROM driver_leads WHERE id=?", (d3["id"],))
        self.assertEqual(d3_row["status"], "dnc")


class OutboundRouteTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ob-rt-")
        self.store = Store(os.path.join(self.tmp, "ob_rt.db"))
        asyncio.run(self.store.start())
        self._key_patch = mock.patch.object(
            ob_mod, "default_key_path", lambda: os.path.join(self.tmp, "master.key")
        )
        self._key_patch.start()

    def tearDown(self):
        self._key_patch.stop()
        asyncio.run(self.store.close())
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_outbound_routes_upload_sim_webhook_and_isolation(self):
        sg = Settings(self.store).load()
        router = _FakeRouter(reply="明白师傅，加我微信把明细发您一份参考。")
        svc = OutboundBotService(self.store, sg, lambda: router)
        cur_user = {"id": "u1", "role": "user", "username": "u1"}

        test_app = FastAPI()
        test_app.include_router(outbound_router)

        with mock.patch.object(apimod, "_outbound_bot", lambda: svc), \
             mock.patch.object(apimod, "_current_user", lambda _req: dict(cur_user)), \
             TestClient(test_app) as client:

            r_pre = client.get("/api/outbound/presets")
            self.assertEqual(r_pre.status_code, 200)
            self.assertEqual(len(r_pre.json()["presets"]), len(OUTBOUND_PRESETS))
            self.assertIn("realtime_asr_turn_callback", WEBHOOK_SPEC)
            self.assertIn("outbound_dispatch", WEBHOOK_SPEC)

            r_tpl = client.get("/api/outbound/drivers/template.csv")
            self.assertEqual(r_tpl.status_code, 200)
            self.assertIn("13800138001", r_tpl.text)

            # Upload XLSX file
            wb = openpyxl.Workbook()
            ws = wb.active
            ws.append(["姓名", "手机号", "城市", "平台"])
            ws.append(["周师傅", "13612345678", "南京", "T3出行"])
            buf = io.BytesIO()
            wb.save(buf)
            r_up = client.post(
                "/api/outbound/drivers/import_file",
                files={"file": ("drivers.xlsx", buf.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
            )
            self.assertEqual(r_up.status_code, 200, r_up.text)
            self.assertEqual(r_up.json()["inserted"], 1)

            r_camp = client.post("/api/outbound/campaigns", json={"name": "南京冲单奖励", "mode": "simulator"})
            self.assertEqual(r_camp.status_code, 200, r_camp.text)
            cid = r_camp.json()["item"]["id"]

            r_start = client.post("/api/outbound/sim/start", json={"campaign_id": cid})
            self.assertEqual(r_start.status_code, 200)
            call_id = r_start.json()["call_id"]

            r_turn = client.post("/api/outbound/sim/turn", json={"call_id": call_id, "driver_text": "行，发来看看"})
            self.assertEqual(r_turn.status_code, 200)
            self.assertEqual(r_turn.json()["stage"], "wechat_close")
            self.assertFalse(r_turn.json()["hangup"])

            r_bye = client.post("/api/outbound/sim/turn", json={"call_id": call_id, "driver_text": "好的"})
            self.assertEqual(r_bye.status_code, 200)
            self.assertEqual(r_bye.json()["stage"], "farewell")
            self.assertTrue(r_bye.json()["hangup"])

            r_calls = client.get("/api/outbound/calls")
            self.assertEqual(r_calls.status_code, 200)
            self.assertEqual(len(r_calls.json()["items"]), 1)

            r_stats = client.get("/api/outbound/stats")
            self.assertEqual(r_stats.status_code, 200)
            self.assertEqual(r_stats.json()["drivers"]["total"], 1)

            # Cross-tenant isolation check
            cur_user["id"] = "u2"
            self.assertEqual(client.get("/api/outbound/drivers").json()["items"], [])
            self.assertEqual(
                client.post("/api/outbound/webhook/turn", json={
                    "call_id": call_id, "driver_text": "偷看"
                }).status_code,
                403,
            )


class OfficialGrowthPluginsTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.mkdtemp(prefix="growth-plugins-")
        self.store = Store(os.path.join(self.tmp, "plug.db"))
        await self.store.start()
        self.sg = Settings(self.store).load()

    async def asyncTearDown(self):
        await self.store.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    async def test_manifests_and_plugin_host_lifecycle(self):
        repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        scopes = ["market"]
        if os.path.isdir(os.path.join(repo_root, "console", "plugins", "installed")):
            scopes.append("installed")
        for slug in ("growth-outbound-suite",):
            for scope in scopes:
                mf_path = os.path.join(repo_root, "console", "plugins", scope, slug, "manifest.json")
                self.assertTrue(os.path.isfile(mf_path), mf_path)
                with open(mf_path, encoding="utf-8") as f:
                    data = json.load(f)
                v = validate_manifest(data)
                self.assertTrue(v.ok, f"{scope}/{slug}: {v.errors}")
                self.assertEqual(v.errors, [])

        class _NoopSup:
            stats: dict = {}

            @staticmethod
            def spawn(*_a, **_k):
                return None

            @staticmethod
            async def stop_one(*_a, **_k):
                return None

            def status(self):
                return {}

            def get(self, *_a, **_k):
                return None

        install_dir = os.path.join(repo_root, "console", "plugins", "market")
        pm = PluginManager(self.store, self.sg, EventBus(), _NoopSup(), install_dir=install_dir)
        found_ids = {d.get("plugin_id") for d in pm.discover() if d.get("plugin_id")}
        self.assertIn("growth.outbound.suite", found_ids)

        for pid in ("growth.outbound.suite",):
            await pm.load(pid)
            await pm.enable(pid)
            rec = pm.get_record(pid)
            self.assertIsNotNone(rec)
            self.assertTrue(rec.enabled)
            panels_res = await pm.resolve_panels(pid)
            self.assertTrue(panels_res["ok"], panels_res)
            self.assertGreaterEqual(len(panels_res["panels"]), 1)
            for comp in panels_res["panels"][0]["components"]:
                self.assertIsNone(comp.get("error"), comp)
            await pm.disable(pid)
            self.assertFalse(pm.get_record(pid).enabled)


if __name__ == "__main__":
    unittest.main()
