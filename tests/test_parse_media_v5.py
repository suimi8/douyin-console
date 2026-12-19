# -*- coding: utf-8 -*-
"""W3: /api/video/detail 失败形态与兜底链契约测试 (离线, 全 mock)。

覆盖:
* classify_detail_json / classify_detail_headers / classify_detail_nonjson
  对上游各失败形态 (0B 空壳 / 非 JSON / ok=False / status=2xxx / status=8 /
  filter_list) 的归类;
* _detail_sync_chain 三跳行为 (成功首跳返回 / sc=8 提前收束 / filter 提前收束 /
  全空壳 + 登录态探测);
* _require_aweme 的 502 契约: 每种 detail 文案都含 status_code 或 reason_code,
  且 web_login_invalid/slide/filter 有可读指引;
* parse.detail.fail 审计落库 (直写 event_log, 假 store);
* 异步侧 AwemeClient.aweme_detail 链 + parse.detail.fail 审计。
"""
from __future__ import annotations

import json
import sqlite3
import threading
import unittest
from typing import Any, Dict, List, Optional
from unittest import mock

from fastapi import HTTPException

from console import aweme_async as AW
import console.api as api_mod
import console.user_auth as user_auth
from console.aweme_async import AwemeClient


def _stub_request():
    """_current_user 需要的请求上下文桩（admin，零外部 IO）。"""
    from types import SimpleNamespace
    return SimpleNamespace(state=SimpleNamespace(
        user={"id": "admin", "username": "admin", "role": "admin"}))


FAKE_AWEME = {
    "aweme_id": "7111111111111111111",
    "desc": "测试视频",
    "author": {"uid": "u1", "nickname": "测试昵称"},
    "statistics": {"digg_count": 1},
    "video": {"play_addr": {"url_list": ["https://v.douyin.com/p.mp4"]}},
}


def _multi_ok(aweme: Dict[str, Any]) -> Dict[str, Any]:
    return {"status_code": 0,
            "aweme_details": [{"aweme_info": dict(aweme)}]}


SHELL = {"status_code": 0, "aweme_details": []}


class FakeClient:
    """同步 DouyinClient 替身: 逐次弹出 canned response (异常可注入)。

    响应序列严格对应调用序: [multi@main, multi@hj, single, notice_count,...]。
    """

    def __init__(self, responses: List[Any], raises: Optional[List[Any]] = None):
        self.responses = list(responses)
        self.raises = list(raises or [])
        self.calls: List[Dict[str, Any]] = []

    def request(self, name, extra=None, host=None, label=None, raw=False):
        self.calls.append({"name": name, "extra": dict(extra or {}),
                           "host": host})
        if self.raises:
            r = self.raises.pop(0)
            if r is not None:
                raise r
        if self.responses:
            return self.responses.pop(0)
        return None

    def detail(self, aweme_id):
        self.calls.append({"name": "detail", "aweme_id": aweme_id})
        return None


class FakeStoreForAudit:
    """最小 store 替身: 拦截 event_log INSERT (与真 store 同契约)。

    `_detail_audit_log` 直写路径是 ``st._lock + st._conn.cursor()`` (与
    library_upsert_sync 同模式, 真 store 没有 store 级 cursor() 方法), 所以
    watcher 必须挂在 `_conn.cursor()` 上, 走真实 SQL, 直写内存库。
    """

    def __init__(self):
        self._lock = threading.RLock()
        self._real = sqlite3.connect(":memory:", check_same_thread=False)
        self._real.execute(
            "CREATE TABLE event_log (id INTEGER PRIMARY KEY AUTOINCREMENT,"
            " ts REAL, topic TEXT, room_id TEXT, payload TEXT, source TEXT,"
            " account_id TEXT)")
        self._real.commit()
        self._conn = _FakeAuditConn(self)
        self.inserts: List[Dict[str, Any]] = []

    def _watch_cursor(self):
        watcher = self
        base = self._real.cursor()

        class _Cur:
            def execute(self, sql, args=()):
                if "INSERT INTO event_log" in sql:
                    watcher.inserts.append(dict(
                        zip(("ts", "topic", "room_id", "payload", "source",
                             "account_id"), args)))
                return base.execute(sql, args)

            def __getattr__(self, name):
                return getattr(base, name)

        return _Cur()


class _FakeAuditConn:
    """连接替身: cursor() 返回带登记的游标, 其余属性透传真连接。"""

    def __init__(self, store: FakeStoreForAudit):
        self._store = store

    def cursor(self):
        return self._store._watch_cursor()

    def __getattr__(self, name):
        return getattr(self._store._real, name)


class ReasonMatrixTest(unittest.TestCase):
    """每类失败壳都必须能落入准确 reason_code。"""

    def test_none_and_non_dict_is_non_json(self) -> None:
        self.assertEqual(AW.classify_detail_json(None), AW._REASON_NON_JSON)
        self.assertEqual(AW.classify_detail_json([]), AW._REASON_NON_JSON)
        self.assertEqual(AW.classify_detail_json("x"), AW._REASON_NON_JSON)

    def test_ok_false_shell_is_non_json(self) -> None:
        j = {"ok": False, "status_code": -1, "status_msg": "non-json"}
        self.assertEqual(AW.classify_detail_json(j), AW._REASON_NON_JSON)

    def test_sc0_with_details_ok(self) -> None:
        self.assertEqual(AW.classify_detail_json(_multi_ok(FAKE_AWEME)), "ok")
        self.assertEqual(AW.classify_detail_json(
            {"status_code": 0, "aweme_detail": FAKE_AWEME}), "ok")

    def test_sc0_empty_details_is_janus_shell(self) -> None:
        self.assertEqual(AW.classify_detail_json({"status_code": 0}),
                         AW._REASON_MULTI_EMPTY)
        self.assertEqual(AW.classify_detail_json(dict(SHELL)),
                         AW._REASON_MULTI_EMPTY)

    def test_sc8_and_2xxx_are_login_invalid(self) -> None:
        self.assertEqual(AW.classify_detail_json({"status_code": 8}),
                         AW._REASON_LOGIN_INVALID)
        self.assertEqual(AW.classify_detail_json({"status_code": 20403}),
                         AW._REASON_LOGIN_INVALID)
        self.assertEqual(AW.classify_detail_json({"status_code": 403}),
                         AW._REASON_LOGIN_INVALID)

    def test_other_sc_falls_to_shell(self) -> None:
        self.assertEqual(AW.classify_detail_json({"status_code": 20001}),
                         AW._REASON_MULTI_EMPTY)

    def test_filter_list_is_filter(self) -> None:
        j = {"status_code": 0, "aweme_details": None,
             "filter_list": [{"aweme_id": "7111111111111111111",
                              "reason": 8}]}
        self.assertEqual(AW.classify_detail_json(j), AW._REASON_FILTER)

    def test_bdturing_slide_header(self) -> None:
        h = {"X-Vc-Bdturing-Parameters":
             '{"code":"10000","type":"verify","subtype":"slide"}'}
        self.assertEqual(AW.classify_detail_headers(h), AW._REASON_BDTURING)
        self.assertIsNone(AW.classify_detail_headers(
            {"x-vc-bdturing-parameters": '{"code":"20001"}'}))
        self.assertIsNone(AW.classify_detail_headers(None))

    def test_nonjson_classification(self) -> None:
        self.assertEqual(AW.classify_detail_nonjson(200, ""),
                         AW._REASON_MULTI_EMPTY)
        self.assertEqual(AW.classify_detail_nonjson(200, "<html>"),
                         AW._REASON_NON_JSON)
        self.assertEqual(AW.classify_detail_nonjson(403, "denied"),
                         AW._REASON_NON_JSON)


class ReasonHintTest(unittest.TestCase):
    def test_every_known_reason_has_hint(self) -> None:
        for r in (AW._REASON_MULTI_EMPTY, AW._REASON_NON_JSON,
                  AW._REASON_BDTURING, AW._REASON_LOGIN_INVALID,
                  AW._REASON_FILTER, "upstream_error"):
            self.assertTrue(AW.reason_hint(r), "缺指引: %s" % r)
        self.assertFalse(AW.reason_hint("unknown_reason"))
        self.assertFalse(AW.reason_hint(None))


class SyncChainTest(unittest.TestCase):
    AW_ID = "7111111111111111111"

    def test_first_hop_success_returns_aweme(self) -> None:
        c = FakeClient([_multi_ok(FAKE_AWEME)])
        out = AW._detail_sync_chain(c, self.AW_ID)
        self.assertEqual(out.get("aweme_id"), FAKE_AWEME["aweme_id"])
        self.assertNotIn("ok", out)
        self.assertEqual(c.calls[0]["name"], "multi_detail")
        self.assertEqual(c.calls[0]["host"], "www.douyin.com")
        self.assertEqual(c.calls[0]["extra"]["aweme_ids"],
                         "[%s]" % self.AW_ID)
        self.assertEqual(len(c.calls), 1, "成功首跳后不应继续打链")

    def test_second_host_hop_success(self) -> None:
        c = FakeClient([{ "status_code": 0, "aweme_details": [] },
                        _multi_ok(FAKE_AWEME)])
        out = AW._detail_sync_chain(c, self.AW_ID)
        self.assertEqual(out.get("aweme_id"), FAKE_AWEME["aweme_id"])
        self.assertEqual(c.calls[1]["name"], "multi_detail")
        self.assertEqual(c.calls[1]["host"], "www-hj.douyin.com")

    def test_single_web_sign_hop_success(self) -> None:
        single = {"status_code": 0, "aweme_detail": dict(FAKE_AWEME)}
        c = FakeClient([dict(SHELL), dict(SHELL), single])
        out = AW._detail_sync_chain(c, self.AW_ID)
        self.assertEqual(out.get("aweme_id"), FAKE_AWEME["aweme_id"])
        self.assertEqual(c.calls[2]["name"], "aweme_detail_single")
        self.assertEqual(c.calls[2]["host"], "www.douyin.com")

    def test_all_shells_then_honest_fail(self) -> None:
        c = FakeClient([dict(SHELL), dict(SHELL), {},
                        {"status_code": 8}])
        out = AW._detail_sync_chain(c, self.AW_ID)
        self.assertFalse(out["ok"])
        self.assertIn("status_code", out)
        self.assertIn("status_msg", out)
        self.assertEqual(len(out["hops"]), 3)
        self.assertEqual(out["reason_code"], AW._REASON_LOGIN_INVALID)
        self.assertTrue(out["hint"])
        self.assertEqual(out["status_code"], 8)

    def test_sc8_breaks_after_first_hop(self) -> None:
        c = FakeClient([{"status_code": 8, "status_msg": "用户未登录"},
                        {"status_code": 8}])
        out = AW._detail_sync_chain(c, self.AW_ID)
        self.assertFalse(out["ok"])
        self.assertEqual(out["reason_code"], AW._REASON_LOGIN_INVALID)
        detail_calls = [x for x in c.calls if x["name"] != "notice_count"]
        self.assertEqual(len(detail_calls), 1, "sc=8 不应继续打剩余跳")

    def test_filter_detected_no_extra_hops(self) -> None:
        c = FakeClient([{"status_code": 0, "aweme_details": None,
                         "filter_list": [{"aweme_id": self.AW_ID,
                                          "reason": 8}]},
                        {"status_code": 0}])
        out = AW._detail_sync_chain(c, self.AW_ID)
        self.assertFalse(out["ok"])
        self.assertEqual(out["reason_code"], AW._REASON_FILTER)
        self.assertEqual(out.get("filter_reason"), 8)
        detail_calls = [x for x in c.calls if x["name"] != "notice_count"]
        self.assertEqual(len(detail_calls), 1, "filter 证据充分, 不再打剩余跳")

    def test_upper_hop_exception_recorded_in_hops(self) -> None:
        c = FakeClient([dict(SHELL), dict(SHELL), {}],
                       raises=[RuntimeError("boom"), None, None])
        out = AW._detail_sync_chain(c, self.AW_ID)
        self.assertFalse(out["ok"])
        errs = [h for h in out["hops"] if h.get("error")]
        self.assertTrue(errs)
        self.assertIn("RuntimeError", errs[0]["error"])

    def test_fail_shape_keys(self) -> None:
        c = FakeClient([dict(SHELL), dict(SHELL), {},
                        {"status_code": 8}])
        out = AW._detail_sync_chain(c, self.AW_ID)
        for key in ("ok", "status_code", "status_msg", "reason_code",
                    "hops", "login_state", "hint"):
            self.assertIn(key, out)
        for h in out["hops"]:
            self.assertIn("hop", h)
            self.assertIn("reason_code", h)


class RequireAwemeContractTest(unittest.TestCase):
    """502 契约: 每种失败 502 detail 都含 status_code 或 reason_code。"""

    AW_ID = "7222222222222222222"

    def setUp(self) -> None:
        self._prev_store = api_mod._state.get("store")
        self._prev_chain = api_mod.awamod._detail_sync_chain
        self.fake_store = FakeStoreForAudit()
        api_mod._state["store"] = self.fake_store

    def tearDown(self) -> None:
        api_mod._state["store"] = self._prev_store
        api_mod.awamod._detail_sync_chain = self._prev_chain

    def test_success_passthrough(self) -> None:
        aw = dict(FAKE_AWEME, aweme_id=self.AW_ID)
        self.assertIs(api_mod._require_aweme(FakeClient([]), aw, self.AW_ID),
                      aw)

    def test_ok_false_shell_502_carries_status_code(self) -> None:
        aw = {"ok": False, "status_code": -1, "status_msg": "non-json",
              "reason_code": AW._REASON_NON_JSON, "hops": []}
        with self.assertRaises(HTTPException) as ctx:
            api_mod._require_aweme(FakeClient([]), aw, self.AW_ID)
        de = ctx.exception.detail
        self.assertIn("status_code=-1", de)
        self.assertIn("reason_code", de)

    def test_none_with_chain_502_has_reason_code_and_hint(self) -> None:
        chain_out = {"ok": False, "status_code": 8,
                     "status_msg": "detail 链失败 (hops=3, login=invalid)",
                     "reason_code": AW._REASON_LOGIN_INVALID,
                     "hops": [{"hop": "multi_main", "sc": 8}],
                     "login_state": "invalid"}

        def chain(client, aweme_id, *a, **kw):
            return dict(chain_out)

        api_mod.awamod._detail_sync_chain = chain
        with self.assertRaises(HTTPException) as ctx:
            api_mod._require_aweme(FakeClient([]), None, self.AW_ID)
        de = ctx.exception.detail
        self.assertIn("status_code=8", de)
        self.assertIn("reason_code=" + AW._REASON_LOGIN_INVALID, de)
        self.assertIn("建议", de)
        subjects = [x for x in self.fake_store.inserts
                    if x["topic"] == "parse.detail.fail"]
        self.assertTrue(subjects)
        payload = json.loads(subjects[0]["payload"])
        self.assertEqual(payload["aweme_id"], self.AW_ID)
        self.assertEqual(payload["reason_code"], AW._REASON_LOGIN_INVALID)

    def test_filter_branch_keeps_reason_text(self) -> None:
        chain_out = {"ok": False, "status_code": 0, "status_msg": "detail 链",
                     "reason_code": AW._REASON_FILTER, "filter_reason": 8,
                     "hops": []}

        def chain(client, aweme_id, *a, **kw):
            return dict(chain_out)

        api_mod.awamod._detail_sync_chain = chain
        with self.assertRaises(HTTPException) as ctx:
            api_mod._require_aweme(FakeClient([]), None, self.AW_ID)
        de = ctx.exception.detail
        self.assertIn("reason=8", de)
        self.assertIn("过滤", de)

    def test_short_url_unresolved_text(self) -> None:
        with self.assertRaises(HTTPException) as ctx:
            api_mod._require_aweme(FakeClient([]), None, "",
                                   account_id="demo")
        de = ctx.exception.detail
        self.assertIn("reason_code=short_url_unresolved", de)


class ShareIdResolveTest(unittest.TestCase):
    """_resolve_share_id: 分享链 -> 数字作品 id; 失败一律 None (不宽匹配)。"""

    AW_ID = "7687866199945858330"
    UID_LIKE = "MS4wLjABAAAA-9OKAbjLdlma6T6AEL8P2DsEajfovSd_O-KMgSop8Rrq1"

    def _patch_resolver(self, final_url: str):
        import protocol.douyin_client_v5 as dcv

        def fake(url):
            return final_url, ""

        return mock.patch.object(dcv, "resolve_short_url", fake)

    def test_numeric_passthrough(self) -> None:
        self.assertEqual(api_mod._resolve_share_id(self.AW_ID), self.AW_ID)

    def test_video_share_url_extracted(self) -> None:
        final = "https://www.iesdouyin.com/share/video/%s/" % self.AW_ID
        with self._patch_resolver(final):
            self.assertEqual(api_mod._resolve_share_id(
                "https://v.douyin.com/xAbCdEf/"), self.AW_ID)

    def test_modal_id_extracted(self) -> None:
        final = "https://www.douyin.com/discover?modal_id=%s" % self.AW_ID
        with self._patch_resolver(final):
            self.assertEqual(api_mod._resolve_share_id(
                "https://v.douyin.com/xAbCdEf/"), self.AW_ID)

    def test_user_share_url_not_misresolved(self) -> None:
        # 作者主页分享链带 19 位 uid —— 绝不能被当成作品 id。
        final = ("https://www.iesdouyin.com/share/user/MS4wLjAB%s"
                 "?uid=7681595107367797797" % self.UID_LIKE)
        with self._patch_resolver(final):
            self.assertIsNone(api_mod._resolve_share_id(
                "https://v.douyin.com/5VUPk4sHSQE/"))

    def test_resolver_failure_returns_none(self) -> None:
        import protocol.douyin_client_v5 as dcv

        def boom(url):
            raise RuntimeError("net down")

        with mock.patch.object(dcv, "resolve_short_url", boom):
            self.assertIsNone(api_mod._resolve_share_id(
                "https://v.douyin.com/deadlink/"))
        self.assertIsNone(api_mod._resolve_share_id(""))
        self.assertIsNone(api_mod._resolve_share_id("not a link"))


class VideoDetailRouteTest(unittest.TestCase):
    """/api/video/detail 路由: 短链形态异常 -> 结构化 reason_code 502。"""

    AW_ID = "7687866199945858330"

    class _StubAcct:
        account_id = "demo"

    class _StubClient:
        def detail(self, aweme_id):
            return None

        def detail_by_short_url(self, url):
            raise ValueError("无法从短链解析 aweme_id: <user share>")

    def setUp(self) -> None:
        self._prev_client_for = api_mod.client_for
        self._prev_store = api_mod._state.get("store")
        self._prev_chain = api_mod.awamod._detail_sync_chain
        # video_detail 现会扣租户配额 (直写生产 console.db), 离线必须打桩。
        # 用 mock.patch 而不是手工 save/restore: 手工还原写在 tearDown 里,
        # 一旦用例中途抛异常, 还原就可能不执行, 恒真的桩会污染后续用例
        # (真实配额逻辑因此从不被验证 —— 见 tests/test_user_quota.py)。
        # addCleanup 保证无论用例怎么结束都会还原。
        p = mock.patch.object(user_auth, "consume_user_quota",
                              lambda user_id, amount=1: (True, "", -1))
        p.start()
        self.addCleanup(p.stop)
        self.fake_store = FakeStoreForAudit()
        api_mod._state["store"] = self.fake_store

    def tearDown(self) -> None:
        api_mod.client_for = self._prev_client_for
        api_mod._state["store"] = self._prev_store
        api_mod.awamod._detail_sync_chain = self._prev_chain

    def _bind(self, client) -> None:
        api_mod.client_for = lambda account_id=None, **kw: (client, self._StubAcct())

    def test_user_share_link_structured_502(self) -> None:
        c = self._StubClient()
        self._bind(c)
        with mock.patch.object(api_mod, "_resolve_share_id",
                               lambda raw: None):
            with self.assertRaises(HTTPException) as ctx:
                api_mod.video_detail(aweme_id="",
                                     short_url="https://v.douyin.com/zzzzz/",
                                     account_id="demo",
                                     request=_stub_request())
        self.assertEqual(ctx.exception.status_code, 502)
        de = str(ctx.exception.detail)
        self.assertIn("reason_code=short_url_unresolved", de)
        self.assertIn("建议", de)
        self.assertNotIn("<user share>", de.split("(")[0])
        subjects = [x for x in self.fake_store.inserts
                    if x["topic"] == "parse.detail.fail"]
        self.assertTrue(subjects)
        payload = json.loads(subjects[0]["payload"])
        self.assertEqual(payload["reason_code"], "short_url_unresolved")
        self.assertEqual(payload["aweme_id"], "https://v.douyin.com/zzzzz/")

    def test_numeric_with_upstream_none_uses_chain_reason(self) -> None:
        c = self._StubClient()
        self._bind(c)
        chain_out = {"ok": False, "status_code": 8,
                     "reason_code": AW._REASON_LOGIN_INVALID,
                     "status_msg": "detail 链失败 (hops=3, login=invalid)",
                     "hops": [], "login_state": "invalid"}

        def chain(client, aweme_id, *a, **kw):
            return dict(chain_out)

        api_mod.awamod._detail_sync_chain = chain
        with self.assertRaises(HTTPException) as ctx:
            api_mod.video_detail(aweme_id=self.AW_ID, short_url="",
                                 account_id="demo", request=_stub_request())
        de = str(ctx.exception.detail)
        self.assertIn("reason_code=web_login_invalid", de)
        self.assertIn("PC 客户端", de)
        subjects = [x for x in self.fake_store.inserts
                    if x["topic"] == "parse.detail.fail"]
        self.assertTrue(subjects)
        payload = json.loads(subjects[0]["payload"])
        self.assertEqual(payload["aweme_id"], self.AW_ID)

    def test_share_resolves_to_id_then_chain(self) -> None:
        c = self._StubClient()
        self._bind(c)
        chain_out = {"ok": False, "status_code": 8,
                     "reason_code": AW._REASON_LOGIN_INVALID,
                     "status_msg": "detail 链失败 (hops=3, login=invalid)",
                     "hops": [], "login_state": "invalid"}

        def chain(client, aweme_id, *a, **kw):
            return dict(chain_out)

        api_mod.awamod._detail_sync_chain = chain
        got = []

        def resolver(raw):
            got.append(str(raw))
            return self.AW_ID

        with mock.patch.object(api_mod, "_resolve_share_id", resolver):
            with self.assertRaises(HTTPException) as ctx:
                api_mod.video_detail(aweme_id="",
                                     short_url="https://v.douyin.com/video1/",
                                     account_id="demo",
                                     request=_stub_request())
        self.assertEqual(len(got), 1)
        subjects = [x for x in self.fake_store.inserts
                    if x["topic"] == "parse.detail.fail"]
        self.assertTrue(subjects)
        payload = json.loads(subjects[0]["payload"])
        self.assertEqual(payload["aweme_id"], self.AW_ID)


class AsyncChainTest(unittest.IsolatedAsyncioTestCase):
    AW_ID = "7333333333333333333"

    def _make_client(self, mapping: Dict[str, Any],
                     store: Optional[Any] = None) -> Any:
        """mapping: name -> response dict (同名同返回)。"""
        c = AwemeClient(client=None, acct=None, store=store)
        c.calls = []

        async def get(name, extra=None, host=None):
            c.calls.append({"name": name, "extra": dict(extra or {}),
                            "host": host})
            return mapping.get(name, {})

        c.get = get
        return c

    async def test_first_hop_success(self) -> None:
        c = self._make_client({"multi_detail": _multi_ok(FAKE_AWEME)})
        out = await c.aweme_detail(self.AW_ID)
        self.assertEqual(out.get("aweme_id"), FAKE_AWEME["aweme_id"])
        self.assertEqual(c.calls[0]["host"], "www.douyin.com")
        self.assertEqual(c.calls[0]["extra"]["aweme_ids"],
                         "[%s]" % self.AW_ID)

    async def test_fail_chain_honest_and_audited(self) -> None:
        class _Store:
            def __init__(self):
                self.events: List[Any] = []

            async def log_event(self, topic, payload, *a, **kw):
                self.events.append((topic, payload))

        st = _Store()

        async def probe(c):
            return "invalid", 8

        prev = AW._detail_probe_login_async
        AW._detail_probe_login_async = probe
        try:
            c = self._make_client({"multi_detail": dict(SHELL),
                                   "aweme_detail_single": {}}, store=st)
            out = await c.aweme_detail(self.AW_ID)
        finally:
            AW._detail_probe_login_async = prev
        self.assertFalse(out["ok"])
        self.assertEqual(out["status_code"], 8)
        self.assertEqual(out["reason_code"], AW._REASON_LOGIN_INVALID)
        self.assertIn("status_msg", out)
        subjects = [p for t, p in st.events if t == "parse.detail.fail"]
        self.assertTrue(subjects)
        self.assertEqual(subjects[0]["aweme_id"], self.AW_ID)

    async def test_fail_chain_without_store_skips_audit(self) -> None:
        async def probe(c):
            return "invalid", 8

        prev = AW._detail_probe_login_async
        AW._detail_probe_login_async = probe
        try:
            c = self._make_client({"multi_detail": dict(SHELL),
                                   "aweme_detail_single": {}})
            out = await c.aweme_detail(self.AW_ID)
        finally:
            AW._detail_probe_login_async = prev
        self.assertFalse(out["ok"])
        self.assertEqual(out["reason_code"], AW._REASON_LOGIN_INVALID)
        self.assertEqual(len([x for x in c.calls
                              if x["name"] != "notice_count"]), 3)


if __name__ == "__main__":
    unittest.main()
