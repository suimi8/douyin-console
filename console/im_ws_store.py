import os
import queue
import sqlite3
import threading
import time

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

_lock = threading.Lock()
_paths = {}
_queues = {}
_writers = {}

_RETENTION_DAYS = max(0.0, float(os.environ.get("IM_WS_RETENTION_DAYS", "7") or 7))
_MAX_ROWS = max(1000, int(os.environ.get("IM_WS_MAX_ROWS", "200000") or 200000))

# 2026-11-05 隐私加固: 帧库落的是**真实私信帧**, body_json 里含明文
# 消息正文 (实测样本: "还挺会选" / "以后更是七情六欲只剩食欲了"),
# payload_b64 里含完整 protobuf (含真实 uid / sec_uid)。
#
# 帧库是**调试用途**的旁路存储, 不是业务数据源 —— 业务数据在
# console.db 的 im_messages 里, 且那里的租户隔离已经做了。所以帧库
# 默认对 uid 与正文做脱敏, 排查问题时靠脱敏后的结构 + 时序足够。
#
# 环境变量:
#   IM_WS_MASK_PII=0      关闭脱敏 (保留原文, 仅本地临时排查用)
#   IM_WS_MASK_UIDS_ONLY=1  只脱敏 uid, 保留正文
_MASK_PII = os.environ.get("IM_WS_MASK_PII", "1").strip() not in ("0", "false", "False")
_MASK_UIDS_ONLY = os.environ.get("IM_WS_MASK_UIDS_ONLY", "0").strip() in (
    "1", "true", "True")

# uid / 长数字串: 保留前 3 后 2, 中段换 x (等长, 不破坏长度字段)
_UID_RUN_RE = None


def _mask_uids_text(text):
    """把文本里的 uid / 8 位以上数字串脱敏 (保留前 3 后 2, 等长)。"""
    global _UID_RUN_RE
    if _UID_RUN_RE is None:
        import re as _re
        _UID_RUN_RE = _re.compile(r"\d{8,}")
    if not isinstance(text, str) or not text:
        return text

    def _sub(m):
        g = m.group(0)
        return g[:3] + "x" * (len(g) - 5) + g[-2:]

    return _UID_RUN_RE.sub(_sub, text)


def _mask_int(n):
    """掩码整数型 uid (8 位以上)。返回字符串, 因为掩码后不再是数字。"""
    s = str(n)
    if len(s) >= 8:
        return s[:3] + "x" * (len(s) - 5) + s[-2:]
    return n


def _mask_body(body_json):
    """脱敏帧正文。

    ⚠ 顺序与作用域都很关键:

    1. **先解析 JSON** —— 只在**字符串值**内部做 uid 掩码。直接对
       整段文本做正则掩码会把 JSON 的数字字面量改成 ``235xxxxx65``,
       那不是合法 JSON, 后续解析全崩, 而且原值也读不回来了。
    2. **再替换正文** —— "content" / "text" 这类字段值换成 "[脱敏]"。

    不是合法 JSON 时 (纯文本帧) 退化成整体文本掩码。
    """
    if not _MASK_PII or not body_json:
        return body_json
    text = body_json if isinstance(body_json, str) else str(body_json)
    try:
        import json as _json
        obj = _json.loads(text)
    except Exception:
        # 非 JSON: 纯文本帧, 整体掩码即可
        return _mask_uids_text(text)

    def _walk(node):
        if isinstance(node, str):
            return _mask_uids_text(node)
        if isinstance(node, bool):
            return node
        if isinstance(node, int):
            # JSON 数字字面量也可能是 uid (实测 "f1": 2351864965)
            return _mask_int(node)
        if isinstance(node, float):
            return node
        if isinstance(node, list):
            return [_walk(x) for x in node]
        if isinstance(node, dict):
            out = {}
            for k, v in node.items():
                if (not _MASK_UIDS_ONLY
                        and k in ("content", "text", "message", "body",
                                  "text_content")
                        and isinstance(v, str)):
                    out[k] = "[脱敏]"
                else:
                    out[k] = _walk(v)
            return out
        return node

    try:
        import json as _json
        return _json.dumps(_walk(obj), ensure_ascii=False)
    except Exception:
        return _mask_uids_text(text)


def _mask_payload_b64(payload_b64):
    """脱敏 protobuf 载荷: 把长数字段的 ASCII 数字换成 x (等长, 不破坏 pb 边界)。"""
    if not _MASK_PII or not payload_b64:
        return payload_b64
    import base64
    try:
        raw = base64.b64decode(payload_b64)
    except Exception:
        return payload_b64
    out = bytearray(raw)
    i = 0
    n = len(out)
    while i < n:
        if 0x30 <= out[i] <= 0x39:
            j = i
            while j < n and 0x30 <= out[j] <= 0x39:
                j += 1
            if j - i >= 8:
                for k in range(i + 3, j - 2):
                    out[k] = 0x78                  # 'x'
            i = j
        else:
            i += 1
    return base64.b64encode(bytes(out)).decode("ascii")


_COLUMNS = ("ts", "wall", "channel", "dir", "command", "service", "msg_id",
            "body_json", "payload_b64", "raw_len", "account_id")


def _default_path():
    return os.path.join(_ROOT, "console", "data", "im_ws_frames.sqlite3")


def _migrate(conn):
    """Idempotently add account_id and its index to old frame DBs."""
    cols = {str(row[1]) for row in conn.execute(
        "PRAGMA table_info(im_ws_frames)").fetchall()}
    if "account_id" not in cols:
        conn.execute(
            "ALTER TABLE im_ws_frames"
            " ADD COLUMN account_id TEXT NOT NULL DEFAULT ''")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS ix_ws_account_ts"
        " ON im_ws_frames (account_id, ts)")


def _connect(path):
    dirpath = os.path.dirname(os.path.abspath(path))
    if dirpath:
        os.makedirs(dirpath, exist_ok=True)
    conn = sqlite3.connect(path, check_same_thread=False, timeout=10)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS im_ws_frames (ts REAL NOT NULL, wall TEXT,"
        " channel TEXT, dir TEXT, command TEXT, service TEXT, msg_id TEXT,"
        " body_json TEXT, payload_b64 TEXT, raw_len INTEGER,"
        " account_id TEXT NOT NULL DEFAULT '')"
    )
    conn.execute("CREATE INDEX IF NOT EXISTS ix_ws_ts ON im_ws_frames (ts)")
    _migrate(conn)
    conn.commit()
    return conn


def _handle(path):
    if path is None:
        path = _default_path()
    with _lock:
        conn = _paths.get(path)
        if conn is None:
            conn = _connect(path)
            _paths[path] = conn
        return conn


def _payload(rows):
    return [
        (
            row.get("ts") or 0.0,
            row.get("wall"),
            row.get("channel"),
            row.get("dir"),
            row.get("command"),
            row.get("service"),
            row.get("msg_id"),
            # 隐私: 落库前脱敏 (uid + 正文), 详见 _mask_body 说明
            _mask_body(row.get("body_json")),
            _mask_payload_b64(row.get("payload_b64")),
            row.get("raw_len"),
            str(row.get("account_id") or ""),
        )
        for row in rows
    ]


def _write_rows(path, rows):
    conn = _handle(path)
    with _lock:
        conn.executemany(
            "INSERT INTO im_ws_frames (ts, wall, channel, dir, command,"
            " service, msg_id, body_json, payload_b64, raw_len, account_id)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            _payload(rows),
        )
        conn.commit()
    return len(rows)


def _prune(path, conn, account_id=None):
    """Bound the frame store so a busy account cannot fill the disk.

    ``account_id=None`` keeps the legacy global behaviour.  A concrete value
    (including ``""``) prunes only that account, so one account's traffic can
    never evict another account's frames.
    """
    now = time.time()
    scoped = account_id is not None
    acct = str(account_id or "")
    where = " AND account_id=?" if scoped else ""
    scope_args = (acct,) if scoped else ()
    with _lock:
        if _RETENTION_DAYS > 0:
            conn.execute(
                "DELETE FROM im_ws_frames WHERE ts < ?" + where,
                (now - _RETENTION_DAYS * 86400.0,) + scope_args)
        total = int(conn.execute(
            "SELECT COUNT(*) FROM im_ws_frames WHERE 1=1" + where,
            scope_args).fetchone()[0])
        if total > _MAX_ROWS:
            cutoff = conn.execute(
                "SELECT ts FROM im_ws_frames WHERE 1=1" + where +
                " ORDER BY ts DESC LIMIT 1 OFFSET ?",
                scope_args + (_MAX_ROWS - 1,)).fetchone()
            if cutoff is not None:
                conn.execute(
                    "DELETE FROM im_ws_frames WHERE ts < ?" + where,
                    (cutoff[0],) + scope_args)
        conn.commit()


def prune(path=None, account_id=""):
    """Prune one account's frames (default ``""`` = legacy/default account)."""
    _prune(path, _handle(path), str(account_id or ""))
    return True


def _stamp(rows, account_id):
    if account_id is None:
        return rows
    acct = str(account_id or "")
    return [dict(row, account_id=acct) for row in rows]


def record(path, rows, account_id=None):
    rows = _stamp(list(rows or []), account_id)
    if not rows:
        return 0
    return _write_rows(path, rows)


def _writer_loop(path, q):
    written = 0
    while True:
        item = q.get()
        if item is None:
            q.task_done()
            break
        batch = [item]
        try:
            while len(batch) < 500:
                batch.append(q.get_nowait())
        except queue.Empty:
            pass
        try:
            _write_rows(path, batch)
            written += len(batch)
            if written >= 2000:
                written = 0
                conn = _handle(path)
                accounts = {str(r.get("account_id") or "") for r in batch}
                for acct in accounts:
                    try:
                        _prune(path, conn, acct)
                    except Exception:
                        pass
        except Exception:
            pass
        finally:
            for _ in batch:
                q.task_done()


def _ensure_writer(path):
    with _lock:
        q = _queues.get(path)
        if q is not None:
            return q
        q = queue.Queue(maxsize=10000)
        _queues[path] = q
        t = threading.Thread(target=_writer_loop, args=(path, q),
                             name="im-ws-writer", daemon=True)
        _writers[path] = t
        t.start()
        return q


def submit(path, rows, account_id=None):
    """Queue frames for a background writer; never blocks the receive loop."""
    rows = _stamp(list(rows or []), account_id)
    if not rows:
        return 0
    if path is None:
        path = _default_path()
    q = _ensure_writer(path)
    accepted = 0
    for row in rows:
        try:
            q.put_nowait(row)
            accepted += 1
        except queue.Full:
            break
    return accepted


def flush(path=None, timeout=5.0):
    """Wait until queued frames for `path` are committed."""
    if path is None:
        path = _default_path()
    with _lock:
        q = _queues.get(path)
    end = time.time() + float(timeout)
    while q is not None and q.unfinished_tasks and time.time() < end:
        time.sleep(0.02)


def tail(path, limit=40, account_id=""):
    conn = _handle(path)
    with _lock:
        cursor = conn.execute(
            "SELECT ts, wall, channel, dir, command, service, msg_id,"
            " body_json, payload_b64, raw_len, account_id"
            " FROM im_ws_frames WHERE account_id=?"
            " ORDER BY ts DESC LIMIT ?",
            (str(account_id or ""), int(limit)),
        )
        rows = cursor.fetchall()
    out = [
        {
            "ts": row[0],
            "wall": row[1],
            "channel": row[2],
            "dir": row[3],
            "command": row[4],
            "service": row[5],
            "msg_id": row[6],
            "body_json": row[7],
            "payload_b64": row[8],
            "raw_len": row[9],
            "account_id": row[10],
        }
        for row in reversed(rows)
    ]
    return out


def count(path, account_id=""):
    conn = _handle(path)
    with _lock:
        return int(conn.execute(
            "SELECT COUNT(*) FROM im_ws_frames WHERE account_id=?",
            (str(account_id or ""),)).fetchone()[0])


def close(path=None):
    if path is None:
        path = _default_path()
    with _lock:
        q = _queues.get(path)
        t = _writers.get(path)
    if q is not None:
        try:
            q.put(None, timeout=2)
        except queue.Full:
            pass
    if t is not None and t.is_alive():
        t.join(timeout=3)
    with _lock:
        _queues.pop(path, None)
        _writers.pop(path, None)
        c = _paths.pop(path, None)
        if c is not None:
            try:
                c.close()
            except Exception:
                pass
