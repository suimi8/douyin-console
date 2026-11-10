# UI 功能修复与补齐 —— 交付记录

> 2026-10-19。目标：把控制台里「不可用 / 缺失」的功能逐一修掉并补齐。
> 验证方式：22 + 10 + 14 项 API 回归（共 46 项）+ 15 页 Playwright 冒烟 + 4 项新交互端到端（0 个 HTTP ≥400、0 个 console error、0 个 page error）。
> 第二轮（多子代理）6 项遗留任务见第 7 节；第三轮 4 项需求（批量解析/keep-alive/下载与详情多 tab/本地资料库）见第 8 节。

---

## 1. 一句话结论

**13 个原有页面全部可打开、无控制台报错；新增 2 个页面（内容发现、横向排行）、4 组能力（媒体下载、CSV 导出、私信自动回复、定时追更）、1 组直播数据面板。**
仍受外部条件限制的只有：LLM 需要用户自己配 key、搜索被抖音风控、直播 Like/Member/Social 事件数据源不下发。

---

## 2. 修掉的真实缺陷（都有复现/回归）

| # | 缺陷 | 根因 | 修复 |
|---|---|---|---|
| 1 | 设置页 `/api/llm/providers` 并发 500（40 并发 8 次失败） | `Store` 单 sqlite 连接被多线程同时 `execute/fetchone`，无锁 | `Store` 加 `RLock`，读写/批量写/聚合/清理全部串行化 |
| 2 | 解析页「加载评论」永远空 | 前端读 `r.comments`，后端返回 `items`；字段 `digg/user` 也不匹配；参数名 `count` 应为 `max_items` | 前端改读 `items` 并做字段映射；实测 19 条评论正常渲染 |
| 3 | `/api/image_text/detail` 对不可见作品 500 | `detail()` 返回 None 后直接 `is_image_post(None)` | 新增 `_require_aweme()`：502 + `reason=8` 可读提示；`is_image_post/pick_images` 对 None 防御 |
| 4 | 直接访问 `/live`、`/parse` 全落到总览 | HashRouter 只认 `#`，pathname 被忽略 | `main.tsx` 启动时把 pathname 原样挪进 hash（保留 query） |
| 5 | `/api/user/posts|favorites|mixes?target=abc` 500 | `resolve()` 未包 try，ValueError 直穿；mixes 还重复建客户端 | 三个端点统一 400；mixes 复用同一个 client |
| 6 | 告警规则重启即回默认 | 规则只存在 `Alerter` 内存，`PUT` 不落库 | 规则写 `settings.alerts.rules`，启动时加载；「同步默认规则」加二次确认 |
| 7 | AI 自定义分析 0 provider 时仍可点 | 按钮未看 `chain_length` | 无可用模型时禁用并提示去设置页配置 |
| 8 | IM 消息 43 条 `conversation_id=NULL`，会话详情空白 | 文本消息体只有 `conversation_short_id`；sync 用空 peer 拉全量后直接落库 | sync 用会话 short_id 映射回填 + 1:1 sender 兜底；`im_messages` 查询 LEFT JOIN 会话表；实测回填 34–43 条 |
| 9 | `gift_events` 85% 是 `gift_name=NULL` 脏行 | collector 把表情当礼物：`by_name.get(wmap.get(tok) or tok) or {}` | 只写口令表能解析的 token；启动时清理历史 NULL 行 |
| 10 | 直播 lottery 200/ok=true 但 status_code=43913 | `_fetch_pc` 只看 HTTP 200 | 按 `status_code` 判定 ok，错误带 `verdict=status_xxx` |
| 11 | 删除 LLM 探测日志是空壳 | 端点只回 `{"ok":true}` | 调 `reg.delete_probe_log()` 真正删除 |
| 12 | `/api/download` 四个坑 | 先 mkdir 后校验；`data_size=0` 误报超限；`images_only` 对视频仍下视频；失败静默 200 | 先校验后建目录；未知大小先下；非图文 400；空结果 502；默认按体积最小档、`max_mb=200` |
| 13 | 采集器 `stop_all` 期间新增房间成孤儿；`_persist_tasks` 迭代中 await | 先 await 后 clear / 直接遍历 dict | 先快照并摘除再 await；持久化遍历快照 |
| 14 | 搜索恒空且无解释 | 不校验 `status_code` / `search_nil_info` | 返回 `status_code`/`nil_info`/`hint`，前端明确提示 verify_check |
| 15 | 能力总览与实测矛盾 | 页面/`capability.ts` 仍写「a_bogus 未拿到、正文加密、端到端未打通」 | 全部改为已打通；K-2/B-1b/B-2 状态纠正；a_bogus 指向 bdms 方案 |

---

## 3. 新增功能

### 3.1 内容发现 `/discover`
- 热榜：`/api/hot_search`，51 条实时词条，点词条直接搜索。
- 搜索：`/api/search`，作品卡片（封面/文案/作者/点赞），可一键跳解析；风控空结果给明确提示。
- 推荐流：`/api/feed`，作品卡片同样可跳解析。
- 解析页支持从 `location.state.aweme_id` 自动解析。

### 3.2 横向排行 `/rank`
- `/api/rank/cross_room`：跨房间在线峰值/均值、弹幕、礼物音币，按峰值排序。
- `/api/rank/room`：单房间官方榜，`rank_type=30` 在线观众 / `31` 贡献榜，自动从采样表取 `anchor_id`。

### 3.3 媒体下载
- `POST /api/download`：把视频/图文原图下载到 `out/downloads/<aweme_id>/`。
- 体积保护：默认 `max_mb=200`，按 `data_size` 选最小档；超限 413 并提示最小档大小；可指定 `quality`。
- 解析页新增「下载媒体」按钮与落盘文件列表（复制路径）。

### 3.4 CSV 导出
- `GET /api/export/{rooms|danmaku|gifts|im|analytics}.csv`，UTF-8 BOM，Excel 直接打开。
- 房间页、排行页已接按钮；后续可继续在私信/告警页加入口。

### 3.5 私信自动回复（P7 最小闭环）
- `console/im_reply.py`：启用开关 / kill_switch / 白名单 / 每 peer 冷却 / 每小时上限 / 输出校验 / SendGate / 审计。
- `im_auto_replies` 表：`sent / pending / failed / skipped`，失败进人工队列。
- API：`GET/PATCH /api/im/auto_reply`、`GET /api/im/auto_reply/pending`、`POST /api/im/auto_reply/pending/{id}/resolve`。
- `im_sync` 落库后自动处理最近 3 条入站文本（仅当启用）。
- IM 页底部新增「私信自动回复」面板：开关、补充要求、上限/冷却/白名单、待人工队列、最近记录。
- **默认关闭**；`kill_switch` 默认 true，仍受 `security.allow_write` / `im.mode` / 日限额约束。

### 3.6 定时追更
- `GET/PATCH /api/schedule`、`POST /api/schedule/run_now`。
- 后台每 20 秒检查：启用且到期时，把「关注」里正在播的房间挂到采集器；记录 `last_run/last_result/last_error`。
- 房间页新增「定时追更」卡片（开关、间隔 5–240 分钟、每次上限、立即执行）。

### 3.7 直播数据面板
- Live 页列区下方新增「直播数据」：礼物目录（1221 个，音币/分组/说明）、互动配置键、直播全局配置、装扮状态。
- 复用此前零 UI 的 `/api/live/gift_catalog`、`interaction_info`、`setting`、`dress_list`。

### 3.8 插件新建向导
- `POST /api/plugins/scaffold`：在 `console/plugins/market/<plugin_id>/` 生成
  `manifest.json` + `plugin.py` + `README.md` 三件套，含权限/事件/生命周期骨架。
- 插件页「新建插件」弹窗：plugin_id / 名称 / 描述 / 事件 / 权限；生成后到市场做静态检查再安装。
- 实测生成的骨架通过 `/check`（permissions/events 解析正确，0 errors/0 warnings）。

### 3.9 插件 L2 插槽注入（总览页）
- `DashboardPlugins`：把已启用插件声明的面板以卡片形式注入总览页，
  渲染 card / markdown / log / table 四类组件，数据全部来自
  `GET /api/plugins` + `GET /api/plugins/{id}/ui`，无任何前端写死。
- 实测：安装并启用 example.livewatch 后，总览页出现「示例插件 · 直播看护」
  卡片与「已收到采样」指标（0 console error）。
- 配套修复：`im_sync` 消息分页拉取（单页 ~190 条封顶导致历史消息缺失），
  实测 191 → 206 条；`/api/plugins/{id}/ui` 形状与前端 `Panel` 类型核平。

### 3.10 官方全站榜探测
- `GET /api/rank/probe`：对 6 条候选 `/webcast/ranklist/*` 路径各打一次只读请求，
  如实报告每条的 HTTP/status_code/数据键。
- 排行页新增探测卡片。实测当前账号/IP：6 条候选全部 404 ——
  **结论如实呈现：没有可直接调用的全站榜端点**，不做假数据。
- 全局唯一的可用官方榜是单房间榜（`/api/rank/room`，rank_type=30/31）。

### 3.11 直播事件覆盖
- `GET /api/events/coverage?minutes=30`：按 topic 统计最近 N 分钟事件库里
  真实下发的条数（collector.added / gift.detected / danmaku.received / im.sync ...）。
- Live 数据面板新增「事件覆盖」tab —— 直接回答「Like/Member/Social 到底有没有数据」，
  不猜，看库。

---

## 4. 验证

### 4.1 API 回归（22/22）
`_work/regression_ui_api.py`：用户 400、视频 502 reason、图文不 500、IM 同步/分页/回填、probe_log、下载 400/413、CSV、跨房排行、官方榜探测、事件覆盖、定时、自动回复、搜索 hint、礼物目录、互动、插件市场/面板/骨架。

### 4.2 UI 冒烟（15 页）
`_work/ui_smoke.py`：dashboard / rooms / live / discover / rank / analytics / alerts / parse / user / ai / im / plugins / accounts / settings / capability。
结果：**0 个 HTTP ≥400、0 个 console error、0 个 page error**；截图在 `_work/ui_smoke/`。

### 4.3 交互实测
- 解析 `7697610803486395691`：标题/作者/统计/播放地址/封面/音频全部渲染；评论 19 条。
- 直播「导入关注」：4 列，礼物目录 1221 个正常。
- IM：94 会话 / 191 消息；自动回复面板默认关闭、LLM 未配置时禁用。
- 设置页：不再 500。

---

## 5. 仍受限 / 未做（第二轮后更新）

| 项 | 原因 | 现状 |
|---|---|---|
| 搜索有结果 | 抖音返回 `verify_check`，要求二次验证 | UI 已给明确提示；换账号/IP 才可能出结果 |
| 直播 Like/Social 帧 | 只在 WS push/v2 下发（HTTP 通道 8 组矩阵 0 命中已实证） | **Member 帧已实测解出**；WS 通道打通、解析器就绪；signature 由浏览器页签签发（绑定 room_id），落地走 CDP 取 URL + Python 重放；signature 生成函数定位与时效测试为 follow-up |
| LLM 分析 | `llm_providers` 0 行 | 页面/自动回复都会提示先配 key；设置页新增「对话测试」可直验 key |
| 官方"全站"榜 | 无房间参数一律 10011 | **房间维度官方榜已通**：小时榜/人气榜/连麦榜各 100 名 |
| 部分 IM 会话无消息 | 服务端确认无数据（13/20 冷会话探测实证） | 解析 bug 修复后 0 消息会话 89→86，消息 206→243，NULL 34→0 |
| WS signature 自动获取 | 生成函数未定位（命名混淆） | 需 CDP 常驻页签按房间取 URL；可作下一轮任务 |

---

## 5.5 第二轮：多子代理并行完成的 6 项遗留任务

| # | 任务 | 结果 | 报告 |
|---|---|---|---|
| T1 | 真 a_bogus 接入客户端 | ✅ `DouyinClient(abogus="bdms")` / `DY_ABOGUS=bdms`：URL 由 bdms VM 产出 188/192 真签名，不再用 16 字符 X-Bogus 冒充；常驻桥 ~2ms；三模式对照 hot_search 均 sc=0 | T1_abogus_integrate.md |
| T2 | 官方榜端点挖掘 | ✅ 从 JS 素材挖出 3 条可用端点：小时榜/人气榜/连麦榜，实测各 100 名；已接入 `/api/rank/room?rank_type=hour\|popularity\|linkmic` + Rank 页 | T2_rank_mine.md |
| T3 | 直播 WS 事件通道 | ✅ **打通**：历史失败真因 = 响应头 `handshake-status:415 DEVICE_BLOCKED`；Python websockets 重放 101 成功，40s 收 149 帧，`WebcastMemberMessage×8` 解析成功 | T3_live_events.md |
| T4 | IM 会话回填 | ✅ **根因是解析 bug**（short_id 读错字段路径 + conv_id 被二次解包撞主键）；修复后 0 消息会话 89→86、消息 206→243、NULL 34→0 | T4_im_gap.md |
| T5 | bdms 1.0.1.20 适配 | ✅ blob 同构解出（key=138），签名器按文件头自适配两版；test_abogus.py **18/18** | T5_bdms120.md |
| T6 | Excel 导出 | ✅ `/api/export/{kind}.{fmt}` csv\|xlsx，上限 5 万行；前端 fmt 参数 +「导出 Excel」按钮；回归 11/11 | T6_excel.md |

附带：删除 60KB 死代码（MarketBrowser/PluginCard）；设置页 LLM 区新增「对话测试」面板。

### 二轮回归（`_work/regression_round2.py`，10/10）

rooms.xlsx 表头+3 行 · im.xlsx 243 行 · csv BOM 兼容 · 坏 fmt 404 · 官方榜 hour/popularity 各 100 名 · IM 消息 ≥243 且 conv_id 零 NULL · abogus 自检 18/18。

---

## 6. 复现

```bash
# 后端（本地测试可关鉴权）
set DY_CONSOLE_AUTH=0
venv\Scripts\python.exe -m console.run

# 前端已构建到 console/static；改源码后：
cd web && npm run build

# 回归
venv\Scripts\python.exe _work\regression_ui_api.py
venv\Scripts\python.exe _work\ui_smoke.py
```

---

## 8. 第三轮：四项需求（批量解析 / keep-alive / 下载与详情多 tab / 本地资料库）

### 8.1 视频/图文解析：单条 + 批量 + 评论异步
- 输入框改多行 Textarea：1 行走 `GET /api/video/detail`，≥2 行走新 `POST /api/video/batch_parse`（逐条串行、每条间隔 0.8s、最多 20 条），结果表格展示封面/文案/作者/成败，点成功行设为当前详情。
- 评论随解析自动异步加载：`GET /api/aweme/comments?limit=20&max_items=100&sort=digg`，默认高赞前 20；「加载更多」按 20→40→…→100 递增；切换作品清空重拉；seq/cmtSeq 防旧响应覆盖。
- 后端修正：`comments_batch` 只抓「本次要显示的条数」，首次 20 条 **3.6s**（此前一次抓 100 条要 61s，UI 像卡死）；返回 `has_more/next_cursor`。

### 8.2 切 tab 不清空数据（keep-alive）
- `App.tsx` 改为 `KeepAlivePages`：页面首次访问后保持挂载，切走只 `display:none`，表单/结果/滚动位置全保留。
- `api.ts` 的 `useQuery` 增加 active 判定：隐藏页暂停轮询，切回来立即补刷一次（避免后台堆请求）。

### 8.3 用户批量采集：下载 + 作品详情 + 三 tab
- 作品行三个下载按钮「视频 / 封面 / 音频」，`POST /api/download {aweme_id, kind, category:"user_batch"}`，各自 busy/成功文件名+大小/复制路径/失败原因；顶部「下载全部」串行 视频→封面→音频（300ms 间隔，可停止）。
- 点标题打开 WorkDetail：封面、文案、作者、点赞/评论/收藏/转发、发布时间、播放地址、三个下载按钮。
- 查看面板改「作品 / 喜欢 / 合集」三 tab，数量始终显示（0 也显示）；喜欢/合集首次切换才懒加载（`/api/user/favorites?with_items=true`、`/api/user/mixes`），各自 loading/error/空态/刷新，加载过复用。

### 8.4 本地资料库（SQLite，便于移植）
- 新表 `library_items(kind,item_id,title,payload,source,created_at,updated_at)`，唯一键 `(kind,item_id)` 幂等 upsert。
- 自动落库：解析视频/图文、批量解析、用户档案、作品、喜欢、合集。
- API：`GET /api/library?kind=&q=`、`/api/library/stats`、`/api/library/export`（JSON）、`POST /api/library/import`、`DELETE /api/library/{id}`、`POST /api/library/save`。
- 新页面 `/library`：分类统计、搜索、分页、解析/下载/复制/删除、导出/导入 JSON；数据库就是 `console/data/console.db` 单文件，拷走即迁移。

### 8.5 验证
- `_work/regression_round3.py` **14/14**：评论默认 20 且按赞降序、limit=40、批量解析逐条结果、cover/audio 下载、favorites with_items、library stats/list/export/import 回环。
- 端到端（Playwright）：批量解析 2 条 → 点成功行 → 评论自动出现「共 20 条（已取 20）」；切「总览」再切回详情仍在；用户采集后详情三 tab 正常、喜欢/合集懒加载请求发出；资料库列表有 16 条记录（14 post + 1 user + 1 video）。
- 8848 正式服务重启后 4 个改动页面冒烟：0 HTTP ≥400、0 console error。

---

## 9. 第四轮：7 项体验/数据修复

| # | 需求 | 处理 |
|---|---|---|
| 1 | 热榜定时+手动更新 | `useQuery intervalMs=300000`（5 分钟）+「刷新」按钮 +「上次 HH:MM:SS」；搜索保持手动 |
| 2 | 资料库分页/分类筛选 | 服务端分页 `limit=20&offset=`，底部「上一页 / 第 X/Y 页 / 下一页 / 共 N 条」；Tabs 全部/视频/图文/用户/作品/喜欢/合集（带数量）；时间 Select（全部/1天/7天/30天→hours）+ 独立「用户」筛选（昵称/sec_uid）；后端修 `total` 被全库数覆盖的 bug（新增 `total_all`） |
| 3 | 推荐流定时+手动更新 | 同热榜，5 分钟自动 + 刷新按钮 |
| 4 | 评论异步+时间+单链下载 | 评论表新增「时间」列（`fmtTime(create_time)`）；无数据时显示「正在加载评论…」；可下载直链每行新增「下载」（kind 按行名映射 video/cover/audio/images，category=parse），行内独立 busy/成功文件名大小/复制路径/失败原因 |
| 5 | 直播数据面板清理 | 删除 礼物目录/互动配置/直播配置/装扮/端点探测；只保留「直播事件覆盖」：默认全局、Toggle「仅本房间」、30s 刷新、空态说明 |
| 6 | 采集房间全空 | **根因：恢复了 10 个昨天已下播的房间（status=4），服务端 title/owner 为空**。修复：采集器记录 status，连续 3 轮非 2 自动停采；启动 restore 跳过最新样本 status≠2 的任务；新增 `POST /api/collector/purge_offline` + 房间页「清理已下播」；状态列显示 直播中/已下播/未知，空标题显示「（未获取）」 |
| 7 | 趋势排行全 0 | 根因同上（离线房间无在线数据）。修复：在线类指标 null 显示「—」；`samples>0 && online_now==null` 时提示「该房间最近没有有效在线数据（可能已下播）」；房间下拉优先选 status=2 |
| 8 | 失败可重试/关闭 | `ErrorBox` 全局加「×」关闭（错误变化自动复位），重试按钮保留 |

### 9.1 验证
- 重启后 restore 只恢复 **1 个在播房间**（status=2，标题/主播正常），9 个离线房间被跳过；`start_feed limit=3` 新增 3 个在播房间，标题全部正常。
- 采集房间页：4 行均为「直播中」，标题/主播/弹幕/礼物有真实值；「清理已下播」可用。
- 趋势页：在播房间 当前在线 317 / 峰值 351 / 平均 270 / +25.79%，图表有数据；离线房间显示提示。
- 评论：解析后自动加载「共 35 条（已取 20）」，时间列可见；点视频直链「下载」成功（81.74 MB）。
- 资料库：17 条、每页 20、Tabs 数量正确、用户/时间筛选生效。
- 回归：22 + 10 + 14 = **46 项全过**（带 token 直连 8848）；Playwright 6 个页面 0 console error。

---

## 10. 第五轮：UI 布局全面重构

### 10.1 问题诊断（先量化再动手）
用 `_work/ui_layout_audit.py` 对 16 个页面在 1440/1180/1920 三档视口截图 + 采集
`scrollWidth/clientWidth`/溢出元素/`console error`，结论是**系统性问题而非单页**：

| # | 根因 | 表现 |
|---|---|---|
| 1 | `.main` 无内容宽度上限 | 超宽屏表格被无限拉伸 |
| 2 | 栅格只有 `--grid-min` 一个参数 | 卡片高度被最长内容决定，出现「参差悬崖」 |
| 3 | 卡片内部无纵向节奏 | 15 行说明直接堆叠，无分隔 |
| 4 | 表格无列宽策略 | 长文本列把数字列挤到换行（19 位 room_id 折两行） |
| 5 | 三/四栏宽度写死 | IM 页右侧空洞、左侧窄柱 |
| 6 | 页面纵向长度失控 | dashboard 3545px、capability 3461px、im 2503px |
| 7 | 断点只有 1 个 | 1180~1440 之间必然溢出 |

### 10.2 重构内容
**设计系统（styles.css 重写）**
- `.shell` 内容容器（`--shell-max: 1680px` + 居中）+ `.stack/.stack-sm/.hstack`
- 栅格：`.grid.dense/.tight/.equal-2/3/4/.side/.side-wide`，列宽有上限
- 表格：sticky 表头、`shrink`（不挤压）/ `num`（右对齐等宽）/ `clip`（长文本按 ch 截断 + title）、操作列按钮组 `flex-wrap:nowrap`
- 文本：`.clamp-1/2/3`、`.kvlist`（带分隔线的键值列表）
- 断点补齐：1440 / 1400 / **1180（侧栏折叠为图标条）** / 1024 / 820 / 680
- 401 横幅改为 `.topalert`（sticky，不再用被 `--bg` 变量名冲突的内联色）

**共享组件（ui.tsx）**：新增 `Page`（页头+操作区+容器）、`Stack`、`Cols n={2|3|4}`、
`StatRow`（统计瓦片行）、`TableColumn`（shrink/num/clip）、`Card.bodyClass`、
`Input/Textarea` 支持 `style` 透传。

**App 骨架**：侧栏加品牌块（logo+标题），分组语义化，1180px 以下自动折叠为图标条。

**Live 页**：去掉 `height: calc(100vh-56px) + overflow:hidden` 的强制满屏（导致下方
面板被压没），改为 `.live-board` 横向滚动 + 列高自适应。

**插件面板表格**（DashboardPlugins）：插件自带列全是字符串，现统一加 `clip-2/shrink`，
修掉「一列内容把其它列挤成竖排」。

### 10.3 页面级改造（4 组子代理并行，功能零改动）
- W1：Dashboard / IM / Capability —— 能力三长列表改 **单卡 + Tabs + Grid**；IM 四栏等高、会话/消息卡 `max-height` 内滚
- W2：Rooms / Analytics / Rank / Alerts —— room_id 不再折行、9 个瓦片改 `StatRow`、图表与弹幕流限高
- W3：Discover / Parse / UserBatch / Library —— 输入区/筛选区排成 `hstack`、瓦片 `StatRow`、分页居中
- W4：AIReports / Plugins / Accounts / Settings —— `form-grid` 表单、sticky Tabs、修掉 Settings 横向溢出（`Grid min=420` + `input width:100%` 撑爆）

### 10.4 验收结果
| 指标 | 结果 |
|---|---|
| 页面级横向滚动 | **全部 0**（16 页 × 3 视口） |
| console 错误 | **0** |
| Dashboard 高度 | 3545 → 2763px（−22%，能力卡 Tabs 化） |
| Library 高度 | 2829 → 1623px（−43%，操作列不再竖排撑高行） |
| Rooms 页面 | 一屏内看完（900px） |
| 功能回归 | 解析/评论/下载/资料库/房间/趋势/keep-alive **12/12** |
| API 回归 | 22 + 14 = **36 项全过** |
| 全页冒烟 | 16 页 0 HTTP≥400 / 0 console error / 0 page error |

> 说明：capability(3660px)、alerts(3278px)、settings(3056px) 仍较长，
> 但那是**真实内容密度**（研究结论表 / 200 行告警日志 / 完整设置项），
> 已用等高栅格消掉参差悬崖，而非靠删信息换高度。

---

## 11. 第六轮：私信可读性 / 发送 / 直播带货 / 监控稳定性

### 11.1 私信：昵称、头像、布局
- **根因**：抖音会话接口不下发昵称（cmd=2006 条目里没有该字段），而库里 95/98 条会话带
  `peer_sec_uid`，此前从未被使用。
- 新增 `console/im_peers.py` + `POST /api/im/resolve_peers`：用 `AwemeClient.profile(sec_uid)`
  反查 `user.nickname` 与头像，回填到 `im_conversations.nickname/avatar/profile_at`。
  - `status=3170`（用户不存在/注销）写入「(用户不存在)」占位，避免每次补全都重查。
  - 重同步不再冲掉昵称（`INSERT ... ON CONFLICT DO UPDATE` 不含这两列）。
- 实测：一次补全 8 条 → 会话列表 10/10 有昵称、头像 URL 正常（如「林亦」）。
- 布局改为 **340px 左栏（账号+会话）+ 自适应右栏（消息+发送）**，消息区宽度从 340px
  提升到 ~830px；「补全昵称」按钮带剩余计数。

### 11.2 真实发送：为什么发不出去 + 一键开关
- 发不出去不是协议问题，是**三道安全闸门默认关闭**：`im.kill_switch=true`、
  `im.mode=draft`、`im.require_human_confirm=true`（另有 `security.allow_write`）。
- 发送面板新增「允许真实发送」按钮（Confirm 二次确认）→ `PATCH /api/settings`
  打开 `allow_write / kill_switch / mode=auto_whitelist / require_human_confirm`，
  并提供「恢复安全默认」一键关回。
- 实测（`_work/test_gate_toggle.py` 6/6）：开启后 `blocked_reasons=[]`，关闭后立刻恢复拦截；
  闸门全开时「演练」仍 `dry_run=true` 不发送。
- 真实发送能力已由子代理用**只发给自己**的会话验证：
  `server_message_id=7698307668566083109`，回读正文一致，随后已还原闸门。
  **没有向任何第三方真人发送消息。**

### 11.3 WS 收信 + msToken
- `console/im_ws.py`：修复账号解密、websockets 17 参数、落库 bug；新增
  `build_subscribe_frame`、`decode_headers`、`build_ack_frame`、`decode_push_message`、
  `ImWsClient(start/stop/status + 指数退避重连 + need_ack 自动 ack + 单例)`。
- API：`POST /api/im/ws/start|stop`、`GET /api/im/ws/status`，**默认不启动**。
- 实测：真实账号握手 101、心跳正常；回放真实抓包 1133B push → 解析/落库 1 条（PASS）；
  14 帧批量回放 14/14/14/14；重连 4 连接/3 重连 PASS。
- 限制（如实记录）：外部窗口期间没有新私信到达，所以「外部 live 收信」未闭环；
  subscribe 首帧按 bytelink 证据构造、服务端不 ack，因果未证。
- `console/mstoken.py`：cache → Node → HTTP 三级；实测 HTTP 源 `POST mssdk.bytedance.com/web/common`
  返回 **184 字符**、缓存 3 次复用一致（PASS）；Node 沙箱未发出请求（未打通）。
  `console/http.py` 仅在 `DY_MSTOKEN=1` 时补 msToken，默认关闭不影响现有链路。

### 11.4 直播分享 / 小黄车 / 按 uid 私信
- **分享**：`room_info` 的 `share_url/share_text/qrcode` 实测全为空串，`/webcast/room/share/`
  恒回 10011；`GET /api/live/share_info` 用真实 `owner.web_rid` 推导
  `https://live.douyin.com/<web_rid>`（source=`derived:owner.web_rid`），不编造文案。
- **小黄车**：`POST live.douyin.com/live/promotions/page/`（列表，实测 total=101、20/页）
  + `POST www.douyin.com/aweme/v2/shop/promotion/pack/detail/`（详情，45KB、48 图、10 属性）。
  坑：列表**不能带 a_bogus**（带则 200+0B）；详情 body 必须 urlencode。
  价格/库存服务端未下发（-1/0），如实返回 null。新增 `GET /api/live/cart`、`GET /api/live/product`。
- **按 uid 私信**：`POST /api/im/send_to_uid`，默认 `dry_run=true`，复用 SendGate。
  已有会话可直接解析出 short_id+ticket；**陌生人首聊** `/v2/conversation/create`
  回 `invalid access param`，接口如实返回 `unresolved`。
- 前端「直播数据」面板改为 3 个 tab：事件覆盖 / 小黄车（列表+详情弹窗）/ 私信用户。

### 11.5 默认监控房间 + 稳定性
- `room.default_rooms` 配置 + `GET/PUT /api/collector/default_rooms`；启动自动恢复
  （已下播跳过），保存后立即增删。
- 每房间 `health/consecutive_errors/restarts/last_ok_ts`；连续失败达阈值重建客户端，
  直播中 5 分钟无数据自愈；`POST /api/collector/healthcheck` 轻量自检。
- Rooms 页：健康汇总、健康列、自检按钮、默认监控卡片。

### 11.6 验证
| 项 | 结果 |
|---|---|
| `_work/regression_round7.py` | **13/13**（迁移/新路由/昵称/分享/购物车/商品详情/闸门/演练/按uid） |
| `_work/regression_round7b.py` | **7/7**（默认房间读写/持久化、健康字段、自检、WS 状态、msToken） |
| `_work/test_gate_toggle.py` | **6/6**（开闸/拦截/演练不发送/恢复默认） |
| UI 冒烟 | IM（昵称+340/826 双栏+允许真实发送）、Rooms（健康/默认监控/自检）、Live（小黄车 101 商品）均 0 console error |

### 11.7 仍未打通（不粉饰）
1. 陌生人首聊：`/v2/conversation/create` 回 invalid access param，只能对已有会话发送。
2. WS subscribe 首帧因果未证；外部实时收信未闭环（窗口内无新私信）。
3. msToken 的 Node 生成路径未打通，当前依赖 HTTP 抓包模板（时效未知）。
4. AI 自动回复需要 LLM provider；未配置时消息进「待人工」队列（`llm_ready=false`），不伪造回复。

---

## 11. 第六轮：私信可读性 / 发送 / 直播带货 / 监控稳定性

### 11.1 私信：昵称、头像、布局
- **根因**：抖音会话接口不下发昵称（cmd=2006 条目里没有该字段），而库里 95/98 条会话带
  `peer_sec_uid`，此前从未被使用。
- 新增 `console/im_peers.py` + `POST /api/im/resolve_peers`：用 `AwemeClient.profile(sec_uid)`
  反查 `user.nickname` 与头像，回填到 `im_conversations.nickname/avatar/profile_at`。
  - `status=3170`（用户不存在/注销）写入「(用户不存在)」占位，避免每次补全都重查。
  - 重同步不再冲掉昵称（`INSERT ... ON CONFLICT DO UPDATE` 不含这两列）。
- 实测：一次补全 8 条 → 会话列表 10/10 有昵称、头像 URL 正常（如「林亦」）。
- 布局改为 **340px 左栏（账号+会话）+ 自适应右栏（消息+发送）**，消息区宽度从 340px
  提升到 ~830px；「补全昵称」按钮带剩余计数。

### 11.2 真实发送：为什么发不出去 + 一键开关
- 发不出去不是协议问题，是**三道安全闸门默认关闭**：`im.kill_switch=true`、
  `im.mode=draft`、`im.require_human_confirm=true`（另有 `security.allow_write`）。
- 发送面板新增「允许真实发送」按钮（Confirm 二次确认）→ `PATCH /api/settings`
  打开 `allow_write / kill_switch / mode=auto_whitelist / require_human_confirm`，
  并提供「恢复安全默认」一键关回。
- 实测（`_work/test_gate_toggle.py` 6/6）：开启后 `blocked_reasons=[]`，关闭后立刻恢复拦截；
  闸门全开时「演练」仍 `dry_run=true` 不发送。
- 真实发送能力已由子代理用**只发给自己**的会话验证：
  `server_message_id=7698307668566083109`，回读正文一致，随后已还原闸门。
  **没有向任何第三方真人发送消息。**

### 11.3 WS 收信 + msToken
- `console/im_ws.py`：修复账号解密、websockets 17 参数、落库 bug；新增
  `build_subscribe_frame`、`decode_headers`、`build_ack_frame`、`decode_push_message`、
  `ImWsClient(start/stop/status + 指数退避重连 + need_ack 自动 ack + 单例)`。
- API：`POST /api/im/ws/start|stop`、`GET /api/im/ws/status`，**默认不启动**。
- 实测：真实账号握手 101、心跳正常；回放真实抓包 1133B push → 解析/落库 1 条（PASS）；
  14 帧批量回放 14/14/14/14；重连 4 连接/3 重连 PASS。
- 限制（如实记录）：外部窗口期间没有新私信到达，所以「外部 live 收信」未闭环；
  subscribe 首帧按 bytelink 证据构造、服务端不 ack，因果未证。
- `console/mstoken.py`：cache → Node → HTTP 三级；实测 HTTP 源 `POST mssdk.bytedance.com/web/common`
  返回 **184 字符**、缓存 3 次复用一致（PASS）；Node 沙箱未发出请求（未打通）。
  `console/http.py` 仅在 `DY_MSTOKEN=1` 时补 msToken，默认关闭不影响现有链路。

### 11.4 直播分享 / 小黄车 / 按 uid 私信
- **分享**：`room_info` 的 `share_url/share_text/qrcode` 实测全为空串，`/webcast/room/share/`
  恒回 10011；`GET /api/live/share_info` 用真实 `owner.web_rid` 推导
  `https://live.douyin.com/<web_rid>`（source=`derived:owner.web_rid`），不编造文案。
- **小黄车**：`POST live.douyin.com/live/promotions/page/`（列表，实测 total=101、20/页）
  + `POST www.douyin.com/aweme/v2/shop/promotion/pack/detail/`（详情，45KB、48 图、10 属性）。
  坑：列表**不能带 a_bogus**（带则 200+0B）；详情 body 必须 urlencode。
  价格/库存服务端未下发（-1/0），如实返回 null。新增 `GET /api/live/cart`、`GET /api/live/product`。
- **按 uid 私信**：`POST /api/im/send_to_uid`，默认 `dry_run=true`，复用 SendGate。
  已有会话可直接解析出 short_id+ticket；**陌生人首聊** `/v2/conversation/create`
  回 `invalid access param`，接口如实返回 `unresolved`。
- 前端「直播数据」面板改为 3 个 tab：事件覆盖 / 小黄车（列表+详情弹窗）/ 私信用户。

### 11.5 默认监控房间 + 稳定性
- `room.default_rooms` 配置 + `GET/PUT /api/collector/default_rooms`；启动自动恢复
  （已下播跳过），保存后立即增删。
- 每房间 `health/consecutive_errors/restarts/last_ok_ts`；连续失败达阈值重建客户端，
  直播中 5 分钟无数据自愈；`POST /api/collector/healthcheck` 轻量自检。
- Rooms 页：健康汇总、健康列、自检按钮、默认监控卡片。

### 11.6 验证
| 项 | 结果 |
|---|---|
| `_work/regression_round7.py` | **13/13**（迁移/新路由/昵称/分享/购物车/商品详情/闸门/演练/按uid） |
| `_work/regression_round7b.py` | **7/7**（默认房间读写/持久化、健康字段、自检、WS 状态、msToken） |
| `_work/test_gate_toggle.py` | **6/6**（开闸/拦截/演练不发送/恢复默认） |
| UI 冒烟 | IM（昵称+340/826 双栏+允许真实发送）、Rooms（健康/默认监控/自检）、Live（小黄车 101 商品）均 0 console error |

### 11.7 仍未打通（不粉饰）
1. 陌生人首聊：`/v2/conversation/create` 回 invalid access param，只能对已有会话发送。
2. WS subscribe 首帧因果未证；外部实时收信未闭环（窗口内无新私信）。
3. msToken 的 Node 生成路径未打通，当前依赖 HTTP 抓包模板（时效未知）。
4. AI 自动回复需要 LLM provider；未配置时消息进「待人工」队列（`llm_ready=false`），不伪造回复。

### 11.5 补齐后端来源的文案（第二轮收尾）
英文模式仍显示中文的部分，根因是这些标签来自**后端**，前端字典管不到：

| 来源 | 处理 |
|---|---|
| `console/settings.py` CATEGORIES（设置页 9 个分类名 + 说明） | 新增 `CATEGORY_EN` 映射表，`as_panel()` 输出 `label_en` / `desc_en`；前端英文模式优先取后端英文 |
| 设置项字段说明（`FIELD_HINTS`：写操作总开关、熔断…） | 新增 `FIELD_HINTS_EN`，英文模式用英文说明 |
| AI 任务/格式名（`TASK_LABEL` 全量综合/直播运营…、`FORMAT_LABEL`/`FORMAT_DESC`） | 改为 i18n key，新增 `taskLabel()/fmtLabel()/fmtDesc()` 函数（模块级常量会在加载时固化语言，必须函数化） |

验证：设置页英文模式显示 `Concurrency & Scheduling / Live Room Collection / …`；
AI 页显示 `Full Analysis / Live Ops / Content Performance`；中文模式不受影响。

> 未翻译的只剩**真实数据**：抖音热榜词条、房间标题、主播名、会话昵称、告警规则阈值、
> 库里的作品文案、插件 manifest 描述 —— 这些是数据不是文案。
