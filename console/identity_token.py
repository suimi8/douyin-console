"""获取 IM 发信所需的 identity_security_token（抓包确认的必需物料）。

GET /passport/safe/get_identity_security_token/
    ?passport_jssdk_version=4.2.3&passport_jssdk_type=lite&is_from_ttaccountsdk=1
    &aid=6383&language=zh&scene=web_im&auto_retry_req=0&skip_verify=false
    &identity_token_force_get_tag=0&biz_trace_id=<8hex>&id_token_version=1.2.10
    &msToken=...&a_bogus=...
→ {"data":{"decision":"","device_id":"...","identity_security_token":"..."}}

发信帧 f15 的 identity_security_token / identity_security_device_id 就来自它；
缺失时服务端返回 status=0 但消息不落库（静默失败）。
"""
from __future__ import annotations

import asyncio
import time
import json
import urllib.parse
import uuid
from typing import Dict, Tuple

from . import protocol_sms as psms

_CACHE: Dict[str, Tuple[str, str, float]] = {}
_LOG = None


def log(msg: str) -> None:
    """轻量日志（写 _work/identity_token.log），失败静默。"""
    global _LOG
    try:
        if _LOG is None:
            from pathlib import Path as _P
            _LOG = _P(__file__).resolve().parent.parent / "_work" / "identity_token.log"
        import time as _t
        with _LOG.open("a", encoding="utf-8") as f:
            f.write("%s %s\n" % (_t.strftime("%H:%M:%S"), msg))
    except Exception:
        pass
TTL = 600.0


def _query() -> Dict[str, str]:
    return {
        "passport_jssdk_version": "4.2.3",
        "passport_jssdk_type": "lite",
        "is_from_ttaccountsdk": "1",
        "aid": "6383",
        "language": "zh",
        "scene": "web_im",
        "auto_retry_req": "0",
        "skip_verify": "false",
        "identity_token_force_get_tag": "0",
        "biz_trace_id": uuid.uuid4().hex[:8],
        "id_token_version": "1.2.10",
    }


def _query_with_ms() -> Dict[str, str]:
    q = _query()
    try:
        from . import protocol_login as pl
        ms = pl._fresh_ms_token()
        if ms:
            q["msToken"] = ms
    except Exception:
        pass
    return q


def _query_signed(cookie: str = "") -> Dict[str, str]:
    q = _query_with_ms()
    try:
        from . import protocol_login as pl
        ab = pl._make_abogus(dict(q), "", "/passport/safe/get_identity_security_token/", cookie)
        if ab:
            q["a_bogus"] = ab
    except Exception:
        pass
    return q


async def get(account_id: str = "") -> Tuple[str, str]:
    """返回 (identity_security_token, device_id)；失败返回 ("", "")。"""
    hit = _CACHE.get(account_id)
    if hit and time.time() - hit[2] < TTL and hit[0]:
        return hit[0], hit[1]
    try:
        from .attested_page import get_page
        page = get_page()
        await asyncio.to_thread(page.set_ua, psms.PC_UA)
        # 补齐 csrf / trace / dtrait 头（抓包里这三项都在）
        headers = dict(psms.PC_HEADERS)
        try:
            ck = await asyncio.to_thread(page.cookies)
            csrf = ck.get("passport_csrf_token") or ck.get("passport_csrf_token_default")
            if csrf:
                headers["x-tt-passport-csrf-token"] = csrf
        except Exception:
            pass
        q = _query_signed()
        headers["x-tt-passport-trace-id"] = q.get("biz_trace_id") or ""
        try:
            from . import protocol_login as pl
            prof = pl.load_profile()
            dt = str((prof.get("headers") or {}).get("x-tt-session-dtrait") or "")
            if dt:
                headers["x-tt-session-dtrait"] = dt
        except Exception:
            pass
        res = await asyncio.to_thread(
            page.get_with_ticket_guard, "/passport/safe/get_identity_security_token/",
            urllib.parse.urlencode(q), headers)
        d = (res.get("json") or {}).get("data") or {}
        tok = str(d.get("identity_security_token") or "")
        dev = str(d.get("device_id") or "")
        if tok:
            # 逆向确认：SDK 返回 identity_security_param = JSON.stringify({token})
            param = json.dumps({"token": tok}, separators=(",", ":"))
            _CACHE[account_id] = (param, dev, time.time())
            return param, dev
        return "", ""
    except Exception:
        return "", ""
