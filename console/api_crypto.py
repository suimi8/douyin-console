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

import base64
import hashlib
import json
import logging
import math
import os
import secrets
import threading
import time
from collections import OrderedDict
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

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


def _crypto_client_ip(request: Request) -> str:
    client = getattr(request, "client", None)
    host = getattr(client, "host", None) if client else None
    return str(host or "unknown").strip()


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


class ApiCryptoMiddleware(BaseHTTPMiddleware):
    """FastAPI 传输层全量加解密中间件。"""

    def __init__(self, app: Any, manager: Optional[ApiCryptoManager] = None):
        super().__init__(app)
        self.manager = manager or get_crypto_manager()

    async def dispatch(self, request: Request, call_next: Any) -> Response:
        path = request.url.path

        # 豁免不需要加密的公开探针与静态端点
        if path in EXEMPT_PATHS or path.startswith("/assets/") or path.startswith("/static/"):
            return await call_next(request)

        client_aes_key: Optional[bytes] = None
        client_ip = _crypto_client_ip(request)

        # 1. 检查请求头中的 GET 加密密钥协商 (X-Enc-Key / X-Enc-Iv)
        hdr_enc_key = request.headers.get("x-enc-key")
        if hdr_enc_key:
            if _is_crypto_rate_limited(client_ip):
                return JSONResponse(status_code=429, content={"detail": "加密握手失败次数过多，请稍后重试"})
            try:
                client_aes_key = self.manager.decrypt_aes_key(hdr_enc_key)
                if len(client_aes_key) not in (16, 24, 32):
                    _record_crypto_failure(client_ip)
                    return JSONResponse(status_code=400, content={"detail": "AES密钥长度无效，解密失败"})
                request.state.client_aes_key = client_aes_key
            except Exception as e:
                _record_crypto_failure(client_ip)
                logger.warning("[api_crypto] 解密请求头 AES 密钥失败: %s", e)
                return JSONResponse(status_code=400, content={"detail": "非对称加密握手失败"})

        # 2. 检查请求体是否包含加密信封 (POST/PUT/PATCH/DELETE，跳过二进制 multipart / octet-stream 大文件上传)
        req_ct = (request.headers.get("content-type") or "").lower()
        if request.method in ("POST", "PUT", "PATCH", "DELETE") and not req_ct.startswith(
            ("multipart/form-data", "application/octet-stream")
        ):
            body_bytes = await request.body()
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
                        return JSONResponse(status_code=400, content={"detail": "缺少请求时戳，防重放拦截"})
                    try:
                        ts = float(t)
                    except (TypeError, ValueError):
                        return JSONResponse(status_code=400, content={"detail": "请求时戳无效，防重放拦截"})
                    now = time.time()
                    if math.isnan(ts) or math.isinf(ts) or abs(now - ts) > 120.0:
                        return JSONResponse(status_code=400, content={"detail": "请求时戳失效，防重放拦截"})

                    if not k_b64 or not iv_b64 or not d_b64:
                        return JSONResponse(status_code=400, content={"detail": "加密信封字段缺失"})

                    if _is_crypto_rate_limited(client_ip, now):
                        return JSONResponse(status_code=429, content={"detail": "加密握手失败次数过多，请稍后重试"})

                    # 预检重放缓存（只读查询，绝不在此写入，防止伪造包污染/驱逐合法缓存）
                    replay_key = hashlib.sha256(f"{k_b64}:{iv_b64}".encode("utf-8")).hexdigest()
                    with _REPLAY_LOCK:
                        _prune_replay_locked(now)
                        prev_ts = _REPLAY_CACHE.get(replay_key)
                        if prev_ts is not None and (now - prev_ts) <= _REPLAY_TTL:
                            return JSONResponse(status_code=400, content={"detail": "重复请求，防重放拦截"})

                    # MED-04: v=2 信封启用 AAD 绑定 method:path:ts，防跨路由/篡改重放；未提供 v 保持兼容
                    aad: Optional[bytes] = None
                    if payload.get("v") == 2:
                        aad = f"{request.method.upper()}:{path}:{int(ts)}".encode("utf-8")

                    try:
                        client_aes_key = self.manager.decrypt_aes_key(k_b64)
                        if len(client_aes_key) not in (16, 24, 32):
                            raise ValueError("AES密钥长度无效")
                        decrypted_bytes = self.manager.decrypt_payload(
                            client_aes_key, iv_b64, d_b64, aad=aad
                        )
                    except Exception as exc:
                        _record_crypto_failure(client_ip, now)
                        logger.warning("[api_crypto] 请求解密失败: %s", exc)
                        return JSONResponse(status_code=400, content={"detail": "密文数据解密失败或被篡改"})

                    # 仅在 RSA+AES 解密验签全部通过后才登记防重放缓存（并复检并发重放）
                    with _REPLAY_LOCK:
                        _prune_replay_locked(now)
                        prev_ts = _REPLAY_CACHE.get(replay_key)
                        if prev_ts is not None and (now - prev_ts) <= _REPLAY_TTL:
                            return JSONResponse(status_code=400, content={"detail": "重复请求，防重放拦截"})
                        _REPLAY_CACHE[replay_key] = now
                        _REPLAY_CACHE.move_to_end(replay_key)
                        while len(_REPLAY_CACHE) > _REPLAY_MAX:
                            _REPLAY_CACHE.popitem(last=False)

                    request.state.client_aes_key = client_aes_key
                    # 将解密后的明文 JSON 注入请求体，使后续业务路由完全透明感知
                    request._body = decrypted_bytes

        # 3. 执行后续路由和业务逻辑
        response = await call_next(request)

        # 4. 如果客户端启用了端到端加密，对输出响应进行统一加密（跳过流式 SSE）
        active_aes_key = getattr(request.state, "client_aes_key", None)
        content_type = response.headers.get("content-type", "").lower()
        if (
            active_aes_key is not None
            and response.status_code != 204
            and "text/event-stream" not in content_type
        ):
            # 读取原始响应体
            resp_body_chunks = []
            async for chunk in response.body_iterator:
                if isinstance(chunk, bytes):
                    resp_body_chunks.append(chunk)
                else:
                    resp_body_chunks.append(chunk.encode("utf-8"))
            raw_response_bytes = b"".join(resp_body_chunks)

            try:
                # 使用本次请求的 AES-256-GCM 密钥加密响应体
                iv_b64, enc_d_b64 = self.manager.encrypt_payload(active_aes_key, raw_response_bytes)
                encrypted_response_data = {
                    "_enc": True,
                    "iv": iv_b64,
                    "d": enc_d_b64,
                }
                enc_json_bytes = json.dumps(encrypted_response_data, ensure_ascii=False).encode("utf-8")

                new_headers = dict(response.headers)
                new_headers["content-type"] = "application/json; charset=utf-8"
                new_headers["content-length"] = str(len(enc_json_bytes))
                new_headers["x-encrypted-response"] = "1"

                return Response(
                    content=enc_json_bytes,
                    status_code=response.status_code,
                    headers=new_headers,
                    media_type="application/json",
                )
            except Exception as e:
                logger.error("[api_crypto] 响应加密异常: %s", e)
                return JSONResponse(status_code=500, content={"ok": False, "detail": "响应加密失败"})

        return response
