# -*- coding: utf-8 -*-
"""DeepSeek Web → LLMRouter 的异步适配器。

职责
----
* 把同步的 ``DeepSeekClient``（curl_cffi）放到专用线程池执行，事件循环不被阻塞；
* 每个 credential 维护一个小客户端池（默认 2 个），同账号请求可并发但受池大小限制；
* 每个 ``(provider, user_key)`` 串行，保证多轮会话的 ``parent_message_id`` 不错乱；
* 复用上游 ``chat_session_id``：**一个用户只保留一条对话**；一次性调用（无
  user_key）用完即删，避免账号历史膨胀；
* 统一错误分类（rate_limit / auth / server / timeout / network / bad_request），
  交给 LLMRouter 做换 key / 换模型 / 熔断；
* 记录 token 用量（DeepSeek 网页端只上报总量，按 70/30 估算输入输出）。
"""
from __future__ import annotations

import asyncio
import hashlib
import re
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, List, Optional, Tuple

from . import sessions
from .client import DeepSeekClient, DeepSeekError, StreamResp
from .sse import extract_text_and_reasoning, extract_total_tokens

# 与 llm_router 的错误分类保持一致（避免循环 import，这里只存字符串）。
OK = "ok"
RATE_LIMIT = "rate_limit"
AUTH = "auth"
QUOTA = "quota"
SERVER = "server"
TIMEOUT = "timeout"
NETWORK = "network"
BAD_REQUEST = "bad_request"
CONTENT = "content"

SESSION_INVALID = "session_invalid"


class DeepSeekWebError(Exception):
    """适配器层错误；``kind`` 供 router 直接使用。"""

    def __init__(self, message: str, kind: str = NETWORK,
                 status: Optional[int] = None, retryable: bool = True,
                 detail: Optional[Dict[str, Any]] = None):
        super().__init__(message)
        self.kind = kind
        self.status = status
        self.retryable = retryable
        self.detail = detail or {}

    def to_dict(self) -> Dict[str, Any]:
        return {"error": str(self), "kind": self.kind,
                "status": self.status, "detail": self.detail}


def map_model_type(name: str) -> str:
    """把 OpenAI 风格的模型名映射到 DeepSeek 网页端 model_type。"""
    n = (name or "").strip().lower()
    if n in ("expert", "deepseek-reasoner", "deepseek-r1", "r1", "reasoner"):
        return "expert"
    if n in ("vision", "deepseek-vision", "vl", "deepseek-vl"):
        return "vision"
    if n in ("default", "deepseek-chat", "chat", "deepseek-v3", "v3"):
        return "default"
    # 未知名称交给上游，上游会返回明确错误
    return n or "default"


def _classify_exc(exc: BaseException) -> Tuple[str, bool]:
    """返回 (kind, retryable)。"""
    if isinstance(exc, DeepSeekWebError):
        return exc.kind, exc.retryable
    if isinstance(exc, DeepSeekError):
        et = (exc.error_type or "").lower()
        status = int(exc.status or 0)
        msg = str(exc).lower()
        if et == "rate_limited" or status == 429 or "rate_limit" in msg:
            return RATE_LIMIT, True
        if et == "invalid_token" or status == 401:
            return AUTH, False
        if et == "banned" or status == 403:
            return AUTH, False
        if et == "session_invalid" or "session" in msg and (
                "invalid" in msg or "expired" in msg):
            return SESSION_INVALID, True
        if status == 402 or "quota" in msg or "额度" in msg:
            return QUOTA, False
        if status >= 500:
            return SERVER, True
        if 400 <= status < 500:
            if "sensitive" in msg or "content" in msg or "risk" in msg or "审核" in msg:
                return CONTENT, False
            return BAD_REQUEST, False
        if "timeout" in msg or "timed out" in msg:
            return TIMEOUT, True
        return NETWORK, True
    if isinstance(exc, asyncio.TimeoutError):
        return TIMEOUT, True
    msg = str(exc).lower()
    if "timeout" in msg or "timed out" in msg:
        return TIMEOUT, True
    if "ssl" in msg or "connection" in msg or "curl" in msg:
        return NETWORK, True
    return NETWORK, True


def _sha(text: str) -> str:
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()[:24]


def _system_signature(messages: List[Dict[str, str]]) -> str:
    sys = "\n".join(str(m.get("content") or "") for m in messages or []
                    if str(m.get("role") or "") == "system")
    return _sha(sys)


def _user_texts(messages: List[Dict[str, str]]) -> List[str]:
    return [str(m.get("content") or "") for m in messages or []
            if str(m.get("role") or "") == "user"]


def _flatten(messages: List[Dict[str, str]], limit: int = 24000) -> str:
    """把 system/user/assistant 消息拼成网页端可接受的单条 prompt。"""
    parts: List[str] = []
    for m in messages or []:
        role = str(m.get("role") or "")
        content = str(m.get("content") or "").strip()
        if not content:
            continue
        if role == "system":
            parts.append("【系统设定】\n" + content)
        elif role == "assistant":
            parts.append("【助手】\n" + content)
        else:
            parts.append("【用户】\n" + content)
    text = "\n\n".join(parts)
    return text[-limit:]


def _extract_message_id(sse_text: str) -> Optional[int]:
    for pat in (r'"response_message_id"\s*:\s*(\d+)',
                r'"message_id"\s*:\s*(\d+)'):
        m = re.search(pat, sse_text or "")
        if m:
            try:
                return int(m.group(1))
            except ValueError:
                continue
    return None


class _Pool:
    """同一 credential 的小客户端池（每个客户端独立连接/PoW 缓存）。"""

    def __init__(self, token: str, size: int, timeout: float):
        self.token_hash = _sha(token)
        self.clients: List[DeepSeekClient] = [
            DeepSeekClient(token=token, timeout=timeout) for _ in range(max(1, size))
        ]
        self.q: asyncio.Queue = asyncio.Queue()
        for c in self.clients:
            self.q.put_nowait(c)
        self.size = max(1, size)

    def close(self) -> None:
        for c in self.clients:
            try:
                c.close()
            except Exception:
                pass


class DeepSeekWebAdapter:
    def __init__(self, registry: Any, store: Any,
                 settings_get: Optional[Any] = None,
                 pool_size: int = 2, timeout: float = 180.0):
        self.reg = registry
        self.store = store
        self._settings_get = settings_get or (lambda *a, **k: None)
        self.pool_size = max(1, int(pool_size))
        self.timeout = float(timeout)
        self._pools: Dict[str, _Pool] = {}
        self._pool_guard = threading.Lock()
        self._user_locks: Dict[str, asyncio.Lock] = {}
        self._user_locks_guard = threading.Lock()
        self._executor = ThreadPoolExecutor(
            max_workers=max(4, self.pool_size * 4),
            thread_name_prefix="ds-web")
        self.stats = {"calls": 0, "ok": 0, "failed": 0, "resets": 0,
                      "oneshot": 0, "tokens": 0}
        try:
            sessions.ensure_schema(store)
        except Exception:
            pass

    # ------------------------------------------------------------ 生命周期
    def close(self) -> None:
        with self._pool_guard:
            for p in self._pools.values():
                p.close()
            self._pools.clear()
        try:
            self._executor.shutdown(wait=False, cancel_futures=True)
        except Exception:
            pass

    def _cfg(self, key: str, default: Any = None) -> Any:
        try:
            v = self._settings_get(key)
            return default if v is None else v
        except Exception:
            return default

    # ------------------------------------------------------------ 客户端池
    def _get_pool(self, credential_id: str, token: str) -> _Pool:
        token = (token or "").strip()
        if not token:
            raise DeepSeekWebError("DeepSeek token 为空", AUTH, 401,
                                   retryable=False)
        th = _sha(token)
        with self._pool_guard:
            p = self._pools.get(credential_id)
            if p is not None and p.token_hash == th:
                return p
            if p is not None:
                p.close()
            size = int(self._cfg("ai.deepseek_pool_size", self.pool_size) or self.pool_size)
            timeout = float(self._cfg("ai.deepseek_timeout_s", self.timeout) or self.timeout)
            try:
                p = _Pool(token, size, timeout)
            except Exception as exc:                       # noqa: BLE001
                raise DeepSeekWebError(
                    "DeepSeek 客户端初始化失败: %s: %s"
                    % (type(exc).__name__, exc), NETWORK, retryable=False)
            self._pools[credential_id] = p
            return p

    async def _acquire(self, pool: _Pool) -> DeepSeekClient:
        return await pool.q.get()

    def _release(self, pool: _Pool, client: DeepSeekClient) -> None:
        try:
            pool.q.put_nowait(client)
        except Exception:
            pass

    def _lock_for(self, provider_id: str, user_key: str) -> asyncio.Lock:
        key = "%s:%s" % (provider_id, user_key)
        with self._user_locks_guard:
            lk = self._user_locks.get(key)
            if lk is None:
                if len(self._user_locks) > 2048:
                    self._user_locks.clear()
                lk = asyncio.Lock()
                self._user_locks[key] = lk
            return lk

    # ------------------------------------------------------------ 线程池
    async def _run(self, fn, *args, **kwargs):
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(
            self._executor, lambda: fn(*args, **kwargs))

    # ------------------------------------------------------------ 主调用
    async def chat(self, provider: Dict[str, Any], credential_id: str,
                   token: str, model_name: str,
                   messages: List[Dict[str, str]],
                   max_tokens: Optional[int] = None,
                   temperature: Optional[float] = None,
                   user_key: Optional[str] = None,
                   options: Optional[Dict[str, Any]] = None
                   ) -> Dict[str, Any]:
        """调用 DeepSeek 网页端，返回与 LLMRouter 兼容的结果字典。"""
        pid = str(provider.get("id") or provider.get("provider_id") or "")
        opts = options or {}
        model_type = map_model_type(model_name)
        thinking = bool(opts.get("thinking", True))
        search = bool(opts.get("search", True))
        if model_type == "expert":
            search = False          # 官方专家模式不支持联网搜索
        if model_type == "vision":
            search = False
        persist = bool((user_key or "").strip())
        uk = (user_key or "").strip() or ("oneshot:" + uuid.uuid4().hex[:16])
        texts = _user_texts(messages)
        last = (texts[-1] if texts else "").strip()
        if not last:
            raise DeepSeekWebError("DeepSeek 调用缺少 user 消息", BAD_REQUEST,
                                   retryable=False)
        system_sig = _system_signature(messages)
        last_sig = _sha(last)
        lock = self._lock_for(pid, uk)
        self.stats["calls"] += 1
        t0 = time.perf_counter()
        async with lock:
            pool = self._get_pool(credential_id, token)
            client = await self._acquire(pool)
            try:
                row = sessions.get(self.store, pid, uk) if persist else None
                prior_sig = _sha(texts[-2]) if len(texts) >= 2 else ""
                reuse = self._can_reuse(row, credential_id, system_sig,
                                        prior_sig, len(texts))
                chat_sid = ""
                parent = None
                sent_count = 1
                prompt = ""
                if reuse and row:
                    chat_sid = str(row["chat_session_id"])
                    parent = row.get("last_message_id")
                    sent_count = int(row.get("sent_user_count") or 0) + 1
                    prompt = last
                else:
                    # 换号 / 改人设 / 编辑历史 / 新用户 -> 重建上游会话
                    if row and row.get("chat_session_id"):
                        old_sid = str(row["chat_session_id"])
                        old_cred = str(row.get("credential_id") or "")
                        if old_cred and old_cred != credential_id:
                            # 旧会话属于另一个账号，当前 client 删不了，交给后台清理
                            pass
                        else:
                            try:
                                await self._run(client.delete_session, old_sid)
                            except Exception:
                                pass
                    try:
                        chat_sid = await self._run(client.create_session)
                    except Exception as exc:               # noqa: BLE001
                        kind, retry = _classify_exc(exc)
                        raise DeepSeekWebError(
                            "创建 DeepSeek 会话失败: %s" % exc, kind,
                            getattr(exc, "status", None), retry) from exc
                    prompt = _flatten(messages)
                    parent = None
                    sent_count = 1
                    if row:
                        self.stats["resets"] += 1

                try:
                    sse_text, msg_id, chat_sid = await self._complete(
                        client, chat_sid, prompt, model_type, thinking, search,
                        parent, retry_on_session=True)
                except DeepSeekWebError as exc:
                    if exc.kind != SESSION_INVALID or not reuse:
                        raise
                    # 上游会话过期：新建会话，用完整历史重放，避免丢上下文
                    chat_sid = await self._run(client.create_session)
                    prompt = _flatten(messages)
                    parent = None
                    sent_count = 1
                    self.stats["resets"] += 1
                    sse_text, msg_id, chat_sid = await self._complete(
                        client, chat_sid, prompt, model_type, thinking, search,
                        None, retry_on_session=False)
                content, reasoning = extract_text_and_reasoning(sse_text)
                total = extract_total_tokens(sse_text)
                # 网页端只上报总 token；按 70/30 估算输入/输出，仅用于统计展示。
                pt = int(total * 0.7) if total else max(1, len(prompt) // 2)
                ct = max(0, total - pt) if total else max(1, len(content) // 2)
                if persist:
                    await sessions.save(
                        self.store, pid, uk, credential_id, chat_sid,
                        msg_id, sent_count, last_sig, system_sig,
                        title=last[:60], model=model_type)
                else:
                    self.stats["oneshot"] += 1
                    asyncio.create_task(self._cleanup_oneshot(chat_sid, token))
                self.stats["ok"] += 1
                self.stats["tokens"] += pt + ct
                return {
                    "ok": True,
                    "content": content,
                    "reasoning_content": reasoning,
                    "model_name": model_name,
                    "model_type": model_type,
                    "provider_id": pid,
                    "credential_id": credential_id,
                    "chat_session_id": chat_sid,
                    "message_id": msg_id,
                    "prompt_tokens": pt,
                    "completion_tokens": ct,
                    "total_tokens": pt + ct,
                    "latency_ms": round((time.perf_counter() - t0) * 1000, 1),
                    "http_status": 200,
                    "turns": sent_count,
                }
            except DeepSeekWebError:
                self.stats["failed"] += 1
                raise
            except Exception as exc:                       # noqa: BLE001
                self.stats["failed"] += 1
                kind, retry = _classify_exc(exc)
                raise DeepSeekWebError(
                    "DeepSeek 调用失败: %s: %s" % (type(exc).__name__, exc),
                    kind, getattr(exc, "status", None), retry) from exc
            finally:
                self._release(pool, client)

    @staticmethod
    def _can_reuse(row: Optional[Dict[str, Any]], credential_id: str,
                   system_sig: str, prior_sig: str, n_users: int) -> bool:
        if not row or not row.get("chat_session_id"):
            return False
        if str(row.get("credential_id") or "") != str(credential_id):
            return False
        if str(row.get("system_sig") or "") != system_sig:
            return False
        try:
            sent = int(row.get("sent_user_count") or 0)
        except Exception:
            return False
        # 调用方传完整历史：user 消息数应比已发送轮数多 1；
        # 且上一条 user 必须与上次真正发送给上游的 user 一致（防止编辑历史后串上下文）。
        if n_users != sent + 1:
            return False
        if prior_sig and str(row.get("history_sig") or "") != prior_sig:
            return False
        return True

    async def _complete(self, client: DeepSeekClient, chat_sid: str,
                        prompt: str, model_type: str, thinking: bool,
                        search: bool, parent: Optional[int],
                        retry_on_session: bool = True
                        ) -> Tuple[str, Optional[int], str]:
        """执行 completion 并读完整条 SSE；session 失效时重建重试一次。

        返回 ``(sse_text, message_id, chat_session_id)``。重建时用当前 prompt
        继续（调用方在 reuse 场景传入的是单条 user 消息，重建时上游上下文
        会丢失——因此调用方应在捕获 SESSION_INVALID 时改用完整 prompt 重试，
        见 ``chat`` 中的处理）。
        """
        try:
            sse_text = await self._run(
                self._complete_sync, client, chat_sid, prompt, model_type,
                thinking, search, parent)
        except Exception as exc:                           # noqa: BLE001
            kind, _retry = _classify_exc(exc)
            if kind == SESSION_INVALID and retry_on_session:
                raise DeepSeekWebError(
                    "DeepSeek 会话已失效", SESSION_INVALID,
                    getattr(exc, "status", None), True) from exc
            raise
        return sse_text, _extract_message_id(sse_text), chat_sid

    @staticmethod
    def _complete_sync(client: DeepSeekClient, chat_sid: str, prompt: str,
                       model_type: str, thinking: bool, search: bool,
                       parent: Optional[int]) -> str:
        resp: StreamResp = client.completion(
            chat_sid, prompt, model_type=model_type,
            thinking_enabled=thinking, search_enabled=search,
            parent_message_id=parent)
        parts: List[str] = []
        size = 0
        try:
            for chunk in resp.iter_text():
                parts.append(chunk)
                size += len(chunk)
                if size >= 4_000_000:      # 防御性上限（正常回答远小于此）
                    break
        finally:
            try:
                resp.close()
            except Exception:
                pass
        return "".join(parts)

    async def _cleanup_oneshot(self, chat_sid: str, token: str) -> None:
        """一次性会话用完即删（失败忽略，后续 prune 兜底）。

        不复用池里的 client：调用方 finally 已把它归还，复用会并发冲突。
        单独建一个轻量 client 删除即可（无网络握手成本）。
        """
        client = None
        try:
            await asyncio.sleep(0.2)
            timeout = float(self._cfg("ai.deepseek_timeout_s", self.timeout)
                            or self.timeout)
            client = DeepSeekClient(token=token, timeout=min(timeout, 30.0))
            await self._run(client.delete_session, chat_sid)
        except Exception:
            pass
        finally:
            if client is not None:
                try:
                    client.close()
                except Exception:
                    pass

    # ------------------------------------------------------------ 测活/模型
    async def probe(self, credential_id: str, token: str) -> Dict[str, Any]:
        pool = self._get_pool(credential_id, token)
        client = await self._acquire(pool)
        t0 = time.perf_counter()
        try:
            models = await self._run(client.fetch_models)
            return {"ok": True, "models": models,
                    "latency_ms": round((time.perf_counter() - t0) * 1000, 1),
                    "kind": OK}
        except Exception as exc:                           # noqa: BLE001
            kind, retry = _classify_exc(exc)
            return {"ok": False, "kind": kind, "retryable": retry,
                    "error": "%s: %s" % (type(exc).__name__, exc),
                    "latency_ms": round((time.perf_counter() - t0) * 1000, 1)}
        finally:
            self._release(pool, client)

    async def list_models(self, credential_id: str, token: str) -> List[Dict[str, Any]]:
        r = await self.probe(credential_id, token)
        return r.get("models") or []

    # ------------------------------------------------------------ 会话管理
    async def delete_session(self, provider_id: str, user_key: str,
                             token: Optional[str] = None,
                             credential_id: Optional[str] = None) -> bool:
        row = sessions.get(self.store, provider_id, user_key)
        cid = credential_id or (str(row.get("credential_id") or "")
                                if row else "")
        if row and row.get("chat_session_id") and not token and cid:
            try:
                token = self.reg.reveal_credential(cid)
            except Exception:
                token = ""
        if row and row.get("chat_session_id") and token:
            try:
                pool = self._get_pool(cid, token)
                client = await self._acquire(pool)
                try:
                    await self._run(client.delete_session,
                                    str(row["chat_session_id"]))
                finally:
                    self._release(pool, client)
            except Exception:
                pass
        await sessions.delete(self.store, provider_id, user_key)
        return bool(row)

    async def reset_user(self, provider_id: str, user_key: str,
                         token: Optional[str] = None,
                         credential_id: Optional[str] = None) -> bool:
        """用户点「新对话」：删上游会话 + 删本地行，下轮自动重建。"""
        return await self.delete_session(provider_id, user_key, token, credential_id)

    async def prune(self, max_rows: int = 500, ttl_days: float = 30.0
                    ) -> Dict[str, Any]:
        removed = await sessions.prune(self.store, max_rows, ttl_days)
        deleted = 0
        for r in removed:
            cid = str(r.get("credential_id") or "")
            token = ""
            try:
                token = self.reg.reveal_credential(cid) if cid else ""
            except Exception:
                token = ""
            if token and r.get("chat_session_id"):
                try:
                    pool = self._get_pool(cid, token)
                    client = await self._acquire(pool)
                    try:
                        await self._run(client.delete_session,
                                        str(r["chat_session_id"]))
                        deleted += 1
                    finally:
                        self._release(pool, client)
                except Exception:
                    pass
        return {"rows": len(removed), "upstream_deleted": deleted}

    def session_stats(self, provider_id: Optional[str] = None) -> Dict[str, Any]:
        d = sessions.stats(self.store, provider_id)
        d.update({"calls": self.stats["calls"], "ok": self.stats["ok"],
                  "failed": self.stats["failed"], "resets": self.stats["resets"],
                  "oneshot": self.stats["oneshot"], "tokens": self.stats["tokens"]})
        return d


# ====================================================================== 单例
_adapter: Optional[DeepSeekWebAdapter] = None


def get_adapter() -> Optional[DeepSeekWebAdapter]:
    return _adapter


def set_adapter(a: Optional[DeepSeekWebAdapter]) -> None:
    global _adapter
    _adapter = a


def create_adapter(registry: Any, store: Any, settings_get: Any = None
                   ) -> DeepSeekWebAdapter:
    global _adapter
    if _adapter is not None:
        try:
            _adapter.close()
        except Exception:
            pass
    _adapter = DeepSeekWebAdapter(registry, store, settings_get)
    return _adapter
