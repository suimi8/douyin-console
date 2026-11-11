# -*- coding: utf-8 -*-
"""重置控制台默认管理员 admin 的密码为 admin123456。"""
import os as _os
import sys as _sys

_sys.path.insert(0, _os.path.dirname(os.path.abspath(__file__)))
from _deploy_env import ssh_client

ssh = ssh_client()
cmd = """cd /opt/douyin-console && /opt/douyin-console/venv/bin/python3 -c "
import sqlite3
from console.user_auth import hash_password
conn = sqlite3.connect('/opt/douyin-console/console/data/console.db')
cur = conn.cursor()
pwd_hash = hash_password('admin123456')
cur.execute('UPDATE users SET password_hash = ?, status = ? WHERE username = ?', (pwd_hash, 'active', 'admin'))
conn.commit()
print('Reset admin password to admin123456, rows affected:', cur.rowcount)
" """

stdin, stdout, stderr = ssh.exec_command(cmd)
print("STDOUT:")
print(stdout.read().decode())
print("STDERR:")
print(stderr.read().decode())
ssh.close()
