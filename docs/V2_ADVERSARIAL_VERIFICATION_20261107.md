# 独立对抗验证裁定报告 (V2 系列审计条目)

- **验证模式**：独立对抗验证代理（Zero-Trust / Red Team Adversarial Verification）
- **核查范围**：V2-01 ~ V2-17 共 17 项已确认为 CONFIRMED 的缺陷条目
- **验证原则**：读源码 → 构造反例（锁/事务/边界/防护） → 攻击者可达性检验 → 最小复现条件 → 最终裁定
- **裁定汇总**：
  - **UPHELD（裁定成立）**：16 项
  - **DOWNGRADED_TO_THEORETICAL（降级为理论级）**：0 项
  - **REJECTED（裁定排除/驳回）**：1 项（V2-07，被既有堆共享防护短路排除）

---

## 一、 裁定总览表

| 编号 | 代码位置 | 攻击者可达性 | 反例/防护检验与分析 | 最小复现条件 | 最终裁定 | 核心理由（含排除防护说明） |
| :--- | :--- | :--- | :--- | :--- | :---: | :--- |
| **V2-01** | `console/llm_router.py:414-424` | 外部用户高频触发/上游LLM抖动即可达，无特权要求 | 检查调用链无互斥锁保护。`_mark_provider` 先调用同步 `query_one` 读 `fail_streak`，再通过异步批处理队列 `store.submit` 写入，未采用原子 SQL 自增或 CAS。并发协程均读到旧值。 | 两个并发协程同时调用 LLM 并遭遇失败。在异步队列刷盘前，两协程先后执行 `_mark_provider`，均读到相同 `fail_streak` 旧值，写入相同计数，少计 1 次。 | **UPHELD** | 读写未原子化且写库存在异步队列时差，并发失败导致计数丢失并延迟熔断。 |
| **V2-02** | `console/llm_router.py:361-391` | 上游 API 429 限流时高频并发即可达 | 检查无互斥锁。RATE_LIMIT 触发时先 `query_one` 读 `fail_count` 再在内存计算 `fc + 1` 与退避时长 `cd`，最后 `submit` 入队。并发 429 下各协程均读到未落盘的旧 `fail_count`。 | 同一 Key 的两个并发请求同时遭遇 429。在 `store.submit` 刷盘前均读到相同 `fail_count`，退避时长均计算为首轮基础退避，未能按次数指数翻倍。 | **UPHELD** | 指数退避参数依赖非原子内存计算与异步写库，并发 429 时退避时间无法翻倍。 |
| **V2-03** | `console/api.py:4994-5003`<br>`console/user_auth.py:643-658` | 任意普通登录租户（包括 VIP0）发包即可达 | 同步 def 路由在 FastAPI 线程池并发执行。`check_account_binding_limit` 读当前账号数与后续 `st.add` 写入处于锁外，典型 TOCTOU 竞态。`st.add` 内部锁未包含配额校验。 | VIP0 用户（限额 1 个，当前 0 个）并发发送 2 个 `POST /api/accounts` 绑定请求。两请求并发通过配额校验并相继写入，账号数变为 2。 | **UPHELD** | 配额检查与落库操作分离，缺少跨步骤事务或临界区锁保护，并发可突破 VIP 上限。 |
| **V2-04** | `console/im_reply.py:248-258, 351-354, 482-483` | 任意与系统聊天的外部抖音用户连续发消息即可达 | `_inflight` 粒度为单条 `message_id`；`should_reply` 的会话级冷却时间戳 `_last` 仅在回复真正发送成功的 line 482 更新。LLM 耗时（数秒）期间同会话后续新消息完全绕过防重。 | 外部用户在 1 秒内连续发送 2 条不同内容的消息。消息 1 在等待 LLM 生成期间，消息 2 进入，因 `mid` 不同且 `_last` 未更新，冷却校验放行，导致重复并发回复。 | **UPHELD** | 占位锁粒度为单消息级别，会话冷却写入滞后于 LLM 生成与外发，导致会话限频穿透。 |
| **V2-05** | `console/user_auth.py:31-32`<br>`console/store.py:1243-1244, 1578-1595` | 业务高并发写与用户登录/配额扣减并发即可达 | 两模块各自独立持锁（`user_auth._DB_LOCK` 与 `store._lock`）且使用不同连接操作同一 SQLite 库。WAL 写锁冲突抛出 `database is locked` 时，`Store._flush` 捕获异常直接落 deadletter 且不再重试。 | 线程 A 在 `user_auth` 写事务中阻塞占用 SQLite 写锁超 30s；Store 后台协程执行 `_flush` 触发 `sqlite3.OperationalError: database is locked`，未重试直接将该批数据移入 deadletter 并从内存丢弃。 | **UPHELD** | 独立锁导致进程内写争用无法协调，Store 遇到锁冲突无重试机制直接静默丢弃写入。 |
| **V2-06** | `console/comment_ai.py:292-297, 344, 506-507` | 管理员后台关闭全局写权限/Kill Switch 时即可达 | `run_once` 在扫描开始时仅计算一次局部变量 `can_publish`。长达数分钟的循环内遍历各作品评论时直接传入该值；`_maybe_reply` 与 `_publish`（`aweme_async.py`）均未复核 `security.allow_write`。 | 触发批量评论扫描；在第 1 个作品处理中途将 `security.allow_write` 设为 `false`。后续作品与回复因复用循环初始入参 `can_publish=True` 依然真实向抖音外发发布。 | **UPHELD** | 长轮询期间未动态感知全局安全配置变更，阻断开关在当前运行周期内完全失效。 |
| **V2-07** | `console/auth.py:529, 544-548`<br>`console/audit_log.py:27, 207` | 任何调用同步 def 路由的请求 | 源码检查发现 `audit_log.py:208-212` 显式设置了 `request.state.audit_recorded = True`。`request.state` 直接映射到 ASGI 共享堆字典 `scope["state"]`。主协程在 finally 检查 `not scope.get("state", {}).get("audit_recorded")` 为 `False`，短路阻断了重复审计。代码中所有同步路由均规范传递了 `request=request`。 | 无法构造复现用例。即使子线程 `ContextVar` 隔离，共享 `scope["state"]` 依然成功同步标志位并拦截自动审计。 | **REJECTED** | **被双重防护排除**：`console/audit_log.py:208-212` 的 `request.state.audit_recorded = True` 与 `console/auth.py:544` 的 `not scope.get("state", {}).get("audit_recorded")` 形成了跨线程堆共享防护，重复审计被完全排除。 |
| **V2-08** | `console/im_ws.py:1221-1231`<br>`console/store.py:1243-1245` | WebSocket 批量推送高频消息（如群聊推流）即可达 | `ImWsClient` 属于常驻 `threading.Thread`，持有 `st._lock` 执行同步 `executemany` 和 `commit` 耗时 I/O；主协程在调用 `store.query` 时在主线程同步等待同一把 `threading.RLock`，主事件循环被阻塞。 | WebSocket 线程接收大批量消息入库持有 `st._lock` 进行 `executemany`；主协程同时处理 HTTP 读请求调用 `store.query()`，主事件循环线程被操作系统锁挂起卡顿。 | **UPHELD** | 常驻后台线程持有跨层锁做批量 I/O，直接导致 asyncio 主线程在同步锁上挂起。 |
| **V2-09** | `console/comment_ai.py:574-609`<br>`console/store.py:2906-2915` | 审批操作员快速双击、并发提交或对已结单记录重放 | 路由与 `resolve` 方法无互斥锁。`comment_ai_job(rid)` 读记录后未校验 `status == "pending"`，在调用 `_publish` 前未做 CAS 状态占位。外发成功后才执行 `resolve_comment_ai`。 | 对同一处于 pending（或已 sent）的评论任务 rid，并发发送 2 个 `POST /api/comment_ai/pending/{rid}/resolve`（action=send）。两请求均调用 `_publish`，导致重复发布 2 次相同评论。 | **UPHELD** | 审批接口缺少状态前置校验与外发前 CAS 占位，并发审批或重放均会产生重复外发。 |
| **V2-10** | `console/im_reply.py:335-360`<br>`console/store.py:2764-2774` | 消息重推、断线重连补抓或轮询与推送重叠即可达 | `_finalize` 中的 `write_im_reply_log` 仅异步 `submit` 进内存队列未执行 `flush()`；`handle` 在 `finally` 中立即 pop 掉 `_inflight`。在 1.0 秒 `BATCH_LINGER` 刷盘前，DB 无记录且内存无占位。 | 消息处理完毕 `finally` 释放 `_inflight` 后，在 1 秒刷盘窗口内再次将相同 `mid` 送入 `handle()`。DB 查不到已处理记录且占位锁已空，三层防重全被穿透，再次调用 LLM 并二次外发。 | **UPHELD** | 内存占位释放先于异步落库刷盘，窗口期内防重体系出现完全真空。 |
| **V2-11** | `console/scheduler.py:108, 112-118, 124` | 管理员动态热调整调度器队列大小即可达 | `BoundedQueue.configure` 仅更新了 `self.maxsize`；而 `self._q.full()` 判断的是底层 `self._q._maxsize`。底层 `asyncio.Queue` 的容量未被同步更新，背压判断始终参考旧容量。 | 初始 `maxsize=10`，热更新调用 `configure(maxsize=5)`。连续 push 6 个元素，因 `self._q._maxsize` 仍为 10，第 6 个元素继续入队，背压与溢出策略未生效。 | **UPHELD** | 属性更新未同步到底层 `asyncio.Queue` 内部容量字段，热更新背压完全失效。 |
| **V2-12** | `console/store.py:1558-1564, 1578-1595` | 构造导致 SQL 执行失败的异常输入即可达 | `_dead_letter` 被放置在 `with self._lock:` 代码块内部，直接执行同步文件打开与 JSON 追加写入。磁盘挂起或 NFS/高负载延迟时，粗粒度业务锁被持续霸占。 | 构造触发写入约束异常的数据，使 `_flush()` 进入异常分支；在 `self._lock` 临界区内同步写 deadletter 文件。若文件 I/O 阻塞，所有 `query`/`query_one` 均被挂起。 | **UPHELD** | 同步文件系统 I/O 置于核心数据库锁临界区内，易因磁盘挂起导致锁级联阻塞。 |
| **V2-13** | `console/scheduler.py:236-243, 258-269` | 重启或重新生成同名后台任务时即可达 | `spawn` 原地复用 `self._records.get(name)` 返回的旧 `TaskRecord`，并执行 `old.cancel()`。旧协程在 `CancelledError` 异常分支直接将共享引用的 `rec.state` 改为 `"cancelled"`。 | 任务 A 运行中调用 `spawn("task_A", fn2)`。旧任务收到取消信号唤醒，其 `except asyncio.CancelledError:` 分支将共享的 `rec.state` 强行设为 `"cancelled"`，覆写新任务真实运行状态。 | **UPHELD** | 同名任务原地复用数据结构引用，旧协程取消退出时的状态赋值覆盖新协程状态。 |
| **V2-14** | `console/im_store.py:111-118` | 异步网络超时竞态或故意延迟调用释放接口即可达 | `set_status` 执行 UPDATE 时缺少 `AND status='reserved'` 状态机约束。终态 `"ok"` 的记录可被无条件更新为 `"error"`。`status_counts` 仅统计 ok 和 reserved，配额被异常恢复。 | 针对已成功 commit（status='ok'）的 reservation_id，调用 `store.set_status(rid, "error")`。记录被强行改回 error，配额计数值减少，发送限额被非法刷回。 | **UPHELD** | 终态变更缺少前置状态校验（CAS），成功发送记录可被逆向变更为失败，配额被白嫖。 |
| **V2-15** | `console/store.py:1712-1725, 1737-1757` | 系统保存设置/游标后紧接着读取即可达 | `set_setting` / `save_cursor` 仅将 SQL `submit` 进异步队列，无内存读缓存且未调用 `flush()`；`get_setting` / `load_cursor` 直接同步查 SQLite。1 秒刷盘期内读不到新值。 | 协程执行 `await set_setting("k", "v")`，紧接着下一行同步调用 `get_setting("k")`。因异步批处理在 1 秒（BATCH_LINGER）后刷盘，直接读库返回旧值或 None。 | **UPHELD** | 异步队列写入无写直读（Read-Your-Writes）保证，时差内直读破坏数据一致性。 |
| **V2-16** | `console/store.py:1570-1585` | 业务多表/多字段更新落入同一批次即可达 | `_flush` 按 `(stmt, len(args))` 分组批处理。序列中的后发 SQL 若其模板在前序已出现，会被归并至前序组一同提早执行，打破全局 FIFO 顺序。 | 提交写入序列 `[(SQL_A, 1), (SQL_B, 2), (SQL_A, 3)]`。在 `_flush` 中，`SQL_A` 分组执行了 1 和 3，导致后发操作 3 先于操作 2 执行并提交。 | **UPHELD** | 按 SQL 模板哈希分组打破了提交时序，存在因执行顺序颠倒导致状态覆盖的风险。 |
| **V2-17** | `console/store.py:1307, 1600-1605` | 弹幕/礼物洪峰或磁盘高延迟时即可达 | `Store.__init__` 创建的 `self._q` 采用默认 `maxsize=0`（无界队列），`submit` 永不阻塞等待。上游生产速率高于 SQLite 刷盘吞吐时无背压，内存无限堆积直至 OOM。 | 模拟 SQLite 刷盘受阻，上游以高频持续调用 `store.submit`。`self._q` 无限增长且不拒绝新请求，内存持续暴涨直至进程 OOM 崩溃。 | **UPHELD** | 核心持久化入队缺乏容量上限（无界队列）与背压防护，高并发堆积可致内存击穿。 |

---

## 二、 逐条技术核验与否证推导

### V2-01: `console/llm_router.py:414-424`
- **源码断言**：
  ```python
  row = self.store.query_one("SELECT fail_streak FROM llm_providers WHERE id=?", (pid,))
  fs = int(row["fail_streak"] if row else 0) + 1
  ...
  await self.store.submit("UPDATE llm_providers SET fail_streak=? ... WHERE id=?", (fs, ..., pid))
  ```
- **反例构造与验证**：检查同文件 `_mark_model` 采用了原子递增 `UPDATE llm_models SET fail_count=fail_count+1`，而 `_mark_provider` 却退化为 Python 内存层面的非原子累加。且写库操作进入了异步批处理队列（延迟刷盘）。当出现并发调用失败时，各协程 `query_one` 读出的均为未刷盘的旧 `fail_streak`。熔断器判断 `fs >= self.provider_fail_threshold` 直接依赖该内存值，导致连续失败被折叠，熔断严重延迟。
- **裁定**：`UPHELD`

---

### V2-02: `console/llm_router.py:361-391`
- **源码断言**：
  ```python
  row = self.store.query_one("SELECT fail_count FROM llm_credentials WHERE id=?", (cid,))
  fc = int(row["fail_count"] if row else 0) + 1
  if kind == RATE_LIMIT:
      cd = min(self.key_cooldown_base_s * (2 ** min(fc - 1, 5)), self.key_cooldown_max_s)
  await self.store.submit("UPDATE llm_credentials SET state=?,fail_count=?,cooldown_until=? ...", ...)
  ```
- **反例构造与验证**：在同一 Provider 下的凭据并发遭遇上游 429 RATE_LIMIT 时，由于 `store.submit` 是异步队列延迟提交，两个并发请求在读 SQLite 时获取到完全相同的 `fail_count`。计算出的退避时间 `cd` 均为 `key_cooldown_base_s * (2 ** 0)`，未能按连续失败次数翻倍递增，丧失了指数退避的削峰能力。
- **裁定**：`UPHELD`

---

### V2-03: `console/api.py:4994-5003`, `console/user_auth.py:643-658`
- **源码断言**：
  ```python
  user_accts = [a for a in st.list() if getattr(a, "owner_id", "admin") == u["id"]]
  ok, limit_msg = check_account_binding_limit(u["id"], len(user_accts))
  if not ok:
      raise HTTPException(status_code=403, detail=limit_msg)
  a = st.add(body.label, cookies, note=body.note, uid=body.uid, owner_id=u["id"])
  ```
- **反例构造与验证**：`add_account` 是普通 `def` 函数，由 FastAPI/Starlette 分发至多工作线程运行。在调用 `st.add` 之前先在无锁状态下读取已绑账号列表并执行上限校验。即使 `st.add` 内部存在 `_STORE_LOCK`，也仅保护了向字典插入和文件保存的过程，无法跨越前序的 `check_account_binding_limit`。并发发包直接穿透配额限制。
- **裁定**：`UPHELD`

---

### V2-04: `console/im_reply.py:248-258, 351-354, 482-483`
- **源码断言**：
  ```python
  key = self._inflight_key(account_id, mid, ctv, text)  # key 为 (account_id, "m:mid")
  if not self._inflight_try_acquire(key):
      return {"ok": False, "skipped": "该消息正在处理中(并发防重)"}
  ...
  # 冷却写入发生在发送成功后
  self._last[(account_id, peer)] = time.time()
  ```
- **反例构造与验证**：`_inflight` 的键由消息 ID 或消息特征决定，而不是会话/Peer 级别锁。当同一外部用户快速发送两条消息时，消息 1 在 LLM 推理期间挂起（通常耗时 2~8 秒），此时消息 2 进入。消息 2 的 `_inflight_key` 属于新 key，成功占位；且此时消息 1 尚未调用 line 482 写入 `_last`，导致消息 2 判定 `now - last >= cooldown` 成功，再次触发 LLM 和发送逻辑。
- **裁定**：`UPHELD`

---

### V2-05: `console/user_auth.py:31-32`, `console/store.py:1243-1244, 1578-1595`
- **源码断言**：
  `user_auth.py` 持有 `_DB_LOCK = threading.RLock()`，`store.py` 持有实例锁 `self._lock = threading.RLock()`，两者分别通过独立的连接操作 `console.db`。
  ```python
  except Exception as exc:
      ...
      self._dead_letter(stmt, rows, exc)
  ```
- **反例构造与验证**：SQLite 底层即使处于 WAL 模式，依然限制仅有单一写入事务。当 `user_auth` 的写事务与 `Store._flush` 发生写锁争用且超时时，`Store` 捕获异常直接调用 `_dead_letter` 记录日志并从批处理队列中清理丢弃，没有回退重试机制，造成业务写入数据静默丢失。
- **裁定**：`UPHELD`

---

### V2-06: `console/comment_ai.py:292-297, 344, 506-507`
- **源码断言**：
  ```python
  can_publish, gate_reason = self._gate(cfg)
  for t in targets:
      ...
      res = await self._maybe_reply(..., can_publish=can_publish, ...)
  ```
- **反例构造与验证**：`run_once` 在扫描任务开启时一次性计算好 `can_publish` 布尔值，并在双层循环（作品列表 + 评论列表）中持续传递该局部变量。长轮询运行期间，若管理员在后台将 `security.allow_write` 修改为 `false`（或关闭评论 AI 开关），循环内以及底层的 `_publish` 均未重新向 `settings` 获取实时状态，导致安全制动（Kill Switch）无法阻断当前轮次的外发。
- **裁定**：`UPHELD`

---

### V2-07: `console/auth.py:529, 544-548`, `console/audit_log.py:27, 207`
- **源码断言**：
  发现者认为：FastAPI 在线程池运行同步 `def` 路由时，子线程修改的 `audit_recorded_var.set(True)` 无法回传至主协程 ContextVar，主协程在 finally 读取为 False，触发 `_dispatch_auto_audit` 导致重复审计。
- **反例构造与验证（否证成功）**：
  仔细核对源码：
  1. `console/audit_log.py:208-212` 显式包含以下逻辑：
     ```python
     if request is not None and hasattr(request, "state"):
         try:
             request.state.audit_recorded = True
         except Exception:
             pass
     ```
  2. `request.state` 直接由底层 ASGI 的 `scope["state"]` 字典承载。无论在主协程还是线程池子线程中，对 `request.state` 的修改均直接作用于同一块共享内存字典。
  3. `console/auth.py:544` 在判定时采用了双条件与：
     ```python
     if not audit_recorded_var.get() and not scope.get("state", {}).get("audit_recorded"):
         _dispatch_auto_audit(...)
     ```
     只要 `scope["state"]["audit_recorded"]` 为 `True`，条件即被短路，**自动审计绝对不会被触发**。
  4. 代码库中所有同步路由在调用 `record_audit` 时均显式传入了 `request=request`。
- **裁定**：`REJECTED`
- **排除防护说明**：被 `console/audit_log.py:208-212` 的跨线程堆状态共享机制与 `console/auth.py:544` 的防御性短路判定完全排除。

---

### V2-08: `console/im_ws.py:1221-1231`, `console/store.py:1243-1245`
- **源码断言**：
  ```python
  with st._lock:
      cur = st._conn.cursor()
      try:
          cur.executemany(sql, payload)
          st._conn.commit()
  ```
- **反例构造与验证**：`ImWsClient` 作为原生常驻线程运行，接收到批量消息推送时在工作线程直接获取 `st._lock`，并执行大规模 `executemany` 和 `commit` 同步写盘；与此同时，FastAPI 主线程的各协程在执行 `store.query` 或 `store.query_one` 时必须获取同一把 `st._lock`（`threading.RLock`）。由于锁已被工作线程占用，主事件循环线程直接被操作系统挂起，造成整个 API 服务的卡死与心跳中断。
- **裁定**：`UPHELD`

---

### V2-09: `console/comment_ai.py:574-609`, `console/store.py:2906-2915`
- **源码断言**：
  ```python
  job = self.store.comment_ai_job(rid)
  ...
  ok, res = await self._publish(...)
  await self.store.resolve_comment_ai(rid, "sent" if ok else "failed", ...)
  ```
- **反例构造与验证**：`resolve` 接口仅根据 `id` 取出记录，**完全未校验** `job["status"] == "pending"`。在调用高延迟的 `_publish` 之前，未在数据库或内存中执行原子 CAS 占位（如更新状态为 `sending`）。并发审批或者对历史已成功的 job 重复发包，均会再次触发 `_publish` 向抖音发布相同评论。
- **裁定**：`UPHELD`

---

### V2-10: `console/im_reply.py:335-360`, `console/store.py:2764-2774`
- **源码断言**：
  `_finalize` 中调用 `self.store.write_im_reply_log(...)` 与 `self.store.write_auto_reply(...)`，均只调用了 `submit` 入队而未执行 `flush()`；`handle` 在 `finally` 中立即执行 `self._inflight.pop(key, None)`。
- **反例构造与验证**：由于内存队列是定时或凑批刷盘（`BATCH_LINGER = 1.0` 秒），在消息处理完成至 SQLite 真正写入落盘之间存在 1 秒的时差。此时内存占位已在 `finally` 中被清除，而 SQLite 直读查不到已处理记录，后续重抓或重推的相同消息可畅通无阻地穿透三层防重检查，导致对同一条消息进行二次外发。
- **裁定**：`UPHELD`

---

### V2-11: `console/scheduler.py:108, 112-118, 124`
- **源码断言**：
  ```python
  def configure(self, maxsize: Optional[int] = None, overflow: Optional[str] = None) -> None:
      if maxsize and int(maxsize) != self.maxsize:
          self.maxsize = max(1, int(maxsize))
  ...
  async def push(self, item: Any, timeout: float = 2.0) -> bool:
      if not self._q.full():
          self._q.put_nowait(item)
  ```
- **反例构造与验证**：`BoundedQueue` 包装了 `self._q = asyncio.Queue(maxsize=self.maxsize)`。在 `configure` 中仅更新了 `self.maxsize` 属性，没有修改 `self._q._maxsize`。而 `push` 方法通过 `self._q.full()` 判断背压，该方法在 Python 标准库中只读取 `self._q._maxsize`。因此热更新调整队列容量时，背压阈值完全不生效。
- **裁定**：`UPHELD`

---

### V2-12: `console/store.py:1558-1564, 1578-1595`
- **源码断言**：
  ```python
  with self._lock:
      cur = self._conn.cursor()
      for ... in by_stmt.items():
          try: ...
          except Exception as exc:
              ...
              self._dead_letter(stmt, rows, exc)
  ```
- **反例构造与验证**：`_dead_letter` 方法在获取了 `self._lock` 临界区内部直接执行 `with open(path, "a", encoding="utf-8") as f: f.write(...)`。在多条失败数据序列化或磁盘 I/O 高负载抖动/挂载盘挂起场景下，持有核心数据库锁执行同步阻塞式文件 I/O，将导致主事件循环中所有读写请求（`query`/`query_one`）被连锁阻塞。
- **裁定**：`UPHELD`

---

### V2-13: `console/scheduler.py:236-243, 258-269`
- **源码断言**：
  ```python
  rec = self._records.get(name) or TaskRecord(name, factory)
  ...
  old = rec.task
  if old is not None and not old.done():
      old.cancel()
  rec.task = asyncio.create_task(self._run(rec), name="task:" + name)
  ```
- **反例构造与验证**：同名任务原地复用旧的 `TaskRecord` 引用。旧任务被 `cancel()` 后，事件循环调度旧协程唤醒进入 `except asyncio.CancelledError:` 分支，该分支执行 `rec.state = "cancelled"`。由于引用未变，旧协程退出时的这行赋值直接覆写了新任务的真实运行状态，导致监控面板和外部调用方观察到任务处于 cancelled 假死态。
- **裁定**：`UPHELD`

---

### V2-14: `console/im_store.py:111-118`
- **源码断言**：
  ```python
  sql = "UPDATE im_send_log SET status=?, reason=? WHERE id=?"
  ```
- **反例构造与验证**：配额预占在成功后通过 `commit` 置为 `"ok"`，失败或取消通过 `release` 置为 `"error"`。但 `set_status` 的 SQL 缺乏状态机约束 `AND status='reserved'`。迟到的网络异常回调、重试或恶意调用 `release` 可以强行把已经为 `"ok"` 的终态覆写为 `"error"`。由于 `status_counts` 只统计 `"ok"` 和 `"reserved"`，该覆写导致已消耗配额被异常回退，配额限制被绕过。
- **裁定**：`UPHELD`

---

### V2-15: `console/store.py:1712-1725, 1737-1757`
- **源码断言**：
  `set_setting` 与 `save_cursor` 仅调用 `self.submit(...)` 将 SQL 放入内存队列，未写入内存只读缓存，也未执行 `flush()`；而 `get_setting` 与 `load_cursor` 直接同步调用 `query_one` 查询 SQLite。
- **反例构造与验证**：由于后台队列刷盘间隔为 `BATCH_LINGER = 1.0` 秒，在写入后的 1 秒内，如果调用 `get_setting` 或 `load_cursor`，直读 SQLite 只能读到旧值或默认值，破坏了最基础的写后读（Read-Your-Writes）一致性。
- **裁定**：`UPHELD`

---

### V2-16: `console/store.py:1570-1585`
- **源码断言**：
  `_flush` 提取待写入项后，按照 `(stmt, len(args))` 分组构建字典 `by_stmt`，并在循环中按 `by_stmt.items()` 依次执行 `cur.executemany`。
- **反例构造与验证**：对于时序为 `[(SQL_A, 1), (SQL_B, 2), (SQL_A, 3)]` 的业务写入序列，由于分组逻辑，`SQL_A` 组将聚合参数 1 和 3 并先于 `SQL_B` 统一执行，导致原本在操作 2 之后发生的更新操作 3 先于操作 2 执行，严格的 FIFO 顺序被打破。
- **裁定**：`UPHELD`

---

### V2-17: `console/store.py:1307, 1600-1605`
- **源码断言**：
  ```python
  self._q: "asyncio.Queue[Optional[tuple]]" = asyncio.Queue()  # maxsize=0
  ...
  await self._q.put((sql, tuple(args)))
  ```
- **反例构造与验证**：`self._q` 采用无界队列，`submit` 调用永远不会受限阻塞。在出现网络弹幕涌入、高频采集数据落库或 SQLite 遇到慢 I/O 导致写入堆积时，队列缺乏容量约束与背压抛弃机制，内存无限增长直至进程被系统 OOM 杀死。
- **裁定**：`UPHELD`
