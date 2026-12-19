# -*- coding: utf-8 -*-
"""轻量纯标准库 JSON-RPC 2.0 MCP Server（Agent-Native 多平台本地编排入口）。

支持方法：``initialize``、``notifications/initialized``、``ping``、``tools/list``、``tools/call``。
暴露 4 个确定性工具：
1. ``compile_manifest``（PAT scope: ``publish:plan``）
2. ``list_publish_jobs``（PAT scope: ``read:insights``）
3. ``get_attribution_funnel``（PAT scope: ``read:insights``）
4. ``seed_demo_sandbox``（PAT scope: ``doctor:run``）
"""
from __future__ import annotations

import json
import os
import sqlite3
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from . import demo_sandbox as demo_mod
from . import manifest_compiler as mc_mod
from . import user_auth as ua_mod
from .db_paths import console_db_path

MCP_PROTOCOL_VERSION = "2024-11-05"
SERVER_INFO = {"name": "local-creator-ops", "version": "1.0.0"}

TOOL_REQUIRED_SCOPES: Dict[str, str] = {
    "compile_manifest": "publish:plan",
    "list_publish_jobs": "read:insights",
    "get_attribution_funnel": "read:insights",
    "seed_demo_sandbox": "doctor:run",
}

MCP_TOOLS: List[Dict[str, Any]] = [
    {
        "name": "compile_manifest",
        "description": "将统一 Markdown 母稿或字段确定性编译为所选平台的合规则发布包，并返回门禁 errors 与 fix_hints 供自愈迭代。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "pat": {"type": "string", "description": "Scoped PAT（需含 publish:plan）"},
                "owner_id": {"type": "string", "description": "显式租户 ID（未提供 PAT 时必填）"},
                "title": {"type": "string"},
                "body": {"type": "string"},
                "tags": {"type": "array", "items": {"type": "string"}},
                "markdown_brief": {"type": "string"},
                "platforms": {"type": "array", "items": {"type": "string"}},
                "media_refs": {"type": "array", "items": {"type": "string"}},
                "cover_ref": {"type": "string"},
                "schedule_at": {"type": "string"},
                "publish_type": {"type": "string", "default": "video"},
            },
        },
    },
    {
        "name": "list_publish_jobs",
        "description": "按租户与可选单平台列出发布任务/发布记录（严格租户与单平台隔离）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "pat": {"type": "string", "description": "Scoped PAT（需含 read:insights）"},
                "owner_id": {"type": "string"},
                "platform": {"type": "string"},
                "status": {"type": "string"},
                "limit": {"type": "integer", "default": 50},
                "db_path": {"type": "string", "description": "可选数据库路径（如 demo_sandbox.db）"},
            },
        },
    },
    {
        "name": "get_attribution_funnel",
        "description": "按租户与可选单平台查询内容转化归因漏斗汇总与明细。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "pat": {"type": "string", "description": "Scoped PAT（需含 read:insights）"},
                "owner_id": {"type": "string"},
                "platform": {"type": "string"},
                "episode_id": {"type": "string"},
                "db_path": {"type": "string"},
            },
        },
    },
    {
        "name": "seed_demo_sandbox",
        "description": "在独立隔离 SQLite 路径播种 5 平台零账号演示沙箱库（绝不污染生产 console.db）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "pat": {"type": "string", "description": "Scoped PAT（需含 doctor:run）"},
                "owner_id": {"type": "string"},
                "db_path": {"type": "string"},
                "reset": {"type": "boolean", "default": False},
            },
        },
    },
]


def _resolve_tool_actor(
    tool_name: str,
    arguments: Dict[str, Any],
    *,
    default_pat: str = "",
    default_owner_id: str = "",
) -> Tuple[Optional[str], Optional[str]]:
    """校验调用方身份：若提供 PAT 则严格核验 scope 与撤销态；否则需显式 owner_id。"""
    req_scope = TOOL_REQUIRED_SCOPES.get(tool_name)
    raw_pat = str(arguments.get("pat") or default_pat or os.environ.get("MCP_PAT") or "").strip()
    if raw_pat:
        verified = ua_mod.verify_pat(raw_pat, required_scope=req_scope)
        if not verified:
            return None, f"PAT 无效、已撤销或缺少所需权限域：{req_scope}"
        return str(verified.get("id") or "").strip(), None

    oid = str(arguments.get("owner_id") or default_owner_id or os.environ.get("MCP_OWNER_ID") or "").strip()
    if not oid:
        return None, "缺少调用身份：请提供有效的 Scoped PAT（pat.*）或显式 owner_id"
    return oid, None


def _table_exists(conn: sqlite3.Connection, table_name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table_name,)
    ).fetchone()
    return row is not None


def _open_readonly_db(db_path: Optional[str]) -> Optional[sqlite3.Connection]:
    target = Path(db_path) if db_path else console_db_path()
    if not target.is_file():
        return None
    conn = sqlite3.connect(str(target), timeout=10.0)
    conn.row_factory = sqlite3.Row
    return conn


def _query_publish_jobs(
    owner_id: str,
    *,
    platform: str = "",
    status: str = "",
    limit: int = 50,
    db_path: Optional[str] = None,
) -> Dict[str, Any]:
    norm_plat = mc_mod.normalize_manifest_platform(platform) if (platform or "").strip() else ""
    lim = max(1, min(int(limit or 50), 200))
    conn = _open_readonly_db(db_path)
    if conn is None:
        return {"ok": True, "owner_id": owner_id, "platform": norm_plat or "all", "items": [], "total": 0}
    try:
        items: List[Dict[str, Any]] = []
        if _table_exists(conn, "publish_jobs"):
            sql = "SELECT * FROM publish_jobs WHERE owner_id = ?"
            params: List[Any] = [owner_id]
            if norm_plat:
                sql += " AND platform = ?"
                params.append(norm_plat)
            if (status or "").strip():
                sql += " AND status = ?"
                params.append(status.strip())
            sql += " ORDER BY created_at DESC LIMIT ?"
            params.append(lim)
            items = [dict(r) for r in conn.execute(sql, tuple(params)).fetchall()]
        else:
            if norm_plat in ("", "douyin") and _table_exists(conn, "douyin_publish_history"):
                rows = conn.execute(
                    "SELECT id AS job_id, owner_id, account_id, publish_type, title, schedule_at, ok, aweme_id AS external_id, created_at "
                    "FROM douyin_publish_history WHERE owner_id = ? ORDER BY created_at DESC LIMIT ?",
                    (owner_id, lim),
                ).fetchall()
                for r in rows:
                    items.append({**dict(r), "platform": "douyin", "status": "published" if r["ok"] else "failed"})
            if norm_plat in ("", "xiaohongshu") and _table_exists(conn, "xhs_publish_history"):
                rows = conn.execute(
                    "SELECT id AS job_id, owner_id, account_id, title, schedule_at, ok, note_id AS external_id, created_at "
                    "FROM xhs_publish_history WHERE owner_id = ? ORDER BY created_at DESC LIMIT ?",
                    (owner_id, lim),
                ).fetchall()
                for r in rows:
                    items.append({**dict(r), "platform": "xiaohongshu", "status": "published" if r["ok"] else "failed"})
            items = sorted(items, key=lambda x: float(x.get("created_at") or 0), reverse=True)[:lim]
        return {"ok": True, "owner_id": owner_id, "platform": norm_plat or "all", "items": items, "total": len(items)}
    finally:
        conn.close()


def _query_attribution_funnel(
    owner_id: str,
    *,
    platform: str = "",
    episode_id: str = "",
    db_path: Optional[str] = None,
) -> Dict[str, Any]:
    norm_plat = mc_mod.normalize_manifest_platform(platform) if (platform or "").strip() else ""
    conn = _open_readonly_db(db_path)
    empty = {
        "ok": True,
        "owner_id": owner_id,
        "platform": norm_plat or "all",
        "totals": {"impressions": 0, "clicks": 0, "profile_visits": 0, "lead_dms": 0, "conversions": 0, "gmv_cents": 0, "ctr": 0.0, "conversion_rate": 0.0},
        "items": [],
    }
    if conn is None:
        return empty
    try:
        if not _table_exists(conn, "attribution_funnel"):
            return empty
        sql = "SELECT * FROM attribution_funnel WHERE owner_id = ?"
        params: List[Any] = [owner_id]
        if norm_plat:
            sql += " AND platform = ?"
            params.append(norm_plat)
        if (episode_id or "").strip():
            sql += " AND episode_id = ?"
            params.append(episode_id.strip())
        sql += " ORDER BY recorded_at DESC"
        rows = [dict(r) for r in conn.execute(sql, tuple(params)).fetchall()]
    finally:
        conn.close()

    impr = sum(int(r.get("impressions") or 0) for r in rows)
    clicks = sum(int(r.get("clicks") or 0) for r in rows)
    visits = sum(int(r.get("profile_visits") or 0) for r in rows)
    dms = sum(int(r.get("lead_dms") or 0) for r in rows)
    convs = sum(int(r.get("conversions") or 0) for r in rows)
    gmv = sum(int(r.get("gmv_cents") or 0) for r in rows)
    return {
        "ok": True,
        "owner_id": owner_id,
        "platform": norm_plat or "all",
        "totals": {
            "impressions": impr,
            "clicks": clicks,
            "profile_visits": visits,
            "lead_dms": dms,
            "conversions": convs,
            "gmv_cents": gmv,
            "ctr": round(clicks / impr, 4) if impr else 0.0,
            "conversion_rate": round(convs / clicks, 4) if clicks else 0.0,
        },
        "items": rows,
    }


def _execute_tool(
    tool_name: str,
    arguments: Dict[str, Any],
    *,
    owner_id: str,
    default_db_path: Optional[str] = None,
) -> Dict[str, Any]:
    dbp = arguments.get("db_path") or default_db_path
    if tool_name == "compile_manifest":
        return mc_mod.compile_multiplatform_manifest(
            owner_id=owner_id,
            title=str(arguments.get("title") or ""),
            body=str(arguments.get("body") or ""),
            tags=arguments.get("tags"),
            markdown_brief=str(arguments.get("markdown_brief") or ""),
            platforms=arguments.get("platforms"),
            media_refs=arguments.get("media_refs"),
            cover_ref=str(arguments.get("cover_ref") or ""),
            schedule_at=str(arguments.get("schedule_at") or ""),
            publish_type=str(arguments.get("publish_type") or "video"),
        )
    if tool_name == "list_publish_jobs":
        return _query_publish_jobs(
            owner_id,
            platform=str(arguments.get("platform") or ""),
            status=str(arguments.get("status") or ""),
            limit=int(arguments.get("limit") or 50),
            db_path=dbp,
        )
    if tool_name == "get_attribution_funnel":
        return _query_attribution_funnel(
            owner_id,
            platform=str(arguments.get("platform") or ""),
            episode_id=str(arguments.get("episode_id") or ""),
            db_path=dbp,
        )
    if tool_name == "seed_demo_sandbox":
        return demo_mod.seed_demo_database(
            db_path=arguments.get("db_path") or (default_db_path if default_db_path else None),
            reset=bool(arguments.get("reset", False)),
        )
    raise KeyError(f"未知 MCP 工具：{tool_name}")


def _jsonrpc_ok(req_id: Any, result: Any) -> Dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _jsonrpc_err(req_id: Any, code: int, message: str, data: Any = None) -> Dict[str, Any]:
    err: Dict[str, Any] = {"code": int(code), "message": str(message)}
    if data is not None:
        err["data"] = data
    return {"jsonrpc": "2.0", "id": req_id, "error": err}


def handle_jsonrpc_request(
    req: Dict[str, Any],
    *,
    default_pat: str = "",
    default_owner_id: str = "",
    db_path: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """处理单条 JSON-RPC 2.0 MCP 请求；Notification 返回 None。"""
    if not isinstance(req, dict) or req.get("jsonrpc") != "2.0":
        return _jsonrpc_err(req.get("id") if isinstance(req, dict) else None, -32600, "Invalid Request")
    method = str(req.get("method") or "")
    req_id = req.get("id")
    params = req.get("params") if isinstance(req.get("params"), dict) else {}

    if method == "notifications/initialized":
        return None
    if method == "ping":
        return _jsonrpc_ok(req_id, {})
    if method == "initialize":
        return _jsonrpc_ok(req_id, {
            "protocolVersion": MCP_PROTOCOL_VERSION,
            "capabilities": {"tools": {}},
            "serverInfo": SERVER_INFO,
        })
    if method == "tools/list":
        return _jsonrpc_ok(req_id, {"tools": MCP_TOOLS})
    if method == "tools/call":
        tool_name = str(params.get("name") or "").strip()
        arguments = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
        if tool_name not in TOOL_REQUIRED_SCOPES:
            return _jsonrpc_err(req_id, -32602, f"Unknown tool: {tool_name}")
        owner_id, auth_err = _resolve_tool_actor(
            tool_name, arguments, default_pat=default_pat, default_owner_id=default_owner_id
        )
        if auth_err or not owner_id:
            return _jsonrpc_err(req_id, -32001, auth_err or "Unauthorized")
        try:
            payload = _execute_tool(tool_name, arguments, owner_id=owner_id, default_db_path=db_path)
        except Exception as exc:
            return _jsonrpc_ok(req_id, {
                "content": [{"type": "text", "text": json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False)}],
                "isError": True,
            })
        return _jsonrpc_ok(req_id, {
            "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}],
            "structuredContent": payload,
            "isError": False,
        })
    return _jsonrpc_err(req_id, -32601, f"Method not found: {method}")


class MCPServer:
    """便捷 MCP Server 封装，支持内存直调与 stdio 传输。"""

    def __init__(self, *, default_pat: str = "", default_owner_id: str = "", db_path: Optional[str] = None):
        self.default_pat = default_pat
        self.default_owner_id = default_owner_id
        self.db_path = db_path

    def handle(self, req: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        return handle_jsonrpc_request(
            req, default_pat=self.default_pat, default_owner_id=self.default_owner_id, db_path=self.db_path
        )

    def serve_stdio(self) -> None:
        for line in sys.stdin:
            raw = line.strip()
            if not raw:
                continue
            try:
                req = json.loads(raw)
            except json.JSONDecodeError as exc:
                resp = _jsonrpc_err(None, -32700, f"Parse error: {exc}")
            else:
                resp = self.handle(req)
            if resp is not None:
                sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
                sys.stdout.flush()


if __name__ == "__main__":
    MCPServer().serve_stdio()
