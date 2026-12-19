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
                try:
                    from . import cryptobox

                    cryptobox.secure_file_permissions(self.key_file)
                except Exception:
                    pass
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

    def derive_hmac_key(self, server_cert_pem: str = "",
                        allow_live_page: bool = False) -> bytes:
        """HMAC 分支的 key = HKDF-SHA256(salt=32*0x00, ikm=ECDH_X, info="", L=32)。

        优先级：
          1) 调用方显式传入的 PEM（如账号 sign_material.tg_server_cert）
          2) 显式允许 allow_live_page=True 时读取页面 localStorage 的 server_cert
          3) 内置 CN=ecies-server 公钥（SERVER_PUB_RAW，有效期至 2069-12-31，与现网一致）
        """
        pem = server_cert_pem
        if not pem and allow_live_page:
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
                          host: str = "web",
                          aes_sign_safari: str = "",
                          t_trust: Optional[bool] = None) -> Tuple[str, Dict[str, str]]:
        """组装 bd-ticket-guard-client-data 及配套头。

        :param host: ``"web"``（www.douyin.com 网页端，含 ``t_trust:1`` 与可选
            ``aes_sign_safari``）或 ``"pc"``（桌面客户端，含 ``from_pc:1``）。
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
        payload: Dict[str, object] = {
            "ts_sign": ts_sign,
            "req_content": REQ_CONTENT,
            "req_sign": req_sign,
        }
        if aes_sign_safari:
            payload["aes_sign_safari"] = str(aes_sign_safari)
        payload["timestamp"] = ts
        if str(host or "web").lower() == "pc":
            payload["from_pc"] = 1
        else:
            if t_trust is None or bool(t_trust):
                payload["t_trust"] = 1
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


# ============================================================ 离线密钥核验与防踢线评估
def unwrap_ticket_cookie(raw: str) -> str:
    """解码 bd_ticket_guard_* Cookie（自动处理多层 URL 编码与 {"value":...} 包装）。"""
    from urllib.parse import unquote
    txt = str(raw or "").strip()
    if not txt:
        return ""
    for _ in range(3):
        if "%" not in txt:
            break
        nxt = unquote(txt)
        if nxt == txt:
            break
        txt = nxt
    if txt.startswith("{"):
        try:
            obj = json.loads(txt)
            if isinstance(obj, dict) and obj.get("value"):
                return str(obj["value"]).strip()
        except Exception:
            pass
    return txt


def parse_page_guard_cookie(cookies: Dict[str, str]) -> Dict[str, str]:
    """解析 bd-web-sign-page-guard Cookie（若存在，可提取 aes_sign_safari / ts_sign / ree_public_key）。"""
    raw = unwrap_ticket_cookie((cookies or {}).get("bd-web-sign-page-guard", ""))
    if not raw:
        return {}
    try:
        pad = (-len(raw)) % 4
        if pad < 3:
            decoded = base64.b64decode(raw + "=" * pad).decode("utf-8", "ignore")
            obj = json.loads(decoded)
            if isinstance(obj, dict):
                return {str(k): str(v) for k, v in obj.items() if v is not None}
    except Exception:
        pass
    return {}


def public_key_b64_from_priv_pem(priv_pem: str) -> str:
    """从 EC P-256 PEM 私钥派生 base64(65B 未压缩公钥点)，失败返回空串。"""
    txt = str(priv_pem or "").strip()
    if not txt or "PRIVATE KEY" not in txt:
        return ""
    try:
        key = serialization.load_pem_private_key(txt.encode("utf-8"), password=None)
        if not isinstance(key, ec.EllipticCurvePrivateKey):
            return ""
        raw = key.public_key().public_bytes(
            serialization.Encoding.X962,
            serialization.PublicFormat.UncompressedPoint,
        )
        return _b64e(raw)
    except Exception:
        return ""


def is_ticket_guard_bound_session(cookies: Dict[str, str]) -> bool:
    """判断该账号 Cookie 是否已启用抖音 TicketGuard / DBSC 令牌绑定。"""
    cks = cookies or {}
    if str(cks.get("is_dbsc") or "").strip().lower() == "true":
        return True
    if str(cks.get("__security_server_data_status") or "").strip() == "1":
        return True
    for k in ("bd_ticket_guard_ticket", "bd_ticket_guard_pubKey",
              "_bd_ticket_crypt_cookie", "bd-web-sign-page-guard"):
        if str(cks.get(k) or "").strip():
            return True
    return False


def assess_account_ticket_guard(
    cookies: Optional[Dict[str, str]],
    sign_material: Optional[Dict[str, str]],
) -> Dict[str, object]:
    """离线评估账号是否满足纯协议评论写入（/aweme/v1/web/comment/publish）的 TicketGuard 签名要求。

    严禁在 TicketGuard/DBSC 绑定会话缺少匹配 EC 私钥时发出无签名的写请求——
    抖音服务端会将缺 ``bd-ticket-guard-client-data`` 的受保护写请求判为窃取 Cookie 并直接踢线（sc=8）。
    """
    cks = dict(cookies or {})
    sm = dict(sign_material or {})
    bound = is_ticket_guard_bound_session(cks)

    priv_pem = str(sm.get("tg_priv_key") or "").strip()
    derived_pub = public_key_b64_from_priv_pem(priv_pem)
    has_priv = bool(derived_pub)

    pg = parse_page_guard_cookie(cks)
    cookie_pub = (
        unwrap_ticket_cookie(cks.get("bd_ticket_guard_pubKey", ""))
        or str(pg.get("ree_public_key") or "").strip()
    )
    ticket = (
        str(sm.get("tg_ticket") or "").strip()
        or unwrap_ticket_cookie(cks.get("bd_ticket_guard_ticket", ""))
        or unwrap_ticket_cookie(cks.get("_bd_ticket_crypt_cookie", ""))
    )
    ts_sign = (
        str(sm.get("tg_ts_sign") or "").strip()
        or unwrap_ticket_cookie(cks.get("bd_ticket_guard_tssign", ""))
        or str(pg.get("ts_sign") or "").strip()
    )
    aes_sign_safari = (
        str(sm.get("tg_aes_sign_safari") or "").strip()
        or str(pg.get("aes_sign_safari") or "").strip()
    )
    has_dtrait = bool(str(sm.get("dtrait") or "").strip())

    # 仅在 Cookie 声明了绑定公钥时校验公私钥严格一致
    key_matched = bool(has_priv and (not cookie_pub or derived_pub == cookie_pub))

    if bound:
        if not has_priv:
            return {
                "ready": False,
                "bound_session": True,
                "has_priv_key": False,
                "key_matched": False,
                "has_ticket": bool(ticket),
                "has_ts_sign": bool(ts_sign),
                "has_aes_sign_safari": bool(aes_sign_safari),
                "has_dtrait": has_dtrait,
                "reason_code": "missing_ticket_guard_key",
                "message": (
                    "【防掉线保护已拦截】当前账号缺少本地 TicketGuard EC 私钥（常见于「Cookie 导入」，"
                    "Cookie 字符串不含浏览器本地私钥）。若强行用纯协议发评，抖音服务端会立刻踢线导致账号秒掉线（status_code=8）。"
                    "本次已主动拦截以保护账号在线！请前往「个人中心 → 托管抖音号」使用「扫码登录」重新登录，系统将自动提取完整协议签名密钥。"
                ),
            }
        if not key_matched:
            return {
                "ready": False,
                "bound_session": True,
                "has_priv_key": True,
                "key_matched": False,
                "has_ticket": bool(ticket),
                "has_ts_sign": bool(ts_sign),
                "has_aes_sign_safari": bool(aes_sign_safari),
                "has_dtrait": has_dtrait,
                "reason_code": "ticket_guard_key_mismatch",
                "message": (
                    "【防掉线保护已拦截】本地保存的 TicketGuard EC 私钥与当前 Cookie 中的绑定公钥不一致"
                    "（可能因覆盖导入了外部 Cookie）。若强行用纯协议发评会触发抖音风控踢线（status_code=8）。"
                    "请前往「个人中心 → 托管抖音号」使用「扫码登录」刷新配套签名密钥。"
                ),
            }
        if not (ticket and ts_sign):
            return {
                "ready": False,
                "bound_session": True,
                "has_priv_key": True,
                "key_matched": True,
                "has_ticket": bool(ticket),
                "has_ts_sign": bool(ts_sign),
                "has_aes_sign_safari": bool(aes_sign_safari),
                "has_dtrait": has_dtrait,
                "reason_code": "missing_ticket_guard_ticket",
                "message": (
                    "【防掉线保护已拦截】当前账号缺少 TicketGuard 票据（ticket / ts_sign），无法生成合法签名。"
                    "请前往「个人中心 → 托管抖音号」重新「扫码登录」获取完整协议签名物料。"
                ),
            }

    # 【盲区修复 2026-12-07】bound=False 不等于服务端未启用 DBSC：
    # 典型事故——外部 Cookie 导入/物料过期后 Cookie 缺绑定声明字段，
    # 此前这里无条件放行 → 纯协议写请求裸签 → 服务端判 Cookie 盗用 → 403 + 踢线(sc=8)。
    # 保守策略：无绑定声明且无本地 EC 私钥 → 一次也不许裸签写请求。
    if not bound and not has_priv:
        return {
            "ready": False,
            "bound_session": False,
            "has_priv_key": False,
            "key_matched": False,
            "has_ticket": bool(ticket),
            "has_ts_sign": bool(ts_sign),
            "has_aes_sign_safari": bool(aes_sign_safari),
            "has_dtrait": has_dtrait,
            "reason_code": "unbound_no_priv_key",
            "message": (
                "【防掉线保护已拦截】该账号 Cookie 未声明 TicketGuard 绑定，且本地没有 EC 私钥"
                "（常见于 Cookie 导入或登录物料过期）。服务端可能已实际启用 DBSC，"
                "裸签发评会被判定为 Cookie 盗用并直接踢线（status_code=8）。"
                "请前往「个人中心 → 托管抖音号」使用「扫码登录」刷新完整签名密钥后再试。"
            ),
        }

    return {
        "ready": True,
        "bound_session": bound,
        "has_priv_key": has_priv,
        "key_matched": key_matched,
        "has_ticket": bool(ticket),
        "has_ts_sign": bool(ts_sign),
        "has_aes_sign_safari": bool(aes_sign_safari),
        "has_dtrait": has_dtrait,
        "reason_code": "ok",
        "message": "",
    }
