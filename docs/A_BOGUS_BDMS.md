# a_bogus 复刻 —— bdms 1.0.1.19 实机运行版

> 2026-10-19。**结论：`a_bogus` 由 `bdms_1.0.1.19_fix.js` 生成，已在纯 Node 中跑通；
> 188/192 字符 token 可离线批量产出，单次约 2 ms，不需要浏览器、不需要 CDP。**
>
> **2026-10-20 注意**：1.0.1.20 的 blob/key 尚未完全还原，本文结论只对
> 1.0.1.19 负责；IM 发信实测不校验 `a_bogus`，不要把它当成发送前提。
> 干净 clone 还需补齐 `out/secsdk/`、`_work/browser_env.js` 等未跟踪资产。

---

## 1. 一句话现状

| 项 | 结果 |
|---|---|
| 生成器 | `https://p-pc-weboff.byteimg.com/tos-cn-i-9r5gewecjs/bdms_1.0.1.19_fix.js` |
| 触发方式 | bdms 在加载时替换 `XMLHttpRequest.prototype.open`；`xhr.send()` 时把 `a_bogus` 追加到 query |
| 输出 | 188 或 192 字符；字符集 `A-Za-z0-9+/=-`（`+` 被 `-` 替换，保留 `/`） |
| 解码 | 188 → 141 B；192 → 142 B（`==`）或 144 B（无 padding） |
| 结构 | 4 字节前缀 + 137–140 字节载荷（`String.fromCharCode` 分两次拼出） |
| 随机性 | 同输入每次不同；前 8 字符无固定位 |
| 性能 | 初始化 ~0.3 s；单次 1.8–6.6 ms（p50 ~2.1 ms） |
| 发信是否必需 | **否**。`发信链路打通报告.md` 实测 3/3，query 可空 |

---

## 2. 证据链（两份历史 + 一次现场抓栈）

### 2.1 workbuddy 记录（`.workbuddy/memory/`）

`MEMORY.md` L114–127 给出签名器链：

```
runtime_bundler_34_v2.js（策略引擎 + hook）
  → sdk-glue.js（glue）
  → bdms_1.0.1.19_fix.js（VM + base64 密钥）
  → captcha/index.js
```

并明确：`a_bogus` **不在 c-webmssdk**（1.0.0.20 内联源码 0 次）；长度 192 → 142 字节；
输入 = 完整 URL + 时间 + 随机。

`2026-10-18.md` L69–74 用 186 个样本做了输入依赖性实验：同 host/path/query、仅隔 0.39 秒，
签名就变；只改一个 query 值也变。L104 记录 imapi 66 条请求里只有 `message/send` 带
`a_bogus`，其余 query 为空。

### 2.2 opencode 历史（`ses_ec828e9a…`）

- 01:17 从活页面拿到 `window.byted_acrawler` 的 11 个 API，并抓到定义它的三个脚本：
  `c-webmssdk/1.0.0.20/webmssdk.es5.js`、`glue/1.0.0.64-fix.01/sdk-glue.js`、
  `bdms_1.0.1.19_fix.js`。
- 同一轮把 `frontierSign` 追到 `_0x218b7a`，确认 webmssdk 只有两个包装器、
  **都硬编码返回 `X-Bogus`**，所以 `a_bogus` 必然来自另一套 SDK。
- 23:20 `console/signer_trace.py` 抓栈，114 次 `a_bogus` 命中，栈顶固定为：

```
at d  (bdms_1.0.1.19_fix.js:2:131912)
at X  (bdms_1.0.1.19_fix.js:2:131083)
at XMLHttpRequest.n (bdms_1.0.1.19_fix.js:2:130952)
```

这条栈把“另一套 SDK”钉死为 bdms，且给出三个精确偏移：
`130952` = XHR 包装器，`131083` = VM 调用器，`131912` = 签名封装。

### 2.3 产物审计（`_work/agent_notes/D_artifacts.md`）

| 事实 | 值 |
|---|---|
| 文件 | `_work/cdnsrc/bdms.js`，147,530 B，SHA256 `A0E46F84…909E` |
| 同源 | 与 `out/sdksrc/tos-cn-i-9r5gewecjs_bdms_1.0.1.19_fix.js` 仅 CRLF/LF 差 1 字节 |
| 导出面 | `Object.keys(window.bdms) === ["getReferer","init"]` |
| init 键 | `aid,pageId,boe,ddrt,include,exclude,paths,mode,delay,track,slU`（Z[136..146]） |
| 字节码 blob | offset 92099，base64 38,780 字符 → 29,084 B，key=251，raw-deflate → 86,939 B |
| 字节码表 | Z=1001 条字符串；796 条记录；`f` 指令流 55,673 个值；游标刚好耗尽 |
| 关键字符串 | Z[154]`XMLHttpRequest`、Z[155]`open`、Z[156]`send`、Z[165]`msToken`、Z[220]`a_bogus`、Z[244]`/web/r/token` |

---

## 3. 最小可复现调用

```js
// 1. 在 Node vm 里装浏览器 stub（_work/browser_env.js）
// 2. 加载 bdms.js
vm.runInContext(fs.readFileSync('_work/cdnsrc/bdms.js', 'utf8'), ctx);

// 3. 必须 init，且 pageId 为真值、paths 含目标路径
window.bdms.init({ aid: 6383, pageId: 1, paths: ['.*'] });

// 4. 用 XHR 触发（签名发生在 send，不是 open）
const x = new XMLHttpRequest();
x.open('GET', 'https://www.douyin.com/aweme/v1/web/aweme/detail/?...', true);
x.send(null);
x._url;   // 已追加 &a_bogus=...
```

**三个静默陷阱**（都实测过）：

1. 不 `init` → 不签名，也不报错；
2. `pageId: 0` → 不签名；
3. 缺 `paths` → 不签名。

`paths` 是路径白名单（正则）；`['.*']` 等价于全放行。

---

## 4. 输出结构

一次签名的 `String.fromCharCode` 调用：

```
第 1 次：4 字节     （前缀，每次随机）
第 2 次：137–140 字节（载荷；常见 138/140）
合计 141–144 字节 → base64 → 188/192 字符
```

- 188 字符对应 141 字节（4 + 137），载荷长度会随机差 1–3 字节，因此 188/192 都会自然出现。
- 字符集 65 个：`A-Za-z0-9+/` 加 `-`、`=`；**没有 `_`**。解码时把 `-` 还原成 `+` 即可。
- 144 字节的 token 无 `=` padding；142 字节的 token 末尾 `==`。
- 全样本**没有任何恒定字节位**（0 个常量偏移），首字节也不是固定版本号；
  载荷整体被加密/混淆，不能靠“找时间戳”直接读结构。

---

## 5. 交付物与用法

### 5.1 Node CLI

```bash
node protocol/abogus_bdms.js "https://www.douyin.com/aweme/v1/web/aweme/detail/?device_platform=webapp&aid=6383&aweme_id=1"
# { ok: true, len: 192, a_bogus: "...", signedUrl: "...&a_bogus=..." }
```

### 5.2 Python 常驻桥

```python
from protocol.abogus_bridge import ABogusSigner

sg = ABogusSigner()                     # 拉起常驻 Node，~0.3 s
r = sg.sign("https://www.douyin.com/aweme/v1/web/aweme/detail/?...")
r["a_bogus"]                            # 192
r["signedUrl"]                          # 已追加
sg.close()
```

### 5.3 自检

```bash
venv\Scripts\python.exe protocol\test_abogus.py
# 12 项全过：长度 188/192、唯一性、字符集、单 a_bogus、解码长度、并发、重开
```

实测统计（20 次）：min 1.77 ms / p50 2.09 ms / p95 6.6 ms / max 6.6 ms；
长度集合 `{188,192}`；4 线程并发 20 次无串号。

---

## 6. 与 webmssdk 的关系（别再走回头路）

| | webmssdk / c-webmssdk | bdms |
|---|---|---|
| 入口 | `window.byted_acrawler.frontierSign` | `window.bdms.init` + XHR hook |
| 产物 | `X-Bogus`（16 字符）+ `X-MS-STUB` | `a_bogus`（188/192 字符） |
| 包装器 | `_0x2356e9` / `_0xbdb873` 硬编码 `X-Bogus` | 字节码内直接 `append('a_bogus', …)` |
| 用途 | www 域普通接口 | 风控/IM 等需要 a_bogus 的请求 |

`frontierSign` 的 VM 与 bdms 的 VM 不是同一段字节码；前者算 X-Bogus，后者算 a_bogus。
`protocol/bogus_signer.js` 仍然只产 X-Bogus，不要拿它冒充 a_bogus。

---

## 7. 未决与限制（诚实说明）

1. **服务端验收未做。** 生成的 token 没有回放验证。www 域当前被
   `ArgusSecurityPlugin: Signature Not Found` 拦截，需要 `x-secsdk-web-signature` 等
   完整头，单换 `a_bogus` 无法隔离验证。IM 发信本身不需要签名，也不能用来验证。
2. **纯明文算法未还原。** 目前是“原版 SDK 黑盒运行”，不是 Python 重写。
   载荷整体加密，无恒定字节位；要纯 Python 需继续逆 VM 指令集（796 条记录、
   55,673 个指令值），成本高。
3. **188/192 的精确触发条件未定。** 已知载荷长度会随机差 1–3 字节，
   但哪一字段导致 137 vs 140 尚未定位。
4. **环境一致性未验证。** UA/屏幕/canvas/cookie/msToken 中哪些进入签名、
   是否必须与账号绑定，未做跨机器实验。
5. **1.0.1.20 未适配。** 其 blob 长度、key 均不同（148,036 B，blob 38,436 字符）。
6. **msToken 不参与本地生成。** init 会向
   `https://mssdk.bytedance.com/web/r/token?ms_appid=6383` 发一个自带 a_bogus 的请求，
   但在我们的 stub 里该请求不返回，a_bogus 仍能正常生成。

---

## 8. 建议的下一步

1. **接入客户端（低风险）**：给 `protocol/douyin_client_v4.py` 加一个
   `signer="bdms"` 选项，用 `abogus_bridge` 替换现在的 `X-Bogus` 冒充；
   默认仍走免签路径，避免改变已验证行为。
2. **服务端验收（需要完整头）**：从 HAR 或活页面取一份带
   `x-secsdk-web-signature` 的请求，只替换 `a_bogus` 做 A/B；这是唯一能证明
   “token 被接受”的实验。
3. **纯 Python（可选，成本最高）**：先给 `bdms_z_records.json` 的 `f` 流写反汇编器，
   从 `rec 105`（XHR 包装）→ `rec 141`（环境采集）→ 载荷封装函数逐层定位；
   不建议在没有验收需求时开工。
4. **版本漂移**：把 SDK 文件、blob offset、key 提取写成配置，支持 1.0.1.20。

---

## 9. 复现入口

```bash
# Node 单次
node protocol/abogus_bdms.js "<url>"

# Python 常驻桥 + 自检
venv\Scripts\python.exe protocol\abogus_bridge.py
venv\Scripts\python.exe protocol\test_abogus.py

# 重新解 bdms 字节码（已有产物）
python _work/bdms_decode.py

# 现场抓栈（需要已登录 Chrome）
python -m console.signer_trace --cookies <id> --duration 300 --port 9223
```
