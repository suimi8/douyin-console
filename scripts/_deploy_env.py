# -*- coding: utf-8 -*-
"""部署 / 运维脚本共用的连接配置。

远程凭据一律从环境变量读取, 不再硬编码进仓库:

    DY_DEPLOY_HOST      生产机地址 (必填)
    DY_DEPLOY_PORT      SSH 端口 (默认 22)
    DY_DEPLOY_USER      SSH 用户 (默认 root)
    DY_DEPLOY_PASS      SSH 密码 (与 DY_DEPLOY_KEY 二选一)
    DY_DEPLOY_KEY       私钥文件路径 (设置后优先于密码)
    DY_DEPLOY_HOSTKEY   附加 known_hosts 路径 (默认加载系统 known_hosts 并严格校验主机密钥)
    DY_DEPLOY_INSECURE_HOSTKEY
                        设为 1 时显式降级为 AutoAddPolicy (仅限临时排障, 存在 MITM 风险)
    DY_DEPLOY_API_PORT  生产站点端口 (默认 1635, 仅用于拼 base_url)
    DY_DEPLOY_URL       生产站点 base url, 显式设置时优先于上面两项

缺失必需项直接退出, 不做静默默认 —— 凭据不该躺在源码里, 更不该有
一个"忘了改还能跑"的默认密码。

用法示例:

    set DY_DEPLOY_HOST=1.2.3.4
    set DY_DEPLOY_PASS=xxxx
    python scripts/deploy_to_server.py
"""
from __future__ import annotations

import os
import sys

__all__ = [
    "host", "port", "user", "password", "key_filename",
    "base_url", "ssh_client", "require_env",
]


def require_env(name: str) -> str:
    v = (os.environ.get(name) or "").strip()
    if not v:
        sys.stderr.write(
            "[deploy] 缺少环境变量 %s。\n"
            "         请先设置再运行, 例如:\n"
            "           set %s=<值>          (cmd)\n"
            "           $env:%s='<值>'       (PowerShell)\n"
            % (name, name, name)
        )
        raise SystemExit(2)
    return v


def _opt(name: str, default: str = "") -> str:
    return (os.environ.get(name) or "").strip() or default


def host() -> str:
    return require_env("DY_DEPLOY_HOST")


def port() -> int:
    return int(_opt("DY_DEPLOY_PORT", "22"))


def user() -> str:
    return _opt("DY_DEPLOY_USER", "root")


def password() -> str:
    return _opt("DY_DEPLOY_PASS")


def key_filename() -> str:
    return _opt("DY_DEPLOY_KEY")


def base_url() -> str:
    """生产站点 base url (供 verify / capture 类脚本使用)。"""
    explicit = _opt("DY_DEPLOY_URL")
    if explicit:
        return explicit.rstrip("/")
    api_port = _opt("DY_DEPLOY_API_PORT", "1635")
    return "http://%s:%s" % (host(), api_port)


def ssh_client(hostname: str | None = None, timeout: int = 15, **kwargs):
    """建一个已连接的 paramiko.SSHClient。

    主机密钥策略 (默认 fail-closed, 防中间人攻击):
      * 默认加载系统 known_hosts (load_system_host_keys), 设置了
        DY_DEPLOY_HOSTKEY 时追加加载该 known_hosts 文件, 并始终使用
        paramiko.RejectPolicy() 严格校验, 未知或变更的主机密钥直接拒绝;
      * 仅当显式设置 DY_DEPLOY_INSECURE_HOSTKEY=1 时才降级为
        AutoAddPolicy(), 并打印显式严重安全告警。
    """
    import paramiko

    h = hostname or host()
    ssh = paramiko.SSHClient()
    ssh.load_system_host_keys()
    hostkey_path = _opt("DY_DEPLOY_HOSTKEY")
    if hostkey_path:
        ssh.load_host_keys(hostkey_path)

    if _opt("DY_DEPLOY_INSECURE_HOSTKEY") == "1":
        ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        sys.stderr.write(
            "[deploy] !!! 严重安全警告: 已显式设置 DY_DEPLOY_INSECURE_HOSTKEY=1, "
            "SSH 主机密钥校验已降级为 AutoAddPolicy (存在中间人 MITM 攻击风险)!"
            " 请尽快将主机指纹加入 known_hosts 或设置 DY_DEPLOY_HOSTKEY 并取消该变量。\n"
        )
    else:
        ssh.set_missing_host_key_policy(paramiko.RejectPolicy())

    kwargs.setdefault("port", port())
    kwargs.setdefault("username", user())
    kwargs.setdefault("timeout", timeout)
    key = key_filename()
    if key:
        kwargs.setdefault("key_filename", key)
    else:
        pwd = password()
        if not pwd:
            sys.stderr.write(
                "[deploy] 缺少 DY_DEPLOY_PASS 或 DY_DEPLOY_KEY, 无法连接。\n"
            )
            raise SystemExit(2)
        kwargs.setdefault("password", pwd)

    ssh.connect(h, **kwargs)
    return ssh
