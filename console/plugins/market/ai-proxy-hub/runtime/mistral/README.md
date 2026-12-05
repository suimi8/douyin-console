# Mistral 控制台

针对 Mistral Le Chat（chat.mistral.ai）的自动化工具集：**批量注册、卡池管理、账号库、用量看板**。

全部功能集中在一个本地 Web GUI 里。

## 启动

| 方式 | 命令 |
|---|---|
| 双击 | `启动GUI.bat`（端口被占用时可选择：关闭旧进程并重启 / 直接退出 / 打开已在运行的实例） |
| 命令行 | `node gui.mjs`（默认 http://127.0.0.1:8790，自动以 Edge 应用窗口打开） |
| 不自动开反代 | `node gui.mjs --no-autostart`（默认启动 GUI 即自动拉起反代 8799） |
| npm | `npm run gui` |
| 自定义端口 | `node gui.mjs --port 9000` |
| 不自动开浏览器 | `node gui.mjs --no-open` |

## 环境要求

- **Node.js ≥ 22.19**（唯一依赖 `undici@8.13.1`，已在 `node_modules` 中）
- Windows（GUI 的浏览器打开与进程树停止使用 Windows 命令）

## GUI 功能

| 页面 | 功能 |
|---|---|
| **批量注册** | 数量 / 并发 / 优惠码 / 代理 / 超时 / 跳过项 / 演练；实时日志（SSE）、进度条、结果汇总；**内嵌卡号 / 配置编辑 + 单账号操作**（一条龙 / 登录导出 / 重测 / Pro 检测 / Vibe 切换，原「单账号流水线」页已并入） |
| **卡池管理** | 单卡录入（卡号/有效期/CVC 分项填写、实时 Luhn 校验）或批量粘贴 `卡号|MM|YYYY|CVC`，校验去重后保存为 `cards.txt`；**肥猫猫 Token 池**（每行一个站点登录 token → `feimao_tokens.txt`，注册收验证码时多 token 轮询、失效自动跳过） |
| **账号库** | `accounts.json` 只读视图（唯一账号来源，密码 / CVC 不下发浏览器）；按行 🔑 登录导出 / 🧪 Pro 检测 / 🔍 体检 / 🖥 Vibe 切换均直接从 accounts.json 按邮箱取账密；「有效」「月度额度（总额/已用/剩余/重置日）」「Tokens(估)」列；复制邮箱、导出 CSV |
| **用量看板** | <b>反代随 GUI 启动自动开启</b>（无需手动启动，也没有单独的反代管理页）：反代状态 / baseURL / 重启 / 停止 / 重读账号池 / <b>API Key 自定义</b>；**Token 用量统计**（总 / 今日 / 新增输入 / 输出 / 合计已用 / 成败）；**请求记录表**（时间 / 账号 / 模型 / 新增输入 / 输出 / 缓存命中 / 速度 / 思考 / 首字 / 耗时 / 状态）与**账号报表**（状态 / 请求数 / 新增输入 / 输出 / 合计已用 / 缓存命中率 / 额度剩余）分开展示，估算值，落盘 `usage_stats.json`；反代服务日志 |
| **运行日志** | 查看 `batch_logs/reg_*.log` |

## 肥猫猫邮箱（注册收验证码）

批量注册的临时邮箱由 `mistral_mailbox.mjs` 自动创建（游客流程），并从邮件里提取验证码。

**Token 池（推荐，突破游客每日限额）**：肥猫猫邮箱服务按访客每天约 5 个临时邮箱限流；登录站点（zjkdongao.cn）后拿到的登录 token 可在账号态创建邮箱（数量按账号配额）。反代支持**多 token 轮询**：

- token 存放于 `feimao_tokens.txt`（每行一个，`#` 注释）；GUI「卡池管理 → 肥猫猫 Token 池」可直接粘贴保存；
- 轮询策略：每次创建邮箱轮转到下一个健康 token；`401/403` 记为失效、429/5xx 冷却 10 分钟，自动换下一个；全部不可用时回退游客流程；
- **2026-12-04 实测：token 账号创建的 `system` 邮箱其收信端点已全部 404**（`/mailboxes/<id>/emails`、`/emails/?mailbox_id=` 等均不可读），只有**游客邮箱**（`/mailboxes/temp/<id>/emails` + `x-guest-mailbox-token`）能正常收信。批量注册请加环境变量 `MISTRAL_MAIL_FORCE_GUEST=1` 强制走游客通道（游客每日约 5 个邮箱，受 visitor id 配额限制）；
- 运行状态（失效/冷却/剩余/最近使用）落盘 `feimao_tokens_state.json`，GUI 表格展示；
- 自检：`node mistral_mailbox.mjs --selftest`（逐个校验 token 可用性 + 打印游客剩余额度）；加 `--create` 会真实创建一个邮箱并拉一次邮件列表（消耗该账号 1 个邮箱配额）。

接口依据（2026-11-26 逆向站点 bundle + 实测）：`Authorization: Bearer <token>`；`GET /mail-api/v1/mailboxes/` 未登录返回 `401 {"code":1,"message":"未登录"}`；创建邮箱 `POST /mail-api/v1/mailboxes/`（body `{}`；备选 `POST /mailboxes/system/custom-generate`）；收信端点自适应尝试 `/mailboxes/<id>/emails` → `/emails/?mailbox_id=` → `/emails/?mailbox_email=`；游客额度 `GET /mailboxes/temp/quota`。

## 注册、反代一体

GUI 是唯一控制台，注册结果自动同步给反代，**无需重启**：

- **GUI 启动即自动拉起反代**（8799，config 优先 `test_pipe_config.json`；`--no-autostart` 关闭；若 8799 已有本项目反代则跳过）；
- `reverse_proxy.mjs` 每 2.5 秒轮询 `accounts.json` / 配置文件变更，新账号自动进入调度池；
- GUI 在批量注册 / 单账号一条龙 / 登录导出 / Pro 检测 / 账号体检成功收尾后，主动 `POST /admin/reload` 通知反代热更新（双保险）；
- GUI「用量看板」页实时展示反代状态与池摘要（Pro / Free 数量、冷却数），可手动「重读账号池 / 重启反代」。

## 反代接口与 API Key

**接口（OpenAI 兼容，随 GUI 启动自动开启，默认 `http://127.0.0.1:8799/v1`）**：

| 端点 | 说明 |
|---|---|
| `POST /v1/chat/completions` | 对话补全；支持 `stream:true/false`、`stream_options.include_usage`、多轮 messages 自动保持会话、`tools` 函数调用（OpenAI 兼容） |
| `GET /v1/models` | 模型清单（mistral-large-4-0 / mistral-medium-latest / zai-glm-5-3 / zai-glm-5-3-flash / deepseek-v4.1-flash） |
| `GET /health` | 健康检查 |
| `GET /admin/pool` · `POST /admin/reload` · `GET /admin/usage` | 池状态 / 热更新 / 用量统计（本机回环免验 key） |

**工具调用（tools / function calling）**：本地客户端（Claude Code / Codex / Vibe / Cline / Cherry Studio / OpenAI SDK 等）在请求里带 `tools` 即可正常走函数调用循环。反代有两条互补通道：

1. **注入协议通道**：把工具清单以「输出协议」文本注入首轮消息，模型用 ` ```tool_calls ` 代码块表示调用，反代解析成标准 `tool_calls` / `finish_reason:"tool_calls"` 返回；
2. **Vibe 原生工具桥（2026-12 新增）**：上游 Work/Vibe harness 会自行发起 `bash` / `write_file` / `read_file` / `search_tool_functions` 等原生工具调用（SSE `contentChunks` 里 `type:"tool_call"`，含 `publicArguments`/`publicResult`）。反代提取这些调用并映射到客户端声明的函数（大小写不敏感别名表 + MCP 子串兜底），改由客户端在**本机**执行：
   - 云沙盒路径 `/home/user/...` 自动改写为客户端工作目录（从 Claude Code 系统提示的 `Primary working directory` 提取）；`write/read/edit` 参数形状（`path`/`file_path`、`old_text→old_string` 等）自动适配；
   - `search_tool_functions` 桥接为 Claude Code 的 `ToolSearch`（`select:...`），用于加载延迟的 MCP 工具 schema；
   - 原生调用后的 `[tool_result]` 续聊改为**整会话扁平重建**（新会话无云沙盒历史，模型只采信本机结果）；结果轮若一边给最终文本一边重复发起相同调用，则忽略重复调用直接返回文本，防止工具循环；
   - 映射不到客户端函数的原生调用（如 Vibe 自带 `run_typescript`）忽略。
- 客户端回传的 `assistant.tool_calls` / `role:"tool"` 结果会折叠为 `[tool_result ...]` 文本续聊（带调用参数回显），同一会话按「已消费消息指纹」增量续聊，只发新增部分，指纹不符自动整会话重建回放；
- 支持 `tool_choice`（auto / required / 指定函数 / none）、`parallel_tool_calls:false`；
- 带 tools 的请求流式时整体缓冲后一次性下发（需完整解析代码块），不逐字流；空回复或代码块被上游截断时自动补一条催促轮重试一次；
- 无 tools 的请求走原流程，逐字流式，行为不变（顺带修复：上游 `append` 增量补丁此前未实现，个别回复会被截断，现已修复）。

> **关于「非 Vibe 普通账号」（2026-12-04 实测）**：`productType` 仅接受 `chat|work`，而 `chat` 已被服务端下线（返回 *"This mode is no longer available. Use Work mode"*）；新注册的 Free、未绑卡、未兑换优惠码账号同样运行在 Vibe Work harness 中。因此不存在"无 Vibe 人格的普通 Le Chat 账号"，工具兼容只能靠上述原生桥接。Free 新号消息限额很低（实测单账号连续探测后 429，`retryAfter≈1900s`），适合作为池容量补充。

```bash
KEY=$(cat proxy_key.txt)
curl -s http://127.0.0.1:8799/v1/chat/completions \
  -H "Authorization: Bearer $KEY" -H 'content-type: application/json' \
  -d '{"model":"mistral-large-4-0","messages":[{"role":"user","content":"你好"}]}'
```
```python
from openai import OpenAI
client = OpenAI(base_url="http://127.0.0.1:8799/v1", api_key=open("proxy_key.txt").read().strip())
print(client.chat.completions.create(model="mistral-large-4-0", messages=[{"role":"user","content":"你好"}]).choices[0].message.content)
```

**API Key（自定义，热更新）**：

- 存放于 `proxy_key.txt`（GUI 首次启动自动生成随机 key）；「用量看板 → API Key」可自定义（8-64 位字母数字 `._-`）或随机生成，**保存立即生效，无需重启**；
- 请求需带 `Authorization: Bearer <key>` 或 `x-api-key: <key>`（也接受 `?key=`），缺失/错误返回 401；
- CLI 覆盖：`node reverse_proxy.mjs --api-key <key>`（优先于文件且不受文件热更新影响）；
- 未设置 key 时 `/v1/*` 不校验（旧行为）；`/admin/*` 仅限本机回环访问，外部访问同样需要 key。



## 账号调度：Pro 优先轮换，Free 兜底

- 反代按「Pro → Free」两档调度：请求优先在**未冷却的 Pro 账号**里轮转（round-robin，不压同一个号）；Pro 全部冷却或没有 Pro 时才轮转 **Free 账号**；
- 会话粘性：进行中的多轮会话仍绑定原账号，直到该账号 429 被冷却才迁移（迁移目标同样 Pro 优先）；
- `GET /admin/pool`：每账号带 `pro` 标记 + `proCount/freeCount/proAvailable/freeAvailable` 统计；
- 启动参数 `--pro-only` 保持只收 Pro 的行为不变。

## 上游请求头与官方对齐

`mistral_chat_api.mjs` 按 2026-11 逆向 `app.asar` + 本机 Edge 156 CDP 实测，逐头对齐官方 web 客户端：

- tRPC 端点（`/api/trpc/*`）：`x-trpc-source: nextjs-react`、`x-le-chat-inactive-message-content: on-demand`；**`trpc-accept` 刻意不发**（2026-11-25 实测：带上它上游切换成分片 superjson JSONL 流，需逐行渐进解码；不带则返回整段 JSON 数组，两种均为官方服务端合法输出且同过 Cloudflare，`parseBatchResponse` 仍双格式兼容）；
- `/api/chat` 只显式设 `content-type`（不带 tRPC 头）；`accept: */*`；
- `sec-ch-ua` 三件组（E156 真实 grease）、`accept-language`、同源 GET 不发 `origin`、POST 带 `content-length`；
- `accept-encoding` 刻意不发（node:http2 不自动解压，事件流需明文）；
- **代理出口走 CONNECT 隧道 + http2**：`--proxy http://127.0.0.1:7897` 或 `MISTRAL_PROXY`（undici/fetch 的 h1 指纹会被 CF 挑战，隧道方式保住 node:http2 指纹）；
- **客户端形态（web / desktop）**：逆向实证 `le-chat-desktop@1.6.0` 的 UI 就是 le-chat-web 同一套源码（package.json: `#ui/* points to le-chat-web source`），对话请求由主进程原样转发到 chat.mistral.ai（删 host/origin、注入 cookie）——即**桌面端/网页端是同一套对话 API**，差异只在 UA 追加标记 `LeChat-Desktop/1.6.0 (win32; production; x86_64)`。「用量看板」勾选「桌面端形态」即带该标记（存 `client_profile.txt`，热生效；CLI 等价 `--client-profile desktop`），实测两种形态均 200；
- **自动换路（2026-11-25 实测）**：chat.mistral.ai 的直连路由会被网络周期性重置（本机为 Clash fake-ip 分流）。请求层内置三段路由：**直连 → 借道备用 IP（解析 auth/api.mistral.ai，用其 IP + SNI=chat.mistral.ai 走 CF 共享边缘）→ 代理隧道**；连接层失败自动换路重试（每条路 2 次，响应已出字节则不重试防副作用），成功后粘住可用路由并在日志打 `[路由] chat.mistral.ai 改走 xxx 出口`；
- 上游 403 Cloudflare 挑战时明确提示「IP 风控，稍后重试或换出口 IP」（`cf_challenged: true`）。

## 登录防限流

- 登录默认**先复用有效会话**（`ory_session_*` 约 90 天）：先用已有 cookie 探测 `/sessions/whoami`，有效即跳过全新登录；
- 会话校验也撞 403/429 时说明出口 IP 正被限流，直接退出并提示代理，不浪费登录尝试；
- 需要强刷（如换密码）时勾选「强制全新登录」（`--fresh`），或在登录时填代理（`--proxy http://127.0.0.1:7897`）换出口 IP。

## Pro 检测与入池

只有 **Pro** 账号才入池（`accounts.json` 中 `in_pool = true`）。

- 批量注册：每个任务注册成功后自动检测 Pro；**Pro 才标记入池**，结果表显示 Pro/Free，汇总含「入池(Pro)」
- 单账号一条龙：完成后检测并打印套餐
- 现有账号池：GUI「账号库 → 🧪 检测全部 Pro」，或单账号页「检测该账号 Pro」
- 对话反代：可勾选「仅使用已确认 Pro 的账号」（`--pro-only`）

判定方式：带会话 cookie 请求 `https://admin.mistral.ai/subscription`，解析 `Current plan` 后的套餐名（实测 `Pro` / `Free`，兼容 Team/Business/Enterprise）。
写回字段：`pro`、`pro_plan`、`pro_checked_at`、`in_pool`。

## 账号体检：有效性 + 额度查询（account_inspect.mjs）

GUI「账号库 → 🔍 检测全部账号（有效性+额度）」或行内「🔍 体检」；CLI：`node account_inspect.mjs --all [--concurrency 6] [--proxy ...] | --email <邮箱>`。

全部为只读探测（实测端点，2026-11）：

| 检测项 | 端点 | 结果示例 |
|---|---|---|
| 会话有效性 | `GET auth.mistral.ai/sessions/whoami` | `valid: true/false`（IP 被 403/429 限流时标「未知」而不误判失效） |
| 套餐 | `GET admin.mistral.ai/subscription`（解析 Current plan） | `Pro` / `Free`（Pro 255 EUR，Free 8.5 EUR 月额度） |
| 月度额度 | tRPC `chat.mistral.ai/api/trpc/billing.budget`（http2 直连） | `{ usage_percentage, initial_budget, currency, reset_at, payg_enabled }`，换算 `used_budget` |
| 知识库用量 | tRPC `chat.mistral.ai/api/trpc/library.getCurrentUsage` | `{ isExceeded, currentUsage, maxUsage }`（Pro 1 亿 / Free 500 万） |

写回 `accounts.json`：`valid` / `valid_checked_at` / `budget` / `library_usage` / `quota_checked_at`（以及 `pro` 系字段，`in_pool` 口径改为「会话有效即入池」）；汇总产物 `inspect_report.json`（不含密码 / cookie）。GUI 账号库新增「有效」「月度额度」两列，CSV 导出同步带出。

## Token 消耗统计（反代侧）

上游 `/api/chat` 事件流**不回传 token 用量**（实测 message 补丁无 usage 字段），反代按字符数估算（≈ 字符/4）：

- 每次 `/v1/chat/completions` 记录一条（账号 / 模型 / 时间 / 输入输出字符与估算 token / 成败），落盘 `usage_stats.json`（最近 5000 条，重启不丢；每 5 秒攒批写入）；
- 非流式响应的 `usage` 字段返回估算值并带 `usage_estimated: true`；流式请求带 `stream_options.include_usage` 时末尾补带 usage 的空帧；
- `GET /admin/usage` 返回 total / today / byAccount / byModel / recent；GUI「用量看板」实时展示（`/api/usage` 聚合文件 + 运行中反代的实时数据）。

### 用量看板两张表（分开记录）

**① 请求记录**（逐请求明细，每行 = 一次 `/v1/chat/completions`）：

| 列 | 口径 |
|---|---|
| 新增输入 | 同一会话相对上次成功请求**新增**的输入估算 tokens（首问 = 全量；重试/失败不计） |
| 缓存命中 | 输入中"已消费过"的上下文部分估算 tokens（= 输入 − 新增，视为缓存命中） |
| 思考 | 上游隐藏 reasoning 流的估算 tokens（contentChunks 带 `_context.reasoning` 的分片） |
| 速度 | 输出 tokens ÷ 耗时 |
| 首字 | live 轮上游首个事件到达耗时（ms/s） |
| 耗时 | 请求总耗时（含回放与续轮） |
| 状态 | 成功 / 失败（悬浮显示错误摘要） |

**② 账号报表**（按账号聚合）：

| 列 | 口径 |
|---|---|
| 状态 | 可用 / 冷却中（429 自动冷却剩余秒数），附 Pro 标记 |
| 新增输入 / 输出 | 同上口径的账号累计 |
| 合计已用 | 新增输入 + 输出（缓存命中上下文不计） |
| 缓存命中率 | 命中输入 ÷ 全部输入 |
| 额度剩余 | accounts.json 体检（`--all` 体检）写入的月度 budget 剩余（initial-used，EUR，悬浮显示重置日）；未体检过的账号显示 `—` |

说明：上游无真实 token 数也无 prompt-cache 计费，以上均为**字符估算口径**（与 `usage_estimated` 一致）；旧记录（新字段上线前）的新增/缓存/思考列按 0 处理。

## 一键切换 Vibe 桌面端账号

把任意账号的登录态写进 **Vibe 桌面端**（`%LOCALAPPDATA%\Programs\le-chat-desktop\Vibe.exe`），并自动重启生效。

| 方式 | 操作 |
|---|---|
| GUI | 账号库每行的「🖥 Vibe」按钮；或单账号页「🖥 切换到该账号（Vibe）」；顶部「🖥 当前 Vibe 账号」可查现在登录的是谁 |

**原理（实测结论，2026-11-24 逆向 `app.asar`）**：Vibe 不读浏览器 cookie —— 它的登录态是 OIDC token，加密保存在
`%APPDATA%\le-chat-desktop\config.json` 的 `authOidcTokens`（Electron safeStorage：`v10` + AES-256-GCM，
密钥由 DPAPI 保护在 `Local State` 的 `os_crypt.encrypted_key`）。

做法：用账号的邮箱 + 密码走 Ory 的 OIDC authorization code + PKCE（纯 HTTP，不需要浏览器）换取 token，
再用 DPAPI 解出本机 OSCrypt 密钥、按 Vibe 的格式重新加密、原子写入 `config.json`（旧文件备份为 `config.json.bak-*`），
最后由 **detached 子进程**等 Vibe 退出 → 写配置 → 重新启动 Vibe → 校验写回的 `id_token` 邮箱。

> ⚠️ **必须重启一次**：Vibe 只在启动时读取 `authOidcTokens`。点击后 Vibe 会在约 2 秒后自动关闭、再用新账号重开（约 10 秒）。
> 如果 GUI 是从 Vibe 内置终端启动的，建议改用 `启动GUI.bat` 双击启动，避免 GUI 被一并关闭。

## 端口约定

| 端口 | 用途 |
|---|---|
| `8788` | 本机其它服务（Mirasim 反代）占用，勿用 |
| `8790` | 本 GUI 默认端口 |
| `8799` | `reverse_proxy.mjs` 对话反代默认端口 |

端口冲突时用 `node gui.mjs --port <端口>` 更换；批量注册与反代不要同时用同一端口。

## 文件说明

| 文件 | 作用 |
|---|---|
| `gui.mjs` | GUI 服务端（`node:http`，仅监听 127.0.0.1，零额外依赖） |
| `gui.html` | 前端单页（深色控制台，无外部资源） |
| `启动GUI.bat` | 双击启动器（唯一入口） |
| `batch_register.mjs` | 批量注册调度（worker 池、卡池分配、日志、`batch_results.json`） |
| `pipeline.mjs` | 单账号一条龙（注册 → 地址 → 绑卡 → 兑换 → 登录导出） |
| `mistral_interactive.mjs` | 注册 / 绑卡 / 兑换主流程 |
| `mistral_login.mjs` | 纯协议登录 + cookie 导出（会话复用、代理支持） |
| `reverse_proxy.mjs` | OpenAI 兼容本地反代入口（核心引擎在 `magpie-plugin/src/proxy-server.mjs`，多账号池、热更新、Pro 优先轮换、429/401 自动切换、用量统计） |
| `mistral_chat_api.mjs` | chat.mistral.ai http2 客户端兼容入口（统一导出自 `magpie-plugin/src/mistral-api.mjs`） |
| `magpie-plugin/` | 独立完整的 Magpie/OpenCode 插件（反代账号池 + 零端口直连 Cookie 双模式、tools/Vibe 原生工具桥、额度窗口与离线/在线测试，见 [magpie-plugin/README.md](magpie-plugin/README.md)） |
| `pro_check.mjs` | Pro 检测（写回 accounts.json） |
| `account_inspect.mjs` | 账号体检：有效性 whoami + 套餐 + 月度额度 billing.budget + 知识库用量（写回 accounts.json，产物 inspect_report.json） |
| `retest_pending.mjs` | 冷却卡轮询重测（被 GUI「重测冷却卡」调用） |
| `vibe_login.mjs` | 切换 Vibe 桌面端账号（OIDC 换 token → 加密写入 config.json → 自动重启） |
| `mistral_accounts.mjs` / `mistral_mailbox.mjs` / `mistral_address_parser.mjs` | 支撑库 |
| `cards.txt` | 卡池（GUI 生成；`batch_register` 自动收集 `cards*.txt`） |
| `accounts.json` / `cookies/` / `batch_configs/` / `batch_logs/` | 账号与会话资产（自动生成） |

## 数据与安全

- `accounts.json`、`cookies/`、`cards.txt`、`proxy_key.txt` 均含**明文敏感数据**（密码、卡号、会话 cookie、反代访问 key），请妥善保管，勿同步或提交到任何地方。
- GUI 只监听 `127.0.0.1`；账号库 / 批量结果接口不下发密码；配置编辑接口仅服务本地自动化，注意保管本机访问权。
- 本项目涉及批量注册、绑卡探测与优惠码兑换，可能违反 Mistral / Stripe 的服务条款，使用后果自负。
