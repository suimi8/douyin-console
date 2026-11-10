# -*- coding: utf-8 -*-
"""protobuf 探针: 递归打印完整路径 (用于反推 webcast 消息字段)。

用法:
    python -m console.pb_probe hot.raw                      # 解析本地抓包
    python -m console.pb_probe --live 7697272934636800804    # 实时抓一轮再解析
"""
from __future__ import annotations

import sys
import time
import urllib.parse
import urllib.request
import ssl
from typing import Any, List, Optional, Tuple

from .chat import _fields, _u8, ChatPoller
from .accounts import client_for


def dump(buf: bytes, path: str = "", depth: int = 0, maxd: int = 4,
         leaves: Optional[List[Tuple[str, Any]]] = None) -> List[Tuple[str, Any]]:
    """递归打印路径; 返回所有叶子 (path, value)。"""
    if leaves is None:
        leaves = []
    if depth > maxd:
        return leaves
    for fn, wt, v in _fields(buf):
        p = "%s.%d" % (path, fn) if path else "f%d" % fn
        if wt == 0:
            leaves.append((p, v))
            print("  " * depth + "%-22s = %d" % (p, v))
        elif wt == 2 and v:
            s = _u8(v)
            if s and len(s) >= 2:
                leaves.append((p, s))
                tag = "STR" if not s.startswith("http") else "URL"
                print("  " * depth + "%-22s %s %r" % (p, tag, s[:70]))
            elif len(v) >= 3:
                print("  " * depth + "%-22s MSG[%d]" % (p, len(v)))
                dump(bytes(v), p, depth + 1, maxd, leaves)
    return leaves


def find(buf: bytes, name: str) -> Optional[bytes]:
    """在树里找包含指定类型名的节点。"""
    for _fn, wt, v in _fields(buf):
        if wt == 2 and v:
            if name.encode() in v:
                return bytes(v)
            if len(v) > 3:
                r = find(bytes(v), name)
                if r:
                    return r
    return None


def grab_live(room_id: str, rounds: int = 1, interval: float = 2.6) -> bytes:
    c, a = client_for()
    p = ChatPoller(c, a, room_id)
    blob = b""
    for i in range(rounds):
        try:
            b, _m = p.poll_once()
        except Exception as e:
            print("poll%d ERR %s" % (i, str(e)[:80]), file=sys.stderr)
            time.sleep(interval)
            continue
        blob += b
        if i < rounds - 1:
            time.sleep(interval)
    return blob


def main(argv: List[str]) -> int:
    if not argv:
        print(__doc__)
        return 2
    if argv[0] == "--live":
        room = argv[1]
        rounds = int(argv[2]) if len(argv) > 2 else 1
        blob = grab_live(room, rounds)
        print("grabbed %d bytes\n" % len(blob))
    else:
        blob = open(argv[0], "rb").read()
        print("loaded %s (%d bytes)\n" % (argv[0], len(blob)))

    names = argv[-1].split(",") if (argv[0] == "--live" and len(argv) > 3) else None
    if not names:
        names = ["WebcastRoomStatsMessage", "PreviewPromotionSyncData",
                 "WebcastRoomDataSyncMessage"]
    for n in names:
        w = find(blob, n)
        print("=" * 66)
        print("### %s -> %s" % (n, len(w) if w else "NOT FOUND"))
        print("=" * 66)
        if w:
            dump(w, maxd=4)
        print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
