# 纯协议扫码登录（含 2046 短信二次验证）

> 2026-10-22 更新。目标：不依赖浏览器、不依赖 PC 客户端，直接走 passport HTTP 协议完成
> 「出码 → 扫码 → 手机确认 → 签发会话」，撞到 2046 风控时用手机号短信验证码通过。

## 一、链路

```
GET  /passport/web/get_qrcode/     ← 34 个签名参数（p_* + sign/qs/p_no/ts/msToken/a_bogus）
POST /passport/web/check_qrconnect/  ← 每 20s 轮询；status: new → scanned → confirmed
     ├─ 2046 → POST /passport/web/send_code/     （短信下发）
     │        POST /passport/web/validate_code/ （校验，XOR5-hex 编码）
     │        POST /passport/web/check_qrconnect/（带 passport_mfa_retry_tag=1 重试）
     └─ confirmed → GET redirect_url → 读 cookie jar（sessionid/sid_tt/sid_guard…）
```

## 二、四个签名公式（已用真实 HAR 逐字节复算验证）

| 项 | 公式 | 验证 |
|---|---|---|
| `qs` | 取 query 排序后前 10 个键，`",".join(keys)` 每个 byte XOR 5 转 hex | ✅ 与抓包一致 |
| `sign` | `sha256( a + "&" + b + "&app_key=163e7ce78d58971a41f5b969996d85c2" )`，a=10 个 query 原值，b=body 按 key 排序、值 URL 解码 | ✅ 与抓包一致 |
| `p_no` | `sha256("p_bd=…&p_ca=…&p_ts=…&p_ver=…&p_zt=…&passport_jssdk_version=…")`，`p_ts` 毫秒时间戳每请求刷新 | ✅ |
| `x-tt-passport-aid-sign` | `HKDF-SHA256(app_key, salt=ts)` 派生 key，再 `HMAC-SHA256("aid=6383&path=<端点路径>&ts=<ts>")`；`ts` = UTC 当日 12:00 秒级时间戳 | ✅（get_qrcode / check_qrconnect 分别对 path） |

`a_bogus`：`protocol/abogus_bridge.py` 调真实 bdms 1.0.1.19 SDK，对「最终 URL + 最终 body」逐请求现算。

## 三、本次修复的关键点

1. **出码请求补全签名参数**：此前 `get_qrcode` 只发 20 个基础参数，虽然能出码，但 token 可能被服务端标记为"环境不完整"，在手机确认时返回 `2156 系统繁忙`。现在出码与轮询使用同一套 34 参数。
2. **`biz_trace_id` 全会话复用**：真实抓包里 `get_qrcode` 与所有 `check_qrconnect` 的 `biz_trace_id` / `x-tt-passport-trace-id` 是同一个值（如 `4ccac3ac`）。旧实现每次轮询换新值。
3. **`msToken` 不再丢弃**：旧实现 `q.pop("msToken")`，导致 a_bogus 与实际 URL 不一致。现在使用 `console/data/mstoken.json` 的有效 token。
4. **保留 `x-tt-session-dtrait` / `x-tt-passport-verify-portrait`**：旧实现主动 pop 掉了这两个真实请求必带的头。
5. **MFA 的 `biz_trace_id` 复用 + `code` 插入位置**：`validate_code` 的 `code` 必须插在 `std_verify_way` 之后、`is6Digits` 之前（影响 a_bogus），旧实现加在末尾。
6. **设备物料刷新**：`_work/refresh_profile.py` 用本机 Chrome 真实访问 douyin.com，导出新鲜
   `ttwid / s_v_web_id / odin_tt / bd_ticket_guard_* / __ac_signature / passport_csrf_token`，
   并监听真实 XHR 抓取 `x-tt-session-dtrait`，写回 `console/data/protocol_profile.json`（自动备份）。

## 四、2046 短信验证（协议细节，已对真实抓包验证）
- Query：`passport_jssdk_version=5.1.2&passport_jssdk_type=lite&is_from_ttaccountsdk=1&aid=6383&language=zh&account_app_language=zh-CN&new_authn_sdk_version=1.0.0.428-web&device_platform=web_app&biz_trace_id=<复用>&msToken=<复用>`
- Headers：`x-tt-session-dtrait`、`x-tt-passport-csrf-token`、`x-tt-passport-trace-id`、`x-tt-passport-verify-portrait=<std_verify_flow_id>`、`x-secsdk-csrf-token: DOWNGRADE`；**不带** aid-sign / web-sdk-version
- Body：`mix_mode=1&type=3737&encrypt_uid=…&verify_ticket=&copywriting_key=qr_connect&ies_safety_diversion_tag=mfa&new_verify_flow=&std_verify_flow_id=…&std_verify_scene=account_login&std_verify_template=ato_web&std_verify_token=…&std_verify_type=MFA&std_verify_way=mobile_sms_verify&[code=…]&is6Digits=1&aid=6383&new_authn_sdk_version=1.0.0.428-web`
- `code` 编码：UTF-8 每字节 XOR 5，`toString(16)` 不补零（6 位数字 → 12 字符 hex）
- 校验成功响应：`{"data":{"ticket":"VTI…"}}`，同时响应头 `x-tt-passport-mfa-token` / `d_ticket` / `x-ms-token` 需落 cookie
- 之后重发 `check_qrconnect`：body 前 6 个基础字段 + `passport_mfa_retry_tag=1` + 6 个 `std_verify_*`；`sign` 只覆盖前 6 个基础字段

## 五、使用

```powershell
# GUI：账号页 → 「纯协议扫码登录」→ 生成二维码 → 手机扫码
start_gui.cmd

# 或命令行
venv\Scripts\python.exe -m console.auth_qr_browser   # 浏览器通道（备用）
venv\Scripts\python.exe -m console.desktop --path /accounts
```

环境物料过期时先刷新：

```powershell
venv\Scripts\python.exe _work\refresh_profile.py
```

## 六、a_bogus 必须绑定真实 Cookie（2026-10-22 定位的关键坑）

实测结论（`_work/test_abogus_cookie*.py`）：

1. **a_bogus 把 `document.cookie` 签进结果**：同一 URL/body，换 cookie → a_bogus 完全不同；
   cookie 的**顺序和空格**也影响结果。
2. 旧实现用 `ABogusSigner()`（空 cookie）签名，请求却带着完整 cookie → 签名与请求不一致，
   服务端把请求判成异常客户端，表现为**轮询 2–3 次就 `error_code=7`**。
3. 修复后（用请求同一个 cookie 串签名）连续 8 次轮询无 `ec=7`，证明这条链路是主因。

实现要点：

- `_cookie_header(session, profile)` 构造将要发送的 Cookie 头（profile 在前、session 覆盖）；
- `_send()` 用**空 jar + 显式 `Cookie` 头**发请求（实测 libcurl 在空 jar 时会原样发送；
  一旦 jar 有 cookie 就会覆盖我们的头），响应 `Set-Cookie` 通过 `r.cookies` 回填 session；
- 签名与请求共用**同一个 cookie 串**，保证字节级一致。

## 七、限流与 msToken 轮换（2026-10-22 实测）

`check_qrconnect` 命中 `error_code=7 访问太频繁` 的实测特征：

- 修复签名前：2–3 次轮询即触发；修复后：连续 8 次正常；
- 仍存在**滚动窗口**限额（约 8–10 次 / 3 分钟），跨会话累计；
- 正确姿势：**信号驱动**——出码后零轮询，用户确认后再一次性抓 2–3 次
  （`_work/signal_qr.py`）。


**msToken 必须逐请求轮换**：服务端每个响应都带 `x-ms-token`（下一轮 token），
真实 SDK 会把它写回下一次请求。旧实现全程复用同一个 msToken，属于明显的
「非真实客户端」特征，可能同时影响限流判定与 2046/2156 风控。
现已实现 `_rotate_ms_token()`：每次响应后更新 `session.ms_token` 与 query 里的 `msToken`。

## 七、二维码有效期

实测 `get_qrcode` 返回 `expire_time = p_ts + 60s`，即**二维码只有 60 秒**。
过期后 `check_qrconnect` 的响应会直接带新的 `token` + `qrcode`（不需要重新出码请求），
实现里已就地续期。


## 八、风控自动兜底：二维码 → 手机号登录（2026-10-22）

产品要求（分发后高可用）：**二维码通道撞风控时，自动切换手机号 + 短信验证码登录，并明确告知用户。**

实现：

- `console/protocol_login.py`：轮询命中 `2046 / 2156 / 4031` 时
  - 设置 `fallback_sms = True`、`risk_reason = "ec=… <description>"`
  - `status = "risk"`、`message = "检测到风控（<ec>），已自动切换为手机号登录"`
  - 停止轮询（不再硬扛）
- `public()` 把 `fallback_sms` / `risk_reason` 透传给前端
- `web/src/components/ProtocolLogin.tsx`：
  - 顶部显示醒目提示「检测到风控，已自动切换为手机号登录」+ 具体错误码
  - 直接展示「手机号 + 短信验证码」表单（发送验证码 / 输入 6 位码 / 登录）
  - 成功后自动调用 import 入库并刷新账号列表
- 接口：`POST /api/auth/protocol/sms/start | sms/send | sms/login`

回归测试：`tests/test_protocol_login_flow.py` 里
`test_risk_2046/2156/4031_switches_to_sms` 三个用例（mock passport 返回对应错误码）。

## 九、TicketGuard 逆向结论（2026-10-22，桌面端抓包 + 页面 SDK 驱动）

- 桌面端 `E:\douyin` 的登录走同一套 web passport 接口，敏感步骤（`send_code` / `sms_login`）
  需要 `bd-ticket-guard-*` 请求头 + `bd-web-sign-page-guard` cookie。
- 该证明由页面 JS（`window.securitySDK`）现场计算，**重放旧值会返回 2156**（实测 4 组对照全失败）。
- 把 SDK 搬到 Node：`_work/tg_harness.js` 已能加载 chunk 90775 的模块 357163
  （导出 `SecureSDK/createSecureInstance`），但实例化需要异步 chunk（webpack `r.e`），
  runtime 里没有 chunk 映射表，暂未跑通。
- **可行方案（已验证）**：Python 造签名 query + 页面内 `fetch` 让官方 SDK 补 ticket-guard，
  `send_code` 实测返回 `mobile_ticket` 成功；`sms_login` 实测返回 2046 MFA 参数
  （`sms_code_key` / `std_verify_token` / `template=ato_without_sms_upsms_pwd`）。
- 客户端连续 5 次扫码登录均无 2046：**2046 取决于设备是否被信任**，App 有长期设备身份，
  新设备/新 profile 会触发。

## 十、强验证（人脸 / 原设备扫码）与扫码验证兼容（2026-10-22）

### 现状

某些账号在网页端做短信登录时，2046 之后**不提供短信验证**，只给两个选项：

- 手机刷脸验证（需本人）
- 使用原设备扫码

此时 `sms_login` 返回 2046，`verify_ways` 里只有强验证方式。**协议侧无法自动化**（人脸需要摄像头/活体，
原设备扫码需要另一台已登录设备）。

### 已实现的兼容策略

1. `protocol_sms.login()` 解析 2046 的 `verify_ways`：
   - 若只含 face/device/scan → 返回 `only_strong_verify=true` + 明确 hint
2. 前端（`ProtocolLogin.tsx`）在强验证时：
   - 不再展示"发送安全验证码"（避免无效短信）
   - 展示说明 + **「打开官方页面完成验证」** 按钮（调用 `POST /api/auth/live/start`）
3. 官方页面（`console/auth_live.py`，可见 Chrome）支持任意验证方式：
   扫码、短信、滑块、**人脸**、**原设备扫码**；完成后自动导出 cookie 并入库。

### 后续可做（需一次抓包）

若要纯协议支持"使用原设备扫码"：

1. 用 `_work/capture_web_login.py` 打开官方登录页（新 profile）
2. 走到身份验证弹窗 → 点「使用原设备扫码」
3. 抓包会记录该二维码的获取/轮询接口（预计形如 `/passport/web/...verify...qrcode`）
4. 拿到后用同样的"页面证明"通道实现轮询，UI 展示二维码并等待确认

### 另一个已发现但未接入的接口

`POST /passport/ticket_guard/get_client_cert/`（TicketGuard 证书签发）——
页面初始化时会调用，可作为"设备可信度"增强手段，后续接入后可能减少 2046 触发。
