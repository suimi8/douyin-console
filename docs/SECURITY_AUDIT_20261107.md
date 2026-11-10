# 项目安全与边界检查加固审查报告（2026-11-07）

> **性质**：防御性代码安全审查产物，面向修复与加固，不提供攻击利用步骤或 Exploit。
> **基线**：基于 2026-11-06 第三轮审计修复后版本，重点聚焦系统输入校验与边界检查（Boundary Checking & Input Validation）。
> **审查范围**：访问控制一致性、文件路径处理、外部地址访问、动态代码执行、敏感信息流向、资源消耗边界、文件与单实例保护 7 大领域。

---

## 一、审查结论总表

| 位置（精确文件:行） | 审查类别 | 输入来源 | 缺失的校验 | 加固方向 | 分级 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `console/auth.py:225-238` | 1. 访问控制一致性 | HTTP 请求路径 (`scope["path"]`) 与方法 | `_is_public_path` 使用非 `/api` 前缀否定判断 (`not path.startswith("/api/")`)，导致 `/__ucall`、`/__complete`、`/__cancel`、`/verify-official/assets/{name}` 等非 `/api` 业务接口完全脱离 TokenAuthMiddleware 鉴权与零信任管控 | 取消基于非前缀的粗粒度豁免，公开端点改为严格白名单比对；对非 `/api` 静态资源仅限 SPA 前端资源路径（如 `/`、`/assets/*`），其余所有接口默认强制鉴权 | **CONFIRMED** |
| `console/auth.py:404-422`<br>`console/api.py:1969-1981` | 1. 访问控制一致性 | HTTP 请求路径与参数 (`all_accounts`, `account_id`) | `/api/collector/stop_all` 未纳入 `admin_paths` 或 `live_monitor`，触发零信任黑名单兜底放行；端点内未做 `is_admin` 校验，普通登录租户可传 `all_accounts=True` 停掉全站所有租户的采集协程 | 在 `_verify_zero_trust_access` 中将采集管理端点纳入管控；在 `collector_stop_all` 内部补充管理员权限判定或强制锁定当前租户名下账号 | **CONFIRMED** |
| `console/auth.py:400-403`<br>`console/api.py:2258-2290` | 1. 访问控制一致性 | HTTP POST/PATCH/DELETE 请求体与路径参数 | `/api/llm/*` 在中间件层对所有登录用户全部放行；而 `/api/llm/providers` 相关的新增、修改、删除全局 Provider 端点内部完全未核验 `role == "admin"`，导致普通租户可篡改或清空系统级大模型供应商配置 | 对端点实施零信任路由分级，将供应商管理 (`/api/llm/providers`) 与聊天推理 (`/api/llm/chat`) 解耦，管理接口在中间件与处理函数双层强制校验管理员身份 | **CONFIRMED** |
| `console/api.py:7411-7418` | 2. 文件路径处理 | URL 路径参数 `{name}` | `/verify-official/assets/{name}` 直接执行 `ASSET_DIR / name` 且未经过鉴权；缺失对 `..`、`\`、`/` 等路径穿越字符的校验，未调用 `.resolve().is_relative_to(ASSET_DIR)` | 建立合法静态资产名称白名单（如仅允许 `react.js`、`verifycenter.js` 等已知文件名）；必须使用 `target.resolve().is_relative_to(ASSET_DIR.resolve())` 阻断目录穿越 | **CONFIRMED** |
| `console/api.py:6235-6252` | 2. 文件路径处理 | Query 参数 `category` 与 `filename` | 正则 `^[0-9A-Za-z_.-]+$` 允许 `.` 和 `..`，当 `category=".."` 时导致目录逃逸至上一级 `out/`；且文件下载未校验所属租户，同系统用户可越权下载他人媒体 | 正则表达式禁止连续点符号；`category` 改用固定枚举白名单（如 `parse`、`cover`、`video`）；路径必须按租户 ID 分区隔离存储（如 `out/downloads/<tenant_id>/...`） | **CONFIRMED** |
| `console/plugin_host.py:169-199`<br>`console/plugin_manifest.py:55-58` | 3. 外部地址访问 | 插件传入的请求 URL | 插件权限 `net:http` 仅包含是否允许网络请求的布尔开关，底层 `_host_permissions_ok` 仅防御私网与回环字面 IP，未做外部目标域名清单限制，插件可向任意公网地址外发请求 | 在插件 `manifest.json` 中增加 `network_permissions.allowed_domains` 显式域名白名单字段，并在 `_plugin_http_getter` 中逐跳强校验 Host 归属性 | **CONFIRMED** |
| `console/api.py:6325-6345` | 3. 外部地址访问 | Query 参数 `url` | 媒体代下载流接口仅调用 `_host_permissions_ok` 过滤内网 IP，未限制目标公网域名，可被滥用为任意公网 HTTP 资源的代理跳板 | 校验 URL 域名必须落在官方 CDN 白名单中（如 `*.douyincdn.com`、`*.snssdk.com`、`*.byteoversea.com` 等），非法域名一律拒绝代理 | **CONFIRMED** |
| `console/llm_registry.py:72-85` | 3. 外部地址访问 | HTTP 请求体 `base_url` | `is_local_proxy` 判定中包含 `p.port is None`，当输入 `http://127.0.0.1` 或 `http://localhost` 时默认端口 80 会被误判为本地合规代理而豁免私网检查 | 限制本地代理必须显式指定特定授权端口（如仅允许 8761、1635 等预设代理端口），当 `port is None` 时严禁豁免私网校验 | **CONFIRMED** |
| `console/websearch.py:419-465` | 3. 外部地址访问 | 搜索引擎返回的 URL 字段 | 代码内部已通过 `_is_public_host` 校验公共 IP、`follow_redirects=False` 逐跳检测并限制重定向跳数与响应大小，外部不可直接构造任意入参 | 当前防护已较为完善；可补充 DNS 解析 IP 绑定（IP pinning）以防范极低概率的 DNS Rebinding | **THEORETICAL** |
| `console/api.py:4384-4442` | 4. 动态代码执行 | HTTP 请求体 `description` | `plugins_scaffold` 在动态生成插件 `plugin.py` 时直接使用字符串插值 `"""%s""" % (b.description or pid, pid)`，未过滤或转义三引号 `"""` 与换行符，可闭合文档字符串注入任意 Python 语句 | 严禁使用字符串拼接生成可执行源码；应对 `description` 进行单行与特殊字符过滤，或通过 AST / 严格 JSON 配置转义，避免打破语法边界 | **CONFIRMED** |
| `console/plugin_host.py:1430-1460` | 4. 动态代码执行 | 导入的插件代码文件 | 使用 `importlib.util.spec_from_file_location` 与 `exec_module` 在主进程事件循环中动态加载第三方插件；沙箱子进程为 opt-in 模式，进程内插件仍可绕过 Python 受限层 | 将外部导入插件的默认隔离级别从 `inprocess` 改为强制 `subprocess` 沙箱隔离运行，限制非信任代码直接常驻主服务进程 | **CONFIRMED** |
| `console/im_desktop.py:254-260` | 4. 动态代码执行 | 本机环境与 WMI 硬件探测 | `subprocess.run` 调用 PowerShell 命令，但脚本字符串 `ps` 为内部写死的硬编码常量，不接收外部可变入参 | 输入完全不可控，不存在命令拼接注入风险 | **THEORETICAL** |
| `console/live_push.py:580-590`<br>`console/live_recorder.py:1509-1520` | 4. 动态代码执行 | 系统内部任务与流地址 | 调用 `subprocess.Popen` / `subprocess.run` 启动 ffmpeg，均采用列表参数传递且未使用 `shell=True`；音频设备经 `validate_audio_device` 白名单校验，concat 文件单引号经 `replace("'", "'\\''")` 转义 | 无命令拼接漏洞，防护完备 | **N/A** |
| `console/plugin_host.py:531-535`<br>`console/plugin_host.py:1012-1020` | 5. 敏感信息处理 | 插件调用 `ctx.read_accounts()` | `read_accounts` 调用 `acc_store().list()` 时未传入 `owner_id=self.installer_owner`，导致租户安装的插件可以跨租户获取全系统所有账号的 metadata、UID、标签与备注 | 必须向 `acc_store().list()` 传入当前插件的 `installer_owner`，非管理员插件严格限制仅返回所属租户名下的账号信息 | **CONFIRMED** |
| `console/plugin_host.py:538-570`<br>`console/store.py:1173-1200` | 5. 敏感信息处理 | 插件调用 `ctx.store_query(sql)` | `_read_only_sql` 仅拦截写语句，而 `_rewrite_tenant_sql` 仅对含 `owner_id`/`account_id` 列的表做租户改写；查询 `users`、`settings`、`llm_credentials` 等表时条件为空被直接放行，插件可窃取密码哈希与大模型密钥密文 | 为 `store_query` 建立严格的只读业务表白名单（仅允许 `room_samples`、`danmaku` 等时序/业务表）；硬编码拒绝插件查询 `users`、`settings`、`llm_*` 等凭证敏感表 | **CONFIRMED** |
| `console/routes/auth.py:1186-1188`<br>`console/routes/auth.py:1215-1227` | 5. 敏感信息处理 | 登录会话状态轮询 (`GET /api/auth/live/status`) | 扫码/交互登录完成后，`snap.update(res)` 将包含完整明文 `cookies` 的字典存入内存 `_live_snaps`，并在状态轮询接口中原样全量下发，且未绑定请求租户身份 | 在更新 `_live_snaps` 前剥离敏感 Cookie 字段（仅存留脱敏状态），并在状态查询时核验发起任务的用户 ID 与租户所有权 | **CONFIRMED** |
| `console/api.py:6455-6473` | 6. 资源消耗边界 | HTTP POST 请求体 `items` 列表 | `/api/library/import` 未对 `items` 数组长度做上限约束（例如 1000 条），且对单条记录的 `payload`、`title` 无体积限制，大量大体积对象入队会导致内存暴涨及 SQLite 单写协程严重拥堵 | 设置单次导入列表最大条数上限（如 `len(items) <= 500`），并对单项 `payload` 序列化体积施加字符数限制（如 <= 64KB） | **CONFIRMED** |
| `console/routes/im.py:873, 1046` | 6. 资源消耗边界 | HTTP POST 请求体 `text` | `/api/im/send` 与 `/api/im/send_to_uid` 仅校验了 `not text`，未对文本长度设上限（相比之下 `im_send_bulk` 设置了 2000 字限制），超大文本入参会挤占带宽并影响协议帧序列化 | 对 `text` 字段统一样式检查，限制最大长度（如 `len(text) <= 1000` 或 Pydantic `Field(max_length=1000)`） | **CONFIRMED** |
| `console/routes/im.py:1311, 1391-1397` | 6. 资源消耗边界 | HTTP POST 请求体 `peer_uids` | `BulkSendIn` 的 `peer_uids` 未声明最大列表长度；处理逻辑在内存中执行 `if s not in raw: raw.append(s)` 属于 $O(N^2)$ 操作，大量 UID 输入时会引发 CPU 资源消耗峰值 | 在 Pydantic 模型上增加 `max_length=100` 约束；去重操作改用 `set` 进行 $O(1)$ 查找 | **CONFIRMED** |
| `console/logcfg.py:190-204` | 6. 资源消耗边界 | 二次验证与回调请求 Body Payload | `_summarize_nested` 对字典和列表进行无限制深度递归遍历，解析深层嵌套 JSON 结构时会导致 Python 解释器触发 `RecursionError` | 增加显式深度计数器 `depth: int = 0`，当 `depth >= 10` 时直接截断并返回摘要提示，防止调用栈溢出 | **CONFIRMED** |
| `console/run.py:58-62` | 6. 资源消耗边界 | HTTP 请求体原始字节流 | Uvicorn 与 FastAPI 层面未配置全局请求体大小拦截中间件，上传大体积 Payload 会导致内存过度分配 | 增加全局 ASGI 请求体大小限制中间件（非文件上传类路由限制在 10MB 以内，超限直接返回 413 Payload Too Large） | **CONFIRMED** |
| `console/auth.py:161-168` | 7. 文件与单实例保护 | 磁盘文件创建与权限设置 | `console.token` 生成时调用 `os.chmod(path, 0o600)`，在 Windows 平台上仅影响只读属性，无法建立 NTFS DACL 访问控制；同一机器下多用户/其他非特权进程可直接读取明文 Token | 在 Windows 环境下优先通过 Windows DPAPI (`CryptProtectData`) 加密敏感凭据，或调用 Windows 安全 API 显式收敛 DACL 仅属当前用户 SID | **CONFIRMED** |
| `console/singleton.py:50-75` | 7. 文件与单实例保护 | 本机进程互斥锁 | 单实例锁文件通过 `msvcrt.locking` / `fcntl.flock` 实现内核级文件区间独占锁，路径固定且受保护，异常退出后内核自动释放 | 互斥实现与平台边界处理规范，无竞态安全缺陷 | **N/A** |

---

## 二、逐域加固方案详述

### 1. 访问控制与零信任一致性
1. **端点放行逻辑收敛**：
   - 彻底废除 `console/auth.py` 中 `not path.startswith("/api/")` 的隐式全量放行逻辑。
   - 所有不需要鉴权的公共端点一律进入静态元组 `_PUBLIC_API_PATHS` 进行全路径匹配（或对前端 SPA 路由限定静态后缀与根路径）。
2. **多租户越权收敛**：
   - 在 `console/api.py:1969` 的 `collector_stop_all` 中补充租户与权限判定，严禁非 Admin 角色调用带有 `all_accounts=True` 的批处理动作；
   - 在 `console/api.py:2258` 的大模型 Provider 系列接口 (`/api/llm/providers`) 增加 `_require_admin()` 判定，避免普通租户清空或劫持全局模型供应商。

### 2. 文件路径与边界防穿越
1. **静态资产路由隔离**：
   - 在 `console/api.py:7411` 的 `verify_official_asset` 中，对传入的 `name` 严格校验正则表达式 `^[a-zA-Z0-9_.-]+$`，并执行 `target.resolve().is_relative_to(ASSET_DIR.resolve())` 断言，防止访问上层 `console/data/` 中的数据库与 Token 文件。
2. **媒体文件下载路由加固**：
   - 在 `console/api.py:6235` 中，把 `category` 改为枚举校验（如 `parse`、`cover`、`audio`），禁止使用由 `.` 构成的目录参数；
   - 并在存储路径中引入租户身份隔离，例如 `out/downloads/{owner_id}/{category}/{filename}`。

### 3. 外部网络访问与 SSRF 纵深防御
1. **插件请求白名单化**：
   - 在 `PluginContext.http_get` 中引入域名白名单约束。插件必须在 `manifest.json` 中声明 `allowed_domains: ["api.example.com"]`，并在执行逐跳重定向时复验每跳域名。
2. **CDN 媒体代理域名收敛**：
   - 在 `media_proxy_stream` 中建立抖音官方 CDN 域名后缀校验（如 `.douyincdn.com`, `.byteoversea.com`, `.snssdk.com`），拦截指向任意第三方公网地址的代理中继。
3. **LLM 回环代理端口白名单**：
   - 修复 `console/llm_registry.py:72` 中的漏洞，禁止 `port is None` 匹配本地回环代理，必须显式匹配已配置的端口号。

### 4. 插件与动态代码执行防护
1. **骨架代码生成安全转义**：
   - 修复 `console/api.py:4413` 中的代码模板拼接，对 `description` 强制剔除换行和引号字符，或使用标准 JSON/字典载荷生成代码。
2. **默认沙箱化隔离**：
   - 将第三方外部导入的插件隔离策略默认提升为 `subprocess` 独立子进程运行模式，降低直接在服务主事件循环内加载未知代码带来的内存与上下文污染风险。

### 5. 凭据隔离与敏感信息泄露防范
1. **插件跨租户账号隔离**：
   - 修复 `console/plugin_host.py:1015`，必须将 `self.installer_owner` 作为过滤参数传递给 `acc_store().list(owner_id=...)`，杜绝插件遍历他人账号标签与 UID。
2. **SQL 存储层敏感表阻断**：
   - 在 `console/plugin_host.py:538` (`store_query`) 增加物理表黑名单或白名单，硬编码禁止插件查询 `users`、`settings`、`llm_credentials` 等无租户标记的系统核心数据表。
3. **登录状态轮询脱敏**：
   - 修复 `console/routes/auth.py:1188`，将 `cookies` 从会话快照中抽离，禁止通过 GET HTTP 接口轮询明文下发 Cookie 字典。

### 6. 资源与内存边界保护
1. **数据导入限制**：
   - 对 `/api/library/import` 等批量写入接口增加单次请求元素数量上限（例如 500 条）和单条大小上限。
2. **文本与数组输入校验**：
   - 在 `/api/im/send` 和 `/api/im/send_to_uid` 对消息文本 `text` 限制在 1000 字符以内；
   - 在 `/api/im/send_bulk` 将 `peer_uids` 去重逻辑由 $O(N^2)$ 的列表遍历优化为集合处理。
3. **递归处理深度上限**：
   - 在 `console/logcfg.py:190` 的 `_summarize_nested` 函数中增加 `depth` 计数器，深度达 10 层后自动停止向下展开。

### 7. 文件保护与 Windows 环境适配
1. **NTFS 访问控制**：
   - 针对 Windows 环境下 `os.chmod` 无法配置访问控制列表（DACL）的问题，在敏感文件（`console.token`、`console.db`）创建时通过操作系统安全 API 或专用工具收紧权限，确保文件仅当前运行用户可读写。

---

## 三、未覆盖范围（NOT_COVERED）

以下目录与文件在本次审查中未纳入详细调用链覆盖：

1. `archive/`：历史遗留归档代码（不参与线上服务运行）。
2. `tools/` 与 `extract/`：独立离线逆向分析提取工具与脚本。
3. `tests/` 与 `_work/`：单元测试用例及本地临时验证环境。
4. `protocol/douyin_client_v5.py`：逆向客户端网络层低级协议组包实现细节（由上游 `console/` 模块参数校验通过后调用，未单独做底层审查）。
