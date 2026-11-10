# -*- coding: utf-8 -*-
"""抖音 IM 内嵌表情 (``[名字]`` 方括号标记) 的名字→图片 URL 映射装载/缓存。

数据来源 (实测, 2026-10-21, 见 _work/im_emoji_map.json 顶部 source 字段):
    GET /aweme/v1/web/emoji/list?device_platform=webapp&...&need_all=true
    (浏览器端已实测的官方端点; 抓包响应为 base64 JSON)
    服务端下发 ``emoji_list``: 371 项
    ``{display_name:"[捂脸]", origin_uri:"wulian.png", hide:0,
       emoji_url:{uri:"tos-cn-i-tsj2vxp0zn/..", url_list:[带签 CDN 链接]}}``
    抓包样本已解码为 JSON 资产, 每个链接均在本机下载验证并记录 md5。

装载策略:
    · 候选文件 (按序): ``console/data/im_emoji_map.json`` → ``_work/im_emoji_map.json``
    · 仅缓存 mtime, 文件更新后下次调用自动热加载 (不用重启进程);
    · 从不构造/猜测 URL —— 映射表里没有的名字一律不进 inline_emoji,
      由调用方 (parse_message/UI) 把该标记按字面文本渲染。
"""
from __future__ import annotations

import json
import os
import re
from typing import Any, Dict, List, Optional

_HERE = os.path.dirname(os.path.abspath(__file__))
_CANDIDATES = (
    os.path.join(_HERE, "data", "im_emoji_map.json"),
    os.path.abspath(os.path.join(_HERE, os.pardir, "_work", "im_emoji_map.json")),
)

# pc 客户端实测的消息正文里, 表情标记最长的是 6 个汉字 ([绝望的凝视]); 留 30 上限。
_MARK_RE = re.compile(r"\[([^\[\]\n\r]{1,30})\]")

_cache: Dict[str, Any] = {"mtime": None, "path": None, "names": {}}


def _load_mapping() -> Dict[str, Dict[str, Any]]:
    """返回 ``{名字(含方括号): {url_list:[...], origin_uri, hide}}``。

    文件不存在/损坏返回空 dict —— 调用方会诚实地按字面渲染 ([名] 不替换)。
    """
    for path in _CANDIDATES:
        try:
            mtime = os.path.getmtime(path)
        except OSError:
            continue
        if _cache["mtime"] == mtime and _cache["path"] == path:
            return _cache["names"]
        try:
            with open(path, "r", encoding="utf-8") as f:
                obj = json.load(f)
            raw = obj.get("map") if isinstance(obj, dict) else None
            names: Dict[str, Dict[str, Any]] = {}
            if isinstance(raw, dict):
                for key, rec in raw.items():
                    if not isinstance(key, str) or not key.startswith("["):
                        continue
                    urls = []
                    if isinstance(rec, dict):
                        # 全量资产: url_list 数组; 精简资产同形
                        for u in (rec.get("url_list") or []):
                            if isinstance(u, str) and u.startswith(
                                    ("http://", "https://")):
                                urls.append(u)
                    elif isinstance(rec, str):
                        # 极简形态 直接是 URL 字符串 (人工扩展时可用)
                        if rec.startswith(("http://", "https://")):
                            urls.append(rec)
                    if urls:
                        names[key] = {
                            "url_list": urls,
                            "origin_uri": (rec or {}).get("origin_uri", "")
                            if isinstance(rec, dict) else "",
                            "hide": (rec or {}).get("hide", 0)
                            if isinstance(rec, dict) else 0,
                        }
            if names:                      # 损坏文件不顶掉前一份可用数据
                _cache.update({"mtime": mtime, "path": path, "names": names,
                               "path_used": path})
                return names
        except Exception:                                       # noqa: BLE001
            continue
    return _cache["names"] if _cache.get("names") else {}


def mapping_path() -> str:
    """当前生效的映射文件路径 (诊断/上报用; 未装载为空串)。"""
    _load_mapping()
    return _cache.get("path_used") or _cache.get("path") or ""


def emoji_count() -> int:
    return len(_load_mapping())


def urls_for(name: str) -> List[str]:
    """带方括号的表情名 → CDN 直链列表 (镜像按服务端顺序; 空名→[])。"""
    if not name:
        return []
    rec = _load_mapping().get(name if name.startswith("[") else "[%s]" % name)
    return list(rec.get("url_list") or []) if rec else []


def scan(text: str) -> List[Dict[str, str]]:
    """把文本里的 ``[名]`` 标记扫出来, 只返回**有映射**的标记 (按出现顺序)。

    同名重复给同一 URL (抖音客户端渲染内联贴纸同图复用)。
    未命中映射的标记不返回 —— 调用方保持字面渲染, 不虚构。
    """
    if not text or "[" not in text:
        return []
    names = _load_mapping()
    if not names:
        return []
    out: List[Dict[str, str]] = []
    seen = set()
    for m in _MARK_RE.finditer(text or ""):
        key = "[%s]" % m.group(1)
        if key in seen:
            continue
        rec = names.get(key)
        if not rec:
            continue
        seen.add(key)
        out.append({"name": key, "url": rec["url_list"][0]})
    return out
