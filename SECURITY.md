# 安全策略与生产部署基线 (Security Policy)

## 1. 受支持版本 (Supported Versions)

| 版本分支 | 安全更新支持状态 | 说明 |
| --- | --- | --- |
| `0.2.x` (`v0.2.0+`) | ✅ 持续维护 | 包含 58+ 项安全加固、Scoped PAT 与插件沙箱 |
| `< 0.2.0` | ❌ 停止支持 | 请立即升级至 `v0.2.0` 及以上版本 |

## 2. 漏洞私密报告流程 (Reporting a Vulnerability)

- **严禁公开披露**：请勿在公开 GitHub Issue、PR 或讨论区发布未修复的安全漏洞利用细节、真实 Cookie、`sessionid`、`msToken` 或未脱敏抓包文件（HAR）。
- **私密提交渠道**：请优先通过代码托管平台的 **Private Security Advisories（私密安全通告）** 提交报告，或直接私信联系仓库维护者。
- **报告要素**：请附带受影响版本、组件路径、最小复现步骤、潜在影响评估（如越权/SSRF/RCE）及已脱敏日志片段。
- **响应承诺**：维护团队将在收到报告后 **72 小时内** 确认受理，并在完成补丁验证与版本发布后协同披露修复说明。

## 3. 生产安全部署基线 (Production Hardening Baseline)

1. **单 Worker 进程硬约束**
   - 后端 SQLite (WAL) 写协调、内存会话锁、IM 消息队列及反代连接池均基于单进程状态设计。
   - 生产启动必须保持单实例单进程（`python -m console.run` 或 `uvicorn --workers 1`），**严禁设置 `--workers > 1`**，否则会导致锁失效与数据库写冲突。
2. **`console/data` `0700` 权限隔离与最小特权运行**
   - `console/data/` 存放 `console.db`、主加密密钥 `master.key`、`console.token` 及托管账号加密凭据。
   - Linux 生产环境必须使用无登录 Shell 的专用低权限系统账号（如 `douyin:douyin`）运行服务，并强制执行 `chmod 700 console/data`，配合 Systemd `ProtectSystem=strict` 与 `NoNewPrivileges=yes` 沙箱隔离。
   - 严禁将 `console/data/`、`*.db`、`*.key`、`*.pem` 提交至版本库或挂载到公网静态目录。
3. **鉴权收敛与密钥轮换指引**
   - 非回环地址绑定（如 `0.0.0.0`）时必须保持 `DY_CONSOLE_AUTH=1`，并仅向本机可信反代开放 `DY_FORWARDED_ALLOW_IPS=127.0.0.1`。
   - 首次部署后请立即通过控制台或 `python scripts/reset_admin_pwd.py <新强密码> --local` 修改 `admin` 初始口令，并妥善删除 `console/data/admin_initial_password.txt`。
   - 建议每 90 天或人员变动时轮换 `DY_SESSION_SECRET`、`DY_MEDIA_SIGN_SECRET`、`console/data/console.token` 及各租户的 Scoped PAT 令牌；远程运维脚本统一走 `DY_DEPLOY_KEY` 与 SSH `RejectPolicy` 主机指纹校验。
4. **默认 `dry_run` 与四重安全写闸门**
   - 系统默认开启安全只读/草稿模式（`dry_run=true` 且 `security.allow_write=false`），不会自动对外发送任何评论或私信。
   - 任何自动化对外写操作必须同时显式满足四重硬闸门：`enabled=true` + `security.allow_write=true` + `dry_run=false` + `require_approval=false`，且全量经过 `console/ai_safety.py` 内容合规风控拦截。
