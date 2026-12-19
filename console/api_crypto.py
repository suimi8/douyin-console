# -*- coding: utf-8 -*-
"""全量端到端混合加密体系 (RSA-OAEP-256 + AES-256-GCM)。

安全设计:
1. 非对称协商 (RSA-OAEP SHA-256): 服务端私钥保存在服务端本地/内存，公钥下发前端。
   前端为每次请求动态生成单次使用的一过性 256 位 AES-GCM 密钥，并用 RSA 公钥加密。
2. 对称流加密 (AES-256-GCM): 包含 12 字节独立随机 Nonce/IV 与 GCM 认证 Tag。
   所有请求 Payload 与响应 Response 密文在网络层均为 Base64 杂凑串。
3. 防重放攻击: 密文包携带服务端时间戳校验，超过 120 秒直接丢弃。
4. 防嗅探与防逆向: 即使通过 Charles/Fiddler/Burp Suite 配置伪根证书嗅探 HTTPS，
   看到的全部是无解密文；配合前端代码混淆与反调试，极大化逆向破译门槛。
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import math
import secrets
import threading
import time
from collections import OrderedDict
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .cryptobox import secure_file_permissions

logger = logging.getLogger("console.api_crypto")

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_KEY_DIR = REPO_ROOT / "console" / "data"


class ApiCryptoManager:
    """服务端 RSA 密钥对与加解密管理器。"""

    def __init__(self, key_dir: Optional[Path] = None):
        self.key_dir = Path(key_dir or DEFAULT_KEY_DIR)
        self.key_dir.mkdir(parents=True, exist_ok=True)
        self.private_key_path = self.key_dir / "api_rsa_private.pem"
        self.public_key_path = self.key_dir / "api_rsa_public.pem"
        self._private_key: Optional[rsa.RSAPrivateKey] = None
        self._public_key: Optional[rsa.RSAPublicKey] = None
        self._spki_b64: str = ""
        self._pem: str = ""
        self.load_or_generate()

    def load_or_generate(self) -> None:
        """加载已存在的 RSA 密钥对，不存在时使用 CSPRNG 自动生成 2048 位密钥对。"""
        if self.private_key_path.exists() and self.public_key_path.exists():
            try:
                with open(self.private_key_path, "rb") as f:
                    self._private_key = serialization.load_pem_private_key(
                        f.read(), password=None
                    )
                with open(self.public_key_path, "rb") as f:
                    self._public_key = serialization.load_pem_public_key(f.read())
                logger.info("[api_crypto] 已加载现有 RSA 密钥对")
            except Exception as e:
                logger.warning("[api_crypto] 加载现有 RSA 失败，重新生成: %s", e)
                self._generate_new()
        else:
            self._generate_new()

        assert self._public_key is not None
        spki_der = self._public_key.public_bytes(
            encoding=serialization.Encoding.DER,
            format=serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        self._spki_b64 = base64.b64encode(spki_der).decode("ascii")
        self._pem = self._public_key.public_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PublicFormat.SubjectPublicKeyInfo,
        ).decode("utf-8")

    def _generate_new(self) -> None:
        """生成新的 2048 位 RSA 密钥对并持久化。"""
        self._private_key = rsa.generate_private_key(
            public_exponent=65537, key_size=2048
        )
        self._public_key = self._private_key.public_key()
        priv_pem = self._private_key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        )
        pub_pem = self._public_key.public_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        with open(self.private_key_path, "wb") as f:
            f.write(priv_pem)
        secure_file_permissions(self.private_key_path)
        with open(self.public_key_path, "wb") as f:
            f.write(pub_pem)
        logger.info("[api_crypto] 已生成新 RSA 密钥对并保存至 %s", self.private_key_path)

    @property
    def public_key_spki_b64(self) -> str:
        """供前端 Web Crypto API (SubtleCrypto.importKey) 使用的 SPKI Base64 格式。"""
        return self._spki_b64

    @property
    def public_key_pem(self) -> str:
        """PEM 格式公钥。"""
        return self._pem

    def decrypt_aes_key(self, enc_key_b64: str) -> bytes:
        """使用服务端 RSA 私钥解密客户端上送的 AES-256 密钥。"""
        if not self._private_key:
            raise ValueError("RSA 私钥未初始化")
        enc_bytes = base64.b64decode(enc_key_b64)
        return self._private_key.decrypt(
            enc_bytes,
            padding.OAEP(
                mgf=padding.MGF1(algorithm=hashes.SHA256()),
                algorithm=hashes.SHA256(),
                label=None,
            ),
        )

    def decrypt_payload(
        self,
        aes_key: bytes,
        iv_b64: str,
        ciphertext_b64: str,
        aad: Optional[bytes] = None,
    ) -> bytes:
        """使用 AES-256-GCM 解密请求负载明文（支持可选 AAD 绑定）。"""
        iv = base64.b64decode(iv_b64)
        ciphertext = base64.b64decode(ciphertext_b64)
        aesgcm = AESGCM(aes_key)
        return aesgcm.decrypt(iv, ciphertext, aad)

    def encrypt_payload(self, aes_key: bytes, plaintext: bytes) -> Tuple[str, str]:
        """使用 AES-256-GCM 加密返回响应负载，返回 (base64_iv, base64_ciphertext)。"""
        iv = secrets.token_bytes(12)
        aesgcm = AESGCM(aes_key)
        ciphertext = aesgcm.encrypt(iv, plaintext, None)
        return (
            base64.b64encode(iv).decode("ascii"),
            base64.b64encode(ciphertext).decode("ascii"),
        )


# 单例全局密钥管理器
_CRYPTO_MANAGER: Optional[ApiCryptoManager] = None


def get_crypto_manager() -> ApiCryptoManager:
    global _CRYPTO_MANAGER
    if _CRYPTO_MANAGER is None:
        _CRYPTO_MANAGER = ApiCryptoManager()
    return _CRYPTO_MANAGER


# 豁免端点（公钥获取、纯健康检测或静态资源）
EXEMPT_PATHS = {
    "/api/security/public_key",
    "/api/health",
    "/favicon.ico",
}

_REPLAY_CACHE: "OrderedDict[str, float]" = OrderedDict()
_REPLAY_LOCK = threading.Lock()
_REPLAY_MAX = 10000
_REPLAY_TTL = 120.0

# MED-04: 认证前 RSA/AES 握手失败每 IP 限速器 (>30次/分钟 -> 429)，防 CPU DoS
_CRYPTO_FAIL_LOCK = threading.Lock()
_CRYPTO_FAIL_STORE: "OrderedDict[str, list[float]]" = OrderedDict()
_CRYPTO_FAIL_LIMIT = 30
_CRYPTO_FAIL_WINDOW = 60.0
_CRYPTO_FAIL_MAX_IPS = 10000


# 超过该大小的 JSON 响应不缓冲加密，直接流式透传防 OOM
_MAX_ENCRYPT_RESPONSE_BYTES = 10 * 1024 * 1024  # 10 MB


def _scope_client_ip(scope: Dict[str, Any]) -> str:
    client = scope.get("client")
    if client and len(client) >= 1 and client[0]:
        return str(client[0]).strip()
    return "unknown"


def _crypto_client_ip(request: Any) -> str:
    client = getattr(request, "client", None)
    host = getattr(client, "host", None) if client else None
    return str(host or "unknown").strip()


def _get_scope_header(scope: Dict[str, Any], name_lower: bytes) -> str:
    for hk, hv in scope.get("headers") or ():
        if hk.lower() == name_lower:
            return bytes(hv).decode("latin-1", "replace").strip()
    return ""


async def _send_json_response(
    send: Any,
    status_code: int,
    payload: Dict[str, Any],
    extra_headers: Optional[List[Tuple[bytes, bytes]]] = None,
) -> None:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers: List[Tuple[bytes, bytes]] = [
        (b"content-type", b"application/json; charset=utf-8"),
        (b"content-length", str(len(body)).encode("ascii")),
    ]
    if extra_headers:
        headers.extend(extra_headers)
    await send({
        "type": "http.response.start",
        "status": status_code,
        "headers": headers,
    })
    await send({
        "type": "http.response.body",
        "body": body,
        "more_body": False,
    })


async def _read_request_body(receive: Any) -> Tuple[bytes, bool]:
    chunks: List[bytes] = []
    disconnected = False
    while True:
        message = await receive()
        mtype = message.get("type")
        if mtype == "http.disconnect":
            disconnected = True
            break
        if mtype == "http.request":
            chunk = message.get("body") or b""
            if chunk:
                chunks.append(chunk)
            if not message.get("more_body", False):
                break
    return b"".join(chunks), disconnected


def _make_replay_receive(body_bytes: bytes, orig_receive: Any) -> Any:
    """将已读取/解密的请求体通过纯 ASGI receive 回调注入下游，不修改 Starlette 私有属性。"""
    delivered = False

    async def _receive() -> Dict[str, Any]:
        nonlocal delivered
        if not delivered:
            delivered = True
            return {
                "type": "http.request",
                "body": body_bytes,
                "more_body": False,
            }
        return await orig_receive()

    return _receive


def _with_updated_content_length(scope: Dict[str, Any], new_len: int) -> Dict[str, Any]:
    """返回浅拷贝的 scope，更新 content-length 并保留原始 state 引用。"""
    scope.setdefault("state", {})
    new_headers: List[Tuple[bytes, bytes]] = [
        (hk, hv)
        for hk, hv in (scope.get("headers") or ())
        if hk.lower() != b"content-length"
    ]
    new_headers.append((b"content-length", str(new_len).encode("ascii")))
    return {**scope, "headers": new_headers}


def _is_crypto_rate_limited(ip: str, now: Optional[float] = None) -> bool:
    ts = time.time() if now is None else now
    cutoff = ts - _CRYPTO_FAIL_WINDOW
    with _CRYPTO_FAIL_LOCK:
        stamps = _CRYPTO_FAIL_STORE.get(ip)
        if not stamps:
            return False
        stamps = [t for t in stamps if t > cutoff]
        if not stamps:
            _CRYPTO_FAIL_STORE.pop(ip, None)
            return False
        _CRYPTO_FAIL_STORE[ip] = stamps
        _CRYPTO_FAIL_STORE.move_to_end(ip)
        return len(stamps) >= _CRYPTO_FAIL_LIMIT


def _record_crypto_failure(ip: str, now: Optional[float] = None) -> None:
    ts = time.time() if now is None else now
    cutoff = ts - _CRYPTO_FAIL_WINDOW
    with _CRYPTO_FAIL_LOCK:
        stamps = [t for t in (_CRYPTO_FAIL_STORE.get(ip) or []) if t > cutoff]
        stamps.append(ts)
        _CRYPTO_FAIL_STORE[ip] = stamps
        _CRYPTO_FAIL_STORE.move_to_end(ip)
        while len(_CRYPTO_FAIL_STORE) > _CRYPTO_FAIL_MAX_IPS:
            _CRYPTO_FAIL_STORE.popitem(last=False)


def _prune_replay_locked(now: float) -> None:
    while _REPLAY_CACHE:
        _, oldest_ts = next(iter(_REPLAY_CACHE.items()))
        if now - oldest_ts > _REPLAY_TTL:
            _REPLAY_CACHE.popitem(last=False)
        else:
            break


class ApiCryptoMiddleware:
    """纯 ASGI 传输层全量加解密中间件（对 SSE / 流式二进制响应零缓冲、零包装，RSA 解密 offload 至线程池）。"""

    def __init__(self, app: Any, manager: Optional[ApiCryptoManager] = None):
        self.app = app
        self.manager = manager or get_crypto_manager()

    async def __call__(self, scope: Dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        path = str(scope.get("path") or "/")

        # 豁免不需要加密的公开探针与静态端点
        if path in EXEMPT_PATHS or path.startswith("/assets/") or path.startswith("/static/"):
            await self.app(scope, receive, send)
            return

        method = str(scope.get("method") or "GET").upper()
        client_aes_key: Optional[bytes] = None
        client_ip = _scope_client_ip(scope)
        state = scope.setdefault("state", {})

        # 1. 检查请求头中的 GET/通用加密密钥协商 (X-Enc-Key)
        hdr_enc_key = _get_scope_header(scope, b"x-enc-key")
        if hdr_enc_key:
            if _is_crypto_rate_limited(client_ip):
                await _send_json_response(
                    send, 429, {"detail": "加密握手失败次数过多，请稍后重试"}
                )
                return
            try:
                client_aes_key = await asyncio.to_thread(
                    self.manager.decrypt_aes_key, hdr_enc_key
                )
                if len(client_aes_key) not in (16, 24, 32):
                    _record_crypto_failure(client_ip)
                    await _send_json_response(
                        send,
                        400,
                        {"detail": "非对称加密握手失败", "code": "CRYPTO_KEY_MISMATCH"},
                        extra_headers=[(b"x-crypto-key-error", b"1")],
                    )
                    return
                state["client_aes_key"] = client_aes_key
            except Exception as e:
                _record_crypto_failure(client_ip)
                logger.warning("[api_crypto] 解密请求头 AES 密钥失败: %s", e)
                await _send_json_response(
                    send,
                    400,
                    {"detail": "非对称加密握手失败", "code": "CRYPTO_KEY_MISMATCH"},
                    extra_headers=[(b"x-crypto-key-error", b"1")],
                )
                return

        downstream_scope = scope
        downstream_receive = receive

        # 2. 检查请求体是否包含加密信封 (POST/PUT/PATCH/DELETE，跳过二进制 multipart / octet-stream 大文件上传)
        req_ct = _get_scope_header(scope, b"content-type").lower()
        if method in ("POST", "PUT", "PATCH", "DELETE") and not req_ct.startswith(
            ("multipart/form-data", "application/octet-stream")
        ):
            body_bytes, disconnected = await _read_request_body(receive)
            if disconnected and not body_bytes:
                return
            final_body = body_bytes
            if body_bytes:
                try:
                    payload = json.loads(body_bytes.decode("utf-8"))
                except Exception:
                    payload = None

                if isinstance(payload, dict) and payload.get("_enc") is True:
                    k_b64 = payload.get("k")
                    iv_b64 = payload.get("iv")
                    d_b64 = payload.get("d")
                    t = payload.get("t")

                    # 防重放：必须提供合法有限数值时戳且在 120 秒窗口内
                    if t is None or isinstance(t, bool):
                        await _send_json_response(
                            send, 400, {"detail": "缺少请求时戳，防重放拦截"}
                        )
                        return
                    try:
                        ts = float(t)
                    except (TypeError, ValueError):
                        await _send_json_response(
                            send, 400, {"detail": "请求时戳无效，防重放拦截"}
                        )
                        return
                    now = time.time()
                    if math.isnan(ts) or math.isinf(ts) or abs(now - ts) > 120.0:
                        await _send_json_response(
                            send, 400, {"detail": "请求时戳失效，防重放拦截"}
                        )
                        return

                    if not k_b64 or not iv_b64 or not d_b64:
                        await _send_json_response(
                            send, 400, {"detail": "加密信封字段缺失"}
                        )
                        return

                    if _is_crypto_rate_limited(client_ip, now):
                        await _send_json_response(
                            send, 429, {"detail": "加密握手失败次数过多，请稍后重试"}
                        )
                        return

                    # 预检重放缓存（只读查询，绝不在此写入，防止伪造包污染/驱逐合法缓存）
                    replay_key = hashlib.sha256(
                        f"{k_b64}:{iv_b64}".encode("utf-8")
                    ).hexdigest()
                    with _REPLAY_LOCK:
                        _prune_replay_locked(now)
                        prev_ts = _REPLAY_CACHE.get(replay_key)
                        if prev_ts is not None and (now - prev_ts) <= _REPLAY_TTL:
                            await _send_json_response(
                                send, 400, {"detail": "重复请求，防重放拦截"}
                            )
                            return

                    # MED-04: v=2 信封启用 AAD 绑定 method:path:ts，防跨路由/篡改重放；未提供 v 保持兼容
                    aad: Optional[bytes] = None
                    if payload.get("v") == 2:
                        aad = f"{method}:{path}:{int(ts)}".encode("utf-8")

                    try:
                        client_aes_key = await asyncio.to_thread(
                            self.manager.decrypt_aes_key, k_b64
                        )
                        if len(client_aes_key) not in (16, 24, 32):
                            raise ValueError("AES密钥长度无效")
                    except Exception as exc:
                        _record_crypto_failure(client_ip, now)
                        logger.warning("[api_crypto] 请求体 RSA 密钥解包失败: %s", exc)
                        await _send_json_response(
                            send,
                            400,
                            {"detail": "非对称加密握手失败", "code": "CRYPTO_KEY_MISMATCH"},
                            extra_headers=[(b"x-crypto-key-error", b"1")],
                        )
                        return

                    try:
                        decrypted_bytes = self.manager.decrypt_payload(
                            client_aes_key, iv_b64, d_b64, aad=aad
                        )
                    except Exception as exc:
                        _record_crypto_failure(client_ip, now)
                        logger.warning("[api_crypto] 请求解密失败: %s", exc)
                        await _send_json_response(
                            send, 400, {"detail": "密文数据解密失败或被篡改"}
                        )
                        return

                    # 仅在 RSA+AES 解密验签全部通过后才登记防重放缓存（并复检并发重放）
                    with _REPLAY_LOCK:
                        _prune_replay_locked(now)
                        prev_ts = _REPLAY_CACHE.get(replay_key)
                        if prev_ts is not None and (now - prev_ts) <= _REPLAY_TTL:
                            await _send_json_response(
                                send, 400, {"detail": "重复请求，防重放拦截"}
                            )
                            return
                        _REPLAY_CACHE[replay_key] = now
                        _REPLAY_CACHE.move_to_end(replay_key)
                        while len(_REPLAY_CACHE) > _REPLAY_MAX:
                            _REPLAY_CACHE.popitem(last=False)

                    state["client_aes_key"] = client_aes_key
                    final_body = decrypted_bytes
                    downstream_scope = _with_updated_content_length(
                        scope, len(final_body)
                    )

            downstream_receive = _make_replay_receive(final_body, receive)

        # 3. 无协商 AES 密钥时直接零包装透传
        active_aes_key: Optional[bytes] = state.get("client_aes_key")
        if active_aes_key is None or method == "HEAD":
            await self.app(downstream_scope, downstream_receive, send)
            return

        # 4. 启用了端到端加密：仅对 <=10MB 的 application/json 响应做加密；
        #    SSE (text/event-stream) / 二进制 / 视频 / 图片 / CSV / 204 / 超大响应全部零缓冲直通
        passthrough = False
        start_message: Optional[Dict[str, Any]] = None
        body_chunks: List[bytes] = []
        buffered_len = 0

        async def _encrypting_send(message: Dict[str, Any]) -> None:
            nonlocal passthrough, start_message, buffered_len

            mtype = message.get("type")
            if mtype == "http.response.start":
                status = int(message.get("status", 200))
                raw_headers = list(message.get("headers") or ())
                ct = ""
                cl_val: Optional[int] = None
                for hk, hv in raw_headers:
                    lk = hk.lower()
                    if lk == b"content-type":
                        ct = bytes(hv).decode("latin-1", "replace").strip().lower()
                    elif lk == b"content-length":
                        try:
                            cl_val = int(bytes(hv).decode("latin-1", "replace").strip())
                        except ValueError:
                            cl_val = None

                should_encrypt = (
                    status >= 200
                    and status not in (204, 304)
                    and ct.startswith("application/json")
                    and (cl_val is None or cl_val <= _MAX_ENCRYPT_RESPONSE_BYTES)
                )
                if not should_encrypt:
                    passthrough = True
                    await send(message)
                    return

                start_message = message
                return

            if mtype == "http.response.body":
                if passthrough:
                    await send(message)
                    return

                chunk = message.get("body") or b""
                more_body = bool(message.get("more_body", False))
                if chunk:
                    body_chunks.append(chunk)
                    buffered_len += len(chunk)

                # 无 Content-Length 的超大 JSON 响应超过 10MB 时立即降级为流式透传防 OOM
                if buffered_len > _MAX_ENCRYPT_RESPONSE_BYTES:
                    passthrough = True
                    assert start_message is not None
                    await send(start_message)
                    flushed = b"".join(body_chunks)
                    body_chunks.clear()
                    await send({
                        "type": "http.response.body",
                        "body": flushed,
                        "more_body": more_body,
                    })
                    return

                if more_body:
                    return

                raw_response_bytes = b"".join(body_chunks)
                body_chunks.clear()
                assert start_message is not None
                status = int(start_message.get("status", 200))
                orig_headers = list(start_message.get("headers") or ())

                try:
                    iv_b64, enc_d_b64 = self.manager.encrypt_payload(
                        active_aes_key, raw_response_bytes
                    )
                    enc_json_bytes = json.dumps(
                        {"_enc": True, "iv": iv_b64, "d": enc_d_b64},
                        ensure_ascii=False,
                    ).encode("utf-8")
                except Exception as e:
                    logger.error("[api_crypto] 响应加密异常: %s", e)
                    await _send_json_response(
                        send, 500, {"ok": False, "detail": "响应加密失败"}
                    )
                    return

                new_headers: List[Tuple[bytes, bytes]] = [
                    (hk, hv)
                    for hk, hv in orig_headers
                    if hk.lower()
                    not in (
                        b"content-type",
                        b"content-length",
                        b"content-encoding",
                        b"x-encrypted-response",
                    )
                ]
                new_headers.append((b"content-type", b"application/json; charset=utf-8"))
                new_headers.append(
                    (b"content-length", str(len(enc_json_bytes)).encode("ascii"))
                )
                new_headers.append((b"x-encrypted-response", b"1"))

                await send({
                    "type": "http.response.start",
                    "status": status,
                    "headers": new_headers,
                })
                await send({
                    "type": "http.response.body",
                    "body": enc_json_bytes,
                    "more_body": False,
                })
                return

            await send(message)

        await self.app(downstream_scope, downstream_receive, _encrypting_send)
