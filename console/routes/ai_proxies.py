# -*- coding: utf-8 -*-
"""内置 AI 反代插件 (Claude & Mistral) 统一 API 路由与严格 RBAC 门禁。

权限边界（严格双层校验：TokenAuthMiddleware + 本路由 handler）：
1. 所有已登录用户 (VIP0–VIP3 / admin) 均可访问：
   - 脱敏后的反代状态检查（普通用户自动剔除宿主机路径/PID/日志/内部错误明细）
   - 统一出口及各通道的模型列表、在线对话 / 多模态 / Responses / Messages / count_tokens / 联网工具
   - DeepSeek 个人凭据的绑定、探活与解绑（按 ``[u:{uid}]`` 多租户严格隔离）
2. 仅系统管理员 (``role == "admin"``) 可访问（非管理员返回 403 ``ADMIN_REQUIRED``）：
   - 宿主机 Sidecar 进程启停与重启 (``/unified/start-all``, ``/claude/start|stop|restart``, ``/mistral/start|stop|restart``)
   - 全局共享账号池、调度配置、API Key 管理、用量统计、请求日志与操作日志、KYC、体检报告
   - Claude: GitHub 自动检查与安装热更新、浏览器过 CF 验证辅助、写入控制台大模型底座、本机目录迁移
   - Mistral: 批量自动注册与流水线、临时邮箱接码 Token 池、银行卡池、本地文件系统 MCP、写入控制台大模型底座、本机目录迁移
"""
from __future__ import annotations

import ipaddress
import json
import logging
import re
import socket
import time
import uuid
from typing import Any, Dict, Optional, Tuple
from urllib.parse import urljoin, urlparse

import httpx
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse

from ..ai_proxy_manager import get_ai_proxy_manager
from .. import netguard
from .. import proxy_tasks as ptasks

_FAKE_IP_NET = ipaddress.ip_network("198.18.0.0/15")

router = APIRouter(prefix="/api/ai_proxies", tags=["ai_proxies"])
_log = logging.getLogger("console.api")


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

_CLAUDE_ADMIN_ACTIONS = {"cfverify", "cf-verify", "open-web"}
_SAFE_ID_RE = re.compile(r"[A-Za-z0-9._-]{1,128}")


def _validate_id(val: str, field: str = "id") -> str:
    """严格校验路径参数，防止 %3F / # / .. / 斜杠等路径与查询串走私。"""
    s = str(val or "")
    if not _SAFE_ID_RE.fullmatch(s) or ".." in s or s == ".":
        raise HTTPException(status_code=400, detail=f"非法 {field}")
    return s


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
    # 设置开关 (ai.ai_proxy_hub_enabled, 2026-12-12): 管理员可手动整体停用
    # 反代网关中心服务, 对所有角色 (含 admin) fail-closed。
    # 只读已加载的 Settings, 不触发 _settings() 懒初始化 —— 否则会顺带
    # 创建真实 Store, 使下方 get_user_plugins 门禁在原本无 store 的场景
    # (如测试环境) 也开始生效, 误伤未安装插件的普通用户。未加载时按
    # DEFAULTS 默认值 True 放行。
    try:
        _sg = h._state.get("settings")
        _hub_enabled = bool(_sg.get("ai.ai_proxy_hub_enabled", True)) if _sg is not None else True
    except Exception:
        _hub_enabled = True
    if not _hub_enabled:
        raise HTTPException(
            status_code=403,
            detail="AI 反代网关中心服务已在设置中手动关闭 (ai.ai_proxy_hub_enabled=false)",
        )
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
        if st is not None and hasattr(st, "get_user_plugins") and uid:
            user_map = st.get_user_plugins(uid) or {}
            up = user_map.get("ai.proxy.hub")
            if not (up and up.get("installed") and up.get("enabled")):
                raise HTTPException(
                    status_code=403,
                    detail="请先在「插件市场」安装并启用「AI 反代网关中心」后再使用该功能",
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


def _format_reset_ts(ts_val: Any) -> str:
    """将上游秒/毫秒级 resetsAt 时间戳转为人类可读的本地时间串。"""
    try:
        num = float(ts_val)
        if num > 1e12:
            num = num / 1000.0
        if num <= 0:
            return ""
        lt = time.localtime(num)
        now_lt = time.localtime()
        if (lt.tm_year, lt.tm_mon, lt.tm_mday) == (now_lt.tm_year, now_lt.tm_mon, now_lt.tm_mday):
            return time.strftime("%H:%M", lt)
        return time.strftime("%m-%d %H:%M", lt)
    except Exception:
        return ""


def _summarize_account_error(raw: Any) -> str:
    """将上游 Claude/Mistral 账号原始 JSON/HTTP 报错提炼为简明中文故障事项。

    普通用户仅能看到本摘要，不暴露原始 JSON；管理员可同时查看摘要与原始 JSON。
    """
    if raw is None:
        return ""
    if isinstance(raw, dict):
        text = json.dumps(raw, ensure_ascii=False)
    else:
        text = str(raw).strip()
    if not text:
        return ""

    lower = text.lower()
    http_m = re.search(r"\b(400|401|402|403|404|408|429|500|502|503|504)\b", text)
    http_code = int(http_m.group(1)) if http_m else None

    # 解析内嵌 JSON（支持两层转义 JSON，例如 error.message 内再包一层 exceeded_limit）
    resets_at: Any = None
    err_type = ""
    inner_type = ""
    json_idx = text.find("{")
    if json_idx >= 0:
        try:
            obj = json.loads(text[json_idx:])
            if isinstance(obj, dict):
                eobj = obj.get("error") if isinstance(obj.get("error"), dict) else obj
                err_type = str(eobj.get("type") or obj.get("type") or "").lower()
                if eobj.get("resetsAt") or eobj.get("resets_at"):
                    resets_at = eobj.get("resetsAt") or eobj.get("resets_at")
                msg_val = eobj.get("message")
                if isinstance(msg_val, str) and msg_val.strip().startswith("{"):
                    try:
                        inner = json.loads(msg_val)
                        if isinstance(inner, dict):
                            inner_type = str(inner.get("type") or "").lower()
                            if inner.get("resetsAt") or inner.get("resets_at"):
                                resets_at = inner.get("resetsAt") or inner.get("resets_at")
                    except Exception:
                        pass
        except Exception:
            pass
    if resets_at is None:
        rm = re.search(r'resets_?[Aa]t\\?"?\s*:\s*(\d{10,13})', text)
        if rm:
            resets_at = rm.group(1)

    reset_hint = _format_reset_ts(resets_at)
    reset_suffix = f"（预计 {reset_hint} 恢复）" if reset_hint else "（正在冷却恢复中）"

    if (
        http_code == 429
        or "rate_limit" in lower
        or "exceeded_limit" in lower
        or "too many requests" in lower
        or err_type == "rate_limit_error"
        or inner_type == "exceeded_limit"
    ):
        return f"账号额度触发限流{reset_suffix}"
    if (
        "cf_clearance" in lower
        or "cloudflare" in lower
        or "just a moment" in lower
        or "challenge" in lower
    ):
        return "触发 Cloudflare 安全验证，需管理员过 CF 验证"
    if (
        http_code == 401
        or "invalid_session" in lower
        or "session_invalid" in lower
        or "authentication_error" in lower
        or "unauthorized" in lower
        or "invalid api key" in lower
        or "invalid_api_key" in lower
    ):
        return "账号登录凭证已失效，需重新登录或更换账号"
    if (
        http_code == 402
        or "insufficient" in lower
        or "exhausted" in lower
        or "quota" in lower
        or "credit" in lower
        or "budget" in lower
    ):
        return f"账号配额已耗尽{reset_suffix if reset_hint else ''}"
    if http_code == 403 or "forbidden" in lower or "permission" in lower or "disabled" in lower or "banned" in lower:
        return "账号权限受限或组织不可用，请检查账号状态"
    if (
        http_code in (408, 502, 503, 504)
        or "timeout" in lower
        or "timed out" in lower
        or "econnrefused" in lower
        or "econnreset" in lower
        or "fetch failed" in lower
        or "overloaded" in lower
    ):
        return "上游服务连接超时或暂时繁忙，请稍后重试"
    if http_code == 500 or "internal_server_error" in lower:
        return "上游接口返回内部错误，系统将自动切换其它可用账号"
    if "{" in text or "}" in text:
        return f"账号请求异常（HTTP {http_code}），请联系管理员查看详情" if http_code else "账号请求异常，请联系管理员查看详情"
    return text[:96] + ("…" if len(text) > 96 else "")


def _sanitize_account_record(rec: Dict[str, Any], *, is_admin: bool) -> None:
    """对单条反代账号记录应用角色分级的报错展示策略。"""
    raw_err = rec.get("last_error") or rec.get("lastError") or ""
    stats = rec.get("stats")
    if not raw_err and isinstance(stats, dict):
        raw_err = stats.get("lastError") or stats.get("last_error") or ""
    summary = _summarize_account_error(raw_err)
    if summary:
        rec["last_error_summary"] = summary
    if is_admin:
        if raw_err:
            rec["last_error_raw"] = raw_err if isinstance(raw_err, str) else json.dumps(raw_err, ensure_ascii=False)
    else:
        rec.pop("last_error_raw", None)
        if "last_error" in rec and rec["last_error"]:
            rec["last_error"] = summary
        if "lastError" in rec and rec["lastError"]:
            rec["lastError"] = summary
        if isinstance(stats, dict):
            if stats.get("lastError"):
                stats["lastError"] = summary
            if stats.get("last_error"):
                stats["last_error"] = summary


def _sanitize_accounts_response(code: int, headers: Dict[str, str], content: bytes, *, is_admin: bool) -> Response:
    """解析并按角色脱敏反代账号列表/详情 JSON 响应。"""
    if code >= 400 or not content:
        return _build_response(code, headers, content)
    try:
        data = json.loads(content.decode("utf-8"))
    except Exception:
        return _build_response(code, headers, content)

    if isinstance(data, list):
        for item in data:
            if isinstance(item, dict):
                _sanitize_account_record(item, is_admin=is_admin)
    elif isinstance(data, dict):
        for key in ("accounts", "items", "data"):
            arr = data.get(key)
            if isinstance(arr, list):
                for item in arr:
                    if isinstance(item, dict):
                        _sanitize_account_record(item, is_admin=is_admin)
        if any(k in data for k in ("last_error", "lastError", "stats")):
            _sanitize_account_record(data, is_admin=is_admin)
        if not is_admin and data.get("error"):
            data["error"] = _summarize_account_error(data["error"])

    encoded = json.dumps(data, ensure_ascii=False).encode("utf-8")
    return _build_response(code, headers, encoded)


def _validate_public_fetch_url(url_str: str) -> str:
    """对 /v1/tools/fetch 目标 URL 做严格 SSRF 校验，阻断内网/回环/元数据地址；
    兼容本机 Clash/Mihomo TUN 对公网域名返回的 RFC 2544 Fake-IP (198.18.0.0/15)，
    但仍严格阻断任何字面内网/保留/Fake-IP 及 localhost/.local/.internal 主机。
    """
    u = str(url_str or "").strip()
    if not u:
        raise HTTPException(status_code=400, detail="url 不能为空")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in u):
        raise HTTPException(status_code=400, detail="URL 包含非法控制字符")
    try:
        p = urlparse(u)
        _ = p.port
    except ValueError:
        raise HTTPException(status_code=400, detail="URL 格式非法") from None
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
    if (
        "." not in host
        or host == "localhost"
        or host.endswith((".localhost", ".local", ".internal", ".home.arpa", ".lan", ".localdomain"))
    ):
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


async def _check_fetch_redirects(
    url_str: str,
    *,
    max_hops: int = 5,
    client: Optional[httpx.AsyncClient] = None,
) -> str:
    """对公网抓取目标执行逐跳重定向 SSRF 预检，阻断公网 3xx 跳转至内网/元数据地址。"""
    cur = _validate_public_fetch_url(url_str)
    owns_client = client is None
    hc = client or httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=4.0)
    try:
        for hop in range(max_hops + 1):
            try:
                resp = await hc.head(cur, follow_redirects=False)
            except httpx.HTTPError:
                # 直连预检超时或上游仅经 sidecar 代理可达时，不误杀合法公网 URL；
                # 后续转发仍显式关闭重定向 (follow_redirects=False)。
                return cur
            if resp.status_code in (301, 302, 303, 307, 308):
                loc = (resp.headers.get("location") or "").strip()
                if not loc:
                    raise HTTPException(status_code=502, detail="目标重定向缺少 Location 头")
                if hop >= max_hops:
                    raise HTTPException(status_code=400, detail="目标重定向次数过多")
                next_url = urljoin(cur, loc)
                cur = _validate_public_fetch_url(next_url)
                continue
            return cur
        raise HTTPException(status_code=400, detail="目标重定向次数过多")
    finally:
        if owns_client:
            await hc.aclose()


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


def _extract_error_text(content: bytes, fallback: str = "") -> str:
    if not content:
        return fallback
    txt = content.decode("utf-8", errors="replace").strip()
    if not txt:
        return fallback
    try:
        obj = json.loads(txt)
        if isinstance(obj, dict):
            err = obj.get("error")
            if isinstance(err, dict):
                return str(err.get("message") or err.get("detail") or json.dumps(err, ensure_ascii=False))[:2000]
            if err:
                return str(err)[:2000]
            if obj.get("detail"):
                return str(obj["detail"])[:2000]
    except Exception:
        pass
    return txt[:2000]


async def _wrap_sse_with_trace(task_id: str, gen, *, extra_meta: Optional[Dict[str, Any]] = None):
    """透明包装 SSE 字节流：即时透传给客户端，并记录首字耗时、输出文本、推理链、错误与总块数。"""
    chunks = 0
    first_recorded = False
    text_parts: list[str] = []
    reasoning_parts: list[str] = []
    sse_err = ""
    usage_obj: Optional[Dict[str, Any]] = None
    buf = ""
    try:
        async for chunk in gen:
            chunks += 1
            if not first_recorded:
                first_recorded = True
                await ptasks.append_step(
                    task_id,
                    "first_token",
                    "收到上游首包流式响应，正在持续接收输出",
                    status="info",
                    detail=extra_meta,
                )
            if chunk:
                try:
                    buf += chunk.decode("utf-8", errors="ignore")
                    while "\n" in buf:
                        line, buf = buf.split("\n", 1)
                        line = line.strip()
                        if not line.startswith("data:"):
                            continue
                        payload = line[5:].strip()
                        if not payload or payload == "[DONE]":
                            continue
                        try:
                            ev = json.loads(payload)
                        except Exception:
                            continue
                        if isinstance(ev, dict):
                            if ev.get("error"):
                                err_v = ev["error"]
                                sse_err = (
                                    str(err_v.get("message") or json.dumps(err_v, ensure_ascii=False))
                                    if isinstance(err_v, dict)
                                    else str(err_v)
                                )[:2000]
                            if isinstance(ev.get("usage"), dict):
                                usage_obj = ev["usage"]
                            choices = ev.get("choices")
                            if isinstance(choices, list) and choices:
                                delta = choices[0].get("delta") if isinstance(choices[0], dict) else None
                                if isinstance(delta, dict):
                                    if isinstance(delta.get("content"), str) and len(text_parts) < 4000:
                                        text_parts.append(delta["content"])
                                    if isinstance(delta.get("reasoning_content"), str) and len(reasoning_parts) < 4000:
                                        reasoning_parts.append(delta["reasoning_content"])
                            # Anthropic / Responses SSE delta
                            delta_top = ev.get("delta")
                            if isinstance(delta_top, dict):
                                if isinstance(delta_top.get("text"), str) and len(text_parts) < 4000:
                                    text_parts.append(delta_top["text"])
                                elif isinstance(delta_top.get("thinking"), str) and len(reasoning_parts) < 4000:
                                    reasoning_parts.append(delta_top["thinking"])
                            elif isinstance(delta_top, str) and ev.get("type", "").endswith(".delta"):
                                if len(text_parts) < 4000:
                                    text_parts.append(delta_top)
                except Exception:
                    pass
            yield chunk

        full_text = "".join(text_parts)
        full_reasoning = "".join(reasoning_parts)
        resp_obj: Dict[str, Any] = {
            "stream": True,
            "chunks": chunks,
            "text": full_text[:12000],
        }
        if full_reasoning:
            resp_obj["reasoning"] = full_reasoning[:8000]
        if usage_obj:
            resp_obj["usage"] = usage_obj
        if extra_meta:
            resp_obj["meta"] = extra_meta

        if sse_err:
            await ptasks.finish_task(
                task_id,
                status="failed",
                http_status=502,
                response_payload=resp_obj,
                error_detail=sse_err,
                step_message=f"流式响应中上游报错：{sse_err[:240]}",
            )
        else:
            await ptasks.finish_task(
                task_id,
                status="completed",
                http_status=200,
                response_payload=resp_obj,
                step_message=f"流式传输完成（共 {chunks} 个数据块，输出 {len(full_text)} 字）",
            )
    except Exception as exc:
        await ptasks.finish_task(
            task_id,
            status="failed",
            http_status=502,
            error_detail=str(exc)[:2000],
            step_message=f"流式传输异常中断：{exc}",
        )
        raise


# ==================== 全反代统一历史任务与详细过程查询 API ====================


@router.get("/tasks")
async def ai_proxy_tasks_list(
    request: Request,
    provider: str = "",
    status: str = "",
    task_type: str = "",
    q: str = "",
    scope: str = "",
    limit: int = 50,
    offset: int = 0,
) -> Dict[str, Any]:
    """查询反代历史任务列表（多租户隔离：普通用户仅看自己，管理员默认看全站或按 scope=mine 过滤）。"""
    uid, _, is_admin = _actor(request)
    return ptasks.list_tasks(
        uid,
        is_admin,
        provider=provider,
        status=status,
        task_type=task_type,
        q=q,
        scope=scope,
        limit=limit,
        offset=offset,
    )


@router.get("/tasks/{task_id}")
async def ai_proxy_task_detail(task_id: str, request: Request) -> Dict[str, Any]:
    """查询单条历史任务的完整详情（请求参数、逐阶段执行过程时间线、输出内容与错误明细）。"""
    uid, _, is_admin = _actor(request)
    tid = _validate_id(task_id, "task_id")
    item = ptasks.get_task(tid, uid, is_admin)
    if not item:
        raise HTTPException(status_code=404, detail="历史任务不存在或无权查看")
    return {"ok": True, "task": item}


@router.delete("/tasks/{task_id}")
async def ai_proxy_task_delete(task_id: str, request: Request) -> Dict[str, Any]:
    uid, _, is_admin = _actor(request)
    tid = _validate_id(task_id, "task_id")
    ok = await ptasks.delete_task(tid, uid, is_admin)
    if not ok:
        raise HTTPException(status_code=404, detail="历史任务不存在或无权删除")
    return {"ok": True, "deleted": tid}


@router.post("/tasks/clear")
async def ai_proxy_tasks_clear(request: Request) -> Dict[str, Any]:
    uid, _, is_admin = _actor(request)
    body = await _read_json_optional(request)
    provider = str(body.get("provider") or "").strip().lower()
    deleted = await ptasks.clear_tasks(uid, is_admin, provider=provider)
    return {"ok": True, "deleted": deleted}


async def _tools_search_with_fallback(body: Dict[str, Any]) -> Response:
    """优先走 Claude sidecar /v1/tools/search；异常或 HTTP>=500 时降级至 Python DuckDuckGo 搜索器。"""
    try:
        code, headers, content = await get_ai_proxy_manager().claude.request(
            "POST", "/v1/tools/search", json_body=body, use_admin=True, timeout=60.0
        )
        if code < 500:
            return _build_response(code, headers, content)
        _log.warning("[ai_proxies] claude /v1/tools/search 返回 HTTP %d，降级至 Python websearch", code)
    except Exception as exc:
        _log.warning("[ai_proxies] claude /v1/tools/search 不可用，降级至 Python websearch: %s", exc)

    query = str(body.get("query") or body.get("q") or "").strip()
    if not query:
        return JSONResponse(status_code=400, content={"error": "query 不能为空"})
    raw_limit = body.get("max_results") or body.get("count") or body.get("limit") or 5
    try:
        max_results = max(1, min(int(raw_limit), 10))
    except (TypeError, ValueError):
        max_results = 5
    try:
        from ..websearch import get_searcher
        rows = await get_searcher().search(query, max_results=max_results)
        results = [
            {
                **r.to_dict(),
                "summary": r.snippet or r.title,
            }
            for r in rows
        ]
    except Exception as fb_exc:
        _log.warning("[ai_proxies] Python websearch fallback 失败: %s", fb_exc)
        results = []
    return JSONResponse(
        status_code=200,
        content={
            "results": results,
            "provider": "duckduckgo_py_fallback",
        },
    )


_SIDECAR_ADMIN_ONLY_STATUS_FIELDS = (
    "logs_tail",
    "proxy_logs_tail",
    "gui_logs_tail",
    "data_dir",
    "runtime_dir",
    "pid",
    "proxy_pid",
    "gui_pid",
    "cdp_port",
    "chromium_detected",
    "config",
    "last_error",
    "proxy_last_error",
    "gui_last_error",
)


def _sanitize_sidecar_status(st: Dict[str, Any], *, is_admin: bool) -> Dict[str, Any]:
    """对 Sidecar 状态字典按角色脱敏：非管理员隐藏宿主机目录、PID、运行日志与内部错误详情。"""
    out = dict(st)
    if not is_admin:
        for k in _SIDECAR_ADMIN_ONLY_STATUS_FIELDS:
            out.pop(k, None)
    return out


# ==============================================================================
# 统一总览 & 统一聚合出口 (Claude + Mistral + DeepSeek -> 单一免 Key 出口)
# ==============================================================================
@router.get("/status")
async def proxies_overview_status(request: Request) -> Dict[str, Any]:
    _, _, is_admin = _actor(request)
    mgr = get_ai_proxy_manager()
    return {
        "ok": True,
        "is_admin": is_admin,
        "claude": _sanitize_sidecar_status(mgr.claude.status(), is_admin=is_admin),
        "mistral": _sanitize_sidecar_status(mgr.mistral.status(), is_admin=is_admin),
        "muse": _sanitize_sidecar_status(mgr.muse.status(), is_admin=is_admin),
    }


@router.get("/unified/status")
async def unified_outlet_status(request: Request) -> Dict[str, Any]:
    uid, _, is_admin = _actor(request)
    h = _h()
    from ..ai_proxy_unified import unified_status

    return await unified_status(
        uid=uid,
        is_admin=is_admin,
        reg=h._state.get("llm_reg"),
        ds_web=h._state.get("ds_web"),
    )


@router.post("/unified/start-all")
async def unified_outlet_start_all(request: Request) -> Dict[str, Any]:
    uid, uname = _require_admin(request)
    from ..ai_proxy_unified import unified_start_all

    try:
        res = await unified_start_all()
        _audit(uid, uname, "admin", "UNIFIED_START_ALL", "unified", {
            "claude_ok": (res.get("claude") or {}).get("ok"),
            "mistral_ok": (res.get("mistral") or {}).get("ok"),
            "muse_ok": (res.get("muse") or {}).get("ok"),
        })
        return res
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.get("/unified/v1/models")
async def unified_outlet_models(request: Request, live: bool = True) -> Dict[str, Any]:
    uid, _, is_admin = _actor(request)
    h = _h()
    from ..ai_proxy_unified import unified_list_models

    return await unified_list_models(
        uid=uid,
        is_admin=is_admin,
        reg=h._state.get("llm_reg"),
        ds_web=h._state.get("ds_web"),
        live_probe=live,
    )


@router.post("/unified/v1/tools/search")
async def unified_outlet_tools_search(request: Request) -> Response:
    uid, uname, _ = _actor(request)
    body = await _read_json_optional(request)
    tid = await ptasks.start_task(
        owner_id=uid,
        username=uname,
        provider="unified",
        task_type="search",
        endpoint="/unified/v1/tools/search",
        model="web-search",
        title=ptasks.extract_prompt_summary(body, "统一出口联网搜索"),
        request_payload=body,
        initial_step="收到联网搜索请求，准备调用搜索服务",
    )
    try:
        resp = await _tools_search_with_fallback(body)
        prev = ptasks.extract_response_preview(bytes(resp.body or b""))
        await ptasks.finish_task(
            tid,
            status="completed" if resp.status_code < 400 else "failed",
            http_status=resp.status_code,
            response_payload=prev,
            error_detail="" if resp.status_code < 400 else _extract_error_text(bytes(resp.body or b"")),
        )
        return resp
    except Exception as exc:
        await ptasks.finish_task(tid, status="failed", http_status=502, error_detail=str(exc))
        raise


@router.post("/unified/v1/chat/completions")
async def unified_outlet_chat_completions(request: Request) -> Response:
    uid, uname, is_admin = _actor(request)
    body = await _read_json_optional(request)
    h = _h()
    reg = h._state.get("llm_reg")
    ds_web = h._state.get("ds_web")
    from ..ai_proxy_unified import (
        unified_chat_non_stream,
        unified_prepare_stream,
    )

    req_model = str(body.get("model") or "auto")
    is_stream = body.get("stream") is True
    tid = await ptasks.start_task(
        owner_id=uid,
        username=uname,
        provider="unified",
        task_type="chat",
        endpoint="/unified/v1/chat/completions",
        model=req_model,
        title=ptasks.extract_prompt_summary(body, f"统一出口对话 ({req_model})"),
        request_payload=body,
        initial_step=f"收到统一出口对话请求（model={req_model}，stream={is_stream}）",
    )

    if is_stream:
        try:
            provider, concrete_model, gen = await unified_prepare_stream(
                body, uid=uid, is_admin=is_admin, reg=reg, ds_web=ds_web
            )
            await ptasks.append_step(
                tid,
                "route",
                f"智能路由命中通道：{provider} · 实际模型：{concrete_model}",
                status="info",
                model=concrete_model,
                detail={"routed_provider": provider, "concrete_model": concrete_model},
            )
            return StreamingResponse(
                _wrap_sse_with_trace(
                    tid, gen, extra_meta={"routed_provider": provider, "concrete_model": concrete_model}
                ),
                media_type="text/event-stream",
                headers={
                    "Cache-Control": "no-cache",
                    "X-Accel-Buffering": "no",
                    "X-Unified-Provider": provider,
                    "X-Unified-Model": concrete_model,
                    "X-Proxy-Task-Id": tid,
                },
            )
        except ValueError as exc:
            await ptasks.finish_task(tid, status="failed", http_status=400, error_detail=str(exc))
            raise HTTPException(status_code=400, detail=str(exc)) from None
        except RuntimeError as exc:
            await ptasks.finish_task(tid, status="failed", http_status=503, error_detail=str(exc))
            raise HTTPException(status_code=503, detail=str(exc)) from None
        except Exception as exc:
            await ptasks.finish_task(tid, status="failed", http_status=502, error_detail=str(exc))
            raise _safe_proxy_err(exc) from None

    await ptasks.append_step(tid, "dispatch", "开始执行统一出口非流式路由调用", status="info")
    res = await unified_chat_non_stream(body, uid=uid, is_admin=is_admin, reg=reg, ds_web=ds_web)
    if not res.get("ok"):
        status_code = int(res.get("status_code") or 502)
        err_msg = str(res.get("error") or "统一出口调用失败")
        await ptasks.finish_task(tid, status="failed", http_status=status_code, error_detail=err_msg)
        raise HTTPException(status_code=status_code, detail=err_msg)
    routed_p = str(res.get("provider") or "")
    routed_m = str(res.get("model") or req_model)
    await ptasks.append_step(
        tid,
        "route",
        f"智能路由命中通道：{routed_p} · 实际模型：{routed_m}",
        status="info",
        model=routed_m,
    )
    data_bytes = json.dumps(res["data"], ensure_ascii=False).encode("utf-8")
    await ptasks.finish_task(
        tid,
        status="completed",
        http_status=200,
        response_payload=ptasks.extract_response_preview(data_bytes),
    )
    return JSONResponse(
        status_code=200,
        content=res["data"],
        headers={
            "X-Unified-Provider": routed_p,
            "X-Unified-Model": routed_m,
            "X-Proxy-Task-Id": tid,
        },
    )


@router.post("/unified/admin/activate")
async def unified_outlet_admin_activate(request: Request) -> Dict[str, Any]:
    """仅管理员：一键将统一聚合出口注册为全站 LLMRouter 默认优先出口（免 Key / 免 Base URL）。"""
    uid, uname = _require_admin(request)
    body = await _read_json_optional(request)
    sync_all = bool(body.get("sync_all_models", True))
    h = _h()
    reg = h._state.get("llm_reg")
    ds_web = h._state.get("ds_web")
    if reg is None:
        raise HTTPException(status_code=503, detail="LLMRegistry 未初始化")
    from ..ai_proxy_unified import activate_unified_outlet

    try:
        res = await activate_unified_outlet(
            reg, uid=uid, is_admin=True, ds_web=ds_web, sync_all_models=sync_all
        )
        _audit(uid, uname, "admin", "UNIFIED_OUTLET_ACTIVATE", "unified_ai_proxy", {
            "total_enabled_models": res.get("total_enabled_models"),
            "added_models": len(res.get("added_models") or []),
        })
        return res
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


# ==============================================================================
# Claude Free Proxy — 全体登录用户可用（核心反代功能）
# ==============================================================================
@router.get("/claude/status")
async def claude_status(request: Request) -> Dict[str, Any]:
    _, _, is_admin = _actor(request)
    mgr = get_ai_proxy_manager()
    st = _sanitize_sidecar_status(mgr.claude.status(), is_admin=is_admin)
    st["is_admin"] = is_admin
    return {"ok": True, **st}


@router.post("/claude/start")
async def claude_start(request: Request) -> Dict[str, Any]:
    uid, uname = _require_admin(request)
    body = await _read_json_optional(request)
    port = body.get("port")
    try:
        st = await get_ai_proxy_manager().claude.start(port=int(port) if port else None)
        _audit(uid, uname, "admin", "CLAUDE_SIDECAR_START", "claude", {"port": st.get("port")})
        return {"ok": True, **st}
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.post("/claude/stop")
async def claude_stop(request: Request) -> Dict[str, Any]:
    uid, uname = _require_admin(request)
    st = await get_ai_proxy_manager().claude.stop()
    _audit(uid, uname, "admin", "CLAUDE_SIDECAR_STOP", "claude", {"running": st.get("running")})
    return {"ok": True, **st}


@router.post("/claude/restart")
async def claude_restart(request: Request) -> Dict[str, Any]:
    uid, uname = _require_admin(request)
    body = await _read_json_optional(request)
    port = body.get("port")
    try:
        st = await get_ai_proxy_manager().claude.restart(port=int(port) if port else None)
        _audit(uid, uname, "admin", "CLAUDE_SIDECAR_RESTART", "claude", {"port": st.get("port")})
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
    _require_admin(request)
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
    uid, uname, _ = _actor(request)
    body = await _read_json_optional(request)
    mgr = get_ai_proxy_manager().claude
    model = str(body.get("model") or "claude")
    is_stream = body.get("stream") is True
    tid = await ptasks.start_task(
        owner_id=uid,
        username=uname,
        provider="claude",
        task_type="chat",
        endpoint="/claude/v1/chat/completions",
        model=model,
        title=ptasks.extract_prompt_summary(body, f"Claude 对话 ({model})"),
        request_payload=body,
        initial_step=f"转发至 Claude 反代 /v1/chat/completions（stream={is_stream}）",
    )
    try:
        if is_stream:
            return StreamingResponse(
                _wrap_sse_with_trace(
                    tid, mgr.stream_request("POST", "/v1/chat/completions", json_body=body, use_admin=False)
                ),
                media_type="text/event-stream",
                headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "X-Proxy-Task-Id": tid},
            )
        code, headers, content = await mgr.request("POST", "/v1/chat/completions", json_body=body, use_admin=False, timeout=240.0)
        await ptasks.finish_task(
            tid,
            status="completed" if code < 400 else "failed",
            http_status=code,
            response_payload=ptasks.extract_response_preview(content, headers),
            error_detail="" if code < 400 else _extract_error_text(content, f"HTTP {code}"),
        )
        return _build_response(code, headers, content)
    except Exception as exc:
        await ptasks.finish_task(tid, status="failed", http_status=502, error_detail=str(exc))
        raise _safe_proxy_err(exc) from None


@router.post("/claude/v1/responses")
async def claude_responses(request: Request) -> Response:
    uid, uname, _ = _actor(request)
    body = await _read_json_optional(request)
    mgr = get_ai_proxy_manager().claude
    model = str(body.get("model") or "claude")
    is_stream = body.get("stream") is True
    tid = await ptasks.start_task(
        owner_id=uid,
        username=uname,
        provider="claude",
        task_type="responses",
        endpoint="/claude/v1/responses",
        model=model,
        title=ptasks.extract_prompt_summary(body, f"Claude Responses ({model})"),
        request_payload=body,
        initial_step=f"转发至 Claude 反代 /v1/responses（stream={is_stream}）",
    )
    try:
        if is_stream:
            return StreamingResponse(
                _wrap_sse_with_trace(
                    tid, mgr.stream_request("POST", "/v1/responses", json_body=body, use_admin=False)
                ),
                media_type="text/event-stream",
                headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "X-Proxy-Task-Id": tid},
            )
        code, headers, content = await mgr.request("POST", "/v1/responses", json_body=body, use_admin=False, timeout=240.0)
        await ptasks.finish_task(
            tid,
            status="completed" if code < 400 else "failed",
            http_status=code,
            response_payload=ptasks.extract_response_preview(content, headers),
            error_detail="" if code < 400 else _extract_error_text(content, f"HTTP {code}"),
        )
        return _build_response(code, headers, content)
    except Exception as exc:
        await ptasks.finish_task(tid, status="failed", http_status=502, error_detail=str(exc))
        raise _safe_proxy_err(exc) from None


@router.post("/claude/v1/messages")
async def claude_messages(request: Request) -> Response:
    uid, uname, _ = _actor(request)
    body = await _read_json_optional(request)
    mgr = get_ai_proxy_manager().claude
    model = str(body.get("model") or "claude")
    is_stream = body.get("stream") is True
    tid = await ptasks.start_task(
        owner_id=uid,
        username=uname,
        provider="claude",
        task_type="messages",
        endpoint="/claude/v1/messages",
        model=model,
        title=ptasks.extract_prompt_summary(body, f"Claude Messages ({model})"),
        request_payload=body,
        initial_step=f"转发至 Claude 反代 /v1/messages（stream={is_stream}）",
    )
    try:
        if is_stream:
            return StreamingResponse(
                _wrap_sse_with_trace(
                    tid, mgr.stream_request("POST", "/v1/messages", json_body=body, use_admin=False)
                ),
                media_type="text/event-stream",
                headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "X-Proxy-Task-Id": tid},
            )
        code, headers, content = await mgr.request("POST", "/v1/messages", json_body=body, use_admin=False, timeout=240.0)
        await ptasks.finish_task(
            tid,
            status="completed" if code < 400 else "failed",
            http_status=code,
            response_payload=ptasks.extract_response_preview(content, headers),
            error_detail="" if code < 400 else _extract_error_text(content, f"HTTP {code}"),
        )
        return _build_response(code, headers, content)
    except Exception as exc:
        await ptasks.finish_task(tid, status="failed", http_status=502, error_detail=str(exc))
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
    uid, uname, _ = _actor(request)
    body = await _read_json_optional(request)
    tid = await ptasks.start_task(
        owner_id=uid,
        username=uname,
        provider="claude",
        task_type="search",
        endpoint="/claude/v1/tools/search",
        model="web-search",
        title=ptasks.extract_prompt_summary(body, "Claude 联网搜索"),
        request_payload=body,
        initial_step="转发至 Claude 联网搜索工具",
    )
    try:
        code, headers, content = await get_ai_proxy_manager().claude.request("POST", "/v1/tools/search", json_body=body, use_admin=True, timeout=60.0)
        await ptasks.finish_task(
            tid,
            status="completed" if code < 400 else "failed",
            http_status=code,
            response_payload=ptasks.extract_response_preview(content, headers),
            error_detail="" if code < 400 else _extract_error_text(content, f"HTTP {code}"),
        )
        return _build_response(code, headers, content)
    except Exception as exc:
        await ptasks.finish_task(tid, status="failed", http_status=502, error_detail=str(exc))
        raise _safe_proxy_err(exc) from None


@router.post("/claude/v1/tools/fetch")
async def claude_tools_fetch(request: Request) -> Response:
    uid, uname, _ = _actor(request)
    body = await _read_json_optional(request)
    safe_url = await _check_fetch_redirects(str(body.get("url") or ""))
    fwd_body = dict(body)
    fwd_body["url"] = safe_url
    if isinstance(fwd_body.get("urls"), list):
        fwd_body["urls"] = [
            await _check_fetch_redirects(str(item or ""))
            for item in fwd_body["urls"]
        ]
    # 强制禁止上游侧盲目跟随 3xx 跳转，消除 TOCTOU 重定向绕过
    fwd_body["follow_redirects"] = False
    fwd_body["max_redirects"] = 0
    tid = await ptasks.start_task(
        owner_id=uid,
        username=uname,
        provider="claude",
        task_type="fetch",
        endpoint="/claude/v1/tools/fetch",
        model="web-fetch",
        title=ptasks.extract_prompt_summary(fwd_body, "Claude 网页抓取"),
        request_payload=fwd_body,
        initial_step="通过 SSRF 与重定向校验，转发至 Claude 网页抓取工具",
    )
    try:
        code, headers, content = await get_ai_proxy_manager().claude.request("POST", "/v1/tools/fetch", json_body=fwd_body, use_admin=True, timeout=60.0)
        await ptasks.finish_task(
            tid,
            status="completed" if code < 400 else "failed",
            http_status=code,
            response_payload=ptasks.extract_response_preview(content, headers),
            error_detail="" if code < 400 else _extract_error_text(content, f"HTTP {code}"),
        )
        return _build_response(code, headers, content)
    except Exception as exc:
        await ptasks.finish_task(tid, status="failed", http_status=502, error_detail=str(exc))
        raise _safe_proxy_err(exc) from None


@router.get("/claude/v1/accounts")
async def claude_list_accounts(request: Request) -> Response:
    _require_admin(request)
    mgr = get_ai_proxy_manager().claude
    if not mgr._proc.is_running():
        return JSONResponse(status_code=200, content=mgr.offline_list_accounts())
    try:
        code, headers, content = await mgr.request("GET", "/v1/accounts", use_admin=True, auto_start=False)
        return _sanitize_accounts_response(code, headers, content, is_admin=True)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.post("/claude/v1/accounts")
async def claude_add_account(request: Request) -> Response:
    uid, uname = _require_admin(request)
    body = await _read_json_optional(request)
    mgr = get_ai_proxy_manager().claude
    try:
        if not mgr._proc.is_running():
            res = mgr.offline_add_account(body)
            _audit(uid, uname, "admin", "CLAUDE_ADD_ACCOUNT_OFFLINE", "claude.accounts", {"status": 200})
            return JSONResponse(status_code=200, content=res)
        code, headers, content = await mgr.request("POST", "/v1/accounts", json_body=body, use_admin=True, auto_start=False)
        _audit(uid, uname, "admin", "CLAUDE_ADD_ACCOUNT", "claude.accounts", {"status": code})
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.post("/claude/v1/accounts/batch-import")
async def claude_batch_import_accounts(request: Request) -> Response:
    uid, uname = _require_admin(request)
    body = await _read_json_optional(request)
    try:
        code, headers, content = await get_ai_proxy_manager().claude.request("POST", "/v1/accounts/batch-import", json_body=body, use_admin=True, timeout=180.0)
        _audit(uid, uname, "admin", "CLAUDE_BATCH_IMPORT_ACCOUNTS", "claude.accounts", {"status": code})
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.post("/claude/v1/accounts/lookup")
async def claude_lookup_account(request: Request) -> Response:
    uid, uname = _require_admin(request)
    body = await _read_json_optional(request)
    try:
        code, headers, content = await get_ai_proxy_manager().claude.request("POST", "/v1/accounts/lookup", json_body=body, use_admin=True)
        _audit(uid, uname, "admin", "CLAUDE_LOOKUP_ACCOUNT", "claude.accounts", {"status": code})
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.post("/claude/v1/accounts/clear-cooldowns")
async def claude_clear_cooldowns(request: Request) -> Response:
    uid, uname = _require_admin(request)
    body = await _read_json_optional(request)
    try:
        code, headers, content = await get_ai_proxy_manager().claude.request("POST", "/v1/accounts/clear-cooldowns", json_body=body, use_admin=True)
        _audit(uid, uname, "admin", "CLAUDE_CLEAR_COOLDOWNS", "claude.accounts", {"status": code})
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.patch("/claude/v1/accounts/{account_id}")
async def claude_patch_account(account_id: str, request: Request) -> Response:
    uid, uname = _require_admin(request)
    account_id = _validate_id(account_id, "account_id")
    body = await _read_json_optional(request)
    try:
        code, headers, content = await get_ai_proxy_manager().claude.request("PATCH", f"/v1/accounts/{account_id}", json_body=body, use_admin=True)
        _audit(uid, uname, "admin", "CLAUDE_PATCH_ACCOUNT", account_id, {"status": code})
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.delete("/claude/v1/accounts/{account_id}")
async def claude_delete_account(account_id: str, request: Request) -> Response:
    uid, uname = _require_admin(request)
    account_id = _validate_id(account_id, "account_id")
    try:
        code, headers, content = await get_ai_proxy_manager().claude.request("DELETE", f"/v1/accounts/{account_id}", use_admin=True)
        _audit(uid, uname, "admin", "CLAUDE_DELETE_ACCOUNT", account_id, {"status": code})
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.get("/claude/v1/accounts/{account_id}/test")
async def claude_test_account(account_id: str, request: Request) -> Response:
    _require_admin(request)
    account_id = _validate_id(account_id, "account_id")
    params = dict(request.query_params)
    try:
        code, headers, content = await get_ai_proxy_manager().claude.request(
            "GET", f"/v1/accounts/{account_id}/test", params=params, use_admin=True, timeout=90.0
        )
        return _sanitize_accounts_response(code, headers, content, is_admin=True)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.post("/claude/v1/accounts/{account_id}/{action}")
async def claude_account_action(account_id: str, action: str, request: Request) -> Response:
    _require_admin(request)
    account_id = _validate_id(account_id, "account_id")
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
    _require_admin(request)
    params = dict(request.query_params)
    try:
        code, headers, content = await get_ai_proxy_manager().claude.request("GET", "/v1/kyc", params=params, use_admin=True, timeout=90.0)
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.get("/claude/v1/pool")
async def claude_get_pool(request: Request) -> Response:
    _require_admin(request)
    try:
        code, headers, content = await get_ai_proxy_manager().claude.request("GET", "/v1/pool", use_admin=True)
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.api_route("/claude/v1/pool", methods=["POST", "PATCH"])
async def claude_update_pool(request: Request) -> Response:
    uid, uname = _require_admin(request)
    body = await _read_json_optional(request)
    try:
        code, headers, content = await get_ai_proxy_manager().claude.request("POST", "/v1/pool", json_body=body, use_admin=True)
        _audit(uid, uname, "admin", "CLAUDE_UPDATE_POOL", "claude.pool", {"status": code})
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.get("/claude/v1/keys")
async def claude_list_keys(request: Request) -> Response:
    _require_admin(request)
    try:
        code, headers, content = await get_ai_proxy_manager().claude.request("GET", "/v1/keys", use_admin=True)
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.post("/claude/v1/keys")
async def claude_create_key(request: Request) -> Response:
    uid, uname = _require_admin(request)
    body = await _read_json_optional(request)
    try:
        code, headers, content = await get_ai_proxy_manager().claude.request("POST", "/v1/keys", json_body=body, use_admin=True)
        _audit(uid, uname, "admin", "CLAUDE_CREATE_KEY", str(body.get("name") or "claude.keys"), {"role": body.get("role"), "status": code})
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.patch("/claude/v1/keys/{key_id}")
async def claude_update_key(key_id: str, request: Request) -> Response:
    uid, uname = _require_admin(request)
    key_id = _validate_id(key_id, "key_id")
    mgr = get_ai_proxy_manager().claude
    body = await _read_json_optional(request)
    try:
        code, headers, content = await mgr.request("PATCH", f"/v1/keys/{key_id}", json_body=body, use_admin=True)
        _audit(uid, uname, "admin", "CLAUDE_UPDATE_KEY", key_id, {"status": code})
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.delete("/claude/v1/keys/{key_id}")
async def claude_delete_key(key_id: str, request: Request) -> Response:
    uid, uname = _require_admin(request)
    key_id = _validate_id(key_id, "key_id")
    mgr = get_ai_proxy_manager().claude
    try:
        code, headers, content = await mgr.request("DELETE", f"/v1/keys/{key_id}", use_admin=True)
        _audit(uid, uname, "admin", "CLAUDE_DELETE_KEY", key_id, {"status": code})
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.post("/claude/v1/keys/{key_id}/reset")
async def claude_reset_key_usage(key_id: str, request: Request) -> Response:
    uid, uname = _require_admin(request)
    key_id = _validate_id(key_id, "key_id")
    mgr = get_ai_proxy_manager().claude
    try:
        code, headers, content = await mgr.request("POST", f"/v1/keys/{key_id}/reset", use_admin=True)
        _audit(uid, uname, "admin", "CLAUDE_RESET_KEY_USAGE", key_id, {"status": code})
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.get("/claude/v1/usage")
async def claude_usage(request: Request) -> Response:
    _require_admin(request)
    params = dict(request.query_params)
    try:
        code, headers, content = await get_ai_proxy_manager().claude.request("GET", "/v1/usage", params=params, use_admin=True)
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.get("/claude/v1/usage/logs")
async def claude_usage_logs(request: Request) -> Response:
    _require_admin(request)
    params = dict(request.query_params)
    try:
        code, headers, content = await get_ai_proxy_manager().claude.request("GET", "/v1/usage/logs", params=params, use_admin=True)
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.get("/claude/v1/operations")
async def claude_operations(request: Request) -> Response:
    _require_admin(request)
    params = dict(request.query_params)
    try:
        code, headers, content = await get_ai_proxy_manager().claude.request("GET", "/v1/operations", params=params, use_admin=True)
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.post("/claude/v1/operations/clear")
async def claude_operations_clear(request: Request) -> Response:
    uid, uname = _require_admin(request)
    try:
        code, headers, content = await get_ai_proxy_manager().claude.request("POST", "/v1/operations/clear", use_admin=True)
        _audit(uid, uname, "admin", "CLAUDE_OPERATIONS_CLEAR", "claude.operations", {"status": code})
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
    flow_id = _validate_id(flow_id, "flow_id")
    try:
        code, headers, content = await get_ai_proxy_manager().claude.request("GET", f"/v1/cfverify/{flow_id}/state", use_admin=True)
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.post("/claude/admin/cfverify/{flow_id}/cancel")
async def claude_admin_cfverify_cancel(flow_id: str, request: Request) -> Response:
    uid, uname = _require_admin(request)
    flow_id = _validate_id(flow_id, "flow_id")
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
    account_id = _validate_id(account_id, "account_id")
    try:
        code, headers, content = await get_ai_proxy_manager().claude.request("POST", f"/v1/accounts/{account_id}/cfverify", use_admin=True)
        _audit(uid, uname, "admin", "CLAUDE_CF_VERIFY", account_id)
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.post("/claude/admin/accounts/{account_id}/open-web")
async def claude_admin_account_open_web(account_id: str, request: Request) -> Response:
    uid, uname = _require_admin(request)
    account_id = _validate_id(account_id, "account_id")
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
    source_dir = str(body.get("source_dir") or "").strip()
    if not source_dir:
        raise HTTPException(status_code=400, detail="source_dir 不能为空，请显式传入待迁移的本地目录路径")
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
    st = _sanitize_sidecar_status(get_ai_proxy_manager().mistral.status(), is_admin=is_admin)
    st["is_admin"] = is_admin
    return {"ok": True, **st}


@router.post("/mistral/start")
async def mistral_start(request: Request) -> Dict[str, Any]:
    uid, uname = _require_admin(request)
    body = await _read_json_optional(request)
    pp = body.get("proxy_port")
    gp = body.get("gui_port")
    try:
        st = await get_ai_proxy_manager().mistral.start(
            proxy_port=int(pp) if pp else None,
            gui_port=int(gp) if gp else None,
        )
        _audit(uid, uname, "admin", "MISTRAL_SIDECAR_START", "mistral", {"proxy_port": st.get("proxy_port")})
        return {"ok": True, **st}
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.post("/mistral/stop")
async def mistral_stop(request: Request) -> Dict[str, Any]:
    uid, uname = _require_admin(request)
    st = await get_ai_proxy_manager().mistral.stop()
    _audit(uid, uname, "admin", "MISTRAL_SIDECAR_STOP", "mistral", {"proxy_running": st.get("proxy_running")})
    return {"ok": True, **st}


@router.post("/mistral/restart")
async def mistral_restart(request: Request) -> Dict[str, Any]:
    uid, uname = _require_admin(request)
    body = await _read_json_optional(request)
    pp = body.get("proxy_port")
    gp = body.get("gui_port")
    try:
        st = await get_ai_proxy_manager().mistral.restart(
            proxy_port=int(pp) if pp else None,
            gui_port=int(gp) if gp else None,
        )
        _audit(uid, uname, "admin", "MISTRAL_SIDECAR_RESTART", "mistral", {"proxy_port": st.get("proxy_port")})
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
    uid, uname, _ = _actor(request)
    body = await _read_json_optional(request)
    mgr = get_ai_proxy_manager().mistral
    model = str(body.get("model") or "mistral")
    is_stream = body.get("stream") is True
    tid = await ptasks.start_task(
        owner_id=uid,
        username=uname,
        provider="mistral",
        task_type="chat",
        endpoint="/mistral/v1/chat/completions",
        model=model,
        title=ptasks.extract_prompt_summary(body, f"Mistral 对话 ({model})"),
        request_payload=body,
        initial_step=f"转发至 Mistral 反代 /v1/chat/completions（stream={is_stream}）",
    )
    try:
        if is_stream:
            return StreamingResponse(
                _wrap_sse_with_trace(
                    tid, mgr.proxy_stream("POST", "/v1/chat/completions", json_body=body)
                ),
                media_type="text/event-stream",
                headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "X-Proxy-Task-Id": tid},
            )
        code, headers, content = await mgr.proxy_request("POST", "/v1/chat/completions", json_body=body, timeout=240.0)
        await ptasks.finish_task(
            tid,
            status="completed" if code < 400 else "failed",
            http_status=code,
            response_payload=ptasks.extract_response_preview(content, headers),
            error_detail="" if code < 400 else _extract_error_text(content, f"HTTP {code}"),
        )
        return _build_response(code, headers, content)
    except Exception as exc:
        await ptasks.finish_task(tid, status="failed", http_status=502, error_detail=str(exc))
        raise _safe_proxy_err(exc) from None


@router.post("/mistral/v1/tools/search")
async def mistral_tools_search(request: Request) -> Response:
    """为 Mistral 反代工作台提供 DuckDuckGo（含自动降级）联网搜索能力。"""
    uid, uname, _ = _actor(request)
    body = await _read_json_optional(request)
    tid = await ptasks.start_task(
        owner_id=uid,
        username=uname,
        provider="mistral",
        task_type="search",
        endpoint="/mistral/v1/tools/search",
        model="web-search",
        title=ptasks.extract_prompt_summary(body, "Mistral 联网搜索"),
        request_payload=body,
        initial_step="执行 Mistral 工作台联网搜索",
    )
    try:
        resp = await _tools_search_with_fallback(body)
        await ptasks.finish_task(
            tid,
            status="completed" if resp.status_code < 400 else "failed",
            http_status=resp.status_code,
            response_payload=ptasks.extract_response_preview(bytes(resp.body or b"")),
        )
        return resp
    except Exception as exc:
        await ptasks.finish_task(tid, status="failed", http_status=502, error_detail=str(exc))
        raise


@router.get("/mistral/pool")
async def mistral_get_pool(request: Request) -> Response:
    _require_admin(request)
    try:
        code, headers, content = await get_ai_proxy_manager().mistral.proxy_request("GET", "/admin/pool")
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.post("/mistral/pool/reload")
async def mistral_reload_pool(request: Request) -> Response:
    uid, uname = _require_admin(request)
    try:
        code, headers, content = await get_ai_proxy_manager().mistral.proxy_request("POST", "/admin/reload")
        _audit(uid, uname, "admin", "MISTRAL_RELOAD_POOL", "mistral.pool", {"status": code})
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.get("/mistral/pool/strategy")
async def mistral_get_strategy(request: Request) -> Response:
    _require_admin(request)
    try:
        code, headers, content = await get_ai_proxy_manager().mistral.proxy_request("GET", "/admin/strategy")
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.post("/mistral/pool/strategy")
async def mistral_set_strategy(request: Request) -> Response:
    uid, uname = _require_admin(request)
    body = await _read_json_optional(request)
    try:
        code, headers, content = await get_ai_proxy_manager().mistral.proxy_request("POST", "/admin/strategy", json_body=body)
        _audit(uid, uname, "admin", "MISTRAL_SET_STRATEGY", "mistral.pool", {"status": code})
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.get("/mistral/proxy/key")
async def mistral_get_proxy_key(request: Request) -> Response:
    _require_admin(request)
    try:
        code, headers, content = await get_ai_proxy_manager().mistral.gui_request("GET", "/api/proxy/key")
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.post("/mistral/proxy/key")
async def mistral_save_proxy_key(request: Request) -> Response:
    uid, uname = _require_admin(request)
    body = await _read_json_optional(request)
    mgr = get_ai_proxy_manager().mistral
    try:
        code, headers, content = await mgr.gui_request("POST", "/api/proxy/key", json_body=body)
        if code == 200:
            await mgr.trigger_proxy_reload()
        _audit(uid, uname, "admin", "MISTRAL_SAVE_PROXY_KEY", "mistral", {"status": code})
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.get("/mistral/proxy/profile")
async def mistral_get_profile(request: Request) -> Response:
    _require_admin(request)
    try:
        code, headers, content = await get_ai_proxy_manager().mistral.gui_request("GET", "/api/proxy/profile")
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.post("/mistral/proxy/profile")
async def mistral_save_profile(request: Request) -> Response:
    uid, uname = _require_admin(request)
    body = await _read_json_optional(request)
    mgr = get_ai_proxy_manager().mistral
    try:
        code, headers, content = await mgr.gui_request("POST", "/api/proxy/profile", json_body=body)
        if code == 200:
            await mgr.trigger_proxy_reload()
        _audit(uid, uname, "admin", "MISTRAL_SAVE_PROFILE", "mistral.proxy", {"status": code})
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.get("/mistral/accounts")
async def mistral_list_accounts(request: Request) -> Response:
    _require_admin(request)
    try:
        code, headers, content = await get_ai_proxy_manager().mistral.gui_request("GET", "/api/accounts")
        return _sanitize_accounts_response(code, headers, content, is_admin=True)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.post("/mistral/accounts/import")
async def mistral_import_accounts(request: Request) -> Response:
    uid, uname = _require_admin(request)
    body = await _read_json_optional(request)
    mgr = get_ai_proxy_manager().mistral
    try:
        code, headers, content = await mgr.gui_request("POST", "/api/accounts/import", json_body=body)
        if code == 200:
            await mgr.trigger_proxy_reload()
        _audit(uid, uname, "admin", "MISTRAL_IMPORT_ACCOUNTS", "mistral.accounts", {"status": code})
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.get("/mistral/vibe")
async def mistral_vibe_status(request: Request) -> Response:
    _require_admin(request)
    try:
        code, headers, content = await get_ai_proxy_manager().mistral.gui_request("GET", "/api/vibe")
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.get("/mistral/inspect/report")
async def mistral_inspect_report(request: Request) -> Response:
    _require_admin(request)
    try:
        code, headers, content = await get_ai_proxy_manager().mistral.gui_request("GET", "/api/inspect/report")
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.get("/mistral/usage")
async def mistral_usage(request: Request) -> JSONResponse:
    _require_admin(request)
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
                    data.pop("env", None)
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
    job_id = _validate_id(job_id, "job_id")
    try:
        code, headers, content = await get_ai_proxy_manager().mistral.proxy_request("GET", f"/admin/register/{job_id}")
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.post("/mistral/admin/register/{job_id}/stop")
async def mistral_admin_stop_register(job_id: str, request: Request) -> Response:
    uid, uname = _require_admin(request)
    job_id = _validate_id(job_id, "job_id")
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
    task_id = _validate_id(task_id, "task_id")
    mgr = get_ai_proxy_manager().mistral
    return StreamingResponse(
        mgr.gui_sse_stream(f"/api/tasks/{task_id}/stream"),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/mistral/admin/tasks/{task_id}/stop")
async def mistral_admin_task_stop(task_id: str, request: Request) -> Response:
    uid, uname = _require_admin(request)
    task_id = _validate_id(task_id, "task_id")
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
    name = _validate_id(name, "日志文件名")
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
    source_dir = str(body.get("source_dir") or "").strip()
    if not source_dir:
        raise HTTPException(status_code=400, detail="source_dir 不能为空，请显式传入待迁移的本地目录路径")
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
            "base_url": proxy_url if is_admin else "",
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
    uid, uname, _ = _actor(request)
    body = await _read_json_optional(request)
    tid = await ptasks.start_task(
        owner_id=uid,
        username=uname,
        provider="deepseek",
        task_type="search",
        endpoint="/deepseek/v1/tools/search",
        model="web-search",
        title=ptasks.extract_prompt_summary(body, "DeepSeek 联网搜索"),
        request_payload=body,
        initial_step="执行 DeepSeek 工作台联网搜索",
    )
    try:
        resp = await _tools_search_with_fallback(body)
        await ptasks.finish_task(
            tid,
            status="completed" if resp.status_code < 400 else "failed",
            http_status=resp.status_code,
            response_payload=ptasks.extract_response_preview(bytes(resp.body or b"")),
        )
        return resp
    except Exception as exc:
        await ptasks.finish_task(tid, status="failed", http_status=502, error_detail=str(exc))
        raise


@router.post("/deepseek/v1/chat/completions")
async def deepseek_plugin_chat_completions(request: Request) -> Response:
    uid, uname, is_admin = _actor(request)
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

    tid = await ptasks.start_task(
        owner_id=uid,
        username=uname,
        provider="deepseek",
        task_type="chat",
        endpoint="/deepseek/v1/chat/completions",
        model=model,
        title=ptasks.extract_prompt_summary(body, f"DeepSeek 对话 ({model})"),
        request_payload=body,
        initial_step=f"收到 DeepSeek 对话请求（backend={backend}，thinking={thinking}，search={search}）",
    )

    h = _h()
    reg = h._state.get("llm_reg")
    ds = h._state.get("ds_web")

    web_cred = _ds_pick_credential(reg, uid, is_admin, "deepseek_web")
    use_web = (backend == "deepseek_web") or (backend == "auto" and web_cred is not None and ds is not None)

    if use_web:
        if ds is None or reg is None:
            await ptasks.finish_task(tid, status="failed", http_status=503, error_detail="DeepSeek 网页端 PoW 适配器未初始化")
            raise HTTPException(status_code=503, detail="DeepSeek 网页端 PoW 适配器未初始化")
        if web_cred is None:
            msg = "尚未绑定 DeepSeek 网页端账号，请先在「账号接入与凭据」标签页导入 Token 或手机号登录"
            await ptasks.finish_task(tid, status="failed", http_status=400, error_detail=msg)
            raise HTTPException(status_code=400, detail=msg)
        await ptasks.append_step(
            tid,
            "dispatch",
            f"命中 DeepSeek 网页端 PoW 通道（凭据 {web_cred.get('label') or web_cred.get('id')}）",
            status="info",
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
            await ptasks.finish_task(tid, status="failed", http_status=502, error_detail=f"DeepSeek 网页端调用失败: {exc}")
            raise HTTPException(status_code=502, detail=f"DeepSeek 网页端调用失败: {exc}") from None

        content = str(res.get("content") or "")
        reasoning = str(res.get("reasoning") or "")
        usage = res.get("usage") or {}
        cid = f"chatcmpl-ds-{uuid.uuid4().hex[:12]}"
        created = int(time.time())
        await ptasks.finish_task(
            tid,
            status="completed",
            http_status=200,
            response_payload={
                "backend": "deepseek_web",
                "text": content[:12000],
                **({"reasoning": reasoning[:8000]} if reasoning else {}),
                "usage": usage,
            },
            step_message=f"DeepSeek 网页端返回成功（正文 {len(content)} 字，思考 {len(reasoning)} 字）",
        )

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
                headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "X-Proxy-Task-Id": tid},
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
            headers={"X-Proxy-Task-Id": tid},
        )

    # 否则走本地 deepseek_proxy OpenAI 兼容反代集群 (默认 http://127.0.0.1:8761/v1)
    proxy_provider = reg.get_provider("deepseek_proxy") if reg is not None else None
    if not proxy_provider:
        msg = "当前未绑定 DeepSeek 网页端账号，且未配置本地 DeepSeek 反代集群"
        await ptasks.finish_task(tid, status="failed", http_status=400, error_detail=msg)
        raise HTTPException(status_code=400, detail=msg)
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
    await ptasks.append_step(
        tid,
        "dispatch",
        f"转发至本地 DeepSeek 反代集群 {proxy_base}（model={proxy_model}）",
        status="info",
        model=proxy_model,
    )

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
            _wrap_sse_with_trace(tid, _gen_proxy_sse(), extra_meta={"backend": "deepseek_proxy", "proxy_base": proxy_base}),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "X-Proxy-Task-Id": tid},
        )

    try:
        async with httpx.AsyncClient(trust_env=False, timeout=240.0) as client:
            resp = await client.post(f"{proxy_base}/chat/completions", json=fwd_payload, headers=headers)
            await ptasks.finish_task(
                tid,
                status="completed" if resp.status_code < 400 else "failed",
                http_status=resp.status_code,
                response_payload=ptasks.extract_response_preview(resp.content, dict(resp.headers)),
                error_detail="" if resp.status_code < 400 else _extract_error_text(resp.content, f"HTTP {resp.status_code}"),
            )
            return _build_response(resp.status_code, dict(resp.headers), resp.content)
    except Exception as exc:
        msg = f"本地 DeepSeek 反代集群不可达 ({proxy_base})，请先绑定 DeepSeek 网页端账号或启动本地 8761 反代: {exc}"
        await ptasks.finish_task(tid, status="failed", http_status=502, error_detail=msg)
        raise HTTPException(status_code=502, detail=msg) from None


@router.delete("/deepseek/credentials/{cid}")
async def deepseek_plugin_delete_credential(cid: str, request: Request) -> Dict[str, Any]:
    """多租户安全解绑 DeepSeek 网页端凭据：普通用户仅可解绑本人凭据，管理员可解绑任意。"""
    uid, _, is_admin = _actor(request)
    cid = _validate_id(cid, "cid")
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
    cid = _validate_id(cid, "cid")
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


# ==============================================================================
# Muse Multi-Modal Proxy (muse2api: Chat / Text-to-Image / Text-to-Video)
# ==============================================================================
_MUSE_MEDIA_URL_RE = re.compile(r"^https?://(?:127\.0\.0\.1|localhost)(?::\d+)?/v1/media/([A-Za-z0-9._-]{1,128})$")


def _rewrite_muse_media_urls(obj: Any) -> Any:
    """将 Sidecar 返回的 http://127.0.0.1:<port>/v1/media/<name> 重写为控制台受鉴权代理路径。"""
    if isinstance(obj, str):
        m = _MUSE_MEDIA_URL_RE.match(obj.strip())
        if m:
            return f"/api/ai_proxies/muse/v1/media/{m.group(1)}"
        return obj
    if isinstance(obj, list):
        return [_rewrite_muse_media_urls(x) for x in obj]
    if isinstance(obj, dict):
        return {k: _rewrite_muse_media_urls(v) for k, v in obj.items()}
    return obj


def _build_muse_json_response(status: int, headers: Dict[str, str], content: bytes, *, is_admin: bool) -> Response:
    if status >= 400 and not is_admin:
        summary = _summarize_account_error(content.decode("utf-8", errors="replace"))
        return JSONResponse(
            status_code=status,
            content={"error": {"message": summary or f"Muse 反代请求失败 (HTTP {status})"}},
        )
    try:
        parsed = json.loads(content.decode("utf-8", errors="replace"))
        rewritten = _rewrite_muse_media_urls(parsed)
        return JSONResponse(status_code=status, content=rewritten)
    except Exception:
        return _build_response(status, headers, content)


@router.get("/muse/status")
async def muse_status(request: Request) -> Dict[str, Any]:
    _, _, is_admin = _actor(request)
    mgr = get_ai_proxy_manager()
    st = _sanitize_sidecar_status(mgr.muse.status(), is_admin=is_admin)
    st["is_admin"] = is_admin
    return {"ok": True, **st}


@router.post("/muse/start")
async def muse_start(request: Request) -> Dict[str, Any]:
    uid, uname = _require_admin(request)
    body = await _read_json_optional(request)
    port = body.get("port")
    driver = body.get("driver")
    try:
        st = await get_ai_proxy_manager().muse.start(
            port=int(port) if port else None,
            driver=str(driver).strip() if driver else None,
        )
        _audit(uid, uname, "admin", "MUSE_SIDECAR_START", "muse", {"port": st.get("port"), "driver": st.get("driver")})
        return {"ok": True, **st}
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.post("/muse/stop")
async def muse_stop(request: Request) -> Dict[str, Any]:
    uid, uname = _require_admin(request)
    st = await get_ai_proxy_manager().muse.stop()
    _audit(uid, uname, "admin", "MUSE_SIDECAR_STOP", "muse", {"running": st.get("running")})
    return {"ok": True, **st}


@router.post("/muse/restart")
async def muse_restart(request: Request) -> Dict[str, Any]:
    uid, uname = _require_admin(request)
    body = await _read_json_optional(request)
    port = body.get("port")
    driver = body.get("driver")
    try:
        st = await get_ai_proxy_manager().muse.restart(
            port=int(port) if port else None,
            driver=str(driver).strip() if driver else None,
        )
        _audit(uid, uname, "admin", "MUSE_SIDECAR_RESTART", "muse", {"port": st.get("port"), "driver": st.get("driver")})
        return {"ok": True, **st}
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.get("/muse/v1/models")
async def muse_models(request: Request) -> Response:
    _, _, is_admin = _actor(request)
    mgr = get_ai_proxy_manager().muse
    if not mgr.status().get("running"):
        return JSONResponse(
            status_code=200,
            content={
                "object": "list",
                "data": [
                    {"id": "muse-chat", "object": "model", "owned_by": "muse", "kind": "chat", "description": "Default muse.ai assistant"},
                    {"id": "muse-image", "object": "model", "owned_by": "muse", "kind": "image", "description": "Text-to-image / image editing"},
                    {"id": "muse-video", "object": "model", "owned_by": "muse", "kind": "video", "description": "Text-to-video / image-to-video"},
                ],
                "offline_catalog": True,
            },
        )
    try:
        code, headers, content = await mgr.request("GET", "/v1/models", timeout=15.0, auto_start=False)
        return _build_muse_json_response(code, headers, content, is_admin=is_admin)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.post("/muse/v1/tools/search")
async def muse_tools_search(request: Request) -> Response:
    uid, uname, _ = _actor(request)
    body = await _read_json_optional(request)
    tid = await ptasks.start_task(
        owner_id=uid,
        username=uname,
        provider="muse",
        task_type="search",
        endpoint="/muse/v1/tools/search",
        model="web-search",
        title=ptasks.extract_prompt_summary(body, "Muse 联网搜索"),
        request_payload=body,
        initial_step="执行 Muse 工作台联网搜索",
    )
    try:
        resp = await _tools_search_with_fallback(body)
        await ptasks.finish_task(
            tid,
            status="completed" if resp.status_code < 400 else "failed",
            http_status=resp.status_code,
            response_payload=ptasks.extract_response_preview(bytes(resp.body or b"")),
        )
        return resp
    except Exception as exc:
        await ptasks.finish_task(tid, status="failed", http_status=502, error_detail=str(exc))
        raise


@router.post("/muse/v1/chat/completions")
async def muse_chat_completions(request: Request) -> Response:
    uid, uname, is_admin = _actor(request)
    body = await _read_json_optional(request)
    if not isinstance(body.get("messages"), list) or not body["messages"]:
        raise HTTPException(status_code=400, detail="messages 不能为空")
    # 多租户会话隔离：若前端传入 session affinity user，强制加租户前缀防止跨用户串话
    raw_user = str(body.get("user") or "").strip()
    if raw_user:
        body["user"] = f"u:{uid}:{raw_user[:48]}"

    model = str(body.get("model") or "muse-chat")
    is_stream = body.get("stream") is True
    tid = await ptasks.start_task(
        owner_id=uid,
        username=uname,
        provider="muse",
        task_type="chat",
        endpoint="/muse/v1/chat/completions",
        model=model,
        title=ptasks.extract_prompt_summary(body, f"Muse 对话 ({model})"),
        request_payload=body,
        initial_step=f"收到 Muse 对话请求（model={model}，stream={is_stream}）",
    )

    if body.get("web_search") is True:
        await ptasks.append_step(tid, "web_search", "已启用联网搜索，正在检索实时网页资料并注入上下文", status="info")
        from ..ai_proxy_unified import _enrich_messages_with_search
        body["messages"], _ = await _enrich_messages_with_search(body["messages"])
    body.pop("web_search", None)

    mgr = get_ai_proxy_manager().muse
    await ptasks.append_step(tid, "dispatch", "转发至 Muse Sidecar /v1/chat/completions", status="info")
    if is_stream:
        from ..ai_proxy_unified import _sanitize_sse_error_chunk

        async def _gen():
            async for chunk in mgr.stream_request("POST", "/v1/chat/completions", json_body=body, timeout=300.0):
                if not is_admin and chunk.startswith(b"data:") and b'"error"' in chunk:
                    yield _sanitize_sse_error_chunk(chunk)
                else:
                    yield chunk

        return StreamingResponse(
            _wrap_sse_with_trace(tid, _gen()),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "X-Proxy-Task-Id": tid},
        )
    try:
        code, headers, content = await mgr.request("POST", "/v1/chat/completions", json_body=body, timeout=300.0)
        await ptasks.finish_task(
            tid,
            status="completed" if code < 400 else "failed",
            http_status=code,
            response_payload=ptasks.extract_response_preview(content, headers),
            error_detail="" if code < 400 else _extract_error_text(content, f"HTTP {code}"),
        )
        return _build_muse_json_response(code, headers, content, is_admin=is_admin)
    except Exception as exc:
        await ptasks.finish_task(tid, status="failed", http_status=502, error_detail=str(exc))
        raise _safe_proxy_err(exc) from None


@router.post("/muse/v1/images/generations")
async def muse_images_generations(request: Request) -> Response:
    uid, uname, is_admin = _actor(request)
    body = await _read_json_optional(request)
    if not str(body.get("prompt") or "").strip():
        raise HTTPException(status_code=400, detail="prompt 不能为空")
    model = str(body.get("model") or "muse-image")
    tid = await ptasks.start_task(
        owner_id=uid,
        username=uname,
        provider="muse",
        task_type="image",
        endpoint="/muse/v1/images/generations",
        model=model,
        title=ptasks.extract_prompt_summary(body, "Muse 文生图"),
        request_payload=body,
        initial_step=f"提交 Muse 文生图任务（size={body.get('size') or 'default'}）",
    )
    try:
        code, headers, content = await get_ai_proxy_manager().muse.request(
            "POST", "/v1/images/generations", json_body=body, timeout=300.0
        )
        prev = ptasks.extract_response_preview(content, headers)
        up_tid = str(prev.get("upstream_task_id") or "")
        up_status = str(prev.get("upstream_status") or "").lower()
        is_async_pending = code < 400 and bool(up_tid) and up_status in ("queued", "running", "in_progress", "pending")
        await ptasks.finish_task(
            tid,
            status="running" if is_async_pending else ("completed" if code < 400 else "failed"),
            http_status=code,
            response_payload=prev,
            upstream_task_id=up_tid,
            error_detail="" if code < 400 else _extract_error_text(content, f"HTTP {code}"),
        )
        if not is_async_pending:
            if code < 400:
                _notify(uid, "success", "ai_proxy", "Muse 文生图生成完成", f"模型 {model} 图片生成已完成", payload={"task_id": tid, "model": model})
            else:
                _notify(uid, "error", "ai_proxy", "Muse 文生图生成失败", _extract_error_text(content, f"HTTP {code}")[:200], payload={"task_id": tid, "http_status": code})
        return _build_muse_json_response(code, headers, content, is_admin=is_admin)
    except Exception as exc:
        await ptasks.finish_task(tid, status="failed", http_status=502, error_detail=str(exc))
        _notify(uid, "error", "ai_proxy", "Muse 文生图请求异常", str(exc)[:200], payload={"task_id": tid})
        raise _safe_proxy_err(exc) from None


@router.get("/muse/v1/images/generations/{task_id}")
async def muse_images_task(task_id: str, request: Request) -> Response:
    uid, _, is_admin = _actor(request)
    tid = _validate_id(task_id, "task_id")
    try:
        code, headers, content = await get_ai_proxy_manager().muse.request(
            "GET", f"/v1/images/generations/{tid}", timeout=30.0, auto_start=False
        )
        prev = ptasks.extract_response_preview(content, headers)
        up_status = str(prev.get("upstream_status") or ("completed" if code < 400 else "failed"))
        err_txt = "" if code < 400 and up_status not in ("failed", "error") else _extract_error_text(content)
        await ptasks.update_upstream_task(
            tid,
            uid,
            upstream_status=up_status,
            progress=prev.get("progress") if isinstance(prev.get("progress"), (int, float)) else None,
            response_payload=prev,
            error_detail=err_txt,
        )
        st_l = up_status.lower()
        if code < 400 and st_l in ("completed", "succeeded", "done"):
            _notify(uid, "success", "ai_proxy", "Muse 异步文生图已完成", f"任务 {tid} 已渲染完成", payload={"task_id": tid}, dedup_key=f"muse_img_done:{tid}")
        elif code >= 400 or st_l in ("failed", "error"):
            _notify(uid, "error", "ai_proxy", "Muse 异步文生图失败", (err_txt or f"HTTP {code}")[:200], payload={"task_id": tid}, dedup_key=f"muse_img_err:{tid}")
        return _build_muse_json_response(code, headers, content, is_admin=is_admin)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.post("/muse/v1/videos")
async def muse_videos_create(request: Request) -> Response:
    uid, uname, is_admin = _actor(request)
    body = await _read_json_optional(request)
    if not str(body.get("prompt") or "").strip():
        raise HTTPException(status_code=400, detail="prompt 不能为空")
    model = str(body.get("model") or "muse-video")
    tid = await ptasks.start_task(
        owner_id=uid,
        username=uname,
        provider="muse",
        task_type="video",
        endpoint="/muse/v1/videos",
        model=model,
        title=ptasks.extract_prompt_summary(body, "Muse 文生视频"),
        request_payload=body,
        initial_step=f"提交 Muse 文生视频异步任务（size={body.get('size') or 'default'}，duration={body.get('duration') or '按内容自动'}）",
    )
    try:
        code, headers, content = await get_ai_proxy_manager().muse.request(
            "POST", "/v1/videos", json_body=body, timeout=60.0
        )
        prev = ptasks.extract_response_preview(content, headers)
        up_tid = str(prev.get("upstream_task_id") or "")
        up_status = str(prev.get("upstream_status") or "").lower()
        is_async_pending = code < 400 and bool(up_tid) and up_status not in ("completed", "failed", "error")
        await ptasks.finish_task(
            tid,
            status="running" if is_async_pending else ("completed" if code < 400 else "failed"),
            http_status=code,
            response_payload=prev,
            upstream_task_id=up_tid,
            error_detail="" if code < 400 else _extract_error_text(content, f"HTTP {code}"),
            step_message=f"已创建上游异步视频任务 {up_tid}，等待渲染轮询" if is_async_pending else "",
        )
        if not is_async_pending:
            if code < 400:
                _notify(uid, "success", "ai_proxy", "Muse 文生视频生成完成", f"模型 {model} 视频生成已完成", payload={"task_id": tid, "model": model})
            else:
                _notify(uid, "error", "ai_proxy", "Muse 文生视频生成失败", _extract_error_text(content, f"HTTP {code}")[:200], payload={"task_id": tid, "http_status": code})
        return _build_muse_json_response(code, headers, content, is_admin=is_admin)
    except Exception as exc:
        await ptasks.finish_task(tid, status="failed", http_status=502, error_detail=str(exc))
        _notify(uid, "error", "ai_proxy", "Muse 文生视频请求异常", str(exc)[:200], payload={"task_id": tid})
        raise _safe_proxy_err(exc) from None


@router.get("/muse/v1/videos/{task_id}")
async def muse_videos_task(task_id: str, request: Request) -> Response:
    uid, _, is_admin = _actor(request)
    tid = _validate_id(task_id, "task_id")
    try:
        code, headers, content = await get_ai_proxy_manager().muse.request(
            "GET", f"/v1/videos/{tid}", timeout=30.0, auto_start=False
        )
        prev = ptasks.extract_response_preview(content, headers)
        up_status = str(prev.get("upstream_status") or ("completed" if code < 400 else "failed"))
        err_txt = "" if code < 400 and up_status not in ("failed", "error") else _extract_error_text(content)
        await ptasks.update_upstream_task(
            tid,
            uid,
            upstream_status=up_status,
            progress=prev.get("progress") if isinstance(prev.get("progress"), (int, float)) else None,
            response_payload=prev,
            error_detail=err_txt,
        )
        st_l = up_status.lower()
        if code < 400 and st_l in ("completed", "succeeded", "done"):
            _notify(uid, "success", "ai_proxy", "Muse 异步文生视频已完成", f"视频任务 {tid} 已渲染完成", payload={"task_id": tid}, dedup_key=f"muse_vid_done:{tid}")
        elif code >= 400 or st_l in ("failed", "error"):
            _notify(uid, "error", "ai_proxy", "Muse 异步文生视频失败", (err_txt or f"HTTP {code}")[:200], payload={"task_id": tid}, dedup_key=f"muse_vid_err:{tid}")
        return _build_muse_json_response(code, headers, content, is_admin=is_admin)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.get("/muse/v1/media/{name}")
async def muse_media_proxy(name: str, request: Request) -> Response:
    _actor(request)
    safe_name = _validate_id(name, "name")
    try:
        code, headers, content = await get_ai_proxy_manager().muse.request(
            "GET", f"/v1/media/{safe_name}", timeout=60.0, auto_start=False
        )
        ctype = headers.get("content-type") or "application/octet-stream"
        return Response(
            content=content,
            status_code=code,
            media_type=ctype.split(";")[0].strip(),
            headers={
                "Cache-Control": "private, max-age=3600",
                "X-Content-Type-Options": "nosniff",
            },
        )
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


# ---------------- Muse Admin Privileged Routes (ADMIN_REQUIRED) ----------------


@router.get("/muse/admin/config")
async def muse_admin_config_get(request: Request) -> Dict[str, Any]:
    _require_admin(request)
    mgr = get_ai_proxy_manager().muse
    return {
        "ok": True,
        "config": mgr.get_config(),
        "running": mgr.status().get("running", False),
    }


@router.post("/muse/admin/config")
async def muse_admin_config_save(request: Request) -> Dict[str, Any]:
    uid, uname = _require_admin(request)
    body = await _read_json_optional(request)
    auto_restart = bool(body.pop("restart", False))
    mgr = get_ai_proxy_manager().muse
    try:
        cfg = mgr.save_config(body)
        restarted = False
        if auto_restart and mgr.status().get("running"):
            await mgr.restart(port=cfg.get("port"), driver=cfg.get("driver"))
            restarted = True
        _audit(uid, uname, "admin", "MUSE_CONFIG_SAVE", "muse", {"driver": cfg.get("driver"), "restarted": restarted})
        return {"ok": True, "config": cfg, "restarted": restarted}
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.get("/muse/admin/status")
async def muse_admin_status(request: Request) -> Response:
    _require_admin(request)
    try:
        code, headers, content = await get_ai_proxy_manager().muse.request(
            "GET", "/admin/status", timeout=20.0, auto_start=False
        )
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.get("/muse/admin/accounts")
async def muse_admin_accounts_list(request: Request) -> Response:
    _require_admin(request)
    mgr = get_ai_proxy_manager().muse
    if not mgr._proc.is_running():
        return JSONResponse(status_code=200, content=mgr.offline_list_accounts())
    try:
        code, headers, content = await mgr.request(
            "GET", "/admin/accounts", timeout=20.0, auto_start=False
        )
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.post("/muse/admin/accounts")
async def muse_admin_accounts_create(request: Request) -> Response:
    uid, uname = _require_admin(request)
    body = await _read_json_optional(request)
    mgr = get_ai_proxy_manager().muse
    try:
        if not mgr._proc.is_running():
            res = mgr.offline_add_account(body)
            _audit(uid, uname, "admin", "MUSE_ACCOUNT_ADD_OFFLINE", str(body.get("label") or "muse"), {"status": 200})
            return JSONResponse(status_code=200, content=res)
        code, headers, content = await mgr.request(
            "POST", "/admin/accounts", json_body=body, timeout=30.0, auto_start=False
        )
        _audit(uid, uname, "admin", "MUSE_ACCOUNT_ADD", str(body.get("label") or "muse"), {"status": code})
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.post("/muse/admin/accounts/import")
async def muse_admin_accounts_import(request: Request) -> Response:
    uid, uname = _require_admin(request)
    body = await _read_json_optional(request)
    mgr = get_ai_proxy_manager().muse
    try:
        if not mgr._proc.is_running():
            res = mgr.offline_import_accounts(body)
            _audit(uid, uname, "admin", "MUSE_ACCOUNTS_IMPORT_OFFLINE", "muse", {"count": len(body.get("accounts") or [])})
            return JSONResponse(status_code=200, content=res)
        code, headers, content = await mgr.request(
            "POST", "/admin/accounts/import", json_body=body, timeout=45.0, auto_start=False
        )
        _audit(uid, uname, "admin", "MUSE_ACCOUNTS_IMPORT", "muse", {"count": len(body.get("accounts") or []), "status": code})
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.patch("/muse/admin/accounts/{account_id}")
async def muse_admin_accounts_update(account_id: str, request: Request) -> Response:
    uid, uname = _require_admin(request)
    aid = _validate_id(account_id, "account_id")
    body = await _read_json_optional(request)
    mgr = get_ai_proxy_manager().muse
    try:
        if not mgr._proc.is_running():
            res = mgr.offline_update_account(aid, body)
            _audit(uid, uname, "admin", "MUSE_ACCOUNT_UPDATE_OFFLINE", aid, {"status": 200})
            return JSONResponse(status_code=200, content=res)
        code, headers, content = await mgr.request(
            "PATCH", f"/admin/accounts/{aid}", json_body=body, timeout=20.0, auto_start=False
        )
        _audit(uid, uname, "admin", "MUSE_ACCOUNT_UPDATE", aid, {"status": code})
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.delete("/muse/admin/accounts/{account_id}")
async def muse_admin_accounts_delete(account_id: str, request: Request) -> Response:
    uid, uname = _require_admin(request)
    aid = _validate_id(account_id, "account_id")
    mgr = get_ai_proxy_manager().muse
    try:
        if not mgr._proc.is_running():
            res = mgr.offline_delete_account(aid)
            _audit(uid, uname, "admin", "MUSE_ACCOUNT_DELETE_OFFLINE", aid, {"status": 200})
            return JSONResponse(status_code=200, content=res)
        code, headers, content = await mgr.request(
            "DELETE", f"/admin/accounts/{aid}", timeout=20.0, auto_start=False
        )
        _audit(uid, uname, "admin", "MUSE_ACCOUNT_DELETE", aid, {"status": code})
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.post("/muse/admin/accounts/{account_id}/reset")
async def muse_admin_accounts_reset(account_id: str, request: Request) -> Response:
    uid, uname = _require_admin(request)
    aid = _validate_id(account_id, "account_id")
    try:
        code, headers, content = await get_ai_proxy_manager().muse.request(
            "POST", f"/admin/accounts/{aid}/reset", timeout=20.0
        )
        _audit(uid, uname, "admin", "MUSE_ACCOUNT_RESET", aid, {"status": code})
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.post("/muse/admin/accounts/{account_id}/renew")
async def muse_admin_accounts_renew(account_id: str, request: Request) -> Response:
    uid, uname = _require_admin(request)
    aid = _validate_id(account_id, "account_id")
    try:
        code, headers, content = await get_ai_proxy_manager().muse.request(
            "POST", f"/admin/accounts/{aid}/renew", timeout=60.0
        )
        _audit(uid, uname, "admin", "MUSE_ACCOUNT_RENEW", aid, {"status": code})
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.get("/muse/admin/accounts/{account_id}/quota")
async def muse_admin_accounts_quota(account_id: str, request: Request, refresh: bool = False) -> Response:
    _require_admin(request)
    aid = _validate_id(account_id, "account_id")
    try:
        code, headers, content = await get_ai_proxy_manager().muse.request(
            "GET", f"/admin/accounts/{aid}/quota", params={"refresh": "true" if refresh else "false"}, timeout=60.0
        )
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.get("/muse/admin/keys")
async def muse_admin_keys_list(request: Request) -> Response:
    _require_admin(request)
    try:
        code, headers, content = await get_ai_proxy_manager().muse.request(
            "GET", "/admin/keys", timeout=20.0, auto_start=False
        )
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.post("/muse/admin/keys")
async def muse_admin_keys_create(request: Request) -> Response:
    uid, uname = _require_admin(request)
    body = await _read_json_optional(request)
    try:
        code, headers, content = await get_ai_proxy_manager().muse.request(
            "POST", "/admin/keys", json_body=body, timeout=20.0
        )
        _audit(uid, uname, "admin", "MUSE_KEY_CREATE", str(body.get("name") or "key"), {"status": code})
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.patch("/muse/admin/keys/{key_id}")
async def muse_admin_keys_update(key_id: str, request: Request) -> Response:
    uid, uname = _require_admin(request)
    kid = _validate_id(key_id, "key_id")
    body = await _read_json_optional(request)
    try:
        code, headers, content = await get_ai_proxy_manager().muse.request(
            "PATCH", f"/admin/keys/{kid}", json_body=body, timeout=20.0
        )
        _audit(uid, uname, "admin", "MUSE_KEY_UPDATE", kid, {"status": code})
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.delete("/muse/admin/keys/{key_id}")
async def muse_admin_keys_delete(key_id: str, request: Request) -> Response:
    uid, uname = _require_admin(request)
    kid = _validate_id(key_id, "key_id")
    try:
        code, headers, content = await get_ai_proxy_manager().muse.request(
            "DELETE", f"/admin/keys/{kid}", timeout=20.0
        )
        _audit(uid, uname, "admin", "MUSE_KEY_DELETE", kid, {"status": code})
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.get("/muse/admin/tasks")
async def muse_admin_tasks_list(request: Request, limit: int = 60) -> Response:
    _require_admin(request)
    try:
        code, headers, content = await get_ai_proxy_manager().muse.request(
            "GET", "/admin/tasks", params={"limit": max(1, min(int(limit or 60), 200))}, timeout=20.0, auto_start=False
        )
        return _build_muse_json_response(code, headers, content, is_admin=True)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.post("/muse/admin/tasks/{task_id}/cancel")
async def muse_admin_tasks_cancel(task_id: str, request: Request) -> Response:
    uid, uname = _require_admin(request)
    tid = _validate_id(task_id, "task_id")
    try:
        code, headers, content = await get_ai_proxy_manager().muse.request(
            "POST", f"/admin/tasks/{tid}/cancel", timeout=20.0
        )
        _audit(uid, uname, "admin", "MUSE_TASK_CANCEL", tid, {"status": code})
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.get("/muse/admin/requests")
async def muse_admin_requests_list(request: Request, limit: int = 80, hide_polls: bool = True) -> Response:
    _require_admin(request)
    try:
        code, headers, content = await get_ai_proxy_manager().muse.request(
            "GET",
            "/admin/requests",
            params={"limit": max(1, min(int(limit or 80), 300)), "hide_polls": "true" if hide_polls else "false"},
            timeout=20.0,
            auto_start=False,
        )
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.get("/muse/admin/stats")
async def muse_admin_stats(request: Request, window: str = "24h") -> Response:
    _require_admin(request)
    win = window if window in ("1h", "24h", "7d") else "24h"
    try:
        code, headers, content = await get_ai_proxy_manager().muse.request(
            "GET", "/admin/stats", params={"window": win}, timeout=20.0, auto_start=False
        )
        return _build_response(code, headers, content)
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.get("/muse/admin/extension.zip")
async def muse_admin_extension_zip(request: Request) -> Response:
    _require_admin(request)
    mgr = get_ai_proxy_manager().muse
    try:
        if not mgr._proc.is_running():
            content = mgr.offline_extension_zip()
            return Response(
                content=content,
                status_code=200,
                media_type="application/zip",
                headers={"Content-Disposition": 'attachment; filename="muse2api-extension.zip"'},
            )
        code, headers, content = await mgr.request(
            "GET", "/admin/extension.zip", timeout=30.0, auto_start=False
        )
        return Response(
            content=content,
            status_code=code,
            media_type="application/zip",
            headers={"Content-Disposition": 'attachment; filename="muse2api-extension.zip"'},
        )
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.post("/muse/admin/sync-llm")
async def muse_admin_sync_llm(request: Request) -> Dict[str, Any]:
    """仅管理员：一键将 Muse 反代网关注册为控制台 LLMRegistry 供应商。"""
    uid, uname = _require_admin(request)
    reg = _h()._state.get("llm_reg")
    if reg is None:
        raise HTTPException(status_code=503, detail="LLMRegistry 未初始化")
    try:
        res = await get_ai_proxy_manager().muse.sync_to_llm_registry(reg)
        _audit(uid, uname, "admin", "MUSE_SYNC_LLM", "muse_pool_proxy", res)
        return res
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


@router.post("/muse/admin/import-local")
async def muse_admin_import_local(request: Request) -> Dict[str, Any]:
    """仅管理员：从本机 muse2api-companion 数据目录一键迁移账号与 Key。"""
    uid, uname = _require_admin(request)
    body = await _read_json_optional(request)
    source_dir = str(body.get("source_dir") or "").strip()
    try:
        res = await get_ai_proxy_manager().muse.import_from_local_dir(source_dir)
        _audit(uid, uname, "admin", "MUSE_IMPORT_LOCAL", "muse", {"copied": res.get("copied")})
        return res
    except Exception as exc:
        raise _safe_proxy_err(exc) from None


__all__ = [
    "router",
]
