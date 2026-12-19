"""控制台业务表和用户表共用的 SQLite 路径。"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Optional

_DEFAULT_DB = Path(__file__).resolve().parent / "data" / "console.db"


def console_db_path(path: Optional[str] = None) -> Path:
    """显式路径优先；在打开数据库时读取环境，兼容相对文件名。"""
    return Path(path or os.environ.get("DY_CONSOLE_DB") or _DEFAULT_DB)
