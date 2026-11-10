# -*- coding: utf-8 -*-
"""直播弹幕实时采集 (2026-10-16 实测打通)

发现路径
--------
1. 抓包语料 `out/cacheurls/all_urls.txt` 里存在客户端真实调用:
   `https://live.douyin.com/webcast/im/fetch/preview/`
   参数含 endpoint=live_pc / identity=audience / fetch_rule=1 /
   need_persist_msg_count=15 / resp_content_type=protobuf
2. 该端点返回 `application/protobuffer`, 内含
   - WebcastRoomDataSyncMessage / WebcastRoomStatsMessage
   - WebcastChatMessage (真实弹幕)
   - 以及服务端下发的 WS 地址 wss://webcast100-ws-web-lf.douyin.com/...
3. WebSocket 直连被服务端静默拒绝 (HTTP 200 而非 101), 但该端点本身
   是**增量长轮询**: 把响应里的 internal_src 回传, 即可持续取到新消息。

protobuf 字段路径 (从真实报文反推, 见 console/PROBE_RESULT.md)
--------------------------------------------------------------
    <ChatMessage wrapper>
      f1 = 'WebcastChatMessage'      方法名
      f2 = payload
          f1.f2 = 消息 id (varint)
          f1.f3 = room_id (varint)
          f2   = User
              f2  = user_id (varint)
              f3  = nickname
              f9  = 头像/徽章
              f38 = user_id (string)
              f46 = sec_uid 形态串
              f68 = nickname (dup)
          f3   = **弹幕正文**
          f9   = { f1: comment_type, f2: 'normal' }
          f15  = 时间戳 (秒)

支持的消息类型 (2026-10-18 复核)
---------------------------------
**已解析成结构化事件**

=============================  ==========================================
WebcastChatMessage            弹幕 -> kind="chat" (正文/昵称/user_id/ts)
WebcastRoomStatsMessage       在线人数 -> kind="stats"
WebcastLikeMessage            **点赞** -> kind="like"   (P3 新增)
WebcastMemberMessage          **进场/关注** -> kind="member" (P3 新增)
WebcastSocialMessage          **分享/关注** -> kind="social" (P3 新增)
=============================  ==========================================

**只记类型名** (``kind="event"`` / ``kind="type_seen"``, 不解析字段):
Gift / Lottery / Control / RoomUserSeq / RoomDataSync / LiveShopping /
LiveEcomGeneral / BattleStatus / Linkmic* / BackupSEI 等。

**P3 的重要实测结论 (务必先读)**
``/webcast/im/fetch/preview/`` + ``identity=audience`` 这条通道 *根本没有*
下发 Like / Member / Social 三类消息。2026-10-18 对 4 个真实开播房间
(最高 1.09 万在线) 累计采样约 4 分钟, 并对比了 ``need_persist_msg_count=100``
/ ``fetch_rule=2`` / ``identity=user`` / 去掉 ``preview`` 四种变体, 三类消息
命中数均为 **0**。实际下发的只有 Chat / RoomStats / RoomDataSync /
LiveShopping / LiveEcomGeneral / Linkmic* / BackupSEI。

因此下面的三个解析器的**外层字段号无法实测确认** (没有报文样本), 采取两条
防御措施:
1. 字段号按抖音公开 webcast 协议写第一猜测, 再用 ``_find_user`` 做**结构兜底**
   —— 无论 User 落在哪一号, 只要能认出 User 结构就取得到昵称/user_id;
   User 内部字段号 (f2/f3/f38/f46) 已由弹幕解析实测确认, 可放心依赖。
2. 解析不出必需字段时**不返回空对象**, 改为退回 ``{"kind":"event",
   "fields":[(字段号, wire_type), ...]}``, 把报文形状暴露出来, 便于将来
   服务端真下发了立刻按真实字段号修正 —— 宁可报"没解出来", 也不装作解出来了。
"""
from __future__ import annotations

import json
import re
import ssl
import time
import urllib.parse
import urllib.request
from collections import Counter, defaultdict
from typing import Any, Dict, Iterator, List, Optional, Tuple

CHAT_PATH = "/webcast/im/fetch/preview/"

# 服务端会下发的这些消息类型; 只有 ChatMessage 是正文弹幕, 其余为事件
MESSAGE_TYPES = (
    "WebcastChatMessage",
    "WebcastGiftMessage",
    "WebcastLikeMessage",
    "WebcastMemberMessage",
    "WebcastSocialMessage",
    "WebcastLotteryMessage",
    "WebcastRoomStatsMessage",
    "WebcastRoomDataSyncMessage",
    "WebcastControlMessage",
    "WebcastRoomUserSeqMessage",
)

# 福袋/红包类消息不计入用户发言频次 (用户明确要求)
LOTTERY_TYPES = ("WebcastLotteryMessage",)
LOTTERY_HINTS = ("\u798f\u888b", "\u7ea2\u5305", "\u53e3\u4ee4")

# 礼物/表情在本通道不是独立消息, 而是以 [名称] 形式混在弹幕正文里。
# 实测样本: [比心] [爱心] [赞] [666] [色] [微笑] [抠鼻] [互粉] [左边]
BRACKET_RE = re.compile(r"\[([^\[\]]{1,12})\]")
# 纯表情/纯点赞语义的 token 不计入"礼物"分类
NON_GIFT_TOKENS = {"赞", "点赞", "微笑", "左边", "右边", "笑哭", "鼓掌", "666"}


# --------------------------------------------------------------------------
# 最小 protobuf wire 解码 (只覆盖 varint / length-delimited)
# --------------------------------------------------------------------------
def _varint(buf: bytes, i: int) -> Tuple[int, int]:
    r = 0
    s = 0
    while i < len(buf):
        b = buf[i]
        i += 1
        r |= (b & 0x7F) << s
        s += 7
        if not b & 0x80:
            return r, i
    return r, i


def _fields(buf: bytes) -> List[Tuple[int, int, Any]]:
    """返回 [(field_no, wire_type, value), ...]"""
    out: List[Tuple[int, int, Any]] = []
    i = 0
    while i < len(buf):
        try:
            key, i = _varint(buf, i)
        except Exception:
            break
        fn, wt = key >> 3, key & 7
        if fn == 0:
            break
        if wt == 0:
            v, i = _varint(buf, i)
            out.append((fn, 0, v))
        elif wt == 2:
            ln, i = _varint(buf, i)
            if i + ln > len(buf):
                break
            out.append((fn, 2, buf[i:i + ln]))
            i += ln
        elif wt == 5:
            i += 4
        elif wt == 1:
            i += 8
        else:
            break
    return out


def _u8(x: bytes) -> Optional[str]:
    try:
        s = x.decode("utf-8")
    except Exception:
        return None
    if not s:
        return None
    return s if all(ord(ch) >= 32 for ch in s) else None


def _get(fields: List[Tuple[int, int, Any]], no: int, wt: Optional[int] = None) -> Any:
    for fn, w, v in fields:
        if fn == no and (wt is None or w == wt):
            return v
    return None


def _sub(x: Any) -> Optional[List[Tuple[int, int, Any]]]:
    if isinstance(x, (bytes, bytearray)) and len(x) >= 2:
        return _fields(bytes(x))
    return None


def _looks_like_msg(s: str) -> bool:
    return s.startswith("Webcast") and s.endswith("Message")


def walk_messages(buf: bytes, _d: int = 0) -> List[Dict[str, Any]]:
    """递归找出所有 Webcast*Message 节点, 返回 {type, node:[fields]}。"""
    found: List[Dict[str, Any]] = []
    if _d > 8:
        return found
    for _fn, wt, v in _fields(buf):
        if wt != 2 or not isinstance(v, (bytes, bytearray)):
            continue
        node = _fields(bytes(v))
        if not node:
            continue
        head = _get(node, 1, 2)
        hs = _u8(head) if isinstance(head, (bytes, bytearray)) else None
        if hs and _looks_like_msg(hs):
            found.append({"type": hs, "node": node})
        else:
            found.extend(walk_messages(bytes(v), _d + 1))
    return found


def _extract_chat(node: List[Tuple[int, int, Any]]) -> Dict[str, Any]:
    """ChatMessage -> {nickname, content, user_id, sec_uid, ts}"""
    payload = _sub(_get(node, 2, 2))
    if not payload:
        return {}
    user = _sub(_get(payload, 2, 2)) or []
    nickname = _u8(_get(user, 3, 2) or b"") or _u8(_get(user, 68, 2) or b"") or ""
    user_id = _get(user, 38, 2)
    user_id_s = _u8(user_id) if isinstance(user_id, (bytes, bytearray)) else None
    if not user_id_s:
        iv = _get(user, 2, 0)
        user_id_s = str(iv) if isinstance(iv, int) else ""
    sec = _u8(_get(user, 46, 2) or b"") or ""
    content = _u8(_get(payload, 3, 2) or b"") or ""
    ts = _get(payload, 15, 0)
    mid = _sub(_get(payload, 1, 2))
    msg_id = (_get(mid, 2, 0) if mid else None)
    ctype = _sub(_get(payload, 9, 2)) or []
    return {
        "nickname": nickname,
        "content": content,
        "user_id": user_id_s,
        "sec_uid": sec,
        "ts": int(ts) if isinstance(ts, int) else 0,
        "msg_id": str(msg_id) if isinstance(msg_id, int) else "",
        "comment_type": (_u8(_get(ctype, 2, 2) or b"") or ""),
    }


def _extract_stats(node: List[Tuple[int, int, Any]]) -> Dict[str, Any]:
    """RoomStatsMessage -> {online_user_count, online_str, peak, stat2}

    实测路径 (2026-10-16, 27 万人房间):
        f2.2 = '10万+'      分档显示串
        f2.3 = '10万+'
        f2.4 = '10万+在线观众'
        f2.5 = 336271       实时在线观众数
        f2.6 = 1663849727   未标注统计量 (疑似音币/累计值, 语义未确认)
        f2.9 = 336271       与 f2.5 相同
        f2.10 = 1

    2026-10-18 复核 (3 个真实房间逐字段 dump): 本消息**只有在线人数**,
    没有再下发任何计数字段 —— f2.6 恒为 1663849727 (与房间无关的常量),
    不存在 like_count / digg_count / total_like。点赞累计要走
    ``webcast_async.room_enter_by_room_id`` (见该方法的 docstring)。
    """
    payload = _sub(_get(node, 2, 2))
    if not payload:
        return {}
    s2 = _u8(_get(payload, 2, 2) or b"") or ""
    s3 = _u8(_get(payload, 3, 2) or b"") or ""
    s4 = _u8(_get(payload, 4, 2) or b"") or ""
    f5 = _get(payload, 5, 0)
    f6 = _get(payload, 6, 0)
    f9 = _get(payload, 9, 0)
    return {
        "online_bucket": s2 or s3,
        "online_label": s4,
        "online_user_count": f5 if isinstance(f5, int) else f9,
        "stat_unlabeled_6": f6 if isinstance(f6, int) else None,
    }


# --------------------------------------------------------------------------
# 点赞 / 进场 / 分享 (P3, 2026-10-18)
# --------------------------------------------------------------------------
# 字段号来源与可信度:
#   * User 子结构 (f2=user_id varint, f3=nickname, f38=user_id str, f46=sec_uid)
#     —— 由弹幕解析实测确认, 三类事件共用的 User 是同一个 message。
#   * 外层字段号 (哪个号装 User / count / total / action)
#     —— **未实测确认**。本通道实测不下发这三类消息 (详见模块 docstring),
#        所以只能按公开协议写第一猜测, 并靠 _find_user / _find_int 做结构兜底。
def _user_brief(sub: Any) -> Dict[str, str]:
    """把一段疑似 User 的字节解成 {user_id, nickname, sec_uid}; 认不出返回 {}。

    User 的内部字段号是实测确认过的, 这里只做"这段字节像不像 User"的判断:
    有昵称, 或者有明确形态的 user_id。头像/徽章那类二进制块解不出可读串,
    自然被 _u8 过滤掉, 不会误判。
    """
    if not isinstance(sub, (bytes, bytearray)):
        return {}
    f = _sub(sub)
    if not f:
        return {}
    nickname = _u8(_get(f, 3, 2) or b"") or _u8(_get(f, 68, 2) or b"") or ""
    uid_s = _u8(_get(f, 38, 2) or b"") or ""
    if not uid_s:
        iv = _get(f, 2, 0)
        # user_id 是 9~11 位量级的整数; 用位数量级挡掉 accent/icon 之类的偶然小值
        if isinstance(iv, int) and 10 ** 5 <= iv < 10 ** 13:
            uid_s = str(iv)
    if not nickname and not uid_s:
        return {}
    if nickname.startswith("Webcast") or nickname.startswith("http"):
        return {}
    return {"user_id": uid_s, "nickname": nickname,
            "sec_uid": _u8(_get(f, 46, 2) or b"") or ""}


def _find_user(payload: List[Tuple[int, int, Any]],
               prefer: Optional[int] = None) -> Tuple[Dict[str, str], Optional[int]]:
    """在 payload 里定位 User 子结构, 返回 (user, 命中的字段号)。

    先试 ``prefer`` (公开协议里的字段号), 失败就遍历所有 length-delimited 字段,
    取第一个能被 _user_brief 认出的。这样即使外层字段号记错了也还能取到人,
    而"取到人"是这三类事件唯一必需的信息。
    """
    if prefer is not None:
        u = _user_brief(_get(payload, prefer, 2))
        if u:
            return u, prefer
    for fn, wt, v in payload:
        if wt != 2:
            continue
        u = _user_brief(v)
        if u:
            return u, fn
    return {}, None


def _find_int(payload: List[Tuple[int, int, Any]], prefer: int,
              lo: int = 0, hi: int = 10 ** 12) -> Tuple[Optional[int], Optional[int]]:
    """取一个落在 [lo, hi) 的 varint, 先试 prefer 号; 用于 count/total/action。

    取样范围很宽, 所以只当**候选值**用: 调用方还会按语义再校验一次
    (例如点赞的 count 必须 > 0), 校验不过就走 raw 退化分支。
    """
    v = _get(payload, prefer, 0)
    if isinstance(v, int) and lo <= v < hi:
        return v, prefer
    for fn, wt, x in payload:
        if wt == 0 and isinstance(x, int) and lo <= x < hi:
            return x, fn
    return None, None


def _raw_shape(node: List[Tuple[int, int, Any]]) -> List[List[int]]:
    """报文形状快照: 顶层 [(字段号, wire_type), ...], 去重保序。

    这是"解不出来"时的退化产物 —— 有它就能在下一次真实报文上反推字段号,
    比返回空 dict 有用得多。
    """
    out: List[List[int]] = []
    seen = set()
    for fn, wt, _v in node:
        if (fn, wt) in seen:
            continue
        seen.add((fn, wt))
        out.append([fn, wt])
    return out


def _payload_of(node: List[Tuple[int, int, Any]]) -> List[Tuple[int, int, Any]]:
    """包装层 f2 即消息体; 拿不到就退回整层。"""
    return _sub(_get(node, 2, 2)) or node


def _extract_like(node: List[Tuple[int, int, Any]]) -> Dict[str, Any]:
    """LikeMessage -> {user_id, nickname, count, total}

    公开协议: f2=count, f3=total, f5=User。
    实测补充: 本通道不下发该消息, 所以 count/total 用的号是**推测**;
    点赞洪峰里服务端还会把多次点赞合并成一条 (count>1), 因此下游按用户累加。
    """
    payload = _payload_of(node)
    user, _uf = _find_user(payload, prefer=5)
    count, _cf = _find_int(payload, prefer=2, lo=1)
    total, _tf = _find_int(payload, prefer=3, lo=0)
    # 连 count/total 都找不到时宁可退化成"字段形状": 一条 count=0 的点赞事件
    # 对插件是噪声, 还会让人误以为解析成功了。
    if not user or not (count or total):
        return {}
    return {"user_id": user["user_id"], "nickname": user["nickname"],
            "sec_uid": user["sec_uid"],
            "count": count or 0, "total": total if total is not None else count or 0}


def _extract_member(node: List[Tuple[int, int, Any]]) -> Dict[str, Any]:
    """MemberMessage -> {user_id, nickname, action, action_desc, member_count}

    公开协议: f2=User, f3=member_count, f10=action, f11=action_description。
    action 是枚举 (1=进场, 2=关注, 3=分享 一类), 具体取值**未实测确认**,
    所以只透传原始数字 + 可读描述串, 由插件自己决定怎么解释。
    """
    payload = _payload_of(node)
    user, _uf = _find_user(payload, prefer=2)
    if not user:
        return {}
    action, _af = _find_int(payload, prefer=10, lo=0, hi=1000)
    desc = _u8(_get(payload, 11, 2) or b"") or ""
    if action is None:
        # f9/f3 也可能是 action/member_count, 取值可疑但比丢掉强; 描述串能兜底判断
        action, _af = _find_int(payload, prefer=9, lo=0, hi=1000)
    mc, _ = _find_int(payload, prefer=3, lo=0)
    return {"user_id": user["user_id"], "nickname": user["nickname"],
            "sec_uid": user["sec_uid"], "action": action,
            "action_desc": desc, "member_count": mc}


def _extract_social(node: List[Tuple[int, int, Any]]) -> Dict[str, Any]:
    """SocialMessage -> {user_id, nickname, action, action_desc, share_type}

    公开协议: f2=User, f3=share_type, f4=action, f5=action_description。
    同样**未实测确认**; action 与 share_type 的枚举含义需真实报文才能定。
    """
    payload = _payload_of(node)
    user, _uf = _find_user(payload, prefer=2)
    if not user:
        return {}
    action, _af = _find_int(payload, prefer=4, lo=0, hi=1000)
    desc = _u8(_get(payload, 5, 2) or b"") or ""
    share_type, _ = _find_int(payload, prefer=3, lo=0, hi=1000)
    return {"user_id": user["user_id"], "nickname": user["nickname"],
            "sec_uid": user["sec_uid"], "action": action or 0,
            "action_desc": desc, "share_type": share_type}


# 消息类型 -> (kind, 解析函数)。只登记**确实想解析**的类型; 其余走"只记类型名"。
EVENT_PARSERS: Dict[str, Tuple[str, Any]] = {
    "WebcastLikeMessage": ("like", _extract_like),
    "WebcastMemberMessage": ("member", _extract_member),
    "WebcastSocialMessage": ("social", _extract_social),
}


def extract_event(mtype: str, node: List[Tuple[int, int, Any]]) -> Optional[Dict[str, Any]]:
    """解析 Like/Member/Social。不是登记类型 -> None。

    成功: ``{"kind": "like"|"member"|"social", ...字段}``
    失败: ``{"kind": "event", "type": mtype, "fields": [[号, wire_type], ...],
            "unparsed": True}``
    —— 失败绝不返回空 dict, 更不冒充成功; 下游据此计数并保留报文形状。
    """
    spec = EVENT_PARSERS.get(mtype)
    if not spec:
        return None
    kind, fn = spec
    try:
        d = fn(node)
    except Exception:
        d = {}
    if not d:
        # 记的是**消息体**的形状 (不是 f1/f2 包装层), 因为不确定的字段号在消息体里
        return {"kind": "event", "type": mtype, "unparsed": True,
                "fields": _raw_shape(_payload_of(node))}
    return {"kind": kind, **d}


def _extract_generic(node: List[Tuple[int, int, Any]], mtype: str) -> Dict[str, Any]:
    """非弹幕事件: 抽出可读字符串 + 数值, 用于礼物/点赞/进场等计数。"""
    payload = _sub(_get(node, 2, 2)) or node
    strings: List[str] = []
    for fn, wt, v in payload:
        if wt == 2 and isinstance(v, (bytes, bytearray)):
            s = _u8(v)
            if s and len(s) >= 2 and not s.startswith("http"):
                strings.append(s)
            else:
                sub = _sub(v)
                if sub:
                    for f2, w2, v2 in sub:
                        if w2 == 2 and isinstance(v2, (bytes, bytearray)):
                            s2 = _u8(v2)
                            if s2 and len(s2) >= 2 and not s2.startswith("http"):
                                strings.append(s2)
    return {"type": mtype, "strings": strings[:8]}


# --------------------------------------------------------------------------
# HTTP 长轮询
# --------------------------------------------------------------------------
class ChatPoller:
    """`/webcast/im/fetch/preview/` 增量长轮询客户端 (只读)。

    用法:
        p = ChatPoller(client, acct, room_id)
        for msg in p.stream(seconds=15):
            ...
    """

    def __init__(self, client, acct, room_id: str,
                 interval: float = 2.5, timeout: int = 25):
        self.client = client
        self.acct = acct
        self.room_id = str(room_id)
        self.interval = max(1.5, float(interval))
        self.timeout = timeout
        self.internal_src: Optional[str] = None
        self.seq = 1
        self.wrds_v = ""
        self.polls = 0
        self.bytes_total = 0
        self.seen_msg_ids: set = set()

    # -- 构造真实客户端参数 (与抓包 URL 对齐) --
    def _params(self) -> Dict[str, Any]:
        sm = self.acct.sign_material
        from console.live import CAPTURED_MS_TOKEN
        return {
            "resp_content_type": "protobuf",
            "did_rule": "3",
            "device_id": "",
            "app_name": "douyin_web",
            "endpoint": "live_pc",
            "support_wrds": "1",
            "user_unique_id": sm.get("webid") or "",
            "room_id": self.room_id,
            "identity": "audience",
            "need_persist_msg_count": "15",
            "insert_task_id": "0",
            "live_reason": "",
            "version_code": "180800",
            "last_rtt": "0",
            "live_id": "1",
            "aid": "6383",
            "fetch_rule": "1",
            "cursor": "",
            "internal_ext": self.internal_src or "",
            "device_platform": "web",
            "cookie_enabled": "true",
            "screen_width": "1707",
            "screen_height": "1067",
            "browser_language": "zh-CN",
            "browser_platform": "Win32",
            "browser_online": "true",
            "tz_name": "Asia/Shanghai",
            "update_version_code": "807000",
            "pc_client_type": "2",
            "msToken": sm.get("msToken") or CAPTURED_MS_TOKEN,
            "verifyFp": sm.get("verifyFp") or "",
            "fp": sm.get("fp") or "",
            "webid": sm.get("webid") or "",
            "uifid": sm.get("uifid") or "",
        }

    def _url(self) -> str:
        qs = urllib.parse.urlencode(self._params())
        sig = self.client.signer.sign(qs)
        return ("https://live.douyin.com%s?%s&a_bogus=%s"
                % (CHAT_PATH, qs, urllib.parse.quote(sig["X-Bogus"], safe="")))

    def _headers(self, sig: Dict[str, str]) -> Dict[str, str]:
        ck = "; ".join("%s=%s" % (k, v) for k, v in self.acct.cookies.items())
        return {
            "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                           "(KHTML, like Gecko) douyin/8.7.0 Chrome/136.0.7103.59 "
                           "Electron/36.4.0 Safari/537.36 awemePcClient/8.7.0 "
                           "buildId/495279540"),
            "Referer": "https://live.douyin.com/",
            "Cookie": ck,
            "X-Bogus": sig["X-Bogus"],
            "X-MS-STUB": sig["msStub"],
            "Accept": "*/*",
        }

    # -- 单次拉取 --
    def poll_once(self) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
        qs = urllib.parse.urlencode(self._params())
        sig = self.client.signer.sign(qs)
        url = ("https://live.douyin.com%s?%s&a_bogus=%s"
               % (CHAT_PATH, qs, urllib.parse.quote(sig["X-Bogus"], safe="")))
        req = urllib.request.Request(url, headers=self._headers(sig))
        opener = getattr(self.client, "_opener", None)
        if opener is None and hasattr(self.client, "_account"):
            opener = getattr(self.client._account, "get_urllib_opener", lambda: None)()
        call_open = opener.open if opener is not None else lambda q, **kw: urllib.request.urlopen(q, timeout=self.timeout, context=ssl.create_default_context())
        with call_open(req) as resp:
            body = resp.read()
            ctype = resp.headers.get("Content-Type") or ""
        self.polls += 1
        self.bytes_total += len(body)

        m = re.search(rb"internal_src:[\x20-\x7e]{20,240}", body)
        if m:
            self.internal_src = m.group().decode("ascii", "replace")
        m = re.search(rb"seq:(\d+)", body)
        if m:
            self.seq = int(m.group(1))
        m = re.search(rb"wrds_v:(\d+)", body)
        if m:
            self.wrds_v = m.group(1).decode()

        meta = {"bytes": len(body), "content_type": ctype, "poll": self.polls,
                "seq": self.seq}
        return self._decode(body), meta

    # -- protobuf -> 结构化事件 --
    def _decode(self, body: bytes) -> List[Dict[str, Any]]:
        events: List[Dict[str, Any]] = []
        try:
            msgs = walk_messages(body)
        except Exception:
            return events
        seen_types = set()
        for m in msgs:
            t = m["type"]
            seen_types.add(t)
            if t == "WebcastChatMessage":
                d = _extract_chat(m["node"])
                if not d.get("content") and not d.get("nickname"):
                    continue
                mid = d.get("msg_id") or (d.get("user_id", "") + "|" + d.get("content", ""))
                if mid in self.seen_msg_ids:
                    continue
                self.seen_msg_ids.add(mid)
                events.append({"kind": "chat", **d,
                               "is_lottery": any(h in (d.get("content") or "")
                                                 for h in LOTTERY_HINTS)})
            elif t in EVENT_PARSERS:
                # 点赞/进场/分享: 解出来是结构化事件, 解不出来是"字段形状"事件
                ev = extract_event(t, m["node"])
                if ev:
                    events.append(ev)
            else:
                if t == "WebcastRoomStatsMessage":
                    d = _extract_stats(m["node"])
                    if d.get("online_user_count") is not None:
                        events.append({"kind": "stats", **d})
                else:
                    events.append({"kind": "event", "type": t})
        for t in sorted(seen_types):
            if t != "WebcastChatMessage":
                events.append({"kind": "type_seen", "type": t})
        return events

    # -- 持续流 --
    def stream(self, seconds: float = 15.0) -> Iterator[Dict[str, Any]]:
        deadline = time.time() + seconds
        while time.time() < deadline:
            try:
                events, meta = self.poll_once()
            except Exception as e:
                yield {"kind": "error", "error": "%s: %s" % (type(e).__name__, e)}
                time.sleep(self.interval)
                continue
            yield {"kind": "poll", **meta}
            for e in events:
                yield e
            time.sleep(self.interval)


def collect(client, acct, room_id: str, seconds: float = 15.0,
            interval: float = 2.5,
            gift_catalog_data: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """采集一个时间窗的弹幕, 并直接给出派生指标。

    参数:
        gift_catalog_data  可选。传入 console/live.py: gift_catalog() 的结果,
                          则 top_gifts 会附带真实礼物名与音币价格。

    返回:
        total          去重后的弹幕总条数
        speech_total   计入发言频次的条数 (已排除福袋/红包口令)
        top_speakers   高频发言用户 (按条数降序)
        messages       抽样正文
        types_seen     观察到的消息类型
    """
    p = ChatPoller(client, acct, room_id, interval=interval)
    chats: List[Dict[str, Any]] = []
    types: Counter = Counter()
    errors: List[str] = []
    stats: List[Dict[str, Any]] = []
    deadline = time.time() + seconds
    while time.time() < deadline:
        try:
            events, meta = p.poll_once()
        except Exception as e:
            errors.append("%s: %s" % (type(e).__name__, e))
            time.sleep(interval)
            continue
        for e in events:
            if e.get("kind") == "chat":
                chats.append(e)
                types["chat"] += 1
            elif e.get("kind") == "stats":
                stats.append({k: e.get(k) for k in
                              ("online_user_count", "online_bucket", "online_label",
                               "stat_unlabeled_6")})
            elif e.get("kind") == "event":
                types[e.get("type", "?")] += 1
            elif e.get("kind") == "type_seen":
                types.setdefault(e["type"], 0)
        time.sleep(interval)

    speech = [c for c in chats if not c.get("is_lottery")]
    by_user: Dict[str, Dict[str, Any]] = defaultdict(
        lambda: {"user_id": "", "nickname": "", "count": 0, "contents": []})
    for c in speech:
        k = c.get("user_id") or c.get("nickname") or "?"
        e = by_user[k]
        e["user_id"] = c.get("user_id", "")
        e["nickname"] = c.get("nickname", "")
        e["count"] += 1
        if len(e["contents"]) < 3:
            e["contents"].append(c.get("content", ""))
    top = sorted(by_user.values(), key=lambda x: -x["count"])[:20]

    # 礼物/表情: 本通道无独立 GiftMessage, 只能从正文 [token] 提取
    bracket = Counter()
    plain_text = 0
    for c in chats:
        txt = c.get("content") or ""
        toks = BRACKET_RE.findall(txt)
        if toks:
            for t in toks:
                bracket[t] += 1
        else:
            plain_text += 1
    gift_like = {k: v for k, v in bracket.items() if k not in NON_GIFT_TOKENS}
    top_gifts = sorted(gift_like.items(), key=lambda x: -x[1])[:20]

    # 可选: 传入礼物目录, 把 [token] 映射成真实礼物名 + 音币价格
    priced = None
    if gift_catalog_data:
        wmap = dict(gift_catalog_data.get("trigger_word_map") or {})
        by_name = {g.get("name"): g for g in (gift_catalog_data.get("gifts") or [])}
        enriched = []
        for tok, cnt in top_gifts:
            g = by_name.get(tok)
            enriched.append({
                "token": tok,
                "count": cnt,
                "gift_name": (wmap.get(tok) or (g or {}).get("name")),
                "diamond_count": (g or {}).get("diamond_count"),
            })
        top_gifts = enriched
        priced = sorted(
            [g for g in (gift_catalog_data.get("gifts") or [])
             if isinstance(g.get("diamond_count"), int) and g["diamond_count"] > 0],
            key=lambda x: -x["diamond_count"])[:20]

    # 在线人数波动 = 进出房间速率的近似
    online_series = [s["online_user_count"] for s in stats
                     if s.get("online_user_count") is not None]
    online_delta = (online_series[-1] - online_series[0]) if len(online_series) > 1 else None
    latest = stats[-1] if stats else {}

    return {
        "room_id": str(room_id),
        "window_seconds": round(seconds, 1),
        "polls": p.polls,
        "bytes": p.bytes_total,
        "total": len(chats),
        "speech_total": len(speech),
        "lottery_excluded": len(chats) - len(speech),
        "unique_speakers": len(by_user),
        "plain_text": plain_text,
        "top_speakers": top,
        "bracket_tokens": dict(bracket.most_common(20)),
        "top_gifts": (top_gifts if not gift_catalog_data
                      else [{"name": g["gift_name"] or g["token"], "count": g["count"],
                             "token": g["token"], "diamond_count": g["diamond_count"],
                             "diamond_total": (g["diamond_count"] or 0) * g["count"]}
                            for g in top_gifts]),
        "gift_catalog_top": priced,
        "messages": [{"nickname": c.get("nickname"), "content": c.get("content"),
                      "ts": c.get("ts"), "user_id": c.get("user_id") or ""} for c in chats[-30:]],
        "room_stats": {
            "online_user_count": latest.get("online_user_count"),
            "online_bucket": latest.get("online_bucket"),
            "online_label": latest.get("online_label"),
            "stat_unlabeled_6": latest.get("stat_unlabeled_6"),
            "online_series": online_series,
            "online_delta": online_delta,
            "samples": len(online_series),
        },
        "types_seen": dict(types),
        "errors": errors[:5],
    }
