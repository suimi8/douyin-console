"""从本机抖音 PC 客户端导入 IM 可用会话（不抓包）。

背景（2026-10-21 实测）：
- PC 客户端没有独立登录协议，它只是 CEF 加载 www.douyin.com 的官方页面；
- 但它的 Cookie 库保存的是**官方 SDK 登录后**的会话，IM HTTP 接受；
- 浏览器里用裸 fetch 扫码得到的会话可能出生即死（passport heartbeat 401）。

本模块只做三件事：
1. 读取 ``%APPDATA%\\douyin\\Network\\Cookies``（Chromium v10：
   AES-256-GCM，key = DPAPI(Local State os_crypt.encrypted_key)，
   明文前 32 字节 = sha256(host_key)）；
2. 用 passport heartbeat + IM ``get_list(limit=1)`` 只读校验；
3. 校验通过后按 uid 合并进账号库（默认 dry-run，不写盘）。

不发送任何 IM 消息；不记录 cookie 明文。
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import ctypes
import hashlib
import json
import os
import re
import shutil
import sqlite3
import tempfile
import urllib.parse
from ctypes import wintypes
from pathlib import Path
from typing import Any, Dict, List, Optional

import httpx

PC_DIR = Path(os.path.expandvars(r"%APPDATA%\douyin"))
COOKIE_DB = PC_DIR / "Network" / "Cookies"
LOCAL_STATE = PC_DIR / "Local State"
SESSION_KEYS = ("sessionid", "sessionid_ss", "sid_tt", "sid_guard")

PASSPORT_BEAT = "https://www.douyin.com/passport/token/beat/web/"
PASSPORT_QUERY = {
    "passport_jssdk_version": "3.4.9",
    "passport_jssdk_type": "normal",
    "is_from_ttaccountsdk": "1",
    "aid": "6383",
    "language": "zh",
    "account_app_language": "zh-CN",
    "scene": "boot",
    "account_sdk_source": "web",
}


class PCSessionError(RuntimeError):
    """PC Cookie 读取/解密失败。"""


# ---------------------------------------------------------------------------
# Windows DPAPI
# ---------------------------------------------------------------------------
class _BLOB(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD),
                ("pbData", ctypes.POINTER(ctypes.c_char))]


def _dpapi(blob: bytes) -> bytes:
    if os.name != "nt":
        raise PCSessionError("PC Cookie 解密只支持 Windows")
    src = _BLOB(len(blob), ctypes.cast(
        ctypes.create_string_buffer(blob), ctypes.POINTER(ctypes.c_char)))
    out = _BLOB()
    ok = ctypes.windll.crypt32.CryptUnprotectData(
        ctypes.byref(src), None, None, None, None, 1, ctypes.byref(out))
    if not ok:
        raise PCSessionError("CryptUnprotectData 失败 (DPAPI)")
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(out.pbData)


def _os_crypt_key(local_state: Dict[str, Any]) -> bytes:
    enc = str((local_state.get("os_crypt") or {}).get("encrypted_key") or "")
    if not enc:
        raise PCSessionError("Local State 缺少 os_crypt.encrypted_key")
    raw = base64.b64decode(enc)
    if not raw.startswith(b"DPAPI"):
        raise PCSessionError("os_crypt.encrypted_key 不是 DPAPI 包裹格式")
    key = _dpapi(raw[5:])
    if len(key) < 32:
        raise PCSessionError("os_crypt key 长度异常: %d" % len(key))
    return key[-32:]


# ---------------------------------------------------------------------------
# v10 Cookie 解密
# ---------------------------------------------------------------------------
def _decrypt_v10(encrypted: bytes, key: bytes, host_key: str) -> Optional[str]:
    """v10 = 'v10' + 12B nonce + AES-256-GCM(sha256(host)[:32] + value)。"""
    if not encrypted:
        return None
    if encrypted.startswith(b"v20"):
        raise PCSessionError(
            "PC Cookie 使用了 v20 App-Bound 加密，当前无法在外部解密；"
            "请改用官方页面 SDK 扫码登录")
    if not encrypted.startswith((b"v10", b"v11")):
        return None
    nonce = encrypted[3:15]
    ct = encrypted[15:]
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        pt = AESGCM(key).decrypt(nonce, ct, None)
    except Exception as exc:  # noqa: BLE001
        raise PCSessionError("Cookie AES-GCM 解密失败: %s" % exc)
    if len(pt) < 32:
        return None
    # Chromium 新格式在明文前加 32 字节 domain hash
    return pt[32:].decode("utf-8", "replace")


def decrypt_cookie_db(db: Path, key: bytes) -> Dict[str, str]:
    """复制 Cookie DB（含 WAL）后解密，返回 ``name -> value``。"""
    db = Path(db)
    if not db.exists():
        raise PCSessionError("找不到 PC Cookie 库: %s" % db)
    tmpdir = Path(tempfile.mkdtemp(prefix="dy_pc_cookie_"))
    dst = tmpdir / "Cookies"
    try:
        copied = False
        try:
            shutil.copyfile(db, dst)
            for ext in ("-wal", "-shm", "-journal"):
                src = Path(str(db) + ext)
                if src.exists() and src.stat().st_size > 0:
                    shutil.copyfile(src, Path(str(dst) + ext))
            copied = True
        except PermissionError:
            # Chromium 运行时可能独占 Cookie 库；SQLite online backup 可在
            # 不停止客户端的情况下拿一致性快照。
            src = sqlite3.connect(
                db.resolve().as_uri() + "?mode=ro",
                uri=True, timeout=5)
            try:
                src.execute("PRAGMA busy_timeout=5000")
                out = sqlite3.connect(str(dst), timeout=5)
                try:
                    src.backup(out)
                finally:
                    out.close()
                copied = True
            finally:
                src.close()
        if not copied:
            raise PCSessionError("无法读取 PC Cookie 库")
        con = sqlite3.connect(str(dst))
        try:
            rows = con.execute(
                "SELECT host_key, name, encrypted_value FROM cookies").fetchall()
        finally:
            con.close()
        out: Dict[str, str] = {}
        for host, name, enc in rows:
            host = str(host or "")
            if "douyin.com" not in host:
                continue
            try:
                val = _decrypt_v10(bytes(enc or b""), key, host)
            except PCSessionError:
                raise
            except Exception:  # noqa: BLE001
                continue
            if not val:
                continue
            # 同名 cookie 优先 .douyin.com / 更长值（通常是最新会话）
            old = out.get(name)
            if old is None or len(val) >= len(old):
                out[name] = val
        return out
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)



def read_pc_webid(base: Optional[Path] = None) -> str:
    """从 PC 客户端 Local Storage leveldb 的 SysInfo 读取 webid。"""
    root = Path(base) if base else PC_DIR
    ld = root / "Local Storage" / "leveldb"
    if not ld.exists():
        return ""
    import re as _re
    for fp in sorted(ld.glob("*"), key=lambda x: x.stat().st_mtime, reverse=True):
        try:
            b = fp.read_bytes()
        except Exception:
            continue
        for m in _re.finditer(rb'webid"?:?\s*"?(\d{15,20})', b):
            return m.group(1).decode("ascii", "ignore")
    return ""


def read_pc_cookies(appdata: Optional[str] = None) -> Dict[str, str]:
    base = Path(appdata) if appdata else PC_DIR
    ls_path = base / "Local State"
    db_path = base / "Network" / "Cookies"
    if not ls_path.exists():
        raise PCSessionError("找不到 PC 客户端 Local State: %s" % ls_path)
    if not db_path.exists():
        raise PCSessionError("找不到 PC 客户端 Cookie 库: %s" % db_path)
    with open(ls_path, encoding="utf-8") as f:
        local_state = json.load(f)
    key = _os_crypt_key(local_state)
    cookies = decrypt_cookie_db(db_path, key)
    # PC 客户端不把 webid 放在 cookie 里，而在 Local Storage 的 SysInfo 中。
    if not cookies.get("webid"):
        wid = read_pc_webid(base)
        if wid:
            cookies["webid"] = wid
    if not cookies.get("sessionid"):
        raise PCSessionError(
            "PC Cookie 库里没有 sessionid；请先在 PC 客户端登录")
    return cookies


def read_pc_cookies_any(appdata: Optional[str] = None) -> Dict[str, Any]:
    """读 PC 会话；客户端运行时把 Cookies 库独占锁定, 自动回退快照。

    W4b (2026-10-21) 实测: douyin 客户端在跑时 ``Cookies`` /
    ``Cookies.bak_`` 全部 ``PermissionError`` (-fileshare 拒绝), esentutl
    /y 与只读 SQLite 连接同样失败 —— 客户端没退出时活会话读不出来。
    回退顺序: 正式 Cookies → Network/ 下最新的 ``Cookies.bak_*`` →
    ``Partitions/*/Network/Cookies`` (都没有 sessionid 时逐个试)。
    **快照可能滞后**: 会话被新登录顶掉的场景下, 先于快照的导入会被
    ``validate()`` 判为 ``session_kicked_or_expired``, 结论仍然可信。

    :returns: ``{"cookies", "source", "stale_underlying"}``。
    source: ``"live"`` / ``"snapshot:<文件名>"`` / ``""`` (全失败)。
    """
    base = Path(appdata) if appdata else PC_DIR
    ls_path = base / "Local State"
    if not ls_path.exists():
        raise PCSessionError("找不到 PC 客户端 Local State: %s" % ls_path)
    with open(ls_path, encoding="utf-8") as f:
        local_state = json.load(f)
    key = _os_crypt_key(local_state)
    out: Dict[str, Any] = {"cookies": {}, "source": "",
                           "stale_underlying": False}
    live = base / "Network" / "Cookies"
    if live.exists():
        try:
            cs = decrypt_cookie_db(live, key)
        except PCSessionError:
            raise
        except Exception:                                   # noqa: BLE001
            cs = {}
        if str(cs.get("sessionid") or ""):
            out.update({"cookies": cs, "source": "live"})
            return out
    cands: List[Path] = []
    net = base / "Network"
    if net.exists():
        baks = sorted(net.glob("Cookies.bak_*"),
                      key=lambda p: p.stat().st_mtime, reverse=True)
        cands.extend(baks)
    for parts_dir in sorted((base / "Partitions").glob("*")):
        part_net = parts_dir / "Network"
        if part_net.exists():
            cands.append(part_net / "Cookies")
    for cand in cands:
        if not cand.exists():
            continue
        try:
            cs = decrypt_cookie_db(cand, key)
        except PCSessionError:
            raise
        except Exception:                                   # noqa: BLE001
            continue
        if str(cs.get("sessionid") or ""):
            out.update({"cookies": cs, "source": "snapshot:" + cand.name,
                        "stale_underlying": live.exists()})
            return out
    if live.exists():
        # 正式库存在但解不出 sessionid (未登录/全被锁) —— 给出原始错误路径
        try:
            decrypt_cookie_db(live, key)
        except PCSessionError:
            raise
        except Exception as exc:                            # noqa: BLE001
            raise PCSessionError("PC Cookie 库读取失败: %s" % exc)
        raise PCSessionError(
            "PC Cookie 库里没有 sessionid；请先在 PC 客户端登录")
    raise PCSessionError("找不到可用的 PC Cookie 库 (正式库与快照均不存在)")


_COOKIE_PAIR_RE = re.compile(
    r"([A-Za-z][A-Za-z0-9_\-\.]*)\s*=\s*([^;\r\n]+)")


def parse_cookie_text(text: str) -> Dict[str, str]:
    """把粘贴的会话文本宽松解析成 cookies dict，解析失败的段跳过不抛错。

    接受: 整段 ``Cookie:`` 请求头、单行 ``k=v; k=v``、多行 ``k=v``、
    JSON 对象、Set-Cookie 行。值两侧引号/空白剥掉；同键重复时取首次出现。
    """
    raw = str(text or "").strip()
    if not raw:
        return {}
    raw = re.sub(r"(?im)^\s*(?:set-)?cookie\s*:\s*", "", raw)
    if raw.startswith("{"):
        try:
            data = json.loads(raw)
        except Exception:                                   # noqa: BLE001
            data = None
        if isinstance(data, dict):
            return {str(k): str(v).strip().strip('"').strip("'")
                    for k, v in data.items() if str(v or "").strip()}
    out: Dict[str, str] = {}
    for m in _COOKIE_PAIR_RE.finditer(raw):
        k = m.group(1).strip()
        v = m.group(2).strip().strip('"').strip("'")
        if k and v:
            out.setdefault(k, v)
    # 兜底: 整段就是一段裸 sessionid 值 (32~64 位 hex) —— 用户直接粘值。
    if "sessionid" not in out and re.fullmatch(r"(?i)[0-9a-f]{16,128}", raw):
        out["sessionid"] = raw
    return out


def uid_from_cookies(cookies: Dict[str, str]) -> str:
    """从 PC Cookie 里提取 uid；PhoneResumeUidCacheV1 是 URL 编码的 uid map。"""
    raw = str(cookies.get("PhoneResumeUidCacheV1") or "")
    if raw:
        try:
            import urllib.parse
            dec = urllib.parse.unquote(raw)
            obj = json.loads(dec)
            if isinstance(obj, dict):
                for k in obj:
                    if str(k).isdigit() and len(str(k)) >= 6:
                        return str(k)
        except Exception:
            pass
        nums = re.findall(r"(?<!\d)(\d{8,12})(?!\d)", raw)
        if nums:
            return nums[0]
    for key in ("uid", "user_id", "user_unique_id"):
        val = str(cookies.get(key) or "")
        if val.isdigit() and len(val) >= 6:
            return val
    return ""


# ---------------------------------------------------------------------------
# 只读校验
# ---------------------------------------------------------------------------
def _map_error(msg: str) -> str:
    if ("unexepcted session length" in msg
            or "{14: 99}" in msg or "{14:99}" in msg):
        return "im_session_invalid"
    return "im_upstream_error"


def classify_session_probes(im: Optional[Dict[str, Any]] = None,
                            hb: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """把两组只读探测 (imapi get_list / passport heartbeat) 归一成结论。

    判据 (W4, 2026-10-21 十余组实测):
    - ``im_session_invalid`` (上游 b'unexepcted session length') 当前
      账号库/PC 客户端/历史官方会话全部样本都伴随 beat 401
      ``session_expired`` —— 这是「会话被顶替/过期」的确定性指纹,
      任何 cookie 组装/重试都救不回, 只能重新登录;
    - im 拒但 beat 正常 → 会话对 imapi 单独被拒 (异常态, 需进一步看);
    - 其它报错 → im_upstream_error (网络/风控/未知), 不下结论。
    返回 ``{"verdict": ..., "reason_code": ..., "hint": ...}``, 绝不
    携带任何凭据值。
    """
    im = im or {}
    hb = hb or {}
    code = str(im.get("code") or "")
    hb_code = str(hb.get("code") or "")
    if not im and not hb:
        return {"verdict": "none", "reason_code": "no_probe",
                "hint": "没有可用的探测结果 (账号无任何 sessionid)",
                "im_code": None, "heartbeat_code": None}
    if im.get("ok"):
        verdict = "im_ok"
        hint = "IM 会话可用 (imapi 接受当前登录态)"
        reason_code = "ok"
    elif code == "im_session_invalid" and hb_code == "session_expired":
        verdict = "session_kicked_or_expired"
        reason_code = "session_kicked_or_expired"
        hint = ("登录态已被服务端作废: 同一账号每次重新扫码登录会顶掉"
                "上一次的会话 (单会话策略), 会话过期同样如此。补救只有"
                "重新扫码登录(PC 客户端或官方页面), 已有 cookie 无法复活")
    elif code == "im_session_invalid":
        verdict = "imapi_only_reject"
        reason_code = "imapi_only_reject"
        hint = ("imapi 拒绝该会话但 passport 心跳正常 (异常组合)。建议先"
                "清掉 IM 专用会话再重新导入; 若复现请到控制台 IM 附录登记")
    else:
        verdict = "im_upstream_error"
        reason_code = str(code or "im_upstream_error")
        hint = ("IM 探测失败但不是会话失效 (网络/风控/上游异常)。"
                "详情见 error 字段; 不要用该结论作任何删除依据")
    return {"verdict": verdict, "reason_code": reason_code, "hint": hint,
            "im_code": code or None, "heartbeat_code": hb_code or None}


async def probe_passport(cookies: Dict[str, str],
                         timeout: float = 15.0) -> Dict[str, Any]:
    headers = {
        "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                       "AppleWebKit/537.36 (KHTML, like Gecko) "
                       "Chrome/155.0.0.0 Safari/537.36 Edg/155.0.0.0"),
        "Referer": "https://www.douyin.com/",
        "Accept": "application/json, text/plain, */*",
    }
    csrf = str(cookies.get("passport_csrf_token") or "")
    if csrf:
        headers["x-tt-passport-csrf-token"] = csrf
    try:
        async with httpx.AsyncClient(
                timeout=timeout, headers=headers, cookies=cookies,
                follow_redirects=False, trust_env=False) as c:
            r = await c.get(PASSPORT_BEAT, params=PASSPORT_QUERY)
        try:
            body = r.json()
        except Exception:  # noqa: BLE001
            body = {}
        data = body.get("data") or {}
        ec = int(data.get("error_code") or body.get("error_code") or 0)
        desc = str(data.get("description") or body.get("message") or "")
        return {"ok": r.status_code == 200 and ec == 0,
                "http": r.status_code, "error_code": ec,
                "description": desc,
                "code": "session_expired" if ec == 401 else
                        ("ok" if ec == 0 else "passport_error")}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "http": 0, "error_code": 0,
                "description": "%s: %s" % (type(exc).__name__, exc),
                "code": "network"}


async def probe_im(cookies: Dict[str, str], uid: str = "",
                   timeout: float = 20.0) -> Dict[str, Any]:
    from .im import IMClient
    eff_uid = uid or uid_from_cookies(cookies)
    try:
        async with IMClient(cookies, self_uid=eff_uid, timeout=timeout) as c:
            r = await c.conversations(limit=5)
        self_uid = str(getattr(c, "self_uid", "") or eff_uid or "")
        sample: List[str] = []
        for conv in (r.get("conversations") or [])[:5]:
            cid = str(conv.get("conversation_id") or "")
            if not cid:
                continue
            if not sample:
                sample.append(cid)
            if len(sample) < 3 and cid.startswith("0:1:"):
                sample.append(cid)
            if not self_uid:
                self_uid = str(conv.get("self_uid") or "")
        return {"ok": True, "count": int(r.get("count") or 0),
                "conversations": len(r.get("conversations") or []),
                "self_uid": self_uid, "sample_convs": sample[:3],
                "code": "ok"}
    except Exception as exc:  # noqa: BLE001
        msg = "%s: %s" % (type(exc).__name__, exc)
        return {"ok": False, "count": 0, "code": _map_error(msg),
                "error": msg}


async def validate(cookies: Dict[str, str], uid: str = "") -> Dict[str, Any]:
    eff_uid = uid or uid_from_cookies(cookies)
    hb = await probe_passport(cookies)
    im = await probe_im(cookies, eff_uid)
    # self uid 优先: PhoneResumeUidCacheV1 等 cookie 值不是 uid (带 "22" 前缀),
    # 以 IM 会话数据反推的 self_uid 为准, 探测不可用时才回退 cookie/hint。
    uid = str(im.get("self_uid") or eff_uid or "")
    # W4: IM 探测(降码)才是决定性判据。心跳只覆盖 **web passport** 登录态,
    # 而本模块导入只写 ``im_sessionid`` (imapi 专用, 与 web 登录态独立):
    # - 裸 {sessionid} 探测补不上 passport_csrf_token, beat 有误报先例;
    # - 官方 SDK 会话在 web passport 侧被换登录顶掉, 但 imapi 侧仍可用。
    # 因此 ``ok`` 只看 im; heartbeat 结果降级为参考信息继续随探测回传。
    ok = bool(im.get("ok"))
    code = "ok" if ok else str(im.get("code") or "im_upstream_error")
    detail = (im.get("error") or hb.get("description") or "")
    out = {"ok": ok, "uid": uid, "heartbeat": hb, "im": im,
           "code": code, "detail": detail,
           "verdict": classify_session_probes(im, hb)}
    if ok and not hb.get("ok"):
        # imapi 可用但 beat 401: web 登录态确实变了(或裸 cookie 误报),
        # 不否决导入, 但要在结果里显眼提示, 避免误以为 web 全量会话也在。
        hb = out["heartbeat"]
        out["heartbeat_note"] = ("imapi 侧会话可用, 但 passport 心跳 %s"
                                 " (%s) —— web 全量 cookie 可能已被"
                                 "新登录顶掉; IM-only 导入不受影响"
                                 % (hb.get("code"), hb.get("description")))
    return out


# ---------------------------------------------------------------------------
# 导入账号库
# ---------------------------------------------------------------------------
def import_session(cookies: Dict[str, str], *,
                   account_id: Optional[str] = None,
                   label: Optional[str] = None,
                   uid: Optional[str] = None,
                   dry_run: bool = True,
                   im_only: bool = True) -> Dict[str, Any]:
    """按 uid 合并进账号库；默认 dry-run，不写盘。

    ``im_only=True`` 时只写入 ``sign_material.im_sessionid``，**不替换**
    账号的网页 cookies；这样作品/评论等 Web 接口不会因为 PC 会话而失效。
    只有账号库里完全没有该 uid 时才新建一个 PC 账号。
    """
    from .accounts import store
    st = store()
    uid = str(uid or uid_from_cookies(cookies) or "")
    existing = None
    if account_id:
        try:
            existing = st.get(account_id)
        except KeyError:
            existing = None
    if existing is None and uid:
        for a in st.list():
            if str(a.sign_material.get("uid") or "") == uid:
                existing = a
                break
    plan = {
        "account_id": existing.account_id if existing else None,
        "uid": uid,
        "cookie_count": len(cookies),
        "updated": bool(existing),
        "im_only": bool(im_only),
        "dry_run": bool(dry_run),
        "label": label or (existing.label if existing else "PC 客户端"),
    }
    if dry_run:
        return plan
    note = "PC 客户端 IM 会话导入（跟随客户端登录态）"
    sid = str(cookies.get("sessionid") or "")
    if existing and im_only:
        a = st.set_im_session(existing.account_id, sid, uid=uid or None,
                              source="pc-client")
    elif existing:
        a = st.update(existing.account_id, cookies=cookies, uid=uid or None,
                      note=note, label=label or existing.label)
    else:
        a = st.add(label or "PC 客户端", cookies, note=note, uid=uid or None)
        if im_only and sid:
            a = st.set_im_session(a.account_id, sid, uid=uid or None,
                                  source="pc-client")
    plan["account_id"] = a.account_id
    plan["cookie_count"] = len(a.cookies)
    plan["im_sessionid"] = bool(a.sign_material.get("im_sessionid"))
    return plan


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def _main() -> int:
    ap = argparse.ArgumentParser(description="导入抖音 PC 客户端 IM 会话")
    ap.add_argument("--appdata", default=None,
                    help="douyin 数据目录（默认 %%APPDATA%%\\douyin）")
    ap.add_argument("--validate-only", action="store_true")
    ap.add_argument("--import", dest="do_import", action="store_true")
    ap.add_argument("--account-id", default=None)
    ap.add_argument("--label", default=None)
    args = ap.parse_args()

    cookies = read_pc_cookies(args.appdata)
    print("cookies=%d sessionid=%d"
          % (len(cookies), len(cookies.get("sessionid") or "")))
    res = asyncio.run(validate(cookies))
    print("uid=%s heartbeat=%s im=%s code=%s"
          % (res.get("uid") or "?", res["heartbeat"].get("code"),
             res["im"].get("code"), res["code"]))
    if not res.get("ok"):
        print("detail=%s" % res.get("detail"))
        return 2
    if args.validate_only or not args.do_import:
        print("dry-run: pass --import to write accounts.json")
        return 0
    plan = import_session(cookies, account_id=args.account_id,
                          label=args.label, uid=res.get("uid"),
                          dry_run=False)
    print(json.dumps(plan, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
