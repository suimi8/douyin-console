# -*- coding: utf-8 -*-
"""面向外部 AI Agent 与开发者的独立 CLI 工具（``creator-ctl``）。

支持通过 ``python -m console.creator_ctl <subcmd>`` 直接运行，仅依赖标准库与 ``httpx``。
退出码约定：
- ``0``：执行成功
- ``1``：网络、超时或服务端异常（5xx / 连接失败）
- ``2``：业务校验或编译门禁失败（含 400/404/409/422 及 manifest errors）
- ``3``：认证或权限拒绝（HTTP 401 / 403）
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import sys
from pathlib import Path
from typing import Any, Dict, IO, List, Optional, Sequence, Tuple

import httpx

EXIT_OK = 0
EXIT_NETWORK_ERROR = 1
EXIT_VALIDATION_ERROR = 2
EXIT_AUTH_ERROR = 3

DEFAULT_BASE_URL = "http://127.0.0.1:8848"
DEFAULT_TIMEOUT = 30.0

_MEDIA_EXTS = frozenset({
    ".mp4", ".mov", ".m4v", ".webm",
    ".png", ".jpg", ".jpeg", ".webp", ".gif",
})
_IMAGE_EXTS = frozenset({".png", ".jpg", ".jpeg", ".webp", ".gif"})
_PAT_RE = re.compile(r"pat\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+")
_BEARER_RE = re.compile(r"(?i)(Bearer\s+)([^\s\"']+)")

_OVERVIEW_PLATFORMS = (
    "all", "douyin", "xiaohongshu", "bilibili", "kuaishou", "wechat_channels",
)
_JOB_PLATFORM_MAP: Dict[str, str] = {
    "channels": "wechat_channels",
    "wx": "wechat_channels",
    "wechat": "wechat_channels",
    "dy": "douyin",
    "xhs": "xiaohongshu",
    "red": "xiaohongshu",
    "bili": "bilibili",
    "ks": "kuaishou",
}


def redact_secrets(text: str, token: str = "") -> str:
    """脱敏错误与日志文本中的 Bearer / PAT 明文，绝不泄露令牌。"""
    out = str(text or "")
    if token:
        out = out.replace(token, "[REDACTED_TOKEN]")
    out = _PAT_RE.sub("pat.[REDACTED]", out)
    out = _BEARER_RE.sub(r"\1[REDACTED]", out)
    return out


class CreatorAPIError(RuntimeError):
    """封装带有标准退出码与脱敏消息的 CLI 异常。"""

    def __init__(
        self,
        message: str,
        *,
        exit_code: int = EXIT_NETWORK_ERROR,
        status_code: Optional[int] = None,
        payload: Optional[Dict[str, Any]] = None,
    ) -> None:
        super().__init__(message)
        self.exit_code = exit_code
        self.status_code = status_code
        self.payload = payload


class CreatorClient:
    """基于 httpx 的 Creator Ops 控制台 HTTP 客户端（仅使用 Authorization Bearer 头）。"""

    def __init__(
        self,
        base_url: str = DEFAULT_BASE_URL,
        token: str = "",
        timeout: float = DEFAULT_TIMEOUT,
        transport: Optional[httpx.BaseTransport] = None,
    ) -> None:
        self.base_url = (base_url or DEFAULT_BASE_URL).strip().rstrip("/")
        self._token = (token or "").strip()
        self.timeout = float(timeout or DEFAULT_TIMEOUT)
        self._client = httpx.Client(
            base_url=self.base_url,
            timeout=self.timeout,
            transport=transport,
        )

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "CreatorClient":
        return self

    def __exit__(self, *_args: Any) -> None:
        self.close()

    def _build_headers(self) -> Dict[str, str]:
        headers = {"Accept": "application/json"}
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        return headers

    def request(
        self,
        method: str,
        path: str,
        *,
        params: Optional[Dict[str, Any]] = None,
        json_body: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        clean_params = {k: v for k, v in (params or {}).items() if v is not None and v != ""}
        try:
            resp = self._client.request(
                method.upper(),
                path,
                params=clean_params or None,
                json=json_body,
                headers=self._build_headers(),
            )
        except httpx.HTTPError as exc:
            msg = redact_secrets(f"请求失败 ({method.upper()} {path}): {exc}", self._token)
            raise CreatorAPIError(msg, exit_code=EXIT_NETWORK_ERROR) from exc

        payload: Optional[Dict[str, Any]] = None
        try:
            parsed = resp.json()
            if isinstance(parsed, dict):
                payload = parsed
        except ValueError:
            payload = None

        if resp.status_code in (401, 403):
            detail = (payload or {}).get("detail") or (payload or {}).get("message") or resp.reason_phrase
            msg = redact_secrets(f"认证或权限拒绝 (HTTP {resp.status_code}): {detail}", self._token)
            raise CreatorAPIError(msg, exit_code=EXIT_AUTH_ERROR, status_code=resp.status_code, payload=payload)

        if 400 <= resp.status_code < 500:
            detail = (payload or {}).get("detail") or (payload or {}).get("message") or resp.reason_phrase
            msg = redact_secrets(f"请求校验失败 (HTTP {resp.status_code}): {detail}", self._token)
            raise CreatorAPIError(msg, exit_code=EXIT_VALIDATION_ERROR, status_code=resp.status_code, payload=payload)

        if resp.status_code >= 500:
            detail = (payload or {}).get("detail") or resp.reason_phrase
            msg = redact_secrets(f"服务端异常 (HTTP {resp.status_code}): {detail}", self._token)
            raise CreatorAPIError(msg, exit_code=EXIT_NETWORK_ERROR, status_code=resp.status_code, payload=payload)

        if payload is None:
            raise CreatorAPIError(
                f"服务端返回非 JSON 响应 (HTTP {resp.status_code})",
                exit_code=EXIT_NETWORK_ERROR,
                status_code=resp.status_code,
            )
        return payload

    def health(self) -> Dict[str, Any]:
        return self.request("GET", "/api/health")

    def overview(self, *, platform: str = "all", limit: int = 20) -> Dict[str, Any]:
        return self.request("GET", "/api/overview", params={"platform": platform, "limit": limit})

    def compile_manifest(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        return self.request("POST", "/api/manifest/compile", json_body=payload)

    def submit_publish_jobs(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        return self.request("POST", "/api/publish/jobs", json_body=payload)

    def list_publish_jobs(self, *, platform: str = "all", state: str = "", limit: int = 50) -> Dict[str, Any]:
        return self.request("GET", "/api/publish/jobs", params={"platform": platform, "state": state, "limit": limit})

    def get_publish_job_detail(self, job_id: str, *, platform: str = "all") -> Dict[str, Any]:
        return self.request("GET", f"/api/publish/jobs/{job_id}", params={"platform": platform})

    def get_attribution_funnel(self, *, platform: str = "all", days: int = 30, episode_id: str = "") -> Dict[str, Any]:
        return self.request(
            "GET",
            "/api/attribution/funnel",
            params={"platform": platform, "days": days, "episode_id": episode_id},
        )

    def get_insights_summary(self, *, platform: str = "all") -> Dict[str, Any]:
        return self.request("GET", "/api/insights/summary", params={"platform": platform})

    def run_doctor(
        self, *, platform: str = "all", account_ids: Optional[List[str]] = None, timeout_s: float = 12.0,
    ) -> Dict[str, Any]:
        body: Dict[str, Any] = {"platform": platform, "timeout_s": timeout_s}
        if account_ids:
            body["account_ids"] = account_ids
        return self.request("POST", "/api/platforms/doctor", json_body=body)

    def demo_seed(self, *, reset: bool = False) -> Dict[str, Any]:
        return self.request("POST", "/api/demo/seed-sandbox", json_body={"reset": bool(reset)})

    def demo_status(self) -> Dict[str, Any]:
        return self.request("GET", "/api/demo/status")


def _read_brief_file(brief_path: str) -> str:
    path = Path(brief_path)
    if not path.is_file():
        raise CreatorAPIError(f"母稿文件不存在: {brief_path}", exit_code=EXIT_VALIDATION_ERROR)
    try:
        content = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise CreatorAPIError(f"无法读取母稿文件 {brief_path}: {exc}", exit_code=EXIT_NETWORK_ERROR) from exc
    if not content.strip():
        raise CreatorAPIError(f"母稿文件为空: {brief_path}", exit_code=EXIT_VALIDATION_ERROR)
    return content


def _scan_media_dir(media_dir: str) -> Tuple[List[str], str]:
    root = Path(media_dir)
    if not root.is_dir():
        raise CreatorAPIError(f"媒体目录不存在: {media_dir}", exit_code=EXIT_VALIDATION_ERROR)
    media_refs: List[str] = []
    cover_ref = ""
    for item in sorted(root.iterdir(), key=lambda p: p.name.lower()):
        if not item.is_file():
            continue
        ext = item.suffix.lower()
        if ext not in _MEDIA_EXTS:
            continue
        stem = item.stem.lower()
        if not cover_ref and ext in _IMAGE_EXTS and (stem.startswith("cover") or "封面" in item.stem):
            cover_ref = str(item.resolve())
            continue
        media_refs.append(str(item.resolve()))
    return media_refs, cover_ref


def _parse_platforms_arg(raw: str) -> Optional[List[str]]:
    if not (raw or "").strip():
        return None
    parts = [p.strip() for p in raw.split(",") if p.strip()]
    return parts or None


def _parse_account_map(raw: str) -> Dict[str, str]:
    mapping: Dict[str, str] = {}
    for pair in (raw or "").split(","):
        if "=" not in pair:
            continue
        k, v = pair.split("=", 1)
        nk = _normalize_job_platform(k.strip())
        nv = v.strip()
        if nk and nv:
            mapping[nk] = nv
    return mapping


def _normalize_job_platform(platform: str) -> str:
    low = str(platform or "").strip().lower()
    return _JOB_PLATFORM_MAP.get(low, low)


def _inspect_local_demo_db(db_path: str = "") -> Dict[str, Any]:
    default_db = Path(__file__).resolve().parent.parent / "data" / "demo_sandbox.db"
    target = Path(db_path).resolve() if db_path else default_db.resolve()
    if not target.is_file():
        return {
            "ok": True,
            "source": "local_sandbox_db",
            "initialized": False,
            "db_path": str(target),
            "counts": {},
        }
    tables = ("demo_accounts", "episodes", "publish_jobs", "attribution_funnel", "demo_daily_metrics")
    counts: Dict[str, int] = {}
    conn = sqlite3.connect(f"file:{target}?mode=ro", uri=True, timeout=5.0)
    try:
        for tbl in tables:
            row = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (tbl,)
            ).fetchone()
            if row:
                counts[tbl] = int(conn.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0])
    finally:
        conn.close()
    return {
        "ok": True,
        "source": "local_sandbox_db",
        "initialized": True,
        "db_path": str(target),
        "size_bytes": target.stat().st_size,
        "counts": counts,
    }


def _emit(
    data: Dict[str, Any],
    *,
    as_json: bool,
    formatter: Any,
    out: IO[str],
) -> None:
    if as_json:
        out.write(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    else:
        out.write(formatter(data).rstrip() + "\n")


def _format_health(data: Dict[str, Any]) -> str:
    status = "OK" if data.get("ok") else "DEGRADED"
    ver = data.get("version") or "-"
    accts = data.get("accounts", "-")
    db = data.get("db") if isinstance(data.get("db"), dict) else {}
    return f"服务状态: {status} | 版本: {ver} | 托管账号: {accts} | DB: {db.get('path', '-')}"


def _format_overview(data: Dict[str, Any]) -> str:
    label = data.get("platform_label") or data.get("platform") or "all"
    s = data.get("summary") if isinstance(data.get("summary"), dict) else {}
    lines = [
        f"总览视图: {label} ({data.get('platform', 'all')})",
        f"  托管账号: {s.get('accounts_enabled', 0)}/{s.get('accounts_total', 0)} 启用",
        f"  发布作业: 总计 {s.get('publish_jobs_total', 0)} | 活跃 {s.get('publish_jobs_active', 0)} | 定时 {s.get('publish_jobs_scheduled', 0)} | 已发布 {s.get('publish_jobs_published', 0)} | 失败 {s.get('publish_jobs_failed', 0)}",
        f"  待人工接管: {s.get('pending_handoffs_total', 0)} | 近期预检: {s.get('upcoming_preflight_total', 0)}",
    ]
    return "\n".join(lines)


def _format_compile(data: Dict[str, Any]) -> str:
    ok = bool(data.get("ok")) and not data.get("errors")
    lines = [
        f"编译结果: {'PASS' if ok else 'BLOCKED'} | manifest_id={data.get('manifest_id', '-')}",
        f"  目标平台: {', '.join(data.get('platforms') or []) or '-'}",
    ]
    if data.get("skipped_platforms"):
        lines.append(f"  跳过平台: {', '.join(data['skipped_platforms'])}")
    for err in data.get("errors") or []:
        if isinstance(err, dict):
            lines.append(
                f"  [ERROR][{err.get('platform', '-')}] {err.get('code', 'ERR')} ({err.get('field', '-')}): {err.get('message', '')}"
            )
        else:
            lines.append(f"  [ERROR] {err}")
    for warn in data.get("warnings") or []:
        if isinstance(warn, dict):
            lines.append(f"  [WARN][{warn.get('platform', '-')}] {warn.get('message', warn)}")
        else:
            lines.append(f"  [WARN] {warn}")
    for hint in data.get("fix_hints") or []:
        lines.append(f"  [FIX_HINT] {hint}")
    return "\n".join(lines)


def _format_publish_list(data: Dict[str, Any]) -> str:
    jobs = data.get("jobs") or []
    lines = [f"发布作业列表 (platform={data.get('platform', 'all')}, count={len(jobs)}):"]
    for j in jobs:
        payload = j.get("payload") if isinstance(j.get("payload"), dict) else {}
        title = payload.get("title") or j.get("title") or "-"
        lines.append(
            f"  - {j.get('job_id', '-')} | {j.get('platform', '-')} | {j.get('state', '-')} | acct={j.get('account_id', '-')} | {title}"
        )
    return "\n".join(lines)


def _format_publish_detail(data: Dict[str, Any]) -> str:
    job = data.get("job") if isinstance(data.get("job"), dict) else data
    events = data.get("events") or job.get("events") or []
    lines = [
        f"作业详情: {job.get('job_id', '-')} | 平台={job.get('platform', '-')} | 状态={job.get('state', '-')} | 账号={job.get('account_id', '-')}",
        f"  定时={job.get('scheduled_at') or '-'} | 远端ID={job.get('remote_id') or '-'} | 错误={job.get('last_error') or '-'}",
        f"  时间线事件 ({len(events)}):",
    ]
    for ev in events:
        lines.append(f"    * {ev.get('from_state') or '-'} -> {ev.get('to_state', '-')} [{ev.get('stage', '-')}]")
    return "\n".join(lines)


def _format_publish_submit(data: Dict[str, Any]) -> str:
    sub = data.get("submission") if isinstance(data.get("submission"), dict) else data
    jobs = sub.get("jobs") or []
    lines = [
        f"发布提交完成: batch_id={sub.get('batch_id', '-')} | manifest_id={data.get('manifest_id', '-')} | jobs={len(jobs)}",
    ]
    for j in jobs:
        lines.append(f"  - {j.get('job_id', '-')} | {j.get('platform', '-')} | state={j.get('state', '-')}")
    return "\n".join(lines)


def _format_funnel(data: Dict[str, Any]) -> str:
    funnel = data.get("funnel") if isinstance(data.get("funnel"), dict) else data
    plat = funnel.get("platform") or data.get("platform") or "all"
    days = data.get("days", 30)
    totals = funnel.get("totals") or funnel.get("funnel") or {}
    lines = [f"归因漏斗与复盘摘要 (platform={plat}, days={days}):"]
    if isinstance(totals, dict) and totals:
        summary_pairs = [f"{k}={v}" for k, v in list(totals.items())[:8]]
        lines.append("  指标: " + ", ".join(summary_pairs))
    summary = data.get("summary")
    if isinstance(summary, dict):
        cards = summary.get("cards") or summary.get("insights") or []
        for c in cards[:4]:
            if isinstance(c, dict):
                lines.append(f"  [洞察] {c.get('title') or c.get('headline') or ''}: {c.get('summary') or c.get('detail') or ''}")
    return "\n".join(lines)


def _format_doctor(data: Dict[str, Any]) -> str:
    s = data.get("summary") if isinstance(data.get("summary"), dict) else {}
    lines = [
        f"账号登录态体检 (platform={data.get('platform', 'all')}): "
        f"总计 {s.get('total', 0)} | 健康 {s.get('healthy', 0)} | 失效 {s.get('expired', 0)} | 异常 {s.get('error', 0)}"
    ]
    for acct in data.get("accounts") or []:
        lines.append(
            f"  - [{acct.get('status', '-')}] {acct.get('platform', '-')}/{acct.get('account_id', '-')} "
            f"({acct.get('label', '-')}) {acct.get('detail', '')}"
        )
    return "\n".join(lines)


def _format_demo(data: Dict[str, Any]) -> str:
    counts = data.get("counts") if isinstance(data.get("counts"), dict) else {}
    counts_str = ", ".join(f"{k}={v}" for k, v in counts.items()) or "-"
    lines = [
        f"演示沙箱: ok={data.get('ok', True)} | db={data.get('db_path', '-')}",
        f"  数据规模: {counts_str}",
    ]
    if "initialized" in data:
        lines.append(f"  已初始化: {data.get('initialized')}")
    return "\n".join(lines)


def _build_compile_payload(args: argparse.Namespace) -> Dict[str, Any]:
    brief_text = _read_brief_file(args.brief_file)
    media_refs: List[str] = []
    cover_ref = str(getattr(args, "cover", "") or "").strip()
    media_dir = str(getattr(args, "media_dir", "") or "").strip()
    if media_dir:
        scanned_media, scanned_cover = _scan_media_dir(media_dir)
        media_refs.extend(scanned_media)
        if not cover_ref and scanned_cover:
            cover_ref = scanned_cover
    payload: Dict[str, Any] = {
        "markdown_brief": brief_text,
        "media_refs": media_refs,
        "cover_ref": cover_ref,
        "publish_type": str(getattr(args, "publish_type", "video") or "video"),
    }
    platforms = _parse_platforms_arg(getattr(args, "platforms", ""))
    if platforms:
        payload["platforms"] = platforms
    schedule_at = str(getattr(args, "schedule", "") or "").strip()
    if schedule_at:
        payload["schedule_at"] = schedule_at
    return payload


def _cmd_health(client: CreatorClient, args: argparse.Namespace, out: IO[str]) -> int:
    _emit(client.health(), as_json=args.json, formatter=_format_health, out=out)
    return EXIT_OK


def _cmd_overview(client: CreatorClient, args: argparse.Namespace, out: IO[str]) -> int:
    data = client.overview(platform=args.platform, limit=args.limit)
    _emit(data, as_json=args.json, formatter=_format_overview, out=out)
    return EXIT_OK


def _cmd_manifest_compile(client: CreatorClient, args: argparse.Namespace, out: IO[str]) -> int:
    data = client.compile_manifest(_build_compile_payload(args))
    _emit(data, as_json=args.json, formatter=_format_compile, out=out)
    has_errors = (not bool(data.get("ok"))) or bool(data.get("errors"))
    return EXIT_VALIDATION_ERROR if has_errors else EXIT_OK


def _cmd_publish_submit(client: CreatorClient, args: argparse.Namespace, out: IO[str]) -> int:
    compiled = client.compile_manifest(_build_compile_payload(args))
    if (not bool(compiled.get("ok"))) or bool(compiled.get("errors")):
        _emit(compiled, as_json=args.json, formatter=_format_compile, out=out)
        return EXIT_VALIDATION_ERROR

    bundles = compiled.get("bundles") if isinstance(compiled.get("bundles"), dict) else {}
    if not bundles:
        raise CreatorAPIError("编译结果未包含任何待发布平台包", exit_code=EXIT_VALIDATION_ERROR)

    acct_map = _parse_account_map(getattr(args, "account_map", ""))
    default_acct = str(getattr(args, "account_id", "") or "").strip() or "default"
    conservative = bool(getattr(args, "conservative", False))
    schedule_at = str(getattr(args, "schedule", "") or "").strip()
    jobs_spec: List[Dict[str, Any]] = []
    batch_title = ""
    for raw_plat, bundle in bundles.items():
        if not isinstance(bundle, dict):
            continue
        job_plat = _normalize_job_platform(bundle.get("platform") or raw_plat)
        batch_title = batch_title or str(bundle.get("title") or "")
        job_payload = {
            **bundle,
            "manifest_id": compiled.get("manifest_id", ""),
            "conservative": conservative,
        }
        jobs_spec.append({
            "platform": job_plat,
            "account_id": acct_map.get(job_plat) or str(bundle.get("account_id") or "") or default_acct,
            "scheduled_at": schedule_at or str(bundle.get("schedule_at") or ""),
            "state": "planned" if conservative else "queued",
            "payload": job_payload,
        })

    req_body: Dict[str, Any] = {
        "title": batch_title or Path(args.brief_file).stem,
        "schedule_at": schedule_at,
        "force": bool(getattr(args, "force", False)),
        "jobs": jobs_spec,
    }
    if conservative:
        req_body["dag"] = {"mode": "conservative", "require_manual_confirm": True}
    submission = client.submit_publish_jobs(req_body)
    result = {
        "ok": True,
        "manifest_id": compiled.get("manifest_id", ""),
        "conservative": conservative,
        "compiled": compiled,
        "submission": submission,
    }
    _emit(result, as_json=args.json, formatter=_format_publish_submit, out=out)
    return EXIT_OK


def _cmd_publish_list(client: CreatorClient, args: argparse.Namespace, out: IO[str]) -> int:
    data = client.list_publish_jobs(platform=args.platform, state=args.state, limit=args.limit)
    _emit(data, as_json=args.json, formatter=_format_publish_list, out=out)
    return EXIT_OK


def _cmd_publish_detail(client: CreatorClient, args: argparse.Namespace, out: IO[str]) -> int:
    data = client.get_publish_job_detail(args.job_id, platform=args.platform)
    _emit(data, as_json=args.json, formatter=_format_publish_detail, out=out)
    return EXIT_OK


def _cmd_insights_funnel(client: CreatorClient, args: argparse.Namespace, out: IO[str]) -> int:
    funnel = client.get_attribution_funnel(
        platform=args.platform,
        days=args.days,
        episode_id=args.episode_id,
    )
    summary: Optional[Dict[str, Any]] = None
    try:
        summary = client.get_insights_summary(platform=args.platform)
    except CreatorAPIError as exc:
        if exc.status_code != 404:
            raise
    combined: Dict[str, Any] = {
        "ok": True,
        "platform": funnel.get("platform") or args.platform,
        "days": args.days,
        "funnel": funnel,
    }
    if summary is not None:
        combined["summary"] = summary
    _emit(combined, as_json=args.json, formatter=_format_funnel, out=out)
    return EXIT_OK


def _cmd_doctor(client: CreatorClient, args: argparse.Namespace, out: IO[str]) -> int:
    acct_ids = [a.strip() for a in (args.account_ids or "").split(",") if a.strip()] or None
    data = client.run_doctor(
        platform=args.platform,
        account_ids=acct_ids,
        timeout_s=args.timeout_s,
    )
    _emit(data, as_json=args.json, formatter=_format_doctor, out=out)
    return EXIT_OK


def _cmd_demo(client: CreatorClient, args: argparse.Namespace, out: IO[str]) -> int:
    action = args.demo_action
    if action == "seed":
        data = client.demo_seed(reset=False)
    elif action == "reset":
        data = client.demo_seed(reset=True)
    else:
        try:
            data = client.demo_status()
        except CreatorAPIError as exc:
            if exc.status_code != 404:
                raise
            data = _inspect_local_demo_db(getattr(args, "db_path", ""))
    _emit(data, as_json=args.json, formatter=_format_demo, out=out)
    return EXIT_OK


def _add_global_flags(parser: argparse.ArgumentParser, *, suppress_default: bool) -> None:
    d_str = argparse.SUPPRESS if suppress_default else None
    d_bool = argparse.SUPPRESS if suppress_default else False
    parser.add_argument(
        "--base-url",
        default=d_str,
        help=f"控制台服务地址（默认 CREATOR_BASE_URL 或 {DEFAULT_BASE_URL}）",
    )
    parser.add_argument(
        "--token",
        default=d_str,
        help="Scoped PAT（默认读取 CREATOR_PAT，仅通过 Authorization Bearer 头发送）",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        default=d_bool,
        help="输出原始 JSON 便于 Agent 管道解析",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=d_str,
        help=f"HTTP 请求超时秒数（默认 {DEFAULT_TIMEOUT}）",
    )


def build_parser() -> argparse.ArgumentParser:
    global_parent = argparse.ArgumentParser(add_help=False)
    _add_global_flags(global_parent, suppress_default=True)

    parser = argparse.ArgumentParser(
        prog="creator-ctl",
        description="Creator Ops 多平台编排控制台 CLI（面向外部 AI Agent 与开发者）",
    )
    _add_global_flags(parser, suppress_default=False)
    sub = parser.add_subparsers(dest="command", required=True)

    p_health = sub.add_parser("health", parents=[global_parent], help="检查服务健康状态")
    p_health.set_defaults(handler=_cmd_health)

    p_over = sub.add_parser("overview", parents=[global_parent], help="查询全平台或单平台总览")
    p_over.add_argument("--platform", default="all", choices=_OVERVIEW_PLATFORMS, help="目标平台视图")
    p_over.add_argument("--limit", type=int, default=20, help="近期作业/任务条数上限")
    p_over.set_defaults(handler=_cmd_overview)

    p_mf = sub.add_parser("manifest", parents=[global_parent], help="多平台母稿编译与校验")
    mf_sub = p_mf.add_subparsers(dest="manifest_action", required=True)
    p_compile = mf_sub.add_parser("compile", parents=[global_parent], help="编译本地 Markdown 母稿")
    p_compile.add_argument("brief_file", help="本地 Markdown 母稿路径")
    p_compile.add_argument("--platforms", default="", help="逗号分隔目标平台，如 douyin,xiaohongshu")
    p_compile.add_argument("--media-dir", default="", help="可选本地素材目录（自动扫描音视频与封面）")
    p_compile.add_argument("--cover", default="", help="可选封面路径或素材引用")
    p_compile.add_argument("--schedule", default="", help="可选定时发布时间")
    p_compile.add_argument("--publish-type", default="video", help="发布形态：video / image")
    p_compile.set_defaults(handler=_cmd_manifest_compile)

    p_pub = sub.add_parser("publish", parents=[global_parent], help="异步发布作业提交与查询")
    pub_sub = p_pub.add_subparsers(dest="publish_action", required=True)

    p_sub = pub_sub.add_parser("submit", parents=[global_parent], help="编译校验并提交发布作业")
    p_sub.add_argument("brief_file", help="本地 Markdown 母稿路径")
    p_sub.add_argument("--platforms", default="", help="逗号分隔目标平台，如 douyin,xiaohongshu")
    p_sub.add_argument("--schedule", default="", help="可选定时发布时间")
    p_sub.add_argument("--conservative", action="store_true", help="保守模式：落盘 planned 并要求人工确认")
    p_sub.add_argument("--media-dir", default="", help="可选本地素材目录")
    p_sub.add_argument("--cover", default="", help="可选封面路径或素材引用")
    p_sub.add_argument("--publish-type", default="video", help="发布形态：video / image")
    p_sub.add_argument("--account-id", default="", help="默认发布账号 ID")
    p_sub.add_argument("--account-map", default="", help="按平台映射账号，如 douyin=acc1,xiaohongshu=acc2")
    p_sub.add_argument("--force", action="store_true", help="忽略幂等去重强制新建作业")
    p_sub.set_defaults(handler=_cmd_publish_submit)

    p_list = pub_sub.add_parser("list", parents=[global_parent], help="查询发布作业列表")
    p_list.add_argument("--platform", default="all", help="过滤平台（默认 all）")
    p_list.add_argument("--state", default="", help="过滤状态（如 queued / scheduled / published）")
    p_list.add_argument("--limit", type=int, default=50, help="返回条数上限")
    p_list.set_defaults(handler=_cmd_publish_list)

    p_det = pub_sub.add_parser("detail", parents=[global_parent], help="查询单条作业详情与时间线")
    p_det.add_argument("job_id", help="发布作业 ID")
    p_det.add_argument("--platform", default="all", help="可选平台隔离校验")
    p_det.set_defaults(handler=_cmd_publish_detail)

    p_ins = sub.add_parser("insights", parents=[global_parent], help="经营洞察与归因漏斗")
    ins_sub = p_ins.add_subparsers(dest="insights_action", required=True)
    p_fun = ins_sub.add_parser("funnel", parents=[global_parent], help="查询跨平台/单平台归因漏斗与复盘摘要")
    p_fun.add_argument("--platform", default="all", help="目标平台（默认 all）")
    p_fun.add_argument("--days", type=int, default=30, help="观察窗口天数（默认 30）")
    p_fun.add_argument("--episode-id", default="", help="可选指定内容期数 ID")
    p_fun.set_defaults(handler=_cmd_insights_funnel)

    p_doc = sub.add_parser("doctor", parents=[global_parent], help="批量体检托管账号登录态")
    p_doc.add_argument("--platform", default="all", help="目标平台（默认 all）")
    p_doc.add_argument("--account-ids", default="", help="可选逗号分隔账号 ID 列表")
    p_doc.add_argument("--timeout-s", type=float, default=12.0, help="单账号体检超时秒数")
    p_doc.set_defaults(handler=_cmd_doctor)

    p_demo = sub.add_parser("demo", parents=[global_parent], help="隔离演示沙箱管理")
    demo_sub = p_demo.add_subparsers(dest="demo_action", required=True)
    p_ds = demo_sub.add_parser("status", parents=[global_parent], help="查询演示沙箱状态")
    p_ds.add_argument("--db-path", default="", help="可选本地沙箱库路径（仅降级只读检测使用）")
    p_ds.set_defaults(handler=_cmd_demo)
    p_dseed = demo_sub.add_parser("seed", parents=[global_parent], help="初始化隔离演示沙箱")
    p_dseed.set_defaults(handler=_cmd_demo)
    p_drst = demo_sub.add_parser("reset", parents=[global_parent], help="重置隔离演示沙箱")
    p_drst.set_defaults(handler=_cmd_demo)
    return parser


def main(
    argv: Optional[Sequence[str]] = None,
    *,
    transport: Optional[httpx.BaseTransport] = None,
    stdout: Optional[IO[str]] = None,
    stderr: Optional[IO[str]] = None,
) -> int:
    """CLI 主入口，返回标准退出码（0/1/2/3）。"""
    out = stdout if stdout is not None else sys.stdout
    err = stderr if stderr is not None else sys.stderr
    parser = build_parser()
    try:
        args = parser.parse_args(list(argv) if argv is not None else None)
    except SystemExit as exc:
        code = int(exc.code) if isinstance(exc.code, int) else EXIT_VALIDATION_ERROR
        return EXIT_OK if code == 0 else EXIT_VALIDATION_ERROR

    base_url = (args.base_url or os.environ.get("CREATOR_BASE_URL") or DEFAULT_BASE_URL).strip()
    token = (args.token or os.environ.get("CREATOR_PAT") or "").strip()
    timeout = float(args.timeout if args.timeout is not None else DEFAULT_TIMEOUT)

    try:
        with CreatorClient(
            base_url=base_url,
            token=token,
            timeout=timeout,
            transport=transport,
        ) as client:
            return int(args.handler(client, args, out))
    except CreatorAPIError as exc:
        safe_msg = redact_secrets(str(exc), token)
        if getattr(args, "json", False):
            err_obj: Dict[str, Any] = {
                "ok": False,
                "exit_code": exc.exit_code,
                "error": safe_msg,
            }
            if exc.status_code is not None:
                err_obj["status_code"] = exc.status_code
            err.write(json.dumps(err_obj, ensure_ascii=False) + "\n")
        else:
            err.write(f"错误: {safe_msg}\n")
        return exc.exit_code
    except Exception as exc:  # noqa: BLE001
        safe_msg = redact_secrets(f"未预期异常 ({type(exc).__name__}): {exc}", token)
        err.write(f"错误: {safe_msg}\n")
        return EXIT_NETWORK_ERROR


if __name__ == "__main__":
    raise SystemExit(main())
