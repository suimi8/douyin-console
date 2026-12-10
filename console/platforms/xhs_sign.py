# -*- coding: utf-8 -*-
"""小红书 ``XYS_`` 签名引擎（静态复刻 ``ed.Pu / lz / xE`` + ``x-s-common`` 解码与漂移防护）。

移植并适配自独立小红书协议工作台：
  * ``json_body()`` / ``prepare()`` 是全模块唯一的 body 序列化入口（紧凑 JSON，与浏览器
    ``JSON.stringify`` 逐字节一致），严禁在下游再次 ``json.dumps`` 导致 ``x5`` 错配触发 406；
  * ``live_sign_params(xs_common)`` 实时解出线上 ``sign_ver / platform / app_id / web_build``，
    脏值或缺失时逐字段回退到常量，绝不抛异常；
  * ``check_xs_common(xs_common, cookie_str)`` 自检 ``x-s-common.x5`` 与 Cookie ``a1`` 是否同源
    （返回值中 ``x5`` / ``a1`` 自动脱敏）。
"""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Dict, List, Optional, Tuple

# ---- 版本 / 平台参数（回退默认值；线上权威值通过 live_sign_params() 实时提取）----
APP_ID = "xhs-pc-web"
SIGN_VER = "4.4.1"
PLATFORM = "Windows"

JSON_SEPARATORS = (",", ":")

# ---- ed.xE 复刻：乱序 base64 ----
CUSTOM_B64_TABLE = "ZmserbBoHQtNP+wOcza/LpngG8yJq42KWYj0DSfdikx3VT16IlUAFM97hECvuRX5"
_CHAR_TO_VAL = {ch: i for i, ch in enumerate(CUSTOM_B64_TABLE)}

_SIGN_VER_RE = re.compile(r"^\d+\.\d+\.\d+$")
_WEB_BUILD_RE = re.compile(r"^\d+(?:\.\d+)+$")


def _triplet_to_b64(v: int) -> str:
    return (
        CUSTOM_B64_TABLE[(v >> 18) & 63]
        + CUSTOM_B64_TABLE[(v >> 12) & 63]
        + CUSTOM_B64_TABLE[(v >> 6) & 63]
        + CUSTOM_B64_TABLE[v & 63]
    )


def b64_encode_custom(data: bytes | bytearray | List[int]) -> str:
    """乱序 base64 编码（字节数组 / bytes -> str）。"""
    n = len(data)
    rem = n % 3
    parts: List[str] = []
    limit = n - rem
    i = 0
    while i < limit:
        c = (
            ((data[i] << 16) & 0xFF0000)
            + ((data[i + 1] << 8) & 0xFF00)
            + (data[i + 2] & 0xFF)
        )
        parts.append(_triplet_to_b64(c))
        i += 3
    if rem == 1:
        a = data[n - 1]
        parts.append(CUSTOM_B64_TABLE[a >> 2] + CUSTOM_B64_TABLE[(a << 4) & 63] + "==")
    elif rem == 2:
        a = (data[n - 2] << 8) + data[n - 1]
        parts.append(
            CUSTOM_B64_TABLE[a >> 10]
            + CUSTOM_B64_TABLE[(a >> 4) & 63]
            + CUSTOM_B64_TABLE[(a << 2) & 63]
            + "="
        )
    return "".join(parts)


def b64_decode_custom(s: str) -> bytes:
    """乱序 base64 解码（str -> bytes）。"""
    s = (s or "").rstrip("=")
    buf = 0
    bits = 0
    out = bytearray()
    for ch in s:
        val = _CHAR_TO_VAL.get(ch)
        if val is None:
            continue
        buf = (buf << 6) | val
        bits += 6
        if bits >= 8:
            bits -= 8
            out.append((buf >> bits) & 0xFF)
    return bytes(out)


def encode_utf8(s: str) -> List[int]:
    """UTF-8 字符串转字节数组。"""
    return list(s.encode("utf-8"))


def md5_hex(s: str) -> str:
    """CryptoJS 标准 MD5 hex。"""
    return hashlib.md5(s.encode("utf-8")).hexdigest()


def json_body(body: Any) -> Tuple[str, str]:
    """全模块唯一的 body 序列化入口：返回 ``(body_str, body_type)``。

    ``body_str`` 既用于签名也必须原样用于发送，二者永不分叉。
    """
    if body is None:
        return "", ""
    if isinstance(body, dict):
        return json.dumps(body, separators=JSON_SEPARATORS, ensure_ascii=False), "object"
    if isinstance(body, list):
        return json.dumps(body, separators=JSON_SEPARATORS, ensure_ascii=False), "array"
    if isinstance(body, str):
        return body, "string"
    return "", ""


def prepare(sign_path: str, body: Any, body_str: Optional[str] = None) -> Dict[str, str]:
    """签名前置计算，一次成型（``sign_path`` 必须已含 query）。"""
    s, t = json_body(body)
    if body_str is not None:
        s = body_str
    c = sign_path + s
    return {
        "sign_path": sign_path,
        "body_str": s,
        "body_type": t,
        "c": c,
        "u": md5_hex(c),
        "p": md5_hex(sign_path),
    }


def build_xys_from(
    prep: Dict[str, str],
    mnsv2_value: str,
    platform: str = PLATFORM,
    sign_ver: str = SIGN_VER,
    app_id: str = APP_ID,
    ssk_sign: Optional[str] = None,
    ssk_key: Optional[str] = None,
) -> str:
    """使用 ``prepare()`` 结果与 ``mnsv2`` 输出组装 ``XYS_`` 签名。"""
    payload_obj: Dict[str, Any] = {
        "x0": sign_ver,
        "x1": app_id,
        "x2": platform,
        "x3": mnsv2_value,
        "x4": prep["body_type"],
        "x5": prep["u"],
    }
    if ssk_sign:
        payload_obj["x6"] = {ssk_key or app_id: ssk_sign}
    payload = json.dumps(payload_obj, separators=JSON_SEPARATORS)
    return "XYS_" + b64_encode_custom(encode_utf8(payload))


def build_xys(
    path: str,
    body: Any,
    mnsv2_value: str,
    platform: str = PLATFORM,
    sign_ver: str = SIGN_VER,
    app_id: str = APP_ID,
    ssk_sign: Optional[str] = None,
    ssk_key: Optional[str] = None,
    body_str: Optional[str] = None,
) -> Tuple[str, str, str]:
    """组装 ``XYS_`` 签名兼容壳，返回 ``(xs, u, p)``。"""
    prep = prepare(path, body, body_str=body_str)
    xs = build_xys_from(
        prep,
        mnsv2_value,
        platform=platform,
        sign_ver=sign_ver,
        app_id=app_id,
        ssk_sign=ssk_sign,
        ssk_key=ssk_key,
    )
    return xs, prep["u"], prep["p"]


def decode_xys(xs: str) -> Dict[str, Any]:
    """解码 ``XYS_`` 签名结构体。"""
    if not isinstance(xs, str) or not xs.startswith("XYS_"):
        raise ValueError("不是合法的 XYS_ 签名")
    return json.loads(b64_decode_custom(xs[4:]).decode("utf-8"))


def decode_xs_common(xs_common: Optional[str]) -> Dict[str, Any]:
    """解码 ``x-s-common``，返回 dict；解不出抛 ``ValueError``。"""
    if not xs_common:
        raise ValueError("x-s-common 为空")
    raw = b64_decode_custom(xs_common)
    end = raw.rfind(b"}")
    if end < 0:
        raise ValueError("x-s-common 解码后找不到 JSON 结束符")
    try:
        parsed = json.loads(raw[: end + 1].decode("utf-8", "replace"))
    except Exception as exc:
        raise ValueError(f"x-s-common 解码成功但 JSON 解析失败: {exc}") from exc
    if not isinstance(parsed, dict):
        raise ValueError("x-s-common 解码结果不是 JSON 对象")
    return parsed


def _sane_str(v: Any, maxlen: int = 64) -> str:
    if not isinstance(v, str):
        return ""
    s = v.strip()
    if not s or len(s) > maxlen:
        return ""
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in s):
        return ""
    return s


def live_sign_params(
    xs_common: Optional[str],
    fallback_ver: str = SIGN_VER,
    fallback_platform: str = PLATFORM,
    fallback_app_id: str = APP_ID,
) -> Dict[str, str]:
    """从实时 ``x-s-common`` 里提取签名参数，逐字段安全回退，绝不抛异常。"""
    out: Dict[str, str] = {
        "sign_ver": fallback_ver,
        "platform": fallback_platform,
        "app_id": fallback_app_id,
        "web_build": "",
        "source": "fallback",
    }
    try:
        d = decode_xs_common(xs_common)
        ver = _sane_str(d.get("x1"), 32)
        if _SIGN_VER_RE.match(ver):
            out["sign_ver"] = ver
            out["source"] = "live"
        plat = _sane_str(d.get("x2"))
        if plat:
            out["platform"] = plat
        app = _sane_str(d.get("x3"))
        if app:
            out["app_id"] = app
        build = _sane_str(d.get("x4"), 32)
        if _WEB_BUILD_RE.match(build):
            out["web_build"] = build
    except Exception:
        pass
    return out


def _cookie_value(cookie_str: Optional[str], name: str) -> str:
    for item in (cookie_str or "").split(";"):
        k, sep, v = item.partition("=")
        if sep and k.strip() == name:
            return v.strip()
    return ""


def _mask(v: Any) -> str:
    s = str(v or "")
    return f"{s[:8]}…({len(s)})" if s else ""


def check_xs_common(xs_common: Optional[str], cookie_str: Optional[str]) -> Dict[str, Any]:
    """自检 ``x-s-common`` 与 Cookie 的 ``a1`` 是否同源（脱敏输出，绝不抛异常）。"""
    out: Dict[str, Any] = {
        "ok": False,
        "reason": "",
        "x5": "",
        "a1": "",
        "sign_ver": "",
        "platform": "",
        "app_id": "",
        "web_build": "",
    }
    try:
        d = decode_xs_common(xs_common)
        x5 = str(d.get("x5") or "")
        a1 = _cookie_value(cookie_str, "a1")
        out["sign_ver"] = str(d.get("x1") or "")
        out["platform"] = str(d.get("x2") or "")
        out["app_id"] = str(d.get("x3") or "")
        out["web_build"] = str(d.get("x4") or "")
        out["x5"] = _mask(x5)
        out["a1"] = _mask(a1)
        if not x5:
            out["reason"] = "x-s-common 里没有 x5"
        elif not a1:
            out["reason"] = "Cookie 里没有 a1"
        elif x5 != a1:
            out["reason"] = "x-s-common 的 x5 与 Cookie 的 a1 不一致，两份头不是同一个会话的"
        else:
            out["ok"] = True
            out["reason"] = "x-s-common 与 Cookie 同源"
    except Exception as exc:
        out["reason"] = f"x-s-common 自检失败: {exc}"
    return out
