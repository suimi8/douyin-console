# -*- coding: utf-8 -*-
"""内置 AI 反代插件 (Claude & Mistral) 统一 API 路由与严格 RBAC 门禁。

权限边界（严格双层校验：TokenAuthMiddleware + 本路由 handler）：
1. 所有已登录用户 (VIP0–VIP3 / admin) 均可访问：
   - Claude / Mistral 反代进程启停与状态检查
   - 模型列表、在线对话 / 多模态 / Responses / Messages / count_tokens / 联网工具
   - 账号池增删改查、批量导入、连通测试、额度与 KYC 查询、冷却清理、调度策略
   - API Key 管理（非管理员不可新建/修改/删除 admin 角色 Key）、客户端形态、用量与操作日志
2. 仅系统管理员 (``role == "admin"``) 可访问（非管理员返回 403 ``ADMIN_REQUIRED``）：
   - Claude: GitHub 自动检查与安装热更新 (``/claude/admin/version/*``)、浏览器过 CF 验证辅助
     (``/claude/admin/cfverify/*``, ``/claude/admin/accounts/*/cf-verify``, ``/claude/admin/accounts/*/open-web``)、
     写入控制台大模型底座、从本机旧目录迁移数据
   - Mistral: 批量自动注册与流水线 (``/mistral/admin/run``, ``/mistral/admin/register*``,
     ``/mistral/admin/tasks*``, ``/mistral/admin/configs*``, ``/mistral/admin/results``, ``/mistral/admin/logs*``)、
     临时邮箱接码 Token 池 (``/mistral/admin/mail/tokens*``)、银行卡池 (``/mistral/admin/cards``)、
     本地文件系统 MCP (``/mistral/admin/mcp``)、写入控制台大模型底座、从本机旧目录迁移数据
"""
from __future__ import annotations

import ipaddress
import json
import logging
import socket
import time
import uuid
from typing import Any, Dict, Optional, Tuple
from urllib.parse import urlparse

import httpx
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse

from ..ai_proxy_manager import get_ai_proxy_manager
from .. import netguard

_FAKE_IP_NET = ipaddress.ip_network("198.18.0.0/15")

router = APIRouter(prefix="/api/ai_proxies", tags=["ai_proxies"])
_log = logging.getLogger("console.api")

_CLAUDE_ADMIN_ACTIONS = {"cfverify", "cf-verify", "open-web"}


def _h():
    from .. import api as _api
    return _api


def _actor(request: Request) -> Tuple[str, str, bool]:
    """返回 (user_id, username, is_admin)，未登录 fail-closed 401；并执行管理员全局禁令检查。"""
    h = _h()
    u = h._current_user(request)
    is_admin = (u.get("role") == "admin")
    uid = str(u.get("id") or "")
    uname = str(u.get("username") or ("admin" if is_admin else ""))
    if not uid and not is_admin:
        raise HTTPException(status_code=401, detail="需要登录")
    if not uid and is_admin:
        uid = "admin"
    if not is_admin:
        st = h._state.get("store")
        if st is not None and hasattr(st, "get_plugin_policy"):
            pol = st.get_plugin_policy("ai.proxy.hub")
            if not pol.get("allow_users", True):
                raise HTTPException(
                    status_code=403,
                    detail="管理员已全局禁用 AI 反代网关中心，普通用户暂不可使用",
                )
        pm = h._state.get("plugin_manager")
        if pm is not None:
            rec = pm.get_record("ai.proxy.hub")
            if rec is not None and not rec.enabled:
                raise HTTPException(
                    status_code=403,
                    detail="管理员已在全站停用 AI 反代网关中心",
                )
    return uid, uname, is_admin


def _require_admin(request: Request) -> Tuple[str, str]:
    uid, uname, is_admin = _actor(request)
    if not is_admin:
        raise HTTPException(
            status_code=403,
            detail="该高级管理能力仅对系统管理员开放 (ADMIN_REQUIRED)",
        )
    return uid, uname


def _audit(uid: str, uname: str, role: str, action: str, target: str, details: Optional[Dict[str, Any]] = None) -> None:
    try:
        from ..audit_log import record_audit
        record_audit(
            user_id=uid,
            username=uname,
            role=role,
            action_group="AI_PROXY",
            action_name=action,
            target_res=target[:120],
            status="SUCCESS",
            details=details or {},
        )
    except Exception:
        pass


async def _read_json_optional(request: Request) -> Dict[str, Any]:
    raw = await request.body()
    if not raw or not raw.strip():
        return {}
    try:
        parsed = json.loads(raw.decode("utf-8"))
        return parsed if isinstance(parsed, dict) else {"value": parsed}
    except Exception:
        raise HTTPException(status_code=400, detail="请求体不是合法 JSON") from None


def _build_response(status: int, headers: Dict[str, str], body: bytes) -> Response:
    ctype = headers.get("content-type") or "application/json; charset=utf-8"
    resp = Response(content=body, status_code=status, media_type=ctype.split(";")[0].strip())
    for k, v in headers.items():
        lk = k.lower()
        if lk in ("retry-after", "x-request-id", "mcp-session-id"):
            resp.headers[k] = v
    return resp


def _validate_public_fetch_url(url_str: str) -> str:
    """对 /v1/tools/fetch 目标 URL 做严格 SSRF 校验，阻断内网/回环/元数据地址；
    兼容本机 Clash/Mihomo TUN 对公网域名返回的 RFC 2544 Fake-IP (198.18.0.0/15)，
    但仍严格阻断任何字面内网/保留/Fake-IP 及 localhost/.local/.internal 主机。
    """
    u = str(url_str or "").strip()
    if not u:
        raise HTTPException(status_code=400, detail="url 不能为空")
    p = urlparse(u)
    if p.scheme not in ("http", "https") or not p.hostname:
        raise HTTPException(status_code=400, detail="仅允许 http/https 公网 URL")
    if p.username or p.password:
        raise HTTPException(status_code=400, detail="URL 不允许携带内嵌凭据")
    host = p.hostname.strip().rstrip(".").lower()
    lit = netguard.literal_ip_ok(host)
    if lit is not None:
        ok, why = lit
        if not ok:
            raise HTTPException(status_code=403, detail=f"SSRF 拦截：禁止抓取内网地址 ({why})")
        return u
    if "." not in host or host == "localhost" or host.endswith((".localhost", ".local", ".internal", ".home.arpa")):
        raise HTTPException(status_code=403, detail=f"SSRF 拦截：禁止抓取本地/内网域名 ({host})")
    ok, why = netguard.resolved_ips_ok(host)
    if ok:
        return u
    # 若公网域名仅因 Clash TUN Fake-IP 解析到 198.18.0.0/15（而非真实私网/回环），则允许放行
    try:
        infos = socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)
        ips = [ipaddress.ip_address(info[4][0]) for info in infos]
        if ips and all(
            (ip.version == 4 and ip in _FAKE_IP_NET) or netguard.is_public_ip(ip)[0]
            for ip in ips
        ):
            return u
    except Exception:
        pass
    raise HTTPException(status_code=403, detail=f"SSRF 拦截：目标主机不安全或不可解析 ({why})")


def _safe_proxy_err(exc: Exception) -> HTTPException:
    if isinstance(exc, HTTPException):
        return exc
    if isinstance(exc, FileNotFoundError):
        return HTTPException(status_code=404, detail=str(exc))
    if isinstance(exc, ValueError):
        return HTTPException(status_code=400, detail=str(exc))
    if isinstance(exc, PermissionError):
        return HTTPException(status_code=403, detail=str(exc))
    return HTTPException(status_code=502, detail=f"反代服务通信失败: {exc}")


# ==============================================================================
# 统一总览
# ==============================================================================
@router.get("/status")
async def proxies_overview_status(request: Request) -> Dict[str, Any]:
    _, _, is_admin = _actor(request)
    mgr = get_ai_proxy_manager()
    return {
        "ok": True,
        "is_admin": is_admin,
        "claude": mgr.claude.status(),
        "mistral": mgr.mistral.status(),
    }


# ==============================================================================
# Claude Free Proxy — 全体登录用户可用（核心反代功能）
# ==============================================================================
@router.get("/claude/status")
async def claude_status(request: Request) -> Dict[str, Any]:
    _, _, is_admin = _actor(request)
    mgr = get_ai_proxy_manager()
    st = mgr.claude.status()
    st["is_admin"] = is_admin
    return {"ok": True, **st}


@router.post("/claude/start")
async def claude_start(request: Request) -> Dict[str, Any]:
    _actor(request)
    body = await _read_json_optional(request)
    port = body.get("port")
    try:
        st = await get_ai_proxy_manager().claude.start(port=int(port) if port else None)
        return {"ok": True, **st}
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.post("/claude/stop")
async def claude_stop(request: Request) -> Dict[str, Any]:
    _actor(request)
    st = await get_ai_proxy_manager().claude.stop()
    return {"ok": True, **st}


@router.post("/claude/restart")
async def claude_restart(request: Request) -> Dict[str, Any]:
    _actor(request)
    body = await _read_json_optional(request)
    port = body.get("port")
    try:
        st = await get_ai_proxy_manager().claude.restart(port=int(port) if port else None)
        return {"ok": True, **st}
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.get("/claude/readyz")
async def claude_readyz(request: Request) -> Response:
    _actor(request)
    try:
        code, headers, body = await get_ai_proxy_manager().claude.request("GET", "/readyz", use_admin=False, auto_start=False)
        return _build_response(code, headers, body)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.get("/claude/healthz")
async def claude_healthz(request: Request) -> Response:
    _actor(request)
    try:
        code, headers, body = await get_ai_proxy_manager().claude.request("GET", "/healthz", use_admin=True, auto_start=False)
        return _build_response(code, headers, body)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.get("/claude/v1/models")
async def claude_models(request: Request) -> Response:
    _actor(request)
    try:
        code, headers, body = await get_ai_proxy_manager().claude.request("GET", "/v1/models", use_admin=False)
        return _build_response(code, headers, body)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.post("/claude/v1/chat/completions")
async def claude_chat_completions(request: Request) -> Response:
    _actor(request)
    body = await _read_json_optional(request)
    mgr = get_ai_proxy_manager().claude
    try:
        if body.get("stream") is True:
            return StreamingResponse(
                mgr.stream_request("POST", "/v1/chat/completions", json_body=body, use_admin=False),
                media_type="text/event-stream",
                headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
            )
        code, headers, content = await mgr.request("POST", "/v1/chat/completions", json_body=body, use_admin=False, timeout=240.0)
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.post("/claude/v1/responses")
async def claude_responses(request: Request) -> Response:
    _actor(request)
    body = await _read_json_optional(request)
    mgr = get_ai_proxy_manager().claude
    try:
        if body.get("stream") is True:
            return StreamingResponse(
                mgr.stream_request("POST", "/v1/responses", json_body=body, use_admin=False),
                media_type="text/event-stream",
                headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
            )
        code, headers, content = await mgr.request("POST", "/v1/responses", json_body=body, use_admin=False, timeout=240.0)
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.post("/claude/v1/messages")
async def claude_messages(request: Request) -> Response:
    _actor(request)
    body = await _read_json_optional(request)
    mgr = get_ai_proxy_manager().claude
    try:
        if body.get("stream") is True:
            return StreamingResponse(
                mgr.stream_request("POST", "/v1/messages", json_body=body, use_admin=False),
                media_type="text/event-stream",
                headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
            )
        code, headers, content = await mgr.request("POST", "/v1/messages", json_body=body, use_admin=False, timeout=240.0)
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.post("/claude/v1/messages/count_tokens")
async def claude_count_tokens(request: Request) -> Response:
    _actor(request)
    body = await _read_json_optional(request)
    try:
        code, headers, content = await get_ai_proxy_manager().claude.request("POST", "/v1/messages/count_tokens", json_body=body, use_admin=False)
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.post("/claude/v1/tools/search")
async def claude_tools_search(request: Request) -> Response:
    _actor(request)
    body = await _read_json_optional(request)
    try:
        code, headers, content = await get_ai_proxy_manager().claude.request("POST", "/v1/tools/search", json_body=body, use_admin=True, timeout=60.0)
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.post("/claude/v1/tools/fetch")
async def claude_tools_fetch(request: Request) -> Response:
    _actor(request)
    body = await _read_json_optional(request)
    _validate_public_fetch_url(str(body.get("url") or ""))
    try:
        code, headers, content = await get_ai_proxy_manager().claude.request("POST", "/v1/tools/fetch", json_body=body, use_admin=True, timeout=60.0)
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.get("/claude/v1/accounts")
async def claude_list_accounts(request: Request) -> Response:
    _actor(request)
    try:
        code, headers, content = await get_ai_proxy_manager().claude.request("GET", "/v1/accounts", use_admin=True)
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.post("/claude/v1/accounts")
async def claude_add_account(request: Request) -> Response:
    _actor(request)
    body = await _read_json_optional(request)
    try:
        code, headers, content = await get_ai_proxy_manager().claude.request("POST", "/v1/accounts", json_body=body, use_admin=True)
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.post("/claude/v1/accounts/batch-import")
async def claude_batch_import_accounts(request: Request) -> Response:
    _actor(request)
    body = await _read_json_optional(request)
    try:
        code, headers, content = await get_ai_proxy_manager().claude.request("POST", "/v1/accounts/batch-import", json_body=body, use_admin=True, timeout=180.0)
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.post("/claude/v1/accounts/lookup")
async def claude_lookup_account(request: Request) -> Response:
    _actor(request)
    body = await _read_json_optional(request)
    try:
        code, headers, content = await get_ai_proxy_manager().claude.request("POST", "/v1/accounts/lookup", json_body=body, use_admin=True)
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.post("/claude/v1/accounts/clear-cooldowns")
async def claude_clear_cooldowns(request: Request) -> Response:
    _actor(request)
    body = await _read_json_optional(request)
    try:
        code, headers, content = await get_ai_proxy_manager().claude.request("POST", "/v1/accounts/clear-cooldowns", json_body=body, use_admin=True)
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.patch("/claude/v1/accounts/{account_id}")
async def claude_patch_account(account_id: str, request: Request) -> Response:
    _actor(request)
    body = await _read_json_optional(request)
    try:
        code, headers, content = await get_ai_proxy_manager().claude.request("PATCH", f"/v1/accounts/{account_id}", json_body=body, use_admin=True)
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.delete("/claude/v1/accounts/{account_id}")
async def claude_delete_account(account_id: str, request: Request) -> Response:
    _actor(request)
    try:
        code, headers, content = await get_ai_proxy_manager().claude.request("DELETE", f"/v1/accounts/{account_id}", use_admin=True)
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.get("/claude/v1/accounts/{account_id}/test")
async def claude_test_account(account_id: str, request: Request) -> Response:
    _actor(request)
    params = dict(request.query_params)
    try:
        code, headers, content = await get_ai_proxy_manager().claude.request(
            "GET", f"/v1/accounts/{account_id}/test", params=params, use_admin=True, timeout=90.0
        )
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.post("/claude/v1/accounts/{account_id}/{action}")
async def claude_account_action(account_id: str, action: str, request: Request) -> Response:
    _actor(request)
    act = action.strip().lower()
    if act in _CLAUDE_ADMIN_ACTIONS:
        raise HTTPException(
            status_code=403,
            detail="浏览器过验证辅助 / 打开网页端仅对系统管理员开放，请使用管理员端点 (ADMIN_REQUIRED)",
        )
    if act not in ("quota",):
        raise HTTPException(status_code=404, detail=f"不支持的账号动作: {action}")
    body = await _read_json_optional(request)
    params = dict(request.query_params)
    try:
        code, headers, content = await get_ai_proxy_manager().claude.request(
            "POST", f"/v1/accounts/{account_id}/{act}", params=params, json_body=body, use_admin=True, timeout=90.0
        )
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.get("/claude/v1/kyc")
async def claude_kyc(request: Request) -> Response:
    _actor(request)
    params = dict(request.query_params)
    try:
        code, headers, content = await get_ai_proxy_manager().claude.request("GET", "/v1/kyc", params=params, use_admin=True, timeout=90.0)
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.get("/claude/v1/pool")
async def claude_get_pool(request: Request) -> Response:
    _actor(request)
    try:
        code, headers, content = await get_ai_proxy_manager().claude.request("GET", "/v1/pool", use_admin=True)
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.api_route("/claude/v1/pool", methods=["POST", "PATCH"])
async def claude_update_pool(request: Request) -> Response:
    _actor(request)
    body = await _read_json_optional(request)
    try:
        code, headers, content = await get_ai_proxy_manager().claude.request("POST", "/v1/pool", json_body=body, use_admin=True)
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.get("/claude/v1/keys")
async def claude_list_keys(request: Request) -> Response:
    _, _, is_admin = _actor(request)
    try:
        code, headers, content = await get_ai_proxy_manager().claude.request("GET", "/v1/keys", use_admin=True)
        if code == 200 and not is_admin:
            try:
                data = json.loads(content.decode("utf-8"))
                if isinstance(data, dict) and isinstance(data.get("keys"), list):
                    data["keys"] = [k for k in data["keys"] if isinstance(k, dict) and k.get("role") != "admin"]
                    return JSONResponse(status_code=200, content=data)
            except Exception:
                pass
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.post("/claude/v1/keys")
async def claude_create_key(request: Request) -> Response:
    _, _, is_admin = _actor(request)
    body = await _read_json_optional(request)
    if not is_admin:
        # 普通用户只能创建 inference 调用 Key，禁止越权签发 Sidecar admin Key
        body["role"] = "inference"
    try:
        code, headers, content = await get_ai_proxy_manager().claude.request("POST", "/v1/keys", json_body=body, use_admin=True)
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.patch("/claude/v1/keys/{key_id}")
async def claude_update_key(key_id: str, request: Request) -> Response:
    _, _, is_admin = _actor(request)
    mgr = get_ai_proxy_manager().claude
    if not is_admin and mgr.is_admin_key_id(key_id):
        raise HTTPException(status_code=403, detail="无权修改管理员级 API Key (ADMIN_REQUIRED)")
    body = await _read_json_optional(request)
    if not is_admin and body.get("role") == "admin":
        body["role"] = "inference"
    try:
        code, headers, content = await mgr.request("PATCH", f"/v1/keys/{key_id}", json_body=body, use_admin=True)
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.delete("/claude/v1/keys/{key_id}")
async def claude_delete_key(key_id: str, request: Request) -> Response:
    _, _, is_admin = _actor(request)
    mgr = get_ai_proxy_manager().claude
    if not is_admin and mgr.is_admin_key_id(key_id):
        raise HTTPException(status_code=403, detail="无权删除管理员级 API Key (ADMIN_REQUIRED)")
    try:
        code, headers, content = await mgr.request("DELETE", f"/v1/keys/{key_id}", use_admin=True)
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.post("/claude/v1/keys/{key_id}/reset")
async def claude_reset_key_usage(key_id: str, request: Request) -> Response:
    _, _, is_admin = _actor(request)
    mgr = get_ai_proxy_manager().claude
    if not is_admin and mgr.is_admin_key_id(key_id):
        raise HTTPException(status_code=403, detail="无权重置管理员级 API Key (ADMIN_REQUIRED)")
    try:
        code, headers, content = await mgr.request("POST", f"/v1/keys/{key_id}/reset", use_admin=True)
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.get("/claude/v1/usage")
async def claude_usage(request: Request) -> Response:
    _actor(request)
    params = dict(request.query_params)
    try:
        code, headers, content = await get_ai_proxy_manager().claude.request("GET", "/v1/usage", params=params, use_admin=True)
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.get("/claude/v1/usage/logs")
async def claude_usage_logs(request: Request) -> Response:
    _actor(request)
    params = dict(request.query_params)
    try:
        code, headers, content = await get_ai_proxy_manager().claude.request("GET", "/v1/usage/logs", params=params, use_admin=True)
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.get("/claude/v1/operations")
async def claude_operations(request: Request) -> Response:
    _actor(request)
    params = dict(request.query_params)
    try:
        code, headers, content = await get_ai_proxy_manager().claude.request("GET", "/v1/operations", params=params, use_admin=True)
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.post("/claude/v1/operations/clear")
async def claude_operations_clear(request: Request) -> Response:
    _actor(request)
    try:
        code, headers, content = await get_ai_proxy_manager().claude.request("POST", "/v1/operations/clear", use_admin=True)
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


# ==============================================================================
# Claude Free Proxy — 仅管理员 (admin) 可见可操作：GitHub 热更新 + 浏览器过验证辅助
# ==============================================================================
@router.get("/claude/admin/version")
async def claude_admin_version(request: Request) -> Response:
    _require_admin(request)
    try:
        code, headers, content = await get_ai_proxy_manager().claude.request("GET", "/v1/version", use_admin=True)
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.post("/claude/admin/version/check")
async def claude_admin_version_check(request: Request) -> Response:
    uid, uname = _require_admin(request)
    try:
        code, headers, content = await get_ai_proxy_manager().claude.request("POST", "/v1/version/check", use_admin=True, timeout=60.0)
        _audit(uid, uname, "admin", "CLAUDE_UPDATE_CHECK", "claude.free.proxy")
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.post("/claude/admin/version/install")
async def claude_admin_version_install(request: Request) -> Response:
    uid, uname = _require_admin(request)
    body = await _read_json_optional(request)
    try:
        code, headers, content = await get_ai_proxy_manager().claude.request("POST", "/v1/version/install", json_body=body, use_admin=True, timeout=180.0)
        _audit(uid, uname, "admin", "CLAUDE_HOT_UPDATE", "claude.free.proxy")
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.post("/claude/admin/cfverify/batch")
async def claude_admin_cfverify_batch(request: Request) -> Response:
    uid, uname = _require_admin(request)
    body = await _read_json_optional(request)
    try:
        code, headers, content = await get_ai_proxy_manager().claude.request("POST", "/v1/cfverify/batch", json_body=body, use_admin=True)
        _audit(uid, uname, "admin", "CLAUDE_CF_VERIFY_BATCH", "claude.free.proxy", {"count": len(body.get("ids") or [])})
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.get("/claude/admin/cfverify/{flow_id}/state")
async def claude_admin_cfverify_state(flow_id: str, request: Request) -> Response:
    _require_admin(request)
    try:
        code, headers, content = await get_ai_proxy_manager().claude.request("GET", f"/v1/cfverify/{flow_id}/state", use_admin=True)
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.post("/claude/admin/cfverify/{flow_id}/cancel")
async def claude_admin_cfverify_cancel(flow_id: str, request: Request) -> Response:
    uid, uname = _require_admin(request)
    try:
        code, headers, content = await get_ai_proxy_manager().claude.request("POST", f"/v1/cfverify/{flow_id}/cancel", use_admin=True)
        _audit(uid, uname, "admin", "CLAUDE_CF_VERIFY_CANCEL", flow_id)
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.post("/claude/admin/accounts/{account_id}/cf-verify")
@router.post("/claude/admin/accounts/{account_id}/cfverify")
async def claude_admin_account_cfverify(account_id: str, request: Request) -> Response:
    uid, uname = _require_admin(request)
    try:
        code, headers, content = await get_ai_proxy_manager().claude.request("POST", f"/v1/accounts/{account_id}/cfverify", use_admin=True)
        _audit(uid, uname, "admin", "CLAUDE_CF_VERIFY", account_id)
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.post("/claude/admin/accounts/{account_id}/open-web")
async def claude_admin_account_open_web(account_id: str, request: Request) -> Response:
    uid, uname = _require_admin(request)
    try:
        code, headers, content = await get_ai_proxy_manager().claude.request("POST", f"/v1/accounts/{account_id}/open-web", use_admin=True)
        _audit(uid, uname, "admin", "CLAUDE_OPEN_WEB", account_id)
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.post("/claude/admin/sync-llm")
async def claude_admin_sync_llm(request: Request) -> Dict[str, Any]:
    uid, uname = _require_admin(request)
    reg = _h()._state.get("llm_reg")
    try:
        res = await get_ai_proxy_manager().claude.sync_to_llm_registry(reg)
        _audit(uid, uname, "admin", "CLAUDE_SYNC_LLM", "claude_free_proxy", res)
        return res
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.post("/claude/admin/import-local")
async def claude_admin_import_local(request: Request) -> Dict[str, Any]:
    uid, uname = _require_admin(request)
    body = await _read_json_optional(request)
    source_dir = str(body.get("source_dir") or r"D:\Downloads\claude-free-proxy-main").strip()
    try:
        res = await get_ai_proxy_manager().claude.import_from_local_dir(source_dir)
        _audit(uid, uname, "admin", "CLAUDE_IMPORT_LOCAL", source_dir, {"copied": res.get("copied")})
        return res
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


# ==============================================================================
# Mistral Pool Proxy — 全体登录用户可用（核心反代功能）
# ==============================================================================
@router.get("/mistral/status")
async def mistral_status(request: Request) -> Dict[str, Any]:
    _, _, is_admin = _actor(request)
    st = get_ai_proxy_manager().mistral.status()
    st["is_admin"] = is_admin
    return {"ok": True, **st}


@router.post("/mistral/start")
async def mistral_start(request: Request) -> Dict[str, Any]:
    _actor(request)
    body = await _read_json_optional(request)
    pp = body.get("proxy_port")
    gp = body.get("gui_port")
    try:
        st = await get_ai_proxy_manager().mistral.start(
            proxy_port=int(pp) if pp else None,
            gui_port=int(gp) if gp else None,
        )
        return {"ok": True, **st}
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.post("/mistral/stop")
async def mistral_stop(request: Request) -> Dict[str, Any]:
    _actor(request)
    st = await get_ai_proxy_manager().mistral.stop()
    return {"ok": True, **st}


@router.post("/mistral/restart")
async def mistral_restart(request: Request) -> Dict[str, Any]:
    _actor(request)
    body = await _read_json_optional(request)
    pp = body.get("proxy_port")
    gp = body.get("gui_port")
    try:
        st = await get_ai_proxy_manager().mistral.restart(
            proxy_port=int(pp) if pp else None,
            gui_port=int(gp) if gp else None,
        )
        return {"ok": True, **st}
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.get("/mistral/v1/models")
async def mistral_models(request: Request) -> Response:
    _actor(request)
    try:
        code, headers, content = await get_ai_proxy_manager().mistral.proxy_request("GET", "/v1/models")
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.post("/mistral/v1/chat/completions")
async def mistral_chat_completions(request: Request) -> Response:
    _actor(request)
    body = await _read_json_optional(request)
    mgr = get_ai_proxy_manager().mistral
    try:
        if body.get("stream") is True:
            return StreamingResponse(
                mgr.proxy_stream("POST", "/v1/chat/completions", json_body=body),
                media_type="text/event-stream",
                headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
            )
        code, headers, content = await mgr.proxy_request("POST", "/v1/chat/completions", json_body=body, timeout=240.0)
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.post("/mistral/v1/tools/search")
async def mistral_tools_search(request: Request) -> Response:
    """为 Mistral 反代工作台提供 DuckDuckGo（含自动降级）联网搜索能力。"""
    _actor(request)
    body = await _read_json_optional(request)
    try:
        code, headers, content = await get_ai_proxy_manager().claude.request(
            "POST", "/v1/tools/search", json_body=body, use_admin=True, timeout=60.0
        )
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.get("/mistral/pool")
async def mistral_get_pool(request: Request) -> Response:
    _actor(request)
    try:
        code, headers, content = await get_ai_proxy_manager().mistral.proxy_request("GET", "/admin/pool")
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.post("/mistral/pool/reload")
async def mistral_reload_pool(request: Request) -> Response:
    _actor(request)
    try:
        code, headers, content = await get_ai_proxy_manager().mistral.proxy_request("POST", "/admin/reload")
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.get("/mistral/pool/strategy")
async def mistral_get_strategy(request: Request) -> Response:
    _actor(request)
    try:
        code, headers, content = await get_ai_proxy_manager().mistral.proxy_request("GET", "/admin/strategy")
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.post("/mistral/pool/strategy")
async def mistral_set_strategy(request: Request) -> Response:
    _actor(request)
    body = await _read_json_optional(request)
    try:
        code, headers, content = await get_ai_proxy_manager().mistral.proxy_request("POST", "/admin/strategy", json_body=body)
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.get("/mistral/proxy/key")
async def mistral_get_proxy_key(request: Request) -> Response:
    _actor(request)
    try:
        code, headers, content = await get_ai_proxy_manager().mistral.gui_request("GET", "/api/proxy/key")
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.post("/mistral/proxy/key")
async def mistral_save_proxy_key(request: Request) -> Response:
    _actor(request)
    body = await _read_json_optional(request)
    mgr = get_ai_proxy_manager().mistral
    try:
        code, headers, content = await mgr.gui_request("POST", "/api/proxy/key", json_body=body)
        if code == 200:
            await mgr.trigger_proxy_reload()
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.get("/mistral/proxy/profile")
async def mistral_get_profile(request: Request) -> Response:
    _actor(request)
    try:
        code, headers, content = await get_ai_proxy_manager().mistral.gui_request("GET", "/api/proxy/profile")
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.post("/mistral/proxy/profile")
async def mistral_save_profile(request: Request) -> Response:
    _actor(request)
    body = await _read_json_optional(request)
    mgr = get_ai_proxy_manager().mistral
    try:
        code, headers, content = await mgr.gui_request("POST", "/api/proxy/profile", json_body=body)
        if code == 200:
            await mgr.trigger_proxy_reload()
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.get("/mistral/accounts")
async def mistral_list_accounts(request: Request) -> Response:
    _actor(request)
    try:
        code, headers, content = await get_ai_proxy_manager().mistral.gui_request("GET", "/api/accounts")
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.post("/mistral/accounts/import")
async def mistral_import_accounts(request: Request) -> Response:
    _actor(request)
    body = await _read_json_optional(request)
    mgr = get_ai_proxy_manager().mistral
    try:
        code, headers, content = await mgr.gui_request("POST", "/api/accounts/import", json_body=body)
        if code == 200:
            await mgr.trigger_proxy_reload()
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.get("/mistral/vibe")
async def mistral_vibe_status(request: Request) -> Response:
    _actor(request)
    try:
        code, headers, content = await get_ai_proxy_manager().mistral.gui_request("GET", "/api/vibe")
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.get("/mistral/inspect/report")
async def mistral_inspect_report(request: Request) -> Response:
    _actor(request)
    try:
        code, headers, content = await get_ai_proxy_manager().mistral.gui_request("GET", "/api/inspect/report")
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.get("/mistral/usage")
async def mistral_usage(request: Request) -> JSONResponse:
    _actor(request)
    mgr = get_ai_proxy_manager().mistral
    try:
        code, _, content = await mgr.gui_request("GET", "/api/usage")
        data = json.loads(content.decode("utf-8")) if code == 200 else {}
        live_proxy = None
        if mgr._proxy_proc.is_running():
            pcode, _, pbody = await mgr.proxy_request("GET", "/admin/usage", auto_start=False)
            if pcode == 200:
                live_proxy = json.loads(pbody.decode("utf-8"))
        return JSONResponse(status_code=200, content={
            "file": data.get("file") if isinstance(data, dict) else {},
            "live": live_proxy or (data.get("live") if isinstance(data, dict) else None),
        })
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.get("/mistral/overview")
async def mistral_overview(request: Request) -> Response:
    _, _, is_admin = _actor(request)
    try:
        code, headers, content = await get_ai_proxy_manager().mistral.gui_request("GET", "/api/overview")
        if code == 200 and not is_admin:
            try:
                data = json.loads(content.decode("utf-8"))
                if isinstance(data, dict):
                    data.pop("cards", None)
                    data.pop("batch", None)
                    data.pop("lastResults", None)
                    data["running"] = [
                        r for r in (data.get("running") or [])
                        if isinstance(r, dict) and r.get("action") == "proxy"
                    ]
                    return JSONResponse(status_code=200, content=data)
            except Exception:
                pass
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


# ==============================================================================
# Mistral Pool Proxy — 仅管理员 (admin) 可见可操作：
# 批量自动注册 / 临时邮箱接码 Token 池 / 银行卡池 (cards.txt) / 本地文件 MCP / 底座接入
# ==============================================================================
@router.get("/mistral/admin/cards")
async def mistral_admin_get_cards(request: Request) -> Response:
    _require_admin(request)
    try:
        code, headers, content = await get_ai_proxy_manager().mistral.gui_request("GET", "/api/cards")
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.post("/mistral/admin/cards")
async def mistral_admin_save_cards(request: Request) -> Response:
    uid, uname = _require_admin(request)
    body = await _read_json_optional(request)
    try:
        code, headers, content = await get_ai_proxy_manager().mistral.gui_request("POST", "/api/cards", json_body=body)
        _audit(uid, uname, "admin", "MISTRAL_CARDS_SAVE", "cards.txt")
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.get("/mistral/admin/mail/tokens")
async def mistral_admin_get_tokens(request: Request) -> Response:
    _require_admin(request)
    try:
        code, headers, content = await get_ai_proxy_manager().mistral.gui_request("GET", "/api/mail/tokens")
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.post("/mistral/admin/mail/tokens")
async def mistral_admin_save_tokens(request: Request) -> Response:
    uid, uname = _require_admin(request)
    body = await _read_json_optional(request)
    try:
        code, headers, content = await get_ai_proxy_manager().mistral.gui_request("POST", "/api/mail/tokens", json_body=body)
        _audit(uid, uname, "admin", "MISTRAL_TOKENS_SAVE", "feimao_tokens.txt")
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.post("/mistral/admin/mail/tokens/test")
async def mistral_admin_test_tokens(request: Request) -> Response:
    _require_admin(request)
    body = await _read_json_optional(request)
    try:
        code, headers, content = await get_ai_proxy_manager().mistral.proxy_request("POST", "/admin/tokens/test", json_body=body, timeout=60.0)
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.get("/mistral/admin/register")
async def mistral_admin_list_register(request: Request) -> Response:
    _require_admin(request)
    try:
        code, headers, content = await get_ai_proxy_manager().mistral.proxy_request("GET", "/admin/register")
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.post("/mistral/admin/register")
async def mistral_admin_start_register(request: Request) -> Response:
    uid, uname = _require_admin(request)
    body = await _read_json_optional(request)
    try:
        code, headers, content = await get_ai_proxy_manager().mistral.proxy_request("POST", "/admin/register", json_body=body, timeout=60.0)
        _audit(uid, uname, "admin", "MISTRAL_AUTO_REGISTER", "pool-engine", {"mode": body.get("mode"), "count": body.get("count")})
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.get("/mistral/admin/register/{job_id}")
async def mistral_admin_get_register(job_id: str, request: Request) -> Response:
    _require_admin(request)
    try:
        code, headers, content = await get_ai_proxy_manager().mistral.proxy_request("GET", f"/admin/register/{job_id}")
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.post("/mistral/admin/register/{job_id}/stop")
async def mistral_admin_stop_register(job_id: str, request: Request) -> Response:
    uid, uname = _require_admin(request)
    try:
        code, headers, content = await get_ai_proxy_manager().mistral.proxy_request("POST", f"/admin/register/{job_id}/stop")
        _audit(uid, uname, "admin", "MISTRAL_AUTO_REGISTER_STOP", job_id)
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.post("/mistral/admin/run")
async def mistral_admin_run_task(request: Request) -> Response:
    uid, uname = _require_admin(request)
    body = await _read_json_optional(request)
    try:
        code, headers, content = await get_ai_proxy_manager().mistral.gui_request("POST", "/api/run", json_body=body)
        _audit(uid, uname, "admin", "MISTRAL_BATCH_RUN", str(body.get("action") or "run"))
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.get("/mistral/admin/tasks")
async def mistral_admin_tasks(request: Request) -> Response:
    _require_admin(request)
    try:
        code, headers, content = await get_ai_proxy_manager().mistral.gui_request("GET", "/api/tasks")
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.get("/mistral/admin/tasks/{task_id}/stream")
async def mistral_admin_task_stream(task_id: str, request: Request) -> StreamingResponse:
    _require_admin(request)
    mgr = get_ai_proxy_manager().mistral
    return StreamingResponse(
        mgr.gui_sse_stream(f"/api/tasks/{task_id}/stream"),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/mistral/admin/tasks/{task_id}/stop")
async def mistral_admin_task_stop(task_id: str, request: Request) -> Response:
    uid, uname = _require_admin(request)
    try:
        code, headers, content = await get_ai_proxy_manager().mistral.gui_request("POST", f"/api/tasks/{task_id}/stop")
        _audit(uid, uname, "admin", "MISTRAL_TASK_STOP", task_id)
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.get("/mistral/admin/results")
async def mistral_admin_results(request: Request) -> Response:
    _require_admin(request)
    try:
        code, headers, content = await get_ai_proxy_manager().mistral.gui_request("GET", "/api/results")
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.get("/mistral/admin/logs")
async def mistral_admin_logs(request: Request) -> Response:
    _require_admin(request)
    try:
        code, headers, content = await get_ai_proxy_manager().mistral.gui_request("GET", "/api/logs")
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.get("/mistral/admin/logs/{name}")
async def mistral_admin_log_detail(name: str, request: Request) -> Response:
    _require_admin(request)
    if "/" in name or "\\" in name or ".." in name:
        raise HTTPException(status_code=400, detail="非法日志文件名")
    try:
        code, headers, content = await get_ai_proxy_manager().mistral.gui_request("GET", f"/api/logs/{name}")
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.get("/mistral/admin/configs")
async def mistral_admin_configs(request: Request) -> Response:
    _require_admin(request)
    try:
        code, headers, content = await get_ai_proxy_manager().mistral.gui_request("GET", "/api/configs")
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.get("/mistral/admin/config/detail")
async def mistral_admin_config_detail(request: Request) -> Response:
    _require_admin(request)
    params = dict(request.query_params)
    try:
        code, headers, content = await get_ai_proxy_manager().mistral.gui_request("GET", "/api/config/detail", params=params)
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.post("/mistral/admin/config/save")
async def mistral_admin_config_save(request: Request) -> Response:
    uid, uname = _require_admin(request)
    body = await _read_json_optional(request)
    try:
        code, headers, content = await get_ai_proxy_manager().mistral.gui_request("POST", "/api/config/save", json_body=body)
        _audit(uid, uname, "admin", "MISTRAL_CONFIG_SAVE", str(body.get("file") or ""))
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.post("/mistral/admin/mcp")
async def mistral_admin_mcp(request: Request) -> Response:
    uid, uname = _require_admin(request)
    raw_body = await request.body()
    extra_headers: Dict[str, str] = {"Content-Type": request.headers.get("content-type") or "application/json"}
    accept = request.headers.get("accept")
    if accept:
        extra_headers["Accept"] = accept
    sess = request.headers.get("mcp-session-id")
    if sess:
        extra_headers["Mcp-Session-Id"] = sess
    method_name = ""
    try:
        parsed = json.loads(raw_body.decode("utf-8"))
        if isinstance(parsed, dict):
            method_name = str(parsed.get("method") or "")
    except Exception:
        pass
    try:
        code, headers, content = await get_ai_proxy_manager().mistral.proxy_request(
            "POST", "/mcp", raw_body=raw_body, extra_headers=extra_headers, timeout=60.0
        )
        _audit(uid, uname, "admin", "MISTRAL_MCP_CALL", method_name or "jsonrpc")
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.post("/mistral/admin/sync-llm")
async def mistral_admin_sync_llm(request: Request) -> Dict[str, Any]:
    uid, uname = _require_admin(request)
    reg = _h()._state.get("llm_reg")
    try:
        res = await get_ai_proxy_manager().mistral.sync_to_llm_registry(reg)
        _audit(uid, uname, "admin", "MISTRAL_SYNC_LLM", "mistral_pool_proxy", res)
        return res
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.post("/mistral/admin/import-local")
async def mistral_admin_import_local(request: Request) -> Dict[str, Any]:
    uid, uname = _require_admin(request)
    body = await _read_json_optional(request)
    source_dir = str(body.get("source_dir") or r"D:\Desktop\Mistral").strip()
    try:
        res = await get_ai_proxy_manager().mistral.import_from_local_dir(source_dir)
        _audit(uid, uname, "admin", "MISTRAL_IMPORT_LOCAL", source_dir, {"copied": res.get("copied")})
        return res
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


# ==============================================================================
# DeepSeek Web / Local Proxy — 全体登录用户可用（多租户隔离） + 管理员底座运维
# ==============================================================================
def _ds_pick_credential(reg: Any, uid: str, is_admin: bool, provider_id: str = "deepseek_web") -> Optional[Dict[str, Any]]:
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


@router.get("/deepseek/status")
async def deepseek_plugin_status(request: Request, provider_id: str = "deepseek_web") -> Dict[str, Any]:
    uid, _, is_admin = _actor(request)
    h = _h()
    reg = h._state.get("llm_reg")
    ds = h._state.get("ds_web")

    base_info: Dict[str, Any] = {
        "configured": False,
        "provider_id": provider_id,
        "credentials": [],
        "models": [],
        "sessions": {},
        "session_rows": [],
        "has_bound_account": False,
        "bound_count": 0,
    }
    if reg is not None:
        try:
            base_info = h.deepseek_status(request, provider_id=provider_id)
        except Exception:
            pass

    proxy_provider = reg.get_provider("deepseek_proxy") if reg is not None else None
    proxy_url = (proxy_provider or {}).get("base_url") or "http://127.0.0.1:8761/v1"
    proxy_reachable = False
    proxy_latency_ms = None
    proxy_models: list[str] = []
    if proxy_provider and proxy_provider.get("enabled", True):
        t0 = time.perf_counter()
        try:
            proxy_creds = reg.list_credentials("deepseek_proxy") if reg is not None else []
            headers: Dict[str, str] = {}
            if proxy_creds:
                try:
                    secret = reg.reveal_credential(proxy_creds[0]["id"])
                    if secret:
                        headers["Authorization"] = f"Bearer {secret}"
                except Exception:
                    pass
            async with httpx.AsyncClient(trust_env=False, timeout=2.5) as client:
                r = await client.get(f"{proxy_url.rstrip('/')}/models", headers=headers)
                if r.status_code < 500:
                    proxy_reachable = True
                    proxy_latency_ms = int((time.perf_counter() - t0) * 1000)
                    if r.status_code == 200:
                        data = r.json()
                        proxy_models = [
                            str(m.get("id")) for m in (data.get("data") or [])
                            if isinstance(m, dict) and m.get("id")
                        ]
        except Exception:
            proxy_reachable = False

    return {
        **base_info,
        "ok": True,
        "service": "deepseek.web.proxy",
        "is_admin": is_admin,
        "current_user_id": uid,
        "adapter_ready": ds is not None,
        "proxy_cluster": {
            "configured": proxy_provider is not None,
            "enabled": bool((proxy_provider or {}).get("enabled", False)),
            "provider_id": "deepseek_proxy",
            "base_url": proxy_url,
            "reachable": proxy_reachable,
            "latency_ms": proxy_latency_ms,
            "models": proxy_models,
        },
    }


@router.get("/deepseek/v1/models")
async def deepseek_plugin_models(request: Request) -> Dict[str, Any]:
    _actor(request)
    models = [
        {"id": "default", "object": "model", "owned_by": "deepseek-web", "description": "DeepSeek 快速 (网页端支持思考与联网)"},
        {"id": "expert", "object": "model", "owned_by": "deepseek-web", "description": "DeepSeek 专家 (R1 深度思考)"},
        {"id": "vision", "object": "model", "owned_by": "deepseek-web", "description": "DeepSeek 识图 (图片理解)"},
        {"id": "deepseek-chat", "object": "model", "owned_by": "deepseek-proxy", "description": "DeepSeek Chat (本地反代集群)"},
        {"id": "deepseek-reasoner", "object": "model", "owned_by": "deepseek-proxy", "description": "DeepSeek Reasoner (深度思考映射)"},
    ]
    return {"object": "list", "data": models}


@router.post("/deepseek/v1/tools/search")
async def deepseek_plugin_tools_search(request: Request) -> Response:
    """为 DeepSeek 反代工作台提供 DuckDuckGo（含自动降级）联网搜索能力。"""
    _actor(request)
    body = await _read_json_optional(request)
    try:
        code, headers, content = await get_ai_proxy_manager().claude.request(
            "POST", "/v1/tools/search", json_body=body, use_admin=True, timeout=60.0
        )
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.post("/deepseek/v1/chat/completions")
async def deepseek_plugin_chat_completions(request: Request) -> Response:
    uid, _, is_admin = _actor(request)
    body = await _read_json_optional(request)
    messages = body.get("messages")
    if not isinstance(messages, list) or not messages:
        raise HTTPException(status_code=400, detail="messages 不能为空")

    model = str(body.get("model") or "default").strip()
    stream = bool(body.get("stream", False))
    backend = str(body.get("backend") or "auto").strip().lower()
    thinking = bool(body.get("thinking", True))
    search = bool(body.get("search", False))
    persist_session = bool(body.get("persist_session", False))
    max_tokens = body.get("max_tokens")
    temperature = body.get("temperature")

    h = _h()
    reg = h._state.get("llm_reg")
    ds = h._state.get("ds_web")

    web_cred = _ds_pick_credential(reg, uid, is_admin, "deepseek_web")
    use_web = (backend == "deepseek_web") or (backend == "auto" and web_cred is not None and ds is not None)

    if use_web:
        if ds is None or reg is None:
            raise HTTPException(status_code=503, detail="DeepSeek 网页端 PoW 适配器未初始化")
        if web_cred is None:
            raise HTTPException(
                status_code=400,
                detail="尚未绑定 DeepSeek 网页端账号，请先在「账号接入与凭据」标签页导入 Token 或手机号登录",
            )
        token = reg.reveal_credential(web_cred["id"])
        provider = reg.get_provider("deepseek_web") or {"id": "deepseek_web", "kind": "deepseek_web"}
        uk = f"web:{uid}:plugin_playground" if persist_session else None
        try:
            res = await ds.chat(
                provider,
                web_cred["id"],
                token,
                model,
                messages,
                max_tokens=int(max_tokens) if max_tokens else None,
                temperature=float(temperature) if temperature is not None else None,
                user_key=uk,
                options={"thinking": thinking, "search": search},
            )
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"DeepSeek 网页端调用失败: {exc}") from None

        content = str(res.get("content") or "")
        reasoning = str(res.get("reasoning") or "")
        usage = res.get("usage") or {}
        cid = f"chatcmpl-ds-{uuid.uuid4().hex[:12]}"
        created = int(time.time())

        if stream:
            async def _gen_web_sse():
                if reasoning:
                    chunk_r = {
                        "id": cid,
                        "object": "chat.completion.chunk",
                        "created": created,
                        "model": model,
                        "choices": [{"index": 0, "delta": {"role": "assistant", "reasoning_content": reasoning}, "finish_reason": None}],
                    }
                    yield f"data: {json.dumps(chunk_r, ensure_ascii=False)}\n\n".encode("utf-8")
                chunk_c = {
                    "id": cid,
                    "object": "chat.completion.chunk",
                    "created": created,
                    "model": model,
                    "choices": [{"index": 0, "delta": {"role": "assistant", "content": content}, "finish_reason": "stop"}],
                    "usage": usage,
                }
                yield f"data: {json.dumps(chunk_c, ensure_ascii=False)}\n\n".encode("utf-8")
                yield b"data: [DONE]\n\n"

            return StreamingResponse(
                _gen_web_sse(),
                media_type="text/event-stream",
                headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
            )

        return JSONResponse(
            status_code=200,
            content={
                "id": cid,
                "object": "chat.completion",
                "created": created,
                "model": model,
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
                "backend": "deepseek_web",
            },
        )

    # 否则走本地 deepseek_proxy OpenAI 兼容反代集群 (默认 http://127.0.0.1:8761/v1)
    proxy_provider = reg.get_provider("deepseek_proxy") if reg is not None else None
    if not proxy_provider:
        raise HTTPException(
            status_code=400,
            detail="当前未绑定 DeepSeek 网页端账号，且未配置本地 DeepSeek 反代集群",
        )
    proxy_base = str(proxy_provider.get("base_url") or "http://127.0.0.1:8761/v1").rstrip("/")
    headers = {"Content-Type": "application/json"}
    proxy_creds = reg.list_credentials("deepseek_proxy") if reg is not None else []
    if proxy_creds:
        try:
            sec = reg.reveal_credential(proxy_creds[0]["id"])
            if sec:
                headers["Authorization"] = f"Bearer {sec}"
        except Exception:
            pass
    proxy_model = "deepseek-chat" if model == "default" else model
    fwd_payload = {
        "model": proxy_model,
        "messages": messages,
        "stream": stream,
    }
    if max_tokens is not None:
        fwd_payload["max_tokens"] = max_tokens
    if temperature is not None:
        fwd_payload["temperature"] = temperature

    if stream:
        async def _gen_proxy_sse():
            try:
                async with httpx.AsyncClient(trust_env=False, timeout=240.0) as client:
                    async with client.stream("POST", f"{proxy_base}/chat/completions", json=fwd_payload, headers=headers) as resp:
                        if resp.status_code >= 400:
                            err_b = await resp.aread()
                            yield f"data: {json.dumps({'error': {'status': resp.status_code, 'message': err_b.decode('utf-8', errors='replace')}}, ensure_ascii=False)}\n\n".encode("utf-8")
                            yield b"data: [DONE]\n\n"
                            return
                        async for chunk in resp.aiter_bytes():
                            if chunk:
                                yield chunk
            except Exception as exc:
                yield f"data: {json.dumps({'error': {'message': f'本地 DeepSeek 反代集群不可达 ({proxy_base}): {exc}'}}, ensure_ascii=False)}\n\n".encode("utf-8")
                yield b"data: [DONE]\n\n"

        return StreamingResponse(
            _gen_proxy_sse(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    try:
        async with httpx.AsyncClient(trust_env=False, timeout=240.0) as client:
            resp = await client.post(f"{proxy_base}/chat/completions", json=fwd_payload, headers=headers)
            return _build_response(resp.status_code, dict(resp.headers), resp.content)
    except Exception as exc:
        raise HTTPException(
            status_code=502,
            detail=f"本地 DeepSeek 反代集群不可达 ({proxy_base})，请先绑定 DeepSeek 网页端账号或启动本地 8761 反代: {exc}",
        ) from None


@router.delete("/deepseek/credentials/{cid}")
async def deepseek_plugin_delete_credential(cid: str, request: Request) -> Dict[str, Any]:
    """多租户安全解绑 DeepSeek 网页端凭据：普通用户仅可解绑本人凭据，管理员可解绑任意。"""
    uid, _, is_admin = _actor(request)
    reg = _h()._state.get("llm_reg")
    if reg is None:
        raise HTTPException(status_code=503, detail="LLMRegistry 未初始化")
    creds = reg.list_credentials("deepseek_web")
    target = next((c for c in creds if str(c.get("id")) == cid), None)
    if target is None:
        raise HTTPException(status_code=404, detail="DeepSeek 凭据不存在")
    label = str(target.get("label") or "")
    if not is_admin and not label.startswith(f"[u:{uid}]"):
        raise HTTPException(status_code=403, detail="无权删除其他用户的 DeepSeek 账号凭据")
    await reg.delete_credential(cid)
    return {"ok": True, "deleted": cid}


@router.post("/deepseek/credentials/{cid}/probe")
async def deepseek_plugin_probe_credential(cid: str, request: Request) -> Dict[str, Any]:
    """多租户安全探活 DeepSeek 网页端凭据。"""
    uid, _, is_admin = _actor(request)
    h = _h()
    reg = h._state.get("llm_reg")
    ds = h._state.get("ds_web")
    if reg is None or ds is None:
        raise HTTPException(status_code=503, detail="DeepSeek 适配器未初始化")
    creds = reg.list_credentials("deepseek_web")
    target = next((c for c in creds if str(c.get("id")) == cid), None)
    if target is None:
        raise HTTPException(status_code=404, detail="DeepSeek 凭据不存在")
    label = str(target.get("label") or "")
    if not is_admin and not label.startswith(f"[u:{uid}]"):
        raise HTTPException(status_code=403, detail="无权探测其他用户的 DeepSeek 账号凭据")
    token = reg.reveal_credential(cid)
    res = await ds.probe(cid, token)
    if not res.get("ok"):
        raise HTTPException(status_code=400, detail=res)
    return {"ok": True, "credential_id": cid, "models": res.get("models") or [], "latency_ms": res.get("latency_ms")}


@router.post("/deepseek/admin/proxy-config")
async def deepseek_admin_proxy_config(request: Request) -> Dict[str, Any]:
    """仅管理员：配置本地 DeepSeek 反代集群地址、API Key 与启用状态。"""
    uid, uname = _require_admin(request)
    body = await _read_json_optional(request)
    reg = _h()._state.get("llm_reg")
    if reg is None:
        raise HTTPException(status_code=503, detail="LLMRegistry 未初始化")
    pid = "deepseek_proxy"
    base_url = str(body.get("base_url") or "http://127.0.0.1:8761/v1").strip()
    api_key = str(body.get("api_key") or "").strip()
    enabled = bool(body.get("enabled", True))
    try:
        p = reg.get_provider(pid)
        if not p:
            await reg.add_provider(
                "DeepSeek 反代模型",
                base_url,
                kind="openai_compatible",
                provider_id=pid,
                note="DeepSeek 本地反向代理集群",
                enabled=enabled,
                probe_mode="chat",
            )
        else:
            await reg.update_provider(pid, {"base_url": base_url, "enabled": enabled})
        if api_key:
            existing = reg.list_credentials(pid)
            if existing:
                await reg.replace_credential(existing[0]["id"], api_key)
            else:
                await reg.add_credential(pid, api_key, label="DeepSeek-Proxy-Key")
        _audit(uid, uname, "admin", "DEEPSEEK_PROXY_CONFIG", pid, {"base_url": base_url, "enabled": enabled})
        return {"ok": True, "provider_id": pid, "base_url": base_url, "enabled": enabled}
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.post("/deepseek/admin/sync-llm")
async def deepseek_admin_sync_llm(request: Request) -> Dict[str, Any]:
    """仅管理员：确保 DeepSeek 网页端与本地反代集群模型已同步至控制台 LLMRegistry。"""
    uid, uname = _require_admin(request)
    h = _h()
    reg = h._state.get("llm_reg")
    if reg is None:
        raise HTTPException(status_code=503, detail="LLMRegistry 未初始化")
    try:
        await h._ds_ensure_provider("deepseek_web")
        added_web = await h._ds_ensure_models("deepseek_web")
        pid = "deepseek_proxy"
        if not reg.get_provider(pid):
            await reg.add_provider(
                "DeepSeek 反代模型",
                "http://127.0.0.1:8761/v1",
                kind="openai_compatible",
                provider_id=pid,
                note="宿主机本地 DeepSeek 反向代理服务 (端口 8761)",
                enabled=True,
                probe_mode="chat",
            )
        have_proxy = {m["model_name"] for m in reg.list_models(pid, with_stats=False)}
        added_proxy: list[str] = []
        for mname, dname, prio in (
            ("deepseek-chat", "DeepSeek Chat (反代)", 100),
            ("expert", "DeepSeek 深度思考 (反代)", 90),
        ):
            if mname not in have_proxy:
                await reg.add_model(pid, mname, display_name=dname, enabled=True, priority=prio, max_tokens=4096, temperature=0.6)
                added_proxy.append(mname)
        res = {
            "ok": True,
            "deepseek_web_added": [m.get("model_name") for m in added_web if isinstance(m, dict)],
            "deepseek_proxy_added": added_proxy,
        }
        _audit(uid, uname, "admin", "DEEPSEEK_SYNC_LLM", "deepseek", res)
        return res
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


__all__ = [
    "router",
]
