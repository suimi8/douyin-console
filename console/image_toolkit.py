# -*- coding: utf-8 -*-
"""全平台本地图片批处理引擎（Pillow 纯本地实现）。

提供：
- 压缩与体积预估（支持格式转换、最大宽度等比缩放、目标 KB 二分搜索最优质量）
- 单点与满屏平铺水印（支持自定义文字、位置、透明度、旋转角度、颜色与间距）
- 商业级色彩微调（亮度、对比度、饱和度、锐度、色温冷暖）
- 串联流水线（调色 -> 水印 -> 压缩），避免中间多次有损重编码
"""
from __future__ import annotations

import io
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

try:
    from PIL import Image, ImageDraw, ImageEnhance, ImageFont, ImageOps
    HAS_PILLOW = True
    PILLOW_VERSION = getattr(Image, "__version__", "")
except Exception:  # pragma: no cover
    Image = None  # type: ignore[assignment]
    ImageDraw = None  # type: ignore[assignment]
    ImageEnhance = None  # type: ignore[assignment]
    ImageFont = None  # type: ignore[assignment]
    ImageOps = None  # type: ignore[assignment]
    HAS_PILLOW = False
    PILLOW_VERSION = ""

SUPPORTED_FORMATS = ("JPEG", "PNG", "WEBP")
FORMAT_META: Dict[str, Tuple[str, str]] = {
    "JPEG": ("image/jpeg", ".jpg"),
    "PNG": ("image/png", ".png"),
    "WEBP": ("image/webp", ".webp"),
}
WATERMARK_POSITIONS = ("top_left", "top_right", "bottom_left", "bottom_right", "center")

COLOR_GRADE_PRESETS: Dict[str, Dict[str, float]] = {
    "none": {"brightness": 1.0, "contrast": 1.0, "saturation": 1.0, "sharpness": 1.0, "warmth": 0.0},
    "warm_portrait": {"brightness": 1.04, "contrast": 1.06, "saturation": 1.08, "sharpness": 1.08, "warmth": 0.22},
    "cool_tech": {"brightness": 1.0, "contrast": 1.12, "saturation": 0.94, "sharpness": 1.15, "warmth": -0.25},
    "vivid_commerce": {"brightness": 1.05, "contrast": 1.14, "saturation": 1.24, "sharpness": 1.18, "warmth": 0.08},
    "film_matte": {"brightness": 0.98, "contrast": 0.9, "saturation": 0.86, "sharpness": 0.96, "warmth": 0.14},
}


def get_capabilities() -> Dict[str, Any]:
    """返回本机 Pillow 处理能力、支持格式、水印位置与调色预设。"""
    return {
        "pillow_available": HAS_PILLOW,
        "pillow_version": PILLOW_VERSION,
        "supported_formats": list(SUPPORTED_FORMATS),
        "watermark_positions": list(WATERMARK_POSITIONS),
        "presets": COLOR_GRADE_PRESETS,
    }


def _require_pillow() -> None:
    if not HAS_PILLOW or Image is None:
        raise RuntimeError("Pillow (PIL) 未安装，无法执行本地图片处理")


def _norm_format(fmt: str) -> str:
    u = str(fmt or "JPEG").strip().upper()
    if u in ("JPG", "JPEG"):
        return "JPEG"
    if u == "PNG":
        return "PNG"
    if u == "WEBP":
        return "WEBP"
    return "JPEG"


def _load_image(image_bytes: bytes) -> "Image.Image":
    _require_pillow()
    if not image_bytes:
        raise ValueError("图片字节流为空")
    img = Image.open(io.BytesIO(image_bytes))
    img.load()
    try:
        img = ImageOps.exif_transpose(img)
    except Exception:
        pass
    return img


def _encode_image(img: "Image.Image", fmt: str, quality: int = 82) -> Tuple[bytes, str]:
    norm_fmt = _norm_format(fmt)
    q = max(1, min(100, int(quality)))
    out_img = img
    if norm_fmt == "JPEG":
        if out_img.mode in ("RGBA", "LA") or (out_img.mode == "P" and "transparency" in out_img.info):
            rgba = out_img.convert("RGBA")
            bg = Image.new("RGB", rgba.size, (255, 255, 255))
            bg.paste(rgba, mask=rgba.split()[3])
            out_img = bg
        elif out_img.mode != "RGB":
            out_img = out_img.convert("RGB")
    elif norm_fmt == "WEBP":
        if out_img.mode not in ("RGB", "RGBA"):
            out_img = out_img.convert("RGBA" if "A" in out_img.mode else "RGB")
    elif norm_fmt == "PNG":
        if out_img.mode not in ("RGB", "RGBA", "L", "LA", "P"):
            out_img = out_img.convert("RGBA")

    buf = io.BytesIO()
    if norm_fmt == "JPEG":
        out_img.save(buf, format="JPEG", quality=q, optimize=True)
    elif norm_fmt == "WEBP":
        out_img.save(buf, format="WEBP", quality=q, method=4)
    else:
        out_img.save(buf, format="PNG", optimize=True)
    return buf.getvalue(), norm_fmt


def _clamp(val: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, float(val)))


def _grade_image_obj(
    img: "Image.Image",
    *,
    brightness: float = 1.0,
    contrast: float = 1.0,
    saturation: float = 1.0,
    sharpness: float = 1.0,
    warmth: float = 0.0,
) -> "Image.Image":
    has_alpha = img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info)
    alpha = img.convert("RGBA").split()[3] if has_alpha else None
    rgb = img.convert("RGB")

    b = _clamp(brightness, 0.2, 2.5)
    c = _clamp(contrast, 0.2, 2.5)
    s = _clamp(saturation, 0.0, 2.5)
    sh = _clamp(sharpness, 0.0, 3.0)
    w = _clamp(warmth, -1.0, 1.0)

    if abs(b - 1.0) > 1e-3:
        rgb = ImageEnhance.Brightness(rgb).enhance(b)
    if abs(c - 1.0) > 1e-3:
        rgb = ImageEnhance.Contrast(rgb).enhance(c)
    if abs(s - 1.0) > 1e-3:
        rgb = ImageEnhance.Color(rgb).enhance(s)
    if abs(sh - 1.0) > 1e-3:
        rgb = ImageEnhance.Sharpness(rgb).enhance(sh)
    if abs(w) > 1e-3:
        r_ch, g_ch, b_ch = rgb.split()
        r_shift = int(round(w * 28.0))
        b_shift = int(round(-w * 28.0))
        r_lut = [max(0, min(255, i + r_shift)) for i in range(256)]
        b_lut = [max(0, min(255, i + b_shift)) for i in range(256)]
        rgb = Image.merge("RGB", (r_ch.point(r_lut), g_ch, b_ch.point(b_lut)))

    if alpha is not None:
        out = rgb.convert("RGBA")
        out.putalpha(alpha)
        return out
    return rgb


def _parse_hex_color(color: str) -> Tuple[int, int, int]:
    s = str(color or "#FFFFFF").strip().lstrip("#")
    if len(s) == 3:
        s = "".join(ch * 2 for ch in s)
    if len(s) != 6:
        return (255, 255, 255)
    try:
        return (int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16))
    except ValueError:
        return (255, 255, 255)


def _load_font(font_size: int) -> Any:
    sz = max(10, min(256, int(font_size)))
    candidates = [
        Path("C:/Windows/Fonts/msyh.ttc"),
        Path("C:/Windows/Fonts/simhei.ttf"),
        Path("C:/Windows/Fonts/arial.ttf"),
        Path("/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc"),
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
    ]
    for fp in candidates:
        if fp.is_file():
            try:
                return ImageFont.truetype(str(fp), sz)
            except Exception:
                continue
    try:
        return ImageFont.load_default(size=sz)
    except TypeError:
        return ImageFont.load_default()


def _watermark_image_obj(
    img: "Image.Image",
    *,
    text: str = "",
    position: str = "bottom_right",
    mode: str = "single",
    opacity: float = 0.35,
    font_size: int = 28,
    angle: float = -25.0,
    color: str = "#FFFFFF",
    margin: int = 24,
    tile_gap: int = 180,
) -> "Image.Image":
    wm_text = str(text or "").strip()
    if not wm_text:
        return img

    base_rgba = img.convert("RGBA")
    w, h = base_rgba.size
    font = _load_font(font_size)
    rgb = _parse_hex_color(color)
    alpha_val = int(round(_clamp(opacity, 0.05, 1.0) * 255))
    fill = (rgb[0], rgb[1], rgb[2], alpha_val)

    probe = ImageDraw.Draw(Image.new("RGBA", (1, 1), (0, 0, 0, 0)))
    bbox = probe.textbbox((0, 0), wm_text, font=font)
    tw = max(1, int(bbox[2] - bbox[0]))
    th = max(1, int(bbox[3] - bbox[1]))
    pad = 8
    stamp = Image.new("RGBA", (tw + pad * 2, th + pad * 2), (0, 0, 0, 0))
    ImageDraw.Draw(stamp).text((pad - bbox[0], pad - bbox[1]), wm_text, font=font, fill=fill)

    norm_mode = "tile" if str(mode or "single").strip().lower() == "tile" else "single"
    ang = _clamp(angle, -180.0, 180.0)
    if abs(ang) > 0.5:
        stamp = stamp.rotate(ang, expand=True, resample=Image.Resampling.BICUBIC)
    sw, sh = stamp.size
    overlay = Image.new("RGBA", (w, h), (0, 0, 0, 0))

    if norm_mode == "tile":
        gap = max(24, min(1200, int(tile_gap)))
        step_x = max(sw + gap, 40)
        step_y = max(sh + gap, 40)
        row_idx = 0
        y = -sh
        while y < h + sh:
            x_offset = (step_x // 2) if (row_idx % 2 == 1) else 0
            x = -sw - x_offset
            while x < w + sw:
                overlay.alpha_composite(stamp, (x, y))
                x += step_x
            y += step_y
            row_idx += 1
    else:
        m = max(0, min(max(w, h) // 2, int(margin)))
        pos = str(position or "bottom_right").strip().lower()
        if pos == "top_left":
            xy = (m, m)
        elif pos == "top_right":
            xy = (max(0, w - sw - m), m)
        elif pos == "bottom_left":
            xy = (m, max(0, h - sh - m))
        elif pos == "center":
            xy = ((w - sw) // 2, (h - sh) // 2)
        else:
            xy = (max(0, w - sw - m), max(0, h - sh - m))
        overlay.alpha_composite(stamp, xy)

    return Image.alpha_composite(base_rgba, overlay)


def _compress_image_obj(
    img: "Image.Image",
    orig_bytes: int,
    *,
    format: str = "JPEG",
    quality: int = 82,
    max_width: int = 0,
    target_kb: int = 0,
) -> Dict[str, Any]:
    work = img
    mw = int(max_width or 0)
    if mw > 0 and work.width > mw:
        new_h = max(1, int(round(work.height * (mw / float(work.width)))))
        work = work.resize((mw, new_h), Image.Resampling.LANCZOS)

    norm_fmt = _norm_format(format)
    q_init = max(1, min(100, int(quality or 82)))
    tkb = int(target_kb or 0)

    if tkb > 0 and norm_fmt in ("JPEG", "WEBP"):
        target_bytes = tkb * 1024
        lo, hi = 30, 95
        best_bytes: Optional[bytes] = None
        best_q = lo
        while lo <= hi:
            mid = (lo + hi) // 2
            cand_bytes, _ = _encode_image(work, norm_fmt, mid)
            if len(cand_bytes) <= target_bytes:
                best_bytes = cand_bytes
                best_q = mid
                lo = mid + 1
            else:
                hi = mid - 1
        if best_bytes is None:
            best_bytes, _ = _encode_image(work, norm_fmt, 30)
            best_q = 30
        out_bytes = best_bytes
        q_used = best_q
    else:
        out_bytes, norm_fmt = _encode_image(work, norm_fmt, q_init)
        q_used = q_init if norm_fmt in ("JPEG", "WEBP") else 100

    mime, ext = FORMAT_META.get(norm_fmt, ("image/jpeg", ".jpg"))
    out_len = len(out_bytes)
    ratio = round(out_len / max(1, int(orig_bytes)), 4)
    return {
        "bytes": out_bytes,
        "format": norm_fmt,
        "mime": mime,
        "ext": ext,
        "width": work.width,
        "height": work.height,
        "orig_bytes": int(orig_bytes),
        "out_bytes": out_len,
        "ratio": ratio,
        "quality_used": q_used,
    }


def estimate_and_compress(
    image_bytes: bytes,
    *,
    format: str = "JPEG",
    quality: int = 82,
    max_width: int = 0,
    target_kb: int = 0,
) -> Dict[str, Any]:
    """压缩图片并预估输出体积；当 ``target_kb > 0`` 时在 30..95 质量区间二分逼近目标体积。"""
    img = _load_image(image_bytes)
    return _compress_image_obj(
        img,
        len(image_bytes),
        format=format,
        quality=quality,
        max_width=max_width,
        target_kb=target_kb,
    )


def apply_watermark(
    image_bytes: bytes,
    *,
    text: str = "",
    position: str = "bottom_right",
    mode: str = "single",
    opacity: float = 0.35,
    font_size: int = 28,
    angle: float = -25.0,
    color: str = "#FFFFFF",
    margin: int = 24,
    tile_gap: int = 180,
    output_format: str = "PNG",
) -> Dict[str, Any]:
    """叠加单点或全图平铺文字水印，返回处理后的图片字节与尺寸信息。"""
    img = _load_image(image_bytes)
    marked = _watermark_image_obj(
        img,
        text=text,
        position=position,
        mode=mode,
        opacity=opacity,
        font_size=font_size,
        angle=angle,
        color=color,
        margin=margin,
        tile_gap=tile_gap,
    )
    out_bytes, norm_fmt = _encode_image(marked, output_format, quality=92)
    mime, ext = FORMAT_META.get(norm_fmt, ("image/png", ".png"))
    return {
        "bytes": out_bytes,
        "format": norm_fmt,
        "mime": mime,
        "ext": ext,
        "width": marked.width,
        "height": marked.height,
        "orig_bytes": len(image_bytes),
        "out_bytes": len(out_bytes),
    }


def apply_color_grade(
    image_bytes: bytes,
    *,
    brightness: float = 1.0,
    contrast: float = 1.0,
    saturation: float = 1.0,
    sharpness: float = 1.0,
    warmth: float = 0.0,
    output_format: str = "PNG",
) -> Dict[str, Any]:
    """对图片应用亮度、对比度、饱和度、锐度与冷暖色温调整。"""
    img = _load_image(image_bytes)
    graded = _grade_image_obj(
        img,
        brightness=brightness,
        contrast=contrast,
        saturation=saturation,
        sharpness=sharpness,
        warmth=warmth,
    )
    out_bytes, norm_fmt = _encode_image(graded, output_format, quality=92)
    mime, ext = FORMAT_META.get(norm_fmt, ("image/png", ".png"))
    return {
        "bytes": out_bytes,
        "format": norm_fmt,
        "mime": mime,
        "ext": ext,
        "width": graded.width,
        "height": graded.height,
        "orig_bytes": len(image_bytes),
        "out_bytes": len(out_bytes),
    }


def process_pipeline(
    image_bytes: bytes,
    *,
    grade: Optional[Dict[str, Any]] = None,
    watermark: Optional[Dict[str, Any]] = None,
    compress: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """按 调色 -> 水印 -> 压缩 顺序执行单次无损中间态流水线。"""
    orig_len = len(image_bytes)
    img = _load_image(image_bytes)
    if grade:
        img = _grade_image_obj(
            img,
            brightness=float(grade.get("brightness", 1.0)),
            contrast=float(grade.get("contrast", 1.0)),
            saturation=float(grade.get("saturation", 1.0)),
            sharpness=float(grade.get("sharpness", 1.0)),
            warmth=float(grade.get("warmth", 0.0)),
        )
    if watermark and str(watermark.get("text") or "").strip():
        img = _watermark_image_obj(
            img,
            text=str(watermark.get("text") or ""),
            position=str(watermark.get("position") or "bottom_right"),
            mode=str(watermark.get("mode") or "single"),
            opacity=float(watermark.get("opacity", 0.35)),
            font_size=int(watermark.get("font_size", 28)),
            angle=float(watermark.get("angle", -25.0)),
            color=str(watermark.get("color") or "#FFFFFF"),
            margin=int(watermark.get("margin", 24)),
            tile_gap=int(watermark.get("tile_gap", 180)),
        )
    c = compress or {}
    return _compress_image_obj(
        img,
        orig_len,
        format=str(c.get("format") or "JPEG"),
        quality=int(c.get("quality", 82)),
        max_width=int(c.get("max_width", 0)),
        target_kb=int(c.get("target_kb", 0)),
    )
