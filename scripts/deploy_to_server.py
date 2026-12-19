# -*- coding: utf-8 -*-
import argparse
import os
import shlex
import sys
import tarfile
import time
from pathlib import Path
from typing import Optional

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _deploy_env import host, port, user, ssh_client

ROOT = Path(__file__).resolve().parent.parent

REMOTE_DIR = "/opt/douyin-console"
SERVICE_PORT = 1635
SERVICE_USER = "douyin"
SERVICE_GROUP = "douyin"

# 部署前备份现网目录 (REMOTE_DIR.bak.<时间戳>), 只保留最近 KEEP_BACKUPS 份。
BACKUP_KEEP = 3

EXCLUDE_DIRS = {
    "__pycache__", ".git", "venv", ".venv", "archive", "out", "_work", "node_modules",
    ".pytest_cache", ".ruff_cache", ".trae", ".codeartsdoer", ".workbuddy", ".arts",
    ".security", ".screenshots", "dist",
}

EXCLUDE_EXTS = {
    ".pyc", ".pyo", ".pyd", ".db", ".db-shm", ".db-wal",
    ".sqlite3", ".sqlite3-shm", ".sqlite3-wal", ".log", ".tmp",
    ".key", ".pem", ".token",
}

# 运行态敏感目录: 整目录排除。
# 这里装的是账号凭据 (accounts.json + master.key)、客户端私钥 (tg_key.pem)、
# 登录态 (mstoken.json / protocol_profile.json) 与数据库 (console.db /
# im_send.db / im_ws_frames.sqlite3)。历史上只按文件名排除了其中 4 个,
# 其余会被打进 tar.gz 上传到生产机 —— master.key + accounts.json.bak 组合
# 可离线解密全部账号凭据。
SENSITIVE_DIRS = (
    "console/data/",
)

# scripts/ 仅打包部署与运行期安全脚本白名单, 绝不打包本地未跟踪或含硬编码凭据的脚本
RUNTIME_SAFE_SCRIPTS = frozenset({
    "_deploy_env.py",
    "deploy_to_server.py",
    "rollback_server.py",
    "reset_admin_pwd.py",
    "live_autopush.py",
})

def filter_tar(tarinfo):
    name = tarinfo.name.replace("\\", "/")
    # Always include out/sdksrc for signature runner
    if "out/sdksrc" in name:
        return tarinfo
    # Don't package windows ffmpeg binary
    if "ffmpeg.exe" in name:
        return None
    # Don't package large archive or work dirs
    for ed in EXCLUDE_DIRS:
        if f"/{ed}/" in name or name.endswith(f"/{ed}") or name.startswith(f"{ed}/"):
            return None
    # Don't package database files
    for ext in EXCLUDE_EXTS:
        if name.endswith(ext):
            return None
    if name.endswith("console.lock"):
        return None
    # 排除第三方已安装与本地导入插件目录
    for plugin_runtime_dir in ("console/plugins/installed", "console/plugins/market/imported"):
        if (
            name == plugin_runtime_dir
            or name.startswith(f"{plugin_runtime_dir}/")
            or f"/{plugin_runtime_dir}/" in name
            or name.endswith(f"/{plugin_runtime_dir}")
        ):
            return None
    # scripts/ 仅保留运行期安全白名单
    if name.startswith("scripts/"):
        rel = name[len("scripts/"):]
        if rel and rel not in RUNTIME_SAFE_SCRIPTS:
            return None
    # 敏感运行态目录整目录排除 (保留占位文件 .gitkeep)
    for sd in SENSITIVE_DIRS:
        if (name.startswith(sd) or f"/{sd}" in name) and not name.endswith(".gitkeep"):
            return None
    return tarinfo

def _env_flag_enabled(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in ("1", "true", "yes", "on")


def ensure_frontend_built() -> None:
    """打包前校验前端构建产物是否就绪，防止发出空白前端包。"""
    index_html = ROOT / "console" / "static" / "index.html"
    if not index_html.is_file():
        raise RuntimeError(
            f"缺少前端构建产物: {index_html}\n"
            "请先执行 `npm --prefix web run build` 构建前端静态资源后再重新部署。"
        )


def make_archive(output_path: Path):
    ensure_frontend_built()
    print(f"[*] Packaging project to {output_path}...")
    with tarfile.open(output_path, "w:gz") as tar:
        for item in ["console", "protocol", "scripts", "tools", "out/sdksrc", "requirements-server.txt", "requirements.txt", "Dockerfile", "docker-compose.yml", ".dockerignore", "README.md"]:
            p = ROOT / item
            if p.exists():
                print(f"  + Adding {item}")
                tar.add(str(p), arcname=item, filter=filter_tar)
    size_mb = output_path.stat().st_size / (1024 * 1024)
    print(f"[+] Archive created successfully: {size_mb:.2f} MB")


def deploy(use_existing_tar: Optional[bool] = None, install_chromium: Optional[bool] = None):
    if use_existing_tar is None:
        use_existing_tar = "--use-existing-tar" in sys.argv[1:]
    if install_chromium is None:
        install_chromium = _env_flag_enabled("DY_DEPLOY_INSTALL_CHROMIUM") or (
            "--with-chromium" in sys.argv[1:]
        )

    tar_path = ROOT / "dist" / "douyin-console.tar.gz"
    existing_tar = None
    if use_existing_tar:
        for candidate in (tar_path, ROOT / "out" / "dist" / "douyin-console.tar.gz"):
            if candidate.exists():
                existing_tar = candidate
                break

    if existing_tar is not None:
        tar_path = existing_tar
        print(f"[*] Using existing release archive: {tar_path} ({tar_path.stat().st_size / (1024*1024):.2f} MB)")
    else:
        ensure_frontend_built()
        tar_path.parent.mkdir(parents=True, exist_ok=True)
        make_archive(tar_path)

    print(f"[*] Connecting to {host()} via SSH...")
    ssh = ssh_client(timeout=30)

    def run_cmd(cmd, desc=""):
        if desc:
            print(f"[*] {desc}")
        print(f"    RUN: {cmd}")
        stdin, stdout, stderr = ssh.exec_command(cmd)
        out = stdout.read().decode('utf-8', errors='replace')
        err = stderr.read().decode('utf-8', errors='replace')
        if out.strip():
            for line in out.strip().splitlines()[-10:]:
                print(f"    [STDOUT] {line}")
        if err.strip():
            for line in err.strip().splitlines()[-5:]:
                print(f"    [STDERR] {line}")
        status = stdout.channel.recv_exit_status()
        if status != 0:
            print(f"    [WARN] Command exited with code {status}")
        return status, out, err

    remote_tar: Optional[str] = None
    try:
        mk_status, mk_out, mk_err = run_cmd(
            "tmp=$(mktemp /tmp/douyin-console.XXXXXX.tar.gz) && chmod 600 \"$tmp\" && printf '%s\\n' \"$tmp\"",
            "Creating secure temporary upload file",
        )
        if mk_status != 0 or not mk_out.strip():
            raise RuntimeError(
                f"Failed to create secure remote temp file (exit {mk_status}): {mk_err.strip()}"
            )
        remote_tar = mk_out.strip().splitlines()[-1].strip()
        if (
            not remote_tar.startswith("/tmp/douyin-console.")
            or not remote_tar.endswith(".tar.gz")
            or any(c.isspace() for c in remote_tar)
        ):
            raise RuntimeError(f"Unexpected remote temp path: {remote_tar!r}")

        print(f"[*] Uploading tarball via SFTP to {remote_tar}...")
        sftp = ssh.open_sftp()
        try:
            sftp.put(str(tar_path), remote_tar)
            sftp.chmod(remote_tar, 0o600)
        finally:
            sftp.close()
        print("[+] Upload complete.")

        # --- 部署前备份现网目录 (健康检查失败时用来回滚) ---
        stamp = time.strftime("%Y%m%d-%H%M%S")
        backup_dir = f"{REMOTE_DIR}.bak.{stamp}"
        bad_dir = f"{REMOTE_DIR}.bad.{stamp}"

        def backup_remote():
            """把现网目录整目录 cp -a 一份到 .bak.<时间戳>。返回备份路径, 失败返回 None。

            整目录复制 (含 venv/) 才能保证回滚后服务能直接起来 —— 只回滚代码
            而留着坏版本的依赖, 回滚等于白回滚。
            """
            status, out, _ = run_cmd(
                f"if [ -d {REMOTE_DIR} ]; then rm -rf {backup_dir}; "
                f"if command -v timeout >/dev/null 2>&1; then "
                f"timeout 600 cp -a {REMOTE_DIR} {backup_dir}; "
                f"else cp -a {REMOTE_DIR} {backup_dir}; fi "
                f"&& echo BACKUP_OK; fi",
                "Backing up current deployment")
            if status != 0 or "BACKUP_OK" not in out:
                print("    [WARN] 现网目录备份失败 (可能还没部署过), 本次部署没有回滚点")
                return None
            print(f"    [OK] 备份完成: {backup_dir}")
            return backup_dir

        def prune_backups():
            """只保留最近 BACKUP_KEEP 份备份/坏版本留档。

            目录名里的时间戳是字典序, 直接按名排序即可 (ls -t 在密集部署时
            同一秒内的顺序不保证, 按名更稳)。
            """
            for pattern in (".bak.", ".bad."):
                run_cmd(
                    f"ls -d {REMOTE_DIR}{pattern}* 2>/dev/null | sort -r "
                    f"| tail -n +{BACKUP_KEEP + 1} | xargs -r rm -rf",
                    f"Pruning old {pattern}* (keep latest {BACKUP_KEEP})")

        def rollback(bak):
            """把备份换回 REMOTE_DIR 并保留最新运行态 console/data 后重启服务。"""
            if not bak:
                return False, "没有可用备份, 无法回滚"
            # 停服刷盘后先把坏版本挪到 .bad.<时间戳>, 换回备份后再把最新运行态 console/data 拷回现网。
            status, _, err = run_cmd(
                f"(systemctl stop douyin-console 2>/dev/null || true) "
                f"&& rm -rf {bad_dir} && mv {REMOTE_DIR} {bad_dir} && mv {bak} {REMOTE_DIR} "
                f"&& if [ -d {bad_dir}/console/data ] "
                f"&& [ -n \"$(ls -A {bad_dir}/console/data 2>/dev/null | grep -v '^\\.gitkeep$')\" ]; then "
                f"rm -rf {bad_dir}/console/data.bak_snapshot "
                f"&& ( [ ! -d {REMOTE_DIR}/console/data ] || mv {REMOTE_DIR}/console/data {bad_dir}/console/data.bak_snapshot ) "
                f"&& cp -a {bad_dir}/console/data {REMOTE_DIR}/console/data; fi "
                f"&& mkdir -p {REMOTE_DIR}/console/data {REMOTE_DIR}/out "
                f"{REMOTE_DIR}/console/plugins/installed {REMOTE_DIR}/console/plugins/market/imported "
                f"{REMOTE_DIR}/recordings "
                f"&& if id -u {SERVICE_USER} >/dev/null 2>&1; then "
                f"chown -R {SERVICE_USER}:{SERVICE_GROUP} {REMOTE_DIR}; fi "
                f"&& chmod 700 {REMOTE_DIR}/console/data",
                "Restoring backup (preserving live console/data)")
            if status != 0:
                return False, "换回备份失败: %s" % (err.strip()[-300:] or f"exit {status}")
            rs, _, rerr = run_cmd("systemctl restart douyin-console", "Restarting service after rollback")
            if rs != 0:
                return False, "回滚后重启服务失败: %s" % (rerr.strip()[-300:] or f"exit {rs}")
            return True, f"已换回备份 {bak} (最新 console/data 已保留, 坏版本留档于 {bad_dir})"

        backup = backup_remote()

        run_cmd(
            f"mkdir -p {shlex.quote(REMOTE_DIR)} && tar -xzf {shlex.quote(remote_tar)} -C {shlex.quote(REMOTE_DIR)}",
            "Extracting archive",
        )
        run_cmd(f"rm -f {shlex.quote(remote_tar)}", "Cleaning temporary tar")
        remote_tar = None

        # Ensure system prerequisites on Debian/Ubuntu/RHEL
        run_cmd(
            "if command -v apt-get >/dev/null 2>&1; then "
            "DEBIAN_FRONTEND=noninteractive apt-get update -y && "
            "DEBIAN_FRONTEND=noninteractive apt-get install -y python3-venv python3-pip ffmpeg curl ca-certificates; "
            "elif command -v yum >/dev/null 2>&1; then "
            "yum install -y python3-pip ffmpeg curl ca-certificates; fi",
            "Ensuring system dependencies (python3-venv, ffmpeg, curl)")

        # Ensure Node.js >= 18 runtime (required for Claude/Mistral proxy Sidecar & bdms signature bridge)
        node_install_cmd = (
            'check_node_ge_18() { '
            'command -v node >/dev/null 2>&1 || return 1; '
            'major=$(node -v 2>/dev/null | tr -d v | cut -d. -f1); '
            'case "$major" in ""|*[!0-9]*) return 1;; esac; '
            '[ "$major" -ge 18 ]; '
            '}; '
            'if check_node_ge_18; then '
            'echo "NODE_OK $(node -v)"; '
            'else '
            'echo "Node.js missing or < 18 (current: $(node -v 2>/dev/null || echo none)), installing..."; '
            'if command -v apt-get >/dev/null 2>&1; then '
            '(curl -fsSL https://deb.nodesource.com/setup_22.x | bash - && '
            'DEBIAN_FRONTEND=noninteractive apt-get install -y nodejs) || '
            '(DEBIAN_FRONTEND=noninteractive apt-get update -y && '
            'DEBIAN_FRONTEND=noninteractive apt-get install -y nodejs npm); '
            'elif command -v dnf >/dev/null 2>&1; then '
            '(curl -fsSL https://rpm.nodesource.com/setup_22.x | bash - && dnf install -y nodejs) || '
            'dnf install -y nodejs; '
            'elif command -v yum >/dev/null 2>&1; then '
            '(curl -fsSL https://rpm.nodesource.com/setup_22.x | bash - && yum install -y nodejs) || '
            'yum install -y nodejs; '
            'fi; '
            'check_node_ge_18 && echo "NODE_INSTALLED $(node -v)"; '
            'fi'
        )
        node_status, _, node_err = run_cmd(node_install_cmd, "Ensuring Node.js >= 18 runtime")
        if node_status != 0:
            sys.stderr.write(
                "[ERROR] 远程服务器 Node.js (>= 18) 自动安装/校验失败 (exit %s): %s\n"
                "        Claude/Mistral 反代 Sidecar 与 bdms 签名桥依赖 Node.js >= 18，请尽快登录服务器手动安装：\n"
                "        curl -fsSL https://deb.nodesource.com/setup_22.x | bash - && apt-get install -y nodejs\n"
                % (node_status, node_err.strip()[-300:] or "未检测到可用 Node.js >= 18")
            )

        # Setup Python venv
        run_cmd(f"rm -rf {REMOTE_DIR}/venv && python3 -m venv {REMOTE_DIR}/venv", "Creating Python virtualenv")
        run_cmd(f"{REMOTE_DIR}/venv/bin/pip install --upgrade pip", "Upgrading pip")
        run_cmd(f"{REMOTE_DIR}/venv/bin/pip install -r {REMOTE_DIR}/requirements-server.txt", "Installing dependencies")

        # Optional Playwright + Chromium runtime (enabled via --with-chromium or DY_DEPLOY_INSTALL_CHROMIUM=1)
        if install_chromium:
            pw_status, _, pw_err = run_cmd(
                f'{REMOTE_DIR}/venv/bin/pip install "playwright>=1.48,<2" && '
                f"mkdir -p /ms-playwright && "
                f"DEBIAN_FRONTEND=noninteractive PLAYWRIGHT_BROWSERS_PATH=/ms-playwright "
                f"{REMOTE_DIR}/venv/bin/playwright install --with-deps chromium && "
                f"chmod -R a+rX /ms-playwright",
                "Installing Playwright and Chromium browser runtime",
            )
            if pw_status != 0:
                sys.stderr.write(
                    "[ERROR] Playwright / Chromium 安装失败 (exit %s): %s\n"
                    "        Muse 浏览器驱动与小红书 mnsv2 协议签名将不可用，可登录服务器手动执行：\n"
                    "        PLAYWRIGHT_BROWSERS_PATH=/ms-playwright %s/venv/bin/playwright install --with-deps chromium\n"
                    % (pw_status, pw_err.strip()[-300:] or "unknown error", REMOTE_DIR)
                )

        # Create dedicated non-root system user and tighten directory ownership/permissions
        user_status, _, user_err = run_cmd(
            f"(getent group {SERVICE_GROUP} >/dev/null 2>&1 || groupadd --system {SERVICE_GROUP}) && "
            f"(id -u {SERVICE_USER} >/dev/null 2>&1 || "
            f"useradd --system --gid {SERVICE_GROUP} --home-dir {REMOTE_DIR} --shell /usr/sbin/nologin {SERVICE_USER})",
            f"Ensuring dedicated non-root system user ({SERVICE_USER})",
        )
        if user_status != 0:
            raise RuntimeError(f"Failed to create system user {SERVICE_USER}: {user_err.strip()}")

        perm_status, _, perm_err = run_cmd(
            f"mkdir -p {REMOTE_DIR}/console/data {REMOTE_DIR}/out "
            f"{REMOTE_DIR}/console/plugins/installed {REMOTE_DIR}/console/plugins/market/imported "
            f"{REMOTE_DIR}/recordings && "
            f"chown -R {SERVICE_USER}:{SERVICE_GROUP} {REMOTE_DIR} && "
            f"chmod 700 {REMOTE_DIR}/console/data",
            f"Setting {SERVICE_USER}:{SERVICE_GROUP} ownership and 0700 permissions on console/data",
        )
        if perm_status != 0:
            raise RuntimeError(f"Failed to configure directory permissions: {perm_err.strip()}")

        # Setup systemd service (least-privilege user + filesystem sandboxing + Kernel cgroup resource hardening)
        systemd_unit = f"""[Unit]
Description=Douyin Console Web Service
After=network.target

[Service]
Type=simple
User={SERVICE_USER}
Group={SERVICE_GROUP}
WorkingDirectory={REMOTE_DIR}
ExecStart={REMOTE_DIR}/venv/bin/python3 -m console.run
Environment="DY_CONSOLE_HOST=0.0.0.0"
Environment="DY_CONSOLE_PORT={SERVICE_PORT}"
Environment="PYTHONUNBUFFERED=1"
Environment="PLAYWRIGHT_BROWSERS_PATH=/ms-playwright"
Restart=always
RestartSec=3
LimitNOFILE=65535

# === 系统级安全加固与资源熔断保护 (最小权限/文件系统沙箱/防恶意占用CPU/内存/Fork炸弹) ===
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=yes
ReadWritePaths={REMOTE_DIR}/console/data {REMOTE_DIR}/out {REMOTE_DIR}/console/plugins/installed {REMOTE_DIR}/console/plugins/market/imported {REMOTE_DIR}/recordings
CPUQuota=300%
MemoryHigh=2200M
MemoryMax=2600M
TasksMax=2048
OOMPolicy=restart
TimeoutStopSec=15
PrivateTmp=yes

[Install]
WantedBy=multi-user.target
"""
        print("[*] Installing systemd service unit...")
        sftp = ssh.open_sftp()
        try:
            with sftp.file("/etc/systemd/system/douyin-console.service", "w") as f:
                f.write(systemd_unit)
        finally:
            sftp.close()

        run_cmd("systemctl daemon-reload", "Reloading systemd daemon")
        run_cmd("systemctl enable douyin-console", "Enabling douyin-console service")
        run_cmd("systemctl restart douyin-console", "Starting douyin-console service")

        time.sleep(3)
        run_cmd("systemctl status douyin-console --no-pager", "Checking service status")
        # 健康检查必须阻断: 之前失败只打 WARN, 脚本照样报 "Deployment completed
        # successfully!" —— 配合 Restart=always, 坏版本会静默循环重启。
        # 部署失败必须以非零码退出, 让调用方/CI 能感知。
        hc_status, hc_out, _ = run_cmd(
            f"curl -s -f http://127.0.0.1:{SERVICE_PORT}/api/health",
            "Testing local API healthcheck")
        run_cmd(f"curl -s -I http://127.0.0.1:{SERVICE_PORT}/", "Testing local WebUI HTTP header")
        if hc_status != 0:
            # 新版本起不来: 自动换回备份, 别把现网留在坏版本上。
            # 回滚本身失败也必须 exit(1) —— 部署失败就是失败, 不能因为回滚
            # 出问题就卡住或改成"成功"。
            sys.stderr.write(
                "[FATAL] 健康检查失败 (curl 退出码 %s), 部署判定为失败, 开始自动回滚。\n"
                "        请检查: systemctl status douyin-console / journalctl -u douyin-console\n"
                "        当前部署目录: %s\n" % (hc_status, REMOTE_DIR))
            try:
                ok, msg = rollback(backup)
            except Exception as exc:  # 回滚命令本身抛异常也不能吞掉
                ok, msg = False, "回滚过程抛异常: %r" % (exc,)
            if ok:
                sys.stderr.write("[OK] 已回滚到上一版本: %s\n" % msg)
                time.sleep(3)
                try:
                    rb_status, _, _ = run_cmd(
                        f"curl -s -f http://127.0.0.1:{SERVICE_PORT}/api/health",
                        "Healthcheck after rollback")
                except Exception as exc:
                    rb_status = -1
                    sys.stderr.write("[WARN] 回滚后健康检查异常: %r\n" % (exc,))
                if rb_status != 0:
                    sys.stderr.write(
                        "[FATAL] 回滚后健康检查仍然失败 (curl 退出码 %s), 需人工介入。\n"
                        "        坏版本留在: %s\n" % (rb_status, bad_dir))
            else:
                sys.stderr.write(
                    "[FATAL] 自动回滚失败: %s\n"
                    "        请人工把备份换回: %s -> %s\n" % (msg, backup_dir, REMOTE_DIR))
            try:
                prune_backups()
            except Exception:
                pass
            raise SystemExit(1)
        # 部署成功: 只保留最近 BACKUP_KEEP 份备份
        prune_backups()
        print("[+] Deployment completed successfully!")
    finally:
        if remote_tar:
            try:
                run_cmd(f"rm -f {shlex.quote(remote_tar)}", "Cleaning temporary tar")
            except Exception:
                pass
        try:
            ssh.close()
        except Exception:
            pass

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Deploy Douyin Console to remote server")
    parser.add_argument(
        "--use-existing-tar",
        action="store_true",
        help="Reuse existing release archive instead of building a fresh tarball",
    )
    parser.add_argument(
        "--with-chromium",
        action="store_true",
        help="Also install Playwright and Chromium runtime on remote server (or set DY_DEPLOY_INSTALL_CHROMIUM=1)",
    )
    args = parser.parse_args()
    deploy(
        use_existing_tar=args.use_existing_tar,
        install_chromium=bool(args.with_chromium or _env_flag_enabled("DY_DEPLOY_INSTALL_CHROMIUM")),
    )
