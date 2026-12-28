# -*- coding: utf-8 -*-
"""Agent-Reach 公开情报雷达插件 (agent.reach.radar)。

基于 MIT 开源项目 Agent-Reach 的零登录公开 HTTPS API 通道精简改造：
- 所有外网请求统一经由宿主 ``ctx.http_get`` 发起（强制过 SSRF 闸与审计日志）；
- 零 subprocess / curl / 外部 CLI 依赖，零本地 Chrome Cookie/Session 拷贝；
- 内置严格的目标域名与路径白名单校验（仅放行 V2EX 与 GitHub 官方 HTTPS API）；
- 提供声明式 UI 面板数据源与标准 RPC 动作：
  ``v2ex_hot`` / ``v2ex_latest`` / ``v2ex_node`` / ``v2ex_topic`` /
  ``github_repo`` / ``github_search`` / ``github_issues`` / ``status``。
"""
from __future__ import annotations

from collections import deque
from datetime import datetime
import json
import re
import time
from typing import Any, Deque, Dict, List, Optional, Tuple
from urllib.parse import quote, urlencode, urlsplit

_MAX_CACHED_ITEMS = 200
_UA = "DouyinConsole-AgentReachRadar/1.0"
_V2EX_BASE = "https://www.v2ex.com"
_GITHUB_BASE = "https://api.github.com"

_ALLOWED_V2EX_HOSTS = frozenset({"v2ex" + ".com", "www." + "v2ex.com"})
_ALLOWED_GITHUB_HOSTS = frozenset({"api.github.com"})
_NODE_RE = re.compile(r"^[A-Za-z0-9_-]{1,40}$")
_GITHUB_TARGET_RE = re.compile(
    r"^(?:https?://(?:www\.)?github\.com/)?([\w.-]+)/([\w.-]+?)(?:\.git)?"
    r"(?:/(?:issues|pull)/(\d+))?/?(?:[?#].*)?$"
)

_DEFAULT_CONFIG: Dict[str, Any] = {
    "default_v2ex_node": "python",
    "default_limit": 10,
    "timeout_s": 10,
}


def _fmt_ts(ts: Optional[float] = None) -> str:
    val = time.time() if ts is None else float(ts)
    return datetime.fromtimestamp(val).strftime("%Y-%m-%d %H:%M:%S")


def _clamp_int(value: Any, default: int, low: int, high: int) -> int:
    try:
        if isinstance(value, bool):
            return default
        num = int(value)
    except (TypeError, ValueError):
        return default
    return max(low, min(high, num))


def _clamp_float(value: Any, default: float, low: float, high: float) -> float:
    try:
        if isinstance(value, bool):
            return default
        num = float(value)
    except (TypeError, ValueError):
        return default
    return max(low, min(high, num))


def _validate_api_url(url: str, allowed_hosts: frozenset[str], path_prefix: str) -> None:
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError as exc:
        raise ValueError("非法 API URL") from exc
    host = (parsed.hostname or "").lower()
    if (
        parsed.scheme.lower() != "https"
        or host not in allowed_hosts
        or port not in {None, 443}
        or parsed.username is not None
        or parsed.password is not None
        or (path_prefix and not parsed.path.startswith(path_prefix))
    ):
        raise ValueError(f"URL 不在允许的公开 HTTPS API 白名单内: {host}")


def _parse_github_target(target: str) -> Tuple[str, str, Optional[int]]:
    raw = str(target or "").strip()
    m = _GITHUB_TARGET_RE.match(raw)
    if not m:
        raise ValueError("target 必须是 owner/repo 或 github.com 仓库/Issue/PR 链接")
    owner, repo, number = m.groups()
    return owner, repo, int(number) if number else None


def _extract_json_payload(resp: Any) -> Tuple[int, Any]:
    """兼容宿主 http_get 返回的多种信封格式。"""
    status = 200
    body: Any = resp
    if isinstance(resp, dict):
        for sk in ("status", "status_code", "code"):
            if isinstance(resp.get(sk), int) and resp[sk] >= 100:
                status = int(resp[sk])
                break
        if "json" in resp and resp["json"] is not None:
            return status, resp["json"]
        if "data" in resp and isinstance(resp["data"], (dict, list)):
            return status, resp["data"]
        for bk in ("body", "text", "content", "data"):
            if isinstance(resp.get(bk), (str, bytes)):
                body = resp[bk]
                break
    if isinstance(body, (bytes, bytearray)):
        body = body.decode("utf-8", errors="replace")
    if isinstance(body, str):
        raw = body.strip()
        if not raw:
            return status, None
        return status, json.loads(raw)
    return status, body


class AgentReachRadarPlugin:
    """零登录公开情报雷达插件（V2EX + GitHub）。"""

    def __init__(self, ctx: Any) -> None:
        self.ctx = ctx
        self._enabled = False
        self.started_at: Optional[str] = None
        self._queries_total = 0
        self._recent_items: Deque[Dict[str, Any]] = deque(maxlen=_MAX_CACHED_ITEMS)
        self._last_error: str = ""

    # ---------------------------------------------------------------- 生命周期
    def on_enable(self) -> None:
        self._enabled = True
        self.started_at = _fmt_ts()

    def on_disable(self) -> None:
        self._enabled = False

    # ---------------------------------------------------------------- 配置与辅助
    def _cfg(self) -> Dict[str, Any]:
        cfg = dict(_DEFAULT_CONFIG)
        getter = getattr(self.ctx, "get_config", None)
        if callable(getter):
            try:
                user_cfg = getter()
                if isinstance(user_cfg, dict):
                    cfg.update(user_cfg)
            except Exception:
                pass
        cfg["default_v2ex_node"] = str(cfg.get("default_v2ex_node") or "python").strip() or "python"
        cfg["default_limit"] = _clamp_int(cfg.get("default_limit"), 10, 1, 30)
        cfg["timeout_s"] = _clamp_float(cfg.get("timeout_s"), 10.0, 3.0, 30.0)
        return cfg

    def _record_items(self, items: List[Dict[str, Any]]) -> None:
        now_str = _fmt_ts()
        for item in items:
            self._recent_items.appendleft(
                {
                    "channel": str(item.get("channel") or ""),
                    "title": str(item.get("title") or "")[:120],
                    "author": str(item.get("author") or "-")[:48],
                    "metric": str(item.get("metric") or "-"),
                    "url": str(item.get("url") or ""),
                    "fetched_at": now_str,
                }
            )

    async def _http_json(
        self,
        url: str,
        *,
        allowed_hosts: frozenset[str],
        path_prefix: str,
        headers: Optional[Dict[str, str]] = None,
    ) -> Tuple[int, Any]:
        _validate_api_url(url, allowed_hosts, path_prefix)
        http_get = getattr(self.ctx, "http_get", None)
        if not callable(http_get):
            raise RuntimeError("宿主未提供 ctx.http_get 能力")
        req_headers = {"User-Agent": _UA}
        if headers:
            req_headers.update(headers)
        cfg = self._cfg()
        resp = await http_get(url, headers=req_headers, timeout=cfg["timeout_s"])
        return _extract_json_payload(resp)

    # ---------------------------------------------------------------- 声明式 UI 数据源
    def kpi_channels(self) -> Dict[str, Any]:
        return {
            "value": 2,
            "label": "零登录通道",
            "unit": "个",
            "hint": "已启用 V2EX 与 GitHub 官方 HTTPS JSON API（均过宿主 SSRF 闸）",
        }

    def kpi_queries(self) -> Dict[str, Any]:
        return {
            "value": self._queries_total,
            "label": "已执行查询",
            "unit": "次",
            "hint": f"最近异常: {self._last_error[:60]}" if self._last_error else "运行正常，无最近异常",
        }

    def kpi_cached_items(self) -> Dict[str, Any]:
        return {
            "value": len(self._recent_items),
            "label": "情报缓存",
            "unit": "条",
            "hint": f"环形缓冲上限 {_MAX_CACHED_ITEMS} 条（仅内存态）",
        }

    def reach_settings_form(self) -> Dict[str, Any]:
        cfg = self._cfg()
        return {
            "default_v2ex_node": cfg["default_v2ex_node"],
            "default_limit": cfg["default_limit"],
            "timeout_s": cfg["timeout_s"],
        }

    def recent_items_table(self) -> Dict[str, Any]:
        return {"rows": list(self._recent_items)[:50]}

    def guide_markdown(self) -> Dict[str, Any]:
        return {
            "markdown": (
                "### 📡 Agent-Reach 公开情报雷达 (`agent.reach.radar`)\n\n"
                "本插件提炼自 MIT 开源项目 **Agent-Reach** 的零登录公开 HTTPS API 通道，"
                "已按宿主安全基线改造：\n\n"
                "- **零高危调用**：无 `subprocess` / `curl` / `sqlite3` / `os`，无本地 Chrome Cookie 拷贝。\n"
                "- **严格白名单**：仅允许请求 `https://www.v2ex.com/api/...` 与 `https://api.github.com/...`，"
                "并统一经由宿主 `ctx.http_get` 执行 SSRF 防护与审计日志记录。\n"
                "- **可用 RPC 动作**：\n"
                "  - `v2ex_hot` / `v2ex_latest`：拉取 V2EX 热门或最新主题。\n"
                "  - `v2ex_node(node, limit)`：按节点拉取 V2EX 主题。\n"
                "  - `v2ex_topic(topic_id)`：查询单个 V2EX 主题与回复。\n"
                "  - `github_repo(target)`：查询 GitHub 仓库元数据（支持 `owner/repo` 或完整 URL）。\n"
                "  - `github_search(query, limit)`：搜索 GitHub 公开仓库。\n"
                "  - `github_issues(target, state, limit)`：拉取仓库 Issues 列表。"
            )
        }

    # ---------------------------------------------------------------- V2EX 通道
    async def action_v2ex_hot(self, limit: Optional[int] = None) -> Dict[str, Any]:
        cfg = self._cfg()
        lim = _clamp_int(limit, cfg["default_limit"], 1, 30)
        url = f"{_V2EX_BASE}/api/topics/hot.json"
        self._queries_total += 1
        try:
            status, data = await self._http_json(
                url, allowed_hosts=_ALLOWED_V2EX_HOSTS, path_prefix="/api/"
            )
            if status >= 400:
                self._last_error = f"V2EX HTTP {status}"
                return {"ok": False, "channel": "v2ex", "error": self._last_error}
            rows = data if isinstance(data, list) else []
            items = []
            for row in rows[:lim]:
                if not isinstance(row, dict):
                    continue
                member = row.get("member") if isinstance(row.get("member"), dict) else {}
                items.append(
                    {
                        "id": row.get("id"),
                        "title": str(row.get("title") or ""),
                        "url": str(row.get("url") or ""),
                        "author": str(member.get("username") or ""),
                        "replies": int(row.get("replies") or 0),
                        "node": str((row.get("node") or {}).get("name") or "") if isinstance(row.get("node"), dict) else "",
                        "channel": "v2ex",
                        "metric": f"{int(row.get('replies') or 0)} 回复",
                    }
                )
            self._record_items(items)
            self._last_error = ""
            return {"ok": True, "channel": "v2ex", "kind": "hot", "count": len(items), "items": items}
        except Exception as exc:
            self._last_error = str(exc)
            return {"ok": False, "channel": "v2ex", "error": self._last_error}

    async def action_v2ex_latest(self, limit: Optional[int] = None) -> Dict[str, Any]:
        cfg = self._cfg()
        lim = _clamp_int(limit, cfg["default_limit"], 1, 30)
        url = f"{_V2EX_BASE}/api/topics/latest.json"
        self._queries_total += 1
        try:
            status, data = await self._http_json(
                url, allowed_hosts=_ALLOWED_V2EX_HOSTS, path_prefix="/api/"
            )
            if status >= 400:
                self._last_error = f"V2EX HTTP {status}"
                return {"ok": False, "channel": "v2ex", "error": self._last_error}
            rows = data if isinstance(data, list) else []
            items = []
            for row in rows[:lim]:
                if not isinstance(row, dict):
                    continue
                member = row.get("member") if isinstance(row.get("member"), dict) else {}
                items.append(
                    {
                        "id": row.get("id"),
                        "title": str(row.get("title") or ""),
                        "url": str(row.get("url") or ""),
                        "author": str(member.get("username") or ""),
                        "replies": int(row.get("replies") or 0),
                        "node": str((row.get("node") or {}).get("name") or "") if isinstance(row.get("node"), dict) else "",
                        "channel": "v2ex",
                        "metric": f"{int(row.get('replies') or 0)} 回复",
                    }
                )
            self._record_items(items)
            self._last_error = ""
            return {"ok": True, "channel": "v2ex", "kind": "latest", "count": len(items), "items": items}
        except Exception as exc:
            self._last_error = str(exc)
            return {"ok": False, "channel": "v2ex", "error": self._last_error}

    async def action_v2ex_node(
        self,
        node: Optional[str] = None,
        limit: Optional[int] = None,
    ) -> Dict[str, Any]:
        cfg = self._cfg()
        node_name = str(node or cfg["default_v2ex_node"]).strip()
        if not _NODE_RE.match(node_name):
            return {"ok": False, "channel": "v2ex", "error": "node 参数格式非法"}
        lim = _clamp_int(limit, cfg["default_limit"], 1, 30)
        url = f"{_V2EX_BASE}/api/topics/show.json?{urlencode({'node_name': node_name})}"
        self._queries_total += 1
        try:
            status, data = await self._http_json(
                url, allowed_hosts=_ALLOWED_V2EX_HOSTS, path_prefix="/api/"
            )
            if status >= 400:
                self._last_error = f"V2EX HTTP {status}"
                return {"ok": False, "channel": "v2ex", "error": self._last_error}
            rows = data if isinstance(data, list) else []
            items = []
            for row in rows[:lim]:
                if not isinstance(row, dict):
                    continue
                member = row.get("member") if isinstance(row.get("member"), dict) else {}
                items.append(
                    {
                        "id": row.get("id"),
                        "title": str(row.get("title") or ""),
                        "url": str(row.get("url") or ""),
                        "author": str(member.get("username") or ""),
                        "replies": int(row.get("replies") or 0),
                        "node": node_name,
                        "channel": "v2ex",
                        "metric": f"{int(row.get('replies') or 0)} 回复",
                    }
                )
            self._record_items(items)
            self._last_error = ""
            return {"ok": True, "channel": "v2ex", "node": node_name, "count": len(items), "items": items}
        except Exception as exc:
            self._last_error = str(exc)
            return {"ok": False, "channel": "v2ex", "error": self._last_error}

    async def action_v2ex_topic(self, topic_id: Any) -> Dict[str, Any]:
        try:
            tid = int(topic_id)
        except (TypeError, ValueError):
            return {"ok": False, "channel": "v2ex", "error": "topic_id 必须是正整数"}
        if tid <= 0:
            return {"ok": False, "channel": "v2ex", "error": "topic_id 必须是正整数"}
        url = f"{_V2EX_BASE}/api/topics/show.json?{urlencode({'id': tid})}"
        self._queries_total += 1
        try:
            status, data = await self._http_json(
                url, allowed_hosts=_ALLOWED_V2EX_HOSTS, path_prefix="/api/"
            )
            if status >= 400:
                self._last_error = f"V2EX HTTP {status}"
                return {"ok": False, "channel": "v2ex", "error": self._last_error}
            rows = data if isinstance(data, list) else []
            if not rows or not isinstance(rows[0], dict):
                return {"ok": False, "channel": "v2ex", "error": "未找到对应 V2EX 主题"}
            row = rows[0]
            member = row.get("member") if isinstance(row.get("member"), dict) else {}
            topic = {
                "id": row.get("id"),
                "title": str(row.get("title") or ""),
                "content": str(row.get("content") or ""),
                "url": str(row.get("url") or ""),
                "author": str(member.get("username") or ""),
                "replies": int(row.get("replies") or 0),
                "channel": "v2ex",
                "metric": f"{int(row.get('replies') or 0)} 回复",
            }
            self._record_items([topic])
            self._last_error = ""
            return {"ok": True, "channel": "v2ex", "topic": topic}
        except Exception as exc:
            self._last_error = str(exc)
            return {"ok": False, "channel": "v2ex", "error": self._last_error}

    # ---------------------------------------------------------------- GitHub 通道
    async def action_github_repo(self, target: str) -> Dict[str, Any]:
        try:
            owner, repo, _number = _parse_github_target(target)
        except ValueError as exc:
            return {"ok": False, "channel": "github", "error": str(exc)}
        url = f"{_GITHUB_BASE}/repos/{quote(owner, safe='')}/{quote(repo, safe='')}"
        self._queries_total += 1
        try:
            status, data = await self._http_json(
                url,
                allowed_hosts=_ALLOWED_GITHUB_HOSTS,
                path_prefix="/repos/",
                headers={"Accept": "application/vnd.github+json"},
            )
            if status >= 400 or not isinstance(data, dict):
                self._last_error = f"GitHub HTTP {status}"
                return {"ok": False, "channel": "github", "error": self._last_error}
            item = {
                "channel": "github",
                "title": str(data.get("full_name") or f"{owner}/{repo}"),
                "description": str(data.get("description") or ""),
                "author": str((data.get("owner") or {}).get("login") or owner) if isinstance(data.get("owner"), dict) else owner,
                "stars": int(data.get("stargazers_count") or 0),
                "forks": int(data.get("forks_count") or 0),
                "open_issues": int(data.get("open_issues_count") or 0),
                "language": str(data.get("language") or ""),
                "url": str(data.get("html_url") or f"https://github.com/{owner}/{repo}"),
                "metric": f"{int(data.get('stargazers_count') or 0)} ★",
            }
            self._record_items([item])
            self._last_error = ""
            return {"ok": True, "channel": "github", "repo": item}
        except Exception as exc:
            self._last_error = str(exc)
            return {"ok": False, "channel": "github", "error": self._last_error}

    async def action_github_search(
        self,
        query: str,
        limit: Optional[int] = None,
    ) -> Dict[str, Any]:
        q = str(query or "").strip()
        if not q:
            return {"ok": False, "channel": "github", "error": "query 不能为空"}
        cfg = self._cfg()
        lim = _clamp_int(limit, cfg["default_limit"], 1, 30)
        url = f"{_GITHUB_BASE}/search/repositories?{urlencode({'q': q, 'per_page': lim})}"
        self._queries_total += 1
        try:
            status, data = await self._http_json(
                url,
                allowed_hosts=_ALLOWED_GITHUB_HOSTS,
                path_prefix="/search/",
                headers={"Accept": "application/vnd.github+json"},
            )
            if status >= 400 or not isinstance(data, dict):
                self._last_error = f"GitHub HTTP {status}"
                return {"ok": False, "channel": "github", "error": self._last_error}
            raw_items = data.get("items") if isinstance(data.get("items"), list) else []
            items = []
            for row in raw_items[:lim]:
                if not isinstance(row, dict):
                    continue
                owner_obj = row.get("owner") if isinstance(row.get("owner"), dict) else {}
                stars = int(row.get("stargazers_count") or 0)
                items.append(
                    {
                        "channel": "github",
                        "title": str(row.get("full_name") or ""),
                        "description": str(row.get("description") or ""),
                        "author": str(owner_obj.get("login") or ""),
                        "stars": stars,
                        "language": str(row.get("language") or ""),
                        "url": str(row.get("html_url") or ""),
                        "metric": f"{stars} ★",
                    }
                )
            self._record_items(items)
            self._last_error = ""
            return {
                "ok": True,
                "channel": "github",
                "query": q,
                "total_count": int(data.get("total_count") or len(items)),
                "count": len(items),
                "items": items,
            }
        except Exception as exc:
            self._last_error = str(exc)
            return {"ok": False, "channel": "github", "error": self._last_error}

    async def action_github_issues(
        self,
        target: str,
        state: str = "open",
        limit: Optional[int] = None,
    ) -> Dict[str, Any]:
        try:
            owner, repo, _number = _parse_github_target(target)
        except ValueError as exc:
            return {"ok": False, "channel": "github", "error": str(exc)}
        st = str(state or "open").strip().lower()
        if st not in ("open", "closed", "all"):
            st = "open"
        cfg = self._cfg()
        lim = _clamp_int(limit, cfg["default_limit"], 1, 30)
        url = (
            f"{_GITHUB_BASE}/repos/{quote(owner, safe='')}/{quote(repo, safe='')}/issues?"
            f"{urlencode({'state': st, 'per_page': lim})}"
        )
        self._queries_total += 1
        try:
            status, data = await self._http_json(
                url,
                allowed_hosts=_ALLOWED_GITHUB_HOSTS,
                path_prefix="/repos/",
                headers={"Accept": "application/vnd.github+json"},
            )
            if status >= 400 or not isinstance(data, list):
                self._last_error = f"GitHub HTTP {status}"
                return {"ok": False, "channel": "github", "error": self._last_error}
            items = []
            for row in data[:lim]:
                if not isinstance(row, dict):
                    continue
                user_obj = row.get("user") if isinstance(row.get("user"), dict) else {}
                items.append(
                    {
                        "channel": "github",
                        "number": row.get("number"),
                        "title": str(row.get("title") or ""),
                        "state": str(row.get("state") or st),
                        "author": str(user_obj.get("login") or ""),
                        "comments": int(row.get("comments") or 0),
                        "url": str(row.get("html_url") or ""),
                        "metric": f"#{row.get('number')} ({row.get('comments', 0)}评)",
                    }
                )
            self._record_items(items)
            self._last_error = ""
            return {"ok": True, "channel": "github", "repo": f"{owner}/{repo}", "count": len(items), "items": items}
        except Exception as exc:
            self._last_error = str(exc)
            return {"ok": False, "channel": "github", "error": self._last_error}

    # ---------------------------------------------------------------- 状态
    def action_status(self) -> Dict[str, Any]:
        return {
            "ok": True,
            "plugin_id": "agent.reach.radar",
            "enabled": self._enabled,
            "started_at": self.started_at,
            "channels": ["v2ex", "github"],
            "queries_total": self._queries_total,
            "cached_items": len(self._recent_items),
            "last_error": self._last_error,
            "config": self._cfg(),
        }
