# -*- coding: utf-8 -*-
"""msToken provider (cache -> Node webmssdk -> mssdk HTTP).

Evidence (2026-10-19, see _work/agent_notes/X1_ws_mstoken.md):
  * webmssdk.js keeps the token in localStorage key ``xmst`` and reads it at
    module init (``_0x37f15d`` / ``_0x58fe78``).  This version uses
    ``xmstr`` = {"sTm":..., "acc":...} as the companion record; ``xmstret``
    does **not** occur in webmssdk 1.0.0.20 (grep count 0).
  * The live token request captured in ``_work/im_capture/im_proto_bundle.js``
    is ``POST https://mssdk.bytedance.com/web/common?ms_appid=6383&msToken=<seed>``
    (not /web/report; /web/report is only in the SDK path allow-list) with body
    ``{"magic":538969122,"version":1,"dataType":8,"strData":"...",
       "tspFromClient":...,"ulr":1}``.
  * The response carries ``x-ms-token: <184 chars>`` and
    ``Set-Cookie: msToken=<184 chars>; expires=+7d``.  The response body is
    ``{"maigc":538051346,"version":1,"dataType":8}`` (the "maigc" typo is
    server-side).
  * Replaying the captured body with the captured 184-char seed token still
    returns a fresh 184-char token (tested 3/3, ~180-230 ms, 2026-10-19).
    Without a 184-char seed the server returns a shorter 120/124-char token,
    so the seed is part of the request contract, not auth.

The Node path is best-effort: ``_work/mstoken_node.js`` loads the real
webmssdk in a browser sandbox and tries to let the SDK build its own
/web/common request.  In this checkout the SDK loads (``byted_acrawler`` is
present) but emits no request inside the sandbox, so the HTTP replay path is
the working one.  Failures are reported, never fabricated.

Auto refresher (2026-10-20): ``start_auto_refresher()`` spawns a resident
asyncio task (mounted from console/run.py on app startup).  It rotates
proactively whenever the cached token has < 8h left, retries with backoff
30min -> 2h on failure, and writes an audit event ``mstoken.auto_refresh``
to the store (masked, never the token).  State is exposed in
``status()["auto_refresher"]``, so no API-layer change was needed.
"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import time
from typing import Any, Dict, List, Optional
from urllib.parse import quote

import httpx

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(ROOT, "console", "data")
CACHE_PATH = os.path.join(DATA_DIR, "mstoken.json")
BODY_PATH = os.path.join(DATA_DIR, "mstok_body.json")
NODE_SCRIPT = os.path.join(ROOT, "protocol", "mstoken_node.js") if os.path.exists(os.path.join(ROOT, "protocol", "mstoken_node.js")) else os.path.join(ROOT, "_work", "mstoken_node.js")

REPORT_URL = "https://mssdk.bytedance.com/web/common"
MS_APPID = "6383"
DEFAULT_TTL = 7 * 24 * 3600
# Captured 184-char token from the real PC-client request (2026-10-15).
# It is used only as the request "seed" so the server returns a 184-char
# family token; it is not an auth credential.
DEFAULT_SEED = (
    "_QwPELCJE38ytplGof62DtTilymI1Rx8mzum9YoLDHN3dfFY9ebHRriVE9Nk4aNR1l-"
    "D1LbljePIPg7zPhHrO1-n9UXUFdyBsBpCus5-l5YKVn9C_-FJ7RH3sdPemadTiqM9hP"
    "COR6r-HkE3G5eqWFPv6XXz3cUKYt1Eew_9hGqEvpnn-9r2mpBV"
)
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/136.0.7103.59 Safari/537.36")

_NODE_COOLDOWN_UNTIL = 0.0
_NODE_LAST_ERROR: Optional[str] = None
_NODE_LAST_ATTEMPT = 0.0


def _load_cache() -> Dict[str, Any]:
    try:
        with open(CACHE_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_cache(token: str, source: str, expires_at: float,
                seed: str, notes: Optional[str] = None) -> None:
    os.makedirs(DATA_DIR, exist_ok=True)
    doc = {
        "token": token,
        "source": source,
        "family": len(token),
        "expires_at": float(expires_at),
        "obtained_at": time.time(),
        "seed": seed,
    }
    if notes:
        doc["notes"] = str(notes)[:200]
    tmp = CACHE_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(doc, f, ensure_ascii=False, indent=2)
    os.replace(tmp, CACHE_PATH)


def _seed_token() -> str:
    cache = _load_cache()
    tok = cache.get("token")
    if isinstance(tok, str) and len(tok) >= 100:
        return tok
    seed = cache.get("seed")
    if isinstance(seed, str) and len(seed) >= 100:
        return seed
    # account sign material may already carry a real token
    try:
        from .accounts import store
        acct = store().default()
        tok = (acct.sign_material or {}).get("msToken") if acct else ""
        if isinstance(tok, str) and len(tok) >= 100:
            return tok
    except Exception:
        pass
    return DEFAULT_SEED


def _body_template() -> bytes:
    for path in (BODY_PATH,
                 os.path.join(ROOT, "_work", "mstok_sample_body.json")):
        try:
            with open(path, "rb") as f:
                raw = f.read()
            if raw:
                return raw
        except Exception:
            continue
    # Minimal fallback: same captured shape, but without strData the server
    # will reject it.  Kept only so the error is explicit rather than a crash.
    return b'{"magic":538969122,"version":1,"dataType":8}'


def _parse_expiry(set_cookie: str, now: float) -> float:
    """Parse ``expires=...`` from Set-Cookie; default 7 days."""
    try:
        from email.utils import parsedate_to_datetime
        for part in (set_cookie or "").split(";"):
            part = part.strip()
            if part.lower().startswith("expires="):
                dt = parsedate_to_datetime(part.split("=", 1)[1])
                ts = dt.timestamp()
                if ts > now:
                    return ts
    except Exception:
        pass
    return now + DEFAULT_TTL


def _http_attempt(seed: str) -> Dict[str, Any]:
    url = "%s?ms_appid=%s&msToken=%s" % (REPORT_URL, MS_APPID, quote(seed))
    headers = {
        "Content-Type": "text/plain;charset=UTF-8",
        "Origin": "https://www.douyin.com",
        "Referer": "https://www.douyin.com/",
        "User-Agent": UA,
        "Accept": "*/*",
    }
    try:
        with httpx.Client(timeout=15.0, trust_env=False) as client:
            r = client.post(url, content=_body_template(), headers=headers)
        token = r.headers.get("x-ms-token") or ""
        if not token:
            # fall back to Set-Cookie msToken=...
            for part in (r.headers.get("set-cookie") or "").split(";"):
                part = part.strip()
                if part.startswith("msToken="):
                    token = part.split("=", 1)[1]
                    break
        if not token:
            return {"token": None,
                    "error": "HTTP %s 无 x-ms-token (body=%r)"
                             % (r.status_code, r.text[:120])}
        now = time.time()
        expires = _parse_expiry(r.headers.get("set-cookie") or "", now)
        return {"token": token, "expires_at": expires,
                "http_status": r.status_code,
                "response_body": r.text[:120],
                "error": None}
    except Exception as exc:                                # noqa: BLE001
        return {"token": None, "error": "HTTP 异常 %s: %s"
                                       % (type(exc).__name__, exc)}


def _from_http(seed: str) -> Dict[str, Any]:
    """HTTP 重放两段式: 轮换种子优先, 非 184 时回退抓包种子再试一次。

    服务端按 strData 质量 (体新旧) 定家族长度; 种子须足够好才给 184。
    本回把「上代轮换出的 184 token 作为下代种子」也纳入契约:

      ``cache/账号 token 种子`` → 184   ✓ 理想 (自续链路)
      同上但只得短家族/失败    → 再用 ``DEFAULT_SEED`` (2026-10-15 真 PC 抓包种子) 试一次
    两段结果都记录在 ``family_attempts``, 全过程可审计, 绝不伪造。
    """
    res = _http_attempt(seed)
    seed_kind = "captured_default" if seed == DEFAULT_SEED else "rotating"
    attempts: List[Dict[str, Any]] = []
    tok = res.get("token")
    attempts.append({"seed": seed_kind,
                     "token_len": len(tok) if tok else 0,
                     **({"error": str(res["error"])[:160]}
                        if res.get("error") else {})})
    if tok and len(tok) == 184:
        res["seed_used"] = seed
        res["family_attempts"] = attempts
        res["notes"] = "184 家族直接命中 (seed=%s)" % seed_kind
        return res
    if seed != DEFAULT_SEED:                      # 首种子失手 → 回退抓包种子
        res2 = _http_attempt(DEFAULT_SEED)
        tok2 = res2.get("token")
        attempts.append({"seed": "captured_default",
                         "token_len": len(tok2) if tok2 else 0,
                         **({"error": str(res2["error"])[:160]}
                            if res2.get("error") else {})})
        if tok2 and len(tok2) == 184:
            return {"token": tok2,
                    "expires_at": res2.get("expires_at"),
                    "http_status": res2.get("http_status"),
                    "seed_used": DEFAULT_SEED,
                    "family_attempts": attempts,
                    "notes": "轮换种子仅得 %d 家族 → 回退抓包种子得 184"
                             % (len(tok) if tok else 0),
                    "error": None}
        if tok2 and not tok:                      # 兜底至少拿回一个 token
            res = {**res2, "seed_used": DEFAULT_SEED,
                   "family_attempts": attempts,
                   "notes": "两轮种子均非 184 (len=%d), 抓包体或面临风控淘汰"
                            % len(tok2)}
            return res
    if res.get("token"):
        res["seed_used"] = seed
        res["notes"] = ("得到非 184 家族 token (len=%d), 体可能面临风控淘汰"
                        % len(res["token"]))
    res["family_attempts"] = attempts
    return res


def _node_bin() -> Optional[str]:
    found = shutil.which("node")
    if found:
        return found
    for cand in (os.path.expanduser(r"~\.openagents\nodejs\node.exe"),
                 r"C:\Program Files\nodejs\node.exe"):
        if os.path.exists(cand):
            return cand
    return None


def _from_node(seed: str) -> Dict[str, Any]:
    global _NODE_COOLDOWN_UNTIL, _NODE_LAST_ERROR, _NODE_LAST_ATTEMPT
    now = time.time()
    if now < _NODE_COOLDOWN_UNTIL:
        return {"token": None, "error": "Node 路径冷却中: %s"
                                       % (_NODE_LAST_ERROR or "上次失败")}
    node = _node_bin()
    if not node:
        return {"token": None, "error": "未找到 node 可执行文件"}
    if not os.path.exists(NODE_SCRIPT):
        return {"token": None, "error": "缺少脚本 %s" % NODE_SCRIPT}
    _NODE_LAST_ATTEMPT = time.time()
    try:
        proc = subprocess.run(
            [node, NODE_SCRIPT, seed], capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=30,
            cwd=ROOT)
        lines = [ln for ln in (proc.stdout or "").splitlines() if ln.strip()]
        payload = {}
        if lines:
            try:
                payload = json.loads(lines[-1])
            except Exception:
                payload = {}
        token = payload.get("token") or ""
        if token:
            _NODE_LAST_ERROR = None
            _NODE_COOLDOWN_UNTIL = 0.0
            return {"token": token,
                    "expires_at": time.time() + DEFAULT_TTL,
                    "node_request": payload.get("request"),
                    "error": None}
        err = payload.get("error") or (proc.stderr or "")[-300:] or \
            "Node 未返回 token"
        if not payload.get("error") and proc.stderr:
            # 脚本异常时 stdout 无 JSON 行, stderr 才有线索 — 保留尾部供诊断
            err = "Node stderr: %s" % (proc.stderr or "")[-200:]
        _NODE_LAST_ERROR = str(err)[:300]
        _NODE_COOLDOWN_UNTIL = time.time() + 600
        return {"token": None, "error": "Node: %s" % _NODE_LAST_ERROR}
    except subprocess.TimeoutExpired:
        _NODE_LAST_ERROR = "Node 超时 30s (webmssdk 模块钟摆定时器无法退出)"
        _NODE_COOLDOWN_UNTIL = time.time() + 600
        return {"token": None, "error": "Node: %s" % _NODE_LAST_ERROR}
    except Exception as exc:                                # noqa: BLE001
        _NODE_LAST_ERROR = "%s: %s" % (type(exc).__name__, exc)
        _NODE_COOLDOWN_UNTIL = time.time() + 600
        return {"token": None, "error": "Node 异常: %s" % _NODE_LAST_ERROR}


def get_ms_token(force: bool = False) -> Dict[str, Any]:
    """Return ``{"token","source","expires_at","error"}``.

    source is one of ``cache|node|http|none``.  Cache is reused while
    ``expires_at`` is more than 60 s away.  On expiry the Node webmssdk path
    is tried first, then the mssdk HTTP replay path.
    """
    cache = _load_cache()
    now = time.time()
    token = cache.get("token")
    expires = cache.get("expires_at")
    if (not force and isinstance(token, str) and len(token) >= 100
            and isinstance(expires, (int, float)) and expires > now + 60):
        return {"token": token, "source": "cache",
                "expires_at": float(expires), "error": None}

    seed = _seed_token()
    errors = []

    node_res = _from_node(seed)
    if node_res.get("token"):
        tok = node_res["token"]
        exp = float(node_res.get("expires_at") or (now + DEFAULT_TTL))
        _save_cache(tok, "node", exp, seed)
        return {"token": tok, "source": "node", "expires_at": exp,
                "error": None}
    errors.append(node_res.get("error") or "node 无结果")

    http_res = _from_http(seed)
    if http_res.get("token"):
        tok = http_res["token"]
        exp = float(http_res.get("expires_at") or (now + DEFAULT_TTL))
        _save_cache(tok, "http", exp,
                    http_res.get("seed_used") or seed,
                    notes=http_res.get("notes"))
        return {"token": tok, "source": "http", "expires_at": exp,
                "error": None, "notes": http_res.get("notes")}
    errors.append(http_res.get("error") or "http 无结果")

    return {"token": None, "source": "none", "expires_at": None,
            "error": "; ".join(errors)}


# ------------------------------------------------------------- 自动轮换守护
# 设计 (2026-10-20, MS_TOKEN_ALGO.md §8):
#   * 常驻 asyncio 任务, 由 console/run.py 在 app startup 挂载 (api.py 不动);
#   * cache 剩余 < REFRESH_MARGIN (8h) 或无缓存 → get_ms_token(force=True);
#   * 失败退避 30min → 2h (指数), 成功归零; 结果写审计事件
#     ``mstoken.auto_refresh`` (只掩码长度/来源, 永不落 token 明文, 并当场 flush);
#   * 状态经 status()["auto_refresher"] 下发 (任务 15 端点零改动自动展示)。
# 演练口径: DY_MSTOKEN_MARGIN_H 可临时放大 margin 强制守护立刻轮换一次
# (回归/验收用, 正式运行不要设, 缺省固定 8h)。
def _margin_seconds() -> float:
    v = os.environ.get("DY_MSTOKEN_MARGIN_H", "").strip()
    if v:
        try:
            h = float(v)
            if h >= 0:
                return h * 3600.0
        except ValueError:
            pass
    return 8 * 3600.0


REFRESH_MARGIN = _margin_seconds()
RETRY_FIRST = 30 * 60.0
RETRY_CAP = 2 * 3600.0
REFRESH_AUDIT_TOPIC = "mstoken.auto_refresh"

_REF_TASK: Optional["asyncio.Task"] = None
_REF_LOCK: Optional[asyncio.Lock] = None
_REF_STATE: Dict[str, Any] = {
    "enabled": False,
    "started_at": None,
    "next_run_at": None,
    "last_run_at": None,
    "last_ok": None,
    "attempts": 0,
    "consecutive_fail": 0,
    "last_error": None,
    "in_flight": False,
    "audit_error": None,
}


def _refresher_state() -> Dict[str, Any]:
    now = time.time()
    nxt = _REF_STATE.get("next_run_at")
    return {
        "enabled": bool(_REF_STATE.get("enabled")),
        "task_alive": bool(_REF_TASK is not None and not _REF_TASK.done()),
        "in_flight": bool(_REF_STATE.get("in_flight")),
        "next_run_at": nxt,
        "next_run_in": (float(nxt) - now) if nxt else None,
        "last_run_at": _REF_STATE.get("last_run_at"),
        "last_ok": _REF_STATE.get("last_ok"),
        "attempts": int(_REF_STATE.get("attempts") or 0),
        "consecutive_fail": int(_REF_STATE.get("consecutive_fail") or 0),
        "last_error": _REF_STATE.get("last_error"),
        "audit_error": _REF_STATE.get("audit_error"),
        "started_at": _REF_STATE.get("started_at"),
        "margin_seconds": REFRESH_MARGIN,
        "retry_first": RETRY_FIRST,
        "retry_cap": RETRY_CAP,
    }


async def _ref_audit(ok: bool, note: Dict[str, Any]) -> None:
    """审计事件: 白名单字段, 永不携带 token 明文。"""
    payload: Dict[str, Any] = {"ok": bool(ok)}
    for k in ("source", "token_len", "expires_at", "next_run_at",
              "consecutive_fail", "error", "notes"):
        v = note.get(k)
        if v is not None:
            payload[k] = v
    try:
        from .store import get_store
        store = get_store()
        await store.log_event(REFRESH_AUDIT_TOPIC, payload, source="mstoken")
        await store.flush()          # 轮换审计必须当场落盘 (一次/轮换, 不热路径)
        _REF_STATE["audit_error"] = None
    except Exception as exc:                                # noqa: BLE001
        _REF_STATE["audit_error"] = "%s: %s" % (type(exc).__name__,
                                                str(exc)[:160])


async def _refresher_loop() -> None:
    global _REF_LOCK
    while True:
        try:
            now = time.time()
            cache = _load_cache()
            exp = cache.get("expires_at")
            due = (float(exp) - REFRESH_MARGIN) \
                if isinstance(exp, (int, float)) else now
            if due > now:
                _REF_STATE["next_run_at"] = due
                _REF_STATE["in_flight"] = False
                await asyncio.sleep(min(due - now, 600.0))
                continue
            # 到期 / 无缓存: 立刻轮换 (一个进程同时只跑一次)
            if _REF_LOCK is None:
                _REF_LOCK = asyncio.Lock()
            if _REF_LOCK.locked():          # 并发轮换已在跑, 让路后再查
                _REF_STATE["next_run_at"] = now + 60.0
                await asyncio.sleep(60.0)
                continue
            async with _REF_LOCK:
                _REF_STATE["in_flight"] = True
                _REF_STATE["next_run_at"] = None
                _REF_STATE["attempts"] = int(
                    _REF_STATE.get("attempts") or 0) + 1
                res = await asyncio.to_thread(get_ms_token, True)
                _REF_STATE["last_run_at"] = time.time()
                ok = bool(res.get("token"))
                _REF_STATE["last_ok"] = ok
                _REF_STATE["in_flight"] = False
                if ok:
                    _REF_STATE["consecutive_fail"] = 0
                    _REF_STATE["last_error"] = None
                    new_exp = res.get("expires_at")
                    await _ref_audit(True, {
                        "source": res.get("source"),
                        "token_len": len(res.get("token") or ""),
                        "expires_at": float(new_exp) if new_exp else None,
                        "notes": res.get("notes"),
                    })
                    # 防抖: margin 配置异常 (≥剩余寿命) 时至少隔一句再铸下一枚
                    await asyncio.sleep(1.0)
                else:
                    fails = int(_REF_STATE.get("consecutive_fail") or 0) + 1
                    _REF_STATE["consecutive_fail"] = fails
                    err = str(res.get("error") or "未知错误")[:300]
                    _REF_STATE["last_error"] = err
                    await _ref_audit(False, {"error": err,
                                             "consecutive_fail": fails})
                    delay = min(RETRY_FIRST * (2 ** (fails - 1)), RETRY_CAP)
                    _REF_STATE["next_run_at"] = time.time() + delay
                    await asyncio.sleep(delay)
        except asyncio.CancelledError:
            raise
        except Exception as exc:                            # noqa: BLE001
            _REF_STATE["last_error"] = "refresher: %s: %s" % (
                type(exc).__name__, str(exc)[:200])
            await asyncio.sleep(RETRY_FIRST)


def start_auto_refresher() -> bool:
    """在当前事件循环挂常驻守护任务 (幂等)。返回是否新启动。"""
    global _REF_TASK, _REF_LOCK
    if _REF_TASK is not None and not _REF_TASK.done():
        _REF_STATE["enabled"] = True
        return False
    if _REF_LOCK is None:
        _REF_LOCK = asyncio.Lock()
    _REF_TASK = asyncio.get_running_loop().create_task(_refresher_loop())
    _REF_STATE["enabled"] = True
    _REF_STATE["started_at"] = time.time()
    return True


async def stop_auto_refresher() -> None:
    """取消守护任务 (幂等, 供 app shutdown 调用)。"""
    global _REF_TASK
    task = _REF_TASK
    _REF_TASK = None
    _REF_STATE["enabled"] = False
    if task is None or task.done():
        return
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass
    except Exception:                                       # noqa: BLE001
        pass


def cache_token() -> Optional[str]:
    """只读缓存里的 token, **绝不联网**。

    供 accounts.AccountClient 在账号自身没有 msToken 时做运行期回退
    (不写回账号库 —— 那会重演"全局物料注入所有账号"的旧 bug)。
    未过期 (剩 > 60s) 且长度 >= 100 才返回; 缺失/过期返回 None。
    """
    cache = _load_cache()
    tok = cache.get("token")
    exp = cache.get("expires_at")
    if (isinstance(tok, str) and len(tok) >= 100
            and isinstance(exp, (int, float)) and float(exp) > time.time() + 60):
        return tok
    return None


def status() -> Dict[str, Any]:
    """Diagnostics: cache presence, seed length, last Node error."""
    cache = _load_cache()
    tok = cache.get("token") or ""
    now = time.time()
    return {
        "cache_path": CACHE_PATH,
        "cached": bool(tok),
        "token_len": len(tok),
        "obtained_at": cache.get("obtained_at"),
        "source": cache.get("source"),
        "expires_at": cache.get("expires_at"),
        "expires_in": (float(cache.get("expires_at") or 0) - time.time())
        if cache.get("expires_at") else None,
        "node_available": bool(_node_bin()),
        "node_script": NODE_SCRIPT,
        "node_last_attempt": _NODE_LAST_ATTEMPT or None,
        "node_last_attempt_ago": (now - _NODE_LAST_ATTEMPT)
        if _NODE_LAST_ATTEMPT else None,
        "node_cooldown_until": _NODE_COOLDOWN_UNTIL or None,
        "node_last_error": _NODE_LAST_ERROR,
        "body_template": BODY_PATH,
        "algo_doc": os.path.join(os.path.dirname(CACHE_PATH), "..",
                                 "_work", "agent_notes", "MS_TOKEN_ALGO.md"),
        "auto_refresher": _refresher_state(),
    }
