"""插件宿主治理、多租户策略、官方套件市场、GitHub 导入与沙箱 HTTP 出口路由（从 console.api 抽出）。"""
from __future__ import annotations

import asyncio
import json
import os
import re
from pathlib import Path
from typing import Annotated, Any, Dict, List, Optional, Tuple
from urllib.parse import urljoin, urlparse

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, BeforeValidator
from ..boolq import bool_parser

router = APIRouter()


def _h():
    """Run-time host module lookup so monkeypatch on console.api stays effective."""
    from .. import api as _api
    return _api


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

__all__ = [
    "_PLUGIN_HTTP_SEMAPHORE",
    "_MAX_PLUGIN_HTTP_BYTES",
    "_plugin_http_getter",
    "PluginInstallIn",
    "ScaffoldIn",
    "_market_dir",
    "_resolve_market_zip",
    "PluginConfigIn",
    "_pm",
    "_bus",
    "_plugin_installer_owner",
    "_set_pending_owner_safe",
    "_set_installer_owner_safe",
    "_peek_zip_plugin_id",
    "_sanitize_plugin_row_for_user",
    "_reject_plugin_code",
    "_OFFICIAL_SUITE_IDS",
    "_LEGACY_PLUGIN_ALIASES",
    "_LEGACY_PLUGIN_IDS",
    "_resolve_plugin_id",
    "_plugin_actor",
    "_require_admin_plugin",
    "_ensure_user_plugin_access",
    "_seed_official_market_reviews",
    "PluginPolicyIn",
    "plugins_list",
    "plugins_events",
    "plugins_catalog",
    "MarketInstallIn",
    "_mkt",
    "plugins_market",
    "plugins_market_one",
    "plugins_market_check",
    "plugins_market_ai",
    "plugins_market_install",
    "plugins_import_local",
    "GithubImportIn",
    "_IMPORT_ZIP_MAX_BYTES",
    "_GH_SAFE_RE",
    "_gh_repo_name_safe",
    "_gh_ref_safe",
    "_safe_subdir_parts",
    "plugins_import_github",
    "plugins_scaffold",
    "plugins_install",
    "plugins_get",
    "plugins_admin_policy",
    "plugins_enable",
    "plugins_disable",
    "plugins_reload",
    "plugins_uninstall",
    "plugins_health",
    "plugins_ui",
    "plugins_ui_panel",
    "plugins_set_config",
    "plugins_upgrade",
    "plugins_action",
]

_PLUGIN_HTTP_SEMAPHORE = asyncio.Semaphore(15)
_MAX_PLUGIN_HTTP_BYTES = 10 * 1024 * 1024  # 10MB 防带宽打满与大文件打爆内存

def _plugin_http_getter(url: str, params: Optional[Dict[str, Any]] = None,
                        headers: Optional[Dict[str, str]] = None,
                        timeout: Optional[float] = None) -> Dict[str, Any]:
    """插件 ``ctx.http_get`` 的宿主实现 (独立无状态 client + 逐跳 SSRF 复检)。

    安全取向 (2026-11-06 审计 P1-6 / P3-5), 两个问题一并收口:

    * P1-6: 原主路径复用共享池 ``h.fetch`` (follow_redirects=True) ——
      httpx 自动跟随 3xx 时跳转目标**完全不经过** ``_host_permissions_ok``
      复检, 公网 302 → 169.254.169.254 即把内网内容带回给插件。改为
      follow_redirects=False + 手动逐跳, 每一跳 (含首个 URL) 都过闸,
      跳数上限 5, 与 _stream_with_ssrf_guard / websearch.fetch_page 同一取向。

    * P3-5 (实测): 共享 httpx client 的 cookie jar 会把响应 Set-Cookie
      **跨请求持久化并自动回带** (tests/test_api_misc_hardening.py::
      test_shared_client_cookie_jar_persists 锁定该行为) —— 共享池被采集
      链路共用, 抖音域登录态 Cookie 一旦进 jar, 第三方插件 http_get 命中
      同域即"免费"携带。故插件请求一律用**独立无状态 client**: 请求结束
      即销毁, 无跨请求泄漏面 (同一次请求重定向链内的临时 cookie 由 httpx
      内部处理, 链断即弃, 不落 jar 持久层)。

    取舍: 插件流量不再复用共享池的连接复用/UA/msToken 注入/重试统计
    (低频插件请求可接受), 隔离优先。
    """
    import httpx
    from ..plugin_host import _host_permissions_ok, _peer_addr_ok

    def _origin_of(u: str) -> Tuple[str, str, Optional[int]]:
        p = urlparse(u)
        sch = (p.scheme or "").lower()
        host = (p.hostname or "").lower()
        port = p.port or (443 if sch == "https" else (80 if sch == "http" else None))
        return (sch, host, port)

    _SENSITIVE_REDIRECT_HDRS = frozenset({"authorization", "cookie", "proxy-authorization"})

    async def _run() -> Dict[str, Any]:
        cur = url
        cur_headers: Dict[str, str] = dict(headers or {})
        req_timeout = min(float(timeout or 15.0), 30.0)
        async with _PLUGIN_HTTP_SEMAPHORE:
            # 每次请求全新 client: trust_env=False 防环境代理 SSRF/泄漏，无 cookie jar 持久化 (P3-5)。
            async with httpx.AsyncClient(timeout=req_timeout,
                                         follow_redirects=False,
                                         trust_env=False) as cl:
                for hop in range(5):
                    ok, why = _host_permissions_ok(cur)
                    if not ok:
                        raise PermissionError("HTTP 被拒: %s (%s)" % (why, cur))
                    req = cl.build_request(
                        "GET", cur,
                        params=params if hop == 0 else None,
                        headers=cur_headers or None,
                    )
                    r = await cl.send(req, stream=True)
                    # MED-02: 建立连接后先复检真实 peer IP 再读响应体，堵住 DNS Rebinding TOCTOU
                    peer_ok, peer_why = _peer_addr_ok(r.extensions)
                    if not peer_ok:
                        await r.aclose()
                        raise PermissionError("HTTP 连接后复检被拒: %s (%s)" % (peer_why, cur))
                    if r.status_code in (301, 302, 303, 307, 308):
                        loc = r.headers.get("location") or ""
                        await r.aclose()
                        if not loc:
                            raise PermissionError("重定向缺少 Location: %s" % cur)
                        # Location 可能是相对地址, urljoin 解析成绝对地址再过闸。
                        next_url = urljoin(cur, loc)
                        # 跨源重定向时剥离敏感认证头，防止 Authorization/Cookie 泄露给第三方主机
                        if _origin_of(next_url) != _origin_of(cur):
                            cur_headers = {
                                k: v for k, v in cur_headers.items()
                                if k.lower() not in _SENSITIVE_REDIRECT_HDRS
                            }
                        cur = next_url
                        continue
                    try:
                        cl_hdr = r.headers.get("content-length")
                        if cl_hdr and cl_hdr.strip().isdigit() and int(cl_hdr.strip()) > _MAX_PLUGIN_HTTP_BYTES:
                            raise PermissionError(
                                "HTTP 响应体积过大 (>10MB)，已熔断阻断防带宽滥用"
                            )
                        buf = bytearray()
                        async for chunk in r.aiter_bytes(chunk_size=65536):
                            buf.extend(chunk)
                            if len(buf) > _MAX_PLUGIN_HTTP_BYTES:
                                raise PermissionError(
                                    f"HTTP 响应体积过大 ({len(buf)/(1024*1024):.1f}MB > 10MB)，已熔断阻断防带宽滥用"
                                )
                        raw_bytes = bytes(buf)
                        enc = r.encoding or "utf-8"
                        text = raw_bytes.decode(enc, errors="replace")[:200000]
                        return {
                            "status": r.status_code,
                            "ok": r.is_success,
                            "bytes": len(raw_bytes),
                            "content_type": r.headers.get("content-type"),
                            "text": text,
                        }
                    finally:
                        await r.aclose()
            raise PermissionError("重定向跳数超限 (max 5)")

    return _run()


# ---------------- P4: 插件框架 ----------------

class PluginInstallIn(BaseModel):
    manifest: Optional[Dict[str, Any]] = None
    zip_path: Optional[str] = None
    enable: bool = False
    confirm: Annotated[bool, BeforeValidator(
        bool_parser("confirm", False))] = False  # 阶段1-③: 必须显式 true 才执行安装


class ScaffoldIn(BaseModel):
    plugin_id: str
    name: str = ""
    description: str = ""
    events: List[str] = []
    permissions: List[str] = ["read:store"]
    platform: str = "global"


def _market_dir() -> Path:
    """插件市场目录 (与 plugin_market._p 同规则: 相对路径相对仓库根)。"""
    v = str(_h()._settings().get("plugins.market_dir", "console/plugins/market"))
    p = Path(v)
    if not p.is_absolute():
        p = Path(__file__).resolve().parent.parent / p
    return p.resolve()


def _resolve_market_zip(p: str) -> Path:
    """install 端点 zip_path 白名单 (阶段1-③加固)。

    resolve 后必须位于插件市场目录内且为 .zip 文件; 拒绝路径逃逸
    (../ 回溯、指向目录外的绝对路径/符号链接) 与非 zip 后缀。
    实现风格与 _resolve_cookie_file 一致 (parts 大小写不敏感比较)。
    """
    base = _h()._market_dir()
    rp = Path(p).resolve()
    rp_parts, base_parts = rp.parts, base.parts
    inside = len(rp_parts) > len(base_parts) and all(
        a.lower() == b.lower()
        for a, b in zip(rp_parts[:len(base_parts)], base_parts))
    if not inside:
        raise ValueError("zip_path 必须位于插件市场目录 (%s) 内" % base)
    if rp.suffix.lower() != ".zip":
        raise ValueError("zip_path 必须是 .zip 文件")
    if rp.is_dir():
        raise ValueError("zip_path 不能是目录")
    return rp


class PluginConfigIn(BaseModel):
    values: Dict[str, Any]
    save_key: Optional[str] = None


def _pm() -> Any:
    """取插件宿主 (未初始化时明确报 409, 不静默返回空)。"""
    pm = _h()._state.get("plugin_manager")
    if pm is None:
        raise HTTPException(status_code=409, detail="插件宿主未初始化")
    return pm


def _bus() -> Any:
    return _h()._state.get("plugin_bus")


def _plugin_installer_owner() -> Optional[str]:
    """P1-4: 安装者归属 = 当前请求用户的真实 id。

    身份语义 (与 auth.py 现状对齐):
    * 管理 token → ``{"id": "admin", ...}`` → owner="admin";
    * SaaS 用户 → 真实 uid → owner=uid;
    * 匿名/降级模式 (AUTH=0) → ANONYMOUS_USER, id="" → 返回 None ——
      **不做** ``or "admin"`` 假名兜底 (审计遗留②: 空身份当 admin 是
      提权)。owner=None 写入后插件侧 store_query 对该插件一律拒绝
      (fail-closed), 无归属的插件装得上但读不到任何租户数据。
    """
    u = _h().get_current_user()
    uid = str((u or {}).get("id") or "").strip()
    return uid or None


def _set_pending_owner_safe(pm: Any, plugin_id: str, owner: Optional[str]) -> None:
    """MED-02: 在 pm.install() / pm.load() 之前预登记安装者归属租户。"""
    if not plugin_id:
        return
    if hasattr(pm, "set_pending_owner"):
        try:
            pm.set_pending_owner(str(plugin_id), owner)
        except Exception:                                    # noqa: BLE001
            pass


def _set_installer_owner_safe(pm: Any, plugin_id: str, owner: Optional[str]) -> None:
    """P1-4: 尽力写入归属 (宿主缺新接口时不炸安装主流程)。"""
    _set_pending_owner_safe(pm, plugin_id, owner)
    fn = getattr(pm, "set_installer_owner", None)
    if fn is None:
        return
    try:
        fn(str(plugin_id), owner)
    except Exception:                                    # noqa: BLE001
        pass


def _peek_zip_plugin_id(pm: Any, zip_path: str) -> str:
    """尽量在 install 之前从 zip 中读取 manifest.plugin_id，供 set_pending_owner 预登记。"""
    try:
        desc_fn = getattr(pm, "_describe_zip", None)
        if callable(desc_fn):
            desc = desc_fn(Path(zip_path))
            if isinstance(desc, dict) and desc.get("plugin_id"):
                return str(desc["plugin_id"]).strip()
    except Exception:                                    # noqa: BLE001
        pass
    return ""


def _sanitize_plugin_row_for_user(row: Dict[str, Any]) -> Dict[str, Any]:
    """MED-02: 对普通用户剥离宿主机内部路径与底层异常信息。"""
    for k in ("source", "path", "last_error", "root"):
        row.pop(k, None)
    return row


def _reject_plugin_code(zip_path: Optional[str] = None,
                        dir_path: Optional[str] = None) -> None:
    """P1-8 / MED-02: 安装/导入前扫描插件 .py 源码体, 拒绝级违规 → 400 (fail-closed)。"""
    from .. import plugin_market as pmm
    try:
        if zip_path:
            srcs = pmm.read_zip_py_sources(zip_path)
        else:
            srcs = pmm.read_dir_py_sources(dir_path or "")
        blocks = [x for x in pmm.scan_plugin_code(srcs)
                  if x.startswith("block:")]
    except HTTPException:
        raise
    except Exception as exc:                                    # noqa: BLE001
        raise HTTPException(
            status_code=400,
            detail={"error": "插件代码体安全扫描失败，已拒绝安装 (fail-closed)",
                    "errors": [f"{type(exc).__name__}: {exc}"]})
    if blocks:
        src_name = Path(zip_path or dir_path or "unknown").name
        _notify(
            _plugin_installer_owner() or "", "error", "account_system",
            f"插件 AST 安全审计拦截 ({src_name})",
            f"检测到 {len(blocks)} 项高危代码违规，已拒绝安装：{'; '.join(blocks[:3])[:180]}",
            payload={"source": src_name, "blocks": blocks[:10]},
            dedup_key=f"plugin_ast_block:{src_name}",
        )
        raise HTTPException(
            status_code=400,
            detail={"error": "插件代码体含高危原语, 已拒绝安装 (P1-8)",
                    "errors": blocks[:20]})


# ---------------------------------------------------------- 官方整合插件套件、旧 ID 兼容别名与多租户治理
_OFFICIAL_SUITE_IDS = (
    "live.ops.suite",
    "commerce.insights.suite",
    "douyin.engagement.suite",
    "growth.outbound.suite",
    "ai.proxy.hub",
    "xhs.ops.suite",
    "bilibili.ops.suite",
)

_LEGACY_PLUGIN_ALIASES: Dict[str, str] = {
    # 1. 直播全能运维套件 (5 合 1)
    "live.direct.push": "live.ops.suite",
    "live-direct-push": "live.ops.suite",
    "live.recorder": "live.ops.suite",
    "live-recorder": "live.ops.suite",
    "live.rank.cast": "live.ops.suite",
    "live-rank-cast": "live.ops.suite",
    "danmaku.lottery": "live.ops.suite",
    "danmaku-lottery": "live.ops.suite",
    "live.webhook.bot": "live.ops.suite",
    "live-webhook-bot": "live.ops.suite",
    "live-ops-suite": "live.ops.suite",
    # 2. 电商带货与数据洞察 (4 合 1)
    "live.cart.ranker": "commerce.insights.suite",
    "live-cart-analytics": "commerce.insights.suite",
    "live-cart-ranker": "commerce.insights.suite",
    "ai.analytics.report": "commerce.insights.suite",
    "ai-analytics-report": "commerce.insights.suite",
    "trending.discover": "commerce.insights.suite",
    "trending-discover": "commerce.insights.suite",
    "merchant.16688": "commerce.insights.suite",
    "merchant-16688": "commerce.insights.suite",
    "commerce-insights-suite": "commerce.insights.suite",
    # 3. 抖音私域互动获客 (2 合 1)
    "live.audience.messenger": "douyin.engagement.suite",
    "live-audience-messenger": "douyin.engagement.suite",
    "comment.ai.bot": "douyin.engagement.suite",
    "comment-ai-bot": "douyin.engagement.suite",
    "douyin-engagement-suite": "douyin.engagement.suite",
    # 4. 线索雷达与 AI 外呼中心 (2 合 1)
    "lead.growth.radar": "growth.outbound.suite",
    "lead-growth-radar": "growth.outbound.suite",
    "ai.outbound.bot": "growth.outbound.suite",
    "ai-outbound-bot": "growth.outbound.suite",
    "growth-outbound-suite": "growth.outbound.suite",
    # 5. AI 反代网关中心 (3 合 1)
    "claude.free.proxy": "ai.proxy.hub",
    "claude-free-proxy": "ai.proxy.hub",
    "mistral.pool.proxy": "ai.proxy.hub",
    "mistral-pool-proxy": "ai.proxy.hub",
    "deepseek.web.proxy": "ai.proxy.hub",
    "deepseek-web-proxy": "ai.proxy.hub",
    "ai-proxy-hub": "ai.proxy.hub",
    # 6. 小红书官方平台套件
    "xhs-ops-suite": "xhs.ops.suite",
    # 7. B站官方平台套件
    "bilibili-ops-suite": "bilibili.ops.suite",
}

_LEGACY_PLUGIN_IDS = tuple(
    k for k in _LEGACY_PLUGIN_ALIASES.keys()
    if k not in _OFFICIAL_SUITE_IDS and "." in k
)


def _resolve_plugin_id(plugin_id: str) -> str:
    raw = str(plugin_id or "").strip()
    return _LEGACY_PLUGIN_ALIASES.get(raw, raw)


def _plugin_actor(request: Optional[Request]) -> Tuple[str, str, bool]:
    u = _h()._current_user(request) if request is not None else {}
    uid = str((u or {}).get("id") or "").strip()
    uname = str((u or {}).get("username") or "").strip()
    role = str((u or {}).get("role") or "").strip().lower()
    is_admin = (role == "admin")
    if not uid and is_admin:
        uid = "admin"
    return uid, uname, is_admin


def _require_admin_plugin(request: Optional[Request]) -> Tuple[str, str]:
    uid, uname, is_admin = _plugin_actor(request)
    if not is_admin:
        raise HTTPException(
            status_code=403,
            detail="该插件管理操作仅限系统管理员执行 (ADMIN_REQUIRED)",
        )
    return uid, uname


def _ensure_user_plugin_access(request: Optional[Request], plugin_id: str) -> str:
    """校验当前用户是否有权访问指定插件（管理员放行；普通用户需未被全局禁用且已在个人工作区安装并启用）。"""
    pid = _resolve_plugin_id(plugin_id)
    uid, _, is_admin = _plugin_actor(request)
    if is_admin:
        return pid
    if not uid:
        raise HTTPException(status_code=401, detail="请先登录账号")
    st = _h()._store()
    pol = st.get_plugin_policy(pid)
    if not pol.get("allow_users", True):
        raise HTTPException(status_code=403, detail=f"管理员已全局禁用插件 {pid}，普通用户暂不可使用")
    pm = _h()._state.get("plugin_manager")
    rec = pm.get_record(pid) if pm is not None else None
    if rec is not None and not rec.enabled:
        raise HTTPException(status_code=403, detail=f"管理员已在全站停用插件 {pid}")
    up = st.get_user_plugin(uid, pid)
    if not up or not up.get("installed"):
        raise HTTPException(status_code=403, detail=f"您尚未在插件市场安装 {pid}，请先前往「插件市场」安装")
    if not up.get("enabled"):
        raise HTTPException(status_code=403, detail=f"您已停用插件 {pid}，请先启用后再使用")
    return pid


async def _seed_official_market_reviews(st: Any, sg: Any) -> None:
    """为随仓库发布的官方内置套件写入绑定当前 sha256 的预审存证：
    - 官方原版支持 1 键卸载/重装，不被 require_ai_review 卡死；
    - 任何文件被篡改（sha256 变更）或外部第三方插件仍受 require_ai_review 严格拦截。"""
    from ..plugin_market import PluginMarket
    mkt = PluginMarket(sg.get, store=st)
    for e in mkt.index():
        if e.get("tier") != "official" or not e.get("valid"):
            continue
        mf_pid = str(e.get("manifest_plugin_id") or (e.get("manifest") or {}).get("plugin_id") or "")
        dir_slug = str(e.get("plugin_id") or "")
        if mf_pid not in _OFFICIAL_SUITE_IDS:
            continue
        chk = mkt.static_check(dir_slug)
        if not chk.get("ok"):
            continue
        sha = e.get("sha256")
        if not sha:
            continue
        cur = mkt._get_review(dir_slug)
        if cur.get("sha256") == sha and str((cur.get("review") or {}).get("recommendation") or "") == "install":
            continue
        await mkt._save_review(
            dir_slug,
            sha,
            {
                "risk": "low",
                "summary": "官方内置合并套件，已通过静态清单与代码体安全校验。",
                "concerns": [],
                "recommendation": "install",
            },
        )


class PluginPolicyIn(BaseModel):
    allow_users: Annotated[bool, BeforeValidator(bool_parser("allow_users", True))] = True
    note: str = ""


@router.get("/api/plugins")
def plugins_list(
    request: Request,
    platform: str = "",
    strict_platform: bool = False,
) -> Dict[str, Any]:
    """插件总览（双层多租户视角，支持按 platform 过滤）：
    - 管理员：返回全局宿主全部已装插件 + 每插件面向普通用户的放行策略。
    - 普通用户：默认空白，仅返回该用户自己在市场中安装的插件及其个人启停状态，并标示是否被管理员全局禁用。
    """
    from ..plugin_manifest import normalize_plugin_platforms, plugin_matches_platform
    pm = _h()._pm()
    st = _h()._store()
    uid, _, is_admin = _plugin_actor(request)
    policies = st.get_plugin_policies()
    host_list = pm.list_public()
    plat_filter = str(platform or "").strip().lower()

    if is_admin:
        enriched: List[Dict[str, Any]] = []
        for item in host_list:
            row = dict(item)
            p_primary, p_list = normalize_plugin_platforms(row)
            row["platform"] = p_primary
            row["platforms"] = p_list
            if plat_filter and plat_filter != "all":
                if not plugin_matches_platform(row, plat_filter, strict=bool(strict_platform)):
                    continue
            pid = str(row.get("plugin_id") or "")
            pol = policies.get(pid) or {"plugin_id": pid, "allow_users": True, "note": ""}
            row["admin_policy"] = pol
            row["allow_users"] = bool(pol.get("allow_users", True))
            row["scope"] = "global"
            enriched.append(row)
        return {
            "plugins": enriched,
            "host": pm.status(),
            "catalog": pm.catalog(),
            "role": "admin",
            "scope": "global",
            "platform_filter": plat_filter or "all",
        }

    # 普通用户：仅返回其个人在 user_plugins 中 installed=1 的插件（默认初始为空）
    user_map = st.get_user_plugins(uid) if uid else {}
    host_by_id = {str(p.get("plugin_id") or ""): p for p in host_list}
    mkt_entries = _h()._mkt().index()
    mkt_by_id = {
        str(e.get("manifest_plugin_id") or (e.get("manifest") or {}).get("plugin_id") or e.get("plugin_id") or ""): e
        for e in mkt_entries
    }

    user_list: List[Dict[str, Any]] = []
    for pid, up in user_map.items():
        if not up.get("installed"):
            continue
        pol = policies.get(pid) or {"plugin_id": pid, "allow_users": True, "note": ""}
        allow_users = bool(pol.get("allow_users", True))
        hrec = host_by_id.get(pid)
        mrec = mkt_by_id.get(pid)
        if hrec is None and mrec is None:
            continue
        host_enabled = bool(hrec.get("enabled")) if hrec is not None else False
        blocked_by_admin = (not allow_users) or (hrec is not None and not host_enabled)
        user_enabled = bool(up.get("enabled"))
        eff_enabled = bool(user_enabled and not blocked_by_admin)
        base = dict(hrec) if hrec is not None else {
            "plugin_id": pid,
            "name": (mrec or {}).get("name") or pid,
            "version": (mrec or {}).get("version") or "1.0.0",
            "author": (mrec or {}).get("author") or "官方",
            "description": (mrec or {}).get("description") or "",
            "platform": (mrec or {}).get("platform") or "global",
            "platforms": (mrec or {}).get("platforms") or ["*"],
            "permissions": (mrec or {}).get("permissions") or [],
            "event_subscriptions": (mrec or {}).get("event_subscriptions") or [],
            "ui_panels": [
                str(p.get("key") or "overview")
                for p in ((mrec or {}).get("ui") or [])
                if isinstance(p, dict)
            ],
            "crashes": 0,
            "handler_errors": 0,
        }
        p_primary, p_list = normalize_plugin_platforms(base)
        base["platform"] = p_primary
        base["platforms"] = p_list
        if plat_filter and plat_filter != "all":
            if not plugin_matches_platform(base, plat_filter, strict=bool(strict_platform)):
                continue
        base["enabled"] = eff_enabled
        base["user_enabled"] = user_enabled
        base["host_enabled"] = host_enabled
        base["allow_users"] = allow_users
        base["blocked_by_admin"] = blocked_by_admin
        base["policy_note"] = str(pol.get("note") or "")
        base["state"] = "blocked" if blocked_by_admin else ("enabled" if eff_enabled else "disabled")
        base["scope"] = "user"
        _sanitize_plugin_row_for_user(base)
        user_list.append(base)

    return {
        "plugins": user_list,
        "host": {
            "enabled": pm.status().get("enabled", True),
            "plugins": len(user_list),
            "scope": "user",
        },
        "catalog": pm.catalog(),
        "role": "user",
        "scope": "user",
        "platform_filter": plat_filter or "all",
    }


@router.get("/api/plugins/events")
def plugins_events(request: Request,
                   limit: int = 50,
                   name: Optional[str] = None) -> Dict[str, Any]:
    """事件登记表 + 最近事件 + 订阅关系（仅管理员）。"""
    _require_admin_plugin(request)
    b = _bus()
    if b is None:
        return {"registry": _h().event_registry(), "recent": [], "bus": None,
                "subscriptions": []}
    return {"registry": _h().event_registry(), "recent": b.recent(limit, name),
            "bus": b.status(), "subscriptions": b.subscriptions(name)}


@router.get("/api/plugins/catalog")
def plugins_catalog() -> Dict[str, Any]:
    """权限白名单 / UI 组件能力表 / 事件登记表 (前端表单与提示用)。"""
    return _h()._pm().catalog()


# ---------------------------------------------------------- 插件市场 (P6)
class MarketInstallIn(BaseModel):
    plugin_id: str
    expect_sha256: str = ""
    confirm: Annotated[bool, BeforeValidator(
        bool_parser("confirm", False))] = False


def _mkt() -> Any:
    """取插件市场门面 (宿主未初始化时 409)。"""
    _h()._pm()
    from ..plugin_market import PluginMarket
    return PluginMarket(
        _h()._settings().get,
        store=_h()._store(),
        router_get=lambda: _h()._state.get("llm_router"))


@router.get("/api/plugins/market")
def plugins_market(request: Request, q: str = "", category: str = "", limit: int = 100,
                   only_valid: bool = False, platform: str = "",
                   strict_platform: bool = False) -> Dict[str, Any]:
    """市场索引 + 检索（融合当前用户的安装/启停态、管理员全局放行策略与平台过滤）。"""
    m = _h()._mkt()
    pm = _h()._pm()
    st = _h()._store()
    uid, _, is_admin = _plugin_actor(request)
    policies = st.get_plugin_policies()
    user_map = {} if is_admin else (st.get_user_plugins(uid) if uid else {})
    entries_raw = m.search(
        q, category, limit, only_valid,
        platform=platform, strict_platform=bool(strict_platform),
    )

    enriched: List[Dict[str, Any]] = []
    for e in entries_raw:
        if not is_admin and str(e.get("tier") or "") == "imported":
            continue
        row = dict(e)
        mf_pid = str(row.get("manifest_plugin_id") or (row.get("manifest") or {}).get("plugin_id") or row.get("plugin_id") or "")
        row["manifest_plugin_id"] = mf_pid
        rec = pm.get_record(mf_pid) or pm.get_record(str(row.get("plugin_id") or ""))
        host_installed = rec is not None and rec.state != "unloaded"
        host_enabled = bool(rec.enabled) if rec is not None else False
        pol = policies.get(mf_pid) or {"plugin_id": mf_pid, "allow_users": True, "note": ""}
        allow_users = bool(pol.get("allow_users", True))

        row["host_installed"] = host_installed
        row["host_enabled"] = host_enabled
        row["allow_users"] = allow_users
        row["policy_note"] = str(pol.get("note") or "")

        if is_admin:
            row["installed"] = host_installed
            row["enabled"] = host_enabled
            row["blocked_by_admin"] = False
        else:
            up = user_map.get(mf_pid)
            u_inst = bool(up and up.get("installed"))
            u_en = bool(up and up.get("enabled"))
            blocked = (not allow_users) or (host_installed and not host_enabled)
            row["installed"] = u_inst
            row["user_enabled"] = u_en
            row["enabled"] = bool(u_inst and u_en and not blocked)
            row["blocked_by_admin"] = blocked
            _sanitize_plugin_row_for_user(row)
        enriched.append(row)

    remote_meta = dict(m.remote_meta() or {})
    if not is_admin:
        remote_meta.pop("market_index_url", None)

    return {
        "entries": enriched,
        "remote": remote_meta,
        "trust_source": str(_h()._settings().get("plugins.trust_source", "official")),
        "role": "admin" if is_admin else "user",
    }


@router.get("/api/plugins/market/{plugin_id}")
def plugins_market_one(plugin_id: str, request: Request) -> Dict[str, Any]:
    _, _, is_admin = _plugin_actor(request)
    e = _h()._mkt().get(plugin_id)
    if not e:
        raise HTTPException(status_code=404, detail="市场里没有这个插件")
    if not is_admin and str(e.get("tier") or "") == "imported":
        raise HTTPException(status_code=404, detail="市场里没有这个插件")
    entry_out = dict(e)
    chk = _h()._mkt().static_check(plugin_id)
    if not is_admin:
        _sanitize_plugin_row_for_user(entry_out)
        if isinstance(chk, dict):
            chk = dict(chk)
            _sanitize_plugin_row_for_user(chk)
    return {"entry": entry_out, "check": chk}


@router.post("/api/plugins/market/{plugin_id}/check")
def plugins_market_check(plugin_id: str, request: Request) -> Dict[str, Any]:
    """安装前静态检查 (不执行插件代码，仅系统管理员)。

    返回 **200 + ``ok=false``** 而不是 4xx —— 前端要把 ``errors`` 逐条列给人看，
    用 4xx 会被 ErrorBox 折叠成一句「请求失败」，用户不知道该改哪里。

    真正的**拦截**在 ``install_from_market`` 里（它自己会重跑 static_check），
    这里只负责「把哪里不对说清楚」。
    """
    _require_admin_plugin(request)
    return _h()._mkt().static_check(plugin_id)


@router.post("/api/plugins/market/{plugin_id}/ai_review")
async def plugins_market_ai(plugin_id: str, request: Request) -> Dict[str, Any]:
    """AI 审阅插件清单（仅管理员）。**仅供参考, 不作为安装依据** (模型可能被投毒)。"""
    _require_admin_plugin(request)
    r = await _h()._mkt().ai_review(plugin_id)
    if not r.get("ok"):
        raise HTTPException(status_code=409, detail=r.get("error"))
    return r


@router.post("/api/plugins/market/install")
async def plugins_market_install(b: MarketInstallIn, request: Request) -> Dict[str, Any]:
    """从市场安装 / 重装插件（管理员操作全局宿主；普通用户隔离安装到个人工作区）。"""
    if not b.confirm:
        raise HTTPException(status_code=428,
                            detail="安装需显式确认 (confirm=true)")
    uid, _, is_admin = _plugin_actor(request)
    if not uid and not is_admin:
        raise HTTPException(status_code=401, detail="请先登录账号")

    m = _h()._mkt()
    pm = _h()._pm()
    st = _h()._store()
    req_pid = _resolve_plugin_id(b.plugin_id)
    e = m.get(req_pid) or m.get(b.plugin_id)
    if e is None:
        raise HTTPException(status_code=404, detail=f"市场里没有插件: {b.plugin_id}")

    dir_slug = str(e.get("plugin_id") or b.plugin_id)
    loaded_id = str(e.get("manifest_plugin_id") or (e.get("manifest") or {}).get("plugin_id") or dir_slug)

    # ---------------- 普通用户分支：受管理员全局策略约束，不修改宿主机全局停启或破坏其他租户
    if not is_admin:
        pol = st.get_plugin_policy(loaded_id)
        if not pol.get("allow_users", True):
            raise HTTPException(
                status_code=403,
                detail=f"管理员已全局停用或限制插件 {loaded_id}，暂不可安装",
            )
        rec = pm.get_record(loaded_id)
        if rec is not None and not rec.enabled:
            raise HTTPException(
                status_code=403,
                detail=f"管理员已在全站停用插件 {loaded_id}，暂不可安装启用",
            )
        # MED-02: 严禁普通用户触发宿主机 install_from_market / pm.load / pm.enable
        if rec is None:
            raise HTTPException(
                status_code=403,
                detail="该插件未由管理员在宿主机安装启用",
            )
        # 校验 sha256（若前端显式传入）
        actual_sha = str(e.get("sha256") or "")
        if b.expect_sha256 and actual_sha and b.expect_sha256 != actual_sha:
            raise HTTPException(
                status_code=400,
                detail={"errors": [f"sha256 不匹配: 期望 {b.expect_sha256[:12]} 实际 {actual_sha[:12]}"]},
            )
        up = await st.set_user_plugin(uid, loaded_id, installed=True, enabled=True)
        _notify(uid, "success", "account_system", f"插件已安装 ({loaded_id})", f"已从插件市场安装并启用 {loaded_id}", payload={"plugin_id": loaded_id, "scope": "user"})
        return {
            "ok": True,
            "scope": "user",
            "plugin_id": loaded_id,
            "manifest_plugin_id": loaded_id,
            "dir_slug": dir_slug,
            "sha256": e.get("sha256"),
            "user_plugin": up,
        }

    # ---------------- 管理员分支：物理安装/重装到宿主 install_dir 并自动加载启用
    rec = pm.get_record(loaded_id) or pm.records.get(b.plugin_id)
    if rec is not None:
        try:
            await pm.unload(rec.plugin_id)
        except Exception:
            pass
        pm.records.pop(rec.plugin_id, None)
        pm.records.pop(loaded_id, None)
        pm.records.pop(b.plugin_id, None)

    r = m.install_from_market(dir_slug, b.expect_sha256)
    if not r.get("ok"):
        raise HTTPException(status_code=400,
                            detail={"errors": r.get("errors")})

    try:
        owner = _plugin_installer_owner() or uid or "admin"
        _set_pending_owner_safe(pm, loaded_id, owner)
        await pm.load(loaded_id)
        _set_installer_owner_safe(pm, loaded_id, owner)
        await pm.enable(loaded_id)
    except Exception as exc:
        _h()._log.warning("market install load/enable %s warn: %s", loaded_id, exc)
    r["scope"] = "global"
    r["plugin_id"] = loaded_id
    _notify(uid or "admin", "success", "account_system", f"全局插件已安装 ({loaded_id})", f"管理员已从插件市场安装并启用 {loaded_id}", payload={"plugin_id": loaded_id, "scope": "global"})
    return r


@router.post("/api/plugins/import/local")
async def plugins_import_local(body: Dict[str, Any],
                               request: Request = None) -> Dict[str, Any]:
    """任务 12: 本地路径导插件 —— 可能是「含 manifest.json 的目录」或 .zip。

    安全: 仅系统管理员可调用；必须 confirm=true (执行第三方代码); zip 命中 64MB 上限防磁盘炸弹;
    目录导入严格落入 market/imported/<pid>（绝不写入 official 市场根目录），并拒绝任何符号链接；
    zip 导入先落临时文件扫描，失败立即删除不留残骸。
    """
    if request is not None:
        _require_admin_plugin(request)
    from pathlib import Path as _P
    import shutil as _sh
    import tempfile as _tf
    from ..plugin_manifest import ID_RE, ManifestError, validate_manifest
    if not _h()._as_bool_or_400(body.get("confirm"), "confirm", False):
        raise HTTPException(status_code=428,
                            detail="导入会执行第三方插件代码, 需要 confirm=true")
    raw = str(body.get("path") or "").strip().strip('"')
    if not raw:
        raise HTTPException(status_code=400, detail="path 不能为空")
    p = _P(raw)
    if not p.exists():
        raise HTTPException(status_code=404, detail="路径不存在: %s" % raw)
    if p.is_symlink():
        raise HTTPException(status_code=400, detail="禁止导入符号链接路径")
    if p.is_file():
        if p.suffix.lower() not in (".zip",):
            raise HTTPException(status_code=400,
                                detail="本地导入只接受 .zip 文件或含 manifest.json 的目录")
        if p.stat().st_size > _IMPORT_ZIP_MAX_BYTES:
            raise HTTPException(status_code=400, detail="zip 超过 64MB 上限")
        # MED-02: 先暂存临时文件做代码体扫描，拒绝时立即 unlink，绝不遗留恶意 zip 到市场目录
        tmp_zip_path: Optional[Path] = None
        try:
            with _tf.NamedTemporaryFile(prefix="plg_zip_", suffix=".zip", delete=False) as tf_obj:
                tmp_zip_path = _P(tf_obj.name)
            _sh.copy2(p, tmp_zip_path)
            _reject_plugin_code(zip_path=str(tmp_zip_path))
            imp_dir = (_h()._market_dir() / "imported").resolve()
            imp_dir.mkdir(parents=True, exist_ok=True)
            safe_name = re.sub(r"[^A-Za-z0-9._-]", "_", p.name)
            if not safe_name.lower().endswith(".zip"):
                safe_name += ".zip"
            dest = (imp_dir / safe_name).resolve()
            if dest.parent != imp_dir:
                raise HTTPException(status_code=400, detail="zip 文件名非法")
            _sh.move(str(tmp_zip_path), str(dest))
            tmp_zip_path = None
        finally:
            if tmp_zip_path is not None:
                try:
                    tmp_zip_path.unlink(missing_ok=True)
                except OSError:
                    pass
        zip_p = str(dest)
        owner = _plugin_installer_owner()
        pm = _h()._pm()
        zip_pid = _peek_zip_plugin_id(pm, zip_p)
        if zip_pid:
            _set_pending_owner_safe(pm, zip_pid, owner)
        try:
            r = await pm.install(
                None, zip_p, enable=_h()._as_bool_or_400(body.get("enable"),
                                                    "enable", False))
        except ManifestError as e:
            raise HTTPException(status_code=400,
                                detail={"error": str(e), "errors": e.errors})
        except HTTPException:
            raise
        except Exception as e:                                # noqa: BLE001
            raise HTTPException(status_code=400,
                                detail="%s: %s" % (type(e).__name__, e))
        _set_installer_owner_safe(
            pm, str(r.get("plugin_id") or zip_pid), owner)
        return r

    # 目录导入分支
    if not (p / "manifest.json").is_file() or (p / "manifest.json").is_symlink():
        raise HTTPException(status_code=400,
                            detail="目录里没有合法 manifest.json: %s" % raw)
    try:
        rm = json.loads((p / "manifest.json").read_text(encoding="utf-8"))
    except Exception as exc:
        raise HTTPException(status_code=400, detail="manifest.json 解析失败: %s" % exc)
    if not isinstance(rm, dict):
        raise HTTPException(status_code=400, detail="manifest.json 必须是 JSON 对象")
    pid = str(rm.get("plugin_id") or "").strip()
    if not pid:
        raise HTTPException(status_code=400,
                            detail="manifest.json 缺少 plugin_id")
    if not ID_RE.match(pid):
        raise HTTPException(status_code=400,
                            detail="manifest.plugin_id 格式非法: %r" % pid)
    if pid != p.name:
        raise HTTPException(status_code=400, detail=(
            "目录名 (%s) 与 manifest.plugin_id (%s) 不一致, 重命名目录后重试"
            % (p.name, pid)))
    # MED-02: 递归拒绝源目录中任何符号链接，防止目录逃逸/任意文件复制
    for dirpath, dirnames, filenames in os.walk(p, followlinks=False):
        dp = _P(dirpath)
        if dp.is_symlink():
            raise HTTPException(status_code=400, detail="插件目录包含符号链接，已拒绝导入")
        for ename in list(dirnames) + list(filenames):
            if (dp / ename).is_symlink():
                raise HTTPException(status_code=400, detail="插件目录包含符号链接 (%s)，已拒绝导入" % ename)
    # 剥除自声明 installer_owner，并在拷贝任何文件之前先跑完整清单校验与代码体扫描
    rm.pop("installer_owner", None)
    v = validate_manifest(rm)
    if not v.ok:
        raise HTTPException(status_code=400,
                            detail={"error": "清单校验失败", "errors": v.errors})
    _reject_plugin_code(dir_path=str(p))

    owner = _plugin_installer_owner()
    pm = _h()._pm()
    _set_pending_owner_safe(pm, pid, owner)
    _set_installer_owner_safe(pm, pid, owner)

    # MED-02: 目录导入一律落入 market/imported/<pid>（绝不落入 official 市场根目录）
    official_dir = (_h()._market_dir() / pid).resolve()
    imp_root = (_h()._market_dir() / "imported").resolve()
    imp_dest = (imp_root / pid).resolve()
    if imp_dest.parent != imp_root:
        raise HTTPException(status_code=400, detail="导入目标路径越界")
    src_resolved = p.resolve()
    if src_resolved != official_dir:
        if src_resolved != imp_dest:
            if imp_dest.exists():
                _sh.rmtree(imp_dest, ignore_errors=True)
            imp_root.mkdir(parents=True, exist_ok=True)
            _sh.copytree(p, imp_dest, symlinks=False)
        # 同步暂存到 install_dir/<pid> 以供 pm.install() 直接加载（不污染 official 市场根目录）
        install_root = pm.install_dir().resolve()
        install_dest = (install_root / pid).resolve()
        if install_dest.parent != install_root:
            raise HTTPException(status_code=400, detail="安装目标路径越界")
        install_root.mkdir(parents=True, exist_ok=True)
        if install_dest.exists():
            _sh.rmtree(install_dest, ignore_errors=True)
        _sh.copytree(imp_dest, install_dest, symlinks=False)
    try:
        r = await pm.install(
            rm, None, enable=_h()._as_bool_or_400(body.get("enable"),
                                             "enable", False))
    except ManifestError as e:
        raise HTTPException(status_code=400,
                            detail={"error": str(e), "errors": e.errors})
    except HTTPException:
        raise
    except Exception as e:                            # noqa: BLE001
        raise HTTPException(status_code=400,
                            detail="%s: %s" % (type(e).__name__, e))
    _set_installer_owner_safe(pm, str(r.get("plugin_id") or pid), owner)
    return r


class GithubImportIn(BaseModel):
    repo: str                # owner/repo 或完整 GitHub 链接, 可带 @branch
    ref: str = ""            # 留空 = 仓库默认分支 (先试 main 再试 master)
    subdir: str = ""         # 仓库根下插件所在子目录 (可选, 默认仓库根)
    enable: bool = False
    confirm: Annotated[bool, BeforeValidator(
        bool_parser("confirm", False))] = False


_IMPORT_ZIP_MAX_BYTES = 64 * 1024 * 1024

# P3-12/P3-13 (2026-11-06): GitHub 导入的 name/ref/subdir 都会拼成本地
# 路径或 URL, 必须白名单收紧 —— ref 可含 ".." 拼出目录穿越文件名,
# subdir 段含 ".." 可把临时解包目录外的任意路径按插件装进来。
_GH_SAFE_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


def _gh_repo_name_safe(name: str) -> bool:
    """GitHub 仓库名白名单: ``[A-Za-z0-9._-]{1,64}`` 且禁 ".."。"""
    return bool(_GH_SAFE_RE.match(name or "")) and ".." not in name


def _gh_ref_safe(ref: str) -> bool:
    """GitHub ref (分支/标签) 白名单, 额外禁路径穿越段 ".."。"""
    return bool(_GH_SAFE_RE.match(ref or "")) and ".." not in ref


def _safe_subdir_parts(subdir: str) -> Optional[List[str]]:
    """P3-13: subdir 逐段校验, 返回归一段列表; 含 ".."/空段/非法段 → None。

    统一按 ``/`` 切分 (反斜杠先归一), 丢掉空段与 "."; 只要出现 ".."
    就整体拒绝 —— 与下游 ``Path.resolve()`` 断言构成双保险。
    """
    parts = [seg for seg in str(subdir or "").replace("\\", "/").split("/")
             if seg not in ("", ".")]
    if not parts or any(seg == ".." for seg in parts):
        return None
    return parts


@router.post("/api/plugins/import/github")
async def plugins_import_github(b: GithubImportIn,
                                request: Request) -> Dict[str, Any]:
    """任务 12: GitHub 仓库导插件 (zipball 下载 → 走统一安装管线)。

    repo 支持 ``owner/repo``、GitHub 页面链接和 ``owner/repo@branch``;
    subdir 用于插件不在仓库根目录的场合 (直接按子目录安装)。

    安全 (P3-12/P3-13/P1-8): 仅系统管理员可调用；name/ref 白名单 (禁路径穿越)、subdir 逐段
    拒绝 ".." + resolve 断言、安装前强制代码体扫描 (拒绝级 → 400)。
    """
    _require_admin_plugin(request)
    import httpx as _hx
    from pathlib import Path as _P
    from ..plugin_manifest import ManifestError
    if not b.confirm:
        raise HTTPException(status_code=428,
                            detail="导入会执行第三方插件代码, 需要 confirm=true")
    repo = b.repo.strip().rstrip("/")
    m = re.match(r".*github\.com[/:]([^/\s]+)/([^/#?]+)", repo)
    if not m:
        m2 = re.match(r"^([\w.-]+)/([\w.-]+)$", repo)
        if not m2:
            raise HTTPException(status_code=400,
                                detail="repo 写法: owner/repo 或 GitHub 链接")
        owner, name = m2.group(1), m2.group(2)
    else:
        owner, name = m.group(1), m.group(2)
        if "@" in name:
            name, _, r0 = name.partition("@")
            if not b.ref:
                b.ref = r0
    name = name.replace(".git", "")
    # P3-12: name/ref 白名单。name/ref 直接拼 dest 文件名与 codeload URL,
    # ``../`` 形态的 ref 能在市场目录里写出越界文件名, 先在这里拒掉。
    if not (_gh_repo_name_safe(name) and _gh_repo_name_safe(owner)):
        raise HTTPException(status_code=400,
                            detail="repo 名含非法字符 (只允许字母/数字/._-, 且禁 ..)")
    if b.ref and not _gh_ref_safe(b.ref):
        raise HTTPException(status_code=400,
                            detail="ref 含非法字符 (只允许字母/数字/._-, 且禁 ..)")
    # P3-13: subdir 逐段拒绝 ".." (解析与断言在解包分支内做)。
    subdir_parts = _safe_subdir_parts(b.subdir) if b.subdir else None
    if b.subdir and subdir_parts is None:
        raise HTTPException(status_code=400,
                            detail="subdir 含非法路径段 (禁止 ..)")
    b.subdir = "/".join(subdir_parts or [])
    try:
        api_url = "https://api.github.com/repos/%s/%s" % (owner, name)
        async with _hx.AsyncClient(timeout=30.0, follow_redirects=True) as c:
            ref = b.ref
            if not ref:
                try:
                    rj = (await c.get(api_url)).json()
                    if isinstance(rj, dict):
                        ref = str(rj.get("default_branch") or "")
                except Exception:                    # noqa: BLE001
                    ref = ""
            if ref and not _gh_ref_safe(ref):
                # default_branch 是外部数据 (GitHub API 返回), 同样不许
                # 绕过白名单 —— 非法时丢弃, 落回 main/master 兜底。
                ref = ""
            attempts = ([("heads", ref)] if ref
                        else [("heads", "main"), ("heads", "master")])
            blob = b""
            last = 0
            for kind, rv in attempts:
                zip_url = ("https://codeload.github.com/%s/%s/zip/refs/%s/%s"
                           % (owner, name, kind, rv))
                resp = await c.get(zip_url)
                last = resp.status_code
                if resp.status_code == 200:
                    blob = resp.content
                    break
            if not blob:
                raise HTTPException(
                    status_code=404,
                    detail="GitHub 没找到可下载的分支/标签 (main/master, 最后 HTTP %s)"
                    % last)
            if len(blob) > _IMPORT_ZIP_MAX_BYTES:
                raise HTTPException(status_code=400,
                                    detail="仓库 zip 超过 64MB 上限")
    except HTTPException:
        raise
    except _hx.HTTPError as e:
        raise HTTPException(status_code=400, detail="GitHub 网络失败: %s" % e)
    import shutil as _sh
    import tempfile as _tf
    import zipfile as _zf
    from ..plugin_manifest import ID_RE
    from ..plugin_host import (
        _ZIP_MAX_FILE_BYTES,
        _ZIP_MAX_FILES,
        _ZIP_MAX_TOTAL_BYTES,
    )
    tmp_gh_zip: Optional[Path] = None
    try:
        with _tf.NamedTemporaryFile(prefix="plg_gh_", suffix=".zip", delete=False) as tf_obj:
            tmp_gh_zip = _P(tf_obj.name)
        tmp_gh_zip.write_bytes(blob)

        if b.subdir:
            # 子目录场景: 在临时目录中流式安全解包（拒绝符号链接/越界/解压炸弹），只按子目录装
            with _tf.TemporaryDirectory(prefix="plg_imp_") as td:
                td_root = _P(td).resolve()
                extracted_files = 0
                extracted_total = 0
                with _zf.ZipFile(tmp_gh_zip) as zf:
                    for i in zf.infolist():
                        if i.is_dir():
                            continue
                        if (i.external_attr >> 16) & 0o170000 == 0o120000:
                            raise HTTPException(status_code=400, detail="仓库 zip 包含符号链接条目，已拒绝")
                        norm = i.filename.replace("\\", "/")
                        rel = norm.split("/", 1)[1] if "/" in norm else ""
                        if (
                            not rel
                            or "\x00" in rel
                            or ":" in rel
                            or rel.startswith("/")
                            or ".." in rel.split("/")
                        ):
                            continue
                        extracted_files += 1
                        if extracted_files > _ZIP_MAX_FILES:
                            raise HTTPException(status_code=400, detail="仓库 zip 文件数超过上限")
                        tgt = (td_root / _P(*rel.split("/"))).resolve()
                        if not tgt.is_relative_to(td_root):
                            continue
                        tgt.parent.mkdir(parents=True, exist_ok=True)
                        file_written = 0
                        with zf.open(i) as src, open(tgt, "wb") as dst:
                            while True:
                                chunk = src.read(65536)
                                if not chunk:
                                    break
                                file_written += len(chunk)
                                extracted_total += len(chunk)
                                if file_written > _ZIP_MAX_FILE_BYTES:
                                    raise HTTPException(status_code=400, detail="仓库 zip 单文件解压超过上限")
                                if extracted_total > _ZIP_MAX_TOTAL_BYTES:
                                    raise HTTPException(status_code=400, detail="仓库 zip 解压总量超过上限")
                                dst.write(chunk)
                sub = (td_root / _P(*b.subdir.split("/"))).resolve()
                if not sub.is_relative_to(td_root):
                    raise HTTPException(status_code=400, detail=(
                        "subdir 解析越界: %s" % b.subdir))
                if not (sub / "manifest.json").is_file():
                    raise HTTPException(status_code=400, detail=(
                        "subdir=%s 下没有 manifest.json" % b.subdir))
                rm = json.loads((sub / "manifest.json").read_text(encoding="utf-8"))
                sub_pid = str((rm or {}).get("plugin_id") or "").strip()
                if not sub_pid or not ID_RE.match(sub_pid):
                    raise HTTPException(status_code=400, detail=(
                        "manifest.json 缺少有效 plugin_id"))
                stage = (td_root / "_stage").resolve()
                stage.mkdir(parents=True, exist_ok=True)
                final = (stage / sub_pid).resolve()
                if not final.is_relative_to(stage) or final.name != sub_pid:
                    raise HTTPException(status_code=400, detail="manifest.json 缺少有效 plugin_id")
                _sh.copytree(sub, final, symlinks=False)
                return await plugins_import_local(
                    {"path": str(final), "confirm": True, "enable": b.enable},
                    request=request)

        # P1-8 / MED-02: 先对临时文件做代码体扫描，拒绝时自动 unlink 不留残骸到市场目录
        _reject_plugin_code(zip_path=str(tmp_gh_zip))
        imp_dir = (_h()._market_dir() / "imported").resolve()
        imp_dir.mkdir(parents=True, exist_ok=True)
        dest = (imp_dir / ("%s-%s.zip" % (name, ref or "zip"))).resolve()
        if dest.parent != imp_dir:
            raise HTTPException(status_code=400, detail="导入目标路径越界")
        _sh.move(str(tmp_gh_zip), str(dest))
        tmp_gh_zip = None
    finally:
        if tmp_gh_zip is not None:
            try:
                tmp_gh_zip.unlink(missing_ok=True)
            except OSError:
                pass
    gh_owner = _plugin_installer_owner()
    gh_pm = _h()._pm()
    gh_pid = _peek_zip_plugin_id(gh_pm, str(dest))
    if gh_pid:
        _set_pending_owner_safe(gh_pm, gh_pid, gh_owner)
    try:
        r = await gh_pm.install(None, str(dest), enable=b.enable)
    except ManifestError as e:
        raise HTTPException(status_code=400,
                            detail={"error": str(e), "errors": e.errors})
    except HTTPException:
        raise
    except Exception as e:                                # noqa: BLE001
        raise HTTPException(status_code=400,
                            detail="%s: %s" % (type(e).__name__, e))
    # P1-4: 归属租户接线 (zip 内 manifest 可能自带 installer_owner 伪装,
    # install 后按真实落位 pid 显式覆盖; 无身份 → None, 插件侧拒绝)。
    _set_installer_owner_safe(gh_pm, str(r.get("plugin_id") or gh_pid), gh_owner)
    return r


@router.post("/api/plugins/scaffold")
def plugins_scaffold(b: "ScaffoldIn", request: Request) -> Dict[str, Any]:
    """在插件市场目录生成一个最小可运行插件骨架（仅管理员，不自动安装）。"""
    _require_admin_plugin(request)
    import re as _re
    pid = (b.plugin_id or "").strip()
    if not _re.match(r"^[a-z0-9][a-z0-9_.-]{2,48}$", pid):
        raise HTTPException(status_code=400,
                            detail="plugin_id 只允许小写字母/数字/._-，3-49 位")
    root = _h()._market_dir() / pid
    if root.exists():
        raise HTTPException(status_code=409, detail="目录已存在: %s" % root)
    root.mkdir(parents=True, exist_ok=False)
    events = [e for e in (b.events or []) if e]
    perms = [p for p in (b.permissions or ["read:store"]) if p]
    target_plat = str(b.platform or "global").strip().lower() or "global"
    from ..plugin_manifest import PLATFORM_SLUG_RE
    if target_plat != "global" and not PLATFORM_SLUG_RE.match(target_plat):
        raise HTTPException(status_code=400, detail="platform 格式非法 (需 'global' 或 2-32 位小写平台标识)")
    manifest = {
        "plugin_id": pid,
        "name": b.name or pid,
        "version": "0.1.0",
        "author": "local",
        "description": b.description or "本地新建插件",
        "platform": target_plat,
        "platforms": ["*"] if target_plat == "global" else [target_plat],
        "entrypoint": "plugin.py",
        "permissions": perms,
        "event_subscriptions": events,
        "config": {},
        "requires": {"platform": "1.0.0"},
        "ui": [],
    }
    (root / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    doc_literal = json.dumps(b.description or pid, ensure_ascii=False)
    (root / "plugin.py").write_text(
        '''# -*- coding: utf-8 -*-
%s
from __future__ import annotations


class Plugin:
    def __init__(self, ctx):
        self.ctx = ctx

    def on_load(self):
        self.ctx.log("loaded: %s")

    def on_enable(self):
        pass

    def on_disable(self):
        pass

    def on_unload(self):
        pass

    # 事件回调按 manifest.event_subscriptions 自动映射: room.sample -> on_room_sample
    def on_room_sample(self, ev):
        pass


def setup(ctx):
    return Plugin(ctx)
''' % (doc_literal, pid), encoding="utf-8")
    (root / "README.md").write_text(
        "# %s\n\n%s\n\n- plugin_id: `%s`\n- 目标平台: `%s`\n- 事件: %s\n- 权限: %s\n"
        % (b.name or pid, b.description or "", pid, target_plat,
           ", ".join(events) or "(无)", ", ".join(perms)), encoding="utf-8")
    return {"ok": True, "plugin_id": pid, "platform": target_plat, "dir": str(root),
            "files": ["manifest.json", "plugin.py", "README.md"],
            "next": "到「市场」里对该插件做静态检查，再安装"}


@router.post("/api/plugins/install")
async def plugins_install(b: PluginInstallIn,
                          request: Request = None) -> Dict[str, Any]:
    """安装插件。body: manifest (+ 可选 zip_path)。校验失败返回 400 并列出全部问题。

    阶段1-③加固: (0) 仅系统管理员可调用; (1) 需 confirm=true 显式确认; (2) zip_path 只允许
    插件市场目录内的 .zip (见 _resolve_market_zip), 堵死"任意本地 zip
    -> 解包执行"的远程 RCE 通道。
    """
    if request is not None:
        _require_admin_plugin(request)
    from ..plugin_manifest import ManifestError
    if not b.confirm:
        raise HTTPException(status_code=400,
                            detail="安装需显式确认 (confirm=true)")
    zip_path: Optional[str] = b.zip_path
    if zip_path:
        try:
            zip_path = str(_resolve_market_zip(zip_path))
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        # P1-8: 直接安装 zip 同样强制代码体扫描 (与市场/导入路径同一词表)。
        _reject_plugin_code(zip_path=zip_path)
    # P1-4: 归属租户接线。请求 manifest 自带的 installer_owner 一律剥除
    # (manifest 显式字段优先级最高, 不剥等于攻击者可自封归属), 归属以
    # 当前请求用户为准; 无身份 → None (插件侧 store_query 拒绝, fail-closed)。
    manifest = dict(b.manifest) if b.manifest is not None else None
    if manifest is not None:
        manifest.pop("installer_owner", None)
    owner = _plugin_installer_owner()
    pm = _h()._pm()
    pid0 = str((manifest or {}).get("plugin_id") or "")
    if not pid0 and zip_path:
        pid0 = _peek_zip_plugin_id(pm, zip_path)
    if pid0:
        _set_pending_owner_safe(pm, pid0, owner)
        _set_installer_owner_safe(pm, pid0, owner)
    try:
        r = await pm.install(manifest, zip_path, enable=b.enable)
    except ManifestError as e:
        raise HTTPException(status_code=400,
                            detail={"error": str(e), "errors": e.errors})
    except HTTPException:
        raise
    except Exception as e:                                # noqa: BLE001
        raise HTTPException(status_code=400,
                            detail="%s: %s" % (type(e).__name__, e))
    # zip 路径 manifest=None, install 前拿不到 pid —— 装完后按返回的
    # plugin_id 再写一次, 同时覆盖 zip 内 manifest 自带的伪装键。
    _set_installer_owner_safe(pm, str(r.get("plugin_id") or pid0), owner)
    eff_pid = str(r.get("plugin_id") or pid0)
    _notify(owner or "", "success", "account_system", f"插件安装完成 ({eff_pid})", f"已成功安装插件 {eff_pid}", payload={"plugin_id": eff_pid})
    return r


@router.get("/api/plugins/{plugin_id}")
def plugins_get(plugin_id: str, request: Request) -> Dict[str, Any]:
    pid = _ensure_user_plugin_access(request, plugin_id)
    pm = _h()._pm()
    rec = pm.get_record(pid)
    if not rec:
        raise HTTPException(status_code=404, detail="插件未加载: %s" % pid)
    uid, _, is_admin = _plugin_actor(request)
    st = _h()._store()
    pol = st.get_plugin_policy(rec.plugin_id)
    out = rec.public()
    out["manifest"] = rec.manifest
    out["review"] = rec.review
    out["allow_users"] = bool(pol.get("allow_users", True))
    if not is_admin:
        up = st.get_user_plugin(uid, rec.plugin_id) if uid else None
        blocked = (not out["allow_users"]) or (not rec.enabled)
        out["installed"] = bool(up and up.get("installed"))
        out["user_enabled"] = bool(up and up.get("enabled"))
        out["blocked_by_admin"] = blocked
        out["enabled"] = bool(out["installed"] and out["user_enabled"] and not blocked)
        _sanitize_plugin_row_for_user(out)
    return out


@router.post("/api/plugins/{plugin_id}/admin/policy")
async def plugins_admin_policy(plugin_id: str, b: PluginPolicyIn, request: Request) -> Dict[str, Any]:
    """仅系统管理员：设置插件对普通用户的全局开放/禁用策略（最高管理权限）。"""
    _, uname = _require_admin_plugin(request)
    pid = _resolve_plugin_id(plugin_id)
    st = _h()._store()
    pol = await st.set_plugin_policy(pid, allow_users=b.allow_users, note=b.note, updated_by=uname or "admin")
    return {"ok": True, "plugin_id": pid, "policy": pol}


@router.post("/api/plugins/{plugin_id}/enable")
async def plugins_enable(plugin_id: str, request: Request) -> Dict[str, Any]:
    from ..plugin_host import PluginLoadError
    pid = _resolve_plugin_id(plugin_id)
    uid, _, is_admin = _plugin_actor(request)
    if not is_admin:
        if not uid:
            raise HTTPException(status_code=401, detail="请先登录账号")
        st = _h()._store()
        pol = st.get_plugin_policy(pid)
        if not pol.get("allow_users", True):
            raise HTTPException(status_code=403, detail=f"管理员已全局禁用插件 {pid}，暂不可启用")
        pm = _h()._pm()
        rec = pm.get_record(pid)
        if rec is None or not rec.enabled:
            raise HTTPException(status_code=403, detail=f"管理员已在全站停用插件 {pid}，暂不可启用")
        cur = st.get_user_plugin(uid, pid)
        if not cur or not cur.get("installed"):
            raise HTTPException(status_code=404, detail=f"您尚未安装插件 {pid}，请先在插件市场安装")
        up = await st.set_user_plugin(uid, pid, installed=True, enabled=True)
        return {"ok": True, "scope": "user", "plugin_id": pid, "enabled": True, "state": "enabled", "user_plugin": up}
    try:
        return await _h()._pm().enable(pid)
    except PluginLoadError as e:
        raise HTTPException(status_code=404, detail=str(e))


@router.post("/api/plugins/{plugin_id}/disable")
async def plugins_disable(plugin_id: str, request: Request) -> Dict[str, Any]:
    from ..plugin_host import PluginLoadError
    pid = _resolve_plugin_id(plugin_id)
    uid, _, is_admin = _plugin_actor(request)
    if not is_admin:
        if not uid:
            raise HTTPException(status_code=401, detail="请先登录账号")
        st = _h()._store()
        cur = st.get_user_plugin(uid, pid)
        if not cur or not cur.get("installed"):
            raise HTTPException(status_code=404, detail=f"您尚未安装插件 {pid}")
        up = await st.set_user_plugin(uid, pid, installed=True, enabled=False)
        _notify(uid, "info", "account_system", f"插件已停用 ({pid})", f"已在个人工作区停用插件 {pid}", payload={"plugin_id": pid, "scope": "user"})
        return {"ok": True, "scope": "user", "plugin_id": pid, "enabled": False, "state": "disabled", "user_plugin": up}
    try:
        res = await _h()._pm().disable(pid)
        _notify(uid or "admin", "info", "account_system", f"全局插件已停用 ({pid})", f"管理员已停用全局插件 {pid}", payload={"plugin_id": pid, "scope": "global"})
        return res
    except PluginLoadError as e:
        raise HTTPException(status_code=404, detail=str(e))


@router.post("/api/plugins/{plugin_id}/reload")
async def plugins_reload(plugin_id: str, request: Request) -> Dict[str, Any]:
    _require_admin_plugin(request)
    pid = _resolve_plugin_id(plugin_id)
    from ..plugin_manifest import ManifestError
    try:
        return await _h()._pm().reload(pid)
    except ManifestError as e:
        raise HTTPException(status_code=400,
                            detail={"error": str(e), "errors": e.errors})
    except Exception as e:                                # noqa: BLE001
        raise HTTPException(status_code=400,
                            detail="%s: %s" % (type(e).__name__, e))


@router.post("/api/plugins/{plugin_id}/uninstall")
async def plugins_uninstall(plugin_id: str,
                            request: Request,
                            remove_files: bool = True) -> Dict[str, Any]:
    pid = _resolve_plugin_id(plugin_id)
    uid, _, is_admin = _plugin_actor(request)
    if not is_admin:
        if not uid:
            raise HTTPException(status_code=401, detail="请先登录账号")
        st = _h()._store()
        up = await st.set_user_plugin(uid, pid, installed=False, enabled=False)
        _notify(uid, "info", "account_system", f"插件已卸载 ({pid})", f"已从个人工作区卸载插件 {pid}", payload={"plugin_id": pid, "scope": "user"})
        return {"ok": True, "scope": "user", "plugin_id": pid, "removed": [], "user_plugin": up}
    res = await _h()._pm().uninstall(pid, remove_files=remove_files)
    _notify(uid or "admin", "info", "account_system", f"全局插件已卸载 ({pid})", f"管理员已卸载全局插件 {pid}", payload={"plugin_id": pid, "scope": "global"})
    return res


@router.get("/api/plugins/{plugin_id}/health")
def plugins_health(plugin_id: str, request: Request) -> Dict[str, Any]:
    """健康状态: 崩溃次数 / 最后错误 / 重启次数 / 订阅投递统计（仅管理员）。"""
    _require_admin_plugin(request)
    return _h()._pm().health(_resolve_plugin_id(plugin_id))


@router.get("/api/plugins/{plugin_id}/ui")
async def plugins_ui(plugin_id: str, request: Request) -> Dict[str, Any]:
    """面板 schema + 实际数据 (前端纯渲染)。"""
    pid = _ensure_user_plugin_access(request, plugin_id)
    return await _h()._pm().resolve_panels(pid)


@router.get("/api/plugins/{plugin_id}/ui/{panel_key}")
async def plugins_ui_panel(plugin_id: str, panel_key: str, request: Request) -> Dict[str, Any]:
    pid = _ensure_user_plugin_access(request, plugin_id)
    j = await _h()._pm().resolve_panel(pid, panel_key)
    if not j.get("ok"):
        raise HTTPException(status_code=404,
                            detail={"error": j.get("error"),
                                    "available": j.get("available")})
    return j


@router.post("/api/plugins/{plugin_id}/config")
async def plugins_set_config(plugin_id: str, b: PluginConfigIn, request: Request) -> Dict[str, Any]:
    """仅系统管理员：保存插件全局自定义配置。"""
    _require_admin_plugin(request)
    pid = _resolve_plugin_id(plugin_id)
    pm = _h()._pm()
    rec = pm.get_record(pid)
    if not rec:
        raise HTTPException(status_code=404, detail="插件未加载: %s" % pid)
    path = "plugin_config.%s" % rec.plugin_id
    if not path.startswith("plugin_config."):
        raise HTTPException(status_code=400, detail="非法配置路径")
    r = await _h()._settings().set(path, b.values, by="plugin-config:%s" % rec.plugin_id)
    if rec.ctx is not None:
        rec.ctx.config = dict(b.values)
    return {"ok": bool(r.get("ok")), "path": path, "result": r}


@router.post("/api/plugins/{plugin_id}/upgrade")
async def plugins_upgrade(plugin_id: str, request: Request) -> Dict[str, Any]:
    """仅系统管理员：从市场检查并升级已安装插件，重新加载。"""
    _require_admin_plugin(request)
    pid = _resolve_plugin_id(plugin_id)
    pm = _h()._pm()
    m = _h()._mkt()
    try:
        await pm.disable(pid)
    except Exception:
        pass
    r = m.install_from_market(pid)
    if not r.get("ok"):
        try:
            await pm.enable(pid)
        except Exception:
            pass
        raise HTTPException(status_code=400, detail={"errors": r.get("errors")})
    rel = await pm.reload(pid)
    return {"ok": True, "plugin_id": pid, "reload": rel}


@router.post("/api/plugins/{plugin_id}/action/{action_name}")
async def plugins_action(plugin_id: str, action_name: str, body: Optional[Dict[str, Any]] = None, request: Request = None) -> Dict[str, Any]:
    """调用插件暴露的 action_* 动作 (支持旧插件 ID 自动映射至合并套件与多租户权限校验)。"""
    from ..auth import current_user_var
    pid = _ensure_user_plugin_access(request, plugin_id) if request is not None else _resolve_plugin_id(plugin_id)
    act = str(action_name or "").strip()
    if not act or act.startswith("_") or not re.match(r"^[A-Za-z][A-Za-z0-9_]*$", act):
        raise HTTPException(status_code=400, detail=f"非法插件动作名: {action_name}")
    pm = _h()._pm()
    rec = pm.get_record(pid)
    if not rec:
        raise HTTPException(status_code=404, detail=f"插件未安装或未加载: {pid}")
    if not rec.enabled:
        raise HTTPException(status_code=400, detail=f"插件已停用，请先启用插件: {pid}")
    if not rec.instance:
        raise HTTPException(status_code=400, detail=f"插件实例未就绪: {pid}")

    inst = rec.instance
    fn = getattr(inst, f"action_{act}", None)
    if not fn or not callable(fn):
        raise HTTPException(status_code=404, detail=f"插件 {pid} 未定义动作: {action_name}")

    import inspect
    sig = inspect.signature(fn)
    params = sig.parameters
    u = _h()._current_user(request) if request is not None else None
    cv_tok = None
    try:
        if u:
            cv_tok = current_user_var.set(u)
        if len(params) == 0:
            res = fn()
        elif len(params) == 1 and list(params.keys())[0] in ("params", "body", "data", "payload"):
            b = body or {}
            res = fn(b)
        else:
            b = body or {}
            kw = {k: v for k, v in b.items() if k in params}
            res = fn(**kw)

        if inspect.isawaitable(res):
            res = await res
        return {"ok": True, "plugin_id": rec.plugin_id, "action": action_name, "data": res}
    except Exception as e:
        _h()._log.error("Plugin action %s.%s error: %s", pid, action_name, e, exc_info=True)
        return {"ok": False, "plugin_id": rec.plugin_id, "action": action_name, "error": str(e)}
    finally:
        if cv_tok is not None:
            current_user_var.reset(cv_tok)

