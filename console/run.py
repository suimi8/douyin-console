"""启动入口: python -m console.run  (默认 127.0.0.1:8848)

前端(React/Vite)开发时可把 /api 代理到本端口。
"""
import argparse
import contextlib
import os
import sys

if not __package__:
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8848


def _port(value):
    port = int(value)
    if not 1 <= port <= 65535:
        raise argparse.ArgumentTypeError("port must be in 1..65535")
    return port


def add_bind_arguments(parser):
    """显式参数优先；兼容平台 PORT 和 Docker 的 DY_CONSOLE_HOST/PORT。"""
    platform_port = os.environ.get("PORT")
    host = os.environ.get("DY_CONSOLE_HOST") or ("0.0.0.0" if platform_port else DEFAULT_HOST)
    port = platform_port or os.environ.get("DY_CONSOLE_PORT") or DEFAULT_PORT
    parser.add_argument("--host", default=host)
    parser.add_argument("--port", type=_port, default=port)


def prepare_app(host):
    """共享正式入口的日志、鉴权和 msToken 守护初始化；调用者须先持有单实例锁。"""
    # 鉴权启动检查和中间件从环境读绑定地址，必须与 CLI 的最终地址一致。
    if not host.strip():
        raise ValueError("host must not be empty")
    os.environ["DY_CONSOLE_HOST"] = host
    from console import auth as console_auth
    from console import logcfg

    logcfg.install_redact_filter()
    from console.api import app

    original_lifespan = app.router.lifespan_context
    if getattr(original_lifespan, "_console_prepared", False):
        console_auth.ensure_auth_off_bind_safety()
        return app

    @contextlib.asynccontextmanager
    async def lifespan_with_mstoken_refresher(application):
        from console import mstoken
        async with original_lifespan(application) as state:
            mstoken.start_auto_refresher()
            try:
                yield state
            finally:
                # 先于原 lifespan 关库停守护，审计尾巴不丢。
                await mstoken.stop_auto_refresher()

    console_auth.startup_banner()
    if host not in ("127.0.0.1", "localhost") and not console_auth.auth_enabled():
        print("!! 高危: 服务绑定 %s 且鉴权已关闭 (DY_CONSOLE_AUTH=0), "
              "reveal 明文凭据 / 插件安装等全部 API 将对外网裸奔 !!" % host)
    lifespan_with_mstoken_refresher._console_prepared = True
    app.router.lifespan_context = lifespan_with_mstoken_refresher
    return app


def main(argv=None):
    from console import singleton

    parser = argparse.ArgumentParser(description=__doc__)
    add_bind_arguments(parser)
    parser.add_argument("--desktop-instance", help=argparse.SUPPRESS)
    parser.add_argument("--debug", action="store_true")
    args = parser.parse_args(argv)

    # 必须在 import console.api / 恢复后台任务之前持锁。
    if args.desktop_instance is not None:
        host = DEFAULT_HOST  # 桌面端绝不继承平台或 Docker 的公网绑定
        lock = singleton.acquire_backend(args.port, args.desktop_instance)
    else:
        host = args.host
        lock = singleton.acquire(port=args.port)
    if not lock:
        print("无法获取启动锁（%s），锁文件: %s" % (lock.describe(), lock.path), flush=True)
        return 2
    with lock:
        import uvicorn

        app = prepare_app(host)
        # 热更新由 web_service 监督；不让 uvicorn 另起无锁的 worker。
        uvicorn.run(
            app,
            host=host,
            port=args.port,
            reload=False,
            workers=1,
            log_level="debug" if args.debug else "info",
            proxy_headers=args.desktop_instance is None,
            forwarded_allow_ips=os.environ.get("DY_FORWARDED_ALLOW_IPS", "127.0.0.1"),
            access_log=True,
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
