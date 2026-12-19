# -*- coding: utf-8 -*-
"""Pillow 顶部透明横幅 PNG 渲染器（用于三段式横转竖顶部标题卡片）。"""
from __future__ import annotations

from pathlib import Path
from typing import Dict, List, Optional, Tuple, Union

from PIL import Image, ImageDraw, ImageFont

from console.ffmpeg_utils import find_cjk_font

BANNER_STYLES: Dict[str, Dict[str, Tuple[int, ...]]] = {
    "viral_gold": {
        "grad_top": (34, 24, 14, 236),
        "grad_bottom": (16, 12, 8, 244),
        "border": (255, 204, 51, 255),
        "title": (255, 224, 92, 255),
        "title_stroke": (20, 12, 0, 255),
        "subtitle": (245, 245, 245, 235),
        "accent": (255, 196, 36, 255),
    },
    "crimson_hot": {
        "grad_top": (168, 20, 38, 240),
        "grad_bottom": (96, 10, 22, 246),
        "border": (255, 215, 110, 255),
        "title": (255, 255, 255, 255),
        "title_stroke": (50, 0, 10, 255),
        "subtitle": (255, 230, 170, 240),
        "accent": (255, 210, 90, 255),
    },
    "cyber_blue": {
        "grad_top": (14, 34, 68, 236),
        "grad_bottom": (8, 16, 38, 244),
        "border": (56, 224, 255, 255),
        "title": (230, 252, 255, 255),
        "title_stroke": (4, 18, 40, 255),
        "subtitle": (150, 228, 255, 235),
        "accent": (56, 224, 255, 255),
    },
    "xiaohongshu_pink": {
        "grad_top": (255, 246, 248, 242),
        "grad_bottom": (255, 232, 238, 246),
        "border": (255, 45, 85, 255),
        "title": (38, 20, 28, 255),
        "title_stroke": (255, 255, 255, 220),
        "subtitle": (215, 38, 72, 245),
        "accent": (255, 45, 85, 255),
    },
    "clean_dark": {
        "grad_top": (28, 30, 36, 232),
        "grad_bottom": (16, 18, 22, 242),
        "border": (210, 215, 225, 220),
        "title": (255, 255, 255, 255),
        "title_stroke": (0, 0, 0, 230),
        "subtitle": (200, 208, 220, 230),
        "accent": (255, 255, 255, 200),
    },
}


def _load_font(size: int, font_path: Optional[str]) -> ImageFont.ImageFont:
    sz = max(12, int(size))
    if font_path:
        try:
            return ImageFont.truetype(font_path, sz)
        except Exception:
            pass
    return ImageFont.load_default()


def _measure_text(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.ImageFont) -> Tuple[int, int]:
    bbox = draw.textbbox((0, 0), text, font=font)
    return max(0, int(bbox[2] - bbox[0])), max(0, int(bbox[3] - bbox[1]))


def _wrap_text(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.ImageFont,
    max_width: int,
    max_lines: int = 2,
) -> List[str]:
    raw = str(text or "").strip()
    if not raw:
        return []
    lines: List[str] = []
    for para in raw.splitlines():
        para = para.strip()
        if not para:
            continue
        cur = ""
        for ch in para:
            cand = cur + ch
            tw, _ = _measure_text(draw, cand, font)
            if cur and tw > max_width:
                lines.append(cur)
                cur = ch
                if len(lines) >= max_lines:
                    break
            else:
                cur = cand
        if cur and len(lines) < max_lines:
            lines.append(cur)
        if len(lines) >= max_lines:
            break
    if len(lines) == max_lines and len("".join(lines)) < len(raw.replace("\n", "").strip()):
        last = lines[-1]
        if len(last) > 1:
            lines[-1] = last[:-1] + "…"
    return lines


def _draw_vertical_gradient_rounded_rect(
    canvas: Image.Image,
    box: Tuple[int, int, int, int],
    radius: int,
    top_color: Tuple[int, int, int, int],
    bottom_color: Tuple[int, int, int, int],
    border_color: Tuple[int, int, int, int],
    border_width: int,
) -> None:
    x0, y0, x1, y1 = box
    bw = max(1, x1 - x0)
    bh = max(1, y1 - y0)

    grad = Image.new("RGBA", (bw, bh), (0, 0, 0, 0))
    gdraw = ImageDraw.Draw(grad)
    denom = max(1, bh - 1)
    for y in range(bh):
        t = y / denom
        col = tuple(
            int(round(top_color[i] + (bottom_color[i] - top_color[i]) * t))
            for i in range(4)
        )
        gdraw.line([(0, y), (bw - 1, y)], fill=col)

    mask = Image.new("L", (bw, bh), 0)
    mdraw = ImageDraw.Draw(mask)
    mdraw.rounded_rectangle([(0, 0), (bw - 1, bh - 1)], radius=radius, fill=255)

    layer = Image.new("RGBA", (bw, bh), (0, 0, 0, 0))
    layer.paste(grad, (0, 0), mask)
    canvas.alpha_composite(layer, (x0, y0))

    draw = ImageDraw.Draw(canvas)
    draw.rounded_rectangle(
        [(x0, y0), (x1 - 1, y1 - 1)],
        radius=radius,
        outline=border_color,
        width=max(1, border_width),
    )


def render_top_banner_png(
    title: str,
    output_path: Union[str, Path],
    subtitle: str = "",
    width: int = 1080,
    height: int = 240,
    platform: str = "douyin",
    style: str = "viral_gold",
) -> str:
    """生成带透明背景的顶部圆角横幅 PNG，返回文件路径字符串。"""
    w = max(240, int(width or 1080))
    h = max(80, int(height or 240))
    _ = str(platform or "douyin").strip().lower()

    style_key = str(style or "viral_gold").strip().lower()
    palette = BANNER_STYLES.get(style_key) or BANNER_STYLES["viral_gold"]

    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    pad_x = max(16, int(round(w * 0.055)))
    pad_y = max(10, int(round(h * 0.10)))
    card_box = (pad_x, pad_y, w - pad_x, h - pad_y)
    radius = max(12, int(round(min(w, h) * 0.14)))
    border_w = max(2, int(round(w / 270.0)))

    # 轻微外投影（保留外围透明像素，确保 alpha_min == 0）
    shadow_offset = max(2, int(round(h * 0.025)))
    draw.rounded_rectangle(
        [
            (card_box[0] + shadow_offset, card_box[1] + shadow_offset),
            (card_box[2] + shadow_offset - 1, card_box[3] + shadow_offset - 1),
        ],
        radius=radius,
        fill=(0, 0, 0, 95),
    )

    _draw_vertical_gradient_rounded_rect(
        img,
        card_box,
        radius=radius,
        top_color=palette["grad_top"],
        bottom_color=palette["grad_bottom"],
        border_color=palette["border"],
        border_width=border_w,
    )

    draw = ImageDraw.Draw(img)
    card_w = card_box[2] - card_box[0]
    card_h = card_box[3] - card_box[1]
    inner_max_w = max(80, int(card_w * 0.88))

    font_path = find_cjk_font()
    clean_title = str(title or "").strip() or "AI 自动剪辑"
    clean_sub = str(subtitle or "").strip()

    title_size = max(18, int(round(h * (0.24 if clean_sub else 0.30))))
    sub_size = max(14, int(round(h * 0.14)))

    title_font = _load_font(title_size, font_path)
    title_lines = _wrap_text(draw, clean_title, title_font, inner_max_w, max_lines=2)
    if len(title_lines) > 1 and clean_sub:
        title_size = max(16, int(round(title_size * 0.84)))
        title_font = _load_font(title_size, font_path)
        title_lines = _wrap_text(draw, clean_title, title_font, inner_max_w, max_lines=2)

    sub_font = _load_font(sub_size, font_path)
    sub_lines = _wrap_text(draw, clean_sub, sub_font, inner_max_w, max_lines=1) if clean_sub else []

    line_gap = max(4, int(round(h * 0.04)))
    title_heights = [_measure_text(draw, ln, title_font)[1] for ln in title_lines]
    sub_heights = [_measure_text(draw, ln, sub_font)[1] for ln in sub_lines]

    total_text_h = sum(title_heights) + max(0, len(title_lines) - 1) * line_gap
    if sub_heights:
        total_text_h += int(round(line_gap * 1.4)) + sum(sub_heights)

    cur_y = card_box[1] + max(6, (card_h - total_text_h) // 2)
    stroke_w = max(1, int(round(title_size / 18.0)))

    for ln, lh in zip(title_lines, title_heights):
        tw, _ = _measure_text(draw, ln, title_font)
        tx = (w - tw) // 2
        draw.text(
            (tx, cur_y),
            ln,
            font=title_font,
            fill=palette["title"],
            stroke_width=stroke_w,
            stroke_fill=palette["title_stroke"],
        )
        cur_y += lh + line_gap

    if sub_lines:
        cur_y += int(round(line_gap * 0.4))
        for ln, lh in zip(sub_lines, sub_heights):
            tw, _ = _measure_text(draw, ln, sub_font)
            tx = (w - tw) // 2
            draw.text((tx, cur_y), ln, font=sub_font, fill=palette["subtitle"])
            cur_y += lh + line_gap

    # 左右装饰竖条
    bar_w = max(4, int(round(w * 0.008)))
    bar_h = max(16, int(round(card_h * 0.48)))
    bar_y0 = card_box[1] + (card_h - bar_h) // 2
    draw.rounded_rectangle(
        [(card_box[0] + int(card_w * 0.03), bar_y0), (card_box[0] + int(card_w * 0.03) + bar_w, bar_y0 + bar_h)],
        radius=max(2, bar_w // 2),
        fill=palette["accent"],
    )
    draw.rounded_rectangle(
        [(card_box[2] - int(card_w * 0.03) - bar_w, bar_y0), (card_box[2] - int(card_w * 0.03), bar_y0 + bar_h)],
        radius=max(2, bar_w // 2),
        fill=palette["accent"],
    )

    out_p = Path(output_path)
    out_p.parent.mkdir(parents=True, exist_ok=True)
    img.save(str(out_p), format="PNG")
    return str(out_p)


__all__ = ["render_top_banner_png", "BANNER_STYLES"]
