# 🎞️ AI 自动剪辑工坊 (`video.auto.editor`)

官方全平台全局插件（`v1.0.0`，`platform: "global"`，`platforms: ["*"]`），为抖音、小红书、B站等多平台提供从原始素材/直播录像到成片归档的一站式 AI 自动剪辑工作流。

## 一、核心功能

1. **多源素材聚合接入**：无缝对接全站统一素材库（`media_assets` 视频/音频）、直播全自动录制切片与内置 BGM，零重复上传。
2. **ASR 语音识别与文字驱动剪辑**：支持本地/云端 ASR 提取逐词时间戳，勾选或删减口播台词即可实时联动更新 EDL 剪辑时间线。
3. **AI 爆款高光编排**：自动提炼直播与长视频高光片段、重排叙事节奏并生成口播导语。
4. **横屏转 9:16 竖屏智能构图**：内置 `blur_bg`（高斯模糊背景填充）与 `three_stage`（三段式顶部透明 PNG 带货标题横幅）两种构图模式。
5. **逐词高亮 ASS 卡拉 OK 字幕**：自动匹配各平台底部/右侧 UI 安全区，输出带 UTF-8 BOM 的逐词高亮 ASS 字幕。
6. **音频混音与双档硬件加速渲染**：支持 Edge-TTS 旁白合成与 BGM 混音；先渲染 `540p` 代理视频（支持 HTTP Range `206` 秒级拖拽快审），确认后调用本机可用 GPU/CPU 编码器导出 `1080p` 成片并归档回统一素材库。
7. **声明式总览面板 (`overview`)**：实时展示剪辑工程总数、异步分析/渲染队列状态、FFmpeg 首选硬件编码器与工作流指南。

## 二、默认配置项 (`config`)

| 配置键 | 默认值 | 说明 |
|---|---|---|
| `default_mode` | `"highlight"` | 默认剪辑模式（如 `highlight` 高光切片 / 口播精剪） |
| `default_reframe_mode` | `"blur_bg"` | 横屏转 9:16 竖屏默认构图（`blur_bg` 高斯模糊 / `three_stage` 三段式横幅） |
| `default_platform` | `"douyin"` | 默认适配安全区与画幅的目标平台 |
| `prefer_gpu_encoder` | `true` | 渲染时优先选用探测到的硬件加速编码器（不可用时自动回退 `libx264`） |

## 三、权限最小化依据 (`permissions`)

本插件严格遵循最小权限原则，**未申请** `write:store`、`net:http`、`settings:write`、`read:accounts` 等无关权限：

- `read:store`（普通）：只读统计当前租户下的 `auto_edit_projects` 与 `auto_edit_jobs` 数量，用于总览 KPI 卡片。
- `llm:call`（**高危**）：**仅用于 AI 高光编排与口播脚本智能筛选**，全程走宿主受控 LLM 路由，严格计入租户配额、熔断与审计流水，绝不直连外部不受控端点或接触底层密钥。
- `settings:read`（普通）：读取非敏感运行配置项以适配编码与工作流默认参数。
- `events:publish`（普通）：在剪辑分析或渲染状态变更时向宿主事件总线广播标准状态事件。
- `ui:panel`（普通）：声明并渲染 `overview` 插件总览面板。

## 四、多租户 `owner_id` 安全隔离

- **数据表与查询强隔离**：`auto_edit_projects`、`auto_edit_jobs` 与 `media_assets` 均绑定租户 `owner_id`；插件侧 `ctx.store_query` 强制经过宿主 `TenantScope` 自动改写与 SQLite 连接级只读 Authorizer 双重校验，无归属租户一律 `fail-closed` 拒绝。
- **文件系统与预览隔离**：工程临时工作目录按安全清洗后的 `<owner_id>/<project_id>` 独立隔离，拒绝前端传入任意本机绝对路径；代理与成片预览链接采用绑定 `owner_id` 与有效期的短期 HMAC-SHA256 签名校验，严防跨租户越权访问。

## 五、变更记录

- **v1.0.0**：首发上线全平台 AI 自动剪辑工坊（多源素材接入、ASR 文字驱动 EDL 剪辑、AI 高光编排、横转竖双模构图、逐词 ASS 字幕、540p 代理快审与 1080p 成片归档）。
