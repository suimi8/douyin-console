# 私信发送链路 — 交接路线图

> 状态截至 2026-10-18。结论原文见 `console/IM_FINDINGS.md` 附录 A–K。
> UI 呈现见控制台「研究 → 能力总览」(`/capability`)。
> 安全红线：未经用户明确给出接收人、会话与文本，不得发送真实私信。
>
> **2026-10-20 代码现状（以此为准）**：真实发送仍走 HTTP
> `POST /v1/message/send`，但成功判定不再只看 `status=0`，必须有
> `server_message_id`；发送层默认 `dry_run=true`，配额改为
> `reserved -> ok/error` 预占，失败/歧义不消耗额度。具体实现见
> `console/im_send.py`、`console/im_limits.py`、`console/im_reply.py`。

---

## 1. 一句话现状

**协议已经摸清，发信已用纯 Python 端到端打通（2026-10-18 实测 3/3，发信不需要任何签名）。**

---

## 2. 已经拿到的（可复现）

| 项 | 结论 | 证据 |
|---|---|---|
| WS 握手 | HTTP 101，纯 Python 无浏览器重放成功 | `_work/fws_replay.py` |
| 握手 URL | `wss://frontier-im.douyin.com/ws/v2?device_platform=web&version_code=fws_1.0.0&access_key=…&fpid=9&aid=6383&device_id=78385063547&xsack=0&xaack=0&xsqos=0&qos_sdk_version=2` | 附录 H |
| 另一条通道 | `frontier-pc.douyin.com` + `fpid=32` + `device_id=7630150606146504226`（19 位 webId），并存 | 附录 I/J |
| 子协议 / 帧类型 | `Sec-WebSocket-Protocol: pbbp2`（PC 版是 `binary, base64, pbbp2`），`binaryType=arraybuffer` | 附录 F/H |
| 握手请求头 | **全是标准浏览器头，无任何自定义头** | 附录 H |
| access_key | `md5(fpID + 盐 + deviceID + 盐)`，SDK 实算与 Node md5 **4/4 一致** | 附录 G |
| 盐按 fpID 绑定 | fpID=32 与 fpID=9 各有各的盐 | 附录 H.4 |
| 帧信封 | protobuf：f1 SeqID / f2 LogID / f3 service / f4 method / f5 headers[] / f6 `"pb"` / f7 命令 / f8 body | 附录 I |
| 推送 service | IM 推送 `service=5`；bytelink 用 9999(客户端) / 8888(服务端) | 附录 I/J |
| **发送走 HTTP** | `POST https://imapi.douyin.com/v1/message/send`，**不走 WS** | 附录 J |
| 发信 query | **为空**（实测：`a_bogus`/`msToken`/`verifyFp`/`fp` 均不需要，服务器不校验） | 发信链路打通报告 |
| 发信请求头 | `x-tt-session-dtrait` + `bd-ticket-guard-*` 全套 + `application/x-protobuf` | 附录 J |
| 发信成功判定 | HTTP 200 + `status=0` **且必须解析出 `server_message_id`**；仅有 `status=0` 可能是静默失败。响应头 `x-ms-token` 可轮换 | 附录 J / 2026-10-20 代码修正 |
| bd-ticket-guard 头 | `protocol/secsdk_signer.js` 能在 Node 生成 | 附录 B/C |
| dTrait 指纹 | `protocol/dtrait_probe.js` 产出 34 个 `str_N` 字段 | 附录 D |
| 签名器定位 | `byted_acrawler.frontierSign`，来自 `c-webmssdk/1.0.0.20` | 附录 K |
| 签名算法形态 | 自定义 VM 字节码，魔码 `HNOJ`，由 `window._$webrt_1668687510` 执行 | 附录 K |
| **签名器已在 Node 跑通** | webmssdk VM 在纯 Node 执行，`frontierSign` 能吐出真实 `X-Bogus` | 附录 K.3 |

---

## 3. 被推翻的判断（别走回头路）

| 曾经的错判 | 实测 |
|---|---|
| 发送走 WebSocket | 走 HTTP；抓 118 帧全 RECV 零 SENT |
| WS 握手需要 native 凭据 | 只需 access_key（纯 MD5），握手头全是标准浏览器头 |
| bd-ticket 头与 IM access 无关 | 那是无效实验——只发了裸 protobuf。真实请求里这些**同时存在** |
| 只有一个 frontier host | `frontier-pc` 与 `frontier-im` 并存 |
| device_id 是 19 位 webId | 两条通道不同：fpid=32 用 webId，fpid=9 用 uid |
| a_bogus 要自己实现 | **不是发信前提**：实测 3/3 通过、服务端不校验；仅关乎复刻完整性 |
| 固定向量可校验签名 | **不行**，含随机数+时间戳，同输入每次结果不同，只能实发校验 |

---

## 3.5 本轮新增结论（2026-10-18 第二轮）

### 发信 body 已字节级复刻

`console/im_proto.py` 手写 protobuf wire 编解码，真实 2202 字节样本
`decode → encode` **回环完全一致**。结构：

```
顶层 34 字段: f1=100 f2=10019 f3="0.1.8" f4="" f5=3 f6=0
              f7="0d50935:feat/pc-im-group" f8=<信封> f9="0"
              f11="douyin_pc" f14="360000" f15×20=<kv 指纹>
              f18=1 f21="douyin_web" f22="web_sdk"
信封  f8.f100 = 消息体:
      f1 conv_id(str)  f2=2  f3 conv_id(int)  f4 对方资料 JSON
      f5×3 {s:mentioned_users, s:client_message_id, s:stime}
      f6=5  f7 <密文>  f8 client_message_id
```

### ⚠ 被推翻或修正的旧结论

| 曾经的错判 | 实测 |
|---|---|
| body 内嵌 gzip 块 | **没有**。逐字节解析全树，无 gzip；`0.1.8` 是 f3 的协议版本串 |
| 正文是明文 / aweType=501 | **先被推翻、后修正**：正文确实是明文（#4 content = JSON，`aweType=700`）；第二轮“121 字符密文”系 #7 ticket 误判 |

**修正记录**：第二轮把 #7 ticket 误判成正文密文，据此提出的 `B-1b` 已取消。
正文不加密、无 gzip —— B-1 生成器已交付且 11 项自检全过（见下表）。

### 已完成的四项

| 项 | 交付 | 自检 |
|---|---|---|
| B-1 信封复刻 | `console/im_proto.py` | 11 项通过 |
| B-3 日限额持久化 | `console/im_limits.py` + 接入 `SendGate` | 14 项通过 |
| B-4 WS 收信客户端 | `console/im_ws.py` | 回放 44 帧：34 push / 8 ack / 36 msg_dm / 26 conv_id |
| B-5 抓包产品化 | `console/capture_cli.py` | 5 项通过 |
| B-6 peer 过滤 | `console/im.py` | 13 项通过 |

修掉的实际缺陷（都是真 bug，不是补功能）：

- `im_ws.classify_frame` 把 `bytes` 的 cmd 拿去比 `str`、把 `str` 的 svc 拿去比 `int`
  → 34 个推送帧全被误判成 `other`，`is_dm` 恒为 False
- `im_ws.analyze_raw` 拿 header 的 **value** 去比 key（应比 key），且 msg_id 取字段 3
  → 实为字段 2
- `parse_pb` 按字段返回 **list**，但取 body 时代码当 `bytes` 用 → body 永远解不开
- `im_send.py` 整段建立在「发送走 WS + 正文明文」这个**已被推翻**的假设上
  → 已标 DEPRECATED 并改用 `build_http_body()`

---

### K-1 初始化 byted_acrawler，让 patched fetch 自动加签　★最优先

> **2026-10-18 第三轮已推进到"X-Bogus 自动加签成功"，详见 3.6 节。**
> 更新：发信**不需要签名**（query 留空即可，2026-10-18 实测 3/3，见 `发信链路打通报告.md`）；`a_bogus` 仅关乎复刻完整性。

**为什么最优先**：`bdms` 会包装 `fetch`（实测 `fetch.toString()` 已是 SDK wrapper），一旦 SDK 完成 `init()`，签名可能自动加上，不需要碰内部函数。

**做法**
1. 用 CDP `Runtime.evaluate` 在活页面读 `byted_acrawler` 的 init / setConfig 真实参数
2. 在 Node 里按同样参数调用 `init()` / `setConfig()`
3. 调 `setTTWid` / `setTTWebid` / `setTTWebidV2`（值分别是 ttwid 与 `7630150606146504226`）
4. 触发被包装的 `fetch`，在底层 stub 里打印它最终拿到的 URL，看 `a_bogus` 是否出现（注：默认白名单只签 `/web/report`，IM 路径不会被加签；发信已证明不需要签名）

**文件**：`_work/run_webmssdk2.py`、`_work/bdms_sign_test.py`
**关键坑（已修正）**：旧记录说"要设 `g.module/g.exports=undefined`"是**错的方向**——
那样确实不报错，但 UMD 会走 `factory(globalThis['byted_acrawler']={})`，也拿不到 API。
正确做法见 3.6 节：补齐 `module/exports/require` 让它走 CommonJS 分支，
再把 `module.exports` **回填**给 `window.byted_acrawler`。

---

## 3.6 K-1 重大进展（第三轮）

### 之前一直拿不到 API 的原因：UMD 走了 module.exports

`webmssdk.js` 的 UMD 尾部是：

```js
window['byted_acrawler'] || function (global, factory) {
  'object' == typeof exports && 'undefined' != typeof module
      ? factory(exports)                    // ← Node 下走这条, 不挂 window
      : ... factory(globalThis['byted_acrawler'] = {});
}(this, function (exports) { ... });
```

Node 里补了 `module/exports/require` 后，它把 API 填进 `module.exports`，
`window.byted_acrawler` **始终 undefined**。必须回填：

```js
if (mod.exports && Object.keys(mod.exports).length && !g.byted_acrawler)
    g.byted_acrawler = mod.exports;
```

回填后拿到 **11 个 API**：`frontierSign / getReferer / init / report /
setConfig / setTTWebid / setTTWebidV2 / setTTWid / setUserMode / isWebmssdk`。

### init 的真实契约

```
init(config) -> new _0x4dff2d(config)
  aid 必须是整数: {aid: "6383"} 会报 "option aid(Integer) is needed!"
  config schema (从 _0xeb6638 默认值完整还原):
    { boe, aid, dfp, sdi, enablePathList[], urlRewriteRules[], initialized,
      enableTrack, track{unitTime,unitAmount,fre}, triggerUnload,
      region, regionConf{host[]}, umode, v, _enableSignature[], perf, xxbg }
```

### 两个致命顺序/白名单坑

1. **`xmst` 必须在加载 webmssdk 之前写进 `localStorage`**
   模块顶层就执行 `_0x37f15d()` → `localStorage['xmst']`，据此填
   `_0x402a35['msToken']` 并把 `msStatus` 从 `init(0)` 置为 `asgw(5)`。
   状态枚举 `_0x34d0be = {sec:9, asgw:5, init:0}`。**后设无效**，签名会缺 msToken。
2. **`enablePathList` 是路径白名单**
   `_0x356226(url)` 遍历 `_enablePathListRegex` 决定是否处理该请求。
   默认只注册了 `['/web/report']`，所以 `/v1/message/send` 永远不会被签名。
   必须 `init({aid, enablePathList: ['.*']})`。

### 已跑通的部分

配好上述两项后，SDK 会**自动**往 URL 追加 `msToken` + 签名：

```
&msToken=<184 字符>                        ← 自动补全
&X-Bogus=DFSzs5VOxFdK5mD1CIp7KnsNhy87      ← 24~28 字符
```

`path-exact`（只放 `/v1/message/send`）时 www 域不签名，`path-any` 时两域都签
——证明白名单判定确实生效。

### a_bogus（192）——已定位到 bdms，并已跑通（2026-10-19）

现场抓栈把生成器钉死在 `bdms_1.0.1.19_fix.js`：114 次命中的栈顶固定为
`d (2:131912) → X (2:131083) → XMLHttpRequest.n (2:130952)`。
`bdms.js` 已下载（147,530 B，SHA256 `A0E46F84…`），在 Node + 浏览器 stub 里
`init({aid:6383,pageId:1,paths:['.*']})` 后用 XHR 触发，可稳定产出 188/192 字符
`a_bogus`（单次 ~2 ms）。交付：`protocol/abogus_bdms.js`、`protocol/abogus_bridge.py`、
`protocol/test_abogus.py`；细节与未决项见 [`A_BOGUS_BDMS.md`](A_BOGUS_BDMS.md)。

**仍未做**：服务端验收（www 域被 `ArgusSecurityPlugin: Signature Not Found` 拦，
需要完整 `x-secsdk-web-signature` 头）；纯 Python 重写（载荷整体加密，需继续逆 VM）。

以下保留 2026-10-18 对 webmssdk 的定性分析，避免再走回头路：

追到 `_0x218b7a` 本体后可以定性了。源码里只有两个包装器，**都硬编码返回 `X-Bogus`**：

```js
function _0x2356e9(url, ?, ?) {
  return {'X-Bogus': _0x218b7a(_0x401cab['kWebsocket'], initialized, url, null, ?)};
}
function _0xbdb873(url, body, ?) {
  return {'X-Bogus': _0x218b7a(_0x401cab['kHttp'],       initialized, url, body, ?)};
}
```

`_0x218b7a` 本身只往 VM 喂一个打包头：
```
header = (pathConst << 6) | (initialized << 5) | ((100 * random()) << 17)
```
由 VM 算出 payload，**参数名是 JS 包装器写死的**。所以
**webmssdk/c-webmssdk 永远产不出 `a_bogus`** —— 它是另一套 SDK 的产物。

全量搜索 `_work/im_capture/*.js`：
- `a_bogus` 字面量只出现在**已签名 URL 记录**里（im_proto_bundle 11 处、
  secure_sdk_chunk 22 处、index_runtime 2 处），全是抓包数据，不是代码
- `imapi.douyin.com` 只出现在 `index_runtime.js`，且逐条都是
  mitmproxy 的 net-export 记录（`proxy_mode: mitmcert` / `sni` / `cipher_list`）

**结论：imapi 域的签名器是运行时动态加载的，我们的抓包集合里根本没有它。**

### 下一步该怎么拿（换思路：别猜，去现场抓栈）

既然代码不在手上，最直接的办法是让活页面自己告诉我们是谁加的：

1. CDP 在 im 页注入探针，包装 `URL` / `URLSearchParams.prototype.set` /
   `append` / `fetch` / `XMLHttpRequest.prototype.open`
2. 一旦拼出 `a_bogus=`，立刻 `console.trace()` 拿调用栈
3. 栈顶所在的脚本 URL 就是签名器 chunk —— 用 CDP `Debugger.getScriptSource` 取源码
4. 与已有的 `console/capture_cli.py` 合并成一条命令（`python -m console.capture_cli
   start --trace-signer`），顺带满足 B-5

这条比继续啃 387KB 混淆代码快得多，而且一次就能拿到确凿的脚本。

### 附带：第二份独立抓包印证了 B-1 信封

`index_runtime.js` 里的 net-export 记录显示，`imapi.douyin.com` 上
`/v1/message/get_user_message`、`/v1/stranger/get_conversation_list`、
`/v1/message/send` 都是 `POST` + `application/x-protobuf`，
body 明文片段：

```
R 0.1.8   0d50935:feat/pc-im-group   ...   douyin_pc   r 360000
```

正好对应 `im_proto` 解出的 `f3="0.1.8"` / `f7="0d50935:feat/pc-im-group"` /
`f11="douyin_pc"` / `f14="360000"` —— **信封结构被第二份独立抓包交叉验证**。

### 附带解决：msToken 来源已定位（K-3）

```js
_0x4dad69 = {'cn': {'host': 'https://mssdk.bytedance.com'}}
_0x241cca = ['/web/report']
// => reportUrl = https://mssdk.bytedance.com/web/report
```

msToken 由该接口下发，落盘到 `localStorage['xmst']`，
配套 `localStorage['xmstr']` 存 `{"sTm":…, "acc":…}` 累积时间。

### Node 侧还缺的 stub

WebGL 指纹会让 VM 抛 `getContextAttributes is not a function` 并**中断整条链**，
必须补 `getContextAttributes / getParameter / getSupportedExtensions /
getShaderPrecisionFormat / getProgramParameter` 等。

---

### K-2 直接驱动 VM 走 kHttp 路径　★K-1 失败时走这条

**做法**：从 webmssdk 里定位 `_0x218b7a(kHttp, initialized, url, body, ?)` 对应的字节码块，
连同它的宿主回调一起喂给 `window["_$webrt_1668687510"](bytecode, h1, h2, h3, input)`。
VM 是 continuation-passing 形式（`frontierSign` 传了三个宿主函数），所以宿主回调要一起给。

**文件**：`_work/analyze_webmssdk.py`、`_work/extract_bytecode.py`

### K-3 msToken 自动化获取

抓包里看到 SDK 通过 `/web/report` 一类接口下发 msToken。需定位下发接口。
短期可复用抓包里的现成值，长期要自动化；响应头 `x-ms-token` 可作为轮换后的来源。

### B-1 发信 protobuf body 生成器

按 `_work/im_capture/im_proto_bundle.js` 里的 `im_proto` schema 写生成器。
文本消息 `aweType=501`；body 含 `conv_id`、`aweType`、会话元数据（头像/昵称）与正文；
**注意实测 body 内嵌一个 gzip 块**（`0.1.8` 开头那段）。

### B-2 端到端发送 + 闸门接线

把 a_bogus + msToken + bd-ticket-guard 头组装进 `console/im_send.py` 的真实路径，
接上 `dry_run` / `kill_switch` / `allow_write` / 限流闸门。**默认仍 `dry_run=true`。**

### B-3 IM 日限额持久化

`im.daily_limit` 目前只展示未执行；每分钟限流只在进程内存，重启重置。
需落库并按日期计数，**发送前强制校验**。

### B-4 WS 收信接入会话同步

IM 推送帧结构已解出，缺客户端 subscribe 触发条件与首帧。
拿到后可替代/补充现有 HTTP 轮询。

### B-5 抓包流程产品化

交互抓包可用但靠手工。抽成 `console` 子命令：起 Chrome + 注 cookie + 抓帧 + 落 JSONL，
便于复现协议变更。

### B-6 修正 messages_by_user 的 peer 过滤

协议请求体不含 peer_uid，该接口返回**账号全部消息**，需按落库后的 `conversation_id` 过滤。

---

## 5. 复现入口

```bash
# WS 握手重放（无浏览器）
python _work/fws_replay.py

# 抓真实握手 + 帧（需要手工操作浏览器）
python _work/chrome_capture_handshake.py     # 抓握手
python _work/capture_interactive2.py         # 交互抓包，同时抓 HTTP 体
# 停止：新建 _work/capture_stop

# 签名器
python _work/run_webmssdk2.py                # Node 里跑通 frontierSign
python _work/grab_acrawler.py                # 从活页面取签名器 URL 与 API
```

---

## 6. 安全约束（务必保留）

- 未经用户明确给出**接收人、会话、文本**，不得发送真实私信
- 默认 `dry_run=true`；真实发送需 `dry_run=false + confirm=true`
- `im.kill_switch=true` 表示禁止发送
- 真实凭据只在忽略文件里（`console/data/accounts.json`、`console.db`、`master.key`），
  Node wrapper 经环境变量传 Cookie，不进命令行与日志
- 抓包期间若由用户手动发信，发给他自己的会话；agent 侧全程只读观测