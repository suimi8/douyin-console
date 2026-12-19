# -*- coding: utf-8 -*-
"""F1 设备指纹 (fp/verifyFp) 绑定管理测试。

覆盖: 生成器格式 (按观测样本 verify_+8/8/4/4/4/12=52)、validate 好/坏例、
set_fingerprint 随机/自定义、override 覆盖 cookie 推导、两账号互不串、
扫码链路 (_qr_fingerprint/_import_qr_account) 不再复用默认账号指纹。
全部离线, 不联网。
"""
from __future__ import annotations

import json
import os
import shutil
import tempfile
import unittest
from unittest import mock

from console.accounts import AccountStore, _derive_sign_material
from console.cryptobox import SecretBox
from console.fingerprint import (GROUP_LENS, TOTAL_LEN, VERIFY_FP_RE,
                                 is_canonical, random_fingerprint,
                                 validate, validate_custom)


class FingerprintGeneratorTest(unittest.TestCase):
    """生成器必须产出观测到的真实格式结构。"""

    def test_random_returns_canonical_pair_with_equal_fp_verify(self):
        fp, vfp = random_fingerprint()
        self.assertEqual(fp, vfp)                       # 观测: fp == verifyFp
        ok, reason = validate(fp, vfp)
        self.assertTrue(ok, reason)
        self.assertTrue(VERIFY_FP_RE.match(fp))
        self.assertEqual(len(fp), TOTAL_LEN)            # 52
        self.assertEqual(len(fp.split("_")), 7)         # verify_ + 6 段
        segs = fp.split("_")[1:]
        self.assertEqual(tuple(len(s) for s in segs), GROUP_LENS)

    def test_random_is_unique(self):
        values = {random_fingerprint()[0] for _ in range(200)}
        self.assertEqual(len(values), 200)

    def test_public_returns_fingerprint_binding(self):
        tmp = tempfile.mkdtemp(prefix="dy-fp-test-")
        try:
            path = os.path.join(tmp, "accounts.json")
            st = AccountStore(path, box=SecretBox(os.path.join(tmp, "master.key")))
            st.add("a", {"sessionid": "s", "UIFID": "u"}, account_id="a")
            st.set_fingerprint("a", "random")
            pub = st.get("a").public()
            self.assertTrue(pub["fingerprint"].get("fp"))
            self.assertEqual(pub["fingerprint"]["kind"], "random")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class ValidateTest(unittest.TestCase):
    def test_good_examples(self):
        # 两个都合规但字符串不同 → 证明 validate 不强制 fp 与 verifyFp 相等
        self.assertTrue(VERIFY_FP_RE.match(
            "verify_ab12cd34_ef56gh78_1A2b_C3d4_E5f6_xYz9Ab2Cd3e4"))
        ok, reason = validate("verify_ab12cd34_ef56gh78_1A2b_C3d4_E5f6_xYz9Ab2Cd3e4",
                              random_fingerprint()[0])
        self.assertTrue(ok, reason)
        ok, reason = validate(*random_fingerprint())
        self.assertTrue(ok, reason)

    def test_bad_examples(self):
        good, _ = random_fingerprint()
        bad_prefix = "deadbeef" + good[8:]             # 等 52 长但无 verify_ 前缀
        bad_charset = "verify_abcd!fgh" + good[15:]    # 等长但含非法字符
        bad_seps = good.replace("_", "|", 1)           # 分隔结构错误
        cases = [
            ("", good),                                # fp 为空
            (good, "   "),                             # verifyFp 为空白
            (bad_prefix, good),                        # verifyFp 前缀错误
            (good, bad_prefix),
            (good + "x", good),                        # 长度 53
            (bad_charset, good),                       # 非字母数字下划线
            (bad_seps, good),                          # 分隔符错误
        ]
        for fp, vfp in cases:
            ok, reason = validate(fp, vfp)
            self.assertFalse(ok, "应拒绝 %r / %r" % (fp, vfp))
            self.assertTrue(reason)

    def test_is_canonical_matches_regex(self):
        fp, _ = random_fingerprint()
        self.assertTrue(is_canonical(fp))
        self.assertFalse(is_canonical("verify_" + "a" * 51))


class ValidateCustomTest(unittest.TestCase):
    def test_user_custom_shape_is_allowed_hard_rules_only(self):
        ok, reason = validate_custom("my-device-1", "vf-2", cookies={})
        self.assertTrue(ok, reason)

    def test_empty_rejected(self):
        ok, reason = validate_custom("", "x")
        self.assertFalse(ok)
        ok, reason = validate_custom("x", " ")
        self.assertFalse(ok)

    def test_whitespace_and_newline_rejected(self):
        for bad in ("verify_a b c", "verify_x\ny", "verify_x\ry", "verify_x\ty"):
            ok, reason = validate_custom(bad, bad)
            self.assertFalse(ok, bad)
            self.assertIn("空白", reason)

    def test_cookie_credential_values_rejected(self):
        cookies = {"sessionid": "SECRETSESSIONID123456",
                   "msToken": "M" * 64,
                   "s_v_web_id": "verify_notsecretvalue_deviceid"}
        ok, reason = validate_custom(
            "verify_xxSECRETSESSIONID123456xx", "v", cookies=cookies)
        self.assertFalse(ok)
        self.assertIn("sessionid", reason)
        ok, reason = validate_custom("v", "M" * 64, cookies=cookies)
        self.assertFalse(ok)
        self.assertIn("msToken", reason)
        # 值在凭据内部 (用户复制了 token 的一部分) 也拦
        ok, reason = validate_custom("M" * 64, "v", cookies=cookies)
        self.assertFalse(ok)
        # 设备 ID 形态 (s_v_web_id) 不是敏感凭据, 允许
        ok, reason = validate_custom(
            "verify_notsecretvalue_deviceid", "v", cookies=cookies)
        self.assertTrue(ok, reason)

    def test_no_cookies_argument_is_accepted(self):
        ok, reason = validate_custom("abc", "def")
        self.assertTrue(ok, reason)


class FingerprintBindingTest(unittest.TestCase):
    """registry: set_fingerprint / fingerprint_of / 持久化 / 覆盖推导。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="dy-fp-bind-")
        self.path = os.path.join(self.tmp, "accounts.json")
        self.key_path = os.path.join(self.tmp, "master.key")
        self.store = self._new_store()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _new_store(self):
        return AccountStore(self.path, box=SecretBox(self.key_path))

    def _add(self, aid, webid, extra=None):
        cookies = {"sessionid": "s-" + aid, "UIFID": "u-" + aid,
                   "webid": "76000000000000000000" + webid,
                   "s_v_web_id": "verify_cookie_%s_device_browser" % aid}
        cookies |= (extra or {})
        return self.store.add(aid, cookies, account_id=aid)

    def test_set_random_binds_and_overrides_cookie_derivation(self):
        a = self._add("a", "1")
        cookie_fp = a.sign_material["fp"]              # 来自 s_v_web_id
        self.assertTrue(cookie_fp.startswith("verify_cookie"))
        st_a = self.store.set_fingerprint("a", "random")
        binding = st_a.fingerprint
        self.assertEqual(binding["kind"], "random")
        ok, _ = validate(binding["fp"], binding["verify_fp"])
        self.assertTrue(ok)
        self.assertNotEqual(binding["fp"], cookie_fp)  # 覆盖 cookie 推导
        sm = self.store.get("a").sign_material
        self.assertEqual(sm["fp"], binding["fp"])
        self.assertEqual(sm["verifyFp"], binding["verify_fp"])
        # 其它物料不受影响 (G1 护栏: 只覆盖 fp/verifyFp)
        self.assertEqual(sm["webid"], a.cookies["webid"])
        self.assertEqual(sm["uifid"], a.cookies["UIFID"])

    def test_set_fingerprint_persistence_and_reload(self):
        self._add("a", "1")
        self.store.set_fingerprint("a", "random")
        first = self.store.fingerprint_of("a")
        reloaded = self._new_store()
        second = reloaded.fingerprint_of("a")
        self.assertEqual(first["fp"], second["fp"])
        self.assertEqual(second["kind"], "random")
        # 重载后 sign_material 也已应用 override
        self.assertEqual(self._new_store().get("a").sign_material["fp"],
                         first["fp"])

    def test_random_mode_idempotent_single_binding(self):
        self._add("a", "1")
        f1 = self.store.set_fingerprint("a", "random").fingerprint
        f2 = self.store.set_fingerprint("a", "random").fingerprint
        self.assertNotEqual(f1["fp"], f2["fp"])        # 重设即换指纹
        self.assertEqual(f2["kind"], "random")
        self.assertEqual(self.store.fingerprint_of("a")["fp"], f2["fp"])

    def test_custom_repeat_is_truly_idempotent(self):
        self._add("a", "1")
        fp, vfp = random_fingerprint()
        self.store.set_fingerprint("a", "custom", fp=fp, verify_fp=vfp)
        self.store.set_fingerprint("a", "custom", fp=fp, verify_fp=vfp)
        f = self.store.fingerprint_of("a")
        self.assertEqual((f["kind"], f["fp"], f["verify_fp"]),
                         ("custom", fp, vfp))

    def test_custom_validation_failure_raises_value_error(self):
        self._add("a", "1")
        # 用户自定义形状 (非观测格式) 必须被接受 —— 硬性要求之外不设限
        weird = self.store.set_fingerprint("a", "custom",
                                           fp="host^dot", verify_fp="v")
        self.assertEqual(weird.fingerprint["fp"], "host^dot")
        self.assertEqual(weird.fingerprint["kind"], "custom")
        reason = ""
        raised = False
        try:
            self.store.set_fingerprint("a", "custom",
                                       fp="ab\nx", verify_fp="v")
        except ValueError as e:
            raised = True
            reason = str(e)
        self.assertTrue(raised)
        self.assertIn("空白", reason)
        with self.assertRaises(ValueError):
            self.store.set_fingerprint("a", "custom", fp="", verify_fp="")
        # 非法 mode
        with self.assertRaises(ValueError):
            self.store.set_fingerprint("a", "?")
        # 账号不存在
        with self.assertRaises(KeyError):
            self.store.set_fingerprint("ghost", "random")

    def test_unbound_account_helpers(self):
        a = self._add("a", "1")
        self.assertIsNone(self.store.fingerprint_of("a"))
        self.assertIsNone(self.store.fingerprint_of("ghost"))
        lf = self.store.login_fingerprint("a")
        self.assertEqual(lf["kind"], "random")         # 未绑定 → 随机
        ok, _ = validate(lf["fp"], lf["verify_fp"])
        self.assertTrue(ok)

    def test_two_accounts_do_not_share_fingerprint(self):
        self._add("a", "1")
        self._add("b", "2")
        self.store.set_fingerprint("a", "custom",
                                   fp="verify_AAAAAAAAAA_01234567"
                                      "_9ABC_def0_1234_567890abcdef",
                                   verify_fp="verify_AAAAAAAAAA_01234567"
                                             "_9ABC_def0_1234_567890abcdef")
        self.store.set_fingerprint("b", "random")
        sm_a = self.store.get("a").sign_material
        sm_b = self.store.get("b").sign_material
        self.assertNotEqual(sm_a["fp"], sm_b["fp"])
        self.assertNotEqual(sm_a["verifyFp"], sm_b["verifyFp"])
        self.assertEqual(sm_a["fp"], sm_a["verifyFp"])
        # 更新 a 的 cookie 不影响 b, 且 a 的绑定保持
        self.store.update("a", cookies={"sessionid": "s2-a",
                                        "UIFID": "u2-a",
                                        "webid": "76000000000000000001"})
        check_a = self.store.get("a").sign_material
        self.assertEqual(check_a["fp"], sm_a["fp"])
        self.assertEqual(self.store.get("b").sign_material["fp"],
                         sm_b["fp"])
        # 重载仍互不串
        reload_mentions = self._new_store()
        self.assertNotEqual(reload_mentions.get("a").sign_material["fp"],
                            reload_mentions.get("b").sign_material["fp"])

    def test_update_rederives_yaml_with_binding(self):
        self._add("a", "1")
        a2 = self.store.set_fingerprint("a", "random")
        bound = a2.fingerprint["fp"]
        self.store.update("a", cookies={
            "sessionid": "s3", "UIFID": "u3",
            "webid": "76000000000000000001",
            "s_v_web_id": "verify_cookie_new_from_browser_xx"})
        sm = self.store.get("a").sign_material
        self.assertEqual(sm["fp"], bound)
        self.assertEqual(sm["verifyFp"], bound)
        self.assertEqual(sm["uifid"], "u3")

    def test_old_records_without_fingerprint_load_clean(self):
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump({"accounts": [
                {"account_id": "old1", "label": "旧",
                 "cookies": {"sessionid": "s", "UIFID": "u"}}]}, f)
        st = self._new_store()
        self.assertEqual(st.get("old1").fingerprint, {})
        self.assertNotIn("fp", st.get("old1").sign_material)
        # 该账号再登录仍走随机生成路径 (不取任何既有账号指纹)
        lf = st.login_fingerprint("old1")
        self.assertEqual(lf["kind"], "random")

    def test_derive_sign_material_applies_override_directly(self):
        cookies = {"s_v_web_id": "verify_cookie_in_driver_x"}
        sm = _derive_sign_material(cookies)
        self.assertEqual(sm["fp"], "verify_cookie_in_driver_x")
        sm2 = _derive_sign_material(cookies, fingerprint={
            "kind": "random", "fp": "verify_override_value", "verify_fp":
            "verify_override_value"})
        self.assertEqual(sm2["fp"], "verify_override_value")
        self.assertEqual(sm2["verifyFp"], "verify_override_value")
        # 旧形状 (无 fingerprint 参数) → 与历史行为一致
        sm3 = _derive_sign_material(cookies)
        self.assertEqual(sm3, sm)


class QrLoginFingerprintTest(unittest.TestCase):
    """auth_qr_start 扫码链路: 不再复用默认账号指纹 (monkeypatch 离线)。"""

    @classmethod
    def setUpClass(cls):
        import console.api as api
        cls.api = api

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="dy-fp-qr-")
        self.path = os.path.join(self.tmp, "accounts.json")
        self.st = AccountStore(self.path,
                               box=SecretBox(os.path.join(self.tmp, "mk.key")))
        self.st.add("admin", {"sessionid": "s", "UIFID": "u",
                              "webid": "76000000000000000011",
                              "s_v_web_id": "verify_admin0cookie_xxvalue"},
                    account_id="admin")
        self.admin_binding = self.st.set_fingerprint(
            "admin", "custom",
            fp="verify_admin00001_02030405_ABCD_ef01_2345_67890abcdeff",
            verify_fp="verify_admin00001_02030405_ABCD_ef01_2345_67890abcdeff")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _patched(self):
        return mock.patch.multiple(
            self.api, store=lambda: self.st,
            _rebind_account_runtime=lambda *a, **k: None,
            _kick_im_sync_after_login=lambda *a, **k: None,
            create=True)

    def test_qr_without_account_id_never_uses_admin_fingerprint(self):
        """不带 account_id → 随机生成, 绝不等于默认账号的绑定/cookie 指纹。"""
        with self._patched():
            lf = self.api._qr_fingerprint({})
        self.assertEqual(lf["kind"], "random")
        self.assertNotEqual(lf["fp"], self.admin_binding.fingerprint["fp"])
        self.assertNotEqual(lf["fp"],
                            self.st.get("admin").cookies["s_v_web_id"])
        ok, _ = validate(lf["fp"], lf["verify_fp"])
        self.assertTrue(ok)

    def test_qr_with_account_id_reuses_that_accounts_binding(self):
        with self._patched():
            lf = self.api._qr_fingerprint({"account_id": "admin"})
        self.assertEqual(lf["kind"], "bound")
        self.assertEqual(lf["fp"], self.admin_binding.fingerprint["fp"])
        self.assertEqual(lf["verify_fp"],
                         self.admin_binding.fingerprint["verify_fp"])

    def test_import_binds_session_fingerprint_only_if_absent(self):
        """扫码导入: 新账号无绑定 → 绑定本次会话指纹; 已绑定 → 保持不动。"""
        self.st.add("b", {"sessionid": "s-b", "UIFID": "u-b",
                          "webid": "76000000000000000012"}, account_id="b")
        fp, vfp = random_fingerprint()
        with self._patched():
            out = self.api._import_qr_account(
                {"cookies": self.st.get("b").cookies, "user": {}, "uid": ""},
                "label", fingerprint=(fp, vfp))
        self.assertTrue(out.get("account_id"))
        bound = self.st.fingerprint_of("b")
        self.assertEqual(bound["fp"], fp)              # 会话指纹写进绑定
        self.assertEqual(bound["verify_fp"], vfp)
        self.assertEqual(bound["kind"], "random")
        # 已有绑定的账号 (admin) 再导入不覆盖
        fp2, vfp2 = random_fingerprint()
        with self._patched():
            self.api._import_qr_account(
                {"cookies": self.st.get("admin").cookies, "user": {}},
                "l2", fingerprint=(fp2, vfp2))
        self.assertEqual(self.st.fingerprint_of("admin")["fp"],
                         self.admin_binding.fingerprint["fp"])

    def test_unbound_account_import_leaves_existing_binding_alone(self):
        """导入不覆盖 admin 的既有绑定; 只给无绑定的 c 写新绑定。"""
        admin_fp = self.st.fingerprint_of("admin")["fp"]
        self.st.add("c", {"sessionid": "s-c", "UIFID": "u-c",
                          "webid": "76000000000000000013"}, account_id="c")
        fp, vfp = random_fingerprint()
        with self._patched():
            self.api._import_qr_account(
                {"cookies": self.st.get("c").cookies, "user": {}}, "l3",
                fingerprint=(fp, vfp))
        self.assertEqual(self.st.fingerprint_of("admin")["fp"], admin_fp)
        self.assertFalse(self.st.fingerprint_of("admin")["fp"] == fp)
        self.assertEqual(self.st.fingerprint_of("c")["fp"], fp)


if __name__ == "__main__":
    unittest.main()
