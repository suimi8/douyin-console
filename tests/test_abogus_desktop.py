# -*- coding: utf-8 -*-
"""a_bogus（jumpbyte-desktop）纯 Python 移植的离线回归测试。

向量由参考实现（zhinjs/douyin-im 的 aBogus.ts，已与官方桌面客户端
1.0.1.7 核心核对）在**定种子 + 定时间**下生成，落盘于
``tests/data/abogus_desktop_vectors.json``；本测试要求移植版逐字节一致。
不发起任何网络请求。
"""
import json
import pathlib

from console import abogus_desktop as ab

VECTORS = (pathlib.Path(__file__).resolve().parent / "data"
           / "abogus_desktop_vectors.json")


def _cases():
    data = json.loads(VECTORS.read_text(encoding="utf-8"))
    return data["cases"]


def test_vectors_match_reference_implementation():
    cases = _cases()
    assert len(cases) >= 8, "对照向量过少"
    for index, case in enumerate(cases):
        got = ab.generate_jumpbyte_abogus(
            user_agent=case["ua"], query=case["query"], body=case["body"],
            now_ms=case["now_ms"], random=ab.seeded_random(case["seed"]))
        assert got == case["a_bogus"], (
            "向量 #%d 不一致\n期望: %s\n实际: %s"
            % (index, case["a_bogus"], got))


def test_output_charset_and_length():
    case = _cases()[0]
    value = ab.generate_jumpbyte_abogus(
        user_agent=case["ua"], query=case["query"], body=case["body"],
        now_ms=case["now_ms"], random=ab.seeded_random(case["seed"]))
    # 官方 a_bogus 为 lmStrEncode(s4) 产物：URL-safe-ish 字符集，长度 188 上下
    assert 180 <= len(value) <= 210
    assert all(ch.isalnum() or ch in "-_/+" or ch == "=" for ch in value)


def test_js_form_encode_matches_urlsearchparams():
    assert ab.js_form_encode("file://") == "file%3A%2F%2F"
    assert ab.js_form_encode("+86 15108194069") == "%2B86+15108194069"
    assert ab.js_form_encode("a-b_c.d*e~f") == "a-b_c.d*e%7Ef"
    assert ab.js_form_encode("中文") == "%E4%B8%AD%E6%96%87"


def test_wire_keeps_insertion_order():
    assert ab.wire({"b": "2", "a": "1"}) == "b=2&a=1"


def test_default_random_is_not_deterministic():
    """默认随机源必须每次不同（否则可被风控识别为固定指纹）。"""
    kwargs = dict(user_agent="UA-test", query="aid=1", body="",
                  now_ms=1793067000000)
    first = ab.generate_jumpbyte_abogus(**kwargs)
    second = ab.generate_jumpbyte_abogus(**kwargs)
    assert first != second


# ------------------------------------------------- 与桌面 passport 的接线
def _passport():
    from console import im_desktop as idd
    return idd, idd.DesktopPassport("1395751314525388", "1395751314529484")


def test_finalize_request_appends_abogus_over_same_wire():
    idd, pp = _passport()
    pp.jar["msToken"] = "T" * 20
    q = pp.base_query()
    signed = idd.build_sign_qs(q, {"mix_mode": "1"})
    q = {**q, "sign": signed["sign"], "qs": signed["qs"]}
    query_wire, body_wire = pp._finalize_request(dict(q), {"mix_mode": "1"})
    # a_bogus 必须追加在最后，且其输入 == 前缀（同一 query wire 口径）
    head, sep, tail = query_wire.partition("&a_bogus=")
    assert sep and tail and "&" not in tail
    expect_clean = dict(q)
    expect_clean["msToken"] = "T" * 20
    assert head == ab.wire(expect_clean), "msToken/a_bogus 的插入位置或编码不一致"
    import urllib.parse
    assert 180 <= len(urllib.parse.unquote(tail)) <= 210
    assert body_wire == "mix_mode=1"


def test_post_form_sends_abogus_in_url():
    idd, pp = _passport()
    calls = []

    class _Resp:
        def __init__(self):
            self.cookies = {}
            self.headers = {}
            self.text = "{}"

        def json(self):
            return {"message": "success", "data": {}}

    class _Client:
        async def post(self, url, content=None, headers=None):
            calls.append((url, content, headers))
            return _Resp()

    import asyncio

    async def _run():
        pp._http = _Client()
        # _client() 有事件循环守卫 (_http_loop 不匹配即弃用重建), 测试桩
        # 必须同时登记当前 loop, 否则会被替换成真实 httpx 客户端。
        pp._http_loop = asyncio.get_running_loop()
        return await pp._post_form("/passport/web/send_code/",
                                   pp.base_query(), {"mix_mode": "1"})

    asyncio.run(_run())
    url, content, _headers = calls[0]
    assert "a_bogus=" in url
    assert "/passport/web/send_code/" in url
    assert content == b"mix_mode=1"