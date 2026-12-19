# -*- coding: utf-8 -*-
"""Comment intent scoring, video relevance evaluation, and intent classification."""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence, Tuple

from .extractors import _clean_str_list, _matches_ip_filter, _safe_int
from .presets import (
    _COMMENT_INTENT_TAG_RULES,
    _GENERAL_HIGH_VALUE,
    _GENERAL_NOISE,
    _HIGH_INTENT_DM_TAGS,
    _INTENT_PHRASES,
    _QUESTION_CUES,
    _RIDE_HAILING_ANCHORS,
    _RIDE_HAILING_HIGH_VALUE,
    _RIDE_HAILING_NOISE,
    _RIDE_HAILING_STRONG_INTENT,
    _VIDEO_INTENT_PHRASES,
)

def score_comment(
    text: str,
    keywords: Sequence[str],
    exclude_keywords: Sequence[str] = (),
) -> Tuple[List[str], int, str]:
    """评估单条评论的线索意向分 (0-100)。

    返回 ``(matched_keywords, score_0_100, reason)``。
    命中排除词直接淘汰（``score = 0``）；多关键词命中与高意向提问词叠加提分。
    """
    raw = str(text or "").strip()
    if len(raw) < 2:
        return ([], 0, "评论过短或为空")
    low = raw.lower()

    for ek in (exclude_keywords or ()):
        ek_s = str(ek or "").strip()
        if ek_s and ek_s.lower() in low:
            return ([], 0, "命中排除词: %s" % ek_s)

    matched: List[str] = []
    seen_kw: set = set()
    for kw in (keywords or ()):
        kw_s = str(kw or "").strip()
        if not kw_s:
            continue
        kw_low = kw_s.lower()
        if kw_low in low and kw_low not in seen_kw:
            seen_kw.add(kw_low)
            matched.append(kw_s)

    if not matched:
        return ([], 0, "未命中目标关键词")

    score = 35 + min(30, (len(matched) - 1) * 15)

    intent_hits: List[str] = []
    intent_bonus = 0
    for phrase, pts in _INTENT_PHRASES:
        if phrase in low:
            if phrase == "怎么" and "怎么租" in intent_hits:
                continue
            if phrase == "多少" and "多少钱" in intent_hits:
                continue
            intent_hits.append(phrase)
            intent_bonus += pts
    score += min(32, intent_bonus)

    if len(raw) >= 12:
        score += 5

    score = int(max(0, min(100, score)))
    reason_parts = ["命中关键词: %s" % "、".join(matched[:6])]
    if intent_hits:
        reason_parts.append("意向词: %s" % "、".join(intent_hits[:5]))
    return (matched, score, " | ".join(reason_parts))


def score_video_comment(
    text: str,
    keywords: Sequence[str],
    exclude_keywords: Sequence[str] = (),
    match_mode: str = "keyword",
) -> Tuple[List[str], int, str]:
    """视频评论多模式打分（keyword / intent / all）。

    - ``keyword``: 严格委托给 ``score_comment()``，保持原有精确关键词匹配行为；
    - ``intent``: 命中任务关键词或高意向提问词即保留，适合在精选垂直视频下挖掘司机/买家提问；
    - ``all``: 保留除过短与排除词外的所有评论，命中关键词/意向词享高分，其余给基础分 30。
    """
    raw = str(text or "").strip()
    if len(raw) < 2:
        return ([], 0, "评论过短或为空")
    low = raw.lower()

    for ek in (exclude_keywords or ()):
        ek_s = str(ek or "").strip()
        if ek_s and ek_s.lower() in low:
            return ([], 0, "命中排除词: %s" % ek_s)

    mode = str(match_mode or "keyword").strip().lower()
    if mode == "keyword":
        return score_comment(raw, keywords, exclude_keywords)

    matched: List[str] = []
    seen_kw: set = set()
    for kw in (keywords or ()):
        kw_s = str(kw or "").strip()
        if not kw_s:
            continue
        kw_low = kw_s.lower()
        if kw_low in low and kw_low not in seen_kw:
            seen_kw.add(kw_low)
            matched.append(kw_s)

    intent_hits: List[str] = []
    intent_bonus = 0
    for phrase, pts in _VIDEO_INTENT_PHRASES:
        if phrase in low:
            if any(phrase != h and phrase in h for h in intent_hits):
                continue
            intent_hits.append(phrase)
            intent_bonus += pts

    if matched or intent_hits:
        score = 40 + min(25, len(matched) * 12) + min(35, intent_bonus)
        if len(raw) >= 10:
            score += 5
        score = int(max(0, min(100, score)))
        if matched and intent_hits:
            reason = "命中关键词: %s | 意向词: %s" % (
                "、".join(matched[:6]),
                "、".join(intent_hits[:5]),
            )
        elif matched:
            reason = "命中关键词: %s" % "、".join(matched[:6])
        else:
            reason = "高意向提问: %s" % "、".join(intent_hits[:5])
        return (matched or intent_hits[:3], score, reason)

    if mode == "all":
        return ([], 30, "视频热评（全部浏览模式）")
    return ([], 0, "未命中关键词或意向提问词")


def score_video_relevance(
    video: Dict[str, Any],
    keywords: Sequence[str],
    exclude_keywords: Sequence[str] = (),
    industry: str = "ride_hailing",
) -> Dict[str, Any]:
    """评估候选视频与获客任务主题的关联度 (0-100)，用于二次确认过滤泛娱乐/跑题视频。"""
    v = video if isinstance(video, dict) else {}
    desc = str(v.get("desc") or "").strip()
    raw_author = v.get("author")
    if isinstance(raw_author, dict):
        author_name = str(v.get("author_name") or raw_author.get("nickname") or "").strip()
    else:
        author_name = str(v.get("author_name") or raw_author or "").strip()
    search_kws = _clean_str_list(v.get("matched_keywords") or [])

    stats = v.get("statistics") or v.get("stats") or {}
    if not isinstance(stats, dict):
        stats = {}
    comment_count = max(
        0,
        _safe_int(
            v.get("comment_count") if v.get("comment_count") is not None else stats.get("comment_count"),
            0,
        ),
    )
    is_explicit_target = str(v.get("source_type") or "") == "video_targets"

    title_low = desc.lower()
    author_low = author_name.lower()
    combined_low = f"{desc} {author_name}".lower()

    for ek in (exclude_keywords or ()):
        ek_s = str(ek or "").strip()
        if ek_s and ek_s.lower() in combined_low:
            return {
                "relevance_score": 10,
                "relevance_tier": "low",
                "is_relevant": False,
                "relevance_reason": "命中排除词: %s" % ek_s,
                "relevance_matched_keywords": [],
                "relevance_excluded_hit": ek_s,
            }

    ind = str(industry or "ride_hailing").strip().lower()
    is_rh = ind == "ride_hailing" or "ride" in ind

    title_kw_hits: List[str] = []
    author_kw_hits: List[str] = []
    seen_kw_low: set = set()
    for kw in (keywords or ()):
        kw_s = str(kw or "").strip()
        if not kw_s:
            continue
        kw_low = kw_s.lower()
        if kw_low in seen_kw_low:
            continue
        if kw_low in title_low:
            seen_kw_low.add(kw_low)
            title_kw_hits.append(kw_s)
        elif kw_low in author_low:
            seen_kw_low.add(kw_low)
            author_kw_hits.append(kw_s)

    title_anchor_hits: List[str] = []
    author_anchor_hits: List[str] = []
    if is_rh:
        for anc in _RIDE_HAILING_ANCHORS:
            if anc in title_low:
                if not any(anc in h.lower() for h in title_kw_hits):
                    title_anchor_hits.append(anc)
            elif anc in author_low:
                if not any(anc in h.lower() for h in (*title_kw_hits, *author_kw_hits)):
                    author_anchor_hits.append(anc)

    matched_in_title: List[str] = []
    seen_m: set = set()
    for item in (*title_kw_hits, *author_kw_hits, *title_anchor_hits, *author_anchor_hits):
        il = item.lower()
        if il not in seen_m:
            seen_m.add(il)
            matched_in_title.append(item)

    # 1) 标题/作者主题匹配基础分 (最高 65 分；仅靠搜索词回流给温和加分，防止跑题视频拿高分)
    base_pts = 0
    if title_kw_hits:
        base_pts += 32 + min(28, (len(title_kw_hits) - 1) * 14)
    if author_kw_hits:
        base_pts += min(24, len(author_kw_hits) * 14)
    if title_anchor_hits:
        if not title_kw_hits:
            base_pts += 28 + min(24, (len(title_anchor_hits) - 1) * 12)
        else:
            base_pts += min(20, len(title_anchor_hits) * 8)
    if author_anchor_hits:
        base_pts += min(18, 12 + (len(author_anchor_hits) - 1) * 6)
    if search_kws:
        base_pts += 14 if len(search_kws) >= 2 else 10
    base_pts = min(65, base_pts)

    # 2) 招募/入行高价值信号加分 (最高 +20 分；仅在具备主题命中时生效)
    hv_cues = _RIDE_HAILING_HIGH_VALUE if is_rh else _GENERAL_HIGH_VALUE
    has_domain_hit = bool(title_kw_hits or author_kw_hits or title_anchor_hits or author_anchor_hits)
    hv_hits = [cue for cue in hv_cues if cue in title_low] if has_domain_hit else []
    hv_bonus = min(20, len(hv_hits) * 8)

    # 3) 评论区活跃度加减分
    comment_delta = 0
    if comment_count >= 100:
        comment_delta = 15
    elif comment_count >= 20:
        comment_delta = 8
    elif comment_count == 0 and not is_explicit_target:
        comment_delta = -8

    # 4) 跑题/泛娱乐噪声扣分 (-30 分；若同时具备强招募/租车意图则豁免)
    noise_cues = _RIDE_HAILING_NOISE if is_rh else _GENERAL_NOISE
    noise_hits = [n for n in noise_cues if n in combined_low]
    if is_rh:
        has_strong_intent = any(s in combined_low for s in _RIDE_HAILING_STRONG_INTENT)
    else:
        has_strong_intent = len(title_kw_hits) >= 2
    noise_penalty = 30 if (noise_hits and not has_strong_intent) else 0

    score = int(max(0, min(100, base_pts + hv_bonus + comment_delta - noise_penalty)))
    tier = "high" if score >= 70 else ("medium" if score >= 45 else "low")

    reason_parts: List[str] = []
    if matched_in_title:
        reason_parts.append("标题/作者命中: %s" % "、".join(matched_in_title[:5]))
    elif search_kws:
        reason_parts.append("仅搜索词关联(%s)，标题未直接提及主题" % "、".join(search_kws[:3]))
    else:
        reason_parts.append("标题与作者未命中核心主题词")
    if hv_hits:
        reason_parts.append("高价值信号: %s" % "、".join(hv_hits[:4]))
    if comment_count >= 100:
        reason_parts.append("高讨论评论(%d条)" % comment_count)
    elif comment_count >= 20:
        reason_parts.append("评论活跃(%d条)" % comment_count)
    elif comment_count == 0 and not is_explicit_target:
        reason_parts.append("暂无评论")
    if noise_penalty:
        reason_parts.append("疑似泛娱乐/跑题(%s)" % "、".join(noise_hits[:3]))

    return {
        "relevance_score": score,
        "relevance_tier": tier,
        "is_relevant": bool(score >= 45),
        "relevance_reason": " | ".join(reason_parts),
        "relevance_matched_keywords": matched_in_title[:8],
        "relevance_excluded_hit": "",
    }


def classify_comment_intent(
    text: str,
    matched_keywords: Sequence[str] = (),
    ip_label: str = "",
    city: str = "",
    score: Optional[int] = None,
) -> Dict[str, Any]:
    """提取评论结构化意向标签、提问标记与推荐跟进动作（reply_and_dm / reply / observe）。"""
    raw = str(text or "").strip()
    low = raw.lower()

    tags: List[str] = []
    for tag_name, cues in _COMMENT_INTENT_TAG_RULES:
        if any(cue in low for cue in cues):
            tags.append(tag_name)

    city_s = str(city or "").strip()
    ip_s = str(ip_label or "").strip()
    if city_s and ip_s and _matches_ip_filter(ip_s, city_s):
        tags.append("本地同城")

    has_question = any(q in raw for q in _QUESTION_CUES)

    if score is not None:
        eff_score = _safe_int(score, 0)
    else:
        eff_score = 50 if (tags or matched_keywords) else 0

    if eff_score >= 70 or (has_question and any(t in _HIGH_INTENT_DM_TAGS for t in tags)):
        action = "reply_and_dm"
    elif eff_score >= 45:
        action = "reply"
    else:
        action = "observe"

    return {
        "intent_tags": tags,
        "has_question": has_question,
        "recommended_action": action,
    }
