# -*- coding: utf-8 -*-
"""F1 V3 审计修复回归: set_fingerprint random 显式传值必须过硬性校验。

对应缺陷 D4 (2026-10-21 V3 静态深梳):
* mode=random + 显式 fp 曾完全绕过校验 —— 把 cookie 凭据值 (如
  sessionid) 直接粘进指纹字段也能入库, 而指纹值会随请求 URL 参数对外
  下发, 等于把凭据暴露进请求 (与模块 docstring "自定义模式的硬性拦截"
  的承诺不一致, 只是因为走了 random 通道而漏拦)。

修复后 random+explicit 与 custom 同规: 非空、无空白/换行、不含凭据值。
自动生成路径 (不传 fp) 永远 canonical, 不受影响; 扫码会话指纹绑定
(_bind_qr_fingerprint 传入 random_fingerprint 产物) 也不受影响。
全部离线, 不联网。
"""
import os
import shutil
import tempfile
import unittest

from console.accounts import AccountStore
from console.cryptobox import SecretBox
from console.fingerprint import random_fingerprint


class RandomExplicitFingerprintGuardTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="dy-fp-randguard-")
        self.store = AccountStore(
            os.path.join(self.tmp, "accounts.json"),
            box=SecretBox(os.path.join(self.tmp, "master.key")))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _account(self, cookies=None):
        self.store.add("a", cookies or {
            "sessionid": "SECRETSESSIONID123456",
            "UIFID": "u", "webid": "76000000000000000021",
        }, account_id="a")
        return "a"

    def test_random_explicit_cookie_credential_value_rejected(self):
        aid = self._account()
        with self.assertRaises(ValueError) as ctx:
            self.store.set_fingerprint(aid, "random",
                                       fp="SECRETSESSIONID123456",
                                       verify_fp="SECRETSESSIONID123456")
        self.assertIn("凭据", str(ctx.exception))
        self.assertIsNone(self.store.fingerprint_of(aid))
        self.assertNotIn("fp", self.store.get(aid).sign_material)

    def test_random_explicit_ms_token_value_rejected(self):
        aid = self._account(cookies={"sessionid": "SECRETSESSIONID123456",
                                     "UIFID": "u", "msToken": "M" * 64,
                                     "webid": "76000000000000000022"})
        with self.assertRaises(ValueError):
            self.store.set_fingerprint(aid, "random", fp="sub" + "M" * 64)
        self.assertIsNone(self.store.fingerprint_of(aid))

    def test_random_explicit_whitespace_rejected(self):
        aid = self._account()
        for bad, vfp in (("verify_a b c", None), ("x\ny", "v")):
            with self.assertRaises(ValueError) as ctx:
                self.store.set_fingerprint(aid, "random", fp=bad,
                                           verify_fp=vfp or bad)
            self.assertIn("空白", str(ctx.exception))

    def test_random_generated_still_works_and_binds(self):
        aid = self._account()
        a = self.store.set_fingerprint(aid, "random")
        fp, vfp = random_fingerprint()
        ok = (a.fingerprint["kind"] == "random" and bool(a.fingerprint["fp"])
              and a.sign_material["fp"] == a.fingerprint["fp"])
        self.assertTrue(ok)
        # canonical 显式SESSION(扫码链路形态) 也放行
        a2 = self.store.set_fingerprint(aid, "random", fp=fp, verify_fp=vfp)
        self.assertEqual(a2.fingerprint["fp"], fp)
        self.assertEqual(a2.sign_material["verifyFp"], vfp)

    def test_custom_channel_unchanged(self):
        aid = self._account()
        with self.assertRaises(ValueError):
            self.store.set_fingerprint(aid, "custom",
                                       fp="SECRETSESSIONID123456",
                                       verify_fp="v")
        weird = self.store.set_fingerprint(aid, "custom",
                                           fp="host^dot", verify_fp="v")
        self.assertEqual(weird.fingerprint["fp"], "host^dot")


if __name__ == "__main__":
    unittest.main()
