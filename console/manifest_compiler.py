# -*- coding: utf-8 -*-
"""单一母稿（Markdown Brief）→ 确定性多平台编译与硬门禁自愈引擎。

借鉴「单一母稿 → 确定性多平台编译 → 硬门禁自愈」架构：
- 解析统一 ``发布素材.md``（全局标题、正文、#话题、定时与 5 平台专属覆写 / skip）；
- 确定性裂变生成所选平台合规则发布包（严格截断/校验标题、正文、标签与导流违禁词）；
- 复用 ``console.publish_flow`` 平台规则与 ``console.media_preflight`` 封面比例及 MP4 faststart 检查；
- 严格遵循单平台隔离：若仅请求单平台（如 ``["douyin"]``），绝不输出或泄露其他平台信息。
"""
from __future__ import annotations

import re
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from . import media_library as ml_mod
from . import media_preflight as mp_mod
from . import publish_flow as pf_mod
from .platforms import xhs_studio

TZ_CN = timezone(timedelta(hours=8))

SUPPORTED_PLATFORMS: Tuple[str, ...] = (
    "douyin",
    "xiaohongshu",
    "bilibili",
    "kuaishou",
    "channels",
)

_PLATFORM_ALIAS_MAP: Dict[str, str] = {
    "douyin": "douyin",
    "dy": "douyin",
    "抖音": "douyin",
    "xiaohongshu": "xiaohongshu",
    "xhs": "xiaohongshu",
    "red": "xiaohongshu",
    "小红书": "xiaohongshu",
    "bilibili": "bilibili",
    "bili": "bilibili",
    "b站": "bilibili",
    "哔哩哔哩": "bilibili",
    "kuaishou": "kuaishou",
    "ks": "kuaishou",
    "快手": "kuaishou",
    "channels": "channels",
    "wechat_channels": "channels",
    "wechat": "channels",
    "wx": "channels",
    "视频号": "channels",
    "微信视频号": "channels",
}

_RULE_PLATFORM_MAP: Dict[str, str] = {
    "douyin": "douyin",
    "xiaohongshu": "xiaohongshu",
    "bilibili": "bilibili",
    "kuaishou": "kuaishou",
    "channels": "wechat_channels",
}

_MEDIA_EXTS = {".mp4", ".mov", ".m4v", ".webm", ".png", ".jpg", ".jpeg", ".webp", ".gif"}
_VIDEO_EXTS = {".mp4", ".mov", ".m4v", ".webm"}
_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif"}

_HASHTAG_RE = re.compile(r"(?<![A-Za-z0-9_])#([^\s#\[\]<>]{1,32})")
_SCHEDULE_LINE_RE = re.compile(r"^\s*\*{0,2}(?:定时|定时发布|排期|schedule)\*{0,2}\s*[:：]\s*\*{0,2}\s*(.+?)\s*\*{0,2}$", re.I)
_TITLE_LINE_RE = re.compile(r"^\s*\*{0,2}(?:标题|title)\*{0,2}\s*[:：]\s*\*{0,2}\s*(.+?)\s*\*{0,2}$", re.I)
_TYPE_LINE_RE = re.compile(r"^\s*\*{0,2}(?:类型|形态|发布形态|type|publish_type)\*{0,2}\s*[:：]\s*\*{0,2}\s*(.+?)\s*\*{0,2}$", re.I)
_TAGS_LINE_RE = re.compile(r"^\s*\*{0,2}(?:话题|标签|tags?)\*{0,2}\s*[:：]\s*\*{0,2}\s*(.+?)\s*\*{0,2}$", re.I)
_SKIP_LINE_RE = re.compile(r"^\s*(?:\*{0,2})?(?:skip|跳过|不发布|status\s*[:：]\s*skip)(?:\*{0,2})?\s*$", re.I)


def normalize_manifest_platform(raw: str) -> Optional[str]:
    """归一化平台标识到 5 平台标准名（douyin/xiaohongshu/bilibili/kuaishou/channels）。"""
    key = str(raw or "").strip().lower()
    if not key:
        return None
    return _PLATFORM_ALIAS_MAP.get(key)


def _dedupe_tags(raw_tags: List[str]) -> List[str]:
    out: List[str] = []
    seen: set[str] = set()
    for item in raw_tags:
        clean = str(item or "").strip().lstrip("#").strip()
        if not clean:
            continue
        low = clean.lower()
        if low not in seen:
            seen.add(low)
            out.append(clean)
    return out


def _extract_tags_from_line(text: str) -> List[str]:
    found = _HASHTAG_RE.findall(text)
    if found:
        return _dedupe_tags(found)
    parts = re.split(r"[,，、\s]+", text.strip())
    return _dedupe_tags(parts)


def _parse_section_lines(lines: List[str], *, is_override: bool) -> Dict[str, Any]:
    title = ""
    schedule_at = ""
    publish_type = ""
    skip = False
    explicit_tags: List[str] = []
    body_lines: List[str] = []
    for raw_line in lines:
        s = raw_line.strip()
        if not s:
            if body_lines:
                body_lines.append("")
            continue
        if is_override and _SKIP_LINE_RE.match(s):
            skip = True
            continue
        if s.startswith("# ") and not is_override and not title:
            title = s[2:].strip()
            continue
        if is_override and s.startswith("### ") and not title:
            title = s[4:].strip()
            continue
        m_sched = _SCHEDULE_LINE_RE.match(s)
        if m_sched:
            schedule_at = m_sched.group(1).strip()
            continue
        m_title = _TITLE_LINE_RE.match(s)
        if m_title:
            title = m_title.group(1).strip()
            continue
        m_type = _TYPE_LINE_RE.match(s)
        if m_type:
            publish_type = m_type.group(1).strip().lower()
            continue
        m_tags = _TAGS_LINE_RE.match(s)
        if m_tags:
            explicit_tags.extend(_extract_tags_from_line(m_tags.group(1)))
            continue
        if re.fullmatch(r"(?:#[^\s#\[\]<>]{1,32}\s*)+", s):
            explicit_tags.extend(_HASHTAG_RE.findall(s))
            continue
        body_lines.append(raw_line.rstrip())
    body = "\n".join(body_lines).strip()
    inline_tags = _HASHTAG_RE.findall(body)
    tags = _dedupe_tags(explicit_tags + inline_tags)
    return {
        "title": title,
        "body": body,
        "tags": tags,
        "schedule_at": schedule_at,
        "publish_type": publish_type,
        "skip": skip,
    }


def parse_markdown_brief(markdown_text: str) -> Dict[str, Any]:
    """解析统一 ``发布素材.md``：提取全局标题/正文/#话题/定时及 5 平台专属覆写段与 skip 标记。"""
    text = str(markdown_text or "").replace("\r\n", "\n").replace("\r", "\n")
    global_lines: List[str] = []
    override_blocks: Dict[str, List[str]] = {}
    current_platform: Optional[str] = None

    for line in text.split("\n"):
        stripped = line.strip()
        if stripped.startswith("## "):
            heading = stripped[3:].strip()
            heading_key = re.split(r"[\s（(【\[]", heading, maxsplit=1)[0]
            plat = normalize_manifest_platform(heading) or normalize_manifest_platform(heading_key)
            if plat:
                current_platform = plat
                override_blocks.setdefault(plat, [])
                continue
        if current_platform is not None:
            override_blocks[current_platform].append(line)
        else:
            global_lines.append(line)

    base = _parse_section_lines(global_lines, is_override=False)
    overrides: Dict[str, Dict[str, Any]] = {}
    for plat, lines in override_blocks.items():
        overrides[plat] = _parse_section_lines(lines, is_override=True)

    return {
        "title": base["title"],
        "body": base["body"],
        "tags": base["tags"],
        "schedule_at": base["schedule_at"],
        "publish_type": base["publish_type"],
        "platform_overrides": overrides,
    }


def _normalize_bj_schedule(raw: str) -> Tuple[Optional[str], Optional[str], Optional[str]]:
    """规范化为 +08:00 北京时间 ISO8601。返回 ``(iso_str, display_str, err_msg)``。"""
    s = str(raw or "").strip()
    if not s:
        return None, None, None
    dt: Optional[datetime] = None
    iso_cand = s.replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(iso_cand)
        dt = parsed.replace(tzinfo=TZ_CN) if parsed.tzinfo is None else parsed.astimezone(TZ_CN)
    except ValueError:
        dt = None
    if dt is None:
        norm = s.replace("/", "-").replace("T", " ")
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
            try:
                dt = datetime.strptime(norm, fmt).replace(tzinfo=TZ_CN)
                break
            except ValueError:
                continue
    if dt is None:
        return None, None, f"定时发布时间格式无效「{s}」，请使用 YYYY-MM-DD HH:MM 或 +08:00 ISO 时间"
    if dt <= datetime.now(TZ_CN):
        return (
            dt.isoformat(timespec="seconds"),
            dt.strftime("%Y-%m-%d %H:%M"),
            f"定时发布时间「{dt.strftime('%Y-%m-%d %H:%M')}」已早于当前北京时间",
        )
    return dt.isoformat(timespec="seconds"), dt.strftime("%Y-%m-%d %H:%M"), None


def _strip_forbidden_words(text: str, words: List[str]) -> str:
    cleaned = text
    for w in sorted({w for w in words if w}, key=len, reverse=True):
        cleaned = cleaned.replace(w, "")
    return re.sub(r"[ \t]{2,}", " ", cleaned).strip()


def _resolve_media_path(
    owner_id: str, ref: str, *, allow_local_paths: bool
) -> Tuple[Optional[str], Optional[Path], Optional[str]]:
    clean = str(ref or "").strip()
    if not clean:
        return None, None, None
    try:
        kind, fp = ml_mod.resolve_any_media_for_owner(owner_id, clean)
        return kind, fp, None
    except (FileNotFoundError, ValueError):
        pass
    if allow_local_paths:
        cand = Path(clean)
        if cand.is_file() and cand.suffix.lower() in _MEDIA_EXTS:
            kind = "video" if cand.suffix.lower() in _VIDEO_EXTS else "image"
            return kind, cand, None
    return None, None, f"媒体素材不存在或无权访问：{clean}"


def _inspect_media_and_cover(
    *,
    owner_id: str,
    platform_id: str,
    rule_platform: str,
    media_refs: List[str],
    cover_ref: str,
    allow_local_paths: bool,
) -> Tuple[Dict[str, Any], List[Dict[str, Any]], List[Dict[str, Any]], List[str]]:
    errors: List[Dict[str, Any]] = []
    warnings: List[Dict[str, Any]] = []
    hints: List[str] = []
    non_faststart: List[Dict[str, Any]] = []
    first_img: Optional[Path] = None
    resolved_items: List[Dict[str, str]] = []

    for ref in media_refs:
        kind, fp, err = _resolve_media_path(owner_id, ref, allow_local_paths=allow_local_paths)
        if err or fp is None or kind is None:
            errors.append({"platform": platform_id, "code": "MEDIA_NOT_FOUND", "field": "media_refs", "message": err or f"素材无效：{ref}"})
            hints.append(f"[{platform_id}] 请确认素材「{ref}」已上传至素材库或路径有效")
            continue
        resolved_items.append({"ref": ref, "kind": kind, "file_name": fp.name})
        if kind == "video":
            chk = mp_mod.check_mp4_faststart(str(fp))
            if chk.get("faststart") is False:
                non_faststart.append({"ref": ref, "file_name": fp.name, "reason": chk.get("reason", "")})
                warnings.append({
                    "platform": platform_id,
                    "code": "MP4_NO_FASTSTART",
                    "field": "media_refs",
                    "message": f"视频「{fp.name}」未启用 MP4 faststart（moov 在尾部），建议无损前置 moov",
                })
                hints.append(f"[{platform_id}] 对视频「{fp.name}」执行 POST /api/publish/faststart 或 ffmpeg -c copy -movflags +faststart")
        elif kind == "image" and first_img is None:
            first_img = fp

    cover_fp: Optional[Path] = None
    if (cover_ref or "").strip():
        ckind, cfp, cerr = _resolve_media_path(owner_id, cover_ref.strip(), allow_local_paths=allow_local_paths)
        if cerr or cfp is None:
            errors.append({"platform": platform_id, "code": "COVER_NOT_FOUND", "field": "cover_ref", "message": cerr or "封面素材无效"})
            hints.append(f"[{platform_id}] 请提供可访问的封面图片素材")
        elif ckind != "image":
            errors.append({"platform": platform_id, "code": "COVER_NOT_IMAGE", "field": "cover_ref", "message": "封面必须是图片素材"})
            hints.append(f"[{platform_id}] 将 cover_ref 替换为 PNG/JPEG/WEBP 图片")
        else:
            cover_fp = cfp
    elif first_img is not None:
        cover_fp = first_img

    cover_advice: Optional[Dict[str, Any]] = None
    if cover_fp is not None:
        dim = mp_mod.inspect_image_dimensions(str(cover_fp), platform=rule_platform)
        if dim.get("ok"):
            adv = dim.get("advice")
            cover_advice = {
                "width": dim["width"],
                "height": dim["height"],
                "ratio": dim["ratio"],
                "orientation": dim["orientation"],
                "advice": adv,
            }
            if isinstance(adv, dict) and not adv.get("suitable", True):
                hint_txt = str(adv.get("hint") or "").strip()
                if hint_txt:
                    warnings.append({"platform": platform_id, "code": "COVER_RATIO_MISMATCH", "field": "cover_ref", "message": hint_txt})
                    hints.append(f"[{platform_id}] 调整封面比例：{hint_txt}")

    return {"resolved": resolved_items, "non_faststart": non_faststart, "cover_advice": cover_advice}, errors, warnings, hints


def _compile_single_platform(
    *,
    owner_id: str,
    platform_id: str,
    raw_title: str,
    raw_body: str,
    raw_tags: List[str],
    raw_schedule: str,
    raw_publish_type: str,
    media_refs: List[str],
    cover_ref: str,
    allow_local_paths: bool,
) -> Tuple[Dict[str, Any], List[Dict[str, Any]], List[Dict[str, Any]], List[str]]:
    rule_pid = _RULE_PLATFORM_MAP[platform_id]
    rule = pf_mod.get_platform_publish_rule(rule_pid)
    pname = str(rule.get("name") or platform_id)
    ptype = pf_mod._normalize_publish_type(rule_pid, raw_publish_type)

    errors: List[Dict[str, Any]] = []
    warnings: List[Dict[str, Any]] = []
    hints: List[str] = []

    if ptype not in rule["publish_types"]:
        errors.append({
            "platform": platform_id,
            "code": "UNSUPPORTED_PUBLISH_TYPE",
            "field": "publish_type",
            "message": f"{pname}不支持发布形态「{ptype}」，可选：{', '.join(rule['publish_types'])}",
        })
        hints.append(f"[{platform_id}] 将 publish_type 调整为 {', '.join(rule['publish_types'])} 之一")

    clean_title = (raw_title or "").strip()
    clean_body = (raw_body or "").strip()
    clean_tags = _dedupe_tags(raw_tags)

    if not clean_title and not clean_body:
        errors.append({"platform": platform_id, "code": "EMPTY_CONTENT", "field": "title", "message": f"{pname}标题与正文不可同时为空"})
        hints.append(f"[{platform_id}] 补充标题或正文后再重新编译")

    compliance = xhs_studio.check_xhs_compliance(
        clean_title,
        clean_body,
        tags=clean_tags,
        max_title_len=int(rule["title_max_len"]),
        platform_name=pname,
    )
    high_words: List[str] = []
    for f in compliance.get("findings") or []:
        if f.get("severity") == "high":
            high_words.extend(f.get("words") or [])
    if high_words:
        uniq_hw = sorted(set(high_words))
        errors.append({
            "platform": platform_id,
            "code": "COMPLIANCE_FORBIDDEN_WORDS",
            "field": "content",
            "message": f"{pname}文案检出高危违禁/导流词：{', '.join(uniq_hw)}",
        })
        hints.append(f"[{platform_id}] 删除或替换高危违禁/导流词（{', '.join(uniq_hw)}），改用客观表达或站内互动")

    sanitized_title = _strip_forbidden_words(clean_title, high_words)
    sanitized_body = _strip_forbidden_words(clean_body, high_words)

    title_max = int(rule["title_max_len"])
    content_max = int(rule["content_max_len"])
    tags_max = int(rule["max_tags"])
    truncated_fields: List[str] = []

    final_title = sanitized_title
    if len(final_title) > title_max:
        warnings.append({
            "platform": platform_id,
            "code": "TITLE_TRUNCATED",
            "field": "title",
            "message": f"{pname}标题超长（{len(final_title)}/{title_max} 字），已确定性截断至 {title_max} 字",
        })
        hints.append(f"[{platform_id}] 精简标题至 ≤{title_max} 字以避免自动截断丢失卖点")
        final_title = final_title[:title_max]
        truncated_fields.append("title")

    final_body = sanitized_body
    if len(final_body) > content_max:
        warnings.append({
            "platform": platform_id,
            "code": "CONTENT_TRUNCATED",
            "field": "body",
            "message": f"{pname}正文超长（{len(final_body)}/{content_max} 字），已确定性截断至 {content_max} 字",
        })
        hints.append(f"[{platform_id}] 精简正文至 ≤{content_max} 字")
        final_body = final_body[:content_max]
        truncated_fields.append("body")

    final_tags = clean_tags
    if len(final_tags) > tags_max:
        warnings.append({
            "platform": platform_id,
            "code": "TAGS_TRUNCATED",
            "field": "tags",
            "message": f"{pname}话题数量超限（{len(final_tags)}/{tags_max}），已保留前 {tags_max} 个",
        })
        hints.append(f"[{platform_id}] 将话题标签收敛至 ≤{tags_max} 个核心词")
        final_tags = final_tags[:tags_max]
        truncated_fields.append("tags")

    sched_iso, sched_disp, sched_err = _normalize_bj_schedule(raw_schedule)
    if sched_err:
        errors.append({"platform": platform_id, "code": "INVALID_SCHEDULE", "field": "schedule_at", "message": sched_err})
        hints.append(f"[{platform_id}] 使用未来北京时间 YYYY-MM-DD HH:MM 或 +08:00 ISO 格式（{rule['schedule_hint']}）")

    media_info, m_err, m_warn, m_hints = _inspect_media_and_cover(
        owner_id=owner_id,
        platform_id=platform_id,
        rule_platform=rule_pid,
        media_refs=media_refs,
        cover_ref=cover_ref,
        allow_local_paths=allow_local_paths,
    )
    errors.extend(m_err)
    warnings.extend(m_warn)
    hints.extend(m_hints)

    bundle = {
        "platform": platform_id,
        "platform_name": pname,
        "publish_type": ptype,
        "title": final_title,
        "body": final_body,
        "tags": final_tags,
        "schedule_at": sched_iso or "",
        "schedule_display": sched_disp or "",
        "media_refs": list(media_refs),
        "cover_ref": (cover_ref or "").strip(),
        "truncated_fields": truncated_fields,
        "forbidden_words_removed": sorted(set(high_words)),
        "compliance": {"score": compliance.get("score", 100), "level": compliance.get("level", "safe"), "hit_count": compliance.get("hit_count", 0)},
        "limits": {"title_max_len": title_max, "content_max_len": content_max, "max_tags": tags_max},
        "media_preflight": media_info,
        "ready": len(errors) == 0,
    }
    return bundle, errors, warnings, hints


def compile_multiplatform_manifest(
    *,
    owner_id: str,
    title: str = "",
    body: str = "",
    tags: Optional[List[str]] = None,
    markdown_brief: str = "",
    platforms: Optional[List[str]] = None,
    media_refs: Optional[List[str]] = None,
    cover_ref: str = "",
    schedule_at: str = "",
    publish_type: str = "video",
    allow_local_paths: bool = True,
) -> Dict[str, Any]:
    """确定性多平台编译入口：将统一母稿/字段编译为所选平台的合规则发布包并输出硬门禁自愈信息。"""
    oid = str(owner_id or "").strip()
    if not oid:
        raise ValueError("owner_id 不能为空")

    parsed = parse_markdown_brief(markdown_brief) if (markdown_brief or "").strip() else {
        "title": "",
        "body": "",
        "tags": [],
        "schedule_at": "",
        "publish_type": "",
        "platform_overrides": {},
    }

    base_title = (title or "").strip() or parsed["title"]
    base_body = (body or "").strip() or parsed["body"]
    base_tags = _dedupe_tags((list(tags) if tags is not None else []) + parsed["tags"])
    base_schedule = (schedule_at or "").strip() or parsed["schedule_at"]
    base_ptype = (publish_type or "").strip() or parsed["publish_type"] or "video"
    overrides: Dict[str, Dict[str, Any]] = parsed["platform_overrides"]

    errors: List[Dict[str, Any]] = []
    warnings: List[Dict[str, Any]] = []
    fix_hints: List[str] = []

    target_platforms: List[str] = []
    if platforms:
        seen_p: set[str] = set()
        for raw_p in platforms:
            norm_p = normalize_manifest_platform(raw_p)
            if not norm_p:
                errors.append({"platform": str(raw_p), "code": "UNKNOWN_PLATFORM", "field": "platforms", "message": f"不支持的平台：{raw_p}"})
                fix_hints.append(f"请将平台调整为 {', '.join(SUPPORTED_PLATFORMS)} 之一")
                continue
            if norm_p not in seen_p:
                seen_p.add(norm_p)
                target_platforms.append(norm_p)
    else:
        target_platforms = list(SUPPORTED_PLATFORMS)

    clean_media_refs = [str(x).strip() for x in (media_refs or []) if str(x).strip()]
    bundles: Dict[str, Dict[str, Any]] = {}
    compiled_platforms: List[str] = []
    skipped_platforms: List[str] = []

    for pid in target_platforms:
        ov = overrides.get(pid) or {}
        if ov.get("skip"):
            skipped_platforms.append(pid)
            continue
        p_title = (ov.get("title") or "").strip() or base_title
        p_body = (ov.get("body") or "").strip() or base_body
        p_tags = _dedupe_tags(list(ov.get("tags") or []) + base_tags) if ov.get("tags") else base_tags
        p_sched = (ov.get("schedule_at") or "").strip() or base_schedule
        p_type = (ov.get("publish_type") or "").strip() or base_ptype

        bundle, p_err, p_warn, p_hints = _compile_single_platform(
            owner_id=oid,
            platform_id=pid,
            raw_title=p_title,
            raw_body=p_body,
            raw_tags=p_tags,
            raw_schedule=p_sched,
            raw_publish_type=p_type,
            media_refs=clean_media_refs,
            cover_ref=cover_ref,
            allow_local_paths=allow_local_paths,
        )
        bundles[pid] = bundle
        compiled_platforms.append(pid)
        errors.extend(p_err)
        warnings.extend(p_warn)
        fix_hints.extend(p_hints)

    dedup_hints = list(dict.fromkeys(fix_hints))
    return {
        "ok": len(errors) == 0,
        "manifest_id": f"mf_{uuid.uuid4().hex[:12]}",
        "owner_id": oid,
        "compiled_at": datetime.now(TZ_CN).isoformat(timespec="seconds"),
        "platforms": compiled_platforms,
        "skipped_platforms": skipped_platforms,
        "bundles": bundles,
        "errors": errors,
        "warnings": warnings,
        "fix_hints": dedup_hints,
    }
