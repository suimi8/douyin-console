# 项目迁移上下文包（PROJECT_CONTEXT）

> 面向「新 AI / 新人接手本项目」的速查文档。
> **版本：2026-11-06 第二版**（上一版生成后完成了 261 个文件的版本控制纳管，本版重写）。
> 本文档为**只读分析产物**，未改动任何代码。
>
> 配套：深度风险清单 `docs/AI_PROJECT_ANALYSIS.md`(76KB)、协议细节 `docs/PROTOCOL_LOGIN.md` / `docs/IM_SEND_ROADMAP.md`。

---

## 0. 迁移就绪度（先看这个）

接手前最该知道的是：**这个仓库刚刚经历了「从『本地能跑』到『clone 能跑』的转变」**。

| 维度 | 状态 | 说明 |
|---|---|---|
| 源码完整性 | ✅ 已就绪 | 261 个文件已 `git add`（含 CI 配置、requirements、conftest、前端源码） |
| 提交状态 | ⚠ **待 commit** | HEAD 仍是 `3a32b87`；261 个文件在 index 里，尚未落成提交 |
| CI 可运行性 | ✅ 已验证 | 模拟干净 checkout：**734 passed / 6 skipped**，ruff 全过 |
| 本地测试基线 | ✅ | 工作区 **739 passed / 1 skipped**（比 CI 多 5 个，见下） |
| 敏感数据隔离 | ✅ | `console/data/`、`_work/`、`out/`、个人二维码、含 msToken 的文档均已排除 |
| 仓库体积 | ❌ 15 GB `.git` | R-32 未处理，`extract/` 的 node_modules 仍被跟踪 |

### 为什么 CI 比本地少跑 5 个测试

两边总数都是 740，但有 5 个在干净 checkout 里变成 skip（**不是失败**）：

| 跳过原因 | 数量 | 缺失资产 |
|---|---|---|
| `emoji 资产不在位` | 4 | `console/data/im_emoji_map.json`（运行期生成，被 gitignore） |
| `a_bogus 真签名依赖未入库的 _work/ bdms SDK 资产` | 1 | `_work/browser_env.js` + `_work/cdnsrc/bdms.js` |
| （本地也 skip）`audit_logs 表不在 store 的 SCHEMA 中` | 1 | 非资产问题，表本来就未建 |

**接手时的认知校准**：CI 绿 ≠ 全部 740 个都跑过。涉及 emoji 与 a_bogus 真签名的 5 个用例在 CI 里是被跳过的，这两块的真实验证只能在装了本地资产的机器上做。

---

## 1. 项目目标、当前阶段、核心用户场景

### 1.1 目标

**Douyin Console** —— 本地抖音数据采集 / 直播分析 / 私信管理控制台。
后端 FastAPI + SQLite，前端 React + TypeScript + Vite。

README 的边界声明是**第一约束**，不是客套话：
> 仅用于自己账号、已授权数据和本地研究。默认 `dry_run`，不会自动发私信/下单。

后文所有「安全默认值」（`dry_run` 缺省 True、五层发送闸门、kill_switch）都是这条声明的工程化落地。

### 1.2 当前阶段

**协议逆向已收尾 → 正在做多租户 SaaS 化与工程化收口。**

| 阶段 | 时期 | 状态 |
|---|---|---|
| 协议逆向 | 2026-10 | a_bogus、ticket-guard、纯协议扫码登录、IM 发信链路 —— **已打通** |
| 桌面身份链 | 2026-10~11 | PC 客户端 sessionid 导入、身份链对齐 —— **已打通** |
| SaaS 多租户 | 2026-11 | 租户隔离 + 安全加固 —— **代码完成，待提交** |
| 工程化收口 | 2026-11-06 | CI/测试/文档纳管 —— **已暂存，待 commit** |

判定依据：最近 30 条 commit 里 20 条是 `fix(im)` / `fix(login)` / `feat(tg)` 类的协议对齐 → 逆向主干已稳定；随后转向 `feat(console): SaaS 租户体系` → 重心已迁移。

### 1.3 核心用户场景

1. **直播间数据采集**（主场景）—— 在线人数、弹幕、礼物、榜单 → SQLite → 趋势分析。
2. **私信管理** —— 拉会话与历史、自动回复、AI 文案辅助。
3. **账号管理** —— 扫码登录 / PC 客户端 cookie 导入 / 纯协议登录，多账号热切换。
4. **插件扩展** —— 第三方插件挂到采集与推送链路（如 `live-cart-analytics`）。
5. **SaaS 运营** —— 多租户、会员等级、配额、审计。

---

## 2. 技术栈、架构、目录职责

### 2.1 技术栈

| 层 | 选型 | 关键约束 |
|---|---|---|
| 后端 | FastAPI >= 0.115 + uvicorn | Python **>= 3.11**（3.10 勉强可跑） |
| 存储 | SQLite（`console/data/console.db`） | WAL；单实例锁避免并发写 |
| 前端 | React + TypeScript + Vite | 构建产物输出到 `console/static` |
| 异步 | httpx（主）+ websockets（长连接） | curl_cffi 用于绕 DeepSeek WAF（TLS 指纹） |
| 加解密 | cryptography（Fernet） | **缺它 import console.api 直接崩** |
| 导出 | openpyxl | xlsx 导出分支依赖 |
| 桌面 | pywebview（可选） | Windows 复用系统 Edge/WebView2 |
| Lint | ruff（收窄至 E4/E7/E9/F） | 见 `ruff.toml` |

### 2.2 架构图

```
┌─────────────────────────────────────────────────────────────────┐
│  入口层                                                          │
│  console/run.py     单实例锁 → lifespan 包装 → uvicorn            │
│  console/desktop.py  pywebview 桌面壳                            │
│  start_gui.cmd / run_web.cmd / 一键直推.cmd                       │
└────────────────────────────┬────────────────────────────────────┘
                             │
┌────────────────────────────▼────────────────────────────────────┐
│  API 层 — console/api.py (12,755 行 / 325 路由) 【上帝文件】      │
│  ├── TenantScopeMiddleware   多租户作用域注入                     │
│  ├── lifespan                启停采集器/后台任务/维护循环          │
│  ├── _im_send_gate           发送五层闸门（ADR-A）               │
│  └── plugin_bus              插件总线                            │
│                                                                  │
│  路由分布: GET 153 / POST 145 / DELETE 12 / PATCH 11 / PUT 4      │
└───┬───────────┬───────────┬───────────┬───────────┬─────────────┘
    │           │           │           │           │
┌───▼────┐ ┌────▼─────┐ ┌───▼────┐ ┌──▼──────┐ ┌──▼──────────┐
│accounts│ │collector │ │  im*   │ │ live_*  │ │plugin_host  │
│账号/租户│ │房间采集  │ │私信协议│ │直播族16 │ │插件沙箱     │
│client_for│ │RoomColl.│ │im_ws   │ │个模块   │ │只读SQL闸    │
└───┬────┘ └────┬─────┘ └───┬────┘ └──┬──────┘ └──┬──────────┘
    │           │           │         │           │
┌───▼───────────▼───────────▼─────────▼───────────▼─────────────┐
│  数据层 — console/store.py (3,775 行)                            │
│  submit() → 批量 flush()                                         │
│  _rewrite_tenant_sql()  派生表注入 account_id / owner_id 过滤     │
│  prune() / rollup_room_1m()  由 _maintenance_loop 驱动            │
└────────────────────────────┬────────────────────────────────────┘
                             │
                    ┌────────▼────────┐
                    │ console/data/   │
                    │  console.db     │  43 表 (27 带 account_id, 5 带 owner_id)
                    │  accounts.json  │  Fernet 加密
                    │  console.token  │  管理员 token / 签名密钥源
                    │  im_ws_frames   │  调试帧库（已脱敏）
                    └─────────────────┘
```

### 2.3 目录职责

| 路径 | 职责 | 备注 |
|---|---|---|
| `console/` | 后端全部业务逻辑（63,413 行） | `api.py` 占 20% |
| `console/data/` | **运行期数据**（DB / 账号库 / token / 帧库） | `.gitignore` 整目录排除 |
| `console/plugins/installed/` | 已安装插件 | 运行期数据 |
| `web/src/` | 前端源码（34 页面 / 43 组件） | 产物在 `console/static` |
| `protocol/` | 协议层（签名/加密原语） | 逐字节复刻 HAR 的成果 |
| `tests/` | 离线单元测试（65 文件） | 临时 DB，不碰生产数据 |
| `docs/` | 25 个 md | 协议研究、路线图、本上下文包 |
| `extract/` | 第三方前端提取物 | **含 node_modules，已被 git 跟踪（15GB 主因）** |
| `_work/` | 逆向中间产物 | GB 级；含真实 cookie/HAR，**绝不入库** |
| `out/` | 抓包与凭据中间产物 | 含 msToken/a_bogus/cookie，**绝不入库** |
| `scripts/` | 运维与一次性脚本 | **白名单制**，见 §7.2 |
| `tools/` | 工具脚本 | `tools/out/` 为可再生中间产物，已忽略 |

---

## 3. 关键数据流与核心业务链路

### 3.1 采集链路（主干）

```
RoomCollector.start()
  ├─ HTTP 长轮询 / WebSocket 弹幕
  ├─ write_room_sample()   → room_samples
  ├─ write_danmaku()       → danmaku
  ├─ write_gift_events()   → gift_events
  └─ write_rank_snapshot() → rank_snapshots
                │
                ▼
    Store.submit() 写入队列 → flush() 批量提交（单连接）
                │
                ▼
    _maintenance_loop():  rollup_room_1m()  →  prune()
                          （每 10 分钟）      （每天）
```

### 3.2 私信链路（最复杂，三代并存）

| 代 | 载体 | 状态 | 备注 |
|---|---|---|---|
| 1. 纯协议 | Python 直连 `imapi.douyin.com` | **默认禁用** | 实测必触发 KICK 并作废整个会话 |
| 2. CDP 网络层改写 | 真实 Chromium 发出 | **主力** | TLS 指纹正确 |
| 3. 页面 post_protobuf | 页面内 fetch | 回退 | 受 CORS 限制 |

发信需要完整签名头族：`a_bogus` / `bd-ticket-guard` / `identity_security_device_id` / `x-tt-session-dtrait` / `verifyFp` / `fp` / `msToken`。细节见 `docs/IM_SEND_ROADMAP.md`。

### 3.3 多租户链路（新增，最需要理解）

```
请求 → TenantScopeMiddleware → Store.set_tenant_scope(scope)
                                    │
                                    ▼
                    _rewrite_tenant_sql(sql, args, scope)
                                    │
        ┌───────────────────────────┼───────────────────────────┐
        ▼                           ▼                           ▼
  含 account_id (27 张)       含 owner_id (5 张)            其它表
  按账号归属过滤              按属主过滤                   不过滤
```

- 过滤靠**改写 SQL**（表包成派生表注入 `WHERE ... IN (?)`），不是应用层过滤。
- 改写器**必须用显式编号 `?N`**。SQLite 给匿名 `?` 分配「当前最大显式索引 +1」，原 SQL 的 `?N` 若在注入点之后会导致绑定错位。
- `library_items` 唯一键是 `UNIQUE(owner_id, kind, item_id)` —— 两租户存同一 aweme_id 不冲突。

### 3.4 发送闸门（ADR-A 五层，顺序固定）

```
dry_run → confirm → allow_write → kill_switch → 授权记录
```

任一层拦截即返回对应状态码（`pending_approval` / 428 / 400 / 403）。**顺序不可调换。**

---

## 4. 启动 / 构建 / 测试 / lint / 部署

### 4.1 本地开发

```powershell
python -m venv venv
venv\Scripts\python -m pip install -r requirements.txt
cd web; npm install; npm run build; cd ..
venv\Scripts\python -m console.run          # http://127.0.0.1:8848
```

便捷脚本：`start_gui.cmd`（桌面 GUI，支持 `web`/`build`/`install`/`login` 子命令）、`run_web.cmd`（仅 Web）、`一键直推.cmd`。

### 4.2 前端

```powershell
cd web
npm run dev          # 开发服务器（代理 /api）
npm run typecheck    # tsc 双配置
npm run build        # tsc --noEmit ×2 + vite build
```

`pretypecheck` / `prebuild` 自动跑 `check-i18n.mjs` 与 `check-stale-artifacts.mjs`。

### 4.3 测试

```powershell
venv\Scripts\python.exe -m pytest -q        # 工作区基线 739 passed / 1 skipped
```

`pytest.ini` 固定 `testpaths = tests` + `pythonpath = .`，**不需要设 PYTHONPATH**；默认 `-m "not network"`。`conftest.py` 的离线守卫拦截 **httpx / requests / curl_cffi / websockets** 四条出网路径，只放行本机回环。

### 4.4 Lint

```powershell
venv\Scripts\python.exe -m ruff check --no-cache .
```

规则**刻意收窄**（`console/` + `tests/`，只开 E4/E7/E9/F）—— 存量代码量大，全量规则必然变红。逐文件豁免见 `ruff.toml` 的 `per-file-ignores`。

### 4.5 部署

```powershell
docker build -t douyin-console . && docker run -d -p 1635:1635 douyin-console
# 或服务器直传：scripts/deploy_to_server.py（凭据走 DY_DEPLOY_* 环境变量）
```

部署链已实现：部署前备份（保留 3 份）+ 健康检查失败**自动回滚**。

### 4.6 CI（`.github/workflows/ci.yml`，4 job，全部 windows-latest）

| Job | 作用 |
|---|---|
| `backend-pytest` | `pytest -q` |
| `backend-lint` | `ruff check --no-cache .` |
| `dependency-audit` | `pip-audit -r requirements.txt` |
| `frontend-typecheck` | i18n 审计 → typecheck → **真实 build** |

> ⚠ CI 文件此前**从未进过 git**（现已暂存待提交）。这意味着「CI 在跑」这个前提在本次纳管前是不成立的。

---

## 5. 编码规范、命名约定、错误处理

### 5.1 编码规范

- **注释与 docstring 用中文**，写「**为什么**」而不是「是什么」。
  例：`# ⚠ 必须用显式编号 ?N，不能用匿名 ? —— SQLite 给匿名 ? 分配的是...`
- 行宽 100（ruff `line-length = 100`）。
- 危险操作前加 `⚠` + 说明后果。
- 新增依赖前先问「能不能用标准库」。

### 5.2 命名约定

| 类型 | 约定 | 例 |
|---|---|---|
| 模块/函数 | `snake_case` | `write_room_sample` |
| 类 | `PascalCase` | `RoomCollector` |
| 常量 | `UPPER_SNAKE` | `_SECRET_QUERY` |
| 私有 | 前缀 `_` | `_host_permissions_ok` |
| 事件 topic | 点分小写 | `schedule.follow`、`record_disk_stop` |
| 插件 | kebab-case 目录 | `live-cart-analytics` |

### 5.3 错误处理约定

- **API 层**：`HTTPException`，状态码有契约（400 参数非法 / 403 越权 / 428 需确认）。
- **闸门层**：返回 `{allowed, layer, code, reason}` 字典，**不抛错不写库**，由 `_enforce_im_send_gate` 统一落审计并转状态码。
- **库层**：宽捕获 + `logger.warning`，带异常类型名（`"%s: %s" % (type(exc).__name__, exc)`）。
- **绝不静默吞异常**；但循环内的单次失败要 `try/except` 包住并继续，不让后台任务整体死掉。
- 插件沙箱：异常收敛，插件崩溃不影响主进程。

---

## 6. 环境变量、外部服务、密钥配置

> **不含任何真实密钥值。**

### 6.1 核心

| 变量 | 默认 | 作用 |
|---|---|---|
| `DY_CONSOLE_HOST` | `127.0.0.1`（有 `PORT` 时 `0.0.0.0`） | 监听地址 |
| `DY_CONSOLE_PORT` | `8848` | 端口 |
| `PORT` | — | 覆盖端口（云托管常用） |
| `DY_CONSOLE_AUTH` | — | `0` 关闭鉴权，**仅本地调试** |
| `DY_CONSOLE_TOKEN` | — | 覆盖 token 来源 |
| `DY_CONSOLE_NO_BRIDGE` | — | 禁用桌面桥接 |
| `DY_CONSOLE_INJECT_TOKEN` | 已废弃（2026-11-05 注入逻辑已删） | 曾经：启动时注入 token 到前端 |

### 6.2 功能

| 变量 | 默认 | 作用 |
|---|---|---|
| `IM_WS_RETENTION_DAYS` | `7` | 帧库保留天数 |
| `IM_WS_MAX_ROWS` | `200000` | 帧库行数上限 |
| `IM_WS_MASK_PII` | `1` | 帧库 PII 脱敏 |
| `IM_WS_MASK_UIDS_ONLY` | `0` | 只脱 uid 保留正文 |
| `IM_WS_RAW_SAMPLES` / `IM_WS_RAW_SAMPLE_DIR` | — | 原始帧采样（**含明文凭据，慎开**） |
| `IM_WS_MESSAGES_DB` / `DY_IM_DB_PATH` | — | IM 消息库路径 |
| `DY_RECORD_DIR` | — | 录像目录 |
| `DY_ABOGUS` | — | a_bogus 覆写 |
| `DY_MSTOKEN` / `DY_MSTOKEN_MARGIN_H` / `DOUYIN_MS_TOKEN` | — | msToken 注入与轮换余量 |
| `LIVE_PUSH_URL` / `LIVE_PUSH_FFMPEG` / `LIVE_PUSH_AUDIO` / `LIVE_MATE_STORE` | — | 直播推流 |
| `CONSOLE_CHROME_PATH` / `GOOGLE_CHROME_PATH` | — | Chrome 路径 |
| `DY_DEPLOY_HOST` / `_PORT` / `_USER` / `_PASS` / `_KEY` / `_HOSTKEY` / `_URL` | — | 部署凭据（`scripts/_deploy_env.py` 约定） |

### 6.3 密钥与凭据配置

| 资产 | 位置 | 保护 |
|---|---|---|
| 管理员 token | `console/data/console.token` | `console/data/` 整目录 gitignore |
| SaaS 签名密钥 | 同上，或 `console/data/saas_secret.key` | 后者随机生成、0600；**已移除源码静态回落常量** |
| 账号 cookie | `console/data/accounts.json` | **Fernet 加密**（`cryptobox.py`） |
| 账号库备份 | `accounts.json.bak` | 每次保存前生成 |
| 单实例锁 | `console/data/console.lock` | 端口 + PID |
| 部署凭据 | 环境变量 `DY_DEPLOY_*` | 不入库；缺失即退出，无默认密码 |

**外部服务**：抖音开放平台（web 扫码 / IM API / 直播 API）、DeepSeek（`kind=deepseek_web`，curl_cffi + wasmtime 求 PoW）、GitHub（插件市场）、可选 LLM（`llm_router.py` 多供应商）。

---

## 7. 已知坑、历史决策、不要改的地方

### 7.1 必须知道的坑

| 坑 | 后果 | 原因/对策 |
|---|---|---|
| **纯协议模式发信必 KICK** | 作废整个会话 | 默认禁用，需显式 `im.allow_protocol_send` |
| **回退路径本身有害** | 页面回退会 KICK | 该路径已移除（`6a52b14`） |
| **SQLite 匿名 `?` 绑定错位** | "Incorrect number of bindings" | 必须用显式 `?N` |
| **SQLite 关键字可用任意空白分隔** | `UPDATE\n` 绕过只读闸，实测真能改数据 | 关键字匹配必须用**词边界正则** `\b` |
| **缺 `cryptography` 直接崩** | `import console.api` 即 ModuleNotFoundError | requirements.txt 已注明 |
| **二维码有效期仅 60 秒** | 扫到过期码 | 过期自动换码，务必扫最新 |
| **轮询限流 5 次/分钟/IP** | `error_code=7` | 退避 60s→120s→240s |
| **单实例锁必须在 import api 前拿** | 第二实例碰坏共享状态 | `run.py` 先拿锁再 import |
| **干净 checkout 少 5 个测试** | CI 绿但没验 emoji / a_bogus | 依赖 `console/data/im_emoji_map.json` 与 `_work/` bdms SDK，均不入库 |
| **前端产物不入库** | — | **刻意设计**（引入 Vite 起就排除） |

### 7.2 `scripts/` 是白名单制（易误解）

`.gitignore` 里 `scripts/*` 整目录忽略，只放行 6 个**已确认凭据外置**的文件：

```
!scripts/live_autopush.py
!scripts/_deploy_env.py          # DY_DEPLOY_* 环境变量
!scripts/deploy_to_server.py
!scripts/purge_secrets_history.sh
!scripts/patch_remove_unused_isadmin.py
!scripts/patch_remove_unused_useauth.py
```

**明确不能解禁**（`.gitignore` 内已标注原因）：
`verify_mall_features.py`（硬编码 ADMIN_TOKEN）、`remote_ssh.py` / `run_remote_code.py` / `probe_server.py` / `check_remote_*.py` / `reset_suimi_pwd.py`。

解禁新文件前必须确认：① 无硬编码 password/token/密钥/服务器地址；② 凭据走环境变量。

### 7.3 历史决策

- **WebSocket 优先于 HTTP 轮询** —— 降低风控触发率。
- **多代发信链路并存** —— 每代风控表现不同，降级是**能力**不是技术债。
- **SQLite 而非 Postgres** —— 单机零运维；用单实例锁绕开并发写限制。
- **插件只读 SQL 闸** —— 插件能读不能写；用词边界正则而非字符串匹配。
- **`dry_run` 优先于一切** —— 发送类接口第一层闸永远是 dry_run。

### 7.4 不要改的地方

| 位置 | 原因 |
|---|---|
| `console/api.py` 的 `_im_send_gate` 层序 | ADR-A 固定，改了破坏状态码契约 |
| `console/boolq.py` 的 `as_bool` | ADR-B 刻意**拒绝** `"yes"/"no"/"on"/"off"` |
| `console/store.py` 的 `_rewrite_tenant_sql` 显式 `?N` | 见 §3.3 |
| `console/run.py` 的锁获取顺序 | 必须早于 `import console.api` |
| `console/cryptobox.py` | 加密格式变更 → 存量账号库无法解密 |
| `protocol/` 下的签名原语 | 逐字节复刻 HAR 的结果，改动即失效 |
| `extract/` 目录 | 第三方提取物，含 node_modules |
| `ruff.toml` 的 `per-file-ignores` | 逐条豁免的存量问题，别随手删 |
| `console/plugins/installed/` | 运行期安装的插件 |

---

## 8. 当前 TODO、未完成事项、最近改动重点

### 8.1 立即待办（唯一阻塞项）

**261 个文件在 index 里，尚未 commit。** push 后 CI 才会真正跑起来。

```bash
git commit -m "chore(repo): 纳入 CI 基础设施与测试资产; 排除含凭据的文档与个人二维码"
git push
```

### 8.2 最近改动重点（2026-11）

| 领域 | 内容 |
|---|---|
| 租户隔离 | 43 表加 `account_id`/`owner_id`；SQL 改写器；`library_items` 唯一键重建 |
| SQL 安全 | 插件只读闸改词边界正则，堵 `UPDATE\n` / `DELETE\n` |
| SSRF | `proxy_stream` 复用 `_host_permissions_ok` + DNS rebinding 第二道闸（含 CGNAT 段） |
| 密钥 | 移除 `user_auth` 静态回落常量 → 随机持久化 + 落盘失败拒绝启动 |
| 布尔解析 | 21 处裸 `bool()` → 严格解析；Pydantic 模型加 `BeforeValidator` |
| 数据治理 | `_maintenance_loop`：先 rollup 再 prune（顺序不可反） |
| PII | `im_ws_store` 落库前脱敏（uid + 正文 + protobuf 等长掩码） |
| live 族 | 租户作用域、凭据脱敏 `redact`、带上限的录像清理 |
| CI | 4 job；**文件本身此前未入库，现已纳管** |
| 版本控制 | 261 文件纳管；`scripts/` 白名单；2 个敏感文件排除；1 个测试条件跳过 |

### 8.3 未完成事项

**需要业务决策**
- **数据保留策略** —— 现按 `prune` 既定语义（原始 30 天 / 事件日志 90 天 / 聚合 365 天）。是否永久保留原始数据待定。

**明确留下的技术债**
- **仓库卫生（R-32）** —— `.git` 15 GB；`extract/app/node_modules/` 仍被跟踪（47 个文件有未提交改动）。清理需 `git rm -r --cached` + 历史重写。
- **插件非真沙箱** —— 主进程 `exec_module` 执行，`sandbox_timeout_s` / `sandbox_mem_mb` 无执行器。
- **SSRF 的 TOCTOU 窗口** —— 校验解析结果与实际连接解析结果可能不同。
- **审计 payload 含凭据片段（R-26）** —— 需字段级脱敏改造。
- **多连接写同一文件（R-16）/ 63MB 库迁移阻塞（R-17）**。

完整清单见 `docs/AI_PROJECT_ANALYSIS.md`。

---

## 9. 关键文件清单

### 9.1 核心后端

| 文件 | 一句话说明 |
|---|---|
| `console/api.py` | FastAPI 全部路由与生命周期（12,755 行 / 325 路由），上帝文件 |
| `console/store.py` | SQLite 写入队列、批量提交、租户 SQL 改写、数据治理（3,775 行） |
| `console/accounts.py` | 多账号管理、cookie 存储、签名物料派生、`client_for` 租户校验 |
| `console/collector.py` | 房间采集器 `RoomCollector` + `CollectorManager` 账号热重绑 |
| `console/plugin_host.py` | 插件沙箱：只读 SQL 闸、SSRF 闸、插件生命周期 |
| `console/user_auth.py` | SaaS 会员等级、PBKDF2 密码、HMAC Token、四级配额 |
| `console/audit_log.py` | 审计日志写入与保留策略 |
| `console/http.py` | 共享异步 HTTP 连接池（超时/并发闸） |
| `console/singleton.py` | 单实例文件锁（端口 + PID） |
| `console/cryptobox.py` | Fernet 凭据加解密（账号库） |
| `console/boolq.py` | ADR-B 严格布尔解析 `as_bool` |
| `console/settings.py` | 分层配置（`allow_write` / `kill_switch` 等安全开关） |
| `console/run.py` | 启动入口：单实例锁 → lifespan 包装 → uvicorn |
| `console/desktop.py` | pywebview 桌面壳 |
| `console/protocol_login.py` | 纯协议扫码登录 + 短信验证；`_make_abogus` 依赖 `_work/` SDK |

### 9.2 私信族

| 文件 | 一句话说明 |
|---|---|
| `console/im.py` | IM 协议主体：会话列表、历史消息 |
| `console/im_ws.py` | IM WebSocket 长连接 + 帧分析 `analyze_raw` |
| `console/im_ws_store.py` | 帧库批量落库（WAL/TTL/行数上限/PII 脱敏） |
| `console/im_send.py` | 发信核心：签名头注入、多传输层降级 |
| `console/im_desktop.py` | PC 客户端身份链适配 |
| `console/im_proto.py` / `im_resp.py` | protobuf 编解码与响应解析 |
| `console/im_limits.py` / `im_reply.py` | 限流策略与自动回复 |
| `console/pc_session.py` | PC 客户端 cookie 导入（DPAPI + AES-GCM） |

### 9.3 直播族（16 模块）

| 文件 | 一句话说明 |
|---|---|
| `console/live.py` | 直播协议主体（1,751 行） |
| `console/live_hub.py` | 全站共享弹幕轮询（单账号，多房间复用） |
| `console/live_recorder.py` | 录像器（ffmpeg 子进程、磁盘治理、保留期清理） |
| `console/live_bridge.py` | 直播伴侣桌面桥接 |
| `console/live_push.py` | 推流：凭据脱敏 `redact`、命令行构造 |
| `console/live_rank.py` | 人气榜采集（已加租户作用域） |
| `console/live_follow.py` | 开播检测 → 自动录制 → 加入监控 |
| `console/live_bus.py` / `live_ws.py` | 直播事件总线与 WebSocket |

### 9.4 前端

| 路径 | 一句话说明 |
|---|---|
| `web/src/api.ts` | 后端 API 封装 + token 注入 |
| `web/src/AuthContext.tsx` | 登录态与角色（admin/user） |
| `web/src/AccountContext.tsx` | 当前账号上下文（多账号切换） |
| `web/src/pages/` | 34 个页面（Dashboard/Accounts/Live/IM/Library/Admin*） |
| `web/src/components/` | 43 个组件（DanmakuStream/LivePlayer/ConversationList 等） |
| `web/src/i18n/` | 多语言（10 个分域文件） |
| `web/scripts/check-i18n.mjs` | i18n 键完整性审计（CI 会跑） |
| `web/scripts/check-stale-artifacts.mjs` | 过期产物拦截（prebuild 会跑） |

### 9.5 测试与基础设施

| 路径 | 一句话说明 |
|---|---|
| `conftest.py` | 全局离线守卫：拦 httpx/requests/curl_cffi/websockets 出网 |
| `pytest.ini` | `testpaths=tests`、`pythonpath=.`、默认排除 network 标记 |
| `ruff.toml` | 收窄的 lint 规则 + 逐文件存量豁免 |
| `.github/workflows/ci.yml` | 4 job CI（本版才首次入库） |
| `.gitignore` | 敏感资产隔离 + `scripts/` 白名单（注释里写明每个排除原因） |
| `scripts/deploy_to_server.py` | 服务器直传（备份 3 份 + 自动回滚） |
| `scripts/_deploy_env.py` | 部署凭据外置约定（`DY_DEPLOY_*`） |
| `Dockerfile` / `docker-compose.yml` | 容器化（端口 1635，healthcheck 打 `/api/health`） |
| `tests/test_protocol_login_offline.py` | 含 `_abogus_sdk_available()` 条件跳过（依赖 `_work/`） |
| `tests/test_tenant_isolation.py` | 租户隔离回归（跨租户必须 403/404） |

---

## 10. 新 AI 接手时最容易误解的 10 个点

### ① 「CI 是绿的，说明全都验过了」
不一定。干净 checkout 会 skip 5 个（4 个 emoji + 1 个 a_bogus），因为依赖 `console/data/im_emoji_map.json` 与 `_work/` 的 bdms SDK —— 两者都刻意不入库。这两块只能在装了本地资产的机器上验。

### ② 「`console/data/` 是源码的一部分」
错。整目录是**运行期数据**（DB / 加密账号库 / token / 帧库），gitignore 排除。任何"读一下 data 目录"的需求都要走配置项。

### ③ 「改 `api.py` 就是加个路由」
`api.py` 12,755 行、325 路由，同一功能**散落在多处**（`live_chat_send` 与 `im_send` 各有自己的 confirm 解析）。加功能前先搜全所有同义端点。

### ④ 「布尔参数用 `bool()` 转一下就行」
错。`bool("false")` 是 **True** —— 实测曾导致"确认"被绕过直接发出公网评论。安全相关布尔一律走 `_as_bool_or_400`，非法值返回 400，不能静默改变语义。

### ⑤ 「SQL 里加个 `WHERE account_id = ?` 就行」
错。租户隔离是**SQL 改写器**统一做的，手工加过滤会与改写器打架；且改写器内部**必须用显式 `?N`**。

### ⑥ 「插件能读数据就够了，加个只读检查」
要用**词边界正则**。SQLite 允许任意空白当关键字分隔符，`UPDATE\n` 能从子串匹配的缝里钻过去 —— 实测真能改数据。

### ⑦ 「发信有 bug，换个传输层试试」
三代并存是有原因的：纯协议必 KICK，页面 post_protobuf 受 CORS 限制，CDP 改写是主力。**降级是能力不是技术债**，随手换协议会作废会话。

### ⑧ 「`dry_run` 是个可选参数」
不是。它是第一层闸，缺省 True。真发需要 `dry_run=false` **且** `confirm=true` **且** `allow_write=true` **且** `kill_switch=false` **且**在授权名单 —— 五层顺序固定。

### ⑨ 「采集表会自己清理」
以前不会 —— `prune()` 与 `rollup_room_1m()` 都**曾经没有调用点**。现接在 `_maintenance_loop` 上，但**顺序不可反**：先 rollup 再 prune，反了聚合数据源已被删。

### ⑩ 「`scripts/` 里都是可以直接跑的工具」
`scripts/` 是**白名单制**：整目录 gitignore，只有 6 个凭据外置的脚本入库。仓库里能看到的脚本 ≠ clone 后能拿到的脚本；反之本地 `scripts/` 里有大量含凭据的运维脚本，**不要随手 add**。

---

## 附 A：数据来源与核对状态

全部于 2026-11-06 在当前工作区实测：

| 指标 | 值 | 核对方式 |
|---|---|---|
| 后端总行数 | 63,413 | `wc -l console/*.py` |
| `api.py` 行数 / 路由 | 12,755 / 325（GET153 POST145 DELETE12 PATCH11 PUT4） | `wc -l` + 装饰器计数 |
| `store.py` 行数 | 3,775 | `wc -l` |
| 数据库表 | 43（27 带 `account_id`，5 带 `owner_id`） | `pragma table_info` 逐表扫描 |
| 测试文件 | 65 | `tests/test_*.py` |
| 前端页面 / 组件 | 34 / 43 | 目录计数 |
| 测试基线（工作区） | 739 passed / 1 skipped | `pytest -q` 实跑 |
| 测试基线（干净 checkout） | 734 passed / 6 skipped | `git checkout-index` 导出后实跑 |
| index 文件数 | 3,525 | `git ls-files` |
| 待提交文件 | 261 | `git diff --cached --name-only` |
| `.git` 体积 | 15 GB | `du -sh .git` |
| docs 文档 | 25 | `docs/*.md` |

⚠ **快照**。代码持续演进，数字会漂移。

---

## 附 B：接手第一天建议做的事

1. 读 `README.md`（边界声明 + 快速开始）+ 本文档。
2. 读 `docs/AI_PROJECT_ANALYSIS.md` 的"已修复"表 —— 里面大部分坑已被填，别重复劳动。
3. 确认 261 个文件已 commit 并 push，再首次查看 CI 真实结果。
4. 跑一次 `venv\Scripts\python.exe -m pytest -q`（约 3.5 分钟，基线 739）确认环境正常。
5. 跑 `ruff check --no-cache .` 与 `cd web && npm run typecheck`。
6. 改代码前，**先在 `console/api.py` 里搜一遍同类端点** —— 这个项目的功能很少只存在于一个地方。
