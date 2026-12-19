# -*- coding: utf-8 -*-
"""桌面启动器 (pywebview) —— 把控制台包成一个独立窗口。

=========================== 为什么这么设计 ===========================

项目已经有一套完整的 Web 前端 (``web/`` React 18 + Vite, 1.2 万行) 和
一套 FastAPI 后端 (115 个路由)。所以桌面端**不复写任何 UI**, 只是:

1. 子进程通过 console.run 跑 uvicorn (绑 127.0.0.1, 随机空闲端口)
2. 等 ``/api/health`` 就绪
3. pywebview 开一个原生窗口加载它

选 pywebview 而不是 PySide6/Electron 的原因: 前两种要么重写 1.2 万行 React,
要么引入 Node 工具链 + 100 MB 安装包, 而 pywebview 复用系统 WebView2,
依赖只有几十 MB, 启动秒开。

=========================== 用法 ===========================

    python -m console.desktop                 # 默认窗口 1440x900
    python -m console.desktop --width 1600 --height 1000
    python -m console.desktop --debug          # uvicorn 日志打到 stdout
    python -m console.desktop --no-auth        # 本地调试: 跳过 token 注入

=========================== token 处理 ===========================

后端默认开启鉴权 (``X-Console-Token`` 头)。但 pywebview 开的窗口有独立的
localStorage, 首次启动时前端**没有 token**, 所有 API 会 401。

本启动器的做法: 读到 token 后注入到 URL 的 ``#token=`` 片段, 前端
(:func:`console.desktop_boot` 的等价物, 见 web/src/main.tsx) 读走并写入
localStorage 后立即清理地址栏。

⚠ **只绑 127.0.0.1 + 随机端口**, token 不经过 URL query (query 会进浏览器
历史和 referer), 用 fragment 相对安全一些; 且端口随机, 降低了同机其他进程
猜到的概率。仍然不要把端口暴露到局域网。
"""
from __future__ import annotations

import argparse
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from console import singleton as _singleton

# 依赖 pywebview —— 延迟到真正要用时才报, 这样 --help 不需要装它
try:
    import webview                      # type: ignore
    HAVE_WEBVIEW = True
    IMPORT_ERR = ""
except Exception as _e:                # pragma: no cover
    webview = None                      # type: ignore
    HAVE_WEBVIEW = False
    IMPORT_ERR = str(_e)


# ---------------------------------------------------------------- 工具
def free_port() -> int:
    """向系统要一个空闲端口。只绑 127.0.0.1。"""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def port_in_use(port: int) -> bool:
    """这个端口现在有人监听吗?

    用于区分「端口空闲 / 被别人占 / 被自己占」三种情况 ——
    用户同时开两个 GUI 时端口会各选各的, 但 ``--port`` 指定同一个就会撞。
    """
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.8)
        try:
            return s.connect_ex(("127.0.0.1", int(port))) == 0
        except OSError:
            return False


# ---------------------------------------------------------------- 单实例锁
# ⚠ 用户实测反复同时开两个 ``console.desktop``:
#   · 两个实例抢同一个 Chrome profile (已改为按端口隔离)
#   · 两个 uvicorn 抢同一份 accounts.json (内存态互相覆盖, 账号库反复变空)
#   · 更糟的是两个窗口里只有一个能连通后端, 另一个全 HTTP 0
#   → 直接限制单实例, 并把已有实例的地址告诉用户。
#
# 锁域与 ``python -m console.run`` (**同一把** ``console/data/console.lock``)
# 对齐: 无论从桌面端还是命令行启动, 都算同一个控制台实例。实现见
# :mod:`console.singleton` (OS 级文件锁, 进程被强杀时内核自动回收)。
_LOCK_FILE = _singleton.DEFAULT_LOCK_PATH
_LOCK_HANDLE: Optional["_singleton.LockHandle"] = None


def _pid_alive(pid: int) -> bool:
    """pid 还活着吗? (只用于锁文件的过期判定)"""
    if pid <= 0:
        return False
    try:
        out = subprocess.run(
            ["tasklist", "/FI", "PID eq %d" % pid, "/FO", "CSV", "/NH"],
            capture_output=True, timeout=6)
        return str(pid) in out.stdout.decode("gbk", "replace")
    except Exception:
        return False


def acquire_lock(port: Optional[int] = None) -> Optional[str]:
    """尝试拿单实例锁。

    :returns: ``None`` = 拿到锁 (可以启动);
              否则返回**已有实例的 URL** (空字符串表示拿不到锁但原因不明)

    ⚠ 正常启动路径不会走到「被拒」分支 —— 见 :func:`stop_existing`,
    启动前会把旧的实例停掉 (用户要求: 双击即重启)。
    这个函数保留严格判定, 用于兜底 (万一停了还拿不到锁)。
    """
    global _LOCK_HANDLE
    handle = _singleton.acquire(_LOCK_FILE, port=port, launch_id=uuid.uuid4().hex)
    if not handle:
        port = handle.holder.get("port")
        return "http://127.0.0.1:%s/" % (port if port else "")
    _LOCK_HANDLE = handle
    return None


# ---------------------------------------------------------------- 停止旧实例
def _pids_listening_on(port: int) -> List[int]:
    """通过 netstat 找出**监听**该端口的 PID。

    ⚠ 用 netstat 而不是 ``Get-NetTCPConnection`` —— 后者要 PowerShell,
    在受限环境里不一定能调; netstat 是系统自带的, 到处都有。
    输出是 GBK 编码 (中文 Windows), 必须按 GBK 解, 否则 "LISTENING" 匹配不到。
    """
    pids: List[int] = []
    try:
        out = subprocess.run(["netstat", "-ano", "-p", "TCP"],
                             capture_output=True, timeout=10)
        text = out.stdout.decode("gbk", "replace")
    except Exception:
        return pids
    suffix = ":%d" % int(port)
    for line in text.splitlines():
        if "LISTENING" not in line or "127.0.0.1" not in line:
            continue
        parts = line.split()
        if len(parts) < 5 or not parts[1].endswith(suffix):
            continue
        try:
            pid = int(parts[-1])
        except ValueError:
            continue
        if pid > 0 and pid not in pids:
            pids.append(pid)
    return pids


def _our_backend_ports() -> List[int]:
    """从日志文件名反推「曾经属于我们的后端端口」。

    为什么需要这个: 如果 ``console.desktop`` 被强杀 (任务管理器结束进程),
    uvicorn 子进程会变成孤儿继续占着端口, 而锁文件可能已经被清掉。
    这时只能靠 ``douyin-console-backend-<port>.log`` 认出它。
    """
    import re
    ports: List[int] = []
    try:
        root = Path(tempfile.gettempdir())
        for p in root.glob("douyin-console-backend-*.log"):
            m = re.search(r"-(\d+)\.log$", p.name)
            if m:
                ports.append(int(m.group(1)))
    except Exception:
        pass
    return ports


def _looks_like_our_backend(port: int, timeout: float = 1.5) -> bool:
    """端口上的服务**是我们的**吗?

    ⚠ 这一步不能省。``_our_backend_ports()`` 是从**历史日志文件名**反推端口的,
    那些端口号早就被释放了 —— 后来完全可能被**别的程序**占用。
    只按端口号杀进程 = 误杀别人的服务。

    识别方式: 请求 ``/api/health``, 看返回的 JSON 是否含我们独有的字段
    (``db.path`` 指向本项目的 ``console.db``)。别的服务不会长这样。
    """
    import urllib.request
    import urllib.error
    try:
        with _local_opener().open(
                "http://127.0.0.1:%d/api/health" % int(port),
                timeout=timeout) as r:
            body = r.read(65536)
    except urllib.error.HTTPError:
        return False            # 401/404 也是别人的 (我们的 health 在鉴权白名单里)
    except Exception:
        return False
    try:
        j = json.loads(body)
    except Exception:
        return False
    if not isinstance(j, dict):
        return False
    dbp = str(((j.get("db") or {}).get("path")) or "")
    return bool(j.get("ok") is True and "console.db" in dbp)


def _kill_tree(pid: int, graceful: bool = True) -> bool:
    """结束一个进程及其子进程。

    先试**优雅**结束 (不带 /F): 通知窗口关闭, pywebview 有机会跑 finally
    (释放锁、停 uvicorn、关日志)。1.5 秒还没退再强杀。
    """
    if pid <= 0 or pid == os.getpid():
        return False
    if graceful:
        try:
            subprocess.run(["taskkill", "/T", "/PID", str(pid)],
                           capture_output=True, timeout=8)
        except Exception:
            pass
        for _ in range(6):
            if not _pid_alive(pid):
                return True
            time.sleep(0.25)
    try:
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)],
                       capture_output=True, timeout=8)
    except Exception:
        return False
    for _ in range(8):
        if not _pid_alive(pid):
            return True
        time.sleep(0.2)
    return not _pid_alive(pid)


def stop_existing(verbose: bool = False) -> Dict[str, Any]:
    """启动前把**已经跑着的实例**停掉, 让「双击 = 重启」。

    做四件事:
      1. 按锁文件里的 pid 结束主进程树 (优雅优先, 兜底强杀)
      2. 按锁文件里的 port 结束仍在监听的残留进程
      3. 扫 ``douyin-console-backend-*.log`` 反推端口, 清孤儿 uvicorn
      4. 删锁文件

    :returns: ``{"actions": [...], "ports": [...], "ok": bool}``
    """
    actions: List[str] = []
    ports: List[int] = []

    # 锁文件布局见 console/singleton.py: 前 32 字节是锁区, JSON 在其后
    # 已释放的文件仍有旧 PID/端口，不能据此结束进程。
    info = (_singleton.locked_holder(_LOCK_FILE)
            or _singleton.locked_holder(_singleton.backend_path(_LOCK_FILE)))
    if not info:
        return {"actions": [], "ports": [], "ok": True}

    # 1) 主进程
    pid = int(info.get("pid") or 0)
    if pid and pid != os.getpid() and _pid_alive(pid):
        if verbose:
            print("[desktop] 发现已运行的实例 pid=%d, 正在停止…" % pid,
                  flush=True)
        if _kill_tree(pid, graceful=True):
            actions.append("停止控制台进程 (pid=%d)" % pid)
        else:
            actions.append("⚠ 无法停止 pid=%d (可能需要管理员权限)" % pid)

    # 2) + 3) 残留后端 (按端口)
    cand_ports: List[int] = []
    if info.get("port"):
        try:
            cand_ports.append(int(info["port"]))
        except Exception:
            pass
    for p in _our_backend_ports():
        if p not in cand_ports:
            cand_ports.append(p)

    for port in cand_ports:
        pids = _pids_listening_on(port)
        if not pids:
            continue
        # ⚠ 只在「确认是我们的服务」时才动手。日志文件反推来的端口可能
        #   已被别的程序占用, 不做校验就会误杀别人的进程。
        if not _looks_like_our_backend(port):
            if verbose:
                print("[desktop] 端口 %d 上的服务不是本项目的, 跳过" % port,
                      flush=True)
            continue
        ports.append(port)
        for p in pids:
            if p == os.getpid():
                continue
            if _kill_tree(p, graceful=False):
                actions.append("清理残留后端 (pid=%d, 端口 %d)" % (p, port))
            else:
                actions.append("⚠ 无法清理端口 %d 上的 pid=%d" % (port, p))

    # 4) 锁文件不应物理删除 (SEC-29: 单实例互斥依赖句柄锁与 PID 探活，unlink 会导致新进程创建新文件导致并发双实例)
    # 锁文件清理交由 singleton.acquire 内置逻辑处理

    # 等端口真的释放 (taskkill 到 socket 关闭有延迟)
    if ports:
        deadline = time.time() + 6.0
        while time.time() < deadline:
            if not any(port_in_use(p) for p in ports):
                break
            time.sleep(0.25)

    return {"actions": actions, "ports": ports,
            "ok": not any(port_in_use(p) for p in ports)}


def release_lock() -> None:
    global _LOCK_HANDLE
    handle, _LOCK_HANDLE = _LOCK_HANDLE, None
    if handle is not None:
        try:
            handle.release()
        except Exception:
            pass


def _local_opener() -> urllib.request.OpenerDirector:
    """构造一个**绕过代理**的 opener。

    ⚠ 这一步是必须的, 不是洁癖: 用户机器上跑着 Clash/Mihomo 时会设
    ``http_proxy=http://127.0.0.1:<port>``。而 ``urllib`` 默认读环境变量,
    于是对 ``http://127.0.0.1:<我们的端口>/api/health`` 的探测会被丢给代理 ——
    代理连过来拿到的却是 502, 健康检查永远失败, 表现为"桌面端起不来"。
    同理 uvicorn 也要显式 ``proxy_headers=False`` (见 Backend._cfg)。
    """
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def wait_health(port: int, timeout: float = 40.0) -> bool:
    """轮询 /api/health 直到就绪 (该路径在鉴权白名单里, 不需要 token)。"""
    url = f"http://127.0.0.1:{port}/api/health"
    opener = _local_opener()
    deadline = time.time() + timeout
    last: Exception | None = None
    while time.time() < deadline:
        try:
            with opener.open(url, timeout=2) as r:
                if r.status == 200:
                    return True
        except Exception as e:
            last = e
        time.sleep(0.35)
    if last is not None:
        print("[desktop] 最后一次健康检查失败: %r" % last, file=sys.stderr)
    return False


def resolve_token(no_auth: bool = False) -> str:
    """取控制台 token。``--no-auth`` 时返回空串(后端也会跳过校验)。"""
    if no_auth:
        os.environ["DY_CONSOLE_AUTH"] = "0"
        return ""
    try:
        from console import auth as _auth
        return _auth.get_token() or ""
    except Exception as e:
        print("[desktop] 读取 token 失败: %s" % e, file=sys.stderr)
        return ""


# ---------------------------------------------------------------- 后端进程
class Backend:
    """把 uvicorn 拉成一个**子进程**。

    为什么用子进程而不是后台线程:
      - ``uvicorn.Server.run()`` 会装信号处理器, 非主线程里直接抛
        (set_wakeup_fd only works in main thread);
      - 绕开它改跑 ``server.serve()`` 又会踩 uvicorn 的版本差异 ——
        实测 0.54 的 ``Server.config`` / ``loaded`` 布局与旧版不同;
      - 子进程天然隔离: 后端崩了不会带走 GUI 窗口, 关闭窗口时
        ``terminate()`` 干净利落, 不留孤儿监听端口。

    代价是多一次解释器启动 (~0.6s), 换来的是版本无关 + 退出可靠。
    """

    def __init__(self, port: int, debug: bool = False):
        self.port = port
        self.debug = debug
        self.proc: Optional[subprocess.Popen] = None
        self._err: list = []
        self._watch_failed = False
        # 后端日志落文件 —— 既不会阻塞, 又能事后诊断。
        # P3-17 (2026-11-06 审计): 原为 tempdir 下按端口可预测的固定名
        # （uvicorn access log 可能含 query token），改 mkstemp 生成
        # 不可预测的唯一文件名。
        _fd, _logp = tempfile.mkstemp(
            prefix="douyin-console-backend-%d-" % int(port), suffix=".log")
        os.close(_fd)
        self.log_path = Path(_logp)
        self._log_f = None

    def start(self) -> None:
        if _LOCK_HANDLE is None or _LOCK_HANDLE.port != self.port:
            raise RuntimeError("启动桌面后端前必须持有对应端口的主锁")
        command = [sys.executable, "-m", "console.run", "--host", "127.0.0.1",
                   "--port", str(self.port), "--desktop-instance", _LOCK_HANDLE.holder["launch_id"]]
        if self.debug:
            command.append("--debug")
        env = dict(os.environ)
        env.pop("DY_DISABLE_SINGLETON_LOCK", None)
        # 子进程也必须绕过代理: httpx 的 trust_env=True 会读 http_proxy,
        # 打到 127.0.0.1 会被丢给 Clash。
        env.pop("http_proxy", None)
        env.pop("HTTP_PROXY", None)
        env.pop("all_proxy", None)
        env.pop("ALL_PROXY", None)
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONUNBUFFERED"] = "1"

        # ⚠⚠ **绝对不要用 ``stderr=subprocess.PIPE`` 且不读取** ⚠⚠
        #
        # 这是上一版"跑一两分钟就假死"的**根因**:
        #   uvicorn 把日志写到 stderr, PIPE 的管道缓冲区(Windows 约 64 KB)
        #   写满之后, 子进程的 ``write()`` 系统调用**直接阻塞** ——
        #   而写日志是事件循环线程在做的, 于是整个 uvicorn 事件循环卡死:
        #     · 端口还在 LISTEN (socket 早已 bind)
        #     · 进程还在 (没崩)
        #     · 但 /api/health 全部超时 → 前端所有请求 HTTP 0
        #   现象是「刚启动能用, 一会儿就全挂」, netstat 看起来完全正常。
        #
        # 正解: 重定向到**文件**。写文件不会反压, 又能事后翻日志。
        # (debug 模式继承终端, 便于实时看。)
        if self.debug:
            stdout_arg = stderr_arg = None
        else:
            # 文件超过 2 MB 就重开 (简单轮转, 避免长期运行把磁盘写满)
            try:
                if self.log_path.is_file() and self.log_path.stat().st_size > 2 << 20:
                    self.log_path.unlink()
            except Exception:
                pass
            self._log_f = open(self.log_path, "wb")
            stdout_arg = self._log_f
            stderr_arg = subprocess.STDOUT

        self.proc = subprocess.Popen(
            command,
            cwd=str(ROOT), env=env,
            stdout=stdout_arg, stderr=stderr_arg,
            creationflags=int(getattr(subprocess, "DETACHED_PROCESS", 0)) if os.name == "nt" else 0,
        )

    def _tail_log(self, n: int = 60) -> str:
        """读后端日志的最后 n 行 (用于报错时附上下文)。"""
        try:
            if not self.log_path.is_file():
                return ""
            data = self.log_path.read_bytes()
            return data.decode("utf-8", "replace")[-4000:]
        except Exception:
            return ""

    def wait(self, timeout: float = 40.0) -> bool:
        """等健康检查通过; 期间子进程若死掉会带上日志一起报。"""
        if wait_health(self.port, timeout):
            holder = _singleton.locked_holder(_singleton.backend_path(_LOCK_FILE))
            if (holder and _LOCK_HANDLE and self.proc is not None and self.proc.poll() is None
                    and holder.get("launch_id") == _LOCK_HANDLE.holder["launch_id"]):
                return True
            self._err.append("健康检查响应与本次启动的后端不匹配")
        if self.proc is not None and self.proc.poll() is not None:
            tail = self._tail_log()
            self._err.append("后端进程已退出 rc=%s\n%s"
                             % (self.proc.returncode, tail[-1500:]))
        return False

    def alive(self, timeout: float = 6.0) -> bool:
        """后端**现在**还活着吗? (进程在 且 /api/health 有响应)

        ⚠ 端口 LISTEN **不等于** 服务可用 —— 用户实测撞到过 uvicorn
        进程还在、socket 还在监听, 但事件循环已经卡死,
        ``/api/health`` 全部超时。表现是 UI 永远「加载中…」、
        按钮变灰, 而 netstat 看起来一切正常, 极难定位。
        所以判断标准必须是「真的能响应」, 不是「端口在」。

        :returns: ``(ok, detail)``; ok=False 时 detail 说明原因
        """
        if self.proc is None:
            # 没 start() 过, 但端口可能在监听 —— 那是**别人的**后端,
            # 或者上一个没退干净的实例。必须说出来, 否则现象是
            # 「界面能开但 API 全挂」, 极难定位。
            busy = port_in_use(self.port)
            return False, ("后端未启动" if not busy else
                           "端口 %d 已被其他进程占用 —— 可能开了第二个 "
                           "console.desktop, 关掉多余的窗口再试" % self.port)
        rc = self.proc.poll()
        if rc is not None:
            return False, "后端进程已退出 (rc=%s)" % rc
        try:
            return (True, "") if wait_health(self.port, timeout) \
                else (False, "后端无响应 (端口 %d 在监听但 /api/health 超时, "
                             "事件循环可能已卡死)" % self.port)
        except Exception as e:                        # pragma: no cover
            return False, "健康检查异常: %s" % e

    def monitor(self, stop_flag) -> bool:
        """后台守望: 每 12 秒探一次, 一旦发现假死就把错误写进 :attr:`errors`。

        GUI 主线程不做这件事, 因为 pywebview 的事件循环会占住主线程。
        由 :func:`_spawn_monitor` 起一个 daemon 线程调用。

        :param stop_flag: 返回 True 的可调用对象, 表示该退出监视了
        :returns: 返回 ``self._watch_failed`` —— True 表示曾检测到假死
        """
        while not stop_flag():
            time.sleep(12.0)
            if stop_flag():
                break
            ok, detail = self.alive(timeout=5.0)
            if not ok:
                self._watch_failed = True
                tail = self._tail_log(40)
                self._err.append(
                    "运行中检测到后端失效: %s\n后端日志尾部:\n%s"
                    % (detail, tail[-1200:] or "(日志为空)"))
                return True
        return False

    def stop(self, timeout: float = 6.0) -> None:
        """终止子进程, 超时则强杀。不留孤儿端口。"""
        p = self.proc
        try:
            if p is not None and p.poll() is None:
                try:
                    p.terminate()
                    p.wait(timeout=timeout)
                except Exception:
                    try:
                        p.kill()
                        p.wait(timeout=3)
                    except Exception:
                        pass
        finally:
            # 关日志文件句柄, 否则 Windows 上文件被占用删不掉
            if self._log_f is not None:
                try:
                    self._log_f.close()
                except Exception:
                    pass
                self._log_f = None

    @property
    def errors(self) -> list:
        return list(self._err)




# ---------------------------------------------------------------- 主流程
def build_url(port: int, token: str, path: str = "/") -> str:
    """拼窗口要加载的 URL。

    前端用的是 **HashRouter**, 所以初始路径必须放进 fragment 里 ——
    走路径形式 (``/accounts``) 会先落到静态托管, 没有对应文件就 404。
    实测踩过: ``StaticFiles(html=True)`` 只在路径对应真实文件/目录时才回
    index.html。api.py 里为此补了 SPA 回落路由, 但这里直接用 hash 更干净。

    token 与初始路径共用 fragment (``#token=...&path=/accounts``),
    由前端 ``bootstrapTokenFromUrl()`` 解析后清掉整个 fragment。
    """
    frag = []
    if token:
        frag.append("token=" + token)
    if path and path != "/":
        frag.append("path=" + (path if path.startswith("/") else "/" + path))
    base = f"http://127.0.0.1:{port}/"
    return base + ("#" + "&".join(frag) if frag else "")
    return base


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        prog="python -m console.desktop",
        description="抖音数据采集分析控制台 —— 桌面窗口启动器")
    ap.add_argument("--width", type=int, default=1440)
    ap.add_argument("--height", type=int, default=900)
    ap.add_argument("--port", type=int, default=0,
                    help="0 = 自动挑空闲端口 (默认)")
    ap.add_argument("--path", default="/",
                    help="初始路由 (前端是 HashRouter, 会放进 # 片段, 如 /accounts)")
    ap.add_argument("--debug", action="store_true", help="打印 uvicorn 日志")
    ap.add_argument("--no-auth", action="store_true",
                    help="本地调试用: 关闭鉴权并跳过 token 注入")
    ap.add_argument("--url-only", action="store_true",
                    help="只打印 URL 并启动后端, 不开窗口 (调试用)")
    ap.add_argument("--no-restart", action="store_true",
                    help="不自动停止已运行的实例 (默认会停掉再启动)")
    args = ap.parse_args(argv)
    if not 0 <= args.port <= 65535:
        ap.error("port must be in 0..65535")

    # ---- 启动前: 停掉已运行的实例 (双击 = 重启) ----
    #
    # 用户要求「启动前检测是否已运行, 已运行则停止再重启」。
    # 这比「拒绝启动」实用得多: 双击图标时人的预期就是"把界面叫出来",
    # 而不是看到一句"已经有一个在跑了"然后自己去找那个窗口。
    #
    # 顺带解决两个真实事故:
    #   · 两个实例抢同一份 accounts.json (内存态互相覆盖 → 账号库反复变空)
    #   · 两个实例抢 Chrome profile (A 启动时 rmtree 掉 B 正在用的)
    stopped = ({"actions": [], "ports": [], "ok": True} if args.no_restart
               else stop_existing(verbose=True))
    if stopped["actions"]:
        print("[desktop] 检测到已运行的实例, 已停止:", file=sys.stderr)
        for a in stopped["actions"]:
            print("   - %s" % a, file=sys.stderr)
        if not stopped["ok"]:
            print("[desktop] ⚠ 有端口未能释放: %s"
                  % ", ".join(str(p) for p in stopped["ports"]
                              if port_in_use(p)), file=sys.stderr)
            print("   可能是别的程序占用了这些端口, 或进程需要管理员权限。",
                  file=sys.stderr)
        print("[desktop] 正在重新启动…", file=sys.stderr)

    port = args.port or free_port()
    existing = acquire_lock(port)
    if existing is not None:
        # 走到这里说明刚停过还是拿不到锁 —— 异常情况, 直说
        print("[desktop] 无法获取启动锁。", file=sys.stderr)
        if existing:
            print("  仍有实例在运行: %s" % existing, file=sys.stderr)
        print("  锁文件: %s" % _LOCK_FILE, file=sys.stderr)
        return 3

    try:
        backend = Backend(port, debug=args.debug)
        try:
            if args.no_auth:
                os.environ["DY_CONSOLE_AUTH"] = "0"
            backend.start()
            return _show_window(args, backend)
        finally:
            backend.stop()
    finally:
        release_lock()


def _show_window(args, backend: Backend) -> int:
    port = backend.port

    if not backend.wait():
        print("[desktop] 后端启动超时或失败:", file=sys.stderr)
        for e in backend.errors:
            print("  %s" % e, file=sys.stderr)
        print("  后端日志: %s" % backend.log_path, file=sys.stderr)
        print("  提示: 加 --debug 直接看终端日志, 或用 --url-only 只起后端。",
              file=sys.stderr)
        return 1

    # 子进程先通过 prepare_app 完成鉴权初始化，再读取已经生成的 token。
    token = resolve_token(no_auth=args.no_auth)
    url = build_url(port, token, args.path)
    if args.url_only:
        print(url, flush=True)
        try:
            t = threading.Event()
            while not t.wait(3600):        # Ctrl-C 退出
                pass
        except KeyboardInterrupt:
            pass
        return 0

    if not HAVE_WEBVIEW:
        print("[desktop] 缺少 pywebview。请先安装:\n"
              "    pip install pywebview\n"
              "或直接用浏览器访问:\n    %s" % url, file=sys.stderr)
        if IMPORT_ERR:
            print("  (导入错误: %s)" % IMPORT_ERR, file=sys.stderr)
        return 2

    print("[desktop] 控制台已就绪: %s" % url)
    print("[desktop] 关闭窗口即退出服务")

    # ---- 后端存活监视 (用户实测撞到过假死, 见 Backend.alive 的注释) ----
    stop_watch = threading.Event()

    def _watch() -> None:
        backend.monitor(stop_watch.is_set)

    threading.Thread(target=_watch, name="backend-watch", daemon=True).start()

    try:
        webview.create_window(
            "抖音数据采集分析控制台",
            url,
            width=args.width, height=args.height,
            min_size=(1024, 680),
            confirm_close=False,
            text_select=True,
        )
        # pywebview 的 GUI 循环在所有窗口关闭后返回
        webview.start(debug=args.debug)
    finally:
        stop_watch.set()

    if backend._watch_failed:
        print("[desktop] ⚠ 运行期间后端曾失效, 窗口已关闭。诊断信息:",
              file=sys.stderr)
        for e in backend.errors:
            print("  %s" % e, file=sys.stderr)
        print("  常见原因: 同时开了多个 console.desktop 实例"
              "(Chrome profile 会互删), 或 uvicorn 事件循环卡死。"
              "\n  处理: 关掉所有旧窗口, 只留一个; 必要时 --debug 重开看日志。",
              file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
