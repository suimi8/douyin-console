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

直接启动时由 HTTP 进程持主锁；桌面和热重载模式由父进程跨重启持主锁，
子进程校验启动标识并独占后端锁。lifespan 重入时看到的是当前 HTTP 进程
已持有的锁，父进程异常退出也不会放行另一份后端。
"""
from __future__ import annotations

import atexit
import errno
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


def locked_holder(path: Path) -> Optional[Dict[str, Any]]:
    """只探测 OS 锁。None 表示空闲，空字典表示有锁但元数据不可读。"""
    try:
        fd = os.open(path, os.O_RDWR)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "r+b", buffering=0) as stream:
        try:
            _lock_nonblocking(stream)
        except OSError as exc:
            if exc.errno not in {errno.EACCES, errno.EAGAIN, errno.EDEADLK}:
                raise
            return _read_info(stream)
        _unlock(stream)
        return None


def backend_path(path: Path) -> Path:
    return path.with_name(path.stem + ".backend.lock")


def acquire(path: Optional[Any] = None, port: Optional[int] = None, *,
            launch_id: Optional[str] = None) -> LockHandle:
    """获取主锁。分进程运行时同时检查后端锁，不能取代仍存活的孤儿后端。"""
    p = Path(path) if path is not None else DEFAULT_LOCK_PATH
    if p != DEFAULT_LOCK_PATH and not launch_id:
        return _acquire_file(p, port)  # 控制菜单等独立锁不参与后端互斥
    secondary = backend_path(p)
    try:
        # 先检查后端，避免覆盖孤儿进程的主锁记录。lifespan 重入收到实际 HTTP PID。
        backend = locked_holder(secondary)
        if backend is not None:
            return LockHandle(secondary, False, backend)
        lock = _acquire_file(p, port, launch_id)
        if lock:
            # 先前的父进程可能刚拉起子进程就退出；取得主锁后重新确认。
            try:
                backend = locked_holder(secondary)
            except OSError:
                lock.release()
                raise
            if backend is not None:
                lock.release()
                return LockHandle(secondary, False, backend)
        return lock
    except OSError as exc:
        return LockHandle(p, False, {"error": str(exc)})


def acquire_backend(port: int, launch_id: str) -> LockHandle:
    """仅为仍持主锁的匹配实例启动一个后端；不信任已解锁文件中的残留信息。"""
    path = DEFAULT_LOCK_PATH
    try:
        parent = locked_holder(path)
        if (not launch_id or not parent or parent.get("launch_id") != launch_id
                or parent.get("port") != port):
            return LockHandle(path, False, parent)
        child = _acquire_file(backend_path(path), port, launch_id)
        if not child:
            return child
        try:
            if locked_holder(path) == parent:
                return child
        except OSError:
            child.release()
            raise
        child.release()
        return LockHandle(path, False)
    except OSError as exc:
        return LockHandle(path, False, {"error": str(exc)})


def _acquire_file(p: Path, port: Optional[int], launch_id: Optional[str] = None) -> LockHandle:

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
    if launch_id:
        info["launch_id"] = launch_id
    try:
        _ensure_layout(f)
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