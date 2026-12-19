# Changelog

本项目所有重要变更均记录在此文件中。格式遵循 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)，版本号遵循 [语义化版本 (SemVer)](https://semver.org/lang/zh-CN/)。

## [0.2.0] - 2026-12-19 (v0.2.0)

### Added
- **多平台运营中心与严格视图隔离**：仅在「全部平台聚合」总览展示跨平台矩阵；切换至具体子平台（抖音 / 小红书 / B站 / 快手 / 视频号等）时，总览、工作台、侧边栏与 `DashboardPlugins` 严格隐藏无关平台模块。
- **统一托管账号与资料自动补全**：全平台扫码、Cookie 导入与登录态体检统一收敛至「个人中心 → 托管账号」树形子页，登录/体检时自动抓取并持久化昵称、头像、UID、互动统计及个人简介（`desc`）。
- **全站共享 SHA-256 去重素材库与异步上传托盘**：基于 `media_assets`（按租户 `owner_id` 严格隔离）实现跨平台图文/视频素材互通，配备全局悬浮后台上传队列托盘、前端 SHA-256 秒传预检、后端并发锁防重及历史记录哈希补算。
- **AI 反代网关中心与任务全链路追踪**：`ai.proxy.hub` 持久化记录统一出口、Claude、Mistral、DeepSeek、Muse 及一键图文/视频任务（`ai_proxy_tasks`），支持检索逐阶段时间线、耗时、脱敏参数、思考链与媒体产物；落实 0 账号禁启空反代及服务启动后已绑号反代后台自动拉起。
- **AI 自动剪辑工坊 (`video.auto.editor`)**：新增多轨道智能剪辑、字幕对齐与 FFmpeg 异步渲染合成工作流，产出一键回流共享素材库与发布队列。
- **32 项双模式分步向导与 KeepAlive 保活**：全站核心流程覆盖「🔒 顺序操作 / 🎛️ 自定义操作」双模式向导（`check-step-flows.mjs` 零失败校验），结合 `display: none` 懒挂载保活与按 `userId` 隔离的 `draftStore` 草稿恢复，杜绝切页或刷新丢失生成中任务。
- **独立安全回滚脚本 (`scripts/rollback_server.py`)**：支持远端 `.bak.*` 快照枚举、指定快照回滚、`--dry-run` 预演及现网 `console/data` 运行态数据防覆盖保护。

### Changed
- **三大巨石模块高内聚拆解**：拆分超长后端路由/服务与前端复合工作台模块，收敛循环依赖并补齐类型契约。
- **发布就绪门禁加固**：统一纳入环境变量模板 `.env.example`、`SECURITY.md`、`LICENSE` 及分步流/i18n/TypeScript/构建联合校验门禁。

### Security
- **58+ 项安全加固与多租户 Scoped PAT 治理**：落地按权限域收敛的 Scoped PAT 个人访问令牌、多租户资产越权阻断、SSRF 私网地址拦截、嵌套报文深度脱敏（`RedactFilter`）、插件文件系统沙箱、systemd 资源熔断及 `console/data` `0700` 权限基线。

## [0.1.0] - 2026-10-01

### Added
- 初始版本：基于 FastAPI + SQLite (WAL) 与 React 18 + Vite 的抖音纯协议扫码登录、PC 会话安全导入、直播监听录制、私信/评论 AI 草稿辅助（默认 `dry_run` 四重安全闸门）及 Docker / Systemd 部署支持。
