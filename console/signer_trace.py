# -*- coding: utf-8 -*-
"""定位 imapi 域 a_bogus 签名器脚本（现场抓栈法）。

为什么需要它
------------
已定性：`webmssdk`(c-webmssdk) 只有 `_0x2356e9` / `_0xbdb873` 两个包装器，
且参数名都硬编码写死成 ``X-Bogus``，该 SDK 产不出 ``a_bogus``。
imapi 域的签名器是运行时动态加载的 chunk，静态抓包集合里没有。

所以不去猜代码，而是让活页面招供：
在**任何页面脚本之前**注入探针，一旦有代码把 ``a_bogus=`` 拼进 URL，
立刻记录调用栈。栈顶所在的脚本就是签名器，随后用
``Debugger.getScriptSource`` 把该脚本源码落盘。

用法
----
    python -m console.signer_trace --cookies <账号key> --duration 900

人工步骤只有一个：在打开的窗口里给自己发一条私信。
探针只观察，不发送任何东西。
"""
from __future__ import annotations

import argparse
import asyncio
import json
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

if __package__ in (None, ""):  # 允许直接执行
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from console.capture_cli import (CHROME, CDP, IM_URL, JW, PROFILE, ROOT,
                                     kill_chrome, load_cookies, wait_cdp)
else:
    from .capture_cli import (CHROME, CDP, IM_URL, JW, PROFILE, ROOT,
                              kill_chrome, load_cookies, wait_cdp)

# --------------------------------------------------------------------------
# 探针：在页面任何脚本之前运行。必须极简且绝不抛错，任何异常都不能影响页面。
# --------------------------------------------------------------------------
PROBE_JS = r"""
(function () {
  var hits = [];
  window.__signerHits = hits;
  function stack() {
    try { throw new Error('probe'); } catch (e) { return String(e.stack || ''); }
  }
  function note(via, key, val) {
    try {
      var k = String(key == null ? '' : key);
      var v = String(val == null ? '' : val);
      var isAB = (k === 'a_bogus') || (v.indexOf('a_bogus=') >= 0);
      var isSend = (v.indexOf('/v1/message/send') >= 0);
      if (!isAB && !isSend) return;
      hits.push({
        via: via, key: k.slice(0, 60), vlen: v.length,
        ab: isAB, send: isSend,
        head: v.slice(0, 200),
        stack: stack().slice(0, 4000),
        t: Date.now()
      });
    } catch (e) {}
  }

  /* 1) 参数拼装：最常见的加签落点 */
  try {
    ['set', 'append'].forEach(function (m) {
      var orig = URLSearchParams.prototype[m];
      URLSearchParams.prototype[m] = function (k, v) {
        note('usp:' + m, k, v);
        return orig.apply(this, arguments);
      };
    });
  } catch (e) {}

  /* 2) fetch */
  try {
    var of = window.fetch;
    if (of) {
      window.fetch = function (input, init) {
        try {
          var u = (input && typeof input === 'object') ? (input.url || '') : String(input || '');
          note('fetch', 'url', u);
        } catch (e) {}
        return of.apply(this, arguments);
      };
    }
  } catch (e) {}

  /* 3) XHR */
  try {
    var oo = XMLHttpRequest.prototype.open;
    XMLHttpRequest.prototype.open = function (m, u) {
      note('xhr:' + m, 'url', u);
      return oo.apply(this, arguments);
    };
  } catch (e) {}

  /* 4) URL 字符串拼接常见的 replace 注入点（低频，只在命中 send/a_bogus 时记） */
  try {
    var orp = String.prototype.replace;
    String.prototype.replace = function (a, b) {
      try {
        var out = orp.apply(this, arguments);
        if (String(b).indexOf('a_bogus') >= 0) note('str.replace', 'pat', String(b));
        return out;
      } catch (e) { return orp.apply(this, arguments); }
    };
  } catch (e) {}

  /* 5) 标记探针已就绪 */
  try { window.__signerProbeReady = true; } catch (e) {}
})();
"""

STACK_FRAME_RE = re.compile(r"at\s+(?:.*?\s+\()?(\S+?):(\d+):(\d+)\)?$")


def parse_stack_urls(stack: str) -> List[Tuple[str, int]]:
    """从调用栈里抽出 (脚本 URL, 行号)，按出现顺序。"""
    out: List[Tuple[str, int]] = []
    for line in stack.splitlines():
        line = line.strip()
        if not line.startswith("at "):
            continue
        m = re.search(r"((?:https?|file|blob)://\S+|[\w./\\-]+\.js):(\d+):(\d+)", line)
        if m:
            url = m.group(1)
            ln = int(m.group(2))
            if (url, ln) not in out:
                out.append((url, ln))
    return out


class SignerTrace:
    def __init__(self, writer: JW, scripts: Dict[str, str]):
        self.w = writer
        self.scripts = scripts          # scriptId -> url
        self.saved = set()

    # -------------------------------------------------------------- 事件
    def on_event(self, msg: Dict[str, Any]) -> None:
        m = msg.get("method", "")
        p = msg.get("params", {})
        if m == "Debugger.scriptParsed":
            sid = p.get("scriptId")
            url = p.get("url") or ""
            if sid:
                self.scripts[sid] = url
                if url and url not in ("", "about:blank"):
                    self.w.w("script", {"sid": sid, "url": url[:300],
                                        "len": p.get("length") or 0})
        elif m == "Runtime.consoleAPICalled":
            args = p.get("args", [])
            txt = " ".join(str(a.get("value", a.get("description", ""))) for a in args)
            if "SIGNER_HIT" in txt:
                self.w.w("console", {"text": txt[:200]})

    # -------------------------------------------------------------- 取源码
    async def save_sources(self, cdp: CDP, sid: str, url: str) -> Optional[str]:
        if sid in self.saved:
            return None
        self.saved.add(sid)
        try:
            res = await cdp.cmd("Debugger.getScriptSource", {"scriptId": sid})
        except Exception as e:  # noqa: BLE001
            self.w.w("src_err", {"sid": sid, "url": url[:200], "err": str(e)[:160]})
            return None
        src = res.get("result", {}).get("scriptSource", "")
        name = re.sub(r"[^A-Za-z0-9._-]+", "_", url.rsplit("/", 1)[-1] or sid)[:80]
        path = self.w.path.parent / "signer_chunks" / (name or sid)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(src, encoding="utf-8", errors="replace")
        hit_kw = [k for k in ("a_bogus", "msToken", "frontierSign", "byted_acrawler",
                              "_$webrt", "encrypt") if k in src]
        self.w.w("src", {"sid": sid, "url": url[:300], "bytes": len(src),
                         "file": path.name, "keywords": hit_kw})
        return src


async def run(a: argparse.Namespace) -> int:
    out_dir = Path(a.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / "signer_trace.jsonl"
    stop_file = Path(a.stop_file)
    if stop_file.exists():
        stop_file.unlink()

    cookies, secrets = load_cookies(a.cookies) if a.cookies else ([], [])
    print(f"账号 cookie 载入: {len(cookies)} 条 (值不落盘)")

    shutil.rmtree(PROFILE, ignore_errors=True)
    PROFILE.mkdir(parents=True)
    allow_origins = a.allow_origins or "http://localhost,http://127.0.0.1"
    proc = subprocess.Popen([
        CHROME,
        f"--remote-debugging-port={a.port}",
        f"--remote-allow-origins={allow_origins}",
        f"--user-data-dir={PROFILE}",
        "--no-first-run",
        "--no-default-browser-check",
        "--window-size=1280,900",
    ])
    print(f"chrome pid {proc.pid}  cdp :{a.port}")

    writer = None
    cdp = None
    scripts: Dict[str, str] = {}
    reason = "error"
    t0 = time.time()
    hits_seen = 0
    try:
        ver = await wait_cdp(a.port)
        if ver is None:
            raise SystemExit(f"cdp 不可达 :{a.port}")
        import websockets
        async with websockets.connect(ver["webSocketDebuggerUrl"], max_size=None) as bws:
            cdp = CDP(bws)
            cdp.task = asyncio.create_task(cdp.recv_loop())
            ta = await cdp.cmd("Target.createTarget", {"url": "about:blank", "newWindow": True})
            tid = ta["result"]["targetId"]
            at = await cdp.cmd("Target.attachToTarget", {"targetId": tid, "flatten": True})
            sid = at["result"]["sessionId"]

            writer = JW(out_path)
            tr = SignerTrace(writer, scripts)
            cdp.handlers.append(tr.on_event)

            # 顺序很关键: 先开域、再注探针、最后导航
            await cdp.cmd("Page.enable", {}, sid)
            await cdp.cmd("Runtime.enable", {}, sid)
            await cdp.cmd("Debugger.enable", {}, sid)
            await cdp.cmd("Network.enable", {"maxPostDataSize": 2000000}, sid)
            if cookies:
                await cdp.cmd("Network.setCookies", {"cookies": cookies}, sid)
            add = await cdp.cmd("Page.addScriptToEvaluateOnNewDocument",
                                {"source": PROBE_JS}, sid)
            writer.t0 = t0 = time.time()
            writer.w("meta", {"stage": "start", "port": a.port,
                              "cookies": len(cookies),
                              "probe_installed": True,
                              "im_url": IM_URL})
            await cdp.cmd("Page.navigate", {"url": IM_URL}, sid)

            print()
            print("=" * 66)
            print("  请在弹出的 Chrome 窗口里操作：")
            print("    1) 打开 https://www.douyin.com/user/self?from_tab_name=main  (应已自动登录)")
            print("       若跳登录页，手动扫码登录一次即可（临时 profile 会记住）")
            print("    2) **给自己发一条私信**（这一步会触发加签）")
            print("    3) 发完等 5 秒，然后回来告诉我「好了」")
            print("=" * 66)
            print(f"采集窗口 {a.duration}s，或创建停止文件 {stop_file}")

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

                # 轮询探针命中
                try:
                    res = await cdp.cmd("Runtime.evaluate", {
                        "expression": "JSON.stringify(window.__signerHits || [])",
                        "returnByValue": True}, sid)
                    blob = res.get("result", {}).get("result", {}).get("value")
                    hits = json.loads(blob) if blob else []
                except Exception:
                    hits = []

                if len(hits) > hits_seen:
                    for h in hits[hits_seen:]:
                        writer.w("hit", {"via": h.get("via"), "key": h.get("key"),
                                         "vlen": h.get("vlen"), "ab": h.get("ab"),
                                         "send": h.get("send"),
                                         "head": (h.get("head") or "")[:120],
                                         "stack": (h.get("stack") or "")[:4000]})
                        frames = parse_stack_urls(h.get("stack") or "")
                        writer.w("hit_frames", {"frames": [[u, ln] for u, ln in frames[:8]]})
                        print(f"  [命中] via={h.get('via')} key={h.get('key')} "
                              f"vlen={h.get('vlen')} ab={h.get('ab')}")
                        # 栈顶脚本取源码
                        by_url = {}
                        for s_id, s_url in scripts.items():
                            by_url.setdefault(s_url.split("?")[0], s_id)
                        for u, ln in frames[:4]:
                            base = u.split("?")[0]
                            s_id = by_url.get(base) or by_url.get(u)
                            if s_id:
                                src = await tr.save_sources(cdp, s_id, base)
                                if src and any(k in src for k in ("a_bogus", "frontierSign",
                                                                     "byted_acrawler")):
                                    print(f"       -> 已落盘签名器脚本 {base} ({len(src)} B)")
                    hits_seen = len(hits)

                now = time.time()
                if now - last >= 5:
                    el = int(now - t0)
                    print(f"[{el // 60:02d}:{el % 60:02d}] scripts={len(scripts)} "
                          f"hits={hits_seen} chunks={len(tr.saved)}")
                    last = now
                await asyncio.sleep(1.0)

        # 收尾前再抓一次
        reason = reason if reason != "error" else "done"
    except KeyboardInterrupt:
        reason = "interrupt"
    finally:
        if cdp is not None:
            await cdp.close()
        kill_chrome(proc)
        shutil.rmtree(PROFILE, ignore_errors=True)
        if writer is not None:
            writer.w("meta", {"closed": True, "reason": reason,
                              "duration": round(time.time() - t0, 3),
                              "hits": hits_seen,
                              "scripts": len(scripts),
                              "counters": dict(writer.n)})
            writer.f.close()
            print(f"\n采集结束 ({reason}) -> {writer.path}")
            print(f"命中 {hits_seen} 次 / 脚本 {len(scripts)} 个 / 落盘 {len(tr.saved)} 份")
    return 0


def build_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser(
        prog="signer_trace.py",
        description="定位 imapi 域 a_bogus 签名器脚本 (observe-only, 需人工发一条消息)")
    ap.add_argument("--out", default=str(Path.cwd() / "out" / "signer"
                                         / time.strftime("%Y%m%d-%H%M%S")))
    ap.add_argument("--duration", type=int, default=900, help="采集窗口秒数")
    ap.add_argument("--stop-file", default=str(ROOT / "_work" / "signer_stop"))
    ap.add_argument("--cookies", default=None, help="账号 key 或 key@file；省略则无登录态")
    ap.add_argument("--port", type=int, default=9223)
    ap.add_argument("--allow-origins", default=None)
    a = ap.parse_args()
    a.duration = max(60, min(a.duration, 7200))
    return a


def main() -> None:
    a = build_args()
    try:
        raise SystemExit(asyncio.run(run(a)))
    except KeyboardInterrupt:
        print("interrupted")


if __name__ == "__main__":
    main()