# -*- coding: utf-8 -*-
"""重置控制台默认管理员 admin 的密码。

支持本地模式与远程 SSH 模式：
  1. 本地重置 (操作本地 console/data/console.db)：
     python scripts/reset_admin_pwd.py --local
     python scripts/reset_admin_pwd.py --local --password <新密码>
  2. 远程 SSH 重置 (操作远程服务器 /opt/douyin-console/console/data/console.db)：
     python scripts/reset_admin_pwd.py
     python scripts/reset_admin_pwd.py --password <新密码>

省略密码参数时会在交互终端通过 getpass 安全提示输入，不再静默重置为弱默认密码。
"""
import argparse
import getpass
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# 静态远端 Python 脚本 (严禁包含单引号，确保单引号包裹的 shell 命令零变量插值、零命令注入)
_REMOTE_RESET_SCRIPT = (
    "import sqlite3, sys\n"
    "from console.user_auth import hash_password, init_user_db\n"
    "new_pwd = sys.stdin.read().strip()\n"
    "if not new_pwd:\n"
    '    sys.stderr.write("[-] 未收到有效新密码\\n")\n'
    "    sys.exit(2)\n"
    "init_user_db()\n"
    'conn = sqlite3.connect("/opt/douyin-console/console/data/console.db")\n'
    "try:\n"
    "    cur = conn.cursor()\n"
    "    pwd_hash = hash_password(new_pwd)\n"
    "    cur.execute(\n"
    '        "UPDATE users SET password_hash = ?, status = ?, token_epoch = token_epoch + 1 WHERE username = ?",\n'
    '        (pwd_hash, "active", "admin"),\n'
    "    )\n"
    "    conn.commit()\n"
    "    if cur.rowcount > 0:\n"
    '        print("[+] 密码已重置 (受影响行数: %d)" % cur.rowcount)\n'
    "    else:\n"
    '        print("[!] 未找到 username = admin 用户，请确认数据库状态。")\n'
    "finally:\n"
    "    conn.close()\n"
)

assert "'" not in _REMOTE_RESET_SCRIPT, "Remote reset script must not contain single quotes"

_REMOTE_RESET_CMD = (
    "cd /opt/douyin-console && "
    "/opt/douyin-console/venv/bin/python3 -c '" + _REMOTE_RESET_SCRIPT + "'"
)


def _validate_password(raw_password: str) -> str:
    if "\n" in raw_password or "\r" in raw_password:
        print("[-] 新密码不能包含换行符。", file=sys.stderr)
        sys.exit(2)
    pwd = raw_password.strip()
    if len(pwd) < 6:
        print("[-] 新密码长度不能少于 6 位。", file=sys.stderr)
        sys.exit(2)
    return pwd


def _resolve_password(args: argparse.Namespace, parser: argparse.ArgumentParser) -> str:
    if args.password is not None and args.password_opt is not None:
        parser.error("请勿同时提供位置参数密码与 --password")
    provided = args.password_opt if args.password_opt is not None else args.password
    if provided is not None:
        return _validate_password(provided)

    if not sys.stdin.isatty():
        print(
            "[-] 未提供新密码；请在交互终端运行，或显式通过位置参数 / --password 指定新密码。",
            file=sys.stderr,
        )
        sys.exit(2)

    pwd1 = getpass.getpass("请输入新的 admin 密码 (至少 6 位): ")
    pwd2 = getpass.getpass("请再次输入新密码确认: ")
    if pwd1 != pwd2:
        print("[-] 两次输入的密码不一致。", file=sys.stderr)
        sys.exit(1)
    return _validate_password(pwd1)


def reset_local(new_password: str):
    db_path = ROOT / "console" / "data" / "console.db"
    if not db_path.exists():
        print(f"[!] 本地数据库不存在: {db_path}，启动服务后将自动创建并初始化 admin 账号。")
        return
    sys.path.insert(0, str(ROOT))
    conn = None
    try:
        from console.user_auth import hash_password, init_user_db
        import sqlite3
        init_user_db()
        conn = sqlite3.connect(str(db_path))
        cur = conn.cursor()
        pwd_hash = hash_password(new_password)
        cur.execute(
            "UPDATE users SET password_hash = ?, status = ?, token_epoch = token_epoch + 1 WHERE username = ?",
            (pwd_hash, "active", "admin"),
        )
        conn.commit()
        if cur.rowcount > 0:
            print(f"[+] 密码已重置 (受影响行数: {cur.rowcount})")
        else:
            print("[!] 未找到 username = 'admin' 用户，请确认数据库状态。")
    except Exception as e:
        print(f"[-] 本地重置失败: {e}", file=sys.stderr)
        sys.exit(1)
    finally:
        if conn is not None:
            conn.close()


def reset_remote(new_password: str):
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from _deploy_env import ssh_client

    print("[*] 正在通过 SSH 连接远程服务器重置 admin 密码...")
    ssh = ssh_client()
    try:
        stdin, stdout, stderr = ssh.exec_command(_REMOTE_RESET_CMD)
        stdin.write(new_password + "\n")
        stdin.flush()
        stdin.channel.shutdown_write()
        out = stdout.read().decode("utf-8", errors="replace")
        err = stderr.read().decode("utf-8", errors="replace")
        status = stdout.channel.recv_exit_status()
        if out.strip():
            print(out.strip())
        if err.strip():
            print(f"STDERR:\n{err.strip()}", file=sys.stderr)
        if status != 0:
            sys.exit(status)
    finally:
        ssh.close()


def main():
    parser = argparse.ArgumentParser(description="重置控制台默认管理员 admin 密码")
    parser.add_argument(
        "password",
        nargs="?",
        default=None,
        help="新密码 (省略时通过终端安全交互输入)",
    )
    parser.add_argument(
        "--password",
        dest="password_opt",
        default=None,
        help="新密码 (具名参数，与位置参数二选一)",
    )
    parser.add_argument("--local", action="store_true", help="强制在本地环境重置数据库")
    args = parser.parse_args()

    new_password = _resolve_password(args, parser)

    # 如果指定了 --local 或者没有设置 DY_DEPLOY_HOST 环境变量，则走本地重置
    if args.local or not os.environ.get("DY_DEPLOY_HOST"):
        reset_local(new_password)
    else:
        reset_remote(new_password)


if __name__ == "__main__":
    main()
