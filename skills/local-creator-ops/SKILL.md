---
name: local-creator-ops
description: 面向本地多平台创作者中台的声明式编排 Skill：通过统一 Markdown 母稿确定性编译 5 平台合规则发布包、基于 errors/fix_hints 自愈迭代、使用最小权限 Scoped PAT 调用本地 MCP Server，以及零账号启动隔离演示沙箱。
---

# Local Creator Ops — 声明式多平台 Agent 编排指南

本 Skill 面向外部 AI Agent（Claude Code / Codex / Antigravity），提供与本机创作者中台交互的标准确定性工作流：**单一母稿 → 确定性多平台编译 → 硬门禁自愈 → 受控执行**。

## 1. 统一母稿规范（`发布素材.md`）

使用单一 Markdown 文档描述全局内容与各平台差异覆写；支持的 5 个标准平台标识为：
`douyin`（抖音）、`xiaohongshu`（小红书）、`bilibili`（B站）、`kuaishou`（快手）、`channels`（视频号）。

```markdown
# 10分钟搭建本地多平台发布流水线

**定时：** 2026-12-25 18:30
**类型：** video

正文介绍核心方法与实测结果，避免广告法极限词与站外导流词。

#AI效率 #多平台运营 #创作者工具

## 小红书
**标题：** 效率翻倍！本地多平台发布流
**定时：** 2026-12-25 19:00
更偏图文种草与步骤清单的精简正文。
#效率神器替代 #打工人必备

## B站
**标题：** 【硬核实测】用单一 Markdown 母稿一键编译五平台合规发布包

## 快手
skip
```

规则要点：
- 全局 `# 标题`、正文、`#话题`、`**定时：**`（默认按 `+08:00` 北京时间规范化）作为基线。
- 任意 `## 平台名` 段落可覆写该平台专属标题、正文、话题与定时；写入单独一行 `skip`（或 `跳过`）即可跳过该平台。
- **单平台严格隔离**：若调用时传入 `platforms: ["douyin"]`，编译结果仅包含 `douyin`，绝不泄露或混入其他平台数据。

## 2. 硬门禁自愈闭环（Deterministic Compile Loop）

调用 `POST /api/manifest/compile` 或 MCP 工具 `compile_manifest` 后，检查返回体：

```json
{
  "ok": false,
  "manifest_id": "mf_...",
  "platforms": ["douyin", "xiaohongshu"],
  "bundles": { "...": "..." },
  "errors": [{ "platform": "xiaohongshu", "code": "COMPLIANCE_FORBIDDEN_WORDS", "message": "..." }],
  "warnings": [{ "platform": "douyin", "code": "MP4_NO_FASTSTART", "message": "..." }],
  "fix_hints": ["[xiaohongshu] 删除或替换高危违禁/导流词..."]
}
```

自愈迭代步骤：
1. 若 `ok === false`，逐条读取 `errors[]` 与 `fix_hints[]`，按建议修订母稿（替换违禁导流词、修正定时格式或补齐素材）。
2. 若 `warnings[]` 提示 `MP4_NO_FASTSTART` 或 `COVER_RATIO_MISMATCH`，先执行 `POST /api/publish/faststart` 或调整对应平台封面比例。
3. 重新编译直至 `ok === true`，再进入下游发布/排期流程。

## 3. Scoped PAT 最小权限鉴权

严禁向外部 Agent 暴露主登录口令或全局管理员密钥，应通过 `/api/auth/pats` 签发最小权限 PAT（格式 `pat.<id>.<random>`，明文仅创建时返回一次，库内仅存 SHA-256 哈希；修改密码或禁用账号会递增 `token_epoch` 使全部存量 PAT 即刻失效）：

| 权限域 Scope | 用途 |
| --- | --- |
| `read:insights` | 查询发布任务与归因转化漏斗（只读） |
| `media:write` | 上传与整理租户素材 |
| `publish:plan` | 编译多平台发布清单与前置校验 |
| `publish:submit` | 提交实际发布/定时任务 |
| `ai:gen` | 调用 AI 成稿/图文视频生成 |
| `doctor:run` | 运行健康体检与演示沙箱初始化 |

## 4. 本地 MCP Server 接入（JSON-RPC 2.0 stdio）

在 Claude Code / Codex / Antigravity MCP 配置中注册：

```json
{
  "mcpServers": {
    "local-creator-ops": {
      "command": "python",
      "args": ["-m", "console.mcp_server"],
      "env": {
        "MCP_PAT": "pat.<token_id>.<secret>"
      }
    }
  }
}
```

可用 MCP 工具：
- `compile_manifest`（需 `publish:plan`）：多平台母稿编译与门禁校验。
- `list_publish_jobs`（需 `read:insights`）：按租户/单平台查看发布记录。
- `get_attribution_funnel`（需 `read:insights`）：查询内容转化漏斗汇总与明细。
- `seed_demo_sandbox`（需 `doctor:run`）：在独立 `data/demo_sandbox.db` 播种 5 平台零账号演示数据，绝不污染生产 `console.db`。
