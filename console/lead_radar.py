# -*- coding: utf-8 -*-
"""高意向线索雷达与评论区-主页-私信转化引擎（Lead Radar & Comment-to-DM Growth Engine）。

合规与风控设计
--------------
1. 真实可用能力：使用 ``AwemeClient.search_batch`` / ``comments_batch`` 发现潜在高意向评论，
   使用真实 ``/aweme/v1/web/comment/publish``（``AwemeClient.comment_publish``）发送低频拟人化回复。
2. 诚实能力边界：
   * PC Web ``comment/digg``（评论点赞）未经验证且极易触发 ``status_code=8`` 风控，
     因此 ``comment_digg_supported = False``，系统不以批量点赞刷屏为手段；
   * 陌生人主动首信创建会话受限于 ``/v2/conversation/create`` 上游校验，因此采用
     「公域高质量同行答疑回复 + 主页简介/置顶钩子 + 引导主动私信转化（AutoReplier 衔接）」链路。
3. 多重安全闸门：
   * 默认 ``dry_run=True``，真实发布需显式 ``confirm=True`` 与 ``security.allow_write=True``；
   * 支持每小时上限、每日上限、单视频回复上限及随机拟人化节流间隔；
   * 所有用户输入先过 ``ai_safety.classify_input``，输出过 ``ai_safety.sanitize_reply``，
     公域评论严禁输出手机号/微信号/外链等硬广导流。
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import random
import re
import sqlite3
import sys
import time
import uuid
from typing import Any, Dict, List, Optional, Sequence, Tuple

from . import ai_safety as safety

try:
    from .llm_router import LLMCallError
except Exception:  # pragma: no cover
    class LLMCallError(Exception):
        pass


# 确保 protocol/ 可导入（与 console/accounts.py 同口径）
_ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_PROTO_DIR = os.path.join(_ROOT_DIR, "protocol")
for _p in (_ROOT_DIR, _PROTO_DIR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

try:
    import protocol.douyin_client_v5 as _v5_client
    resolve_short_url = _v5_client.resolve_short_url
    _ORIG_RESOLVE_SHORT_URL = resolve_short_url
except Exception:  # pragma: no cover
    _v5_client = None  # type: ignore
    resolve_short_url = None  # type: ignore
    _ORIG_RESOLVE_SHORT_URL = None


# ====================================================================== 行业预设
LEAD_PRESETS: Dict[str, Dict[str, Any]] = {
    "ride_hailing": {
        "id": "ride_hailing",
        "key": "ride_hailing",
        "name": "网约车司机招募与运力推广",
        "description": (
            "面向有跑车意向、找合规纯电车源、关注双证/流水/退押金/充换电方案的"
            "司机群体；以真诚同行/调度老哥口吻在评论区算账避坑，引导查看主页简介或主动私信。"
        ),
        "keywords": [
            "网约车", "跑滴滴", "租车跑", "高德打车", "花小猪",
            "T3出行", "曹操出行", "运力公司", "合规车", "双证",
            "人证", "车证", "流水", "退押金", "换电",
            "纯电", "月租", "日租", "以租代购", "没单",
            "封号", "派单", "保底", "加盟", "兼职跑车",
            "全职司机", "网约车司机", "考证", "押金", "提现",
            "抽成", "充电补贴", "拉人", "招司机", "车队",
            "跑网约车", "租车行", "司机招募", "滴滴司机", "平台派单",
        ],
        "exclude_keywords": [
            "骗子", "中介勿扰", "卖号", "刷单", "兼职打字",
        ],
        "default_reply_style": "peer_helper",
        "persona": (
            "以跑过多年网约车的同行/车队调度老哥口吻回复，真诚算账避坑、不画大饼，"
            "先回答租金/双证/流水/退押问题，再温和引导查看主页或私信报城市了解详情。"
        ),
        "reply_styles": [
            {
                "key": "peer_helper",
                "name": "老司机实诚同行",
                "prompt": (
                    "以跑过多年网约车的同行/车队老哥口吻回复，先直接回答对方关心的问题"
                    "（如月租区间、退押金注意事项、双证要求、纯电续航），再温和提示可以"
                    "点主页简介看各平台实测对比或私信报城市算一笔账。"
                ),
            },
            {
                "key": "dispatcher_transparent",
                "name": "透明车队调度",
                "prompt": (
                    "以本地合规运力车队调度口吻回复，强调合同透明、押金走正规流水可退、"
                    "不画大饼、不承诺保底高收入，建议对方私信告知城市与全兼职意向做车型对比。"
                ),
            },
            {
                "key": "pitfall_guide",
                "name": "避坑科普顾问",
                "prompt": (
                    "聚焦帮司机避坑以租代购套路、黑合同与隐形扣款，语气客观务实，"
                    "提醒先核验车证与退押条款，主页置顶视频或私信可发本地避坑清单。"
                ),
            },
        ],
        "default_profile_hook": (
            "🚗 本地合规纯电网约车运力｜专注透明车源与新手避坑\n"
            "📌 主页置顶：月租/纯电/双证费用对比清单\n"
            "💬 想算当地真实流水或看车型配置，直接私信发【城市】"
        ),
        "profile_hook": {
            "city": "成都 / 杭州 / 武汉",
            "highlights": "合规双证纯电车型 · 3分钟换电 · 透明月租与退押合同条款",
            "contact_guide": "主页看对比明细 / 私信发【城市】",
            "bio": (
                "🚗 本地合规纯电网约车运力｜专注透明车源与新手避坑\n"
                "📌 主页置顶：月租/纯电/双证费用对比清单\n"
                "💬 想算当地真实流水或看车型配置，直接私信发【城市】"
            ),
            "pinned_comment": (
                "新手跑车最怕踩以租代购和扣押金的坑，我把本地常见月租方案、"
                "充换电成本和双证办理流程整理在主页了，想核对哪个城市直接私信我发城市名就行。"
            ),
            "im_welcome": (
                "兄弟你好！看到你关注跑网约车这块，先别急着交押金定车。"
                "你目前在哪个城市跑？打算全职还是兼职、手里有网约车人证吗？"
                "告诉我情况我帮你把合规车型和月租明细先算清楚～"
            ),
        },
        "profile_hook_templates": [
            {
                "label": "透明车源 + 算账避坑型",
                "profile_bio": (
                    "🚗 专注本地合规网约车运力对接｜不画饼只算真实账\n"
                    "✅ 纯电营运车/双证合规/押金条款透明写进合同\n"
                    "👇 主页看各平台实测，私信发【城市+全兼职】领车型对比"
                ),
                "pinned_comment": (
                    "新手跑车最怕踩以租代购和扣押金的坑，我把本地常见月租方案、"
                    "充换电成本和双证办理流程整理在主页了，想核对哪个城市直接私信我发城市名就行。"
                ),
                "dm_greeting": (
                    "兄弟你好！看到你关注跑网约车这块，先别急着交押金定车。"
                    "你目前在哪个城市跑？打算全职还是兼职、手里有网约车人证吗？"
                    "告诉我情况我帮你把合规车型和月租明细先算清楚～"
                ),
            },
            {
                "label": "充换电省钱 + 老司机车队型",
                "profile_bio": (
                    "⚡ 车队直租不玩套路｜主打低能耗纯电&快换电车型\n"
                    "📋 免费帮算当地跑车成本、双证考取与平台派单机制\n"
                    "📩 私信留言你的城市，帮你避开高违约金坑"
                ),
                "pinned_comment": (
                    "评论区问月租和流水的小伙伴比较多，这里统一说一句：不同城市运价和充电补贴差别很大，"
                    "具体明细在主页简介，有具体车型疑问直接私信发我城市就行。"
                ),
                "dm_greeting": (
                    "你好呀！刚看到你在关注车型和跑车成本。请问你是在哪个城市？"
                    "方便说下倾向日租体验还是月租长跑吗？我给你发一份本地真实的电费+租金测算做参考。"
                ),
            },
        ],
        "risk_config": {
            "min_interval_s": 25,
            "max_interval_s": 60,
            "hourly_limit": 8,
            "daily_limit": 30,
            "max_per_video": 2,
            "dry_run": True,
        },
        "im_persona": (
            "你是正规合规网约车运力车队的资深调度顾问（老司机口吻），"
            "专门在抖音私信里为对跑网约车、租车、考双证、算流水感兴趣的司机答疑解惑。\n"
            "风格要求：\n"
            "1. 像靠谱的同行老哥一样真诚、接地气、懂行情（懂双证、人证车证、高德/滴滴/花小猪/T3派单机制、"
            "月租与以租代购区别、纯电续航及退押金合同注意事项）。\n"
            "2. 先了解对方城市、全职/兼职计划、是否有证，再给出透明客观的参考建议。\n"
            "3. 严禁虚构夸大收入或做保本保赚承诺；严禁索要身份证/银行卡/验证码；"
            "每次回复 1-3 句，120 字以内，口语自然。"
        ),
        "im_prompt": (
            "收到潜在司机私信时，先热情打招呼并结合对方此前评论或提问的问题回应，"
            "顺带礼貌询问所在城市、全职还是兼职、是否已考取网约车人证，"
            "提醒租车签约前务必看清违约金与退押金条款。"
        ),
    },
    "general": {
        "id": "general",
        "key": "general",
        "name": "通用行业获客",
        "description": (
            "适用于本地生活、教培咨询、企业服务、选品合作等通用场景；"
            "捕捉高意向询价与求推荐评论，生成自然答疑回复并引导主页/私信承接。"
        ),
        "keywords": [
            "怎么买", "多少钱", "怎么联系", "哪里买", "求推荐",
            "求链接", "怎么合作", "靠谱吗", "价格", "优惠",
            "怎么报名", "有没有", "怎么弄", "适合吗", "教一下",
            "私信我", "怎么收费", "在哪", "怎么加入", "联系方式",
        ],
        "exclude_keywords": [
            "骗子", "刷单", "兼职打字", "卖号", "中介勿扰",
        ],
        "default_reply_style": "peer_helper",
        "persona": "以真诚同行与实用顾问口吻回复，先答疑再提示查看主页资料或私信沟通细节。",
        "reply_styles": [
            {
                "key": "peer_helper",
                "name": "真诚同行分享",
                "prompt": "以真实体验者和实用派口吻回复，先答疑再提示看主页资料或私信领取详细清单。",
            },
            {
                "key": "consultant",
                "name": "专业顾问答疑",
                "prompt": "语气礼貌专业、简明扼要，询问需求细节并引导私信沟通方案。",
            },
        ],
        "default_profile_hook": (
            "✨ 实用干货与合作对接｜主页置顶看详细清单\n"
            "💬 具体需求/报价咨询，直接私信留言关键词"
        ),
        "profile_hook": {
            "city": "全国",
            "highlights": "透明明细 · 真实案例 · 一对一需求对接",
            "contact_guide": "主页置顶资料 / 私信留言关键词",
            "bio": (
                "✨ 实用干货与合作对接｜主页置顶看详细清单\n"
                "💬 具体需求/报价咨询，直接私信留言关键词"
            ),
            "pinned_comment": (
                "问报价和细节的朋友比较多，我把常见注意事项都放在主页置顶了，"
                "有针对性需求也可以直接私信告诉我你的情况。"
            ),
            "im_welcome": (
                "你好！欢迎留言咨询～方便简单说下你目前的具体需求或所在城市吗？"
                "我看到后会给你一份更匹配的参考说明。"
            ),
        },
        "profile_hook_templates": [
            {
                "label": "干货主页 + 私信咨询型",
                "profile_bio": (
                    "📌 专注行业干货拆解与方案对接\n"
                    "📋 常见问题与细节已整理在主页置顶\n"
                    "💬 有具体需求欢迎直接私信沟通"
                ),
                "pinned_comment": (
                    "问报价和细节的朋友比较多，我把常见注意事项都放在主页置顶了，"
                    "有针对性需求也可以直接私信告诉我你的情况。"
                ),
                "dm_greeting": (
                    "你好！欢迎留言咨询～方便简单说下你目前的具体需求或所在城市吗？"
                    "我看到后会给你一份更匹配的参考说明。"
                ),
            },
        ],
        "risk_config": {
            "min_interval_s": 25,
            "max_interval_s": 60,
            "hourly_limit": 8,
            "daily_limit": 30,
            "max_per_video": 2,
            "dry_run": True,
        },
        "im_persona": (
            "你是专业、真诚、高情商的业务咨询助理，代表账号主人回复私信咨询。\n"
            "说话简洁自然、不油腻不说教，先理解对方来意，再引导对方说明具体需求或城市/预算区间，"
            "每次回复 1-2 句、120 字以内，不承诺收益、不索要敏感隐私信息。"
        ),
        "im_prompt": (
            "结合对方私信或此前在视频评论区的提问自然衔接，先正面简短解答，再礼貌询问具体场景需求。"
        ),
    },
}

VALID_SOURCE_MODES = ("video_search", "video_targets", "live_danmaku")
VALID_LEAD_STATUSES = (
    "new", "captured", "draft", "drafted", "replied", "failed",
    "skipped", "dm_inbound", "converted", "ignored",
)

_INTENT_PHRASES: Tuple[Tuple[str, int], ...] = (
    ("怎么租", 16),
    ("靠谱吗", 16),
    ("退押金", 14),
    ("多少钱", 14),
    ("怎么", 12),
    ("多少", 12),
    ("哪里", 12),
    ("推荐", 12),
    ("想跑", 14),
    ("求", 10),
    ("退", 10),
    ("?", 10),
    ("？", 10),
    ("请问", 10),
    ("怎么样", 10),
    ("划算吗", 12),
    ("有单吗", 12),
    ("能跑吗", 12),
    ("条件", 10),
    ("坑吗", 12),
    ("在哪", 10),
)

_AWEME_PATH_RE = re.compile(r"/(?:video|note|slides)/(\d{15,22})(?!\d)")
_AWEME_QUERY_RE = re.compile(r"[?&](?:modal_id|aweme_id|vid)=(\d{15,22})(?!\d)")
_AWEME_PLAIN_RE = re.compile(r"(?<!\d)(\d{17,22})(?!\d)")
_AWEME_STANDALONE_RE = re.compile(r"^\d{15,22}$")
_URL_TOKEN_RE = re.compile(r"https?://[^\s,，;；'\"“”‘’（）()【】\[\]<>]+", re.IGNORECASE)
_SCHEMELESS_SHORT_RE = re.compile(
    r"((?:v\.douyin\.com|www\.iesdouyin\.com)/[^\s,，;；'\"“”‘’（）()【】\[\]<>]*)",
    re.IGNORECASE,
)


def _call_resolve_short_url(url: str) -> Tuple[str, str]:
    """调用短链展开函数，兼容对本模块或 protocol 模块的 monkeypatch。"""
    try:
        if resolve_short_url is not _ORIG_RESOLVE_SHORT_URL and callable(resolve_short_url):
            res = resolve_short_url(url)
        elif _v5_client is not None and callable(getattr(_v5_client, "resolve_short_url", None)):
            res = _v5_client.resolve_short_url(url)
        elif callable(resolve_short_url):
            res = resolve_short_url(url)
        else:
            return "", ""
        if isinstance(res, tuple) and len(res) >= 2:
            return str(res[0] or ""), str(res[1] or "")
        if isinstance(res, str):
            return res, ""
    except Exception:
        return "", ""
    return "", ""


def extract_aweme_ids(raw_inputs: Any) -> List[str]:
    """从混合输入（19 位作品 ID、douyin.com/video/<id>、v.douyin.com 短链或分享文案）中提取去重 aweme_id。"""
    if raw_inputs is None:
        return []
    if isinstance(raw_inputs, (list, tuple, set)):
        chunks = [str(x or "") for x in raw_inputs]
    else:
        chunks = re.split(r"[\r\n,;，；]+", str(raw_inputs))

    found: List[str] = []
    seen: set = set()

    def _add(aid: str) -> None:
        val = str(aid or "").strip()
        if val and val not in seen:
            seen.add(val)
            found.append(val)

    def _scan_text(txt: str) -> bool:
        hit = False
        for m in _AWEME_PATH_RE.finditer(txt):
            _add(m.group(1))
            hit = True
        for m in _AWEME_QUERY_RE.finditer(txt):
            _add(m.group(1))
            hit = True
        if not hit:
            stripped = txt.strip()
            if _AWEME_STANDALONE_RE.match(stripped):
                _add(stripped)
                hit = True
            else:
                for m in _AWEME_PLAIN_RE.finditer(txt):
                    _add(m.group(1))
                    hit = True
        return hit

    for raw in chunks:
        piece = raw.strip()
        if not piece:
            continue
        short_urls: List[str] = []
        for m in _URL_TOKEN_RE.finditer(piece):
            u = m.group(0).rstrip("。．.,，;；:：!！?？、~～\"'“”‘’)]}】》>")
            if "v.douyin.com" in u.lower() or "iesdouyin.com" in u.lower():
                short_urls.append(u)
            else:
                _scan_text(u)
        if not short_urls and "v.douyin.com" in piece.lower():
            for m in _SCHEMELESS_SHORT_RE.finditer(piece):
                u = m.group(1).rstrip("。．.,，;；:：!！?？、~～\"'“”‘’)]}】》>")
                if not u.lower().startswith("http"):
                    u = "https://" + u
                short_urls.append(u)
        for su in short_urls:
            final_url, html = _call_resolve_short_url(su)
            if final_url:
                _scan_text(final_url)
            if html and not _scan_text(final_url):
                _scan_text(html[:50000])
        _scan_text(piece)

    return found


def _clean_str_list(raw: Any) -> List[str]:
    if raw is None:
        return []
    if isinstance(raw, str):
        items = re.split(r"[\r\n,，;；]+", raw)
    elif isinstance(raw, (list, tuple, set)):
        items = [str(x or "") for x in raw]
    else:
        return []
    out: List[str] = []
    seen: set = set()
    for it in items:
        s = it.strip()
        if s and s not in seen:
            seen.add(s)
            out.append(s)
    return out


def score_comment(
    text: str,
    keywords: Sequence[str],
    exclude_keywords: Sequence[str] = (),
) -> Tuple[List[str], int, str]:
    """评估单条评论的线索意向分 (0-100)。

    返回 ``(matched_keywords, score_0_100, reason)``。
    命中排除词直接淘汰（``score = 0``）；多关键词命中与高意向提问词叠加提分。
    """
    raw = str(text or "").strip()
    if len(raw) < 2:
        return ([], 0, "评论过短或为空")
    low = raw.lower()

    for ek in (exclude_keywords or ()):
        ek_s = str(ek or "").strip()
        if ek_s and ek_s.lower() in low:
            return ([], 0, "命中排除词: %s" % ek_s)

    matched: List[str] = []
    seen_kw: set = set()
    for kw in (keywords or ()):
        kw_s = str(kw or "").strip()
        if not kw_s:
            continue
        kw_low = kw_s.lower()
        if kw_low in low and kw_low not in seen_kw:
            seen_kw.add(kw_low)
            matched.append(kw_s)

    if not matched:
        return ([], 0, "未命中目标关键词")

    score = 35 + min(30, (len(matched) - 1) * 15)

    intent_hits: List[str] = []
    intent_bonus = 0
    for phrase, pts in _INTENT_PHRASES:
        if phrase in low:
            if phrase == "怎么" and "怎么租" in intent_hits:
                continue
            if phrase == "多少" and "多少钱" in intent_hits:
                continue
            intent_hits.append(phrase)
            intent_bonus += pts
    score += min(32, intent_bonus)

    if len(raw) >= 12:
        score += 5

    score = int(max(0, min(100, score)))
    reason_parts = ["命中关键词: %s" % "、".join(matched[:6])]
    if intent_hits:
        reason_parts.append("意向词: %s" % "、".join(intent_hits[:5]))
    return (matched, score, " | ".join(reason_parts))


def _escape_like(val: str) -> str:
    return (
        str(val or "")
        .replace("\\", "\\\\")
        .replace("%", "\\%")
        .replace("_", "\\_")
    )


def _fallback_lead_reply(
    lead: Dict[str, Any],
    campaign: Dict[str, Any],
    variant_index: int = 0,
    recent_replies: Sequence[str] = (),
) -> str:
    """无 LLM 或模型失败时的多变体拟人化回复生成器（避开重复刷屏与违禁硬广）。"""
    comment = str(lead.get("comment_text") or "").strip()
    city = str(campaign.get("city") or "").strip()
    industry = str(campaign.get("industry") or "ride_hailing").strip()
    city_tag = f"{city}" if city else "当地"
    recent_set = {str(x).strip() for x in (recent_replies or ()) if str(x).strip()}

    if industry == "ride_hailing":
        if any(k in comment for k in ("押金", "退押", "坑", "以租代购")):
            pool = [
                f"押金和退车条款一定要提前写进正规合同，{city_tag}这边车源建议选月结可退押的，详细避坑点我放主页了",
                f"确实要小心以租代购的隐形违约金，{city_tag}正常合规纯电月租都有透明明细，点我主页或私信发你对照下",
                "退押金最怕口头承诺，签合同前先看清折旧和违约条款，我主页置顶整理了核对清单，需要可私信聊",
                f"老司机建议别一上来签长绑死合同，先短租试流水再决定，{city_tag}这边行情可以私信发城市帮你看下",
            ]
        elif any(k in comment for k in ("月租", "日租", "租车", "纯电", "换电", "充电")):
            pool = [
                f"{city_tag}纯电合规车现在月租要看具体车型和包不包维保，主页有各车型真实账单对比，也可私信帮你算下",
                f"租车跑先算清电费和保养谁承担，换电车型省时间但也要看站网密度，需要{city_tag}车型表可以私信发你",
                f"日租适合先试水一两周看看手感，长跑还是月租划算些，我主页整理了{city_tag}常见方案对比可以参考下",
                f"选纯电车重点看实际续航和三电质保，别光看低租金，{city_tag}这边具体报价明细可以私信我发你核对",
            ]
        elif any(k in comment for k in ("双证", "人证", "车证", "考证", "合规")):
            pool = [
                f"现在各平台查得越来越严，建议先把人证考下来再配合规车证跑，{city_tag}考证流程我整理在主页了",
                f"想长久稳稳跑一定要双证齐全，人证一般当地交通部门就能报名，需要{city_tag}办理指南可以私信发你",
                "没双证很容易被限流或停单，先拿人证再找带合规车证的车源最稳妥，主页简介里有具体条件说明",
                "合规车和双证现在几乎是标配了，不同城市对户籍居住证要求不一样，私信报下城市我帮你查一下",
            ]
        elif any(k in comment for k in ("流水", "没单", "派单", "保底", "抽成")):
            pool = [
                f"现在派单更看重口碑分和合规双证，{city_tag}早晚高峰找对热区跑其实比盲目熬时长重要，主页有跑法分享",
                f"别轻信口头高保底承诺，要自己按当地单价和出车时长算净到手，{city_tag}真实测算明细可以私信发你参考",
                "不同平台抽成和高峰单量差别挺大的，新手一般建议先挑对时间段配合特惠和快车，主页置顶有拆解",
                f"单量少往往跟账号权重和跑车时段有关，{city_tag}这几个热区跑法我总结在主页了，有问题也可以私信交流",
            ]
        else:
            pool = [
                f"跑{city_tag}网约车前先把车型月租、双证和电费账算明白最关键，主页有详细对比，想细聊直接私信就行",
                f"老司机实话讲，选对合规车源和平台时段能少走很多弯路，{city_tag}具体情况可以点我主页看或私信发城市",
                f"新手入行建议先多对比几家合同和真实单量再定，我把{city_tag}常见答疑都放主页简介了，欢迎私信交流",
                f"同在关注这块的话可以看看我主页置顶的实操整理，想了解{city_tag}全兼职方案直接私信我发城市名",
                "跑车最讲究成本可控、退押有保障，有什么具体车型或政策想核对的，点主页或私信留言我看到就回",
            ]
    else:
        pool = [
            "这个问题很实在，详细对比和常见注意事项我整理在主页置顶了，具体需求也欢迎私信发我交流",
            "不同场景差异还挺大的，点我主页简介可以先看基础明细，想按你的情况核对直接私信留言就行",
            "感谢关注！相关方案和避坑指南都在主页里，方便的话私信告诉我你的具体需求，看到第一时间回你",
            "建议先核对清楚具体条件再做决定，主页有整理好的参考资料，需要针对性建议可以私信聊两句",
        ]

    n = len(pool)
    for step in range(n):
        cand = pool[(variant_index + step) % n]
        clean, verdict = safety.sanitize_reply(cand, max_chars=120)
        if verdict.ok and clean not in recent_set:
            return clean
    clean, _ = safety.sanitize_reply(pool[variant_index % n], max_chars=120)
    return clean


# ====================================================================== 服务主体
class LeadRadarService:
    """高意向线索雷达与评论-私信获客服务。"""

    def __init__(
        self,
        store: Any,
        settings: Any = None,
        router_getter: Any = None,
        aw_getter: Any = None,
    ):
        self.store = store
        self.settings = settings
        self._router_getter = router_getter
        self._aw_getter = aw_getter
        self._ensure_tables()

    # ------------------------------------------------------------ 内部工具
    def _has_sql_conn(self) -> bool:
        return hasattr(self.store, "_conn") and hasattr(self.store, "_lock")

    def _ensure_tables(self) -> None:
        """幂等建表与轻量列迁移，与 console/store.py DDL 完全兼容。"""
        if not self._has_sql_conn():
            return
        ddl = """
        CREATE TABLE IF NOT EXISTS lead_campaigns (
            id TEXT PRIMARY KEY,
            owner_id TEXT NOT NULL DEFAULT '',
            account_id TEXT NOT NULL DEFAULT '',
            name TEXT NOT NULL,
            industry TEXT NOT NULL DEFAULT 'ride_hailing',
            status TEXT NOT NULL DEFAULT 'active',
            keywords_json TEXT NOT NULL DEFAULT '[]',
            exclude_keywords_json TEXT NOT NULL DEFAULT '[]',
            source_modes_json TEXT NOT NULL DEFAULT '["video_search","live_danmaku"]',
            target_aweme_ids_json TEXT NOT NULL DEFAULT '[]',
            profile_hook TEXT NOT NULL DEFAULT '',
            reply_style TEXT NOT NULL DEFAULT 'peer_helper',
            reply_prompt TEXT NOT NULL DEFAULT '',
            city TEXT NOT NULL DEFAULT '',
            max_per_hour INTEGER NOT NULL DEFAULT 8,
            max_per_day INTEGER NOT NULL DEFAULT 30,
            max_per_video INTEGER NOT NULL DEFAULT 2,
            min_interval_s REAL NOT NULL DEFAULT 25.0,
            max_interval_s REAL NOT NULL DEFAULT 55.0,
            min_score INTEGER NOT NULL DEFAULT 20,
            dry_run INTEGER NOT NULL DEFAULT 1,
            auto_reply_enabled INTEGER NOT NULL DEFAULT 0,
            enabled INTEGER NOT NULL DEFAULT 1,
            last_scan_at REAL,
            last_error TEXT NOT NULL DEFAULT '',
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL
        );
        CREATE INDEX IF NOT EXISTS ix_lead_camp_owner ON lead_campaigns(owner_id, account_id, enabled);
        CREATE INDEX IF NOT EXISTS ix_lead_camp_acct ON lead_campaigns(account_id, updated_at);

        CREATE TABLE IF NOT EXISTS lead_captures (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            owner_id TEXT NOT NULL DEFAULT '',
            account_id TEXT NOT NULL DEFAULT '',
            campaign_id TEXT NOT NULL DEFAULT '',
            source_type TEXT NOT NULL DEFAULT 'video_search',
            aweme_id TEXT NOT NULL DEFAULT '',
            aweme_desc TEXT DEFAULT '',
            aweme_author TEXT NOT NULL DEFAULT '',
            room_id TEXT DEFAULT '',
            cid TEXT NOT NULL DEFAULT '',
            comment_id TEXT NOT NULL DEFAULT '',
            root_cid TEXT DEFAULT '',
            parent_cid TEXT DEFAULT '',
            peer_uid TEXT DEFAULT '',
            peer_sec_uid TEXT DEFAULT '',
            peer_name TEXT DEFAULT '',
            peer_nickname TEXT NOT NULL DEFAULT '',
            comment_text TEXT NOT NULL DEFAULT '',
            matched_keywords_json TEXT NOT NULL DEFAULT '[]',
            intent_score INTEGER NOT NULL DEFAULT 0,
            intent_reason TEXT DEFAULT '',
            score INTEGER NOT NULL DEFAULT 0,
            score_reason TEXT NOT NULL DEFAULT '',
            reply_draft TEXT DEFAULT '',
            draft_reply TEXT NOT NULL DEFAULT '',
            draft_model TEXT NOT NULL DEFAULT '',
            reply_status TEXT NOT NULL DEFAULT 'new',
            like_status TEXT NOT NULL DEFAULT 'not_supported',
            reply_cid TEXT DEFAULT '',
            reply_error TEXT DEFAULT '',
            dm_inbound INTEGER NOT NULL DEFAULT 0,
            dm_conversation_id TEXT DEFAULT '',
            dm_inbound_at REAL,
            converted_at REAL,
            note TEXT NOT NULL DEFAULT '',
            created_at REAL NOT NULL,
            replied_at REAL,
            updated_at REAL NOT NULL,
            UNIQUE(campaign_id, comment_id)
        );
        CREATE UNIQUE INDEX IF NOT EXISTS ux_lead_cap_cid
            ON lead_captures(owner_id, account_id, source_type, aweme_id, cid)
            WHERE cid <> '';
        CREATE INDEX IF NOT EXISTS ix_lead_cap_owner_status ON lead_captures(owner_id, account_id, reply_status, created_at);
        CREATE INDEX IF NOT EXISTS ix_lead_cap_camp ON lead_captures(campaign_id, score DESC, created_at DESC);
        CREATE INDEX IF NOT EXISTS ix_lead_cap_peer ON lead_captures(account_id, peer_uid, peer_sec_uid);
        """
        alters = (
            "ALTER TABLE lead_campaigns ADD COLUMN status TEXT NOT NULL DEFAULT 'active'",
            "ALTER TABLE lead_campaigns ADD COLUMN reply_prompt TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE lead_campaigns ADD COLUMN city TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE lead_campaigns ADD COLUMN target_rooms_json TEXT NOT NULL DEFAULT '[]'",
            "ALTER TABLE lead_campaigns ADD COLUMN min_score INTEGER NOT NULL DEFAULT 20",
            "ALTER TABLE lead_campaigns ADD COLUMN last_error TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE lead_campaigns ADD COLUMN auto_reply_enabled INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE lead_campaigns ADD COLUMN enabled INTEGER NOT NULL DEFAULT 1",
            "ALTER TABLE lead_captures ADD COLUMN aweme_author TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE lead_captures ADD COLUMN comment_id TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE lead_captures ADD COLUMN peer_nickname TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE lead_captures ADD COLUMN score INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE lead_captures ADD COLUMN score_reason TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE lead_captures ADD COLUMN draft_reply TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE lead_captures ADD COLUMN draft_model TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE lead_captures ADD COLUMN dm_inbound INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE lead_captures ADD COLUMN dm_inbound_at REAL",
            "ALTER TABLE lead_captures ADD COLUMN converted_at REAL",
            "ALTER TABLE lead_captures ADD COLUMN note TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE lead_captures ADD COLUMN cid TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE lead_captures ADD COLUMN peer_name TEXT DEFAULT ''",
            "ALTER TABLE lead_captures ADD COLUMN intent_score INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE lead_captures ADD COLUMN intent_reason TEXT DEFAULT ''",
            "ALTER TABLE lead_captures ADD COLUMN reply_draft TEXT DEFAULT ''",
            "ALTER TABLE lead_captures ADD COLUMN like_status TEXT NOT NULL DEFAULT 'not_supported'",
        )
        with self.store._lock:
            self.store._conn.executescript(ddl)
            for sql in alters:
                try:
                    self.store._conn.execute(sql)
                except sqlite3.OperationalError:
                    pass
            self.store._conn.commit()
            cache = getattr(self.store, "_cols_cache", None)
            if isinstance(cache, dict):
                cache.pop("lead_campaigns", None)
                cache.pop("lead_captures", None)

    def _raw_query(self, sql: str, args: Sequence[Any] = ()) -> List[Dict[str, Any]]:
        if self._has_sql_conn():
            with self.store._lock:
                rows = self.store._conn.execute(sql, tuple(args)).fetchall()
                return [dict(r) for r in rows]
        return list(self.store.query(sql, tuple(args)))

    def _raw_query_one(self, sql: str, args: Sequence[Any] = ()) -> Optional[Dict[str, Any]]:
        if self._has_sql_conn():
            with self.store._lock:
                row = self.store._conn.execute(sql, tuple(args)).fetchone()
                return dict(row) if row else None
        return self.store.query_one(sql, tuple(args))

    def _get_router(self) -> Any:
        rg = self._router_getter
        if callable(rg):
            try:
                return rg()
            except Exception:
                return None
        return rg

    def _router_ready(self, rt: Any) -> bool:
        if rt is None:
            return False
        reg = getattr(rt, "reg", None)
        if reg is None:
            return hasattr(rt, "chat")
        try:
            return bool(reg.resolve_chain(None))
        except Exception:
            return False

    def _setting(self, path: str, default: Any = None) -> Any:
        if self.settings is None:
            return default
        try:
            return self.settings.get(path, default)
        except Exception:
            return default

    @staticmethod
    def extract_aweme_ids(raw_inputs: Any) -> List[str]:
        return extract_aweme_ids(raw_inputs)

    @staticmethod
    def score_comment(
        text: str,
        keywords: Sequence[str],
        exclude_keywords: Sequence[str] = (),
    ) -> Tuple[List[str], int, str]:
        return score_comment(text, keywords, exclude_keywords)

    def get_presets(self) -> Dict[str, Dict[str, Any]]:
        return LEAD_PRESETS

    @staticmethod
    def _decode_json_list(raw: Any) -> List[str]:
        if isinstance(raw, list):
            return [str(x) for x in raw if str(x).strip()]
        if not raw:
            return []
        try:
            val = json.loads(str(raw))
            if isinstance(val, list):
                return [str(x) for x in val if str(x).strip()]
        except Exception:
            pass
        return []

    def _norm_campaign(self, row: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        if not row:
            return None
        out = dict(row)
        keywords = self._decode_json_list(out.pop("keywords_json", "[]"))
        exclude_keywords = self._decode_json_list(out.pop("exclude_keywords_json", "[]"))
        target_aweme_ids = self._decode_json_list(out.pop("target_aweme_ids_json", "[]"))
        target_rooms = self._decode_json_list(out.pop("target_rooms_json", "[]"))
        source_modes = self._decode_json_list(
            out.pop("source_modes_json", '["video_search","video_targets"]')
        )
        enabled = bool(out.get("enabled", 1))
        dry_run = bool(out.get("dry_run", 1))
        max_hr = int(out.get("max_per_hour") or 8)
        max_day = int(out.get("max_per_day") or 30)
        max_vid = int(out.get("max_per_video") or 2)
        min_ivl = float(out.get("min_interval_s") if out.get("min_interval_s") is not None else 25.0)
        max_ivl = float(out.get("max_interval_s") if out.get("max_interval_s") is not None else 55.0)
        min_score = int(out.get("min_score") if out.get("min_score") is not None else 20)

        out["keywords"] = keywords
        out["exclude_keywords"] = exclude_keywords
        out["target_aweme_ids"] = target_aweme_ids
        out["target_awemes"] = target_aweme_ids
        out["target_rooms"] = target_rooms
        out["source_modes"] = source_modes
        out["sources"] = source_modes
        out["preset_key"] = out.get("industry") or "ride_hailing"
        out["enabled"] = enabled
        out["status"] = "active" if enabled else "paused"
        out["auto_reply_enabled"] = bool(out.get("auto_reply_enabled", 0))
        out["dry_run"] = dry_run
        out["max_per_hour"] = max_hr
        out["max_per_day"] = max_day
        out["max_per_video"] = max_vid
        out["min_interval_s"] = min_ivl
        out["max_interval_s"] = max_ivl
        out["min_score"] = min_score
        out["persona"] = str(out.get("reply_prompt") or "")
        out["risk_config"] = {
            "min_interval_s": min_ivl,
            "max_interval_s": max_ivl,
            "hourly_limit": max_hr,
            "daily_limit": max_day,
            "max_per_video": max_vid,
            "dry_run": dry_run,
        }
        return out

    def _norm_lead(self, row: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        if not row:
            return None
        out = dict(row)
        raw_kw = out.get("matched_keywords_json") or "[]"
        matched = self._decode_json_list(raw_kw)
        out["matched_keywords"] = matched
        out["matched_keywords_json"] = (
            raw_kw if isinstance(raw_kw, str) else json.dumps(matched, ensure_ascii=False)
        )
        # 兼容 store.py 原生列名与对外别名
        cid_val = str(out.get("cid") or out.get("comment_id") or "")
        peer_name = str(out.get("peer_name") or out.get("peer_nickname") or "")
        score_val = int(out.get("intent_score") or out.get("score") or 0)
        reason_val = str(out.get("intent_reason") or out.get("score_reason") or "")
        draft_val = str(out.get("reply_draft") or out.get("draft_reply") or "")
        status_val = str(out.get("reply_status") or "new")

        out["cid"] = cid_val
        out["comment_id"] = cid_val
        out["peer_name"] = peer_name
        out["peer_nickname"] = peer_name
        out["intent_score"] = score_val
        out["score"] = score_val
        out["intent_reason"] = reason_val
        out["score_reason"] = reason_val
        out["reply_draft"] = draft_val
        out["draft_reply"] = draft_val
        out["reply_status"] = status_val
        out["status"] = status_val
        out["dm_inbound"] = bool(out.get("dm_inbound")) or status_val in ("dm_inbound", "converted")
        return out

    # ------------------------------------------------------------ 能力与风控评估
    def _usage_counts(
        self,
        account_id: Optional[str] = None,
        campaign_id: Optional[str] = None,
    ) -> Tuple[int, int]:
        """从 lead_captures 统计近 1 小时与近 24 小时已真实回复条数。"""
        now = time.time()
        where = ["(reply_status='replied' OR (replied_at IS NOT NULL AND replied_at > 0))"]
        args: List[Any] = []
        if account_id:
            where.append("account_id=?")
            args.append(str(account_id))
        elif campaign_id:
            where.append("campaign_id=?")
            args.append(str(campaign_id))
        cond = " AND ".join(where)
        r_hour = self._raw_query_one(
            f"SELECT COUNT(*) AS n FROM lead_captures WHERE {cond} "
            "AND COALESCE(replied_at, updated_at, created_at) >= ?",
            tuple(args) + (now - 3600.0,),
        )
        r_day = self._raw_query_one(
            f"SELECT COUNT(*) AS n FROM lead_captures WHERE {cond} "
            "AND COALESCE(replied_at, updated_at, created_at) >= ?",
            tuple(args) + (now - 86400.0,),
        )
        return int((r_hour or {}).get("n") or 0), int((r_day or {}).get("n") or 0)

    def risk_assessment(
        self,
        account_id: Optional[str] = None,
        campaign: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """诚实透明的能力边界与防封风控状态评估。"""
        camp = campaign or {}
        eff_acct = str(account_id or camp.get("account_id") or "").strip()
        camp_id = str(camp.get("id") or "").strip() or None
        hourly_used, daily_used = self._usage_counts(
            account_id=eff_acct or None,
            campaign_id=None if eff_acct else camp_id,
        )
        max_hr = max(1, int(camp.get("max_per_hour") or 8))
        max_day = max(1, int(camp.get("max_per_day") or 30))
        max_vid = max(1, int(camp.get("max_per_video") or 2))
        min_ivl = max(
            0.0,
            float(camp.get("min_interval_s") if camp.get("min_interval_s") is not None else 25.0),
        )
        max_ivl = max(
            min_ivl,
            float(camp.get("max_interval_s") if camp.get("max_interval_s") is not None else 55.0),
        )

        rem_hr = max(0, max_hr - hourly_used)
        rem_day = max(0, max_day - daily_used)
        allow_write = bool(self._setting("security.allow_write", False))
        dry_run = bool(camp.get("dry_run", True)) if camp else True
        can_live_publish = bool(allow_write and (not dry_run) and rem_hr > 0 and rem_day > 0)

        risk_level = "low"
        if not can_live_publish:
            risk_level = "guarded"
        elif min_ivl < 15.0 or max_hr > 15 or max_day > 60:
            risk_level = "elevated"

        return {
            "account_id": eff_acct,
            "comment_publish_ready": True,
            "comment_publish_endpoint": "/aweme/v1/web/comment/publish",
            "comment_digg_supported": False,
            "comment_digg_explanation": (
                "PC Web comment/digg 接口未验证且极易触发 status_code=8 风控；"
                "系统优先采用「低频语境化评论回复 + 主页简介钩子 + 被动私信承接」"
                "转化链路，避免高风险批量点赞或主动陌生人私信打扰。"
            ),
            "stranger_dm_create_supported": False,
            "stranger_dm_explanation": (
                "抖音服务端拦截陌生人主动建会话 (/v2/conversation/create)；"
                "请通过评论区同行答疑 + 主页简介钩子吸引司机主动发私信，由私信 AI 自动衔接。"
            ),
            "usage": {
                "hourly_used": hourly_used,
                "hourly_limit": max_hr,
                "daily_used": daily_used,
                "daily_limit": max_day,
                "max_per_hour": max_hr,
                "max_per_day": max_day,
                "max_per_video": max_vid,
            },
            "remaining_safe_budget": {
                "hourly": rem_hr,
                "daily": rem_day,
                "effective": min(rem_hr, rem_day),
            },
            "safety_gates": {
                "security_allow_write": allow_write,
                "campaign_dry_run": dry_run,
                "confirm_required": True,
                "can_live_publish": can_live_publish,
                "pacing_interval_s": {"min": min_ivl, "max": max_ivl},
            },
            "risk_level": risk_level,
            "recommendations": [
                "建议单号控制在每小时 <= 8 条、每天 <= 30 条回复，单视频 <= 2 条，间隔 25-60 秒。",
                "评论区仅以同行/调度口吻答疑并引导看主页或私信，勿直接留微信号/手机号/外链。",
                "若搜索触发 verify_check，可切换为「指定视频链接」或「直播间弹幕」线索来源。",
            ],
        }

    # ------------------------------------------------------------ Campaign CRUD
    def _assert_owner_for_campaign(
        self,
        row: Optional[Dict[str, Any]],
        owner_id: str,
        is_admin: bool,
    ) -> Optional[Dict[str, Any]]:
        if row is None:
            return None
        if not is_admin:
            oid = str(owner_id or "").strip()
            if not oid or str(row.get("owner_id") or "") != oid:
                raise PermissionError("无权访问其他用户的获客任务")
        return row

    def list_campaigns(
        self,
        owner_id: str,
        is_admin: bool,
        account_id: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        where: List[str] = []
        args: List[Any] = []
        if not is_admin:
            oid = str(owner_id or "").strip()
            if not oid:
                return []
            where.append("owner_id=?")
            args.append(oid)
        if account_id is not None and str(account_id).strip():
            where.append("account_id=?")
            args.append(str(account_id).strip())
        sql = "SELECT * FROM lead_campaigns"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY updated_at DESC, created_at DESC"
        rows = self._raw_query(sql, args)
        return [c for c in (self._norm_campaign(r) for r in rows) if c is not None]

    def get_campaign(
        self,
        cid: str,
        owner_id: str,
        is_admin: bool,
    ) -> Optional[Dict[str, Any]]:
        row = self._raw_query_one(
            "SELECT * FROM lead_campaigns WHERE id=?", (str(cid or "").strip(),)
        )
        row = self._assert_owner_for_campaign(row, owner_id, is_admin)
        return self._norm_campaign(row)

    def create_campaign(self, owner_id: str, data: Dict[str, Any]) -> Dict[str, Any]:
        oid = str(owner_id or "").strip()
        if not oid:
            raise ValueError("owner_id 不能为空")
        d = dict(data or {})
        name = str(d.get("name") or "").strip()
        if not name:
            raise ValueError("任务名称 name 不能为空")
        raw_ind = str(d.get("industry") or d.get("preset_key") or "ride_hailing").strip() or "ride_hailing"
        industry = raw_ind if raw_ind in LEAD_PRESETS else ("ride_hailing" if "ride" in raw_ind.lower() else "general")
        preset = LEAD_PRESETS[industry]

        if "keywords" in d and d.get("keywords") is not None:
            keywords = _clean_str_list(d.get("keywords"))
        else:
            keywords = list(preset["keywords"])

        if "exclude_keywords" in d and d.get("exclude_keywords") is not None:
            exclude_keywords = _clean_str_list(d.get("exclude_keywords"))
        else:
            exclude_keywords = list(preset["exclude_keywords"])

        raw_targets = d.get("target_aweme_ids") if d.get("target_aweme_ids") is not None else d.get("target_awemes")
        target_aweme_ids = extract_aweme_ids(raw_targets)
        target_rooms = _clean_str_list(d.get("target_rooms"))

        raw_modes = d.get("source_modes") if d.get("source_modes") is not None else d.get("sources")
        if raw_modes is None:
            source_modes = ["video_search", "video_targets"]
        else:
            source_modes = [m for m in _clean_str_list(raw_modes) if m in VALID_SOURCE_MODES]
            if not source_modes:
                raise ValueError("source_modes 至少包含一个有效来源: %s" % list(VALID_SOURCE_MODES))

        if d.get("enabled") is not None:
            enabled = bool(d.get("enabled"))
        elif d.get("status") is not None:
            st = str(d.get("status") or "active").strip()
            if st not in ("active", "paused"):
                raise ValueError("status 仅支持 active / paused")
            enabled = st == "active"
        else:
            enabled = True

        rcfg = d.get("risk_config") if isinstance(d.get("risk_config"), dict) else {}
        dry_run = bool(
            d.get("dry_run")
            if d.get("dry_run") is not None
            else rcfg.get("dry_run", True)
        )
        max_per_hour = max(
            1,
            min(int(d.get("max_per_hour") or rcfg.get("hourly_limit") or 8), 60),
        )
        max_per_day = max(
            1,
            min(int(d.get("max_per_day") or rcfg.get("daily_limit") or 30), 200),
        )
        max_per_video = max(
            1,
            min(int(d.get("max_per_video") or rcfg.get("max_per_video") or 2), 20),
        )
        min_ivl_raw = (
            d.get("min_interval_s")
            if d.get("min_interval_s") is not None
            else rcfg.get("min_interval_s", 25.0)
        )
        max_ivl_raw = (
            d.get("max_interval_s")
            if d.get("max_interval_s") is not None
            else rcfg.get("max_interval_s", 55.0)
        )
        min_interval_s = max(0.0, min(float(min_ivl_raw), 600.0))
        max_interval_s = max(min_interval_s, min(float(max_ivl_raw), 900.0))
        min_score = max(0, min(int(d.get("min_score") if d.get("min_score") is not None else 20), 100))

        cid = str(d.get("id") or "").strip() or uuid.uuid4().hex[:12]
        account_id = str(d.get("account_id") or "").strip()
        reply_style = str(d.get("reply_style") or preset["default_reply_style"]).strip()
        reply_prompt = str(d.get("reply_prompt") or d.get("persona") or "").strip()
        raw_hook = d.get("profile_hook")
        if isinstance(raw_hook, dict):
            profile_hook = str(raw_hook.get("bio") or preset["default_profile_hook"]).strip()
        elif raw_hook is not None:
            profile_hook = str(raw_hook).strip()
        else:
            profile_hook = preset["default_profile_hook"]
        city = str(d.get("city") or "").strip()
        auto_reply_enabled = 1 if bool(d.get("auto_reply_enabled", False)) else 0
        now = time.time()

        status_str = "active" if enabled else "paused"
        vals = (
            cid, oid, account_id, name[:120], industry, status_str,
            json.dumps(keywords, ensure_ascii=False),
            json.dumps(exclude_keywords, ensure_ascii=False),
            json.dumps(source_modes, ensure_ascii=False),
            json.dumps(target_aweme_ids, ensure_ascii=False),
            profile_hook[:1000], reply_style[:64],
            max_per_hour, max_per_day, max_per_video,
            min_interval_s, max_interval_s,
            1 if dry_run else 0, auto_reply_enabled, 1 if enabled else 0,
            None, now, now,
            reply_prompt[:2000], city[:64], json.dumps(target_rooms, ensure_ascii=False),
            min_score, "",
        )
        sql = (
            "INSERT INTO lead_campaigns("
            "id,owner_id,account_id,name,industry,status,"
            "keywords_json,exclude_keywords_json,source_modes_json,target_aweme_ids_json,"
            "profile_hook,reply_style,"
            "max_per_hour,max_per_day,max_per_video,min_interval_s,max_interval_s,"
            "dry_run,auto_reply_enabled,enabled,last_scan_at,created_at,updated_at,"
            "reply_prompt,city,target_rooms_json,min_score,last_error"
            ") VALUES(%s)" % ",".join("?" * len(vals))
        )
        if self._has_sql_conn():
            with self.store._lock:
                self.store._conn.execute(sql, vals)
                self.store._conn.commit()
        else:
            raise RuntimeError("Store 不支持同步 SQLite 写入")

        created = self.get_campaign(cid, oid, is_admin=True)
        assert created is not None
        return created

    def update_campaign(
        self,
        cid: str,
        owner_id: str,
        is_admin: bool,
        data: Dict[str, Any],
    ) -> Optional[Dict[str, Any]]:
        existing = self.get_campaign(cid, owner_id, is_admin)
        if existing is None:
            return None
        d = dict(data or {})
        rcfg = d.get("risk_config") if isinstance(d.get("risk_config"), dict) else {}
        sets: List[str] = []
        args: List[Any] = []

        if "name" in d and d["name"] is not None:
            nm = str(d["name"]).strip()
            if not nm:
                raise ValueError("任务名称不能为空")
            sets.append("name=?")
            args.append(nm[:120])
        if "account_id" in d and d["account_id"] is not None:
            sets.append("account_id=?")
            args.append(str(d["account_id"]).strip())
        if "industry" in d and d["industry"] is not None:
            ind = str(d["industry"]).strip()
            sets.append("industry=?")
            args.append(ind if ind in LEAD_PRESETS else "general")
        if "enabled" in d and d["enabled"] is not None:
            en_v = bool(d["enabled"])
            sets.extend(["enabled=?", "status=?"])
            args.extend([1 if en_v else 0, "active" if en_v else "paused"])
        elif "status" in d and d["status"] is not None:
            st = str(d["status"]).strip()
            if st not in ("active", "paused"):
                raise ValueError("status 仅支持 active / paused")
            sets.extend(["enabled=?", "status=?"])
            args.extend([1 if st == "active" else 0, st])
        if "keywords" in d and d["keywords"] is not None:
            sets.append("keywords_json=?")
            args.append(json.dumps(_clean_str_list(d["keywords"]), ensure_ascii=False))
        if "exclude_keywords" in d and d["exclude_keywords"] is not None:
            sets.append("exclude_keywords_json=?")
            args.append(json.dumps(_clean_str_list(d["exclude_keywords"]), ensure_ascii=False))
        raw_targets = d.get("target_aweme_ids") if d.get("target_aweme_ids") is not None else d.get("target_awemes")
        if raw_targets is not None:
            sets.append("target_aweme_ids_json=?")
            args.append(json.dumps(extract_aweme_ids(raw_targets), ensure_ascii=False))
        if "target_rooms" in d and d["target_rooms"] is not None:
            sets.append("target_rooms_json=?")
            args.append(json.dumps(_clean_str_list(d["target_rooms"]), ensure_ascii=False))
        raw_modes = d.get("source_modes") if d.get("source_modes") is not None else d.get("sources")
        if raw_modes is not None:
            modes = [m for m in _clean_str_list(raw_modes) if m in VALID_SOURCE_MODES]
            if not modes:
                raise ValueError("source_modes 不能为空")
            sets.append("source_modes_json=?")
            args.append(json.dumps(modes, ensure_ascii=False))
        if "reply_style" in d and d["reply_style"] is not None:
            sets.append("reply_style=?")
            args.append(str(d["reply_style"]).strip()[:64])
        raw_prompt = d.get("reply_prompt") if d.get("reply_prompt") is not None else d.get("persona")
        if raw_prompt is not None:
            sets.append("reply_prompt=?")
            args.append(str(raw_prompt).strip()[:2000])
        if "profile_hook" in d and d["profile_hook"] is not None:
            hk = d["profile_hook"]
            hk_s = str(hk.get("bio") or "") if isinstance(hk, dict) else str(hk)
            sets.append("profile_hook=?")
            args.append(hk_s.strip()[:1000])
        if "city" in d and d["city"] is not None:
            sets.append("city=?")
            args.append(str(d["city"]).strip()[:64])

        dry_val = d.get("dry_run") if d.get("dry_run") is not None else rcfg.get("dry_run")
        if dry_val is not None:
            sets.append("dry_run=?")
            args.append(1 if bool(dry_val) else 0)
        hr_val = d.get("max_per_hour") if d.get("max_per_hour") is not None else rcfg.get("hourly_limit")
        if hr_val is not None:
            sets.append("max_per_hour=?")
            args.append(max(1, min(int(hr_val), 60)))
        day_val = d.get("max_per_day") if d.get("max_per_day") is not None else rcfg.get("daily_limit")
        if day_val is not None:
            sets.append("max_per_day=?")
            args.append(max(1, min(int(day_val), 200)))
        vid_val = d.get("max_per_video") if d.get("max_per_video") is not None else rcfg.get("max_per_video")
        if vid_val is not None:
            sets.append("max_per_video=?")
            args.append(max(1, min(int(vid_val), 20)))

        new_min = existing["min_interval_s"]
        new_max = existing["max_interval_s"]
        min_val = d.get("min_interval_s") if d.get("min_interval_s") is not None else rcfg.get("min_interval_s")
        max_val = d.get("max_interval_s") if d.get("max_interval_s") is not None else rcfg.get("max_interval_s")
        if min_val is not None:
            new_min = max(0.0, min(float(min_val), 600.0))
            sets.append("min_interval_s=?")
            args.append(new_min)
        if max_val is not None:
            new_max = max(new_min, min(float(max_val), 900.0))
            sets.append("max_interval_s=?")
            args.append(new_max)
        elif min_val is not None and new_max < new_min:
            sets.append("max_interval_s=?")
            args.append(new_min)
        if "min_score" in d and d["min_score"] is not None:
            sets.append("min_score=?")
            args.append(max(0, min(int(d["min_score"]), 100)))

        if not sets:
            return existing
        sets.append("updated_at=?")
        args.append(time.time())
        args.append(str(cid))
        with self.store._lock:
            self.store._conn.execute(
                "UPDATE lead_campaigns SET %s WHERE id=?" % ",".join(sets),
                tuple(args),
            )
            self.store._conn.commit()
        return self.get_campaign(cid, owner_id, is_admin)

    def delete_campaign(self, cid: str, owner_id: str, is_admin: bool) -> bool:
        existing = self.get_campaign(cid, owner_id, is_admin)
        if existing is None:
            return False
        with self.store._lock:
            self.store._conn.execute("DELETE FROM lead_captures WHERE campaign_id=?", (str(cid),))
            cur = self.store._conn.execute("DELETE FROM lead_campaigns WHERE id=?", (str(cid),))
            self.store._conn.commit()
            return bool(cur.rowcount > 0)

    # ------------------------------------------------------------ 线索写入与查询
    def _insert_lead_capture(self, row: Dict[str, Any]) -> bool:
        """幂等写入获客线索（同时兼容 campaign_id+comment_id 与 ux_lead_cap_cid 唯一约束），已存在时保留原有状态与草稿。"""
        now = time.time()
        sql = (
            "INSERT INTO lead_captures("
            "owner_id,account_id,campaign_id,source_type,aweme_id,aweme_desc,"
            "aweme_author,room_id,cid,comment_id,root_cid,parent_cid,"
            "peer_uid,peer_sec_uid,peer_name,peer_nickname,comment_text,"
            "matched_keywords_json,intent_score,intent_reason,score,score_reason,"
            "reply_status,like_status,created_at,updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT DO NOTHING"
        )
        cid_val = str(row.get("cid") or row.get("comment_id") or "")
        peer_name = str(row.get("peer_name") or row.get("peer_nickname") or "")[:80]
        score_val = int(row.get("intent_score") if row.get("intent_score") is not None else (row.get("score") or 0))
        reason_val = str(row.get("intent_reason") or row.get("score_reason") or "")[:300]
        vals = (
            str(row.get("owner_id") or ""),
            str(row.get("account_id") or ""),
            str(row["campaign_id"]),
            str(row.get("source_type") or "video_search"),
            str(row.get("aweme_id") or ""),
            str(row.get("aweme_desc") or "")[:300],
            str(row.get("aweme_author") or "")[:120],
            str(row.get("room_id") or ""),
            cid_val,
            cid_val,
            str(row.get("root_cid") or ""),
            str(row.get("parent_cid") or ""),
            str(row.get("peer_uid") or ""),
            str(row.get("peer_sec_uid") or ""),
            peer_name,
            peer_name,
            str(row.get("comment_text") or "")[:2000],
            str(row.get("matched_keywords_json") or "[]"),
            score_val,
            reason_val,
            score_val,
            reason_val,
            "new",
            "not_supported",
            now,
            now,
        )
        with self.store._lock:
            cur = self.store._conn.execute(sql, vals)
            self.store._conn.commit()
            return bool(cur.rowcount and cur.rowcount > 0)

    def _safe_self_uid(self, ac: Any) -> str:
        try:
            sm = getattr(getattr(ac, "acct", None), "sign_material", None) or {}
            uid = str(sm.get("uid") or "").strip()
            if uid:
                return uid
        except Exception:
            pass
        return ""

    # ------------------------------------------------------------ 扫描获客
    async def scan_campaign(
        self,
        cid: str,
        owner_id: str,
        is_admin: bool,
        account_id: Optional[str] = None,
        max_keywords: int = 5,
        max_videos_per_kw: int = 6,
        comments_per_video: int = 25,
        room_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        camp = self.get_campaign(cid, owner_id, is_admin)
        if camp is None:
            return {"ok": False, "not_found": True, "error": "获客任务不存在"}

        eff_account_id = str(account_id or camp.get("account_id") or "").strip()
        camp_owner = str(camp.get("owner_id") or owner_id or "")
        keywords = list(camp.get("keywords") or [])
        exclude_keywords = list(camp.get("exclude_keywords") or [])
        source_modes = list(camp.get("source_modes") or ["video_search", "video_targets"])
        min_score = int(camp.get("min_score") or 20)
        eff_room_id = str(room_id or ((camp.get("target_rooms") or [""])[0])).strip() or None

        need_aweme = any(m in ("video_search", "video_targets") for m in source_modes)
        ac = None
        errors: List[str] = []
        warnings: List[str] = []
        verify_check = False

        if need_aweme and self._aw_getter is not None:
            try:
                ac = await self._aw_getter(eff_account_id or None)
                if not eff_account_id and ac is not None:
                    eff_account_id = str(
                        getattr(getattr(ac, "acct", None), "account_id", "") or ""
                    ).strip()
            except Exception as exc:
                detail = getattr(exc, "detail", None) or str(exc) or type(exc).__name__
                errors.append("账号客户端不可用: %s" % str(detail)[:200])
                ac = None

        if ac is None and need_aweme and "live_danmaku" not in source_modes:
            return {
                "ok": False,
                "campaign_id": cid,
                "account_id": eff_account_id,
                "error": errors[0] if errors else "未绑定可用账号",
                "errors": errors,
            }

        my_uid = self._safe_self_uid(ac) if ac is not None else ""
        target_videos: Dict[str, Dict[str, Any]] = {}
        sources_summary: Dict[str, Any] = {}

        if "video_targets" in source_modes:
            explicit_ids = extract_aweme_ids(camp.get("target_aweme_ids") or [])
            for aid in explicit_ids:
                target_videos.setdefault(
                    aid,
                    {
                        "aweme_id": aid,
                        "desc": "",
                        "author": "",
                        "source_type": "video_targets",
                    },
                )
            sources_summary["video_targets"] = {"videos": len(explicit_ids)}

        if "video_search" in source_modes:
            search_videos = 0
            search_kws = 0
            if ac is None:
                warnings.append("账号客户端不可用，跳过关键词视频搜索")
            elif not keywords:
                warnings.append("任务未配置关键词，跳过关键词视频搜索")
            else:
                kw_cap = max(1, min(int(max_keywords or 5), 20))
                vid_cap = max(1, min(int(max_videos_per_kw or 6), 30))
                for idx, kw in enumerate(keywords[:kw_cap]):
                    if idx > 0:
                        await asyncio.sleep(0.25)
                    search_kws += 1
                    try:
                        sr = await ac.search_batch(kw, n=12, rounds=1)
                    except Exception as exc:
                        errors.append("搜索「%s」失败: %s" % (kw, str(exc)[:160]))
                        continue
                    nil_info = (sr or {}).get("nil_info")
                    sc = (sr or {}).get("status_code")
                    items = list((sr or {}).get("items") or [])
                    if nil_info == "verify_check" or (not items and sc not in (0, None)):
                        if nil_info == "verify_check":
                            verify_check = True
                            warnings.append(
                                "关键词「%s」触发平台 verify_check 验证风控，已保留其余可用来源结果" % kw
                            )
                            break
                        warnings.append("关键词「%s」搜索受限 (status_code=%s)" % (kw, sc))
                        continue
                    for a in items[:vid_cap]:
                        aid = str(a.get("aweme_id") or "").strip()
                        if not aid:
                            continue
                        desc = str(a.get("desc") or "").strip()
                        author = str((a.get("author") or {}).get("nickname") or "").strip()
                        if aid not in target_videos:
                            search_videos += 1
                        target_videos.setdefault(
                            aid,
                            {
                                "aweme_id": aid,
                                "desc": desc,
                                "author": author,
                                "source_type": "video_search",
                            },
                        )
            sources_summary["video_search"] = {
                "keywords_tried": search_kws,
                "videos_discovered": search_videos,
                "verify_check": verify_check,
            }

        scanned_videos = 0
        scanned_comments = 0
        scanned_danmaku = 0
        matched_count = 0
        inserted_count = 0
        duplicate_count = 0
        excluded_count = 0

        def _process_candidate(
            *,
            source_type: str,
            aweme_id: str,
            aweme_desc: str,
            aweme_author: str,
            room_id_val: str,
            comment_id: str,
            parent_cid: str,
            root_cid: str,
            peer_uid: str,
            peer_sec_uid: str,
            peer_name: str,
            comment_text: str,
        ) -> None:
            nonlocal matched_count, inserted_count, duplicate_count, excluded_count
            if my_uid and peer_uid and peer_uid == my_uid:
                return
            matched_kws, score, reason = score_comment(
                comment_text, keywords, exclude_keywords
            )
            if score == 0:
                if "命中排除词" in reason:
                    excluded_count += 1
                return
            if score < min_score:
                return
            matched_count += 1
            cid_val = comment_id
            if not cid_val:
                cid_val = "syn:" + hashlib.sha256(
                    f"{source_type}|{aweme_id}|{room_id_val}|{peer_uid}|{comment_text}".encode(
                        "utf-8", "ignore"
                    )
                ).hexdigest()[:16]
            ok_ins = self._insert_lead_capture(
                {
                    "campaign_id": cid,
                    "owner_id": camp_owner,
                    "account_id": eff_account_id,
                    "source_type": source_type,
                    "aweme_id": aweme_id,
                    "aweme_desc": aweme_desc,
                    "aweme_author": aweme_author,
                    "room_id": room_id_val,
                    "cid": cid_val,
                    "parent_cid": parent_cid,
                    "root_cid": root_cid,
                    "peer_uid": peer_uid,
                    "peer_sec_uid": peer_sec_uid,
                    "peer_name": peer_name,
                    "comment_text": comment_text,
                    "matched_keywords_json": json.dumps(matched_kws, ensure_ascii=False),
                    "intent_score": score,
                    "intent_reason": reason,
                }
            )
            if ok_ins:
                inserted_count += 1
            else:
                duplicate_count += 1

        if ac is not None and target_videos:
            c_limit = max(1, min(int(comments_per_video or 25), 200))
            for v_idx, (aid, vmeta) in enumerate(target_videos.items()):
                if v_idx > 0:
                    await asyncio.sleep(0.15)
                try:
                    cm = await ac.comments_batch(aid, max_items=c_limit)
                except Exception as exc:
                    errors.append("拉取视频 %s 评论失败: %s" % (aid, str(exc)[:160]))
                    continue
                scanned_videos += 1
                aweme_desc = str(vmeta.get("desc") or "")
                aweme_author = str(vmeta.get("author") or "")
                src_type = str(vmeta.get("source_type") or "video_search")
                for c in (cm or {}).get("items") or []:
                    if not isinstance(c, dict):
                        continue
                    scanned_comments += 1
                    u = c.get("user") or {}
                    c_cid = str(c.get("cid") or "").strip()
                    c_root = str(c.get("reply_id") or "").strip()
                    c_parent = str(c.get("reply_to_reply_id") or "").strip()
                    if not c_root or c_root == "0":
                        c_root = c_cid
                    _process_candidate(
                        source_type=src_type,
                        aweme_id=aid,
                        aweme_desc=aweme_desc,
                        aweme_author=aweme_author,
                        room_id_val="",
                        comment_id=c_cid,
                        parent_cid="" if c_parent in ("", "0") else c_parent,
                        root_cid=c_root,
                        peer_uid=str(u.get("uid") or "").strip(),
                        peer_sec_uid=str(u.get("sec_uid") or "").strip(),
                        peer_name=str(u.get("nickname") or "").strip(),
                        comment_text=str(c.get("text") or "").strip(),
                    )
                    for rep in c.get("reply_comment") or []:
                        if not isinstance(rep, dict):
                            continue
                        scanned_comments += 1
                        ru = rep.get("user") or {}
                        r_cid = str(rep.get("cid") or "").strip()
                        _process_candidate(
                            source_type=src_type,
                            aweme_id=aid,
                            aweme_desc=aweme_desc,
                            aweme_author=aweme_author,
                            room_id_val="",
                            comment_id=r_cid,
                            parent_cid=c_cid,
                            root_cid=c_cid or r_cid,
                            peer_uid=str(ru.get("uid") or "").strip(),
                            peer_sec_uid=str(ru.get("sec_uid") or "").strip(),
                            peer_name=str(ru.get("nickname") or "").strip(),
                            comment_text=str(rep.get("text") or "").strip(),
                        )

        if "live_danmaku" in source_modes:
            dmk_rows: List[Dict[str, Any]] = []
            try:
                d_where = ["COALESCE(is_lottery,0)=0", "COALESCE(content,'')<>''"]
                d_args: List[Any] = []
                if eff_account_id:
                    d_where.append("account_id=?")
                    d_args.append(eff_account_id)
                if eff_room_id:
                    d_where.append("room_id=?")
                    d_args.append(eff_room_id)
                d_sql = (
                    "SELECT account_id, room_id, msg_id, ts, user_id, nickname, content "
                    "FROM danmaku WHERE "
                    + " AND ".join(d_where)
                    + " ORDER BY ts DESC LIMIT 300"
                )
                dmk_rows = list(self.store.query(d_sql, tuple(d_args)))
            except Exception as exc:
                errors.append("扫描直播弹幕失败: %s" % str(exc)[:160])

            for dr in dmk_rows:
                scanned_danmaku += 1
                rid_val = str(dr.get("room_id") or "").strip()
                mid_val = str(dr.get("msg_id") or "").strip()
                d_cid = f"dmk:{rid_val}:{mid_val}" if mid_val else ""
                _process_candidate(
                    source_type="live_danmaku",
                    aweme_id="",
                    aweme_desc=(f"直播间 {rid_val}" if rid_val else "直播间弹幕"),
                    aweme_author="",
                    room_id_val=rid_val,
                    comment_id=d_cid,
                    parent_cid="",
                    root_cid="",
                    peer_uid=str(dr.get("user_id") or "").strip(),
                    peer_sec_uid="",
                    peer_name=str(dr.get("nickname") or "").strip(),
                    comment_text=str(dr.get("content") or "").strip(),
                )
            sources_summary["live_danmaku"] = {"scanned": scanned_danmaku}

        now = time.time()
        last_err = (errors[0] if errors and inserted_count == 0 else "")[:300]
        if self._has_sql_conn():
            with self.store._lock:
                self.store._conn.execute(
                    "UPDATE lead_campaigns SET last_scan_at=?, last_error=?, updated_at=? WHERE id=?",
                    (now, last_err, now, cid),
                )
                self.store._conn.commit()

        return {
            "ok": True,
            "campaign_id": cid,
            "account_id": eff_account_id,
            "source_modes": source_modes,
            "scanned_videos": scanned_videos,
            "scanned_comments": scanned_comments,
            "scanned_danmaku": scanned_danmaku,
            "matched": matched_count,
            "inserted": inserted_count,
            "duplicates": duplicate_count,
            "excluded": excluded_count,
            "verify_check": verify_check,
            "warnings": warnings,
            "errors": errors,
            "sources": sources_summary,
        }

    # ------------------------------------------------------------ 线索查询与状态
    def list_leads(
        self,
        owner_id: str,
        is_admin: bool,
        campaign_id: Optional[str] = None,
        account_id: Optional[str] = None,
        status: Optional[str] = None,
        q: Optional[str] = None,
        limit: int = 100,
    ) -> List[Dict[str, Any]]:
        where: List[str] = []
        args: List[Any] = []
        if not is_admin:
            oid = str(owner_id or "").strip()
            if not oid:
                return []
            where.append("owner_id=?")
            args.append(oid)
        if campaign_id:
            where.append("campaign_id=?")
            args.append(str(campaign_id))
        if account_id:
            where.append("account_id=?")
            args.append(str(account_id))
        if status:
            st = str(status).strip()
            if st == "dm_inbound":
                where.append("(reply_status='dm_inbound' OR COALESCE(dm_inbound,0)=1)")
            elif st in ("new", "captured"):
                where.append("reply_status IN ('new','captured')")
            elif st in ("draft", "drafted"):
                where.append("reply_status IN ('draft','drafted')")
            else:
                where.append("reply_status=?")
                args.append(st)
        if q and str(q).strip():
            like = f"%{_escape_like(str(q).strip())}%"
            where.append(
                "(comment_text LIKE ? ESCAPE '\\' OR peer_name LIKE ? ESCAPE '\\' "
                "OR aweme_desc LIKE ? ESCAPE '\\' OR matched_keywords_json LIKE ? ESCAPE '\\')"
            )
            args.extend([like, like, like, like])
        sql = "SELECT * FROM lead_captures"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY intent_score DESC, created_at DESC, id DESC LIMIT ?"
        args.append(max(1, min(int(limit or 100), 500)))
        rows = self._raw_query(sql, args)
        return [x for x in (self._norm_lead(r) for r in rows) if x is not None]

    def _get_lead_checked(
        self,
        lead_id: int,
        owner_id: str,
        is_admin: bool,
    ) -> Optional[Dict[str, Any]]:
        row = self._raw_query_one(
            "SELECT * FROM lead_captures WHERE id=?", (int(lead_id),)
        )
        if row is None:
            return None
        if not is_admin:
            oid = str(owner_id or "").strip()
            if not oid or str(row.get("owner_id") or "") != oid:
                raise PermissionError("无权操作其他用户的线索")
        return self._norm_lead(row)

    def update_lead_status(
        self,
        lead_id: int,
        owner_id: str,
        is_admin: bool,
        status: str,
        note: Optional[str] = None,
        draft_reply: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        lead = self._get_lead_checked(lead_id, owner_id, is_admin)
        if lead is None:
            return None
        st = str(status or "").strip()
        if st not in VALID_LEAD_STATUSES:
            raise ValueError("status 非法，允许值: %s" % list(VALID_LEAD_STATUSES))
        if st == "captured":
            st = "new"
        elif st == "drafted":
            st = "draft"
        now = time.time()
        sets = ["reply_status=?", "updated_at=?"]
        args: List[Any] = [st, now]
        if st == "dm_inbound":
            sets.append("dm_inbound=1")
            if not lead.get("dm_inbound_at"):
                sets.append("dm_inbound_at=?")
                args.append(now)
        elif st == "converted":
            sets.append("dm_inbound=1")
            if not lead.get("dm_inbound_at"):
                sets.append("dm_inbound_at=?")
                args.append(now)
            sets.append("converted_at=?")
            args.append(now)
        elif st == "replied" and not lead.get("replied_at"):
            sets.append("replied_at=?")
            args.append(now)
        if note is not None:
            sets.append("note=?")
            args.append(str(note)[:500])
        if draft_reply is not None:
            clean, verdict = safety.sanitize_reply(str(draft_reply), max_chars=200)
            if not verdict.ok:
                raise ValueError("回复草稿安全检查未通过: %s" % verdict.reason)
            sets.extend(["reply_draft=?", "draft_reply=?"])
            args.extend([clean, clean])
        args.append(int(lead_id))
        with self.store._lock:
            self.store._conn.execute(
                "UPDATE lead_captures SET %s WHERE id=?" % ",".join(sets),
                tuple(args),
            )
            self.store._conn.commit()
        return self._get_lead_checked(lead_id, owner_id, is_admin)

    def funnel_summary(
        self,
        owner_id: str,
        is_admin: bool,
        account_id: Optional[str] = None,
        campaign_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        where: List[str] = []
        args: List[Any] = []
        if not is_admin:
            oid = str(owner_id or "").strip()
            if not oid:
                return {
                    "total": 0, "captured": 0, "new": 0, "draft": 0, "replied": 0,
                    "dm_inbound": 0, "converted": 0, "failed": 0, "skipped": 0,
                    "reply_rate": 0.0, "dm_rate": 0.0, "conversion_rate": 0.0,
                    "by_source": {},
                    "risk": self.risk_assessment(account_id, None),
                }
            where.append("owner_id=?")
            args.append(oid)
        if account_id:
            where.append("account_id=?")
            args.append(str(account_id))
        if campaign_id:
            where.append("campaign_id=?")
            args.append(str(campaign_id))

        cond = (" WHERE " + " AND ".join(where)) if where else ""
        agg = self._raw_query_one(
            "SELECT "
            "  COUNT(*) AS total, "
            "  SUM(CASE WHEN reply_status IN ('new','captured') THEN 1 ELSE 0 END) AS pending_draft, "
            "  SUM(CASE WHEN COALESCE(NULLIF(reply_draft,''),draft_reply,'')<>'' OR reply_status IN ('draft','drafted') THEN 1 ELSE 0 END) AS drafted, "
            "  SUM(CASE WHEN reply_status='replied' OR (replied_at IS NOT NULL AND replied_at>0) THEN 1 ELSE 0 END) AS replied, "
            "  SUM(CASE WHEN COALESCE(dm_inbound,0)=1 OR reply_status IN ('dm_inbound','converted') THEN 1 ELSE 0 END) AS dm_inbound, "
            "  SUM(CASE WHEN reply_status='converted' OR (converted_at IS NOT NULL AND converted_at>0) THEN 1 ELSE 0 END) AS converted, "
            "  SUM(CASE WHEN reply_status='failed' THEN 1 ELSE 0 END) AS failed, "
            "  SUM(CASE WHEN reply_status IN ('skipped','ignored') THEN 1 ELSE 0 END) AS skipped "
            f"FROM lead_captures{cond}",
            args,
        ) or {}
        total = int(agg.get("total") or 0)
        pending_draft = int(agg.get("pending_draft") or 0)
        drafted = int(agg.get("drafted") or 0)
        replied = int(agg.get("replied") or 0)
        dm_inbound = int(agg.get("dm_inbound") or 0)
        converted = int(agg.get("converted") or 0)
        failed = int(agg.get("failed") or 0)
        skipped = int(agg.get("skipped") or 0)

        src_rows = self._raw_query(
            f"SELECT source_type, COUNT(*) AS n FROM lead_captures{cond} GROUP BY source_type",
            args,
        )
        by_source = {str(r["source_type"]): int(r["n"] or 0) for r in src_rows}

        camp = None
        if campaign_id:
            try:
                camp = self.get_campaign(campaign_id, owner_id, is_admin)
            except Exception:
                camp = None

        return {
            "total": total,
            "captured": total,
            "new": pending_draft,
            "pending_draft": pending_draft,
            "draft": drafted,
            "replied": replied,
            "dm_inbound": dm_inbound,
            "converted": converted,
            "failed": failed,
            "skipped": skipped,
            "reply_rate": round(replied * 100.0 / total, 1) if total else 0.0,
            "dm_rate": round(dm_inbound * 100.0 / max(1, replied), 1) if replied else 0.0,
            "conversion_rate": round(converted * 100.0 / total, 1) if total else 0.0,
            "by_source": by_source,
            "risk": self.risk_assessment(account_id, camp),
        }

    # ------------------------------------------------------------ 草稿生成
    async def generate_drafts(
        self,
        owner_id: str,
        is_admin: bool,
        campaign_id: Optional[str] = None,
        lead_ids: Optional[Sequence[int]] = None,
        limit: int = 20,
        persona_override: Optional[str] = None,
    ) -> Dict[str, Any]:
        if campaign_id:
            camp_chk = self.get_campaign(campaign_id, owner_id, is_admin)
            if camp_chk is None:
                raise LookupError("获客任务不存在")

        lim = max(1, min(int(limit or 20), 100))
        leads: List[Dict[str, Any]] = []
        if lead_ids:
            for lid in lead_ids:
                row = self._get_lead_checked(int(lid), owner_id, is_admin)
                if row is None:
                    continue
                if campaign_id and str(row.get("campaign_id")) != str(campaign_id):
                    continue
                leads.append(row)
                if len(leads) >= lim:
                    break
        else:
            where = [
                "reply_status NOT IN ('replied','dm_inbound','converted','skipped','ignored')",
                "(COALESCE(NULLIF(reply_draft,''),draft_reply,'')='' OR reply_status IN ('new','captured','failed'))",
            ]
            args: List[Any] = []
            if not is_admin:
                oid = str(owner_id or "").strip()
                if not oid:
                    return {"ok": True, "generated": 0, "skipped": 0, "items": [], "drafts": {}}
                where.append("owner_id=?")
                args.append(oid)
            if campaign_id:
                where.append("campaign_id=?")
                args.append(str(campaign_id))
            sql = (
                "SELECT * FROM lead_captures WHERE "
                + " AND ".join(where)
                + " ORDER BY intent_score DESC, id ASC LIMIT ?"
            )
            args.append(lim)
            leads = [
                x for x in (self._norm_lead(r) for r in self._raw_query(sql, args))
                if x is not None
            ]

        rt = self._get_router()
        llm_ready = self._router_ready(rt)
        camp_cache: Dict[str, Dict[str, Any]] = {}
        used_replies: List[str] = []
        angles = (
            "以算一笔实在账的切入点自然回复",
            "以避坑提醒+实用经验口吻切入",
            "以先共情对方疑问再给小建议口吻切入",
            "以同行实测对比+温和引导看主页或私信切入",
            "以简洁接地气的问答口吻切入",
        )

        generated = 0
        skipped = 0
        out_items: List[Dict[str, Any]] = []
        drafts_map: Dict[str, str] = {}

        for idx, lead in enumerate(leads):
            lid = int(lead["id"])
            if lead.get("reply_status") in ("replied", "dm_inbound", "converted"):
                skipped += 1
                continue
            c_text = str(lead.get("comment_text") or "").strip()

            in_verdict = safety.classify_input(c_text)
            if not in_verdict.ok:
                now = time.time()
                reason_msg = "安全边界跳过: %s" % in_verdict.category_name
                with self.store._lock:
                    self.store._conn.execute(
                        "UPDATE lead_captures SET reply_status='skipped', reply_error=?, updated_at=? WHERE id=?",
                        (reason_msg, now, lid),
                    )
                    self.store._conn.commit()
                skipped += 1
                out_items.append({"id": lid, "status": "skipped", "reason": reason_msg})
                continue

            cid_camp = str(lead.get("campaign_id") or "")
            if cid_camp not in camp_cache:
                c_obj = self._raw_query_one(
                    "SELECT * FROM lead_campaigns WHERE id=?", (cid_camp,)
                )
                camp_cache[cid_camp] = self._norm_campaign(c_obj) or {
                    "id": cid_camp,
                    "industry": "ride_hailing",
                    "reply_style": "peer_helper",
                    "reply_prompt": "",
                    "profile_hook": LEAD_PRESETS["ride_hailing"]["default_profile_hook"],
                    "city": "",
                }
            camp = camp_cache[cid_camp]
            industry = str(camp.get("industry") or "ride_hailing")
            preset = LEAD_PRESETS.get(industry) or LEAD_PRESETS["general"]

            draft = ""
            model_used = "template:fallback"
            if llm_ready:
                style_key = str(camp.get("reply_style") or preset["default_reply_style"])
                style_desc = next(
                    (s["prompt"] for s in preset.get("reply_styles", []) if s["key"] == style_key),
                    "",
                )
                city_note = f"目标城市：{camp['city']}。" if camp.get("city") else ""
                hook_note = str(camp.get("profile_hook") or preset.get("default_profile_hook") or "")[:300]
                avoid_note = (
                    ("；不要与以下刚生成句式雷同：" + " / ".join(used_replies[-3:]))
                    if used_replies
                    else ""
                )
                persona = (
                    str(persona_override or "").strip()
                    or (
                        f"你是{preset['name']}领域的资深同行/调度顾问，正在抖音评论区用真诚接地气、"
                        "像熟人交流的口吻帮网友答疑。绝对不要留微信号、手机号、QQ、网址或做收益承诺，"
                        "只允许温和引导查看主页简介或私信交流。"
                    )
                )
                extra = "\n".join(
                    x
                    for x in (
                        style_desc,
                        city_note,
                        f"主页承接钩子背景：{hook_note}" if hook_note else "",
                        f"补充要求：{camp['reply_prompt']}" if camp.get("reply_prompt") else "",
                        f"本条防重复切入角度：{angles[idx % len(angles)]}{avoid_note}",
                        "字数严格控制在 25-95 字，1-2 句话，只输出回复正文。",
                    )
                    if x
                )
                msgs = safety.build_comment_messages(
                    persona=persona,
                    aweme_desc=str(lead.get("aweme_desc") or ""),
                    comment_text=c_text,
                    author=str(lead.get("peer_name") or ""),
                    extra=extra,
                )
                try:
                    resp = await rt.chat(
                        msgs,
                        max_tokens=220,
                        temperature=0.8,
                        user_key="lead:%s:%s" % (cid_camp, lid),
                        options={"thinking": False, "search": False},
                    )
                    raw_out = str((resp or {}).get("content") or "")
                    clean_out, out_verdict = safety.sanitize_reply(raw_out, max_chars=120)
                    if out_verdict.ok and clean_out and clean_out not in used_replies:
                        draft = clean_out
                        model_used = str((resp or {}).get("model_name") or "llm")
                except Exception:
                    draft = ""

            if not draft:
                draft = _fallback_lead_reply(
                    lead, camp, variant_index=idx, recent_replies=used_replies
                )
                model_used = "template:fallback"

            draft, out_verdict = safety.sanitize_reply(draft, max_chars=120)
            if not out_verdict.ok or not draft:
                draft = _fallback_lead_reply(
                    lead, camp, variant_index=idx + 1, recent_replies=used_replies
                )
                model_used = "template:fallback"

            used_replies.append(draft)
            now = time.time()
            with self.store._lock:
                self.store._conn.execute(
                    "UPDATE lead_captures SET reply_draft=?, draft_reply=?, draft_model=?, "
                    "reply_status='draft', reply_error='', updated_at=? WHERE id=?",
                    (draft, draft, model_used[:80], now, lid),
                )
                self.store._conn.commit()
            generated += 1
            drafts_map[str(lid)] = draft
            out_items.append(
                {
                    "id": lid,
                    "status": "draft",
                    "reply_draft": draft,
                    "draft_reply": draft,
                    "reply_text": draft,
                    "draft_model": model_used,
                }
            )

        return {
            "ok": True,
            "generated": generated,
            "skipped": skipped,
            "items": out_items,
            "drafts": drafts_map,
        }

    # ------------------------------------------------------------ 评论发布与节奏控制
    def _video_reply_count(self, account_id: str, aweme_id: str) -> int:
        if not aweme_id:
            return 0
        row = self._raw_query_one(
            "SELECT COUNT(*) AS n FROM lead_captures "
            "WHERE account_id=? AND aweme_id=? "
            "AND (reply_status='replied' OR (replied_at IS NOT NULL AND replied_at>0))",
            (str(account_id), str(aweme_id)),
        )
        return int((row or {}).get("n") or 0)

    async def publish_leads(
        self,
        owner_id: str,
        is_admin: bool,
        lead_ids: Sequence[int],
        confirm: bool = False,
        dry_run_override: Optional[bool] = None,
        pace_sleep: bool = True,
    ) -> Dict[str, Any]:
        ids: List[int] = []
        seen: set = set()
        for x in (lead_ids or ()):
            v = int(x)
            if v not in seen:
                seen.add(v)
                ids.append(v)
        if not ids:
            raise ValueError("请至少选择一条线索")

        leads: List[Optional[Dict[str, Any]]] = [
            self._get_lead_checked(lid, owner_id, is_admin) for lid in ids
        ]

        camp_cache: Dict[str, Dict[str, Any]] = {}
        for ld in leads:
            if ld is None:
                continue
            cid_camp = str(ld.get("campaign_id") or "")
            if cid_camp not in camp_cache:
                camp_cache[cid_camp] = self._norm_campaign(
                    self._raw_query_one("SELECT * FROM lead_campaigns WHERE id=?", (cid_camp,))
                ) or {
                    "id": cid_camp,
                    "dry_run": True,
                    "max_per_hour": 8,
                    "max_per_day": 30,
                    "max_per_video": 2,
                    "min_interval_s": 25.0,
                    "max_interval_s": 55.0,
                }

        allow_write = bool(self._setting("security.allow_write", False))

        will_real_post = False
        for ld in leads:
            if ld is None:
                continue
            camp = camp_cache[str(ld.get("campaign_id") or "")]
            eff_dry = (
                bool(dry_run_override)
                if dry_run_override is not None
                else bool(camp.get("dry_run", True))
            )
            if not eff_dry:
                will_real_post = True
                break

        if will_real_post and not bool(confirm):
            return {
                "ok": False,
                "blocked": True,
                "blocked_reason": "confirm_required",
                "error": "真实发布评论需要显式确认 confirm=true（默认仅允许 dry_run 预览）",
                "sent": 0,
                "published": 0,
                "dry_run_count": 0,
                "skipped": 0,
                "failed": 0,
                "results": [],
            }
        if will_real_post and not allow_write:
            return {
                "ok": False,
                "blocked": True,
                "blocked_reason": "allow_write_disabled",
                "error": "发布已被安全总闸 (security.allow_write=false) 拦截",
                "sent": 0,
                "published": 0,
                "dry_run_count": 0,
                "skipped": 0,
                "failed": 0,
                "results": [],
            }

        sent = 0
        dry_run_count = 0
        skipped = 0
        failed = 0
        results: List[Dict[str, Any]] = []
        ac_cache: Dict[str, Any] = {}
        acct_usage_cache: Dict[str, Tuple[int, int]] = {}
        video_usage_cache: Dict[Tuple[str, str], int] = {}
        real_attempts = 0

        for idx, lid in enumerate(ids):
            ld = leads[idx]
            if ld is None:
                skipped += 1
                results.append({"id": lid, "lead_id": lid, "ok": False, "status": "skipped", "reason": "not_found"})
                continue
            camp = camp_cache[str(ld.get("campaign_id") or "")]
            eff_dry = (
                bool(dry_run_override)
                if dry_run_override is not None
                else bool(camp.get("dry_run", True))
            )
            eff_acct = str(ld.get("account_id") or camp.get("account_id") or "").strip()
            aweme_id = str(ld.get("aweme_id") or "").strip()
            src_type = str(ld.get("source_type") or "")

            if not aweme_id:
                skipped += 1
                reason_code = (
                    "live_danmaku_no_comment_target"
                    if src_type == "live_danmaku"
                    else "missing_aweme_id"
                )
                results.append(
                    {
                        "id": lid,
                        "lead_id": lid,
                        "ok": False,
                        "status": "skipped",
                        "reason": reason_code,
                        "detail": "直播间弹幕线索无关联作品 aweme_id，无法调用 comment_publish，仅支持主页/私信转化",
                    }
                )
                continue

            if ld.get("reply_status") == "replied" or (ld.get("replied_at") and float(ld["replied_at"]) > 0):
                skipped += 1
                results.append({"id": lid, "lead_id": lid, "ok": False, "status": "skipped", "reason": "already_replied"})
                continue

            draft = str(ld.get("reply_draft") or ld.get("draft_reply") or "").strip()
            if not draft:
                skipped += 1
                results.append({"id": lid, "lead_id": lid, "ok": False, "status": "skipped", "reason": "empty_draft"})
                continue

            verdict = safety.classify_output(draft, max_chars=120)
            if not verdict.ok:
                skipped += 1
                results.append(
                    {
                        "id": lid,
                        "lead_id": lid,
                        "ok": False,
                        "status": "skipped",
                        "reason": "unsafe_draft: %s" % verdict.reason,
                    }
                )
                continue

            cid_val = str(ld.get("cid") or ld.get("comment_id") or "").strip()
            root_cid = str(ld.get("root_cid") or "").strip()
            if not root_cid or root_cid == "0":
                root_cid = cid_val or "0"
            reply_to = cid_val if (cid_val and root_cid != cid_val) else "0"

            if eff_dry:
                dry_run_count += 1
                results.append(
                    {
                        "id": lid,
                        "lead_id": lid,
                        "aweme_id": aweme_id,
                        "ok": True,
                        "status": "dry_run",
                        "dry_run": True,
                        "draft": draft,
                        "reply_text": draft,
                        "reply_id": root_cid,
                        "reply_to_reply_id": reply_to,
                    }
                )
                continue

            if eff_acct not in acct_usage_cache:
                acct_usage_cache[eff_acct] = self._usage_counts(
                    account_id=eff_acct or None,
                    campaign_id=None if eff_acct else camp.get("id"),
                )
            hr_used, day_used = acct_usage_cache[eff_acct]
            max_hr = max(1, int(camp.get("max_per_hour") or 8))
            max_day = max(1, int(camp.get("max_per_day") or 30))
            max_vid = max(1, int(camp.get("max_per_video") or 2))

            if hr_used >= max_hr:
                skipped += 1
                results.append({"id": lid, "lead_id": lid, "ok": False, "status": "skipped", "reason": "hourly_cap_reached"})
                continue
            if day_used >= max_day:
                skipped += 1
                results.append({"id": lid, "lead_id": lid, "ok": False, "status": "skipped", "reason": "daily_cap_reached"})
                continue
            vkey = (eff_acct, aweme_id)
            if vkey not in video_usage_cache:
                video_usage_cache[vkey] = self._video_reply_count(eff_acct, aweme_id)
            if video_usage_cache[vkey] >= max_vid:
                skipped += 1
                results.append({"id": lid, "lead_id": lid, "ok": False, "status": "skipped", "reason": "video_cap_reached"})
                continue

            if eff_acct not in ac_cache:
                if self._aw_getter is None:
                    failed += 1
                    results.append({"id": lid, "lead_id": lid, "ok": False, "status": "failed", "error": "aw_getter 未配置"})
                    continue
                try:
                    ac_cache[eff_acct] = await self._aw_getter(eff_acct or None)
                except Exception as exc:
                    err = str(getattr(exc, "detail", None) or exc)[:240]
                    now = time.time()
                    with self.store._lock:
                        self.store._conn.execute(
                            "UPDATE lead_captures SET reply_status='failed', reply_error=?, updated_at=? WHERE id=?",
                            (err, now, lid),
                        )
                        self.store._conn.commit()
                    failed += 1
                    results.append({"id": lid, "lead_id": lid, "ok": False, "status": "failed", "error": err})
                    continue

            ac = ac_cache[eff_acct]

            if real_attempts > 0 and pace_sleep:
                min_s = max(0.0, float(camp.get("min_interval_s") if camp.get("min_interval_s") is not None else 25.0))
                max_s = max(min_s, float(camp.get("max_interval_s") if camp.get("max_interval_s") is not None else 55.0))
                delay = min(120.0, random.uniform(min_s, max_s))
                if delay > 0:
                    await asyncio.sleep(delay)

            real_attempts += 1
            try:
                res = await ac.comment_publish(
                    aweme_id,
                    draft,
                    reply_id=root_cid,
                    reply_to_reply_id=reply_to,
                )
            except Exception as exc:
                res = {"ok": False, "status_msg": "%s: %s" % (type(exc).__name__, exc)}

            now = time.time()
            if res and res.get("ok"):
                reply_cid = str(res.get("cid") or "")
                with self.store._lock:
                    self.store._conn.execute(
                        "UPDATE lead_captures SET reply_status='replied', reply_cid=?, "
                        "replied_at=?, reply_error='', updated_at=? WHERE id=?",
                        (reply_cid, now, now, lid),
                    )
                    self.store._conn.commit()
                acct_usage_cache[eff_acct] = (hr_used + 1, day_used + 1)
                video_usage_cache[vkey] = video_usage_cache[vkey] + 1
                sent += 1
                results.append(
                    {
                        "id": lid,
                        "lead_id": lid,
                        "aweme_id": aweme_id,
                        "ok": True,
                        "dry_run": False,
                        "status": "replied",
                        "reply_cid": reply_cid,
                        "reply_text": draft,
                        "replied_at": now,
                    }
                )
            else:
                err_msg = str(
                    (res or {}).get("status_msg")
                    or ("status_code=%s" % (res or {}).get("status_code"))
                    or "发布失败"
                )[:300]
                with self.store._lock:
                    self.store._conn.execute(
                        "UPDATE lead_captures SET reply_status='failed', reply_error=?, updated_at=? WHERE id=?",
                        (err_msg, now, lid),
                    )
                    self.store._conn.commit()
                failed += 1
                results.append(
                    {
                        "id": lid,
                        "lead_id": lid,
                        "aweme_id": aweme_id,
                        "ok": False,
                        "status": "failed",
                        "error": err_msg,
                        "status_code": (res or {}).get("status_code"),
                    }
                )

        return {
            "ok": True,
            "blocked": False,
            "dry_run": bool(dry_run_override) if dry_run_override is not None else (not will_real_post),
            "sent": sent,
            "published": sent,
            "dry_run_count": dry_run_count,
            "simulated": dry_run_count,
            "skipped": skipped,
            "failed": failed,
            "results": results,
        }

    # ------------------------------------------------------------ 主页钩子生成
    async def generate_profile_hook(
        self,
        industry: str = "ride_hailing",
        city: str = "",
        company: str = "",
        advantages: str = "",
        wechat_hint: str = "",
        account_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        ind = industry if industry in LEAD_PRESETS else "general"
        preset = LEAD_PRESETS[ind]
        city_s = str(city or "").strip()
        comp_s = str(company or "").strip()
        adv_s = str(advantages or "").strip()
        hint_s = str(wechat_hint or "").strip()

        tpl = preset["profile_hook_templates"][0]
        city_prefix = f"{city_s}" if city_s else "本地"
        comp_line = f"{comp_s}｜" if comp_s else ""
        adv_line = adv_s if adv_s else ("纯电合规/合同透明/不玩套路" if ind == "ride_hailing" else "透明报价/真实案例/一对一对接")
        dm_guide = hint_s if hint_s else ("直接私信发【城市】领对比明细" if ind == "ride_hailing" else "直接私信留言需求即可")

        if ind == "ride_hailing":
            fallback_bio = (
                f"🚗 {comp_line}{city_prefix}合规网约车运力｜老司机实诚避坑\n"
                f"✅ {adv_line}\n"
                f"📩 {dm_guide}"
            )[:110]
            fallback_pinned = (
                f"很多问{city_prefix}跑网约车月租、双证和流水明细的朋友，"
                f"我已经把{adv_line}的实测对照整理在主页简介里，想按自己情况算笔账直接私信发我城市就行。"
            )
            fallback_dm = (
                f"你好呀！欢迎来了解{city_prefix}跑车和车源情况～"
                "方便说下你现在主要想跑哪个平台、打算全职还是兼职、目前拿到人证了吗？"
                "我给你按真实出车成本算一笔对照账，绝对不绕弯子。"
            )
        else:
            fallback_bio = (
                f"✨ {comp_line}{city_prefix}行业实战分享\n"
                f"✅ {adv_line}\n"
                f"📩 {dm_guide}"
            )[:110]
            fallback_pinned = (
                f"评论区咨询{adv_line}的朋友较多，完整清单已放主页置顶，"
                "需要一对一参考方案可直接私信我留言关键词。"
            )
            fallback_dm = tpl["dm_greeting"]

        profile_bio = fallback_bio
        pinned_comment = fallback_pinned
        dm_greeting = fallback_dm
        source = "template"
        model_name = "template"

        rt = self._get_router()
        if self._router_ready(rt):
            sys_prompt = safety.build_system_prompt(
                persona=(
                    "你是抖音增长运营与私域承接文案专家，擅长设计高信任感、低风控、高私信转化率的"
                    "账号主页简介、置顶视频评论钩子与私信自动迎宾话术。"
                ),
                extra=(
                    "严格遵守平台规则：置顶评论与对外文案绝不能直接留手机号、微信号、QQ、外链或做保本保赚承诺；"
                    "请返回合法 JSON，键名固定为 profile_bio, pinned_comment, dm_greeting。"
                ),
                scene="chat",
            )
            user_prompt = (
                f"行业：{preset['name']}\n"
                f"城市：{city_s or '全国/本地'}\n"
                f"机构/车队名：{comp_s or '个人车队/老司机经验号'}\n"
                f"核心优势：{adv_s or adv_line}\n"
                f"引导方式：{hint_s or dm_guide}\n\n"
                "请生成 3 段文案并返回 JSON：\n"
                "1. profile_bio：抖音主页简介（80字内，带清晰定位+差异化优势+主动私信引导）\n"
                "2. pinned_comment：置顶视频评论区第一条引导语（90字内，温和引导看主页或私信）\n"
                "3. dm_greeting：粉丝主动私信后的高情商迎宾语（110字内，自然追问城市/需求）"
            )
            try:
                if hasattr(rt, "chat_json"):
                    obj, meta = await rt.chat_json(
                        [
                            {"role": "system", "content": sys_prompt},
                            {"role": "user", "content": user_prompt},
                        ],
                        max_tokens=500,
                        temperature=0.7,
                        user_key="lead:hook:%s:%s" % (ind, account_id or "default"),
                        options={"thinking": False, "search": False},
                    )
                else:
                    res = await rt.chat(
                        [
                            {"role": "system", "content": sys_prompt},
                            {"role": "user", "content": user_prompt},
                        ],
                        max_tokens=500,
                        temperature=0.7,
                        user_key="lead:hook:%s:%s" % (ind, account_id or "default"),
                        options={"thinking": False, "search": False},
                    )
                    meta = res or {}
                    txt = str((res or {}).get("content") or "").strip()
                    i, j = txt.find("{"), txt.rfind("}")
                    obj = json.loads(txt[i:j + 1]) if (i >= 0 and j > i) else {}
                if isinstance(obj, dict):
                    b_raw = str(obj.get("profile_bio") or "").strip()
                    p_raw = str(obj.get("pinned_comment") or "").strip()
                    d_raw = str(obj.get("dm_greeting") or "").strip()
                    if b_raw and safety.classify_output(b_raw, max_chars=200).ok:
                        profile_bio = b_raw[:120]
                        source = "llm"
                    if p_raw:
                        p_clean, pv = safety.sanitize_reply(p_raw, max_chars=120)
                        if pv.ok and p_clean:
                            pinned_comment = p_clean
                            source = "llm"
                    if d_raw:
                        d_clean, dv = safety.sanitize_reply(d_raw, max_chars=140)
                        if dv.ok and d_clean:
                            dm_greeting = d_clean
                            source = "llm"
                    if source == "llm":
                        model_name = str((meta or {}).get("model_name") or "llm")
            except Exception:
                pass

        return {
            "ok": True,
            "industry": ind,
            "industry_name": preset["name"],
            "city": city_s,
            "company": comp_s,
            "account_id": str(account_id or ""),
            "profile_bio": profile_bio,
            "bio": profile_bio,
            "pinned_comment": pinned_comment,
            "dm_greeting": dm_greeting,
            "im_welcome": dm_greeting,
            "im_persona": preset["im_persona"],
            "im_prompt": preset["im_prompt"],
            "source": source,
            "model": model_name,
        }
