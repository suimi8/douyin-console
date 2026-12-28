# Agent-Reach 公开情报雷达 (`agent.reach.radar`)

本插件提炼自 MIT 开源项目 **Agent-Reach** 的零登录公开 HTTPS API 通道，按控制台安全基线重构为可直接通过 AST 静态代码扫描的合规插件。

## 安全边界

- **零 subprocess / 外部 CLI**：移除了原项目中依赖 `curl`、`gh`、`bili-cli`、`opencli` 的子进程调用。
- **零 Cookie 窃取/拷贝**：不包含任何本地 Chrome Session 或浏览器数据库读取逻辑。
- **宿主 SSRF 与审计**：所有请求经由 `ctx.http_get` 发出，叠加 V2EX (`https://www.v2ex.com/api/...`) 与 GitHub (`https://api.github.com/...`) 域名/路径双重白名单。

## RPC 动作

- `v2ex_hot(limit=10)`：获取 V2EX 热门主题。
- `v2ex_latest(limit=10)`：获取 V2EX 最新主题。
- `v2ex_node(node='python', limit=10)`：获取指定节点主题。
- `v2ex_topic(topic_id)`：获取单个主题详情。
- `github_repo(target)`：获取仓库元数据（`owner/repo` 或完整 URL）。
- `github_search(query, limit=10)`：搜索公开仓库。
- `github_issues(target, state='open', limit=10)`：获取仓库 Issues 列表。
- `status()`：查看插件运行态与配置。
