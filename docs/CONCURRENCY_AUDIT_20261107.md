# 并发与竞态专项审计报告 (Concurrency & Race Condition Audit)

- **审计时间**：2026-11-07
- **目标系统**：抖音逆向控制台 (Console)
- **并发模型**：单进程单 worker asyncio (FastAPI + Uvicorn) + 线程池卸载 (`to_thread`/`run_in_executor`) + 独立常驻后台线程 + 本地 SQLite (WAL 模式 + 单写协程队列) + 进程级文件互斥锁 (`console.lock`)
- **审计重点**：数据竞争、原子性、死锁、状态机震荡、队列一致性与标志过期

---

## 目录
1. [RMW 无锁 (Read-Modify-Write)](#1-rmw-无锁-read-modify-write)
2. [非原子多步 (Check-Then-Claim)](#2-非原子多步-check-then-claim)
3. [数据库原子性与跨锁争用](#3-数据库原子性与跨锁争用)
4. [标志过期 (Flag Staleness / TOCTOU)](#4-标志过期-flag-staleness--toctou)
5. [异步/线程/子进程共享状态](#5-异步线程子进程共享状态)
6. [幂等性与去重失效](#6-幂等性与去重失效)
7. [部分状态变异 (Partial State Mutation)](#7-部分状态变异-partial-state-mutation)
8. [锁顺序与死锁风险](#8-锁顺序与死锁风险)
9. [状态机并发与震荡](#9-状态机并发与震荡)
10. [单写队列语义与写后读不一致](#10-单写队列语义与写后读不一致)
11. [未覆盖范围 (NOT_COVERED)](#11-未覆盖范围-not_covered)
12. [整改建议优先级矩阵](#12-整改建议优先级矩阵)

---

## 1. RMW 无锁 (Read-Modify-Write)

### 1.1 大模型 Provider 失败熔断计数与降级 RMW
- **位置**：`console/llm_router.py:414-424`
- **并发交错时序**：
  - **T1**：并发请求 1 调用 Provider A 失败，触发 `_mark_provider(pid, ok=False)`。执行 `row = self.store.query_one("SELECT fail_streak FROM llm_providers WHERE id=?", (pid,))`（414-415 行），读到 `fail_streak = 2`。
  - **T2**：并发请求 2 调用 Provider A 亦失败，执行 `store.query_one`（414-415 行）。由于 T1 写入仍缓冲在队列中尚未提交，T2 同样读取到 `fail_streak = 2`。
  - **T1**：计算 `fs = 2 + 1 = 3`（416 行）。命中阈值 `fs >= provider_fail_threshold (3)`，触发熔断，`self.stats["breaker_tripped"] += 1`（420 行）。向写队列提交 `UPDATE llm_providers SET fail_streak=3, state='open', cooldown_until=...`（421-424 行）。
  - **T2**：计算 `fs = 2 + 1 = 3`。亦判定命中阈值，`self.stats["breaker_tripped"] += 1` 再次自增。向写队列提交 `UPDATE llm_providers SET fail_streak=3, ...`。
- **触发频率**：中（上游大模型服务发生瞬时超时或 5xx 抖动，并发请求同时失败时必现）。
- **后果**：计数静默丢失（2 次失败仅增加 1 次计数）；熔断指标 `breaker_tripped` 被虚假双计；若其中一个并发线程恰好成功，可能覆盖失败状态或导致状态震荡。
- **现有防护为何不足**：对比 `console/llm_router.py:401`（模型级使用了 SQL 原生原子自增 `fail_count=fail_count+1`），`_mark_provider` 却退化为 Python 层先读再写，且中间无锁、无事务、无 CAS。
- **分级**：`CONFIRMED`

### 1.2 大模型凭证 (Credential) 失败重试与指数退避 RMW
- **位置**：`console/llm_router.py:361-391`
- **并发交错时序**：
  - **T1**：调用模型触发限流（429 RATE_LIMIT），进入 `_mark_credential`。执行 `row = self.store.query_one("SELECT fail_count FROM llm_credentials WHERE id=?", (cid,))`（361-362 行），读到 `fail_count = 1`。
  - **T2**：同凭据的并发调用亦触发 429，执行 `self.store.query_one`（361-362 行），读到旧值 `fail_count = 1`。
  - **T1**：计算 `fc = 1 + 1 = 2`（364 行），按 `2^(2-1)` 计算退避时间 `cd = base * 2`，提交写入（387-391 行）。
  - **T2**：计算 `fc = 1 + 1 = 2`，同样按 `cd = base * 2` 计算退避时间，提交写入覆盖 T1。
- **触发频率**：高（高并发场景下命中上游 429 限流时必定成批触发）。
- **后果**：失败计数少算，指数退避时间无法正常翻倍，导致对上游 API 持续轰炸引发凭据被封禁。
- **现有防护为何不足**：依赖单写队列异步写入，但读路径走直接连接，且写入并非原子 SQL。
- **分级**：`CONFIRMED`

---

## 2. 非原子多步 (Check-Then-Claim)

### 2.1 租户绑定账号配额 Check 与 Claim 分离
- **位置**：`console/api.py:4994-5003`、`console/user_auth.py:643-658`
- **并发交错时序**：
  - **前提**：用户为 VIP0 等级（`max_accounts = 1`），当前绑定 0 个账号。
  - **T1**（线程池 Worker 1）：收到 `POST /api/accounts/add` 请求。执行 `user_accts = [a for a in st.list() if getattr(a, "owner_id", "admin") == u["id"]]`（4994 行），得到 `len = 0`。
  - **T2**（线程池 Worker 2）：收到另一并发 `POST /api/accounts/add` 请求。执行 4994 行，同样得到 `len = 0`。
  - **T1**：调用 `check_account_binding_limit(u["id"], 0)`（4995 行），返回 `(True, "")` 放行。
  - **T2**：调用 `check_account_binding_limit(u["id"], 0)`，返回 `(True, "")` 放行。
  - **T1**：调用 `st.add(...)`（5003 行），内部获取 `_STORE_LOCK`，落盘，新增第 1 个账号。
  - **T2**：调用 `st.add(...)`，内部获取 `_STORE_LOCK`，落盘，新增第 2 个账号。
- **触发频率**：中（用户快速双击或脚本并发添加账号时触发）。
- **后果**：配额被击穿，低权限租户可无限制突破会员等级上限绑定多个账号。
- **现有防护为何不足**：`add_account` 为同步路由（`def`），运行于 AnyIO 线程池；`check_account_binding_limit` 仅是无锁入参判定，底层的 `AccountStore._STORE_LOCK` 仅保护内部 dict 写入，不感知且不校验租户的 VIP 配额。
- **分级**：`CONFIRMED`

### 2.2 自动私信回复频率闸门与发送更新分离
- **位置**：`console/im_reply.py:248-258`、`console/im_reply.py:351-354`、`console/im_reply.py:482-483`
- **并发交错时序**：
  - **T1**：收到对方用户 P 发送的消息 M1。`_inflight_key` 为 `m:M1`，获取占位成功（352 行）。进入 `_allowed` 检查（248 行），读取 `self._last.get((account_id, peer))` 为 0，判定未在冷却中，放行。进入异步大模型生成 `await rt.chat(...)`（434 行），协程挂起让出控制权。
  - **T2**：500ms 后收到同用户 P 发送的追问消息 M2。`_inflight_key` 为 `m:M2`（消息 ID 不同，不互斥），获取占位成功。进入 `_allowed` 检查，由于 T1 仍在等待 LLM，`self._last` 依然为 0，`self.store.auto_reply_peer_last` 亦无记录，放行！T2 同样进入 `await rt.chat(...)`。
  - **T1**：LLM 生成完毕，调用 `reply_in_conversation` 发送成功，更新 `self._last[(account_id, peer)] = time.time()`（482 行）。
  - **T2**：LLM 生成完毕，再次向对方用户 P 发出第二条回复！
- **触发频率**：高（真实用户发私信通常成对或连续多条发送）。
- **后果**：`peer_cooldown_s` 冷却时间与 `max_per_hour` 配额完全失效，向同一用户并发发送多次回复，导致账号被抖音风控封号。
- **现有防护为何不足**：`_inflight` 仅按单个 `server_message_id` 去重；`_allowed` 仅为只读校验，而真正的配额占位更新（`_last`、`_sent`）被推迟到了发送成功的终态（482 行），中间存在数秒的外部网络 I/O 空窗期。
- **分级**：`CONFIRMED`

---

## 3. 数据库原子性与跨锁争用

### 3.1 跨模块双独立 RLock 访问同一 SQLite 文件导致写锁冲突与静默丢弃
- **位置**：`console/user_auth.py:31-32`、`console/store.py:1243-1244`、`console/store.py:1578-1595`
- **并发交错时序**：
  - **背景**：`user_auth.py` 与 `store.py` 均指向物理文件 `console/data/console.db`，但各自独立维护进程内互斥锁：`user_auth._DB_LOCK` 与 `store._lock`。
  - **T1**（线程池 Worker）：执行 `consume_user_quota`（606 行），获取 `_DB_LOCK`，打开新连接 `conn`，开启显式事务 `with conn:` 执行配额更新。
  - **T2**（事件循环主线程）：`Store._writer_loop` 触发批量落库 `_flush()`（1578 行），获取 `self._lock`，使用常驻连接 `self._conn` 执行 `cur.executemany(...)` 并 `self._conn.commit()`。
  - **SQLite 底层**：由于 SQLite 在同一时刻仅允许一个写事务持有排他锁，T1 持有写事务未释放时，T2 遭遇 `database is locked`。
  - **T2**：在 1587 行捕获异常，执行 `self._dead_letter(stmt, rows, exc)`（1594 行），直接放弃本次写入并落盘至 `.deadletter.jsonl`。
- **触发频率**：中（高并发接口请求频繁扣除配额，与后台长驻写入批次重叠时触发）。
- **后果**：静默丢失数据。采集数据、操作日志或会话状态未真正入库，而是被旁路抛弃到 deadletter 文件中。
- **现有防护为何不足**：单写队列设计假设了“全系统仅通过单协程写入 SQLite”，但 `user_auth.py` 完全绕过了写队列自行开启新连接写入，且两套代码的互斥锁互不相通。
- **分级**：`CONFIRMED`

---

## 4. 标志过期 (Flag Staleness / TOCTOU)

### 4.1 评论 AI 批量扫描期间安全停机标志失效
- **位置**：`console/comment_ai.py:292-297`、`console/comment_ai.py:344`、`console/comment_ai.py:506-507`
- **并发交错时序**：
  - **T1**：后台扫描循环执行 `_scan`。在扫描开始时（292 行）执行一次权限闸门评估：`can_publish, gate_reason = self._gate(cfg)`，计算出 `can_publish = True`。
  - **T1**：进入长耗时循环（300-373 行），逐个作品、逐条评论遍历，期间穿插多次 `asyncio.sleep` 与大模型调用。
  - **T2**：管理员在后台发现异常，紧急在系统设置中将全局写开关关闭（`security.allow_write = False`）或关闭评论 AI（`comment_ai.enabled = False`）。
  - **T1**：仍然在长循环中处理后续评论。调用 `_maybe_reply` 时，直接沿用了 292 行传入的旧局部变量 `can_publish=True`。
  - **T1**：在 506 行执行 `if not can_publish:` 判定为假，直接调用 `self._publish(ac, aweme_id, cid, root, out)`（507 行）向抖音公网发布真实评论。
- **触发频率**：高（扫描任务执行往往持续数分钟，运维或用户紧急关闭开关后必现）。
- **后果**：系统紧急制动失效，已被禁用的功能依然向外部发布公网内容，造成违规或舆情事故。
- **现有防护为何不足**：权限和开关只在任务启动入口检查一次，执行阶段完全盲信初始标志，未在调用写操作 API 前复核实时配置。
- **分级**：`CONFIRMED`

---

## 5. 异步/线程/子进程共享状态

### 5.1 ContextVar 跨线程复制单向性导致审计日志重复生成
- **位置**：`console/auth.py:529, 544-548`、`console/audit_log.py:27, 207`
- **并发交错时序**：
  - **T1**（主事件循环）：HTTP 请求进入 `TokenAuthMiddleware`。执行 `audit_tok = audit_recorded_var.set(False)`（529 行）。
  - **T1 -> T2**：路由为同步函数（`def video_detail` 或 `def add_account`），FastAPI 通过 AnyIO 线程池将调用卸载至子线程 T2。此时 Python 自动为 T2 创建 context 的快照副本。
  - **T2**（线程池 Worker）：业务执行完成，调用 `record_audit(...)`。内部执行 `audit_recorded_var.set(True)`（`audit_log.py:207`）。注意：此更新只发生在线程 T2 拥有的 Context 副本内！
  - **T2 -> T1**：子线程返回，主协程唤醒。主协程进入中间件的 `finally:` 代码块（542 行）。
  - **T1**：读取主线程 context 中的变量：`audit_recorded_var.get()`，其返回值**依然是初始的 `False`**！
  - **T1**：由于判断为 `not audit_recorded_var.get()`，再次触发 `_dispatch_auto_audit(...)`（545 行）。
- **触发频率**：高（凡是在同步 def 路由中手动记录审计日志且未透传 request 对象的接口必现）。
- **后果**：同一用户操作重复插入两条审计日志流水，统计调用量虚高 100%。
- **现有防护为何不足**：开发者未理解 Python `contextvars` 在跨线程（`run_in_executor`/`to_thread`）时是“写时复制”（Copy-on-write）副本，子线程对 `ContextVar` 的变更绝不会回传给父协程。
- **分级**：`CONFIRMED`

### 5.2 常驻 WebSocket 接收线程直连抢占 SQLite 主连接导致事件循环卡死
- **位置**：`console/im_ws.py:1221-1231`、`console/store.py:1243-1245`
- **并发交错时序**：
  - **T1**（后台常驻线程）：由 `im_ws.py:1349` 启动的独立常驻线程持续监听推送，收到大批消息帧后调用 `push_to_messages`。
  - **T1**：在 1221 行执行 `with st._lock:`，获取 `Store` 实例的单一互斥锁，并在共享的 `st._conn` 上执行 `executemany` 及 `commit()`（阻塞磁盘写，耗时数十至数百毫秒）。
  - **T2**（主事件循环线程）：FastAPI 处理任意前端查询（如 `GET /api/user/info`），调用 `store.query(...)`。
  - **T2**：在 `console/store.py:1625` 遭遇 `with self._lock:`，由于 T1 持有锁，主事件循环线程直接被操作系统互斥体**同步阻塞挂起**。
- **触发频率**：中（私信频繁通信或高并发抓帧时偶发）。
- **后果**：整个 FastAPI 单进程事件循环完全被阻塞冻结，所有在途的 HTTP 请求、SSE 推送、弹幕转发产生严重毛刺或超时断连。
- **现有防护为何不足**：虽然加了 `threading.RLock` 防止连接并发损坏，但违背了“绝不在 asyncio 主线程同步等待重度工作线程释放线程锁”的异步基本准则。
- **分级**：`CONFIRMED`

---

## 6. 幂等性与去重失效

### 6.1 评论 AI 人工审核队列并发审批导致重复外发
- **位置**：`console/comment_ai.py:574-609`、`console/store.py:2906-2915`
- **并发交错时序**：
  - **T1**：管理员 A 点击待审核评论 #101 的“放行”按钮，触发 `resolve(101, "send")`。在 574 行读取 `job = self.store.comment_ai_job(101)`。
  - **T2**：管理员 B 同时点击放行，或管理员 A 发生网络卡顿时快速双击，发起并发请求。同样在 574 行读取到同一条状态为 `pending` 的 job。
  - **T1**：在 601 行执行 `ok, res = await self._publish(...)`，调用抖音公网接口发布评论。
  - **T2**：由于 T1 的状态尚未变更，T2 同样执行 601 行调用抖音公网接口发布评论。
  - **T1**：发布成功，在 608 行将状态更新为 `sent`。
  - **T2**：发布成功，再次将状态更新为 `sent`。
- **触发频率**：中（后台审核人员双击或多操作员同时协作时触发）。
- **后果**：在目标作品评论区中重复发出完全相同的机器人回复，造成恶劣的刷屏副作用。
- **现有防护为何不足**：代码在读取 job 后完全没有校验 `job["status"] != "pending"`；在调用外部发布 API 之前没有做前置 CAS 状态占位锁定；`store.resolve_comment_ai` 内部的 SQL 亦未加 `WHERE id=? AND status='pending'` 保护。
- **分级**：`CONFIRMED`

### 6.2 异步写队列缓冲导致私信自动回复防重水位穿透
- **位置**：`console/im_reply.py:335-360`、`console/store.py:2764-2774`
- **并发交错时序**：
  - **T1**：收到私信消息 M1。通过进程内占位 `_inflight_try_acquire` 锁住 M1（352 行）。处理完毕后在 357 行进入 `_finalize`，调用 `await self.store.write_im_reply_log(...)`。
  - **T1**：`write_im_reply_log` 内部调用 `self.submit(...)`（`store.py:2765`），仅仅是将行数据压入 `self._q` 内存队列，**并未落盘，亦未执行 flush**！
  - **T1**：退回到 `finally:` 代码块（359 行），执行 `self._inflight.pop(key, None)`，内存占位锁**被立即释放**。
  - **T2**：在 1.0 秒批次缓冲延迟期（`BATCH_LINGER = 1.0`）内，系统通过轮询或重新连接再次抓取到包含 M1 的消息列表。
  - **T2**：执行 338 行：`self.store.im_reply_seen(account_id, cid, mid)` 与 `im_reply_watermark`。由于两者直接查询 SQLite 磁盘表，而 T1 的写入还在内存队列缓冲中，查询结果返回 `False`（未见过）！
  - **T2**：执行 352 行：`_inflight_try_acquire`，由于 T1 已在 `finally` 中将其 pop，T2 顺利抢占到内存锁！
  - **T2**：T2 穿透了防重逻辑，再次调用大模型并向该用户发送了第二遍完全相同的自动回复。
- **触发频率**：中（消息轮询与推送重叠，或短时间内网络抖动重新拉取增量消息时触发）。
- **后果**：重复发送私信，造成违规刷屏并消耗大模型 Token。
- **现有防护为何不足**：虽然 DB 端建有主键 `(account_id, conversation_id, msg_id)`，但在判定与防重检查时，数据尚未落库；且进程内互斥锁释放过早（在真正 DB 落盘前就已释放）。
- **分级**：`CONFIRMED`

---

## 7. 部分状态变异 (Partial State Mutation)

### 7.1 有界队列背压配置动态更新遗漏底层队列 maxsize
- **位置**：`console/scheduler.py:108`、`console/scheduler.py:112-118`、`console/scheduler.py:124`
- **并发交错时序**：
  - 初始化时，`BoundedQueue` 创建了 `self._q = asyncio.Queue(maxsize=self.maxsize)`（108 行，默认 5000）。
  - 运行时通过 `configure(maxsize=100)` 热更新背压容量（112 行）。
  - `configure` 仅更新了外层对象属性 `self.maxsize = 100`（115 行），但**完全没有同步更新内部已分配的 `self._q._maxsize`**。
  - 上游生产者调用 `push(item)`（123 行），内部执行 `if not self._q.full():`（124 行）。
  - `self._q.full()` 读取的是底层 `self._q._maxsize`（仍为 5000），导致背压阈值从未生效，队列继续膨胀直至 5000。
- **触发频率**：高（只要通过设置面板热更新 `scheduler.queue_maxsize` 即刻触发）。
- **后果**：配置不一致，预期的背压丢弃（`drop_oldest`/`drop_newest`）或流控阻塞完全失效。
- **现有防护为何不足**：典型的“只改了包装层新字段，遗漏了核心被包装对象的状态变异”。
- **分级**：`CONFIRMED`

---

## 8. 锁顺序与死锁风险

### 8.1 批处理错误落盘在锁内执行同步文件写
- **位置**：`console/store.py:1558-1564`、`console/store.py:1578-1595`
- **并发交错时序**：
  - 主事件循环在 `_writer_loop` 中执行 `_flush()`，通过 `with self._lock:` 持有锁。
  - 若某批次 SQL 执行发生异常，进入 `except` 分支，直接调用同步辅助方法 `self._dead_letter(stmt, rows, exc)`（1594 行）。
  - 在 `_dead_letter` 中（1558 行），代码在依然持有 `self._lock` 的前提下，同步执行了 `with open(path, "a") as f: f.write(...)`。
  - 若磁盘负载高、处于网络共享盘挂载环境或发生磁盘 I/O 挂起，锁将被长时间占有，阻塞全仓所有试图查询 SQLite 的业务协程和线程。
- **触发频率**：低（仅在写入失败落死信队列且磁盘 I/O 阻塞时触发）。
- **后果**：锁被重度 I/O 霸占，导致并发读写挂起超时。
- **现有防护为何不足**：锁的粒度过大，将无关的磁盘写入包含在了互斥保护区内。
- **分级**：`CONFIRMED`

---

## 9. 状态机并发与震荡

### 9.1 同名任务抢占生成 (Spawn) 时旧任务取消将新任务状态震荡覆盖为 "cancelled"
- **位置**：`console/scheduler.py:236-243`、`console/scheduler.py:258-269`
- **并发交错时序**：
  - **T1**（旧任务 Task A）：正在运行任务 `foo`，持有的 `TaskRecord` 为 `rec`，处于 `await rec.factory()` 中，状态为 `rec.state = "running"`。
  - **T2**（调用方）：调用 `spawn("foo", new_factory)` 重新拉起同名任务。
  - **T2**：在 236 行获取既有对象：`rec = self._records.get("foo")`。将 `rec.factory` 替换为 `new_factory`（237 行）。
  - **T2**：在 241 行执行 `old.cancel()`（取消 Task A）。
  - **T2**：在 242 行启动新协程：`rec.task = asyncio.create_task(self._run(rec))`（新任务 Task B）。
  - **Task B**（新协程）：优先被事件循环唤醒，执行 258 行：`rec.state = "running"`，通知 `running`，开始执行新工厂代码。
  - **Task A**（旧协程）：从取消异常点被唤醒，捕获 `asyncio.CancelledError`（266 行）。
  - **Task A**：执行 267 行：`rec.state = "cancelled"`！执行 268 行：`self._notify(rec, "cancelled")`！随后抛出异常终止。
- **触发频率**：高（任何重启同名任务的场景下，只要旧任务让出过时间片必现）。
- **后果**：状态混乱。后台新任务明明正在正常运行，但其状态记录 `rec.state` 却被已被销毁的旧任务篡改覆盖为 `"cancelled"`；前端展示任务已终止，调度器状态监控与健康检查失效。
- **现有防护为何不足**：同名任务抢占没有创建新的 `TaskRecord` 隔离，而是原地复用旧对象的引用；旧任务未在取消处理中比对 `self._task == current_task`。
- **分级**：`CONFIRMED`

### 9.2 私信发送日志状态更新无合法迁移路径约束
- **位置**：`console/im_store.py:111-118`
- **并发交错时序**：
  - **T1**：私信发送完成，获取成功响应，调用 `commit(rid)` -> `set_status(rid, "ok")`。
  - **T2**：外部网络调用超时中断触发了异常分支，并发捕获 `BaseException`（`im_send.py:614`），调用 `release(rid, reason="cancelled")` -> `set_status(rid, "error")`。
  - **执行**：SQL 为 `UPDATE im_send_log SET status=?, reason=? WHERE id=?`。
  - 若 T2 晚于 T1 写入，原本已经成功终态的 `ok` 记录被无条件回退覆盖为 `error`。
- **触发频率**：低（在网络极端超时取消与成功回执交织的临界场景触发）。
- **后果**：已发出的消息在账本上被记为 `error`，导致配额查询（`status IN ('ok', 'reserved')`）不计入该条，租户获得非法免费额度。
- **现有防护为何不足**：SQL 中未增加 `AND status = 'reserved'` 前置条件，无原子状态迁移防护。
- **分级**：`CONFIRMED`

---

## 10. 单写队列语义与写后读不一致

### 10.1 队列缓冲写与直接读引发写后读不一致 (Read-Your-Writes Inconsistency)
- **位置**：`console/store.py:1712-1725`、`console/store.py:1737-1757`
- **并发交错时序**：
  - **T1**：执行 `await store.save_cursor(key, new_cursor)`（1737 行）或 `await store.set_setting(key, val)`（1712 行）。底层执行 `await self.submit(...)`，将 SQL 压入 `self._q`。
  - **T2**（或后续流程）：在 1 秒之内调用 `store.load_cursor(key)`（1747 行）或 `store.get_setting(key)`（1720 行）。
  - **T2**：`load_cursor` 直接调用 `self.query_one(...)` 读取 SQLite 磁盘。
  - **结果**：由于写操作仍在内存队列或 `self._buf` 中尚未触发 `_flush()`（需满足 200 条或 1.0 秒），T2 读到的依然是旧游标或 `None`。
- **触发频率**：高（采集器断点续采、设置快速保存后回显时高频触发）。
- **后果**：采集游标回退重复采集数据；配置修改后前端刷新仍显示旧配置。
- **现有防护为何不足**：读路径完全绕过了写缓冲，且 `save_cursor` 未像 `im_send_blocked` 等敏感操作那样显式调用 `await store.flush()`。
- **分级**：`CONFIRMED`

### 10.2 批次分组提交打破语句时序一致性
- **位置**：`console/store.py:1570-1585`
- **并发交错时序**：
  - **T1**：业务顺序投递两类语句：
    1. 语句 A：`INSERT OR REPLACE INTO collection_tasks ... state='running'`
    2. 语句 B：`UPDATE collection_tasks SET state='stopped' ...`
    3. 语句 A：另一任务的 `INSERT OR REPLACE INTO collection_tasks ...`
  - **T1**：`_flush()` 中使用 `by_stmt.setdefault((stmt, len(args)), []).append(args)` 将积攒的写操作按 SQL 模版哈希聚合（1576 行）。
  - **T1**：在 1580 行遍历 `by_stmt.items()`，对语句 A 整体执行 `executemany`，随后再对语句 B 整体执行 `executemany`。
- **触发频率**：中（在同一个 1 秒刷新周期内包含多条异构交叉更新时触发）。
- **后果**：底层执行顺序与上游提交的物理时间顺序发生倒置，导致后发生的状态更新先被执行，最终状态被早发生的操作覆盖。
- **现有防护为何不足**：为了追求 `executemany` 的性能吞吐，粗暴打乱了按时间到达的 FIFO 顺序。
- **分级**：`CONFIRMED`

### 10.3 内存写入队列无界导致内存击穿风险
- **位置**：`console/store.py:1307`、`console/store.py:1600-1605`
- **并发交错时序**：
  - `Store` 初始化时：`self._q = asyncio.Queue()`（1307 行，未指定 `maxsize`，默认为 0 无界队列）。
  - 发生极端网络涌浪或直播间弹幕洪峰（每秒上万条），生产者持续调用 `await store.submit(...)`。
  - 由于队列无上限，`submit` 从不阻塞亦不抛错，持续将 tuple 压入内存。
  - 底层磁盘写入速度慢于入队速度，`self._q` 内存暴增直至 OOM 异常退出。
- **触发频率**：低（大促或千万级观众直播间弹幕采集时触发）。
- **后果**：进程静默崩溃，单写队列中累积的所有未持久化数据全部丢失。
- **现有防护为何不足**：缺乏容量上限与有界背压控制。
- **分级**：`CONFIRMED`

---

## 11. 未覆盖范围 (NOT_COVERED)

以下路径由于外部环境依赖、缺少原生签名物料或动态环境限制，未在本次本地静态/动态审计中得到完整验证：
1. **外部 Node.js 算法签名与 a-bogus 子进程并发表现**：由于仓库内仅保留了调用存根，实际外部 JS 运行时在极高并发调用下的 CPU 争用与管道阻塞情况受实际宿主环境影响，未能给出确定性结论。
2. **多机跨实例共享文件锁边界**：系统单机依赖 `msvcrt.locking`/`flock`，如果在网络文件系统（NFS/SMB）挂载运行，底层锁协议语义不可测，当前仅复核了单机操作系统文件锁。
3. **抖音 Webcast 平台服务端动态风控与频率降权**：针对高频发信与高频抓取的熔断参数仅基于本地硬编码规则复核，服务端黑盒限流惩罚无法完全断言。

---

## 12. 整改建议优先级矩阵

| 序号 | 缺陷项 | 风险等级 | 修复方案建议 |
| :--- | :--- | :--- | :--- |
| **P0-1** | 评论 AI 人工审核双发 (#6.1) | **CRITICAL** | `resolve` 增加 CAS 抢占校验：`UPDATE comment_ai_jobs SET status='resolving' WHERE id=? AND status='pending'` |
| **P0-2** | 任务重启状态覆盖 (#9.1) | **CRITICAL** | `spawn` 每次创建新的 `TaskRecord` 实例，旧任务在 `CancelledError` 中比对 `rec.task == current_task` 才允许写 `"cancelled"` |
| **P0-3** | 私信回复防重与冷却穿透 (#2.2, #6.2) | **CRITICAL** | 进入处理前执行内存锁预占（按 peer 维度），`_finalize` 写防重记录后显式 `await store.flush()` 再释放 inflight 锁 |
| **P1-1** | 跨模块 SQLite 锁冲突 (#3.1) | **HIGH** | `user_auth.py` 与 `store.py` 共享全局单例 DB 连接锁，避免独立的两个 RLock 竞争物理文件导致 deadletter |
| **P1-2** | 租户绑定账号配额穿透 (#2.1) | **HIGH** | `AccountStore.add` 内部注入配额校验，在 `_STORE_LOCK` 临界区内完成 count 检查与 append |
| **P1-3** | 评论扫描长循环开关失效 (#4.1) | **HIGH** | 在 `_maybe_reply` 调用 `_publish` 前增加实时总开关复核（`allow_write` 与 `enabled`） |
| **P2-1** | LLM Router RMW 失败计数 (#1.1, #1.2) | **MEDIUM** | 改写为 SQL 原生原子更新：`fail_streak = fail_streak + 1`，避免在 Python 应用层读后写 |
| **P2-2** | 写入队列无界防 OOM (#10.3) | **MEDIUM** | 为 `Store._q` 设定默认上限（如 10000），满时采用带超时等待的背压策略 |
| **P2-3** | ContextVar 跨线程复制丢状态 (#5.1) | **MEDIUM** | 在 `request.state` 上直接标记 `audit_recorded = True`，不依赖单向复制的 `ContextVar` |
