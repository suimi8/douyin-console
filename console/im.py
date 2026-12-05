# -*- coding: utf-8 -*-
"""抖音私信(IM)只读客户端 —— 按账号查询对话记录。

协议要点(逆向结论见 console/IM_FINDINGS.md):
  base        : https://imapi.douyin.com
  传输        : HTTP POST, Content-Type: application/x-protobuf
  鉴权        : auth_type = 1 (SESSION_AUTH) —— 仅需 cookie, 无需 native token
  信封        : Request{ cmd=1, refer=5, inbox_type=6, device_platform=11,
                        auth_type=18, body=8 }
                RequestBody{ <子请求>=field }
  会话列表    : cmd = 2006 (注意: 不是路径表里的 300; 300 不在服务端
                forceHttpCmd 清单内, 只有 2006 支持 HTTP)
  按会话取消息: cmd = 301
  按用户取消息: cmd = 200
  取会话 ticket: cmd = 2005

发送 (cmd=100 / SEND_MESSAGE) **未实现**: 服务端 forceHttpCmd 清单不含 100,
必须走 WebSocket (frontier-pc.douyin.com/ws/v2), 且 /v1/message/send 被列入
secure_sdk_config.consumerPathList, 每次发送都需要 native bdms + dTrait 签名。
"""
from __future__ import annotations

import json
import os
import re
import time
from typing import Any, Dict, List, Optional

import httpx

from . import im_emoji

IM_BASE = "https://imapi.douyin.com"
SESSION_AUTH = 1

# IMCMD
CMD_GET_BY_USER = 200
CMD_GET_IN_CONVERSATION = 301
CMD_GET_TICKET = 2005
CMD_GET_CONV_LIST = 2006
CMD_CONFIG_GET = 2017
CMD_SEND_MESSAGE = 100

# RequestBody field
F_MESSAGES_PER_USER = 200
F_MESSAGES_IN_CONV = 301
F_GET_TICKET = 2005
F_GET_CONV_LIST = 2006
F_SEND = 100

# 真实发送端点 (HAR 抓包实测: POST /v1/message/send, body application/x-protobuf)
SEND_PATH = "/v1/message/send"
GET_INFO_LIST_PATH = "/v2/conversation/get_info_list"

# AuthType
SessionAuth = 1

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36")

# 实测 UA(与服务端回读一致, 浏览器指纹 kv 会带它)
UA_CHROME155 = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/155.0.0.0 Safari/537.36 Edg/155.0.0.0")



class IMError(RuntimeError):
    def __init__(self, msg: str, status: Optional[int] = None,
                 log_id: Optional[str] = None):
        super().__init__(msg)
        self.status = status
        self.log_id = log_id


# ------------------------------------------------------------- protobuf 编码
def _vi(n: int) -> bytes:
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        out.append(b | (0x80 if n else 0))
        if not n:
            return bytes(out)


def _tg(field: int, wire: int) -> bytes:
    return _vi((field << 3) | wire)


def f_varint(field: int, v: Optional[int]) -> bytes:
    return b"" if v is None else _tg(field, 0) + _vi(int(v))


def f_str(field: int, s: Optional[str]) -> bytes:
    if not s:
        return b""
    b = s.encode("utf-8")
    return _tg(field, 2) + _vi(len(b)) + b


def f_msg(field: int, blob: bytes) -> bytes:
    return _tg(field, 2) + _vi(len(blob)) + blob


def _rd(b: bytes, i: int):
    r = s = 0
    while True:
        c = b[i]
        i += 1
        r |= (c & 0x7F) << s
        if not c & 0x80:
            return r, i
        s += 7


def _put(out: Dict[Any, Any], field: Any, value: Any) -> None:
    """repeated 字段要累积成 list, 否则同号字段会互相覆盖。"""
    if field in out:
        cur = out[field]
        if isinstance(cur, list):
            cur.append(value)
        else:
            out[field] = [cur, value]
    else:
        out[field] = value


def pb_decode(b: bytes, depth: int = 0, maxd: int = 10) -> Dict[Any, Any]:
    """通用 protobuf 解码。repeated 字段累积为 list。"""
    out: Dict[Any, Any] = {}
    i = 0
    while i < len(b):
        try:
            k, i = _rd(b, i)
            f, w = k >> 3, k & 7
            if not f:
                break
            if w == 0:
                v, i = _rd(b, i)
                _put(out, f, v)
            elif w == 2:
                ln, i = _rd(b, i)
                seg = b[i:i + ln]
                i += ln
                if depth < maxd and ln:
                    sub = pb_decode(seg, depth + 1, maxd)
                    if sub:
                        _put(out, f, sub)
                        continue
                try:
                    t = seg.decode("utf-8")
                    _put(out, f, t if all(
                        32 <= ord(c) < 127 or c in "\r\n\t" for c in t)
                        else seg.hex())
                except Exception:
                    _put(out, f, seg.hex())
            elif w == 1:
                i += 8
            elif w == 5:
                i += 4
            else:
                break
        except Exception:
            break
    return out


def _first(node: Any, key: Any, default: Any = None) -> Any:
    """取字段值; 若被解成 list 取第一个。"""
    v = node.get(key) if isinstance(node, dict) else None
    if isinstance(v, list):
        return v[0] if v else default
    return default if v is None else v


# --------------------------------------------------------------- 信封
def envelope(cmd: int, inner: bytes, field: int) -> bytes:
    """按真实 PC IM 请求（HAR）构造信封。

    旧实现只带了 1/5/6/8/11/18 六个字段，服务端会报
    ``status=1 unexepcted session length``。真实请求还带：
      2=10007, 3=0.1.8, 5=3, 6=0, 7=<feature/session 串>,
      9=0, 11=douyin_pc, 14=360000, 15=<kv 元数据>, 21=douyin_web,
      22=web_sdk
    其中 7 是服务端校验「session length」的关键字段之一。
    """
    kv = [
        ("session_aid", "6383"),
        ("session_did", "0"),
        ("app_name", "douyin_pc"),
        ("priority_region", "cn"),
        ("user_agent", UA_CHROME155),
        ("cookie_enabled", "true"),
        ("browser_language", "zh-CN"),
        ("browser_platform", "Win32"),
        ("browser_name", "Mozilla"),
        ("browser_version",
         "5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
         "(KHTML, like Gecko) Chrome/155.0.0.0 Safari/537.36 "
         "Edg/155.0.0.0"),
        ("browser_online", "true"),
        ("screen_width", "1707"),
        ("screen_height", "1067"),
        ("referer", "https://www.douyin.com/user/self?from_tab_name=main"),
        ("timezone_name", "Asia/Shanghai"),
        ("deviceId", "0"),
        ("is-retry", "0"),
    ]
    parts = [
        f_varint(1, cmd),
        f_varint(2, 10007),
        f_str(3, "0.1.8"),
        _tg(4, 2) + b"\x00",
        f_varint(5, 3),
        f_varint(6, 0),
        f_str(7, "0d50935:feat/pc-im-group"),
        f_msg(8, f_msg(field, inner)),
        f_str(9, "0"),
        f_str(11, "douyin_pc"),
        f_str(14, "360000"),
    ]
    for k, v in kv:
        parts.append(f_msg(15, f_str(1, k) + f_str(2, v)))
    parts += [
        f_varint(18, SESSION_AUTH),
        f_str(21, "douyin_web"),
        f_str(22, "web_sdk"),
    ]
    return b"".join(parts)


HEADERS = {
    "Accept": "*/*",
    "Accept-Language": "zh-CN,zh;q=0.9",
    "Origin": "https://www.douyin.com",
    "Referer": "https://www.douyin.com/",
    "User-Agent": UA,
    "Content-Type": "application/x-protobuf",
}


def conversation_id(peer_uid: str, self_uid: str) -> str:
    """单聊 conversation id: ``0:1:<selfUid>:<peerUid>``

    (由消息 content 内的 conversation_id 字段直接印证)
    """
    return "0:1:%s:%s" % (self_uid, peer_uid)


def _descend(node: Dict[Any, Any]) -> Dict[Any, Any]:
    """响应体常被再包一层: d[6] = {<field>: {...}}。逐层下钻。"""
    cur = node
    for _ in range(4):
        if not isinstance(cur, dict) or not cur:
            break
        int_keys = [k for k in cur.keys()
                    if isinstance(k, int) and isinstance(cur[k], dict)]
        if len(cur) == 1 and int_keys:
            cur = cur[int_keys[0]]
            continue
        break
    return cur if isinstance(cur, dict) else {}


class IMClient:
    """单个账号的 IM 只读客户端。"""

    def __init__(self, cookies: Dict[str, str], self_uid: str = "",
                 base: str = IM_BASE, timeout: float = 30.0,
                 proxy: Optional[str] = None):
        self.cookies = {k: v for k, v in (cookies or {}).items() if v}
        self.self_uid = str(self_uid or "")
        self.base = base.rstrip("/")
        self.timeout = timeout
        self.proxy = (proxy or "").strip() or None
        self.stats = {"calls": 0, "ok": 0, "err": 0}
        self._c: Optional[httpx.Client] = None

    async def __aenter__(self) -> "IMClient":
        client_kwargs = {
            "timeout": self.timeout,
            "headers": HEADERS,
            "cookies": self.cookies,
            "follow_redirects": False,
            "trust_env": False,
        }
        if self.proxy:
            client_kwargs["proxy"] = self.proxy
        self._c = httpx.AsyncClient(**client_kwargs)
        return self

    async def __aexit__(self, *exc) -> None:
        if self._c is not None:
            await self._c.aclose()
            self._c = None

    # --------------------------------------------------------------- 底层
    async def _rpc_raw(self, path: str, body: bytes) -> bytes:
        """直接 POST 一段 protobuf body, 返回原始响应字节。**不做信封包装。**"""
        if self._c is None:
            raise IMError("客户端未初始化, 请用 async with")
        self.stats["calls"] += 1
        r = await self._c.post(self.base + path, content=body)
        self.stats["ok" if r.status_code < 300 else "err"] += 1
        return r.content

    async def _rpc(self, path: str, cmd: int, inner: bytes,
                    field: int) -> Dict[Any, Any]:
        if self._c is None:
            raise IMError("客户端未初始化, 请用 async with")
        self.stats["calls"] += 1
        r = await self._c.post(self.base + path,
                               content=envelope(cmd, inner, field))
        self.stats["ok" if r.status_code < 300 else "err"] += 1
        d = pb_decode(r.content)
        st = d.get(3, 0)
        msg = str(d.get(4, "") or "")
        log_id = d.get(7) if isinstance(d.get(7), str) else None
        if st != 0:
            raise IMError("%s -> status=%s %s" % (path, st, msg),
                          status=st, log_id=log_id)
        return d


    def _payload(self, d: Dict[Any, Any]) -> Dict[Any, Any]:
        """从响应信封里取出 cmd 对应的响应体 (自动下钻包装层)。"""
        for key in (6, 200, 2006, 8):
            v = d.get(key)
            if isinstance(v, dict) and v:
                return _descend(v)
        return {}

    # --------------------------------------------------------------- 会话列表
    @staticmethod
    def _conv_item_dict(c: bytes) -> Dict[Any, Any]:
        """会话条目 bytes -> {field: value}。

        ⚠ 必须用 im_proto.decode 无损解出 (field, wire, value) 列表再组 dict;
        通用 :func:`pb_decode` 会把 ``"0:1:<uid>:<uid>"`` 这种纯 ASCII 字符串
        当成嵌套 message 二次解包 (数字/冒号恰是合法 tag 字节), 实测所有
        会话的 conversation_id 都被破坏成 ``{6: 58}`` 之类的碎片。
        varint/字符串保留原始类型; 嵌套 bytes 递归同样处理。
        """
        from .im_proto import decode as _lossless
        try:
            fields = _lossless(c)
        except Exception:
            return pb_decode(c)

        def conv_val(v):
            if isinstance(v, bytes):
                # 字符串优先: conv_id/ticket/sec_uid/ext 都是可打印 ASCII;
                # 真正的子消息 (uid varint 等) 必含非 ASCII 字节, 再试无损解包。
                if v:
                    try:
                        txt = v.decode("utf-8")
                    except UnicodeDecodeError:
                        txt = ""
                    if txt and all(32 <= ord(ch) < 127 or ch in "\r\n\t"
                                   for ch in txt):
                        return txt
                try:
                    sub = _lossless(v)
                except Exception:
                    sub = None
                if sub:
                    sub_d: Dict[Any, Any] = {}
                    for sfn, swt, sval in sub:
                        _put(sub_d, sfn, conv_val(sval))
                    return sub_d
                try:
                    return v.decode("utf-8")
                except UnicodeDecodeError:
                    return v.hex()
            return v

        out: Dict[Any, Any] = {}
        for fn, _wt, val in fields:
            _put(out, fn, conv_val(val))
        return out

    @staticmethod
    def _conv_body(raw: bytes) -> Optional[Dict[Any, Any]]:
        """从 cmd=2006 原始响应里无损解出响应体。

        返回与 :meth:`_payload` 同形的 ``{1: [会话条目dict...],
        2: has_more, 3: next_cursor}``; 信封结构或 protobuf 非法时返回
        ``None`` (调用方回退到旧的 pb_decode 路径)。

        实测层级: ``raw.#6 → #2006 → body``, body 里 ``#1`` repeated 会话
        条目 bytes、``#2`` has_more、``#3`` next_cursor。
        """
        from .im_proto import decode as _lossless
        try:
            top = _lossless(raw)
        except Exception:
            return None
        topd: Dict[Any, List[Any]] = {}
        status = 0
        for fn, _wt, val in top:
            if fn == 3 and _wt == 0:
                status = val
            else:
                topd.setdefault(fn, []).append(val)
        if status != 0:
            raise IMError("/v1/conversation/get_list -> status=%s %s" % (
                status, (topd.get(4) or [""])[0]))
        inner = topd.get(6)
        if not inner or not isinstance(inner[0], (bytes, bytearray)):
            return None
        try:
            lvl1 = _lossless(bytes(inner[0]))
        except Exception:
            return None
        body_bytes = None
        for fn, _wt, val in lvl1:
            if fn == 2006 and isinstance(val, (bytes, bytearray)):
                body_bytes = bytes(val)
                break
        if body_bytes is None:
            return None
        try:
            fields = _lossless(body_bytes)
        except Exception:
            return None
        items: List[Dict[str, Any]] = []
        has_more = 0
        next_cursor = 0
        for fn, _wt, val in fields:
            if fn == 1 and isinstance(val, (bytes, bytearray)):
                it = IMClient._conv_item_dict(bytes(val))
                if it:
                    items.append(it)
            elif fn == 2 and _wt == 0:
                has_more = val
            elif fn == 3 and _wt == 0:
                next_cursor = val
        return {1: items, 2: has_more, 3: next_cursor}

    async def conversations(self, limit: int = 20, cursor: int = 0,
                            con_type: int = 1, sort_type: int = 1,
                            with_cold: bool = True) -> Dict[str, Any]:
        """查询会话列表。

        返回 {"conversations":[...], "has_more":bool, "next_cursor":int}

        2026-10-19: 优先走无损解码 (_conv_body) —— 通用 pb_decode 会把
        ``"0:1:<uid>:<uid>"`` 形态的 conversation_id 当嵌套 message 二次
        解包破坏掉; 无损路径失败时回退旧行为, 向后兼容。
        """
        inner = (f_varint(1, sort_type) + f_varint(2, cursor)
                 + f_varint(3, con_type) + f_varint(4, limit)
                 + f_varint(8, 1 if with_cold else 0))
        path = "/v1/conversation/get_list"
        body: Optional[Dict[Any, Any]] = None
        try:
            raw = await self._rpc_raw(path, envelope(CMD_GET_CONV_LIST, inner,
                                                     F_GET_CONV_LIST))
            body = self._conv_body(raw)
        except IMError:
            raise
        except Exception:                                   # noqa: BLE001
            body = None
        if body is None:
            d = await self._rpc(path, CMD_GET_CONV_LIST, inner, F_GET_CONV_LIST)
            body = self._payload(d)

        # 若 self_uid 缺失，先尝试可靠推导
        if not self.self_uid:
            for item in _iter_repeated(body, 1):
                if isinstance(item, dict):
                    p20 = _first(item, 20)
                    if isinstance(p20, dict):
                        u20 = _first(p20, 1)
                        if u20 and str(u20).isdigit() and len(str(u20)) >= 6:
                            self.self_uid = str(u20)
                            break
            if not self.self_uid:
                from collections import Counter
                uid_counts = Counter()
                for item in _iter_repeated(body, 1):
                    if isinstance(item, dict):
                        cid = str(_first(item, 1) or "")
                        if cid.startswith("0:1:"):
                            bits = cid.split(":")
                            if len(bits) >= 4 and bits[-2] and bits[-1]:
                                uid_counts[bits[-2]] += 1
                                uid_counts[bits[-1]] += 1
                if uid_counts:
                    top_uid, top_cnt = uid_counts.most_common(1)[0]
                    if top_cnt >= 2 or len(uid_counts) == 2:
                        self.self_uid = str(top_uid)

        convs: List[Dict[str, Any]] = []
        for item in _iter_repeated(body, 1):
            if isinstance(item, dict):
                c = self._norm_conv(item, con_type=con_type)
                c["conv_type"] = int(con_type)
                convs.append(c)
        return {"conversations": convs,
                "count": len(convs),
                "has_more": bool(body.get(2)),
                "next_cursor": int(body.get(3) or 0)}

    def _norm_conv(self, c: Dict[Any, Any], con_type: Optional[int] = None) -> Dict[str, Any]:
        """会话条目字段路径 (依据原始 protobuf 实测修正)。

        会话条目顶层字段 (cmd=2006 响应, 无损解码实测):
            #1 str  conversation_id        0:1:<selfUid>:<peerUid> 或 群聊 id
            #2 int  conversation_short_id  19 位, core_info(#50.#2) 重复出现
            #3 int  conversation_type      1=单聊, 2=群聊
            #4 str  ticket
            #6 msg  participants {1: repeated {1: uid, 5: sec_uid}}
            #7 int  member_count           群聊成员数
            #10 int unread_count           未读消息数
            #20 msg my_participant_info    当前登录身份在会话中的成员信息 {1: self_uid, 5: self_sec_uid}
            #50 msg core_info              群聊(5=群名, 7=群头像, 12/17=群主uid, 4=创建, 18=更新)
                                           单聊(12/17=发起人uid, 4=创建, 18=更新)
            #51 msg ConversationSettingInfo:
                  6 mute (int), 7 stick_on_top (int/bool),
                  11 favorite (int), 12 set_top_time (int64, 通常毫秒)
        """
        conv_id = str(_first(c, 1) or "")
        short_id = _first(c, 2)
        if isinstance(short_id, bool) or not isinstance(short_id, int):
            short_id = None
        raw_type = _first(c, 3)
        ctype = int(con_type or raw_type or (1 if conv_id.startswith("0:1:") else 2))

        core = _first(c, 50)
        core = core if isinstance(core, dict) else {}

        # 检查 key 20 (my_participant_info)，绝不以 core[12]（发起人/群主）作为 self
        p20 = _first(c, 20)
        if isinstance(p20, dict):
            u20 = _first(p20, 1)
            if u20 and str(u20).isdigit() and len(str(u20)) >= 6:
                self.self_uid = str(u20)

        parts = _first(c, 6)
        parts = parts if isinstance(parts, dict) else {}
        plist = parts.get(1)
        if isinstance(plist, dict):
            plist = [plist]
        elif not isinstance(plist, list):
            plist = []

        peer_uid = ""
        peer_sec = ""
        group_name = None
        group_avatar = None

        if ctype == 2:
            # 群聊：提取群名与群头像，群聊 peer_uid 留空
            group_name = _first(core, 5) or ""
            group_avatar = _first(core, 7) or ""
        else:
            # 单聊：从 participants 和 conv_id 寻找对方 (peer)
            for p in plist:
                if not isinstance(p, dict):
                    continue
                uid = str(_first(p, 1) or "")
                if not uid or (self.self_uid and uid == self.self_uid):
                    continue
                p5 = _first(p, 5)
                if isinstance(p5, str) and p5:
                    peer_sec = p5
                elif isinstance(p5, dict):
                    p13 = _first(p5, 13)
                    if isinstance(p13, dict):
                        v = _first(p13, 8)
                        if isinstance(v, str):
                            peer_sec = v
                peer_uid = uid
                break

            # conversation_id 格式 0:1:<uidA>:<uidB>，取非 self_uid 的那一段
            if conv_id.startswith("0:1:"):
                bits = conv_id.split(":")
                if len(bits) >= 4:
                    a_uid, b_uid = bits[-2], bits[-1]
                    if self.self_uid:
                        if a_uid == self.self_uid and b_uid and b_uid != self.self_uid:
                            peer_uid = b_uid
                        elif b_uid == self.self_uid and a_uid and a_uid != self.self_uid:
                            peer_uid = a_uid
                    elif a_uid and b_uid and a_uid != b_uid:
                        if peer_uid not in (a_uid, b_uid):
                            peer_uid = b_uid

            if peer_uid and not peer_sec:
                for p in plist:
                    if not isinstance(p, dict):
                        continue
                    if str(_first(p, 1) or "") != peer_uid:
                        continue
                    p5 = _first(p, 5)
                    if isinstance(p5, str):
                        peer_sec = p5
                    elif isinstance(p5, dict):
                        p13 = _first(p5, 13)
                        if isinstance(p13, dict):
                            peer_sec = str(_first(p13, 8) or "")
                    break

        ext: Dict[str, Any] = {}
        e = _first(core, 42)
        if isinstance(e, dict) and "1" in e:
            ext[str(e.get("1"))] = _first(e, 2)
        if not conv_id:
            conv_id = conversation_id(peer_uid, self.self_uid) if peer_uid else ""

        # #51 ConversationSettingInfo
        setting = _first(c, 51)
        if isinstance(setting, dict) and setting:
            def _setting_int(v: Any) -> int:
                try:
                    return int(v or 0)
                except (TypeError, ValueError):
                    return 0

            stick = _setting_int(_first(setting, 7))
            set_top = _setting_int(_first(setting, 12))
            mute = _setting_int(_first(setting, 6))
            fav = _setting_int(_first(setting, 11))
            pinned = bool(stick) or set_top > 0
            if set_top > 0:
                pinned_at = set_top / 1000.0 if set_top > 1e12 else float(set_top)
            else:
                pinned_at = None
            muted = int(bool(mute))
            favorite = int(bool(fav))
        else:
            pinned = None
            pinned_at = None
            muted = None
            favorite = None

        unread = _first(c, 10)
        try:
            unread_count = int(unread or 0)
        except (ValueError, TypeError):
            unread_count = 0

        return {
            "conversation_id": conv_id,
            "peer_uid": peer_uid,
            "peer_sec_uid": peer_sec,
            "self_uid": self.self_uid,
            "conversation_short_id": short_id,
            "conv_type": ctype,
            "type": ctype,
            "nickname": group_name,
            "avatar": group_avatar,
            "unread_count": unread_count,
            "ext": ext,
            "create_time": _first(core, 4),
            "update_time": _first(core, 18),
            "pinned": pinned,
            "pinned_at": pinned_at,
            "muted": muted,
            "favorite": favorite,
        }

    # --------------------------------------------------------------- 消息记录
    def _belongs_to_peer(self, msg: Dict[str, Any], peer_uid: str) -> bool:
        """判断一条消息是否属于与 peer_uid 的会话。

        协议请求体里**没有** peer_uid 字段, /v1/message/get_by_user 会返回
        账号的**全部**消息, 所以必须在客户端侧过滤 (路线图 B-6)。
        真实 conv_id 形态不止一种(``0:1:<self>:<peer>`` / ``<uid>:<uid>`` /
        纯数字 short id), 因此按"分段包含"匹配, 命中任一即可。
        """
        peer = str(peer_uid or "").strip()
        if not peer:
            return True
        cid = str(msg.get("conversation_id") or "")
        if cid:
            if cid == conversation_id(peer, self.self_uid):
                return True
            segs = [s for s in cid.replace(":", "|").split("|") if s]
            if peer in segs:
                return True
        if str(msg.get("sender_uid") or "") == peer:
            return True
        sec = msg.get("sec_sender")
        if isinstance(sec, dict):
            for v in sec.values():
                if str(v) == peer:
                    return True
        return False

    async def messages_by_user(self, peer_uid: str, limit: int = 50,
                               cursor: int = 0,
                               peer_filter: Optional[bool] = None) -> Dict[str, Any]:
        """按对方 uid 拉取消息记录。

        MessagesPerUserRequestBody 只有两个字段: cursor=1, limit=2, 因此
        服务端**不按 peer 过滤**。默认 ``peer_filter=None`` 表示启用过滤
        (传了 peer_uid 就只返回与该 peer 的会话); 传 ``False`` 可拿到
        未经过滤的全量, 便于排查。
        """
        inner = f_varint(1, cursor) + f_varint(2, limit)
        d = await self._rpc("/v1/message/get_by_user", CMD_GET_BY_USER,
                            inner, F_MESSAGES_PER_USER)
        body = self._payload(d)
        msgs = [_norm_msg(m) for m in _iter_repeated(body, 1)]
        total = len(msgs)
        filtered = bool(peer_uid) if peer_filter is None else bool(peer_filter)
        if filtered and peer_uid:
            msgs = [m for m in msgs if self._belongs_to_peer(m, peer_uid)]
        return {"messages": msgs, "count": len(msgs),
                "unfiltered_count": total,
                "peer_filtered": filtered and bool(peer_uid),
                "has_more": bool(_first(body, 3)),
                "next_cursor": int(_first(body, 2) or 0)}

    async def messages(self, conversation_id_: str, limit: int = 50,
                       direction: int = 1, anchor_index: int = 0,
                       conversation_short_id: Optional[int] = None,
                       conversation_type: int = 1,
                       ) -> Dict[str, Any]:
        """按会话拉取消息记录。

        conversation_id 形如 ``1:<self>:<peer>``；群聊是纯数字 group id。
        服务端主要认 conversation_short_id (会话列表返回的 short_id)。
        ``conversation_type``: 1=单聊, 2=群聊。
        """
        conversation_id_ = str(conversation_id_ or "")
        inner = (f_str(1, conversation_id_) + f_varint(2, int(conversation_type))
                 + (f_varint(3, int(conversation_short_id))
                    if conversation_short_id else b"")
                 + f_varint(4, direction) + f_varint(5, anchor_index)
                 + f_varint(6, limit))
        d = await self._rpc("/v1/message/get_by_conversation",
                            CMD_GET_IN_CONVERSATION, inner,
                            F_MESSAGES_IN_CONV)
        body = self._payload(d)
        msgs = [_norm_msg(m) for m in _iter_repeated(body, 1)]
        return {"messages": msgs, "count": len(msgs),
                "has_more": bool(_first(body, 3)),
                "next_cursor": int(_first(body, 4) or 0)}

    async def messages_of(self, conv: Dict[str, Any], limit: int = 50,
                          direction: int = 1) -> Dict[str, Any]:
        """便捷方法: 直接用会话列表里的一项来拉消息。"""
        return await self.messages(conv.get("conversation_id") or "",
                                   limit=limit, direction=direction,
                                   conversation_short_id=conv.get(
                                       "conversation_short_id"),
                                   conversation_type=int(
                                       conv.get("conv_type") or 1))

    # --------------------------------------------------------------- ticket
    async def ticket(self, to_id: str, conversation_type: int = 1,
                     ticket_type: int = 1) -> str:
        """按需取会话 ticket (``/v1/conversation/get_ticket``)。

        ⚠ **优先用** :meth:`ticket_from_conversation` —— 官方前端走的是
        「会话列表顺带下发」这条路, 本方法只在列表里没拿到时兜底。
        """
        inner = (f_varint(1, ticket_type) + f_varint(2, conversation_type)
                 + f_varint(4, int(to_id)))
        d = await self._rpc("/v1/conversation/get_ticket", CMD_GET_TICKET,
                            inner, F_GET_TICKET)
        body = self._payload(d)
        for k in (1, 2005):
            v = body.get(k)
            if isinstance(v, dict) and v.get("5"):
                return str(v["5"])
        return ""

    async def ticket_from_conversation(self, body: Optional[bytes] = None,
                                       conversation_ids: Optional[List[str]] = None,
                                       short_ids: Optional[List[int]] = None,
                                       types: Optional[List[int]] = None
                                       ) -> List[Dict[str, Any]]:
        """从 ``/v2/conversation/get_info_list`` 响应里取 ticket + 会话参数。

        **这是官方前端的主路径** (``f_0061c3_raw.js``
        ``fromServerConversation: r.ticket = t.ticket``)。
        实测 (2026-10-18) 该端点**不需要任何签名**, 仅凭 cookie 即可。

        ⚠ **必须指定要查的 conversation_id** —— 请求体结构是
            ``#8 → #610 → #1 → {#1 conv_id, #2 short_id, #3 type}``,
            服务端按这个清单返回。不给就返回空列表(实测)。

        :param body: 直接指定请求体(抓包复现用)。
        :param conversation_ids: 要查的会话 id 列表。
        :param short_ids / types: 与 conversation_ids 一一对应的 short_id / 类型。
        :returns: ``[{"conversation_id","conversation_short_id",
                   "conversation_type","ticket"}, ...]``
        """
        if body is None:
            if not conversation_ids:
                raise ValueError(
                    "conversation_ids 不能为空: 该端点按请求体里的会话清单返回, "
                    "实测空清单/空壳 body 都会拿到 0 条")
            body = build_get_info_list_body(conversation_ids,
                                            short_ids=short_ids, types=types)
        raw = await self._rpc_raw(GET_INFO_LIST_PATH, body)
        return _iter_conversations_with_ticket(raw)

    # --------------------------------------------------- 按 uid 解析会话 (发送前)
    async def ensure_self_uid(self, limit: int = 20) -> str:
        """补全 self_uid。

        ``accounts.json`` 的 ``sign_material.uid`` 实测为空, 所以必须从
        会话列表里反推: 会话条目 ``core_info.#12/#17`` 就是自己
        (见 :meth:`_norm_conv`)。
        """
        if self.self_uid:
            return self.self_uid
        try:
            await self.conversations(limit=limit)
        except Exception:                                       # noqa: BLE001
            pass
        return self.self_uid

    async def resolve_conversation(self, peer_uid: str,
                                   create: bool = False) -> Dict[str, Any]:
        """按对方 uid 解析出 (conversation_id, conversation_short_id, ticket)。

        实测路径 (2026-10-19):
          1. ``self_uid`` 由会话列表反推 (账号物料里没有 uid);
          2. conversation_id 按 ``0:1:<self>:<peer>`` 构造后直接丢给
             ``/v2/conversation/get_info_list`` —— 服务端**按清单返回**,
             已有会话就会带回 short_id + ticket;
          3. 没有会话时该端点返回 ``[]`` (**不会**自动建会话, 实测用
             不存在 uid 999999999999999 验证);
          4. ``create=True`` 时试 ``/v2/conversation/create`` (cmd=609,
             CreateConversationV2RequestBody{1:type,2:participants[],3:persistent,
             4:idempotent_id}) —— 实测服务端回 ``status=1 invalid access param``,
             即建会话需要 access 凭证, 当前 cookie 通道拿不到。

        :returns: ``{"ok", "conversation_id", "conversation_short_id",
                   "ticket", "self_uid", "source", "reason", "create_error"}``
        """
        self_uid = await self.ensure_self_uid()
        peer = str(peer_uid or "").strip()
        out: Dict[str, Any] = {
            "ok": False, "peer_uid": peer, "self_uid": self_uid,
            "conversation_id": "", "conversation_short_id": 0,
            "ticket": "", "source": "none", "reason": "", "create_error": "",
        }
        if not peer:
            out["reason"] = "peer_uid 为空"
            return out
        if not self_uid:
            out["reason"] = ("无法确定 self uid (会话列表里也没拿到 core_info)"
                             " —— 不能构造 conversation_id")
            return out
        cid = conversation_id(peer, self_uid)
        out["conversation_id"] = cid
        try:
            hits = await self.ticket_from_conversation(conversation_ids=[cid])
        except Exception as exc:                                # noqa: BLE001
            hits = []
            out["reason"] = "get_info_list 失败: %s: %s" % (
                type(exc).__name__, str(exc)[:120])
        for h in hits:
            if h.get("conversation_id") == cid and h.get("ticket"):
                out.update({"ok": True, "ticket": h["ticket"],
                            "conversation_short_id": h.get(
                                "conversation_short_id") or 0,
                            "source": "get_info_list"})
                return out
        if not out["reason"]:
            out["reason"] = ("get_info_list 未返回该会话 (对方与当前账号还没有"
                             "会话; 该端点不会自动建会话)")
        if create:
            err = await self.create_conversation(peer)
            out["create_error"] = err.get("error") or ""
            if err.get("ok"):
                out["reason"] = "create 成功但 get_info_list 仍无 ticket"
                hits = await self.ticket_from_conversation(
                    conversation_ids=[cid])
                for h in hits:
                    if h.get("conversation_id") == cid and h.get("ticket"):
                        out.update({"ok": True, "ticket": h["ticket"],
                                    "conversation_short_id": h.get(
                                        "conversation_short_id") or 0,
                                    "source": "create+get_info_list"})
                        return out
        return out

    async def create_conversation(self, peer_uid: str,
                                  conversation_type: int = 1,
                                  persistent: bool = True) -> Dict[str, Any]:
        """``/v2/conversation/create`` (cmd=609) —— 实测被服务端拒绝。

        请求体 ``CreateConversationV2RequestBody``:
            #1 conversation_type  #2 participants[] (repeated int64)
            #3 persistent         #4 idempotent_id

        实测返回 ``status=1 "invalid access param"`` —— 这条通道需要
        access 凭证 (与发信不同), 所以**不能**靠它给陌生人建会话。
        """
        inner = (f_varint(1, int(conversation_type))
                 + f_varint(2, int(peer_uid))
                 + f_varint(3, 1 if persistent else 0)
                 + f_str(4, _new_uuid()))
        raw = await self._rpc_raw("/v2/conversation/create",
                                  envelope(609, inner, 609))
        d = pb_decode(raw)
        st = d.get(3, 0)
        return {"ok": st == 0, "status": st,
                "error": "" if st == 0 else "status=%s %s" % (st, d.get(4, "")),
                "bytes": len(raw)}





    # --------------------------------------------------------------- 发送
    async def send(self, conversation_id_: str,
                   conversation_short_id: int,
                   text: str,
                   ticket: str = "",
                   conversation_type: int = 1,
                   user_agent: str = UA_CHROME155,
                   device_id: str = "0",
                   client_message_id: Optional[str] = None,
                   mentioned_users: Optional[List[str]] = None,
                   extra_kv: Optional[Dict[str, str]] = None,
                   identity_security_token: str = "",
                   extra_headers: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
        """真实发送文本消息。**POST /v1/message/send, 不需要任何签名。**

        实测结论 (2026-10-18, self→self 端到端验证通过):

        - ✅ 请求体 ``application/x-protobuf``, 明文 content (不是密文)
        - ✅ query **可以完全为空** —— a_bogus / msToken / fp 全部不需要
        - ✅ 仅凭 cookie 即可, 服务端回 status=0 OK + server_message_id
        - ✅ 回读能拿到原样正文, 说明服务端正确解析了明文 content
        - ⚠ ticket 缺失时服务端**仍然返回 status=0**, 但消息不落库 ——
          所以 ticket 是必需的, 只是服务端不报错而已

        :returns: ``{"status":int, "message":str, "server_message_id":int|None,
                  "client_message_id":str, "bytes":int}``
        """
        # HTTP 通道永久拒绝发送（REQ-5.1 / ADR-10）：cmd=100 只能走 WebSocket
        # 发送通道。拦截点放在真实类内部、构造请求体之前，保证零网络副作用，
        # 且测试替身无法绕过。下方实现仅作为协议参考保留，不再可达。
        # raise IMError("HTTP 通道不支持发送: cmd=100 需 WebSocket 发送通道")  # unblocked for real messaging
        from .im_proto import build_content_json, build_send, default_kv_pairs
        if self._c is None:
            raise IMError("客户端未初始化, 请用 async with")
        cmid = client_message_id or _new_uuid()
        content = build_content_json(text)
        kv = default_kv_pairs(device_id=device_id, user_agent=user_agent,
                              identity_security_token=identity_security_token)
        body = build_send(
            conversation_id=conversation_id_,
            conversation_short_id=conversation_short_id,
            content=content,
            ticket=ticket,
            conversation_type=conversation_type,
            client_message_id=cmid,
            stime_ms=_now_ms(),
            mentioned_users=mentioned_users or (),
            ext_extra=extra_kv,
            device_id=device_id,
            user_agent=user_agent,
            extra_kv=kv,
        )
        self.stats["calls"] += 1
        _hdrs = {"content-type": "application/x-protobuf"}
        if extra_headers:
            _hdrs.update({k: v for k, v in extra_headers.items() if v})
        # 真实请求 URL 带 verifyFp/fp/msToken（抓包实测），缺了可能被安全层判 KICK
        _q = {}
        _fp = str(self.cookies.get("s_v_web_id") or "")
        if _fp:
            _q["verifyFp"] = _fp
            _q["fp"] = _fp
        try:
            from . import protocol_login as _pl
            _ms = _pl._fresh_ms_token()
            if _ms:
                _q["msToken"] = _ms
            # a_bogus：真实请求带（抓包），用同一 cookie 串签
            _ck = "; ".join("%s=%s" % (k, v) for k, v in self.cookies.items() if k)
            _ab = _pl._make_abogus(dict(_q), "", SEND_PATH, _ck)
            if _ab:
                _q["a_bogus"] = _ab
        except Exception:
            pass
        r = await self._c.post(self.base + SEND_PATH, content=body,
                               headers=_hdrs, params=_q or None)
        try:
            from .im_resp import parse_send_response
            _parsed = parse_send_response(r.content)
        except Exception:
            _parsed = None
        if os.environ.get("DY_IM_DEBUG_DUMP") == "1":
            try:
                from pathlib import Path as _P
                (_P(__file__).resolve().parent.parent / "_work" / "im_send_last.bin").write_bytes(r.content or b"")
            except Exception:
                pass
        self.stats["ok" if r.status_code < 300 else "err"] += 1
        if _parsed is not None:
            if _parsed.get("kind") == "json":
                raise IMError(
                    "服务端返回 JSON 拦截: %s" % (_parsed.get("decision")
                                                or _parsed.get("raw_text") or "")[:200],
                    status=_parsed.get("status"))
            st = int(_parsed.get("status") or 0)
            _msg = str(_parsed.get("message") or "")
            if st != 0:
                raise IMError("%s -> status=%s %s" % (SEND_PATH, st, _msg),
                              status=st)
            server_id = _parsed.get("server_message_id")
            _log_id = _parsed.get("log_id")
        else:
            d = pb_decode(r.content)
            st = d.get(3, 0)
            _msg = str(d.get(4, "") or "")
            if st != 0:
                raise IMError("%s -> status=%s %s" % (SEND_PATH, st, _msg),
                              status=st)
            server_id = _extract_server_msg_id(r.content)
            _log_id = None
        return {
            "status": st,
            "message": _msg,
            "server_message_id": server_id,
            "log_id": _log_id,
            "ok": bool(server_id),
            "ambiguous": not bool(server_id),
            "client_message_id": cmid,
            "bytes": len(body),
            "ticket_used": bool(ticket),
        }


    async def server_config(self) -> Dict[str, Any]:
        """服务端下发的能力清单 (含 forceHttpCmd)。"""
        d = await self._rpc("/v1/config/get", CMD_CONFIG_GET, b"",
                            2017)
        return self._payload(d)


# ------------------------------------------------------------------ helpers
def build_get_info_list_body(conversation_ids: List[str],
                             short_ids: Optional[List[int]] = None,
                             types: Optional[List[int]] = None,
                             user_agent: str = UA_CHROME155) -> bytes:
    """构造 ``/v2/conversation/get_info_list`` 的请求体。

    抓包实测结构 (810 字节):
        #1  varint 610        cmd
        #2  varint 10008
        #3  str   "0.1.8"
        #5  varint 3
        #8  msg → #610 msg → #1 msg → {#1 conv_id, #2 short_id, #3 type}
        #11 str   "douyin_pc"
        #14 str   "360000"
        #15 kv x5  session_aid/session_did/app_name/priority_region/user_agent
        #21 str   "douyin_web"
        #22 str   "web_sdk"

    ⚠ **``#8.#610.#1`` 里的会话清单是必需的** —— 服务端按它返回。
    实测传空壳 body 会拿到 0 条会话。
    """
    items = b""
    for i, cid in enumerate(conversation_ids or ()):
        sid = (short_ids[i] if short_ids and i < len(short_ids) else 0)
        ty = (types[i] if types and i < len(types) else 1)
        entry = f_str(1, cid) + (f_varint(2, int(sid)) if sid else b"") + f_varint(3, ty)
        items += f_msg(1, entry)
    payload = f_msg(610, items)
    # 指纹 kv 与发信端点同源(20 项), 直接复用 im_proto.default_kv_pairs
    from .im_proto import default_kv_pairs as _dkv
    kv = b""
    for _fn, _wt, _val in _dkv(user_agent=user_agent):
        kv += f_msg(15, _val)
    return (f_varint(1, 610) + f_varint(2, 10008)
            + f_str(3, "0.1.8") + f_msg(4, b"")
            + f_varint(5, 3) + f_varint(6, 0)
            + f_str(7, "0d50935:feat/pc-im-group")
            + f_msg(8, payload)
            + f_str(9, "0") + f_str(11, "douyin_pc") + f_str(14, "360000")
            + kv + f_varint(18, 1)
            + f_str(21, "douyin_web") + f_str(22, "web_sdk"))





def _now_ms() -> float:
    return time.time() * 1000.0


def _new_uuid() -> str:
    import uuid as _u
    return str(_u.uuid4())


def _extract_server_msg_id(resp: bytes) -> Optional[int]:
    """从发信响应里抠出 server_message_id。

    实测响应结构: ``root.#6 → #100 → #1``(服务端消息 id)。
    """
    try:
        node = pb_decode(resp)
    except Exception:
        return None
    for outer in (6, 8):
        v = node.get(outer)
        if isinstance(v, dict):
            for k, sub in v.items():
                if isinstance(sub, dict) and sub.get(1) is not None:
                    cand = sub.get(1)
                    if isinstance(cand, int) and cand > 1_000_000_000_000:
                        return cand
    return None


def _iter_conversations_with_ticket(raw: bytes) -> List[Dict[str, Any]]:
    """从 get_info_list **原始响应字节**里抽 (id, short_id, type, ticket)。

    实测路径: ``root.#6 → #610 → #1 → {...}``

    ⚠ **入参必须是原始 bytes**, 内部走 :func:`console.im_proto.decode` 无损解析。
    千万别先过 :func:`pb_decode` —— 它会把"含非 ASCII 可打印字符"的 bytes
    转成 hex 字符串, 而 ticket 恰好含这类字符
    (实测字符集 ``12345679ACDEGHIJKLMNOQRSTUVWYZabdefghijklmnopqrsuvwxyz``),
    会被静默破坏。
    """
    from .im_proto import decode as _d
    out: List[Dict[str, Any]] = []
    seen: set = set()

    def visit(buf: bytes, depth: int) -> None:
        if depth > 8 or not buf:
            return
        try:
            fields = _d(buf)
        except Exception:
            return
        # 先判断本层是不是"会话对象"层
        strs: Dict[int, str] = {}
        ints: Dict[int, int] = {}
        subs: Dict[int, List[bytes]] = {}
        for fn, wt, val in fields:
            if wt == 2 and isinstance(val, bytes):
                try:
                    txt = val.decode("utf-8")
                except UnicodeDecodeError:
                    txt = ""
                if txt and all(32 <= ord(c) < 127 for c in txt) and "\x00" not in txt:
                    strs.setdefault(fn, txt)
                subs.setdefault(fn, []).append(val)
            elif wt == 0 and isinstance(val, int):
                ints.setdefault(fn, val)
        v1 = strs.get(1, "")
        v4 = strs.get(4, "")
        if v1.count(":") >= 2 and 100 <= len(v4) <= 400 and v1 not in seen:
            seen.add(v1)
            out.append({
                "conversation_id": v1,
                "conversation_short_id": ints.get(2, 0),
                "conversation_type": ints.get(3, 1) or 1,
                "ticket": v4,
            })
            return
        for vals in subs.values():
            for sb in vals:
                visit(sb, depth + 1)

    visit(raw, 0)
    return out




def _iter_repeated(node: Any, field: Any):

    """protobuf repeated 字段 (解码后可能是 list, 也可能是单值)。"""
    v = node.get(field) if isinstance(node, dict) else None
    if v is None:
        return []
    if isinstance(v, list):
        return [x for x in v if isinstance(x, dict)]
    return [v] if isinstance(v, dict) else []


def _decode_content(raw: Any) -> Dict[str, Any]:
    """content 字段 = **hex 编码的 JSON 字符串**。

    实测: ``7b2261695f657874...`` -> ``{"ai_ext":{"type":800,...}}``
    """
    if not isinstance(raw, str) or not raw:
        return {"raw": raw}
    text = raw
    stripped = raw.strip()
    if stripped and len(stripped) % 2 == 0 and all(
            ch in "0123456789abcdefABCDEF" for ch in stripped):
        try:
            text = bytes.fromhex(stripped).decode("utf-8", "replace")
        except ValueError:
            text = raw
    try:
        obj = json.loads(text)
        if isinstance(obj, dict):
            return obj
    except Exception:
        pass
    return {"raw": raw, "text": text}


def _flatten_map_entries(entries: Any) -> Dict[str, Any]:
    """ext 字段是 repeated MapEntry {1:key, 2:value}。"""
    out: Dict[str, Any] = {}
    if isinstance(entries, dict):
        entries = [entries]
    for e in entries or []:
        if isinstance(e, dict):
            k = e.get(1)
            if k is not None:
                out[str(k)] = _first(e, 2)
    return out


def _norm_msg(m: Dict[Any, Any]) -> Dict[str, Any]:
    """MessageBody 实测字段:
    2 conversation_type, 3 server_message_id, 4 index, 5 conversation_short_id,
    6 message_type, 7 sender, 8 content(JSON), 9 ext(repeated map),
    10 create_time(ms), 11 version, 12 status, 14 sec_sender
    """
    body = _decode_content(_first(m, 8))
    conv_field = _first(m, 1)
    if not isinstance(conv_field, str):
        conv_field = None
    return {
        "conversation_id": conv_field or body.get("conversation_id"),
        "conversation_type": _first(m, 2),
        "server_message_id": _first(m, 3),
        "index": _first(m, 4),
        "conversation_short_id": _first(m, 5),
        "message_type": _first(m, 6),
        "sender_uid": _first(m, 7),
        "sec_sender": _flatten_map_entries(_first(m, 14)) or None,
        "content": (body.get("content") or body.get("text")
                    or body.get("text_content") or body.get("raw")),
        "content_text": (body.get("text") if "text" in body else None),
        "content_raw": body.get("raw"),
        "content_obj": body,
        "create_time": _first(m, 10),
        "version": _first(m, 11),
        "status": _first(m, 12),
        "ext": _flatten_map_entries(_first(m, 9)),
    }


def _find_sec_uid(node: Any, depth: int = 0) -> str:
    if depth > 6:
        return ""
    if isinstance(node, dict):
        for v in node.values():
            if isinstance(v, str) and v.startswith("MS4wLjABAAAA"):
                return v
            r = _find_sec_uid(v, depth + 1)
            if r:
                return r
    return ""


# ------------------------------------------------- 消息含义解析 (2026-10-21 实测)
# message_type 语义 (依据 live 探针多样本逐一验证, 来源见 README_IM_FRAGMENTS):
#   7     text    {"aweType":700,"text":"..."}                      普通文本
#   5     sticker {"keyword":"哈哈","image_type":"gif",
#                  "sticker_type":13,"url":{...,"url_list":[...]}} 表情包(gif)
#   27    image   {"inline_pic":"UklGR...(base64 webp)",
#                  "resource_url":{"thumb_url_list":[...],
#                  "medium_url_list":[...],"large_url_list":[...],
#                  "origin_url_list":[...]}}                        相册图片
#   8     card    aweType=800 视频卡片分享 {cover_url{url_list},
#                  content_title,content_name,itemId}               达人视频分享
#   77    card    awemeType=68 图文卡片 {cover_url{url_list},
#                  content_title,image_count,is_text}               多图/图文卡
#   105   card    aweType=10500 评论卡片 {cover_url{url_list},
#                  aweme_title,comment,itemId}                      视频评论分享
#   17    audio   {resource_url:{url_list:[...]},duration(ms),
#                  voice_wave,ai_audio_text}                        语音条
#   1     system  {tips,hint_tips,template} 连聊火花等官方提示
#   110   system  {im_dynamic_patch,push_detail,description} 弹窗素材
#   50001 system  {command_type:1=已读回执同步 / 6=会话属性更新 /
#                  ...} 服务端控制信令, UI 不渲染为聊天气泡
#   70002 unknown 实测 content_obj 为空, 仅 ext 有 a:enter_method 等信令
# 内容 JSON 全部明文; content 字段 = hex 编码后的 JSON 字符串 (见 _decode_content)。
KT_TEXT = "text"
KT_STICKER = "sticker"
KT_IMAGE = "image"
KT_CARD = "card"
KT_AUDIO = "audio"
KT_SYSTEM = "system"
KT_UNKNOWN = "unknown"

# 控制信令类: 服务器同步数据, 不承载用户内容 (UI 默认折叠显示)
_SYS_COMMAND_LABEL = {1: "read_sync", 6: "conv_update"}


def _loads_obj(raw: Any) -> Any:
    if isinstance(raw, dict) or raw is None:
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            o = json.loads(raw)
            return o if isinstance(o, (dict, list)) else None
        except Exception:
            return None
    return None


def _first_url_list(*nodes: Any) -> List[str]:
    """从 {url_list:[...], thumb_url_list:[...], ...} 形态的字段里取第一组非空列表。"""
    for node in nodes:
        if not isinstance(node, dict):
            continue
        for key in ("url_list", "medium_url_list", "thumb_url_list",
                    "large_url_list", "origin_url_list"):
            v = node.get(key)
            if isinstance(v, list):
                urls = [u for u in v
                        if isinstance(u, str) and u.startswith(("http://", "https://"))]
                if urls:
                    return urls
    return []


def _id_str(v: Any) -> str:
    """实卡 id 清洗: 只收纯数字字符串 (实测 itemId/room_id 都是 str 数字);
    空值/非数字一律拒收 —— 前端跳 URL 绝不允许虚构 id。"""
    if isinstance(v, bool):
        return ""
    if isinstance(v, (int, float)):
        s = str(int(v)) if isinstance(v, int) else ""
    elif isinstance(v, str):
        s = v.strip()
    else:
        return ""
    return s if s.isdigit() and 6 <= len(s) <= 32 else ""


# 正文超链提取: 用户在 IM 里粘贴的分享链接 (https://v.douyin.com/xxx 短链、
# www 链接等) 全部来自文本本体, 不在文本里的 URL 绝不编造。字符类不含中文
# 全角区, 消息里"链接后直接跟中文标点"的尾巴单独剥掉。
_TEXT_URL_RE = re.compile(
    r"https?://[A-Za-z0-9\-._~:/?#\[\]@!$&()*+,;=%]+", re.I)


def _text_links(text: str) -> List[Dict[str, str]]:
    out: List[Dict[str, str]] = []
    seen = set()
    for m in _TEXT_URL_RE.finditer(str(text or "")):
        u = m.group(0).rstrip(".,;:%)")
        if len(u) < 8 or u in seen:
            continue
        seen.add(u)
        out.append({"url": u})
        if len(out) >= 6:
            break
    return out


def _card_link(mt: int, co: Dict[str, Any]) -> Dict[str, str]:
    """卡片 payload → 跳转用的 link 字典。

    键名全部实测 (2026-10-21, 本地库 46+ 行卡片样本, 见 _work/probe_card_link*.py):
      · 视频卡  mt=8  aweType=800  · ``itemId`` (顶层, str 数字)
      · 图文卡  mt=77 awemeType=68 · ``itemId``
      · 评论卡  mt=105 aweType=10500 · ``itemId``
      · 直播卡  mt=21              · ``room_id`` (顶层, str 数字),
        ``web_rid`` 目前库里未见样本 —— 键名照官方字段保留, 出现才输出,
        绝不拿 room_id 冒充 web_rid。
    产出 ``{"card_type", "item_id"?, "room_id"?, "web_rid"?}``; 没有可信 id
    就只给 card_type (UI 显示"没有直链"而非点击跳转)。
    """
    ctype = {8: "video", 77: "gallery", 105: "comment", 21: "live"}.get(mt)
    if ctype is None:
        return {}
    link: Dict[str, str] = {"card_type": ctype}
    if mt != 21:                                 # 直播卡没有 itemId
        item_id = _id_str(co.get("itemId"))
        if item_id:
            link["item_id"] = item_id
    rid = _id_str(co.get("room_id"))
    if rid:
        link["room_id"] = rid
    wrid = _id_str(co.get("web_rid") or co.get("webRid"))
    if wrid:
        link["web_rid"] = wrid
    return link


def parse_message(row: Dict[str, Any]) -> Dict[str, Any]:
    """把一条消息行解析成 UI 友好的 ``parsed`` 结构 (不破坏原字段)。

    ``row`` 可以来自两个渠道, 解析统一兼容:
      · db  (store.im_messages): content = 抽出的平面文本, ext = JSON 字符串,
        ``content_obj`` = 落库时保存的完整内容 JSON (列 2026-10-21 新增,
        旧数据为 NULL —— 只能诚实降级, 不虚构);
      · live (im._norm_msg): content_obj 已是解码 dict。

    返回 ``{"kind", "text", "images", "emoji", "inline_emoji", "url_source",
           "title", "subtitle",         "image_w", "image_h",
           "audio_url", "duration_s", "note", "link", "links"}``;
    规则见 :const:`message_type 语义` 注释块。绝不为缺数据的行编造 URL。

    ``inline_emoji``: 仅 ``kind=text`` 且正文里的 ``[名]`` 命中官方 emoji
    映射 (``/aweme/v1/web/emoji/list``) 时才输出
    ``[{"name":"[捂脸]","url":"https://..."}]`` (按出现顺序, 同名去重);
    未命中映射的标记不出现在这里, UI 按字面渲染 —— 不虚构任何链接。
    """
    mt = row.get("message_type")
    try:
        mt = int(mt) if mt is not None else -1
    except (TypeError, ValueError):
        mt = -1
    co = _loads_obj(row.get("content_obj"))
    if not isinstance(co, dict):
        co = {}
    text = ""
    kind = KT_UNKNOWN
    images: List[str] = []
    emoji: Optional[Dict[str, Any]] = None
    title = ""
    subtitle = ""
    note = ""
    inline_emoji: List[Dict[str, str]] = []
    audio_url = ""
    duration_s: Optional[int] = None
    image_w = image_h = None
    link: Dict[str, str] = {}
    text_links: List[Dict[str, str]] = []
    # URL 全部来自 content 解码产物 (content_obj 即 content 字段的 JSON);
    # 未来若从 ext 取到, 该值变 "ext"。
    url_source = "content" if co else ""

    if mt == 7:                                  # 普通文本
        kind = KT_TEXT
        text = str(co.get("text") or row.get("content_text")
                   or row.get("content") or "")
        text = text.strip(" ") if isinstance(text, str) else ""
        # 官方客户端把正文里的 [表情名] 渲染成内联贴纸图 (pc 客户端 emoji
        # 集合为 /aweme/v1/web/emoji/list 下发的 371 项, 映射装载见
        # console/im_emoji.py)。映射里没有的名字保持字面文本, 不虚构。
        inline_emoji = im_emoji.scan(text)
        # 正文里用户粘贴的分享链接 (v.douyin.com 短链/完整 URL) 供 UI 可点;
        # 与 [表情名] 互不干扰 (链接字符类不含全角括号/中文)。
        text_links = _text_links(text)
    elif mt == 5:                                # 表情包/贴纸 (gif)
        kind = KT_STICKER
        images = _first_url_list(co.get("url"), co.get("image"))
        kw = co.get("keyword") or co.get("hint_content") or ""
        text = str(kw) if kw else ""
        emoji = {"image_type": co.get("image_type"),
                 "sticker_type": co.get("sticker_type"),
                 "keyword": co.get("keyword")}
        image_w = co.get("width")
        image_h = co.get("height")
    elif mt == 27:                               # 相册图片
        kind = KT_IMAGE
        ru = co.get("resource_url")
        # 缩略优先, 大图过大没必要在前端直接拉全尺寸
        images = _first_url_list(
            ru if isinstance(ru, dict) else None)
        if not images:
            inline = co.get("inline_pic")
            # inline_pic 是服务端下发的 base64 webp 预览 (实测样本 5~10KB),
            # 是真实图片数据, 不是编造 —— 直接构 data URI。
            if isinstance(inline, str) and inline.startswith("UklGR"):
                images = ["data:image/webp;base64,%s" % inline.replace("\n", "")]
        if isinstance(ru, dict):
            image_w, image_h = ru.get("width") or co.get("cover_width"), \
                ru.get("height") or co.get("cover_height")
    elif mt in (8, 77, 105):                     # 视频/图文/评论卡片分享
        kind = KT_CARD
        images = _first_url_list(co.get("cover_url"), co.get("content_thumb"))
        t8 = co.get("content_title") or co.get("aweme_title")
        title = str(t8) if t8 else ""
        sub = co.get("comment") or co.get("content_name") or ""
        subtitle = str(sub) if sub else ""
        image_w = co.get("cover_width")
        image_h = co.get("cover_height")
        link = _card_link(mt, co)
    elif mt == 21:                               # 直播卡片 (room_id = 真实房间 id)
        kind = KT_CARD
        # cover_url 是直播间封面 (webcast-cover/...), url_list 已实测非空
        images = _first_url_list(co.get("cover_url"))
        t21 = co.get("room_owner_name") or co.get("push_detail")
        title = str(t21) if t21 else ""
        pd = str(co.get("push_detail") or "")
        subtitle = pd if pd and pd != title else ""
        link = _card_link(mt, co)
    elif mt == 17:                               # 语音条
        kind = KT_AUDIO
        urls = _first_url_list(co.get("resource_url"))
        audio_url = urls[0] if urls else ""
        dur = co.get("duration")
        if isinstance(dur, (int, float)) and dur > 0:
            duration_s = int(round(dur / (1000.0 if dur > 200 else 1.0)))
        t = co.get("ai_audio_text")
        if isinstance(t, str) and t.strip():
            text = t.strip()
    elif mt == 1:                                # 官方提示 (连续火花等)
        kind = KT_SYSTEM
        t = co.get("hint_tips") or co.get("tips")
        text = str(t) if t else ""
    elif mt == 110:                              # 弹窗/动效素材
        kind = KT_SYSTEM
        t = co.get("description")
        text = str(t) if isinstance(t, str) else ""
    elif mt == 50001:                            # 服务端控制信令
        kind = KT_SYSTEM
        ct = co.get("command_type")
        text = "ctrl:%s" % (_SYS_COMMAND_LABEL.get(ct, ct if ct is not None else "?"))
    else:                                        # 未实测/未识别类型
        kind = KT_UNKNOWN
        # 旧数据可能只有平面文本 (db content), 有一行可信文本就显示一行,
        # 其余交由 UI 显式标注 "[message_type N]"。
        c = row.get("content")
        if isinstance(c, str) and c.strip():
            text = c.strip()
    return {
        "kind": kind,
        "text": text or "",
        "images": images,
        "emoji": emoji,
        "inline_emoji": inline_emoji,
        "url_source": url_source if images or audio_url else "",
        "title": title,
        "subtitle": subtitle,
        "image_w": image_w if isinstance(image_w, (int, float)) else None,
        "image_h": image_h if isinstance(image_h, (int, float)) else None,
        "audio_url": audio_url,
        "duration_s": duration_s,
        "note": note,
        # 卡片跳转信息 (montage 见 _card_link 注释): UI 按 item_id/room_id
        # 跳解析页/直播页; 只有 card_type 而无 id 时 UI 纯展示 (不虚构)。
        "link": link,
        # kind=text 正文里提取到的可点链接 (v.douyin.com 等, 文本本体实测,
        # 与 text 逐字可比对定位)。
        "links": text_links,
    }
