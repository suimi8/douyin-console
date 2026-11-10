# -*- coding: utf-8 -*-
"""DeepSeek 网页端 API 客户端(纯封装, 不含 OpenAI 转换)。

基于 HAR 抓包逆向的协议:
  - create_pow_challenge -> wasm PoW 求解 -> x-ds-pow-response 头
  - chat_session/create -> chat_session_id
  - chat/completion (SSE)
  - file/upload_file (multipart)
  - client/settings (获取模型/开关配置)

网络层: 使用 curl_cffi 模拟 Chrome TLS 指纹(DeepSeek WAF 会拦截 httpx 默认指纹),
并内置自动重试(SSL 断连等网络错误)。
"""
from __future__ import annotations

import json
import os
import threading
import time
import uuid
from typing import Any, Iterator, Optional

from curl_cffi import CurlECode
from curl_cffi import requests as cffi_requests

from .pow import get_solver

BASE_URL = "https://chat.deepseek.com"
HIF_LEIM_URL = "https://hif-leim.deepseek.com/query"
HIF_DLIQ_URL = "https://hif-dliq.deepseek.com/query"

CLIENT_VERSION = "2.3.0"
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/151.0.0.0 Safari/537.36 Edg/151.0.0.0"
)


class DeepSeekError(Exception):
    """上游错误(含 HTTP 状态与响应体)。error_type: rate_limited/invalid_token/banned/other"""

    def __init__(self, message: str, status: int = 0, body: str = "",
                 error_type: str = "other"):
        super().__init__(message)
        self.status = status
        self.body = body
        self.error_type = error_type


FAILOVER_TYPES = ("rate_limited", "invalid_token", "banned")


def classify_error(message: str, status: int = 0, body: str = "") -> str:
    """根据错误信息/状态码分类: HTTP 状态码优先, 无有效状态码时回退文案匹配。

    - 429 → rate_limited / 401 → invalid_token / 403 → banned
    - 其余 4xx/5xx → other(状态码已明确, 不再依赖文案猜测)
    - status=0(无状态码)或 200(业务码 code!=0, 错误信息在响应体)→ 按中文/关键词回退
    """
    if status == 429:
        return "rate_limited"
    if status == 401:
        return "invalid_token"
    if status == 403:
        return "banned"
    if 400 <= status < 600:
        return "other"
    m = f"{message} {body}".lower()
    if "rate_limit" in m or "频繁" in m or "过于频繁" in m or "稍后重试" in m:
        return "rate_limited"
    if "invalid_token" in m or "missing token" in m or ("登录" in m and "失效" in m):
        return "invalid_token"
    if "banned" in m or "muted" in m or "封禁" in m or "暂停" in m:
        return "banned"
    return "other"


def _peek_first_line(resp) -> Optional[bytes]:
    """预读流式响应的第一行非空内容(用于识别 HTTP 200 的 JSON 业务错误)。

    返回原始字节; 若流为空或读取异常返回 None。预读的行由 StreamResp 缓存后
    继续按原顺序输出, 不影响后续 SSE 解析。
    """
    try:
        for line in resp.iter_lines():
            b = line if isinstance(line, bytes) else str(line).encode("utf-8")
            if b.strip():
                return b
    except Exception:
        return None
    return None


def _biz_error_from_line(line: bytes) -> Optional[tuple[str, str]]:
    """判断预读行是否为 DeepSeek 的业务错误 JSON。

    DeepSeek 在会话失效/参数错误时会返回 HTTP 200 + 普通 JSON(不是 SSE), 两种形态:
        {"code":0,"msg":"","data":{"biz_code":1,"biz_msg":"invalid chat session id",...}}
        {"code":40003,"msg":"...","data":null}
    这类响应若不识别会被当成空流, 表现为"回答为空且 finish_reason=length"。
    返回 (错误码, 错误信息); 非业务错误返回 None。
    """
    s = line.decode("utf-8", errors="replace").strip()
    if not s.startswith("{"):
        return None
    try:
        obj = json.loads(s)
    except Exception:
        return None
    if not isinstance(obj, dict):
        return None
    data = obj.get("data") if isinstance(obj.get("data"), dict) else {}
    biz = data.get("biz_code") or 0
    if biz:
        msg = str(data.get("biz_msg") or obj.get("msg") or "上游业务错误")
        return str(biz), msg
    code = obj.get("code")
    if code not in (0, None):
        msg = str(obj.get("msg") or "上游业务错误")
        return str(code), msg
    return None


class StreamResp:
    """curl_cffi 流式响应包装, 提供 httpx 风格的 iter_text/read/close。"""

    def __init__(self, resp, pending: Optional[list[bytes]] = None):
        self._resp = resp
        self._pending: list[bytes] = list(pending or [])
        self.status_code = resp.status_code
        self._full: Optional[bytes] = None

    def iter_text(self) -> Iterator[str]:
        if self._full is not None:
            yield self._full.decode("utf-8", errors="replace")
            return
        for b in self._pending:
            yield (b + b"\n").decode("utf-8", errors="replace")
        self._pending.clear()
        # curl_cffi 的 iter_lines 是真流式(iter_content 会整体缓冲)
        for line in self._resp.iter_lines():
            b = line if isinstance(line, bytes) else str(line).encode("utf-8")
            yield (b + b"\n").decode("utf-8", errors="replace")

    def read(self) -> bytes:
        if self._full is None:
            parts = list(self._pending)
            self._pending.clear()
            for line in self._resp.iter_lines():
                b = line if isinstance(line, bytes) else str(line).encode("utf-8")
                parts.append(b + b"\n")
            self._full = b"".join(parts)
        return self._full

    @property
    def text(self) -> str:
        return self.read().decode("utf-8", errors="replace")

    def close(self):
        try:
            self._resp.close()
        except Exception:
            pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


class DeepSeekClient:
    def __init__(self, cookie: str = "", token: str = "", timeout: float = 120.0):
        self.cookie = cookie.strip()
        self.token = token.strip()
        self._timeout = timeout
        self._hif_cache: dict[str, tuple[str, float]] = {}
        self._hif_lock = threading.Lock()
        self._client = cffi_requests.Session(impersonate="chrome131")
        self._pow_lock = threading.Lock()
        self._pow_cache: dict[str, dict] = {}  # target_path -> challenge 对象
        if self.cookie:
            # 自动补齐游客/WAF cookie(华为云 WAF 防护), 提高成功率
            self._fetch_anon_cookie()

    def _fetch_anon_cookie(self):
        """访问主页获取 WAF/游客 cookie 并合并进请求 cookie。失败忽略。"""
        try:
            resp = self._client.get(BASE_URL + "/", timeout=15)
            resp.raise_for_status()
            anon = "; ".join(f"{k}={v}" for k, v in resp.cookies.items())
            if anon:
                self.cookie = self.cookie.rstrip(";") + "; " + anon
        except Exception:
            pass

    # ------------------------------------------------------------ 基础
    def _base_headers(self, referer: str = "") -> dict[str, str]:
        h = {
            "accept": "*/*",
            "accept-language": "zh-CN,zh;q=0.9,en-US;q=0.8,en;q=0.7,en-GB;q=0.6",
            "origin": BASE_URL,
            "priority": "u=1, i",
            "referer": referer or f"{BASE_URL}/",
            "user-agent": USER_AGENT,
            "x-client-bundle-id": "com.deepseek.chat",
            "x-client-locale": "zh_CN",
            "x-client-platform": "web",
            "x-client-timezone-offset": "28800",
            "x-client-version": CLIENT_VERSION,
        }
        if self.token:
            h["authorization"] = f"Bearer {self.token}"
        if self.cookie:
            h["cookie"] = self.cookie
        return h

    def _request_json(self, method: str, path: str, payload: Any,
                      headers: Optional[dict] = None) -> dict:
        url = BASE_URL + path
        h = self._base_headers()
        if headers:
            h.update(headers)
        resp = self._retry_network(
            lambda: self._client.post(url, headers=h, json=payload,
                                      timeout=self._timeout)
            if method != "GET" else
            self._client.get(url, headers=h, params=payload, timeout=self._timeout)
        )
        if resp.status_code != 200:
            body_txt = resp.text[:500]
            raise DeepSeekError(
                f"上游 {path} HTTP {resp.status_code}", resp.status_code, body_txt,
                error_type=classify_error(body_txt, resp.status_code),
            )
        try:
            data = resp.json()
        except Exception:
            raise DeepSeekError(f"上游 {path} 非 JSON 响应", resp.status_code, resp.text[:500])
        if data.get("code") != 0:
            body_txt = json.dumps(data, ensure_ascii=False)[:500]
            raise DeepSeekError(
                f"上游 {path} code={data.get('code')} msg={data.get('msg')}",
                resp.status_code, body_txt,
                error_type=classify_error(body_txt, resp.status_code),
            )
        # 部分接口错误放在 data.biz_code(顶层 code 仍为 0), 例如会话失效
        biz = data.get("data")
        if isinstance(biz, dict) and biz.get("biz_code"):
            body_txt = json.dumps(data, ensure_ascii=False)[:500]
            raise DeepSeekError(
                f"上游 {path} biz_code={biz.get('biz_code')} "
                f"msg={biz.get('biz_msg')}",
                resp.status_code, body_txt,
                error_type=classify_error(body_txt, resp.status_code),
            )
        return data.get("data") or {}

    _CONNECT_PHASE_CODES = (
        CurlECode.COULDNT_RESOLVE_HOST,  # 6:  DNS 解析失败, 从未建立连接
        CurlECode.COULDNT_CONNECT,       # 7:  TCP/TLS 连接建立失败(拒绝/不可达等)
        CurlECode.SSL_CONNECT_ERROR,     # 35: TLS 握手阶段失败
    )

    @staticmethod
    def _is_connect_error(e: Exception) -> bool:
        """判断异常是否属于连接阶段错误(请求确定尚未真正发出/未到达服务端)。

        按 curl_cffi 的错误码判定, 不用文案匹配: 文案匹配会把 "Recv failure:
        Connection was reset" / "Send failure: Connection was reset" /
        "Connection died, tried N times" 这类读/写阶段错误误判成连接错误(文案里
        含 "connection" 子串, 命中旧版对 "connect" 的子串匹配)。

        curl_cffi(0.15.0) 的 Session.post/get 在 libcurl perform() 失败时统一走
        requests/session.py 的 `code2error(e.code, str(e))`, 把 curl.CurlError
        包装成 requests.exceptions.RequestException 子类再 raise, 构造签名固定是
        (msg, code, response); code 就是 libcurl 的 CURLcode 数值, 由基类
        curl.CurlError.__init__ 存进 self.code(默认 0, 见 curl.py)。据此可精确区分
        阶段, 只把"确定还没把请求发出去"的三种错误当作连接错误:
          - COULDNT_RESOLVE_HOST(6):  DNS 解析失败
          - COULDNT_CONNECT(7):       TCP/TLS 连接建立失败
          - SSL_CONNECT_ERROR(35):    TLS 握手阶段失败
        RECV_ERROR(56)/SEND_ERROR(55)/GOT_NOTHING(52) 发生在连接建立之后, 请求可能
        已经到达上游, 故意不纳入; OPERATION_TIMEDOUT(28) 既可能是连接超时也可能是
        总读超时(libcurl 不区分), 同样故意不纳入。

        权衡: 若异常没有 .code(非 curl_cffi 抛出)或 code 不在上述集合, 一律判定为
        "非连接错误"(不重试), 不回退到文案猜测。对 completion() 这种非幂等请求,
        误判"不重试"最多让用户手动重发一次, 误判"重试"会让上游在同一个
        chat_session 里重复生成一遍内容——两种误判代价不对等, 必须偏向保守。
        """
        code = getattr(e, "code", None)
        return code in DeepSeekClient._CONNECT_PHASE_CODES

    def _retry_network(self, fn, retries: int = 3, retry_on_read: bool = True):
        """网络错误自动重试(SSL EOF / 断连等)。业务错误直接抛出。

        retry_on_read=True : 读阶段错误也重试(普通请求幂等)。
        retry_on_read=False: 仅连接阶段错误重试; 请求已发出后的读阶段错误不重试,
                             防止 completion 流重试导致上游重复生成内容。
        """
        last = None
        for i in range(retries):
            try:
                return fn()
            except DeepSeekError:
                raise
            except Exception as e:
                last = e
                if not retry_on_read and not self._is_connect_error(e):
                    break
                time.sleep(0.4 * (i + 1))
        raise last

    # ------------------------------------------------------------ hif 头(best-effort)
    def _fetch_hif(self, key: str, url: str) -> Optional[str]:
        now = time.time()
        with self._hif_lock:
            cached = self._hif_cache.get(key)
            if cached and cached[1] > now:
                return cached[0]
        try:
            resp = self._client.get(url, headers=self._base_headers(), timeout=10)
            if resp.status_code != 200:
                return None
            ttl = 600.0
            try:
                ttl = float(resp.headers.get("x-hif-ttl", "600") or 600)
            except ValueError:
                pass
            value = resp.json().get("data", {}).get("biz_data", {}).get("value")
            if not value:
                return None
            with self._hif_lock:
                self._hif_cache[key] = (value, now + max(ttl, 1.0))
            return value
        except Exception:
            return None

    def hif_headers(self) -> dict[str, str]:
        out: dict[str, str] = {}
        leim = self._fetch_hif("leim", HIF_LEIM_URL)
        if leim:
            out["x-hif-leim"] = leim
        dliq = self._fetch_hif("dliq", HIF_DLIQ_URL)
        if dliq:
            out["x-hif-dliq"] = dliq
        return out

    # ------------------------------------------------------------ PoW
    def _get_challenge(self, target_path: str, force: bool = False) -> dict:
        # 锁内只做缓存查/写; 网络请求移出锁外, 降低并发请求的串行化
        if not force:
            with self._pow_lock:
                cached = self._pow_cache.get(target_path)
                # expire_at 是毫秒, 提前 60s 过期
                if cached and cached["expire_at"] - time.time() * 1000 > 60_000:
                    return cached
        data = self._request_json(
            "POST", "/api/v0/chat/create_pow_challenge", {"target_path": target_path}
        )
        ch = data.get("biz_data", {}).get("challenge")
        if not ch:
            raise DeepSeekError("PoW 挑战响应缺少 challenge")
        with self._pow_lock:
            self._pow_cache[target_path] = ch
        return ch

    def pow_headers(self, target_path: str = "/api/v0/chat/completion") -> dict[str, str]:
        # 每次强制新建 challenge(服务端要求一次性使用, 复用会 INVALID_POW_RESPONSE)
        ch = self._get_challenge(target_path, force=True)
        solver = get_solver()
        header = solver.pow_header(
            ch["challenge"], ch["salt"], ch["expire_at"],
            difficulty=ch.get("difficulty", 144000),
            signature=ch.get("signature", ""),
            target_path=ch.get("target_path", target_path),
        )
        return {"x-ds-pow-response": header}

    # ------------------------------------------------------------ 会话
    def create_session(self) -> str:
        data = self._request_json("POST", "/api/v0/chat_session/create", {})
        sess = data.get("biz_data", {}).get("chat_session")
        if not sess or not sess.get("id"):
            raise DeepSeekError("会话创建失败: 缺少 chat_session.id")
        return sess["id"]

    def delete_session(self, chat_session_id: str):
        try:
            self._request_json(
                "POST", "/api/v0/chat_session/delete",
                {"chat_session_id": chat_session_id},
            )
        except DeepSeekError:
            pass

    # ------------------------------------------------------------ 对话
    def _completion_body(self, chat_session_id: str, prompt: str,
                         model_type: str, thinking_enabled: bool,
                         search_enabled: bool, ref_file_ids: Optional[list],
                         parent_message_id: Any, action: Any, preempt: bool) -> dict:
        return {
            "chat_session_id": chat_session_id,
            "parent_message_id": parent_message_id,
            "model_type": model_type,
            "prompt": prompt,
            "ref_file_ids": ref_file_ids or [],
            "thinking_enabled": thinking_enabled,
            "search_enabled": search_enabled,
            "action": action,
            "preempt": preempt,
        }

    def completion(self, chat_session_id: str, prompt: str,
                   model_type: str = "default",
                   thinking_enabled: bool = True,
                   search_enabled: bool = True,
                   ref_file_ids: Optional[list] = None,
                   parent_message_id: Any = None,
                   action: Any = None,
                   preempt: bool = False) -> StreamResp:
        """发送 completion, 返回可流式读取的 StreamResp。"""
        headers = self._base_headers(
            referer=f"{BASE_URL}/a/chat/s/{chat_session_id}"
        )
        headers.update(self.hif_headers())
        headers.update(self.pow_headers("/api/v0/chat/completion"))
        headers["content-type"] = "application/json"
        body = self._completion_body(chat_session_id, prompt, model_type,
                                     thinking_enabled, search_enabled,
                                     ref_file_ids, parent_message_id, action, preempt)
        resp = self._retry_network(lambda: self._client.post(
            BASE_URL + "/api/v0/chat/completion", headers=headers, json=body,
            timeout=self._timeout, stream=True), retry_on_read=False)
        if resp.status_code != 200:
            body_txt = resp.text[:500]
            resp.close()
            raise DeepSeekError(
                f"completion HTTP {resp.status_code}", resp.status_code, body_txt,
                error_type=classify_error(body_txt, resp.status_code),
            )
        # 预读首行: 会话失效等业务错误是 HTTP 200 + 普通 JSON(非 SSE),
        # 必须在交给 SSE 解析前识别并抛错, 否则会被当成空流(回答为空)。
        first = _peek_first_line(resp)
        if first is not None:
            err = _biz_error_from_line(first)
            if err is not None:
                biz_code, msg = err
                resp.close()
                low = msg.lower()
                et = ("session_invalid"
                      if "session" in low and ("invalid" in low or "expired" in low)
                      else "other")
                raise DeepSeekError(
                    f"上游业务错误(biz_code={biz_code}): {msg}", 200,
                    first.decode("utf-8", errors="replace")[:500], error_type=et,
                )
        return StreamResp(resp, [first] if first is not None else [])

    # ------------------------------------------------------------ 设置/模型
    def settings(self, scope: str = "model") -> dict:
        did = str(uuid.uuid4())
        data = self._request_json(
            "GET", "/api/v0/client/settings",
            {"did": did, "scope": scope},
        )
        return data.get("biz_data", {}).get("settings") or {}

    def fetch_models(self) -> list[dict]:
        """从网页端获取完整模型配置(scope=model)。"""
        settings = self.settings("model")
        mcs = settings.get("model_configs", {}).get("value") or []
        out = []
        for m in mcs:
            ff = m.get("file_feature") or {}
            out.append({
                "model_type": m.get("model_type", ""),
                "name": m.get("name", ""),
                "description": m.get("description", ""),
                "welcome_msg": m.get("welcome_msg", ""),
                "is_default": bool(m.get("is_default")),
                "enabled": bool(m.get("enabled")),
                "switchable": bool(m.get("switchable")),
                "edit_quota": m.get("edit_quota"),
                "regenerate_quota": m.get("regenerate_quota"),
                "input_character_limit": m.get("input_character_limit"),
                "supports_search": m.get("search_feature") is not None,
                "supports_think": m.get("think_feature") is not None,
                "supports_file": bool(ff),
                "file_feature": {
                    "token_limit": ff.get("token_limit"),
                    "max_input_file_count": ff.get("max_input_file_count"),
                    "max_upload_file_size": ff.get("max_upload_file_size"),
                    "support_file_exts": ff.get("support_file_exts", [])[:50],
                } if ff else None,
            })
        return out

    def completion_stream(self, chat_session_id: str, prompt: str,
                          model_type: str = "default",
                          thinking_enabled: bool = True,
                          search_enabled: bool = True,
                          ref_file_ids: Optional[list] = None,
                          parent_message_id: Any = None) -> StreamResp:
        """原生 completion(未转换), 返回流式 StreamResp(DeepSeek 原始 SSE)。"""
        return self.completion(
            chat_session_id, prompt, model_type=model_type,
            thinking_enabled=thinking_enabled, search_enabled=search_enabled,
            ref_file_ids=ref_file_ids, parent_message_id=parent_message_id,
        )

    # ------------------------------------------------------------ 文件
    def upload_file(self, file_bytes: bytes, filename: str,
                    content_type: str = "application/octet-stream") -> dict:
        headers = self._base_headers()
        headers.update(self.hif_headers())
        headers.update(self.pow_headers("/api/v0/file/upload_file"))
        headers["x-file-size"] = str(len(file_bytes))
        # 注意: curl_cffi 不支持 files=, multipart 需用 CurlMime 对象
        from curl_cffi import CurlMime
        mime = CurlMime()
        mime.addpart(name="file", filename=filename, content_type=content_type,
                     data=file_bytes)
        resp = self._retry_network(lambda: self._client.post(
            BASE_URL + "/api/v0/file/upload_file", headers=headers,
            multipart=mime, timeout=self._timeout))
        if resp.status_code != 200:
            raise DeepSeekError(
                f"upload_file HTTP {resp.status_code}", resp.status_code, resp.text[:500]
            )
        data = resp.json()
        if data.get("code") != 0:
            raise DeepSeekError(f"upload_file code={data.get('code')}",
                                resp.status_code, resp.text[:500])
        return data.get("data", {}).get("biz_data") or {}

    def close(self):
        try:
            self._client.close()
        except Exception:
            pass


# 说明: 原项目的 token.txt 单例已移除。
# 本项目由 LLMRegistry 的 credential 统一保管 token, 每个 credential 一个
# DeepSeekClient 实例(见 adapter.py), 避免全局单例把不同账号串在一起。
