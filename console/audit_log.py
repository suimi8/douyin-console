# -*- coding: utf-8 -*-
"""SaaS 多租户操作审计日志与合规留存模块 (console/audit_log.py)。

功能特性:
---------
1. 合规留存: 遵照《网络安全法》第二十一条第三款要求, 留存不少于 180 天操作记录;
2. 权限隔离: 系统管理员可审计全平台/所有租户的操作流水; 普通租户仅能查看自身操作日志;
3. 敏感数据脱敏: 密码、完整 Cookie、Token、密钥自动哈希/截断脱敏, 杜绝敏感凭据泄露入库;
4. 异步非阻塞: 审计日志写入走后台独立线程/异步任务, 确保对主业务接口 0ms 阻塞;
5. 结构化多维统计与导出: 支持 CSV 导出、多条件检索(用户、动作、状态、时间范围)。
"""
from __future__ import annotations

import asyncio
import csv
import io
import json
import logging
import os
import re
import sqlite3
import threading
import time
from contextvars import ContextVar
from typing import Any, Dict, List, Optional, Set, Tuple

from .db_paths import console_db_path

audit_recorded_var: ContextVar[bool] = ContextVar('audit_recorded_var', default=False)

logger = logging.getLogger("console.audit_log")

DB_PATH = _STARTUP_DB_PATH = console_db_path()
_DB_LOCK = threading.RLock()

# 敏感字段正则 (脱敏替换)
_SENSITIVE_KEYS_PATTERN = re.compile(
    r"(password|pwd|secret|token|cookie|cookies|sessionid|auth|authorization|key|ticket)",
    re.IGNORECASE
)


def _get_conn() -> sqlite3.Connection:
    """获取 SQLite 连接并配置 WAL 模式。"""
    path = console_db_path() if DB_PATH == _STARTUP_DB_PATH else DB_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=10.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    return conn


def init_audit_db() -> None:
    """初始化 audit_logs 数据表及高性能查询索引。"""
    with _DB_LOCK:
        conn = _get_conn()
        try:
            with conn:
                conn.execute("""
                    CREATE TABLE IF NOT EXISTS audit_logs (
                        id            INTEGER PRIMARY KEY AUTOINCREMENT,
                        created_at    REAL NOT NULL,
                        user_id       TEXT NOT NULL,
                        username      TEXT NOT NULL,
                        role          TEXT NOT NULL DEFAULT 'user',
                        client_ip     TEXT DEFAULT '',
                        user_agent    TEXT DEFAULT '',
                        action_group  TEXT NOT NULL,
                        action_name   TEXT NOT NULL,
                        target_res    TEXT DEFAULT '',
                        status        TEXT NOT NULL DEFAULT 'SUCCESS',
                        cost_quota    INTEGER DEFAULT 0,
                        duration_ms   INTEGER DEFAULT 0,
                        details_json  TEXT DEFAULT '{}'
                    );
                """)
                conn.execute("CREATE INDEX IF NOT EXISTS ix_audit_created ON audit_logs(created_at DESC);")
                conn.execute("CREATE INDEX IF NOT EXISTS ix_audit_user_created ON audit_logs(user_id, created_at DESC);")
                conn.execute("CREATE INDEX IF NOT EXISTS ix_audit_action_group ON audit_logs(action_group, created_at DESC);")
                conn.execute("CREATE INDEX IF NOT EXISTS ix_audit_status ON audit_logs(status, created_at DESC);")
                # HD-02: 审计日志表添加只追加 (Append-Only) 触发器约束，严禁修改与删除
                conn.execute("""
                    CREATE TRIGGER IF NOT EXISTS trg_audit_logs_no_update
                    BEFORE UPDATE ON audit_logs
                    BEGIN
                        SELECT RAISE(ABORT, 'audit_logs 表为只追加存储，严禁修改历史审计记录');
                    END;
                """)
                conn.execute("""
                    CREATE TRIGGER IF NOT EXISTS trg_audit_logs_no_delete
                    BEFORE DELETE ON audit_logs
                    BEGIN
                        SELECT RAISE(ABORT, 'audit_logs 表为只追加存储，严禁物理删除历史审计记录');
                    END;
                """)
        finally:
            conn.close()


def mask_sensitive_obj(obj: Any, depth: int = 0) -> Any:
    """深度递归脱敏字典与列表中的敏感字段。"""
    if depth > 5:
        return str(obj)[:50]
    if isinstance(obj, dict):
        masked: Dict[str, Any] = {}
        for k, v in obj.items():
            if _SENSITIVE_KEYS_PATTERN.search(str(k)):
                if isinstance(v, str):
                    if len(v) <= 8:
                        masked[k] = "***"
                    else:
                        masked[k] = f"{v[:3]}***{v[-4:]}"
                else:
                    masked[k] = "***"
            else:
                masked[k] = mask_sensitive_obj(v, depth + 1)
        return masked
    elif isinstance(obj, list):
        return [mask_sensitive_obj(item, depth + 1) for item in obj[:50]]
    elif isinstance(obj, str):
        # 针对长 Cookie 字符串可能以 raw string 形式传入的情况
        if "sessionid=" in obj or "passport_csrf_token=" in obj:
            return re.sub(r"(sessionid=)([^;]{4})[^;]*", r"\1\2***", obj)
        return obj
    return obj


_DEFAULT_TRUSTED_PROXIES = frozenset({"127.0.0.1", "::1", "testclient"})


def _trusted_proxies() -> Set[str]:
    """与 console/guest_quota.py 对齐的可信反代 peer 列表。"""
    trusted = set(_DEFAULT_TRUSTED_PROXIES)
    extra = os.environ.get("DY_TRUSTED_PROXIES", "")
    for part in extra.split(","):
        p = part.strip()
        if p:
            trusted.add(p)
    return trusted


def _extract_client_ip(request: Any) -> str:
    """从 FastAPI/Starlette Request 提取真实客户端 IP（仅当 peer 在可信代理名单内才信任转发头）。"""
    if not request:
        return "127.0.0.1"
    client = getattr(request, "client", None)
    peer_host = str(getattr(client, "host", "") or "").strip() if client else ""
    headers = getattr(request, "headers", None)
    if headers and peer_host in _trusted_proxies():
        # 优先 X-Forwarded-For 第一项
        x_forwarded = headers.get("x-forwarded-for") or headers.get("X-Forwarded-For")
        if x_forwarded:
            ip = x_forwarded.split(",")[0].strip()
            if ip:
                return ip
        # 其次 X-Real-IP
        x_real = headers.get("x-real-ip") or headers.get("X-Real-IP")
        if x_real and x_real.strip():
            return x_real.strip()
    if peer_host:
        return peer_host
    return "127.0.0.1"


def _extract_user_agent(request: Any) -> str:
    """从 Request 提取 User-Agent (截断保护)。"""
    if not request:
        return ""
    headers = getattr(request, "headers", None)
    if headers:
        ua = headers.get("user-agent") or headers.get("User-Agent") or ""
        return str(ua)[:250]
    return ""


def log_audit_sync(
    user_id: str,
    username: str,
    role: str,
    action_group: str,
    action_name: str,
    target_res: str = "",
    status: str = "SUCCESS",
    cost_quota: int = 0,
    duration_ms: int = 0,
    details: Optional[Dict[str, Any]] = None,
    client_ip: str = "",
    user_agent: str = "",
    request: Any = None,
) -> None:
    """同步写入一条审计日志 (供后台工作线程或异步调度器调用)。"""
    if request:
        if not client_ip:
            client_ip = _extract_client_ip(request)
        if not user_agent:
            user_agent = _extract_user_agent(request)

    masked_details = mask_sensitive_obj(details or {})
    details_str = json.dumps(masked_details, ensure_ascii=False)
    now = time.time()

    with _DB_LOCK:
        conn = _get_conn()
        try:
            with conn:
                conn.execute("""
                    INSERT INTO audit_logs (
                        created_at, user_id, username, role,
                        client_ip, user_agent, action_group, action_name,
                        target_res, status, cost_quota, duration_ms, details_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, (
                    now, user_id, username, role,
                    client_ip, user_agent, action_group, action_name,
                    target_res, status, cost_quota, duration_ms, details_str
                ))
        except Exception as e:
            logger.error("[audit_log] 写入审计日志异常: %s", e)
        finally:
            conn.close()


def record_audit(
    user_id: str,
    username: str,
    role: str = "user",
    action_group: str = "SYSTEM",
    action_name: str = "UNKNOWN",
    target_res: str = "",
    status: str = "SUCCESS",
    cost_quota: int = 0,
    duration_ms: int = 0,
    details: Optional[Dict[str, Any]] = None,
    client_ip: str = "",
    user_agent: str = "",
    request: Any = None,
) -> None:
    """非阻塞记录审计日志 (自适应协程或后台线程)。"""
    audit_recorded_var.set(True)
    if request is not None and hasattr(request, "state"):
        try:
            request.state.audit_recorded = True
        except Exception:
            pass
    # 提取 Request 元数据避免在跨线程中访问已经关闭的 socket
    c_ip = client_ip or (_extract_client_ip(request) if request else "")
    u_agent = user_agent or (_extract_user_agent(request) if request else "")

    def _worker():
        log_audit_sync(
            user_id=user_id,
            username=username,
            role=role,
            action_group=action_group,
            action_name=action_name,
            target_res=target_res,
            status=status,
            cost_quota=cost_quota,
            duration_ms=duration_ms,
            details=details,
            client_ip=c_ip,
            user_agent=u_agent,
        )

    try:
        loop = asyncio.get_running_loop()
        loop.run_in_executor(None, _worker)
    except RuntimeError:
        # 无事件循环环境 (例如单元测试或同步脚本) 直接开新线程
        t = threading.Thread(target=_worker, daemon=True)
        t.start()


def query_audit_logs(
    current_user: Dict[str, Any],
    target_user_id: Optional[str] = None,
    action_group: Optional[str] = None,
    status: Optional[str] = None,
    keyword: Optional[str] = None,
    start_time: Optional[float] = None,
    end_time: Optional[float] = None,
    limit: int = 50,
    offset: int = 0,
) -> Tuple[List[Dict[str, Any]], int]:
    """查询审计日志 (严格执行多租户权限隔离)。

    安全规则:
    - 若当前用户为普通用户 (role != 'admin'): 强制且仅能查询自身的日志;
    - 若当前用户为系统管理员 (role == 'admin'): 可跨租户查询或指定 target_user_id 过滤。
    """
    is_admin = current_user.get("role") == "admin"
    actual_user_id: Optional[str] = None

    if not is_admin:
        # 普通用户强制锁定为自身 ID；空 ID / 匿名直接 fail-closed，严禁查全表
        actual_user_id = str(current_user.get("id") or "").strip()
        if not actual_user_id:
            return [], 0
    else:
        # 管理员可按特定租户过滤, 未指定则查全部
        if target_user_id and target_user_id.strip():
            actual_user_id = target_user_id.strip()

    limit = max(1, min(limit, 200))
    offset = max(0, offset)

    where_clauses: List[str] = []
    params: List[Any] = []

    if actual_user_id:
        where_clauses.append("user_id = ?")
        params.append(actual_user_id)

    if action_group and action_group.strip():
        where_clauses.append("action_group = ?")
        params.append(action_group.strip())

    if status and status.strip():
        where_clauses.append("status = ?")
        params.append(status.strip())

    if start_time is not None and start_time > 0:
        where_clauses.append("created_at >= ?")
        params.append(start_time)

    if end_time is not None and end_time > 0:
        where_clauses.append("created_at <= ?")
        params.append(end_time)

    if keyword and keyword.strip():
        kw = f"%{keyword.strip()}%"
        where_clauses.append("(username LIKE ? OR target_res LIKE ? OR action_name LIKE ? OR details_json LIKE ?)")
        params.extend([kw, kw, kw, kw])

    where_sql = f"WHERE {' AND '.join(where_clauses)}" if where_clauses else ""

    with _DB_LOCK:
        conn = _get_conn()
        try:
            # 统计总数
            count_cur = conn.execute(f"SELECT COUNT(*) as total FROM audit_logs {where_sql}", tuple(params))
            total = count_cur.fetchone()["total"]

            # 分页检索
            query_sql = f"""
                SELECT id, created_at, user_id, username, role, client_ip, user_agent,
                       action_group, action_name, target_res, status, cost_quota, duration_ms, details_json
                FROM audit_logs
                {where_sql}
                ORDER BY created_at DESC
                LIMIT ? OFFSET ?
            """
            cur = conn.execute(query_sql, tuple(params + [limit, offset]))
            rows = [dict(r) for r in cur.fetchall()]
            return rows, total
        finally:
            conn.close()


def get_audit_stats(current_user: Dict[str, Any]) -> Dict[str, Any]:
    """获取操作审计全景统计指标。"""
    is_admin = current_user.get("role") == "admin"
    user_filter = ""
    params: List[Any] = []
    if not is_admin:
        actual_user_id = str(current_user.get("id") or "").strip()
        if not actual_user_id:
            return {
                "total_logs": 0,
                "today_logs": 0,
                "today_quota_cost": 0,
                "failed_count": 0,
            }
        user_filter = "WHERE user_id = ?"
        params.append(actual_user_id)

    # 计算今日零点时间戳
    today_epoch = time.time() - (time.time() % 86400)

    with _DB_LOCK:
        conn = _get_conn()
        try:
            total_cur = conn.execute(f"SELECT COUNT(*) as c FROM audit_logs {user_filter}", tuple(params))
            total = total_cur.fetchone()["c"]

            today_where = f"{user_filter} AND created_at >= ?" if user_filter else "WHERE created_at >= ?"
            today_cur = conn.execute(f"SELECT COUNT(*) as c, COALESCE(SUM(cost_quota), 0) as quota FROM audit_logs {today_where}", tuple(params + [today_epoch]))
            t_row = today_cur.fetchone()
            today_count = t_row["c"]
            today_quota = t_row["quota"]

            fail_where = f"{user_filter} AND status != 'SUCCESS'" if user_filter else "WHERE status != 'SUCCESS'"
            fail_cur = conn.execute(f"SELECT COUNT(*) as c FROM audit_logs {fail_where}", tuple(params))
            failed_count = fail_cur.fetchone()["c"]

            return {
                "total_logs": total,
                "today_logs": today_count,
                "today_quota_cost": today_quota,
                "failed_count": failed_count,
            }
        finally:
            conn.close()


_CSV_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def _csv_safe(val: Any) -> Any:
    """防御 CSV 公式注入（Excel/Calc DDE）：以危险字符开头的字符串前加单引号。"""
    if isinstance(val, str) and val and val[0] in _CSV_FORMULA_PREFIXES:
        return "'" + val
    return val


def export_audit_logs_csv(
    current_user: Dict[str, Any],
    target_user_id: Optional[str] = None,
    action_group: Optional[str] = None,
    status: Optional[str] = None,
    limit: int = 5000,
) -> str:
    """导出审计日志为标准 CSV 文本。"""
    rows, _ = query_audit_logs(
        current_user=current_user,
        target_user_id=target_user_id,
        action_group=action_group,
        status=status,
        limit=limit,
        offset=0,
    )

    output = io.StringIO()
    # 添加 UTF-8 BOM 防止 Excel 乱码
    output.write("\ufeff")
    writer = csv.writer(output)
    writer.writerow([
        "日志ID", "记录时间", "用户ID", "用户名", "角色", "客户端IP",
        "业务模块", "操作动作", "目标资源", "执行状态", "消耗配额", "耗时(ms)", "详情"
    ])

    for r in rows:
        created_time_str = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(r["created_at"]))
        writer.writerow([
            r["id"],
            _csv_safe(created_time_str),
            _csv_safe(r["user_id"]),
            _csv_safe(r["username"]),
            _csv_safe(r["role"]),
            _csv_safe(r["client_ip"]),
            _csv_safe(r["action_group"]),
            _csv_safe(r["action_name"]),
            _csv_safe(r["target_res"]),
            _csv_safe(r["status"]),
            r["cost_quota"],
            r["duration_ms"],
            _csv_safe(r["details_json"]),
        ])

    return output.getvalue()


def clean_expired_logs(retention_days: int = 180) -> int:
    """清理超出合规保留期限的日志 (HD-02: audit_logs 为只追加合规表，已阻断物理删除)。"""
    logger.warning("[audit_log] audit_logs 表已配置不可篡改只追加约束，拒绝物理删除历史日志")
    raise RuntimeError("audit_logs 表为只追加合规审计日志，物理删除操作已被安全策略阻断")


# 模块加载自动初始化
init_audit_db()
