"""多账号登录态存储与签名客户端工厂。

设计要点
--------
* 不修改 protocol/douyin_client_v5.py, 而是通过子类注入 cookies / 签名物料,
  实现"一个账号一个客户端", 支撑多账号并行。
* 账号文件 console/data/accounts.json 采用 **SecretBox 文件级加密**
  (envelope: {"enc":1,"alg":...,"payload":"<密文>"}), cookie/签名物料只落密文;
  检测到旧版明文 JSON 时在加载阶段自动迁移为加密格式, 并先以随机字节覆写
  原明文文件再原子替换, 迁移幂等。
* 任何对外返回都不包含 cookie 明文, 只给存在性/长度/前缀, 避免凭据泄漏到 UI 或日志。
"""
from __future__ import annotations

import json
import os
import re
import sys
import threading
import time
import uuid
from dataclasses import dataclass, field, asdict
from typing import Any, Dict, List, Optional

from . import netguard
from .cryptobox import SecretBox, SecretBoxError, get_box
from .fingerprint import random_fingerprint, validate_custom

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "out")
PROTO = os.path.join(ROOT, "protocol")
CONSOLE_DATA = os.path.join(ROOT, "console", "data")
ACCOUNTS_FILE = os.path.join(CONSOLE_DATA, "accounts.json")

# 文件级 envelope 的加密绑定标识 (SecretBox 以 HMAC 按 cid 派生子密钥,
# 密文无法被搬到其他用途/其他行上)。capture_cli 解密 accounts.json 时
# 也使用同一常量。
ACCOUNTS_CIPHER_CID = "accounts:store:v1"

# 让 protocol/ 与 out/secsdk/ 可被 import (v5 内部使用绝对导入)
for p in (PROTO, os.path.join(OUT, "secsdk"), ROOT):
    if p not in sys.path:
        sys.path.insert(0, p)

# 登录态必需物料。缺失会导致受保护接口 403 / Argus Sign Invalid
REQUIRED_COOKIES = ("sessionid", "UIFID")
# 签名物料必需项 (uifid / webid 参与 x-secsdk-web-signature 计算)
REQUIRED_SIGN = ("uifid", "webid")

# 进程级账号库锁: 多个线程/多个 AccountStore 实例共用同一把可重入锁,
# 避免 CRUD 与文件落盘交错导致内存与磁盘状态分叉。
_STORE_LOCK = threading.RLock()

_ALLOWED_PROXY_SCHEMES = frozenset({"http", "https", "socks5", "socks5h"})


def validate_proxy_url(proxy_url: Optional[str]) -> Optional[str]:
    """校验账号代理 URL 协议与目标地址，防范 SSRF（默认拦截内网/回环/链路本地/云元数据 IP）。

    空值或空白串返回 ``None``；显式配置了非法协议或内网目标时抛出 ``ValueError``。
    仅当环境变量 ``DY_ALLOW_PRIVATE_PROXY=1`` 时放行私网/回环代理（适用于本机透明代理部署）。
    """
    import urllib.parse

    raw = (proxy_url or "").strip()
    if not raw:
        return None
    if any(ch.isspace() or ord(ch) < 32 for ch in raw):
        raise ValueError("代理地址不能包含空白或控制字符")

    parsed = urllib.parse.urlsplit(raw)
    scheme = (parsed.scheme or "").lower()
    if scheme not in _ALLOWED_PROXY_SCHEMES:
        raise ValueError("代理地址仅支持 http:// / https:// / socks5:// / socks5h:// 协议")

    host = (parsed.hostname or "").strip()
    if not host:
        raise ValueError("代理地址缺少主机名")

    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError("代理地址端口无效") from exc
    if port is not None and not (1 <= port <= 65535):
        raise ValueError("代理地址端口超出范围 (1-65535)")

    if os.environ.get("DY_ALLOW_PRIVATE_PROXY") == "1":
        return raw

    lit = netguard.literal_ip_ok(host)
    if lit is not None:
        ok, why = lit
        if not ok:
            raise ValueError(f"代理地址被安全策略拦截（禁止内网/回环/元数据地址）: {why}")
        return raw

    low_host = host.lower().rstrip(".")
    if low_host == "localhost" or low_host.endswith((".local", ".internal", ".localhost")):
        raise ValueError(f"代理地址被安全策略拦截（禁止本机/内网域名）: {host}")

    ok, why = netguard.resolved_ips_ok(host)
    if not ok:
        raise ValueError(f"代理地址安全校验失败: {why}")
    return raw


@dataclass
class Account:
    account_id: str
    label: str
    cookies: Dict[str, str] = field(default_factory=dict)
    sign_material: Dict[str, str] = field(default_factory=dict)
    note: str = ""
    created_at: float = field(default_factory=time.time)
    last_used: Optional[float] = None
    enabled: bool = True
    # F1 设备指纹绑定: {"kind":"random"|"custom", "fp":str, "verify_fp":str,
    # "updated_at":float}。旧记录缺该字段不崩 (default_factory + _load 兜底)。
    # fp/verifyFp 属设备 ID 非密钥, 跟随 Account.public() 下发即可。
    fingerprint: Dict[str, Any] = field(default_factory=dict)
    owner_id: str = "admin"
    proxy_url: Optional[str] = None
    role_tags: List[str] = field(default_factory=list)
    group_name: str = "默认分组"
    daily_quota: Dict[str, int] = field(default_factory=lambda: {"dm": 30, "comment": 20})
    # 多平台聚合标识: 默认 "douyin"（完全兼容历史 accounts.json），可扩展 xiaohongshu/bilibili/kuaishou 等
    platform: str = "douyin"
    # 登录后自动抓取并持久化的平台个人基本信息（头像、昵称、平台号/UID、简介、粉丝/关注/作品/获赞等）
    profile: Dict[str, Any] = field(default_factory=dict)

    # ---------- 全局网络代理与沙箱隔离舱 ----------
    def get_proxy_url(self) -> Optional[str]:
        """返回标准化且通过 SSRF 校验的代理 URL；未设置或校验不通过则返回 None。"""
        p = (getattr(self, "proxy_url", None) or "").strip()
        if not p:
            return None
        try:
            return validate_proxy_url(p)
        except ValueError:
            return None

    def get_urllib_opener(self):
        """生成与该账号代理严格绑定的 urllib OpenerDirector。"""
        import ssl
        import urllib.request
        ctx = ssl.create_default_context()
        proxy = self.get_proxy_url()
        if proxy:
            handler = urllib.request.ProxyHandler({"http": proxy, "https": proxy})
            return urllib.request.build_opener(handler, urllib.request.HTTPSHandler(context=ctx))
        return urllib.request.build_opener(urllib.request.HTTPSHandler(context=ctx))

    def get_httpx_proxy(self) -> Optional[str]:
        """供 httpx.AsyncClient(proxy=...) 消费的独立代理 URL。"""
        return self.get_proxy_url()

    def get_playwright_proxy(self) -> Optional[Dict[str, str]]:
        """供 Playwright browser.new_context(proxy=...) 消费的独立代理配置字典。"""
        proxy = self.get_proxy_url()
        if not proxy:
            return None
        import urllib.parse
        parsed = urllib.parse.urlsplit(proxy)
        server = f"{parsed.scheme}://{parsed.hostname}"
        if parsed.port:
            server += f":{parsed.port}"
        res: Dict[str, str] = {"server": server}
        if parsed.username:
            res["username"] = urllib.parse.unquote(parsed.username)
        if parsed.password:
            res["password"] = urllib.parse.unquote(parsed.password)
        return res

    def get_ffmpeg_proxy_args(self) -> List[str]:
        """供 FFmpeg 进程消费的代理参数列表。"""
        proxy = self.get_proxy_url()
        if not proxy:
            return []
        return ["-http_proxy", proxy]

    def get_websockets_proxy(self) -> Optional[str]:
        """供 websockets.connect(..., proxy=...) 消费的代理字串。"""
        return self.get_proxy_url()

    # ---------- 物化 ----------
    def material_report(self) -> Dict[str, Any]:
        """给 UI 用的物料健康报告: 只给存在性/长度, 不给明文。按平台分发。"""
        plat = str(getattr(self, "platform", "douyin") or "douyin").strip().lower() or "douyin"
        if plat != "douyin":
            try:
                from .platforms import get_platform_registry
                adapter = get_platform_registry().get(plat)
                if adapter is not None:
                    return adapter.material_report(self)
            except Exception:
                pass
        return _douyin_material_report(self)

    def public(self, is_default: Optional[bool] = None) -> Dict[str, Any]:
        with _STORE_LOCK:
            d = asdict(self)
            d.pop("cookies", None)
            d.pop("sign_material", None)
            d["cookie_count"] = len(self.cookies)
            d["material"] = self.material_report()
            d["enabled"] = bool(self.enabled)
            if is_default is None:
                owner = getattr(self, "_store", None)
                if owner is not None:
                    try:
                        is_default = owner.is_default(self.account_id)
                    except Exception:
                        is_default = False
                else:
                    is_default = False
            d["is_default"] = bool(is_default)
            d["owner_id"] = getattr(self, "owner_id", "admin") or "admin"
            d["platform"] = str(getattr(self, "platform", "douyin") or "douyin").strip().lower() or "douyin"
            return d

    def mask(self, k: str) -> str:
        v = self.cookies.get(k) or self.sign_material.get(k) or ""
        return (v[:6] + "..." + v[-4:]) if len(v) > 12 else ("*" * len(v))


def _douyin_material_report(account: Account) -> Dict[str, Any]:
    """抖音专属物料健康报告（由 Account.material_report 与 DouyinPlatformAdapter 共用）。"""
    rep: Dict[str, Any] = {"platform": "douyin"}
    for k in ("sessionid", "UIFID", "ttwid", "s_v_web_id", "odin_tt",
              "passport_csrf_token", "webid"):
        v = account.cookies.get(k) or ""
        rep[k] = {"present": bool(v), "len": len(v)}
    if account.cookies.get("UIFID_TEMP") and not account.cookies.get("UIFID"):
        rep["UIFID_TEMP"] = {"present": True,
                             "len": len(account.cookies["UIFID_TEMP"]),
                             "note": "temporary; sign_material.uifid derived"}
    for k in ("uifid", "webid", "msToken", "verifyFp", "fp", "uid"):
        v = account.sign_material.get(k) or ""
        rep["sig." + k] = {"present": bool(v), "len": len(v)}
    im_sid = account.sign_material.get("im_sessionid") or ""
    if im_sid:
        rep["im.sessionid"] = {
            "present": True, "len": len(im_sid),
            "source": account.sign_material.get("im_session_source") or "",
        }
    if not account.sign_material.get("msToken"):
        try:
            from .mstoken import cache_token
            rt = cache_token() or ""
        except Exception:                               # noqa: BLE001
            rt = ""
        rep["runtime.msToken"] = {
            "present": bool(rt), "len": len(rt),
            "source": "global_cache", "applies": bool(rt),
        }
    missing = []
    if not account.cookies.get("sessionid"):
        missing.append("sessionid")
    if not (account.cookies.get("UIFID") or account.cookies.get("UIFID_TEMP")
            or account.sign_material.get("uifid")):
        missing.append("UIFID")
    missing += [k for k in REQUIRED_SIGN if not account.sign_material.get(k)]
    rep["missing_required"] = missing
    rep["usable"] = not missing
    try:
        from .ticket_guard import assess_account_ticket_guard
        tg_info = assess_account_ticket_guard(account.cookies, account.sign_material)
        rep["protocol_comment"] = {
            "ready": bool(tg_info.get("ready")),
            "bound_session": bool(tg_info.get("bound_session")),
            "has_priv_key": bool(tg_info.get("has_priv_key")),
            "key_matched": bool(tg_info.get("key_matched")),
            "has_ticket": bool(tg_info.get("has_ticket")),
            "has_ts_sign": bool(tg_info.get("has_ts_sign")),
            "has_dtrait": bool(tg_info.get("has_dtrait")),
            "reason_code": str(tg_info.get("reason_code") or "ok"),
        }
    except Exception:
        pass
    return rep


def _clean_uid(value: Any) -> str:
    """把登录结果里的 uid 规范成非空数字串；不猜测 cookie 中的加密字段。"""
    text = str(value or "").strip()
    return text if text.isdigit() else ""


def fetch_webid_sync(cookies: Optional[Dict[str, str]] = None) -> str:
    """向 https://www.douyin.com/api/user/registerWebId 申请/提取一个合法 webid。"""
    import urllib.request
    import re
    try:
        from .session_guard import CANONICAL_WEB_UA
        cookie_hdr = "; ".join(f"{k}={v}" for k, v in (cookies or {}).items()) if cookies else ""
        req = urllib.request.Request(
            "https://www.douyin.com/api/user/registerWebId",
            headers={
                "User-Agent": CANONICAL_WEB_UA,
                "Referer": "https://www.douyin.com/",
                **({"Cookie": cookie_hdr} if cookie_hdr else {})
            }
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            body = resp.read().decode("utf-8", "ignore")
            m = re.findall(r'"web_?[iI]d"\s*:\s*"?(\d{15,20})"?', body)
            if m:
                return m[0]
    except Exception:
        pass
    return ""


def _derive_sign_material(cookies: Dict[str, str],
                          uid: Any = None,
                          fingerprint: Optional[Dict[str, Any]] = None,
                          platform: str = "douyin"
                          ) -> Dict[str, str]:
    """按平台分发签名材料派生；非抖音平台绝不触碰 douyin.com/registerWebId。"""
    plat = str(platform or "douyin").strip().lower() or "douyin"
    if plat != "douyin":
        try:
            from .platforms import get_platform_registry
            adapter = get_platform_registry().get(plat)
            if adapter is not None:
                return adapter.derive_sign_material(cookies or {}, uid=uid)
        except Exception:
            pass
        return ({"uid": str(uid).strip()} if uid is not None and str(uid).strip() else {})
    return _derive_douyin_sign_material(cookies, uid=uid, fingerprint=fingerprint)


def _derive_douyin_sign_material(cookies: Dict[str, str],
                                 uid: Any = None,
                                 fingerprint: Optional[Dict[str, Any]] = None
                                 ) -> Dict[str, str]:
    """从**当前账号自己的 cookies** 推导签名物料 (G1 护栏不变: 只读本账号)。

    这里刻意不再读取 ``out/real_urls.json``。该文件是单账号抓包诊断产物,
    曾被当作全局权威值注入所有账号, 导致多账号共用 uifid/msToken/fp,
    既会串号也会被风控关联。需要抓包物料时由调用方显式传入 uid 或 cookie,
    不再做隐式全局回退。

    fingerprint (F1): 该账号绑定的设备指纹 override, 覆盖 cookie 推导出的
    fp/verifyFp —— 同一账号后续请求与再登录都沿用绑定值。只覆盖 fp /
    verifyFp 两个键, 不碰 webid/uifid/msToken (那些仍以本账号 cookie
    推导为准)。旧记录缺该字段时为 None/{} → 完全等价旧行为。
    """
    c = cookies or {}
    wid = c.get("webid") or ""
    if not wid and (c.get("sessionid") or c.get("UIFID") or c.get("UIFID_TEMP")):
        wid = fetch_webid_sync(c)
        if wid:
            c["webid"] = wid
    candidates = {
        "webid": wid or c.get("webid") or "",
        # 扫码后浏览器有时只先种 UIFID_TEMP，正式 UIFID 要等页面/接口再下发；
        # 优先正式值，缺失时用 TEMP 兜底，避免整条受保护链路直接 403。
        "uifid": (c.get("UIFID") or c.get("uifid")
                  or c.get("UIFID_TEMP") or ""),
        "msToken": c.get("msToken") or c.get("mstoken") or "",
        "verifyFp": c.get("verifyFp") or c.get("s_v_web_id") or "",
        "fp": c.get("fp") or c.get("s_v_web_id") or "",
    }
    clean_uid = _clean_uid(uid)
    if not clean_uid and c.get("PhoneResumeUidCacheV1"):
        from .pc_session import uid_from_cookies
        clean_uid = _clean_uid(uid_from_cookies(c))
    if clean_uid:
        candidates["uid"] = clean_uid
    out = {k: str(v) for k, v in candidates.items() if str(v or "").strip()}
    fi = fingerprint or {}
    try:
        bfp = str(fi.get("fp") or "").strip()
        bvfp = str(fi.get("verify_fp") or "").strip()
        if bfp:
            out["fp"] = bfp
        if bvfp:
            out["verifyFp"] = bvfp
    except Exception:                                       # noqa: BLE001
        pass
    return out


def _cache_ms_token() -> str:
    """全局轮换缓存的 token (只读, 可能顺手更新过 —— 绝不联网)。

    签名请求缺少 msToken 时, 请求路径会回退到写死的 CAPTURED_MS_TOKEN
    常量 (live/webcast/chat 各一份, 抓包后才不再更新)。这里把 mstoken
    auto_refresher 轮换出的新鲜值作为**运行期回退**插进来:

    * 账号自己有 msToken → 永远用账号自己的 (多账号隔离优先);
    * 没有 → 用全局缓存的新鲜值兜底, 缓存也没有 → 维持原常量行为。

    ⚠ 只在 `AccountClient.build` 的子类方法里内存注入, **绝不写回
    accounts.json** —— 把一个全局 token 落进每个账号正是当年
    "uifid/msToken/fp 被全局注入导致串号" 的事故, 不能重演。
    """
    try:
        from .mstoken import cache_token
        return cache_token() or ""
    except Exception:                                       # noqa: BLE001
        return ""


def _fsync_dir(path: str) -> None:
    """尽力 fsync 目录, 保证 rename 在崩溃后仍可见 (Windows 不适用则忽略)。"""
    try:
        fd = os.open(path or ".", os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        try:
            os.close(fd)
        except OSError:
            pass


class AccountStore:
    """SecretBox 加密文件持久化的账号仓库。

    磁盘格式 (文件级 envelope, 账号名等字段也不留明文, 识别/列表一律
    经解密后的 API 进行):
      {"enc": 1, "alg": "<算法>", "kf": "<密钥指纹>", "payload": "<密文>"}
    payload 为 seal({"accounts": [...]}) 的结果。
    兼容旧版明文 JSON: 检测到 {"accounts": [...]} 时自动迁移。
    """

    def __init__(self, path: str = ACCOUNTS_FILE,
                 box: Optional[SecretBox] = None):
        self.path = path
        self._box = box or get_box()
        # 非空表示磁盘数据无法解读(密文损坏/密钥不匹配/迁移中断残留),
        # 此时拒绝任何 _save, 防止空库覆盖导致数据丢失。
        self._load_error: Optional[str] = None
        self._default_id: Optional[str] = None
        self._owner_defaults: Dict[str, str] = {}
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        self._accounts: Dict[str, Account] = {}
        with _STORE_LOCK:
            self._load()

    # ---------- 持久化 ----------
    @property
    def load_error(self) -> Optional[str]:
        """非空表示磁盘账号库无法解读 (此时 _save 会拒绝写入)。"""
        return self._load_error

    def _load(self) -> None:
        with _STORE_LOCK:
            self._load_locked()

    def _load_locked(self) -> None:
        self._default_id = None
        self._owner_defaults = {}
        if not os.path.exists(self.path):
            return
        try:
            with open(self.path, encoding="utf-8") as f:
                raw = json.load(f)
        except Exception:
            self._load_error = ("accounts.json 不是有效 JSON"
                                " (可能为迁移中断的残留), 拒绝覆盖写入")
            return
        migrated = False
        if isinstance(raw, dict) and raw.get("enc") == 1:
            # 新加密格式
            try:
                data = self._box.open_json(raw.get("payload", ""),
                                            ACCOUNTS_CIPHER_CID)
            except SecretBoxError as exc:
                self._load_error = ("accounts.json 解密失败(%s), "
                                    "拒绝覆盖写入" % exc)
                return
        elif isinstance(raw, dict) and "accounts" in raw:
            # 旧明文格式: 读入内存后迁移为加密格式
            data = raw
            migrated = True
        else:
            self._load_error = "accounts.json 格式无法识别, 拒绝覆盖写入"
            return
        if isinstance(data, dict):
            did = data.get("default_id")
            if isinstance(did, str) and did:
                self._default_id = did
            raw_od = data.get("owner_defaults")
            if isinstance(raw_od, dict):
                self._owner_defaults = {
                    str(k).strip(): str(v).strip()
                    for k, v in raw_od.items()
                    if str(k).strip() and str(v).strip()
                }
        for item in data.get("accounts", []):
            try:
                cookies = item.get("cookies") or {}
                stored = item.get("sign_material") or {}
                plat = str(item.get("platform") or "douyin").strip().lower() or "douyin"
                fp_binding = item.get("fingerprint")
                if not isinstance(fp_binding, dict):
                    fp_binding = {}
                if plat == "douyin":
                    uid = stored.get("uid") or item.get("uid")
                    from .pc_session import uid_from_cookies
                    c_uid = uid_from_cookies(cookies)
                    if c_uid and (not uid or str(uid) == "1980677149949963" or "im_session_import" in str(item.get("note", ""))):
                        uid = c_uid
                        if "1980677149949963" in str(item.get("label", "")):
                            item["label"] = str(item.get("label", "")).replace("1980677149949963", str(c_uid))
                            migrated = True
                    if not cookies.get("webid") and (cookies.get("sessionid") or cookies.get("UIFID") or cookies.get("UIFID_TEMP")):
                        wid = fetch_webid_sync(cookies)
                        if wid:
                            cookies["webid"] = wid
                            migrated = True
                    sm = _derive_sign_material(cookies, uid=uid,
                                               fingerprint=fp_binding,
                                               platform="douyin")
                    for key in ("im_sessionid", "im_session_uid",
                                "im_session_source", "tg_priv_key",
                                "tg_ticket", "tg_ts_sign", "tg_aes_sign_safari",
                                "tg_server_cert", "dtrait"):
                        if stored.get(key):
                            sm[key] = stored[key]
                    if uid and sm.get("im_session_uid") and sm.get("im_session_uid") != str(uid):
                        sm["im_session_uid"] = str(uid)
                        migrated = True
                else:
                    # 非抖音平台账号：直接保留自身 sign_material 并走对应平台派生，绝不发抖音请求
                    uid = stored.get("uid") or item.get("uid")
                    sm = dict(stored)
                    sm.update(_derive_sign_material(cookies, uid=uid,
                                                    fingerprint=fp_binding,
                                                    platform=plat))
                owner_id = item.get("owner_id") or "admin"
                a = Account(
                    account_id=item["account_id"],
                    label=item.get("label", ""),
                    cookies=cookies,
                    sign_material=sm,
                    note=item.get("note", ""),
                    created_at=item.get("created_at", time.time()),
                    last_used=item.get("last_used"),
                    enabled=bool(item.get("enabled", True)),
                    fingerprint=fp_binding,
                    owner_id=owner_id,
                    proxy_url=item.get("proxy_url"),
                    role_tags=item.get("role_tags") or [],
                    group_name=item.get("group_name") or "默认矩阵分组",
                    daily_quota=item.get("daily_quota") or {"dm": 30, "comment": 20},
                    platform=plat,
                    profile=item.get("profile") if isinstance(item.get("profile"), dict) else {},
                )
                object.__setattr__(a, "_store", self)
                self._accounts[a.account_id] = a
            except Exception:
                continue
        if migrated:
            # 旧明文迁移: 写加密 tmp 后原子替换正式文件, 不再先覆写正式文件,
            # 避免迁移途中崩溃造成账号库整体丢失。
            self._save()

    def _save(self) -> None:
        with _STORE_LOCK:
            if self._load_error:
                raise RuntimeError(
                    "账号文件不可写(%s); 如需重置请人工确认后删除该文件"
                    % self._load_error)
            payload = json.dumps(
                {"accounts": [asdict(a) for a in self._accounts.values()],
                 "default_id": self._default_id,
                 "owner_defaults": dict(self._owner_defaults)},
                ensure_ascii=False)
            doc = {
                "enc": 1,
                "alg": self._box.algo,
                "kf": self._box.fingerprint(),
                "payload": self._box.seal(payload, ACCOUNTS_CIPHER_CID),
            }
            # 覆盖前先备份：登录中途失败曾把账号库写成空库（266 字节），
            # 有 .bak 就能人工恢复。
            try:
                if os.path.exists(self.path):
                    bak = self.path + ".bak"
                    with open(self.path, "rb") as src, open(bak, "wb") as dst:
                        dst.write(src.read())
            except OSError:
                pass
            tmp = "%s.%d.%s.tmp" % (self.path, os.getpid(),
                                    uuid.uuid4().hex)
            try:
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(doc, f, ensure_ascii=False, indent=2)
                    f.flush()
                    os.fsync(f.fileno())
                os.replace(tmp, self.path)
                _fsync_dir(os.path.dirname(self.path) or ".")
            finally:
                try:
                    if os.path.exists(tmp):
                        os.remove(tmp)
                except OSError:
                    pass

    # ---------- CRUD ----------
    def list(self, owner_id: Optional[str] = None, is_admin: bool = False,
             platform: Optional[str] = None) -> List[Account]:
        with _STORE_LOCK:
            accts = list(self._accounts.values())
            if not is_admin and owner_id is not None:
                if not str(owner_id).strip():
                    return []
                accts = [a for a in accts if getattr(a, "owner_id", "admin") == owner_id]
            plat = str(platform or "").strip().lower()
            if plat and plat != "all":
                accts = [
                    a for a in accts
                    if (str(getattr(a, "platform", "douyin") or "douyin").strip().lower() or "douyin") == plat
                ]
            return sorted(accts, key=lambda a: (a.created_at, a.account_id))

    def get(self, account_id: str) -> Account:
        with _STORE_LOCK:
            if account_id not in self._accounts:
                raise KeyError("账号不存在: %s" % account_id)
            return self._accounts[account_id]

    def add(self, label: str, cookies: Dict[str, str], note: str = "",
            account_id: Optional[str] = None,
            uid: Any = None,
            owner_id: str = "admin",
            proxy_url: Optional[str] = None,
            role_tags: Optional[List[str]] = None,
            group_name: str = "默认矩阵分组",
            daily_quota: Optional[Dict[str, int]] = None,
            security_material: Optional[Dict[str, str]] = None,
            platform: str = "douyin") -> Account:
        with _STORE_LOCK:
            clean_proxy = validate_proxy_url(proxy_url)
            plat = str(platform or "douyin").strip().lower() or "douyin"
            aid = account_id or uuid.uuid4().hex[:12]
            previous = self._accounts.get(aid)
            eff_uid = uid
            if not eff_uid and plat == "douyin":
                try:
                    from .pc_session import uid_from_cookies
                    eff_uid = uid_from_cookies(cookies or {}) or None
                except Exception:
                    eff_uid = None
            sm = _derive_sign_material(cookies or {}, uid=eff_uid, platform=plat)
            if plat == "douyin" and isinstance(security_material, dict):
                for key in ("tg_priv_key", "tg_ticket", "tg_ts_sign",
                            "tg_aes_sign_safari", "tg_server_cert", "dtrait"):
                    if security_material.get(key):
                        sm[key] = str(security_material[key])
            a = Account(account_id=aid,
                        label=label or ("账号-" + aid[:4]),
                        cookies=dict(cookies or {}),
                        sign_material=sm,
                        note=note,
                        owner_id=owner_id or "admin",
                        proxy_url=clean_proxy,
                        role_tags=role_tags or [],
                        group_name=group_name or "默认矩阵分组",
                        daily_quota=daily_quota or {"dm": 30, "comment": 20},
                        platform=plat)
            object.__setattr__(a, "_store", self)
            self._accounts[aid] = a
            try:
                self._save()
            except Exception:
                if previous is None:
                    self._accounts.pop(aid, None)
                else:
                    self._accounts[aid] = previous
                raise
            try:
                from .session_guard import clear_account_session
                clear_account_session(aid)
            except Exception:
                pass
            return a

    def update(self, account_id: str, **kw) -> Account:
        with _STORE_LOCK:
            a = self.get(account_id)
            has_proxy_kw = "proxy_url" in kw
            validated_proxy: Optional[str] = None
            if has_proxy_kw:
                raw_proxy = kw["proxy_url"]
                validated_proxy = validate_proxy_url(
                    str(raw_proxy) if raw_proxy is not None else None
                )
            snapshot = (a.label, dict(a.cookies), dict(a.sign_material),
                        a.note, a.last_used, bool(a.enabled), a.proxy_url)
            cookies = kw.get("cookies")
            uid = kw.get("uid")
            old_uid = a.sign_material.get("uid")
            old_sm = dict(a.sign_material)
            old_webid = str(a.cookies.get("webid") or "")
            old_tg_pub = str(a.cookies.get("bd_ticket_guard_pubKey") or "")
            old_sid = str(a.cookies.get("sessionid") or "")
            different_account = False
            session_replaced = False
            if cookies:
                cookies = dict(cookies)
                new_webid = str(cookies.get("webid") or "")
                new_tg_pub = str(cookies.get("bd_ticket_guard_pubKey") or "")
                new_sid = str(cookies.get("sessionid") or "")
                # 换到另一个账号的 cookie 时不能沿用旧 uid, 否则自动回复
                # 会把"自己"判成对方; 同账号刷新则保留。
                if old_webid and new_webid and old_webid != new_webid:
                    old_uid = None
                    different_account = True
                if (old_tg_pub and new_tg_pub and old_tg_pub != new_tg_pub) or (
                    old_sid and new_sid and old_sid != new_sid
                ):
                    session_replaced = True
                if not new_webid and old_webid:
                    # 网页登录只下发 session, 不下发 webid; 设备 webid 属于
                    # 同一浏览器, 刷新 cookie 时补回, 否则签名物料会被清空。
                    cookies["webid"] = old_webid
                a.cookies = cookies
            security_material = kw.get("security_material")
            if cookies or uid is not None or security_material:
                effective_uid = uid if uid is not None else old_uid
                sm = _derive_sign_material(a.cookies, uid=effective_uid,
                                           fingerprint=a.fingerprint)
                if not different_account:
                    for key in ("webid", "uifid", "msToken", "verifyFp", "fp"):
                        if not sm.get(key) and old_sm.get(key):
                            sm[key] = old_sm[key]
                # 更新网页 cookies 时保留 PC/IM 专用会话；
                # 仅在未替换 sessionid / bd_ticket_guard_pubKey 时才继承旧 TicketGuard 私钥，
                # 避免用旧私钥去签新 Cookie 触发公钥不匹配或踢线。
                for key in ("im_sessionid", "im_session_uid", "im_session_source"):
                    if old_sm.get(key):
                        sm[key] = old_sm[key]
                if not (different_account or session_replaced):
                    for key in ("tg_priv_key", "tg_ticket", "tg_ts_sign",
                                "tg_aes_sign_safari", "tg_server_cert", "dtrait"):
                        if old_sm.get(key):
                            sm[key] = old_sm[key]
                if isinstance(security_material, dict):
                    for key in ("tg_priv_key", "tg_ticket", "tg_ts_sign",
                                "tg_aes_sign_safari", "tg_server_cert", "dtrait"):
                        if security_material.get(key):
                            sm[key] = str(security_material[key])
                a.sign_material = sm
            for k in ("label", "note", "proxy_url", "role_tags", "group_name", "daily_quota"):
                if k in kw:
                    val = kw[k]
                    if k == "proxy_url":
                        setattr(a, k, validated_proxy)
                    elif val is not None:
                        setattr(a, k, val)
            if "enabled" in kw and kw["enabled"] is not None:
                a.enabled = bool(kw["enabled"])
            try:
                self._save()
            except Exception:
                (a.label, a.cookies, a.sign_material, a.note,
                 a.last_used, a.enabled, a.proxy_url) = snapshot
                raise
            if cookies:
                try:
                    from .session_guard import clear_account_session
                    clear_account_session(account_id)
                except Exception:
                    pass
            return a

    def im_cookies(self, a: Any) -> Dict[str, str]:
        """IM HTTP 专用 cookie：优先 im_sessionid，绝不污染 web cookies。"""
        sid = str((getattr(a, "sign_material", {}) or {}).get("im_sessionid") or "")
        if sid:
            return {"sessionid": sid}
        return dict(getattr(a, "cookies", {}) or {})

    def set_im_session(self, account_id: str, sessionid: str,
                       uid: Optional[str] = None,
                       source: str = "pc-client") -> Account:
        """只写入 IM 专用 sessionid，不替换网页 cookies。

        抖音 imapi 只认 PC 客户端签发的 sessionid；把它与网页 cookies
        分开存，避免 PC 会话替换后作品/评论等 Web 接口失效。
        """
        sid = str(sessionid or "").strip()
        if not sid:
            raise ValueError("sessionid 不能为空")
        with _STORE_LOCK:
            a = self.get(account_id)
            old_sm = dict(a.sign_material)
            sm = dict(a.sign_material)
            sm["im_sessionid"] = sid
            if uid:
                sm["im_session_uid"] = str(uid)
            sm["im_session_source"] = source
            a.sign_material = sm
            try:
                self._save()
            except Exception:
                a.sign_material = old_sm
                raise
            try:
                from .session_guard import clear_account_session
                clear_account_session(account_id)
            except Exception:
                pass
            return a

    def clear_im_session(self, account_id: str) -> Account:
        with _STORE_LOCK:
            a = self.get(account_id)
            old_sm = dict(a.sign_material)
            sm = dict(a.sign_material)
            for key in ("im_sessionid", "im_session_uid", "im_session_source"):
                sm.pop(key, None)
            a.sign_material = sm
            try:
                self._save()
            except Exception:
                a.sign_material = old_sm
                raise
            try:
                from .session_guard import clear_account_session
                clear_account_session(account_id)
            except Exception:
                pass
            return a

    def update_profile(
        self,
        account_id: str,
        raw_profile: Dict[str, Any],
        *,
        auto_rename_placeholder: bool = True,
    ) -> Optional[Account]:
        """持久化账号的平台个人基本信息（头像、昵称、平台号/UID、简介、粉丝/关注/作品/获赞）。

        若原 label 为自动生成的占位名（如 ``抖音_9924``、``扫码-用户...``），则自动替换为真实昵称。
        """
        if not isinstance(raw_profile, dict) or not raw_profile:
            return None

        def _s(key: str, *alts: str) -> str:
            for k in (key, *alts):
                v = raw_profile.get(k)
                if v is not None and str(v).strip():
                    return str(v).strip()
            return ""

        def _i(key: str, *alts: str) -> Optional[int]:
            for k in (key, *alts):
                v = raw_profile.get(k)
                if v is None or v == "":
                    continue
                try:
                    return max(0, int(v))
                except (TypeError, ValueError):
                    continue
            return None

        with _STORE_LOCK:
            try:
                a = self.get(account_id)
            except KeyError:
                return None
            old_profile = dict(a.profile or {})
            old_label = a.label
            old_sm = dict(a.sign_material or {})

            merged = dict(old_profile)
            nick = _s("nickname", "screen_name", "uname", "username", "name")
            avatar = _s("avatar_url", "avatar", "face", "imageb", "images")
            uid = _s("uid", "user_id", "mid")
            sec_uid = _s("sec_uid")
            handle = _s("handle", "display_id", "unique_id", "short_id", "red_id")
            sig = _s("signature", "desc", "sign", "bio")
            vip = _s("vip_label", "is_verified", "verified_label")
            ip_loc = _s("ip_location")

            if nick:
                merged["nickname"] = nick[:80]
            if avatar:
                merged["avatar_url"] = avatar[:1024]
            if uid:
                merged["uid"] = uid[:64]
            if sec_uid:
                merged["sec_uid"] = sec_uid[:160]
            if handle:
                merged["handle"] = handle[:64]
            if "signature" in raw_profile or "desc" in raw_profile or "sign" in raw_profile or sig:
                merged["signature"] = sig[:300]
            if vip:
                merged["vip_label"] = vip[:64]
            if ip_loc:
                merged["ip_location"] = ip_loc[:64]

            for dst, keys in (
                ("follower_count", ("follower_count", "fans", "follower")),
                ("following_count", ("following_count", "follows", "following")),
                ("aweme_count", ("aweme_count", "notes_count", "video_count")),
                ("favorited_count", ("favorited_count", "total_favorited", "liked_count", "interaction_count")),
            ):
                val = _i(*keys)
                if val is not None:
                    merged[dst] = val

            merged["fetched_at"] = time.time()
            a.profile = merged

            if uid and str(a.sign_material.get("uid") or "") != uid:
                sm = dict(a.sign_material)
                sm["uid"] = uid
                a.sign_material = sm

            # 若 label 为自动占位名（如 抖音_9924 / 小红书_1234 / 扫码-用户xxx / Cookie 导入），自动更新为真实昵称
            if auto_rename_placeholder and nick:
                cur_lbl = (a.label or "").strip()
                is_placeholder = (
                    not cur_lbl
                    or cur_lbl == a.account_id
                    or bool(re.match(r"^(抖音|小红书|B站|快手|视频号|douyin|xiaohongshu|bilibili|kuaishou|wechat_channels)[_-]\d{3,6}$", cur_lbl, re.I))
                    or cur_lbl.startswith(("扫码-用户", "扫码账号", "小红书扫码账号", "小红书-", "Cookie导入"))
                )
                if is_placeholder:
                    a.label = nick[:48]

            try:
                self._save()
            except Exception:
                a.profile = old_profile
                a.label = old_label
                a.sign_material = old_sm
                raise
            return a

    def delete(self, account_id: str) -> None:
        with _STORE_LOCK:
            old = self.get(account_id)
            old_default = self._default_id
            old_owner_defaults = dict(self._owner_defaults)
            del self._accounts[account_id]
            if self._default_id == account_id:
                self._default_id = None
            for oid, aid in list(self._owner_defaults.items()):
                if aid == account_id:
                    self._owner_defaults.pop(oid, None)
            try:
                self._save()
            except Exception:
                self._accounts[account_id] = old
                self._default_id = old_default
                self._owner_defaults = old_owner_defaults
                raise

    def set_default(
        self,
        account_id: str,
        owner_id: Optional[str] = None,
        is_admin: bool = True,
    ) -> Account:
        """设置默认账号：管理员更新全局 default_id；普通租户仅更新自身 owner_defaults。"""
        with _STORE_LOCK:
            a = self.get(account_id)
            if not is_admin:
                oid = str(owner_id or "").strip()
                if not oid:
                    raise PermissionError("未登录，无权设置默认账号")
                acct_owner = str(getattr(a, "owner_id", "admin") or "admin").strip()
                if acct_owner != oid:
                    raise PermissionError("无权将其他租户的账号设为默认")
                old_od = dict(self._owner_defaults)
                if self._owner_defaults.get(oid) == account_id:
                    return a
                self._owner_defaults[oid] = account_id
                try:
                    self._save()
                except Exception:
                    self._owner_defaults = old_od
                    raise
                return a
            old_default = self._default_id
            if old_default == account_id:
                return a
            self._default_id = account_id
            try:
                self._save()
            except Exception:
                self._default_id = old_default
                raise
            return a

    def set_enabled(self, account_id: str, enabled: bool) -> Account:
        with _STORE_LOCK:
            a = self.get(account_id)
            old = bool(a.enabled)
            new = bool(enabled)
            if old == new:
                return a
            a.enabled = new
            try:
                self._save()
            except Exception:
                a.enabled = old
                raise
            return a

    def touch(self, account_id: str) -> None:
        with _STORE_LOCK:
            try:
                self._accounts[account_id].last_used = time.time()
            except KeyError:
                pass

    # ---------- F1: 设备指纹绑定 ----------
    def set_fingerprint(self, account_id: str, mode: str,
                        fp: Optional[str] = None,
                        verify_fp: Optional[str] = None) -> Account:
        """给账号绑定设备指纹 (random 内部生成 / custom 用户自定)。

        * mode=random: 不传 fp 时按观测格式随机生成并写入; 调用方显式传
          fp/verify_fp 时 (扫码导入要绑"本次会话指纹") 原样入库, kind 仍记
          为 random —— 但**必须过硬性校验** (非空/无空白/不含 cookie 凭据值,
          与 custom 同规): 指纹字段会随请求参数对外下发, 显式传值同样可能
          把凭据粘进来。
        * mode=custom: 仅做硬性校验 (非空、无空白/换行、不含 cookie 凭据值,
          :meth:`fingerprint.hard_validate`), 用户形状优先。
        * 写入后同步覆盖该账号内存里的 sign_material.fp/verifyFp —— 运行期
          客户端下一次组装请求即生效; _save 失败整体回滚。

        Raises:
            KeyError: 账号不存在。
            ValueError: mode 非法或 custom 校验不过 (reason 可直接展示)。
        """
        with _STORE_LOCK:
            a = self.get(account_id)
            mode = str(mode or "").lower()
            old_fingerprint = dict(a.fingerprint or {})
            old_sm = dict(a.sign_material)
            if mode == "random":
                nv = str(fp or "").strip()
                if not nv:
                    nv, vv = random_fingerprint()
                else:
                    vv = str(verify_fp or "").strip() or nv
                    # 显式传入与 mode=custom 同规 (硬性校验): 空白/凭据值拦截。
                    # 随机生成值 (canonical) 天然可过, 不影响自动路径。
                    ok, reason = validate_custom(nv, vv, cookies=a.cookies)
                    if not ok:
                        raise ValueError(reason)
            elif mode == "custom":
                nv = str(fp or "").strip()
                vv = str(verify_fp or "").strip()
                ok, reason = validate_custom(nv, vv, cookies=a.cookies)
                if not ok:
                    raise ValueError(reason)
            else:
                raise ValueError("mode 必须是 random 或 custom")
            a.fingerprint = {"kind": mode, "fp": nv, "verify_fp": vv,
                             "updated_at": time.time()}
            a.sign_material = dict(old_sm)
            a.sign_material["fp"] = nv
            a.sign_material["verifyFp"] = vv
            try:
                self._save()
            except Exception:
                a.fingerprint = old_fingerprint
                a.sign_material = old_sm
                raise
            return a

    def fingerprint_of(self, account_id: str) -> Optional[Dict[str, Any]]:
        """取账号的指纹绑定; 未绑定/账号不存在都返回 None (沿用旧推导)。"""
        with _STORE_LOCK:
            a = self._accounts.get(account_id)
            if a is None:
                return None
            f = dict(a.fingerprint or {})
            return f if f.get("fp") else None

    def login_fingerprint(self, account_id: Optional[str] = None
                          ) -> Dict[str, str]:
        """扫码出码用的 (fp, verify_fp)。

        * account_id 已绑定 → 沿用绑定指纹 (kind="bound");
        * 否则随机生成不落库 (kind="random"), 由导入阶段再绑定到账号。
        绝不复用其它账号 (含默认账号) 的指纹 —— 共享指纹是既往
        "uifid/msToken/fp 全局注入导致串号"事故的同类问题, 不能重演。
        """
        bound = self.fingerprint_of(account_id or "") if account_id else None
        if bound:
            return {"kind": "bound",
                    "fp": str(bound.get("fp") or ""),
                    "verify_fp": str(bound.get("verify_fp") or "")}
        fp, vfp = random_fingerprint()
        return {"kind": "random", "fp": fp, "verify_fp": vfp}

    # ---------- 导入 ----------
    def import_cookie_file(self, label: str, path: Optional[str] = None,
                           note: str = "", owner_id: str = "admin") -> Account:
        p = path or os.path.join(OUT, "cookie_parsed.json")
        if not os.path.exists(p):
            raise FileNotFoundError("缺少 cookie 文件: %s" % p)
        with open(p, encoding="utf-8") as f:
            cookies = json.load(f)
        if not isinstance(cookies, dict) or not cookies:
            raise ValueError("cookie 文件必须是扁平的 JSON 键值对象")
        clean_cookies: Dict[str, str] = {}
        for k, v in cookies.items():
            if not isinstance(k, str) or not isinstance(v, str):
                raise ValueError("cookie 文件只允许字符串键和字符串值，拒绝嵌套对象或列表")
            if k.strip() and v.strip():
                clean_cookies[k.strip()] = v.strip()
        if not clean_cookies:
            raise ValueError("cookie 文件中不包含有效的字符串 Cookie 键值")
        return self.add(label, clean_cookies, note=note, owner_id=owner_id)

    def import_current(self, label: str = "默认账号", note: str = "", owner_id: str = "admin") -> Account:
        """把仓库里现成的单账号物料导入为第一个账号(幂等: 同 webid 覆盖)。"""
        p = os.path.join(OUT, "cookie_parsed.json")
        if not os.path.exists(p):
            raise FileNotFoundError(
                "缺少 out/cookie_parsed.json —— 请先运行 python protocol/refresh_session.py")
        return self.import_cookie_file(label, p, note, owner_id=owner_id)

    def default(self, owner_id: Optional[str] = None, is_admin: bool = False,
                platform: Optional[str] = None) -> Optional[Account]:
        """显式默认(且启用)优先, 否则第一个启用账号, 全禁用则 None。严格按租户与平台隔离。"""
        plat = str(platform or "").strip().lower()
        plat_filter = plat if (plat and plat != "all") else None

        def _plat_ok(acc: Account) -> bool:
            if not plat_filter:
                return True
            return (str(getattr(acc, "platform", "douyin") or "douyin").strip().lower() or "douyin") == plat_filter

        with _STORE_LOCK:
            if not is_admin:
                # 严禁匿名/空 owner_id 在非管理员模式下回退到全局/admin 默认账号（fail-closed）
                oid = str(owner_id or "").strip() if owner_id is not None else ""
                if owner_id is not None and not oid:
                    return None
                if oid:
                    od = self._owner_defaults.get(oid)
                    if od:
                        a = self._accounts.get(od)
                        if a is not None and a.enabled and getattr(a, "owner_id", "admin") == oid and _plat_ok(a):
                            return a
                    if self._default_id:
                        a = self._accounts.get(self._default_id)
                        if a is not None and a.enabled and getattr(a, "owner_id", "admin") == oid and _plat_ok(a):
                            return a
                    for a in self.list(owner_id=oid, is_admin=False, platform=plat_filter):
                        if a.enabled:
                            return a
                    return None
            if self._default_id:
                a = self._accounts.get(self._default_id)
                if a is not None and a.enabled and _plat_ok(a):
                    return a
            for a in self.list(platform=plat_filter):
                if a.enabled:
                    return a
            return None

    def is_default(self, account_id: str, owner_id: Optional[str] = None, is_admin: bool = False,
                   platform: Optional[str] = None) -> bool:
        a = self.default(owner_id=owner_id, is_admin=is_admin, platform=platform)
        return bool(a is not None and a.account_id == account_id)


# ---------- 客户端工厂 ----------

def _sign_material_with_cache_fallback(material: Optional[Dict[str, str]],
                                       cookies: Optional[Dict[str, str]] = None
                                       ) -> Dict[str, str]:
    """组装运行期签名物料: 账号 material + cookie 兜底 + 全局 msToken 缓存兜底。

    * 账号自己的 sign_material 是权威 (多账号隔离优先);
    * webid/uifid/fp/verifyFp 缺失时从**本账号** cookies 补 (同一浏览器设备);
    * 账号自己没有 msToken 时才用全局轮换缓存兜底 —— 只在客户端实例的
      内存里生效, 绝不写回 accounts.json (见 :func:`_cache_ms_token`,
      把全局 token 落进每个账号正是当年"物料全局注入导致串号"的事故)。
    """
    s = dict(material or {})
    c = cookies or {}
    s.setdefault("webid", c.get("webid", ""))
    s.setdefault("uifid", c.get("UIFID") or c.get("uifid", ""))
    s.setdefault("fp", c.get("s_v_web_id", ""))
    s.setdefault("verifyFp", c.get("s_v_web_id", ""))
    if not s.get("msToken"):
        try:
            cached = _cache_ms_token()
        except Exception:                                   # noqa: BLE001
            cached = ""
        if cached:
            s["msToken"] = cached
    return s


def _build_douyin_client(account: Account, sign: bool = True, delay: float = 2.0,
                         verbose: bool = False, allow_write: bool = False,
                         abogus: str = None):
    from protocol.douyin_client_v5 import DouyinClient  # noqa: E402

    # 默认优先真 a_bogus（bdms 桥）：X-Bogus 只是 16 字符兜底，
    # 受保护接口（profile/self、history/read、comment/publish）长期用
    # 假 a_bogus 容易被风控判成未登录。Node 或脚本缺失时自动回退。
    if abogus is None:
        env = (os.environ.get("DY_ABOGUS") or "").strip()
        if env:
            abogus = env
        else:
            try:
                import shutil
                if (shutil.which("node")
                        and os.path.exists(os.path.join(PROTO,
                                                        "abogus_bdms.js"))):
                    abogus = "bdms"
            except Exception:
                abogus = None

    class _Bound(DouyinClient):
        def _load_cookies(self_inner):
            return dict(account.cookies)

        def _load_sign_material(self_inner):
            return _sign_material_with_cache_fallback(
                account.sign_material, account.cookies)

    proxy = account.get_proxy_url() if hasattr(account, "get_proxy_url") else getattr(account, 'proxy_url', None)
    c = _Bound(sign=sign, delay=delay, verbose=verbose, allow_write=allow_write,
               abogus=abogus, proxy_url=proxy)
    c._account = account
    return c


class AccountClient:
    """按账号与平台分发构造客户端：抖音走 DouyinClient，其他平台走对应 PlatformAdapter。"""

    _cache: Dict[str, Any] = {}

    @classmethod
    def build(cls, account: Account, sign: bool = True, delay: float = 2.0,
              verbose: bool = False, allow_write: bool = False,
              abogus: str = None, **extra):
        plat = str(getattr(account, "platform", "douyin") or "douyin").strip().lower() or "douyin"
        if plat != "douyin":
            from .platforms import get_platform_registry
            adapter = get_platform_registry().get(plat)
            if adapter is None:
                raise RuntimeError(f"未注册的平台适配器: {plat}")
            return adapter.build_client(
                account, sign=sign, delay=delay, verbose=verbose,
                allow_write=allow_write, abogus=abogus, **extra,
            )
        return _build_douyin_client(
            account, sign=sign, delay=delay, verbose=verbose,
            allow_write=allow_write, abogus=abogus,
        )


_STORE: Optional[AccountStore] = None


def store() -> AccountStore:
    global _STORE
    if _STORE is None:
        _STORE = AccountStore()
    return _STORE


def client_for(account_id: str = None, platform: Optional[str] = None, **kw):
    """取账号并构造客户端; account_id 省略时用当前租户（及指定平台）默认账号。执行严格租户隔离校验。"""
    from .auth import current_user_var, get_current_user, in_http_request_var
    raw_ctx = current_user_var.get()
    in_http = in_http_request_var.get()
    u = get_current_user()
    is_admin = (u.get("role") == "admin")
    user_id = (u.get("id") or "").strip()
    st = store()
    if not user_id:
        # 区分「真正的后台守护线程 (raw_ctx is None 且不在 HTTP 请求链中)」与「未登录 HTTP 匿名请求」：
        # 未登录 HTTP 请求严禁回退到管理员/系统账号（fail-closed）！
        if raw_ctx is not None or in_http:
            raise PermissionError("未登录，无权使用任何托管账号")
        if account_id:
            a = st.get(account_id)
        else:
            a = st.default(is_admin=True, platform=platform)
        if a is None:
            raise RuntimeError("尚未导入任何可用账号, 请先在「账号」页导入 Cookie")
        st.touch(a.account_id)
        return AccountClient.build(a, **kw), a
    if account_id:
        a = st.get(account_id)
        if not is_admin and getattr(a, "owner_id", "admin") != user_id:
            raise PermissionError("无权使用此账号: %s" % account_id)
        if platform and platform != "all":
            ap = str(getattr(a, "platform", "douyin") or "douyin").strip().lower()
            if ap != str(platform).strip().lower():
                raise ValueError(f"账号 {account_id} 属于平台 {ap}，与请求的平台 {platform} 不匹配")
    else:
        a = st.default(owner_id=user_id, is_admin=is_admin, platform=platform)
    if a is None:
        raise RuntimeError("尚未导入任何可用账号, 请先在「账号」页导入 Cookie")
    st.touch(a.account_id)
    return AccountClient.build(a, **kw), a


# ---------------------------------------------------------------- 多账号矩阵协同与调度引擎
class MatrixDispatcher:
    """多账号协同联动调度器: 负责分布式采集负载均衡与配额熔断接力"""

    def __init__(self, acc_store: Optional[AccountStore] = None,
                 owner_id: Optional[str] = None, is_admin: bool = False):
        self._st = acc_store if acc_store is not None else store()
        self._owner_id = owner_id
        self._is_admin = bool(is_admin)

    def list_matrix_accounts(self, role: Optional[str] = None, group: Optional[str] = None) -> List[Account]:
        """按矩阵角色与分组筛选可用账号"""
        all_acc = [
            a for a in self._st.list(owner_id=self._owner_id, is_admin=self._is_admin)
            if a.enabled
        ]
        if role:
            all_acc = [a for a in all_acc if role in getattr(a, "role_tags", [])]
        if group:
            all_acc = [a for a in all_acc if getattr(a, "group_name", "默认分组") == group]
        return all_acc

    def dispatch_rooms(self, room_ids: List[str], role: str = "monitor") -> Dict[str, List[str]]:
        """在多个监控账号间负载均衡均摊直播间采集任务"""
        monitors = self.list_matrix_accounts(role=role)
        if not monitors:
            monitors = [
                a for a in self._st.list(owner_id=self._owner_id, is_admin=self._is_admin)
                if a.enabled
            ]
        if not monitors or not room_ids:
            return {}
        
        allocation: Dict[str, List[str]] = {a.account_id: [] for a in monitors}
        for i, rid in enumerate(room_ids):
            target_account = monitors[i % len(monitors)]
            allocation[target_account.account_id].append(rid)
        return allocation

    def get_matrix_summary(self) -> Dict[str, Any]:
        """获取全矩阵账号资产与负载健康大盘"""
        accounts = self._st.list(owner_id=self._owner_id, is_admin=self._is_admin)
        roles_count: Dict[str, int] = {}
        groups_count: Dict[str, int] = {}
        for a in accounts:
            grp = getattr(a, "group_name", "默认分组")
            groups_count[grp] = groups_count.get(grp, 0) + 1
            for r in getattr(a, "role_tags", []):
                roles_count[r] = roles_count.get(r, 0) + 1
        return {
            "total_accounts": len(accounts),
            "enabled_accounts": len([a for a in accounts if a.enabled]),
            "with_proxy": len([a for a in accounts if getattr(a, "proxy_url", None)]),
            "roles": roles_count,
            "groups": groups_count,
        }
