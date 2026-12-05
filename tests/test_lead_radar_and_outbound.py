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
    extract_aweme_ids,
    score_comment,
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
