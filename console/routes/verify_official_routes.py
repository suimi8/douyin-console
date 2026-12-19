"""官方验证页与滑块验证路由（从 console.api 抽出）。"""
from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse

router = APIRouter()


def _h():
    """Run-time host module lookup so monkeypatch on console.api stays effective."""
    from .. import api as _api
    return _api

__all__ = [
    "verify_official_page_html",
    "verify_official_ucall_api",
    "verify_official_complete_api",
    "verify_official_cancel_api",
    "verify_official_asset",
    "_require_slider_user",
    "_assert_slider_session_owner",
    "verify_slider_start",
    "verify_slider_poll",
    "verify_slider_complete",
]

# ---------------------------------------------------------------------------
# 官方验证页与代理路由（挂在主服务端口，无跨域/无独立端口防火墙问题）
# ---------------------------------------------------------------------------
@router.get("/verify-official", include_in_schema=False)
@router.get("/verify-official/", include_in_schema=False)
async def verify_official_page_html(request: Request) -> Any:
    token = request.query_params.get("token") or ""
    from .. import verify_official as vo
    ov = vo.get_by_token(token)
    if not ov or not ov.host:
        return HTMLResponse(
            "<!doctype html><html><head><meta charset='utf-8'></head>"
            "<body style='font-family:sans-serif;padding:40px;text-align:center'>"
            "<h2>验证会话不存在或已过期</h2><p>请返回控制台重新点击「官方验证」。</p>"
            "</body></html>", status_code=403)
    from .. import second_verify as sv
    html = sv.render_page(ov.host.boot, token)
    return HTMLResponse(
        html,
        headers={
            "Cache-Control": "no-cache, no-store, must-revalidate",
            "Pragma": "no-cache",
            "Expires": "0",
        },
    )


@router.post("/__ucall", include_in_schema=False)
@router.post("/verify-official/__ucall", include_in_schema=False)
async def verify_official_ucall_api(request: Request) -> Any:
    token = request.query_params.get("token") or ""
    from .. import verify_official as vo
    ov = vo.get_by_token(token)
    if not ov or not ov.host:
        return JSONResponse({"error": "验证会话不存在或已过期"}, status_code=403)
    try:
        payload = await request.json()
    except Exception:
        payload = {}
    try:
        res = ov.host.proxy(payload)
        return JSONResponse(res)
    except Exception as exc:
        return JSONResponse({"error": f"{type(exc).__name__}: {str(exc)[:200]}"})


@router.post("/__complete", include_in_schema=False)
@router.post("/verify-official/__complete", include_in_schema=False)
async def verify_official_complete_api(request: Request) -> Any:
    token = request.query_params.get("token") or ""
    from .. import verify_official as vo
    ov = vo.get_by_token(token)
    if not ov or not ov.host:
        return JSONResponse({"error": "验证会话不存在或已过期"}, status_code=403)
    try:
        payload = await request.json()
    except Exception:
        payload = {}
    ov.host.finish(payload.get("result") or {})
    return JSONResponse({"ok": True})


@router.post("/__cancel", include_in_schema=False)
@router.post("/verify-official/__cancel", include_in_schema=False)
async def verify_official_cancel_api(request: Request) -> Any:
    token = request.query_params.get("token") or ""
    from .. import verify_official as vo
    ov = vo.get_by_token(token)
    if not ov or not ov.host:
        return JSONResponse({"error": "验证会话不存在或已过期"}, status_code=403)
    ov.host.cancel("用户关闭了安全验证")
    return JSONResponse({"ok": True})


@router.get("/verify-official/assets/{name:path}", include_in_schema=False)
async def verify_official_asset(name: str) -> Any:
    # SEC-13: 对 URL 编码与相对路径规范化校验，杜绝静态资源目录穿越
    from ..second_verify import ASSET_DIR
    import urllib.parse
    decoded_name = urllib.parse.unquote(name)
    base_dir = ASSET_DIR.resolve()
    target = (base_dir / decoded_name).resolve()
    try:
        target.relative_to(base_dir)
    except ValueError:
        raise HTTPException(status_code=403, detail="非法资源路径")
    if not target.is_file():
        raise HTTPException(status_code=404, detail="Asset not found")
    ctype = "application/javascript" if target.name.endswith(".js") else "application/octet-stream"
    return FileResponse(target, media_type=ctype)


def _require_slider_user(request: Request) -> Dict[str, Any]:
    """CRIT-02: 滑块验证 API 强制登录校验，严禁匿名调用。"""
    u = _h()._current_user(request)
    uid = str((u or {}).get("id") or "").strip()
    role = str((u or {}).get("role") or "").strip().lower()
    if not uid or role == "anonymous":
        raise HTTPException(status_code=401, detail="需要登录")
    return u


def _assert_slider_session_owner(sess: Any, u: Dict[str, Any]) -> None:
    """CRIT-02: 仅允许会话创建者或管理员查询/提交滑块验证会话。"""
    if (u or {}).get("role") == "admin":
        return
    uid = str((u or {}).get("id") or "").strip()
    sess_owner = str(getattr(sess, "owner_id", "") or "").strip()
    if not uid or not sess_owner or sess_owner != uid:
        raise HTTPException(status_code=403, detail="无权访问其他用户的验证会话")


@router.post("/api/verify/slider/start")
async def verify_slider_start(request: Request, body: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    u = _require_slider_user(request)
    uid = str(u["id"]).strip()
    is_admin = (u.get("role") == "admin")
    body = body or {}
    account_id = str(body.get("account_id") or "").strip()
    scene = str(body.get("scene") or "search")
    if account_id:
        acct = _h()._verify_account_owner(account_id, request)
        account_id = acct.account_id
    else:
        acct = _h().store().default(owner_id=uid, is_admin=is_admin)
        account_id = acct.account_id if acct is not None else ""
    from .. import verify_official as vo
    sess = vo.SliderVerifySession(
        account_id=account_id,
        scene=scene,
        owner_id=uid,
        is_admin=is_admin,
    )
    sess.start()
    token = sess.session_token
    public_url = f"/verify-official/?token={token}"
    return {
        "ok": True,
        "token": token,
        "url": public_url,
        "account_id": sess.account_id,
    }


@router.get("/api/verify/slider/poll")
async def verify_slider_poll(request: Request, token: str = "") -> Dict[str, Any]:
    u = _require_slider_user(request)
    if not token:
        raise HTTPException(status_code=400, detail="token 必填")
    from .. import verify_official as vo
    sess = vo.get_by_token(token)
    if not sess:
        raise HTTPException(status_code=404, detail="验证会话不存在或已过期")
    _assert_slider_session_owner(sess, u)
    return {"ok": True, **sess.poll()}


@router.post("/api/verify/slider/complete")
async def verify_slider_complete(request: Request, body: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    u = _require_slider_user(request)
    body = body or {}
    token = str(body.get("token") or "")
    if not token:
        raise HTTPException(status_code=400, detail="token 必填")
    from .. import verify_official as vo
    sess = vo.get_by_token(token)
    if not sess:
        raise HTTPException(status_code=404, detail="验证会话不存在或已过期")
    _assert_slider_session_owner(sess, u)
    sess.finish(body.get("result") or {"fp": body.get("fp")})
    return {"ok": True, "fp": sess.fp, "status": sess.status}

