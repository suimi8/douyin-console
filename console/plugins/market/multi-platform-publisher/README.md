# 多平台发布预检与计划中心 (`multi.platform.publisher`)

本插件借鉴 MIT 开源项目 **social-auto-upload** 的 `BaseVideoUploader` 通用校验与多平台参数规范，提供零重依赖的发布预检与计划生成能力。

## 为什么采用解耦预检模式

- 核心服务端镜像保持轻量（不强制安装 `patchright` / `playwright` / `opencv-python` / `biliup`）。
- `douyin` 与 `xiaohongshu` 继续使用宿主原生发布执行器（`console/publish_executor.py`）。
- `bilibili`、`kuaishou`、`wechat_channels` 等平台通过本插件生成标准化预检计划，可安全交给外部隔离 Worker 消费。
- 插件本身 100% 使用 Python 标准库，零 `subprocess` / `os` / `sqlite3`，通过 AST 静态安全审计。

## RPC 动作

- `list_platforms()`：查看 10 个已建模平台的媒体类型、标题上限与执行模式。
- `validate_media(file_path, media_type='video')`：校验视频/图片文件后缀。
- `validate_schedule(publish_at, min_lead_hours=2)`：校验定时发布时间与最小提前量。
- `build_publish_plan(...)`：执行全量预检并生成默认 `dry_run=True` 的发布计划。
- `list_plans(limit=20)`：查看近期生成的发布计划。
- `status()`：查看插件运行态与安全策略。
