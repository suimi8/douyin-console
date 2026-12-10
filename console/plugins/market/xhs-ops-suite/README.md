# 📕 小红书笔记与私域运营套件 (`xhs.ops.suite`)

官方小红书平台专属插件套件，严格限定于 `platform: "xiaohongshu"` 作用域，遵循多租户隔离与 AST 安全零违规规范。

## 核心能力
1. **事件驱动监控**：订阅 `xhs.note.captured` 与 `xhs.comment.received`，实时维护有界内存环形缓冲并驱动看板刷新。
2. **AI 爆文改写 (`generate_note_copy`)**：根据主题、口吻与关键词生成小红书高点击标题、正文与 `#话题标签`（无 LLM 配置时自动兜底高质量运营模板）。
3. **评论区真诚回复 (`reply_comment`)**：结合笔记主题与人设生成小红书社区风格互动回复。
4. **笔记录入与事件广播 (`record_note`)**：记录热点笔记并发布 `xhs.note.captured` 事件。
5. **声明式 UI 面板 (`xhs_overview`)**：展示租户小红书账号 KPI、捕获笔记数、AI 草稿数、策略表单、笔记表格与中文指南。
