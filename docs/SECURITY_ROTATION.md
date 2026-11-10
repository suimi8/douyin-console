# 凭据轮换操作指引（SECURITY_ROTATION）

> 适用事件：git 历史中泄露的抖音会话凭据（阶段 1 安全止血）。
> 本文档由安全清理任务产出，配套脚本：`scripts/purge_secrets_history.sh`。

---

## 一、暴露凭据清单

以下文件曾被提交进 git 历史（含 init 提交与 stash 存档），内含**真实可用的登录态凭据**。
所有值一律以 `<redacted>` 表示，此处只列文件与字段类别：

### 1. 会话凭据文件（`out/`）

| 文件 | 泄露内容（字段类别） |
|---|---|
| `out/cookie_parsed.json` 及变体（`.raw/.v1/_v2`） | 完整 cookie 集：`sessionid`、`sessionid_ss`、`sid_tt`、`sid_guard`、`uid_tt`、`passport_csrf_token`、`ttwid`、`odin_tt`、`s_v_web_id`、`__ac_signature`、`web_sign_token`、`fpk1/fpk2` 等 71 项 |
| `out/full_cookie_header.txt` | 完整 Cookie 头（8533 字符 / 70 对，6 套账号字段） |
| `out/session_final.json` | 合并后的完整会话 |
| `out/cookie_raw_strings.txt`（约 19MB） | 客户端内存原始串，含完整 Cookie 头 |
| `out/cookie_scan.jsonl`（约 9MB） | Frida 内存扫描原始输出 |
| `out/real_urls.json`（磁盘运行态版本） | 真实请求 URL 中的 `msToken` / `a_bogus` / `uifid` 样本 |
| `out/mitm/douyin_8080.flow`（14.2GB） | mitmproxy 全量抓包流量（含全部请求头中的 Cookie / token） |
| `out/cacheurls/*.txt`、`out/cacheurls/*.md` | 真实签名 URL（`msToken` / `a_bogus` / `uifid` 值） |
| `out/secsdk/CAPTURED_SIGNED_URLS.txt` 等 | 19 组真实签名样本 |
| `out/jssdk/report_cache.txt`、`scan_cache.json` | 内嵌完整 Cookie 头 |

### 2. 控制台运行时数据（`console/data/`，stash 提交）

| 文件 | 泄露内容 |
|---|---|
| `console/data/accounts.json` | 账号 `sessionid` 等登录字段 |
| `console/data/console.db`（82.9MB SQLite） | 抓取的私信/用户数据 |
| `console/data/master.key` | 控制台数据库主密钥（与 db 配对即可解密） |

### 3. 研究脚本 / 抓包产物（`_work/`）

| 文件 | 泄露内容 |
|---|---|
| `_work/run_webmssdk.py`、`run_webmssdk2.py`、`call_vm2.py` | 脚本内硬编码 `ttwid` + 完整 Cookie 头 |
| `_work/d2.txt`、`endpoints.txt`、`ttnet.txt` | `a_bogus` / `uifid` / `msToken` 真实值 |
| `_work/snapshot/`、`_work/snap2/`、`_work/snap3/`、`_work/snap_im/` | 客户端登录态目录（IndexedDB / Local Storage / Session Storage / TTNetCache 缓存中的 `msToken`、`a_bogus`、Cookie 头） |
| `_work/im_js/*.js` | 内嵌完整 Cookie 头 |

### 4. 文档内嵌值

《协议复刻最终交付.md》历史版本中引用了 `sessionid`、`uid_tt`、`passport_csrf_token`、
`UIFID`、`s_v_web_id`、`sid_guard`、`a_bogus`/`msToken` 样本等**真实值**。
清理脚本通过 `--replace-text` 将其替换为 `<redacted>`（保留文档结构）。

---

## 二、为什么必须轮换（不能只做历史清理）

1. **历史清理只影响本仓库**。任何在清理前 clone / 打包 / 备份过仓库的人，其拷贝中的
   凭据**仍然有效**——`sid_guard` 显示会话有效期至 **2026-11-24**，
   `sessionid` 族 cookie 在此期间可直接复用登录态访问私信、发消息等接口。
2. `msToken` / `a_bogus` 样本与 `uifid` 绑定设备指纹，泄露后可被用于重放请求。
3. `console.db` + `master.key` 配对泄露等于把抓取的私信数据明文交出。

因此：**轮换 = 先吊销旧会话 + 再提取新会话**，缺一不可。

---

## 三、轮换操作步骤

### 第 1 步：吊销旧凭据（必须先做）

1. 抖音 PC 客户端：`设置 → 账号与安全 → 退出登录`（退出会吊销当前 `sessionid` 族会话）。
2. 重新扫码登录（生成全新会话）。如需更彻底，可先`修改密码`再登录，吊销全部历史会话。

### 第 2 步：从运行中客户端提取新会话

依据《协议复刻最终交付.md》第三章"会话获取链路"：会话 cookie **不在磁盘明文**
（`v10_tt` 自研加密，DPAPI 与派生穷举均失败），只能从**运行中的客户端进程内存**提取。
推荐一键脚本（`protocol/refresh_session.py`，全程只读，不挂钩函数）：

```bash
# 1. 启动抖音 PC 客户端并完成登录, 停在主界面
# 2. 一键刷新(自动定位加载 sscronet.dll + metasecml.dll 的网络进程)
python protocol/refresh_session.py          # 或指定 PID: python protocol/refresh_session.py <pid>
```

脚本内部流程（也可按下表手动分步执行）：

| 步骤 | 命令 / 产物 |
|---|---|
| Frida 堆扫描（约 60–120s，只读 `Memory.scanSync`） | `out/cookie_scan.jsonl` |
| 解析聚合 | `out/cookie_parsed.raw.json`（原始） |
| 清洗（剔除响应头/JS 碎片） | `out/cookie_parsed.json`（71 项）+ 完整 Cookie 头 |
| 手动分步等价链路 | `protocol/run_cookie_scan.py <pid>` → `protocol/extract_cookies.py` → `protocol/extract_full_header.py` → `protocol/extract_real_urls.py` |

注意（来自交付文档"Frida 踩坑"，已固化进脚本）：
- Frida 16.7 = QuickJS，无 `Buffer`，用 `String.fromCharCode`；
- `Memory.scanSync` pattern 必须是 hex 字符串；
- 内存中部分 cookie 值是 URL-encoded（`%7C` = `|`），必须 `unquote`。

### 第 3 步：轮换 console 控制台数据

```bash
# 备份后删除旧的凭据库(含 master.key 与 console.db 配对泄露的数据)
mv console/data console/data.leaked.bak   # 或直接 rm -rf
# 重启 console 会重新初始化 master.key / console.db, 再重新导入新账号
```

---

## 四、新凭据放置路径与格式

| 文件 | 格式 |
|---|---|
| `out/cookie_parsed.json` | 平铺 JSON：`{"<cookie名>": "<值>", ...}`（71 项） |
| `out/session_final.json` | 合并会话 JSON |
| `out/full_cookie_header.txt` | 单行完整 Cookie 头（`k1=v1; k2=v2; ...`） |
| `out/real_urls.json` | `{"<标签>": {"path": <路径>, "query": {...}}}`，`DouyinClient` 启动时自动加载其中 `uifid` / `msToken` |

以上路径均在 `out/` 下，**`.gitignore` 已整目录忽略，不会再入库**；
`console/data/*` 同理（仅保留 `.gitkeep`）。

---

## 五、轮换后验证

1. **接口验证**：`refresh_session.py` 末尾自动探测 4 个接口
   （`feed` / `notice` / `settings` / `search`），全部应返回 `sc=0`；
   或运行 `python protocol/douyin_client_v5.py --status` 查看整体状态。
2. **旧凭据失效验证**：用旧 `sessionid`（轮换前的值）请求任一登录态接口
   （如 `/aweme/v1/web/notice/count/`），应返回 `sc_err` / 2483（未登录）而非 `sc=0`。
3. **历史清理验证**：`bash scripts/purge_secrets_history.sh` 输出全部 `[OK]`
   （敏感路径历史为空 + 全部可达 blob 无凭据残留）。

---

## 六、防复发清单

- `out/`、`console/data/*`、`*.enc` 等已由 `.gitignore` 覆盖，提交前可自查：
  `git ls-files -i -c --exclude-standard`（输出应为空）；
- 禁止把真实 cookie / token 值粘贴进被跟踪的文档或脚本（文档只写字段名）；
- `_work/` 下含硬编码凭据的脚本（`run_webmssdk*.py`、`call_vm2.py` 等）脱敏前不得
  重新跟踪（`.gitignore` 已临时忽略，脱敏后可移除规则）。