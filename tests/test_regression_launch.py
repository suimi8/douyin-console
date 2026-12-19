"""Launcher regression checks: temporary OS locks, synthetic apps, no HTTP listeners."""
import asyncio
import contextlib
import os
import subprocess
import sys
from functools import partial
from pathlib import Path
from types import SimpleNamespace

import pytest

import console
from console import run, singleton, web_service


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    for key in ("PORT", "DY_CONSOLE_HOST", "DY_CONSOLE_PORT", "DY_DISABLE_SINGLETON_LOCK"):
        monkeypatch.delenv(key, raising=False)
    path = tmp_path / "console" / "data" / "console.lock"
    monkeypatch.setattr(singleton, "DEFAULT_LOCK_PATH", path)
    monkeypatch.setattr(web_service, "ServiceController", partial(web_service.ServiceController, root=tmp_path))
    monkeypatch.setitem(sys.modules, "uvicorn", SimpleNamespace())
    monkeypatch.setitem(sys.modules, "console.api", SimpleNamespace())
    return path


@pytest.mark.parametrize("env, argv, expected", [
    ({}, [], ("127.0.0.1", 8848)),
    ({"PORT": "9009", "DY_CONSOLE_PORT": "1635"}, [], ("0.0.0.0", 9009)),
    ({"DY_CONSOLE_HOST": "0.0.0.0", "DY_CONSOLE_PORT": "1635"}, [], ("0.0.0.0", 1635)),
    ({"DY_CONSOLE_PORT": "8181"}, [], ("127.0.0.1", 8181)),
    ({"PORT": "9009"}, ["--host", "localhost", "--port", "8001"], ("localhost", 8001)),
])
def test_same_bind_and_prepared_app(monkeypatch, isolated, env, argv, expected):
    assert web_service.ServiceController().port == 8848
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    app = object()
    calls = []

    def prepare(host):
        assert singleton.locked_holder(isolated)["port"] == expected[1]
        calls.append(host)
        return app

    def fake_run(received, **kwargs):
        assert received is app and not kwargs["reload"] and kwargs["workers"] == 1
        assert (kwargs["host"], kwargs["port"]) == expected

    monkeypatch.setattr(run, "prepare_app", prepare)
    monkeypatch.setattr(sys.modules["uvicorn"], "run", fake_run, raising=False)
    assert run.main(argv) == 0
    assert singleton.locked_holder(isolated) is None
    monkeypatch.setenv("DY_CONSOLE_RELOAD", "0")

    def config(received, host, port, **kwargs):
        assert received is app and (host, port) == expected

    uvicorn = sys.modules["uvicorn"]
    uvicorn.Config = config
    uvicorn.Server = lambda cfg: SimpleNamespace(run=lambda: None, started=True)
    assert web_service.main(["serve", *argv]) == 0
    assert calls == [expected[0], expected[0]]
    assert singleton.locked_holder(isolated) is None
    assert not web_service.ServiceController().state_path.exists()


def test_other_process_reenters_as_backend_not_supervisor(isolated):
    # Exercise api.lifespan's PID check in a distinct interpreter, not a real app.
    program = """
import os, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from console import singleton
singleton.DEFAULT_LOCK_PATH = Path(sys.argv[2])
with singleton.acquire_backend(8848, 'test-launch') as child:
    assert child.ok and child.pid == os.getpid()
    reentry = singleton.acquire()
    assert not reentry and reentry.pid == os.getpid()
    assert not singleton.acquire_backend(8848, 'test-launch')
    assert not singleton.acquire(port=9900)
"""
    with singleton.acquire(port=8848, launch_id="test-launch") as parent:
        assert parent
        subprocess.run([sys.executable, "-I", "-B", "-c", program,
                        str(Path(__file__).resolve().parents[1]), str(isolated)], check=True)
        assert singleton.locked_holder(isolated) == parent.holder
        assert not singleton.acquire(port=8849)
    assert not singleton.acquire_backend(8848, "test-launch")  # stale metadata


def test_orphan_still_blocks_new_instance(isolated):
    with singleton.acquire(port=8848, launch_id="test-launch") as parent:
        assert not singleton.acquire_backend(8848, "not-this-launch")
        assert not singleton.acquire_backend(8849, "test-launch")
        with singleton.acquire_backend(8848, "test-launch") as child:
            assert child
            parent.release()
            assert not singleton.acquire(port=8849)
            assert web_service.inspect_lock(isolated)["holder"] == child.holder
    with singleton.acquire(port=8849) as next_instance:
        assert next_instance
        assert not singleton.acquire_backend(8849, "test-launch")


def test_supervisor_and_worker(monkeypatch, isolated):
    monkeypatch.setenv("DY_CONSOLE_RELOAD", "1")
    monkeypatch.setenv("DY_DISABLE_SINGLETON_LOCK", "1")
    launches = []

    def fake_popen(command, **kwargs):
        assert "DY_DISABLE_SINGLETON_LOCK" not in kwargs["env"]
        launches.append(command[command.index("worker"):])
        return SimpleNamespace(poll=lambda: 0)

    def fake_http(host, port, instance, stop_path):
        assert singleton.locked_holder(singleton.backend_path(isolated))["port"] == port
        assert run.main([]) == 2
        assert web_service.worker(host, port, instance) == 2
        return 0

    def supervise(control, host, port, instance, finished):
        worker = web_service._Worker(control, host, port, instance)
        worker.start()
        worker.stop()
        for _ in range(2):
            assert web_service.main(launches[0]) == 0
            assert not singleton.acquire(port=port)  # no gap between workers
        return 0

    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    monkeypatch.setattr(web_service, "_serve_http", fake_http)
    monkeypatch.setattr(web_service, "_supervise", supervise)
    assert web_service.main(["serve"]) == 0
    assert web_service.main(launches[0]) == 2
    assert not web_service.inspect_lock(isolated)["locked"]


def test_desktop_loopback_and_startup_failure(monkeypatch, isolated, tmp_path):
    monkeypatch.setitem(sys.modules, "webview", None)
    from console import desktop

    monkeypatch.setattr(desktop, "_LOCK_FILE", isolated)
    monkeypatch.setattr(desktop.tempfile, "tempdir", str(tmp_path))
    monkeypatch.setattr(desktop, "free_port", lambda: 42345)
    monkeypatch.setenv("PORT", "1635")
    monkeypatch.setenv("DY_CONSOLE_HOST", "0.0.0.0")
    monkeypatch.setenv("DY_DISABLE_SINGLETON_LOCK", "1")
    calls = []

    def fake_popen(command, **kwargs):
        assert "DY_DISABLE_SINGLETON_LOCK" not in kwargs["env"]
        assert command[1:3] == ["-m", "console.run"]
        assert run.main(command[3:]) == 0
        raise OSError("synthetic startup error")

    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    monkeypatch.setattr(run, "prepare_app", lambda host: object())
    sys.modules["uvicorn"].run = lambda app, **kwargs: calls.append(kwargs)
    for argv, port in [([], 42345), (["--port", "23000"], 23000)]:
        with pytest.raises(OSError, match="synthetic startup error"):
            desktop.main(["--no-restart", *argv])
        assert calls[-1]["host"] == "127.0.0.1" and calls[-1]["port"] == port
        assert not calls[-1]["proxy_headers"] and calls[-1]["access_log"]
        assert not web_service.inspect_lock(isolated)["locked"]
    assert run.main(["--desktop-instance", "stale"]) == 2


def test_desktop_checks_actual_locks(monkeypatch, isolated, tmp_path):
    monkeypatch.setitem(sys.modules, "webview", None)
    from console import desktop

    monkeypatch.setattr(desktop, "_LOCK_FILE", isolated)
    monkeypatch.setattr(desktop.tempfile, "tempdir", str(tmp_path))
    monkeypatch.setattr(desktop, "wait_health", lambda *args: True)
    monkeypatch.setattr(desktop, "_kill_tree", lambda *a, **kw: pytest.fail("unexpected process action"))
    monkeypatch.setattr(desktop, "_our_backend_ports", lambda: pytest.fail("unexpected history scan"))
    with singleton.acquire(port=45678, launch_id="desktop-test") as parent:
        monkeypatch.setattr(desktop, "_LOCK_HANDLE", parent)
        backend = desktop.Backend(45678)
        backend.proc = SimpleNamespace(poll=lambda: None)
        assert not backend.wait()  # an unrelated HTTP 200 isn't our child
        with singleton.acquire_backend(45678, "desktop-test") as child:
            assert child and backend.wait()
    assert desktop.stop_existing()["actions"] == []  # stale metadata only


def test_prepare_once_even_on_exception(monkeypatch):
    events = []

    @contextlib.asynccontextmanager
    async def original(app):
        events.append("startup")
        try:
            yield {"synthetic": True}
        finally:
            events.append("shutdown")

    async def stop():
        events.append("stop")

    app = SimpleNamespace(router=SimpleNamespace(lifespan_context=original))
    sys.modules["console.api"].app = app
    monkeypatch.setenv("DY_CONSOLE_HOST", "0.0.0.0")

    def banner():
        assert os.environ["DY_CONSOLE_HOST"] == "localhost"
        events.append("auth")

    monkeypatch.setattr(console, "auth", SimpleNamespace(
        startup_banner=banner, ensure_auth_off_bind_safety=lambda: None), raising=False)
    monkeypatch.setattr(console, "logcfg", SimpleNamespace(install_redact_filter=lambda: None), raising=False)
    monkeypatch.setattr(console, "mstoken", SimpleNamespace(
        start_auto_refresher=lambda: events.append("start"), stop_auto_refresher=stop), raising=False)
    assert run.prepare_app("localhost") is run.prepare_app("localhost") is app

    async def exercise():
        async with app.router.lifespan_context(app) as state:
            assert state == {"synthetic": True}
            raise RuntimeError("synthetic failure")

    with pytest.raises(RuntimeError, match="synthetic failure"):
        asyncio.run(exercise())
    assert events == ["auth", "startup", "start", "stop", "shutdown"]
