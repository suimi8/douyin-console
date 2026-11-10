# 独立代码审查复核裁定报告（V1-01 ~ V1-16）

> **审查性质**：独立第三方代码审查复核  
> **基线分支/工作区**：`d:\Downloads\抖音逆向`  
> **审查方法**：逐项回溯源码对应行、分析调用链、事务边界、上游与中间件防御、正常运行配置下的可达性与最小触发条件。  
> **审查结论概要**：断言 16 项经源码逐行核验，**全部裁定为 UPHELD（成立）**，未发现被既有校验有效阻断的情况。

---

## 一、裁定汇总总览

| 编号 | 涉及源码模块与行号 | 漏洞/缺陷类型 | 严重度评估 | 裁定结果 |
| :--- | :--- | :--- | :--- | :--- |
| **V1-01** | `console/store.py:3487-3505`<br>`console/api.py:2120-2127` | 数据清除逻辑错误（时间戳乘3导致误删全量日志） | 严重 (Data Loss) | **UPHELD** |
| **V1-02** | `console/accounts.py:824-834` | 上下文缺失时回退管理员凭据获取 | 高危 (Auth Bypass) | **UPHELD** |
| **V1-03** | `console/api.py:4858` | 特权检查在缺失上下文时回退管理员全量放行 | 高危 (Privilege Escalation) | **UPHELD** |
| **V1-04** | `console/api.py:1244-1247` | 批处理任务结果接口空账号判断短路越权 | 高危 (IDOR) | **UPHELD** |
| **V1-05** | `console/im_send.py:110-111, 116-135` | IM 发送闸门配置项读取后未做任何逻辑判断失效 | 中危 (Logic Flaw) | **UPHELD** |
| **V1-06** | `console/auth.py:400-402`<br>`console/api.py:1596-1615` | 评论 AI 全局配置接口未做角色校验致普通用户篡改 | 高危 (Access Control) | **UPHELD** |
| **V1-07** | `console/plugin_host.py:403-407, 381` | 插件上下文权限集合可变，同进程插件可自增权限 | 高危 (Sandbox Bypass) | **UPHELD** |
| **V1-08** | `console/plugin_manifest.py:102-122`<br>`console/plugin_host.py:988-1002` | 受保护设置清单未覆盖沙箱开关、Webhook、内网LLM | 高危 (Security Setting Bypass) | **UPHELD** |
| **V1-09** | `console/store.py:956-960, 1172-1209` | 敏感系统表属租户豁免表，插件查询全量暴露 | 高危 (Data Leakage) | **UPHELD** |
| **V1-10** | `console/plugin_host.py:531-535, 1012-1020` | 插件读取账号列表缺少安装者租户过滤 | 中高危 (Multi-tenant Leak) | **UPHELD** |
| **V1-11** | `console/auth.py:225-238` | 公开路径取反判定导致非 `/api/` 动态端点绕过中间件 | 高危 (Auth Bypass) | **UPHELD** |
| **V1-12** | `console/auth.py:404-422`<br>`console/api.py:1969-1981` | 全站采集停止接口未入管理员名单且无属主限制 | 高危 (DoS / Access Control) | **UPHELD** |
| **V1-13** | `console/auth.py:400-403`<br>`console/api.py:2258-2290` | LLM 提供商配置接口增删改未校验管理员角色 | 高危 (Config Tampering) | **UPHELD** |
| **V1-14** | `console/api.py:7411-7418` | 验证静态资源路径直接拼接且未做目录合法性校验 | 高危 (Path Traversal) | **UPHELD** |
| **V1-15** | `console/api.py:6235-6252` | 媒体文件下载 category 正则允许 `..` 导致目录逃逸且无租户校验 | 高危 (Path Traversal / Info Leak) | **UPHELD** |
| **V1-16** | `console/singleton.py:31-33`<br>`console/run.py:21`<br>`console/api.py:31` | 单实例互斥锁仅在 `run.py` 入口获取，uvicorn 启动未持锁 | 中危 (Concurrency / Integrity) | **UPHELD** |

---

## 二、逐项源码核查与裁定详情

### V1-01: prune 日志清理逻辑时间戳相乘导致全量删除
* **定位**：[console/store.py](file:///d:/Downloads/抖音逆向/console/store.py#L3487-L3505)，[console/api.py](file:///d:/Downloads/抖音逆向/console/api.py#L2120-L2127)
* **源码核对**：
  ```python
  cut_raw = time.time() - raw_days * 86400
  ...
  for tbl, col, cut in (..., ("event_log", "ts", cut_raw * 3), ...):
      cur.execute(f"DELETE FROM {tbl} WHERE {col} < ?", (cut,))
  ```
  `cut_raw` 为当前 Epoch 时间戳（约 $1.79 \times 10^9$ 秒），乘以 3 后得到约 $5.37 \times 10^9$ 秒（对应公元 2140 年）。`DELETE FROM event_log WHERE ts < cut` 会将所有过去及当前产生的日志行彻底删除。
* **防御与调用链**：`api.py:2120-2127` 的后台维护循环 `_maintenance_loop` 每日自动执行 `st.prune(raw_days=30)`，无任何前置拦截或校验。
* **最小触发条件**：系统持续运行超 24 小时或手动调用一次 `prune()`。
* **裁定**：**UPHELD**

---

### V1-02: client_for 无上下文回退 admin 获取管理员账号凭据
* **定位**：[console/accounts.py](file:///d:/Downloads/抖音逆向/console/accounts.py#L824-L834)
* **源码核对**：
  ```python
  u = get_current_user()
  is_admin = (u.get("role") == "admin")
  user_id = u.get("id") or "admin"
  if account_id:
      a = st.get(account_id)
      if not is_admin and getattr(a, "owner_id", "admin") != user_id:
          raise PermissionError(...)
  else:
      a = st.default(owner_id=user_id, is_admin=is_admin)
  ```
  在未设置 ContextVar 的协程（或公开端点、定时任务）中，`get_current_user()` 返回 `ANONYMOUS_USER`（`id=""`），`user_id` 回退为 `"admin"`。当未显式传 `account_id` 时，获取到的即为 admin 名下的默认账号；显式传 admin 账号 ID 时亦因 `owner_id == user_id == "admin"` 而不抛异常。
* **防御与调用链**：无中间件注入上下文的调用路径均受此影响。
* **最小触发条件**：在缺少 `current_user_var` 的异步任务或端点中调用 `client_for()`。
* **裁定**：**UPHELD**

---

### V1-03: 特权检查 _require_feature 无上下文默认按 admin 放行
* **定位**：[console/api.py](file:///d:/Downloads/抖音逆向/console/api.py#L4851-L4861)
* **源码核对**：
  ```python
  def _require_feature(feature: str, request: Optional[Request] = None, **kwargs) -> Dict[str, Any]:
      u = _current_user(request) if request is not None else None
      if not u:
          u = get_current_user()
      allowed, msg, limits = check_user_feature(u.get("id") or "admin", feature, **kwargs)
      if not allowed:
          raise HTTPException(status_code=403, detail=msg)
      return limits
  ```
  `api.py` 中多处端点（如主页批量解析、评论 AI 等）直接调用 `_require_feature(...)` 且未传 `request`。当无上下文或匿名调用时，`u.get("id") or "admin"` 计算为 `"admin"`。`check_user_feature("admin", ...)` 查询到系统默认的 admin 用户（`role="admin", vip_level=99`），直接判定放行。
* **最小触发条件**：未传 `request` 且上下文无用户身份时调用任何由 `_require_feature` 保护的接口。
* **裁定**：**UPHELD**

---

### V1-04: 批处理任务结果接口空账号判断短路导致水平越权
* **定位**：[console/api.py](file:///d:/Downloads/抖音逆向/console/api.py#L1244-L1247)
* **源码核对**：
  ```python
  acc = str(account_id or "")
  owner = str(task.get("account_id") or "")
  if owner and acc and owner != acc:
      raise HTTPException(status_code=403, detail="无权访问该任务")
  ```
  当请求未携带 `account_id` 查询参数时，`acc` 为 `""`，`bool(acc)` 为 `False`。导致整句 `owner and acc and owner != acc` 条件为假，权限拦截被短路跳过，普通用户可直接获取他人任务的明细数据。
* **最小触发条件**：拥有 VIP1+（`batch_scrape`）权限的普通登录用户，发起 `GET /api/user/batch/tasks/{task_id}/items` 请求时不带 `account_id` 参数。
* **裁定**：**UPHELD**

---

### V1-05: SendGate.check 读取 require_human_confirm 但分支未校验
* **定位**：[console/im_send.py](file:///d:/Downloads/抖音逆向/console/im_send.py#L110-L111), [console/im_send.py](file:///d:/Downloads/抖音逆向/console/im_send.py#L116-L135)
* **源码核对**：
  行 110-111 读取配置项 `st["im.require_human_confirm"] = bool(self._g("im.require_human_confirm", True))`。
  随后在行 116-135 校验链中，仅对入参 `confirm`、`im.kill_switch`、`security.allow_write` 及 `im.mode` 进行了判断，完全没有任何分支读取或校验 `st["im.require_human_confirm"]`。
* **最小触发条件**：配置项设为 `True`，调用方在真发时传递 `confirm=True`，即可绕过该配置的本意。
* **裁定**：**UPHELD**

---

### V1-06: 评论 AI 配置端点普通用户可关闭人工审核并开启自动发送
* **定位**：[console/auth.py](file:///d:/Downloads/抖音逆向/console/auth.py#L400-L402)，[console/api.py](file:///d:/Downloads/抖音逆向/console/api.py#L1596-L1615)
* **源码核对**：
  `auth.py:400` 将 `/api/comment_ai/` 声明为所有登录用户放行白名单。
  `api.py:1596` 中 `PATCH /api/comment_ai/config` 仅核验 `ai_copywriting` 特权（VIP0 默认具备），未做管理员校验，并通过 `sg.set("comment_ai.%s" % key, val)` 直接修改系统全局配置。
* **最小触发条件**：任何注册登录用户（VIP0+），名下拥有账号，调用 `PATCH /api/comment_ai/config` 传入 `{"require_approval": false, "auto_send": true}`。
* **裁定**：**UPHELD**

---

### V1-07: PluginContext.permissions 为可变集合导致同进程插件提权
* **定位**：[console/plugin_host.py](file:///d:/Downloads/抖音逆向/console/plugin_host.py#L381), [console/plugin_host.py](file:///d:/Downloads/抖音逆向/console/plugin_host.py#L403-L407)
* **源码核对**：
  ```python
  self.permissions: Set[str] = set(manifest.get("permissions") or [])
  ...
  def require(self, permission: str, action: str = "") -> None:
      if permission in self.permissions or self.full_trust:
          return
      self._deny(permission, action)
  ```
  在未开启子进程沙箱（即默认同进程）模式下，插件代码可直接执行 `ctx.permissions.add("write:store")` 动态扩充权限集，随后的 `ctx.require(...)` 全部判定放行。
* **最小触发条件**：同进程加载运行的恶意插件，在任意执行钩子中修改 `ctx.permissions`。
* **裁定**：**UPHELD**

---

### V1-08: PROTECTED_SETTINGS 未包含沙箱开关、告警 Webhook 及内网大模型
* **定位**：[console/plugin_manifest.py](file:///d:/Downloads/抖音逆向/console/plugin_manifest.py#L102-L122)，[console/plugin_host.py](file:///d:/Downloads/抖音逆向/console/plugin_host.py#L988-L1002)
* **源码核对**：
  `PROTECTED_SETTINGS` 仅限定了 `security.`、`plugins.full_trust`、`im.*`、`comment_ai.*` 及部分插件安装目录键，确实未包含 `plugins.sandbox_enabled`、`alerts.webhook_url` 和 `ai.allow_private_base_url`。拥有 `settings:write` 权限的插件可直接修改上述键以关闭沙箱或发起 SSRF。
* **最小触发条件**：拥有 `settings:write` 权限的插件调用 `ctx.write_setting(...)` 修改目标敏感键。
* **裁定**：**UPHELD**

---

### V1-09: users / settings / audit_logs 属租户豁免表致插件跨租户读取
* **定位**：[console/store.py](file:///d:/Downloads/抖音逆向/console/store.py#L956-L960), [console/store.py](file:///d:/Downloads/抖音逆向/console/store.py#L1172-L1209)
* **源码核对**：
  `_TENANT_EXEMPT_TABLES` 显式列入 `"settings"`, `"users"`, `"audit_logs"`。`rewrite_sql_for_tenant` 仅对拥有 `owner_id` 列或（含 `account_id` 且非豁免表）注入过滤。上述三张表既不含 `owner_id` 又在豁免清单内，SQL 改写器直接原样返回。
* **最小触发条件**：拥有 `read:store` 权限的插件调用 `ctx.store_query("SELECT * FROM users")`（或查询审计日志与设置）。
* **裁定**：**UPHELD**

---

### V1-10: ctx.read_accounts 未传 installer_owner 泄露全平台账号公开数据
* **定位**：[console/plugin_host.py](file:///d:/Downloads/抖音逆向/console/plugin_host.py#L531-L535), [console/plugin_host.py](file:///d:/Downloads/抖音逆向/console/plugin_host.py#L1012-L1020)
* **源码核对**：
  `read_accounts` 底层直接调用 `acc_store().list()`，未传入 `owner_id`，而底层 `list()` 在缺省时默认返回系统中所有账号对象。
* **最小触发条件**：拥有 `read:accounts` 权限的插件调用 `ctx.read_accounts()`。
* **裁定**：**UPHELD**

---

### V1-11: _is_public_path 前缀取反逻辑致非 /api 端点脱管
* **定位**：[console/auth.py](file:///d:/Downloads/抖音逆向/console/auth.py#L225-L238)
* **源码核对**：
  ```python
  if path != "/api" and not path.startswith("/api/"):
      return True
  ```
  `POST /__ucall`、`POST /__complete`、`POST /__cancel` 等端点因未以 `/api/` 开头，直接被 `_is_public_path` 判定为公开资源，`TokenAuthMiddleware` 直接将其放行，绕过了控制台与 SaaS Token 鉴权中间件。
* **最小触发条件**：客户端向 `/__ucall` 等非 `/api` 前缀接口发送请求，无需附带 Token。
* **裁定**：**UPHELD**

---

### V1-12: collector/stop_all 未做角色限制导致普通用户可停止全站采集
* **定位**：[console/auth.py](file:///d:/Downloads/抖音逆向/console/auth.py#L404-L422)，[console/api.py](file:///d:/Downloads/抖音逆向/console/api.py#L1969-L1981)
* **源码核对**：
  `collector/stop_all` 未列入 `admin_paths`，落入零信任黑名单兜底放行。路由函数在 `all_accounts=True` 时遍历 `all_managers()` 强制停止全站账号的采集器。
* **最小触发条件**：普通登录用户（VIP0+）向 `POST /api/collector/stop_all?all_accounts=true` 发送请求。
* **裁定**：**UPHELD**

---

### V1-13: LLM 提供商配置接口增删改未校验管理员角色
* **定位**：[console/auth.py](file:///d:/Downloads/抖音逆向/console/auth.py#L400-L403)，[console/api.py](file:///d:/Downloads/抖音逆向/console/api.py#L2258-L2290)
* **源码核对**：
  `auth.py:400` 将 `/api/llm/` 路由下的所有 HTTP 方法向全体登录用户开放；`api.py` 中对应的 `POST/PATCH/DELETE` 路由函数均未调用 `_require_admin()` 或校验 `role == "admin"`。
* **最小触发条件**：普通登录用户向 `/api/llm/providers` 发起 `POST`、`PATCH` 或 `DELETE` 请求。
* **裁定**：**UPHELD**

---

### V1-14: 官方验证静态资源拼接未作 resolve().is_relative_to 校验
* **定位**：[console/api.py](file:///d:/Downloads/抖音逆向/console/api.py#L7411-L7418)
* **源码核对**：
  端点代码使用 `target = ASSET_DIR / name` 直接拼接路径，并在 `target.exists()` 成立时直接返回 `FileResponse(target)`，完全缺少 `is_relative_to(ASSET_DIR)` 目录范围合法性防线。在 Windows 环境下可通过 `\` 或 URL 编码字符逃逸。
* **最小触发条件**：匿名请求 `GET /verify-official/assets/..%5c..%5c<path>`。
* **裁定**：**UPHELD**

---

### V1-15: 下载 category 正则允许 .. 导致目录逃逸且无租户归属校验
* **定位**：[console/api.py](file:///d:/Downloads/抖音逆向/console/api.py#L6235-L6252)
* **源码核对**：
  `^[0-9A-Za-z_.-]{1,50}$` 允许传入 `..`；`out_dir = base / category` 解析为上层 `out` 目录；`str(target).startswith(str(out_dir.resolve()))` 判定的是是否以 `out` 开头，导致逃逸成功，可下载 `out/` 根目录下的任意文件（如明文凭据 `cookie_parsed.json`）。此外路由未对媒体文件归属租户做校验。
* **最小触发条件**：任意登录用户发起 `GET /api/media/download_file?category=..&filename=cookie_parsed.json`。
* **裁定**：**UPHELD**

---

### V1-16: 单实例互斥锁仅在 run.py 入口获取，uvicorn 启动脱管
* **定位**：[console/singleton.py](file:///d:/Downloads/抖音逆向/console/singleton.py#L31-L33)，[console/run.py](file:///d:/Downloads/抖音逆向/console/run.py#L21)，[console/api.py](file:///d:/Downloads/抖音逆向/console/api.py#L31)
* **源码核对**：
  `singleton.py:31-33` 文档明令禁止将锁放入 FastAPI lifespan 中；`singleton.acquire` 仅存在于 `console/run.py` 的 `if __name__ == "__main__":` 块中；`console/api.py` 未导入该锁。当使用 `uvicorn console.api:app` 等标准方式启动时，不持锁运行，可能导致多进程竞争损坏 SQLite 数据。
* **最小触发条件**：使用 `uvicorn console.api:app` 启动服务。
* **裁定**：**UPHELD**
