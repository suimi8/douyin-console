# -*- coding: utf-8 -*-
"""V4+ ASS 字幕生成器（UTF-8 BOM + 多平台安全区 + 逐词卡拉 OK 高亮）。"""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

_EMPHASIS_YELLOW = "&H0000E6FF"
_EMPHASIS_RED = "&H00303BFF"


def _apply_keyword_emphasis(text: str, emphasis: Sequence[str], red_words: Sequence[str]) -> str:
    """对字幕中的关键数字/核心结论词注入 ASS 变色与 1.18x/1.22x 放大高亮标签（兼容逐字 {\\kf} 标签）。"""
    out = text
    tag_gap = r"(?:\\N|\{[^}]*\})*"
    for kws, tag in ((red_words, f"{{\\1c{_EMPHASIS_RED}\\fscx122\\fscy122}}"),
                     (emphasis, f"{{\\1c{_EMPHASIS_YELLOW}\\fscx118\\fscy118}}")):
        for kw in sorted({str(k).strip() for k in (kws or ()) if str(k).strip()}, key=len, reverse=True):
            pat = tag_gap.join(re.escape(_escape_ass_text(ch)) for ch in kw)
            if pat:
                out = re.sub(pat, lambda m, t=tag: f"{t}{m.group(0)}{{\\r}}", out)
    return out

from console.ffmpeg_utils import find_cjk_font

# 各平台在 1920px 竖屏高度下的默认底部安全区 MarginV
PLATFORM_SAFE_MARGIN_V: Dict[str, int] = {
    "douyin": 360,
    "xiaohongshu": 300,
    "bilibili": 220,
    "kuaishou": 340,
    "channels": 320,
    "wechat_channels": 320,
    "shipinhao": 320,
    "youtube": 180,
    "global": 300,
    "default": 300,
}

# ASS 颜色格式为 &HAABBGGRR (AA=00 不透明, FF 全透明)
STYLE_PRESETS: Dict[str, Dict[str, Any]] = {
    "viral_yellow": {
        "primary": "&H0000E5FF",      # 亮金黄（卡拉 OK 高亮色）
        "secondary": "&H00FFFFFF",    # 未唱部分纯白
        "outline": "&H00000000",      # 纯黑粗描边
        "back": "&H80000000",         # 半透明阴影
        "bold": -1,
        "border_style": 1,
        "outline_w": 5,
        "shadow": 2,
        "font_size_1080": 66,
    },
    "clean_white": {
        "primary": "&H00FFFFFF",
        "secondary": "&H00CCCCCC",
        "outline": "&H00181818",
        "back": "&H80000000",
        "bold": -1,
        "border_style": 1,
        "outline_w": 4,
        "shadow": 2,
        "font_size_1080": 60,
    },
    "neon_cyan": {
        "primary": "&H00FFF200",      # 亮青色
        "secondary": "&H00FFFFFF",
        "outline": "&H00201000",
        "back": "&H80000000",
        "bold": -1,
        "border_style": 1,
        "outline_w": 5,
        "shadow": 2,
        "font_size_1080": 64,
    },
    "warm_gold": {
        "primary": "&H0033D7FF",
        "secondary": "&H00F2F2F2",
        "outline": "&H00101020",
        "back": "&H88000000",
        "bold": -1,
        "border_style": 1,
        "outline_w": 4,
        "shadow": 3,
        "font_size_1080": 62,
    },
    "minimal_box": {
        "primary": "&H0000E5FF",
        "secondary": "&H00FFFFFF",
        "outline": "&H99000000",
        "back": "&H99000000",
        "bold": 0,
        "border_style": 3,
        "outline_w": 12,
        "shadow": 0,
        "font_size_1080": 56,
    },
}

_TOKEN_RE = re.compile(r"[A-Za-z0-9_']+|\s+|.")


def _default_font_name() -> str:
    if os.name == "nt":
        return "Microsoft YaHei"
    fp = find_cjk_font()
    if fp:
        low = Path(fp).name.lower()
        if "noto" in low:
            return "Noto Sans CJK SC"
        if "zenhei" in low:
            return "WenQuanYi Zen Hei"
        if "microhei" in low:
            return "WenQuanYi Micro Hei"
        if "pingfang" in low:
            return "PingFang SC"
    return "Microsoft YaHei"


def _fmt_ass_time(seconds: float) -> str:
    s = max(0.0, float(seconds or 0.0))
    total_cs = int(round(s * 100.0))
    cs = total_cs % 100
    total_s = total_cs // 100
    sec = total_s % 60
    total_m = total_s // 60
    minute = total_m % 60
    hour = total_m // 60
    return f"{hour}:{minute:02d}:{sec:02d}.{cs:02d}"


def _escape_ass_text(text: str) -> str:
    s = str(text or "")
    s = s.replace("\\", r"\\").replace("{", r"\{").replace("}", r"\}")
    s = s.replace("\r\n", r"\N").replace("\n", r"\N").replace("\r", r"\N")
    return s


def _estimate_word_tokens(text: str, start: float, end: float) -> List[Tuple[str, float, float]]:
    clean = str(text or "").strip()
    if not clean:
        return []
    tokens = [m.group(0) for m in _TOKEN_RE.finditer(clean) if m.group(0)]
    if not tokens:
        return [(clean, start, end)]
    dur = max(0.05, float(end) - float(start))
    weights = [max(0.3, 0.4 if tok.isspace() else float(len(tok))) for tok in tokens]
    total_w = sum(weights) or 1.0
    out: List[Tuple[str, float, float]] = []
    cur = float(start)
    for idx, (tok, w) in enumerate(zip(tokens, weights)):
        if idx == len(tokens) - 1:
            nxt = float(end)
        else:
            nxt = cur + dur * (w / total_w)
        out.append((tok, cur, max(cur + 0.01, nxt)))
        cur = nxt
    return out


_TRAIL_PUNCT = set("，。！？；：、,.!?;:）】》」』”’")


def _visual_units(s: str) -> float:
    total = 0.0
    for ch in s:
        o = ord(ch)
        if ch.isspace():
            total += 0.35
        elif o < 128:
            total += 0.58
        else:
            total += 1.0
    return total


def _wrap_plain_text(text: str, max_units: float) -> str:
    if max_units <= 0:
        return _escape_ass_text(text)
    out_lines: List[str] = []
    for raw_line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        cur = ""
        cur_u = 0.0
        for ch in raw_line:
            u = _visual_units(ch)
            if cur and (cur_u + u > max_units) and (ch not in _TRAIL_PUNCT):
                out_lines.append(cur)
                cur = ch
                cur_u = u
            else:
                cur += ch
                cur_u += u
        if cur:
            out_lines.append(cur)
    return r"\N".join(_escape_ass_text(line) for line in out_lines)


def _build_dialogue_body(
    seg: Dict[str, Any],
    start: float,
    end: float,
    *,
    word_highlight: bool,
    karaoke: bool,
    highlight_color: str,
    max_line_units: float = 13.0,
) -> str:
    text = str(seg.get("text") or "").strip()
    raw_words = seg.get("words")
    words_list: List[Tuple[str, float, float]] = []

    if isinstance(raw_words, list) and raw_words:
        for item in raw_words:
            if not isinstance(item, dict):
                continue
            w_txt = str(item.get("word") or item.get("text") or "")
            if not w_txt:
                continue
            try:
                ws = float(item.get("start", start))
                we = float(item.get("end", ws + 0.1))
            except (TypeError, ValueError):
                ws, we = start, start + 0.1
            words_list.append((w_txt, ws, max(ws + 0.01, we)))

    if not text and words_list:
        text = "".join(w[0] for w in words_list).strip()
    if not text:
        return ""

    if not word_highlight and not karaoke:
        return _wrap_plain_text(text, max_line_units)

    if not words_list:
        words_list = _estimate_word_tokens(text, start, end)

    # 将超长单 token 细分为单字/词段，避免任意长词突破左右边界
    split_words: List[Tuple[str, float, float]] = []
    for w_txt, ws, we in words_list:
        if _visual_units(w_txt) > max_line_units * 0.65 and len(w_txt) > 2:
            split_words.extend(_estimate_word_tokens(w_txt, ws, we))
        else:
            split_words.append((w_txt, ws, we))

    parts: List[str] = []
    cursor = float(start)
    line_u = 0.0
    for w_txt, ws, we in split_words:
        tok_u = _visual_units(w_txt)
        is_trail = len(w_txt.strip()) == 1 and w_txt.strip() in _TRAIL_PUNCT
        if line_u > 0.0 and (line_u + tok_u > max_line_units) and not is_trail:
            parts.append(r"\N")
            line_u = 0.0
        gap_cs = int(round((ws - cursor) * 100.0))
        if gap_cs > 2:
            parts.append(f"{{\\k{gap_cs}}}")
        dur_cs = max(1, int(round((we - ws) * 100.0)))
        esc = _escape_ass_text(w_txt)
        if karaoke:
            parts.append(f"{{\\kf{dur_cs}}}{esc}")
        else:
            parts.append(f"{{\\1c{highlight_color}\\kf{dur_cs}}}{esc}")
        line_u += tok_u
        cursor = max(cursor, we)

    return "".join(parts)


def generate_ass_file(
    subtitles: Sequence[Dict[str, Any]],
    output_path: Union[str, Path],
    platform: str = "douyin",
    width: int = 1080,
    height: int = 1920,
    style: Optional[Union[str, Dict[str, Any]]] = None,
    word_highlight: bool = True,
    karaoke: bool = True,
) -> str:
    """生成带 UTF-8 BOM 的 V4+ ASS 字幕文件，返回输出文件路径字符串。"""
    w = max(120, int(width or 1080))
    h = max(120, int(height or 1920))
    plat = str(platform or "douyin").strip().lower()

    style_cfg: Dict[str, Any] = {}
    preset_name = "viral_yellow"
    if isinstance(style, str) and style.strip():
        preset_name = style.strip().lower()
    elif isinstance(style, dict):
        style_cfg = dict(style)
        if style_cfg.get("preset"):
            preset_name = str(style_cfg["preset"]).strip().lower()
        if "word_highlight" in style_cfg:
            word_highlight = bool(style_cfg["word_highlight"])
        if "karaoke" in style_cfg:
            karaoke = bool(style_cfg["karaoke"])

    preset = dict(STYLE_PRESETS.get(preset_name) or STYLE_PRESETS["viral_yellow"])

    scale_h = h / 1920.0
    scale_w = w / 1080.0
    base_margin_v = PLATFORM_SAFE_MARGIN_V.get(plat, PLATFORM_SAFE_MARGIN_V["default"])
    if h < w:
        # 横屏画布下按比例缩小底部安全区，保持清晰可见且不遮挡主体
        base_margin_v = min(base_margin_v, 140)
    margin_v = int(style_cfg.get("margin_v") or round(base_margin_v * scale_h))
    margin_v = max(20, min(margin_v, max(20, int(h * 0.45))))
    margin_lr = max(28, int(round(84 * scale_w)))

    font_name = str(style_cfg.get("font_name") or _default_font_name()).replace(",", " ")
    font_size = int(
        style_cfg.get("font_size")
        or max(24, int(round(preset["font_size_1080"] * min(scale_w, scale_h))))
    )
    primary = str(style_cfg.get("primary_color") or preset["primary"])
    secondary = str(style_cfg.get("secondary_color") or preset["secondary"])
    outline_col = str(style_cfg.get("outline_color") or preset["outline"])
    back_col = str(style_cfg.get("back_color") or preset["back"])
    bold = int(style_cfg.get("bold", preset["bold"]))
    border_style = int(style_cfg.get("border_style", preset["border_style"]))
    outline_w = max(1, int(round(float(style_cfg.get("outline", preset["outline_w"])) * max(0.5, scale_w))))
    shadow = max(0, int(round(float(style_cfg.get("shadow", preset["shadow"])) * max(0.5, scale_w))))
    alignment = int(style_cfg.get("alignment", 2))
    avail_px = max(120, w - 2 * margin_lr - outline_w * 4)
    max_line_units = max(7.0, avail_px / max(16.0, font_size * 1.12))

    lines: List[str] = [
        "[Script Info]",
        "ScriptType: v4.00+",
        "WrapStyle: 1",
        "ScaledBorderAndShadow: yes",
        "YCbCr Matrix: TV.709",
        f"PlayResX: {w}",
        f"PlayResY: {h}",
        "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, "
        "Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        f"Style: Default,{font_name},{font_size},{primary},{secondary},{outline_col},{back_col},"
        f"{bold},0,0,0,100,100,0,0,{border_style},{outline_w},{shadow},{alignment},"
        f"{margin_lr},{margin_lr},{margin_v},1",
        f"Style: Hook,{font_name},{max(26, int(round(font_size * 1.18)))},&H0018E8FF,&H00FFFFFF,&H000A14A8,&H90000000,"
        f"-1,0,0,0,100,100,1,0,1,{max(3, outline_w + 2)},{shadow + 1},{alignment},"
        f"{margin_lr},{margin_lr},{min(int(h * 0.48), margin_v + int(round(16 * scale_h)))},1",
        "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]

    # 先按时间排序并严格截断重叠区间，杜绝同屏双字幕叠字
    ordered_subs = [
        s for s in (subtitles or [])
        if isinstance(s, dict) and not s.get("deleted") and s.get("enabled") is not False
    ]
    ordered_subs.sort(key=lambda s: float(s.get("start", 0.0) or 0.0))

    for idx_seg, seg in enumerate(ordered_subs):
        try:
            start = max(0.0, float(seg.get("start", 0.0)))
            end = float(seg.get("end", start + 1.0))
        except (TypeError, ValueError):
            continue
        if idx_seg + 1 < len(ordered_subs):
            try:
                nxt_st = max(0.0, float(ordered_subs[idx_seg + 1].get("start", 0.0)))
                if end > nxt_st - 0.02:
                    end = max(start + 0.10, nxt_st - 0.02)
            except (TypeError, ValueError):
                pass
        if end <= start:
            end = start + 0.1
        is_hook = bool(seg.get("is_hook"))
        use_style = "Hook" if is_hook else "Default"
        eff_max_units = max(6.0, max_line_units * 0.84) if is_hook else max_line_units
        body = _build_dialogue_body(
            seg,
            start,
            end,
            word_highlight=word_highlight,
            karaoke=karaoke,
            highlight_color=primary,
            max_line_units=eff_max_units,
        )
        if not body:
            continue
        emp = seg.get("emphasis") or style_cfg.get("emphasis") or ()
        reds = seg.get("red_words") or style_cfg.get("red_words") or ()
        if emp or reds:
            body = _apply_keyword_emphasis(body, emp, reds)
        if is_hook:
            body = r"{\fscx84\fscy84\t(0,110,\fscx108\fscy108)\t(110,200,\fscx100\fscy100)}" + body
        else:
            body = r"{\fscx94\fscy94\t(0,75,\fscx100\fscy100)}" + body
        lines.append(
            f"Dialogue: 0,{_fmt_ass_time(start)},{_fmt_ass_time(end)},{use_style},,0,0,0,,{body}"
        )

    # 服务端无头渲染章节标签支持（左上角平滑淡入，不挡中心与顶部贴片）
    chapters = style_cfg.get("chapters") or ()
    for ch in chapters:
        if not isinstance(ch, dict):
            continue
        c_txt = str(ch.get("text") or "").strip()
        c_st = max(0.0, float(ch.get("start") or 0.0))
        c_en = max(c_st + 0.5, float(ch.get("end") or (c_st + 2.2)))
        if c_txt:
            ch_x = 44 if height > width else 72
            ch_y = int(round(height * 0.305)) if height > width else 148
            ch_fs = 38 if height > width else 44
            ch_body = f"{{\\an7\\pos({ch_x},{ch_y})\\fs{ch_fs}\\b1\\c&H0033E0FF&\\3c&H00000000&\\bord4\\shad2\\fad(180,220)}}" + _escape_ass_text(c_txt)
            lines.append(f"Dialogue: 1,{_fmt_ass_time(c_st)},{_fmt_ass_time(c_en)},Default,,0,0,0,,{ch_body}")

    out_p = Path(output_path)
    out_p.parent.mkdir(parents=True, exist_ok=True)
    content = "\n".join(lines) + "\n"
    # 强制写入 UTF-8 BOM，避免 Windows 下 FFmpeg/libass 中文乱码
    out_p.write_bytes(b"\xef\xbb\xbf" + content.encode("utf-8"))
    return str(out_p)


__all__ = ["generate_ass_file", "PLATFORM_SAFE_MARGIN_V", "STYLE_PRESETS"]
