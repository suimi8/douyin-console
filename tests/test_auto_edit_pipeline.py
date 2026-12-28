# -*- coding: utf-8 -*-
"""AI 自动剪辑工坊 (video.auto.editor) 端到端离线回归测试。

全程使用本机 FFmpeg 动态生成 2 秒 9:16 竖屏 MP4 + 16:9 横屏 MP4 + 独立音频，
零外网依赖、零大模型 Key 依赖，稳定秒跑：
  1. test_ffmpeg_probe_and_encoder_detection:
     验证 probe_media() 精确识别 360x640 竖屏与 640x360 横屏分辨率/时长/音轨，
     且 detect_video_encoders() 至少返回 libx264=True；
  2. test_edl_ass_and_pillow_banner_generation:
     验证 generate_ass_file() 输出带 UTF-8 BOM 的合法 ASS（含平台安全区与逐词高亮标签），
     验证 render_top_banner_png() 输出有效带透明通道 PNG；
  3. test_real_ffmpeg_render_portrait_and_landscape_reframe:
     调用 render_edl_project() 实跑 FFmpeg 将 16:9 横屏分别以 blur_bg 与 three_stage
     渲染为目标 9:16 竖屏 MP4，验证分辨率精确、音画轨道完整、无残余 *.part.mp4；
  4. test_api_auto_edit_tenant_isolation_and_crud:
     使用 FastAPI TestClient 验证 /api/auto_edit/capabilities、/api/auto_edit/projects
     CRUD 跨租户严格隔离，以及官方插件 video.auto.editor 静态安全审计通过。
"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import dataclasses
import importlib
import inspect
import json
from pathlib import Path
import pkgutil
import re
import shutil
import subprocess
from typing import Any, Callable, Dict, List, Optional, Tuple

from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image
import pytest

from console import accounts as acc_mod
from console import auth as auth_mod
from console import media_library as ml_mod
from console import store as store_mod
from console.platforms import get_platform_registry
from console.plugin_manifest import validate_manifest
from console.plugin_market import PluginMarket
from console.settings import Settings

REPO_ROOT = Path(__file__).resolve().parent.parent
MARKET_ROOT = REPO_ROOT / "console" / "plugins" / "market"
INSTALLED_ROOT = REPO_ROOT / "console" / "plugins" / "installed"
PLUGIN_SLUG = "video-auto-editor"
PLUGIN_ID = "video.auto.editor"


# =====================================================================
# 模块与符号定位助手（兼容单模块与 console.auto_edit 子包组织形式）
# =====================================================================

_CANDIDATE_MODULES = (
    "console.auto_edit",
    "console.auto_edit.ffmpeg_engine",
    "console.auto_edit.ffmpeg",
    "console.auto_edit.engine",
    "console.auto_edit.renderer",
    "console.auto_edit.render",
    "console.auto_edit.edl",
    "console.auto_edit.subtitles",
    "console.auto_edit.ass_builder",
    "console.auto_edit.banner",
    "console.auto_edit.overlay",
    "console.auto_edit.service",
    "console.auto_edit_engine",
    "console.video_auto_edit",
)


def _iter_auto_edit_modules() -> List[Any]:
    loaded: List[Any] = []
    seen = set()

    def _try_import(mod_name: str) -> Optional[Any]:
        if mod_name in seen:
            return None
        seen.add(mod_name)
        try:
            mod = importlib.import_module(mod_name)
        except ModuleNotFoundError:
            return None
        loaded.append(mod)
        return mod

    pkg = _try_import("console.auto_edit")
    if pkg is not None and hasattr(pkg, "__path__"):
        for info in pkgutil.iter_modules(pkg.__path__, prefix="console.auto_edit."):
            _try_import(info.name)

    for name in _CANDIDATE_MODULES:
        _try_import(name)

    return loaded


def _require_symbol(name: str) -> Callable[..., Any]:
    for mod in _iter_auto_edit_modules():
        fn = getattr(mod, name, None)
        if callable(fn):
            return fn
    raise AssertionError(f"未能从 console.auto_edit 相关模块找到可调用符号: {name!r}")


def _run_maybe_async(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    res = fn(*args, **kwargs)
    if inspect.isawaitable(res):
        return asyncio.run(res)
    return res


def _as_dict(obj: Any) -> Dict[str, Any]:
    if isinstance(obj, dict):
        return obj
    if hasattr(obj, "model_dump") and callable(obj.model_dump):
        return dict(obj.model_dump())
    if hasattr(obj, "dict") and callable(obj.dict):
        return dict(obj.dict())
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return dataclasses.asdict(obj)
    if hasattr(obj, "__dict__"):
        return dict(vars(obj))
    raise TypeError(f"无法将对象转换为字典: {type(obj)!r}")


def _extract_probe_fields(raw: Any) -> Tuple[int, int, float, bool]:
    info = _as_dict(raw)
    width = int(info.get("width") or 0)
    height = int(info.get("height") or 0)
    duration = float(info.get("duration") or info.get("duration_sec") or 0.0)
    has_audio = bool(
        info.get("has_audio")
        or info.get("audio_codec")
        or info.get("audio_stream")
        or info.get("audio_sample_rate")
        or info.get("audio_channels")
    )
    return width, height, duration, has_audio


# =====================================================================
# 本机 FFmpeg 动态生成的 2 秒测试素材（零外网、跨用例复用）
# =====================================================================

@pytest.fixture(scope="module")
def sample_media(tmp_path_factory: pytest.TempPathFactory) -> Dict[str, Path]:
    ffmpeg = shutil.which("ffmpeg")
    ffprobe = shutil.which("ffprobe")
    if not ffmpeg or not ffprobe:
        pytest.skip("本机未安装 ffmpeg/ffprobe，跳过真实视频渲染回归测试")

    media_dir = tmp_path_factory.mktemp("auto_edit_media")
    portrait = media_dir / "portrait_360x640.mp4"
    landscape = media_dir / "landscape_640x360.mp4"
    audio = media_dir / "tone_2s.wav"

    subprocess.run(
        [
            ffmpeg,
            "-y",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=360x640:rate=25:duration=2",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:sample_rate=44100:duration=2",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            "96k",
            "-shortest",
            str(portrait),
        ],
        check=True,
        capture_output=True,
    )

    subprocess.run(
        [
            ffmpeg,
            "-y",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=640x360:rate=25:duration=2",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=660:sample_rate=44100:duration=2",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            "96k",
            "-shortest",
            str(landscape),
        ],
        check=True,
        capture_output=True,
    )

    subprocess.run(
        [
            ffmpeg,
            "-y",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=523:sample_rate=44100:duration=2",
            str(audio),
        ],
        check=True,
        capture_output=True,
    )

    return {"portrait": portrait, "landscape": landscape, "audio": audio}


# =====================================================================
# 1. FFmpeg 媒体探测与硬件/软件编码器检测
# =====================================================================

def test_ffmpeg_probe_and_encoder_detection(sample_media: Dict[str, Path]) -> None:
    probe_media = _require_symbol("probe_media")
    detect_video_encoders = _require_symbol("detect_video_encoders")

    p_info = _run_maybe_async(probe_media, str(sample_media["portrait"]))
    pw, ph, pdur, p_audio = _extract_probe_fields(p_info)
    assert pw == 360, f"竖屏宽度识别异常: {p_info}"
    assert ph == 640, f"竖屏高度识别异常: {p_info}"
    assert 1.5 <= pdur <= 2.6, f"竖屏时长识别异常: {pdur}"
    assert p_audio is True, f"竖屏音轨未被探测: {p_info}"

    l_info = _run_maybe_async(probe_media, str(sample_media["landscape"]))
    lw, lh, ldur, l_audio = _extract_probe_fields(l_info)
    assert lw == 640, f"横屏宽度识别异常: {l_info}"
    assert lh == 360, f"横屏高度识别异常: {l_info}"
    assert 1.5 <= ldur <= 2.6, f"横屏时长识别异常: {ldur}"
    assert l_audio is True, f"横屏音轨未被探测: {l_info}"

    enc_raw = _run_maybe_async(detect_video_encoders)
    enc = _as_dict(enc_raw)
    nested = enc.get("encoders") if isinstance(enc.get("encoders"), dict) else {}
    available_list = enc.get("available") if isinstance(enc.get("available"), (list, tuple, set)) else ()
    has_x264 = bool(
        enc.get("libx264") is True
        or nested.get("libx264") is True
        or "libx264" in available_list
    )
    assert has_x264 is True, f"detect_video_encoders() 必须检测到 libx264=True，实际返回: {enc_raw}"


# =====================================================================
# 2. EDL ASS 字幕（UTF-8 BOM + 平台安全区 + 逐词高亮）与 Pillow 顶部横幅透明 PNG
# =====================================================================

def _call_generate_ass(fn: Callable[..., Any], out_path: Path) -> Path:
    segments = [
        {
            "start": 0.0,
            "end": 1.0,
            "text": "欢迎体验自动剪辑",
            "words": [
                {"word": "欢迎", "text": "欢迎", "start": 0.0, "end": 0.25},
                {"word": "体验", "text": "体验", "start": 0.25, "end": 0.50},
                {"word": "自动", "text": "自动", "start": 0.50, "end": 0.75},
                {"word": "剪辑", "text": "剪辑", "start": 0.75, "end": 1.00},
            ],
        },
        {
            "start": 1.0,
            "end": 2.0,
            "text": "抖音爆款逐词高亮",
            "words": [
                {"word": "抖音", "text": "抖音", "start": 1.0, "end": 1.3},
                {"word": "爆款", "text": "爆款", "start": 1.3, "end": 1.6},
                {"word": "逐词", "text": "逐词", "start": 1.6, "end": 1.8},
                {"word": "高亮", "text": "高亮", "start": 1.8, "end": 2.0},
            ],
        },
    ]

    sig = inspect.signature(fn)
    params = sig.parameters
    kwargs: Dict[str, Any] = {}

    for k in ("subtitles", "segments", "captions", "items", "cues"):
        if k in params:
            kwargs[k] = segments
            break

    for k in ("output_path", "out_path", "ass_path", "path", "dest", "target_path"):
        if k in params:
            kwargs[k] = str(out_path)
            break

    if "platform" in params:
        kwargs["platform"] = "douyin"
    if "width" in params:
        kwargs["width"] = 1080
    if "height" in params:
        kwargs["height"] = 1920
    if "play_res_x" in params:
        kwargs["play_res_x"] = 1080
    if "play_res_y" in params:
        kwargs["play_res_y"] = 1920
    if "style" in params:
        kwargs["style"] = {"preset": "viral_yellow", "word_highlight": True, "karaoke": True}
    if "subtitle_style" in params:
        kwargs["subtitle_style"] = {"preset": "viral_yellow", "word_highlight": True, "karaoke": True}
    if "word_highlight" in params:
        kwargs["word_highlight"] = True
    if "karaoke" in params:
        kwargs["karaoke"] = True

    if kwargs:
        res = _run_maybe_async(fn, **kwargs)
    else:
        res = _run_maybe_async(fn, segments, str(out_path))

    if isinstance(res, (str, Path)) and Path(res).is_file():
        return Path(res)
    return out_path


def _call_render_banner(fn: Callable[..., Any], out_path: Path) -> Path:
    sig = inspect.signature(fn)
    params = sig.parameters
    kwargs: Dict[str, Any] = {}

    for k in ("title", "text", "headline", "main_text"):
        if k in params:
            kwargs[k] = "AI 自动剪辑 · 爆款测试横幅"
            break
    for k in ("subtitle", "sub_text", "badge"):
        if k in params:
            kwargs[k] = "全平台安全区适配"
            break
    for k in ("output_path", "out_path", "png_path", "path", "dest"):
        if k in params:
            kwargs[k] = str(out_path)
            break
    if "width" in params:
        kwargs["width"] = 1080
    if "height" in params:
        kwargs["height"] = 240
    if "canvas_width" in params:
        kwargs["canvas_width"] = 1080
    if "canvas_height" in params:
        kwargs["canvas_height"] = 1920
    if "platform" in params:
        kwargs["platform"] = "douyin"
    if "style" in params:
        kwargs["style"] = "viral_gold"

    if kwargs:
        res = _run_maybe_async(fn, **kwargs)
    else:
        res = _run_maybe_async(fn, "AI 自动剪辑 · 爆款测试横幅", str(out_path))

    if isinstance(res, (bytes, bytearray)):
        out_path.write_bytes(bytes(res))
        return out_path
    if isinstance(res, (str, Path)) and Path(res).is_file():
        return Path(res)
    return out_path


def test_edl_ass_and_pillow_banner_generation(tmp_path: Path) -> None:
    generate_ass_file = _require_symbol("generate_ass_file")
    render_top_banner_png = _require_symbol("render_top_banner_png")

    # 1) 验证 ASS 生成：UTF-8 BOM + 合法结构 + 平台安全区 + 逐词高亮标签
    ass_path = _call_generate_ass(generate_ass_file, tmp_path / "test_subtitles.ass")
    assert ass_path.is_file(), f"ASS 文件未生成: {ass_path}"

    raw_bytes = ass_path.read_bytes()
    assert raw_bytes.startswith(b"\xef\xbb\xbf"), "ASS 文件必须携带 UTF-8 BOM 以避免 Windows FFmpeg/libass 中文乱码"

    text = raw_bytes.decode("utf-8-sig")
    assert "[Script Info]" in text
    assert "[V4+ Styles]" in text
    assert "[Events]" in text
    assert "Dialogue:" in text
    assert "PlayResX:" in text and "PlayResY:" in text

    # 验证平台安全区（Style MarginV > 0 或显式安全区定位）
    style_lines = [ln for ln in text.splitlines() if ln.startswith("Style:")]
    assert style_lines, "ASS 缺少 Style 定义"
    has_safe_margin = False
    for ln in style_lines:
        cols = [c.strip() for c in ln.split(",")]
        # 标准 V4+ Style 最后几列含 MarginL, MarginR, MarginV, Encoding
        if len(cols) >= 22:
            try:
                margin_v = int(float(cols[21]))
                if margin_v > 0:
                    has_safe_margin = True
            except ValueError:
                pass
    if not has_safe_margin:
        has_safe_margin = bool(re.search(r"\\pos\(", text))
    assert has_safe_margin, f"ASS 未体现平台安全区 MarginV/pos 定位:\n{text}"

    # 验证逐词高亮 ASS 覆写标签（卡拉 OK \k/\kf/\ko/\K 或颜色覆写 \c&H / \1c&H / \t(）
    has_word_highlight = bool(re.search(r"\{\\[^}]*(?:k[fo]?|K|1?c&H|t\()", text))
    assert has_word_highlight, f"ASS 缺少逐词高亮/卡拉 OK 标签:\n{text}"

    # 2) 验证 Pillow 顶部横幅透明 PNG
    banner_path = _call_render_banner(render_top_banner_png, tmp_path / "top_banner.png")
    assert banner_path.is_file(), f"顶部横幅 PNG 未生成: {banner_path}"

    png_bytes = banner_path.read_bytes()
    assert png_bytes.startswith(b"\x89PNG\r\n\x1a\n"), "输出文件不是合法 PNG"

    with Image.open(banner_path) as img:
        assert img.width > 0 and img.height > 0
        assert img.mode in ("RGBA", "LA", "PA"), f"横幅 PNG 必须包含透明通道，实际模式: {img.mode}"
        rgba = img.convert("RGBA")
        alpha_min, alpha_max = rgba.getchannel("A").getextrema()
        assert alpha_min < 255, "横幅 PNG 缺少透明背景像素"
        assert alpha_max > 0, "横幅 PNG 为全透明空图"


# =====================================================================
# 3. 真实 FFmpeg 渲染：横屏转 9:16 竖屏（blur_bg 与 three_stage）
# =====================================================================

def _build_reframe_edl(
    source_path: Path,
    reframe_mode: str,
    target_w: int,
    target_h: int,
) -> Dict[str, Any]:
    return {
        "title": f"AutoEdit Reframe {reframe_mode}",
        "platform": "douyin",
        "width": target_w,
        "height": target_h,
        "fps": 25,
        "aspect_ratio": "9:16",
        "reframe_mode": reframe_mode,
        "landscape_mode": reframe_mode,
        "quality": "proxy" if target_w <= 540 else "high",
        "canvas": {"width": target_w, "height": target_h, "fps": 25},
        "reframe": {"mode": reframe_mode},
        "banner": {
            "enabled": reframe_mode == "three_stage",
            "title": "三段式横转竖测试",
            "subtitle": "AI 自动剪辑工坊",
        },
        "clips": [
            {
                "id": "clip_1",
                "source": str(source_path),
                "path": str(source_path),
                "src": str(source_path),
                "start": 0.0,
                "end": 1.6,
                "trim_start": 0.0,
                "trim_end": 1.6,
                "reframe_mode": reframe_mode,
                "volume": 1.0,
            }
        ],
        "subtitles": [
            {
                "start": 0.1,
                "end": 1.5,
                "text": f"横转竖 {reframe_mode} 实测",
                "words": [
                    {"word": "横转竖", "start": 0.1, "end": 0.6},
                    {"word": reframe_mode, "start": 0.6, "end": 1.1},
                    {"word": "实测", "start": 1.1, "end": 1.5},
                ],
            }
        ],
    }


def _call_render_edl(
    fn: Callable[..., Any],
    edl: Dict[str, Any],
    out_path: Path,
    work_dir: Path,
) -> Path:
    sig = inspect.signature(fn)
    params = sig.parameters
    kwargs: Dict[str, Any] = {}

    for k in ("edl", "project", "spec", "plan", "config"):
        if k in params:
            kwargs[k] = edl
            break
    for k in ("output_path", "out_path", "target_path", "dest"):
        if k in params:
            kwargs[k] = str(out_path)
            break
    for k in ("work_dir", "temp_dir", "workdir", "tmp_dir"):
        if k in params:
            kwargs[k] = str(work_dir)
            break
    if "proxy" in params:
        kwargs["proxy"] = True
    if "quality" in params:
        kwargs["quality"] = "proxy"

    if kwargs:
        res = _run_maybe_async(fn, **kwargs)
    else:
        res = _run_maybe_async(fn, edl, str(out_path))

    if isinstance(res, (str, Path)) and Path(res).is_file():
        return Path(res)
    if isinstance(res, dict):
        for k in ("output_path", "out_path", "path", "file_path"):
            cand = res.get(k)
            if cand and Path(cand).is_file():
                return Path(cand)
    return out_path


@pytest.mark.parametrize("reframe_mode", ["blur_bg", "three_stage"])
def test_real_ffmpeg_render_portrait_and_landscape_reframe(
    sample_media: Dict[str, Path],
    tmp_path: Path,
    reframe_mode: str,
) -> None:
    probe_media = _require_symbol("probe_media")
    render_edl_project = _require_symbol("render_edl_project")

    out_dir = tmp_path / f"render_{reframe_mode}"
    out_dir.mkdir(parents=True, exist_ok=True)
    target_w, target_h = 540, 960
    edl = _build_reframe_edl(sample_media["landscape"], reframe_mode, target_w, target_h)
    expected_out = out_dir / f"output_{reframe_mode}.mp4"

    actual_out = _call_render_edl(render_edl_project, edl, expected_out, out_dir)
    assert actual_out.is_file() and actual_out.stat().st_size > 1024, (
        f"FFmpeg 渲染未生成有效 MP4 ({reframe_mode}): {actual_out}"
    )

    probed = _run_maybe_async(probe_media, str(actual_out))
    w, h, dur, has_audio = _extract_probe_fields(probed)
    assert (w, h) in ((540, 960), (1080, 1920)), (
        f"{reframe_mode} 产出分辨率不符合目标 9:16 规格 (540x960 或 1080x1920)，实际: {w}x{h}"
    )
    assert dur >= 0.8, f"{reframe_mode} 产出时长过短: {dur}s"
    assert has_audio is True, f"{reframe_mode} 产出 MP4 缺失音轨: {probed}"

    # 校验无残余原子写入临时文件 *.part.mp4
    leftover_parts = list(out_dir.rglob("*.part.mp4"))
    assert leftover_parts == [], f"渲染完成后发现残余临时文件: {leftover_parts}"


# =====================================================================
# 4. FastAPI API 跨租户严格隔离 CRUD + 官方插件 video.auto.editor 静态审计
# =====================================================================

def _setup_auto_edit_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from console.routes.auto_edit import router as auto_edit_router

    st = store_mod.Store(path=str(tmp_path / "auto_edit_test.db"))
    monkeypatch.setattr(store_mod, "_store", st)
    monkeypatch.setattr(store_mod, "get_store", lambda: st)

    acct_store = acc_mod.AccountStore(path=str(tmp_path / "accounts.enc"))
    monkeypatch.setattr(acc_mod, "store", lambda: acct_store)
    monkeypatch.setattr(ml_mod, "MEDIA_ASSETS_ROOT", tmp_path / "media_assets")

    actor_box: Dict[str, Any] = {"user": None}

    @asynccontextmanager
    async def _lifespan(_app: FastAPI):
        await st.start()
        try:
            yield
        finally:
            await st.close()

    app = FastAPI(lifespan=_lifespan)

    @app.middleware("http")
    async def _inject_actor(request, call_next):
        tok = auth_mod.current_user_var.set(actor_box["user"])
        try:
            return await call_next(request)
        finally:
            auth_mod.current_user_var.reset(tok)

    app.include_router(auto_edit_router)
    return app, actor_box, st


def _extract_project_id(payload: Any) -> str:
    if not isinstance(payload, dict):
        return ""
    for k in ("id", "project_id"):
        if payload.get(k):
            return str(payload[k])
    proj = payload.get("project")
    if isinstance(proj, dict):
        for k in ("id", "project_id"):
            if proj.get(k):
                return str(proj[k])
    return ""


def _extract_project_list(payload: Any) -> List[Dict[str, Any]]:
    if isinstance(payload, list):
        return [x for x in payload if isinstance(x, dict)]
    if isinstance(payload, dict):
        for k in ("projects", "items", "data"):
            val = payload.get(k)
            if isinstance(val, list):
                return [x for x in val if isinstance(x, dict)]
    return []


def test_api_auto_edit_tenant_isolation_and_crud(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app, actor_box, _st = _setup_auto_edit_client(tmp_path, monkeypatch)

    with TestClient(app) as client:
        # 1) 未登录匿名请求必须拒绝 401
        r_anon = client.get("/api/auto_edit/projects")
        assert r_anon.status_code == 401, f"匿名访问 projects 应返回 401，实际 {r_anon.status_code}"

        # 2) 租户 A 探测能力并完成工程 CRUD
        actor_box["user"] = {"id": "tenant_a", "username": "alice", "role": "user"}

        r_cap = client.get("/api/auto_edit/capabilities")
        assert r_cap.status_code == 200, f"capabilities 失败: {r_cap.text}"
        cap_data = r_cap.json()
        assert isinstance(cap_data, dict)
        assert any(k in cap_data for k in ("ffmpeg", "ffmpeg_available", "encoders", "ok")), (
            f"capabilities 返回字段异常: {cap_data}"
        )

        r_create = client.post(
            "/api/auto_edit/projects",
            json={
                "title": "租户A-抖音竖屏工程",
                "platform": "douyin",
                "reframe_mode": "blur_bg",
                "edl": {"title": "租户A-抖音竖屏工程", "clips": [], "subtitles": []},
            },
        )
        assert r_create.status_code in (200, 201), f"创建工程失败: {r_create.status_code} {r_create.text}"
        pid = _extract_project_id(r_create.json())
        assert pid, f"创建工程响应缺少 project_id: {r_create.json()}"

        r_list_a = client.get("/api/auto_edit/projects")
        assert r_list_a.status_code == 200
        a_ids = {_extract_project_id(item) for item in _extract_project_list(r_list_a.json())}
        assert pid in a_ids, f"租户 A 列表未包含新建工程 {pid}: {a_ids}"

        r_get_a = client.get(f"/api/auto_edit/projects/{pid}")
        assert r_get_a.status_code == 200

        # 更新工程标题（兼容 PUT / PATCH）
        r_upd = client.patch(
            f"/api/auto_edit/projects/{pid}",
            json={"title": "租户A-已更新标题"},
        )
        if r_upd.status_code == 405:
            r_upd = client.put(
                f"/api/auto_edit/projects/{pid}",
                json={"title": "租户A-已更新标题"},
            )
        assert r_upd.status_code == 200, f"更新工程失败: {r_upd.status_code} {r_upd.text}"

        # 3) 切换至租户 B：严格隔离，绝不可见、不可读、不可改、不可删租户 A 工程
        actor_box["user"] = {"id": "tenant_b", "username": "bob", "role": "user"}

        r_list_b = client.get("/api/auto_edit/projects")
        assert r_list_b.status_code == 200
        b_ids = {_extract_project_id(item) for item in _extract_project_list(r_list_b.json())}
        assert pid not in b_ids, f"跨租户泄漏：租户 B 列表看到了租户 A 工程 {pid}"

        r_get_b = client.get(f"/api/auto_edit/projects/{pid}")
        assert r_get_b.status_code in (403, 404), (
            f"租户 B 读取租户 A 工程必须返回 403/404，实际 {r_get_b.status_code}"
        )

        r_del_b = client.delete(f"/api/auto_edit/projects/{pid}")
        assert r_del_b.status_code in (403, 404), (
            f"租户 B 删除租户 A 工程必须返回 403/404，实际 {r_del_b.status_code}"
        )

        r_upd_b = client.patch(
            f"/api/auto_edit/projects/{pid}",
            json={"title": "越权篡改"},
        )
        if r_upd_b.status_code == 405:
            r_upd_b = client.put(
                f"/api/auto_edit/projects/{pid}",
                json={"title": "越权篡改"},
            )
        assert r_upd_b.status_code in (403, 404), (
            f"租户 B 修改租户 A 工程必须返回 403/404，实际 {r_upd_b.status_code}"
        )

        # 4) 切回租户 A：确认数据完好并能正常删除
        actor_box["user"] = {"id": "tenant_a", "username": "alice", "role": "user"}
        assert client.get(f"/api/auto_edit/projects/{pid}").status_code == 200

        r_del_a = client.delete(f"/api/auto_edit/projects/{pid}")
        assert r_del_a.status_code in (200, 204), f"租户 A 删除工程失败: {r_del_a.status_code}"
        assert client.get(f"/api/auto_edit/projects/{pid}").status_code == 404

    # 5) 官方插件 video.auto.editor 静态合规与 AST 安全审计
    get_platform_registry()
    mkt_dir = MARKET_ROOT / PLUGIN_SLUG
    ins_dir = INSTALLED_ROOT / PLUGIN_SLUG
    assert mkt_dir.is_dir(), f"缺少官方市场插件目录: {mkt_dir}"
    if ins_dir.is_dir():
        assert (ins_dir / "manifest.json").is_file(), f"缺少官方已安装插件清单: {ins_dir}"

    raw_manifest = json.loads((mkt_dir / "manifest.json").read_text("utf-8"))
    v = validate_manifest(raw_manifest, known_plugin_ids=None)
    assert v.ok is True, f"{PLUGIN_SLUG} manifest 校验失败: {v.errors}"
    assert v.errors == [], f"{PLUGIN_SLUG} manifest 存在错误: {v.errors}"
    assert v.manifest["plugin_id"] == PLUGIN_ID

    db_store = store_mod.Store(str(tmp_path / "plugin_static_check.db"))
    asyncio.run(db_store.start())
    try:
        sg = Settings(db_store).load()
        market = PluginMarket(sg.get, db_store)
        res = market.static_check(PLUGIN_SLUG)
        assert res["ok"] is True, f"{PLUGIN_SLUG} static_check 失败: {res}"
        assert res["errors"] == [], f"{PLUGIN_SLUG} static_check errors: {res['errors']}"
        assert res["code_scan"] == [], f"{PLUGIN_SLUG} AST 静态扫描告警: {res['code_scan']}"
    finally:
        asyncio.run(db_store.close())
