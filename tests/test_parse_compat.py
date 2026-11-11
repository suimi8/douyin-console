# -*- coding: utf-8 -*-
"""parse_compat P0-02 ~ P0-07：统一识别层契约 / 规则 / 裁决 / 短链守卫。

全部离线：短链展开一律通过注入桩完成，桩计数即为"外发次数"。
"""
from __future__ import annotations

import inspect
import time
from dataclasses import FrozenInstanceError, fields

import pytest

from console import target_resolve as tr

SEC_A = "MS4wLjAB" + "A" * 32
SEC_B = "MS4wLjAB" + "B" * 40
SEC_C = "MS4wLjAB" + "C" * 32
AID1 = "7300000000000000001"
AID2 = "7300000000000000002"
AID3 = "7300000000000000003"
SHORT_URL = "https://v.douyin.com/iRNBho6u/"


class _Expander:
    """可计数、可注入失败的展开器桩（零网络）。"""

    def __init__(self, final=("", ""), exc=None):
        self.calls = []
        self.final = final
        self.exc = exc

    def __call__(self, url):
        self.calls.append(url)
        if self.exc is not None:
            raise self.exc
        return self.final


# ---------------------------------------------------------------- 契约


def test_contract_schema_enum_sets_are_exact():
    assert tr.ENTRY_VALUES == {"user", "aweme"}
    assert tr.SOURCE_VALUES == {"path", "query", "plain", "short_redirect"}
    assert tr.REASON_VALUES == {
        "entry_semantics_user",
        "entry_semantics_aweme",
        "only_candidate",
        "short_redirect",
        "unknown_input",
    }


def test_contract_schema_dataclasses_are_frozen_with_required_fields():
    assert {f.name for f in fields(tr.Candidate)} >= {
        "kind", "value", "source", "field"}
    assert {f.name for f in fields(tr.LinkMatch)} >= {
        "input", "entry", "kind", "sec_uid", "aweme_id", "matched",
        "chosen", "alt", "reason"}
    assert {f.name for f in fields(tr.ResolveResult)} == {
        "results", "ignored_lines", "dedup_count"}
    match = tr.resolve_one(f"https://www.douyin.com/user/{SEC_A}", "user")
    failed = tr.resolve_one("这不是链接", "user")
    with pytest.raises(FrozenInstanceError):
        setattr(match, "reason", "unknown_input")
    with pytest.raises(FrozenInstanceError):
        setattr(failed, "chosen", None)


def test_contract_schema_postconditions_hold_on_samples():
    samples = [
        (f"https://www.douyin.com/user/{SEC_A}", "user"),
        (f"https://www.douyin.com/user/{SEC_A}?vid={AID1}", "user"),
        (f"https://www.douyin.com/user/{SEC_A}?vid={AID1}", "aweme"),
        (f"https://www.douyin.com/video/{AID1}", "aweme"),
        (f"https://www.douyin.com/note/{AID2}", "aweme"),
        (f"https://www.douyin.com/slides/{AID3}", "aweme"),
        (f"https://www.douyin.com/discover?vid={AID1}", "aweme"),
        (f"https://www.douyin.com/discover?modal_id={AID2}", "aweme"),
        (f"https://www.douyin.com/discover?aweme_id={AID3}", "aweme"),
        (AID1, "aweme"),
        ("随手一写", "user"),
        ("", "user"),
    ]
    for text, entry in samples:
        match = tr.resolve_one(text, entry)
        assert isinstance(match, tr.LinkMatch)
        assert match.entry == entry
        assert match.reason in tr.REASON_VALUES
        assert match.kind in {"user", "aweme", "short_url", "unknown"}
        assert len(match.input) <= 500
        if match.chosen is not None:
            assert match.chosen in match.matched
        if match.alt is not None:
            assert match.alt in match.matched
            assert match.alt != match.chosen
        for candidate in match.matched:
            assert candidate.source in tr.SOURCE_VALUES
            assert candidate.kind in {"user", "aweme"}
        assert (match.sec_uid is None) or match.sec_uid.startswith("MS4wLjAB")
        assert (match.aweme_id is None) or match.aweme_id.isdigit()


def test_contract_schema_input_is_truncated_to_500():
    match = tr.resolve_one("x" * 900, "aweme")
    assert match.input == "x" * 500
    assert match.reason == "unknown_input"


# ------------------------------------------------- 作品 id：vid == modal


def test_vid_equals_modal_id_peer_candidates():
    by_vid = tr.resolve_one(
        f"https://www.douyin.com/discover?vid={AID1}", "aweme")
    by_modal = tr.resolve_one(
        f"https://www.douyin.com/discover?modal_id={AID1}", "aweme")
    assert by_vid.chosen == tr.Candidate("aweme", AID1, "query", "vid")
    assert by_modal.chosen == tr.Candidate("aweme", AID1, "query", "modal_id")
    assert by_vid.aweme_id == by_modal.aweme_id == AID1
    assert by_vid.reason == by_modal.reason == "entry_semantics_aweme"


def test_vid_equals_modal_id_aweme_id_alias():
    m = tr.resolve_one(f"https://www.douyin.com/discover?aweme_id={AID2}", "aweme")
    assert m.chosen == tr.Candidate("aweme", AID2, "query", "aweme_id")
    assert m.kind == "aweme"


@pytest.mark.parametrize(
    "path_form",
    [f"https://www.douyin.com/video/{AID1}",
     f"https://www.douyin.com/note/{AID1}",
     f"https://www.douyin.com/slides/{AID1}"],
)
def test_vid_equals_modal_id_path_forms(path_form):
    m = tr.resolve_one(path_form, "aweme")
    assert m.chosen == tr.Candidate("aweme", AID1, "path", "aweme_id")
    assert m.reason == "entry_semantics_aweme"


def test_vid_equals_modal_id_path_beats_vid_then_plain():
    both = tr.resolve_one(
        f"https://www.douyin.com/video/{AID1}?vid={AID2} {AID3}", "aweme")
    assert both.chosen.value == AID1
    assert both.chosen.source == "path"
    assert {c.value for c in both.matched} == {AID1, AID2, AID3}

    vid_then_plain = tr.resolve_one(
        f"https://www.douyin.com/discover?vid={AID1} {AID2}", "aweme")
    assert vid_then_plain.chosen.value == AID1
    assert vid_then_plain.chosen.source == "query"


def test_vid_equals_modal_id_length_bounds():
    assert tr.resolve_one("1" * 14, "aweme").kind == "unknown"
    assert tr.resolve_one("1" * 15, "aweme").chosen.value == "1" * 15
    assert tr.resolve_one("1" * 22, "aweme").chosen.value == "1" * 22
    assert tr.resolve_one("1" * 23, "aweme").kind == "unknown"
    trailing = tr.resolve_one(f"https://www.douyin.com/video/{'1' * 23}", "aweme")
    assert trailing.kind == "unknown"


def test_vid_equals_modal_id_perf_single_and_bulk():
    sample = f"https://www.douyin.com/user/{SEC_A}?from_tab_name=main&vid={AID1}"
    tr.resolve_one(sample, "user")
    start = time.perf_counter()
    for _ in range(1000):
        tr.resolve_one(sample, "user")
    per_ms = (time.perf_counter() - start) * 1000.0 / 1000.0
    assert per_ms <= 5.0, "单条识别平均 %.4f ms 超过 5 ms" % per_ms

    bulk = "\n".join("https://www.douyin.com/user/MS4wLjAB%032d" % i
                     for i in range(1000))
    start = time.perf_counter()
    result = tr.resolve_many(bulk, "user")
    bulk_ms = (time.perf_counter() - start) * 1000.0
    assert len(result.results) == 1000
    assert bulk_ms <= 200.0, "1000 条批量识别 %.2f ms 超过 200 ms" % bulk_ms


# ---------------------------------------------------- 主页链接 + query


@pytest.mark.parametrize(
    "query",
    [
        "",
        "?from_tab_name=main",
        f"?vid={AID1}",
        "?previous_page=app_code_link",
        "?enter_from=share_link",
        f"?from_tab_name=main&vid={AID1}&previous_page=app&enter_from=share",
    ],
)
def test_user_url_query_variants_never_change_sec_uid(query):
    match = tr.resolve_one(f"https://www.douyin.com/user/{SEC_A}{query}", "user")
    assert match.sec_uid == SEC_A
    assert match.chosen == tr.Candidate("user", SEC_A, "path", "sec_uid")
    assert match.reason == "entry_semantics_user"


def test_user_url_query_ignores_non_sec_uid_uid_parameter():
    match = tr.resolve_one(
        f"https://www.douyin.com/share/user/{SEC_B}?uid={AID1}", "user")
    assert match.sec_uid == SEC_B
    assert match.aweme_id is None


def test_user_url_query_sec_uid_length_and_prefix_bounds():
    too_short = "MS4wLjAB" + "A" * 31
    assert len(too_short) == 39
    assert tr.resolve_one(
        f"https://www.douyin.com/user/{too_short}", "user").kind == "unknown"

    longest = "MS4wLjAB" + "A" * 72
    assert len(longest) == 80
    assert tr.resolve_one(
        f"https://www.douyin.com/user/{longest}", "user").sec_uid == longest

    too_long = "MS4wLjAB" + "A" * 73
    assert len(too_long) == 81
    assert tr.resolve_one(
        f"https://www.douyin.com/user/{too_long}", "user").kind == "unknown"

    bad_prefix = "MS4wLjAC" + "A" * 32
    assert tr.resolve_one(
        f"https://www.douyin.com/user/{bad_prefix}", "user").kind == "unknown"


def test_user_url_query_bare_sec_uid_for_batch_entry():
    match = tr.resolve_one(SEC_A, "user")
    assert match.chosen == tr.Candidate("user", SEC_A, "plain", "sec_uid")
    assert match.reason == "entry_semantics_user"


# ------------------------------------------------------- 入口语义冲突


CONFLICT_TEXTS = [
    ("user_plus_vid",
     f"https://www.douyin.com/user/{SEC_A}?from_tab_name=main&vid={AID1}"),
    ("user_plus_modal_id",
     f"https://www.douyin.com/user/{SEC_A}?modal_id={AID2}"),
    ("user_and_video_urls",
     f"https://www.douyin.com/user/{SEC_A} https://www.douyin.com/video/{AID3}"),
    ("user_plus_plain_id",
     f"https://www.douyin.com/user/{SEC_A} {AID2}"),
]


@pytest.mark.parametrize("name,text", CONFLICT_TEXTS)
@pytest.mark.parametrize("entry", ["user", "aweme"])
def test_conflict_priority_by_entry_semantics(name, text, entry):
    match = tr.resolve_one(text, entry)
    assert len(match.matched) == 2, (name, entry, match.matched)
    kinds = {c.kind for c in match.matched}
    assert kinds == {"user", "aweme"}

    if entry == "user":
        assert match.chosen.kind == "user"
        assert match.chosen.value == SEC_A
        assert match.reason == "entry_semantics_user"
        assert match.alt is not None and match.alt.kind == "aweme"
    else:
        assert match.chosen.kind == "aweme"
        assert match.reason == "entry_semantics_aweme"
        assert match.alt is not None and match.alt.kind == "user"
        assert match.alt.value == SEC_A

    assert match.sec_uid == SEC_A
    assert match.aweme_id is not None


def test_conflict_priority_entry_aweme_picks_path_over_query():
    match = tr.resolve_one(
        f"https://www.douyin.com/user/{SEC_A} https://www.douyin.com/video/{AID3}"
        f"?vid={AID1}", "aweme")
    assert match.chosen == tr.Candidate("aweme", AID3, "path", "aweme_id")
    assert match.alt.kind == "user"


def test_conflict_priority_only_candidate_reason():
    aweme_only = tr.resolve_one(f"https://www.douyin.com/video/{AID1}", "user")
    assert aweme_only.chosen.kind == "aweme"
    assert aweme_only.reason == "only_candidate"
    assert aweme_only.alt is None

    user_only = tr.resolve_one(f"https://www.douyin.com/user/{SEC_A}", "aweme")
    assert user_only.chosen.kind == "user"
    assert user_only.reason == "only_candidate"
    assert user_only.alt is None


# --------------------------------------------------- 混合粘贴与去重


MIXED_PASTE = "\n".join([
    f"https://www.douyin.com/user/{SEC_A}",
    f"https://www.douyin.com/user/{SEC_A}?from_tab_name=main",
    f"https://www.douyin.com/user/{SEC_B}",
    "，；。",
    "",
    f"7.43 复制打开抖音，看看【某标题】 https://www.douyin.com/video/{AID1}",
    f"https://www.douyin.com/video/{AID1}?previous_page=app_code_link",
    f"https://www.douyin.com/video/{AID2}，https://www.douyin.com/user/{SEC_C}",
    f"https://www.douyin.com/user/{SEC_A}。",
    AID2,
])


def test_mixed_paste_dedup_split_ignore():
    expander = _Expander()
    result = tr.resolve_many(MIXED_PASTE, "user", expand=expander)
    assert expander.calls == []
    assert len(result.results) == 5
    rows = [m.chosen for m in result.results]
    users = [c for c in rows if c.kind == "user"]
    awemes = [c for c in rows if c.kind == "aweme"]
    assert {c.value for c in users} == {SEC_A, SEC_B, SEC_C}
    assert {c.value for c in awemes} == {AID1, AID2}
    assert result.ignored_lines == 2
    assert result.dedup_count == 4
    keys = [(c.kind, c.value) for c in rows]
    assert len(keys) == len(set(keys))


def test_mixed_paste_dedup_share_prefix_and_separators():
    raw = (f"复制打开抖音 https://www.douyin.com/user/{SEC_B}；"
           f"https://www.douyin.com/video/{AID1}，{AID3}\n"
           f"https://www.douyin.com/user/{SEC_B}?from_tab_name=main")
    result = tr.resolve_many(raw, "aweme")
    assert [m.chosen.kind for m in result.results] == ["user", "aweme", "aweme"]
    assert result.results[0].chosen.value == SEC_B
    assert {result.results[1].chosen.value, result.results[2].chosen.value} == {
        AID1, AID3}
    assert result.ignored_lines == 0
    assert result.dedup_count == 1


def test_mixed_paste_dedup_empty_input_has_no_requests():
    expander = _Expander()
    result = tr.resolve_many("\n，\n。\n  \n", "user", expand=expander)
    assert result.results == ()
    assert result.ignored_lines == 4
    assert result.dedup_count == 0
    assert expander.calls == []


# ------------------------------------------------------- 短链守卫


def test_short_url_guard_non_short_domain_never_expands():
    expander = _Expander(final=("https://www.douyin.com/video/%s" % AID1, ""))
    for text in [
        f"https://www.douyin.com/video/{AID1}",
        f"https://www.douyin.com/user/{SEC_A}?vid={AID1}",
        f"https://example.com/{AID2}",
        f"https://douyin.com/video/{AID1}",
    ]:
        tr.resolve_one(text, "aweme", expand=expander)
    assert expander.calls == []


def test_short_url_guard_calls_only_injected_expander():
    expander = _Expander(final=("https://www.douyin.com/video/%s" % AID1, ""))
    match = tr.resolve_one(SHORT_URL, "aweme", expand=expander)
    assert expander.calls == [SHORT_URL]
    assert match.kind == "aweme"
    assert match.chosen == tr.Candidate("aweme", AID1, "short_redirect",
                                        "aweme_id")
    assert match.reason == "short_redirect"
    assert match.detail == ""

    ies = "https://www.iesdouyin.com/share/video/%s/" % AID2
    expander2 = _Expander(final=("https://www.douyin.com/note/%s" % AID2, ""))
    match2 = tr.resolve_one("复制打开抖音 %s 看看" % ies, "aweme", expand=expander2)
    assert expander2.calls == [ies]
    assert match2.chosen.value == AID2


def test_short_url_guard_expand_timeout_maps_to_unresolved():
    expander = _Expander(exc=TimeoutError("expand timed out"))
    match = tr.resolve_one(SHORT_URL, "aweme", expand=expander)
    assert expander.calls == [SHORT_URL]
    assert match.kind == "short_url"
    assert match.chosen is None and match.alt is None
    assert match.reason == "unknown_input"
    assert match.reason_code == tr.SHORT_URL_UNRESOLVED == "short_url_unresolved"
    assert match.detail == SHORT_URL[:40]
    assert len(match.detail) <= 40


@pytest.mark.parametrize(
    "final",
    [("", ""), ("https://www.douyin.com/", ""),
     ("https://www.douyin.com/user/not-a-sec-uid", "")],
)
def test_short_url_guard_empty_expansion_is_unresolved(final):
    expander = _Expander(final=final)
    match = tr.resolve_one(SHORT_URL, "user", expand=expander)
    assert expander.calls == [SHORT_URL]
    assert match.reason_code == "short_url_unresolved"
    assert match.reason == "unknown_input"


def test_short_url_guard_without_expander_stays_local():
    match = tr.resolve_one(SHORT_URL, "aweme")
    assert match.kind == "short_url"
    assert match.chosen is None
    assert match.reason == "short_redirect"
    assert match.reason_code is None
    result = tr.resolve_many(SHORT_URL + "\n" + SHORT_URL, "aweme")
    assert len(result.results) == 1
    assert result.dedup_count == 1
    assert result.results[0].kind == "short_url"


def test_short_url_guard_defaults_are_tightened():
    from protocol.douyin_client_v5 import resolve_short_url

    params = inspect.signature(resolve_short_url).parameters
    assert list(params)[:3] == ["url", "timeout", "hops"]
    assert params["timeout"].default == 5
    assert params["hops"].default == 5

# ============================================ P0-17 补充：空档案 / 批量 / 契约快照
# 全部离线：网络调用一律替换为文件内桩，桩计数即可证明"零外发"。


def test_empty_profile_keeps_sec_uid(monkeypatch):
    """上游 ``profile()`` 返回 ``{}``：路径 ``sec_uid`` 必赢且回传上游状态。"""
    import asyncio

    from console import aweme_async as awamod

    async def _empty_profile(self, sec_uid):
        return {}

    monkeypatch.setattr(awamod.AwemeClient, "profile", _empty_profile)
    ac = awamod.AwemeClient(None, None, http=object())
    out = asyncio.run(ac.resolve("https://www.douyin.com/user/%s" % SEC_A))

    assert out["sec_uid"] == SEC_A
    assert out["via"] == "user_url"
    assert out["reason"] == "entry_semantics_user"
    assert out["chosen"] is not None and out["chosen"]["kind"] == "user"
    assert out["matched"] and out["matched"][0]["value"] == SEC_A
    assert "没解析出 sec_uid" not in str(out)

    assert "upstream_status" in out, "空档案未回传 upstream_status: %r" % (
        sorted(out),)
    assert out["upstream_status"] in {"empty_body", "non_json"}, (
        "空档案 upstream_status 应为 empty_body/non_json，实得 %r"
        % (out.get("upstream_status"),))


def test_empty_profile_keeps_sec_uid_profile_batch_status(monkeypatch):
    """同一空档案走 ``profile_batch``：身份保留、计数不落 0、状态为 empty_body。"""
    import asyncio

    from console import aweme_async as awamod

    async def _empty_profile(self, sec_uid):
        return {}

    monkeypatch.setattr(awamod.AwemeClient, "profile", _empty_profile)
    ac = awamod.AwemeClient(None, None, http=object())
    out = asyncio.run(ac.profile_batch("https://www.douyin.com/user/%s"
                                       % SEC_A))

    assert out["identity"]["sec_uid"] == SEC_A
    assert out["upstream_status"] == "empty_body"
    assert out["aweme_count"] is None
    assert out["profile"]["sec_uid"] is None


class _BatchDetailClient:
    """作品详情桩：短链形态一律 ValueError，数字 id 直通最小作品。"""

    def __init__(self):
        self.detail_calls = []
        self.short_calls = []

    def detail(self, aweme_id):
        self.detail_calls.append(aweme_id)
        return {"aweme_id": aweme_id, "desc": "stub",
                "author": {"sec_uid": SEC_A}}

    def detail_by_short_url(self, url):
        self.short_calls.append(url)
        raise ValueError("share url is not an aweme page")


class _StubAccount:
    account_id = "stub-account"


class _StubStore:
    """最小落库桩：全部为无副作用的空实现。"""

    async def library_upsert(self, *a, **k):
        return None

    async def library_upsert_many(self, *a, **k):
        return None

    def library_upsert_sync(self, *a, **k):
        return None


def _batch_parse_with_stubs(monkeypatch, items):
    """把批量解析的外部依赖全部换成文件内桩，返回 (结果, 详情桩)。"""
    from console import api as apimod

    client = _BatchDetailClient()

    def _fail_expand(url):
        raise TimeoutError("expand timed out (stub)")

    monkeypatch.setattr(apimod, "client_for",
                        lambda account_id=None: (client, _StubAccount()))
    monkeypatch.setattr(apimod, "_store", lambda: _StubStore())
    monkeypatch.setattr(apimod, "_expand_short_url", _fail_expand)
    monkeypatch.setattr(apimod.time, "sleep", lambda *_a, **_k: None)
    out = apimod.video_batch_parse(
        apimod.BatchParseIn(items=list(items), limit=len(items)))
    return out, client


def test_batch_parse_reason_code(monkeypatch):
    """批量解析：未识别 / ?vid= 命中 / 短链桩失败 三档 reason_code 与 hints。"""
    from console import api as apimod

    vid_url = "https://www.douyin.com/discover?vid=%s" % AID3
    local = apimod._resolve_share_match(vid_url)
    assert local is not None and local.aweme_id == AID3

    out, client = _batch_parse_with_stubs(
        monkeypatch, ["hello world", vid_url, SHORT_URL])
    assert out["count"] == 3
    assert out["ok"] == 1 and out["failed"] == 2
    assert client.short_calls == [SHORT_URL]

    unrecognized, hit, unresolved = out["results"]
    assert unrecognized["ok"] is False
    assert unrecognized["reason_code"] == "unrecognized_input"
    assert unrecognized["hints"]

    assert hit["ok"] is True
    assert hit["aweme"]["aweme_id"] == AID3
    assert hit["chosen"]["field"] == "vid"
    assert hit["reason_code"] is None and hit["hints"] == []

    assert unresolved["ok"] is False
    assert unresolved["reason_code"] == "short_url_unresolved"
    assert unresolved["hints"]


_USER_TARGET = ("https://www.douyin.com/user/%s?from_tab_name=main&vid=%s"
                % (SEC_A, AID1))


class _UserStubClient:
    """用户侧桩：输出结构与 ``AwemeClient`` 对应方法保持一致。"""

    async def resolve(self, target):
        return {"input": target, "via": "user_url", "uid": None,
                "sec_uid": SEC_A, "short_id": None, "display_id": None,
                "nickname": None, "signature": "", "avatar": None,
                "aweme_count": None, "follower_count": None,
                "following_count": None, "total_favorited": None,
                "ip_location": None, "is_verified": None, "room_id": None,
                "matched": [], "chosen": None,
                "reason": "entry_semantics_user", "alt": None}

    async def profile_batch(self, target):
        return {"identity": await self.resolve(target),
                "profile": {"sec_uid": SEC_A, "nickname": None},
                "aweme_count": None, "status_code": 0,
                "upstream_status": "ok", "reason_code": None}

    async def posts_batch(self, sec_uid, **kwargs):
        return {"target": sec_uid, "kind": "posts",
                "items": [{"aweme_id": AID1}], "new": 1, "total_known": 1,
                "pages": 1, "done": True, "resumed": False, "cursor": 0,
                "kinds": {"video": 1}, "error": None}

    async def favorites_batch(self, sec_uid, **kwargs):
        return {"target": sec_uid, "kind": "favorites", "items": [],
                "new": 0, "total_known": 0, "pages": 1, "done": True,
                "resumed": False, "cursor": 0, "kinds": {}, "error": None}

    async def mixes(self, sec_uid, count=20):
        return [{"mix_id": "mix-1", "mix_name": "stub",
                 "cover": {"url_list": ["https://example.invalid/c.jpg"]},
                 "statis": {"video_cnt_disp": "3"}}]


_USER_ENDPOINT_SNAPSHOT = {
    "resolve": {"ok", "input", "via", "uid", "sec_uid", "short_id",
                "display_id", "nickname", "signature", "avatar",
                "aweme_count", "follower_count", "following_count",
                "total_favorited", "ip_location", "is_verified", "room_id",
                "matched", "chosen", "reason", "alt", "upstream_status"},
    "profile": {"identity", "profile", "aweme_count", "status_code",
                "reason_code", "matched", "chosen", "reason",
                "upstream_status"},
    "posts": {"target", "kind", "items", "new", "total_known", "pages",
              "done", "resumed", "cursor", "kinds", "error", "identity",
              "matched", "chosen", "reason", "upstream_status"},
    "favorites": {"target", "kind", "items", "new", "total_known", "pages",
                  "done", "resumed", "cursor", "kinds", "error", "identity",
                  "matched", "chosen", "reason", "upstream_status"},
    "mixes": {"sec_uid", "count", "mixes", "matched", "chosen", "reason",
              "upstream_status"},
}

_USER_DIAGNOSTIC_KEYS = ("matched", "chosen", "reason", "upstream_status")


def _user_endpoint_payloads(monkeypatch):
    """五个用户侧端点全部走桩调用（不启服务、不建客户端、零外发）。"""
    import asyncio

    from console import api as apimod

    client = _UserStubClient()

    async def _aw(account_id=None):
        return client, None, _StubAccount()

    monkeypatch.setattr(apimod, "_aw", _aw)
    monkeypatch.setattr(apimod, "_store", lambda: _StubStore())
    return {
        "resolve": asyncio.run(apimod.user_resolve(_USER_TARGET)),
        "profile": asyncio.run(apimod.user_profile(_USER_TARGET)),
        "posts": asyncio.run(apimod.user_posts(_USER_TARGET)),
        "favorites": asyncio.run(apimod.user_favorites(_USER_TARGET)),
        "mixes": asyncio.run(apimod.user_mixes(_USER_TARGET)),
    }


def test_no_regress_contracts(monkeypatch):
    """五端点键集合快照：既有必填键一个不少，且已增补识别诊断字段。"""
    payloads = _user_endpoint_payloads(monkeypatch)
    assert set(payloads) == set(_USER_ENDPOINT_SNAPSHOT)

    for name, snapshot in _USER_ENDPOINT_SNAPSHOT.items():
        body = payloads[name]
        missing = snapshot - set(body)
        assert not missing, "%s 响应缺键: %s" % (name, sorted(missing))
        for key in _USER_DIAGNOSTIC_KEYS:
            assert key in body, "%s 未增补 %s" % (name, key)

    assert payloads["resolve"]["sec_uid"] == SEC_A
    assert payloads["resolve"]["ok"] is True
    assert payloads["profile"]["identity"]["sec_uid"] == SEC_A
    assert payloads["posts"]["identity"]["sec_uid"] == SEC_A
    assert payloads["posts"]["items"] == []
    assert payloads["favorites"]["items"] == []
    assert payloads["mixes"]["sec_uid"] == SEC_A
    assert payloads["mixes"]["count"] == 1
# ===================================== P1-12 追加：候选集 / 四态 / 契约增补
# 全部离线：上游 client 一律换成文件内桩；下载目录重定向到 tmp_path，
# 不写项目 out/、不启服务、零网络。

_PLAY_ADDR_URL = "https://cdn.example.invalid/play_addr.mp4"
_H264_URL = "https://cdn.example.invalid/play_addr_h264.mp4"
_DOWNLOAD_URL = "https://cdn.example.invalid/download_addr.mp4"
_STAT_KEYS = ("play_count", "digg_count", "comment_count",
              "collect_count", "share_count")
_LEGACY_AWEME_KEYS = {
    "aweme_id", "desc", "type", "create_time", "author", "statistics",
    "has_images", "play_url", "cover", "duration", "images", "image_items",
    "music", "video_keys",
}
_ADDITIVE_AWEME_KEYS = {"play_candidates", "statistics_meta",
                        "play_error_reason", "resolve"}


def _gear_video(with_play_addr=True, with_h264=False, with_download=False):
    """三档 bit_rate（体积 3MB / 1MB / 2MB，故意乱序）+ 可选其它来源。"""
    video = {
        "bit_rate": [
            {"gear_name": "high",
             "play_addr": {"url_list": ["https://cdn.example.invalid/br_high.mp4"],
                           "data_size": 3000000}},
            {"gear_name": "low",
             "play_addr": {"url_list": ["https://cdn.example.invalid/br_low.mp4"],
                           "data_size": 1000000}},
            {"gear_name": "mid",
             "play_addr": {"url_list": ["https://cdn.example.invalid/br_mid.mp4"],
                           "data_size": 2000000}},
        ]
    }
    if with_play_addr:
        video["play_addr"] = {"url_list": [_PLAY_ADDR_URL], "data_size": 512}
    if with_h264:
        video["play_addr_h264"] = {"url_list": [_H264_URL]}
    if with_download:
        video["download_addr"] = {"url_list": [_DOWNLOAD_URL]}
    return video


# ------------------------------------------- 组 1：候选集排序


def test_play_candidates_order_contiguous_start_play_addr():
    """1 个 play_addr + 3 档 bit_rate：≥4 候选、order 连续、play_url == order0。"""
    from console import parse_media
    from console import play_candidates as pc

    video = _gear_video()
    cands = pc.build(video)
    assert len(cands) >= 4
    assert [c["order"] for c in cands] == list(range(len(cands)))
    assert cands[0]["source"] == "play_addr"
    assert cands[0]["url"] == _PLAY_ADDR_URL
    assert cands[0]["order"] == 0
    assert [c["gear"] for c in cands if c["source"] == "bit_rate"] == [
        "low", "mid", "high"]
    assert [c["size"] for c in cands if c["source"] == "bit_rate"] == [
        1000000, 2000000, 3000000]
    assert {c["url"] for c in cands} == {
        _PLAY_ADDR_URL, "https://cdn.example.invalid/br_low.mp4",
        "https://cdn.example.invalid/br_mid.mp4",
        "https://cdn.example.invalid/br_high.mp4"}

    slim = parse_media.slim_aweme({"aweme_id": AID1, "video": video})
    assert slim["play_candidates"] == cands
    assert slim["play_url"] == cands[0]["url"] == _PLAY_ADDR_URL


def test_play_candidates_h264_precedes_bit_rate():
    """有 play_addr_h264 时它排在 bit_rate 之前（浏览器原生兼容优先）。"""
    from console import play_candidates as pc

    cands = pc.build(_gear_video(with_play_addr=False, with_h264=True))
    sources = [c["source"] for c in cands]
    assert "play_addr_h264" in sources and "bit_rate" in sources
    assert sources.index("play_addr_h264") < sources.index("bit_rate")
    assert cands[0]["source"] == "play_addr_h264"
    assert cands[0]["url"] == _H264_URL
    assert [c["order"] for c in cands] == list(range(len(cands)))


# ------------------------------------------- 组 2：统计计数语义


def test_play_count_semantics_zero_missing_and_image_post():
    """``0`` 是 zero（可能未公开）；缺键是 unknown；图文全 not_applicable。"""
    from console import stat_meta

    zero = stat_meta.decide({"play_count": 0}, False)
    assert set(zero) == set(_STAT_KEYS)
    assert zero["play_count"] == {"state": "zero",
                                  "source": "statistics.play_count"}
    for key in _STAT_KEYS[1:]:
        assert zero[key] == {"state": "unknown",
                             "source": "statistics." + key}

    missing = stat_meta.decide({}, False)
    assert {missing[k]["state"] for k in _STAT_KEYS} == {"unknown"}

    image = stat_meta.decide({k: 99 for k in _STAT_KEYS}, True)
    assert set(image) == set(_STAT_KEYS)
    for key in _STAT_KEYS:
        assert image[key] == {"state": "not_applicable",
                              "source": "aweme.images"}
    assert stat_meta.decide({"play_count": 0}, True)["play_count"]["state"] == \
        "not_applicable", "图文优先级必须高于 zero"


# ------------------------------------------- 组 3：两处 slim 统计一致


_SLIM_PARITY_FIXTURES = [
    ("video_known", {"aweme_id": AID1, "desc": "video",
                     "statistics": {k: 7 for k in _STAT_KEYS},
                     "video": {}}),
    ("video_zero_and_string_zero", {"aweme_id": AID2,
                                    "statistics": {"play_count": 0,
                                                   "digg_count": "0"},
                                    "video": {}}),
    ("image_list", {"aweme_id": AID3,
                    "images": [{"url_list": [
                        "https://cdn.example.invalid/i.jpg"]}],
                    "statistics": {"play_count": 0}}),
    ("aweme_type_68_with_images", {"aweme_id": AID1, "aweme_type": 68,
                                   "images": [{"url_list": [
                                       "https://cdn.example.invalid/i.jpg"]}],
                                   "statistics": {}}),
    ("media_type_68_with_images", {"aweme_id": AID2, "media_type": 68,
                                   "images": [{"url_list": [
                                       "https://cdn.example.invalid/i.jpg"]}],
                                   "statistics": {k: 1 for k in _STAT_KEYS}}),
    ("statistics_missing", {"aweme_id": AID3}),
    ("statistics_null", {"aweme_id": AID1, "statistics": None}),
]


@pytest.mark.parametrize("name,aweme", _SLIM_PARITY_FIXTURES)
def test_slim_meta_parity(name, aweme):
    """同一 aweme 过两处 ``slim_aweme``：``statistics_meta`` 必须完全相等。"""
    from console import aweme_async
    from console import parse_media

    left = parse_media.slim_aweme(aweme)
    right = aweme_async.slim_aweme(aweme)
    assert left["statistics_meta"] == right["statistics_meta"], name
    assert set(left["statistics_meta"]) == set(_STAT_KEYS)
    for key, meta in left["statistics_meta"].items():
        assert set(meta) == {"state", "source"}, (name, key, meta)
        assert meta["state"] in {"known", "zero", "unknown",
                                 "not_applicable"}, (name, key, meta)
    assert set(left["statistics"]) == set(_STAT_KEYS), \
        "只增不减: statistics 必须保留 5 键"


# ------------------------------------------- 组 4：详情契约只增不改


class _DetailStubClient:
    """详情桩：数字 id 直通固定 aweme；短链形态一律 ValueError（零外发）。"""

    def __init__(self, aweme):
        self.aweme = aweme
        self.calls = []

    def detail(self, aweme_id):
        self.calls.append(aweme_id)
        return self.aweme

    def detail_by_short_url(self, url):
        raise ValueError("stub: share url is not an aweme page")


def _stub_request():
    """_current_user 需要的请求上下文桩（admin，零外部 IO）。"""
    from types import SimpleNamespace
    return SimpleNamespace(state=SimpleNamespace(
        user={"id": "admin", "username": "admin", "role": "admin"}))


def _detail_with_stubs(monkeypatch, aweme):
    from console import api as apimod
    from console import audit_log as auditmod
    from console import user_auth as uamod

    # video_detail 现走租户配额 + 成功审计, 两者直写生产 console.db,
    # 离线测试必须打桩隔离 (规则: 测试不碰生产数据)。
    monkeypatch.setattr(uamod, "consume_user_quota",
                        lambda user_id, amount=1: (True, "", -1))
    monkeypatch.setattr(auditmod, "record_audit", lambda **_kw: None)
    client = _DetailStubClient(aweme)
    monkeypatch.setattr(apimod, "client_for",
                        lambda account_id=None: (client, _StubAccount()))
    monkeypatch.setattr(apimod, "_store", lambda: _StubStore())
    return apimod.video_detail(aweme_id=AID1, request=_stub_request()), client


def test_detail_contract_additive(monkeypatch):
    """``/api/video/detail``：旧字段一个不少，新增 4 项各就位。"""
    aweme = {
        "aweme_id": AID1,
        "desc": "P1-12 详情契约",
        "aweme_type": 0,
        "create_time": 1700000000,
        "author": {"uid": "u1", "nickname": "n", "sec_uid": SEC_A},
        "statistics": {k: 10 for k in _STAT_KEYS},
        "video": _gear_video(with_download=True),
        "music": {"title": "m", "play_url": {
            "url_list": ["https://cdn.example.invalid/a.mp3"]}},
        "images": [],
    }
    out, client = _detail_with_stubs(monkeypatch, aweme)
    assert client.calls == [AID1]
    assert out["account"] == "stub-account"

    slim = out["aweme"]
    missing = _LEGACY_AWEME_KEYS - set(slim)
    assert not missing, "详情响应丢了旧字段: %s" % sorted(missing)
    lost = _ADDITIVE_AWEME_KEYS - set(slim)
    assert not lost, "详情响应缺新增字段: %s" % sorted(lost)

    assert slim["aweme_id"] == AID1
    assert slim["desc"] == "P1-12 详情契约"
    assert slim["statistics"]["play_count"] == 10
    assert set(slim["statistics"]) == set(_STAT_KEYS)
    assert slim["video_keys"] == ["bit_rate", "download_addr", "play_addr"]
    assert slim["author"]["sec_uid"] == SEC_A

    cands = slim["play_candidates"]
    assert cands and [c["order"] for c in cands] == list(range(len(cands)))
    assert slim["play_url"] == cands[0]["url"] == _PLAY_ADDR_URL
    assert slim["statistics_meta"]["play_count"] == {
        "state": "known", "source": "statistics.play_count"}
    assert slim["play_error_reason"] == "unknown"
    assert slim["resolve"]["reason"] == "entry_semantics_aweme"
    assert slim["resolve"]["chosen"]["value"] == AID1


# ------------------------------------------- 组 5：批量候选截断


def test_batch_candidates_truncated(monkeypatch):
    """6 条候选进批量解析：每项 ≤3 条，play_url 仍是 order0。"""
    from console import api as apimod
    from console import play_candidates as pc

    video = _gear_video(with_h264=True, with_download=True)
    full = pc.build(video)
    assert len(full) == 6
    client = _DetailStubClient({"aweme_id": AID3, "desc": "batch",
                                "video": video})
    monkeypatch.setattr(apimod, "client_for",
                        lambda account_id=None: (client, _StubAccount()))
    monkeypatch.setattr(apimod, "_store", lambda: _StubStore())
    monkeypatch.setattr(apimod.time, "sleep", lambda *_a, **_k: None)

    out = apimod.video_batch_parse(apimod.BatchParseIn(
        items=["https://www.douyin.com/discover?vid=%s" % AID3], limit=1))
    assert out["count"] == 1 and out["ok"] == 1
    assert client.calls == [AID3]

    row = out["results"][0]
    assert row["ok"] is True
    aw = row["aweme"]
    assert len(aw["play_candidates"]) <= 3
    assert aw["play_candidates"] == full[:3]
    assert aw["play_url"] == full[0]["url"] == _PLAY_ADDR_URL
    assert aw["play_candidates"][0]["order"] == 0
    assert [c["order"] for c in aw["play_candidates"]] == [0, 1, 2]


# ------------------------------------------- 组 6：下载复用同一 order


class _OutDirProxy:
    """把 ``Path(__file__)...`` 的定位链重定向到临时目录（不写项目 out/）。"""

    def __init__(self, base):
        self._base = base

    def resolve(self):
        return self

    @property
    def parent(self):
        return self

    def __truediv__(self, name):
        return self._base / name


class _DownloadStubClient:
    """下载桩：``detail`` 回固定作品、``download`` 只写 tmp，不发请求。"""

    def __init__(self, aweme):
        self.aweme = aweme
        self.urls = []

    def detail(self, aweme_id):
        return self.aweme

    def is_image_post(self, aweme):
        return False

    def download(self, url, dst):
        from pathlib import Path

        self.urls.append(url)
        Path(dst).write_bytes(b"stub-media")
        return len(b"stub-media")


def _download_with_stubs(monkeypatch, tmp_path, aweme):
    from console import api as apimod

    client = _DownloadStubClient(aweme)
    monkeypatch.setattr(apimod, "Path", lambda _p: _OutDirProxy(tmp_path))
    monkeypatch.setattr(apimod, "client_for",
                        lambda account_id=None: (client, _StubAccount()))
    monkeypatch.setattr(apimod, "_store", lambda: _StubStore())
    return apimod, client


def test_download_reuses_order(monkeypatch, tmp_path):
    """下载选源与 ``play_candidates.build`` 的 order 一致；quality 仍命中档位。"""
    from pathlib import Path

    from console import play_candidates as pc

    video = _gear_video()
    video["play_addr"] = {"url_list": [_PLAY_ADDR_URL]}   # 无 data_size
    cands = pc.build(video)
    assert cands[0]["source"] == "play_addr" and cands[0]["size"] is None
    first_sized = next(c for c in cands if int(c["size"] or 0) > 0)
    assert first_sized["order"] == 1 and first_sized["gear"] == "low"

    apimod, client = _download_with_stubs(
        monkeypatch, tmp_path, {"aweme_id": AID1, "video": video})

    auto = apimod.download_media(apimod.DownloadIn(aweme_id=AID1,
                                                   kind="video"))
    picked = auto["files"][0]
    assert picked["url"] == first_sized["url"]
    assert picked["url"] == cands[first_sized["order"]]["url"]
    assert picked["kind"] == "low"
    assert picked["file"] == "%s.mp4" % AID1
    assert Path(picked["path"]).exists()
    assert client.urls == [first_sized["url"]]

    low = next(c for c in cands if c["gear"] == "low")
    mid = next(c for c in cands if c["gear"] == "mid")
    assert low["order"] < mid["order"]

    forced = apimod.download_media(apimod.DownloadIn(
        aweme_id=AID1, kind="video", quality="mid"))
    assert forced["files"][0]["url"] == mid["url"]
    assert forced["files"][0]["kind"] == "mid"
    assert client.urls[-1] == mid["url"]

    by_source = apimod.download_media(apimod.DownloadIn(
        aweme_id=AID1, kind="video", quality="play_addr"))
    assert by_source["files"][0]["url"] == _PLAY_ADDR_URL
    assert by_source["files"][0]["kind"] == "play_addr"# ===================================== P2-10 追加：AI 白名单 / 契约 / 去重 / 零自动触发
# 全部离线：模型调用一律走文件内伪 LLM（只计数、不联网），store/settings
# 用最小桩，前端只读源码做静态断言（不 build、不启服务）。

_AI_CREDENTIAL_CASES = (
    ("cookie", "Cookie: ttwid=stub-value"),
    ("sessionid", "sessionid=stub-value"),
    ("session_id", "session_id=stub-value"),
    ("ticket", "ticket=stub-value"),
    ("authorization", "Authorization: Bearer stub-value"),
    ("passport_csrf_token", "passport_csrf_token=stub-value"),
    ("msToken", "msToken=stub-value"),
    ("a_bogus", "a_bogus=stub-value"),
    ("X-Bogus", "X-Bogus=stub-value"),
)

_AI_DIGEST_KEYS = {
    "aweme_id", "desc", "statistics", "duration", "author",
    "has_images", "has_play_url", "fields"}


def test_ai_payload_whitelist_credentials_only_names():
    """9 类凭据各命中一次；返回值只有字段名，不回显任何值。"""
    from console import ai_payload as ap

    assert {name for name, _ in _AI_CREDENTIAL_CASES} == {
        "cookie", "sessionid", "session_id", "ticket", "authorization",
        "passport_csrf_token", "msToken", "a_bogus", "X-Bogus"}

    for name, text in _AI_CREDENTIAL_CASES:
        hit = ap.scan_credentials(text)
        assert hit == (name,), (name, hit)
        assert "stub-value" not in "".join(hit)
        assert "Bearer" not in "".join(hit)
        assert all(isinstance(item, str) for item in hit)

    mixed = ("cookie=SECRET_VALUE_1; sessionid=SECRET_VALUE_2; "
             "a_bogus=SECRET_VALUE_3")
    hit = ap.scan_credentials(mixed)
    assert hit == ("cookie", "sessionid", "a_bogus")
    assert "SECRET_VALUE" not in "".join(hit)
    assert ap.scan_credentials("") == ()
    assert ap.scan_credentials("今天的数据怎么样") == ()


def test_ai_payload_whitelist_digest_bounded_and_url_free():
    """摘要 ≤8 键、全部落在白名单内、序列化后无 URL 原文、desc ≤200。"""
    import json

    from console import ai_payload as ap

    slim = {
        "aweme_id": AID1,
        "desc": "标题 https://evil.example/x " + "正文" * 400,
        "statistics": {"play_count": 0, "digg_count": 7, "comment_count": 1,
                       "share_count": 2, "collect_count": 3},
        "statistics_meta": {"play_count": {"state": "zero",
                                           "source": "statistics.play_count"}},
        "duration": 12345,
        "author": {"nickname": "www.evil.example", "sec_uid": SEC_A},
        "has_images": False,
        "play_url": "https://cdn.example.invalid/play.mp4",
        "cover": {"url_list": ["https://cdn.example.invalid/c.jpg"]},
        "music": {"play_url": "https://cdn.example.invalid/a.mp3"},
        "image_items": [{"url_list": ["https://cdn.example.invalid/i.jpg"]}],
    }
    digest = ap.build_aweme_digest(slim)

    assert isinstance(digest, dict)
    assert len(digest) <= 8
    assert len(ap.DIGEST_WHITELIST) <= 8
    assert set(digest) == _AI_DIGEST_KEYS
    assert digest["fields"] == list(ap.DIGEST_WHITELIST)
    assert "fields" not in ap.DIGEST_WHITELIST

    assert digest["aweme_id"] == AID1
    assert digest["desc"].count("[链接]") == 1
    assert len(digest["desc"]) <= ap.DESC_LIMIT == 200
    assert digest["author"] == {"nickname": "[链接]"}
    assert digest["has_images"] is False
    assert digest["has_play_url"] is True
    assert set(digest["statistics"]) >= {"play_count", "digg_count"}

    blob = json.dumps(digest, ensure_ascii=False)
    assert "http" not in blob.lower()
    assert "www." not in blob.lower()
    assert "evil.example" not in blob
    assert SEC_A not in blob


def test_analyze_contract_additive():
    """``AnalyzeIn.aweme_id`` 可选默认 None；TASKS 仍 6 项；凭据 400 带 fields。"""
    import asyncio
    import json

    from fastapi import HTTPException

    from console import ai_analyze
    from console import api as apimod

    assert "aweme_id" in apimod.AnalyzeIn.model_fields
    assert apimod.AnalyzeIn().aweme_id is None
    assert apimod.AnalyzeIn(aweme_id=AID1).aweme_id == AID1
    assert {"task", "room_id", "account_id", "minutes", "output_format",
            "use_cache", "persist", "title"} <= set(apimod.AnalyzeIn.model_fields)

    assert len(ai_analyze.TASKS) == 9
    assert set(ai_analyze.TASKS) == {
        "full", "live", "cart", "profile", "video", "works", "users", "im", "alerts"
    }

    with pytest.raises(HTTPException) as cred:
        asyncio.run(apimod.ai_analyze_custom(
            {"prompt": "帮我看看 cookie=SECRET_VALUE 的账号"}))
    exc = cred.value
    assert exc.status_code == 400
    detail = exc.detail
    assert isinstance(detail, dict)
    assert detail.get("error")
    assert isinstance(detail["fields"], list)
    assert detail["fields"] == ["cookie"]
    assert "SECRET_VALUE" not in json.dumps(detail, ensure_ascii=False)

    with pytest.raises(HTTPException) as bad_id:
        asyncio.run(apimod.ai_analyze_custom(
            {"prompt": "只做数据统计", "aweme_id": "123"}))
    assert bad_id.value.status_code == 400


class _AiStoreStub:
    """AI 分析最小 store 桩：查询空集、无缓存、无落库副作用。"""

    def query(self, sql, args=()):
        return []

    def query_one(self, sql, args=()):
        return None

    def im_counts(self, account_id):
        return {"conversations": 0, "messages": 0}

    def table_counts(self):
        return {}

    def get_setting(self, key):
        return None

    async def set_setting(self, *a, **k):
        return None

    async def submit(self, *a, **k):
        return None

    async def flush(self):
        return None


class _AiSettingsStub:
    def __init__(self, values=None):
        self.values = dict(values or {})

    def get(self, key, default=None):
        return self.values.get(key, default)


class _FakeLLM:
    """伪 LLM：只记调用次数与消息，绝不联网。"""

    def __init__(self, delay=0.02):
        self.calls = []
        self.delay = delay

    async def chat(self, messages, **kwargs):
        self.calls.append((messages, kwargs))
        import asyncio

        await asyncio.sleep(self.delay)
        return {"content": "stub 分析结果", "model_name": "stub-model",
                "provider_name": "stub-provider"}


def test_ai_inflight_dedup():
    """同键并发只调一次模型；第二次返回「进行中」；完成后 ``_inflight`` 清空。"""
    import asyncio

    from console import ai_analyze

    llm = _FakeLLM()
    az = ai_analyze.AIAnalyzer(_AiStoreStub(), _AiSettingsStub(),
                               lambda: llm)
    prompt = "把弹幕里的价格投诉按商品分类列出来"

    async def _concurrent():
        kwargs = dict(prompt=prompt, scope="live", room_id="room-1",
                      minutes=60, persist=False)
        return await asyncio.gather(az.run_custom(**kwargs),
                                    az.run_custom(**kwargs))

    first, second = asyncio.run(_concurrent())

    assert len(llm.calls) == 1
    messages = llm.calls[0][0]
    assert messages[0]["role"] == "system"
    assert prompt in messages[1]["content"]

    assert first["task"] == "custom"
    assert first.get("in_flight") is not True
    assert first["text"] == "stub 分析结果"

    assert second["task"] == "custom"
    assert second["in_flight"] is True
    assert second["busy"] is True
    assert "进行中" in second["message"]
    assert "text" not in second

    assert az._inflight == set()

    again = asyncio.run(az.run_custom(prompt=prompt, scope="live",
                                      room_id="room-1", minutes=60,
                                      persist=False))
    assert len(llm.calls) == 2
    assert again.get("in_flight") is not True
    assert az._inflight == set()


def _js_blocks(src, callee):
    """按括号配对截出所有 ``callee(...)`` 调用块（纯文本解析，不执行）。"""
    blocks = []
    needle = callee + "("
    start = 0
    while True:
        idx = src.find(needle, start)
        if idx < 0:
            return blocks
        depth = 0
        for pos in range(idx + len(needle) - 1, len(src)):
            ch = src[pos]
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0:
                    blocks.append((idx, pos + 1, src[idx:pos + 1]))
                    start = pos + 1
                    break
        else:
            return blocks


def test_ai_no_auto_trigger():
    """``AiAnalyzeButton`` 的 ``useEffect`` 块内不得出现任何 ``api.post/api.get``。"""
    from pathlib import Path

    path = (Path(__file__).resolve().parents[1] / "web" / "src"
            / "components" / "AiAnalyzeButton.tsx")
    assert path.is_file(), "缺少组件源码: %s" % path
    src = path.read_text(encoding="utf-8").replace("\r\n", "\n")

    effects = _js_blocks(src, "useEffect")
    assert effects, "AiAnalyzeButton 未找到 useEffect 块"

    for start, end, block in effects:
        line = src[:start].count("\n") + 1
        assert "api.post" not in block, "useEffect(第 %d 行) 内出现 api.post" % line
        assert "api.get" not in block, "useEffect(第 %d 行) 内出现 api.get" % line
        assert "/api/ai/" not in block, "useEffect(第 %d 行) 内出现 ai 端点" % line

    for token in ("api.post", "api.get"):
        pos = src.find(token)
        seen = 0
        while pos >= 0:
            seen += 1
            for start, end, _block in effects:
                assert not (start <= pos < end), (
                    "%s 落在 useEffect 块内 (offset %d)" % (token, pos))
            pos = src.find(token, pos + 1)
        assert seen >= 1, "组件缺少点击后的 %s 调用" % token