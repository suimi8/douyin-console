"""LLM 供应商/模型/凭据路由中心与 DeepSeek 网页端适配路由（从 console.api 抽出）。"""
from __future__ import annotations

import asyncio
import os
from typing import Any, Dict, List, Optional, Tuple

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

router = APIRouter()


def _h():
    """Run-time host module lookup so monkeypatch on console.api stays effective."""
    from .. import api as _api
    return _api

__all__ = [
    "_ensure_default_deepseek_proxy",
    "_lreg",
    "_llm_crypto_status",
    "_lrt",
    "_llm_probe_loop",
    "LlmProviderIn",
    "LlmModelIn",
    "LlmKeyIn",
    "LlmRevealIn",
    "LlmChatIn",
    "_filter_llm_credentials_for_user",
    "_assert_llm_key_owner",
    "llm_providers",
    "llm_add_provider",
    "llm_update_provider",
    "llm_delete_provider",
    "llm_add_model",
    "llm_update_model",
    "llm_delete_model",
    "llm_add_key",
    "llm_keys",
    "llm_reveal_key",
    "llm_delete_key",
    "llm_set_key_state",
    "llm_probe_key",
    "llm_probe_provider",
    "llm_probe_all",
    "llm_chain",
    "llm_health",
    "llm_clear_probe_log",
    "_CTX_CHAR_LIMIT",
    "_scan_messages",
    "_guard_messages",
    "llm_chat",
    "llm_chat_json",
    "DEEPSEEK_BASE",
    "DEEPSEEK_MODELS",
    "_ds_provider",
    "_ds_ensure_provider",
    "_ds_ensure_models",
    "DeepSeekTokenIn",
    "DeepSeekLoginIn",
    "DeepSeekModelsIn",
    "DeepSeekSmsIn",
    "DeepSeekSmsLoginIn",
    "deepseek_sms_send",
    "deepseek_sms_login",
    "deepseek_status",
    "deepseek_add_token",
    "deepseek_login",
    "deepseek_fetch_models",
    "deepseek_sessions",
    "deepseek_session_delete",
]

async def _ensure_default_deepseek_proxy(reg) -> None:
    """按显式环境变量自动注册本地 DeepSeek 反向代理模型，同时清理无租户归属的历史个人 DeepSeek 凭据。"""
    import logging
    logger = logging.getLogger("console.llm_proxy")
    try:
        proxy_url = (os.environ.get("DY_LOCAL_DEEPSEEK_PROXY_URL") or "").strip()
        proxy_key = (os.environ.get("DY_LOCAL_DEEPSEEK_PROXY_KEY") or "").strip()
        if proxy_url and proxy_key:
            pid = "deepseek_proxy"
            p = reg.get_provider(pid)
            if not p:
                await reg.add_provider(
                    "DeepSeek 反代模型",
                    proxy_url,
                    kind="openai_compatible",
                    provider_id=pid,
                    note="宿主机本地 DeepSeek 反向代理服务",
                    enabled=True,
                    probe_mode="chat",
                )
                logger.info("[llm] registered provider deepseek_proxy")

            # 确保模型 deepseek-chat, expert
            have_models = {m["model_name"] for m in reg.list_models(pid, with_stats=False)}
            if "deepseek-chat" not in have_models:
                await reg.add_model(
                    pid, "deepseek-chat",
                    display_name="DeepSeek Chat (反代)",
                    enabled=True, priority=100, max_tokens=4096,
                    temperature=0.6, note="反代主模型 (支持流式/推理)"
                )
            if "expert" not in have_models:
                await reg.add_model(
                    pid, "expert",
                    display_name="DeepSeek 深度思考 (反代)",
                    enabled=True, priority=90, max_tokens=4096,
                    temperature=0.6, note="反代深度思考 (R1/expert)"
                )

            creds = reg.list_credentials(pid)
            has_default = any(c.get("label") == "DeepSeek-Proxy-Key" for c in creds)
            if not has_default:
                await reg.add_credential(pid, proxy_key, label="DeepSeek-Proxy-Key")
                logger.info("[llm] added active credential for deepseek_proxy")

        # 关键要求：不要默认使用管理员的个人 DeepSeek 账号，仅清理无租户归属前缀 ([u:...) 的遗留个人凭据
        ds_web_creds = reg.list_credentials("deepseek_web")
        for c in ds_web_creds:
            lbl = str(c.get("label") or "")
            if lbl.startswith("[u:"):
                continue
            try:
                await reg.delete_credential(c["id"])
                logger.info("[llm] removed legacy personal deepseek credential: %s", c.get("id"))
            except Exception:
                pass
    except Exception as exc:
        logger.warning("[llm] _ensure_default_deepseek_proxy failed: %s", exc)



def _lreg() -> Any:
    return _h()._state.get("llm_reg")


def _llm_crypto_status() -> Dict[str, Any]:
    try:
        from ..cryptobox import default_key_path, get_box
        box = get_box(default_key_path())
        algo = box.algo
        return {"algo": algo() if callable(algo) else algo,
                "key_path": getattr(box, "key_path", None)}
    except Exception as e:
        return {"error": str(e)[:120]}


def _lrt() -> Any:
    return _h()._state.get("llm_router")


async def _llm_probe_loop(reg: Any, rt: Any) -> None:
    """后台周期测活: 到点的 provider/key 自动探测 (含被禁用的)。"""
    while True:
        try:
            await asyncio.sleep(30)
            tick = int((_h()._state.get("settings") or {}).get(
                "ai.probe_tick_s", 30) or 30)
            if tick != 30:
                await asyncio.sleep(max(0, tick - 30))
            await rt.probe_all_due()
        except asyncio.CancelledError:
            return
        except Exception:
            await asyncio.sleep(30)


class LlmProviderIn(BaseModel):
    name: str
    base_url: str
    kind: str = "openai_compatible"
    headers: Optional[Dict[str, str]] = None
    probe_interval_s: int = 300
    probe_timeout_s: int = 15
    probe_mode: str = "auto"


class LlmModelIn(BaseModel):
    model_name: str
    display_name: Optional[str] = None
    enabled: bool = False
    priority: int = 100
    max_tokens: int = 2048
    temperature: float = 0.3


class LlmKeyIn(BaseModel):
    secret: str
    label: Optional[str] = None
    probe_interval_s: Optional[int] = None


class LlmRevealIn(BaseModel):
    confirm_tail: str


class LlmChatIn(BaseModel):
    messages: List[Dict[str, str]]
    only_model_ids: Optional[List[str]] = None
    max_tokens: Optional[int] = None
    temperature: Optional[float] = None
    mode: Optional[str] = None          # serial | parallel, 覆盖全局


def _filter_llm_credentials_for_user(
    creds: List[Dict[str, Any]], request: Request
) -> List[Dict[str, Any]]:
    """HIGH-02: 普通用户仅可见自己命名空间 `[u:<uid>]` 下的 LLM 凭据。"""
    u = _h()._current_user(request)
    if (u or {}).get("role") == "admin":
        return creds
    uid = str((u or {}).get("id") or "").strip()
    if not uid or (u or {}).get("role") == "anonymous":
        return []
    prefix = f"[u:{uid}]"
    return [c for c in creds if str((c or {}).get("label") or "").startswith(prefix)]


def _assert_llm_key_owner(reg: Any, cid: str, request: Request, *, action: str = "操作") -> Dict[str, Any]:
    """HIGH-02: 校验当前用户有权操作指定 LLM 凭据（管理员或 `[u:<uid>]` 归属者）。"""
    row = reg.get_credential(cid)
    if not row:
        raise HTTPException(status_code=404, detail="凭据不存在")
    u = _h()._current_user(request)
    if (u or {}).get("role") == "admin":
        return row
    uid = str((u or {}).get("id") or "").strip()
    if not uid or (u or {}).get("role") == "anonymous":
        raise HTTPException(status_code=401, detail="需要登录")
    lbl = str(row.get("label") or "")
    if not lbl.startswith(f"[u:{uid}]"):
        raise HTTPException(status_code=403, detail=f"无权{action}其他租户的凭据")
    return row


@router.get("/api/llm/providers")
def llm_providers(request: Request) -> Dict[str, Any]:
    """provider + 模型 + 账号池总览。凭据只返回掩码, 永不返回密文。"""
    reg = _h()._lreg()
    if not reg:
        raise HTTPException(status_code=409, detail="LLM registry 未初始化")
    providers = reg.list_providers()
    models: List[Dict[str, Any]] = []
    for p in providers:
        for m in reg.list_models(p["id"], with_stats=True):
            m = dict(m)
            m["provider_name"] = p["name"]
            models.append(m)
    creds = _filter_llm_credentials_for_user(reg.list_all_credentials(), request)
    return {"providers": providers,
            "models": models,
            "credentials": creds,
            "chain": reg.chain_preview(),
            "stats": reg.stats()}


@router.post("/api/llm/providers")
async def llm_add_provider(b: LlmProviderIn, request: Request) -> Dict[str, Any]:
    # SEC-12: LLM 供应商增删改必须管理员权限
    _h()._require_admin(request)
    reg = _h()._lreg()
    if not reg:
        raise HTTPException(status_code=409, detail="LLM registry 未初始化")
    try:
        return await reg.add_provider(b.name, b.base_url, b.kind, b.headers,
                                      b.probe_interval_s, b.probe_timeout_s,
                                      b.probe_mode)
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.patch("/api/llm/providers/{pid}")
async def llm_update_provider(pid: str, b: Dict[str, Any], request: Request) -> Dict[str, Any]:
    _h()._require_admin(request)
    reg = _h()._lreg()
    if not reg:
        raise HTTPException(status_code=409, detail="LLM registry 未初始化")
    try:
        return await reg.update_provider(pid, b)
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.delete("/api/llm/providers/{pid}")
async def llm_delete_provider(pid: str, request: Request) -> Dict[str, Any]:
    _h()._require_admin(request)
    reg = _h()._lreg()
    if not reg:
        raise HTTPException(status_code=409, detail="LLM registry 未初始化")
    try:
        return await reg.delete_provider(pid)
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/api/llm/providers/{pid}/models")
async def llm_add_model(pid: str, b: LlmModelIn, request: Request) -> Dict[str, Any]:
    _h()._require_admin(request)
    reg = _h()._lreg()
    if not reg:
        raise HTTPException(status_code=409, detail="LLM registry 未初始化")
    try:
        return await reg.add_model(pid, b.model_name, b.display_name,
                                   b.enabled, b.priority, b.max_tokens,
                                   b.temperature)
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.patch("/api/llm/models/{mid}")
async def llm_update_model(mid: str, b: Dict[str, Any], request: Request) -> Dict[str, Any]:
    """选中/取消选中。系统永不自动改写 enabled。"""
    _h()._require_admin(request)
    reg = _h()._lreg()
    if not reg:
        raise HTTPException(status_code=409, detail="LLM registry 未初始化")
    try:
        return await reg.update_model(mid, b)
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.delete("/api/llm/models/{mid}")
async def llm_delete_model(mid: str, request: Request) -> Dict[str, Any]:
    _h()._require_admin(request)
    reg = _h()._lreg()
    if not reg:
        raise HTTPException(status_code=409, detail="LLM registry 未初始化")
    return await reg.delete_model(mid)


@router.post("/api/llm/providers/{pid}/keys")
async def llm_add_key(pid: str, b: LlmKeyIn) -> Dict[str, Any]:
    """导入 API Key -> 加密存储。响应永不含明文。"""
    reg = _h()._lreg()
    if not reg:
        raise HTTPException(status_code=409, detail="LLM registry 未初始化")
    try:
        row = await reg.add_credential(pid, b.secret, label=(b.label or ""),
                                       probe_interval_s=b.probe_interval_s)
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))
    await _h()._store().log_event("llm.key_added",
                             {"id": row.get("id"), "provider": pid,
                              "label": b.label,
                              "masked": row.get("secret_masked")})
    return row


@router.get("/api/llm/keys")
def llm_keys(request: Request, provider_id: Optional[str] = None) -> Dict[str, Any]:
    reg = _h()._lreg()
    if not reg:
        raise HTTPException(status_code=409, detail="LLM registry 未初始化")
    creds = (reg.list_credentials(provider_id)
             if provider_id else reg.list_all_credentials())
    return {"credentials": _filter_llm_credentials_for_user(creds, request),
            "crypto": _llm_crypto_status()}


@router.post("/api/llm/keys/{cid}/reveal")
async def llm_reveal_key(cid: str, b: LlmRevealIn,
                         request: Request) -> Dict[str, Any]:
    """点选查看全文: 需提供正确的后4位。返回前写审计日志。

    租户隔离: 与下方 delete 端点同规则 —— 只有管理员可查看任意凭据;
    普通租户只能查看自己命名空间(`[u:<uid>]`)下的凭据。
    """
    reg = _h()._lreg()
    if not reg:
        raise HTTPException(status_code=409, detail="LLM registry 未初始化")
    row = _assert_llm_key_owner(reg, cid, request, action="查看")
    if not b.confirm_tail or b.confirm_tail != row["secret_tail"]:
        raise HTTPException(status_code=400, detail="后4位校验失败")
    try:
        plain = reg.reveal_credential(cid)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
    try:
        await _h()._store().log_event("llm.key_revealed",
                                 {"id": cid, "label": row.get("label"),
                                  "masked": row.get("secret_masked")})
    except Exception:
        pass
    return {"id": cid, "label": row.get("label"), "secret": plain,
            "masked": row["secret_masked"]}


@router.delete("/api/llm/keys/{cid}")
async def llm_delete_key(cid: str, request: Request) -> Dict[str, Any]:
    reg = _h()._lreg()
    if not reg:
        raise HTTPException(status_code=409, detail="LLM registry 未初始化")
    _assert_llm_key_owner(reg, cid, request)
    return await reg.delete_credential(cid)


@router.post("/api/llm/keys/{cid}/state")
async def llm_set_key_state(cid: str, b: Dict[str, Any], request: Request) -> Dict[str, Any]:
    reg = _h()._lreg()
    if not reg:
        raise HTTPException(status_code=409, detail="LLM registry 未初始化")
    _assert_llm_key_owner(reg, cid, request)
    st = b.get("state")
    if st not in ("active", "cooldown", "revoked"):
        raise HTTPException(status_code=400, detail="state 非法")
    return await reg.set_credential_state(cid, st, b.get("reason"))


@router.post("/api/llm/keys/{cid}/probe")
async def llm_probe_key(cid: str, request: Request) -> Dict[str, Any]:
    rt = _h()._lrt()
    if not rt:
        raise HTTPException(status_code=409, detail="router 未初始化")
    reg = _h()._lreg()
    if not reg:
        raise HTTPException(status_code=409, detail="LLM registry 未初始化")
    row = _assert_llm_key_owner(reg, cid, request)
    return await rt.probe_credential(row["provider_id"], cid)


@router.post("/api/llm/providers/{pid}/probe")
async def llm_probe_provider(pid: str, request: Request, deep: bool = False) -> Dict[str, Any]:
    _h()._require_admin(request)
    rt = _h()._lrt()
    if not rt:
        raise HTTPException(status_code=409, detail="router 未初始化")
    return await rt.probe_provider(pid, deep=deep)


@router.post("/api/llm/probe_all")
async def llm_probe_all(request: Request) -> Dict[str, Any]:
    _h()._require_admin(request)
    rt = _h()._lrt()
    if not rt:
        raise HTTPException(status_code=409, detail="router 未初始化")
    return await rt.probe_all_due()


@router.get("/api/llm/chain")
def llm_chain(request: Request) -> Dict[str, Any]:
    _h()._require_admin(request)
    reg = _h()._lreg()
    if not reg:
        raise HTTPException(status_code=409, detail="LLM registry 未初始化")
    return {"chain": reg.resolve_chain(None),
            "preview": reg.chain_preview(),
            "mode": (_h()._lrt().failover_mode if _h()._lrt() else "serial")}


@router.get("/api/llm/health")
def llm_health(request: Request) -> Dict[str, Any]:
    _h()._require_admin(request)
    rt = _h()._lrt()
    reg = _h()._lreg()
    if not rt:
        raise HTTPException(status_code=409, detail="router 未初始化")
    return {"stats": rt.stats, "mode": rt.failover_mode,
            "registry": reg.stats(),
            "crypto": _llm_crypto_status(),
            "probe_log": reg.probe_log(20)}


@router.delete("/api/llm/probe_log")
async def llm_clear_probe_log(request: Request) -> Dict[str, Any]:
    _h()._require_admin(request)
    reg = _h()._lreg()
    if not reg:
        raise HTTPException(status_code=409, detail="LLM registry 未初始化")
    out = await reg.delete_probe_log()
    return {"ok": True, **(out or {})}


_CTX_CHAR_LIMIT = 4000


def _scan_messages(messages: List[Dict[str, str]]) -> Tuple[Tuple[str, ...], int]:
    """入参闸门: 只扫 ``user``/``assistant`` 正文, 跳过 ``system`` 人设。

    返回 ``(命中凭据字段名, 总字符数)``。日志只记字段名与各条 ``len``,
    禁记正文 (任何一行 content 都不落日志)。
    """
    import logging

    parts: List[str] = []
    lens: List[int] = []
    total_chars = 0
    for m in messages or []:
        if not isinstance(m, dict):
            continue
        if str(m.get("role") or "") not in ("user", "assistant"):
            continue
        text = str(m.get("content") or "")
        lens.append(len(text))
        total_chars += len(text)
        parts.append(text)
    fields = _h().scan_credentials("\n".join(parts))
    if fields:
        logging.getLogger(__name__).warning(
            "llm_gate_blocked_credentials fields=%s lens=%s",
            list(fields), lens)
    if total_chars > _CTX_CHAR_LIMIT:
        logging.getLogger(__name__).warning(
            "llm_gate_blocked_context total_chars=%d lens=%s",
            total_chars, lens)
    return fields, total_chars


def _guard_messages(messages: List[Dict[str, str]]) -> None:
    """命中凭据或超长上下文即 400, 且发生在任何上游调用之前。"""
    fields, total_chars = _scan_messages(messages)
    if fields:
        raise HTTPException(status_code=400, detail={
            "error": "messages 含凭据字段，已拒绝外发",
            "fields": list(fields)})
    if total_chars > _CTX_CHAR_LIMIT:
        raise HTTPException(status_code=400, detail={
            "error": "context_too_large", "total_chars": total_chars})



@router.post("/api/llm/chat")
async def llm_chat(b: LlmChatIn) -> Dict[str, Any]:
    """多模型兜底调用。全部失败 -> 503 明确报错 (用户选择)。"""
    rt = _h()._lrt()
    if not rt:
        raise HTTPException(status_code=409, detail="router 未初始化")
    _guard_messages(b.messages)
    sg = _h()._settings()
    try:
        return await rt.chat(
            b.messages, only_model_ids=b.only_model_ids,
            max_tokens=b.max_tokens, temperature=b.temperature,
            budget_calls_per_hour=int(sg.get("ai.budget_per_hour_calls", 0)),
            failover_mode=b.mode if b.mode in ("serial", "parallel") else None)
    except _h().LLMCallError as e:
        raise HTTPException(status_code=503, detail=e.to_dict())


@router.post("/api/llm/chat_json")
async def llm_chat_json(b: LlmChatIn) -> Dict[str, Any]:
    """兜底调用并强制校验 JSON 输出 (不合规继续兜底下一个模型)。"""
    rt = _h()._lrt()
    if not rt:
        raise HTTPException(status_code=409, detail="router 未初始化")
    _guard_messages(b.messages)
    try:
        obj, meta = await rt.chat_json(
            b.messages, only_model_ids=b.only_model_ids,
            max_tokens=b.max_tokens, temperature=b.temperature,
            failover_mode=b.mode if b.mode in ("serial", "parallel") else None)
        out = dict(meta or {})
        out["data"] = obj
        return out
    except _h().LLMCallError as e:
        raise HTTPException(status_code=503, detail=e.to_dict())


# ---------------- DeepSeek 网页端（kind=deepseek_web） ----------------

DEEPSEEK_BASE = "https://chat.deepseek.com"
DEEPSEEK_MODELS = [
    ("default", "DeepSeek 快速", 100, "网页端 default 模型（支持联网/思考）"),
    ("expert", "DeepSeek 专家", 110, "网页端 expert 模型（深度思考，不支持联网）"),
    ("vision", "DeepSeek 识图", 120, "网页端 vision 模型（图片理解）"),
]


def _ds_provider(provider_id: str = "deepseek_web") -> Dict[str, Any]:
    reg = _h()._lreg()
    if not reg:
        raise HTTPException(status_code=409, detail="LLM registry 未初始化")
    p = reg.get_provider(provider_id)
    if p is None:
        raise HTTPException(status_code=404, detail="provider 不存在: %s" % provider_id)
    if p.get("kind") != "deepseek_web":
        raise HTTPException(status_code=400,
                            detail="provider 不是 deepseek_web: %s" % p.get("kind"))
    return p


async def _ds_ensure_provider(provider_id: str = "deepseek_web") -> Dict[str, Any]:
    reg = _h()._lreg()
    if not reg:
        raise HTTPException(status_code=409, detail="LLM registry 未初始化")
    p = reg.get_provider(provider_id)
    if p is not None:
        if p.get("kind") != "deepseek_web":
            raise HTTPException(status_code=409,
                                detail="provider 已存在且不是 deepseek_web")
        return p
    try:
        return await reg.add_provider(
            "DeepSeek 网页端", DEEPSEEK_BASE, kind="deepseek_web",
            probe_mode="chat", provider_id=provider_id,
            note="token 来自 chat.deepseek.com localStorage.userToken")
    except Exception as e:                                  # noqa: BLE001
        raise HTTPException(status_code=400, detail=str(e))


async def _ds_ensure_models(provider_id: str) -> List[Dict[str, Any]]:
    reg = _h()._lreg()
    have = {m["model_name"] for m in reg.list_models(provider_id, with_stats=False)}
    out = []
    for name, disp, prio, note in DEEPSEEK_MODELS:
        if name in have:
            continue
        try:
            out.append(await reg.add_model(
                provider_id, name, display_name=disp, enabled=True,
                priority=prio, max_tokens=2048, temperature=0.6, note=note))
        except Exception:
            pass
    return out


class DeepSeekTokenIn(BaseModel):
    token: str
    provider_id: str = "deepseek_web"
    label: str = ""


class DeepSeekLoginIn(BaseModel):
    mobile: str
    password: str
    area_code: str = "+86"
    provider_id: str = "deepseek_web"
    label: str = ""
    shumei_rid: str = ""


class DeepSeekModelsIn(BaseModel):
    provider_id: str = "deepseek_web"
    credential_id: str


class DeepSeekSmsIn(BaseModel):
    mobile: str
    area_code: str = "+86"
    shumei_rid: str = ""
    provider_id: str = "deepseek_web"
    label: str = ""


class DeepSeekSmsLoginIn(BaseModel):
    mobile: str
    code: str
    area_code: str = "+86"
    provider_id: str = "deepseek_web"
    label: str = ""


@router.post("/api/llm/deepseek/sms/send")
async def deepseek_sms_send(b: DeepSeekSmsIn) -> Dict[str, Any]:
    """发送 DeepSeek 登录短信；需要数美验证码时返回 need_captcha。"""
    from ..deepseek_web.login import LoginService, LoginError
    svc = LoginService()
    try:
        r = await asyncio.to_thread(svc.send_sms, b.mobile, b.area_code,
                                    "", b.shumei_rid or None)
    except LoginError as e:
        raise HTTPException(status_code=400, detail={
            "error": str(e), "need_captcha": bool(e.need_captcha),
            "code": e.code})
    except Exception as e:                                  # noqa: BLE001
        raise HTTPException(status_code=400,
                            detail="%s: %s" % (type(e).__name__, e))
    finally:
        try:
            svc.close()
        except Exception:
            pass
    return {"ok": True, **(r or {})}


@router.post("/api/llm/deepseek/sms/login")
async def deepseek_sms_login(b: DeepSeekSmsLoginIn, request: Request) -> Dict[str, Any]:
    from ..deepseek_web.login import LoginService, LoginError
    svc = LoginService()
    try:
        r = await asyncio.to_thread(svc.login_by_sms, b.mobile, b.code,
                                    b.area_code)
    except LoginError as e:
        raise HTTPException(status_code=400, detail={
            "error": str(e), "need_captcha": bool(e.need_captcha),
            "code": e.code})
    except Exception as e:                                  # noqa: BLE001
        raise HTTPException(status_code=400,
                            detail="%s: %s" % (type(e).__name__, e))
    finally:
        try:
            svc.close()
        except Exception:
            pass
    token = (r or {}).get("token") or ""
    if not token:
        raise HTTPException(status_code=400, detail="登录成功但未返回 token")
    user = (r or {}).get("user") or {}
    label = (b.label or "").strip() or str(
        user.get("email") or user.get("mobile") or b.mobile)
    return await deepseek_add_token(DeepSeekTokenIn(
        token=token, provider_id=b.provider_id, label=label), request=request)


@router.get("/api/llm/deepseek/status")
def deepseek_status(request: Request, provider_id: str = "deepseek_web") -> Dict[str, Any]:
    reg = _h()._lreg()
    if not reg:
        raise HTTPException(status_code=409, detail="LLM registry 未初始化")
    u = _h()._current_user(request)
    uid = str(u.get("id") or "admin").strip()
    is_admin = (u.get("role") == "admin")

    p = reg.get_provider(provider_id)
    proxy_provider = reg.get_provider("deepseek_proxy")
    proxy_info = {
        "available": proxy_provider is not None,
        "provider_id": "deepseek_proxy",
        "base_url": proxy_provider.get("base_url") if proxy_provider else "http://127.0.0.1:8761/v1",
    }
    if p is None:
        return {
            "configured": False,
            "provider_id": provider_id,
            "base_url": DEEPSEEK_BASE,
            "has_bound_account": False,
            "bound_count": 0,
            "credentials": [],
            "session_rows": [],
            "proxy_info": proxy_info,
        }
    
    # 凭据按租户过滤隔离：非管理员只能看见自己绑定的账号，管理员可查看全部
    user_prefix = f"[u:{uid}]"
    creds = []
    for c in reg.list_credentials(provider_id):
        lbl = str(c.get("label") or "")
        is_mine = lbl.startswith(user_prefix)
        if is_admin or is_mine:
            cd = dict(c)
            cd.pop("secret_encrypted", None)
            cd["is_mine"] = is_mine
            cd["display_label"] = lbl[len(user_prefix):].strip() if is_mine else lbl
            creds.append(cd)

    ds = _h()._state.get("ds_web")
    stats = ds.session_stats(provider_id) if ds is not None else {}
    from ..deepseek_web import sessions as dss
    all_sess = dss.list_sessions(_h()._store(), provider_id, limit=100)
    user_sessions = []
    sess_prefix = f"web:{uid}:"
    for s in all_sess:
        uk = str(s.get("user_key") or "")
        is_mine = uk.startswith(sess_prefix) or uk.startswith(f"{uid}:")
        if is_admin or is_mine:
            sc = dict(s)
            sc["is_mine"] = is_mine
            sc["client_key"] = uk[len(sess_prefix):] if uk.startswith(sess_prefix) else uk
            user_sessions.append(sc)

    has_bound = any(c.get("is_mine") for c in creds)
    return {
        "configured": True,
        "provider": p,
        "credentials": creds,
        "models": reg.list_models(provider_id, with_stats=True),
        "sessions": stats,
        "session_rows": user_sessions,
        "current_user_id": uid,
        "has_bound_account": has_bound,
        "bound_count": len([c for c in creds if c.get("is_mine")]),
        "proxy_info": {
            "available": proxy_provider is not None,
            "provider_id": "deepseek_proxy",
            "base_url": proxy_provider.get("base_url") if proxy_provider else "http://127.0.0.1:8761/v1",
        }
    }


@router.post("/api/llm/deepseek/token")
async def deepseek_add_token(b: DeepSeekTokenIn, request: Request) -> Dict[str, Any]:
    token = (b.token or "").strip()
    if len(token) < 8:
        raise HTTPException(status_code=400, detail="token 长度异常")
    u = _h()._current_user(request)
    uid = str(u.get("id") or "admin").strip()
    p = await _h()._ds_ensure_provider(b.provider_id)
    reg = _h()._lreg()
    raw_label = (b.label or "").strip() or ("deepseek-" + token[-4:])
    # 强制打上租户归属前缀，确保多租户隔离与亲和性
    user_prefix = f"[u:{uid}]"
    label = f"{user_prefix} {raw_label}" if not raw_label.startswith(user_prefix) else raw_label
    try:
        cred = await reg.add_credential(p["id"], token, label=label)
    except Exception as e:                                  # noqa: BLE001
        raise HTTPException(status_code=400, detail=str(e))
    ds = _h()._state.get("ds_web")
    if ds is None:
        await reg.delete_credential(cred["id"])
        raise HTTPException(status_code=409, detail="DeepSeek 适配器未初始化")
    probe = await ds.probe(cred["id"], token)
    if not probe.get("ok"):
        await reg.delete_credential(cred["id"])
        raise HTTPException(status_code=400, detail={
            "error": "token 校验失败", "kind": probe.get("kind"),
            "detail": probe.get("error")})
    await _h()._ds_ensure_models(p["id"])
    return {"ok": True, "provider": p, "credential": cred,
            "models": probe.get("models") or [],
            "latency_ms": probe.get("latency_ms")}


@router.post("/api/llm/deepseek/login")
async def deepseek_login(b: DeepSeekLoginIn, request: Request) -> Dict[str, Any]:
    from ..deepseek_web.login import LoginService, LoginError
    svc = LoginService()
    try:
        r = await asyncio.to_thread(svc.login_by_password, b.mobile,
                                    b.password, b.area_code, "", b.shumei_rid or None)
    except LoginError as e:
        raise HTTPException(status_code=400, detail={
            "error": str(e), "need_captcha": bool(e.need_captcha),
            "code": e.code})
    except Exception as e:                                  # noqa: BLE001
        raise HTTPException(status_code=400,
                            detail="%s: %s" % (type(e).__name__, e))
    finally:
        try:
            svc.close()
        except Exception:
            pass
    token = (r or {}).get("token") or ""
    if not token:
        raise HTTPException(status_code=400, detail="登录成功但未返回 token")
    user = (r or {}).get("user") or {}
    label = (b.label or "").strip() or str(
        user.get("email") or user.get("mobile") or b.mobile)
    return await deepseek_add_token(DeepSeekTokenIn(
        token=token, provider_id=b.provider_id, label=label), request=request)


@router.post("/api/llm/deepseek/models")
async def deepseek_fetch_models(b: DeepSeekModelsIn, request: Request) -> Dict[str, Any]:
    u = _h()._current_user(request)
    uid = str(u.get("id") or "").strip()
    is_admin = (u.get("role") == "admin")
    reg = _h()._lreg()
    p = _ds_provider(b.provider_id)
    ds = _h()._state.get("ds_web")
    if ds is None:
        raise HTTPException(status_code=409, detail="DeepSeek 适配器未初始化")
    target = reg.get_credential(b.credential_id)
    if target is None:
        raise HTTPException(status_code=404, detail=f"credential 不存在: {b.credential_id}")
    if not (is_admin or (uid and str(target.get("label") or "").startswith(f"[u:{uid}]"))):
        raise HTTPException(status_code=403, detail="无权探测其他用户的 DeepSeek 凭据")
    try:
        token = reg.reveal_credential(b.credential_id)
    except Exception as e:                                  # noqa: BLE001
        raise HTTPException(status_code=400, detail=str(e))
    r = await ds.probe(b.credential_id, token)
    if not r.get("ok"):
        raise HTTPException(status_code=400, detail=r)
    return {"ok": True, "provider_id": p["id"], "models": r.get("models") or []}


@router.get("/api/llm/deepseek/sessions")
def deepseek_sessions(request: Request,
                      provider_id: str = "deepseek_web",
                      limit: int = 100) -> Dict[str, Any]:
    from ..deepseek_web import sessions as dss
    u = _h()._current_user(request)
    uid = str(u.get("id") or "admin").strip()
    is_admin = (u.get("role") == "admin")
    rows = dss.list_sessions(_h()._store(), provider_id, limit=limit)
    if not is_admin:
        sess_prefix = f"web:{uid}:"
        rows = [r for r in rows if str(r.get("user_key") or "").startswith(sess_prefix) or str(r.get("user_key") or "").startswith(f"{uid}:")]
    ds = _h()._state.get("ds_web")
    return {"provider_id": provider_id, "count": len(rows), "items": rows,
            "stats": ds.session_stats(provider_id) if ds else {}}


@router.delete("/api/llm/deepseek/sessions")
async def deepseek_session_delete(request: Request,
                                  provider_id: str = "deepseek_web",
                                  user_key: str = "",
                                  all: bool = False) -> Dict[str, Any]:
    from ..deepseek_web import sessions as dss
    u = _h()._current_user(request)
    uid = str((u or {}).get("id") or "").strip()
    is_admin = ((u or {}).get("role") == "admin")
    if not is_admin and (not uid or (u or {}).get("role") == "anonymous"):
        raise HTTPException(status_code=401, detail="需要登录")
    reg = _h()._lreg()
    ds = _h()._state.get("ds_web")
    if ds is None:
        raise HTTPException(status_code=409, detail="DeepSeek 适配器未初始化")
    if all:
        rows = dss.list_sessions(_h()._store(), provider_id, limit=10000)
        n = 0
        for r in rows:
            uk_row = str(r.get("user_key") or "")
            if not is_admin and not (uk_row.startswith("web:" + uid + ":") or uk_row.startswith(uid + ":")):
                continue
            token = ""
            try:
                token = reg.reveal_credential(r.get("credential_id") or "")
            except Exception:
                pass
            try:
                await ds.delete_session(provider_id, r["user_key"], token,
                                        r.get("credential_id"))
                n += 1
            except Exception:
                pass
        return {"ok": True, "deleted": n}
    if not user_key:
        raise HTTPException(status_code=400, detail="缺少 user_key 或 all=true")
    if not is_admin and not (user_key.startswith(f"web:{uid}:") or user_key.startswith(f"{uid}:")):
        raise HTTPException(status_code=403, detail="无权删除其他用户的 DeepSeek 会话")
    row = dss.get(_h()._store(), provider_id, user_key)
    token = ""
    if row:
        try:
            token = reg.reveal_credential(row.get("credential_id") or "")
        except Exception:
            pass
    ok = await ds.delete_session(provider_id, user_key, token,
                                 (row or {}).get("credential_id"))
    return {"ok": ok, "provider_id": provider_id, "user_key": user_key}

