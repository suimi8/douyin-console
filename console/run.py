"""启动入口: python -m console.run  (默认 127.0.0.1:8848)

前端(React/Vite)开发时可把 /api 代理到本端口。
"""
import contextlib
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

if __name__ == "__main__":
    import uvicorn
    from console import auth as _console_auth
    from console import logcfg as _console_logcfg
    from console import singleton as _singleton

    _console_logcfg.install_redact_filter()

    host = os.environ.get("DY_CONSOLE_HOST", "0.0.0.0" if os.environ.get("PORT") else "127.0.0.1")
    port = int(os.environ.get("PORT") or os.environ.get("DY_CONSOLE_PORT", "8848"))

    # AUD-13: 单实例互斥 —— 必须在 import console.api (进而触发 lifespan
    # 与采集器/任务恢复) 之前拿到锁, 第二实例直接退出, 不碰任何共享状态。
    _lock = _singleton.acquire(port=port)
    if not _lock:

        print("已有实例在运行（%s），锁文件: %s"
              % (_lock.describe(), _lock.path), flush=True)
        if _lock.stale:
            print("  提示: 持有者进程可能已退出, 可手动删除该锁文件后重试。",
                  flush=True)
        sys.exit(2)

    from console.api import app as _app

    # msToken 自动轮换守护: 与 api.py 的 lifespan 合并挂载 (api.py 不动)。
    # 现役 Starlette 1.8 已移除 on_startup/add_event_handler, 只认
    # lifespan_context —— 这里把守护 start 包装进 lifespan 开头, shutdown
    # 结尾(先于原 lifespan 关库)取消, 顺序安全。
    _orig_lifespan = _app.router.lifespan_context

    @contextlib.asynccontextmanager
    async def _lifespan_with_mstoken_refresher(app):
        from console import mstoken
        mstoken.start_auto_refresher()
        try:
            async with _orig_lifespan(app):
                try:
                    yield
                finally:
                    # 先于原 lifespan 关库停守护, 审计尾巴不丢
                    await mstoken.stop_auto_refresher()
        except BaseException:
            await mstoken.stop_auto_refresher()
            raise

    _app.router.lifespan_context = _lifespan_with_mstoken_refresher


    # 阶段1-③: 启动即打印鉴权状态并触发 token 文件初始化 (不打印 token 值)
    _console_auth.startup_banner()
    if host not in ("127.0.0.1", "localhost") and not _console_auth.auth_enabled():
        print("!! 高危: 服务绑定 %s 且鉴权已关闭 (DY_CONSOLE_AUTH=0), "
              "reveal 明文凭据 / 插件安装等全部 API 将对外网裸奔 !!" % host)
    uvicorn.run("console.api:app", host=host, port=port, reload=False)
