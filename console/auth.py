# -*- coding: utf-8 -*-
"""控制台 API Token 鉴权 (阶段1-③)。

安全模型
--------
* 全部 ``/api/*`` 端点 (含 SSE 流式响应) 默认需要 Token, 支持两种请求头:
  ``Authorization: Bearer <token>`` 或 ``X-Console-Token: <token>``;
* Token 来源优先级: ``DY_CONSOLE_TOKEN`` 环境变量 > ``console/data/console.token``
  文件。文件不存在时首次自动生成 (``secrets.token_urlsafe(32)``) 并以 0600
  权限落盘; 日志只提示文件位置, **绝不打印 token 值本身**;
* 路径豁免: OPTIONS 预检 (CORS)、``/api/health``、非 ``/api`` 前缀的静态资源
  (SPA 页面本身不含敏感数据, 且用户需先打开页面才能配置 token);
  ``/docs`` / ``/redoc`` / ``/openapi.json`` 会泄露 API 攻击面结构, 不豁免;
* 降级模式: ``DY_CONSOLE_AUTH=0|false|off|no`` 可显式关闭鉴权 (默认开启),
  仅在绑定回环地址 (127.0.0.1/localhost/::1) 时允许关闭, 非回环绑定
  **拒绝启动** (2026-11-06 审计 P1-3); 关闭时保持**匿名语义** —— 不再给
  每个请求注入 admin 身份, admin 级 API 自然被端点内权限闸拒绝;
* websocket scope 一律显式拒绝 (当前零 WS 端点, 见审计 P3-20);
* ``DY_CONSOLE_TOKEN`` 弱值 (长度 < 32) 拒绝采用, 回退文件 token (P3-1)。

实现说明: 纯 ASGI middleware (非 BaseHTTPMiddleware), 对 SSE 流式响应零包装。
注册顺序必须**早于** CORSMiddleware (add_middleware 先注册者位于内层), 使
TokenAuth 位于 CORS 内层 —— 这样 401 响应回升时会被 CORS 补上
``Access-Control-Allow-Origin`` 等头, 跨域前端才能读到 401 状态码而不是被
浏览器吞成网络错误; OPTIONS 预检则由 CORS 在外层直接短路返回。
"""
from __future__ import annotations

import hmac
import logging
import os
import re
import secrets
import threading
import time
from contextvars import ContextVar
from pathlib import Path
from typing import Any, Dict, Optional

from .cryptobox import secure_file_permissions

logger = logging.getLogger("console.auth")

# 当前请求绑定的租户用户上下文
current_user_var: ContextVar[Optional[Dict[str, Any]]] = ContextVar("current_user_var", default=None)
# 标记当前协程是否处于 HTTP 请求链中，用于严格区分「未登录匿名 HTTP」与「后台守护进程」
in_http_request_var: ContextVar[bool] = ContextVar("in_http_request_var", default=False)

# 匿名身份 (2026-11-06 审计 P1-2): 无请求上下文时的 fail-closed 兜底。
# 为什么 id 是空串而不是 "anonymous": live_rank.py / live_recorder.py 的
# 后台任务调用点按 ``u.get("id") or "admin"`` 取 owner —— 空 id 让这些
# 调用点保持原有 owner 维度语义 ("admin" 名下), 只有 is_admin 维度收紧
# 为 False (保守方向); 若填非空 id, 后台任务的 owner 会凭空变成一个
# 不存在的租户, 清理/预热行为被静默破坏。role 用不存在的 "anonymous",
# 让所有 ``role == "admin"`` 判定落空 —— 公开商城端点的 include_all
# 不再泄露草稿, 管理端点自然 403。
ANONYMOUS_USER: Dict[str, Any] = {
    "id": "", "username": "anonymous", "role": "anonymous", "status": "anonymous",
}


def get_current_user() -> Dict[str, Any]:
    """获取当前协程绑定的用户上下文, 无上下文时返回**匿名身份** (fail-closed)。

    旧实现回退 admin (fail-open): 中间件执行顺序异常或公开端点无身份时,
    端点内的权限判定全部按 admin 放行 —— 公开商城 GET 借 ``include_all``
    泄露未上架草稿 (2026-11-06 审计 P1-2)。现在匿名态 ``role`` 为
    ``anonymous``, 任何 ``is_admin`` 判定为 False; 需要真实身份的调用方
    应先判断 role/id, 而不是假定总能拿到 admin。
    """
    u = current_user_var.get()
    if u and isinstance(u, dict):
        return u
    return dict(ANONYMOUS_USER)

# token 文件: console/data/console.token (敏感凭据, 已加入 .gitignore)
TOKEN_FILE = Path(__file__).resolve().parent / "data" / "console.token"

# DY_CONSOLE_AUTH 显式关闭鉴权的取值 (大小写不敏感); 未设置或其余值一律开启
_AUTH_OFF_VALUES = ("0", "false", "off", "no")

# P1-3: 允许关闭鉴权的回环绑定地址 (与 run.py 的 host 判定对齐)
_LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "::1")

# 无需鉴权的 API 路径 (健康检查供探活 / 容器编排用 / SaaS 登录注册 / 官方滑块验证)
_PUBLIC_API_PATHS = (
    "/api/health",
    "/healthz",
    "/api/auth/login",
    "/api/auth/register",
    "/api/auth/status",
    "/verify-official",
    "/api/security/public_key",
    "/api/guest/status",
    "/api/video/detail",
    "/api/image_text/detail",
    "/api/media/download_file",
    "/api/media/proxy_stream",
    "/api/features",
)

# 短时效 HMAC 签名直链（仅限单素材或自动剪辑工程预览 GET/HEAD，无需在 URL 中暴露会话 Token）
_SIGNED_MEDIA_ASSET_RE = re.compile(
    r"^/api/media_assets/(ma_[a-f0-9]{12,24})/(file|poster)$"
)
_SIGNED_AUTO_EDIT_PREVIEW_RE = re.compile(
    r"^/api/auto_edit/projects/([a-zA-Z0-9._-]{4,64})/preview$"
)

# API 结构泄露面: 虽不带 /api 前缀, 但暴露全部端点定义, 必须鉴权
_DOCS_PATHS = ("/docs", "/redoc", "/openapi.json")

_lock = threading.Lock()
_file_token_cache: Optional[str] = None
_logged_token_hint = False
_warned_auth_off = False
_warned_weak_env_token = False


# ---------------------------------------------------------------- 开关与 token
def auth_enabled() -> bool:
    """鉴权开关: 默认开启, 仅 DY_CONSOLE_AUTH 显式为关闭值时关闭。

    每次调用都读环境变量 (开销可忽略), 便于测试/运维进程内切换。
    """
    v = os.environ.get("DY_CONSOLE_AUTH", "").strip().lower()
    return v not in _AUTH_OFF_VALUES


def bind_host_from_env() -> str:
    """推断服务绑定地址 —— 与 console/run.py 的取值逻辑保持一致。

    run.py 无法从本模块反向修改, 因此这里复刻它的规则:
    ``DY_CONSOLE_HOST`` 优先; 未设置时若存在 ``PORT`` (云托管形态) 默认
    绑 0.0.0.0, 否则绑 127.0.0.1。
    """
    return (os.environ.get("DY_CONSOLE_HOST", "").strip().lower()
            or ("0.0.0.0" if os.environ.get("PORT") else "127.0.0.1"))


def ensure_auth_off_bind_safety() -> None:
    """P1-3: AUTH=0 且绑定非回环地址时**拒绝启动**。

    落点说明 (run.py 无法改): 本函数是 ``auth_enabled()`` 的兄弟函数,
    由两处必经路径调用 —— ① ``startup_banner()`` (run.py 启动时调用);
    ② ``TokenAuthMiddleware.__init__`` (任何构建 app 的方式都会实例化
    中间件栈, 兜住 uvicorn --factory / TestClient 等不经 run.py 的场景)。
    抛 RuntimeError 让进程启动失败, 宁可起不来也不裸奔公网。
    """
    if auth_enabled():
        return
    host = bind_host_from_env()
    if host not in _LOOPBACK_HOSTS:
        raise RuntimeError(
            "拒绝启动: DY_CONSOLE_AUTH=0 (鉴权关闭) 但服务绑定在 %s —— "
            "非回环地址上关闭鉴权会把全部 API (含 reveal 明文凭据 / 插件"
            "安装 / 设置写入) 暴露给外部网络。请删除 DY_CONSOLE_AUTH 或改绑 "
            "127.0.0.1 (审计 2026-11-06 P1-3)。" % host)


def _read_or_create_file_token() -> Optional[str]:
    """读文件 token; 不存在则生成并落盘 (0600, 原子替换)。结果进程内缓存。"""
    global _file_token_cache, _logged_token_hint
    if _file_token_cache is not None:
        return _file_token_cache
    with _lock:
        if _file_token_cache is not None:
            return _file_token_cache
        try:
            path = TOKEN_FILE
            if path.is_file():
                tok = path.read_text(encoding="utf-8").strip()
                if tok:
                    _file_token_cache = tok
                    return tok
            # 首次生成: 写临时文件后原子 rename, 避免半截文件被读到
            path.parent.mkdir(parents=True, exist_ok=True)
            tok = secrets.token_urlsafe(32)
            tmp = path.with_name(path.name + ".tmp")
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(tok + "\n")
            os.replace(tmp, path)
            # HD-05: 跨平台凭证文件权限加固 (Windows NTFS DACL 阻断继承)
            secure_file_permissions(path)
            _file_token_cache = tok
            if not _logged_token_hint:
                _logged_token_hint = True
                logger.warning(
                    "[auth] 已自动生成控制台 API Token 并保存到 %s "
                    "(权限 0600, 已被 .gitignore 忽略)。"
                    "请手工复制该文件内容, 粘贴到前端「设置 → 控制台鉴权」;"
                    "也可用环境变量 DY_CONSOLE_TOKEN 覆盖。", path)
            return tok
        except OSError as e:
            # 读写失败不阻断服务启动, 只是文件 token 通道不可用
            logger.error("[auth] token 文件读取/生成失败: %s", e)
            return None


def get_token() -> Optional[str]:
    """当前生效 token: 环境变量优先, 其次文件 (不存在则自动生成)。

    P3-1 (2026-11-06): 环境变量 token 长度 < 32 视为弱值 —— 运维常见误配
    ``DY_CONSOLE_TOKEN=1`` 会直接成为管理员密钥。弱值**拒绝采用**并回退
    文件 token (启动日志 warning 一次)。选择回退而非拒绝启动: 不破坏
    依赖该变量做非生产部署的现有环境, 弱值只是不被采纳。
    """
    global _warned_weak_env_token
    env = os.environ.get("DY_CONSOLE_TOKEN", "").strip()
    if env:
        if len(env) >= 32:
            return env
        if not _warned_weak_env_token:
            _warned_weak_env_token = True
            logger.warning(
                "[auth] DY_CONSOLE_TOKEN 长度 %d < 32, 视为弱值拒绝采用 "
                "(不作为管理员密钥), 回退文件 token。请使用 "
                "secrets.token_urlsafe(32) 生成的强 token。", len(env))
    return _read_or_create_file_token()


def verify(token: Optional[str]) -> bool:
    """校验请求方 token (管理员密钥常数时间校验, 或 SaaS 用户 Session Token / Scoped PAT 校验)。"""
    cur = get_token()
    if cur and token and hmac.compare_digest(cur.encode("utf-8"), token.encode("utf-8")):
        return True
    if token and token.startswith("saas."):
        from .user_auth import verify_user_token
        return verify_user_token(token) is not None
    if token and token.startswith("pat."):
        from .user_auth import verify_pat
        return verify_pat(token) is not None
    return False


def reset_cache() -> None:
    """清空文件 token 缓存 (验证脚本 / 运维轮换 token 文件时使用)。"""
    global _file_token_cache
    with _lock:
        _file_token_cache = None


# ---------------------------------------------------------------- 请求判定
def _is_public_path(path: str, method: str = "GET") -> bool:
    """豁免判定: 健康 API、静态资源 (非 /api 前缀) 放行; docs 面不豁免。"""
    if path in _DOCS_PATHS:
        return False
    # 商城与广告位只对 GET 放行公开浏览；平台目录 GET /api/platforms 也公开元数据（内部匿名零租户泄露）
    if method == "GET" and (
        path == "/api/platforms"
        or path.startswith("/api/ads/slots")
        or path.startswith("/api/self_products")
        or path.startswith("/api/mall/config")
    ):
        return True
    for p in _PUBLIC_API_PATHS:
        if path == p or path.startswith(p + "/"):
            return True
    # 非 /api 前缀 -> SEC-10: 仅允许 GET/HEAD 方法访问静态资源与 SPA 路由，拦截内部 /__ 端点
    if path != "/api" and not path.startswith("/api/"):
        if method in ("GET", "HEAD") and not path.startswith("/__"):
            return True
        return False
    return False


def _extract_token(scope: dict) -> Optional[str]:
    """从请求提取 token。

    优先请求头: ``Authorization: Bearer <t>`` / ``X-Console-Token: <t>``。
    ``<video src>`` 无法带自定义头，所以**只对录像文件路由**额外接受
    ``?token=``；其它 API 仍只认请求头，避免 token 出现在日志/历史里。
    """
    for name, value in scope.get("headers") or []:
        if name == b"authorization":
            parts = bytes(value).split(None, 1)
            if len(parts) == 2 and parts[0].lower() == b"bearer":
                return parts[1].decode("utf-8", "replace").strip()
        elif name == b"x-console-token":
            return bytes(value).decode("utf-8", "replace").strip()
    path = scope.get("path") or ""
    if path.startswith("/api/live/record/file"):
        from urllib.parse import parse_qsl
        raw = scope.get("query_string") or b""
        for key, val in parse_qsl(raw.decode("latin-1", "replace")):
            if key in ("token", "access_token") and val:
                return val.strip()
    return None


def _try_verify_signed_media_request(
    scope: dict, method: str, path: str
) -> Optional[Dict[str, Any]]:
    """校验短时效 HMAC 签名的单素材媒体访问链接 (GET/HEAD /api/media_assets/{id}/file|poster)。"""
    if method not in ("GET", "HEAD"):
        return None
    m = _SIGNED_MEDIA_ASSET_RE.match(path)
    m_ae = None if m else _SIGNED_AUTO_EDIT_PREVIEW_RE.match(path)
    if not m and not m_ae:
        return None
    raw_qs = scope.get("query_string") or b""
    if not raw_qs:
        return None
    from urllib.parse import parse_qsl
    params = dict(parse_qsl(raw_qs.decode("latin-1", "replace"), keep_blank_values=False))
    uid = (params.get("uid") or "").strip()
    exp_raw = (params.get("exp") or "").strip()
    sig = (params.get("sig") or "").strip()
    if not uid or not exp_raw or not sig:
        return None
    try:
        exp_int = int(exp_raw)
    except (TypeError, ValueError):
        return None
    if m:
        asset_id = m.group(1)
        try:
            from . import media_library
            verify_fn = getattr(media_library, "verify_media_access", None)
            if not callable(verify_fn):
                return None
            if verify_fn(uid, asset_id, exp_int, sig):
                return {"id": uid, "username": uid, "role": "user", "status": "active"}
        except Exception as exc:
            logger.debug("[auth] signed media verify failed: %s", exc)
        return None
    if m_ae:
        project_id = m_ae.group(1)
        kind = (params.get("kind") or "proxy").strip().lower()
        filename = (params.get("file") or "").strip()
        try:
            from .routes import auto_edit as ae_routes
            verify_ae = getattr(ae_routes, "_verify_preview_token", None)
            if callable(verify_ae) and verify_ae(uid, project_id, kind, filename, exp_int, sig):
                return {"id": uid, "username": uid, "role": "user", "status": "active"}
        except Exception as exc:
            logger.debug("[auth] signed auto_edit preview verify failed: %s", exc)
    return None


def _warn_auth_off_once() -> None:
    """降级模式醒目警告, 整个进程只打一次 (避免每请求刷屏)。"""
    global _warned_auth_off
    if _warned_auth_off:
        return
    _warned_auth_off = True
    bar = "=" * 64
    logger.warning(bar)
    logger.warning("[auth] !! 鉴权已被 DY_CONSOLE_AUTH 显式关闭, 全部 API 裸奔 !!")
    logger.warning("[auth] 仅当服务绑定 127.0.0.1 的本地开发环境才允许关闭;")
    logger.warning("[auth] 绑定 0.0.0.0 / 对外暴露时必须开启鉴权 (删除该环境变量)。")
    logger.warning(bar)


async def _send_unauthorized(send) -> None:
    """401 JSON 响应: 统一文案, 不泄露缺失的是哪种凭据/哪一步失败。"""
    body = b'{"detail":"unauthorized"}'
    await send({
        "type": "http.response.start",
        "status": 401,
        "headers": [
            (b"content-type", b"application/json"),
            (b"content-length", str(len(body)).encode("ascii")),
            (b"www-authenticate", b'Bearer realm="console"'),
        ],
    })
    await send({"type": "http.response.body", "body": body})


async def _send_forbidden(send, detail: str, code: str = "FORBIDDEN") -> None:
    """403 JSON 响应: 零信任分级权限拦截阻断。"""
    import json
    body = json.dumps({"detail": detail, "code": code}, ensure_ascii=False).encode("utf-8")
    await send({
        "type": "http.response.start",
        "status": 403,
        "headers": [
            (b"content-type", b"application/json; charset=utf-8"),
            (b"content-length", str(len(body)).encode("ascii")),
        ],
    })
    await send({"type": "http.response.body", "body": body})


def zero_trust_mode() -> str:
    """Endpoint policy: audit preserves legacy fallback; enforce denies it."""
    try:
        from .api import _state
        settings = _state.get("settings")
        value = settings.get("security.zero_trust_mode", "audit") if settings else "audit"
    except Exception:
        value = "audit"
    return str(value or "audit").strip().lower()


def _verify_zero_trust_access(user_info: dict, method: str, path: str) -> tuple[bool, str, str]:
    """严格校验当前用户是否有权访问该端点。
    
    返回: (allowed: bool, error_msg: str, error_code: str)
    """
    role = user_info.get("role", "user")
    is_admin = (role == "admin")
    user_id = str(user_info.get("id") or "")
    
    # 1. 管理员拥有全量特权
    if is_admin:
        return True, "", ""

    # 2. 运营与系统技术运维后台：仅管理员独享
    # 2.0 商业推广与自营商品管理：非 GET 操作仅管理员独享
    if (path.startswith("/api/self_products") or path.startswith("/api/ads/slots") or path.startswith("/api/mall/config")) and method != "GET":
        if role != "admin":
            return False, "无权管理自营商品或广告位，该操作仅对系统管理员开放", "ADMIN_REQUIRED"

    admin_paths = (
        "/api/admin/",
        "/api/settings",
        "/api/alerts",
        "/api/capability",
        "/api/merchant/",
        "/api/auth/pc/",
        "/api/runtime/",
        "/api/live_push/",
        "/api/live_cast/",
        "/api/ai/schedule",
        "/api/mstoken/refresh",
    )
    if any(path.startswith(p) for p in admin_paths) and not (
        method == "GET" and path == "/api/alerts/status"
    ):
        return False, "无权访问系统管理与运营面板，该模块仅对系统管理员开放", "ADMIN_REQUIRED"

    # 平台独立配置仅限系统管理员读写
    if path.startswith("/api/platforms/") and path.endswith("/settings"):
        return False, "平台配置管理仅对系统管理员开放", "ADMIN_REQUIRED"

    # CRIT-04: 从服务端本地文件导入账号 Cookie 仅限系统管理员
    if path == "/api/accounts/import" or path.startswith("/api/accounts/import/"):
        return False, "从服务端文件导入账号仅对系统管理员开放", "ADMIN_REQUIRED"

    # 插件市场与生态：普通用户可自由浏览市场、安装/停用/删除/重装自己工作区内的插件；
    # 管理员独享最高治理权（全局策略封禁/放行、本地/GitHub 代码导入、脚手架开发、直接装包、事件流、AI 审阅、全局配置、重载、升级、健康探针与静态检查）
    if (
        path.startswith("/api/plugins/import")
        or path.startswith("/api/plugins/scaffold")
        or path == "/api/plugins/install"
        or path == "/api/plugins/events"
        or (path.startswith("/api/plugins/") and (
            path.endswith("/reload")
            or path.endswith("/upgrade")
            or path.endswith("/ai_review")
            or path.endswith("/config")
            or path.endswith("/health")
            or path.endswith("/check")
            or "/admin/" in path
        ))
    ):
        if role != "admin":
            return False, "插件全局治理、底层代码导入、重载升级与脚手架开发仅对系统管理员开放", "ADMIN_REQUIRED"

    # 内置 AI 反代插件 (Claude / Mistral / DeepSeek / Muse / Unified) 的特权运维端点仅限系统管理员
    if path.startswith((
        "/api/ai_proxies/claude/admin",
        "/api/ai_proxies/mistral/admin",
        "/api/ai_proxies/deepseek/admin",
        "/api/ai_proxies/muse/admin",
        "/api/ai_proxies/unified/admin",
    )):
        return False, "该内置 AI 反代高级管理功能仅对系统管理员开放", "ADMIN_REQUIRED"

    if not user_id and not is_admin:
        return False, "需要登录", "AUTH_REQUIRED"

    # 3. 基础放行路由 (所有登录用户均可访问)
    if path in (
        "/api/auth/me",
        "/api/auth/change_password",
        "/api/auth/logout",
        "/api/user/vip",
        "/api/user/profile",
        "/api/user/resolve",
        "/api/video/detail",
        "/api/download",
        "/api/features",
        "/api/collector/status",
        "/api/alerts/status",
        "/api/stats",
        "/api/overview",
    ) or path.startswith(("/api/audit/", "/api/verify/slider/", "/api/platforms", "/api/insights/", "/api/manifest/", "/api/attribution/", "/api/demo/")):
        return True, "", ""

    # GET /api/accounts 或带有 account_id 的基础账号读操作放行
    if path == "/api/accounts" and method == "GET":
        return True, "", ""
    if path.startswith("/api/accounts/") and any(x in path for x in ("login_check", "default", "material", "fingerprint")):
        return True, "", ""

    from .user_auth import check_user_feature

    # 4. 主页批量采集特权 (VIP1+)
    batch_paths = (
        "/api/video/batch_parse",
        "/api/user/posts",
        "/api/user/favorites",
        "/api/user/mixes",
        "/api/user/batch/tasks",
    )
    if any(path.startswith(p) for p in batch_paths):
        allowed, msg, _ = check_user_feature(user_id, "batch_scrape")
        if not allowed:
            return False, msg, "FEATURE_LOCKED_BATCH_SCRAPE"

    # 5. 数据导出 CSV/Excel 特权 (VIP1+)
    if path.startswith("/api/export/") or path in ("/api/library/export", "/api/library/import", "/api/library/clear", "/api/library/save"):
        allowed, msg, _ = check_user_feature(user_id, "export_csv")
        if not allowed:
            return False, msg, "FEATURE_LOCKED_EXPORT_CSV"

    # 6. 直播录像特权 (VIP2+)
    if path.startswith("/api/live/record") or path == "/api/live/library/start":
        allowed, msg, _ = check_user_feature(user_id, "live_record")
        if not allowed:
            return False, msg, "FEATURE_LOCKED_LIVE_RECORD"

    # 7. 直播监控与实时抓取特权 (VIP1+)
    if path.startswith(("/api/live/", "/api/live_rank/cast/", "/webcast/", "/api/rank/")):
        allowed, msg, _ = check_user_feature(user_id, "live_monitor")
        if not allowed:
            return False, msg, "FEATURE_LOCKED_LIVE_MONITOR"

    # 8. 智能私信机器人与自动互动特权 (VIP2+)
    if path.startswith("/api/im/"):
        allowed, msg, _ = check_user_feature(user_id, "im_bot")
        if not allowed:
            return False, msg, "FEATURE_LOCKED_IM_BOT"

    # SEC-07: 评论 AI 全局配置修改仅限管理员
    if path == "/api/comment_ai/config" and method in ("PATCH", "POST", "PUT"):
        return False, "无权修改评论AI全局配置，该操作仅对系统管理员开放", "ADMIN_REQUIRED"

    # SEC-12: 大模型底座与供应商配置修改、链路及健康诊断仅限管理员
    if path in ("/api/llm/chain", "/api/llm/health"):
        return False, "大模型链路与健康诊断仅对系统管理员开放", "ADMIN_REQUIRED"
    if path.startswith(("/api/llm/providers", "/api/llm/models")) and method in ("POST", "PUT", "PATCH", "DELETE"):
        return False, "无权配置大模型底座与供应商，该操作仅对系统管理员开放", "ADMIN_REQUIRED"

    # 9. AI 创作与文案大模型特权 (只要用户登录即可使用内置 AI 反代模型、全平台素材库与作品发布)
    if path.startswith(("/api/ai/", "/api/llm/", "/api/comment_ai/", "/api/leads/", "/api/outbound/", "/api/ai_proxies/", "/api/media_assets", "/api/auto_edit", "/api/platforms/douyin/publish", "/api/publish/")):
        # 只要经过 TokenAuthMiddleware 认证的合法用户 (包括 VIP0/VIP1/VIP2/VIP3 及 Admin)，直接放行
        return True, "", ""

    # P3-21 (2026-11-06): 黑名单式零信任的兜底放行分支。已知风险: 新增
    # 端点忘记入名单, 就会对全体登录用户开放。当前**不做默认拒绝** ——
    # 全端点权限档清单尚未建立, 贸然收紧会让大量业务端点 403 (破坏面
    # 不可控, 已降级执行)。先把每次兜底放行记入审计流水 (含 path 与用户),
    # 为后续「默认拒绝」改造积累端点清单; 未来改默认拒绝需全端点权限档
    # 清单 + CI 端点归属检查作回归防线。
    # In enforce mode, an endpoint missing from the explicit policy is denied.
    if zero_trust_mode() == "enforce":
        from .audit_log import record_audit
        record_audit(
            user_id=str(user_info.get("id") or "anonymous"),
            username=str(user_info.get("username") or "anonymous"),
            role=str(user_info.get("role") or "user"),
            action_group="AUTH", action_name="ZERO_TRUST_FALLBACK_BLOCK",
            target_res=path[:100], status="BLOCKED",
            details={"method": method, "path": path,
                     "note": "未列入零信任名单, enforce 模式拒绝"},
        )
        return False, "该 API 尚未完成零信任权限分类", "ZERO_TRUST_UNCLASSIFIED"

    from .audit_log import record_audit
    record_audit(
        user_id=str(user_info.get("id") or "anonymous"),
        username=str(user_info.get("username") or "anonymous"),
        role=str(user_info.get("role") or "user"),
        action_group="AUTH",
        action_name="ZERO_TRUST_FALLBACK_ALLOW",
        target_res=path[:100],
        status="ALLOWED",
        details={"method": method, "path": path,
                 "note": "未列入零信任名单, 黑名单兜底放行"},
    )
    return True, "", ""


_NON_ACCOUNT_ID_SEGMENTS = frozenset({
    "matrix", "fingerprints", "import", "new",
})


def _extract_referenced_account_ids(scope: dict, path: str) -> list[str]:
    """从 HTTP 路径 /api/accounts/{account_id}... 与 query ?account_id= 提取被引用的托管账号 ID。"""
    refs: list[str] = []
    if path.startswith("/api/accounts/"):
        rest = path[len("/api/accounts/"):]
        seg = rest.split("/", 1)[0].strip()
        if seg and seg not in _NON_ACCOUNT_ID_SEGMENTS:
            refs.append(seg)
    raw_qs = scope.get("query_string") or b""
    if raw_qs:
        try:
            from urllib.parse import parse_qsl
            for k, v in parse_qsl(raw_qs.decode("latin-1", "replace"), keep_blank_values=False):
                if k == "account_id":
                    val = str(v or "").strip()
                    if val and val != "new" and val not in refs:
                        refs.append(val)
        except Exception:
            pass
    return refs

def _record_account_scope_audit(user_info: dict, path: str, action: str, error: str) -> None:
    """Record account-scope failures without allowing audit failure to alter denial."""
    try:
        from .audit_log import record_audit
        record_audit(
            user_id=str(user_info.get("id") or "anonymous"),
            username=str(user_info.get("username") or "anonymous"),
            role=str(user_info.get("role") or "user"),
            action_group="AUTH", action_name=action, target_res=path[:100],
            status="BLOCKED", details={"path": path, "error": error[:300]},
        )
    except Exception as audit_exc:
        logger.warning("[auth] account scope audit failed: %s", audit_exc)


def _verify_account_scope_in_request(user_info: dict, scope: dict, path: str) -> tuple[bool, str, str]:
    """集中式零信任托管账号归属拦截：非管理员禁止在任何路由路径或 query 中越权引用其他租户的 account_id。"""
    if user_info.get("role") == "admin":
        return True, "", ""
    refs = _extract_referenced_account_ids(scope, path)
    if not refs:
        return True, "", ""
    user_id = str(user_info.get("id") or "").strip()
    if not user_id:
        return False, "未登录，无权访问托管账号", "AUTH_REQUIRED"
    try:
        from .accounts import store as _acct_store
        st = _acct_store()
    except Exception as exc:
        # 账号归属无法确认时必须拒绝，避免数据库/存储故障退化为越权放行。
        logger.error("[auth] account scope lookup unavailable; denying request: %s", exc)
        _record_account_scope_audit(user_info, path, "ACCOUNT_SCOPE_LOOKUP_ERROR", str(exc))
        return False, "暂时无法确认账号归属，请稍后重试", "ACCOUNT_SCOPE_UNAVAILABLE"
    for aid in refs:
        try:
            acct = st.get(aid)
        except KeyError:
            # 不存在的 account_id 交由下游路由返回 404/409，避免泄露存在性
            continue
        except Exception as exc:
            logger.error("[auth] account scope lookup failed for %s; denying request: %s", aid, exc)
            _record_account_scope_audit(user_info, path, "ACCOUNT_SCOPE_LOOKUP_ERROR", str(exc))
            return False, "暂时无法确认账号归属，请稍后重试", "ACCOUNT_SCOPE_UNAVAILABLE"
        acct_owner = (getattr(acct, "owner_id", "admin") or "admin").strip()
        if acct_owner != user_id:
            return False, "无权操作其他租户的账号", "ACCOUNT_FORBIDDEN"
    return True, "", ""


_PAT_FORBIDDEN_PREFIXES: tuple[str, ...] = (
    "/api/admin",
    "/api/settings",
    "/api/alerts",
    "/api/capability",
    "/api/merchant/",
    "/api/auth/pats",
    "/api/auth/pc/",
    "/api/auth/qr/",
    "/api/auth/protocol/",
    "/api/auth/official/",
    "/api/auth/change_password",
    "/api/auth/logout",
    "/api/runtime/",
    "/api/live_push/",
    "/api/live_cast/",
    "/api/ai/schedule",
    "/api/mstoken/refresh",
    "/api/accounts/import",
    "/api/plugins/import",
    "/api/plugins/scaffold",
    "/api/plugins/install",
    "/api/plugins/events",
)


def _required_pat_scope(method: str, path: str) -> Optional[str]:
    """将 HTTP method + path 映射到所需的最小 PAT scope；返回 None 表示禁止 PAT 访问。"""
    m = str(method or "GET").upper()
    p = str(path or "/")
    if p in _DOCS_PATHS:
        return None
    if any(p == pre or p.startswith(pre) for pre in _PAT_FORBIDDEN_PREFIXES):
        if not (m in ("GET", "HEAD") and p == "/api/alerts/status"):
            return None
    if (
        (p.startswith("/api/platforms/") and p.endswith("/settings"))
        or p.endswith("/reveal")
        or (p.startswith("/api/ai_proxies/") and "/admin" in p)
        or (p.startswith("/api/plugins/") and (
            "/admin/" in p or p.endswith(("/reload", "/upgrade", "/ai_review", "/config", "/health", "/check"))
        ))
        or p in ("/api/llm/chain", "/api/llm/health")
    ):
        return None
    if m in ("GET", "HEAD"):
        return "read:insights"
    if p.startswith(("/api/self_products", "/api/ads/slots", "/api/mall/config", "/api/llm/providers", "/api/llm/models", "/api/llm/keys")):
        return None
    if p == "/api/comment_ai/config":
        return None
    if (
        p in ("/api/publish/jobs/reconcile", "/api/demo/seed-sandbox", "/api/platforms/doctor", "/api/attribution/sample/run")
        or p.startswith("/api/doctor/")
        or (p.startswith("/api/publish/jobs/") and p.endswith("/verify"))
    ):
        return "doctor:run"
    if (p.startswith("/api/accounts/") and p.endswith("/login_check")) or (p.startswith("/api/platforms/") and p.endswith("/check_account")):
        return "doctor:run"
    if p == "/api/manifest/compile" or p.startswith(("/api/insights/archive-notes/", "/api/publish/flow/", "/api/publish/plan", "/api/publish/preflight")):
        return "publish:plan"
    if p.startswith("/api/publish/") or (p.startswith("/api/platforms/") and "/publish" in p):
        return "publish:submit"
    if p.startswith(("/api/media_assets", "/api/auto_edit", "/api/platforms/xiaohongshu/media")):
        return "media:write"
    if p.startswith(("/api/ai/", "/api/llm/", "/api/ai_proxies/", "/api/creator/ai/", "/api/platforms/xiaohongshu/studio/", "/api/comment_ai/")):
        return "ai:gen"
    return None


def _verify_pat_scope(user_info: dict, method: str, path: str) -> tuple[bool, str, str]:
    """核验 Scoped PAT 是否具备当前路由所需的最小权限域（严格 fail-closed）。"""
    req_scope = _required_pat_scope(method, path)
    if req_scope is None:
        return False, "该接口不支持使用 PAT 访问或仅限管理员会话操作", "PAT_ENDPOINT_FORBIDDEN"
    scopes = user_info.get("pat_scopes") or []
    if not isinstance(scopes, (list, tuple, set)) or req_scope not in scopes:
        return False, f"PAT 缺少访问该接口所需的权限域: {req_scope}", "PAT_SCOPE_DENIED"
    return True, "", ""


class TokenAuthMiddleware:
    """纯 ASGI Token 鉴权中间件。

    挂载方式: ``app.add_middleware(TokenAuthMiddleware)`` 必须写在
    ``app.add_middleware(CORSMiddleware, ...)`` **之前** (先注册者在内层),
    使本中间件位于 CORS 内层 —— 401 响应才能带上 CORS 头, OPTIONS 预检
    由外层 CORS 直接短路。覆盖所有 HTTP 路由 (含 SSE); websocket scope
    **显式拒绝** (P3-20, 2026-11-06): 全库当前零 WS 端点, 与其静默直通
    (未来新增 WS 端点时握手会绕过 TokenAuth) 不如按策略关闭 —— uvicorn
    对未 accept 的 ``websocket.close`` 以 403 结束握手, 未来真要提供 WS
    时必须在白名单显式设计握手鉴权后再放开。
    """

    def __init__(self, app: Any) -> None:
        # P1-3 兜底: 任何构建中间件栈的方式 (uvicorn --factory / TestClient)
        # 都会实例化本中间件, 在此复检 AUTH=0 + 非回环绑定, 拒绝启动。
        ensure_auth_off_bind_safety()
        self.app = app

    async def __call__(self, scope: dict, receive: Any, send: Any) -> None:
        if scope.get("type") == "websocket":
            # P3-20: 显式拒绝 WS 握手 (code 1008 = Policy Violation),
            # 不再静默直通 —— 原实现「无 WS 端点所以放行」的假设会在
            # 未来新增端点时变成鉴权旁路。
            await send({"type": "websocket.close", "code": 1008})
            return
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        http_tok = in_http_request_var.set(True)
        try:
            await self._handle_http(scope, receive, send)
        finally:
            in_http_request_var.reset(http_tok)

    async def _handle_http(self, scope: dict, receive: Any, send: Any) -> None:
        method = str(scope.get("method") or "GET").upper()
        path = str(scope.get("path") or "/")
        # 1) CORS 预检放行 (正常情况下已被外层 CORS 短路, 此处兜底)
        if method == "OPTIONS":
            await self.app(scope, receive, send)
            return
        # 2) 白名单: 健康检查 + 静态资源 + 商城广告位公开浏览
        if _is_public_path(path, method):
            token_str = _extract_token(scope)
            if token_str:
                from .user_auth import verify_pat, verify_user_token
                user_info = None
                if token_str.startswith("pat."):
                    pat_u = verify_pat(token_str)
                    if pat_u and _verify_pat_scope(pat_u, method, path)[0]:
                        user_info = {
                            **pat_u,
                            "auth_via": "pat",
                            "pat_scopes": list(pat_u.get("pat_scopes") or []),
                        }
                else:
                    user_info = verify_user_token(token_str)
                if not user_info:
                    cur = get_token()
                    # P2-1 (2026-11-06): 与主路径统一为常量时间比较 ——
                    # 白名单分支历史上残留 `==`, /api/health?token= 等公开
                    # 路径可做时序侧信道探测管理员密钥。
                    if (cur and hmac.compare_digest(
                            cur.encode("utf-8"), token_str.encode("utf-8"))):
                        user_info = {"id": "admin", "username": "admin",
                                     "role": "admin", "status": "active"}
                if user_info:
                    acc_ok, acc_err, acc_code = _verify_account_scope_in_request(user_info, scope, path)
                    if not acc_ok:
                        await _send_forbidden(send, acc_err, acc_code)
                        return
                    scope.setdefault("state", {})["user"] = user_info
                    cv_tok = current_user_var.set(user_info)
                    try:
                        await self.app(scope, receive, send)
                    finally:
                        current_user_var.reset(cv_tok)
                    return
            # 匿名请求保持 current_user_var=None (符合 test_public_path_wrong_token_stays_anonymous 契约)，
            # 同时外层已置 in_http_request_var=True，下游 client_for 据此拒绝回退管理员账号。
            await self.app(scope, receive, send)
            return
        # 3) 降级模式: 显式关闭鉴权 —— 保持**匿名语义** (P1-3)。
        #    旧实现把 admin 身份注入每个请求: admin_paths 拦截、VIP 闸门、
        #    租户身份全部以 admin 通过, 本机任意进程/恶意网页 (no-cors
        #    CSRF 打 127.0.0.1) 即可调用全部 API。现在不写 scope["state"]
        #    也不写 ContextVar, 端点内的身份判定看到的是匿名 —— admin 级
        #    API (get_current_user 的 is_admin / _require_admin) 自然 403。
        #    ⚠ 这是行为变更: AUTH=0 模式下原先能用的 admin 级 API 将 403,
        #    属于本项修复的目标 (审计 2026-11-06 P1-3)。
        if not auth_enabled():
            _warn_auth_off_once()
            await self.app(scope, receive, send)
            return
        # 4) 校验 token 并附着用户上下文到 scope["state"]["user"]
        token_str = _extract_token(scope)
        user_info = None
        if token_str:
            cur = get_token()
            if cur and hmac.compare_digest(cur.encode("utf-8"), token_str.encode("utf-8")):
                user_info = {"id": "admin", "username": "admin", "role": "admin", "status": "active"}
            elif token_str.startswith("saas."):
                from .user_auth import verify_user_token
                user_info = verify_user_token(token_str)
            elif token_str.startswith("pat."):
                from .user_auth import verify_pat
                pat_u = verify_pat(token_str)
                if not pat_u:
                    await _send_unauthorized(send)
                    return
                pat_ok, pat_err, pat_code = _verify_pat_scope(pat_u, method, path)
                if not pat_ok:
                    try:
                        from .audit_log import record_audit
                        record_audit(
                            user_id=str(pat_u.get("id") or "anonymous"),
                            username=str(pat_u.get("username") or "anonymous"),
                            role=str(pat_u.get("role") or "user"),
                            action_group="AUTH",
                            action_name=f"GUARD_BLOCKED_{pat_code}",
                            target_res=path[:100],
                            status="BLOCKED",
                            details={"reason": pat_err, "method": method, "path": path, "code": pat_code, "auth_via": "pat"},
                            client_ip=scope.get("client", ["127.0.0.1"])[0] if scope.get("client") else "127.0.0.1",
                        )
                    except Exception:
                        pass
                    await _send_forbidden(send, pat_err, pat_code)
                    return
                user_info = {
                    **pat_u,
                    "auth_via": "pat",
                    "pat_scopes": list(pat_u.get("pat_scopes") or []),
                }
        if not user_info:
            user_info = _try_verify_signed_media_request(scope, method, path)
        if user_info:
            # 零信任分级权限端点拦截 (Zero-Trust Endpoint Guard)
            gate_ok, gate_err, gate_code = _verify_zero_trust_access(user_info, method, path)
            if gate_ok:
                # 零信任托管账号归属拦截：统一阻断非管理员在任何路由越权传入他人 account_id
                gate_ok, gate_err, gate_code = _verify_account_scope_in_request(user_info, scope, path)
            if not gate_ok:
                from .audit_log import record_audit
                record_audit(
                    user_id=user_info.get("id", "anonymous"),
                    username=user_info.get("username", "anonymous"),
                    role=user_info.get("role", "user"),
                    action_group="AUTH",
                    action_name=f"GUARD_BLOCKED_{gate_code}",
                    target_res=path[:100],
                    status="BLOCKED",
                    details={"reason": gate_err, "method": method, "path": path, "code": gate_code},
                    client_ip=scope.get("client", ["127.0.0.1"])[0] if scope.get("client") else "127.0.0.1",
                )
                await _send_forbidden(send, gate_err, gate_code)
                return

            scope.setdefault("state", {})["user"] = user_info
            cv_tok = current_user_var.set(user_info)
            from .audit_log import audit_recorded_var
            audit_tok = audit_recorded_var.set(False)
            start_t = time.time()
            resp_status = 200

            async def audit_send(message: dict) -> None:
                nonlocal resp_status
                if message.get("type") == "http.response.start":
                    resp_status = int(message.get("status", 200))
                await send(message)

            try:
                await self.app(scope, receive, audit_send)
            finally:
                duration_ms = int((time.time() - start_t) * 1000)
                try:
                    if not audit_recorded_var.get() and not scope.get("state", {}).get("audit_recorded"):
                        _dispatch_auto_audit(scope, user_info, method, path, resp_status, duration_ms)
                except Exception as _e:
                    logger.debug("[audit] auto audit hook error: %s", _e)
                audit_recorded_var.reset(audit_tok)
                current_user_var.reset(cv_tok)
            return
        await _send_unauthorized(send)


def _dispatch_auto_audit(
    scope: dict,
    user_info: dict,
    method: str,
    path: str,
    status_code: int,
    duration_ms: int,
) -> None:
    """自动将 4 大工作台与管理中心的业务操作全景记入审计流水。"""
    if not path.startswith("/api/"):
        return

    # 过滤高频内部健康检查与轮询读接口 (避免审计库泛滥)
    if path in {
        "/api/health",
        "/api/auth/me",
        "/api/user/vip",
        "/api/audit/stats",
        "/api/audit/logs",
        "/api/system/overview",
        "/api/im/ws/status",
        "/api/live/record/status",
        "/api/live/record/files",
        "/api/stats",
    }:
        return

    if path == "/api/platforms/xiaohongshu/protocol/poll":
        return
    if method == "GET" and path.startswith("/api/platforms/xiaohongshu/media/"):
        return
    if method in ("GET", "HEAD") and path.startswith("/api/media_assets/") and path.endswith(("/file", "/poster")):
        return
    if method in ("GET", "HEAD") and path.startswith("/api/auto_edit/projects/") and path.endswith("/preview"):
        return

    # 过滤常规只读轮询 GET 接口 (写操作 POST/PATCH/DELETE 100% 留存)
    if method == "GET" and path in {
        "/api/accounts",
        "/api/settings",
        "/api/plugins",
        "/api/alerts",
        "/api/alerts/events",
        "/api/alerts/stats",
        "/api/admin/users",
        "/api/admin/accounts",
        "/api/im/accounts",
        "/api/im/conversations",
        "/api/im/messages",
        "/api/im/auto_reply",
        "/api/im/auto_reply/pending",
        "/api/comment_ai/status",
        "/api/comment_ai/pending",
        "/api/ai/reports",
        "/api/ai/stats",
        "/api/ai/chat/history",
        "/api/ai/chat/sessions",
        "/api/ai/persona",
        "/api/capability/status",
        "/api/live/rank",
        "/api/live/rooms",
    }:
        return

    action_group = "SYSTEM"
    action_name = f"{method}_{path.strip('/').replace('/', '_').upper()}"
    cost_quota = 0

    # 1. 🎨 创作者工作台业务操作
    if "/video/detail" in path or "/aweme/parse" in path or "/parse/media" in path:
        action_group = "PARSE"
        action_name = "MEDIA_PARSE"
        cost_quota = 1
    elif path.startswith("/api/platforms/") and path.endswith("/parse"):
        action_group = "PARSE"
        action_name = "PLATFORM_CONTENT_PARSE"
        cost_quota = 1
    elif path.startswith("/api/platforms/") and path.endswith("/check_account"):
        action_group = "ACCOUNT"
        action_name = "PLATFORM_ACCOUNT_CHECK"
    elif path == "/api/platforms/xiaohongshu/publish" and method == "POST":
        action_group = "PUBLISH"
        action_name = "XHS_PROTOCOL_PUBLISH"
        cost_quota = 1
    elif path.startswith("/api/platforms/xiaohongshu/studio/") and method == "POST":
        action_group = "AI"
        action_name = "XHS_STUDIO_GENERATE"
        cost_quota = 1 if path.endswith(("/generate", "/ideas")) else 0
    elif path.startswith("/api/platforms/xiaohongshu/protocol/"):
        action_group = "ACCOUNT"
        action_name = "XHS_PROTOCOL_AUTH"
    elif "/user/batch/tasks" in path:
        action_group = "COLLECT"
        action_name = "BATCH_SCRAPE_TASK"
    elif "/user/posts" in path:
        action_group = "COLLECT"
        action_name = "USER_POSTS_COLLECT"
    elif "/library/export" in path or "/export/" in path:
        action_group = "EXPORT"
        action_name = "DATA_EXPORT"
    elif "/live/chat" in path or "/live/room_info" in path:
        action_group = "LIVE"
        action_name = "LIVE_MONITOR"
    elif "/live/record" in path or "/live/library/start" in path:
        action_group = "RECORD"
        action_name = "LIVE_RECORD"
    elif path.startswith("/api/im/"):
        action_group = "IM"
        action_name = "IM_OPERATION"
    elif path.startswith("/api/ai/"):
        action_group = "AI"
        action_name = "AI_QUERY"
    elif path.startswith("/api/accounts"):
        action_group = "ACCOUNT"
        action_name = "ACCOUNT_MANAGE"

    # 2. 👤 个人管理面板操作
    elif "/change_password" in path:
        action_group = "AUTH"
        action_name = "USER_PWD_CHANGE"
    elif path.startswith("/api/user/"):
        action_group = "USER_CENTER"
        action_name = "USER_CONFIG"

    # 3. 👥 管理员面板 (SaaS 运营)
    elif path.startswith("/api/admin/users"):
        action_group = "ADMIN"
        action_name = "ADMIN_USER_MANAGE"
    elif path.startswith("/api/admin/accounts"):
        action_group = "ADMIN"
        action_name = "ADMIN_ACCOUNT_MANAGE"
    elif path.startswith("/api/admin/audit") or path.startswith("/api/audit/export"):
        action_group = "AUDIT"
        action_name = "ADMIN_AUDIT"

    # 4. ⚙️ 系统管理面板 (技术运维)
    elif path.startswith("/api/settings"):
        action_group = "SETTINGS"
        action_name = "SYSTEM_SETTINGS"
    elif path.startswith("/api/plugins"):
        action_group = "PLUGIN"
        action_name = "PLUGIN_MANAGE"
    elif path.startswith("/api/alerts"):
        action_group = "ALERT"
        action_name = "ALERT_MANAGE"
    elif path.startswith("/api/capability"):
        action_group = "CAPABILITY"
        action_name = "CAPABILITY_CHECK"

    if status_code == 403:
        status_str = "BLOCKED"
    elif status_code >= 400:
        status_str = "FAILED"
    else:
        status_str = "SUCCESS"

    client_ip = "127.0.0.1"
    user_agent = ""
    for k, v in scope.get("headers", []):
        try:
            k_str = k.decode("latin1").lower()
            if k_str == "x-forwarded-for":
                client_ip = v.decode("latin1").split(",")[0].strip()
            elif k_str == "x-real-ip" and client_ip == "127.0.0.1":
                client_ip = v.decode("latin1").strip()
            elif k_str == "user-agent":
                user_agent = v.decode("latin1")[:250]
        except Exception:
            pass

    if client_ip == "127.0.0.1" and scope.get("client"):
        try:
            client_ip = str(scope["client"][0])
        except Exception:
            pass

    from .audit_log import record_audit
    record_audit(
        user_id=user_info.get("id", "anonymous"),
        username=user_info.get("username", "anonymous"),
        role=user_info.get("role", "user"),
        action_group=action_group,
        action_name=action_name,
        target_res=path[:100],
        status=status_str,
        cost_quota=cost_quota,
        duration_ms=duration_ms,
        details={"method": method, "path": path, "status_code": status_code},
        client_ip=client_ip,
        user_agent=user_agent,
    )


def startup_banner() -> None:
    """启动横幅: 打印鉴权状态与 token 文件位置 (不打印 token 值)。

    在 run.py 启动时调用一次, 顺带触发 token 文件的首次生成, 让用户在
    服务启动日志里就能看到 token 存放位置。
    """
    # P1-3: AUTH=0 + 非回环绑定时在此拒绝启动 (run.py 的必经调用点;
    # 经 TokenAuthMiddleware.__init__ 还有第二道兜底)。
    ensure_auth_off_bind_safety()
    if not auth_enabled():
        _warn_auth_off_once()
        return
    get_token()   # 触发生成/读取 (失败也只记日志, 不抛出)
    logger.warning(
        "[auth] 控制台 API 鉴权已开启。请求需携带 Authorization: Bearer <token> "
        "或 X-Console-Token: <token>。Token 文件: %s (环境变量 DY_CONSOLE_TOKEN 优先)。"
        "关闭鉴权 (仅限本地调试): DY_CONSOLE_AUTH=0", TOKEN_FILE)