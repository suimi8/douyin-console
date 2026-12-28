"""Pure helpers for normalising Douyin image-text posts.

The old ``/api/image_text/detail`` endpoint returned ``DouyinClient.pick_images()``
verbatim.  That helper returns tuples::

    [(index, kind, width, height, ext, url), ...]

The web UI, however, expected ``images: string[]``.  React therefore stringified
each tuple, producing URLs such as
``1original10801441.jpeghttps://p3-pc-sign.douyinpic.com/...``.  Everything in
this module is deliberately transport-free and normalises such data to plain URL
strings (plus optional metadata).

There is a second trap for ``aweme_type == 68`` image posts: Douyin stores the
background-music MP3 in ``video.play_addr``; it is *not* a video stream.  The
slim response must leave ``play_url`` empty for image posts while still exposing
that MP3 as the background-music URL.
"""
from __future__ import annotations

import json
import math
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlsplit

from . import play_candidates as play_candidates_mod
from . import stat_meta

ImageItem = Dict[str, Any]

_IMAGE_EXTS = (".jpeg", ".jpg", ".png", ".webp", ".heic", ".heif",
               ".gif", ".avif", ".bmp")
_EXT_RANK = {
    ".jpg": 0, ".jpeg": 0, ".png": 0, ".gif": 0,
    ".heic": 1, ".heif": 1,
    ".webp": 2, ".avif": 2, ".bmp": 2,
}


def _is_http_url(value: Any) -> bool:
    return isinstance(value, str) and value.strip().lower().startswith(
        ("http://", "https://"))


def first_url(obj: Any) -> str:
    """Return the first HTTP(S) URL from a URL dict, a list, or a string.

    This mirrors ``console/api.py::_first_url`` and additionally accepts a bare
    string so callers can use it for both ``{"url_list": [...]}`` values and
    already-flattened URLs.
    """
    if isinstance(obj, str):
        value = obj.strip()
        return value if _is_http_url(value) else ""
    if isinstance(obj, dict):
        return first_url(obj.get("url_list"))
    if isinstance(obj, (list, tuple)):
        for value in obj:
            if _is_http_url(value):
                return value.strip()
    return ""


def has_image_post(aweme: Any) -> bool:
    """Whether ``aweme`` is an image-text post.

    A post is considered image-text when its type is ``68`` or any of the image
    collections contain data.  ``image_infos`` / ``original_images`` are checked
    as fallbacks because some API shapes omit ``images``.
    """
    if not isinstance(aweme, dict):
        return False
    return stat_meta.has_images_of(aweme)


def _dict_items(value: Any) -> List[Dict[str, Any]]:
    if isinstance(value, dict):
        return [value]
    if isinstance(value, (list, tuple)):
        return [item for item in value if isinstance(item, dict)]
    return []


def _image_ext(url: str) -> str:
    """Best-effort extension from the URL path, without fetching the image."""
    try:
        path = urlsplit(url).path.lower()
    except ValueError:
        path = url.lower()
    for ext in _IMAGE_EXTS:
        if path.endswith(ext):
            return ext
    # CDN URLs occasionally keep the format only in a query parameter.
    lower = url.lower()
    for ext in (".jpeg", ".jpg", ".png", ".webp", ".heic", ".heif"):
        marker = ext[1:]
        if marker in lower:
            return ext
    return ".jpg"


def _dimension(value: Any) -> int:
    if isinstance(value, bool):
        return 0
    if isinstance(value, int):
        return value if value >= 0 else 0
    if isinstance(value, float):
        return int(value) if math.isfinite(value) and value >= 0 else 0
    if isinstance(value, str):
        text = value.strip()
        if text.isdigit():
            return int(text)
    return 0


def _best_candidate(im: Dict[str, Any]) -> Tuple[str, int, str, str, str] | None:
    """Pick the best URL and return (url, width, height, ext, kind).

    Candidate priority:
      1. original JPEG/PNG (and other bitmap formats)
      2. original WebP (still preferable to a compressed JPEG)
      3. compressed JPEG/PNG
      4. compressed WebP
    """
    width = _dimension(im.get("width"))
    height = _dimension(im.get("height"))
    candidates: List[Tuple[int, int, int, str, int, int, str, str]] = []
    seen: set[str] = set()
    order = 0

    for kind, key in (("original", "download_url_list"),
                      ("compressed", "url_list")):
        values = im.get(key)
        if isinstance(values, str):
            values = [values]
        if not isinstance(values, (list, tuple)):
            values = []
        for value in values:
            if not _is_http_url(value):
                continue
            url = value.strip()
            if url in seen:
                continue
            seen.add(url)
            ext = _image_ext(url)
            candidates.append((
                0 if kind == "original" else 1,
                _EXT_RANK.get(ext, 3),
                order,
                kind,
                width,
                height,
                ext,
                url,
            ))
            order += 1

    # ``uri`` is usually an opaque resource id, but accept it when a shape
    # happens to contain an absolute HTTP(S) URI.
    uri = im.get("uri")
    if _is_http_url(uri):
        url = uri.strip()
        if url not in seen:
            ext = _image_ext(url)
            candidates.append((0, _EXT_RANK.get(ext, 3), order,
                               "original", width, height, ext, url))

    if not candidates:
        return None
    best = min(candidates, key=lambda x: (x[0], x[1], x[2]))
    return best[7], best[4], best[5], best[6], best[3]


def pick_image_items(aweme: Any) -> List[ImageItem]:
    """Return deduplicated image metadata for an image-text post.

    The normal shape is ``aweme["images"]``.  Some responses only expose
    ``image_infos`` or ``original_images``; those are used as a fallback.
    Non-dict entries and non-HTTP URLs are ignored.  Indices are one-based, as
    returned by the legacy ``DouyinClient.pick_images`` tuple API.
    """
    if not isinstance(aweme, dict):
        return []

    source = _dict_items(aweme.get("images"))
    if not source:
        source = _dict_items(aweme.get("image_infos"))
    if not source:
        source = _dict_items(aweme.get("original_images"))

    out: List[ImageItem] = []
    used_urls: set[str] = set()
    used_indices: set[int] = set()
    for index, im in enumerate(source, 1):
        if index in used_indices:
            continue
        best = _best_candidate(im)
        if best is None:
            continue
        url, width, height, ext, kind = best
        if url in used_urls:
            continue
        used_indices.add(index)
        used_urls.add(url)
        out.append({
            "index": index,
            "url": url,
            "width": width,
            "height": height,
            "ext": ext,
            "kind": kind,
        })
    return out


def image_urls_from_pick(picked: Any) -> List[str]:
    """Compatibility shim for legacy ``pick_images`` tuples and new dict items.

    ``picked`` may be ``[(index, kind, width, height, ext, url), ...]`` or
    ``[{"url": ...}, ...]``.  Only valid HTTP(S) URL strings survive and order is
    preserved while duplicates are removed.
    """
    if not isinstance(picked, (list, tuple)):
        return []
    out: List[str] = []
    seen: set[str] = set()
    for item in picked:
        url = ""
        if isinstance(item, dict):
            value = item.get("url")
            if _is_http_url(value):
                url = value.strip()
        elif isinstance(item, (list, tuple)) and len(item) >= 6:
            value = item[5]
            if _is_http_url(value):
                url = value.strip()
        if url and url not in seen:
            seen.add(url)
            out.append(url)
    return out


def normalize_images(aweme: Any) -> List[str]:
    """Return a clean, deduplicated ``string[]`` of image URLs."""
    if not isinstance(aweme, dict):
        return []
    picked = pick_image_items(aweme)
    urls = image_urls_from_pick(picked)
    if urls:
        return urls

    # Defensive fallback for unusual image dicts that carry no comparable
    # candidate metadata.  Keep one usable URL per image, preserving order.
    out: List[str] = []
    seen: set[str] = set()
    for im in _dict_items(aweme.get("images")):
        url = (first_url(im.get("download_url_list"))
               or first_url(im.get("url_list"))
               or first_url(im.get("uri")))
        if url and url not in seen:
            seen.add(url)
            out.append(url)
    return out


def slim_aweme(aw: Any) -> Dict[str, Any]:
    """Trim an aweme for the UI, with clean image URLs and no fake video URL.

    This is a drop-in replacement for ``console/api.py::_slim_aweme``.  For
    image posts ``play_url`` is always empty because ``video.play_addr`` holds
    the background music, not a playable video.  That music URL is exposed via
    ``music.play_url`` instead.
    """
    if not isinstance(aw, dict):
        return {"raw_type": type(aw).__name__}
    a = aw.get("aweme_detail") or aw.get("aweme") or aw
    if not isinstance(a, dict):
        return {"keys": list(aw.keys())[:20]}

    au = a.get("author") if isinstance(a.get("author"), dict) else {}
    st = a.get("statistics") if isinstance(a.get("statistics"), dict) else {}
    vid = a.get("video") if isinstance(a.get("video"), dict) else {}
    has_images = has_image_post(a)
    images = normalize_images(a)
    image_items = pick_image_items(a)

    play = ""
    play_candidates: List[Dict[str, Any]] = []
    if not has_images:
        # 候选集口径统一在 play_candidates.build (design §2.6); play_url 恒取 order 0。
        play_candidates = play_candidates_mod.build(vid)
        play = play_candidates[0]["url"] if play_candidates else ""

    music: Dict[str, Any] = {}
    mu = a.get("music")
    if isinstance(mu, dict):
        music = {
            "title": mu.get("title"),
            "author": mu.get("author"),
            "duration": mu.get("duration"),
            "play_url": first_url(mu.get("play_url")),
        }
    if has_images and not music.get("play_url"):
        # For aweme_type=68 this MP3 is the background music, not a video.
        fallback_music = first_url(vid.get("play_addr"))
        if fallback_music:
            if not music:
                music = {"title": None, "author": None,
                         "duration": None, "play_url": ""}
            music["play_url"] = fallback_music

    cover = (first_url(vid.get("cover"))
             or first_url(vid.get("origin_cover"))
             or first_url(vid.get("dynamic_cover")))
    if has_images and not cover:
        cover = images[0] if images else ""

    return {
        "aweme_id": a.get("aweme_id"),
        "desc": a.get("desc"),
        "type": a.get("aweme_type"),
        "create_time": a.get("create_time"),
        "author": {"uid": au.get("uid"), "nickname": au.get("nickname"),
                   "sec_uid": au.get("sec_uid"),
                   "avatar": first_url(au.get("avatar_thumb")
                                       or au.get("avatar_larger"))},
        "statistics": {k: st.get(k) for k in
                       ("digg_count", "comment_count", "share_count",
                        "collect_count", "play_count")},
        "statistics_meta": stat_meta.decide(st, has_images),
        "has_images": has_images,
        "play_url": play,
        "play_candidates": play_candidates,
        "cover": cover,
        "duration": vid.get("duration"),
        "images": images,
        "image_items": image_items,
        "music": music,
        # Keep the field-name list for diagnostics (the UI should not use it).
        "video_keys": sorted(vid.keys())[:20],
    }


ARTICLE_MAX_CHARS = 300_000


def article_of(aweme: Any) -> Optional[Dict[str, Any]]:
    """长文作品（``aweme_type`` 163）的标题与正文；不是长文时返回 ``None``。

    Web 详情接口把正文放在 ``article_info.article_content``，实测（2026-12-25）它是一段
    JSON 字符串 ``{"long_article_abstract": 摘要, "markdown": 正文}``；别的版本可能直接给
    纯文本，两种都当作 markdown 正文。只保留渲染需要的字段，正文超长时截断并标记。
    """
    if not isinstance(aweme, dict):
        return None
    a = aweme.get("aweme_detail") or aweme.get("aweme") or aweme
    info = a.get("article_info") if isinstance(a, dict) else None
    if not isinstance(info, dict):
        return None
    abstract = ""
    body = ""
    raw = info.get("article_content")
    if isinstance(raw, str):
        text = raw.strip()
        if text[:1] in "{[":
            try:
                parsed = json.loads(text)
            except ValueError:
                parsed = None
            if isinstance(parsed, dict):
                abstract = str(parsed.get("long_article_abstract") or "")
                body = str(parsed.get("markdown") or parsed.get("content") or "")
            else:
                body = text
        else:
            body = text
    elif isinstance(raw, dict):
        body = str(raw.get("markdown") or raw.get("content") or "")
    title = str(info.get("article_title") or "").strip()
    if not title and not body:
        return None
    return {
        "article_id": str(info.get("article_id") or a.get("aweme_id") or ""),
        "title": title[:300],
        "abstract": abstract[:2000],
        "markdown": body[:ARTICLE_MAX_CHARS],
        "truncated": len(body) > ARTICLE_MAX_CHARS,
        "read_time": info.get("read_time"),
    }
