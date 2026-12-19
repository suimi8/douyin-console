# -*- coding: utf-8 -*-
"""整晚直播战果 3 分钟复盘短片全自动编排与成片引擎。

能力：
1. 自动聚合指定直播间（room_id）或主播当晚全部已落盘录播分段（按时间正序）与实时弹幕/礼物统计；
2. 对每段录播并行提取音频爆发峰值、视觉高运动点与 Whisper 口播摘要（自动识别每局胜负/翻盘/名场面与最终结局）；
3. 由 AI 导演（Muse Chat / LLMRouter / 本地多信号回退）通读整晚战报，生成 8~12 个章节、总长精准约 180 秒（3 分钟）的
   「开场悬念钩子 → 全程关键战局串联 → 最终战果总结」复盘脚本与精确画面切片；
4. 按章节调用 Edge-TTS（默认激情解说音色 `zh-CN-YunxiNeural`）合成配音并精确匹配每段画面时长，原声自动压低（0.25）作现场氛围底噪；
5. 调用内置 Concat GPU 引擎（异常自动回退 FFmpeg）导出 1920x1080 满屏高清 3 分钟成片并自动归档至全平台统一素材库。
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from console import media_library as ml_mod
from console import store as store_mod
from console.ffmpeg_utils import probe_media
from .ai_pipeline import _transcribe_faster_whisper_sync, synthesize_tts_audio
from .director import (
    _extract_json_dict,
    analyze_audio_energy_sync,
    analyze_visual_scenes_sync,
)
from .renderer import render_edl_project

_log = logging.getLogger("console.auto_edit.evening_recap")
REPO_ROOT = Path(__file__).resolve().parent.parent.parent
RECAP_WORK_ROOT = REPO_ROOT / "console" / "data" / "auto_edit" / "evening_recaps"

# 常见常驻主播/栏目固定赛制知识库（自动注入 AI 导演上下文，避免误解既定规则）
_ANCHOR_DOMAIN_RULES: List[Tuple[Tuple[str, ...], str]] = [
    (
        ("陈伯", "陈伯大舞台", "全网擂台挑战赛"),
        "【陈伯(全能王)《QQ飞车》全网擂台挑战赛固定规则（务必严格遵守，切勿误读）】\n"
        "1. 阶梯翻倍：挑战者赢一把奖金翻倍（3200→6400→12800→25600→50000→100000→200000），可随时见好就收带走当前奖金；若继续冲关输掉，仅该挑战者本人奖金归零。\n"
        "2. 输了保留奖池（核心既定规则）：挑战者闯关失败后，奖池绝不清空，而是自动保留并顺延/翻倍给下一位挑战者（例如在5万关输掉，下位赢一把直接拿5万；若再输，再下位赢一把拿10万、20万）。严禁把「输了保留/滚存奖池」说成「陈伯临时表态/临时加码/定新规则」，它本来就是擂台赛的固定赛制！\n"
        "3. 守擂团队：由陈伯工作室职业车手轮番守擂（常用账号如「迷死她伯冰丶」），部分局次挑战者可挑战特定高手（如选「博士」）触发额外奖金加成。",
    ),
]


def _lookup_anchor_domain_rules(anchor_name: str, extra_hint: str = "") -> str:
    hay = f"{anchor_name} {extra_hint}"
    matched = [rule for kws, rule in _ANCHOR_DOMAIN_RULES if any(k in hay for k in kws)]
    return "\n\n".join(matched)


def collect_evening_segments(
    *,
    room_id: str = "",
    anchor_keyword: str = "",
    since_ts: float = 0.0,
) -> List[Dict[str, Any]]:
    """收集当晚目标直播间/主播的全部有效录播分段 MP4（按时间正序）。"""
    rec_root = REPO_ROOT / "recordings"
    if not rec_root.is_dir():
        return []
    rid = str(room_id or "").strip()
    kw = str(anchor_keyword or "").strip()
    found: List[Dict[str, Any]] = []
    for p in sorted(rec_root.rglob("*.mp4"), key=lambda x: x.stat().st_mtime):
        if p.name.endswith(".part.mp4") or p.stat().st_size < 512 * 1024:
            continue
        if since_ts > 0 and p.stat().st_mtime < since_ts:
            continue
        full_s = str(p)
        if rid and rid not in full_s:
            continue
        if kw and kw not in full_s:
            continue
        info = probe_media(p)
        dur = float(info.get("duration_s") or 0.0)
        if not info.get("ok") or dur < 8.0:
            continue
        found.append({
            "path": str(p.resolve()),
            "name": p.name,
            "duration_s": round(dur, 2),
            "width": int(info.get("width") or 1920),
            "height": int(info.get("height") or 1080),
            "mtime": p.stat().st_mtime,
            "size_bytes": p.stat().st_size,
        })
    found.sort(key=lambda x: (x["name"], x["mtime"]))
    return found


def load_room_evening_stats(room_id: str) -> Dict[str, Any]:
    """汇总该房间当晚采集到的弹幕总数、热词弹幕样本与礼物概况。"""
    if not room_id:
        return {"danmaku_count": 0, "gift_count": 0, "sample_danmaku": []}
    try:
        st = store_mod.get_store()
        d_row = st.query_one("SELECT COUNT(*) AS c FROM danmaku WHERE room_id=?", (room_id,))
        g_row = st.query_one("SELECT COUNT(*) AS c FROM gift_events WHERE room_id=?", (room_id,))
        samples_end = st.query(
            "SELECT content FROM danmaku WHERE room_id=? AND length(content)>=3 ORDER BY ts DESC LIMIT 45",
            (room_id,),
        )
        samples_mid = st.query(
            "SELECT content FROM danmaku WHERE room_id=? AND length(content)>=4 ORDER BY ts ASC LIMIT 600",
            (room_id,),
        )
        mid_list = [str(r.get("content") or "")[:40] for r in (samples_mid or [])]
        mid_step = max(1, len(mid_list) // 25)
        return {
            "danmaku_count": int((d_row or {}).get("c") or 0),
            "gift_count": int((g_row or {}).get("c") or 0),
            "sample_danmaku": mid_list[::mid_step][:25],
            "ending_danmaku": [str(r.get("content") or "")[:40] for r in (samples_end or [])[:25]],
        }
    except Exception:
        return {"danmaku_count": 0, "gift_count": 0, "sample_danmaku": []}


async def _scan_segment_digest(seg: Dict[str, Any], seg_idx: int) -> Dict[str, Any]:
    """扫描单个录播分段的音频爆发、画面运动峰值与语音摘要，供整晚 3 分钟复盘导演决策。"""
    p = Path(seg["path"])
    dur = float(seg["duration_s"])
    a_eng, v_eng = await asyncio.gather(
        asyncio.to_thread(analyze_audio_energy_sync, p),
        asyncio.to_thread(analyze_visual_scenes_sync, p, dur),
    )
    segs_asr, ok_asr, _note = await asyncio.to_thread(_transcribe_faster_whisper_sync, p, None)
    # 提炼关键台词样本（按整段均匀采样 + 优先含胜负/战果/激动脉冲词的句子）
    key_kws = ("赢", "输", "连胜", "翻盘", "绝杀", "第一", "拿了", "结束", "战绩", "评分", "MVP", "冠军", "惨", "爆", "秒", "淘汰", "吃鸡", "上分", "掉分", "最后", "下播", "总结", "晋级", "淘汰赛", "PK", "分", "几胜", "几负", "多少", "万", "冠军", "亚军", "季军")
    picked_lines: List[str] = []
    if ok_asr and segs_asr:
        important = [s for s in segs_asr if any(k in str(s.get("text") or "") for k in key_kws)]
        step = max(1, len(segs_asr) // 14)
        sampled = segs_asr[::step][:14]
        ending_tail = segs_asr[-8:] if len(segs_asr) > 8 else segs_asr
        seen_t = set()
        for s in (important[:18] + sampled + ending_tail):
            ts = round(float(s["start"]), 1)
            if ts in seen_t:
                continue
            seen_t.add(ts)
            picked_lines.append(f"[{ts:.0f}s]{str(s['text']).strip()}")
        picked_lines.sort(key=lambda x: float(x.split("s]")[0].lstrip("[")))
    a_peaks = [round(float(x["t"]), 1) for x in (a_eng.get("peaks") or [])[:8]]
    m_peaks = [round(float(x["t"]), 1) for x in (v_eng.get("motion_peaks") or [])[:8]]
    return {
        "seg_index": seg_idx,
        "name": seg["name"],
        "duration_s": dur,
        "audio_peaks": a_peaks,
        "motion_peaks": m_peaks,
        "key_lines": picked_lines[:30],
    }


async def _plan_3min_recap_script(
    *,
    anchor_name: str,
    target_duration_s: float,
    digests: List[Dict[str, Any]],
    room_stats: Dict[str, Any],
) -> Dict[str, Any]:
    """由 AI 导演通读整晚全部分段战报，生成约 180 秒（8~12 章）解说复盘脚本与精确画面切片。"""
    n_chapters = max(6, min(12, int(round(target_duration_s / 18.0))))
    target_chars = int(round(target_duration_s * 4.2))
    sys_prompt = (
        "你是抖音爆款直播整晚战果复盘总编导。你将收到主播一整晚多个录播分段的语音要点、音频爆发时间点、画面动作峰值和弹幕数据。"
        f"请策划一部约 {int(target_duration_s)} 秒（3 分钟左右）、共 {n_chapters} 个章节的「一晚上战果与最终结果」深度复盘短片。"
        "要求：\n"
        f"1. 全片解说旁白总字数约 {target_chars} 字（每章约 55~85 字，口语化有网感、节奏紧凑、客观还原真实战况与最终结局，绝不编造没发生的事）；\n"
        "2. 第 1 章直接切入实战画面或悬念钩子；中间按严格时间正序串讲核心战局与转折，每场关键对局优先「第3圈/冲刺 → 冲线结算 → 赛后反应」连贯推进；最后一章给出清晰战果总账与收官互动；\n"
        "3. 严禁只卖关子说「接下来一句话点燃全场 / 听听他说了什么」却切到下一幕没放原话或没交代清楚！凡提到关键对话/表态，必须紧接一个 `keep_original_audio: true` 的 6~12 秒原声片段（配 `live_captions` 原话字幕、`align_end: true` 对齐前一章末尾、`transition_in: none` 无缝交接），让观众亲耳听见完整原话；\n"
        "4. 每章绑定真实分段 seg_index（从 0 开始）及精准起止秒数 start/end，全片保持 `zoom: 1.0` 不裁切游戏/直播四边窗口，`transition_in` 统一使用柔顺 `dissolve`（原声衔接段用 `none`），`sfx` 默认 `none`；\n"
        "严格只输出合法 JSON：\n"
        '{"title":"不超过16字的爆款标题","subtitle":"不超过18字的副标题",'
        '"evening_summary":"2-3句话总结整晚战果和最终结局",'
        '"outro":{"enabled":true,"duration_s":9.0,"title":"🏆 今晚最终战果总结","body":"① 要点一\\n② 要点二\\n③ 最终结局与互动提问"},'
        '"chapters":[{"seg_index":0,"start":10.0,"end":26.0,"align_end":false,"keep_original_audio":false,"role":"hook|battle|turning|climax|result|sot",'
        '"callout":"不超过10字的章节花字","narration":"本章旁白解说词（每句用中文标点隔开、单句不超16字；keep_original_audio为true时留空）",'
        '"live_captions":[{"offset_s":0.5,"end_s":4.0,"text":"原声字幕（仅keep_original_audio为true时填写）"}],'
        '"zoom":1.0,"transition_in":"dissolve|none","transition_duration":0.65,"sfx":"none"}]}'
    )
    digest_txt = []
    for d in digests:
        digest_txt.append(
            f"=== 分段 #{d['seg_index']} ({d['name']}, 长 {d['duration_s']:.0f}s) ===\n"
            f"音频爆发点: {d['audio_peaks']} | 画面动作点: {d['motion_peaks']}\n"
            + ("关键台词: " + " | ".join(d["key_lines"]) if d["key_lines"] else "（无语音台词）")
        )
    domain_rules = _lookup_anchor_domain_rules(anchor_name, " ".join((room_stats.get("sample_danmaku") or [])[:10]))
    user_prompt = (
        f"主播：{anchor_name} | 总分段数：{len(digests)} 段 | 总录播时长：{sum(d['duration_s'] for d in digests)/60.0:.1f} 分钟\n"
        f"弹幕总量：{room_stats.get('danmaku_count', 0)} 条 | 礼物数：{room_stats.get('gift_count', 0)}\n"
        + (f"\n{domain_rules}\n\n" if domain_rules else "")
        + f"全晚弹幕样本：{' / '.join((room_stats.get('sample_danmaku') or [])[:18])}\n"
        f"临近下播尾段弹幕：{' / '.join((room_stats.get('ending_danmaku') or [])[:18])}\n\n"
        + "\n\n".join(digest_txt)[:12000]
    )

    # 优先直连本机 18610 Muse Chat（自动读取真实 API Key，兼容主进程与独立任务进程）
    try:
        import urllib.request
        from console.ai_proxy_manager import get_ai_proxy_manager
        muse = get_ai_proxy_manager().muse
        api_key = ""
        try:
            api_key = str(muse.get_api_key() or "").strip()
        except Exception:
            api_key = ""
        payload = json.dumps({
            "model": "muse-chat",
            "messages": [{"role": "system", "content": sys_prompt}, {"role": "user", "content": user_prompt}],
            "stream": False,
        }, ensure_ascii=False).encode("utf-8")
        def _call_muse_http() -> str:
            hdrs = {"Content-Type": "application/json"}
            if api_key:
                hdrs["Authorization"] = f"Bearer {api_key}"
            req = urllib.request.Request(
                "http://127.0.0.1:18610/v1/chat/completions",
                data=payload,
                headers=hdrs,
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=90.0) as resp:
                js = json.loads(resp.read().decode("utf-8", errors="replace"))
                return str(((js.get("choices") or [{}])[0].get("message") or {}).get("content") or "")
        txt = await asyncio.to_thread(_call_muse_http)
        parsed = _extract_json_dict(txt)
        if isinstance(parsed, dict) and isinstance(parsed.get("chapters"), list) and len(parsed["chapters"]) >= 3:
            parsed["_director_source"] = "muse-chat"
            return parsed
    except Exception as exc:
        _log.warning("[evening_recap] muse-chat plan failed: %s", exc)

    # 本地兜底：按全晚分段均匀抽取高能峰值章节凑满 ~180s
    chapters: List[Dict[str, Any]] = []
    per_ch = max(12.0, min(22.0, target_duration_s / max(1, n_chapters)))
    for i in range(n_chapters):
        d = digests[min(len(digests) - 1, int(i * len(digests) / max(1, n_chapters)))]
        dur = float(d["duration_s"])
        peaks = d.get("audio_peaks") or d.get("motion_peaks") or [dur * 0.4]
        center = float(peaks[i % len(peaks)])
        st_s = round(max(0.0, min(dur - min(per_ch, dur), center - per_ch * 0.35)), 2)
        en_s = round(min(dur, st_s + per_ch), 2)
        role = "hook" if i == 0 else ("result" if i == n_chapters - 1 else ("climax" if i == n_chapters - 2 else "battle"))
        chapters.append({
            "seg_index": d["seg_index"], "start": st_s, "end": en_s, "role": role,
            "callout": "🔥 今晚战果悬念" if role == "hook" else ("🏆 最终战果总结" if role == "result" else f"⚡ 关键战局 #{i}"),
            "narration": (
                f"今晚{anchor_name}全程高能不断，让我们用三分钟带你完整复盘今晚的精彩对局与最终战果！"
                if role == "hook" else (
                    f"经过整晚的激烈角逐，这就是{anchor_name}今晚交出的最终答卷，你给今晚的表现打几分？评论区告诉我！"
                    if role == "result" else f"来到第{i}个关键回合，现场节奏瞬间拉满，弹幕直接刷屏，这一波操作细节非常关键。"
                )
            ),
            "zoom": 1.0,
            "transition_in": "none" if i == 0 else "dissolve",
            "transition_duration": 0.65,
            "sfx": "none",
        })
    return {
        "title": f"{anchor_name}整晚战果三分钟复盘",
        "subtitle": f"全程 {len(digests)} 段高能精华 · 最终结局揭晓",
        "evening_summary": f"汇总 {anchor_name} 当晚 {len(digests)} 段录播与 {room_stats.get('danmaku_count', 0)} 条弹幕，剪出约 {int(target_duration_s)} 秒整晚战果复盘短片。",
        "outro": {
            "enabled": True,
            "duration_s": 8.0,
            "title": f"🏆 {anchor_name}今晚战果总结",
            "body": f"全程汇总 {len(digests)} 段精华 · {room_stats.get('danmaku_count', 0)} 条弹幕互动\n欢迎在评论区聊聊你印象最深的一局！",
        },
        "chapters": chapters,
    }


def _split_clause_semantically(clause: str, max_chars: int = 20) -> List[str]:
    """仅在单句超过 max_chars 时按中文语义助词/边界安全折行，杜绝把双字词劈两半。"""
    s = clause.strip()
    if len(s) <= max_chars:
        return [s] if s else []
    break_after = set("的了把将和与并在就都却但而给向到着用是从把被让给")
    out: List[str] = []
    while len(s) > max_chars:
        target = min(max_chars, max(10, len(s) // 2 + 2))
        cut = -1
        for pos in range(min(max_chars, len(s) - 4), 7, -1):
            if s[pos - 1] in break_after:
                cut = pos
                break
        if cut < 0:
            cut = target
        out.append(s[:cut].strip())
        s = s[cut:].strip()
    if s:
        out.append(s)
    return out


def _split_tts_words_to_cues(words: List[Dict[str, Any]], base_offset: float, fallback_text: str, dur_s: float) -> List[Dict[str, Any]]:
    """按自然标点优先、语义短句切分字幕（杜绝半词截断与超宽溢出）。"""
    clauses = [c.strip() for c in re.split(r"[，。！？；：、,.!?;:\n]+", fallback_text or "") if c.strip()]
    has_sentence_chunks = bool(words) and max(len(str(w.get("word") or "").strip()) for w in words) > 16
    if not words or len(words) <= 2 or has_sentence_chunks:
        if not clauses:
            return [{"start": round(base_offset, 3), "end": round(base_offset + max(0.5, dur_s), 3), "text": (fallback_text or "")[:18]}]
        lines: List[str] = []
        for c in clauses:
            lines.extend(_split_clause_semantically(c, max_chars=20))
        total_ch = max(1, sum(len(x) for x in lines))
        usable_d = max(0.8, dur_s - 0.30)
        cur = base_offset
        out: List[Dict[str, Any]] = []
        for ln in lines:
            seg_d = max(0.35, usable_d * (len(ln) / total_ch))
            out.append({"start": round(cur, 3), "end": round(cur + seg_d, 3), "text": ln})
            cur += seg_d
        return out
    cues: List[Dict[str, Any]] = []
    buf: List[Dict[str, Any]] = []
    chars = 0
    for idx, w in enumerate(words):
        wt = str(w.get("word") or "").strip()
        if not wt:
            continue
        buf.append(w)
        chars += len(wt)
        next_wt = str(words[idx + 1].get("word") or "").strip() if idx + 1 < len(words) else ""
        is_punct = wt[-1] in "，。！？；：,.!?;:"
        will_overflow = chars + len(next_wt) > 17 and chars >= 8
        if is_punct or will_overflow:
            txt = "".join(str(x.get("word") or "") for x in buf).strip().rstrip("，,；;：:")
            if txt:
                cues.append({
                    "start": round(base_offset + float(buf[0]["start"]), 3),
                    "end": round(base_offset + max(float(buf[0]["start"]) + 0.18, float(buf[-1]["end"])), 3),
                    "text": txt,
                })
            buf, chars = [], 0
    if buf:
        txt = "".join(str(x.get("word") or "") for x in buf).strip().rstrip("，,；;：:")
        if txt:
            cues.append({
                "start": round(base_offset + float(buf[0]["start"]), 3),
                "end": round(base_offset + max(float(buf[0]["start"]) + 0.18, float(buf[-1]["end"])), 3),
                "text": txt,
            })
    return cues


async def build_evening_recap_video(
    *,
    owner_id: str = "admin",
    room_id: str = "",
    anchor_name: str = "陈伯(全能王)",
    anchor_keyword: str = "",
    since_ts: float = 0.0,
    target_duration_s: float = 180.0,
    voice: str = "茉莉",
    custom_plan: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """端到端生成整晚战果 3 分钟解说复盘 1080p 成片并自动归档入全平台统一素材库。"""
    t0 = time.monotonic()
    segs = collect_evening_segments(room_id=room_id, anchor_keyword=anchor_keyword, since_ts=since_ts)
    if not segs:
        raise FileNotFoundError(f"未找到房间 {room_id} / 主播 {anchor_name} 的有效录播分段文件")

    room_stats = load_room_evening_stats(room_id)
    digests: List[Dict[str, Any]] = []
    if isinstance(custom_plan, dict) and isinstance(custom_plan.get("chapters"), list) and custom_plan["chapters"]:
        plan = custom_plan
    else:
        for idx, seg in enumerate(segs):
            digests.append(await _scan_segment_digest(seg, idx))
        plan = await _plan_3min_recap_script(
            anchor_name=anchor_name,
            target_duration_s=target_duration_s,
            digests=digests,
            room_stats=room_stats,
        )
    run_dir = (RECAP_WORK_ROOT / f"recap_{int(time.time())}").resolve()
    run_dir.mkdir(parents=True, exist_ok=True)
    try:
        (run_dir / "recap_plan.json").write_text(
            json.dumps({"room_stats": room_stats, "digests": digests, "plan": plan}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    except Exception:
        pass

    # 逐章合成 Edge-TTS 旁白，并按旁白时长精准对齐每章画面切片，拼接成完整旁白音轨
    chapters = plan.get("chapters") or []
    clips: List[Dict[str, Any]] = []
    subtitles: List[Dict[str, Any]] = []
    tts_slots: List[Tuple[Optional[Path], float]] = []
    cursor_t = 0.0
    for idx, ch in enumerate(chapters):
        if not isinstance(ch, dict):
            continue
        si = max(0, min(len(segs) - 1, int(ch.get("seg_index") or 0)))
        seg = segs[si]
        max_d = float(seg["duration_s"])
        keep_orig = bool(ch.get("keep_original_audio"))
        narr = "" if keep_orig else str(ch.get("narration") or "").strip()
        req_st = float(ch.get("start") or 0.0)
        req_en = float(ch.get("end") or (req_st + 16.0))
        ch_dur = max(3.0, min(50.0, req_en - req_st))
        ch_words: List[Dict[str, Any]] = []
        ch_tts_fp: Optional[Path] = None
        if narr:
            tts_fp = run_dir / f"ch_{idx:02d}.wav"
            ch_style = str(ch.get("style_prompt") or "").strip()
            try:
                tres = await synthesize_tts_audio(narr, tts_fp, voice=voice, rate="+8%", style_prompt=ch_style)
                tts_dur = float(tres.get("duration_s") or 0.0)
                if tts_dur >= 1.5 and tts_fp.is_file():
                    ch_dur = min(max_d, tts_dur + 0.45)
                    ch_tts_fp = tts_fp
                    ch_words = tres.get("words") or []
            except Exception as exc:
                _log.warning("[evening_recap] ch#%d tts skipped: %s", idx, exc)

        if bool(ch.get("align_end")) and req_en > 0:
            en_s = round(min(max_d, req_en), 3)
            st_s = round(max(0.0, en_s - min(ch_dur, en_s)), 3)
        else:
            st_s = round(max(0.0, min(max_d - min(ch_dur, max_d), req_st)), 3)
            en_s = round(min(max_d, st_s + ch_dur), 3)
        eff_d = max(0.5, en_s - st_s)
        tts_slots.append((ch_tts_fp, eff_d))
        clip_vol = float(ch.get("volume")) if ch.get("volume") is not None else (0.92 if keep_orig else (0.06 if ch_tts_fp else 0.85))
        clips.append({
            "id": f"recap_ch_{idx + 1}",
            "source": seg["path"],
            "title": f"第{idx + 1}章 · {str(ch.get('callout') or ch.get('role') or '')}",
            "trim_start": st_s,
            "trim_end": en_s,
            "volume": clip_vol,
            "zoom": round(max(1.0, min(1.08, float(ch.get("zoom") or 1.0))), 2),
            "speed": 1.0,
            "fade_out": 1.6 if idx == len(chapters) - 1 else (0.04 if str(ch.get("transition_in") or "") == "none" and idx > 0 else 0.20),
            "transition_in": "none" if idx == 0 else str(ch.get("transition_in") or "dissolve"),
            "transition_duration": float(ch.get("transition_duration") or 0.65),
            "sfx": str(ch.get("sfx") or "none"),
            "role": str(ch.get("role") or ("sot" if keep_orig else "battle")),
            "callout": str(ch.get("callout") or "")[:12],
        })
        if keep_orig and isinstance(ch.get("live_captions"), list):
            for lc in ch["live_captions"]:
                if not isinstance(lc, dict) or not str(lc.get("text") or "").strip():
                    continue
                ls = max(0.0, min(eff_d - 0.2, float(lc.get("offset_s") or 0.0)))
                le = max(ls + 0.3, min(eff_d, float(lc.get("end_s") or (ls + 2.5))))
                subtitles.append({
                    "id": f"sub_{len(subtitles) + 1}",
                    "start": round(cursor_t + ls, 3),
                    "end": round(cursor_t + le, 3),
                    "text": str(lc["text"]).strip(),
                })
        elif narr:
            for cue in _split_tts_words_to_cues(ch_words, cursor_t, narr, eff_d):
                subtitles.append({"id": f"sub_{len(subtitles) + 1}", **cue})
        cursor_t += eff_d

    # 将各章 TTS 合并为严格与画面时长对齐的连续旁白音轨（无 TTS 章节自动补静音）
    merged_tts: Optional[Path] = None
    if any(p is not None for p, _ in tts_slots):
        from console.ffmpeg_utils import find_ffmpeg
        import subprocess
        ff = find_ffmpeg()
        if ff:
            merged_tts = run_dir / "recap_narrator.m4a"
            inputs: List[str] = []
            fc: List[str] = []
            in_idx = 0
            for i, (tp, slot_d) in enumerate(tts_slots):
                if tp is not None:
                    inputs.extend(["-i", str(tp)])
                    fc.append(f"[{in_idx}:a]aresample=44100,aformat=sample_fmts=fltp:channel_layouts=stereo,apad=whole_dur={slot_d:.3f},atrim=0:{slot_d:.3f}[a{i}]")
                    in_idx += 1
                else:
                    fc.append(f"anullsrc=r=44100:cl=stereo:d={slot_d:.3f}[a{i}]")
            concat_in = "".join(f"[a{i}]" for i in range(len(tts_slots)))
            fc.append(f"{concat_in}concat=n={len(tts_slots)}:v=0:a=1,loudnorm=I=-15:TP=-1.5:LRA=7[aout]")
            subprocess.run(
                [ff, "-y", "-hide_banner", "-loglevel", "error", *inputs, "-filter_complex", ";".join(fc), "-map", "[aout]", "-c:a", "aac", "-b:a", "192k", str(merged_tts)],
                check=False, timeout=120,
            )
            if not merged_tts.is_file() or merged_tts.stat().st_size < 1024:
                merged_tts = None

    # 生成柔和舒缓的垫底氛围 BGM（温暖和弦铺底，消除多段切镜底噪断层，不喧宾夺主）
    ambient_bgm: Optional[Path] = None
    try:
        import math
        import struct
        import wave
        sr = 22050
        bgm_dur = max(10.0, cursor_t + 2.0)
        bgm_wav = run_dir / "recap_ambient_bgm.wav"
        chords = [
            (261.63, 329.63, 392.00, 493.88),  # Cmaj7
            (220.00, 261.63, 329.63, 392.00),  # Am7
            (174.61, 220.00, 261.63, 329.63),  # Fmaj7
            (196.00, 246.94, 293.66, 392.00),  # G6
        ]
        bar_s = 4.0
        n_total = int(bgm_dur * sr)
        with wave.open(str(bgm_wav), "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(sr)
            chunk = bytearray()
            for i in range(n_total):
                t = i / sr
                ci = int(t // bar_s) % len(chords)
                bt = t % bar_s
                env = min(1.0, bt / 0.45) * min(1.0, (bar_s - bt) / 0.65)
                fade = min(1.0, t / 1.5) * min(1.0, max(0.0, (bgm_dur - t) / 2.5))
                val = sum(math.sin(2.0 * math.pi * f * t) for f in chords[ci]) * 0.16 * env * fade
                s16 = max(-32767, min(32767, int(val * 32767)))
                chunk.extend(struct.pack("<h", s16))
                if len(chunk) >= 32768:
                    wf.writeframes(chunk)
                    chunk.clear()
            if chunk:
                wf.writeframes(chunk)
        if bgm_wav.is_file() and bgm_wav.stat().st_size > 1024:
            ambient_bgm = bgm_wav
    except Exception:
        ambient_bgm = None

    edl: Dict[str, Any] = {
        "title": str(plan.get("title") or f"{anchor_name}整晚战果三分钟复盘")[:30],
        "mode": "highlight",
        "platform": "douyin",
        "aspect_ratio": "auto",
        "reframe_mode": "auto",
        "engine": "auto",
        "concat": {"filter": "concat.contrast-pop", "transition": "dissolve", "enhance_voice": False},
        "banner": {
            "enabled": True,
            "title": str(plan.get("title") or f"{anchor_name}整晚战果复盘")[:18],
            "subtitle": str(plan.get("subtitle") or "3分钟速览整晚战局与最终结局")[:22],
            "style": "viral_gold",
        },
        "clips": clips,
        "subtitles": subtitles,
        "bgm": {"enabled": bool(ambient_bgm), "path": str(ambient_bgm) if ambient_bgm else "", "volume": 0.12, "fade_out": 2.5},
        "tts": {"enabled": bool(merged_tts), "path": str(merged_tts) if merged_tts else "", "volume": 1.15, "start": 0.0},
        "outro": plan.get("outro") if isinstance(plan.get("outro"), dict) else {"enabled": False},
    }
    out_mp4 = run_dir / f"{anchor_name}_整晚战果3分钟复盘_1080p.mp4"
    render_res = await asyncio.to_thread(render_edl_project, edl, out_mp4, work_dir=run_dir, quality="master_1080p")
    asset = await ml_mod.save_media_asset_from_file(
        owner_id,
        out_mp4,
        out_mp4.name,
        title=edl["title"],
        tags=["抖音", "整晚复盘", "3分钟短片", anchor_name],
        source="auto_edit",
        source_platform="douyin",
        meta={"room_id": room_id, "segments_used": len(segs), "evening_summary": plan.get("evening_summary", "")},
        max_bytes=ml_mod.MAX_LOCAL_ARCHIVE_VIDEO_BYTES,
    )
    return {
        "ok": True,
        "asset": asset,
        "output_path": str(out_mp4),
        "duration_s": render_res.get("duration_s"),
        "encoder": render_res.get("encoder"),
        "segments_count": len(segs),
        "chapters_count": len(clips),
        "evening_summary": plan.get("evening_summary", ""),
        "elapsed_s": round(time.monotonic() - t0, 2),
    }
