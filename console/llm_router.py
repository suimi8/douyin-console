# -*- coding: utf-8 -*-
"""LLM 调用引擎: Key 轮询 + 错误分类 + 多模型兜底 + 测活 + 熔断。

调用链
------
``resolve_chain()`` 给出按 priority 排序的可用模型 -> 对每个模型:
  * 从该 provider 的 key 池**轮询**取一个 active key (并发安全)
  * 失败时按 :func:`classify` 决定: 换 key / 换模型 / 直接放弃
  * ``401/403`` 立刻**永久封禁**该 key 并告警
  * provider 连续失败达阈值 -> **熔断**, 后续请求直接跳过 (省时间)

错误分类表 (与评审确认一致)
------------------------------
=============  ===  ======  ==========================================
kind          换key 换模型 key 状态
=============  ===  ======  ==========================================
ok            -     -       active, fail_count=0
rate_limit    是    是      cooldown 60 * 2^fail (上限 30min)
auth          否    是      **revoked 永久封禁 + 立即告警**
quota         否    是      revoked (余额耗尽, 重试无意义)
server        是    是      cooldown 10s
timeout       是    是      cooldown 10s
network       是    是      cooldown 10s
bad_request   否    否      不变 (参数错, 重试无意义)
content       否    否      不变 (**绝不重试**, 否则等于绕过内容安全)
budget        否    否      不变 (本地预算拦截)
=============  ===  ======  ==========================================
"""
from __future__ import annotations

import asyncio
import json
import time
from typing import Any, Dict, List, Optional, Tuple

import httpx

from .cryptobox import redact
from .llm_registry import LLMError, LLMRegistry

OK = "ok"
RATE_LIMIT = "rate_limit"
AUTH = "auth"
QUOTA = "quota"
SERVER = "server"
TIMEOUT = "timeout"
NETWORK = "network"
BAD_REQUEST = "bad_request"
CONTENT = "content"
BUDGET = "budget"

# 永久封禁的类别 (重试/测活都不会自动恢复)
PERMANENT = {AUTH, QUOTA}
# 绝不重试的类别 (换 key 也没意义)
NO_RETRY = {BAD_REQUEST, CONTENT, BUDGET}


class LLMCallError(Exception):
    """所有 LLM 调用失败后的统一异常。"""

    def __init__(self, message: str, kind: str = "unknown", detail=None):
        super().__init__(message)
        self.kind = kind
        self.detail = detail or {}

    def to_dict(self) -> Dict[str, Any]:
        return {"error": str(self), "kind": self.kind, "detail": self.detail}


def classify(status: Optional[int], body: str = "",
             exc: Optional[BaseException] = None) -> str:
    """把 HTTP 状态 / 异常 / 响应体 归类到上面的 kind。"""
    if exc is not None:
        if isinstance(exc, (httpx.TimeoutException, asyncio.TimeoutError, TimeoutError)):
            return TIMEOUT
        return NETWORK
    b = (body or "").lower()
    if status is None:
        return NETWORK
    if status == 200:
        # 200 里也可能被风控成错误体
        if '"code"' in b and '"error"' in b and "choices" not in b:
            if "content" in b or "sensitive" in b or "risk" in b:
                return CONTENT
            if "rate" in b or "limit" in b or "too many" in b:
                return RATE_LIMIT
        return OK
    if status == 429:
        return RATE_LIMIT
    if status in (401, 403):
        return AUTH
    if status == 402:
        return QUOTA
    if status in (408, 504):
        return TIMEOUT
    if status >= 500:
        return SERVER
    if status in (400, 404, 405, 409, 413, 415, 422):
        if "content" in b or "sensitive" in b or "risk" in b or "audit" in b:
            return CONTENT
        return BAD_REQUEST
    return SERVER


_USER_KEY_PREFIXES: Tuple[str, ...] = (
    "web:", "outbound:", "lead:", "comment:", "dm:",
)


def _extract_tenant_id(user_key: Optional[str]) -> str:
    """剥离已知业务前缀（web:/outbound:/lead:/comment:/dm:）后提取租户 ID。"""
    if not user_key:
        return ""
    uk_clean = str(user_key).strip()
    changed = True
    while changed:
        changed = False
        for pfx in _USER_KEY_PREFIXES:
            if uk_clean.startswith(pfx):
                uk_clean = uk_clean[len(pfx):]
                changed = True
                break
    if ":" in uk_clean:
        return uk_clean.split(":", 1)[0]
    return ""


def _model_route_bucket(node: Dict[str, Any]) -> Tuple[str, str]:
    """Return a (provider_id, family) bucket used to diversify fallback chains."""
    pid = str(node.get("provider_id") or "")
    if node.get("kind") != "ai_proxy_hub":
        return (pid, "default")
    name = str(node.get("model_name") or "").strip().lower()
    if name == "auto":
        return (pid, "auto")
    if "/" in name:
        head = name.split("/", 1)[0].strip()
        if head in ("claude", "mistral", "deepseek", "muse"):
            return (pid, head)
    if name.startswith("muse"):
        return (pid, "muse")
    if name.startswith("claude"):
        return (pid, "claude")
    if name in ("default", "expert", "vision", "deepseek-chat", "deepseek-reasoner", "deepseek-r1"):
        return (pid, "deepseek")
    if name.startswith((
        "mistral", "ministral", "magistral", "codestral", "pixtral",
        "devstral", "open-mistral", "open-mixtral", "mixtral",
        "zai-glm", "glm-", "deepseek-v4",
    )):
        return (pid, "mistral")
    if name.startswith("deepseek"):
        return (pid, "deepseek")
    return (pid, name or "other")


def _select_diverse_chain(
    chain: List[Dict[str, Any]],
    cap: int,
    only_model_ids: Optional[List[str]] = None,
) -> List[Dict[str, Any]]:
    """Cap the fallback chain while preferring distinct providers/model families."""
    limit = max(1, int(cap))
    if only_model_ids or len(chain) <= limit:
        return chain[:limit]
    selected: List[Dict[str, Any]] = []
    deferred: List[Dict[str, Any]] = []
    seen_buckets = set()
    for node in chain:
        bucket = _model_route_bucket(node)
        if bucket not in seen_buckets:
            seen_buckets.add(bucket)
            selected.append(node)
            if len(selected) >= limit:
                return selected
        else:
            deferred.append(node)
    if len(selected) < limit:
        selected.extend(deferred[:limit - len(selected)])
    return selected


def timeline_entry(node: Dict[str, Any], cred: Dict[str, Any], idx: int,
                   ms: float, ok: bool, kind: Optional[str] = None
                   ) -> Dict[str, Any]:
    """统一的调用时间线条目（HTTP 与 DeepSeek Web 共用）。"""
    d: Dict[str, Any] = {
        "model": node.get("model_name"),
        "provider": node.get("provider_name"),
        "credential_id": cred.get("id"),
        "credential_masked": cred.get("secret_masked"),
        "http_status": 200 if ok else None,
        "latency_ms": round(ms, 1), "ok": bool(ok), "model_index": idx,
    }
    if kind:
        d["kind"] = kind
    return d


class LLMRouter:
    """封装 registry + 轮询 + 状态机。"""

    def __init__(self, registry: LLMRegistry, client: Optional[httpx.AsyncClient] = None,
                 max_models: int = 3, max_keys_per_model: int = 2,
                 provider_fail_threshold: int = 5,
                 provider_cooldown_s: int = 300,
                 key_cooldown_base_s: int = 60,
                 key_cooldown_max_s: int = 1800,
                 request_timeout_s: int = 120,
                 failover_mode: str = "serial",
                 on_alert=None,
                 settings_get=None):
        self.reg = registry
        self.store = registry.store
        self.http = client
        self._own_client = client is None
        self.max_models = max_models
        self.max_keys_per_model = max_keys_per_model
        self.provider_fail_threshold = provider_fail_threshold
        self.provider_cooldown_s = provider_cooldown_s
        self.key_cooldown_base_s = key_cooldown_base_s
        self.key_cooldown_max_s = key_cooldown_max_s
        self.request_timeout_s = request_timeout_s
        self.failover_mode = failover_mode
        # P2-14: 预算兜底读取器。调用方不传 budget_calls_per_hour 时,
        # Router 自己读 ai.budget_per_hour_calls —— 自动回复/评论 AI/Web
        # 助手/插件 call_llm 不传参也受全局预算约束。None 时回退 store。
        self._settings_get = settings_get
        # 每小时调用预算的进程内滚动窗口（此前未初始化，开启预算就 AttributeError）
        self._call_window: List[float] = []
        self.on_alert = on_alert

        # 每个 provider 一个轮询指针 + 锁 (并发安全, 避免同 key 被并发重复取)
        self._rr: Dict[str, int] = {}
        self._rr_lock = asyncio.Lock()
        self.stats = {"calls": 0, "ok": 0, "failed": 0, "retries": 0,
                      "model_fallback": 0, "key_switch": 0,
                      "breaker_tripped": 0, "budget_blocked": 0}
        # SEC-37 & SEC-38: 进程内原子状态与锁，杜绝并发计数失效
        self._provider_streaks: Dict[str, int] = {}
        self._cred_fails: Dict[str, int] = {}
        self._mark_lock = asyncio.Lock()

    async def ensure_http(self) -> httpx.AsyncClient:
        if self.http is None:
            self.http = httpx.AsyncClient(
                timeout=httpx.Timeout(self.request_timeout_s),
                follow_redirects=False,          # 防跳转绕过 SSRF 过滤
                limits=httpx.Limits(max_connections=32, max_keepalive_connections=16),
                trust_env=False)
        return self.http

    async def close(self) -> None:
        if self.http is not None and self._own_client:
            try:
                await self.http.aclose()
            except Exception:
                pass
            self.http = None

    # ==================================================================== 预算
    def _resolve_budget(self, explicit: int) -> int:
        """P2-14: 计算本次调用的预算上限。

        显式传参 > 注入的 settings_get > store 直读, 全部缺失时 0=不限
        (向后兼容)。这样预算判定内聚在 Router 内部, 不再依赖调用方传参。
        """
        if explicit and int(explicit) > 0:
            return int(explicit)
        if self._settings_get is not None:
            try:
                return int(self._settings_get("ai.budget_per_hour_calls", 0) or 0)
            except Exception:                       # noqa: BLE001
                return 0
        try:
            # settings 表业务键带 cfg. 前缀落库 (见 Settings.load), 直读单行
            # 比每次 Settings.load() 全表合并更轻。
            return int(self.store.get_setting(
                "cfg.ai.budget_per_hour_calls", 0) or 0)
        except Exception:                           # noqa: BLE001
            return 0

    def budget_allows(self, max_calls_per_hour: int) -> bool:
        """每小时调用次数上限 (进程内滚动窗口)。

        重启后计数归零 —— 这是**限流保护**而非计费账本, 可接受。
        真实成本请看 :meth:`LLMRegistry.stats` 的 token 累计。
        """
        if max_calls_per_hour <= 0:
            return True
        now = time.time()
        q = self._call_window
        while q and q[0] <= now - 3600:
            q.pop(0)
        return len(q) < max_calls_per_hour

    def _budget_push(self) -> None:
        self._call_window.append(time.time())

    # ================================================================ 轮询取 key
    async def _pick_key(self, provider_id: str,
                        preferred_user_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
        """轮询取一个可用 key。跳过 cooldown/revoked。"""
        now = time.time()
        cand = [c for c in self.reg.list_credentials(provider_id)
                if c["state"] == "active"
                and not (c["cooldown_until"] and c["cooldown_until"] > now)]
        if not cand:
            return None
        
        # 多租户凭据隔离与亲和性匹配
        if preferred_user_id:
            user_prefix = "[u:" + str(preferred_user_id) + "]"
            user_cand = [c for c in cand if str(c.get("label") or "").startswith(user_prefix)]
            if user_cand:
                cand = user_cand
            elif provider_id == "deepseek_web":
                # 当前租户未绑定自己的网页端账号，绝不跨租户借用他人或管理员账号
                return None
        elif provider_id == "deepseek_web":
            # 未指明租户，只允许使用公共未打标签凭据
            cand = [c for c in cand if not str(c.get("label") or "").startswith("[u:")]
            if not cand:
                return None

        async with self._rr_lock:
            i = self._rr.get(provider_id, 0)
            self._rr[provider_id] = i + 1
        # 权重轮询: 高权重 key 出现次数更多
        pool: List[Dict[str, Any]] = []
        for c in cand:
            pool.extend([c] * max(1, min(int(c["weight"]), 100)))
        return pool[i % len(pool)]

    # ================================================================ 请求构造
    @staticmethod
    def _auth_headers(kind: str, headers: Dict[str, str], secret: str
                      ) -> Dict[str, str]:
        h = {"Content-Type": "application/json", "Accept": "application/json"}
        h.update(headers or {})
        if kind == "anthropic":
            h.setdefault("x-api-key", secret)
            h.setdefault("anthropic-version", "2023-06-01")
        else:
            h["Authorization"] = "Bearer %s" % secret
        return h

    @staticmethod
    def _chat_url(kind: str, base_url: str) -> str:
        b = base_url.rstrip("/")
        if kind == "anthropic":
            return b if b.endswith("/v1/messages") else b + "/v1/messages"
        if kind == "ollama":
            return b + "/api/chat"
        if b.endswith("/chat/completions"):
            return b
        if b.endswith("/v1"):
            return b + "/chat/completions"
        return b + "/v1/chat/completions"

    @staticmethod
    def _models_url(kind: str, base_url: str) -> str:
        b = base_url.rstrip("/")
        if kind == "anthropic":
            return b if b.endswith("/v1/models") else b + "/v1/models"
        if kind == "ollama":
            return b + "/api/tags"
        if b.endswith("/v1"):
            return b + "/models"
        return b + "/v1/models"

    @staticmethod
    def _chat_body(kind: str, model: str, messages: List[Dict[str, str]],
                   max_tokens: int, temperature: float,
                   response_format: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        if kind == "anthropic":
            sys_txt = "\n\n".join(m["content"] for m in messages if m.get("role") == "system")
            msgs = [{"role": m["role"], "content": m["content"]}
                    for m in messages if m.get("role") != "system"]
            body = {"model": model, "max_tokens": max_tokens,
                    "temperature": temperature, "messages": msgs}
            if sys_txt:
                body["system"] = sys_txt
            return body
        if kind == "ollama":
            sys_txt = "\n\n".join(m["content"] for m in messages if m.get("role") == "system")
            msgs = [{"role": m["role"], "content": m["content"]}
                    for m in messages if m.get("role") != "system"]
            body = {"model": model, "messages": msgs, "stream": False,
                    "options": {"temperature": temperature, "num_predict": max_tokens}}
            if sys_txt:
                body["system"] = sys_txt
            if response_format and response_format.get("type") == "json_object":
                body["format"] = "json"
            return body
        body = {"model": model, "messages": messages, "stream": False,
                "max_tokens": max_tokens, "temperature": temperature}
        if response_format:
            body["response_format"] = response_format
        return body

    @staticmethod
    def _parse(kind: str, data: Dict[str, Any]) -> Tuple[str, int, int]:
        """返回 (文本, prompt_tokens, completion_tokens)。"""
        if kind == "anthropic":
            parts = [b.get("text", "") for b in (data.get("content") or [])
                     if isinstance(b, dict)]
            u = data.get("usage") or {}
            return ("\n".join(p for p in parts if p),
                    int(u.get("input_tokens") or 0), int(u.get("output_tokens") or 0))
        if kind == "ollama":
            msg = data.get("message") or {}
            return (str(msg.get("content") or ""),
                    int(data.get("prompt_eval_count") or 0),
                    int(data.get("eval_count") or 0))
        choices = data.get("choices") or []
        text = ""
        if choices:
            msg = choices[0].get("message") or {}
            text = str(msg.get("content") or "")
            if not text:
                text = str((choices[0].get("text") or ""))
        u = data.get("usage") or {}
        return (text, int(u.get("prompt_tokens") or 0),
                int(u.get("completion_tokens") or 0))

    # ================================================================ 状态更新
    async def _mark_key(self, cid: str, kind: str, status: Optional[int],
                        message: str = "", pt: int = 0, ct: int = 0,
                        ok: bool = False) -> None:
        now = time.time()
        if ok:
            await self.store.submit(
                "UPDATE llm_credentials SET state='active',fail_count=0,"
                "cooldown_until=NULL,last_http_status=?,last_error_kind=NULL,"
                "last_ok_at=?,total_calls=total_calls+1,"
                "total_prompt_tokens=total_prompt_tokens+?,"
                "total_completion_tokens=total_completion_tokens+?,updated_at=? "
                "WHERE id=?",
                (status, now, pt, ct, now, cid))
            return
        # 失败 - SEC-38: 锁内递增并准确计算指数退避
        async with self._mark_lock:
            if cid not in self._cred_fails:
                row = self.store.query_one(
                    "SELECT fail_count FROM llm_credentials WHERE id=?", (cid,))
                self._cred_fails[cid] = int(row["fail_count"] if row else 0)
            fc = self._cred_fails[cid] + 1
            self._cred_fails[cid] = fc
            if kind in PERMANENT:
                await self.store.submit(
                    "UPDATE llm_credentials SET state='revoked',fail_count=?,"
                    "last_http_status=?,last_error_kind=?,note_reason=?,"
                    "last_fail_at=?,updated_at=? WHERE id=?",
                    (fc, status, kind, redact(message)[:200], now, now, cid))
                return
            if kind in (BAD_REQUEST, CONTENT, BUDGET):
                # 不惩罚 key: 这是我们自己的问题, 不是 key 的问题
                await self.store.submit(
                    "UPDATE llm_credentials SET last_http_status=?,last_error_kind=?,"
                    "last_fail_at=?,updated_at=? WHERE id=?",
                    (status, kind, now, now, cid))
                return
            # 指数退避
            if kind == RATE_LIMIT:
                cd = min(self.key_cooldown_base_s * (2 ** min(fc - 1, 5)),
                         self.key_cooldown_max_s)
                st = "cooldown"
            else:
                cd = 10.0
                st = "cooldown"
            await self.store.submit(
                "UPDATE llm_credentials SET state=?,fail_count=?,cooldown_until=?,"
                "last_http_status=?,last_error_kind=?,note_reason=?,last_fail_at=?,"
                "updated_at=? WHERE id=?",
                (st, fc, now + cd, status, kind, redact(message)[:200], now, now, cid))

    async def _mark_model(self, mid: str, ok: bool, status: Optional[int]) -> None:
        now = time.time()
        if ok:
            await self.store.submit(
                "UPDATE llm_models SET fail_count=0,last_ok_at=?,last_http_status=?,"
                "updated_at=? WHERE id=?", (now, status, now, mid))
        else:
            await self.store.submit(
                "UPDATE llm_models SET fail_count=fail_count+1,last_fail_at=?,"
                "last_http_status=?,updated_at=? WHERE id=?",
                (now, status, now, mid))

    async def _mark_provider(self, pid: str, ok: bool,
                             status: Optional[int] = None) -> None:
        now = time.time()
        async with self._mark_lock:
            if ok:
                self._provider_streaks[pid] = 0
                await self.store.submit(
                    "UPDATE llm_providers SET fail_streak=0,total_calls=total_calls+1,"
                    "last_ok_at=?,state='ok',cooldown_until=NULL,updated_at=? "
                    "WHERE id=?", (now, now, pid))
                return
            # SEC-37: 进程内并发原子自增，杜绝竞态导致的熔断延迟
            if pid not in self._provider_streaks:
                row = self.store.query_one(
                    "SELECT fail_streak FROM llm_providers WHERE id=?", (pid,))
                self._provider_streaks[pid] = int(row["fail_streak"] if row else 0)
            fs = self._provider_streaks[pid] + 1
            self._provider_streaks[pid] = fs
            cd = None
            if fs >= self.provider_fail_threshold:
                cd = now + self.provider_cooldown_s
                self.stats["breaker_tripped"] += 1
            await self.store.submit(
                "UPDATE llm_providers SET fail_streak=?,state=?,cooldown_until=?,"
                "total_calls=total_calls+1,last_fail_at=?,updated_at=? WHERE id=?",
                (fs, "open" if cd else "degraded", cd, now, now, pid))

    async def _alert(self, severity: str, key: str, label: str, value: Any,
                     detail: Optional[Dict[str, Any]] = None) -> None:
        payload = {"severity": severity, "key": key, "label": label,
                   "value": value, "detail": detail or {}}
        try:
            if self.on_alert:
                res = self.on_alert(payload)
                if asyncio.iscoroutine(res):
                    await res
        except Exception:
            pass
        try:
            await self.store.log_event("llm.alert", {"severity": severity,
                                                     "key": key, "value": value})
        except Exception:
            pass

    # ================================================================ 测活
    async def probe_credential(self, pid: str, cid: str,
                               mode: Optional[str] = None) -> Dict[str, Any]:
        """对一个 key 测活。auto: 先 /models, 连续失败再降级 chat。

        ``mode='models'`` 强制免费探; ``mode='chat'`` 强制最小 chat 请求。
        """
        p = self.reg.get_provider(pid)
        if not p:
            raise LLMError("provider 不存在")
        row = self.store.query_one(
            "SELECT secret_encrypted FROM llm_credentials WHERE id=?", (cid,))
        if not row:
            raise LLMError("credential 不存在")
        secret = self.reg.reveal_credential(cid)
        if p["kind"] == "deepseek_web":
            return await self._probe_deepseek(pid, cid, secret)
        if p["kind"] == "ai_proxy_hub":
            return await self._probe_ai_proxy_hub(pid, cid)
        http = await self.ensure_http()
        timeout = float(p["probe_timeout_s"])
        eff = mode or p["probe_mode"] or "auto"

        attempts: List[Dict[str, Any]] = []
        plans = []
        if eff == "chat":
            plans.append("chat")
        elif eff == "models":
            plans.append("models")
        else:                              # auto
            plans.append("models")
            plans.append("chat")

        for step in plans:
            t0 = time.perf_counter()
            try:
                if step == "models":
                    r = await http.get(
                        self._models_url(p["kind"], p["base_url"]),
                        headers=self._auth_headers(p["kind"], {}, secret),
                        timeout=timeout)
                else:
                    r = await http.post(
                        self._chat_url(p["kind"], p["base_url"]),
                        headers=self._auth_headers(p["kind"], p.get("headers") or {},
                                                   secret),
                        json=self._chat_body(
                            p["kind"], "probe",
                            [{"role": "user", "content": "hi"}], 1, 0.0, None),
                        timeout=timeout)
                ms = (time.perf_counter() - t0) * 1000
                body = r.text[:400]
                kind = classify(r.status_code, body)
                attempts.append({"step": step, "status": r.status_code,
                                 "latency_ms": round(ms, 1), "kind": kind})
                # 修复误报: 大量反代网关不实现 GET /models (返回 404/405)。
                # 探测端点与实际调用端点 (/chat/completions) 不一致时, 不得
                # 据此判定 key 不可用 —— auto 模式下降级用 chat 再探一次。
                if (step == "models" and r.status_code in (404, 405)
                        and len(plans) > 1):
                    continue
                if kind == OK:
                    await self._mark_key(cid, OK, r.status_code, ok=True)
                    await self._mark_provider(pid, True, r.status_code)
                    await self.reg.log_probe("credential", cid, True, r.status_code,
                                             ms, "ok", "via " + step, step=step)
                    return {"ok": True, "credential_id": cid, "via": step,
                            "http_status": r.status_code, "latency_ms": round(ms, 1),
                            "attempts": attempts}
                # 永久性失效 (401/403/quota): 换端点也不会恢复, 立即定性
                if kind in PERMANENT:
                    await self._finish_probe_failure(pid, cid, kind,
                                                     r.status_code, body, ms,
                                                     step)
                    return {"ok": False, "credential_id": cid, "kind": kind,
                            "http_status": r.status_code, "via": step,
                            "latency_ms": round(ms, 1), "attempts": attempts}
                # 不该重试的类型, 直接定性
                if kind in NO_RETRY:
                    await self._finish_probe_failure(pid, cid, kind, r.status_code,
                                                     body, ms, step)
                    return {"ok": False, "credential_id": cid, "kind": kind,
                            "http_status": r.status_code, "via": step,
                            "latency_ms": round(ms, 1), "attempts": attempts}
                # 继续下一个 plan (auto 降级: 仅限端点不支持/网络类错误)
            except Exception as exc:
                ms = (time.perf_counter() - t0) * 1000
                kind = classify(None, "", exc)
                attempts.append({"step": step, "status": None,
                                 "latency_ms": round(ms, 1), "kind": kind,
                                 "error": type(exc).__name__})
                await self.reg.log_probe("credential", cid, False, None, ms, kind,
                                         type(exc).__name__, step=step)
                continue
        # 全挂
        last = attempts[-1] if attempts else {}
        await self._finish_probe_failure(pid, cid, last.get("kind", NETWORK),
                                         last.get("status"), "", 0, "all")
        return {"ok": False, "credential_id": cid,
                "kind": last.get("kind", NETWORK), "attempts": attempts}

    async def _probe_deepseek(self, pid: str, cid: str, secret: str
                              ) -> Dict[str, Any]:
        """DeepSeek Web 测活：拉取网页端模型配置即代表 token 有效。"""
        adapter = self._deepseek_adapter()
        if adapter is None:
            return {"ok": False, "credential_id": cid,
                    "kind": SERVER, "error": "DeepSeek Web 适配器不可用"}
        r = await adapter.probe(cid, secret)
        ms = r.get("latency_ms") or 0
        if r.get("ok"):
            await self._mark_key(cid, OK, 200, ok=True)
            await self._mark_provider(pid, True, 200)
            await self.reg.log_probe("credential", cid, True, 200, ms, "ok",
                                      "deepseek models", step="models")
            return {"ok": True, "credential_id": cid, "via": "models",
                    "http_status": 200, "latency_ms": ms,
                    "models": r.get("models") or []}
        kind = r.get("kind") or NETWORK
        await self._finish_probe_failure(pid, cid, kind, None,
                                          r.get("error") or "", ms, "models")
        return {"ok": False, "credential_id": cid, "kind": kind,
                "error": r.get("error"), "latency_ms": ms}

    async def _probe_ai_proxy_hub(self, pid: str, cid: str) -> Dict[str, Any]:
        """AI 反代统一聚合出口测活：任意号池在线或存在可自动拉起的账号即视为健康。"""
        t0 = time.perf_counter()
        try:
            from .ai_proxy_unified import unified_status
            st = await unified_status(
                uid="admin", is_admin=True, reg=self.reg, ds_web=self._deepseek_adapter()
            )
            ms = round((time.perf_counter() - t0) * 1000, 1)
            pools = st.get("pools") or {}
            usable = any(
                bool(p.get("running") or p.get("auto_startable") or int(p.get("accounts_count") or 0) > 0)
                for p in pools.values()
                if isinstance(p, dict)
            )
            if usable:
                await self._mark_key(cid, OK, 200, ok=True)
                await self._mark_provider(pid, True, 200)
                await self.reg.log_probe(
                    "credential", cid, True, 200, ms, "ok",
                    "ai_proxy_hub online=%d accounts=%d" % (
                        int(st.get("online_pools") or 0),
                        int(st.get("total_accounts") or 0),
                    ),
                    step="models",
                )
                return {
                    "ok": True, "credential_id": cid, "via": "ai_proxy_hub",
                    "http_status": 200, "latency_ms": ms,
                    "online_pools": st.get("online_pools"),
                    "total_accounts": st.get("total_accounts"),
                }
            msg = "当前 Claude / Mistral / DeepSeek 均无可用账号或服务"
            await self.reg.log_probe("credential", cid, False, 503, ms, SERVER, msg, step="models")
            return {"ok": False, "credential_id": cid, "kind": SERVER, "error": msg, "latency_ms": ms}
        except Exception as exc:                       # noqa: BLE001
            ms = round((time.perf_counter() - t0) * 1000, 1)
            msg = "%s: %s" % (type(exc).__name__, exc)
            await self.reg.log_probe("credential", cid, False, None, ms, SERVER, msg, step="models")
            return {"ok": False, "credential_id": cid, "kind": SERVER, "error": msg, "latency_ms": ms}

    async def _try_ai_proxy_hub(
        self,
        node: Dict[str, Any],
        cred: Dict[str, Any],
        messages: List[Dict[str, str]],
        idx: int,
        max_tokens: Optional[int],
        temperature: Optional[float],
        response_format: Optional[Dict[str, Any]],
        user_key: Optional[str],
        options: Optional[Dict[str, Any]],
        timeout_s: Optional[float] = None,
    ) -> Dict[str, Any]:
        """进程内直连 AI 反代统一聚合出口（免 Key / 免 Base URL，自动路由 Claude/Mistral/DeepSeek）。"""
        t0 = time.perf_counter()
        tenant = _extract_tenant_id(user_key)
        uid = tenant or "admin"
        is_admin = (uid == "admin")
        opts = options or {}
        want_thinking = bool(opts.get("thinking", False))
        body: Dict[str, Any] = {
            "model": node["model_name"],
            "messages": messages,
            "stream": False,
            "max_tokens": int(max_tokens or node["max_tokens"]),
            "temperature": float(node["temperature"] if temperature is None else temperature),
            "thinking": want_thinking,
            "web_search": bool(opts.get("web_search", False)),
        }
        if opts.get("reasoning_effort"):
            body["reasoning_effort"] = str(opts["reasoning_effort"])
        elif not want_thinking:
            body["reasoning_effort"] = "none"
        if response_format is not None:
            body["response_format"] = response_format
        eff_timeout = float(timeout_s) if timeout_s is not None else float(self.request_timeout_s)
        try:
            from .ai_proxy_unified import unified_chat_non_stream
            res = await unified_chat_non_stream(
                body,
                uid=uid,
                is_admin=is_admin,
                reg=self.reg,
                ds_web=self._deepseek_adapter(),
                timeout=max(5.0, eff_timeout),
            )
            ms = float(res.get("latency_ms") or (time.perf_counter() - t0) * 1000)
            if res.get("ok"):
                data = res.get("data") or {}
                content, pt, ct = self._parse("openai_compatible", data)
                reasoning = ""
                try:
                    msg0 = (data.get("choices") or [{}])[0].get("message") or {}
                    reasoning = str(msg0.get("reasoning_content") or "")
                except Exception:
                    reasoning = ""
                if content or pt or ct:
                    await self._mark_key(cred["id"], OK, 200, ok=True, pt=pt, ct=ct)
                    await self._mark_model(node["model_id"], True, 200)
                    await self._mark_provider(node["provider_id"], True, 200)
                    await self.store.submit(
                        "UPDATE llm_models SET total_calls=total_calls+1,"
                        "total_tokens=total_tokens+?,updated_at=? WHERE id=?",
                        (pt + ct, time.time(), node["model_id"]),
                    )
                    self.stats["ok"] += 1
                    routed_prov = str(res.get("provider") or "unified")
                    routed_model = str(res.get("model") or node["model_name"])
                    return {
                        "ok": True,
                        "content": content,
                        "reasoning_content": reasoning,
                        "model_id": node["model_id"],
                        "model_name": routed_model,
                        "provider_id": node["provider_id"],
                        "provider_name": "%s · %s" % (node["provider_name"], routed_prov),
                        "credential_id": cred["id"],
                        "credential_masked": cred["secret_masked"],
                        "http_status": 200,
                        "latency_ms": round(ms, 1),
                        "prompt_tokens": pt,
                        "completion_tokens": ct,
                        "total_tokens": pt + ct,
                        "fallback_used": idx,
                        "mode": "ai_proxy_hub",
                        "unified_provider": routed_prov,
                        "unified_model": routed_model,
                        "timeline": timeline_entry(node, cred, idx, ms, True),
                        "usage": dict(self.stats),
                    }
                err_msg = "统一聚合出口返回空内容"
                status = 502
            else:
                status = int(res.get("status_code") or 502)
                err_msg = str(res.get("error") or "统一聚合出口调用失败")
            # 注意：绝不因下游单号池 401/403 永久封禁统一聚合出口自身的内部托管凭据
            raw_kind = classify(status, err_msg)
            kind = SERVER if raw_kind in PERMANENT else raw_kind
            await self._mark_model(node["model_id"], False, status)
            return {
                "ok": False,
                "kind": kind,
                "http_status": status,
                "last_error": {
                    "kind": kind,
                    "http_status": status,
                    "message": redact(err_msg)[:300],
                    "model": node["model_name"],
                    "credential_masked": cred["secret_masked"],
                },
                "timeline": timeline_entry(node, cred, idx, ms, False, kind),
            }
        except Exception as exc:                       # noqa: BLE001
            ms = (time.perf_counter() - t0) * 1000
            kind = classify(None, "", exc)
            if kind in PERMANENT:
                kind = SERVER
            msg = "%s: %s" % (type(exc).__name__, exc)
            await self._mark_model(node["model_id"], False, None)
            return {
                "ok": False,
                "kind": kind,
                "http_status": None,
                "last_error": {
                    "kind": kind,
                    "http_status": None,
                    "message": redact(msg)[:300],
                    "model": node["model_name"],
                    "credential_masked": cred["secret_masked"],
                },
                "timeline": timeline_entry(node, cred, idx, ms, False, kind),
            }

    async def _finish_probe_failure(self, pid: str, cid: str, kind: str,
                                    status: Optional[int], body: str,
                                    ms: float, step: str) -> None:
        msg = redact(body or kind)
        await self._mark_key(cid, kind, status, msg)
        await self._mark_provider(pid, False, status)
        await self.reg.log_probe("credential", cid, False, status, ms, kind, msg,
                                  step=step)
        if kind in PERMANENT:
            await self._alert(
                "critical", "llm_key_%s" % kind,
                "API Key 已失效(401/403) 已封禁",
                self.reg.get_credential(cid) or {},
                {"provider_id": pid, "credential_id": cid,
                 "http_status": status, "reason": kind})

    async def probe_provider(self, pid: str, deep: bool = False) -> Dict[str, Any]:
        """对整个 provider 测活 (逐 key)。``deep=True`` 时探所有 key, 否则只探非 active。"""
        p = self.reg.get_provider(pid)
        if not p:
            raise LLMError("provider 不存在")
        creds = self.reg.list_credentials(pid)
        if not creds:
            return {"ok": False, "provider_id": pid, "reason": "no_credentials",
                    "checked": 0}
        todo = creds if deep else [c for c in creds if c["state"] != "active"]
        results = []
        for c in todo:
            r = await self.probe_credential(pid, c["id"])
            results.append({"credential_id": c["id"], "ok": r["ok"],
                            "kind": r.get("kind"), "via": r.get("via"),
                            "http_status": r.get("http_status")})
            await asyncio.sleep(0.15)          # 别把 provider 也打限流了
        ok_any = any(r["ok"] for r in results) if results else False
        return {"ok": ok_any, "provider_id": pid, "checked": len(results),
                "results": results,
                "active_now": sum(1 for c in self.reg.list_credentials(pid)
                                  if c["state"] == "active")}

    async def probe_all_due(self) -> Dict[str, Any]:
        """周期任务: 给到期的 provider / key 测活。"""
        now = time.time()
        out = {"providers": [], "credentials": []}
        for p in self.reg.list_providers():
            due = (not p["enabled"]
                   or p["state"] in ("unknown", "open")
                   or p["cooldown_active"])
            if due:
                try:
                    r = await self.probe_provider(p["id"], deep=False)
                    out["providers"].append(
                        {"provider_id": p["id"], "ok": r["ok"],
                         "checked": r.get("checked", 0)})
                except Exception as exc:
                    out["providers"].append(
                        {"provider_id": p["id"], "ok": False,
                         "error": type(exc).__name__})
            # 单 key 到期冷却 -> 单独探
            for c in self.reg.list_credentials(p["id"]):
                ivl = c.get("probe_interval_s") or p["probe_interval_s"]
                if c["state"] == "cooldown" and (
                        not c["cooldown_until"] or c["cooldown_until"] <= now):
                    try:
                        r = await self.probe_credential(p["id"], c["id"])
                        out["credentials"].append(
                            {"credential_id": c["id"], "ok": r["ok"],
                             "kind": r.get("kind")})
                    except Exception as exc:
                        out["credentials"].append(
                            {"credential_id": c["id"], "ok": False,
                             "error": type(exc).__name__})
                elif c["state"] == "active" and ivl > 0:
                    # 长期没被使用/验证过也探一次
                    last = c.get("last_ok_at") or c.get("created_at") or 0
                    if now - last > ivl * 4:
                        try:
                            r = await self.probe_credential(p["id"], c["id"])
                            out["credentials"].append(
                                {"credential_id": c["id"], "ok": r["ok"]})
                        except Exception:
                            pass
        return out

    # ================================================================ DeepSeek Web
    def _deepseek_adapter(self):
        """延迟获取/创建 DeepSeek Web 适配器（未配置该 provider 时不会初始化）。"""
        try:
            from .deepseek_web.adapter import (
                DeepSeekWebAdapter, get_adapter, set_adapter)
        except Exception:
            return None
        a = get_adapter()
        if a is None:
            try:
                a = DeepSeekWebAdapter(self.reg, self.store)
                set_adapter(a)
            except Exception:
                return None
        return a

    async def _try_deepseek(self, node: Dict[str, Any], cred: Dict[str, Any],
                            secret: str, messages: List[Dict[str, str]],
                            idx: int, max_tokens: Optional[int],
                            temperature: Optional[float],
                            user_key: Optional[str],
                            options: Optional[Dict[str, Any]],
                            timeout_s: Optional[float] = None) -> Dict[str, Any]:
        """调用 DeepSeek 网页端并完成状态记账；永不抛异常。"""
        t0 = time.perf_counter()
        adapter = self._deepseek_adapter()
        if adapter is None:
            kind, status, msg = SERVER, None, "DeepSeek Web 适配器不可用"
            await self._mark_key(cred["id"], kind, status, msg)
            await self._mark_model(node["model_id"], False, status)
            await self._mark_provider(node["provider_id"], False, status)
            return {"ok": False, "kind": kind, "http_status": status,
                    "last_error": {"kind": kind, "http_status": status,
                                   "message": msg,
                                   "model": node["model_name"],
                                   "credential_masked": cred["secret_masked"]},
                    "timeline": {"model": node["model_name"], "ok": False,
                                 "kind": kind, "error": msg,
                                 "credential_masked": cred["secret_masked"]}}
        try:
            coro = adapter.chat(
                provider=node, credential_id=cred["id"], token=secret,
                model_name=node["model_name"], messages=messages,
                max_tokens=max_tokens, temperature=temperature,
                user_key=user_key, options=options)
            if timeout_s is not None:
                res = await asyncio.wait_for(coro, timeout=max(0.1, float(timeout_s)))
            else:
                res = await coro
            ms = float(res.get("latency_ms") or
                       (time.perf_counter() - t0) * 1000)
            pt = int(res.get("prompt_tokens") or 0)
            ct = int(res.get("completion_tokens") or 0)
            await self._mark_key(cred["id"], OK, 200, ok=True, pt=pt, ct=ct)
            await self._mark_model(node["model_id"], True, 200)
            await self._mark_provider(node["provider_id"], True, 200)
            await self.store.submit(
                "UPDATE llm_models SET total_calls=total_calls+1,"
                "total_tokens=total_tokens+?,updated_at=? WHERE id=?",
                (pt + ct, time.time(), node["model_id"]))
            self.stats["ok"] += 1
            return {
                "ok": True, "content": res.get("content") or "",
                "reasoning_content": res.get("reasoning_content") or "",
                "model_id": node["model_id"],
                "model_name": node["model_name"],
                "provider_id": node["provider_id"],
                "provider_name": node["provider_name"],
                "credential_id": cred["id"],
                "credential_masked": cred["secret_masked"],
                "http_status": 200,
                "latency_ms": round(ms, 1),
                "prompt_tokens": pt, "completion_tokens": ct,
                "total_tokens": pt + ct,
                "fallback_used": idx,
                "mode": "deepseek_web",
                "chat_session_id": res.get("chat_session_id"),
                "timeline": timeline_entry(node, cred, idx, ms, True),
                "usage": dict(self.stats),
            }
        except Exception as exc:                           # noqa: BLE001
            ms = (time.perf_counter() - t0) * 1000
            kind = getattr(exc, "kind", None) or classify(None, "", exc)
            status = getattr(exc, "status", None)
            msg = "%s: %s" % (type(exc).__name__, exc)
            await self._mark_key(cred["id"], kind, status, msg)
            await self._mark_model(node["model_id"], False, status)
            await self._mark_provider(node["provider_id"], False, status)
            self.stats["failed"] += 1
            if kind in PERMANENT:
                await self._alert(
                    "critical", "llm_key_%s" % kind,
                    "DeepSeek 账号 token 已失效/封禁",
                    {"provider": node["provider_name"],
                     "credential_masked": cred["secret_masked"],
                     "http_status": status, "reason": kind})
            return {
                "ok": False, "kind": kind, "http_status": status,
                "last_error": {"kind": kind, "http_status": status,
                               "message": redact(msg)[:300],
                               "model": node["model_name"],
                               "credential_masked": cred["secret_masked"]},
                "timeline": timeline_entry(node, cred, idx, ms, False, kind),
            }

    # ================================================================ 主调用
    async def chat(self, messages: List[Dict[str, str]],
                   max_models: Optional[int] = None,
                   only_model_ids: Optional[List[str]] = None,
                   max_tokens: Optional[int] = None,
                   temperature: Optional[float] = None,
                   response_format: Optional[Dict[str, Any]] = None,
                   budget_calls_per_hour: int = 0,
                   user_key: Optional[str] = None,
                   options: Optional[Dict[str, Any]] = None,
                   failover_mode: Optional[str] = None,
                   priority: str = "interactive",
                   total_timeout_s: Optional[float] = None,
                   ) -> Dict[str, Any]:
        """多模型兜底调用。成功返回 dict, 失败抛 LLMCallError。"""
        deadline: Optional[float] = (
            time.monotonic() + max(0.1, float(total_timeout_s))
            if total_timeout_s is not None
            else None
        )
        # P2-14: 预算判定内聚 —— 调用方未传时 Router 自己读全局设置,
        # 显式传参仍可覆盖 (0=不限, 向后兼容)。
        budget_calls_per_hour = self._resolve_budget(budget_calls_per_hour)
        # SEC-49: 前台 interactive 高优先级交互请求享有保障配额，不受后台低优预算耗尽阻塞
        if budget_calls_per_hour > 0:
            if not self.budget_allows(budget_calls_per_hour):
                self.stats["budget_blocked"] += 1
                await self._alert("warn", "llm_budget", "后台 AI 调用预算已耗尽",
                                  {"per_hour": budget_calls_per_hour})
                raise LLMCallError("AI 调用预算已耗尽 (每小时 %d 次)"
                                   % budget_calls_per_hour, BUDGET)
        if budget_calls_per_hour > 0:
            self._budget_push()

        # HD-03: 读取 ai.max_ctx_chars 并截断上下文，防止超长上下文 DoS 或溢出
        max_ctx = 12000
        raw_ctx = None
        if callable(self._settings_get):
            try:
                raw_ctx = self._settings_get("ai.max_ctx_chars", None)
            except Exception:                       # noqa: BLE001
                raw_ctx = None
        if raw_ctx is None:
            try:
                raw_ctx = self.store.get_setting("cfg.ai.max_ctx_chars", None)
                if raw_ctx is None:
                    raw_ctx = self.store.get_setting("ai.max_ctx_chars", None)
            except Exception:                       # noqa: BLE001
                raw_ctx = None
        if raw_ctx is not None and raw_ctx != "":
            try:
                max_ctx = int(raw_ctx)
            except Exception:                       # noqa: BLE001
                max_ctx = 12000
        if max_ctx > 0 and messages:
            sys_msgs = [m for m in messages if m.get("role") == "system"]
            non_sys = [m for m in messages if m.get("role") != "system"]
            sys_chars = sum(len(str(m.get("content") or "")) for m in sys_msgs)
            budget = max(500, max_ctx - sys_chars)
            kept_non_sys = []
            accum = 0
            for m in reversed(non_sys):
                c = str(m.get("content") or "")
                if accum + len(c) <= budget:
                    kept_non_sys.append(m)
                    accum += len(c)
                else:
                    rem = budget - accum
                    if rem > 50:
                        kept_non_sys.append({**m, "content": c[-rem:]})
                    break
            messages = sys_msgs + list(reversed(kept_non_sys))

        chain = self.reg.resolve_chain(only_model_ids)
        if not chain:
            raise LLMCallError(
                "没有可用的模型。请检查: provider 是否启用 / 模型是否勾选 / "
                "key 是否全部被封禁或冷却", "no_chain")
        cap = max_models or self.max_models
        chain = _select_diverse_chain(chain, cap, only_model_ids)

        self.stats["calls"] += 1
        timeline: List[Dict[str, Any]] = []
        last_err: Optional[Dict[str, Any]] = None

        mode = failover_mode or self.failover_mode
        if mode == "parallel":
            # 并行投票: 同时打所有模型, 取最快成功; 成本翻倍 (用户可选)
            import asyncio as _a
            gather_coro = _a.gather(
                *[self._try_node(n, messages, idx, timeline, max_tokens,
                                 temperature, response_format, user_key, options,
                                 deadline=deadline)
                  for idx, n in enumerate(chain)],
                return_exceptions=True)
            if deadline is not None:
                rem = deadline - time.monotonic()
                if rem <= 0.05:
                    self.stats["failed"] += 1
                    raise LLMCallError(
                        "AI 调用超过总超时限制 (%.1fs)" % float(total_timeout_s),
                        TIMEOUT,
                        {"last_error": {"kind": TIMEOUT, "http_status": None,
                                        "message": "total_timeout_s exceeded"},
                         "timeline": timeline})
                try:
                    results = await _a.wait_for(gather_coro, timeout=rem)
                except _a.TimeoutError:
                    self.stats["failed"] += 1
                    last_err = {"kind": TIMEOUT, "http_status": None,
                                "message": "total_timeout_s exceeded"}
                    raise LLMCallError(
                        "AI 调用超过总超时限制 (%.1fs, 并行)" % float(total_timeout_s),
                        TIMEOUT,
                        {"last_error": last_err, "timeline": timeline}) from None
            else:
                results = await gather_coro
            wins = [r for r in results
                    if isinstance(r, dict) and r.get("ok")]
            if wins:
                wins.sort(key=lambda r: r.get("latency_ms") or 0)
                win = wins[0]
                self.stats["model_fallback"] += len(chain) - 1
                return win
            errs = [r for r in results if isinstance(r, dict)]
            if errs:
                last_err = errs[0].get("last_error")
            for r in results:
                if isinstance(r, LLMCallError) and r.kind in (
                        BAD_REQUEST, CONTENT):
                    last_err = last_err or {"kind": r.kind}
            self.stats["failed"] += 1
            await self._alert("error", "llm_all_failed",
                              "所有 AI 模型调用失败 (并行)",
                              {"chain": [c["model_name"] for c in chain],
                               "last_error": (last_err or {}).get("kind")})
            raise LLMCallError(
                "所有模型均调用失败 (并行, 尝试 %d 个模型)" % len(chain),
                "all_failed",
                {"last_error": last_err, "timeline": timeline})

        tenant_id = _extract_tenant_id(user_key)
        deadline_exceeded = False

        for idx, node in enumerate(chain):
            if deadline is not None and (deadline - time.monotonic()) <= 0.05:
                deadline_exceeded = True
                break
            if idx > 0:
                self.stats["model_fallback"] += 1
            tried_keys = 0
            # 该 provider 内换 key
            for _ in range(max(1, self.max_keys_per_model)):
                if tried_keys >= self.max_keys_per_model:
                    break
                if deadline is not None:
                    rem = deadline - time.monotonic()
                    if rem <= 0.05:
                        deadline_exceeded = True
                        break
                    attempt_timeout = min(float(self.request_timeout_s), rem)
                else:
                    attempt_timeout = self.request_timeout_s
                cred = await self._pick_key(node["provider_id"], preferred_user_id=tenant_id)
                if not cred:
                    timeline.append({"model": node["model_name"], "skipped": "no_key"})
                    break
                tried_keys += 1
                if tried_keys > 1:
                    self.stats["key_switch"] += 1
                    self.stats["retries"] += 1
                secret = None
                try:
                    secret = self.reg.reveal_credential(cred["id"])
                    if node["kind"] == "deepseek_web":
                        res = await self._try_deepseek(
                            node, cred, secret, messages, idx, max_tokens,
                            temperature, user_key, options,
                            timeout_s=attempt_timeout if deadline is not None else None)
                        if res.get("ok"):
                            return res
                        last_err = res.get("last_error") or last_err
                        timeline.append(res.get("timeline") or {})
                        kind = res.get("kind")
                        if kind in PERMANENT:
                            break
                        if kind in NO_RETRY:
                            break
                        continue
                    if node["kind"] == "ai_proxy_hub":
                        res = await self._try_ai_proxy_hub(
                            node, cred, messages, idx, max_tokens,
                            temperature, response_format, user_key, options,
                            timeout_s=attempt_timeout if deadline is not None else None)
                        if res.get("ok"):
                            return res
                        last_err = res.get("last_error") or last_err
                        timeline.append(res.get("timeline") or {})
                        break
                    http = await self.ensure_http()
                    url = self._chat_url(node["kind"], node["base_url"])
                    hdr = self._auth_headers(node["kind"], node["headers"], secret)
                    body = self._chat_body(
                        node["kind"], node["model_name"], messages,
                        int(max_tokens or node["max_tokens"]),
                        float(node["temperature"] if temperature is None else temperature),
                        response_format)
                    t0 = time.perf_counter()
                    r = await http.post(url, headers=hdr, json=body,
                                        timeout=attempt_timeout)
                    ms = (time.perf_counter() - t0) * 1000
                    text_b = r.text[:800]
                    kind = classify(r.status_code, text_b)
                    pt, ct = 0, 0
                    if kind == OK:
                        parse_ok = False
                        try:
                            data = r.json()
                            content, pt, ct = self._parse(node["kind"], data)
                            parse_ok = bool(content or pt or ct)
                        except Exception:
                            content, pt, ct = "", 0, 0
                            parse_ok = False
                        # SEC-47: 响应畸形或内容为空时不标记成功，继续 fallback 链
                        if parse_ok:
                            await self._mark_key(cred["id"], OK, r.status_code, ok=True,
                                                 pt=pt, ct=ct)
                            await self._mark_model(node["model_id"], True, r.status_code)
                            await self._mark_provider(node["provider_id"], True,
                                                      r.status_code)
                            await self.store.submit(
                                "UPDATE llm_models SET total_calls=total_calls+1,"
                                "total_tokens=total_tokens+?,updated_at=? WHERE id=?",
                                (pt + ct, time.time(), node["model_id"]))
                            self.stats["ok"] += 1
                            timeline.append({
                                "model": node["model_name"],
                                "provider": node["provider_name"],
                                "credential_id": cred["id"], "http_status": r.status_code,
                                "latency_ms": round(ms, 1), "ok": True,
                                "model_index": idx})
                            return {
                                "ok": True, "content": content,
                                "model_id": node["model_id"],
                                "model_name": node["model_name"],
                                "provider_id": node["provider_id"],
                                "provider_name": node["provider_name"],
                                "credential_id": cred["id"],
                                "credential_masked": cred["secret_masked"],
                                "http_status": r.status_code,
                                "latency_ms": round(ms, 1),
                                "prompt_tokens": pt, "completion_tokens": ct,
                                "total_tokens": pt + ct,
                                "fallback_used": idx,
                                "timeline": timeline,
                                "usage": dict(self.stats),
                            }
                        kind = "format_error"
                    # 失败
                    await self._mark_key(cred["id"], kind, r.status_code, text_b,
                                         pt, ct)
                    await self._mark_model(node["model_id"], False, r.status_code)
                    await self._mark_provider(node["provider_id"], False,
                                              r.status_code)
                    last_err = {"kind": kind, "http_status": r.status_code,
                                "message": redact(text_b)[:300],
                                "model": node["model_name"],
                                "credential_masked": cred["secret_masked"]}
                    timeline.append({
                        "model": node["model_name"], "ok": False, "kind": kind,
                        "http_status": r.status_code,
                        "latency_ms": round(ms, 1),
                        "credential_masked": cred["secret_masked"]})
                    if kind in PERMANENT:
                        await self._alert(
                            "critical", "llm_key_%s" % kind,
                            "API Key 已失效 已封禁并告警",
                            {"provider": node["provider_name"],
                             "credential_masked": cred["secret_masked"],
                             "http_status": r.status_code, "reason": kind})
                        break                  # 换下一个模型
                    if kind in NO_RETRY:
                        break                  # 换下一个模型 (且不再换 key)
                    continue                 # 同一模型换 key
                except LLMCallError:
                    raise
                except Exception as exc:
                    ms = (time.perf_counter() - t0) * 1000 if "t0" in dir() else 0
                    kind = classify(None, "", exc)
                    await self._mark_key(cred["id"], kind, None, type(exc).__name__)
                    await self._mark_model(node["model_id"], False, None)
                    await self._mark_provider(node["provider_id"], False, None)
                    last_err = {"kind": kind, "http_status": None,
                                "message": type(exc).__name__,
                                "model": node["model_name"],
                                "credential_masked": cred["secret_masked"]}
                    timeline.append({"model": node["model_name"], "ok": False,
                                     "kind": kind, "error": type(exc).__name__,
                                     "latency_ms": round(ms, 1)})
                    if kind in NO_RETRY:
                        break
                    continue
                finally:
                    secret = None            # 尽早释放明文引用
            if deadline_exceeded:
                break
        self.stats["failed"] += 1
        if deadline_exceeded:
            last_err = last_err or {"kind": TIMEOUT, "http_status": None,
                                    "message": "total_timeout_s exceeded"}
            raise LLMCallError(
                "AI 调用超过总超时限制 (%.1fs)" % float(total_timeout_s or 0.0),
                TIMEOUT,
                {"last_error": last_err, "timeline": timeline})
        err = LLMCallError(
            "所有模型均调用失败 (尝试 %d 个模型)" % len(chain), "all_failed",
            {"last_error": last_err, "timeline": timeline})
        if last_err and last_err.get("kind") in (BAD_REQUEST, CONTENT):
            err.kind = last_err["kind"]
            err.detail["hint"] = ("参数错误或内容安全拒绝, 重试无意义; "
                                  "请检查请求内容或换 provider")
        await self._alert("error", "llm_all_failed", "所有 AI 模型调用失败",
                          {"chain": [c["model_name"] for c in chain],
                           "last_error": (last_err or {}).get("kind")})
        raise err

    async def _try_node(self, node: Dict[str, Any],
                        messages: List[Dict[str, str]],
                        idx: int,
                        timeline: List[Dict[str, Any]],
                        max_tokens: Optional[int],
                        temperature: Optional[float],
                        response_format: Optional[Dict[str, Any]],
                        user_key: Optional[str] = None,
                        options: Optional[Dict[str, Any]] = None,
                        deadline: Optional[float] = None,
                        ) -> Dict[str, Any]:
        """并行模式下单节点尝试。永不抛异常 (除 LLMCallError), 只回 dict。"""
        last_err: Optional[Dict[str, Any]] = None
        tried_keys = 0
        tenant_id = _extract_tenant_id(user_key)
        for _ in range(max(1, self.max_keys_per_model)):
            if tried_keys >= self.max_keys_per_model:
                break
            if deadline is not None:
                rem = deadline - time.monotonic()
                if rem <= 0.05:
                    last_err = last_err or {"kind": TIMEOUT, "http_status": None,
                                            "message": "total_timeout_s exceeded"}
                    break
                attempt_timeout = min(float(self.request_timeout_s), rem)
            else:
                attempt_timeout = self.request_timeout_s
            cred = await self._pick_key(node["provider_id"], preferred_user_id=tenant_id)
            if not cred:
                timeline.append({"model": node["model_name"],
                                 "skipped": "no_key", "model_index": idx})
                break
            tried_keys += 1
            if tried_keys > 1:
                self.stats["key_switch"] += 1
                self.stats["retries"] += 1
            secret = None
            try:
                secret = self.reg.reveal_credential(cred["id"])
                if node["kind"] == "deepseek_web":
                    res = await self._try_deepseek(
                        node, cred, secret, messages, idx, max_tokens,
                        temperature, user_key, options,
                        timeout_s=attempt_timeout if deadline is not None else None)
                    if res.get("ok"):
                        return res
                    last_err = res.get("last_error") or last_err
                    timeline.append(res.get("timeline") or {})
                    kind = res.get("kind")
                    if kind in PERMANENT or kind in NO_RETRY:
                        break
                    continue
                if node["kind"] == "ai_proxy_hub":
                    res = await self._try_ai_proxy_hub(
                        node, cred, messages, idx, max_tokens,
                        temperature, response_format, user_key, options,
                        timeout_s=attempt_timeout if deadline is not None else None)
                    if res.get("ok"):
                        return res
                    last_err = res.get("last_error") or last_err
                    timeline.append(res.get("timeline") or {})
                    break
                http = await self.ensure_http()
                url = self._chat_url(node["kind"], node["base_url"])
                hdr = self._auth_headers(node["kind"], node["headers"], secret)
                body = self._chat_body(
                    node["kind"], node["model_name"], messages,
                    int(max_tokens or node["max_tokens"]),
                    float(node["temperature"] if temperature is None
                          else temperature), response_format)
                t0 = time.perf_counter()
                r = await http.post(url, headers=hdr, json=body,
                                    timeout=attempt_timeout)
                ms = (time.perf_counter() - t0) * 1000
                text_b = r.text[:800]
                kind = classify(r.status_code, text_b)
                pt, ct = 0, 0
                if kind == OK:
                    parse_ok = False
                    try:
                        data = r.json()
                        content, pt, ct = self._parse(node["kind"], data)
                        parse_ok = bool(content or pt or ct)
                    except Exception:
                        content, pt, ct = "", 0, 0
                        parse_ok = False
                    if parse_ok:
                        await self._mark_key(cred["id"], OK, r.status_code,
                                             ok=True, pt=pt, ct=ct)
                        await self._mark_model(node["model_id"], True, r.status_code)
                        await self._mark_provider(node["provider_id"], True,
                                                  r.status_code)
                        await self.store.submit(
                            "UPDATE llm_models SET total_calls=total_calls+1,"
                            "total_tokens=total_tokens+?,updated_at=? WHERE id=?",
                            (pt + ct, time.time(), node["model_id"]))
                        self.stats["ok"] += 1
                        timeline.append({
                            "model": node["model_name"],
                            "provider": node["provider_name"],
                            "credential_id": cred["id"],
                            "http_status": r.status_code,
                            "latency_ms": round(ms, 1), "ok": True,
                            "model_index": idx})
                        return {
                            "ok": True, "content": content,
                            "model_id": node["model_id"],
                            "model_name": node["model_name"],
                            "provider_id": node["provider_id"],
                            "provider_name": node["provider_name"],
                            "credential_id": cred["id"],
                            "credential_masked": cred["secret_masked"],
                            "http_status": r.status_code,
                            "latency_ms": round(ms, 1),
                            "prompt_tokens": pt, "completion_tokens": ct,
                            "total_tokens": pt + ct,
                            "fallback_used": idx,
                            "mode": "parallel",
                            "timeline": timeline,
                            "usage": dict(self.stats),
                        }
                    kind = "format_error"
                await self._mark_key(cred["id"], kind, r.status_code, text_b,
                                     pt, ct)
                await self._mark_model(node["model_id"], False, r.status_code)
                await self._mark_provider(node["provider_id"], False,
                                          r.status_code)
                last_err = {"kind": kind, "http_status": r.status_code,
                            "message": redact(text_b)[:300],
                            "model": node["model_name"],
                            "credential_masked": cred["secret_masked"]}
                timeline.append({
                    "model": node["model_name"], "ok": False, "kind": kind,
                    "http_status": r.status_code, "latency_ms": round(ms, 1),
                    "credential_masked": cred["secret_masked"],
                    "model_index": idx})
                if kind in PERMANENT:
                    await self._alert(
                        "critical", "llm_key_%s" % kind,
                        "API Key 已失效 已封禁并告警",
                        {"provider": node["provider_name"],
                         "credential_masked": cred["secret_masked"],
                         "http_status": r.status_code, "reason": kind})
                    break
                if kind in NO_RETRY:
                    break
                continue
            except Exception as exc:      # noqa: BLE001
                ms = (time.perf_counter() - t0) * 1000 if "t0" in dir() else 0
                kind = classify(None, "", exc)
                await self._mark_key(cred["id"], kind, None, type(exc).__name__)
                await self._mark_model(node["model_id"], False, None)
                await self._mark_provider(node["provider_id"], False, None)
                last_err = {"kind": kind, "http_status": None,
                            "message": type(exc).__name__,
                            "model": node["model_name"],
                            "credential_masked": cred["secret_masked"]}
                timeline.append({"model": node["model_name"], "ok": False,
                                 "kind": kind, "error": type(exc).__name__,
                                 "latency_ms": round(ms, 1),
                                 "model_index": idx})
                if kind in NO_RETRY:
                    break
                continue
            finally:
                secret = None
        return {"ok": False, "last_error": last_err,
                "model": node["model_name"], "model_index": idx}

    async def chat_json(self, messages: List[Dict[str, str]], **kw
                        ) -> Tuple[Any, Dict[str, Any]]:
        """强制 JSON 输出并解析。返回 (obj, meta)。"""
        kw.setdefault("response_format", {"type": "json_object"})
        res = await self.chat(messages, **kw)
        txt = (res.get("content") or "").strip()
        if txt.startswith("```"):                       # 去掉 ```json 包裹
            txt = txt.split("```")[1]
            if txt[:4].lower() == "json":
                txt = txt[4:]
            txt = txt.strip()
        try:
            obj = json.loads(txt)
        except Exception as exc:
            # 再试一次宽松提取
            i, j = txt.find("{"), txt.rfind("}")
            if i >= 0 and j > i:
                try:
                    obj = json.loads(txt[i:j + 1])
                except Exception:
                    raise LLMCallError(
                        "模型未返回合法 JSON: %s" % redact(txt)[:200],
                        "bad_json", {"model": res["model_name"]}) from None
            else:
                raise LLMCallError(
                    "模型未返回 JSON: %s" % redact(txt)[:200], "bad_json",
                    {"model": res["model_name"]}) from None
        res.pop("content", None)
        return obj, res


_ROUTER: Optional[LLMRouter] = None


def get_router() -> Optional[LLMRouter]:
    return _ROUTER


def set_router(r: Optional[LLMRouter]) -> None:
    global _ROUTER
    _ROUTER = r