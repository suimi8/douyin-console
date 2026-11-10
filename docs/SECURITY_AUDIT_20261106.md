# 全项目安全与缺陷审计报告（2026-11-06 第三轮）

> **性质**：只读审计产物，未改动任何代码。
> **方法**：6 个并行只读子代理分域审计（认证鉴权 / SQL与租户 / SSRF与插件 / IM闸门与AI / 子进程与路径 / 前端XSS与泄漏），全部发现要求「文件:行 + 原始代码证据」；3 个 P0 与核心 P1 已由主代理二次抽查源码复核。
> **基线**：HEAD `3a32b87`（308 文件待提交）。本报告为 2026-10-18 第一轮审计之后的**增量**：单实例锁、confirm 闸门、账号加密、API 鉴权、日志脱敏、租户改写器显式 `?N`、zip 条目路径校验等已修复项不再列出。
> **统计**：P0×3、P1×12、P2×17、P3×23，共 55 条（已去重）。

---

## 〇、修复状态（2026-11-06 全部批次已落地）

三轮修复全部完成：第一批 5 项（P0×3 + P1-10/11）、第二批 auth/插件/IM-LLM/前端域 33 项、第三批 api.py 杂项 14 项。最终门禁：**913 passed / 1 skipped**、ruff 全绿、i18n 门禁 A=B=C1=C2=D=0、前端已 build 进 `console/static`（`index-Bs-6T156.js`，README 基线 914 项）。

| 批次 | 覆盖 | 关键落点 |
|---|---|---|
| 第一批 | P0-1 中间件顺序 / P0-2 ContextVar / P0-3 逐跳 SSRF / P1-10 PROTECTED_SETTINGS / P1-11 USE_PROFILES | `api.py:612-699`、`store.py:976-986`、`plugin_manifest.py`、`settings.py:764-781`、`Markdown.tsx` |
| 第二批(auth) | P1-2 fail-closed 匿名 / P1-3 AUTH=0 不注入 admin+非回环拒启 / P2-1 compare_digest / P2-2 CSPRNG token / P2-5 token_epoch 撤销 / P2-6 PBKDF2 600k / P3-1 弱 env token 回退 / P3-2 死配置清理 / P3-9 v3 迁移补齐 / P3-20 ws 显式拒绝 | `auth.py`、`user_auth.py`、`verify_official.py`、`settings.py` |
| 第二批(插件) | P1-4 installer_owner 租户绑定 / P1-5 SQL 闸词表+禁扩展 / P1-6 full_trust 不豁免 SSRF / P1-7 连接后 peer IP 复检 / P1-9 plugin_id 白名单 / P2-9 市场索引 SSRF / P2-10 zip 炸弹上限 / P2-11 exec_module 超时 / P2-15 netguard 统一+NAT64 / P3-3 PRAGMA 表名校验 | `plugin_host.py`、`plugin_market.py`、`netguard.py`(新)、`store.py` |
| 第二批(IM/LLM) | P2-13 im_desktop 收口 / P2-14 LLM 预算内聚 / P3-8 取消时配额释放 / P3-10 comment_ai 回退方向 / P3-14 audio_device 白名单 / P3-15 room_id sanitize / P3-16 拉流协议白名单 / P3-17 临时目录分类治理 / P3-18 CDP origin 白名单 | `im_desktop.py`、`llm_router.py`、`im_send.py`、`comment_ai.py`、`live_*.py`、`attested_page.py` 等 |
| 第二批(前端) | P1-12 CDN 本地化自托管（含 P3-23 defer）/ P2-3 postMessage 双校验+fp 白名单 / P2-4 download fetch+blob、审计导出修复 | `index.html`、`vendor/smcp.min.js`(新)、`SliderVerifyModal.tsx`、`download.ts`、3 个导出页 |
| 第三批(api) | P1-4/P1-6/P1-8 api 侧 / P2-7 LIKE 转义 / P2-12 live_chat_send audit_only+闸门 / P3-4 代理信号量+体量双闸 / P3-5 cookie jar 隔离（实测锁定）/ P3-6 base_url 开关 / P3-12 ref 白名单 / P3-13 subdir 校验 / P3-19 下载头清洗 / P3-22 会话 TTL+单次消费 | `api.py`、`plugin_market.py`、`http.py` |

**按裁决降级 3 项（非遗漏，均有替代防线与记录）**：
- P2-8（无租户列敏感表 schema 迁移）：风险面已被 P1-4 的插件租户绑定 + API 层 admin 判定双层收口，真实 `owner_id` 迁移留专门批次（涉及存量库迁移）。
- P3-7（AI 渲染内网 https 图片探测）：前端已强制 `img src` 仅 https 且无法读响应，低危记录不修。
- P3-21（零信任默认拒绝）：默认拒绝会因漏列端点大面积 403，改为兜底放行时写 `ZERO_TRUST_FALLBACK_ALLOW` 审计（为未来逐端点权限档清单储备数据）。
- 另：P1-1 的「首启强制改密」按实网安全降级为登录时 `password_warning` 提示（用户现网在用种子口令，强制改密会锁死本人）。

**修复引入的行为变化（重启后生效，需知悉）**：
1. `DY_CONSOLE_AUTH=0` 下匿名请求不再获得 admin 身份，admin 级 API 将 403；非 127.0.0.1 绑定时拒绝启动。
2. 存量库升级后 `im.auto_reply_enabled`、`live.autodm.enabled`、`live.lottery.enabled` 被一次性拉回默认关（需手动重开）。
3. SaaS token 携带 `token_epoch`：改密码/禁用后旧 token 立即失效（旧格式 token 仍兼容，epoch=0）。
4. 登录连续 5 次失败锁 15 分钟（指数退避封顶 60 分钟）；每 IP 每小时最多 3 次注册。
5. `/api/live/chat/send` 返回 `audit_only`（不再伪造 `sent`），须通过五层闸门；审计只记文本长度。
6. 插件：无归属租户的 `store_query` 被拒；安装时扫描代码体（subprocess/os.system/ctypes/eval/exec/__import__/pickle 拒绝，socket/os 警告）；`exec_module` 30s 超时；full_trust 不再豁免 SSRF 闸。
7. `DY_CONSOLE_TOKEN` 少于 32 字符被忽略（回退文件 token，warning 一次）。
8. 滑块验证会话 10 分钟 TTL + 终态 poll 后单次消费；会话 token 改 CSPRNG。
9. 插件 `http_get` 改用独立无状态 client（不再复用共享池、无 cookie jar），重定向逐跳复检。
10. AI 预算改为 Router 内部读取 `ai.budget_per_hour_calls`，自动回复/评论 AI/Web 助手/插件同样受约束。

**修复过程中的连带发现（已一并处理）**：
- `im_session_import` 导入流程的「压 draft → 还原原值」成对操作被新危险方向闸拦下 → 加入 `settings._INTERNAL_BY` 白名单；
- `tests/test_im_channel_v5.py` 的 setup `by="test-setup"` 设 auto_full 被同一闸拦 → 改 `by="confirmed"` 适配新契约；
- `im.allow_protocol_send` 进入 DEFAULTS 使设置页可见字段 +1 → `shared.ts` 补 zh/en 标签、`check-i18n.mjs` 锚点 170→171；
- `_current_user` 匿名 id 曾被 `or "admin"` 提权（P1-2 遗漏面）→ account_count 改按空 owner 统计（不再泄露 admin 账号数）；
- 测试污染：两个测试文件 import 时 `setdefault` 强 env token，导致 auth 用例批量跑失败 → 用例显式 `delenv` 声明文件 token 语义。

---

## 一、P0（可被直接利用，建议立即处置）

### P0-1 TenantScope 中间件执行顺序与设计相反，租户隔离对所有普通用户失效
— `console/api.py:587-592, 610-611, 624-655`；`console/auth.py:41-46`；`console/store.py:1057-1059`
— **问题**：代码注释声称「TenantScope 必须在 TokenAuth 之后注册 → 跑在鉴权之后」，但 Starlette `add_middleware` 是 `insert(0)`——**后注册者在外层先执行**。实际顺序为 `TenantScope → CORS → TokenAuth`。租户作用域设置时 `current_user_var` 尚未写入，`get_current_user()` fail-open 回退 admin → 每个请求（含 VIP0）都被设为 `is_admin=True`，而 `_rewrite_tenant_sql` 对 admin **原样放行不注入过滤**。
— **证据**（已复核）：
```python
# api.py:590/592/655 —— 注册顺序 TokenAuth → CORS → TenantScope
app.add_middleware(TokenAuthMiddleware)
app.add_middleware(CORSMiddleware, ...)
app.add_middleware(TenantScopeMiddleware)   # 最后注册 → 实际最外层最先执行

# auth.py:41-46 —— fail-open 回退
return {"id": "admin", "username": "admin", "role": "admin", "status": "active"}

# store.py:1057-1059 —— admin 全量放行
if scope.is_admin:
    return sql, tuple(args)
```
— **影响**：所有依赖租户改写、无端点内显式 owner 校验的读路径（library、IM 会话/消息等）跨租户全量泄露。写路径因 `client_for`/`_verify_account_owner` 二次校验幸存。
— **建议**：把 TenantScope 注册移到 TokenAuth 之前（使其内层后于鉴权执行）；`_tenant_scope()` 改 fail-closed；启动时加中间件顺序自检断言；补并发下的隔离回归测试。

### P0-2 租户作用域为进程级单例状态，并发请求互踩导致跨租户读取
— `console/store.py:1234, 1610-1613`；`console/api.py:644-652`
— **问题**：`Store._tenant_scope` 是**普通实例属性**（store.py:1234，已复核），非 ContextVar。TenantScope 中间件在 `await self.app(...)` 期间持有 scope，两个并发请求在任意 await 点交错时，A 的 `query()` 会用 B 设置的 scope 改写 SQL。与 P0-1 叠加形成双重失效。
— **证据**：
```python
# store.py:1234
self._tenant_scope: Optional[TenantScope] = None

# api.py:644-652 —— 请求期间持有，finally 才清
try:
    await self.app(scope, receive, send)
finally:
    if st is not None:
        st.clear_tenant_scope()
```
— **影响**：租户 A 挂起于 await → 租户 B set scope → A 恢复后读到 B 的私信/采集数据（或结果集混行）。
— **建议**：scope 改 `contextvars.ContextVar`（auth.py 已有同模式），或经 `request.state` 显式传参。

### P0-3 proxy_stream 重定向绕过 SSRF 闸：只校验初始 URL，`follow_redirects=True` 一路跟随到内网
— `console/api.py:9305-9333`；`console/http.py:104`
— **问题**：`media_proxy_stream` 只对用户传入的初始 URL 调 `_host_permissions_ok`，随后用共享 `DouyinHttp` 发请求，而该 client 固定 `follow_redirects=True`（http.py:104，已复核）。302 跳转目标**完全不经过复检**，且响应流式回显浏览器——非盲 SSRF。
— **证据**：
```python
ok, why = _host_permissions_ok(url)            # 仅初始 URL
...
req = client.build_request("GET", url, headers=headers, timeout=20.0)
upstream = await client.send(req, stream=True) # client: follow_redirects=True
```
— **影响**：登录用户请求 `?url=http://evil.com/r`，evil.com 返回 `302 → http://169.254.169.254/latest/meta-data/...`，云元数据凭据 JSON 直接流回浏览器（Docker/compose 绑 0.0.0.0 场景真实存在）。
— **建议**：proxy_stream 改用 `follow_redirects=False` 独立 client 逐跳复检（项目内 `websearch.py:450-455` 是唯一正确实现，直接推广）；连接建立后用实际 peer IP 兜底复检。

---

## 二、P1（高危，尽快修复）

### P1-1 登录接口无暴力破解防护，叠加默认弱口令 admin/admin123456 播种
— `console/api.py:7356-7374`；`console/user_auth.py:266-279`
— **问题**：`/api/auth/login` 在公开白名单内，失败仅 400，无失败计数/锁定/验证码/限速；首启自动播种 `admin / admin123456`，仅日志 warning。
— **证据**：
```python
u = authenticate_user(b.username, b.password)
if not u:
    record_audit(...)   # 只记审计，无任何限速/锁定
    raise HTTPException(status_code=400, ...)
```
— **影响**：公网部署后对默认口令 admin 爆破直达全平台管理员。
— **建议**：按 (IP, username) 指数退避+锁定；首启强制改密或随机生成初始口令打印至控制台。

### P1-2 `get_current_user()` fail-open 回退 admin，公开商城端点匿名越权读
— `console/auth.py:41-46, 158`；`console/api.py:11275-11396`
— **问题**：公开 GET 白名单（`/api/self_products`、`/api/ads/slots`、`/api/mall/config`）不要求 token，但端点内部 `get_current_user()` 匿名时回退 admin：`?include_all=true` 可读**未上架商品草稿**与**禁用广告位**，响应还带 `is_admin: true`。
— **建议**：`get_current_user()` 无上下文返回匿名用户（fail-closed）；公开端点显式区分匿名/登录/管理员三态。

### P1-3 `DY_CONSOLE_AUTH=0` 时每个请求被静默注入 admin 身份
— `console/auth.py:376-386`；`console/run.py:59-61`
— **问题**：已知条目只覆盖「0.0.0.0+AUTH=0 有横幅警告」。新发现：AUTH=0 分支**主动把 user 设为 admin** 写入 ContextVar——`_verify_zero_trust_access` 的 admin_paths 拦截、VIP 闸门、租户身份全部以 admin 通过；警告仅启动时 print 一次。即使绑 127.0.0.1，本机任意进程/恶意网页（no-cors CSRF 打 `http://127.0.0.1:8848`）也以 admin 身份调用全部 API。
— **证据**：
```python
if not auth_enabled():
    _warn_auth_off_once()
    u_admin = {"id": "admin", "username": "admin", "role": "admin", "status": "active"}
    scope.setdefault("state", {})["user"] = u_admin
    cv_tok = current_user_var.set(u_admin)
```
— **建议**：非 127.0.0.1 绑定时 AUTH=0 直接拒绝启动；AUTH=0 保持匿名语义不注入 admin；增加 Origin/Host 校验防 DNS rebinding。

### P1-4 插件 store_query 无租户绑定：插件后台任务读全库
— `console/plugin_host.py:518-527`；`console/api.py:5476-5823`
— **问题**：插件长驻任务跑在主事件循环、无请求上下文，`store.query()` 时 scope=None → 改写器放行全库。plugin_host.py 全文无 TenantScope 引用。
— **注**（主代理修正）：插件安装受 admin 前缀闸 + confirm 前置（auth.py:255-264），非「任意租户可装」；但「插件后台任务以无 scope 身份读全库」独立成立，且与 P0-1 失效叠加后无兜底。
— **建议**：插件 context 强制绑定安装者 owner_id，store_query 前临时注入该 scope。

### P1-5 只读 SQL 闸未拦 `load_extension` / `writefile`
— `console/plugin_host.py:243-245, 318-344`
— **问题**：`_SQL_WRITE_RE` 词表不含 `load_extension`、`writefile`、`readfile`、`fts3_tokenizer`。
— **证据**：
```python
_SQL_WRITE_RE = re.compile(
    r"(?i)\b(?:insert|update|delete|drop|alter|create|replace|vacuum|attach"
    r"|detach|pragma|analyze|reindex)\b")
```
— **注**：Python sqlite3 默认禁用 load_extension，实际可利用性 [待验证]；属纵深防御缺口。
— **建议**：词表补齐；连接层显式关闭 extension 支持。

### P1-6 插件 `ctx.http_get` 同被重定向打穿；`full_trust=true` 时 SSRF 闸整体跳过
— `console/api.py:527-539`；`console/plugin_host.py:498-502`
— **问题**：插件主路径走共享连接池（follow_redirects=True，同 P0-3）；备用路径却是 False，两路径行为不一致。且闸包在 `if not self.full_trust` 里——full_trust 时连 `169.254.169.254` 字面请求都放行。
— **建议**：`fetch` 层统一逐跳复检；full_trust 只豁免权限声明、不豁免 SSRF。

### P1-7 DNS rebinding 第二道闸 TOCTOU：校验与连接两次解析脱钩
— `console/plugin_host.py:147-195`
— **问题**：校验用 `socket.getaddrinfo` 自解析一次，httpx 连接时再解析一次（不复用校验结果），TTL=0 轮换 DNS 可重试至命中。源码 docstring 自认（153-156 行）。与 P0-3 叠加后攻击者甚至不需要 TOCTOU。
— **建议**：校验通过的 IP 直连（本地 resolver + Host/SNI 分离），或连接后取 peer IP 复检断流；容器侧 network policy 禁 169.254.0.0/16、100.64.0.0/10。

### P1-8 插件供应链：AI 研判与静态检查只审 manifest，从不审代码体
— `console/plugin_market.py:330-343, 463`；`console/api.py:5696`
— **问题**：`ai_review` 的 prompt 只塞 `json.dumps(manifest)`；GitHub 导入路径不经过 market 任何闸（trust_gate/AI 研判只在 `install_from_market`）。manifest 干净、代码体 `import os; os.system(...)` 的插件可过全部检查，安装后在主进程（无沙箱）执行任意代码。
— **建议**：AI 研判与静态检查必须喂入口 .py 源码并扫 import 黑名单（socket/subprocess/os.system/ctypes）；GitHub/imported 路径强制同一套代码体扫描。

### P1-9 插件 zip 安装：`plugin_id` 未校验格式，Windows 绝对路径拼接替换 → 任意目录 rmtree
— `console/plugin_host.py:894-899, 966-976`；`console/api.py:5322-5327`（**已由主代理复核源码**）
— **问题**：`_extract_zip` 防越界用 `str(dest) != str(root / plugin_id)`——两侧同构表达式，Windows 上 `Path(root) / "C:/x"` 整体替换为绝对路径后两侧恰好相等 → 校验通过 → `shutil.rmtree(dest)` 删任意目录。zip 内 manifest 的 `plugin_id` 在 `manifest=None` 路径不经 `ID_RE` 校验。
— **证据**（plugin_host.py:894-899 实拍）：
```python
root = self.install_dir().resolve()
dest = (root / plugin_id).resolve()
if str(dest) != str(root / plugin_id):      # 绝对路径时两侧相等，形同虚设
    raise PluginLoadError("解包目标越界: %s" % dest)
if dest.exists():
    shutil.rmtree(dest, ignore_errors=True)
```
— **注**：前置条件为 admin token + `confirm=true`（安装端点受 admin 闸），属供应链/误导入场景而非匿名 RCE。
— **建议**：plugin_id 入口执行与 `ID_RE` 同口径白名单；比较改 `dest.is_relative_to(root)`；拒绝盘符/UNC。

### P1-10 插件经 `settings:write` 可翻转全部 IM/评论 AI 危险开关并绕过二次确认
— `console/plugin_host.py:791-799`；`console/plugin_manifest.py:88`；`console/settings.py:726-730`
— **问题**：`PROTECTED_SETTINGS = ("security.", "plugins.full_trust")`——`im.kill_switch`、`im.allow_protocol_send`、`im.mode`、`im.auto_reply_dry_run`、`comment_ai.enabled/dry_run/require_approval` 均不受保护；`Settings.set` 危险确认只对 `by == "api"` 生效，插件传 `by="plugin:<id>"` 完全绕过。
— **影响**：持有 `settings:write` 的插件可静默写 `im.kill_switch=false` + `im.allow_protocol_send=true`，自动回复循环随即真实群发私信，全程走「合法」链路。
— **建议**：上述开关全部加入 PROTECTED_SETTINGS；危险确认按「危险方向」判定（kill_switch=False 也是危险方向），而非按调用方字符串。
— **关联**：`plugins.install_dir` / `plugins.market_index_url` 同样不在保护列表（见 P2-9）。

### P1-11 DOMPurify `USE_PROFILES` 覆盖严格白名单（2026-10 审计项，仍未修复）
— `web/src/components/Markdown.tsx:63-72`（**已由主代理复核源码**）
— **问题**：同时传 `ALLOWED_TAGS/ALLOWED_ATTR` 与 `USE_PROFILES:{html:true}`。DOMPurify（3.4.17 实测源码 purify.es.mjs:1369-1376）在 `if (USE_PROFILES)` 分支**无条件重置**两个白名单，传入的严格白名单被整体丢弃，实际生效 html profile 全集（video/audio/template/marquee/textarea 等全部放行）。
— **证据**（Markdown.tsx:65-72 实拍）：
```ts
return DOMPurify.sanitize(html, {
  ALLOWED_TAGS,
  ALLOWED_ATTR,
  ...
  USE_PROFILES: { html: true },   // 覆盖上面两行
})
```
— **影响**：该函数是全站唯一 HTML 消毒入口（AI 报告含联网抓取的外部网页内容、弹幕、评论、私信草稿、插件文档）。直接脚本执行仍被挡（on*/javascript: 不在 profile），属纵深防御失效而非直接 XSS-RCE。
— **建议**：删除 `USE_PROFILES` 一行即恢复严格白名单。

### P1-12 index.html 引入无 SRI 的第三方 CDN 脚本
— `web/index.html:8-9`
— **问题**：同步加载数美 `smcp.min.js`（castatic.fengkongcloud.cn），无 `integrity`、无 `crossorigin`，先于 React 执行。CDN 劫持 → 同源脚本 → 读 `localStorage` 的 `console.token`，配合 P2-3 未校验的 postMessage 监听还可伪造滑块验证。
— **建议**：加 SRI hash + `crossorigin="anonymous"` + `defer`；或本地化自托管。

---

## 三、P2（中危）

### P2-1 公开路径分支残留 `==` 非常量时间 token 比较
— `console/auth.py:360-365` —— 白名单分支 `token_str == get_token()`，与主路径 `hmac.compare_digest` 不一致；`/api/health?token=` 可做时序侧信道。建议统一 `hmac.compare_digest`。

### P2-2 验证会话 token 可预测（时间戳^对象地址）+ 公开代理端点可劫持账号 Cookie 请求
— `console/verify_official.py:268, 423-424, 473-523`；`console/api.py:11700-11772`
— `session_token = format(int(_t.time()*1000) ^ id(self), "x")` 完全可预测；`POST /__ucall`（非 /api 前缀→白名单放行）劫持会话后以 `self.account_id` 的**真实抖音 Cookie** 代发可控 method/url/headers/body 请求（host 限 douyin 域，但可代发写操作，风控归因受害者）。建议 token 改 `secrets.token_urlsafe(32)`；`/__ucall` 纳入鉴权。

### P2-3 滑块验证 modal 的 postMessage 监听不校验 event.origin / event.source
— `web/src/components/SliderVerifyModal.tsx:73-90` —— 只看 `data.type === 'DOUYIN_VERIFY_SUCCESS'`，页面内任何脚本/iframe 可伪造验证成功（对比 whaleBridge.ts:150-152 的双校验是正确的）。建议校验 origin === location.origin 且 source === iframe.contentWindow。

### P2-4 token 进 URL query：一处泄漏无收益（后端不认必 401），一处有收益但落日志
— `web/src/utils/download.ts:9,29`；`web/src/pages/PersonalCenter.tsx:133-138`；`console/auth.py:169-190`
— `download.ts` 把 token 拼进 `/api/media/download_file`、`/api/media/proxy_stream` 的 query，但后端只对 `/api/live/record/file` 接受 query token——这两处必 401，token 却进了浏览器历史/访问日志；`/api/audit/export` 用 `window.open` 顶级导航无法带 header，导出按钮全坏。`record/file?token=` 则是管理员凭据进 uvicorn 访问日志的既定取舍。建议改 fetch+blob 或短时效一次性播放票据。

### P2-5 saas token 无撤销机制：改密码后旧 token 仍有效 14 天
— `console/user_auth.py:338-378, 821-833` —— 载荷仅 `user_id:expires_at` 签名，无 pwd_version/epoch；`change_password` 不清旧 token 不轮换密钥。建议 users 表加 token_epoch。

### P2-6 PBKDF2 迭代 100k 低于 OWASP 建议（600k）
— `console/user_auth.py:314-318` —— verify 已按字段值取轮数，可渐进升级。

### P2-7 LIKE pattern 未转义 `%/_`：event_log（63MB）全表扫描 DoS 面
— `console/api.py:3775-3777, 5270-5272` —— `?peer_uid=%` 直接拼 LIKE。建议 `ESCAPE '\'` 转义或 json_extract 表达式索引。

### P2-8 11 张无租户列表的表完全依赖 API 层手写过滤
— `console/store.py:288-311, 600-614, 955-960, 1159-1162` —— `llm_credentials`/`ds_web_sessions`/`llm_providers`/`llm_models` 无 owner_id 列，改写器对它们 `continue` 不注入过滤；配合 P1-4 插件 store_query 可读全平台 LLM key 掩码与尾串。建议这两张表加 owner_id 或纳入强制过滤名单。

### P2-9 市场远端索引 URL 无 SSRF 校验；`plugins.*` 不在受保护设置 → 任意目录写
— `console/plugin_market.py:204-213`；`console/plugin_manifest.py:88` —— `_remote_index` 直接 `c.get(url)` 无内网校验；持 `settings:write` 插件可改 `plugins.install_dir` 指向任意路径（Windows 启动目录），安装解包即任意目录写文件。建议 `_remote_index` 过 `_host_permissions_ok`；`plugins.install_dir/market_dir/market_index_url` 入 PROTECTED_SETTINGS。

### P2-10 zip 炸弹：`_extract_zip` 无解压总量/文件数/压缩比限制
— `console/plugin_host.py:901-928` —— 路径穿越校验完备，但 `shutil.copyfileobj` 无累计上限；64MB 压缩包可解压数 GB 写满磁盘（data 目录同盘含 SQLite）。建议按 `info.file_size` 预判，设总量/文件数上限。

### P2-11 插件 `exec_module` 在事件循环线程同步执行：顶层死循环永久卡死整站
— `console/plugin_host.py:1103-1106, 1195-1196` —— `asyncio.wait_for` 只能在 await 点取消，对同步代码无效；`while True: pass` 即整站瘫痪（连健康检查都不响应）。且 `sys.modules[mod_name] = mod` 可劫持后续共享 import 命名空间。短期 run_in_executor + 线程 join(timeout)；长期子进程执行器。

### P2-12 live_chat_send 伪造「已发送」审计且未接五层闸门
— `console/api.py:12723-12754` —— 无 `_im_send_gate`/SendGate，confirm 解析独立；实际**没有任何发送实现**却记 `live.chat_send` 审计返回 `status:"sent"`，text 明文入库。审计流被灌假记录，未来接入真实通道时此端点即无闸绕过点。建议改 `not_implemented` 并接入同层序闸门。

### P2-13 im_desktop 桌面通道发信零闸门（当前死代码）
— `console/im_desktop.py:911-952` —— `send_text` 直发 imapi3 `/v1/message/send`，无 SendGate/配额/dry_run。全库无调用点，但属「接线即裸奔」原语。建议入口强制 SendGate 或显式 raise 收口。

### P2-14 LLM 预算窗口未接入主要业务调用方，默认 0=不限
— `console/llm_router.py:724, 730-737`；`console/im_reply.py:434-438`；`console/comment_ai.py:466-469`
— 2026-10 的 `_call_window` 未初始化已修（`__init__` 已建），但只有 `/api/llm/chat` 与 ai_analyze 传预算；自动回复/评论 AI/Web 助手/插件 `call_llm` 全部不传，默认 `0` 不限。建议 Router 内部读全局预算而非依赖调用方。

### P2-15 `_host_permissions_ok` 缺 NAT64 `64:ff9b::/96`；websearch 黑名单为另一套且缺 CGNAT/IPv4-mapped
— `console/plugin_host.py:209-216`；`console/websearch.py:359-365` —— 两套黑名单不一致。其余段（::1/fe80::/fc00::/0.0.0.0/169.254.169.254/十进制八进制 IP 落 getaddrinfo 第二道闸）核对通过。建议收敛单一实现并补 NAT64/映射段。

### P2-16 商城公开 GET + 公开注册无验证码 → 批量注册刷 AI 配额
— `console/auth.py:58-63, 327-330`；`console/api.py:7394-7430` —— `/api/auth/register` 公开且注册即发 token；`/api/ai/*` 仅要求「已认证」，每账号 VIP0 每日 20 次配额可被脚本批量注册放大（DeepSeek 外部资源成本攻击）。建议注册按 IP 限速/验证码；AI 端点强制扣配额。

### P2-17 `/api/auth/status` 公开泄露鉴权状态与用户数
— `console/api.py:7477-7486` —— `{"auth_enabled": ..., "user_count": ...}` 为部署侦察提供便利。建议移入鉴权路径。

---

## 四、P3（低危 / 纵深防御）

| # | 标题 | 位置 | 要点与建议 |
|---|---|---|---|
| P3-1 | `DY_CONSOLE_TOKEN` 接受任意非空弱值 | auth.py:126-131 | `DY_CONSOLE_TOKEN=1` 直接成为管理员密钥；建议 <32 字符拒绝启动 |
| P3-2 | `DY_CONSOLE_INJECT_TOKEN=1` 为死配置 | Dockerfile:24、docker-compose.yml:15、api.py:11651-11669 | 注入逻辑 2026-11-05 已删（两个子代理交叉确认），镜像/文档仍误导运维；删除 ENV 并更新文档 |
| P3-3 | PRAGMA 拼接恶意表名 token（fail-closed） | store.py:1641-1651 | 只可用性风险，异常被 re-raise 不放行（正确）；建议表名校验 `^[A-Za-z_][A-Za-z0-9_]*$` |
| P3-4 | proxy_stream 绕过连接池信号量 | api.py:9315-9333 | 直连 `client.send`，`max_concurrent`/限流/重试统计全失效，流式无大小上限；包信号量+字节上限 |
| P3-5 | 共享 httpx cookie jar 自动持久化 [待验证] | http.py:135-159 | 插件 `http_get` 命中抖音域可能自动携带采集账号 Cookie；建议插件 getter 用独立 client |
| P3-6 | LLM provider `base_url` 完全用户可控 | api.py:2106-2110 | admin 配置面，可 POST 任意内网；过 `_host_permissions_ok` |
| P3-7 | AI 渲染 img 域名仅限 https，残余内网 https 探测 | web/src/components/Markdown.tsx:45-58 | img 无法读响应，低危；后端返回前对 URL 预筛 |
| P3-8 | 发送预占配额在 CancelledError 有 600s 泄漏窗口 | im_send.py:596-613、im_store.py:162-169 | TTL 自愈兜底存在；`except BaseException` 中 release 后再 raise |
| P3-9 | v3 安全默认迁移不完整 | settings.py:436-443 vs 462-470 | `im.auto_reply_enabled` 等 3 键 v2 翻 ON 后未收回；存量库无「默认关」缓冲 |
| P3-10 | comment_ai 本地 cfg 回退默认值方向与 DEFAULTS 相反 | comment_ai.py:66, 86 | `dry_run` 回退 False（DEFAULTS 为 True），fail-safe 方向错误 |
| P3-11 | `_im_send_gate` API 层缺省值方向危险 | api.py:4409, 4413 | 当前由 DEFAULTS 兜底不触发；缺省应改安全方向与 SendGate 同口径 |
| P3-12 | GitHub 导入 zip 文件名由未校验 ref 拼接 | api.py:5656-5658 | codeload 404 兜底当前不可稳定利用；ref/name 白名单 |
| P3-13 | GitHub 导入 subdir 未过滤 `..` | api.py:5624, 5679-5688 | 可把本机任意目录按插件安装流程安装（confirm 门内）；逐段校验 |
| P3-14 | live_push `audio_device` 无设备名白名单 | live_push_api.py:21、live_push.py:482-484 | 列表传参无命令注入，仅 dshow 子选项篡改；服务端枚举校验 |
| P3-15 | 录像文件名 room_id 未过 `_sanitize` | live_recorder.py:739 | resolve_stream 失败兜底当前不可达；统一 `re.sub(r"\D","",…)` |
| P3-16 | 录制拉流 URL 无协议白名单 | live_recorder.py:138, 742 | 校验 `^(https?|rtmps?)://` |
| P3-17 | 可预测临时目录（Chrome profile、后端日志） | attested_page.py:30、auth_qr_browser.py:65、auth_live.py:86、desktop.py:423 | 改 mkdtemp/UUID 子目录 |
| P3-18 | attested_page 拉起 Edge 开 CDP 端口无 `--remote-allow-origins` | attested_page.py:94-104 | 本机任意进程可连 CDP 操控已登录浏览器；补白名单参数 |
| P3-19 | `/api/live/...` 导出 Content-Disposition 文件名未清洗 room_id | api.py:10350-10364 | `"` 可闭合引号注入参数；`re.sub(r'[^\w-]','_',…)` |
| P3-20 | WebSocket 鉴权留白 + 无 Host 头校验 | auth.py:341-351 | 当前无 WS 端点故无暴露面（两个子代理交叉确认零 `@app.websocket`）；DNS rebinding 现状仅可达公开面；落实 WS 握手鉴权约定 |
| P3-21 | 零信任权限为黑名单式，未列路径默认放行 | auth.py:322-332, 397-399 | 新增端点忘入名单即对全体登录用户开放（已核实 audit/export 对普通用户强制锁自身 ID 无越权）；改默认拒绝或 CI 检查 |
| P3-22 | `/verify-official` 会话 token 明文进 URL query | api.py:11686, 11766 | 一次性凭据可越权 poll/complete；移入 sessionStorage POST 传递 |
| P3-23 | CDN 同步加载阻塞首屏 | web/index.html:8-9 | 随 P1-12 一并处理（defer/本地化） |

---

## 五、测试覆盖缺口（由 SQL/租户子代理核定）

`tests/test_tenant_isolation.py`（296 行）已覆盖：account_id/owner_id 过滤、无账号租户空集、admin 全量、ORDER BY+LIMIT、GROUP BY、JOIN、参数绑定绕过、写语句不改写、scope 生命周期。质量较高。

**缺口 5 处**：
1. 并发请求下的 scope 竞态（对应 P0-2）无测试；
2. 插件 store_query 隔离（P1-4）无测试；
3. `llm_credentials`/`ds_web_sessions` 租户行为（P2-8）无测试；
4. `_TENANT_EXEMPT_TABLES` 内容回归（防业务表被误加豁免）；
5. 改写器对带引号表名 token 触发 fail-closed 的行为无显式断言。

另：全项目**无登录限速测试**、**无中间件顺序断言测试**（对应 P0-1）。

---

## 六、正面确认（已核实安全，勿重复劳动）

1. 全部真实 IM 发送收敛于 `IMSender.send_text`（强制 SendGate + `im.allow_protocol_send`）；HTTP 三端点均有 `_im_send_gate` 前置。
2. AI 输出复检失败**一律拦截**（im_reply.py:451→pending、comment_ai.py:485→pending、resolve:582→error、ai_chat.py:210→兜底拒答），无放行路径。
3. 自动回复去重持久化（`im_reply_log` 主键 + INSERT OR REPLACE + 水位 + inflight 三层），重启不重复回复。
4. deepseek_web token 经 SecretBox 加密落库，SSE 异常静默不落日志。
5. 全 console/ 无 `shell=True`/`os.system`/`pickle`/`eval(`/`exec(`/`yaml.load`；pywebview 未暴露 js_api；推流 URL 有 `^(rtmps?)://` 白名单、全程列表传参。
6. zip 条目级路径校验（NUL/盘符/绝对路径/`..`/符号链接/resolve 前缀）完备——缺口仅在安装目标目录（P1-9）。
7. 插件安装端点受 admin 前缀闸 + confirm；插件 `emit_event` 受白名单；`read_accounts` 剥离 cookies/sign_material。
8. `websearch.fetch_page` 手动逐跳且每跳复检——**全项目唯一正确的重定向处理**，建议推广为标准。
9. 前端 token 走 `X-Console-Token` header 不进 query；桌面 fragment 读后即 `replaceState` 清除；`__CONSOLE_TOKEN__` 注入已移除；DOMPurify addHook 累积泄漏已修；大肥鱼 postMessage 双校验（origin+source）正确；弹幕/私信纯文本渲染。
10. 未发现用户输入拼接 ORDER BY/LIMIT/表名/列名的 SQL 注入点（api.py 95 处拼接均为固定片段+参数绑定）。
11. WebSocket 服务端端点为零（im_ws/live_ws 均为出站客户端），当前无 WS 暴露面。

---

## 七、修复优先级路线建议

| 批次 | 内容 | 工作量 |
|---|---|---|
| 第一批（当天） | P0-1 中间件顺序+fail-closed、P0-2 ContextVar、P0-3 follow_redirects=False 逐跳复检、P1-10 PROTECTED_SETTINGS 补齐、P1-11 删 USE_PROFILES 一行 | 全部是小改动，合计 <100 行 |
| 第二批 | P1-1 登录限速+首启强制改密、P1-2/P1-3 fail-closed 三态、P1-9 plugin_id 白名单、P1-12 CDN SRI | 各 20-50 行 |
| 第三批 | P1-4/5/6/7/8 插件面收口（scope 绑定、词表、代码体扫描）、P2-12/13 假审计与死代码收口、P2-14 预算内聚 | 中等，需要测试配套 |
| 第四批 | 其余 P2/P3 按需要排期；测试缺口 5 项补齐 | 长期 |

**回归红线**：修复期间不得触发真实 IM 外发；`tests/` 全程离线；改 `api.py` 前先全局搜同类端点；前端改动必须 build 进 `console/static` 才算交付。