# -*- coding: utf-8 -*-
"""console/plugins/sandbox.py 单测: 路径限制 / 凭据拦截 / 子进程拒绝 / 卸载恢复。"""
import os
import subprocess
from pathlib import Path

import pytest

from console.plugins.sandbox import PluginFSSandbox, SandboxViolation


def _make(tmp_path: Path):
    root = tmp_path / "installed" / "demo"
    (root / "data").mkdir(parents=True)
    data_dir = tmp_path / "console" / "data"
    data_dir.mkdir(parents=True)
    (data_dir / "accounts.json").write_text("{}", encoding="utf-8")
    sb = PluginFSSandbox("demo", root, extra_denied=[data_dir, tmp_path / "console"])
    return sb, root, data_dir


def test_in_root_allowed(tmp_path):
    sb, root, _ = _make(tmp_path)
    with sb:
        (root / "data" / "ok.txt").write_text("x", encoding="utf-8")
        assert (root / "data" / "ok.txt").read_text(encoding="utf-8") == "x"


def test_outside_denied(tmp_path):
    sb, root, _ = _make(tmp_path)
    with sb:
        with pytest.raises(SandboxViolation):
            open(tmp_path / "outside.txt", "w").close()
        with pytest.raises(SandboxViolation):
            os.listdir(tmp_path)


def test_cred_dir_denied(tmp_path):
    sb, root, data_dir = _make(tmp_path)
    with sb:
        with pytest.raises(SandboxViolation):
            os.listdir(data_dir)


def test_cred_name_denied_even_in_root(tmp_path):
    sb, root, _ = _make(tmp_path)
    with sb:
        with pytest.raises(SandboxViolation):
            open(root / "accounts.json", "w").close()


def test_subprocess_denied(tmp_path):
    sb, root, _ = _make(tmp_path)
    with sb:
        with pytest.raises(SandboxViolation):
            subprocess.run(["cmd", "/c", "exit", "0"])
        with pytest.raises(SandboxViolation):
            os.system("exit 0")


def test_uninstall_restores(tmp_path):
    sb, root, _ = _make(tmp_path)
    orig_open = open
    orig_run = subprocess.run
    with sb:
        pass
    assert open is orig_open
    assert subprocess.run is orig_run
    (tmp_path / "outside.txt").write_text("y", encoding="utf-8")  # 卸载后恢复
