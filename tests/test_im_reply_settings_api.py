# -*- coding: utf-8 -*-
"""F3 V3 审计修复回归: /api/im/auto_reply PATCH 每账号覆写字段校验。

对应缺陷 D3 (2026-10-21 V3 静态深梳):
* 每账号路径 (im.accounts.<aid>.auto_reply_*) 不在 BOUNDS/ENUMS 里,
  逐路径校验落空 → peer_cooldown_s=-5 / engine="bogus" 直接入库:
  负冷却=冷却失效, 非法 engine 进发送链。
* 旧实现逐字段写库, 中途失败 → 前面的字段已落库 (半截写入)。

修复后: 写入前对全部字段按全局 im.auto_reply_* 同规预检, 一次报错、
零落库。全部离线, 不联网。
"""
from __future__ import annotations

import os
import shutil
import tempfile
import unittest

import console.api as api_mod
from console import settings as _settings_mod
from console.accounts import AccountStore
from console.auth import current_user_var
from console.cryptobox import SecretBox
from console.settings import Settings
from console.store import Store
from fastapi import HTTPException


class PrevalidationTest(unittest.TestCase):
    """route 前置的纯函数: _validate_auto_reply_fields 直测。"""

    def test_negative_cooldown_rejected(self):
        err = api_mod._validate_auto_reply_fields({"peer_cooldown_s": -5})
        self.assertTrue(err and "peer_cooldown_s" in err and "0" in err)

    def test_engine_enum_rejected_and_valid_ok(self):
        self.assertIn("engine", api_mod._validate_auto_reply_fields(
            {"engine": "bogus"}))
        self.assertIsNone(api_mod._validate_auto_reply_fields(
            {"engine": "template"}))

    def test_bounds_enforced(self):
        self.assertIn("max_per_hour", api_mod._validate_auto_reply_fields(
            {"max_per_hour": 0}))
        self.assertIn("max_per_hour", api_mod._validate_auto_reply_fields(
            {"max_per_hour": 501}))
        self.assertIn("max_chars", api_mod._validate_auto_reply_fields(
            {"max_chars": 10}))
        self.assertIn("context_turns", api_mod._validate_auto_reply_fields(
            {"context_turns": 31}))

    def test_none_and_free_text_fields_pass(self):
        self.assertIsNone(api_mod._validate_auto_reply_fields(
            {"engine": None, "persona": "碎米", "whitelist": " , 123 "}))

    def test_mapping_covers_every_bounded_field(self):
        from console.api import _AUTO_REPLY_FIELD_GLOBAL_PATH
        for field, path in _AUTO_REPLY_FIELD_GLOBAL_PATH.items():
            self.assertTrue(path.startswith("im.auto_reply_"), field)
            if field == "engine":
                # 字符串枚举走 ENUMS; 其余数值字段走 BOUNDS
                self.assertIn(path, _settings_mod.ENUMS, path)
            else:
                self.assertIn(path, _settings_mod.BOUNDS, path)


class PatchRouteTest(unittest.IsolatedAsyncioTestCase):
    """HTTP 层: 校验失败 → 400 且任何字段都不落库; 合法值正常写入。"""

    async def asyncSetUp(self):
        self.tmp = tempfile.mkdtemp(prefix="dy-v3-api-")
        self.db = os.path.join(self.tmp, "c.db")
        self.st = Store(self.db)
        await self.st.start()
        self.sg = Settings(self.st).load()
        self.accts = AccountStore(
            os.path.join(self.tmp, "accounts.json"),
            box=SecretBox(os.path.join(self.tmp, "master.key")))
        self.accts.add("默认账号", {"sessionid": "offline-test-cookie"},
                       account_id="a1")
        self.fail_persona = False
        real_get = self.sg.get
        self.sg.get = real_get
        real_set = self.sg.set

        async def set_with_mode(path, value, by="test"):
            if self.fail_persona and path.endswith("persona"):
                return {"ok": False, "error": "模拟中途失败"}
            return await real_set(path, value, by=by)
        self.sg.set = set_with_mode  # type: ignore

        api_mod._state.pop("auto_replier", None)
        self.addCleanup(lambda: api_mod._state.pop("auto_replier", None))
        for name, fn in (("store", lambda: self.accts),
                         ("_store", lambda: self.st),
                         ("_settings", lambda: self.sg)):
            old = getattr(api_mod, name)
            self.addCleanup(setattr, api_mod, name, old)
            setattr(api_mod, name, fn)

        # 直调端点函数绕过了 TokenAuth 中间件 —— 显式注入 admin 身份模拟
        # "已通过鉴权"的调用方 (2026-11-06 P0-1 修复后 _tenant_scope 为
        # fail-closed: 无身份返回空租户 → 跨租户 403, 不再回退 admin)。
        self._cv_tok = current_user_var.set(
            {"id": "admin", "username": "admin", "role": "admin",
             "status": "active"})

    async def asyncTearDown(self):
        current_user_var.reset(self._cv_tok)
        await self.st.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    async def test_rejected_fields_persist_nothing(self):
        body = api_mod.AutoReplyIn(
            account_id="a1", peer_cooldown_s=-5, persona="碎米",
            max_chars=400)
        with self.assertRaises(HTTPException) as ctx:
            await api_mod.im_auto_reply_set(body)
        self.assertEqual(ctx.exception.status_code, 400)
        await self.st.flush()
        for path in ("im.accounts.a1.auto_reply_peer_cooldown_s",
                     "im.accounts.a1.auto_reply_persona",
                     "im.accounts.a1.auto_reply_max_chars"):
            self.assertIsNone(self.sg.get(path), path)

    async def test_valid_fields_persist(self):
        body = api_mod.AutoReplyIn(
            account_id="a1", peer_cooldown_s=30, persona="碎米",
            engine="template", whitelist="1, 2, ", enabled=True,
            allow_refusal=False)
        r = await api_mod.im_auto_reply_set(body)
        self.assertTrue(r["ok"])
        self.assertEqual(
            self.sg.get("im.accounts.a1.auto_reply_peer_cooldown_s"), 30)
        self.assertEqual(
            self.sg.get("im.accounts.a1.auto_reply_whitelist"), "1, 2, ")
        self.assertFalse(self.sg.get("im.accounts.a1.auto_reply_allow_refusal"))
        self.assertTrue(self.sg.get("im.accounts.a1.auto_reply_enabled"))

    async def test_engine_bogus_rejected(self):
        body = api_mod.AutoReplyIn(account_id="a1", engine="bogus")
        with self.assertRaises(HTTPException) as ctx:
            await api_mod.im_auto_reply_set(body)
        self.assertEqual(ctx.exception.status_code, 400)
        self.assertIn("engine", ctx.exception.detail)
        await self.st.flush()
        self.assertIsNone(self.sg.get("im.accounts.a1.auto_reply_engine"))

    async def test_mid_failure_leaves_no_partial_write(self):
        """中途失败也零残留 (预检挡已知非法, sg.set 失败是最后防线)。"""
        self.fail_persona = True
        body = api_mod.AutoReplyIn(
            account_id="a1", peer_cooldown_s=45, persona="碎米")
        with self.assertRaises(HTTPException) as ctx:
            await api_mod.im_auto_reply_set(body)
        self.assertEqual(ctx.exception.status_code, 400)
        await self.st.flush()
        self.assertIsNone(
            self.sg.get("im.accounts.a1.auto_reply_peer_cooldown_s"),
            "中途失败的先前字段不得残留")
        self.fail_persona = False


if __name__ == "__main__":
    unittest.main()
