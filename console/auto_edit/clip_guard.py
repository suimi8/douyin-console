# -*- coding: utf-8 -*-
"""AI 自动剪辑防幻觉与隐私熔断护栏。

设计原则：
1. 思考链剥离：安全剥离 DeepSeek/QwQ 等推理模型的 ``<think>...</think>`` 与代码围栏；
2. 硬排除与隐私熔断：将规则硬排除句与 11 位连续数字（手机号/隐私号）合并为不可跨越的
   ``blocked`` 时间区间——既不送入 LLM，也拒绝任何跨越该区间的选段；
3. 索引回溯（Grounding）：支持 AI 返回 1-based 字幕索引 ``[start_idx, end_idx]``，
   严格回溯原始字幕库的真实起止时间，杜绝时间戳幻觉；
4. 话术完整性补齐：在安全范围内检查句末停顿词与承接代词，避免切出残句。
"""
from __future__ import annotations

import bisect
import json
import re
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

_PRIVATE_DIGITS_RE = re.compile(r"(?<!\d)\d(?:[\s\-—–_·]*\d){10,}(?!\d)")
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+[@＠][A-Za-z0-9.\-]+(?:\.[A-Za-z]{2,})?")
_SENTENCE_END_CHARS = ("。", "！", "？", "!", "?", "；", ";", "…")
_SENTENCE_END_PHRASES = ("可以了", "没问题", "对吧", "好吧", "是不是", "这样子", "讲完了", "就这样")
_CONTINUATION_PREFIXES = (
    "它的", "它是", "这个版", "这个料", "这款的", "这件的",
    "穿起来", "穿上去", "你看它", "你看这个", "所以它", "而且它", "然后它", "尤其是",
)


def strip_thinking_and_parse_json(raw_text: str) -> Dict[str, Any]:
    """剥离 `<think>...</think>` 与 Markdown 围栏并严格解析为 JSON 对象。"""
    text = str(raw_text or "").strip()
    if text.startswith("<think>"):
        if "</think>" not in text:
            raise ValueError("模型未完成思考输出（缺少 </think> 闭合标签）")
        text = text.split("</think>", 1)[1].strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        text = "\n".join(lines).strip()
    data = json.loads(text)
    if not isinstance(data, dict):
        raise ValueError("模型返回的顶层 JSON 必须是对象")
    return data


def _has_private_number(text: str) -> bool:
    s = str(text or "")
    return bool(_PRIVATE_DIGITS_RE.search(s) or _EMAIL_RE.search(s))


def find_cross_sentence_exclusion_ranges(
    transcript: Sequence[Dict[str, Any]],
    hard_exclude_keywords: Iterable[str] = (),
) -> List[Tuple[int, int]]:
    """将相邻字幕拼接成连续全文并记录每句字符偏移，在全文上匹配跨句隐私号/邮箱/广告词，
    再通过二分查找映射回原始 1-based 句索引区间 [(start_idx, end_idx), ...]。"""
    if not transcript:
        return []
    parts: List[str] = []
    starts: List[int] = []
    ends: List[int] = []
    pos = 0
    for seg in transcript:
        txt = str(seg.get("text") or "")
        starts.append(pos)
        parts.append(txt)
        pos += len(txt)
        ends.append(pos)
    full_text = "".join(parts)
    if not full_text:
        return []
    full_low = full_text.lower()

    char_hits: List[Tuple[int, int]] = []
    for m in _PRIVATE_DIGITS_RE.finditer(full_text):
        char_hits.append((m.start(), m.end()))
    for m in _EMAIL_RE.finditer(full_text):
        char_hits.append((m.start(), m.end()))
    kws = [str(k).strip().lower() for k in hard_exclude_keywords if str(k).strip()]
    for kw in kws:
        search_from = 0
        klen = len(kw)
        while True:
            hit = full_low.find(kw, search_from)
            if hit < 0:
                break
            char_hits.append((hit, hit + klen))
            search_from = hit + 1

    if not char_hits:
        return []

    idx_ranges: List[Tuple[int, int]] = []
    n = len(starts)
    for c_start, c_end in char_hits:
        if c_end <= c_start:
            continue
        # 二分定位覆盖 [c_start, c_end) 的首尾非空字幕句（1-based）
        i_first = bisect.bisect_right(ends, c_start)
        i_last = bisect.bisect_left(starts, c_end) - 1
        i_first = max(0, min(n - 1, i_first))
        i_last = max(i_first, min(n - 1, i_last))
        idx_ranges.append((i_first + 1, i_last + 1))

    idx_ranges.sort()
    merged_idx: List[Tuple[int, int]] = [idx_ranges[0]]
    for si, ei in idx_ranges[1:]:
        p_si, p_ei = merged_idx[-1]
        if si <= p_ei:
            merged_idx[-1] = (p_si, max(p_ei, ei))
        else:
            merged_idx.append((si, ei))
    return merged_idx


def build_blocked_spans(
    transcript: Sequence[Dict[str, Any]],
    hard_exclude_keywords: Iterable[str] = (),
) -> List[Tuple[float, float]]:
    """扫描跨句隐私手机号（允许空格/短横线）、邮箱与硬排除关键词，合并为有序不可跨越时间区间。"""
    idx_ranges = find_cross_sentence_exclusion_ranges(transcript, hard_exclude_keywords)
    if not idx_ranges:
        return []
    raw: List[Tuple[float, float]] = []
    for si, ei in idx_ranges:
        rows = transcript[si - 1 : ei]
        st = min(float(r.get("start") or 0.0) for r in rows)
        ed = max(max(float(r.get("start") or 0.0), float(r.get("end") or 0.0)) for r in rows)
        raw.append((st, ed))
    raw.sort(key=lambda x: x[0])
    merged: List[Tuple[float, float]] = [raw[0]]
    for st, ed in raw[1:]:
        p_st, p_ed = merged[-1]
        if st <= p_ed:
            merged[-1] = (p_st, max(p_ed, ed))
        else:
            merged.append((st, ed))
    return merged


def span_overlaps_blocked(
    start: float,
    end: float,
    blocked_spans: Sequence[Tuple[float, float]],
) -> bool:
    for b_st, b_ed in blocked_spans:
        if start < b_ed and b_st < end:
            return True
    return False


def filter_transcript_for_llm(
    transcript: Sequence[Dict[str, Any]],
    blocked_spans: Sequence[Tuple[float, float]],
) -> List[Dict[str, Any]]:
    """为原始字幕打上 1-based idx，过滤掉与 blocked 区间重叠的句子后再喂给 LLM。"""
    safe: List[Dict[str, Any]] = []
    for idx, seg in enumerate(transcript, start=1):
        st = float(seg.get("start") or 0.0)
        ed = float(seg.get("end") or st)
        text = str(seg.get("text") or "").strip()
        if not text or span_overlaps_blocked(st, ed, blocked_spans):
            continue
        safe.append({"idx": idx, "start": st, "end": ed, "text": text})
    return safe


def _looks_sentence_end(text: str) -> bool:
    t = str(text or "").strip()
    return t.endswith(_SENTENCE_END_CHARS) or any(t.endswith(p) for p in _SENTENCE_END_PHRASES)


def _looks_continuation(text: str) -> bool:
    t = str(text or "").strip()
    return any(t.startswith(p) for p in _CONTINUATION_PREFIXES)


def ground_and_filter_segments(
    raw_segments: Sequence[Dict[str, Any]],
    transcript: Sequence[Dict[str, Any]],
    blocked_spans: Sequence[Tuple[float, float]],
    *,
    max_segments: int = 24,
    max_reason_len: int = 120,
    max_gap_s: float = 3.0,
) -> List[Dict[str, Any]]:
    """将 LLM 选段回溯到原始字幕边界（支持 start_idx/end_idx 或 start/end），并剔除越界/命中禁区的片段。"""
    n = len(transcript)
    grounded: List[Dict[str, Any]] = []
    for item in list(raw_segments)[:max_segments]:
        if not isinstance(item, dict):
            continue
        reason = re.sub(r"[\x00-\x1f\x7f]", " ", str(item.get("reason") or "")).strip()[:max_reason_len]
        st_idx = item.get("start_idx")
        ed_idx = item.get("end_idx")
        if isinstance(st_idx, int) and isinstance(ed_idx, int) and 1 <= st_idx <= ed_idx <= n:
            # 若最后一句未完结且下一句是紧邻的承接话术（且未命中禁区），自动向后补齐一句
            cur_end = ed_idx
            while cur_end < n:
                last_seg = transcript[cur_end - 1]
                nxt_seg = transcript[cur_end]
                gap = float(nxt_seg.get("start") or 0.0) - float(last_seg.get("end") or 0.0)
                if gap > max_gap_s:
                    break
                if _looks_sentence_end(str(last_seg.get("text") or "")):
                    break
                if not _looks_continuation(str(nxt_seg.get("text") or "")):
                    break
                nxt_st = float(nxt_seg.get("start") or 0.0)
                nxt_ed = float(nxt_seg.get("end") or nxt_st)
                if span_overlaps_blocked(nxt_st, nxt_ed, blocked_spans):
                    break
                cur_end += 1
            rows = transcript[st_idx - 1 : cur_end]
            st = float(rows[0].get("start") or 0.0)
            ed = max(float(r.get("end") or st) for r in rows)
        else:
            try:
                st = float(item.get("start"))
                ed = float(item.get("end"))
            except (TypeError, ValueError):
                continue
        if ed <= st or span_overlaps_blocked(st, ed, blocked_spans):
            continue
        grounded.append({"start": round(st, 3), "end": round(ed, 3), "reason": reason or "AI 高光选段"})
    return grounded
