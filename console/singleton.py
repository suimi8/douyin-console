# -*- coding: utf-8 -*-
"""跨平台进程单实例互斥锁 (AUD-13)。

=========================== 为什么这么设计 ===========================

同一台机器上跑起两个控制台实例会造成真实事故:

* 两个实例抢同一份 ``accounts.json`` —— 内存态互相覆盖, 账号库反复变空;
* 两个实例抢同一个 Chrome profile —— 后启动的把正在用的目录 rmtree 掉;
* 两个窗口只有一个能连通后端, 另一个全 HTTP 0。

所以锁必须是**操作系统级**的: 进程被强杀 (任务管理器 / ``taskkill /F``)
时内核会自动回收, 不会留下需要人工删除的死锁文件。

=========================== 锁文件布局 ===========================

    偏移 0           偏移 32                    偏移 544
    +----------------+--------------------------+
    | 锁区 (32 字节) | 持有者信息 JSON + 空格填充 |
    +----------------+--------------------------+

只锁前 32 字节, 是为了让**抢锁失败的进程仍能读到**持有者信息 ——
Windows 的 ``msvcrt.locking`` 会阻止其他进程读取被锁区域, 把 JSON 写在
锁区之外才能拿到 PID / 端口做友好提示。POSIX 的 ``flock`` 是咨询锁,
不阻止 read, 布局一致便于两个平台共用同一份文件格式。

失败**不抛异常**: :func:`acquire` 返回 :class:`LockHandle`, 用
``handle.ok`` 判定, ``handle.holder`` 里是持有者 ``{pid, port, started_at}``。
锁随 :func:`LockHandle.release` 与 ``atexit`` 释放。

⚠ 只允许在入口 ``__main__`` (``console/run.py``) 与 desktop 主流程里
调用 :func:`acquire`, 不要放进 FastAPI 的 ``lifespan`` —— 多测试进程会
抢同一把锁, 直接把测试套件拖垮。
"""
from __future__ import annotations

import atexit
import json
import os
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

_LOCK_OFFSET = 0
_LOCK_BYTES = 32
_INFO_OFFSET = _LOCK_BYTES
_INFO_BYTES = 512
_FILE_BYTES = _INFO_OFFSET + _INFO_BYTES

DEFAULT_LOCK_PATH = Path(__file__).resolve().parent / "data" / "console.lock"

_HELD: List["LockHandle"] = []


# ---------------------------------------------------------------- 平台原语
def _lock_nonblocking(f) -> None:
    """对文件锁区做非阻塞独占加锁; 拿不到就抛 OSError。"""
    f.seek(_LOCK_OFFSET)
    if os.name == "nt":
        import msvcrt
        msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, _LOCK_BYTES)
    else:
        import fcntl
        fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)


def _unlock(f) -> None:
    try:
        f.seek(_LOCK_OFFSET)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, _LOCK_BYTES)
        else:
            import fcntl
            fcntl.flock(f.fileno(), fcntl.LOCK_UN)
    except OSError:
        # 句柄都已关闭/失效时解锁失败无所谓, 内核会兜底回收
        pass


def _k32():
    """懒加载 kernel32 (句柄是 64 位, 必须显式声明 restype)。"""
    import ctypes
    from ctypes import wintypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k32.GetExitCodeProcess.restype = wintypes.BOOL
    k32.GetExitCodeProcess.argtypes = [
        wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    k32.CloseHandle.restype = wintypes.BOOL
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    return k32, ctypes, wintypes


def _pid_alive(pid: Any) -> bool:
    """持有者 pid 是否还活着 (仅用于给失败结果标注 stale)。"""
    try:
        pid = int(pid or 0)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    if os.name == "nt":
        try:
            import ctypes
            k32, ctypes, wintypes = _k32()
            handle = k32.OpenProcess(0x1000, False, pid)  # QUERY_LIMITED_INFO
            if not handle:
                return False
            try:
                code = wintypes.DWORD(0)
                if not k32.GetExitCodeProcess(
                        handle, ctypes.byref(code)):
                    return False
                return code.value == 259          # STILL_ACTIVE
            finally:
                k32.CloseHandle(handle)
        except Exception:
            return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


# ---------------------------------------------------------------- 文件格式
def _ensure_layout(f) -> None:
    f.seek(0, os.SEEK_END)
    if f.tell() < _FILE_BYTES:
        f.seek(0)
        f.write(b"\x00" * _FILE_BYTES)
        f.flush()


def _read_info(f) -> Dict[str, Any]:
    try:
        f.seek(_INFO_OFFSET)
        raw = f.read(_INFO_BYTES)
    except OSError:
        return {}
    if not raw:
        return {}
    try:
        data = json.loads(raw.strip(b"\x00 \t\r\n").decode("utf-8", "replace"))
    except (ValueError, UnicodeDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_info(f, info: Dict[str, Any]) -> None:
    payload = json.dumps(info, ensure_ascii=False).encode("utf-8")
    if len(payload) > _INFO_BYTES:
        payload = payload[:_INFO_BYTES]
    f.seek(_INFO_OFFSET)
    f.write(payload + b" " * (_INFO_BYTES - len(payload)))
    f.flush()


def read_info(path: Optional[Any] = None) -> Dict[str, Any]:
    """只读地取出锁文件里的持有者信息 (读不到就返回空 dict)。"""
    p = Path(path) if path is not None else DEFAULT_LOCK_PATH
    try:
        fd = os.open(str(p), os.O_RDONLY)
    except OSError:
        return {}
    try:
        f = os.fdopen(fd, "rb", buffering=0)
    except OSError:                       # pragma: no cover - 极端环境
        try:
            os.close(fd)
        except OSError:
            pass
        return {}
    try:
        return _read_info(f)
    finally:
        try:
            f.close()
        except OSError:
            pass


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


# ---------------------------------------------------------------- 句柄
class LockHandle:
    """一次获取尝试的结果 (成功或失败都返回它, 不抛未捕获异常)。"""

    def __init__(self, path: Path, ok: bool, holder: Optional[Dict[str, Any]] = None,
                 file=None, stale: bool = False) -> None:
        self.path = Path(path)
        self.ok = bool(ok)
        self.holder: Dict[str, Any] = dict(holder or {})
        self.stale = bool(stale)
        self._file = file
        self._released = not self.ok

    def __bool__(self) -> bool:
        return self.ok

    def __repr__(self) -> str:            # pragma: no cover - 调试用
        return "LockHandle(ok=%r, path=%r, holder=%r)" % (
            self.ok, str(self.path), self.holder)

    @property
    def pid(self) -> Any:
        return self.holder.get("pid")

    @property
    def port(self) -> Any:
        return self.holder.get("port")

    def describe(self) -> str:
        """「PID=…，端口=…」形式的可读描述 (入口直接打印)。"""
        pid = self.holder.get("pid")
        port = self.holder.get("port")
        return "PID=%s，端口=%s" % (
            pid if pid is not None else "未知",
            port if port is not None else "未知")

    def update(self, port: Optional[int] = None) -> None:
        """回填/更新锁内信息 (desktop 选好端口后调用)。"""
        if not self.ok or self._released or self._file is None:
            return
        if port is not None:
            self.holder["port"] = int(port)
        try:
            _write_info(self._file, self.holder)
        except OSError:
            pass

    def release(self) -> None:
        """释放锁; 可重复调用。"""
        if self._released:
            return
        self._released = True
        f, self._file = self._file, None
        if f is not None:
            _unlock(f)
            try:
                f.close()
            except OSError:
                pass
        try:
            _HELD.remove(self)
        except ValueError:
            pass

    def __enter__(self) -> "LockHandle":
        return self

    def __exit__(self, *exc) -> None:
        self.release()


def acquire(path: Optional[Any] = None, port: Optional[int] = None) -> LockHandle:
    """非阻塞获取单实例锁。

    :param path: 锁文件路径; 默认 ``console/data/console.lock``。
    :param port: 本实例服务端口, 写入锁内容供后续实例提示。
    :returns: :class:`LockHandle`; ``handle.ok`` 为 False 时
              ``handle.holder`` 是当前持有者的 ``{pid, port, started_at}``。
              任何异常都被收敛成失败结果, 不会向上抛。
    """
    p = Path(path) if path is not None else DEFAULT_LOCK_PATH

    # 进程内重入支持: 若本进程已经持有该锁, 直接返回已有句柄
    for h in _HELD:
        try:
            if h.path.resolve() == p.resolve() and h.ok and not h._released:
                if port is not None:
                    h.update(port=port)
                return h
        except Exception:
            pass

    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(p), os.O_RDWR | os.O_CREAT, 0o644)
    except OSError as e:
        return LockHandle(p, False, {"error": "%s: %s" % (type(e).__name__, e)})

    try:
        f = os.fdopen(fd, "r+b", buffering=0)
    except OSError as e:                  # pragma: no cover - 极端环境
        try:
            os.close(fd)
        except OSError:
            pass
        return LockHandle(p, False, {"error": "%s: %s" % (type(e).__name__, e)})

    try:
        _ensure_layout(f)
        _lock_nonblocking(f)
    except OSError:
        holder = _read_info(f)
        try:
            f.close()
        except OSError:
            pass
        # pid 已死但锁仍被持有时 (句柄泄漏 / 跨用户), 标记 stale 供入口提示
        stale = bool(holder) and not _pid_alive(holder.get("pid"))
        return LockHandle(p, False, holder, stale=stale)

    info: Dict[str, Any] = {
        "pid": os.getpid(),
        "port": int(port) if port is not None else None,
        "started_at": _now(),
    }
    try:
        _write_info(f, info)
    except OSError:
        _unlock(f)
        try:
            f.close()
        except OSError:
            pass
        return LockHandle(p, False, {"error": "write lock info failed"})

    handle = LockHandle(p, True, info, file=f)
    _HELD.append(handle)
    return handle


def _release_all() -> None:
    for handle in list(_HELD):
        try:
            handle.release()
        except Exception:
            pass


atexit.register(_release_all)