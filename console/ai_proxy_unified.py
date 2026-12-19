# -*- coding: utf-8 -*-
"""AI 反代统一聚合出口核心模块 (Claude + Mistral + DeepSeek -> 单一免 Key 出口)。

设计目标：
1. 各自号池保持独立管理（Claude 账号池 / Mistral 账号池 / DeepSeek 账号与集群）；
2. 对外提供唯一的「统一聚合出口」，支持：
   - 一次性聚合获取所有反代网关的全部模型（在线实时探测 + 离线静态目录兜底，带归属号池、就绪态与能力标签）；
   - 自动根据模型 ID（或 ``auto`` 自动优选）路由到对应反代后端；
   - 按需自动拉起对应 Sidecar 进程并自动注入内部托管凭据，使用者无需填写任何 API Key 或 Base URL；
   - 支持流式 SSE、非流式 JSON、深度思考参数透传、DuckDuckGo 联网搜索增强与跨号池自动故障切换；
   - 可一键注册为平台 ``LLMRegistry`` 的内置直连 Provider（``kind="ai_proxy_hub"``, ``base_url="internal://ai_proxy_hub"``），
     让全站 AI 助手 / 评论 AI / 私信回复 / 线索雷达 / AI 外呼免 Key 免 Base URL 直接复用全部反代号池。
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from typing import Any, AsyncIterator, Dict, List, Optional, Tuple

import httpx

from .ai_proxy_manager import get_ai_proxy_manager

_log = logging.getLogger("console.ai_proxy_unified")

UNIFIED_PROVIDER_ID = "unified_ai_proxy"
UNIFIED_PROVIDER_KIND = "ai_proxy_hub"
UNIFIED_BASE_URL = "internal://ai_proxy_hub"
UNIFIED_INTERNAL_SECRET = "managed-internal-ai-proxy-hub-token"
UNIFIED_INTERNAL_CRED_LABEL = "AI-Proxy-Hub-Auto-Managed"

PROVIDER_LABELS: Dict[str, str] = {
    "auto": "智能自动优选",
    "claude": "Claude 号池",
    "mistral": "Mistral 号池",
    "deepseek": "DeepSeek 通道",
    "muse": "Muse 多模态号池",
}

# 静态兜底目录：即使某个 Sidecar 尚未启动，统一出口也能立刻列出全部可选模型，
# 选中并发起对话时由后端自动按需启动对应 Sidecar。
_CLAUDE_CATALOG: List[Dict[str, Any]] = [
    {"id": "claude-sonnet-5-5", "description": "Claude Sonnet 5.5 (主力均衡)", "supports_thinking": True, "supports_vision": True},
    {"id": "claude-haiku-5-5", "description": "Claude Haiku 5.5 (极速轻量)", "supports_thinking": False, "supports_vision": True},
    {"id": "claude-sonnet-4-5", "description": "Claude Sonnet 4.5 (经典均衡)", "supports_thinking": True, "supports_vision": True},
    {"id": "claude-opus-4-5", "description": "Claude Opus 4.5 (深度推理)", "supports_thinking": True, "supports_vision": True},
    {"id": "claude-haiku-4-5", "description": "Claude Haiku 4.5 (快速响应)", "supports_thinking": False, "supports_vision": True},
]

_MISTRAL_CATALOG: List[Dict[str, Any]] = [
    {"id": "mistral-large-4-0", "description": "Mistral Large 4.0 (旗舰综合)", "supports_thinking": True, "supports_vision": True},
    {"id": "mistral-medium-latest", "description": "Mistral Medium Latest (高性价比)", "supports_thinking": False, "supports_vision": True},
    {"id": "mistral-small-latest", "description": "Mistral Small Latest (极速响应)", "supports_thinking": False, "supports_vision": True},
    {"id": "zai-glm-5-3", "description": "ZAI GLM 5.3 (Mistral 渠道)", "supports_thinking": True, "supports_vision": False},
    {"id": "deepseek-v4.1-flash", "description": "DeepSeek V4.1 Flash (Mistral 渠道)", "supports_thinking": True, "supports_vision": False},
    {"id": "magistral-medium-latest", "description": "Magistral Medium (深度推理)", "supports_thinking": True, "supports_vision": False},
    {"id": "codestral-latest", "description": "Codestral Latest (代码专精)", "supports_thinking": False, "supports_vision": False},
]

_DEEPSEEK_CATALOG: List[Dict[str, Any]] = [
    {"id": "default", "description": "DeepSeek 快速 (网页端支持思考/联网)", "supports_thinking": True, "supports_vision": False},
    {"id": "expert", "description": "DeepSeek 专家 (R1 深度思考)", "supports_thinking": True, "supports_vision": False},
    {"id": "vision", "description": "DeepSeek 识图 (图文理解)", "supports_thinking": False, "supports_vision": True},
    {"id": "deepseek-chat", "description": "DeepSeek Chat (本地反代/通用映射)", "supports_thinking": False, "supports_vision": False},
    {"id": "deepseek-reasoner", "description": "DeepSeek Reasoner (R1 深度思考映射)", "supports_thinking": True, "supports_vision": False},
]

_MUSE_CATALOG: List[Dict[str, Any]] = [
    {"id": "muse-chat", "description": "Muse Chat (muse.ai 多模态对话代理)", "supports_thinking": False, "supports_vision": True},
]

# 运行期缓存：记录在线从各 Sidecar / 集群探测到的 model_id -> provider 精确归属及各号池实测模型列表
_LIVE_MODEL_OWNER: Dict[str, str] = {}
_LIVE_MODELS_BY_PROVIDER: Dict[str, List[str]] = {}
_DS_PROXY_PROBE_CACHE: Tuple[float, str, bool, List[str]] = (0.0, "", False, [])

_DEEPSEEK_EXACT = {"default", "expert", "vision", "deepseek-chat", "deepseek-reasoner", "deepseek-r1"}
_MISTRAL_PREFIXES = (
    "mistral",
    "ministral",
    "magistral",
    "codestral",
    "pixtral",
    "devstral",
    "open-mistral",
    "open-mixtral",
    "mixtral",
    "zai-glm",
    "glm-",
    "deepseek-v4",
)


def _pick_ds_web_credential(reg: Any, uid: str, is_admin: bool, provider_id: str = "deepseek_web") -> Optional[Dict[str, Any]]:
    """按多租户规则挑选可用 DeepSeek 网页端凭据。"""
    if reg is None:
        return None
    creds = [c for c in reg.list_credentials(provider_id) if c.get("state") == "active"]
    if not creds:
        creds = list(reg.list_credentials(provider_id))
    prefix = f"[u:{uid}]"
    mine = [c for c in creds if str(c.get("label") or "").startswith(prefix)]
    if mine:
        return mine[0]
    if is_admin and creds:
        return creds[0]
    return None


def _count_ds_web_credentials(reg: Any, uid: str, is_admin: bool) -> int:
    if reg is None:
        return 0
    try:
        creds = reg.list_credentials("deepseek_web") or []
    except Exception:
        return 0
    if is_admin:
        return len(creds)
    prefix = f"[u:{uid}]"
    return sum(1 for c in creds if str(c.get("label") or "").startswith(prefix))


async def _probe_deepseek_proxy(reg: Any, timeout: float = 3.0) -> Tuple[bool, List[str], str]:
    """轻量检测本地 DeepSeek 反代集群是否在线并返回其模型 ID 列表（带 10s 短缓存防 Windows 回环连接阻塞）。"""
    global _DS_PROXY_PROBE_CACHE
    if reg is None:
        return False, [], "http://127.0.0.1:8761/v1"
    proxy_provider = reg.get_provider("deepseek_proxy")
    proxy_url = str((proxy_provider or {}).get("base_url") or "http://127.0.0.1:8761/v1").rstrip("/")
    if not proxy_provider or not proxy_provider.get("enabled", True):
        return False, [], proxy_url
    now = time.monotonic()
    c_ts, c_url, c_ok, c_models = _DS_PROXY_PROBE_CACHE
    if c_url == proxy_url and (now - c_ts) < 10.0:
        return c_ok, list(c_models), proxy_url
    headers: Dict[str, str] = {}
    try:
        proxy_creds = reg.list_credentials("deepseek_proxy") or []
        if proxy_creds:
            sec = reg.reveal_credential(proxy_creds[0]["id"])
            if sec:
                headers["Authorization"] = f"Bearer {sec}"
    except Exception:
        pass
    try:
        async with httpx.AsyncClient(trust_env=False, timeout=timeout) as client:
            r = await client.get(f"{proxy_url}/models", headers=headers)
            if r.status_code < 500:
                models: List[str] = []
                if r.status_code == 200:
                    data = r.json()
                    models = [
                        str(m.get("id")).strip()
                        for m in (data.get("data") or [])
                        if isinstance(m, dict) and str(m.get("id") or "").strip()
                    ]
                _DS_PROXY_PROBE_CACHE = (now, proxy_url, True, models)
                return True, models, proxy_url
    except Exception:
        pass
    _DS_PROXY_PROBE_CACHE = (now, proxy_url, False, [])
    return False, [], proxy_url


async def _fetch_claude_live_models(timeout: float = 3.5) -> Tuple[bool, List[Dict[str, Any]]]:
    mgr = get_ai_proxy_manager().claude
    st = mgr.status()
    if not st.get("running"):
        return False, []
    try:
        code, _, body = await mgr.request("GET", "/v1/models", use_admin=False, timeout=timeout, auto_start=False)
        if code == 200:
            data = json.loads(body.decode("utf-8", errors="replace"))
            rows = data.get("data") if isinstance(data, dict) else (data if isinstance(data, list) else [])
            out: List[Dict[str, Any]] = []
            live_ids: List[str] = []
            for item in rows or []:
                if isinstance(item, dict) and item.get("id"):
                    mid = str(item["id"]).strip()
                    if mid:
                        _LIVE_MODEL_OWNER[mid.lower()] = "claude"
                        live_ids.append(mid)
                        out.append(item)
                elif isinstance(item, str) and item.strip():
                    mid = item.strip()
                    _LIVE_MODEL_OWNER[mid.lower()] = "claude"
                    live_ids.append(mid)
                    out.append({"id": mid})
            if live_ids:
                _LIVE_MODELS_BY_PROVIDER["claude"] = live_ids
            return True, out
    except Exception as exc:
        _log.debug("[unified] fetch claude live models failed: %s", exc)
    return False, []


async def _fetch_mistral_live_models(timeout: float = 3.5) -> Tuple[bool, List[Dict[str, Any]]]:
    mgr = get_ai_proxy_manager().mistral
    st = mgr.status()
    if not st.get("proxy_running"):
        return False, []
    try:
        code, _, body = await mgr.proxy_request("GET", "/v1/models", timeout=timeout, auto_start=False)
        if code == 200:
            data = json.loads(body.decode("utf-8", errors="replace"))
            rows = data.get("data") if isinstance(data, dict) else (data if isinstance(data, list) else [])
            out: List[Dict[str, Any]] = []
            live_ids: List[str] = []
            for item in rows or []:
                if isinstance(item, dict) and item.get("id"):
                    mid = str(item["id"]).strip()
                    if mid:
                        _LIVE_MODEL_OWNER[mid.lower()] = "mistral"
                        live_ids.append(mid)
                        out.append(item)
                elif isinstance(item, str) and item.strip():
                    mid = item.strip()
                    _LIVE_MODEL_OWNER[mid.lower()] = "mistral"
                    live_ids.append(mid)
                    out.append({"id": mid})
            if live_ids:
                _LIVE_MODELS_BY_PROVIDER["mistral"] = live_ids
            return True, out
    except Exception as exc:
        _log.debug("[unified] fetch mistral live models failed: %s", exc)
    return False, []


async def _fetch_muse_live_models(timeout: float = 3.5) -> Tuple[bool, List[Dict[str, Any]]]:
    muse = getattr(get_ai_proxy_manager(), "muse", None)
    if muse is None:
        return False, []
    st = muse.status()
    if not st.get("running"):
        return False, []
    try:
        code, _, body = await muse.request("GET", "/v1/models", timeout=timeout, auto_start=False)
        if code == 200:
            data = json.loads(body.decode("utf-8", errors="replace"))
            rows = data.get("data") if isinstance(data, dict) else (data if isinstance(data, list) else [])
            out: List[Dict[str, Any]] = []
            live_ids: List[str] = []
            for item in rows or []:
                mid = str(item.get("id") or "").strip() if isinstance(item, dict) else str(item or "").strip()
                if not mid:
                    continue
                # 统一对话出口仅收录对话模型（muse-image / muse-video 在 Muse 多模态工作台专用页签使用）
                if mid in ("muse-image", "muse-video"):
                    continue
                _LIVE_MODEL_OWNER[mid.lower()] = "muse"
                live_ids.append(mid)
                out.append(item if isinstance(item, dict) else {"id": mid})
            if live_ids:
                _LIVE_MODELS_BY_PROVIDER["muse"] = live_ids
            return True, out
    except Exception as exc:
        _log.debug("[unified] fetch muse live models failed: %s", exc)
    return False, []


def _format_model_entry(
    model_id: str,
    provider: str,
    *,
    description: str = "",
    ready: bool = False,
    auto_startable: bool = False,
    live: bool = False,
    accounts_count: int = 0,
    supports_thinking: bool = False,
    supports_vision: bool = False,
    owned_by: Optional[str] = None,
) -> Dict[str, Any]:
    return {
        "id": model_id,
        "object": "model",
        "owned_by": owned_by or provider,
        "provider": provider,
        "provider_label": PROVIDER_LABELS.get(provider, provider),
        "description": description or f"{model_id} ({PROVIDER_LABELS.get(provider, provider)})",
        "ready": bool(ready),
        "auto_startable": bool(auto_startable),
        "live": bool(live),
        "accounts_count": int(accounts_count),
        "supports_thinking": bool(supports_thinking),
        "supports_vision": bool(supports_vision),
    }


async def unified_list_models(
    *,
    uid: str,
    is_admin: bool,
    reg: Any = None,
    ds_web: Any = None,
    live_probe: bool = True,
) -> Dict[str, Any]:
    """聚合 Claude + Mistral + DeepSeek + Muse 四个通道的全部模型列表。"""
    mgr = get_ai_proxy_manager()
    c_st = mgr.claude.status()
    m_st = mgr.mistral.status()
    muse_sidecar = getattr(mgr, "muse", None)
    mu_st = muse_sidecar.status() if muse_sidecar is not None else {}

    c_running = bool(c_st.get("running"))
    m_running = bool(m_st.get("proxy_running"))
    mu_running = bool(mu_st.get("running"))
    c_accts = int(c_st.get("accounts_count") or 0)
    m_accts = int(m_st.get("accounts_count") or 0)
    mu_accts = int(mu_st.get("accounts_count") or 0)
    mu_driver = str(mu_st.get("driver") or "browser")
    c_auto = bool(c_st.get("runtime_ready") and c_accts > 0)
    m_auto = bool(m_st.get("runtime_ready") and m_accts > 0)
    mu_auto = bool(mu_st.get("runtime_ready") and mu_accts > 0)

    ds_web_cred = _pick_ds_web_credential(reg, uid, is_admin, "deepseek_web")
    ds_web_count = _count_ds_web_credentials(reg, uid, is_admin)
    ds_web_ready = bool(ds_web is not None and ds_web_cred is not None)

    if live_probe:
        (c_ok, c_live), (m_ok, m_live), (mu_ok, mu_live), (ds_proxy_ok, ds_proxy_models, _proxy_url) = await asyncio.gather(
            _fetch_claude_live_models(),
            _fetch_mistral_live_models(),
            _fetch_muse_live_models(),
            _probe_deepseek_proxy(reg),
        )
    else:
        c_ok, c_live = False, []
        m_ok, m_live = False, []
        mu_ok, mu_live = False, []
        ds_proxy_ok, ds_proxy_models = False, []

    ds_ready = bool(ds_web_ready or ds_proxy_ok)
    # 修复误报: 探测通道未就绪但可自动拉起时, 调用链路实际可用 (chat 路由会按需
    # auto_start Sidecar), 因此聚合出口不能把这类模型报告为不可用。
    any_ready = bool(c_running or m_running or mu_running or ds_ready
                     or c_auto or m_auto or mu_auto)
    any_usable = bool(any_ready or c_auto or m_auto or mu_auto)

    items: List[Dict[str, Any]] = [
        _format_model_entry(
            "auto",
            "auto",
            description="自动选择当前最健康的可用号池模型（支持跨号池自动容灾切换）",
            ready=any_ready,
            auto_startable=any_usable,
            live=any_ready,
            accounts_count=c_accts + m_accts + mu_accts + ds_web_count,
            supports_thinking=True,
            supports_vision=True,
            owned_by="ai-proxy-hub",
        )
    ]

    # 1. Claude 模型（实时列表优先，未启动时回退静态目录）
    seen_c: set[str] = set()
    c_cat_map = {x["id"]: x for x in _CLAUDE_CATALOG}
    if c_ok and c_live:
        for raw in c_live:
            mid = str(raw.get("id") or "").strip()
            if not mid or mid in seen_c:
                continue
            seen_c.add(mid)
            meta = c_cat_map.get(mid) or {}
            low = mid.lower()
            items.append(
                _format_model_entry(
                    mid,
                    "claude",
                    description=str(raw.get("description") or meta.get("description") or f"{mid} · Claude 号池"),
                    ready=True,
                    auto_startable=c_auto,
                    live=True,
                    accounts_count=c_accts,
                    supports_thinking=bool(meta.get("supports_thinking", ("sonnet-4" in low or "opus-4" in low or "3-7" in low))),
                    supports_vision=bool(meta.get("supports_vision", True)),
                    owned_by=str(raw.get("owned_by") or "claude"),
                )
            )
    else:
        for meta in _CLAUDE_CATALOG:
            mid = meta["id"]
            if mid in seen_c:
                continue
            seen_c.add(mid)
            items.append(
                _format_model_entry(
                    mid,
                    "claude",
                    description=meta["description"],
                    ready=bool(c_running or c_auto),
                    auto_startable=c_auto,
                    live=False,
                    accounts_count=c_accts,
                    supports_thinking=meta["supports_thinking"],
                    supports_vision=meta["supports_vision"],
                    owned_by="claude",
                )
            )

    # 2. Mistral 模型（实时列表优先，未启动时回退静态目录）
    seen_m: set[str] = set()
    m_cat_map = {x["id"]: x for x in _MISTRAL_CATALOG}
    if m_ok and m_live:
        for raw in m_live:
            mid = str(raw.get("id") or "").strip()
            if not mid or mid in seen_m:
                continue
            seen_m.add(mid)
            meta = m_cat_map.get(mid) or {}
            low = mid.lower()
            items.append(
                _format_model_entry(
                    mid,
                    "mistral",
                    description=str(raw.get("description") or meta.get("description") or f"{mid} · Mistral 号池"),
                    ready=True,
                    auto_startable=m_auto,
                    live=True,
                    accounts_count=m_accts,
                    supports_thinking=bool(meta.get("supports_thinking", ("large" in low or "magistral" in low or "glm" in low or "deepseek" in low))),
                    supports_vision=bool(meta.get("supports_vision", ("pixtral" in low or "large" in low or "medium" in low or "small" in low))),
                    owned_by=str(raw.get("owned_by") or "mistral"),
                )
            )
    else:
        for meta in _MISTRAL_CATALOG:
            mid = meta["id"]
            if mid in seen_m:
                continue
            seen_m.add(mid)
            items.append(
                _format_model_entry(
                    mid,
                    "mistral",
                    description=meta["description"],
                    ready=bool(m_running or m_auto),
                    auto_startable=m_auto,
                    live=False,
                    accounts_count=m_accts,
                    supports_thinking=meta["supports_thinking"],
                    supports_vision=meta["supports_vision"],
                    owned_by="mistral",
                )
            )

    # 3. DeepSeek 模型（网页端 + 本地反代集群）
    seen_d: set[str] = set()
    for meta in _DEEPSEEK_CATALOG:
        mid = meta["id"]
        seen_d.add(mid)
        is_web_model = mid in ("default", "expert", "vision")
        m_ready = ds_web_ready if is_web_model else ds_ready
        items.append(
            _format_model_entry(
                mid,
                "deepseek",
                description=meta["description"],
                ready=m_ready,
                auto_startable=False,
                live=m_ready,
                accounts_count=ds_web_count + (1 if ds_proxy_ok else 0),
                supports_thinking=meta["supports_thinking"],
                supports_vision=meta["supports_vision"],
                owned_by="deepseek-web" if is_web_model else "deepseek-proxy",
            )
        )
    for mid in ds_proxy_models:
        if mid in seen_d or mid in seen_c or mid in seen_m:
            continue
        seen_d.add(mid)
        _LIVE_MODEL_OWNER[mid.lower()] = "deepseek"
        items.append(
            _format_model_entry(
                mid,
                "deepseek",
                description=f"{mid} · DeepSeek 本地反代集群",
                ready=ds_proxy_ok,
                auto_startable=False,
                live=ds_proxy_ok,
                accounts_count=ds_web_count + (1 if ds_proxy_ok else 0),
                supports_thinking=("reasoner" in mid.lower() or "r1" in mid.lower()),
                supports_vision=("vision" in mid.lower()),
                owned_by="deepseek-proxy",
            )
        )

    # 4. Muse 多模态反代模型（实时列表优先，未启动时回退静态目录）
    seen_mu: set[str] = set()
    if muse_sidecar is not None:
        mu_cat_map = {x["id"]: x for x in _MUSE_CATALOG}
        if mu_ok and mu_live:
            for raw in mu_live:
                mid = str(raw.get("id") or "").strip()
                if not mid or mid in seen_mu:
                    continue
                seen_mu.add(mid)
                meta = mu_cat_map.get(mid) or {}
                items.append(
                    _format_model_entry(
                        mid,
                        "muse",
                        description=str(raw.get("description") or meta.get("description") or f"{mid} · Muse 多模态号池"),
                        ready=True,
                        auto_startable=mu_auto,
                        live=True,
                        accounts_count=mu_accts,
                        supports_thinking=False,
                        supports_vision=bool(meta.get("supports_vision", True)),
                        owned_by=str(raw.get("owned_by") or "muse"),
                    )
                )
        else:
            for meta in _MUSE_CATALOG:
                mid = meta["id"]
                if mid in seen_mu:
                    continue
                seen_mu.add(mid)
                items.append(
                    _format_model_entry(
                        mid,
                        "muse",
                        description=meta["description"],
                        ready=bool(mu_running or mu_auto),
                        auto_startable=mu_auto,
                        live=False,
                        accounts_count=mu_accts,
                        supports_thinking=meta["supports_thinking"],
                        supports_vision=meta["supports_vision"],
                        owned_by="muse",
                    )
                )

    counts_by_provider = {
        "claude": len(seen_c),
        "mistral": len(seen_m),
        "deepseek": len(seen_d),
        **({"muse": len(seen_mu)} if muse_sidecar is not None else {}),
    }
    return {
        "object": "list",
        "data": items,
        "total": len(items),
        "counts_by_provider": counts_by_provider,
        "pools": {
            "claude": {"running": c_running, "accounts_count": c_accts, "live_models": c_ok, "models_count": len(seen_c)},
            "mistral": {"running": m_running, "accounts_count": m_accts, "live_models": m_ok, "models_count": len(seen_m)},
            "deepseek": {"running": ds_ready, "web_ready": ds_web_ready, "proxy_reachable": ds_proxy_ok, "accounts_count": ds_web_count, "models_count": len(seen_d)},
            **(
                {"muse": {"running": mu_running, "accounts_count": mu_accts, "live_models": mu_ok, "models_count": len(seen_mu), "driver": mu_driver}}
                if muse_sidecar is not None
                else {}
            ),
        },
    }


async def unified_status(
    *,
    uid: str,
    is_admin: bool,
    reg: Any = None,
    ds_web: Any = None,
) -> Dict[str, Any]:
    """统一聚合出口总览状态（聚合 4 个号池健康度 + 全站默认出口激活态）。"""
    mgr = get_ai_proxy_manager()
    c_st = mgr.claude.status()
    m_st = mgr.mistral.status()
    muse_sidecar = getattr(mgr, "muse", None)
    mu_st = muse_sidecar.status() if muse_sidecar is not None else None

    ds_web_cred = _pick_ds_web_credential(reg, uid, is_admin, "deepseek_web")
    ds_web_count = _count_ds_web_credentials(reg, uid, is_admin)
    ds_web_ready = bool(ds_web is not None and ds_web_cred is not None)
    ds_proxy_ok, ds_proxy_models, ds_proxy_url = await _probe_deepseek_proxy(reg, timeout=1.8)

    unified_prov = reg.get_provider(UNIFIED_PROVIDER_ID) if reg is not None else None
    unified_models = reg.list_models(UNIFIED_PROVIDER_ID, with_stats=False) if (reg is not None and unified_prov) else []
    default_outlet_active = bool(
        unified_prov
        and unified_prov.get("enabled")
        and any(m.get("enabled") for m in unified_models)
    )

    c_running = bool(c_st.get("running"))
    m_running = bool(m_st.get("proxy_running"))
    ds_ready = bool(ds_web_ready or ds_proxy_ok)

    pools: Dict[str, Dict[str, Any]] = {
        "claude": {
            "key": "claude",
            "label": "Claude 号池",
            "running": c_running,
            "runtime_ready": bool(c_st.get("runtime_ready")),
            "accounts_count": int(c_st.get("accounts_count") or 0),
            "port": c_st.get("port"),
            "pid": c_st.get("pid"),
            "auto_startable": bool(c_st.get("runtime_ready") and int(c_st.get("accounts_count") or 0) > 0),
            "last_error": c_st.get("last_error") if is_admin else "",
        },
        "mistral": {
            "key": "mistral",
            "label": "Mistral 号池",
            "running": m_running,
            "gui_running": bool(m_st.get("gui_running")),
            "runtime_ready": bool(m_st.get("runtime_ready")),
            "accounts_count": int(m_st.get("accounts_count") or 0),
            "pro_accounts_count": int(m_st.get("pro_accounts_count") or 0),
            "port": m_st.get("proxy_port"),
            "pid": m_st.get("proxy_pid"),
            "auto_startable": bool(m_st.get("runtime_ready") and int(m_st.get("accounts_count") or 0) > 0),
            "last_error": m_st.get("proxy_last_error") if is_admin else "",
        },
        "deepseek": {
            "key": "deepseek",
            "label": "DeepSeek 通道",
            "running": ds_ready,
            "web_ready": ds_web_ready,
            "proxy_reachable": ds_proxy_ok,
            "accounts_count": ds_web_count,
            "proxy_models_count": len(ds_proxy_models),
            "proxy_url": ds_proxy_url if is_admin else "",
            "auto_startable": False,
        },
    }
    if mu_st is not None:
        mu_accts = int(mu_st.get("accounts_count") or 0)
        mu_driver = str(mu_st.get("driver") or "browser")
        pools["muse"] = {
            "key": "muse",
            "label": "Muse 多模态号池",
            "running": bool(mu_st.get("running")),
            "runtime_ready": bool(mu_st.get("runtime_ready")),
            "accounts_count": mu_accts,
            "driver": mu_driver,
            "port": mu_st.get("port"),
            "pid": mu_st.get("pid") if is_admin else None,
            "auto_startable": bool(mu_st.get("runtime_ready") and mu_accts > 0),
            "last_error": mu_st.get("last_error") if is_admin else "",
        }

    total_accounts = sum(int(p.get("accounts_count") or 0) for p in pools.values())
    online_pools = sum(1 for p in pools.values() if p["running"])

    return {
        "ok": True,
        "service": "ai.proxy.unified",
        "is_admin": is_admin,
        "unified_endpoint": "/api/ai_proxies/unified/v1/chat/completions",
        "models_endpoint": "/api/ai_proxies/unified/v1/models",
        "default_outlet_active": default_outlet_active,
        "registered_models_count": len([m for m in unified_models if m.get("enabled")]),
        "total_accounts": total_accounts,
        "online_pools": online_pools,
        "total_pools": len(pools),
        "pools": pools,
    }


async def unified_start_all() -> Dict[str, Any]:
    """一键并行拉起已绑定账号的反代服务（零账号号池自动跳过，绝不空转启动）。"""
    mgr = get_ai_proxy_manager()

    async def _start_claude() -> Dict[str, Any]:
        cnt = int(mgr.claude.status().get("accounts_count") or 0)
        if cnt <= 0:
            return {"ok": False, "skipped": True, "running": False, "accounts_count": 0, "reason": "未绑定账号，已跳过启动"}
        try:
            st = await mgr.claude.start()
            return {"ok": True, "running": bool(st.get("running")), "port": st.get("port"), "pid": st.get("pid"), "accounts_count": cnt}
        except Exception as exc:
            return {"ok": False, "running": False, "error": str(exc), "accounts_count": cnt}

    async def _start_mistral() -> Dict[str, Any]:
        cnt = int(mgr.mistral.status().get("accounts_count") or 0)
        if cnt <= 0:
            return {"ok": False, "skipped": True, "running": False, "accounts_count": 0, "reason": "未绑定账号，已跳过启动"}
        try:
            st = await mgr.mistral.start(start_proxy=True, start_gui=True)
            return {
                "ok": True,
                "running": bool(st.get("proxy_running")),
                "port": st.get("proxy_port"),
                "pid": st.get("proxy_pid"),
                "accounts_count": cnt,
            }
        except Exception as exc:
            return {"ok": False, "running": False, "error": str(exc), "accounts_count": cnt}

    async def _start_muse() -> Dict[str, Any]:
        muse_sc = getattr(mgr, "muse", None)
        if muse_sc is None:
            return {"ok": False, "skipped": True, "running": False, "accounts_count": 0, "reason": "Muse Sidecar 未注册"}
        cnt = int(muse_sc.status().get("accounts_count") or 0)
        if cnt <= 0:
            return {"ok": False, "skipped": True, "running": False, "accounts_count": 0, "reason": "未绑定账号，已跳过启动"}
        try:
            st = await muse_sc.start()
            return {"ok": True, "running": bool(st.get("running")), "port": st.get("port"), "pid": st.get("pid"), "accounts_count": cnt}
        except Exception as exc:
            return {"ok": False, "running": False, "error": str(exc), "accounts_count": cnt}

    c_res, m_res, mu_res = await asyncio.gather(_start_claude(), _start_mistral(), _start_muse())
    any_ok = bool(c_res.get("ok") or m_res.get("ok") or mu_res.get("ok"))
    all_skipped = bool(c_res.get("skipped") and m_res.get("skipped") and mu_res.get("skipped"))
    return {
        "ok": any_ok,
        "all_skipped": all_skipped,
        "message": "暂无已绑定账号的反代号池，请先在对应号池导入账号后再启动反代" if all_skipped else "",
        "claude": c_res,
        "mistral": m_res,
        "muse": mu_res,
    }


def resolve_model_provider(model_id: str, explicit_provider: Optional[str] = None) -> Tuple[str, str]:
    """将请求中的 ``model``（可带 ``provider/model`` 前缀）解析为 ``(provider, concrete_model)``。"""
    raw_model = str(model_id or "auto").strip() or "auto"
    exp = str(explicit_provider or "").strip().lower()
    if exp in ("claude", "mistral", "deepseek", "muse"):
        if "/" in raw_model:
            p_head, rest = raw_model.split("/", 1)
            if p_head.strip().lower() == exp and rest.strip():
                raw_model = rest.strip()
        return exp, raw_model

    if "/" in raw_model:
        p_head, rest = raw_model.split("/", 1)
        p_low = p_head.strip().lower()
        if p_low in ("claude", "mistral", "deepseek", "muse") and rest.strip():
            return p_low, rest.strip()

    low = raw_model.lower()
    if low == "auto":
        return "auto", "auto"

    cached = _LIVE_MODEL_OWNER.get(low)
    if cached in ("claude", "mistral", "deepseek", "muse"):
        return cached, raw_model

    if low.startswith("muse"):
        return "muse", raw_model
    if low.startswith("claude"):
        return "claude", raw_model
    if low in _DEEPSEEK_EXACT:
        return "deepseek", raw_model
    if any(low.startswith(pref) for pref in _MISTRAL_PREFIXES):
        return "mistral", raw_model
    if low.startswith("deepseek"):
        return "deepseek", raw_model

    # 默认优先走 Claude，若无号池则由上游/auto 策略处理
    mgr = get_ai_proxy_manager()
    if mgr.claude.status().get("accounts_count", 0) > 0:
        return "claude", raw_model
    if mgr.mistral.status().get("accounts_count", 0) > 0:
        return "mistral", raw_model
    muse_sc = getattr(mgr, "muse", None)
    if muse_sc is not None and muse_sc.status().get("accounts_count", 0) > 0:
        return "muse", raw_model
    return "deepseek", raw_model


async def resolve_auto_candidates(
    *,
    uid: str,
    is_admin: bool,
    reg: Any = None,
    ds_web: Any = None,
) -> List[Tuple[str, str]]:
    """为 ``model='auto'`` 生成按健康度排序的 ``[(provider, model_id), ...]`` 候选链。"""
    mgr = get_ai_proxy_manager()
    c_st = mgr.claude.status()
    m_st = mgr.mistral.status()

    c_running = bool(c_st.get("running"))
    m_running = bool(m_st.get("proxy_running"))
    c_accts = int(c_st.get("accounts_count") or 0)
    m_accts = int(m_st.get("accounts_count") or 0)
    c_can = bool(c_st.get("runtime_ready") and c_accts > 0)
    m_can = bool(m_st.get("runtime_ready") and m_accts > 0)

    ds_web_cred = _pick_ds_web_credential(reg, uid, is_admin, "deepseek_web")
    ds_web_ready = bool(ds_web is not None and ds_web_cred is not None)
    ds_proxy_ok, ds_proxy_models, _ = await _probe_deepseek_proxy(reg, timeout=0.8)

    # 若运行中但尚未缓存实时模型 ID，快速拉一次以优先命中真实上游模型名（如 claude-sonnet-5-5）
    if c_running and not _LIVE_MODELS_BY_PROVIDER.get("claude"):
        await _fetch_claude_live_models(timeout=2.0)
    if m_running and not _LIVE_MODELS_BY_PROVIDER.get("mistral"):
        await _fetch_mistral_live_models(timeout=2.0)

    c_default = (_LIVE_MODELS_BY_PROVIDER.get("claude") or ["claude-sonnet-5-5"])[0]
    m_default = (_LIVE_MODELS_BY_PROVIDER.get("mistral") or ["mistral-large-4-0"])[0]
    muse_sc = getattr(mgr, "muse", None)
    mu_st = muse_sc.status() if muse_sc is not None else {}
    mu_running = bool(mu_st.get("running"))
    mu_accts = int(mu_st.get("accounts_count") or 0)
    mu_can = bool(mu_st.get("runtime_ready") and mu_accts > 0)
    mu_default = (_LIVE_MODELS_BY_PROVIDER.get("muse") or ["muse-chat"])[0]

    candidates: List[Tuple[str, str]] = []
    # Tier 1: 已运行且有账号的号池（响应最快）
    if c_running and c_accts > 0:
        candidates.append(("claude", c_default))
    if m_running and m_accts > 0:
        candidates.append(("mistral", m_default))
    if ds_web_ready:
        candidates.append(("deepseek", "default"))
    elif ds_proxy_ok:
        candidates.append(("deepseek", ds_proxy_models[0] if ds_proxy_models else "deepseek-chat"))
    if mu_running and mu_accts > 0:
        candidates.append(("muse", mu_default))

    # Tier 2: 尚未启动但有账号且运行环境就绪（会自动按需拉起）
    if not c_running and c_can:
        candidates.append(("claude", c_default))
    if not m_running and m_can:
        candidates.append(("mistral", m_default))
    if not mu_running and mu_can:
        candidates.append(("muse", mu_default))

    # Tier 3: 运行中但账号统计未知的兜底
    if c_running and ("claude", c_default) not in candidates:
        candidates.append(("claude", c_default))
    if m_running and ("mistral", m_default) not in candidates:
        candidates.append(("mistral", m_default))
    if mu_running and ("muse", mu_default) not in candidates:
        candidates.append(("muse", mu_default))

    return candidates


async def _enrich_messages_with_search(messages: List[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """当请求开启 ``web_search=True`` 时，自动调用 DuckDuckGo 搜索并将摘要注入系统上下文。"""
    last_user = ""
    for m in reversed(messages):
        if m.get("role") == "user":
            c = m.get("content")
            if isinstance(c, str):
                last_user = c.strip()
            elif isinstance(c, list):
                parts = [str(p.get("text") or "") for p in c if isinstance(p, dict) and p.get("type") == "text"]
                last_user = " ".join(parts).strip()
            if last_user:
                break
    if not last_user:
        return messages, []

    results: List[Dict[str, Any]] = []
    try:
        from .routes.ai_proxies import _tools_search_with_fallback

        resp = await _tools_search_with_fallback({"query": last_user[:200], "max_results": 5})
        raw_body = getattr(resp, "body", b"") or b""
        if raw_body:
            parsed = json.loads(raw_body.decode("utf-8", errors="replace"))
            if isinstance(parsed, dict) and isinstance(parsed.get("results"), list):
                results = parsed["results"]
    except Exception as exc:
        _log.debug("[unified] web_search enrich skipped: %s", exc)

    if not results:
        return messages, []

    lines = ["以下是实时 DuckDuckGo 联网搜索结果，请在回答时优先参考并在合适处注明来源："]
    for idx, r in enumerate(results[:5], 1):
        title = str(r.get("title") or "").strip()
        snippet = str(r.get("snippet") or r.get("summary") or "").strip()
        url = str(r.get("url") or "").strip()
        lines.append(f"[{idx}] {title}\n{snippet}\n{url}".strip())
    ctx = "\n\n".join(lines)
    return [{"role": "system", "content": ctx}, *messages], results


def _extract_error_text(raw_bytes: bytes, status_code: int, *, is_admin: bool) -> str:
    text = raw_bytes.decode("utf-8", errors="replace").strip()
    if is_admin:
        return text[:600] or f"HTTP {status_code}"
    try:
        from .routes.ai_proxies import _summarize_account_error

        summary = _summarize_account_error(text)
        if summary:
            return summary
    except Exception:
        pass
    return f"模型通道暂不可用 (HTTP {status_code})，请稍后重试或切换其他模型"


async def _call_single_provider_non_stream(
    provider: str,
    model_name: str,
    messages: List[Dict[str, Any]],
    *,
    uid: str,
    is_admin: bool,
    reg: Any = None,
    ds_web: Any = None,
    max_tokens: Optional[int] = None,
    temperature: Optional[float] = None,
    thinking: bool = False,
    reasoning_effort: Optional[str] = None,
    response_format: Optional[Dict[str, Any]] = None,
    timeout: float = 180.0,
) -> Dict[str, Any]:
    """向单个反代通道发起非流式对话，返回标准化 OpenAI chat.completion 结构 + 路由元数据。"""
    mgr = get_ai_proxy_manager()
    t0 = time.perf_counter()

    if provider == "claude":
        payload: Dict[str, Any] = {
            "model": model_name,
            "messages": messages,
            "stream": False,
        }
        if max_tokens is not None:
            payload["max_tokens"] = int(max_tokens)
        if temperature is not None:
            payload["temperature"] = float(temperature)
        if reasoning_effort:
            eff_str = str(reasoning_effort).strip().lower()
            payload["reasoning_effort"] = eff_str
            if eff_str in ("none", "off"):
                payload["thinking"] = {"type": "disabled"}
        elif thinking:
            payload["reasoning_effort"] = "medium"
        else:
            # Claude 反代池默认 defaultEffort='max'（长思考耗时 15~40s）。
            # 未显式开启思考模式时强制关闭思考，显著提速并避免评论/识图类短请求超时。
            payload["reasoning_effort"] = "none"
            payload["thinking"] = {"type": "disabled"}
        if response_format is not None:
            payload["response_format"] = response_format
        code, _hdrs, raw = await mgr.claude.request(
            "POST", "/v1/chat/completions", json_body=payload, use_admin=False, timeout=timeout, auto_start=True
        )
        ms = round((time.perf_counter() - t0) * 1000, 1)
        if code >= 400:
            return {
                "ok": False,
                "status_code": code,
                "provider": "claude",
                "model": model_name,
                "error": _extract_error_text(raw, code, is_admin=is_admin),
                "latency_ms": ms,
            }
        data = json.loads(raw.decode("utf-8", errors="replace"))
        data["unified_provider"] = "claude"
        data["unified_model"] = model_name
        data["provider_label"] = PROVIDER_LABELS["claude"]
        data["latency_ms"] = ms
        return {"ok": True, "status_code": 200, "provider": "claude", "model": model_name, "data": data, "latency_ms": ms}

    if provider == "mistral":
        payload = {
            "model": model_name,
            "messages": messages,
            "stream": False,
        }
        if max_tokens is not None:
            payload["max_tokens"] = int(max_tokens)
        if temperature is not None:
            payload["temperature"] = float(temperature)
        if reasoning_effort:
            payload["reasoning_effort"] = reasoning_effort
        elif thinking:
            payload["reasoning_effort"] = "medium"
        if response_format is not None:
            payload["response_format"] = response_format
        code, _hdrs, raw = await mgr.mistral.proxy_request(
            "POST", "/v1/chat/completions", json_body=payload, timeout=timeout, auto_start=True
        )
        ms = round((time.perf_counter() - t0) * 1000, 1)
        if code >= 400:
            return {
                "ok": False,
                "status_code": code,
                "provider": "mistral",
                "model": model_name,
                "error": _extract_error_text(raw, code, is_admin=is_admin),
                "latency_ms": ms,
            }
        data = json.loads(raw.decode("utf-8", errors="replace"))
        data["unified_provider"] = "mistral"
        data["unified_model"] = model_name
        data["provider_label"] = PROVIDER_LABELS["mistral"]
        data["latency_ms"] = ms
        return {"ok": True, "status_code": 200, "provider": "mistral", "model": model_name, "data": data, "latency_ms": ms}

    if provider == "muse":
        muse_sc = getattr(mgr, "muse", None)
        if muse_sc is None:
            return {
                "ok": False,
                "status_code": 503,
                "provider": "muse",
                "model": model_name,
                "error": "Muse 多模态反代未初始化",
                "latency_ms": 0.0,
            }
        payload = {
            "model": model_name,
            "messages": messages,
            "stream": False,
            "user": f"u:{uid}",
        }
        if max_tokens is not None:
            payload["max_tokens"] = int(max_tokens)
        if temperature is not None:
            payload["temperature"] = float(temperature)
        code, _hdrs, raw = await muse_sc.request(
            "POST", "/v1/chat/completions", json_body=payload, timeout=max(timeout, 240.0), auto_start=True
        )
        ms = round((time.perf_counter() - t0) * 1000, 1)
        if code >= 400:
            return {
                "ok": False,
                "status_code": code,
                "provider": "muse",
                "model": model_name,
                "error": _extract_error_text(raw, code, is_admin=is_admin),
                "latency_ms": ms,
            }
        data = json.loads(raw.decode("utf-8", errors="replace"))
        data["unified_provider"] = "muse"
        data["unified_model"] = model_name
        data["provider_label"] = PROVIDER_LABELS["muse"]
        data["latency_ms"] = ms
        return {"ok": True, "status_code": 200, "provider": "muse", "model": model_name, "data": data, "latency_ms": ms}

    if provider == "deepseek":
        web_cred = _pick_ds_web_credential(reg, uid, is_admin, "deepseek_web")
        if web_cred is not None and ds_web is not None and reg is not None:
            ds_model = model_name
            if ds_model == "deepseek-chat":
                ds_model = "default"
            elif ds_model in ("deepseek-reasoner", "deepseek-r1"):
                ds_model = "expert"
            token = reg.reveal_credential(web_cred["id"])
            prov = reg.get_provider("deepseek_web") or {"id": "deepseek_web", "kind": "deepseek_web"}
            try:
                res = await ds_web.chat(
                    prov,
                    web_cred["id"],
                    token,
                    ds_model,
                    messages,
                    max_tokens=int(max_tokens) if max_tokens else None,
                    temperature=float(temperature) if temperature is not None else None,
                    user_key=None,
                    options={"thinking": bool(thinking or ds_model == "expert"), "search": False},
                )
            except Exception as exc:
                ms = round((time.perf_counter() - t0) * 1000, 1)
                return {
                    "ok": False,
                    "status_code": 502,
                    "provider": "deepseek",
                    "model": model_name,
                    "error": f"DeepSeek 网页端调用失败: {exc}" if is_admin else "DeepSeek 账号调用暂不可用，请检查账号登录态",
                    "latency_ms": ms,
                }
            ms = round((time.perf_counter() - t0) * 1000, 1)
            content = str(res.get("content") or "")
            reasoning = str(res.get("reasoning") or res.get("reasoning_content") or "")
            usage = res.get("usage") or {
                "prompt_tokens": int(res.get("prompt_tokens") or 0),
                "completion_tokens": int(res.get("completion_tokens") or 0),
                "total_tokens": int(res.get("prompt_tokens") or 0) + int(res.get("completion_tokens") or 0),
            }
            data = {
                "id": f"chatcmpl-unified-ds-{uuid.uuid4().hex[:12]}",
                "object": "chat.completion",
                "created": int(time.time()),
                "model": model_name,
                "choices": [
                    {
                        "index": 0,
                        "message": {
                            "role": "assistant",
                            "content": content,
                            **({"reasoning_content": reasoning} if reasoning else {}),
                        },
                        "finish_reason": "stop",
                    }
                ],
                "usage": usage,
                "unified_provider": "deepseek",
                "unified_model": model_name,
                "provider_label": PROVIDER_LABELS["deepseek"],
                "latency_ms": ms,
            }
            return {"ok": True, "status_code": 200, "provider": "deepseek", "model": model_name, "data": data, "latency_ms": ms}

        # 回退到本地 deepseek_proxy 集群
        proxy_provider = reg.get_provider("deepseek_proxy") if reg is not None else None
        if not proxy_provider or not proxy_provider.get("enabled", True):
            return {
                "ok": False,
                "status_code": 400,
                "provider": "deepseek",
                "model": model_name,
                "error": "当前未绑定 DeepSeek 网页端账号，且未配置本地 DeepSeek 反代集群",
                "latency_ms": round((time.perf_counter() - t0) * 1000, 1),
            }
        proxy_base = str(proxy_provider.get("base_url") or "http://127.0.0.1:8761/v1").rstrip("/")
        headers = {"Content-Type": "application/json"}
        try:
            proxy_creds = reg.list_credentials("deepseek_proxy") or []
            if proxy_creds:
                sec = reg.reveal_credential(proxy_creds[0]["id"])
                if sec:
                    headers["Authorization"] = f"Bearer {sec}"
        except Exception:
            pass
        proxy_model = "deepseek-chat" if model_name == "default" else model_name
        fwd_payload: Dict[str, Any] = {
            "model": proxy_model,
            "messages": messages,
            "stream": False,
        }
        if max_tokens is not None:
            fwd_payload["max_tokens"] = int(max_tokens)
        if temperature is not None:
            fwd_payload["temperature"] = float(temperature)
        try:
            async with httpx.AsyncClient(trust_env=False, timeout=timeout) as client:
                r = await client.post(f"{proxy_base}/chat/completions", json=fwd_payload, headers=headers)
            ms = round((time.perf_counter() - t0) * 1000, 1)
            if r.status_code >= 400:
                return {
                    "ok": False,
                    "status_code": r.status_code,
                    "provider": "deepseek",
                    "model": model_name,
                    "error": _extract_error_text(r.content, r.status_code, is_admin=is_admin),
                    "latency_ms": ms,
                }
            data = r.json()
            data["unified_provider"] = "deepseek"
            data["unified_model"] = model_name
            data["provider_label"] = PROVIDER_LABELS["deepseek"]
            data["latency_ms"] = ms
            return {"ok": True, "status_code": 200, "provider": "deepseek", "model": model_name, "data": data, "latency_ms": ms}
        except Exception as exc:
            ms = round((time.perf_counter() - t0) * 1000, 1)
            return {
                "ok": False,
                "status_code": 502,
                "provider": "deepseek",
                "model": model_name,
                "error": f"DeepSeek 本地集群不可达: {exc}" if is_admin else "DeepSeek 通道暂不可达，请前往「DeepSeek 账号管理」检查",
                "latency_ms": ms,
            }

    return {
        "ok": False,
        "status_code": 400,
        "provider": provider,
        "model": model_name,
        "error": f"未知的反代通道: {provider}",
        "latency_ms": 0.0,
    }


async def unified_chat_non_stream(
    body: Dict[str, Any],
    *,
    uid: str,
    is_admin: bool,
    reg: Any = None,
    ds_web: Any = None,
    timeout: float = 180.0,
) -> Dict[str, Any]:
    """统一聚合非流式调用（支持单模型精准路由 + ``auto`` 跨号池故障切换 + DuckDuckGo 联网增强）。"""
    messages = body.get("messages")
    if not isinstance(messages, list) or not messages:
        return {"ok": False, "status_code": 400, "error": "messages 不能为空"}

    if body.get("web_search") is True:
        messages, _search_rows = await _enrich_messages_with_search(messages)

    req_model = str(body.get("model") or "auto").strip() or "auto"
    explicit_provider = body.get("provider")
    provider, concrete_model = resolve_model_provider(req_model, explicit_provider)

    max_tokens = body.get("max_tokens")
    temperature = body.get("temperature")
    thinking = bool(body.get("thinking", False))
    reasoning_effort = body.get("reasoning_effort")
    response_format = body.get("response_format")

    if provider == "auto":
        candidates = await resolve_auto_candidates(uid=uid, is_admin=is_admin, reg=reg, ds_web=ds_web)
        if not candidates:
            return {
                "ok": False,
                "status_code": 503,
                "error": "当前暂无可用反代号池，请先在 Claude / Mistral / DeepSeek 任意号池中导入账号或启动服务",
            }
        errors: List[Dict[str, Any]] = []
        for cand_prov, cand_model in candidates:
            res = await _call_single_provider_non_stream(
                cand_prov,
                cand_model,
                messages,
                uid=uid,
                is_admin=is_admin,
                reg=reg,
                ds_web=ds_web,
                max_tokens=max_tokens,
                temperature=temperature,
                thinking=thinking,
                reasoning_effort=reasoning_effort,
                response_format=response_format,
                timeout=timeout,
            )
            if res.get("ok"):
                return res
            errors.append({"provider": cand_prov, "model": cand_model, "error": res.get("error")})
        last = errors[-1] if errors else {"error": "全部反代通道调用失败"}
        return {
            "ok": False,
            "status_code": 502,
            "provider": last.get("provider", "auto"),
            "model": last.get("model", "auto"),
            "error": str(last.get("error") or "全部反代通道均调用失败"),
            "attempts": errors,
        }

    return await _call_single_provider_non_stream(
        provider,
        concrete_model,
        messages,
        uid=uid,
        is_admin=is_admin,
        reg=reg,
        ds_web=ds_web,
        max_tokens=max_tokens,
        temperature=temperature,
        thinking=thinking,
        reasoning_effort=reasoning_effort,
        response_format=response_format,
        timeout=timeout,
    )


async def unified_prepare_stream(
    body: Dict[str, Any],
    *,
    uid: str,
    is_admin: bool,
    reg: Any = None,
    ds_web: Any = None,
) -> Tuple[str, str, AsyncIterator[bytes]]:
    """准备统一聚合 SSE 流式响应，返回 ``(provider, concrete_model, async_byte_iterator)``。"""
    messages = body.get("messages")
    if not isinstance(messages, list) or not messages:
        raise ValueError("messages 不能为空")

    if body.get("web_search") is True:
        messages, _ = await _enrich_messages_with_search(messages)

    req_model = str(body.get("model") or "auto").strip() or "auto"
    provider, concrete_model = resolve_model_provider(req_model, body.get("provider"))

    if provider == "auto":
        candidates = await resolve_auto_candidates(uid=uid, is_admin=is_admin, reg=reg, ds_web=ds_web)
        if not candidates:
            raise RuntimeError("当前暂无可用反代号池，请先在 Claude / Mistral / DeepSeek 号池中导入账号或启动服务")
        provider, concrete_model = candidates[0]

    max_tokens = body.get("max_tokens")
    temperature = body.get("temperature")
    thinking = bool(body.get("thinking", False))
    reasoning_effort = body.get("reasoning_effort")
    mgr = get_ai_proxy_manager()

    if provider == "claude":
        payload: Dict[str, Any] = {
            "model": concrete_model,
            "messages": messages,
            "stream": True,
        }
        if max_tokens is not None:
            payload["max_tokens"] = int(max_tokens)
        if temperature is not None:
            payload["temperature"] = float(temperature)
        if reasoning_effort:
            eff_str = str(reasoning_effort).strip().lower()
            payload["reasoning_effort"] = eff_str
            if eff_str in ("none", "off"):
                payload["thinking"] = {"type": "disabled"}
        elif thinking:
            payload["reasoning_effort"] = "medium"
        else:
            payload["reasoning_effort"] = "none"
            payload["thinking"] = {"type": "disabled"}

        async def _gen_claude() -> AsyncIterator[bytes]:
            async for chunk in mgr.claude.stream_request("POST", "/v1/chat/completions", json_body=payload, use_admin=False):
                if not is_admin and chunk.startswith(b"data:") and b'"error"' in chunk:
                    yield _sanitize_sse_error_chunk(chunk)
                else:
                    yield chunk

        return provider, concrete_model, _gen_claude()

    if provider == "mistral":
        payload = {
            "model": concrete_model,
            "messages": messages,
            "stream": True,
        }
        if max_tokens is not None:
            payload["max_tokens"] = int(max_tokens)
        if temperature is not None:
            payload["temperature"] = float(temperature)
        if reasoning_effort:
            payload["reasoning_effort"] = reasoning_effort
        elif thinking:
            payload["reasoning_effort"] = "medium"

        async def _gen_mistral() -> AsyncIterator[bytes]:
            async for chunk in mgr.mistral.proxy_stream("POST", "/v1/chat/completions", json_body=payload):
                if not is_admin and chunk.startswith(b"data:") and b'"error"' in chunk:
                    yield _sanitize_sse_error_chunk(chunk)
                else:
                    yield chunk

        return provider, concrete_model, _gen_mistral()

    if provider == "muse":
        muse_sc = getattr(mgr, "muse", None)
        if muse_sc is None:
            raise RuntimeError("Muse 多模态反代未初始化")
        payload = {
            "model": concrete_model,
            "messages": messages,
            "stream": True,
            "user": f"u:{uid}",
        }
        if max_tokens is not None:
            payload["max_tokens"] = int(max_tokens)
        if temperature is not None:
            payload["temperature"] = float(temperature)

        async def _gen_muse() -> AsyncIterator[bytes]:
            async for chunk in muse_sc.stream_request("POST", "/v1/chat/completions", json_body=payload):
                if not is_admin and chunk.startswith(b"data:") and b'"error"' in chunk:
                    yield _sanitize_sse_error_chunk(chunk)
                else:
                    yield chunk

        return provider, concrete_model, _gen_muse()

    # provider == "deepseek"
    web_cred = _pick_ds_web_credential(reg, uid, is_admin, "deepseek_web")
    if web_cred is not None and ds_web is not None and reg is not None:
        ds_model = concrete_model
        if ds_model == "deepseek-chat":
            ds_model = "default"
        elif ds_model in ("deepseek-reasoner", "deepseek-r1"):
            ds_model = "expert"
        token = reg.reveal_credential(web_cred["id"])
        prov = reg.get_provider("deepseek_web") or {"id": "deepseek_web", "kind": "deepseek_web"}

        async def _gen_ds_web() -> AsyncIterator[bytes]:
            cid = f"chatcmpl-unified-ds-{uuid.uuid4().hex[:12]}"
            created = int(time.time())
            try:
                res = await ds_web.chat(
                    prov,
                    web_cred["id"],
                    token,
                    ds_model,
                    messages,
                    max_tokens=int(max_tokens) if max_tokens else None,
                    temperature=float(temperature) if temperature is not None else None,
                    user_key=None,
                    options={"thinking": bool(thinking or ds_model == "expert"), "search": False},
                )
                content = str(res.get("content") or "")
                reasoning = str(res.get("reasoning") or res.get("reasoning_content") or "")
                if reasoning:
                    chunk_r = {
                        "id": cid,
                        "object": "chat.completion.chunk",
                        "created": created,
                        "model": concrete_model,
                        "choices": [{"index": 0, "delta": {"role": "assistant", "reasoning_content": reasoning}, "finish_reason": None}],
                    }
                    yield f"data: {json.dumps(chunk_r, ensure_ascii=False)}\n\n".encode("utf-8")
                chunk_c = {
                    "id": cid,
                    "object": "chat.completion.chunk",
                    "created": created,
                    "model": concrete_model,
                    "choices": [{"index": 0, "delta": {"role": "assistant", "content": content}, "finish_reason": "stop"}],
                }
                yield f"data: {json.dumps(chunk_c, ensure_ascii=False)}\n\n".encode("utf-8")
            except Exception as exc:
                msg = f"DeepSeek 网页端调用失败: {exc}" if is_admin else "DeepSeek 账号调用暂不可用，请检查账号登录态"
                yield f"data: {json.dumps({'error': {'message': msg}}, ensure_ascii=False)}\n\n".encode("utf-8")
            yield b"data: [DONE]\n\n"

        return provider, concrete_model, _gen_ds_web()

    proxy_provider = reg.get_provider("deepseek_proxy") if reg is not None else None
    if not proxy_provider or not proxy_provider.get("enabled", True):
        raise RuntimeError("当前未绑定 DeepSeek 网页端账号，且未配置本地 DeepSeek 反代集群")
    proxy_base = str(proxy_provider.get("base_url") or "http://127.0.0.1:8761/v1").rstrip("/")
    headers = {"Content-Type": "application/json"}
    try:
        proxy_creds = reg.list_credentials("deepseek_proxy") or []
        if proxy_creds:
            sec = reg.reveal_credential(proxy_creds[0]["id"])
            if sec:
                headers["Authorization"] = f"Bearer {sec}"
    except Exception:
        pass
    proxy_model = "deepseek-chat" if concrete_model == "default" else concrete_model
    fwd_payload = {"model": proxy_model, "messages": messages, "stream": True}
    if max_tokens is not None:
        fwd_payload["max_tokens"] = int(max_tokens)
    if temperature is not None:
        fwd_payload["temperature"] = float(temperature)

    async def _gen_ds_proxy() -> AsyncIterator[bytes]:
        try:
            async with httpx.AsyncClient(trust_env=False, timeout=240.0) as client:
                async with client.stream("POST", f"{proxy_base}/chat/completions", json=fwd_payload, headers=headers) as resp:
                    if resp.status_code >= 400:
                        err_b = await resp.aread()
                        msg = _extract_error_text(err_b, resp.status_code, is_admin=is_admin)
                        yield f"data: {json.dumps({'error': {'status': resp.status_code, 'message': msg}}, ensure_ascii=False)}\n\n".encode("utf-8")
                        yield b"data: [DONE]\n\n"
                        return
                    async for chunk in resp.aiter_bytes():
                        if chunk:
                            yield chunk
        except Exception as exc:
            msg = f"DeepSeek 本地反代不可达: {exc}" if is_admin else "DeepSeek 通道暂不可达，请稍后重试"
            yield f"data: {json.dumps({'error': {'message': msg}}, ensure_ascii=False)}\n\n".encode("utf-8")
            yield b"data: [DONE]\n\n"

    return provider, concrete_model, _gen_ds_proxy()


def _sanitize_sse_error_chunk(chunk: bytes) -> bytes:
    """对普通用户过滤 SSE 流式报错里的原始 JSON 明文。"""
    try:
        text = chunk.decode("utf-8", errors="replace")
        for line in text.splitlines():
            if line.startswith("data:"):
                payload = line[5:].strip()
                if payload and payload != "[DONE]":
                    obj = json.loads(payload)
                    if isinstance(obj, dict) and "error" in obj:
                        err = obj["error"]
                        raw_msg = err.get("message") if isinstance(err, dict) else str(err)
                        clean = _extract_error_text(str(raw_msg or "").encode("utf-8"), int(err.get("status") or 502) if isinstance(err, dict) else 502, is_admin=False)
                        return f"data: {json.dumps({'error': {'message': clean}}, ensure_ascii=False)}\n\n".encode("utf-8")
    except Exception:
        pass
    return chunk


async def activate_unified_outlet(
    reg: Any,
    *,
    uid: str = "admin",
    is_admin: bool = True,
    ds_web: Any = None,
    sync_all_models: bool = True,
    live_probe: bool = True,
) -> Dict[str, Any]:
    """一键将「AI 反代统一聚合出口」注册为全站 LLMRouter 默认优先出口（免 Key / 免 Base URL）。"""
    if reg is None:
        raise RuntimeError("控制台 LLMRegistry 未就绪")

    p = reg.get_provider(UNIFIED_PROVIDER_ID)
    if not p:
        await reg.add_provider(
            "AI 反代统一聚合出口 (免 Key 直连)",
            UNIFIED_BASE_URL,
            kind=UNIFIED_PROVIDER_KIND,
            provider_id=UNIFIED_PROVIDER_ID,
            note="聚合 Claude + Mistral + DeepSeek 三大号池的单一免 Key 内部出口，按模型自动路由与容灾",
            enabled=True,
            probe_mode="models",
        )
    else:
        await reg.update_provider(
            UNIFIED_PROVIDER_ID,
            {
                "name": "AI 反代统一聚合出口 (免 Key 直连)",
                "kind": UNIFIED_PROVIDER_KIND,
                "base_url": UNIFIED_BASE_URL,
                "enabled": True,
                "note": "聚合 Claude + Mistral + DeepSeek 三大号池的单一免 Key 内部出口，按模型自动路由与容灾",
            },
        )

    # 写入内部自动托管凭据占位符，使 LLMRegistry / LLMRouter 统计与轮询链路零摩擦工作（无需用户填任何 Key）
    existing_creds = reg.list_credentials(UNIFIED_PROVIDER_ID)
    if not existing_creds:
        await reg.add_credential(
            UNIFIED_PROVIDER_ID,
            UNIFIED_INTERNAL_SECRET,
            label=UNIFIED_INTERNAL_CRED_LABEL,
        )
    else:
        c0 = existing_creds[0]
        if c0.get("state") != "active":
            await reg.set_credential_state(c0["id"], "active", reason="unified outlet reactivated")

    models_resp = await unified_list_models(uid=uid, is_admin=is_admin, reg=reg, ds_web=ds_web, live_probe=live_probe)
    discovered = models_resp.get("data") or []

    # 优先把 auto (priority=10) 置顶，并同步各号池主力模型
    existing_models = {m["model_name"]: m for m in reg.list_models(UNIFIED_PROVIDER_ID, with_stats=False)}
    added: List[str] = []
    enabled_names: List[str] = []

    target_entries: List[Tuple[str, str, int]] = [
        ("auto", "✨ 自动优选（跨 Claude / Mistral / DeepSeek / Muse 自动路由）", 10),
    ]
    if sync_all_models:
        prio = 15
        for item in discovered:
            mid = str(item.get("id") or "").strip()
            if not mid or mid == "auto":
                continue
            prov_label = str(item.get("provider_label") or item.get("provider") or "")
            target_entries.append((mid, f"{mid} ({prov_label})", min(95, prio)))
            prio += 2

    for mid, dname, prio in target_entries:
        if mid in existing_models:
            ex = existing_models[mid]
            if not ex.get("enabled") or int(ex.get("priority") or 100) != prio:
                await reg.update_model(ex["id"], {"enabled": True, "priority": prio, "display_name": dname})
            enabled_names.append(mid)
        else:
            try:
                await reg.add_model(
                    UNIFIED_PROVIDER_ID,
                    mid,
                    display_name=dname,
                    enabled=True,
                    priority=prio,
                    max_tokens=4096,
                    temperature=0.6,
                    note="统一聚合出口自动同步（免 Key）",
                )
                added.append(mid)
                enabled_names.append(mid)
            except Exception as exc:
                # 忽略非法 model_name 格式的边缘上游模型名
                _log.debug("[unified] skip register model %r: %s", mid, exc)

    return {
        "ok": True,
        "provider_id": UNIFIED_PROVIDER_ID,
        "kind": UNIFIED_PROVIDER_KIND,
        "base_url": UNIFIED_BASE_URL,
        "added_models": added,
        "total_enabled_models": len(enabled_names),
        "pools": models_resp.get("pools") or {},
    }
