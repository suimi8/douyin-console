import argparse
import asyncio
import base64
import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.parse

from pathlib import Path

_shadow_dir = Path(__file__).resolve().parent
_shadowed = [p for p in sys.path if Path(p).resolve() == _shadow_dir]
for p in _shadowed:
    sys.path.remove(p)
import urllib.request
import http.client
for p in _shadowed:
    sys.path.append(p)
from contextlib import suppress
from pathlib import Path

import websockets

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.stderr.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parents[1]
CHROME = r"C:\Program Files\Google\Chrome\Application\chrome.exe"

# IM 聊天界面入口。
#
# ⚠ 曾经硬编码成 ``https://im.douyin.com/`` —— **那个域名不存在(NXDOMAIN)**,
#   导致 Chrome 落到 chrome-error://chromewebdata/, 而后又因为系统走 Clash
#   TUN(fake-ip 198.18.0.0/16) 把 NXDOMAIN 表现为 TLS handshake alert,
#   一度被误判成"代理拦截 im.douyin.com"。教训: 拿不存在的主机做诊断,
#   结论必然跑偏。
#
# 实测(2026-10-18): IM 界面挂在主站下, ``imapi.douyin.com`` 是 API 主机。
IM_URL = "https://www.douyin.com/user/self?from_tab_name=main"
IM_API_HOST = "imapi.douyin.com"

def new_profile() -> Path:
    """P3-17 (2026-11-06 审计): 每次运行 mkdtemp 生成唯一 profile 目录。

    原为 tempdir 下可预测的固定名（``opencode/chrome-capture-cli``），
    现改为不可预测唯一目录 —— 运行结束由调用方 rmtree，纯临时语义不变。
    """
    return Path(tempfile.mkdtemp(prefix="chrome-capture-cli-"))
DOMAINS = (
    ".douyin.com", "douyin.com",
    ".bytedance.com", "bytedance.com",
    ".douyinvod.com", "douyinvod.com",
    ".byteimg.com", "byteimg.com",
    ".zijieapi.com", "zijieapi.com",
)
INTEREST = ("/v1/", "/v2/", "/v3/", "/im/", "/message", "imapi", "frontier", "/webcast/")



def parse_pb(buf):
    fields, i, n = [], 0, len(buf)

    def rvar(i):
        r, s = 0, 0
        while i < n:
            b = buf[i]; i += 1
            r |= (b & 0x7F) << s
            if not (b & 0x80):
                break
            s += 7
        return r, i

    while i < n:
        try:
            tag, i = rvar(i)
            f, wt = tag >> 3, tag & 7
            if wt == 0:
                v, i = rvar(i); fields.append((f, "varint", v))
            elif wt == 1:
                fields.append((f, "fixed64", buf[i:i + 8].hex())); i += 8
            elif wt == 2:
                ln, i = rvar(i); fields.append((f, "bytes", buf[i:i + ln])); i += ln
            elif wt == 5:
                fields.append((f, "fixed32", buf[i:i + 4].hex())); i += 4
            else:
                break
        except Exception:
            break
    return fields


def shorten(u, n=80):
    return u if len(u) <= n else u[: n - 1] + "…"


def host_ok(url):
    if not url:
        return False
    h = urllib.parse.urlparse(url).netloc.split(":")[0].lower()
    if not h:
        return False
    for d in DOMAINS:
        if h == d or h.endswith(d if d.startswith(".") else "." + d):
            return True
    return False


def want_http_url(url):
    if not host_ok(url):
        return False
    return any(s in url for s in INTEREST)


# ---------------- 落盘统一脱敏 ----------------
# 敏感 header 键判定: 键名(转小写)包含下列任一子串, 即将整个值替换为 REDACTED。
# 覆盖 Cookie/Set-Cookie/Authorization/msToken/a_bogus/X-Bogus/bd-ticket-guard/
# sessionid/passport_csrf_token/x-secsdk-csrf-token/x-secsdk-web-signature 等。
_SENSITIVE_KEY_HINTS = (
    "cookie", "authorization", "token", "ticket-guard", "sessionid",
    "bogus", "secret", "signature", "api-key", "csrf",
)
REDACTED = "[REDACTED]"

# URL query 中的敏感参数名 (转小写精确匹配)
_SENSITIVE_QUERY_PARAMS = {
    "mstoken", "ms_token", "a_bogus", "x_bogus", "x-bogus", "_signature",
    "verifyfp", "fp", "sessionid", "sessionid_ss", "sessionid-ss",
    "sid_guard", "sid_tt", "sid", "uid_tt", "uid_tt_ss", "ttwid", "uifid",
    "webid", "passport_csrf_token", "token", "access_token",
    "bd-ticket-guard-ig-tool", "bd-ticket-guard-version",
    "bd-ticket-guard-client", "bd-ticket-guard-iteration-version",
}

# 文本(WS 文本帧 / postData)中的 key=value / "key":"value" 敏感对。
# 键后允许一个闭引号, 覆盖 JSON 形式 ("msToken":"xxx") 与 url/表单形式 (msToken=xxx)。
_SENSITIVE_KV_RE = re.compile(
    r'(?i)\b(sessionid(?:[-_]ss)?|sid_guard|sid_tt|uid_tt(?:[-_]ss)?|'
    r'ms_?token|a_bogus|x[-_]bogus|_signature|verifyfp|passport_csrf_token|'
    r'ttwid|webid|uifid|bd-ticket-guard[-\w]*|authorization|access[-_]token)\b'
    r'(["\']?)(\s*[=:]\s*)(["\']?)[A-Za-z0-9._\-+/=%~]{6,}\4')
_SENSITIVE_BEARER_RE = re.compile(r'(?i)bearer\s+[A-Za-z0-9._\-+/=]{10,}')


def redact_headers(headers):
    """headers 字典敏感键整体值替换 (大小写不敏感), 返回新 dict, 不改入参。"""
    if not isinstance(headers, dict):
        return headers
    out = {}
    for k, v in headers.items():
        kl = str(k).lower()
        out[k] = REDACTED if any(h in kl for h in _SENSITIVE_KEY_HINTS) else v
    return out


def redact_url(url):
    """替换 url query 中的敏感参数值; 无敏感参数时原样返回。"""
    try:
        parts = urllib.parse.urlsplit(url)
        if not parts.query:
            return url
        pairs = urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
    except Exception:
        return url
    changed = False
    for i, (k, _) in enumerate(pairs):
        if k.lower() in _SENSITIVE_QUERY_PARAMS:
            pairs[i] = (k, REDACTED)
            changed = True
    if not changed:
        return url
    return urllib.parse.urlunsplit(
        (parts.scheme, parts.netloc, parts.path,
         urllib.parse.urlencode(pairs), parts.fragment))


def redact_text(s):
    """对文本(WS 文本帧 / postData)做敏感值正则脱敏。"""
    if not isinstance(s, str) or not s:
        return s
    # Bearer 先行: 避免 kv 正则把 "Bearer" 当成 authorization 的短值吞掉
    s = _SENSITIVE_BEARER_RE.sub(lambda m: "Bearer " + REDACTED, s)
    return _SENSITIVE_KV_RE.sub(
        lambda m: (m.group(1) + m.group(2) + m.group(3) + m.group(4)
                   + REDACTED + m.group(4)), s)


def mask_known_secrets(buf, secrets):
    """用等长 b'#' 掩码替换 buf 中的已知敏感值。

    等长替换保证 protobuf 长度前缀不变, 不破坏二进制帧结构。
    """
    out = buf
    hits = 0
    for s in secrets or ():
        if not s:
            continue
        b = s.encode("utf-8", "replace") if isinstance(s, str) else bytes(s)
        if len(b) < 6:
            continue  # 过短容易误杀普通字段
        if b in out:
            out = out.replace(b, b"#" * len(b))
            hits += 1
    return out, hits


def redact_frame_payload(raw, secrets=(), opcode=None):
    """尽力脱敏 WS 帧负载, 返回 (bytes, mode)。

    mode 含义 (落盘记录的 "redaction" 字段):
      text   - 文本帧: Bearer/kv 正则 + 已知值替换, 已脱敏
      binary - 二进制帧: 已知敏感值等长掩码命中 (尽力脱敏, 结构不变)
      none   - 二进制帧且无法定位敏感值, 原样保留 (可能含敏感数据, 分析时注意)
    """
    masked, hits = mask_known_secrets(raw, secrets)
    if opcode == 2:
        # protobuf 等二进制帧: 值无键名可循, 只做已知值等长掩码;
        # 不做文本正则, 避免重编码改变长度而破坏帧结构。
        return masked, ("binary" if hits else "none")
    try:
        text = masked.decode("utf-8")
    except UnicodeDecodeError:
        return masked, ("binary" if hits else "none")
    return redact_text(text).encode("utf-8"), "text"


def _master_key_path_for(accounts_path):
    """密文账号文件的密钥路径: 优先取与账号文件同目录的 master.key
    (key@file 便携场景), 否则回退到默认 console/data/master.key。"""
    cand = Path(accounts_path).resolve().parent / "master.key"
    if cand.exists():
        return str(cand)
    return str(ROOT / "console" / "data" / "master.key")


def load_accounts_data(path):
    """读取账号文件, 兼容旧明文 JSON 与 SecretBox 加密 envelope。"""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if isinstance(data, dict) and data.get("enc") == 1:
        root = str(ROOT)
        if root not in sys.path:
            sys.path.insert(0, root)
        from console.accounts import ACCOUNTS_CIPHER_CID
        from console.cryptobox import get_box
        box = get_box(_master_key_path_for(path))
        data = box.open_json(data["payload"], ACCOUNTS_CIPHER_CID)
    return data


def load_cookies(ref):
    """加载账号 cookie; 返回 (CDP cookies, 已知敏感值列表)。

    后者用于抓包时对 WS 二进制帧做等长掩码深度脱敏。
    """
    if "@" in ref:
        key, path = ref.rsplit("@", 1)
        data = load_accounts_data(path)
    else:
        key = ref
        data = load_accounts_data(ROOT / "console" / "data" / "accounts.json")
    accounts = data.get("accounts") or []
    if not accounts:
        raise SystemExit("no accounts found")
    if len(accounts) == 1:
        acc = accounts[0]
    else:
        k = key.lower()
        acc = None
        for a in accounts:
            lbl = str(a.get("label", "")).lower()
            aid = str(a.get("account_id", "")).lower()
            if k and (k == lbl or k == aid):
                acc = a
                break
        if acc is None:
            raise SystemExit("account not found: " + key)
    cooks = acc.get("cookies") or {}
    secrets = [str(v) for v in cooks.values() if v]
    for v in (acc.get("sign_material") or {}).values():
        if v:
            secrets.append(str(v))
    print(f"loaded {len(cooks)} cookie keys")
    return [
        {"name": name, "value": value, "domain": ".douyin.com", "path": "/",
         "secure": True, "httpOnly": False, "sameSite": "Lax"}
        for name, value in cooks.items()
    ], secrets


class JW:
    def __init__(self, path):
        self.path = str(path)
        self.t0 = None
        self.n = {}
        self.f = open(self.path, "w", encoding="utf-8", newline="\n")

    def w(self, kind, obj):
        ts = round(time.time() - self.t0, 3) if self.t0 is not None else 0.0
        rec = {"kind": kind, "ts": ts}
        rec.update(obj)
        self.f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        self.f.flush()
        self.n[kind] = self.n.get(kind, 0) + 1


class CDP:
    def __init__(self, ws):
        self.ws = ws
        self.mid = 0
        self.pending = {}
        self.handlers = []
        self.stopped = False
        self.task = None

    async def recv_loop(self):
        try:
            async for raw in self.ws:
                msg = json.loads(raw)
                if "id" in msg:
                    fut = self.pending.pop(msg.get("id"), None)
                    if fut is not None and not fut.done():
                        fut.set_result(msg)
                        continue
                for h in self.handlers:
                    try:
                        h(msg)
                    except Exception:
                        pass
        except Exception:
            pass
        self.stopped = True

    async def cmd(self, method, params, sid=None):
        self.mid += 1
        mid = self.mid
        body = {"id": mid, "method": method, "params": params}
        if sid:
            body["sessionId"] = sid
        fut = asyncio.get_running_loop().create_future()
        self.pending[mid] = fut
        await self.ws.send(json.dumps(body))
        try:
            res = await asyncio.wait_for(fut, 30)
        finally:
            self.pending.pop(mid, None)
        if res.get("error"):
            raise RuntimeError(f"{method}: {res['error']}")
        return res

    async def close(self):
        if self.task is not None:
            self.task.cancel()
            with suppress(Exception):
                await self.task
        with suppress(Exception):
            await self.ws.close()
        self.stopped = True


class Handler:
    def __init__(self, writer, want_http, want_ws, secrets=()):
        self.w = writer
        self.want_http = want_http
        self.want_ws = want_ws
        # 已知敏感值(账号 cookie / 签名物料), 用于 WS 帧等长掩码深度脱敏
        self.secrets = list(secrets)
        self.chans = {}
        self.hand = {}

    def frame(self, rid, f, d):
        op = f.get("opcode")
        data = f.get("payloadData", "")
        try:
            if op == 2:
                raw = base64.b64decode(data)
            else:
                raw = data.encode("utf-8", "replace")
        except Exception:
            raw = data.encode("utf-8", "replace")
        out, mode = redact_frame_payload(raw, self.secrets, op)
        self.w.w("frame", {"channel": shorten(self.chans.get(rid, "")), "dir": d,
                           "op": op, "bytes": len(raw),
                           "b64": base64.b64encode(out).decode("ascii"),
                           "redaction": mode})

    def on_event(self, msg):
        m = msg.get("method", "")
        p = msg.get("params", {})
        if m == "Network.requestWillBeSent" and self.want_http:
            req = p.get("request", {})
            url = req.get("url", "")
            if want_http_url(url):
                self.w.w("http_req", {"url": redact_url(url),
                                      "method": req.get("method", "GET"),
                                      "headers": redact_headers(req.get("headers", {})),
                                      "postData": redact_text(req.get("postData", ""))})
        elif m == "Network.responseReceived" and self.want_http:
            rsp = p.get("response", {})
            url = rsp.get("url", "")
            if want_http_url(url):
                self.w.w("http_rsp", {"url": redact_url(url),
                                      "status": rsp.get("status"),
                                      "statusText": rsp.get("statusText", ""),
                                      "headers": redact_headers(rsp.get("headers", {}))})
        elif m == "Network.webSocketCreated" and self.want_ws:
            self.chans[p.get("requestId")] = p.get("url", "")
        elif m == "Network.webSocketWillSendHandshakeRequest" and self.want_ws:
            rid = p.get("requestId")
            self.hand[rid] = {"url": self.chans.get(rid, ""),
                              "requestHeaders": redact_headers(
                                  p.get("request", {}).get("headers", {}))}
        elif m == "Network.webSocketHandshakeResponseReceived" and self.want_ws:
            rid = p.get("requestId")
            st = self.hand.pop(rid, {})
            rsp = p.get("response", {})
            if st or self.chans.get(rid):
                self.w.w("ws_open", {"url": st.get("url") or self.chans.get(rid, ""),
                                     "status": rsp.get("status"),
                                     "statusText": rsp.get("statusText", ""),
                                     "requestHeaders": redact_headers(st.get("requestHeaders", {})),
                                     "responseHeaders": redact_headers(rsp.get("headers", {}))})
        elif m in ("Network.webSocketFrameSent", "Network.webSocketFrameReceived") and self.want_ws:
            self.frame(p.get("requestId"), p.get("frame", {}), "SENT" if m.endswith("Sent") else "RECV")


async def wait_cdp(port):
    end = time.time() + 30
    while time.time() < end:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=2) as r:
                return json.loads(r.read().decode("utf-8"))
        except Exception:
            await asyncio.sleep(0.3)
    return None


def kill_chrome(proc):
    if proc is None or proc.poll() is not None:
        return
    subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True, text=True)


async def run(a):
    out_dir = Path(a.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / "capture.jsonl"
    stop_file = Path(a.stop_file)
    if stop_file.exists():
        stop_file.unlink()
        print(f"removed stale stop file: {stop_file}")
    cookies, secrets = load_cookies(a.cookies) if a.cookies else ([], [])
    profile = new_profile()
    # CDP Origin 白名单: 默认收紧为 localhost, 需显式 --allow-origins 才放开
    allow_origins = a.allow_origins or "http://localhost,http://127.0.0.1"
    proc = subprocess.Popen([
        CHROME,
        f"--remote-debugging-port={a.port}",
        f"--remote-allow-origins={allow_origins}",
        f"--user-data-dir={profile}",
        "--no-first-run",
        "--no-default-browser-check",
        "--window-size=1200,900",
    ])
    print(f"chrome pid {proc.pid} cdp :{a.port}")
    writer = None
    cdp = None
    reason = "error"
    t0 = time.time()
    try:
        ver = await wait_cdp(a.port)
        if ver is None:
            raise SystemExit(f"cdp not reachable on :{a.port}")
        async with websockets.connect(ver["webSocketDebuggerUrl"], max_size=None) as bws:
            cdp = CDP(bws)
            cdp.task = asyncio.create_task(cdp.recv_loop())
            ta = await cdp.cmd("Target.createTarget", {"url": "about:blank", "newWindow": True})
            tid = ta["result"]["targetId"]
            at = await cdp.cmd("Target.attachToTarget", {"targetId": tid, "flatten": True})
            sid = at["result"]["sessionId"]
            await cdp.cmd("Network.enable", {"maxPostDataSize": 2000000}, sid)
            await cdp.cmd("Page.enable", {}, sid)
            if cookies:
                await cdp.cmd("Network.setCookies", {"cookies": cookies}, sid)
            writer = JW(out_path)
            handler = Handler(writer, not a.no_http, not a.no_ws, secrets)
            cdp.handlers.append(handler.on_event)
            t0 = time.time()
            writer.t0 = t0
            await cdp.cmd("Page.navigate", {"url": IM_URL}, sid)
            print(f"capture started -> {out_path}")
            print(f"duration {a.duration}s stop-file {stop_file}")
            print("observe-only: operate the page manually; capture ends at duration or stop file")
            end_at = t0 + a.duration
            last = t0
            while True:
                if stop_file.exists():
                    reason = "stop-file"
                    break
                if time.time() >= end_at:
                    reason = "duration"
                    break
                if cdp.stopped:
                    reason = "browser-closed"
                    break
                now = time.time()
                if now - last >= 5:
                    el = int(now - t0)
                    print(f"[{el // 60:02d}:{el % 60:02d}] http={writer.n.get('http_req', 0)} rsp={writer.n.get('http_rsp', 0)} ws={writer.n.get('ws_open', 0)} frame={writer.n.get('frame', 0)}")
                    last = now
                await asyncio.sleep(0.5)
    finally:
        if cdp is not None:
            await cdp.close()
        kill_chrome(proc)
        shutil.rmtree(profile, ignore_errors=True)
        if writer is not None:
            writer.w("meta", {"closed": True, "reason": reason, "duration": round(time.time() - t0, 3), "counters": dict(writer.n)})
            writer.f.close()
            print(f"capture closed ({reason}) -> {writer.path}")


def build_args():
    ap = argparse.ArgumentParser(prog="capture_cli.py", description="douyin im packet capture (observe-only)")
    ap.add_argument("--out", default=str(Path.cwd() / "out" / "capture" / time.strftime("%Y%m%d-%H%M%S")))
    ap.add_argument("--duration", type=int, default=60 * 45, help="capture window seconds (max 7200)")
    ap.add_argument("--stop-file", default=str(ROOT / "_work" / "capture_stop"))
    ap.add_argument("--cookies", default=None, help="account key, or key@file; omit to open im without login cookies")
    ap.add_argument("--port", type=int, default=9222)
    ap.add_argument("--no-http", action="store_true")
    ap.add_argument("--no-ws", action="store_true")
    ap.add_argument("--allow-origins", default=None,
                    help="CDP --remote-allow-origins value; default tightened to "
                         "http://localhost,http://127.0.0.1, pass '*' etc. to open up")
    a = ap.parse_args()
    if a.duration > 7200:
        a.duration = 7200
    if a.duration <= 0:
        a.duration = 2700
    return a


def main():
    a = build_args()
    try:
        asyncio.run(run(a))
    except KeyboardInterrupt:
        print("interrupted")


if __name__ == "__main__":
    main()
