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

# 安装系统依赖 (ffmpeg 供音视频/录播使用, curl 供健康检查)
RUN apt-get update && apt-get install -y --no-install-recommends \
    ffmpeg \
    curl \
    && rm -rf /var/lib/apt/lists/*

# 安装 Python 运行依赖
COPY requirements-server.txt .
RUN pip install --no-cache-dir -r requirements-server.txt

# 拷贝核心代码与多阶段构建的前端产物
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

EXPOSE 1635

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD curl -f http://127.0.0.1:1635/api/health || exit 1

CMD ["python", "-m", "console.run"]
