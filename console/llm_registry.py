# -*- coding: utf-8 -*-
"""LLM 资源注册表: Provider / Model / 凭据池 的增删改查。

安全约定
--------
* 凭据明文**只在两处出现**: (a) 写入时 seal, (b) ``reveal`` 显式调用时open。
  列表接口永远只返回 ``secret_masked``。
* ``secret_tail`` 只存后 4 位, 供 UI 区分与去重, 不可逆。
* base_url 经过 SSRF 过滤 (默认拒绝回环/私有网段), 可由设置显式放行以支持本地 Ollama。
"""
from __future__ import annotations

import ipaddress
import json
import re
import socket
import time
import uuid
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

from .cryptobox import SecretBox, SecretBoxError, get_box, mask_secret

PROVIDER_KINDS = {
    "openai_compatible": "OpenAI 兼容 (DeepSeek/硅基/Moonshot/OpenRouter/Groq/xAI...)",
    "openai_responses": "OpenAI Responses API",
    "anthropic": "Anthropic Messages API",
    "ollama": "Ollama 本地",
    "deepseek_web": "DeepSeek 网页端 (账号 token / PoW / 免费额度)",
    "ai_proxy_hub": "AI 反代统一聚合出口 (免 Key / 免 Base URL)",
}

_PROV_ID = re.compile(r"^[A-Za-z][A-Za-z0-9_.\-]{0,63}$")
_MODEL_ID = re.compile(r"^[A-Za-z][A-Za-z0-9_.:\-]{0,127}$")


class LLMError(Exception):
    """注册表层可预期的业务错误。"""


def _now() -> float:
    return time.time()


def _uid(prefix: str) -> str:
    return "%s_%s" % (prefix, uuid.uuid4().hex[:16])


# ==================================================================== SSRF 过滤
def validate_base_url(url: str, allow_private: bool = False,
                      kind: Optional[str] = None) -> str:
    """校验 base_url。默认拒绝回环/私有/链路本地网段 (SSRF 防护)。

    ``allow_private=True`` 时放行, 用于本地 Ollama / vLLM。

    ``kind='deepseek_web'`` 且主机是 DeepSeek 官方域名时跳过 DNS 检查：
    本机/VPN 的 fake-ip（如 198.18.0.18）会被 ``ipaddress`` 判为私有地址，
    导致官方域名被误杀。只放行**精确白名单**，不接受用户自定义主机。
    """
    if kind == "ai_proxy_hub":
        u_raw = (url or "").strip() or "internal://ai_proxy_hub"
        if u_raw == "internal://ai_proxy_hub":
            return u_raw
        raise LLMError("ai_proxy_hub 仅允许内置地址 internal://ai_proxy_hub")
    if not url or not isinstance(url, str):
        raise LLMError("base_url 不能为空")
    u = url.strip().rstrip("/")
    p = urlparse(u)
    if p.scheme not in ("http", "https"):
        raise LLMError("base_url 必须是 http/https, 当前=%r" % p.scheme)
    if not p.hostname:
        raise LLMError("base_url 缺少主机名")
    if p.username or p.password:
        raise LLMError("base_url 不允许内嵌账号密码 (请改用凭据池)")
    host = (p.hostname or "").lower()
    official_web = kind == "deepseek_web" and host in (
        "chat.deepseek.com", "chat.deepseek.ai", "deepseek.com")
    # SEC-32: 移除 or p.port is None，防止指向本机默认 80 端口形成 SSRF；
    # 放行内置回环反代端口：8761(DeepSeek) / 1635 / 8787-8809(Claude & Mistral) / 18610-18629(Muse2API 内置插件及冲突顺延端口)
    is_local_proxy = host in ("127.0.0.1", "localhost") and (
        p.port in (8761, 1635)
        or (p.port is not None and 8787 <= p.port <= 8809)
        or (p.port is not None and 18610 <= p.port <= 18629)
    )
    if not allow_private and not official_web and not is_local_proxy:
        try:
            infos = socket.getaddrinfo(host, p.port or (443 if p.scheme == "https" else 80),
                                       proto=socket.IPPROTO_TCP)
        except socket.gaierror as exc:
            raise LLMError("base_url 主机无法解析: %s" % exc) from None
        for info in infos:
            ip = ipaddress.ip_address(info[4][0])
            if (ip.is_private or ip.is_loopback or ip.is_link_local
                    or ip.is_multicast or ip.is_reserved or ip.is_unspecified):
                raise LLMError(
                    "拒绝内网地址 %s (防止 SSRF)。本地模型请设置 "
                    "ai.allow_private_base_url=true" % ip)
    return u


# ==================================================================== 注册表
class LLMRegistry:
    """Provider / Model / Credential 的持久化门面。"""

    def __init__(self, store, key_path: Optional[str] = None,
                 allow_private_base_url: Any = False):
        """allow_private_base_url 可传 bool 或可调用对象 (动态读设置, 无需重启)。"""
        self.store = store
        self._allow_private = allow_private_base_url
        self._box: SecretBox = get_box(key_path)

    @property
    def allow_private_base_url(self) -> bool:
        v = self._allow_private
        if callable(v):
            try:
                return bool(v())
            except Exception:
                return False
        return bool(v)

    @property
    def box(self) -> SecretBox:
        return self._box

    # ------------------------------------------------------------ 内部写
    async def _w(self, sql: str, args) -> None:
        await self.store.submit(sql, args)
        # store.submit 是批量入队, 立即 SELECT 读不到 -> 必须 flush
        await self.store.flush()

    def _jid(self, s: str) -> str:
        return json.dumps(s, ensure_ascii=False) if s is not None else None

    # ============================================================ Provider
    async def add_provider(self, name: str, base_url: str,
                           kind: str = "openai_compatible",
                           headers: Optional[Dict[str, str]] = None,
                           probe_interval_s: int = 300,
                           probe_timeout_s: int = 15,
                           probe_mode: str = "auto",
                           enabled: bool = True,
                           note: str = "",
                           provider_id: Optional[str] = None) -> Dict[str, Any]:
        if kind not in PROVIDER_KINDS:
            raise LLMError("未知 kind=%r, 可选: %s" % (kind, list(PROVIDER_KINDS)))
        if probe_mode not in ("auto", "models", "chat"):
            raise LLMError("probe_mode 必须是 auto/models/chat")
        pid = provider_id or _uid("pv")
        if not _PROV_ID.match(pid):
            raise LLMError("provider id 非法: %r" % pid)
        if self.store.query_one("SELECT id FROM llm_providers WHERE id=?", (pid,)):
            raise LLMError("provider 已存在: %s" % pid)
        if kind == "deepseek_web" and not (base_url or "").strip():
            base_url = "https://chat.deepseek.com"
        elif kind == "ai_proxy_hub" and not (base_url or "").strip():
            base_url = "internal://ai_proxy_hub"
        url = validate_base_url(base_url, self.allow_private_base_url, kind)
        t = _now()
        await self._w(
            "INSERT INTO llm_providers(id,name,kind,base_url,headers,enabled,"
            "probe_interval_s,probe_timeout_s,probe_mode,state,note,created_at,"
            "updated_at) VALUES(__PH__)",
            (pid, name or pid, kind, url, self._jid(headers or {}),
             int(enabled), int(probe_interval_s), int(probe_timeout_s),
             probe_mode, "unknown", note, t, t))
        return self.get_provider(pid)

    async def update_provider(self, pid: str, patch: Dict[str, Any]) -> Dict[str, Any]:
        cur = self.get_provider(pid)
        if not cur:
            raise LLMError("provider 不存在: %s" % pid)
        fields: Dict[str, Any] = {}
        for k in ("name", "note"):
            if k in patch:
                fields[k] = str(patch[k])
        if "enabled" in patch:
            fields["enabled"] = int(bool(patch["enabled"]))
        if "kind" in patch:
            if patch["kind"] not in PROVIDER_KINDS:
                raise LLMError("未知 kind=%r" % patch["kind"])
            fields["kind"] = patch["kind"]
        if "base_url" in patch:
            fields["base_url"] = validate_base_url(
                patch["base_url"], self.allow_private_base_url,
                str(patch.get("kind") or cur.get("kind") or ""))
            fields["state"] = "unknown"          # 改了地址要重新测活
            fields["fail_streak"] = 0
            fields["cooldown_until"] = None
        if "headers" in patch:
            fields["headers"] = self._jid(patch["headers"] or {})
        for k, lo, hi in (("probe_interval_s", 10, 86400),
                          ("probe_timeout_s", 3, 300)):
            if k in patch:
                fields[k] = max(lo, min(int(patch[k]), hi))
        if "probe_mode" in patch:
            if patch["probe_mode"] not in ("auto", "models", "chat"):
                raise LLMError("probe_mode 非法")
            fields["probe_mode"] = patch["probe_mode"]
        if not fields:
            return cur
        fields["updated_at"] = _now()
        sets = ",".join("%s=?" % k for k in fields)
        await self._w("UPDATE llm_providers SET %s WHERE id=?" % sets,
                      tuple(fields.values()) + (pid,))
        return self.get_provider(pid)

    async def delete_provider(self, pid: str) -> Dict[str, Any]:
        cur = self.get_provider(pid)
        if not cur:
            raise LLMError("provider 不存在: %s" % pid)
        n_c = len(self.list_credentials(pid))
        n_m = len(self.list_models(pid))
        await self._w("DELETE FROM llm_credentials WHERE provider_id=?", (pid,))
        await self._w("DELETE FROM llm_models WHERE provider_id=?", (pid,))
        try:
            await self._w("DELETE FROM ds_web_sessions WHERE provider_id=?", (pid,))
        except Exception:
            pass
        await self._w("DELETE FROM llm_providers WHERE id=?", (pid,))
        return {"ok": True, "deleted_provider": pid,
                "deleted_credentials": n_c, "deleted_models": n_m}

    def get_provider(self, pid: str) -> Optional[Dict[str, Any]]:
        r = self.store.query_one("SELECT * FROM llm_providers WHERE id=?", (pid,))
        if r:
            r["headers"] = _loads(r.get("headers")) or {}
            r["enabled"] = bool(r["enabled"])
            r["cooldown_active"] = bool(
                r.get("cooldown_until") and r["cooldown_until"] > _now())
        return r

    def list_providers(self) -> List[Dict[str, Any]]:
        out = []
        for r in self.store.query("SELECT * FROM llm_providers ORDER BY created_at"):
            r["headers"] = _loads(r.get("headers")) or {}
            r["enabled"] = bool(r["enabled"])
            r["cooldown_active"] = bool(
                r.get("cooldown_until") and r["cooldown_until"] > _now())
            r["model_count"] = len(self.list_models(r["id"], with_stats=False))
            r["cred_count"] = len(self.list_credentials(r["id"], with_stats=False))
            r["cred_active"] = sum(
                1 for c in self.list_credentials(r["id"], with_stats=False)
                if c["state"] == "active")
            out.append(r)
        return out

    # ============================================================ Model
    async def add_model(self, provider_id: str, model_name: str,
                        display_name: str = "", enabled: bool = False,
                        priority: int = 100, max_tokens: int = 2048,
                        temperature: float = 0.3, note: str = "",
                        model_id: Optional[str] = None
                        ) -> Dict[str, Any]:
        if not self.get_provider(provider_id):
            raise LLMError("provider 不存在: %s" % provider_id)
        if not _MODEL_ID.match(model_name or ""):
            raise LLMError("model_name 非法: %r" % model_name)
        dup = self.store.query_one(
            "SELECT id FROM llm_models WHERE provider_id=? AND model_name=?",
            (provider_id, model_name))
        if dup:
            raise LLMError("该 provider 下已存在同名模型: %s" % model_name)
        mid = model_id or _uid("md")
        if not _MODEL_ID.match(mid):
            raise LLMError("model id 非法: %r" % mid)
        t = _now()
        await self._w(
            "INSERT INTO llm_models(id,provider_id,model_name,display_name,"
            "enabled,priority,max_tokens,temperature,note,created_at,updated_at)"
            " VALUES(__PH__)",
            (mid, provider_id, model_name, display_name or model_name,
             int(enabled), int(priority), max(1, min(int(max_tokens), 200000)),
             max(0.0, min(float(temperature), 2.0)), note, t, t))
        return self.get_model(mid)

    async def update_model(self, mid: str, patch: Dict[str, Any]
                           ) -> Dict[str, Any]:
        cur = self.get_model(mid)
        if not cur:
            raise LLMError("model 不存在: %s" % mid)
        fields: Dict[str, Any] = {}
        if "enabled" in patch:
            fields["enabled"] = int(bool(patch["enabled"]))
        if "display_name" in patch:
            fields["display_name"] = str(patch["display_name"])
        if "note" in patch:
            fields["note"] = str(patch["note"])
        if "priority" in patch:
            fields["priority"] = int(patch["priority"])
        if "max_tokens" in patch:
            fields["max_tokens"] = max(1, min(int(patch["max_tokens"]), 200000))
        if "temperature" in patch:
            fields["temperature"] = max(0.0, min(float(patch["temperature"]), 2.0))
        if not fields:
            return cur
        fields["updated_at"] = _now()
        sets = ",".join("%s=?" % k for k in fields)
        await self._w("UPDATE llm_models SET %s WHERE id=?" % sets,
                      tuple(fields.values()) + (mid,))
        return self.get_model(mid)

    async def delete_model(self, mid: str) -> Dict[str, Any]:
        if not self.get_model(mid):
            raise LLMError("model 不存在: %s" % mid)
        await self._w("DELETE FROM llm_models WHERE id=?", (mid,))
        return {"ok": True, "deleted_model": mid}

    def get_model(self, mid: str) -> Optional[Dict[str, Any]]:
        r = self.store.query_one("SELECT * FROM llm_models WHERE id=?", (mid,))
        if r:
            r["enabled"] = bool(r["enabled"])
        return r

    def list_models(self, pid: str, with_stats: bool = True
                    ) -> List[Dict[str, Any]]:
        rs = self.store.query(
            "SELECT * FROM llm_models WHERE provider_id=? ORDER BY priority, created_at",
            (pid,))
        for r in rs:
            r["enabled"] = bool(r["enabled"])
        return rs

    # ============================================================ Credential
    async def add_credential(self, provider_id: str, secret: str,
                             label: str = "", weight: int = 1,
                             probe_interval_s: Optional[int] = None,
                             cred_id: Optional[str] = None) -> Dict[str, Any]:
        """导入 API Key。``secret`` 明文只在函数作用域内存在。"""
        if not self.get_provider(provider_id):
            raise LLMError("provider 不存在: %s" % provider_id)
        secret = (secret or "").strip()
        if len(secret) < 8:
            raise LLMError("API Key 长度异常 (>=8)")
        if "\n" in secret or "\r" in secret:
            secret = secret.replace("\r", "").replace("\n", "").strip()
        cid = cred_id or _uid("cr")
        tail = secret[-4:]
        # 同 provider 下 tail 重复 -> 疑似重复导入
        for c in self.list_credentials(provider_id, with_stats=False):
            if c["secret_tail"] == tail:
                raise LLMError("疑似重复的 key (尾号 %s 已存在: %s)"
                               % (tail, c["id"]))
        sealed = self._box.seal(secret, cid)
        t = _now()
        await self._w(
            "INSERT INTO llm_credentials(id,provider_id,label,secret_encrypted,"
            "secret_masked,secret_tail,state,weight,probe_interval_s,created_at,"
            "updated_at) VALUES(__PH__)",
            (cid, provider_id, label or ("key-" + tail),
             sealed, mask_secret(secret), tail, "active",
             max(1, min(int(weight), 100)),
             int(probe_interval_s) if probe_interval_s else None, t, t))
        return self.get_credential(cid)

    async def replace_credential(self, cid: str, secret: str) -> Dict[str, Any]:
        """轮换某个 key 的明文 (重新加密, 重置状态)。"""
        cur = self.get_credential(cid)
        if not cur:
            raise LLMError("credential 不存在: %s" % cid)
        secret = (secret or "").strip()
        if len(secret) < 8:
            raise LLMError("API Key 长度异常 (>=8)")
        sealed = self._box.seal(secret, cid)
        await self._w(
            "UPDATE llm_credentials SET secret_encrypted=?,secret_masked=?,"
            "secret_tail=?,state='active',fail_count=0,cooldown_until=NULL,"
            "last_error_kind=NULL,updated_at=? WHERE id=?",
            (sealed, mask_secret(secret), secret[-4:], _now(), cid))
        return self.get_credential(cid)

    async def set_credential_state(self, cid: str, state: str,
                                   reason: str = "") -> Dict[str, Any]:
        if state not in ("active", "cooldown", "revoked"):
            raise LLMError("state 必须是 active/cooldown/revoked")
        await self._w(
            "UPDATE llm_credentials SET state=?,note_reason=?,updated_at=? "
            "WHERE id=?", (state, reason, _now(), cid))
        return self.get_credential(cid)

    async def delete_credential(self, cid: str) -> Dict[str, Any]:
        if not self.get_credential(cid):
            raise LLMError("credential 不存在: %s" % cid)
        await self._w("DELETE FROM llm_credentials WHERE id=?", (cid,))
        try:
            await self._w("DELETE FROM ds_web_sessions WHERE credential_id=?",
                          (cid,))
        except Exception:
            pass
        return {"ok": True, "deleted_credential": cid}

    def get_credential(self, cid: str) -> Optional[Dict[str, Any]]:
        """**不含明文**。"""
        r = self.store.query_one(
            "SELECT id,provider_id,label,secret_masked,secret_tail,state,weight,"
            "fail_count,cooldown_until,probe_interval_s,total_calls,"
            "total_prompt_tokens,total_completion_tokens,last_http_status,"
            "last_error_kind,last_ok_at,last_fail_at,created_at,updated_at "
            "FROM llm_credentials WHERE id=?", (cid,))
        if r:
            r["cooldown_active"] = bool(
                r.get("cooldown_until") and r["cooldown_until"] > _now())
        return r

    def list_credentials(self, pid: str, with_stats: bool = True
                         ) -> List[Dict[str, Any]]:
        rs = self.store.query(
            "SELECT id,provider_id,label,secret_masked,secret_tail,state,weight,"
            "fail_count,cooldown_until,probe_interval_s,total_calls,"
            "total_prompt_tokens,total_completion_tokens,last_http_status,"
            "last_error_kind,last_ok_at,last_fail_at,created_at,updated_at "
            "FROM llm_credentials WHERE provider_id=? ORDER BY created_at", (pid,))
        for r in rs:
            r["cooldown_active"] = bool(
                r.get("cooldown_until") and r["cooldown_until"] > _now())
        return rs

    def list_all_credentials(self) -> List[Dict[str, Any]]:
        out = []
        for p in self.list_providers():
            for c in self.list_credentials(p["id"]):
                c["provider_name"] = p["name"]
                out.append(c)
        return out

    def reveal_credential(self, cid: str) -> str:
        """**唯一**会返回明文的入口。调用方必须写审计日志。"""
        row = self.store.query_one(
            "SELECT secret_encrypted FROM llm_credentials WHERE id=?", (cid,))
        if not row:
            raise LLMError("credential 不存在: %s" % cid)
        try:
            return self._box.open(row["secret_encrypted"], cid)
        except SecretBoxError as exc:
            raise LLMError("解密失败: %s" % exc) from None

    # ============================================================ 兜底链
    def resolve_chain(self, only_ids: Optional[List[str]] = None
                      ) -> List[Dict[str, Any]]:
        """按 priority 升序返回**当前可立刻使用**的模型。

        过滤: provider 禁用/熔断中 -> 跳过; provider 无 active key -> 跳过;
              model 禁用 -> 跳过。
        """
        t = _now()
        chain: List[Dict[str, Any]] = []
        for p in self.store.query(
                "SELECT * FROM llm_providers ORDER BY created_at"):
            if not p["enabled"]:
                continue
            if p["cooldown_until"] and p["cooldown_until"] > t:
                continue
            creds = [c for c in self.list_credentials(p["id"])
                     if c["state"] == "active"
                     and not (c["cooldown_until"] and c["cooldown_until"] > t)]
            if not creds:
                continue
            models = self.list_models(p["id"])
            for m in models:
                if not m["enabled"]:
                    continue
                if only_ids and m["id"] not in only_ids:
                    continue
                chain.append({
                    "model_id": m["id"], "model_name": m["model_name"],
                    "display_name": m["display_name"] or m["model_name"],
                    "provider_id": p["id"], "provider_name": p["name"],
                    "kind": p["kind"], "base_url": p["base_url"],
                    "headers": _loads(p.get("headers")) or {},
                    "priority": m["priority"], "max_tokens": m["max_tokens"],
                    "temperature": m["temperature"],
                    "usable_keys": len(creds),
                })
        chain.sort(key=lambda x: (x["priority"], x["provider_id"], x["model_id"]))
        return chain

    def chain_preview(self) -> List[Dict[str, Any]]:
        """带**不可用原因**的完整视图 (供 UI 灰显)。"""
        t = _now()
        out = []
        for p in self.store.query("SELECT * FROM llm_providers ORDER BY created_at"):
            creds = self.list_credentials(p["id"])
            for m in self.list_models(p["id"]):
                act = [c for c in creds if c["state"] == "active"
                       and not (c["cooldown_until"] and c["cooldown_until"] > t)]
                why = None
                if not p["enabled"]:
                    why = "provider 已禁用"
                elif p["cooldown_until"] and p["cooldown_until"] > t:
                    why = "provider 熔断中"
                elif not m["enabled"]:
                    why = "模型未勾选"
                elif not act:
                    why = "无可用 key (%d 总 / %d 封禁 / %d 冷却)" % (
                        len(creds), sum(1 for c in creds if c["state"] == "revoked"),
                        sum(1 for c in creds if c["cooldown_until"]
                            and c["cooldown_until"] > t))
                out.append({
                    "model_id": m["id"], "model_name": m["model_name"],
                    "display_name": m["display_name"] or m["model_name"],
                    "provider_id": p["id"], "provider_name": p["name"],
                    "provider_enabled": bool(p["enabled"]),
                    "model_enabled": bool(m["enabled"]),
                    "priority": m["priority"], "usable_keys": len(act),
                    "total_keys": len(creds),
                    "available": why is None, "unavailable_reason": why,
                    "total_calls": m["total_calls"], "total_tokens": m["total_tokens"],
                    "fail_count": m["fail_count"],
                })
        out.sort(key=lambda x: (x["priority"], x["model_id"]))
        return out

    # ============================================================ 统计
    def stats(self) -> Dict[str, Any]:
        pv = self.store.query_one(
            "SELECT COUNT(*) n FROM llm_providers")["n"]
        pe = self.store.query_one(
            "SELECT COUNT(*) n FROM llm_providers WHERE enabled=1")["n"]
        md = self.store.query_one("SELECT COUNT(*) n FROM llm_models")["n"]
        me = self.store.query_one(
            "SELECT COUNT(*) n FROM llm_models WHERE enabled=1")["n"]
        cd = self.store.query_one("SELECT COUNT(*) n FROM llm_credentials")["n"]
        ca = self.store.query_one(
            "SELECT COUNT(*) n FROM llm_credentials WHERE state='active'")["n"]
        row = self.store.query_one(
            "SELECT COALESCE(SUM(total_calls),0) calls,"
            "COALESCE(SUM(total_prompt_tokens),0) pt,"
            "COALESCE(SUM(total_completion_tokens),0) ct "
            "FROM llm_credentials")
        mtok = self.store.query_one(
            "SELECT COALESCE(SUM(total_tokens),0) n FROM llm_models")["n"]
        return {
            "providers": pv, "providers_enabled": pe,
            "models": md, "models_enabled": me,
            "credentials": cd, "credentials_active": ca,
            "credentials_revoked": self.store.query_one(
                "SELECT COUNT(*) n FROM llm_credentials WHERE state='revoked'")["n"],
            "credentials_cooldown": self.store.query_one(
                "SELECT COUNT(*) n FROM llm_credentials "
                "WHERE state='cooldown'")["n"],
            "total_calls": row["calls"], "prompt_tokens": row["pt"],
            "completion_tokens": row["ct"],
            "model_tokens": mtok,
            "chain_length": len(self.resolve_chain()),
        }

    def probe_log(self, limit: int = 100, target_id: Optional[str] = None
                  ) -> List[Dict[str, Any]]:
        if target_id:
            return self.store.query(
                "SELECT * FROM llm_probe_log WHERE target_id=? "
                "ORDER BY ts DESC LIMIT ?", (target_id, limit))
        return self.store.query(
            "SELECT * FROM llm_probe_log ORDER BY ts DESC LIMIT ?", (limit,))

    async def log_probe(self, target_type: str, target_id: str, ok: bool,
                        http_status: Optional[int] = None,
                        latency_ms: Optional[float] = None,
                        error_kind: str = "", message: str = "",
                        step: str = "", max_len: int = 300) -> None:
        from .cryptobox import redact
        await self._w(
            "INSERT INTO llm_probe_log(ts,target_type,target_id,ok,http_status,"
            "latency_ms,error_kind,step,message) VALUES(__PH__)",
            (_now(), target_type, target_id, int(ok), http_status,
             round(latency_ms, 1) if latency_ms is not None else None,
             error_kind or None, step or None,
             redact(message or "")[:max_len] or None))

    async def delete_probe_log(self) -> Dict[str, Any]:
        await self._w("DELETE FROM llm_probe_log WHERE 1=1", ())
        return {"ok": True}


def _loads(s):
    if not s:
        return None
    try:
        return json.loads(s)
    except Exception:
        return None