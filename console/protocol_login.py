"""纯协议扫码登录（WebUI 可操作）。

使用一次官方登录采集得到的设备签名 profile（dtrait/aid-sign/p_*），
后端用 curl_cffi 直接请求 passport，展示二维码，用户手机扫码确认，
确认后把 cookie 导入账号库。无需浏览器、无需 PC 客户端。
"""
from __future__ import annotations

import asyncio
import atexit
import hashlib
import hmac
import json
import urllib.parse
import os
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Optional

from curl_cffi.requests import AsyncSession

from .passport_qr import SDK_VER, GET_QRCODE, CHECK_QRCONNECT, NEXT_URL, RISK_BLOCKED

_ABOGUS = None

ROOT = Path(__file__).resolve().parent.parent
PROFILE_PATH = ROOT / "console" / "data" / "protocol_profile.json"
BASE = "https://www.douyin.com"
MIN_POLL_GAP = 20.0   # 同一会话两次 check_qrconnect 的最小间隔（秒）
USER_SELF = BASE + "/user/self"


class ProtocolError(RuntimeError):
    pass


def load_profile() -> Dict[str, Any]:
    if not PROFILE_PATH.exists():
        raise ProtocolError(
            "缺少协议登录 profile：console/data/protocol_profile.json。"
            "需要先用官方登录页采集一次设备签名。")
    with open(PROFILE_PATH, encoding="utf-8") as f:
        p = json.load(f)
    if not p.get("headers") or not p.get("query"):
        raise ProtocolError("protocol_profile.json 缺少 headers/query")
    return p


@dataclass
class ProtocolSession:
    key: str
    # 登录/发信统一按 PC 端上下文（pc_full = Electron UA + x-aweme-* + dtrait）
    mode: str = "pc_full"
    token: str = ""
    qr_png_b64: str = ""
    qr_index_url: str = ""
    expire_at: int = 0
    status: str = "new"
    message: str = "等待扫码"
    user: Dict[str, Any] = field(default_factory=dict)
    cookies: Dict[str, str] = field(default_factory=dict)
    risk_hits: int = 0
    error_code: int = 0
    description: str = ""
    created_at: float = field(default_factory=time.time)
    account_id: str = ""
    validate: Dict[str, Any] = field(default_factory=dict)
    mfa: Dict[str, Any] = field(default_factory=dict)
    mfa_sent: bool = False
    mfa_mobile: str = ""
    mfa_ticket: str = ""
    mfa_verified: bool = False
    mfa_error: str = ""
    biz_trace_id: str = ""
    ms_token: str = ""
    nudge: bool = False
    last_poll_at: float = 0.0
    fallback_sms: bool = False
    risk_reason: str = ""
    owner_id: str = ""

    def public(self) -> Dict[str, Any]:
        return {
            "key": self.key, "status": self.status, "message": self.message,
            "qr_png_b64": self.qr_png_b64, "qr_index_url": self.qr_index_url,
            "expire_at": self.expire_at,
            "risk_hits": self.risk_hits,
            "error_code": self.error_code, "description": self.description,
            "user": {k: self.user.get(k) for k in
                     ("user_id", "user_id_str", "screen_name", "sec_user_id",
                      "mobile") if self.user.get(k)},
            "cookie_count": len(self.cookies), "account_id": self.account_id,
            "fallback_sms": self.fallback_sms, "risk_reason": self.risk_reason,
            "validate": self.validate,
            "mfa": {"required": bool(self.mfa), "sent": self.mfa_sent,
                    "mobile": (self.mfa_mobile[:3] + "****" + self.mfa_mobile[-4:])
                    if len(self.mfa_mobile) >= 7 else self.mfa_mobile,
                    "verified": self.mfa_verified, "error": self.mfa_error},
        }


_SESSIONS: Dict[str, ProtocolSession] = {}
_TASKS: Dict[str, asyncio.Task] = {}


def put_session(s: ProtocolSession) -> None:
    _SESSIONS[s.key] = s


def get_session(key: str) -> Optional[ProtocolSession]:
    return _SESSIONS.get(key)


def drop_session(key: str) -> None:
    _SESSIONS.pop(key, None)
    t = _TASKS.pop(key, None)
    if t:
        t.cancel()


def _unq(v: Any) -> str:
    return urllib.parse.unquote(str(v or ""))


def _fresh_ms_token(fallback: str = "") -> str:
    try:
        from .mstoken import cache_token
        t = cache_token()
        if t:
            return str(t)
    except Exception:
        pass
    return fallback


def _base_query(profile: Dict[str, Any], s: "ProtocolSession") -> Dict[str, str]:
    """构造与官方 SDK 一致的完整 query（p_* 全量 + 设备指纹 + trace + msToken）。"""
    q: Dict[str, str] = {str(k): str(v) for k, v in SDK_VER.items()}
    q.update({
        "is_from_ttaccountsdk": "1", "aid": "6383", "language": "zh",
        "account_app_language": "zh-CN", "next": NEXT_URL,
        "device_platform": "windows_app", "account_sdk_source": "web",
        "need_short_url": "true", "need_logo": "false", "is_new_login": "1",
        "is_from_iesaccountsaas": "1",
    })
    pq = profile.get("query") or {}
    for k in ("passport_jssdk_version", "passport_jssdk_type", "fp", "verifyFp", "account_sdk_source_info", "p_ui", "p_ca",
              "p_ca_real", "p_js_v", "p_js_t", "p_zt", "p_ver", "p_ver_real", "p_bd"):
        if pq.get(k):
            q[k] = _unq(pq[k])
    q["request_host"] = "https%3A%2F%2Fwww.douyin.com"
    q["biz_trace_id"] = s.biz_trace_id
    mt = s.ms_token or _unq(pq.get("msToken") or "")
    if mt:
        q["msToken"] = mt
    return q


def _refresh_dynamic(q: Dict[str, str]) -> None:
    """每次请求刷新 p_ts / p_no / ts。"""
    pts = str(int(time.time() * 1000))
    q["p_ts"] = pts
    q["p_no"] = hashlib.sha256(
        ("p_bd=%s&p_ca=%s&p_ts=%s&p_ver=%s&p_zt=%s&passport_jssdk_version=%s" % (
            q.get("p_bd", "1.0.1.19-fix.01"), q.get("p_ca", "4.0.26"),
            pts, q.get("p_ver", "1.1.4-beta.5"),
            q.get("p_zt", "3.3.30"),
            q.get("passport_jssdk_version", "3.4.9"))).encode()).hexdigest()
    q["ts"] = _utc_noon_ts()


async def _sleep_or_nudge(s: "ProtocolSession", seconds: float) -> None:
    """等待期间可被 UI 的「我已扫码」打断，立即发起下一次轮询。"""
    end = time.time() + max(0.0, seconds)
    while time.time() < end:
        if getattr(s, "nudge", False):
            s.nudge = False
            return
        await asyncio.sleep(0.5)


def _rotate_ms_token(s: "ProtocolSession", q: Dict[str, str], resp: Any) -> None:
    """服务端每个响应都会下发 x-ms-token，真实 SDK 逐请求轮换 msToken。"""
    try:
        mt = resp.headers.get("x-ms-token") if hasattr(resp, "headers") else None
        if mt:
            s.ms_token = str(mt)
            q["msToken"] = s.ms_token
    except Exception:
        pass



def _profile_cookies(profile: Dict[str, Any]) -> Dict[str, str]:
    return {str(k): _unq(v) for k, v in (profile.get("cookies") or {}).items() if k}


def _cookie_header(s: "ProtocolSession", profile: Dict[str, Any]) -> str:
    """把 profile + session 的 cookie 拼成将要发送的 Cookie 头（顺序即签名顺序）。"""
    ck: Dict[str, str] = {}
    for k, v in (profile.get("cookies") or {}).items():
        if k:
            ck[str(k)] = _unq(v)
    for k, v in (s.cookies or {}).items():
        if k:
            ck[str(k)] = str(v)
    return "; ".join("%s=%s" % (k, v) for k, v in ck.items())


async def _send(method: str, url: str, headers: Dict[str, str],
                data: Optional[bytes] = None):
    """空 jar + 显式 Cookie 头：libcurl 会原样发送，保证签名串 == 实际发送串。

    瞬时网络错误自动重试 1 次（Windows selector loop + 本地 mock 服务下
    实测约 1/8 概率首连失败 —— cookie 落地链路对它零容错）。
    """
    last_exc: Optional[Exception] = None
    for attempt in (0, 1):
        try:
            async with AsyncSession(impersonate="chrome", timeout=25) as c:
                if method == "POST":
                    r = await c.post(url, data=data, headers=headers)
                else:
                    r = await c.get(url, headers=headers)
                fresh = dict(r.cookies.get_dict())
            return r, fresh
        except Exception as e:                          # noqa: BLE001
            last_exc = e
            if attempt == 0:
                await asyncio.sleep(0.3)
    raise last_exc  # type: ignore[misc]


async def _get_qr(profile: Dict[str, Any], key: str) -> ProtocolSession:
    s = ProtocolSession(key=key)
    s.biz_trace_id = uuid.uuid4().hex[:8]
    s.ms_token = _fresh_ms_token(_unq((profile.get("query") or {}).get("msToken") or ""))
    q = _base_query(profile, s)
    headers = dict(profile.get("headers") or {})
    headers.setdefault("Accept", "application/json, text/javascript")
    headers["x-tt-passport-trace-id"] = s.biz_trace_id
    _refresh_dynamic(q)
    headers["x-tt-passport-aid-sign"] = _aid_sign(
        q["ts"], "/passport/web/get_qrcode/")
    _sign_params(q, {})
    headers["Cookie"] = _cookie_header(s, profile)
    ab = _make_abogus(q, "", "/passport/web/get_qrcode/", headers["Cookie"], method="GET")
    if ab:
        q["a_bogus"] = ab
    url = GET_QRCODE + "?" + urllib.parse.urlencode(q, safe="|")
    r, fresh = await _send("GET", url, headers)
    s.cookies.update(fresh)
    _rotate_ms_token(s, q, r)
    try:
        j = r.json()
    except Exception:
        raise ProtocolError("get_qrcode 非 JSON HTTP %s: %s" %
                            (r.status_code, r.text[:200]))
    d = j.get("data") or {}
    if j.get("message") != "success" or int(d.get("error_code") or 0) != 0:
        raise ProtocolError("get_qrcode 失败: %s %s" %
                            (j.get("message"), d.get("description") or ""))
    png = str(d.get("qrcode") or "")
    if png and not png.startswith("data:"):
        png = "data:image/png;base64," + png
    s.token = str(d.get("token") or "")
    s.qr_png_b64 = png
    s.qr_index_url = str(d.get("qrcode_index_url") or "")
    s.expire_at = int(d.get("expire_time") or 0)
    s.message = "等待扫码"
    return s


PASSPORT_APP_KEY = "163e7ce78d58971a41f5b969996d85c2"

# a_bogus 把 document.cookie 也签进去（实测：cookie 不同/顺序不同 → a_bogus 完全不同）。
# 因此签名必须使用与请求完全一致的 cookie 串；按 cookie 串缓存 signer（Node 进程 ~0.3s 启动）。
_ABOGUS_SIGNERS: Dict[str, Any] = {}
_ABOGUS_LOCK = None


def _close_abogus_signers_unlocked() -> None:
    """关闭当前缓存的所有 ABogusSigner 子进程并清空缓存。"""
    for _old in list(_ABOGUS_SIGNERS.values()):
        try:
            _old.close()
        except Exception:
            pass
    _ABOGUS_SIGNERS.clear()


def _cleanup_abogus_signers() -> None:
    if _ABOGUS_LOCK is not None:
        with _ABOGUS_LOCK:
            _close_abogus_signers_unlocked()
    else:
        _close_abogus_signers_unlocked()


atexit.register(_cleanup_abogus_signers)


def _cookie_string(jar: Any) -> str:
    """从请求所用的 cookie jar 还原浏览器会发送的 Cookie 头（顺序即 jar 顺序）。"""
    try:
        d = jar.get_dict() if hasattr(jar, "get_dict") else dict(jar)
    except Exception:
        d = {}
    return "; ".join("%s=%s" % (k, v) for k, v in d.items() if k)


def _abogus_signer(cookie: str) -> Any:
    global _ABOGUS_LOCK
    if _ABOGUS_LOCK is None:
        import threading
        _ABOGUS_LOCK = threading.Lock()
    key = hashlib.sha1(cookie.encode()).hexdigest()[:16]
    with _ABOGUS_LOCK:
        signer = _ABOGUS_SIGNERS.get(key)
        if signer is None:
            from protocol.abogus_bridge import ABogusSigner
            if len(_ABOGUS_SIGNERS) >= 4:
                _close_abogus_signers_unlocked()
            signer = ABogusSigner(cookie=cookie)
            _ABOGUS_SIGNERS[key] = signer
        return signer


def _make_abogus(q: Dict[str, str], body: str,
                 path: str = "/passport/web/check_qrconnect/",
                 cookie: str = "",
                 method: str = "POST") -> str:
    """用真实 bdms SDK 生成 a_bogus；cookie 必须与本次请求的 Cookie 头一致。"""
    try:
        import urllib.parse
        qq = dict(q)
        qq.pop("a_bogus", None)
        url = BASE + path + "?" + urllib.parse.urlencode(qq, safe="|")
        m = (method or "POST").upper()
        r = _abogus_signer(cookie).sign(
            url, method=m, body=(body if m == "POST" else None))
        return str(r.get("a_bogus") or "")
    except Exception:
        return ""




def _sign_params(q: Dict[str, str], body: Dict[str, str]) -> None:
    """按 passport SDK 的 sign/qs 算法签名（app_key 已从官方 bundle 提取）。"""
    excluded = {"msToken", "a_bogus", "p_ts", "p_no", "sign", "qs", "ts"}
    keys = sorted(k for k in q if k not in excluded)[:10]
    if len(keys) != 10:
        keys = ["account_app_language", "account_sdk_source",
                "account_sdk_source_info", "aid", "biz_trace_id",
                "device_platform", "fp", "is_from_iesaccountsaas",
                "is_from_ttaccountsdk", "language"]
    a = "&".join("%s=%s" % (k, q.get(k, "")) for k in keys)
    b = "&".join("%s=%s" % (k, body[k]) for k in sorted(body))
    q["sign"] = hashlib.sha256(
        ("%s&%s&app_key=%s" % (a, b, PASSPORT_APP_KEY)).encode()).hexdigest()
    q["qs"] = "".join("%x" % (ord(ch) ^ 5) for ch in ",".join(keys))


def _utc_noon_ts() -> str:
    import datetime
    now = datetime.datetime.now(datetime.timezone.utc)
    noon = datetime.datetime(now.year, now.month, now.day, 12, 0, 0,
                             tzinfo=datetime.timezone.utc)
    return str(int(noon.timestamp()))


def _hkdf_sha256(ikm: bytes, salt: bytes, length: int = 32) -> bytes:
    prk = hmac.new(salt, ikm, hashlib.sha256).digest()
    out, block, i = b"", b"", 1
    while len(out) < length:
        block = hmac.new(prk, block + bytes([i]), hashlib.sha256).digest()
        out += block
        i += 1
    return out[:length]


def _aid_sign(ts: str, path: str = "/passport/web/check_qrconnect/") -> str:
    key = _hkdf_sha256(PASSPORT_APP_KEY.encode(), ts.encode(), 32)
    content = "aid=6383&path=%s&ts=%s" % (path, ts)
    return hmac.new(key, content.encode(), hashlib.sha256).hexdigest()


def _poll_log(s: ProtocolSession, q: Dict[str, str], form: Dict[str, str],
              headers: Dict[str, str], resp: Any, j: Any) -> None:
    """只记录脱敏诊断，不记录 cookie/token 明文。"""
    try:
        d = (j or {}).get("data") or {}
        row = {
            "ts": time.time(), "key": s.key,
            "status": d.get("status"), "error_code": d.get("error_code"),
            "description": d.get("description"),
            "http": getattr(resp, "status_code", None),
            "p_ts": q.get("p_ts"), "tsq": q.get("ts"),
            "sign": str(q.get("sign") or "")[:8],
            "p_no": str(q.get("p_no") or "")[:8],
            "ab_len": len(str(q.get("a_bogus") or "")),
            "token_prefix": str(form.get("token") or "")[:8],
            "cookie_names": sorted((s.cookies or {}).keys()),
            "header_names": sorted(headers.keys()),
        }
        path = ROOT / "_work" / "protocol_poll.log"
        path.parent.mkdir(exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
        ec = int(d.get("error_code") or 0)
        st = str(d.get("status") or "")
        if ec not in (0,) or st in ("scanned", "confirmed"):
            dump = {
                "ts": time.time(), "key": s.key, "status": st, "error_code": ec,
                "description": d.get("description"),
                "query": {k: v for k, v in q.items() if k != "a_bogus"},
                "a_bogus": q.get("a_bogus"),
                "form": form,
                "headers": {k: v for k, v in headers.items()
                            if k.lower() not in ("cookie",)},
                "response": (j or {}).get("data") if isinstance(j, dict) else None,
                "resp_headers": {k: v for k, v in dict(
                    getattr(resp, "headers", {}) or {}).items()
                    if k.lower() in ("retry-after", "x-tt-logid", "x-ms-token",
                                     "bd-tt-error-code", "date")},
            }
            dp = ROOT / "_work" / "protocol_fail_dump.jsonl"
            with open(dp, "a", encoding="utf-8") as f:
                f.write(json.dumps(dump, ensure_ascii=False) + "\n")
    except Exception:
        pass


async def _poll(s: ProtocolSession, profile: Dict[str, Any]) -> None:
    headers = dict(profile.get("headers") or {})
    headers.setdefault("Accept", "application/json, text/javascript")
    headers["Content-Type"] = "application/x-www-form-urlencoded"
    if not s.biz_trace_id:
        s.biz_trace_id = uuid.uuid4().hex[:8]
    if not s.ms_token:
        s.ms_token = _fresh_ms_token(_unq((profile.get("query") or {}).get("msToken") or ""))
    q = _base_query(profile, s)
    headers["x-tt-passport-trace-id"] = s.biz_trace_id
    # 每个会话的 token 只放在 body
    form = {"need_logo": "false", "is_frontier": "true", "token": s.token,
            "is_new_login": "1", "next": NEXT_URL, "need_short_url": "true"}
    if True:  # 结构占位：所有请求走 _send()（空 jar + 显式 Cookie 头）
        streak = 0
        rate_retries = 0
        expired_count = 0
        interval = 50.0
        deadline = time.time() + 900.0
        while time.time() < deadline:
            # 同一 token 两次查询间隔过短会被判「访问太频繁」（实测 9~13s 触发，20s 正常）
            if s.last_poll_at:
                gap = MIN_POLL_GAP - (time.time() - s.last_poll_at)
                if gap > 0:
                    await _sleep_or_nudge(s, gap)
            s.last_poll_at = time.time()
            # p_ts/p_no/ts 必须随每次请求刷新（与官方 SDK 行为一致）
            _refresh_dynamic(q)
            headers["x-tt-passport-aid-sign"] = _aid_sign(q["ts"])
            csrf = (s.cookies or {}).get("passport_csrf_token") or headers.get("x-tt-passport-csrf-token")
            if csrf:
                headers["x-tt-passport-csrf-token"] = csrf
            # sign 只覆盖最初的 6 个 form 字段；MFA 字段在签名后追加
            _sign_params(q, form)
            if s.mfa_verified:
                bp = (s.mfa or {}).get("biz_params") or {}
                q["p_ver_real"] = "1.0.0.428-web"
                form.update({
                    "passport_mfa_retry_tag": "1",
                    "std_verify_flow_id": str(bp.get("std_verify_flow_id") or ""),
                    "std_verify_scene": str(bp.get("std_verify_scene") or "account_login"),
                    "std_verify_template": str(bp.get("std_verify_template") or "ato_web"),
                    "std_verify_token": str(bp.get("std_verify_token") or ""),
                    "std_verify_type": str(bp.get("std_verify_type") or "MFA"),
                    "std_verify_way": "mobile_sms_verify",
                })
            body_str = urllib.parse.urlencode(form)
            headers["Cookie"] = _cookie_header(s, profile)
            ab = _make_abogus(q, body_str, "/passport/web/check_qrconnect/",
                              headers["Cookie"])
            if ab:
                q["a_bogus"] = ab
            url = CHECK_QRCONNECT + "?" + urllib.parse.urlencode(q, safe="|")
            try:
                r, fresh = await _send("POST", url, headers, body_str.encode())
                s.cookies.update(fresh)
                _rotate_ms_token(s, q, r)
                j = r.json()
                _poll_log(s, q, form, headers, r, j)
            except Exception as e:
                streak += 1
                s.message = "轮询异常，重试 %d: %s" % (streak, e)
                await asyncio.sleep(3)
                continue
            d = j.get("data") or {}
            ec = int(d.get("error_code") or 0)
            if ec == RISK_BLOCKED:
                streak += 1
                s.risk_hits += 1
                s.error_code = ec
                s.description = str(d.get("description") or "")
                s.risk_reason = "ec=4031 %s" % (s.description or "")
                s.fallback_sms = True
                s.status = "risk"
                s.message = "检测到风控（4031），已自动切换为手机号登录"
                return
            if ec in (2046, 2156, 4031):
                # 二维码通道撞风控：不再硬扛，直接切手机号验证码登录
                s.mfa = dict(d) if ec == 2046 else {}
                s.error_code = ec
                s.description = str(d.get("description") or "")
                s.risk_reason = "ec=%d %s" % (ec, s.description or "")
                s.fallback_sms = True
                s.status = "risk"
                s.message = "检测到风控（%d），已自动切换为手机号登录" % ec
                return
            if ec == 7:
                rate_retries += 1
                s.status = "rate_limited"
                s.error_code = ec
                s.description = str(d.get("description") or "")
                if rate_retries > 4:
                    s.status = "error"
                    s.message = "连续触发访问频率限制，请稍后再试"
                    return
                wait = max(60, min(600, 45 * (2 ** (rate_retries - 1))))
                s.message = "访问太频繁，等待 %d 秒后重试" % wait
                await asyncio.sleep(wait)
                interval = 50.0
                continue
            if ec == 2156 and streak < 3:
                streak += 1
                s.message = "系统繁忙，重试 %d/3" % streak
                await asyncio.sleep(2)
                continue
            if ec != 0:
                s.status = "error"
                s.error_code = ec
                s.description = str(d.get("description") or j.get("message") or "")
                s.message = s.description or "error"
                return
            streak = 0
            st = str(d.get("status") or "")
            # ⚠ 不能在分支副作用（尤其 confirmed 的落地 cookie GET）完成前
            #   就把 s.status 写成 st —— UI/导入方会读到"confirmed 但
            #   sessionid 还没落地"的中间态（实测竞态 1/8 概率触发）。
            if st != "confirmed":
                s.status = st
            if st == "new":
                s.message = "等待扫码"
                interval = 50.0
            elif st == "scanned":
                s.message = "已扫码，请在手机上确认"
                interval = 10.0  # 已扫码后加速（10s，避免触发限流）
            elif st == "expired":
                # SDK 会在 expired 响应里给新 token/二维码，必须换码继续
                nt = str(d.get("token") or "")
                expired_count += 1
                if expired_count >= 20:
                    s.status = "expired"
                    s.message = "二维码多次过期，请重新生成"
                    return
                if nt:
                    s.token = nt
                    form["token"] = nt
                    if d.get("qrcode"):
                        s.qr_png_b64 = "data:image/png;base64," + str(d["qrcode"])
                    if d.get("expire_time"):
                        s.expire_at = int(d["expire_time"])
                    s.status = "new"
                    s.message = "二维码已刷新，请重新扫码"
                else:
                    s.status = "expired"
                    s.message = "二维码已过期，请重新生成"
                    return
            elif st == "confirmed":
                s.user = dict(d.get("user_data") or {})
                s.message = "登录成功，正在取 cookie"
                # 关键：让登录后的页面落地，触发 session cookie
                target = str(d.get("redirect_url") or USER_SELF)
                try:
                    headers["Cookie"] = _cookie_header(s, profile)
                    _r2, fresh2 = await _send("GET", target, headers)
                    s.cookies.update(fresh2)
                except Exception as e:                  # noqa: BLE001
                    # 静默吞掉会产出"confirmed 但没有 sessionid"的假成功;
                    # 至少把原因留在 message 里, 方便 UI/日志定位。
                    s.message = "登录成功, 但落地 cookie 请求失败: %s" % (
                        str(e)[:120])
                # 入库需要完整 cookie（设备态 + 登录态）
                s.cookies = {**_profile_cookies(profile), **s.cookies}
                # cookie 落地完成后才对外宣布 confirmed —— 消除
                # "confirmed 但 sessionid 缺失"的读竞态（实测 1/8 触发）。
                s.status = "confirmed"
                if s.cookies.get("sessionid"):
                    s.message = "登录成功"
                return
            else:
                s.message = st or "等待中"
            await _sleep_or_nudge(s, interval)
    s.status = "expired"
    s.message = "二维码/轮询超时"


def _mfa_headers(profile: Dict[str, Any], s: ProtocolSession, path: str) -> Dict[str, str]:
    h = dict(profile.get("headers") or {})
    # lite send_code/validate_code: no aid-sign; keep dtrait; carry verify-portrait
    h.pop("x-tt-passport-aid-sign", None)
    h.pop("web-sdk-version", None)
    h["Content-Type"] = "application/x-www-form-urlencoded"
    h["Accept"] = "application/json, text/plain, */*"
    h["x-secsdk-csrf-token"] = "DOWNGRADE"
    bp = (s.mfa or {}).get("biz_params") or {}
    flow = str(bp.get("std_verify_flow_id") or "")
    if flow:
        h["x-tt-passport-verify-portrait"] = flow
    csrf = (s.cookies or {}).get("passport_csrf_token") or h.get("x-tt-passport-csrf-token")
    if csrf:
        h["x-tt-passport-csrf-token"] = csrf
    return h


def _mfa_body(s: ProtocolSession, code: str = "") -> Dict[str, str]:
    d = s.mfa or {}
    bp = d.get("biz_params") or {}
    b = {
        "mix_mode": "1", "type": "3737",
        "encrypt_uid": str(d.get("encrypt_uid") or ""),
        "verify_ticket": "", "copywriting_key": "qr_connect",
        "ies_safety_diversion_tag": "mfa", "new_verify_flow": "",
        "std_verify_flow_id": str(bp.get("std_verify_flow_id") or ""),
        "std_verify_scene": str(bp.get("std_verify_scene") or "account_login"),
        "std_verify_template": str(bp.get("std_verify_template") or "ato_web"),
        "std_verify_token": str(bp.get("std_verify_token") or ""),
        "std_verify_type": str(bp.get("std_verify_type") or "MFA"),
        "std_verify_way": "mobile_sms_verify",
    }
    if code:
        b["code"] = "".join(format(x ^ 5, "x") for x in code.encode("utf-8"))
    b["is6Digits"] = "1"
    b["aid"] = "6383"
    b["new_authn_sdk_version"] = "1.0.0.428-web"
    return b


async def mfa_send(key: str) -> Dict[str, Any]:
    s = get_session(key)
    if not s or not s.mfa:
        return {"ok": False, "error": "当前没有待验证的 2046 流程"}
    profile = load_profile()
    path = "/passport/web/send_code/"
    q = {
        "passport_jssdk_version": "5.1.2", "passport_jssdk_type": "lite",
        "is_from_ttaccountsdk": "1", "aid": "6383", "language": "zh",
        "account_app_language": "zh-CN",
        "new_authn_sdk_version": "1.0.0.428-web",
        "device_platform": "windows_app",
        "biz_trace_id": s.biz_trace_id or uuid.uuid4().hex[:8],
    }
    if s.ms_token or (profile.get("query") or {}).get("msToken"):
        q["msToken"] = s.ms_token or _unq(profile["query"]["msToken"])
    body_str = urllib.parse.urlencode(_mfa_body(s))
    headers = _mfa_headers(profile, s, path)
    headers["x-tt-passport-trace-id"] = q["biz_trace_id"]
    try:
        headers["Cookie"] = _cookie_header(s, profile)
        ab = _make_abogus(q, body_str, path, headers["Cookie"])
        if ab:
            q["a_bogus"] = ab
        url = BASE + path + "?" + urllib.parse.urlencode(q, safe="|")
        r, fresh = await _send("POST", url, headers, body_str.encode())
        s.cookies.update(fresh)
        j = r.json()
        for hk, ck in (("x-tt-passport-mfa-token", "passport_mfa_token"),
                       ("d_ticket", "d_ticket"), ("x-ms-token", "msToken")):
            if r.headers.get(hk):
                s.cookies[ck] = r.headers[hk]
    except Exception as e:
        s.mfa_error = str(e)
        return {"ok": False, "error": s.mfa_error}
    d = j.get("data") or {}
    if j.get("message") != "success" or int(d.get("error_code") or 0) != 0:
        s.mfa_error = str(d.get("description") or j.get("message") or "发送失败")
        return {"ok": False, "error": s.mfa_error}
    s.mfa_sent = True
    s.mfa_mobile = str(d.get("mobile") or "")
    s.status = "mfa_sent"
    s.message = "验证码已发送"
    return {"ok": True, "mobile": s.mfa_mobile}


async def mfa_verify(key: str, code: str) -> Dict[str, Any]:
    s = get_session(key)
    if not s or not s.mfa:
        return {"ok": False, "error": "当前没有待验证的 2046 流程"}
    profile = load_profile()
    path = "/passport/web/validate_code/"
    q = {
        "passport_jssdk_version": "5.1.2", "passport_jssdk_type": "lite",
        "is_from_ttaccountsdk": "1", "aid": "6383", "language": "zh",
        "account_app_language": "zh-CN",
        "new_authn_sdk_version": "1.0.0.428-web",
        "device_platform": "windows_app",
        "biz_trace_id": s.biz_trace_id or uuid.uuid4().hex[:8],
    }
    if s.ms_token or (profile.get("query") or {}).get("msToken"):
        q["msToken"] = s.ms_token or _unq(profile["query"]["msToken"])
    body_str = urllib.parse.urlencode(_mfa_body(s, code))
    headers = _mfa_headers(profile, s, path)
    headers["x-tt-passport-trace-id"] = q["biz_trace_id"]
    try:
        headers["Cookie"] = _cookie_header(s, profile)
        ab = _make_abogus(q, body_str, path, headers["Cookie"])
        if ab:
            q["a_bogus"] = ab
        url = BASE + path + "?" + urllib.parse.urlencode(q, safe="|")
        r, fresh = await _send("POST", url, headers, body_str.encode())
        s.cookies.update(fresh)
        j = r.json()
        for hk, ck in (("x-tt-passport-mfa-token", "passport_mfa_token"),
                       ("d_ticket", "d_ticket"), ("x-ms-token", "msToken")):
            if r.headers.get(hk):
                s.cookies[ck] = r.headers[hk]
    except Exception as e:
        s.mfa_error = str(e)
        return {"ok": False, "error": s.mfa_error}
    d = j.get("data") or {}
    if j.get("message") != "success" or int(d.get("error_code") or 0) != 0:
        s.mfa_error = str(d.get("description") or j.get("message") or "验证失败")
        return {"ok": False, "error": s.mfa_error}
    s.mfa_ticket = str(d.get("ticket") or "")
    s.mfa_verified = True
    s.status = "mfa_verified"
    s.message = "短信验证通过，继续登录"
    _TASKS[key] = asyncio.create_task(_poll(s, profile))
    return {"ok": True, "ticket": bool(s.mfa_ticket)}


async def start(key: str, owner_id: str = "") -> ProtocolSession:
    profile = load_profile()
    s = await _get_qr(profile, key)
    s.owner_id = str(owner_id or "").strip()
    put_session(s)
    _TASKS[key] = asyncio.create_task(_poll(s, profile))
    return s


def _import(s: ProtocolSession, label: str = "",
            owner_id: str = "", is_admin: bool = False) -> Dict[str, Any]:
    from .accounts import store
    from .pc_session import probe_im, probe_passport
    uid = str(s.user.get("user_id") or s.user.get("user_id_str") or "")
    if not s.cookies.get("sessionid"):
        return {"ok": False, "error": "confirmed 但没有拿到 sessionid"}
    st = store()
    eff_owner = str(owner_id or getattr(s, "owner_id", "") or "").strip()
    eff_is_admin = bool(is_admin or (not eff_owner) or eff_owner == "admin")
    store_owner = eff_owner or "admin"
    candidates = st.list() if eff_is_admin else st.list(owner_id=store_owner, is_admin=False)
    # 仅在当前租户名下账号内按 webid / uid 匹配更新（管理员匹配全量），绝不覆盖他人或管理员账号
    target = None
    webid = s.cookies.get("webid")
    for a in candidates:
        if webid and a.cookies.get("webid") == webid:
            target = a
            break
        if uid and str(a.sign_material.get("uid") or "") == uid:
            target = a
            break
    lbl = label or ("协议登录-" + (s.user.get("screen_name") or uid or "账号"))
    if target:
        a = st.update(target.account_id, cookies=s.cookies, label=lbl,
                      uid=uid or None, note="纯协议扫码登录")
    else:
        if not eff_is_admin:
            from .user_auth import check_account_binding_limit
            ok_lim, lim_msg = check_account_binding_limit(store_owner, len(candidates))
            if not ok_lim:
                return {"ok": False, "error": lim_msg, "status_code": 403}
        a = st.add(lbl, s.cookies, uid=uid or None, note="纯协议扫码登录",
                   owner_id=store_owner)
    # 登录后校验（只读）
    import asyncio as _a
    try:
        hb = _a.run(probe_passport(s.cookies))
        im = _a.run(probe_im(s.cookies, uid))
    except Exception as e:
        hb, im = {"ok": False, "error": str(e)}, {"ok": False}
    s.account_id = a.account_id
    # ★ 登录流程上下文里签发的 identity token 只有当时有效（端点在非登录
    #   上下文会返回 ec=3），必须在此刻随账号一起持久化，发信时直接复用。
    try:
        _tok = str(getattr(s, "id_token", "") or "")
        if _tok:
            a.sign_material["identity_security_token"] = _tok
            _dev = str((getattr(s, "mfa", None) or {}).get("_id_dev")
                       if isinstance(getattr(s, "mfa", None), dict) else "") or ""
            try:
                from . import identity_token as _idt
                _cache = getattr(_idt, "_CACHE", {}).get("")
                if _cache and _cache[0] == _tok:
                    _dev = _cache[1]
            except Exception:
                pass
            if _dev:
                a.sign_material["identity_security_device_id"] = _dev
            st._save()
    except Exception:
        pass
    s.validate = {"heartbeat": hb, "im": im}
    return {"ok": True, "account_id": a.account_id,
            "label": lbl, "cookie_count": len(s.cookies),
            "validate": s.validate}


async def import_session(key: str, label: str = "",
                         owner_id: str = "", is_admin: bool = False) -> Dict[str, Any]:
    s = get_session(key)
    if not s:
        return {"ok": False, "error": "会话不存在"}
    if s.status != "confirmed" or not s.cookies:
        return {"ok": False, "error": "尚未确认/没有 cookie", "status": s.status}
    # _import 里有同步 run，放到线程里避免嵌套事件循环
    return await asyncio.to_thread(_import, s, label, owner_id, is_admin)
