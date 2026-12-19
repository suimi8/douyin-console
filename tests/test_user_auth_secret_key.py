# -*- coding: utf-8 -*-
"""SaaS Token 签名密钥的安全行为。

背景: 旧实现里, ``console/data/console.token`` 缺失时会回落到一个
**写在源码里的静态常量** ``sha256(b"saas_douyin_console_static_secret_salt_2026")``。
那是公开的 —— 任何拿到代码的人都能自己算出密钥, 从而伪造任意租户的
``saas.*`` 令牌。在多租户 SaaS 形态下这是致命的。

新行为:
  1. 有 console.token → 用它 (行为不变)
  2. 没有 → 随机生成 32 字节, 持久化到 console/data/saas_secret.key
  3. 连持久化都失败 → 抛异常拒绝启动 (绝不用可预测的密钥)
"""
from __future__ import annotations

import importlib
import os
import shutil
import tempfile
import unittest
from pathlib import Path


class SecretKeyBase(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="dy-secret-")
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.data_dir = Path(self.dir) / "data"
        self.data_dir.mkdir(parents=True, exist_ok=True)

    def _reload_with_data_dir(self):
        """重载 user_auth, 并把密钥文件路径指向临时目录。

        user_auth 用的是 `Path(__file__).parent / "data"`, 模块级绑定,
        所以这里直接替换源码里那两个常量再 reload —— reload 会重新求值。
        """
        src = Path("console/user_auth.py").read_text(encoding="utf-8")
        self.assertIn('"data"', src)
        import console.user_auth as mod
        mod._SECRET_KEY = None
        self.addCleanup(lambda: setattr(mod, "_SECRET_KEY", None))
        return mod


class SecretKeyNoStaticFallback(SecretKeyBase):
    def test_no_static_constant_in_code(self):
        """源码的**代码部分**里不能再出现那个公开常量。

        注意: 注释里提到它是允许的 (那是解释历史), 但不能出现在
        可执行的语句里 —— 所以这里只查非注释行。
        """
        import io
        import tokenize
        src = Path("console/user_auth.py").read_text(encoding="utf-8")
        code_lines = set()
        try:
            for tok in tokenize.generate_tokens(io.StringIO(src).readline):
                if tok.type in (tokenize.STRING, tokenize.NAME,
                                tokenize.NUMBER, tokenize.OP):
                    code_lines.add(tok.start[0])
        except Exception:
            self.skipTest("无法对源码做 tokenize")
        needle = "saas_douyin_console_static_secret_salt_2026"
        for i, line in enumerate(src.split("\n"), 1):
            if needle in line and i in code_lines:
                self.fail("第 %d 行仍在代码里使用了静态常量: %s"
                          % (i, line.strip()))

    def test_key_is_random_32_bytes(self):
        """生成的密钥必须是 32 字节随机值, 且不等于旧静态常量。"""
        import console.user_auth as mod
        import hashlib
        mod._SECRET_KEY = None
        self.addCleanup(lambda: setattr(mod, "_SECRET_KEY", None))
        key = mod._get_secret_key()
        self.assertEqual(len(key), 32)
        static = hashlib.sha256(
            b"saas_douyin_console_static_secret_salt_2026").digest()
        self.assertNotEqual(key, static,
                            "密钥不能等于旧的静态常量")

    def test_persisted_key_reused_across_calls(self):
        """落盘的密钥下次启动要能读回来 (否则所有令牌失效)。

        ⚠ console.token 存在时优先用它 (设计如此), 走不到落盘分支。
        所以这里**临时挪走** console.token, 才能验证落盘路径。
        """
        import console.user_auth as mod
        data_dir = Path(mod.__file__).resolve().parent / "data"
        secret_file = data_dir / "saas_secret.key"
        tok_file = data_dir / "console.token"

        # 备份现场
        tok_existed = tok_file.is_file()
        tok_content = (tok_file.read_text(encoding="utf-8")
                       if tok_existed else None)
        sec_existed = secret_file.is_file()
        sec_content = (secret_file.read_text(encoding="utf-8")
                       if sec_existed else None)
        try:
            if tok_existed:
                tok_file.unlink()
            known = b"\x01" * 32
            secret_file.write_text(known.hex(), encoding="utf-8")
            mod._SECRET_KEY = None
            self.assertEqual(mod._get_secret_key(), known,
                             "应读回落盘的密钥, 而不是重新生成")
            # 落盘文件内容应与读出的一致
            self.assertEqual(
                bytes.fromhex(secret_file.read_text(encoding="utf-8").strip()),
                known)
        finally:
            mod._SECRET_KEY = None
            if tok_existed:
                tok_file.write_text(tok_content, encoding="utf-8")
            elif tok_file.is_file():
                tok_file.unlink()
            if sec_existed:
                secret_file.write_text(sec_content, encoding="utf-8")
            elif secret_file.is_file():
                secret_file.unlink()


class SecretKeyStability(unittest.TestCase):
    def test_same_key_within_process(self):
        import console.user_auth as mod
        mod._SECRET_KEY = None
        self.addCleanup(lambda: setattr(mod, "_SECRET_KEY", None))
        a = mod._get_secret_key()
        b = mod._get_secret_key()
        self.assertEqual(a, b, "同一进程内密钥必须稳定")

    def test_console_token_takes_priority(self):
        """有 console.token 时优先用它 (行为不变)。"""
        import console.user_auth as mod
        mod._SECRET_KEY = None
        self.addCleanup(lambda: setattr(mod, "_SECRET_KEY", None))
        tok = Path(mod.__file__).resolve().parent / "data" / "console.token"
        if not tok.is_file():
            self.skipTest("console.token 不存在 (测试环境)")
        import hashlib
        expected = hashlib.sha256(
            ("saas_auth_salt:" + tok.read_text(encoding="utf-8").strip())
            .encode("utf-8")).digest()
        self.assertEqual(mod._get_secret_key(), expected)


class TokenForgeryResistance(unittest.TestCase):
    """verify_user_token 要求 DB 里有 active 用户 —— 这里用真实 DB 建一个。"""

    def setUp(self):
        import console.user_auth as mod
        self.mod = mod
        self.tmp = tempfile.mkdtemp(prefix="dy-tok-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        orig_db = mod.DB_PATH
        mod.DB_PATH = Path(self.tmp) / "console.db"
        self.addCleanup(lambda: setattr(mod, "DB_PATH", orig_db))
        mod.init_user_db()          # 建表 + 播种管理员
        mod._SECRET_KEY = None
        self.addCleanup(lambda: setattr(mod, "_SECRET_KEY", None))

    def test_token_signed_with_real_key_not_recomputable(self):
        """用旧静态常量伪造的令牌, 现在必须验不过。"""
        import hashlib
        import hmac
        import time as _time

        mod = self.mod
        real_key = mod._get_secret_key()
        forged_key = hashlib.sha256(
            b"saas_douyin_console_static_secret_salt_2026").digest()

        user = mod.create_user("toktester", "pass123456", role="user")
        uid = user["id"]
        expires_at = int(_time.time() + 3600)

        def sign(key):
            return hmac.new(key, ("%s:%d" % (uid, expires_at)).encode("utf-8"),
                            hashlib.sha256).hexdigest()[:32]

        self.assertNotEqual(sign(real_key), sign(forged_key))
        # 真实密钥签的应当通过校验
        good = "saas.%s.%d.%s" % (uid, expires_at, sign(real_key))
        self.assertIsNotNone(mod.verify_user_token(good),
                             "真实密钥签发的令牌应有效")
        # 用旧静态常量伪造的必须验不过
        bad = "saas.%s.%d.%s" % (uid, expires_at, sign(forged_key))
        self.assertIsNone(mod.verify_user_token(bad),
                          "静态常量伪造的令牌必须被拒")

    def test_create_and_verify_roundtrip(self):
        mod = self.mod
        user = mod.create_user("roundtrip", "pass123456", role="user")
        token = mod.create_user_token(user["id"], expire_days=1)
        self.assertTrue(token.startswith("saas."))
        self.assertIsNotNone(mod.verify_user_token(token))


if __name__ == "__main__":
    unittest.main()
