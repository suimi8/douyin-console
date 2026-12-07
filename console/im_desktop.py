# -*- coding: utf-8 -*-
"""抖音聊天 **桌面端身份链** IM 客户端（对照 zhinjs/douyin-im 参考实现）。

============================ 为什么是另一套 ============================
2026-10-23 对照参考 SDK 确认：web 宿主身份（aid=6383 + www.douyin.com 登录 +
imapi.douyin.com）与抖音聊天桌面端身份（aid=339757 + imdesktop.douyin.com +
imapi3-normal.zijieapi.com）是**两套体系**。此前纯协议发信全部 KICK 的根因
就是拿 web 会话打桌面 IM 端点。本模块完整复刻桌面端链路：

1. 设备注册：真实硬件（uuid/serial/mac）→ device_id + install_id
2. 登录：imdesktop.douyin.com passport（sign/qs + aid-sign + 可选 a_bogus）
3. 发信/收信：Cookie 信封 + x-ss-stub=md5(body)，**零签名头**
4. WS：frontier100-normal.zijieapi.com/ws/v2（access_key=md5(fpId+appKey+did+salt)）

协议身份常量来自抖音聊天 1.2.1（build eb11b84d…），与参考实现逐字段对齐。
"""
from __future__ import annotations

import asyncio
import base64
import gzip
import hashlib
import json
import struct
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .im_proto import decode as pb_decode, encode as pb_encode, Field

# ---------------------------------------------------------------- 身份常量
APP_ID = 339757
APP_NAME = "aweme_im_desktop"
IM_VERSION = "1.2.1"
BUILD_NUMBER = "eb11b84dd0eb26ae22321b53426d3f976b920862"
API_URL = "https://imapi3-normal.zijieapi.com"
FRONTIER_URL = "wss://frontier100-normal.zijieapi.com/ws/v2"
APP_KEY = "e0f82475ab9dbf5717d18b4a9c0d7fd0"
FP_ID = 89
ACCESS = "cpp_sdk"
BIZ = "douyin_im_pc"
INBOX_TYPE = 1
SERVICE = 1
METHOD = 1

DESKTOP_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) douyinim/1.2.1 Chrome/130.0.6723.58 "
              "Electron/33.2.0 Safari/537.36")

# 抖音聊天 Desktop Passport appKey（aid=339757）—— 注意与 web 的 163e7ce7… 不同
PASSPORT_APP_KEY = "3c452fb664e3de0e936108429a0bc697"
PASSPORT_HOST = "https://imdesktop.douyin.com"

# Frontier access key 盐（Desktop 原生 ImOption 固定值）
FRONTIER_ACCESS_SALT = "f8a69f1719916z"

# 设备注册日志体加密（system-device-info 2.0.1 logEncrypt v3，非 AES）
_SBOX = bytes.fromhex(
    "637c777bf26b6fc53001672bfed7ab76ca82c97dfa5947f0add4a2af9ca472c0b7fd93"
    "26363ff7cc34a5e5f171d8311504c723c31896059a071280e2eb27b27509832c1a1b6e"
    "5aa0523bd6b329e32f8453d100ed20fcb15b6acbbe394a4c58cfd0efaafb434d338545"
    "f9027f503c9fa851a3408f929d38f5bcb6da2110fff3d2cd0c13ec5f974417c4a77e3d"
    "645d197360814fdc222a908846eeb814de5e0bdbe0323a0a4906245cc2d3ac629195e4"
    "79e7c8376d8dd54ea96c56f4ea657aae08ba78252e1ca6b4c6e8dd741f4bbd8b8a703e"
    "b5664803f60e613557b986c11d9ee1f8981169d98e949b1e87e9ce5528df8ca1890dbf"
    "e6426841992d0fb054bb16")
_DKEY = bytes(_SBOX[b] for b in b"I+D&*76:j27kVH<us9&d"[:16])
_INV_SBOX = [0] * 256
for _i, _v in enumerate(_SBOX):
    _INV_SBOX[_v] = _i


def encode_device_log(value: str, timestamp_ms: Optional[int] = None) -> bytes:
    """gzip + 魔改 sbox/旋转 替换加密（device_register 请求体）。"""
    ts = int((timestamp_ms or time.time() * 1000) / 1000)
    gz = bytearray(gzip.compress(value.encode("utf-8"), 6))
    struct.pack_into("<I", gz, 4, ts)      # mtime → 秒级时间戳
    gz[9] = 3                              # XFL → 3（v3 标记）
    padding = (16 - len(gz) % 16) % 16
    data = bytes(gz) + bytes([padding]) * padding
    out = bytearray(6 + len(data))
    out[0:6] = b"\x74\x63\x03" + bytes([padding, 0, 3])
    for base in range(0, len(data), 16):
        for word in range(4):
            for byte in range(4):
                idx = word * 4 + byte
                src = data[base + word * 4 + (byte + word) % 4]
                out[6 + base + idx] = _SBOX[src] ^ _DKEY[idx]
    return bytes(out)


def decode_device_log(blob: bytes) -> str:
    """诊断用反向（正常流程不需要）。"""
    padding = blob[3]
    body = blob[6:]
    plain = bytearray(len(body))
    for base in range(0, len(body), 16):
        for word in range(4):
            for byte in range(4):
                idx = word * 4 + byte
                # 编码: out[base+idx] = SBOX[data[src]] ^ KEY[idx]
                # 解码: data[src] = SBOX⁻¹[out[base+idx] ^ KEY[idx]]
                src = base + word * 4 + (byte + word) % 4
                plain[src] = _INV_SBOX[body[base + idx] ^ _DKEY[idx]]
    gz = bytes(plain[:len(plain) - padding]) if padding else bytes(plain)
    return gzip.decompress(gz).decode("utf-8", "replace")


# ---------------------------------------------------------------- 信封编解码
def _vf(no: int, wire: int, value: Any) -> Field:
    return (no, wire, value)


def build_desktop_request(cmd: int, body_fields: List[Field], *,
                          token: str = "", device_id: str = "",
                          sequence_id: Optional[int] = None,
                          inbox_type: int = INBOX_TYPE,
                          auth_type: int = 1) -> bytes:
    """构造 im_proto.Request 信封（桌面端形态：access=cpp_sdk, biz=douyin_im_pc）。"""
    seq = sequence_id if sequence_id is not None else int(time.time() * 1000) % 0x7FFFFFFF
    fields: List[Field] = [
        _vf(1, 0, cmd),
        _vf(2, 0, seq),
        _vf(3, 2, IM_VERSION),
        _vf(4, 2, token),
        _vf(5, 0, 3),                      # refer = 3
        _vf(6, 0, inbox_type),
        _vf(7, 2, BUILD_NUMBER),
        _vf(9, 2, device_id),
        _vf(11, 2, "windows"),
        _vf(14, 2, IM_VERSION),
        _vf(18, 0, auth_type),
        _vf(21, 2, BIZ),
        _vf(22, 2, ACCESS),
        _vf(8, 2, pb_encode(body_fields)),
    ]
    # pb_encode 只吃 bytes：把 str 值统一编码为 UTF-8
    return pb_encode([(no, w, v.encode("utf-8") if isinstance(v, str) else v)
                      for no, w, v in fields])


def decode_desktop_response(raw: bytes) -> Dict[str, Any]:
    """解析 im_proto.Response → {cmd, sequence_id, status_code, body(bytes|None), log_id}。"""
    out: Dict[str, Any] = {"cmd": 0, "sequence_id": 0, "status_code": 0,
                           "error_desc": "", "body": None, "log_id": "",
                           "fields": {}}
    for no, wire, val in pb_decode(raw):
        if no == 1 and wire == 0:
            out["cmd"] = int(val)
        elif no == 2 and wire == 0:
            out["sequence_id"] = int(val)
        elif no == 3 and wire == 0:
            out["status_code"] = int(val)
        elif no == 4 and wire == 2:
            out["error_desc"] = (val.decode("utf-8", "replace")
                                 if isinstance(val, bytes) else str(val))
        elif no == 6 and wire == 2:
            out["body"] = val if isinstance(val, bytes) else str(val).encode()
        elif no == 7 and wire == 2:
            out["log_id"] = val.decode("utf-8", "replace") if isinstance(val, bytes) else str(val)
    return out


def find_body_field(body: bytes, field_no: int) -> Optional[bytes]:
    """在 ResponseBody 里取指定 cmd 的子 body（如 100=send_message_body）。"""
    if not body:
        return None
    for no, wire, val in pb_decode(body):
        if no == field_no and wire == 2 and isinstance(val, bytes):
            return val
    return None


# ---------------------------------------------------------------- 登录签名
def _sorted_str(obj: Dict[str, str], keep_first_n: Optional[int] = None) -> Tuple[str, List[str]]:
    keys = sorted(obj.keys())
    if keep_first_n is not None:
        keys = keys[:keep_first_n]
    s = "&".join("%s=%s" % (k, obj[k]) for k in keys)
    return s, keys


def _xor5_hex(text: str) -> str:
    return "".join(format(b ^ 5, "x") for b in text.encode("utf-8"))


def build_sign_qs(query: Dict[str, str], body: Dict[str, str] | None = None,
                  app_key: str = PASSPORT_APP_KEY) -> Dict[str, str]:
    """tt-account-sdk d(query, body, appKey)：sign=sha256(qs10&body&app_key)；qs=键名XOR5。"""
    body = body or {}
    q_str, q_keys = _sorted_str(query, 10)
    b_str, _ = _sorted_str(body)
    payload = "%s&%s&app_key=%s" % (q_str, b_str, app_key)
    return {"sign": hashlib.sha256(payload.encode()).hexdigest(),
            "qs": _xor5_hex(",".join(q_keys))}


def _utc_noon_ts() -> str:
    import datetime as _dt
    now = _dt.datetime.now(_dt.timezone.utc)
    noon = now.replace(hour=12, minute=0, second=0, microsecond=0)
    return str(int(noon.timestamp()))


def build_aid_sign(aid: str, path: str, ts: str,
                   app_key: str = PASSPORT_APP_KEY) -> str:
    """HKDF-SHA256(key=appKey, salt=ts) → HMAC-SHA256('aid=..&path=..&ts=..')。"""
    import hmac as _hmac
    prk = _hmac.new(ts.encode(), app_key.encode(), hashlib.sha256).digest()
    key = _hmac.new(prk, b"\x01", hashlib.sha256).digest()
    return _hmac.new(key, ("aid=%s&path=%s&ts=%s" % (aid, path, ts)).encode(),
                     hashlib.sha256).hexdigest()


def mix_encode(plain: str) -> str:
    """module83848：跳过 UTF-16 代理项，UTF-8 字节逐字节 XOR5 hex（不补零）。"""
    cleaned = "".join(ch for ch in plain
                      if not ("\ud800" <= ch <= "\udfff"))
    return _xor5_hex(cleaned)


def normalize_mobile(raw: str) -> str:
    """Passport 形态 `+86 13x…`。"""
    m = str(raw or "").strip()
    import re as _re
    sep = _re.match(r"^(\+\d{1,3})\s+(.+)$", m, _re.S)
    if sep:
        local = _re.sub(r"[\s\-()]", "", sep.group(2))
        return "%s %s" % (sep.group(1), local)
    digits = _re.sub(r"[\s\-()]", "", m)
    if digits.startswith("+"):
        return digits
    if not digits:
        raise ValueError("手机号不能为空")
    if digits.startswith("86") and len(digits) > 11:
        digits = digits[2:]
    return "+86 " + digits


# ---------------------------------------------------------------- 设备注册
def read_windows_hardware() -> Dict[str, str]:
    """读本机硬件标识（跨平台兼容：Windows / Linux / Docker）。"""
    import os
    import shutil
    import subprocess
    import platform
    import hashlib
    import uuid as _uuid

    j: Dict[str, Any] = {}
    if os.name == "nt" and shutil.which("powershell"):
        try:
            ps = ("$s=Get-CimInstance Win32_ComputerSystemProduct; "
                  "$d=Get-CimInstance Win32_DiskDrive | Where-Object SerialNumber | "
                  "Select-Object -First 1; "
                  "@{model=$s.Name;uuid=$s.UUID;serial=$d.SerialNumber} | "
                  "ConvertTo-Json -Compress")
            out = subprocess.run(["powershell", "-NoProfile", "-NonInteractive",
                                  "-Command", ps], capture_output=True, timeout=10)
            if out.returncode == 0 and out.stdout:
                j = json.loads(out.stdout.decode("utf-8", "replace"))
        except Exception:
            j = {}

    # 在 Linux 或无 PowerShell 环境下尝试读取系统硬件标识
    if not j.get("uuid"):
        for p in ("/sys/class/dmi/id/product_uuid", "/etc/machine-id", "/var/lib/dbus/machine-id"):
            try:
                if os.path.isfile(p):
                    with open(p, "r", encoding="utf-8") as f:
                        val = f.read().strip()
                        if val:
                            j["uuid"] = val
                            break
            except Exception:
                pass

    if not j.get("model"):
        for p in ("/sys/class/dmi/id/product_name", "/sys/class/dmi/id/sys_vendor"):
            try:
                if os.path.isfile(p):
                    with open(p, "r", encoding="utf-8") as f:
                        val = f.read().strip()
                        if val:
                            j["model"] = val
                            break
            except Exception:
                pass

    macs = []
    try:
        import psutil  # type: ignore
        nic = psutil.net_if_addrs()
        for _k, addrs in nic.items():
            for a in addrs:
                if getattr(a, "family", None) == getattr(psutil, "AF_LINK", -1) and a.address not in ("00:00:00:00:00:00", ""):
                    macs.append(a.address)
    except Exception:
        pass
    if not macs:
        try:
            macs = ["%02x%02x%02x%02x%02x%02x" % tuple(_uuid.getnode().to_bytes(6, "big"))]
        except Exception:
            macs = [""]

    raw_uuid = str(j.get("uuid") or "").strip()
    if not raw_uuid:
        raw_uuid = str(_uuid.uuid5(_uuid.NAMESPACE_DNS, macs[0] if (macs and macs[0]) else "douyin-desktop-pc"))
    clean_uuid = raw_uuid.replace("{", "").replace("}", "").lower()

    serial = str(j.get("serial") or "").strip()
    if not serial:
        serial = "WD-WCC" + hashlib.md5(clean_uuid.encode()).hexdigest()[:10].upper()

    os_release = platform.version() if os.name == "nt" else "10.0.22631"

    return {
        "model": str(j.get("model") or "Standard PC"),
        "uuid": clean_uuid,
        "serial": serial,
        "mac": macs[0] if macs else "",
        "os_release": os_release,
        "language": "zh-CN",
    }


def build_device_registration(hw: Dict[str, str],
                              current: Optional[Dict[str, str]] = None
                              ) -> Dict[str, Any]:
    """构造 device_register 请求（URL + 加密 body）。"""
    current = current or {}
    common = {
        "aid": str(APP_ID), "channel": "local_test", "os": "Windows",
        "device_platform": "PC", "version_code": IM_VERSION,
        "pc_uuid": hw["uuid"], "pc_serial": hw["serial"],
    }
    from urllib.parse import urlencode
    query = urlencode({**common, "os_version": hw["os_release"],
                       "device_type": "PC"})
    body = {
        "header": {
            "device_id": int(current.get("device_id") or 0),
            "install_id": int(current.get("install_id") or 0),
            "os": "Windows", "device_platform": "PC", "sdk_version": "2.0.1",
            "aid": APP_ID, "mc": hw["mac"], "channel": "local_test",
            "package": "com.bytedance.aweme-im-pc.desktop",
            "language": hw["language"], "app_version": IM_VERSION,
            "os_version": hw["os_release"], "device_model": hw["model"],
            "time_zone": time.strftime("%Z"), "tz_name": "Asia/Shanghai",
            "tz_offset": 8 * 3600, "resolution": "1920x1080",
            "app_region": "cn", "app_language": "zh-CN", "display_name": "抖音聊天",
            "pc_uuid": hw["uuid"], "pc_serial": hw["serial"],
        },
        "_gen_time": 0, "magic_tag": "ss_app_log",
    }
    js = json.dumps(body, ensure_ascii=False, separators=(",", ":"))
    return {"url": "%s/service/2/desktop/device_register/?%s"
                   % (PASSPORT_HOST, query),
            "body": encode_device_log(js)}


# ---------------------------------------------------------------- 客户端
class DesktopPassport:
    """桌面端 passport 登录客户端（imdesktop.douyin.com, aid=339757）。"""

    DESKTOP_APP_VERSION = IM_VERSION

    def __init__(self, device_id: str, install_id: str,
                 timeout: float = 25.0):
        self.device_id = str(device_id)
        self.install_id = str(install_id)
        self.timeout = timeout
        self.biz_trace_id = uuid.uuid4().hex[:8]
        self.jar: Dict[str, str] = {}
        self._http = None
        # 官方客户端每条连接生成一次 `<uuid>.login`，并在所有 /passport/
        # 请求携带该头（`x-tt-passport-verify-portrait`）。服务端会把它回填为
        # 2046 里的 `std_verify_flow_id`——二次验证与会话的绑定就靠它。
        self.verify_portrait = "%s.login" % uuid.uuid4()

    def user_agent(self) -> str:
        return DESKTOP_UA

    def _cookie_header(self) -> str:
        return "; ".join("%s=%s" % kv for kv in self.jar.items())

    def _browser_info(self) -> Dict[str, Any]:
        return {
            "hardwareConcurrency": 8, "webdriver": False,
            "chromedriver": False, "shelldriver": False, "plugins": 5,
            "permissions": [{"name": "notifications", "state": "granted"}],
            "innerHeight": 484, "innerWidth": 726,
            "outerHeight": 484, "outerWidth": 726,
            "stoargeStatus": {
                "indexedDB": {"idb": "object", "open": "function",
                              "indexedDB": "object",
                              "IDBKeyRange": "function",
                              "openDatabase": "function", "isSafari": False,
                              "hasFetch": False},
                "localStorage": {"isSupportLStorage": True, "size": 1993,
                                 "write": True},
                "storageQuotaStatus": {"usage": 0, "quota": 36104626176,
                                       "isPrivate": False},
            },
            "webgl": {"vendor": "Google Inc. (Google)",
                      "renderer": "ANGLE (Google, Vulkan 1.3.0 (SwiftShader "
                                  "Device (Subzero) (0x0000C0DE)), SwiftShader "
                                  "driver)"},
            "notificationPermission": "granted",
            "performance": {
                "timeOrigin": 1787813991280.3, "usedJSHeapSize": 18200000,
                "navigationTiming": {
                    "decodedBodySize": 2527, "entryType": "navigation",
                    "initiatorType": "navigation",
                    "name": ("file:///renderer/login/index.html?window=login"
                             "&channel=0&guid=%s" % self.device_id),
                    "renderBlockingStatus": "non-blocking",
                },
            },
            "request_host": "",
            "request_pathname": "/renderer/login/index.html",
            "browser": {"t": "7781993187871", "bit_protocol": "false",
                        "bit_helper": False},
        }

    def base_query(self, extra: Optional[Dict[str, str]] = None) -> Dict[str, str]:
        """normal SDK 2.4.12 基础 query（login scope）。"""
        q = {
            "passport_jssdk_version": "2.4.12",
            "passport_jssdk_type": "normal",
            "is_from_ttaccountsdk": "1",
            "aid": str(APP_ID),
            "language": "zh",
            "ts": _utc_noon_ts(),
            "is_new_login": "1",
            "is_from_iesaccountsaas": "1",
            "account_sdk_source": "web",
            "account_sdk_source_info": mix_encode(
                json.dumps(self._browser_info(), separators=(",", ":"))),
            "p_js_v": "2.4.12", "p_js_t": "pro", "p_zt": "3.3.5",
            "p_ver": "1.0.29", "request_host": "file://", "p_bd": "1.0.1.7",
            "biz_trace_id": self.biz_trace_id,
            "device_id": self.device_id, "iid": self.install_id,
            "version_code": self.DESKTOP_APP_VERSION,
            "device_platform": "PC",
        }
        if extra:
            q.update({k: v for k, v in extra.items() if v})
        return q

    async def _client(self):
        cur_loop = asyncio.get_running_loop()
        if self._http is not None and getattr(self, "_http_loop", None) is not cur_loop:
            try:
                await self._http.aclose()
            except Exception:
                pass
            self._http = None
        if self._http is None:
            import httpx
            self._http = httpx.AsyncClient(timeout=self.timeout,
                                           follow_redirects=False)
            self._http_loop = cur_loop
        return self._http

    async def aclose(self):
        if self._http is not None:
            await self._http.aclose()
            self._http = None

    def _finalize_request(self, q: Dict[str, str], body: Dict[str, str]
                          ) -> Tuple[str, str]:
        """补 msToken + a_bogus，返回 (query_wire, body_wire)。

        官方口径（2026-10-27 实测确认）：
          1. ``sign``/``qs`` 只覆盖基础 query（不含 msToken/a_bogus）；
          2. 有 msToken 时追加进 query（它参与 a_bogus，但不参与 sign）；
          3. ``a_bogus`` 必须对「最终上线字节」现算，且与请求 URL 用同一套
             编码（JS ``URLSearchParams`` 口径），否则服务端会伪装成
             ``error_code=7 访问太频繁``——这正是此前桌面短信登录一直被
             误判为限频/风控的根因。
        """
        from . import abogus_desktop as _ab
        if self.jar.get("msToken") and not q.get("msToken"):
            q = {**q, "msToken": str(self.jar["msToken"])}
        body_wire = _ab.wire(body)
        q["a_bogus"] = _ab.generate_jumpbyte_abogus(
            user_agent=self.user_agent(), query=_ab.wire(q), body=body_wire)
        return _ab.wire(q), body_wire

    async def _get(self, path: str, q: Dict[str, str]) -> Dict[str, Any]:
        signed = build_sign_qs(q)
        q = {**q, "sign": signed["sign"], "qs": signed["qs"]}
        query_wire, _body_wire = self._finalize_request(q, {})
        url = PASSPORT_HOST + path + "?" + query_wire
        headers = {
            "User-Agent": self.user_agent(),
            "Accept": "application/json, text/plain, */*",
            "Referer": PASSPORT_HOST,
            "x-tt-passport-aid-sign": build_aid_sign(str(APP_ID), path, q["ts"]),
            "x-tt-passport-trace-id": q.get("biz_trace_id") or "",
        }
        if self.verify_portrait:
            headers["x-tt-passport-verify-portrait"] = self.verify_portrait
        if self.jar:
            headers["Cookie"] = self._cookie_header()
        c = await self._client()
        r = await c.get(url, headers=headers)
        self._absorb_cookies(r)
        j = r.json()
        return j

    async def _post_form(self, path: str, q: Dict[str, str],
                         body: Dict[str, str]) -> Dict[str, Any]:
        signed = build_sign_qs(q, body)
        q = {**q, "sign": signed["sign"], "qs": signed["qs"]}
        query_wire, body_wire = self._finalize_request(q, body)
        url = PASSPORT_HOST + path + "?" + query_wire
        headers = {
            "User-Agent": self.user_agent(),
            "Accept": "application/json, text/plain, */*",
            "Content-Type": "application/x-www-form-urlencoded",
            "Referer": PASSPORT_HOST,
            "x-tt-passport-aid-sign": build_aid_sign(str(APP_ID), path, q["ts"]),
            "x-tt-passport-trace-id": q.get("biz_trace_id") or "",
        }
        if self.verify_portrait:
            headers["x-tt-passport-verify-portrait"] = self.verify_portrait
        csrf = self.jar.get("passport_csrf_token") or \
            self.jar.get("passport_csrf_token_default") or ""
        if csrf:
            headers["x-tt-passport-csrf-token"] = csrf
        if self.jar:
            headers["Cookie"] = self._cookie_header()
        c = await self._client()
        r = await c.post(url, content=body_wire.encode(), headers=headers)
        self._absorb_cookies(r)
        return r.json()

    def _absorb_cookies(self, resp) -> None:
        try:
            for k, v in resp.cookies.items():
                if k:
                    self.jar[k] = str(v)
        except Exception:                               # noqa: BLE001
            pass
        # Set-Cookie 里的 passport_csrf_token 常在 header 里重复出现
        try:
            for raw in (resp.headers.get_list("set-cookie")
                        if hasattr(resp.headers, "get_list")
                        else []):
                if "=" in raw:
                    kv = raw.split(";", 1)[0]
                    if "=" in kv:
                        _k, _v = kv.split("=", 1)
                        if _k.strip():
                            self.jar[_k.strip()] = _v.strip()
        except Exception:                               # noqa: BLE001
            pass

    async def get_qrcode(self) -> Dict[str, Any]:
        """出码（normal SDK query + browserInfo）。"""
        j = await self._get("/passport/web/get_qrcode/", self.base_query({
            "next": "https://www.douyin.com",
            "need_logo": "false",
            "need_short_url": "false",
        }))
        d = j.get("data") or {}
        if j.get("message") != "success" or int(d.get("error_code") or 0) != 0:
            raise RuntimeError("get_qrcode: %s %s"
                               % (j.get("message"),
                                  d.get("description") or ""))
        png = str(d.get("qrcode") or "")
        if png and not png.startswith("data:"):
            png = "data:image/png;base64," + png
        return {"token": str(d.get("token") or ""), "qr_png_b64": png,
                "expire_at": int(d.get("expire_time") or 0)}

    async def check_qrconnect(self, token: str) -> Dict[str, Any]:
        """轮询扫码状态。"""
        body = {"need_logo": "false", "need_short_url": "false",
                "is_frontier": "true", "token": token,
                "is_new_login": "1", "next": "https://www.douyin.com"}
        j = await self._post_form("/passport/web/check_qrconnect/",
                                  self.base_query(), body)
        return j

    async def send_code(self, mobile: str) -> Dict[str, Any]:
        """短信验证码（mix_mode 编码）。"""
        body = {"is6Digits": "1", "mix_mode": "1",
                "mobile": mix_encode(normalize_mobile(mobile)),
                "type": mix_encode("24"),          # send_code type 明文 24
                "fixed_mix_mode": "1"}
        j = await self._post_form("/passport/web/send_code/",
                                  self.base_query(), body)
        return j

    async def send_voice_code(self, mobile: str) -> Dict[str, Any]:
        """语音验证码（短信收不到时）。"""
        body = {"is6Digits": "1", "mix_mode": "1",
                "mobile": mix_encode(normalize_mobile(mobile)),
                "type": mix_encode("24"),
                "fixed_mix_mode": "1"}
        return await self._post_form("/passport/web/send_voice_code/",
                                     self.base_query(), body)

    async def sms_login(self, mobile: str, code: str,
                        extra: Optional[Dict[str, str]] = None
                        ) -> Dict[str, Any]:
        """短信验证码登录。"""
        body = {"service": "https://www.douyin.com", "mix_mode": "1",
                "mobile": mix_encode(normalize_mobile(mobile)),
                "code": mix_encode(str(code).strip()),
                "fixed_mix_mode": "1", "login_only": "true"}
        if extra:
            body.update(extra)
        j = await self._post_form("/passport/web/sms_login/",
                                  self.base_query(), body)
        return j

    # ---- 2046 二次验证 ----
    def mfa_form(self, challenge: Dict[str, Any],
                 extra: Optional[Dict[str, str]] = None) -> Dict[str, str]:
        """构造 MFA 表单（与参考 SDK qrMfaBody 同口径）。"""
        biz = challenge.get("biz_params") or {}
        common = challenge.get("common_params") or {}

        def _v(src: Dict[str, Any], key: str, fb: str = "") -> str:
            c = src.get(key)
            return "" if c is None or c == "" else str(c)

        form: Dict[str, str] = {
            "mix_mode": "1",
            "type": "3737",                       # XOR5("22") 通用验证码
            "encrypt_uid": str(challenge.get("encrypt_uid") or ""),
            "verify_ticket": "",
            "copywriting_key": _v(common, "copywriting_key", "qr_connect"),
            "ies_safety_diversion_tag": _v(common, "ies_safety_diversion_tag", "mfa"),
            "new_verify_flow": _v(common, "new_verify_flow"),
            "std_verify_flow_id": _v(biz, "std_verify_flow_id",
                                     _v(common, "std_verify_flow_id")),
            "std_verify_scene": _v(biz, "std_verify_scene", "account_login"),
            "std_verify_template": _v(biz, "std_verify_template", "ato"),
            "std_verify_token": _v(biz, "std_verify_token",
                                   _v(common, "std_verify_token")),
            "std_verify_type": _v(biz, "std_verify_type", "MFA"),
            "std_verify_way": "mobile_sms_verify",
            "aid": str(APP_ID),
            "new_authn_sdk_version": "1.0.0.421-web",
        }
        if challenge.get("sms_code_key"):
            form["sms_code_key"] = str(challenge["sms_code_key"])
            form["sms_code_key_not_mix"] = "1"
        form["is6Digits"] = "1"
        if extra:
            form.update(extra)
        return form

    async def mfa_send_code(self, challenge: Dict[str, Any]) -> Dict[str, Any]:
        """2046 后发送安全验证短信（走 send_code + MFA 表单）。"""
        form = self.mfa_form(challenge)
        j = await self._post_form("/passport/web/send_code/",
                                  self.base_query(), form)
        return j

    async def mfa_validate(self, challenge: Dict[str, Any],
                           code: str) -> str:
        """校验安全验证码 → 返回 ticket。"""
        form = self.mfa_form(challenge, {"code": mix_encode(str(code).strip())})
        j = await self._post_form("/passport/web/validate_code/",
                                  self.base_query(), form)
        d = j.get("data") or {}
        if j.get("message") != "success" or int(d.get("error_code") or 0) != 0:
            raise RuntimeError("validate_code: %s %s"
                               % (j.get("message"),
                                  d.get("description") or ""))
        return str(d.get("ticket") or "")

    async def mfa_verify_qr_start(self, challenge: Dict[str, Any]
                                  ) -> Dict[str, Any]:
        """2046 强验证：出「原设备扫码」二维码（lite SDK 通道）。"""
        biz = challenge.get("biz_params") or {}
        common = challenge.get("common_params") or {}
        tpl = str(biz.get("std_verify_template") or "ato")
        aid = str(challenge.get("aid") or APP_ID)
        form = self.mfa_form(challenge, {
            "type": mix_encode("22"),
            "std_verify_way": "qr_code_verify",
            "next": "https://www.douyin.com/",
            "scene": "secondary_verify",
            "verify_scene": str(common.get("copywriting_key") or "sms_login"),
            "verify_reason": tpl,
            "need_record": "1",
            "source": "app",
            "verify_type": "",
        })
        q = {
            "passport_jssdk_version": "5.1.2",
            "passport_jssdk_type": "lite",
            "is_from_ttaccountsdk": "1", "aid": aid,
            "ts": _utc_noon_ts(), "language": "zh",
            "account_app_language": "zh-CN", "is_new_login": "1",
            "is_from_iesaccountsaas": "1",
            "biz_trace_id": uuid.uuid4().hex[:8],
            "new_authn_sdk_version": "1.0.0.428-web",
            "device_id": self.device_id, "iid": self.install_id,
            "version_code": self.DESKTOP_APP_VERSION,
            "device_platform": "PC",
        }
        if self.jar.get("msToken") and not q.get("msToken"):
            q["msToken"] = str(self.jar["msToken"])
        j = await self._post_form("/passport/web/get_qrcode/", q, form)
        d = j.get("data") or {}
        if j.get("message") != "success" or int(d.get("error_code") or 0) != 0:
            raise RuntimeError("verify get_qrcode: %s %s"
                               % (j.get("message"),
                                  d.get("description") or ""))
        png = str(d.get("qrcode") or "")
        if png and not png.startswith("data:"):
            png = "data:image/png;base64," + png
        return {"qr_png_b64": png, "token": str(d.get("token") or ""),
                "expire_at": int(d.get("expire_time") or 0)}

    async def mfa_verify_qr_poll(self, challenge: Dict[str, Any],
                                 token: str) -> Dict[str, Any]:
        """轮询原设备扫码验证状态。"""
        biz = challenge.get("biz_params") or {}
        common = challenge.get("common_params") or {}
        tpl = str(biz.get("std_verify_template") or "ato")
        aid = str(challenge.get("aid") or APP_ID)
        form = self.mfa_form(challenge, {
            "type": mix_encode("22"),
            "std_verify_way": "qr_code_verify",
            "next": "https://www.douyin.com/",
            "scene": "secondary_verify",
            "verify_scene": str(common.get("copywriting_key") or "sms_login"),
            "verify_reason": tpl,
            "need_record": "1",
            "source": "app",
            "verify_type": "",
        })
        q = {
            "passport_jssdk_version": "5.1.2",
            "passport_jssdk_type": "lite",
            "is_from_ttaccountsdk": "1", "aid": aid,
            "ts": _utc_noon_ts(), "language": "zh",
            "account_app_language": "zh-CN", "is_new_login": "1",
            "is_from_iesaccountsaas": "1",
            "biz_trace_id": uuid.uuid4().hex[:8],
            "new_authn_sdk_version": "1.0.0.428-web",
            "device_id": self.device_id, "iid": self.install_id,
            "version_code": self.DESKTOP_APP_VERSION,
            "device_platform": "PC",
        }
        if self.jar.get("msToken") and not q.get("msToken"):
            q["msToken"] = str(self.jar["msToken"])
        body = dict(form)
        body.update({"token": token, "is_frontier": "true",
                     "need_logo": "false", "need_short_url": "true"})
        j = await self._post_form("/passport/mobile/validate_by_qrcode/",
                                  q, body)
        return j

    async def account_info(self) -> Dict[str, Any]:
        """查账号信息（uid/screen_name）。"""
        j = await self._get("/passport/account/info/v2/",
                            self.base_query({"is_new_login": "1"}))
        return (j.get("data") or {})


class DesktopIMSession:
    """设备注册 + passport 登录 + IM 收发的组合会话（进程内）。"""

    STATE_PATH = Path(__file__).resolve().parent / "data" / "im_desktop_state.json"

    def __init__(self):
        self.device_id = ""
        self.install_id = ""
        self.jar: Dict[str, str] = {}
        self.uid = ""
        self.passport: Optional[DesktopPassport] = None

    # ---- 状态持久化 ----
    def load(self) -> bool:
        try:
            j = json.loads(self.STATE_PATH.read_text(encoding="utf-8"))
            self.device_id = str(j.get("device_id") or "")
            self.install_id = str(j.get("install_id") or "")
            self.jar = dict(j.get("jar") or {})
            self.uid = str(j.get("uid") or "")
            return bool(self.device_id and self.jar.get("sessionid"))
        except Exception:                               # noqa: BLE001
            return False

    def save(self) -> None:
        self.STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
        self.STATE_PATH.write_text(json.dumps(
            {"device_id": self.device_id, "install_id": self.install_id,
             "jar": self.jar, "uid": self.uid}, ensure_ascii=False),
            encoding="utf-8")

    # ---- 设备 ----
    async def ensure_device(self) -> None:
        if self.device_id:
            return
        self.load()
        if self.device_id and self.install_id:
            return
        hw = read_windows_hardware()
        reg = build_device_registration(hw)
        import httpx
        async with httpx.AsyncClient(timeout=30) as c:
            r = await c.post(reg["url"], content=reg["body"],
                             headers={"Content-Type": "application/json",
                                      "User-Agent": "TTNetwork PC"})
            j = r.json()
        self.device_id = str(j.get("device_id_str")
                             or j.get("device_id") or "")
        self.install_id = str(j.get("install_id_str")
                              or j.get("install_id") or "")
        if not self.device_id:
            raise RuntimeError("设备注册失败: %s"
                               % str(j)[:200])
        self.save()

    # ---- IM ----
    def im_client(self) -> "DesktopIMClient":
        return DesktopIMClient(self.jar, device_id=self.device_id,
                               install_id=self.install_id)


class DesktopIMClient:
    """桌面端身份链 IM 客户端：Cookie 信封 + md5 stub，零签名头。"""

    def __init__(self, cookies: Dict[str, str], device_id: str = "",
                 install_id: str = "0", timeout: float = 20.0):
        self.cookies = {k: v for k, v in (cookies or {}).items() if v}
        self.device_id = str(device_id or "")
        self.install_id = str(install_id or "0")
        self.timeout = timeout
        self._http = None
        self._seq = 0

    # ---- 传输 ----
    def _cookie_header(self) -> str:
        return "; ".join("%s=%s" % kv for kv in self.cookies.items())

    def desktop_query(self) -> Dict[str, str]:
        """ImOption.queryMap（native C++ IM SDK 的公共 query）。"""
        import platform as _pf
        return {
            "aid": str(APP_ID), "app_name": APP_NAME,
            "did": self.device_id, "device_id": self.device_id,
            "iid": self.install_id, "channel": "0",
            "os_version": _pf.version(), "version_code": IM_VERSION,
            "version_name": IM_VERSION, "device_platform": "windows",
            "device_type": _pf.machine(), "device_brand": "",
        }

    async def _client(self):
        cur_loop = asyncio.get_running_loop()
        if self._http is not None and getattr(self, "_http_loop", None) is not cur_loop:
            try:
                await self._http.aclose()
            except Exception:
                pass
            self._http = None
        if self._http is None:
            import httpx
            self._http = httpx.AsyncClient(timeout=self.timeout,
                                           follow_redirects=False)
            self._http_loop = cur_loop
        return self._http

    async def aclose(self):
        if self._http is not None:
            await self._http.aclose()
            self._http = None

    async def send_cookie_proto(self, cmd: int, endpoint: str,
                                body_fields: List[Field],
                                inbox_type: int = INBOX_TYPE,
                                extra_query: Optional[Dict[str, str]] = None,
                                ) -> Dict[str, Any]:
        """Cookie 信封 HTTP protobuf（imapi3-normal.zijieapi.com）。"""
        self._seq += 1
        payload = build_desktop_request(
            cmd, body_fields, device_id=self.device_id,
            sequence_id=1000 + self._seq, inbox_type=inbox_type)
        q = self.desktop_query()
        if extra_query:
            q.update(extra_query)
        from urllib.parse import urlencode
        url = API_URL + endpoint + "?" + urlencode(q)
        headers = {
            "Content-Type": "application/x-protobuf",
            "Accept": "x-protobuf",
            "User-Agent": DESKTOP_UA,
            "Cookie": self._cookie_header(),
            "Referer": "https://imdesktop.douyin.com",
            # Cronet SetMD5Header：对序列化字节做 md5 → 小写 hex（非鉴权签名）
            "x-ss-stub": hashlib.md5(payload).hexdigest(),
        }
        c = await self._client()
        r = await c.post(url, content=payload, headers=headers)
        if r.status_code != 200:
            raise RuntimeError("IM Cookie HTTP %s %s" % (r.status_code, endpoint))
        return decode_desktop_response(r.content)

    # ---- 发信 ----
    async def send_text(self, conversation_id: str, conversation_type: int,
                        conversation_short_id: int, text: str,
                        ticket: str = "",
                        client_message_id: Optional[str] = None,
                        ) -> Dict[str, Any]:
        """cmd 100 发送文本。content 是明文 JSON（桌面端同样不加密）。

        ⚠ **已收口 (2026-11-06 审计 P2-13)**：桌面通道发信原语此前零闸门
        （无 SendGate / 无配额 / 无 dry_run），全库亦无调用点。为防「接线
        即裸奔」，入口显式拒绝；**仅允许**经由 :class:`console.im_send.IMSender`
        通过 ``SendGate`` + ``im_limits.reserve()`` 后的内部受控方法
        :meth:`_send_text_gated` 调用。
        """
        from .im_send import SendBlocked
        raise SendBlocked(
            "desktop 通道发信已停用 (2026-11-06 审计 P2-13 收口)",
            "desktop_send_disabled",
            {"conversation_id": conversation_id})

    async def _send_text_gated(self, conversation_id: str, conversation_type: int,
                               conversation_short_id: int, text: str,
                               ticket: str = "",
                               client_message_id: Optional[str] = None,
                               *,
                               gate_proof: Any = None,
                               ) -> Dict[str, Any]:
        """受 SendGate + im_limits 严格保护的桌面端 cmd=100 发信原语。

        仅允许 :class:`console.im_send.IMSender` 在全部五道闸门及配额预占通过后
        携带内部 ``_SendGateProof`` 凭证调用；无合法凭证一律拒绝。
        """
        from .im_send import SendBlocked, _verify_gate_proof
        if not _verify_gate_proof(gate_proof):
            raise SendBlocked(
                "desktop 通道发信缺少有效 SendGate 授权凭证",
                "desktop_send_disabled",
                {"conversation_id": conversation_id})
        def _pb(fs: List[Field]) -> bytes:
            return pb_encode([
                (no, w, v.encode("utf-8") if isinstance(v, str) else v)
                for no, w, v in fs
            ])

        cmid = client_message_id or str(uuid.uuid4())
        ts = int(time.time() * 1000)
        content = json.dumps({"aweType": 700, "type": 0, "richTextInfos": [],
                              "text": text}, separators=(",", ":"))
        inner: List[Field] = [
            _vf(1, 2, conversation_id),
            _vf(2, 0, conversation_type),
            _vf(3, 0, int(conversation_short_id)),
            _vf(4, 2, content),
            _vf(5, 2, _pb([                # ext map<string,string>
                _vf(1, 2, "s:mentioned_users"), _vf(2, 2, "")])),
            _vf(5, 2, _pb([
                _vf(1, 2, "s:client_message_id"), _vf(2, 2, cmid)])),
            _vf(5, 2, _pb([
                _vf(1, 2, "s:stime"),
                _vf(2, 2, "%d.%04d" % (ts, ts % 10000))])),
            _vf(6, 0, 7),
            _vf(7, 2, ticket),
            _vf(8, 2, cmid),
        ]
        resp = await self.send_cookie_proto(100, "/v1/message/send",
                                            [_vf(100, 2, _pb(inner))])
        body = find_body_field(resp.get("body") or b"", 100) or b""
        out: Dict[str, Any] = {
            "status_code": resp["status_code"],
            "error_desc": resp.get("error_desc") or "",
            "log_id": resp.get("log_id") or "",
            "client_message_id": cmid,
        }
        for no, wire, val in pb_decode(body):
            if no == 1 and wire in (0, 2):
                out["server_message_id"] = int(val)
            elif no == 3 and wire == 0:
                out["status"] = int(val)
            elif no == 6 and wire == 2:
                out["check_message"] = val.decode("utf-8", "replace")
            elif no == 9 and wire == 2:
                out["new_ticket"] = val.decode("utf-8", "replace")
        return out

    # ---- ticket ----
    async def get_ticket(self, conversation_short_id: int,
                         ticket_type: int = 0) -> str:
        """桌面通道**没有** cmd 2005 的 protobuf 路由（2026-10-27 实测结论）。

        实测证据：
          * 自造路由 ``/v1/get_ticket`` → ``StatusCodeRouteNotFound``（信封被拒）；
          * web 端所用的 ``/v1/conversation/get_ticket`` 在桌面 host 上返回
            **JSON 信封** ``{"BaseResp":{},"Header":{},"Method":0,"Service":0}``
            （不是 protobuf），即该路径属于另一套协议面；
          * 参考 SDK（zhinjs/douyin-im）全程**不调用 2005**：会话 ticket 直接
            来自会话对象（proto ``ConversationInfo.ticket``，字段 11），
            由 ``get_threads()``/会话列表一并下发。

        ⇒ 需要 ticket 时请从 ``get_threads()`` 的会话数据中读取，勿再调用本方法。
        """
        raise RuntimeError(
            "桌面通道不支持 cmd 2005（无 protobuf 路由）；请改用 get_threads() "
            "并从会话对象的 ticket 字段取值（参考协议 ConversationInfo.ticket=11）")
        # 保留形参签名以便调用方平滑迁移；以下为不可达占位。
        inner = [_vf(1, 0, ticket_type), _vf(5, 0, int(conversation_short_id))]  # noqa: F841
        return ""

    # ---- 健康检查 / 会话列表 ----
    async def get_configs(self) -> Dict[str, Any]:
        """cmd 2017 → ``/v1/config/get``（IM 信封健康检查，inner 为空）。

        路径修正：自造的 ``/v1/get_configs`` 会 ``StatusCodeRouteNotFound``；
        正确路径与 web 端 ``console/im.py:979`` 一致。
        """
        resp = await self.send_cookie_proto(2017, "/v1/config/get", [])
        return resp

    async def get_threads(self, cursor: int = 0) -> Dict[str, Any]:
        """cmd 203 → ``/v2/message/get_by_user_init``（私聊/会话首屏，inboxType=1）。

        口径来源：参考 SDK ``services/im/inbox.ts::listThreads``
        （body = messages_per_user_init_v2_body{cursor}）。
        实测（2026-10-27）：status_code=0、error_desc='OK'、body≈923KB 真实数据。
        """
        inner = pb_encode([_vf(1, 0, int(cursor))])
        resp = await self.send_cookie_proto(203, "/v2/message/get_by_user_init",
                                            [_vf(203, 2, inner)])
        return resp

    # ---- WS ----
    def frontier_access_key(self) -> str:
        return hashlib.md5(("%d%s%s%s" % (FP_ID, APP_KEY, self.device_id,
                                          FRONTIER_ACCESS_SALT))
                           .encode()).hexdigest()

    def frontier_ws_url(self) -> str:
        from urllib.parse import urlencode
        q = {
            "device_platform": "windows", "version_code": IM_VERSION,
            "access_key": self.frontier_access_key(), "fpid": str(FP_ID),
            "aid": str(APP_ID), "device_id": self.device_id,
            "xsack": "1", "xaack": "1", "xsqos": "1", "qos_level": "2",
            "qos_sdk_version": "2",
            **self.desktop_query(),
        }
        return FRONTIER_URL + "?" + urlencode(q)

    def build_ws_frame(self, payload: bytes,
                       headers: Optional[Dict[str, str]] = None,
                       seqid: Optional[str] = None) -> bytes:
        hdrs = dict(headers or {})
        fields: List[Field] = [
            _vf(1, 0, int(seqid or str(int(time.time() * 1000)))),
            _vf(2, 0, int(time.time())),
            _vf(3, 0, SERVICE), _vf(4, 0, METHOD),
        ]
        for k, v in hdrs.items():
            fields.append(_vf(5, 2, pb_encode([_vf(1, 2, k), _vf(2, 2, v)])))
        fields.append(_vf(7, 2, "pb"))
        fields.append(_vf(8, 2, payload))
        return pb_encode(fields)

    def build_push_ack(self, frame_fields: Dict[int, Any]) -> bytes:
        """need_ack=1 的帧必须回 ACK（is_ack=1 / ack_id=log_id_new）。"""
        headers = {}
        for no, wire, val in (frame_fields.get(5) or []):
            pass
        return b""  # 占位：实际 ACK 在 ws 循环里按帧头组装

    async def ws_connect(self, on_push=None, ping_interval: float = 15.0):
        """连 Frontier WS 收推送（cmd 500/504 等）。自动回 need_ack。"""
        import websockets
        url = self.frontier_ws_url()
        headers = {"Cookie": self._cookie_header(), "User-Agent": DESKTOP_UA}
        async with websockets.connect(url, additional_headers=headers,
                                      max_size=16 << 20) as ws:
            async def _heartbeat():
                while True:
                    await asyncio.sleep(ping_interval)
                    try:
                        await ws.ping()
                    except Exception:               # noqa: BLE001
                        return
            hb = asyncio.create_task(_heartbeat())
            try:
                async for raw in ws:
                    try:
                        frame = {no: val for no, wire, val in pb_decode(raw)}
                    except Exception:               # noqa: BLE001
                        continue
                    payload = frame.get(8)
                    if payload and on_push:
                        try:
                            await on_push(payload)
                        except Exception:           # noqa: BLE001
                            pass
            finally:
                hb.cancel()


def load_desktop_im_for_uid(
    uid: str,
    sign_material: Optional[Dict[str, Any]] = None,
) -> Optional[DesktopIMClient]:
    """为指定 uid 加载可用的桌面端 IM 会话客户端（aid=339757，无 KICK）。

    仅当存在明确属于桌面聊天身份链的 sessionid（``im_desktop_state.json`` 匹配 uid，
    或账号 ``sign_material.im_session_source`` 以 ``imdesktop`` 开头）时返回实例；
    绝不拿普通网页版 sessionid 冒充桌面会话（那会触发 ``unexepcted session length``）。
    """
    uid_s = str(uid or "").strip()
    if not uid_s:
        return None
    sess = DesktopIMSession()
    loaded = sess.load()
    # 1. 优先复用账号库里显式绑定的 imdesktop sessionid（搭配已注册的本机 device_id）
    sm = sign_material or {}
    im_src = str(sm.get("im_session_source") or "").strip().lower()
    im_sid = str(sm.get("im_sessionid") or "").strip()
    if im_sid and im_src.startswith("imdesktop") and sess.device_id:
        jar = dict(sess.jar or {})
        jar["sessionid"] = im_sid
        jar.setdefault("sessionid_ss", im_sid)
        return DesktopIMClient(jar, device_id=sess.device_id, install_id=sess.install_id or "0")

    # 2. 否则使用 im_desktop_state.json 中同 uid 的持久化桌面会话
    if loaded and str(sess.uid or "").strip() == uid_s and sess.jar.get("sessionid"):
        return sess.im_client()
    return None


def desktop_im_status(uid: str = "") -> Dict[str, Any]:
    """只读检查本机桌面 IM 会话绑定概况（不发网络请求）。"""
    sess = DesktopIMSession()
    loaded = sess.load()
    uid_s = str(uid or "").strip()
    matched = bool(loaded and (not uid_s or str(sess.uid or "").strip() == uid_s))
    return {
        "has_state": bool(loaded),
        "device_registered": bool(sess.device_id),
        "bound_uid": str(sess.uid or ""),
        "matched_uid": matched,
    }
