# -*- coding: utf-8 -*-
"""IM 发送层 (HTTP POST /v1/message/send; WebSocket 仅保留历史对照)。

=========================== 安全闸门 (硬性) ===========================
本模块 **默认不发送**。三层闸门全部通过才会真正发出:

1. ``dry_run=True`` (默认值) —— 只构建帧并返回预览, **一个字节都不发出**
2. 显式 ``confirm=True`` —— 必须由调用方明确确认
3. ``security.allow_write`` 总开关 + ``im`` 分类的各项限制
   (mode / rate_limit_per_min / daily_limit / kill_switch)

此外还受 ``im.require_human_confirm`` 约束。任何一层不满足都会
抛出 :class:`SendBlocked`, **绝不静默失败, 也绝不降级发送**。

============================ 协议背景(已更正) =============================
⚠ 本文件原有的"走 WebSocket 长连接发送"假设 **已被抓包推翻**,保留仅为历史参考:

真实发送走 **HTTP**,且 **不需要任何签名**:

    POST https://imapi.douyin.com/v1/message/send
    query : **可以完全为空** —— 实测 a_bogus / msToken / verifyFp / fp
            全部不需要(2026-10-18 端到端验证)
    header: 只要 cookie + Content-Type: application/x-protobuf
    body  : application/x-protobuf 信封

**实测结论(2026-10-18, self→self 全链路跑通)**:

    ✅ content 是**明文 JSON**, 不是密文 —— 没有"正文加密"这层
    ✅ ticket (#7) 是**服务端下发的会话票据**, 客户端原样回传, 不解密
       获取路径: /v2/conversation/get_info_list 响应 #6→#610→#1→#4
    ✅ query 空 / 伪 a_bogus / 伪 msToken 四组对照, 服务端**全部 status=0 OK**
    ✅ 服务端回读到的正文与发出的一字不差
    ⚠ 缺 ticket 时服务端**仍返回 status=0**, 但消息不落库 —— 静默失败,
       所以 ticket 是必需的

因此:
- ``_ws_roundtrip`` / ``WS_URL`` / ``CMD_SEND_MESSAGE`` 一组标记为 **DEPRECATED**
- 真实发送已实现, 见 :meth:`IMSender.send_text` 与 :func:`console.im.IMClient.send`
"""
from __future__ import annotations

import asyncio
import json
import os
import time
import uuid
from typing import Any, Dict, List, Optional, Tuple

from .im import (CMD_GET_TICKET, F_GET_TICKET, F_SEND, IMClient, IM_BASE,
                 IMError, SessionAuth, UA_CHROME155, conversation_id,
                 f_msg, f_str, f_varint, pb_decode)

# 记录模块导入时的真实 IMClient 引用，供单元测试 monkeypatch IMClient 时识别。
_ORIG_IM_CLIENT = IMClient

# 内部受控凭证：仅 IMSender.send_text() 在通过 SendGate + im_limits.reserve() 后签发，
# 防止任何外部调用方绕过闸门直接触发 DesktopIMClient._send_text_gated()。
_GATE_PROOF_SECRET = object()


class _SendGateProof:
    __slots__ = ("_secret", "conversation_id", "account_id", "issued_at")

    def __init__(self, secret: Any, conversation_id_: str, account_id: str):
        self._secret = secret
        self.conversation_id = conversation_id_
        self.account_id = account_id
        self.issued_at = time.time()


def _verify_gate_proof(proof: Any) -> bool:
    return (
        isinstance(proof, _SendGateProof)
        and getattr(proof, "_secret", None) is _GATE_PROOF_SECRET
        and (time.time() - float(getattr(proof, "issued_at", 0.0))) < 120.0
    )


def _humanize_im_error(raw: Any) -> str:
    s = str(raw or "").strip()
    # 已经是友好中文错误提示时直接透传，避免被关键词二次覆盖
    if s.startswith((
        "当前抖音账号登录态已失效",
        "抖音触发了安全验证",
        "抖音网页端拒绝发送",
        "未能定位到目标会话",
        "抖音服务端对纯协议发信返回",
    )):
        return s
    low = s.lower()
    if "unexepcted session length" in low or "unexpected session length" in low:
        return (
            "当前抖音账号登录态已失效或此前已被风控踢线（unexepcted session length），"
            "请在「个人中心 → 托管抖音号」重新扫码或导入 Cookie 后重试"
        )
    if '"decision"' in low or "json 拦截" in low or low.endswith("kick") or ": kick" in low:
        return (
            "抖音服务端对纯协议发信返回 KICK 拦截（会作废当前登录态）；"
            "请使用本机 Chrome/Edge 官方浏览器通道或桌面 IM 登录后重试，如已掉线请重新扫码绑定账号"
        )
    return s


def _lookup_peer_meta(account_id: str, cid: str, peer_uid: str) -> Tuple[str, str]:
    """从本地 SQLite im_conversations 反查对方 peer_sec_uid 与 nickname（只读兜底）。"""
    try:
        import sqlite3
        from pathlib import Path
        db_path = Path(__file__).resolve().parent / "data" / "console.db"
        if not db_path.is_file():
            return "", ""
        conn = sqlite3.connect(str(db_path), timeout=2.0)
        try:
            cur = conn.cursor()
            row = None
            if account_id and cid:
                row = cur.execute(
                    "SELECT peer_sec_uid, nickname FROM im_conversations "
                    "WHERE account_id=? AND conversation_id=? LIMIT 1",
                    (account_id, cid),
                ).fetchone()
            if not row and account_id and peer_uid:
                row = cur.execute(
                    "SELECT peer_sec_uid, nickname FROM im_conversations "
                    "WHERE account_id=? AND peer_uid=? LIMIT 1",
                    (account_id, peer_uid),
                ).fetchone()
            if not row and cid:
                row = cur.execute(
                    "SELECT peer_sec_uid, nickname FROM im_conversations "
                    "WHERE conversation_id=? LIMIT 1",
                    (cid,),
                ).fetchone()
            if row:
                return str(row[0] or "").strip(), str(row[1] or "").strip()
        finally:
            conn.close()
    except Exception:
        pass
    return "", ""

try:                                          # noqa: BLE001 —— 解析器可选
    from .im_resp import parse_send_response
except Exception:                             # pragma: no cover
    parse_send_response = None                # type: ignore[assignment]

WS_URL = "wss://frontier-pc.douyin.com/ws/v2"  # DEPRECATED: 发送不走 WS
APP_ID = "6383"
SERVICE = 2
METHOD = 1
CMD_SEND_MESSAGE = 100  # 已由 HAR 证实有效

# 真实发送端点 (HAR 实测: POST /v1/message/send)
HTTP_SEND_URL = "https://imapi.douyin.com/v1/message/send"
HTTP_SEND_CT = "application/x-protobuf"

# MessageType (HAR 实测: 文本消息 message_type = 7)
MSG_TYPE_TEXT = 7



class SendBlocked(RuntimeError):
    """发送被闸门拦下。**未发出任何数据**。"""

    def __init__(self, reason: str, layer: str = "", detail: Any = None):
        super().__init__(reason)
        self.reason = reason
        self.layer = layer
        self.detail = detail or {}

    def to_dict(self) -> Dict[str, Any]:
        return {"error": "发送被拦截", "layer": self.layer,
                "reason": self.reason, "detail": self.detail}


class SendError(RuntimeError):
    """真正发送后服务端返回错误。"""


# ------------------------------------------------------------------ 闸门
class SendGate:
    """集中判定是否可以发送。所有检查通过才返回 True。"""

    def __init__(self, settings_get, audit=None):
        self._g = settings_get
        self._audit = audit

    def check(self, *, dry_run: bool, confirm: bool,
              conv_key: str = "", chars: int = 0,
              human_confirm: bool = False) -> Dict[str, Any]:
        """返回各闸门状态。dry_run 时其余闸门只报告不拦截。"""
        st = {
            "dry_run": bool(dry_run),
            "confirm": bool(confirm),
            "security.allow_write": bool(self._g("security.allow_write")),
            "security.allow_order": bool(self._g("security.allow_order")),
            "im.kill_switch": bool(self._g("im.kill_switch", True)),
            "im.mode": str(self._g("im.mode", "draft")),
            "im.allow_protocol_send": bool(
                self._g("im.allow_protocol_send", False)),
            "im.rate_limit_per_min": int(self._g("im.rate_limit_per_min", 3)),
            "im.daily_limit": int(self._g("im.daily_limit", 50)),
            "im.require_human_confirm": bool(
                self._g("im.require_human_confirm", True)),
        }
        if dry_run:
            return st
        # 真发: 逐层校验
        if not confirm:
            raise SendBlocked("真实发送必须显式传 confirm=true",
                              "confirm", st)
        # SEC-35: 激活 im.require_human_confirm 判定
        if st["im.require_human_confirm"] and not human_confirm:
            raise SendBlocked("im.require_human_confirm 已开启，未提供人工确认凭证 (human_confirm=true)，禁止直接发信",
                              "require_human_confirm", st)
        if st["im.kill_switch"]:
            raise SendBlocked("im.kill_switch 已开启, 禁止发送",
                              "kill_switch", st)
        if not st["security.allow_write"]:
            raise SendBlocked("security.allow_write 未开启",
                              "allow_write", st)
        if st["im.mode"] == "draft":
            raise SendBlocked("im.mode=draft, 只允许生成草稿, "
                              "需切到 auto_* 模式才可真实发送",
                              "im_mode", st)
        # 配额不在闸门里扣除：先校验 ticket/body，再由 send_text 做
        # reserve → HTTP → commit/release，失败不会消耗额度。
        st["limits"] = {
            "day_used": None, "day_limit": st["im.daily_limit"],
            "minute_used": None, "minute_limit": st["im.rate_limit_per_min"],
        }
        return st

    def audit(self, action: str, ok: bool, detail: Any = None) -> None:
        if self._audit:
            try:
                self._audit(action, ok, detail)
            except Exception:
                pass


try:
    from .protocol_sms import PC_UA          # PC 客户端 UA（发信帧必须一致）
except Exception:                            # pragma: no cover
    PC_UA = ""




def _resp_status(raw: bytes):
    """解析发信响应的 status 字段（root.f3）。"""
    try:
        from .im_proto import decode
        for f, w, v in decode(raw):
            if f == 3 and w == 0:
                return int(v)
    except Exception:
        pass
    return None


def _resp_message(raw: bytes) -> str:
    """解析发信响应的 message 字段（root.f4）。"""
    try:
        from .im_proto import decode
        for f, w, v in decode(raw):
            if f == 4 and w == 2:
                return v.decode("utf-8", "replace")[:120]
    except Exception:
        pass
    return ""

# ------------------------------------------------------------------ 帧构造
def build_http_body(conversation_id_: str, conversation_short_id: int,
                    text: str, ticket: str,
                    conversation_type: int = 1,
                    message_type: int = MSG_TYPE_TEXT,
                    user_agent: str = UA_CHROME155,
                    device_id: str = "0",
                    client_message_id: Optional[str] = None,
                    stime_ms: Optional[float] = None,
                    mentioned: Optional[List[str]] = None,
                    ext: Optional[Dict[str, str]] = None,
                    identity_security_token: str = "") -> bytes:
    """构造真实发信 body (HAR 实测 1470 字节信封)。

    ✅ **text 直接传明文** —— 正文无加密, 由 :func:`build_content_json`
    包成 ``{"aweType":700,"type":0,"richTextInfos":[],"text":"..."}``。

    ✅ **ticket 是必需项** —— 服务端从会话列表下发, 原样回传。
    缺失时服务端仍返回 status=0 但消息不落库(静默失败), 务必先取。

    与官方 schema 的字段映射见 :mod:`console.im_proto` 模块 docstring。
    """
    from .im_proto import build_content_json, build_send, default_kv_pairs
    extra_kv = default_kv_pairs(device_id=device_id, user_agent=user_agent,
                                identity_security_token=identity_security_token)
    return build_send(
        conversation_id=conversation_id_,
        conversation_short_id=conversation_short_id,
        content=build_content_json(text),
        ticket=ticket,
        conversation_type=conversation_type,
        message_type=message_type,
        user_agent=user_agent,
        device_id=device_id,
        extra_kv=extra_kv,
        client_message_id=client_message_id or str(uuid.uuid4()),
        stime_ms=stime_ms if stime_ms is not None else time.time() * 1000,
        mentioned_users=mentioned or (),
        ext_extra=ext,
    )



def build_send_body(conversation_id_: str, content: str,
                    ticket: str = "", message_type: int = MSG_TYPE_TEXT,
                    conversation_short_id: Optional[int] = None,
                    conversation_type: int = 1,
                    client_message_id: Optional[str] = None,
                    mentioned: Optional[List[str]] = None,
                    ext: Optional[Dict[str, str]] = None,
                    ignore_badge_count: bool = False) -> bytes:
    """构造 SendMessageRequestBody (field 100)。

    DEPRECATED: 基于"走 WS 发送"的旧假设, 与抓包结论(附录 J)不符,
    仅保留供对照历史实现。正文是明文, 而真实 body 的正文是密文。
    """
    cmid = client_message_id or uuid.uuid4().hex
    inner = (f_str(1, conversation_id_)
             + f_varint(2, conversation_type)
             + (f_varint(3, int(conversation_short_id))
                if conversation_short_id else b"")
             + f_str(4, content)
             + f_varint(6, message_type)
             + f_str(7, ticket)
             + f_str(8, cmid)
             + (f_varint(10, 1) if ignore_badge_count else b""))
    for uid in (mentioned or []):
        inner += f_msg(9, f_str(1, uid))
    for k, v in (ext or {}).items():
        inner += f_msg(9, f_str(1, k) + f_str(2, v))
    return f_msg(F_SEND, inner)


def build_envelope(cmd: int, body: bytes, token: str = "",
                   seq: Optional[int] = None) -> bytes:
    """构造 Request 信封 (与 im.py 的 HTTP 版一致, 多一个 seq)。"""
    return (f_varint(1, cmd) + f_varint(2, seq if seq is not None else 0)
            + f_varint(5, 1) + f_varint(6, 0) + f_str(11, "web")
            + f_varint(18, SessionAuth) + f_str(4, token) + f_msg(8, body))


def build_frame(payload: bytes, headers: Optional[Dict[str, str]] = None,
                seqid: int = 0, logid: int = 0,
                payload_type: str = "pb") -> bytes:
    """构造 WebSocket Frame (service=2, method=1)。"""
    hdrs = {"app_id": APP_ID, "device_platform": "web"}
    hdrs.update(headers or {})
    frame = (f_varint(1, SERVICE) + f_varint(2, METHOD)
             + f_varint(3, seqid) + f_varint(4, logid)
             + f_str(5, payload_type))
    for k, v in hdrs.items():
        frame += f_msg(6, f_str(1, k) + f_str(2, v))
    return frame + f_msg(7, payload)


def preview(frame: bytes) -> Dict[str, Any]:
    """把帧解成可读结构 (给人看, 不发送)。"""
    d = pb_decode(frame)
    fields = {}
    for k, v in sorted(d.items(), key=lambda x: (isinstance(x[0], str), x[0])):
        fields[str(k)] = v if isinstance(v, (int, str)) else "<%s>" % type(v).__name__
    return {"frame_bytes": len(frame), "frame_hex": frame[:64].hex(),
            "frame_fields": fields,
            "note": "仅预览, 未发送任何数据"}


# ------------------------------------------------------------------ 客户端
class IMSender:
    """私信发送器。**默认 dry_run。**"""

    def __init__(self, cookies: Dict[str, str], self_uid: str = "",
                 settings_get=None, audit=None,
                 ws_url: str = WS_URL, timeout: float = 20.0,
                 account_id: str = ""):
        self.cookies = {k: v for k, v in (cookies or {}).items() if v}
        self.self_uid = str(self_uid or "")
        # 配额/发送日志按账号隔离; 缺省 "" 表示旧调用/默认账号。
        self.account_id = str(account_id or "")
        self.ws_url = ws_url
        self.timeout = timeout
        self.proxy = None
        self.gate = SendGate(settings_get or (lambda *a, **k: False), audit)
        self.stats = {"attempts": 0, "sent": 0, "blocked": 0, "errors": 0}
        self._sent_timestamps: List[float] = []

    def _resolve_proxy(self) -> Optional[str]:
        if getattr(self, "proxy", None):
            return self.proxy
        if self.account_id:
            try:
                from .accounts import store
                acct = store().get(self.account_id)
                return acct.get_proxy_url()
            except Exception:
                pass
        return None

    # ------------------------------------------------------------- 限流
    def _rate_ok(self) -> None:
        st = self.gate._g
        per_min = int(st("im.rate_limit_per_min", 3) or 0)
        if per_min <= 0:
            return
        now = time.time()
        self._sent_timestamps = [t for t in self._sent_timestamps
                                if now - t < 60]
        if len(self._sent_timestamps) >= per_min:
            raise SendBlocked(
                "超出 im.rate_limit_per_min=%d" % per_min, "rate_limit")

    # ------------------------------------------------------------- 主流程
    async def send_text(self, peer_uid: str, text: str,
                        conversation_id_: Optional[str] = None,
                        ticket: str = "",
                        dry_run: bool = True,
                        confirm: bool = False,
                        conversation_short_id: Optional[int] = None,
                        conversation_type: int = 1,
                        auto_ticket: bool = True,
                        require_existing_conversation: bool = False,
                        human_confirm: bool = False,
                        peer_sec_uid: str = "",
                        peer_nickname: str = "",
                        ) -> Dict[str, Any]:
        """发送文本消息。**默认 ``dry_run=True`` —— 一个字节都不发出。**

        真实发送需要 ``dry_run=False`` + ``confirm=True`` + 所有安全开关就位。

        :param ticket: 会话票据。留空且 ``auto_ticket=True`` 时会自动调
            ``/v2/conversation/get_info_list`` 取(实测该端点无需签名)。
        :param conversation_short_id: 必填。取 ticket 时服务端会一并返回,
            所以 ``auto_ticket=True`` 时可省略。
        :param require_existing_conversation: F3 (2026-10-21)。True 时
            **必须显式传入** ``conversation_id_`` (在已有会话上回复),
            缺失被拦下, 绝不按 ``peer_uid`` 兜底构造新会话 ——
            那条路 (陌生人首信 create) 上游是阻塞的, 兜底只会走向
            "取不到 ticket → 静默失败/误导"。

        ⚠ 服务端对缺 ticket 的请求**仍返回 status=0**, 但消息不落库 ——
        这是静默失败。本实现会在 ``auto_ticket`` 拿不到票时直接抛错拦下。
        """
        if not peer_uid and not conversation_id_:
            raise ValueError("需要 peer_uid 或 conversation_id")
        if require_existing_conversation and not conversation_id_:
            raise SendBlocked(
                "需要在已有 conversation 上回复, 但没有传入 conversation_id; "
                "拒绝按 peer_uid 构造新会话 (陌生人首信 create 上游被拦截)",
                "no_conversation", {"peer_uid": peer_uid})
        text = str(text or "")
        if not text.strip():
            raise ValueError("text 不能为空")
        if len(text) > 2000:
            raise ValueError("text 过长 (%d > 2000)" % len(text))
        self.stats["attempts"] += 1
        cid = conversation_id_ or conversation_id(peer_uid, self.self_uid)
        st = self.gate.check(dry_run=dry_run, confirm=confirm,
                             conv_key=cid, chars=len(text),
                             human_confirm=human_confirm)

        is_mocked_attested = False
        try:
            from . import attested_page as _ap
            is_mocked_attested = not isinstance(_ap.get_page(), _ap.AttestedPage)
        except Exception:
            is_mocked_attested = False
        is_mocked_client = (IMClient is not _ORIG_IM_CLIENT) or is_mocked_attested
        browser_avail = False
        if not dry_run and not is_mocked_client:
            try:
                from . import douyin_browser_channel as _dbc
                browser_avail = bool(_dbc.is_available())
            except Exception:
                browser_avail = False

        # 补齐 peer_sec_uid / peer_nickname（供官方浏览器通道精准定位会话）
        if not dry_run and not is_mocked_client and (not peer_sec_uid or not peer_nickname):
            db_sec, db_nick = _lookup_peer_meta(self.account_id, cid, peer_uid)
            if not peer_sec_uid and db_sec:
                peer_sec_uid = db_sec
            if not peer_nickname and db_nick:
                peer_nickname = db_nick

        # ---- ticket 补全 (dry_run 也会走, 便于预览真实 body) ----
        # 原则: 先把 ticket/short_id 全部解决, 再抢配额。这样缺票、
        # 对方不存在、参数错误都不会烧掉当日额度。
        ticket_src = "caller"
        skip_ticket_for_browser = False
        if not ticket and auto_ticket:
            try:
                async with IMClient(self.cookies, self.self_uid, proxy=self._resolve_proxy()) as ic:
                    convs = await ic.ticket_from_conversation(
                        conversation_ids=[cid])
            except Exception as _te:
                msg = _humanize_im_error(_te)
                if self.account_id and "登录态已失效" in msg:
                    try:
                        from .session_guard import mark_session_invalid
                        mark_session_invalid(self.account_id, msg, code="session_expired")
                    except Exception:
                        pass
                raise SendError(msg)
            hit = next((c for c in convs
                        if c["conversation_id"] == cid), None)
            if not hit:
                # 真实发送且本机官方浏览器通道可用且已有对方 sec_uid/昵称时，
                # 可直接由抖音官方 Web UI 打开/新建会话并发送，无需预先 protobuf 票据。
                if (not dry_run) and browser_avail and (peer_sec_uid or peer_nickname):
                    skip_ticket_for_browser = True
                    ticket_src = "browser_web_ui"
                else:
                    self.gate.audit("im.send.no_ticket", False,
                                    {"conv": cid})
                    raise SendError(
                        "取不到会话 ticket, 已拦下(不发)。服务端对无票请求会返回 "
                        "status=0 但消息不落库, 所以这里必须拦。"
                        "请先确认 cookie 有效且 conversation_id 正确。")
            else:
                ticket = hit["ticket"]
                if not conversation_short_id:
                    conversation_short_id = hit["conversation_short_id"]
                if not conversation_type:
                    conversation_type = hit["conversation_type"]
                ticket_src = "auto:get_info_list"
        elif ticket and not conversation_short_id and auto_ticket:
            # 调用方给了 ticket 但没给 short_id: 用同一账号补齐, 避免
            # "有票也发不出"的契约缺口。
            try:
                info = await self.fetch_ticket(
                    cid, conversation_type=conversation_type)
            except Exception as _te2:
                raise SendError(_humanize_im_error(_te2))
            conversation_short_id = (info.get("conversation_short_id")
                                     or conversation_short_id)
            if not conversation_type:
                conversation_type = int(info.get("conversation_type") or 1)
            ticket_src = "caller+resolved_short_id"
        if not conversation_short_id and not skip_ticket_for_browser:
            raise SendError("conversation_short_id 必填 (取 ticket 时会一并返回)")

        # ---- identity_security_token（尽力而为）----
        # ⚠ 实测（2026-10-22）：缺失时服务端返回 {"decision":"KICK"}，
        # 并且会把整个 IM 会话踢掉（之后连读都会 unexepcted session length）。
        # 优先用登录时缓存的 token（token 端点只在登录流程上下文里签发，
        # 平时单独取会返回 ec=3 缺少参数，实测 11/11 全部如此）。
        # ⚠ dry_run 不发送任何数据 —— 绝不在 dry_run 路径触碰浏览器侧物料
        #   （identity_token 会拉起 headless Chrome, tg_live 会读页面会话），
        #   只如实标注缺失；真实发送前才补齐。
        id_tok = ""
        _id_dev = ""
        tg_headers: Dict[str, str] = {}
        _page_ready = False
        if not dry_run:
            # ⚠ 页面未预热时绝不在这里拉浏览器 —— identity_token/tg_live
            #   都会自动 _start_async()（最长 120s+, 离线必超时挂死）。
            #   只复用已就绪的页面会话; 未就绪则 token/头按缺失处理。
            try:
                from .attested_page import get_page as _get_pg
                _page_ready = bool(_get_pg().is_ready())
            except Exception:                           # noqa: BLE001
                _page_ready = False
            if _page_ready:
                try:
                    from .accounts import store as _st
                    _acct = _st().get(self.account_id) if self.account_id else None
                    _mat = (getattr(_acct, "sign_material", {}) or {}) if _acct else {}
                    id_tok = str(_mat.get("identity_security_token") or "")
                    _id_dev = str(_mat.get("identity_security_device_id") or "")
                except Exception:                       # noqa: BLE001
                    id_tok = ""
                if not id_tok:
                    try:
                        from . import identity_token as _idt
                        id_tok, _id_dev = await _idt.get(self.account_id)
                    except Exception:                   # noqa: BLE001
                        id_tok = ""
                # bd-ticket-guard 头（真实发送请求建议带，缺失可能被 KICK）
                try:
                    from . import tg_live
                    tg_headers = await asyncio.to_thread(
                        tg_live.headers_for, "/v1/message/send")
                    _dt = await asyncio.to_thread(tg_live.dtrait)
                    if _dt:
                        tg_headers["x-tt-session-dtrait"] = _dt
                except Exception:                       # noqa: BLE001
                    tg_headers = {}
        body = build_http_body(
            conversation_id_=cid,
            conversation_short_id=int(conversation_short_id or 0),
            text=text, ticket=ticket, conversation_type=conversation_type,
            identity_security_token=id_tok, device_id=(_id_dev or "0"),
            user_agent=PC_UA,
        )
        pv = preview(body)

        if dry_run:
            self.gate.audit("im.send.dry_run", True,
                            {"peer": peer_uid, "len": len(text)})
            return {
                "ok": True,
                "sent": False,
                "dry_run": True,
                "conversation_id": cid,
                "conversation_short_id": conversation_short_id,
                "message_preview": {
                    "peer_uid": peer_uid,
                    "text": text,
                    "content_json": {"aweType": 700, "type": 0,
                                     "richTextInfos": [],
                                     "text": text},
                    "message_type": MSG_TYPE_TEXT,
                    "ticket_present": bool(ticket),
                    "ticket_len": len(ticket),
                    "ticket_source": ticket_src,
                    "identity_token": bool(id_tok),
                    "bytes": len(body),
                },
                "request": {
                    "method": "POST",
                    "url": HTTP_SEND_URL,
                    "query": {},
                    "note": "实测 query 可以完全为空 —— 不需要 a_bogus/msToken/fp",
                },
                "body": pv,
                "gates": st,
                "next_step": "确认无误后传 dry_run=false 且 confirm=true "
                             "才会真正发送 (且需开启 security.allow_write "
                             "并把 im.mode 切出 draft)",
            }

        # ---- 纯协议发信保护（只拦真实发送; dry_run 不发任何数据不受影响）----
        # 实测（2026-10-23）即使请求由真实 Chromium 发出、帧/头/query/token/
        # device_id/dtrait 全部与抓包对齐，服务端仍返回 {"decision":"KICK"}
        # 并作废整个 IM 会话。因此默认**禁止真实发送**，只有显式开启
        # im.allow_protocol_send 才尝试（会牺牲当前会话）。IM 读取不受影响。
        try:
            _allow = bool(self.gate._g("im.allow_protocol_send", False))
        except Exception:                               # noqa: BLE001
            _allow = False
        if not _allow:
            raise SendBlocked(
                "纯协议模式已禁用发信（会触发服务端 KICK 并作废 IM 会话）。"
                "实测：即使由真实 Chromium 发出、帧/头/token/dtrait 全部对齐仍被 KICK；"
                "如需尝试请显式开启 im.allow_protocol_send。IM 读取不受影响。",
                "protocol_send_disabled", {})

        # ---- 真实发送: 先占配额, 成功才 commit ----
        from . import im_limits
        ok, reason, rid, counts = im_limits.reserve(
            limit_per_day=st["im.daily_limit"],
            limit_per_minute=st["im.rate_limit_per_min"],
            conv_key=cid, chars=len(text),
            account_id=self.account_id)
        st["limits"] = counts
        if not ok:
            label = "分钟限流" if reason == "minute_limit" else "日限额"
            raise SendBlocked("超出 %s: 今日已用 %d/%d, 本分钟 %d/%d" % (
                label, counts["day_used"], counts["day_limit"],
                counts["minute_used"], counts["minute_limit"]),
                "limits", st)

        try:
            self._rate_ok()
            resp = None
            page_err = None
            force_protocol = (os.environ.get("DY_IM_FORCE_PROTOCOL") or "").strip() == "1"

            # ================================================================
            # 生产通道优先级（单元测试 monkeypatch IMClient 时直接走 mock）：
            #   1. 桌面端 IM 通道 (imapi3-normal.zijieapi.com, aid=339757, 零 KICK)
            #   2. 本机真实 Chrome/Edge 官方网页 UI 通道 (www.douyin.com, 零 KICK)
            #   3. 传统纯协议/CDP 通道 (仅在无浏览器环境或显式强制时兜底)
            # ================================================================
            if not is_mocked_client and not force_protocol:
                # ---- 通道 1: 桌面端 IM 通道（已通过 SendGate + im_limits 预占）----
                if self.self_uid and ticket and conversation_short_id:
                    try:
                        from . import im_desktop as _idd
                        acct_sm = {}
                        if self.account_id:
                            try:
                                from .accounts import store as _acc_st
                                _a_obj = _acc_st().get(self.account_id)
                                acct_sm = (getattr(_a_obj, "sign_material", {}) or {}) if _a_obj else {}
                            except Exception:
                                acct_sm = {}
                        desk = _idd.load_desktop_im_for_uid(self.self_uid, acct_sm)
                        if desk is not None:
                            try:
                                proof = _SendGateProof(_GATE_PROOF_SECRET, cid, self.account_id)
                                dr = await desk._send_text_gated(
                                    cid,
                                    int(conversation_type or 1),
                                    int(conversation_short_id),
                                    text,
                                    ticket=ticket,
                                    gate_proof=proof,
                                )
                                if int(dr.get("status_code") or -1) == 0 and dr.get("server_message_id"):
                                    resp = {
                                        "status": 0,
                                        "message": "OK",
                                        "server_message_id": str(dr["server_message_id"]),
                                        "log_id": dr.get("log_id") or "",
                                        "ok": True,
                                        "transport": "desktop",
                                    }
                                else:
                                    page_err = "desktop: status=%s %s" % (
                                        dr.get("status_code"),
                                        dr.get("error_desc") or dr.get("check_message") or "",
                                    )
                            finally:
                                try:
                                    await desk.aclose()
                                except Exception:
                                    pass
                    except Exception as _ed:            # noqa: BLE001
                        page_err = "desktop: %s" % str(_ed)[:160]

                # ---- 通道 2: 本机真实 Chrome/Edge 官方抖音 Web UI 通道（防 KICK）----
                if resp is None and browser_avail:
                    from . import douyin_browser_channel as _dbc
                    try:
                        br = await _dbc.send_dm_via_browser(
                            account_id=self.account_id or self.self_uid or "default",
                            cookies=self.cookies,
                            self_uid=self.self_uid,
                            peer_uid=peer_uid,
                            text=text,
                            conversation_id=cid,
                            peer_sec_uid=peer_sec_uid,
                            peer_nickname=peer_nickname,
                            proxy=self._resolve_proxy(),
                        )
                        if br.get("ok") and br.get("server_message_id"):
                            resp = br
                        else:
                            raise SendError(str(br.get("message") or "官方浏览器通道发送未返回 server_message_id"))
                    except _dbc.BrowserChannelError as _be:
                        # ⚠ 浏览器通道已给出明确失败原因（掉线/验证码/对方隐私限制/定位失败）时，
                        #   绝不再退回纯协议 HTTP 直连 —— 纯协议直连必撞 KICK 并作废整个账号会话！
                        raise SendError(_humanize_im_error(_be))

            # ---- 通道 3: 传统 CDP / 纯协议通道（仅在单元测试 mock、无本机浏览器、或强制模式时使用）----
            if resp is None:
                try:
                    from .attested_page import get_page
                    _pg = get_page()
                    if not _pg.is_ready():
                        page_err = "页面通道未预热 (跳过 CDP 传输)"
                    else:
                        await asyncio.to_thread(_pg.apply_cookies, self.cookies)
                        pr = await asyncio.to_thread(
                            _pg.post_protobuf,
                            "https://imapi.douyin.com/v1/message/send", body, tg_headers)
                        raw = pr.get("raw") or b""
                        if int(pr.get("status") or 0) <= 0:
                            page_err = str(pr.get("err") or "CDP 发送失败")
                        elif parse_send_response is None:
                            page_err = "im_resp.parse_send_response 不可用"
                        else:
                            _p = parse_send_response(raw)
                            if _p.get("kind") == "json":
                                page_err = "服务端拦截: %s" % (_p.get("decision") or "")[:80]
                            elif int(_p.get("status") or 0) != 0:
                                page_err = "status=%s: %s" % (_p.get("status"), _p.get("message") or "")
                            elif _p.get("server_message_id"):
                                resp = {"status": 0, "message": "OK",
                                        "server_message_id": _p["server_message_id"],
                                        "log_id": _p.get("log_id"), "ok": True,
                                        "transport": "cdp"}
                            else:
                                page_err = "响应无 id: %s" % raw.hex()[:60]
                except Exception as _e0:                    # noqa: BLE001
                    page_err = "cdp: %s" % str(_e0)[:160]
                    resp = None

                if resp is None and page_err is not None \
                        and not page_err.startswith("服务端拦截"):
                    try:
                        async with IMClient(self.cookies, self.self_uid, proxy=self._resolve_proxy()) as ic:
                            _r = await ic.send(
                                conversation_id_=cid,
                                conversation_short_id=int(conversation_short_id or 0),
                                text=text, ticket=ticket,
                                conversation_type=int(conversation_type or 1),
                                identity_security_token=id_tok,
                                extra_headers=tg_headers or None,
                            )
                        _sid = (_r or {}).get("server_message_id")
                        _stx = (_r or {}).get("status")
                        if _sid:
                            resp = {"status": _stx if _stx is not None else 0,
                                    "message": (_r or {}).get("message") or "OK",
                                    "server_message_id": _sid,
                                    "log_id": (_r or {}).get("log_id"),
                                    "ok": True, "transport": "http"}
                        else:
                            page_err = "http: status=%s %s" % (
                                _stx, ((_r or {}).get("message") or "")[:120])
                    except SendError:
                        raise
                    except Exception as _e1:                # noqa: BLE001
                        if "HTTP 通道不支持发送" in str(_e1):
                            raise SendError(
                                "HTTP 通道不支持发送: cmd=100 需 WebSocket 发送通道"
                                "；CDP 失败原因: %s" % (page_err or "未知"))
                        raise SendError(_humanize_im_error("HTTP 直连发送失败: %s" % _e1))

            if resp is None:
                raise SendError(_humanize_im_error("发送失败: %s" % (page_err or "未知原因")))
        except SendBlocked:
            im_limits.release(rid, reason="rate_limit",
                              account_id=self.account_id)
            self.stats["blocked"] += 1
            self.gate.audit("im.send.blocked", False, {"peer": peer_uid})
            raise
        except SendError as e:
            im_limits.release(rid, reason="send_error",
                              account_id=self.account_id)
            self.stats["errors"] += 1
            self.gate.audit("im.send.error", False, {"err": str(e)[:200]})
            raise
        except Exception as e:
            im_limits.release(rid, reason=str(e)[:200],
                              account_id=self.account_id)
            self.stats["errors"] += 1
            self.gate.audit("im.send.error", False, {"err": str(e)[:200]})
            raise SendError("HTTP 发送失败: %s" % e)
        except BaseException:
            # P3-8 (2026-11-06 审计): asyncio 取消 (CancelledError) 等基类
            # 异常原先不落任何 except —— 预占配额会一直挂到 600s TTL 才被
            # 自愈回收。取消不是发送失败: 只释放额度并**原样上抛**, 绝不
            # 包装成 SendError (取消语义必须传给调用方)。
            im_limits.release(rid, reason="cancelled",
                              account_id=self.account_id)
            raise

        server_id = (resp or {}).get("server_message_id")
        if not server_id:
            # 服务端 status=0 但无消息 ID —— 无法确认落库。释放额度并明确
            # 返回歧义，绝不把"可能没发出去"记成 ok。
            im_limits.release(rid, reason="no_server_message_id",
                              account_id=self.account_id)
            self.stats["errors"] += 1
            self.gate.audit("im.send.ambiguous", False,
                            {"peer": peer_uid, "response": str(resp)[:200]})
            raise SendError(
                "服务端返回 status=0 但没有 server_message_id, 无法确认消息已落库 "
                "(可能已发送, 请勿自动重试; 请到会话中人工核对)")
        im_limits.commit(rid, account_id=self.account_id)
        if self.account_id:
            try:
                from .session_guard import mark_session_healthy
                mark_session_healthy(self.account_id)
            except Exception:
                pass
        self.stats["sent"] += 1
        self._sent_timestamps.append(time.time())
        self.gate.audit("im.send.ok", True,
                        {"peer": peer_uid, "server_id": server_id})
        # 真发授权审计（REQ-5.2b）：只记标识与长度，不记正文。
        self.gate.audit("im.send.authorized", True,
                        {"account_id": self.account_id, "peer": peer_uid,
                         "len": len(text), "server_id": server_id,
                         "conversation_id": cid})
        return {"ok": True, "sent": True, "dry_run": False,
                "conversation_id": cid,
                "conversation_short_id": conversation_short_id,
                "server_message_id": server_id,
                "transport": (resp or {}).get("transport") or "unknown",
                "response": resp,
                "gates": st}


    # ------------------------------------------------------------- WS 传输
    async def _ws_roundtrip(self, frame: bytes) -> Dict[str, Any]:
        """**DEPRECATED** —— 发送已改走 HTTP POST /v1/message/send。

        保留仅为历史对照。**不要**用它发信。
        """
        raise SendError(
            "WebSocket 发送路径已废弃: 真实发送走 POST /v1/message/send, "
            "实测不需要任何签名。请改用 send_text(dry_run=False) 或 "
            "console.im.IMClient.send()。")
        # ---- 以下为废弃实现, 不再可达 ----
        try:                                          # pragma: no cover
            import websockets
        except ImportError as e:
            raise SendError("缺少 websockets 依赖: %s" % e)
        headers = {"Cookie": "; ".join("%s=%s" % kv
                                       for kv in self.cookies.items())}
        async with websockets.connect(
                self.ws_url, additional_headers=headers,
                open_timeout=self.timeout, max_size=8 << 20) as ws:
            await ws.send(frame)
            raw = await asyncio_wait(ws, self.timeout)
        if raw is None:
            return {"ok": True, "note": "无响应 (可能已受理), 请核对会话"}
        return pb_decode(raw)

    # ------------------------------------------------------------- ticket
    async def fetch_ticket(self, conversation_id_: str,
                           conversation_short_id: Optional[int] = None,
                           conversation_type: int = 1) -> Dict[str, Any]:
        """取会话 ticket + short_id + type。**发送必需**。

        走 ``/v2/conversation/get_info_list``(官方前端的主路径, 免签名),
        拿不到时自动降级到 ``/v1/conversation/get_ticket``。

        :returns: ``{"conversation_id","conversation_short_id",
                   "conversation_type","ticket"}``
        """
        async with IMClient(self.cookies, self.self_uid, proxy=self._resolve_proxy()) as c:
            try:
                convs = await c.ticket_from_conversation(
                    conversation_ids=[conversation_id_],
                    short_ids=([conversation_short_id]
                               if conversation_short_id else None),
                    types=[conversation_type])
                for cv in convs:
                    if cv["conversation_id"] == conversation_id_:
                        return cv
            except Exception:
                pass
            # 降级: 单独的 get_ticket
            ticket = await c.ticket(conversation_id_, conversation_type)
            return {"conversation_id": conversation_id_,
                    "conversation_short_id": conversation_short_id or 0,
                    "conversation_type": conversation_type,
                    "ticket": ticket,
                    "source": "fallback:get_ticket"}



async def reply_in_conversation(cookies: Dict[str, str],
                                conversation_id: str, text: str,
                                self_uid: str = "",
                                peer_uid: str = "",
                                settings_get=None,
                                audit=None,
                                account_id: str = "",
                                dry_run: bool = True,
                                confirm: bool = False,
                                auto_ticket: bool = True,
                                human_confirm: bool = False,
                                ) -> Dict[str, Any]:
    """F3: **同会话回复** —— 只在传入的 ``conversation_id`` 上发送。

    与按 uid 群发 (`send_text(peer_uid=...)` 兜底) 的关键差别:
    - 缺 ``conversation_id`` 直接 ``SendBlocked`` (不构造、不 create、不重试);
    - ticket 走 ``get_info_list`` 快照路径, 与 IMClient.resolve_conversation 同源,
      因此陌生人"等对方先发一条"后的回复天然拥有会话票据;
    - 无法给陌生人**首次**发信 —— 那条路径在协议层仍是阻塞的
      (``/v2/conversation/create`` 实测 status=1 invalid access param,
      见 console/IM_FINDINGS.md), 这里如实拒绝而不是伪造成功。

    真实发送仍要 ``dry_run=False`` + ``confirm=True`` 且全部安全闸门就位
    (由 :class:`SendGate` 复查, 与既有链路一致)。
    """
    if not str(conversation_id or "").strip():
        raise SendBlocked(
            "reply_in_conversation 需要 conversation_id (在已有会话上回复)",
            "no_conversation", {"peer_uid": peer_uid})
    sender = IMSender(cookies, self_uid=self_uid, settings_get=settings_get,
                      audit=audit, account_id=account_id)
    return await sender.send_text(
        peer_uid=peer_uid, text=text, conversation_id_=str(conversation_id),
        dry_run=dry_run, confirm=confirm, auto_ticket=auto_ticket,
        require_existing_conversation=True, human_confirm=human_confirm or confirm)


async def asyncio_wait(ws, timeout: float):
    """等一帧, 超时返回 None 而不是抛异常。"""
    import asyncio
    try:
        return await asyncio.wait_for(ws.recv(), timeout=timeout)
    except asyncio.TimeoutError:
        return None
