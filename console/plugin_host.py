# -*- coding: utf-8 -*-
"""P4 插件宿主: 发现 -> 校验 -> 加载 -> 订阅 -> 权限 -> UI, 一个插件一条独立生命线。

为什么这样切
------------
插件是第三方代码, 与宿主同进程。所以整套设计围绕三件事:

1. **崩了不能拖垮宿主** —— 每个插件一个 ``asyncio.Task``, 挂在既有的
   ``TaskSupervisor`` 上 (退避重启 + 重启预算熔断 + ``event_log`` 审计), 沿用
   采集房间已经验证过的那套机制, 不再另造一套。
2. **拿不到没声明的能力** —— 插件拿到的是 :class:`PluginContext`, 它只暴露一组
   受限方法 (读设置/发事件/调 LLM/发 HTTP/查库...), 每个方法背后是一道权限闸门。
   宿主对象、Store 连接、Cookie 物料一律不外送。
3. **出错要看得见** —— 加载失败、崩溃、被拒绝的权限全部写 ``event_log`` 并发布
   ``plugin.state`` 事件, 另在 ``/api/plugins/{id}/health`` 暴露计数。

清单校验放在 ``plugin_manifest`` (纯函数), UI 组装放在 ``plugin_ui``, 事件总线放在
``events``。本模块只负责"把三者接起来 + 生命周期管理"。

插件写法
--------
``entrypoint`` 可以是:

* ``plugin.py``      —— 相对文件, 独立模块
* ``pkg.mod``        —— 点分模块, 宿主给插件目录套一个合成包, 支持插件内部相对导入
* ``pkg.mod:Factory``—— 显式指定入口属性

入口属性可以是模块 (直接当插件对象)、类 (``inst = Cls(ctx)``)、或工厂函数
(``obj = factory(ctx)``); 返回协程就 await。探测顺序是
``:attr`` (若清单指定) > ``setup`` > ``create_plugin`` > ``create`` > ``Plugin`` >
``plugin`` > 模块本身。生命周期钩子全部可选: ``on_load`` ``on_enable``
``on_disable`` ``on_unload``, 同步异步都认。
长驻任务用 ``run`` / ``main`` / ``loop`` (async 最佳); 没有这些钩子的插件也会被
托管成一条任务, 只是空转到被停止为止。
事件回调命名约定: ``room.sample`` -> ``on_room_sample``; 找不到就回落到
``on_event(event)``。

安全模型
--------
``plugins.full_trust=false`` (默认): 插件只能用 manifest 里**显式声明**的权限,
未声明一律抛 :class:`PluginPermissionError` 并写审计。
``plugins.full_trust=true``: 跳过声明校验, 但**高危动作依然要过 context 统一入口**
(所以照常审计照常计数), 且 ``write:store`` 仍受 ``security.allow_write`` 总开关约束,
``settings:write`` 永不允许改 ``security.*``、``plugins.full_trust`` 与
IM/评论 AI 真发开关、插件安装面 (见 ``PROTECTED_SETTINGS``)。
解包 zip 时逐条检查条目路径, 拒绝 ``..``/绝对路径/符号链接/盘符, 双保险。

设计取舍
--------
* **不做真沙箱**。同进程 Python 插件在理论上能 ``import os`` 绕过一切, 进程级沙箱
  (``plugins.sandbox_timeout_s`` / ``sandbox_mem_mb``) 当前只是配置位没有执行器。
  因此这里的承诺是"**能力收口 + 全程可审计**", 不是"恶意代码防御"。真隔离需要
  子进程/容器, 已列为已知限制。
* **任务挂在共享 TaskSupervisor 上** 而不是自建监管器: 重启计数/熔断逻辑只有一份,
  插件故障还会出现在 ``/api/runtime/status`` 里, 运维视图统一。
* **事件回调抛异常不重启插件**。一次告警处理失败就重启整个插件会让插件更难推理;
  事件回调错误单独计数 + 审计 (``plugin.handler_error``), 只有长驻任务 ``run`` 抛出
  才算"崩溃"并走退避重启。
* **插件配置存在 settings 表** (``plugin_config.<plugin_id>``), 不新建表, 复用既有的
  热更新与审计。
"""
from __future__ import annotations

import asyncio
import importlib
import importlib.util
import inspect
import ipaddress
import json
import os
import re
import shutil
import socket
import sys
import time
import types
import zipfile
from pathlib import Path
from typing import (Any, Awaitable, Callable, Dict, List, Optional, Sequence,
                    Set, Tuple)
from urllib.parse import urlparse

from . import netguard
from . import plugin_ui as pui
from . import plugin_isolation as piso
from .events import Event, EventBus, known_event
from .plugin_manifest import (ID_RE, PERMISSIONS, PLATFORM_VERSION,
                              ManifestError, PROTECTED_SETTINGS, Validation,
                              is_dangerous, normalize_plugin_platforms,
                              permission_catalog, validate_manifest)

REPO_ROOT = Path(__file__).resolve().parent.parent
MANIFEST_NAME = "manifest.json"
HOOKS = ("on_load", "on_enable", "on_disable", "on_unload")
RUN_HOOKS = ("run", "main", "loop")
ENTRY_CANDIDATES = ("setup", "create_plugin", "create", "Plugin", "plugin")


# ====================================================================== 错误
class PluginError(RuntimeError):
    """插件相关运行期错误。"""


class PluginLoadError(PluginError):
    """加载失败 (文件缺失/导入异常/入口不合法)。"""


class PluginPermissionError(PermissionError):
    """插件使用了未声明 (或被闸门禁止) 的能力。"""

    def __init__(self, plugin_id: str, permission: str,
                 action: str = "", reason: str = ""):
        self.plugin_id = plugin_id
        self.permission = permission
        self.action = action
        self.reason = reason
        msg = "插件 %s 未声明权限 %s" % (plugin_id, permission)
        if action:
            msg += " (动作: %s)" % action
        if reason:
            msg += "; " + reason
        super().__init__(msg)


# ====================================================================== 小工具
async def call_maybe_await(fn: Callable, *args: Any, **kwargs: Any) -> Any:
    """统一同步/异步插件写法: 调用后如果是 awaitable 就 await 掉。"""
    r = fn(*args, **kwargs)
    if inspect.isawaitable(r):
        r = await r
    return r


def _sig_params(fn: Callable) -> List[inspect.Parameter]:
    try:
        return list(inspect.signature(fn).parameters.values())
    except (TypeError, ValueError):
        return []


def wants_ctx(fn: Callable) -> bool:
    """判断插件方法是否想接收 ctx (按位置参数表判断, 不靠 try/except 猜)。"""
    for p in _sig_params(fn):
        if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD):
            return True
        if p.kind == p.VAR_POSITIONAL:
            return True
    return False


def _resolved_ips_ok(host: str) -> Tuple[bool, str]:
    """解析域名并校验解析出的每个 IP 都在公网段。

    这是 **DNS rebinding** 的第二道闸: 字面 IP 判定挡不住
    ``http://evil.example.com/`` 这种解析到 127.0.0.1 的域名。

    (P2-15 委托) 网段黑名单已统一收敛到 :mod:`netguard`; 本函数保留签名与
    拒绝语义不变, 现有调用方与测试 (mock socket.getaddrinfo 打在全局
    socket 模块上) 无感知。

    ⚠ 仍有 TOCTOU 窗口: 校验用的是**这次**的解析结果, 而实际连接
    时底层客户端可能**再解析一次** (DNS TTL 过期 / 轮换负载均衡)。
    plugin_host 侧的兜底是连接后 peer IP 复检 (见 ``_peer_addr_ok``),
    彻底解决需要"解析 → 校验 → 用该 IP 直连 (Host/SNI 单独带)"
    或出口代理 + 网络层 ACL。
    """
    return netguard.resolved_ips_ok(host)


def _host_permissions_ok(url: str, resolve_dns: bool = True
                          ) -> Tuple[bool, str]:
    """插件发 HTTP 的 SSRF 闸: 只放行 http(s), 拒绝内网地址。

    两道闸:
      1. **字面 IP 判定** —— 直接写 IP 的探测 (169.254.169.254 /
         127.0.0.1 / 10.x / ::1 这类云元数据与内网地址) 全拒;
      2. **DNS 解析后校验** (resolve_dns=True) —— 域名解析到私网/回环
         一律拒绝, 堵住 DNS rebinding。

    (P2-15 委托) IP 级黑名单 (含 NAT64 / IPv4-mapped / CGNAT) 统一收敛到
    :mod:`netguard`, 这里只保留 URL 形态判定 (scheme / 主机名 / localhost
    别名) 与两道闸的编排。

    ⚠ 残留风险: 第 2 道闸仍有 TOCTOU 窗口 (校验用的解析结果与实际
    连接时的解析结果可能不同)。plugin_host 侧以连接后 peer IP 复检兜底
    (``_peer_addr_ok``); 彻底解决需要"解析 → 校验 → 用该 IP 直连"或
    出口代理 + 网络层 ACL。
    """
    try:
        u = urlparse(url)
    except Exception:
        return False, "URL 无法解析"
    if u.scheme not in ("http", "https"):
        return False, "只允许 http/https"
    host = (u.hostname or "").lower()
    if not host:
        return False, "缺少主机名"
    if host in ("localhost", "localhost.localdomain"):
        return False, "拒绝访问 localhost"
    # SEC-30: 增加端口限制，禁止访问敏感高危服务端口
    try:
        port = u.port
    except ValueError:
        return False, "URL 端口非法"
    if port is not None:
        _BLOCKED_PORTS = {21, 22, 23, 25, 53, 110, 135, 137, 138, 139, 143, 445, 1433, 1521, 3306, 3389, 5432, 6379, 11211, 27017, 28017}
        if port in _BLOCKED_PORTS:
            return False, f"拒绝访问敏感端口 {port}"
    lit = netguard.literal_ip_ok(host)
    if lit is not None:
        return lit                              # 字面 IP, 直接按黑名单判
    if resolve_dns:
        return netguard.resolved_ips_ok(host)   # 非 IP 字面量 → DNS 校验
    return True, ""


_SELECT_PREFIXES = ("select", "with")

# 写语句关键字表, 按**词边界**匹配。
# 为什么不能按 "update " 这种带尾空格的子串匹配: SQLite 允许用任意空白
# (换行/制表符/回车) 当关键字分隔符, 所以 "WITH c AS (SELECT 1) UPDATE\nt SET a=9"
# 会整条从子串匹配的缝里钻过去 —— 实测真的改写了数据 (只读权限拿到了写库能力)。
# 词边界同时保证 last_update / created_at 这类正常列名不会被误伤。
#
# 覆盖的写语义: INSERT / UPDATE / DELETE / DROP / ALTER / CREATE / REPLACE /
# VACUUM / ATTACH / DETACH / PRAGMA / ANALYZE / REINDEX。
#   - INSERT OR REPLACE 由 insert 覆盖, REPLACE INTO 由 replace 覆盖;
#   - PRAGMA 能改库 (PRAGMA user_version=1 / journal_mode=WAL);
#   - ANALYZE 写 sqlite_stat1, REINDEX 重建索引, 都是写;
#   - DETACH 单独看无害, 但和 ATTACH 是一对, 一起挡;
#   - VACUUM 会重写整个库文件。
# P1-5 (2026-11-06) 追加: load_extension / writefile / readfile /
# fts3_tokenizer —— 这四个是**函数**而非语句关键字, 见下面的函数黑名单。
# 注: 这些词在 SQLite 里大多不是保留字 (能当列名), 所以"后面紧跟 (" 的函数调用
# 形态 (最常见的是 replace(x,y,z)) 要放行 —— 语句关键字后面永远不会跟 "("。
_SQL_WRITE_RE = re.compile(
    r"(?i)\b(?:insert|update|delete|drop|alter|create|replace|vacuum|attach"
    r"|detach|pragma|analyze|reindex"
    r"|load_extension|writefile|readfile|fts3_tokenizer)\b")

# P1-5 函数黑名单: 这些词在 SELECT 里只会以函数调用形态出现 (后面必然跟
# "("), 而 _read_only_sql 对"词 + (" 一律按函数放行 —— 只加进 _SQL_WRITE_RE
# 会被这个豁免分支放过去。所以必须单独立名单, 凡命中即拒, 不管后面跟不跟 "(":
#   load_extension  加载任意 .dll/.so (同进程任意代码执行的直接原语);
#   writefile       把字节写进任意路径 (SQLite CLI 扩展函数);
#   readfile        读任意路径内容并回显;
#   fts3_tokenizer  注册/读取 tokenizer 指针, 历史上是著名的 sqlite 内存
#                   破坏入口 (CVE-2015-3414 一族)。
_SQL_FORBIDDEN_FUNCS = frozenset({
    "load_extension", "writefile", "readfile", "fts3_tokenizer",
})

# CRIT-03: 非管理员租户插件 read:store 允许查询的业务表显式白名单
# (全部经核验均包含 owner_id 或 account_id 列, 并受 _rewrite_tenant_sql 强隔离;
#  排除 users/settings/audit_logs/accounts/llm_*/ds_web_sessions/im_messages/
#  event_log/user_plugins/plugins/plugin_policies/ai_chat_*/driver_leads/
#  outbound_*/ad_slots/self_products/sqlite_* 等系统与敏感表)
_PLUGIN_SAFE_TABLES = frozenset({
    "danmaku",
    "gift_events",
    "live_gifts",
    "room_samples",
    "room_1m",
    "rank_snapshots",
    "lottery_snapshots",
    "live_moderators",
    "live_lottery_log",
    "live_autodm_log",
    "recording_library",
    "followed_anchors",
    "anchor_live_sessions",
    "my_content",
    "aweme_stats",
    "user_profiles",
    "library_items",
    "user_batch_tasks",
    "user_batch_results",
    "lead_campaigns",
    "lead_captures",
    "ai_reports",
    "comment_ai_targets",
    "comment_ai_jobs",
    "im_conversations",
    "im_auto_replies",
    "im_reply_log",
    "collection_tasks",
    "cursors",
    "auto_edit_projects",
    "auto_edit_jobs",
})

# CRIT-06: read_setting 禁止插件读取的敏感键片段
_SENSITIVE_SETTING_FRAGMENTS = (
    "secret", "token", "password", "passwd", "api_key", "apikey",
    "private_key", "cookie", "credential",
)

# 官方插件通过安全门面读 IM 发信闸门设置时仅允许的键白名单
_IM_GATE_ALLOWED_SETTINGS = frozenset({
    "security.allow_write",
    "security.allow_order",
    "im.kill_switch",
    "im.mode",
    "im.allow_protocol_send",
    "im.rate_limit_per_min",
    "im.daily_limit",
    "im.require_human_confirm",
    "im.inject_guard",
})


def _unquote_sql_ident(text: str) -> str:
    if len(text) >= 2:
        if text[0] == '"' and text[-1] == '"':
            return text[1:-1].replace('""', '"')
        if text[0] == "`" and text[-1] == "`":
            return text[1:-1].replace("``", "`")
        if text[0] == "[" and text[-1] == "]":
            return text[1:-1]
    return text


def _make_store_authorizer(
    allowed_tables: Optional[frozenset],
    denied_reasons: List[str],
):
    """构造 SQLite 连接级只读 Authorizer (CRIT-03 纵深防御)。"""
    import sqlite3

    def _auth(action: int, arg1: Optional[str], arg2: Optional[str],
              arg3: Optional[str], _arg4: Optional[str]) -> int:
        if action == sqlite3.SQLITE_SELECT:
            return sqlite3.SQLITE_OK
        if action == sqlite3.SQLITE_READ:
            if arg3 not in (None, "", "main"):
                denied_reasons.append(f"禁止访问非主数据库 '{arg3}'")
                return sqlite3.SQLITE_DENY
            if not arg1:
                return sqlite3.SQLITE_OK
            tbl = str(arg1).lower()
            if tbl.startswith("pragma_"):
                denied_reasons.append(f"禁止访问 PRAGMA 虚表 '{tbl}'")
                return sqlite3.SQLITE_DENY
            if allowed_tables is not None and tbl not in allowed_tables:
                denied_reasons.append(f"禁止非管理员租户查询非白名单表 '{tbl}'")
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK
        if action == sqlite3.SQLITE_FUNCTION:
            fn = str(arg2 or "").lower()
            if fn in _SQL_FORBIDDEN_FUNCS or fn.startswith("pragma_"):
                denied_reasons.append(f"禁止调用高危 SQL 函数 '{fn}'")
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK
        denied_reasons.append(f"read:store 拒绝非只读 SQL 操作 (code={action})")
        return sqlite3.SQLITE_DENY

    return _auth


def _sql_tokens(sql: str) -> List[Tuple[str, str]]:
    """按 SQLite 自己的词法把 SQL 切成 (kind, text) 序列。

    kind: "word" 标识符/关键字, "num" 数字, "punct" 标点, "lit" 字符串/带引号标识符。

    为什么自己切: 闸门要判断的是"SQLite 真正会当成语句关键字执行的 token"。
    注释和字符串里的 update 只是文本, 不是语句 —— 旧实现把注释标记替换成空格
    再按子串找关键字, 于是既漏 (注释替换后残留的正文仍可能被当关键字, 真关键字
    也可能连同注释一起被吞掉) 又误伤 (字符串里的 'delete' 也被当成写语句)。
    这里严格对齐 SQLite 词法:
      * ``--`` 行注释到行尾 (SQLite 不要求 -- 后有空格);
      * ``/* */`` 块注释到**首个** ``*/`` (SQLite 不支持嵌套), 未闭合则吃到结尾;
      * ``'...'`` 字符串 (内部 ``''`` 是转义的单引号);
      * ``"..."`` / `` `...` `` / ``[...]`` 带引号标识符;
      * 数字只吃数字和点, 后面的字母单独成词 —— 宁可多切, 不可少切 (少切会漏关键字)。
    """
    out: List[Tuple[str, str]] = []
    i, n = 0, len(sql)
    while i < n:
        ch = sql[i]
        if ch.isspace():
            i += 1
            continue
        if ch == "-" and sql.startswith("--", i):
            j = sql.find("\n", i)
            i = n if j < 0 else j
            continue
        if ch == "/" and sql.startswith("/*", i):
            j = sql.find("*/", i + 2)
            i = n if j < 0 else j + 2
            continue
        if ch == "'" or ch == '"' or ch == "`":
            j = i + 1
            while j < n:
                if sql[j] == ch:
                    # 成对出现是转义 (SQLite 里 '' 表示一个引号)
                    if j + 1 < n and sql[j + 1] == ch:
                        j += 2
                        continue
                    j += 1
                    break
                j += 1
            out.append(("lit", sql[i:j]))
            i = j
            continue
        if ch == "[":
            j = sql.find("]", i + 1)
            j = n if j < 0 else j + 1
            out.append(("lit", sql[i:j]))
            i = j
            continue
        if ch.isalpha() or ch == "_":
            j = i + 1
            while j < n and (sql[j].isalnum() or sql[j] in "_$"):
                j += 1
            out.append(("word", sql[i:j]))
            i = j
            continue
        if ch.isdigit():
            j = i
            while j < n and (sql[j].isdigit() or sql[j] == "."):
                j += 1
            out.append(("num", sql[i:j]))
            i = j
            continue
        out.append(("punct", ch))
        i += 1
    return out


def _read_only_sql(sql: str) -> Tuple[bool, str]:
    """read:store 只放行单条 SELECT/WITH, 挡住多语句与写操作。

    (2026-11 加固) 旧实现按"关键字 + 尾空格"子串匹配, 而 SQLite 允许用任意
    空白分隔关键字, 于是 "WITH c AS (SELECT 1) UPDATE\\nt SET a=9" 能整条穿过
    闸门并真的改写数据 —— 只读权限因此拿到了写库能力。现在改成按词边界匹配,
    并先按 SQLite 词法切 token, 注释/字符串里的同名词不再误伤。
    """
    toks = _sql_tokens(sql or "")
    words = [t.lower() for k, t in toks if k == "word"]
    if not words:
        return False, "SQL 为空"
    head = words[0]
    if head not in _SELECT_PREFIXES:
        return False, "read:store 只允许 SELECT/WITH, 收到 %r" % head
    semis = [i for i, (k, t) in enumerate(toks) if k == "punct" and t == ";"]
    if len(semis) > 1 or (semis and semis[0] != len(toks) - 1):
        return False, "不允许多语句"
    for i, (kind, text) in enumerate(toks):
        if kind == "lit" and text and text[0] in ('"', "`", "["):
            ident_l = _unquote_sql_ident(text).lower()
            if ident_l.startswith("pragma_"):
                return False, "read:store 拒绝 PRAGMA 虚表/函数 %r" % ident_l
            if ident_l in _SQL_FORBIDDEN_FUNCS:
                return False, "read:store 拒绝危险函数 %r" % ident_l
            continue
        if kind != "word":
            continue
        word_l = text.lower()
        if word_l.startswith("pragma_"):
            return False, "read:store 拒绝 PRAGMA 虚表/函数 %r" % word_l
        if word_l in _SQL_FORBIDDEN_FUNCS:
            # P1-5: 危险函数即使以调用形态 (后跟 "(") 出现也拒 —— 函数豁免
            # 分支只该救 replace(x,y,z) 这类无害函数, 不该救 load_extension。
            return False, "read:store 拒绝危险函数 %r" % word_l
        if not _SQL_WRITE_RE.fullmatch(text):
            continue
        # 后面紧跟 "(" 的是函数调用 (如 replace(x,y,z)), 不是写语句关键字
        nxt = toks[i + 1][1] if i + 1 < len(toks) else ""
        if nxt == "(":
            continue
        return False, "read:store 拒绝写关键字 %r" % word_l
    return True, ""


# ====================================================================== Context
class PluginContext:
    """插件访问宿主能力的**唯一**入口。

    宿主对象、Store 连接、账号凭据一律不下发。插件拿到的只有这里这些受限方法,
    每个方法背后都过 :meth:`require` 权限闸门, 高危动作还要再过 ``security.*``
    总开关。写 ``security.*`` / ``plugins.full_trust`` 在任何信任模式下都被硬拒绝。
    """

    #: 方法 -> 所需权限 (``log`` / ``store_event`` / ``audit_extra`` 无需权限:
    #: 前两者只写审计事件流, 受 ``security.allow_write`` 总闸约束)
    CAPABILITIES = {
        "read_setting": "settings:read",
        "write_setting": "settings:write",
        "emit_event": "events:publish",
        "subscribe": "events:subscribe",
        "unsubscribe": "events:subscribe",
        "call_llm": "llm:call",
        "http_get": "net:http",
        "read_accounts": "read:accounts",
        "store_query": "read:store",
        "store_room_sample": "write:store",
        "analytics_series": "analytics:read",
        "analytics_summary": "analytics:read",
        "analytics_top_speakers": "analytics:read",
    }

    def __init__(self, bridge: "_HostBridge", plugin_id: str,
                 manifest: Dict[str, Any], config: Optional[Dict[str, Any]] = None):
        self._b = bridge                      # 私有: 插件拿不到宿主引用
        self.plugin_id = plugin_id
        self.manifest = manifest
        self.config = dict(config or manifest.get("config") or {})
        self._permissions: frozenset[str] = frozenset(manifest.get("permissions") or [])
        self.denied: List[Dict[str, Any]] = []
        self.calls: Dict[str, int] = {}
        self.stats: Dict[str, Any] = {"calls": 0, "denied": 0,
                                      "llm_calls": 0, "http_calls": 0,
                                      "store_writes": 0, "events": 0}

    @property
    def permissions(self) -> frozenset[str]:
        """已声明的权限集合 (只读不可变, 防止同进程插件就地篡改提权)。"""
        return self._permissions

    # ------------------------------------------------------------ 闸门
    @property
    def full_trust(self) -> bool:
        """信任模式是活的: 用户改了设置立刻生效, 不用重载插件。"""
        return bool(self._b.full_trust())

    @property
    def installer_owner(self) -> Optional[str]:
        """P1-4: 本插件实例的归属租户 (安装者 owner_id), 动态读 record。

        None = 宿主不知道安装者 (历史插件/未按新契约安装) —— store_query
        对这种实例一律拒绝, 宁可功能不可用也不能放它读全库。
        """
        return self._b.installer_owner_of(self.plugin_id)

    def require(self, permission: str, action: str = "") -> None:
        """权限闸门。未声明即拒 (full_trust=true 时跳过声明检查)。"""
        if permission in self.permissions or self.full_trust:
            return
        self._deny(permission, action)

    def _deny(self, permission: str, action: str, reason: str = "") -> None:
        """记录一次拒绝 (ctx.denied + 审计) 并抛 :class:`PluginPermissionError`。

        (W2c) 之前只有 ``require`` 走这条路径, ``store_query`` 的只读 SQL
        校验失败时直接 raise —— ctx.denied 和 plugin.permission_denied 审计
        都漏记。统一收口到这里。
        """
        self.stats["denied"] += 1
        d = {"ts": time.time(), "permission": permission, "action": action}
        if len(self.denied) < 100:
            self.denied.append(d)
        self._b.on_denied(self.plugin_id, permission, action)
        raise PluginPermissionError(self.plugin_id, permission, action, reason)

    def _note(self, name: str) -> None:
        self.stats["calls"] += 1
        self.calls[name] = self.calls.get(name, 0) + 1

    def granted(self, permission: str) -> bool:
        """是否具备某权限 (供插件做优雅降级)。"""
        return permission in self.permissions or self.full_trust

    def permissions_public(self) -> List[Dict[str, Any]]:
        return [{"name": p, "declared": p in self.permissions,
                 "dangerous": is_dangerous(p),
                 "effective": self.granted(p)}
                for p in sorted(set(self.permissions) | set(PERMISSIONS))]

    # ------------------------------------------------------------ 日志
    def log(self, message: str, level: str = "info") -> None:
        """写一条插件审计日志 (无需权限, 本身也在写审计)。"""
        self._b.audit(self.plugin_id, "plugin.log",
                      {"level": level, "message": str(message)[:500]})

    # ------------------------------------------------------------ 设置
    def _is_sensitive_setting_read(self, path: str) -> Tuple[bool, str]:
        p = str(path or "").strip()
        if not p:
            return True, "不允许读取空设置路径"
        pl = p.lower()
        p_norm = p[4:] if pl.startswith("cfg.") else p
        p_norm_l = p_norm.lower()
        if p_norm_l in ("alerts", "alerts.webhook_url") or p_norm_l.startswith("alerts.webhook_url."):
            return True, "禁止读取敏感告警 Webhook 配置"
        if p_norm_l == "plugin_config":
            return True, "禁止读取全局 plugin_config 根节点"
        if p_norm_l.startswith("plugin_config."):
            rest = p_norm[len("plugin_config."):]
            if rest != self.plugin_id and not rest.startswith(self.plugin_id + "."):
                return True, "禁止跨插件读取其他插件配置 (%s)" % p_norm
        for frag in _SENSITIVE_SETTING_FRAGMENTS:
            if frag in p_norm_l:
                return True, "禁止读取包含敏感字段 (%s) 的设置项" % frag
        return False, ""

    def read_setting(self, path: str, default: Any = None) -> Any:
        """读设置项 (``security.*`` 非敏感键可读但不可写; 敏感/跨插件键硬拒绝)。"""
        self.require("settings:read", "read_setting:%s" % path)
        blocked, why = self._is_sensitive_setting_read(path)
        if blocked:
            self._deny("settings:read", "read_setting:%s" % path, why)
        self._note("read_setting")
        # HD-01: 记录插件读取敏感设置项的持久化审计流水
        self.audit_extra("plugin.setting.read", {"path": path})
        v = self._b.settings_getter(path)
        return default if v is None else v

    async def write_setting(self, path: str, value: Any) -> Dict[str, Any]:
        """写设置项。``security.*`` / ``plugins.full_trust`` 任何信任模式下都拒绝。"""
        self.require("settings:write", "write_setting:%s" % path)
        self._b.guard_setting(self.plugin_id, path)
        self._note("write_setting")
        return await self._b.settings_setter(path, value,
                                             by="plugin:%s" % self.plugin_id)

    # ------------------------------------------------------------ 事件
    def emit_event(self, name: str, payload: Optional[Dict[str, Any]] = None,
                   **kw: Any) -> int:
        """向事件总线发布自定义事件 (事件名须在登记表中)。"""
        self.require("events:publish", "emit_event:%s" % name)
        if not known_event(name):
            raise PluginError("未知事件名 %r" % name)
        self.stats["events"] += 1
        self._note("emit_event")
        return self._b.bus.publish(name, payload, source="plugin:%s" % self.plugin_id,
                                   **kw)

    def subscribe(self, event: str, handler: Callable, label: str = "") -> Any:
        """运行时动态订阅 (manifest 里已声明的订阅由宿主自动建, 不需要此权限)。"""
        self.require("events:subscribe", "subscribe:%s" % event)
        if not known_event(event):
            raise PluginError("未知事件名 %r" % event)
        self._note("subscribe")
        return self._b.bus.subscribe(event, handler, plugin_id=self.plugin_id,
                                     label=label or getattr(handler, "__name__", ""))

    def unsubscribe(self, sub: Any = None, event: Optional[str] = None) -> int:
        self.require("events:subscribe", "unsubscribe")
        self._note("unsubscribe")
        if sub is not None:
            return self._b.bus.unsubscribe(sub=sub)
        return self._b.bus.unsubscribe(event=event, plugin_id=self.plugin_id)

    # ------------------------------------------------------------ LLM
    async def call_llm(self, messages: List[Dict[str, str]],
                       **kw: Any) -> Dict[str, Any]:
        """调用宿主 LLM 兜底链 (计入额度/熔断/审计)。"""
        self.require("llm:call", "call_llm")
        self.stats["llm_calls"] += 1
        self._note("call_llm")
        router = self._b.llm_getter()
        if router is None:
            raise PluginError("LLM router 未初始化")
        r = await call_maybe_await(router.chat, messages, **kw)
        self.audit_extra("plugin.llm_call",
                         {"messages": len(messages or [])})
        return r

    # ------------------------------------------------------------ 网络
    async def http_get(self, url: str,
                       params: Optional[Dict[str, Any]] = None,
                       headers: Optional[Dict[str, str]] = None,
                       timeout: Optional[float] = None) -> Dict[str, Any]:
        """发一次 HTTP GET (走宿主连接池; 全程审计)。

        P1-6 (2026-11-06): SSRF 闸从 ``if not self.full_trust`` 里移出 ——
        **URL 闸永远执行**。full_trust 的语义是"豁免权限声明" (require),
        不是"豁免安全闸": 否则 full_trust=true 时连字面请求
        ``http://169.254.169.254/`` (云元数据) 都放行。
        重定向面: 主路径 (api.py 共享连接池, follow_redirects=True) 的逐跳
        复检在 api.py 侧统一收口 (P0-3 修复); 本模块的备用路径
        ``_default_http_getter`` 固定 follow_redirects=False, 3xx 原样返回,
        并在连接建立后按实际 peer IP 复检 (P1-7) —— 两路径都以
        "每一跳/每条连接都过黑名单"为不变量。
        """
        self.require("net:http", "http_get")
        ok, why = _host_permissions_ok(url)
        if not ok:
            raise PluginError("HTTP 被拒: %s (%s)" % (why, url))
        self.stats["http_calls"] += 1
        self._note("http_get")
        self.audit_extra("plugin.http",
                         {"url": url, "method": "GET", "params": params or {}})
        return await self._b.http_getter()(url, params=params, headers=headers,
                                          timeout=timeout)

    # ------------------------------------------------------------ 租户上下文辅助
    def _active_http_context(self) -> Tuple[Optional[Any], Optional[Dict[str, Any]], bool]:
        store = self._b.store
        prev = getattr(store, "tenant_scope", None)
        cur_user = None
        in_http = False
        try:
            from .auth import current_user_var, in_http_request_var
            cur_user = current_user_var.get()
            in_http = bool(in_http_request_var.get())
        except Exception:
            pass
        return prev, cur_user, in_http

    def _effective_tenant_scope(self) -> Any:
        """计算有效租户作用域 (CRIT-06 防 Confused-Deputy 提权)。

        1. 若当前已处于非管理员 HTTP TenantScope (`prev is not None and not prev.is_admin`),
           始终保持 `prev`, 绝不提权到 `installer_owner="admin"`!
        2. 若 `current_user_var` 指示非管理员请求, 构造该用户的非管理员 TenantScope。
        3. 若处于匿名 HTTP 请求 (`in_http` 且无用户), fail-closed 返回空非管理员作用域。
        4. 后台任务 / 子进程 / 管理员 HTTP 请求: 强制校验 `self.installer_owner`,
           无归属时 fail-closed 拒绝。
        """
        prev, cur_user, in_http = self._active_http_context()
        if prev is not None and not prev.is_admin:
            return prev
        if isinstance(cur_user, dict):
            role = str(cur_user.get("role") or "")
            uid = str(cur_user.get("id") or "").strip()
            if role != "admin":
                return _tenant_scope_for_user(uid)
        elif in_http:
            from .store import TenantScope
            return TenantScope(account_ids=(), owner_id="", is_admin=False)
        owner = self.installer_owner
        if not owner:
            # 没有归属租户就拒绝: 宁可让这个插件查不了库, 也不能退回
            # 全量放行 —— "插件无 scope 读全库"正是 P1-4 的原始漏洞形态。
            raise PluginError("插件无归属租户，拒绝全库查询")
        return _tenant_scope_for(owner)

    def current_actor(self) -> Dict[str, Any]:
        """返回当前调用者身份摘要 (安全门面, 不暴露凭据, 供官方套件做租户隔离/权限校验)。"""
        return current_actor_info()

    def check_feature(self, feature: str, **kwargs: Any) -> Tuple[bool, str, Dict[str, Any]]:
        """校验当前 HTTP 调用者的 VIP 功能权限 (安全门面)。"""
        return check_current_user_feature(feature, **kwargs)

    def im_settings_getter(self) -> Callable[..., Any]:
        """返回受限的 IM 发送闸门只读设置访问器 (仅白名单键, 供 IMSender 使用)。"""
        def _get(path: str, default: Any = None) -> Any:
            if str(path or "") not in _IM_GATE_ALLOWED_SETTINGS:
                return default
            v = self._b.settings_getter(path)
            return default if v is None else v
        return _get

    # ------------------------------------------------------------ 账号
    def read_accounts(self) -> List[Dict[str, Any]]:
        """列出账号的**公开信息** (account_id/label/可用性); 绝不含 cookie。"""
        self.require("read:accounts", "read_accounts")
        self._note("read_accounts")
        prev, cur_user, in_http = self._active_http_context()
        if prev is not None and not prev.is_admin:
            eff_owner: Optional[str] = prev.owner_id or ""
        elif isinstance(cur_user, dict) and str(cur_user.get("role") or "") != "admin":
            eff_owner = str(cur_user.get("id") or "").strip()
        elif in_http and not cur_user:
            eff_owner = ""
        elif (
            isinstance(cur_user, dict)
            and str(cur_user.get("role") or "") == "admin"
            and str(cur_user.get("id") or "").strip()
        ):
            eff_owner = self.installer_owner or "admin"
        elif prev is not None and prev.is_admin:
            eff_owner = self.installer_owner or "admin"
        else:
            eff_owner = self.installer_owner
        # HD-01: 记录插件读取账号列表的持久化审计流水
        self.audit_extra("plugin.accounts.read", {"owner": eff_owner})
        # CRIT-06 / SEC-36: 按有效租户过滤, 无归属一律 fail-closed 返回空列表
        if not eff_owner:
            return []
        return self._b.read_accounts(owner=eff_owner)

    def read_platform_accounts(self, platform: Optional[str] = None) -> List[Dict[str, Any]]:
        """按平台过滤读取当前租户名下的托管账号公开信息（默认使用当前插件所属平台）。"""
        target = str(platform or "").strip().lower()
        if not target:
            plat, _ = normalize_plugin_platforms(self.manifest)
            target = "" if plat == "global" else plat
        accts = self.read_accounts()
        if not target or target == "all":
            return accts
        return [
            a for a in accts
            if str((a or {}).get("platform") or "douyin").strip().lower() == target
        ]

    # ------------------------------------------------------------ 数据
    def store_query(self, sql: str, args: Sequence[Any] = ()) -> List[Dict[str, Any]]:
        """只读查询 (仅 SELECT/WITH 单语句 + 租户改写 + SQLite authorizer 纵深防御)。"""
        self.require("read:store", "store_query")
        ok, why = _read_only_sql(sql)
        if not ok:
            # (W2c) 只读闸不可逾越: 写语句按 read:store 拒绝并记审计,
            # full_trust 也不放行 (见模块安全模型)。
            self._deny("read:store", "store_query", why)
        self._note("store_query")
        # HD-01: 记录插件执行只读查询的持久化审计流水
        self.audit_extra("plugin.store.query", {"sql": str(sql)[:200]})
        effective_scope = self._effective_tenant_scope()
        allowed_tables = None if effective_scope.is_admin else _PLUGIN_SAFE_TABLES
        if not effective_scope.is_admin:
            # CRIT-03 第一层: 静态表名白名单校验 (同时覆盖无真实 SQLite 连接的测试桩)
            from .store import _extract_referenced_tables
            ref_tables, cte_names = _extract_referenced_tables(sql)
            for tbl in sorted(ref_tables - cte_names):
                if tbl not in _PLUGIN_SAFE_TABLES:
                    raise PluginError(
                        f"权限不足：禁止非管理员租户插件查询非白名单表 '{tbl}'"
                    )
        store = self._b.store
        prev = getattr(store, "tenant_scope", None)
        denied_reasons: List[str] = []
        auth_cb = _make_store_authorizer(allowed_tables, denied_reasons)
        store.set_tenant_scope(effective_scope)
        try:
            import sqlite3
            try:
                query_auth = getattr(store, "query_authorized", None)
                if callable(query_auth):
                    return query_auth(sql, args, authorizer=auth_cb)
                conn = getattr(store, "_conn", None)
                if conn is not None and hasattr(conn, "set_authorizer"):
                    lock = getattr(store, "_lock", None)
                    if lock is not None:
                        with lock:
                            # 先完成改写 (预热表列缓存), 再安装 authorizer
                            apply_fn = getattr(store, "_apply_tenant", None)
                            if callable(apply_fn):
                                sql2, args2 = apply_fn(sql, args)
                            else:
                                sql2, args2 = sql, tuple(args)
                            conn.set_authorizer(auth_cb)
                            try:
                                return [dict(r) for r in conn.execute(sql2, tuple(args2)).fetchall()]
                            finally:
                                conn.set_authorizer(None)
                    else:
                        conn.set_authorizer(auth_cb)
                        try:
                            return store.query(sql, args)
                        finally:
                            conn.set_authorizer(None)
                return store.query(sql, args)
            except sqlite3.DatabaseError as exc:
                if denied_reasons or "not authorized" in str(exc).lower():
                    reason = denied_reasons[0] if denied_reasons else str(exc)
                    raise PluginError(f"权限不足：{reason}") from exc
                raise
        finally:
            store.set_tenant_scope(prev)

    async def store_event(self, topic: str, payload: Any,
                          room_id: Optional[str] = None) -> None:
        """写一条 event_log (审计事件流, 只受 ``security.allow_write`` 总闸)。

        (W2c) 语义修正: store_event 是插件往事件流/审计里记数据, 不再要求
        声明 ``write:store`` (那会连带挡住正常插件上报); 真正的闸是
        ``guard_write`` —— allow_write=false 时拒并写 ``plugin.write_blocked``。
        业务数据写入 (``store_room_sample``) 仍需声明 ``write:store``。
        """
        self._b.guard_write(self.plugin_id, "store_event")
        self.stats["store_writes"] += 1
        self._note("store_event")
        await self._b.audit(self.plugin_id, topic, payload, room_id=room_id,
                            blocking=True)

    async def store_room_sample(self, sample: Dict[str, Any]) -> None:
        """写入一条派生采样 (需要 write:store **且** security.allow_write)。"""
        self.require("write:store", "store_room_sample")
        self._b.guard_write(self.plugin_id, "store_room_sample")
        self.stats["store_writes"] += 1
        self._note("store_room_sample")
        await self._b.store.write_room_sample(sample)
        await self._b.store.flush()

    # ------------------------------------------------------------ 分析
    def _run_scoped_analytics(self, fn: Callable[[], Any]) -> Any:
        effective_scope = self._effective_tenant_scope()
        store = self._b.store
        prev = getattr(store, "tenant_scope", None)
        store.set_tenant_scope(effective_scope)
        try:
            return fn()
        finally:
            store.set_tenant_scope(prev)

    def analytics_series(self, room_id: str, minutes: int = 30,
                         bucket_s: int = 60) -> Dict[str, Any]:
        self.require("analytics:read", "analytics_series")
        self._note("analytics_series")
        return self._run_scoped_analytics(
            lambda: self._b.analytics().series(room_id, minutes=minutes,
                                               bucket_s=bucket_s)
        )

    def analytics_summary(self, room_id: str, minutes: int = 60) -> Dict[str, Any]:
        self.require("analytics:read", "analytics_summary")
        self._note("analytics_summary")
        return self._run_scoped_analytics(
            lambda: self._b.analytics().summary(room_id, minutes=minutes)
        )

    def analytics_top_speakers(self, room_id: str, minutes: int = 30,
                               limit: int = 20) -> List[Dict[str, Any]]:
        self.require("analytics:read", "analytics_top_speakers")
        self._note("analytics_top_speakers")
        return self._run_scoped_analytics(
            lambda: self._b.analytics().top_speakers(room_id, minutes=minutes,
                                                     limit=limit)
        )

    # ------------------------------------------------------------ 杂项
    def audit_extra(self, topic: str, payload: Any) -> None:
        """插件自定义审计事件 (不占权限, 但写进 event_log)。"""
        self._b.audit(self.plugin_id, topic, payload)

    def notify(
        self,
        level: str,
        category: str,
        title: str,
        message: str,
        payload: Optional[Dict[str, Any]] = None,
        owner_id: str = "",
        dedup_key: str = "",
    ) -> Optional[Dict[str, Any]]:
        """向统一通知中心发送站内通知并异步触发匹配的 Webhook 推送（永不抛异常）。"""
        try:
            self._note("notify")
            target_owner = str(owner_id or "").strip()
            if not target_owner:
                try:
                    target_owner = str(self.installer_owner or "").strip()
                except Exception:
                    target_owner = ""
            if not target_owner:
                target_owner = "admin"
            merged_payload = dict(payload or {})
            merged_payload.setdefault("plugin_id", self.plugin_id)
            from . import notify_hub
            return notify_hub.safe_emit(
                target_owner,
                level,
                category,
                title,
                message,
                payload=merged_payload,
                dedup_key=dedup_key,
            )
        except Exception:
            return None

    def info(self) -> Dict[str, Any]:
        return {"plugin_id": self.plugin_id, "full_trust": self.full_trust,
                "permissions": sorted(self.permissions),
                "capabilities": self.CAPABILITIES,
                "stats": dict(self.stats), "denied": len(self.denied)}


# ====================================================================== 桥
class _HostBridge:
    """宿主能力的内部容器。**只**被 PluginContext 持有, 不会外泄给插件。"""

    def __init__(self, mgr: "PluginManager"):
        self.m = mgr

    # 便捷透传 (PluginManager 上都有)
    def full_trust(self) -> bool:
        return self.m.full_trust()

    def installer_owner_of(self, plugin_id: str) -> Optional[str]:
        """P1-4: 插件归属租户 (存 PluginRecord, 动态读 —— set_installer_owner
        在 ctx 建立后调用也能生效)。"""
        return self.m.installer_owner_of(plugin_id)

    def settings_getter(self, path: str) -> Any:
        return self.m.settings.get(path)

    def settings_setter(self, path: str, value: Any, by: str) -> Dict[str, Any]:
        return self.m.settings_setter(path, value, by=by)

    def guard_setting(self, plugin_id: str, path: str) -> None:
        self.m.guard_setting(plugin_id, path)

    def guard_write(self, plugin_id: str, action: str) -> None:
        self.m.guard_write(plugin_id, action)

    def read_accounts(self, owner: Optional[str] = None) -> List[Dict[str, Any]]:
        return self.m.read_accounts(owner=owner)

    def analytics(self) -> Any:
        return self.m.analytics()

    def llm_getter(self) -> Any:
        return self.m.llm_getter()

    def http_getter(self) -> Callable:
        return self.m.http_getter

    @property
    def store(self) -> Any:
        return self.m.store

    @property
    def bus(self) -> EventBus:
        return self.m.bus

    def audit(self, plugin_id: str, topic: str, payload: Any,
              room_id: Optional[str] = None,
              blocking: bool = False) -> Any:
        return self.m.audit(plugin_id, topic, payload, room_id=room_id,
                            blocking=blocking)

    def on_denied(self, plugin_id: str, permission: str, action: str) -> None:
        self.m.on_permission_denied(plugin_id, permission, action)


# ====================================================================== 记录
class PluginRecord:
    """一个插件的运行时 + 生命周期状态。"""

    __slots__ = ("plugin_id", "manifest", "kind", "source", "root", "module",
                 "instance", "ctx", "state", "loaded_at", "enabled_at",
                 "last_error", "last_error_at", "crashes", "handler_errors",
                 "audit_errors", "validation", "subs", "dynamic_subs",
                 "stop_event", "enabled", "run_hook", "task_name", "unhandled",
                 "review", "installer_owner", "sandbox", "teardown_lock")

    def __init__(self, plugin_id: str, manifest: Dict[str, Any], kind: str,
                 source: str, root: Optional[Path] = None):
        self.plugin_id = plugin_id
        clean_manifest = dict(manifest or {})
        clean_manifest.pop("installer_owner", None)
        self.manifest = clean_manifest
        self.kind = kind
        self.source = source
        self.root = root
        # P1-4: 插件实例的归属租户 (安装者 owner_id)。默认 None —— 未知归属
        # 的插件 store_query 一律拒绝 (fail-closed), 由安装链路显式写入。
        self.installer_owner: Optional[str] = None
        self.module: Any = None
        self.instance: Any = None
        self.ctx: Optional[PluginContext] = None
        self.state = "discovered"
        self.loaded_at: Optional[float] = None
        self.enabled_at: Optional[float] = None
        self.last_error: Optional[str] = None
        self.last_error_at: Optional[float] = None
        self.crashes = 0
        self.handler_errors = 0
        self.audit_errors = 0
        self.validation = Validation()
        self.subs: List[Any] = []
        self.dynamic_subs: List[Any] = []
        self.stop_event = asyncio.Event()
        self.enabled = False
        self.run_hook: Optional[Callable] = None
        self.task_name = "plugin:" + plugin_id
        self.unhandled: Dict[str, int] = {}
        self.review: Dict[str, Any] = {}
        # P4: opt-in 子进程句柄; None = 原来的同进程路径 (现有插件全是 None)
        self.sandbox: Any = None
        self.teardown_lock = asyncio.Lock()

    @property
    def isolation(self) -> str:
        """manifest 声明的隔离模式 (缺省 inprocess)。"""
        return str(self.manifest.get("isolation") or "inprocess")

    def public(self) -> Dict[str, Any]:
        m = self.manifest
        plat, plats = normalize_plugin_platforms(m)
        return {
            "plugin_id": self.plugin_id,
            "name": m.get("name"),
            "version": m.get("version"),
            "author": m.get("author"),
            "description": m.get("description"),
            "platform": plat,
            "platforms": plats,
            "permissions": list(m.get("permissions") or []),
            "event_subscriptions": list(m.get("event_subscriptions") or []),
            "ui_panels": [p.get("key") for p in (m.get("ui") or [])
                          if isinstance(p, dict)],
            # (W2) 市场条目以目录名作 market plugin_id, manifest 里才是运行 id
            # (例如目录 example-plugin -> example.livewatch)。前端"已安装"判定
            # 需要用它对齐, 否则市场里的重复可安装状态会判定错。
            "manifest_plugin_id": str(m.get("plugin_id") or self.plugin_id),
            "requires": m.get("requires") or {},
            "kind": self.kind,
            "source": self.source,
            "isolation": self.isolation,
            "state": self.state,
            "enabled": self.enabled,
            "loaded_at": self.loaded_at,
            "enabled_at": self.enabled_at,
            "last_error": self.last_error,
            "last_error_at": self.last_error_at,
            "crashes": self.crashes,
            "handler_errors": self.handler_errors,
            "unhandled_events": dict(self.unhandled),
            "subscriptions": len(self.subs),
        }


# ====================================================================== 管理器
# ====================================================================== 解包
# P2-10: zip 炸弹上限 (解压前按中央目录声明的 file_size 预判)。
#   总量 256MB —— 单插件合法体量远小于此; 装满磁盘会连带 SQLite (data 同盘);
#   文件数 2000 —— inode/扫描面约束;
#   单文件 64MB —— 没有任何插件资源需要更大单体。
_ZIP_MAX_TOTAL_BYTES = 256 * 1024 * 1024
_ZIP_MAX_FILES = 2000
_ZIP_MAX_FILE_BYTES = 64 * 1024 * 1024


def _check_zip_budget(infos: List[zipfile.ZipInfo]) -> None:
    """解压前按声明值预判体量 (zipfile 在解压时才知道真实产出, 预判是
    唯一能在写盘前拒绝的时机)。虚报更小的 header 会在 copyfileobj 时被
    实际读到的字节打穿, 由总闸 + CRC 校验兜底, 不追求对抗压缩谎言。"""
    total = 0
    for info in infos:
        size = int(info.file_size)
        if size > _ZIP_MAX_FILE_BYTES:
            raise PluginLoadError(
                "zip 单文件超过上限 %dMB: %s (%d 字节)"
                % (_ZIP_MAX_FILE_BYTES >> 20, info.filename, size))
        total += size
    if total > _ZIP_MAX_TOTAL_BYTES:
        raise PluginLoadError(
            "zip 解压总量超过上限 %dMB (声明 %d 字节)"
            % (_ZIP_MAX_TOTAL_BYTES >> 20, total))
    if len(infos) > _ZIP_MAX_FILES:
        raise PluginLoadError(
            "zip 文件数超过上限 %d (实际 %d)" % (_ZIP_MAX_FILES, len(infos)))


class PluginManager:
    """插件全生命周期管理。"""

    def __init__(self, store: Any, settings: Any, bus: EventBus,
                 supervisor: Any, install_dir: Optional[str] = None,
                 http_getter: Optional[Callable] = None,
                 llm_getter: Optional[Callable] = None):
        self.store = store
        self.settings = settings
        self.bus = bus
        self.sup = supervisor
        self._install_dir_arg = install_dir
        self.http_getter = http_getter or _default_http_getter
        self.llm_getter = llm_getter or (lambda: None)
        self.records: Dict[str, PluginRecord] = {}
        # P1-4: 安装链路 (api.py, 波 2 接线) 在 install() 前调
        # set_installer_owner(pid, owner) 预登记归属 —— record 建好后自动
        # 落到 rec.installer_owner。dict 兜住"先声明归属、后装插件"的时序。
        self._pending_owners: Dict[str, str] = {}
        self._record_owners: Dict[str, str] = {}
        self.stats: Dict[str, Any] = {"discovered": 0, "loaded": 0, "failed": 0,
                                      "enabled": 0, "disabled": 0, "uninstalled": 0,
                                      "crashes": 0, "denied": 0}
        self._harden_store_conn()

    # ------------------------------------------------------------ 配置
    def cfg(self, path: str, default: Any = None) -> Any:
        return self.settings.get(path, default)

    def full_trust(self) -> bool:
        return bool(self.cfg("plugins.full_trust", False))

    def install_dir(self) -> Path:
        raw = self._install_dir_arg or self.cfg("plugins.install_dir",
                                                "console/plugins/installed")
        p = Path(str(raw))
        return p if p.is_absolute() else (REPO_ROOT / p)

    def hook_timeout(self) -> float:
        return float(self.cfg("plugins.hook_timeout_s", 10) or 10)

    # ------------------------------------------------------------ 子进程隔离
    def sandbox_enabled(self) -> bool:
        """P4: 子进程隔离总开关 (默认 False, 一行行为都不变)。"""
        return bool(self.cfg("plugins.sandbox_enabled", False))

    def sandbox_timeout(self) -> float:
        return float(self.cfg("plugins.sandbox_timeout_s", 30) or 30)

    def sandbox_mem_mb(self) -> int:
        """Advisory 内存声明: Windows 无 setrlimit, 只进 health/审计文案。"""
        return int(self.cfg("plugins.sandbox_mem_mb", 256) or 256)

    def _use_sandbox(self, rec: PluginRecord) -> bool:
        """P4: 清单写了 isolation=subprocess 且 plugins.sandbox_enabled 为真时才分流。"""
        if not self.sandbox_enabled():
            return False
        return rec.isolation == "subprocess"

    # ------------------------------------------------------------ 文件沙箱
    def fs_sandbox_enabled(self) -> bool:
        """第三方插件强制文件系统/进程 hook 沙箱 (默认开启)。"""
        return bool(self.cfg("plugins.fs_sandbox_enabled", True))

    def _make_fs_sandbox(self, rec: PluginRecord, root: Path) -> Optional[Any]:
        """为 installed/ 下的第三方插件构建 import 期文件沙箱。

        白名单、官方市场插件与开关关闭时返回 None (不接入)。
        注意这是"能力收口"层: 只在模块 import/exec 期间生效, 不是恶意代码
        防御 (真隔离走 isolation=subprocess)。
        """
        if not self.fs_sandbox_enabled():
            return None
        pid = str(rec.plugin_id)
        wl = self.cfg("plugins.fs_sandbox_whitelist", []) or []
        if pid in wl or self._is_official_market_plugin(pid):
            return None
        try:
            root_abs = Path(root).resolve()
            under_install = self.install_dir().resolve() in root_abs.parents
        except (OSError, TypeError, ValueError):
            return None
        if not under_install:
            return None
        from .plugins.sandbox import PluginFSSandbox
        return PluginFSSandbox(
            pid, root_abs,
            extra_denied=[REPO_ROOT / "console" / "data",
                          REPO_ROOT / "console" / "plugins",
                          REPO_ROOT / "console" / "auth.py",
                          REPO_ROOT / "console" / "auth_qr_browser.py"])

    def load_timeout(self) -> float:
        """P2-11: 模块顶层代码 (exec/import) 的执行超时 (秒)。

        独立于 plugins.hook_timeout_s (钩子超时, await 点可取消); 这里约束
        的是不可取消的同步 CPU 代码, 走线程池 + wait 实现。键前缀用
        ``plugin.`` (按审计修复单原文), 不在设置面板展示, 属运维级配置。
        """
        return float(self.cfg("plugin.load_timeout_s", 30) or 30)

    def enabled(self) -> bool:
        return bool(self.cfg("plugins.enabled", True))

    # ------------------------------------------------------------ 归属租户
    def installer_owner_of(self, plugin_id: str) -> Optional[str]:
        """P1-4: 读插件归属租户 (优先 record, 其次宿主记录表与 pending 预登记)。"""
        pid = str(plugin_id)
        rec = self.records.get(pid)
        if rec is not None:
            return rec.installer_owner
        if pid in self._record_owners:
            return self._record_owners[pid]
        return self._pending_owners.get(pid)

    def set_pending_owner(self, plugin_id: str, owner_id: Optional[str]) -> None:
        """CRIT-06 契约入口: 宿主 API 在 install()/load() 前预登记归属租户。"""
        pid = str(plugin_id or "").strip()
        if not pid:
            return
        owner = str(owner_id).strip() if owner_id else ""
        if owner:
            self._pending_owners[pid] = owner
        else:
            self._pending_owners.pop(pid, None)

    def set_installer_owner(self, plugin_id: str, owner: Optional[str]) -> None:
        """P1-4 / CRIT-06 契约入口: 宿主写入归属租户 (绝不信赖 manifest.json)。"""
        pid = str(plugin_id)
        owner_clean = str(owner).strip() if owner else None
        rec = self.records.get(pid)
        if rec is not None:
            rec.installer_owner = owner_clean
            if owner_clean:
                rec.review["installer_owner"] = owner_clean
            else:
                rec.review.pop("installer_owner", None)
        if owner_clean:
            self._pending_owners[pid] = owner_clean
            self._record_owners[pid] = owner_clean
        else:
            self._pending_owners.pop(pid, None)
            self._record_owners.pop(pid, None)

    def _resolve_installer_owner(self, plugin_id: str,
                                 manifest: Dict[str, Any]) -> Optional[str]:
        """归属租户可信来源 (CRIT-06): 严禁信任 manifest.get('installer_owner')!

        始终先从 manifest 剥除 'installer_owner', 仅从宿主维护的来源解析:
          1. self._pending_owners (install/load 前由宿主 API 写入);
          2. self._record_owners (进程内宿主缓存);
          3. plugins 表的 review 元数据列 (宿主持久化, 非插件作者控制的 manifest)。
        """
        if isinstance(manifest, dict):
            manifest.pop("installer_owner", None)
        pid = str(plugin_id)
        owner = self._pending_owners.pop(pid, None)
        if owner:
            owner_s = str(owner).strip()
            if owner_s:
                self._record_owners[pid] = owner_s
                return owner_s
        cached = self._record_owners.get(pid)
        if cached:
            return cached
        try:
            row = self.store.query_one(
                "SELECT review FROM plugins WHERE plugin_id=?", (pid,))
        except Exception:                        # 表结构异常时按无归属处理
            return None
        if not row:
            return None
        try:
            rv = json.loads(row["review"] or "{}")
        except Exception:
            return None
        owner = (rv or {}).get("installer_owner")
        if owner:
            owner_s = str(owner).strip()
            if owner_s:
                self._record_owners[pid] = owner_s
                return owner_s
        return None

    # ------------------------------------------------------------ 连接加固
    def _harden_store_conn(self) -> None:
        """P1-5: 显式关闭 store 连接的扩展加载能力 (纵深防御)。

        Python sqlite3 默认就禁用 load_extension (须显式
        enable_load_extension(True) 才可用), 且全代码库无该调用; 但闸门
        词表只是文本层防御, 在连接层再落一道 SQLITEDBCONFIG 开关, 即使
        未来某处误开了 enable_load_extension, 插件只读通道也拿不到
        load_extension 能力。
        为什么在这里做: 建连接的唯一位置在 store.py (归另一修复波次),
        本模块拿不到连接创建过程, 只能在宿主装配点 (PluginManager 构造,
        恰好是拿到 store 的最早时刻) 对既有连接加固; setconfig/enable_
        load_extension 都是幂等操作, 重复调用无副作用。
        """
        conn = getattr(self.store, "_conn", None)
        if conn is None:
            return
        try:
            import sqlite3
            conn.setconfig(
                sqlite3.SQLITE_DBCONFIG_ENABLE_LOAD_EXTENSION, False)
            return
        except Exception:                        # 老版本无 setconfig → 降级
            pass
        try:
            conn.enable_load_extension(False)    # noqa: PLC0305 (兼容路径)
        except Exception:                        # 编译期未启用该 API 也无妨
            pass

    # ------------------------------------------------------------ 审计
    def audit(self, plugin_id: str, topic: str, payload: Any,
              room_id: Optional[str] = None, blocking: bool = False) -> Any:
        """写审计日志。审计本身绝不能把插件操作搞失败。"""
        coro = self.store.log_event(topic, payload, room_id=room_id,
                                    source="plugin:%s" % plugin_id)
        if blocking:
            return coro
        return self._fire(coro)

    def _fire(self, coro: Any) -> None:
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            try:
                coro.close()
            except Exception:
                pass
            return
        asyncio.create_task(coro)

    def publish_state(self, rec: PluginRecord, state: str,
                      error: Optional[str] = None) -> None:
        self.bus.publish("plugin.state",
                         {"plugin_id": rec.plugin_id, "state": state,
                          "version": rec.manifest.get("version"),
                          "error": error, "restarts": rec.crashes,
                          "crashes": rec.crashes},
                         source="plugin_host")

    def on_permission_denied(self, plugin_id: str, permission: str,
                             action: str) -> None:
        self.stats["denied"] += 1
        if not self.cfg("plugins.audit_denied", True):
            return
        self.audit(plugin_id, "plugin.permission_denied",
                   {"permission": permission, "action": action,
                    "full_trust": self.full_trust()})

    # ------------------------------------------------------------ 闸门辅助
    def guard_setting(self, plugin_id: str, path: str) -> None:
        """插件永不能改受保护设置 (清单: plugin_manifest.PROTECTED_SETTINGS)。

        P1-10 (2026-11-06): 清单从 security.* + plugins.full_trust 扩到
        IM 真发面 / 评论 AI 发布面 / 插件安装面的**具体键** —— 不用整段
        前缀, 否则插件连无害键 (im.rate_limit_per_min) 也改不了。
        """
        p_norm = str(path or "").strip()
        if p_norm.startswith("cfg."):
            p_norm = p_norm[4:]
        for p in PROTECTED_SETTINGS:
            hit = (
                p_norm == p
                or p_norm.startswith(p)
                or (p.endswith(".") and p_norm == p[:-1])
            )
            if hit:
                self.audit(plugin_id, "plugin.setting_blocked", {"path": path},
                           blocking=False)
                raise PluginPermissionError(plugin_id, "settings:write",
                                            "write_setting:%s" % path,
                                            "危险设置只能由用户在设置面板修改")

    def guard_write(self, plugin_id: str, action: str) -> None:
        """写库还需 security.allow_write 总开关 (allow_order 语义不变)。"""
        if not bool(self.cfg("security.allow_write", False)):
            self.audit(plugin_id, "plugin.write_blocked",
                       {"action": action, "reason": "security.allow_write=false"},
                       blocking=False)
            raise PluginPermissionError(plugin_id, "write:store", action,
                                        "security.allow_write=false, 写操作总开关关闭")

    def read_accounts(self, owner: Optional[str] = None) -> List[Dict[str, Any]]:
        owner_clean = str(owner or "").strip()
        # CRIT-06: fail-closed —— 缺失归属租户时返回空列表，绝不回退全量账号
        if not owner_clean:
            return []
        from .accounts import store as acc_store
        out: List[Dict[str, Any]] = []
        for a in acc_store().list():
            # SEC-36: 非 admin 插件仅允许读取归属于自身的账号公开元数据
            if owner_clean != "admin":
                if getattr(a, "owner_id", "admin") != owner_clean:
                    continue
            pub = a.public() if hasattr(a, "public") else {"account_id": a.account_id}
            pub.pop("cookies", None)
            pub.pop("sign_material", None)
            out.append(pub)
        return out

    def analytics(self) -> Any:
        from .analytics import RoomAnalytics
        return RoomAnalytics(self.store)

    def settings_setter(self, path: str, value: Any,
                        by: str = "api") -> Awaitable[Dict[str, Any]]:
        return self.settings.set(path, value, by=by)

    # ------------------------------------------------------------ 发现
    def discover(self) -> List[Dict[str, Any]]:
        """扫描安装目录: 散装目录 (``<id>/manifest.json``) 与 zip 包。"""
        root = self.install_dir()
        out: List[Dict[str, Any]] = []
        if not root.exists():
            return out
        try:
            entries = sorted(root.iterdir())
        except OSError:
            return out
        for p in entries:
            try:
                if p.is_dir() and (p / MANIFEST_NAME).is_file():
                    out.append(self._describe_dir(p))
                elif p.is_file() and p.suffix.lower() == ".zip":
                    d = self._describe_zip(p)
                    if d:
                        out.append(d)
            except Exception as exc:                      # 单个包坏掉不影响扫描
                out.append({"plugin_id": None, "kind": "error", "source": str(p),
                            "error": "%s: %s" % (type(exc).__name__, exc)})
        self.stats["discovered"] = len(out)
        return out

    def _describe_dir(self, p: Path) -> Dict[str, Any]:
        try:
            m = json.loads((p / MANIFEST_NAME).read_text(encoding="utf-8"))
        except Exception as exc:
            return {"plugin_id": None, "kind": "error", "source": str(p),
                    "manifest": None,
                    "error": "manifest.json 解析失败: %s" % exc}
        return {"plugin_id": (m or {}).get("plugin_id"), "kind": "directory",
                "source": str(p), "root": str(p), "manifest": m}

    def _describe_zip(self, p: Path) -> Optional[Dict[str, Any]]:
        try:
            with zipfile.ZipFile(p) as zf:
                names = zf.namelist()
                mani = next((n for n in names
                             if n.rstrip("/").endswith(MANIFEST_NAME)
                             and n.count("/") <= 2), None)
                if mani is None:
                    return {"plugin_id": None, "kind": "error", "source": str(p),
                            "manifest": None,
                            "error": "zip 内找不到 manifest.json"}
                m = json.loads(zf.read(mani).decode("utf-8"))
        except Exception as exc:
            return {"plugin_id": None, "kind": "error", "source": str(p),
                    "manifest": None, "error": "zip 解析失败: %s" % exc}
        return {"plugin_id": (m or {}).get("plugin_id"), "kind": "zip",
                "source": str(p), "root": None, "manifest": m}

    def _find(self, plugin_id: str) -> Optional[Dict[str, Any]]:
        for d in self.discover():
            if d.get("plugin_id") == plugin_id:
                return d
        return None

    # ------------------------------------------------------------ 解包
    def _extract_zip(self, zip_path: Path, plugin_id: str) -> Path:
        """安全解包: plugin_id 白名单 → 越界断言 → 条目路径校验 → 体量预判。

        P1-9 (2026-11-06): 原"越界校验"是 ``str(dest) != str(root / plugin_id)``
        —— 两侧同构, Windows 上 ``Path(root) / "C:/x"`` 会整体替换成绝对路径,
        两侧恰好相等 → 校验形同虚设 → 后续 ``shutil.rmtree(dest)`` 删任意目录。
        修复分两层:
          1. plugin_id 先过与 manifest ``ID_RE`` 同口径的白名单 (禁止盘符 /
             UNC / 绝对路径 / ``..`` / 大写与特殊字符), 在碰文件系统之前拒掉;
          2. 目标目录断言 ``dest.parent == root`` —— dest 只能是 install_root
             的**直接子目录**, 任何路径拼接花招都改变不了这个不变量。

        P2-10 (2026-11-06): 解压循环前按中央目录声明的 file_size 预判总量 /
        文件数 / 单文件上限 (``_check_zip_budget``); 解包过程中任何失败都
        清理半成品目录 —— 与入口处"覆盖安装先 rmtree 旧目录"的行为保持一致,
        不留一个既删不掉又装不上的残骸。
        若所有条目都挂在同一个顶层目录下 (常见的 ``repo/`` 打包), 自动剥掉这层
        前缀, 让解包结果正好是 ``<install_dir>/<plugin_id>/{manifest.json,...}``。
        """
        pid = str(plugin_id or "")
        # 为什么用 ID_RE 而不是临时造正则: manifest 校验 (validate_manifest)
        # 对 plugin_id 用的就是这条白名单, 两处口径必须一致, 否则"能装但解不了"
        # 或反过来。ID_RE 只允许 [a-z0-9._-], 天然排除盘符 / UNC / 斜杠 / ".."。
        if not ID_RE.match(pid):
            raise PluginLoadError(
                "plugin_id 不合法: %r (须匹配 ^[a-z0-9][a-z0-9._-]{1,63}$, "
                "拒绝盘符/绝对路径/'..')" % pid)
        root = self.install_dir().resolve()
        raw_dest = root / pid
        if raw_dest.is_symlink():
            raise PluginLoadError("拒绝解包至符号链接目标: %s" % raw_dest)
        dest = raw_dest.resolve()
        if dest.parent != root:
            # 双保险: 即使白名单未来放宽, 也能兜住任何"拼接结果不在根目录
            # 下一级"的情况 (含符号链接解析后逃逸)。
            raise PluginLoadError("解包目标越界: %s" % dest)
        if dest.exists():
            shutil.rmtree(dest, ignore_errors=True)
        dest.mkdir(parents=True, exist_ok=True)
        try:
            with zipfile.ZipFile(zip_path) as zf:
                infos = [i for i in zf.infolist() if not i.is_dir()]
                _check_zip_budget(infos)
                for info in infos:
                    norm = info.filename.replace("\\", "/")
                    if (info.external_attr >> 16) & 0o170000 == 0o120000:
                        raise PluginLoadError("拒绝符号链接条目: %s"
                                              % info.filename)
                    if "\x00" in info.filename or ":" in norm \
                            or norm.startswith(("/", "\\")) \
                            or ".." in norm.split("/"):
                        raise PluginLoadError("拒绝非法 zip 条目路径: %s"
                                              % info.filename)
                prefix = _single_prefix([i.filename.replace("\\", "/")
                                         for i in infos])
                total_written = 0
                for info in infos:
                    norm = info.filename.replace("\\", "/")
                    if prefix and norm.startswith(prefix + "/"):
                        norm = norm[len(prefix) + 1:]
                    if not norm:
                        continue
                    target = (dest / norm).resolve()
                    if not str(target).startswith(str(dest) + os.sep):
                        raise PluginLoadError("拒绝 zip 条目越界: %s"
                                              % info.filename)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    # CRIT-06: 流式按实际解压字节严格计数，防御伪造 header file_size 的 zip 炸弹
                    file_written = 0
                    with zf.open(info) as src, open(target, "wb") as dst:
                        while True:
                            chunk = src.read(65536)
                            if not chunk:
                                break
                            file_written += len(chunk)
                            if file_written > _ZIP_MAX_FILE_BYTES:
                                raise PluginLoadError(
                                    "zip 单文件实际解压体积超过上限 %dMB: %s"
                                    % (_ZIP_MAX_FILE_BYTES >> 20, info.filename))
                            total_written += len(chunk)
                            if total_written > _ZIP_MAX_TOTAL_BYTES:
                                raise PluginLoadError(
                                    "zip 实际解压总量超过上限 %dMB"
                                    % (_ZIP_MAX_TOTAL_BYTES >> 20))
                            dst.write(chunk)
            if not (dest / MANIFEST_NAME).is_file():
                raise PluginLoadError("解包后找不到 %s: %s"
                                      % (MANIFEST_NAME, dest))
            return dest
        except BaseException:
            # P2-10/P1-9: 任何失败 (体量超限 / 条目越界 / 无 manifest) 都
            # 清理半成品; BaseException 保证 CancelledError 也不留残骸。
            shutil.rmtree(dest, ignore_errors=True)
            raise

    def _entry_path(self, root: Path, entrypoint: str) -> Path:
        mod = entrypoint.split(":", 1)[0]
        cand = (root / mod).resolve()
        if not str(cand).startswith(str(root.resolve()) + os.sep):
            raise PluginLoadError("entrypoint 越界: %s" % entrypoint)
        if not cand.exists():
            raise PluginLoadError("entrypoint 文件不存在: %s" % cand)
        return cand

    # ------------------------------------------------------------ 加载
    async def install(self, manifest: Optional[Dict[str, Any]] = None,
                      zip_path: Optional[str] = None,
                      enable: bool = False) -> Dict[str, Any]:
        """安装 (校验 -> 登记 -> 加载)。给了 zip_path 则先安全解包。"""
        # 1) 先纯校验 manifest: 校验是纯函数, 能在碰文件系统之前给出全部问题,
        #    用户一次就能看到所有错误, 而不是"装不上"就一句"找不到文件"。
        if manifest is not None:
            pid0 = manifest.get("plugin_id")
            known = set(self.records) | {d.get("plugin_id")
                                         for d in self.discover()
                                         if d.get("plugin_id")}
            v = validate_manifest(manifest, known_plugin_ids=known)
            if not v.ok:
                await self.audit(str(pid0 or "unknown"),
                                 "plugin.invalid_manifest", {"errors": v.errors},
                                 blocking=True)
                raise ManifestError("清单校验失败", v.errors)
            manifest = v.manifest
        desc: Optional[Dict[str, Any]] = None
        if zip_path:
            zp = Path(zip_path)
            if not zp.is_file():
                raise PluginLoadError("zip 不存在: %s" % zp)
            desc = self._describe_zip(zp)
            if not desc or desc.get("error"):
                raise PluginLoadError(desc.get("error") if desc else "zip 无法解析")
            pid = desc.get("plugin_id")
            if not pid:
                raise PluginLoadError("zip 内 manifest 缺少 plugin_id")
            if manifest and manifest.get("plugin_id") != pid:
                raise PluginLoadError(
                    "manifest 的 plugin_id=%r 与 zip 内 %r 不一致"
                    % (manifest.get("plugin_id"), pid))
            if manifest is None and isinstance(desc.get("manifest"), dict):
                known_zip = set(self.records) | {
                    d.get("plugin_id") for d in self.discover()
                    if d.get("plugin_id") and d.get("plugin_id") != pid
                }
                vz = validate_manifest(desc["manifest"], known_plugin_ids=known_zip)
                if not vz.ok:
                    await self.audit(str(pid), "plugin.invalid_manifest",
                                     {"errors": vz.errors}, blocking=True)
                    raise ManifestError("清单校验失败", vz.errors)
            self._extract_zip(zp, str(pid))
        pid = (manifest or {}).get("plugin_id") or (desc or {}).get("plugin_id")
        if not pid:
            raise ManifestError("安装失败: 缺少 plugin_id")
        if not self._find(str(pid)):
            self._stage_from_market(str(pid))
        found = self._find(str(pid))
        if not found:
            raise PluginLoadError(
                "安装目录 %s 下找不到 %s; 请把插件解压成 %s/<plugin_id>/ "
                "或提供 zip_path" % (self.install_dir(), pid, self.install_dir()))
        r = await self.load(str(pid), manifest=manifest)
        # (W2) 安装成功也要落一条审计: 原先 enable/disable/reload/install
        # 全都不写审计, 事后无法回答"这个插件什么时候被谁装上/启停过"。
        rec = self.records.get(str(pid))
        if rec is not None and (rec.module is not None or rec.sandbox is not None):
            await self.audit(str(pid), "plugin.installed",
                             {"version": rec.manifest.get("version"),
                              "source": rec.source,
                              "zip_path": bool(zip_path),
                              "permissions": list(rec.manifest.get("permissions")
                                                  or [])},
                             blocking=True)
        if enable:
            r = await self.enable(str(pid))
        return r

    def _stage_from_market(self, plugin_id: str) -> Optional[str]:
        """从 ``plugins.market_dir`` 复制一份到安装目录 (market 目录只读)。"""
        pid = str(plugin_id or "")
        if not ID_RE.match(pid):
            return None
        mraw = self.cfg("plugins.market_dir", "console/plugins/market")
        mp = Path(str(mraw))
        mp = mp if mp.is_absolute() else (REPO_ROOT / mp)
        if not mp.exists():
            return None
        install_root = self.install_dir().resolve()
        dest = (install_root / pid).resolve()
        if dest.parent != install_root:
            return None
        candidates = [pid]
        hyphen = pid.replace(".", "-")
        if hyphen != pid:
            candidates.append(hyphen)
        src_dir: Optional[Path] = None
        src_zip: Optional[Path] = None
        for cand in candidates:
            d = mp / cand
            z = mp / ("%s.zip" % cand)
            if d.is_dir() and (d / MANIFEST_NAME).is_file():
                src_dir = d
                break
            if z.is_file():
                src_zip = z
                break
        if src_dir is None and src_zip is None:
            try:
                for entry in sorted(mp.iterdir()):
                    if entry.is_dir() and (entry / MANIFEST_NAME).is_file():
                        desc = self._describe_dir(entry)
                        if desc.get("plugin_id") == pid:
                            src_dir = entry
                            break
                    elif entry.is_file() and entry.suffix.lower() == ".zip":
                        desc = self._describe_zip(entry)
                        if desc and desc.get("plugin_id") == pid:
                            src_zip = entry
                            break
            except OSError:
                pass
        if src_dir is None and src_zip is None:
            return None
        self.install_dir().mkdir(parents=True, exist_ok=True)
        try:
            if src_dir is not None:
                if dest.exists():
                    shutil.rmtree(dest, ignore_errors=True)
                shutil.copytree(src_dir, dest)
                return str(dest)
            if src_zip is not None:
                zip_dest = (install_root / src_zip.name).resolve()
                if zip_dest.parent != install_root:
                    return None
                if dest.exists():
                    shutil.rmtree(dest, ignore_errors=True)
                shutil.copy2(src_zip, zip_dest)
                return str(zip_dest)
        except OSError:
            return None
        return None

    async def load(self, plugin_id: str,
                   manifest: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """加载插件: 校验清单 -> 导入入口 -> on_load -> 登记落库。"""
        pid = str(plugin_id)
        if pid in self.records and (self.records[pid].module is not None
                                    or self.records[pid].sandbox is not None):
            return {"ok": True, "plugin_id": pid, "state": self.records[pid].state,
                    "message": "已在内存中, 需要重载请用 reload"}
        found = self._find(pid)
        if not found:
            raise PluginLoadError("未发现插件 %s (目录: %s)" % (pid, self.install_dir()))
        root = Path(found["root"]) if found.get("root") else None
        raw = manifest if manifest is not None else found.get("manifest")
        known = set(self.records) | {d.get("plugin_id") for d in self.discover()
                                     if d.get("plugin_id") and d.get("plugin_id") != pid}
        allow_internal = manifest is None and found.get("kind") == "directory"
        v = validate_manifest(raw, known_plugin_ids=known,
                              allow_internal=allow_internal)
        if not v.ok:
            self.stats["failed"] += 1
            await self.audit(pid, "plugin.invalid_manifest", {"errors": v.errors},
                             blocking=True)
            raise ManifestError("插件 %s 清单校验失败" % pid, v.errors)
        m = v.manifest
        rec = PluginRecord(pid, m, found.get("kind", "directory"),
                           found.get("source", ""), root)
        # P1-4: 归属租户落位 (manifest 显式字段 > pending 预登记 > 落库
        # manifest JSON); 拿不到就是 None → store_query 拒绝 (fail-closed)。
        owner = self._resolve_installer_owner(pid, m)
        if owner:
            rec.installer_owner = owner
        rec.validation = v
        rec.review = {"ok": True, "errors": [], "warnings": v.warnings,
                      "permissions": list(m.get("permissions") or []),
                      "trust": "full_trust" if self.full_trust() else "declared",
                      "full_trust": self.full_trust(),
                      "validated_at": time.time()}
        # 记录**原始**清单里的 isolation 声明。清单校验会把缺失的 isolation
        # 补成 "inprocess", 所以只能用校验前的 raw 判定"到底有没有声明" ——
        # 否则审计与强制隔离都分不清"没声明"(该提示补声明) 和
        # "显式声明了 inprocess"(明确拒绝)。
        rec.review["isolation_declared"] = bool(
            isinstance(raw, dict) and str(raw.get("isolation") or "").strip())
        if root is None:
            # zip: 先解包再加载
            root = self._extract_zip(Path(found["source"]), pid)
            rec.root = root
            rec.kind = "zip"
        # 强制隔离 (enforce 模式): 非官方插件必须声明可验证的隔离边界,
        # 否则 **fail-closed** —— 拒绝加载并写审计, 绝不降级放行。
        # 官方插件与 audit 模式的行为与今天完全一致 (一行不变)。
        if self.isolation_policy() == piso.POLICY_ENFORCE:
            dec = self._isolation_decision(rec, raw_manifest=raw)
            if dec.blocked:
                self.stats["failed"] += 1
                rec.state = "blocked"
                rec.last_error = dec.reason
                rec.last_error_at = time.time()
                rec.review["failed_reason"] = "isolation_blocked"
                rec.review["isolation"] = dec.public()
                self.records[pid] = rec
                await self.audit(pid, "plugin.isolation_blocked",
                                 {"error": dec.reason,
                                  "reason_code": dec.reason_code,
                                  "policy": dec.policy,
                                  "declared": dec.declared,
                                  "source": rec.source},
                                 blocking=True)
                self.publish_state(rec, "blocked", dec.reason)
                await self._persist(rec, state="blocked")
                raise PluginLoadError(dec.reason)
            # container 声明: 本机没有可验证的容器运行时, 统一按宿主拉起的
            # 子进程执行 (子进程侧再叠文件系统白名单)。这里改写生效模型,
            # 让后面 _use_sandbox / unload / disable 的子进程分支全部成立,
            # 避免"声明了容器却实际同进程裸跑"这种假隔离。
            if rec.isolation == piso.ISOLATION_CONTAINER:
                rec.review["isolation_declared"] = piso.ISOLATION_CONTAINER
                rec.review["isolation_effective"] = piso.ISOLATION_SUBPROCESS
                rec.manifest["isolation"] = piso.ISOLATION_SUBPROCESS
        # P4 (opt-in): 清单声明 isolation=subprocess 且 plugins.sandbox_enabled
        # 为真时才分叉; 其余插件在这里**原样**继续走同进程 _import_entry。
        if self._use_sandbox(rec):
            return await self._load_subprocess_plugin(rec, root, m)
        try:
            await self._import_entry(rec, root)
        except Exception as exc:
            self.stats["failed"] += 1
            rec.state = "broken"
            rec.last_error = "%s: %s" % (type(exc).__name__, exc)
            rec.last_error_at = time.time()
            rec.review["failed_reason"] = "load_failed"
            self.records[pid] = rec
            await self.audit(pid, "plugin.load_failed",
                             {"error": rec.last_error, "entrypoint":
                              m.get("entrypoint")}, blocking=True)
            self.publish_state(rec, "broken", rec.last_error)
            await self._persist(rec, state="broken")
            raise
        self.records[pid] = rec
        self._audit_isolation_metadata(rec)
        self.stats["loaded"] += 1
        rec.state = "loaded"
        rec.loaded_at = time.time()
        self._prepare_run_hook(rec)
        try:
            await self._call_hook(rec, "on_load")
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            rec.last_error = "on_load: %s: %s" % (type(exc).__name__, exc)
            rec.last_error_at = time.time()
        await self._persist(rec, state="loaded")
        self.publish_state(rec, "loaded")
        return self.summary(rec)

    def _is_official_market_plugin(self, plugin_id: str) -> bool:
        """Official plugins are root entries in the market, not imported/remote entries."""
        raw = self.cfg("plugins.market_dir", "console/plugins/market")
        root = Path(str(raw))
        root = root if root.is_absolute() else (REPO_ROOT / root)
        for name in (plugin_id, plugin_id.replace(".", "-")):
            if (root / name / MANIFEST_NAME).is_file() or (root / ("%s.zip" % name)).is_file():
                return True
        try:
            return any(entry.is_dir() and self._describe_dir(entry).get("plugin_id") == plugin_id
                       for entry in root.iterdir() if (entry / MANIFEST_NAME).is_file())
        except OSError:
            return False

    def isolation_policy(self) -> str:
        """强制隔离策略模式: ``audit`` (只审计) 或 ``enforce`` (强制阻断)。"""
        mode = str(self.cfg("plugins.enforce_isolation", "audit") or "audit")
        mode = mode.strip().lower()
        return mode if mode in piso.POLICY_MODES else piso.POLICY_AUDIT

    def _isolation_decision(self, rec: PluginRecord,
                            raw_manifest: Optional[Dict[str, Any]] = None
                            ) -> piso.IsolationDecision:
        """对一个插件做隔离判定 (纯函数; 官方插件一律豁免)。

        ``raw_manifest`` 传**校验前**的原始 manifest: 清单校验会把缺失的
        ``isolation`` 补成 ``"inprocess"``, 用校验后的值就分不清
        "没声明"(该提示补声明) 与 "显式声明了 inprocess"(明确拒绝)。
        """
        mf = raw_manifest if isinstance(raw_manifest, dict) else rec.manifest
        return piso.evaluate(mf, rec.root,
                             policy=self.isolation_policy(),
                             official=self._is_official_market_plugin(rec.plugin_id),
                             plugin_id=rec.plugin_id,
                             sandbox_enabled=self.sandbox_enabled())

    def _audit_isolation_metadata(self, rec: PluginRecord) -> None:
        """Warn only: preserve existing plugin loading behavior by default."""
        if not bool(self.cfg("plugins.audit_unclassified_isolation", True)):
            return
        # 用**原始**清单的声明判定 (校验后的 manifest 总有 isolation="inprocess"),
        # 否则"没声明"与"显式声明 inprocess"分不开, 审计会永远沉默。
        declared = bool(rec.review.get("isolation_declared"))
        if not declared and not self._is_official_market_plugin(rec.plugin_id):
            self.audit(rec.plugin_id, "plugin.isolation_unclassified", {
                "source": rec.source, "warning": "非官方插件未声明 isolation，继续使用现有默认 inprocess",
            })

    # ------------------------------------------------------------ 子进程加载
    def _make_sandbox(self, rec: PluginRecord):

        """建一个子进程句柄 (真 ctx: 权限/审计/高危闸门都在宿主侧再校验)。"""
        from .plugin_sandbox import SandboxProcess
        ctx = self._context(rec)
        # 强制隔离 (enforce 模式): 把文件系统白名单 spec 交给子进程, 子进程侧
        # 装审计钩子 (真执行)。audit 模式 / 官方插件 -> None = 行为完全不变。
        spec = None
        if self.isolation_policy() == piso.POLICY_ENFORCE:
            spec = piso.build_fs_guard_spec(
                rec.manifest, rec.root or Path("."),
                policy=self.isolation_policy(),
                sandbox_enabled=self.sandbox_enabled())
        return SandboxProcess(self, rec.plugin_id, rec.root or Path("."),
                              rec.manifest, ctx,
                              timeout=self.sandbox_timeout(),
                              mem_mb=self.sandbox_mem_mb(),
                              fs_guard_spec=spec)

    async def _load_subprocess_plugin(self, rec: PluginRecord, root: Path,
                                      m: Dict[str, Any]) -> Dict[str, Any]:
        """opt-in 分支: 拉起子进程 -> on_load -> 登记 (其它语义与 load 一致)。"""
        from .plugin_sandbox import SandboxHookError
        pid = rec.plugin_id
        rec.root = root
        proc = self._make_sandbox(rec)
        rec.sandbox = proc
        try:
            await proc.start()
            # Advisory 内存上限只写进审计文案, 明确标注"未强制执行"。
            await self.audit(pid, "plugin.sandbox_started",
                             {"isolation": "subprocess", "pid": proc.pid,
                              "timeout_s": self.sandbox_timeout(),
                              "mem_limit_advisory_mb": self.sandbox_mem_mb(),
                              "mem_limit_enforced": False},
                             blocking=True)
            try:
                await proc.call_lifecycle("on_load",
                                          timeout=self.sandbox_timeout())
            except SandboxHookError as exc:
                # 钩子里抛异常不代表加载失败 (与同进程 load 的语义一致)
                rec.last_error = "on_load: %s" % exc
                rec.last_error_at = time.time()
        except Exception as exc:
            self.stats["failed"] += 1
            rec.state = "broken"
            rec.last_error = "%s: %s" % (type(exc).__name__, exc)
            rec.last_error_at = time.time()
            rec.review["failed_reason"] = "sandbox_start_failed"
            self.records[pid] = rec
            try:
                await asyncio.wait_for(proc.stop(), timeout=3)
            except Exception:
                pass
            await self.audit(pid, "plugin.load_failed",
                             {"error": rec.last_error, "isolation": "subprocess",
                              "entrypoint": m.get("entrypoint"),
                              "stderr_tail": proc.stderr_tail[-500:]},
                             blocking=True)
            self.publish_state(rec, "broken", rec.last_error)
            await self._persist(rec, state="broken")
            raise
        self.records[pid] = rec
        self._audit_isolation_metadata(rec)
        self.stats["loaded"] += 1
        rec.state = "loaded"
        rec.loaded_at = time.time()
        self._prepare_run_hook(rec)                 # instance=None -> no-op
        await self._persist(rec, state="loaded")
        self.publish_state(rec, "loaded")
        # 子进程的 wait() 直接交给现有 supervisor (退避/熔断策略原样复用)
        self._spawn_task(rec)
        return self.summary(rec)

    # ------------------------------------------------------------ 加载
    async def _exec_blocking(self, fn: Callable[[], Any]) -> None:
        """P2-11: 把插件模块的同步顶层执行放进线程池并加超时闸。

        为什么不能直接 exec/import: ``asyncio.wait_for`` 只能在 await 点
        取消, 模块顶层是同步 CPU 代码 —— ``while True: pass`` 会在事件循环
        线程里永久占死, 连健康检查都不再响应 (审计 P2-11 的原始形态)。
        现在线程池里执行, 主循环拿 wait 超时后立即抛 :class:`PluginLoadError`,
        load() 的失败路径会把插件标 broken。
        已知取舍: 线程无法强杀, 超时的插件代码会继续占住一个工作线程直到
        自然结束 (泄漏一个僵尸线程); 这是"整站卡死"与"有限泄漏"之间的
        刻意选择, 彻底隔离需要子进程执行器 (模块 docstring 设计取舍)。
        超时前插件顶层已产生的全局副作用 (改 os.environ / 注册 atexit 等)
        无法撤回 —— 因此 sys.modules 里那半初始化的模块必须立刻摘除,
        防止后续 import 拿到它。
        """
        timeout = self.load_timeout()
        loop = asyncio.get_running_loop()
        fut = loop.run_in_executor(None, fn)
        try:
            await asyncio.wait_for(fut, timeout=timeout)
        except (asyncio.TimeoutError, TimeoutError):
            raise PluginLoadError("插件加载超时 (%.0fs)" % timeout)

    async def _import_entry(self, rec: PluginRecord, root: Path) -> None:
        # 文件沙箱: 只包住模块顶层代码的 exec/import 期 (与补丁生命周期
        # 严格成对, finally 一定恢复原函数, 不影响宿主其余运行时)。
        fs_sb = self._make_fs_sandbox(rec, root)
        if fs_sb is not None:
            fs_sb.install()
        try:
            await self._import_entry_inner(rec, root)
        finally:
            if fs_sb is not None:
                fs_sb.uninstall()

    async def _import_entry_inner(self, rec: PluginRecord, root: Path) -> None:
        entry = str(rec.manifest.get("entrypoint") or "")
        mod_path, attr = entry.split(":", 1) if ":" in entry else (entry, None)
        mod_name = "dyplugin_%s" % re_sub(rec.plugin_id)
        if mod_path.endswith(".py"):
            f = self._entry_path(root, mod_path)
            spec = importlib.util.spec_from_file_location(mod_name, f)
            if spec is None or spec.loader is None:
                raise PluginLoadError("无法为 %s 创建 import spec" % f)
            # module_from_spec 在主线程创建 (P2-11 注): spec/loader 是纯
            # 数据结构, 创建无副作用; 有副作用的是 exec_module (顶层代码)。
            mod = importlib.util.module_from_spec(spec)
            sys.modules[mod_name] = mod        # 注册时序保持现状 (先注册后执行)
            try:
                await self._exec_blocking(lambda: spec.loader.exec_module(mod))
            except BaseException:
                sys.modules.pop(mod_name, None)
                raise
        else:
            # 合成包: 让插件内部可以相对导入, 同时不污染全局模块名
            pkg_name = mod_name + "_pkg"
            pkg = types.ModuleType(pkg_name)
            pkg.__path__ = [str(root)]                    # type: ignore[attr-defined]
            pkg.__package__ = pkg_name
            sys.modules[pkg_name] = pkg
            full = "%s.%s" % (pkg_name, mod_path)
            try:
                # import_module 同样会执行模块顶层代码 (与 exec_module 同
                # 一个卡死面), 所以也走 _exec_blocking (P2-11)。线程函数
                # 通过 mod_holder 把结果带回协程侧。
                mod_holder: List[Any] = []

                def _import() -> None:
                    mod_holder.append(importlib.import_module(full))

                await self._exec_blocking(_import)
                mod = mod_holder[0]
            except BaseException:
                sys.modules.pop(pkg_name, None)
                sys.modules.pop(full, None)
                raise
        rec.module = mod
        rec.instance = self._build_instance(rec, mod, attr)
        rec.root = root

    def _build_instance(self, rec: PluginRecord, mod: Any,
                        attr: Optional[str]) -> Any:
        cands: List[Any] = []
        if attr:
            if not hasattr(mod, attr):
                raise PluginLoadError("入口属性 %r 在模块里不存在" % attr)
            cands.append(getattr(mod, attr))
        else:
            # 优先级: 工厂/类 > 模块本身。模块兜底放在最后, 否则一个"顺手写了
            # setup() 的模块"会被当成裸模块对象, 钩子全落在模块上而不是实例上。
            for c in ENTRY_CANDIDATES:
                if hasattr(mod, c):
                    cands.append(getattr(mod, c))
            cands.append(mod)
        ctx = self._context(rec)
        last: Optional[BaseException] = None
        for cand in cands:
            try:
                if isinstance(cand, types.ModuleType):
                    return cand
                if inspect.isclass(cand):
                    init = cand.__dict__.get("__init__")
                    if init is None or not wants_ctx(init):
                        return cand()
                    return cand(ctx)
                if callable(cand):
                    r = cand(ctx) if wants_ctx(cand) else cand()
                    return r if r is not None else cand
                return cand
            except TypeError as exc:
                last = exc
                continue
        raise PluginLoadError("入口不可用: %s" % (last or "没有可用入口"))

    def _context(self, rec: PluginRecord) -> PluginContext:
        """插件 context 只建一次并缓存在 record 上 (统计/订阅才是连续的)。"""
        if rec.ctx is None:
            rec.ctx = PluginContext(_HostBridge(self), rec.plugin_id,
                                    rec.manifest,
                                    self._load_plugin_config(rec.plugin_id))
        return rec.ctx

    def _load_plugin_config(self, plugin_id: str) -> Dict[str, Any]:
        # (W2) 设置统一经 Settings.set 落库, 键为 ``cfg.<path>``; 而这里原来
        # 直接读裸键 ``plugin_config.<id>`` —— 结果「面板保存配置 -> reload
        # 重新应用」根本不生效 (保存写进 cfg.plugin_config.<id>, 加载却读旧键)。
        # 修正: 先读 cfg 前缀键, 兼容历史裸键。
        v = self.store.get_setting("cfg.plugin_config.%s" % plugin_id)
        if not isinstance(v, dict):
            v = self.store.get_setting("plugin_config.%s" % plugin_id, {})
        return v if isinstance(v, dict) else {}

    # ------------------------------------------------------------ 钩子
    def _prepare_run_hook(self, rec: PluginRecord) -> None:
        inst = rec.instance
        rec.run_hook = None
        for name in RUN_HOOKS:
            fn = getattr(inst, name, None)
            if fn is not None and callable(fn):
                rec.run_hook = fn
                break

    async def _call_hook(self, rec: PluginRecord, name: str,
                         *args: Any) -> Any:
        # P4: 子进程插件的钩子在子进程里执行 (进程已停则静默跳过)。
        # 判定必须看 sandbox 是否存在, 而不是清单声明 —— 开关关闭时清单
        # 仍写 subprocess 的插件走的是同进程加载 (rec.sandbox 为 None)。
        if rec.sandbox is not None:
            proc = rec.sandbox
            if proc is None or not proc.is_running:
                return None
            return await proc.call_lifecycle(name, *args,
                                             timeout=self.sandbox_timeout())
        fn = getattr(rec.instance, name, None)
        if fn is None or not callable(fn):
            return None
        return await asyncio.wait_for(
            call_maybe_await(fn, *args), timeout=self.hook_timeout())

    def get_record(self, plugin_id: str) -> Optional[PluginRecord]:
        """按 ID 取已载入记录，兼容横杠、点号与 manifest plugin_id 互查。"""
        sid = str(plugin_id)
        if sid in self.records:
            return self.records[sid]
        alt1 = sid.replace("-", ".")
        if alt1 in self.records:
            return self.records[alt1]
        alt2 = sid.replace(".", "-")
        if alt2 in self.records:
            return self.records[alt2]
        for rec in self.records.values():
            if rec.plugin_id == sid or getattr(rec, "dir_name", "") == sid:
                return rec
            if (rec.manifest or {}).get("plugin_id") == sid:
                return rec
        return None

    # ------------------------------------------------------------ 启停
    async def enable(self, plugin_id: str) -> Dict[str, Any]:
        """启用: on_enable -> 建订阅 -> 拉起独立任务。"""
        rec = self.get_record(plugin_id)
        # P4: 子进程插件的 module 永远是 None, 但 sandbox 非空即"已加载"。
        if not rec or (rec.module is None and rec.sandbox is None):
            r = await self.load(str(plugin_id))
            rec = self.get_record(plugin_id) or self.records.get(str(plugin_id))
        if not rec:
            raise PluginLoadError("插件未能成功加载: %s" % plugin_id)
        if rec.enabled:
            out = self.summary(rec)
            out["message"] = "已经处于启用状态"
            return out
        await self._call_hook(rec, "on_enable")
        self._attach_subscriptions(rec)
        rec.enabled = True
        rec.state = "enabled"
        rec.enabled_at = time.time()
        rec.stop_event = asyncio.Event()
        self._spawn_task(rec)
        self.stats["enabled"] += 1
        await self._persist(rec, state="enabled")
        self.publish_state(rec, "enabled")
        await self.audit(rec.plugin_id, "plugin.enabled",
                         {"version": rec.manifest.get("version")},
                         blocking=True)
        return self.summary(rec)

    async def disable(self, plugin_id: str, persist: bool = True) -> Dict[str, Any]:
        """禁用: 摘订阅 -> 停任务 -> on_disable。

        ``persist=False`` 用于关停路径: 进程退出时插件当然停了, 但 ``plugins`` 表里
        必须保留"上次是启用的", 否则重启后 ``restore()`` 不会把它拉起来。
        """
        rec = self.get_record(plugin_id)
        if not rec:
            raise PluginLoadError("插件未加载: %s" % plugin_id)
        async with rec.teardown_lock:
            if rec.state == "disabled" and persist:
                # 前一次禁用可能是 persist=False，显式禁用仍须落库。
                await self._persist(rec, state="disabled")
            elif rec.state not in ("disabled", "unloaded"):
                await self._disable(rec, persist)
            return self.summary(rec)

    async def _disable(self, rec: PluginRecord, persist: bool) -> None:
        was_enabled = rec.enabled
        rec.enabled = False
        rec.stop_event.set()
        for sub in rec.subs + rec.dynamic_subs:
            try:
                self.bus.unsubscribe(sub=sub)
            except Exception:
                pass
        rec.subs = []
        rec.dynamic_subs = []
        await self._stop_task(rec, was_enabled=was_enabled)
        rec.state = "disabled"
        if rec.sandbox is None:
            try:
                await self._call_hook(rec, "on_disable")
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                rec.last_error = "on_disable: %s" % exc
        self.stats["disabled"] += 1
        if persist:
            await self._persist(rec, state="disabled")
        self.publish_state(rec, "disabled")
        await self.audit(rec.plugin_id, "plugin.disabled",
                         {"version": rec.manifest.get("version"),
                          "persist": bool(persist)},
                         blocking=True)

    async def unload(self, plugin_id: str) -> Dict[str, Any]:
        """卸载: 禁用 + on_unload + 释放模块引用。"""
        rec = self.get_record(plugin_id)
        if not rec:
            return {"ok": True, "plugin_id": plugin_id, "message": "本来就没加载"}
        async with rec.teardown_lock:
            if rec.state == "unloaded":
                return self.summary(rec)
            if rec.enabled:
                await self._disable(rec, persist=False)
            elif rec.sandbox is not None and (rec.state != "disabled"
                                              or rec.sandbox.is_running):
                # 子进程在 load 时就已受监管，即使从未启用也要停止监管和进程。
                await self._stop_task(rec, was_enabled=False)
            if rec.sandbox is None:
                try:
                    await self._call_hook(rec, "on_unload")
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    rec.last_error = "on_unload: %s" % exc
            rec.sandbox = None
            rec.instance = None
            rec.module = None
            rec.state = "unloaded"
            self._drop_modules(rec)
            return self.summary(rec)

    def _drop_modules(self, rec: PluginRecord) -> None:
        """把插件的模块从 sys.modules 里摘掉, 便于 reload 拿到新代码。"""
        prefix = "dyplugin_%s" % re_sub(rec.plugin_id)
        for name in [n for n in list(sys.modules)
                     if n == prefix or n.startswith(prefix + ".")]:
            sys.modules.pop(name, None)
        sys.path = [p for p in sys.path
                    if rec.root is None or str(rec.root) not in str(p)]

    async def reload(self, plugin_id: str) -> Dict[str, Any]:
        """重载: 卸载 -> 重新发现 -> 加载 -> (原来启用则重新启用)。"""
        pid = str(plugin_id)
        was_enabled = bool(self.records.get(pid) and self.records[pid].enabled)
        await self.unload(pid)
        self.records.pop(pid, None)
        r = await self.load(pid)
        if was_enabled:
            r = await self.enable(pid)
        try:
            await self.audit(pid, "plugin.reloaded",
                             {"was_enabled": was_enabled,
                              "version": (self.records[pid].manifest
                                          .get("version")
                                          if pid in self.records else None)},
                             blocking=True)
        except Exception:                                # 审计失败不影响重载
            pass
        return {"ok": True, "reloaded": pid, **r}

    async def uninstall(self, plugin_id: str,
                        remove_files: bool = True) -> Dict[str, Any]:
        """卸载并删掉安装目录里的文件。"""
        pid = str(plugin_id)
        await self.unload(pid)
        rec = self.records.pop(pid, None)
        self._record_owners.pop(pid, None)
        self._pending_owners.pop(pid, None)
        self.bus.unsubscribe_plugin(pid)
        await self.store.submit(
            "DELETE FROM plugins WHERE plugin_id=?", (pid,))
        # (W2) 卸载残留清理: 配置 (面板表单保存的) 随插件一起删; 注意
        # settings 键实际落库带 cfg. 前缀 (Settings.set 统一加的), 历史裸键
        # 也一并清。plugins.review.<id> 是市场侧对"当时的文件指纹"的研判
        # 存证, 属审计凭据, 不随卸载清除。
        for ckey in ("cfg.plugin_config.%s" % pid, "plugin_config.%s" % pid):
            await self.store.submit(
                "DELETE FROM settings WHERE key=?", (ckey,))
        await self.store.flush()
        removed: List[str] = []
        if remove_files:
            desc = self._find(pid)
            if desc:
                p = Path(desc["source"])
                install_root = self.install_dir().resolve()
                try:
                    if p.is_symlink():
                        if p.parent.resolve() != install_root:
                            raise PluginLoadError("卸载符号链接目标越界: %s" % p)
                        p.unlink()
                        removed.append(str(p))
                    else:
                        resolved = p.resolve()
                        if resolved.parent != install_root:
                            raise PluginLoadError("卸载目标越界: %s" % p)
                        if resolved.is_dir():
                            shutil.rmtree(resolved, ignore_errors=True)
                            removed.append(str(resolved))
                        elif resolved.is_file():
                            resolved.unlink()
                            removed.append(str(resolved))
                except (OSError, PluginLoadError) as exc:
                    removed.append("删除失败 %s: %s" % (p, exc))
        self.stats["uninstalled"] += 1
        self.bus.publish("plugin.state",
                         {"plugin_id": pid, "state": "uninstalled",
                          "version": (rec.manifest.get("version") if rec else None),
                          "error": None, "restarts": 0, "crashes": 0},
                         source="plugin_host")
        await self.audit(pid, "plugin.uninstalled", {"removed": removed},
                             blocking=True)
        return {"ok": True, "plugin_id": pid, "removed": removed}

    # ------------------------------------------------------------ 批量
    async def load_all(self, enable_db_state: bool = True) -> Dict[str, Any]:
        """扫描安装目录并加载全部插件。单个失败不影响其它。"""
        if not self.enabled():
            return {"loaded": 0, "message": "plugins.enabled=false, 跳过加载"}
        want = self._db_states() if enable_db_state else {}
        found = self.discover()
        out: List[Dict[str, Any]] = []
        ok = 0
        for d in found:
            pid = d.get("plugin_id")
            if not pid:
                out.append({"plugin_id": None, "ok": False,
                            "error": d.get("error") or "manifest 缺少 plugin_id",
                            "source": d.get("source")})
                continue
            if pid in self.records:
                continue
            try:
                await self.load(pid)
                if want.get(pid) == "enabled":
                    await self.enable(pid)
                ok += 1
            except Exception as exc:
                out.append({"plugin_id": pid, "ok": False,
                            "error": "%s: %s" % (type(exc).__name__, exc),
                            "source": d.get("source")})
        # 登记在库但磁盘上已经没有 -> 标 broken
        for pid, st in want.items():
            if pid not in self.records and not any(
                    d.get("plugin_id") == pid for d in found):
                self.records[pid] = PluginRecord(
                    pid, {"plugin_id": pid, "name": pid, "version": "0",
                          "author": "", "description": "", "permissions": [],
                          "entrypoint": "", "event_subscriptions": [], "ui": [],
                          "config": {}, "requires": {}},
                    "missing", "")
                self.records[pid].state = "broken"
                self.records[pid].last_error = "磁盘上找不到插件文件"
                out.append({"plugin_id": pid, "ok": False, "error":
                            "磁盘上找不到插件文件", "source": None})
        return {"loaded": ok, "discovered": len(found),
                "errors": out}

    async def restore(self) -> Dict[str, Any]:
        """启动时恢复上次启用的插件 (受 plugins.enabled 开关控制)。"""
        if not self.enabled():
            return {"loaded": 0, "message": "plugins.enabled=false"}
        if not self.cfg("plugins.auto_start", True):
            return {"loaded": 0, "message": "plugins.auto_start=false"}
        return await self.load_all(enable_db_state=True)

    async def stop_all(self, timeout: float = 5.0) -> int:
        """停机只回收运行时，不改写下次启动时要恢复的启停配置。"""
        n = 0
        for pid in list(self.records):
            rec = self.records[pid]
            rec.stop_event.set()
            try:
                if rec.sandbox is not None:
                    # load 即启动子进程；已禁用的残留句柄也释放，但不重复计数。
                    active = rec.enabled or rec.sandbox.is_running
                    await self.unload(pid)
                    n += int(active)
                elif rec.enabled:
                    await self.disable(pid, persist=False)
                    n += 1
            except Exception:
                pass
        await self.bus.drain(timeout=timeout)
        return n

    # ------------------------------------------------------------ 订阅
    def _attach_subscriptions(self, rec: PluginRecord) -> None:
        for name in rec.manifest.get("event_subscriptions") or []:
            sub = self.bus.subscribe(name, self._make_handler(rec, str(name)),
                                     plugin_id=rec.plugin_id,
                                     label="plugin:" + rec.plugin_id)
            rec.subs.append(sub)

    def _make_handler(self, rec: PluginRecord, event: str) -> Callable:
        attr = "on_" + event.replace(".", "_").replace("*", "all")

        async def _h(ev: Event) -> None:
            # P4: 子进程插件 -> 把事件转发过去由子进程分发 (失败只计数)。
            # 与 _call_hook 同理: 只有真的拉起了子进程才转发。
            if rec.sandbox is not None:
                proc = rec.sandbox
                if proc is None or not proc.is_running or not rec.enabled:
                    return
                try:
                    await asyncio.wait_for(
                        proc.send_event(ev.name, ev.payload, source=ev.source,
                                        account_id=ev.account_id,
                                        room_id=ev.room_id),
                        timeout=self.sandbox_timeout())
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    rec.handler_errors += 1
                    rec.last_error = "on %s: %s: %s" % (event,
                                                        type(exc).__name__, exc)
                    rec.last_error_at = time.time()
                    self.audit(rec.plugin_id, "plugin.handler_error",
                               {"event": event,
                                "error": "%s: %s" % (type(exc).__name__, exc),
                                "isolation": "subprocess"})
                return
            inst = rec.instance
            if inst is None or not rec.enabled:
                return
            fn = getattr(inst, attr, None)
            if fn is None:
                fn = getattr(inst, "on_event", None)
            if fn is None:
                rec.unhandled[event] = rec.unhandled.get(event, 0) + 1
                return
            try:
                r = fn(ev)
                if inspect.isawaitable(r):
                    await asyncio.wait_for(r, timeout=self.hook_timeout())
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                # 事件回调异常单独计数, 不升级为"崩溃"重启 (见模块 docstring)
                rec.handler_errors += 1
                rec.last_error = "on %s: %s: %s" % (event, type(exc).__name__, exc)
                rec.last_error_at = time.time()
                self.audit(rec.plugin_id, "plugin.handler_error",
                           {"event": event,
                            "error": "%s: %s" % (type(exc).__name__, exc)})

        _h.__name__ = attr
        return _h

    # ------------------------------------------------------------ 任务
    def _spawn_task(self, rec: PluginRecord) -> None:
        # P4: 子进程插件的"任务体"就是 wait() —— 交给同一个 supervisor,
        # 崩溃/非 0 退出仍由既有退避 + 熔断策略决定重启节奏。
        # 只有确实起了子进程才走 _run_sandbox; 开关关闭时清单声明 subprocess
        # 的插件仍是同进程实例, 必须落到 _run_plugin。
        if rec.sandbox is not None:
            self.sup.spawn(rec.task_name, lambda: self._run_sandbox(rec))
            return
        self.sup.spawn(rec.task_name, lambda: self._run_plugin(rec))

    async def _run_sandbox(self, rec: PluginRecord) -> None:
        """子进程长驻任务体: 进程死了/非 0 退出 = 崩溃, 抛给 supervisor。"""
        from .plugin_sandbox import SandboxHookError
        proc = rec.sandbox
        try:
            if proc is None or not proc.is_running:
                # 重启路径: 起新进程并重放 on_load/on_enable
                proc = self._make_sandbox(rec)
                rec.sandbox = proc
                await proc.start()
                # SEC-51: 沙箱生命周期钩子失败不能吞掉，需终止子进程并向外抛出
                try:
                    await proc.call_lifecycle("on_load",
                                              timeout=self.sandbox_timeout())
                except SandboxHookError as exc:
                    rec.last_error = "on_load: %s" % exc
                    await proc.kill(reason="on_load 初始化失败")
                    raise PluginError("沙箱插件 on_load 初始化失败: %s" % exc)
                try:
                    await proc.call_lifecycle("on_enable",
                                              timeout=self.sandbox_timeout())
                except SandboxHookError as exc:
                    rec.last_error = "on_enable: %s" % exc
                    await proc.kill(reason="on_enable 初始化失败")
                    raise PluginError("沙箱插件 on_enable 初始化失败: %s" % exc)
            rc = await proc.wait()
            if proc.killed or int(rc or 0) != 0:
                raise PluginError("插件子进程异常退出 (returncode=%r, killed=%s)"
                                  % (rc, proc.killed))
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            rec.crashes += 1
            rec.last_error = "%s: %s" % (type(exc).__name__, exc)
            rec.last_error_at = time.time()
            rec.state = "crashed"
            self.stats["crashes"] += 1
            self.audit(rec.plugin_id, "plugin.crashed",
                       {"error": rec.last_error, "crashes": rec.crashes,
                        "isolation": "subprocess",
                        "returncode": getattr(proc, "returncode", None),
                        "stderr_tail": (getattr(proc, "stderr_tail", "") or "")[-500:]})
            self.publish_state(rec, "crashed", rec.last_error)
            raise
        else:
            rec.state = "done"
            self.publish_state(rec, "done")

    async def _run_plugin(self, rec: PluginRecord) -> None:
        """插件长驻任务体。抛异常 = 崩溃, 由 TaskSupervisor 退避重启。"""
        try:
            if rec.run_hook is None:
                # 纯钩子插件: 没有 run 就空转到被停止, 仍然算"在管的任务"
                await rec.stop_event.wait()
                return
            r = rec.run_hook()
            if inspect.isawaitable(r):
                await r
        except asyncio.CancelledError:
            # 不在这里改 rec.state: 是 disable() 还是 stop_all() 在取消它,
            # 由调用方决定落到哪个状态 (这里改会把它覆盖回 "stopping")。
            raise
        except Exception as exc:
            rec.crashes += 1
            rec.last_error = "%s: %s" % (type(exc).__name__, exc)
            rec.last_error_at = time.time()
            rec.state = "crashed"
            self.stats["crashes"] += 1
            self.audit(rec.plugin_id, "plugin.crashed",
                       {"error": rec.last_error, "crashes": rec.crashes,
                        "in_run_hook": rec.run_hook is not None})
            self.publish_state(rec, "crashed", rec.last_error)
            raise                                   # 交给 supervisor 退避 + 熔断
        else:
            rec.state = "done"
            self.publish_state(rec, "done")

    async def _stop_task(self, rec: PluginRecord, *, was_enabled: bool) -> None:
        # 先停监管，防止钩子超时或进程退出时自动拉起另一份实例。
        try:
            await self.sup.stop_one(rec.task_name, timeout=self.hook_timeout())
        except Exception:
            pass
        proc = rec.sandbox
        if proc is None or not proc.is_running:
            return
        # 单独禁用也会销毁子进程实例，必须在这里完成该实例的卸载。
        # 保留已停句柄供重新启用时走沙箱重启路径，不回退到宿主执行钩子。
        hooks = ("on_disable", "on_unload") if was_enabled else ("on_unload",)
        try:
            for hook in hooks:
                if not proc.is_running:
                    break
                try:
                    await proc.call_lifecycle(hook, timeout=self.hook_timeout())
                except Exception as exc:
                    rec.last_error = "%s: %s" % (hook, exc)
                    rec.last_error_at = time.time()
        finally:
            try:
                await asyncio.wait_for(proc.stop(), timeout=self.hook_timeout() + 1)
            except Exception:
                if proc.is_running:
                    await proc.kill(reason="插件关停失败")

    # ------------------------------------------------------------ 持久化
    def _db_states(self) -> Dict[str, str]:
        rows = self.store.query("SELECT plugin_id, state FROM plugins")
        return {r["plugin_id"]: r["state"] for r in rows}

    async def _persist(self, rec: PluginRecord, state: str) -> None:
        m = dict(rec.manifest)
        m.pop("installer_owner", None)
        review = dict(rec.review)
        review["state"] = state
        review["crashes"] = rec.crashes
        if rec.installer_owner:
            review["installer_owner"] = rec.installer_owner
        if rec.last_error:
            review["last_error"] = rec.last_error
        await self.store.submit(
            "INSERT OR REPLACE INTO plugins(plugin_id,name,version,author,"
            "description,permissions,manifest,state,review,installed_at,updated_at)"
            " VALUES(__PH__)",
            (rec.plugin_id, m.get("name"), m.get("version"), m.get("author"),
             m.get("description"),
             json.dumps(m.get("permissions") or [], ensure_ascii=False),
             json.dumps(m, ensure_ascii=False, default=str), state,
             json.dumps(review, ensure_ascii=False, default=str),
             rec.loaded_at or time.time(), time.time()))
        await self.store.flush()          # 登记后立刻可查 (读前必须 flush)

    # ------------------------------------------------------------ UI
    def _fetcher(self, rec: PluginRecord) -> Callable[[str, Any], Any]:
        inst = rec.instance

        def fetch(source: str, params: Optional[Dict[str, Any]] = None) -> Any:
            if inst is None:
                raise PluginError("插件未加载")
            fn = getattr(inst, source, None)
            if fn is None or not callable(fn):
                raise PluginError("插件对象上没有可调用的 data_source %r" % source)
            if wants_ctx(fn):
                return call_maybe_await(fn, self._context(rec))
            return fn()

        return fetch

    def panels_of(self, rec: PluginRecord) -> List[Dict[str, Any]]:
        return list(rec.manifest.get("ui") or [])

    async def resolve_panel(self, plugin_id: str, panel_key: str,
                            params: Optional[Dict[str, Any]] = None
                            ) -> Dict[str, Any]:
        """把面板声明 + 实际数据组装成前端可直接消费的 JSON。"""
        rec = self.get_record(plugin_id)
        if not rec:
            return {"ok": False, "plugin_id": plugin_id,
                    "error": "插件未加载: %s" % plugin_id, "components": []}
        for p in self.panels_of(rec):
            if isinstance(p, dict) and p.get("key") == panel_key:
                return await pui.build_panel(rec.plugin_id, p,
                                             self._fetcher(rec), params)
        return {"ok": False, "plugin_id": plugin_id, "panel_key": panel_key,
                "error": "面板不存在: %s" % panel_key,
                "available": [p.get("key") for p in self.panels_of(rec)],
                "components": []}

    async def resolve_panels(self, plugin_id: str,
                             params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """组装该插件的全部面板。"""
        rec = self.get_record(plugin_id)
        if not rec:
            return {"ok": False, "plugin_id": plugin_id,
                    "error": "插件未加载: %s" % plugin_id, "panels": []}
        fetch = self._fetcher(rec)
        panels = [await pui.build_panel(rec.plugin_id, p, fetch, params)
                  for p in self.panels_of(rec)]
        return {"ok": True, "plugin_id": plugin_id, "title":
                rec.manifest.get("name"), "panels": panels,
                "schemas": pui.panel_schemas(rec.plugin_id, self.panels_of(rec))}

    # ------------------------------------------------------------ 视图
    def summary(self, rec: PluginRecord) -> Dict[str, Any]:
        out = rec.public()
        out["ok"] = True
        out["installed"] = True
        return out

    def list_public(self) -> List[Dict[str, Any]]:
        return [r.public() for r in self.records.values()]

    def health(self, plugin_id: str) -> Dict[str, Any]:
        rec = self.get_record(plugin_id)
        if not rec:
            return {"ok": False, "plugin_id": plugin_id,
                    "error": "插件未加载", "state": "missing"}
        task = self.sup.get(rec.task_name) if self.sup is not None else None
        tpub = task.public() if task is not None else {}
        healthy = (rec.state in ("enabled", "loaded", "done", "unloaded")
                   and not rec.last_error)
        return {
            "ok": True,
            "plugin_id": rec.plugin_id,
            "name": rec.manifest.get("name"),
            "version": rec.manifest.get("version"),
            "state": rec.state,
            "enabled": rec.enabled,
            "healthy": healthy,
            "crashes": rec.crashes,
            "handler_errors": rec.handler_errors,
            "restarts": tpub.get("restarts", 0),
            "task_state": tpub.get("state"),
            "next_start_at": tpub.get("next_start_at"),
            "uptime_s": tpub.get("uptime_s"),
            "last_error": rec.last_error,
            "last_error_at": rec.last_error_at,
            "loaded_at": rec.loaded_at,
            "enabled_at": rec.enabled_at,
            "has_run_hook": rec.run_hook is not None,
            # P4: 子进程隔离信息。mem 上限是 **Advisory** (Windows 没有
            # setrlimit), 只声明不执行 —— mem_limit_enforced 永远为 False。
            "isolation": rec.isolation,
            "sandbox": (rec.sandbox.public() if rec.sandbox is not None else None),
            "mem_limit_advisory_mb": (self.sandbox_mem_mb()
                                      if rec.sandbox is not None else None),
            "mem_limit_enforced": False,
            "subscriptions": [s.public() for s in rec.subs],
            "unhandled_events": dict(rec.unhandled),
            "validation": rec.validation.public(),
            "review": rec.review,
            "context": rec.ctx.info() if rec.ctx is not None else {},
            "full_trust": self.full_trust(),
        }

    def status(self) -> Dict[str, Any]:
        return {
            "enabled": self.enabled(),
            "full_trust": self.full_trust(),
            "install_dir": str(self.install_dir()),
            "install_dir_exists": self.install_dir().exists(),
            "plugins": len(self.records),
            "by_state": _count([r.state for r in self.records.values()]),
            "stats": dict(self.stats),
            "bus": self.bus.status(),
            "component_types": [c["type"] for c in pui.component_types()["components"]],
        }

    def catalog(self) -> Dict[str, Any]:
        """插件相关静态元数据 (权限表 + 组件表 + 事件表)。"""
        return {"permissions": permission_catalog(),
                "ui": pui.component_types(),
                "platform_version": PLATFORM_VERSION}


# ====================================================================== helpers
def _tenant_scope_for(owner: str) -> Any:
    """P1-4: 为插件构造归属租户的 TenantScope。

    * ``owner_id`` = 安装者 id —— 挂 owner_id 列的表按属主过滤;
    * ``account_ids`` 恒为空 —— account_id 维度 fail-closed (带 account_id
      的表返回空集)。插件租户名下的账号绑定是安装链路的扩展项, 由 api.py
      侧 (波 2) 后续按需传入; 在没有这份数据之前, 空集是唯一安全缺省;
    * ``owner == "admin"`` → is_admin=True 全量 —— 本地单管理员模式
      (默认播种账号 id 固定为 admin) 下插件功能与旧版完全一致, 不受收口影响。
    """
    from .store import TenantScope        # 函数内 import: 避免模块级环
    owner = str(owner)
    return TenantScope(account_ids=(), owner_id=owner, is_admin=(owner == "admin"))


def _tenant_scope_for_user(uid: str) -> Any:
    """为当前 HTTP 非管理员用户构造只读 TenantScope (含其名下账号)。"""
    from .store import TenantScope
    uid_s = str(uid or "").strip()
    if not uid_s:
        return TenantScope(account_ids=(), owner_id="", is_admin=False)
    aids: Tuple[str, ...] = ()
    try:
        from .accounts import store as acc_store
        aids = tuple(
            a.account_id for a in acc_store().list(owner_id=uid_s, is_admin=False)
        )
    except Exception:
        aids = ()
    return TenantScope(account_ids=aids, owner_id=uid_s, is_admin=False)


def current_actor_info() -> Dict[str, Any]:
    """安全门面: 读取当前调用者身份摘要 (供官方套件做多租户隔离与管理员门禁, 无需直引 console.auth)。"""
    try:
        from .auth import current_user_var, in_http_request_var
        raw = current_user_var.get()
        in_http = bool(in_http_request_var.get())
    except Exception:
        raw = None
        in_http = False
    if isinstance(raw, dict):
        uid = str(raw.get("id") or "").strip()
        role = str(raw.get("role") or "")
        is_admin = (role == "admin")
        return {
            "id": uid,
            "role": role,
            "is_admin": is_admin,
            "authenticated": bool(uid),
            "in_http": in_http,
        }
    return {
        "id": "",
        "role": "",
        "is_admin": False,
        "authenticated": False,
        "in_http": in_http,
    }


def check_current_user_feature(feature: str, **kwargs: Any) -> Tuple[bool, str, Dict[str, Any]]:
    """安全门面: 校验当前调用者的 VIP 功能权限 (供官方套件复用, 无需直引 console.user_auth)。"""
    actor = current_actor_info()
    if actor["is_admin"]:
        return True, "", {}
    uid = actor["id"]
    if not uid:
        if actor["in_http"]:
            return False, "未登录，无权调用该功能", {}
        return False, "缺少有效用户身份，拒绝调用受限功能", {}
    try:
        from .user_auth import check_user_feature
        return check_user_feature(uid, feature, **kwargs)
    except Exception as exc:
        return False, "功能权限校验异常: %s" % exc, {}


def im_settings_getter() -> Callable[..., Any]:
    """安全门面: 为官方套件 IMSender 提供真实宿主设置访问器 (仅白名单键, 不可用时 fail-closed)。"""
    _safe_defaults: Dict[str, Any] = {
        "security.allow_write": False,
        "security.allow_order": False,
        "im.kill_switch": True,
        "im.mode": "draft",
        "im.allow_protocol_send": False,
        "im.rate_limit_per_min": 3,
        "im.daily_limit": 50,
        "im.require_human_confirm": True,
        "im.inject_guard": True,
    }

    def _get(path: str, default: Any = None) -> Any:
        key = str(path or "")
        if key not in _IM_GATE_ALLOWED_SETTINGS:
            return default
        try:
            from . import api as apimod
            sg = apimod._state.get("settings")
            if sg is not None:
                v = sg.get(key)
                return default if v is None else v
        except Exception:
            pass
        return _safe_defaults.get(key, default)

    return _get


def re_sub(s: str) -> str:
    """plugin_id -> 合法 python 标识符 (给模块名用)。"""
    return "".join(c if (c.isalnum() or c == "_") else "_" for c in s)


def _single_prefix(names: List[str]) -> Optional[str]:
    """若所有条目都挂在同一个顶层目录下, 返回该目录名 (解包时剥掉)。"""
    tops = {n.split("/", 1)[0] for n in names if "/" in n}
    if len(tops) != 1:
        return None
    top = tops.pop()
    return top if all(n == top or n.startswith(top + "/") for n in names) else None


def _count(vals: List[str]) -> Dict[str, int]:
    out: Dict[str, int] = {}
    for v in vals:
        out[v] = out.get(v, 0) + 1
    return out


def _peer_addr_ok(extensions: Any) -> Tuple[bool, str]:
    """P1-7 连接后复检: 从 httpx 响应的 extensions 里取实际连接的 peer IP
    (httpcore 暴露在 ``extensions["network_stream"].get_extra_info("server_addr")``,
    实测 httpx 0.28 可用), 再过一遍 IP 黑名单。

    为什么要有这道闸: 前置 DNS 校验 (``_host_permissions_ok``) 与真实连接
    是两次独立解析, TTL=0 的 DNS rebinding 可以在两闸之间换答案。连接建立
    后的 peer IP 是**事实**, 没有再被骗的空间 —— 这是 TOCTOU 窗口的唯一
    程序内兜底 (拿不到 peer 信息时只能放过, 靠前置闸兜底, 见下)。
    """
    try:
        ns = (extensions or {}).get("network_stream")
        if ns is None:
            # MockTransport / 自定义 transport / 非 httpcore 后端没有
            # network_stream —— 无从复检, 交回前置闸的判定 (不武断拒绝,
            # 否则测试桩和未来合法后端全被误杀)。
            return True, ""
        peer = ns.get_extra_info("server_addr")
        if not peer:
            return True, ""
        ip_s = peer[0] if isinstance(peer, (tuple, list)) else peer
        ip = ipaddress.ip_address(str(ip_s).strip("[]"))
        return netguard.is_public_ip(ip)
    except Exception:
        # 取不到/解析不了 peer (unix socket、代理私有协议等) 不武断拒绝:
        # 前置闸已做过 URL/DNS 校验, 这里是纵深第二道而非唯一一道。
        return True, ""


def _default_http_getter(url: str, params: Optional[Dict[str, Any]] = None,
                         headers: Optional[Dict[str, str]] = None,
                         timeout: Optional[float] = None) -> Dict[str, Any]:
    """默认 HTTP 实现 (惰性 import httpx, 避免无插件时也占资源)。

    与主路径 (api.py 共享连接池) 的行为对齐说明 (P1-6):
      * 本备用路径固定 ``follow_redirects=False`` —— 3xx 原样返回给插件,
        绝不自动跟随; 主路径开启自动跟随, 其逐跳复检由 api.py 收口 (P0-3
        修复)。两条路径的不变量一致: **每一个实际发出的请求/连接都必须
        过黑名单**, 区别只在"跟随前复检"还是"拒绝跟随"。
      * 两者都在连接建立后按实际 peer IP 复检 (P1-7): 本路径在
        ``_peer_addr_ok``, 共享池侧由 api.py (波 2) 接入同一 netguard 判定。
    """
    import httpx
    async def _go() -> Dict[str, Any]:
        async with httpx.AsyncClient(timeout=timeout or 20.0,
                                     follow_redirects=False) as cl:
            req = cl.build_request("GET", url, params=params, headers=headers)
            r = await cl.send(req, stream=True)
            # 先复检再读 body: peer 落在内网时一个字节都不该读进来
            ok, why = _peer_addr_ok(r.extensions)
            if not ok:
                await r.aclose()
                raise PluginError("连接后复检失败: %s (%s)" % (why, url))
            try:
                cl_hdr = r.headers.get("content-length")
                if cl_hdr and cl_hdr.isdigit() and int(cl_hdr) > 10 * 1024 * 1024:
                    raise PluginError("HTTP 响应体积超限 (>10MB)，已阻断防带宽滥用")
                await r.aread()
                if len(r.content) > 10 * 1024 * 1024:
                    raise PluginError("HTTP 响应体积超限 (>10MB)，已阻断防带宽滥用")
                status, hdrs = r.status_code, r.headers
                text = r.text
            finally:
                await r.aclose()
            return {"status": status, "ok": 200 <= status < 300,
                    "bytes": len(text.encode("utf-8", "replace")),
                    "content_type": hdrs.get("content-type"),
                    "text": text[:200000]}
    return _go()