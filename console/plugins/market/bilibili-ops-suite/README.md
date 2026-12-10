# 📺 B站视频与直播运维套件 (`bilibili.ops.suite`)

官方 B站平台专属插件套件，严格限定于 `platform: "bilibili"` 作用域，遵循多租户隔离与 AST 安全零违规规范。

## 核心能力
1. **视频与弹幕事件监听**：订阅 `bilibili.video.captured`、`bilibili.live.danmaku` 与 `bilibili.comment.received`，支持直播弹幕关键词过滤与亮点聚合。
2. **AI 视频要点总结 (`summarize_video`)**：基于标题、简介与 BV 号生成结构化要点总结与弹幕互动引导（无 LLM 时优雅降级为内置模板）。
3. **UP主置顶与三连文案 (`draft_pinned_comment`)**：按运营目标快速生成 B站置顶评论与一键三连互动话术。
4. **视频追踪录入与广播 (`record_video`)**：录入 BV 视频并发布 `bilibili.video.captured` 事件。
5. **声明式 UI 面板 (`bilibili_overview`)**：展示租户 B站账号 KPI、追踪视频数、弹幕命中数、运维配置表单、视频/直播亮点表格与中文指南。
