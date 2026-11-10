# Douyin Console —— AI 项目分析报告

> 生成时间：2026-11-05
> 分析范围：项目根目录（`console/` `web/` `protocol/` `tests/` `scripts/` `tools/` `docs/` `.github/`）
> 方法：静态代码阅读 + 只读 SQLite 查询 + 4 个子代理并行深读
> **本次分析未修改任何既有代码文件**，本文件为新增文档。

---

## 0. 阅读须知：置信度标注

> **2026-11-05 更新**：本报告初版之后确认了部署形态为**多租户 SaaS**，
> 并据此完成了一轮安全修复。§7 的部分风险已由「已确认缺陷」转为
> 「已修复」，详见 **§0.1 已修复清单**。

### 0.1 已修复清单（2026-11-05）

| 编号 | 原风险 | 修复内容 |
|---|---|---|
| R-01 | 生产 root 密码硬编码在 13 个文件 | 新增 `scripts/_deploy_env.py`，凭据全部改环境变量读取；29 个脚本改造完毕，明文 IP/密码清零 |
| R-02 | 写操作默认全开 | `settings.py` DEFAULTS 收紧为保守值；新增 `migrate_defaults_on_v3` 反向迁移把存量危险值拉回安全 |
| R-03 | 部署上传私钥/主密钥 | `deploy_to_server.py` 过滤器改为 **`console/data/` 整目录排除**，实测 23 个文件全部正确排除 |
| R-04 | `comment_ai.resolve` 绕闸 | 补 `enabled` 检查（`require_approval` 豁免是 README 记载的人工放行设计，保留） |
| R-05 | `/api/llm/keys/reveal` 无管理员校验 | 补齐与删除端点同款的租户前缀校验 |
| R-09 | 跨租户越权 | `_account_or_409()` 统一收口 36 处调用点，改为按 ContextVar 租户身份解析；IM 三处发信端点改走该收口；`_aw()` 捕获 `PermissionError` 返回 403 |
| — | `/api/accounts/{id}/reveal` 无归属校验 | 补 `_verify_account_owner` |
| — | `im.allow_protocol_send` 不在 settings | 补进 DEFAULTS（False）+ 危险开关二次确认名单 |
| R-20 | 部署无回滚、健康检查不阻断 | 健康检查失败改为 `exit(1)`；新增部署前备份（保留 3 份）+ 健康检查失败自动回滚 |
| R-34 | token 注入文档债 | `render_index` docstring、`api.ts`、`docs/启动指南.md` 同步修正 |
| **R-08** | 插件只读 SQL 闸可被换行绕过 | `_read_only_sql` 的关键字匹配改为**词边界正则**（`\b` 覆盖换行/制表符），`UPDATE\n` / `DELETE\n` 变体全部堵死；新增 12 个用例 |
| **R-10** | `/api/media/proxy_stream` 完全无防护的 SSRF | 复用 `_host_permissions_ok` 挡内网/云元数据；新增 **DNS rebinding** 第二道闸（解析后逐 IP 校验，含 CGNAT 段）；改用异步 HTTP 池 |
| **R-11** | 数据层无租户隔离（43 张表全无 owner 列） | Store 层新增 `TenantScope` + SQL 改写器：带 `account_id` 的表按租户账号过滤，带 `owner_id` 的 5 张 PII 表按属主过滤；`library_items` 唯一键重建为 `(owner_id,kind,item_id)` |
| **R-13** | 配额与审计被桩成恒真 | 新增 `tests/test_user_quota.py`（19 个真实用例）+ `tests/test_http_layer.py`（14 个 HTTP 层用例） |
| **R-15** | `prune()` 无调用点、聚合表永不写入 | 新增 `_maintenance_loop`：先 `rollup_room_1m` 再 `prune`（顺序不可反） |
| **R-19** | `user_auth` 静态回落密钥 | 移除源码里的公开常量；改为随机生成 32 字节并持久化到 `saas_secret.key`，落盘失败则拒绝启动 |
| **R-23** | 帧库存明文私信 | `im_ws_store` 落库前脱敏（uid + 正文 + protobuf 数字段），可用 `IM_WS_MASK_PII=0` 关闭 |
| **R-25** | 缺索引导致全表扫 | 补 `ix_im_msg_conv_short` / `ix_coll_task_kind_state` / `ix_room_1m_acct_room` |
| **R-32** | 命名误导 | `remove_unused_admin.py` / `remove_unused_user.py` → `patch_remove_unused_isadmin.py` / `patch_remove_unused_useauth.py` |
| **CI** | 零 lint / 不跑前端构建 | 新增 `ruff.toml` + CI 4 job（pytest / ruff / typecheck+build / pip-audit） |
| **离线守卫** | 只拦 httpx | 补 `requests` / `curl_cffi` / `websockets` 三条（此前 13 处出网路径不受约束） |

**仍未修复**：
- **R-08 插件非真沙箱** —— 插件代码在主进程 `exec_module` 执行，`sandbox_timeout_s`/`sandbox_mem_mb` 无执行器。实现真沙箱工作量大且非本次范围，已在 docstring 写清风险。
- **R-16** 多连接写同一文件 / **R-17** 迁移在 63MB 库上的潜在阻塞 —— 需要单独规划。
- **R-21** 前端产物不入库 —— 已确认是**刻意设计**（`git log --all -- console/static` 为空，从引入 Vite 起就排除），真正的缺陷在 `docs/INFRLO_DEPLOYMENT.md` 的承诺与 CI 不跑 build。
- **R-26** 审计 payload 含凭据片段 —— 需要单独的字段级脱敏改造。
- **R-30** `bool()` 解析绕过确认 / **R-31** live 族检查与回滚失效。

---

本报告每条结论都带置信度标记，请据此决定是否采信：

| 标记 | 含义 |
|---|---|
| ✅ **实测** | 有代码行号 + 命令输出/数据库查询双重佐证 |
| 🟢 **高置信** | 完整读过实现逻辑，逻辑自洽，无反证 |
| 🟡 **推断** | 基于局部代码的合理推断，未跑通验证 |
| 🔴 **未验证** | 静态推导的漏洞/风险，**未做端到端复现**，请勿直接当结论用 |

「未验证」的三条典型：
- CTE-UPDATE 绕过只读 SQL 闸的实际落盘（已在内存 sqlite 复现 `UPDATE` 生效，未在生产 `console.db` 验证事务提交路径）
- `/__ucall` 免鉴权攻击链（静态推导，未端到端复现）
- `cryptography` 缺失时降级到自研 `hmac-ctr` 的实际部署情形

---

## 1. 项目概况

**Douyin Console** —— 本地抖音数据采集 / 直播分析 / 私信管理控制台。抖音 Web/PC 协议的逆向复刻工程，外加一个已改造为多租户 SaaS 形态的管理后台。

| 维度 | 实测值 |
|---|---|
| 后端 | FastAPI，`console/api.py` **540 KB / 12525 行 / 325 个路由** ✅ |
| 前端 | React 18 + TS 5.7 + Vite 6，**35 个页面 + 43 个组件** ✅ |
| 数据层 | SQLite，`console/store.py` **156 KB / 3334 行 / 43 张表** ✅ |
| 数据库 | `console/data/console.db` **63.12 MB**（page_count 16159，journal=wal，user_version=0，freelist=0）✅ |
| 测试 | **584 个用例**（514 基类 + 70 parametrize 展开）✅ |
| 运行时 | Python 3.13.14（venv），CI 用 3.12，Docker 用 3.13 |
| 仓库 | `.git` **15 GB**，3340 个跟踪文件（其中 2770 个在 `extract/app/node_modules/`）✅ |

**定位**：README 明示「仅用于自己账号、已授权数据和本地研究」。但 `docker-compose.yml` 把服务映射到 `1635:1635` 且 `DY_CONSOLE_HOST=0.0.0.0` —— **本机部署的安全假设与容器部署形态存在矛盾**（见 §7 风险 R-02）。

---

## 2. 技术栈

### 后端
```
FastAPI ≥0.115  ·  uvicorn[standard] ≥0.30  ·  httpx ≥0.27  ·  pydantic ≥2.7
websockets ≥12  ·  python-multipart  ·  cryptography ≥42（Fernet 凭据加密）
openpyxl ≥3.1（xlsx 导出）  ·  pywebview ≥5（桌面 GUI）
curl_cffi ≥0.7（TLS 指纹绕 WAF）  ·  wasmtime ≥20（跑 DeepSeekHashV1 PoW）
```

### 研究/逆向依赖（`requirements-research.txt`，非运行时）
```
pycryptodome ≥3.20（cookie 解密）  ·  playwright ≥1.45（UI 回归）  ·  openpyxl
```

### 前端
```
react 18.3 / react-dom  ·  react-router-dom 6.28（HashRouter）  ·  vite 6 / typescript 5.7
hls.js（直播 HLS）  ·  mpegts.js（FLV）  ·  marked + dompurify（Markdown 渲染）  ·  qrcode
```

### 外部服务依赖

| 外部 | 客户端 | 用途 |
|---|---|---|
| 抖音 Web API | `protocol/douyin_client_v5` + a_bogus 签名 | 全部业务数据源 |
| `imapi.douyin.com` | `im.py` / `im_send.py` | IM 只读 + 发信 |
| `chat.deepseek.com` | `curl_cffi` + wasmtime | DeepSeek 网页端 |
| `duckduckgo.com` | `websearch.py` | Web 助手联网 |
| `api.github.com` / `codeload.github.com` | `plugin_market.py` | 插件导入 |
| 16688 开放平台 | `merchant_16688.py` | 商家供货采购 |
| `127.0.0.1:8017` | `live_bridge.py` 托管 | 大肥鱼 TTS 播报 |
| `live.douyin.com` | Playwright / Chromium | 弹幕真实 UID、缩略窗、房间解析 |

---

## 3. 启动流程

### 3.1 入口文件清单

| 入口 | 命令 | 作用 |
|---|---|---|
| `console/run.py` | `python -m console.run` | **主服务入口**。锁 → import api → 包 lifespan → uvicorn |
| `console/desktop.py` | `python -m console.desktop` | 桌面 GUI 入口。子进程拉 uvicorn + pywebview 窗口 |
| `console/api.py` | `console.api:app` | FastAPI 应用实例（`app = FastAPI(..., lifespan=lifespan)` @L444），非直接执行入口 |
| `console/auth_live.py` | `python -m console.auth_live` | 交互式登录（驱动真实登录页处理 2046 风控） |
| `console/auth_qr_browser.py` | `python -m console.auth_qr_browser` | 扫码登录（`--headless` 可无头） |
| `console/pc_session.py` | `python -m console.pc_session` | PC 客户端 cookie 导入（DPAPI 解密） |
| `console/capture_cli.py` | `python -m console.capture_cli` | 抓包 CLI |
| `console/im_resp.py` `console/ms_token_algo.py` `console/signer_trace.py` `console/pb_probe.py` | 各自 `__main__` | 调试探针 |
| `scripts/live_autopush.py` | `python scripts\live_autopush.py` | 直播伴侣直推守护（`一键直推.cmd` 调用，**唯一白名单脚本**） |
| `protocol/*.py`（32 个带 `__main__`） | 各自 | 协议逆向探针：a_bogus、cookie 解密、douyin_client v1–v5、VM 反汇编 |

**进程模型**：仅 `run.py` / `desktop.py` 是真正的"服务入口"，其余 `__main__` 均为一次性 CLI 或研究脚本。

### 3.2 WebUI 启动链路

```
python -m console.run
 │
 ├─ 1. sys.path.insert(项目根)
 ├─ 2. 读环境变量 DY_CONSOLE_HOST / PORT / DY_CONSOLE_PORT(8848)
 ├─ 3. ★ singleton.acquire(port)   ← 必须在 import console.api 之前
 │     跨平台文件锁 console/data/console.lock；抢不到 → exit(2)
 ├─ 4. from console.api import app   ← 触发全部模块级 import
 ├─ 5. 包装 lifespan：追加 mstoken 自动轮换守护
 │     （Starlette 1.8 已移除 on_startup，只认 lifespan_context）
 ├─ 6. auth.startup_banner()  ← 触发生成 console.token（0600 意图）
 ├─ 7. 若 host≠本机 且 鉴权关闭 → 打印"高危裸奔"警告
 └─ 8. uvicorn.run("console.api:app", reload=False)
```

### 3.3 lifespan 启动序列（`api.py:128-440`，14 步）

```
① st = get_store() → st.start()          SQLite 写入协程队列启动
② Settings(st).load()                    合并 DB 存储值 + DEFAULTS
③ await sg.migrate_defaults_on_v2()      ★ 一次性把旧默认翻成"全 ON"（见 §7 R-02）
④ get_supervisor() → apply_settings()    任务监管器；sg.on_change 热更新钩子
⑤ open_http(max_concurrent, max_connections)  共享连接池（32 连接）
⑥ Alerter + alerts.rules 落库 → set_alerter()
⑦ 遍历 enabled 账号：client_for → CollectorManager → bind → restore → apply_default_rooms
⑧ LLM 三件套：LLMRegistry(key=master.key) → LLMRouter(8 参数) → set_router
                → DeepSeek 适配器 → _llm_probe_loop 后台任务
                → _ensure_default_deepseek_proxy（自动注册 8761 反代模型）
                → AIAnalyzer + AIScheduler.start() → CommentAI + AIChat
                → comment_ai.run_forever() 后台扫描
⑨ 插件框架：EventBus(500 环形缓冲) → PluginManager → pm.restore()
⑩ _schedule_loop() 后台定时任务
⑪ LiveRecorder.start()        ffmpeg 录制器
⑫ FollowManager.start()       开播检测
⑬ live_rank.get_hub().ensure_started()   人气榜预热
⑭ live_bridge.get_host().ensure()        大肥鱼宿主 8017（10s 超时，失败只告警不阻断）
     ─── yield（服务可用）───
⑮ 逆序清理：schedule_task.cancel → follow.stop → recorder.stop → live_rank.stop
              → mgr.stop_all → pm.stop_all → sup.stop_all → LiveHub.stop_all_hubs
              → live_browser.shutdown → live_bridge.stop → im_ws.stop_all_clients
              → verify_official.stop → ai_scheduler.stop → comment_ai_task.cancel
              → ds_web.close → st.flush() → close_http() → st.close()
```

### 3.4 桌面入口（`console/desktop.py`）

```
python -m console.desktop [--width --height --port --path --debug --no-auth --url-only --no-restart]
 │
 1. argparse 解析
 2. ★ stop_existing()  "双击=重启"：停旧进程树 + 清锁文件 + 清僵尸 uvicorn
      （先优雅 taskkill，1.5s 后 /F 强杀；校验 /api/health 的 db.path 指向本项目才动手）
 3. acquire_lock()  拿不到 → return 3
 4. resolve_token() → free_port() → Backend(port).start()
      ★ 子进程: [sys.executable, -m, uvicorn, console.api:app]
        不用 uvicorn.Server.run()（信号处理器需主线程）
        stderr=STDOUT 不用 PIPE（Windows 管道缓冲 64KB 会卡死事件循环）
 5. backend.wait() 健康探测（LISTEN ≠ 可用）→ publish_lock(port, token)
 6. build_url() → http://127.0.0.1:{port}/#token=..&path=/..
 7. webview.create_window() + webview.start()
      finally: backend.stop() + release_lock()
 8. 后台 watcher 线程 monitor()：后端假死则关窗口
```

### 3.5 中间件栈与依赖注入

**中间件（注册顺序 = 由内到外）**
```
CORSMiddleware            ← 外层，OPTIONS 预检直接短路
  └─ TokenAuthMiddleware  ← 内层，纯 ASGI（零包装 SSE）
      └─ 路由 / SPA fallback
```
`add_middleware` 先注册者在内层，故 TokenAuth 在 CORS 内层 —— 401 回升时能被 CORS 补跨域头。`CORSMiddleware` 仅放行 `localhost:5173` / `127.0.0.1:5173`（Vite dev proxy）。

**鉴权链（`TokenAuthMiddleware.__call__`）**
```
OPTIONS                          → 放行
白名单路径 _is_public_path        → 放行（但若带 token 仍解析出 user 挂到 scope）
DY_CONSOLE_AUTH ∈ (0,false,off,no) → 降级，直接挂 admin
取 token: Authorization: Bearer / X-Console-Token / (仅录像路由) ?token=
  → hmac.compare_digest 匹配管理员 token → admin
  → token 以 "saas." 开头 → verify_user_token() → 租户用户
  → _verify_zero_trust_access()：零信任分级拦截，不通过 → 403 + 记审计
  → 审计：包装 send 捕获状态码，finally 里 _dispatch_auto_audit
```

**豁免路径**：`/api/health`、`/healthz`、`/api/auth/login|register|status`、`/verify-official*`、`/api/verify/slider*`，GET 的 `/api/ads/slots*` `/api/self_products*` `/api/mall/config`，以及**所有非 `/api` 前缀路径**。`/docs` `/redoc` `/openapi.json` **不豁免**。

**零信任分级**（`_verify_zero_trust_access`）
- `role == "admin"` → 全量特权
- 非 admin 禁：`/api/admin/` `/api/settings` `/api/plugins` `/api/alerts` `/api/capability` `/api/merchant/`
- VIP 门槛：`batch_scrape`(VIP1) `export_csv`(VIP1) `live_record`(VIP2) `live_monitor`(VIP1) `im_bot`(VIP2)
- `/api/ai/` `/api/llm/` `/api/comment_ai/` → **所有登录用户直接放行**

**DI 模式：`FastAPI Depends` 全库零使用** ✅ 实测
全部靠 模块级单例 + `_state` 字典（**26 个键**）+ `ContextVar`：
- `_state` 键：`store` `settings` `supervisor` `http` `_data_dir` `alerter` `manager` `default_rooms_startup` `llm_reg` `llm_router` `ds_web` `_probe_task` `ai_analyzer` `ai_scheduler` `comment_ai` `ai_chat` `comment_ai_stop` `comment_ai_task` `plugin_bus` `plugin_manager` `schedule_task` `recorder` `follow` `live_rank` `live_host` `auto_replier`
- getter：`_store()` `_settings()` `_sup()` `_lreg()` `_lrt()` `_pm()` `_al()` `_analyzer()` `_recorder()` `_mgr(account_id)` `_account_or_409(account_id)` —— 幂等惰性初始化 + 回填 `_state`
- 用户上下文：`TokenAuthMiddleware` 写入 `scope["state"]["user"]` + `current_user_var` ContextVar

**路由注册**：`include_router` 只注册 3 个（`live_rank` / `live_push` / `live_cast`）；另 3 个子路由模块共 15 个端点；其余 322 个是 `@app.get/post` 直接挂在 `app` 上。

**静态分发**：**故意不用 `mount("/", StaticFiles)`**，改用单条 `@app.api_route("/{spa_path:path}", methods=["GET","HEAD"])` 自行分发。docstring 记录了三个坑：只 mount → `/accounts` 404；兜底放过 `/assets` → MIME 错误、React 静默不挂载、页面全白；留着 mount → 未知非 GET 路径全变 405、前端无限重试表现为"一直转圈"。

---

## 4. 模块依赖关系

### 4.1 全局依赖图

```mermaid
graph TD
    subgraph ENTRY["入口层"]
        RUN["console/run.py<br/>锁→import→uvicorn"]
        DESK["console/desktop.py<br/>子进程+pywebview"]
    end

    subgraph CORE["核心层"]
        API["console/api.py<br/>325路由 / 12525行"]
        AUTH["console/auth.py<br/>Token鉴权中间件"]
        SING["console/singleton.py<br/>单实例锁"]
    end

    subgraph DATA["数据层"]
        STORE["console/store.py<br/>43表 / 写入队列"]
        ACC["console/accounts.py<br/>账号+签名工厂"]
        UA["console/user_auth.py<br/>SaaS用户"]
        AUD["console/audit_log.py<br/>审计"]
        CRY["console/cryptobox.py<br/>Fernet加密"]
    end

    subgraph BIZ["业务域"]
        IM["im*.py (12文件)"]
        LIVE["live*.py (17文件)"]
        AI["ai*.py / llm_*.py"]
        PLUG["plugin_*.py (4文件)"]
        COL["collector.py"]
        FEAT["features.py"]
    end

    subgraph INFRA["基础设施"]
        SCH["scheduler.py"]
        HTTP["http.py"]
        EVT["events.py"]
        SET["settings.py"]
    end

    subgraph EXT["外部协议"]
        PROTO["protocol/"]
        BROWSER["Playwright/Chromium"]
    end

    RUN --> SING
    RUN --> API
    DESK --> SING
    DESK --> API
    API --> AUTH
    API --> SET
    API --> STORE
    API --> SCH
    API --> HTTP
    API --> EVT
    API --> IM
    API --> LIVE
    API --> AI
    API --> PLUG
    API --> COL
    STORE --> CRY
    ACC --> CRY
    ACC --> STORE
    UA --> STORE
    AUD --> STORE
    COL --> HTTP
    COL --> EVT
    COL --> LIVE
    COL --> IM
    IM --> PROTO
    LIVE --> PROTO
    LIVE --> BROWSER
    AI --> CRY
    PLUG --> EVT
    FEAT -.-> API

    style API fill:#ffe0b2
    style STORE fill:#c8e6c9
    style AUTH fill:#ffcdd2
```

### 4.2 关键反向依赖（改一处会波及多处）

| 被改模块 | 直接依赖方 |
|---|---|
| `console/store.py` | **几乎所有模块**（唯一数据真源） |
| `console/accounts.py` | `api` `im*` `live*` `collector` `plugin_host` |
| `console/auth.py` | `api`（中间件）· `user_auth`（`verify_user_token`） |
| `console/scheduler.py` | `api`（lifespan）· `collector` · `plugin_host` |
| `console/http.py` | `api` · `plugin_host`（`ctx.http_get`）· `live*` |
| `console/events.py` | `plugin_host` · `api` · `collector` |
| `console/settings.py` | `api` · `scheduler` · `comment_ai` · `im_reply` · `plugin_host` |
| `console/cryptobox.py` | `accounts` · `llm_registry` · `llm_router` |
| `console/collector.py` | `api` · `live_hub` · `live_recorder` · `live_follow` |

---

## 5. 核心业务链路

### 5.1 抖音数据采集链路

```
采集器启动（lifespan 第 ⑦ 步）
  CollectorManager.bind(client, acct) → 每房间 RoomCollector
     │
     ├─【HTTP 轮询】_cycle_once()  每 15s
     │     webcast_async → live.room_enter / gift / rank
     │     └─ _persist_chat()
     │           ├─ store.write_room_sample(...)      采样时序
     │           ├─ store.write_danmaku(dm_rows)       弹幕明细
     │           │    msg_id 缺失 → sha1(room|uid|content|ts|nick) 兜底
     │           └─ store.write_gift_events/live_gifts 礼物
     │
     └─【WS 旁听】_run_ws(stream)  实时
           live_ws → Playwright 打开 live.douyin.com → 旁听 /webcast/im/push/v2/
           └─ _persist_ws_cycle()
                 ├─ _flush_ws_chats()
                 └─ store.write_room_sample(...)
                       │
                       ▼
        store.submit(sql, args) → asyncio.Queue
              │  BATCH_SIZE=200 / BATCH_LINGER=1.0s
              ▼
        _writer_loop → _flush() → executemany → commit
              │  （每组语句独立事务；失败 → rollback + 死信文件）
              ▼
           console.db  (43 表, 63.12 MB)
              │  store.query / query_one（RLock 保护）
              ▼
      api.py 路由 → HTTP JSON → web/ 前端
```

### 5.2 IM 私信链路

```
只读侧：
  /api/im/sync → IMClient.conversations() → imapi.douyin.com
  → protobuf 信封 Request{cmd=200/301/2005/2006/2017, body=8}
  → store.write_im_conversations + write_im_messages

发信侧（三层闸门）：
  ┌─ API 层 _im_send_gate (api.py:4207)
  │    dry_run → confirm → allow_write → kill_switch → allow_protocol_send
  ├─ 库层 SendGate (im_send.py:98)
  │    confirm → kill_switch → allow_write → im.mode
  └─ send_text 内 (im_send.py:343/489/502)
       require_existing_conversation → allow_protocol_send → 配额预占
  │
  ▼
  im_store.reserve()  reserved → ok/error（三步，失败回滚）
  ▼
  IMSender.send() → HTTP POST /v1/message/send
     首选 CDP 页面通道（attested_page）→ 回退 HTTP 直连
  ▼
  im_resp.py 容错解析 → status / server_message_id
  ▼
  set_status('ok'|'error') → 释放/保留配额
```

### 5.3 AI 能力链路

```
用户请求
  ▼
api.py 路由（/api/ai/chat, /api/comment_ai/scan, /api/ai/analyze）
  ▼
ai_safety 三层闸门 ─── 输入分类 / 系统提示词 / 输出复检
  │  ⚠ comment_ai.resolve() 绕过此闸门（见 §7 R-04）
  ▼
LLMRouter.chat()
  ├─ budget_allows() 预算窗口
  ├─ reg.resolve_chain() → chain[:max_models]
  ├─ 串行模式：逐模型 → 每模型最多 max_keys_per_model 次取 key
  │    _pick_key() 过滤 state=='active' 且未冷却
  ├─ classify(status, body) 错误分类 → 换 key / 换模型
  ├─ _mark_key / _mark_model / _mark_provider 熔断与冷却
  │    key 冷却 60×2^fail，上限 30min；provider fail 5 次熔断 300s
  └─ 记账 llm_credentials / llm_models / llm_providers / llm_probe_log
  ▼
Provider 适配
  ├─ OpenAI 兼容（httpx）
  └─ DeepSeek 网页端（curl_cffi TLS 指纹 + wasmtime PoW）
  ▼
ai_context.to_prompt_block()  →  ai_report / ai_analyze 渲染
  ▼
store.write_* → ai_reports / ai_chat_messages
```

### 5.4 直播直推链路

```
一键直推.cmd
  ▼
scripts/live_autopush.py  无限循环，每 2s
  ├─ console_ready() 探测 127.0.0.1:8848/api/health
  ├─ live_push.read_push_target()
  │    %APPDATA%\webcast_mate\WBStore\roomStore.json   ← 明文 JSON，无加密
  │    → roomStore.settings.stream_url.rtmp_push_url
  ├─ living && !running → ensure_cast_window() 拉 Edge --app=.../whale-cast
  │                     → POST /api/live_push/start {fps:30, bitrate_kbps:4000}
  │                     → live_push.build_command() 组 ffmpeg argv
  │                        -f gdigrab ... -f dshow -i audio=... -c:v libx264 ... -f flv
  └─ finished/pause/prepare → POST /api/live_push/stop
```

### 5.5 登录链路（三条并行）

```
① 纯协议扫码（无浏览器）
   /api/auth/protocol/start → passport_qr.get_qrcode()（34 个签名参数）
   → 20s 轮询 /passport/web/check_qrconnect/  new→scanned→confirmed
   → 撞 error_code=2046 → protocol_sms.send_code → validate_code(XOR5-hex)
                          → 带 passport_mfa_retry_tag=1 重试
   → confirmed → 读 redirect_url 落地 cookie → accounts.json（SecretBox 加密）
   ⚠ 二维码有效期实测仅 60 秒；轮询限流约 5 次/分/IP

② 浏览器辅助扫码
   /api/auth/qr/start → auth_qr_browser（Playwright，headless 可选）

③ PC 客户端导入（推荐，IM 可用）
   /api/auth/pc/import → pc_session 读 %APPDATA%\douyin\Network\Cookies
   → DPAPI + AES-GCM 解密 → passport heartbeat + IM get_list(limit=1) 只读校验
   → 通过后按 uid 合并到现有账号
   ⚠ 抖音 imapi.douyin.com 只接受 PC 客户端签发的 sessionid
```

### 5.6 插件生命周期

```
discover()  扫 install_dir 的 <id>/manifest.json
   └─ plugin_manifest.validate_manifest()  纯校验
   └─ plugin_market: trust_source / require_ai_review / sha256 完整性
                     （⚠ /api/plugins/install 路径只做 validate_manifest）
load()      _import_entry()  importlib.util.spec_from_file_location + exec_module
            ⚠ 在主进程执行 —— 不是真沙箱
            → _build_instance() 探测 ENTRY_CANDIDATES
            → on_load
enable()    on_enable → _attach_subscriptions → _spawn_task（挂 TaskSupervisor）
            → ctx.require() 权限校验（full_trust 时直接放行）
```

---

## 6. 数据模型

### 6.1 四个独立 SQLite 库

| 库文件 | 大小 | 拥有者 | 表 | journal |
|---|---|---|---|---|
| `console/data/console.db` | **63.12 MB** | `store.py` + `user_auth.py` + `audit_log.py` | **43** | WAL ✅ |
| `console/data/im_send.db` | 20 KB | `im_store.py` | `im_send_log` | — |
| `console/data/im_ws_frames.sqlite3` | 172 KB (+wal 177 KB) | `im_ws_store.py` | 帧表 | — |
| `console/data/accounts.json` | 13.8 KB | `accounts.py`（**非 SQLite**） | SecretBox 文件级加密 | — |

⚠ **主库被三个模块用三个独立连接打开**（`store.py:931` timeout=30s、`user_auth.py:166` 10s、`audit_log.py:44` 10s），**三者不共享锁**。

### 6.2 表清单（43 张）

| 域 | 表 | 类型 |
|---|---|---|
| 设置/游标 | `settings`(KV) · `cursors`(断点续采) | 状态 |
| 账号 | `accounts` | ⚠ **已废弃**（明文 cookies 列，实测 0 行） |
| 直播采样 | `room_samples` · `room_1m`(聚合) · `danmaku` · `gift_events` · `live_gifts` · `rank_snapshots` · `lottery_snapshots` | 事实 + 聚合 |
| 直播运营 | `live_moderators` · `live_lottery_log` · `live_autodm_log` · `followed_anchors` · `anchor_live_sessions` · `recording_library` | 混合 |
| IM | `im_conversations` · `im_messages` · `im_auto_replies` · `im_reply_log` | 状态 + 事实 |
| 评论 AI | `comment_ai_targets` · `comment_ai_jobs` | 状态 + 事实 |
| AI/LLM | `llm_providers` · `llm_models` · `llm_credentials` · `llm_probe_log` · `ai_reports` · `ai_chat_sessions` · `ai_chat_messages` · `ds_web_sessions` | 状态 + 事实 |
| 库文件/任务 | `library_items` · `user_batch_tasks` · `user_batch_results` · `collection_tasks` | upsert + 关联 |
| 内容 | `aweme_stats` · `user_profiles` · `my_content` | 事实 + 缓存 |
| 商业化 | `ad_slots` · `self_products` | 状态 |
| 运维 | `settings` · `event_log` · `plugins` · `users` · `audit_logs` | 混合 |

**实测 Top 行数**：`danmaku` 62,453 · `live_autodm_log` 51,820 · `room_samples` 48,163 · `event_log` 24,367 · `im_messages` 10,166（10.84 MB，最大表）· `user_profiles` 6,911 · `aweme_stats` 4,975

**空表 5 张**：`accounts` · `library_items` · `rank_snapshots` · `llm_credentials` · `user_batch_results`

### 6.3 表关系

```
┌─ 账号真源 accounts.json (SecretBox 加密) ─┐
│  DB 内 accounts 表已废弃 (0 行)            │
└──────────────┬──────────────────────────────┘
               │ account_id (12位hex, TEXT)
  ┌────────────┼───────────┬────────────┬─────────────┐
  ▼            ▼           ▼            ▼             ▼
room_samples danmaku  live_gifts  im_conversations   cursors
48,163        62,453    178         672               83
  │            │                     │
  ▼            └──→ gift_events(645) │
room_1m(218)                      ▼
[聚合表, 实测从未被填充]     im_messages(10,166)
                                  │
                                  ├─ im_auto_replies(3)
                                  └─ im_reply_log(3, 防重 PK)

comment_ai_targets(account_id,aweme_id) ──aweme_id──→ aweme_stats.aweme_id
user_batch_tasks(task_id) ──→ user_batch_results ──→ library_items
```

⚠ **全库 0 条 FOREIGN KEY 约束**（实测遍历 43 表）。`SCHEMA` 首行的 `PRAGMA foreign_keys=ON` 因无 FK 声明而**完全无效**。关联完整性 100% 靠应用层维护。

### 6.4 Schema 演进机制

**不是版本化迁移脚本，是「启动时幂等自愈」**。`store.py:797` 注释明说"不使用 PRAGMA user_version"。

| 机制 | 位置 | 做法 |
|---|---|---|
| ① `CREATE TABLE IF NOT EXISTS` | `store.py:933` | 新表自动建；**已存在的表结构不更新** |
| ② 账号维度重建 | `_migrate_account_dimension@1023-1091` | 7 张表加 `account_id` 改复合 PK → 新表+INSERT SELECT+DROP+RENAME，`BEGIN IMMEDIATE` |
| ③ `ALTER TABLE ADD COLUMN` | `store.py:937-959`（16 条） | `try/except sqlite3.OperationalError: pass` —— **靠吞异常实现幂等** |
| ④ 其他自愈 | `store.py:965-979` | 建索引；`DELETE FROM gift_events WHERE gift_name IS NULL` 清洗脏行 |
| ⑤ users 表字段扩展 | `_migrate_users_schema@173` | 6 个字段，同样吞异常 |

**新增字段的正确姿势（必须两步都做）**：
1. 在 `SCHEMA` 的 CREATE TABLE 加列 → 对新库生效
2. 在 `store.py:937-959` 的 ALTER 列表加同名语句 → 对旧库生效
**缺第 2 步则旧库静默缺列。**

**当前 63 MB 库实测**：7 张账号维度表 PK 全部匹配 → 全部 `continue`，**零重建零拷贝**；SCHEMA 与真实库无缺列漂移（`drift tables: 0`）。仅 `room_1m` 的 DB 实际列比 SCHEMA 多 5 列 → SCHEMA 文本已落后。

### 6.5 分页三套并存

1. **游标表**（`cursors` + `save_cursor/load_cursor@1267-1287`）—— 采集侧断点续采，key 形如 `posts:<sec_uid>`、`live_gift_ingest:<room_id>`
2. **键集分页**（`im_messages@1943-1994`）—— 复合游标 `(create_time, server_message_id)`，注释明确说明为何不用 OFFSET（"有新消息到达后边界会漂移"）
3. **OFFSET 分页** —— 其余列表接口，**仅 `library_list` 做了 limit 上界钳制（1000）**

### 6.6 SQL 注入面：无 ✅

`store.py` 10 处拼接、`api.py` 0 处 f-string SQL。f-string 仅拼**表名/列名/占位符**，来源全为代码内常量或 `sqlite_master` 白名单。所有用户输入一律 `?` 绑定。

唯一可利用项：`store.py:2637/2643/2666/2672` 的 `LIKE '%'+q+'%'` 未转义 `%`/`_` → 通配符注入到模糊搜索（**DoS 放大，非注入**）。

---

## 7. 风险点

按严重度排序。每条标注置信度。

### 🔴 R-01 · 生产 root 密码硬编码在 13 个文件 ✅ [已修复]

`124.222.166.87` + `root` + `zj980821.a` 逐字面量：

```
scripts/deploy_to_server.py:11-14   scripts/remote_ssh.py:10
scripts/run_remote_code.py:4         scripts/reset_suimi_pwd.py:6
scripts/probe_server.py:8            scripts/check_remote_logs.py:6
scripts/check_remote_users.py:6      scripts/check_groups_in_db.py:4
scripts/check_pinned.py:8            scripts/clean_and_sync.py:5
scripts/clean_and_sync_file.py:5     scripts/clean_remote_test_data.py:6
scripts/sync_group_msgs.py:4         scripts/verify_remote.py:5
```

**全部 `paramiko.AutoAddPolicy()` 不校验 host key** → 可被 MITM 劫持。
`remote_ssh.py` 是任意命令执行器：`python remote_ssh.py "任意 root 命令"`。
`.gitignore:118` 的 `scripts/*` 只是本地屏蔽，**不阻止阅读或复制**。

同源问题：`admin123456` 出现在 13 个文件；`verify_mall_features.py:12` 硬编码 `ADMIN_TOKEN`（48 字符）。

### 🔴 R-02 · 写操作默认全开，且与 README 矛盾 ✅ [已修复]

README:5 写"默认 `dry_run`，不会自动发私信/下单"，但 `settings.py` DEFAULTS 实际是：

```python
"security.allow_write": True      # settings.py:291
"im.kill_switch": False            # settings.py:212
"im.mode": "auto_full"             # settings.py:209
"im.auto_reply_enabled": True      # settings.py:217
"comment_ai.enabled": True         # settings.py:231
"comment_ai.dry_run": False        # settings.py:232
```

且 `migrate_defaults_on_v2()` 在**每次启动**把存量旧值也**强制**翻成 ON（`_MIGRATE_ON_V2@425-432`），包括用户手动设的保守值：
```python
("security.allow_write", False, True),
("im.kill_switch", True, False),
("im.auto_reply_enabled", False, True),
("im.mode", "draft", "auto_full"),
```
`security.allow_order` 永不动（唯一保留的保守项）。

**净效果**：只要有人打开 `im.allow_protocol_send`，其余闸门出厂即放行。而 `docker-compose.yml` 把服务映射到 `1635:1635` + `DY_CONSOLE_HOST=0.0.0.0`。

### 🔴 R-03 · 部署会把私钥与主密钥上传到公网服务器 ✅ [已修复]

`deploy_to_server.py:28-48` 的 `filter_tar` 只排除了 `accounts.json`/`console.token`/`im_desktop_state.json`/`console.db` 与特定后缀，**没覆盖 `console/data/` 其他文件**。实测会进 tar.gz：

| 文件 | 大小 | 敏感度 |
|---|---|---|
| `console/data/tg_key.pem` | 241 B | **EC 私钥明文** |
| `console/data/master.key` | 51 B | **Fernet 主密钥**（明文 `fernet:...`）→ 配合 accounts.json.bak 可离线解密 |
| `console/data/mstoken.json` | 564 B | 登录态 token |
| `console/data/protocol_profile.json` | 9 KB | 设备指纹 profile |

`.gitignore:31` 的 `*.pem` 只保护 git，**不保护 tar 包**。

### 🔴 R-04 · `comment_ai.resolve()` 绕过全部三道闸门 ✅ [已修复]

`comment_ai.py:568-596`（人工审批路径）直接调 `self._publish(...)`（L588），**不调 `_gate()`、不检查 `allow_write`、不检查 `dry_run`、不检查 `require_approval`**。
`test_comment_ai.py` 的 9 个用例**全打在 `scan()` 路径**，`resolve()` 零覆盖。

### 🔴 R-05 · `/api/llm/keys/{cid}/reveal` 无管理员校验 ✅ [已修复]

`api.py:2073-2095` 只校验 `confirm_tail`（后 4 位），**无 `role=="admin"` 判断**。
对比同文件 `api.py:2104-2106` 的删除路由**有** admin 校验 → 典型漏写。
`llm_registry.py` 零测试。**任何登录用户可取明文 API Key。**

### 🔴 R-06 · `im.require_human_confirm` 是空闸门 ✅

`im_send.py:110` 只把它**读进 status 字典**，`check()` 的校验链（L116-128）**从不检查它**；API 层 `_im_send_gate`（`api.py:4207-4233`）也没有这一层。

### 🔴 R-07 · 两套发送闸门语义漂移且无交叉测试 ✅

| | `api._im_send_gate` (api.py:4207) | `im_send.SendGate` (im_send.py:98) |
|---|---|---|
| `im.allow_protocol_send` | ✅ 有 | ❌ 无 |
| `im.mode` | ❌ 无 | ✅ 有 |
| 配额层 | ❌ 无 | ✅ 有 |
| `kill_switch` 读值 | settings | **代码里读 True（与 settings 相反）** |

`test_bool_contract.py` 只锁了 API 层 → SendGate 层可任意漂移。

### 🔴 R-08 · 插件沙箱不是真沙箱 ✅

`plugin_host.py:937-949` 用 `importlib.util.spec_from_file_location` + `exec_module` **在主进程内执行**；docstring:49-52 自承"不做真沙箱……同进程 Python 插件理论上能 `import os` 绕过一切"；`sandbox_timeout_s`/`sandbox_mem_mb` **只是配置位没有执行器**。

已装示例插件直接 import 宿主内部模块：`live-cart-analytics/plugin.py` 写 `from console.accounts import store`。

只读 SQL 闸 `_read_only_sql` 靠 `"insert "`/`"update "` **带尾空格**匹配 → `WITH c AS (SELECT 1) UPDATE\nt SET a=9` 可过 🔴（已在内存 sqlite 复现 UPDATE 生效，未验证生产落盘）。

### 🔴 R-09 · 跨租户越权三处缺口 ✅ [已修复]

- `POST /api/accounts/{account_id}/reveal@8462`：**无 `_verify_account_owner`**，直接 `store().get(account_id)` → **明文 cookie + sign_material**。`accounts.py:433` 的 `get()` 不做 owner 过滤。
- `GET /api/accounts/{id}/material@8018` · `.../tasks@7811` · `.../tasks/sync@7837` · `.../im_check@8141` · `.../im_session_diag@8181` · `.../im_session_clear@8243` —— 同样裸取，无 owner 校验（对比 `patch_account@7765` 用了 `_verify_account_owner`）。
- `POST /api/im/send@3455` / `send_to_uid@3627` / `send_bulk@3934`：`store().list()`（@3513/3693/3963）**无 owner 参数**，`store().default()`（@3520）会落到**全局默认账号**（可能是他人账号）。

**缓解**：`accounts.client_for()` **有** owner 校验（抛 PermissionError）→ 走 `_aw()`/`client_for()` 的端点是安全的。造成"部分端点安全、部分不安全"的不一致。

### 🔴 R-10 · SSRF：`/api/media/proxy_stream@9080` ✅

`url` 参数完全用户可控，只校验 `http://`/`https://` 前缀（@9088），随后 `requests.get(url, stream=True, timeout=20)` **由服务端代为请求**并把响应流回客户端 → 可打内网（`169.254.169.254`、`127.0.0.1:8848/api/...`）与云元数据端点。

### 🔴 R-11 · 凭据明文落盘 + Windows 权限失效 ✅

| 文件 | 实测权限 | 内容 |
|---|---|---|
| `master.key` | **0666** | 主密钥 → 解开 accounts.json 全部凭据 |
| `console.token` | **0666** | 控制台访问令牌 |
| `tg_key.pem` | **0666** | TG 客户端 EC **私钥明文** |
| `mstoken.json` | 0666 | msToken 明文（7 天有效） |
| `protocol_profile.json` | 0666 | 40+ 真实 cookie（passport_csrf_token / bd_ticket_guard_client_data / odin_tt / UIFID） |
| `im_desktop_state.json` | 0666 | 21 键完整 cookie jar（sessionid / sessionid_ss / sid_guard / odin_tt / d_ticket） |
| `accounts.json.bak` | 0666 | 账号库备份 |

Windows/NTFS 上 `os.chmod(0o600)` 不生效，`os.replace` 后 ACL 不继承 → **同机其他进程可读全部凭据**。

### 🔴 R-12 · 离线守卫只覆盖 httpx ✅

`conftest.py:56-57` 只 patch `httpx.HTTPTransport`。**不受约束的出网路径**：
- `console/protocol_login.py:21` → `curl_cffi.requests.AsyncSession`
- `console/api.py:9096` → `requests.get(...)`
- **28 处** `websockets.connect`（`im_ws.py:1794`、`im_send.py:662`、`im_desktop.py:1044`）

走这些路径的测试**可真实联网且不被拦**，也可能**真实发消息**。

### 🔴 R-13 · 配额与审计被桩成恒真 ✅

`test_parse_compat.py:854` 与 `test_parse_media_v5.py:432` 把 `consume_user_quota` monkeypatch 成 `(True, "", -1)`，`record_audit` 同样打成 no-op。
**SaaS 唯一的收费约束与审计链从不被验证**，计费/审计回归在 CI 上不可见。

### 🔴 R-14 · 无 HTTP 层测试 ✅

实测 `TestClient` 使用数 = **0**。324 条路由仅 43 个被直接当普通函数调用 → **鉴权中间件、DI、响应模型、异常处理、状态码映射全部绕过**，无端到端回归保护。

### 🟠 R-15 · 数据无限增长，`prune()` 从未被调用 ✅

`store.prune(raw_days=30)@3006` 实现了清理策略，但**全仓无调用点**。连带 `room_1m` 聚合表**从未被填充**（实测 218 行，最后更新 2026-10-17）。

实测数据从 10-17 起持续累积、**跨越 30 天窗口后仍未被清理**（若 prune 生效，10-17 数据此刻应已删除）。索引总占用 > 表占用的一半。

无 TTL/无清理的表：`danmaku` 62,453 · `live_autodm_log` 51,820 · `room_samples` 48,163 · `event_log` 24,367 · `im_messages` 10,166 · `user_profiles` 6,911 · `aweme_stats` 4,975 · `llm_probe_log` 1,359。

### 🟠 R-16 · 多连接写同一文件，无协调 ✅

三个独立连接打开同一个 `console.db`，**不共享 `threading.Lock`**。store.py 的"单写协程"瓶颈假设对后两者不成立；timeout 不一致（30 vs 10）易触发 `database is locked`。直写路径绕过队列，可与 `_writer_loop` 的 `executemany` 交错。

### 🟠 R-17 · 迁移在 63 MB 大库上的潜在阻塞 ✅

当前实测是 no-op，但判定依据是当前库的实际 PK 顺序。若历史库 PK 顺序略有差异 → 误判"需重建" → 在 63 MB 库上执行 `BEGIN IMMEDIATE` + 全量拷贝 + DROP + RENAME，**持写锁数十秒**。且：
- 重建时 `common = old_cols ∩ new_cols`（@1065）**静默丢弃新列** → `room_1m` 那 5 列数据会丢
- `DROP`+`RENAME` **丢弃表上所有索引**，仅 5 个 `ix_*` 会被重建
- `ALTER TABLE` 靠吞异常幂等 → 因其他原因失败时**静默跳过，该列永久缺失**

### 🟠 R-18 · 验证脚本直接改生产库，无环境开关 ✅

`verify_remote_zero_trust.py:68,73,97,121` 注册用户+改 VIP · `verify_all_seven_features.py:31,41` 批量改 VIP/配额 · `verify_mall_features.py:85-110` upsert 商品+覆盖 `/api/mall/config` · `reset_suimi_pwd.py:14` 改生产密码为 `123456` · `clean_and_sync.py:15` **DELETE FROM im_conversations** · `clean_remote_test_data.py:7` **DELETE FROM users**。

### 🟠 R-19 · 前端补丁脚本静默失败 ✅

`update_cart_ranker_no_fake.py`(293 行改 2 个核心文件)、`strictly_hide_admin_info.py` 的 api.py 部分、`apply_api_tenant_isolation.py`、`apply_llm_tenant_isolation.py` 的多处 `str.replace` **既无 assert 也无成功校验**，源码漂移后仍打印 "successfully"。

这些改的正是**租户隔离与权限展示逻辑** → 静默失效意味着越权风险被"以为已修好"掩盖。

### 🟠 R-20 · 部署无回滚 + 健康检查不阻断 ✅ [已修复]

`deploy_to_server.py` 直接 `tar -xzf` 覆盖现网目录，无备份、无版本目录、无 rollback；`curl /api/health` 失败只打 `[WARN]`（L93-95），末尾**无条件**打印 "Deployment completed successfully!"（L141）。配合 systemd `Restart=always`，坏版本会静默循环重启。

### 🟠 R-21 · 前端产物不入库与部署文档矛盾 ✅

`console/static/` 被 gitignore（`git ls-files console/static` = **0 个文件**），而 `docs/INFRLO_DEPLOYMENT.md` 声称"前端已预先打包至 console/static/，部署过程无需 npm install"。
**任何走 GitHub 仓库的 PaaS 部署会得到一个无前端的空壳服务**（Dockerfile 也不 COPY `web/`）。CI 又不跑 `npm run build` → 无从补救。

### 🟠 R-22 · `purge_secrets_history.sh` 的安全假象 ✅

307 行 bash，`git filter-repo --replace-text` 重写历史 + 8 个敏感目录/文件规则 + 7 类凭据正则替换，做得不错。但：**只清历史不清现存** —— 13 处 root 密码、13 处 `admin123456`、`ADMIN_TOKEN` 全在工作区文件里，脚本零作用。`rm -rf .git/refs/original` + `git reflog expire --expire=now --all` + `git gc --prune=now` **物理销毁本地恢复可能**；不 push，若曾 push 过远程历史仍是旧的。

### 🟠 R-23 · `user_auth` 自动播种默认管理员 + 硬编码回落密钥 ✅

`init_user_db@228-238`：`users` 表为空时自动创建 `admin / admin123456`（`vip_level=99, quota_daily_limit=-1, max_accounts=999`），仅 warning 不强制改密。
`user_auth.py:159`：`console.token` 缺失时回落 `sha256(b"saas_douyin_console_static_secret_salt_2026")` → **可伪造任意 `saas.` 令牌**。
`verify_capability_seal@266` **全库无调用点** → 防篡改印章未参与任何校验。

### 🟠 R-24 · 配额机制形同虚设 ✅

`consume_user_quota` 只在 `/api/video/detail` 一个端点扣减；`check_user_feature` 的 `live_record` 上限需 `duration_minutes` kwargs 才校验，而调用点**未传** → VIP2 的 120 分钟录像上限实际不生效。

### 🟠 R-25 · 审计保留策略未执行 + 脱敏双向失准 ✅

`clean_expired_logs(retention_days=180)@411` **无任何调用点** → 声称的 180 天留存/自动归档未实际执行，审计表无限增长。
脱敏正则 `(password|pwd|secret|token|cookie|cookies|sessionid|auth|authorization|key|ticket)` 过宽（`key`/`auth` 误伤正常字段），而 `mobile`/`phone`/`code` **未覆盖** → 手机号明文入库。
IP 提取优先信 `X-Forwarded-For` → 反代场景可伪造，溯源不可靠。

### 🟠 R-26 · 审计 payload 存在凭据片段的实际案例 ✅

实测 `event_log` 24,367 行中，**6 行 payload 含 "cookie" 字样、1 行含 "sessionid/msToken/passport"** —— `store.log_event` 无任何脱敏（`audit_log.py` 有正则，但走的是另一条路径）。

### 🟠 R-27 · `settings` 的 confirm 形同虚设 ✅

`POST /api/settings@5031` 的 `confirm` 只改审计 `by` 字段（"confirmed" vs "api"），**不阻止危险键写入**。docstring 声称高危开关需 `confirm=true`，代码未强制。
`PATCH /api/settings/reset/{category}@5043` → 无 confirm、无端点内 admin 校验。

### 🟠 R-28 · 端点层零限流 + 分页缺口 ✅

端点层**无任何限流**（全文件无 rate_limit/semaphore/throttle），限流只在 `scheduler.RateLimiter`（per_account_qps=2.0）。
`/api/library/export@9141` 硬写 `limit=100000` 无上限；`RecordDeleteIn.paths` / `RecordCleanupIn.paths` / `RecordMergeIn.paths`（@10274/10278/10286）**无长度/数量上限** → `delete_files` 逐个 `unlink()`；`RecordMergeIn.all=True` + `delete_parts=True` 可一次删光整个录像库分段。

### 🟠 R-29 · 同步阻塞写在 async 端点里 ✅

`POST /api/video/batch_parse@8721` 是 `async def`，循环内 `time.sleep(0.8)`（@8791）→ 30 条作品 = **24s 全程卡死事件循环**。

### 🟠 R-30 · `bool()` 解析绕过确认门禁 ✅

`POST /api/live/chat/send@12494` 的 `confirm` 走 `bool(body.get("confirm", False))` —— 字符串 `"false"` 被当 True，**绕过"需用户显式确认"**。
（同类 `live_lottery_join@9681` 用 Pydantic `bool`，行为不一致。）

### 🟠 R-31 · 检查与回滚机制失效 ✅

- `live_hub.bind()` 替换该账号全部房间的 poller，但旧 poller **无 `aclose()` 方法**（`hasattr` 判断恒 False，死代码）、旧 client **不 `close()`**、新 poller 游标重置 → **重复弹幕 + 上游请求翻倍**
- `live_rank._fetch_page()` 用 `client_for()` **不带 account_id** → 永远用默认账号轮询，破坏多账号隔离
- `live_recorder` 的 `retention_days` / `anchor_quota_gb` **默认都是 0 = 关闭** → 按 7.7Mbps ≈ 3.4GB/时/路、8 路 ≈ **27GB/时**，磁盘可被撑爆
- `live_bridge` 的 `asyncio.wait_for(to_thread(ensure), timeout=10)` —— `to_thread` 不可取消，超时后 shutdown 不再 stop → 8017 上留下孤儿 uvicorn
- `live_push.LivePushService.start()` **只剥 `push_url`**，仍带出 `rtmps_push_url` 与整份 `push_urls`（含 sign）；`one_click()` 却正确剥掉三项 —— 两处不一致

### 🟡 R-32 · 仓库卫生：15 GB .git + 脏工作区 ✅

`git ls-files` 3340 个跟踪文件，**2770 个在 `extract/app/node_modules/`**（83%）。
另有 146 个 `_work/` + 58 个 `scripts/` 文件仍被跟踪 —— `.gitignore`（L115/118）的新规则**只对未跟踪文件生效**，已入库的不会被忽略（`git check-ignore` 对已跟踪路径返回"未忽略"）。
`git remote -v` **为空**（仅本地 master）；`git status` 有 **278 项改动**，其中 4 个根级文档显示为 `D`（已删除未提交）。`.gitignore:112` 注释自称"提交方案追加 (2026-11-05)" → 这批改动尚未提交。

### 🟡 R-33 · 小黄车假数据回退路径 ✅

主链路 `live_cart_ranker.fetch_all_cart_products()` 是**真实数据、无假数据回退**（sample/demo 房间号直接报错，注释明写"绝不伪造假数据"）。**GMV 是"公开参考价 × 销量"的估算值，不是成交额。**

但**已安装且处于 loaded 状态的插件** `console/plugins/installed/live-cart-analytics/plugin.py`：
- L21 用 `generate_sample_cart_200("sample_live_room")` 初始化
- **L59-60 `except Exception: res = generate_sample_cart_200(room_id)`** → 任何异常都静默回落 200 件伪造商品
- L67-79 的 KPI 还有硬编码兜底（"128.5万 件" / "¥1,850,000.00" / 35）
- **未标 `is_sample`** → 插件面板默认展示假数据

### 🟡 R-34 · `render_index` 的 token 注入已被移除，文档仍宣称存在 ✅ [已修复]

`api.py:11420` 的 `render_index` 文档字符串详述"本机直连时把 token 塞进 `window.__CONSOLE_TOKEN__`"，`web/src/api.ts:152` 与 `docs/启动指南.md` 也这么写。

但函数体只有三行：读 `index.html` → 返回 `HTMLResponse(html, headers={"Cache-Control":"no-store"})`，**无任何注入代码**，注释写的是"SaaS 多租户模式: 严禁向公网 HTML 注入全局管理员 Token"。

`getConsoleToken()`（`web/src/api.ts:161`）也**只读 localStorage，从不读 `window.__CONSOLE_TOKEN__`**。

→ **`console.run` 的 8848 WebUI 现在必须手工配置 token**；`window.__CONSOLE_TOKEN__` 是死代码。

### 🟡 R-35 · 测试体系的时序与污染风险 ✅

- `test_store_reliability.py:63,66` —— 2×1.2s sleep，依赖 writer 轮询周期，慢 CI 可能不足
- `test_protocol_login_offline.py:160` —— `assert elapsed < 2.0` **墙钟断言**
- `test_im_reply_v3_fixes.py:155` —— `sleep(0.05)` 放大竞态窗口
- `test_im_channel_v5.py:27` —— **模块导入期**写 `os.environ["DY_IM_DB_PATH"]` → 影响整个 session
- `test_parse_media_v5.py:431-440` —— 手工 save/restore（未用 monkeypatch），用例中途异常则恢复不执行
- `test_im_inline_emoji.py:24` —— 依赖 gitignored 的 `im_emoji_map.json`，**CI 上必然 skip 4 个用例**
- `pytest.mark.network` 全仓 **零使用**，但 `pytest.ini:4` 依赖它 deselect → 约定的"逃生舱"从未演练
- `python -m unittest discover`（README:83 列为等价写法）**不加载 conftest.py、不读 pytest.ini** → 离线守卫完全失效

### 🟡 R-36 · 零 lint/format 工具 ✅

实测 **不存在**：`.pre-commit-config.yaml` `ruff.toml` `.flake8` `setup.cfg` `pyproject.toml` `.eslintrc*` `eslint.config.*`。
`requirements.txt` 与 `web/package.json` 里也**没有** ruff/mypy/flake8/eslint/prettier。
Python 侧**只有 pytest + tsc typecheck 两道门禁**，且 CI **不跑 `npm run build`**（`check-stale-artifacts.mjs` 只在 prebuild 跑）。

### 🟡 R-37 · 索引缺失导致慢查询 ✅

`im_messages.conversation_short_id` **不在任何索引** → `im_conversations` 的 LEFT JOIN 全表扫描 · `collection_tasks` **无任何索引**但按 kind+state 查询 · `user_profiles` 仅 PK 无二级索引 · `library_items.payload LIKE` 必然全表扫 · `live_gifts_rank@1454` 含相关子查询 `ORDER BY ts DESC LIMIT 1`，而 `ix_live_gift_user` 不含 ts → O(groups×N)

### 🟡 R-38 · 死信文件旁路落盘 ✅

`store.py:1164` 写失败批次把**完整 SQL + 完整 args** 写入 `console.db.deadletter.jsonl`（args 含私信原文、cookie 片段）。
实测该文件**当前不存在**（尚无失败批次）→ 属理论风险。

### 🟡 R-39 · `cryptobox` 降级链与密钥丢失 ✅

降级顺序：**Fernet → ChaCha20-Poly1305 → stdlib `hmac-ctr`**。Fernet 不支持 AAD → 按 credential id 派生独立子密钥（`HMAC-SHA256(master_key, aad_salt||cid)`），密文不可跨行移植。
**降级到 `hmac-ctr` 时不告警**（非标准 AEAD）。
**主密钥丢失 = 全部凭据永久不可解**，无找回路径；`rotate()` **无调用点**，一旦调用即使旧密文全失效。
`mask_secret` 只保留前 4 位，另有 `secret_tail` 明文存**后 4 位** → 前后缀组合可用于密钥空间搜索。

### 🟡 R-40 · 命名误导 ✅

`remove_unused_admin.py` / `remove_unused_user.py` 名字像"删除生产 admin/user 记录"，实际只改 `PersonalCenter.tsx` 的两行文本 → **命名诱导误操作**。

---

## 8. 新 AI 最容易误解的 10 个点

> 这一节针对"新开的 AI 会读到什么、从而做出什么错误假设"。每条给出**症状 → 真相 → 怎么验证**。

### ① `render_index` 明明写着会注入 token ✅ 已修
**症状**：读到 `api.py` 的 docstring + `web/src/api.ts` 的注释 + `docs/启动指南.md`「打开就能用，不用配 token」→ 以为 WebUI 开箱即用，排查 401 时会往"前端缓存/localStorage"方向找。
**真相**：实现已被移除（SaaS 多租户改造 `3a32b87` 时改的，**理由正确** —— 向公网 HTML 注入管理员凭据会泄漏给所有访客），函数体只剩三行。**8848 WebUI 必须手工配 token。**
**已修**：2026-11-05 已把 docstring、`api.ts` 注释、`docs/启动指南.md` 三处同步修正，并删除 `api.ts` 里已无读取方的 `window.__CONSOLE_TOKEN__` 类型声明。
**怎么验证**：`grep -n "CONSOLE_TOKEN" console/api.py` → 只剩注释，无赋值代码。

### ② `console/store.py` 里明明有个 `accounts` 表
**症状**：以为账号凭据存在 DB 里，想加字段/改结构就去动 `SCHEMA` 的 `accounts` 表。
**真相**：该表**已废弃**，schema 里还留着明文 `cookies`/`sign_material` 列，但实测 **0 行**、零读写。真实凭据真源是 **`console/data/accounts.json`（SecretBox 加密文件）**，不是 SQLite。
**怎么验证**：`sqlite3 console.db "select count(*) from accounts"` → 0。`grep -n "accounts.json" console/accounts.py` → 真实路径。

### ③ README 说"默认 dry_run，不会自动发私信" ✅ 已修
**症状**：以为发私信是安全的默认行为，测试时放心触发。
**真相（历史）**：`settings.py` DEFAULTS 曾是 `allow_write=True` / `kill_switch=False` / `mode=auto_full` / `auto_reply_enabled=True` / `comment_ai.dry_run=False`，且 `migrate_defaults_on_v2` **每次启动强制把存量旧值也翻成 ON** —— 这来自 `cabbb3e` 的「本机部署定位」，与后来的多租户 SaaS（`3a32b87`）直接冲突。
**已修**：DEFAULTS 已收紧为保守值，并新增 `migrate_defaults_on_v3`（**方向与 v2 相反**，把存量危险值拉回安全）。
**怎么验证**：`grep -n "allow_write" console/settings.py` → DEFAULTS 为 False；`_MIGRATE_ON_V3` 与 `_MIGRATE_ON_V2` 方向相反。

### ④ `im.require_human_confirm` 是个开关
**症状**：以为开了这个就有人工确认，实际不生效。
**真相**：`im_send.py:110` 只把它读进 status 字典，`check()` 的校验链**从不检查它**。是死字段。
**怎么验证**：`grep -n "require_human_confirm" console/im_send.py console/api.py` → 只有读取，没有比较。

### ⑤ 找到 `_im_send_gate` 就改对了
**症状**：以为改 API 层闸门就能控制发信。
**真相**：有**两套**闸门，层序与默认都不同。`im_send.SendGate` 里 `kill_switch` 读的是**代码里的 True**，与 settings 的 False 相反。
**怎么验证**：`grep -n "kill_switch" console/im_send.py` → 看它读的是常量还是 settings。

### ⑥ `require_approval` 拦得住评论发布 ⚠️ 部分有意
**症状**：以为人工审批路径受保护。
**真相**：`comment_ai.resolve()`（人工放行）**绕过整个 `_gate()`**，直接 `_publish()` —— 但这是 README 明确记载的设计（"任一不满足只生成 draft/pending，可在「评论 AI」页人工确认后发送"），**不是缺陷**。
**已修**：补了 `enabled` 检查（功能被关闭时不允许再发布）；租户隔离由 `_aw_getter → client_for` 保证。
**怎么验证**：`sed -n '560,610p' console/comment_ai.py` → 见 `cfg.get("enabled")` 检查。

### ⑦ 插件有沙箱
**症状**：以为装第三方插件是安全的。
**真相**：`exec_module` 在主进程跑，docstring 自己承认"不做真沙箱"，`sandbox_timeout_s`/`sandbox_mem_mb` 是无执行器的配置位。
**怎么验证**：读 `plugin_host.py:48-52` 的 docstring + `:937-949` 的 `_import_entry`。

### ⑧ `console/static/` 在仓库里 ✅ 已查清（是刻意设计）
**症状**：以为 clone 下来直接能跑前端。
**真相**：被 gitignore，`git ls-files console/static` = **0 个文件**。Dockerfile 不 COPY `web/`，CI 不跑 `npm run build` → **干净 clone 的镜像 = 无前端空壳**。
**已查清**：`git log --all -- console/static` 为空 → **从引入 Vite 的第一个 commit（`d4a0086`）起就刻意排除**，理由充分（构建产物不该入库）。真正的缺陷在 `docs/INFRLO_DEPLOYMENT.md` 声称"前端已预先打包至 console/static/" —— **该承诺在 GitHub 源码部署路径下必然失败**。
**怎么验证**：`git log --all -- console/static | wc -l` → 0。

### ⑨ `.gitignore` 已经收紧了 ✅ 部分已修
**症状**：以为 `_work/`、`scripts/*` 里的敏感文件不会进仓库。
**真相**：gitignore **只对未跟踪文件生效**。146 个 `_work/` + 58 个 `scripts/` 文件仍被跟踪（`scripts/` 里的 root 密码原本就在其中）。
**已修**：29 个脚本的明文凭据已全部清除（改环境变量读取），但**文件本身仍被 git 跟踪**，历史里也仍有 —— 需要配合 `purge_secrets_history.sh` 清理。
**怎么验证**：`git ls-files scripts | wc -l` → 58（而非白名单的 1 个）。

### ⑩ 去找 service / repository 层
**症状**：按 DDD 习惯去找 `services/`、`repositories/`、`models/` 目录，找不到就以为项目没分层，或者自己建一层。
**真相**：本项目**没有分层**。325 个路由全部在 `console/api.py` 里直接调 `store.query(...)` / `store.submit(...)`；数据访问是 `console/store.py` 的**数百个平铺方法**（按业务域前缀组织，不是类继承体系）。
**怎么验证**：`ls console/ | grep -E "service|repo|model"` → 空。`ls console/models` → No such file。

### 附：还有 3 个高频误解

| 误解 | 真相 |
|---|---|
| `offline_guard` 保护了所有测试出网 | 只拦 httpx；`curl_cffi`（protocol_login.py:21）、`requests`（api.py:9096）、**28 处 websockets** 都不受约束 |
| `pytest -q` 和 `unittest discover` 等价（README:83 这么写） | unittest **不加载 conftest.py、不读 pytest.ini** → 离线守卫完全失效 |
| `pytest.ini` 的 `network` 标记在起作用 | 全仓 `pytest.mark.network` 使用数 = **0**，而 `addopts = -m "not network"` 依赖它 |

---

## 9. 不要随便改的文件 / 目录

### 🔴 绝对不要动

| 路径 | 原因 |
|---|---|
| `console/data/` | 全部运行时敏感数据：DB(63MB) · `master.key` · `console.token` · `accounts.json`(+`.bak`) · `tg_key.pem` · `protocol_profile.json` · `mstoken.json` · `im_desktop_state.json`。**删了凭据不可恢复**（master.key 丢失 = 全部账号永久不可解） |
| `venv/` | 已建，勿删（系统 Python 没装 fastapi，直接跑会 ModuleNotFoundError） |
| `console/static/` | 构建产物，被 gitignore。后端只读此目录，不读 `web/src`。**删了必须 `npm run build` 重生成** |
| `web/node_modules/` | 已装，删了要重跑 npm install |
| `extract/` | 2770 个已跟踪文件在 `extract/app/node_modules/` —— 逆向提取的客户端资产。**这是 `.git` 膨胀到 15 GB 的主因**；误改会让 diff 完全不可读 |
| `archive/` `out/` `_work/` | 抓包/逆向中间产物（GB 级）。`out/` 含真实 cookie / msToken / a_bogus / mitm 流量，**绝不入库** |
| `web/src/**/*.js` `web/src/**/*.jsx` `web/vite.config.js` | **源码目录不得有编译产物**（tsc 曾误 emit 出同名 .js，会盖住 .ts 源）。`check-stale-artifacts.mjs` 专门拦这个 |

### 🟠 改动前必须先读懂原理

| 路径 | 原因 |
|---|---|
| `console/singleton.py` | 锁文件布局：锁区 32 字节 + 持有者 JSON 512 字节（JSON **刻意写在锁区外**，因为 Windows `msvcrt.locking` 会阻止读被锁区）。改布局会让"抢锁失败时读持有者信息"失效 |
| `console/api.py` 的 `_spa_fallback`（L11572+） | docstring 记录了**三个踩过的坑**：只 mount → `/accounts` 404；兜底放过 `/assets` → MIME 错误、React 静默不挂载、页面全白；留着 mount → 未知非 GET 全变 405、前端无限重试。改之前先读完整 docstring |
| `protocol/douyin_client_v5.py`（39 KB） | 核心协议客户端。`live.py` 的 `_ensure_endpoints()` / `_allow_readonly_webcast()` **运行时猴补它的全局状态**（注入路径、剔除 WRITE_OPS） |
| `console/store.py` 的 `SCHEMA` + `store.py:937-959` | 新增字段**必须同时改两处**（CREATE TABLE + ALTER 列表），否则旧库静默缺列。改 `SCHEMA` 而不改 ALTER → 已有 63 MB 库不生效 |
| `console/store.py` 的 `_migrate_account_dimension` | 用的是 SQLite 官方推荐的新表+INSERT SELECT+DROP+RENAME。改这里前务必确认当前库 PK 是否匹配，否则会在 63 MB 库上触发数十秒写锁 |
| `console/auth.py` 的中间件注册顺序 | `add_middleware` 先注册者在内层。TokenAuth 必须在 CORS **之前**注册，否则 401 响应没有跨域头，前端只能看到网络错误 |
| `console/settings.py` 的 `DEFAULTS` + `_MIGRATE_ON_V2` | 这两个一起决定"什么默认是开/关"。**改 DEFAULTS 必须同步想清楚 `_MIGRATE_ON_V2`** —— 它会覆盖用户存量值 |
| `console/http.py` 的 `follow_redirects=True` | 看着像可以改的细节，实际是插件 `ctx.http_get` 绕过字面 IP 检查的关键一环。改成 False 会改变所有出网行为 |
| `scripts/live_autopush.py` | **`.gitignore` 里唯一的白名单脚本**（`!scripts/live_autopush.py`），因为 `一键直推.cmd` 直接调它 |
| `pytest.ini` `conftest.py` | 离线守卫的唯一实现。改 `_LOCAL_HOSTS` 或 `addopts` 会同时打开/关闭全仓的网络隔离 |
| `.github/workflows/ci.yml` | 48 行，两个 job 是唯一的自动门禁 |

### 🟡 慎改（历史包袱 / 一次性脚本）

| 路径 | 原因 |
|---|---|
| `scripts/*.py` 的 16 个前端补丁脚本 | 都是"整段字符串精确匹配"的文本替换器，**多数无 assert**，静默失效风险高（R-19）。改前端源码前先确认这些脚本是否还要用 |
| `scripts/reset_suimi_pwd.py` `clean_and_sync*.py` `clean_remote_test_data.py` `verify_remote_*.py` | **直接改生产库**，无环境开关 |
| `scripts/deploy_to_server.py` | 唯一的生产部署脚本，无回滚（R-20） |
| `console/data/accounts.json.bak` | 备份文件，改了会失去回退能力 |

---

## 10. 建议阅读顺序

分五层，每层约 40 分钟，按此顺序读完即可建立完整心智模型。

### 第 0 层：跑起来（10 分钟）

```powershell
cd D:\Downloads\抖音逆向
venv\Scripts\python -m pytest -q            # 584 项，应全绿
cd web; npm run typecheck; cd ..            # tsc 双项目
venv\Scripts\python -m console.run          # http://127.0.0.1:8848
```

先跑一遍，建立"它能工作"的基线。**注意 WebUI 需要手工配 token**（R-34）。

### 第 1 层：入口与骨架（1 小时）

1. `README.md` —— 但**跳过"安全默认值"一节的结论**，直接去读 `console/settings.py`（R-02）
2. `console/run.py`（62 行，全文）—— 主入口，5 分钟
3. `console/singleton.py`（330 行）—— 单实例锁，理解为什么锁必须在 import api 之前
4. `console/api.py` 的 **L1-120（import 区）+ L127-450（lifespan）+ L444-560（app 创建/中间件）** —— 这是全项目的心脏，**不要一次读完 12525 行**
5. `console/auth.py`（623 行）—— 鉴权模型 + 零信任分级
6. `console/features.py`（287 行）—— 14 项功能清单，看懂"这个项目能干什么"

### 第 2 层：数据层（1.5 小时）

7. `console/store.py` 的 **L32-779（SCHEMA）+ L900-1091（迁移）+ L1094-1287（写入队列与事务）** —— 先看 schema 与事务，DAO 方法用到时再查
8. `console/accounts.py` —— 账号真源是 `accounts.json` 不是 DB（R-02）
9. `console/cryptobox.py`（309 行）—— 三级算法降级链 + AAD 绑定
10. `console/user_auth.py`（916 行）—— SaaS 用户/会员/配额
11. `console/audit_log.py`（428 行）—— 审计 + 脱敏
12. `console/scheduler.py`（361 行）—— 限流器 / 背压队列 / 任务监管器

### 第 3 层：三个业务域（各 1-2 小时，按需）

**按优先级：**

| 顺序 | 域 | 文件 | 为什么先读 |
|---|---|---|---|
| 1 | **IM 私信** | `im.py` → `im_send.py` → `im_reply.py` → `im_limits.py` + `im_store.py` | 闸门链最复杂（R-06/R-07），风险最集中 |
| 2 | **直播** | `live.py` → `live_hub.py` → `live_recorder.py` → `live_push.py` | 资源管理（ffmpeg/Chromium）问题最多（R-31） |
| 3 | **AI/LLM** | `llm_router.py` → `llm_registry.py` → `ai_safety.py` → `comment_ai.py` | 零测试区域（R-05/R-13/R-14） |
| 4 | **采集器** | `collector.py` → `chat_async.py` → `live_ws.py` | 自愈逻辑零覆盖 |
| 5 | **插件** | `plugin_host.py` → `plugin_manifest.py` → `plugin_market.py` | 沙箱不是真沙箱（R-08） |
| 6 | **登录** | `protocol_login.py` → `passport_qr.py` → `protocol_sms.py` → `pc_session.py` | 链路长但相对独立 |

### 第 4 层：接口层（1 小时，不必逐个读）

13. `console/api.py` 的 **L12098-11650（静态分发）+ 若干典型路由** —— 挑 5 个读：`/api/im/send@3455`（三层闸门）、`/api/accounts/{id}/reveal@8462`（越权）、`/api/media/proxy_stream@9080`（SSRF）、`/api/live/chat_stream@10904`（SSE）、`/api/settings@5031`（confirm 形同虚设）
14. 用 `scripts/audit_all_routes.py`（62 行）做一次全路由鉴权覆盖审计
15. `web/src/api.ts`（前端调用层）+ `web/src/AuthContext.tsx`

### 第 5 层：运维与历史决策（30 分钟）

16. `docs/启动指南.md` · `docs/INFRLO_DEPLOYMENT.md` —— 注意与实际实现的矛盾（R-21）
17. `docs/PROTOCOL_LOGIN.md` · `docs/A_BOGUS_BDMS.md` · `docs/IM_SEND_ROADMAP.md`
18. `console/IM_FINDINGS.md`（87 KB）—— 逆向结论原文，最浓缩的历史信息
19. `git log --oneline -50` —— commit message 用 conventional commits，**信息密度很高**（如 `c971856 feat(im): 纯协议模式默认禁止发信(实测必触发 KICK 并作废会话), 需显式 im.allow_protocol_send`）

### ⚠️ 不要一开始就读的

| 文件 | 原因 |
|---|---|
| `console/api.py` 全文 | 12525 行，会淹死。按需查 |
| `console/store.py` 的 DAO 方法 | 数百个平铺方法，按业务域查 |
| `scripts/dr_enc*.py`（26 个） | PE 逆向迭代产物，彼此只差定位的函数地址，无阅读价值 |
| `_work/` `out/` `archive/` | 中间产物 |
| `console/IM_FINDINGS.md` 全文 | 87 KB，留到最后当参考手册 |

---

## 11. 已读文件清单

### 完整精读

```
console/run.py                console/api.py（L1-120, L127-450, L444-600, L12098-11650）
console/auth.py               console/singleton.py        console/settings.py（L1-320, L405-515）
console/accounts.py（L54-300） console/cryptobox.py（L59-160） console/http.py（L1-100 接口清单）
console/events.py（接口清单）  console/scheduler.py（L23-240）  console/features.py（L39-90）
console/user_auth.py（L30-300） console/audit_log.py（L30-300） console/im_store.py（L21-245）
console/store.py（L32-779 SCHEMA, L900-1091 迁移, L1094-1287 事务, DAO 全域, L2980-3024 prune）
console/collector.py（方法清单） console/plugin_host.py（摘要）  console/llm_registry.py（摘要）
console/im.py  im_send.py  im_reply.py  im_ws.py  im_resp.py  im_proto.py  im_limits.py
console/im_store.py  im_ws_store.py  im_peers.py  im_emoji.py  im_desktop.py
console/live.py  live_hub.py  live_recorder.py  live_push.py  live_rank.py  live_bridge.py
console/live_follow.py  live_cart_ranker.py  live_ws.py  live_bus.py  live_browser.py
console/live_resolve.py  live_thumb.py  live_cast_api.py  live_push_api.py  live_rank_api.py
console/live_rank_cast.py
console/llm_router.py  llm_registry.py  ai_safety.py  comment_ai.py  ai_analyze.py
console/ai_chat.py  ai_context.py  ai_report.py  ai_payload.py  websearch.py
console/deepseek_web/（adapter/client/pow/sse/login/sessions 摘要）
console/plugin_host.py  plugin_manifest.py  plugin_market.py  plugin_ui.py
console/user_auth.py  audit_log.py  second_verify.py  verify_official.py
console/ticket_guard.py  tg_live.py  identity_token.py  protocol_login.py
console/passport_qr.py  protocol_sms.py  cryptobox.py  fingerprint.py  mstoken.py
```

### 目录遍历 / 静态统计

```
tests/（58 文件，全部统计行数/用例数/断言数/导入清单；5 个精读）
scripts/（113 文件，全部分类 + 头部/关键调用点；16 个精读）
tools/（12 文件，头部确认数据源与输出）
protocol/（97 文件，仅定位 __main__ 入口，未读实现）
web/src/（pages 35 + components 43 清单；api.ts 精读 L145-245）
docs/（25 篇清单；启动指南 + INFRLO_DEPLOYMENT 精读）
console/plugins/installed/（3 个插件的 manifest.json + plugin.py）
console/data/（目录实况：权限位 + 文件大小）
```

### 配置与元文件

```
README.md  Dockerfile  docker-compose.yml  requirements.txt
requirements-server.txt  requirements-research.txt  pytest.ini  conftest.py
.gitignore  .dockerignore  .github/workflows/ci.yml
start_gui.cmd  run_web.cmd  一键直推.cmd
web/package.json  web/vite.config.ts  web/tsconfig.json
web/scripts/check-stale-artifacts.mjs  web/scripts/check-i18n.mjs
```

### 实测命令

```
git log --oneline -12 / git status --short / git ls-files / git check-ignore -v / git remote -v
sqlite3 file:console.db?mode=ro  → 表数/行数/journal/user_version/page_count/freelist/FK
ls -la console/data/  （权限位与文件大小）
grep 实测：TestClient=0 / pytest.mark.network=0 / def test_=514 / TestCase=87
             node_modules 跟踪=2770 / console/static 跟踪=0 / scripts 跟踪=58
存在性实测：.pre-commit-config.yaml / ruff.toml / .flake8 / setup.cfg / pyproject.toml
             .eslintrc* / eslint.config.*  → 全部不存在
```

---

## 12. 未读文件清单

### 🔴 高优先级（核心安全面，建议下一轮补）

| 文件 | 规模 | 为何重要 |
|---|---|---|
| `console/api.py` | 540 KB / 12525 行 | **325 路由的真源**。本轮只读了 4 段，其余 60% 端点只看了签名与关键分支。写操作闸门、租户隔离、参数校验、错误映射全在这里 |
| `console/store.py` 的 DAO 方法 | 数百个 | 本轮读了 schema/迁移/事务，**未逐个验证 1000+ 方法** |
| `console/aweme_async.py` | 1246 行 | 评论发布 `comment_publish`、评论批量 `comments_batch` 的实际实现 —— `comment_ai` 的发信终点 |
| `console/attested_page.py` | 761 行 | CDP 传输通道，`im_send` 的首选发送路径 + `identity_token`/`tg_live` 的底座 |
| `console/chat.py` / `chat_async.py` | 764 / 262 行 | `live_ws` 的 protobuf 原语来源 + `AsyncChatPoller` 全文（`live_hub` 的轮询单元） |

### 🟠 中优先级

```
console/analytics.py（480）      store.py:1290 注释称"历史 analytics 查询仍在按 room_id 聚合"
                                  → 跨账号串号风险，未验证
console/alerting.py（178）       零测试
console/logcfg.py（247）         启动链上未出现引用 → 日志初始化可能未接入
console/mstoken.py（561）        仅被插件族读过摘要
console/merchant_16688.py（242） 被插件直接 import 的业务客户端
console/parse_media.py（340）    console/target_resolve.py（360）
console/play_candidates.py（129） console/webcast_async.py（323）
console/pc_session.py（596）     PC cookie DPAPI 解密
console/abogus_desktop.py（387） 桌面端 a_bogus
console/second_verify.py（957）  console/verify_official.py（587）  子代理深读，未复核
console/IM_FINDINGS.md（87 KB）  console/PROBE_RESULT.md（18 KB）
```

### 🟡 低优先级

```
console/boolq.py（51）  console/stat_meta.py（91）  console/capture_cli.py（549）
console/pb_probe.py（104）  console/signer_trace.py（361）  console/ms_token_algo.py（110）
console/im_resp.py 的 _selftest  console/identity_token.py  console/fingerprint.py
protocol/ 全 97 文件（douyin_client_v5.py 39 KB 是核心，完全未读）
tests/ 52 个文件全文（仅静态统计）
scripts/ 约 80 个（dr_enc* 26 + vm_* 7 + 同构截图脚本 6 + verify_remote_* 5）
tools/ 12 个逻辑体
web/src/ 35 页面 + 43 组件（仅读 api.ts + Plugins.tsx 片段）
docs/ 其余 23 篇
console/plugins/market/（含 t12.demo / w2sandbox.demo 测试资产）
scripts/16688_script.js（94 KB）等 4 个非代码资产
```

### 明确未验证的推断（🔴）

1. CTE-UPDATE 绕过只读 SQL 闸的实际落盘（已在内存 sqlite 复现 `UPDATE` 生效，未在生产 `console.db` 验证事务提交路径）
2. `/__ucall` 免鉴权攻击链（静态推导，未端到端复现）
3. `cryptography` 缺失时降级到 `hmac-ctr` 的实际部署情形
4. `analytics.py` 的跨账号串号（未跑 SQL 验证）
5. `live_cart_ranker` 插件的假数据回退是否已在生产环境实际发生（代码路径确认，未跑实例）

---

## 附录：核心速查表

### 常用命令

```powershell
# 安装
venv\Scripts\python -m pip install -r requirements.txt
cd web; npm install; cd ..

# 前端构建（产物 → console/static/）
cd web; npm run build; cd ..
# 或 start_gui.cmd build

# 启动
venv\Scripts\python -m console.run          # WebUI → http://127.0.0.1:8848（需手工配 token）
venv\Scripts\python -m console.desktop      # 桌面 GUI
start_gui.cmd web | install | build | login

# 测试
venv\Scripts\python -m pytest -q             # 584 项
venv\Scripts\python -m pytest -k login -q
venv\Scripts\python -m unittest discover -s tests -v   # ⚠ 陷阱：离线守卫失效

# 前端门禁
cd web; npm run typecheck
node scripts/check-i18n.mjs
node scripts/check-stale-artifacts.mjs

# 容器
docker build -t douyin-console:latest .
docker compose up -d                         # 1635:1635
```

### 关键文件速查

| 想了解 | 看这里 |
|---|---|
| 项目能干什么 | `console/features.py`（14 项功能） |
| 有哪些 API | `console/api.py`（325 路由）；`scripts/audit_all_routes.py` 做鉴权审计 |
| 数据表结构 | `console/store.py:32-779` |
| 默认开关是什么 | `console/settings.py:150-311`（DEFAULTS）+ `:425-432`（迁移） |
| 什么能写/什么不能写 | `console/auth.py:237-332`（零信任分级）+ `console/settings.py:288-295` |
| 发信怎么被拦住 | `console/api.py:4207` + `console/im_send.py:98` + `console/im_send.py:343/489/502` |
| 怎么加一个设置项 | `console/settings.py` 的 DEFAULTS **+** `store.py:937-959` 的 ALTER 列表 |
| 怎么加一张表 | `console/store.py` 的 `SCHEMA`（记得配 `ACCOUNT_INDEXES`） |
| 登录是怎么实现的 | `docs/PROTOCOL_LOGIN.md` + `console/protocol_login.py` |
| 逆向结论 | `console/IM_FINDINGS.md`（87 KB）+ `docs/` 25 篇 |
| 历史决策 | `git log --oneline`（conventional commits，信息密度高） |

---

*本报告由 4 轮只读分析汇总生成。所有结论标注置信度；🔴 标记项为未验证推断，使用前请自行复现。*
