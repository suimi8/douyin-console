# -*- coding: utf-8 -*-
"""抖音目标识别统一层（parse_compat P0-02 ~ P0-07）。

纯本地、零 I/O、零网络：除调用点显式注入的 ``expand`` 之外无任何副作用，
不抛裸异常（失败一律映射为结构化 ``reason_code``）。

``entry`` 由调用点显式传入（批量采集 ``user`` / 作品解析 ``aweme``），
裁决只在当前 ``entry`` 分支内生效，模块内**不**设置全局固定优先级。
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Callable, Literal, Optional, Tuple

__all__ = [
    "Candidate",
    "LinkMatch",
    "ResolveResult",
    "ENTRY_VALUES",
    "SOURCE_VALUES",
    "REASON_VALUES",
    "SHORT_HOSTS",
    "SHORT_URL_UNRESOLVED",
    "Entry",
    "Source",
    "Reason",
    "is_short_domain",
    "resolve_one",
    "resolve_many",
]

Entry = Literal["user", "aweme"]
Source = Literal["path", "query", "plain", "short_redirect"]
Reason = Literal["entry_semantics_user", "entry_semantics_aweme",
                 "only_candidate", "short_redirect", "unknown_input"]

ENTRY_VALUES = frozenset({"user", "aweme"})
SOURCE_VALUES = frozenset({"path", "query", "plain", "short_redirect"})
REASON_VALUES = frozenset({
    "entry_semantics_user",
    "entry_semantics_aweme",
    "only_candidate",
    "short_redirect",
    "unknown_input",
})

SHORT_HOSTS = frozenset({"v.douyin.com", "www.iesdouyin.com"})
SHORT_URL_UNRESOLVED = "short_url_unresolved"

_SEC_UID_PREFIX = "MS4wLjAB"
_SEC_UID_MIN = 40
_SEC_UID_MAX = 80
_INPUT_MAX = 500
_DETAIL_MAX = 40

_USER_PATH_RE = re.compile(r"/user/(MS4wLjAB[A-Za-z0-9_\-]{32,})")
_BARE_SEC_RE = re.compile(r"(?<![A-Za-z0-9_\-])(MS4wLjAB[A-Za-z0-9_\-]{32,})")
_AWEME_PATH_RE = re.compile(r"/(?:video|note|slides|article)/(\d{15,22})(?!\d)")
_MODAL_RE = re.compile(r"[?&](?P<k>modal_id|aweme_id)=(?P<v>\d{15,22})(?!\d)")
_VID_RE = re.compile(r"[?&]vid=(\d{15,22})(?!\d)")
_PLAIN_RE = re.compile(r"^\d{15,22}$")

_URL_RE = re.compile(r"https?://[^\s,，;；'\"“”‘’（）()【】\[\]<>]+", re.IGNORECASE)
_SCHEMELESS_SHORT_RE = re.compile(
    r"(?:^|[\s,，;；:：])"
    r"((?:v\.douyin\.com|www\.iesdouyin\.com)/[^\s,，;；'\"“”‘’（）()【】\[\]<>]*)",
    re.IGNORECASE,
)
_HOST_RE = re.compile(r"^(?:[a-zA-Z][a-zA-Z0-9+.\-]*://)?([^/?#]+)")
_SEP_RE = re.compile(r"[\s,，;；]+")
_PUNCT_ONLY_RE = re.compile(r"^[\W_]+$")
_TAIL_TRIM_RE = re.compile(r"[。．.,，;；:：!！?？、~～…·\"'“”‘’)\]}】》>]+$")

_AWEME_RANK = {
    ("path", "aweme_id"): 0,
    ("query", "modal_id"): 1,
    ("query", "aweme_id"): 1,
    ("query", "vid"): 2,
    ("plain", "aweme_id"): 3,
}

@dataclass(frozen=True)
class Candidate:
    kind: Literal["user", "aweme"]
    value: str
    source: Source
    field: str


@dataclass(frozen=True)
class LinkMatch:
    input: str
    entry: Entry
    kind: Literal["user", "aweme", "short_url", "unknown"]
    sec_uid: Optional[str]
    aweme_id: Optional[str]
    matched: Tuple[Candidate, ...]
    chosen: Optional[Candidate]
    alt: Optional[Candidate]
    reason: Reason
    reason_code: Optional[str] = None
    detail: str = ""


@dataclass(frozen=True)
class ResolveResult:
    results: Tuple[LinkMatch, ...]
    ignored_lines: int
    dedup_count: int


def _host_of(url: str) -> str:
    m = _HOST_RE.match(str(url or "").strip())
    if not m:
        return ""
    host = m.group(1).rsplit("@", 1)[-1]
    if host.startswith("["):
        host = host.split("]", 1)[0].strip("[]")
    else:
        host = host.split(":", 1)[0]
    return host.strip().lower()


def is_short_domain(url: str) -> bool:
    """仅 ``v.douyin.com`` / ``www.iesdouyin.com`` 允许展开。"""
    return _host_of(url) in SHORT_HOSTS


def _valid_sec_uid(value: str) -> bool:
    return (value.startswith(_SEC_UID_PREFIX)
            and _SEC_UID_MIN <= len(value) <= _SEC_UID_MAX)


def _strip_tail(text: str) -> str:
    return _TAIL_TRIM_RE.sub("", str(text or "").strip()).strip()


def _scan_loose(part: str, override: Optional[Source] = None) -> list:
    """单段文本一次遍历产出全部候选（不裁决、不联网）。"""
    out = []
    m = _USER_PATH_RE.search(part)
    if m and _valid_sec_uid(m.group(1)):
        out.append(Candidate("user", m.group(1), override or "path", "sec_uid"))
    m = _AWEME_PATH_RE.search(part)
    if m:
        out.append(Candidate("aweme", m.group(1), override or "path", "aweme_id"))
    for m in _MODAL_RE.finditer(part):
        out.append(Candidate("aweme", m.group("v"), override or "query",
                             m.group("k")))
    for m in _VID_RE.finditer(part):
        out.append(Candidate("aweme", m.group(1), override or "query", "vid"))
    return out


def _dedup_candidates(items: list) -> Tuple[Candidate, ...]:
    seen = set()
    out = []
    for c in items:
        key = (c.kind, c.value)
        if key in seen:
            continue
        seen.add(key)
        out.append(c)
    return tuple(out)


def _best_aweme(awemes: list) -> Candidate:
    return sorted(awemes,
                  key=lambda c: _AWEME_RANK.get((c.source, c.field), 4))[0]


def _decide(entry: Entry, matched: Tuple[Candidate, ...]):
    users = [c for c in matched if c.kind == "user"]
    awemes = [c for c in matched if c.kind == "aweme"]
    chosen: Optional[Candidate] = None
    reason: Reason = "unknown_input"
    if entry == "user" and users:
        chosen, reason = users[0], "entry_semantics_user"
    elif entry == "aweme" and awemes:
        chosen, reason = _best_aweme(awemes), "entry_semantics_aweme"
    elif users:
        chosen, reason = users[0], "only_candidate"
    elif awemes:
        chosen, reason = _best_aweme(awemes), "only_candidate"
    if chosen is not None and chosen.source == "short_redirect":
        reason = "short_redirect"
    if chosen is None:
        return None, None, reason
    if chosen.kind == "user":
        alt = awemes[0] if awemes else None
    else:
        alt = users[0] if users else None
    return chosen, alt, reason


def _empty_match(snippet: str, entry: Entry) -> LinkMatch:
    return LinkMatch(input=snippet[:_INPUT_MAX], entry=entry, kind="unknown",
                     sec_uid=None, aweme_id=None, matched=(), chosen=None,
                     alt=None, reason="unknown_input")


def _mask_spans(text: str, spans: list) -> str:
    if not spans:
        return text
    buf = list(text)
    for start, end in spans:
        for i in range(start, end):
            buf[i] = " "
    return "".join(buf)


def resolve_one(text: str, entry: Entry,
                expand: Optional[Callable[[str], Tuple[str, str]]] = None) -> LinkMatch:
    """识别单个片段；纯函数，仅在命中短链域且注入 ``expand`` 时外呼一次。"""
    if entry not in ENTRY_VALUES:
        raise ValueError("entry 必须是 'user' 或 'aweme'，收到: %r" % (entry,))
    raw = text if isinstance(text, str) else ("" if text is None else str(text))
    snippet = raw.strip()[:_INPUT_MAX]
    if not snippet or _PUNCT_ONLY_RE.match(snippet):
        return _empty_match(snippet, entry)

    candidates: list = []
    spans: list = []
    short_urls: list = []

    for m in _URL_RE.finditer(snippet):
        spans.append(m.span())
        url = _strip_tail(m.group(0))
        if is_short_domain(url):
            short_urls.append(url)
        else:
            candidates.extend(_scan_loose(url))

    for m in _SCHEMELESS_SHORT_RE.finditer(_mask_spans(snippet, spans)):
        url = _strip_tail(m.group(1))
        spans.append((m.start(1), m.end(1)))
        short_urls.append(url)

    leftover = _strip_tail(_mask_spans(snippet, spans))
    if leftover and _PLAIN_RE.match(leftover):
        candidates.append(Candidate("aweme", leftover, "plain", "aweme_id"))
    if leftover:
        m = _BARE_SEC_RE.search(leftover)
        if m and _valid_sec_uid(m.group(1)):
            candidates.append(Candidate("user", m.group(1), "plain", "sec_uid"))

    unresolved: list = []
    for url in short_urls:
        if expand is None:
            continue
        try:
            final, _html = expand(url)
        except Exception:                                  # noqa: BLE001
            final = ""
        final = (final or "").strip()
        got = _scan_loose(final, override="short_redirect") if final else []
        if got:
            candidates.extend(got)
        else:
            unresolved.append(url)

    matched = _dedup_candidates(candidates)
    chosen, alt, reason = _decide(entry, matched)
    sec_uid = next((c.value for c in matched if c.kind == "user"), None)
    aweme_id = next((c.value for c in matched if c.kind == "aweme"), None)

    if chosen is not None:
        kind = chosen.kind
    elif short_urls:
        kind = "short_url"
    else:
        kind = "unknown"

    reason_code = None
    detail = ""
    if chosen is None and unresolved:
        reason = "unknown_input"
        reason_code = SHORT_URL_UNRESOLVED
        detail = unresolved[0][:_DETAIL_MAX]
        kind = "short_url"
    elif chosen is None and short_urls:
        reason = "short_redirect"
        kind = "short_url"

    return LinkMatch(input=snippet, entry=entry, kind=kind, sec_uid=sec_uid,
                     aweme_id=aweme_id, matched=matched, chosen=chosen, alt=alt,
                     reason=reason, reason_code=reason_code, detail=detail)


def _standalone_target(piece: str) -> bool:
    """URL 之外仍可独立识别的片段：纯 aweme_id 或裸 sec_uid。"""
    value = _strip_tail(piece)
    if not value:
        return False
    if _PLAIN_RE.match(value):
        return True
    return _valid_sec_uid(value) and bool(_BARE_SEC_RE.fullmatch(value))


def _split_line(line: str) -> list:
    """行内切分：URL 优先（分享文案前缀丢弃），无 URL 时按分隔符切。"""
    text = line.strip()
    if not text:
        return [""]
    spans: list = []
    found = []
    for m in _URL_RE.finditer(text):
        spans.append(m.span())
        found.append(m.group(0))
    if not found:
        for m in _SCHEMELESS_SHORT_RE.finditer(text):
            spans.append(m.span(1))
            found.append(_strip_tail(m.group(1)))
    if found:
        extra = [p for p in _SEP_RE.split(_mask_spans(text, spans))
                 if _standalone_target(p)]
        return found + extra
    if _PUNCT_ONLY_RE.match(text):
        return [""]
    pieces = [p for p in _SEP_RE.split(text)
              if p and not _PUNCT_ONLY_RE.match(p)]
    return pieces or [""]


def _dedup_key(match: LinkMatch):
    if match.chosen is not None:
        return match.chosen.kind, match.chosen.value
    if match.sec_uid:
        return "user", match.sec_uid
    if match.aweme_id:
        return "aweme", match.aweme_id
    return None


def resolve_many(raw: str, entry: Entry,
                 expand: Optional[Callable[[str], Tuple[str, str]]] = None) -> ResolveResult:
    """混合粘贴切分 + 归一去重；空行/纯标点计入 ``ignored_lines`` 且 0 请求。"""
    if entry not in ENTRY_VALUES:
        raise ValueError("entry 必须是 'user' 或 'aweme'，收到: %r" % (entry,))
    text = raw if isinstance(raw, str) else ("" if raw is None else str(raw))
    results: list = []
    ignored_lines = 0
    dedup_count = 0
    seen = set()
    for line in text.splitlines():
        for piece in _split_line(line):
            if not piece or _PUNCT_ONLY_RE.match(piece):
                ignored_lines += 1
                continue
            match = resolve_one(piece, entry, expand=expand)
            key = _dedup_key(match)
            if key is None:
                key = ("raw", _strip_tail(piece).lower())
            if key in seen:
                dedup_count += 1
                continue
            seen.add(key)
            results.append(match)
    return ResolveResult(results=tuple(results), ignored_lines=ignored_lines,
                         dedup_count=dedup_count)