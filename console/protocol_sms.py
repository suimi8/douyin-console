"""桌面客户端同款「手机号 + 短信验证码」登录协议（含 2046 二次验证）。

抓包依据（2026-10-22，E:\\douyin 8.7.0 经 mitmproxy）：
  POST /passport/web/send_code/   body: is6Digits=1&mix_mode=1&mobile=<XOR5>&type=3731&fixed_mix_mode=1
  POST /passport/web/sms_login/   body: service=https://www.douyin.com&mix_mode=1&mobile=<XOR5>&code=<XOR5>&fixed_mix_mode=1
  type=3731 即 XOR5hex("24")；2046 时服务端返回 sms_code_key / std_verify_* 走验证闭环。

敏感接口必须走「页面证明」通道（TicketGuard 由官方 JS 现场计算），否则 2156。
"""
from __future__ import annotations

import asyncio
import time
import urllib.parse
import uuid
from typing import Any, Dict, Tuple

from .passport_qr import NEXT_URL
from . import protocol_login as pl


def xor5(text: str) -> str:
    return "".join(format(b ^ 5, "x") for b in str(text).encode("utf-8"))


def unxor5(hexstr: str) -> str:
    return bytes(b ^ 5 for b in bytes.fromhex(hexstr)).decode("utf-8", "ignore")


SMS_TYPE_LOGIN = xor5("24")   # 3731

# 抓包得到的 PC 客户端标识（用于伪装成 PC 端登录）
PC_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
         "douyin/8.7.0 Chrome/136.0.7103.59 Electron/36.4.0-rs.33.release.pgo.0 "
         "TTElectron/36.4.0-rs.33.release.pgo.0 Safari/537.36 awemePcClient/8.7.0 "
         "buildId/495279540 osName/Windows")
PC_HEADERS = {
    "x-aweme-clientversion": "8.7.0",
    "x-aweme-devicemanufacturer": "LENOVO",
    "x-aweme-devicemodel": "82RF",
    "x-aweme-devicename": "1e59702a88d7ed792430282244a38ce9",
    "x-aweme-deviceos": "Windows 11",
    "x-aweme-guid": "13fc7324e9ae04cc92912418a4817d75d1520dd963c47d79c5ac97ecebe35bae24cf03de7d0e3ff70477b73d92698a5a",
}


def normalize_mobile(mobile: str) -> str:
    m = "".join(ch for ch in str(mobile) if ch.isdigit())
    if m.startswith("86") and len(m) == 13:
        m = m[2:]
    return "+86 " + m


def start(key: str, mode: str = "pc_full") -> pl.ProtocolSession:
    profile = pl.load_profile()
    s = pl.ProtocolSession(key=key)
    s.biz_trace_id = uuid.uuid4().hex[:8]
    s.ms_token = pl._fresh_ms_token(pl._unq((profile.get("query") or {}).get("msToken") or ""))
    try:
        s.mode = mode          # web / pc_ua / pc_full
    except Exception:
        pass
    pl.put_session(s)
    # 后台预热无头页面，避免用户点「发送验证码」时等 15s 超时
    try:
        import threading
        from .attested_page import get_page
        threading.Thread(target=get_page().warmup, daemon=True).start()
    except Exception:
        pass
    return s


def _log_mfa(tag: str, path: str, form: Dict[str, str], ec: int, d: Dict[str, Any]) -> None:
    try:
        import json as _json
        import time as _time
        from pathlib import Path as _P
        row = {"t": _time.strftime("%H:%M:%S"), "tag": tag, "path": path,
               "form": {k: (v if len(str(v)) < 200 else str(v)[:200]) for k, v in form.items()},
               "ec": ec,
               "desc": str(d.get("description") or ""),
               "data_keys": sorted(d.keys()),
               "biz": d.get("biz_params") or {},
               "common": d.get("common_params") or {}}
        with open(_P(__file__).resolve().parent.parent / "_work" / "sms_mfa.log", "a", encoding="utf-8") as f:
            f.write(_json.dumps(row, ensure_ascii=False) + "\n")
    except Exception:
        pass


async def _post(key: str, path: str, form: Dict[str, str]) -> Tuple[int, Dict[str, Any]]:
    """返回 (error_code, data)。敏感接口优先走页面证明通道。"""
    s = pl.get_session(key)
    if not s:
        raise pl.ProtocolError("会话不存在")
    profile = pl.load_profile()
    q = pl._base_query(profile, s)
    pl._refresh_dynamic(q)
    headers = dict(profile.get("headers") or {})
    headers["Content-Type"] = "application/x-www-form-urlencoded"
    headers["x-tt-passport-aid-sign"] = pl._aid_sign(q["ts"], path)
    headers["x-tt-passport-trace-id"] = s.biz_trace_id
    csrf = (s.cookies or {}).get("passport_csrf_token") or headers.get("x-tt-passport-csrf-token")
    if csrf:
        headers["x-tt-passport-csrf-token"] = csrf
    headers["Cookie"] = pl._cookie_header(s, profile)
    pl._sign_params(q, form)

    # ---- 页面证明通道 ----
    attested_err = ""
    try:
        from .attested_page import get_page
        page = get_page()
        if not page.is_ready():
            # 页面未预热：等一小段时间给后台 warmup 线程（sms/start 已触发）,
            # 还不行就**快速失败**走诊断, 绝不在这里同步拉浏览器（会挂 3-4 分钟）。
            deadline = time.time() + 20.0
            while time.time() < deadline and not page.is_ready():
                await asyncio.sleep(0.5)
        if page.is_ready():
            mode = getattr(s, "mode", "web")
            extra = {}
            if mode in ("pc_ua", "pc_full"):
                await asyncio.to_thread(page.set_ua, PC_UA)
            if mode == "pc_full":
                extra.update(PC_HEADERS)
            # ★ 关键修复：把算好的签名头（aid-sign / csrf / trace / verify-portrait）
            #   一并送出去。之前这里只传 extra，aid-sign 等于白算。
            for _k, _v in headers.items():
                if _k.lower() == "cookie":
                    continue
                extra.setdefault(_k, _v)
            # bd-ticket-guard-*（设备密钥对签名，服务端据此判断"端"）
            try:
                from . import tg_live as _tg
                for _k, _v in (await asyncio.to_thread(_tg.headers_for, path)).items():
                    extra.setdefault(_k, _v)
            except Exception:                       # noqa: BLE001
                pass
            # dtrait：优先用 profile 里抓包得到的 PC dtrait（与 REE key 自洽）
            if mode == "pc_full":
                _dt = str((profile.get("headers") or {}).get("x-tt-session-dtrait") or "")
                if not _dt:
                    try:
                        from . import tg_live as _tg2
                        _dt = await asyncio.to_thread(_tg2.dtrait)
                    except Exception:               # noqa: BLE001
                        _dt = ""
                if _dt:
                    extra["x-tt-session-dtrait"] = _dt
            res = await asyncio.to_thread(page.fetch, path,
                                          urllib.parse.urlencode(q, safe="|"),
                                          urllib.parse.urlencode(form), extra)
            j = res.get("json") or {}
            d = j.get("data") or {}
            ec = int(d.get("error_code") or 0)
            if j.get("message") == "success" or ec:
                _log_mfa("attested", path, form, ec, d)
                return ec, d
            attested_err = "页面通道返回异常形态: message=%s ec=%s" % (
                j.get("message"), ec)
        else:
            attested_err = "页面通道未就绪（预热超时）"
    except Exception as e:                          # noqa: BLE001
        attested_err = "%s: %s" % (type(e).__name__, str(e)[:160])

    # ---- 回退：纯协议（大概率 2156，保留诊断 + 把页面通道失败原因带出去）----
    body_str = urllib.parse.urlencode(form)
    ab = pl._make_abogus(q, body_str, path, headers["Cookie"])
    if ab:
        q["a_bogus"] = ab
    url = pl.BASE + path + "?" + urllib.parse.urlencode(q, safe="|")
    r, fresh = await pl._send("POST", url, headers, body_str.encode())
    s.cookies.update(fresh)
    try:
        j = r.json()
    except Exception:                               # noqa: BLE001
        raise pl.ProtocolError(
            "非 JSON HTTP %s: %s（页面通道: %s）"
            % (r.status_code, r.text[:200], attested_err or "未尝试"))
    d = j.get("data") or {}
    ec = int(d.get("error_code") or 0)
    _log_mfa("direct", path, form, ec, d)
    if ec == 2156 and attested_err:
        # 2156「系统繁忙」的真实含义通常是"设备证明缺失"——把页面通道
        # 为什么没走成一并报出来, 用户/日志才能定位。
        d["_attested_error"] = attested_err
    return ec, d



async def _export_cookies_after_login(s: pl.ProtocolSession) -> Dict[str, str]:
    # PC 客户端发信链的时序 cookie（对照 mitm 22:38:21 成功请求 64 键）
    import time as _time
    _now = str(int(_time.time()))
    s.cookies.setdefault("login_time", _now)
    # ts_sign_id = "ts.2." + 本次会话签发的 ts_sign 前段标识
    try:
        _mfa = getattr(s, "mfa", None) or {}
        _ts_sign = ""
        for _src in (_mfa.get("_tg_sign"),):
            if _src:
                _ts_sign = str(_src)
        if not _ts_sign:
            from . import tg_live as _tg
            _sign = getattr(_tg, "_SIGN", {})
            _ts_sign = str(_sign.get("ts_sign") or "")
        if _ts_sign:
            s.cookies.setdefault("bd_ticket_guard_ts_sign_id", _ts_sign[:24])
    except Exception:
        pass
    """登录成功后让页面落地一次，再导出 cookie（补齐 webid 等）。"""
    profile = pl.load_profile()
    try:
        from .attested_page import get_page
        page = get_page()
        try:
            await asyncio.to_thread(page.goto, "https://www.douyin.com/user/self", 4.0)
        except Exception:
            pass
        # 取 web_id 并写成 webid cookie（页面 JS 就是这么干的）
        try:
            await asyncio.to_thread(page.ensure_webid)
        except Exception:
            pass
        try:
            await asyncio.to_thread(page.goto, "https://www.douyin.com/user/self", 3.0)
        except Exception:
            pass
        page_ck = await asyncio.to_thread(page.cookies)
        return {**pl._profile_cookies(profile), **page_ck}
    except Exception:
        return {**pl._profile_cookies(profile), **s.cookies}

async def send_code(key: str, mobile: str) -> Dict[str, Any]:
    form = {
        "is6Digits": "1",
        "mix_mode": "1",
        "mobile": xor5(normalize_mobile(mobile)),
        "type": SMS_TYPE_LOGIN,
        "fixed_mix_mode": "1",
    }
    ec, d = await _post(key, "/passport/web/send_code/", form)
    if ec != 0:
        _e = pl.ProtocolError(str(d.get("description") or "发送失败"))
        if d.get("_attested_error"):
            _e.args = ({_k: d[_k] for _k in d if _k.startswith("_")},) + _e.args
        raise _e
    return {"ok": True, "mobile": d.get("mobile") or "",
            "mobile_ticket": d.get("mobile_ticket") or "",
            "retry_time": d.get("retry_time") or 60}


async def login(key: str, mobile: str, code: str) -> Dict[str, Any]:
    form = {
        "service": NEXT_URL,
        "mix_mode": "1",
        "mobile": xor5(normalize_mobile(mobile)),
        "code": xor5(str(code).strip()),
        "fixed_mix_mode": "1",
    }
    ec, d = await _post(key, "/passport/web/sms_login/", form)
    s = pl.get_session(key)
    if ec == 2046:
        s.mfa = dict(d)
        s.mfa["_retry_form"] = dict(form)
        s.status = "mfa"
        s.error_code = ec
        s.description = str(d.get("description") or "")
        s.fallback_sms = True
        ways = d.get("verify_ways") or []
        way_names = []
        for w in ways if isinstance(ways, list) else []:
            if isinstance(w, dict):
                way_names.append(str(w.get("verify_way") or w.get("name") or ""))
        only_strong = bool(way_names) and all(
            ("face" in n.lower() or "device" in n.lower() or "scan" in n.lower())
            for n in way_names)
        hint = ("该账号需要人脸验证或原设备扫码，网页端无法完成；"
                "请用抖音 PC 客户端登录后，在「账号」页点「从 PC 客户端导入」"
                if only_strong else
                "需要短信安全验证，请点「发送验证码」")
        return {"ok": False, "need_mfa": True, "error": s.description,
                "verify_ways": way_names, "only_strong_verify": only_strong,
                "hint": hint}
    if ec != 0:
        raise pl.ProtocolError(str(d.get("description") or "登录失败"))
    s.user = dict(d)
    s.status = "confirmed"
    s.cookies = await _export_cookies_after_login(s)
    # 登录响应会下发 bd_ticket_guard_server_data(ticket/ts_sign)，
    # 同一页面实例内 SecureSDK 才可能产出 bd-ticket-guard-client-data，
    # 因此紧接着尝试取 identity token（失败不影响登录）。
    try:
        from . import identity_token as _idt
        _tok, _dev = await _idt.get(key)
        s.id_token = _tok
        try:
            _idt.log("login 后 identity_token: %s" % ("OK" if _tok else "空"))
        except Exception:
            pass
        # ★ 存进账号 sign_material：token 只在登录流程上下文里有效，
        #   必须当场缓存，之后发信直接用（实测过期后端点返回 ec=3）
        if _tok:
            try:
                from .accounts import store as _st
                _acc = _st().get(s.account_id) if getattr(s, "account_id", "") else None
                if _acc is not None:
                    _acc.sign_material["identity_security_token"] = _tok
                    if _dev:
                        _acc.sign_material["identity_security_device_id"] = _dev
                    _st().update(s.account_id,
                                 sign_material=dict(_acc.sign_material))
                    _idt.log("token 已入 sign_material (%d chars)" % len(_tok))
            except Exception as _e2:
                _idt.log("token 入库失败: %s" % _e2)
    except Exception as _e:
        try:
            from . import identity_token as _idt2
            _idt2.log("login 后 identity_token 异常: %s" % _e)
        except Exception:
            pass
    return {"ok": True,
            "user": {k: d.get(k) for k in ("user_id", "screen_name", "sec_user_id", "mobile") if d.get(k)},
            "cookie_count": len(s.cookies), "has_sessionid": "sessionid" in s.cookies}


# ---------------------------------------------------------------- 2046 短信验证
def _flow_id(s: pl.ProtocolSession) -> str:
    d = s.mfa or {}
    bp = d.get("biz_params") or {}
    cp = d.get("common_params") or {}
    return str(bp.get("std_verify_flow_id") or cp.get("std_verify_flow_id") or "")


def _mfa_form(s: pl.ProtocolSession) -> Dict[str, str]:
    d = s.mfa or {}
    bp = d.get("biz_params") or {}
    common = d.get("common_params") or {}
    form = {
        "mix_mode": "1",
        "type": "3737",                       # XOR5("22")：通用验证码
        "encrypt_uid": str(d.get("encrypt_uid") or ""),
        "verify_ticket": "",
        "copywriting_key": str(common.get("copywriting_key") or "sms_login"),
        "ies_safety_diversion_tag": str(common.get("ies_safety_diversion_tag") or "mfa"),
        "new_verify_flow": "",
        "std_verify_flow_id": _flow_id(s),
        "std_verify_scene": str(bp.get("std_verify_scene") or "account_login"),
        "std_verify_template": str(bp.get("std_verify_template") or "ato_web"),
        "std_verify_token": str(bp.get("std_verify_token") or ""),
        "std_verify_type": str(bp.get("std_verify_type") or "MFA"),
        "std_verify_way": "mobile_sms_verify",
    }
    if d.get("sms_code_key"):
        form["sms_code_key"] = str(d["sms_code_key"])
        form["sms_code_key_not_mix"] = "1"
    form["is6Digits"] = "1"
    form["aid"] = "6383"
    form["new_authn_sdk_version"] = "1.0.0.428-web"
    return form


async def mfa_send(key: str) -> Dict[str, Any]:
    s = pl.get_session(key)
    if not s or not s.mfa:
        raise pl.ProtocolError("当前没有待验证的 2046 流程")
    ec, d = await _post(key, "/passport/web/send_code/", _mfa_form(s))
    if ec != 0:
        _e = pl.ProtocolError(str(d.get("description") or "发送失败"))
        if d.get("_attested_error"):
            _e.args = ({_k: d[_k] for _k in d if _k.startswith("_")},) + _e.args
        raise _e
    return {"ok": True, "mobile": d.get("mobile") or "", "retry_time": d.get("retry_time") or 60}


async def mfa_verify(key: str, code: str) -> Dict[str, Any]:
    s = pl.get_session(key)
    if not s or not s.mfa:
        raise pl.ProtocolError("当前没有待验证的 2046 流程")
    form = _mfa_form(s)
    form["code"] = xor5(str(code).strip())
    ec, d = await _post(key, "/passport/web/validate_code/", form)
    if ec != 0:
        raise pl.ProtocolError(str(d.get("description") or "验证码校验失败"))
    ticket = str(d.get("ticket") or "")
    s.mfa_ticket = ticket
    retry = dict(s.mfa.get("_retry_form") or {})
    retry.update({
        "passport_mfa_retry_tag": "1",
        "std_verify_flow_id": form["std_verify_flow_id"],
        "std_verify_scene": form["std_verify_scene"],
        "std_verify_template": form["std_verify_template"],
        "std_verify_token": form["std_verify_token"],
        "std_verify_type": form["std_verify_type"],
        "std_verify_way": "mobile_sms_verify",
    })
    if ticket:
        retry["verify_ticket"] = ticket
    ec2, out = await _post(key, "/passport/web/sms_login/", retry)
    if ec2 != 0:
        raise pl.ProtocolError(str(out.get("description") or "重试登录失败"))
    s.user = dict(out)
    s.status = "confirmed"
    s.cookies = await _export_cookies_after_login(s)
    return {"ok": True,
            "user": {k: out.get(k) for k in ("user_id", "screen_name", "sec_user_id", "mobile") if out.get(k)},
            "cookie_count": len(s.cookies), "has_sessionid": "sessionid" in s.cookies}


# ---------------------------------------------------------------- 原设备扫码验证
def _verify_query(s: pl.ProtocolSession) -> Dict[str, str]:
    """验证二维码用的 lite SDK 查询参数（抓包：jssdk 5.1.2 / lite）。"""
    q = {
        "passport_jssdk_version": "5.1.2",
        "passport_jssdk_type": "lite",
        "is_from_ttaccountsdk": "1",
        "aid": "6383",
        "language": "zh",
        "account_app_language": "zh-CN",
        "new_authn_sdk_version": "1.0.0.428-web",
        "device_platform": "windows_app",
        "biz_trace_id": s.biz_trace_id,
    }
    if s.ms_token:
        q["msToken"] = s.ms_token
    return q


def _verify_form(s: pl.ProtocolSession) -> Dict[str, str]:
    d = s.mfa or {}
    bp = d.get("biz_params") or {}
    cp = d.get("common_params") or {}
    tpl = str(bp.get("std_verify_template") or "ato_without_sms_upsms_pwd")
    return {
        "encrypt_uid": str(d.get("encrypt_uid") or ""),
        "verify_ticket": "",
        "copywriting_key": str(cp.get("copywriting_key") or "sms_login"),
        "ies_safety_diversion_tag": str(cp.get("ies_safety_diversion_tag") or "mfa"),
        "new_verify_flow": "",
        "std_verify_flow_id": _flow_id(s),
        "std_verify_scene": str(bp.get("std_verify_scene") or "account_login"),
        "std_verify_template": tpl,
        "std_verify_token": str(bp.get("std_verify_token") or ""),
        "std_verify_type": str(bp.get("std_verify_type") or "MFA"),
        "std_verify_way": "qr_code_verify",
        "aid": "6383",
        "verify_type": "",
        "next": "https://www.douyin.com/",
        "need_record": "1",
        "scene": "secondary_verify",
        "verify_scene": "sms_login",
        "verify_reason": tpl,
        "source": "app",
        "new_authn_sdk_version": "1.0.0.428-web",
    }


async def verify_qr_start(key: str) -> Dict[str, Any]:
    """出「用已登录设备扫码」的验证二维码（POST get_qrcode + MFA body）。"""
    s = pl.get_session(key)
    if not s or not s.mfa:
        raise pl.ProtocolError("当前没有待验证的 2046 流程")
    from .attested_page import get_page
    res = await asyncio.to_thread(
        get_page().fetch, "/passport/web/get_qrcode/",
        urllib.parse.urlencode(_verify_query(s), safe="|"),
        urllib.parse.urlencode(_verify_form(s)))
    j = res.get("json") or {}
    d = j.get("data") or {}
    if j.get("message") != "success" or int(d.get("error_code") or 0) != 0:
        raise pl.ProtocolError(str(d.get("description") or j.get("message") or "出码失败"))
    png = str(d.get("qrcode") or "")
    if png and not png.startswith("data:"):
        png = "data:image/png;base64," + png
    s.mfa["_verify"] = {"token": str(d.get("token") or ""),
                        "expire_at": int(d.get("expire_time") or 0)}
    return {"ok": True, "qr_png_b64": png, "token": s.mfa["_verify"]["token"],
            "expire_at": s.mfa["_verify"]["expire_at"],
            "copywriting": str(d.get("copywriting") or "")}


async def verify_qr_poll(key: str) -> Dict[str, Any]:
    """轮询验证状态：POST /passport/mobile/validate_by_qrcode/（同一 MFA body）。"""
    s = pl.get_session(key)
    if not s or not s.mfa:
        raise pl.ProtocolError("当前没有待验证的 2046 流程")
    from .attested_page import get_page
    res = await asyncio.to_thread(
        get_page().fetch, "/passport/mobile/validate_by_qrcode/",
        urllib.parse.urlencode(_verify_query(s), safe="|"),
        urllib.parse.urlencode(_verify_form(s)))
    j = res.get("json") or {}
    d = j.get("data") or {}
    ec = int(d.get("error_code") or 0)
    st = str(d.get("status") or "")
    return {"ok": ec == 0, "status": st, "error_code": ec,
            "description": str(d.get("description") or ""),
            "raw": {k: d.get(k) for k in ("status", "error_code", "description", "ticket", "redirect_url") if k in d}}


async def retry_login(key: str) -> Dict[str, Any]:
    """原设备扫码验证通过后，带 passport_mfa_retry_tag 重试 sms_login。"""
    s = pl.get_session(key)
    if not s or not s.mfa:
        raise pl.ProtocolError("当前没有待验证的 2046 流程")
    retry = dict(s.mfa.get("_retry_form") or {})
    if not retry:
        raise pl.ProtocolError("缺少原始登录表单")
    retry["passport_mfa_retry_tag"] = "1"
    bp = s.mfa.get("biz_params") or {}
    for k in ("std_verify_flow_id", "std_verify_scene", "std_verify_template",
              "std_verify_token", "std_verify_type"):
        if bp.get(k):
            retry[k] = str(bp[k])
    # 通过「原设备扫码」完成验证时，重试要声明 qr_code_verify
    if (s.mfa or {}).get("_verify"):
        retry["std_verify_way"] = "qr_code_verify"
    else:
        retry.setdefault("std_verify_way", "mobile_sms_verify")
    ec, out = await _post(key, "/passport/web/sms_login/", retry)
    if ec != 0:
        raise pl.ProtocolError(str(out.get("description") or "重试登录失败"))
    s.user = dict(out)
    s.status = "confirmed"
    s.cookies = await _export_cookies_after_login(s)
    return {"ok": True,
            "user": {k: out.get(k) for k in ("user_id", "screen_name", "sec_user_id", "mobile") if out.get(k)},
            "cookie_count": len(s.cookies), "has_sessionid": "sessionid" in s.cookies}
