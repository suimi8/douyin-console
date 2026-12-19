# -*- coding: utf-8 -*-
"""离线回归：校验依赖补齐、全局测试数据库隔离、仓库卫生与前端测试门禁。"""
from __future__ import annotations

import json
import os
from pathlib import Path

from console.db_paths import console_db_path

_ROOT = Path(__file__).resolve().parents[1]


def test_requirements_include_pydantic_settings():
    for name in ("requirements-server.txt", "requirements.txt"):
        text = (_ROOT / name).read_text(encoding="utf-8")
        lines = [
            ln.strip().lower()
            for ln in text.splitlines()
            if ln.strip() and not ln.strip().startswith("#")
        ]
        assert any(ln.startswith("pydantic-settings") for ln in lines), (
            f"{name} 缺少 pydantic-settings"
        )


def test_conftest_isolates_default_db_outside_prod_data():
    env_db = os.environ.get("DY_CONSOLE_DB", "")
    assert env_db, "conftest.py 应默认设置 DY_CONSOLE_DB 进行测试库隔离"
    resolved = console_db_path().resolve()
    prod_data = (_ROOT / "console" / "data").resolve()
    assert prod_data not in resolved.parents, f"测试默认数据库落入生产目录: {resolved}"
    assert resolved != (_ROOT / "console.db").resolve(), "测试默认数据库不得落入仓库根目录"


def test_gitignore_and_web_test_gate():
    ignore_lines = {
        ln.strip()
        for ln in (_ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
        if ln.strip() and not ln.strip().startswith("#")
    }
    assert "/*.db" in ignore_lines, ".gitignore 应屏蔽仓库根目录 *.db"
    assert "/tests/*" not in ignore_lines, ".gitignore 不应全量屏蔽 tests/"

    pkg = json.loads((_ROOT / "web" / "package.json").read_text(encoding="utf-8"))
    test_script = pkg.get("scripts", {}).get("test", "")
    assert "check-step-flows.mjs" in test_script, (
        "web/package.json test 脚本应包含 check-step-flows.mjs"
    )
