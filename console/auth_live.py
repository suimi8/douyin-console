# -*- coding: utf-8 -*-
"""抖音 **交互式登录** —— 驱动真实登录页, 由官方 JS 处理一切风控分支。

=============================== 为什么需要这个模块 ===============================

扫码登录走到最后一步 (手机确认) 时, 服务端可能返回 ``error_code=2046``:

    「为保障你的账号安全，请前往抖音APP完成验证后再进行登录」

这**不是**「必须用 APP」, 而是**风控二次验证的触发码**。官方 SDK 里写得很清楚
(``out/acrawler/f_00631d_raw.js``):

.. code-block:: javascript

    _ = n.sms_code_key;
    y = 2046 === h && _ ? {sms_code_key: _, sms_code_key_not_mix: 1} : void 0;
    // ...
    sliderView.show({verifyData: d}).then(function (r) {
        // 验证通过 -> 把 sms_code_key 拼回**原请求**重发
        return this.request(o(o({}, u), {
            params: o(o({}, u.params), {isResend: true}),   // ★ isResend
            data:   n,
        }));
    });

即 2046 的正确处理是:

1. 响应里带 ``sms_code_key`` (短信凭证) 和/或 ``verify_center_decision_conf``
2. 弹出 ``rc-verifycenter`` 的验证 UI —— 可能是**短信验证码**, 也可能是**滑块**
3. 用户通过后, SDK 把 ``sms_code_key`` + ``sms_code_key_not_mix=1`` +
   ``isResend=true`` 拼回**原请求**重发, 服务端这次放行

=============================== 本模块的取舍 ===============================

逆向 ``rc-verifycenter`` (滑块轨迹加密 + 短信下发协议) 性价比极低, 且每一步
都在对抗真实的风控。**更稳的路是让官方页面自己跑这套逻辑** —— 它本来就实现了。

所以本模块做的事:

- 起一个**带持久 profile** 的可见 Chrome, 打开真实登录页
- 用户用手机扫码、在官方 UI 里过掉任何验证 (短信 / 滑块)
- 后端轮询 cookie, 一旦出现 ``sessionid`` 就算成功, 导出落库

**持久 profile 很关键**: 同一次验证通过后, profile 里的 ttwid / msToken /
``__ac_nonce`` 等都已"被验证过", 后续登录不再触发 2046。

=============================== 与 :mod:`console.auth_qr_browser` 的分工 ===============================

=====================================  ==========================================
通道                                   适用
=====================================  ==========================================
``auth_qr_browser`` (programmatic)     快路径。协议直调, 不弹窗。**大多数时候能过。**
``auth_live`` (本模块)                 兜底。撞 2046 / 4031 / 反复要验证时用。
=====================================  ==========================================
"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from .passport_qr import APP_ID, NEXT_URL, SDK_VER

# 登录页: 用 user/self 而不是根页, 登录成功后会自动跳回, 便于判断"已完成"
LOGIN_PAGE = "https://www.douyin.com/user/self?from_tab_name=main"

CHROME_CANDIDATES = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
]

# profile 放 TEMP 目录 —— **必须持久**, 否则每次都是全新设备指纹,
# 抖音会当成新设备反复要求二次验证。
#
# ⚠ **按 CDP 端口分目录**。用户真实踩到: 同时开两个 GUI 时, 两个实例用同一个
#   profile 目录, A 启动时 ``rmtree`` 把 B 正在用的删了 —— B 的 Chrome 起不来,
#   表现为「生成二维码」一直没反应。分目录后互不干扰。
#
# P3-17 (2026-11-06 审计): 归类为「承载复用状态」—— profile 必须跨启动持久
# （设备指纹/登录态），因此**不能** mkdtemp；同时不该放系统 TEMP（路径可
# 预测、不受 gitignore 保护），迁到 console/data/ 下（整目录已 gitignore）。
_PROFILE_ROOT = Path(__file__).resolve().parent / "data" / "live_login_profiles"


def profile_dir(port: int) -> Path:
    """按 CDP 端口派生唯一 profile 目录。"""
    return _PROFILE_ROOT / ("port-%d" % int(port))


PROFILE_DIR = _PROFILE_ROOT / "default"

# 出现这些 cookie 就算登录成功
SESSION_COOKIES = ("sessionid", "sessionid_ss", "sid_tt")


async def _wait_im_session(cookies: Dict[str, str], uid: str,
                           attempts: int = 4, delay: float = 2.0
                           ) -> tuple[bool, str]:
    """登录后只读校验 IM HTTP 会话，避免把“网页登录成功但 IM 不可用”当成功。"""
    from .im import IMClient
    last = ""
    for _ in range(max(1, attempts)):
        try:
            async with IMClient(cookies, self_uid=uid) as c:
                await c.conversations(limit=1)
            return True, ""
        except Exception as exc:                          # noqa: BLE001
            last = "%s: %s" % (type(exc).__name__, exc)
            await asyncio.sleep(delay)
    return False, last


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
# 最小 CDP 客户端 (与 auth_qr_browser 同款, 不互相 import 以免牵连)
# --------------------------------------------------------------------------
class _CDP:
    def __init__(self, ws):
        self.ws = ws
        self._id = 0
        self._pend: Dict[int, Any] = {}

    async def recv_loop(self) -> None:
        try:
            async for raw in self.ws:
                msg = json.loads(raw)
                mid = msg.get("id")
                if mid is not None:
                    fut = self._pend.pop(mid, None)
                    if fut and not fut.done():
                        fut.set_result(msg)
        except BaseException:
            pass

    async def cmd(self, method: str, params: Optional[Dict[str, Any]] = None,
                  session_id: Optional[str] = None) -> Dict[str, Any]:
        self._id += 1
        mid = self._id
        payload: Dict[str, Any] = {"id": mid, "method": method,
                                   "params": params or {}}
        if session_id:
            payload["sessionId"] = session_id
        fut: asyncio.Future = asyncio.get_event_loop().create_future()
        self._pend[mid] = fut
        await self.ws.send(json.dumps(payload))
        msg = await asyncio.wait_for(fut, timeout=45)
        if "error" in msg:
            raise RuntimeError("%s -> %s" % (method, msg["error"]))
        return msg.get("result", {}) or {}

    async def evaluate(self, expr: str, session_id: Optional[str] = None) -> Any:
        r = await self.cmd("Runtime.evaluate",
                           {"expression": expr, "returnByValue": True,
                            "awaitPromise": True},
                           session_id)
        res = r.get("result") or {}
        if res.get("subtype") == "error":
            raise RuntimeError(str(res.get("description")))
        if "exceptionDetails" in r:
            raise RuntimeError(str(r["exceptionDetails"].get("text"))[:200])
        return res.get("value")


async def _wait_cdp(port: int, timeout: float = 30.0) -> Optional[Dict[str, Any]]:
    """轮询 ``/json/version`` 直到 Chrome 的调试端口就绪。"""
    import urllib.request
    op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with op.open("http://127.0.0.1:%d/json/version" % port,
                         timeout=2) as r:
                return json.loads(r.read())
        except Exception:
            await asyncio.sleep(0.35)
    return None


# --------------------------------------------------------------------------
# 主流程
# --------------------------------------------------------------------------
class LiveLogin:
    """交互式登录会话。

    :param port:     CDP 调试端口
    :param timeout:  最长等待登录成功的秒数
    :param reset_profile:  True = 清空 profile (解决「一直要验证」的僵局);
                            False = 复用已有 profile (最快, 已验证过的设备)
    """

    def __init__(self, port: int = 9444, timeout: float = 300.0,
                 reset_profile: bool = False):
        self.port = port
        self.timeout = timeout
        self.reset_profile = reset_profile
        self.chrome: Optional[subprocess.Popen] = None
        self._ws = None
        self._cdp: Optional[_CDP] = None
        self._task = None
        self._sid: Optional[str] = None

    # ------------------------------------------------------------ 生命周期
    def _launch(self) -> str:
        exe = find_chrome()
        if not exe:
            raise RuntimeError("找不到 Chrome/Edge 可执行文件")
        # ⚠ 按端口分目录, 避免多实例互删 (见 profile_dir 的注释)
        self.profile_dir = profile_dir(self.port)
        if self.reset_profile:
            shutil.rmtree(self.profile_dir, ignore_errors=True)
        self.profile_dir.mkdir(parents=True, exist_ok=True)
        args = [
            exe,
            "--remote-debugging-port=%d" % self.port,
            "--remote-allow-origins=http://localhost,http://127.0.0.1",
            "--user-data-dir=%s" % self.profile_dir,
            "--no-first-run", "--no-default-browser-check",
            "--disable-features=Translate,OptimizationGuideModelDownloading",
            "--window-size=1180,900",
            # 不要 --headless —— 用户要在官方 UI 上过验证
        ]
        env = dict(os.environ)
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
        # ⚠ **不删 PROFILE_DIR** —— 它承载设备指纹与验证态, 删了下次又要重新验证

    async def close(self) -> None:
        if self._task is not None:
            self._task.cancel()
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
        self._kill()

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
        at = await cdp.cmd("Target.attachToTarget",
                           {"targetId": ta["targetId"], "flatten": True})
        self._sid = at["sessionId"]
        await cdp.cmd("Page.enable", {}, self._sid)
        await cdp.cmd("Runtime.enable", {}, self._sid)
        await cdp.cmd("Page.navigate", {"url": LOGIN_PAGE}, self._sid)
        # ⚠ **必须等文档 ready** —— 抖音首屏要拉十几个 chunk, 导航返回时 DOM
        # 还是空的。此时截图 = 全白, 用户看到预览是空白会以为坏了。
        await self._wait_ready()

    async def _wait_ready(self, timeout: float = 30.0) -> bool:
        """轮询到 ``document.readyState`` 至少 ``interactive`` 且 body 有内容。"""
        assert self._cdp is not None and self._sid is not None
        deadline = time.time() + timeout
        expr = ("document.readyState + '|' + "
                "(document.body ? document.body.innerText.length : 0)")
        while time.time() < deadline:
            try:
                v = await self._cdp.evaluate(expr, self._sid)
                if isinstance(v, str) and "|" in v:
                    state, ln = v.split("|", 1)
                    if state in ("interactive", "complete") and int(ln or 0) > 200:
                        return True
            except Exception:
                pass
            await asyncio.sleep(0.8)
        return False

    # ------------------------------------------------------------ 观测
    async def cookies(self) -> Dict[str, str]:
        assert self._cdp is not None and self._sid is not None
        try:
            res = await self._cdp.cmd(
                "Network.getCookies",
                {"urls": ["https://www.douyin.com/"]}, self._sid)
        except Exception:
            return {}
        out: Dict[str, str] = {}
        for c in res.get("cookies") or []:
            out[str(c.get("name"))] = str(c.get("value"))
        return out

    async def storage_webid(self) -> str:
        """读取网页写入 localStorage 的设备 webid；cookie 里通常没有。"""
        assert self._cdp is not None and self._sid is not None
        expr = """(() => {
          try {
            const raw = localStorage.getItem('SysInfo');
            const info = raw ? JSON.parse(raw) : {};
            const v = String(info.webid || localStorage.getItem('webid') || '');
            return /^\\d{10,20}$/.test(v) ? v : '';
          } catch (e) { return ''; }
        })()"""
        try:
            v = await self._cdp.evaluate(expr, self._sid)
            return v if isinstance(v, str) else ""
        except Exception:
            return ""

    async def storage_uid(self) -> str:
        """从已登录主页 HTML 提取当前账号 uid（避开埋点里的游客 user_id）。"""
        assert self._cdp is not None and self._sid is not None
        expr = r"""(() => {
          try {
            const html = document.documentElement
              ? document.documentElement.innerHTML : '';
            const pats = [
              /%22odin%22%3A%7B%22user_id%22%3A%22(\d{5,20})%22/i,
              /%22user_id%22%3A%22(\d{5,20})%22%2C%22user_type%22%3A\d+%2C%22user_is_auth%22%3A1/i,
            ];
            for (const p of pats) {
              const m = html.match(p);
              if (m) return m[1];
            }
            const plain = html.replace(/\\"/g, '"');
            const m2 = plain.match(
              /"user_id"\s*:\s*"(\d{5,20})"\s*,\s*"user_type"\s*:\s*\d+\s*,\s*"user_is_auth"\s*:\s*1/);
            return m2 ? m2[1] : '';
          } catch (e) { return ''; }
        })()"""
        try:
            v = await self._cdp.evaluate(expr, self._sid)
            return v if isinstance(v, str) else ""
        except Exception:
            return ""

    async def screenshot(self) -> str:
        """截当前页面, 返回 base64 JPEG (无 data: 前缀)。给 UI 做实时预览。

        ⚠ 用 ``fromSurface: true`` —— 默认 false 时某些 headless/窗口最小化
        状态会截到全白, 用户看到预览是空白会以为功能坏了。
        """
        assert self._cdp is not None and self._sid is not None
        try:
            r = await self._cdp.cmd("Page.captureScreenshot",
                                    {"format": "jpeg", "quality": 62,
                                     "fromSurface": True,
                                     "captureBeyondViewport": False},
                                    self._sid)
            data = str(r.get("data") or "")
            # 空图保护: 全白 jpeg 约 3 KB, 低于此值视为没渲染好
            return data if len(data) > 4200 else ""
        except Exception:
            return ""

    async def _page_state(self) -> Dict[str, Any]:
        """问页面: 现在在哪个阶段?"""
        assert self._cdp is not None and self._sid is not None
        # ⚠ 判"验证中"必须用**风控验证的专属文案**, 不能只搜「验证码」——
        #   登录弹窗里「验证码登录 / 请输入验证码 / 获取验证码」天天在,
        #   用它判断会把**正常的登录弹窗**误报成"正在做安全验证"。
        #   真风控弹窗的文案是「安全验证 / 拖动滑块 / 请完成以下验证」等。
        expr = """(() => {
          const t = document.body ? document.body.innerText : '';
          const has = (s) => t.includes(s);
          // 登录弹窗是否开着 (有手机号/验证码输入框 或 有扫码区)
          const modal = has('扫码登录') || has('验证码登录') || has('密码登录');
          return JSON.stringify({
            url: location.href.slice(0, 120),
            modal: modal,
            hasQr: modal,
            hasMobileInput: !!document.querySelector(
                'input[type=tel], input[placeholder*=手机]'),
            hasCodeInput: !!document.querySelector(
                'input[placeholder*=验证码]'),
            // 真·风控二次验证
            hasVerify: has('安全验证') || has('拖动滑块') || has('请完成验证')
                        || has('滑块验证') || has('请按顺序点击')
                        || has('短信验证'),
            logged: !modal && (has('我的主页') || has('创作者中心')
                              || has('喜欢')),
            title: (document.title||'').slice(0, 60),
          });
        })()"""
        try:
            v = await self._cdp.evaluate(expr, self._sid)
            return json.loads(v) if isinstance(v, str) else {}
        except Exception:
            return {}

    # ------------------------------------------------------------ 主循环
    async def run(self, on_update: Optional[Callable[[Dict[str, Any]], None]] = None
                  ) -> Dict[str, Any]:
        emit = on_update or (lambda s: None)
        snap: Dict[str, Any] = {"status": "starting",
                                "message": "正在启动浏览器"}
        try:
            exe = self._launch()
            snap["browser"] = Path(exe).name
            emit(dict(snap))
            await self._attach()
            snap.update({"status": "waiting",
                         "message": "请在弹出的浏览器里扫码登录；"
                                    "若弹出安全验证，按官方提示完成（短信/滑块）"})
            emit(dict(snap))

            # ⚠ 基线快照: 记录**本次登录开始前** profile 里已有的会话 cookie。
            #   持久 profile (按端口复用) 中常常留有上一次登录的 sessionid;
            #   不设基线的话, 第二次打开登录页第一秒就能测到"已登录",
            #   旧逻辑直接宣布成功并把**上一个账号**的 cookie 写进账号库
            #   —— 用户以为给新账号开了会话, 实际把旧账号又覆盖了一遍。
            baseline_ck = await self.cookies()

            deadline = time.time() + self.timeout
            last_shot = 0.0
            seen_verify = False
            while time.time() < deadline:
                ck = await self.cookies()
                has_session = any(ck.get(k) for k in SESSION_COOKIES)
                page = await self._page_state()

                if page.get("hasVerify"):
                    seen_verify = True
                    snap.update({"status": "verify",
                                 "message": "检测到风控二次验证 —— 请在浏览器窗口里"
                                            "按官方提示完成（短信验证码 / 拖动滑块）"})
                elif has_session:
                    snap.update({"status": "waiting",
                                 "message": "已拿到登录态，等待 cookie 收齐…"})
                elif page.get("modal"):
                    # 登录弹窗开着 —— 明确告诉用户两个入口都在
                    snap.update({"status": "waiting",
                                 "message": "登录弹窗已打开 —— 左侧可扫码，"
                                            "右侧可填手机号走短信验证码登录"})
                elif page.get("logged"):
                    snap.update({"status": "waiting",
                                 "message": "页面已登录，正在等待 cookie 下发…"})
                else:
                    snap.update({"status": "waiting",
                                 "message": "等待扫码…（若没看到登录框，点右上角「登录」）"})

                # 每 6 秒给 UI 一张截图
                now = time.time()
                if now - last_shot > 6:
                    last_shot = now
                    shot = await self.screenshot()
                    if shot:
                        snap["screenshot_b64"] = shot

                emit(dict(snap))

                if has_session and len(ck) >= 20:
                    # 只有当**所有当前会话 cookie 与开始前完全一致**时才算
                    # "本次登录根本没发生变化" —— 二维码重新登录会让服务端
                    # 轮换出新 sessionid, 数值不同 → 正常放行, 不影响旧用法。
                    cur_ids = {k: ck[k] for k in SESSION_COOKIES if ck.get(k)}
                    stale = bool(cur_ids) and all(
                        baseline_ck.get(k) == v for k, v in cur_ids.items())
                    if not ck.get("webid"):
                        wid = await self.storage_webid()
                        if wid:
                            ck["webid"] = wid
                    uid = await self.storage_uid()
                    if uid:
                        snap["uid"] = uid
                    if stale:
                        snap.update({
                            "status": "error", "ok": False,
                            "stale_session": True,
                            "message": "浏览器 profile 里已存在同一登录态"
                                       "（在本窗口本次登录之前就有），"
                                       "本次没有产生新登录。给**另一个账号**"
                                       "登录请关闭本窗口后重新发起"
                                       "（将自动使用全新的独立 profile）；"
                                       "确实要在同一设备上重置，请打开"
                                       "「重置 profile」后重试。",
                            "uid": uid or ""})
                        snap.pop("screenshot_b64", None)
                        emit(dict(snap))
                        return {"ok": False, **snap}

                    # 官方页面在“登录成功”后还会做一次 bootstrap，可能再
                    # 轮换 sessionid；立刻导出会把半成品会话写进账号库。
                    await asyncio.sleep(3.0)
                    ck2 = await self.cookies()
                    if ck2.get("sessionid") and ck2.get("sessionid") != ck.get(
                            "sessionid"):
                        ck = ck2
                        await asyncio.sleep(2.0)
                        ck2 = await self.cookies()
                        ck = ck2 or ck
                    else:
                        ck = ck2 or ck
                    if not ck.get("webid"):
                        wid = await self.storage_webid()
                        if wid:
                            ck["webid"] = wid
                    uid = await self.storage_uid() or uid
                    if uid:
                        snap["uid"] = uid

                    im_ok, im_err = await _wait_im_session(ck, uid or "")
                    snap.update({
                        "status": "confirmed", "ok": True,
                        "message": ("登录成功，IM 会话已通过校验"
                                    if im_ok else
                                    "登录成功，但 IM 会话未被服务端接受"),
                        "cookies": ck, "saw_verify": seen_verify,
                        "im_ok": bool(im_ok), "im_error": im_err,
                    })
                    snap.pop("screenshot_b64", None)
                    emit(dict(snap))
                    return {"ok": True, **snap}

                await asyncio.sleep(2.5)

            snap.update({"status": "expired", "ok": False,
                         "message": "超时（%d 秒）未完成登录" % int(self.timeout)})
            snap.pop("screenshot_b64", None)
            emit(dict(snap))
            return {"ok": False, **snap}
        except Exception as e:                       # pragma: no cover
            snap.update({"status": "error", "ok": False,
                         "message": "异常: %s" % e, "error": str(e)})
            snap.pop("screenshot_b64", None)
            emit(dict(snap))
            return {"ok": False, **snap}


async def run_live_login(port: int = 9444, timeout: float = 300.0,
                         reset_profile: bool = False,
                         on_update: Optional[Callable[[Dict[str, Any]], None]] = None
                         ) -> Dict[str, Any]:
    """便捷入口: 跑一次交互式登录, 结束后自动关浏览器。"""
    lg = LiveLogin(port=port, timeout=timeout, reset_profile=reset_profile)
    try:
        return await lg.run(on_update)
    finally:
        await lg.close()


# --------------------------------------------------------------------------
# CLI:  python -m console.auth_live
# --------------------------------------------------------------------------
def _main(argv: Optional[List[str]] = None) -> int:                # pragma: no cover
    import argparse
    ap = argparse.ArgumentParser(description="抖音交互式登录 (处理 2046 二次验证)")
    ap.add_argument("--port", type=int, default=9444)
    ap.add_argument("--timeout", type=float, default=300.0)
    ap.add_argument("--reset", action="store_true",
                    help="清空 profile (解决「一直要验证」)")
    a = ap.parse_args(argv)

    # SEC-55: 探测端口占用，禁止在主服务运行中通过 --reset 摧毁其 profile
    import socket
    def _is_port_in_use(port: int) -> bool:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            return s.connect_ex(("127.0.0.1", port)) == 0

    if _is_port_in_use(a.port) and a.reset:
        print("[ERROR] 端口 %d 已被占用，可能有另一个登录会话或主服务在运行，禁止在运行中使用 --reset 清空 profile！" % a.port, file=sys.stderr)
        return 1

    def on(s: Dict[str, Any]) -> None:
        print("[%-9s] %s" % (s.get("status"), s.get("message")), flush=True)

    res = asyncio.run(run_live_login(port=a.port, timeout=a.timeout,
                                     reset_profile=a.reset, on_update=on))
    print("-" * 56)
    ck = res.get("cookies") or {}
    print("ok=%s  cookies=%d  saw_verify=%s"
          % (res.get("ok"), len(ck), res.get("saw_verify")))
    if ck:
        for k in ("sessionid", "uid_tt", "passport_csrf_token"):
            if k in ck:
                print("  %-22s = %s" % (k, ck[k][:36]))
    return 0 if res.get("ok") else 1


if __name__ == "__main__":                                          # pragma: no cover
    raise SystemExit(_main())
