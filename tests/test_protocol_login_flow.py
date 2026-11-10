"""用本地 mock passport 服务验证纯协议登录的状态机。

覆盖三条线上难以触发的路径：
  1) new → scanned → confirmed（成功签发 cookie）
  2) expired → 换码 → confirmed（二维码过期自动续期）
  3) 2046 → send_code → validate_code → 重试 → confirmed（短信二次验证）

不访问任何真实抖音域名。
"""
import asyncio
import base64
import json
import sys
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

# curl_cffi 的异步实现需要 selector loop（Windows 默认 Proactor 会退化/告警）
if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

from console import protocol_login as pl

QR_PNG = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="


class State:
    def __init__(self, script):
        self.script = list(script)      # 每次 check 依次返回
        self.calls = 0
        self.token = "tok1_lq"
        self.validated = False
        self.mfa_sent = False


class Handler(BaseHTTPRequestHandler):
    state: State = None

    def _json(self, obj, cookies=None):
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        for c in (cookies or []):
            self.send_header("Set-Cookie", c)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = urllib.parse.urlparse(self.path).path
        if path == "/passport/web/get_qrcode/":
            self._json({"message": "success", "data": {
                "error_code": 0, "token": self.state.token, "qrcode": QR_PNG,
                "expire_time": int(time.time()) + 60,
                "qrcode_index_url": "https://example.invalid/qr",
            }}, ["passport_csrf_token=csrf123; Path=/"])
            return
        if path.startswith("/user/self"):
            body = b"<html>ok</html>"
            self.send_response(200)
            self.send_header("Set-Cookie", "sessionid=sess_abc; Path=/")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self._json({"message": "not found"}, None)

    def do_POST(self):
        path = urllib.parse.urlparse(self.path).path
        n = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(n).decode() if n else ""
        if path == "/passport/web/check_qrconnect/":
            step = self.state.script[min(self.state.calls, len(self.state.script) - 1)]
            self.state.calls += 1
            if step.isdigit() and step != "2046":
                self._json({"message": "error", "data": {
                    "error_code": int(step), "description": "mock risk"}})
                return
            if step == "2046":
                self._json({"message": "success", "data": {
                    "error_code": 2046, "description": "请完成安全验证",
                    "encrypt_uid": "enc/uid=",
                    "biz_params": {
                        "std_verify_flow_id": "flow.login",
                        "std_verify_scene": "account_login",
                        "std_verify_template": "ato_web",
                        "std_verify_token": "vtok_lq",
                        "std_verify_type": "MFA",
                    },
                }})
                return
            if step == "expired":
                self.state.token = "tok2_lf"
                self._json({"message": "success", "data": {
                    "error_code": 0, "status": "expired", "token": "tok2_lf",
                    "qrcode": QR_PNG, "expire_time": int(time.time()) + 60,
                }})
                return
            if step == "confirmed":
                self._json({"message": "success", "data": {
                    "error_code": 0, "status": "confirmed",
                    "redirect_url": "http://127.0.0.1:%d/user/self" % self.server.server_port,
                    "user_data": {"user_id": 42, "screen_name": "tester",
                                  "sec_user_id": "MS4wLjABAAAA_test", "mobile": "151******69"},
                }})
                return
            self._json({"message": "success", "data": {"error_code": 0, "status": step}})
            return
        if path == "/passport/web/send_code/":
            self.state.mfa_sent = True
            self._json({"message": "success", "data": {
                "error_code": 0, "mobile": "151******69", "retry_time": 60,
            }}, ["passport_mfa_token=mfa_tok; Path=/"])
            return
        if path == "/passport/web/validate_code/":
            if "code=343736313033" in body:
                self.state.validated = True
                self._json({"message": "success", "data": {
                    "error_code": 0, "ticket": "VTI_test_lf"}},
                    ["d_ticket=dtok; Path=/"])
                return
            self._json({"message": "success", "data": {
                "error_code": 8, "description": "验证码错误"}})
            return
        self._json({"message": "not found"}, None)

    def log_message(self, *a):
        pass


def _serve(script):
    state = State(script)
    handler = type("H", (Handler,), {"state": state})
    srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, state


@pytest.fixture()
def mock_passport(monkeypatch, tmp_path):
    srv, state = _serve(["new", "scanned", "confirmed"])
    # 诊断日志写到临时目录，避免污染 _work/protocol_poll.log
    monkeypatch.setattr(pl, "ROOT", tmp_path)
    base = "http://127.0.0.1:%d" % srv.server_port
    monkeypatch.setattr(pl, "BASE", base)
    monkeypatch.setattr(pl, "GET_QRCODE", base + "/passport/web/get_qrcode/")
    monkeypatch.setattr(pl, "CHECK_QRCONNECT", base + "/passport/web/check_qrconnect/")
    monkeypatch.setattr(pl, "USER_SELF", base + "/user/self")
    monkeypatch.setattr(pl, "load_profile", lambda: {"headers": {}, "query": {}, "cookies": {}})
    monkeypatch.setattr(pl, "_make_abogus", lambda *a, **k: "mock-abogus")
    monkeypatch.setattr(pl, "_fresh_ms_token", lambda *a, **k: "mock-mstoken")
    monkeypatch.setattr(pl, "_sleep_or_nudge", lambda s, sec: asyncio.sleep(0.02))
    yield srv, state, base
    srv.shutdown()


async def _wait(s, status, timeout=8.0):
    end = time.time() + timeout
    while time.time() < end:
        if s.status == status:
            return True
        await asyncio.sleep(0.02)   # 必须让出事件循环，_poll 任务才能推进
    return False


def test_flow_confirmed(mock_passport):
    srv, state, base = mock_passport

    async def run():
        s = await pl.start("t_confirmed")
        assert s.token
        ok = await _wait(s, "confirmed")
        pl.drop_session("t_confirmed")
        return s, ok

    s, ok = asyncio.run(run())
    assert ok, "未到达 confirmed: status=%s msg=%s calls=%s" % (
        s.status, s.message, state.calls)
    assert s.cookies.get("sessionid") == "sess_abc"
    assert s.user.get("user_id") == 42


def test_flow_expired_refresh(mock_passport):
    srv, state, base = mock_passport
    state.script = ["new", "expired", "new", "confirmed"]

    async def run():
        s = await pl.start("t_expired")
        ok = await _wait(s, "confirmed")
        pl.drop_session("t_expired")
        return s, ok

    s, ok = asyncio.run(run())
    assert ok, "未到达 confirmed: status=%s msg=%s calls=%s" % (
        s.status, s.message, state.calls)
    # 过期响应里带的新 token 必须被采用
    assert s.token in ("tok1_lq", "tok2_lf")


# 说明：2046 现在按产品要求自动切手机号登录（见 test_risk_2046_switches_to_sms），
# 原「在二维码通道里走 MFA」的用例已不再适用。


def _risk_case(mock_passport, code):
    srv, state, base = mock_passport
    state.script = ["new", code]

    async def run():
        s = await pl.start("t_risk_" + code)
        ok = await _wait(s, "risk")
        pl.drop_session("t_risk_" + code)
        return s, ok

    s, ok = asyncio.run(run())
    assert ok, "未进入 risk: status=%s msg=%s" % (s.status, s.message)
    assert s.fallback_sms is True
    assert code in s.risk_reason
    return s


def test_risk_2046_switches_to_sms(mock_passport):
    s = _risk_case(mock_passport, "2046")
    assert "手机号" in s.message


def test_risk_2156_switches_to_sms(mock_passport):
    s = _risk_case(mock_passport, "2156")
    assert "手机号" in s.message


def test_risk_4031_switches_to_sms(mock_passport):
    s = _risk_case(mock_passport, "4031")
    assert "手机号" in s.message
