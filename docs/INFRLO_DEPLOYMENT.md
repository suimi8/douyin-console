# Infrlo (PaaS) 极速部署指南

本项目已全面支持容器化部署，包含标准 `Dockerfile` 与 `docker-compose.yml`，且已适配 PaaS 平台的动态端口注入（`$PORT` 环境变量优先）。

---

## 方式一：基于 GitHub 仓库直接一键部署（推荐）

1. **推送代码至 GitHub / GitLab**：
   - 确保包含根目录的 `Dockerfile`、`requirements-server.txt`、`console/`、`protocol/`、`tools/`、`scripts/`。
   - 请确保同时包含 `web/` 目录：`Dockerfile` 采用多阶段构建（multi-stage build），会自动将 `web/` 编译至 `console/static/`，无需预先在本地或云端手动打包。

2. **登录 Infrlo 控制台**：
   - 访问 [Infrlo 官网](https://infrlo.com)，登录或注册账号。
   - 点击 **「Create New Project」** 或 **「New Service」**。
   - 选择 **「GitHub Repository」** 并授权连接包含本项目的仓库。

3. **配置环境变量（Environment Variables）**：
   在 Infrlo 的服务设置中添加以下环境变量：
   ```env
   DY_CONSOLE_HOST=0.0.0.0
   DY_CONSOLE_PORT=1635
   PYTHONUNBUFFERED=1
   ```
   > 注：Infrlo 分配 `$PORT` 变量时，系统会自动监听 Infrlo 指定的端口。原 `DY_CONSOLE_INJECT_TOKEN=1` 注入逻辑已于 2026-11-05 从代码移除，无需配置。

4. **挂载持久化卷（Persistent Volume，重要）**：
   - 如果需要持久保存已绑定的抖音账号、Token 和业务数据：
   - 在 Infrlo「Volumes / Disks」中添加持久化存储：
     - **Mount Path**: `/app/console/data`
     - **Size**: 建议 5GB - 20GB

5. **启动与访问**：
   - 点击 **「Deploy」**，Infrlo 会自动依据 `Dockerfile` 构建镜像并启动服务。
   - Infrlo 会自动分配一个带 HTTPS 的公开二级域名（例如 `https://douyin-console.infrlo.app`），点击即可直接在公网访问！

---

## 方式二：构建 Docker 镜像后推送至 Docker Hub / Infrlo 镜像源

如果您不想将逆向协议源码上传至公共 Git 仓库，可本地构建镜像并推送到私有 Registry：

1. **本地构建镜像**：
   ```bash
   docker build -t your-dockerhub-username/douyin-console:latest .
   ```

2. **推送镜像**：
   ```bash
   docker push your-dockerhub-username/douyin-console:latest
   ```

3. **在 Infrlo 中选择「Deploy from Docker Image」**：
   - 镜像名填写 `your-dockerhub-username/douyin-console:latest`
   - 端口映射：外部端口 -> 内部 1635
   - 配置持久卷：挂载到 `/app/console/data`
