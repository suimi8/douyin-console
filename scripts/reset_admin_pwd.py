# -*- coding: utf-8 -*-
"""重置控制台默认管理员 admin 的密码。

支持本地模式与远程 SSH 模式：
  1. 本地重置 (操作本地 console/data/console.db)：
     python scripts/reset_admin_pwd.py [新密码, 默认 admin123456] --local
  2. 远程 SSH 重置 (操作远程服务器 /opt/douyin-console/console/data/console.db)：
     python scripts/reset_admin_pwd.py [新密码, 默认 admin123456]
"""
import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

def reset_local(new_password: str):
    db_path = ROOT / "console" / "data" / "console.db"
    if not db_path.exists():
        print(f"[!] 本地数据库不存在: {db_path}，启动服务后将自动创建并初始化 admin 账号。")
        return
    sys.path.insert(0, str(ROOT))
    try:
        from console.user_auth import hash_password, init_user_db
        import sqlite3
        init_user_db()
        conn = sqlite3.connect(str(db_path))
        cur = conn.cursor()
        pwd_hash = hash_password(new_password)
        cur.execute(
            "UPDATE users SET password_hash = ?, status = ?, token_epoch = token_epoch + 1 WHERE username = ?",
            (pwd_hash, "active", "admin")
        )
        conn.commit()
        if cur.rowcount > 0:
            print(f"[+] 成功将本地 admin 密码重置为: {new_password} (受影响行数: {cur.rowcount})")
        else:
            print("[!] 未找到 username = 'admin' 用户，请确认数据库状态。")
        conn.close()
    except Exception as e:
        print(f"[-] 本地重置失败: {e}")
        sys.exit(1)

def reset_remote(new_password: str):
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from _deploy_env import ssh_client
    print("[*] 正在通过 SSH 连接远程服务器重置 admin 密码...")
    ssh = ssh_client()
    safe_pwd = new_password.replace("'", "'\\''")
    cmd = f"""cd /opt/douyin-console && /opt/douyin-console/venv/bin/python3 -c "
import sqlite3
from console.user_auth import hash_password, init_user_db
init_user_db()
conn = sqlite3.connect('/opt/douyin-console/console/data/console.db')
cur = conn.cursor()
pwd_hash = hash_password('{safe_pwd}')
cur.execute('UPDATE users SET password_hash = ?, status = ?, token_epoch = token_epoch + 1 WHERE username = ?', (pwd_hash, 'active', 'admin'))
conn.commit()
print('Reset remote admin password to {safe_pwd}, rows affected:', cur.rowcount)
conn.close()
" """
    stdin, stdout, stderr = ssh.exec_command(cmd)
    out = stdout.read().decode("utf-8")
    err = stderr.read().decode("utf-8")
    if out.strip():
        print(out.strip())
    if err.strip():
        print(f"STDERR:\n{err.strip()}", file=sys.stderr)
    ssh.close()

def main():
    parser = argparse.ArgumentParser(description="重置控制台默认管理员 admin 密码")
    parser.add_argument("password", nargs="?", default="admin123456", help="新密码 (默认: admin123456)")
    parser.add_argument("--local", action="store_true", help="强制在本地环境重置数据库")
    args = parser.parse_args()

    # 如果指定了 --local 或者没有设置 DY_DEPLOY_HOST 环境变量，则走本地重置
    if args.local or not os.environ.get("DY_DEPLOY_HOST"):
        reset_local(args.password)
    else:
        reset_remote(args.password)

if __name__ == "__main__":
    main()
