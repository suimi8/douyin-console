# -*- coding: utf-8 -*-
"""采集链路离线回归: resolve -> profile -> posts -> metrics (全部走本地替身)。

不发起任何真实外网请求:
  * 传输层用 ``console.aweme_stub.StubTransport`` 代替真实 httpx 池;
  * 账号库落在 pytest ``tmp_path`` 下的临时文件, 不碰仓库里的 accounts.json;
  * 测试账号一律带 ``webid`` cookie —— 否则 ``AccountStore.add()`` 会调用
    ``fetch_webid_sync()`` 真连 douyin.com 取 webid (真实外呼陷阱)。

覆盖:
  1. 替身开关 fail-closed (仅测试环境 / AWEME_STUB=1 才生效);
  2. resolve -> profile -> posts -> metrics 全链路字段契约;
  3. 解析入口变体 (裸 sec_uid / 主页链接) 与"主页链接零外呼";
  4. 上游限流 / 无效 Cookie / 空档案的 fail-closed 行为 (绝不伪造数据);
  5. 账号选择顺序与租户隔离 (默认 -> 启用 -> 排序; 匿名/跨租户一律拒绝);
  6. 每账号 Cookie 隔离 (同一传输层, 不同账号不同上游结果)。
"""
from __future__ import annotations

import contextlib
import math
import os
import shutil
import tempfile
import unittest
from types import SimpleNamespace
from typing import Any, Dict
from unittest import mock

from console import accounts as accounts_mod
from console.accounts import AccountStore
from console.auth import current_user_var, in_http_request_var
from console.aweme_async import AwemeClient, slim_aweme
from console.aweme_stub import (
    SC_LOGIN_INVALID,
    SC_RATE_LIMITED,
    STUB_NICKNAME,
    STUB_SEC_UID,
    STUB_UID,
    StubTransport,
    stub_enabled,
    stub_reason,
)
from console.creator_metrics import compute_creator_metrics
from console.cryptobox import SecretBox
from console.http import DouyinHttp

try:
    # 生产同款适配器 (console/routes/creator_insights.py)
    from console.routes.creator_insights import _flat_posts, _flat_profile
except Exception:  # pragma: no cover - 兜底: 与生产同形的本地实现
    def _flat_profile(profile: Dict[str, Any]) -> Dict[str, Any]:
        return {"followers": profile.get("follower_count"),
                "likes": profile.get("total_favorited")}

    def _flat_posts(posts) -> list:
        out = []
        for post in posts:
            stats = post.get("stats") if isinstance(post.get("stats"), dict) else {}
            kind = str(post.get("kind") or "")
            out.append({
                "id": post.get("aweme_id") or post.get("id"),
                "type": "image" if kind == "image_text" else "video",
                "created_at": post.get("create_time"),
                "likes": stats.get("digg_count"),
                "comments": stats.get("comment_count"),
                "shares": stats.get("share_count"),
                "collects": stats.get("collect_count"),
                "views": stats.get("play_count"),
            })
        return out


PROFILE_PATH = "/aweme/v1/web/user/profile/other/"
POSTS_PATH = "/aweme/v1/web/aweme/post/"

STUB_FOLLOWERS = 12345
STUB_LIKES = (1200, 640, 300)
STUB_VIEWS = (98000, 52000, 0)


async def _no_sleep(*_args, **_kwargs):
    """替身: 把分页/重试里的 sleep 变成空操作 (仅在受影响的用例内打补丁)。"""
    return None


class _FakeSigner:
    def sign(self, qs: str) -> Dict[str, str]:
        return {"msStub": "0" * 32, "X-Bogus": "1" * 16}


class _FakeBridge:
    """a_bogus 桥替身: 永远返回空 a_bogus -> 走 X-Bogus 兜底, 绝不拉起 Node。"""

    def __init__(self) -> None:
        self.calls = 0

    def sign(self, url, method="GET"):
        self.calls += 1
        return {"a_bogus": ""}


def _client() -> Any:
    return SimpleNamespace(signer=_FakeSigner(), abogus=_FakeBridge())


def _acct(account_id: str = "acc-stub", scenario: str = "ok",
          owner_id: str = "admin") -> Any:
    return SimpleNamespace(
        account_id=account_id,
        owner_id=owner_id,
        cookies={
            "sessionid": "stub-session-%s" % account_id,
            "UIFID": "stub-uifid-%s" % account_id,
            "webid": "7000000000000000001",
            "s_v_web_id": "stub-fp",
            "stub_scenario": scenario,
        },
        sign_material={
            "uid": STUB_UID,
            "webid": "7000000000000000001",
            "uifid": "stub-uifid-%s" % account_id,
            "fp": "stub-fp",
            "verifyFp": "stub-fp",
        },
        get_proxy_url=lambda: None,
    )


@contextlib.contextmanager
def _as_user(user, in_http: bool = False):
    t1 = current_user_var.set(user)
    t2 = in_http_request_var.set(in_http)
    try:
        yield
    finally:
        current_user_var.reset(t1)
        in_http_request_var.reset(t2)


# ===================================================================== 替身开关
class StubGatingTest(unittest.TestCase):
    """替身必须 fail-closed: 生产路径绝不能静默走本地固定 JSON。"""

    def test_disabled_outside_pytest_process(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("AWEME_STUB", None)
            with mock.patch("console.aweme_stub._in_pytest", return_value=False):
                self.assertFalse(stub_enabled())
                self.assertEqual(stub_reason(), "disabled")

    def test_enabled_inside_pytest_process(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("AWEME_STUB", None)
            with mock.patch("console.aweme_stub._in_pytest", return_value=True):
                self.assertTrue(stub_enabled())
                self.assertEqual(stub_reason(), "pytest")

    def test_env_flag_forces_enabled(self) -> None:
        with mock.patch.dict(os.environ, {"AWEME_STUB": "1"}, clear=False):
            with mock.patch("console.aweme_stub._in_pytest", return_value=False):
                self.assertTrue(stub_enabled())
                self.assertEqual(stub_reason(), "AWEME_STUB=1")

    def test_env_flag_forces_disabled_even_under_pytest(self) -> None:
        with mock.patch.dict(os.environ, {"AWEME_STUB": "0"}, clear=False):
            with mock.patch("console.aweme_stub._in_pytest", return_value=True):
                self.assertFalse(stub_enabled())
                self.assertEqual(stub_reason(), "AWEME_STUB=0")

    def test_production_client_keeps_real_http_pool(self) -> None:
        """AWEME_STUB=0 / 非测试进程 -> AwemeClient 必须保留真实 DouyinHttp。"""
        with mock.patch.dict(os.environ, {"AWEME_STUB": "0"}, clear=False):
            ac = AwemeClient(_client(), _acct())
            self.assertIsInstance(ac.http, DouyinHttp)
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("AWEME_STUB", None)
            with mock.patch("console.aweme_stub._in_pytest", return_value=False):
                ac = AwemeClient(_client(), _acct())
                self.assertIsInstance(ac.http, DouyinHttp)

    def test_explicit_switch_swaps_in_stub_transport(self) -> None:
        with mock.patch.dict(os.environ, {"AWEME_STUB": "1"}, clear=False):
            ac = AwemeClient(_client(), _acct())
            self.assertIsInstance(ac.http, StubTransport)


# ===================================================================== 全链路
class CollectionPipelineTest(unittest.IsolatedAsyncioTestCase):
    """resolve -> profile -> posts -> metrics 全链路 (替身驱动, 零外网)。"""

    def setUp(self) -> None:
        self.transport = StubTransport()
        self.acct = _acct()
        self.ac = AwemeClient(_client(), self.acct, http=self.transport)

    async def test_happy_path_chain(self) -> None:
        with mock.patch("asyncio.sleep", new=_no_sleep):
            ident = await self.ac.resolve(STUB_SEC_UID)
            self.assertEqual(ident["sec_uid"], STUB_SEC_UID)
            self.assertEqual(ident["via"], "sec_uid")
            self.assertEqual(ident["nickname"], STUB_NICKNAME)
            self.assertEqual(ident["upstream_status"], "ok")

            out = await self.ac.profile_batch(STUB_SEC_UID)
            self.assertEqual(out["upstream_status"], "ok")
            self.assertEqual(out["status_code"], 0)
            self.assertEqual(out["aweme_count"], 3)
            self.assertEqual(out["profile"]["nickname"], STUB_NICKNAME)
            self.assertEqual(out["profile"]["follower_count"], STUB_FOLLOWERS)

            posts = await self.ac.posts_batch(STUB_SEC_UID, max_items=50,
                                              page_size=24, resume=False)
        self.assertEqual(len(posts["items"]), 3)
        self.assertTrue(posts["done"])
        self.assertEqual(posts["pages"], 2)
        self.assertEqual(posts["kinds"], {"video": 2, "image_text": 1})
        self.assertIsNone(posts["error"])
        self.assertGreater(posts["cursor"], 0)

        # 游标单调前进 (按记录到的 max_cursor 判定)
        cursors = [int(c["query"].get("max_cursor") or 0)
                   for c in self.transport.calls
                   if c["path"] == POSTS_PATH]
        self.assertEqual(len(cursors), 2)
        self.assertGreater(cursors[1], cursors[0])

        # 命中路径正确, 没有多打别的接口
        paths = [c["path"] for c in self.transport.calls]
        self.assertIn(PROFILE_PATH, paths)
        self.assertIn(POSTS_PATH, paths)

    async def test_metrics_from_collected_posts(self) -> None:
        with mock.patch("asyncio.sleep", new=_no_sleep):
            out = await self.ac.profile_batch(STUB_SEC_UID)
            posts = await self.ac.posts_batch(STUB_SEC_UID, max_items=50,
                                              page_size=24, resume=False)
        slimmed = [slim_aweme(x) for x in posts["items"]]
        metrics = compute_creator_metrics(_flat_profile(out["profile"]),
                                          _flat_posts(slimmed))
        self.assertEqual(metrics["post_count"], 3)
        self.assertEqual(metrics["followers"], STUB_FOLLOWERS)
        self.assertEqual(metrics["content_mix"]["video_count"], 2)
        self.assertEqual(metrics["content_mix"]["image_count"], 1)
        self.assertEqual(metrics["content_mix"]["video_count"]
                         + metrics["content_mix"]["image_count"],
                         metrics["post_count"])
        self.assertAlmostEqual(metrics["averages"]["likes"],
                               sum(STUB_LIKES) / 3.0)
        self.assertAlmostEqual(metrics["averages"]["views"],
                               sum(STUB_VIEWS) / 3.0)
        self.assertLessEqual(len(metrics["top_posts"]), 5)
        for bucket in ("averages", "medians"):
            for value in metrics[bucket].values():
                self.assertFalse(math.isnan(value))
                self.assertGreaterEqual(value, 0.0)
        for key in ("engagement_rate", "viral_rate", "posts_per_day"):
            self.assertFalse(math.isnan(metrics[key]))
            self.assertGreaterEqual(metrics[key], 0.0)

    async def test_resolve_entry_variants(self) -> None:
        bare = await self.ac.resolve(STUB_SEC_UID)
        self.assertEqual(bare["via"], "sec_uid")
        url = await self.ac.resolve("https://www.douyin.com/user/%s" % STUB_SEC_UID)
        self.assertEqual(url["via"], "user_url")
        self.assertEqual(url["chosen"]["source"], "path")
        self.assertEqual(url["sec_uid"], STUB_SEC_UID)

    async def test_unresolvable_target_raises_with_reason_code(self) -> None:
        with self.assertRaises(ValueError) as ctx:
            await self.ac.resolve("not-a-douyin-target")
        self.assertIn("reason_code=", str(ctx.exception))

    async def test_profile_url_causes_no_short_link_expansion(self) -> None:
        """主页链接入口必须零外呼 (短链展开只允许命中短链域时触发)。"""
        calls = []

        def _spy(*args, **kwargs):
            calls.append(args)
            raise AssertionError("主页链接入口不应触发短链展开外呼")

        with mock.patch("protocol.douyin_client_v5.resolve_short_url", new=_spy):
            ident = await self.ac.resolve("https://www.douyin.com/user/%s"
                                          % STUB_SEC_UID)
        self.assertEqual(ident["via"], "user_url")
        self.assertEqual(calls, [])
        for call in self.transport.calls:
            self.assertIn("douyin.com", call["host"])
            self.assertNotIn("iesdouyin", call["host"])

    async def test_rate_limited_profile_is_fail_closed(self) -> None:
        ac = AwemeClient(_client(), _acct(scenario="rate_limited"),
                         http=StubTransport())
        out = await ac.profile_batch(STUB_SEC_UID)
        self.assertEqual(out["upstream_status"], "upstream_error")
        self.assertEqual(out["status_code"], SC_RATE_LIMITED)
        self.assertIsNone(out["aweme_count"])
        self.assertNotEqual(out["aweme_count"], 0)
        self.assertIsNone(out["profile"]["nickname"])
        self.assertIsNone(out["profile"]["follower_count"])
        self.assertTrue(out["reason_code"])
        # 上游非 0 状态码且**没有**用户字段时, 生产口径是 profile_empty
        # (只有同时带用户字段才会是 profile_status_<sc>)。
        self.assertEqual(out["reason_code"], "profile_empty")

    async def test_nonzero_status_with_user_payload_uses_profile_status_reason(self) -> None:
        """上游非 0 状态码但仍带用户字段 -> reason_code = profile_status_<sc>。"""
        ac = AwemeClient(_client(), _acct(), http=StubTransport())

        async def _fake_profile(sec_uid):
            return {"status_code": SC_RATE_LIMITED,
                    "status_msg": "请求过于频繁，请稍后再试",
                    "user": {"uid": STUB_UID, "sec_uid": STUB_SEC_UID,
                             "nickname": STUB_NICKNAME}}

        ac.profile = _fake_profile  # type: ignore[assignment]
        out = await ac.profile_batch(STUB_SEC_UID)
        self.assertEqual(out["upstream_status"], "upstream_error")
        self.assertEqual(out["reason_code"],
                         "profile_status_%s" % SC_RATE_LIMITED)

    async def test_invalid_cookie_profile_is_fail_closed(self) -> None:
        ac = AwemeClient(_client(), _acct(scenario="invalid_cookie"),
                         http=StubTransport())
        out = await ac.profile_batch(STUB_SEC_UID)
        self.assertEqual(out["upstream_status"], "upstream_error")
        self.assertEqual(out["status_code"], SC_LOGIN_INVALID)
        self.assertIsNone(out["aweme_count"])
        self.assertIsNone(out["profile"]["nickname"])
        self.assertIsNone(out["profile"]["follower_count"])
        self.assertTrue(out["reason_code"])

    async def test_empty_profile_reports_empty_body_without_fabrication(self) -> None:
        ac = AwemeClient(_client(), _acct(scenario="empty"),
                         http=StubTransport())
        ident = await ac.resolve(STUB_SEC_UID)
        self.assertEqual(ident["upstream_status"], "empty_body")
        self.assertIsNone(ident["nickname"])
        out = await ac.profile_batch(STUB_SEC_UID)
        self.assertEqual(out["upstream_status"], "ok")
        self.assertEqual(out["reason_code"], "profile_empty")
        self.assertIsNone(out["aweme_count"])
        self.assertIsNone(out["profile"]["nickname"])

    async def test_posts_failure_returns_error_and_no_items(self) -> None:
        with mock.patch("asyncio.sleep", new=_no_sleep):
            ac = AwemeClient(_client(), _acct(scenario="rate_limited"),
                             http=StubTransport())
            posts = await ac.posts_batch(STUB_SEC_UID, max_items=10,
                                         page_size=24, resume=False)
        self.assertFalse(posts["done"])
        self.assertEqual(posts["items"], [])
        self.assertTrue(posts["error"])
        self.assertIn(str(SC_RATE_LIMITED), posts["error"])

    async def test_per_account_cookie_isolation(self) -> None:
        """同一个传输层, 不同账号 Cookie -> 不同上游结果 (证明 Cookie 真正生效)。"""
        transport = StubTransport()
        ok_ac = AwemeClient(_client(), _acct("acc-ok", scenario="ok"),
                            http=transport)
        bad_ac = AwemeClient(_client(), _acct("acc-bad", scenario="rate_limited"),
                             http=transport)
        ok_out = await ok_ac.profile_batch(STUB_SEC_UID)
        bad_out = await bad_ac.profile_batch(STUB_SEC_UID)
        self.assertEqual(ok_out["upstream_status"], "ok")
        self.assertEqual(bad_out["upstream_status"], "upstream_error")
        cookies = [c["cookie"] for c in transport.calls]
        self.assertTrue(any("stub_scenario=ok" in c for c in cookies))
        self.assertTrue(any("stub_scenario=rate_limited" in c for c in cookies))
        # 账号自己的 sessionid 不串号
        self.assertTrue(any("stub-session-acc-ok" in c for c in cookies))
        self.assertTrue(any("stub-session-acc-bad" in c for c in cookies))


# ===================================================================== 账号选择
class AccountSelectionTest(unittest.TestCase):
    """AccountStore.default() 的选择顺序 (全部落临时目录, 不碰仓库)。"""

    def setUp(self) -> None:
        self._tmp = tempfile.mkdtemp(prefix="dy-stub-acct-")
        self.addCleanup(shutil.rmtree, self._tmp, ignore_errors=True)
        box = SecretBox(os.path.join(self._tmp, "master.key"))
        self.store = AccountStore(path=os.path.join(self._tmp, "accounts.json"),
                                  box=box)

    def _add(self, label: str, owner_id: str = "admin",
             scenario: str = "ok"):
        cookies = {
            "sessionid": "s-%s" % label,
            "UIFID": "u-%s" % label,
            "webid": "7000000000000000001",
            "stub_scenario": scenario,
        }
        return self.store.add(label, cookies, owner_id=owner_id)

    def test_first_enabled_account_by_created_at_wins(self) -> None:
        a = self._add("A")
        a.created_at = 500.0
        b = self._add("B")
        b.created_at = 1000.0
        got = self.store.default(owner_id="admin", is_admin=True)
        self.assertIsNotNone(got)
        self.assertEqual(got.account_id, a.account_id)

    def test_explicit_default_wins(self) -> None:
        a = self._add("A")
        a.created_at = 500.0
        b = self._add("B")
        b.created_at = 1000.0
        self.store.set_default(b.account_id)
        got = self.store.default(owner_id="admin", is_admin=True)
        self.assertIsNotNone(got)
        self.assertEqual(got.account_id, b.account_id)

    def test_disabled_account_is_skipped(self) -> None:
        a = self._add("A")
        a.created_at = 500.0
        b = self._add("B")
        b.created_at = 1000.0
        self.store.set_enabled(a.account_id, False)
        got = self.store.default(owner_id="admin", is_admin=True)
        self.assertIsNotNone(got)
        self.assertEqual(got.account_id, b.account_id)

    def test_other_tenant_default_is_none(self) -> None:
        """别人的账号绝不能被当成默认账号回退 (fail-closed)。"""
        self._add("A", owner_id="admin")
        self.assertIsNone(self.store.default(owner_id="tenant-x", is_admin=False))


class ClientForTenantTest(unittest.TestCase):
    """client_for() 的租户隔离与 fail-closed 行为。"""

    def setUp(self) -> None:
        self._tmp = tempfile.mkdtemp(prefix="dy-stub-clientfor-")
        self.addCleanup(shutil.rmtree, self._tmp, ignore_errors=True)
        box = SecretBox(os.path.join(self._tmp, "master.key"))
        self.store = AccountStore(path=os.path.join(self._tmp, "accounts.json"),
                                  box=box)
        self.admin_acct = self.store.add(
            "admin-account",
            {"sessionid": "s-admin", "UIFID": "u-admin",
             "webid": "7000000000000000001", "stub_scenario": "ok"},
            owner_id="admin")

    def _client_for(self, account_id=None):
        with mock.patch.object(accounts_mod, "store", return_value=self.store), \
                mock.patch.object(accounts_mod.AccountClient, "build",
                                  return_value=object()):
            return accounts_mod.client_for(account_id)

    def test_anonymous_http_request_is_denied(self) -> None:
        with _as_user(None, in_http=True):
            with self.assertRaises(PermissionError):
                self._client_for()

    def test_tenant_cannot_use_other_tenant_account(self) -> None:
        with _as_user({"id": "tenant-x", "role": "user"}):
            with self.assertRaises(PermissionError):
                self._client_for(self.admin_acct.account_id)

    def test_tenant_without_own_accounts_gets_runtime_error(self) -> None:
        """租户没有自己的账号时必须报错, 绝不能静默用管理员账号。"""
        with _as_user({"id": "tenant-x", "role": "user"}):
            with self.assertRaises(RuntimeError):
                self._client_for()


if __name__ == "__main__":
    unittest.main()
