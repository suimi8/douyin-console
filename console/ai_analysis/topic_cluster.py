# -*- coding: utf-8 -*-
"""作品题材聚类：基于标题关键词的中文简单分词 + 词频共现聚类。

不引入重型依赖（无 jieba）：用 2-gram + 停用词过滤近似中文分词，
按关键词共现把作品聚成题材簇，再按簇内互动表现分高/低表现题材。
"""
from __future__ import annotations

import re
from collections import Counter, defaultdict
from typing import Any, Mapping, Sequence

from ._util import post_engagement, valid_posts

_STOPWORDS = frozenset(("这个 一个 我们 你们 他们 以及 而且 但是 然后 所以 如果 因为 "
                        "什么 怎么 可以 就是 还是 我的 你的 他的 她的 它的 一起 "
                        "已经 还有 不是 没有 大家 觉得 分享 推荐 教程 日常 "
                        "今天 昨天 明天 第一 最新 上集 下集").split())

_PUNCT_RE = re.compile(r"[\s\W_\d]+")


def _tokens(title: str) -> list[str]:
    text = _PUNCT_RE.sub(" ", str(title or "")).strip()
    if not text:
        return []
    if len(text) == 1:
        return [text]
    return [text[i:i + 2] for i in range(len(text) - 1) if text[i:i + 2] not in _STOPWORDS]


def _title(post: Mapping[str, Any]) -> str:
    return str(post.get("title") or post.get("desc") or "")


def cluster_topics(posts: Sequence[Mapping[str, Any]] | None) -> dict[str, Any]:
    """返回题材簇列表（关键词、作品数、平均互动、代表作品）与高/低表现题材。"""
    items = valid_posts(posts)
    post_tokens = {id(p): set(_tokens(_title(p))) for p in items}
    doc_freq: Counter[str] = Counter()
    for toks in post_tokens.values():
        doc_freq.update(toks)
    anchors = [w for w, c in doc_freq.most_common(50) if c >= 2]
    clusters: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    assigned: set[int] = set()
    for anchor in anchors:
        for p in items:
            if id(p) in assigned or anchor in post_tokens[id(p)]:
                clusters[anchor].append(p)
                assigned.add(id(p))
    others = [p for p in items if id(p) not in assigned]

    def _cluster_info(name: str, members: list[Mapping[str, Any]]) -> dict[str, Any]:
        avg_eng = sum(post_engagement(p) for p in members) / len(members) if members else 0.0
        top = sorted(members, key=post_engagement, reverse=True)[:2]
        return {
            "topic": name,
            "post_count": len(members),
            "avg_engagement": round(avg_eng, 1),
            "top_posts": [{"aweme_id": str(p.get("aweme_id") or p.get("id") or ""),
                            "title": _title(p)[:60]} for p in top],
        }

    cluster_list = [_cluster_info(k, v) for k, v in clusters.items() if len(v) >= 2]
    cluster_list.sort(key=lambda c: c["avg_engagement"], reverse=True)
    if others:
        cluster_list.append(_cluster_info("其他/未归类", others))

    scored = [c for c in cluster_list if c["topic"] != "其他/未归类"]
    overall_avg = sum(post_engagement(p) for p in items) / len(items) if items else 0.0
    high = [c for c in scored if c["avg_engagement"] >= overall_avg][:5]
    low = [c for c in reversed(scored) if c["avg_engagement"] < overall_avg][:5]
    return {
        "clusters": cluster_list,
        "high_performance": high,
        "low_performance": low,
        "overall_avg_engagement": round(overall_avg, 1),
        "cluster_count": len(cluster_list),
        "has_data": bool(items),
    }