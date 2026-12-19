# -*- coding: utf-8 -*-
"""Aweme ID extraction, text cleaners, metadata parsing, and region matching."""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

from ._runtime import host_module
from .presets import _CITY_TO_PROVINCE

_AWEME_PATH_RE = re.compile(r"/(?:video|note|slides)/(\d{15,22})(?!\d)")


_AWEME_QUERY_RE = re.compile(r"[?&](?:modal_id|aweme_id|vid)=(\d{15,22})(?!\d)")


_AWEME_PLAIN_RE = re.compile(r"(?<!\d)(\d{17,22})(?!\d)")


_AWEME_STANDALONE_RE = re.compile(r"^\d{15,22}$")


_URL_TOKEN_RE = re.compile(r"https?://[^\s,，;；'\"“”‘’（）()【】\[\]<>]+", re.IGNORECASE)


_SCHEMELESS_SHORT_RE = re.compile(
    r"((?:v\.douyin\.com|www\.iesdouyin\.com)/[^\s,，;；'\"“”‘’（）()【】\[\]<>]*)",
    re.IGNORECASE,
)


def _call_resolve_short_url(url: str) -> Tuple[str, str]:
    """调用短链展开函数，兼容对本模块或 protocol 模块的 monkeypatch。"""
    host = host_module()
    rsu = getattr(host, "resolve_short_url", None) if host is not None else None
    orig_rsu = getattr(host, "_ORIG_RESOLVE_SHORT_URL", None) if host is not None else None
    v5 = getattr(host, "_v5_client", None) if host is not None else None
    try:
        if rsu is not orig_rsu and callable(rsu):
            res = rsu(url)
        elif v5 is not None and callable(getattr(v5, "resolve_short_url", None)):
            res = v5.resolve_short_url(url)
        elif callable(rsu):
            res = rsu(url)
        else:
            return "", ""
        if isinstance(res, tuple) and len(res) >= 2:
            return str(res[0] or ""), str(res[1] or "")
        if isinstance(res, str):
            return res, ""
    except Exception:
        return "", ""
    return "", ""


def extract_aweme_ids(raw_inputs: Any) -> List[str]:
    """从混合输入（19 位作品 ID、douyin.com/video/<id>、v.douyin.com 短链或分享文案）中提取去重 aweme_id。"""
    if raw_inputs is None:
        return []
    if isinstance(raw_inputs, (list, tuple, set)):
        chunks = [str(x or "") for x in raw_inputs]
    else:
        chunks = re.split(r"[\r\n,;，；]+", str(raw_inputs))

    found: List[str] = []
    seen: set = set()

    def _add(aid: str) -> None:
        val = str(aid or "").strip()
        if val and val not in seen:
            seen.add(val)
            found.append(val)

    def _scan_text(txt: str) -> bool:
        hit = False
        for m in _AWEME_PATH_RE.finditer(txt):
            _add(m.group(1))
            hit = True
        for m in _AWEME_QUERY_RE.finditer(txt):
            _add(m.group(1))
            hit = True
        if not hit:
            stripped = txt.strip()
            if _AWEME_STANDALONE_RE.match(stripped):
                _add(stripped)
                hit = True
            else:
                for m in _AWEME_PLAIN_RE.finditer(txt):
                    _add(m.group(1))
                    hit = True
        return hit

    for raw in chunks:
        piece = raw.strip()
        if not piece:
            continue
        short_urls: List[str] = []
        for m in _URL_TOKEN_RE.finditer(piece):
            u = m.group(0).rstrip("。．.,，;；:：!！?？、~～\"'“”‘’)]}】》>")
            if "v.douyin.com" in u.lower() or "iesdouyin.com" in u.lower():
                short_urls.append(u)
            else:
                _scan_text(u)
        if not short_urls and "v.douyin.com" in piece.lower():
            for m in _SCHEMELESS_SHORT_RE.finditer(piece):
                u = m.group(1).rstrip("。．.,，;；:：!！?？、~～\"'“”‘’)]}】》>")
                if not u.lower().startswith("http"):
                    u = "https://" + u
                short_urls.append(u)
        for su in short_urls:
            final_url, html = _call_resolve_short_url(su)
            if final_url:
                _scan_text(final_url)
            if html and not _scan_text(final_url):
                _scan_text(html[:50000])
        _scan_text(piece)

    return found


def _clean_str_list(raw: Any) -> List[str]:
    if raw is None:
        return []
    if isinstance(raw, str):
        items = re.split(r"[\r\n,，;；]+", raw)
    elif isinstance(raw, (list, tuple, set)):
        items = [str(x or "") for x in raw]
    else:
        return []
    out: List[str] = []
    seen: set = set()
    for it in items:
        s = it.strip()
        if s and s not in seen:
            seen.add(s)
            out.append(s)
    return out


def _clean_script_templates(raw: Any) -> List[str]:
    """清理主题话术模板列表（按行拆分，不按逗号拆分，保留自然标点并去重）。"""
    if raw is None:
        return []
    if isinstance(raw, str):
        items = re.split(r"[\r\n]+", raw)
    elif isinstance(raw, (list, tuple, set)):
        items = [str(x or "") for x in raw]
    else:
        return []
    out: List[str] = []
    seen: set = set()
    for it in items:
        s = re.sub(r"[\x00-\x1f\x7f\u200b-\u200f\u202a-\u202e\u2060\ufeff]+", " ", it)
        s = re.sub(r"\s+", " ", s).strip()[:300]
        if s and s not in seen:
            seen.add(s)
            out.append(s)
            if len(out) >= 50:
                break
    return out


def _safe_int(val: Any, default: int = 0) -> int:
    if val is None or val == "":
        return default
    try:
        return int(float(val))
    except (TypeError, ValueError):
        return default


def _safe_ts(val: Any) -> Optional[float]:
    if val is None or val == "":
        return None
    try:
        f = float(val)
        if f <= 0:
            return None
        return int(f) if f.is_integer() else f
    except (TypeError, ValueError):
        return None


def _extract_aweme_meta(
    a: Dict[str, Any],
    source_type: str = "video_search",
) -> Optional[Dict[str, Any]]:
    if not isinstance(a, dict):
        return None
    aweme_id = str(a.get("aweme_id") or "").strip()
    if not aweme_id:
        return None
    author = a.get("author") if isinstance(a.get("author"), dict) else {}
    author_name = str(author.get("nickname") or "").strip()
    author_uid = str(author.get("uid") or "").strip()
    author_sec_uid = str(author.get("sec_uid") or "").strip()

    cover = ""
    video_obj = a.get("video") if isinstance(a.get("video"), dict) else {}
    for ckey in ("cover", "origin_cover", "dynamic_cover"):
        cobj = video_obj.get(ckey)
        if isinstance(cobj, dict):
            for u in (cobj.get("url_list") or ()):
                us = str(u or "").strip()
                if us:
                    cover = us
                    break
        if cover:
            break
    if not cover:
        raw_cov = a.get("cover")
        if isinstance(raw_cov, str):
            cover = raw_cov.strip()
        elif isinstance(raw_cov, dict):
            for u in (raw_cov.get("url_list") or ()):
                us = str(u or "").strip()
                if us:
                    cover = us
                    break

    stats = a.get("statistics") or a.get("stats") or {}
    if not isinstance(stats, dict):
        stats = {}
    return {
        "aweme_id": aweme_id,
        "desc": str(a.get("desc") or "").strip(),
        "author_name": author_name,
        "author_uid": author_uid,
        "author_sec_uid": author_sec_uid,
        "cover": cover,
        "create_time": _safe_ts(a.get("create_time")),
        "comment_count": max(0, _safe_int(stats.get("comment_count"), 0)),
        "digg_count": max(0, _safe_int(stats.get("digg_count"), 0)),
        "share_count": max(0, _safe_int(stats.get("share_count"), 0)),
        "collect_count": max(0, _safe_int(stats.get("collect_count"), 0)),
        "video_url": f"https://www.douyin.com/video/{aweme_id}",
        "author_url": f"https://www.douyin.com/user/{author_sec_uid}" if author_sec_uid else "",
        "source_type": source_type,
    }


def _norm_region_token(raw: str) -> str:
    s = str(raw or "").strip()
    for prefix in ("IP属地：", "IP属地:", "ip属地：", "ip属地:", "属地：", "属地:"):
        if s.startswith(prefix):
            s = s[len(prefix):].strip()
    for suffix in ("特别行政区", "维吾尔自治区", "回族自治区", "壮族自治区", "自治区", "省", "市"):
        if len(s) > len(suffix) and s.endswith(suffix):
            s = s[:-len(suffix)]
            break
    return s.strip()


def _matches_ip_filter(ip_label: str, ip_filter: str) -> bool:
    """按城市/省份归属地匹配评论者 ip_label（支持如“成都”匹配“四川”或“成都”）。"""
    flt = str(ip_filter or "").strip()
    if not flt:
        return True
    label_norm = _norm_region_token(ip_label)
    if not label_norm:
        return False
    label_low = label_norm.lower()
    label_prov = _CITY_TO_PROVINCE.get(label_norm, "")

    tokens = [t for t in re.split(r"[,，/、;；\s]+", flt) if t.strip()]
    if not tokens:
        return True
    for raw_tok in tokens:
        tok = _norm_region_token(raw_tok)
        if not tok:
            continue
        tok_low = tok.lower()
        if tok_low in label_low:
            return True
        mapped_prov = _CITY_TO_PROVINCE.get(tok, "")
        if mapped_prov and mapped_prov.lower() in label_low:
            return True
        if label_prov and label_prov.lower() == tok_low:
            return True
    return False


def _escape_like(val: str) -> str:
    return (
        str(val or "")
        .replace("\\", "\\\\")
        .replace("%", "\\%")
        .replace("_", "\\_")
    )
