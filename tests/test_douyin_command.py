# -*- coding: utf-8 -*-
"""抖音口令纯协议解析与解析路由接入（离线，全部打桩，零外呼）。

覆盖:
* X-Gorgon 已知答案 (向量由独立参考实现生成, 设备号与口令都是虚构值);
* 请求形状 (必填参数 / 请求头 / device_type 与 User-Agent 的机型一致);
* 口令子串提取 (常见包裹符 / emoji / 中文校验字) 与 Java 正则转换;
* 服务端应答归一 (成功 / 口令无效 / 设备号不被认可 / 空响应), 结果不带分享人标识;
* 设备号来源 (设置中心 > 环境变量) 与 status();
* /api/video/detail: 口令 → 精确作品 → 详情 (含长文正文); 详情失败时的最小信息;
  两条通道都失败时 502 的 code / reason_code; 数字 id 的旧路径不受影响;
* /api/video/batch_parse: 口令行按同样口径解析;
* parse_media.article_of。
"""
from __future__ import annotations

import json
import unittest
from typing import Any, Dict, List, Optional, Tuple

import pytest
from fastapi import HTTPException

from console import aweme_async as AW
from console.platforms import douyin_command as dc

AID = "7000000000000000001"
DEV = "1234567890123456"                       # 虚构设备号（真实服务端不会认可它）
SAMPLE = ("3- 02/18 D@h.od :7pm 【示例文章标题】长按复制打开抖音，即可阅读文章 "
          "※※kQ3zXy9AbCdEf︽︽")
TOKEN = "※kQ3zXy9AbCdEf︽"                     # 服务端正则从上面这段文案里抠出的口令（两侧各一个包裹符）

TRANS_OK: Dict[str, Any] = {
    "status_code": 0,
    "schema_type": 70,
    "schema": "aweme://aweme/detail/%s?item_id=%s" % (AID, AID),
    "schema_detail": {"long_article": {
        "article_id": AID, "author_name": "示例作者", "title": "示例文章标题 #示例",
        "cover": {"uri": "tos-cn-i-example/cover",
                  "url_list": ["https://p3-example.douyinpic.com/cover.jpeg~tplv-obj.image"]}}},
    "share_scene": "long_article",
    "share_user_name": "分享人",
    "command_gen_scene": json.dumps({
        "share_user_id": "5111111111111111111", "share_user_did": "5222222222222222222",
        "carrier_dep_info": json.dumps({"article_title": "示例文章标题", "aweme_type": "163",
                                        "media_type": "43", "item_id": AID})}),
}
TRANS_SHARK = {"status_code": 3020001, "invalid_command": 1, "invalid_reason": "shark_fail"}
TRANS_UNKNOWN = {"status_code": 0, "invalid_command": 1, "invalid_reason": "some_reason"}

ARTICLE_MARKDOWN = "# 示例文章标题\n\n正文第一段 **加粗**\n\n![图](https://p3-example.douyinpic.com/a.jpeg)"
ARTICLE_AWEME: Dict[str, Any] = {
    "aweme_id": AID, "aweme_type": 163, "desc": "示例作品描述 #示例",
    "create_time": 1700000000,
    "author": {"uid": "u1", "nickname": "示例作者",
               "sec_uid": "MS4wLjAAAAAAExampleSecUid000000000000000000"},
    "statistics": {"digg_count": 1, "comment_count": 2, "share_count": 3,
                   "collect_count": 4, "play_count": 0},
    "video": {"duration": 0,
              "cover": {"url_list": ["https://p3-example.douyinpic.com/cover.jpeg"]},
              "play_addr": {"url_list": ["https://v.example.invalid/a.mp4"]}},
    "article_info": {"article_id": AID, "article_title": "示例文章标题", "read_time": 3,
                     "has_more": False,
                     "article_content": json.dumps({"long_article_abstract": "摘要",
                                                    "markdown": ARTICLE_MARKDOWN},
                                                   ensure_ascii=False)},
}

# ----------------------------------------------------------------- X-Gorgon 与请求形状
XG_CASES = [
    ("※※abcdef12345︽︽", 1768000000000, "", "8404308c44018a4fd681d156c623914cc149611702debeb22442"),
    ("##AbC123xYz98##", 1768000001000, "", "8404308c4401e5c5d5a1d156c623914cc149611702debeb2a4bc"),
    ("9kLmnopQrstu", 1798000002000, "d41d8cd98f00b204e9800998ecf8427e",
     "8404308c4401c016c026dbec4e9a914cc1496117029ee8745b04"),
]


@pytest.mark.parametrize("command,now_ms,stub,expected", XG_CASES)
def test_x_gorgon_known_answer(command, now_ms, stub, expected):
    url, headers = dc.build_request(command, DEV, now_ms=now_ms)
    query = url.split("?", 1)[1]
    assert headers["X-Khronos"] == str(now_ms // 1000)
    assert (headers["X-Gorgon"] if not stub else dc.x_gorgon(query, now_ms // 1000, stub)) == expected
    assert len(expected) == 52 and expected.startswith("8404308c4401")


def test_x_gorgon_depends_on_everything():
    q1 = dc.build_request("##AbC123xYz98##", DEV, now_ms=1768000001000)[0].split("?", 1)[1]
    q2 = dc.build_request("##AbC123xYz99##", DEV, now_ms=1768000001000)[0].split("?", 1)[1]
    base = dc.x_gorgon(q1, 1768000001)
    assert base != dc.x_gorgon(q2, 1768000001)           # 查询串
    assert base != dc.x_gorgon(q1, 1768000002)           # 时间戳
    assert base != dc.x_gorgon(q1, 1768000001, "d41d8cd98f00b204e9800998ecf8427e")   # 请求体
    assert base == dc.x_gorgon(q1, 1768000001, "zz")     # 非十六进制的 stub 当作没有


def test_request_shape():
    from urllib.parse import parse_qsl, urlsplit

    url, headers = dc.build_request("##AbC123xYz98##", DEV)
    parts = urlsplit(url)
    params = dict(parse_qsl(parts.query, keep_blank_values=True))
    assert parts.scheme == "https" and parts.netloc == dc.TRANS_HOST
    assert parts.path == "/aweme/v2/platform/share/command/trans/"
    for key in ("aid", "channel", "version_code", "version_name", "device_platform",
                "device_type", "device_id", "command"):
        assert params.get(key), key
    assert params["device_id"] == DEV and params["command"] == "##AbC123xYz98##"
    assert params["device_type"] == headers["User-Agent"].split("; ")[4] == dc.DEFAULT_MODEL
    assert set(headers) == {"User-Agent", "x-vc-bdturing-sdk-version", "X-Gorgon", "X-Khronos"}


# ----------------------------------------------------------------- 口令子串提取
def test_java_regex():
    assert dc.java_regex(r"[\x{4e00}-\x{9fa5}]{2}") == r"[\u4E00-\u9FA5]{2}"
    assert dc.java_regex(r"\x{1f601}") == r"\U0001F601"
    assert dc.java_regex(r"a\{b") == r"a\{b"


def test_candidates_common_wrappers():
    fallback = list(dc.FALLBACK_PATTERNS)
    assert dc.candidates(SAMPLE, fallback)[0] == TOKEN
    assert "##AbCdEf12345##" in dc.candidates("看这个 ##AbCdEf12345## 很好看", fallback)
    assert "$$AbCdEf12345$$" in dc.candidates("$$AbCdEf12345$$", fallback)
    assert dc.candidates("一段没有口令的普通文字", fallback) == []
    assert dc.candidates("", fallback) == []


def test_candidates_new_rule_commands():
    fallback = list(dc.FALLBACK_PATTERNS)
    emoji = "😁😂😃😄😆😉😋😊😌😍"
    assert dc.candidates("分享 " + emoji + " 给你", fallback) == [emoji]
    # 9 位中文口令: 前 8 个字的 (码点 - 0x4E00) 异或值等于第 9 个字的偏移
    head = list(range(0x4E01, 0x4E09))
    check = 0
    for c in head:
        check ^= c - 0x4E00
    text = "口令" + "".join(map(chr, head)) + chr(0x4E00 + check)
    assert dc.candidates(text, fallback) == ["".join("\\u%04X" % c for c in head + [0x4E00 + check])]
    # 文案里同时有 emoji 和中文口令: 返回最长的那一串 emoji
    assert dc.new_rule_command(text + " " + emoji) == emoji
    # 文案里有 emoji (UTF-8 四字节) 时, App 不再产出中文口令
    assert dc.new_rule_command(text + emoji).endswith(emoji)


def test_candidates_skip_broken_server_patterns():
    assert dc.candidates("abc", ["(", "[unclosed", 123, "zz(q)?"]) == []   # type: ignore[list-item]
    assert dc.candidates("zzq", ["zz(q)?"]) == ["zzq"]


def test_looks_like_command():
    with pytest.MonkeyPatch.context() as m:
        m.setattr(dc, "_fetch_patterns", lambda: list(dc.FALLBACK_PATTERNS))
        assert dc.looks_like_command(SAMPLE) is True
        assert dc.looks_like_command("长按复制打开抖音，即可阅读文章") is True
        assert dc.looks_like_command("https://v.douyin.com/abc/ ※※kQ3zXy9AbCdEf︽︽") is False
        assert dc.looks_like_command("一段普通的文字") is False


# ----------------------------------------------------------------- 应答归一
def test_parse_response_ok():
    out = dc.parse_response(TRANS_OK, TOKEN)
    assert out["ok"] is True and out["aweme_id"] == AID
    assert out["title"] == "示例文章标题 #示例" and out["author_name"] == "示例作者"
    assert out["cover"].startswith("https://") and out["share_scene"] == "long_article"
    assert str(out["aweme_type"]) == "163" and str(out["media_type"]) == "43"
    assert out["detail_kind"] == "long_article"
    # 结果里不带分享人标识, 也不带整段 schema (里面含分享追踪参数)
    leaked = {"share_user_name", "command_gen_scene", "schema", "share_user_id"}
    assert not leaked & set(out)


@pytest.mark.parametrize("body,reason", [
    (TRANS_SHARK, "command_device_rejected"),
    (TRANS_UNKNOWN, "command_invalid"),
    ({"status_code": 0}, "command_invalid"),
    ({"status_code": 0, "schema": "snssdk1235://user/profile/abc"}, "command_unexpected"),
])
def test_parse_response_failures(body, reason):
    out = dc.parse_response(body, TOKEN)
    assert out["ok"] is False and out["reason_code"] == reason and out["command"] == TOKEN


def test_parse_response_schema_only():
    # 实测应答形态: 没有 schema_detail 时, 作品 id 直接取自 schema
    out = dc.parse_response({"status_code": 0,
                             "schema": "aweme://aweme/detail/%s?share_scene=long_article" % AID},
                            TOKEN)
    assert out["ok"] is True and out["aweme_id"] == AID and out["title"] == ""
    # 链接形态的 schema (?modal_id= / ?item_id=) 也认
    for schema in ("aweme://aweme/detail/?modal_id=%s" % AID,
                   "snssdk1128://aweme/detail/?item_id=%s" % AID):
        assert dc.parse_response({"status_code": 0, "schema": schema})["aweme_id"] == AID
    # schema 里没有 id 时才去看 extra_info
    out = dc.parse_response({"status_code": 0, "schema": "aweme://aweme/detail/?x=1",
                             "extra_info": {"object_id": AID}})
    assert out["ok"] is True and out["aweme_id"] == AID
    # schema 里的 id 优先于 extra_info
    out = dc.parse_response({"status_code": 0, "schema": "aweme://aweme/detail/%s" % AID,
                             "extra_info": {"object_id": "7" + AID}})
    assert out["aweme_id"] == AID


# ----------------------------------------------------------------- resolve (注入传输层)
class _Transport:
    def __init__(self, *answers: Tuple[int, bytes], error: Optional[Exception] = None):
        self.answers = list(answers)
        self.error = error
        self.calls: List[Tuple[str, Dict[str, str]]] = []

    def __call__(self, url, headers):
        self.calls.append((url, headers))
        if self.error:
            raise self.error
        return self.answers[min(len(self.calls) - 1, len(self.answers) - 1)]


@pytest.fixture(autouse=True)
def _fast_offline(monkeypatch):
    monkeypatch.setattr(dc, "MIN_INTERVAL_S", 0.0)
    monkeypatch.setattr(dc, "_fetch_patterns", lambda: list(dc.FALLBACK_PATTERNS))
    monkeypatch.setattr(dc, "_live_settings", lambda: None)
    monkeypatch.delenv(dc.ENV_DEVICE_ID, raising=False)
    dc.reset_cache()
    yield
    dc.reset_cache()


def _ok():
    return 200, json.dumps(TRANS_OK, ensure_ascii=False).encode("utf-8")


def test_resolve_ok_and_cached():
    tp = _Transport(_ok())
    out = dc.resolve(SAMPLE, transport=tp, device=DEV)
    assert out["ok"] is True and out["aweme_id"] == AID
    assert out["candidates"][0] == TOKEN
    assert len(tp.calls) == 1
    url, headers = tp.calls[0]
    assert "device_id=" + DEV in url and headers["X-Gorgon"] and headers["X-Khronos"]
    again = dc.resolve(SAMPLE, transport=tp, device=DEV)
    assert again["ok"] and again["aweme_id"] == AID and len(tp.calls) == 1   # 命中缓存
    dc.resolve(SAMPLE, transport=tp, device="1234567890123457")
    assert len(tp.calls) == 2                                               # 换设备号不共用缓存


@pytest.mark.parametrize("answer,error,reason", [
    ((200, b""), None, "command_unreachable"),                # 网关不放行: 200 + 0 字节
    ((200, b"<html>oops</html>"), None, "command_unreachable"),
    ((503, b""), None, "command_unreachable"),
    (None, OSError("connection reset"), "command_unreachable"),
    (_ok(), None, "ok"),
])
def test_resolve_transport_edge_cases(answer, error, reason):
    tp = _Transport(*( [answer] if answer else [] ), error=error)
    out = dc.resolve(SAMPLE, transport=tp, device=DEV)
    if reason == "ok":
        assert out["ok"] is True
    else:
        assert out["ok"] is False and out["reason_code"] == reason


def test_resolve_invalid_tries_next_candidate_then_stops():
    from urllib.parse import parse_qsl

    tp = _Transport((200, json.dumps(TRANS_UNKNOWN).encode()))
    text = SAMPLE + " ##AbCdEf12345##"
    out = dc.resolve(text, transport=tp, device=DEV)
    assert out["ok"] is False and out["reason_code"] == "command_invalid"
    sent = [dict(parse_qsl(u.split("?", 1)[1]))["command"] for u, _ in tp.calls]
    assert sent == [TOKEN, "##AbCdEf12345##"]
    # 没有定论时 (接口不可达) 不再逐个候选反复请求
    dc.reset_cache()
    tp = _Transport((200, b""))
    assert dc.resolve(text, transport=tp, device=DEV)["reason_code"] == "command_unreachable"
    assert len(tp.calls) == 1


def parse_qsl_call(url):
    from urllib.parse import parse_qsl
    return dict(parse_qsl(url.split("?", 1)[1]))


def test_resolve_without_device_or_command():
    assert dc.resolve(SAMPLE, transport=_Transport(_ok()))["reason_code"] == "command_not_configured"
    assert dc.resolve("一段普通的文字", transport=_Transport(_ok()), device=DEV)["reason_code"] \
        == "command_not_found"
    assert dc.resolve(SAMPLE, transport=_Transport(_ok()), device="abc")["reason_code"] \
        == "command_not_configured"


def test_device_id_sources(monkeypatch):
    fake = {dc.SETTING_PATH: DEV}
    assert dc.configured_device_id(fake) == (DEV, "settings")
    monkeypatch.setenv(dc.ENV_DEVICE_ID, " 1234567890123457 ")
    assert dc.configured_device_id(fake) == (DEV, "settings")       # 设置中心优先于环境变量
    assert dc.configured_device_id({}) == ("1234567890123457", "env")
    assert dc.configured_device_id({dc.SETTING_PATH: "abc"}) == ("1234567890123457", "env")
    monkeypatch.delenv(dc.ENV_DEVICE_ID)
    assert dc.configured_device_id({dc.SETTING_PATH: "12345"}) == ("", "")
    assert dc.configured_device_id({dc.SETTING_PATH: 1234567890123456}) == (DEV, "settings")
    # 设置中心按点分路径逐层取值; 这里按同样的口径造一个对象
    class _Settings:
        def get(self, path, default=None):
            cur: Any = {"platforms": {"douyin": {"command_device_id": DEV}}}
            for part in path.split("."):
                cur = cur.get(part) if isinstance(cur, dict) else None
            return default if cur is None else cur
    assert dc.configured_device_id(_Settings()) == (DEV, "settings")


def test_status(monkeypatch):
    assert dc.status() == {"enabled": False, "source": "", "reason": "not_configured"}
    monkeypatch.setenv(dc.ENV_DEVICE_ID, "1234567890123457")
    assert dc.status() == {"enabled": True, "source": "env", "reason": "ok"}
    monkeypatch.setattr(dc, "_live_settings", lambda: {dc.SETTING_PATH: "not-a-device"})
    assert dc.status() == {"enabled": True, "source": "env", "reason": "ok"}
    monkeypatch.delenv(dc.ENV_DEVICE_ID)
    assert dc.status()["reason"] == "invalid"


def test_command_patterns_fallback_then_retry(monkeypatch):
    monkeypatch.setattr(dc, "_fetch_patterns", lambda: [])
    first = dc.command_patterns()
    assert first == list(dc.FALLBACK_PATTERNS)
    monkeypatch.setattr(dc, "_fetch_patterns", lambda: ["zz(q)"])
    assert dc.command_patterns() == first            # 5 分钟内不重试
    assert dc.command_patterns(refresh=True) == ["zz(q)"]


# ----------------------------------------------------------------- 路由: /api/video/detail
def _stub_request():
    from types import SimpleNamespace
    return SimpleNamespace(state=SimpleNamespace(
        user={"id": "admin", "username": "admin", "role": "admin"}))


class _Client:
    def __init__(self, aweme: Optional[Dict[str, Any]] = None):
        self.aweme = aweme
        self.detail_calls: List[str] = []
        self.search_calls: List[str] = []

    def detail(self, aweme_id):
        self.detail_calls.append(aweme_id)
        return dict(self.aweme) if self.aweme else None

    def search(self, kw, offset=0, n=15):
        self.search_calls.append(kw)
        return {"data": []}


class _Store:
    def __init__(self):
        self.upserts: List[Tuple[Any, ...]] = []

    def library_upsert_sync(self, *a, **k):
        self.upserts.append(a)
        return None


def _wire_detail(monkeypatch, aweme, transport):
    from console import api as apimod
    from console import audit_log as auditmod
    from console import user_auth as uamod

    monkeypatch.setattr(uamod, "consume_user_quota", lambda user_id, amount=1: (True, "", -1))
    monkeypatch.setattr(auditmod, "record_audit", lambda **_kw: None)
    client, store = _Client(aweme), _Store()
    monkeypatch.setattr(apimod, "client_for", lambda account_id=None: (client, type("A", (), {"account_id": "stub"})()))
    monkeypatch.setattr(apimod, "_store", lambda: store)
    monkeypatch.setattr(dc, "_http_get", transport)
    return client, store


def _chain_fail(*_a, **_k):
    return {"ok": False, "reason_code": "multi_detail_empty", "status_code": None,
            "status_msg": "detail 链失败", "hops": []}


def test_detail_command_to_article(monkeypatch):
    client, store = _wire_detail(monkeypatch, ARTICLE_AWEME, _Transport(_ok()))
    monkeypatch.setenv(dc.ENV_DEVICE_ID, DEV)
    from console import api as apimod

    out = apimod.video_detail(short_url=SAMPLE, request=_stub_request())
    assert client.detail_calls == [AID]
    slim = out["aweme"]
    assert slim["aweme_id"] == AID and slim["author"]["nickname"] == "示例作者"
    assert slim["command"] == {"via": "protocol", "share_scene": "long_article", "schema_type": 70,
                               "title": "示例文章标题 #示例", "author_name": "示例作者",
                               "cover": "https://p3-example.douyinpic.com/cover.jpeg~tplv-obj.image",
                               "aweme_type": "163", "media_type": "43"}
    assert slim["article"]["title"] == "示例文章标题"
    assert slim["article"]["markdown"] == ARTICLE_MARKDOWN
    assert slim["article"]["abstract"] == "摘要"
    assert "detail_error" not in slim and len(store.upserts) == 1


def test_detail_command_partial_when_detail_fails(monkeypatch):
    client, store = _wire_detail(monkeypatch, None, _Transport(_ok()))
    monkeypatch.setattr(AW, "_detail_sync_chain", _chain_fail)
    monkeypatch.setattr(dc, "_live_settings", lambda: {dc.SETTING_PATH: DEV})
    from console import api as apimod

    out = apimod.video_detail(short_url=SAMPLE, request=_stub_request())
    assert client.detail_calls == [AID]                      # 详情确实按口令翻译出的 id 去取了
    slim = out["aweme"]
    assert slim["aweme_id"] == AID and slim["desc"] == "示例文章标题 #示例"
    assert slim["author"]["nickname"] == "示例作者" and slim["cover"].startswith("https://")
    assert slim["command"]["via"] == "protocol" and slim["detail_error"]
    assert "article" not in slim and store.upserts == []     # 没取到详情不落库
    assert slim["play_url"] == "" and slim["has_images"] is False


def test_detail_command_detail_exception_is_partial(monkeypatch):
    client, _store = _wire_detail(monkeypatch, None, _Transport(_ok()))

    def _boom(aweme_id):
        raise RuntimeError("upstream down")

    monkeypatch.setattr(client, "detail", _boom)
    monkeypatch.setenv(dc.ENV_DEVICE_ID, DEV)
    from console import api as apimod

    out = apimod.video_detail(short_url=SAMPLE, request=_stub_request())
    assert out["aweme"]["aweme_id"] == AID
    assert "RuntimeError" in out["aweme"]["detail_error"]


@pytest.mark.parametrize("answer,reason,searched", [
    ((200, json.dumps(TRANS_UNKNOWN).encode()), "command_invalid", False),      # 定论: 不再按标题猜
    ((200, json.dumps(TRANS_SHARK).encode()), "command_device_rejected", False),
    ((200, b""), "command_unreachable", True),                                 # 不可达: 退回标题反查
])
def test_detail_command_failures(monkeypatch, answer, reason, searched):
    client, store = _wire_detail(monkeypatch, ARTICLE_AWEME, _Transport(answer))
    monkeypatch.setenv(dc.ENV_DEVICE_ID, DEV)
    from console import api as apimod

    with pytest.raises(HTTPException) as ei:
        apimod.video_detail(short_url=SAMPLE, request=_stub_request())
    assert ei.value.status_code == 502
    detail = ei.value.detail
    assert isinstance(detail, dict)
    assert detail["code"] == "SHARE_COMMAND_UNRESOLVED" and detail["reason_code"] == reason
    assert detail["error"] and detail["hint"]
    assert bool(client.search_calls) is searched
    assert client.detail_calls == [] and store.upserts == []


def test_detail_command_not_configured(monkeypatch):
    client, _store = _wire_detail(monkeypatch, ARTICLE_AWEME, _Transport(_ok()))
    monkeypatch.setattr(dc, "_live_settings", lambda: None)
    from console import api as apimod

    with pytest.raises(HTTPException) as ei:
        apimod.video_detail(short_url=SAMPLE, request=_stub_request())
    assert ei.value.detail["reason_code"] == "command_not_configured"
    assert "DY_DOUYIN_DEVICE_ID" in ei.value.detail["hint"]
    assert client.search_calls == ["示例文章标题"]          # 没配置时仍走原来的标题反查
    assert client.detail_calls == []


def test_detail_numeric_id_path_unchanged(monkeypatch):
    client, store = _wire_detail(monkeypatch, ARTICLE_AWEME, _Transport(_ok()))
    from console import api as apimod

    out = apimod.video_detail(aweme_id=AID, request=_stub_request())
    slim = out["aweme"]
    assert client.detail_calls == [AID] and len(store.upserts) == 1
    assert "command" not in slim and "detail_error" not in slim
    assert slim["article"]["title"] == "示例文章标题"       # 长文正文与解析入口无关, 都会带上
    assert slim["resolve"]["reason"] == "entry_semantics_aweme"


def test_detail_upstream_failure_without_command_still_502_text(monkeypatch):
    client, _store = _wire_detail(monkeypatch, None, _Transport(_ok()))
    monkeypatch.setattr(AW, "_detail_sync_chain", _chain_fail)
    from console import api as apimod

    with pytest.raises(HTTPException) as ei:
        apimod.video_detail(aweme_id=AID, request=_stub_request())
    assert ei.value.status_code == 502 and isinstance(ei.value.detail, str)


# ----------------------------------------------------------------- 不带链接的纯文本：由后端判断是不是口令分享
# 解析页不再自己枚举口令的包裹符（服务端下发、会变化），不带链接的文本一律送来由后端判断。
@pytest.mark.parametrize("text", [
    "v.douyin.com/AbCdEf/",                       # 不带协议头的短链：只识别、不展开
    "https://v.douyin.com/AbCdEf/",
    AID,                                         # 纯数字 id 经 short_url 传入
    SAMPLE,
    "3.02 \uffe0\uffe0AbCdEfGhIjK\uffe0\uffe0 打开抖音，直接粘贴这条搜索 示例文章标题",
    #  ^ 包裹符是 ￠￠…￠￠，提示语里也没有「复制打开抖音」：解析页旧的白名单会把它挡掉
    "分享 \U0001f601\U0001f602\U0001f603\U0001f604\U0001f606\U0001f609\U0001f60b\U0001f60a\U0001f60c\U0001f60d 给你",
    #  ^ emoji 口令，没有任何提示语
])
def test_plain_input_that_the_backend_can_handle(text):
    from console.routes import media_parse as mp

    assert mp._plain_input_unrecognized(text) is False


@pytest.mark.parametrize("text", [
    "hello world",
    "随手输入的一句话",
    "12345",                                      # 位数不够，不是 aweme_id
    "www.example.com/x",                          # 不带协议头、也不是短链域
])
def test_plain_input_unrecognized(text):
    from console.routes import media_parse as mp

    assert mp._plain_input_unrecognized(text) is True


def test_detail_plain_text_rejected_before_quota_and_account(monkeypatch):
    from console import api as apimod
    from console import user_auth as uamod

    touched = []
    monkeypatch.setattr(uamod, "consume_user_quota",
                        lambda *a, **k: touched.append("quota") or (True, "", -1))
    monkeypatch.setattr(apimod, "client_for", lambda account_id=None: touched.append("client"))
    with pytest.raises(HTTPException) as ei:
        apimod.video_detail(short_url="随手输入的一句话", request=_stub_request())
    assert ei.value.status_code == 400
    detail = ei.value.detail
    assert isinstance(detail, dict)
    assert detail["code"] == "INPUT_UNRECOGNIZED"
    assert detail["reason_code"] == "unrecognized_input"
    assert detail["error"] and detail["hint"]
    assert touched == []                          # 没占额度、没选账号


@pytest.mark.parametrize("text", [
    "3.02 \uffe0\uffe0AbCdEfGhIjK\uffe0\uffe0 打开抖音，直接粘贴这条搜索 示例文章标题",
    "分享 \U0001f601\U0001f602\U0001f603\U0001f604\U0001f606\U0001f609\U0001f60b\U0001f60a\U0001f60c\U0001f60d 给你",
])
def test_detail_share_text_without_known_marker_is_resolved(monkeypatch, text):
    """包裹符不在解析页旧的白名单里、也没有「复制打开抖音」提示语的分享文案：照样精确解析。"""
    client, store = _wire_detail(monkeypatch, ARTICLE_AWEME, _Transport(_ok()))
    monkeypatch.setenv(dc.ENV_DEVICE_ID, DEV)
    from console import api as apimod

    out = apimod.video_detail(short_url=text, request=_stub_request())
    assert client.detail_calls == [AID] and len(store.upserts) == 1
    assert out["aweme"]["aweme_id"] == AID
    assert out["aweme"]["command"]["via"] == "protocol"
    assert client.search_calls == []              # 精确解析成功，没有退回标题反查


# ----------------------------------------------------------------- 路由: 批量解析
def test_batch_parse_command_lines(monkeypatch):
    from console import api as apimod

    client, store = _wire_detail(monkeypatch, ARTICLE_AWEME, _Transport(_ok()))
    monkeypatch.setattr(apimod.time, "sleep", lambda *_a, **_k: None)
    monkeypatch.setenv(dc.ENV_DEVICE_ID, DEV)
    out = apimod.video_batch_parse(apimod.BatchParseIn(items=[SAMPLE, "一段普通的文字"], limit=2))
    assert out["count"] == 2 and out["ok"] == 1 and out["failed"] == 1
    hit, miss = out["results"]
    assert hit["ok"] is True and hit["aweme"]["aweme_id"] == AID
    assert hit["aweme"]["command"]["via"] == "protocol"
    assert hit["aweme"]["article"]["markdown"] == ARTICLE_MARKDOWN
    assert miss["ok"] is False and miss["reason_code"] == "unrecognized_input"
    assert client.detail_calls == [AID] and len(store.upserts) == 1


def test_batch_parse_command_failure_reason(monkeypatch):
    from console import api as apimod

    _wire_detail(monkeypatch, ARTICLE_AWEME, _Transport((200, b"")))
    monkeypatch.setattr(apimod.time, "sleep", lambda *_a, **_k: None)
    monkeypatch.setattr(dc, "_live_settings", lambda: None)
    out = apimod.video_batch_parse(apimod.BatchParseIn(items=[SAMPLE], limit=1))
    row = out["results"][0]
    assert out["ok"] == 0 and row["ok"] is False
    assert row["reason_code"] == "command_not_configured" and row["hints"]
    assert "DY_DOUYIN_DEVICE_ID" in row["error"]


# ----------------------------------------------------------------- parse_media.article_of
def test_article_of():
    from console.parse_media import article_of

    art = article_of(ARTICLE_AWEME)
    assert art == {"article_id": AID, "title": "示例文章标题", "abstract": "摘要",
                   "markdown": ARTICLE_MARKDOWN, "truncated": False, "read_time": 3}
    plain = dict(ARTICLE_AWEME, article_info={"article_content": "直接就是正文"})
    assert article_of(plain)["markdown"] == "直接就是正文"
    assert article_of({"aweme_id": AID}) is None
    assert article_of({"article_info": {}}) is None
    assert article_of(None) is None
    long = dict(ARTICLE_AWEME, article_info={"article_title": "长文", "article_content": "字" * 10})
    big = article_of(long)
    assert big["truncated"] is False and len(big["markdown"]) == 10
    monkey = pytest.MonkeyPatch()
    monkey.setattr("console.parse_media.ARTICLE_MAX_CHARS", 5)
    try:
        cut = article_of(long)
        assert cut["truncated"] is True and cut["markdown"] == "字" * 5
    finally:
        monkey.undo()


# ----------------------------------------------------------------- 设置中心存取口径
class _SettingStoreCase(unittest.IsolatedAsyncioTestCase):
    """用项目自己的 Settings + Store（临时库）验证设备号的保存 / 重开 / 读取口径。"""

    async def test_device_id_roundtrip(self):
        import os
        import shutil
        import tempfile
        from unittest import mock

        from console.settings import Settings
        from console.store import Store

        d = tempfile.mkdtemp(prefix="dy-dycmd-")
        try:
            st = Store(os.path.join(d, "console.db"))
            await st.start()
            try:
                sg = Settings(st).load()
                assert dc.configured_device_id(sg) == ("", "")
                # 与 PATCH /api/platforms/douyin/settings 的写法一致
                assert (await sg.set("platforms.douyin.command_device_id", DEV,
                                     by="admin"))["ok"] is True
                # 重新启动后的读取路径: 存库键是 cfg.platforms.douyin.command_device_id,
                # load() 要还原成嵌套结构, 点分路径才能取到
                again = Settings(st).load()
                assert again.get(dc.SETTING_PATH) == DEV
                with mock.patch.dict(os.environ, {}, clear=True):
                    assert dc.configured_device_id(again) == (DEV, "settings")
                    with mock.patch.object(dc, "_live_settings", lambda: again):
                        assert dc.status() == {"enabled": True, "source": "settings",
                                               "reason": "ok"}
                # 平台独立配置不进核心设置面板 (13 类 / 184 个可见字段的不变量)
                panel = again.as_panel()
                assert len(panel) == 13
                assert sum(len(cat["fields"]) for cat in panel) == 184
                # 清空后退回环境变量
                assert (await again.set("platforms.douyin.command_device_id", "",
                                        by="admin"))["ok"] is True
                with mock.patch.dict(os.environ, {dc.ENV_DEVICE_ID: "1234567890123457"}):
                    assert dc.configured_device_id(again) == ("1234567890123457", "env")
            finally:
                await st.close()
        finally:
            shutil.rmtree(d, ignore_errors=True)
