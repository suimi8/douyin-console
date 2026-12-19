# -*- coding: utf-8 -*-
"""抖音作品发布引擎（支持视频 / 图文 / 日常 24h 动态发布、创作者中心登录态体检与 AI 文案生成）。

实现说明：
- 基于抖音创作者服务平台（``https://creator.douyin.com``）执行真实发布：
  * 视频发布（``publish_type="video"``）：支持 MP4/MOV/WebM 单视频 + 自定义封面 + 标题/正文/话题 + 可见性 + 定时发布；
  * 图文发布（``publish_type="image_text"``）：支持 1~35 张 PNG/JPG/WebP 多图 + 标题/正文/话题 + 可见性 + 定时发布；
  * 日常发布（``publish_type="daily"``）：支持 1~12 张图片或 1 段短视频，进入日常/24h 模式（如创作者端未展示独立日常开关则明确提示并自动补充 ``#日常`` 标签）；
- 合规边界（零越界）：
  * 严禁自动破解或绕过抖音创作者中心的滑块/短信/人机安全校验；一旦页面出现登录跳转或安全验证弹窗，立即停止并返回 ``need_verify=True`` 提示用户本人完成验证后重试。
"""
from __future__ import annotations

import asyncio
import json
import re
import secrets
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import httpx

from .. import publish_handoff
from . import xhs_studio

PUBLISH_EVIDENCE_ROOT = Path(__file__).resolve().parents[2] / "data" / "publish_evidence"

BJ_TZ = timezone(timedelta(hours=8))

DOUYIN_PUBLISH_TYPES = ("video", "image_text", "daily")
DOUYIN_VISIBILITY_OPTIONS = ("公开可见", "仅互关好友可见", "仅自己可见")
DOUYIN_COPY_STYLES = (
    "爆款短视频钩子",
    "图文种草干货",
    "轻松日常随拍",
    "口播情绪共鸣",
    "带货转化卖点",
    "知识科普拆解",
)

_CREATOR_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


def validate_douyin_schedule(schedule_at: str) -> Tuple[Optional[int], str]:
    """校验抖音定时发布时间（北京时间 UTC+8，需在当前时间 2 小时后至 14 天内）。"""
    raw = (schedule_at or "").strip()
    if not raw:
        return None, ""
    norm = raw.replace("T", " ")
    dt: Optional[datetime] = None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            dt = datetime.strptime(norm, fmt).replace(tzinfo=BJ_TZ)
            break
        except ValueError:
            continue
    if dt is None:
        raise ValueError("定时发布时间格式无效，请使用 YYYY-MM-DD HH:MM（北京时间）")

    now = datetime.now(BJ_TZ)
    delta_s = (dt - now).total_seconds()
    if delta_s < 2 * 3600:
        raise ValueError("抖音定时发布时间必须至少在当前时间 2 小时之后")
    if delta_s > 14 * 86400:
        raise ValueError("抖音定时发布时间不能超过 14 天")
    return int(dt.timestamp()), dt.strftime("%Y-%m-%d %H:%M")


def _build_cookie_header(cookies: Dict[str, str]) -> str:
    return "; ".join(
        f"{str(k).strip()}={str(v).strip()}"
        for k, v in (cookies or {}).items()
        if str(k).strip() and str(v or "").strip()
    )


async def check_douyin_creator_status(
    cookies: Dict[str, str],
    proxy_url: Optional[str] = None,
) -> Dict[str, Any]:
    """检测抖音托管账号的创作者中心（creator.douyin.com）登录态。"""
    if not cookies:
        return {
            "ok": True,
            "logged_in": False,
            "nickname": "",
            "uid": "",
            "avatar": "",
            "detail": "账号未包含有效 Cookie，请先扫码绑定抖音账号",
        }

    cookie_hdr = _build_cookie_header(cookies)
    if not cookie_hdr:
        return {
            "ok": True,
            "logged_in": False,
            "nickname": "",
            "uid": "",
            "avatar": "",
            "detail": "账号 Cookie 为空，请重新登录绑定",
        }

    headers = {
        "User-Agent": _CREATOR_UA,
        "Referer": "https://creator.douyin.com/creator-micro/home",
        "Accept": "application/json, text/plain, */*",
        "Cookie": cookie_hdr,
    }
    try:
        client_kw: Dict[str, Any] = {"timeout": 12.0, "follow_redirects": True}
        if proxy_url:
            client_kw["proxy"] = proxy_url
        async with httpx.AsyncClient(**client_kw) as client:
            resp = await client.get(
                "https://creator.douyin.com/web/api/media/user/info/",
                headers=headers,
            )
            if resp.status_code != 200:
                return {
                    "ok": True,
                    "logged_in": False,
                    "nickname": "",
                    "uid": "",
                    "avatar": "",
                    "detail": f"创作者中心接口返回 HTTP {resp.status_code}，请确认 Cookie 是否已过期",
                }
            try:
                data = resp.json()
            except Exception:
                return {
                    "ok": True,
                    "logged_in": False,
                    "nickname": "",
                    "uid": "",
                    "avatar": "",
                    "detail": "创作者中心返回了登录跳转页，请重新扫码更新抖音 Cookie",
                }
            user_obj = data.get("user") if isinstance(data, dict) else None
            if isinstance(user_obj, dict) and (user_obj.get("nickname") or user_obj.get("uid")):
                return {
                    "ok": True,
                    "logged_in": True,
                    "nickname": str(user_obj.get("nickname") or ""),
                    "uid": str(user_obj.get("uid") or ""),
                    "short_id": str(user_obj.get("short_id") or user_obj.get("unique_id") or ""),
                    "avatar": str(user_obj.get("avatar_thumb") or user_obj.get("avatar_larger") or ""),
                    "follower_count": int(user_obj.get("follower_count") or 0),
                    "detail": "创作者中心登录态正常，可立即发布视频/图文/日常",
                }
            msg = str(data.get("status_msg") or data.get("message") or "未获取到创作者登录态") if isinstance(data, dict) else "登录态无效"
            return {
                "ok": True,
                "logged_in": False,
                "nickname": "",
                "uid": "",
                "avatar": "",
                "detail": f"创作者中心未登录：{msg}",
            }
    except Exception as exc:
        return {
            "ok": True,
            "logged_in": False,
            "nickname": "",
            "uid": "",
            "avatar": "",
            "detail": f"检测创作者中心状态失败：{type(exc).__name__}: {exc}",
        }


def _fallback_douyin_copy(topic: str, publish_type: str, style: str, extra: str = "") -> Dict[str, Any]:
    clean_topic = (topic or "").strip() or "今日分享"
    type_label = {"video": "短视频", "image_text": "图文", "daily": "日常"}.get(publish_type, "作品")
    if publish_type == "daily":
        title = f"{clean_topic[:18]}｜今日份日常随拍"
        content = (
            f"记录一下今天的「{clean_topic}」瞬间 ✨\n"
            f"{(extra.strip() + chr(10)) if extra.strip() else ''}"
            "生活不用太完美，有当下的小确幸就够啦～你们今天都在忙什么？评论区聊聊 👇"
        )
        tags = ["日常", "生活碎片", clean_topic[:10], "随手拍"]
    elif publish_type == "image_text":
        title = f"一篇看懂「{clean_topic[:14]}」实用指南"
        content = (
            f"整理了关于「{clean_topic}」的 {style} 干货合集，左滑查看完整图文步骤 👉\n\n"
            "1️⃣ 先明确核心痛点，少走弯路\n"
            "2️⃣ 照着清单一步步落地，效率翻倍\n"
            "3️⃣ 收藏备用，后面随时翻看！\n"
            f"{(chr(10) + extra.strip()) if extra.strip() else ''}\n"
            "觉得有帮助记得点赞+收藏，有问题评论区问我～"
        )
        tags = [clean_topic[:10], "干货分享", "图文来了", "经验总结"]
    else:
        title = f"3秒看懂！{clean_topic[:18]}核心技巧"
        content = (
            f"一条{type_label}讲透「{clean_topic}」（风格：{style}）👇\n"
            "很多人一开始就踩了坑，其实抓住关键这三步就能明显拉开差距！\n"
            f"{(extra.strip() + chr(10)) if extra.strip() else ''}"
            "看到最后的记得点个小红心❤️ 评论区告诉我你想看哪部分拆解！"
        )
        tags = [clean_topic[:10], "实用技巧", "抖音短视频", "干货分享"]
    # 去重清洗标签
    uniq_tags: List[str] = []
    for t in tags:
        s = re.sub(r"[\s#]+", "", str(t or "")).strip()
        if s and s not in uniq_tags:
            uniq_tags.append(s)
    return {
        "title": title[:30],
        "content": content[:1000],
        "tags": uniq_tags[:6],
        "hook_tip": "前 3 秒/首图直接抛结果或反差，并在结尾加轻互动提问提升完播与评论率。",
    }


def _extract_json_block(text: str) -> Optional[Dict[str, Any]]:
    raw = (text or "").strip()
    if not raw:
        return None
    m = re.search(r"```(?:json)?\s*(\{[\s\S]*?\})\s*```", raw)
    cand = m.group(1) if m else raw
    if not cand.startswith("{"):
        i = cand.find("{")
        j = cand.rfind("}")
        if i >= 0 and j > i:
            cand = cand[i : j + 1]
    try:
        obj = json.loads(cand)
        return obj if isinstance(obj, dict) else None
    except Exception:
        return None


async def generate_douyin_copy(
    owner_id: str,
    *,
    topic: str,
    publish_type: str = "video",
    style: str = "爆款短视频钩子",
    extra: str = "",
    model: str = "",
) -> Dict[str, Any]:
    """调用 SaaS 统一大模型路由生成抖音视频/图文/日常专属标题、正文与话题标签。"""
    clean_topic = (topic or "").strip()
    if not clean_topic:
        raise ValueError("请填写主题或关键词")
    ptype = publish_type if publish_type in DOUYIN_PUBLISH_TYPES else "video"
    type_desc = {
        "video": "抖音短视频（重前3秒吸睛标题+简洁引导文案+精准热搜话题）",
        "image_text": "抖音图文作品（适合左右滑动阅读的干货清单与封面大标题）",
        "daily": "抖音日常 24 小时动态（口语化、真实轻松、低压力互动）",
    }[ptype]

    sys_prompt = (
        "你是资深抖音内容运营专家。请严格只输出一个 JSON 对象，不要包含额外解释。"
        "字段要求："
        '{"title":"不超过30字的作品标题","content":"不超过600字的抖音正文文案（适当换行和少量Emoji）",'
        '"tags":["3到5个不带#号的话题标签"],"hook_tip":"一句话开头或首图吸睛建议"}。'
        "严禁使用广告法极限词（如第一、绝对、最好、顶级、100%有效等）。"
    )
    user_prompt = (
        f"发布形态：{type_desc}\n"
        f"创作主题：{clean_topic}\n"
        f"写作风格：{style or '爆款短视频钩子'}\n"
        f"补充要求：{extra.strip() or '无'}\n"
        "请直接返回 JSON。"
    )

    used_llm = False
    used_model = ""
    warn = ""
    parsed: Optional[Dict[str, Any]] = None

    try:
        from ..llm_router import get_router

        rt = get_router()
        if rt is not None:
            call_kw: Dict[str, Any] = {
                "messages": [
                    {"role": "system", "content": sys_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                "temperature": 0.75,
                "max_tokens": 900,
            }
            if model.strip():
                call_kw["model"] = model.strip()
            res = await rt.chat(**call_kw)
            text = ""
            if isinstance(res, dict):
                text = str(res.get("content") or res.get("text") or "")
                used_model = str(res.get("model") or model or "")
            else:
                text = str(getattr(res, "content", "") or getattr(res, "text", "") or "")
                used_model = str(getattr(res, "model", "") or model or "")
            obj = _extract_json_block(text)
            if obj and (obj.get("title") or obj.get("content")):
                tags_raw = obj.get("tags") or []
                clean_tags = [
                    re.sub(r"[\s#]+", "", str(x)).strip()
                    for x in (tags_raw if isinstance(tags_raw, list) else [])
                    if str(x).strip()
                ][:8]
                parsed = {
                    "title": str(obj.get("title") or clean_topic)[:30],
                    "content": str(obj.get("content") or "")[:1000],
                    "tags": clean_tags,
                    "hook_tip": str(obj.get("hook_tip") or "")[:120],
                }
                used_llm = True
    except Exception as exc:
        warn = f"AI 大模型路由暂不可用，已切换高转化模板生成（{type(exc).__name__}）"

    if parsed is None:
        parsed = _fallback_douyin_copy(clean_topic, ptype, style, extra)
        if not warn:
            warn = "当前未配置可用大模型通道，已为你生成抖音专属结构化模板文案，可直接二次编辑。"

    compliance = xhs_studio.check_xhs_compliance(
        parsed.get("title", ""), parsed.get("content", "")
    )
    return {
        "ok": True,
        "parsed": parsed,
        "compliance": compliance,
        "used_llm": used_llm,
        "model": used_model,
        "warn": warn,
    }


async def generate_douyin_title_variants(
    owner_id: str,
    *,
    topic: str = "",
    publish_type: str = "video",
    current_title: str = "",
    content: str = "",
    count: int = 5,
) -> Dict[str, Any]:
    """AI 抖音爆款标题裂变器（一次产出 5 种不同点击钩子的 ≤30 字抖音标题）。"""
    seed = (topic or current_title or content[:40] or "").strip()
    if not seed:
        raise ValueError("请先填写主题、标题或正文后再裂变标题")
    cnt = max(3, min(int(count or 5), 8))
    ptype = publish_type if publish_type in DOUYIN_PUBLISH_TYPES else "video"
    type_name = {"video": "短视频", "image_text": "图文", "daily": "日常"}[ptype]

    sys_prompt = (
        "你是抖音高点击率标题专家。请严格只输出一个 JSON 对象："
        '{"titles":[{"angle":"4字角度如悬念钩子/数字干货/痛点反差/情绪共鸣/直接给结果","title":"不超过30字的抖音标题"}]}。'
        "严禁使用广告法极限词。"
    )
    user_prompt = (
        f"发布类型：抖音{type_name}\n"
        f"核心主题：{seed}\n"
        f"现有标题：{current_title or '无'}\n"
        f"正文摘要：{content[:260] or '无'}\n"
        f"请生成 {cnt} 个风格迥异的高点击率备选标题。"
    )

    used_llm = False
    variants: List[Dict[str, str]] = []
    try:
        from ..llm_router import get_router

        rt = get_router()
        if rt is not None:
            res = await rt.chat(
                messages=[
                    {"role": "system", "content": sys_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                temperature=0.85,
                max_tokens=600,
            )
            txt = str(res.get("content") or res.get("text") or "") if isinstance(res, dict) else str(getattr(res, "content", "") or "")
            obj = _extract_json_block(txt)
            arr = (obj or {}).get("titles") if isinstance(obj, dict) else None
            if isinstance(arr, list):
                for it in arr:
                    if isinstance(it, dict) and str(it.get("title") or "").strip():
                        variants.append(
                            {
                                "angle": str(it.get("angle") or "爆款钩子")[:10],
                                "title": str(it.get("title") or "").strip()[:30],
                            }
                        )
                if variants:
                    used_llm = True
    except Exception:
        pass

    if not variants:
        s = seed[:16]
        variants = [
            {"angle": "3秒悬念", "title": f"真后悔没早知道！{s}这样弄太香了"[:30]},
            {"angle": "数字干货", "title": f"3步搞定{s}，新手也能直接照抄"[:30]},
            {"angle": "痛点避坑", "title": f"别再踩坑了！关于{s}的真实实测"[:30]},
            {"angle": "反差对比", "title": f"同样的{s}，为什么别人效果翻倍？"[:30]},
            {"angle": "轻松种草", "title": f"今天把{s}彻底讲明白，建议收藏！"[:30]},
        ][:cnt]

    return {"ok": True, "titles": variants[:cnt], "used_llm": used_llm}


_REWRITE_MODE_PROMPTS = {
    "polish": "润色提升抖音表达节奏与吸引力，增强前3秒抓取力与结尾互动，保留核心意思。",
    "humanize": "去掉书面腔和 AI 味，改成真人面对面聊天的自然口语风格，短句为主。",
    "expand": "补充具体细节、场景画面感与实用步骤，让内容更扎实易收藏。",
    "shorten": "精简压缩为干脆利落的抖音短文案，每行只留一个重点。",
    "add_emoji": "合理穿插少量自然 Emoji 与分段空行，提升手机端视觉呼吸感。",
    "safe_fix": "重点排查并替换所有广告法极限词、诱导关注/私信等敏感限流词，改写为合规自然的表述。",
}


async def rewrite_douyin_content(
    owner_id: str,
    *,
    title: str = "",
    content: str,
    mode: str = "polish",
    publish_type: str = "video",
) -> Dict[str, Any]:
    """6 模式抖音正文 AI 快捷精修 + 合规体检。"""
    clean_content = (content or "").strip()
    if not clean_content:
        raise ValueError("正文不能为空")
    m = mode if mode in _REWRITE_MODE_PROMPTS else "polish"
    inst = _REWRITE_MODE_PROMPTS[m]

    used_llm = False
    new_title = (title or "").strip()
    new_content = clean_content

    try:
        from ..llm_router import get_router

        rt = get_router()
        if rt is not None:
            res = await rt.chat(
                messages=[
                    {
                        "role": "system",
                        "content": (
                            "你是抖音资深文案编辑。请严格只输出一个 JSON 对象："
                            '{"title":"改写后标题（不超过30字）","content":"改写后正文（不超过1000字）"}。'
                        ),
                    },
                    {
                        "role": "user",
                        "content": f"精修指令：{inst}\n原标题：{new_title}\n原正文：\n{clean_content}",
                    },
                ],
                temperature=0.65,
                max_tokens=900,
            )
            txt = str(res.get("content") or res.get("text") or "") if isinstance(res, dict) else str(getattr(res, "content", "") or "")
            obj = _extract_json_block(txt)
            if isinstance(obj, dict) and str(obj.get("content") or "").strip():
                if str(obj.get("title") or "").strip():
                    new_title = str(obj["title"]).strip()[:30]
                new_content = str(obj["content"]).strip()[:1000]
                used_llm = True
    except Exception:
        pass

    if not used_llm:
        if m == "safe_fix":
            # 本地规则安全替词兜底
            repl = {
                "最便宜": "高性价比",
                "最好用": "超顺手",
                "第一": "靠前",
                "绝对": "真的",
                "100%": "高概率",
                "顶级": "高阶",
                "全网最低": "超值",
                "根治": "改善",
                "加微信": "看主页了解",
                "私信我": "评论区交流",
            }
            for k, v in repl.items():
                new_title = new_title.replace(k, v)
                new_content = new_content.replace(k, v)
        elif m == "add_emoji":
            lines = [ln.strip() for ln in new_content.splitlines() if ln.strip()]
            icons = ["✨", "🔥", "💡", "👇", "✅", "❤️"]
            new_content = "\n".join(
                (f"{icons[i % len(icons)]} {ln}" if not any(ic in ln for ic in icons) else ln)
                for i, ln in enumerate(lines)
            )
        elif m == "shorten":
            lines = [ln.strip() for ln in new_content.splitlines() if ln.strip()]
            new_content = "\n".join(lines[:5])[:300]

    compliance = xhs_studio.check_xhs_compliance(new_title, new_content)
    return {
        "ok": True,
        "mode": m,
        "title": new_title,
        "content": new_content,
        "compliance": compliance,
        "used_llm": used_llm,
    }


def _cookies_to_playwright(cookies: Dict[str, str]) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for k, v in (cookies or {}).items():
        name = str(k or "").strip()
        val = str(v or "").strip()
        if not name or not val:
            continue
        for dom in (".douyin.com", ".creator.douyin.com"):
            out.append(
                {
                    "name": name,
                    "value": val,
                    "domain": dom,
                    "path": "/",
                    "secure": True,
                }
            )
    return out


async def _accept_dialog_safe(dialog: Any) -> None:
    try:
        await dialog.accept()
    except Exception:
        pass


def _attach_dialog_guard(page: Any) -> None:
    """自动接管 beforeunload / alert / confirm 弹窗，避免页面关闭或跳转被模态框永久卡死。"""

    def _on_dialog(dialog: Any) -> None:
        try:
            asyncio.create_task(_accept_dialog_safe(dialog))
        except Exception:
            pass

    try:
        page.on("dialog", _on_dialog)
    except Exception:
        pass


def _safe_path_token(raw: str, default: str = "default") -> str:
    tok = re.sub(r"[^a-zA-Z0-9._-]+", "_", str(raw or "").strip()).strip("._-")
    return tok[:64] if tok else default


async def _capture_publish_evidence(
    page: Any,
    owner_id: str = "default",
    account_id: str = "",
    stage: str = "pre_publish",
) -> str:
    """在点击发布前或命中风控停步时截屏留证，存入租户目录 data/publish_evidence/<owner_id>/。"""
    if page is None or not hasattr(page, "screenshot"):
        return ""
    try:
        safe_owner = _safe_path_token(owner_id, "default")
        safe_acct = _safe_path_token(account_id, "acct")
        safe_stage = _safe_path_token(stage, "pre_publish")
        out_dir = PUBLISH_EVIDENCE_ROOT / safe_owner
        out_dir.mkdir(parents=True, exist_ok=True)
        ts = datetime.now(BJ_TZ).strftime("%Y%m%d_%H%M%S")
        out_path = out_dir / f"douyin_{safe_acct}_{safe_stage}_{ts}_{secrets.token_hex(4)}.png"
        await page.screenshot(path=str(out_path))
        return str(out_path)
    except Exception:
        return ""


async def _detect_login_or_verify(page: Any) -> Optional[str]:
    """检测是否跳转登录页或弹出人机/短信安全校验（严禁绕过，直接返回可读原因）。"""
    try:
        url = (page.url or "").lower()
        if "login" in url or "passport" in url:
            return "抖音创作者中心需要重新登录，请先在账号管理中重新扫码绑定抖音账号"
        body_text = await page.evaluate(
            "() => (document.body && document.body.innerText ? document.body.innerText.slice(0, 1200) : '')"
        )
        txt = str(body_text or "")
        for kw in ("扫码登录", "验证码登录", "请完成安全验证", "人机验证", "滑动拼图", "短信验证"):
            if kw in txt:
                return f"抖音创作者中心触发了「{kw}」，请先在浏览器中完成本人验证或刷新账号 Cookie 后重试"
    except Exception:
        pass
    return None


_TOPIC_SUGGEST_SELECTORS = (
    ".mention-suggest-item",
    ".topic-item",
    '[class*="mention"] [class*="item"]',
    '[class*="hashtag"] li',
    'div[role="option"]',
)


async def _fill_body_and_topics(
    page: Any,
    body_loc: Any,
    body: str,
    tags: List[str],
) -> Dict[str, Any]:
    """填入正文并逐个模拟键盘键入 #话题、触发下拉联想/回车确认，最后回读 [data-mention] 核验。"""
    clean_body = (body or "").strip()
    clean_tags = [re.sub(r"[\s#]+", "", str(t)).strip() for t in (tags or []) if str(t).strip()][:8]
    warnings: List[str] = []

    await body_loc.click()
    if clean_body:
        await body_loc.fill(clean_body)

    keyboard = getattr(page, "keyboard", None)
    fallback_tags: List[str] = []
    for idx, tag in enumerate(clean_tags):
        sep = "\n" if (idx == 0 and clean_body) else (" " if idx > 0 else "")
        if sep and keyboard is not None:
            try:
                if sep == "\n" and hasattr(keyboard, "press"):
                    await keyboard.press("Enter")
                elif hasattr(keyboard, "type"):
                    await keyboard.type(sep, delay=20)
                elif hasattr(keyboard, "press"):
                    await keyboard.press("Space")
            except Exception:
                pass

        token = f"#{tag}"
        typed = False
        if keyboard is not None and hasattr(keyboard, "type"):
            try:
                await keyboard.type(token, delay=40)
                typed = True
            except Exception:
                typed = False
        if not typed and keyboard is not None and hasattr(keyboard, "insert_text"):
            try:
                await keyboard.insert_text(token)
                typed = True
            except Exception:
                typed = False
        if not typed and hasattr(body_loc, "type"):
            try:
                await body_loc.type(token)
                typed = True
            except Exception:
                typed = False
        if not typed:
            fallback_tags.append(tag)
            continue

        if hasattr(page, "wait_for_timeout"):
            await page.wait_for_timeout(400)

        picked = False
        for sel in _TOPIC_SUGGEST_SELECTORS:
            try:
                cand = page.locator(sel).first
                if await cand.is_visible(timeout=600):
                    await cand.click()
                    picked = True
                    break
            except Exception:
                continue

        if not picked and keyboard is not None and hasattr(keyboard, "press"):
            try:
                await keyboard.press("Enter")
                await keyboard.press("Space")
            except Exception:
                pass
        if hasattr(page, "wait_for_timeout"):
            await page.wait_for_timeout(150)

    fallback_used = False
    if fallback_tags:
        tag_str = " ".join(f"#{t}" for t in clean_tags)
        combined = f"{clean_body}\n{tag_str}".strip() if clean_body else tag_str
        try:
            await body_loc.fill(combined)
            fallback_used = True
        except Exception:
            pass

    recognized = 0
    verified_topics: List[str] = []
    if clean_tags:
        mention_loc: Any = None
        try:
            mention_loc = body_loc.locator("[data-mention]") if hasattr(body_loc, "locator") else page.locator("[data-mention]")
            recognized = int(await mention_loc.count())
        except Exception:
            try:
                mention_loc = page.locator("[data-mention]")
                recognized = int(await mention_loc.count())
            except Exception:
                recognized = 0
        if recognized > 0:
            if mention_loc is not None and hasattr(mention_loc, "all_inner_texts"):
                try:
                    raw_txts = await mention_loc.all_inner_texts()
                    verified_topics = [
                        re.sub(r"[\s#]+", "", str(t)).strip()
                        for t in (raw_txts or [])
                        if str(t).strip()
                    ]
                except Exception:
                    verified_topics = []
            if not verified_topics:
                verified_topics = clean_tags[:recognized]
        if recognized < len(clean_tags):
            warnings.append(
                f"话题标签识别不完整：预期 {len(clean_tags)} 个话题，页面仅识别 {recognized} 个 [data-mention] 节点，请核对话题高亮是否生效"
            )

    return {
        "expected_topics": len(clean_tags),
        "recognized_topics": recognized,
        "verified_topics": verified_topics,
        "verified_topics_count": recognized,
        "fallback_used": fallback_used,
        "warnings": warnings,
    }


async def publish_to_douyin_creator(
    *,
    cookies: Dict[str, str],
    publish_type: str,
    title: str,
    content: str,
    tags: List[str],
    file_paths: List[str],
    cover_path: Optional[str] = None,
    visibility: str = "公开可见",
    is_daily: bool = False,
    schedule_at: str = "",
    location: str = "",
    is_original: bool = False,
    allow_comment: bool = True,
    allow_save: bool = True,
    proxy_url: Optional[str] = None,
    safe_mode: bool = False,
    conservative_mode: bool = False,
    keep_session_on_verify: bool = False,
    owner_id: str = "",
    account_id: str = "",
    handoff_ttl_s: float = publish_handoff.DEFAULT_HANDOFF_TTL_S,
) -> Dict[str, Any]:
    """通过 Playwright 驱动抖音创作者服务平台完成视频 / 图文 / 日常发布。"""
    ptype = (publish_type or "video").strip().lower()
    if ptype not in DOUYIN_PUBLISH_TYPES:
        raise ValueError(f"不支持的发布类型：{ptype}（仅支持 video / image_text / daily）")
    if not file_paths:
        raise ValueError("请至少选择一个媒体素材文件")
    for fp in file_paths:
        if not Path(fp).is_file():
            raise FileNotFoundError(f"媒体文件不存在：{fp}")
    if cover_path and not Path(cover_path).is_file():
        raise FileNotFoundError(f"封面文件不存在：{cover_path}")

    _sched_ts, sched_norm = validate_douyin_schedule(schedule_at)
    if not cookies:
        return {
            "ok": False,
            "need_verify": True,
            "aweme_id": "",
            "share_link": "",
            "detail": "账号未包含有效 Cookie，无法登录抖音创作者中心",
        }

    try:
        from playwright.async_api import async_playwright
    except Exception:
        return {
            "ok": False,
            "need_verify": False,
            "aweme_id": "",
            "share_link": "",
            "detail": "本机未安装 Playwright 浏览器运行环境，无法启动抖音创作者端发布引擎",
        }

    # 识别首文件是否视频，决定日常模式的创作者上传入口
    first_ext = Path(file_paths[0]).suffix.lower()
    is_video_payload = ptype == "video" or (ptype == "daily" and first_ext in (".mp4", ".mov", ".m4v", ".webm", ".mkv"))
    upload_url = (
        "https://creator.douyin.com/creator-micro/content/upload"
        if is_video_payload
        else "https://creator.douyin.com/creator-micro/content/upload?default-tab=3"
    )

    clean_tags = [re.sub(r"[\s#]+", "", str(t)).strip() for t in (tags or []) if str(t).strip()]
    if (ptype == "daily" or is_daily) and "日常" not in clean_tags:
        clean_tags.insert(0, "日常")
    clean_body = (content or "").strip()

    captured_aweme_id = ""
    warnings: List[str] = []
    evidence_screenshot = ""
    verified_topics: List[str] = []
    verified_topics_count = 0
    eff_owner_id = str(owner_id or "").strip() or "default"
    effective_conservative = bool(safe_mode or conservative_mode)
    keep_on_verify = bool(keep_session_on_verify or effective_conservative)

    pw_cm = async_playwright()
    pw = await pw_cm.__aenter__()
    keep_alive = False
    session_closed = False
    browser: Any = None
    context: Any = None
    page: Any = None

    async def _close_session() -> None:
        nonlocal session_closed
        if session_closed:
            return
        session_closed = True
        try:
            if page is not None:
                await publish_handoff.safe_close_page_cdp(page)
        except Exception:
            pass
        for obj in (context, browser):
            if obj is not None:
                try:
                    await obj.close()
                except Exception:
                    pass
        try:
            await pw_cm.__aexit__(None, None, None)
        except Exception:
            pass

    async def _register_awaiting_user(
        *,
        ok: bool,
        need_verify: bool,
        reason: str,
        detail: str,
        stage: str,
        shot_path: str = "",
    ) -> Dict[str, Any]:
        nonlocal keep_alive, evidence_screenshot
        shot = shot_path or await _capture_publish_evidence(page, eff_owner_id, account_id, stage=stage)
        if shot:
            evidence_screenshot = shot
        hoff = publish_handoff.register_handoff(
            owner_id=eff_owner_id,
            platform="douyin",
            account_id=account_id,
            reason=reason,
            status="awaiting_user",
            screenshot_path=evidence_screenshot,
            detail=detail,
            page_url=str(getattr(page, "url", "") or ""),
            ttl_s=handoff_ttl_s,
            close_cb=_close_session,
            page=page,
            metadata={"publish_type": ptype, "safe_mode": bool(effective_conservative), "conservative_mode": bool(effective_conservative)},
        )
        keep_alive = True
        return {
            "ok": ok,
            "status": "awaiting_user",
            "awaiting_user": True,
            "safe_mode": bool(effective_conservative),
            "conservative_mode": bool(effective_conservative),
            "need_verify": need_verify,
            "handoff_id": hoff["handoff_id"],
            "evidence_screenshot": evidence_screenshot,
            "verified_topics": list(verified_topics),
            "verified_topics_count": verified_topics_count,
            "aweme_id": "",
            "share_link": "",
            "scheduled_at": sched_norm,
            "warnings": warnings,
            "warn": "；".join(warnings),
            "detail": detail,
        }

    try:
        launch_kw: Dict[str, Any] = {
            "headless": True,
            "args": ["--disable-blink-features=AutomationControlled", "--no-sandbox"],
        }
        browser = await pw.chromium.launch(**launch_kw)
        try:
            ctx_kw: Dict[str, Any] = {
                "user_agent": _CREATOR_UA,
                "viewport": {"width": 1440, "height": 900},
                "locale": "zh-CN",
            }
            if proxy_url:
                ctx_kw["proxy"] = {"server": proxy_url}
            context = await browser.new_context(**ctx_kw)
            pw_cookies = _cookies_to_playwright(cookies)
            if pw_cookies:
                await context.add_cookies(pw_cookies)

            page = await context.new_page()
            _attach_dialog_guard(page)

            async def _on_response(resp: Any) -> None:
                nonlocal captured_aweme_id
                try:
                    u = resp.url or ""
                    if "create" in u and "douyin.com" in u and resp.status == 200:
                        js = await resp.json()
                        if isinstance(js, dict):
                            aid = str(
                                js.get("item_id")
                                or js.get("aweme_id")
                                or (js.get("data") or {}).get("item_id")
                                or (js.get("data") or {}).get("aweme_id")
                                or ""
                            ).strip()
                            if aid:
                                captured_aweme_id = aid
                except Exception:
                    pass

            page.on("response", _on_response)

            await page.goto(upload_url, wait_until="domcontentloaded", timeout=45000)
            await page.wait_for_timeout(2500)

            blocked_msg = await _detect_login_or_verify(page)
            if blocked_msg:
                if keep_on_verify:
                    return await _register_awaiting_user(
                        ok=False,
                        need_verify=True,
                        reason="need_verify",
                        detail=blocked_msg,
                        stage="need_verify_init",
                    )
                return {
                    "ok": False,
                    "need_verify": True,
                    "aweme_id": "",
                    "share_link": "",
                    "detail": blocked_msg,
                    "warnings": warnings,
                }

            # 若为图文/日常图片模式，确认点击「发布图文」Tab
            if not is_video_payload:
                for sel in ('text="发布图文"', 'text="上传图文"', 'span:has-text("发布图文")'):
                    try:
                        loc = page.locator(sel).first
                        if await loc.is_visible(timeout=1500):
                            await loc.click()
                            await page.wait_for_timeout(1000)
                            break
                    except Exception:
                        continue

            # 定位文件上传 input 并投喂本机素材路径
            file_input = None
            for sel in (
                'input[type="file"][accept*="video"]' if is_video_payload else 'input[type="file"][accept*="image"]',
                'input[type="file"]',
            ):
                try:
                    loc = page.locator(sel).first
                    if await loc.count() > 0:
                        file_input = loc
                        break
                except Exception:
                    continue

            if file_input is None:
                return {
                    "ok": False,
                    "need_verify": False,
                    "aweme_id": "",
                    "share_link": "",
                    "detail": "未在抖音创作者中心上传页找到文件上传控件，可能是创作者端页面升级或登录态失效",
                }

            await file_input.set_input_files(file_paths)
            # 等待素材上传与编辑表单渲染
            await page.wait_for_timeout(5000 if is_video_payload else 3500)

            blocked_msg = await _detect_login_or_verify(page)
            if blocked_msg:
                if keep_on_verify:
                    return await _register_awaiting_user(
                        ok=False,
                        need_verify=True,
                        reason="need_verify",
                        detail=blocked_msg,
                        stage="need_verify_upload",
                    )
                return {
                    "ok": False,
                    "need_verify": True,
                    "aweme_id": "",
                    "share_link": "",
                    "detail": blocked_msg,
                    "warnings": warnings,
                }

            # 填写标题
            clean_title = (title or "").strip()[:30]
            if clean_title:
                for sel in (
                    'input[placeholder*="标题"]',
                    'input[placeholder*="作品标题"]',
                    'input[placeholder*="填写作品标题"]',
                ):
                    try:
                        loc = page.locator(sel).first
                        if await loc.is_visible(timeout=2000):
                            await loc.fill(clean_title)
                            break
                    except Exception:
                        continue

            # 填写正文 + 模拟真实键入 #话题并核验 [data-mention]
            if clean_body or clean_tags:
                for sel in (
                    '.zone-container[contenteditable="true"]',
                    'div[contenteditable="true"]',
                    'textarea[placeholder*="描述"]',
                ):
                    try:
                        loc = page.locator(sel).first
                        if await loc.is_visible(timeout=2000):
                            topic_res = await _fill_body_and_topics(page, loc, clean_body, clean_tags[:8])
                            verified_topics = list(topic_res.get("verified_topics") or [])
                            verified_topics_count = int(topic_res.get("verified_topics_count") or 0)
                            warnings.extend(topic_res.get("warnings") or [])
                            break
                    except Exception:
                        continue

            # 视频模式：可选上传自定义封面
            if is_video_payload and cover_path:
                cov_ok = False
                for sel in ('text="选择封面"', 'text="上传封面"', 'text="设置封面"'):
                    try:
                        btn = page.locator(sel).first
                        if await btn.is_visible(timeout=1500):
                            await btn.click()
                            await page.wait_for_timeout(800)
                            for tab_sel in ('text="上传封面"', 'span:has-text("上传封面")'):
                                try:
                                    tloc = page.locator(tab_sel).last
                                    if await tloc.is_visible(timeout=1000):
                                        await tloc.click()
                                        await page.wait_for_timeout(500)
                                        break
                                except Exception:
                                    continue
                            img_inp = page.locator('input[type="file"][accept*="image"]').last
                            if await img_inp.count() > 0:
                                await img_inp.set_input_files(cover_path)
                                await page.wait_for_timeout(1500)
                                ok_btn = page.locator('button:has-text("完成"), button:has-text("确定")').last
                                if await ok_btn.is_visible(timeout=1500):
                                    await ok_btn.click()
                                    await page.wait_for_timeout(500)
                                cov_ok = True
                            break
                    except Exception:
                        continue
                if not cov_ok:
                    warnings.append("未能定位抖音视频封面上传控件，已沿用默认视频首帧封面")

            # 可选地点 / POI 标注
            if location.strip():
                for sel in ('input[placeholder*="地理位置"]', 'input[placeholder*="添加位置"]', 'input[placeholder*="地点"]'):
                    try:
                        loc = page.locator(sel).first
                        if await loc.is_visible(timeout=1200):
                            await loc.fill(location.strip()[:40])
                            await page.wait_for_timeout(700)
                            break
                    except Exception:
                        continue

            # 原创声明 / 允许保存设置（创作者端存在对应勾选框时生效）
            if is_original:
                for ot in ("声明原创", "原创声明"):
                    try:
                        loc = page.locator(f'label:has-text("{ot}"), span:has-text("{ot}")').first
                        if await loc.is_visible(timeout=900):
                            await loc.click()
                            break
                    except Exception:
                        continue
            if not allow_save:
                for stxt in ("不允许保存", "禁止保存", "不允许他人保存"):
                    try:
                        loc = page.locator(f'label:has-text("{stxt}"), span:has-text("{stxt}")').first
                        if await loc.is_visible(timeout=900):
                            await loc.click()
                            break
                    except Exception:
                        continue
            if not allow_comment:
                for ctxt in ("不允许评论", "关闭评论"):
                    try:
                        loc = page.locator(f'label:has-text("{ctxt}"), span:has-text("{ctxt}")').first
                        if await loc.is_visible(timeout=900):
                            await loc.click()
                            break
                    except Exception:
                        continue

            # 可见性设置（公开可见 / 仅互关好友可见 / 仅自己可见）
            vis_text_map = {
                "公开可见": ("公开", "公开可见", "所有人可见"),
                "仅互关好友可见": ("好友可见", "仅互关好友可见", "互关朋友可见"),
                "仅自己可见": ("仅自己可见", "私密", "自己可见"),
            }
            for txt in vis_text_map.get(visibility, ()):
                try:
                    loc = page.locator(f'label:has-text("{txt}"), span:has-text("{txt}")').first
                    if await loc.is_visible(timeout=1200):
                        await loc.click()
                        break
                except Exception:
                    continue

            # 日常 24h 模式开关尝试（若创作者网页版提供了日常开关则勾选，否则保留 #日常 标签并温馨提示）
            if ptype == "daily" or is_daily:
                daily_toggled = False
                for txt in ("发布日常", "同步到日常", "24小时可见", "日常"):
                    try:
                        loc = page.locator(f'label:has-text("{txt}"), button:has-text("{txt}")').first
                        if await loc.is_visible(timeout=1000):
                            await loc.click()
                            daily_toggled = True
                            break
                    except Exception:
                        continue
                if not daily_toggled:
                    warnings.append("创作者网页端当前未展示独立 24h 日常开关，已自动携带 #日常 标签并按所选可见性发布")

            # 定时发布设置
            if sched_norm:
                sched_ok = False
                for txt in ("定时发布",):
                    try:
                        loc = page.locator(f'label:has-text("{txt}"), span:has-text("{txt}")').first
                        if await loc.is_visible(timeout=1500):
                            await loc.click()
                            await page.wait_for_timeout(600)
                            dt_inp = page.locator('input[placeholder*="日期"], input[placeholder*="时间"]').first
                            if await dt_inp.is_visible(timeout=1500):
                                await dt_inp.fill(sched_norm)
                                await page.keyboard.press("Enter")
                                sched_ok = True
                            break
                    except Exception:
                        continue
                if not sched_ok:
                    warnings.append(f"未能定位创作者端定时输入框（目标时间 {sched_norm}），已中止发布以防误发为即时作品")
                    return {
                        "ok": False,
                        "need_verify": False,
                        "aweme_id": "",
                        "share_link": "",
                        "detail": f"定时发布时间设置失败（目标时间 {sched_norm}），已自动中止发布以防误发为即时作品，请稍后重试或前往创作者中心手动确认",
                        "warnings": warnings,
                    }

            # 发前截屏留证（safe_mode / conservative_mode 或正式点击发布前均保存）
            evidence_screenshot = await _capture_publish_evidence(
                page,
                eff_owner_id,
                account_id,
                stage="safe_mode" if effective_conservative else "pre_publish",
            )
            if effective_conservative:
                return await _register_awaiting_user(
                    ok=True,
                    need_verify=False,
                    reason="conservative_mode" if (conservative_mode and not safe_mode) else "safe_mode",
                    detail="已开启安全模式：素材与文案已填入并截屏留证，未点击发布按钮，请人工确认后完成发布",
                    stage="safe_mode",
                    shot_path=evidence_screenshot,
                )

            # 点击发布按钮
            pub_clicked = False
            for sel in (
                'button:has-text("发布")',
                'button.button-dhlUUX',
            ):
                try:
                    loc = page.locator(sel).last
                    if await loc.is_visible(timeout=3000):
                        await loc.click()
                        pub_clicked = True
                        break
                except Exception:
                    continue

            if not pub_clicked:
                return {
                    "ok": False,
                    "awaiting_user": False,
                    "need_verify": False,
                    "aweme_id": "",
                    "share_link": "",
                    "evidence_screenshot": evidence_screenshot,
                    "verified_topics": list(verified_topics),
                    "verified_topics_count": verified_topics_count,
                    "warnings": warnings,
                    "warn": "；".join(warnings),
                    "detail": "素材与文案已填入，但未检测到可点击的「发布」按钮（可能视频仍在转码或页面结构变更）",
                }

            await page.wait_for_timeout(4500)
            post_blocked = await _detect_login_or_verify(page)
            if post_blocked:
                if keep_on_verify:
                    return await _register_awaiting_user(
                        ok=False,
                        need_verify=True,
                        reason="need_verify",
                        detail=post_blocked,
                        stage="need_verify_post",
                    )
                return {
                    "ok": False,
                    "awaiting_user": False,
                    "need_verify": True,
                    "aweme_id": "",
                    "share_link": "",
                    "evidence_screenshot": evidence_screenshot,
                    "verified_topics": list(verified_topics),
                    "verified_topics_count": verified_topics_count,
                    "warnings": warnings,
                    "warn": "；".join(warnings),
                    "detail": post_blocked,
                }

            cur_url = page.url or ""
            ok_flag = bool(captured_aweme_id) or ("manage" in cur_url.lower()) or ("success" in cur_url.lower())
            share_link = f"https://www.douyin.com/video/{captured_aweme_id}" if captured_aweme_id else ""
            warn_str = "；".join(warnings)
            if ok_flag:
                detail = "已提交至抖音创作者中心发布队列" + (f"（{warn_str}）" if warn_str else "")
            else:
                detail = "已点击发布按钮，请前往抖音创作者中心「作品管理」确认最终审核状态" + (f"（{warn_str}）" if warn_str else "")
            return {
                "ok": ok_flag,
                "awaiting_user": False,
                "need_verify": False,
                "aweme_id": captured_aweme_id,
                "share_link": share_link,
                "scheduled_at": sched_norm,
                "evidence_screenshot": evidence_screenshot,
                "verified_topics": list(verified_topics),
                "verified_topics_count": verified_topics_count,
                "warnings": warnings,
                "warn": warn_str,
                "detail": detail,
            }
        finally:
            if not keep_alive:
                await _close_session()
    finally:
        if not keep_alive:
            await _close_session()
