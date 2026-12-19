# -*- coding: utf-8 -*-
"""Muse 一键生成图文 / 一键生成视频全平台创作编排引擎。

设计原则：
- **严格遵守零账号禁止启动反代红线**：Muse 号池绑定账号数为 0 时绝不拉起空反代，明确返回引导提示；
- **一次生成、永久归档、全平台复用**：
  - 「Muse 一键生成图文」：先由 Muse（`muse-chat`，异常时降级至 SaaS 统一大模型路由/模板）
    产出匹配目标平台（小红书/抖音）的标题、正文、话题与分镜配图提示词，再批量调用 `muse-image`
    生成图片并永久写入当前租户的统一媒体素材库（`media_assets`）；
  - 「Muse 一键生成视频」：产出标题、正文、话题、视频分镜提示词与封面提示词，向 `muse-video`
    提交异步视频渲染任务（并可选同步调用 `muse-image` 生成匹配封面入库），异步任务严格按
    `owner_id` 登记归属；轮询到渲染完成后自动将 MP4 永久归档入当前租户的 `media_assets`（幂等去重）。
"""
from __future__ import annotations

import asyncio
import base64
import json
import re
import time
from typing import Any, Dict, List, Optional, Tuple

from . import media_library as ml_mod
from . import proxy_tasks as ptasks
from .ai_proxy_manager import get_ai_proxy_manager
from .platforms import douyin_publish as dy_pub
from .platforms import xhs_studio

_MUSE_MEDIA_NAME_RE = re.compile(
    r"^(?:https?://(?:127\.0\.0\.1|localhost)(?::\d+)?)?(?:/api/ai_proxies/muse/v1/media/|/v1/media/)?([A-Za-z0-9._-]{1,128})$"
)

# 内存级异步视频任务归属表（严格按 owner_id 隔离，防止跨租户轮询或窃取视频资产）
_VIDEO_JOBS: Dict[str, Dict[str, Any]] = {}
_VIDEO_JOBS_LOCK = asyncio.Lock()
_MAX_TRACKED_JOBS = 400


def get_muse_readiness() -> Dict[str, Any]:
    """只读探测 Muse 反代就绪态（绝不触发零账号空启动）。"""
    try:
        st = get_ai_proxy_manager().muse.status()
    except Exception as exc:
        return {
            "ok": True,
            "ready": False,
            "running": False,
            "accounts_count": 0,
            "driver": "browser",
            "detail": f"无法读取 Muse 反代状态：{type(exc).__name__}",
        }
    running = bool(st.get("running"))
    accts = int(st.get("accounts_count") or 0)
    driver = str(st.get("driver") or "browser")
    if accts <= 0:
        detail = "Muse 号池尚未绑定账号（0 个），请先前往「AI 反代网关 → Muse」导入 muse.ai Cookie"
        ready = False
    elif running:
        detail = f"Muse 反代运行中（{accts} 个号池账号 · {driver} 驱动），可直接一键生成图文与视频"
        ready = True
    else:
        detail = f"Muse 已绑定 {accts} 个账号，点击一键生成时将自动拉起 Muse 网关"
        ready = True
    return {
        "ok": True,
        "ready": ready,
        "running": running,
        "accounts_count": accts,
        "driver": driver,
        "detail": detail,
    }


async def _ensure_muse_ready():
    """确保 Muse Sidecar 已就绪；严格遵守「0 账号禁止启动」约束。"""
    muse = get_ai_proxy_manager().muse
    st = muse.status()
    accts = int(st.get("accounts_count") or 0)
    if accts <= 0:
        raise RuntimeError(
            "Muse 反代号池尚未绑定任何账号，请先前往「AI 反代网关 → Muse」导入 muse.ai Cookie 后再使用 Muse 一键生成"
        )
    if not st.get("running"):
        await muse.start()
    return muse


def _extract_json_obj(raw: str) -> Optional[Dict[str, Any]]:
    s = (raw or "").strip()
    if not s:
        return None
    m = re.search(r"```(?:json)?\s*(\{[\s\S]*?\})\s*```", s)
    cand = m.group(1) if m else s
    if not cand.startswith("{"):
        i = cand.find("{")
        j = cand.rfind("}")
        if i >= 0 and j > i:
            cand = cand[i : j + 1]
    for candidate in (cand, re.sub(r"(?<!\\)\r?\n", " ", cand)):
        try:
            obj = json.loads(candidate)
            if isinstance(obj, dict):
                return obj
        except Exception:
            continue
    return None


def _normalize_muse_status(raw_status: Any) -> str:
    s = str(raw_status or "").strip().lower()
    if s in ("succeeded", "success", "completed", "done", "finished"):
        return "completed"
    if s in ("failed", "error", "refused", "timeout"):
        return "failed"
    if s in ("cancelled", "canceled", "interrupted"):
        return "cancelled"
    if s in ("queued", "pending", "running", "processing"):
        return s
    return "processing"


def _normalize_muse_progress(raw_progress: Any, norm_status: str) -> float:
    if norm_status == "completed":
        return 1.0
    try:
        p = float(raw_progress or 0.0)
    except (TypeError, ValueError):
        return 0.0
    if p > 1.0:
        p = p / 100.0
    return max(0.0, min(1.0, round(p, 4)))


def _diagnose_muse_upstream_error(
    raw_msg: str, err_code: str = "", media_kind: str = "video"
) -> Tuple[str, str]:
    """将 Muse 上游报错/纯文本拒收转为清晰中文说明，并保留 Muse 原始回复文本。"""
    msg = (raw_msg or "").strip()
    code = (err_code or "").strip().lower()
    kind_cn = "视频" if media_kind == "video" else "图片"
    low = msg.lower()
    upstream_reply = ""
    for marker in (
        "upstream replied with text only:",
        f"upstream replied with text only (no {media_kind} generated):",
        f"instead of {media_kind}:",
        "upstream refused:",
    ):
        idx = low.find(marker)
        if idx >= 0:
            upstream_reply = msg[idx + len(marker) :].strip()
            break

    if any(
        k in low
        for k in (
            "country or region",
            "isn't available for your account",
            "is not available for your account",
            "not available in your region",
            "video generation isn't available",
            "video generation is not available",
            "当前地区不支持",
        )
    ):
        friendly = (
            f"Muse 当前账号所在地区或权限暂不支持生成{kind_cn}"
            "（建议在「AI 反代网关 → Muse」切换美区等支持视频生成的代理节点/账号，或先改用「Muse 一键生成图文」）。"
        )
    elif f"instead of {media_kind}" in low:
        friendly = f"Muse 返回了其他媒体类型而非目标{kind_cn}，经系统自动拒收并催促后仍未生成{kind_cn}。"
    elif "replied with text only" in low or code == "upstream_refused":
        friendly = f"Muse 仅回复了纯文本而未生成{kind_cn}文件，系统已自动拒收并多次催促生成{kind_cn}，上游仍未产出媒体。"
    elif "stalled with no page activity" in low:
        m_last = re.search(r"\(last reply:\s*(.+)\)\s*$", msg, re.IGNORECASE | re.DOTALL)
        if m_last and not upstream_reply:
            upstream_reply = m_last.group(1).strip()
        friendly = f"Muse {kind_cn}任务连续超过 3 分钟无任何页面进展（可能上游云端工作区卡死），已自动中止。"
    elif "stuck connecting" in low:
        friendly = "Muse 云端工作区长时间处于 Connecting 卡死状态（VM 可能未就绪/403），请前往「AI 反代网关 → Muse」检查代理节点与账号续期。"
    elif "timed out" in low or "timeout" in code:
        m_last = re.search(r"\(last reply:\s*(.+)\)\s*$", msg, re.IGNORECASE | re.DOTALL)
        if m_last and not upstream_reply:
            upstream_reply = m_last.group(1).strip()
        friendly = f"Muse {kind_cn}生成超时未返回文件，请稍后重试或前往「AI 反代网关 → Muse」排查节点网络。"
    elif "quota" in low or "limit" in low or "quota" in code:
        friendly = "Muse 账号额度不足或触发频控，请前往「AI 反代网关 → Muse」检查账号配额。"
    elif msg:
        friendly = f"Muse {kind_cn}生成失败：{msg[:280]}"
    else:
        friendly = f"Muse {kind_cn}生成失败（上游未返回详细原因）"
    return friendly, upstream_reply


async def _muse_chat_json(
    muse: Any, system_prompt: str, user_prompt: str, *, timeout: float = 65.0
) -> Optional[Dict[str, Any]]:
    try:
        code, _hdrs, content = await muse.request(
            "POST",
            "/v1/chat/completions",
            json_body={
                "model": "muse-chat",
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                "stream": False,
            },
            timeout=timeout,
            auto_start=False,
        )
        if code != 200 or not content:
            return None
        js = json.loads(content.decode("utf-8", errors="replace"))
        txt = str(((js.get("choices") or [{}])[0].get("message") or {}).get("content") or "")
        return _extract_json_obj(txt)
    except Exception:
        return None


async def _fetch_muse_media_bytes(
    muse: Any,
    *,
    media_url: str = "",
    b64_json: str = "",
    default_name: str = "muse_asset.png",
) -> Tuple[bytes, str]:
    if b64_json and b64_json.strip():
        s = b64_json.strip()
        if s.startswith("data:") and "," in s:
            s = s.split(",", 1)[1]
        return base64.b64decode(s, validate=False), default_name

    u = (media_url or "").strip()
    if not u:
        raise ValueError("Muse 未返回媒体地址或 Base64 数据")
    m = _MUSE_MEDIA_NAME_RE.match(u)
    if not m:
        raise ValueError(f"不支持的 Muse 媒体地址：{u[:120]}")
    safe_name = m.group(1)
    if ".." in safe_name or "/" in safe_name or "\\" in safe_name:
        raise ValueError("非法的 Muse 媒体文件名")

    local_dir = (muse.data_dir / "media").resolve()
    local_fp = (local_dir / safe_name).resolve()
    if local_dir in local_fp.parents and local_fp.is_file():
        return await asyncio.to_thread(local_fp.read_bytes), safe_name

    code, _hdrs, content = await muse.request(
        "GET", f"/v1/media/{safe_name}", timeout=90.0, auto_start=False
    )
    if code != 200 or not content:
        raise RuntimeError(f"拉取 Muse 媒体文件失败（HTTP {code}）")
    return content, safe_name


def _platform_meta(platform: str) -> Tuple[str, str, int]:
    p = (platform or "xiaohongshu").strip().lower()
    if p == "douyin":
        return "douyin", "抖音", 30
    return "xiaohongshu", "小红书", 20


async def muse_generate_image_text_bundle(
    owner_id: str,
    *,
    platform: str = "xiaohongshu",
    topic: str,
    style: str = "",
    extra: str = "",
    image_count: int = 3,
    image_size: str = "3:4",
    ref_asset_id: str = "",
    word_count: int = 300,
    audience: str = "",
    emoji_level: str = "medium",
) -> Dict[str, Any]:
    """使用 Muse 一键生成完整图文内容（文案 + 话题 + 多张 Muse AI 配图并永久入统一素材库）。"""
    clean_topic = (topic or "").strip()
    if not clean_topic:
        raise ValueError("请先填写创作主题或关键词")

    plat_id, plat_name, max_title_len = _platform_meta(platform)
    cnt = max(1, min(int(image_count or 3), 6))
    size_val = (image_size or "3:4").strip()
    if size_val not in ("1:1", "3:4", "4:3", "16:9", "9:16"):
        size_val = "3:4"

    muse = await _ensure_muse_ready()
    trace_id = await ptasks.start_task(
        owner_id=owner_id,
        provider="muse",
        task_type="muse_oneclick_image",
        endpoint="/api/media_assets/muse/generate_image_text",
        model="muse-image",
        title=f"[{plat_name}一键图文] {clean_topic[:70]}",
        request_payload={
            "platform": plat_id,
            "topic": clean_topic,
            "style": style,
            "image_count": cnt,
            "image_size": size_val,
            "extra": extra,
        },
        initial_step=f"Muse 号池已就绪，开始生成 {plat_name} 图文文案与 {cnt} 张 {size_val} 配图",
    )

    # 若指定了当前租户的参考图素材，安全读取并转 Data URL 传给 muse-image
    ref_data_url = ""
    if ref_asset_id.strip():
        kind, fp = ml_mod.resolve_any_media_for_owner(owner_id, ref_asset_id.strip())
        if kind != "image":
            raise ValueError("参考素材必须是图片")
        raw_ref = await asyncio.to_thread(fp.read_bytes)
        _k, ref_mime, _e = ml_mod.detect_media_kind_mime_ext(raw_ref, fp.name)
        ref_data_url = f"data:{ref_mime};base64,{base64.b64encode(raw_ref).decode('ascii')}"

    # 1) 文案与配图分镜提示词：优先用 muse-chat，异常时平滑降级至平台文案生成器
    sys_prompt = (
        f"你是资深{plat_name}爆款图文运营与视觉策划专家。请严格只输出一个合法 JSON 对象，不要包含额外文字。"
        f'字段：{{"title":"不超过{max_title_len}字的吸睛标题","content":"约{max(80, min(1500, int(word_count or 300)))}字的正文",'
        f'"tags":["4到6个不带#号的话题标签"],"image_prompts":["{cnt}条高质量英文或中文AI绘画画面提示词（具体描述构图、光影、主体、质感，首张为强吸睛封面）"],'
        '"hook_tip":"一句话封面或首图点击钩子建议"}。严禁使用广告法违禁极限词。'
    )
    user_prompt = (
        f"目标平台：{plat_name}图文\n"
        f"创作主题：{clean_topic}\n"
        f"写作风格：{style or ('种草干货' if plat_id == 'xiaohongshu' else '图文种草干货')}\n"
        f"目标受众：{audience or '通用受众'}\n"
        f"Emoji 密度：{emoji_level}\n"
        f"配图数量：{cnt} 张（比例 {size_val}）\n"
        f"补充要求：{extra.strip() or '无'}\n"
        "请直接返回 JSON。"
    )

    used_muse_chat = False
    warnings: List[str] = []
    parsed_copy = await _muse_chat_json(muse, sys_prompt, user_prompt)
    title = ""
    content = ""
    tags: List[str] = []
    image_prompts: List[str] = []
    hook_tip = ""

    if parsed_copy and (parsed_copy.get("title") or parsed_copy.get("content")):
        used_muse_chat = True
        title = str(parsed_copy.get("title") or clean_topic)[:max_title_len]
        content = str(parsed_copy.get("content") or "")[:1800]
        raw_tags = parsed_copy.get("tags") or []
        tags = [
            re.sub(r"[\s#]+", "", str(x)).strip()
            for x in (raw_tags if isinstance(raw_tags, list) else [])
            if str(x).strip()
        ][:10]
        raw_ps = parsed_copy.get("image_prompts") or parsed_copy.get("images") or []
        image_prompts = [
            str(x).strip()
            for x in (raw_ps if isinstance(raw_ps, list) else [])
            if str(x).strip()
        ]
        hook_tip = str(parsed_copy.get("hook_tip") or "")[:120]
    else:
        # 平滑降级至已有平台 AI/模板生成器，确保文案绝不落空
        warnings.append("Muse 对话未返回标准 JSON，文案已平滑回退至平台文案引擎，配图仍由 Muse 生成")
        if plat_id == "douyin":
            try:
                fb = await asyncio.wait_for(
                    dy_pub.generate_douyin_copy(
                        owner_id,
                        topic=clean_topic,
                        publish_type="image_text",
                        style=style or "图文种草干货",
                        extra=extra,
                    ),
                    timeout=15.0,
                )
                p_fb = fb.get("parsed") or {}
            except Exception:
                p_fb = dy_pub._fallback_douyin_copy(
                    clean_topic, "image_text", style or "图文种草干货", extra
                )
            title = str(p_fb.get("title") or clean_topic)[:max_title_len]
            content = str(p_fb.get("content") or "")
            tags = list(p_fb.get("tags") or [])
            hook_tip = str(p_fb.get("hook_tip") or "")
        else:
            fb_title = f"{clean_topic[:14]}｜实用干货合集"
            title = fb_title[:max_title_len]
            content = (
                f"今天把关于「{clean_topic}」的实战干货一次整理清楚 ✨\n\n"
                "1️⃣ 抓住核心重点，新手也能直接照抄落地\n"
                "2️⃣ 避开常见误区，省时间又省预算\n"
                "3️⃣ 建议先收藏，需要时随时翻看！\n"
                f"{(chr(10) + extra.strip()) if extra.strip() else ''}"
            )
            tags = [re.sub(r"[\s#]+", "", clean_topic[:10]) or "干货", "种草分享", "实用攻略"]

    # 补足配图提示词到目标张数
    shot_templates = [
        f"Hero cover visual for {clean_topic}, editorial aesthetic, clean composition, soft natural lighting, high detail, 8k",
        f"Close-up lifestyle detail shot illustrating {clean_topic}, warm tones, minimalist aesthetic, shallow depth of field",
        f"Step-by-step flatlay scene about {clean_topic}, bright studio light, crisp texture, modern visual style",
        f"Real-life atmosphere scene showcasing {clean_topic}, authentic photography, cinematic color grading",
        f"Comparison and result showcase for {clean_topic}, clean background, magazine photography style",
        f"Summary inspiration board for {clean_topic}, harmonious palette, ultra sharp details",
    ]
    while len(image_prompts) < cnt:
        image_prompts.append(shot_templates[len(image_prompts) % len(shot_templates)])
    image_prompts = image_prompts[:cnt]

    # 2) 调用 Muse muse-image 逐张生成并自动归档至当前用户的统一媒体素材库
    assets: List[Dict[str, Any]] = []
    failed_count = 0
    for idx, prompt_item in enumerate(image_prompts, 1):
        img_payload: Dict[str, Any] = {
            "model": "muse-image",
            "prompt": prompt_item,
            "size": size_val,
            "n": 1,
            "response_format": "url",
            "async": False,
        }
        if ref_data_url:
            img_payload["image"] = ref_data_url
        try:
            code, _hdrs, raw_resp = await muse.request(
                "POST",
                "/v1/images/generations",
                json_body=img_payload,
                timeout=240.0,
                auto_start=False,
            )
            if code != 200 or not raw_resp:
                failed_count += 1
                raw_err = ""
                err_code = ""
                try:
                    ejs = json.loads((raw_resp or b"{}").decode("utf-8", errors="replace"))
                    eo = ejs.get("error") if isinstance(ejs, dict) else None
                    if isinstance(eo, dict):
                        raw_err = str(eo.get("message") or "")
                        err_code = str(eo.get("code") or "")
                    elif isinstance(ejs, dict) and ejs.get("detail"):
                        raw_err = str(ejs.get("detail") or "")
                except Exception:
                    pass
                friendly, up_reply = _diagnose_muse_upstream_error(raw_err, err_code, media_kind="image")
                tail = f"（Muse回复：{up_reply[:160]}）" if up_reply else ""
                warnings.append(f"第 {idx} 张配图失败（HTTP {code}）：{friendly}{tail}")
                continue
            js = json.loads(raw_resp.decode("utf-8", errors="replace"))
            data_list = js.get("data") if isinstance(js, dict) else None
            if not isinstance(data_list, list) or not data_list:
                failed_count += 1
                warnings.append(f"第 {idx} 张 Muse 未返回图片数据")
                continue
            first_img = data_list[0] if isinstance(data_list[0], dict) else {}
            img_bytes, fname = await _fetch_muse_media_bytes(
                muse,
                media_url=str(first_img.get("url") or ""),
                b64_json=str(first_img.get("b64_json") or ""),
                default_name=f"muse_img_{idx}.png",
            )
            asset = await ml_mod.save_media_asset(
                owner_id,
                img_bytes,
                fname,
                title=f"{clean_topic[:24]} - 图{idx}",
                tags=[plat_name, "Muse", "一键图文"],
                source="muse_image",
                source_platform="muse",
                prompt=str(first_img.get("revised_prompt") or prompt_item),
                meta={"origin": "muse_oneclick_image_text", "target_platform": plat_id, "index": idx},
            )
            assets.append(asset)
        except Exception as exc:
            failed_count += 1
            warnings.append(f"第 {idx} 张 Muse 配图异常：{type(exc).__name__}: {exc}")

    if not assets:
        err_all = "Muse 配图全部生成失败：" + ("；".join(warnings) if warnings else "请检查 Muse 账号池状态与网络")
        await ptasks.finish_task(trace_id, status="failed", http_status=502, error_detail=err_all)
        raise RuntimeError(err_all)

    compliance = xhs_studio.check_xhs_compliance(title, content)
    await ptasks.finish_task(
        trace_id,
        status="completed",
        http_status=200,
        response_payload={
            "title": title,
            "content": content[:4000],
            "tags": tags,
            "media_urls": [str(a.get("url") or "") for a in assets if a.get("url")],
            "generated_count": len(assets),
            "failed_count": failed_count,
            "warnings": warnings,
        },
        step_message=f"一键图文完成：成功入库 {len(assets)} 张配图（失败 {failed_count} 张）",
    )
    return {
        "ok": True,
        "platform": plat_id,
        "title": title,
        "content": content,
        "tags": tags,
        "image_prompts": image_prompts,
        "hook_tip": hook_tip,
        "assets": assets,
        "compliance": compliance,
        "used_muse_chat": used_muse_chat,
        "generated_count": len(assets),
        "failed_count": failed_count,
        "warnings": warnings,
    }


async def muse_start_video_bundle(
    owner_id: str,
    *,
    platform: str = "douyin",
    topic: str,
    style: str = "",
    extra: str = "",
    video_size: str = "9:16",
    duration: Optional[int] = None,
    generate_cover: bool = True,
    cover_size: str = "3:4",
) -> Dict[str, Any]:
    """使用 Muse 一键生成完整视频创作包（文案 + 话题 + 异步文生视频任务 + 可选匹配封面）。"""
    clean_topic = (topic or "").strip()
    if not clean_topic:
        raise ValueError("请先填写视频创作主题或关键词")

    plat_id, plat_name, max_title_len = _platform_meta(platform)
    v_size = video_size if video_size in ("9:16", "16:9", "1:1") else "9:16"
    c_size = cover_size if cover_size in ("3:4", "9:16", "1:1", "4:3", "16:9") else ("3:4" if plat_id == "xiaohongshu" else "9:16")
    dur: Optional[int] = None
    if duration is not None:
        try:
            d_val = int(duration)
            if d_val >= 1:
                dur = d_val
        except (TypeError, ValueError):
            dur = None

    muse = await _ensure_muse_ready()
    v_trace_id = await ptasks.start_task(
        owner_id=owner_id,
        provider="muse",
        task_type="muse_oneclick_video",
        endpoint="/api/media_assets/muse/generate_video",
        model="muse-video",
        title=f"[{plat_name}一键视频] {clean_topic[:70]}",
        request_payload={
            "platform": plat_id,
            "topic": clean_topic,
            "style": style,
            "video_size": v_size,
            "duration": dur,
            "generate_cover": generate_cover,
            "extra": extra,
        },
        initial_step=f"Muse 号池已就绪，开始策划 {plat_name} 视频文案与分镜提示词",
    )

    sys_prompt = (
        f"你是资深{plat_name}爆款短视频导演与文案专家。请严格只输出一个合法 JSON 对象。"
        f'字段：{{"title":"不超过{max_title_len}字的爆款视频标题","content":"不超过500字的视频配文与互动引导",'
        '"tags":["4到6个不带#号的话题标签"],"video_prompt":"一条高质量电影级短视频生成提示词（包含运镜、主体动作、光线、氛围，适合AI文生视频）",'
        '"cover_prompt":"一条对应的高点击视频封面画面提示词","hook_tip":"前3秒完播与点击建议"}。严禁使用广告法极限词。'
    )
    user_prompt = (
        f"目标平台：{plat_name}短视频\n"
        f"创作主题：{clean_topic}\n"
        f"风格定位：{style or '爆款短视频钩子'}\n"
        f"视频参数：{v_size} 比例，{f'约 {dur} 秒' if dur else '时长不限，根据内容与分镜节奏自动决定'}\n"
        f"补充要求：{extra.strip() or '无'}\n"
        "请直接返回 JSON。"
    )

    used_muse_chat = False
    warnings: List[str] = []
    parsed_copy = await _muse_chat_json(muse, sys_prompt, user_prompt)

    if parsed_copy and (parsed_copy.get("title") or parsed_copy.get("video_prompt")):
        used_muse_chat = True
        title = str(parsed_copy.get("title") or clean_topic)[:max_title_len]
        content = str(parsed_copy.get("content") or "")[:1000]
        raw_tags = parsed_copy.get("tags") or []
        tags = [
            re.sub(r"[\s#]+", "", str(x)).strip()
            for x in (raw_tags if isinstance(raw_tags, list) else [])
            if str(x).strip()
        ][:10]
        video_prompt = str(parsed_copy.get("video_prompt") or "").strip()
        cover_prompt = str(parsed_copy.get("cover_prompt") or "").strip()
        hook_tip = str(parsed_copy.get("hook_tip") or "")[:120]
    else:
        warnings.append("Muse 对话未返回标准 JSON，文案已平滑回退至平台文案引擎，视频仍由 Muse 渲染")
        try:
            fb = await asyncio.wait_for(
                dy_pub.generate_douyin_copy(
                    owner_id,
                    topic=clean_topic,
                    publish_type="video",
                    style=style or "爆款短视频钩子",
                    extra=extra,
                ),
                timeout=15.0,
            )
            p_fb = fb.get("parsed") or {}
        except Exception:
            p_fb = dy_pub._fallback_douyin_copy(
                clean_topic, "video", style or "爆款短视频钩子", extra
            )
        title = str(p_fb.get("title") or clean_topic)[:max_title_len]
        content = str(p_fb.get("content") or "")
        tags = list(p_fb.get("tags") or [])
        hook_tip = str(p_fb.get("hook_tip") or "")
        video_prompt = ""
        cover_prompt = ""

    if not video_prompt:
        video_prompt = (
            f"Cinematic vertical short video about {clean_topic}, smooth camera movement, "
            f"vivid lighting, realistic textures, engaging focal subject, {extra.strip()}"
        ).strip()
    if not cover_prompt:
        cover_prompt = (
            f"Eye-catching poster cover frame for {clean_topic}, sharp focus, cinematic lighting, vibrant composition"
        )

    # 1) 提交 Muse 异步文生视频任务（时长为可选项，未指定时由 Muse 按内容自动决定）
    video_payload: Dict[str, Any] = {
        "model": "muse-video",
        "prompt": video_prompt,
        "size": v_size,
    }
    if dur is not None:
        video_payload["duration"] = dur

    v_code, _v_hdrs, v_raw = await muse.request(
        "POST",
        "/v1/videos",
        json_body=video_payload,
        timeout=60.0,
        auto_start=False,
    )
    if v_code not in (200, 201, 202) or not v_raw:
        err_msg = ""
        try:
            err_js = json.loads(v_raw.decode("utf-8", errors="replace"))
            err_msg = str(err_js.get("detail") or (err_js.get("error") or {}).get("message") or "")
        except Exception:
            pass
        full_err = f"Muse 提交文生视频任务失败（HTTP {v_code}）{('：' + err_msg) if err_msg else ''}"
        await ptasks.finish_task(v_trace_id, status="failed", http_status=v_code or 502, error_detail=full_err)
        raise RuntimeError(full_err)

    v_js = json.loads(v_raw.decode("utf-8", errors="replace"))
    task_id = str(v_js.get("id") or "").strip()
    if not task_id:
        await ptasks.finish_task(v_trace_id, status="failed", http_status=502, error_detail="Muse 未返回有效的视频任务 ID")
        raise RuntimeError("Muse 未返回有效的视频任务 ID")
    await ptasks.append_step(
        v_trace_id,
        "video_submitted",
        f"已提交上游异步视频渲染任务 {task_id}（{v_size}）",
        status="info",
        upstream_task_id=task_id,
        detail={"video_prompt": video_prompt[:400]},
    )

    # 2) 可选同步生成匹配视频封面并归档至统一素材库（限定 60s 超时防止拖垮视频提交响应）
    cover_asset: Optional[Dict[str, Any]] = None
    if generate_cover:
        try:
            c_code, _c_hdrs, c_raw = await muse.request(
                "POST",
                "/v1/images/generations",
                json_body={
                    "model": "muse-image",
                    "prompt": cover_prompt,
                    "size": c_size,
                    "n": 1,
                    "response_format": "url",
                    "async": False,
                },
                timeout=60.0,
                auto_start=False,
            )
            if c_code == 200 and c_raw:
                c_js = json.loads(c_raw.decode("utf-8", errors="replace"))
                c_list = c_js.get("data") if isinstance(c_js, dict) else None
                if isinstance(c_list, list) and c_list and isinstance(c_list[0], dict):
                    c_bytes, c_fname = await _fetch_muse_media_bytes(
                        muse,
                        media_url=str(c_list[0].get("url") or ""),
                        b64_json=str(c_list[0].get("b64_json") or ""),
                        default_name="muse_video_cover.png",
                    )
                    cover_asset = await ml_mod.save_media_asset(
                        owner_id,
                        c_bytes,
                        c_fname,
                        title=f"{clean_topic[:24]} - 视频封面",
                        tags=[plat_name, "Muse", "视频封面"],
                        source="muse_image",
                        source_platform="muse",
                        prompt=cover_prompt,
                        meta={"origin": "muse_oneclick_video_cover", "target_platform": plat_id, "video_task_id": task_id},
                    )
            else:
                c_err = ""
                try:
                    ce = json.loads((c_raw or b"{}").decode("utf-8", errors="replace"))
                    c_err = str((ce.get("error") or {}).get("message") or ce.get("detail") or "")
                except Exception:
                    pass
                friendly_c, _ = _diagnose_muse_upstream_error(c_err, media_kind="image")
                warnings.append(f"视频封面未生成（不影响视频渲染，HTTP {c_code}）：{friendly_c}")
        except Exception as exc:
            warnings.append(f"视频封面生成未成功（不影响视频渲染）：{type(exc).__name__}")

    # 3) 登记多租户任务归属（防止跨租户轮询）
    async with _VIDEO_JOBS_LOCK:
        if len(_VIDEO_JOBS) >= _MAX_TRACKED_JOBS:
            oldest = sorted(_VIDEO_JOBS.items(), key=lambda kv: kv[1].get("created_at", 0))[:50]
            for old_k, _ in oldest:
                _VIDEO_JOBS.pop(old_k, None)
        _VIDEO_JOBS[task_id] = {
            "owner_id": owner_id,
            "platform": plat_id,
            "platform_name": plat_name,
            "topic": clean_topic,
            "title": title,
            "video_prompt": video_prompt,
            "archived_asset": None,
            "created_at": time.time(),
        }

    # 若同步返回即已完成（如 mock 驱动快速完成），立即自动归档入素材库
    archived_video: Optional[Dict[str, Any]] = None
    v_status = _normalize_muse_status(v_js.get("status") or "queued")
    if v_status == "completed" and isinstance(v_js.get("result"), dict) and v_js["result"].get("url"):
        polled = await muse_poll_video_job(owner_id, task_id)
        archived_video = polled.get("asset")
        v_status = str(polled.get("status") or v_status)

    v_progress = _normalize_muse_progress(v_js.get("progress"), v_status)
    if archived_video:
        v_progress = 1.0
    compliance = xhs_studio.check_xhs_compliance(title, content)
    return {
        "ok": True,
        "platform": plat_id,
        "task_id": task_id,
        "status": v_status,
        "progress": v_progress,
        "stage_message": (
            "视频已生成并归档至素材库"
            if archived_video
            else f"已提交 Muse 异步视频渲染任务 {task_id}，正在实时追踪进度…"
        ),
        "title": title,
        "content": content,
        "tags": tags,
        "video_prompt": video_prompt,
        "cover_prompt": cover_prompt,
        "hook_tip": hook_tip,
        "cover_asset": cover_asset,
        "video_asset": archived_video,
        "compliance": compliance,
        "used_muse_chat": used_muse_chat,
        "warnings": warnings,
    }


async def muse_poll_video_job(
    owner_id: str, task_id: str, *, is_admin: bool = False
) -> Dict[str, Any]:
    """轮询 Muse 一键视频任务进度，完成后幂等自动归档入当前租户的统一媒体素材库。"""
    tid = (task_id or "").strip()
    if not tid or len(tid) > 128 or not re.fullmatch(r"[A-Za-z0-9._-]+", tid):
        raise ValueError("无效的视频任务 ID")

    async with _VIDEO_JOBS_LOCK:
        job = _VIDEO_JOBS.get(tid)
    if job is None:
        raise FileNotFoundError("视频生成任务不存在或已过期")
    if not is_admin and str(job.get("owner_id") or "") != owner_id:
        raise PermissionError("无权查询他人的 Muse 视频生成任务")

    if job.get("archived_asset"):
        return {
            "ok": True,
            "task_id": tid,
            "status": "completed",
            "progress": 1.0,
            "stage_message": "Muse 视频已渲染完成并归档至素材库",
            "asset": job["archived_asset"],
            "error": "",
            "upstream_reply": "",
            "error_code": "",
        }

    muse = get_ai_proxy_manager().muse
    code, _hdrs, raw = await muse.request(
        "GET", f"/v1/videos/{tid}", timeout=45.0, auto_start=False
    )
    if code != 200 or not raw:
        raise RuntimeError(f"查询 Muse 视频任务状态失败（HTTP {code}）")

    js = json.loads(raw.decode("utf-8", errors="replace"))
    status = _normalize_muse_status(js.get("status") or "processing")
    progress = _normalize_muse_progress(js.get("progress"), status)
    live_detail = str(js.get("detail") or "").strip()
    err_obj = js.get("error")
    err_msg = ""
    err_code = ""
    if isinstance(err_obj, str):
        err_msg = err_obj
    elif isinstance(err_obj, dict):
        err_msg = str(err_obj.get("message") or "")
        err_code = str(err_obj.get("code") or "")

    asset: Optional[Dict[str, Any]] = None
    result_obj = js.get("result")
    if status == "completed":
        if not (isinstance(result_obj, dict) and result_obj.get("url")):
            status = "failed"
            err_code = err_code or "missing_media_url"
            err_msg = err_msg or "Muse 标记视频任务已完成，但未返回有效的视频文件链接（可能仅输出了纯文本）"
        else:
            async with _VIDEO_JOBS_LOCK:
                cur = _VIDEO_JOBS.get(tid)
                if cur and cur.get("archived_asset"):
                    return {
                        "ok": True,
                        "task_id": tid,
                        "status": "completed",
                        "progress": 1.0,
                        "stage_message": "Muse 视频已渲染完成并归档至素材库",
                        "asset": cur["archived_asset"],
                        "error": "",
                        "upstream_reply": "",
                        "error_code": "",
                    }
            mp4_bytes, fname = await _fetch_muse_media_bytes(
                muse,
                media_url=str(result_obj.get("url") or ""),
                default_name=f"muse_video_{tid[:8]}.mp4",
            )
            asset = await ml_mod.save_media_asset(
                str(job.get("owner_id") or owner_id),
                mp4_bytes,
                fname,
                title=f"{str(job.get('topic') or 'Muse视频')[:28]} - AI视频",
                tags=[str(job.get("platform_name") or "全平台"), "Muse", "一键视频"],
                source="muse_video",
                source_platform="muse",
                prompt=str(job.get("video_prompt") or ""),
                meta={
                    "origin": "muse_oneclick_video",
                    "target_platform": str(job.get("platform") or ""),
                    "video_task_id": tid,
                },
            )
            async with _VIDEO_JOBS_LOCK:
                if tid in _VIDEO_JOBS:
                    _VIDEO_JOBS[tid]["archived_asset"] = asset

    friendly_err = ""
    upstream_reply = ""
    if status == "completed" and asset:
        stage_message = f"Muse 视频渲染完成并已自动归档至素材库（{asset.get('id')}）"
        await ptasks.update_upstream_task(
            tid,
            str(job.get("owner_id") or owner_id),
            upstream_status="completed",
            progress=100,
            response_payload={"asset_id": asset.get("id"), "media_urls": [str(asset.get("url") or "")]},
            step_message=stage_message,
        )
    elif status in ("failed", "cancelled"):
        friendly_err, upstream_reply = _diagnose_muse_upstream_error(
            err_msg, err_code, media_kind="video"
        )
        stage_message = friendly_err
        await ptasks.update_upstream_task(
            tid,
            str(job.get("owner_id") or owner_id),
            upstream_status=status,
            error_detail=friendly_err + (f"\n[Muse原始回复] {upstream_reply}" if upstream_reply else ""),
            step_message=f"Muse 视频生成结束（{status}）：{friendly_err[:240]}",
        )
    else:
        pct = int(round(progress * 100))
        if live_detail:
            stage_message = live_detail
        else:
            stage_message = (
                "排队中，正在分配 Muse 浏览器通道…"
                if status == "queued"
                else f"Muse 正在生成视频（{pct}%），如上游仅回复纯文本系统将自动拒收并催促生成…"
            )
        prev_detail = str(job.get("last_detail") or "")
        step_msg = live_detail if (live_detail and live_detail != prev_detail) else None
        if live_detail and live_detail != prev_detail:
            async with _VIDEO_JOBS_LOCK:
                if tid in _VIDEO_JOBS:
                    _VIDEO_JOBS[tid]["last_detail"] = live_detail
        await ptasks.update_upstream_task(
            tid,
            str(job.get("owner_id") or owner_id),
            upstream_status=status,
            progress=pct,
            step_message=step_msg,
        )

    return {
        "ok": True,
        "task_id": tid,
        "status": status,
        "progress": 1.0 if status == "completed" else progress,
        "stage_message": stage_message,
        "asset": asset,
        "error": friendly_err or err_msg,
        "upstream_reply": upstream_reply,
        "error_code": err_code,
    }


async def muse_cancel_video_job(
    owner_id: str, task_id: str, *, is_admin: bool = False
) -> Dict[str, Any]:
    """手动取消进行中的 Muse 视频渲染任务并同步历史状态。"""
    tid = (task_id or "").strip()
    if not tid or len(tid) > 128 or not re.fullmatch(r"[A-Za-z0-9._-]+", tid):
        raise ValueError("无效的视频任务 ID")
    async with _VIDEO_JOBS_LOCK:
        job = _VIDEO_JOBS.get(tid)
    if job is not None and not is_admin and str(job.get("owner_id") or "") != owner_id:
        raise PermissionError("无权取消他人的 Muse 视频生成任务")
    muse = get_ai_proxy_manager().muse
    try:
        await muse.request("POST", f"/v1/videos/{tid}/cancel", timeout=15.0, auto_start=False)
    except Exception:
        pass
    await ptasks.update_upstream_task(
        tid,
        str((job or {}).get("owner_id") or owner_id),
        upstream_status="cancelled",
        error_detail="用户手动取消了 Muse 视频生成任务",
        step_message="任务已由用户手动取消",
    )
    return {
        "ok": True,
        "task_id": tid,
        "status": "cancelled",
        "progress": 0.0,
        "stage_message": "已手动取消本次 Muse 视频生成任务",
        "error": "任务已由用户手动取消",
        "upstream_reply": "",
        "error_code": "cancelled",
    }
