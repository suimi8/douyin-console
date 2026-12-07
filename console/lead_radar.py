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
import inspect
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


_asyncio_to_thread = asyncio.to_thread
_asyncio_wait_for = asyncio.wait_for
_AsyncioTimeoutError = asyncio.TimeoutError


async def _to_thread(func: Any, /, *args: Any, **kwargs: Any) -> Any:
    fn = getattr(asyncio, "to_thread", None) or _asyncio_to_thread
    return await fn(func, *args, **kwargs)


async def _wait_for(coro: Any, timeout: Optional[float]) -> Any:
    fn = getattr(asyncio, "wait_for", None) or _asyncio_wait_for
    return await fn(coro, timeout=timeout)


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
VALID_MATCH_MODES = ("keyword", "intent", "all")
VALID_REPLY_MODES = ("ai_topic", "template_batch")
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

_EXTRA_INTENT_PHRASES: Tuple[Tuple[str, int], ...] = (
    ("新手", 12),
    ("驾龄", 12),
    ("驾照", 10),
    ("满三年", 12),
    ("押金", 14),
    ("月租", 14),
    ("日租", 14),
    ("纯电", 10),
    ("双证", 14),
    ("人证", 12),
    ("车证", 12),
    ("带带", 14),
    ("求带", 14),
    ("怎么加入", 16),
    ("怎么报名", 16),
    ("怎么联系", 16),
    ("私信", 12),
    ("有意", 14),
    ("想了解", 14),
    ("多少钱", 14),
    ("哪个城市", 12),
    ("在哪个区", 12),
    ("地址", 10),
    ("招聘", 12),
    ("招人", 12),
    ("招司机", 14),
    ("要什么条件", 14),
    ("一口价", 10),
    ("流水", 12),
)


def _build_video_intent_phrases() -> Tuple[Tuple[str, int], ...]:
    merged: Dict[str, int] = {}
    for phrase, pts in (*_INTENT_PHRASES, *_EXTRA_INTENT_PHRASES):
        if phrase not in merged or pts > merged[phrase]:
            merged[phrase] = pts
    return tuple(sorted(merged.items(), key=lambda kv: (-len(kv[0]), -kv[1], kv[0])))


_VIDEO_INTENT_PHRASES: Tuple[Tuple[str, int], ...] = _build_video_intent_phrases()

_CITY_TO_PROVINCE: Dict[str, str] = {
    "成都": "四川",
    "杭州": "浙江",
    "宁波": "浙江",
    "温州": "浙江",
    "武汉": "湖北",
    "广州": "广东",
    "深圳": "广东",
    "佛山": "广东",
    "东莞": "广东",
    "南京": "江苏",
    "苏州": "江苏",
    "无锡": "江苏",
    "西安": "陕西",
    "郑州": "河南",
    "长沙": "湖南",
    "济南": "山东",
    "青岛": "山东",
    "沈阳": "辽宁",
    "大连": "辽宁",
    "哈尔滨": "黑龙江",
    "长春": "吉林",
    "福州": "福建",
    "厦门": "福建",
    "合肥": "安徽",
    "南昌": "江西",
    "昆明": "云南",
    "贵阳": "贵州",
    "南宁": "广西",
    "太原": "山西",
    "石家庄": "河北",
    "兰州": "甘肃",
    "海口": "海南",
    "三亚": "海南",
    "呼和浩特": "内蒙古",
    "乌鲁木齐": "新疆",
    "银川": "宁夏",
    "西宁": "青海",
    "拉萨": "西藏",
    "北京": "北京",
    "上海": "上海",
    "天津": "天津",
    "重庆": "重庆",
}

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


def _clean_script_templates(raw: Any) -> List[str]:
    """清理主题话术模板列表（按行拆分，不按逗号拆分，保留自然标点并去重）。"""
    if raw is None:
        return []
    if isinstance(raw, str):
        items = re.split(r"[\r\n]+", raw)
    elif isinstance(raw, (list, tuple, set)):
        items = [str(x or "") for x in raw]
    else:
        return []
    out: List[str] = []
    seen: set = set()
    for it in items:
        s = re.sub(r"[\x00-\x1f\x7f\u200b-\u200f\u202a-\u202e\u2060\ufeff]+", " ", it)
        s = re.sub(r"\s+", " ", s).strip()[:300]
        if s and s not in seen:
            seen.add(s)
            out.append(s)
            if len(out) >= 50:
                break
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


def _safe_int(val: Any, default: int = 0) -> int:
    if val is None or val == "":
        return default
    try:
        return int(float(val))
    except (TypeError, ValueError):
        return default


def _safe_ts(val: Any) -> Optional[float]:
    if val is None or val == "":
        return None
    try:
        f = float(val)
        if f <= 0:
            return None
        return int(f) if f.is_integer() else f
    except (TypeError, ValueError):
        return None


def _extract_aweme_meta(
    a: Dict[str, Any],
    source_type: str = "video_search",
) -> Optional[Dict[str, Any]]:
    if not isinstance(a, dict):
        return None
    aweme_id = str(a.get("aweme_id") or "").strip()
    if not aweme_id:
        return None
    author = a.get("author") if isinstance(a.get("author"), dict) else {}
    author_name = str(author.get("nickname") or "").strip()
    author_uid = str(author.get("uid") or "").strip()
    author_sec_uid = str(author.get("sec_uid") or "").strip()

    cover = ""
    video_obj = a.get("video") if isinstance(a.get("video"), dict) else {}
    for ckey in ("cover", "origin_cover", "dynamic_cover"):
        cobj = video_obj.get(ckey)
        if isinstance(cobj, dict):
            for u in (cobj.get("url_list") or ()):
                us = str(u or "").strip()
                if us:
                    cover = us
                    break
        if cover:
            break
    if not cover:
        raw_cov = a.get("cover")
        if isinstance(raw_cov, str):
            cover = raw_cov.strip()
        elif isinstance(raw_cov, dict):
            for u in (raw_cov.get("url_list") or ()):
                us = str(u or "").strip()
                if us:
                    cover = us
                    break

    stats = a.get("statistics") or a.get("stats") or {}
    if not isinstance(stats, dict):
        stats = {}
    return {
        "aweme_id": aweme_id,
        "desc": str(a.get("desc") or "").strip(),
        "author_name": author_name,
        "author_uid": author_uid,
        "author_sec_uid": author_sec_uid,
        "cover": cover,
        "create_time": _safe_ts(a.get("create_time")),
        "comment_count": max(0, _safe_int(stats.get("comment_count"), 0)),
        "digg_count": max(0, _safe_int(stats.get("digg_count"), 0)),
        "share_count": max(0, _safe_int(stats.get("share_count"), 0)),
        "collect_count": max(0, _safe_int(stats.get("collect_count"), 0)),
        "video_url": f"https://www.douyin.com/video/{aweme_id}",
        "author_url": f"https://www.douyin.com/user/{author_sec_uid}" if author_sec_uid else "",
        "source_type": source_type,
    }


def _norm_region_token(raw: str) -> str:
    s = str(raw or "").strip()
    for prefix in ("IP属地：", "IP属地:", "ip属地：", "ip属地:", "属地：", "属地:"):
        if s.startswith(prefix):
            s = s[len(prefix):].strip()
    for suffix in ("特别行政区", "维吾尔自治区", "回族自治区", "壮族自治区", "自治区", "省", "市"):
        if len(s) > len(suffix) and s.endswith(suffix):
            s = s[:-len(suffix)]
            break
    return s.strip()


def _matches_ip_filter(ip_label: str, ip_filter: str) -> bool:
    """按城市/省份归属地匹配评论者 ip_label（支持如“成都”匹配“四川”或“成都”）。"""
    flt = str(ip_filter or "").strip()
    if not flt:
        return True
    label_norm = _norm_region_token(ip_label)
    if not label_norm:
        return False
    label_low = label_norm.lower()
    label_prov = _CITY_TO_PROVINCE.get(label_norm, "")

    tokens = [t for t in re.split(r"[,，/、;；\s]+", flt) if t.strip()]
    if not tokens:
        return True
    for raw_tok in tokens:
        tok = _norm_region_token(raw_tok)
        if not tok:
            continue
        tok_low = tok.lower()
        if tok_low in label_low:
            return True
        mapped_prov = _CITY_TO_PROVINCE.get(tok, "")
        if mapped_prov and mapped_prov.lower() in label_low:
            return True
        if label_prov and label_prov.lower() == tok_low:
            return True
    return False


def score_video_comment(
    text: str,
    keywords: Sequence[str],
    exclude_keywords: Sequence[str] = (),
    match_mode: str = "keyword",
) -> Tuple[List[str], int, str]:
    """视频评论多模式打分（keyword / intent / all）。

    - ``keyword``: 严格委托给 ``score_comment()``，保持原有精确关键词匹配行为；
    - ``intent``: 命中任务关键词或高意向提问词即保留，适合在精选垂直视频下挖掘司机/买家提问；
    - ``all``: 保留除过短与排除词外的所有评论，命中关键词/意向词享高分，其余给基础分 30。
    """
    raw = str(text or "").strip()
    if len(raw) < 2:
        return ([], 0, "评论过短或为空")
    low = raw.lower()

    for ek in (exclude_keywords or ()):
        ek_s = str(ek or "").strip()
        if ek_s and ek_s.lower() in low:
            return ([], 0, "命中排除词: %s" % ek_s)

    mode = str(match_mode or "keyword").strip().lower()
    if mode == "keyword":
        return score_comment(raw, keywords, exclude_keywords)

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

    intent_hits: List[str] = []
    intent_bonus = 0
    for phrase, pts in _VIDEO_INTENT_PHRASES:
        if phrase in low:
            if any(phrase != h and phrase in h for h in intent_hits):
                continue
            intent_hits.append(phrase)
            intent_bonus += pts

    if matched or intent_hits:
        score = 40 + min(25, len(matched) * 12) + min(35, intent_bonus)
        if len(raw) >= 10:
            score += 5
        score = int(max(0, min(100, score)))
        if matched and intent_hits:
            reason = "命中关键词: %s | 意向词: %s" % (
                "、".join(matched[:6]),
                "、".join(intent_hits[:5]),
            )
        elif matched:
            reason = "命中关键词: %s" % "、".join(matched[:6])
        else:
            reason = "高意向提问: %s" % "、".join(intent_hits[:5])
        return (matched or intent_hits[:3], score, reason)

    if mode == "all":
        return ([], 30, "视频热评（全部浏览模式）")
    return ([], 0, "未命中关键词或意向提问词")


_RIDE_HAILING_ANCHORS: Tuple[str, ...] = (
    "网约车", "滴滴", "租车", "司机", "跑车", "流水", "双证", "人证", "车证",
    "押金", "合规", "纯电", "换电", "高德", "t3", "曹操", "花小猪", "车队",
    "运力", "加盟", "招募", "月租", "日租", "以租代购", "一口价", "特惠", "派单",
)
_RIDE_HAILING_HIGH_VALUE: Tuple[str, ...] = (
    "租车", "新手", "入行", "避坑", "流水", "押金", "双证", "招司机",
    "加盟", "月租", "体验", "真实", "收入", "攻略", "对比", "干货",
)
_RIDE_HAILING_STRONG_INTENT: Tuple[str, ...] = (
    "租车", "月租", "日租", "押金", "双证", "人证", "车证", "招司机",
    "招募", "运力", "车队", "加盟", "以租代购", "入行", "避坑", "合规",
)
_RIDE_HAILING_NOISE: Tuple[str, ...] = (
    "搞笑", "段子", "小品", "剧本", "剧情演绎", "乘客吐槽", "打车奇葩",
    "恶搞", "整蛊", "相亲", "穿搭", "美食探店",
)
_GENERAL_HIGH_VALUE: Tuple[str, ...] = (
    "攻略", "避坑", "真实", "体验", "对比", "干货", "报价", "费用",
    "推荐", "靠谱", "测评", "入门", "新手", "怎么选",
)
_GENERAL_NOISE: Tuple[str, ...] = (
    "搞笑", "段子", "小品", "剧本", "剧情演绎", "恶搞", "整蛊",
)


def score_video_relevance(
    video: Dict[str, Any],
    keywords: Sequence[str],
    exclude_keywords: Sequence[str] = (),
    industry: str = "ride_hailing",
) -> Dict[str, Any]:
    """评估候选视频与获客任务主题的关联度 (0-100)，用于二次确认过滤泛娱乐/跑题视频。"""
    v = video if isinstance(video, dict) else {}
    desc = str(v.get("desc") or "").strip()
    raw_author = v.get("author")
    if isinstance(raw_author, dict):
        author_name = str(v.get("author_name") or raw_author.get("nickname") or "").strip()
    else:
        author_name = str(v.get("author_name") or raw_author or "").strip()
    search_kws = _clean_str_list(v.get("matched_keywords") or [])

    stats = v.get("statistics") or v.get("stats") or {}
    if not isinstance(stats, dict):
        stats = {}
    comment_count = max(
        0,
        _safe_int(
            v.get("comment_count") if v.get("comment_count") is not None else stats.get("comment_count"),
            0,
        ),
    )
    is_explicit_target = str(v.get("source_type") or "") == "video_targets"

    title_low = desc.lower()
    author_low = author_name.lower()
    combined_low = f"{desc} {author_name}".lower()

    for ek in (exclude_keywords or ()):
        ek_s = str(ek or "").strip()
        if ek_s and ek_s.lower() in combined_low:
            return {
                "relevance_score": 10,
                "relevance_tier": "low",
                "is_relevant": False,
                "relevance_reason": "命中排除词: %s" % ek_s,
                "relevance_matched_keywords": [],
                "relevance_excluded_hit": ek_s,
            }

    ind = str(industry or "ride_hailing").strip().lower()
    is_rh = ind == "ride_hailing" or "ride" in ind

    title_kw_hits: List[str] = []
    author_kw_hits: List[str] = []
    seen_kw_low: set = set()
    for kw in (keywords or ()):
        kw_s = str(kw or "").strip()
        if not kw_s:
            continue
        kw_low = kw_s.lower()
        if kw_low in seen_kw_low:
            continue
        if kw_low in title_low:
            seen_kw_low.add(kw_low)
            title_kw_hits.append(kw_s)
        elif kw_low in author_low:
            seen_kw_low.add(kw_low)
            author_kw_hits.append(kw_s)

    title_anchor_hits: List[str] = []
    author_anchor_hits: List[str] = []
    if is_rh:
        for anc in _RIDE_HAILING_ANCHORS:
            if anc in title_low:
                if not any(anc in h.lower() for h in title_kw_hits):
                    title_anchor_hits.append(anc)
            elif anc in author_low:
                if not any(anc in h.lower() for h in (*title_kw_hits, *author_kw_hits)):
                    author_anchor_hits.append(anc)

    matched_in_title: List[str] = []
    seen_m: set = set()
    for item in (*title_kw_hits, *author_kw_hits, *title_anchor_hits, *author_anchor_hits):
        il = item.lower()
        if il not in seen_m:
            seen_m.add(il)
            matched_in_title.append(item)

    # 1) 标题/作者主题匹配基础分 (最高 65 分；仅靠搜索词回流给温和加分，防止跑题视频拿高分)
    base_pts = 0
    if title_kw_hits:
        base_pts += 32 + min(28, (len(title_kw_hits) - 1) * 14)
    if author_kw_hits:
        base_pts += min(24, len(author_kw_hits) * 14)
    if title_anchor_hits:
        if not title_kw_hits:
            base_pts += 28 + min(24, (len(title_anchor_hits) - 1) * 12)
        else:
            base_pts += min(20, len(title_anchor_hits) * 8)
    if author_anchor_hits:
        base_pts += min(18, 12 + (len(author_anchor_hits) - 1) * 6)
    if search_kws:
        base_pts += 14 if len(search_kws) >= 2 else 10
    base_pts = min(65, base_pts)

    # 2) 招募/入行高价值信号加分 (最高 +20 分；仅在具备主题命中时生效)
    hv_cues = _RIDE_HAILING_HIGH_VALUE if is_rh else _GENERAL_HIGH_VALUE
    has_domain_hit = bool(title_kw_hits or author_kw_hits or title_anchor_hits or author_anchor_hits)
    hv_hits = [cue for cue in hv_cues if cue in title_low] if has_domain_hit else []
    hv_bonus = min(20, len(hv_hits) * 8)

    # 3) 评论区活跃度加减分
    comment_delta = 0
    if comment_count >= 100:
        comment_delta = 15
    elif comment_count >= 20:
        comment_delta = 8
    elif comment_count == 0 and not is_explicit_target:
        comment_delta = -8

    # 4) 跑题/泛娱乐噪声扣分 (-30 分；若同时具备强招募/租车意图则豁免)
    noise_cues = _RIDE_HAILING_NOISE if is_rh else _GENERAL_NOISE
    noise_hits = [n for n in noise_cues if n in combined_low]
    if is_rh:
        has_strong_intent = any(s in combined_low for s in _RIDE_HAILING_STRONG_INTENT)
    else:
        has_strong_intent = len(title_kw_hits) >= 2
    noise_penalty = 30 if (noise_hits and not has_strong_intent) else 0

    score = int(max(0, min(100, base_pts + hv_bonus + comment_delta - noise_penalty)))
    tier = "high" if score >= 70 else ("medium" if score >= 45 else "low")

    reason_parts: List[str] = []
    if matched_in_title:
        reason_parts.append("标题/作者命中: %s" % "、".join(matched_in_title[:5]))
    elif search_kws:
        reason_parts.append("仅搜索词关联(%s)，标题未直接提及主题" % "、".join(search_kws[:3]))
    else:
        reason_parts.append("标题与作者未命中核心主题词")
    if hv_hits:
        reason_parts.append("高价值信号: %s" % "、".join(hv_hits[:4]))
    if comment_count >= 100:
        reason_parts.append("高讨论评论(%d条)" % comment_count)
    elif comment_count >= 20:
        reason_parts.append("评论活跃(%d条)" % comment_count)
    elif comment_count == 0 and not is_explicit_target:
        reason_parts.append("暂无评论")
    if noise_penalty:
        reason_parts.append("疑似泛娱乐/跑题(%s)" % "、".join(noise_hits[:3]))

    return {
        "relevance_score": score,
        "relevance_tier": tier,
        "is_relevant": bool(score >= 45),
        "relevance_reason": " | ".join(reason_parts),
        "relevance_matched_keywords": matched_in_title[:8],
        "relevance_excluded_hit": "",
    }


_COMMENT_INTENT_TAG_RULES: Tuple[Tuple[str, Tuple[str, ...]], ...] = (
    ("询价/月租", ("多少钱", "月租", "日租", "租金", "费用", "报价", "收费", "划算", "价格", "怎么租")),
    ("双证/入行", ("双证", "人证", "车证", "驾龄", "驾照", "满三年", "考证", "条件", "注册", "怎么跑", "新手", "想跑", "入行", "合规")),
    ("押金/避坑", ("押金", "退押", "退车", "套路", "违约", "坑", "靠谱", "合同", "以租代购")),
    ("求带/私信意向", ("求带", "带带", "私信", "联系", "怎么加入", "怎么报名", "有意", "想了解", "在哪", "地址", "公司", "车队", "招司机", "招人")),
    ("流水/接单", ("流水", "一天跑", "月入", "保底", "抽成", "一口价", "特惠", "有单", "没单", "派单", "单量")),
    ("车型/充换电", ("纯电", "换电", "充电", "续航", "比亚迪", "秦", "埃安", "aion", "荣威", "几何", "车型")),
)
_HIGH_INTENT_DM_TAGS = frozenset(("询价/月租", "双证/入行", "求带/私信意向", "押金/避坑"))
_QUESTION_CUES: Tuple[str, ...] = (
    "?", "？", "怎么", "多少", "吗", "哪里", "在哪", "请问", "求", "能跑", "划算",
)


def classify_comment_intent(
    text: str,
    matched_keywords: Sequence[str] = (),
    ip_label: str = "",
    city: str = "",
    score: Optional[int] = None,
) -> Dict[str, Any]:
    """提取评论结构化意向标签、提问标记与推荐跟进动作（reply_and_dm / reply / observe）。"""
    raw = str(text or "").strip()
    low = raw.lower()

    tags: List[str] = []
    for tag_name, cues in _COMMENT_INTENT_TAG_RULES:
        if any(cue in low for cue in cues):
            tags.append(tag_name)

    city_s = str(city or "").strip()
    ip_s = str(ip_label or "").strip()
    if city_s and ip_s and _matches_ip_filter(ip_s, city_s):
        tags.append("本地同城")

    has_question = any(q in raw for q in _QUESTION_CUES)

    if score is not None:
        eff_score = _safe_int(score, 0)
    else:
        eff_score = 50 if (tags or matched_keywords) else 0

    if eff_score >= 70 or (has_question and any(t in _HIGH_INTENT_DM_TAGS for t in tags)):
        action = "reply_and_dm"
    elif eff_score >= 45:
        action = "reply"
    else:
        action = "observe"

    return {
        "intent_tags": tags,
        "has_question": has_question,
        "recommended_action": action,
    }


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


def _escape_like(val: str) -> str:
    return (
        str(val or "")
        .replace("\\", "\\\\")
        .replace("%", "\\%")
        .replace("_", "\\_")
    )


_TOPIC_PLACEHOLDER_RE = re.compile(
    r"\{(主题|昵称|城市|关键词|视频标题|topic|nickname|city|keyword|title)\}",
    re.IGNORECASE,
)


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
            topic TEXT NOT NULL DEFAULT '',
            reply_mode TEXT NOT NULL DEFAULT 'ai_topic',
            script_templates_json TEXT NOT NULL DEFAULT '[]',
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
            aweme_author_sec_uid TEXT NOT NULL DEFAULT '',
            aweme_cover TEXT NOT NULL DEFAULT '',
            aweme_create_time REAL,
            aweme_comment_count INTEGER NOT NULL DEFAULT 0,
            aweme_digg_count INTEGER NOT NULL DEFAULT 0,
            room_id TEXT DEFAULT '',
            cid TEXT NOT NULL DEFAULT '',
            comment_id TEXT NOT NULL DEFAULT '',
            root_cid TEXT DEFAULT '',
            parent_cid TEXT DEFAULT '',
            peer_uid TEXT DEFAULT '',
            peer_sec_uid TEXT DEFAULT '',
            peer_name TEXT DEFAULT '',
            peer_nickname TEXT NOT NULL DEFAULT '',
            peer_ip_label TEXT NOT NULL DEFAULT '',
            comment_text TEXT NOT NULL DEFAULT '',
            comment_digg_count INTEGER NOT NULL DEFAULT 0,
            comment_create_time REAL,
            matched_keywords_json TEXT NOT NULL DEFAULT '[]',
            intent_score INTEGER NOT NULL DEFAULT 0,
            intent_reason TEXT DEFAULT '',
            intent_tags_json TEXT NOT NULL DEFAULT '[]',
            recommended_action TEXT NOT NULL DEFAULT 'reply',
            video_relevance_score INTEGER NOT NULL DEFAULT 0,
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
            "ALTER TABLE lead_campaigns ADD COLUMN topic TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE lead_campaigns ADD COLUMN reply_mode TEXT NOT NULL DEFAULT 'ai_topic'",
            "ALTER TABLE lead_campaigns ADD COLUMN script_templates_json TEXT NOT NULL DEFAULT '[]'",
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
            "ALTER TABLE lead_captures ADD COLUMN aweme_author_sec_uid TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE lead_captures ADD COLUMN aweme_cover TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE lead_captures ADD COLUMN aweme_create_time REAL",
            "ALTER TABLE lead_captures ADD COLUMN aweme_comment_count INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE lead_captures ADD COLUMN aweme_digg_count INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE lead_captures ADD COLUMN peer_ip_label TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE lead_captures ADD COLUMN comment_digg_count INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE lead_captures ADD COLUMN comment_create_time REAL",
            "ALTER TABLE lead_captures ADD COLUMN intent_tags_json TEXT NOT NULL DEFAULT '[]'",
            "ALTER TABLE lead_captures ADD COLUMN recommended_action TEXT NOT NULL DEFAULT 'reply'",
            "ALTER TABLE lead_captures ADD COLUMN video_relevance_score INTEGER NOT NULL DEFAULT 0",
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

    @staticmethod
    def score_video_comment(
        text: str,
        keywords: Sequence[str],
        exclude_keywords: Sequence[str] = (),
        match_mode: str = "keyword",
    ) -> Tuple[List[str], int, str]:
        return score_video_comment(text, keywords, exclude_keywords, match_mode=match_mode)

    @staticmethod
    def score_video_relevance(
        video: Dict[str, Any],
        keywords: Sequence[str],
        exclude_keywords: Sequence[str] = (),
        industry: str = "ride_hailing",
    ) -> Dict[str, Any]:
        return score_video_relevance(video, keywords, exclude_keywords, industry=industry)

    @staticmethod
    def classify_comment_intent(
        text: str,
        matched_keywords: Sequence[str] = (),
        ip_label: str = "",
        city: str = "",
        score: Optional[int] = None,
    ) -> Dict[str, Any]:
        return classify_comment_intent(
            text, matched_keywords, ip_label=ip_label, city=city, score=score
        )

    @staticmethod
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
        return render_topic_template(
            template,
            topic=topic,
            nickname=nickname,
            city=city,
            keyword=keyword,
            video_title=video_title,
            max_chars=max_chars,
        )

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
        script_templates = self._decode_json_list(out.pop("script_templates_json", "[]"))
        topic = str(out.get("topic") or "").strip()
        raw_reply_mode = str(out.get("reply_mode") or "ai_topic").strip().lower()
        reply_mode = raw_reply_mode if raw_reply_mode in VALID_REPLY_MODES else "ai_topic"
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
        out["topic"] = topic
        out["reply_mode"] = reply_mode
        out["script_templates"] = script_templates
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

        aweme_id_val = str(out.get("aweme_id") or "").strip()
        aweme_author_val = str(out.get("aweme_author") or "").strip()
        aweme_author_sec_uid = str(out.get("aweme_author_sec_uid") or "").strip()
        peer_sec_uid_val = str(out.get("peer_sec_uid") or "").strip()

        out["aweme_author"] = aweme_author_val
        out["aweme_author_sec_uid"] = aweme_author_sec_uid
        out["aweme_cover"] = str(out.get("aweme_cover") or "").strip()
        out["aweme_create_time"] = _safe_ts(out.get("aweme_create_time"))
        out["aweme_comment_count"] = max(0, _safe_int(out.get("aweme_comment_count"), 0))
        out["aweme_digg_count"] = max(0, _safe_int(out.get("aweme_digg_count"), 0))
        out["peer_ip_label"] = str(out.get("peer_ip_label") or "").strip()
        out["comment_digg_count"] = max(0, _safe_int(out.get("comment_digg_count"), 0))
        out["comment_create_time"] = _safe_ts(out.get("comment_create_time"))
        out["video_url"] = f"https://www.douyin.com/video/{aweme_id_val}" if aweme_id_val else ""
        out["author_url"] = (
            f"https://www.douyin.com/user/{aweme_author_sec_uid}" if aweme_author_sec_uid else ""
        )
        out["peer_url"] = (
            f"https://www.douyin.com/user/{peer_sec_uid_val}" if peer_sec_uid_val else ""
        )

        raw_tags = out.get("intent_tags_json")
        decoded_tags = self._decode_json_list(raw_tags)
        raw_action = str(out.get("recommended_action") or "").strip()
        need_lazy_intent = (not decoded_tags) or (raw_action not in ("reply_and_dm", "reply", "observe"))
        if need_lazy_intent:
            ci = classify_comment_intent(
                str(out.get("comment_text") or ""),
                matched,
                ip_label=out["peer_ip_label"],
                score=score_val,
            )
            if not decoded_tags:
                decoded_tags = ci["intent_tags"]
            if (raw_action not in ("reply_and_dm", "reply", "observe")) or (
                not self._decode_json_list(raw_tags) and raw_action == "reply"
            ):
                raw_action = ci["recommended_action"]

        out["intent_tags"] = decoded_tags
        out["intent_tags_json"] = json.dumps(decoded_tags, ensure_ascii=False)
        out["recommended_action"] = raw_action
        out["relevance_level"] = (
            "high" if score_val >= 75 else ("medium" if score_val >= 55 else "normal")
        )
        out["video_relevance_score"] = max(0, _safe_int(out.get("video_relevance_score"), 0))
        out["dm_opener"] = build_dm_opener(out)
        return out

    # ------------------------------------------------------------ 能力与风控评估
    def _usage_counts(
        self,
        account_id: Optional[str] = None,
        campaign_id: Optional[str] = None,
        owner_id: Optional[str] = None,
        is_admin: bool = True,
    ) -> Tuple[int, int]:
        """从 lead_captures 统计近 1 小时与近 24 小时已真实回复条数。"""
        now = time.time()
        where = ["(reply_status='replied' OR (replied_at IS NOT NULL AND replied_at > 0))"]
        args: List[Any] = []
        if not is_admin:
            oid = str(owner_id or "").strip()
            if owner_id is not None and not oid:
                return 0, 0
            if oid:
                where.append("owner_id=?")
                args.append(oid)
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
        hr_cnt = int((r_hour or {}).get("n") or 0)
        day_cnt = int((r_day or {}).get("n") or 0)
        if account_id:
            try:
                ev_hr = self._raw_query_one(
                    "SELECT COUNT(*) AS n FROM event_log "
                    "WHERE topic='leads.video_batch_comment' AND account_id=? AND ts >= ?",
                    (str(account_id), now - 3600.0),
                )
                ev_day = self._raw_query_one(
                    "SELECT COUNT(*) AS n FROM event_log "
                    "WHERE topic='leads.video_batch_comment' AND account_id=? AND ts >= ?",
                    (str(account_id), now - 86400.0),
                )
                hr_cnt += int((ev_hr or {}).get("n") or 0)
                day_cnt += int((ev_day or {}).get("n") or 0)
            except Exception:
                pass
        return hr_cnt, day_cnt

    def risk_assessment(
        self,
        account_id: Optional[str] = None,
        campaign: Optional[Dict[str, Any]] = None,
        owner_id: Optional[str] = None,
        is_admin: bool = True,
    ) -> Dict[str, Any]:
        """诚实透明的能力边界与防封风控状态评估。"""
        camp = campaign or {}
        eff_acct = str(account_id or camp.get("account_id") or "").strip()
        camp_id = str(camp.get("id") or "").strip() or None
        hourly_used, daily_used = self._usage_counts(
            account_id=eff_acct or None,
            campaign_id=None if eff_acct else camp_id,
            owner_id=owner_id,
            is_admin=is_admin,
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
        comment_ai_dry_run = bool(self._setting("comment_ai.dry_run", False))
        comment_real_send_enabled = bool(allow_write and (not comment_ai_dry_run))
        dry_run = bool(camp.get("dry_run", True)) if camp else True
        can_live_publish = bool(
            comment_real_send_enabled and (not dry_run) and rem_hr > 0 and rem_day > 0
        )

        risk_level = "low"
        if not can_live_publish:
            risk_level = "guarded"
        elif min_ivl < 15.0 or max_hr > 15 or max_day > 60:
            risk_level = "elevated"

        return {
            "account_id": eff_acct,
            "comment_publish_ready": True,
            "comment_publish_endpoint": "/aweme/v1/web/comment/publish",
            "comment_real_send_enabled": comment_real_send_enabled,
            "comment_ai_dry_run": comment_ai_dry_run,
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
                "comment_ai_dry_run": comment_ai_dry_run,
                "comment_real_send_enabled": comment_real_send_enabled,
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

    get_risk_status = risk_assessment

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
        topic = str(d.get("topic") or "").strip()[:200]
        raw_rm = str(d.get("reply_mode") or "ai_topic").strip().lower()
        if raw_rm not in VALID_REPLY_MODES:
            raise ValueError("reply_mode 仅支持 ai_topic / template_batch")
        script_templates = _clean_script_templates(d.get("script_templates"))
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
            topic, raw_rm, json.dumps(script_templates, ensure_ascii=False),
        )
        sql = (
            "INSERT INTO lead_campaigns("
            "id,owner_id,account_id,name,industry,status,"
            "keywords_json,exclude_keywords_json,source_modes_json,target_aweme_ids_json,"
            "profile_hook,reply_style,"
            "max_per_hour,max_per_day,max_per_video,min_interval_s,max_interval_s,"
            "dry_run,auto_reply_enabled,enabled,last_scan_at,created_at,updated_at,"
            "reply_prompt,city,target_rooms_json,min_score,last_error,"
            "topic,reply_mode,script_templates_json"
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
        if "topic" in d and d["topic"] is not None:
            sets.append("topic=?")
            args.append(str(d["topic"]).strip()[:200])
        if "reply_mode" in d and d["reply_mode"] is not None:
            rm_val = str(d["reply_mode"]).strip().lower()
            if rm_val not in VALID_REPLY_MODES:
                raise ValueError("reply_mode 仅支持 ai_topic / template_batch")
            sets.append("reply_mode=?")
            args.append(rm_val)
        if "script_templates" in d and d["script_templates"] is not None:
            sets.append("script_templates_json=?")
            args.append(json.dumps(_clean_script_templates(d["script_templates"]), ensure_ascii=False))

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
    def _insert_lead_capture_id(self, row: Dict[str, Any]) -> Optional[int]:
        """幂等写入获客线索并返回新插入行 id（重复冲突返回 None，保留原有状态与草稿）。"""
        now = time.time()
        sql = (
            "INSERT INTO lead_captures("
            "owner_id,account_id,campaign_id,source_type,aweme_id,aweme_desc,"
            "aweme_author,aweme_author_sec_uid,aweme_cover,aweme_create_time,"
            "aweme_comment_count,aweme_digg_count,room_id,cid,comment_id,root_cid,parent_cid,"
            "peer_uid,peer_sec_uid,peer_name,peer_nickname,peer_ip_label,comment_text,"
            "comment_digg_count,comment_create_time,"
            "matched_keywords_json,intent_score,intent_reason,"
            "intent_tags_json,recommended_action,video_relevance_score,"
            "score,score_reason,"
            "reply_status,like_status,created_at,updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT DO NOTHING"
        )
        cid_val = str(row.get("cid") or row.get("comment_id") or "")
        peer_name = str(row.get("peer_name") or row.get("peer_nickname") or "")[:80]
        score_val = int(row.get("intent_score") if row.get("intent_score") is not None else (row.get("score") or 0))
        reason_val = str(row.get("intent_reason") or row.get("score_reason") or "")[:300]
        raw_tags = row.get("intent_tags_json")
        if raw_tags is None and row.get("intent_tags") is not None:
            raw_tags = json.dumps(list(row.get("intent_tags") or []), ensure_ascii=False)
        tags_json = str(raw_tags or "[]")
        rec_action = str(row.get("recommended_action") or "reply").strip() or "reply"
        if rec_action not in ("reply_and_dm", "reply", "observe"):
            rec_action = "reply"
        vid_rel = max(0, min(_safe_int(row.get("video_relevance_score"), 0), 100))
        vals = (
            str(row.get("owner_id") or ""),
            str(row.get("account_id") or ""),
            str(row["campaign_id"]),
            str(row.get("source_type") or "video_search"),
            str(row.get("aweme_id") or ""),
            str(row.get("aweme_desc") or "")[:300],
            str(row.get("aweme_author") or "")[:120],
            str(row.get("aweme_author_sec_uid") or "")[:160],
            str(row.get("aweme_cover") or "")[:1000],
            _safe_ts(row.get("aweme_create_time")),
            max(0, _safe_int(row.get("aweme_comment_count"), 0)),
            max(0, _safe_int(row.get("aweme_digg_count"), 0)),
            str(row.get("room_id") or ""),
            cid_val,
            cid_val,
            str(row.get("root_cid") or ""),
            str(row.get("parent_cid") or ""),
            str(row.get("peer_uid") or ""),
            str(row.get("peer_sec_uid") or ""),
            peer_name,
            peer_name,
            str(row.get("peer_ip_label") or "").strip()[:64],
            str(row.get("comment_text") or "")[:2000],
            max(0, _safe_int(row.get("comment_digg_count"), 0)),
            _safe_ts(row.get("comment_create_time")),
            str(row.get("matched_keywords_json") or "[]"),
            score_val,
            reason_val,
            tags_json,
            rec_action,
            vid_rel,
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
            if cur.rowcount and cur.rowcount > 0:
                return int(cur.lastrowid)
            return None

    def _insert_lead_capture(self, row: Dict[str, Any]) -> bool:
        """幂等写入获客线索（同时兼容 campaign_id+comment_id 与 ux_lead_cap_cid 唯一约束），已存在时保留原有状态与草稿。"""
        return self._insert_lead_capture_id(row) is not None

    def _safe_self_uid(self, ac: Any) -> str:
        try:
            sm = getattr(getattr(ac, "acct", None), "sign_material", None) or {}
            uid = str(sm.get("uid") or "").strip()
            if uid:
                return uid
        except Exception:
            pass
        return ""

    # ------------------------------------------------------------ 视频发现（两段式第一阶段）
    def _video_captured_counts(
        self,
        owner_id: str,
        is_admin: bool,
        account_id: str,
        campaign_id: str,
        aweme_ids: Sequence[str],
    ) -> Dict[str, int]:
        ids = [str(x).strip() for x in (aweme_ids or ()) if str(x).strip()]
        if not ids:
            return {}
        placeholders = ",".join("?" * len(ids))
        where = [f"aweme_id IN ({placeholders})"]
        args: List[Any] = list(ids)
        if campaign_id:
            where.append("campaign_id=?")
            args.append(str(campaign_id))
        else:
            if account_id:
                where.append("account_id=?")
                args.append(str(account_id))
            if not is_admin:
                oid = str(owner_id or "").strip()
                if not oid:
                    return {}
                where.append("owner_id=?")
                args.append(oid)
        rows = self._raw_query(
            f"SELECT aweme_id, COUNT(*) AS n FROM lead_captures WHERE {' AND '.join(where)} GROUP BY aweme_id",
            args,
        )
        return {str(r["aweme_id"]): int(r.get("n") or 0) for r in rows}

    async def discover_videos(
        self,
        owner_id: str,
        is_admin: bool,
        *,
        account_id: Optional[str] = None,
        campaign_id: Optional[str] = None,
        keywords: Optional[Sequence[str]] = None,
        target_aweme_ids: Optional[Sequence[str]] = None,
        max_keywords: int = 4,
        max_videos_per_kw: int = 8,
        sort_by: str = "comments",
        min_comments: int = 0,
        days: int = 0,
        min_relevance: int = 0,
        page: int = 1,
        page_size: int = 12,
        cursor: Optional[Dict[str, Any]] = None,
        seen_aweme_ids: Optional[Sequence[str]] = None,
        industry: Optional[str] = None,
    ) -> Dict[str, Any]:
        """两段式获客第一阶段：按关键词与指定链接动态游标分页发现候选视频、评估关联度并返回已抓取状态。"""
        camp = None
        camp_id_s = str(campaign_id or "").strip()
        if camp_id_s:
            camp = self.get_campaign(camp_id_s, owner_id, is_admin)
            if camp is None:
                return {"ok": False, "not_found": True, "error": "获客任务不存在"}

        eff_account_id = str(account_id or (camp or {}).get("account_id") or "").strip()
        eff_industry = str(industry or (camp or {}).get("industry") or "ride_hailing").strip() or "ride_hailing"
        exclude_keywords = list(
            (camp or {}).get("exclude_keywords")
            or (LEAD_PRESETS.get(eff_industry) or {}).get("exclude_keywords")
            or []
        )
        explicit_ids = (
            await _to_thread(extract_aweme_ids, target_aweme_ids)
            if target_aweme_ids
            else []
        )
        explicit_id_set = set(explicit_ids)

        if keywords is not None:
            all_keywords = _clean_str_list(keywords)
            if not all_keywords and not explicit_ids and camp is not None:
                all_keywords = list(camp.get("keywords") or [])
        elif camp is not None:
            all_keywords = list(camp.get("keywords") or [])
        else:
            all_keywords = []

        # 恢复游标分页状态
        cur_obj = cursor if isinstance(cursor, dict) else {}
        kw_offsets: Dict[str, int] = {}
        raw_offs = cur_obj.get("kw_offsets")
        if isinstance(raw_offs, dict):
            for k, v in raw_offs.items():
                ks = str(k or "").strip()
                if ks:
                    kw_offsets[ks] = max(0, _safe_int(v, 0))
        exhausted_set: set = {
            str(x).strip() for x in (cur_obj.get("exhausted_kws") or ()) if str(x).strip()
        }
        kw_round_index = max(0, _safe_int(cur_obj.get("kw_round_index"), 0))
        seen_list: List[str] = []
        seen_set: set = set()
        for raw_s in (*(cur_obj.get("seen_aweme_ids") or ()), *(seen_aweme_ids or ())):
            s = str(raw_s or "").strip()
            if s and s not in seen_set:
                seen_set.add(s)
                seen_list.append(s)

        cur_page = max(1, _safe_int(page, 1))
        if cursor and cur_page == 1 and _safe_int(cur_obj.get("page"), 0) >= 1:
            cur_page = _safe_int(cur_obj.get("page"), 1) + 1
        eff_page_size = max(4, min(_safe_int(page_size, 12), 40))
        is_paginating = bool(cursor) or cur_page > 1

        errors: List[str] = []
        warnings: List[str] = []
        verify_check = False
        ac = None

        if self._aw_getter is not None:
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

        if ac is None:
            return {
                "ok": False,
                "account_id": eff_account_id,
                "campaign_id": camp_id_s,
                "error": errors[0] if errors else "未绑定可用账号",
                "errors": errors,
            }

        video_map: Dict[str, Dict[str, Any]] = {}
        tried_kws: List[str] = []
        raw_kw_cap = max(1, min(_safe_int(max_keywords, 4), 10))
        kw_cap = min(raw_kw_cap, 3) if is_paginating else raw_kw_cap
        vid_cap = max(1, min(_safe_int(max_videos_per_kw, 8), 30))

        # 轮转选取未耗尽关键词，支持翻页持续加载
        picked_kws: List[str] = []
        n_all = len(all_keywords)
        next_round_index = kw_round_index
        if n_all > 0:
            start_i = kw_round_index % n_all
            checked = 0
            pos = start_i
            while checked < n_all and len(picked_kws) < kw_cap:
                kw_cand = all_keywords[pos]
                pos = (pos + 1) % n_all
                checked += 1
                if kw_cand not in exhausted_set:
                    picked_kws.append(kw_cand)
                    next_round_index = pos

        has_search_page = hasattr(ac, "search_page") and callable(getattr(ac, "search_page"))

        for idx, kw in enumerate(picked_kws):
            if idx > 0:
                await asyncio.sleep(0.25)
            tried_kws.append(kw)
            cur_off = max(0, _safe_int(kw_offsets.get(kw, 0), 0))
            try:
                if has_search_page:
                    sr = await _wait_for(
                        ac.search_page(kw, offset=cur_off, count=vid_cap),
                        timeout=15.0,
                    )
                else:
                    sr = await _wait_for(
                        ac.search_batch(kw, n=12, rounds=1),
                        timeout=15.0,
                    )
            except _AsyncioTimeoutError:
                errors.append("搜索「%s」超时 (15s)" % kw)
                continue
            except Exception as exc:
                errors.append("搜索「%s」失败: %s" % (kw, str(exc)[:160]))
                continue
            nil_info = (sr or {}).get("nil_info")
            sc = (sr or {}).get("status_code")
            items = list((sr or {}).get("items") or [])
            if nil_info == "verify_check":
                verify_check = True
                warnings.append(
                    "关键词「%s」触发平台 verify_check 验证风控，已保留已发现的视频结果" % kw
                )
                break
            if not items and sc not in (0, None):
                warnings.append("关键词「%s」搜索受限 (status_code=%s)" % (kw, sc))
                continue

            if has_search_page:
                next_off = _safe_int((sr or {}).get("next_offset"), 0)
                if next_off <= cur_off:
                    next_off = cur_off + max(len(items), vid_cap)
                kw_offsets[kw] = next_off
                sr_has_more = bool((sr or {}).get("has_more"))
                if (not sr_has_more) or next_off >= 200 or (not items):
                    exhausted_set.add(kw)
            else:
                kw_offsets[kw] = cur_off + max(len(items), vid_cap)
                exhausted_set.add(kw)

            for a in items[:vid_cap]:
                meta = _extract_aweme_meta(a, source_type="video_search")
                if not meta:
                    continue
                aid = meta["aweme_id"]
                if aid in seen_set:
                    continue
                if aid in video_map:
                    existing = video_map[aid]
                    mk = existing.setdefault("matched_keywords", [])
                    if kw not in mk:
                        mk.append(kw)
                    for fkey in ("desc", "author_name", "author_uid", "author_sec_uid", "cover", "author_url"):
                        if not existing.get(fkey) and meta.get(fkey):
                            existing[fkey] = meta[fkey]
                    if not existing.get("create_time") and meta.get("create_time"):
                        existing["create_time"] = meta["create_time"]
                    for skey in ("comment_count", "digg_count", "share_count", "collect_count"):
                        if int(meta.get(skey) or 0) > int(existing.get(skey) or 0):
                            existing[skey] = meta[skey]
                else:
                    meta["matched_keywords"] = [kw]
                    video_map[aid] = meta

        has_detail_fn = hasattr(ac, "aweme_detail") and callable(getattr(ac, "aweme_detail"))
        detail_calls = 0
        for aid in explicit_ids:
            if aid in video_map or aid in seen_set:
                continue
            detail_obj = None
            if has_detail_fn:
                if detail_calls > 0:
                    await asyncio.sleep(0.15)
                detail_calls += 1
                try:
                    cand = await _wait_for(ac.aweme_detail(aid), timeout=15.0)
                    if isinstance(cand, dict) and cand.get("ok") is not False and cand.get("aweme_id"):
                        detail_obj = cand
                except _AsyncioTimeoutError:
                    warnings.append("获取指定视频 %s 详情超时 (15s)，已按基础条目保留" % aid)
                except Exception as exc:
                    warnings.append("获取指定视频 %s 详情失败，已按基础条目保留: %s" % (aid, str(exc)[:120]))
            if detail_obj is not None:
                meta = _extract_aweme_meta(detail_obj, source_type="video_targets")
                if meta is not None:
                    if not meta["desc"]:
                        meta["desc"] = f"指定视频 {aid}"
                    meta["matched_keywords"] = []
                    video_map[aid] = meta
                    continue
            video_map[aid] = {
                "aweme_id": aid,
                "desc": f"指定视频 {aid}",
                "author_name": "",
                "author_uid": "",
                "author_sec_uid": "",
                "cover": "",
                "create_time": None,
                "comment_count": 0,
                "digg_count": 0,
                "share_count": 0,
                "collect_count": 0,
                "matched_keywords": [],
                "video_url": f"https://www.douyin.com/video/{aid}",
                "author_url": "",
                "source_type": "video_targets",
            }

        if not all_keywords and not explicit_ids:
            warnings.append("未提供搜索关键词或指定视频链接")

        # 记录本轮检查过的所有视频 ID，跨页去重
        for aid in video_map.keys():
            if aid not in seen_set:
                seen_set.add(aid)
                seen_list.append(aid)

        # 逐条执行关联度二次确认评分
        for v in video_map.values():
            rel = score_video_relevance(
                v,
                all_keywords,
                exclude_keywords=exclude_keywords,
                industry=eff_industry,
            )
            v["relevance_score"] = rel["relevance_score"]
            v["relevance_tier"] = rel["relevance_tier"]
            v["is_relevant"] = rel["is_relevant"]
            v["relevance_reason"] = rel["relevance_reason"]
            v["relevance_matched_keywords"] = rel["relevance_matched_keywords"]
            v["relevance_excluded_hit"] = rel["relevance_excluded_hit"]

        min_c = max(0, _safe_int(min_comments, 0))
        days_n = max(0, _safe_int(days, 0))
        min_rel = max(0, min(_safe_int(min_relevance, 0), 100))
        cutoff = (time.time() - days_n * 86400.0) if days_n > 0 else 0.0
        filtered_irrelevant = 0

        videos: List[Dict[str, Any]] = []
        for aid, v in video_map.items():
            is_target = (v.get("source_type") == "video_targets") or (aid in explicit_id_set)
            if not is_target:
                if min_c > 0 and int(v.get("comment_count") or 0) < min_c:
                    continue
                ct = v.get("create_time")
                if days_n > 0 and ct and float(ct) < cutoff:
                    continue
                if min_rel > 0 and int(v.get("relevance_score") or 0) < min_rel:
                    filtered_irrelevant += 1
                    continue
            videos.append(v)

        sort_key = str(sort_by or "comments").strip().lower()
        if sort_key == "relevance":
            videos.sort(
                key=lambda x: (
                    -int(x.get("relevance_score") or 0),
                    -int(x.get("comment_count") or 0),
                    -int(x.get("digg_count") or 0),
                )
            )
        elif sort_key == "diggs":
            videos.sort(
                key=lambda x: (
                    -int(x.get("digg_count") or 0),
                    -int(x.get("comment_count") or 0),
                    -float(x.get("create_time") or 0),
                )
            )
        elif sort_key == "newest":
            videos.sort(
                key=lambda x: (
                    -float(x.get("create_time") or 0),
                    -int(x.get("comment_count") or 0),
                )
            )
        else:
            videos.sort(
                key=lambda x: (
                    -int(x.get("comment_count") or 0),
                    -int(x.get("digg_count") or 0),
                    -float(x.get("create_time") or 0),
                )
            )

        if len(videos) > eff_page_size:
            target_vids = [
                v for v in videos
                if (v.get("source_type") == "video_targets") or (v["aweme_id"] in explicit_id_set)
            ]
            search_vids = [
                v for v in videos
                if not ((v.get("source_type") == "video_targets") or (v["aweme_id"] in explicit_id_set))
            ]
            if len(target_vids) >= eff_page_size:
                videos = target_vids
            else:
                keep_search = search_vids[: eff_page_size - len(target_vids)]
                keep_ids = {v["aweme_id"] for v in (*target_vids, *keep_search)}
                videos = [v for v in videos if v["aweme_id"] in keep_ids]

        captured_map = self._video_captured_counts(
            owner_id,
            is_admin,
            eff_account_id,
            camp_id_s,
            [v["aweme_id"] for v in videos],
        )
        for v in videos:
            aid = v["aweme_id"]
            v["captured_count"] = int(captured_map.get(aid, 0))
            v["replied_count"] = self._video_reply_count(eff_account_id, aid)

        high_relevance_count = sum(1 for v in videos if v.get("relevance_tier") == "high")
        exhausted_in_all = [kw for kw in all_keywords if kw in exhausted_set]
        has_more = bool((not verify_check) and any(kw not in exhausted_set for kw in all_keywords))
        next_cursor = {
            "kw_offsets": kw_offsets,
            "exhausted_kws": sorted(exhausted_set),
            "kw_round_index": next_round_index,
            "seen_aweme_ids": seen_list[-1500:],
            "page": cur_page,
        }

        return {
            "ok": True,
            "account_id": eff_account_id,
            "campaign_id": camp_id_s,
            "keywords_tried": tried_kws,
            "count": len(videos),
            "videos": videos,
            "verify_check": verify_check,
            "warnings": warnings,
            "errors": errors,
            "page": cur_page,
            "page_size": eff_page_size,
            "has_more": has_more,
            "next_cursor": next_cursor,
            "total_keywords": len(all_keywords),
            "exhausted_keywords_count": len(exhausted_in_all),
            "high_relevance_count": high_relevance_count,
            "filtered_irrelevant": filtered_irrelevant,
        }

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
        selected_aweme_ids: Optional[Sequence[str]] = None,
        video_meta: Optional[Dict[str, Dict[str, Any]]] = None,
        match_mode: Optional[str] = None,
        ip_filter: Optional[str] = None,
        time_budget_s: float = 75.0,
        only_high_relevance: bool = False,
        min_relevance_score: int = 65,
        comment_cursors: Optional[Dict[str, int]] = None,
        auto_generate_drafts: bool = False,
    ) -> Dict[str, Any]:
        t0 = time.monotonic()
        partial = False
        ip_filtered = 0
        budget_s = max(5.0, min(float(time_budget_s if time_budget_s is not None else 75.0), 110.0))
        eff_rel_cutoff = max(0, min(_safe_int(min_relevance_score, 65), 100))

        camp = self.get_campaign(cid, owner_id, is_admin)
        if camp is None:
            return {"ok": False, "not_found": True, "error": "获客任务不存在"}

        selected_ids = (
            await _to_thread(extract_aweme_ids, selected_aweme_ids)
            if selected_aweme_ids
            else []
        )
        has_selected = bool(selected_ids)

        raw_mm = str(match_mode or "").strip().lower()
        if not raw_mm:
            eff_match_mode = "intent" if has_selected else "keyword"
        elif raw_mm in VALID_MATCH_MODES:
            eff_match_mode = raw_mm
        else:
            raise ValueError("match_mode 仅支持 keyword / intent / all")

        eff_ip_filter = str(ip_filter or "").strip()
        eff_account_id = str(account_id or camp.get("account_id") or "").strip()
        camp_owner = str(camp.get("owner_id") or owner_id or "")
        camp_industry = str(camp.get("industry") or "ride_hailing").strip() or "ride_hailing"
        camp_city = str(camp.get("city") or "").strip()
        keywords = list(camp.get("keywords") or [])
        exclude_keywords = list(camp.get("exclude_keywords") or [])
        source_modes = list(camp.get("source_modes") or ["video_search", "video_targets"])
        min_score = int(camp.get("min_score") or 20)
        explicit_room_id = str(room_id or "").strip() or None
        eff_room_id = explicit_room_id or (str((camp.get("target_rooms") or [""])[0]).strip() or None)

        need_aweme = has_selected or any(m in ("video_search", "video_targets") for m in source_modes)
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

        if ac is None and need_aweme and (has_selected or "live_danmaku" not in source_modes):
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

        if has_selected:
            vmeta_map = video_meta if isinstance(video_meta, dict) else {}
            for aid in selected_ids:
                raw_m = vmeta_map.get(aid) if isinstance(vmeta_map.get(aid), dict) else {}
                v_entry = {
                    "aweme_id": aid,
                    "desc": str(raw_m.get("desc") or raw_m.get("aweme_desc") or "").strip(),
                    "author": str(
                        raw_m.get("author_name") or raw_m.get("author") or raw_m.get("aweme_author") or ""
                    ).strip(),
                    "author_sec_uid": str(
                        raw_m.get("author_sec_uid") or raw_m.get("aweme_author_sec_uid") or ""
                    ).strip(),
                    "cover": str(raw_m.get("cover") or raw_m.get("aweme_cover") or "").strip(),
                    "create_time": _safe_ts(
                        raw_m.get("create_time")
                        if raw_m.get("create_time") is not None
                        else raw_m.get("aweme_create_time")
                    ),
                    "comment_count": max(
                        0,
                        _safe_int(
                            raw_m.get("comment_count")
                            if raw_m.get("comment_count") is not None
                            else raw_m.get("aweme_comment_count"),
                            0,
                        ),
                    ),
                    "digg_count": max(
                        0,
                        _safe_int(
                            raw_m.get("digg_count")
                            if raw_m.get("digg_count") is not None
                            else raw_m.get("aweme_digg_count"),
                            0,
                        ),
                    ),
                    "source_type": str(raw_m.get("source_type") or "video_targets").strip() or "video_targets",
                }
                if raw_m.get("relevance_score") is not None:
                    v_entry["relevance_score"] = max(0, min(_safe_int(raw_m.get("relevance_score"), 0), 100))
                elif v_entry["desc"] or v_entry["author"]:
                    v_entry["relevance_score"] = score_video_relevance(
                        v_entry, keywords, exclude_keywords=exclude_keywords, industry=camp_industry
                    )["relevance_score"]
                else:
                    v_entry["relevance_score"] = 0
                target_videos[aid] = v_entry
            sources_summary["selected_videos"] = {"videos": len(selected_ids)}
        else:
            if "video_targets" in source_modes:
                explicit_ids = await _to_thread(
                    extract_aweme_ids, camp.get("target_aweme_ids") or []
                )
                for aid in explicit_ids:
                    target_videos.setdefault(
                        aid,
                        {
                            "aweme_id": aid,
                            "desc": "",
                            "author": "",
                            "author_sec_uid": "",
                            "cover": "",
                            "create_time": None,
                            "comment_count": 0,
                            "digg_count": 0,
                            "relevance_score": 0,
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
                            if time.monotonic() - t0 >= budget_s:
                                partial = True
                                warnings.append(
                                    "已达单次扫描安全时长上限（%.0fs），已提前结束关键词搜索，继续处理已发现视频"
                                    % budget_s
                                )
                                break
                            await asyncio.sleep(0.25)
                        search_kws += 1
                        rem_t = max(1.0, min(15.0, budget_s - (time.monotonic() - t0)))
                        try:
                            sr = await _wait_for(
                                ac.search_batch(kw, n=12, rounds=1),
                                timeout=rem_t,
                            )
                        except _AsyncioTimeoutError:
                            errors.append("搜索「%s」超时 (%.0fs)" % (kw, rem_t))
                            continue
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
                            meta = _extract_aweme_meta(a, source_type="video_search")
                            if not meta:
                                continue
                            aid = meta["aweme_id"]
                            rel_s = score_video_relevance(
                                {**meta, "matched_keywords": [kw]},
                                keywords,
                                exclude_keywords=exclude_keywords,
                                industry=camp_industry,
                            )["relevance_score"]
                            if aid not in target_videos:
                                search_videos += 1
                                target_videos[aid] = {
                                    "aweme_id": aid,
                                    "desc": meta["desc"],
                                    "author": meta["author_name"],
                                    "author_sec_uid": meta["author_sec_uid"],
                                    "cover": meta["cover"],
                                    "create_time": meta["create_time"],
                                    "comment_count": meta["comment_count"],
                                    "digg_count": meta["digg_count"],
                                    "relevance_score": rel_s,
                                    "source_type": "video_search",
                                }
                            else:
                                cur = target_videos[aid]
                                if not cur.get("desc") and meta["desc"]:
                                    cur["desc"] = meta["desc"]
                                if not cur.get("author") and meta["author_name"]:
                                    cur["author"] = meta["author_name"]
                                if not cur.get("author_sec_uid") and meta["author_sec_uid"]:
                                    cur["author_sec_uid"] = meta["author_sec_uid"]
                                if not cur.get("cover") and meta["cover"]:
                                    cur["cover"] = meta["cover"]
                                if not cur.get("create_time") and meta["create_time"]:
                                    cur["create_time"] = meta["create_time"]
                                if not cur.get("comment_count") and meta["comment_count"]:
                                    cur["comment_count"] = meta["comment_count"]
                                if not cur.get("digg_count") and meta["digg_count"]:
                                    cur["digg_count"] = meta["digg_count"]
                                if rel_s > int(cur.get("relevance_score") or 0):
                                    cur["relevance_score"] = rel_s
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
        high_relevance_inserted = 0
        filtered_low_relevance = 0
        out_comment_cursors: Dict[str, Dict[str, Any]] = {}
        new_lead_ids: List[int] = []
        auto_drafted = 0

        def _process_candidate(
            *,
            source_type: str,
            aweme_id: str,
            aweme_desc: str,
            aweme_author: str,
            aweme_author_sec_uid: str = "",
            aweme_cover: str = "",
            aweme_create_time: Optional[float] = None,
            aweme_comment_count: int = 0,
            aweme_digg_count: int = 0,
            video_relevance_score: int = 0,
            room_id_val: str,
            comment_id: str,
            parent_cid: str,
            root_cid: str,
            peer_uid: str,
            peer_sec_uid: str,
            peer_name: str,
            peer_ip_label: str = "",
            comment_text: str,
            comment_digg_count: int = 0,
            comment_create_time: Optional[float] = None,
        ) -> None:
            nonlocal matched_count, inserted_count, duplicate_count, excluded_count
            nonlocal ip_filtered, high_relevance_inserted, filtered_low_relevance
            if my_uid and peer_uid and peer_uid == my_uid:
                return
            if eff_ip_filter and source_type != "live_danmaku":
                if not _matches_ip_filter(peer_ip_label, eff_ip_filter):
                    ip_filtered += 1
                    return
            matched_kws, score, reason = score_video_comment(
                comment_text, keywords, exclude_keywords, match_mode=eff_match_mode
            )
            if score == 0:
                if "命中排除词" in reason:
                    excluded_count += 1
                return

            ci = classify_comment_intent(
                comment_text,
                matched_kws,
                ip_label=peer_ip_label,
                city=camp_city,
                score=score,
            )
            if video_relevance_score >= 70 and (ci["has_question"] or ci["intent_tags"]):
                score = min(100, score + 5)
                ci = classify_comment_intent(
                    comment_text,
                    matched_kws,
                    ip_label=peer_ip_label,
                    city=camp_city,
                    score=score,
                )

            if only_high_relevance:
                if score < eff_rel_cutoff:
                    filtered_low_relevance += 1
                    return
            elif eff_match_mode != "all" and score < min_score:
                return

            matched_count += 1
            cid_val = comment_id
            if not cid_val:
                cid_val = "syn:" + hashlib.sha256(
                    f"{source_type}|{aweme_id}|{room_id_val}|{peer_uid}|{comment_text}".encode(
                        "utf-8", "ignore"
                    )
                ).hexdigest()[:16]
            new_id = self._insert_lead_capture_id(
                {
                    "campaign_id": cid,
                    "owner_id": camp_owner,
                    "account_id": eff_account_id,
                    "source_type": source_type,
                    "aweme_id": aweme_id,
                    "aweme_desc": aweme_desc,
                    "aweme_author": aweme_author,
                    "aweme_author_sec_uid": aweme_author_sec_uid,
                    "aweme_cover": aweme_cover,
                    "aweme_create_time": aweme_create_time,
                    "aweme_comment_count": aweme_comment_count,
                    "aweme_digg_count": aweme_digg_count,
                    "room_id": room_id_val,
                    "cid": cid_val,
                    "parent_cid": parent_cid,
                    "root_cid": root_cid,
                    "peer_uid": peer_uid,
                    "peer_sec_uid": peer_sec_uid,
                    "peer_name": peer_name,
                    "peer_ip_label": peer_ip_label,
                    "comment_text": comment_text,
                    "comment_digg_count": comment_digg_count,
                    "comment_create_time": comment_create_time,
                    "matched_keywords_json": json.dumps(matched_kws, ensure_ascii=False),
                    "intent_score": score,
                    "intent_reason": reason,
                    "intent_tags_json": json.dumps(ci["intent_tags"], ensure_ascii=False),
                    "recommended_action": ci["recommended_action"],
                    "video_relevance_score": video_relevance_score,
                }
            )
            if new_id is not None:
                inserted_count += 1
                new_lead_ids.append(new_id)
                if score >= eff_rel_cutoff or ci["recommended_action"] == "reply_and_dm":
                    high_relevance_inserted += 1
            else:
                duplicate_count += 1

        if ac is not None and target_videos:
            c_limit = max(1, min(int(comments_per_video or 25), 200))
            in_cursors = comment_cursors if isinstance(comment_cursors, dict) else {}
            try:
                cb_sig = inspect.signature(ac.comments_batch)
                cb_accepts_start_cursor = "start_cursor" in cb_sig.parameters or any(
                    p.kind == inspect.Parameter.VAR_KEYWORD for p in cb_sig.parameters.values()
                )
            except (TypeError, ValueError):
                cb_accepts_start_cursor = False

            for v_idx, (aid, vmeta) in enumerate(target_videos.items()):
                if v_idx > 0:
                    if time.monotonic() - t0 >= budget_s:
                        partial = True
                        warnings.append(
                            "已达单次扫描安全时长上限（%.0fs），已保存前 %d 个视频的线索，剩余视频可分批继续抓取"
                            % (budget_s, scanned_videos)
                        )
                        break
                    await asyncio.sleep(0.15)
                start_cur = max(0, _safe_int(in_cursors.get(aid), 0))
                try:
                    if start_cur > 0 and cb_accepts_start_cursor:
                        cm = await _wait_for(
                            ac.comments_batch(aid, max_items=c_limit, start_cursor=start_cur),
                            timeout=15.0,
                        )
                    else:
                        cm = await _wait_for(
                            ac.comments_batch(aid, max_items=c_limit),
                            timeout=15.0,
                        )
                except TypeError:
                    try:
                        cm = await _wait_for(
                            ac.comments_batch(aid, max_items=c_limit),
                            timeout=15.0,
                        )
                    except _AsyncioTimeoutError:
                        errors.append("拉取视频 %s 评论超时 (15s)" % aid)
                        continue
                    except Exception as exc:
                        errors.append("拉取视频 %s 评论失败: %s" % (aid, str(exc)[:160]))
                        continue
                except _AsyncioTimeoutError:
                    errors.append("拉取视频 %s 评论超时 (15s)" % aid)
                    continue
                except Exception as exc:
                    errors.append("拉取视频 %s 评论失败: %s" % (aid, str(exc)[:160]))
                    continue
                scanned_videos += 1
                out_comment_cursors[aid] = {
                    "next_cursor": max(0, _safe_int((cm or {}).get("next_cursor"), start_cur)),
                    "has_more": bool((cm or {}).get("has_more")),
                }
                aweme_desc = str(vmeta.get("desc") or "")
                aweme_author = str(vmeta.get("author") or "")
                aweme_author_sec_uid = str(vmeta.get("author_sec_uid") or "")
                aweme_cover = str(vmeta.get("cover") or "")
                aweme_create_time = _safe_ts(vmeta.get("create_time"))
                aweme_comment_count = max(0, _safe_int(vmeta.get("comment_count"), 0))
                aweme_digg_count = max(0, _safe_int(vmeta.get("digg_count"), 0))
                vid_rel_score = max(0, min(_safe_int(vmeta.get("relevance_score"), 0), 100))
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
                        aweme_author_sec_uid=aweme_author_sec_uid,
                        aweme_cover=aweme_cover,
                        aweme_create_time=aweme_create_time,
                        aweme_comment_count=aweme_comment_count,
                        aweme_digg_count=aweme_digg_count,
                        video_relevance_score=vid_rel_score,
                        room_id_val="",
                        comment_id=c_cid,
                        parent_cid="" if c_parent in ("", "0") else c_parent,
                        root_cid=c_root,
                        peer_uid=str(u.get("uid") or "").strip(),
                        peer_sec_uid=str(u.get("sec_uid") or "").strip(),
                        peer_name=str(u.get("nickname") or "").strip(),
                        peer_ip_label=str(c.get("ip_label") or "").strip(),
                        comment_text=str(c.get("text") or "").strip(),
                        comment_digg_count=max(0, _safe_int(c.get("digg_count"), 0)),
                        comment_create_time=_safe_ts(c.get("create_time")),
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
                            aweme_author_sec_uid=aweme_author_sec_uid,
                            aweme_cover=aweme_cover,
                            aweme_create_time=aweme_create_time,
                            aweme_comment_count=aweme_comment_count,
                            aweme_digg_count=aweme_digg_count,
                            video_relevance_score=vid_rel_score,
                            room_id_val="",
                            comment_id=r_cid,
                            parent_cid=c_cid,
                            root_cid=c_cid or r_cid,
                            peer_uid=str(ru.get("uid") or "").strip(),
                            peer_sec_uid=str(ru.get("sec_uid") or "").strip(),
                            peer_name=str(ru.get("nickname") or "").strip(),
                            peer_ip_label=str(rep.get("ip_label") or "").strip(),
                            comment_text=str(rep.get("text") or "").strip(),
                            comment_digg_count=max(0, _safe_int(rep.get("digg_count"), 0)),
                            comment_create_time=_safe_ts(rep.get("create_time")),
                        )

        run_live_danmaku = ("live_danmaku" in source_modes) and (
            bool(explicit_room_id) if has_selected else True
        )
        if run_live_danmaku:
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

        if auto_generate_drafts and new_lead_ids:
            try:
                rem_budget = max(8.0, min(25.0, budget_s - (time.monotonic() - t0)))
                dr = await self.generate_drafts(
                    camp_owner,
                    is_admin=True,
                    campaign_id=cid,
                    lead_ids=new_lead_ids[:12],
                    time_budget_s=rem_budget,
                )
                auto_drafted = int((dr or {}).get("generated") or 0)
            except Exception as exc:
                warnings.append("自动生成回复草稿失败: %s" % str(exc)[:140])

        now = time.time()
        last_err = (errors[0] if errors and inserted_count == 0 else "")[:300]
        if self._has_sql_conn():
            with self.store._lock:
                self.store._conn.execute(
                    "UPDATE lead_campaigns SET last_scan_at=?, last_error=?, updated_at=? WHERE id=?",
                    (now, last_err, now, cid),
                )
                self.store._conn.commit()

        elapsed_s = round(max(0.0, time.monotonic() - t0), 2)
        return {
            "ok": True,
            "campaign_id": cid,
            "account_id": eff_account_id,
            "source_modes": source_modes,
            "match_mode": eff_match_mode,
            "scanned_videos": scanned_videos,
            "scanned_comments": scanned_comments,
            "scanned_danmaku": scanned_danmaku,
            "matched": matched_count,
            "inserted": inserted_count,
            "high_relevance_inserted": high_relevance_inserted,
            "filtered_low_relevance": filtered_low_relevance,
            "duplicates": duplicate_count,
            "excluded": excluded_count,
            "ip_filtered": ip_filtered,
            "comment_cursors": out_comment_cursors,
            "auto_drafted": auto_drafted,
            "partial": partial,
            "elapsed_s": elapsed_s,
            "verify_check": verify_check,
            "warnings": warnings,
            "errors": errors,
            "sources": sources_summary,
        }

    # ------------------------------------------------------------ 线索查询与状态
    def _build_leads_where(
        self,
        owner_id: str,
        is_admin: bool,
        campaign_id: Optional[str] = None,
        account_id: Optional[str] = None,
        status: Optional[str] = None,
        q: Optional[str] = None,
        aweme_id: Optional[str] = None,
        min_score: Optional[int] = None,
    ) -> Optional[Tuple[List[str], List[Any]]]:
        where: List[str] = []
        args: List[Any] = []
        if not is_admin:
            oid = str(owner_id or "").strip()
            if not oid:
                return None
            where.append("owner_id=?")
            args.append(oid)
        if campaign_id:
            where.append("campaign_id=?")
            args.append(str(campaign_id))
        if account_id:
            where.append("account_id=?")
            args.append(str(account_id))
        if aweme_id and str(aweme_id).strip():
            where.append("aweme_id=?")
            args.append(str(aweme_id).strip())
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
        if min_score is not None:
            ms = max(0, min(_safe_int(min_score, 0), 100))
            where.append("COALESCE(intent_score, score, 0) >= ?")
            args.append(ms)
        if q and str(q).strip():
            like = f"%{_escape_like(str(q).strip())}%"
            where.append(
                "(comment_text LIKE ? ESCAPE '\\' OR peer_name LIKE ? ESCAPE '\\' "
                "OR aweme_desc LIKE ? ESCAPE '\\' OR aweme_author LIKE ? ESCAPE '\\' "
                "OR peer_ip_label LIKE ? ESCAPE '\\' OR matched_keywords_json LIKE ? ESCAPE '\\')"
            )
            args.extend([like, like, like, like, like, like])
        return where, args

    def list_leads_page(
        self,
        owner_id: str,
        is_admin: bool,
        campaign_id: Optional[str] = None,
        account_id: Optional[str] = None,
        status: Optional[str] = None,
        q: Optional[str] = None,
        limit: int = 100,
        aweme_id: Optional[str] = None,
        offset: int = 0,
        min_score: Optional[int] = None,
        recommended_action: Optional[str] = None,
        intent_tag: Optional[str] = None,
        ip_filter: Optional[str] = None,
    ) -> Tuple[List[Dict[str, Any]], int]:
        built = self._build_leads_where(
            owner_id,
            is_admin,
            campaign_id=campaign_id,
            account_id=account_id,
            status=status,
            q=q,
            aweme_id=aweme_id,
            min_score=min_score,
        )
        if built is None:
            return [], 0
        where, args = built
        lim = max(1, min(_safe_int(limit, 100), 500))
        off = max(0, _safe_int(offset, 0))
        rec_f = str(recommended_action or "").strip()
        tag_f = str(intent_tag or "").strip()
        ip_f = str(ip_filter or "").strip()

        cond = (" WHERE " + " AND ".join(where)) if where else ""
        if not (rec_f or tag_f or ip_f):
            cnt_row = self._raw_query_one(
                f"SELECT COUNT(*) AS n FROM lead_captures{cond}", args
            )
            total = int((cnt_row or {}).get("n") or 0)
            sql = (
                f"SELECT * FROM lead_captures{cond} "
                "ORDER BY intent_score DESC, created_at DESC, id DESC LIMIT ? OFFSET ?"
            )
            rows = self._raw_query(sql, [*args, lim, off])
            items = [x for x in (self._norm_lead(r) for r in rows) if x is not None]
            return items, total

        sql = (
            f"SELECT * FROM lead_captures{cond} "
            "ORDER BY intent_score DESC, created_at DESC, id DESC"
        )
        rows = self._raw_query(sql, args)
        filtered: List[Dict[str, Any]] = []
        for r in rows:
            item = self._norm_lead(r)
            if item is None:
                continue
            if rec_f and item.get("recommended_action") != rec_f:
                continue
            if tag_f and tag_f not in (item.get("intent_tags") or ()):
                continue
            if ip_f and not _matches_ip_filter(str(item.get("peer_ip_label") or ""), ip_f):
                continue
            filtered.append(item)
        total = len(filtered)
        return filtered[off:off + lim], total

    def count_leads(
        self,
        owner_id: str,
        is_admin: bool,
        campaign_id: Optional[str] = None,
        account_id: Optional[str] = None,
        status: Optional[str] = None,
        q: Optional[str] = None,
        aweme_id: Optional[str] = None,
        min_score: Optional[int] = None,
        recommended_action: Optional[str] = None,
        intent_tag: Optional[str] = None,
        ip_filter: Optional[str] = None,
    ) -> int:
        _items, total = self.list_leads_page(
            owner_id,
            is_admin,
            campaign_id=campaign_id,
            account_id=account_id,
            status=status,
            q=q,
            limit=1,
            aweme_id=aweme_id,
            offset=0,
            min_score=min_score,
            recommended_action=recommended_action,
            intent_tag=intent_tag,
            ip_filter=ip_filter,
        )
        return total

    def list_leads(
        self,
        owner_id: str,
        is_admin: bool,
        campaign_id: Optional[str] = None,
        account_id: Optional[str] = None,
        status: Optional[str] = None,
        q: Optional[str] = None,
        limit: int = 100,
        aweme_id: Optional[str] = None,
        offset: int = 0,
        min_score: Optional[int] = None,
        recommended_action: Optional[str] = None,
        intent_tag: Optional[str] = None,
        ip_filter: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        items, _total = self.list_leads_page(
            owner_id,
            is_admin,
            campaign_id=campaign_id,
            account_id=account_id,
            status=status,
            q=q,
            limit=limit,
            aweme_id=aweme_id,
            offset=offset,
            min_score=min_score,
            recommended_action=recommended_action,
            intent_tag=intent_tag,
            ip_filter=ip_filter,
        )
        return items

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
                    "risk": self.risk_assessment(
                        account_id, None, owner_id=owner_id, is_admin=is_admin
                    ),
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
            "risk": self.risk_assessment(
                account_id, camp, owner_id=owner_id, is_admin=is_admin
            ),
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
        time_budget_s: Optional[float] = None,
        topic: Optional[str] = None,
        reply_mode: Optional[str] = None,
        script_templates: Optional[Sequence[str]] = None,
        rewrite: bool = False,
    ) -> Dict[str, Any]:
        t_start = time.monotonic()
        budget_limit = (
            max(2.0, float(time_budget_s))
            if time_budget_s is not None
            else None
        )
        override_topic: Optional[str] = (
            str(topic).strip()[:200] if topic is not None else None
        )
        override_mode: Optional[str] = None
        if reply_mode is not None and str(reply_mode).strip():
            rm_norm = str(reply_mode).strip().lower()
            if rm_norm not in VALID_REPLY_MODES:
                raise ValueError("reply_mode 仅支持 ai_topic / template_batch")
            override_mode = rm_norm
        override_templates: Optional[List[str]] = (
            _clean_script_templates(script_templates)
            if script_templates is not None
            else None
        )

        camp_chk: Optional[Dict[str, Any]] = None
        if campaign_id:
            camp_chk = self.get_campaign(campaign_id, owner_id, is_admin)
            if camp_chk is None:
                raise LookupError("获客任务不存在")

        eff_top_mode = override_mode or str((camp_chk or {}).get("reply_mode") or "ai_topic").strip().lower()
        if eff_top_mode not in VALID_REPLY_MODES:
            eff_top_mode = "ai_topic"
        eff_top_topic = (
            override_topic
            if override_topic is not None
            else str((camp_chk or {}).get("topic") or "").strip()
        )
        if eff_top_mode == "template_batch":
            pre_tpls = (
                override_templates
                if override_templates is not None
                else list((camp_chk or {}).get("script_templates") or [])
            )
            if not pre_tpls:
                return {
                    "ok": False,
                    "error": "请先为该主题配置至少 1 条话术模板",
                    "generated": 0,
                    "skipped": 0,
                    "reply_mode": "template_batch",
                    "topic": eff_top_topic,
                    "items": [],
                    "drafts": {},
                }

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
            ]
            if not rewrite:
                where.append(
                    "(COALESCE(NULLIF(reply_draft,''),draft_reply,'')='' OR reply_status IN ('new','captured','failed'))"
                )
            args: List[Any] = []
            if not is_admin:
                oid = str(owner_id or "").strip()
                if not oid:
                    return {
                        "ok": True,
                        "generated": 0,
                        "skipped": 0,
                        "reply_mode": eff_top_mode,
                        "topic": eff_top_topic,
                        "items": [],
                        "drafts": {},
                    }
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
        if camp_chk is not None and campaign_id:
            camp_cache[str(campaign_id)] = camp_chk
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
        consec_llm_timeouts = 0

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
                    "topic": "",
                    "reply_mode": "ai_topic",
                    "script_templates": [],
                }
            camp = camp_cache[cid_camp]
            industry = str(camp.get("industry") or "ride_hailing")
            preset = LEAD_PRESETS.get(industry) or LEAD_PRESETS["general"]

            eff_topic = (
                override_topic
                if override_topic is not None
                else str(camp.get("topic") or "").strip()
            )
            eff_mode = (
                override_mode
                if override_mode is not None
                else str(camp.get("reply_mode") or "ai_topic").strip().lower()
            )
            if eff_mode not in VALID_REPLY_MODES:
                eff_mode = "ai_topic"
            eff_templates = (
                override_templates
                if override_templates is not None
                else list(camp.get("script_templates") or [])
            )

            draft = ""
            model_used = "template:fallback"

            if eff_mode == "template_batch":
                if not eff_templates:
                    if generated == 0 and not out_items:
                        return {
                            "ok": False,
                            "error": "请先为该主题配置至少 1 条话术模板",
                            "generated": 0,
                            "skipped": skipped,
                            "reply_mode": "template_batch",
                            "topic": eff_topic,
                            "items": [],
                            "drafts": {},
                        }
                    skipped += 1
                    out_items.append({
                        "id": lid,
                        "status": "skipped",
                        "reason": "请先为该主题配置至少 1 条话术模板",
                    })
                    continue

                lead_nick = str(lead.get("peer_name") or lead.get("peer_nickname") or "").strip()
                lead_city = str(camp.get("city") or lead.get("peer_ip_label") or "").strip()
                lead_kws = list(lead.get("matched_keywords") or [])
                lead_kw = str(lead_kws[0] if lead_kws else "").strip()
                lead_title = str(lead.get("aweme_desc") or "").strip()

                n_tpl = len(eff_templates)
                last_reply = used_replies[-1] if used_replies else ""
                first_valid = ""
                for step in range(n_tpl):
                    tpl = eff_templates[(idx + step) % n_tpl]
                    rendered = render_topic_template(
                        tpl,
                        topic=eff_topic,
                        nickname=lead_nick,
                        city=lead_city,
                        keyword=lead_kw,
                        video_title=lead_title,
                        max_chars=120,
                    )
                    if not rendered:
                        continue
                    if not first_valid:
                        first_valid = rendered
                    if n_tpl == 1 or rendered != last_reply:
                        draft = rendered
                        break
                if not draft:
                    draft = first_valid
                if not draft:
                    skipped += 1
                    out_items.append({
                        "id": lid,
                        "status": "skipped",
                        "reason": "话术模板未通过安全合规检查（请勿包含微信号/手机号/外链或收益承诺）",
                    })
                    continue
                model_used = "template:topic_batch"
            else:
                llm_allowed = llm_ready and consec_llm_timeouts < 2
                if llm_allowed and budget_limit is not None:
                    rem_s = budget_limit - (time.monotonic() - t_start)
                    if rem_s <= 1.0:
                        llm_allowed = False
                if llm_allowed:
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
                    topic_note = (
                        f"【指定主题】：{eff_topic}\n"
                        "【主题融合要求】：(1) 紧扣【指定主题】展开并给出有价值的同行建议或经验；"
                        "(2) 必须直接针对评论者的具体留言原文自然回应，结合所在视频内容与城市背景，口吻真诚像真人交流，严禁生硬广告或刷屏感。"
                        if eff_topic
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
                            topic_note,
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
                        call_timeout = 15.0
                        if budget_limit is not None:
                            call_timeout = max(
                                1.5,
                                min(12.0, budget_limit - (time.monotonic() - t_start)),
                            )
                        chat_kw: Dict[str, Any] = {
                            "max_tokens": 220,
                            "temperature": 0.8,
                            "user_key": "lead:%s:%s" % (cid_camp, lid),
                            "options": {"thinking": False, "search": False},
                        }
                        try:
                            sig = inspect.signature(rt.chat)
                            if "total_timeout_s" in sig.parameters or any(
                                p.kind == inspect.Parameter.VAR_KEYWORD
                                for p in sig.parameters.values()
                            ):
                                chat_kw["total_timeout_s"] = call_timeout
                        except (TypeError, ValueError):
                            pass
                        resp = await _wait_for(
                            rt.chat(msgs, **chat_kw),
                            timeout=call_timeout,
                        )
                        consec_llm_timeouts = 0
                        raw_out = str((resp or {}).get("content") or "")
                        clean_out, out_verdict = safety.sanitize_reply(raw_out, max_chars=80, strip_wave=True)
                        if out_verdict.ok and clean_out and clean_out not in used_replies:
                            draft = clean_out
                            model_used = str((resp or {}).get("model_name") or "llm")
                    except (_AsyncioTimeoutError, TimeoutError):
                        consec_llm_timeouts += 1
                        draft = ""
                    except Exception as exc:
                        if getattr(exc, "kind", None) == "timeout":
                            consec_llm_timeouts += 1
                        draft = ""

                if not draft:
                    draft = _fallback_lead_reply(
                        lead, camp, variant_index=idx, recent_replies=used_replies, topic=eff_topic
                    )
                    model_used = "template:fallback"

                draft, out_verdict = safety.sanitize_reply(draft, max_chars=120)
                if not out_verdict.ok or not draft:
                    draft = _fallback_lead_reply(
                        lead, camp, variant_index=idx + 1, recent_replies=used_replies, topic=eff_topic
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
                    "ai_reply_draft": draft,
                    "reply_text": draft,
                    "draft_model": model_used,
                    "reply_mode": eff_mode,
                    "topic": eff_topic,
                }
            )

        return {
            "ok": True,
            "generated": generated,
            "skipped": skipped,
            "reply_mode": eff_top_mode,
            "topic": eff_top_topic,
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
        cnt = int((row or {}).get("n") or 0)
        try:
            ev = self._raw_query_one(
                "SELECT COUNT(*) AS n FROM event_log "
                "WHERE topic='leads.video_batch_comment' AND account_id=? AND room_id=?",
                (str(account_id), str(aweme_id)),
            )
            cnt += int((ev or {}).get("n") or 0)
        except Exception:
            pass
        return cnt

    def _record_video_batch_audit(
        self,
        *,
        account_id: str,
        owner_id: str,
        campaign_id: str,
        aweme_id: str,
        reply_cid: str,
        topic: str,
        mode: str,
        ok: bool,
        error: str = "",
    ) -> None:
        if not self._has_sql_conn():
            return
        payload = json.dumps(
            {
                "owner_id": owner_id,
                "campaign_id": campaign_id,
                "aweme_id": aweme_id,
                "reply_cid": reply_cid,
                "topic": topic[:120],
                "mode": mode,
                "ok": bool(ok),
                "error": error[:200],
            },
            ensure_ascii=False,
        )
        try:
            with self.store._lock:
                self.store._conn.execute(
                    "INSERT INTO event_log(ts,topic,room_id,payload,source,account_id) "
                    "VALUES(?,?,?,?,?,?)",
                    (
                        time.time(),
                        "leads.video_batch_comment" if ok else "leads.video_batch_comment_failed",
                        str(aweme_id or ""),
                        payload,
                        "leads",
                        str(account_id or ""),
                    ),
                )
                self.store._conn.commit()
        except sqlite3.OperationalError:
            pass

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
        comment_ai_dry_run = bool(self._setting("comment_ai.dry_run", False))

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
        if will_real_post and comment_ai_dry_run:
            return {
                "ok": False,
                "blocked": True,
                "blocked_reason": "comment_real_send_disabled",
                "error": "评论真实发送总开关当前为关闭状态（comment_ai.dry_run=true），已拦截真实发评",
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

            if ld.get("reply_status") in ("replied", "sending") or (
                ld.get("replied_at") and float(ld["replied_at"]) > 0
            ):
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
                    owner_id=owner_id,
                    is_admin=is_admin,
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
            orig_status = str(ld.get("reply_status") or "draft")
            if self._has_sql_conn():
                claim_ts = time.time()
                with self.store._lock:
                    cur = self.store._conn.execute(
                        "UPDATE lead_captures SET reply_status='sending', updated_at=? "
                        "WHERE id=? AND reply_status NOT IN ('replied','sending') "
                        "AND (replied_at IS NULL OR replied_at <= 0)",
                        (claim_ts, lid),
                    )
                    self.store._conn.commit()
                    claimed = bool(cur.rowcount and cur.rowcount > 0)
            else:
                claimed = True
            if not claimed:
                skipped += 1
                results.append({
                    "id": lid,
                    "lead_id": lid,
                    "ok": False,
                    "status": "skipped",
                    "reason": "already_replied_or_sending",
                })
                continue

            published_ok = False
            try:
                if real_attempts > 0 and pace_sleep:
                    min_s = max(0.0, float(camp.get("min_interval_s") if camp.get("min_interval_s") is not None else 25.0))
                    max_s = max(min_s, float(camp.get("max_interval_s") if camp.get("max_interval_s") is not None else 55.0))
                    delay = min(120.0, random.uniform(min_s, max_s))
                    if delay > 0:
                        await asyncio.sleep(delay)

                real_attempts += 1
                try:
                    res = await _wait_for(
                        ac.comment_publish(
                            aweme_id,
                            draft,
                            reply_id=root_cid,
                            reply_to_reply_id=reply_to,
                        ),
                        timeout=40.0,
                    )
                except _AsyncioTimeoutError:
                    res = {"ok": False, "status_msg": "发布评论超时 (40s)"}
                except Exception as exc:
                    res = {"ok": False, "status_msg": "%s: %s" % (type(exc).__name__, exc)}

                now = time.time()
                if res and res.get("ok"):
                    published_ok = True
                    reply_cid = str(res.get("cid") or "")
                    if self._has_sql_conn():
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
                    if self._has_sql_conn():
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
            except BaseException:
                if not published_ok and self._has_sql_conn():
                    try:
                        with self.store._lock:
                            self.store._conn.execute(
                                "UPDATE lead_captures SET reply_status=?, updated_at=? "
                                "WHERE id=? AND reply_status='sending'",
                                (orig_status, time.time(), lid),
                            )
                            self.store._conn.commit()
                    except Exception:
                        pass
                raise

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

    publish_replies = publish_leads

    # ------------------------------------------------------------ 批量给他人视频发主题评论
    async def batch_comment_videos(
        self,
        owner_id: str,
        is_admin: bool,
        account_id: Optional[str] = None,
        videos: Sequence[Dict[str, Any]] = (),
        topic: str = "",
        reply_mode: str = "ai_topic",
        script_templates: Optional[Sequence[str]] = None,
        campaign_id: Optional[str] = None,
        dry_run: bool = True,
        confirm: bool = False,
        pace_sleep: bool = True,
        custom_texts: Optional[Dict[str, str]] = None,
    ) -> Dict[str, Any]:
        """针对选中的他人视频作品，按指定主题（AI 生成或话术库轮播）演练或批量发表一级公开评论。"""
        norm_videos: List[Dict[str, Any]] = []
        seen_aids: set = set()
        for raw_v in (videos or ()):
            if not isinstance(raw_v, dict):
                continue
            raw_aid = str(raw_v.get("aweme_id") or "").strip()
            if not raw_aid:
                continue
            if not _AWEME_STANDALONE_RE.match(raw_aid):
                extracted = extract_aweme_ids([raw_aid])
                raw_aid = extracted[0] if extracted else raw_aid
            if not raw_aid or raw_aid in seen_aids:
                continue
            seen_aids.add(raw_aid)
            raw_author = raw_v.get("author")
            if isinstance(raw_author, dict):
                author_name = str(raw_v.get("author_name") or raw_author.get("nickname") or "").strip()
            else:
                author_name = str(raw_v.get("author_name") or raw_author or "").strip()
            norm_videos.append(
                {
                    "aweme_id": raw_aid,
                    "title": str(raw_v.get("desc") or raw_v.get("title") or "").strip()[:300],
                    "author_name": author_name[:80],
                    "matched_keywords": _clean_str_list(raw_v.get("matched_keywords")),
                }
            )
            if len(norm_videos) >= 50:
                break

        if not norm_videos:
            raise ValueError("请至少选择一个目标视频")

        camp: Optional[Dict[str, Any]] = None
        camp_id_s = str(campaign_id or "").strip()
        if camp_id_s:
            camp = self.get_campaign(camp_id_s, owner_id, is_admin)
            if camp is None:
                raise LookupError("获客任务不存在")

        eff_acct = str(account_id or (camp or {}).get("account_id") or "").strip()
        eff_topic = str(topic or "").strip()[:200] or str((camp or {}).get("topic") or "").strip()[:200]
        raw_mode = str(reply_mode or (camp or {}).get("reply_mode") or "ai_topic").strip().lower()
        if raw_mode not in VALID_REPLY_MODES:
            raise ValueError("reply_mode 仅支持 ai_topic / template_batch")
        eff_mode = raw_mode
        eff_templates = (
            _clean_script_templates(script_templates)
            if script_templates is not None
            else list((camp or {}).get("script_templates") or [])
        )
        eff_custom: Dict[str, str] = {}
        if isinstance(custom_texts, dict):
            for k, v in custom_texts.items():
                ks = str(k or "").strip()
                vs = str(v or "").strip()
                if ks and vs:
                    eff_custom[ks] = vs

        all_have_custom = all(v["aweme_id"] in eff_custom for v in norm_videos)
        if not eff_topic and not eff_templates and not eff_custom:
            raise ValueError("评论其他人的视频作品时，请先填写评论主题或配置对应的话术模板")
        if eff_mode == "template_batch" and not eff_templates and not all_have_custom:
            raise ValueError("请先为该主题配置至少 1 条话术模板")
        if eff_mode == "ai_topic" and not eff_topic and not all_have_custom:
            raise ValueError("使用主题 AI 自动评论他人视频时，请先填写评论主题")

        if eff_topic:
            topic_verdict = safety.classify_input(eff_topic)
            if not topic_verdict.ok:
                raise ValueError("评论主题未通过安全边界检查: %s" % topic_verdict.category_name)

        eff_dry = bool(dry_run)
        if not eff_dry:
            if not bool(confirm):
                return {
                    "ok": False,
                    "blocked": True,
                    "blocked_reason": "confirm_required",
                    "error": "批量真实发表视频评论需要显式确认 confirm=true（默认仅允许演练预览）",
                    "dry_run": False,
                    "topic": eff_topic,
                    "reply_mode": eff_mode,
                    "sent": 0,
                    "published": 0,
                    "dry_run_count": 0,
                    "skipped": 0,
                    "failed": 0,
                    "items": [],
                    "results": [],
                }
            allow_write = bool(self._setting("security.allow_write", False))
            if not allow_write:
                return {
                    "ok": False,
                    "blocked": True,
                    "blocked_reason": "allow_write_disabled",
                    "error": "批量发表评论已被安全总闸 (security.allow_write=false) 拦截",
                    "dry_run": False,
                    "topic": eff_topic,
                    "reply_mode": eff_mode,
                    "sent": 0,
                    "published": 0,
                    "dry_run_count": 0,
                    "skipped": 0,
                    "failed": 0,
                    "items": [],
                    "results": [],
                }
            comment_ai_dry_run = bool(self._setting("comment_ai.dry_run", False))
            if comment_ai_dry_run:
                return {
                    "ok": False,
                    "blocked": True,
                    "blocked_reason": "comment_real_send_disabled",
                    "error": "评论真实发送总开关当前为关闭状态（comment_ai.dry_run=true），已拦截真实发评",
                    "dry_run": False,
                    "topic": eff_topic,
                    "reply_mode": eff_mode,
                    "sent": 0,
                    "published": 0,
                    "dry_run_count": 0,
                    "skipped": 0,
                    "failed": 0,
                    "items": [],
                    "results": [],
                }

        eff_city = str((camp or {}).get("city") or "").strip()
        eff_industry = str((camp or {}).get("industry") or "ride_hailing").strip()
        preset = LEAD_PRESETS.get(eff_industry) or LEAD_PRESETS["general"]
        camp_prompt = str((camp or {}).get("reply_prompt") or "").strip()
        hook_note = str((camp or {}).get("profile_hook") or "").strip()[:240]

        rt = self._get_router()
        llm_ready = self._router_ready(rt)
        consec_llm_timeouts = 0
        used_comments: List[str] = []

        prepared: List[Dict[str, Any]] = []
        angles = (
            "以同路人共鸣+实用小经验口吻评论",
            "以肯定视频亮点+自然延伸指定主题口吻评论",
            "以避坑提醒+温和互动口吻评论",
            "以真实体验分享+交流讨论口吻评论",
            "以简洁接地气提问互动口吻评论",
        )

        for idx, v in enumerate(norm_videos):
            aid = v["aweme_id"]
            title = v["title"]
            author_name = v["author_name"]
            first_kw = str((v["matched_keywords"] or [""])[0] or "").strip()

            comment_text = ""
            item_mode = eff_mode
            model_used = "template:fallback"
            prep_error = ""

            if aid in eff_custom:
                item_mode = "custom"
                model_used = "custom:edit"
                clean_c, verdict_c = safety.sanitize_reply(eff_custom[aid], max_chars=120)
                if verdict_c.ok and clean_c:
                    comment_text = clean_c
                else:
                    prep_error = "自定义评论未通过安全合规检查: %s" % (verdict_c.reason or "内容不合规")
            elif eff_mode == "template_batch":
                item_mode = "template_batch"
                model_used = "template:topic_batch"
                n_tpl = len(eff_templates)
                last_c = used_comments[-1] if used_comments else ""
                first_valid = ""
                for step in range(n_tpl):
                    tpl = eff_templates[(idx + step) % n_tpl]
                    rendered = render_topic_template(
                        tpl,
                        topic=eff_topic,
                        nickname=author_name,
                        city=eff_city,
                        keyword=first_kw,
                        video_title=title,
                        max_chars=120,
                    )
                    if not rendered:
                        continue
                    if not first_valid:
                        first_valid = rendered
                    if n_tpl == 1 or rendered != last_c:
                        comment_text = rendered
                        break
                if not comment_text:
                    comment_text = first_valid
                if not comment_text:
                    prep_error = "话术模板未通过安全合规检查（请勿包含微信号/手机号/外链或收益承诺）"
            else:
                item_mode = "ai_topic"
                if llm_ready and consec_llm_timeouts < 2:
                    # 自动识别目标视频真实内容（标题+标签+视觉画面+热评语境，带 30 分钟缓存与超时降级）
                    rich_video_desc = title or f"关于{eff_topic}的短视频"
                    if self._aw_getter is not None and aid:
                        try:
                            from .video_recognizer import recognize_video
                            _rec_ac = await self._aw_getter(eff_acct) if eff_acct else None
                            _rec = await recognize_video(
                                aid,
                                ac=_rec_ac,
                                store=self.store,
                                reg=getattr(rt, "reg", None),
                                uid=owner_id or "admin",
                                is_admin=(owner_id == "admin"),
                                with_vision=True,
                                with_comments=True,
                                vision_timeout_s=15.0,
                            )
                            if _rec.get("ok") and _rec.get("recognized_summary"):
                                rich_video_desc = str(_rec["recognized_summary"])
                                if not author_name and _rec.get("author"):
                                    author_name = str(_rec["author"])
                        except Exception:
                            pass
                    persona_txt = (
                        f"你是平时关注「{eff_topic}」的真实抖音普通观众（{preset['name']}相关经验），"
                        "刷到别人发的这条视频后随手写一条简短接地气的评论。"
                    )
                    avoid_note = (
                        ("；不要与以下刚生成评论句式雷同：" + " / ".join(used_comments[-3:]))
                        if used_comments
                        else ""
                    )
                    extra_parts = [
                        f"目标城市参考：{eff_city}" if eff_city else "",
                        f"自然人设背景：{hook_note}" if hook_note else "",
                        f"补充口吻要求：{camp_prompt}" if camp_prompt else "",
                        f"本条防重复角度：{angles[idx % len(angles)]}{avoid_note}",
                    ]
                    msgs = safety.build_other_video_comment_messages(
                        video_desc=rich_video_desc,
                        topic_prompt=eff_topic,
                        video_author=author_name,
                        persona=persona_txt,
                        extra="\n".join(x for x in extra_parts if x),
                    )
                    try:
                        chat_kw: Dict[str, Any] = {
                            "max_tokens": 120,
                            "temperature": 0.88,
                            "user_key": "lead:vidcomment:%s:%s" % (eff_acct or owner_id, aid),
                            "options": {"thinking": False, "search": False},
                        }
                        try:
                            sig = inspect.signature(rt.chat)
                            if "total_timeout_s" in sig.parameters or any(
                                p.kind == inspect.Parameter.VAR_KEYWORD
                                for p in sig.parameters.values()
                            ):
                                chat_kw["total_timeout_s"] = 20.0
                        except (TypeError, ValueError):
                            pass
                        resp = await _wait_for(rt.chat(msgs, **chat_kw), timeout=20.0)
                        consec_llm_timeouts = 0
                        raw_out = str((resp or {}).get("content") or "")
                        clean_out, out_verdict = safety.sanitize_reply(raw_out, max_chars=80, strip_wave=True)
                        if out_verdict.ok and clean_out and clean_out not in used_comments:
                            comment_text = clean_out
                            model_used = str((resp or {}).get("model_name") or "llm")
                    except (_AsyncioTimeoutError, TimeoutError):
                        consec_llm_timeouts += 1
                        comment_text = ""
                    except Exception as exc:
                        if getattr(exc, "kind", None) == "timeout":
                            consec_llm_timeouts += 1
                        comment_text = ""

                if not comment_text:
                    comment_text = _fallback_video_topic_comment(
                        title=title,
                        author_name=author_name,
                        topic=eff_topic,
                        city=eff_city,
                        variant_index=idx,
                        recent_comments=used_comments,
                    )
                    model_used = "template:fallback"

                comment_text, final_v = safety.sanitize_reply(comment_text, max_chars=120, strip_wave=True)
                if not final_v.ok or not comment_text:
                    comment_text = _fallback_video_topic_comment(
                        title=title,
                        author_name=author_name,
                        topic=eff_topic,
                        city=eff_city,
                        variant_index=idx + 1,
                        recent_comments=used_comments,
                    )
                    model_used = "template:fallback"

            if comment_text:
                used_comments.append(comment_text)
            prepared.append(
                {
                    "aweme_id": aid,
                    "title": title or f"抖音视频 {aid}",
                    "author_name": author_name,
                    "comment_text": comment_text,
                    "mode": item_mode,
                    "model": model_used,
                    "prep_error": prep_error,
                }
            )

        if eff_dry:
            dry_items: List[Dict[str, Any]] = []
            dry_ok = 0
            dry_failed = 0
            for p in prepared:
                if p["prep_error"] or not p["comment_text"]:
                    dry_failed += 1
                    dry_items.append(
                        {
                            "aweme_id": p["aweme_id"],
                            "title": p["title"],
                            "author_name": p["author_name"],
                            "comment_text": p["comment_text"],
                            "mode": p["mode"],
                            "model": p["model"],
                            "ok": False,
                            "dry_run": True,
                            "status": "failed",
                            "error": p["prep_error"] or "评论内容为空",
                        }
                    )
                else:
                    dry_ok += 1
                    dry_items.append(
                        {
                            "aweme_id": p["aweme_id"],
                            "title": p["title"],
                            "author_name": p["author_name"],
                            "comment_text": p["comment_text"],
                            "mode": p["mode"],
                            "model": p["model"],
                            "ok": True,
                            "dry_run": True,
                            "status": "dry_run",
                        }
                    )
            return {
                "ok": True,
                "blocked": False,
                "blocked_reason": None,
                "dry_run": True,
                "topic": eff_topic,
                "reply_mode": eff_mode,
                "sent": 0,
                "published": 0,
                "dry_run_count": dry_ok,
                "skipped": 0,
                "failed": dry_failed,
                "items": dry_items,
                "results": dry_items,
            }

        # Real send path
        if self._aw_getter is None:
            raise RuntimeError("账号客户端获取器未配置")
        ac = await self._aw_getter(eff_acct or None)
        if not eff_acct and ac is not None:
            eff_acct = str(getattr(getattr(ac, "acct", None), "account_id", "") or "").strip()

        max_hr = max(1, int((camp or {}).get("max_per_hour") or 8))
        max_day = max(1, int((camp or {}).get("max_per_day") or 30))
        max_vid = max(1, int((camp or {}).get("max_per_video") or 2))
        min_s = max(
            0.0,
            float((camp or {}).get("min_interval_s") if (camp or {}).get("min_interval_s") is not None else 25.0),
        )
        max_s = max(
            min_s,
            float((camp or {}).get("max_interval_s") if (camp or {}).get("max_interval_s") is not None else 55.0),
        )

        hr_used, day_used = self._usage_counts(
            account_id=eff_acct or None,
            campaign_id=None if eff_acct else (camp_id_s or None),
            owner_id=owner_id,
            is_admin=is_admin,
        )
        video_usage_cache: Dict[str, int] = {}

        sent = 0
        failed = 0
        skipped = 0
        real_attempts = 0
        out_items: List[Dict[str, Any]] = []

        for p in prepared:
            aid = p["aweme_id"]
            text = p["comment_text"]
            if p["prep_error"] or not text:
                failed += 1
                out_items.append(
                    {
                        "aweme_id": aid,
                        "title": p["title"],
                        "author_name": p["author_name"],
                        "comment_text": text,
                        "mode": p["mode"],
                        "model": p["model"],
                        "ok": False,
                        "dry_run": False,
                        "status": "failed",
                        "error": p["prep_error"] or "评论内容为空",
                    }
                )
                continue

            verdict = safety.classify_output(text, max_chars=120)
            if not verdict.ok:
                skipped += 1
                out_items.append(
                    {
                        "aweme_id": aid,
                        "title": p["title"],
                        "author_name": p["author_name"],
                        "comment_text": text,
                        "mode": p["mode"],
                        "model": p["model"],
                        "ok": False,
                        "dry_run": False,
                        "status": "skipped",
                        "reason": "unsafe_comment: %s" % verdict.reason,
                    }
                )
                continue

            if hr_used >= max_hr:
                skipped += 1
                out_items.append(
                    {
                        "aweme_id": aid,
                        "title": p["title"],
                        "author_name": p["author_name"],
                        "comment_text": text,
                        "mode": p["mode"],
                        "model": p["model"],
                        "ok": False,
                        "dry_run": False,
                        "status": "skipped",
                        "reason": "hourly_cap_reached",
                    }
                )
                continue
            if day_used >= max_day:
                skipped += 1
                out_items.append(
                    {
                        "aweme_id": aid,
                        "title": p["title"],
                        "author_name": p["author_name"],
                        "comment_text": text,
                        "mode": p["mode"],
                        "model": p["model"],
                        "ok": False,
                        "dry_run": False,
                        "status": "skipped",
                        "reason": "daily_cap_reached",
                    }
                )
                continue

            if aid not in video_usage_cache:
                video_usage_cache[aid] = self._video_reply_count(eff_acct, aid)
            if video_usage_cache[aid] >= max_vid:
                skipped += 1
                out_items.append(
                    {
                        "aweme_id": aid,
                        "title": p["title"],
                        "author_name": p["author_name"],
                        "comment_text": text,
                        "mode": p["mode"],
                        "model": p["model"],
                        "ok": False,
                        "dry_run": False,
                        "status": "skipped",
                        "reason": "video_cap_reached",
                    }
                )
                continue

            if real_attempts > 0 and pace_sleep:
                delay = min(120.0, random.uniform(min_s, max_s))
                if delay > 0:
                    await asyncio.sleep(delay)

            real_attempts += 1
            try:
                pub_res = await _wait_for(
                    ac.comment_publish(aid, text, reply_id="0", reply_to_reply_id="0"),
                    timeout=40.0,
                )
            except _AsyncioTimeoutError:
                pub_res = {"ok": False, "status_msg": "发表评论超时 (40s)"}
            except Exception as exc:
                pub_res = {"ok": False, "status_msg": "%s: %s" % (type(exc).__name__, exc)}

            if pub_res and pub_res.get("ok"):
                reply_cid = str(pub_res.get("cid") or "")
                sent += 1
                hr_used += 1
                day_used += 1
                video_usage_cache[aid] = video_usage_cache[aid] + 1
                self._record_video_batch_audit(
                    account_id=eff_acct,
                    owner_id=owner_id,
                    campaign_id=camp_id_s,
                    aweme_id=aid,
                    reply_cid=reply_cid,
                    topic=eff_topic,
                    mode=p["mode"],
                    ok=True,
                )
                out_items.append(
                    {
                        "aweme_id": aid,
                        "title": p["title"],
                        "author_name": p["author_name"],
                        "comment_text": text,
                        "mode": p["mode"],
                        "model": p["model"],
                        "ok": True,
                        "dry_run": False,
                        "status": "sent",
                        "reply_cid": reply_cid,
                    }
                )
            else:
                err_msg = str(
                    (pub_res or {}).get("status_msg")
                    or ("status_code=%s" % (pub_res or {}).get("status_code"))
                    or "发表评论失败"
                )[:300]
                failed += 1
                self._record_video_batch_audit(
                    account_id=eff_acct,
                    owner_id=owner_id,
                    campaign_id=camp_id_s,
                    aweme_id=aid,
                    reply_cid="",
                    topic=eff_topic,
                    mode=p["mode"],
                    ok=False,
                    error=err_msg,
                )
                out_items.append(
                    {
                        "aweme_id": aid,
                        "title": p["title"],
                        "author_name": p["author_name"],
                        "comment_text": text,
                        "mode": p["mode"],
                        "model": p["model"],
                        "ok": False,
                        "dry_run": False,
                        "status": "failed",
                        "error": err_msg,
                        "status_code": (pub_res or {}).get("status_code"),
                    }
                )
                # 账号登录态失效或触发验证码时立即熔断中止剩余视频，防止连续撞风控
                if any(k in err_msg for k in ("登录态已失效", "用户未登录", "安全验证", "滑块", "验证码")):
                    break

        return {
            "ok": True,
            "blocked": False,
            "blocked_reason": None,
            "dry_run": False,
            "topic": eff_topic,
            "reply_mode": eff_mode,
            "sent": sent,
            "published": sent,
            "dry_run_count": 0,
            "skipped": skipped,
            "failed": failed,
            "items": out_items,
            "results": out_items,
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
                    obj, meta = await _wait_for(
                        rt.chat_json(
                            [
                                {"role": "system", "content": sys_prompt},
                                {"role": "user", "content": user_prompt},
                            ],
                            max_tokens=500,
                            temperature=0.7,
                            user_key="lead:hook:%s:%s" % (ind, account_id or "default"),
                            options={"thinking": False, "search": False},
                        ),
                        timeout=15.0,
                    )
                else:
                    res = await _wait_for(
                        rt.chat(
                            [
                                {"role": "system", "content": sys_prompt},
                                {"role": "user", "content": user_prompt},
                            ],
                            max_tokens=500,
                            temperature=0.7,
                            user_key="lead:hook:%s:%s" % (ind, account_id or "default"),
                            options={"thinking": False, "search": False},
                        ),
                        timeout=15.0,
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
