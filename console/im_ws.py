"""Receive-only Douyin IM WebSocket client.

This file holds the receive / classify side of the IM pipeline (this is NOT the
send side).  Everything here reads -- it never frames or sends a business
message.  It uses the same fws handshake recipes as _work/fws_replay.py, which
is confirmed working.

Main surface:
  parse_pb            -- protobuf wire parse (lenient, partial on error)
  pb_to_dict / fold   -- helpers for nested decode
  scan_pb_strings     -- collect readable strings from nested bytes
  decode_payload      -- protobuf parse for f8/f6 payload bytes (depth 4)
  classify_frame      -- kind + parsed dict for one ws message
  bucket_for_frame    -- stats bucket label (kind + svc/cmd + msg_type)
  analyze_raw         -- dict -> classify_frame
  analyze_message     -- sync jsonl/fixture handlers used by the selftest
  next_backoff        -- exponential receive failure retry ladder
  mask_uids           -- desensitize uid-mid runs (>=8 digits) in text
  mask_raw_bytes      -- 1:1 masked raw bytes (safe for structure review)
  write_raw_sample    -- dump one unknown frame to _work/imws_raw_samples/
  handshake_url       -- build the wss://frontier-* handshake URL
  build_headers       -- Cookie/UA/etc.? probe set (no business frames)
  build_row           -- normalized sqlite row for im_ws_store
  build_subscribe_frame-- 77-byte subscribe probe (bytelink I.2 layout)
  decode_push_message -- frontier push -> normalized DM dict (conv/text/sender)
  dm_db_row           -- push decode -> im_messages write row (control push -> None)
  push_to_messages    -- sync write helper for the console im_messages table
  recv_loop           -- async consumer with backoff + on_frame callback
  recv_frames_blocking-- asyncio.run wrapper returning {"connected", "frames", "errors"}
  ImWsClient          -- thread-backed start()/stop()/status() receive client

Evidence / status
-----------------
* Handshake 101 is confirmed (IM_FINDINGS H/J): frontier-im fpid=9,
  frontier-pc fpid=32, subprotocol pbbp2, plain browser headers + cookie.
  device_id MUST be the account uid (sign_material.uid) on frontier-pc --
  measured 101 on 2026-10-19; live again on 2026-10-21 frontier-im.
* **No client subscribe is required.** frontier-im pushes are event-driven:
  2026-10-21 live run -- handshake, then only text ``hi`` heartbeats (30 s
  silent baseline = server ``hi`` replies only, no frames without events);
  one self-addressed DM sent over HTTP -> a ``push:msg_type=7`` frame arrived
  within the next 5 s poll and was written to ``im_messages`` (messages_db=1).
  Same account capture had 14 binary RECV pushes with SENT=0 (IM_FINDINGS J.1).
  The browser never sends a binary subscribe on frontier-im; the FWS SDK
  (chunk_29499) itself never emits ``subscribe`` -- that frame belongs to the
  bytelink (live) service only. ``build_subscribe_frame`` is kept as a
  **probe**, NOT a trigger: two live variants (empty headers / cursor+ext)
  were silently ignored by frontier-im on 2026-10-21 (no ``subscribe_ack``).
  It stays opt-in via ``subscribe=True`` for further probing.
* Push frames (service=5) carry f8.f6.f500 -> f2 conv_id + f5 MessageBody.
  ``decode_push_message`` uses ``im_proto.decode`` (lossless) because the
  generic decoder mangles ``0:1:<uid>:<uid>`` into ``{6: 58}``.
* WS push MessageBody f8 内的 content JSON 是**明文** (HTTP 拉取路径才是 hex);
  message_type=50001 是已读/角标控制信令 (非聊天消息), 入库时跳过。
* service=20313 + cmd=text/json 是 backbone 未读角标推送, body 是 JSON 文本
  (不是 protobuf), classify 归 ``notice`` 桶。
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import random
import re
import sys
import threading
import time
import uuid
from typing import Optional

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

try:
    import websockets  # type: ignore
except Exception:
    websockets = None

# websockets 8.x 没有 ConnectionClosed, 用空 tuple 兜底 (`except ()` 永不命中)
if websockets is not None:
    try:
        from websockets.exceptions import ConnectionClosed as _ConnectionClosed  # noqa: N811
    except Exception:                                       # noqa: BLE001
        _ConnectionClosed = None
else:
    _ConnectionClosed = None
if _ConnectionClosed is None:
    _ConnectionClosed = ()


def _close_brief(exc):
    """把 ConnectionClosed 系异常压成一行 (code/reason, 兼容新旧属性名)。"""
    rcvd = getattr(exc, "rcvd", None)
    code = getattr(exc, "code", None)
    if code is None and rcvd is not None:
        code = getattr(rcvd, "code", None)
    if code is None:
        code = getattr(exc, "close_code", None)
    reason = getattr(exc, "reason", None)
    if reason is None and rcvd is not None:
        reason = getattr(rcvd, "reason", None)
    if isinstance(reason, bytes):
        reason = reason.decode("utf-8", "replace")
    return "code=%s reason=%s" % (code if code is not None else "?",
                                  (reason or ""))[:120]



# ---------------------------------------------------------------------------
# frontier at the same env recipe as _work/fws_replay.py
# ---------------------------------------------------------------------------

HOST_IM = "frontier-im.douyin.com"
AK_IM = "79719e520e422fedbb1007abec6633c4"
FPID_IM = "9"
AID = "6383"
DEVICE_ID_IM = "78385063547"

HOST_PC = "frontier-pc.douyin.com"
AK_PC = "39a2f441f9c707d833ecc5f105205044"
FPID_PC = "32"
DEVICE_ID_PC = "7630150606146504226"

_SCHEMAS = {
    "frontier-im": {
        "host": HOST_IM,
        "ak": AK_IM,
        "fpid": FPID_IM,
        "device_id": DEVICE_ID_IM,
    },
    "frontier-pc": {
        "host": HOST_PC,
        "ak": AK_PC,
        "fpid": FPID_PC,
        "device_id": DEVICE_ID_PC,
    },
}

try:
    from .session_guard import CANONICAL_WEB_UA as _UA
except Exception:
    _UA = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like "
        "Gecko) Chrome/136.0.7103.59 Safari/537.36"
    )


def device_id_for(channel, cookie_dict=None):
    """Stable per-account device id.

    A single captured device id must not be reused for every account: the
    frontier service binds the session to it. Prefer an explicit cookie value,
    then derive a deterministic 19-digit id from the account's stable webid/uid
    so reconnects keep the same identity without sharing it across accounts.
    """
    cookies = cookie_dict if isinstance(cookie_dict, dict) else {}
    for key in ("device_id", "deviceId"):
        value = str(cookies.get(key) or "").strip()
        if value.isdigit() and len(value) >= 8:
            return value
    seed = ""
    for key in ("webid", "webId", "uid", "uifid", "UIFID",
                "sessionid", "sessionid_ss", "ttwid"):
        seed = str(cookies.get(key) or "").strip()
        if seed:
            break
    if not seed:
        seed = "anonymous"
    digest = hashlib.sha256(("%s:%s" % (channel, seed)).encode("utf-8")).hexdigest()
    value = int(digest[:16], 16) % 9_000_000_000_000_000_000
    return str(1_000_000_000_000_000_000 + value)


def handshake_url(channel="frontier-pc", cookie_dict=None, device_id=None):
    """Build the wss://frontier-* handshake URL."""
    if channel not in _SCHEMAS:
        raise KeyError(
            "unknown channel: %r (want 'frontier-im' or 'frontier-pc')" % channel
        )
    fp = _SCHEMAS[channel]
    did = str(device_id or "").strip()
    if not did:
        did = device_id_for(channel, cookie_dict)
    url = "wss://%s/ws/v2?" % fp["host"]
    url += "device_platform=web&version_code=fws_1.0.0"
    url += "&access_key=%s" % fp["ak"]
    url += "&fpid=%s" % fp["fpid"]
    url += "&aid=%s" % AID
    url += "&device_id=%s" % did
    url += "&xsack=0&xaack=0&xsqos=0&qos_sdk_version=2"
    if channel == "frontier-pc":
        url += "&conn_tag=aweme_pc_web"
    return url


def build_headers(cookie_dict=None):
    """Headers for the fws handshake (probe-only / read side)."""
    cookie = ""
    if isinstance(cookie_dict, dict) and cookie_dict:
        cookie = "; ".join("%s=%s" % (k, v) for k, v in cookie_dict.items())
    return {
        "Cookie": cookie,
        "Origin": "https://www.douyin.com",
        "User-Agent": _UA,
        "Accept-Language": "zh-CN,zh;q=0.9",
        "Pragma": "no-cache",
        "Cache-Control": "no-cache",
    }


def load_account(path=None):
    """Load the douyin cookies dict for the first usable account.

    2026-10-19: accounts.json is a SecretBox envelope, so the old plain-JSON
    reader always failed.  Prefer the real AccountStore; keep the plain JSON
    path as a fallback for fixtures/old snapshots.
    """
    if path is None:
        try:
            from .accounts import store as _store
            acct = _store().default()
            if acct is not None and acct.cookies:
                return dict(acct.cookies)
        except Exception:
            pass
        path = os.path.join(_ROOT, "console", "data", "accounts.json")
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    if isinstance(data, dict) and data.get("enc") == 1:
        try:
            from .accounts import ACCOUNTS_CIPHER_CID, get_box
            data = get_box().open_json(data.get("payload", ""),
                                       ACCOUNTS_CIPHER_CID)
        except Exception:
            return {}
    return (data.get("accounts") or [{}])[0].get("cookies") or {}


# ---------------------------------------------------------------------------
# backoff
# ---------------------------------------------------------------------------

BACKOFF_BASE = 1.0
BACKOFF_FACTOR = 2.0
BACKOFF_MAX = 60.0
# ImWsClient 重连退避上限 (要求: 指数退避 + 抖动, cap 300s)
CLIENT_BACKOFF_MAX = 300.0


def next_backoff(attempt):
    """Exponential ladder for recv failures; attempt starts at 0."""
    return min(BACKOFF_BASE * (BACKOFF_FACTOR ** attempt), BACKOFF_MAX)


def retry_delay(attempt, base=1.0, max_delay=CLIENT_BACKOFF_MAX):
    """Reconnect delay: exponential + jitter.

    attempt 从 1 开始计; 延迟 = base * 2**(attempt-1) * U(0.7, 1.3),
    cap 在 ``max_delay`` (默认 300s)。抖动防止多实例同步重连打爆前端。
    """
    n = max(1, int(attempt))
    delay = float(base) * (2.0 ** (n - 1))
    delay *= random.uniform(0.7, 1.3)
    return min(delay, max_delay)


# ---------------------------------------------------------------------------
# protobuf wire parsing
# ---------------------------------------------------------------------------

CONV_RE = re.compile(r"0:1:\d+:\d+")


def _pb_decode(data):
    """protobuf wire parse. Raises ValueError on undecodable bytes."""
    pos = 0
    out = {}

    def take(n):
        nonlocal pos
        if pos + n > len(data):
            raise ValueError("truncated")
        chunk = data[pos:pos + n]
        pos += n
        return chunk

    def varint():
        val = 0
        shift = 0
        while True:
            b = take(1)[0]
            val |= (b & 0x7F) << shift
            if not (b & 0x80):
                return val
            shift += 7
            if shift > 70:
                raise ValueError("varint too long")

    while pos < len(data):
        key = varint()
        field, wire = key >> 3, key & 7
        if wire == 0:
            out.setdefault(field, []).append(varint())
        elif wire == 1:
            out.setdefault(field, []).append(take(8).hex())
        elif wire == 2:
            ln = varint()
            out.setdefault(field, []).append(take(ln))
        elif wire == 5:
            out.setdefault(field, []).append(take(4).hex())
        else:
            raise ValueError("bad wire type %d" % wire)
    if pos != len(data):
        raise ValueError("trailing bytes")
    return out


def parse_pb(data):
    """Lenient helper -- return a dict with whatever decoded cleanly.

    Strict enough for a probe, not so strict that a broken frame kills the
    pipeline when we already want to keep the partial row.
    """
    if not isinstance(data, (bytes, bytearray)):
        return {}
    try:
        return _pb_decode(bytes(data))
    except Exception:
        return {}


def pb_to_dict(d):
    """collapse single element lists -> scalars for easier json."""
    if not isinstance(d, dict):
        return d
    out = {}
    for k, v in d.items():
        if isinstance(v, list) and len(v) == 1:
            out[k] = pb_to_dict(v[0]) if isinstance(v[0], (dict, list)) else v[0]
        elif isinstance(v, list):
            out[k] = [pb_to_dict(x) if isinstance(x, (dict, list)) else x for x in v]
        else:
            out[k] = v
    return out


def _printable(b):
    """True if b decodes to clean text without control bytes."""
    try:
        s = b.decode("utf-8")
    except Exception:
        return False
    if not s:
        return False
    for ch in s:
        code = ord(ch)
        if code < 9:
            return False
    return True


def _fold_field(v, depth=0):
    if depth > 6:
        return v.hex()
    if isinstance(v, bytes):
        if _printable(v):
            return v.decode("utf-8")
        d2 = parse_pb(v)
        if d2 and _parses_completely(v):
            return fold_pb(d2, depth + 1)
        return v.hex()
    return v


def fold_pb(d, depth=0):
    """Turn a parse_pb dict into a json-safe dict."""
    out = {}
    for field, values in sorted(d.items()):
        dec = [_fold_field(v, depth) for v in values]
        if len(dec) == 1:
            out[str(field)] = dec[0]
        else:
            out[str(field)] = dec
    return out


def _parses_completely(data):
    """True if data consumes every byte as pb wire syntax."""
    if not isinstance(data, (bytes, bytearray)):
        return False
    data = bytes(data)
    pos = 0
    try:
        while pos < len(data):
            key = _varint(data, pos)
            pos = key[1]
            field, wire = key[0] >> 3, key[0] & 7
            if field == 0:
                return False
            if wire == 0:
                pos = _varint(data, pos)[1]
            elif wire == 1:
                pos += 8
            elif wire == 2:
                ln = _varint(data, pos)[0]
                pos = _varint(data, pos)[1] + ln
            elif wire == 5:
                pos += 4
            else:
                return False
        return pos == len(data)
    except Exception:
        return False


def _varint(data, pos):
    """(value, new_pos); raises ValueError on bad varint."""
    val = 0
    shift = 0
    while True:
        if pos >= len(data):
            raise ValueError("truncated varint")
        b = data[pos]
        pos += 1
        val |= (b & 0x7F) << shift
        if not (b & 0x80):
            return val, pos
        shift += 7
        if shift > 70:
            raise ValueError("varint too long")


def decode_payload(data, maxdepth=4):
    """pb decode f8/f6 body bytes (depth-capped, no recursion bomb).

    Returns None when data is not decodable as pb within maxdepth.
    """
    if not isinstance(data, (bytes, bytearray)):
        return None
    if not data:
        return {}
    if maxdepth <= 0:
        return None
    if not _parses_completely(data):
        return None
    d = parse_pb(data)
    if not d:
        return None
    out = {}
    for field, values in sorted(d.items()):
        dec = []
        for v in values:
            if isinstance(v, bytes):
                if _printable(v):
                    dec.append(v.decode("utf-8"))
                else:
                    sub = _fold_field(v, 1)
                    dec.append(sub)
            else:
                dec.append(v)
        out[str(field)] = dec if len(dec) > 1 else dec[0]
    return out


def _scan_strings(d, sink, maxresults):
    if len(sink) >= maxresults:
        return
    if not isinstance(d, dict):
        return
    for field, values in sorted(d.items()):
        if isinstance(values, (list, tuple)):
            candidates = values
        elif isinstance(values, (str, bytes)):
            candidates = [values]
        elif isinstance(values, dict):
            _scan_strings(values, sink, maxresults)
            continue
        else:
            continue
        for v in candidates:
            if len(sink) >= maxresults:
                return
            if isinstance(v, str):
                if v.startswith(":") or CONV_RE.fullmatch(v):
                    sink.append(v)
            elif isinstance(v, bytes):
                if _printable(v) and len(v) >= 3:
                    sink.append(v.decode("utf-8"))
                else:
                    sub = parse_pb(v)
                    if sub:
                        _scan_strings(sub, sink, maxresults)
            elif isinstance(v, dict):
                _scan_strings(v, sink, maxresults)


def scan_pb_strings(d, maxresults=32):
    """Collect readable strings from a pb parse dict for conv_id search."""
    sink = []
    _scan_strings(d, sink, maxresults)
    return sink


def _get(d, *keys, default=None):
    for k in keys:
        if isinstance(d, dict) and k in d:
            d = d[k]
        else:
            return default
    return d


def _first(d, field):
    values = d.get(field)
    if isinstance(values, list):
        return values[0] if values else None
    return values


def _pb_to_pieces(v):
    return parse_pb(v)


# ---------------------------------------------------------------------------
# classify
# ---------------------------------------------------------------------------


def classify_frame(message):
    """Classify ONE received payload into (kind, parsed-dict-or-text).

    This is the main classify test driver.  Message can be str ("hi") or
    bytes (a protobuf frame).
    """
    if isinstance(message, str):
        if message == "hi":
            return "hb", {"text": "hi"}
        return "text", {"text": message}

    if not isinstance(message, (bytes, bytearray)):
        return "error", {"text": repr(message)}

    data = bytes(message)
    env = parse_pb(data)
    if not env:
        return "error", {"text": data.hex()}

    cmd = _first(env, 7)
    svc = _first(env, 3)
    body = _first(env, 8)
    # parse_pb 按字段返回 list,cmd/svc 实际是 bytes / int,统一成 str 再比较
    cmd_s = cmd.decode("utf-8", "replace") if isinstance(cmd, bytes) else cmd
    cmd_s = str(cmd_s) if cmd_s is not None else ""
    svc_s = str(svc)
    kind = "other"
    if cmd_s == "subscribe":
        kind = "subscribe"
    elif cmd_s == "subscribe_ack":
        kind = "subscribe_ack"
    elif cmd_s == "hb" or (svc_s == "9999" and not cmd_s):
        kind = "hb"
    elif cmd_s == "pb" and svc_s == "5":
        # service=5 是 IM 推送通道(见 IM_FINDINGS 附录 I)
        kind = "push"
    elif svc_s == "20313":
        # backbone 未读角标推送: cmd="text/json", body 是 JSON 文本
        # (实测 2026-10-17 capture: {"back_up","count","notice_count",
        #  "notices":[{notice_id, title:"你有X条未读消息",...}]})
        kind = "notice"
    elif svc_s == "8888":
        kind = "ack"
    if cmd_s == "ack" or svc_s == "8888":
        kind = "ack"
    if kind == "other" and svc_s == "8888":
        kind = "ack"

    merged = {}
    for field, values in grouped_items(env):
        merged[str(field)] = (
            values[0] if isinstance(values, list) and len(values) == 1 else values
        )
    parsed = {
        "f1": _first(env, 1),
        "f2": _first(env, 2),
        "f3": _first(env, 3),
        "env": merged,
    }
    body_dec = decode_payload(body, maxdepth=4) if isinstance(body, bytes) else None
    if body_dec is not None:
        parsed["body"] = body_dec
    if kind == "notice" and isinstance(body, bytes) and body:
        # text/json 帧 body 是 JSON 文本, 不是 protobuf; pb 解不出就按 json 解
        try:
            parsed["body_json"] = json.loads(body.decode("utf-8"))
        except Exception:                                   # noqa: BLE001
            parsed["body_text"] = body.decode("utf-8", "replace")
    return kind, parsed


def grouped_items(d):
    for field in sorted(d.keys()):
        v = d[field]
        if not isinstance(v, list):
            v = [v]
        yield field, v


def analyze_raw(data, channel=None, direction="RECV"):
    """classify_frame + msg_dm + conv_id -- main broadcast handler."""
    if isinstance(data, (bytes, bytearray)):
        kind, d = classify_frame(data)
        conv_id = None
        is_dm = False
        text = None
        header_both = d.get("env", {}).get("5")
        if isinstance(header_both, list):
            header_list = header_both
        else:
            header_list = [header_both] if header_both else []
        for h in header_list:
            if isinstance(h, bytes):
                sub = parse_pb(h)
                key = _first(sub, 1)
                val = _first(sub, 2)
                if isinstance(key, bytes) and _printable(key):
                    key = key.decode("utf-8")
                if isinstance(val, bytes) and _printable(val):
                    val = val.decode("utf-8")
                if key == ":x_frontier_msg_id":
                    key2 = _first(sub, 2)
                    if key2 and isinstance(key2, bytes):
                        text = key2.decode("utf-8", "replace")
                        if text.startswith("msg_dm"):
                            is_dm = True
        strings = scan_pb_strings(d)
        for s in strings:
            m = CONV_RE.search(s)
            if m:
                conv_id = m.group(0)
                break
        return {
            "kind": kind,
            "d": d,
            "conv_id": conv_id,
            "is_dm": is_dm,
            "channel": channel or "",
            "dir": direction,
        }
    return {"kind": "error", "d": {"text": str(data)}, "conv_id": None, "is_dm": False, "channel": channel or "", "dir": direction}


def _row_from_env(d, kind, reqid, conv_id):
    """build the normalized im_ws_frames row from a parsed envelope dict."""
    body_json = _fold_json(d)
    return {
        "msg_id": _first(d, 1),
        "cmd": kind,
        "reqid": reqid,
        "conv_id": conv_id,
        "body_json": body_json,
        "service": _first(d, 3),
    }


def _fold_json(v):
    if isinstance(v, bytes):
        return v.hex()
    if isinstance(v, dict):
        return {str(k): _fold_json(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_fold_json(x) for x in v]
    if isinstance(v, (str, int, float, bool)) or v is None:
        return v
    return str(v)


def build_row(message, channel, direction="RECV", analyze=None):
    """one existing confirmed im_ws_frames sqlite row dict-> build_row."""
    if analyze is None:
        analyze = analyze_raw(message, channel=channel, direction=direction)
    elif callable(analyze):
        # 兼容旧调用: dbg_classify.py 传的是 analyze_raw 函数而不是结果
        analyze = analyze(message, channel=channel, direction=direction)
    kind = analyze["kind"]
    d = analyze["d"]
    raw = message if isinstance(message, (bytes, bytearray)) else str(message).encode("utf-8")
    body_text = None
    if kind == "text":
        body_text = message if isinstance(message, str) else None
    reqid = None
    row = {
        "ts": time.time(),
        "wall": time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime()),
        "channel": channel,
        "dir": direction,
        "command": "%s:%s" % (kind, _first(d, 7) or "?"),
        "service": _first(d, 3),
        "msg_id": str(_first(d, 1) or _first(d, 11) or ""),
        "body_json": _fold_json(d),
        "payload_b64": base64.b64encode(raw).decode("ascii"),
        "raw_len": len(raw),
    }
    if body_text is not None:
        row["body_json"] = json.dumps(body_text, ensure_ascii=False)
    else:
        # sqlite TEXT column: dict must be serialized here (old code passed a
        # dict straight to sqlite3 and every insert failed with
        # "type 'dict' is not supported")
        row["body_json"] = json.dumps(row["body_json"], ensure_ascii=False,
                                      default=str)
    return row


def build_subscribe_frame(seq=1, cursor="", internal_ext="", body=b""):
    """Build the 77-byte FWS ``subscribe`` probe (bytelink I.2 layout).

    Layout (IM_FINDINGS I.2)::
        f1 seq, f2 logid=seq, f3 service=9999, f4 method=1,
        f5 repeated {f1 key, f2 value}, f6 "pb", f7 "subscribe", f8 body

    ⚠ This is a **probe**, not a confirmed frontier-IM subscription trigger.
    frontier-im pushes are event-driven -- live 2026-10-21: messages arrive
    with only ``hi`` heartbeats (no subscribe). Two variants of this probe
    (bare / cursor+InternalExt) were silently ignored by frontier-im
    (no subscribe_ack). It belongs to the bytelink (live) service layout.
    Keep it opt-in.
    """
    def _vi(n):
        out = bytearray()
        while True:
            b = n & 0x7F
            n >>= 7
            out.append(b | (0x80 if n else 0))
            if not n:
                return bytes(out)

    def _tag(field, wire):
        return _vi((field << 3) | wire)

    def _bytes(field, value):
        value = value or b""
        return _tag(field, 2) + _vi(len(value)) + value

    def _hdr(key, value):
        return _bytes(5, _bytes(1, key.encode("utf-8")) + _bytes(2, value.encode("utf-8")))

    return (_tag(1, 0) + _vi(int(seq)) + _tag(2, 0) + _vi(int(seq))
            + _tag(3, 0) + _vi(9999) + _tag(4, 0) + _vi(1)
            + _hdr("X-ByteLink-Cursor", cursor)
            + _hdr("X-ByteLink-InternalExt", internal_ext)
            + _bytes(6, b"pb") + _bytes(7, b"subscribe") + _bytes(8, body))


def decode_headers(message):
    """Return envelope.f5 headers as a dict (frontier frame header list)."""
    if not isinstance(message, (bytes, bytearray)):
        return {}
    env = parse_pb(bytes(message))
    raw = env.get(5)
    if raw is None:
        return {}
    items = raw if isinstance(raw, list) else [raw]
    out = {}
    for item in items:
        if not isinstance(item, (bytes, bytearray)):
            continue
        sub = parse_pb(bytes(item))
        key = _text(_first(sub, 1))
        val = _first(sub, 2)
        if key:
            out[key] = _text(val) if isinstance(val, bytes) else val
    return out


def build_ack_frame(seq, logid, logid_new, service, method):
    """Build the frontier auto-ack frame (chunk_29499.js ``_sendAck``).

    ``_sendAck`` is called when an inbound frame has header ``need_ack=1``;
    it echoes SeqID/LogID/service/method and adds headers
    ``is_ack=1, ack_id=<LogIDNew>, ack_code=0`` plus field 9 LogIDNew.
    """
    def _vi(n):
        out = bytearray()
        while True:
            b = n & 0x7F
            n >>= 7
            out.append(b | (0x80 if n else 0))
            if not n:
                return bytes(out)

    def _tag(field, wire):
        return _vi((field << 3) | wire)

    def _bytes(field, value):
        value = value or b""
        return _tag(field, 2) + _vi(len(value)) + value

    def _hdr(key, value):
        return _bytes(5, _bytes(1, key.encode()) + _bytes(2, str(value).encode()))

    frame = (_tag(1, 0) + _vi(int(seq)) + _tag(2, 0) + _vi(int(logid))
             + _tag(3, 0) + _vi(int(service)) + _tag(4, 0) + _vi(int(method))
             + _hdr("is_ack", "1") + _hdr("ack_id", str(logid_new or ""))
             + _hdr("ack_code", "0"))
    if logid_new:
        frame += _tag(9, 0) + _vi(int(logid_new))
    return frame


# ---------------------------------------------------------------------------
# frontier push -> normalized DM
# ---------------------------------------------------------------------------


def _text(value):
    if isinstance(value, bytes):
        try:
            return value.decode("utf-8")
        except UnicodeDecodeError:
            return None
    if isinstance(value, str):
        return value
    return None


def _group(fields):
    out = {}
    for fn, _wt, val in fields:
        out.setdefault(fn, []).append(val)
    return out


def _first_val(d, field):
    vals = d.get(field)
    return vals[0] if isinstance(vals, list) and vals else None


def _map_entries(values):
    """Decode repeated MapEntry bytes -> {key: value}."""
    from .im_proto import decode as _lossless
    out = {}
    for raw in values or []:
        if not isinstance(raw, (bytes, bytearray)):
            continue
        try:
            entry = _group(_lossless(bytes(raw)))
        except Exception:
            continue
        key = _text(_first_val(entry, 1))
        val = _first_val(entry, 2)
        if key:
            out[key] = _text(val) if isinstance(val, bytes) else val
    return out


def decode_push_message(message):
    """Decode one frontier IM push frame into a normalized DM dict.

    Confirmed live/captured path (IM_FINDINGS J.2 + _work/im_frames_run*.jsonl)::

        envelope.f8 -> body.f6 -> inner f500 -> {f2: conv_id, f5: MessageBody}
        MessageBody: 1 conv_id, 2 conversation_type, 3 server_message_id,
                     4 index, 5 short_id, 6 message_type, 7 sender_uid,
                     8 content(JSON 明文), 9 ext map, 10 create_time,
                     11 version, 12 status, 14 sec_sender(str sec_uid)

    ⚠ WS 推送里 MessageBody.f8 content JSON 是**明文** (HTTP 拉取路径才是
    hex, ``_decode_content`` 两者都能吃)。``message_type=50001`` 是
    已读回执/角标控制信令: content JSON 里 command_type=1/14, TrustLine 是
    同一会话状态, 不是聊天消息 (-- see dm_db_row / IM_RECEIVE doc)。

    Returns ``None`` for non-push frames / undecodable payloads.  Uses
    ``im_proto.decode`` (lossless) because generic pb decoding destroys the
    ASCII ``0:1:<uid>:<uid>`` conversation id.
    """
    from .im_proto import decode as _lossless
    from .im import _decode_content

    if not isinstance(message, (bytes, bytearray)):
        return None
    try:
        env = parse_pb(bytes(message))
        body_raw = _first(env, 8)
        if not isinstance(body_raw, bytes):
            return None
        body_env = parse_pb(body_raw)
        f6 = _first(body_env, 6)
        if not isinstance(f6, bytes):
            return None
        outer = _group(_lossless(f6))
        payload = _first_val(outer, 500)
        if not isinstance(payload, bytes):
            payload = f6
        inner = _group(_lossless(payload))
        conv_id = _text(_first_val(inner, 2))
        msg_body = _first_val(inner, 5)
        if isinstance(msg_body, bytes):
            body = _group(_lossless(msg_body))
        else:
            body = inner
        if not conv_id:
            conv_id = _text(_first_val(body, 1))

        content_raw = _text(_first_val(body, 8))
        content_obj = _decode_content(content_raw) if content_raw else {}
        content = None
        for key in ("content", "text", "text_content"):
            val = content_obj.get(key) if isinstance(content_obj, dict) else None
            if isinstance(val, str) and val:
                content = val
                break
        ext = _map_entries(body.get(9) or [])
        command_type = content_obj.get("command_type") if isinstance(
            content_obj, dict) else None
        sender = _first_val(body, 7)
        short_id = _first_val(body, 5)
        server_id = _first_val(body, 3)
        create_time = _first_val(body, 10)
        mtype = _first_val(body, 6)
        return {
            "conversation_id": conv_id or None,
            "conversation_type": _first_val(body, 2),
            "conversation_short_id": short_id,
            "index": _first_val(body, 4),
            "server_message_id": server_id,
            "message_type": mtype,
            "sender_uid": str(sender) if sender is not None else None,
            "sec_sender": _text(_first_val(body, 14)),
            "content": content,
            "content_raw": content_raw,
            "content_obj": content_obj,
            "command_type": command_type,
            "create_time": create_time,
            "version": _first_val(body, 11),
            "status": _first_val(body, 12),
            "ext": ext,
            "is_dm": bool(conv_id and conv_id.startswith("0:1:")),
            "is_control": bool(mtype in IM_WS_CONTROL_MESSAGE_TYPES),
            "raw_len": len(message),
        }
    except Exception:
        return None


# ---------------------------------------------------------------------------
# bucket labels / uid masking / raw samples / im_messages 同步入库
# ---------------------------------------------------------------------------

# message_type=50001 (已读回执/角标同步控制信令, im.py 2026-10-21 实测目录同源):
# content JSON 里 command_type=1/14, server_message_id 指向**别的**消息, 不能
# 覆盖 im_messages 里的真实 content —— 落库前必须跳过。新控制类型未知时仍会
# 被框出 (kind_counts / samples), 诚实面对。
IM_WS_CONTROL_MESSAGE_TYPES = {50001}

# 未知 kind 落盘样本最高份数 (每 bucket label, 2026-10-20 任务要求 3)
RAW_SAMPLE_DIR = os.path.join(_ROOT, "_work", "imws_raw_samples")
RAW_SAMPLE_MAX = 3

_UID_RUN_RE = re.compile(r"\d{8,}")


def mask_uids(text):
    """脱敏一段文本里的 uid/长数字: 保留前 3 后 2, 中段换 x (等长)。"""
    if not isinstance(text, str) or not text:
        return text

    def _sub(m):
        g = m.group(0)
        return g[:3] + "x" * (len(g) - 5) + g[-2:]

    return _UID_RUN_RE.sub(_sub, text)


def mask_raw_bytes(data):
    """raw 字节版的 uid 脱敏: 只在等长范围内替换 ASCII 数字段, 不破坏 pb 边界。

    仅当连续 8 个以上 ASCII 数字 (0x30-0x39) 时, 把中段字节换成 'x'(0x78)。
    变长字段内部逐字节替换不会改动 protobuf 长度边界 (长度前缀不动)。
    """
    if not isinstance(data, (bytes, bytearray)):
        return b""
    out = bytearray(data)
    n = len(out)
    i = 0
    while i < n:
        if 0x30 <= out[i] <= 0x39:
            j = i
            while j < n and 0x30 <= out[j] <= 0x39:
                j += 1
            if j - i >= 8:
                for k in range(i + 3, j - 2):
                    out[k] = 0x78                      # 'x'
            i = j
        else:
            i += 1
    return bytes(out)


def _sample_dir():
    return os.environ.get("IM_WS_RAW_SAMPLE_DIR") or RAW_SAMPLE_DIR


def write_raw_sample(bucket_label, raw, channel="", extra=None):
    """把一个未识别帧样本写进 _work/imws_raw_samples/ (每 bucket 最多 3 份)。

    bucket_label 形如 ``other:svc=20313:cmd=text/json`` / ``error``。
    文件内容是 jsonl, 每行: {ts, wall, len, channel, hex(uid 已脱敏),
    strings(脱敏), extra}。返回 {written: bool, samples: n}。
    """
    if not isinstance(raw, (bytes, bytearray)) or not raw:
        return {"written": False, "samples": 0, "reason": "empty"}
    if str(os.environ.get("IM_WS_RAW_SAMPLES") or "1").strip() == "0":
        return {"written": False, "samples": 0, "reason": "disabled"}
    label = re.sub(r"[^0-9A-Za-z_.-]+", "_", str(bucket_label or "unknown"))
    if len(label) > 80:
        label = label[:80]
    directory = _sample_dir()
    try:
        os.makedirs(directory, exist_ok=True)
        path = os.path.join(directory, label + ".jsonl")
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8") as f:
                existing = sum(1 for _ in f if _.strip())
        else:
            existing = 0
        if existing >= RAW_SAMPLE_MAX:
            return {"written": False, "samples": existing, "reason": "cap"}
        raw_masked = mask_raw_bytes(bytes(raw))
        strings = []
        info = analyze_raw(raw, channel=channel)
        for s in scan_pb_strings(info.get("d") or {}, maxresults=24):
            strings.append(mask_uids(s) if isinstance(s, str) else s)
        record = {
            "ts": round(time.time(), 3),
            "wall": time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime()),
            "bucket": str(bucket_label),
            "channel": channel or "",
            "len": len(raw),
            "hex": raw_masked.hex(),
            "strings": strings,
            "extra": extra or {},
        }
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")
        return {"written": True, "samples": existing + 1, "path": path}
    except Exception as exc:                                # noqa: BLE001
        return {"written": False, "samples": 0,
                "reason": "%s: %s" % (type(exc).__name__, exc)}


def read_raw_samples(bucket_label):
    """读一个 bucket 的既有样本 (探针自检用)。"""
    label = re.sub(r"[^0-9A-Za-z_.-]+", "_", str(bucket_label or "unknown"))
    directory = _sample_dir()
    path = os.path.join(directory, label + ".jsonl")
    if not os.path.exists(path):
        return []
    out = []
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                try:
                    out.append(json.loads(line))
                except Exception:                       # noqa: BLE001
                    pass
    return out


def bucket_for_frame(message, kind=None, env_hint=None):
    """帧 → (bucket_label, msg_type 或 None)。

    bucket label 用作 stats.kind_counts 的 key 与 raw samples 文件名:
        push (svc=5)        -> "push"      (msg_type 单独计 push_msg_types)
        notice (svc=20313)  -> "notice"
        ack/hb/subscribe*   -> 同名字面
        other               -> "other:svc=X:cmd=Y"
        error               -> "error"
    """
    if isinstance(message, str):
        return ("hb" if message.strip() == "hi" else "text"), None
    if not isinstance(message, (bytes, bytearray)):
        return "error", None
    data = bytes(message)
    env = parse_pb(data)
    if not env:
        return "error", None
    svc = _first(env, 3)
    svc_s = str(svc)
    cmd = _first(env, 7)
    cmd_s = cmd.decode("utf-8", "replace") if isinstance(cmd, bytes) else ""
    msg_type = None
    if kind is None:
        kind, _d = classify_frame(data)
    if kind == "push":
        try:
            body = _first(env, 8)
            body_env = parse_pb(body) if isinstance(body, bytes) else {}
            f6 = _first(body_env, 6)
            if isinstance(f6, bytes):
                inner = parse_pb(f6)
                payload = _first(inner, 500)
                if isinstance(payload, bytes):
                    inner = parse_pb(payload)
                mb = _first(inner, 5)
                if isinstance(mb, bytes):
                    mb_env = parse_pb(mb)
                    msg_type = _first(mb_env, 6)
        except Exception:                                   # noqa: BLE001
            msg_type = None
        return "push", (int(msg_type) if isinstance(msg_type, int) else None)
    if kind in ("hb", "text", "subscribe", "subscribe_ack", "notice", "ack"):
        return kind, None
    return ("other:svc=%s:cmd=%s" % (
        svc_s, cmd_s or "-")), None


def dm_db_row(decoded):
    """decode_push_message 结果 -> im_messages 写入行 (dict) 或 None。

    规则 (全部来自实测帧结构, 不编造):
      * message_type=50001 控制信令 -> None (不覆盖真实消息 content)
      * server_message_id 缺失     -> None (寫不进主键)
      * sec_sender: WS push 的 MessageBody.f14 直接是 sec_uid 字符串,
        按实测原样存 {"sec_uid": <str>}
      * content: 取 content(text) 或未抽出时存原 content_raw JSON 串;
        截断到 20000 字符防御超大富媒体帧
    """
    if not isinstance(decoded, dict) or decoded.get("is_control"):
        return None
    smid = decoded.get("server_message_id")
    if not smid:
        return None
    content = decoded.get("content")
    if not isinstance(content, str):
        content = decoded.get("content_raw")
    if isinstance(content, str) and len(content) > 20000:
        content = content[:20000]
    sec = decoded.get("sec_sender")
    if isinstance(sec, str) and sec:
        sec = {"sec_uid": sec}
    elif not isinstance(sec, dict):
        sec = {}
    return {
        "server_message_id": str(smid),
        "conversation_id": decoded.get("conversation_id"),
        "conversation_short_id": decoded.get("conversation_short_id"),
        "message_type": decoded.get("message_type"),
        "sender_uid": decoded.get("sender_uid"),
        "sec_sender": sec,
        "content": content,
        "ext": decoded.get("ext") or {},
        "create_time": decoded.get("create_time"),
        "version": decoded.get("version"),
        "status": decoded.get("status"),
        "content_obj": (decoded.get("content_obj")
                        if isinstance(decoded.get("content_obj"), dict)
                        else None),
    }


def push_to_messages(account_id, rows, source="ws"):
    """同步把 push 解出的消息行写进 console store 的 im_messages 表。

    与 ``Store.write_im_messages`` 同一条 UPSERT 语义 (列 2026-10-21 含
    content_obj), 但走 **Store._lock + _conn 同步通道** —— 与
    ``library_upsert_sync`` 同模式: WS 收信线程不是事件循环线程, 不能用
    ``submit()/submit_many()`` (asyncio.Queue 绑定在 uvicorn 主 loop 上)。

    返回写入条数; 任何异常都不往外抛 (收信循环不因入库挂掉)。
    环境变量 ``IM_WS_MESSAGES_DB=0`` 可整体关闭。
    """
    rows = [r for r in (rows or []) if isinstance(r, dict)]
    if not rows or str(os.environ.get("IM_WS_MESSAGES_DB") or "1").strip() == "0":
        return 0
    if not str(account_id or "").strip():
        return 0
    try:
        from .store import get_store
        st = get_store()
    except Exception as exc:                                # noqa: BLE001
        raise RuntimeError("store 不可用: %s: %s" % (type(exc).__name__, exc))
    now = time.time()
    payload = [
        (str(account_id), str(r.get("server_message_id") or ""),
         r.get("conversation_id"), r.get("conversation_short_id"),
         r.get("message_type"), r.get("sender_uid"),
         json.dumps(r.get("sec_sender") or {}, ensure_ascii=False,
                    default=str),
         r.get("content"),
         json.dumps(r.get("ext") or {}, ensure_ascii=False, default=str),
         r.get("create_time"), r.get("version"), r.get("status"), now,
         json.dumps(r.get("content_obj"), ensure_ascii=False, default=str)
         if isinstance(r.get("content_obj"), dict) else None)
        for r in rows if r.get("server_message_id")]
    if not payload:
        return 0
    sql = ("INSERT INTO im_messages(account_id,server_message_id,"
           "conversation_id,conversation_short_id,message_type,sender_uid,"
           "sec_sender,content,ext,create_time,msg_version,status,synced_at,"
           "content_obj)"
           " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)"
           " ON CONFLICT(account_id,server_message_id) DO UPDATE SET"
           " conversation_id=COALESCE(excluded.conversation_id,"
           "                          im_messages.conversation_id),"
           " conversation_short_id=COALESCE(excluded.conversation_short_id,"
           "                                im_messages.conversation_short_id),"
           " message_type=COALESCE(excluded.message_type,"
           "                       im_messages.message_type),"
           " sender_uid=COALESCE(excluded.sender_uid,"
           "                     im_messages.sender_uid),"
           " content=COALESCE(excluded.content, im_messages.content),"
           " create_time=COALESCE(excluded.create_time,"
           "                      im_messages.create_time),"
           " msg_version=COALESCE(excluded.msg_version,"
           "                      im_messages.msg_version),"
           " status=COALESCE(excluded.status, im_messages.status),"
           " content_obj=COALESCE(excluded.content_obj,"
           "                      im_messages.content_obj),"
           " synced_at=excluded.synced_at")
    # SEC-19: 拆解大批量 executemany 为小批次 (50条/批)，避免长时间独占数据库锁导致主协程阻塞
    chunk_size = 50
    for i in range(0, len(payload), chunk_size):
        chunk = payload[i:i + chunk_size]
        with st._lock:                                          # noqa: SLF001
            cur = st._conn.cursor()
            try:
                cur.executemany(sql, chunk)
                st._conn.commit()
            finally:
                try:
                    cur.close()
                except Exception:                               # noqa: BLE001
                    pass
    return len(payload)


# ---------------------------------------------------------------------------
# thread-backed receive client (start / stop / status)
# ---------------------------------------------------------------------------


def _default_backoff_max():
    return float(os.environ.get("IM_WS_BACKOFF_MAX") or CLIENT_BACKOFF_MAX)


class ImWsClient:
    """Background receive-only IM WebSocket client.

    ``start()`` returns immediately; a daemon thread owns an asyncio loop.
    ``status()`` is safe to call from FastAPI worker threads.  ``stop()``
    cancels the receive task and closes the socket.

    Reconnect: exponential backoff + jitter (see :func:`retry_delay`),
    capped at ``backoff_max`` (默认 300s, 可用 IM_WS_BACKOFF_MAX 降)。
    这条线没有任何独立心跳定时器对象: 心跳在 recv 轮询循环内联触发,
    stop() 取消 async 任务即可, 不存在 timer 泄漏 (hidden threading.Timer
    会在 stop() 后继续跑, 本实现避免了这一点)。
    """

    def __init__(self, channel="frontier-im", account_id=None,
                 first_frame_hex=None, subscribe=False,
                 heartbeat_interval=25.0, max_retries=8,
                 backoff_base=1.0, backoff_max=None, store_path=None,
                 heartbeat=True, persist_messages=True):
        self.channel = channel
        self.account_id = account_id
        self.first_frame_hex = first_frame_hex or None
        self.subscribe = bool(subscribe)
        self.heartbeat = bool(heartbeat)
        self.heartbeat_interval = max(5.0, float(heartbeat_interval or 25.0))
        self.max_retries = max(0, int(max_retries))
        self.backoff_base = max(0.2, float(backoff_base or 1.0))
        if backoff_max is None:
            backoff_max = _default_backoff_max()
        self.backoff_max = max(self.backoff_base, float(backoff_max))
        self.store_path = store_path
        self.persist_messages = persist_messages
        self._lock = threading.RLock()
        self._thread = None
        self._loop = None
        self._task = None
        self._stop = threading.Event()
        self._stats = {
            "running": False,
            "channel": channel,
            "account_id": account_id,
            "url": None,
            "connected": 0,
            "reconnects": 0,
            "attempt": 0,
            "frames": 0,
            "parsed": 0,
            "stored": 0,
            "messages": 0,
            "messages_db": 0,
            "messages_db_at": None,
            "messages_skipped": 0,
            "messages_db_errors": 0,
            "push_msg_types": {},
            "kind_counts": {},
            "samples_written": 0,
            "heartbeats": 0,
            "acks": 0,
            "first_frame_sent": False,
            "last_error": None,
            "last_frame_at": None,
            "last_connect_at": None,
            "last_message": None,
            "last_close": None,
            "started_at": None,
            "stopped_at": None,
            "next_retry_in": None,
            "db_total": None,
        }

    def _resolve_proxy(self) -> Optional[str]:
        if self.account_id:
            try:
                from .accounts import store
                acct = store().get(self.account_id)
                return acct.get_websockets_proxy()
            except Exception:
                pass
        return None

    # ---------------------------------------------------------------- public
    def start(self, **overrides):
        requested = overrides.get("account_id")
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                if (requested is not None
                        and str(requested) != str(self.account_id or "")):
                    raise RuntimeError(
                        "WS client already running for account %r; use"
                        " get_ws_client(%r).start() for another account"
                        % (self.account_id, requested))
                return self.status()
            for key in ("channel", "account_id", "first_frame_hex",
                        "subscribe", "heartbeat_interval", "max_retries",
                        "backoff_base", "backoff_max", "store_path",
                        "heartbeat", "persist_messages"):
                if key in overrides and overrides[key] is not None:
                    setattr(self, key, overrides[key])
            self._stats.update({
                "running": True, "channel": self.channel,
                "account_id": self.account_id, "last_error": None,
                "started_at": time.time(), "stopped_at": None,
                "attempt": 0, "next_retry_in": None,
                "first_frame_sent": False,
                "connected": 0, "reconnects": 0, "frames": 0,
                "parsed": 0, "stored": 0, "messages": 0,
                "messages_db": 0, "messages_db_at": None,
                "messages_skipped": 0, "messages_db_errors": 0,
                "push_msg_types": {}, "kind_counts": {},
                "samples_written": 0,
                "heartbeats": 0, "acks": 0,
                "last_frame_at": None, "last_connect_at": None,
                "last_message": None, "last_kind": None,
                "last_close": None,
            })
            self._stop.clear()
            self._thread = threading.Thread(
                target=self._thread_main, name="im-ws-recv", daemon=True)
            self._thread.start()
        return self.status()

    def stop(self, timeout=8.0):
        with self._lock:
            self._stop.set()
            loop = self._loop
            task = self._task
            thread = self._thread
        if loop is not None and task is not None:
            try:
                loop.call_soon_threadsafe(task.cancel)
            except Exception:
                pass
        if thread is not None:
            thread.join(timeout)
        try:
            from . import im_ws_store as _st
            _st.flush(self.store_path, timeout=3)
            _st.close(self.store_path)
        except Exception:
            pass
        with self._lock:
            self._stats["running"] = False
            self._stats["stopped_at"] = time.time()
            self._stats["thread_alive"] = bool(
                thread is not None and thread.is_alive())
        # Do not touch the store again here: status(with_db=False) avoids
        # reopening the DB right after close() (Windows keeps the file locked).
        return self.status(with_db=False)

    def status(self, with_db=True):
        with self._lock:
            out = dict(self._stats)
            # 嵌套 dict 防御性拷贝: status() 从 FastAPI 线程读, 写侧是收信线程
            out["kind_counts"] = dict(self._stats.get("kind_counts") or {})
            out["push_msg_types"] = dict(self._stats.get("push_msg_types") or {})
            out["last_message"] = dict(self._stats.get("last_message") or {}) \
                if self._stats.get("last_message") else None
            out["persist_messages"] = self.persist_messages
            thread = self._thread
            out["thread_alive"] = bool(thread is not None and thread.is_alive())
            out["running"] = bool(out["running"] and out["thread_alive"])
            out["subscribe"] = self.subscribe
            out["heartbeat_interval"] = self.heartbeat_interval
            out["max_retries"] = self.max_retries
            out["first_frame_hex"] = self.first_frame_hex
            out["has_first_frame"] = bool(self.first_frame_hex)
            out["account_id"] = str(
                self.account_id or out.get("account_id") or "")
            account_key = out["account_id"]
        if with_db:
            try:
                from . import im_ws_store as _st
                out["db_total"] = _st.count(self.store_path, account_key)
            except Exception:
                out["db_total"] = None
        else:
            out["db_total"] = None
        return out

    def _account_key(self):
        """account_id used for frame rows; falls back to the resolved default."""
        with self._lock:
            return str(self.account_id or self._stats.get("account_id") or "")

    # ---------------------------------------------------------------- thread
    def _thread_main(self):
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        with self._lock:
            self._loop = loop
        try:
            task = loop.create_task(self._run())
            with self._lock:
                self._task = task
            try:
                loop.run_until_complete(task)
            except asyncio.CancelledError:
                pass
        finally:
            with self._lock:
                self._loop = None
                self._task = None
                self._stats["running"] = False
                if not self._stats.get("stopped_at"):
                    self._stats["stopped_at"] = time.time()
            try:
                loop.run_until_complete(loop.shutdown_asyncgens())
            except Exception:
                pass
            loop.close()

    async def _run(self):
        if websockets is None:
            self._set_error("websockets 库不可用")
            return
        attempt = 0
        while not self._stop.is_set():
            frames_before = self._stats["frames"]
            connected_at = time.time()
            try:
                await self._connect_and_receive()
                clean = True
            except asyncio.CancelledError:
                break
            except Exception as exc:                       # noqa: BLE001
                clean = False
                self._set_error("%s: %s" % (type(exc).__name__, exc))
            if self._stop.is_set():
                break
            lived = time.time() - connected_at
            if clean and (self._stats["frames"] > frames_before or lived > 10):
                attempt = 0
            attempt += 1
            if attempt > self.max_retries:
                self._set_error("重连次数用尽 (%d 次): %s"
                                % (self.max_retries,
                                   self._stats.get("last_error") or "连接结束"))
                break
            # 指数退避 + 抖动 (cap self.backoff_max, 默认 300s)
            delay = retry_delay(attempt, base=self.backoff_base,
                                max_delay=self.backoff_max)
            with self._lock:
                self._stats["attempt"] = attempt
                self._stats["reconnects"] += 1
                self._stats["next_retry_in"] = delay
            await self._sleep(delay)

    async def _sleep(self, seconds):
        end = time.time() + seconds
        while not self._stop.is_set() and time.time() < end:
            await asyncio.sleep(min(0.5, end - time.time()))

    async def _connect_and_receive(self):
        cookies = self._cookies()
        # 101 实测用的 device_id 是账号 uid (fws_replay.py 注释), 不是 webid 哈希;
        # sign_material.uid 有就用它, 否则退回旧的派生逻辑并如实记录。
        did = self._account_uid()
        if did:
            with self._lock:
                self._stats["device_id_source"] = "sign_material.uid"
        else:
            with self._lock:
                self._stats["device_id_source"] = "derived"
        try:
            url = handshake_url(self.channel, cookies, device_id=did)
        except TypeError:
            # 兼容旧自测 monkeypatch (两参签名 handshake_url(channel, cookies),
            # 见 _work/test_im_ws_reconnect.py); 真实函数不会抛 TypeError
            # (未知通道抛 KeyError), 所以回退只影响打桩场景
            url = handshake_url(self.channel, cookies)
        headers = build_headers(cookies)
        with self._lock:
            self._stats["url"] = url
        proxy = self._resolve_proxy()
        conn = await _connect_ws(url, headers, proxy=proxy)
        with self._lock:
            self._stats["connected"] += 1
            self._stats["last_connect_at"] = time.time()
            self._stats["next_retry_in"] = None
        try:
            if self.heartbeat:
                await conn.send("hi")
                self._stats["heartbeats"] += 1
            if self.first_frame_hex:
                raw = bytes.fromhex(self.first_frame_hex)
                await conn.send(raw)
                self._stats["first_frame_sent"] = True
                self._store_sent(raw)
            elif self.subscribe:
                raw = build_subscribe_frame(seq=1)
                await conn.send(raw)
                self._stats["first_frame_sent"] = True
                self._store_sent(raw)
            await self._recv_until_closed(conn)
        finally:
            try:
                await conn.close()
            except Exception:
                pass

    async def _recv_until_closed(self, conn):
        last_hb = time.time()
        while not self._stop.is_set():
            now = time.time()
            if self.heartbeat and now - last_hb >= self.heartbeat_interval:
                try:
                    await conn.send("hi")
                    self._stats["heartbeats"] += 1
                except Exception:
                    return
                last_hb = now
            try:
                msg = await asyncio.wait_for(conn.recv(), timeout=1.0)
            except asyncio.TimeoutError:
                continue
            except asyncio.CancelledError:
                raise
            except _ConnectionClosed as exc:
                # 服务端"brutally closed"(code=1006/1000/1001...)也要显式消化:
                # 返回而不是让 ConnectionClosed 冒泡成总 last_error, 这样
                # _run 的判断 (frames 增长/lived>10 才清零 backoff) 依旧生效。
                self._note_close("closed: %s" % _close_brief(exc))
                return
            ack = self._handle_frame(msg)
            if ack:
                try:
                    await conn.send(ack)
                    with self._lock:
                        self._stats["acks"] += 1
                except _ConnectionClosed as exc:
                    self._note_close("closed on ack send: %s" % _close_brief(exc))
                    return
                except OSError:
                    # 连接已被对端硬断 (RST/1006), 这个 socket 发什么都失败
                    self._note_close("closed: socket reset on ack send")
                    return
        self._note_close("stopped")

    def _note_close(self, note):
        with self._lock:
            self._stats["last_close"] = note

    def _handle_frame(self, msg):
        with self._lock:
            self._stats["frames"] += 1
            self._stats["last_frame_at"] = time.time()
        if isinstance(msg, str):
            if msg == "hi":
                with self._lock:
                    self._stats["last_kind"] = "hb"
                    self._bump_bucket("hb")
                return None
            raw = msg.encode("utf-8")
            kind = "text"
            bucket = "text"
        else:
            raw = bytes(msg)
            info = analyze_raw(raw, channel=self.channel)
            kind = info["kind"]
            bucket, msg_type = bucket_for_frame(raw, kind=kind)
            if kind == "push" and msg_type is not None:
                # 按 msg_type 分桶: "push:msg_type=5" / "push:msg_type=50001"
                bucket = "push:msg_type=%d" % int(msg_type)
            if kind != "error":
                with self._lock:
                    self._stats["parsed"] += 1
            if kind == "push":
                self._on_push(raw, decode_push_message(raw))
            elif kind in ("other", "error"):
                # 未识别类型: 分桶 + 落 raw 样本 (每 bucket 最多 3 份, uid 脱敏)
                self._write_sample(bucket, raw)
        with self._lock:
            self._stats["last_kind"] = kind
            self._bump_bucket(bucket)
        ack = None
        try:
            headers = decode_headers(raw)
            if str(headers.get("need_ack")) == "1":
                env = parse_pb(raw)
                ack = build_ack_frame(
                    _first(env, 1) or 0, _first(env, 2) or 0,
                    _first(env, 9) or 0, _first(env, 3) or 0,
                    _first(env, 4) or 0)
        except Exception:
            ack = None
        try:
            row = build_row(raw, self.channel, direction="RECV")
            row["account_id"] = self._account_key()
            from . import im_ws_store as _st
            n = _st.submit(self.store_path, [row])
            with self._lock:
                self._stats["stored"] += int(n)
        except Exception as exc:                           # noqa: BLE001
            self._set_error("落库失败: %s: %s" % (type(exc).__name__, exc))
        return ack

    # -------------------------------------------------- bucket / samples / db
    def _bump_bucket(self, label):
        with self._lock:
            counts = self._stats["kind_counts"]
            counts[str(label)] = counts.get(str(label), 0) + 1

    def _write_sample(self, bucket, raw):
        try:
            out = write_raw_sample(bucket, raw, channel=self.channel)
            if isinstance(out, dict) and out.get("written"):
                with self._lock:
                    self._stats["samples_written"] += 1
        except Exception:                                  # noqa: BLE001
            pass

    def _on_push(self, raw, decoded):
        """push 帧解码统计 + im_messages 入库 (控制信令/无账号跳过并如实计数)."""
        if decoded is None:
            return
        with self._lock:
            self._stats["messages"] += 1
            mtype = decoded.get("message_type")
            mtypes = self._stats["push_msg_types"]
            mtypes[str(mtype if mtype is not None else "?")] = \
                mtypes.get(str(mtype if mtype is not None else "?"), 0) + 1
            text = decoded.get("content")
            self._stats["last_message"] = {
                "conversation_id": decoded.get("conversation_id"),
                "sender_uid": decoded.get("sender_uid"),
                "server_message_id": decoded.get("server_message_id"),
                "message_type": mtype,
                "is_control": decoded.get("is_control"),
                "command_type": decoded.get("command_type"),
                "content": (text[:200] if isinstance(text, str) else None),
                "create_time": decoded.get("create_time"),
            }
        row = dm_db_row(decoded)
        if row is None:
            # 50001 控制信令 / 缺 server_message_id: 不写库, 计数如实
            with self._lock:
                self._stats["messages_skipped"] += 1
            return
        account = self._account_key()
        if not account or not self.persist_messages:
            with self._lock:
                self._stats["messages_skipped"] += 1
            return
        try:
            n = push_to_messages(account, [row])
            with self._lock:
                self._stats["messages_db"] += int(n or 0)
                if n:
                    self._stats["messages_db_at"] = time.time()
        except Exception as exc:                           # noqa: BLE001
            with self._lock:
                self._stats["messages_db_errors"] += 1
                self._stats["last_error"] = (
                    "im_messages 入库失败: %s: %s" % (type(exc).__name__, exc))

    def _store_sent(self, raw):
        try:
            row = build_row(raw, self.channel, direction="SENT")
            row["account_id"] = self._account_key()
            from . import im_ws_store as _st
            _st.submit(self.store_path, [row])
        except Exception:
            pass

    def _cookies(self):
        from .accounts import store as _store
        st = _store()
        acct = st.get(self.account_id) if self.account_id else st.default()
        if acct is None:
            raise RuntimeError("没有可用账号")
        with self._lock:
            self._stats["account_id"] = acct.account_id
        return dict(acct.cookies)

    def _account_uid(self):
        """账号 uid (101 实测 = device_id); 数字且 >=8 位才可信, 否则 None。"""
        try:
            from .accounts import store as _store
            st = _store()
            acct = st.get(self.account_id) if self.account_id else st.default()
            sm = (getattr(acct, "sign_material", None) or {}) if acct else {}
            uid = str(sm.get("uid") or "").strip()
            if uid.isdigit() and len(uid) >= 8:
                return uid
        except Exception:                                     # noqa: BLE001
            pass
        return None

    def _set_error(self, text):
        with self._lock:
            self._stats["last_error"] = text


_CLIENTS = {}
_CLIENT_LOCK = threading.Lock()
# Backwards-compatible alias: points at the default (account_id=None) client.
_CLIENT = None


def _client_key(account_id=None):
    return str(account_id or "")


def get_ws_client(account_id=None, **kwargs):
    """Return the receive client for one account (created on first use).

    Different ``account_id`` values get independent clients, so starting B no
    longer silently reuses/kicks A.  ``account_id=None`` is the default account
    and keeps the legacy ``_CLIENT`` alias pointed at it.
    """
    key = _client_key(account_id)
    with _CLIENT_LOCK:
        client = _CLIENTS.get(key)
        if client is None:
            if account_id is not None and "account_id" not in kwargs:
                kwargs["account_id"] = account_id
            client = ImWsClient(**kwargs)
            _CLIENTS[key] = client
            if key == "":
                globals()["_CLIENT"] = client
        return client


def all_ws_clients():
    """Snapshot of all per-account receive clients."""
    with _CLIENT_LOCK:
        return list(_CLIENTS.values())


def stop_ws_client(account_id=None, timeout=8.0):
    """Stop and forget one account's client; returns its final status."""
    key = _client_key(account_id)
    with _CLIENT_LOCK:
        client = _CLIENTS.pop(key, None)
        if key == "":
            globals()["_CLIENT"] = None
    if client is None:
        return {"running": False, "account_id": key}
    return client.stop(timeout=timeout)


def stop_all_clients(timeout=8.0):
    """Stop every per-account client and clear the registry."""
    with _CLIENT_LOCK:
        clients = list(_CLIENTS.values())
        _CLIENTS.clear()
        globals()["_CLIENT"] = None
    stopped = 0
    for client in clients:
        try:
            client.stop(timeout=timeout)
            stopped += 1
        except Exception:
            pass
    return stopped


async def _connect_ws(url, headers, proxy=None):
    """Open one websocket; support websockets 17 (additional_headers) and old."""
    common = dict(subprotocols=["pbbp2"], max_size=8 * 1024 * 1024, ping_interval=None,
                  open_timeout=20, close_timeout=3)
    if proxy:
        common["proxy"] = proxy
    try:
        return await websockets.connect(url, additional_headers=headers, **common)
    except TypeError:
        return await websockets.connect(url, extra_headers=headers, **common)


# ---------------------------------------------------------------------------
# receive loop
# ---------------------------------------------------------------------------


async def recv_loop(
    url,
    headers,
    on_frame=None,
    max_seconds=0,
    max_frames=0,
    _attempt_start=0,
):
    """Receive loop with exponential backoff.

    Never raises -- returns {"connected": int, "frames": int, "errors": int} .
    on_frame(kind, parsed_dict, raw_message) is called synchronously per frame.
    """
    attempt = _attempt_start
    connected = 0
    frames = 0
    errors = 0
    if websockets is None:
        return {"connected": 0, "frames": 0, "errors": 1, "error": "websockets lib missing"}
    while True:
        try:
            conn = await connect_one(url, headers)
        except Exception as exc:
            attempt += 1
            errors += 1
            wait_for = next_backoff(attempt)
            if max_seconds and wait_for > max_seconds:
                return {"connected": connected, "frames": frames, "errors": errors}
            await asyncio.sleep(wait_for)
            continue
        attempt = 0
        connected += 1
        deadline = time.time() + max_seconds if max_seconds else None
        try:
            while True:
                if deadline is not None and time.time() > deadline:
                    return {"connected": connected, "frames": frames, "errors": errors}
                if max_frames and frames >= max_frames:
                    return {"connected": connected, "frames": frames, "errors": errors}
                try:
                    message = await asyncio.wait_for(conn.recv(), timeout=5)
                except asyncio.TimeoutError:
                    # idle keep-alive window: not a disconnect (old bug closed
                    # the socket after 5 quiet seconds)
                    continue
                kind, d = classify_frame(message)
                frames += 1
                if on_frame is not None:
                    try:
                        on_frame(kind, d, message)
                    except Exception:
                        pass
        except (EOFError, asyncio.IncompleteReadError):
            pass
        except Exception:
            errors += 1
        finally:
            try:
                await conn.close()
            except Exception:
                pass
        backoff = next_backoff(attempt)
        if deadline is not None and time.time() + backoff > deadline:
            return {"connected": connected, "frames": frames, "errors": errors}
        await asyncio.sleep(backoff)
        attempt += 1


async def _recvr_need(url, headers, on_frame, max_seconds, max_frames, _attempt_start):
    """alias for recv_loop at the probe call site."""
    return await recv_loop(url, headers, on_frame, max_seconds, max_frames, _attempt_start)


async def connect_one(url, headers):
    """Open one websocket; legacy websockets kw match _work/fws_replay.py."""
    return await _connect_ws(url, headers)


def recv_frames_blocking(
    url,
    headers,
    on_frame=None,
    max_seconds=0,
    max_frames=0,
):
    """Blocking wrapper -- one connect attempt, then recv until done."""
    return asyncio.run(
        recv_loop(url, headers, on_frame=on_frame, max_seconds=max_seconds, max_frames=max_frames),

    )


def _probe(kind, d, message):
    """on_frame callback used by ws_probe (via probe_waiter)."""
    info = analyze_raw(message if not isinstance(message, str) else message.encode("utf-8"))
    sys.stdout.write("[probe] kind=%s msgdm=%s conv=%s\n" % (info["kind"], info["is_dm"], info["conv_id"]))
    return info


def probe_waiter(*a, **kw):
    return _probe(*a, **kw)


def _recvr_new(url, headers, on_frame, max_seconds, max_frames, _attempt_start):
    """legacy alias kept for the seed_test selftest harness."""
    return recv_loop(url, headers, on_frame, max_seconds, max_frames, _attempt_start)
