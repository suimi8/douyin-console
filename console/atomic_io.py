# -*- coding: utf-8 -*-
"""原子落盘工具（同目录临时文件 + fsync + os.replace）。

用于敏感凭据、状态快照、批处理审计日志等持久化写入，避免进程崩溃或断电造成
文件写半截损坏。
"""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any, Union


def atomic_write_bytes(path: Union[str, Path], data: bytes) -> Path:
    """将字节串原子写入目标路径（同目录临时文件 + flush + fsync + replace）。"""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as fp:
            fp.write(data)
            fp.flush()
            try:
                os.fsync(fp.fileno())
            except OSError:
                pass
        os.replace(str(tmp_path), str(target))
        return target
    except BaseException:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass
        raise


def atomic_write_text(path: Union[str, Path], text: str, *, encoding: str = "utf-8") -> Path:
    return atomic_write_bytes(path, str(text).encode(encoding))


def atomic_write_json(
    path: Union[str, Path],
    obj: Any,
    *,
    indent: int = 2,
    ensure_ascii: bool = False,
) -> Path:
    payload = json.dumps(obj, ensure_ascii=ensure_ascii, indent=indent)
    return atomic_write_text(path, payload + "\n", encoding="utf-8")
