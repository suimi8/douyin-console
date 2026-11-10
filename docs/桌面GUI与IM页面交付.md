# 桌面 GUI 与 IM 页面 —— 交付说明

> 时间：2026-10-18 11:35-12:00
> 范围：pywebview 桌面壳 + WebUI token 引导 + IM 页面接新发信接口

---

## 一、桌面启动器 `console/desktop.py`

### 用法

```bash
python -m console.desktop                      # 默认 1440x900
python -m console.desktop --width 1600 --height 1000
python -m console.desktop --debug              # 打印 uvicorn 日志
python -m console.desktop --no-auth            # 本地调试, 关鉴权
python -m console.desktop --url-only           # 只起后端并打印 URL, 不开窗
python -m console.desktop --port 8848          # 指定端口 (默认随机)
```

依赖：`pip install pywebview`（Windows 走系统已装的 Edge/WebView2，无需额外运行时）

### 架构

```
console/desktop.py
  ├─ Backend      子进程跑 uvicorn console.api:app (127.0.0.1 + 随机端口)
  ├─ wait_health  轮询 /api/health (白名单路径, 不需 token)
  └─ pywebview    开原生窗口加载 http://127.0.0.1:<port>/#token=xxx
```

**为什么后端用子进程而不是线程** —— 踩了三个坑：

| 坑 | 现象 | 结论 |
|---|---|---|
| 代理劫持健康检查 | 你机器上跑着 Clash，设了 `http_proxy=127.0.0.1:53270`。`urllib` 默认读环境变量，于是对本地端口的探测被丢给代理 → 拿到 502 → "桌面端起不来" | 用 `ProxyHandler({})` 显式绕过；子进程也清掉 `*_proxy` 环境变量；uvicorn 加 `--no-proxy-headers` |
| `uvicorn.Server.run()` 装信号处理器 | 非主线程直接抛 `set_wakeup_fd only works in main thread` | — |
| 绕开它改跑 `server.serve()` | uvicorn 0.54 的 `Server.config` / `loaded` 布局与旧版不同，`AttributeError` | 别和版本耦合 → 换子进程 |

子进程方案同时解决：后端崩溃不会带走 GUI 窗口；关窗时 `terminate()` 干净退出，不留孤儿端口。

### token 注入

后端默认开鉴权（`X-Console-Token` 头），但 pywebview 窗口有**独立 localStorage**，首次启动前端手里没 token → 全站 401。

解法：token 走 **URL fragment**（不是 query）：

```
http://127.0.0.1:56977/#token=rnAu6K3K9H22OCt0rF8...
```

fragment 不会随请求发到服务端，也不会进 Referer / 访问日志 / 浏览器历史。

前端 `web/src/api.ts` 新增 `bootstrapTokenFromUrl()`，在 `main.tsx` 里**必须早于 HashRouter** 调用（否则 `#token=xxx` 会被当成路由路径），取走 token 存 localStorage 后立刻 `history.replaceState` 清空地址栏。

### 实测

```
[启动] 端口 56977  就绪耗时 2.4s
  PASS  后端 /api/health 就绪
  PASS  health 无需 token  HTTP 200
  PASS  无 token 被 401      HTTP 401
  PASS  带 token 放行        HTTP 200
  PASS  静态首页可加载        HTTP 200, 474B
  PASS  index.html 引用新 bundle
  PASS  token 走 fragment
  PASS  fragment 不含 query
通过 8/8
```

真实开窗测试：窗口正常创建 → 8 秒后 `destroy()` → GUI 循环返回 → 后端子进程终止 → netstat 确认无残留端口。

---

## 二、WebUI

### 现状修正

之前判断"`web/` 没进 git"是**错的** —— `git ls-files web/` 显示 38 个源码文件全部已跟踪，`.gitignore` 里也只有 `web/node_modules/`、`web/dist/`、`console/static/` 三条。**无需改动 gitignore。**

### 改动

| 文件 | 改动 |
|---|---|
| `web/src/api.ts` | 新增 `bootstrapTokenFromUrl()`（token fragment 引导） |
| `web/src/main.tsx` | HashRouter 之前调 bootstrap |
| `web/src/components/SendGatePanel.tsx` | **重写**（见下） |
| `web/src/pages/IM.tsx` | 更新过时的"签名阻塞"文案 |

构建：`npm run build` → `console/static/`（445.58 kB / gzip 141.67 kB），`tsc --noEmit` 零错误。

---

## 三、IM 页面重写

### 旧版的问题

SendGatePanel 把 `dry_run` 做成模块级常量 `const DRY_RUN = true as const`，**完全没有真发入口**，理由写在注释里：

> cmd=100 不在服务端 forceHttpCmd 清单，必须走 WebSocket；`/v1/message/send` 在 consumerPathList 里，每次发送都要 native bdms + dTrait 签名。

这个前提已被实测推翻（`发信链路打通报告.md`）：HTTP POST 走通，query 可为空，仅凭 cookie。

### 新版设计

**保留 dry-run 为默认**，真发需三道额外条件：

1. 勾选"我确认向该会话真实发送这条消息"（`armed` 状态）—— 未勾选按钮禁用
2. 后端四道闸门全开（`allow_write` / `kill_switch` / `im.mode` / `require_human_confirm`）—— 前端只据此禁用按钮，**不替代后端校验**
3. `dry_run: false` + `confirm: true`（演练时**绝不带** confirm，保证后端第一道闸门就能拦）

面板现在展示：
- 后端 `blocked_reasons` 全量列出，闸门全开时显示"真发通道可用"徽标
- 演练结果：content 明文 JSON（可复制）、body 字节数、顶层 hex 预览、字段表
- 真发结果：服务端应答（`server_message_id` / `status` / `message`）

### 后端配套

`console/api.py` 的 `POST /api/im/send` 补齐透传：

```python
conversation_short_id=body.get("conversation_short_id"),
conversation_type=int(body.get("conversation_type") or 1),
auto_ticket=bool(body.get("auto_ticket", True)),
```

`auto_ticket=True` 时后端自动向 `/v2/conversation/get_info_list` 取 ticket，取不到直接 `raise SendError` 拦下——因为**服务端对无票请求仍返回 status=0 但消息不落库**，是静默失败。

---

## 四、验证清单

| 项 | 结果 |
|---|---|
| `tsc --noEmit -p tsconfig.app.json` | ✅ 零错误 |
| `npm run build` | ✅ 445.58 kB / gzip 141.67 kB |
| 后端 8 项契约检查 | ✅ 8/8 |
| 真实 pywebview 开窗 + 关窗 | ✅ 窗口创建 → 8s → destroy → 循环退出 |
| 后端干净退出（netstat 无残留） | ✅ |
| 安全闸门（`dry_run=False` 被 `allow_write` 拦） | ✅ |

---

## 五、还没做的

| 项 | 说明 |
|---|---|
| 托盘常驻 | 按约定没加。`--url-only` 可以先拿 URL 用浏览器开着 |
| 打包成 exe | 需要 `pip install pyinstaller` + 收 `console/static/` 与 venv，暂未做 |
| `.cmd` 双击启动器 | 项目里 `.cmd` 必须纯 ASCII + CRLF（见用户记忆里的踩坑记录），要用得单独写并做静态校验 |
| 群聊 / 图片消息 | `conversation_type != 1` / `message_type != 7` 分支未验证，UI 也只做了文本 |
