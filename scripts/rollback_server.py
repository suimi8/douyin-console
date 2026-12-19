# -*- coding: utf-8 -*-
"""远程生产环境独立一键回滚脚本 (复用 _deploy_env 环境变量与严格主机指纹校验)。

特性:
  * 零硬编码凭据: 连接参数读取 DY_DEPLOY_HOST / DY_DEPLOY_PORT / DY_DEPLOY_USER /
    DY_DEPLOY_KEY (或 DY_DEPLOY_PASS) / DY_DEPLOY_HOSTKEY, 默认强制 RejectPolicy。
  * --list: 列出远端 /opt/douyin-console.bak.* 可用备份快照。
  * --target <dir_or_stamp>: 指定备份目录或时间戳后缀 (未指定时默认选最新 .bak.*)。
  * --dry-run: 仅校验目标快照并打印预演回滚命令序列, 不停止服务、不改动目录。
  * 运行态数据保护: 回滚代码与 venv 时, 自动保留现网 /opt/douyin-console/console/data
    (SQLite 数据库、主密钥与托管账号凭据), 绝不用历史备份中的旧 data 覆盖现网数据。
"""
from __future__ import annotations

import argparse
import os
import re
import shlex
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _deploy_env import host, ssh_client

REMOTE_DIR = "/opt/douyin-console"
BACKUP_PREFIX = f"{REMOTE_DIR}.bak."
SERVICE_NAME = "douyin-console"
SERVICE_PORT = 1635
SERVICE_USER = "douyin"
SERVICE_GROUP = "douyin"
_SAFE_BAK_RE = re.compile(r"^/opt/douyin-console\.bak\.[A-Za-z0-9._-]+$")


def normalize_target(raw: str) -> str:
    """将用户传入的完整路径、目录名或时间戳统一规范化为安全备份路径。"""
    val = (raw or "").strip().rstrip("/")
    if not val or ".." in val:
        raise ValueError(f"非法的备份目标参数: {raw!r}")
    if val.startswith(BACKUP_PREFIX):
        candidate = val
    elif val.startswith("douyin-console.bak."):
        candidate = f"/opt/{val}"
    else:
        candidate = f"{BACKUP_PREFIX}{val.lstrip('.')}"
    if not _SAFE_BAK_RE.match(candidate):
        raise ValueError(f"备份路径不符合安全命名规范 ({BACKUP_PREFIX}<stamp>): {candidate!r}")
    return candidate


def _exec(ssh, cmd: str, desc: str = "") -> tuple[int, str, str]:
    if desc:
        print(f"[*] {desc}")
    print(f"    RUN: {cmd}")
    _, stdout, stderr = ssh.exec_command(cmd)
    out = stdout.read().decode("utf-8", errors="replace")
    err = stderr.read().decode("utf-8", errors="replace")
    status = stdout.channel.recv_exit_status()
    for line in out.strip().splitlines()[-10:]:
        print(f"    [STDOUT] {line}")
    for line in err.strip().splitlines()[-5:]:
        print(f"    [STDERR] {line}")
    return status, out, err


def list_remote_backups(ssh) -> list[str]:
    _, out, _ = _exec(ssh, f"ls -1d {BACKUP_PREFIX}* 2>/dev/null | sort -r", "查询远端可用备份快照")
    return [line.strip() for line in out.splitlines() if _SAFE_BAK_RE.match(line.strip())]


def build_rollback_commands(target_bak: str, stamp: str) -> list[tuple[str, str]]:
    """生成保护现网 console/data 的原子回滚命令序列 (仅回滚代码与 venv)。"""
    q_remote = shlex.quote(REMOTE_DIR)
    q_target = shlex.quote(target_bak)
    q_stage = shlex.quote(f"{REMOTE_DIR}.stage.{stamp}")
    q_prev = shlex.quote(f"{REMOTE_DIR}.bad.{stamp}")
    q_live_data = shlex.quote(f"{REMOTE_DIR}/console/data")
    q_stage_data = shlex.quote(f"{REMOTE_DIR}.stage.{stamp}/console/data")
    return [
        ("准备目标快照暂存副本 (不破坏原 .bak 快照)", f"rm -rf {q_stage} && cp -a {q_target} {q_stage}"),
        ("优雅停止服务以刷盘 SQLite WAL", f"systemctl stop {SERVICE_NAME} 2>/dev/null || true"),
        (
            "保留现网运行态 console/data 并原子切换目录",
            f"if [ -d {q_live_data} ] && [ -n \"$(ls -A {q_live_data} 2>/dev/null | grep -v '^\\.gitkeep$')\" ]; then "
            f"rm -rf {q_stage_data} && cp -a {q_live_data} {q_stage_data}; fi && "
            f"rm -rf {q_prev} && if [ -d {q_remote} ]; then mv {q_remote} {q_prev}; fi && mv {q_stage} {q_remote}",
        ),
        (
            "恢复目录属主与 console/data 0700 最小权限",
            f"mkdir -p {q_remote}/console/data {q_remote}/out {q_remote}/console/plugins/installed "
            f"{q_remote}/console/plugins/market/imported {q_remote}/recordings && "
            f"if id -u {SERVICE_USER} >/dev/null 2>&1; then chown -R {SERVICE_USER}:{SERVICE_GROUP} {q_remote}; fi && "
            f"chmod 700 {q_remote}/console/data",
        ),
        ("重启服务并校验本地 /api/health 探针", f"systemctl restart {SERVICE_NAME} && sleep 3 && curl -s -f http://127.0.0.1:{SERVICE_PORT}/api/health"),
    ]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Rollback remote Douyin Console while preserving live console/data")
    parser.add_argument("--list", action="store_true", help="列出远端 /opt/douyin-console.bak.* 可用备份快照")
    parser.add_argument("--target", metavar="BACKUP_OR_STAMP", help="指定目标备份路径或时间戳后缀 (默认选最新 .bak.*)")
    parser.add_argument("--dry-run", action="store_true", help="仅校验快照并预演回滚命令, 不实际停服或切换目录")
    args = parser.parse_args(argv)
    desired = normalize_target(args.target) if args.target else None

    print(f"[*] Connecting to {host()} via SSH...")
    ssh = ssh_client(timeout=30)
    try:
        backups = list_remote_backups(ssh)
        if args.list:
            print(f"[+] 远端共有 {len(backups)} 份备份快照:" if backups else "[!] 远端暂无可用 .bak.* 备份快照。")
            for idx, b in enumerate(backups, 1):
                print(f"  [{idx}] {b}" + ("  (latest)" if idx == 1 else ""))
            return 0
        target_bak = desired or (backups[0] if backups else "")
        if not target_bak or target_bak not in backups:
            sys.stderr.write(f"[FATAL] 未找到可用备份快照: {target_bak or '<none>'}; 请先用 --list 查看。\n")
            return 1
        plan = build_rollback_commands(target_bak, time.strftime("%Y%m%d-%H%M%S"))
        if args.dry_run:
            print(f"[DRY-RUN] 目标快照: {target_bak} (现网 {REMOTE_DIR}/console/data 将被完整保留)")
            for step_no, (desc, cmd) in enumerate(plan, 1):
                print(f"  Step {step_no} ({desc}):\n    {cmd}")
            return 0
        for desc, cmd in plan:
            code, _, err = _exec(ssh, cmd, desc)
            if code != 0:
                sys.stderr.write(f"[FATAL] 回滚步骤失败 ({desc}, exit {code}): {err.strip()[-300:]}\n")
                return 1
        print(f"[+] 已成功回滚至 {target_bak} (现网 console/data 已保留)!")
        return 0
    finally:
        ssh.close()


if __name__ == "__main__":
    raise SystemExit(main())
