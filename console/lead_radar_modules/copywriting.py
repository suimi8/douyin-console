# -*- coding: utf-8 -*-
"""Template rendering, DM opener generation, and safe fallback copywriting."""
from __future__ import annotations

import re
from typing import Any, Dict, Sequence

from ._runtime import safety

_TOPIC_PLACEHOLDER_RE = re.compile(
    r"\{(主题|昵称|城市|关键词|视频标题|topic|nickname|city|keyword|title)\}",
    re.IGNORECASE,
)


def build_dm_opener(lead: Dict[str, Any], city: str = "") -> str:
    """生成可直接复制用于抖音私信首句破冰的合规自然话术（不含违禁引流词）。"""
    ld = lead if isinstance(lead, dict) else {}
    nick = str(ld.get("peer_name") or ld.get("peer_nickname") or "").strip()
    greeting = f"{nick}你好！" if nick else "师傅你好！"
    city_s = str(city or "").strip()
    ip_label = str(ld.get("peer_ip_label") or "").strip()
    loc_hint = city_s or ip_label
    tags = list(ld.get("intent_tags") or [])
    comment = str(ld.get("comment_text") or "").strip()

    if "询价/月租" in tags:
        loc_pfx = f"{loc_hint}的" if loc_hint else ""
        cand = (
            f"{greeting}刚在评论区看到你在了解{loc_pfx}租车费用和月租情况，不同车型包不包维保差别挺大的，"
            "你打算全职还是兼职跑？我可以把本地常见合规纯电方案明细发你对照参考下～"
        )
    elif "押金/避坑" in tags:
        loc_q = f"你在{loc_hint}这边跑吗？" if loc_hint else "你目前在哪个城市跑？"
        cand = (
            f"{greeting}看到你在评论区关心押金和退车避坑这块，签约前确实要把违约和退押条款核对清楚。"
            f"{loc_q}我可以发一份本地租车避坑核对清单给你参考，少踩坑。"
        )
    elif "双证/入行" in tags:
        loc_q = f"打算在{loc_hint}跑吗？" if loc_hint else "打算在哪个城市跑？"
        cand = (
            f"{greeting}看到你在了解跑网约车的双证和入行条件，现在各平台查合规挺严的。"
            f"你目前驾龄满三年了吗、{loc_q}需要的话我把当地双证流程和新手避坑要点发你参考。"
        )
    elif "求带/私信意向" in tags:
        loc_pfx = f"{loc_hint}本地" if loc_hint else "合规"
        cand = (
            f"{greeting}看到你在评论区留言想进一步了解，这边平时专注{loc_pfx}纯电车源和新手算账答疑。"
            "方便说下你现在所在区域和跑车计划吗？我按你的情况帮你把成本账算清楚。"
        )
    elif "流水/接单" in tags:
        loc_pfx = f"{loc_hint}的" if loc_hint else ""
        cand = (
            f"{greeting}看到你在关注{loc_pfx}单量和流水行情，现在跑车挺看高峰时段和账号权重的。"
            "你平时打算跑白班还是夜班？可以交流下当地真实热区和成本测算。"
        )
    elif "车型/充换电" in tags:
        loc_q = f"你在{loc_hint}跑吗？" if loc_hint else "你目前在哪个城市跑？"
        cand = (
            f"{greeting}看到你在关注纯电车型和充换电这块，跑车选车重点看实际续航和电费成本。"
            f"{loc_q}我把这边跑得比较稳的几款合规纯电车型对比发你参考下。"
        )
    elif comment:
        snippet = comment[:18] + ("…" if len(comment) > 18 else "")
        loc_pfx = loc_hint or "行业"
        cand = (
            f"{greeting}刚在评论区看到你提到「{snippet}」，这边平时也在整理{loc_pfx}实测经验和避坑明细，"
            "方便的话可以聊聊你的具体情况，给你做个客观参考～"
        )
    else:
        loc_pfx = loc_hint or "本地"
        cand = (
            f"{greeting}刚在评论区看到你的留言，这边整理了一份{loc_pfx}实用参考明细，"
            "有什么想核对的问题随时发我就行～"
        )

    clean, verdict = safety.sanitize_reply(cand, max_chars=160)
    if verdict.ok and clean:
        return clean
    return "你好！刚在评论区看到你的留言，方便说下你目前关注的具体情况或所在城市吗？我发一份实用参考明细给你对照～"


def render_topic_template(
    template: str,
    *,
    topic: str = "",
    nickname: str = "",
    city: str = "",
    keyword: str = "",
    video_title: str = "",
    max_chars: int = 120,
) -> str:
    """渲染主题话术模板变量，折叠冗余空白并通过 ai_safety.sanitize_reply 合规校验。"""
    raw = str(template or "").strip()
    if not raw:
        return ""
    topic_s = str(topic or "").strip()[:80]
    nick_s = str(nickname or "").strip()[:32]
    city_s = str(city or "").strip()[:32]
    kw_s = str(keyword or "").strip()[:40]
    title_s = str(video_title or "").strip()[:50]
    mapping = {
        "主题": topic_s,
        "topic": topic_s,
        "昵称": nick_s,
        "nickname": nick_s,
        "城市": city_s,
        "city": city_s,
        "关键词": kw_s,
        "keyword": kw_s,
        "视频标题": title_s,
        "title": title_s,
    }
    text = _TOPIC_PLACEHOLDER_RE.sub(
        lambda m: mapping.get(m.group(1).lower(), ""), raw
    )
    text = re.sub(r"[\x00-\x1f\x7f\u200b-\u200f\u202a-\u202e\u2060\ufeff]+", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    text = re.sub(r"([，,。.！!？?、；;])\1+", r"\1", text).strip()
    clean, verdict = safety.sanitize_reply(text, max_chars=max_chars)
    if verdict.ok and clean:
        return clean
    return ""


def _fallback_video_topic_comment(
    *,
    title: str = "",
    author_name: str = "",
    topic: str = "",
    city: str = "",
    variant_index: int = 0,
    recent_comments: Sequence[str] = (),
) -> str:
    """无 LLM 或模型失败时，围绕指定主题为他人视频生成自然、不重复的一级公开评论。"""
    topic_s = str(topic or "").strip()[:40]
    city_s = str(city or "").strip()[:16]
    title_s = re.sub(r"#\S+", "", str(title or "")).strip()[:24]
    author_s = str(author_name or "").strip()[:16]
    city_tag = f"{city_s}这边" if city_s else "不同地方"
    recent_set = {str(x).strip() for x in (recent_comments or ()) if str(x).strip()}

    topic_label = f"「{topic_s}」" if topic_s else "这个话题"
    title_hint = f"看你讲{title_s}" if title_s else "刚刷到这条分享"
    author_hint = f"@{author_s} " if author_s else ""

    pool = [
        f"{title_hint}挺实在的，最近刚好也在整理{topic_label}的实操避坑点，{city_tag}情况差别挺大，同关注的可以交流下",
        f"说到点子上了！关于{topic_label}新手确实容易踩细节坑，先把核心成本和条款核对明白最稳妥",
        f"{author_hint}这条讲得挺接地气，{topic_label}这块我平时也做过不少实测对比，经验整理在主页了欢迎交流",
        f"同关注{topic_label}！{city_tag}近期变化挺明显的，想少走弯路的朋友可以先多对比真实案例再做决定",
        f"点赞收藏了，{topic_label}确实要结合实际体验慢慢算细账，有同方向的朋友欢迎一起切磋聊聊",
    ]
    n = len(pool)
    for step in range(n):
        cand = pool[(variant_index + step) % n]
        clean, verdict = safety.sanitize_reply(cand, max_chars=120)
        if verdict.ok and clean and clean not in recent_set:
            return clean
    clean, _ = safety.sanitize_reply(pool[variant_index % n], max_chars=120)
    return clean or f"刚看到这条分享，关于{topic_label}挺有同感的，欢迎一起交流实用经验。"


def _fallback_lead_reply(
    lead: Dict[str, Any],
    campaign: Dict[str, Any],
    variant_index: int = 0,
    recent_replies: Sequence[str] = (),
    topic: str = "",
) -> str:
    """无 LLM 或模型失败时的多变体拟人化回复生成器（避开重复刷屏与违禁硬广）。"""
    comment = str(lead.get("comment_text") or "").strip()
    city = str(campaign.get("city") or "").strip()
    industry = str(campaign.get("industry") or "ride_hailing").strip()
    topic_s = str(topic or campaign.get("topic") or "").strip()[:40]
    city_tag = f"{city}" if city else "当地"
    recent_set = {str(x).strip() for x in (recent_replies or ()) if str(x).strip()}

    if topic_s:
        snippet = comment[:14] + ("…" if len(comment) > 14 else "")
        q_hint = f"针对你提到的「{snippet}」，" if snippet else ""
        pool = [
            f"{q_hint}围绕「{topic_s}」这块，{city_tag}这边建议先把核心成本和细节条款核对明白，主页有实测整理也可私信聊",
            f"你问的点很实在！关于「{topic_s}」不同情况差别挺大，我把{city_tag}常见避坑要点放主页了，想细聊可私信",
            f"同关注「{topic_s}」，{q_hint}新手最容易忽略隐形细节，先多对照几份真实经验最稳妥，有具体疑问欢迎私信",
            f"关于「{topic_s}」确实值得提前算清细账，{city_tag}这边实操对比我整理在主页简介里了，需要随时私信交流",
        ]
        n = len(pool)
        for step in range(n):
            cand = pool[(variant_index + step) % n]
            clean, verdict = safety.sanitize_reply(cand, max_chars=120)
            if verdict.ok and clean and clean not in recent_set:
                return clean
        clean, verdict = safety.sanitize_reply(pool[variant_index % n], max_chars=120)
        if verdict.ok and clean:
            return clean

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
