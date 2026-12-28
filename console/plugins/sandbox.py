# -*- coding: utf-8 -*-
"""第三方插件文件系统/进程沙箱 (in-process hook, 无外部依赖).

在插件模块 exec/import 前打补丁: open/os/shutil/subprocess 的文件与进程
操作被限制在插件专属目录内, 越界抛 SandboxViolation。凭据文件与
console/data 目录始终拒绝, 子进程一律禁止。

已知限制 (与 plugin_host 顶部设计说明一致): 同进程 hook 是"能力收口",
不是恶意代码防御 —— 插件可在 import 后拿到原始引用。真隔离需要子进程/
容器, 这里提供的是纵深防御的一层。

用 install()/uninstall() 显式安装/恢复, 非重入, 全局单实例 (宿主串行加载
插件, 加载路径上安全)。
"""
from __future__ import annotations

import builtins
import io
import os
import shutil
import subprocess
import threading
from pathlib import Path
from typing import Any, Iterable, List, Optional, Tuple

__all__ = ["PluginFSSandbox", "SandboxViolation", "is_cred_path"]

_CRED_BASENAMES = {
    "accounts.json", "accounts.json.bak", "admin_initial_password.txt",
    "console.db", "console.db-wal", "console.db-shm",
}
_CRED_SUFFIXES = (".pem", ".key", ".p12", ".pfx", ".crt")


class SandboxViolation(PermissionError):
    """插件试图越界访问文件/进程时抛出。"""


def is_cred_path(p: Path) -> bool:
    name = p.name.lower()
    return name in _CRED_BASENAMES or name.endswith(_CRED_SUFFIXES)


class PluginFSSandbox:
    """把插件的文件操作限制在 root (插件专属目录) 内, 拒绝子进程。

    extra_denied 里的目录即使概念上是 root 的祖先 (如 console/) 也不影响
    root 内部的放行 —— 判定顺序: 先看是否在 root 内 (在 root 内且非凭据
    即放行), 否则逐个比对 extra_denied, 最后按越界拒绝。
    """

    def __init__(self, plugin_id: str, root: Any,
                 extra_denied: Iterable[Any] = ()):
        self.plugin_id = str(plugin_id)
        self.root = Path(root).resolve()
        self.extra_denied: List[Path] = []
        for d in extra_denied:
            if d is None:
                continue
            try:
                self.extra_denied.append(Path(d).resolve())
            except (TypeError, ValueError, OSError):
                continue
        self._active = False
        self._saved: List[Tuple[Any, str, Any]] = []
        self._tls = threading.local()

    # ------------------------------------------------------------ 策略
    def _resolve(self, p: Any) -> Optional[Path]:
        if isinstance(p, int):          # fd
            return None
        prev = getattr(self._tls, "in_check", False)
        self._tls.in_check = True
        try:
            return Path(p).resolve()
        except (TypeError, ValueError, OSError):
            return None
        finally:
            self._tls.in_check = prev

    def check(self, p: Any) -> Optional[Path]:
        """返回允许使用的真实路径; 越界抛 SandboxViolation。fd/非路径返回 None。"""
        r = self._resolve(p)
        if r is None:
            return None
        under_root = r == self.root or self.root in r.parents
        if under_root:
            if is_cred_path(r):
                raise SandboxViolation(
                    "插件 %s 禁止访问凭据文件: %s" % (self.plugin_id, r))
            return r
        for d in self.extra_denied:
            if r == d or d in r.parents:
                raise SandboxViolation(
                    "插件 %s 禁止访问受保护路径: %s" % (self.plugin_id, r))
        raise SandboxViolation(
            "插件 %s 路径越界 (仅允许 %s): %s" % (self.plugin_id, self.root, r))

    # ------------------------------------------------------------ 补丁
    def _wrap1(self, owner: Any, name: str) -> None:
        # 单路径参数函数
        orig = getattr(owner, name)
        check = self.check
        tls = self._tls

        def wrapper(p, *a, **k):
            if getattr(tls, "in_check", False):
                return orig(p, *a, **k)
            rp = check(p)
            return orig(rp if rp is not None else p, *a, **k)
        wrapper.__name__ = name
        wrapper.__wrapped__ = orig
        self._saved.append((owner, name, orig))
        setattr(owner, name, wrapper)

    def _wrap2(self, owner: Any, name: str) -> None:
        # src/dst 双路径函数
        orig = getattr(owner, name)
        check = self.check
        tls = self._tls

        def wrapper(src, dst, *a, **k):
            if getattr(tls, "in_check", False):
                return orig(src, dst, *a, **k)
            rs, rd = check(src), check(dst)
            return orig(rs if rs is not None else src,
                        rd if rd is not None else dst, *a, **k)
        wrapper.__name__ = name
        wrapper.__wrapped__ = orig
        self._saved.append((owner, name, orig))
        setattr(owner, name, wrapper)

    def install(self) -> None:
        if self._active:
            return
        self._active = True
        self._wrap1(builtins, "open")
        self._wrap1(io, "open")
        for n in ("remove", "unlink", "mkdir", "makedirs", "rmdir", "listdir",
                  "scandir", "walk", "stat", "lstat", "truncate", "chmod"):
            if hasattr(os, n):
                self._wrap1(os, n)
        for n in ("rename", "replace", "symlink"):
            if hasattr(os, n):
                self._wrap2(os, n)
        for n in ("rmtree", "copy", "copy2", "copytree", "move"):
            if hasattr(shutil, n):
                if n == "rmtree":
                    self._wrap1(shutil, n)
                else:
                    self._wrap2(shutil, n)

        def _deny(*a, **k):  # 子进程一律拒绝
            raise SandboxViolation("插件 %s 禁止启动子进程" % self.plugin_id)
        for n in ("Popen", "run", "call", "check_call", "check_output"):
            if hasattr(subprocess, n):
                self._saved.append((subprocess, n, getattr(subprocess, n)))
                setattr(subprocess, n, _deny)
        self._saved.append((os, "system", os.system))
        os.system = _deny

    def uninstall(self) -> None:
        if not self._active:
            return
        for owner, name, orig in reversed(self._saved):
            try:
                setattr(owner, name, orig)
            except Exception:
                pass
        self._saved.clear()
        self._active = False

    def __enter__(self) -> "PluginFSSandbox":
        self.install()
        return self

    def __exit__(self, *exc) -> bool:
        self.uninstall()
        return False
