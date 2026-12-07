# -*- coding: utf-8 -*-
"""2046 二次验证「官方通道」桥接。

分工：
  * ``console.second_verify``：本机页面 + 宿主代理 + 完成回调（不做业务编排）；
  * 本模块：资产 → boot → 代理 → 等待完成 → 重放原登录 → 入库，串成一条链路。

红线：
  * 代理只放行 ``ALLOWED_HOSTS`` 四域，其余直接拒绝并留审计；
  * 上游 ``set-cookie`` / ``bd-ticket-guard-*`` 不回传页面；
  * 本模块不含任何短信发送或验证码校验调用（短信通道完全交回 im_desktop）；
  * 审计只记 method/url/host/头名/body≤500，且验证码、cookie 一律脱敏。
"""
from __future__ import annotations

import json
import re
import secrets
import threading
import time
from typing import Any, Callable, Dict, Optional
from urllib.parse import parse_qsl, urlparse

from . import abogus_desktop as ab
from . import im_desktop as idd
from . import second_verify as sv
from .logcfg import redact_obj, redact_text

ALLOWED_HOSTS = sv.ALLOWED_HOSTS
is_allowed_host = sv.is_allowed_host
_BLOCKED_REQ_HEADERS = sv._BLOCKED_REQ_HEADERS

_REGISTRY: Dict[int, "OfficialVerify"] = {}
_BY_TOKEN: Dict[str, "OfficialVerify"] = {}
_REGISTRY_LOCK = threading.Lock()

# P3-22 (2026-11-06): 会话 token 明文出现在页面 URL query 里 (会进
# uvicorn 访问日志), 必须限制可滥用窗口 —— 会话 10 分钟过期; 终态被
# 消费一次后 token 立即失效。OfficialVerify 自身的 600s 等待超时 +
# 结束时从 _BY_TOKEN 摘除是第一道闸, 这里是线程卡死不摘除时的兜底。
_VERIFY_TTL_S = 600.0
_MAX_VERIFY_SESSIONS = 500

# CRIT-02: SliderVerifySession 代理收口 —— 仅放行验证/风控/护照接口，
# 严禁借验证代理通道代发抖音业务 API (/aweme/, /im/, /webcast/ 等)。
_SLIDER_ALLOWED_METHODS = ("GET", "POST")
_SLIDER_VERIFY_HOSTS = frozenset({
    "verify.snssdk.com",
    "verify-rc.snssdk.com",
    "vcs.snssdk.com",
    "verify.zijieapi.com",
    "vcs.zijieapi.com",
    "rc-verification.zijieapi.com",
    "verification.zijieapi.com",
    "rmc.bytedance.com",
})
_SLIDER_PASSPORT_HOSTS = frozenset({
    "passport.douyin.com",
    "imdesktop.douyin.com",
    "sso.douyin.com",
    "www.douyin.com",
})
_SLIDER_ALLOWED_PATH_PREFIXES = (
    "/captcha/",
    "/verify/",
    "/passport/",
    "/vc/",
    "/get_captcha",
    "/web/",
    "/service/settings/",
)
_SLIDER_STRICT_VERIFY_PREFIXES = (
    "/captcha/",
    "/verify/",
    "/vc/",
    "/get_captcha",
)
_SLIDER_BLOCKED_PATH_PREFIXES = (
    "/aweme/",
    "/im/",
    "/webcast/",
)


def _prune_registry_locked(now: Optional[float] = None) -> None:
    """在持有 _REGISTRY_LOCK 时清理过期/已消费会话并按上限淘汰最旧会话。"""
    ts = time.time() if now is None else now
    expired_tokens = []
    for tok, ov in list(_BY_TOKEN.items()):
        created = getattr(ov, "created_at", None)
        if getattr(ov, "_consumed", False) or (
            created is not None and (ts - created) > _VERIFY_TTL_S
        ):
            expired_tokens.append((tok, ov))
    for tok, ov in expired_tokens:
        _BY_TOKEN.pop(tok, None)
        _REGISTRY.pop(id(ov), None)
    for oid, ov in list(_REGISTRY.items()):
        created = getattr(ov, "created_at", None)
        if getattr(ov, "_consumed", False) or (
            created is not None and (ts - created) > _VERIFY_TTL_S
        ):
            _REGISTRY.pop(oid, None)
            tok = getattr(ov, "session_token", None)
            if tok:
                _BY_TOKEN.pop(tok, None)
    while len(_BY_TOKEN) >= _MAX_VERIFY_SESSIONS:
        oldest_tok = min(
            _BY_TOKEN.keys(),
            key=lambda k: getattr(_BY_TOKEN[k], "created_at", 0.0) or 0.0,
        )
        old_ov = _BY_TOKEN.pop(oldest_tok, None)
        if old_ov is not None:
            _REGISTRY.pop(id(old_ov), None)
    while len(_REGISTRY) >= _MAX_VERIFY_SESSIONS:
        oldest_id = min(
            _REGISTRY.keys(),
            key=lambda k: getattr(_REGISTRY[k], "created_at", 0.0) or 0.0,
        )
        old_ov = _REGISTRY.pop(oldest_id, None)
        if old_ov is not None:
            tok = getattr(old_ov, "session_token", None)
            if tok:
                _BY_TOKEN.pop(tok, None)


def _slider_target_allowed(hostname: Optional[str], path: str) -> bool:
    """校验 SliderVerifySession 代理目标是否属于允许的验证/护照路径。"""
    host = (hostname or "").lower().split(":")[0]
    if not host or not is_allowed_host(host):
        return False
    norm_path = (path or "/").lower()
    if ".." in norm_path or "\x00" in norm_path or "\\" in norm_path:
        return False
    if any(norm_path.startswith(b) for b in _SLIDER_BLOCKED_PATH_PREFIXES):
        return False
    if host in _SLIDER_VERIFY_HOSTS:
        return True
    if host in _SLIDER_PASSPORT_HOSTS:
        return any(norm_path.startswith(p) for p in _SLIDER_ALLOWED_PATH_PREFIXES)
    return any(norm_path.startswith(p) for p in _SLIDER_STRICT_VERIFY_PREFIXES)


def get_by_token(token: str) -> Optional["OfficialVerify"]:
    with _REGISTRY_LOCK:
        ov = _BY_TOKEN.get(token)
        if ov is None:
            return None
        created = getattr(ov, "created_at", None)
        if created is not None and (time.time() - created) > _VERIFY_TTL_S:
            _BY_TOKEN.pop(token, None)
            return None
        if getattr(ov, "_consumed", False):
            _BY_TOKEN.pop(token, None)
            return None
        return ov

_CODE_RE = re.compile(r"(code[\"']?\s*[:=]\s*[\"']?)[^\"'&\s,}]+", re.I)


def _audit(kind: str, payload: Dict[str, Any]) -> None:
    try:
        # 先对结构脱敏再序列化，避免 json.dumps 转义后正则失配
        safe = redact_obj(payload)
        text = json.dumps(safe, ensure_ascii=False, default=str)[:500]
        # 兜底：验证码 (code=) + cookie / sessionid / ticket / authorization
        text = redact_text(_CODE_RE.sub(r"\1***", text))
        sv._append_log("[%s] %s" % (kind, text))
    except Exception:                                    # noqa: BLE001
        pass


def _safe_headers(headers: Any) -> Dict[str, str]:
    return {k: v for k, v in (headers or {}).items()
            if k.lower() != "set-cookie"
            and not k.lower().startswith("bd-ticket-guard-")}


def make_proxy(pp: Any) -> Callable[[Dict[str, Any]], Dict[str, Any]]:
    """页面请求 → 官方域名：带 Cookie/portrait，passport 请求补 a_bogus。"""
    import httpx

    def _proxy(payload: Dict[str, Any]) -> Dict[str, Any]:
        url = str(payload.get("url") or "")
        method = str(payload.get("method") or "GET").upper()
        target = urlparse(url)
        if target.scheme != "https" or not is_allowed_host(target.hostname):
            _audit("auth.verify_proxy.reject",
                   {"method": method, "url": url[:200],
                    "host": target.hostname or ""})
            raise RuntimeError("拒绝代理未知主机: %s://%s"
                               % (target.scheme, target.hostname))
        headers = {k: v for k, v in (payload.get("headers") or {}).items()
                   if k.lower() not in _BLOCKED_REQ_HEADERS}
        body = payload.get("body")
        body_wire = None if body is None else str(body)

        final_url = url
        if (target.hostname in ("imdesktop.douyin.com", "passport.douyin.com")
                and target.path.startswith("/passport/")):
            q = dict(parse_qsl(target.query, keep_blank_values=True))
            q.setdefault("passport_jssdk_version", "5.1.2")
            q.setdefault("passport_jssdk_type", "lite")
            q.setdefault("is_from_ttaccountsdk", "1")
            q.setdefault("account_app_language", "zh-CN")
            q.setdefault("new_authn_sdk_version", "1.0.0.428-web")
            q.setdefault("is_new_login", "1")
            q.setdefault("is_from_iesaccountsaas", "1")
            q.setdefault("device_id", pp.device_id)
            q.setdefault("iid", pp.install_id or "0")
            q.setdefault("version_code", idd.IM_VERSION)
            q.setdefault("device_platform", "PC")
            q.setdefault("aid", str(idd.APP_ID))
            q.setdefault("ts", idd._utc_noon_ts())
            if pp.jar.get("msToken") and not q.get("msToken"):
                q["msToken"] = str(pp.jar["msToken"])
            q.pop("a_bogus", None)
            q["a_bogus"] = ab.generate_jumpbyte_abogus(
                user_agent=pp.user_agent(), query=ab.wire(q),
                body=body_wire or "")
            final_url = ("https://%s%s?%s" % (target.hostname, target.path,
                                              ab.wire(q)))
            if q.get("biz_trace_id"):
                headers.setdefault("x-tt-passport-trace-id", q["biz_trace_id"])
            headers["x-tt-passport-aid-sign"] = idd.build_aid_sign(
                str(idd.APP_ID), target.path, q["ts"])

        headers["User-Agent"] = pp.user_agent()
        headers.setdefault("Referer", "https://imdesktop.douyin.com")
        if pp.jar and target.hostname.endswith(".douyin.com"):
            headers["Cookie"] = pp._cookie_header()
            csrf = (pp.jar.get("passport_csrf_token")
                    or pp.jar.get("passport_csrf_token_default") or "")
            if csrf:
                headers["x-tt-passport-csrf-token"] = csrf
        headers["x-tt-passport-verify-portrait"] = pp.verify_portrait or ""

        _audit("auth.verify_proxy",
               {"method": method, "url": final_url[:200],
                "host": target.hostname,
                "headers": sorted(k.lower() for k in headers),
                "body": (body_wire or "")[:500]})

        def _send(client: Any) -> Any:
            return client.request(
                method, final_url, headers=headers,
                content=body_wire.encode("utf-8")
                if body_wire is not None else None)

        with httpx.Client(timeout=10.0, follow_redirects=False) as client:
            try:
                resp = _send(client)
            except Exception:                            # noqa: BLE001
                resp = _send(client)
        pp._absorb_cookies(resp)
        for hk, ck in (("x-tt-passport-mfa-token", "passport_mfa_token"),
                       ("d_ticket", "d_ticket"), ("d-ticket", "d_ticket"),
                       ("x-ms-token", "msToken")):
            val = resp.headers.get(hk)
            if val:
                pp.jar[ck] = val
        text = resp.text
        try:
            data: Any = json.loads(text)
        except Exception:                                # noqa: BLE001
            data = None
        return {"data": data, "rawText": text, "status": resp.status_code,
                "statusText": "OK" if resp.status_code < 400 else "ERROR",
                "headers": _safe_headers(resp.headers)}

    return _proxy


def replay_sms_login(pp: Any, challenge: Dict[str, Any],
                     completed_data: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """短信登录 2046 验证通过后重试 sms_login。"""
    import asyncio
    mobile = str(challenge.get("_mobile") or "")
    code = str(challenge.get("_code") or "")
    if not (mobile and code):
        return {"ok": False, "error_code": 0, "error": "缺少手机号或验证码，无法重试登录"}

    comp = completed_data or {}
    ticket = (str(comp.get("ticket") or comp.get("verify_ticket") or "")
              or str(challenge.get("_verify_ticket") or "")
              or str(pp.jar.get("d_ticket") or ""))
    extra: Dict[str, Any] = {"passport_mfa_retry_tag": "1"}
    if ticket:
        extra["verify_ticket"] = ticket
    extra["std_verify_way"] = "mobile_sms_verify"
    bp = challenge.get("biz_params") or {}
    for k in ("std_verify_flow_id", "std_verify_scene",
              "std_verify_template", "std_verify_token", "std_verify_type"):
        if bp.get(k):
            extra[k] = str(bp[k])
    try:
        r = asyncio.run(pp.sms_login(mobile, code, extra=extra))
    except Exception as exc:                             # noqa: BLE001
        return {"ok": False, "error_code": 0, "error": "重试短信登录异常: %s" % str(exc)[:160]}
    d = r.get("data") or {}
    ec = int(d.get("error_code") or 0)
    ok = (r.get("message") == "success" and ec == 0)
    return {
        "ok": ok,
        "error_code": ec,
        "description": str(d.get("description") or r.get("message") or "")[:200],
        "user_data": d.get("user_data") or {},
    }


def replay_qr_login(pp: Any, challenge: Dict[str, Any],
                    device_id: str) -> Dict[str, Any]:
    """验证通过后，用原登录参数 + 验证票据 + 指纹重放 check_qrconnect。"""
    import httpx

    token = str(challenge.get("token") or "")
    if not token:
        return {"ok": False, "error_code": 0,
                "error": "挑战缺少扫码 token，请改用短信验证通道完成登录"}
    biz = challenge.get("biz_params") or {}
    extra: Dict[str, str] = {"fp": sv.build_fp(device_id)}
    for key in ("std_verify_flow_id", "std_verify_scene", "std_verify_template",
                "std_verify_type"):
        if biz.get(key):
            extra[key] = str(biz[key])
    if biz.get("passport_mfa_retry_tag") or challenge.get("verify_ways"):
        extra["passport_mfa_retry_tag"] = "1"
    if biz.get("std_verify_way"):
        extra["std_verify_way"] = str(biz["std_verify_way"])

    query = pp.base_query()
    signed = idd.build_sign_qs(query)
    query = {**query, "sign": signed["sign"], "qs": signed["qs"]}
    body = {"need_logo": "false", "need_short_url": "false",
            "is_frontier": "true", "token": token, "is_new_login": "1",
            "next": "https://www.douyin.com"}
    query_wire, body_wire = pp._finalize_request({**query, **extra}, body)
    url = idd.PASSPORT_HOST + "/passport/web/check_qrconnect/?" + query_wire
    headers = {"User-Agent": pp.user_agent(),
               "Accept": "application/json, text/plain, */*",
               "Content-Type": "application/x-www-form-urlencoded",
               "Referer": idd.PASSPORT_HOST,
               "x-tt-passport-aid-sign": idd.build_aid_sign(
                   str(idd.APP_ID), "/passport/web/check_qrconnect/",
                   query["ts"]),
               "x-tt-passport-verify-portrait": pp.verify_portrait or ""}
    csrf = pp.jar.get("passport_csrf_token") or ""
    if csrf:
        headers["x-tt-passport-csrf-token"] = csrf
    if pp.jar:
        headers["Cookie"] = pp._cookie_header()
    try:
        resp = httpx.post(url, content=body_wire.encode(), headers=headers,
                          timeout=30.0)
    except Exception as exc:                             # noqa: BLE001
        return {"ok": False, "error_code": 0,
                "error": "重放登录失败: %s" % str(exc)[:160]}
    pp._absorb_cookies(resp)
    try:
        payload = resp.json()
    except Exception:                                    # noqa: BLE001
        return {"ok": False, "error_code": 0,
                "error": "重放响应不是 JSON (HTTP %s)" % resp.status_code}
    data = payload.get("data") or {}
    ec = int(data.get("error_code") or 0)
    ok = (payload.get("message") == "success"
          and str(data.get("status")) == "confirmed")
    return {"ok": ok, "error_code": ec, "status": data.get("status"),
            "description": str(data.get("description")
                               or payload.get("message") or "")[:200],
            "user_data": data.get("user_data") or {}}


class OfficialVerify:
    """一次官方验证的生命周期：pending → verifying → success/failed/expired。"""

    def __init__(self, sess: Any, pp: Any, challenge: Dict[str, Any]) -> None:
        self.sess = sess
        self.pp = pp
        self.challenge = challenge or {}
        self.host: Optional[Any] = None
        self.status = "idle"
        self.error = ""
        self.result: Dict[str, Any] = {}
        self._thread: Optional[threading.Thread] = None
        # P2-2 (2026-11-06): 旧实现 `format(int(time()*1000) ^ id(self), "x")`
        # 完全可预测 (毫秒时间戳 ^ 对象地址), 攻击者可枚举劫持一次验证会话,
        # 再经代理端点以受害者 Cookie 代发请求。改用 CSPRNG, 旧格式令牌随
        # 会话一次性使用自然失效, 无需迁移。
        self.session_token = secrets.token_urlsafe(32)
        # P3-22: TTL 兜底与单次消费标记 (见 get_by_token 的注释)。
        self.created_at = time.time()
        self._consumed = False

    # ---- 生命周期 ----
    def start(self, asset_timeout: float = 20.0) -> Dict[str, Any]:
        assets = sv.ensure_assets(timeout=asset_timeout)
        boot = sv.build_boot(
            self.challenge, self.sess.device_id,
            self.sess.install_id or "0",
            getattr(self.pp, "verify_portrait", "") or "",
            fp=sv.build_fp(self.sess.device_id))
        host = sv.SecondVerifyHost(boot, make_proxy(self.pp), assets=assets,
                                   session_token=self.session_token)
        self.host = host
        self.status = "pending"
        port = host.start()
        with _REGISTRY_LOCK:
            _prune_registry_locked()
            _REGISTRY[id(self)] = self
            _BY_TOKEN[self.session_token] = self
        self._thread = threading.Thread(target=self._wait_and_replay,
                                        name="verify-official", daemon=True)
        self._thread.start()
        return {"url": host.url, "port": port, "token": self.session_token}

    def _wait_and_replay(self) -> None:
        host = self.host
        try:
            if not host.wait(timeout=600.0):
                self.status = "expired"
                self.error = "验证等待超时，请重新开始"
                return
            if host.error:
                self.status = "cancelled"
                self.error = str(host.error)
                return
            self.status = "verifying"
            if self.challenge.get("_mobile"):
                comp = getattr(host, "completed_data", {}) or getattr(host, "result", {}) or {}
                rr = replay_sms_login(self.pp, self.challenge, completed_data=comp)
            else:
                rr = replay_qr_login(self.pp, self.challenge, self.sess.device_id)
            self.result = rr
            if not rr.get("ok"):
                ec = int(rr.get("error_code") or 0)
                self.status = ("expired" if ec == 1066 else "failed")
                err_desc = rr.get("description") or rr.get("error") or "验证重放未通过"
                if ec == 4031:
                    err_desc = "风控拦截 (4031)：原设备未确认授权或机房IP受限，请使用手机短信验证重试"
                self.error = err_desc
                return
            self._import_session()
            self.status = "failed" if self.error else "success"
        except Exception as exc:                         # noqa: BLE001
            self.status = "failed"
            self.error = "%s: %s" % (type(exc).__name__, str(exc)[:200])
        finally:
            try:
                host.stop()
            except Exception:                            # noqa: BLE001
                pass
            with _REGISTRY_LOCK:
                _REGISTRY.pop(id(self), None)
                _BY_TOKEN.pop(self.session_token, None)

    def _import_session(self) -> None:
        import asyncio

        from . import api as apimod

        self.sess.jar = dict(self.pp.jar)
        try:
            info = asyncio.run(self.pp.account_info())
            self.sess.uid = str(info.get("user_id") or info.get("uid") or "")
            self.result["user"] = {k: info.get(k) for k in
                                   ("user_id", "screen_name", "sec_user_id")
                                   if info.get(k)}
        except Exception:                                # noqa: BLE001
            pass
        self.sess.save()
        mobile = str(self.challenge.get("_mobile") or "")
        try:
            imp = asyncio.run(apimod._import_desktop_session(self.sess, mobile))
        except Exception as exc:                         # noqa: BLE001
            self.error = "账号入库失败: %s" % str(exc)[:160]
            return
        if not imp.get("account_id"):
            self.error = str(imp.get("error") or "账号入库失败")
            return
        self.result["account_id"] = imp["account_id"]
        self.result["web_ready"] = bool(imp.get("web_ready"))
        self.result["has_sessionid"] = bool(self.sess.jar.get("sessionid"))
        if not self.result.get("web_ready"):
            self.result["warning"] = (
                "桌面身份只含 IM 会话；网页功能仍需扫码或交互式登录")

    # ---- 对外查询 ----
    def poll(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {"status": self.status, "error": self.error,
                               "url": self.host.url if self.host else ""}
        if self.status == "success":
            for key in ("account_id", "has_sessionid", "web_ready", "user",
                        "warning"):
                if self.result.get(key) is not None:
                    out[key] = self.result[key]
        elif self.status in ("failed", "expired"):
            out["error_code"] = int(self.result.get("error_code") or 0)
            out["description"] = str(self.result.get("description") or "")
        return out

    def cancel(self) -> None:
        if self.host is not None:
            try:
                self.host.cancel("用户取消了官方验证")
            except Exception:                            # noqa: BLE001
                pass
            try:
                self.host.stop()
            except Exception:                            # noqa: BLE001
                pass
        self.status = "cancelled"

    def stop(self) -> None:
        if self.host is not None:
            try:
                self.host.stop()
            except Exception:                            # noqa: BLE001
                pass


def stop_all_official_hosts() -> int:
    """进程退出时释放全部宿主端口（由 lifespan 收尾调用）。"""
    with _REGISTRY_LOCK:
        items = list(_REGISTRY.values())
        _REGISTRY.clear()
    for item in items:
        item.stop()
    return len(items)

class SliderVerifySession:
    """通用滑块 / 安全验证会话。

    用于：
      1. 爆款发现搜索 verify_check 时一键拉起滑块验证
      2. 视频/用户解析风控时手动验证
      3. 账号页主动刷新 verifyFp / 设备指纹
    """

    def __init__(self, account_id: Optional[str] = None, scene: str = "search",
                 challenge: Optional[Dict[str, Any]] = None,
                 owner_id: str = "",
                 is_admin: Optional[bool] = None) -> None:
        import time as _t
        self.account_id = str(account_id or "").strip()
        self.owner_id = str(owner_id or "").strip()
        self.is_admin = (self.owner_id == "admin") if is_admin is None else bool(is_admin)
        self.scene = scene or "search"
        self.challenge = challenge or {"code": 10000, "message": "error", "data": {"type": "captcha"}}
        self.status = "idle"
        self.error = ""
        self.fp = ""
        # P2-2: 同 OfficialVerify —— 会话令牌改 CSPRNG, 不可预测
        self.token = "slide_" + secrets.token_urlsafe(32)
        self.session_token = self.token
        self.created_at = _t.time()
        # P3-22: 终态被消费一次后 token 失效 (见 get_by_token 注释)。
        self._consumed = False
        self.host = self

    def _resolve_account(self) -> Optional[Any]:
        """按已绑定且验权后的租户范围解析目标账号，永不回退 unscoped 全局默认。"""
        from . import accounts as acct_mod
        st = acct_mod.store()
        if self.account_id:
            try:
                acct = st.get(self.account_id)
            except KeyError:
                return None
            if not self.is_admin:
                acct_owner = str(getattr(acct, "owner_id", "admin") or "admin").strip()
                if not self.owner_id or acct_owner != self.owner_id:
                    return None
            return acct
        if not self.owner_id:
            return None
        return st.default(owner_id=self.owner_id, is_admin=self.is_admin)

    @property
    def boot(self) -> Dict[str, Any]:
        acct = self._resolve_account()
        device_id = ""
        if acct:
            device_id = str(acct.sign_material.get("device_id") or acct.sign_material.get("did") or "")
        if not device_id:
            import time
            device_id = str(int(time.time() * 1000))
        fp = sv.build_fp(device_id)
        self.fp = fp
        return {
            "mode": "slider",
            "scene": self.scene,
            "account_id": self.account_id or (acct.account_id if acct else ""),
            "origin": "https://www.douyin.com",
            "versionCode": "1.2.1",
            "config": self.challenge,
            "fp": fp,
            "deviceId": device_id,
            "installId": "0",
            "verifyPortraitId": "",
            "sceneLevel": "p2",
            "verificationFun": "verify",
            "scriptUrl": "",
            "assets": {
                "react": "/verify-official/assets/react.js",
                "reactDom": "/verify-official/assets/react-dom.js",
                "sdk": "/verify-official/assets/verifycenter.js",
            },
        }

    def start(self) -> Dict[str, Any]:
        self.status = "pending"
        with _REGISTRY_LOCK:
            _prune_registry_locked()
            _REGISTRY[id(self)] = self  # type: ignore[assignment]
            _BY_TOKEN[self.session_token] = self  # type: ignore[assignment]
        return {
            "url": f"/verify-official/?token={self.session_token}",
            "token": self.session_token,
            "account_id": self.account_id,
        }

    def proxy(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        import httpx
        url = str(payload.get("url") or "")
        method = str(payload.get("method") or "GET").upper()
        if method not in _SLIDER_ALLOWED_METHODS:
            _audit("slider.proxy.reject", {"method": method, "url": url[:200], "reason": "method_not_allowed"})
            raise RuntimeError(f"拒绝不支持的代理方法: {method}")
        target = urlparse(url)
        if target.scheme != "https" or not _slider_target_allowed(target.hostname, target.path or "/"):
            _audit("slider.proxy.reject", {"method": method, "url": url[:200], "host": target.hostname or "", "path": (target.path or "")[:120]})
            raise RuntimeError(f"拒绝代理非验证接口: {target.scheme}://{target.hostname}{target.path}")

        headers = {k: v for k, v in (payload.get("headers") or {}).items()
                   if k.lower() not in _BLOCKED_REQ_HEADERS}
        body = payload.get("body")
        body_wire = None if body is None else str(body)

        final_url = url
        if (target.hostname in ("imdesktop.douyin.com", "passport.douyin.com")
                and target.path.startswith("/passport/")):
            q = dict(parse_qsl(target.query, keep_blank_values=True))
            q.setdefault("passport_jssdk_version", "5.1.2")
            q.setdefault("passport_jssdk_type", "lite")
            q.setdefault("is_from_ttaccountsdk", "1")
            q.setdefault("account_app_language", "zh-CN")
            q.setdefault("new_authn_sdk_version", "1.0.0.428-web")
            q.setdefault("is_new_login", "1")
            q.setdefault("is_from_iesaccountsaas", "1")
            q.setdefault("device_id", self.boot.get("deviceId") or "0")
            q.setdefault("iid", "0")
            q.setdefault("version_code", "1.2.1")
            q.setdefault("device_platform", "PC")
            q.setdefault("aid", "6383")
            q.setdefault("ts", idd._utc_noon_ts())
            q.pop("a_bogus", None)
            q["a_bogus"] = ab.generate_jumpbyte_abogus(
                user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36",
                query=ab.wire(q),
                body=body_wire or "")
            final_url = ("https://%s%s?%s" % (target.hostname, target.path, ab.wire(q)))
            if q.get("biz_trace_id"):
                headers.setdefault("x-tt-passport-trace-id", q["biz_trace_id"])
            headers["x-tt-passport-aid-sign"] = idd.build_aid_sign(
                "6383", target.path, q["ts"])

        headers["User-Agent"] = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
        headers.setdefault("Referer", "https://www.douyin.com")

        acct = self._resolve_account()
        if acct and acct.cookies:
            cookie_str = "; ".join(f"{k}={v}" for k, v in acct.cookies.items())
            headers["Cookie"] = cookie_str

        with httpx.Client(timeout=10.0, follow_redirects=False) as client:
            resp = client.request(
                method, final_url, headers=headers,
                content=body_wire.encode("utf-8") if body_wire is not None else None
            )

        text = resp.text
        try:
            data = json.loads(text)
        except Exception:
            data = None
        return {
            "data": data, "rawText": text, "status": resp.status_code,
            "statusText": "OK" if resp.status_code < 400 else "ERROR",
            "headers": _safe_headers(resp.headers)
        }

    def finish(self, result: Dict[str, Any]) -> None:
        from . import accounts as acct_mod
        from . import api as apimod
        new_fp = str(result.get("fp") or self.fp or "")
        self.fp = new_fp
        self.status = "success"

        if self.is_admin:
            try:
                apimod._state["verify_fp"] = new_fp
            except Exception:
                pass

        st = acct_mod.store()
        acct = self._resolve_account()
        if acct:
            if new_fp:
                try:
                    st.set_fingerprint(acct.account_id, mode="custom", fp=new_fp, verify_fp=new_fp)
                except Exception:
                    pass
            cks = dict(acct.cookies)
            if new_fp:
                cks["s_v_web_id"] = new_fp
            if result.get("verify_ticket"):
                cks["verify_ticket"] = str(result["verify_ticket"])
            if result.get("d_ticket"):
                cks["d_ticket"] = str(result["d_ticket"])
            try:
                st.update(acct.account_id, cookies=cks)
            except Exception:
                pass

    def cancel(self, reason: str = "用户取消了验证") -> None:
        self.status = "cancelled"
        self.error = reason

    def stop(self) -> None:
        self.status = "cancelled"

    def poll(self) -> Dict[str, Any]:
        # P3-22: 终态 (success/failed/cancelled/expired) 对外吐出一次后
        # 即标记消费 —— 下次 get_by_token 会把 token 从注册表摘除, URL
        # 里泄漏的 token 无法被反复用来 poll/proxy。当次调用方仍能拿到
        # 完整终态信息, 不受影响。
        out = {
            "status": self.status,
            "token": self.session_token,
            "fp": self.fp,
            "error": self.error,
        }
        if self.status in ("success", "failed", "cancelled", "expired"):
            self._consumed = True
        return out
