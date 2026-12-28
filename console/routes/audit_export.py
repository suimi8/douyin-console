"""健康检查、功能目录、审计日志与数据表导出路由（从 console.api 抽出）。"""
from __future__ import annotations

import csv
import io
from pathlib import Path
import time
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse

router = APIRouter()

_LOOPBACK_CLIENTS = ("127.0.0.1", "::1", "localhost", "testclient", "")


def _h():
    """Run-time host module lookup so monkeypatch on console.api stays effective."""
    from .. import api as _api
    return _api


def _notify(owner_id, level, category, title, message, payload=None, dedup_key=""):
    try:
        from console import notify_hub
        fn = getattr(notify_hub, "safe_emit", None)
        if fn:
            fn(owner_id or "", level, category, title, message, payload=payload, dedup_key=dedup_key)
        else:
            notify_hub.emit_notification(owner_id or "", level, category, title, message, payload=payload, dispatch_webhooks=False)
    except Exception:
        pass

__all__ = [
    "healthz",
    "health",
    "features",
    "get_audit_logs_api",
    "get_audit_stats_api",
    "export_audit_csv_api",
    "_EXPORT_TABLES",
    "_XLSX_MAX_ROWS",
    "_xlsx_cell",
    "export_data",
]

# ---------------- health / features ----------------


def _probe_db(s: Any) -> bool:
    try:
        if s is None:
            return False
        return bool(s.query_one("SELECT 1 AS ok"))
    except Exception:                                       # noqa: BLE001
        return False


def _should_redact_health(request: Optional[Request]) -> bool:
    if request is None:
        return False
    client = getattr(request, "client", None)
    client_host = (getattr(client, "host", "") or "").strip().lower()
    headers = getattr(request, "headers", None) or {}
    hops: List[str] = []
    for hdr in ("cf-connecting-ip", "x-real-ip", "x-forwarded-for", "forwarded"):
        raw_hdr = headers.get(hdr) or ""
        for part in str(raw_hdr).split(","):
            token = part.strip().lower()
            if token:
                hops.append(token)
    if client_host in _LOOPBACK_CLIENTS and all(h in _LOOPBACK_CLIENTS for h in hops):
        return False
    from ..auth import get_current_user
    user = getattr(getattr(request, "state", None), "user", None)
    if not isinstance(user, dict):
        user = get_current_user()
    return not (isinstance(user, dict) and user.get("role") == "admin")


@router.get("/healthz")
def healthz():
    db_ok = False
    try:
        db_ok = _probe_db(_h()._store())
    except Exception:                                       # noqa: BLE001
        db_ok = False
    body = {
        "ok": db_ok,
        "status": "ok" if db_ok else "degraded",
        "version": _h().app.version,
    }
    return body if db_ok else JSONResponse(body, status_code=503)

@router.get("/api/health")
def health(request: Request = None):
    s = None
    db_ok = False
    try:
        s = _h()._store()
        db_ok = _probe_db(s)
    except Exception:                                       # noqa: BLE001
        db_ok = False
    try:
        accts = _h().store().list()
    except Exception:                                       # noqa: BLE001
        accts = []
    runtime: Dict[str, Any] = {}
    try:
        from .. import live_thumb as _thumb
        feeds = _thumb.all_feeds()
        runtime["thumb_total"] = len(feeds)
        runtime["thumb_running"] = len(
            [f for f in feeds if f.status().get("running")])
    except Exception:                                       # noqa: BLE001
        pass
    try:
        from .. import im_ws as _imws
        runtime["im_ws_running"] = len(_imws.all_ws_clients() or [])
    except Exception:                                       # noqa: BLE001
        runtime["im_ws_running"] = None
    raw_path = str(getattr(s, "path", "") or "")
    try:
        disk_bytes = s.disk_bytes() if s is not None else 0
    except Exception:                                       # noqa: BLE001
        disk_bytes = 0
    try:
        settings_rev = _h()._settings().revision
    except Exception:                                       # noqa: BLE001
        settings_rev = 0
    redact = _should_redact_health(request)
    db_path = Path(raw_path).name if (redact and raw_path) else raw_path
    body: Dict[str, Any] = {
        "ok": db_ok,
        "version": _h().app.version,
        "accounts": 0 if redact else len(accts),
        "features": _h().feat.summary(),
        "db": {"path": db_path, "disk_bytes": disk_bytes},
        "settings_revision": settings_rev,
        "runtime": runtime,
    }
    return body if db_ok else JSONResponse(body, status_code=503)


@router.get("/api/features")
def features() -> Dict[str, Any]:
    return {
        "categories": _h().feat.by_category(),
        "summary": _h().feat.summary(),
        "known_webcast_paths": [
            {"key": k, "path": p, "desc": d} for k, p, d in _h().feat.KNOWN_WEBCAST_PATHS
        ],
        "probe_targets": [
            {"key": k, "path": p, "desc": d} for k, p, d in _h().feat.PROBE_TARGETS
        ],
    }



# ================================================================
# 会员等级与审计日志专属 API 路由
# ================================================================
@router.get("/api/audit/logs")
def get_audit_logs_api(
    target_user_id: Optional[str] = None,
    action_group: Optional[str] = None,
    status: Optional[str] = None,
    keyword: Optional[str] = None,
    start_time: Optional[float] = None,
    end_time: Optional[float] = None,
    page: int = 1,
    page_size: int = 50,
    request: Request = None,
) -> Dict[str, Any]:
    """查询操作审计日志。
    权限隔离:
    - 系统管理员: 可看全平台所有租户日志，可自由指定 target_user_id;
    - 普通会员: 强制锁定只能看自身 user_id 的操作日志。
    """
    from ..audit_log import query_audit_logs
    u = _h()._current_user(request)
    limit = max(1, min(page_size, 200))
    offset = (max(1, page) - 1) * limit
    logs, total = query_audit_logs(
        current_user=u,
        target_user_id=target_user_id,
        action_group=action_group,
        status=status,
        keyword=keyword,
        start_time=start_time,
        end_time=end_time,
        limit=limit,
        offset=offset,
    )
    return {
        "ok": True,
        "logs": logs,
        "total": total,
        "page": page,
        "page_size": page_size,
    }


@router.get("/api/audit/stats")
def get_audit_stats_api(request: Request) -> Dict[str, Any]:
    """获取操作审计统计指标 (管理员查全平台，普通用户查自身)。"""
    from ..audit_log import get_audit_stats
    u = _h()._current_user(request)
    stats = get_audit_stats(current_user=u)
    return {"ok": True, "stats": stats}


@router.get("/api/audit/export")
def export_audit_csv_api(
    target_user_id: Optional[str] = None,
    action_group: Optional[str] = None,
    status: Optional[str] = None,
    request: Request = None,
):
    """导出操作审计日志 CSV 文件。"""
    from fastapi.responses import Response
    from ..audit_log import export_audit_logs_csv
    u = _h()._current_user(request)
    csv_text = export_audit_logs_csv(
        current_user=u,
        target_user_id=target_user_id,
        action_group=action_group,
        status=status,
    )
    filename = f"audit_logs_{time.strftime('%Y%m%d_%H%M%S')}.csv"
    _notify(
        str((u or {}).get("id") or ""), "info", "account_system",
        "审计日志导出完成",
        f"已导出审计日志 CSV 文件 {filename}",
        payload={"filename": filename, "action_group": action_group, "status": status, "bytes": len(csv_text.encode("utf-8"))},
    )
    return Response(
        content=csv_text.encode("utf-8"),
        media_type="text/csv",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"'
        }
    )




_EXPORT_TABLES = {
    "rooms": "room_samples",
    "danmaku": "danmaku",
    "gifts": "gift_events",
    "im": "im_messages",
    "analytics": "room_1m",
}

_XLSX_MAX_ROWS = 50000  # xlsx 全量写内存, 上限 5 万行防内存爆, 超限只取前 5 万


def _xlsx_cell(v: Any) -> Any:
    """单元格值归一: None→空串, 数值原样, 其余转 str (openpyxl 不收未知类型)。"""
    if v is None:
        return ""
    if isinstance(v, bool):
        return int(v)
    if isinstance(v, (int, float)):
        return v
    return str(v)


@router.get("/api/export/{kind}.{fmt}")
def export_data(kind: str, fmt: str = "csv", room_id: str = "", account_id: str = "",
                limit: int = 5000) -> StreamingResponse:
    """导出 CSV（UTF-8 BOM, Excel 直接打开）或 XLSX（openpyxl 生成）。

    只读；kind ∈ rooms/danmaku/gifts/im/analytics, fmt ∈ csv|xlsx。
    超限只取前 limit 行 (xlsx 硬上限 50000)。
    """
    _h()._require_feature("export_csv")
    table = _EXPORT_TABLES.get(kind)
    if not table:
        raise HTTPException(status_code=404, detail="未知导出类型: %s" % kind)
    fmt = (fmt or "csv").lower()
    if fmt not in ("csv", "xlsx"):
        raise HTTPException(status_code=404, detail="未知导出格式: %s" % fmt)
    where: List[str] = []
    args: List[Any] = []
    if room_id and table != "im_messages":
        where.append("room_id=?")
        args.append(room_id)
    if account_id and table == "im_messages":
        where.append("account_id=?")
        args.append(account_id)
    sql = "SELECT * FROM %s" % table
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " LIMIT ?"
    args.append(max(1, min(int(limit), _XLSX_MAX_ROWS)))
    rows = _h()._store().query(sql, tuple(args))
    fields = list(rows[0].keys()) if rows else ["empty"]
    filename = "%s.%s" % (kind, fmt)
    if fmt == "csv":
        buf = io.StringIO()
        buf.write("\ufeff")
        w = csv.DictWriter(buf, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow(r)
        data = buf.getvalue()
        return StreamingResponse(
            iter([data]), media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="%s"' % filename})
    # xlsx: write_only 模式逐行写, 不整表驻留
    try:
        from openpyxl import Workbook
    except ImportError:
        raise HTTPException(status_code=503,
                            detail="服务器未安装 openpyxl, 无法导出 xlsx")
    wb = Workbook(write_only=True)
    ws = wb.create_sheet(kind[:31])
    ws.append(fields)
    for r in rows:
        ws.append([_xlsx_cell(r.get(f)) for f in fields])
    bio = io.BytesIO()
    wb.save(bio)
    bio.seek(0)
    return StreamingResponse(
        iter([bio.getvalue()]),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="%s"' % filename})

