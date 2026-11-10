"""bd-ticket-guard 签名器（Python 侧复刻）。

逆向依据（静态分析 + 抓包）：
- 签名原文：``ticket=<ticket>&path=<path>&timestamp=<ts>``（req_content 固定为 "ticket,path,timestamp"）
- ``bd-ticket-guard-client-data`` = base64(JSON{
      ts_sign, req_content, req_sign, timestamp, t_trust:1 })
- ``bd-ticket-guard-web-sign-type``：1 = HMAC（ECDH 派生密钥），0 = ECDSA P-256
- ts_sign 前缀 ``ts.2`` → 用 ``bd-ticket-guard-ree-public-key`` + ``bd-ticket-guard-web-version: 2``
- 客户端 EC 私钥本地生成、永不出网；服务端 ``bd_ticket_guard_server_data`` 提供
  ticket / ts_sign / client_cert 三元组
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from pathlib import Path
from typing import Dict, Optional, Tuple

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, padding
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

P256 = ec.SECP256R1()

# 服务端 ticket_guard EC 证书公钥（65B 未压缩点），CN=ecies-server
SERVER_PUB_RAW = bytes.fromhex(
    "0484da59433e57dcf11abee49e475e183879d1633e7085dd46bb241a2213f7e83f"
    "d9bb2f910b21cbf10a01316910876d0f240822bf02b678157fea0a86d90244e8")

REQ_CONTENT = "ticket,path,timestamp"

# n6 @191448 的 urlRewriteRules（未锚定 regex 匹配完整 URL 后整段替换）
URL_REWRITE = [
    ("/quick_login/v2", "/passport/sso/quick_login/v2/"),
    ("/check_qrconnect", "/passport/sso/check_qrconnect/"),
    ("/account_login/v2", "/passport/sso/account_login/v2/"),
    ("/one_login", "/passport/sso/one_login/"),
]


def sign_path(url: str) -> str:
    """== n5 + n6：取 pathname，再按 rewrite 规则替换。"""
    from urllib.parse import urlsplit
    path = urlsplit(url).path or "/"
    for pat, repl in URL_REWRITE:
        if pat in url:
            path = repl
    return path
CLIENT_DATA_COOKIE = "bd_ticket_guard_client_data"
SERVER_DATA_COOKIE = "bd_ticket_guard_server_data"


def _b64e(b: bytes) -> str:
    return base64.b64encode(b).decode("ascii")


class TicketGuard:
    """持有客户端 EC 私钥，负责生成 bd-ticket-guard-* 头。"""

    def __init__(self, key_file: Optional[Path] = None):
        self.key_file = Path(key_file) if key_file else None
        self._key: Optional[ec.EllipticCurvePrivateKey] = None
        self._load_or_create()

    # ---------------------------------------------------------------- 密钥
    def _load_or_create(self) -> None:
        if self.key_file and self.key_file.exists():
            try:
                data = self.key_file.read_bytes()
                self._key = serialization.load_pem_private_key(data, password=None)
                return
            except Exception:
                pass
        self._key = ec.generate_private_key(P256)
        if self.key_file:
            try:
                self.key_file.parent.mkdir(parents=True, exist_ok=True)
                self.key_file.write_bytes(self._key.private_bytes(
                    serialization.Encoding.PEM,
                    serialization.PrivateFormat.PKCS8,
                    serialization.NoEncryption()))
            except Exception:
                pass

    @property
    def key(self) -> ec.EllipticCurvePrivateKey:
        assert self._key is not None
        return self._key

    def public_key_raw(self) -> bytes:
        """65 字节未压缩点 0x04||X||Y（抓包验证：ree-public-key 就是这个）。"""
        return self.key.public_key().public_bytes(
            serialization.Encoding.X962,
            serialization.PublicFormat.UncompressedPoint)

    def public_key_b64(self) -> str:
        """bd-ticket-guard-ree-public-key 的值：base64(65B 未压缩点)。"""
        return _b64e(self.public_key_raw())

    # ------------------------------------------------------------ 签名原语
    def sign_ecdsa(self, message: bytes) -> str:
        """ECDSA P-256 + SHA256，输出 base64(DER)。web-sign-type=0 分支。"""
        der = self.key.sign(message, ec.ECDSA(hashes.SHA256()))
        return _b64e(der)

    def derive_hmac_key(self, server_cert_pem: str = "") -> bytes:
        """HMAC 分支的 key = HKDF-SHA256(salt=32*0x00, ikm=ECDH_X, info="", L=32)。

        ⚠ 证书必须与当前会话的 ree-key 配套：服务端证书会轮换（P0-7），
        硬编码 SERVER_PUB_RAW 已与 10-22 抓包值不符。优先级：
          1) 调用方显式传入的 PEM
          2) 页面 localStorage 的 server_cert（随会话下发，最新）
          3) 硬编码兜底（旧证书，仅保底）
        """
        pem = server_cert_pem
        if not pem:
            try:
                from . import tg_live
                pem = tg_live.server_cert_pem() or ""
            except Exception:
                pem = ""
        if pem:
            try:
                if "BEGIN CERTIFICATE" in pem:
                    from cryptography import x509
                    cert = x509.load_pem_x509_certificate(pem.encode()).public_key()
                else:
                    cert = serialization.load_pem_public_key(pem.encode())
            except Exception:
                cert = None
        else:
            cert = None
        if cert is None:
            cert = ec.EllipticCurvePublicKey.from_encoded_point(P256, SERVER_PUB_RAW)
        z = self.key.exchange(ec.ECDH(), cert)          # 32 字节 X 坐标
        return HKDF(algorithm=hashes.SHA256(), length=32,
                    salt=b"\x00" * 32, info=b"").derive(z)

    def sign_hmac(self, key: bytes, message: bytes) -> str:
        """HMAC-SHA256，输出 base64。web-sign-type=1 分支。"""
        return _b64e(hmac.new(key, message, hashlib.sha256).digest())

    # ---------------------------------------------------------- client-data
    def build_client_data(self, ticket: str, path: str, ts_sign: str,
                          timestamp: Optional[int] = None,
                          hmac_key: Optional[bytes] = None,
                          host: str = "web") -> Tuple[str, Dict[str, str]]:
        """组装 bd-ticket-guard-client-data 及配套头。

        :returns: (client_data_b64, headers)
        """
        ts = int(timestamp if timestamp is not None else time.time())
        msg = ("ticket=%s&path=%s&timestamp=%s" % (ticket, path, ts)).encode()
        if hmac_key:
            req_sign = self.sign_hmac(hmac_key, msg)
            sign_type = "1"
        else:
            req_sign = self.sign_ecdsa(msg)
            sign_type = "0"
        # 抓包成功样本（22:38:21）的键集合与顺序：
        #   {ts_sign, req_content, req_sign, timestamp, from_pc}
        # 没有 t_trust（它只在可信时间源时出现，我们不是）；from_pc 是 PC 端标识。
        payload = {
            "ts_sign": ts_sign,
            "req_content": REQ_CONTENT,
            "req_sign": req_sign,
            "timestamp": ts,
            "from_pc": 1,
        }
        client_data = _b64e(json.dumps(payload, separators=(",", ":")).encode())
        headers = {
            "bd-ticket-guard-ree-public-key": self.public_key_b64(),
            "bd-ticket-guard-web-version": "2",
            "bd-ticket-guard-web-sign-type": sign_type,
            "bd-ticket-guard-version": "2",
            "bd-ticket-guard-client-data": client_data,
        }
        return client_data, headers

    # ------------------------------------------------------------ server_data
    @staticmethod
    def parse_server_data(raw: str) -> Dict[str, str]:
        """解析 bd_ticket_guard_server_data（cookie 里是 URI-encoded JSON）。"""
        from urllib.parse import unquote
        txt = raw
        for _ in range(3):
            if txt.strip().startswith("{"):
                break
            txt = unquote(txt)
        try:
            return json.loads(txt)
        except Exception:
            try:
                return json.loads(base64.b64decode(txt).decode("utf-8"))
            except Exception:
                return {}
