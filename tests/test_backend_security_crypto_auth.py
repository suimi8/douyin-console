# -*- coding: utf-8 -*-
"""后端安全、纯 ASGI 加密中间件、鉴权边界、CSP 与 SSRF 重定向回归测试。"""
from __future__ import annotations

import asyncio
import base64
import json
import secrets
import time
from types import SimpleNamespace
from typing import Any, Dict, List
from unittest import mock

import httpx
import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, PlainTextResponse, Response, StreamingResponse
from fastapi.testclient import TestClient
from starlette.middleware.base import BaseHTTPMiddleware

from console import api as apimod
from console import api_crypto as crypto_mod
from console import auth as auth_mod
from console import media_library as ml_mod
from console.routes import ai_proxies as aip_mod


def _rsa_encrypt_key(mgr: crypto_mod.ApiCryptoManager, aes_key: bytes) -> str:
    pub = serialization.load_der_public_key(base64.b64decode(mgr.public_key_spki_b64))
    enc = pub.encrypt(
        aes_key,
        padding.OAEP(
            mgf=padding.MGF1(algorithm=hashes.SHA256()),
            algorithm=hashes.SHA256(),
            label=None,
        ),
    )
    return base64.b64encode(enc).decode("ascii")


def _make_v2_envelope(
    mgr: crypto_mod.ApiCryptoManager,
    method: str,
    path: str,
    body_obj: Dict[str, Any],
    *,
    ts: float | None = None,
) -> tuple[Dict[str, Any], bytes]:
    aes_key = secrets.token_bytes(32)
    iv = secrets.token_bytes(12)
    t_val = time.time() if ts is None else ts
    aad = f"{method.upper()}:{path}:{int(t_val)}".encode("utf-8")
    ct = AESGCM(aes_key).encrypt(iv, json.dumps(body_obj).encode("utf-8"), aad)
    return (
        {
            "_enc": True,
            "v": 2,
            "k": _rsa_encrypt_key(mgr, aes_key),
            "iv": base64.b64encode(iv).decode("ascii"),
            "d": base64.b64encode(ct).decode("ascii"),
            "t": t_val,
        },
        aes_key,
    )


# ===================================================================== 1. Pure ASGI ApiCryptoMiddleware
def test_api_crypto_middleware_is_pure_asgi():
    assert not issubclass(crypto_mod.ApiCryptoMiddleware, BaseHTTPMiddleware)


def test_api_crypto_key_mismatch_returns_header_and_code(tmp_path):
    mgr_server = crypto_mod.ApiCryptoManager(key_dir=tmp_path / "server")
    mgr_stale = crypto_mod.ApiCryptoManager(key_dir=tmp_path / "stale")

    app = FastAPI()
    app.add_middleware(crypto_mod.ApiCryptoMiddleware, manager=mgr_server)

    @app.get("/api/ping")
    async def ping():
        return {"ok": True}

    @app.post("/api/echo")
    async def echo(body: Dict[str, Any]):
        return {"echo": body}

    client = TestClient(app)

    # 1) Header X-Enc-Key encrypted with stale RSA key
    stale_hdr = _rsa_encrypt_key(mgr_stale, secrets.token_bytes(32))
    r1 = client.get("/api/ping", headers={"X-Enc-Key": stale_hdr})
    assert r1.status_code == 400
    assert r1.headers.get("x-crypto-key-error") == "1"
    assert r1.json().get("code") == "CRYPTO_KEY_MISMATCH"

    # 2) Body envelope encrypted with stale RSA key
    env, _ = _make_v2_envelope(mgr_stale, "POST", "/api/echo", {"hello": 1})
    r2 = client.post("/api/echo", json=env)
    assert r2.status_code == 400
    assert r2.headers.get("x-crypto-key-error") == "1"
    assert r2.json().get("code") == "CRYPTO_KEY_MISMATCH"


def test_api_crypto_v2_roundtrip_and_non_json_passthrough(tmp_path):
    mgr = crypto_mod.ApiCryptoManager(key_dir=tmp_path)
    app = FastAPI()
    app.add_middleware(crypto_mod.ApiCryptoMiddleware, manager=mgr)

    @app.post("/api/echo")
    async def echo(request: Request):
        data = await request.json()
        return {"got": data}

    @app.get("/api/sse")
    async def sse():
        async def _gen():
            yield b"data: chunk1\n\n"
            yield b"data: chunk2\n\n"

        return StreamingResponse(_gen(), media_type="text/event-stream")

    @app.get("/api/bin")
    async def binary():
        return Response(content=b"\x00\x01\x02video", media_type="video/mp4")

    @app.get("/api/csv")
    async def csv_dl():
        return PlainTextResponse("a,b\n1,2\n", media_type="text/csv")

    @app.get("/api/empty")
    async def empty_204():
        return Response(status_code=204)

    @app.get("/api/huge")
    async def huge_json():
        # > 10MB JSON payload must bypass buffering & encryption
        payload = {"pad": "x" * (10 * 1024 * 1024 + 128)}
        return JSONResponse(payload)

    client = TestClient(app)

    # v2 encrypted POST -> encrypted JSON response
    env, aes_key = _make_v2_envelope(mgr, "POST", "/api/echo", {"msg": "ok"})
    r_ok = client.post("/api/echo", json=env)
    assert r_ok.status_code == 200
    assert r_ok.headers.get("x-encrypted-response") == "1"
    d = r_ok.json()
    plain = json.loads(
        AESGCM(aes_key).decrypt(base64.b64decode(d["iv"]), base64.b64decode(d["d"]), None)
    )
    assert plain == {"got": {"msg": "ok"}}

    # Non-JSON responses bypass encryption even with X-Enc-Key header
    hdr = {"X-Enc-Key": _rsa_encrypt_key(mgr, secrets.token_bytes(32))}
    r_sse = client.get("/api/sse", headers=hdr)
    assert r_sse.status_code == 200
    assert "x-encrypted-response" not in r_sse.headers
    assert b"chunk1" in r_sse.content and b"chunk2" in r_sse.content

    r_bin = client.get("/api/bin", headers=hdr)
    assert r_bin.status_code == 200
    assert "x-encrypted-response" not in r_bin.headers
    assert r_bin.content == b"\x00\x01\x02video"

    r_csv = client.get("/api/csv", headers=hdr)
    assert r_csv.status_code == 200
    assert "x-encrypted-response" not in r_csv.headers
    assert r_csv.text == "a,b\n1,2\n"

    r_204 = client.get("/api/empty", headers=hdr)
    assert r_204.status_code == 204
    assert "x-encrypted-response" not in r_204.headers

    r_huge = client.get("/api/huge", headers=hdr)
    assert r_huge.status_code == 200
    assert "x-encrypted-response" not in r_huge.headers
    assert len(r_huge.json()["pad"]) > 10 * 1024 * 1024


def test_api_crypto_offloads_rsa_to_thread(tmp_path, monkeypatch):
    mgr = crypto_mod.ApiCryptoManager(key_dir=tmp_path)
    app = FastAPI()
    app.add_middleware(crypto_mod.ApiCryptoMiddleware, manager=mgr)

    @app.get("/api/ping")
    async def ping():
        return {"ok": True}

    calls: List[Any] = []
    real_to_thread = asyncio.to_thread

    async def _spy_to_thread(fn, *args, **kwargs):
        calls.append(fn)
        return await real_to_thread(fn, *args, **kwargs)

    monkeypatch.setattr(crypto_mod.asyncio, "to_thread", _spy_to_thread)
    client = TestClient(app)
    hdr = {"X-Enc-Key": _rsa_encrypt_key(mgr, secrets.token_bytes(32))}
    r = client.get("/api/ping", headers=hdr)
    assert r.status_code == 200
    assert any(getattr(fn, "__name__", "") == "decrypt_aes_key" for fn in calls)


# ===================================================================== 2. Middleware Order & Pre-Auth RSA DoS Defense
def test_middleware_order_token_auth_outside_api_crypto():
    order = [mw.cls for mw in apimod.app.user_middleware]
    i_sec = order.index(apimod.SecurityHeadersMiddleware)
    i_cors = order.index(apimod.CORSMiddleware)
    i_body = order.index(apimod.RequestBodyLimitMiddleware)
    i_auth = order.index(auth_mod.TokenAuthMiddleware)
    i_crypto = order.index(crypto_mod.ApiCryptoMiddleware)
    i_scope = order.index(apimod.TenantScopeMiddleware)
    assert i_sec < i_cors < i_body < i_auth < i_crypto < i_scope


def test_unauthenticated_protected_route_skips_rsa_decryption(monkeypatch):
    mgr = crypto_mod.get_crypto_manager()
    with mock.patch.object(mgr, "decrypt_aes_key", side_effect=AssertionError("RSA must not run pre-auth")):
        client = TestClient(apimod.app)
        r = client.post(
            "/api/accounts",
            headers={"X-Enc-Key": "invalid-base64-rsa"},
            json={"_enc": True, "k": "a", "iv": "b", "d": "c", "t": time.time()},
        )
        assert r.status_code == 401


# ===================================================================== 3. Auth Whitelist, Signed Media, LLM Admin & CSP
def test_internal_status_paths_removed_from_public_whitelist():
    for path in ("/api/collector/status", "/api/alerts/status", "/api/ai/stats"):
        assert not auth_mod._is_public_path(path, "GET")


def test_signed_media_url_auth_in_token_middleware(monkeypatch):
    seen: List[Any] = []

    async def downstream(scope, receive, send):
        seen.append((scope.get("state", {}).get("user"), auth_mod.current_user_var.get()))
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"IMG"})

    monkeypatch.setattr(
        ml_mod,
        "verify_media_access",
        lambda uid, aid, exp, sig: uid == "u_123" and aid == "ma_0123456789abcdef" and exp == 9999999999 and sig == "goodsig",
        raising=False,
    )
    mw = auth_mod.TokenAuthMiddleware(downstream)

    def _run(method: str, path: str, qs: str):
        msgs: List[dict] = []

        async def _go():
            async def send(m):
                msgs.append(m)

            async def recv():
                return {"type": "http.request", "body": b"", "more_body": False}

            scope = {
                "type": "http",
                "asgi": {"version": "3.0"},
                "method": method,
                "path": path,
                "query_string": qs.encode("ascii"),
                "headers": [(b"host", b"testserver")],
                "client": ("127.0.0.1", 12345),
                "server": ("testserver", 80),
                "scheme": "http",
                "state": {},
            }
            await mw(scope, recv, send)

        asyncio.run(_go())
        return msgs

    # Valid GET file
    m_ok = _run("GET", "/api/media_assets/ma_0123456789abcdef/file", "uid=u_123&exp=9999999999&sig=goodsig")
    assert m_ok[0]["status"] == 200
    assert seen[-1][0] == {"id": "u_123", "username": "u_123", "role": "user", "status": "active"}
    assert seen[-1][1] == seen[-1][0]

    # Valid HEAD poster
    m_head = _run("HEAD", "/api/media_assets/ma_0123456789abcdef/poster", "uid=u_123&exp=9999999999&sig=goodsig")
    assert m_head[0]["status"] == 200

    # Bad signature -> 401
    m_bad = _run("GET", "/api/media_assets/ma_0123456789abcdef/file", "uid=u_123&exp=9999999999&sig=badsig")
    assert m_bad[0]["status"] == 401

    # Disallowed method POST -> 401
    m_post = _run("POST", "/api/media_assets/ma_0123456789abcdef/file", "uid=u_123&exp=9999999999&sig=goodsig")
    assert m_post[0]["status"] == 401


def test_llm_chain_and_health_require_admin():
    for path in ("/api/llm/chain", "/api/llm/health"):
        ok, _err, code = auth_mod._verify_zero_trust_access(
            {"id": "u1", "username": "u1", "role": "user"}, "GET", path
        )
        assert ok is False
        assert code == "ADMIN_REQUIRED"

    req_user = SimpleNamespace(state=SimpleNamespace(user={"id": "u1", "username": "u1", "role": "user"}))
    with pytest.raises(HTTPException) as e1:
        apimod.llm_chain(req_user)
    assert e1.value.status_code == 403
    with pytest.raises(HTTPException) as e2:
        apimod.llm_health(req_user)
    assert e2.value.status_code == 403


def test_security_headers_csp_includes_douyin_and_bridge_frame_src():
    client = TestClient(apimod.app)
    r = client.get("/api/security/public_key")
    csp = r.headers.get("content-security-policy", "")
    assert "frame-src 'self' https://*.douyin.com https://*.bytedance.com https://*.snssdk.com https://*.zijieapi.com http://127.0.0.1:8017;" in csp


# ===================================================================== 4. DeepSeek proxy env gate, CDN redirect allowlist, proxy_check host_ip
def test_ensure_default_deepseek_proxy_requires_explicit_env(monkeypatch):
    monkeypatch.delenv("DY_LOCAL_DEEPSEEK_PROXY_URL", raising=False)
    monkeypatch.delenv("DY_LOCAL_DEEPSEEK_PROXY_KEY", raising=False)

    added_providers: List[Any] = []
    added_creds: List[Any] = []

    class _Reg:
        def get_provider(self, pid):
            return None

        async def add_provider(self, *a, **kw):
            added_providers.append((a, kw))

        def list_models(self, pid, with_stats=False):
            return []

        async def add_model(self, *a, **kw):
            pass

        def list_credentials(self, pid):
            return []

        async def add_credential(self, *a, **kw):
            added_creds.append((a, kw))

    asyncio.run(apimod._ensure_default_deepseek_proxy(_Reg()))
    assert added_providers == []
    assert added_creds == []

    monkeypatch.setenv("DY_LOCAL_DEEPSEEK_PROXY_URL", "http://127.0.0.1:9999/v1")
    monkeypatch.setenv("DY_LOCAL_DEEPSEEK_PROXY_KEY", "env-provided-test-key")
    asyncio.run(apimod._ensure_default_deepseek_proxy(_Reg()))
    assert len(added_providers) == 1
    assert added_providers[0][0][1] == "http://127.0.0.1:9999/v1"
    assert len(added_creds) == 1
    assert added_creds[0][0][1] == "env-provided-test-key"


def test_stream_with_ssrf_guard_enforces_allowed_domains_on_redirect(monkeypatch):
    monkeypatch.setattr("console.plugin_host._host_permissions_ok", lambda u: (True, ""))

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "v3.douyinvod.com":
            return httpx.Response(302, headers={"location": "https://evil.example.com/steal.mp4"})
        return httpx.Response(200, content=b"EVIL")

    async def _run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
            await apimod._stream_with_ssrf_guard(
                c,
                "https://v3.douyinvod.com/video.mp4",
                {},
                allowed_domains=apimod._DOUYIN_CDN_DOMAINS,
            )

    with pytest.raises(HTTPException) as exc:
        asyncio.run(_run())
    assert exc.value.status_code == 400
    assert "CDN" in str(exc.value.detail)


def test_ai_proxies_fetch_blocks_redirect_to_private_ip():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "93.184.216.34":
            return httpx.Response(302, headers={"location": "http://169.254.169.254/latest/meta-data/"})
        return httpx.Response(200, content=b"LEAK")

    async def _run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=False) as c:
            await aip_mod._check_fetch_redirects("https://93.184.216.34/start", client=c)

    with pytest.raises(HTTPException) as exc:
        asyncio.run(_run())
    assert exc.value.status_code == 403
    assert "SSRF" in str(exc.value.detail)
