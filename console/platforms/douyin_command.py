# -*- coding: utf-8 -*-
"""抖音口令（App 加密分享口令）的纯协议解析。

口令是服务端生成的随机串（例如 ``※※xxxxxxxxxxx︽︽`` 整段），客户端从不在本地解码：
App 用服务端下发的正则把口令子串抠出来，再请求
``GET /aweme/v2/platform/share/command/trans/`` 让服务端翻译成作品 schema。
该接口在网关层校验 App 签名头；这里用纯 Python 复刻其中的 X-Gorgon
（libmetasec_ml.so，抖音 Android 41.7.0 / 410701），所以整条链路只有
「本地签名 + 一次 HTTPS GET」，不需要 App、模拟器、浏览器或任何登录态。

请求契约（2026-12-25 实测，逆向记录见本地 ``_work/kouling_re/FINDINGS.md`` 第 10 节，不入库）：

* URL 参数 ``aid / channel / version_code / device_platform / device_type / device_id / command``
  必填；``version_name`` 可选，缺省时响应不带标题与封面。
* 请求头 ``User-Agent``（App 格式，其中第 5 段机型必须与 ``device_type`` 一致）、
  ``x-vc-bdturing-sdk-version``、``X-Gorgon``、``X-Khronos``；不需要 Cookie。
* ``device_id`` 必须是某一次真实安装的抖音 App 的设备号：网关直接丢弃 0 或缺省值，
  业务层对不认识的设备号回 ``status_code=3020001`` + ``invalid_reason=shark_fail``，
  随机数字无效。它标识「一次安装」而不是账号，由管理员在平台配置
  （``platforms.douyin.command_device_id``）或环境变量 ``DY_DOUYIN_DEVICE_ID`` 提供，
  不得写进代码库。

调用方只需要三个函数：:func:`looks_like_command`（本地判断，零外呼）、
:func:`resolve`（分享文案 → 结构化结果）与 :func:`status`（是否已配置）。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import struct
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import urlencode

__all__ = [
    "SETTING_PATH",
    "ENV_DEVICE_ID",
    "x_gorgon",
    "java_regex",
    "candidates",
    "looks_like_command",
    "build_request",
    "parse_response",
    "resolve",
    "status",
]

# ------------------------------------------------------------------ 常量（抖音 Android 41.7.0 / 410701）
TRANS_HOST = "api5-normal-gl2.amemv.com"
TRANS_PATH = "/aweme/v2/platform/share/command/trans/"
SETTINGS_HOST = "aweme.snssdk.com"
SETTINGS_PATH = "/aweme/v2/platform/share/settings/"
SDK_VERSION = "4.2.4.cn"
DEFAULT_MODEL = "Pixel 6"
DEFAULT_UA = (
    "com.ss.android.ugc.aweme/410701 (Linux; U; Android 14; zh_CN_#Hans; %s; "
    "Build/UP1A.231005.007; Cronet/TTNetVersion:e45ab5e2 2026-11-23 "
    "QuicVersion:d4c21923 2026-11-02)" % DEFAULT_MODEL
)
BASE_PARAMS: Tuple[Tuple[str, str], ...] = (
    ("aid", "1128"),
    ("channel", "douyinweb1_64"),
    ("version_code", "410700"),
    ("version_name", "41.7.0"),
    ("device_platform", "android"),
    ("device_type", DEFAULT_MODEL),
)

SETTING_PATH = "platforms.douyin.command_device_id"
ENV_DEVICE_ID = "DY_DOUYIN_DEVICE_ID"
_DEVICE_ID_RE = re.compile(r"^\d{15,20}$")

TIMEOUT_S = 15.0
MAX_BODY = 1 << 20
MAX_TEXT = 4000
MAX_CANDIDATES = 2          # 同一段文案可能命中多条正则，与 App 一致最多试两条
MIN_INTERVAL_S = 0.3        # 进程内两次转换请求的最小间隔，避免批量时打得太急
PATTERNS_TTL_S = 24 * 3600
PATTERNS_RETRY_S = 300
CACHE_TTL_OK = 600.0
CACHE_TTL_UNREACHABLE = 15.0
CACHE_MAX = 512

Transport = Callable[[str, Dict[str, str]], Tuple[int, bytes]]

# 服务端正则取不到时使用的内置包裹符（服务端下发列表里与字母数字口令有关的那些，
# 实测 2026-12-25；中文 / emoji 口令的长正则只由服务端列表提供）。
_CLASS_WRAPPERS = (
    "ωω|ÊÊ|ΨΨ|ΘΘ|ππ|ㄍㄍ|ΦΦ|ÑÑ|ŠŠ|▽▽|ÄÄ|ΔΔ|￠￠|ηη|Э|Ю|Я|д|ё|ζ|ξ|ǐ|爱|哈|喽|嗨|嗯|好|么|"
    "哒|吗|我|︽︽|∏∏|※※|➝➝|ǚǚ|бб|жж|ˇˇ|êê|йй|¥¥|^^"
)
_PAIR_WRAPPERS = (
    "%%", "ŠŠ", "ÊÊ", "฿฿", "ββ", "ΦΦ", "ππ", "ÑÑ", "ÀÀ", "ΔΔ", "ΣΣ", "ÄÄ", "▽▽", "ωω",
    "ΨΨ", "ηη", "￠￠", "ΘΘ", "ΞΞ", "ㄍㄍ", "αα", "$$",
)
FALLBACK_PATTERNS: Tuple[str, ...] = (
    # ※※…︽︽ 这一类：左右各是包裹符集合里的两个字符，两侧可以不同
    "[%s]([0-9a-zA-Z]{11,16})[%s]" % (_CLASS_WRAPPERS, _CLASS_WRAPPERS),
    "##([0-9a-zA-Z]{11,16})##",
    "#([0-9a-zA-Z]{11,16})#",
    "(€[0-9A-Za-z]{4}€[0-9A-Za-z]{7}€)",
) + tuple(
    "%s([0-9a-zA-Z]{11})%s" % (re.escape(w), re.escape(w)) for w in _PAIR_WRAPPERS
)

# ------------------------------------------------------------------ X-Gorgon（libmetasec_ml.so，41.7.0 / 410701）
def _ksa(key8: bytes) -> List[int]:
    """改过的 RC4 KSA：两个位置都写入原来的 S[j]，不是交换。"""
    s = list(range(256))
    j = 0
    for i in range(256):
        j = (j + s[i] + key8[i & 7]) & 0xFFFFFFFF
        t = s[j & 0xFF]
        s[i] = t
        s[j & 0xFF] = t
    return s


def _prga(s: List[int], data: bytes) -> bytearray:
    out = bytearray(len(data))
    i = j = 0
    for n, c in enumerate(data):
        i = (i + 1) & 0xFF
        j = (j + s[i]) & 0xFFFFFFFF
        t = s[j & 0xFF]
        s[i] = t
        s[j & 0xFF] = t
        out[n] = s[(t + t) & 0xFF] ^ c
    return out


def _rev8(b: int) -> int:
    r = 0
    for _ in range(8):
        r = (r << 1) | (b & 1)
        b >>= 1
    return r


def x_gorgon(query: str, khronos: int, stub: str = "") -> str:
    """26 字节签名 → 52 个十六进制字符。

    ``query`` 是参与签名的查询串（不含问号），``khronos`` 是 X-Khronos 的秒级时间戳，
    ``stub`` 是 POST 请求体 MD5 的十六进制形式（GET 请求留空）。前 6 个字节是
    ``84 04 P0 P1 44 01``，P0 / P1 只需与密钥流里对应的两个字节保持一致。
    """
    try:
        body4 = bytes.fromhex(stub)[:4] if len(stub) >= 8 else b""
    except ValueError:
        body4 = b""
    body4 = (body4 + b"\0\0\0\0")[:4]
    p0, p1 = 0x30, 0x8C
    plain = (hashlib.md5(query.encode()).digest()[:4] + body4 + b"\0\0\0\0"
             + b"\x00\x05\x0a\x04" + struct.pack(">I", khronos & 0xFFFFFFFF))
    buf = _prga(_ksa(bytes([0x4A, 0x44, 0x16, p1, 0x47, 0x6C, 0x01, p0])), plain)
    n = len(buf)
    for idx in range(n):
        b = ((buf[idx] >> 4) | (buf[idx] << 4)) & 0xFF
        if idx < n - 1:
            b ^= buf[idx + 1]
        elif idx != 0:
            b ^= buf[0]
        buf[idx] = (n ^ (~_rev8(b) & 0xFF)) & 0xFF
    return (bytes([0x84, 0x04, p0, p1, 0x44, 0x01]) + bytes(buf)).hex()


# ------------------------------------------------------------------ 口令子串提取（App 客户端逻辑的移植）
def java_regex(pattern: str) -> str:
    """把 Java 正则里的 ``\\x{...}`` 转成 Python 可用的转义，其余语法两边一致。"""
    out: List[str] = []
    i = 0
    while i < len(pattern):
        if pattern.startswith("\\x{", i):
            end = pattern.find("}", i + 3)
            if end < 0:
                out.append(pattern[i:])
                break
            cp = int(pattern[i + 3:end], 16)
            out.append("\\u%04X" % cp if cp <= 0xFFFF else "\\U%08X" % cp)
            i = end + 1
        else:
            out.append(pattern[i])
            i += 1
    return "".join(out)


_EMOJI_RE = re.compile(
    "(😁|😂|😃|😄|😆|😉|😋|😊|😌|😍|😘|😚|😜|😛|😝|😻|😸|😹|🙈|🚗|🚕|🚀|🌟|🌴|🌸|🌻|🍄|🍇|🍉|🍊|"
    "🍌|🍍|🍎|🍑|🍒|🍓|🍔|🍋|🍕|🍖|🍗|🍜|🍝|🍟|🍡|🍢|🍣|🍤|🍥|🍦|🍩|🍪|🍬|🍫|🍱|🍰|🎀|🎂|🎄|🎉|🐱|💰)"
)
_HINT_RE = re.compile(r"复制打开抖音|打开抖音.*阅读文章")
_URL_RE = re.compile(r"https?://", re.IGNORECASE)
_CJK_LO, _CJK_MID, _CJK_HI, _CJK_EDGE = 0x4E00, 0x8E00, 0x9E00, 0x5E00
_MULT = [53, 78, 55, 80, 57, 82, 59, 84, 61, 86, 63, 88, 65]
_ADD = [77, 54, 79, 56, 81, 58, 83, 60, 85, 62, 87, 64, 89]


def _weighted(cps: List[int]) -> List[int]:
    return [cps[i] * _MULT[i] + _ADD[i] for i in range(len(cps))]


def _check_9(cps: List[int]) -> bool:
    acc = 0
    for c in cps[:8]:
        acc ^= c - _CJK_LO
    return acc == cps[8] - _CJK_LO


def _check_10(cps: List[int]) -> bool:
    v = _weighted(cps[:8])
    alt = v[0] - v[1] + v[2] - v[3] + v[4] - v[5] + v[6] - v[7]
    if abs(alt) % 23 != (cps[8] - _CJK_LO) % 23:
        return False
    w = sum(k * v[k] for k in range(1, 8)) + 8 * cps[8]
    return (w % 16384) + _CJK_LO == cps[9]


def _check_16_rule4(cps: List[int]) -> bool:
    v = _weighted(cps[:13])
    alt = sum((1 if k % 2 == 0 else -1) * v[k] for k in range(13))
    if abs(alt) % 23 != (cps[13] - _CJK_LO) % 23:
        return False
    w = sum(k * v[k] for k in range(1, 13)) + 13 * cps[13]
    if (w % 16384) + _CJK_LO != cps[14]:
        return False
    return (sum(v) + cps[14]) % 23 == (cps[15] - _CJK_LO) % 23


def _check_16_xor(cps: List[int]) -> bool:
    acc = 0
    for c in cps[:15]:
        acc ^= c - _CJK_LO
    return acc % 23 == (cps[15] - _CJK_LO) % 23


def _check_rule2022(cps: List[int]) -> bool:
    """七字规则：前 6 字在 U+4E00..U+5E00，校验字在 U+8E00..U+9DFF。"""
    if len(cps) != 7 or not (_CJK_MID <= cps[6] <= _CJK_HI):
        return False
    acc = 0
    for c in cps[:6]:
        if not (_CJK_LO <= c <= _CJK_EDGE):
            return False
        acc ^= c - _CJK_LO
    return acc == ((cps[6] - _CJK_LO) ^ 16384)


def _is_rule2022_cp(c: int) -> bool:
    return _CJK_LO <= c <= _CJK_EDGE or _CJK_MID <= c <= _CJK_HI


def _esc(cps: List[int]) -> str:
    return "".join("\\u%04X" % c for c in cps)


def _utf8_units(text: str) -> List[int]:
    """App 里的手工 UTF-8 遍历：把文本还原成码点，途中遇到 4 字节序列（emoji 等）就直接放弃，
    后面的中文口令扫描拿不到任何字符。"""
    out: List[int] = []
    data = text.encode("utf-8", "surrogatepass")
    i, n = 0, len(data)
    while i < n:
        b = data[i]
        if b & 0x80 == 0:
            out.append(b)
            i += 1
        elif b & 0xE0 == 0xC0:
            out.append(((b & 31) << 6) | (data[i + 1] & 63))
            i += 2
        elif b & 0xF0 == 0xE0:
            out.append(((b & 15) << 12) | ((data[i + 1] & 63) << 6) | (data[i + 2] & 63))
            i += 3
        else:
            return []
    return out


def _scan_tail(units: List[int]) -> str:
    """从末尾往前攒连续的 CJK 字符，攒到 9 / 10 / 16 个时分别校验。"""
    buf: List[int] = []
    for c in reversed(units):
        if _CJK_LO <= c < _CJK_MID:
            buf.append(c)
        cand = buf[::-1]
        if len(buf) == 9 and _check_9(cand):
            return _esc(cand)
        if len(buf) == 10 and _check_10(cand):
            return _esc(cand)
        if len(buf) == 16:
            if _check_16_rule4(cand):
                return _esc(cand)
            if _check_16_xor(cand):
                return _esc(cand)
            break
    return ""


def new_rule_command(text: str) -> str:
    """App 内置规则的口令（七字 / 9 / 10 / 16 位中文、emoji 串）；不是这类口令时返回空串。

    中文口令按 App 的写法以 ``\\u4E00`` 形式的转义串作为 command 值；emoji 口令是
    文案里所有指定 emoji 的顺序拼接。
    """
    if not text:
        return ""
    cps = [ord(c) for c in text]
    rule_chars = [c for c in cps if _is_rule2022_cp(c)]
    for seven in (rule_chars[:7], rule_chars[-7:]):
        if len(seven) == 7 and _check_rule2022(seven):
            return "".join("\\u%x" % c for c in seven)
    units = _utf8_units(text)
    run: List[int] = []
    for c in units:
        if _CJK_LO <= c < _CJK_MID:
            run.append(c)
        if len(run) == 9 and _check_9(run):
            return _esc(run)
        if len(run) == 10 and _check_10(run):
            return _esc(run)
        if len(run) == 16:
            break
    tail = _scan_tail(units)
    if tail:
        return tail
    return "".join(m.group(0) for m in _EMOJI_RE.finditer(text))


def _clip(text: str) -> str:
    return text if len(text) <= MAX_TEXT else text[:MAX_TEXT // 2] + "\n" + text[-MAX_TEXT // 2:]


_COMPILED: Dict[str, Optional[re.Pattern]] = {}


def _compile(pattern: str) -> Optional[re.Pattern]:
    """服务端下发的正则按不可信数据处理：语法错误或超长的一律跳过。"""
    rx = _COMPILED.get(pattern)
    if rx is None and pattern not in _COMPILED:
        try:
            rx = re.compile(java_regex(pattern)) if 0 < len(pattern) <= 6000 else None
        except (re.error, ValueError, RecursionError, OverflowError):
            rx = None
        _COMPILED[pattern] = rx
        if len(_COMPILED) > 256:
            _COMPILED.clear()
            _COMPILED[pattern] = rx
    return rx


def candidates(text: str, patterns: Optional[List[str]] = None) -> List[str]:
    """一段分享文案里所有可能的口令子串（按命中顺序去重，末尾是内置规则口令）。"""
    s = _clip(str(text or ""))
    seen: List[str] = []
    for p in command_patterns() if patterns is None else patterns:
        rx = _compile(p) if isinstance(p, str) else None
        if rx is None:
            continue
        try:
            m = rx.search(s)
        except (re.error, RuntimeError):                         # 回溯失控等运行期异常
            m = None
        if m and m.group(0) not in seen:
            seen.append(m.group(0))
    rule = new_rule_command(s)
    if rule and rule not in seen:
        seen.append(rule)
    return seen


# ------------------------------------------------------------------ 服务端正则与设备号
_PAT_LOCK = threading.Lock()
_PAT: Dict[str, Any] = {"ts": 0.0, "list": None, "source": ""}


def _http_get(url: str, headers: Dict[str, str], timeout: float = TIMEOUT_S) -> Tuple[int, bytes]:
    """固定主机的只读 GET。不跟随跳转，响应体最多读 1 MB。-> (HTTP 状态, 响应体)。"""
    import httpx

    with httpx.Client(timeout=timeout, follow_redirects=False) as client:
        resp = client.get(url, headers=dict(
            headers, Accept="*/*", **{"Accept-Encoding": "identity"}))
        return int(resp.status_code), resp.content[:MAX_BODY]


def _fetch_patterns() -> List[str]:
    try:
        status, body = _http_get(
            "https://" + SETTINGS_HOST + SETTINGS_PATH,
            {"User-Agent": DEFAULT_UA, "Accept-Encoding": "identity"})
        data = json.loads(body.decode("utf-8")) if status == 200 and body else None
        raw = data.get("command_patterns") if isinstance(data, dict) else None
    except Exception:                                           # noqa: BLE001 - 取不到就用内置正则
        raw = None
    out: List[str] = []
    for p in raw[:100] if isinstance(raw, list) else []:
        if isinstance(p, str) and 0 < len(p) <= 6000 and p not in out:
            out.append(p)
    return out


def command_patterns(refresh: bool = False) -> List[str]:
    """服务端下发的口令正则（ShareSettings.command_patterns，该接口不需要签名）。

    进程内缓存 24 小时；取不到时退回内置的常见包裹符，5 分钟后再试。
    """
    with _PAT_LOCK:
        ttl = PATTERNS_TTL_S if _PAT["source"] == "server" else PATTERNS_RETRY_S
        if not refresh and _PAT["list"] is not None and time.time() - _PAT["ts"] < ttl:
            return list(_PAT["list"])
    fetched = _fetch_patterns()                                 # 网络调用不占着锁
    with _PAT_LOCK:
        if fetched:
            _PAT.update(ts=time.time(), list=fetched, source="server")
        elif _PAT["list"] is None:
            _PAT.update(ts=time.time(), list=list(FALLBACK_PATTERNS), source="fallback")
        return list(_PAT["list"])


def _valid_device_id(value: Any) -> str:
    s = str(value or "").strip()
    return s if _DEVICE_ID_RE.match(s) else ""


def _live_settings() -> Any:
    try:
        from .. import api as _api
        return _api._state.get("settings")
    except Exception:                                           # noqa: BLE001
        return None


def _setting_value(settings: Any) -> str:
    """设置中心里的原始值（可能为空或格式不对）；读不到按空处理。"""
    try:
        if settings is not None:
            value = settings.get(SETTING_PATH)
            return str(value).strip() if value else ""
    except Exception:                                           # noqa: BLE001
        pass
    return ""


def configured_device_id(settings: Any = None) -> Tuple[str, str]:
    """-> (device_id, 来源)。来源是 ``"settings"`` / ``"env"`` / ``""``；不可用时 device_id 为空串。

    设置中心里的值优先，其次才是环境变量 ``DY_DOUYIN_DEVICE_ID``。
    """
    dev = _valid_device_id(_setting_value(
        settings if settings is not None else _live_settings()))
    if dev:
        return dev, "settings"
    dev = _valid_device_id(os.environ.get(ENV_DEVICE_ID))
    return (dev, "env") if dev else ("", "")


def status() -> Dict[str, Any]:
    """口令精确解析是否可用。不回显设备号本身。

    ``reason``：``ok`` / ``not_configured``（从未填写）/ ``invalid``（填了但不是 15-20 位数字）。
    """
    settings = _live_settings()
    dev, source = configured_device_id(settings)
    if dev:
        reason = "ok"
    elif _setting_value(settings) or str(os.environ.get(ENV_DEVICE_ID) or "").strip():
        reason = "invalid"
    else:
        reason = "not_configured"
    return {"enabled": bool(dev), "source": source if dev else "", "reason": reason}


# ------------------------------------------------------------------ 请求与响应
def build_request(command: str, device_id: str,
                  now_ms: Optional[int] = None) -> Tuple[str, Dict[str, str]]:
    """-> (url, headers)。X-Gorgon 正是对 url 里问号后的查询串计算的。"""
    now_ms = int(time.time() * 1000) if now_ms is None else int(now_ms)
    now_s = now_ms // 1000
    per = [("command", command), ("support_type", "16"),
           ("clipboard_timestamp", str(now_ms)), ("patterns", '["email","datetime"]'),
           ("start_from", ""), ("_rticket", str(now_ms)), ("ts", str(now_s))]
    query = urlencode(list(BASE_PARAMS) + [("device_id", str(device_id))] + per)
    headers = {"User-Agent": DEFAULT_UA, "x-vc-bdturing-sdk-version": SDK_VERSION,
               "X-Gorgon": x_gorgon(query, now_s), "X-Khronos": str(now_s)}
    return "https://" + TRANS_HOST + TRANS_PATH + "?" + query, headers


def _first_url(obj: Any) -> str:
    if isinstance(obj, dict):
        obj = obj.get("url_list")
    if isinstance(obj, (list, tuple)):
        return next((str(u) for u in obj
                     if isinstance(u, str) and u.startswith(("http://", "https://"))), "")
    return ""


def _carrier(j: Dict[str, Any]) -> Dict[str, Any]:
    """command_gen_scene 是 JSON 字符串，其中的 carrier_dep_info 又是一层 JSON 字符串。"""
    try:
        gen = json.loads(j.get("command_gen_scene") or "{}")
        info = json.loads(gen.get("carrier_dep_info") or "{}") if isinstance(gen, dict) else {}
    except (TypeError, ValueError):
        return {}
    return info if isinstance(info, dict) else {}


def parse_response(j: Dict[str, Any], command: str = "") -> Dict[str, Any]:
    """把服务端应答归一成结构化结果；失败时带 ``reason_code``。

    ``command_invalid``：口令格式正确但服务端不认识（过期、复制不完整等）。
    ``command_device_rejected``：服务端不认可当前设备号（``shark_fail``）。
    结果里不带分享人的标识，只保留作品本身的信息。
    """
    out: Dict[str, Any] = {"ok": False, "command": command,
                           "status_code": j.get("status_code"),
                           "invalid_reason": j.get("invalid_reason")}
    schema = j.get("schema") if isinstance(j.get("schema"), str) else ""
    if str(j.get("status_code")) != "0" or j.get("invalid_command") or not schema:
        reason = str(j.get("invalid_reason") or "")
        out["reason_code"] = ("command_device_rejected" if reason == "shark_fail"
                              else "command_invalid")
        return out
    # 实测应答是 aweme://aweme/detail/<id>?…；链接形态 (?modal_id= / ?item_id=) 也一并认。
    m = (re.search(r"(?:aweme|snssdk\d+)://(?:aweme/)?detail/(\d+)", schema)
         or re.search(r"[?&](?:modal_id|item_id|aweme_id)=(\d{15,22})", schema))
    aweme_id = m.group(1) if m else ""
    title = author = cover = ""
    detail_kind = ""
    detail = j.get("schema_detail") if isinstance(j.get("schema_detail"), dict) else {}
    for kind, sub in detail.items():        # 形如 {"long_article": {...}}：键名就是对象类型
        if not isinstance(sub, dict):
            continue
        aweme_id = aweme_id or next((str(sub[k]) for k in ("article_id", "item_id", "aweme_id")
                                     if sub.get(k)), "")
        author_obj = sub.get("author") if isinstance(sub.get("author"), dict) else {}
        title = str(sub.get("title") or sub.get("desc") or "")[:300]
        author = str(sub.get("author_name") or author_obj.get("nickname") or "")[:100]
        cover = _first_url(sub.get("cover"))
        detail_kind = str(kind)
        break
    if not aweme_id and isinstance(j.get("extra_info"), dict):
        aweme_id = str(j["extra_info"].get("object_id") or "")
    carrier = _carrier(j)
    title = title or str(carrier.get("article_title") or "")[:300]
    out.update(
        ok=bool(aweme_id), aweme_id=aweme_id or None,
        schema_type=j.get("schema_type"), share_scene=j.get("share_scene"),
        detail_kind=detail_kind, title=title, author_name=author, cover=cover,
        aweme_type=carrier.get("aweme_type"), media_type=carrier.get("media_type"))
    if not aweme_id:
        out.update(ok=False, reason_code="command_unexpected")
    return out


# ------------------------------------------------------------------ 对外入口
_CACHE: Dict[Tuple[str, str], Tuple[float, Dict[str, Any]]] = {}
_CACHE_LOCK = threading.Lock()
_LAST_SEND = [0.0]


def _cache_get(key: Tuple[str, str], now: float) -> Optional[Dict[str, Any]]:
    with _CACHE_LOCK:
        hit = _CACHE.get(key)
        if not hit:
            return None
        ts, res = hit
        ttl = CACHE_TTL_OK if res.get("ok") else CACHE_TTL_UNREACHABLE \
            if res.get("reason_code") == "command_unreachable" else 60.0
        if now - ts > ttl:
            del _CACHE[key]
            return None
        return dict(res)


def _cache_put(key: Tuple[str, str], res: Dict[str, Any], now: float) -> None:
    with _CACHE_LOCK:
        _CACHE[key] = (now, dict(res))
        if len(_CACHE) > CACHE_MAX:
            for stale in sorted(_CACHE, key=lambda k: _CACHE[k][0])[:CACHE_MAX // 4]:
                del _CACHE[stale]


def reset_cache() -> None:
    """清空口令结果缓存与正则缓存（管理员改了设备号或想强制刷新时用）。"""
    with _CACHE_LOCK:
        _CACHE.clear()
    with _PAT_LOCK:
        _PAT.update(ts=0.0, list=None, fallback=False)


def _translate(command: str, device: str, transport: Optional[Transport]) -> Dict[str, Any]:
    url, headers = build_request(command, device)
    try:
        http_status, body = (_http_get if transport is None else transport)(url, headers)
    except Exception as exc:                                    # noqa: BLE001
        return {"ok": False, "command": command, "reason_code": "command_unreachable",
                "error": ("%s: %s" % (type(exc).__name__, exc))[:200]}
    try:
        data = json.loads(body.decode("utf-8")) if body else None
    except (UnicodeDecodeError, ValueError):
        data = None
    if not isinstance(data, dict):
        # 网关不放行时是 HTTP 200 + 0 字节，同样归为「暂时不可用」，稍后可重试
        return {"ok": False, "command": command, "reason_code": "command_unreachable",
                "http": http_status, "bytes": len(body)}
    return parse_response(data, command)


def looks_like_command(text: str) -> bool:
    """本地判断一段文案像不像口令分享（零外呼）：不含链接，且能抠出口令或带有口令提示语。"""
    s = str(text or "").strip()
    if not s or _URL_RE.search(s):
        return False
    return bool(_HINT_RE.search(s)) or bool(candidates(s))


def resolve(text: str, transport: Optional[Transport] = None, device: Optional[str] = None,
            patterns: Optional[List[str]] = None) -> Dict[str, Any]:
    """分享文案 → 结构化结果，不向调用方抛异常。

    ``ok=True`` 时带 ``aweme_id / title / author_name / cover / share_scene`` 等；
    否则带 ``reason_code``：

    * ``command_not_found``：文案里没有口令；
    * ``command_not_configured``：管理员还没有配置设备号；
    * ``command_invalid``：服务端不认识这条口令（已过期或复制不完整）；
    * ``command_device_rejected``：服务端不认可当前设备号；
    * ``command_unreachable``：转换接口暂时不可达（稍后可重试）。

    ``transport(url, headers) -> (status, body)`` 供测试注入；``device`` 省略时读配置。
    """
    now = time.time()
    cands = candidates(text, patterns)
    if not cands:
        return {"ok": False, "reason_code": "command_not_found", "candidates": []}
    base = {"candidates": cands}
    dev = configured_device_id()[0] if device is None else _valid_device_id(device)
    if not dev:
        return dict(base, ok=False, reason_code="command_not_configured", command=cands[0])
    last: Dict[str, Any] = {}
    for command in cands[:MAX_CANDIDATES]:
        key = (dev, command)
        res = _cache_get(key, now)
        if res is None:
            with _CACHE_LOCK:
                wait = MIN_INTERVAL_S - (time.time() - _LAST_SEND[0])
                _LAST_SEND[0] = time.time() + max(wait, 0.0)
            if wait > 0:
                time.sleep(wait)
            res = _translate(command, dev, transport)
            _cache_put(key, res, time.time())
        last = dict(res)
        if res.get("ok") or res.get("reason_code") != "command_invalid":
            break
    return dict(last, candidates=cands)
