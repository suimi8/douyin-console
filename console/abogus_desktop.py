# -*- coding: utf-8 -*-
"""a_bogus（jumpbyte-desktop 变体）纯 Python 实现。

来源：参考 SDK（zhinjs/douyin-im）`src/anti-bot/aBogus.ts` 的
`generateJumpbyteABogus`（已与官方桌面客户端 1.0.1.7 核心核对）。
本文件是逐语句移植：不含网络调用、无外部运行时依赖；正确性由
``tests/test_abogus_desktop.py`` 用同一实现生成的固定向量逐字节校验。

为什么必须要有它（2026-10-27 实测结论）：
``imdesktop.douyin.com`` 的受保护 passport 接口（``send_code`` /
``sms_login`` 等）**必须携带 a_bogus**。缺失时服务端不会返回参数错误，
而是伪装成 ``error_code=7 访问太频繁``——这正是 10-23 起桌面短信登录
一直被误判为「限频/风控」的真正原因（同设备同号码补上 a_bogus 后
立即 success）。
"""
import os
from typing import Callable, Dict, List, Optional

SALT = "dhzx"
_TABLE_S3 = ("ckdp1h4ZKsUB80/Mfvw36XIgR25+WQAlEi7NLboqYTOPuzmFjJnryx9"
             "HVGDaStCe")
_TABLE_S4 = ("Dkdpgh2ZmsQB80/MfvV36XI1R45-WUAlEixNLwoqYTOPuzKFjJnry79"
             "HbGcaStCe")
_FIXED_FINGERPRINT = "784|943|1707|1019|1707|1019|1707|1067|MacIntel"
_EPOCH_BASE_MS = 1721836800000
_BUCKET_MS = 1209600000


# ---------------------------------------------------------------- wire 编码
def js_form_encode(value: str) -> str:
    """JS ``URLSearchParams`` 编码口径：字母数字与 ``*-._`` 原样，空格→``+``。

    a_bogus 必须对「最终上线字节」计算，因此请求 URL 与它的输入必须用
    同一套编码（参考实现用 ``new URLSearchParams(query).toString()``）。
    """
    out = []
    for ch in str(value):
        if ch.isascii() and (ch.isalnum() or ch in "*-._"):
            out.append(ch)
        elif ch == " ":
            out.append("+")
        else:
            out.extend("%%%02X" % b for b in ch.encode("utf-8"))
    return "".join(out)


def wire(pairs: Dict[str, str]) -> str:
    """按插入顺序把 query/body 编成 form wire（与官方同口径）。"""
    return "&".join("%s=%s" % (js_form_encode(k), js_form_encode(v))
                    for k, v in pairs.items())


# ---------------------------------------------------------------- SM3（移植）
def _rotl(x: int, n: int) -> int:
    n %= 32
    return ((x << n) | (x >> ((32 - n) % 32))) & 0xFFFFFFFF


def _tj(j: int) -> int:
    """与参考 a_bogus.js / bdms 内嵌 SM3 一致（非国标 Tj 低段常量）。"""
    return 2043430169 if j < 16 else 2055708042


def _ff(j: int, a: int, b: int, c: int) -> int:
    if j < 16:
        return (a ^ b ^ c) & 0xFFFFFFFF
    return ((a & b) | (a & c) | (b & c)) & 0xFFFFFFFF


def _gg(j: int, a: int, b: int, c: int) -> int:
    if j < 16:
        return (a ^ b ^ c) & 0xFFFFFFFF
    return ((a & b) | ((~a & 0xFFFFFFFF) & c)) & 0xFFFFFFFF


def _expand(block: List[int]) -> List[int]:
    w = [0] * 132
    for i in range(16):
        w[i] = ((block[4 * i] << 24) | (block[4 * i + 1] << 16)
                | (block[4 * i + 2] << 8) | block[4 * i + 3]) & 0xFFFFFFFF
    for i in range(16, 68):
        t = w[i - 16] ^ w[i - 9] ^ _rotl(w[i - 3], 15)
        t = (t ^ _rotl(t, 15) ^ _rotl(t, 23)) & 0xFFFFFFFF
        w[i] = (t ^ _rotl(w[i - 13], 7) ^ w[i - 6]) & 0xFFFFFFFF
    for i in range(64):
        w[i + 68] = (w[i] ^ w[i + 4]) & 0xFFFFFFFF
    return w


class _Sm3:
    """逐语句移植参考实现的 SM3（含其 fill/分块细节，保持字节一致）。"""

    def __init__(self) -> None:
        self._reg: List[int] = []
        self._chunk: List[int] = []
        self._size = 0
        self._reset()

    def _reset(self) -> None:
        self._reg = [1937774191, 1226093241, 388252375, 3666478592,
                     2842636476, 372324522, 3817729613, 2969243214]
        self._chunk = []
        self._size = 0

    def _write(self, data: List[int]) -> None:
        self._size += len(data)
        r = 64 - len(self._chunk)
        if len(data) < r:
            self._chunk = self._chunk + data
            return
        self._chunk = self._chunk + data[:r]
        while len(self._chunk) >= 64:
            self._compress(self._chunk)
            if r < len(data):
                self._chunk = data[r:min(r + 64, len(data))]
            else:
                self._chunk = []
            r += 64

    def sum(self, data: List[int]) -> List[int]:                # noqa: A003
        self._reset()
        if data:
            self._write(data)
        self._fill()
        for i in range(0, len(self._chunk), 64):
            self._compress(self._chunk[i:i + 64])
        out = [0] * 32
        for i in range(8):
            c = self._reg[i]
            out[4 * i + 3] = c & 255
            c >>= 8
            out[4 * i + 2] = c & 255
            c >>= 8
            out[4 * i + 1] = c & 255
            c >>= 8
            out[4 * i] = c & 255
        self._reset()
        return out

    def _fill(self) -> None:
        bit_len = 8 * self._size
        self._chunk.append(128)
        e = len(self._chunk) % 64
        while 64 - e < 8:
            e -= 64
        while e < 56:
            self._chunk.append(0)
            e += 1
        n = bit_len // 0x100000000
        for i in range(4):
            self._chunk.append((n >> (8 * (3 - i))) & 255)
        low = bit_len % 0x100000000
        for i in range(4):
            self._chunk.append((low >> (8 * (3 - i))) & 255)

    def _compress(self, block: List[int]) -> None:
        w = _expand(block)
        r = list(self._reg)
        for j in range(64):
            o = _rotl(r[0], 12) + r[4] + _rotl(_tj(j), j)
            o = _rotl(o & 0xFFFFFFFF, 7)
            i = (o ^ _rotl(r[0], 12)) & 0xFFFFFFFF
            u = (_ff(j, r[0], r[1], r[2]) + r[3] + i
                 + w[j + 68]) & 0xFFFFFFFF
            c = (_gg(j, r[4], r[5], r[6]) + r[7] + o + w[j]) & 0xFFFFFFFF
            r[3] = r[2]
            r[2] = _rotl(r[1], 9)
            r[1] = r[0]
            r[0] = u
            r[7] = r[6]
            r[6] = _rotl(r[5], 19)
            r[5] = r[4]
            r[4] = (c ^ _rotl(c, 9) ^ _rotl(c, 17)) & 0xFFFFFFFF
        for a in range(8):
            self._reg[a] = (self._reg[a] ^ r[a]) & 0xFFFFFFFF


def _utf8(text: str) -> List[int]:
    """``encodeUtf8ForSm3`` 的净效果即 UTF-8 字节序列。"""
    return list(text.encode("utf-8"))


def _sm3(data) -> List[int]:
    return _Sm3().sum(_utf8(data) if isinstance(data, str) else list(data))


# ---------------------------------------------------------------- jumpbyte
def _lm_str_encode(data: List[int], table: str) -> str:
    """注意：参考实现的分组条件是 ``i < bytes.length / 3``（JS 浮点比较），
    因此**带余数的末组也会被处理**，缺位按 ``undefined & 255 == 0`` 计；
    这正是官方产物长度固定 196/192 而非自然截断的原因。
    """
    out = ""
    total = len(data)
    groups = (total + 2) // 3          # == ceil(total / 3)
    for i in range(groups):
        b1 = (data[3 * i] if 3 * i < total else 0) & 255
        b2 = (data[3 * i + 1] if 3 * i + 1 < total else 0) & 255
        b3 = (data[3 * i + 2] if 3 * i + 2 < total else 0) & 255
        big = (b1 << 16) | (b2 << 8) | b3
        out += table[(big & 0xFC0000) >> 18]
        out += table[(big & 0x3F000) >> 12]
        out += table[(big & 0xFC0) >> 6]
        out += table[big & 0x3F]
    rem = total % 3
    if rem == 1:
        out = out[:-2] + "=="
    elif rem == 2:
        out = out[:-1] + "="
    return out


def _jumpbyte_sbox(key: List[int]) -> List[int]:
    values = [255 - i for i in range(256)]
    previous = 0
    for i in range(256):
        previous = (previous * values[i] + previous
                    + key[i % len(key)]) % 256
        values[i], values[previous] = values[previous], values[i]
    return values


def _jumpbyte_garble(sbox: List[int], data: List[int]) -> List[int]:
    previous = 0
    out = []
    for index, value in enumerate(data):
        cursor = (index + 1) % 256
        previous = (previous + sbox[cursor]) % 256
        old = sbox[cursor]
        sbox[cursor] = sbox[previous]
        sbox[previous] = old
        out.append(value ^ sbox[(sbox[cursor] + old) % 256])
    return out


def _jumpbyte_expand(prefix: List[int], data: List[int],
                     random: Callable[[], float]) -> List[int]:
    out = list(prefix)
    for i in range(0, len(data), 3):
        if i + 2 >= len(data):
            out.extend(data[i:])
            break
        value = int(random() * 1000) & 255
        first, second, third = data[i], data[i + 1], data[i + 2]
        out.append((value & 145) | (first & 110))
        out.append((value & 66) | (second & 189))
        out.append((value & 44) | (third & 211))
        out.append((first & 145) | (second & 66) | (third & 44))
    return out


def _jumpbyte_header(random: Callable[[], float]) -> List[int]:
    first = int(random() * 65535) & 255
    second = int(random() * 40)
    return [(first & 170) | (3 & 85),
            (first & 85) | (3 & 170),
            (second & 170) | (82 & 85),
            (second & 85) | (82 & 170)]


def _jumpbyte_random_prefix(random: Callable[[], float]) -> List[int]:
    first = int(random() * 65535)
    low = first & 255
    high = (first >> 8) & 255
    second = int(random() * 240)
    third = (int(random() * 255) & 77) | 2 | 16 | 32 | 128
    return [(low & 170) | (1 & 85),
            (low & 85) | (1 & 170),
            (high & 170) | (0 & 85),
            (high & 85) | (0 & 170),
            (second & 170) | (1 & 85),
            (second & 85) | (1 & 170),
            (third & 170) | (0 & 85),
            (third & 85) | (0 & 170)]


def _byte_at(value: int, index: int) -> int:
    return (int(value) >> (index * 8)) & 255


def _write_int32_le(target: List[int], offset: int, value: int) -> None:
    for i in range(4):
        target[offset + i] = (value >> (i * 8)) & 255


def _crypto_random_float() -> float:
    """与官方核心同口径：64 位大端随机数取高 53 位。"""
    return (int.from_bytes(os.urandom(8), "big") >> 11) / 0x20000000000000


_CHECKSUM_INDEXES = (
    list(range(0, 24)) + [25, 26, 27, 29, 30, 31]
    + list(range(33, 49)) + [50, 51, 53, 54]
)
_ORDER = [9, 18, 30, 35, 47, 4, 44, 19, 10, 23, 12, 40, 25, 42, 3, 22, 38,
          21, 5, 45, 1, 29, 6, 43, 33, 14, 36, 37, 2, 46, 15, 48, 31, 26,
          16, 13, 8, 41, 27, 17, 39, 20, 11, 0, 34, 7, 50, 51, 53, 54]


def generate_jumpbyte_abogus(*, user_agent: str, query: str, body: str = "",
                             now_ms: Optional[int] = None,
                             random: Optional[Callable[[], float]] = None
                             ) -> str:
    """生成 desktop passport 的 a_bogus。

    :param user_agent: 与请求头完全一致的 UA（参与 SM3 摘要，必须匹配）。
    :param query: 最终上线 query（**已含** sign/qs/msToken，不含 a_bogus）。
    :param body: POST 的 form wire；GET 传空串。
    :param now_ms: 毫秒时间戳（默认当前时间；测试可注入）。
    :param random: ``() -> float`` 随机源（默认加密随机；测试可注入定种子）。
    """
    rand = random or _crypto_random_float
    now = int(now_ms if now_ms is not None else _time_ms())

    query_hash = _sm3(_sm3("%s%s" % (query, SALT)))
    body_hash = _sm3(_sm3("%s%s" % (body, SALT)))
    ua_hash = _sm3(_lm_str_encode(
        _jumpbyte_garble(_jumpbyte_sbox([0, 1, 0]), _utf8(user_agent)),
        _TABLE_S3))
    fixed = _utf8(_FIXED_FINGERPRINT)

    date_bucket = int((now - _EPOCH_BASE_MS) / _BUCKET_MS)
    first_time = now
    second_time = first_time - int(rand() * 10)
    prefix = _jumpbyte_random_prefix(rand)

    arr = [0] * 55
    arr[0] = 41
    arr[1] = date_bucket
    arr[2] = 5
    arr[3] = (first_time - second_time + 3) & 255
    for i in range(6):
        arr[4 + i] = _byte_at(first_time, i)
    arr[10] = 1
    arr[12] = 1
    arr[14] = 1
    arr[22] = query_hash[9]
    arr[23] = query_hash[18]
    arr[24] = 3
    arr[25] = query_hash[3]
    arr[26] = body_hash[10]
    arr[27] = body_hash[19]
    arr[28] = 4
    arr[29] = body_hash[4]
    arr[30] = ua_hash[11]
    arr[31] = ua_hash[21]
    arr[32] = 5
    arr[33] = ua_hash[5]
    for i in range(6):
        arr[34 + i] = _byte_at(second_time, i)
    arr[40] = 3
    _write_int32_le(arr, 41, 6241)
    _write_int32_le(arr, 45, 6383)
    last_time = _utf8("%d," % ((first_time + 3) & 255))
    arr[49] = len(fixed)
    arr[50] = len(fixed) & 255
    arr[51] = (len(fixed) >> 8) & 255
    arr[52] = len(last_time)
    arr[53] = len(last_time) & 255
    arr[54] = (len(last_time) >> 8) & 255

    checksum = 0
    for item in prefix:
        checksum ^= item
    for index in _CHECKSUM_INDEXES:
        checksum ^= arr[index]

    ordered = [arr[index] for index in _ORDER]
    payload = _jumpbyte_expand(prefix, ordered + fixed + last_time
                               + [checksum], rand)
    header = _jumpbyte_header(rand)
    encrypted = _jumpbyte_garble(_jumpbyte_sbox([211]), payload)
    return _lm_str_encode(header + encrypted, _TABLE_S4)


def _time_ms() -> int:
    import time
    return int(time.time() * 1000)


def seeded_random(seed: int) -> Callable[[], float]:
    """与向量生成脚本一致的 LCG（仅测试/对照用）。"""
    state = [seed & 0xFFFFFFFF]

    def _next() -> float:
        state[0] = (state[0] * 1664525 + 1013904223) & 0xFFFFFFFF
        return state[0] / 4294967296.0
    return _next