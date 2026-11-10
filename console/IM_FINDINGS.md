# 抖音私信(IM)协议逆向结论

> 抓包时间: 2026-10-17 · 样本: 用户手动发送 1 条私信后的本地缓存差分
> 证据来源: `_work/snap_im/{before,after}` 差分 + pcim 微前端 JS bundle 静态分析

## 1. 架构结论(最重要的一条)

**私信发送不是普通的 Web HTTP 接口。** IM 是一个 ByteDance 通用 IM SDK 微前端
(`douyin-social-cdn/pcim`),它在浏览器侧完成协议编解码, 但 **传输层的 base URL /
WebSocket URL / token 由桌面客户端的 native 层通过 JSB 桥注入**:

```js
e.prototype.sendMessageToNative = function (msg) { ... }   // 1323.522c9c37.js
// JSB 调用包: { func, params, JSSDK, __msg_type:"call", namespace, appID, __callback_id }
```

因此 JS bundle 里**不存在** IM 的域名常量 —— 这不是抓包失败, 而是设计上就如此。

## 2. 已完整还原的内容

### 2.1 端点路径表 (49 条, 来自 4187.2096e141.js)

| 路径 | 用途 |
|---|---|
| `v1/message/send` | **发送消息** |
| `v1/message/get_by_user` | 拉取与某人的消息 |
| `v2/message/get_by_user_init` | 首次同步 |
| `v1/message/get_user_message` | 用户消息 |
| `v1/message/get_by_conversation` | 按会话拉取 |
| `v1/message/delete` / `recall` / `set_property` | 删除/撤回/属性 |
| `v1/message/modify_ext` | 修改扩展 |
| `v1/conversation/create` (v2) | 创建会话 |
| `v1/conversation/get_list` | 会话列表 |
| `v2/conversation/get_info` / `get_info_list` | 会话信息 |
| `v3/conversation/mark_read` / `get_read_index` / `get_min_index` | 已读与游标 |
| **`v1/conversation/get_ticket`** | 取会话 ticket —— ⚠ **仅 web 通道**；桌面通道该路径返回 JSON 信封（非 protobuf），票从会话对象取，见 **附录 N** |
| `v1/conversation/participants_list` / `add` / `remove` / `leave` / `update_participant` | 参与者管理 |
| `v1/conversation/dissolve` | 解散 |
| `v1/account/online` / `offline` | 在线状态 |
| `v1/client/ack` / `input_status` / `user_action` | 客户端行为 |
| `v1/media/get_upload_token` / `get_urls` | 媒体上传 |
| `v1/stranger/*` (6 条) | 陌生人消息 |
| `v1/broadcast/send_message` / `recv_message` | 广播 |
| `v1/voip/create` / `call` / `update` | 音视频 |
| `v1/channel/heartbeat` | 心跳 |
| `v1/config/get` | 配置下发 |
| `v1/profile/get_info` | 资料 |

路径以 IMCMD 数字码做多路复用 (如 300=get_list, 301=get_by_conversation,
400=online, 401=offline, 603=delete, 608=get_info, 609=create, 610=get_info_list,
611=get_by_favorite, 612=get_by_top)。

### 2.2 发送请求体 (protobuf)

```protobuf
message SendMessageRequestBody {
  string  conversation_id       = 1;   // tag 10
  int32   conversation_type     = 2;   // tag 16
  int64   conversation_short_id = 3;
  bytes   content               = 4;   // 消息体 (文本/自定义二进制)
  map     ext                   = 5;
  int32   message_type          = 6;
  string  ticket                = 7;   // 会话 ticket；桌面通道从会话对象取（附录 N），不走 2005
  string  client_message_id     = 8;   // 客户端幂等 ID
  repeated ... mentioned_users   = 9;
  bool    ignore_badge_count    = 10;
  RefMessageInfo ref_msg_info    = 11; // 引用回复
}
```

**外层信封** `RequestBody` 把子请求按 IMCMD 号放在对应 field:
`send_message_body` = **field 802** (tag 6418)。

### 2.3 发送响应体

```protobuf
message SendMessageResponseBody {
  int64  server_message_id = 1;
  string extra_info        = 2;
  int32  status            = 3;
  string client_message_id = 4;   // 回显, 用于对账
  int64  check_code        = 5;
  string check_message     = 6;
}
```

### 2.4 鉴权

四种模式:
- `AuthType.SESSION_AUTH`
- `AuthType.TOKEN_AUTH`
- `AuthType.PASSPORT_CERT_AUTH`
- `AuthType.CERT_AUTH`

**ticket 机制**: 每个会话有独立 ticket,发送前必须带上。
服务端返回 `InvalidTicket` 时, SDK 会自动 `refreshTicket()` 并重试一次
(`isRetryReq` 标记防止死循环)。
`InvalidToken` / `ExpiredToken` 则触发 session 刷新并走 HTTP 重发。

### 2.5 传输层

- **WebSocket 为主**, HTTP 为辅: 请求参数 `forceHttp` / `maxWsRetryTimes` /
  `maxHttpRetryTimes` / `useBeacon`
- 失败分类体系: `rate_limit` / `auth` / `quota` / `server` / `timeout` /
  `network` / `bad_request` / `content` / `budget`
- `auth` 与 `quota` 属**永久性**失效(与 LLM key 的 401/403 处理一致)

### 2.6 web 侧独立命名空间

抓包中另有两个 web IM REST 端点(base `https://www-hj.douyin.com`):
```
/aweme/v1/web/im/spotlight/relation/
/aweme/v1/web/im/user/active/update/
```
属于" spotlight / 活跃状态"业务, **不是**消息收发通道。

## 3. IM 服务端已定位并实测

### 3.1 Base URL

`https://imapi.douyin.com` —— 来自 TTNet 服务器列表
(`TTNetCache/prefs/local_prefs.json` 的 alt-svc/H2 server 列表, 与 `www.douyin.com`、
`www-hj.douyin.com`、`p3.douyinpic.com` 等并列)。

### 3.2 端点实测(2026-10-17, 本账号)

`Content-Type: application/x-protobuf`, 响应是 protobuf 信封:

```
Response { cmd=1, sequence_id=2, status_code=3, status_msg=4, ?=5, ?=6, log_id=7 }
```

| 请求 | 结果 |
|---|---|
| `GET /v1/nonexistent_xyz` | `status=4 "empty body"` (路由已识别, 只是缺 body) |
| `GET /v1/conversation/get_list` | `status=4 "empty body"` |
| `POST /v1/conversation/get_list` 无 token | `status=500 "empty token"` |
| `POST` + `token=sessionid` | **`status=1 "crc32 check not pass for <token>"`** |
| `POST` + `token=sessionid_ss` | 同上 |

服务端会回显收到的 token 并做 CRC32 校验。已尝试 40 余种常见
`<value><sep><crc32>` 组合 (sessionid / sid_tt / passport_csrf_token / ttwid ×
`_ : - = ,` × dec/hex8/hex), **全部失败**。

### 3.3 SDK 默认配置(证明 token/apiUrl 由 native 注入)

```js
{ appId:0, token:"", deviceId:"", userId:"", biz:"",
  apiUrl:"", frontierUrl:"",           // ← 两者都空, 运行时注入
  fpId:89, appKey:"e0f82475ab9dbf5717d18b4a9c0d7fd0",
  service:2, method:1,
  authType: AuthType.TOKEN_AUTH, inboxType:[0],
  devicePlatform:"web", timeout:2000, pullInterval:30000,
  maxMessageCount:1000, enableServerConfig:false }
```

bundle 内**不存在** crc32 实现, 印证 token 由 native 生成。

## 3.5 长连接端点 (实测)

| 端点 | 结果 |
|---|---|
| `https://imapi.douyin.com/ws/v2` | 路由已识别 (返回 protobuf 空 body 信封) |
| `https://frontier-pc.douyin.com/ws/v2` | **`400 invalid app id`** ← 真正的长连接入口 |
| `https://frontier-pc.douyin.com/v1/...` | 404 (只有 /ws/v2) |

`frontier-pc.douyin.com` 与 `imapi.douyin.com` 一起出现在
`douyin_app_config` 的 `enableCertificateVerifyHostList` 中。

app id 不在 query 里 —— SDK 的 `sendByWs` 把 headers 放在**帧内**:

```js
Frame.create({ service:2, method:1,
               headers: Object.entries(n).map(([k,v]) => ({key:k, value:v})),
               seqid, logid, payload_type:"pb", payload: <Request protobuf> })
```

所以 URL 固定, `app_id` / 鉴权都走帧头。

## 3.6 关键发现:发送需要 native 安全签名

从 `Local Storage/leveldb/003843.log` 读到官方配置:

```json
"secure_sdk_config": { "aid": 6383, "certType": "cookie",
  "consumerPathList": ["/2/user/info/", "/aweme/v1/report/submit",
                       "/webcast/user/report/commit",
                       "/v1/message/send"],
  "scene": "web_protect", "signVersion": 2 }

"secure_sdk_enable_dTrait": { "aid": 6383,
  "consumerPathList": ["/v1/message/send"] }

"bd_ticket_intercept_rules": [ {"mode":"skip","value":["/ws/v2","/ws/v2/"]},
                               {"mode":"full","value":["/"]} ]
"enable_bd_ticket": false,  "enable_bd_ticket_new": true
```

**结论**:

| 能力 | 需要什么 | 状态 |
|---|---|---|
| 读取对话列表 / 消息记录 | token | 仅缺 token |
| **发送消息** | token **+ bdms secure-SDK 签名 + dTrait 设备指纹签名** | 双重 native 依赖 |

`/v1/message/send` 被列入 secure-SDK 的 `consumerPathList`, 意味着**每次发送**
都要 native 计算安全签名 —— 与 aweme 的 `a_bogus`/`msToken` 同一族问题,
但签名在 `main.dll` / MSSDK(native) 而非 JS。

`bd_ticket` 对 `/ws/v2` 走 `skip`, 即长连接本身不需要 bd_ticket。

## 3.7 为什么 CDP 读不到

主进程命令行**确实**带有 `--remote-debugging-port=9333`:

```
"E:\douyin\Douyin.exe" --remote-debugging-port=9333
```

但端口未监听 —— 字节在 Electron 层禁用了 DevTools HTTP server。
`douyin_app_config` 里虽有 `"enableDebugger": true`, 但不是这个开关。

## 4. 鉴权已破解 —— 无需 native token

**关键错误更正**: 之前一直传 `auth_type=0`。从 SDK 取到真实枚举:

```js
AuthType = { UNKNOWN_AUTH:0, SESSION_AUTH:1, TOKEN_AUTH:2,
             CERT_AUTH:3, PASSPORT_CERT_AUTH:4 }
```

| auth_type | 结果 |
|---|---|
| **1 = SESSION_AUTH** | ✅ **status=0, 仅需 cookie** |
| 4 = PASSPORT_CERT_AUTH | ✅ status=0 |
| 2 = TOKEN_AUTH | ❌ `empty token` / `crc32 check not pass` |
| 0 = UNKNOWN_AUTH | ❌ `empty token` |

**结论: 查询功能完全不需要 native token / Frida / WebSocket。**

### cmd 号的坑

路径表里的 IMCMD 与 HTTP 实际可用 cmd **不一致**。服务端 `/v1/config/get` 下发
`forceHttpCmd` 清单:

```
[2048, 2018, 2002, 2017, 2037, 301, 610, 2041, 200, 615, 2040, 2039,
 603, 2047, 2043, 2046, 1006, 1001, 2006, 650, 605, 203, 2025, 2027, 2050]
```

- 会话列表必须用 **cmd=2006**, 用路径表里的 `300` 会返回 RPC 框架的
  JSON 空壳 `{"BaseResp":{},"Header":{},"Method":0,"Service":0}`。
- **cmd=100 (SEND_MESSAGE) 不在清单内** → 发送只能走 WebSocket。

### 会话 ID 格式

```
conversation_id = "1:<selfUid>:<peerUid>"
例: 1:78385063547:902058372244155
```
同时服务端主要认 `conversation_short_id` (会话列表返回)。

### 响应字段路径 (实测确定)

```
body[1] = repeated conversation
  conv[1]   = short_id info { 2: short_id }
  conv[6]   = ParticipantsPage { 1: repeated participant }
              participant[1] = user_id
              participant[5][13][8] = sec_uid
  conv[50]  = core_info { 4:create_time, 12:self_uid, 18:update_time,
                         42:ext_map }
```
取"对方"要遍历 participants 挑 `uid != self_uid`, 不能取第一个。

## 5. WebSocket 路线实测 —— **已否决**

先前从客户端配置推断 `/ws/v2` 是 `bd_ticket` 的 `skip` 路径, 因此可能免 native 签名。
**该推断经实测不成立。**

### 实测结果 (只读探测, 未发送任何消息)

| 目标 | 结果 |
|---|---|
| `wss://frontier-pc.douyin.com/ws/v2` | **HTTP 400 `invalid app id`** |
| 同上 + `app_id` 在 query / `app-id` 头 / `x-app-id` 头 / `Appid` 头 | 全部 400 |
| 同上 + subprotocol (`im`/`6383`/`douyin`/`tt.im`/`frontier`) | 全部 400 |
| `wss://imapi.douyin.com/ws/v2` | HTTP 200, 但返回的是 protobuf `empty body` 信封 —— **没有完成 WS upgrade**, 说明该主机把 `/ws/v2` 当普通 RPC 端点处理 |

`invalid app id` 与 app_id 的放置方式和取值都无关 (试了 4 种 header 名 + 5 种 query
参数名 + 6 个 app_id 取值)。

### 结论

`/ws/v2` 的握手需要 **native 层握手凭据**, 纯 cookie 无法建立连接。

因此两条发送路线都被 native 挡住:

| 路线 | 阻塞原因 |
|---|---|
| HTTP `/v1/message/send` | 需要 bdms + dTrait native 签名 (`secure_sdk_config.consumerPathList`) |
| WS `/ws/v2` | 需要 native 握手凭据 (实测 400) |

**P5-b 真实发送在纯 Python 侧不可达。** `console/im_send.py` 保留了完整的帧构造
与三层闸门实现 —— 协议侧已就绪, 缺的只是 native 凭据。若将来逆向出握手凭据,
填进 `IMSender` 即可打通, 无需改动上层逻辑。

`console/im.py` 已实现并实测:

| 功能 | 状态 |
|---|---|
| SESSION_AUTH 鉴权 | ✅ |
| 会话列表 (含分页) | ✅ 实测 10 条真实会话, peer_uid/sec_uid 正确 |
| conversation_id 构造 | ✅ |
| 服务端能力清单 | ✅ (raw) |
| 按 uid 拉消息 | ✅ 接口通 (返回空数据) |
| 按会话拉消息 | ⚠️ 参数映射未完成 (`conversation not found`) |
| **发送消息** | ❌ cmd=100 不支持 HTTP + 需 native 签名 |

## 5. P5 可行性结论

| 要素 | 状态 |
|---|---|
| Base URL | ✅ `https://imapi.douyin.com` |
| 全部端点路径 (49 条) | ✅ 含 IMCMD 码 |
| 信封结构 (两层 protobuf) | ✅ 完整 field 号 |
| 会话列表请求体 schema | ✅ |
| 按会话拉消息请求体 schema | ✅ |
| 发送请求体 schema | ✅ |
| ticket 机制 | ✅ |
| 错误分类 | ✅ 9 类 |
| 传输层 (WS + HTTP 回退) | ✅ 已知 |
| **token** | ❌ **唯一阻塞项** |
| WebSocket URL (frontierUrl) | ❌ 随 token 一并从 native 取 |

## 6. 已产出的工具

| 文件 | 用途 |
|---|---|
| `_work/im_snap.py` | before/after 快照 + sha256 差分 |
| `_work/im_find.py` | 正则扫 IM 路径与 URL |
| `_work/im_js_fetch.py` | 取回并检索 pcim bundle |
| `_work/im_ctx.py` | 提取指定符号上下文 |
| `_work/im_transport.py` | 搜传输层/域名/鉴权线索 |
| `_work/im_schema.py` | 提取 protobuf schema |
| `_work/im_envelope2.py` | **提取完整信封 field 号表** |
| `_work/im_req.py` | Request 信封 wire + HTTP 实现 |
| `_work/im_live.py` | **实况查询探针 (含 protobuf 编解码)** |
| `_work/im_token.py` | token CRC32 格式探测 (40+ 组合) |
| `_work/im_probe2.py` | 端点与错误信封解码 |
| `_work/im_entry.py` | 解析 Chromium 缓存条目 |

## 7. 附录:完整信封 field 号表

内层 `RequestBody` (外层 `Request.body` = field 8):

| field | tag | 名称 |
|---|---|---|
| 100 | 802 | send_message_body |
| 200 | 1602 | messages_per_user_body |
| 203 | 1626 | messages_per_user_init_v2_body |
| 211 | 1690 | get_message_by_id_body |
| 301 | 2410 | messages_in_conversation_body |
| 302 | 2418 | get_messages_checkinfo_in_conversation_body |
| 603 | 4826 | delete_conversation_body |
| 604 | 4834 | mark_conversation_read_body |
| 605 | 4842 | conversation_participants_body |
| 609 | 4874 | create_conversation_v2_body |
| 610 | 4882 | get_conversation_info_list_v2_body |
| 613 | 4906 | batch_mark_read_body |
| 614 | 4914 | dissolve_conversation_body |
| 650 | 5202 | conversation_add_participants_body |
| 651 | 5210 | conversation_remove_participants_body |
| 652 | 5218 | leave_conversation_body |
| 654 | 5234 | mget_conversation_participants_body |
| 701 | 5610 | delete_message_body |
| 702 | 5618 | recall_message_body |
| 705 | 5642 | modify_message_property_body |
| 901 | 7210 | get_conversation_core_info_body |
| 921 | 7370 | set_conversation_setting_info_body |
| 1000–1006 | 8002–8050 | stranger 系列 |
| 2000 | 16002 | participants_read_index_body |
| 2001 | 16010 | participants_min_index_body |
| 2005 | 16042 | **get_ticket_body** |
| 2006 | 16066 | **get_conversation_list_body** |
| 2010 | 16082 | client_ack_body |
| 2017 | 16138 | get_configs_body |
| 2018 | 16146 | unread_count_report_body |

> ⚠ 上表是 **cmd → body 名**。**请求路由不是自造名**：桌面通道若发 `/v1/get_configs`、
> `/v1/get_ticket` 这类自造路径，会得到 `status_code=500 / error_desc='StatusCodeRouteNotFound'`
> （已实测）。真实路由表见 **附录 N**。

外层 `Request`:

| field | 类型 | 名称 |
|---|---|---|
| 1 | int32 | cmd |
| 2 | int64 | sequence_id |
| 3 | string | sdk_version |
| 4 | string | **token** |
| 5 | int32 | refer (=1) |
| 6 | int32 | inbox_type |
| 7 | string | build_number |
| **8** | RequestBody | **body** |
| 9 | string | device_id |
| 10 | string | channel |
| 11 | string | device_platform |
| 12 | string | device_type |
| 13 | string | os_version |
| 14 | string | version_code |
| 16 | int32 | config_id |
| 18 | int32 | auth_type |
| 21 | string | biz |
| 22 | string | access |
| 23 | string | ts_sign |
| 24 | string | sdk_cert |
| 25 | string | reuqest_sign |
| 103 | string | iter_version |
| 104 | int64 | timestamp |
| 110 | int32 | pdes_version |

WebSocket 帧: `Frame{service=2, method=1, headers[], seqid, logid, payload_type:"pb", payload}`

---

# 附录 A: 发送通道实测 (2026-10-17)

本附录记录对"发送"这件事的**实测**结果, 推翻本文件前面两处基于配置的推断。
方法: 所有探测都用**不存在的 peer_uid=0** 构造 conversation_id, 消息在物理上
无法投递给任何真人, 因此可以安全地把请求打到服务端。

## A.1 HTTP cmd=100 是服务端识别的, 不是死路

`POST https://imapi.douyin.com/v1/message/send`, 信封按 §2.2 构造:

| 探测 | status | msg |
|---|---|---|
| 基线 (cmd=100, 空 body) | 1 | `invalid access param` |
| cmd=**99999** (故意瞎编) | 0 | (空) |
| cmd=2006 (在 forceHttpCmd 内, 错误路径) | 0 | (空) |
| cmd=2006 正确路径 | 0 | `OK` |

**结论**: 瞎编的 cmd 返回 status=0 空 (未知 cmd 直接放过), 而 cmd=100 返回
一条**专门的**错误 —— 说明服务端确实识别 cmd=100 并进入了它的处理器。

> 修正 §3.6 的推断: "cmd=100 不在 forceHttpCmd 清单所以必须走 WS" **不成立**。
> `forceHttpCmd` 是客户端路由表, 不是服务端白名单。

## A.2 拒绝发生在 access 层, 与业务字段无关

15 组参数消融全部返回同一句 `invalid access param`, 包括:

- 只带 conversation_id
- 全字段 + 空 ticket / 全字段 + 垃圾 ticket
- 不带 conversation_id / **完全空 body**
- 不同 conversation_id 格式 (`0:1:0:0` vs `1:0:0`)
- 带 ext map / mentioned_users / ref_msg_info

**结论**: 这不是字段校验错误, 而是 access(签名)校验。body 怎么改都不影响。

## A.3 access 载荷是信封里 LZ4 压缩的 protobuf

往信封 field 12..40 逐个塞垃圾串, 只有三个字段触发服务端解压:

| field | 塞垃圾串 | 塞合法 LZ4 block |
|---|---|---|
| **15** | 500 `lz4: invalid source or destination buffer too short` | **通过解压** → status=1 `invalid access param` |
| 17 | 同上 | 仍 500 (期望别的容器格式) |
| 19 | 同上 | 仍 500 |

field 15 用合法 LZ4 后 lz4 错误消失, 说明**该字段确实是 LZ4 压缩的签名载荷**,
且格式正确。17/19 期望不同容器(可能是嵌套结构或多段拼接)。

这三个字段号不在 §末尾的 Request 字段表里 —— 那张表缺了这三行。

## A.4 HTTP 路线不需要 HTTP 层的 bdms/dTrait header

试过这些 header, 报错全部不变:
`bdms` / `bd-ticket` / `d-trait` / `dtrait` / `x-dtrait` / `x-tt-bdms` /
`sec-sdk-version` / 三者同时。

**结论**: access 参数走**信封字段**, 不走 HTTP header。

## A.5 真实抓包里没有可抄的发送请求

`out/mitm/douyin_8080.flow` (13.87 GB) 全文扫描:

| 检索 | 命中 | 性质 |
|---|---|---|
| `imapi.douyin.com` | 9374 | **全在 JS/HTML 字符串里** |
| `POST /v1/... HTTP/1.1` | **0** | 抓包期间没有任何真实 IM API 请求 |
| `/v1/message/send` | 2 | 都在 JS 配置数组里 |
| `/ws/v2` | 11 | 都在 JS 字符串 `src-wss` 等 |

所以没有现成报文可对照。

## A.6 官方 SDK 的真实形态 (从 JS bundle 读到)

```js
// www.douyin.com 的 IM SDK 初始化
let o = await Promise.all([n.e("90775"), n.e("73963")])   // 两个懒加载 chunk
        .then(n.bind(n, 753437)).then(e => e.SecureSDK);
o.disableTccConfig(!0);
e && e.aid && o.setConfig(e);          // e = secure_sdk_config
o.setConfig({aid:6383, scene:"login", certType:"header", ...});
o.setWebId(user_unique_id, 6383, p);
o.setLoginStatus(_);
o.start();
o.startDTrait({aid:6383, webId:...}, {useBuildIn:!0});    // ← 关键
```

并且官方 `consumerPathList` 里确实含 `/v1/message/send`。

**关键发现**: `startDTrait(..., {useBuildIn: true})` —— dTrait 有 **JS 内置实现**,
不一定只能靠 native DLL。

签名实现位于**两个独立懒加载 chunk (90775 / 73963)**, 主 bundle 里只有调用方。
这两个 chunk 在抓包里被下载过(90775 命中 39 次 / 73963 命中 45 次 / 模块
753437 命中 9 次), 但需要按 URL 定位其响应正文才能取到。

## A.7 通往真实发送的两条路

| 路线 | 做法 | 难度 |
|---|---|---|
| **A. 跑官方 SDK** | 按 `protocol/bogus_bridge.js` 的常驻服务模式, 在 Node 里加载 90775/73963 chunk, 调 `startDTrait(useBuildIn)` + `start()`, 拿到签名后喂给 Python 发送层 | 中 (基础设施现成, 但要 shim window/document/localStorage) |
| **B. 移植算法** | 把 chunk 里的 dTrait 签名逻辑反编译/翻译成 Python | 高 (minified + 可能 WASM) |

A 明显更优 —— 官方 SDK 自己会处理设备指纹采集, 反而是移植最脆弱的部分。

## A.8 当前真实发送的状态

**仍未打通。** 卡点是 A.3 定位到的三个 LZ4 载荷的内容 —— 那正是 native/SDK
签名本身。在拿到能算出这三个字段的 SDK 之前, 任何请求都会停在
`invalid access param`。

安全状态: 全程未发送任何消息到任何会话; 探测用的 peer_uid=0 不存在。

---

# 附录 B: 在 Node 里跑通官方 SecureSDK (2026-10-17)

## B.1 拿到 SDK 的链路

| 步骤 | 结果 |
|---|---|
| 14GB 抓包是 HTTP/2 (`GET /` 请求行 0 命中, 只有伪头) | 按 `:path` 找资源 |
| IM SDK 初始化代码所在 bundle | `lf-douyin-pc-web.douyinstatic.com/obj/douyin-pc-web/ies/douyin_web/async/routes-Jingxuan-tag-route.2a3c600b.js` |
| 主 runtime 的 chunk URL 模板 | `u.u = e => "async/" + (NAMES[e]\|\|e) + "." + HASHES[e] + ".js"` |
| 映射 | `90775:"0c663da7"` / `73963:"48504bef"` |
| 下载 | `async/90775.0c663da7.js` **243451 B** / `async/73963.48504bef.js` 19044 B |

**chunk_90775 自包含**, 内含模块 `753437`(导出 `SecureSDK` /
`createSecureInstance` / `generateCertHeader` /
`generateCertHeaderWithAutoKey` / `loadOnlineSecureSDK`), 依赖 `263656`
与 `365490` 也在同一文件内。只有 `267034` 缺失, 已从抓包模块索引中补出。

## B.2 在纯 Node 里跑起来了 (不起浏览器)

`protocol/secsdk_signer.js` 复刻 `protocol/bogus_signer.js` 的做法: 自建
window/document/localStorage/navigator/screen 环境, 用 `vm` 跑官方字节码,
配一个最小 webpack require。**模块 753437 加载成功**, 导出齐全。

模块索引: `_work/build_module_index.py` 单次全量扫描, 7397 个模块
`id -> 偏移` 建索引 (约 8 分钟), 之后缺任何模块都能 O(1) 取回。

## B.3 关键修正: access 签名走 HTTP header, 不在信封字段

从 SDK 源码里读出真实的头名与流程:

```js
// SDK 内部标记"这个请求已被签过"的头
ol = ["bd-ticket-guard-version",
      "bd-ticket-guard-client-data",
      "bd-ticket-guard-web-sign-type"];

// 请求侧产出 (processRequestConfig)
"bd-ticket-guard-server-data" : <请求签名载荷>
"bd-ticket-guard-client-data" : <challenge>
"bd-ticket-guard-version"     : signVersion
// 响应侧回填 (processResponseConfig)
"bd-ticket-guard-result"  / "bd-ticket-guard-sec-result"
"bd-ticket-guard-ts"      / "bd-ticket-guard-sec-ts"
"x-tt-logid"
```

**这推翻了 A.4 的结论。** A.4 之所以全不变, 是因为我猜的头名不对
(`bdms` / `bd-ticket` / `d-trait` / `dtrait` / `x-dtrait` / `x-tt-bdms` /
`sec-sdk-version`), 而真名是 `bd-ticket-guard-*`。

所以 **A.3 那三个 LZ4 信封字段(15/17/19)与 access 签名不是同一件事** ——
更可能是设备指纹 / dTrait 载荷。A.2 的"错误与 body 无关"仍然成立, 但原因
是 access 校验在 header 层先做。

## B.4 这是挑战应答, 不是一次性本地签名

`processRequestConfig` / `processResponseConfig` 构成一个往返:

```
1. generateCertHeader(signData)  -> 头(含 client-data / server-data)
2. 带这些头发请求
3. 服务端校验 -> 响应头带 server-data / result / ts / logid
4. processResponseConfig() 把服务端数据存下来
```

意味着不存在"算一个固定签名就能发消息"这条路 —— 每次请求都要走一个往返,
且 SDK 要持有首次握手协商出的密钥材料(存 localStorage 的
`security-sdk/s_sdk_crypt_sdk` 等)。

这也是为什么 `enable_bd_ticket:false` 也不影响 —— 走的是 `enable_bd_ticket_new`。

## B.5 打通签名还需要什么

1. 让 `cryptoSDK.start()` 真正跑完 —— 当前在 Node 里抛
   `r.e is not a function` (缺主 runtime 的 `__webpack_require__.e`, 即
   动态 import 分支)。需要把主 runtime 一并载入, 或给 `r.e` 打桩。
2. 提供 `XMLHttpRequest` / `fetch` 真实实现, 让挑战应答往返能出去 —— 当前
   harness 里它们是空壳。
3. `startDTrait({useBuildIn:true})` 目前返回 `!0` 但没有可观测产物, 需确认
   dTrait 到底产出什么、填到哪 (很可能是 A.3 的 LZ4 字段)。
4. 拿到 header 后重打 A.3 的探测, 看 `invalid access param` 是否消失。

安全状态不变: 全程未发送任何消息到任何会话。

---

# 附录 C: 决定性实验 —— bd-ticket 签名头与 IM 信封 access 无关 (2026-10-17)

前面 B.3 一度把方向指向 `bd-ticket-guard-*` 头。**这里用对照实验把它否掉。**

## C.1 实验设计

`protocol/secsdk_sendtest.js`: 同一份请求体、同一账号 cookie, 只改请求头,
打 `POST /v1/message/send`。会话用不存在的 `peer_uid=0`
(`conversation_id = 0:1:0:0`), 消息物理上无法投递给任何真人。

## C.2 结果

| 组 | 请求头 | status | msg |
|---|---|---|---|
| A | 无签名头 (基线) | 1 | `invalid access param` |
| B | SDK 生成的全部签名头 | 1 | `invalid access param` |
| C | B + `bd-ticket-guard-client-data` | 1 | `invalid access param` |
| D | B + `bd-ticket-guard-server-data` | 1 | `invalid access param` |
| E | B + `bd-ticket-guard-web-sign-type: 1` | 1 | `invalid access param` |

**五组字节级不同的请求, 服务端给出完全相同的拒绝。**

## C.3 [已作废 -> 见附录 J.1]

> 本节结论已作废, 见附录 J.1。

## C.3 原标题 结论: 两套机制, 不要混

| | 机制 | 载体 | 对 `/v1/message/send` 的作用 |
|---|---|---|---|
| aweme/HTTP 层 | `secure_sdk_config` + `bd-ticket-guard-*` 头 | **HTTP header** | **无影响** |
| IM 层 | dTrait 设备指纹 | **信封 field 15/17/19 (LZ4 protobuf)** | **access 校验看的就是它** |

`secure_sdk_config.consumerPathList` 里出现 `/v1/message/send`, 指的是**客户端
在发请求前会走一遍 HTTP 层签名流程**, 不代表该端点校验这个头。服务端对此
无感。

所以 B.3 的推断错了, A.3 的方向是对的: **access 载荷在信封的三个 LZ4 字段里**。

## C.4 已经能确定的能力边界

`SecureSDK` 在纯 Node 里可以做到:
- `setConfig` / `setWebId` / `startDTrait({useBuildIn:true})` / `start()` 全部返回 true
- 自动生成 **secp256r1 密钥对**, 并自签一张 X.509 证书
  (`-----BEGIN CERTIFICATE-----`), 落盘到
  `localStorage['security-sdk/s_sdk_crypt_sdk']` 与 `s_sdk_server_cert_key`
- 补丁 `window.fetch` / `XMLHttpRequest.prototype`, 真实注入
  `bd-ticket-guard-*` 头

但拿不到 **ticket 往返**: 试过 `/v1/config/get` 与 `/2/user/info/` 两种换票路径,
响应都只有 `x-tt-logid`, 没有 `bd-ticket-guard-server-data`。而按 C.3 的结论,
这条线本身就不是拦路虎。

## C.5 剩下的唯一一件事

**dTrait 设备指纹**, 由 `startDTrait` 产出, 最终填进信封 field 15/17/19。

已知线索 (SDK 源码):

```js
// startDTrait 内部
iU({ ...consumerPathList, webId, urlRewriteRules },
   { slardarInstance, teaInstance })

// dTrait 依赖的模块按需加载
[{Collector}, {createBrowserClient}] = await Promise.all([
  Promise.resolve().then(r.bind(r, 51940)),
  Promise.resolve().then(r.bind(r, 447829)),
])
// 还会从 https://lf-ucenter-web.yhgfb-cn-static.com/.../uc-secure-tool-detect/
//     latest/dist/index.umd.production.js 载入工具检测
```

`startDTrait` 目前返回 `true` 但无可观测产物, 说明它走到 dTrait 真正初始化时
被 `useBuildIn` 分支静默短路了。下一步: 取模块 `51940` / `447829`, 补
`window.ZTCollector` / `ZTcreateBrowserClient`, 并让 `<script src>` 注入真正
去拉 tool-detect, 再看 dTrait 吐出什么字段。

安全状态: 全程未向任何会话发出消息; 全部探测用 peer_uid=0。

---

# 附录 D: dTrait 已在 Node 里真实运行 (2026-10-17)

## D.1 补齐的模块

`_work/build_module_index.py` 的索引派上用场:

| 模块 | 大小 | 作用 |
|---|---|---|
| `289203` | 55 KB | 加密库 (startDTrait 依赖) |
| `447829` | 47 KB | `BATCH_REPORT_PATH` 等, dTrait 上报侧 |
| `51940` | 186 KB | `Collector`, dTrait 主采集 |

`_work/extract_modules.py` 修了两个坑才提出来:
- 找函数体时数的是**参数列表的圆括号**, 应数**函数体的花括号**
- minified 代码里 `/[^{}]{2}/` 这种**正则字面量**会把配平数错, 得识别并跳过
  (外加 `SPAN` 环境变量可调窗口)

## D.2 <script src> 注入改成真下载

`dTrait` 用 `document.createElement('script') + src + head.appendChild(...)`
拉在线 SDK。stub 掉注入的话, `window.ZTSDK` 永远是 undefined, dTrait 静默失败 ——
表现就是 `startDTrait` 返回 true 却毫无产物, 与之前完全一致。

`protocol/secsdk_signer.js` 的 `_installScriptLoader` 把 `appendChild` 换成
"下载 -> 在同一 sandbox 里执行 -> 触发 onload"。实测拉下来三个:

```
lf-douyin-pc-web.douyinstatic.com/.../@byted/uc-secure-dtrait-core/1.0.0.16/dist/index.umd.production.js
lf-ucenter-web.yhgfb-cn-static.com/.../@byted/uc-secure-monitor-base/1.0.4/dist/index.umd.production.js
lf-ucenter-web.yhgfb-cn-static.com/.../@byted/uc-secure-tool-detect/latest/dist/index.umd.production.js
```

`startDTrait({useBuildIn:true})` 返回 `true`(10 ms), 新增全局
`__SLARDAR_REGISTRY__`, `window.securitySDK` 就位, **指纹对象产出**
(约 34 个 `str_N` 数值字段)。

已知副作用: 字体检测报 `Cannot read properties of undefined (reading 'check')`
—— 缺 `document.fonts` / canvas 上下文, 是采集的一个子步骤, 不影响主流程。

## D.3 IM protobuf 全量 schema 已在抓包里

附带收获: 抓包里有完整的 `im_proto` 命名空间 (protobufjs 生成), 逐条 message
的 encode/decode 都在。核实过的:

- `ConversationInfoV2`: `conversation_id`=1, `conversation_short_id`=2,
  `conversation_type`=3, **`ticket`=4**, `inbox_type`=9
- `MessagesInConversationRequestBody` / `MessagesPerUserRequestBody` /
  `DeleteConversationRequestBody` / `DissolveConversationRequestBody` 等

注意 `ConversationInfoV2` 自带 `ticket` 字段 —— 与 `conversation/get_ticket`
接口一致, 说明会话维度的票据是服务端下发的。

## D.4 否定结果: 信封 15/17/19 不是 protobufjs 写的

用 protobufjs 的编码特征反查 (length-delimited 字段写成 `uint32(field<<3|2)`,
即 field 15 -> `uint32(122)`, 17 -> `uint32(138)`, 19 -> `uint32(154)`):

| 常量 | 命中 | 实际归属 |
|---|---|---|
| `uint32(122)` | 3 | `Message.property_list`(field 15) |
| `uint32(138)` | 2 | `ConversationSettingInfo.mute_read_badge_count_infos`(field 17) |
| `uint32(154)` | 1 | 同号字段的其他 message |

**没有一处是信封。** 所以信封的 15/17/19 是手写的 (先 LZ4 压缩再直接写入),
不走 protobufjs 生成器。

## D.5 状态

| 环节 | 状态 |
|---|---|
| 官方 SecureSDK 在 Node 加载 | 完成 |
| EC 密钥对 + 自签证书 | 完成 |
| `bd-ticket-guard-*` 头注入 | 完成 (但按 C.3 对发送端点无影响) |
| dTrait 核心 SDK 加载 + 指纹产出 | 完成 |
| **指纹 -> 信封 15/17/19 的组装代码** | **未找到** |
| 真实发送 | **未打通** |

下一步只剩一件事: 找到 IM SDK 里把 dTrait 指纹 LZ4 压缩后写进信封 15/17/19
的那段手写代码。抓包里 `im_proto` 的自动生成部分找不到它, 说明它在 IM SDK 的
另一部分(请求发送器)里, 需要按 `imapi.douyin.com` + `lz4` 的**同时出现**来定位,
而不是按字段号。

安全状态: 全程未向任何会话发出消息。


---

# 附录 E: 找到真正的 WS 传输层与 access_key 算法 (2026-10-17)

这一节推翻了附录 A 的"WS 需要 native 握手凭据"—— 握手其实只需要一个
**纯前端可算的 MD5**。

## E.1 FWS 是真正的传输 SDK

IM bundle 里的实例化代码(在 `73775.9c5fb6d6.js`, 抓包偏移 ~4265450):

```js
let w = useCallback(async () => {
  await (0, u.kv)();                       // 确保 webId 就绪
  let {FWS: e} = await n.e("29499").then(n.t.bind(n, 114718, 23));
  i = new e({
    fpID: "32",
    aID: "6383",
    enableTransformTextPayload: true,
    accessKey: r()(`32a1ede44a8715fd38c64d52cbd6dc7f5b${t}f8a69f1719916z`),
    deviceID: t,
    url: "ws://frontier-pc.douyin.com",
    payloadEncoding: {encoding: "", force: true},
    payloadType: {type: "application/json", force: true},
    customParams: {conn_tag: ... ? "aweme_pc_client" : "aweme_pc_web"},
  });
  ...
}, [...])
```

- `t` = **webId**
- `r()` = **模块 804231** 的默认导出
- FWS 来自 **chunk 29499 / 模块 114718**

chunk 29499 的 hash 从 runtime 映射表查到是 `cef5e9cf`, 可直接下载:
`.../douyin_web/async/29499.cef5e9cf.js` (52946 B)。

## E.2 `_generateUrl` —— 之前一直拼错的 URL

```js
_generateUrl(e) {
  let {fpID: s, deviceID: r, bddID: o, ttwID: a, accessKey: h, aID: l,
       customParams: c = {}, enableAutoAck: d, enableQoS: u, QoSLevel: _,
       env: f} = this._options;
  // scheme 由页面协议决定: https 页 -> wss://
  t = location && "https:" === location.protocol ? "wss://" : "ws://";
  i = e.replace(/((^ws)|(^http))((?:[s]*:\/\/))/, "");
  m = {
    device_platform: "web",
    version_code: "fws_1.0.0",
    access_key: h,
    fpid: s,
    aid: l,
    [conn_tag]: p,
    xsack: d ? 1 : 0, xaack: d ? 1 : 0,
    xsqos: u ? 1 : 0, qos_level: u ? _ : undefined,
    qos_sdk_version: 2,
  };
  return `${n}/ws/v2${键值对拼成 query}`;
}
```

完整 URL 形态:

```
wss://frontier-pc.douyin.com/ws/v2
  ?device_platform=web
  &version_code=fws_1.0.0
  &access_key=<md5>
  &fpid=32
  &aid=6383
  &conn_tag=aweme_pc_web
  &xsack=0&xaack=0&xsqos=0&qos_sdk_version=2
```

**关键: 参数名是 `access_key`, 不是 `app_id`。** 附录 A 一直传 `app_id=6383`,
所以一直被回 `invalid app id`。

## E.3 access_key = MD5

模块 804231 只有 3086 B, 是一份**精简 CryptoJS MD5**(核心在模块 499818),
逐轮常量 `1732584193, 4023233417, 2562383102, 271733878` 就是标准 MD5 IV。

```js
access_key = md5( fpID + "a1ede44a8715fd38c64d52cbd6dc7f5b" + webId
                  + "f8a69f1719916z" )
// fpID = "32", 所以完整前缀就是字面量 "32a1ede44a8715fd38c64d52cbd6dc7f5b"
```

即:

```python
hashlib.md5(("32a1ede44a8715fd38c64d52cbd6dc7f5b" + webId
             + "f8a69f1719916z").encode()).hexdigest()
```

**没有任何 native 依赖。**

## E.4 加上 access_key 后, 服务端的反应确实变了

| 请求 | HTTP | 响应体 |
|---|---|---|
| 无 query (附录 A) | 400 | `invalid app id` |
| `?app_id=6383` | 400 | `invalid app id` |
| 完整 FWS query (access_key 存在但值未知) | 400 | **空** (`text/html`) |

错误形态从"明文拒绝理由"变成"空响应", 说明服务端**已经在解析 access_key**,
只是值不对。

## E.5 剩下的唯一未知: webId 的值

已排除的候选 (握手全 400):

- cookie `uid_tt` / `uid_tt_ss` = `7d0e94c1e387bb976cb08cc146499c06`
- cookie `ttwid` 原值与 URL 解码值
- cookie `odin_tt` / `sid_guard` / `passport_csrf_token`
- cookie `s_v_web_id` 全值 / 去掉 `verify_` / 按 `_` 切分的 6 段
- `web_sign_token`(JWT) 解出的 `id` = `7630150606146504226`
- cookie `n_mh` / `passport_mfa_token` / `passport_assist_user` / `sid_ucp_v1` / `fpk2`
- `passport/web/account/info/`、`aweme/v1/web/user/profile/self/`、
  `passport/web/passport/user_info/` 三个接口的返回里都**没有** `user_unique_id`
  (只拿到 `sec_uid`)

webId 的真实来源是 passport 的 `user_unique_id`
(SDK 里 `(0, a.Es)().user_unique_id`), 属于登录态服务端下发值,
不在 cookie 明文里, 也不在上述只读接口的响应里。

两条可能的下一步:
1. 从桌面端 `Local Storage/leveldb/` 里找 —— 附录 3.6 的 secure_sdk_config
   就是这么读到的, webId 很可能在同一批 leveldb 里。
2. 用无头浏览器打开真实 IM 页, 从 JS 上下文直接读 webId
   (npm 现在可用, 可装 puppeteer/playwright)。

## E.6 附带发现: SecureSDK 的密钥材料已在 cookie 里

本机账号的 cookie 里有:

```
_bd_ticket_crypt_cookie
d_ticket
bd_ticket_guard_client_web_domain      = 2
bd_ticket_guard_ts_sign_id             = ts.2.dde1b3fba1a9754
bd_ticket_guard_regenerate_keys_time   = 2026-09-02/01:53:58
__security_mc_1_s_sdk_cert_key         = 077fbfe3-478a-b439...
__security_mc_1_s_sdk_crypt_sdk        = 40c9328f-4b16-ba44...
__security_mc_1_s_sdk_sign_data_key_web_protect = 2b064dec-4ee2-8f02...
__security_server_data_status          = 1
```

说明这台机器**曾经真的跑通过完整的 bd-ticket 挑战应答流程**,
服务端数据与密钥都留在了 cookie 里。若这些值仍有效, 直接复用它们
可能比重新走一遍握手更快。

安全状态: 全程未向任何会话发出消息; 握手探测不发送任何业务帧。

---

# 附录 F: webId 的来源链与 pbbp2 子协议 (2026-10-17)

在 E 的基础上把 webId 的来源链追到底, 并补上一个之前完全漏掉的握手要素。

## F.1 WebSocket 子协议 = `pbbp2` (之前漏了)

chunk 29499 里:

```js
this._binaryType = "arraybuffer";
this._protocols  = "pbbp2";          // <-- 之前没注意
...
this._ws = (
  o = {url: this._url, protocols: [this._protocols],
       headers: this._options.miniProgramParams.customHttpHeader},
  (l = this._options.ws) ? new l(o.url, o.protocol)
  : ee || Y ? new es(o.url, o.protocol, o.headers)      // 小程序
  : (Z || et) && "undefined" != typeof WebSocket && WebSocket
      ? new WebSocket(o.url, o.protocols)                 // <-- 浏览器
  : void 0
);
(this._isBrowser || this._isWorker) && this._ws && (this._ws.binaryType = this._binaryType);
```

所以浏览器路径是标准 `new WebSocket(url, ["pbbp2"])`, **必须带
`Sec-WebSocket-Protocol: pbbp2`**。此外 `binaryType = "arraybuffer"`
(收发都是二进制帧, 不是文本)。

实测: 带上 `pbbp2` 与不带, 返回的都是同样的 HTTP 400 空 body, **没有差别**。
说明 400 不是子协议导致的, 但这个参数本身是必须的(握手成功后帧格式依赖它)。

## F.2 webId 的确切来源链

模块 644815 导出的 hook(局部名 `I`):

```js
let I = e => {
  let {webId: t, isLogin: o, webPushType: m = a.WebPushType.None} = e,
      h = useRef(), p = useRef(!0), g = (0, T.U7)();
  let w = useCallback(async () => { ... FWS 实例化 ... }, [t, m]);
  return useEffect(() => {
    let e;
    return t && o && !h.current && (e = setTimeout(() => { w() }, 5e3)), ...
  }, [...]);
};
```

**只有 `t`(webId) 和 `o`(isLogin) 都为真, 5 秒后才会真正建 FWS。**
这解释了为什么 webId 必须先拿到。

调用方(im bundle @2973280 / @5347367):

```js
let t6 = (0, L.Es)()?.user_unique_id;
(0, en.E)({isLogin: eY?.isLogin, webId: t6, webPushType: e$?.douyinWebPush});
```

`Es` 这个导出名只存在于**模块 252195**, 它是个纯单例:

```js
252195: function(e, t, n) {
  "use strict";
  n.d(t, {Es: () => o, fs: () => s, hj: () => a, sq: () => l});
  n(370483);
  let i = {}, r = "";
  o = () => i;                 // Es() 读单例
  a = e => Object.assign(i, e); // hj(payload) 写单例
  l = () => r;
  s = e => { r = e; };
}
```

所以链条是:

```
模块 252195 的单例  ──hj()──写入
        │
        └─ user_unique_id  ──Es()──>  webId  ──>  access_key 的盐 + deviceID
```

**写入方不写 `user_unique_id`。** 全 bundle 里 `.hj)(` 的 20 处调用中,
只有这几处碰 252195:

```js
// @3523532 / @3530817
s = i(252195);
a = (0, s.Es)()?.user_unique_id || "";
l = await (0, c.fetchGwid)(a, e, o);     // <-- 用 user_unique_id 换 globalwid
u = (0, s.Es)();
u.globalwid  = l.globalwid;
u.globaluid  = l.globaluid ?? u.globaluid;
u.globaluType = l.globaluType ?? u.globaluType;
(0, s.hj)(u);                            // 只写这三个 + libracdid/odin
```

即 `hj()` 只写 `globalwid` / `globaluid` / `globaluType` / `libracdid` / `odin`,
**`user_unique_id` 是在页面更早的阶段由 SSR 注入或 passport 脚本写进去的**,
不在这个 bundle 的 JS 里。离线拿不到。

### 附带发现: `globalwid` 是另一个候选

`fetchGwid(user_unique_id, ...)` 返回 `globalwid`。G-WID 即 Global Web ID,
而且 `X-Device-Id` 这个头用的也是同一套单例(模块 7585):

```js
7585: function(e, t, i) {
  i.d(t, {L: () => o});
  var n = i(252195), a = i(954938);
  let o = e => {
    try {
      let {ctx: t} = e ?? {},
          i = t?.webId || (0, n.Es)().user_unique_id;
      return {"X-App-Id": a.APP_ID, "X-Device-Id": i};
    } catch (e) {}
    return {};
  };
};
```

所以 FWS 的 `deviceID` 与 HTTP 的 `X-Device-Id` 是**同一个值**,
可用于交叉校验 —— 这是验证 access_key 是否算对的一个独立信号。

## F.3 leveldb 里挖到的 id

`%APPDATA%\douyin\Local Storage\leveldb` (3 个文件, 共 ~0.6 MB)
里没有 `user_unique_id` / `s_v_web_id` / `verify_`, 但有 utokens 的
`web_id` + `user_unique_id` 对(被 Snappy 压缩切碎了):

```json
{"web_id":"7680626429977527871","user_unique_id":"<...>30150606146504226",
 "timestamp":1788285211575,"_type_":"default"}
```

hex dump 证实 `user_unique_` 与值之间插了 4 个字节 `0d 27 f0 52`
(压缩残留, 原本应是 `id":"`)。可读片段 `30150606146504226` 正好是

- `web_sign_token` JWT 的 `id` = **`7630150606146504226`** 的后 17 位
- 各 namespace(`__tea_cache_first_6383` / `_1128` / `_581610`) 里一致

**因此 `user_unique_id` 最可能就是 `7630150606146504226`。**
另有 5 个不同的 `web_id`(每个 namespace 一个, 疑似匿名态):
`7681444744085685803`、`7680626429977527871`、`7681322528900498959`、
`7684341471470126633`、`7681313127426541108`, 以及一个 `webid`:
`680626461652452906`。

## F.4 实测: 上述候选 + 子协议 + 双 conn_tag 全部 400

| 项 | 结果 |
|---|---|
| `7630150606146504226` (= user_unique_id) x conn_tag x pbbp2 | 400 空 body |
| 5 个 utokens `web_id` | 400 |
| `680626461652452906` | 400 |
| leveldb 里 66 个 17-21 位数字(含压缩片段) 全试 | 400 |
| cookie `uid_tt` / `ttwid` / `odin_tt` / `sid_guard` / `s_v_web_id` 各段 | 400 |

带 `access_key` 与不带, 400 的形态不同:

| 请求 | HTTP | body |
|---|---|---|
| 无 query | 400 | `invalid app id` |
| `?app_id=6383` | 400 | `invalid app id` |
| 完整 FWS query(任意 access_key 值) | 400 | 空 |

**服务端确实在解析 access_key, 但对任意值一律 400。**
这有两种解释, 目前无法离线区分:

1. access_key 的**值仍然错**(user_unique_id 不等于 `7630150606146504226`);
2. access_key 之外还要求**有效的登录会话**, 而本机那批 cookie
   (取自 2026-09-02 那一轮, `login_time=1791867474569`)对 WS 已失效。

## F.5 一个尚未消解的矛盾

源码里 `accessKey: r()(\`...\`)` 且 `r = n.n(o)`, `o = n(804231)`。
但 webpack 的 `n.n` 语义是"返回 `module.__esModule ? module.default : module`",
而模块 804231 的导出是

```js
e.exports = i(r(499818))     // = CryptoJS 命名空间对象 {MD5, HmacMD5, ...}
```

—— **是个对象, 不可调用**。`r()("字符串")` 应当抛
`TypeError: r(...)(...) is not a function`, 但页面显然能正常跑。

所以 `r` 的绑定或 `n.n` 在这个 build 里的语义与我的读法不同。
把 804231 / 499818 灌进 Node 实跑时 804231 成功解析成模块,
但 499818 的源码在独立 eval 下有语法错误, 没能完成对照。
**这一条留给下一步在 Node 沙箱里彻底验掉** —— 它决定 access_key 到底是不是纯 MD5。

## F.6 下一步(按性价比排序)

1. **在 Node 沙箱里验掉 F.5 的矛盾**: 把 804231 + 499818 完整加载,
   打印 `n.n(804231)` 到底是函数还是对象, 以及
   `access_key` 的真实算法是否就是 `md5(salt+webId+salt2)`。
   离线、无风险、且能一锤定音。
2. **拿真实的 `user_unique_id`**: 无头浏览器打开 IM 页, 从
   `(0, 252195.Es)().user_unique_id` 直接读; 顺带读 `globalwid`,
   用 `X-Device-Id` 交叉验证。
3. 用 F.2 提到的 `X-Device-Id` 做**独立校验**: 如果算出的 access_key
   能同时被 WS 和 `X-Device-Id` 接受, 说明 webId 和算法都对。

安全状态: 全程未向任何会话发出消息; 握手探测不发送任何业务帧。

---

# 附录 G: access_key 算法已实跑确认 (2026-10-17)

附录 F.5 留下的矛盾, 已用 Node 实跑一锤定音。

## G.1 模块提取的正确做法

之前的失败是**边界检测错误**,不是 SDK 有问题。webpack chunk 文件长这样:

```js
(self.webpackChunkdouyin_web=self.webpackChunkdouyin_web||[]).push([["cap"],{
  499818:function(e,t,n){ ... }
}])
```

两种错法都踩过:

1. **用"下一个 `<digits>:function` 当结束"** —— 单模块文件里没有下一个模块,
   于是抓到整个文件, 尾部多出 `}]);` -> `SyntaxError: Unexpected token '}'`。
2. **用花括号计数** —— 字符串 / 模板串 / 注释 / 正则字面量里的 `{}` 会骗过计数,
   于是抓到 11099 字符 (真实只有 3079)。

正确做法是写一个**跳过字符串、模板串、`//`、`/* */` 和正则字面量**的括号匹配器
(`_work/verify_accesskey.py` 里的 `match_brace`), 正则用"前一个有效字符"启发式判断。

还有一个隐蔽的坑: 模块起点正则的 `(?:^|[,{])` 匹配到的是 `{499818` 的那个 `{`,
此时 `text.index("{", m.start())` 返回的是**这个** `{` 而不是函数体的 `{`。
必须先 `fpos = text.index("function(", m.start())` 再 `index("{", fpos)`。

## G.2 实跑结果 —— 矛盾消解

```
模块求值            : 193806=function, 420831=function,
                      499818=function, 804231=function

=== 问题 1: 模块 804231 的 exports 是什么? ===
  typeof exports : function          <-- 是函数, 可调用
  键             : (函数, 无键)

=== 问题 2: webpack n.n(o) 的语义 ===
  r = n.n(o)     : function
  r()            : function         <-- 等于 exports, 可调用
```

所以附录 F.5 的矛盾**是我的误读**,不是 SDK 的问题。关键在这一行:

```js
e.exports = i(r(499818))
// i = e => { ...; return !function(t){ ... }(Math), e.MD5 }
//                                  ^^^^^^^^^^^^^^^^^^^^^^^ 逗号表达式
// i() 返回的是 e.MD5 (MD5 函数本身), 不是 CryptoJS 命名空间
```

模块 804231 的导出就是 **MD5 函数本身**。

## G.3 算法确认: SDK 实算 == Node md5

| webId | 原料串长度 | SDK 结果 | Node md5 | 一致 |
|---|---|---|---|---|
| 7630150606146504226 | 67 | `39a2f441f9c707d833ecc5f105205044` | 同 | 是 |
| 7681444744085685803 | 67 | `5eabe26a99522087ee050b575d4e722a` | 同 | 是 |
| 7680626429977527871 | 67 | `8a6a18550bcbea6d3fcbdef6d0991e11` | 同 | 是 |
| 680626461652452906 | 66 | `d5210b4d381c63b9b674fad761157552` | 同 | 是 |

**4/4 全部一致。** 结论:

```python
access_key = hashlib.md5(
    ("32a1ede44a8715fd38c64d52cbd6dc7f5b" + webId + "f8a69f1719916z").encode()
).hexdigest()
```

**算法侧已无任何不确定性。唯一的变量就是 webId 的值。**

对应表: `webId = 7630150606146504226` -> `access_key = 39a2f441f9c707d833ecc5f105205044`
(该值的握手仍为 400)。

## G.4 X-Device-Id 交叉校验失败(这条路走不通)

模块 7585 说明 `X-Device-Id` 与 FWS 的 `deviceID` 同源, 本想用它独立验证 webId。
实测对 `profile/self` 发 4 个不同 `X-Device-Id`:

| X-Device-Id | HTTP | status_code | 响应字节 | user.uid |
|---|---|---|---|---|
| 7630150606146504226 | 200 | 0 | 15649 | 78385063547 |
| 7681444744085685803 | 200 | 0 | 15649 | 78385063547 |
| 1234567890123456789 (随机) | 200 | 0 | 15649 | 78385063547 |
| 7d0e94c1e387bb976cb08cc146499c06 (uid_tt) | 200 | 0 | 15649 | 78385063547 |

**响应字节数完全相同, 服务端不按这个头分流**, 它无法用来判定 webId 对错。

### 顺带拿到真实身份

```
user.uid       = 78385063547                    <- 真实抖音 UID(11 位)
user.sec_uid   = MS4wLjABAAAAGuWZCPfCWiYLUsCYB5o4rpYeYXr4XaxgcrRn71oPq_A
user.short_id  = 365348517
user.im_primary_role_id = 9, im_role_ids = [9]
```

注意 **`user.uid = 78385063547` 与 `web_sign_token` 的 `id = 7630150606146504226`
不是同一个值**, 印证 F.3 的判断: `user_unique_id` 是 web 侧 id, 不是 uid。

## G.5 离线手段已穷尽

| 维度 | 结论 |
|---|---|
| access_key 算法 | **已确认**(G.3, SDK 与 Node md5 4/4 一致) |
| URL 结构 | **已确认**(E.2) |
| 子协议 / 帧类型 | **已确认**(`pbbp2` / `arraybuffer`, F.1) |
| webId 来源链 | **已确认**(F.2; 值由 SSR/passport 注入, 不在 JS 里) |
| webId 的值 | **离线拿不到** |
| HTTP 会话有效性 | **有效**(`profile/self` status_code=0) |

离线能做的都做了。剩下必须用真实浏览器:

1. 从 `(0, 252195.Es)().user_unique_id` 直接读 webId;
2. 顺带用 CDP 抓**真实握手**的完整 header 集合(可能有 cookie / 自定义头
   是离线构造不出来的), 一次性解决剩下的 400。

安全状态: 全程未向任何会话发出消息; 握手探测不发送任何业务帧。

---

# 附录 H: 握手打通 —— 三个关键假设全是错的 (2026-10-17)

**WS 握手成功(HTTP 101), 并且纯 Python 重放也成功。**
这一节推翻了 E/F/G 里关于 host / fpid / deviceID 的全部结论。

## H.1 抖音客户端抓不到 —— 两条调试通道都被封

| 尝试 | 结果 |
|---|---|
| `Douyin.exe --remote-debugging-port=9222` | flag 在命令行里, 但不绑端口, 不写 DevToolsActivePort |
| `Douyin.exe --remote-debugging-port=0` | 同上 |
| `Douyin.exe --inspect=9229` | 不起 inspector |
| Frida 挂主进程 | 注入的是原生 V8 context, 没有 process/require, 拿不到 BrowserWindow |
| Frida 挂 4 个 renderer | 注入的是 worker 隔离 context, window/document/WebSocket 全 undefined |
| NodeService 的 57048 端口 | 应用自有 HTTP 服务, /json/version 等全 404 |

消费级 Electron 客户端刻意封掉了这些。但网页版 IM 本来就能在普通浏览器跑,
普通 Chrome 不禁 CDP —— 本机已有 Chrome 155, 无需下载。

## H.2 可行路径: Chrome + CDP 抓真实握手

独立临时 profile 启动 Chrome, `Network.setCookies` 注入已有 74 个 cookie,
打开 `https://www.douyin.com/`, 监听 CDP 的
`Network.webSocketWillSendHandshakeRequest` / `webSocketHandshakeResponseReceived`。

**45 秒抓到 3 个 WebSocket, 其中 2 个是 frontier IM 通道, 均返回 101。**

### 通道 1: bytelink (直播/互动)

```
wss://bytelink100-ws.douyin.com/bytelink/wss/v1/
  ?app_name=douyin_web&version_code=180800&webcast_sdk_version=0.0.5
  &update_version_code=0.0.5&compress=gzip&device_platform=web
  &cookie_enabled=true&screen_width=1707&screen_height=1067
  &browser_language=zh-CN&browser_platform=Win32&...
握手响应 101   Handshake-Options: ping-interval=120;   Handshake-Status: 0
```

无子协议。

### 通道 2: frontier IM (web 版) —— 目标

```
wss://frontier-im.douyin.com/ws/v2
  ?device_platform=web
  &version_code=fws_1.0.0
  &access_key=79719e520e422fedbb1007abec6633c4
  &fpid=9
  &aid=6383
  &device_id=78385063547
  &xsack=0&xaack=0&xsqos=0&qos_sdk_version=2

Sec-WebSocket-Protocol: pbbp2
握手响应 101   Handshake-Options: ping-interval=30;   Handshake-Status: 0
X-Frontier-Logid: 021792251715825fdbddc02000f034700000000000000284ce977
```

### 通道 3: frontier IM (PC 版)

```
wss://frontier-im.douyin.com/ws/v2
  ?aid=6383&fpid=9&device_id=78385063547
  &access_key=79719e520e422fedbb1007abec6633c4
  &device_platform=douyin_pc&version_code=360000

Sec-WebSocket-Protocol: binary, base64, pbbp2     <-- 三段, 注意
握手响应 101
```

**两通道 access_key 相同但 version_code 不同** (fws_1.0.0 vs 360000)
=> **access_key 不含 version_code**, 只与 fpID + deviceID 有关,
与附录 E 的公式结构一致。

## H.3 三个被证伪的假设

| 我一直以为 | 抓包实测 |
|---|---|
| host = `frontier-pc.douyin.com` | **`frontier-im.douyin.com`** |
| `fpid=32` | **`fpid=9`** |
| deviceID = 19 位 user_unique_id (7630150606146504226) | **`device_id=78385063547`** —— 就是账号 uid (11 位) |

抓包 bundle 里的 `url:"ws://frontier-pc.douyin.com"` + `fpID:"32"` 是
**旧版本 / 另一条业务线**的配置 (IM SDK 有多个 fpID 实例)。
我一直在复现那段代码, 而真实在跑的是另一份配置。

**关于 device_id**: `78385063547` 与 `user.uid`、`PhoneResumeUidCacheV1`
cookie 的键完全一致 —— FWS 的 deviceID **直接用 uid, 不需要 webId**。
附录 E~G 那整条 webId 追查线对这个问题而言走错了方向
(虽然它对 HTTP 侧仍然有效)。

## H.4 access_key 的盐按 fpID 绑定

用 fpID=9 + deviceID=78385063547 试了 4 种拼法, 都不等于抓到的
`79719e520e422fedbb1007abec6633c4`:

| 拼法 | md5 |
|---|---|
| `"9" + "a1ede44a...d6dc7f5b" + uid + "f8a69f1719916z"` | `49099fb0acaedb8c47a06c276a3a461a` |
| `"32" + ...` (附录 E 旧盐) | `eb91869dd84b9520b243165cd84e3ff3` |
| 盐首位 `3` 换成 `9` | `744a74c87ca094302ca45b33f5a677ea` |
| 不带 fpID | `435946f884ea0e81eca2d0d22e3312d4` |

**每种 fpID 有各自的盐字面量。** fpID=32 的盐在旧 bundle 里,
fpID=9 的盐在当前版本 chunk 的另一处。要长期自动化应按后缀
`f8a69f1719916z` 反查定位。

不过当前已不需要 —— 抓到的 access_key 直接可用。

## H.5 纯 Python 重放成功 (整条链路脱离浏览器)

`_work/fws_replay.py`, 零浏览器依赖:

```
*** 握手成功 ***
  协商子协议 : pbbp2
```

握手请求头全是标准浏览器头, 无任何自定义头:

```
Cookie, Origin: https://www.douyin.com, User-Agent,
Accept-Language, Pragma, Cache-Control
Sec-WebSocket-Protocol: pbbp2
```

印证之前的判断: **之前一直 400 与签名/信封无关, 纯粹是 host 和 fpid 错了。**
`bd-ticket-guard-*` / SecureSDK / dTrait 对 WS 握手一律不参与。

## H.6 客户端首帧

握手成功后浏览器立刻发出一帧 148 字节 protobuf (binary, opcode=2), 服务端回
`subscribe_ack`:

```
08 05 0b 4e 8b 81 11 2d 12 0c "Blink-InternalExt"
12 1a 08 "subscribed_live_recheck_time-179225171528"
1a 02 "pb" 06 05 "subscribe_ack"
```

即首帧是 `Blink-InternalExt` 扩展声明 + 时间戳 + `pb` / `subscribe_ack`。
`fws_replay.py` 20 秒收到 0 帧, 正因为还没发这个首帧 —— 服务端在等客户端先声明。

## H.7 现状

| 环节 | 状态 |
|---|---|
| WS 握手 | **打通 (101), 纯 Python 可重放** |
| host / fpid / device_id / 子协议 / 握手头 | **已实测确认** |
| access_key | **已有可用值** (长期自动化需再定位 fpID=9 的盐) |
| 客户端首帧 (Blink-InternalExt) | 已抓到样本, 尚未复现 |
| 收发业务消息 | 未开始 |

安全状态: 全程未向任何会话发出消息。握手只做 101 + 读帧, 不订阅、不发送。

---

# 附录 I: Blink/FWS 帧信封完全解出 + 各通道行为 (2026-10-17)

把 H 里抓到的帧正确 base64 解码并按 protobuf 逐字段解析后,
**整个 Blink/FWS 帧结构已经确定**。

## I.1 上一版的一个错误更正

H.6 里那帧 148 字节的内容含 `subscribed_live_recheck_time`, 我误以为属于
frontier IM 通道。**实际上它属于 bytelink (直播) 通道。**
frontier IM 通道在普通页面加载时**只发文本 `hi` 心跳, 不发二进制帧**。

## I.2 信封结构 (实测确认)

### 客户端 -> 服务端: subscribe

```
0801 1001 188f4e20 01 2a15 0a11"X-ByteLink-Cursor"1200
                  2a1a 0a16"X-ByteLink-InternalExt"1200
                  3202"7062" 3a09"737562736372696265" 42...
```

逐字段:

| 字段 | 类型 | 值 | 含义 |
|---|---|---|---|
| 1 | varint | 1, 3, 6 ... | **SeqID**, 逐帧递增 |
| 2 | varint | 同 SeqID | **LogID** |
| 3 | varint | **9999** | service (客户端侧) |
| 4 | varint | **1** | method |
| 5 | bytes, repeated | `{field1: key, field2: value}` | headers, 如 `X-ByteLink-Cursor` / `X-ByteLink-InternalExt` |
| 6 | bytes | `"pb"` | 协议标记 |
| 7 | bytes | `"subscribe"` | 命令 |
| 8 | bytes | 业务 payload | protobuf body (418 / 1150 / 1913 字节) |

### 服务端 -> 客户端: subscribe_ack

```
field 1 = SeqID (与请求一致)
field 2 = LogID (与请求一致)
field 3 = 8888                    <- service 与客户端的 9999 不同
field 4 = 1                       method
field 5 = header {
             "X-ByteLink-InternalExt":
               "seq-100000000~src-wss~last_live_recheck_time-1792252108"
         }
field 6 = "pb"
field 7 = "subscribe_ack"
```

**注意 ack 里 service 是 8888, 请求里是 9999。**
`X-ByteLink-InternalExt` 的值回传了服务端分配的信息(seq / src / 时间戳),
这应该就是服务端为客户端分配的会话状态。

### 心跳

纯文本帧, 不是 protobuf:

```
opcode=1, payload = "hi"          双向都有
```

另有二进制心跳:

```
0801 1001 188f4e20 01 3a02"6862"
field 1=1 field 2=1 field 3=9999 field 4=1 field 7="hb"
```

## I.3 各通道行为 (75 秒实测)

| 通道 | sent | recv | 二进制帧 | 行为 |
|---|---|---|---|---|
| `bytelink100-ws.douyin.com` | 6 | 3 | **有** | 完整的 subscribe / subscribe_ack |
| `frontier-im.douyin.com` | 8 | 8 | **无** | 只有文本 `hi` 心跳 |
| `frontier-pc.douyin.com` | 4 | 4 | **无** | 只有文本 `hi` 心跳 |

**两个结论:**

1. **frontier IM 通道在普通页面加载时不订阅任何东西**, 只保持心跳。
   IM 的二进制订阅只在真正打开私信面板时才触发
   (与 F.2 的结论一致: hook 要 `webId && isLogin` 才建连, 建连后再等面板触发)。
2. **`frontier-pc.douyin.com` 确实也作为通道存在** —— 附录 E 里我读到的
   `url:"ws://frontier-pc.douyin.com"` 不是废弃代码。我之前握手失败
   **纯粹是参数错(fpid=32 / access_key 用错盐),不是 host 错**。
   H.3 里"host 假设被证伪"的说法需要修正为: **两个 host 都在用。**

## I.4 下一步的三个具体动作

1. 找到能触发 IM 订阅的入口 URL/操作
   (`/message` 直连没抓到任何通道 —— 可能需要先落首页再点进消息中心,
   或走 `#/message` 之类的路由)。也可以直接在 CDP 里点消息入口的 DOM。
2. 拿到 subscribe 的 **field 8 body** —— 那里才有真正的订阅参数
   (会话列表 / 推送类型)。bytelink 的 field 8 已经是完整 protobuf,
   可以先反推它的结构, 再对照 IM 的。
3. 有 subscribe 之后才能进收发; 发送是最后一个阶段。

安全状态: 全程未向任何会话发出消息; 只做握手、心跳观测与页面导航, 不发送业务帧。

---

# 附录 J: 交互抓包 —— 发消息走 HTTP, WS 只负责推送 (2026-10-17)

在 Chrome(CDP) 里手工打开消息中心、进入私聊窗口并真实发出一条消息,
同时记录全部 WS 帧。结果推翻了一个关键假设。

## J.1 结论: 发送不在 WS 上

抓了 14 个 frontier 二进制帧, **全部是 RECV (服务端 -> 客户端), SENT = 0**:

| 通道 | sent | recv | 二进制帧 |
|---|---|---|---|
| `bytelink100-ws.douyin.com` | 34 | 4 | 有(直播订阅) |
| `frontier-im.douyin.com` | 0 | 14 | **全是 RECV** |
| `frontier-pc.douyin.com` | 0 | 0 | 无 |

**消息发送走的是 HTTP `POST /v1/message/send`(protobuf)**, 与附录 C 的结论一致;
frontier 的两个 WS 通道只做**服务端推送**(以及文本 `hi` 心跳)。

所以之前在 `console/im_send.py` 上做的 HTTP 方向是对的,
WS 这条线对"发送"没有帮助。

## J.2 frontier IM 推送帧结构 (实测)

```
f1  varint  message_id     雪花号, 如 2050306781
f2  varint  LogID          雪花号, 如 1792253598954813682
f3  varint  service = 5            <- 消息推送的 service
f4  varint  method  = 1
f5  msg[]  headers (repeated):
       {'x_frontier_recieved_time', 'dm78vkvrmg34'}
       {'x_frontier_arriverate', '1'}
       {':x_frontier_msg_id',     'msg_dm78vkvrmfwa000266dvztpw13sz'}
       {':x_frontier_msg_send_time','dm78vkvt375x'}
       {'traceparent', '00-629e85deab4c7c145fbb8118876ac112-bf8dc468024ad092-01'}
f6  str    ''            (空)
f7  str    'pb'          协议标记
f8  msg    业务负载:
       f1 varint 500
       f5 varint 1
       f6 bytes(724..1699)   真正的消息体
       f7 str(34) '20261018001318CDC35E0625B5DE29F68F'   (内部消息 id)
f9  str    msg_id
f11 str    msg_id          (与 f9 相同)
f12/f13/f20/f21/f22 varint 0
```

**service 值小结**: 客户端请求 9999 / 服务端 ack 8888 / 消息推送 5。

## J.3 会话标识

从 `f8.f6` 的头部 `a2 1f`(field 20, 31 字节)解出:

```
d0 05                 field 26 varint = 720
12 1b "0:1:178385063547:9318838546"
18 01                 field 3 varint = 1
20 01                 field 4 varint = 1
2a ea 04 0a 1b "0:1:178385063547:9318838546"   (重复)
```

即**会话 short_id 形如 `0:1:<uidA>:<conversationId>`**,
其中 `178385063547`(12 位) 是对端 uid, `9318838546` 是会话号,
自己那侧是本账号 uid `78385063547`。

## J.4 帧长度与内容对应

| 帧长 | 内容 |
|---|---|
| 1129 / 1133 / 1137 / 1141 B | 常规消息推送(f6 724~736 字节) |
| 2104 B | 较大负载(f6 1699 字节), 疑似带引用/富文本/多段 |

## J.5 顺带确认: frontier-pc 通道也在用

交互抓包里又出现:

```
wss://frontier-pc.douyin.com/ws/v2?device_platform=web
  &version_code=fws_1.0.0
  &access_key=39a2f441f9c707d833ecc5f105205044
  &fpid=32&aid=6383
  &device_id=7630150606146504226
  &xsack=0&xaack=0&xsqos=0&qos_sdk_version=2&conn_tag=aweme_pc_web
```

**注意 `access_key=39a2f441f9c707d833ecc5f105205044` 正是我用
`webId=7630150606146504226` + fpID=32 的盐算出来的值(G.3 表里那一行)。**

也就是说:
- **附录 E~G 的整条 webId 追查线是对的** —— `user_unique_id=7630150606146504226`
  就是 fpID=32 通道的 device_id, access_key 公式也完全正确;
- 我早先握手 400 的**唯一原因是漏了 `device_id` 参数**, 不是 host 错, 也不是 fpid 错。

H.3 把 host 说成"被证伪"是错的, 已在 I.3 修正过一次, 这里再明确一次:
**frontier-pc 与 frontier-im 是两个并存的通道, 参数不同:**
| | frontier-pc | frontier-im (web) | frontier-im (pc) |
|---|---|---|---|
| fpid | 32 | 9 | 9 |
| device_id | 7630150606146504226 (user_unique_id) | 78385063547 (uid) | 78385063547 (uid) |
| version_code | fws_1.0.0 | fws_1.0.0 | 360000 |
| conn_tag | aweme_pc_web | - | - |

## J.6 下一步

抓 HTTP。重新抓一次, 同时记录:
- `POST /v1/message/send` 的**完整请求体**(protobuf 原文)
- 它的 URL query(含 access / ticket 等参数)与请求头

有了请求体, 就能对照 J.2 的推送结构反推发送体,
然后把 `console/im_send.py` 补齐 —— 那才是真正能发消息的地方。

安全与隐私: 本次抓包里含**真实私信内容**与会话标识,
已把 `_work/im_frames.jsonl` / 抓包日志加入 .gitignore, 不入库。

全程未由我发送任何消息 —— 真实那条是用户在浏览器里手动发的。

---

# 附录 K: a_bogus 机制破解 —— webmssdk VM 已在纯 Node 跑通 (2026-10-18)

## K.1 签名器是谁

从活页面 (CDP) 拿到:

```js
window.byted_acrawler = {
  frontierSign, getReferer, init, isWebmssdk, report,
  setConfig, setTTWebid, setTTWebidV2, setTTWid, setUserMode
}
```

`im_proto_bundle.js` 里只有**消费**, 从不定义:

```js
let o = (e, t=[]) => {
  let s = "";
  for (let {param_name:n} of t) s += `,${n}=${e[n] ?? ""}`;
  let a = md5(s.substring(1)), l = {};
  window.byted_acrawler && (l = window.byted_acrawler?.frontierSign({"X-MS-STUB": a}));
  return {signature: l["X-Bogus"] ?? ""};
}
```

定义它的脚本是单独注入的三个:

```
https://lf-c-flwb.bytetos.com/obj/rc-client-security/c-webmssdk/1.0.0.20/webmssdk.es5.js   387 KB  <-- 签名器
https://lf-c-flwb.bytetos.com/obj/rc-client-security/web/glue/1.0.0.64-fix.01/sdk-glue.js  100 KB
https://p-pc-weboff.byteimg.com/tos-cn-i-9r5gewecjs/bdms_1.0.1.19_fix.js                 148 KB
```

## K.2 a_bogus 跑在一个自定义 VM 里

`frontierSign` **不做任何计算**:

```js
function _0x30e1fc(_0x1d19fc) {
  return window['_$webrt_1668687510'](
    '484e4f4a403f52430006382895ad75b5765f00d500000000000001021b00261d...',  // 6114 hex = 3057 字节
    _0x38ba41, _0x2356e9, _0x30e1fc, _0x1d19fc);                            // 三个宿主回调 + 用户输入
}
```

- 魔数 `484e4f4a` = `"HNOJ"`, 后面 `403f5243` = `"@?RC"`
- 之后全是 `02 1b 00 26 1d 00 21 1b 00 ...` 这样的**自定义指令**
- 整个 webmssdk 都是这样编译的, 至少 5 个函数各带一段字节码:
  `_0x38ba41` / `_0x45094b` / `_0x414c7c` / `_0x38c772` / `_0xd91281`

VM host 定义在 **webmssdk.js 开头**(`/** 1.0.0.20 */` 之后第一段):

```js
var w = 'undefined'==typeof window ? global : window;
w['_$webrt_1668687510'] = function(_0x13afdb, _0x113c4d, _0x106f2d) { ... }
                        //      字节码hex        宿主回调      宿主回调
```

**签名算法以字节码形式存在, 静态重写需要写一个 VM 解释器 —— 但没必要跑它。**

## K.3 已在纯 Node 里跑通

沿用 `protocol/secsdk_signer.js` 的 DOM stub 思路, 补齐后:

```
LOADLOG ["bdms.js:ok", "sdk-glue.js:ok", "webmssdk.js:ok",
         "webrt=function", "acrawler=object"]

API ["frontierSign:function", "getReferer:function", "init:function",
     "isWebmssdk:boolean", "report:function", "setConfig:function",
     "setTTWebid:function", "setTTWebidV2:function", "setTTWid:function",
     "setUserMode:function", "__esModule:boolean"]

frontierSign({"X-MS-STUB": md5(...)})  =>  {"X-Bogus":"6hA74UEMGU59mUG/"}
```

**Web Runtime VM 在 Node 里正常执行, 吐出真签名。**

### 踩到的坑

1. **UMD 撞 `require`**: 直接 `(0,eval)(src)` 时 webmssdk 走 CommonJS 分支,
   报 `require is not defined` 后**中断**, `byted_acrawler` 成了空对象
   (`Object.getOwnPropertyNames` 返回 `[]`)。
   解法: 加载前设 `g.require = require; g.module = undefined; g.exports = undefined;`
   让它走浏览器分支, 挂到 window。改完 API 全部就位。
2. **VM host 在 webmssdk 而非 bdms**: 一开始误以为 `bdms.js` 提供 VM,
   实际 `bdms.js` 里搜不到 `webrt`; 是 webmssdk.js 加载后才出现
   `webrt=function`。
3. **不能用固定向量校验**: 同一输入连续三次调 `frontierSign` 分别得到
   `6hA74UEMGU59mUG/`、`60z96tmKu7Zk9mfj`、`64dGpi4ySA4PeRYE` —— 
   **签名含随机数和时间戳, 每次都不同**。只能实发校验, 不能对拍。

## K.4 还差什么

| 项 | 状态 |
|---|---|
| 签名器定位 | **完成** (`byted_acrawler.frontierSign`, webmssdk 1.0.0.20) |
| 算法实现方式 | **确认在自定义 VM 字节码里** (`HNOJ` 魔数) |
| VM 在 Node 执行 | **完成** —— 签名器可离线调用 |
| 简易层 `X-Bogus` (16 字符) | **已能产出** |
| 完整 `a_bogus` (192 字符) | **未拿到** |

`frontierSign` 吐的是 **16 字符的 `X-Bogus`**, 而 IM 的 `a_bogus` 是 **192 字符**,
走的是内部更完整的路径:

```js
_0x2356e9(url, ?, ?)    -> {'X-Bogus': _0x218b7a(kWebsocket, initialized, url, null, ?)}
_bdb873(url, body, ?)   -> {'X-Bogus': _0x218b7a(kHttp,       initialized, url, body, ?)}
```

这两个**没有挂在 `byted_acrawler` 上**(公开对象只有 frontierSign)。
另外 `bdms` 会包装 `fetch`(实测 `fetch.toString()` 已是 SDK 的 wrapper),
但直接调用**没有加签** —— 因为 SDK 还没 `init()`:

```js
byted_acrawler = { init, setConfig, ... }   // 需要先 init 才会签
```

### 下一步(明确且聚焦)

1. 用 `byted_acrawler.init(...)` / `setConfig(...)` 按页面里的方式初始化,
   再触发 patched `fetch`, 看 `a_bogus` 是否被自动加上。
   —— **代价最低, 最可能直接成功。**
2. 若仍不行, 直接驱动 VM: 从 webmssdk 里取出 `_0x218b7a` 那条 HTTP 路径对应的
   字节码, 连同宿主回调一起喂给 `window['_$webrt_1668687510']`。
3. 页面里 init 的真实参数可以从 CDP `Runtime.evaluate` 直接读
   (`byted_acrawler` 的 config 对象), 不用猜。

## K.5 工具沉淀

| 脚本 | 作用 |
|---|---|
| `_work/find_abogus.py` | 全量搜索 a_bogus / byted_acrawler / pbk |
| `_work/dump_abogus_ctx.py` | 打印签名相关上下文 |
| `_work/find_sign_api.py` | 找 SecureSDK 的签名入口 |
| `_work/probe_sdk_api.py` | Node 里枚举 SecureSDK API |
| `_work/grab_acrawler.py` | **CDP 取活页面的 byted_acrawler + 三个签名脚本 URL** |
| `_work/fetch_webmssdk.py` | 下载三个签名脚本 |
| `_work/analyze_webmssdk.py` | 分析 frontierSign / 字节码 |
| `_work/extract_bytecode.py` | 抽出 3057 字节的 VM 字节码 |
| `_work/run_webmssdk2.py` | **Node 里跑通 webmssdk, 调 frontierSign** |
| `_work/bdms_sign_test.py` | 验证 bdms 是否自动加签 |
| `_work/call_vm.py` / `call_vm2.py` | 定位 VM host 签名 (3+2 参数) |
| `_work/im_capture/a_bogus_bytecode.txt` | 抽出的字节码 (6114 hex) |
| `_work/im_capture/{webmssdk,bdms,sdk-glue}.js` | 三个签名脚本 |

安全状态: 全程离线, 未向抖音发任何请求; 只用抓包里的既有签名向量做对照。

# 附录 L (F3, 2026-10-21): 陌生人首信 ——"只能回, 不能开" 的闭环方案

## L.1 定性结论

- 发送链路 (`im_send.SendGate`) 的**陌生人首信闸门是对的, 保留**:
  没有 `conversation_id` 就不允许发 (会触发 create → 未解决)。
- 会话创建通道的上游仍被协议拦截 (见附录 H): `/v2/conversation/create`
  离线复核仍是 `status=1 invalid access param`, 没有 cookie+sign 的活会话跑不通。
- 因此 F3 的产品语义定为: **「回得了才回」** —— 只有对方先来信、本地已有
  该会话的 `conversation_id` 时才自动回; 主动给陌生人开首信继续结构化
  `unresolved`, 不伪造成功。

## L.2 决策矩阵 (AutoReplier.should_reply, 2026-10-21 定案)

按序短路, 命中即不回 (`reason_code` 进审计与 dry_run 输出):

| # | 判定 | reason_code |
|---|---|---|
| 1 | 非文本消息 (type≠7) | not_text_msg |
| 2 | sender 缺失 | no_sender |
| 3 | 发给自己自己 | self_message |
| 4 | im.auto_reply_enabled=False | auto_reply_disabled |
| 5 | im.kill_switch=True | kill_switch_on |
| 6 | im.mode=draft | im_mode_draft |
| 7 | 白名单非空且对方不在名单, 且 im.mode≠auto_full | not_in_whitelist |
| 8 | 同 peer 冷却未到 (im.auto_reply_peer_cooldown_s) | peer_cooldown |
| 9 | 小时配额用尽 (im.auto_reply_max_per_hour) | hour_limit |

- **白名单优先**: 名单内成员在 auto_whitelist / auto_full 都回;
  名单外"陌生人"只在 auto_full 回 (这是 F2 前端面板文案,F3 补齐动效)。
- 冷却与配额的审计是**双写**: im_auto_replies(skipped) + event_log
  `im.auto_reply.rate_limited`, 不含任何敏感原文。

## L.3 防重四层

1. `auto_reply_exists` (老表, im_auto_replies 有记录) → 处理过。
2. 新表 **im_reply_log**(account_id, conversation_id, msg_id, in_create_time,
   engine, text_hash, status, sent_at), PK (account_id,cid,msg_id):
   `write_im_reply_log` 幂等 (INSERT OR REPLACE), `im_reply_seen` 查询。
3. 会话水位: `im_reply_watermark` 取该会话 MAX(in_create_time);
   更早的同轮消息视为已处理, 避免乱序/补播重发。
4. dry_run **零副作用**: 不送 LLM 计账 (模板例外)、不写 im_reply_log、
   不推进水位。

## L.4 同会话上下文 (F3 核心能力)

- 发送固定走 `reply_in_conversation(...)`: 带 conversation_id, 不 create。
- AI 上下文**只取本会话**最近 `im.auto_reply_context_turns` 轮
  (`_collect_history`), 严格 conversation_id 过滤, 其它会话的聊天记录不进窗。
- 不走 LLM 通路 (如未配置) 时降级固定模板
  (model=`template(fallback: 无可用 LLM)`);允许拒答 (allow_refusal) 成立时
  **只审计不发送** (im_auto_replies 记 skipped, 原因含「拒答」)。
- 缺 conversation_id 的消息 → 落**人工队列** (pending, 原因
  「缺 conversation_id」), 与陌生人首信 unresolved 同一语义面板。

## L.5 在线验证结论 (诚实记录, ≤3 次预算)

本次只允许只读 GET + 对自家 uid (78385063547) 的一次测试消息。实做:

1. 离线账号库 (console/data/accounts.json, SecretBox 加密) 仅有
   账号 77ba7fe1b323 (uid 78385063547, 有 sessionid); 对该账号直接用
   `/v1/conversation/get_list` 做只读探测 →
   `IMError: /v1/conversation/get_list -> status=1 b'unexepcted session length'`
   (IM 会话 cookie 已失效, 无法离线实证任何陌生人路径)。
2. GET `http://127.0.0.1:8848/api/im/conversations?source=live&limit=3` →
   `{"detail":"unauthorized"}` (8848 控制台需本机登录态, 本次未持凭据)。
3. 预算未动用测试消息 (没有可验证的 create 通径, 发了也只会撞 L.1 的闸门)。

结论: **无法确立「能替陌生人首信」的任何依据**; 未解决项保持
`reason_code='stranger_no_conversation'` +
`hint='等对方先发来一条后可回复…'`, 由前端与 dry_run 如实透出。

## L.6 本轮新增/改动 (文件:行号)

- console/store.py: 表 im_reply_log + `im_reply_seen` / `im_reply_watermark`
  / `im_reply_log` / `write_im_reply_log`。
- console/im_send.py: `IMSender.send_text(require_existing_conversation=…)`
  + `reply_in_conversation()` (缺 cid 直接 SendBlocked "no_conversation")。
- console/im_reply.py: `should_reply()` 决策矩阵、`_collect_history()`
  会话内上下文、`_finalize()` 双审计、`run_recent()` / `dry_run_recent()`
  / `dry_run_rows()` (纯决策)。
- console/api.py: `POST /api/im/auto_reply/run` 与
  `POST /api/im/auto_reply/dry_run`; sync 落库后的既有 `handle_rows`
  触发钩子保留; `send_to_uid` / 批量发送的未解决项补
  `reason_code="stranger_no_conversation"`。
- web/src/components/AutoReplyPanel.tsx: im.mode 徽标 + 陌生人说明 +
  演练按钮 + 决策列表 (含 reason_code 展示)。
- web/src/i18n/im.ts: `im.auto.modeLabel/strangerOn/strangerOff/
  strangerNote/dryRunTitle/dryRun/dryNote/dryRunEmpty` (zh+en)。
- tests/test_im_stranger_auto_reply.py: 8 例全过
  (陌生人范围/白名单优先+冷却/小时限量/上下文隔离/防重/演练零副作用/
  拒答只审计/缺会话拦截); 全仓 pytest **218 passed**; `npm run build` 通过
  (web 产物已重编入 console/static)。

诚实限制: LLM 未配置时 AI 引擎自动降级模板, 这是**功能降级不是静默失败**
(model 字段与 UI 徽标均有体现); 陌生人首信依旧是协议级未解决项,
本轮仅补齐其产品化呈现与测试, 不应视为已攻破。


---

# 附录 M: W4b 接管收束 (2026-10-21 夜)

本附录记录接管上一轮同名代理残局后的审查结论与本轮增量。诚实原则: 「会话源当前全部离线, 任何含魔法修复话术的表述都不成立」。

## M.1 残留审查结论

| 对象 | 结论 |
|---|---|
| console/im.py | 完整 (CHAT/conversations/tickets/resolve/create/send 均有实现与调用方), 无 TODO/半截 wire |
| console/im_send.py | 完整 (SendGate 三层闸门 + reply_in_conversation + ws 帧); 上轮已落盘无断点 |
| console/im_reply.py | 完整 (决策矩阵/水位/防重占位/双审计) |
| api.py im 路由段 | sync / auto_reply(run,dry_run,pending,resolve) / send / ws 挂点完好 |
| auth_pc_import | 半截: 活 Cookies 被运行中的客户端独占锁定时 PermissionError 直接上抛, 无快照回退 → 本轮补 |
| im_session_import | 半截: 只支持导入到已存在账号, 账号库空时 404 → 本轮补导入即建号 |
| 陌生人 create 探测 | 缺失: 参数消融实验散在 _work/x2_im_create.py, 无端点/无审计/无预算闸 → 本轮补 |

## M.2 账号真相 (重查)

- `/api/accounts` 现返回 0 账号; accounts.json 最后写入 20:34 (空库), 备份
  `accounts.json.bak-20261021-115505` 与 `bak-20261020-081715` 各含 1 个历史账号,
  uid 均为 78385063547 (与 W4 G.4 抓的 son 一致)。漂移链 77ba→aa777→ba717 实为
  单会话策略: 每次重新登录都会把上一会话顶掉 (指纹:
  `im_session_invalid + beat session_expired` = `session_kicked_or_expired`)。
- event_log 里没有 accounts.delete 审计 —— 删号动作未留痕, 建议账号区补
  `accounts.delete` 事件 (他人区缺陷, 只记不改)。
- `/api/collector/rooms` 「没有可用账号」由此成立, 不是接口误报。

## M.3 会话源决战结论 (证据)

| 源 | 探测 | 结果 | 判定 |
|---|---|---|---|
| PC 客户端快照 Cookies.bak_20261021191155 | beat + im 各 1 次 | beat `session_expired` (ec=401), im `im_session_invalid` | `session_kicked_or_expired`: 已被后续登录顶掉, 不可用 |
| PC 客户端活库 Cookies (运行中) | copyfile / ro-sqlite / vss | 全部拒绝 (独占锁) | 活会话结构上读不出, 只有客户端退出后可读 |
| 网页 cookies | 无样本可探 (账号库空) | - | 历史证样同 `session_kicked_or_expired`; 纯 web 扫码会话早经实测为出生即死 |
| WS routes (frontier-im / pc) | 附录 J | 发送只走 HTTP | 维持原结论, 本轮无需再探 |

所以本轮把「账号库空 + 全源离线」的兜底链路补齐 (离线即测, 零魔法):

1. `pc_session.read_pc_cookies_any()` — 活库锁定时按 mtime 依次回退
   `Cookies.bak_*` 与 `Partitions/*/Network/Cookies`, 结果带 `source` 与
   「快照可能滞后」提示; `auth_pc_probe` / `auth_pc_import` 均已接线。
2. `POST /api/im/session_import` — 新顶层入口: 只读校验 (IM get_list +
   passport 心跳) → uid 自证 → 同 uid 现号自动选中 / 无则建号 (`create`
   显式可控) → 写 IM 专用 sessionid (不动网页 cookies) → 立即同步一轮
   (期间 im.mode 压 draft, finally 还原)。校验不过零落库。
3. `POST /api/accounts/{aid}/im_session_import` — 保留原语义, 新增
   `create_if_missing` 与 `account_id="new"` 建号闸。

唯一的活路径是「等一份仍然存活的登录态粘贴进来」(官方 web 扫码或 PC 客户端
退出后导出的 cookies), 导入端点会作证它, 通过才落库。任何「神奇恢复已有死
会话」的说法都不成立。

## M.4 陌生人 create 探测 (零消息)

新端点 `POST /api/im/stranger/create_probe` (审计 `im.create.probe`
begin/done, 默认 ≤3 uid/次, 可由 `im.create.probe_max_uids` 调 1..5):

- 变体: v2(609) create → (可选) v1 路径对照 → (只读) get_info_list 复查 ticket;
- 审计先行: begin 事件在任何网络请求之前写入;
- 无消息面: 探测链只串 create / get_info_list, 无任何 send 调用路径。

协议辨识对照表 (历史实测汇总):

| 参数面 | 实测结果 | 判定依据 |
|---|---|---|
| `{type:1, participants:[peer], persistent:1, idem:uuid}` → /v2/conversation/create (609) | `status=1 invalid access param` | A.2 消融 (2026-10-17) |
| 同参数但 path=/v1 (609) | 拒 | 2026-10-19 x2 探测 |
| 本轮离线代码变体 | 统一映射 `invalid_access` | 附录 A.2 + 本轮单测 |
| 已存在会话 (对方先来信) | get_info_list 直接返回 ticket | W4 实测 |

结论维持: create 通道在 access 凭证缺失时结构上拒绝; 产品语义仍为
「对方先来信 → 原会话可回」 (`stranger_no_conversation` unresolved)。一旦有
活会话, `create_probe` 可零消息跑一次把上表以 live 数据填实。

## M.5 AutoReplier 端到端

链路离线全套可证 (mock IM): sync 落库 (`store.im_messages`) →
`AutoReplier.run_recent` / `dry_run_recent` → `should_reply` 决策矩阵 →
`reply_in_conversation` (原会话固定, conversation_id 直传) → 双写审计。自家
uid 回复 dry_run + run 的完整流程在 tests (ReplyChain / WatermarkDisarm +
本轮 14 case)。真实服务端 E2E 仍需一份活会话 (同 M.3 结论)。

## M.6 本轮文件改动

| 文件 | 内容 |
|---|---|
| console/api.py | `_im_session_import_core` + `POST /api/im/session_import` + `POST /api/im/stranger/create_probe` + pc import/probe 快照回退接线 |
| console/pc_session.py | `read_pc_cookies_any` (活库锁定 → 快照回退) |
| web/src/pages/Accounts.tsx | `ImPasteImportCard` (建号/现号粘贴导入卡, 未触指纹区) |
| web/src/i18n/im.ts | `im.pasteImport.*` zh/en 十一键 |
| tests/test_im_channel_v5.py | TestCreateOnImport(4) + TestStrangerCreateProbe(5) |
| tests/test_pc_session.py | 快照回退 2 case |
| web build | console/static 已重编 (index-BhHgRDzs.js) |

测试基线: 排除他人区文件后全仓 298 passed; 仅存的 5 failed 全部位于
test_parse_media_v5.py (W3 区, 1 例) 与 test_plugins_harness.py (W2 区,
4 例), 与本轮无关且未代改。

## M.7 诚实差距

1. 8848 现网服务未重启 (边界禁止), 新端点/快照回退在现网进程里仍为旧代码;
   live 调用需等下一次由运维方重启后进行。
2. 自家 uid 的「真实 sync ≥1 条入库 + template dry_run + run 回帖记账 + 恢复
   auto_full」当轮未跑 —— 账号库空且全部样本 `session_kicked_or_expired`,
   无法诚实地完成; 链路本身离线全绿。
3. 陌生人 create 打通与否的 live 数据未产出 (同上)。
4. PC 客户端活库读取依赖客户端退出; 客户端长开期间只能用快照路径。

---

# 附录 N: 桌面通道（aid=339757, imapi3-normal）路由表实测修正 (2026-10-27)

## N.1 结论先行

桌面 IM 的请求路由是 **`/{版本}/{域}/{动作}`** 形式（与 web 通道同名）。
**自造路径会被服务端拒绝**，且返回体不报 404，而是信封内的
`status_code=500 + error_desc='StatusCodeRouteNotFound'`：

```
[req] POST https://imapi3-normal.zijieapi.com/v1/get_configs   (cmd 2017)
[resp] cmd=2017 status_code=500 log_id=2026102717133794AA33ED75 \
       error_desc='StatusCodeRouteNotFound' body_len=0
```

## N.2 实测（真实账号会话，uid=78385063547；只读、未发消息）

| cmd | 路由（桌面） | 请求体 | 实测结果 |
|---|---|---|---|
| 203 | **`/v2/message/get_by_user_init`** | `messages_per_user_init_v2_body{cursor=1}`（inboxType=1） | ✅ `status_code=0` `'OK'` **body≈923 KB**（真实会话/消息首屏） |
| 2006 | **`/v1/conversation/list`** | `get_conversation_list_body{...}` | ✅ `status_code=0` `'OK'` |
| 2017 | **`/v1/config/get`** | 空 inner | ✅ `status_code=0` `'OK'` body=521 B（IM 信封健康检查） |
| 2005 | —— 见 F.3 —— | — | ⚠ 桌面无 protobuf 路由 |
| 100 | `/v1/message/send` | `SendMessageRequestBody` | 沿用既有（与 web `SEND_PATH` 同名） |
| 301 | `/v1/message/get_by_conversation` | `messages_in_conversation_body{...}` | 参考 SDK 口径 |
| 605 | `/v1/conversation/participants_list` | | 参考 SDK 口径 |
| 608 | `/v2/conversation/get_info` | | 参考 SDK 口径 |
| 609 | `/v2/conversation/create` | | 参考 SDK 口径 |
| 603/650/651/652/701 | `/v1/conversation/delete`·`add_participants`·`remove_participants`·`leave`、`/v1/message/delete` | | 参考 SDK 口径 |
| 410 | `/v1/client/user_action` | | 参考 SDK 口径 |

来源：
- 参考 SDK `_work/ref_douyin_im/src/services/im/inbox.ts`（203/2006/301）、
  `actions.ts`（603/605/608/609/650/651/652/701/410）；
- 本仓 web 端已验证映射 `console/im.py`（`/v1/message/send`、`/v2/conversation/get_info_list`、
  `/v1/conversation/get_list`、`/v1/conversation/get_ticket`、`/v1/config/get`）。

## N.3 cmd 2005（get_ticket）在桌面通道不可用

- 自造 `/v1/get_ticket` → `StatusCodeRouteNotFound`；
- web 用的 `/v1/conversation/get_ticket` 在桌面 host 上返回 **JSON** 而非 protobuf：
  `{"BaseResp":{},"Header":{},"Method":0,"Service":0}`（即该路径属于另一套协议面）；
- 参考 SDK 全程**不调用 2005**：会话票据随会话对象下发
  （`ConversationInfo.ticket=11`；抓包侧 `ConversationInfoV2.ticket=4`，见 D.3）。
  ⇒ 需要 ticket 时从 `get_threads()`（cmd 203）的会话数据里取。

## N.4 已落地的生产实现

`console/im_desktop.py`：
- `DesktopIMClient.get_configs()` → cmd 2017 + `/v1/config/get`（健康检查）；
- `DesktopIMClient.get_threads(cursor)` → cmd 203 + `/v2/message/get_by_user_init`；
- `DesktopIMClient.get_ticket()` → **显式 RuntimeError**（附原因与替代路径），防止再踩 2005。

