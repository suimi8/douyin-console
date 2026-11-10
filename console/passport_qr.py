# -*- coding: utf-8 -*-
"""抖音扫码登录 —— 协议层。

=============================== 实测结论 (2026-10-18) ===============================

链路只有两个请求:

    1) GET  /passport/web/get_qrcode/     -> 出码
    2) POST /passport/web/check_qrconnect/ -> 轮询状态 (new→scanned→confirmed)

**host 是 ``www.douyin.com``, 不是 ``sso.douyin.com``** ——
后者实测直接返回非 JSON (SSO SDK 的域, 不吃这些参数)。

=============================== 签名要求 (两者不同!) ===============================

| 端点 | 是否需要 a_bogus/sign | 实测证据 |
|---|---|---|
| ``get_qrcode`` | ✅ **不需要** | 裸调 (只带 passport_jssdk_* + aid + fp) → 200 / error_code=0 / 有 token 和二维码 |
| ``check_qrconnect`` | ❌ **会被风控拦** | 10 组对照 (无签名 / 4 种 sign 算法 / p_no+p_ts / qs / 完整版本参数 / 假 token) **全部** `error_code=4031` |

4031 的 description 明说:
    「您正在尝试访问的网站存在安全风险，为保护您的抖音账号安全与隐私，已阻止此次访问。」

即 **IP/环境风控**, 不是缺参数 —— 在真实浏览器里发同一个请求是通的 (HAR 实测 4 次
全部 success)。所以纯后端直连在正常网络环境下会卡在这一步, 见 :mod:`console.auth_qr_browser`。

=============================== 状态机 (HAR 实测四态) ===============================

============  ==========  ====================================================
轮次          status      关键字段
============  ==========  ====================================================
1, 2          ``new``     等待扫码
3             ``scanned`` ``scan_app_id`` / ``scan_device_display_name``
                          / ``scan_user_info.avatar_url`` / ``extra={"scan_by":…}``
4             ``confirmed``  ``user_data`` (uid / screen_name / avatar_url / mobile…)
                          + ``redirect_url``
============  ==========  ====================================================

=============================== cookie 怎么来 ===============================

**不需要我们处理。** 前端拿到 ``confirmed`` 后只取 ``user_data.sec_user_id``
写 localStorage, 真正的 ``sessionid`` 等是**浏览器自动按 Set-Cookie 种下**的。
所以任何拿到 cookie 的通道 (浏览器导出 / CDP Network.getAllCookies) 都行。
"""
from __future__ import annotations

import asyncio
import base64
import json
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

import httpx

# --------------------------------------------------------------------------
# 常量
# --------------------------------------------------------------------------
QR_HOST = "www.douyin.com"
GET_QRCODE = f"https://{QR_HOST}/passport/web/get_qrcode/"
CHECK_QRCONNECT = f"https://{QR_HOST}/passport/web/check_qrconnect/"

APP_ID = "6383"
NEXT_URL = "https://www.douyin.com"
# 服务端 SDK 版本戳 (HAR 实测值; 服务端一般不校验, 但带上更接近真实)
SDK_VER = {
    "passport_jssdk_version": "3.4.9",
    "passport_jssdk_type": "normal",
    "account_sdk_source": "web",
    "account_sdk_source_info": (
        "7e276d64776172647760466a6b66707777606b6670735f"
        "a2f737061635f67726565735f6c6f67696e5f736f6d65"
    ),
    "p_ui": "2.4.10",
    "p_ca": "4.0.26",
    "p_ca_real": "1.0.0.951",
    "p_js_v": "3.4.9",
    "p_js_t": "pro",
    "p_zt": "3.3.30",
    "p_ver": "1.1.4-beta.5",
    "p_ver_real": "0",
    "p_bd": "1.0.1.19-fix.01",
}

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/155.0.0.0 Safari/537.36 Edg/155.0.0.0")

HEADERS = {
    "User-Agent": UA,
    "Referer": "https://www.douyin.com/",
    "Origin": "https://www.douyin.com",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "zh-CN,zh;q=0.9",
}

# 风控码: 命中即代表"服务端拒绝了这个环境", 而不是"参数错了"
RISK_BLOCKED = 4031


class QRError(RuntimeError):
    """扫码登录失败。"""


class RiskBlocked(QRError):
    """error_code=4031 —— IP/环境风控拦截。"""


# --------------------------------------------------------------------------
# 数据结构
# --------------------------------------------------------------------------
@dataclass
class QRSession:
    """一次扫码会话。**不要落库**, 内存态即可 (token 本身是短期凭据)。"""

    token: str = ""
    qr_png_b64: str = ""              # data:image/png;base64 前缀已带
    qr_index_url: str = ""            # 手机端长按识别落地页
    expire_at: int = 0                # 服务端给的绝对时间戳
    status: str = "new"               # new / scanned / confirmed / expired / error
    message: str = ""
    error_code: int = 0
    description: str = ""
    risk_hits: int = 0                # 累计 4031 次数 (服务端风控是间歇的)
    scan_device: str = ""             # 扫码设备名 (scanned 时有)
    scan_avatar: str = ""             # 扫码账号头像 (scanned 时有)
    user: Dict[str, Any] = field(default_factory=dict)   # confirmed 时的 user_data
    cookies: Dict[str, str] = field(default_factory=dict)
    created_at: float = field(default_factory=time.time)

    def public(self) -> Dict[str, Any]:
        """给 UI 的快照。**不含** token / cookie 等凭据。"""
        return {
            "status": self.status,
            "message": self.message,
            "error_code": self.error_code,
            "description": self.description,
            "risk_hits": self.risk_hits,
            "qr_png_b64": self.qr_png_b64,
            "qr_index_url": self.qr_index_url,
            "expire_at": self.expire_at,
            "expired": self.is_expired(),
            "scan_device": self.scan_device,
            "scan_avatar": self.scan_avatar,
            "user": {
                k: self.user.get(k)
                for k in ("user_id", "user_id_str", "screen_name", "avatar_url",
                          "mobile", "sec_uid")
                if self.user.get(k)
            },
            "has_cookies": bool(self.cookies),
            "cookie_count": len(self.cookies),
            "age": round(time.time() - self.created_at, 1),
        }

    def is_expired(self) -> bool:
        return bool(self.expire_at) and time.time() >= self.expire_at


# --------------------------------------------------------------------------
# 客户端
# --------------------------------------------------------------------------
class QRClient:
    """扫码登录协议客户端 (纯后端)。

    ⚠ ``check_qrconnect`` 在多数 IP 环境下会被 4031 风控拦住。
    实测通过的路径见 :mod:`console.auth_qr_browser` (借真实浏览器发请求)。
    """

    def __init__(self, fp: str = "", verify_fp: str = "",
                 timeout: float = 20.0, source: str = "web"):
        self.fp = fp or verify_fp
        self.verify_fp = verify_fp or fp
        self.timeout = timeout
        self.source = (source or "web").lower()
        self._c: Optional[httpx.AsyncClient] = None

    async def __aenter__(self) -> "QRClient":
        self._c = httpx.AsyncClient(
            timeout=self.timeout, headers=HEADERS,
            follow_redirects=False, trust_env=False,   # 绕过系统代理
        )
        return self

    async def __aexit__(self, *exc) -> None:
        if self._c is not None:
            await self._c.aclose()
            self._c = None

    def _base_q(self) -> Dict[str, str]:
        q = dict(SDK_VER)
        q.update({
            "is_from_ttaccountsdk": "1",
            "aid": APP_ID,
            "language": "zh",
            "account_app_language": "zh-CN",
            "next": NEXT_URL,
            "device_platform": "web_app",
        })
        if self.source == "pc":
            # 尝试让 passport 下发 PC/IM 作用域会话，而不是 Web 会话。
            q["account_sdk_source"] = "pc"
            q["device_platform"] = "pc"
            q.pop("account_sdk_source_info", None)
        if self.fp:
            q["fp"] = self.fp
            q["verifyFp"] = self.verify_fp or self.fp
        return q

    # ------------------------------------------------------------------ 出码
    async def fetch_qrcode(self) -> QRSession:
        """GET /passport/web/get_qrcode/ —— **免签, 实测可直接调通**。"""
        if self._c is None:
            raise QRError("客户端未初始化, 请用 async with")
        q = self._base_q()
        q["need_short_url"] = "true"
        q["need_logo"] = "false"
        q["is_new_login"] = "1"
        q["is_from_iesaccountsaas"] = "1"
        r = await self._c.get(GET_QRCODE, params=q)
        try:
            j = r.json()
        except Exception:
            raise QRError("get_qrcode 返回非 JSON (HTTP %s): %s"
                          % (r.status_code, r.text[:200]))
        d = j.get("data") or {}
        ec = d.get("error_code", 0)
        if j.get("message") != "success" or ec != 0:
            raise QRError("get_qrcode 失败: message=%s error_code=%s %s"
                          % (j.get("message"), ec, d.get("description") or ""))
        png = d.get("qrcode") or ""
        if not png:
            raise QRError("get_qrcode 未返回二维码 (qrcode 为空)")
        if not png.startswith("data:"):
            png = "data:image/png;base64," + png
        return QRSession(
            token=str(d.get("token") or ""),
            qr_png_b64=png,
            qr_index_url=str(d.get("qrcode_index_url") or ""),
            expire_at=int(d.get("expire_time") or 0),
            status="new",
            message="等待扫码",
            cookies=_jar_to_dict(r),
        )

    # ------------------------------------------------------------------ 轮询
    async def check(self, token: str) -> Dict[str, Any]:
        """POST /passport/web/check_qrconnect/ —— **会被风控拦 (4031)**。"""
        if self._c is None:
            raise QRError("客户端未初始化, 请用 async with")
        q = self._base_q()
        form = {
            "need_logo": "false",
            "is_frontier": "true",
            "token": token,
            "is_new_login": "1",
            "next": NEXT_URL,
            "need_short_url": "true",
        }
        r = await self._c.post(CHECK_QRCONNECT, params=q, data=form)
        try:
            j = r.json()
        except Exception:
            raise QRError("check_qrconnect 返回非 JSON (HTTP %s): %s"
                          % (r.status_code, r.text[:200]))
        return j

    async def poll(self, session: QRSession,
                   interval: float = 5.0,
                   timeout: float = 180.0,
                   risk_streak_max: int = 8,
                   on_update: Optional[Callable[[Dict[str, Any]], None]] = None
                   ) -> QRSession:
        """阻塞轮询到终态 (confirmed / expired / 持续风控)。

        ⚠ 4031 是**间歇性**的 (实测同一 token 连发 6 次会出现
        success,success,success,4031,4031,success), 所以要容忍重试,
        只有连续 ``risk_streak_max`` 次全被拦才判定失败。

        :param on_update: 每轮结束后回调 ``session.public()``。
            ⚠ **必须有它** —— 否则调用方只在 :meth:`poll` **返回后**才拿到快照,
            轮询期间快照是陈旧的 (``age`` 恒为 0, 前端「等太久」诊断永远不触发,
            用户看到的就是「一直停在等待扫码」)。``console.auth_qr_browser``
            的同类实现也踩过这个坑。
        """
        emit = on_update or (lambda s: None)
        deadline = time.time() + timeout
        streak = 0
        while time.time() < deadline:
            if session.is_expired():
                session.status = "expired"
                session.message = "二维码已过期"
                emit(session.public())
                return session
            try:
                j = await self.check(session.token)
            except Exception:
                streak += 1
                session.risk_hits += 1
                if streak >= risk_streak_max:
                    session.status = "error"
                    session.message = "连续 %d 次请求失败" % streak
                    emit(session.public())
                    return session
                session.message = "请求异常, 重试中 (%d/%d)" % (
                    streak, risk_streak_max)
                emit(session.public())
                await asyncio.sleep(interval)
                continue
            d = j.get("data") or {}
            ec = int(d.get("error_code") or 0)
            if ec == RISK_BLOCKED:
                streak += 1
                session.risk_hits += 1
                if streak >= risk_streak_max:
                    session.status = "error"
                    session.error_code = ec
                    session.description = str(d.get("description") or "")
                    session.message = "连续 %d 次被风控拦截 (4031)" % streak
                    emit(session.public())
                    raise RiskBlocked(
                        "check_qrconnect 连续 %d 次被风控拦截: %s\n"
                        "纯后端直连不可用, 请改用浏览器辅助模式 "
                        "(console.auth_qr_browser)。"
                        % (streak, session.description))
                session.message = "被风控拦截, 重试中 (%d/%d)" % (
                    streak, risk_streak_max)
                emit(session.public())
                await asyncio.sleep(interval)
                continue
            if ec != 0:
                session.status = "error"
                session.error_code = ec
                session.description = str(d.get("description") or "")
                session.message = str(j.get("message") or "error")
                emit(session.public())
                return session
            streak = 0                        # 成功一次就清零
            st = str(d.get("status") or "")
            session.status = st
            dev = d.get("scan_device_info") or {}
            su = d.get("scan_user_info") or {}
            if dev.get("scan_device_display_name"):
                session.scan_device = str(dev["scan_device_display_name"])
            if su.get("avatar_url"):
                session.scan_avatar = str(su["avatar_url"])
            if st == "confirmed":
                ud = d.get("user_data") or {}
                session.user = dict(ud)
                session.message = "登录成功"
                emit(session.public())
                return session
            session.message = {
                "new": "等待扫码",
                "scanned": "已扫码, 请在手机上确认",
            }.get(st, st or "等待中")
            emit(session.public())
            await asyncio.sleep(interval)
        session.status = "expired"
        session.message = "轮询超时"
        emit(session.public())
        return session


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------
def _jar_to_dict(resp: Optional[httpx.Response]) -> Dict[str, str]:
    """把 httpx 响应的 cookie jar 拍平成 dict。"""
    out: Dict[str, str] = {}
    if resp is None:
        return out
    try:
        for ck in resp.cookies.jar:
            out[ck.name] = ck.value or ""
    except Exception:
        pass
    return out


def parse_qr_png(data_url: str) -> bytes:
    """把 ``data:image/png;base64,…`` 解成 PNG 字节 (供落盘 / 二维码库用)。"""
    raw = data_url.split(",", 1)[1] if "," in data_url else data_url
    return base64.b64decode(raw)


# --------------------------------------------------------------------------
# 会话注册表 (进程内内存态)
# --------------------------------------------------------------------------
_SESSIONS: Dict[str, QRSession] = {}
_MAX_SESSIONS = 32


def put_session(key: str, s: QRSession) -> None:
    # 顺手清掉超量的老会话, 免得无限增长
    if len(_SESSIONS) >= _MAX_SESSIONS:
        for k in sorted(_SESSIONS, key=lambda x: _SESSIONS[x].created_at)[:8]:
            _SESSIONS.pop(k, None)
    _SESSIONS[key] = s


def get_session(key: str) -> Optional[QRSession]:
    return _SESSIONS.get(key)


def drop_session(key: str) -> None:
    _SESSIONS.pop(key, None)


def list_sessions() -> List[Dict[str, Any]]:
    return [{"key": k, **v.public()} for k, v in _SESSIONS.items()]