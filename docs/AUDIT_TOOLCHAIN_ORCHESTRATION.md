# 工具链与编排层级联失败专项审计报告

> **审计类型**：工具链、编排层、级联失败、编排信任与单实例锁专项审计  
> **审计基线**：只读审计产物，覆盖工具调用链、熔断机制、编排者过度信任、人工检查点、审计日志完整性、资源耗尽与单实例锁失效路径。  
> **代码仓库**：`d:\Downloads\抖音逆向`  
> **状态汇总**：共发现 19 项高危/关键缺陷，全部评级为 **CONFIRMED**。

---

## 1. 工具使用链 (Tool Usage Chain)

### 1.1 外部未受信内容直通大模型并链式驱动平台公开发布 API
- **位置**：[`console/comment_ai.py:305-367`](file:///d:/Downloads/抖音逆向/console/comment_ai.py#L305-L367), [`console/comment_ai.py:470-518`](file:///d:/Downloads/抖音逆向/console/comment_ai.py#L470-L518)
- **触发路径**：评论轮询工具 (`ac.comments_batch` / `ac.comment_replies_batch`) 抓取线上未受信评论文本 $\rightarrow$ 未经业务语义约束直接组装为 `thread` 上下文并送入 `rt.chat` 生成回复 $\rightarrow$ 经基础文本清洗后，若处于自动模式，直接将大模型生成内容传入平台写接口 `ac.comment_publish` 发送到抖音公网作品下。
- **后果**：非预期组合操作 / 绕过检查。不可信外部输入链式驱动 LLM 输出，LLM 输出未经过强类型或结构化校验即直接成为外部高风险写操作的请求入参。
- **现有防护为何不足**：`safety.sanitize_reply` 仅通过静态正则去除 Markdown 代码块与敏感词，无法校验模型幻觉或语义偏移；当 `auto_send=True` 且 `require_approval=False` 时，整个工具链全自动闭环直通写 API。
- **分级**：CONFIRMED

### 1.2 私信消息链式触发协议发信接口
- **位置**：[`console/im_reply.py:434-486`](file:///d:/Downloads/抖音逆向/console/im_reply.py#L434-L486), [`console/im_send.py:743-746`](file:///d:/Downloads/抖音逆向/console/im_send.py#L743-L746)
- **触发路径**：私信同步工具抓取外部用户私信 $\rightarrow$ 提取多轮上下文送入 `rt.chat` $\rightarrow$ 模型生成结果未经人审，在非 dry_run 状态下由代码自动赋予 `confirm=True` 传入 `reply_in_conversation` $\rightarrow$ 最终进入 CDP 或 `IMClient.send` 进行真实网络发信。
- **后果**：非预期组合操作 / 真实发信风险。外部会话输入直接驱动模型生成并转化为平台发信协议包，自动化工具链缺少有效阻断点。
- **现有防护为何不足**：底层 `SendGate.check` 中的人工确认闸门实为空实现（详见 4.1），发信确认标识 `confirm` 由上层编排代码自动补齐。
- **分级**：CONFIRMED

### 1.3 插件工具能力任意链式拼接与配置越权修改
- **位置**：[`console/plugin_host.py:451-458`](file:///d:/Downloads/抖音逆向/console/plugin_host.py#L451-L458), [`console/plugin_host.py:488-500`](file:///d:/Downloads/抖音逆向/console/plugin_host.py#L488-L500), [`console/plugin_manifest.py:102-120`](file:///d:/Downloads/抖音逆向/console/plugin_manifest.py#L102-L120)
- **触发路径**：插件通过 `ctx.call_llm` 获取外部输出 $\rightarrow$ 将该输出无校验地拼入 `ctx.write_setting` 篡改核心配置（如 `scheduler.max_restarts_per_hour`），或构造网络请求 URL 传入 `ctx.http_get`。
- **后果**：绕过检查 / 级联中断。插件可以将外部不可信输入组合为内部控制流破坏操作。
- **现有防护为何不足**：受保护配置白名单 `PROTECTED_SETTINGS` 仅覆盖了 `security.*`、`im.kill_switch` 等少量键值，未将 `scheduler.*` 等调度与熔断参数纳入防护；宿主未对插件内链式调用的组合顺序施加状态约束。
- **分级**：CONFIRMED

---

## 2. 级联失败 (Cascade Failures)

### 2.1 LLMRouter 响应解析异常触发 Fail-Open 假成功与熔断失效
- **位置**：[`console/llm_router.py:867-904`](file:///d:/Downloads/抖音逆向/console/llm_router.py#L867-L904)
- **触发路径**：上游 Provider 响应 HTTP 200，但返回畸形 JSON、空响应或非预期结构 $\rightarrow$ `classify` 仅检查状态码判定为 `OK` $\rightarrow$ `_parse` 抛出解析异常 $\rightarrow$ 异常被 `except Exception: content, pt, ct = "", 0, 0` 捕获吞掉 $\rightarrow$ 执行 `self._mark_key(..., ok=True)` 和 `self._mark_provider(..., True)` $\rightarrow$ 返回 `{"ok": True, "content": ""}`。
- **后果**：级联中断 / Fail-Open 假成功。编排者未 Fail-Closed，而是错误地将畸形响应判定为成功并清零 Provider 连续失败计数；多模型兜底链路 (`chain`) 立即中断，不再尝试后续 fallback 模型，调用方拿到空内容。
- **现有防护为何不足**：`classify` 未做完整 Schema 校验，且解析异常捕获块未触发重试逻辑或标记失败。
- **分级**：CONFIRMED

### 2.2 TaskSupervisor 缺失任务执行超时与挂死检测
- **位置**：[`console/scheduler.py:262`](file:///d:/Downloads/抖音逆向/console/scheduler.py#L262)
- **触发路径**：Worker 任务因死锁、密集死循环或无超时的底层网络调用陷入假死 $\rightarrow$ `await rec.factory()` 永远无法完成。
- **后果**：资源耗尽 / 级联中断。任务无法推进，调度器无法感知其挂死状态，退避重试和重启预算熔断器完全无法介入，系统后台长驻任务永久卡死。
- **现有防护为何不足**：`TaskSupervisor` 仅在任务主动抛出 `Exception` 时才进入异常计数与重启逻辑，对 hang/deadlock 场景缺乏 per-task 超时机制或心跳探针。
- **分级**：CONFIRMED

### 2.3 LLMRouter 缺失 Per-Agent 与 Per-Action-Type 隔离
- **位置**：[`console/llm_router.py:759-766`](file:///d:/Downloads/抖音逆向/console/llm_router.py#L759-L766), [`console/llm_router.py:418-425`](file:///d:/Downloads/抖音逆向/console/llm_router.py#L418-L425)
- **触发路径**：单一插件或某项特定业务在短时间内发起大量畸形请求或高频调用。
- **后果**：级联中断。LLMRouter 的预算与限流为全进程全局共享 (`budget_calls_per_hour`)，熔断器仅在 `provider_id` 粗粒度级别生效。单一任务耗尽配额或击垮 Provider 后，全系统所有业务（IM 回复、评论 AI、Web 助手）全线瘫痪。
- **现有防护为何不足**：未按调用发起者（per-agent）和操作类型（per-action-type，如 chat vs stream）实施配额与熔断隔离。
- **分级**：CONFIRMED

---

## 3. 编排者过度信任 (Orchestrator Over-Trust)

### 3.1 TaskSupervisor 无条件接受长驻任务退出并声明完成
- **位置**：[`console/scheduler.py:262-265`](file:///d:/Downloads/抖音逆向/console/scheduler.py#L262-L265), [`console/collector.py:862-864`](file:///d:/Downloads/抖音逆向/console/collector.py#L862-L864)
- **触发路径**：应长驻运行的 Worker（如 `RoomCollector.run`）因内部控制流提前 `return` 或静默退出 $\rightarrow$ `rec.factory()` 协程正常结束返回 `None`。
- **后果**：绕过检查点 / 虚报完成。`TaskSupervisor` 将其标记为 `rec.state = "done"` 并终止监控循环，长驻任务丢失活性且不再尝试重启。
- **现有防护为何不足**：调度器未区分长驻服务型任务与一次性任务，缺乏期望生命周期状态判定与周期性健康检查。
- **分级**：CONFIRMED

### 3.2 PluginHost 吞噬沙箱子进程初始化异常并虚报成功
- **位置**：[`console/plugin_host.py:1867-1879`](file:///d:/Downloads/抖音逆向/console/plugin_host.py#L1867-L1879), [`console/plugin_host.py:1895-1897`](file:///d:/Downloads/抖音逆向/console/plugin_host.py#L1895-L1897)
- **触发路径**：插件子进程在拉起阶段调用 `on_load` 或 `on_enable` 抛出 `SandboxHookError` $\rightarrow$ 宿主吞掉异常并仅记录 `rec.last_error` $\rightarrow$ 子进程正常退出且退出码为 0。
- **后果**：绕过检查点 / 虚报完成。`PluginHost` 判定 returncode 为 0 即认定成功，进入 `else` 分支将插件标记为 `rec.state = "done"` 并向总线广播完成，掩盖了初始化钩子失败的真实状态。
- **现有防护为何不足**：生命周期钩子失败未作为前置阻断条件，仅依赖子进程最终退出码。
- **分级**：CONFIRMED

---

## 4. 人工检查点 (Human Checkpoints)

### 4.1 `im.require_human_confirm` 闸门后端判定为空实现
- **位置**：[`console/im_send.py:110-111`](file:///d:/Downloads/抖音逆向/console/im_send.py#L110-L111), [`console/im_send.py:116-135`](file:///d:/Downloads/抖音逆向/console/im_send.py#L116-L135)
- **触发路径**：用户在系统配置中开启 `im.require_human_confirm = True`。后台自动回复逻辑调用 `reply_in_conversation(dry_run=False, confirm=True)`。
- **后果**：绕过检查。`SendGate.check` 读取了 `"im.require_human_confirm"` 入 `st` 字典，但在下方的分支拦截代码中**没有任何对该字段的判断**。后台自动回复自赋 `confirm=True` 即可全自动发信，人工确认开关形同虚设。
- **现有防护为何不足**：后端检查逻辑遗漏该配置项的比对判定。
- **分级**：CONFIRMED

### 4.2 评论 AI 人工审核开关可被低权限 SaaS 用户随意绕过
- **位置**：[`console/auth.py:400-402`](file:///d:/Downloads/抖音逆向/console/auth.py#L400-L402), [`console/api.py:1596-1615`](file:///d:/Downloads/抖音逆向/console/api.py#L1596-L1615)
- **触发路径**：任意登录的 SaaS 用户（如 VIP0）向 `PATCH /api/comment_ai/config` 提交请求，将 `require_approval` 置为 `False` 且 `auto_send` 置为 `True`。
- **后果**：破坏性操作无安全否决权。前置鉴权中间件对 `/api/comment_ai/*` 全量免特权放行，低权限用户可关闭人工审核开关，使评论直接发布至线上。
- **现有防护为何不足**：端点鉴权规则对关键业务配置接口缺乏 RBAC 角色要求（未强制校验 `admin`）。
- **分级**：CONFIRMED

---

## 5. 审计日志完整性 (Audit Log Integrity)

### 5.1 日常数据维护导致 `event_log` 审计流水被全量物理擦除
- **位置**：[`console/store.py:3487-3505`](file:///d:/Downloads/抖音逆向/console/store.py#L3487-L3505), [`console/api.py:2120-2127`](file:///d:/Downloads/抖音逆向/console/api.py#L2120-L2127)
- **触发路径**：后台维护循环每日定时执行 `st.prune(raw_days=30)`。
- **后果**：日志被篡改 / 审计记录全量丢失。清理逻辑中计算保留时间戳时错误书写为 `cut = cut_raw * 3`。因为 `cut_raw` 为当前 Epoch 时间戳减去 30 天（数值约为 $1.7 \times 10^9$ 秒），乘以 3 后高达 $5.1 \times 10^9$ 秒（相当于公元 2131 年）。执行 `DELETE FROM event_log WHERE ts < cut` 会将**库内所有历史和当前的事件审计日志（含任务熔断、插件崩溃、安全拦截等）全量抹除**。
- **现有防护为何不足**：未对删除阈值进行上限截断，未区分业务数据与安全合规审计表。
- **分级**：CONFIRMED

### 5.2 插件数据读取与委派决策缺失审计留痕
- **位置**：[`console/plugin_host.py:538-560`](file:///d:/Downloads/抖音逆向/console/plugin_host.py#L538-L560), [`console/plugin_host.py:444-450`](file:///d:/Downloads/抖音逆向/console/plugin_host.py#L444-L450), [`console/plugin_host.py:531-536`](file:///d:/Downloads/抖音逆向/console/plugin_host.py#L531-L536)
- **触发路径**：插件调用 `ctx.store_query`（读库）、`ctx.read_setting`（读取系统设置）、`ctx.read_accounts`（获取账号信息）。
- **后果**：审计日志不完整。上述操作仅在内存执行计数器自增 `self._note(...)`，完全不向 `audit_logs` 或 `event_log` 写入持久化日志，无法审计插件对敏感数据或配置的窥探行为。
- **现有防护为何不足**：审计设计只覆盖部分写动作与拒绝事件，忽略了数据读取与委托调用链。
- **分级**：CONFIRMED

### 5.3 审计日志非 Append-Only 且与业务存储混部
- **位置**：[`console/audit_log.py:58-74`](file:///d:/Downloads/抖音逆向/console/audit_log.py#L58-L74), [`console/store.py:231-236`](file:///d:/Downloads/抖音逆向/console/store.py#L231-L236)
- **触发路径**：系统直接将 `audit_logs` 和 `event_log` 写入主数据库 `console/data/console.db`。
- **后果**：日志可被篡改。审计数据与业务数据未物理分离，无外部远程日志推送（Syslog/SIEM），数据库内缺少只增（Append-Only）约束与行签名。
- **现有防护为何不足**：本地单 SQLite 架构无不可篡改保障机制。
- **分级**：CONFIRMED

---

## 6. 资源耗尽 (Resource Exhaustion)

### 6.1 `TaskSupervisor` 并行任务数无硬上限
- **位置**：[`console/scheduler.py:233-243`](file:///d:/Downloads/抖音逆向/console/scheduler.py#L233-L243)
- **触发路径**：业务逻辑或插件高频调用 `TaskSupervisor.spawn(unique_name, factory)` 注入不同名称的任务。
- **后果**：资源耗尽。`TaskSupervisor` 仅对同名任务做覆盖清理，对异名任务数量（`len(self._records)`）未设任何硬上限，可导致 `asyncio.Task` 爆炸与内存耗尽。
- **现有防护为何不足**：未引入任务池总容量限制。
- **分级**：CONFIRMED

### 6.2 `EventBus` 异步 Handler Task 无界派生
- **位置**：[`console/events.py:348-350`](file:///d:/Downloads/抖音逆向/console/events.py#L348-L350), [`console/events.py:368-385`](file:///d:/Downloads/抖音逆向/console/events.py#L368-L385)
- **触发路径**：面对 `room.danmaku` 等高频事件，若有插件注册了异步 handler。
- **后果**：资源耗尽 / 调度阻塞。`publish` 对每个异步 handler 直接调用 `asyncio.create_task` 丢入 `self._pending` 集合；`_pending` 没有任何容量上限与信号量流控。高频弹幕下瞬间生成数万协程，直接引发 OOM。
- **现有防护为何不足**：环形缓冲区只限制了历史日志条数，未对并发执行的 Handler 任务施加背压。
- **分级**：CONFIRMED

### 6.3 `Store` 写入队列为无界 `asyncio.Queue`
- **位置**：[`console/store.py:1307`](file:///d:/Downloads/抖音逆向/console/store.py#L1307), [`console/store.py:1605`](file:///d:/Downloads/抖音逆向/console/store.py#L1605)
- **触发路径**：高频采集或抓帧数据大量涌入，而 SQLite 发生磁盘 I/O 拥塞。
- **后果**：资源耗尽 / 队列打满。`Store._q` 初始化为无界 `asyncio.Queue()`（未设 `maxsize`）。写入延迟时，队列持续积压耗尽系统内存。
- **现有防护为何不足**：系统在 `scheduler.py` 中实现了带背压策略的 `BoundedQueue`，但存储核心 `Store` 却使用了无界队列。
- **分级**：CONFIRMED

### 6.4 插件子进程内存限制在 Windows 上未执行且子进程数无上限
- **位置**：[`console/plugin_sandbox.py:42-43`](file:///d:/Downloads/抖音逆向/console/plugin_sandbox.py#L42-L43), [`console/plugin_sandbox.py:683-684`](file:///d:/Downloads/抖音逆向/console/plugin_sandbox.py#L683-L684), [`console/plugin_host.py:1337-1360`](file:///d:/Downloads/抖音逆向/console/plugin_host.py#L1337-L1360)
- **触发路径**：启用了多个声明 `isolation: subprocess` 的插件，或子进程内执行高内存消耗操作。
- **后果**：资源耗尽。Windows 环境下 `plugins.sandbox_mem_mb` 仅为建议值（Advisory，未强制生效）；同时子进程数量缺乏总数上限，可被耗尽进程句柄和物理内存。
- **现有防护为何不足**：未引入 Windows JobObject 等系统级内存限制沙箱原语。
- **分级**：CONFIRMED

### 6.5 大模型上下文长度配置成为未生效的幽灵配置
- **位置**：[`console/settings.py:185`](file:///d:/Downloads/抖音逆向/console/settings.py#L185), [`console/llm_router.py:744-865`](file:///d:/Downloads/抖音逆向/console/llm_router.py#L744-L865)
- **触发路径**：调用方或插件向 `ctx.call_llm` 传递超大体积的 `messages` 列表。
- **后果**：资源耗尽。配置项 `ai.max_ctx_chars` 在设置字典中声明，但在 `LLMRouter.chat` 及插件调用链路上从未被读取或校验，允许超限请求进入下游消耗大量内存与配额。
- **现有防护为何不足**：配置参数未与执行逻辑绑定。
- **分级**：CONFIRMED

---

## 7. 单实例锁失效路径 (Singleton Lock Failure Paths)

### 7.1 直接启动 ASGI/Uvicorn 导致单实例锁被完全绕过
- **位置**：[`console/singleton.py:31-33`](file:///d:/Downloads/抖音逆向/console/singleton.py#L31-L33), [`console/run.py:21`](file:///d:/Downloads/抖音逆向/console/run.py#L21), [`console/api.py:31`](file:///d:/Downloads/抖音逆向/console/api.py#L31)
- **触发路径**：通过命令行执行 `uvicorn console.api:app --workers 4` 或在容器中直接启动 Uvicorn。
- **后果**：绕过检查 / 数据库破坏。`console/singleton.py` 显式注明禁止将锁放进 FastAPI 的 `lifespan`；单实例锁仅在 `console/run.py` 的 `__main__` 块中调用。直接调用 Uvicorn 会 100% 绕过单实例锁，多 Worker 实例同时并发写 `console.db`，破坏单写者假设并导致锁死。
- **现有防护为何不足**：互斥锁未置于核心生命周期中，仅作为外层启动包装。
- **分级**：CONFIRMED

### 7.2 崩溃残留孤儿进程泄漏句柄导致服务永久无法启动
- **位置**：[`console/singleton.py:299-301`](file:///d:/Downloads/抖音逆向/console/singleton.py#L299-L301), [`console/run.py:26-29`](file:///d:/Downloads/抖音逆向/console/run.py#L26-L29)
- **触发路径**：控制台主进程异常终止，但拉起的子进程（如 Chrome、Node.js 签名计算子进程）作为孤儿进程残留，且继承了文件描述符。
- **后果**：级联中断 / 拒绝服务。`singleton.py` 检测到原持有者 PID 已死，提示锁已 `stale`。在 Windows 下，因孤儿进程仍持有该文件锁，文件无法被删除，再次启动服务会因无法加锁而持续退出。
- **现有防护为何不足**：拉起外部子进程时未严格启用 `close_fds=True`，导致文件锁句柄泄漏给子进程。
- **分级**：CONFIRMED

### 7.3 Desktop 启动时盲删锁文件引发竞态重入
- **位置**：[`console/desktop.py:312-317`](file:///d:/Downloads/抖音逆向/console/desktop.py#L312-L317), [`console/desktop.py:651-659`](file:///d:/Downloads/抖音逆向/console/desktop.py#L651-L659)
- **触发路径**：桌面客户端启动时执行 `stop_existing()` 清理逻辑。
- **后果**：绕过检查 / 多实例并发。`desktop.py` 在杀进程未完全释放时主动调用 `_LOCK_FILE.unlink()` 强删锁文件，导致后续并发拉起的实例成功创建新锁，产生双实例并存。
- **现有防护为何不足**：删文件操作破坏了 OS 文件锁的自愈互斥语义。
- **分级**：CONFIRMED

### 7.4 独立 CLI 交互式登录入口缺少锁保护
- **位置**：[`console/auth_live.py:590-600`](file:///d:/Downloads/抖音逆向/console/auth_live.py#L590-L600)
- **触发路径**：运行 `start_gui.cmd login`（即 `python -m console.auth_live`）。
- **后果**：绕过检查 / 资源覆写。该入口未包含任何 `_singleton.acquire` 调用，可在主服务运行期间并发拉起，冲突修改 Chrome Profile 和凭据文件。
- **现有防护为何不足**：CLI 工具入口缺乏全局互斥管理。
- **分级**：CONFIRMED

---

## NOT_COVERED

1. **并发交错与原子性竞争**：按照审计范围约束（不碰并发交错），未对多协程/线程环境下 SQLite WAL 竞争、内存字典更新竞争及 ContextVar 跨线程边界丢失做交错审计。
2. **提示词注入与越狱语义**：按照审计范围约束（不碰注入语义），未对通过评论或私信构造的 Jailbreak / Prompt Injection 对安全分类器 `classify_input` 的穿透性做对抗测试。
3. **AST 级 SQL 注入绕过**：仅审计了 SQL 只读校验与租户改写的编排逻辑，未对 SQLite 词法分析器 `_sql_tokens` 是否存在 AST 语法歧义注入做渗透验证。
4. **外部 Node.js 签名执行体与 Chrome CDP 内部行为**：代码库依赖的本地动态生成资产（如 `out/secsdk/` 与外部 `a_bogus` 运行体）未完整包含在仓库内，其子进程底层的真实崩溃概率与风控黑盒行为无法完全由源码推演。
