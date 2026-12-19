# 🧩 Douyin Console 插件开发、创建规范与 PR 提交流程

> **⚠️ 强制规定**：所有新增插件、官方套件扩展及插件市场变更，**必须严格遵守本文档的全部开发、安全、多租户与目录规范，并通过 Pull Request (PR) 提交审核**，严禁绕过校验直接向主分支推送未经审查的插件代码。

---

## 一、反冗余与整合原则（先评估合并，再考虑新建）

为保持左侧 **「插件功能」** 菜单简洁、避免功能碎片化，本项目已将官方插件收敛为 **高内聚官方套件与全局工坊**（均位于 `console/plugins/market/`）：

| 官方套件 `plugin_id` | 市场目录 Slug | 归属业务域 | 内部包含的核心模块 |
|---|---|---|---|
| `live.ops.suite` | `live-ops-suite` | 直播间运营与运维 | 伴侣推流、自动录制切片、人气榜投屏/跨房大盘 TTS、弹幕抽奖守护、企微/飞书/TG 告警机器人 |
| `commerce.insights.suite` | `commerce-insights-suite` | 电商带货与数据决策 | 小黄车全量销量排行、带货综合分析、AI 复盘周报、全网热点与灵感雷达、16688 商家自动供货 |
| `douyin.engagement.suite` | `douyin-engagement-suite` | 抖音私域互动与获客 | 直播间在线观众采集批量私信、作品评论区 AI 智能互动 |
| `growth.outbound.suite` | `growth-outbound-suite` | 线索挖掘与外呼转化 | 全网关键词线索雷达（含测试/真发双模开关）、司机 CRM & 5 阶段拟人 AI 语音外呼 |
| `ai.proxy.hub` | `ai-proxy-hub` | 内置 AI 反代网关 | Claude / Mistral / DeepSeek / Muse 多通道反代工作台 + 联网搜索 |
| `xhs.ops.suite` | `xhs-ops-suite` | 小红书专属运营套件 | 笔记/评论事件监控、AI 爆文改写、真诚互动回复与声明式数据看板 |
| `bilibili.ops.suite` | `bilibili-ops-suite` | B站专属运营套件 | 视频/直播弹幕亮点追踪、AI 视频要点总结、置顶三连互动话术与看板 |
| `video.auto.editor` | `video-auto-editor` | 全平台 AI 自动剪辑 | 统一素材库/直播切片接入、ASR 文字驱动剪辑、AI 高光编排、横转竖构图、逐词 ASS 字幕与双档渲染 |

**强制要求**：
1. 若新功能属于上述 5 大业务域之一，**优先以独立 Tab / 子模块形式合入对应套件**，不要拆成零散的新插件。
2. 若确实属于全新独立领域、必须新建插件，需在 PR 描述中明确说明**不可合并的理由**。
3. 合并或重命名已有插件时，必须在 `console/api.py`（`_LEGACY_PLUGIN_ALIASES`）与 `web/src/pages/PluginPageView.tsx`（`LEGACY_ALIAS_MAP`）中提供旧 `plugin_id` 兼容别名映射，确保零断链。

---

## 二、标准目录结构与文件红线

所有上架市场的插件统一存放在 **`console/plugins/market/<dir-slug>/`** 下，并遵循以下结构：

```text
console/plugins/market/<dir-slug>/
├── manifest.json     # 【必填】插件清单契约（唯一入口与权限/UI 声明）
├── plugin.py         # 【必填】插件入口模块（主类 / 工厂函数 / 生命周期钩子）
├── README.md         # 【必填】插件功能说明、配置项、权限依据与变更日志
└── <submod>.py       # 【可选】拆分后的内部子模块（entrypoint 用点分模块名支持相对导入）
```

### 严禁提交进仓库的文件（Git / 市场红线）
- **严禁提交运行态安装目录**：`console/plugins/installed/`（已 `.gitignore`，运行时从 `market/` 复制安装）。
- **严禁提交依赖与压缩包**：`node_modules/`、`*.zip`、`__pycache__/`、`*.pyc`。
- **严禁提交任何私有数据或凭据**：`accounts.json`、`config.json`、`cards.txt`、`feimao_tokens.txt`、`proxy_key.txt`、`usage_stats.json`、`batch_results.json`、`console.token`、`master.key`、`*.db`、`*.sqlite`、`*.pem`、`*.key`、`.env`。
- **运行态私有数据隔离**：插件如需落盘配置、账号池、缓存或日志，必须统一写入 Git 忽略的 **`console/data/plugins/<plugin_id>/`** 目录，绝不可污染 `console/plugins/market/`。
- **示例配置命名**：只允许提供脱敏占位示例文件（如 `*.example.json`），且绝不得包含真实 Token/Cookie/手机号/卡号。

---

## 三、`manifest.json` 严格契约（安装期零容忍校验）

宿主校验器位于 [console/plugin_manifest.py](../plugin_manifest.py)，任何不符合以下规范的清单都会被直接拒装且无法通过 CI。

### 1. 必填顶层字段
| 字段 | 格式与规则 | 示例 |
|---|---|---|
| `plugin_id` | 小写字母/数字/点/下划线/短横线，建议 `域.模块.功能` 点分命名 | `"demo.analytics.helper"` |
| `name` | 简明中文展示名 | `"数据洞察助手"` |
| `version` | 严格语义化版本 `x.y.z` | `"1.0.0"` |
| `author` | 作者或团队名称 | `"Douyin Console Community"` |
| `description` | 清晰描述核心能力与权限范围 | `"..."` |
| `entrypoint` | 目录内相对入口，禁止绝对路径/`..`/`\`；支持 `plugin.py:MyPlugin` 或点分合成包 `plugin:MyPlugin`（需要内部相对导入时必须使用点分格式 `plugin:MyPlugin`） | `"plugin:MyPlugin"` |
| `permissions` | 权限白名单数组（不可省略，无权限填 `[]`） | `["read:store", "ui:panel"]` |

### 2. 可选顶层字段
`event_subscriptions`（事件订阅数组）、`ui`（声明式面板数组，**声明 `ui` 时必须在 `permissions` 中包含 `"ui:panel"`**）、`config`（默认配置字典）、`requires`（如 `{"platform": "1.0.0"}`）、`isolation`（`"inprocess"` 或 `"subprocess"`）、`tags`（市场展示标签数组）、`icon`、`homepage`、`license`。

### 3. 权限白名单（最小权限原则）
**只允许声明以下 11 个白名单权限**，禁止编造权限名；标有 **高危** 的权限必须在 `README.md` 与 PR 中解释用途：

| 权限名 | 级别 | 说明与运行时二次闸门 |
|---|---|---|
| `read:store` | 普通 | 只读查询数据库（仅允许 `SELECT` / `WITH`，禁用危险 SQL 函数） |
| `read:accounts` | 普通 | 读取账号公开信息（绝不含 Cookie 等敏感凭据） |
| `analytics:read` | 普通 | 调用时序与统计分析服务 |
| `settings:read` | 普通 | 读取控制台设置项 |
| `events:publish` | 普通 | 向事件总线发布自定义事件 |
| `events:subscribe` | 普通 | 运行时动态订阅额外事件（`manifest.json` 静态声明的事件无需此权限） |
| `ui:panel` | 普通 | 暴露声明式 UI 面板（声明 `ui` 时必填） |
| `write:store` | **高危** | 写数据库（运行时仍受全局 `security.allow_write` 总开关约束） |
| `net:http` | **高危** | 发起公网 HTTP 请求（必须走宿主连接池 + `netguard` SSRF 校验 + 全程审计） |
| `llm:call` | **高危** | 调用控制台大模型路由（计入宿主额度与兜底链） |
| `settings:write` | **高危** | 修改非受保护设置项；以下受保护键 **硬禁止修改**（即使开启 `full_trust` 也拦截）：`security.*`、`plugins.full_trust`、`plugins.install_dir`、`plugins.market_dir`、`plugins.market_index_url`、`plugins.allow_remote_index`、`plugins.sandbox_enabled`、`im.kill_switch`、`im.allow_protocol_send`、`im.mode`、`im.auto_reply_enabled`、`im.auto_reply_dry_run`、`comment_ai.enabled`、`comment_ai.dry_run`、`comment_ai.require_approval`、`alerts.webhook_url`、`ai.allow_private_base_url` |

### 4. 官方可订阅事件清单（`event_subscriptions`）
拼错的事件名会在安装期被拒绝；支持 `room.*` 前缀通配：
- **直播采集**：`room.sample`、`room.danmaku`、`room.gift`、`room.rank`、`room.lottery`、`room.lottery_push`、`room.like`、`room.member`、`room.social`
- **业务事件**：`gift.received`、`rank.changed`、`alert.fired`、`im.message`、`im.sync`、`ai.report`、`llm.alert`
- **运行时**：`plugin.state`、`task.state`、`collector.changed`、`settings.changed`

---

## 四、安全红线与代码体静态扫描（P1-8 + SSRF + 写闸门）

所有插件代码在安装前和 CI 阶段都会强制执行 **`PluginMarket.static_check()`**（`scan_plugin_code`）：

1. **禁止高危逃逸原语（命中即直接拒绝安装与合并）**：
   - `import subprocess` / `from subprocess import ...`
   - `import ctypes` / `from ctypes import ...`
   - `import pickle` / `from pickle import ...`
   - `os.system(...)`、`os.popen(...)`、`__import__(...)`、`eval(...)`、`exec(...)`
2. **公网请求必须防 SSRF 与 DNS Rebinding**：
   - 严禁插件自行直连任意用户输入的 URL 绕过内网隔离；须使用宿主提供的 `ctx.http` 或调用 `console.netguard` 做公网 IP 前置校验与连接后 peer IP 复检，阻断 `127.0.0.0/8`、`10.0.0.0/8`、`172.16.0.0/12`、`192.168.0.0/16`、`169.254.169.254` 与非 `http/https` 协议。
3. **写操作必须具备显眼「测试演练 / 真实执行」开关**：
   - 凡涉及向外部平台发评、发私信、外呼、下单等副作用操作，必须默认开启 **`dry_run=true`（测试演练模式）**，并在 UI 顶部显著标识当前处于「演练」还是「真实执行」，且真实执行必须遵守 `security.allow_write` 全局写闸门与显式确认。
4. **事件回调不得阻塞主事件循环**：
   - `on_<event>` 若包含网络/耗时逻辑，必须写成 `async def`；长驻循环写在 `async def run(self)` 中，并正确处理 `asyncio.CancelledError`（清理子任务后优雅退出）。

---

## 五、多租户隔离与管理员最高权限规范

本项目采用 **双层多租户插件治理模型**，新插件必须完全兼容：

1. **全局层（管理员最高权限）**：
   - 管理员拥有全站插件的物理安装/卸载/重装、全局启停、重载升级、底层代码导入、脚手架创建，以及 **`POST /api/plugins/{plugin_id}/admin/policy`（开放或禁止普通用户使用）** 最高权限。
2. **租户层（普通用户按需自选）**：
   - 普通用户首次登录插件列表默认为空，须在 **「插件市场」** 自主安装、停用、删除或重装未被管理员禁用的插件（状态持久化在 `user_plugins` 表中，租户间物理隔离，互不干扰，也不会删除宿主机文件）。
   - 插件若提供独立业务 API 或数据表，**必须按 `owner_id` / `user_id` 隔离读写**，防止普通用户越权访问他人数据或凭据。
3. **管理员专属高危功能 RBAC 双重门禁**：
   - 任何高危运维能力（如批量自动注册、卡池/接码池、本地文件系统 MCP、热更新、系统级配置、浏览器过验证辅助等），必须：
     1. 后端路由统一放在 `.../admin/...` 路径下；
     2. 同时接入 [console/auth.py](../auth.py) `_verify_zero_trust_access` 零信任拦截 与 路由 Handler 内 `role == "admin"` 校验（非管理员返回 HTTP `403` `ADMIN_REQUIRED`）；
     3. 前端通过 `usePermissions().isAdmin` 隐藏管理员专属 Tab 与按钮。

---

## 六、前端 UI 集成规范（二选一）

### 方式 A：零前端代码声明式 UI（推荐，适合配置表单、监控卡片、日志、报表）
在 `manifest.json` 的 `ui` 数组中声明面板，宿主 [console/plugin_ui.py](../plugin_ui.py) 自动组装数据并渲染：
- 支持的 7 种组件：`table`、`chart`（`chart_type`: `line|bar|pie`）、`card`、`markdown`、`form`（字段类型 `text/number/bool/select/textarea/password`，保存走宿主 `/api/plugins/<id>/config`）、`log`、`tabs`。
- **每个叶子组件必须声明 `data_source`**，对应插件类上的同名方法；`refresh_interval_s` 取值 `0`（仅手动刷新）或 `1..86400`。

### 方式 B：独立多 Tab React 工作台（适合复杂交互场景）
- 所有入口 **只能挂载在左侧「插件功能」子菜单下**（经 [web/src/pages/PluginPageView.tsx](../../web/src/pages/PluginPageView.tsx) 与 [web/src/App.tsx](../../web/src/App.tsx) 动态注册），**严禁在主侧边栏、个人中心或系统设置页重复塞入独立入口**。
- 复用 `web/src/components/ui.tsx` 基础组件（注意：`Card` 使用 `subtitle=`，`Page` 使用 `desc=`），严禁破坏 `console/settings.py` 的设置分类与字段计数不变量。

---

## 七、最小合规插件模板

### `manifest.json`
```json
{
  "plugin_id": "community.hello.monitor",
  "name": "示例只读监控插件",
  "version": "1.0.0",
  "author": "Your Name",
  "description": "监听直播间采样事件并在插件面板展示实时统计指标（只读无副作用）。",
  "entrypoint": "plugin:HelloMonitorPlugin",
  "permissions": [
    "read:store",
    "ui:panel"
  ],
  "event_subscriptions": [
    "room.sample"
  ],
  "config": {
    "threshold": 100
  },
  "requires": {
    "platform": "1.0.0"
  },
  "tags": [
    "示例",
    "只读监控"
  ],
  "ui": [
    {
      "key": "overview",
      "title": "监控概览",
      "description": "实时展示采样计数与告警阈值",
      "refresh_interval_s": 15,
      "components": [
        {
          "key": "kpi_samples",
          "type": "card",
          "title": "累计采样次数",
          "data_source": "kpi_samples",
          "refresh_interval_s": 10,
          "props": { "label": "采样次数", "unit": "次", "format": "int" }
        },
        {
          "key": "guide",
          "type": "markdown",
          "title": "使用说明",
          "data_source": "guide_markdown",
          "refresh_interval_s": 0
        }
      ]
    }
  ]
}
```

### `plugin.py`
```python
# -*- coding: utf-8 -*-
"""示例只读监控插件。"""
from __future__ import annotations

import asyncio
from typing import Any, Dict


class HelloMonitorPlugin:
    def __init__(self, ctx: Any):
        self.ctx = ctx
        self.sample_count = 0

    def on_load(self) -> None:
        self.ctx.log("community.hello.monitor loaded")

    def on_enable(self) -> None:
        self.ctx.log("community.hello.monitor enabled")

    def on_disable(self) -> None:
        self.ctx.log("community.hello.monitor disabled")

    def on_unload(self) -> None:
        self.ctx.log("community.hello.monitor unloaded")

    async def run(self) -> None:
        while True:
            try:
                await asyncio.sleep(60)
            except asyncio.CancelledError:
                return

    def on_room_sample(self, _ev: Any) -> None:
        self.sample_count += 1

    def kpi_samples(self) -> Dict[str, Any]:
        return {"value": self.sample_count, "hint": "自启用以来收到的 room.sample 次数"}

    def guide_markdown(self) -> Dict[str, Any]:
        return {"markdown": "### 示例插件\n\n仅订阅 `room.sample` 事件并统计次数。"}


Plugin = HelloMonitorPlugin


def create_plugin(ctx: Any) -> HelloMonitorPlugin:
    return HelloMonitorPlugin(ctx)
```

---

## 八、提 PR 前强制本地自检命令

提交 PR 前，**必须**在本地执行以下全部校验并确保 **0 报错、0 警告**：

```bash
# 1. 一键跑完官方插件市场合规检查（必备文件 / 禁传私有文件 / Manifest 0 error 0 warning / P1-8 代码体扫描 / console.api 导入）
python scripts/verify_plugin_market.py

# 2. 后端代码风格与语法静态检查（与 GitHub Actions 一致）
python -m ruff check --no-cache .

# 3. 若改动了前端代码，必须通过 i18n 审计、类型检查、单测与生产构建
cd web
npm run typecheck
npm run test
npm run build
```

---

## 九、必须遵守的 Pull Request (PR) 提交流程

**所有新插件或插件修改一律走 PR 流程，未经审核不得直接合并：**

1. **创建独立分支**：从最新 `master` 拉出特性分支，命名格式为 `feat/plugin-<dir-slug>`（修复类用 `fix/plugin-<dir-slug>`）。
2. **严格按规范开发**：代码放在 `console/plugins/market/<dir-slug>/`，补齐 `manifest.json`、`plugin.py`、`README.md`，严禁混入 `docs/`、`tests/`、`console/data/`、`console/plugins/installed/` 或任何私人账号/凭据文件。
3. **运行本地全量自检**：跑完第八节全部命令，并在本地控制台实测 **市场安装 → 启用 → 面板/动作调用 → 停用 → 删除（卸载）→ 重新安装** 全生命周期，同时验证管理员与普通用户双视角权限隔离。
4. **提交 PR 至 `master`**：
   - 在 GitHub 发起 Pull Request，完整填写自动弹出的 `.github/PULL_REQUEST_TEMPLATE.md` 检查清单；
   - 说明：**插件用途、是否可并入现有 5 大套件、申请的权限清单与高危权限理由、安全与多租户隔离验证结果**；
   - 确保 GitHub Actions CI（`backend-lint`、`plugin-market-and-backend-smoke`、`frontend-typecheck`、`linux-docker-smoke`）全部通过；
   - 由仓库管理员完成安全与架构 Review 后方可合并上架插件市场。
