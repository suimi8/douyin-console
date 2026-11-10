"""纯协议登录的离线回归测试：签名公式、参数顺序、MFA 报文编码。
不发起任何网络请求。
"""
import hashlib
import urllib.parse
from pathlib import Path

import pytest

from console import protocol_login as pl

APP_KEY = "163e7ce78d58971a41f5b969996d85c2"

_ROOT = Path(__file__).resolve().parents[1]


def _abogus_sdk_available() -> bool:
    """a_bogus 真签名需要**未入库**的逆向资产，缺失时跳过相关用例。

    依赖链:
        protocol/abogus_bdms.js
          → require('../_work/browser_env.js')
          → 读 _work/cdnsrc/bdms.js 或 out/sdksrc/*_bdms.js

    这些都在 .gitignore 里 —— `_work/` 含真实 cookie/HAR 抓包，`out/` 含凭据，
    不可能入库。所以干净的 CI checkout **永远拿不到**它们, 该用例必然失败
    (实测: ABogusError "signer closed unexpectedly ... MODULE_NOT_FOUND")。

    这不是功能回归, 而是"本地资产缺失"。用条件跳过把两种情况区分开:
    本地有资产 → 照常跑 (回归保护仍然有效);
    CI 无资产   → 跳过 (不产生假红)。
    """
    work = _ROOT / "_work"
    if not (work / "browser_env.js").is_file():
        return False
    return ((work / "cdnsrc" / "bdms.js").is_file()
            or (_ROOT / "out" / "sdksrc" / "1_0_1_20_bdms.js").is_file())


def _dummy_query():
    q = {
        "passport_jssdk_version": "3.4.9", "passport_jssdk_type": "normal",
        "is_from_ttaccountsdk": "1", "aid": "6383", "language": "zh",
        "account_app_language": "zh-CN", "device_platform": "web_app",
        "account_sdk_source": "web", "account_sdk_source_info": "7e276d",
        "fp": "verify_test", "verifyFp": "verify_test",
        "biz_trace_id": "4ccac3ac", "is_from_iesaccountsaas": "1",
        "p_bd": "1.0.1.19-fix.01", "p_ca": "4.0.26", "p_ver": "1.1.4-beta.5",
        "p_zt": "3.3.30", "p_ts": "1792441822892", "ts": "1792411200",
        "request_host": "https%3A%2F%2Fwww.douyin.com",
        "msToken": "dummy-token",
    }
    return q


def test_qs_is_xor5_of_sorted_first_ten_keys():
    q = _dummy_query()
    pl._sign_params(q, {})
    excluded = {"msToken", "a_bogus", "p_ts", "p_no", "sign", "qs", "ts"}
    keys = sorted(k for k in q if k not in excluded)[:10]
    want = "".join(format(b ^ 5, "x") for b in ",".join(keys).encode())
    assert q["qs"] == want
    # 反解
    raw = bytes.fromhex(q["qs"]).decode()
    assert "".join(chr(ord(c) ^ 5) for c in raw) == ",".join(keys)


def test_sign_matches_documented_formula():
    q = _dummy_query()
    body = {"need_logo": "false", "is_frontier": "true", "token": "abc_lq",
            "is_new_login": "1", "next": "https://www.douyin.com",
            "need_short_url": "true"}
    pl._sign_params(q, body)
    excluded = {"msToken", "a_bogus", "p_ts", "p_no", "sign", "qs", "ts"}
    keys = sorted(k for k in q if k not in excluded)[:10]
    a = "&".join("%s=%s" % (k, q[k]) for k in keys)
    b = "&".join("%s=%s" % (k, body[k]) for k in sorted(body))
    want = hashlib.sha256(("%s&%s&app_key=%s" % (a, b, APP_KEY)).encode()).hexdigest()
    assert q["sign"] == want


def test_p_no_matches_documented_formula():
    q = _dummy_query()
    pl._refresh_dynamic(q)
    want = hashlib.sha256((
        "p_bd=%s&p_ca=%s&p_ts=%s&p_ver=%s&p_zt=%s&passport_jssdk_version=%s" % (
            q["p_bd"], q["p_ca"], q["p_ts"], q["p_ver"], q["p_zt"],
            q["passport_jssdk_version"])).encode()).hexdigest()
    assert q["p_no"] == want
    assert len(q["p_ts"]) == 13


def test_aid_sign_is_stable_for_same_ts_and_path():
    a1 = pl._aid_sign("1792411200", "/passport/web/check_qrconnect/")
    a2 = pl._aid_sign("1792411200", "/passport/web/check_qrconnect/")
    b = pl._aid_sign("1792411200", "/passport/web/get_qrcode/")
    assert a1 == a2 and len(a1) == 64
    assert a1 != b


def test_mfa_body_order_and_code_encoding():
    s = pl.ProtocolSession(key="t")
    s.mfa = {
        "encrypt_uid": "abc/def=",
        "biz_params": {
            "std_verify_flow_id": "flow.login", "std_verify_scene": "account_login",
            "std_verify_template": "ato_web", "std_verify_token": "tok_lq",
            "std_verify_type": "MFA",
        },
    }
    body = pl._mfa_body(s, "123456")
    keys = list(body)
    assert keys.index("code") == keys.index("std_verify_way") + 1
    assert keys.index("is6Digits") == keys.index("code") + 1
    assert body["code"] == "343736313033"  # XOR5-hex("123456")
    assert body["type"] == "3737"          # XOR5-hex("22")
    encoded = urllib.parse.urlencode(body)
    assert "encrypt_uid=abc%2Fdef%3D" in encoded
    assert "std_verify_way=mobile_sms_verify&code=343736313033&is6Digits=1" in encoded


def test_base_query_covers_captured_key_set():
    profile = {"query": {"fp": "f", "verifyFp": "f", "account_sdk_source_info": "x"}}
    s = pl.ProtocolSession(key="t", biz_trace_id="4ccac3ac", ms_token="tok")
    q = pl._base_query(profile, s)
    need = {"passport_jssdk_version", "passport_jssdk_type", "is_from_ttaccountsdk",
            "aid", "language", "account_app_language", "ts", "is_from_iesaccountsaas",
            "p_ui", "p_ca", "p_ca_real", "fp", "verifyFp", "account_sdk_source",
            "account_sdk_source_info", "p_js_v", "p_js_t", "p_zt", "p_ver",
            "p_ver_real", "request_host", "p_bd", "p_ts", "p_no", "biz_trace_id",
            "device_platform", "sign", "qs", "msToken", "a_bogus", "need_logo",
            "is_new_login", "next", "need_short_url"}
    pl._refresh_dynamic(q)
    pl._sign_params(q, {})
    missing = need - set(q) - {"a_bogus"}
    assert not missing, missing


def test_ms_token_rotation_from_response_header():
    class _Resp:
        headers = {"x-ms-token": "next-token-value"}

    s = pl.ProtocolSession(key="t", ms_token="old")
    q = {"msToken": "old"}
    pl._rotate_ms_token(s, q, _Resp())
    assert s.ms_token == "next-token-value"
    assert q["msToken"] == "next-token-value"

    class _Empty:
        headers = {}

    pl._rotate_ms_token(s, q, _Empty())
    assert s.ms_token == "next-token-value"


def test_cookie_header_merges_profile_then_session():
    profile = {"cookies": {"UIFID": "u1", "ttwid": "t1", "s_v_web_id": "v1"}}
    s = pl.ProtocolSession(key="t")
    s.cookies = {"passport_csrf_token": "c1", "ttwid": "t2"}
    hdr = pl._cookie_header(s, profile)
    # 顺序：profile 先，session 覆盖同名字段且保持首次出现位置
    assert hdr.startswith("UIFID=u1; ttwid=t2; s_v_web_id=v1; passport_csrf_token=c1")
    assert "ttwid=t1" not in hdr


@pytest.mark.skipif(
    not _abogus_sdk_available(),
    reason="a_bogus 真签名依赖未入库的 _work/ bdms SDK 资产（见 _abogus_sdk_available）")
def test_abogus_signature_depends_on_cookie():
    """同一 URL/body，不同 cookie 必须产生不同 a_bogus（回归保护）。"""
    q = _dummy_query()
    pl._refresh_dynamic(q)
    pl._sign_params(q, {})
    url_q = dict(q)
    url_q.pop("a_bogus", None)
    body = "need_logo=false&token=x"
    a = pl._make_abogus(url_q, body, "/passport/web/check_qrconnect/", "UIFID=aaa; ttwid=bbb")
    b = pl._make_abogus(url_q, body, "/passport/web/check_qrconnect/", "UIFID=ccc; ttwid=ddd")
    assert a and b and a != b


def test_sleep_or_nudge_returns_early_on_nudge():
    import asyncio
    import time as _t

    s = pl.ProtocolSession(key="t")

    async def run():
        start = _t.time()
        task = asyncio.create_task(pl._sleep_or_nudge(s, 10))
        await asyncio.sleep(0.3)
        s.nudge = True
        await task
        return _t.time() - start

    elapsed = asyncio.run(run())
    assert elapsed < 2.0
    assert s.nudge is False
