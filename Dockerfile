# Stage 1: Build frontend assets from web/ into /src/console/static (per vite.config.ts)
FROM node:22-slim AS web-builder

WORKDIR /src/web

COPY web/package.json web/package-lock.json ./
RUN npm ci

COPY web/ ./
RUN npm run build

# Stage 2: Runtime image
FROM python:3.13-slim

WORKDIR /app

# 可选构建参数: 是否安装 Playwright + Chromium 浏览器运行时
# - 默认 INSTALL_CHROMIUM=0: 轻量快速构建，不拖慢 CI 与常规接口部署
# - 传入 --build-arg INSTALL_CHROMIUM=1: 自动安装 playwright 及 Chromium 系统依赖，
#   供小红书 mnsv2 协议签名、Muse 浏览器驱动等场景使用（非 root appuser 可直接调用）
ARG INSTALL_CHROMIUM=0
ENV PLAYWRIGHT_BROWSERS_PATH=/ms-playwright

# 安装系统依赖 (ffmpeg 供音视频/录播与视频封面提取, curl 供健康检查, libstdc++6 供 Node.js 22 运行)
RUN apt-get update && apt-get install -y --no-install-recommends \
    ffmpeg \
    curl \
    ca-certificates \
    libstdc++6 \
    && rm -rf /var/lib/apt/lists/*

# 拷贝 Node.js 22 运行时（供 Claude / Mistral AI 反代 Sidecar 及 JS 签名器在容器内运行）
COPY --from=web-builder /usr/local/bin/node /usr/local/bin/node
COPY --from=web-builder /usr/local/lib/node_modules /usr/local/lib/node_modules
RUN ln -sf /usr/local/lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
    && ln -sf /usr/local/lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx \
    && node --version

# 安装 Python 运行依赖
COPY requirements-server.txt .
RUN pip install --no-cache-dir -r requirements-server.txt

# 按需安装 Playwright + Chromium（仅当 --build-arg INSTALL_CHROMIUM=1 时执行，默认跳过）
RUN if [ "$INSTALL_CHROMIUM" = "1" ]; then \
        pip install --no-cache-dir "playwright>=1.48,<2" \
        && mkdir -p /ms-playwright \
        && DEBIAN_FRONTEND=noninteractive playwright install --with-deps chromium \
        && chmod -R a+rX /ms-playwright \
        && rm -rf /var/lib/apt/lists/*; \
    fi

# 拷贝核心代码、第三方开源许可声明与多阶段构建的前端产物
COPY THIRD_PARTY_NOTICES.md ./THIRD_PARTY_NOTICES.md
COPY console/ ./console/
COPY protocol/ ./protocol/
COPY --from=web-builder /src/console/static ./console/static

# 创建非 root 运行用户并准备持久化数据与插件目录
RUN useradd -m -u 1000 appuser \
    && mkdir -p /app/console/data /app/console/plugins/installed /app/console/plugins/market/imported /app/out /app/recordings \
    && chown -R appuser:appuser /app/console/data /app/console/plugins/installed /app/console/plugins/market/imported /app/out /app/recordings \
    && chmod 700 /app/console/data

USER appuser

# 环境变量配置 (默认 0.0.0.0:1635)
# P3-2: DY_CONSOLE_INJECT_TOKEN 已删除 —— 该注入逻辑 2026-11-05 已从代码移除,
# 保留 ENV 只会误导运维以为前端 token 注入仍在生效。
ENV DY_CONSOLE_HOST=0.0.0.0
ENV DY_CONSOLE_PORT=1635
ENV PYTHONUNBUFFERED=1

LABEL org.opencontainers.image.title="Douyin Console" \
      org.opencontainers.image.licenses="Proprietary AND GPL-3.0-or-later (ffmpeg subprocess binary; see /app/THIRD_PARTY_NOTICES.md)" \
      org.opencontainers.image.documentation="/app/THIRD_PARTY_NOTICES.md"

EXPOSE 1635

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD curl -f http://127.0.0.1:1635/api/health || exit 1

CMD ["python", "-m", "console.run"]
