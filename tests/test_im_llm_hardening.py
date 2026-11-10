# -*- coding: utf-8 -*-
"""IM/LLM/直播支撑域安全加固离线测试。

覆盖 2026-11-06 审计的 9 项:
P2-13 桌面通道发信收口 / P2-14 LLM 预算内聚 / P3-8 取消配额泄漏 /
P3-10 comment_ai 回退方向 / P3-14 音频设备防注入 / P3-15 room_id 清洗 /
P3-16 拉流 URL 白名单 / P3-17 临时目录 / P3-18 CDP 来源白名单。

全程离线: 绝不触网、绝不真实 IM 发送 (P3-8 用替身页面在发送前挂起)。
"""
import asyncio
import os
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace

from console import attested_page, capture_cli, desktop, live_push
from console import live_recorder
from console.auth_live import _PROFILE_ROOT as LIVE_PROFILE_ROOT
from console.auth_qr_browser import _PROFILE_ROOT as QR_PROFILE_ROOT
from console.auth_qr_browser import profile_dir as qr_profile_dir
from console.comment_ai import CommentAI
from console.im_desktop import DesktopIMClient

from console.im_limits import current as im_current
from console.im_send import IMSender, SendBlocked
from console.im_store import IMMessageStore
from console.llm_router import BUDGET, LLMCallError, LLMRouter
from console.store import Store


class TestP213DesktopSendBlocked(unittest.IsolatedAsyncioTestCase):
    """P2-13: 桌面通道 send_text 必须入口即拒, 不再是零闸死代码。"""

    async def test_send_text_always_blocked(self):
        c = DesktopIMClient({}, device_id="dev", install_id="1")
        with self.assertRaises(SendBlocked) as cm:
            await c.send_text("conv-1", 1, 2, "hello")
        self.assertEqual(cm.exception.layer, "desktop_send_disabled")
        self.assertIn("P2-13", str(cm.exception))

    async def test_send_text_blocked_even_with_confirm(self):
        # 收口是无条件的: 即使调用方显式 confirm 也不放行 —— 接 SendGate
        # 之前桌面通道不允许有任何发送路径。
        c = DesktopIMClient({})
        with self.assertRaises(SendBlocked):
            await c.send_text("conv-1", 1, 2, "hello",
                              client_message_id="cmid-1")


class TestP214BudgetCohesion(unittest.IsolatedAsyncioTestCase):
    """P2-14: 调用方不传预算时 Router 自己读全局设置, 显式传参仍可覆盖。"""

    async def asyncSetUp(self):
        db = os.path.join(tempfile.mkdtemp(prefix="dy-llm-budget-"), "c.db")
        self.st = Store(db)
        await self.st.start()
        # 替身 registry: 预算拦截发生在 resolve_chain 之前, 只需要 store。
        self.reg = SimpleNamespace(store=self.st, resolve_chain=lambda *_: [])

    async def asyncTearDown(self):
        await self.st.close()

    async def _chat(self, router, **kw):
        return await router.chat([{"role": "user", "content": "hi"}], **kw)

    async def test_store_backed_budget_blocks_third_call(self):
        # 预算=2 落库后, Router 不传 budget_calls_per_hour 也要受约束。
        await self.st.set_setting("cfg.ai.budget_per_hour_calls", 2,
                                  by="test-setup")
        # set_setting 走异步写队列, flush 后同步读 (get_setting) 才可见。
        await self.st.flush()
        r = LLMRouter(self.reg)
        for _ in range(2):
            with self.assertRaises(LLMCallError) as cm:
                await self._chat(r)
            self.assertNotEqual(cm.exception.kind, BUDGET)
        with self.assertRaises(LLMCallError) as cm:
            await self._chat(r)
        self.assertEqual(cm.exception.kind, BUDGET)

    async def test_settings_get_injection(self):
        r = LLMRouter(self.reg, settings_get=lambda k, d=0: 3)
        for _ in range(3):
            with self.assertRaises(LLMCallError) as cm:
                await self._chat(r)
            self.assertNotEqual(cm.exception.kind, BUDGET)
        with self.assertRaises(LLMCallError) as cm:
            await self._chat(r)
        self.assertEqual(cm.exception.kind, BUDGET)

    async def test_explicit_budget_overrides_settings(self):
        await self.st.set_setting("cfg.ai.budget_per_hour_calls", 99,
                                  by="test-setup")
        r = LLMRouter(self.reg, settings_get=lambda k, d=0: 99)
        with self.assertRaises(LLMCallError):
            await self._chat(r, budget_calls_per_hour=1)
        # 显式传 1: 第二次就该被预算拦下 (显式传参优先于全局设置)。
        with self.assertRaises(LLMCallError) as cm:
            await self._chat(r, budget_calls_per_hour=1)
        self.assertEqual(cm.exception.kind, BUDGET)

    async def test_zero_budget_stays_unlimited(self):
        # 默认 0=不限 (向后兼容): 存量部署不配置预算时行为不变。
        r = LLMRouter(self.reg, settings_get=lambda k, d=0: 0)
        for _ in range(5):
            with self.assertRaises(LLMCallError) as cm:
                await self._chat(r)
            self.assertNotEqual(cm.exception.kind, BUDGET)


class TestP38CancelledRelease(unittest.IsolatedAsyncioTestCase):
    """P3-8: asyncio 取消时预占配额必须立刻释放, 不能挂到 TTL 自愈。"""

    def setUp(self):
        db = os.path.join(tempfile.mkdtemp(prefix="dy-imlim-"), "im.db")
        self.store = IMMessageStore(db)
        import console.im_limits as lim
        self._lim_mod = lim
        self._old_shared = lim._SHARED
        lim._SHARED = self.store

    def tearDown(self):
        self._lim_mod._SHARED = self._old_shared

    @staticmethod
    def _allow_all(key, default=None):
        # 闸门替身: 只放行到真实发送段 (测试仍不会触网 —— 页面替身在
        # CDP 传输第一步挂起, 等待被取消)。
        return {
            "security.allow_write": True,
            "security.allow_order": True,
            "im.kill_switch": False,
            "im.mode": "auto_full",
            "im.rate_limit_per_min": 3,
            "im.daily_limit": 50,
            "im.require_human_confirm": False,
            "im.allow_protocol_send": True,
        }.get(key, default)

    def _patch_browser_side(self):
        # 把发送链路上可能触网/拉浏览器的物料全部换成替身: 取消测试只
        # 关心「取消 → 配额释放」, 不允许任何真实外部副作用。
        self._entered = threading.Event()
        self._release = threading.Event()
        entered = self._entered
        release = self._release

        class _Page:
            def is_ready(self):
                return True

            def apply_cookies(self, cookies):
                # 在线程池线程里跑: 先标记「已到达取消点」, 再挂起等待
                # 测试取消后放行退出 (避免 executor 线程滞留拖慢收尾)。
                entered.set()
                release.wait(timeout=5)

            def post_protobuf(self, *a, **k):
                raise AssertionError("测试中绝不应走到真实发送")

        self._page = _Page()
        self._patched = []
        self._patch(attested_page, "get_page", lambda: self._page)
        try:
            from console import accounts
            self._patch(accounts, "store", lambda: None)
        except Exception:
            pass
        try:
            from console import identity_token
            async def _boom(*a, **k):
                raise RuntimeError("测试替身")
            self._patch(identity_token, "get", _boom)
        except Exception:
            pass
        try:
            from console import tg_live
            def _raise(*a, **k):
                raise RuntimeError("测试替身")
            self._patch(tg_live, "headers_for", _raise)
            self._patch(tg_live, "dtrait", _raise)
        except Exception:
            pass

    def _patch(self, mod, name, repl):
        self._patched.append((mod, name, getattr(mod, name)))
        setattr(mod, name, repl)

    def _unpatch(self):
        self._release.set()
        for mod, name, old in reversed(self._patched):
            setattr(mod, name, old)
        self._patched = []

    async def test_cancel_releases_reserved_quota(self):
        self._patch_browser_side()
        try:
            sender = IMSender({"sessionid": "x"}, self_uid="u1",
                              settings_get=self._allow_all,
                              account_id="acct-p38")
            task = asyncio.create_task(sender.send_text(
                "peer-1", "hello", ticket="t", conversation_short_id=1,
                conversation_type=1, dry_run=False, confirm=True))
            # 等发送协程走到 CDP 传输第一步 (配额已预占), 再取消。
            # 必须经 to_thread 等 Event —— 直接 wait 会阻塞事件循环,
            # 协程反而无法推进到取消点。
            self.assertTrue(await asyncio.to_thread(self._entered.wait, 10))
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            self._release.set()
            # 取消后配额必须归零 (预占被 release), 而不是挂在 reserved。
            counts = im_current(account_id="acct-p38")
            self.assertEqual(counts["day_used"], 0, counts)
            self.assertEqual(counts["minute_used"], 0, counts)
        finally:
            self._unpatch()

    async def test_cancelled_error_not_wrapped_as_send_error(self):
        self._patch_browser_side()
        try:
            sender = IMSender({"sessionid": "x"}, self_uid="u1",
                              settings_get=self._allow_all,
                              account_id="acct-p38b")
            task = asyncio.create_task(sender.send_text(
                "peer-1", "hello", ticket="t", conversation_short_id=1,
                conversation_type=1, dry_run=False, confirm=True))
            self.assertTrue(await asyncio.to_thread(self._entered.wait, 10))
            task.cancel()
            # 取消语义必须原样传播, 不能被包装成 SendError。
            with self.assertRaises(asyncio.CancelledError):
                await task
        finally:
            self._unpatch()


class _CfgEmpty:
    """精简 settings 替身: 所有键都缺省, 只回退默认值。"""

    def get(self, key, default=None):
        return default


class _CfgExplicit:
    """显式配置替身: 验证显式设置仍然覆盖回退默认值。"""

    def get(self, key, default=None):
        return {"comment_ai.dry_run": False,
                "comment_ai.require_approval": False}.get(key, default)


class TestP310CommentAIFallback(unittest.TestCase):
    """P3-10: comment_ai 本地回退默认值必须与 settings.DEFAULTS 同方向。"""

    def _ai(self, settings):
        return CommentAI(store=None, settings=settings,
                         router_getter=lambda: None, aw_getter=None)

    def test_missing_keys_fall_back_safe(self):
        cfg = self._ai(_CfgEmpty()).cfg()
        self.assertTrue(cfg["dry_run"], "缺省必须回到只出草稿 (fail-safe)")
        self.assertFalse(cfg["auto_send"])
        self.assertTrue(cfg["require_approval"], "缺省必须要求人工审批")

    def test_explicit_values_still_override(self):
        cfg = self._ai(_CfgExplicit()).cfg()
        self.assertFalse(cfg["dry_run"])
        self.assertFalse(cfg["require_approval"])

    def test_account_scoped_missing_keys_fall_back_safe(self):
        # 账号级配置缺键时同样落到安全回退值 (两级 _get 都要兜住)。
        cfg = self._ai(_CfgEmpty()).cfg("acct-1")
        self.assertTrue(cfg["dry_run"])
        self.assertTrue(cfg["require_approval"])


class TestP314AudioDeviceValidate(unittest.TestCase):
    """P3-14: API 传入的音频设备名必须过枚举/白名单校验。"""

    def setUp(self):
        self._old = live_push.list_audio_devices

    def tearDown(self):
        live_push.list_audio_devices = self._old

    @staticmethod
    def _enum(ok, devices):
        return lambda: {"ok": ok, "devices": devices, "error": ""}

    def test_enum_hit_passes(self):
        live_push.list_audio_devices = self._enum(True, ["麦克风 (Realtek)"])
        self.assertEqual(live_push.validate_audio_device("麦克风 (Realtek)"),
                         "麦克风 (Realtek)")

    def test_enum_miss_falls_back_to_whitelist(self):
        # 枚举未命中不硬拒: 走白名单兜底, 本机未装的虚拟声卡等合法名放行。
        live_push.list_audio_devices = self._enum(True, ["麦克风 (Realtek)"])
        self.assertEqual(
            live_push.validate_audio_device("virtual-audio-capturer"),
            "virtual-audio-capturer")

    def test_enum_miss_injection_still_rejected(self):
        # 枚举未命中 + 注入字符: 白名单兜底必须拦下 (dshow 选项篡改)。
        live_push.list_audio_devices = self._enum(True, ["麦克风 (Realtek)"])
        with self.assertRaises(ValueError):
            live_push.validate_audio_device("dev:pin=2")

    def test_injection_strings_rejected(self):
        # dshow 子选项分隔符 ``:`` 与引号注入必须被拒 (枚举不可用时的
        # 白名单兜底路径)。
        live_push.list_audio_devices = self._enum(False, [])
        for bad in ('a:"b', "audio=dev:pin=2", "dev:pin=2", 'x"y'):
            with self.assertRaises(ValueError, msg=bad):
                live_push.validate_audio_device(bad)

    def test_normal_chinese_name_passes_without_enum(self):
        live_push.list_audio_devices = self._enum(False, [])
        self.assertEqual(
            live_push.validate_audio_device("立体声混音 (Realtek)"),
            "立体声混音 (Realtek)")

    def test_none_and_blank_mean_auto(self):
        live_push.list_audio_devices = self._enum(False, [])
        self.assertIsNone(live_push.validate_audio_device(None))
        self.assertIsNone(live_push.validate_audio_device("  "))


class TestP315RoomPattern(unittest.TestCase):
    """P3-15: room_id 拼进 strftime 模板前必须清洗, 防路径穿越。"""

    def test_normal_room_id(self):
        p = live_recorder._room_pattern("主播甲", "123456")
        self.assertEqual(p, "主播甲_123456_%Y%m%d_%H%M%S.mp4")

    def test_slash_traversal_room_id_sanitized(self):
        p = live_recorder._room_pattern("主播", "../../etc/passwd")
        for ch in '\\/:*?"<>|\r\n\t':
            self.assertNotIn(ch, p, p)
        self.assertFalse(p.startswith("."), p)
        # 产出文件名只落在主播目录下, 不含目录分隔符。
        self.assertNotIn("..", p.split("_")[1:2][0] if "_" in p else p)

    def test_backslash_traversal_room_id_sanitized(self):
        p = live_recorder._room_pattern("主播", "a..\\..b")
        self.assertNotIn("\\", p, p)
        self.assertNotIn("/", p, p)
        self.assertNotIn(":", p, p)

    def test_garbage_room_id_falls_back(self):
        p = live_recorder._room_pattern("主播", "../..")
        # 全部片段非法 → 走 fallback, 不会拼出 "主播__%Y" 这种空洞名。
        self.assertIn("room_", p, p)


class TestP316StreamUrlWhitelist(unittest.TestCase):
    """P3-16: 拉流 URL 必须是 http(s)/rtmp(s), 其余协议拒录。"""

    def test_file_scheme_rejected(self):
        with self.assertRaises(RuntimeError):
            live_recorder.check_stream_url("file:///C:/Windows/system.ini")

    def test_local_and_empty_rejected(self):
        for bad in ("", None, "  ", "/local/path.flv",
                    "data:text/plain,x", "ftp://x/y.flv"):
            with self.assertRaises(RuntimeError, msg=str(bad)):
                live_recorder.check_stream_url(bad)

    def test_allowed_schemes_pass(self):
        for ok in ("http://x/flv/123_h.f8v?wsSecret=a",
                   "https://pull-flv.example.com/stream.flv",
                   "rtmp://push.example.com/live/room",
                   "rtmps://push.example.com/live/room"):
            self.assertEqual(live_recorder.check_stream_url(ok), ok)


class TestP317TempDirs(unittest.TestCase):
    """P3-17: 临时目录按语义迁移 —— 复用状态进 console/data, 纯临时 mkdtemp。"""

    def test_attested_profile_in_console_data(self):
        # 承载复用状态 (页面会话/登录物料): 必须持久且不在系统 TEMP。
        p = attested_page.PROFILE_DIR
        self.assertEqual(p.name, "attested_profile")
        self.assertIn("data", p.parts)
        self.assertNotIn(str(Path(tempfile.gettempdir())), str(p))

    def test_live_login_profiles_in_console_data(self):
        # auth_live 的 profile 必须持久 (设备指纹), 同样迁 console/data。
        self.assertIn("data", LIVE_PROFILE_ROOT.parts)
        self.assertNotIn(str(Path(tempfile.gettempdir())),
                         str(LIVE_PROFILE_ROOT))

    def test_qr_profile_dir_unique_per_launch(self):
        # 纯临时 (每次启动重建): mkdtemp 保证名字不可预测且唯一。
        a = qr_profile_dir(9001)
        b = qr_profile_dir(9001)
        self.assertNotEqual(a, b)
        self.assertTrue(str(a).startswith(str(QR_PROFILE_ROOT)))
        self.assertIn("profile-9001-", a.name)

    def test_desktop_backend_log_unique(self):
        a = desktop.Backend(1234).log_path
        b = desktop.Backend(1234).log_path
        self.assertNotEqual(a, b)
        self.assertIn("douyin-console-backend-1234-", a.name)
        self.assertTrue(a.name.endswith(".log"))

    def test_capture_cli_profile_unique(self):
        a = capture_cli.new_profile()
        b = capture_cli.new_profile()
        self.assertNotEqual(a, b)
        self.assertIn("chrome-capture-cli-", a.name)


class TestP318CdpOriginWhitelist(unittest.TestCase):
    """P3-18: attested_page 拉起 Edge 的 CDP 必须收紧来源白名单。"""

    def test_remote_allow_origins_flag_present(self):
        profile = Path("some/profile")
        args = attested_page._chrome_launch_args("edge.exe", 9222, profile)
        self.assertIn("--remote-allow-origins=http://127.0.0.1", args)
        self.assertIn("--remote-debugging-port=9222", args)
        # profile 以 str() 拼接 (Windows 下是反斜杠), 不假设分隔符方向。
        self.assertIn("--user-data-dir=%s" % profile, args)

    def test_flag_matches_auth_qr_browser_alignment(self):
        # 与 auth_qr_browser._launch 已收紧实现对齐: 都是只允许本机来源。
        args = attested_page._chrome_launch_args("e", 1, Path("p"))
        flag = [a for a in args if a.startswith("--remote-allow-origins=")]
        self.assertEqual(len(flag), 1)
        origins = flag[0].split("=", 1)[1]
        self.assertTrue(all(
            o.startswith("http://127.0.0.1") for o in origins.split(",")))


if __name__ == "__main__":
    unittest.main()