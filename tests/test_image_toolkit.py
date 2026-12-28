# -*- coding: utf-8 -*-
"""Unit tests for global Image Toolkit engine, plugin manifest, and AST security."""
from __future__ import annotations

import io
import json
from pathlib import Path

from PIL import Image, ImageDraw

from console import image_toolkit as it_mod
from console import plugin_manifest as pm_mod
from console import plugin_market as market_mod

REPO_ROOT = Path(__file__).resolve().parent.parent


def _make_sample_png(width: int = 480, height: int = 320) -> bytes:
    """Create a colorful textured image so JPEG/WEBP compression has realistic entropy."""
    img = Image.new("RGB", (width, height), (80, 120, 160))
    draw = ImageDraw.Draw(img)
    for y in range(0, height, 8):
        for x in range(0, width, 8):
            r = (x * 3 + y * 5) % 256
            g = (x * 7 + y * 2) % 256
            b = (x * 11 + y * 13) % 256
            draw.rectangle((x, y, x + 7, y + 7), fill=(r, g, b))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def test_capabilities():
    caps = it_mod.get_capabilities()
    assert caps["pillow_available"] is True
    assert "JPEG" in caps["supported_formats"]
    assert "WEBP" in caps["supported_formats"]
    assert "PNG" in caps["supported_formats"]
    assert "warm_portrait" in caps["presets"]


def test_estimate_and_compress_and_target_kb():
    raw = _make_sample_png(640, 420)
    res_std = it_mod.estimate_and_compress(raw, format="JPEG", quality=85, max_width=320)
    assert res_std["format"] == "JPEG"
    assert res_std["width"] == 320
    assert res_std["height"] == 210
    assert res_std["out_bytes"] == len(res_std["bytes"])
    assert res_std["orig_bytes"] == len(raw)
    assert res_std["quality_used"] == 85

    # Binary search target_kb: target 12 KB
    res_target = it_mod.estimate_and_compress(raw, format="JPEG", target_kb=12)
    assert 30 <= res_target["quality_used"] <= 95
    assert res_target["out_bytes"] <= 12 * 1024 or res_target["quality_used"] == 30

    # WEBP output
    res_webp = it_mod.estimate_and_compress(raw, format="WEBP", quality=75)
    assert res_webp["format"] == "WEBP"
    assert res_webp["mime"] == "image/webp"
    assert res_webp["out_bytes"] > 0


def test_watermark_single_and_tile():
    raw = _make_sample_png(320, 240)
    single = it_mod.apply_watermark(
        raw,
        text="BrandDemo",
        mode="single",
        position="bottom_right",
        opacity=0.6,
        font_size=24,
        angle=0,
        color="#FFFFFF",
    )
    assert single["width"] == 320
    assert single["height"] == 240
    assert single["bytes"] != raw

    tiled = it_mod.apply_watermark(
        raw,
        text="CONFIDENTIAL",
        mode="tile",
        opacity=0.45,
        font_size=20,
        angle=-30,
        color="#FFDD00",
        tile_gap=90,
    )
    assert tiled["width"] == 320
    assert tiled["height"] == 240
    assert tiled["bytes"] != single["bytes"]


def test_color_grade_warmth_and_enhancements():
    img = Image.new("RGB", (64, 64), (100, 100, 100))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    raw = buf.getvalue()

    warm = it_mod.apply_color_grade(
        raw,
        brightness=1.1,
        contrast=1.05,
        saturation=1.2,
        sharpness=1.1,
        warmth=0.5,
    )
    out_img = Image.open(io.BytesIO(warm["bytes"])).convert("RGB")
    r, g, b = out_img.getpixel((32, 32))
    assert r > g > b, f"Expected warm R>G>B, got {(r, g, b)}"

    cool = it_mod.apply_color_grade(raw, warmth=-0.5)
    cool_img = Image.open(io.BytesIO(cool["bytes"])).convert("RGB")
    cr, cg, cb = cool_img.getpixel((32, 32))
    assert cb > cg > cr, f"Expected cool B>G>R, got {(cr, cg, cb)}"


def test_process_pipeline_full():
    raw = _make_sample_png(500, 300)
    res = it_mod.process_pipeline(
        raw,
        grade={"brightness": 1.05, "contrast": 1.1, "saturation": 1.15, "sharpness": 1.1, "warmth": 0.15},
        watermark={"text": "PipelineTest", "mode": "tile", "opacity": 0.35, "font_size": 22, "angle": -25, "tile_gap": 120},
        compress={"format": "JPEG", "max_width": 400, "target_kb": 18},
    )
    assert res["format"] == "JPEG"
    assert res["width"] == 400
    assert res["height"] == 240
    assert 30 <= res["quality_used"] <= 95
    assert res["out_bytes"] == len(res["bytes"])
    assert res["ratio"] > 0


def test_plugin_ast_scan_and_manifest():
    for folder in ("market", "installed"):
        plug_dir = REPO_ROOT / "console" / "plugins" / folder / "media-image-toolkit"
        if folder == "installed" and not plug_dir.is_dir():
            continue
        plugin_py = plug_dir / "plugin.py"
        manifest_json = plug_dir / "manifest.json"
        assert plugin_py.is_file(), f"Missing {plugin_py}"
        assert manifest_json.is_file(), f"Missing {manifest_json}"

        src = plugin_py.read_text(encoding="utf-8")
        findings = market_mod._scan_single_ast(src, str(plugin_py))
        blocks = [f for f in findings if f.startswith("block:")]
        assert blocks == [], f"AST scan blocked {plugin_py}: {blocks}"

        manifest = json.loads(manifest_json.read_text(encoding="utf-8"))
        validated = pm_mod.validate_manifest(manifest)
        assert validated.ok is True, f"Manifest errors: {validated.errors}"
        assert validated.errors == []
        assert validated.manifest["plugin_id"] == "media.image.toolkit"
        assert validated.manifest["platform"] == "global"
        assert "*" in validated.manifest["platforms"]
