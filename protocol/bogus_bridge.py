"""
a_bogus / X-Bogus 签名桥接（Python -> Node）
=============================================
签名算法由原版 mssdk SDK 字节码在 Node 中执行，本模块只负责进程通信。
无浏览器、无 CDP。

用法：
    from bogus_bridge import BogusSigner
    sg = BogusSigner()
    r = sg.sign(query_string)
    r['X-Bogus']   # 短版头签名
    r['msStub']    # md5(param string) —— 服务端校验用
"""
import hashlib
import json
import os
import subprocess
import sys
import threading

HERE = os.path.dirname(os.path.abspath(__file__))
NODE = os.environ.get("NODE_BIN", "node")
BRIDGE_JS = os.path.join(HERE, "bogus_bridge.js")

# Windows 下必须隐藏控制台：常驻桥会随任务反复拉起，不隐藏会满屏黑窗口。
# 实测 CREATE_NO_WINDOW 仍会拉起 conhost.exe，DETACHED_PROCESS 才完全无窗口。
_NO_WINDOW = int(getattr(subprocess, "DETACHED_PROCESS", 0)) if os.name == "nt" else 0


def ms_stub(param_string: str) -> str:
    """X-MS-STUB = md5(param string)，服务端用它绑定签名"""
    return hashlib.md5(param_string.encode("utf-8")).hexdigest()


class BogusSigner:
    """常驻 Node 进程，避免每次签名重新加载 SDK（约 1-2s）。

    进程内按 (twid, user_agent, timeout) 复用：采集侧每次任务都会新建
    ``DouyinClient``，若不复用会逐个堆积 node 进程。
    线程安全 + 崩溃自愈。
    """

    _instances = {}
    _global_lock = threading.Lock()

    def __new__(cls, twid="", user_agent=None, timeout=60):
        key = (twid, user_agent, timeout)
        with cls._global_lock:
            inst = cls._instances.get(key)
            if inst is not None and inst.alive():
                return inst
            new_inst = super().__new__(cls)
            cls._instances[key] = new_inst
            return new_inst

    def __init__(self, twid="", user_agent=None, timeout=60):
        if not hasattr(self, "_lock"):
            self._lock = threading.RLock()
        with self._lock:
            if getattr(self, "_ready", False) and self.alive():
                return
            self.twid = twid
            self.user_agent = user_agent
            self.timeout = timeout
            self.cfg = {"twid": twid, "userAgent": user_agent}
            self.proc = None
            self._ready = False
            self._spawn()

    def _spawn(self):
        """拉起 Node 子进程并执行初始化。"""
        try:
            if self.proc is not None:
                try:
                    self.proc.terminate()
                    self.proc.wait(timeout=1)
                except Exception:
                    try:
                        self.proc.kill()
                    except Exception:
                        pass
        except Exception:
            pass

        self.proc = subprocess.Popen(
            [NODE, BRIDGE_JS],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding="utf-8", bufsize=1, cwd=HERE,
            creationflags=_NO_WINDOW,
        )
        self._ready = True
        res = self._raw_call("init", self.cfg)
        if not res or not res.get("ok"):
            self._ready = False
            raise RuntimeError("签名器初始化失败: %s" % (res,))

    def alive(self) -> bool:
        proc = getattr(self, "proc", None)
        return proc is not None and proc.poll() is None

    def _raw_call(self, cmd, payload=None):
        try:
            self.proc.stdin.write(json.dumps({"cmd": cmd, "data": payload or {}}) + "\n")
            self.proc.stdin.flush()
            line = self.proc.stdout.readline()
            if not line:
                return None
            return json.loads(line)
        except Exception:
            return None

    def _call(self, cmd, payload=None):
        with self._lock:
            if not self.alive():
                self._spawn()
            res = self._raw_call(cmd, payload)
            if res is None:
                # 尝试重启一次自愈
                try:
                    self._spawn()
                    res = self._raw_call(cmd, payload)
                except Exception:
                    res = None
            return res

    def sign(self, query: str, url: str = ""):
        """返回 {'X-Bogus':..., 'msStub':..., 'query':...}"""
        r = self._call("sign", {"query": query, "url": url})
        if not r or not r.get("ok"):
            # 再次重试一次自愈
            with self._lock:
                try:
                    self._spawn()
                    r = self._raw_call("sign", {"query": query, "url": url})
                except Exception:
                    r = None
        if not r or not r.get("ok"):
            raise RuntimeError("签名失败: %s" % (r,))
        return r

    def set_ttwid(self, v):
        self._call("setTTWid", {"v": v})

    def set_webid(self, v):
        self._call("setTTWebid", {"v": v})

    def close(self):
        """单例保持常驻；不直接杀死共享子进程，避免并发线程 close 误杀共享子进程。"""
        with self._lock:
            pass

    def force_close(self):
        with self._lock:
            try:
                if self.proc:
                    self.proc.terminate()
                    self.proc.wait(timeout=2)
            except Exception:
                try:
                    if self.proc:
                        self.proc.kill()
                except Exception:
                    pass
            self._ready = False
            self.proc = None

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


# ---------------- CLI 自检 ----------------
if __name__ == "__main__":
    import time
    t0 = time.time()
    sg = BogusSigner()
    print("init %.2fs" % (time.time() - t0))
    q = ("device_platform=webapp&aid=6383&channel=channel_pc_web&pc_client_type=2"
         "&version_code=170400&webid=7630150606146504226")
    for i in range(3):
        t = time.time()
        r = sg.sign(q)
        print("  sign#%d %.3fs len=%d stub=%s X-Bogus=%s" % (
            i, time.time() - t, len(r["X-Bogus"]), r["msStub"], r["X-Bogus"]))
    print("md5(q) == msStub ? %s" % (hashlib.md5(q.encode()).hexdigest() == sg.sign(q)["msStub"]))
    sg.force_close()
