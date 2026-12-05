# -*- coding: utf-8 -*-
"""DeepSeek 网页端登录服务(账号密码 / 短信验证码 / 微信扫码)。

基于《登录方法.har》逆向:
  - 认证方式: Authorization: Bearer <token>(token 由登录接口返回)
  - 短信: create_guest_challenge(PoW) -> create_sms_verification_code -> login_by_mobile_sms
  - 数美验证码: WebUI 浏览器端加载官方 SDK 完成, 后端仅接收 rid 并重试
  - 微信: qrconnect 二维码 + lp 轮询 + wechat/callback + oauth/get_token
  - 登录 PoW: /api/v0/users/create_guest_challenge (与对话 PoW 同算法/格式)
"""
from __future__ import annotations

import base64
import json
import os
import re
import threading
import time
import uuid
from typing import Any, Optional

import httpx

from .pow import get_solver

BASE_URL = "https://chat.deepseek.com"
SIGN_IN_URL = BASE_URL + "/sign_in"
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/151.0.0.0 Safari/537.36 Edg/151.0.0.0"
)
CLIENT_VERSION = "2.3.0"

# 数美 organization (来自 HAR, DeepSeek 生产环境)
SHUMEI_ORGANIZATION = "P9usCUBauxft8eAmUXaZ"
SHUMEI_REGION = "CN"

# 微信 appid (DeepSeek 生产环境)
WECHAT_APPID = "wx932d4fdaf46d5611"
WECHAT_REDIRECT_URI = BASE_URL + "/api/v0/users/oauth/wechat/callback"


class LoginError(Exception):
    def __init__(self, message: str, code: int = 0, need_captcha: bool = False,
                 detail: dict | None = None):
        super().__init__(message)
        self.code = code
        self.need_captcha = need_captcha
        self.detail = detail or {}


def gen_device_id() -> str:
    """生成 65 字节随机 device_id(与前端 fp SDK 输出同格式)。"""
    return base64.b64encode(os.urandom(65)).decode()


class LoginService:
    def __init__(self, timeout: float = 30.0):
        self._client = httpx.Client(timeout=httpx.Timeout(timeout, connect=15.0),
                                    follow_redirects=True)
        # 微信扫码会话: uuid -> (httpx.Client, created_at)(带 TTL, 防无限增长)
        self._wx_clients: dict[str, tuple[httpx.Client, float]] = {}
        self._wx_lock = threading.Lock()
        self._pow_lock = threading.Lock()
        self._pow_cache: dict[str, dict] = {}
        self._wx_ttl = 600.0          # 扫码会话 10 分钟有效
        self._wx_last_clean = 0.0

    # ------------------------------------------------------------ 基础
    def _headers(self, referer: str = SIGN_IN_URL) -> dict[str, str]:
        return {
            "accept": "*/*",
            "accept-language": "zh-CN,zh;q=0.9,en-US;q=0.8,en;q=0.7,en-GB;q=0.6",
            "content-type": "application/json",
            "origin": BASE_URL,
            "referer": referer,
            "user-agent": USER_AGENT,
            "x-client-version": CLIENT_VERSION,
            "x-client-platform": "web",
            "x-client-locale": "zh_CN",
        }

    def _post_json(self, path: str, payload: dict, extra_headers: Optional[dict] = None) -> dict:
        h = self._headers()
        if extra_headers:
            h.update(extra_headers)
        resp = self._client.post(BASE_URL + path, headers=h, json=payload)
        if resp.status_code != 200:
            # 修复: LoginError 构造器第二参是 code(原写 status_code=... 会 TypeError)
            raise LoginError(f"HTTP {resp.status_code}", code=resp.status_code)
        try:
            data = resp.json()
        except Exception:
            raise LoginError("响应非 JSON", code=resp.status_code)
        if not isinstance(data, dict):
            raise LoginError("响应结构异常", code=resp.status_code)
        return data

    # ------------------------------------------------------------ PoW(guest challenge)
    def _get_challenge(self, target_path: str) -> dict:
        with self._pow_lock:
            cached = self._pow_cache.get(target_path)
            if cached and cached.get("expire_at", 0) - time.time() * 1000 > 60_000:
                return cached
        data = self._post_json("/api/v0/users/create_guest_challenge",
                               {"target_path": target_path})
        ch = data.get("data", {}).get("biz_data", {}).get("guest_challenge")
        if not ch:
            ch = data.get("data", {}).get("biz_data", {}).get("challenge")
        if not ch:
            raise LoginError("guest challenge 响应缺少 challenge", code=data.get("code", -1))
        with self._pow_lock:
            self._pow_cache[target_path] = ch
        return ch

    def _pow_headers(self, target_path: str) -> dict[str, str]:
        """登录 PoW 头: x-ds-guest-pow-response = base64({"salt", "answer"})。

        (登录方法.har 确认: 登录接口用 guest PoW 头, 与对话的 x-ds-pow-response 不同)
        """
        ch = self._get_challenge(target_path)
        solver = get_solver()
        answer = solver.solve(
            ch["challenge"], ch["salt"], ch["expire_at"],
            difficulty=ch.get("difficulty", 20),
        )
        payload = {"salt": ch["salt"], "answer": answer}
        header = base64.b64encode(
            json.dumps(payload, separators=(",", ":")).encode()).decode()
        return {"x-ds-guest-pow-response": header}

    # ------------------------------------------------------------ 手机短信
    def send_sms(self, mobile: str, area_code: str = "+86", device_id: str = "",
                 shumei_rid: Optional[str] = None, locale: str = "zh_CN",
                 scenario: str = "login") -> dict:
        """发送短信验证码。需要验证码时返回 need_captcha=True(带 rid 重试)。"""
        headers = self._pow_headers("/api/v0/users/create_sms_verification_code")
        payload = {
            "locale": locale,
            "turnstile_token": "",
            "device_id": device_id or gen_device_id(),
            "scenario": scenario,
            "mobile_number": mobile,
            "area_code": area_code,
        }
        if shumei_rid:
            # 数美验证通过后的 rid(与登录方法.har 一致: shumei_verification.region + rid)
            payload["shumei_verification"] = {"region": SHUMEI_REGION, "rid": shumei_rid}
        data = self._post_json("/api/v0/users/create_sms_verification_code",
                               payload, extra_headers=headers)
        code = data.get("data", {}).get("biz_code")
        biz_msg = data.get("data", {}).get("biz_msg", "")
        need_cap = code in (2, "RECAPTCHA_VERIFY_FAILED") or (
            isinstance(biz_msg, str) and "验证" in biz_msg and "频" not in biz_msg)
        if need_cap:
            if shumei_rid:
                # 已带验证码仍失败: rid 无效/过期/风控 -> 需要重新验证
                raise LoginError("验证码未通过或已过期, 请重新完成验证", code=2,
                                 need_captcha=True)
            # 首次发送: 需要数美验证码
            raise LoginError("需要完成人机验证", code=2, need_captcha=True)
        if code not in (0, None):
            raise LoginError(biz_msg or f"发送失败 code={code}", code=code or -1)
        send_window = (data.get("data", {}).get("biz_data") or {}).get("send_window_secs")
        return {"send_window_secs": send_window}

    def login_by_sms(self, mobile: str, sms_code: str, area_code: str = "+86",
                     device_id: str = "", locale: str = "zh_CN") -> dict:
        """短信验证码登录, 返回 {token, user}。"""
        headers = self._pow_headers("/api/v0/users/login_by_mobile_sms")
        payload = {
            "region": SHUMEI_REGION,
            "locale": locale,
            "mobile_number": mobile,
            "area_code": area_code,
            "sms_verification_code": sms_code,
            "device_id": device_id or gen_device_id(),
            "os": "web",
        }
        data = self._post_json("/api/v0/users/login_by_mobile_sms", payload,
                               extra_headers=headers)
        code = data.get("data", {}).get("biz_code")
        if code not in (0, None):
            msg = data.get("data", {}).get("biz_msg", "")
            raise LoginError(msg or f"登录失败 code={code}", code=code or -1)
        biz = data.get("data", {}).get("biz_data") or {}
        user = biz.get("user") or {}
        token = biz.get("token") or user.get("token") or ""
        return {"token": token, "user": user}

    # ------------------------------------------------------------ 账号密码
    def login_by_password(self, mobile: str, password: str, area_code: str = "+86",
                          device_id: str = "", shumei_rid: Optional[str] = None) -> dict:
        """账号密码登录(手机号+密码), 返回 {token, user}。"""
        payload = {
            "email": "",
            "mobile": mobile,
            "password": password,
            "area_code": area_code,
            "device_id": device_id or gen_device_id(),
            "os": "web",
        }
        if shumei_rid:
            payload["shumei_verification"] = {"region": SHUMEI_REGION, "rid": shumei_rid}
        data = self._post_json("/api/v0/users/login", payload)
        code = data.get("data", {}).get("biz_code")
        if code not in (0, None):
            msg = data.get("data", {}).get("biz_msg", "")
            need_cap = code in (2, "RECAPTCHA_VERIFY_FAILED") or "验证" in msg
            raise LoginError(msg or f"登录失败 code={code}", code=code or -1,
                             need_captcha=need_cap)
        biz = data.get("data", {}).get("biz_data") or {}
        user = biz.get("user") or {}
        token = biz.get("token") or user.get("token") or ""
        return {"token": token, "user": user}

    # ------------------------------------------------------------ 微信扫码
    def wechat_start(self) -> dict:
        """创建微信扫码会话, 返回 {uuid, session_id}。"""
        client = httpx.Client(timeout=httpx.Timeout(30, connect=15.0),
                              follow_redirects=True, headers={
                                  "user-agent": USER_AGENT,
                                  "accept": "text/html,application/xhtml+xml,*/*;q=0.8",
                              })
        url = ("https://open.weixin.qq.com/connect/qrconnect"
               f"?appid={WECHAT_APPID}&scope=snsapi_login"
               f"&redirect_uri={httpx.URL(WECHAT_REDIRECT_URI)}&state="
               "&login_type=jssdk&self_redirect=false&styletype=&sizetype="
               "&bgcolor=&rst=&style=black")
        try:
            resp = client.get(url)
            html = resp.text
        except Exception as e:
            client.close()
            raise LoginError(f"微信二维码获取失败: {e}")
        m = re.search(r'G\s*=\s*"([0-9a-zA-Z_-]{10,})"', html)
        if not m:
            m = re.search(r'"uuid"\s*:\s*"([^"]+)"', html)
        if not m:
            client.close()
            raise LoginError("微信二维码页面未找到 uuid")
        uuid_val = m.group(1)
        sid = uuid.uuid4().hex
        with self._wx_lock:
            self._cleanup_wx_clients()
            self._wx_clients[sid] = (client, time.time())
        return {"uuid": uuid_val, "session_id": sid}

    def wechat_qrcode_bytes(self, session_id: str, uuid_val: str) -> bytes:
        client = self._get_wx_client(session_id)
        resp = client.get(f"https://open.weixin.qq.com/connect/qrcode/{uuid_val}")
        if resp.status_code != 200:
            raise LoginError(f"二维码图片获取失败 HTTP {resp.status_code}")
        return resp.content

    def wechat_poll(self, session_id: str, uuid_val: str) -> dict:
        """轮询扫码状态。返回 {status: waiting|scanned|ok, code?}"""
        client = self._get_wx_client(session_id)
        try:
            resp = client.get(f"https://lp.open.weixin.qq.com/connect/l/qrconnect?uuid={uuid_val}")
            text = resp.text
        except Exception as e:
            raise LoginError(f"轮询失败: {e}")
        # 响应形如: window.wx_errcode=405; window.wx_code=''; window.wx_redirect='...';
        code_m = re.search(r"window\.wx_code\s*=\s*'([^']*)'", text)
        err_m = re.search(r"window\.wx_errcode\s*=\s*(\d+)", text)
        code = code_m.group(1) if code_m else ""
        errcode = int(err_m.group(1)) if err_m else -1
        # 405=等待扫码, 404=二维码过期, 408=已扫码待确认, 0=成功
        if code:
            return {"status": "ok", "code": code}
        if errcode in (405, 404, 408):
            return {"status": "scanned" if errcode == 408 else "waiting",
                    "errcode": errcode}
        return {"status": "waiting", "errcode": errcode}

    def wechat_complete(self, session_id: str, code: str) -> dict:
        """用授权 code 换取 token。"""
        client = self._get_wx_client(session_id)
        # 1. callback: 302 -> /authorized?provider=WECHAT&nonce=xxx
        cb_url = (BASE_URL + "/api/v0/users/oauth/wechat/callback"
                  f"?code={code}&state=")
        resp = client.get(cb_url, follow_redirects=False)
        nonce = ""
        if resp.status_code in (301, 302, 303, 307, 308):
            loc = resp.headers.get("location", "")
            m = re.search(r"nonce=([0-9a-fA-F]+)", loc)
            if m:
                nonce = m.group(1)
        if not nonce:
            # 跟随跳转再取
            resp2 = client.get(cb_url)
            m = re.search(r"nonce=([0-9a-fA-F]+)", resp2.url.path + "?" + resp2.url.query)
            if m:
                nonce = m.group(1)
        if not nonce:
            raise LoginError("微信回调未获得 nonce")
        # 2. get_token
        payload = {"nonce": nonce, "provider": "WECHAT"}
        resp = client.post(BASE_URL + "/api/v0/users/oauth/get_token",
                           headers=self._headers(BASE_URL + "/authorized?provider=WECHAT"),
                           json=payload)
        if resp.status_code != 200:
            raise LoginError(f"get_token HTTP {resp.status_code}")
        data = resp.json()
        biz = data.get("data", {}).get("biz_data") or {}
        token = biz.get("token") or ""
        user = biz.get("user") or {}
        if not token:
            raise LoginError("get_token 未返回 token", code=data.get("code", -1))
        return {"token": token, "user": user}

    def _get_wx_client(self, session_id: str) -> httpx.Client:
        now = time.time()
        with self._wx_lock:
            self._cleanup_wx_clients(now)
            item = self._wx_clients.get(session_id)
            if item is None:
                raise LoginError("微信扫码会话不存在或已过期")
            client, created = item
            if now - created > self._wx_ttl:
                self._wx_clients.pop(session_id, None)
                raise LoginError("微信扫码会话已过期, 请重新扫码")
            return client

    def _cleanup_wx_clients(self, now: float | None = None):
        """清理过期微信扫码会话(防内存无限增长)。需在 _wx_lock 内调用。"""
        now = now if now is not None else time.time()
        if now - self._wx_last_clean < 60:
            return
        self._wx_last_clean = now
        expired = [sid for sid, (_, created) in self._wx_clients.items()
                   if now - created > self._wx_ttl]
        for sid in expired:
            try:
                self._wx_clients[sid][0].close()
            except Exception:
                pass
            self._wx_clients.pop(sid, None)

    def wechat_close(self, session_id: str):
        with self._wx_lock:
            entry = self._wx_clients.pop(session_id, None)
        if entry:
            try:
                entry[0].close()
            except Exception:
                pass

    # ------------------------------------------------------------ 用户信息
    def current_user(self, token: str) -> dict:
        resp = self._client.get(BASE_URL + "/api/v0/users/current",
                                headers={**self._headers(), "authorization": f"Bearer {token}"})
        if resp.status_code != 200:
            raise LoginError(f"HTTP {resp.status_code}")
        data = resp.json()
        return data.get("data", {}).get("biz_data") or {}

    def close(self):
        try:
            self._client.close()
        except Exception:
            pass
        with self._wx_lock:
            entries = list(self._wx_clients.values())
            self._wx_clients.clear()
        for c, _created in entries:
            try:
                c.close()
            except Exception:
                pass


# 说明: 原项目的 token.txt 存取已移除。登录成功后 token 由调用方写入
# LLMRegistry 的 credential(SecretBox 加密落库), 不再额外维护明文/密文文件。


# 全局单例
_service: LoginService | None = None
_service_lock = threading.Lock()


def get_login_service() -> LoginService:
    global _service
    with _service_lock:
        if _service is None:
            _service = LoginService()
        return _service
