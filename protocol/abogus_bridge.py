# -*- coding: utf-8 -*-
"""a_bogus 签名桥 —— 常驻 Node 进程运行真实 bdms 1.0.1.19 SDK。

用法::

    from abogus_bridge import ABogusSigner
    sg = ABogusSigner()
    r = sg.sign("https://www.douyin.com/aweme/v1/web/aweme/detail/?...")
    r["a_bogus"]      # 188/192 字符
    r["signedUrl"]    # 已追加 a_bogus 的完整 URL

设计:
- Node 侧 ``protocol/abogus_bdms.js --serve`` 读 stdin 的 JSON 行。
- 本模块用独立读线程 + queue 做 id 配对，``sign()`` 带真实超时；
  stderr 也被持续排空，避免管道写满导致子进程阻塞。
- 初始化约 0.3 s，单次签名 ~2 ms。
"""
import json
import os
import queue
import subprocess
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
NODE = os.environ.get("NODE_EXE", "node")
SCRIPT = os.path.join(HERE, "abogus_bdms.js")

# Windows 下必须隐藏控制台：常驻桥会随任务反复拉起，不隐藏会满屏黑窗口。
# 实测 CREATE_NO_WINDOW 仍会拉起 conhost.exe，DETACHED_PROCESS 才完全无窗口。
_NO_WINDOW = int(getattr(subprocess, "DETACHED_PROCESS", 0)) if os.name == "nt" else 0


class ABogusError(RuntimeError):
    pass


class ABogusSigner:
    def __init__(self, node=None, sdk_file=None, cookie=None, timeout=30.0):
        self._lock = threading.Lock()
        self._seq = 0
        self._timeout = float(timeout)
        self._q = queue.Queue()
        self._err_lines = []
        cmd = [node or NODE, SCRIPT, "--serve"]
        env = dict(os.environ)
        if sdk_file:
            env["ABOGUS_SDK"] = os.path.abspath(sdk_file)
        if cookie:
            env["DY_COOKIE"] = cookie
        self._proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            env=env,
            cwd=HERE,
            creationflags=_NO_WINDOW,
        )
        self._closed = False
        self._reader = threading.Thread(target=self._read_stdout, name="abogus-stdout", daemon=True)
        self._reader.start()
        self._drain = threading.Thread(target=self._drain_stderr, name="abogus-stderr", daemon=True)
        self._drain.start()

    # ---------------------------------------------------------------- threads
    def _read_stdout(self):
        try:
            for line in self._proc.stdout:
                line = line.strip()
                if not line:
                    continue
                try:
                    self._q.put(json.loads(line))
                except Exception:
                    self._err_lines.append("non-json stdout: " + line[:300])
        finally:
            self._q.put(None)  # sentinel: process closed

    def _drain_stderr(self):
        try:
            for line in self._proc.stderr:
                self._err_lines.append(line.rstrip("\r\n")[:500])
                if len(self._err_lines) > 40:
                    del self._err_lines[:20]
        except Exception:
            pass

    def _tail_stderr(self):
        return " | ".join(self._err_lines[-8:])[-1200:]

    # ---------------------------------------------------------------- public
    def sign(self, url, method="GET", body=None):
        """body: bytes/str/None。返回 {a_bogus, signedUrl, msToken, len}。"""
        if self._closed:
            raise ABogusError("signer already closed")
        if self._proc.poll() is not None:
            raise ABogusError("signer exited (code=%s): %s" % (self._proc.returncode, self._tail_stderr()))
        req = {"url": url, "method": method}
        if body is not None:
            if isinstance(body, str):
                # 文本/表单 POST body 直接传 UTF-8 字符串，确保 bdms VM 完整把 body 编入 a_bogus
                req["body"] = body
            else:
                import base64
                raw_b = bytes(body)
                req["body_b64"] = base64.b64encode(raw_b).decode("ascii")
                req["body_type"] = "binary"

        with self._lock:
            self._seq += 1
            req["id"] = self._seq
            try:
                self._proc.stdin.write(json.dumps(req, ensure_ascii=False) + "\n")
                self._proc.stdin.flush()
            except Exception as e:
                raise ABogusError("write failed: %s (%s)" % (e, self._tail_stderr()))

            deadline = time.time() + self._timeout
            while True:
                remain = deadline - time.time()
                if remain <= 0:
                    raise ABogusError("sign timeout after %.1fs (%s)" % (self._timeout, self._tail_stderr()))
                try:
                    resp = self._q.get(timeout=remain)
                except queue.Empty:
                    raise ABogusError("sign timeout after %.1fs (%s)" % (self._timeout, self._tail_stderr()))
                if resp is None:
                    raise ABogusError("signer closed unexpectedly: " + self._tail_stderr())
                if resp.get("id") != req["id"]:
                    # 迟到的响应（例如上一次超时）：丢弃，继续等本次
                    continue
                if not resp.get("ok"):
                    raise ABogusError(resp.get("error") or "sign failed")
                return resp

    def close(self):
        if self._closed:
            return
        self._closed = True
        try:
            if self._proc.poll() is None:
                try:
                    self._proc.stdin.close()
                except Exception:
                    pass
                self._proc.terminate()
                try:
                    self._proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    self._proc.kill()
                    try:
                        self._proc.wait(timeout=2)
                    except Exception:
                        pass
        finally:
            for s in (self._proc.stdout, self._proc.stderr):
                try:
                    if s:
                        s.close()
                except Exception:
                    pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


if __name__ == "__main__":
    sg = ABogusSigner()
    url = sys.argv[1] if len(sys.argv) > 1 else (
        "https://www.douyin.com/aweme/v1/web/aweme/detail/?"
        "device_platform=webapp&aid=6383&channel=channel_pc_web&aweme_id=7466446546190276900"
    )
    t0 = time.time()
    first = sg.sign(url)
    init_ms = (time.time() - t0) * 1000
    times = []
    lens = set()
    for _ in range(20):
        t = time.time()
        r = sg.sign(url)
        times.append((time.time() - t) * 1000)
        lens.add(r["len"])
    times.sort()
    print(json.dumps({
        "init_and_first_ms": round(init_ms, 1),
        "min_ms": round(times[0], 2),
        "p50_ms": round(times[len(times) // 2], 2),
        "p95_ms": round(times[int(len(times) * 0.95)], 2),
        "max_ms": round(times[-1], 2),
        "lengths": sorted(lens),
        "sample": first["a_bogus"][:32],
        "signed_has_ab": "a_bogus=" in first["signedUrl"],
    }, ensure_ascii=False))
    sg.close()
