## 变更摘要

<!-- 简要说明本次 PR 的功能或修复内容 -->

## 提交类型

- [ ] 新增 / 扩展插件（**必须** 先阅读并严格遵守 [`console/plugins/README.md`](console/plugins/README.md)）
- [ ] 插件修复 / 性能优化
- [ ] 核心控制台功能 / Bug 修复

---

## 插件创建与安全强制检查清单（涉及插件时必填）

- [ ] **反冗余评估**：已确认是否应合入现有 5 大官方套件（`live.ops.suite` / `commerce.insights.suite` / `douyin.engagement.suite` / `growth.outbound.suite` / `ai.proxy.hub`）；若新建独立插件，已在下方说明不可合并理由。
- [ ] **标准目录**：插件位于 `console/plugins/market/<dir-slug>/`，完整包含 `manifest.json`、`plugin.py`、`README.md`，且未提交 `installed/`、`node_modules/`、`*.zip`、`docs/`、`tests/` 或任何私有凭据/数据库文件。
- [ ] **清单与静态扫描**：已通过 `validate_manifest()`（0 error、0 warning）与 `PluginMarket.static_check()`（无 `subprocess`/`ctypes`/`pickle`/`eval`/`exec`/`os.system` 等拒绝级代码）。
- [ ] **最小权限原则**：`permissions` 仅声明必要白名单权限；若含高危权限（`write:store` / `net:http` / `llm:call` / `settings:write`），已在下方说明必要性。
- [ ] **多租户与 RBAC 隔离**：
  - 普通用户仅操作个人租户数据与自身插件状态，不影响管理员和其他用户；
  - 管理员专属高危接口已放在 `/admin/` 路径并接入 `console/auth.py` 零信任守卫 + Handler 双重 `403 ADMIN_REQUIRED` 校验；
  - 涉及外部真实写操作默认开启 `dry_run=true` 并受 `security.allow_write` 保护。
- [ ] **全生命周期实测**：已在本地实测「市场安装 → 启用 → 核心功能 → 停用 → 删除（卸载）→ 重新安装」完整闭环。
- [ ] **CI 检查通过**：本地已通过 `python -m ruff check --no-cache .`（若改前端，已通过 `npm run typecheck && npm run test && npm run build`）。

### 补充说明（权限理由 / 不可合并理由 / 截图或验证输出）

<!-- 在此补充说明 -->
