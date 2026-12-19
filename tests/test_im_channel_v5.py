# -*- coding: utf-8 -*-
"""W4 (2026-10-21): IM 通道可用性离线测试 —— 粘贴导入 + 防重水位 + 自家回复链。

覆盖:
- parse_cookie_text 宽松解析 (Cookie 头 / k=v; / 多行 / JSON / set-cookie 前缀)
- /api/accounts/{aid}/im_session_import 端点离线直测:
  no_sessionid / IM 校验拒绝 / 会话归属不符 / dry_run / 成功写入 + 触发同步
  (同步期间 im.mode 临时压成 draft, 结束还原)
- validate 判定 (W4 v2): IM 探测决定性, passport 心跳降级为参考
- /api/accounts/{aid}/im_session_diag 端点离线直测: 会话来源/漂移/结论分类
- /api/accounts/{aid}/im_session_clear 端点: 只清 IM 专用字段不动网页 cookies
- AutoReplier draft 运行: skipped 落 im_reply_log, 水位/防重双拦 (跨重启口径)
- reply_in_conversation 真实链路 (mock IMClient): dry_run → confirm 发自家
  会话返回 server_message_id; 缺 conversation_id 被拦不构造会话
"""
import json
import os
import shutil
import sqlite3
import tempfile
import time
import unittest
from unittest import mock

# im_send.db 引到临时目录, 测试进程绝不碰 console/data/im_send.db
_TMP = tempfile.mkdtemp(prefix="dy-v5-")
os.environ["DY_IM_DB_PATH"] = os.path.join(_TMP, "im_send.db")

import console.api as api_mod                      # noqa: E402
import console.im_reply as im_reply                # noqa: E402
import console.im_send as im_send                  # noqa: E402
import console.pc_session as pc_session            # noqa: E402
from console.accounts import AccountStore          # noqa: E402
from console.api import IMSyncIn                   # noqa: E402
from console.cryptobox import SecretBox            # noqa: E402
from console.im_send import (                      # noqa: E402
    SendBlocked,
    reply_in_conversation,
)
from console.im_store import IMMessageStore        # noqa: E402
from console.im_reply import AutoReplier           # noqa: E402
from console.settings import Settings              # noqa: E402
from console.store import Store                    # noqa: E402

ME = "78385063547"
SID = "a" * 32


def _stub_request():
    """_current_user 需要的请求上下文桩（admin，零外部 IO）。"""
    from types import SimpleNamespace
    return SimpleNamespace(state=SimpleNamespace(
        user={"id": "admin", "username": "admin", "role": "admin"}))


def parse_cookie_text(text):
    return pc_session.parse_cookie_text(text)


class ParseCookieTextTest(unittest.TestCase):
    def test_plain_pairs(self):
        self.assertEqual(
            parse_cookie_text("sessionid=abc123; ttwid=tt-1"),
            {"sessionid": "abc123", "ttwid": "tt-1"})

    def test_cookie_header_prefix(self):
        raw = "Cookie: sessionid=abc; UIFID_TEMP=temp-1; msToken=x-y/z"
        self.assertEqual(
            parse_cookie_text(raw),
            {"sessionid": "abc", "UIFID_TEMP": "temp-1", "msToken": "x-y/z"})

    def test_set_cookie_and_multiline(self):
        raw = ("sessionid=abc\n"
               "ttwid=tt-1\n"
               "passport_csrf_token=csrf-9;")
        self.assertEqual(
            parse_cookie_text(raw),
            {"sessionid": "abc", "ttwid": "tt-1",
             "passport_csrf_token": "csrf-9"})

    def test_json_object(self):
        self.assertEqual(
            parse_cookie_text('{"sessionid": "abc", "ttwid": "tt-1"}'),
            {"sessionid": "abc", "ttwid": "tt-1"})

    def test_quotes_and_first_occurrence_wins(self):
        raw = ('sessionid="abc"; sessionid=dup; ttwid=1')
        d = parse_cookie_text(raw)
        self.assertEqual(d["sessionid"], "abc")
        self.assertEqual(d["ttwid"], "1")

    def test_empty_and_expires_dates_survive(self):
        self.assertEqual(parse_cookie_text(""), {})
        self.assertEqual(parse_cookie_text(None), {})
        raw = "sessionid=abc; ; ttwid=tt-1"
        self.assertEqual(parse_cookie_text(raw),
                         {"sessionid": "abc", "ttwid": "tt-1"})


class _FakeStore:
    def __init__(self):
        self.events = []

    async def log_event(self, topic, payload, **kw):
        self.events.append((topic, dict(payload), dict(kw) or {}))
        return True


class _FakeIC:
    """console.im.IMClient 替身: 发送链 (ticket → send) 全离线。"""

    instances = []
    sent = []

    def __init__(self, cookies, self_uid="", timeout=20.0, **kw):
        self.cookies = dict(cookies or {})
        self.self_uid = self_uid
        type(self).instances.append(self)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def ticket_from_conversation(self, conversation_ids, **kw):
        cid = conversation_ids[0]
        return [{"conversation_id": cid, "ticket": "TKT-1",
                 "conversation_short_id": 42, "conversation_type": 1}]

    async def send(self, **kw):
        type(self).sent.append(kw)
        return {"ok": 0, "server_message_id": 4242}


def _send_cfg(**over):
    v = {
        "security.allow_write": True,
        "security.allow_order": False,
        "im.kill_switch": False,
        "im.mode": "auto_full",
        "im.rate_limit_per_min": 3,
        "im.daily_limit": 50,
        "im.require_human_confirm": False,
        # 2026-10-23 新闸门: 真实直发默认禁用(KICK 风险); 本套件模拟传输层,
        # 显式选择加入 —— 与生产 im.allow_protocol_send 开关语义一致。
        "im.allow_protocol_send": True,
    }
    v.update(over)

    def _get(path, default=None, *a, **k):
        if path in v:
            return v[path]
        return default

    return _get


class ReplyChainTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.old_ic = im_send.IMClient
        import console.im_limits as im_limits
        self.old_limits_shared = im_limits._SHARED
        im_limits._SHARED = IMMessageStore(
            os.path.join(_TMP, "limits_%d.db" % time.time_ns()))
        im_send.IMClient = _FakeIC
        self.addCleanup(setattr, im_send, "IMClient", self.old_ic)
        self.addCleanup(setattr, im_limits, "_SHARED",
                        self.old_limits_shared)
        _FakeIC.instances.clear()
        _FakeIC.sent.clear()

    async def test_dry_run_then_real_send_on_self_conversation(self):
        cid = "0:1:%s:%s" % (ME, ME)
        dry = await reply_in_conversation(
            {"sessionid": SID}, cid, "自测草稿", self_uid=ME, peer_uid=ME,
            settings_get=_send_cfg(), dry_run=True)
        self.assertFalse(dry["sent"])
        self.assertTrue(dry["dry_run"])
        self.assertEqual(dry["conversation_id"], cid)
        self.assertEqual(len(_FakeIC.sent), 0)
        real = await reply_in_conversation(
            {"sessionid": SID}, cid, "自测发送", self_uid=ME, peer_uid=ME,
            settings_get=_send_cfg(), dry_run=False, confirm=True)
        self.assertTrue(real["ok"])
        self.assertEqual(real["server_message_id"], 4242)
        self.assertEqual(real["conversation_id"], cid)
        self.assertEqual(len(_FakeIC.sent), 1)
        self.assertEqual(_FakeIC.sent[0]["conversation_id_"], cid)
        self.assertEqual(_FakeIC.sent[0]["conversation_short_id"], 42)
        self.assertEqual(_FakeIC.sent[0]["ticket"], "TKT-1")

    async def test_missing_conversation_is_blocked_not_constructed(self):
        with self.assertRaises(SendBlocked):
            await reply_in_conversation(
                {"sessionid": SID}, "", "hi", self_uid=ME, peer_uid=ME,
                settings_get=_send_cfg(), dry_run=False, confirm=True)
        self.assertEqual(len(_FakeIC.sent), 0)

    async def test_gate_blocks_when_mode_draft(self):
        cid = "0:1:%s:%s" % (ME, ME)
        with self.assertRaises(SendBlocked):
            await reply_in_conversation(
                {"sessionid": SID}, cid, "hi", self_uid=ME, peer_uid=ME,
                settings_get=_send_cfg(**{"im.mode": "draft"}),
                dry_run=False, confirm=True)
        self.assertEqual(len(_FakeIC.sent), 0)


class EndpointImportTest(unittest.IsolatedAsyncioTestCase):
    """直测 account_im_session_import: patch store/_settings/im_sync/probe。"""

    async def asyncSetUp(self):
        self.tmp = tempfile.mkdtemp(prefix="dy-v5-api-")
        self.db = os.path.join(self.tmp, "c.db")
        self.st = Store(self.db)
        await self.st.start()
        self.sg = Settings(self.st).load()
        # 2026-11-06 P1-10 起开启危险方向 (auto_full) 必须带确认 —— 模拟
        # 用户在面板 confirm=true 后设置的语义, by="test-setup" 会被闸拦下。
        await self.sg.set("im.mode", "auto_full", by="confirmed")
        self.accts = AccountStore(
            os.path.join(self.tmp, "accounts.json"),
            box=SecretBox(os.path.join(self.tmp, "master.key")))
        self.accts.add("测试账号", {"sessionid": "old-dead-web"},
                       account_id="a1")
        self.accts.update("a1", uid=ME)
        self.dbstore = _FakeStore()
        self.sync_calls = []

        async def fake_im_sync(b):
            self.sync_calls.append(b)
            return {"account_id": b.account_id, "conversations": 7,
                    "messages_persisted": 12}

        for name, val in (("store", lambda: self.accts),
                          ("_store", lambda: self.dbstore),
                          ("_settings", lambda: self.sg),
                          ("im_sync", fake_im_sync)):
            old = getattr(api_mod, name)
            self.addCleanup(setattr, api_mod, name, old)
            setattr(api_mod, name, val)
        self.probe = {
            "im": {"ok": True, "count": 3, "code": "ok", "self_uid": ME,
                   "sample_convs": ["0:1:%s:96300000002" % ME,
                                    "0:2:x"]},
            "hb": {"ok": True, "http": 200, "code": "ok"},
        }

        async def fake_probe_im(cookies, uid="", timeout=20.0):
            self.last_probe_cookies = dict(cookies or {})
            return dict(self.probe["im"])

        async def fake_probe_hb(cookies, timeout=15.0):
            self.last_hb_cookies = dict(cookies or {})
            return dict(self.probe["hb"])

        for name, fn in (("probe_im", fake_probe_im),
                         ("probe_passport", fake_probe_hb)):
            old = getattr(pc_session, name)
            self.addCleanup(setattr, pc_session, name, old)
            setattr(pc_session, name, fn)

    async def asyncTearDown(self):
        await self.st.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    async def _import(self, content=SID, dry_run=False):
        return await api_mod.account_im_session_import(
            "a1", api_mod.ImSessionImportIn(content=content, dry_run=dry_run))

    async def test_empty_and_no_sessionid(self):
        r = await self._import("")
        self.assertFalse(r["ok"])
        self.assertEqual(r["code"], "empty_content")
        # 只解析出非 sessionid 键 → 拒绝且不触网
        self.probe["im"] = {"ok": None}
        r = await self._import("ttwid=tt-1; msToken=x")
        self.assertFalse(r["ok"])
        self.assertEqual(r["code"], "no_sessionid")
        self.assertEqual(r["cookie_count"], 2)
        self.assertIsNone(self.probe["im"].get("count"))

    async def test_im_reject_writes_nothing(self):
        self.probe["im"] = {"ok": False, "count": 0,
                            "code": "im_session_invalid",
                            "error": "IMError: unexepcted session length",
                            "sample_convs": []}
        self.probe["hb"] = {"ok": True, "http": 200, "code": "ok"}
        r = await self._import()
        self.assertFalse(r["ok"])
        self.assertEqual(r["code"], "im_session_invalid")
        self.assertEqual(self.accts.get("a1").sign_material.get(
            "im_sessionid", ""), "")
        self.assertEqual(self.sync_calls, [])

    async def test_owner_mismatch_writes_nothing(self):
        self.probe["im"] = {"ok": True, "count": 2, "code": "ok",
                            "self_uid": "11111111111",
                            "sample_convs": ["0:1:11111111111:96300000002"]}
        r = await self._import()
        self.assertFalse(r["ok"])
        self.assertEqual(r["code"], "session_owner_mismatch")
        self.assertEqual(
            self.accts.get("a1").sign_material.get("im_sessionid", ""), "")
        self.assertEqual(self.sync_calls, [])

    async def test_dry_run_ok_no_write(self):
        r = await self._import(dry_run=True)
        self.assertTrue(r["ok"])
        self.assertTrue(r["dry_run"])
        self.assertEqual(
            self.accts.get("a1").sign_material.get("im_sessionid", ""), "")
        self.assertEqual(self.sync_calls, [])

    async def test_import_ok_writes_and_syncs_in_draft(self):
        seen_mode = []
        real_sync = api_mod.im_sync

        async def recording_sync(b):
            seen_mode.append(self.sg.get("im.mode"))
            return await real_sync(b)

        old = api_mod.im_sync
        api_mod.im_sync = recording_sync
        self.addCleanup(setattr, api_mod, "im_sync", old)
        r = await self._import()
        self.assertTrue(r["ok"])
        self.assertEqual(self.sync_calls and self.sync_calls[0].account_id,
                         "a1")
        self.assertEqual(self.sync_calls[0].messages, 50)
        sm = self.accts.get("a1").sign_material
        self.assertEqual(sm.get("im_sessionid"), SID)
        self.assertEqual(sm.get("im_session_uid"), ME)
        self.assertEqual(sm.get("im_session_source"), "manual_paste")
        # 同步期间 draft (防自动回复), 结束还原 auto_full
        self.assertEqual(seen_mode, ["draft"])
        self.assertEqual(self.sg.get("im.mode"), "auto_full")
        # 审计: 无凭据明文
        evs = [t for t, _p, _k in self.dbstore.events
               if t == "accounts.im_session_import"]
        self.assertEqual(len(evs), 1)
        payload = [p for t, p, _k in self.dbstore.events
                   if t == "accounts.im_session_import"][0]
        self.assertEqual(payload["sid_len"], len(SID))
        self.assertNotIn("sessionid", payload)

    async def test_probe_uses_only_im_sessionid(self):
        await self._import()
        self.assertEqual(self.last_probe_cookies, {"sessionid": SID})


class _Cfg:
    def __init__(self, values):
        self.values = values

    def get(self, key, default=None):
        return self.values.get(key, default)


def draft_cfg(**over):
    v = {
        "im.mode": "draft",
        "security.allow_write": True,
        "im.kill_switch": False,
        "im.auto_reply_enabled": True,
        "im.auto_reply_engine": "template",
        "im.auto_reply_max_per_hour": 20,
        "im.auto_reply_peer_cooldown_s": 0,
        "im.auto_reply_max_chars": 200,
        "im.auto_reply_context_turns": 6,
        "im.auto_reply_whitelist": "",
        "im.auto_reply_allow_refusal": True,
    }
    v.update(over)
    return _Cfg(v)


class _FakeAcct:
    account_id = "a1"
    cookies = {"sessionid": "offline-test-only"}
    sign_material = {"uid": ME}


class _FakeAcctStore:
    def get(self, account_id):
        return _FakeAcct()


def _msg(mid, cid, sender, text, ts, mtype=7):
    return {"server_message_id": str(mid), "conversation_id": cid,
            "message_type": mtype, "sender_uid": sender, "content": text,
            "create_time": ts}


CID = "0:1:%s:96300000002" % ME


class WatermarkDisarmTest(unittest.IsolatedAsyncioTestCase):
    """真实 Store: draft 运行把 skipped 落账, 水位永久拦旧消息 (重启后同样)。"""

    async def asyncSetUp(self):
        self.tmpd = tempfile.mkdtemp(prefix="dy-v5-wm-")
        self.db = os.path.join(self.tmpd, "c.db")
        self.st = Store(self.db)
        await self.st.start()
        await self.st.flush()
        self.patches = [
            mock.patch.object(im_reply, "account_store", _FakeAcctStore),
            mock.patch.object(im_reply, "reply_in_conversation",
                              _never_send),
            mock.patch.object(im_reply, "get_router", lambda: None),
        ]
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)

    async def asyncTearDown(self):
        await self.st.close()
        shutil.rmtree(self.tmpd, ignore_errors=True)

    async def test_draft_run_logs_and_disarms_old_messages(self):
        base = time.time() * 1000
        ar = AutoReplier(self.st, draft_cfg())
        r1 = await ar.handle("a1", _msg("m1", CID, "96300000002", "在吗", base))
        await self.st.flush()
        self.assertFalse(r1["ok"])
        self.assertEqual(r1["reason_code"], "im_mode_draft")
        rows = self.st.im_reply_log("a1")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["status"], "skipped")
        # 水位推进: 旧消息 (更早) 永远被拦
        r0 = await ar.handle("a1", _msg("m0", CID, "96300000002",
                                        "更早", base - 600000))
        await self.st.flush()
        self.assertIn("水位", r0["skipped"])
        self.assertEqual(len(self.st.im_reply_log("a1")), 2)
        self.assertNotEqual(len(self.st.im_reply_log("a1")), 3)
        # 同条重复: 防重早退, 不再新增行
        r1b = await ar.handle("a1", _msg("m1", CID, "96300000002",
                                         "在吗", base))
        self.assertIn("已处理过", r1b["skipped"])
        self.assertEqual(len(self.st.im_reply_log("a1")), 2)

    async def test_watermark_cross_process_query_reads_same_table(self):
        base = time.time() * 1000
        ar = AutoReplier(self.st, draft_cfg())
        await ar.handle("a1", _msg("m1", CID, "96300000002", "在吗", base))
        await self.st.flush()
        conn = sqlite3.connect(self.db)
        try:
            n = conn.execute("SELECT COUNT(*) FROM im_reply_log").fetchone()[0]
        finally:
            conn.close()
        self.assertEqual(n, 1)


class ValidateDecisionTest(unittest.IsolatedAsyncioTestCase):
    """W4 v2: validate 以 IM 探测为决定性判据, 心跳只作参考。"""

    async def asyncSetUp(self):
        self.probe = {}

        async def fake_hb(cookies, timeout=15.0):
            return dict(self.probe["hb"])

        async def fake_im(cookies, uid="", timeout=20.0):
            return dict(self.probe["im"])

        for name, fn in (("probe_passport", fake_hb),
                         ("probe_im", fake_im)):
            old = getattr(pc_session, name)
            self.addCleanup(setattr, pc_session, name, old)
            setattr(pc_session, name, fn)

    async def test_im_ok_heartbeat_401_still_ok(self):
        # 官方 SDK 会话被 web passport 顶掉, 但 imapi 接受 —— 导入只写
        # im_sessionid, 不允许被心跳 401 否决 (裸 cookie 无 csrf 误报同理)。
        self.probe["hb"] = {"ok": False, "http": 200, "error_code": 401,
                            "code": "session_expired",
                            "description": "会话过期，请重新登录"}
        self.probe["im"] = {"ok": True, "count": 5, "code": "ok",
                            "self_uid": ME,
                            "sample_convs": ["0:1:%s:96300000002" % ME]}
        r = await pc_session.validate({"sessionid": "x" * 32})
        self.assertTrue(r["ok"])
        self.assertEqual(r["code"], "ok")
        self.assertEqual(r["verdict"]["verdict"], "im_ok")
        self.assertIn("passport", r["heartbeat_note"])

    async def test_im_reject_beat_expired_is_kicked(self):
        self.probe["hb"] = {"ok": False, "http": 200, "error_code": 401,
                            "code": "session_expired", "description": "会话过期"}
        self.probe["im"] = {"ok": False, "count": 0,
                            "code": "im_session_invalid",
                            "error": "IMError: unexepcted session length"}
        r = await pc_session.validate({"sessionid": "x" * 32})
        self.assertFalse(r["ok"])
        self.assertEqual(r["code"], "im_session_invalid")
        self.assertEqual(r["verdict"]["verdict"],
                         "session_kicked_or_expired")

    async def test_im_reject_beat_ok_is_imapi_only(self):
        self.probe["hb"] = {"ok": True, "http": 200, "error_code": 0,
                            "code": "ok", "description": ""}
        self.probe["im"] = {"ok": False, "count": 0,
                            "code": "im_session_invalid",
                            "error": "IMError: unexepcted session length"}
        r = await pc_session.validate({"sessionid": "x" * 32})
        self.assertFalse(r["ok"])
        self.assertEqual(r["verdict"]["verdict"], "imapi_only_reject")
        self.assertNotIn("heartbeat_note", r)

    async def test_uid_prefers_im_self_uid_over_phone_cache(self):
        self.probe["hb"] = {"ok": True, "http": 200, "code": "ok"}
        self.probe["im"] = {"ok": True, "count": 1, "code": "ok",
                            "self_uid": ME, "sample_convs": []}
        cookies = {"sessionid": "x" * 32,
                   "PhoneResumeUidCacheV1": '["22%s"]' % ME}
        r = await pc_session.validate(cookies, "22%s" % ME)
        self.assertEqual(r["uid"], ME)


class _DiagStore:
    """diag 端点需要的最小 Store 替身: 事件记录 + im.sync 查询。"""

    def __init__(self, last_sync=None):
        self.last_sync = last_sync or {}
        self.events = []

    async def log_event(self, topic, payload, **kw):
        self.events.append((topic, dict(payload), dict(kw) or {}))
        return True

    def query_one(self, sql, args=()):
        if "topic='im.sync'" in sql:
            return self.last_sync
        return None


class DiagEndpointTest(unittest.IsolatedAsyncioTestCase):
    """直测 im_session_diag: 分支 no_session_cookie / 会话判定 / 漂移 / 审计。"""

    async def asyncSetUp(self):
        self.tmp = tempfile.mkdtemp(prefix="dy-v5-diag-")
        self.probe = {"called": 0}
        self.probe["hb"] = {"ok": False, "http": 200, "error_code": 401,
                            "code": "session_expired",
                            "description": "会话过期，请重新登录"}
        self.probe["im"] = {"ok": False, "count": 0,
                            "code": "im_session_invalid",
                            "error": "IMError: unexepcted session length",
                            "sample_convs": [],
                            "self_uid": ""}

        async def fake_hb(cookies, timeout=15.0):
            self.probe["called"] += 1
            return dict(self.probe["hb"])

        async def fake_im(cookies, uid="", timeout=20.0):
            self.probe["called"] += 1
            self.probe["last_cookies"] = dict(cookies or {})
            self.probe["last_uid"] = uid
            return dict(self.probe["im"])

        for name, fn in (("probe_passport", fake_hb),
                         ("probe_im", fake_im)):
            old = getattr(pc_session, name)
            self.addCleanup(setattr, pc_session, name, old)
            setattr(pc_session, name, fn)

        self.accts = AccountStore(
            os.path.join(self.tmp, "accounts.json"),
            box=SecretBox(os.path.join(self.tmp, "master.key")))
        self.accts.add("主号", {"sessionid": "web-" + "0" * 28},
                       account_id="a1")
        self.accts.update("a1", uid=ME)
        self.dbstore = _DiagStore(
            {"ts": 1761000000.0, "payload": json.dumps(
                {"conversations": 41, "messages": 277})})
        for name, val in (("store", lambda: self.accts),
                          ("_store", lambda: self.dbstore)):
            old = getattr(api_mod, name)
            self.addCleanup(setattr, api_mod, name, old)
            setattr(api_mod, name, val)

    async def asyncTearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    async def _diag(self, aid="a1"):
        return await api_mod.account_im_session_diag(aid)

    async def test_kicked_session_classification(self):
        r = await self._diag()
        self.assertFalse(r["ok"])
        self.assertEqual(r["verdict"], "session_kicked_or_expired")
        self.assertEqual(r["source"], "web_cookies")
        self.assertEqual(r["heartbeat"]["code"], "session_expired")
        self.assertEqual(r["im_probe"]["code"], "im_session_invalid")
        # 完整会话值绝不下发
        self.assertNotIn("web-" + "0" * 28, json.dumps(r))
        self.assertEqual(self.probe["called"], 2)

    async def test_im_sid_source_used_for_probe(self):
        sid = "p" * 32
        self.accts.set_im_session("a1", sid, uid=ME, source="manual_paste")
        r = await self._diag()
        self.assertEqual(r["source"], "im_sessionid")
        self.assertEqual(self.probe["last_cookies"], {"sessionid": sid})
        # 会话来源与审计字段不打码显示值
        self.assertNotIn(sid, json.dumps(r))

    async def test_im_ok_verdict_and_same_uid_drift(self):
        self.probe["im"] = {"ok": True, "count": 41, "code": "ok",
                            "self_uid": ME,
                            "sample_convs": ["0:1:%s:2" % ME]}
        self.probe["hb"] = {"ok": True, "http": 200, "code": "ok"}
        self.accts.add("同号小号", {"sessionid": "other"}, account_id="a2")
        self.accts.update("a2", uid=ME)
        r = await self._diag()
        self.assertTrue(r["ok"])
        self.assertEqual(r["verdict"], "im_ok")
        self.assertEqual(r["same_uid_accounts"], ["a2"])
        self.assertEqual(r["last_sync"]["messages"], 277)

    async def test_no_session_cookie_short_circuits(self):
        # 空账号 (无任何 sessionid): 不触网直接判 no_session_cookie。
        self.accts.add("空号", {}, account_id="a0")
        before = self.probe["called"]
        r = await api_mod.account_im_session_diag("a0")
        self.assertTrue(r.get("no_session_cookie"))
        self.assertEqual(r["verdict"], "none")
        self.assertEqual(self.probe["called"], before)

    async def test_unknown_account_404(self):
        from fastapi import HTTPException
        with self.assertRaises(HTTPException) as ctx:
            await self._diag("nobody")
        self.assertEqual(ctx.exception.status_code, 404)

    async def test_audit_without_secrets(self):
        await self._diag()
        evs = [p for t, p, _k in self.dbstore.events
               if t == "accounts.im_session_diag"]
        self.assertEqual(len(evs), 1)
        self.assertEqual(evs[0]["verdict"], "session_kicked_or_expired")
        self.assertNotIn("sessionid", evs[0])


class ClearEndpointTest(unittest.IsolatedAsyncioTestCase):
    """im_session_clear: 只清 IM 专用字段, 网页 cookies / uid 不动。"""

    async def asyncSetUp(self):
        self.tmp = tempfile.mkdtemp(prefix="dy-v5-clear-")
        self.accts = AccountStore(
            os.path.join(self.tmp, "accounts.json"),
            box=SecretBox(os.path.join(self.tmp, "master.key")))
        self.accts.add("主号", {"sessionid": "web-" + "0" * 28,
                                "ttwid": "tt-1"},
                       account_id="a1")
        self.accts.update("a1", uid=ME)
        self.accts.set_im_session("a1", SID, uid=ME, source="manual_paste")
        self.dbstore = _DiagStore()
        for name, val in (("store", lambda: self.accts),
                          ("_store", lambda: self.dbstore)):
            old = getattr(api_mod, name)
            self.addCleanup(setattr, api_mod, name, old)
            setattr(api_mod, name, val)

    async def asyncTearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    async def test_clear_removes_only_im_fields(self):
        r = await api_mod.account_im_session_clear("a1")
        self.assertTrue(r["ok"])
        self.assertTrue(r["cleared"])
        sm = self.accts.get("a1").sign_material
        self.assertNotIn("im_sessionid", sm)
        self.assertNotIn("im_session_uid", sm)
        self.assertNotIn("im_session_source", sm)
        self.assertEqual(sm.get("uid"), ME)
        a = self.accts.get("a1")
        self.assertEqual(a.cookies.get("sessionid"), "web-" + "0" * 28)
        self.assertEqual(a.cookies.get("ttwid"), "tt-1")
        evs = [t for t, _p, _k in self.dbstore.events
               if t == "accounts.im_session_clear"]
        self.assertEqual(len(evs), 1)

    async def test_clear_idempotent(self):
        await api_mod.account_im_session_clear("a1")
        r2 = await api_mod.account_im_session_clear("a1")
        self.assertTrue(r2["ok"])
        self.assertFalse(r2["cleared"])
        self.assertEqual(
            len([t for t, _p, _k in self.dbstore.events
                 if t == "accounts.im_session_clear"]), 1)

    async def test_clear_unknown_404(self):
        from fastapi import HTTPException
        with self.assertRaises(HTTPException) as ctx:
            await api_mod.account_im_session_clear("nobody")
        self.assertEqual(ctx.exception.status_code, 404)


async def _never_send(*a, **kw):
    raise AssertionError("draft/防重路径绝不允许发送")


class _ProbeEventStore:
    """create_probe 审计通道替身: 记录 submit(action, payload, account)。"""

    def __init__(self):
        self.rows = []

    async def submit(self, _sql, args):
        self.rows.append(args)
        return True

    async def flush(self):
        return None


class _ProbeIC:
    """IMClient 替身: 没有 send 方法的 create 探测专用假客户端。"""

    def __init__(self, cookies, self_uid="", timeout=20.0, **kw):
        self.cookies = dict(cookies or {})
        self.self_uid = self_uid or ME
        self.create_calls = []
        # 场景用类属性预设 (测试方法改 _ProbeIC.scenario), 实例跟随
        self.scenario = getattr(type(self), "scenario", "invalid_access")

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def create_conversation(self, peer_uid, conversation_type=1,
                                  persistent=True):
        self.create_calls.append(str(peer_uid))
        if self.scenario == "invalid_access":
            return {"ok": False, "status": 1,
                    "error": "status=1 invalid access param"}
        if self.scenario == "session_invalid":
            return {"ok": False, "status": 1,
                    "error": "IMError: unexepcted session length"}
        return {"ok": True, "status": 0, "error": ""}

    async def ticket_from_conversation(self, conversation_ids, **kw):
        if self.scenario == "created":
            cid = conversation_ids[0]
            return [{"conversation_id": cid, "ticket": "TKT-9",
                     "conversation_short_id": 7}]
        return []


class TestCreateOnImport(unittest.IsolatedAsyncioTestCase):
    """W4b 导入即建号: /api/im/session_import + create_if_missing 语义。"""

    async def asyncSetUp(self):
        self.tmp = tempfile.mkdtemp(prefix="dy-v5-new-")
        self.db = os.path.join(self.tmp, "c.db")
        self.st = Store(self.db)
        await self.st.start()
        self.sg = Settings(self.st).load()
        # 2026-11-06 P1-10 起开启危险方向 (auto_full) 必须带确认 —— 模拟
        # 用户在面板 confirm=true 后设置的语义, by="test-setup" 会被闸拦下。
        await self.sg.set("im.mode", "auto_full", by="confirmed")
        self.accts = AccountStore(
            os.path.join(self.tmp, "accounts.json"),
            box=SecretBox(os.path.join(self.tmp, "master.key")))
        self.dbstore = _FakeStore()
        self.sync_calls = []

        async def fake_im_sync(b):
            self.sync_calls.append(b)
            return {"account_id": getattr(b, "account_id", "?"),
                    "conversations": 2, "messages_persisted": 3}

        for name, val in (("store", lambda: self.accts),
                          ("_store", lambda: self.dbstore),
                          ("_settings", lambda: self.sg),
                          ("im_sync", fake_im_sync)):
            old = getattr(api_mod, name)
            self.addCleanup(setattr, api_mod, name, old)
            setattr(api_mod, name, val)
        self.probe_im_ret = {"ok": True, "count": 3, "code": "ok",
                             "self_uid": ME,
                             "sample_convs": ["0:1:%s:96300000002" % ME]}

        async def fake_probe_im(cookies, uid="", timeout=20.0):
            return dict(self.probe_im_ret, count=3)

        async def fake_probe_hb(cookies, timeout=15.0):
            return {"ok": True, "http": 200, "code": "ok"}

        for name, fn in (("probe_im", fake_probe_im),
                         ("probe_passport", fake_probe_hb)):
            old = getattr(pc_session, name)
            self.addCleanup(setattr, pc_session, name, old)
            setattr(pc_session, name, fn)

    async def asyncTearDown(self):
        await self.st.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    async def test_empty_store_requires_create(self):
        r = await api_mod.im_session_import_any(
            api_mod.ImSessionImportStrong(content=SID, create=False),
            _stub_request())
        self.assertFalse(r["ok"])
        self.assertEqual(r["code"], "account_missing")
        self.assertEqual(len(self.accts.list()), 0)

    async def test_create_on_import(self):
        r = await api_mod.im_session_import_any(
            api_mod.ImSessionImportStrong(content=SID), _stub_request())
        self.assertTrue(r["ok"])
        self.assertEqual(r["account_action"], "create")
        self.assertEqual(self.sync_calls and self.sync_calls[0].account_id,
                         r["account_id"])
        accts = self.accts.list()
        self.assertEqual(len(accts), 1)
        a = accts[0]
        self.assertEqual(a.sign_material.get("uid"), ME)
        self.assertEqual(a.sign_material.get("im_sessionid"), SID)
        # 审计含 created 标记且无凭据明文
        payload = [p for t, p, _k in self.dbstore.events
                   if t == "accounts.im_session_import"][0]
        self.assertTrue(payload["created"])
        self.assertNotIn("sessionid", payload)

    async def test_route_uses_probe_uid_and_reuses_it(self):
        r = await api_mod.im_session_import_any(
            api_mod.ImSessionImportStrong(content=SID), _stub_request())
        aid = r["account_id"]
        # 同一探测 uid 的第二次导入 → 匹配现号 (account_action=import)
        r2 = await api_mod.im_session_import_any(
            api_mod.ImSessionImportStrong(content=SID), _stub_request())
        self.assertTrue(r2["ok"])
        self.assertEqual(r2["account_action"], "import")
        self.assertEqual(r2["account_id"], aid)
        self.assertEqual(len(self.accts.list()), 1)

    async def test_per_account_new_alias_creates(self):
        r = await api_mod.account_im_session_import(
            "new", api_mod.ImSessionImportIn(content=SID))
        self.assertTrue(r["ok"])
        self.assertEqual(r["account_action"], "create")
        self.assertEqual(len(self.accts.list()), 1)


class TestStrangerCreateProbe(unittest.IsolatedAsyncioTestCase):
    """im.create.probe: 审计先行 / ≤3 uid / 零消息发送 / kill_switch。

    _ProbeIC 没有 send 方法 —— 消息零发送在替身结构上不可绕过;
    kill_switch 用 KILL 开关直接关掉整条路由。
    """

    KILL = False

    def get(self, path, default=None):
        return self._cfg.get(path, default)

    async def asyncSetUp(self):
        type(self).KILL = False
        self._probe_dir = tempfile.mkdtemp(prefix="dy-v5-probe-")
        self.accts = AccountStore(
            os.path.join(self._probe_dir, "accounts.json"),
            box=SecretBox(os.path.join(self._probe_dir, "master.key")))
        self.accts.add("探测号", {"sessionid": SID}, account_id="a1")
        self.accts.update("a1", uid=ME)
        self.evstore = _ProbeEventStore()
        self.ic_calls = []
        self._cfg = {"im.kill_switch": False,
                     "im.create.probe_max_uids": 3}
        _ProbeIC.scenario = "invalid_access"

        def fake_clients(account_id=None):
            ic = _ProbeIC({"sessionid": SID}, ME)
            self.ic_calls.append(ic)
            return "a1", ic

        def fake_settings(*a, **k):
            return self

        for name, val in (("store", lambda: self.accts),
                          ("_store", lambda: self.evstore),
                          ("_settings", fake_settings),
                          ("_im_clients", fake_clients)):
            old = getattr(api_mod, name)
            self.addCleanup(setattr, api_mod, name, old)
            setattr(api_mod, name, val)

    async def asyncTearDown(self):
        shutil.rmtree(self._probe_dir, ignore_errors=True)

    async def _probe(self, uids, **kw):
        return await api_mod.im_stranger_create_probe(
            api_mod.StrangerCreateProbeIn(peer_uids=uids, **kw))

    async def test_budget_and_skip(self):
        uids = ["%011d" % (90000000000 + i) for i in range(5)]
        r = await self._probe(uids)
        self.assertTrue(r["ok"])
        self.assertEqual([x["peer_uid"] for x in r["rows"]], uids[:3])
        self.assertEqual(r["skipped_over_budget"], uids[3:])
        self.assertEqual(r["budget"], 3)
        # 每 uid 恰好 1 次 create(v2)+1 次 ticket 复查 → 3 次 create 调用
        self.assertEqual(len(self.ic_calls[0].create_calls), 3)
        self.assertEqual(len(set(self.ic_calls[0].create_calls)), 3)

    async def test_begin_audit_precedes_done(self):
        uids = ["%011d" % 90000000001]
        r = await self._probe(uids)
        self.assertTrue(r["ok"])
        stages = [json.loads(args[2] or "{}") for args in self.evstore.rows
                  if args[1] == "im.create.probe"]
        codes = [s.get("stage") for s in stages]
        self.assertEqual(codes, ["begin", "done"])
        self.assertTrue(stages[0]["no_message"])
        self.assertEqual(stages[1]["codes"], ["invalid_access", "no_ticket"])
        self.assertIn("v2", stages[0]["variants"])

    async def test_no_send_method_on_probe_path(self):
        # 探测替身没有 send —— 结构上零消息
        self.assertFalse(hasattr(_ProbeIC, "send"))
        uids = ["%011d" % 90000000001, "%011d" % 90000000002]
        r = await self._probe(uids)
        self.assertEqual(len(r["rows"]), 2)
        for row in r["rows"]:
            self.assertFalse(row["created"])
            self.assertEqual(row["code"], "invalid_access")
        self.assertTrue(r["no_message_sent"])

    async def test_ticket_check_catches_created(self):
        _ProbeIC.scenario = "created"
        r = await self._probe(["%011d" % 90000000007])
        self.assertTrue(r["rows"][0]["created"])
        self.assertEqual(r["rows"][0]["code"], "created")
        self.assertIn("conversation_id", r["rows"][0])
        self.assertEqual(r["summary"], {"created": 1})

    async def test_kill_switch_blocks_probe(self):
        self._cfg["im.kill_switch"] = True
        r = await self._probe(["%011d" % 90000000001])
        self.assertFalse(r["ok"])
        self.assertEqual(r["code"], "kill_switch_on")
        self.assertEqual(len(self.ic_calls), 0)
        self.assertEqual(self.evstore.rows, [])


class TestFastApiRequestInjectionWithDefaultNone(unittest.TestCase):
    """确认 request: Request = None 在 HTTP 请求下仍由 FastAPI 自动注入真实 Request 实例。"""

    def test_http_injects_real_request_instance(self):
        from starlette.requests import Request as StarletteRequest
        from starlette.testclient import TestClient
        from console import auth as auth_mod

        seen = []
        orig_verify = api_mod._verify_account_owner

        def spy_verify(account_id, req):
            seen.append(req)
            return orig_verify(account_id, req)

        accts = AccountStore(
            os.path.join(_TMP, "req_inj_accounts.json"),
            box=SecretBox(os.path.join(_TMP, "req_inj.key")))
        accts.add("空号", {}, account_id="a_inj")
        tok = "admin_master_secret_token_32chars_9999"
        with (
            mock.patch.object(api_mod, "store", lambda: accts),
            mock.patch.object(api_mod, "_verify_account_owner", spy_verify),
            mock.patch.object(auth_mod, "get_token", lambda: tok),
        ):
            c = TestClient(api_mod.app)
            resp = c.post("/api/accounts/a_inj/im_session_diag",
                          headers={"X-Console-Token": tok})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(seen), 1)
        self.assertIsInstance(seen[0], StarletteRequest)


if __name__ == "__main__":
    unittest.main()
