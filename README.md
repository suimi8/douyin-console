# Douyin Console (抖音多功能运营与数据分析控制台)

[![Python](https://img.shields.io/badge/Python-3.10%2B-blue.svg)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.115%2B-green.svg)](https://fastapi.tiangolo.com/)
[![React](https://img.shields.io/badge/React-18-61dafb.svg)](https://react.dev/)
[![Docker](https://img.shields.io/badge/Docker-Ready-2496ED.svg)](https://www.docker.com/)

抖音多功能数据采集 / 直播监听 / 私信管理 / AI 自动互动与运营控制台。
后端基于 **FastAPI + SQLite (WAL模式)**，前端基于 **React 18 + TypeScript + Vite**。
Git 源码不包含 `console/static/`。从源码启动需先构建前端；Docker 多阶段构建会自动完成这一步，运行镜像无需安装 Node.js。

> **免责声明**：本项目仅供学习研究、个人账号授权管理与技术交流使用。请遵守抖音平台使用条款及当地法律法规，严禁用于任何商业侵权或违法用途。默认开启 `dry_run` 安全模式，不会自动对外发送敏感消息。

---

## 目录

- [默认管理员与安全鉴权](#-默认管理员与安全鉴权)
- [部署与运行方案](#-部署与运行方案)
  - [方案一：本地直接运行 (Windows / Linux / macOS)](#方案一本地直接运行-windows--linux--macos)
  - [方案二：Docker 容器化部署 (推荐)](#方案二docker-容器化部署-推荐)
  - [方案三：Linux 服务器生产部署与守护运行](#方案三linux-服务器生产部署与守护运行)
- [dist 最小发布包说明](#-dist-最小发布包说明)
- [核心协议与特性](#-核心协议与特性)
  - [纯协议扫码登录（无浏览器）](#纯协议扫码登录无浏览器--无-pc-客户端)
  - [PC 客户端 Session 导入](#私信--im-会话与-pc-凭据导入)
  - [AI 运营与多重内容安全闸门](#ai-能力与多重安全闸门)
- [插件生态与开发规范（必须提 PR）](#-插件生态与开发规范必须提-pr)
- [目录结构](#-目录结构)
- [安全规范与已知限制](#-安全规范与已知限制)

---

## 🔐 默认管理员与安全鉴权

系统首次启动时会自动初始化数据库并在 `console/data/console.db` 中播种默认系统管理员账号：

| 属性 | 默认值 | 说明 |
|---|---|---|
| **默认管理员用户名** | `admin` | 系统超级管理员角色 (`admin`) |
| **默认管理员初始密码** | 环境变量 `DY_ADMIN_INITIAL_PASSWORD` 或首启随机生成 | 未指定时写入数据库同目录的 `admin_initial_password.txt`，日志仅提示路径；首次登录后及时修改并妥善移除该文件 |
| **控制台访问端口** | 本地 `8848` / Docker `1635` | 默认只向本机开放 |
| **系统 API Token** | 见 `console/data/console.token` | 首次启动自动生成，用于免密 API 自动化调用 |

### 管理员密码修改与重置

项目提供了便捷的密码重置脚本，支持本地及远程操作：

```bash
# 本地重置当前机器上的管理员密码为新密码（需显式传入强密码）：
python scripts/reset_admin_pwd.py <新强密码> --local

# 远程通过 SSH 重置服务器上的管理员密码（需配置环境变量）：
python scripts/reset_admin_pwd.py 新密码
```

### API 鉴权调用

系统接口均受安全守卫保护，第三方脚本调用时可通过以下两种方式传入凭据：
1. **HTTP 请求头 Bearer Token**：`Authorization: Bearer <console.token 中的内容>`
2. **HTTP 请求头自定义 Token**：`X-Console-Token: <console.token 中的内容>`

---

## 🚀 部署与运行方案

### 方案一：本地直接运行 (Windows / Linux / macOS)

适用于日常个人使用、本地快速启动或开发调试。

#### 1. 创建并激活 Python 虚拟环境

要求 Python 3.10 及以上（推荐 Python 3.12 或 3.13）：

- **Windows (PowerShell)**:
  ```powershell
  python -m venv venv
  .\venv\Scripts\Activate.ps1
  ```
- **Linux / macOS**:
  ```bash
  python3 -m venv venv
  source venv/bin/activate
  ```

#### 2. 安装运行依赖

```bash
# 方式 A：轻量生产运行（推荐，仅安装控制台运行必需依赖）：
pip install -r requirements-server.txt

# 方式 B：桌面版与离线回归测试环境（python -m pytest -q tests/）：
pip install -r requirements.txt
```

#### 3. 构建前端并启动服务

```bash
# 源码检出后或前端更新时执行，推荐 Node.js 22.12+
npm --prefix web ci
npm --prefix web run build

# 默认 127.0.0.1:8848；可用 DY_CONSOLE_HOST / DY_CONSOLE_PORT 覆盖
python -m console.run
```

桌面模式可改用 `python -m console.desktop`，它会自动选择本机空闲端口。不要同时启动两种模式。

#### 4. 浏览器访问

本地默认打开 [http://127.0.0.1:8848](http://127.0.0.1:8848)，Docker 默认打开 [http://127.0.0.1:1635](http://127.0.0.1:1635)。使用管理员账号 `admin` 及初始密码文件中的口令（或 `DY_ADMIN_INITIAL_PASSWORD`）登录。

#### 5. （可选）前端二次开发调试

前端调试推荐使用 Node.js 22.12+：
```bash
cd web
npm install
npm run dev     # 启动 Vite 前端热更新调试服务器
npm run build   # 重新构建前端静态文件到 console/static/ 目录
```

在仓库根目录可执行 `npm --prefix web test`。构建完成后，用安装了 `playwright>=1.48,<2` 的 Python 和本机 Chrome 运行 `python -I -X utf8 web/scripts/check_layout.py --channel chrome`；如已安装 Playwright 自带的 Chromium 则省略 `--channel chrome`。测试使用隔离浏览器和合成账号，不需要启动后端。

---

### 方案二：Docker 容器化部署 (推荐)

容器化部署具有环境隔离、开箱即用、升级方便等优势。项目中已包含专为轻量化运行定制的 `Dockerfile` 与 `docker-compose.yml`。

#### 方式 A：使用 Docker Compose 一键启动（最推荐）

使用仓库根目录的 `docker-compose.yml`，默认绑定 `127.0.0.1:1635`。首次部署前请保证 `./console/data` 已创建且容器用户（UID 1000）可写。**从旧版升级请先看下方持久化说明，备份旧容器中的文件再重建。**

在项目根目录下执行：

```bash
# 构建并后台启动容器
docker compose up -d --build

# 查看运行日志
docker compose logs -f

# 停止服务
docker compose down
```

#### 方式 B：使用原生 Docker 命令

```bash
# 1. 构建 Docker 镜像
docker build -t douyin-console:latest .

# 2. 运行容器（挂载本地数据目录保证数据持久化）
docker run -d \
  --name douyin-console \
  --restart unless-stopped \
  -p 127.0.0.1:1635:1635 \
  -v "$(pwd)/console/data:/app/console/data" \
  -v douyin-console_recordings:/app/recordings \
  -v douyin-console_exports:/app/out \
  -v douyin-console_installed_plugins:/app/console/plugins/installed \
  -v douyin-console_imported_plugins:/app/console/plugins/market/imported \
  douyin-console:latest

# 3. 检查健康状态与日志
docker ps
docker logs -f douyin-console
```

#### 数据持久化说明
默认将 `./console/data` 绑定到 `/app/console/data`。录制、下载、安装插件、导入插件分别使用 `recordings`、`exports`、`installed_plugins`、`imported_plugins` 四个命名卷。不要用 `docker compose down -v` 保留数据；该命令会删除卷。自定义数据库或录制路径需自行配置挂载。

旧容器的可写层不会自动迁移到新卷。升级前先停止写入并备份 `/app/recordings`、`/app/out`、`/app/console/plugins/installed` 和 `/app/console/plugins/market/imported`，确认备份有效后再重建并恢复。已有 Compose 项目请沿用原项目名（`docker compose -p 原项目名 ...`）。

---

### 方案三：Linux 服务器生产部署与守护运行

适用于云服务器（Ubuntu 22.04/24.04、Debian 12、CentOS 9 等）无人值守持续运行。

#### 方式 A：一键远程全自动部署（最快、最省心）

项目内置了自动化远程部署工具 `scripts/deploy_to_server.py`，无需手动在服务器配置，在本地终端执行一条命令即可自动完成全部流程：

1. **设置服务器连接环境变量**（以 Windows PowerShell 为例）：
   ```powershell
   $env:DY_DEPLOY_HOST = "你的服务器IP"
   $env:DY_DEPLOY_USER = "root"
   $env:DY_DEPLOY_PASS = "你的服务器SSH密码"   # 或通过 $env:DY_DEPLOY_KEY 指定私钥
   $env:DY_DEPLOY_PORT = "22"
   ```

2. **触发一键自动化部署**：
   ```powershell
   python scripts/deploy_to_server.py
   ```

   **部署脚本自动执行以下操作**：
   - 自动优先打包或读取 `dist/douyin-console.tar.gz` 最小发布包（~2.7MB）；
   - 通过 SFTP 上传发布包到服务器；
   - 远程检测并自动通过 `apt-get` 安装 `python3-venv`、`python3-pip`、`ffmpeg`、`curl` 系统依赖；
   - 建立 `/opt/douyin-console` 目录并配置专用 Python 虚拟环境；
   - 安装轻量依赖 `requirements-server.txt`；
   - 注册并配置 Systemd 服务 `/etc/systemd/system/douyin-console.service`；
   - 自动重载配置并启动服务，执行本地健康检查探针（`http://127.0.0.1:1635/api/health`）。

---

#### 方式 B：服务器手工部署与 Systemd 守护配置

如果你希望在服务器上手动逐步配置，可按以下步骤进行：

##### 1. 安装服务器系统依赖
```bash
sudo apt-get update -y
sudo apt-get install -y python3 python3-venv python3-pip ffmpeg curl
```

##### 2. 解压项目发布包
将代码或 `dist/douyin-console.tar.gz` 传输到服务器：
```bash
sudo mkdir -p /opt/douyin-console
sudo tar -xzf douyin-console.tar.gz -C /opt/douyin-console
cd /opt/douyin-console
```

##### 3. 初始化 Python 虚拟环境与依赖
```bash
python3 -m venv venv
./venv/bin/pip install --upgrade pip
./venv/bin/pip install -r requirements-server.txt
```

##### 4. 配置 Systemd 系统守护服务
创建服务定义文件 `/etc/systemd/system/douyin-console.service`：
```ini
[Unit]
Description=Douyin Console Daemon Service
After=network.target

[Service]
Type=simple
User=root
WorkingDirectory=/opt/douyin-console
Environment="PATH=/opt/douyin-console/venv/bin:/usr/local/bin:/usr/bin"
Environment="PYTHONUNBUFFERED=1"
Environment="DY_CONSOLE_HOST=0.0.0.0"
Environment="DY_CONSOLE_PORT=1635"
ExecStart=/opt/douyin-console/venv/bin/python -m console.run
Restart=always
RestartSec=5
LimitNOFILE=65535

[Install]
WantedBy=multi-user.target
```

##### 5. 启动服务与开机自启
```bash
sudo systemctl daemon-reload
sudo systemctl enable --now douyin-console

# 查看运行状态
sudo systemctl status douyin-console

# 查看实时运行日志
sudo journalctl -u douyin-console -f
```

##### 6. （可选）配置 Nginx 反向代理与域名访问
如需配置域名或 SSL 证书，可使用以下 Nginx 反代配置（已支持 WebSocket 升级协议）：

```nginx
server {
    listen 80;
    server_name console.yourdomain.com;

    # 客户端上传文件大小限制
    client_max_body_size 50M;

    location / {
        proxy_pass http://127.0.0.1:1635;
        proxy_http_version 1.1;

        # WebSocket 支持
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection "upgrade";

        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;

        # 超时设置
        proxy_connect_timeout 60s;
        proxy_read_timeout 600s;
        proxy_send_timeout 600s;
    }
}
```

---

## 📦 dist 最小发布包说明

仓库内的 `dist/douyin-console.tar.gz` 经过严格轻量化提纯，包体积仅 **~2.71 MB**。

### 为什么只有 2.7 MB？
1. **剥离前端构建环境**：排除了庞大的 `node_modules` 与源码工程，仅保留经过 Vite 高度压缩、Tree-shaking 后的前端静态资源（位于 `console/static/`）；
2. **剥离冗余媒体与临时文件**：排除了历史研发素材、本地录播大视频、本地 SQLite 数据库文件与缓存；
3. **保留完整生产运行核心**：
   - 后端服务及 API 控制器 (`console/`)
   - 抖音 Web 协议封装 (`protocol/`)
   - 签名算法与核心 SDK 支持 (`out/sdksrc/`)
   - 运维与部署脚本 (`scripts/`)
   - 轻量依赖清单与 Docker 配置 (`requirements-server.txt`, `Dockerfile`, `docker-compose.yml`)

解压该 tar 包即可获得最小、最纯净的独立运行实例。

---

## 🎯 核心协议与特性

### 纯协议扫码登录（无浏览器 / 无 PC 客户端）

账号页「纯协议扫码登录」卡片（`console/protocol_login.py` + `web/src/components/ProtocolLogin.tsx`）：

1. 后端直接请求 `/passport/web/get_qrcode/` 出码（34 个签名参数齐全）；
2. 20 秒轮询 `/passport/web/check_qrconnect/`，状态转换：`new → scanned → confirmed`；
3. 撞到 `error_code=2046` 时支持走手机短信二次验证：`send_code` → 输入 6 位验证码 → `validate_code`（XOR5-hex 编码）→ 带 `passport_mfa_retry_tag=1` 重试原请求；
4. `confirmed` 后自动读取 `redirect_url` 解析落地 Cookie 并安全入库。

> **提示**：二维码有效期约为 **60 秒**，失效后自动刷新；轮询限流约 5 次/分钟/IP，请避免频繁恶意重试。

### 私信 / IM 会话与 PC 凭据导入

抖音 `imapi.douyin.com` 仅接受 **PC 客户端签发的 `sessionid`**。网页扫码登录的会话虽可连 WebSocket，但拉取会话列表会返回 `unexpected session length`。

**推荐方案**：在「账号」页点击 **「从 PC 客户端导入」**：
- 自动读取本机 `%APPDATA%\douyin\Network\Cookies`；
- 使用 Windows DPAPI + AES-GCM 安全解密；
- 自动执行 passport heartbeat 与 IM `get_list(limit=1)` 只读校验，通过后按 UID 合并入库，杜绝凭据明文外泄。

### AI 能力与多重安全闸门

所有 AI 调用统一通过 `console/llm_router.py` + `console/llm_registry.py`，支持 DeepSeek 网页端协议接入与官方 API 代理。

| 功能模块 | API 入口 | 前端页面 | 默认状态 |
|---|---|---|---|
| 我的内容（作品/日常/推荐/收藏/足迹） | `/api/me/content` | 我的内容 | 只读安全展示 |
| 评论区 AI 自动回复 | `/api/comment_ai/*` | 评论 AI | 默认关闭，仅生成草稿 |
| 私信 AI 智能回复 | `/api/im/auto_reply` | 私信管理 | 默认关闭 |
| 智能助手（内置联网搜索） | `/api/ai/chat` | AI 助手 | 开启（按用户独立持久化会话） |
| DeepSeek 协议接入 | `/api/llm/deepseek/*` | 设置 → LLM | 支持导入 userToken / 密码登录 |

#### 内容安全与写操作四重闸门
`console/ai_safety.py` 内置多重防护策略：
- **输入分类拦截**：自动拦截政治敏感、违法违规、暴力骚扰、诈骗引流、个人隐私等数十类风险；
- **写操作硬开关**：真实发布必须同时显式满足 `comment_ai.enabled=true` + `security.allow_write=true` + `comment_ai.dry_run=false` + `comment_ai.require_approval=false`，任何条件不满足一律仅生成草稿（Draft）。

---

## 🧩 插件生态与开发规范（必须提 PR）

控制台内置 **5 大官方整合插件套件**（全部上架市场，支持停用、删除/卸载与一键重新安装，并实行「管理员全局最高权 + 普通用户默认空列表自由装卸」的双层多租户治理）：

- `live.ops.suite` — 🎬 直播全能运维套件（推流 / 录制切片 / 人气榜投屏与跨房大盘 / 弹幕抽奖 / 告警机器人）
- `commerce.insights.suite` — 📊 电商带货与数据洞察（小黄车销量榜 / 带货分析 / AI 复盘周报 / 热点灵感 / 16688 供货）
- `douyin.engagement.suite` — 🎯 抖音私域互动获客（直播间观众私信 / 评论区 AI 互动）
- `growth.outbound.suite` — 📡 线索雷达与 AI 外呼中心（网约车线索雷达 / 司机 CRM & AI 语音外呼）
- `ai.proxy.hub` — 🤖 AI 反代网关中心（Claude / Mistral / DeepSeek 三大独立多 Tab 工作台 + DuckDuckGo 联网搜索）

> **⚠️ 插件开发强制要求**：新增或修改任何插件，**必须严格遵守插件专用规则文档 [console/plugins/README.md](console/plugins/README.md) 编写，并通过 Pull Request (PR) 提交审核后方可合入**。

---

## 📂 目录结构

| 目录 / 文件 | 作用说明 |
|---|---|
| `console/` | 后端核心应用包 (FastAPI 路由、多租户鉴权、业务逻辑) |
| `console/plugins/README.md` | **插件创建规范、安全红线与强制 PR 提交流程** |
| `console/plugins/market/` | 官方插件市场目录（5 大整合插件套件） |
| `console/data/` | 运行时数据目录 (SQLite 数据库、主 Token、密钥，已纳入 `.gitignore` 安全保护) |
| `protocol/` | 抖音核心协议逆向封装 (签名计算、请求构造、解密器) |
| `scripts/` | 部署、运维、密码重置与管理实用脚本 |
| `web/` | 前端源码 (React + TypeScript + Vite) |
| `Dockerfile` | 生产级轻量容器构建配置 |
| `docker-compose.yml` | 一键容器编排启动配置 |

---

## ⚠️ 安全规范与已知限制

1. **单进程单 Worker 规范**：由于 DeepSeek 客户端连接池、内存会话锁与 IM 队列均设计在进程内状态管理中，**切勿使用 `uvicorn --workers > 1` 多进程启动**。
2. **安全隔离原则**：`console/data/` 目录存放数据库与密钥凭据，严禁将其上传至公开版本库。
3. **日常与足迹接口限制**：PC Web 协议无独立日常 Tab，通过作品流过滤展示；足迹接口受账号本身隐私设置约束。

---

## 📄 许可协议

本项目仅供个人技术研究及已授权账号的日常辅助管理，请遵循当地法律与相关平台规范使用。
