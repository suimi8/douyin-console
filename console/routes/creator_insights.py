# -*- coding: utf-8 -*-
"""抖音博主分析 API：支持抖音链接 / 裸 sec_uid / 数字 UID / 抖音号。

数字 UID、抖音号（unique_id / short_id）**优先走本地反查**：在历史采集
缓存（``user_profiles`` / ``library_items`` / ``im_conversations``）里按
uid / unique_id / short_id 精确匹配，命中即返回对应 sec_uid，无需外网
请求；本地未命中且协议层没有可靠的用户搜索端点时，返回明确报错。

作品 ID（aweme_id）永远不会被当成用户：任何候选都必须 uid /
unique_id / short_id / display_id 与输入**完全一致**才接受。

历史快照持久化（2026-12-11）
---------------------------
* 快照只落**精简后的公开字段**（profile 摘要 + posts 摘要 + 派生指标）；
  Cookie / Authorization / 原始上游响应 / 密钥 一律不落库
  （字段白名单 + 敏感键黑名单双保险）；
* 快照按 ``owner_id`` 严格隔离：列表 / 详情 / 删除都只认本人数据；
* 全部端点走 ``_require_feature`` + 租户身份校验，fail-closed：
  无有效租户身份一律 401，绝不回退 admin。
"""
from __future__ import annotations

import datetime
import json
import re
import time
from typing import Any, Callable, Dict, List, Optional

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from ..creator_metrics import normalize_post, normalize_profile, post_date
from ..stat_meta import decide

router = APIRouter(prefix="/api/creator/insights", tags=["creator-insights"])


def _notify(owner_id, level, category, title, message, payload=None, dedup_key=""):
    try:
        from console import notify_hub
        fn = getattr(notify_hub, "safe_emit", None)
        if fn:
            fn(owner_id or "", level, category, title, message, payload=payload, dedup_key=dedup_key)
        else:
            notify_hub.emit_notification(owner_id or "", level, category, title, message, payload=payload, dispatch_webhooks=False)
    except Exception:
        pass

_DOUYIN_HOSTS = frozenset({"douyin.com", "www.douyin.com", "m.douyin.com", "v.douyin.com"})
_SEC_UID_PREFIX = "MS4wLjAB"
_IDENTIFIER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._\-]{0,63}$")

MSG_TARGET_INVALID = "target 无效"
MSG_ONLY_DOUYIN = "仅支持抖音主页或作品链接"
MSG_ONLY_SEC_UID = "仅支持 sec_uid 或已解析的抖音链接"
MSG_NO_HISTORY = ("暂不支持仅凭数字 UID/抖音号解析（本地无历史记录），"
                  "请粘贴抖音主页或作品链接")
MSG_IS_AWEME = ("该数字是作品 ID，不是用户 UID；"
                "请粘贴该作品的作者主页链接，或用抖音号 / sec_uid 重试")

# 协议层是否存在**可靠的用户搜索端点**。
# 现状：protocol/douyin_client_v5.py 的 ENDPOINTS 里与搜索相关的只有
#   "search"     -> /aweme/v1/web/general/search/single/（search_channel=aweme_general）
#   "search_sug" -> /aweme/v1/web/search/sug/
# console/aweme_async.py 的 search_page()/search_batch() 也只解析 aweme_info
# （作品），没有任何 user_info 通道；target_resolve.py 是纯本地零网络模块。
# => 没有可靠的用户搜索端点，因此不发起外网用户搜索，直接给明确报错。
_USER_SEARCH_ENDPOINT_AVAILABLE = False


class CreatorTarget(BaseModel):
    target: str = Field(min_length=1, max_length=2048)
    account_id: Optional[str] = Field(default=None, max_length=128)


class CreatorSnapshot(CreatorTarget):
    max_items: int = Field(default=50, ge=1, le=200)
    page_size: int = Field(default=24, ge=1, le=50)
    persist: bool = False
    # 发布时间区间（年月, YYYY-MM）：可只填一端；作品按 create_time 过滤。
    time_from: Optional[str] = Field(default=None, max_length=7)
    time_to: Optional[str] = Field(default=None, max_length=7)


class CreatorAnalyze(CreatorSnapshot):
    prompt: Optional[str] = Field(default=None, max_length=4000)
    persist: bool = True


class CreatorSnapshotPersist(BaseModel):
    """显式保存一条快照（调用方已持有快照数据时使用）。"""

    sec_uid: str = Field(min_length=1, max_length=256)
    nickname: Optional[str] = Field(default=None, max_length=120)
    account_id: Optional[str] = Field(default=None, max_length=128)
    max_items: int = Field(default=50, ge=1, le=200)
    profile: Dict[str, Any] = Field(default_factory=dict)
    posts: List[Dict[str, Any]] = Field(default_factory=list)
    generated_at: Optional[float] = None


def _api():
    from .. import api
    return api


def _require(request: Request, feature: str, **kwargs: Any) -> None:
    # Keep authentication, tenant scope, and feature checks identical to legacy APIs.
    _api()._require_feature(feature, request=request, **kwargs)


def _account_id(request: Request, body_id: Optional[str]) -> Optional[str]:
    """共用前端注入的 query 账号；禁止 body 或重复参数暗中覆盖。"""
    params = getattr(request, 'query_params', {})
    query_ids = params.getlist('account_id') if hasattr(params, 'getlist') else [params.get('account_id')]
    ids = {str(value).strip() for value in [body_id, *query_ids] if value and str(value).strip()}
    if len(ids) > 1 or any(len(value) > 128 for value in ids):
        raise HTTPException(status_code=422, detail='account_id 冲突或长度无效')
    return next(iter(ids), None)


def _check_source_account(account_id: Optional[str], source_id: Optional[str]) -> None:
    # Older snapshots may not record a source. Never substitute a different known account.
    if account_id and source_id and account_id != source_id:
        raise HTTPException(422, 'account_id 与采集来源账号不一致')


def _llm_gateway() -> Any:
    return _api()._state.get('llm_router')


def _owner(request: Request) -> str:
    """当前租户属主 ID；无有效身份一律 fail-closed（401）。"""
    owner_id, _is_admin = _api()._tenant_scope()
    owner_id = str(owner_id or "").strip()
    if not owner_id:
        raise HTTPException(status_code=401, detail="请先登录账号")
    return owner_id


def _store() -> Any:
    """统一走 api 的 store 访问器（测试可注入临时库）。"""
    return _api()._store()


# ------------------------------------------------------ 落库字段口径（白名单 + 黑名单）

# 只允许落这些 profile 字段（其余一律丢弃）：公开可见的主页摘要。
_PROFILE_FIELDS = (
    "uid", "sec_uid", "short_id", "display_id", "nickname", "signature",
    "avatar", "aweme_count", "follower_count", "following_count",
    "total_favorited", "ip_location", "is_verified", "room_id",
)

# 只允许落这些作品字段：精简后的作品摘要 + 统计。
_POST_FIELDS = (
    "aweme_id", "id", "kind", "media_type", "desc", "create_time",
    "duration_ms", "image_count",
    "cover", "share_url",
)

# 敏感键黑名单：命中即整键丢弃（大小写不敏感），防止白名单被扩充时误落凭据。
_SENSITIVE_KEYS = frozenset({
    "cookie", "cookies", "set-cookie", "authorization", "auth", "token",
    "access_token", "accesstoken", "refresh_token", "refreshtoken",
    "sessionid", "session_id", "session_key", "sessionkey", "mstoken",
    "ttwid", "odin_tt", "passport_csrf_token", "x-bogus", "a_bogus",
    "sign", "signature_key", "secret", "secret_key", "api_key", "apikey",
    "password", "passwd", "pwd", "private_key", "web_session",
    "web_sessionid", "verification_code", "verify_code", "sms_code",
    "identity_token", "raw", "raw_response", "response", "upstream_response",
    "headers", "request_headers", "upstream", "status_code", "reason_code",
})

# 单条快照的体量上限（防止超大载荷落库）。
_MAX_STORED_POSTS = 200
_MAX_SIGNATURE_LEN = 300


def _scrub(value: Any, _depth: int = 0) -> Any:
    """递归剔除敏感字段，只留公开可展示的数据。"""
    if _depth > 6:
        return None
    if isinstance(value, dict):
        out: Dict[str, Any] = {}
        for k, v in value.items():
            if str(k).strip().lower() in _SENSITIVE_KEYS:
                continue
            out[str(k)] = _scrub(v, _depth + 1)
        return out
    if isinstance(value, (list, tuple)):
        return [_scrub(v, _depth + 1) for v in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


def _pick(source: Any, fields) -> Dict[str, Any]:
    """按白名单挑字段（非 dict 一律返回空）。"""
    if not isinstance(source, dict):
        return {}
    return {k: source[k] for k in fields if k in source and
            (source[k] is None or isinstance(source[k], (str, int, float, bool)))}


def _clean_profile(profile: Any) -> Dict[str, Any]:
    out = _scrub(_pick(profile, _PROFILE_FIELDS))
    canonical = normalize_profile(profile)
    for field, alias in (("follower_count", "followers"), ("total_favorited", "likes"),
                         ("following_count", "following"), ("aweme_count", "post_count"),
                         ("nickname", "nickname")):
        if canonical[alias] is not None:
            out[field] = canonical[alias]
    sig = out.get("signature")
    if isinstance(sig, str) and len(sig) > _MAX_SIGNATURE_LEN:
        out["signature"] = sig[:_MAX_SIGNATURE_LEN]
    return out


def _clean_posts(posts: Any) -> List[Dict[str, Any]]:
    if not isinstance(posts, (list, tuple)):
        return []
    out: List[Dict[str, Any]] = []
    for post in list(posts)[:_MAX_STORED_POSTS]:
        if not isinstance(post, dict):
            continue
        item = _scrub(_pick(post, _POST_FIELDS))
        canonical = normalize_post(post)
        item["desc"] = canonical["desc"]
        item["kind"] = "image_text" if canonical["type"] == "image" else canonical["type"]
        created = post_date(post)
        item["create_time"] = created.timestamp() if created else None
        stats = _pick(post.get("stats"), ("download_count", "forward_count"))
        stats.update(digg_count=canonical["likes"], comment_count=canonical["comments"],
                     share_count=canonical["shares"], collect_count=canonical["collects"],
                     play_count=canonical["views"])
        item["stats"] = stats
        item["statistics_meta"] = decide(stats, canonical["type"] == "image")
        if "author" in post:
            item["author"] = _pick(post["author"], ("uid", "sec_uid", "nickname"))
        out.append(item)
    return out


def _compute_metrics(profile: Dict[str, Any],
                     posts: List[Dict[str, Any]]) -> Dict[str, Any]:
    from ..creator_metrics import compute_creator_metrics
    # 快照已按用户指定的年月过滤，不再隐式套一层近 30 天。
    return compute_creator_metrics(profile, posts, window_days=0)


# ---------------------------------------------------------- 发布时间区间（年月）

_MONTH_RE = re.compile(r"^(\d{4})-(0[1-9]|1[0-2])$")


def _month_ts(value: Any, *, end: bool = False) -> Optional[int]:
    """``YYYY-MM`` 转 epoch 秒。

    ``end=True`` 时返回**下月 1 日 0 点**（即当月开区间上界）。
    空值返回 None；格式非法直接 422，绝不静默忽略。
    """
    v = str(value or "").strip()
    if not v:
        return None
    m = _MONTH_RE.match(v)
    if not m:
        raise HTTPException(status_code=422,
                            detail="time_from/time_to 需为 YYYY-MM 格式（例 2026-08）")
    year, month = int(m.group(1)), int(m.group(2))
    if not year or (end and year == 9999 and month == 12):
        raise HTTPException(status_code=422, detail="时间范围无效")
    if end:
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)
    return int(datetime.datetime(year, month, 1,
                                 tzinfo=datetime.timezone.utc).timestamp())


def _filter_posts(posts: List[Dict[str, Any]], body: Any, *,
                  limit: Optional[int] = None) -> List[Dict[str, Any]]:
    """按发布时间区间（年月）过滤 + 严格按 max_items 截断。

    * 时间维度：time_from / time_to（YYYY-MM，可只填一端），
      以作品 create_time 为准做闭开区间过滤；
    * 数量维度：截断到 max_items，采到 N 条就返回 N 条（不多不少）。
    """
    lo = _month_ts(getattr(body, "time_from", None))
    hi = _month_ts(getattr(body, "time_to", None), end=True)
    if lo is not None and hi is not None and lo >= hi:
        raise HTTPException(status_code=422, detail="time_from 不能晚于 time_to")
    out = posts
    if lo is not None or hi is not None:
        out = [x for x in posts if (dt := post_date(x)) is not None
               and (lo is None or dt.timestamp() >= lo)
               and (hi is None or dt.timestamp() < hi)]
    if limit is None:
        limit = max(0, int(getattr(body, "max_items", 0) or 0))
    return out[:limit]


# ------------------------------------------------------------------ 目标校验
def _is_sec_uid(value: str) -> bool:
    return isinstance(value, str) and value.startswith(_SEC_UID_PREFIX)


def _is_url(value: str) -> bool:
    return bool(re.match(r"^https?://", value, re.I))


def _host_of(value: str) -> str:
    return (re.sub(r"^https?://", "", value, flags=re.I)
            .split("/", 1)[0].lower().split(":", 1)[0])


def _is_identifier(value: str) -> bool:
    """纯数字 UID / 抖音号（unique_id、short_id）等裸标识符。"""
    return bool(_IDENTIFIER_RE.match(value))


def _target(value: str) -> str:
    """校验并归一化输入。

    * 任意 URL / 非抖音域名 -> 拒绝（行为不变）
    * 裸 sec_uid -> 放行
    * 抖音链接 -> 放行
    * 数字 UID / 抖音号 -> 放行（走本地反查，未命中再报错）
    """
    value = (value or "").strip()
    if not value or "\n" in value or "\r" in value:
        raise HTTPException(status_code=422, detail=MSG_TARGET_INVALID)
    if _is_url(value):
        if _host_of(value) not in _DOUYIN_HOSTS:
            raise HTTPException(status_code=422, detail=MSG_ONLY_DOUYIN)
        return value
    if _is_sec_uid(value):
        return value
    if _is_identifier(value):
        return value
    raise HTTPException(status_code=422, detail=MSG_ONLY_SEC_UID)


# ------------------------------------------------------- 本地反查（零外网）
def _slim_from_raw(raw: Any) -> Dict[str, Any]:
    """从 user_profiles.raw / library payload 里抽用户标识字段。"""
    out: Dict[str, Any] = {}
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except Exception:
            return out
    if not isinstance(raw, dict):
        return out
    candidates = [raw]
    for key in ("profile", "identity", "user", "author"):
        sub = raw.get(key)
        if isinstance(sub, dict):
            candidates.append(sub)
    for c in candidates:
        for field in ("uid", "sec_uid", "short_id", "unique_id", "display_id",
                      "nickname"):
            v = c.get(field)
            if v not in (None, "") and field not in out:
                out[field] = v
    return out


def _identity_hit(slim: Dict[str, Any], ident: str) -> bool:
    """严格精确匹配：标识字段必须与输入完全一致（不做任何模糊/前缀匹配）。"""
    for field in ("uid", "unique_id", "short_id", "display_id"):
        v = slim.get(field)
        if v in (None, ""):
            continue
        if str(v) == str(ident):
            return True
    return False


def _local_identity(store: Any, ident: str) -> Optional[Dict[str, Any]]:
    """在本地历史缓存里反查 ident -> sec_uid（零外网）。

    依次尝试：
      1. user_profiles.user_id 精确等于 uid；
      2. user_profiles.raw 里的 short_id / display_id(unique_id) 精确匹配；
      3. library_items(kind='user') 载荷里的 uid / short_id / unique_id；
      4. im_conversations.peer_uid -> peer_sec_uid。
    """
    if store is None or not ident:
        return None
    ident = str(ident)

    def _q(sql: str, args: tuple) -> List[Dict[str, Any]]:
        try:
            return list(store.query(sql, args) or [])
        except Exception:
            return []

    def _mk(sec_uid: str, slim: Dict[str, Any], source: str) -> Dict[str, Any]:
        out: Dict[str, Any] = {"sec_uid": sec_uid, "via": "local_cache",
                               "source": source, "input": ident}
        for field in ("uid", "nickname", "short_id", "display_id"):
            v = slim.get(field)
            if v not in (None, ""):
                out[field] = v
        if out.get("display_id") and "unique_id" not in out:
            out["unique_id"] = out["display_id"]
        return out

    # 1) uid 精确命中
    for row in _q("SELECT user_id, collected_at, sec_uid, nickname, raw "
                  "FROM user_profiles WHERE user_id=? "
                  "ORDER BY collected_at DESC LIMIT 1", (ident,)):
        sec = str((row or {}).get("sec_uid") or "")
        if sec:
            slim = _slim_from_raw(row.get("raw")) or {}
            slim.setdefault("uid", row.get("user_id"))
            slim.setdefault("nickname", row.get("nickname"))
            return _mk(sec, slim, "user_profiles.uid")

    # 2) user_profiles.raw 里的 short_id / unique_id / display_id
    #    raw 是 slim_user 的 JSON, 字段值可能是字符串也可能是数字 (short_id
    #    常见为数字) -> 用 LIKE 粗筛 + Python 端严格等值判定, 避免 JSON
    #    序列化格式差异导致漏匹配。
    for row in _q("SELECT user_id, collected_at, sec_uid, nickname, raw "
                  "FROM user_profiles WHERE raw LIKE ? "
                  "ORDER BY collected_at DESC LIMIT 200",
                  ("%" + ident + "%",)):
        sec = str((row or {}).get("sec_uid") or "")
        if not sec:
            continue
        slim = _slim_from_raw(row.get("raw")) or {}
        if _identity_hit(slim, ident):
            return _mk(sec, slim, "user_profiles.raw")

    # 3) library_items(kind='user') 载荷
    for row in _q("SELECT item_id, title, payload, updated_at FROM library_items "
                  "WHERE kind='user' ORDER BY updated_at DESC LIMIT 200", ()):
        sec = str((row or {}).get("item_id") or "")
        if not sec:
            continue
        slim = _slim_from_raw(row.get("payload")) or {}
        slim.setdefault("nickname", row.get("title"))
        if _identity_hit(slim, ident):
            return _mk(sec, slim, "library_items.user")

    # 4) IM 会话对方 (peer_uid -> peer_sec_uid)
    for row in _q("SELECT peer_uid, peer_sec_uid, nickname FROM im_conversations "
                  "WHERE peer_uid IS NOT NULL AND peer_sec_uid IS NOT NULL "
                  "AND peer_sec_uid<>'' ORDER BY synced_at DESC LIMIT 200", ()):
        if str((row or {}).get("peer_uid") or "") != ident:
            continue
        sec = str((row or {}).get("peer_sec_uid") or "")
        if sec:
            return _mk(sec, {"uid": ident,
                             "nickname": row.get("nickname")},
                       "im_conversations.peer_uid")
    return None


def _is_known_aweme_id(store: Any, ident: str) -> bool:
    """本地是否记录过该数字作为作品 ID（用于排除作品 ID 误判）。"""
    if store is None or not ident.isdigit():
        return False
    for sql, args in (
            ("SELECT item_id FROM library_items WHERE item_id=? LIMIT 1", (ident,)),
            ("SELECT aweme_id FROM aweme_stats WHERE aweme_id=? LIMIT 1", (ident,))):
        try:
            rows = store.query(sql, args)
        except Exception:
            continue
        if rows:
            return True
    return False


# ------------------------------------------- 搜索候选的严格精确匹配（防误判）
def _candidate_matches(cand: Dict[str, Any], ident: str) -> bool:
    """候选是否为输入本身对应的用户。

    只有 uid / unique_id / short_id / display_id 与输入完全一致才算命中；
    仅 aweme_id 相同（作品 ID）一律不接受。
    """
    if not isinstance(cand, dict):
        return False
    if not str(cand.get("sec_uid") or ""):
        return False
    return _identity_hit(cand, ident)


def _match_user_candidate(candidates: Any, ident: str) -> Optional[Dict[str, Any]]:
    """在搜索返回的候选里挑出与输入精确匹配的用户。"""
    for cand in candidates or []:
        if _candidate_matches(cand, ident):
            out = {"sec_uid": str(cand.get("sec_uid")), "via": "search",
                   "source": "search", "input": ident}
            for field in ("uid", "nickname", "short_id", "display_id",
                          "unique_id"):
                v = cand.get(field)
                if v not in (None, ""):
                    out[field] = v
            return out
    return None


def _extract_user_candidates(payload: Any) -> List[Dict[str, Any]]:
    """从搜索响应里抽取用户候选（uid/unique_id/short_id/sec_uid）。

    只认 user_info / user 形态的对象；作品（aweme_info）一律不当作用户候选，
    防止把作品 ID 误判为用户。
    """
    out: List[Dict[str, Any]] = []
    data = (payload or {}).get("data") if isinstance(payload, dict) else None
    for item in data or []:
        if not isinstance(item, dict):
            continue
        for key in ("user_info", "user"):
            u = item.get(key)
            if isinstance(u, dict) and (u.get("uid") or u.get("sec_uid")):
                out.append({"uid": u.get("uid"),
                            "sec_uid": u.get("sec_uid"),
                            "unique_id": u.get("unique_id"),
                            "short_id": u.get("short_id"),
                            "display_id": u.get("unique_id") or u.get("short_id"),
                            "nickname": u.get("nickname")})
                break
    return out


def _user_search_available() -> bool:
    """是否存在可靠的用户搜索端点（当前没有）。"""
    return _USER_SEARCH_ENDPOINT_AVAILABLE


async def _search_user_candidates(ac: Any, ident: str) -> List[Dict[str, Any]]:
    """搜索端点候选抽取（仅当协议层存在可靠的用户搜索端点时才会被调用）。

    保留抽取逻辑 + 严格精确匹配，便于将来接入用户搜索通道；当前协议层
    只有 aweme_general 作品搜索，因此默认不会被触发。
    """
    if not _user_search_available():
        return []
    j = await ac.get("search", {"keyword": ident, "offset": 0, "count": 20,
                                "search_source": "normal_search",
                                "search_channel": "aweme_user",
                                "query_correct_type": 1, "is_filter_search": 0})
    return _extract_user_candidates(j)


async def _resolve_identifier(ident: str, store: Any,
                              searcher: Optional[Callable[[str], Any]] = None
                              ) -> Dict[str, Any]:
    """数字 UID / 抖音号解析：本地反查优先，其次（若有可靠端点）搜索。"""
    hit = _local_identity(store, ident)
    if hit:
        return hit
    if searcher is not None:
        try:
            candidates = await searcher(ident)
        except Exception:
            candidates = None
        matched = _match_user_candidate(candidates, ident)
        if matched:
            return matched
    raise HTTPException(status_code=422, detail=MSG_NO_HISTORY)


async def _resolve(body: CreatorTarget, request: Request):
    """解析目标 -> (客户端, 身份, 账号)；账号可能为 None（本地反查命中时）。"""
    _require(request, "base_parse")
    account_id = _account_id(request, body.account_id)
    target = _target(body.target)
    store = None
    try:
        store = _api()._store()
    except Exception:
        store = None

    # 裸标识符（数字 UID / 抖音号）：本地反查优先，全程零外网
    if not _is_url(target) and not _is_sec_uid(target):
        ident = target
        # 1) 本地反查（精确匹配）命中 -> 直接返回，全程零外网
        hit = _local_identity(store, ident)
        if hit is not None:
            return None, hit, None
        # 2) 本地只把这个数字记成作品 ID -> 明确拒绝，绝不当成用户
        if store is not None and _is_known_aweme_id(store, ident):
            raise HTTPException(status_code=422, detail=MSG_IS_AWEME)
        # 3) 协议层没有可靠的用户搜索端点 -> 明确报错，不发起外网请求
        if not _user_search_available():
            raise HTTPException(status_code=422, detail=MSG_NO_HISTORY)
        ac = None
        try:
            ac, _client, account = await _api()._aw(account_id)
        except HTTPException:
            raise
        except Exception:
            ac = None
            account = None
        searcher = None
        if ac is not None:
            async def _searcher(key: str):
                return await _search_user_candidates(ac, key)
            searcher = _searcher
        return ac, await _resolve_identifier(ident, store, searcher), account

    ac, _client, account = await _api()._aw(account_id)
    try:
        result = await ac.resolve(target)
    except Exception as exc:
        raise HTTPException(status_code=400, detail="解析目标失败") from exc
    if not isinstance(result, dict) or not result.get("sec_uid"):
        raise HTTPException(status_code=422, detail="目标未解析为可分析的博主")
    return ac, result, account


@router.post("/resolve")
async def resolve(body: CreatorTarget, request: Request) -> Dict[str, Any]:
    _ac, ident, _account = await _resolve(body, request)
    return {"ok": True, "identity": ident}


async def _save_snapshot(owner_id: str, *, account_id: str = "",
                          sec_uid: str = "", nickname: str = "",
                          max_items: int = 0, profile: Any = None,
                          posts: Any = None,
                          generated_at: Optional[float] = None
                          ) -> Dict[str, Any]:
    """落一条快照（只存精简后的公开字段 + 派生指标）。"""
    clean_profile = _clean_profile(profile)
    clean_posts = _clean_posts(posts)[:max_items or _MAX_STORED_POSTS]
    # Media URLs may include short-lived credentials. Store only their public path.
    for item in [clean_profile, *clean_posts]:
        for key in ('avatar', 'cover', 'share_url'):
            value = item.get(key)
            if isinstance(value, str):
                public = value.split('?', 1)[0].split('#', 1)[0]
                item[key] = public if '@' not in public.partition('://')[2].split('/', 1)[0] else ''
    if sec_uid:
        clean_profile['sec_uid'] = sec_uid
    if nickname:
        clean_profile['nickname'] = nickname
    payload = {
        "profile": clean_profile,
        "posts": clean_posts,
        "total": len(clean_posts),
        "generated_at": float(generated_at or time.time()),
    }
    metrics = _compute_metrics(clean_profile, clean_posts)
    store = _store()
    row = await store.creator_snapshot_save(
        owner_id,
        account_id=account_id,
        sec_uid=sec_uid,
        nickname=nickname,
        max_items=max_items,
        payload=payload,
        metrics=metrics,
    )
    # 单写队列 flush 成功不代表 INSERT 一定成功，不能返回悬空的 id。
    if not store.creator_snapshot_get(owner_id, row["id"]):
        raise HTTPException(status_code=500, detail="快照保存失败")
    return row


@router.post("/snapshot")
@router.post("/snapshots")
async def snapshot(body: CreatorSnapshot, request: Request) -> Dict[str, Any]:
    _require(request, "batch_scrape", count=body.max_items)
    want_persist = bool(getattr(body, "persist", False))
    owner_id = _owner(request)
    account_id = _account_id(request, body.account_id)
    _filter_posts([], body)  # 采集前校验年月范围
    ac, ident, account = await _resolve(body, request)
    if ac is None:
        ac, _client, account = await _api()._aw(account_id)
    profile_target = str(ident.get("sec_uid") or body.target)
    try:
        profile = await ac.profile_batch(profile_target)
        posts = await ac.posts_batch(ident["sec_uid"], max_items=body.max_items,
                                     page_size=body.page_size, resume=False)
    except Exception as exc:
        raise HTTPException(status_code=400, detail="采集失败") from exc
    from ..aweme_async import slim_aweme
    items = [slim_aweme(item) if 'statistics' in item or 'video' in item or 'images' in item else item
             for item in (posts.get("items") or []) if isinstance(item, dict)]
    # 时间区间（年月）过滤 + 严格按 max_items 截断（不多不少）。
    items = _clean_posts(_filter_posts(items, body))
    prof = _clean_profile(profile.get("profile"))
    prof["sec_uid"] = ident["sec_uid"]
    if not prof.get("nickname") and ident.get("nickname"):
        prof["nickname"] = ident["nickname"]
    data: Dict[str, Any] = {"ok": True, "generated_at": time.time(),
                            "identity": ident, "profile": prof, "posts": items,
                            "total": len(items), "metrics": _compute_metrics(prof, items),
                            "upstream": {"profile": profile.get("upstream_status"),
                                         "posts": posts.get("upstream_status")}}
    if want_persist:
        row = await _save_snapshot(
            owner_id,
            account_id=str(getattr(account, "account_id", "") or account_id or ""),
            sec_uid=str(ident.get("sec_uid") or ""),
            nickname=str(prof.get("nickname") or ident.get("nickname") or ""),
            max_items=body.max_items,
            profile=prof,
            posts=items,
            generated_at=data["generated_at"],
        )
        data["snapshot_id"] = row["id"]
    return data


@router.post("/analyze")
async def analyze(body: CreatorAnalyze, request: Request) -> Dict[str, Any]:
    _require(request, "ai_copywriting")
    snapshot_data = await snapshot(body, request)
    prompt = body.prompt or "分析该博主的内容定位、作品表现和可执行的增长建议。"
    router_obj = _llm_gateway()
    if router_obj is None:
        return {"ok": True, "snapshot": snapshot_data, "analysis": None,
                "snapshot_id": snapshot_data.get("snapshot_id"),
                "degraded": True, "message": "LLM router 未初始化，仅返回结构化快照"}
    from ..ai_analyze import CUSTOM_SYSTEM_PROMPT
    from ..creator_metrics import prepare_creator_input
    profile, posts, metrics = prepare_creator_input(snapshot_data['profile'], snapshot_data['posts'], 0)
    analysis_input = {'profile': profile, 'metrics': metrics, 'posts': posts}
    owner_id = _owner(request)
    nick = str((snapshot_data.get("profile") or {}).get("nickname") or body.target or "")[:40]
    try:
        result = await router_obj.chat(
            [{"role": "system", "content": CUSTOM_SYSTEM_PROMPT},
             {"role": "user", "content": "分析要求:\n%s\n\n<data>\n%s\n</data>" %
              (prompt, json.dumps(analysis_input, ensure_ascii=False).replace('<', '\\u003c'))}],
            temperature=0.3, user_key=f'web:{owner_id}:creator')
    except Exception as exc:
        _notify(owner_id, "error", "analytics", "博主洞察分析失败", f"分析博主 {nick or '目标'} 时出错：{str(exc)[:180]}", payload={"target": body.target})
        raise HTTPException(status_code=502, detail="AI 分析失败") from exc
    _notify(owner_id, "success", "analytics", "博主洞察分析完成", f"已生成博主 {nick or '目标'} 的 AI 洞察报告", payload={"snapshot_id": snapshot_data.get("snapshot_id")})
    return {"ok": True, "snapshot": snapshot_data,
            "analysis": result.get("content", ""),
            "snapshot_id": snapshot_data.get("snapshot_id")}


# ------------------------------------------------------------ 历史快照端点

@router.post("/snapshots/persist")
async def persist_snapshot(body: CreatorSnapshotPersist,
                           request: Request) -> Dict[str, Any]:
    """保存一条快照（调用方已持有快照数据时使用）。"""
    _require(request, "batch_scrape")
    owner_id = _owner(request)
    row = await _save_snapshot(
        owner_id,
        account_id=_account_id(request, body.account_id) or "",
        sec_uid=str(body.sec_uid or ""),
        nickname=str(body.nickname or ""),
        max_items=body.max_items,
        profile=body.profile,
        posts=body.posts,
        generated_at=body.generated_at,
    )
    return {"ok": True, "snapshot": row, "snapshot_id": row["id"]}


@router.get("/snapshots")
def list_snapshots(request: Request, sec_uid: str = "",
                   limit: int = 20, offset: int = 0) -> Dict[str, Any]:
    """分页列出当前租户自己的历史快照（可按 sec_uid 过滤）。"""
    _require(request, "base_parse")
    owner_id = _owner(request)
    lim = max(1, min(int(limit or 20), 100))
    off = max(0, int(offset or 0))
    st = _store()
    items = st.creator_snapshots_list(owner_id, sec_uid=sec_uid,
                                      limit=lim, offset=off)
    total = st.creator_snapshots_count(owner_id, sec_uid=sec_uid)
    return {"ok": True, "items": items, "total": total,
            "limit": lim, "offset": off}


@router.get("/snapshots/{snapshot_id}")
def get_snapshot(snapshot_id: str, request: Request) -> Dict[str, Any]:
    """取单条快照详情（仅限本人）。"""
    _require(request, "base_parse")
    owner_id = _owner(request)
    row = _store().creator_snapshot_get(owner_id, str(snapshot_id or ""))
    if not row or row.get('owner_id') != owner_id:
        raise HTTPException(status_code=404, detail="快照不存在")
    _check_source_account(_account_id(request, None), row.get('account_id'))
    return {"ok": True, "snapshot": row}


@router.delete("/snapshots/{snapshot_id}")
async def delete_snapshot(snapshot_id: str, request: Request) -> Dict[str, Any]:
    """删除快照（仅限本人）。"""
    _require(request, "base_parse")
    owner_id = _owner(request)
    ok = await _store().creator_snapshot_delete(owner_id, str(snapshot_id or ""))
    if not ok:
        raise HTTPException(status_code=404, detail="快照不存在")
    return {"ok": True, "id": str(snapshot_id)}
