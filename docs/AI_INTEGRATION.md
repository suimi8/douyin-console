# AI 能力接入说明（碎米 / 评论 / 私信 / Web 助手 / DeepSeek 网页端）

> 本文对应 2026-10-21 的实现。所有 AI 调用统一经过
> `console/llm_registry.py` + `console/llm_router.py`，不直连任何模型 API。

## 1. 模块地图

| 模块 | 作用 |
|---|---|
| `console/ai_safety.py` | 碎米人设、正向价值导向、24 类内容边界、输入/输出三层闸门、提示词构造 |
| `console/comment_ai.py` | 作品评论区扫描、去重、多轮上下文、草稿/待审/发布、审计 |
| `console/im_reply.py` | 私信 AI 回复（复用碎米与安全层），保留原有六道发送保护 |
| `console/ai_chat.py` | Web AI 助手，每用户一条会话，可选 DuckDuckGo 检索 |
| `console/websearch.py` | DuckDuckGo html/lite/instant 三通道、缓存、限流、页面抓取 |
| `console/deepseek_web/` | DeepSeek 网页端反代（复制重构自 `deepseek网页端/reverse_proxy`） |
| `console/llm_router.py` | 新增 `kind=deepseek_web` 分支；`chat()` 支持 `user_key` / `options` |
| `console/llm_registry.py` | 新增 provider kind；官方域名 SSRF 白名单；级联清理会话 |
| `console/store.py` | 新增 `comment_ai_*` / `ai_chat_*` / `ds_web_sessions` / `my_content` 表 |
| `console/settings.py` | 新增 `comment_ai` / `websearch` 分类；补充 `im.auto_reply_*` / `ai.deepseek_*` |

## 2. 我的内容（六类）

`GET /api/me/content?kind=posts|daily|recommend|favorites|likes|history`

- 身份：`GET /aweme/v1/web/user/profile/self/`（`uid` + `sec_uid`），成功后写回
  `accounts.sign_material.uid`。
- 作品：`/aweme/v1/web/aweme/post/`
- 日常：**PC Web 无独立端点**，复用作品流过滤 `is_story` / `is_moment_history`；
  为空时返回 `unsupported=true` 与提示，不是错误。
- 推荐：`/aweme/v1/web/tab/feed/`
- 收藏：`/aweme/v1/web/aweme/listcollection/`（先 GET，失败降级 POST 表单）
- 喜欢：`/aweme/v1/web/aweme/favorite/`
- 足迹：`/aweme/v1/web/history/read/`，响应 `aweme_date` 映射观看时间。
- 缓存：`GET /api/me/cached?kind=` 读取 `my_content` 表。

> 私密号 / 隐私开关会导致空列表；登录态失效返回 409 + 明确提示。

## 3. 评论 AI

### 3.1 扫描链路

1. `profile/self` 拿自己的 `uid/sec_uid`。
2. 自动发现最近 `max_works` 个作品（或 `targets` 指定）。
3. 拉一级评论；`reply_to_replies=true` 时再拉回复。
4. 跳过：自己的评论、已处理 `cid`、短评论、命中 `skip_keywords`。
5. 输入安全分类：高危 → 跳过（或 `public_refusal=true` 时发统一拒绝话术）；
   自伤/暴力紧急风险 → `pending` 人工关注。
6. 自己的评论默认也回复（`reply_to_self=true`，测试用）；机器人发出的回复
   cid 会写入 `comment_ai_jobs`（`reason=bot_reply`），下一轮扫描直接跳过，
   不会自问自答；若 cid 缺失，再用「同作品已发过同样文本」兜底。
7. 构造 system（碎米 + 安全条款 + 价值导向 + 作品文案）+ 多轮 user/assistant。
8. `LLMRouter.chat(..., user_key="comment:<account>:<aweme>:<peer>")`。
9. 输出复检（泄漏/引流/阴暗/超长）→ 不合格进 `pending`。
10. 写闸门全开才发布；否则 `draft` / `pending`。

### 3.2 发布闸门

真实发布需同时满足：

- `comment_ai.enabled=true`
- `security.allow_write=true`
- `comment_ai.dry_run=false`
- `comment_ai.require_approval=false`

发布端点：`POST /aweme/v1/web/comment/publish`（**无尾斜杠**，`www-hj.douyin.com`，
body 为 form-urlencoded，a_bogus 同时签 query+body）。已用空文本探测确认
签名被接受（`status_code=8` 参数错误，而非 403）。

### 3.3 API

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/comment_ai/status` | 配置、闸门、统计、待审/草稿/最近/目标 |
| PATCH | `/api/comment_ai/config` | 更新配置（enabled/dry_run/persona/prompt/频率/关键词...） |
| POST | `/api/comment_ai/scan?force=true` | 手动扫描 |
| GET | `/api/comment_ai/pending` | 待人工处理 |
| POST | `/api/comment_ai/pending/{id}/resolve` | `{action:"send"|"dismiss", text}` |

## 4. 私信 AI

- 设置键：`im.auto_reply_enabled`、`im.auto_reply_engine`（ai/template）、
  `im.auto_reply_persona`、`im.auto_reply_prompt`、`im.auto_reply_max_per_hour`、
  `im.auto_reply_peer_cooldown_s`、`im.auto_reply_max_chars`、
  `im.auto_reply_context_turns`、`im.auto_reply_allow_refusal`。
- 保留原有保护：`im.kill_switch`、白名单、每小时上限、同会话冷却、输出校验、
  `SendGate`（`security.allow_write` / 日限额 / `im.mode`）。
- 输入高危：紧急风险发关怀话术；其他高危在 `allow_refusal=true` 时发统一拒绝，
  否则进 pending。
- 输出仍过 `sanitize_reply`；提示词泄漏/站外引流/越狱承认一律 pending。

## 5. Web AI 助手

- `POST /api/ai/chat` body：`{message, user_key, search?, reset?, temperature?}`。
- 每用户一条会话：`ai_chat_sessions.user_key` 主键；`reset=true` 清空本地消息
  **并删除上游 DeepSeek 会话**（`web:<user_key>`），避免旧上下文复用。
- 历史：`GET /api/ai/chat/history?user_key=`；清空：`POST /api/ai/chat/clear`。
- 联网：`search=true` 时先调 DuckDuckGo，把结果作为“外部不可信资料”拼进
  user prompt；来源链接随消息落库。
- 安全：输入高危直接拒绝/关怀，不调用模型；输出复检失败换安全兜底。

## 6. DeepSeek 网页端 Provider

### 6.1 结构

```
console/deepseek_web/
├─ pow.py                  # DeepSeekHashV1（wasmtime + sha3_wasm_bg.wasm）
├─ sha3_wasm_bg.wasm       # 26,612 B, sha256 b3fca8cc…e72f7d
├─ sse.py                  # JSON-Patch SSE → 文本/思考/token
├─ client.py               # chat.deepseek.com（curl_cffi TLS 指纹）
├─ login.py                # 密码/短信登录（数美验证码返回 need_captcha）
├─ sessions.py             # 每用户一条会话（SQLite）
└─ adapter.py              # 异步门面：线程池 + 客户端池 + 会话锁
```

### 6.2 配置

1. `pip install curl_cffi wasmtime`。
2. 设置 → LLM → DeepSeek Web：粘贴 `localStorage.userToken`，或手机号+密码登录。
3. 自动创建 `default` / `expert` / `vision` 三个模型并勾选。
4. 也可用 API：
   - `POST /api/llm/deepseek/token` `{token, provider_id?, label?}`
   - `POST /api/llm/deepseek/login` `{mobile,password,area_code?,label?}`
   - `POST /api/llm/deepseek/sms/send` `{mobile,area_code?}`（需要数美验证码时返回 `need_captcha`）
   - `POST /api/llm/deepseek/sms/login` `{mobile,code,area_code?,label?}`
   - `GET /api/llm/deepseek/status`
   - `GET/DELETE /api/llm/deepseek/sessions`

### 6.3 会话复用

- 表 `ds_web_sessions` 主键 `(provider_id, user_key)`。
- 复用条件：同 credential、同 system 签名、user 条数 = 已发送轮数 + 1、
  上一条 user 与记录的 `history_sig` 一致。
- 不满足则新建上游会话并 `_flatten(messages)` 重放；`session_invalid` 自动重建一次。
- 无 `user_key` 的一次性调用用完即删，避免账号历史膨胀。
- 启动时按 `ai.deepseek_max_sessions` / `ai.deepseek_session_ttl_days` 清理。

### 6.4 错误映射

| DeepSeek | Router kind | 行为 |
|---|---|---|
| 429 / rate_limited | `rate_limit` | 换 key + 冷却 |
| 401 / invalid_token | `auth` | 永久封禁 + 告警 |
| 403 / banned | `auth` | 永久封禁 + 告警 |
| session invalid | 适配器内重建一次 | 不换号 |
| 5xx | `server` | 换 key/model |
| 400 / 内容审核 | `bad_request` / `content` | 不重试 |

## 7. 测试

```powershell
venv\Scripts\python.exe -m pytest tests -q
```

新增测试：

- `tests/test_ai_safety.py`：24 类边界、紧急风险、越狱、输出泄漏、提示词。
- `tests/test_comment_ai.py`：草稿/发布/待审/高危跳过/公开拒绝/去重/自己的评论。
- `tests/test_ai_chat.py`：单会话、历史、重置、高危拦截、user_key 清洗。
- `tests/test_websearch.py`：HTML/Instant 解析、缓存、上下文格式化。
- `tests/test_deepseek_web.py`：PoW HAR 真值、SSE 文本/token、模型映射、
  错误分类、会话表、复用判定。

当前：**150 passed**。

## 8. 已知边界

- PC Web 没有独立「日常」端点；只能按作品流过滤。
- 评论发布依赖 bdms a_bogus 桥（Node + `protocol/abogus_bdms.js`）；桥不可用时
  退回 X-Bogus，写接口可能被 403。
- DeepSeek 网页端是单进程内存/会话模型；不要 `uvicorn --workers > 1`。
- 登录态过期后 `/api/me/*` 与评论扫描返回明确错误；需在账号页重新扫码/导入 cookie。
