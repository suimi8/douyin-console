# -*- coding: utf-8 -*-
"""扫码登录 —— 浏览器辅助模式 (A 通道)。

=============================== 为什么需要它 ===============================

纯后端直连 (见 :mod:`console.passport_qr`) 的 ``get_qrcode`` 能通,
但 ``check_qrconnect`` 会被风控拦成 ``error_code=4031``:

    「您正在尝试访问的网站存在安全风险，为保护您的抖音账号安全与隐私，已阻止此次访问。」

实测 10 组对照 (无签名 / 4 种 sign 算法 / p_no+p_ts / qs / 完整版本参数 / 假 token)
全部 4031 —— 说明是 **IP/环境风控**, 不是缺参数。HAR 里那 4 次能通,
是因为在真实浏览器里发的。

所以本模块的做法是: **让页面自己发请求**。

=============================== 机制 ===============================

起一个临时 Chrome (独立 profile, 不碰日常浏览器), CDP attach 到页面,
然后用 ``Runtime.evaluateAsync`` 在**页面上下文里**跑原生
``fetch()`` —— 于是:

- TLS/JA3 指纹是真实 Chrome 的 (风控第一道就过了)
- 页面里的 jssdk 会自动给请求加 ``a_bogus`` / ``sign`` / ``msToken``
- cookie 由浏览器自动种, 登录完成后用 ``Network.getCookies`` 导出

全程**只读 + 一次授权**: 不碰日常浏览器 profile, 不代替用户点任何按钮。

=========================== 用法 (也可直接跑) ===========================

    python -m console.auth_qr_browser            # 起浏览器 + 轮询, Ctrl-C 退出
    python -m console.auth_qr_browser --headless  # 无头模式
    python -m console.auth_qr_browser --json      # 结果以 JSON 打到 stdout
"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parents[1]

CHROME_CANDIDATES = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
]

LOGIN_PAGE = "https://www.douyin.com/user/self?from_tab_name=main"

# ⚠ profile 目录必须**按实例唯一**。
#   原来这里是固定的 ``dy-qr-login/profile``, 而 :meth:`BrowserQRLogin._launch`
#   每次启动都 ``shutil.rmtree(PROFILE_DIR)`` —— 同时开两个 GUI(用户真实踩到:
#   PID 18524 + 1752 两个 ``console.desktop``)时, A 会删掉 B 正在用的 profile,
#   B 的 Chrome 直接起不来, 表现是「生成二维码」按钮一直转圈/变灰。
#   再叠加后端子进程假死(端口 LISTEN 但 /api/health 超时), 整个 UI 卡在「加载中…」。
_PROFILE_ROOT = Path(tempfile.gettempdir()) / "dy-qr-login"


def profile_dir(port: int) -> Path:
    """按实例给出唯一 profile 目录。

    P3-17 (2026-11-06 审计): 原实现是 tempdir 下按端口可预测的固定名，
    现改为 ``mkdtemp`` —— 目录名不可预测且天然唯一（端口仅用作前缀
    标识，不再参与唯一性），「按实例唯一、互不删除」的语义保持不变
    （见上方历史注释）。
    """
    _PROFILE_ROOT.mkdir(parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(prefix="profile-%d-" % int(port),
                                 dir=str(_PROFILE_ROOT)))


# 保留旧名, 兼容既有引用 (默认给一个基于端口的占位)
PROFILE_DIR = _PROFILE_ROOT / "profile-default"

# 页面里执行的取码脚本。返回 JSON 字符串。
_JS_FETCH_QR = r"""
(async () => {
  const q = new URLSearchParams(%(Q)s);
  const r = await fetch('/passport/web/get_qrcode/?' + q.toString(), {
    method: 'GET',
    credentials: 'include',
    headers: {'Accept': 'application/json, text/plain, */*'},
  });
  const t = await r.text();
  return JSON.stringify({ok: r.ok, status: r.status, body: t});
})()
"""

# 页面里执行的轮询脚本。
_JS_CHECK = r"""
(async () => {
  const q = new URLSearchParams(%(Q)s);
  const f = %(FORM)s;
  const r = await fetch('/passport/web/check_qrconnect/?' + q.toString(), {
    method: 'POST',
    credentials: 'include',
    headers: {
      'Accept': 'application/json, text/plain, */*',
      'Content-Type': 'application/x-www-form-urlencoded',
    },
    body: new URLSearchParams(f).toString(),
  });
  const t = await r.text();
  return JSON.stringify({ok: r.ok, status: r.status, body: t});
})()
"""


# 通用 POST (页面内执行)。用于短信登录/验证码这类不在上面两个模板里的端点。
# %(URL)s 会被替换成相对路径, 保持在同源, 避免 CORS。
_JS_POST = r"""
(async () => {
  const q = new URLSearchParams(%(Q)s);
  const f = %(FORM)s;
  const r = await fetch(%(URL)s + (q.toString() ? '?' + q.toString() : ''), {
    method: 'POST',
    credentials: 'include',
    headers: {
      'Accept': 'application/json, text/plain, */*',
      'Content-Type': 'application/x-www-form-urlencoded',
    },
    body: new URLSearchParams(f).toString(),
  });
  const t = await r.text();
  return JSON.stringify({ok: r.ok, status: r.status, body: t});
})()
"""


def find_chrome() -> Optional[str]:
    for p in CHROME_CANDIDATES:
        if Path(p).is_file():
            return p
    for name in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "chrome", "msedge"):
        found = shutil.which(name)
        if found:
            return found
    for p in ("/usr/bin/google-chrome", "/usr/bin/google-chrome-stable",
              "/usr/bin/chromium", "/usr/bin/chromium-browser",
              "/opt/google/chrome/chrome", "/snap/bin/chromium"):
        if Path(p).is_file():
            return p
    return None


# --------------------------------------------------------------------------
# 最小 CDP 客户端 (不依赖 capture_cli, 免得互相牵连)
# --------------------------------------------------------------------------
class _CDP:
    def __init__(self, ws):
        self.ws = ws
        self._mid = 0
        self._pending: Dict[int, asyncio.Future] = {}
        self.last_dtrait: str = ""

    async def recv_loop(self) -> None:
        try:
            async for raw in self.ws:
                msg = json.loads(raw)
                mid = msg.get("id")
                if mid is not None:
                    fut = self._pending.pop(mid, None)
                    if fut is not None and not fut.done():
                        fut.set_result(msg)
                elif msg.get("method") == "Network.requestWillBeSent":
                    try:
                        hdrs = ((msg.get("params") or {}).get("request") or {}).get("headers") or {}
                        for hk, hv in hdrs.items():
                            if str(hk).lower() == "x-tt-session-dtrait" and hv:
                                self.last_dtrait = str(hv).strip()
                                break
                    except Exception:
                        pass
        except Exception:
            pass

    async def cmd(self, method: str, params: Optional[dict] = None,
                  sid: Optional[str] = None, timeout: float = 40.0) -> dict:
        self._mid += 1
        mid = self._mid
        body: Dict[str, Any] = {"id": mid, "method": method,
                                 "params": params or {}}
        if sid:
            body["sessionId"] = sid
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        self._pending[mid] = fut
        await self.ws.send(json.dumps(body))
        try:
            res = await asyncio.wait_for(fut, timeout)
        finally:
            self._pending.pop(mid, None)
        if res.get("error"):
            raise RuntimeError("%s: %s" % (method, res["error"]))
        return res.get("result") or {}

    async def evaluate(self, expr: str, sid: str,
                       timeout: float = 40.0) -> Any:
        """在页面上下文里 await 一个表达式, 返回其值 (JSON 解码后)。"""
        res = await self.cmd(
            "Runtime.evaluate",
            {"expression": expr, "awaitPromise": True,
             "returnByValue": True, "timeout": int(timeout * 1000)},
            sid=sid, timeout=timeout + 5)
        if res.get("exceptionDetails"):
            d = res["exceptionDetails"]
            txt = (d.get("exception") or {}).get("description") or d.get("text")
            raise RuntimeError("页面执行异常: %s" % txt)
        return (res.get("result") or {}).get("value")


async def _wait_cdp(port: int, timeout: float = 25.0) -> Optional[dict]:
    """轮询 /json/version 拿 webSocketDebuggerUrl。**必须绕过系统代理** —— 本机
    常开着 Clash (http_proxy=127.0.0.1:port), 默认会被代理接管而拿到 502。"""
    import urllib.request
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    url = f"http://127.0.0.1:{port}/json/version"
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with opener.open(url, timeout=2) as r:
                return json.loads(r.read().decode("utf-8"))
        except Exception:
            await asyncio.sleep(0.4)
    return None


# --------------------------------------------------------------------------
# 主流程
# --------------------------------------------------------------------------
class BrowserQRLogin:
    """浏览器辅助扫码登录。一个实例 = 一次会话。"""

    def __init__(self, port: int = 9333, headless: bool = False,
                 poll_interval: float = 5.0,
                 qr_timeout: float = 240.0,
                 keep_open: bool = False):
        self.port = port
        self.headless = headless
        self.poll_interval = poll_interval
        self.qr_timeout = qr_timeout
        self.keep_open = keep_open
        self.chrome: Optional[subprocess.Popen] = None
        self._cdp: Optional[_CDP] = None
        self._ws = None
        self._task = None
        self._sid: Optional[str] = None

    # -------------------------------------------------------- Chrome 生命周期
    def _launch(self) -> str:
        exe = find_chrome()
        if not exe:
            raise RuntimeError("找不到 Chrome/Edge 可执行文件")
        # ⚠ 用本实例的目录, 不要动别人的 (见 PROFILE_DIR 处的注释)
        self.profile_dir = profile_dir(self.port)
        shutil.rmtree(self.profile_dir, ignore_errors=True)
        self.profile_dir.mkdir(parents=True, exist_ok=True)
        args = [
            exe,
            "--remote-debugging-port=%d" % self.port,
            "--remote-allow-origins=http://localhost,http://127.0.0.1",
            "--user-data-dir=%s" % self.profile_dir,
            "--no-first-run", "--no-default-browser-check",
            "--disable-features=Translate,OptimizationGuideModelDownloading",
            "--window-size=1280,860",
        ]
        if self.headless:
            args.append("--headless=new")
        env = dict(os.environ)
        # 子进程别被系统代理带偏
        for k in ("http_proxy", "HTTP_PROXY", "all_proxy", "ALL_PROXY"):
            env.pop(k, None)
        self.chrome = subprocess.Popen(args, env=env,
                                       stdout=subprocess.DEVNULL,
                                       stderr=subprocess.DEVNULL)
        return exe

    def _kill(self) -> None:
        if self.chrome is not None and self.chrome.poll() is None:
            if os.name == "nt":
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(self.chrome.pid)],
                               capture_output=True)
            else:
                self.chrome.terminate()
                try:
                    self.chrome.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    self.chrome.kill()
        self.chrome = None
        # ⚠ 只清自己那份 (二维码通道是一次性会话, profile 可以删;
        #   持久 profile 是 auth_live 的事, 那里不能删)
        shutil.rmtree(getattr(self, "profile_dir", PROFILE_DIR),
                      ignore_errors=True)

    async def _attach(self) -> None:
        import websockets
        ver = await _wait_cdp(self.port)
        if not ver:
            raise RuntimeError("CDP 不可达 (端口 %d)" % self.port)
        self._ws = await websockets.connect(ver["webSocketDebuggerUrl"],
                                            max_size=None)
        self._cdp = _CDP(self._ws)
        self._task = asyncio.create_task(self._cdp.recv_loop())
        cdp = self._cdp
        ta = await cdp.cmd("Target.createTarget",
                           {"url": "about:blank", "newWindow": True})
        tid = ta["targetId"]
        at = await cdp.cmd("Target.attachToTarget",
                           {"targetId": tid, "flatten": True})
        self._sid = at["sessionId"]
        await cdp.cmd("Network.enable", {"maxPostDataSize": 4000000}, self._sid)
        await cdp.cmd("Page.enable", {}, self._sid)
        await cdp.cmd("Runtime.enable", {}, self._sid)
        await cdp.cmd("Page.navigate", {"url": LOGIN_PAGE}, self._sid)
        # 等主文档就绪 (别在半加载的页面里 fetch)
        await asyncio.sleep(3.0)

    async def close(self) -> None:
        if self._task is not None:
            self._task.cancel()
            # cancel 后 recv_loop 会抛 CancelledError / 连接异常, 一律吞掉
            try:
                await self._task
            except BaseException:
                pass
            self._task = None
        if self._ws is not None:
            try:
                await self._ws.close()
            except BaseException:
                pass
            self._ws = None
        self._cdp = None
        if not self.keep_open:
            self._kill()

    # -------------------------------------------------------- 页面内请求
    async def _js(self, template: str, q: Dict[str, str],
                  form: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
        assert self._cdp is not None and self._sid is not None
        expr = (template
                .replace("%(Q)s", json.dumps(q, ensure_ascii=False))
                .replace("%(FORM)s", json.dumps(form or {}, ensure_ascii=False)))
        raw = await self._cdp.evaluate(expr, self._sid)
        if isinstance(raw, str):
            return json.loads(raw)
        return raw or {}

    # -------------------------------------------------------- 对外动作
    async def inject_cookies(self, cookies: Dict[str, str]) -> int:
        """往浏览器里种 cookie (让页面 fetch 带上登录态)。

        必须在 ``_attach`` 之后、页面导航到 douyin 域之后调用 ——
        cookie 的 domain/path 要跟站点一致。
        """
        if self._cdp is None or self._sid is None or not cookies:
            return 0
        items = []
        for k, v in cookies.items():
            items.append({
                "name": str(k), "value": str(v),
                "domain": ".douyin.com", "path": "/",
                "secure": True, "httpOnly": False,
            })
        res = await self._cdp.cmd("Network.setCookies", {"cookies": items},
                                  self._sid)
        return len(items)

    async def post_json(self, path: str, base_q: Dict[str, str],
                        form: Dict[str, str]) -> Dict[str, Any]:
        """让页面发任意 passport POST, 返回 ``{ok, status, data, message}``。

        页面内 fetch 自带 TLS 指纹 + 页面 jssdk 的自动加签, 这是绕开
        风控 (4031 / 2046) 的唯一可靠方式。
        """
        q = {k: v for k, v in base_q.items() if k not in ("cookies",)}
        expr = (_JS_POST
                .replace("%(URL)s", json.dumps(path))
                .replace("%(Q)s", json.dumps(q, ensure_ascii=False))
                .replace("%(FORM)s", json.dumps(form or {}, ensure_ascii=False)))
        raw = await self._cdp.evaluate(expr, self._sid)   # type: ignore[union-attr]
        if isinstance(raw, str):
            try:
                r = json.loads(raw)
            except Exception:
                return {"ok": False, "status": 0, "raw": raw[:400]}
        else:
            r = raw or {}
        body = r.get("body") or ""
        try:
            j = json.loads(body)
        except Exception:
            return {"ok": False, "status": r.get("status", 0),
                    "raw": str(body)[:400]}
        d = j.get("data") or {}
        return {"ok": bool(j.get("error_code") in (0, None)
                           and str(j.get("message") or "success") == "success"),
                "status": r.get("status", 0),
                "message": j.get("message"), "error_code": d.get("error_code"),
                "description": d.get("description"), "data": d}

    async def fetch_qr(self, base_q: Dict[str, str]) -> Dict[str, Any]:
        """让页面发 get_qrcode, 返回原始响应体。"""
        q = dict(base_q)
        q.update({"need_short_url": "true", "need_logo": "false",
                  "is_new_login": "1", "is_from_iesaccountsaas": "1"})
        r = await self._js(_JS_FETCH_QR, q)
        body = r.get("body") or ""
        try:
            return json.loads(body)
        except Exception:
            raise RuntimeError("页面返回非 JSON (HTTP %s): %s"
                               % (r.get("status"), str(body)[:300]))

    async def check(self, token: str, base_q: Dict[str, str]) -> Dict[str, Any]:
        """让页面发 check_qrconnect, 返回原始响应体。"""
        form = {"need_logo": "false", "is_frontier": "true", "token": token,
                "is_new_login": "1", "next": base_q.get("next", LOGIN_PAGE),
                "need_short_url": "true"}
        q = {k: v for k, v in base_q.items()
             if k not in ("need_short_url", "need_logo")}
        r = await self._js(_JS_CHECK, q, form)
        body = r.get("body") or ""
        try:
            return json.loads(body)
        except Exception:
            raise RuntimeError("页面返回非 JSON (HTTP %s): %s"
                               % (r.get("status"), str(body)[:300]))

    async def export_security_material(self) -> Dict[str, str]:
        """导出登录页 securitySDK (v3.3.38 cryptoSDK.getKeysInfo + localStorage 兜底) 中的签名材料与 dtrait。

        注意：新版 securitySDK 将 EC 私钥与 ticket 迁移至 IndexedDB/OPFS/跨源存储，
        仅读 localStorage 会拿不到私钥；这里优先调用 ``window.securitySDK.cryptoSDK.getKeysInfo``
        与 ``getServerCert``，同时保留 localStorage 回退，并附带捕获到的 ``x-tt-session-dtrait``。
        """
        if self._cdp is None or self._sid is None:
            return {}
        js = r"""(async function(){
          function readLS(k){
            try{
              var v = localStorage.getItem(k);
              if(!v) return '';
              try{ var o = JSON.parse(v); return (o && o.data) ? o.data : v; }catch(_){ return v; }
            }catch(_){ return ''; }
          }
          var out = {};
          // 1. 优先从新版 securitySDK.cryptoSDK 内存/OPFS/IndexedDB 异步读取完整密钥对与票据
          try {
            var c = window.securitySDK && window.securitySDK.cryptoSDK;
            if (c && typeof c.getKeysInfo === 'function') {
              for (var ct of ['cookie', 'header']) {
                try {
                  var ki = await c.getKeysInfo({certType: ct, scene: 'web_protect'});
                  if (ki && ki.crypt && ki.crypt.ec_privateKey && !out.tg_priv_key) {
                    out.tg_priv_key = String(ki.crypt.ec_privateKey);
                  }
                  if (ki && ki.sign) {
                    if (ki.sign.ticket && !out.tg_ticket) out.tg_ticket = String(ki.sign.ticket);
                    if (ki.sign.ts_sign && !out.tg_ts_sign) out.tg_ts_sign = String(ki.sign.ts_sign);
                    if (ki.sign.aes_sign_safari && !out.tg_aes_sign_safari) out.tg_aes_sign_safari = String(ki.sign.aes_sign_safari);
                  }
                } catch(_){}
              }
              if (typeof c.getServerCert === 'function') {
                try {
                  var sc = await c.getServerCert();
                  if (sc && String(sc).indexOf('BEGIN CERTIFICATE') !== -1) {
                    out.tg_server_cert = String(sc);
                  }
                } catch(_){}
              }
            }
          } catch(_){}
          // 2. 兜底读 localStorage（兼容旧版 securitySDK）
          try {
            var signRaw = readLS('security-sdk/s_sdk_sign_data_key/web_protect');
            if (signRaw) {
              var s = JSON.parse(signRaw);
              if (s && s.ticket && !out.tg_ticket) out.tg_ticket = String(s.ticket);
              if (s && s.ts_sign && !out.tg_ts_sign) out.tg_ts_sign = String(s.ts_sign);
              if (s && s.aes_sign_safari && !out.tg_aes_sign_safari) out.tg_aes_sign_safari = String(s.aes_sign_safari);
            }
          } catch(_){}
          try {
            var cryptRaw = readLS('security-sdk/s_sdk_crypt_sdk');
            if (cryptRaw) {
              var cr = JSON.parse(cryptRaw);
              if (cr && cr.ec_privateKey && !out.tg_priv_key) out.tg_priv_key = String(cr.ec_privateKey);
            }
          } catch(_){}
          if (!out.tg_server_cert) {
            try {
              for (var k of ['security-sdk/s_sdk_server_cert_key', 'dtrait-sdk/s_sdk_server_cert_key']) {
                var cv = localStorage.getItem(k);
                if (!cv) continue;
                try {
                  var co = JSON.parse(cv);
                  if (co && co.cert) { out.tg_server_cert = String(co.cert); break; }
                } catch(_){}
                if (cv.indexOf('BEGIN CERTIFICATE') !== -1) { out.tg_server_cert = String(cv); break; }
              }
            } catch(_){}
          }
          return JSON.stringify(out);
        })()"""
        try:
            raw = await self._cdp.evaluate(js, self._sid, timeout=18.0)
            data = json.loads(raw) if isinstance(raw, str) and raw else {}
            out = {str(k): str(v) for k, v in (data or {}).items() if v}
            if getattr(self._cdp, "last_dtrait", ""):
                out["dtrait"] = str(self._cdp.last_dtrait)
            return out
        except Exception:
            if getattr(self._cdp, "last_dtrait", ""):
                return {"dtrait": str(self._cdp.last_dtrait)}
            return {}

    async def export_cookies(self) -> Dict[str, str]:
        """从浏览器导出 douyin 域下的全部 cookie。"""
        assert self._cdp is not None and self._sid is not None
        res = await self._cdp.cmd("Network.getCookies",
                                  {"urls": ["https://www.douyin.com/"]},
                                  sid=self._sid)
        out: Dict[str, str] = {}
        for ck in res.get("cookies") or ():
            dom = str(ck.get("domain") or "")
            if "douyin.com" in dom and ck.get("name"):
                out[ck["name"]] = str(ck.get("value") or "")
        return out

    async def warmup(self) -> Dict[str, Any]:
        """登录后预热：让页面自身请求触发 ``Set-Cookie: UIFID=...``。

        扫码确认后立刻导出 cookie 时，很多账号只有 ``UIFID_TEMP``，没有
        正式的 ``UIFID``；而 ``UIFID`` 是 x-secsdk-web-signature 的输入。
        这里导航到个人页并触发一次同源受保护请求，等 secsdk 把 UIFID 种下，
        再导出 cookie。
        """
        if self._cdp is None or self._sid is None:
            return {"ok": False, "error": "not attached"}
        out: Dict[str, Any] = {"ok": False}
        try:
            await self._cdp.cmd("Page.navigate",
                                {"url": "https://www.douyin.com/user/self"},
                                self._sid)
        except Exception as exc:                           # noqa: BLE001
            out["navigate_error"] = "%s: %s" % (type(exc).__name__, exc)
        await asyncio.sleep(4.0)
        try:
            raw = await self._cdp.evaluate(
                "(async()=>{try{"
                "const r=await fetch('/aweme/v1/web/user/profile/self/"
                "?device_platform=webapp&aid=6383',{credentials:'include'});"
                "const t=await r.text();return {status:r.status,len:t.length};"
                "}catch(e){return {error:String(e)}}})()",
                self._sid, timeout=20)
            if isinstance(raw, dict):
                out.update(raw)
            out["ok"] = True
        except Exception as exc:                           # noqa: BLE001
            out["fetch_error"] = "%s: %s" % (type(exc).__name__, exc)
        # 若尚未在 Network 事件中观察到 x-tt-session-dtrait，触发一次只读心跳请求让 SDK 自动补齐
        if not getattr(self._cdp, "last_dtrait", ""):
            try:
                await self._cdp.evaluate(
                    "(async()=>{try{"
                    "await fetch('/passport/token/beat/web',{"
                    "method:'POST',credentials:'include',"
                    "headers:{'content-type':'application/x-www-form-urlencoded'},"
                    "body:'aid=6383'});}catch(_){}return true;})()",
                    self._sid, timeout=12)
            except Exception:
                pass
        await asyncio.sleep(1.5)
        return out


async def run_browser_login(fp: str = "", verify_fp: str = "",
                            interval: float = 5.0,
                            timeout: float = 240.0,
                            headless: bool = False,
                            port: int = 9333,
                            source: str = "web",
                            on_update=None) -> Dict[str, Any]:
    """完整跑一次浏览器辅助扫码登录。

    :param on_update: 每步回调 ``(snapshot: dict) -> None``, 用于把状态推给前端。
    :returns: ``{"ok":bool,"status":str,...,"cookies":{...}}``; 失败时 ok=False。
    """
    from .passport_qr import (APP_ID, NEXT_URL, RISK_BLOCKED, SDK_VER, QRSession,
                         parse_qr_png)
    base_q = dict(SDK_VER)
    base_q.update({"is_from_ttaccountsdk": "1", "aid": APP_ID,
                   "language": "zh", "account_app_language": "zh-CN",
                   "next": NEXT_URL, "device_platform": "web_app"})
    if (source or "web").lower() == "pc":
        base_q["account_sdk_source"] = "pc"
        base_q["device_platform"] = "pc"
        base_q.pop("account_sdk_source_info", None)
    if fp:
        base_q["fp"] = fp
        base_q["verifyFp"] = verify_fp or fp

    sess = QRSession()
    browser = BrowserQRLogin(port=port, headless=headless,
                             poll_interval=interval, qr_timeout=timeout)

    def emit() -> None:
        if on_update is not None:
            try:
                on_update(sess.public())
            except Exception:
                pass

    try:
        exe = browser._launch()
        await browser._attach()
        sess.message = "浏览器已启动, 正在取二维码"
        emit()

        j = await browser.fetch_qr(base_q)
        d = j.get("data") or {}
        if j.get("message") != "success" or d.get("error_code") not in (0, None):
            sess.status = "error"
            sess.error_code = int(d.get("error_code") or 0)
            sess.description = str(d.get("description") or "")
            sess.message = "取码失败"
            emit()
            return {"ok": False, **sess.public()}

        sess.token = str(d.get("token") or "")
        png = str(d.get("qrcode") or "")
        if png and not png.startswith("data:"):
            png = "data:image/png;base64," + png
        sess.qr_png_b64 = png
        sess.qr_index_url = str(d.get("qrindex_url") or d.get("qrcode_index_url") or "")
        sess.expire_at = int(d.get("expire_time") or 0)
        sess.status = "new"
        sess.message = "等待扫码"
        emit()

        # ---- 轮询 ----
        #
        # ⚠ 4031 (风控) 是**间歇性**的: 实测同一 token 连续 6 次 check 会出现
        #   success,success,success,4031,4031,success —— 所以不能一次失败就退出,
        #   必须容忍并重试。只有连续 RISK_STREAK 次全被拦才判定失败。
        deadline = time.time() + timeout
        risk_streak = 0
        RISK_STREAK = 8
        while time.time() < deadline:
            if sess.is_expired():
                sess.status = "expired"
                sess.message = "二维码已过期"
                emit()
                return {"ok": False, **sess.public()}
            try:
                j = await browser.check(sess.token, base_q)
            except Exception as e:
                risk_streak += 1
                sess.risk_hits += 1
                sess.status = "new"          # 保持展示二维码, 不切错误态
                sess.message = "网络波动, 重试中 (%d/%d)" % (risk_streak, RISK_STREAK)
                emit()
                await asyncio.sleep(interval)
                continue
            dd = j.get("data") or {}
            ec = int(dd.get("error_code") or 0)
            if ec == RISK_BLOCKED:
                risk_streak += 1
                sess.risk_hits += 1
                if risk_streak >= RISK_STREAK:
                    sess.status = "error"
                    sess.error_code = ec
                    sess.description = str(dd.get("description") or "")
                    sess.message = "连续 %d 次被风控拦截" % risk_streak
                    emit()
                    return {"ok": False, **sess.public()}
                sess.status = "new"
                sess.message = "被风控拦截, 重试中 (%d/%d)" % (
                    risk_streak, RISK_STREAK)
                emit()
                await asyncio.sleep(interval)
                continue
            if ec != 0:
                sess.status = "error"
                sess.error_code = ec
                sess.description = str(dd.get("description") or "")
                sess.message = str(j.get("message") or "error")
                emit()
                return {"ok": False, **sess.public()}
            risk_streak = 0                       # 成功一次就清零
            st = str(dd.get("status") or "")
            sess.status = st
            dev = dd.get("scan_device_info") or {}
            su = dd.get("scan_user_info") or {}
            if dev.get("scan_device_display_name"):
                sess.scan_device = str(dev["scan_device_display_name"])
            if su.get("avatar_url"):
                sess.scan_avatar = str(su["avatar_url"])
            if st == "confirmed":
                sess.user = dict(dd.get("user_data") or {})
                sess.message = "登录成功, 正在预热登录态"
                emit()
                try:
                    await browser.warmup()
                except Exception:
                    pass
                sess.message = "登录成功, 正在导出 cookie"
                emit()
                sess.cookies = await browser.export_cookies()
                sec_mat = await browser.export_security_material()
                sess.message = "登录成功"
                emit()
                return {"ok": True, "chrome": exe, **sess.public(),
                        "cookies": sess.cookies,
                        "security_material": sec_mat}
            sess.message = {"new": "等待扫码",
                            "scanned": "已扫码, 请在手机上确认"}.get(st, st)
            emit()
            await asyncio.sleep(interval)

        sess.status = "expired"
        sess.message = "超时未扫码"
        emit()
        return {"ok": False, **sess.public()}
    except Exception as e:
        sess.status = "error"
        sess.message = "异常: %s" % e
        emit()
        return {"ok": False, **sess.public(), "error": str(e)}
    finally:
        await browser.close()


# --------------------------------------------------------------------------
# CLI (手工调试用)
# --------------------------------------------------------------------------
async def _cli() -> int:
    import argparse
    ap = argparse.ArgumentParser(
        prog="python -m console.auth_qr_browser",
        description="浏览器辅助扫码登录 (借真实浏览器过风控)")
    ap.add_argument("--headless", action="store_true")
    ap.add_argument("--port", type=int, default=9333)
    ap.add_argument("--interval", type=float, default=5.0)
    ap.add_argument("--timeout", type=float, default=240.0)
    ap.add_argument("--json", action="store_true", help="只打结果 JSON")
    args = ap.parse_args()

    fp = verify_fp = ""
    try:
        from .accounts import store as _store
        a = _store().default()
        if a is not None:
            # F1: CLI 明确操作的是"默认账号自己", 所以只取**该账号**的指纹
            # 绑定; 未绑定时回退到该账号自己的 sign_material (其中已由
            # _derive_sign_material 应用绑定 override)。不与其它账号共享。
            f = getattr(a, "fingerprint", None) or {}
            fp = str(f.get("fp") or a.sign_material.get("fp") or "")
            verify_fp = str(f.get("verify_fp")
                            or a.sign_material.get("verifyFp") or "")
    except Exception:
        pass

    last = {"msg": ""}

    def show(s: Dict[str, Any]) -> None:
        if args.json:
            return
        line = "[%s] %s" % (s.get("status"), s.get("message"))
        if line != last["msg"]:
            print(line, flush=True)
            last["msg"] = line

    res = await run_browser_login(fp=fp, verify_fp=verify_fp,
                                  interval=args.interval,
                                  timeout=args.timeout,
                                  headless=args.headless,
                                  port=args.port, on_update=show)
    if args.json:
        safe = {k: v for k, v in res.items() if k != "cookies"}
        safe["cookie_keys"] = sorted((res.get("cookies") or {}).keys())
        print(json.dumps(safe, ensure_ascii=False, indent=2))
    else:
        print("")
        print("ok =", res.get("ok"), " status =", res.get("status"))
        if res.get("cookies"):
            print("导出 cookie %d 条: %s"
                  % (len(res["cookies"]), ", ".join(sorted(res["cookies"])[:14])))
        if res.get("qr_png_b64"):
            p = ROOT / "out" / "qr_login.png"
            p.parent.mkdir(parents=True, exist_ok=True)
            try:
                from .passport_qr import parse_qr_png
                p.write_bytes(parse_qr_png(res["qr_png_b64"]))
                print("二维码已存:", p)
            except Exception as e:
                print("二维码落盘失败:", e)
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(_cli()))