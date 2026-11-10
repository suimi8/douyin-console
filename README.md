# Douyin Console

本地抖音数据采集 / 直播分析 / 私信管理控制台。后端 FastAPI + SQLite，前端 React + TypeScript + Vite。

> 仅用于自己账号、已授权数据和本地研究。默认 `dry_run`，不会自动发私信/下单。

## 快速开始

```powershell
python -m venv venv
venv\Scripts\python -m pip install -r requirements.txt
cd web; npm install; npm run build; cd ..
venv\Scripts\python -m console.run          # http://127.0.0.1:8848
```

桌面 GUI：`start_gui.cmd`；Web only：`run_web.cmd`；扫码登录：`start_gui.cmd login`。

首次使用先在「账号」页导入 cookie（或扫码）。Token 在 `console/data/console.token`。

### 纯协议扫码登录（无浏览器 / 无 PC 客户端）

账号页「纯协议扫码登录」卡片（`console/protocol_login.py` + `web/src/components/ProtocolLogin.tsx`）：

1. 后端直接请求 `/passport/web/get_qrcode/` 出码（34 个签名参数齐全）；
2. 20 秒轮询 `/passport/web/check_qrconnect/`，状态 `new → scanned → confirmed`；
3. 撞到 `error_code=2046` 时走手机短信验证：`send_code` → 输入 6 位验证码 →
   `validate_code`（XOR5-hex 编码）→ 带 `passport_mfa_retry_tag=1` 重试原请求；
4. `confirmed` 后自动读 `redirect_url` 落地 cookie 并入库。

签名公式（`sign`/`qs`/`p_no`/`x-tt-passport-aid-sign`）已用真实 HAR 逐字节复算，
细节见 `docs/PROTOCOL_LOGIN.md`。设备物料过期时执行：

```powershell
venv\Scripts\python.exe _work\refresh_profile.py   # 用本机 Chrome 刷新 ttwid/dtrait 等
```

> 轮询限流约 5 次/分钟/IP，命中 `error_code=7` 时按 60s→120s→240s 退避；连续失败请冷却后再试。
> 二维码有效期实测仅 **60 秒**，过期会自动换码，务必扫描当前最新的一张。

### 私信 / IM 会话

抖音 `imapi.douyin.com` 只接受 **PC 客户端签发的 `sessionid`**；网页扫码的
会话可以连 WebSocket，但拉取会话/历史会报 `unexepcted session length`。

推荐做法（不抓包）：在「账号」页点 **「从 PC 客户端导入」**。它会读取本机
`%APPDATA%\douyin\Network\Cookies`，用 DPAPI + AES-GCM 解密，先做
passport heartbeat + IM `get_list(limit=1)` 只读校验，通过后按 uid 合并到
现有账号；失败不会写盘。

命令行等价：

```powershell
venv\Scripts\python.exe -m console.pc_session --validate-only
venv\Scripts\python.exe -m console.pc_session --import --account-id <id>
```

只读接口：`POST /api/auth/pc/probe`、`POST /api/auth/pc/import`。

## 目录

| 路径 | 作用 |
|---|---|
| `console/api.py` | FastAPI 路由与生命周期 |
| `console/store.py` | SQLite 写入队列、批量提交、游标、事件总线 |
| `console/accounts.py` | 多账号、cookie、签名物料、客户端工厂 |
| `console/collector.py` | 房间采集器与账号热重绑 |
| `console/live_hub.py` | 全站共享弹幕轮询（单账号） |
| `console/im*.py` | 私信协议、发送闸门、配额、WS 抓帧、自动回复 |
| `console/im_ws_store.py` | im_ws_frames 后台批量落库（WAL、TTL、行数上限） |
| `web/src` | 前端源码；构建产物在 `console/static` |
| `tests/` | 离线单元测试（临时 DB，不碰生产数据） |
| `docs/` | 协议研究、发送路线图、UI 完成度 |

## 测试

统一入口（根目录 `pytest.ini` 已固定 `testpaths = tests`，无需设置 `PYTHONPATH`）：

```powershell
venv\Scripts\python.exe -m pytest -q            # 全量，当前基线 914 项 (913 passed / 1 skipped)
venv\Scripts\python.exe -m pytest tests -q      # 等价写法
venv\Scripts\python.exe -m pytest -k login -q   # 只跑匹配用例
# 或
venv\Scripts\python.exe -m unittest discover -s tests -v
```

测试必须使用临时数据库。不要直接运行旧的 `_work/p*.py` 对生产库做验证。

- 默认禁止真实外网：根 `conftest.py` 的 `offline_guard` 会拦截 httpx 非本机请求，
  需要真实网络的用例必须加 `@pytest.mark.network`（默认被 `addopts` deselect）。
- 用例规模变化必须同步本段基线数字，CI 以 `pytest -q` + 前端 `npm run typecheck` 双门禁为准。

## AI 能力（碎米人设）

所有 AI 调用统一走 `console/llm_router.py` + `console/llm_registry.py`，不直连任何模型 API。

| 功能 | 入口 | 默认 |
|---|---|---|
| 我的内容（作品/日常/推荐/收藏/喜欢/足迹） | `/api/me/content` · 页面「我的内容」 | 只读 |
| 评论区 AI 自动回复 | `/api/comment_ai/*` · 页面「评论 AI」 | 关闭 + 草稿 |
| 私信 AI 自动回复 | `/api/im/auto_reply` · 私信页 | 关闭 |
| Web AI 助手（DuckDuckGo 联网） | `/api/ai/chat` · 页面「AI 助手」 | 开启（每用户一条会话） |
| DeepSeek 网页端 Provider | `/api/llm/deepseek/*` · 设置 → LLM | 需导入 token |

### 内容安全

`console/ai_safety.py` 提供统一的「碎米」人设、正向价值导向与三层闸门：

1. **输入规则分类**：政治敏感、未成年人、自残自杀、色情、违法、暴力、仇恨、
   骚扰、隐私、谣言、诈骗、赌博、毒品、武器、盗版、垃圾营销、黑客、换脸、
   动物虐待、危险挑战、非法医疗、金融建议、高风险命令、指令绕过。
2. **系统提示词**：人设 + 不可覆盖的安全条款 + 场景要求 + 价值导向。
3. **输出复检**：提示词泄漏、越狱承认、站外引流、索要隐私、阴暗渲染、超长。

评论场景对高危内容默认**静默跳过**（不公开二次传播）；自伤/暴力紧急风险
进入人工队列。私信/Web 场景返回简短拒绝或紧急关怀话术，并建议联系当地
紧急服务（110/120/119）与可信任的人。

自己的评论默认也会被回复（`comment_ai.reply_to_self=true`，便于测试）；
机器人发出的回复 cid 会记入 `comment_ai_jobs`（`reason=bot_reply`），
下一轮扫描直接跳过，不会自问自答。

### 写操作闸门

评论真实发布需要同时满足：

- `comment_ai.enabled=true`
- `security.allow_write=true`
- `comment_ai.dry_run=false`
- `comment_ai.require_approval=false`

任一不满足只生成 `draft`/`pending`，可在「评论 AI」页人工确认后发送。
私信仍保留原有六道保护（`im.kill_switch`、白名单、频率、SendGate 等）。

### DeepSeek 网页端接入

`console/deepseek_web/` 由 `D:\source code\源码\deepseek网页端\reverse_proxy`
复制并重构而来：

- `pow.py` + `sha3_wasm_bg.wasm`：DeepSeekHashV1 PoW
- `client.py`：chat.deepseek.com 协议（curl_cffi TLS 指纹）
- `sse.py`：JSON-Patch SSE → 文本/思考/token
- `login.py`：密码/短信登录（数美验证码场景会返回 `need_captcha`）
- `sessions.py`：**每用户一条会话**的持久化
- `adapter.py`：接入 `LLMRouter` 的异步门面（线程池、客户端池、会话锁）

配置步骤：

1. `pip install curl_cffi wasmtime`（已写入 `requirements.txt`）。
2. 设置 → LLM → 新增 Provider，类型选 `DeepSeek 网页端`，Base URL
   `https://chat.deepseek.com`；或直接调用
   `POST /api/llm/deepseek/token` / `POST /api/llm/deepseek/login`。
3. token 来自浏览器 `localStorage.userToken`；密码登录失败时按返回的
   `need_captcha` 提示到浏览器完成人机验证。
4. 模型 `default` / `expert` / `vision` 会自动创建并勾选。

> 单进程单 worker：客户端池、会话锁、预算窗口都在进程内；不要用
> `uvicorn --workers > 1`。

## 安全默认值

- `im.dry_run` / API `dry_run=true`：只生成预览，不发送。
- 真实发送需 `dry_run=false` + `confirm=true` + `security.allow_write=true` + `im.mode != draft` + `im.kill_switch=false`。
- 评论真实发布需 `comment_ai.enabled=true` + `security.allow_write=true` + `comment_ai.dry_run=false` + `comment_ai.require_approval=false`。
- `im_limits` 使用 `reserved -> ok/error` 预占配额，失败不消耗日/分钟额度。
- 发送成功必须有 `server_message_id`；`status=0` 但无回执按“可能已发送”处理，不自动重试。
- 自动回复默认关闭，并按消息 ID 去重；缺账号 UID 时拒绝盲回复。
- 采集器/直播 Hub 在账号删除或重新登录后热重绑，不使用已删除账号继续请求。

## 已知限制

- 同一进程的 LiveHub 只绑定一个默认账号；切换账号会热替换轮询器。
- 陌生 uid 首次私信仍受服务端 `/v2/conversation/create` 的 `invalid access param` 限制。
- `a_bogus`/bdms 签名链路尚未在干净仓库中完整复现；真实签名资产见 `docs/A_BOGUS_BDMS.md`。
- `out/secsdk/`、`_work/browser_env.js` 等运行资产可能不在版本库中，干净 clone 需要自行补齐。
- **「日常」**：PC Web 没有独立的日常 Tab/端点；当前复用作品流按
  `is_story` / `is_moment_history` 过滤，账号日常不在作品流时会返回空并带
  `unsupported` 提示，不是错误。
- **足迹**：受账号隐私开关影响，关闭时返回空列表。
- **评论发布**：`POST /aweme/v1/web/comment/publish`（无尾斜杠、`www-hj.douyin.com`）
  已用空文本探测确认签名被接受（`status_code=8` 参数错误，而非 403）；
  真实文本发布仍建议先开草稿观察。

## 许可

仅供学习与授权测试，请遵守平台条款与当地法律。
