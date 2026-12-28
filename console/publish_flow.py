# -*- coding: utf-8 -*-
"""全平台统一发布流程规范与服务端 4 步前置条件门禁引擎。

所有平台（抖音 / 小红书 / B站 / 快手 / 视频号）共享同一套严格顺序的 4 步发布流程：
  1. ``account``（账号与发布形态）：必须绑定并选中本平台托管账号且具备有效 Cookie，选定合规发布形态；
  2. ``media``（准备媒体素材）：严格按发布形态校验当前租户自有媒体素材（视频=1段视频，图文=1..N张图，日常=1段视频或1..12张图），可选封面必为图片；
  3. ``copy``（完善文案与合规）：标题或正文非空、标题字数不超本平台上限、无高危广告法/导流违禁词；
  4. ``publish``（配置选项并发布）：可见性合法、定时发布满足本平台时间窗约束后方可最终提交。
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from . import accounts as acc_mod
from . import media_library as ml_mod
from . import media_preflight as mp_mod
from .platforms import douyin_publish as dy_pub
from .platforms import normalize_platform_id, xhs_studio
from .platforms.xhs_protocol import XHSProtocolSession

PLATFORM_PUBLISH_RULES: Dict[str, Dict[str, Any]] = {
    "douyin": {
        "name": "抖音",
        "publish_types": ("video", "image_text", "daily"),
        "title_max_len": 30,
        "content_max_len": 1000,
        "max_images": 35,
        "max_daily_images": 12,
        "max_tags": 10,
        "visibility_options": list(dy_pub.DOUYIN_VISIBILITY_OPTIONS),
        "schedule_hint": "北京时间当前时间 2 小时后 ~ 14 天内",
        "supports_direct_submit": True,
    },
    "xiaohongshu": {
        "name": "小红书",
        "publish_types": ("image", "video"),
        "title_max_len": 20,
        "content_max_len": 2000,
        "max_images": 18,
        "max_daily_images": 18,
        "max_tags": 10,
        "visibility_options": ["仅自己可见", "公开可见", "仅互关好友可见"],
        "schedule_hint": "北京时间当前时间 1 小时后 ~ 14 天内",
        "supports_direct_submit": True,
    },
    "bilibili": {
        "name": "B站",
        "publish_types": ("video", "image_text"),
        "title_max_len": 80,
        "content_max_len": 2000,
        "max_images": 9,
        "max_daily_images": 9,
        "max_tags": 10,
        "visibility_options": ["公开可见", "仅自己可见"],
        "schedule_hint": "北京时间当前时间 2 小时后 ~ 15 天内",
        "supports_direct_submit": False,
    },
    "kuaishou": {
        "name": "快手",
        "publish_types": ("video", "image_text"),
        "title_max_len": 50,
        "content_max_len": 1000,
        "max_images": 31,
        "max_daily_images": 12,
        "max_tags": 10,
        "visibility_options": ["公开可见", "仅互关好友可见", "仅自己可见"],
        "schedule_hint": "北京时间当前时间 2 小时后 ~ 14 天内",
        "supports_direct_submit": False,
    },
    "wechat_channels": {
        "name": "视频号",
        "publish_types": ("video", "image_text"),
        "title_max_len": 60,
        "content_max_len": 1000,
        "max_images": 9,
        "max_daily_images": 9,
        "max_tags": 10,
        "visibility_options": ["公开可见", "仅自己可见"],
        "schedule_hint": "北京时间当前时间 1 小时后 ~ 14 天内",
        "supports_direct_submit": False,
    },
}


def get_platform_publish_rule(platform: str) -> Dict[str, Any]:
    pid = normalize_platform_id(platform)
    rule = PLATFORM_PUBLISH_RULES.get(pid)
    if rule:
        return {"platform_id": pid, **rule}
    return {
        "platform_id": pid,
        "name": pid,
        "publish_types": ("video", "image_text"),
        "title_max_len": 60,
        "content_max_len": 1500,
        "max_images": 18,
        "max_daily_images": 12,
        "max_tags": 10,
        "visibility_options": ["公开可见", "仅自己可见"],
        "schedule_hint": "北京时间 2 小时后 ~ 14 天内",
        "supports_direct_submit": False,
    }


def _normalize_publish_type(platform_id: str, raw: str) -> str:
    p = (raw or "").strip().lower()
    if platform_id == "xiaohongshu" and p == "image_text":
        return "image"
    if platform_id != "xiaohongshu" and p == "image":
        return "image_text"
    return p or ("image" if platform_id == "xiaohongshu" else "video")


def evaluate_publish_preflight(
    *,
    owner_id: str,
    is_admin: bool,
    platform: str,
    publish_type: str,
    account_id: str = "",
    media_refs: Optional[List[str]] = None,
    cover_ref: str = "",
    title: str = "",
    content: str = "",
    tags: Optional[List[str]] = None,
    visibility: str = "仅自己可见",
    schedule_at: str = "",
) -> Dict[str, Any]:
    """执行跨平台统一的 4 步发布前置条件检查（不触发外部网络，纯强隔离校验）。"""
    rule = get_platform_publish_rule(platform)
    pid = rule["platform_id"]
    pname = rule["name"]
    ptype = _normalize_publish_type(pid, publish_type)

    # ---------------- 第 1 步：账号与发布形态 ----------------
    step1_issues: List[str] = []
    acct_obj = None
    if ptype not in rule["publish_types"]:
        step1_issues.append(
            f"{pname}不支持发布形态「{ptype}」，可选：{', '.join(rule['publish_types'])}"
        )

    st = acc_mod.store()
    aid = (account_id or "").strip()
    if aid:
        try:
            cand = st.get(aid)
        except KeyError:
            step1_issues.append(f"未找到指定的{pname}账号：{aid}")
            cand = None
        if cand is not None:
            cand_owner = str(getattr(cand, "owner_id", "") or "").strip()
            if not is_admin and cand_owner != owner_id:
                raise PermissionError(f"无权使用他人托管的{pname}账号")
            cand_plat = normalize_platform_id(getattr(cand, "platform", "douyin"))
            if cand_plat != pid:
                step1_issues.append(f"账号 {aid} 属于平台 {cand_plat}，与当前目标平台 {pname} 不匹配")
            elif not getattr(cand, "cookies", None):
                step1_issues.append(f"账号「{getattr(cand, 'name', aid)}」缺少有效登录 Cookie，请重新扫码绑定")
            else:
                acct_obj = cand
    else:
        owned = st.list(owner_id=owner_id, is_admin=is_admin, platform=pid)
        valid = [a for a in owned if getattr(a, "cookies", None)]
        if valid:
            acct_obj = next((a for a in valid if getattr(a, "enabled", True)), valid[0])
        else:
            step1_issues.append(f"尚未绑定任何有效的{pname}账号，请先完成本平台账号绑定")

    step1_done = len(step1_issues) == 0

    # ---------------- 第 2 步：准备媒体素材 ----------------
    step2_issues: List[str] = []
    media_warnings: List[str] = []
    non_faststart_assets: List[Dict[str, Any]] = []
    cover_advice: Optional[Dict[str, Any]] = None
    refs = [str(x).strip() for x in (media_refs or []) if str(x).strip()]
    resolved_kinds: List[str] = []
    first_image_fp: Any = None
    if not refs:
        if ptype == "video":
            step2_issues.append("请先准备 1 段视频素材（可从素材库选用、本地上传或 Muse 一键生成视频）")
        elif ptype in ("image", "image_text"):
            step2_issues.append("请至少准备 1 张图片素材（可从素材库选用、本地上传、制作封面或 Muse 一键生成图文）")
        else:
            step2_issues.append("请先准备 1 段短视频或 1~12 张图片素材")
    else:
        for idx, ref in enumerate(refs, 1):
            try:
                kind, fp = ml_mod.resolve_any_media_for_owner(owner_id, ref)
                resolved_kinds.append(kind)
                if kind == "video":
                    chk = mp_mod.check_mp4_faststart(str(fp))
                    if chk.get("faststart") is False:
                        aid = fp.stem if getattr(fp, "stem", "").startswith("ma_") else ""
                        non_faststart_assets.append({
                            "ref": ref,
                            "asset_id": aid,
                            "file_name": fp.name,
                            "moov_offset": chk.get("moov_offset"),
                            "mdat_offset": chk.get("mdat_offset"),
                            "reason": chk.get("reason") or "",
                        })
                        media_warnings.append(
                            f"视频素材「{fp.name}」未启用 MP4 faststart（moov 位于尾部），小红书/抖音上传时可能转码失败或不出表单，建议先执行 faststart 无损优化"
                        )
                elif kind == "image" and first_image_fp is None:
                    first_image_fp = fp
            except FileNotFoundError:
                step2_issues.append(f"第 {idx} 个媒体素材不存在或无权访问")
            except ValueError as exc:
                step2_issues.append(f"第 {idx} 个媒体素材无效：{exc}")

        if not step2_issues:
            if ptype == "video":
                if len(resolved_kinds) != 1 or resolved_kinds[0] != "video":
                    step2_issues.append("视频发布需要且仅需 1 段视频素材（MP4 / MOV / WebM）")
            elif ptype in ("image", "image_text"):
                if any(k != "image" for k in resolved_kinds):
                    step2_issues.append("图文发布仅允许图片素材，请移除视频素材")
                elif len(resolved_kinds) > int(rule["max_images"]):
                    step2_issues.append(f"{pname}图文单次最多支持 {rule['max_images']} 张图片")
            elif ptype == "daily":
                has_v = any(k == "video" for k in resolved_kinds)
                has_i = any(k == "image" for k in resolved_kinds)
                if has_v and has_i:
                    step2_issues.append("日常发布不可同时混选视频与图片，请选 1 段短视频或 1~12 张图片")
                elif has_v and len(resolved_kinds) > 1:
                    step2_issues.append("日常视频模式每次仅支持 1 段短视频")
                elif has_i and len(resolved_kinds) > int(rule["max_daily_images"]):
                    step2_issues.append(f"日常图片模式最多支持 {rule['max_daily_images']} 张图片")

    cover_fp_for_check: Any = None
    if (cover_ref or "").strip():
        try:
            ckind, cfp = ml_mod.resolve_any_media_for_owner(owner_id, cover_ref.strip())
            if ckind != "image":
                step2_issues.append("自定义封面必须是图片素材")
            else:
                cover_fp_for_check = cfp
        except FileNotFoundError:
            step2_issues.append("所选自定义封面不存在或无权访问")
        except ValueError as exc:
            step2_issues.append(f"自定义封面无效：{exc}")
    elif first_image_fp is not None:
        cover_fp_for_check = first_image_fp

    if cover_fp_for_check is not None:
        dim_info = mp_mod.inspect_image_dimensions(str(cover_fp_for_check), platform=pid)
        if dim_info.get("ok"):
            plat_adv = dim_info.get("advice")
            cover_advice = {
                "width": dim_info["width"],
                "height": dim_info["height"],
                "ratio": dim_info["ratio"],
                "orientation": dim_info["orientation"],
                "advice": plat_adv,
            }
            if isinstance(plat_adv, dict) and not plat_adv.get("suitable", True):
                hint = str(plat_adv.get("hint") or "").strip()
                if hint:
                    media_warnings.append(hint)

    step2_done = step1_done and len(step2_issues) == 0

    # ---------------- 第 3 步：完善文案与合规 ----------------
    step3_issues: List[str] = []
    clean_title = (title or "").strip()
    clean_content = (content or "").strip()
    clean_tags = [str(t).strip().lstrip("#") for t in (tags or []) if str(t).strip()]

    if not clean_title and not clean_content:
        step3_issues.append("请填写作品标题或正文（支持 AI 一键成稿、标题裂变与精修）")
    if len(clean_title) > int(rule["title_max_len"]):
        step3_issues.append(f"{pname}标题不可超过 {rule['title_max_len']} 字（当前 {len(clean_title)} 字）")
    if len(clean_content) > int(rule["content_max_len"]):
        step3_issues.append(f"{pname}正文不可超过 {rule['content_max_len']} 字（当前 {len(clean_content)} 字）")
    if len(clean_tags) > int(rule["max_tags"]):
        step3_issues.append(f"{pname}单条最多添加 {rule['max_tags']} 个话题标签")

    compliance = xhs_studio.check_xhs_compliance(
        clean_title,
        clean_content,
        tags=clean_tags,
        max_title_len=int(rule["title_max_len"]),
        platform_name=pname,
    )
    if compliance.get("level") == "danger":
        step3_issues.append(
            f"文案检出高危违禁/导流风险词（合规分 {compliance.get('score', 0)}），请先点击「一键安全替词」或手工修改"
        )

    step3_done = step2_done and len(step3_issues) == 0

    # ---------------- 第 4 步：配置选项并发布 ----------------
    step4_issues: List[str] = []
    if visibility and visibility not in rule["visibility_options"]:
        step4_issues.append(f"可见性「{visibility}」不受{pname}支持")

    sched_norm = ""
    if (schedule_at or "").strip():
        if pid == "xiaohongshu":
            _ms, serr = XHSProtocolSession.parse_schedule(schedule_at.strip())
            if serr:
                step4_issues.append(serr)
            else:
                sched_norm = schedule_at.strip()
        else:
            try:
                _ts, sched_norm = dy_pub.validate_douyin_schedule(schedule_at.strip())
            except ValueError as exc:
                step4_issues.append(str(exc))

    step4_done = step3_done and len(step4_issues) == 0

    steps = [
        {
            "id": "account",
            "index": 1,
            "title": "账号与发布形态",
            "done": step1_done,
            "unlocked": True,
            "issues": step1_issues,
        },
        {
            "id": "media",
            "index": 2,
            "title": "准备媒体素材",
            "done": step2_done,
            "unlocked": step1_done,
            "issues": step2_issues if step1_done else ["请先完成第 1 步：账号与发布形态"],
            "warnings": media_warnings,
        },
        {
            "id": "copy",
            "index": 3,
            "title": "完善文案与合规",
            "done": step3_done,
            "unlocked": step2_done,
            "issues": step3_issues if step2_done else ["请先完成第 2 步：准备媒体素材"],
        },
        {
            "id": "publish",
            "index": 4,
            "title": "配置选项并发布",
            "done": step4_done,
            "unlocked": step3_done,
            "issues": step4_issues if step3_done else ["请先完成第 3 步：完善文案与合规"],
        },
    ]

    first_blocking = next((s["id"] for s in steps if not s["done"]), None)
    return {
        "ok": True,
        "platform": pid,
        "platform_name": pname,
        "publish_type": ptype,
        "account_id": acct_obj.account_id if acct_obj else "",
        "can_publish": step4_done,
        "first_blocking_step": first_blocking,
        "steps": steps,
        "compliance": compliance,
        "scheduled_at": sched_norm,
        "rule": rule,
        "warnings": media_warnings,
        "media_preflight": {
            "non_faststart_assets": non_faststart_assets,
            "cover_advice": cover_advice,
            "warnings": media_warnings,
        },
    }
