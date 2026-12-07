"""从页面 SDK 的本地存储取 ticket + 私钥，在 Python 侧生成 bd-ticket-guard-* 头。

逆向依据：
- localStorage["security-sdk/s_sdk_sign_data_key/web_protect"] = {"data": "{\"ticket\",\"ts_sign\",\"client_cert\",...}"}
- localStorage["security-sdk/s_sdk_crypt_sdk"] = {"data": "{\"ec_privateKey\":\"-----BEGIN PRIVATE KEY-----...\"}"}
- 签名：HMAC-SHA256(HKDF(ECDH_X(priv, serverCert)), "ticket=..&path=..&timestamp=..")
"""
from __future__ import annotations

import json
import time
from typing import Dict, Optional

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from .ticket_guard import TicketGuard, sign_path

SIGN_KEY = "security-sdk/s_sdk_sign_data_key/web_protect"
CRYPT_KEY = "security-sdk/s_sdk_crypt_sdk"

_JS = r"""(function(){
  function get(k){ try{ var v=localStorage.getItem(k); if(!v) return null;
      try{ var o=JSON.parse(v); return (o && o.data) ? o.data : v; }catch(e){ return v; } }catch(e){ return null; } }
  return JSON.stringify({sign: get(%s), crypt: get(%s)});
})()"""


def _read_page_state(page) -> Dict[str, str]:
    js = _JS % (json.dumps(SIGN_KEY), json.dumps(CRYPT_KEY))
    with page._lock:
        r = page._run(page._cmd("Runtime.evaluate",
                                {"expression": js, "returnByValue": True},
                                page._sid, 30), timeout=60)
    val = (r.get("result") or {}).get("value") or "{}"
    try:
        return json.loads(val)
    except Exception:
        return {}


_DTRAIT = {"v": "", "ts": 0.0}
DTRAIT_TTL = 240.0


def dtrait(page=None) -> str:
    """取 x-tt-session-dtrait（缓存 4 分钟）。"""
    now = time.time()
    if _DTRAIT["v"] and now - _DTRAIT["ts"] < DTRAIT_TTL:
        return _DTRAIT["v"]
    try:
        from .attested_page import get_page
        page = page or get_page()
        page.warmup()
        v = page.capture_dtrait()
        if v:
            _DTRAIT["v"] = v
            _DTRAIT["ts"] = now
        return v or _DTRAIT["v"]
    except Exception:
        return _DTRAIT["v"]


_SERVER_CERT = {"pem": "", "ts": 0.0}


def server_cert_pem(page=None) -> str:
    """从页面 localStorage 取会话下发的 server 证书（P0-7：证书会轮换）。"""
    now = time.time()
    if _SERVER_CERT["pem"] and now - _SERVER_CERT["ts"] < 3600:
        return _SERVER_CERT["pem"]
    try:
        from .attested_page import get_page
        page = page or get_page()
        page.warmup()
        js = r"""(function(){try{
          for (const k of ['security-sdk/s_sdk_server_cert_key',
                           'dtrait-sdk/s_sdk_server_cert_key']) {
            let v = localStorage.getItem(k);
            if (!v) continue;
            try { const o = JSON.parse(v); if (o && o.cert) return o.cert; } catch(e){}
            return v;
          }
        }catch(e){} return '';})()"""
        with page._lock:
            r = page._run(page._cmd("Runtime.evaluate",
                                    {"expression": js, "returnByValue": True},
                                    page._sid, 30), timeout=60)
        val = str((r.get("result") or {}).get("value") or "")
        if "BEGIN CERTIFICATE" in val:
            _SERVER_CERT["pem"] = val
            _SERVER_CERT["ts"] = now
            return val
    except Exception:
        pass
    return _SERVER_CERT["pem"]


def headers_for(path_or_url: str, page=None) -> Dict[str, str]:
    """返回该 path 的 bd-ticket-guard-* 头；失败返回 {}。"""
    try:
        from .attested_page import get_page
        page = page or get_page()
        page.warmup()
        st = _read_page_state(page)
        sign = json.loads(st.get("sign") or "{}")
        crypt = json.loads(st.get("crypt") or "{}")
        ticket = str(sign.get("ticket") or "")
        ts_sign = str(sign.get("ts_sign") or "")
        priv_pem = str(crypt.get("ec_privateKey") or "")
        if not (ticket and ts_sign and priv_pem):
            return {}
        key = serialization.load_pem_private_key(priv_pem.encode(), password=None)
        tg = TicketGuard.__new__(TicketGuard)
        tg.key_file = None
        tg._key = key
        hmac_key = tg.derive_hmac_key(allow_live_page=True)
        path = sign_path(path_or_url)
        ts = int(time.time())
        cd, hdrs = tg.build_client_data(ticket, path, ts_sign,
                                        timestamp=ts, hmac_key=hmac_key,
                                        host="pc")
        return hdrs
    except Exception:
        return {}
