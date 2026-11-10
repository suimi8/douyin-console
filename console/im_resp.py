# -*- coding: utf-8 -*-
"""IM 发信响应解析器（容错版）—— POST /v1/message/send 回包。

用法::

    from parse_send_resp import parse_send_response
    r = parse_send_response(resp.content)
    r["kind"]                # "protobuf" / "json" / "empty" / "unknown"
    r["ok"]                  # True 仅当 status==0 且拿到 server_message_id
    r["server_message_id"]   # int | None   ← 成功发信的唯一硬凭据
    r["client_message_id"]   # str | None   ← 把回执对回本地消息
    r["log_id"]              # str | None   ← 排障/提工单用
    r["status"]              # int | None   root.f3
    r["message"]             # str          root.f4
    r["error"]               # str | None   人类可读错误（成功时为 None）
    r["warnings"]            # list[str]    容错过程中发现的问题（截断等）
    r["decision"]            # str | None   仅 JSON 分支：{"decision": "KICK"}

语义约定：

* ``ok`` 只由 **status==0 且 server_message_id 存在** 决定。包体被截断但
  f1 varint 完整时 ``ok`` 仍为 True（id 是服务端落库的硬证据，此时重发会造成
  重复消息），截断事实放在 ``warnings`` 里，由调用方决定是否记日志。
* ``error`` 永远是人类可读的一句话：成功为 None；失败为服务端 message、
  JSON 的 decision、或解析不出结构时的具体原因。
* ``warnings`` 里出现 "varint 被截断" 时，对应的 id **已被丢弃**（不是 0）。

抓包实测（127 字节，见 SAMPLE_OK_HEX）真实结构::

    root.f1  varint 100            # 版本号，**不是** id
    root.f2  varint 10101
    root.f3  varint 0              # status
    root.f4  len    "OK"           # message
    root.f5  varint 0
    root.f6  len 55 = { f100 len 52 = {
                            f1 varint 7699501538403059249   # server_message_id
                            f3 varint 0
                            f4 len "44ee1348-f4ec-4335-8af3-bc986d14dc9b"  # client_message_id
                            f5 varint 0 } }
    root.f7  len "20261022223821C6BBF23BCE4B21CC3615"      # log_id（在 root，不在 f100 里！）
    root.f10 varint 1792679901291  # 服务端时间 ms
    root.f11 varint 1792679901806
    root.f13 varint 78385063547

⚠ 两处与"常见描述"不符、但抓包字节说了算的地方：

1. ``f7``(log_id) 是 **root 的字段**，不在 ``f6.f100`` 里面 —— ``f6`` 长度正好
   55 = 3(tag+len) + 52，装不下 f7。所以解析器在 f100 里找不到 f7 时回落到
   root.f7（两处都找）。
2. ``root.f1`` 是版本号 100，不是 id。任何"取第一个 varint 当 id"的实现都会错。
   本模块要求候选 id > 1e6，并优先带 uuid 形态的 f4，从根上排除 root.f1。

为什么不直接用 console/im.py 的 ``pb_decode``
--------------------------------------------
``pb_decode`` 对每个 length-delimited 字段"先当子消息试解，子解非空就当消息"，
而判据只是 ``if sub:`` —— 对 34 字节的 log_id 这种**纯数字文本**恰好能解出非空
dict，于是 log_id 变成 ``{6: {6: '1022223821C6BBF23BCE4B21CC3615'}}``；
它遇到 wire type 3/4/6/7 会 ``break`` 整层（JSON 回包首字节 0x7b 就是 wire 7，
整包被吞成 ``{}``，于是 ``status`` 默认 0 —— 风控 KICK 被误判成"发成功但没 id"）；
截断时 IndexError 被吞、剩余字段全丢；repeated 字段变 list 后
``_extract_server_msg_id`` 的 ``isinstance(v, dict)`` 判据直接失效。

本模块：保留原始字节（文本/嵌套两不误）+ "整段干净解析才算子消息"的严格判据
+ "只含 f1 varint 的残包才做软解析"的兜底 + 解析预算，任何输入都不抛异常。

本文件只依赖标准库，可直接粘到别的项目里。
"""

from __future__ import annotations

import json
from typing import Any, Dict, Iterator, List, Optional, Tuple

__all__ = [
    "parse_send_response",
    "pb_fields",
    "decode_tree",
    "dump_tree",
    "SAMPLE_OK_HEX",
    "SAMPLE_JSON_BODY",
]

# --------------------------------------------------------------------- 常量
WT_VARINT = 0
WT_I64 = 1
WT_LEN = 2
WT_SGROUP = 3
WT_EGROUP = 4
WT_I32 = 5

MAX_FIELD_NO = (1 << 29) - 1
MAX_VARINT_BYTES = 10          # 64bit 最多 10 字节
MAX_DEPTH = 12                 # 递归上限，防畸形/恶意嵌套
MAX_JSON_TEXT = 8192           # raw_text 保留上限，防超长日志刷屏
PARSE_BUDGET = 20000           # 单包最多处理的字段数（防嵌套爆炸）
MIN_ID = 10 ** 6               # server_message_id 是雪花 id（1e18 量级），1e6 只是下限

# 抓包样本（真实成功响应，127 字节）
SAMPLE_OK_HEX = (
    "086410f54e180022024f4b28003237a2063408b18cda80b0fb87ed6a18002224"
    "34346565313334382d663465632d343333352d386166332d6263393836643134"
    "6463396228003a22323032363130323232323338323143364242463233424345"
    "3442323143433336313550ebf0b1a0963458eef4b1a0963468fbccf480a402"
)
SAMPLE_JSON_BODY = b'{"decision": "KICK"}'


# --------------------------------------------------------------- varint 读取
class _TruncatedVarint(int):
    """被截断的 varint：值是残片，**不可信**（下游必须丢弃而不是当 id 用）。"""

    __slots__ = ()


def _read_varint(buf: bytes, i: int, end: int) -> Tuple[int, int, bool]:
    """读一个 varint。

    :returns: ``(value, next_index, ok)``。截断 / 超过 10 字节时 ``ok=False``，
               ``value`` 仍是已解出的低位部分（尽力而为，绝不抛异常）。
    """
    val = 0
    shift = 0
    start = i
    while i < end:
        c = buf[i]
        i += 1
        val |= (c & 0x7F) << shift
        if not (c & 0x80):
            return val, i, True
        shift += 7
        if shift >= 7 * MAX_VARINT_BYTES:
            return val, i, False
    if i == start:
        return 0, i, False
    return val, i, False


def _skip_group(buf: bytes, i: int, end: int, fn: int) -> int:
    """跳过 deprecated group（wire 3），返回 end-group 之后的下标。"""
    depth = 1
    while i < end and depth:
        tag, j, ok = _read_varint(buf, i, end)
        if not ok:
            return end
        f2, w2 = tag >> 3, tag & 7
        i = j
        if w2 == WT_SGROUP:
            depth += 1
        elif w2 == WT_EGROUP:
            depth -= 1
        elif w2 == WT_VARINT:
            _, j, ok = _read_varint(buf, i, end)
            if not ok:
                return end
            i = j
        elif w2 == WT_LEN:
            ln, j, ok = _read_varint(buf, i, end)
            if not ok:
                return end
            i = j + ln
        elif w2 == WT_I64:
            i += 8
        elif w2 == WT_I32:
            i += 4
        else:
            return end
    return min(i, end)


def _note(warn: Optional[List[str]], msg: str) -> None:
    if warn is not None:
        warn.append(msg)


def pb_fields(buf: bytes,
              warn: Optional[List[str]] = None) -> List[Tuple[int, int, Any]]:
    """无损扫描一层字段：``[(field_no, wire_type, value), ...]``。

    wire 0 → int；wire 1/5 → bytes；wire 2 → bytes（**保持原始字节**，
    不做任何"像文本还是像消息"的猜测）；wire 3 → 原始 group 字节。
    截断 / 非法编码时保留已读到的部分、往 ``warn`` 记一条并停止。
    """
    out: List[Tuple[int, int, Any]] = []
    if not buf:
        return out
    end = len(buf)
    i = 0
    while i < end:
        tag, j, ok = _read_varint(buf, i, end)
        if not ok:
            _note(warn, "tag varint 截断/非法 @%d（已停止解析）" % i)
            break
        fn, wt = tag >> 3, tag & 7
        if fn <= 0 or fn > MAX_FIELD_NO:
            _note(warn, "非法字段号 %d @%d（已停止解析）" % (fn, i))
            break
        i = j
        if wt == WT_VARINT:
            v, j, ok = _read_varint(buf, i, end)
            if ok:
                out.append((fn, wt, v))
            else:
                _note(warn, "字段 %d 的 varint 截断 @%d" % (fn, i))
                out.append((fn, wt, _TruncatedVarint(v)))
            i = j
            if not ok:
                break
        elif wt == WT_LEN:
            ln, j, ok = _read_varint(buf, i, end)
            if not ok:
                _note(warn, "字段 %d 的长度前缀截断 @%d" % (fn, i))
                break
            i = j
            avail = end - i
            if ln > avail:                      # 声明长度越界 → 收下残片后停
                _note(warn, "字段 %d 声明长度 %d > 剩余 %d（截断）" % (fn, ln, avail))
                out.append((fn, wt, buf[i:end]))
                i = end
                break
            out.append((fn, wt, buf[i:i + ln]))
            i += ln
        elif wt == WT_I64:
            if i + 8 > end:
                _note(warn, "字段 %d 的 fixed64 截断 @%d" % (fn, i))
                break
            out.append((fn, wt, buf[i:i + 8]))
            i += 8
        elif wt == WT_I32:
            if i + 4 > end:
                _note(warn, "字段 %d 的 fixed32 截断 @%d" % (fn, i))
                break
            out.append((fn, wt, buf[i:i + 4]))
            i += 4
        elif wt == WT_SGROUP:
            k = _skip_group(buf, i, end, fn)
            out.append((fn, wt, buf[i:k]))
            i = k
        else:                                   # WT_EGROUP / 6 / 7
            _note(warn, "字段 %d wire=%d 不支持 @%d（后续字段丢弃）" % (fn, wt, i))
            break
    return out


# ------------------------------------------------------------------ 节点树
class _Budget(object):
    """解析预算：防止畸形/恶意包靠嵌套把 CPU 打满。"""

    __slots__ = ("left",)

    def __init__(self, n: int = PARSE_BUDGET) -> None:
        self.left = n

    def take(self) -> bool:
        self.left -= 1
        return self.left > 0


class _Blob(object):
    """wire type 2 的值：原始字节 + （解析出的）子消息。"""

    __slots__ = ("raw", "msg", "soft")

    def __init__(self, raw: bytes, msg: Optional[Dict[int, list]] = None,
                 soft: bool = False) -> None:
        self.raw = raw
        self.msg = msg
        self.soft = soft

    def __repr__(self) -> str:                  # 方便 print 调试
        return "<Blob %d %r%s%s>" % (
            len(self.raw), self.raw[:24],
            " +msg" if self.msg is not None else "",
            " soft" if self.soft else "")


Node = Dict[int, List[Tuple[int, Any]]]


def _scan(buf: bytes, depth: int, warn: Optional[List[str]] = None,
          budget: Optional[_Budget] = None) -> Node:
    """**宽松**解析一层：``{field_no: [(wire, value), ...]}``（保序、允许重复）。

    与 ``_try_message`` 的区别：截断/非法编码只记 warning 并保留已读到的部分，
    不返回 None。用于根节点和"软解析"。
    """
    node: Node = {}
    for fn, wt, val in pb_fields(buf, warn):
        if budget is not None and not budget.take():
            _note(warn, "解析预算耗尽，提前停止")
            break
        v: Any = val
        if wt == WT_LEN:
            child = None
            soft = False
            if val and depth < MAX_DEPTH:
                child = _try_message(val, depth + 1, budget)
                if child is None:
                    child = _soft_message(val, depth + 1, budget)
                    soft = child is not None
            v = _Blob(val, child, soft)
        node.setdefault(fn, []).append((wt, v))
    return node


def _try_message(buf: bytes, depth: int,
                 budget: Optional[_Budget] = None) -> Optional[Node]:
    """严格解析：只有**完整、零缺陷**地解成消息才返回节点，否则 None。

    判据比 pb_decode 的 ``if sub:`` 严格得多：(1) 至少一个字段；(2) 恰好消费
    完整个 buffer；(3) 无非法字段号 / 未知 wire type / 长度越界 / varint 截断。
    这样 "20261022223821C6BB..." 这类纯数字文本不会被误判成消息 —— 它的首字节
    0x32 会解出长度 48 > 剩余 32，判据 (2) 直接否掉，于是文本仍是文本。
    """
    if not buf or depth > MAX_DEPTH:
        return None
    end = len(buf)
    i = 0
    node: Node = {}
    while i < end:
        if budget is not None and not budget.take():
            return None
        tag, j, ok = _read_varint(buf, i, end)
        if not ok:
            return None
        fn, wt = tag >> 3, tag & 7
        if fn <= 0 or fn > MAX_FIELD_NO:
            return None
        i = j
        if wt == WT_VARINT:
            v, j, ok = _read_varint(buf, i, end)
            if not ok:
                return None
            node.setdefault(fn, []).append((wt, v))
            i = j
        elif wt == WT_LEN:
            ln, j, ok = _read_varint(buf, i, end)
            if not ok or j + ln > end:
                return None
            seg = buf[j:j + ln]
            i = j + ln
            child = _try_message(seg, depth + 1, budget) if seg else None
            if child is None and seg:
                child = _soft_message(seg, depth + 1, budget)
                if child is not None:
                    node.setdefault(fn, []).append((wt, _Blob(seg, child, True)))
                    continue
            node.setdefault(fn, []).append((wt, _Blob(seg, child)))
        elif wt == WT_I64:
            if i + 8 > end:
                return None
            node.setdefault(fn, []).append((wt, buf[i:i + 8]))
            i += 8
        elif wt == WT_I32:
            if i + 4 > end:
                return None
            node.setdefault(fn, []).append((wt, buf[i:i + 4]))
            i += 4
        elif wt == WT_SGROUP:
            k = _skip_group(buf, i, end, fn)
            if k >= end:
                return None
            node.setdefault(fn, []).append((wt, buf[i:k]))
            i = k
        else:
            return None
    return node or None


def _has_id_sig(node: Node) -> bool:
    """本节点或其任一软解析子消息里是否出现 ``f1`` varint（回执签名）。

    软解析是逐层向下传递的：某一层的 ``_soft_message`` 只有在"自己或下层含 f1"
    时才会被采用，所以这里只需看直接子 blob 的 ``soft`` 标记即可判断整条链。
    """
    for wt, v in node.get(1, ()):
        if wt == WT_VARINT and isinstance(v, int):
            return True
    for vals in node.values():
        for wt, v in vals:
            if wt == WT_LEN and isinstance(v, _Blob) and v.msg is not None:
                if v.soft or _has_id_sig(v.msg):
                    return True
    return False


def _soft_message(buf: bytes, depth: int,
                  budget: Optional[_Budget] = None) -> Optional[Node]:
    """严格解析失败后的兜底：只用于**捞回执**，绝不用于取文本。

    只有当这段字节（或其子消息）里确实存在 ``f1`` varint 时才采用 —— 既能把
    "被截断的 f6/f100" 里的 server_message_id 救回来，又不会把 log_id 这种
    纯文本重新变成 dict（那正是 pb_decode 踩的坑）。
    """
    if not buf or depth > MAX_DEPTH:
        return None
    node = _scan(buf, depth, None, budget)
    if not node:
        return None
    return node if _has_id_sig(node) else None


def decode_tree(raw: bytes, max_depth: int = MAX_DEPTH) -> Node:
    """把整包解成节点树（顶层容错：截断也返回已解出的部分）。"""
    return _scan(raw, 0, None, _Budget())


# --------------------------------------------------------------- 取值小工具
def _first(node: Node, fn: int, wt: Optional[int] = None) -> Any:
    for w, v in node.get(fn, ()):
        if wt is None or w == wt:
            return v
    return None


def _varint(node: Node, fn: int) -> Optional[int]:
    v = _first(node, fn, WT_VARINT)
    return v if isinstance(v, int) else None


def _blob_text(raw: bytes) -> Optional[str]:
    """bytes → 文本；不是合法 UTF-8 或含控制字符时返回 None。"""
    try:
        s = raw.decode("utf-8")
    except UnicodeDecodeError:
        return None
    if not s:
        return None
    for ch in s:
        if ord(ch) < 32 and ch not in "\r\n\t":
            return None
    return s


def _text(node: Node, fn: int, lossy: bool = False) -> Optional[str]:
    v = _first(node, fn, WT_LEN)
    if not isinstance(v, _Blob):
        return None
    s = _blob_text(v.raw)
    if s is None and lossy:
        s = v.raw.decode("utf-8", "replace").strip("\x00") or None
    return s


def _looks_uuid(s: Optional[str]) -> bool:
    if not s or len(s) != 36:
        return False
    if s[8] != "-" or s[13] != "-" or s[18] != "-" or s[23] != "-":
        return False
    return all(c in "0123456789abcdefABCDEF-" for c in s)


def _iter_nodes(node: Node, path: str = "", depth: int = 0, soft: bool = False
                ) -> Iterator[Tuple[str, Node, int, bool]]:
    """深度优先遍历所有"被解析成子消息"的节点（``soft`` 标记是否为软解析）。"""
    yield path, node, depth, soft
    if depth >= MAX_DEPTH:
        return
    for fn in sorted(node.keys()):
        for wt, v in node[fn]:
            if wt == WT_LEN and isinstance(v, _Blob) and v.msg is not None:
                sub = "%s.%d" % (path, fn) if path else str(fn)
                for item in _iter_nodes(v.msg, sub, depth + 1, soft or v.soft):
                    yield item


def dump_tree(node: Node, depth: int = 0) -> str:
    """调试用：把节点树打成缩进文本（log_id 变 dict 这类问题一眼可见）。"""
    lines: List[str] = []
    pad = "  " * depth
    for fn in sorted(node.keys()):
        for wt, v in node[fn]:
            if wt == WT_VARINT:
                mark = "  <-- varint 截断，值不可信" if isinstance(
                    v, _TruncatedVarint) else ""
                lines.append("%sf%-4d varint %d%s" % (pad, fn, v, mark))
            elif wt == WT_LEN:
                txt = _blob_text(v.raw)
                if txt is not None:
                    lines.append("%sf%-4d str(%d) %r" % (pad, fn, len(v.raw), txt))
                else:
                    lines.append("%sf%-4d bytes(%d) %s" % (
                        pad, fn, len(v.raw), v.raw[:32].hex()))
                if v.msg is not None:
                    if v.soft:
                        lines.append("%s  (软解析: 该子消息有截断)" % pad)
                    lines.append(dump_tree(v.msg, depth + 1))
            else:
                lines.append("%sf%-4d wire%d %r" % (pad, fn, wt, v))
    return "\n".join(lines)


# ------------------------------------------------------------ 回执节点定位
def _pick_receipt(root: Node) -> Tuple[Optional[str], Optional[Node], int, bool]:
    """在整棵树里找"发信回执"节点：带 f1(varint 大整数)，优先带 uuid 形态 f4。

    :returns: ``(path, node, score, soft)``；找不到时 ``(None, None, 0, False)``。
    """
    best: Optional[Tuple[Tuple[int, int, int], str, Node, bool]] = None
    for path, node, depth, soft in _iter_nodes(root):
        sid = _varint(node, 1)
        if sid is None or sid <= MIN_ID:
            continue
        cmid = _text(node, 4)
        log = _text(node, 7)
        score = 3
        if _looks_uuid(cmid):
            score += 3
        elif cmid:
            score += 1
        if log:
            score += 1
        key = (score, 0 if soft else 1, depth)   # 分数 > 严格优先 > 更深
        if best is None or key > best[0]:
            best = (key, path, node, soft)
    if best is None:
        return None, None, 0, False
    return best[1], best[2], best[0][0], best[3]


def _fields_summary(node: Node) -> Dict[str, List[str]]:
    out: Dict[str, List[str]] = {}
    for fn in sorted(node.keys()):
        items: List[str] = []
        for wt, v in node[fn]:
            if wt == WT_VARINT:
                items.append("varint:%d" % v)
            elif wt == WT_LEN:
                items.append("len:%d" % len(v.raw))       # type: ignore[union-attr]
            else:
                items.append("wire%d:%d" % (wt, len(v) if isinstance(v, bytes) else 0))
        out[str(fn)] = items
    return out


def _empty_result(kind: str = "empty") -> Dict[str, Any]:
    return {
        "kind": kind,
        "ok": False,
        "ambiguous": False,
        "status": None,
        "message": "",
        "server_message_id": None,
        "server_message_id_str": None,
        "client_message_id": None,
        "log_id": None,
        "decision": None,
        "raw_text": None,
        "ts_ms": None,
        "extra": {},
        "receipt_path": None,
        "bytes": 0,
        "error": None,
        "warnings": [],
        "fields": {},
    }


# ------------------------------------------------------------------ 主函数
def parse_send_response(raw: bytes) -> Dict[str, Any]:
    """解析 /v1/message/send 的响应体。**任何输入都不会抛异常。**

    :param raw: 响应体原始字节（也接受 bytearray / memoryview / str）
    :returns: 见模块 docstring 的字段表；``kind`` 为
              ``protobuf`` / ``json`` / ``empty`` / ``unknown``。
    """
    res = _empty_result()
    try:
        if raw is None:
            res["error"] = "响应体为 None（请求可能没发出去）"
            return res
        if isinstance(raw, str):
            raw = raw.encode("utf-8", "replace")
        elif isinstance(raw, memoryview):
            raw = raw.tobytes()
        else:
            raw = bytes(raw)
    except Exception as exc:                     # noqa: BLE001 —— 兜底
        res["kind"] = "unknown"
        res["error"] = "无法读取响应体: %r" % (exc,)
        return res

    res["bytes"] = len(raw)
    if not raw:
        res["error"] = "响应体为空"
        return res

    try:
        return _parse(raw, res)
    except Exception as exc:                     # noqa: BLE001 —— 兜底
        res["kind"] = "unknown"
        res["error"] = "解析异常: %r" % (exc,)
        return res


def _parse(raw: bytes, res: Dict[str, Any]) -> Dict[str, Any]:
    # ---- 1) 先按文本嗅探：JSON（风控/参数错误常常直接回 JSON）
    head = raw[:64].lstrip(b"\xef\xbb\xbf \t\r\n")
    if head[:1] in (b"{", b"["):
        return _parse_json(raw, res)

    # ---- 2) protobuf
    res["kind"] = "protobuf"
    warn: List[str] = []
    root = _scan(raw, 0, warn, _Budget())
    res["warnings"] = warn
    res["fields"] = _fields_summary(root)

    res["status"] = _varint(root, 3)
    res["message"] = _text(root, 4, lossy=True) or ""

    path, receipt, _score, soft = _pick_receipt(root)
    if receipt is not None:
        res["receipt_path"] = (path or "") + ("（软解析）" if soft else "")
        if soft:
            warn.append("回执节点靠软解析得到（包体有截断），字段可能不全")
        sid = _varint(receipt, 1)
        if isinstance(sid, _TruncatedVarint):
            warn.append("server_message_id 的 varint 被截断，值不可信，已丢弃")
            sid = None
        if sid is not None:
            # protobuf int64 负数用 10 字节补码；正常 id 不会走到这里，
            # 畸形包可能出现 bit63=1，还原成有符号值并记 warning。
            if sid >= 1 << 63:
                warn.append("server_message_id 第 63 位为 1，按 int64 解释为负数")
                sid -= 1 << 64
            res["server_message_id"] = sid
            res["server_message_id_str"] = str(sid)
        res["client_message_id"] = _text(receipt, 4)
        res["log_id"] = _text(receipt, 7)
    else:
        # 显式路径兜底：6.100 / 8.*.100（不要求 id > MIN_ID，只要字段存在）
        for outer in (6, 8):
            blob = _first(root, outer, WT_LEN)
            if not isinstance(blob, _Blob) or blob.msg is None:
                continue
            inner = _first(blob.msg, 100, WT_LEN)
            if isinstance(inner, _Blob) and inner.msg is not None:
                sid = _varint(inner.msg, 1)
                if isinstance(sid, _TruncatedVarint):
                    warn.append("server_message_id 的 varint 被截断，值不可信，已丢弃")
                    sid = None
                if sid is not None:
                    res["receipt_path"] = "%d.100" % outer
                    res["server_message_id"] = sid
                    res["server_message_id_str"] = str(sid)
                    res["client_message_id"] = _text(inner.msg, 4)
                    warn.append("server_message_id 走显式路径兜底（id 过小或无 uuid）")
                break

    # log_id 在 root（抓包实测），f100 里没有时回落
    if not res["log_id"]:
        res["log_id"] = _text(root, 7)

    # 尾随 varint（f10/f11 是服务端时间 ms）
    extra: Dict[str, int] = {}
    for fn in (10, 11, 13):
        v = _varint(root, fn)
        if v is not None:
            extra["f%d" % fn] = v
    res["extra"] = extra
    ts = extra.get("f10")
    if ts is not None and 10 ** 12 <= ts <= 10 ** 14:
        res["ts_ms"] = ts

    # ---- 3) 判定
    st = res["status"]
    sid_ok = res["server_message_id"] is not None
    if st is None:
        res["error"] = "不是 protobuf：解不出 status（前 16 字节 %s）" % raw[:16].hex()
        res["ambiguous"] = True
    elif st != 0:
        res["error"] = res["message"] or ("status=%s（无 message）" % st)
    elif not sid_ok:
        res["error"] = "status=0 但缺 server_message_id（消息可能未落库）"
        res["ambiguous"] = True
    res["ok"] = bool(st == 0 and sid_ok)
    return res


def _parse_json(raw: bytes, res: Dict[str, Any]) -> Dict[str, Any]:
    res["kind"] = "json"
    text = raw.decode("utf-8", "replace")
    res["raw_text"] = text[:MAX_JSON_TEXT]
    obj: Any = None
    try:
        obj = json.loads(text)
    except Exception as exc:                     # noqa: BLE001
        res["warnings"] = ["JSON 解析失败: %r" % (exc,)]
    decision: Optional[str] = None
    if isinstance(obj, dict):
        for key in ("decision", "decision_type", "result"):
            v = obj.get(key)
            if isinstance(v, str) and v:
                decision = v
                break
            if isinstance(v, int):
                decision = str(v)
                break
        res["fields"] = {str(k): [str(v)[:60]] for k, v in obj.items()}
        for key in ("message", "msg", "status_msg", "error", "error_msg"):
            v = obj.get(key)
            if isinstance(v, str) and v:
                res["message"] = v
                break
        if isinstance(obj.get("status"), int):
            res["status"] = obj["status"]
    res["decision"] = decision
    if decision:
        res["error"] = "服务端返回 JSON 而非 protobuf: decision=%s" % decision
    else:
        res["error"] = (res["message"]
                        or "服务端返回 JSON 而非 protobuf: %s" % (res["raw_text"] or ""))
    res["ambiguous"] = True
    return res


# ------------------------------------------------------------------ 自检
def _vi(n: int) -> bytes:
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        out.append(b | (0x80 if n else 0))
        if not n:
            return bytes(out)


def _ld(fn: int, payload: bytes) -> bytes:
    return _vi((fn << 3) | 2) + _vi(len(payload)) + payload


def _vr(fn: int, v: int) -> bytes:
    return _vi((fn << 3) | 0) + _vi(v)


def _selftest() -> int:
    fails = 0

    def check(name: str, cond: bool, detail: str = "") -> None:
        nonlocal fails
        if cond:
            print("  ok   %s" % name)
        else:
            fails += 1
            print("  FAIL %s  %s" % (name, detail))

    sample = bytes.fromhex(SAMPLE_OK_HEX)

    print("[1] 抓包成功响应 %d 字节" % len(sample))
    print(dump_tree(decode_tree(sample)))
    print()
    r = parse_send_response(sample)
    for k in ("kind", "status", "message", "server_message_id",
              "client_message_id", "log_id", "receipt_path", "ts_ms", "error"):
        print("    %-20s %r" % (k, r[k]))
    check("kind=protobuf", r["kind"] == "protobuf")
    check("status==0", r["status"] == 0, repr(r["status"]))
    check("message=='OK'", r["message"] == "OK", repr(r["message"]))
    check("server_message_id 正确",
          r["server_message_id"] == 7699501538403059249,
          repr(r["server_message_id"]))
    check("client_message_id 正确",
          r["client_message_id"] == "44ee1348-f4ec-4335-8af3-bc986d14dc9b",
          repr(r["client_message_id"]))
    check("log_id 正确",
          r["log_id"] == "20261022223821C6BBF23BCE4B21CC3615",
          repr(r["log_id"]))
    check("ok=True", r["ok"] is True)
    check("error is None", r["error"] is None, repr(r["error"]))
    check("ts_ms", r["ts_ms"] == 1792679901291, repr(r["ts_ms"]))
    check("extra f10/f11/f13", r["extra"] == {"f10": 1792679901291,
                                             "f11": 1792679901806,
                                             "f13": 78385063547},
          repr(r["extra"]))

    print("\n[2] 失败响应 (JSON, %d 字节)" % len(SAMPLE_JSON_BODY))
    j = parse_send_response(SAMPLE_JSON_BODY)
    for k in ("kind", "decision", "raw_text", "ok", "error"):
        print("    %-20s %r" % (k, j[k]))
    check("kind=json", j["kind"] == "json")
    check("decision=KICK", j["decision"] == "KICK")
    check("raw_text 原文", j["raw_text"] == '{"decision": "KICK"}')
    check("ok=False", j["ok"] is False)

    print("\n[3] 容错（任何输入都不许抛异常）")
    cases = {
        "空 body": b"",
        "None": None,
        "截断(前 70 字节)": sample[:70],
        "截断(前 60 字节)": sample[:60],
        "截断(前 30 字节)": sample[:30],
        "截断(前 3 字节)": sample[:3],
        "全 0xff(非法 varint)": b"\xff" * 20,
        "字段号 0": b"\x00\x00\x00",
        "wire 7": b"\x3f\x00",
        "只有 f1=100": b"\x08\x64",
        "随机 64 字节": bytes(range(64)),
        "坏 JSON": b'{"decision": ',
        "JSON 数组": b'[1,2,3]',
        "varint 截断(10 字节)": b"\x32\x0d\xa2\x06\x0a\x08" + b"\xff" * 9 + b"\x01",
    }
    for name, blob in cases.items():
        try:
            rr = parse_send_response(blob)
            print("    %-24s kind=%-8s ok=%-5s sid=%-20r err=%r warn=%d" % (
                name, rr["kind"], rr["ok"], rr["server_message_id"],
                rr["error"], len(rr["warnings"])))
            check("不抛异常: " + name, isinstance(rr, dict))
        except Exception as exc:                 # noqa: BLE001
            check("不抛异常: " + name, False, repr(exc))

    print("\n[4] 截断仍能救回 id（软解析）")
    for n in (70, 60, 30):
        t = parse_send_response(sample[:n])
        print("    %d 字节: sid=%r path=%r ok=%s warn=%d" % (
            n, t["server_message_id"], t["receipt_path"], t["ok"], len(t["warnings"])))
        if n >= 30:
            check("%d 字节仍取出 id" % n,
                  t["server_message_id"] == 7699501538403059249,
                  repr(t["server_message_id"]))
    t30 = parse_send_response(sample[:30])
    check("截断时 status 仍可读", t30["status"] == 0, repr(t30["status"]))
    check("截断时 message 仍可读", t30["message"] == "OK", repr(t30["message"]))
    check("截断时 log_id 仍可读（若在包内）", t30["log_id"] is None, repr(t30["log_id"]))
    check("截断必有 warning", bool(t30["warnings"]), repr(t30["warnings"]))

    print("\n[5] 结构变体")
    # f7 在 f100 内
    inner7 = _vr(1, 1234567890123456789) + _ld(4, b"abc-def") + _ld(7, b"LOGINNER")
    v1 = _ld(6, _ld(100, inner7)) + _vr(3, 0) + _ld(4, b"OK")
    r1 = parse_send_response(v1)
    print("    f7 在 f100 内:", r1["server_message_id"], r1["log_id"], r1["receipt_path"])
    check("f7 在 f100 内可取", r1["log_id"] == "LOGINNER", repr(r1["log_id"]))
    check("f7 在内时不重复记 warning", not r1["warnings"], repr(r1["warnings"]))

    # f6 重复两次（旧实现会返回 None）
    e1 = _ld(100, _vr(1, 1234567890123456) + _ld(4, b"id-1"))
    e2 = _ld(100, _vr(1, 1234567890123457) + _ld(4, b"id-2"))
    v2 = _ld(6, e1) + _ld(6, e2) + _vr(3, 0)
    r2 = parse_send_response(v2)
    print("    f6 重复两次:", r2["server_message_id"], r2["client_message_id"])
    check("repeated f6 仍取出 id",
          r2["server_message_id"] == 1234567890123456, repr(r2["server_message_id"]))

    # id 过小 → 显式路径兜底
    v3 = _ld(6, _ld(100, _vr(1, 42))) + _vr(3, 0)
    r3 = parse_send_response(v3)
    print("    id 过小(42):", r3["server_message_id"], r3["warnings"])
    check("小 id 仍能取出(兜底)", r3["server_message_id"] == 42,
          repr(r3["server_message_id"]))

    # status != 0 + 中文 message
    v4 = _vr(1, 100) + _vr(2, 10101) + _vr(3, 5) + _ld(4, "参数错误".encode("utf-8"))
    r4 = parse_send_response(v4)
    print("    status=5:", r4["status"], repr(r4["message"]), r4["error"])
    check("status!=0 取到 message", r4["message"] == "参数错误", repr(r4["message"]))
    check("status!=0 → ok=False", r4["ok"] is False)

    # status=0 但无 id
    v5 = _vr(3, 0) + _ld(4, b"OK")
    r5 = parse_send_response(v5)
    check("status=0 无 id → ambiguous", r5["ok"] is False and r5["ambiguous"] is True)

    # f1 的 varint 被截断（9 个 0xff 无终止字节）→ 必须丢弃并告警
    v6 = _vr(3, 0) + _ld(6, _ld(100, b"\x08" + b"\xff" * 9))
    r6 = parse_send_response(v6)
    print("    截断 varint 的 id:", r6["server_message_id"], r6["warnings"])
    check("截断 varint 的 id 被丢弃", r6["server_message_id"] is None,
          repr(r6["server_message_id"]))
    check("截断 varint 有告警",
          any("varint 被截断" in w for w in r6["warnings"]), repr(r6["warnings"]))

    # 完整 10 字节 varint（int64 -1）→ 还原有符号值
    v7 = _vr(3, 0) + _ld(6, _ld(100, b"\x08" + b"\xff" * 9 + b"\x01" + _ld(4, b"x" * 36)))
    r7 = parse_send_response(v7)
    check("int64 补码还原为 -1", r7["server_message_id"] == -1,
          repr(r7["server_message_id"]))

    print("\n[6] 大包 / 深嵌套不炸")
    deep = b"\x08\x01"
    for _ in range(30):
        deep = _ld(1, deep)
    r6 = parse_send_response(deep)
    check("30 层嵌套不抛异常", isinstance(r6, dict))
    big = sample * 200
    r7 = parse_send_response(big)
    check("25KB 包不抛异常", isinstance(r7, dict), repr(r7["error"]))
    check("25KB 包仍取出 id", r7["server_message_id"] == 7699501538403059249,
          repr(r7["server_message_id"]))

    print("\n%s (%d 失败)" % ("全部通过" if not fails else "有失败", fails))
    return fails


if __name__ == "__main__":
    raise SystemExit(1 if _selftest() else 0)
