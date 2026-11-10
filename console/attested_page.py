"""页面证明通道：用无头 Chrome 里的官方 SDK 给 passport 请求补 TicketGuard。

背景（2026-10-22 实测）：
- `send_code` / `sms_login` 这类敏感接口，纯 Python 请求一律 2156；
- 在页面上下文里 `fetch()`，页面 JS（window.securitySDK）会自动补
  `bd-ticket-guard-*` 头 + `a_bogus` + cookie，服务端就放行。

本模块把「一个常驻无头 Chrome + 页面内 fetch」封装成同步 API，供 protocol_sms 调用。
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import json
import os
import subprocess
import sys

import threading
import time
import urllib.request
from pathlib import Path
from typing import Any, Dict, Optional

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from .auth_qr_browser import find_chrome, _wait_cdp  # noqa: E402

# P3-17 (2026-11-06 审计): profile 归类为「承载复用状态」—— 页面会话/登录
# 物料持久保存在 profile 里（_kill_profile_chrome 只杀残留进程、不清目录，
# 下次启动直接复用），因此**不能** mkdtemp（会丢登录态）；同时不能放系统
# TEMP（路径可预测、不受 gitignore 保护）。迁到 console/data/ 下：整目录
# 已 gitignore 且仅本机可读，与 console.token 等敏感运行态同级。
DATA_DIR = Path(__file__).resolve().parent / "data"
PROFILE_DIR = DATA_DIR / "attested_profile"
HOME = "https://www.douyin.com/user/self?from_tab_name=main"


def _chrome_launch_args(exe: str, port: int, profile: Path) -> list:
    """构造 Edge/Chrome 启动参数（抽出便于离线测试断言）。"""
    return [
        exe,
        "--remote-debugging-port=%d" % port,
        # P3-18 (2026-11-06 审计): CDP 端口必须收紧来源白名单，仅允许本机
        # 回环地址连接 —— 否则本机任意进程可连 CDP 操控这个已登录浏览器。
        # 与 auth_qr_browser._launch 已收紧的 --remote-allow-origins 对齐。
        "--remote-allow-origins=http://127.0.0.1",
        "--user-data-dir=%s" % profile,
        "--no-first-run", "--no-default-browser-check", "--headless=new",
        "--window-size=1280,900",
        # 页面内需要直连 imapi.douyin.com（跨子域 + 自定义 content-type），
        # 该地址的 CORS 预检会拒绝普通页面请求；关掉同源策略后由浏览器
        # 真实发出请求（TLS/HTTP2 指纹、dtrait、cookie 全部天然正确）。
        "--disable-web-security",
        "--disable-features=IsolateOrigins,site-per-process",
        HOME,
    ]


class AttestedPage:
    def __init__(self) -> None:
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._thread: Optional[threading.Thread] = None
        self._ws = None
        self._sid: Optional[str] = None
        self._proc: Optional[subprocess.Popen] = None
        self._mid = 0
        self._lock = threading.Lock()
        self._ready = False

    # ---------------- 内部 ----------------
    def _ensure_loop(self) -> None:
        if self._loop and self._loop.is_running():
            return
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._loop.run_forever, daemon=True)
        self._thread.start()

    def _run(self, coro, timeout: float = 90.0):
        self._ensure_loop()
        fut = asyncio.run_coroutine_threadsafe(coro, self._loop)
        try:
            return fut.result(timeout)
        except concurrent.futures.TimeoutError:
            # ⚠ fut.result 超时**不会取消协程** —— 协程还挂在私有 loop 上
            #   继续跑并占着内部状态。必须真正取消，否则后续所有调用会
            #   在 _lock / _cmd 上级联排队超时（实测 send_code 卡 232s 的根因）。
            fut.cancel()
            raise TimeoutError("页面通道调用超时(%ss), 已取消协程" % timeout)

    async def _cmd(self, method: str, params: Optional[dict] = None,
                   sid: Optional[str] = None, timeout: float = 60.0) -> dict:
        self._mid += 1
        mid = self._mid
        msg = {"id": mid, "method": method, "params": params or {}}
        if sid:
            msg["sessionId"] = sid
        await self._ws.send(json.dumps(msg))
        end = time.time() + timeout
        while time.time() < end:
            raw = await asyncio.wait_for(self._ws.recv(), timeout)
            m = json.loads(raw)
            if m.get("id") == mid:
                if m.get("error"):
                    raise RuntimeError("%s: %s" % (method, m["error"]))
                return m.get("result") or {}
        raise TimeoutError(method)

    async def _start_async(self) -> None:
        import websockets
        if self._ws is not None:
            return
        exe = find_chrome()
        if not exe:
            raise RuntimeError("找不到 Chrome")
        PROFILE_DIR.mkdir(parents=True, exist_ok=True)
        _kill_profile_chrome(PROFILE_DIR)
        await asyncio.sleep(1.0)
        port = _free_port()
        self._proc = subprocess.Popen(
            _chrome_launch_args(exe, port, PROFILE_DIR),
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        ver = await _wait_cdp(port, 30)
        if not ver:
            raise RuntimeError("CDP 未就绪")
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open("http://127.0.0.1:%d/json/list" % port, timeout=5) as r:
            targets = json.loads(r.read().decode())
        page = next((t for t in targets if t.get("type") == "page"), None)
        if not page:
            raise RuntimeError("没有页面 target")
        self._ws = await websockets.connect(ver["webSocketDebuggerUrl"],
                                            max_size=64 * 1024 * 1024,
                                            open_timeout=15, ping_interval=None)
        res = await self._cmd("Target.attachToTarget",
                              {"targetId": page["id"], "flatten": True})
        self._sid = res["sessionId"]
        await self._cmd("Page.enable", {}, self._sid)
        await self._cmd("Runtime.enable", {}, self._sid)
        # 等页面 SDK 真正就绪：能产出带 ree-public-key 的 ticket-guard 头
        probe = ("(async()=>{try{"
                 "if(!window.securitySDK||!window.securitySDK.getBdTicketGuardHeader)"
                 " return 'nosdk';"
                 "const h=await window.securitySDK.getBdTicketGuardHeader("
                 "{url:'https://www.douyin.com/passport/web/send_code/',method:'POST'});"
                 "const k=(h&&h.bdTicketGuardHeaders&&h.bdTicketGuardHeaders['bd-ticket-guard-ree-public-key'])||'';"
                 "return k?('ok:'+k.length):'nokey';"
                 "}catch(e){return 'ERR '+e.message}})()")
        end = time.time() + 120
        reloaded = False
        while time.time() < end:
            await asyncio.sleep(1.5)
            try:
                r = await self._cmd("Runtime.evaluate", {
                    "expression": probe, "awaitPromise": True,
                    "returnByValue": True}, self._sid, 20)
                val = str((r.get("result") or {}).get("value") or "")
                if val.startswith("ok:"):
                    await asyncio.sleep(2.0)   # 让票据/密钥落盘
                    self._ready = True
                    return
                if val == "nosdk" and not reloaded and time.time() > end - 100:
                    reloaded = True
                    try:
                        await self._cmd("Page.reload", {}, self._sid, 30)
                    except Exception:
                        pass
            except Exception:
                pass
        raise RuntimeError("页面 SDK 未就绪")

    # ---------------- 对外 ----------------
    def fetch(self, path: str, query: str, body: str,
              extra_headers: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
        """在页面上下文里 fetch，返回 {"status": int, "json": dict|None, "text": str}。

        ⚠ 页面未就绪时**快速失败**（绝不在这里拉起浏览器）—— 之前在锁内
        `_start_async`（120s 超时 × 2 次重试）会让调用方挂 3-4 分钟，
        前端 20s 就超时了，表现为「一直转圈」。预热由 warmup()/调用方负责。
        """
        last_err = None
        for attempt in (0, 1):
            with self._lock:
                if not self.is_ready():
                    raise RuntimeError(
                        "页面通道未就绪（预热中或已失效）, path=%s" % path)
                try:
                    return self._run(
                        self._fetch_async(path, query, body, extra_headers),
                        timeout=45)
                except Exception as e:                  # noqa: BLE001
                    last_err = e
                    # 通道疑似僵尸（超时/断连）→ 就地重置, 下次调用重建
                    self._reset()
            if attempt == 0:
                time.sleep(1)
        raise RuntimeError("页面通道不可用: %s" % last_err)

    def _reset(self) -> None:
        try:
            if self._proc is not None:
                if os.name == "nt":
                    subprocess.run(["taskkill", "/F", "/T", "/PID", str(self._proc.pid)],
                                   capture_output=True, timeout=10)
                else:
                    self._proc.terminate()
                    try:
                        self._proc.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        self._proc.kill()
        except Exception:
            pass
        self._proc = None
        self._ws = None
        self._sid = None
        self._ready = False

    def is_ready(self) -> bool:
        """页面通道是否已就绪（不触发任何浏览器启动）。"""
        return bool(self._ready and self._ws is not None)

    async def _fetch_async(self, path: str, query: str, body: str,
                           extra_headers: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
        url = path + ("?" + query if query else "")
        hdrs = {"Content-Type": "application/x-www-form-urlencoded"}
        hdrs.update(extra_headers or {})
        js = """(async()=>{try{
          const r = await fetch(%s, {method:'POST', credentials:'include',
            headers:%s,
            body:%s});
          const t = await r.text();
          return JSON.stringify({status:r.status, text:t.slice(0,20000)});
        }catch(e){return JSON.stringify({status:-1, text:'ERR '+e.message})}})()""" % (
            json.dumps(url), json.dumps(hdrs), json.dumps(body))
        r = await self._cmd("Runtime.evaluate", {"expression": js, "awaitPromise": True,
                                                 "returnByValue": True}, self._sid, 90)
        if r.get("exceptionDetails"):
            return {"status": -1, "text": str(r["exceptionDetails"])[:400], "json": None}
        val = (r.get("result") or {}).get("value") or "{}"
        try:
            d = json.loads(val)
        except Exception:
            return {"status": -1, "text": val[:400], "json": None}
        try:
            j = json.loads(d.get("text") or "{}")
        except Exception:
            j = None
        return {"status": int(d.get("status") or -1), "text": d.get("text") or "", "json": j}

    def warmup(self) -> None:
        """后台预热：只把页面拉起来，不发业务请求（首次约 15s）。"""
        try:
            with self._lock:
                if not self._ready or self._ws is None:
                    self._reset()
                    self._run(self._start_async(), timeout=120)
        except Exception:
            pass

    def get(self, path: str, query: str = "",
            extra_headers: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
        """页面内 GET（用于 /api/user/registerWebId 等）。"""
        with self._lock:
            if not self._ready or self._ws is None:
                self._reset()
                self._run(self._start_async(), timeout=120)
            return self._run(self._get_async(path, query, extra_headers), timeout=90)

    async def _get_async(self, path: str, query: str,
                         extra_headers: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
        url = path + ("?" + query if query else "")
        hdrs = dict(extra_headers or {})
        js = """(async()=>{try{
          const r = await fetch(%s, {method:'GET', credentials:'include', headers:%s});
          const t = await r.text();
          return JSON.stringify({status:r.status, text:t.slice(0,4000)});
        }catch(e){return JSON.stringify({status:-1, text:'ERR '+e.message})}})()""" % (json.dumps(url), json.dumps(hdrs))
        r = await self._cmd("Runtime.evaluate", {"expression": js, "awaitPromise": True,
                                                 "returnByValue": True}, self._sid, 90)
        val = (r.get("result") or {}).get("value") or "{}"
        try:
            d = json.loads(val)
        except Exception:
            return {"status": -1, "text": val[:300], "json": None}
        try:
            j = json.loads(d.get("text") or "{}")
        except Exception:
            j = None
        return {"status": int(d.get("status") or -1), "text": d.get("text") or "", "json": j}

    def set_ua_full(self, ua: str, brands=None, platform: str = '"Windows"') -> None:
        """完整 UA override：同步 sec-ch-ua 等客户端提示（否则 UA 与提示矛盾=形态不自洽）。"""
        params = {"userAgent": ua, "acceptLanguage": "zh-CN,zh;q=0.9,en;q=0.8",
                  "platform": platform}
        if brands:
            params["userAgentMetadata"] = {
                "brands": brands,
                "fullVersionList": brands,
                "fullVersion": "155.0.0.0",
                "platform": "Windows",
                "platformVersion": "15.0.0",
                "architecture": "x86",
                "model": "",
                "mobile": False,
                "bitness": "64",
                "wow64": False,
            }
        with self._lock:
            if not self._ready or self._ws is None:
                self._reset()
                self._run(self._start_async(), timeout=120)
            try:
                self._run(self._cmd("Network.setUserAgentOverride", params,
                                    self._sid, 30), timeout=60)
            except Exception:
                pass

    def set_send_headers(self, headers: dict) -> None:
        """补浏览器侧不可由 JS 设置的头（referer/origin/sec-fetch-site/priority）。"""
        with self._lock:
            if not self._ready or self._ws is None:
                return
            try:
                self._run(self._cmd("Network.setExtraHTTPHeaders",
                                    {"headers": {k: v for k, v in headers.items() if v}},
                                    self._sid, 20), timeout=40)
            except Exception:
                pass

    def set_ua(self, ua: str) -> None:
        """覆盖页面 UA（用于伪装 PC 客户端，影响服务端签发的会话端类型）。"""
        with self._lock:
            if not self._ready or self._ws is None:
                self._reset()
                self._run(self._start_async(), timeout=120)
            try:
                self._run(self._cmd("Network.setUserAgentOverride",
                                    {"userAgent": ua, "acceptLanguage": "zh-CN,zh"},
                                    self._sid, 30), timeout=60)
            except Exception:
                pass

    def ensure_webid(self) -> str:
        """从 /api/user/registerWebId 的响应里取 web_id 并写成 webid cookie。"""
        js = r"""(async()=>{try{
          const r = await fetch('/api/user/registerWebId', {credentials:'include'});
          const t = await r.text();
          const m = t.match(/"web_?[iI]d"\s*:\s*"?(\d{5,})"?/);
          if (!m) return '';
          document.cookie = 'webid=' + m[1] + '; path=/; domain=.douyin.com';
          return m[1];
        }catch(e){return ''}})()"""
        with self._lock:
            if not self._ready or self._ws is None:
                self._reset()
                self._run(self._start_async(), timeout=120)
            r = self._run(self._cmd("Runtime.evaluate",
                                    {"expression": js, "awaitPromise": True,
                                     "returnByValue": True}, self._sid, 60), timeout=90)
        return str((r.get("result") or {}).get("value") or "")

    def send_protobuf_cdp(self, url: str, body: bytes,
                          headers: Optional[Dict[str, str]] = None,
                          timeout: float = 60.0) -> Dict[str, Any]:
        """用 CDP 网络层改写请求体，让请求由**真实 Chromium** 发出。

        - Fetch.enable(Request 阶段) 拦截 → Fetch.continueRequest 注入我们的 protobuf
        - Network.responseReceived 读响应体（绕过页面 CORS 限制）
        → TLS/JA3 指纹、sec-fetch-*、dtrait 全部由浏览器提供
        """
        import base64 as _b64
        hdrs = {"content-type": "application/x-protobuf",
                "accept": "application/x-protobuf"}
        hdrs.update(headers or {})
        target = url.split("?")[0]

        async def run() -> Dict[str, Any]:
            try:
                await self._cmd("Network.enable", {}, self._sid, 20)
            except Exception:
                pass
            try:
                await self._cmd("Fetch.enable", {"patterns": [
                    {"urlPattern": target + "*", "requestStage": "Request"},
                    {"urlPattern": target + "*", "requestStage": "Response"}]},
                    self._sid, 20)
            except Exception as e:
                return {"status": -1, "err": "Fetch.enable: %s" % e}

            js = ("(function(){fetch(%s,{method:'POST',credentials:'include',"
                  "headers:{'content-type':'application/x-protobuf'},"
                  "body:new Uint8Array([0])}).catch(function(){});return 'go'})()"
                  % json.dumps(url))
            try:
                await self._cmd("Runtime.evaluate",
                                {"expression": js, "returnByValue": True},
                                self._sid, 20)
            except Exception:
                pass

            req_id = None
            end = time.time() + timeout
            while time.time() < end:
                try:
                    m = json.loads(await asyncio.wait_for(self._ws.recv(), 3))
                except asyncio.TimeoutError:
                    continue
                except Exception:
                    break
                meth = m.get("method")
                params = m.get("params") or {}
                if meth == "Fetch.requestPaused":
                    rid = params.get("requestId")
                    url_ok = (params.get("request") or {}).get("url", "").startswith(target)
                    if params.get("response") is not None:
                        # Response 阶段：先读 body 再放行
                        data = b""
                        try:
                            b = await self._cmd("Fetch.getResponseBody",
                                                {"requestId": rid}, self._sid, 20)
                            raw_b = b.get("body") or ""
                            data = (_b64.b64decode(raw_b) if b.get("base64Encoded")
                                    else raw_b.encode("latin-1", "ignore"))
                        except Exception:
                            data = b""
                        try:
                            await self._cmd("Fetch.continueRequest",
                                            {"requestId": rid}, self._sid, 20)
                        except Exception:
                            pass
                        if url_ok:
                            st = int(((params.get("response") or {}).get("status")) or 0)
                            return {"status": st, "raw": data,
                                    "headers": (params.get("response") or {}).get("headers") or {}}
                    elif url_ok:
                        try:
                            await self._cmd("Fetch.continueRequest", {
                                "requestId": rid,
                                "postData": _b64.b64encode(body).decode(),
                                "headers": [{"name": k, "value": str(v)}
                                            for k, v in hdrs.items()],
                            }, self._sid, 30)
                        except Exception:
                            try:
                                await self._cmd("Fetch.continueRequest",
                                                {"requestId": rid}, self._sid, 20)
                            except Exception:
                                pass
                    else:
                        try:
                            await self._cmd("Fetch.continueRequest",
                                            {"requestId": rid}, self._sid, 20)
                        except Exception:
                            pass
                elif False:
                    pass
            try:
                await self._cmd("Fetch.disable", {}, self._sid, 20)
            except Exception:
                pass
            return {"status": -1, "err": "timeout waiting response"}

        with self._lock:
            if not self._ready or self._ws is None:
                self._reset()
                self._run(self._start_async(), timeout=120)
            return self._run(run(), timeout=int(timeout) + 60)

    def capture_dtrait(self, trigger: str = "/passport/token/beat/web",
                       wait: float = 12.0) -> str:
        """触发一次 SDK 会签名的 consumer 请求，抓取 x-tt-session-dtrait 头。"""
        async def run() -> str:
            try:
                await self._cmd("Network.enable", {}, self._sid, 20)
            except Exception:
                pass
            js = ("(function(){fetch(%s,{method:'POST',credentials:'include',"
                  "headers:{'content-type':'application/x-www-form-urlencoded'},"
                  "body:'aid=6383'}).catch(function(){});return 'started'})()"
                  % json.dumps(trigger))
            try:
                await self._cmd("Runtime.evaluate",
                                {"expression": js, "returnByValue": True},
                                self._sid, 20)
            except Exception:
                pass
            end = time.time() + wait
            while time.time() < end:
                try:
                    m = json.loads(await asyncio.wait_for(self._ws.recv(), 3))
                except asyncio.TimeoutError:
                    continue
                except Exception:
                    return ""
                if m.get("method") == "Network.requestWillBeSent":
                    hdrs = ((m.get("params") or {}).get("request") or {}).get("headers") or {}
                    for k, v in hdrs.items():
                        if str(k).lower() == "x-tt-session-dtrait" and v:
                            return str(v)
            return ""

        with self._lock:
            if not self._ready or self._ws is None:
                self._reset()
                self._run(self._start_async(), timeout=120)
            return self._run(run(), timeout=int(wait) + 60)

    def apply_cookies(self, cookies: Dict[str, str],
                      domain: str = ".douyin.com") -> int:
        """把账号 cookie 注入浏览器，保证页面请求与账号会话一致。"""
        if not cookies:
            return 0
        items = []
        for k, v in cookies.items():
            if not k or v is None:
                continue
            items.append({"name": str(k), "value": str(v), "domain": domain,
                          "path": "/", "secure": True, "httpOnly": False,
                          "sameSite": "Lax"})
        with self._lock:
            if not self._ready or self._ws is None:
                self._reset()
                try:
                    self._run(self._start_async(), timeout=120)
                except Exception:
                    # SDK 就绪探测偶发超时：重置后再试一次完整 warmup
                    self._reset()
                    self._run(self._start_async(), timeout=180)
            try:
                self._run(self._cmd("Storage.setCookies", {"cookies": items},
                                    None, 30), timeout=60)
            except Exception:
                return 0
        return len(items)

    def set_origin_headers(self, origin: str = "https://www.douyin.com") -> None:
        """--disable-web-security 下浏览器不再自动加 Origin，这里补回来。"""
        with self._lock:
            if not self._ready or self._ws is None:
                return
            try:
                self._run(self._cmd("Network.setExtraHTTPHeaders",
                                    {"headers": {"Origin": origin}},
                                    self._sid, 20), timeout=40)
            except Exception:
                pass

    def post_protobuf(self, url: str, body: bytes,
                      headers: Optional[Dict[str, str]] = None,
                      timeout: float = 60.0) -> Dict[str, Any]:
        """从页面内 POST 二进制（protobuf），返回 {status, b64}。

        走浏览器网络栈：真实 TLS 指纹 + SDK 自动追加的 dtrait / ticket-guard。
        """
        import base64 as _b64
        hdrs = {"content-type": "application/x-protobuf",
                "accept": "application/x-protobuf"}
        hdrs.update(headers or {})
        js = r"""(async()=>{try{
          const b = atob(%s);
          const u8 = new Uint8Array(b.length);
          for (let i=0;i<b.length;i++) u8[i]=b.charCodeAt(i);
          const r = await fetch(%s, {method:"POST", credentials:"include",
            headers:%s, body:u8});
          const buf = new Uint8Array(await r.arrayBuffer());
          let s=""; for (let i=0;i<buf.length;i++) s+=String.fromCharCode(buf[i]);
          const hs={}; r.headers.forEach((v,k)=>{hs[k.toLowerCase()]=v;});
          return JSON.stringify({status:r.status, b64:btoa(s), headers:hs});
        }catch(e){return JSON.stringify({status:-1, err:''+e})}})()""" % (
            json.dumps(_b64.b64encode(body).decode()),
            json.dumps(url), json.dumps(hdrs))
        with self._lock:
            if not self._ready or self._ws is None:
                self._reset()
                self._run(self._start_async(), timeout=120)
            r = self._run(self._cmd("Runtime.evaluate",
                                    {"expression": js, "awaitPromise": True,
                                     "returnByValue": True}, self._sid, int(timeout)),
                          timeout=int(timeout) + 30)
        val = (r.get("result") or {}).get("value") or "{}"
        try:
            d = json.loads(val)
        except Exception:
            return {"status": -1, "err": str(val)[:200], "b64": ""}
        if d.get("b64"):
            try:
                d["raw"] = _b64.b64decode(d["b64"])
            except Exception:
                d["raw"] = b""
        return d

    def fetch_full(self, path: str, query: str = "", body: str = "",
                   extra_headers: Optional[Dict[str, str]] = None,
                   method: str = "POST") -> Dict[str, Any]:
        """页面内请求并返回 status/headers/text/json（用于读 bd-ticket-guard-server-data）。"""
        hdrs = dict(extra_headers or {})
        if body and "content-type" not in {k.lower() for k in hdrs}:
            hdrs["content-type"] = "application/x-www-form-urlencoded"
        js = """(async()=>{try{
          const r = await fetch(%s, {method:%s, credentials:'include',
            headers:%s, body:%s});
          const t = await r.text();
          const hs = {}; r.headers.forEach((v,k)=>{hs[k.toLowerCase()]=v;});
          return JSON.stringify({status:r.status, headers:hs, text:t.slice(0,20000)});
        }catch(e){return JSON.stringify({status:-1, headers:{}, text:'ERR '+e.message})}})()""" % (
            json.dumps(path + ("?" + query if query else "")),
            json.dumps(method), json.dumps(hdrs), json.dumps(body))
        with self._lock:
            if not self._ready or self._ws is None:
                self._reset()
                self._run(self._start_async(), timeout=120)
            r = self._run(self._cmd("Runtime.evaluate",
                                    {"expression": js, "awaitPromise": True,
                                     "returnByValue": True}, self._sid, 90), timeout=120)
        val = (r.get("result") or {}).get("value") or "{}"
        try:
            d = json.loads(val)
        except Exception:
            return {"status": -1, "headers": {}, "text": str(val)[:300], "json": None}
        try:
            d["json"] = json.loads(d.get("text") or "{}")
        except Exception:
            d["json"] = None
        return d

    def get_with_ticket_guard(self, path: str, query: str = "",
                              extra_headers: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
        """GET 前先向页面 SDK 要 bd-ticket-guard-* 头（/passport/safe/* 不会自动加）。"""
        hdrs = dict(extra_headers or {})
        with self._lock:
            if not self._ready or self._ws is None:
                self._reset()
                self._run(self._start_async(), timeout=120)
            js = r"""(async()=>{try{
              const u = %s;
              if(!window.securitySDK||!window.securitySDK.getBdTicketGuardHeader) return '{}';
              const r = await window.securitySDK.getBdTicketGuardHeader({url:u, method:'GET'});
              return JSON.stringify((r&&r.bdTicketGuardHeaders)||{});
            }catch(e){return '{}'}})()""" % json.dumps(path + ("?" + query if query else ""))
            r = self._run(self._cmd("Runtime.evaluate",
                                    {"expression": js, "awaitPromise": True,
                                     "returnByValue": True}, self._sid, 60), timeout=90)
        tg = {}
        try:
            tg = json.loads((r.get("result") or {}).get("value") or "{}")
        except Exception:
            tg = {}
        for k, v in (tg or {}).items():
            hdrs[str(k)] = str(v)
        return self.get(path, query, hdrs)

    def probe_identity_token(self, url: str = "https://www.douyin.com/messages",
                             wait: float = 25.0) -> str:
        """打开网页版私信，截获页面自己请求的 identity_security_token。"""
        async def run() -> str:
            try:
                await self._cmd("Network.enable", {}, self._sid, 30)
            except Exception:
                pass
            try:
                await self._cmd("Page.navigate", {"url": url}, self._sid, 60)
            except Exception:
                pass
            end = time.time() + wait
            while time.time() < end:
                try:
                    m = json.loads(await asyncio.wait_for(self._ws.recv(), 3))
                except asyncio.TimeoutError:
                    continue
                except Exception:
                    return ""
                if m.get("method") == "Network.responseReceived":
                    resp = (m.get("params") or {}).get("response") or {}
                    u = str(resp.get("url") or "")
                    if "identity_security" in u:
                        try:
                            b = await self._cmd("Network.getResponseBody",
                                                {"requestId": m["params"]["requestId"]},
                                                self._sid, 20)
                            return str(b.get("body") or "")
                        except Exception:
                            return ""
            return ""

        with self._lock:
            if not self._ready or self._ws is None:
                self._reset()
                self._run(self._start_async(), timeout=120)
            return self._run(run(), timeout=180)

    def goto(self, url: str, wait: float = 5.0) -> None:
        """在页面里跳转并等待，用于登录后落地（触发 registerWebId 等）。"""
        with self._lock:
            if not self._ready or self._ws is None:
                self._reset()
                self._run(self._start_async(), timeout=120)
            self._run(self._goto_async(url, wait), timeout=120)

    async def _goto_async(self, url: str, wait: float) -> None:
        try:
            await self._cmd("Page.navigate", {"url": url}, self._sid, 60)
        except Exception:
            pass
        await asyncio.sleep(max(1.0, wait))

    def cookies(self) -> Dict[str, str]:
        """导出页面当前 douyin.com 的 cookie（登录成功后用它入库）。"""
        with self._lock:
            if not self._ready:
                self._run(self._start_async(), timeout=90)
            return self._run(self._cookies_async(), timeout=60)

    async def _cookies_async(self) -> Dict[str, str]:
        await self._cmd("Network.enable", {}, self._sid, 20)
        r = await self._cmd("Network.getAllCookies", {}, self._sid, 30)
        out = {}
        for c in r.get("cookies") or []:
            if "douyin" in (c.get("domain") or ""):
                out[c["name"]] = c["value"]
        return out

    def close(self) -> None:
        try:
            if self._ws is not None:
                self._run(self._ws.close(), timeout=10)
        except Exception:
            pass
        self._ws = None
        self._ready = False
        try:
            if self._proc is not None:
                if os.name == "nt":
                    subprocess.run(["taskkill", "/F", "/T", "/PID", str(self._proc.pid)],
                                   capture_output=True, timeout=15)
                else:
                    self._proc.terminate()
                    try:
                        self._proc.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        self._proc.kill()
        except Exception:
            pass
        self._proc = None


def _kill_profile_chrome(profile_dir: Path) -> None:
    """杀掉仍占用同一 profile 的残留 Chrome（只匹配本模块的 user-data-dir）。"""
    import shutil
    try:
        if os.name == "nt" and shutil.which("powershell"):
            subprocess.run(
                ["powershell", "-NoProfile", "-Command",
                 "Get-CimInstance Win32_Process -Filter \"Name='chrome.exe'\" | "
                 "Where-Object { $_.CommandLine -like '*%s*' } | "
                 "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"
                 % str(profile_dir).replace("'", "''")],
                capture_output=True, timeout=20)
        elif os.name != "nt":
            subprocess.run(["pkill", "-f", str(profile_dir)],
                           capture_output=True, timeout=10)
    except Exception:
        pass


def _free_port() -> int:
    import socket
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


_PAGE: Optional[AttestedPage] = None


def get_page() -> AttestedPage:
    global _PAGE
    if _PAGE is None:
        _PAGE = AttestedPage()
    return _PAGE
