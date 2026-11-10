"""纯函数: 把 ``aweme.video`` 归一成有序播放候选集。

播放与下载共用同一排序口径 (design §2.6):

    1. ``play_addr``         主直链
    2. ``play_addr_h264``    H.264 兼容档（浏览器原生支持优先）
    3. ``bit_rate[]``        每档取 ``play_addr``, 按体积升序
    4. ``download_addr``     兜底 (下载用途)

排序键 ``(source_rank, size is None, size or 0, url)``; ``order`` 从 0 连续,
``play_url`` 由调用方取 ``order == 0``。空串 / 非 ``http(s)`` 候选一律不入列。
本模块无网络、无端点、无 I/O; 图文态由调用方传入空 ``video`` (恒得 ``[]``)。
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

_SOURCE_RANK = {
    "play_addr": 0,
    "play_addr_h264": 1,
    "bit_rate": 2,
    "download_addr": 3,
}
_UNKNOWN_RANK = 99


def _is_http_url(value: Any) -> bool:
    return isinstance(value, str) and value.strip().lower().startswith(
        ("http://", "https://"))


def _urls(obj: Any) -> List[str]:
    """Return every HTTP(S) URL held by a URL dict / list / bare string."""
    if isinstance(obj, str):
        return [obj.strip()] if _is_http_url(obj) else []
    if isinstance(obj, dict):
        return _urls(obj.get("url_list"))
    if isinstance(obj, (list, tuple)):
        return [v.strip() for v in obj if _is_http_url(v)]
    return []


def _size(*objs: Any) -> Optional[int]:
    """First usable ``data_size`` among ``objs`` (dicts), else ``None``."""
    for obj in objs:
        if not isinstance(obj, dict):
            continue
        raw = obj.get("data_size")
        if isinstance(raw, bool):
            continue
        if isinstance(raw, (int, float)):
            return int(raw)
        if isinstance(raw, str) and raw.strip().isdigit():
            return int(raw.strip())
    return None


def _gear(obj: Any) -> Optional[str]:
    if not isinstance(obj, dict):
        return None
    for key in ("gear_name", "quality_type"):
        value = obj.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
        if isinstance(value, int) and not isinstance(value, bool):
            return str(value)
    return None


def build(video: Any, max_items: Optional[int] = None) -> List[Dict[str, Any]]:
    """Return ordered play candidates for a ``video`` dict.

    Each item is ``{"url", "source", "gear", "size", "order"}``; ``gear`` and
    ``size`` fall back to ``None``.  Image posts must pass ``{}`` (or any dict
    without play addresses) and always get ``[]``.
    """
    if not isinstance(video, dict):
        return []

    collected: List[Dict[str, Any]] = []

    play_addr = video.get("play_addr")
    for url in _urls(play_addr):
        collected.append({"source": "play_addr", "url": url,
                          "gear": None, "size": _size(play_addr)})

    bit_rates = video.get("bit_rate")
    if isinstance(bit_rates, list):
        for br in bit_rates:
            if not isinstance(br, dict):
                continue
            addr = br.get("play_addr")
            size = _size(addr, br)
            gear = _gear(br)
            for url in _urls(addr):
                collected.append({"source": "bit_rate", "url": url,
                                  "gear": gear, "size": size})

    h264 = video.get("play_addr_h264")
    for url in _urls(h264):
        collected.append({"source": "play_addr_h264", "url": url,
                          "gear": None, "size": _size(h264)})

    download = video.get("download_addr")
    for url in _urls(download):
        collected.append({"source": "download_addr", "url": url,
                          "gear": None, "size": _size(download)})

    seen: set[tuple[str, str]] = set()
    unique: List[Dict[str, Any]] = []
    for item in collected:
        key = (item["source"], item["url"])
        if key in seen:
            continue
        seen.add(key)
        unique.append(item)

    unique.sort(key=lambda item: (
        _SOURCE_RANK.get(item["source"], _UNKNOWN_RANK),
        item["size"] is None,
        item["size"] or 0,
        item["url"],
    ))
    if isinstance(max_items, int) and not isinstance(max_items, bool) \
            and max_items >= 0:
        unique = unique[:max_items]

    return [{"url": item["url"], "source": item["source"],
             "gear": item["gear"], "size": item["size"], "order": order}
            for order, item in enumerate(unique)]