import json
import os
import shutil
import tempfile
import threading
import unittest
import uuid
from unittest import mock

from console.accounts import AccountStore, _sign_material_with_cache_fallback
from console.cryptobox import SecretBox


class AccountStoreTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="dy-accounts-test-")
        self.path = os.path.join(self.tmp, "accounts.json")
        self.key_path = os.path.join(self.tmp, "master.key")
        self.store = self._new_store()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _new_store(self):
        return AccountStore(self.path, box=SecretBox(self.key_path))

    # ---------- R3: 多账号物料隔离 (sig.msToken 等) ----------

    def test_sign_material_isolated_between_accounts(self):
        """两个账号的签名物料必须各归各: 同字段不同值不串; 更新 A 不碰 B。"""
        tok_a = uuid.uuid4().hex + uuid.uuid4().hex
        tok_b = uuid.uuid4().hex + uuid.uuid4().hex
        a = self.store.add("a", {"sessionid": "s1", "UIFID": "u1",
                                 "webid": "7600000000000000001",
                                 "msToken": tok_a})
        b = self.store.add("b", {"sessionid": "s2", "UIFID": "u2",
                                 "webid": "7600000000000000002",
                                 "msToken": tok_b})
        self.assertNotEqual(a.sign_material["msToken"], b.sign_material["msToken"])
        self.assertEqual(a.sign_material["msToken"], tok_a)
        self.assertEqual(b.sign_material["msToken"], tok_b)

        # 更新 A 的 cookie (换 sessionid); B 的 material 必须原样
        self.store.update(a.account_id, cookies={"sessionid": "s1x",
                                                 "UIFID": "u1",
                                                 "webid": "7600000000000000001",
                                                 "msToken": tok_a})
        self.assertEqual(self.store.get(b.account_id).sign_material["msToken"],
                         tok_b)
        self.assertEqual(self.store.get(b.account_id).sign_material["webid"],
                         "7600000000000000002")
        # A 换成新 msToken 后与新值一致, 不是 B 的值也不是旧值之外的注入
        self.assertEqual(self.store.get(a.account_id).sign_material["msToken"],
                         tok_a)

    def test_legacy_contaminated_sign_material_not_propagated(self):
        """旧版本把全局物料写进 sign_material 的账号: 加载时只信本账号 cookie
        与本账号 uid, 全局注入的 msToken/uifid/fp 必须被清掉。"""
        tok_own = uuid.uuid4().hex + uuid.uuid4().hex
        tok_foreign = uuid.uuid4().hex + uuid.uuid4().hex
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump({"accounts": [
                # 账号本体只带少量 cookie; sign_material 里混进了
                # 外部注入的 msToken / uid (历史 bug 现场)。
                {"account_id": "victim", "label": "victim",
                 "cookies": {"sessionid": "vs", "UIFID": "vu",
                             "webid": "7600000000000000003",
                             "msToken": tok_own},
                 "sign_material": {"msToken": tok_foreign,
                                   "uid": "11111111111",
                                   "uifid": "foreign-uifid"},
                 "enabled": True},
            ]}, f, ensure_ascii=False)
        st = self._new_store()
        sm = st.get("victim").sign_material
        self.assertEqual(sm.get("msToken"), tok_own)      # 本账号 cookie 的值
        self.assertNotEqual(sm.get("msToken"), tok_foreign)
        self.assertNotEqual(sm.get("uifid"), "foreign-uifid")
        self.assertEqual(sm.get("uifid"), "vu")           # 从本账号 UIFID 推导
        # uid 按设计保留 (登录结果显式传入的值; 历史污染物只有
        # uifid/msToken/fp —— 见 _derive_sign_material 的注释), 其余除外。
        self.assertEqual(sm.get("uid"), "11111111111")

    def test_sign_material_fallback_uses_cache_only_when_missing(self):
        """账号没有 msToken 时运行期用全局轮换缓存兜底; 有自己的值时绝不覆盖,
        且兜底只发生在返回的内存副本里 (不改变传入 material / 账号存储)。"""
        cached_tok = uuid.uuid4().hex + uuid.uuid4().hex
        own_tok = uuid.uuid4().hex + uuid.uuid4().hex
        acct = AccountStore(self.path,
                            box=SecretBox(self.key_path)).add(
            "x", {"sessionid": "s", "UIFID": "u", "webid": "w1"})
        acct.sign_material["msToken"] = own_tok
        with mock.patch("console.accounts._cache_ms_token",
                        return_value=cached_tok):
            sm = _sign_material_with_cache_fallback(
                acct.sign_material, acct.cookies)
            self.assertEqual(sm["msToken"], own_tok)       # 不覆盖自己的
        acct_no_tok = AccountStore(self.path,
                                   box=SecretBox(self.key_path)).add(
            "y", {"sessionid": "s", "UIFID": "u", "webid": "w2"})
        self.assertNotIn("msToken", acct_no_tok.sign_material)
        with mock.patch("console.accounts._cache_ms_token",
                        return_value=cached_tok):
            sm2 = _sign_material_with_cache_fallback(
                acct_no_tok.sign_material, acct_no_tok.cookies)
            self.assertEqual(sm2["msToken"], cached_tok)   # 兜底生效
        # 传入对象未被写穿 (不落库, 不驻留)
        self.assertNotIn("msToken", acct_no_tok.sign_material)

    def test_sign_material_fallback_absent_without_cache(self):
        """缓存不可用 (无 token / 抛错) 时行为与历史一致: 不注 msToken。"""
        acct = AccountStore(self.path,
                            box=SecretBox(self.key_path)).add(
            "z", {"sessionid": "s", "UIFID": "u", "webid": "w3"})
        with mock.patch("console.accounts._cache_ms_token", return_value=""):
            sm = _sign_material_with_cache_fallback(acct.sign_material,
                                                    acct.cookies)
            self.assertNotIn("msToken", sm)
        with mock.patch("console.accounts._cache_ms_token",
                        side_effect=RuntimeError("boom")):
            sm = _sign_material_with_cache_fallback(acct.sign_material,
                                                    acct.cookies)
            self.assertNotIn("msToken", sm)

    def test_refresh_preserves_device_webid_and_uid(self):
        a = self.store.add(
            "a", {"sessionid": "s1", "UIFID": "u1",
                  "webid": "7630150606146504226"},
            uid="78385063547")
        self.store.update(
            a.account_id,
            cookies={"sessionid": "s2", "UIFID": "u2"})
        self.assertEqual(a.cookies["webid"], "7630150606146504226")
        self.assertEqual(a.sign_material["webid"], "7630150606146504226")
        self.assertEqual(a.sign_material["uid"], "78385063547")
        self.assertTrue(a.material_report()["usable"])

    def test_switching_webid_does_not_keep_old_uid(self):
        a = self.store.add(
            "a", {"sessionid": "s1", "UIFID": "u1",
                  "webid": "7630150606146504226"},
            uid="78385063547")
        self.store.update(
            a.account_id,
            cookies={"sessionid": "s2", "UIFID": "u2",
                     "webid": "1234567890123456789"})
        self.assertNotIn("uid", a.sign_material)
        self.assertEqual(a.sign_material["webid"], "1234567890123456789")

    def test_enabled_and_default_selection(self):
        self.store.add("a", {"sessionid": "s1"}, account_id="a")
        self.store.add("b", {"sessionid": "s2"}, account_id="b")
        self.store.add("c", {"sessionid": "s3"}, account_id="c")

        self.assertEqual(self.store.default().account_id, "a")
        self.assertTrue(self.store.get("a").public()["is_default"])
        self.assertFalse(self.store.get("b").public()["is_default"])
        self.assertTrue(self.store.get("a").public()["enabled"])

        self.store.set_default("b")
        self.assertEqual(self.store.default().account_id, "b")
        self.assertTrue(self.store.get("b").public()["is_default"])

        # 显式默认被禁用后回退到第一个启用账号, 重新启用后恢复
        self.store.set_enabled("b", False)
        self.assertFalse(self.store.get("b").public()["enabled"])
        self.assertEqual(self.store.default().account_id, "a")
        self.assertFalse(self.store.get("b").public()["is_default"])

        self.store.set_enabled("b", True)
        self.assertEqual(self.store.default().account_id, "b")

        for aid in ("a", "b", "c"):
            self.store.set_enabled(aid, False)
        self.assertIsNone(self.store.default())

    def test_default_and_enabled_survive_reload(self):
        self.store.add("a", {"sessionid": "s1"}, account_id="a")
        self.store.add("b", {"sessionid": "s2"}, account_id="b")
        self.store.set_default("b")
        self.store.set_enabled("a", False)

        reloaded = self._new_store()
        self.assertEqual(reloaded.default().account_id, "b")
        self.assertFalse(reloaded.get("a").enabled)
        self.assertTrue(reloaded.get("b").public()["is_default"])

    def test_old_plaintext_format_loads_with_defaults(self):
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump({"accounts": [
                {"account_id": "old1", "label": "旧账号一",
                 "cookies": {"sessionid": "s", "UIFID": "u"}},
                {"account_id": "old2", "label": "旧账号二",
                 "cookies": {"sessionid": "s2", "UIFID": "u2"}},
            ]}, f, ensure_ascii=False)

        st = self._new_store()
        self.assertEqual([a.account_id for a in st.list()], ["old1", "old2"])
        self.assertTrue(all(a.enabled for a in st.list()))
        self.assertEqual(st.default().account_id, "old1")
        with open(self.path, encoding="utf-8") as f:
            self.assertEqual(json.load(f).get("enc"), 1)

    def test_concurrent_add_update_delete_keeps_all_accounts(self):
        add_threads = []
        for t in range(8):
            def worker(t=t):
                for i in range(10):
                    self.store.add("init-%d-%d" % (t, i),
                                   {"sessionid": "s"},
                                   account_id="acc-%d-%d" % (t, i))
            th = threading.Thread(target=worker)
            add_threads.append(th)
            th.start()
        for th in add_threads:
            th.join()

        self.assertEqual(len(self.store.list()), 80)

        op_threads = []
        for t in range(8):
            def worker(t=t):
                base = t * 10
                for i in range(5):
                    aid = "acc-%d-%d" % (t, i)
                    self.store.update(aid, label="updated-" + aid)
                for i in range(5, 10):
                    self.store.delete("acc-%d-%d" % (t, i))
            th = threading.Thread(target=worker)
            op_threads.append(th)
            th.start()
        for th in op_threads:
            th.join()

        accounts = {a.account_id: a for a in self.store.list()}
        self.assertEqual(len(accounts), 40)
        for t in range(8):
            for i in range(5):
                aid = "acc-%d-%d" % (t, i)
                self.assertEqual(accounts[aid].label, "updated-" + aid)
            for i in range(5, 10):
                self.assertNotIn("acc-%d-%d" % (t, i), accounts)

        # 落盘文件必须完整且可再次加载, 不能因并发写入互相覆盖。
        reloaded = self._new_store()
        self.assertEqual({a.account_id for a in reloaded.list()},
                         set(accounts))
        self.assertFalse([n for n in os.listdir(self.tmp)
                          if n.endswith(".tmp")])

    def test_save_failure_rolls_back_memory(self):
        self.store.add("a", {"sessionid": "s1"}, account_id="a")
        self.store.add("b", {"sessionid": "s2"}, account_id="b")

        with mock.patch.object(self.store, "_save",
                               side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.store.add("c", {"sessionid": "s3"}, account_id="c")
            self.assertNotIn("c", [a.account_id for a in self.store.list()])

            with self.assertRaises(OSError):
                self.store.update("a", label="changed")
            self.assertEqual(self.store.get("a").label, "a")

            with self.assertRaises(OSError):
                self.store.delete("a")
            self.assertIn("a", [x.account_id for x in self.store.list()])

            with self.assertRaises(OSError):
                self.store.set_default("b")
            self.assertEqual(self.store.default().account_id, "a")

            with self.assertRaises(OSError):
                self.store.set_enabled("a", False)
            self.assertTrue(self.store.get("a").enabled)

        self.assertEqual({a.account_id for a in self.store.list()}, {"a", "b"})
        reloaded = self._new_store()
        self.assertEqual({a.account_id for a in reloaded.list()}, {"a", "b"})
        self.assertEqual(reloaded.default().account_id, "a")


if __name__ == "__main__":
    unittest.main()
