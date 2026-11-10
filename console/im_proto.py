"""抖音 IM 发信 protobuf body 编解码。

字段语义以 **官方 protobufjs encoder 为唯一权威**
(`out/acrawler/f_0061c3_raw.js` module 49205 的 `SendMessageRequestBody.encode`)，
并由真实抓包样本 `out/har_send_req_fixed.bin` (1470 字节, POST /v1/message/send)
逐字节验证。

骨架(顶层 34 个字段,顺序敏感):
    f1  VARINT 100                    固定
    f2  VARINT 10072                  固定
    f3  LEN    "0.1.8"                协议版本
    f4  LEN    b""                    保留位
    f5  VARINT 3                      固定
    f6  VARINT 0                      固定
    f7  LEN    "0d50935:feat/pc-im-group"
    f8  LEN    <信封> -> f100 -> <消息体>
    f9  LEN    "0"
    f11 LEN    "douyin_pc"
    f14 LEN    "360000"
    f15 LEN    <kv>  x21              身份/浏览器指纹,每项 {f1 key, f2 value}
    f18 VARINT 1
    f21 LEN    "douyin_web"
    f22 LEN    "web_sdk"

消息体(f8.f100 = SendMessageRequestBody,官方字段名):
    f1 conversation_id        LEN    "0:1:<selfUid>:<peerUid>"
    f2 conversation_type      VARINT 1
    f3 conversation_short_id  VARINT int64
    f4 content                LEN    ★ **明文 JSON**, 不是密文
    f5 ext                    LEN    <kv> x3  s:mentioned_users/s:client_message_id/s:stime
    f6 message_type           VARINT 7 (文本)
    f7 ticket                 LEN    ★ 服务端下发的会话票据(121 字符), 原样回传
    f8 client_message_id      LEN    uuid4
    f9 mentioned_users        VARINT repeated int64
    f10 ignore_badge_count    VARINT bool
    f11 ref_msg_info          LEN    嵌套消息

⚠ 两条曾经的错误判定, 已于 2026-10-18 由 HAR + 官方 schema 推翻:

1. **正文没有加密。** f4 `content` 是明文 string, 实测值形如
   `{"aweType":700,"type":0,"richTextInfos":[],"text":"..."}`, 中文直接可读。
   → roadmap 项「B-1b 攻消息正文加密」前提错误, 已作废。

2. **f7 不是密文, 是 ticket。** 代码路径可追:
   `f_0062a8_raw.js`  `SendMessage({ticket: a.ticket})`
   `f_0061c3_raw.js`  `fromServerConversation: r.ticket = t.ticket`
   HAR 字节级验证: `get_info_list` 响应 `#6→#610→#1→#4` 的 ticket 与
   `message/send` 请求体 `#7` **逐字节完全一致**。客户端不解密, 原样回传。

ticket 获取路径 (见 console/im.py 的 ``IMClient.fetch_ticket``):
    首选 /v2/conversation/get_info_list 响应里顺带下发的那一个
    miss 时 /v1/conversation/get_ticket (IMCMD.GET_TICKET = 200)

实测 (2026-10-18): 以上两个只读端点与 /v1/message/send 均**不校验 a_bogus**,
仅凭 cookie 即可完成读取与发送。
"""
from __future__ import annotations

import json
import uuid
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

Field = Tuple[int, int, Any]

PROTO_VERSION = "0.1.8"
CHANNEL_TAG = "0d50935:feat/pc-im-group"
APP_NAME = "douyin_pc"
SDK_SOURCE = "douyin_web"
SDK_CHANNEL = "web_sdk"

CONV_TIMEOUT = "360000"

# 顶层固定值 (由 out/har_send_req_fixed.bin 逐字节读出)
F1_VERSION_INT = 100
F2_BUILD_INT = 10101          # 曾误记为 10019, HAR 实测 10072
F5_FLAGS = 3
F6_RESERVED = 0
F9 = "0"
F18 = 1

# 消息体 f6 message_type —— 文本消息实测值
MSG_TYPE_TEXT = 7             # 曾误记为 5
MSG_TYPE_IMAGE = 2
MSG_TYPE_ATTACH = 5



class ProtoError(ValueError):
    """protobuf 解析失败。"""


def read_varint(buf: bytes, i: int) -> Tuple[int, int]:
    val = 0
    shift = 0
    n = len(buf)
    while True:
        if i >= n:
            raise ProtoError("varint 越界 @%d" % i)
        c = buf[i]
        i += 1
        val |= (c & 0x7F) << shift
        if not (c & 0x80):
            return val, i
        shift += 7
        if shift > 63:
            raise ProtoError("varint 过长 @%d" % i)


def write_varint(v: int) -> bytes:
    if v < 0:
        raise ProtoError("varint 不支持负值: %d" % v)
    out = bytearray()
    while True:
        b = v & 0x7F
        v >>= 7
        if v:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def decode(buf: bytes) -> List[Field]:
    """解出有序字段列表;重复字段保持出现顺序。"""
    if not buf:
        return []
    out: List[Field] = []
    i = 0
    n = len(buf)
    while i < n:
        tag, i = read_varint(buf, i)
        fn, wt = tag >> 3, tag & 7
        if fn == 0:
            raise ProtoError("字段号 0 非法 @%d" % i)
        if wt == 0:
            v, i = read_varint(buf, i)
            out.append((fn, 0, v))
        elif wt == 1:
            if i + 8 > n:
                raise ProtoError("fixed64 越界")
            out.append((fn, 1, buf[i:i + 8]))
            i += 8
        elif wt == 5:
            if i + 4 > n:
                raise ProtoError("fixed32 越界")
            out.append((fn, 5, buf[i:i + 4]))
            i += 4
        elif wt == 2:
            ln, i = read_varint(buf, i)
            if i + ln > n:
                raise ProtoError("长度前缀越界 field=%d" % fn)
            out.append((fn, 2, buf[i:i + ln]))
            i += ln
        else:
            raise ProtoError("不支持的 wire type %d (field %d)" % (wt, fn))
    return out


def encode(fields: Iterable[Field]) -> bytes:
    out = bytearray()
    for fn, wt, val in fields:
        if wt == 0:
            out += write_varint((fn << 3) | 0)
            out += write_varint(val)
        elif wt == 1:
            out += write_varint((fn << 3) | 1)
            out += val
        elif wt == 5:
            out += write_varint((fn << 3) | 5)
            out += val
        elif wt == 2:
            out += write_varint((fn << 3) | 2)
            out += write_varint(len(val))
            out += val
        else:
            raise ProtoError("不支持的 wire type %d" % wt)
    return bytes(out)


def kv_with_field(field_no: int, key: str, value: Any) -> Field:
    v = value if isinstance(value, bytes) else str(value).encode("utf-8")
    return (field_no, 2, encode([(1, 2, key.encode("utf-8")), (2, 2, v)]))


def build_content_json(text: str, awe_type: int = 700,
                       rich_text_infos: Optional[Sequence[Any]] = None) -> str:
    """构造 f4 content —— **明文 JSON**, 无任何加密。

    实测样本(HAR /v1/message/send):
        {"aweType":700,"type":0,"richTextInfos":[],"text":"啥玩意儿  "}

    注意末尾两个空格是原文自带的, 不是格式问题。
    """
    return json.dumps(
        {
            "aweType": awe_type,
            "type": 0,
            "richTextInfos": list(rich_text_infos or ()),
            "text": text,
        },
        separators=(",", ":"), ensure_ascii=False)


def build_message_body(
    conversation_id: str,
    conversation_short_id: int,
    content: str,
    ticket: str,
    conversation_type: int = 1,
    message_type: int = MSG_TYPE_TEXT,
    client_message_id: Optional[str] = None,
    stime_ms: Optional[float] = None,
    mentioned_users: Sequence[str] = (),
    mention_empty: bool = True,
    ignore_badge_count: bool = False,
    ext_extra: Optional[Dict[str, str]] = None,
) -> bytes:
    """构造 f8.f100 (SendMessageRequestBody)。

    字段语义对齐官方 encoder, 见模块 docstring 的字段表。
    与旧版签名的 breaking change:

    ==================  ==========================  =====================
    旧参数               新参数                      说明
    ==================  ==========================  =====================
    ``conv_id: int``    ``conversation_id: str``    #1 是字符串 conv id
    ``peer_json``       ``content: str``            #4 是**明文正文**, 非对方资料
    ``content_cipher``  ``ticket: str``             #7 是**会话票据**, 非密文
    (硬编码 #2=2)       ``conversation_type``       实测值为 1
    (硬编码 #6=5)       ``message_type``            文本消息实测值为 7
    ==================  ==========================  =====================
    """
    cmid = client_message_id or str(uuid.uuid4())
    inner: List[Field] = [
        (1, 2, str(conversation_id).encode("utf-8")),      # conversation_id
        (2, 0, conversation_type),                         # conversation_type
        (3, 0, int(conversation_short_id)),                # conversation_short_id
        (4, 2, content.encode("utf-8")                     # content (明文)
         if isinstance(content, str) else content),
    ]
    if mention_empty:
        inner.append(kv_with_field(5, "s:mentioned_users", ""))
    for k, v in (ext_extra or {}).items():
        inner.append(kv_with_field(5, k, v))
    inner.append(kv_with_field(5, "s:client_message_id", cmid))
    if stime_ms is not None:
        inner.append(kv_with_field(5, "s:stime", "%.4f" % stime_ms))
    inner.append((6, 0, message_type))                     # message_type
    if ticket:
        inner.append((7, 2, ticket.encode("utf-8")))        # ticket
    inner.append((8, 2, cmid.encode("utf-8")))             # client_message_id
    for uid in (mentioned_users or ()):
        inner.append((9, 0, int(uid)))                     # mentioned_users
    if ignore_badge_count:
        inner.append((10, 0, 1))                           # ignore_badge_count
    return encode([(100, 2, encode(inner))])



def default_kv_pairs(device_id: str = "", user_agent: str = "",
                     identity_security_token: str = "",
                     screen_width: int = 1707, screen_height: int = 1067,
                     referer: str = "",
                     timezone_name: str = "Asia/Shanghai",
                     retry_times: int = 0) -> List[Field]:
    """顶层 f15 指纹 kv 列表, **20 项, 顺序与真实抓包完全一致**。

    (此前只列了 13 项, 漏掉 browser_online / screen_* / referer /
     timezone_name / deviceId / is-retry 六项, 且 browser_version 的值
     曾误写成完整 UA —— 真实值是从 UA 里剥掉 ``Mozilla/`` 前缀的版本串。)
    """
    uv = (user_agent or "").removeprefix("Mozilla/")
    pairs = [
        ("identity_security_token", identity_security_token),
        ("identity_security_device_id", device_id),
        ("identity_security_aid", b""),
        ("session_aid", "6383"),
        ("session_did", "0"),
        ("app_name", APP_NAME),
        ("priority_region", "cn"),
        ("user_agent", user_agent),
        ("cookie_enabled", "true"),
        ("browser_language", "zh-CN"),
        ("browser_platform", "Win32"),
        ("browser_name", "Mozilla"),
        ("browser_version", uv),
        ("browser_online", "true"),
        ("screen_width", screen_width),
        ("screen_height", screen_height),
        ("referer", referer),
        ("timezone_name", timezone_name),
        ("deviceId", "0"),
        ("is-retry", retry_times),
    ]
    return [kv_with_field(15, k, v) for k, v in pairs]



_SEQ = {"v": 10001}


def next_seq() -> int:
    """Request.f2 = sequence_id：SDK 起点 10001、每请求 +1（f_001ea5 @33910）。"""
    _SEQ["v"] += 1
    return _SEQ["v"]


def build_send(
    conversation_id: str,
    conversation_short_id: int,
    content: str,
    ticket: str = "",
    conversation_type: int = 1,
    message_type: int = MSG_TYPE_TEXT,
    device_id: str = "",
    user_agent: str = "",
    client_message_id: Optional[str] = None,
    stime_ms: Optional[float] = None,
    mentioned_users: Sequence[str] = (),
    mention_empty: bool = True,
    ignore_badge_count: bool = False,
    ext_extra: Optional[Dict[str, str]] = None,
    extra_kv: Optional[List[Field]] = None,
) -> bytes:
    """构造完整发信 body(顶层信封 + f8.f100 消息体)。

    参数全部显式, 不含任何真实账号默认值。``content`` 是**明文 JSON 字符串**,
    可用 :func:`build_content_json` 构造。
    """
    body = build_message_body(
        conversation_id=conversation_id,
        conversation_short_id=conversation_short_id,
        content=content,
        ticket=ticket,
        conversation_type=conversation_type,
        message_type=message_type,
        client_message_id=client_message_id,
        stime_ms=stime_ms,
        mentioned_users=mentioned_users,
        mention_empty=mention_empty,
        ignore_badge_count=ignore_badge_count,
        ext_extra=ext_extra,
    )
    fields: List[Field] = [
        (1, 0, F1_VERSION_INT),
        (2, 0, next_seq()),
        (3, 2, PROTO_VERSION.encode("utf-8")),
        (4, 2, b""),
        (5, 0, F5_FLAGS),
        (6, 0, F6_RESERVED),
        (7, 2, CHANNEL_TAG.encode("utf-8")),
        (8, 2, body),
        (9, 2, F9.encode("utf-8")),
        (11, 2, APP_NAME.encode("utf-8")),
        (14, 2, CONV_TIMEOUT.encode("utf-8")),
    ]
    fields += (extra_kv if extra_kv is not None
               else default_kv_pairs(device_id, user_agent))
    fields += [
        (18, 0, F18),
        (21, 2, SDK_SOURCE.encode("utf-8")),
        (22, 2, SDK_CHANNEL.encode("utf-8")),
    ]
    return encode(fields)



def summarize(raw: bytes) -> Dict[str, Any]:
    """给 UI / 日志用的结构摘要。"""
    fields = decode(raw)
    out: Dict[str, Any] = {
        "bytes": len(raw),
        "fields": [{"no": f, "wire": w} for f, w, _ in fields],
    }
    for fn, wt, val in fields:
        if fn == 8 and wt == 2:
            inner = decode(val)
            for f2, w2, v2 in inner:
                if f2 == 100 and w2 == 2:
                    msg = decode(v2)
                    for f3, w3, v3 in msg:
                        if f3 == 7 and w3 == 2:
                            # #7 是服务端下发的会话票据 ticket，不是加密正文。
                            # 权威依据：官方 protobufjs encoder
                            #   f_0062a8_raw.js  SendMessage -> ticket: a.ticket
                            #   f_0061c3_raw.js  fromServerConversation -> r.ticket = t.ticket
                            # 票据由 get_info_list / get_ticket 下发，原样回传，
                            # 客户端不参与解密。正文 #4 content 是明文 JSON。
                            out["ticket_len"] = len(v3)
                            out["ticket"] = v3.decode("ascii", "replace")
                        if f3 == 1 and w3 == 2:
                            out["conv_id"] = v3.decode("utf-8", "replace")
                        if f3 == 4 and w3 == 2:
                            out["content_plaintext"] = v3.decode("utf-8", "replace")
    return out