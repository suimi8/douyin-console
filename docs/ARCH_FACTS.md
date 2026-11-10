# 架构事实核实报告 (ARCH_FACTS)

> 生成时间: 2026-11-07  
> 审计类型: 架构事实核实 (非漏洞审计，只读代码，事实与代码行对应)  
> 目标项目: Douyin Console (抖音控制台 / 抖音逆向控制台)  
> 仓库路径: `d:\Downloads\抖音逆向`  
> 入口/触发点: `console/run.py` (Web API 服务), `console/desktop.py` (GUI 桌面客户端), `console/capture_cli.py` (CLI 抓包探针工具)

---

## ARCH_FACTS

### 1. 实际并发模型
- **结论**: **混合并发模型**。
  - **主干**: 单进程单一 `asyncio` 事件循环架构（FastAPI + Uvicorn，固定单 worker 运行）。
  - **线程池/独立线程卸载**: 阻塞磁盘 I/O、同步库调用、加解密与协议验证通过 `asyncio.to_thread` / `run_in_executor` 线程池卸载；另设 4 组独立常驻 `threading.Thread`。
  - **多进程/外部子进程**: 浏览器自动化（Chrome）与外部签名（Node.js）使用 `subprocess.Popen` / `run`；可选插件沙箱支持 `asyncio.subprocess`。
  - **进程单实例互斥**: 通过 OS 文件锁排他锁定，硬性阻止多实例并行。
- **证据 (文件:行)**:
  - 主服务入口与单一 worker: [console/run.py:62](file:///d:/Downloads/抖音逆向/console/run.py#L62) (`uvicorn.run("console.api:app", host=host, port=port, reload=False)`)
  - 操作系统级文件互斥单实例锁: [console/singleton.py:21, 50, 115-180](file:///d:/Downloads/抖音逆向/console/singleton.py#L21) (`console.lock` 前 32 字节锁)
  - 异步 HTTP 路由主干: [console/api.py:350-450](file:///d:/Downloads/抖音逆向/console/api.py#L350-L450)
  - SQLite 单写队列异步循环: [console/store.py:244-315](file:///d:/Downloads/抖音逆向/console/store.py#L244-L315) (`Store.writer_loop`)
  - 任务调度生命周期监管循环: [console/scheduler.py:252-297](file:///d:/Downloads/抖音逆向/console/scheduler.py#L252-L297) (`TaskSupervisor._run`)
  - 直播间数据采集与弹幕抓取协程: [console/collector.py:530-580](file:///d:/Downloads/抖音逆向/console/collector.py#L530-L580) (`RoomCollector.run`)，[console/webcast_async.py:114-160](file:///d:/Downloads/抖音逆向/console/webcast_async.py#L114-L160)
  - 直播全站弹幕轮询与 WebSocket 监听: [console/live_hub.py:50-120](file:///d:/Downloads/抖音逆向/console/live_hub.py#L50-L120)，[console/live_ws.py:130-180](file:///d:/Downloads/抖音逆向/console/live_ws.py#L130-L180)，[console/im_ws.py:1100-1160](file:///d:/Downloads/抖音逆向/console/im_ws.py#L1100-L1160)
  - 私信与评论 AI 流程: [console/im_send.py:500-640](file:///d:/Downloads/抖音逆向/console/im_send.py#L500-L640)，[console/comment_ai.py:315-360](file:///d:/Downloads/抖音逆向/console/comment_ai.py#L315-L360)，[console/ai_chat.py:133-244](file:///d:/Downloads/抖音逆向/console/ai_chat.py#L133-L244)
  - 进程内事件总线分发: [console/events.py:72-105](file:///d:/Downloads/抖音逆向/console/events.py#L72-L105) (`EventBus.publish`)
  - 线程池卸载路径: [console/api.py:1149, 1168, 1193, 2666, 2688](file:///d:/Downloads/抖音逆向/console/api.py#L1149)，[console/protocol_login.py:790](file:///d:/Downloads/抖音逆向/console/protocol_login.py#L790)，[console/protocol_sms.py:125, 152](file:///d:/Downloads/抖音逆向/console/protocol_sms.py#L125)，[console/live_recorder.py:348](file:///d:/Downloads/抖音逆向/console/live_recorder.py#L348)，[console/mstoken.py:454](file:///d:/Downloads/抖音逆向/console/mstoken.py#L454)，[console/plugin_host.py:1418](file:///d:/Downloads/抖音逆向/console/plugin_host.py#L1418)，[console/audit_log.py:235](file:///d:/Downloads/抖音逆向/console/audit_log.py#L235)
  - 独立常驻后台线程: [console/attested_page.py:77](file:///d:/Downloads/抖音逆向/console/attested_page.py#L77)（Chrome CDP 事件循环），[console/second_verify.py:910](file:///d:/Downloads/抖音逆向/console/second_verify.py#L910)（本地回调 HTTP 服务），[console/desktop.py:712](file:///d:/Downloads/抖音逆向/console/desktop.py#L712)（GUI 探活监控），[console/live_bridge.py:684](file:///d:/Downloads/抖音逆向/console/live_bridge.py#L684)（Bridge 监控）
  - 外部子进程: [console/attested_page.py:121](file:///d:/Downloads/抖音逆向/console/attested_page.py#L121)，[console/auth_live.py:248](file:///d:/Downloads/抖音逆向/console/auth_live.py#L248)，[console/mstoken.py:265](file:///d:/Downloads/抖音逆向/console/mstoken.py#L265)，[console/signer_trace.py:200](file:///d:/Downloads/抖音逆向/console/signer_trace.py#L200)，[console/plugin_sandbox.py:755](file:///d:/Downloads/抖音逆向/console/plugin_sandbox.py#L755)

---

### 2. 子代理拓扑
- **结论**:
  - **Orchestrator 与 Worker 关系**: 系统在进程内通过分层监管器驱动，无分布式代理拓扑。
    - 顶层 Orchestrator 为 `TaskSupervisor`，负责全进程所有后台任务的注册、生命周期管理、指数退避重启与重启预算熔断。
    - 采集域由 `CollectorManager` 统筹调度 `RoomCollector` 任务；
    - 插件域由 `PluginHost` 统筹调度插件协程任务或沙箱子进程（`PluginSandbox`）；
    - AI 域由 `LLMRouter` 统筹多模型调用链与兜底降级。
  - **Worker 间通信**: Worker 之间**不直接通信**，无直接对象持有，通过统一的进程内事件总线 `EventBus`（Pub/Sub 模式）或通过共享 DB 读写解耦。
  - **共享资源**:
    - **共享内存**: 存在。进程内共享 TaskRecord 字典、限流器池、配置缓存、LRU 字典及 ContextVar 变量。
    - **共享 DB**: 存在。全系统共享本地单一 SQLite 文件（`console/data/console.db`），WAL 模式支持并发读，异步写队列串行落库。
    - **共享 Redis**: **无（0 处使用）**。代码明确声明为单进程单 worker 架构，禁止引入 Redis 等外部中间件。
  - **并行度上限定义位置**:
    - SaaS 用户并发上限: `VIP_TIERS` 定义（VIP0=1, VIP1=3, VIP2=8, VIP3=20, Admin=999）：[console/user_auth.py:45, 66, 86, 106, 127](file:///d:/Downloads/抖音逆向/console/user_auth.py#L45)
    - 代理流全局并发信号量上限（8）: [console/api.py:6276-6277](file:///d:/Downloads/抖音逆向/console/api.py#L6276-L6277)
    - 共享 HTTP 客户端并发上限（8）与连接池上限（32）: [console/http.py:69, 108, 238](file:///d:/Downloads/抖音逆向/console/http.py#L69)
    - 录像合并/下载线程池上限（4）: [console/live.py:1051, 1065](file:///d:/Downloads/抖音逆向/console/live.py#L1051)
    - DeepSeek Web 适配器线程池上限（`max(4, pool_size * 4)`）: [console/deepseek_web/adapter.py:192](file:///d:/Downloads/抖音逆向/console/deepseek_web/adapter.py#L192)
    - 调度器背压队列容量上限（`scheduler.queue_maxsize`，默认 5000）: [console/scheduler.py:199-201](file:///d:/Downloads/抖音逆向/console/scheduler.py#L199-L201)
    - 任务每小时最大重启预算上限（`scheduler.max_restarts_per_hour`，默认 20）: [console/scheduler.py:255](file:///d:/Downloads/抖音逆向/console/scheduler.py#L255)
- **证据 (文件:行)**:
  - `TaskSupervisor` 统一调度: [console/scheduler.py:192-350](file:///d:/Downloads/抖音逆向/console/scheduler.py#L192-L350)
  - `CollectorManager` 统筹: [console/collector.py:960-1010](file:///d:/Downloads/抖音逆向/console/collector.py#L960-L1010)
  - `PluginHost` 统筹: [console/plugin_host.py:801-830, 1300-1360](file:///d:/Downloads/抖音逆向/console/plugin_host.py#L801-L830)
  - `LLMRouter` 统一路由: [console/llm_router.py:130-230](file:///d:/Downloads/抖音逆向/console/llm_router.py#L130-L230)
  - `EventBus` 事件解耦: [console/events.py:14-110](file:///d:/Downloads/抖音逆向/console/events.py#L14-L110)
  - 单进程禁止 Redis 架构注释: [console/login_guard.py:5-8](file:///d:/Downloads/抖音逆向/console/login_guard.py#L5-L8)

---

### 3. 持久化与中间件
- **结论**:
  - **DB (SQLite, `console/data/console.db`)**: 承担用户鉴权、配置、采集时序、私信消息与审计事件等所有关键路径存储。
  - **Redis**: **全仓未使用（0 处使用）**。
  - **消息队列**: 未使用外部独立消息队列。使用进程内 `asyncio.Queue`、`BoundedQueue`、`EventBus` 与批量双缓冲队列。
  - **外部 API**: 涵盖抖音官方 Web/Passport/Webcast/IM 接口、外部大模型 API、DeepSeek 网页端逆向接口与 DuckDuckGo 搜索接口。
- **证据 (文件:行)**:
  - SQLite 数据表关键路径:
    - `users` (鉴权/密码/VIP/配额): [console/user_auth.py:248-265](file:///d:/Downloads/抖音逆向/console/user_auth.py#L248-L265)
    - `settings` (全局系统配置): [console/store.py:43-48](file:///d:/Downloads/抖音逆向/console/store.py#L43-L48)
    - `cursors` (断点续采游标): [console/store.py:52-58](file:///d:/Downloads/抖音逆向/console/store.py#L52-L58)
    - `collection_tasks` (采集任务状态): [console/store.py:80-90](file:///d:/Downloads/抖音逆向/console/store.py#L80-L90)，[console/collector.py:1218](file:///d:/Downloads/抖音逆向/console/collector.py#L1218)
    - `room_samples`, `room_stats`, `aweme_stats` (时序统计): [console/store.py:93-200](file:///d:/Downloads/抖音逆向/console/store.py#L93-L200)
    - `im_conversations`, `im_messages`, `im_send_log`, `im_reply_log` (私信与去重水位): [console/store.py:335-415](file:///d:/Downloads/抖音逆向/console/store.py#L335-L415)，[console/im_store.py:53-70](file:///d:/Downloads/抖音逆向/console/im_store.py#L53-L70)
    - `im_ws_frames` (WS 抓帧批量持久化): [console/store.py:520-535](file:///d:/Downloads/抖音逆向/console/store.py#L520-L535)，[console/im_ws_store.py:35-130](file:///d:/Downloads/抖音逆向/console/im_ws_store.py#L35-L130)
    - `comment_ai_jobs` (评论 AI 任务): [console/store.py:548-574](file:///d:/Downloads/抖音逆向/console/store.py#L548-L574)
    - `ai_chat_sessions`, `ai_chat_messages` (Web AI 会话): [console/store.py:576-595](file:///d:/Downloads/抖音逆向/console/store.py#L576-L595)
    - `event_log` (审计事件流水): [console/store.py:600-610](file:///d:/Downloads/抖音逆向/console/store.py#L600-L610)
    - `llm_providers`, `llm_credentials` (大模型 Provider 与凭据): [console/llm_registry.py:30-80](file:///d:/Downloads/抖音逆向/console/llm_registry.py#L30-L80)
  - Redis 0 处使用及原因: [console/login_guard.py:5-8](file:///d:/Downloads/抖音逆向/console/login_guard.py#L5-L8)
  - 进程内异步消息队列:
    - `asyncio.Queue` 用于 Store 写入通道: [console/store.py:244-315](file:///d:/Downloads/抖音逆向/console/store.py#L244-L315)
    - `BoundedQueue` 用于背压缓冲: [console/scheduler.py:96-158](file:///d:/Downloads/抖音逆向/console/scheduler.py#L96-L158)
    - `EventBus` 事件解耦: [console/events.py:14-110](file:///d:/Downloads/抖音逆向/console/events.py#L14-L110)
    - `IMWSFrameWriter` 批量落库双缓冲: [console/im_ws_store.py:35-130](file:///d:/Downloads/抖音逆向/console/im_ws_store.py#L35-L130)
  - 外部 API 关键路径:
    - 抖音 Web & Passport: [console/protocol_login.py:130-170](file:///d:/Downloads/抖音逆向/console/protocol_login.py#L130-L170)，[console/protocol_sms.py:120-160](file:///d:/Downloads/抖音逆向/console/protocol_sms.py#L120-L160)
    - 直播 Webcast & 弹幕 WS: [console/webcast_async.py:114-180](file:///d:/Downloads/抖音逆向/console/webcast_async.py#L114-L180)，[console/live_ws.py:120-180](file:///d:/Downloads/抖音逆向/console/live_ws.py#L120-L180)
    - 短视频数据解析: [console/aweme_async.py:350-420](file:///d:/Downloads/抖音逆向/console/aweme_async.py#L350-L420)
    - 评论发布: [console/comment_ai.py:590-620](file:///d:/Downloads/抖音逆向/console/comment_ai.py#L590-L620)
    - 私信 IM: [console/im.py:200-300](file:///d:/Downloads/抖音逆向/console/im.py#L200-L300)，[console/im_send.py:500-640](file:///d:/Downloads/抖音逆向/console/im_send.py#L500-L640)
    - 外部 LLM API: [console/llm_router.py:530-680](file:///d:/Downloads/抖音逆向/console/llm_router.py#L530-L680)
    - DeepSeek 网页端逆向反代: [console/deepseek_web/client.py:100-200](file:///d:/Downloads/抖音逆向/console/deepseek_web/client.py#L100-L200)
    - DuckDuckGo 网页检索: [console/websearch.py:30-100](file:///d:/Downloads/抖音逆向/console/websearch.py#L30-L100)，[console/ai_chat.py:178-193](file:///d:/Downloads/抖音逆向/console/ai_chat.py#L178-L193)

---

### 4. 关键不变量
- **结论**:
  - **余额/配额不可为负**: **代码应用层强制，数据库无 CHECK 约束**。SaaS 配额与 IM 配额均在 Python 锁与事务中读取并前置阻断，剩余额度用 `max(0, limit - used)` 截断；数据库层面无 `CHECK (quota_daily_used <= quota_daily_limit)` 约束。
  - **任务只执行一次**: **部分通过数据库唯一约束/主键强制，部分通过内存抢占式取消或游标水位强制**。
  - **状态机不可回退**: **只靠约定**。全系统均未编写状态机流转合法性校验逻辑，SQL 更新语句中未做原状态前置条件匹配，各业务状态可被直接赋值或覆写。
- **证据 (文件:行)**:
  - 配额不可为负（应用层强制）:
    - SaaS 配额拦截与缺少 DB CHECK: [console/user_auth.py:565, 624-630, 259-260](file:///d:/Downloads/抖音逆向/console/user_auth.py#L565)
    - IM 发送配额预占行计数: [console/im_store.py:181-212](file:///d:/Downloads/抖音逆向/console/im_store.py#L181-L212)
    - AI 每小时调用限额拦截: [console/llm_router.py:201-214, 759-764](file:///d:/Downloads/抖音逆向/console/llm_router.py#L201-L214)
  - 任务只执行一次（强制机制）:
    - 调度任务内存同名抢占取消: [console/scheduler.py:239-243, 263-265](file:///d:/Downloads/抖音逆向/console/scheduler.py#L239-L243)
    - 评论 AI 任务唯一约束与防重: [console/store.py:568, 2856](file:///d:/Downloads/抖音逆向/console/store.py#L568)，[console/comment_ai.py:410-417](file:///d:/Downloads/抖音逆向/console/comment_ai.py#L410-L417)
    - 私信回复主键与水位过滤: [console/store.py:412, 2743-2753](file:///d:/Downloads/抖音逆向/console/store.py#L412)，[console/im_reply.py:338-348](file:///d:/Downloads/抖音逆向/console/im_reply.py#L338-L348)
  - 状态机不可回退（只靠约定）:
    - 采集任务状态覆写: [console/collector.py:1208, 1218](file:///d:/Downloads/抖音逆向/console/collector.py#L1208)
    - IM 状态无前置校验直接 UPDATE: [console/im_store.py:111-118](file:///d:/Downloads/抖音逆向/console/im_store.py#L111-L118)
    - 评论 AI 任务状态直接 UPDATE: [console/store.py:2909-2913](file:///d:/Downloads/抖音逆向/console/store.py#L2909-L2913)
    - 调度器任务状态字符串直接赋值: [console/scheduler.py:258, 263, 272](file:///d:/Downloads/抖音逆向/console/scheduler.py#L258)
    - 登录协议状态直接赋值: [console/protocol_login.py:484-523](file:///d:/Downloads/抖音逆向/console/protocol_login.py#L484-L523)

---

### 5. 认证与权限模型
- **结论**:
  - **工具调用身份鉴权**:
    - 插件工具能力（`PluginContext`）：通过 Manifest 白名单静态声明，运行时由 `ctx.require()` 动态强校验；高危操作受 `security.allow_write` 安全开关限制，禁止写入受保护配置；插件实例动态绑定安装者租户 `installer_owner`，只允许访问属主数据。
    - HTTP API 工具端点：由 `TokenAuthMiddleware` 拦截，区分管理员 Token 与 SaaS 用户会话 Token；配合 `_verify_zero_trust_access` 实施零信任分级权限校验与 VIP 特权检查。
  - **委托链身份传递**:
    - HTTP 请求至下游协程：通过 `current_user_var: ContextVar` 在同一协程调用栈沿 `await` 天然隐式向下传递。
    - 存储层租户隔离传递：通过模块级 `_tenant_scope_var: ContextVar` 传递 `TenantScope`，`Store.query` 自动调用 `_rewrite_tenant_sql` 动态改写 SQL 注入隔离条件。
    - 插件委托链：安装时绑定 `installer_owner`，插件调用 `ctx.store_query` 时由宿主桥接构造对应的 `TenantScope(owner_id=owner)` 传入底层存储。
    - 跨线程传递：线程池不自动继承 ContextVar，调用方在主协程提取出上下文快照作为参数显式传递给线程执行函数。
- **证据 (文件:行)**:
  - 插件权限清单与受保护设置: [console/plugin_manifest.py:46-91, 93-100](file:///d:/Downloads/抖音逆向/console/plugin_manifest.py#L46-L91)
  - 插件能力闸门与 `installer_owner` 租户收口: [console/plugin_host.py:359-373, 394-408, 2096-2108](file:///d:/Downloads/抖音逆向/console/plugin_host.py#L359-L373)
  - 纯 ASGI Token 鉴权中间件: [console/auth.py:425-480](file:///d:/Downloads/抖音逆向/console/auth.py#L425-L480)
  - 零信任端点访问控制: [console/auth.py:309-422](file:///d:/Downloads/抖音逆向/console/auth.py#L309-L422)
  - `current_user_var` 定义与获取: [console/auth.py:42, 57-70, 477](file:///d:/Downloads/抖音逆向/console/auth.py#L42)
  - `_tenant_scope_var` 与 SQL 动态改写: [console/store.py:964-987, 1636-1655, 1700-1708](file:///d:/Downloads/抖音逆向/console/store.py#L964-L987)
  - 异步线程显式传递身份参数: [console/audit_log.py:215-217, 235](file:///d:/Downloads/抖音逆向/console/audit_log.py#L215-L217)

---

### 6. 现有防护清单
- **结论**:
  - **锁 (Locks)**: OS 文件互斥锁、数据库读写锁、内存频控与配置互斥锁、按用户/Provider 隔离的协程锁。
  - **事务 (Transactions)**: SQLite Python 事务管理器、批量落库显式事务提交、WAL 模式。
  - **唯一约束 (Unique Constraints)**: 用户名唯一、评论 AI 任务唯一、私信回复防重主键、消息与会话主键、WS 帧主键、AI 会话主键、媒体库作品租户唯一索引。
  - **幂等键 (Idempotency Keys)**: 私信客户端消息 ID、评论 AI `ON CONFLICT DO UPDATE`、私信回复入库防重与游标水位、设置项与游标保存幂等。
  - **速率限制 (Rate Limiting)**: 令牌桶限流、登录失败锁定、注册频率限制、IM 发送滑动窗口与日限额、AI 每小时调用频控、协议扫码轮询限流退避。
  - **熔断 (Circuit Breakers)**: 任务异常重启预算熔断、LLM Provider 连续故障熔断、无效 API Key 永久失效封禁。
- **证据 (文件:行)**:
  - 锁 (Locks):
    - 操作系统级文件互斥排他锁: [console/singleton.py:21, 50, 115-180](file:///d:/Downloads/抖音逆向/console/singleton.py#L21)
    - 数据库连接与结构读写锁: [console/store.py:1243](file:///d:/Downloads/抖音逆向/console/store.py#L1243)，[console/user_auth.py:32](file:///d:/Downloads/抖音逆向/console/user_auth.py#L32)
    - 内存字典与缓存线程锁: [console/login_guard.py:38](file:///d:/Downloads/抖音逆向/console/login_guard.py#L38)，[console/auth.py:94](file:///d:/Downloads/抖音逆向/console/auth.py#L94)，[console/settings.py:133](file:///d:/Downloads/抖音逆向/console/settings.py#L133)，[console/im_store.py:46](file:///d:/Downloads/抖音逆向/console/im_store.py#L46)
    - 异步协程锁: [console/scheduler.py:31, 68](file:///d:/Downloads/抖音逆向/console/scheduler.py#L31)，[console/ai_chat.py:33, 53-60](file:///d:/Downloads/抖音逆向/console/ai_chat.py#L33)，[console/llm_router.py:143](file:///d:/Downloads/抖音逆向/console/llm_router.py#L143)，[console/http.py:80](file:///d:/Downloads/抖音逆向/console/http.py#L80)
  - 事务 (Transactions):
    - SQLite Python 事务管理器: [console/user_auth.py:609-635, 246](file:///d:/Downloads/抖音逆向/console/user_auth.py#L609-L635)，[console/store.py:1149](file:///d:/Downloads/抖音逆向/console/store.py#L1149)
    - 批量落库显式事务提交: [console/store.py:280-310](file:///d:/Downloads/抖音逆向/console/store.py#L280-L310)，[console/im_store.py:118, 129, 190, 201, 211](file:///d:/Downloads/抖音逆向/console/im_store.py#L118)
    - WAL 事务模式: [console/store.py:38-39](file:///d:/Downloads/抖音逆向/console/store.py#L38-L39)，[console/user_auth.py:210-211](file:///d:/Downloads/抖音逆向/console/user_auth.py#L210-L211)
  - 唯一约束 (Unique Constraints):
    - `users.username`: [console/user_auth.py:250](file:///d:/Downloads/抖音逆向/console/user_auth.py#L250)
    - `comment_ai_jobs`: [console/store.py:568](file:///d:/Downloads/抖音逆向/console/store.py#L568)
    - `im_reply_log`: [console/store.py:412](file:///d:/Downloads/抖音逆向/console/store.py#L412)
    - `im_messages`: [console/store.py:365](file:///d:/Downloads/抖音逆向/console/store.py#L365)
    - `im_conversations`: [console/store.py:339](file:///d:/Downloads/抖音逆向/console/store.py#L339)
    - `im_ws_frames`: [console/store.py:522](file:///d:/Downloads/抖音逆向/console/store.py#L522)
    - `ai_chat_sessions`: [console/store.py:577](file:///d:/Downloads/抖音逆向/console/store.py#L577)
    - `cursors`: [console/store.py:57](file:///d:/Downloads/抖音逆向/console/store.py#L57)
    - `library_items`: [console/store.py:1252](file:///d:/Downloads/抖音逆向/console/store.py#L1252)
    - `llm_credentials`: [console/llm_registry.py:55](file:///d:/Downloads/抖音逆向/console/llm_registry.py#L55)
  - 幂等键 (Idempotency Keys / Mechanisms):
    - 私信发送客户端幂等标识: [console/im_proto.py:150-200](file:///d:/Downloads/抖音逆向/console/im_proto.py#L150-L200)，[console/im_send.py:500-550](file:///d:/Downloads/抖音逆向/console/im_send.py#L500-L550)
    - 评论 AI 任务入库幂等: [console/store.py:2856](file:///d:/Downloads/抖音逆向/console/store.py#L2856)
    - 私信自动回复防重入库幂等: [console/store.py:2766](file:///d:/Downloads/抖音逆向/console/store.py#L2766)
    - 设置项与游标保存幂等: [console/store.py:1714, 1741](file:///d:/Downloads/抖音逆向/console/store.py#L1714)
  - 速率限制 (Rate Limiting):
    - 每账号令牌桶限流: [console/scheduler.py:23-93](file:///d:/Downloads/抖音逆向/console/scheduler.py#L23-L93)
    - 登录失败速率惩罚锁定: [console/login_guard.py:24-30, 47-80](file:///d:/Downloads/抖音逆向/console/login_guard.py#L24-L30)
    - 注册速率限制: [console/login_guard.py:28-29, 82-105](file:///d:/Downloads/抖音逆向/console/login_guard.py#L28-L29)
    - IM 发送滑动窗口与日限流: [console/im_limits.py:39-60](file:///d:/Downloads/抖音逆向/console/im_limits.py#L39-L60)，[console/im_store.py:181-202](file:///d:/Downloads/抖音逆向/console/im_store.py#L181-L202)
    - AI 每小时调用频控: [console/llm_router.py:201-217](file:///d:/Downloads/抖音逆向/console/llm_router.py#L201-L217)
    - 官方协议轮询限流退避: [console/protocol_login.py:37](file:///d:/Downloads/抖音逆向/console/protocol_login.py#L37)
  - 熔断 (Circuit Breakers):
    - 调度任务重启预算熔断: [console/scheduler.py:253-284](file:///d:/Downloads/抖音逆向/console/scheduler.py#L253-L284)
    - LLM Provider 故障熔断器: [console/llm_router.py:9-11, 230-290](file:///d:/Downloads/抖音逆向/console/llm_router.py#L9-L11)
    - 密钥永久封禁熔断: [console/llm_router.py:19-20, 52-54](file:///d:/Downloads/抖音逆向/console/llm_router.py#L19-L20)

---

## UNKNOWNS
1. **外部 Node.js 签名执行物料完整度与真实性能**:
   - 代码中引用了外部 JS 算法物料（如 `out/secsdk/`、`_work/browser_env.js` 与外部 `a_bogus` 签名，详见 [README.md:173-174](file:///d:/Downloads/抖音逆向/README.md#L173-L174)）。由于仓库未完整内嵌全部动态生成物料，实际外部 Node.js 子进程调用的底线开销与网络失败率无法单从代码确定。
2. **多节点/集群部署表现**:
   - 代码严格基于单机单进程单 worker 假设（依赖本地文件锁 `console.lock` 与本地 SQLite WAL）。若强行部署在多机/多节点容器环境，因缺少分布式协调服务（无 Etcd/Consul/Redis），无法从代码确认跨节点并发表现（文档及代码明确禁止此类部署）。
3. **抖音平台服务端风控与动态流控阈值**:
   - 代码中定义的限流退避规则（如 60s/120s/240s 指数退避、429 重试）为客户端根据历史测试编写的固定参数，平台服务端的真实流控周期与风控拦截阈值属于外部黑盒，无法从代码推导。
