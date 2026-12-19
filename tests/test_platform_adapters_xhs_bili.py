# -*- coding: utf-8 -*-
"""小红书 & B站真实平台适配器与统一多平台操作路由离线测试 (100% 离线，零真实外网请求)。"""
from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any, Callable, Dict, List, Optional

import httpx
import pytest
from fastapi import FastAPI, Request
from starlette.testclient import TestClient

from console import accounts as acc_mod
from console import auth as auth_mod
from console import events as ev_mod
from console import netguard as netguard_mod
from console import user_auth as user_auth_mod
from console.accounts import AccountClient, AccountStore
from console.platforms import PlatformRegistry, get_platform_registry
from console.platforms.bilibili import (
    BILIBILI_SPEC,
    BilibiliClient,
    BilibiliPlatformAdapter,
    resolve_bilibili_target,
)
from console.platforms.xiaohongshu import (
    XIAOHONGSHU_SPEC,
    XiaohongshuClient,
    XiaohongshuPlatformAdapter,
    resolve_xhs_target,
)
from console.routes import platform_ops as platform_ops_mod


_REAL_HTTPX_CLIENT = httpx.Client


def _patch_httpx_client(
    monkeypatch: pytest.MonkeyPatch,
    handler: Callable[[httpx.Request], httpx.Response],
    *,
    captured_requests: Optional[List[httpx.Request]] = None,
) -> None:
    """用 httpx.MockTransport 替换 httpx.Client，保证 100% 离线并记录请求。"""

    def _wrapped(request: httpx.Request) -> httpx.Response:
        if captured_requests is not None:
            captured_requests.append(request)
        return handler(request)

    transport = httpx.MockTransport(_wrapped)

    def _factory(*args: Any, **kwargs: Any) -> httpx.Client:
        kwargs.pop("proxy", None)
        kwargs["transport"] = transport
        return _REAL_HTTPX_CLIENT(*args, **kwargs)

    monkeypatch.setattr(httpx, "Client", _factory)


# =====================================================================
# 1. Registry & Events
# =====================================================================

class TestRegistryActivePlatforms:
    def test_xhs_and_bilibili_registered_active_in_order(self):
        reg = PlatformRegistry()
        reg.ensure_builtin_registered()

        all_ids = [p["platform_id"] for p in reg.list_specs(include_planned=True)]
        assert all_ids == ["douyin", "xiaohongshu", "bilibili", "kuaishou", "wechat_channels"]

        active_ids = [p["platform_id"] for p in reg.list_specs(include_planned=False)]
        assert active_ids == ["douyin", "xiaohongshu", "bilibili"]

        assert isinstance(reg.get("xiaohongshu"), XiaohongshuPlatformAdapter)
        assert isinstance(reg.get("bilibili"), BilibiliPlatformAdapter)
        assert reg.get("xiaohongshu").spec.status == "active"
        assert reg.get("bilibili").spec.status == "active"
        assert reg.get("kuaishou").spec.status == "planned"
        assert reg.get("wechat_channels").spec.status == "planned"

        # 平台事件命名空间已注册
        for ev_name in (
            "bilibili.video.captured",
            "bilibili.live.danmaku",
            "bilibili.comment.received",
            "xhs.note.captured",
            "xhs.comment.received",
            "xhs.im.message",
        ):
            assert ev_mod.known_event(ev_name) is True

    def test_global_registry_returns_real_clients(self):
        reg = get_platform_registry()
        bili_acct = SimpleNamespace(
            account_id="b1",
            platform="bilibili",
            cookies={"SESSDATA": "s_secret", "bili_jct": "c_secret"},
            sign_material={},
            proxy_url="http://127.0.0.1:7890",
        )
        xhs_acct = SimpleNamespace(
            account_id="x1",
            platform="xiaohongshu",
            cookies={"a1": "a1_secret", "web_session": "ws_secret"},
            sign_material={},
            proxy_url=None,
        )
        bili_cli = AccountClient.build(bili_acct)
        xhs_cli = AccountClient.build(xhs_acct)
        assert isinstance(bili_cli, BilibiliClient)
        assert isinstance(xhs_cli, XiaohongshuClient)
        assert bili_cli.proxy_url == "http://127.0.0.1:7890"
        assert reg.get("bilibili").spec == BILIBILI_SPEC
        assert reg.get("xiaohongshu").spec == XIAOHONGSHU_SPEC


# =====================================================================
# 2. Bilibili Adapter & Client
# =====================================================================

class TestBilibiliAdapter:
    def test_resolve_targets_direct_and_shortlink(self, monkeypatch):
        r1 = resolve_bilibili_target("BV1xx411c7mD")
        assert r1["kind"] == "video"
        assert r1["bvid"] == "BV1xx411c7mD"

        r2 = resolve_bilibili_target("av170001")
        assert r2["kind"] == "video"
        assert r2["aid"] == "170001"

        r3 = resolve_bilibili_target("https://www.bilibili.com/video/BV1GJ411x7h7/?p=2&spm_id_from=333")
        assert r3["kind"] == "video"
        assert r3["bvid"] == "BV1GJ411x7h7"

        r4 = resolve_bilibili_target("https://m.bilibili.com/video/av889900")
        assert r4["kind"] == "video"
        assert r4["aid"] == "889900"

        r5 = resolve_bilibili_target("https://live.bilibili.com/21452505?broadcast_type=0")
        assert r5["kind"] == "live"
        assert r5["room_id"] == "21452505"

        r6 = resolve_bilibili_target("https://live.bilibili.com/blanc/667788")
        assert r6["kind"] == "live"
        assert r6["room_id"] == "667788"

        assert resolve_bilibili_target("not a bilibili link") == {}

        # b23.tv 短链安全展开
        monkeypatch.setattr(netguard_mod, "resolved_ips_ok", lambda host: (True, ""))

        def _handler(req: httpx.Request) -> httpx.Response:
            assert req.url.host == "b23.tv"
            return httpx.Response(
                302,
                headers={"Location": "https://www.bilibili.com/video/BV1ab411c7mD?p=1"},
            )

        _patch_httpx_client(monkeypatch, _handler)
        r_short = resolve_bilibili_target("【分享】 https://b23.tv/DemoShort1")
        assert r_short["kind"] == "video"
        assert r_short["bvid"] == "BV1ab411c7mD"

    def test_b23_shortlink_ssrf_blocked(self, monkeypatch):
        # 1) 重定向到内网 IP 被阻断
        monkeypatch.setattr(netguard_mod, "resolved_ips_ok", lambda host: (True, ""))
        _patch_httpx_client(
            monkeypatch,
            lambda req: httpx.Response(302, headers={"Location": "http://127.0.0.1/admin"}),
        )
        with pytest.raises(ValueError, match="SSRF"):
            resolve_bilibili_target("https://b23.tv/ssrf_local")

        # 2) 重定向到非 B站域名被阻断
        _patch_httpx_client(
            monkeypatch,
            lambda req: httpx.Response(302, headers={"Location": "https://evil.example.com/video/BV1xx411c7mD"}),
        )
        with pytest.raises(ValueError, match="SSRF"):
            resolve_bilibili_target("https://b23.tv/ssrf_evil")

        # 3) DNS 解析到私网地址被 netguard 阻断
        monkeypatch.setattr(netguard_mod, "resolved_ips_ok", lambda host: (False, "内网地址 10.0.0.1"))
        with pytest.raises(ValueError, match="SSRF"):
            resolve_bilibili_target("https://b23.tv/ssrf_dns")

    def test_parse_video_and_live_normalized(self, monkeypatch):
        reqs: List[httpx.Request] = []

        def _handler(req: httpx.Request) -> httpx.Response:
            if req.url.host == "api.bilibili.com" and req.url.path == "/x/web-interface/view":
                return httpx.Response(
                    200,
                    json={
                        "code": 0,
                        "message": "0",
                        "data": {
                            "bvid": "BV1xx411c7mD",
                            "aid": 170001,
                            "title": "B站测试视频标题",
                            "desc": "视频简介内容",
                            "pic": "https://i0.hdslb.com/bfs/archive/cover.jpg",
                            "duration": 245,
                            "pubdate": 1700000000,
                            "tname": "科技",
                            "owner": {
                                "mid": 998877,
                                "name": "科技UP主",
                                "face": "https://i0.hdslb.com/bfs/face/avatar.jpg",
                            },
                            "stat": {
                                "view": 123456,
                                "like": 9876,
                                "reply": 543,
                                "favorite": 3210,
                                "share": 456,
                                "coin": 1111,
                                "danmaku": 789,
                            },
                        },
                    },
                )
            if req.url.host == "api.live.bilibili.com" and req.url.path == "/room/v1/Room/get_info":
                return httpx.Response(
                    200,
                    json={
                        "code": 0,
                        "msg": "ok",
                        "data": {
                            "uid": 556677,
                            "room_id": 21452505,
                            "short_id": 505,
                            "title": "编程直播间",
                            "description": "直播间公告",
                            "user_cover": "https://i0.hdslb.com/bfs/live/cover.jpg",
                            "live_status": 1,
                            "online": 8420,
                            "attention": 120000,
                            "area_name": "学习",
                            "parent_area_name": "知识",
                            "live_time": "2026-12-08 10:00:00",
                        },
                    },
                )
            return httpx.Response(404)

        _patch_httpx_client(monkeypatch, _handler, captured_requests=reqs)

        # 匿名实例化即可解析公开视频与直播间
        cli = BilibiliClient()
        v = cli.parse_content("https://www.bilibili.com/video/BV1xx411c7mD")
        assert v["ok"] is True
        assert v["platform"] == "bilibili"
        assert v["content_type"] == "video"
        assert v["item_id"] == "BV1xx411c7mD"
        assert v["aid"] == 170001
        assert v["title"] == "B站测试视频标题"
        assert v["duration_s"] == 245
        assert v["created_at"] == 1700000000
        assert v["author"] == {
            "uid": "998877",
            "name": "科技UP主",
            "avatar": "https://i0.hdslb.com/bfs/face/avatar.jpg",
        }
        assert v["stats"] == {
            "views": 123456,
            "likes": 9876,
            "comments": 543,
            "favorites": 3210,
            "shares": 456,
            "coins": 1111,
            "danmaku": 789,
        }
        assert v["raw_code"] == 0
        assert reqs[0].headers.get("referer") == "https://www.bilibili.com/"

        lv = cli.parse_content("https://live.bilibili.com/21452505")
        assert lv["ok"] is True
        assert lv["platform"] == "bilibili"
        assert lv["content_type"] == "live"
        assert lv["item_id"] == "21452505"
        assert lv["title"] == "编程直播间"
        assert lv["live_status"] == 1
        assert lv["is_live"] is True
        assert lv["online"] == 8420
        assert lv["area_name"] == "学习"

    def test_check_account_and_material_report_no_cookie_leak(self, monkeypatch):
        secret_sess = "SUPER_SECRET_SESSDATA_VALUE_999"
        secret_jct = "SUPER_SECRET_BILI_JCT_888"
        acct = SimpleNamespace(
            account_id="bili_1",
            platform="bilibili",
            cookies={
                "SESSDATA": secret_sess,
                "bili_jct": secret_jct,
                "DedeUserID": "10086",
                "buvid3": "buvid3_val",
            },
            sign_material={},
            proxy_url=None,
        )
        adapter = BilibiliPlatformAdapter()
        rep = adapter.material_report(acct)
        assert rep["platform"] == "bilibili"
        assert rep["usable"] is True
        assert rep["missing_required"] == []
        assert rep["missing_cookies"] == []
        assert rep["SESSDATA"]["present"] is True
        assert rep["bili_jct"]["present"] is True
        assert rep["DedeUserID"]["present"] is True
        assert rep["buvid3"]["present"] is True
        assert secret_sess not in json.dumps(rep)
        assert secret_jct not in json.dumps(rep)

        # 缺 bili_jct 时 usable=False
        rep_bad = adapter.material_report(SimpleNamespace(cookies={"SESSDATA": "x"}))
        assert rep_bad["usable"] is False
        assert rep_bad["missing_required"] == ["bili_jct"]

        # check_account: 登录有效
        _patch_httpx_client(
            monkeypatch,
            lambda req: httpx.Response(
                200,
                json={
                    "code": 0,
                    "message": "0",
                    "data": {
                        "isLogin": True,
                        "mid": 10086,
                        "uname": "B站运营号",
                        "face": "https://i0.hdslb.com/face.jpg",
                        "vip_label": {"text": "年度大会员"},
                    },
                },
            ),
        )
        cli = adapter.build_client(acct)
        chk = cli.check_account()
        assert chk["ok"] is True
        assert chk["logged_in"] is True
        assert chk["uid"] == "10086"
        assert chk["nickname"] == "B站运营号"
        assert chk["vip_label"] == "年度大会员"
        assert secret_sess not in json.dumps(chk)
        assert secret_jct not in json.dumps(chk)

        # check_account: 未登录
        _patch_httpx_client(
            monkeypatch,
            lambda req: httpx.Response(
                200,
                json={"code": -101, "message": "账号未登录", "data": {"isLogin": False}},
            ),
        )
        chk2 = cli.check_account()
        assert chk2["ok"] is False
        assert chk2["logged_in"] is False
        assert "未登录" in chk2["message"]


# =====================================================================
# 3. Xiaohongshu Adapter & Client
# =====================================================================

class TestXiaohongshuAdapter:
    def test_resolve_targets_and_shortlink(self, monkeypatch):
        nid = "65a1b2c3000000001e02abcd"

        r1 = resolve_xhs_target(nid)
        assert r1["note_id"] == nid
        assert r1["url"] == f"https://www.xiaohongshu.com/explore/{nid}"

        r2 = resolve_xhs_target(
            f"https://www.xiaohongshu.com/explore/{nid}?xsec_token=AB123-xyz%3D&xsec_source=pc_feed"
        )
        assert r2["note_id"] == nid
        assert r2["xsec_token"] == "AB123-xyz="
        assert r2["xsec_source"] == "pc_feed"

        r3 = resolve_xhs_target(
            f"https://www.xiaohongshu.com/discovery/item/{nid}?xsec_token=TK999"
        )
        assert r3["note_id"] == nid
        assert r3["xsec_token"] == "TK999"

        assert resolve_xhs_target("random text without id") == {}

        # xhslink.com 短链安全展开
        monkeypatch.setattr(netguard_mod, "resolved_ips_ok", lambda host: (True, ""))
        _patch_httpx_client(
            monkeypatch,
            lambda req: httpx.Response(
                302,
                headers={
                    "Location": f"https://www.xiaohongshu.com/discovery/item/{nid}?xsec_token=SHORT_TK&xsec_source=app_share"
                },
            ),
        )
        r_short = resolve_xhs_target("好物分享 http://xhslink.com/a/DemoXhs1 复制打开小红书")
        assert r_short["note_id"] == nid
        assert r_short["xsec_token"] == "SHORT_TK"
        assert r_short["xsec_source"] == "app_share"

    def test_xhs_shortlink_ssrf_blocked(self, monkeypatch):
        monkeypatch.setattr(netguard_mod, "resolved_ips_ok", lambda host: (True, ""))
        _patch_httpx_client(
            monkeypatch,
            lambda req: httpx.Response(302, headers={"Location": "http://169.254.169.254/latest/meta-data/"}),
        )
        with pytest.raises(ValueError, match="SSRF"):
            resolve_xhs_target("https://xhslink.com/a/ssrf1")

    def test_parse_initial_state_with_js_undefined_and_cn_counts(self, monkeypatch):
        nid = "65a1b2c3000000001e02abcd"
        # 包含 JS 裸 undefined 和字符串内的 "undefined"
        html_page = f"""<!doctype html>
<html><head><title>小红书</title></head><body>
<script>window.__INITIAL_STATE__={{"user":{{"currentUser":undefined}},"note":{{"noteDetailMap":{{"{nid}":{{"note":{{"noteId":"{nid}","type":"normal","title":"春季穿搭分享 undefined 保留测试","desc":"这套搭配超显白 #穿搭","imageList":[{{"urlDefault":"https://sns-webpic-qc.xhscdn.com/img1.jpg"}},{{"urlPre":"https://sns-webpic-qc.xhscdn.com/img2.jpg"}}],"tagList":[{{"name":"春季穿搭"}},{{"name":"显白"}}],"user":{{"userId":"5ff0001","nickname":"穿搭博主","avatar":"https://sns-avatar-qc.xhscdn.com/a.jpg"}},"interactInfo":{{"likedCount":"1.2万","commentCount":"356","collectedCount":"2.5千","shareCount":"88"}},"extra":undefined}}}}}}}}}};(function(){{}})()</script>
</body></html>"""

        reqs: List[httpx.Request] = []
        _patch_httpx_client(
            monkeypatch,
            lambda req: httpx.Response(200, text=html_page),
            captured_requests=reqs,
        )

        cli = XiaohongshuClient()
        res = cli.parse_content(
            f"https://www.xiaohongshu.com/explore/{nid}?xsec_token=TK123&xsec_source=pc_feed"
        )
        assert res["ok"] is True
        assert res["platform"] == "xiaohongshu"
        assert res["content_type"] == "image_text"
        assert res["item_id"] == nid
        assert res["title"] == "春季穿搭分享 undefined 保留测试"
        assert res["desc"] == "这套搭配超显白 #穿搭"
        assert res["cover"] == "https://sns-webpic-qc.xhscdn.com/img1.jpg"
        assert len(res["images"]) == 2
        assert res["tags"] == ["春季穿搭", "显白"]
        assert res["author"] == {
            "uid": "5ff0001",
            "name": "穿搭博主",
            "avatar": "https://sns-avatar-qc.xhscdn.com/a.jpg",
        }
        assert res["stats"] == {
            "likes": 12000,
            "comments": 356,
            "favorites": 2500,
            "shares": 88,
        }
        assert "xsec_token=TK123" in str(reqs[0].url)

    def test_parse_og_meta_fallback_when_initial_state_gated(self, monkeypatch):
        nid = "65a1b2c3000000001e02beef"
        html_page = """<!doctype html>
<html><head>
  <meta property="og:title" content="高颜值书桌改造 &amp; 收纳灵感" />
  <meta content="极简书桌清单与灯光布置建议" property="og:description" />
  <meta property="og:image" content="https://sns-webpic-qc.xhscdn.com/og_cover.jpg" />
  <meta name="keywords" content="书桌改造,收纳,极简" />
</head><body>
  <script>window.__INITIAL_STATE__={"note":{"noteDetailMap":{}}}</script>
</body></html>"""
        _patch_httpx_client(monkeypatch, lambda req: httpx.Response(200, text=html_page))

        res = XiaohongshuClient().parse_content(nid)
        assert res["ok"] is True
        assert res["platform"] == "xiaohongshu"
        assert res["content_type"] == "image_text"
        assert res["item_id"] == nid
        assert res["title"] == "高颜值书桌改造 & 收纳灵感"
        assert res["desc"] == "极简书桌清单与灯光布置建议"
        assert res["cover"] == "https://sns-webpic-qc.xhscdn.com/og_cover.jpg"
        assert res["images"] == ["https://sns-webpic-qc.xhscdn.com/og_cover.jpg"]
        assert res["tags"] == ["书桌改造", "收纳", "极简"]
        assert res["source"] == "og_meta"
        assert res["hint"]

    def test_check_account_and_material_report(self, monkeypatch):
        secret_a1 = "SECRET_XHS_A1_TOKEN"
        secret_ws = "SECRET_XHS_WEB_SESSION"
        acct = SimpleNamespace(
            account_id="xhs_1",
            platform="xiaohongshu",
            cookies={"a1": secret_a1, "web_session": secret_ws, "webId": "wid1", "gid": "gid1"},
            sign_material={},
            proxy_url=None,
        )
        adapter = XiaohongshuPlatformAdapter()
        rep = adapter.material_report(acct)
        assert rep["platform"] == "xiaohongshu"
        assert rep["usable"] is True
        assert rep["missing_required"] == []
        assert rep["missing_cookies"] == []
        assert rep["a1"]["present"] is True
        assert rep["web_session"]["present"] is True
        assert rep["webId"]["present"] is True
        assert rep["gid"]["present"] is True
        assert secret_a1 not in json.dumps(rep)
        assert secret_ws not in json.dumps(rep)

        rep_bad = adapter.material_report(SimpleNamespace(cookies={"a1": "only_a1"}))
        assert rep_bad["usable"] is False
        assert rep_bad["missing_required"] == ["web_session"]

        cli = adapter.build_client(acct)

        # 登录有效
        _patch_httpx_client(
            monkeypatch,
            lambda req: httpx.Response(
                200,
                json={
                    "code": 0,
                    "success": True,
                    "data": {
                        "user_id": "5f889900",
                        "nickname": "小红书运营号",
                        "images": "https://sns-avatar-qc.xhscdn.com/me.jpg",
                        "guest": False,
                    },
                },
            ),
        )
        chk_ok = cli.check_account()
        assert chk_ok["ok"] is True
        assert chk_ok["logged_in"] is True
        assert chk_ok["uid"] == "5f889900"
        assert chk_ok["nickname"] == "小红书运营号"
        assert secret_ws not in json.dumps(chk_ok)

        # 风控 461 优雅降级不崩溃
        _patch_httpx_client(monkeypatch, lambda req: httpx.Response(461, text="verify required"))
        chk_risk = cli.check_account()
        assert chk_risk["ok"] is False
        assert chk_risk["logged_in"] is False
        assert "461" in chk_risk["hint"]

        # 401 优雅降级
        _patch_httpx_client(monkeypatch, lambda req: httpx.Response(401, text="unauthorized"))
        chk_401 = cli.check_account()
        assert chk_401["ok"] is False
        assert chk_401["logged_in"] is False
        assert "401" in chk_401["hint"]


# =====================================================================
# 4. Unified Platform Operations Routes (/api/platforms/{pid}/*)
# =====================================================================

class TestPlatformOpsRoutes:
    @pytest.fixture()
    def ops_env(self, tmp_path, monkeypatch):
        acc_store = AccountStore(str(tmp_path / "accounts.json"))
        acc_store.add(
            label="alice-bili",
            cookies={"SESSDATA": "alice_bili_secret", "bili_jct": "alice_jct_secret"},
            account_id="bili_alice",
            owner_id="user-alice",
            platform="bilibili",
        )
        acc_store.add(
            label="bob-bili",
            cookies={"SESSDATA": "bob_bili_secret", "bili_jct": "bob_jct_secret"},
            account_id="bili_bob",
            owner_id="user-bob",
            platform="bilibili",
        )
        acc_store.add(
            label="alice-xhs",
            cookies={"a1": "alice_a1_secret", "web_session": "alice_ws_secret"},
            account_id="xhs_alice",
            owner_id="user-alice",
            platform="xiaohongshu",
        )

        monkeypatch.setattr(acc_mod, "store", lambda: acc_store)

        quota_calls: List[tuple[str, int]] = []
        quota_state = {"ok": True, "msg": "ok", "remaining": 19}

        def _fake_quota(uid: str, amount: int = 1):
            quota_calls.append((uid, amount))
            return quota_state["ok"], quota_state["msg"], quota_state["remaining"]

        monkeypatch.setattr(user_auth_mod, "consume_user_quota", _fake_quota)

        saved_rows: List[Dict[str, Any]] = []

        class _LegacyLibraryStore:
            def library_upsert_sync(self, kind: str, item_id: str, title: str, payload: Any, source: str = ""):
                saved_rows.append(
                    {"kind": kind, "item_id": item_id, "title": title, "source": source, "mode": "legacy"}
                )

        db_holder = {"store": _LegacyLibraryStore()}
        monkeypatch.setattr(platform_ops_mod, "_get_db_store", lambda: db_holder["store"])

        users_by_header = {
            "alice": {"id": "user-alice", "username": "alice", "role": "user"},
            "bob": {"id": "user-bob", "username": "bob", "role": "user"},
            "admin": {"id": "admin", "username": "admin", "role": "admin"},
        }

        app = FastAPI()

        @app.middleware("http")
        async def _inject_user(request: Request, call_next):
            who = request.headers.get("X-Test-User")
            user = users_by_header.get(who) if who else None
            tok = auth_mod.current_user_var.set(user)
            try:
                return await call_next(request)
            finally:
                auth_mod.current_user_var.reset(tok)

        app.include_router(platform_ops_mod.router)
        client = TestClient(app, raise_server_exceptions=False)
        return SimpleNamespace(
            client=client,
            acc_store=acc_store,
            quota_calls=quota_calls,
            quota_state=quota_state,
            saved_rows=saved_rows,
            db_holder=db_holder,
        )

    def test_parse_auth_quota_tenant_and_platform_guards(self, ops_env, monkeypatch):
        c = ops_env.client

        # 1. 未登录 -> 401
        r_unauth = c.post("/api/platforms/bilibili/parse", json={"target": "BV1xx411c7mD"})
        assert r_unauth.status_code == 401

        # 2. planned 平台 -> 501
        r_plan = c.post(
            "/api/platforms/kuaishou/parse",
            headers={"X-Test-User": "alice"},
            json={"target": "12345"},
        )
        assert r_plan.status_code == 501

        # 3. 未知平台 -> 404
        r_404 = c.post(
            "/api/platforms/nonexistent/parse",
            headers={"X-Test-User": "alice"},
            json={"target": "12345"},
        )
        assert r_404.status_code == 404

        # 4. 跨租户 account_id -> 403 且不扣配额
        r_cross = c.post(
            "/api/platforms/bilibili/parse",
            headers={"X-Test-User": "alice"},
            json={"target": "BV1xx411c7mD", "account_id": "bili_bob"},
        )
        assert r_cross.status_code == 403
        assert ops_env.quota_calls == []

        # 5. 跨平台 account_id -> 400 且不扣配额
        r_mismatch = c.post(
            "/api/platforms/bilibili/parse",
            headers={"X-Test-User": "alice"},
            json={"target": "BV1xx411c7mD", "account_id": "xhs_alice"},
        )
        assert r_mismatch.status_code == 400
        assert ops_env.quota_calls == []

        # 6. 配额耗尽 -> 429
        ops_env.quota_state.update({"ok": False, "msg": "今日配额已用尽", "remaining": 0})
        r_429 = c.post(
            "/api/platforms/bilibili/parse",
            headers={"X-Test-User": "alice"},
            json={"target": "BV1xx411c7mD"},
        )
        assert r_429.status_code == 429

    def test_parse_bilibili_and_xiaohongshu_and_library_upsert_fallback(self, ops_env, monkeypatch):
        c = ops_env.client
        nid = "65a1b2c3000000001e02abcd"

        def _handler(req: httpx.Request) -> httpx.Response:
            if req.url.host == "api.bilibili.com" and req.url.path == "/x/web-interface/view":
                return httpx.Response(
                    200,
                    json={
                        "code": 0,
                        "data": {
                            "bvid": "BV1xx411c7mD",
                            "aid": 170001,
                            "title": "路由解析B站视频",
                            "desc": "测试描述",
                            "pic": "https://i0.hdslb.com/c.jpg",
                            "duration": 90,
                            "pubdate": 1700001234,
                            "owner": {"mid": 11, "name": "UP", "face": ""},
                            "stat": {"view": 100, "like": 10, "reply": 2, "favorite": 3, "share": 1, "coin": 5, "danmaku": 4},
                        },
                    },
                )
            if req.url.host == "www.xiaohongshu.com":
                html = (
                    '<html><head><meta property="og:title" content="路由解析小红书笔记" />'
                    '<meta property="og:description" content="OG降级描述" />'
                    '<meta property="og:image" content="https://sns-webpic-qc.xhscdn.com/1.jpg" /></head><body></body></html>'
                )
                return httpx.Response(200, text=html)
            return httpx.Response(404)

        _patch_httpx_client(monkeypatch, _handler)

        # 1) B站解析（测试旧签名 library_upsert_sync 5 参 fallback）
        r_bili = c.post(
            "/api/platforms/bilibili/parse",
            headers={"X-Test-User": "alice"},
            json={"target": "BV1xx411c7mD", "save_to_library": True},
        )
        assert r_bili.status_code == 200, r_bili.text
        db = r_bili.json()
        assert db["ok"] is True
        assert db["platform"] == "bilibili"
        assert db["item_id"] == "BV1xx411c7mD"
        assert db["title"] == "路由解析B站视频"
        assert db["saved_to_library"] is True
        assert db["quota_remaining"] == 19
        assert len(ops_env.saved_rows) == 1
        assert ops_env.saved_rows[0]["mode"] == "legacy"

        # 2) 小红书解析（测试支持 platform= kwarg 的新签名 Store）
        class _PlatformAwareStore:
            def library_upsert_sync(
                self,
                kind: str,
                item_id: str,
                title: str,
                payload: Any,
                source: str = "",
                *,
                platform: str = "douyin",
            ):
                ops_env.saved_rows.append(
                    {
                        "kind": kind,
                        "item_id": item_id,
                        "title": title,
                        "source": source,
                        "platform": platform,
                        "mode": "platform_kwarg",
                    }
                )

        ops_env.db_holder["store"] = _PlatformAwareStore()
        r_xhs = c.post(
            "/api/platforms/xiaohongshu/parse",
            headers={"X-Test-User": "alice"},
            json={"target": f"https://www.xiaohongshu.com/explore/{nid}", "save_to_library": True},
        )
        assert r_xhs.status_code == 200, r_xhs.text
        dx = r_xhs.json()
        assert dx["ok"] is True
        assert dx["platform"] == "xiaohongshu"
        assert dx["item_id"] == nid
        assert dx["title"] == "路由解析小红书笔记"
        assert dx["saved_to_library"] is True
        assert ops_env.saved_rows[-1]["mode"] == "platform_kwarg"
        assert ops_env.saved_rows[-1]["platform"] == "xiaohongshu"

    def test_check_account_guards_and_execution(self, ops_env, monkeypatch):
        c = ops_env.client

        # 1. 未登录 -> 401
        assert c.post("/api/platforms/bilibili/check_account", json={"account_id": "bili_alice"}).status_code == 401

        # 2. 跨租户 -> 403
        r_cross = c.post(
            "/api/platforms/bilibili/check_account",
            headers={"X-Test-User": "alice"},
            json={"account_id": "bili_bob"},
        )
        assert r_cross.status_code == 403

        # 3. 平台不匹配 -> 400
        r_wrong = c.post(
            "/api/platforms/bilibili/check_account",
            headers={"X-Test-User": "alice"},
            json={"account_id": "xhs_alice"},
        )
        assert r_wrong.status_code == 400

        # 4. planned 平台 -> 501
        r_plan = c.post(
            "/api/platforms/kuaishou/check_account",
            headers={"X-Test-User": "alice"},
            json={"account_id": "bili_alice"},
        )
        assert r_plan.status_code == 501

        # 5. 正常检测 B站 & 小红书账号，且不泄露 Cookie 原文
        def _handler(req: httpx.Request) -> httpx.Response:
            if req.url.host == "api.bilibili.com":
                return httpx.Response(
                    200,
                    json={
                        "code": 0,
                        "data": {
                            "isLogin": True,
                            "mid": 888,
                            "uname": "AliceBili",
                            "face": "https://i0.hdslb.com/a.jpg",
                            "vip_label": {"text": "大会员"},
                        },
                    },
                )
            if req.url.host == "edith.xiaohongshu.com":
                return httpx.Response(
                    200,
                    json={
                        "code": 0,
                        "success": True,
                        "data": {
                            "user_id": "xhs_u_1",
                            "nickname": "AliceXHS",
                            "images": "https://sns-avatar-qc.xhscdn.com/a.jpg",
                            "guest": False,
                        },
                    },
                )
            return httpx.Response(404)

        _patch_httpx_client(monkeypatch, _handler)

        r_b = c.post(
            "/api/platforms/bilibili/check_account",
            headers={"X-Test-User": "alice"},
            json={"account_id": "bili_alice"},
        )
        assert r_b.status_code == 200, r_b.text
        jb = r_b.json()
        assert jb["ok"] is True
        assert jb["logged_in"] is True
        assert jb["uid"] == "888"
        assert jb["material"]["usable"] is True
        assert "alice_bili_secret" not in r_b.text

        r_x = c.post(
            "/api/platforms/xiaohongshu/check_account",
            headers={"X-Test-User": "alice"},
            json={"account_id": "xhs_alice"},
        )
        assert r_x.status_code == 200, r_x.text
        jx = r_x.json()
        assert jx["ok"] is True
        assert jx["logged_in"] is True
        assert jx["uid"] == "xhs_u_1"
        assert jx["material"]["usable"] is True
        assert "alice_ws_secret" not in r_x.text

    def test_capabilities_endpoint(self, ops_env):
        c = ops_env.client

        rb = c.get("/api/platforms/bilibili/capabilities")
        assert rb.status_code == 200
        db = rb.json()
        assert db["ok"] is True
        assert db["platform_id"] == "bilibili"
        assert db["spec"]["status"] == "active"
        assert db["operations"]["parse"]["supported"] is True
        assert db["operations"]["check_account"]["supported"] is True
        bili_ev_names = {e["name"] for e in db["events"]}
        assert "bilibili.video.captured" in bili_ev_names
        assert "bilibili.live.danmaku" in bili_ev_names
        assert "xhs.note.captured" not in bili_ev_names

        rx = c.get("/api/platforms/xiaohongshu/capabilities")
        assert rx.status_code == 200
        dx = rx.json()
        assert dx["spec"]["status"] == "active"
        assert dx["operations"]["parse"]["supported"] is True
        xhs_ev_names = {e["name"] for e in dx["events"]}
        assert "xhs.note.captured" in xhs_ev_names
        assert "bilibili.video.captured" not in xhs_ev_names

        rk = c.get("/api/platforms/kuaishou/capabilities")
        assert rk.status_code == 200
        dk = rk.json()
        assert dk["spec"]["status"] == "planned"
        assert dk["operations"]["parse"]["supported"] is False

        assert c.get("/api/platforms/unknown_xyz/capabilities").status_code == 404
