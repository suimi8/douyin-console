# -*- coding: utf-8 -*-
"""凭据静态加密 (Fernet / AES-256-GCM)。

设计要点
--------
* 主密钥存于本地密钥文件 (0600 权限), SQLite 凭据与
  ``console/data/accounts.json`` 里只落密文。
  **注意**: 默认密钥文件 ``console/data/master.key`` 与密文**同目录** ——
  若整个 ``console/data`` 目录被拷走, 密钥会随密文一起泄露, 密文随之失效。
  需要真正隔离时用环境变量 ``DY_CONSOLE_KEY_PATH`` 把密钥指到目录之外
  (如 ``~/.dy-console/master.key`` 或独立挂载的密钥卷)。
* 算法优先 Fernet (AES-128-CBC + HMAC-SHA256, 带版本头/时间戳);
  ``cryptography`` 不可用时退回纯 stdlib 的
  ``AES-256-GCM`` -> 不可能 (stdlib 无 AES),故退化为
  **ChaCha20-Poly1305** 若可用, 最后退化为 stdlib
  ``HMAC-SHA256-CTR + HMAC-SHA256`` 认证加密 (非 FIPS AES, 但具备机密性+完整性)。
* 每条凭据使用独立 nonce/AAD (绑定 credential id), 密文不可跨行移植。
* 明文密钥只在内存中短暂存在; ``reveal`` 必须经显式调用并写审计。
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import struct
import threading
import time
from typing import Any, Optional, Tuple

__all__ = ["SecretBox", "mask_secret", "SecretBoxError",
           "default_key_path"]

_KEY_LEN = 32

# 密钥文件路径外置开关: 非空时生效, 可把 master.key 放到 console/data 之外。
KEY_PATH_ENV = "DY_CONSOLE_KEY_PATH"


class SecretBoxError(Exception):
    """加解密失败 (密钥不匹配 / 密文被篡改 / AAD 不一致)。"""


def mask_secret(secret: str, keep: int = 4) -> str:
    """默认掩码: **只显示首位 4 位**, 其余一律打码 (用户需求)。

    ``sk-proj-abcdefghijklmnop3f9a`` -> ``sk-p•••••••••••••••••••``
    尾号另行存在 ``secret_tail`` 列, 用于"点选查看全文"时的校验。
    """
    if not secret:
        return ""
    n = len(secret)
    if n <= keep:
        return "•" * n
    return secret[:keep] + "•" * min(16, n - keep)


def _looks_like_key(s: str) -> bool:
    return len(s) >= 43  # base64 of 32 bytes


# 密钥文件里允许出现的算法前缀 (小写比较)
_SUPPORTED_ALGOS = ("fernet", "chacha20poly1305", "hmac-ctr")


# HD-05: 跨平台凭证文件权限加固 (Windows NTFS DACL 阻断继承)
def secure_file_permissions(path: Any) -> None:
    """在 POSIX 下设 0o600；在 Windows 下调用 icacls 阻断继承并仅授予当前用户权限。"""
    p = str(path)
    try:
        os.chmod(p, 0o600)
    except Exception:
        pass
    if os.name == "nt":
        try:
            import subprocess
            domain = os.environ.get("USERDOMAIN", "")
            user = os.environ.get("USERNAME", "")
            target = f"{domain}\\{user}" if domain else user
            if target:
                subprocess.run(
                    ["icacls", p, "/inheritance:r", "/grant:r", f"{target}:(F)"],
                    capture_output=True, check=False, timeout=5
                )
        except Exception:
            pass


class SecretBox:
    """对称加密盒。主密钥来自本地密钥文件, 缺失时自动生成。"""

    def __init__(self, key_path: str, aad_salt: Optional[bytes] = None):
        self.key_path = key_path
        self._lock = threading.RLock()
        self._aad_salt = aad_salt or b"dy-console/credential/v1"
        self._alg = self._pick_algo()
        self._key = self._load_or_create_key()
        self._unlocked = True

    # -------------------------------------------------------------- 算法选择
    @staticmethod
    def _pick_algo() -> str:
        try:
            from cryptography.fernet import Fernet  # noqa: F401
            return "fernet"
        except Exception:
            pass
        try:
            from cryptography.hazmat.primitives.ciphers.aead import (  # noqa: F401
                ChaCha20Poly1305)
            return "chacha20poly1305"
        except Exception:
            pass
        return "hmac-ctr"          # stdlib 兜底

    @property
    def algo(self) -> str:
        return self._alg

    # -------------------------------------------------------------- 密钥文件
    def _load_or_create_key(self) -> bytes:
        d = os.path.dirname(os.path.abspath(self.key_path))
        if d:
            os.makedirs(d, exist_ok=True)
        if os.path.exists(self.key_path):
            with open(self.key_path, "rb") as f:
                raw = f.read().strip()
            # 本工具写出的格式是 "<algo>:<b64key>"。必须先按该格式解析,
            # 否则整串 (含前缀, 长度也 >=43) 会被裸密钥分支误判。
            try:
                algo, sep, b64 = raw.decode("ascii").partition(":")
            except UnicodeDecodeError:
                algo, sep, b64 = "", "", ""
            if sep and algo.lower() in _SUPPORTED_ALGOS and _looks_like_key(b64):
                self._alg = algo.lower()
                return b64.encode("ascii")
            # 兼容早期裸密钥文件
            if _looks_like_key(raw.decode("ascii", "ignore")):
                return raw
            raise SecretBoxError("密钥文件损坏或格式不支持: %s" % self.key_path)
        key = base64.urlsafe_b64encode(secrets.token_bytes(_KEY_LEN))
        tmp = self.key_path + ".tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(("%s:%s" % (self._alg, key.decode("ascii"))).encode("ascii"))
        try:
            os.chmod(tmp, 0o600)
        except Exception:
            pass
        os.replace(tmp, self.key_path)
        secure_file_permissions(self.key_path)
        return key

    def _raw_key_32(self) -> bytes:
        """返回 32 字节原始密钥 (供 ChaCha20Poly1305 等要求 32B 原始密钥的算法使用)。"""
        try:
            raw = base64.urlsafe_b64decode(self._key)
            if len(raw) == _KEY_LEN:
                return raw
        except Exception:
            pass
        return hashlib.sha256(self._key).digest()

    # -------------------------------------------------------------- AAD
    def _aad(self, cid: str) -> bytes:
        """绑定 credential id: 密文无法被搬到另一行上。"""
        return self._aad_salt + b"|" + str(cid).encode("utf-8")

    def _fernet_for(self, cid: str):
        """Fernet 本身不支持 AAD, 改为按 credential id 派生独立密钥。

        这样 cred-1 的密文用 cred-2 的 id 去解会直接失败, 等价于 AAD 绑定。
        """
        import hmac as _hmac
        import hashlib as _hl
        from cryptography.fernet import Fernet
        sub = _hmac.new(self._key, self._aad(cid), _hl.sha256).digest()
        return Fernet(base64.urlsafe_b64encode(sub))

    # -------------------------------------------------------------- 加解密
    def seal(self, plaintext: str, cid: str) -> str:
        if plaintext is None:
            raise SecretBoxError("plaintext 为 None")
        pt = plaintext.encode("utf-8")
        if self._alg == "fernet":
            tok = self._fernet_for(cid).encrypt(pt)
            return "f1." + base64.urlsafe_b64encode(tok).decode("ascii")
        if self._alg == "chacha20poly1305":
            from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
            nonce = secrets.token_bytes(12)
            ct = ChaCha20Poly1305(self._raw_key_32()).encrypt(nonce, pt, self._aad(cid))
            return "c1." + base64.urlsafe_b64encode(nonce + ct).decode("ascii")
        return "h1." + self._seal_stdlib(pt, cid)

    def open(self, token: str, cid: str) -> str:
        """解密。失败一律抛 SecretBoxError, 不返回部分明文。"""
        try:
            head, _, body = token.partition(".")
            if head == "f1":
                raw = base64.urlsafe_b64decode(body.encode("ascii"))
                return self._fernet_for(cid).decrypt(raw).decode("utf-8")
            if head == "c1":
                from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
                blob = base64.urlsafe_b64decode(body.encode("ascii"))
                pt = ChaCha20Poly1305(self._raw_key_32()).decrypt(
                    blob[:12], blob[12:], self._aad(cid))
                return pt.decode("utf-8")
            if head == "h1":
                return self._open_stdlib(base64.urlsafe_b64decode(
                    body.encode("ascii")), cid).decode("utf-8")
            raise SecretBoxError("未知的密文版本: %r" % head)
        except SecretBoxError:
            raise
        except Exception as exc:
            raise SecretBoxError("解密失败(密钥不匹配或密文被篡改): %s"
                                 % type(exc).__name__) from None

    # -------------------------------------------------------------- JSON 辅助
    def seal_json(self, obj, cid: str) -> str:
        """把任意可 JSON 序列化对象整体加密成 token (文件级 envelope 用)。"""
        return self.seal(json.dumps(obj, ensure_ascii=False), cid)

    def open_json(self, token: str, cid: str):
        """seal_json 的逆操作。失败抛 SecretBoxError。"""
        return json.loads(self.open(token, cid))

    # ------------------------------------------- stdlib 兜底: HMAC-CTR + HMAC
    def _kdf(self, cid: str, purpose: str) -> bytes:
        return hmac.new(self._key,
                        self._aad(cid) + b"|" + purpose.encode("ascii"),
                        hashlib.sha256).digest()

    def _seal_stdlib(self, pt: bytes, cid: str) -> str:
        nonce = secrets.token_bytes(16)
        ek = self._kdf(cid, "enc")
        mk = self._kdf(cid, "mac")
        ks = _keystream(ek, nonce, len(pt))
        ct = bytes(a ^ b for a, b in zip(pt, ks))
        tag = hmac.new(mk, nonce + ct, hashlib.sha256).digest()[:16]
        return base64.urlsafe_b64encode(nonce + ct + tag).decode("ascii")

    def _open_stdlib(self, blob: bytes, cid: str) -> bytes:
        if len(blob) < 32:
            raise SecretBoxError("密文过短")
        nonce, ct, tag = blob[:16], blob[16:-16], blob[-16:]
        ek = self._kdf(cid, "enc")
        mk = self._kdf(cid, "mac")
        want = hmac.new(mk, nonce + ct, hashlib.sha256).digest()[:16]
        if not hmac.compare_digest(want, tag):
            raise SecretBoxError("认证标签不匹配(密文被篡改)")
        ks = _keystream(ek, nonce, len(ct))
        return bytes(a ^ b for a, b in zip(ct, ks))

    # -------------------------------------------------------------- 运维
    def rotate(self) -> str:
        """轮换主密钥。旧密文将无法解密, 调用方需先重写所有凭据。"""
        with self._lock:
            key = base64.urlsafe_b64encode(secrets.token_bytes(_KEY_LEN))
            tmp = self.key_path + ".tmp"
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "wb") as f:
                f.write(("%s:%s" % (self._alg, key.decode("ascii"))).encode("ascii"))
            try:
                os.chmod(tmp, 0o600)
            except Exception:
                pass
            os.replace(tmp, self.key_path)
            secure_file_permissions(self.key_path)
            self._key = key
            return self.key_path

    def fingerprint(self) -> str:
        """密钥指纹 (前 8 位 sha256), 用于确认多实例用的是同一把钥匙。"""
        return hashlib.sha256(self._key).hexdigest()[:8]

    def status(self) -> dict:
        return {
            "algo": self._alg,
            "key_path": self.key_path,
            "key_fingerprint": self.fingerprint(),
            "key_exists": os.path.exists(self.key_path),
        }


def _keystream(key: bytes, nonce: bytes, n: int) -> bytes:
    out = bytearray()
    ctr = 0
    while len(out) < n:
        out += hmac.new(key, nonce + struct.pack(">I", ctr), hashlib.sha256).digest()
        ctr += 1
    return bytes(out[:n])


_BOX: Optional[SecretBox] = None
_BOX_LOCK = threading.Lock()


def default_key_path() -> str:
    """默认主密钥文件路径。

    优先取环境变量 ``DY_CONSOLE_KEY_PATH`` (**非空**才生效, 用于把密钥放到
    ``console/data`` 之外 —— 目录被整体拷走时不再连带泄露密钥); 未设置时
    返回 ``console/data/master.key`` 的绝对路径。
    """
    env = (os.environ.get(KEY_PATH_ENV) or "").strip()
    if env:
        return os.path.abspath(os.path.expanduser(env))
    return os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        "console", "data", "master.key")


def get_box(key_path: Optional[str] = None) -> SecretBox:
    """进程级单例。

    默认密钥文件由 :func:`default_key_path` 决定 (环境变量优先, 否则
    ``console/data/master.key``); 显式传入 ``key_path`` 时以参数为准。
    """
    global _BOX
    with _BOX_LOCK:
        if _BOX is None or (key_path and _BOX.key_path != key_path):
            if key_path is None:
                key_path = default_key_path()
            _BOX = SecretBox(key_path)
        return _BOX


# ---------------------------------------------------------------- 泄漏检测
_LEAK_PATTERNS = [
    ("openai", re.compile(r"sk-[A-Za-z0-9_\-]{20,}")),
    ("anthropic", re.compile(r"sk-ant-[A-Za-z0-9_\-]{20,}")),
    ("bearer", re.compile(r"(?i)bearer\s+[A-Za-z0-9._\-]{20,}")),
    ("api_key_assign", re.compile(
        r"(?i)(api[_-]?key|apikey|token|secret)[\"'\s:=]{1,6}"
        r"[\"']?[A-Za-z0-9._\-]{16,}")),
    ("aws", re.compile(r"AKIA[0-9A-Z]{16}")),
    ("google", re.compile(r"AIza[0-9A-Za-z_\-]{35}")),
    ("github", re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}")),
    ("slack", re.compile(r"xox[baprs]-[A-Za-z0-9\-]{10,}")),
    ("jwt", re.compile(r"eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}")),
]


def scan_leaks(text: str) -> list:
    """在**输出**侧扫描疑似凭据, 供 LLM 返回值 / 日志做拦截。"""
    hits = []
    if not text:
        return hits
    for name, rx in _LEAK_PATTERNS:
        for m in rx.finditer(text):
            s = m.group(0)
            hits.append({"kind": name, "offset": m.start(),
                         "masked": mask_secret(s[-4:] and s or s)})
    return hits


def redact(text: str) -> str:
    """把疑似凭据替换成掩码, 用于日志/审计落库。"""
    if not text:
        return text
    out = text
    for _, rx in _LEAK_PATTERNS:
        out = rx.sub(lambda m: mask_secret(m.group(0)), out)
    return out