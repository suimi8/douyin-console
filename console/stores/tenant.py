# -*- coding: utf-8 -*-
"""多租户 SQL 改写引擎与 ContextVar 作用域隔离。"""
from __future__ import annotations

import contextvars
import re
from dataclasses import dataclass
from typing import Any, Dict, FrozenSet, List, Optional, Sequence, Tuple

# ---------------------------------------------------------------- 多租户隔离
#
# 隔离在**数据层**收口: 上层 (api.py) 每个请求设置一次租户上下文, 之后所有
# store.query()/query_one() 自动带上账号 / 属主过滤, 租户读不到别人的行。
#
# 过滤条件**下推到表本身** (FROM 表 → FROM (SELECT * FROM t WHERE ...) t),
# 而不是把整条语句包一层 —— 包一层会让 ORDER BY / GROUP BY / LIMIT 先于
# 过滤生效 (LIMIT 截断的是未过滤的行), 结果既不完整也不安全。
#
# 判定"这张表要不要过滤"靠 PRAGMA table_info 的列集合 (进程内缓存):
#   * 有 owner_id 列  → 按属主过滤 (PII 表, 旧行 owner_id 为 NULL → 不可见);
#   * 有 account_id 列 → 按本租户的账号列表过滤;
#   * 两者都没有 / 命中系统表豁免 → 不过滤。

# 系统 / 共享表: 永远不做租户过滤 (全局配置、审计、目录、租户注册表)。
#
# creator_snapshots (2026-12-11): 抖音博主分析快照按 **owner_id** 隔离。
#   它带 account_id 列, 但 account_id 只是"这条快照是哪个账号采的"这种
#   溯源信息, 不是数据归属维度 —— 若按 account_id 过滤, 租户名下账号列表
#   为空 / 不含该账号时, 属主**自己**的快照会被整片隐藏 (fail-closed 变成
#   "自己看不到自己的数据")。归属只看 owner_id, 故列入豁免表, 由
#   owner_id 精确匹配单独把关 (路由层也逐条按 owner_id 校验)。
_TENANT_EXEMPT_TABLES = frozenset({
    "settings", "plugins", "users", "audit_logs", "ad_slots",
    "self_products", "accounts", "sqlite_sequence", "sqlite_master",
    "sqlite_temp_master", "creator_snapshots", "recording_segments",
})


@dataclass(frozen=True)
class TenantScope:
    """当前上下文的租户身份。

    ``account_ids`` 为空表示"该租户名下没有任何账号" —— 此时读带
    ``account_id`` 的表必须返回空集, 而不是退化成全量。
    """

    account_ids: Tuple[str, ...] = ()
    owner_id: Optional[str] = None
    is_admin: bool = False


# 租户作用域存储: ContextVar 而不是 Store 实例属性 (2026-11-06 审计 P0-2)。
# Store 是进程级单例, 实例属性会让并发请求互踩: A 请求在 await 点挂起期间,
# B 请求 set 的新 scope 会被 A 恢复后的 query() 读到 → 跨租户串数据。
# ContextVar 按 asyncio context 隔离, 每个 HTTP 请求 (每个 task) 各持一份;
# 同步后台线程 (写入队列/维护循环) 各自的 context 从未 set → 拿到哨兵。
# 哨兵语义: 显式区分「从未设置」与「设置过又清除」—— 两者对外都表现为
# None scope (全量放行旧语义), 但分开存便于将来给后台任务绑定专门的
# 系统 scope 做 fail-closed 迁移时, 不至于和"没初始化"混淆。
_NO_SCOPE: Any = object()
_tenant_scope_var: "contextvars.ContextVar[Any]" = contextvars.ContextVar(
    "store_tenant_scope", default=_NO_SCOPE)


_SQL_TOKEN_RE = re.compile(
    r"(?P<ws>\s+)"
    r"|(?P<line_comment>--[^\n]*)"
    r"|(?P<block_comment>/\*.*?\*/)"
    r"|(?P<string>'(?:[^']|'')*')"
    r"|(?P<qident>\"(?:[^\"]|\"\")*\"|`(?:[^`]|``)*`|\[[^\]]*\])"
    r"|(?P<param>\?\d*)"
    r"|(?P<num>\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)"
    r"|(?P<ident>[A-Za-z_][A-Za-z_0-9_$]*)"
    r"|(?P<op><=|>=|<>|!=|\|\||[-+*/%<>=(),.;~&|])"
    r"|(?P<other>.)",
    re.S,
)

# FROM / JOIN 之后可能出现的关键字 —— 它们不是表别名。
_SQL_FROM_STOP_WORDS = frozenset({
    "WHERE", "GROUP", "ORDER", "HAVING", "LIMIT", "OFFSET", "JOIN", "INNER",
    "LEFT", "RIGHT", "FULL", "CROSS", "NATURAL", "ON", "USING", "UNION",
    "INTERSECT", "EXCEPT", "SELECT", "VALUES", "SET", "RETURNING", "WINDOW",
    "PARTITION", "AND", "OR", "NOT", "IS", "IN", "LIKE", "GLOB", "BETWEEN",
    "CASE", "WHEN", "THEN", "ELSE", "END", "AS", "INDEXED", "BY", "NULL",
    "DISTINCT", "ALL", "ANY", "EXISTS", "ASC", "DESC", "COLLATE", "ESCAPE",
    "WITH", "RECURSIVE", "FILTER", "OVER", "DEFAULT", "PRIMARY", "KEY",
    "UNIQUE", "CHECK", "REFERENCES", "CONSTRAINT", "FOREIGN", "DO", "NOTHING",
    "EXCLUDE", "NO", "ACTION", "MATCH", "REGEXP", "NULLS", "FIRST", "LAST",
    "ROW", "ROWS", "RANGE", "GROUPS", "PRECEDING", "FOLLOWING", "UNBOUNDED",
    "CURRENT", "RETURN",
})


def _sql_tokens(sql: str) -> List[Tuple[str, str, int, int]]:
    """把 SQL 切成 (kind, text, start, end); 注释/空白保留但单独标记。"""
    out: List[Tuple[str, str, int, int]] = []
    for m in _SQL_TOKEN_RE.finditer(sql):
        kind = m.lastgroup or "other"
        out.append((kind, m.group(), m.start(), m.end()))
    return out


def _unquote_ident(text: str) -> str:
    """去掉标识符外层引号: "x" / `x` / [x] → x。"""
    if len(text) >= 2:
        if text[0] == '"' and text[-1] == '"':
            return text[1:-1].replace('""', '"')
        if text[0] == "`" and text[-1] == "`":
            return text[1:-1].replace("``", "`")
        if text[0] == "[" and text[-1] == "]":
            return text[1:-1]
    return text


def _quote_alias(name: str) -> str:
    if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_$]*", name or ""):
        return name
    return '"%s"' % (name or "").replace('"', '""')


_SQL_TRIVIA = ("ws", "line_comment", "block_comment")


def _find_table_refs(
    toks: List[Tuple[str, str, int, int]],
) -> List[Tuple[int, int, str, str, bool, str, str]]:
    """找出所有 FROM/JOIN 后的表引用 (支持括号表引用、子查询/TVF 后逗号列表、schema 点空白/注释)。

    返回列表元素: (start_i, end_i, raw, plain, has_alias, schema_prefix, alias_text)。
    """
    n = len(toks)
    refs: List[Tuple[int, int, str, str, bool, str, str]] = []
    seen_starts: set = set()

    def _skip_trivia(idx: int, limit: int) -> int:
        while idx < limit and toks[idx][0] in _SQL_TRIVIA:
            idx += 1
        return idx

    def _find_matching_paren(open_i: int, limit: int) -> int:
        depth = 0
        k = open_i
        while k < limit:
            if toks[k][0] == "op":
                if toks[k][1] == "(":
                    depth += 1
                elif toks[k][1] == ")":
                    depth -= 1
                    if depth == 0:
                        return k
            k += 1
        return limit

    def _skip_alias(idx: int, limit: int) -> Tuple[int, bool, str]:
        k = _skip_trivia(idx, limit)
        if k < limit and toks[k][0] == "ident" and toks[k][1].upper() == "AS":
            m = _skip_trivia(k + 1, limit)
            if m < limit and toks[m][0] in ("ident", "qident"):
                return m + 1, True, toks[m][1]
        elif (k < limit and toks[k][0] in ("ident", "qident")
              and toks[k][1].upper() not in _SQL_FROM_STOP_WORDS):
            return k + 1, True, toks[k][1]
        return idx, False, ""

    def _skip_indexed_by(idx: int, limit: int) -> int:
        k = _skip_trivia(idx, limit)
        if k < limit and toks[k][0] == "ident":
            kw = toks[k][1].upper()
            if kw == "INDEXED":
                m = _skip_trivia(k + 1, limit)
                if m < limit and toks[m][0] == "ident" and toks[m][1].upper() == "BY":
                    idx_i = _skip_trivia(m + 1, limit)
                    if idx_i < limit and toks[idx_i][0] in ("ident", "qident"):
                        return idx_i + 1
            elif kw == "NOT":
                m = _skip_trivia(k + 1, limit)
                if m < limit and toks[m][0] == "ident" and toks[m][1].upper() == "INDEXED":
                    return m + 1
        return idx

    def _try_single_paren_table(
        open_i: int, close_i: int
    ) -> Optional[Tuple[str, str, str, bool]]:
        """若括号内严格只有单个表引用 (可多层嵌套括号及别名), 返回 (raw, schema_prefix, alias, has_alias)。"""
        inner = _skip_trivia(open_i + 1, close_i)
        if inner >= close_i:
            return None
        if toks[inner][0] == "op" and toks[inner][1] == "(":
            inner_close = _find_matching_paren(inner, close_i)
            if inner_close >= close_i:
                return None
            sub = _try_single_paren_table(inner, inner_close)
            if sub is None:
                return None
            after_i, has_a, a_txt = _skip_alias(inner_close + 1, close_i)
            after_i = _skip_indexed_by(after_i, close_i)
            if _skip_trivia(after_i, close_i) != close_i:
                return None
            raw, schema_prefix, inner_alias, inner_has = sub
            return raw, schema_prefix, a_txt or inner_alias, has_a or inner_has
        if toks[inner][0] not in ("ident", "qident"):
            return None
        if toks[inner][0] == "ident" and toks[inner][1].upper() in (
            "SELECT", "WITH", "VALUES"
        ):
            return None
        raw = toks[inner][1]
        schema_prefix = ""
        cur_end = inner + 1
        dot_i = _skip_trivia(cur_end, close_i)
        if dot_i < close_i and toks[dot_i][0] == "op" and toks[dot_i][1] == ".":
            tbl_i = _skip_trivia(dot_i + 1, close_i)
            if tbl_i < close_i and toks[tbl_i][0] in ("ident", "qident"):
                schema_prefix = toks[inner][1] + "."
                raw = toks[tbl_i][1]
                cur_end = tbl_i + 1
            else:
                return None
        # 括号内若是表值函数 (如 (json_each('[1]'))) 不是普通表
        after_name = _skip_trivia(cur_end, close_i)
        if after_name < close_i and toks[after_name][0] == "op" and toks[after_name][1] == "(":
            return None
        after_alias, has_a, a_txt = _skip_alias(cur_end, close_i)
        after_idx = _skip_indexed_by(after_alias, close_i)
        if _skip_trivia(after_idx, close_i) != close_i:
            return None
        return raw, schema_prefix, a_txt, has_a

    def _scan_table_list(j: int, limit: int) -> None:
        while j < limit:
            j = _skip_trivia(j, limit)
            if j >= limit:
                break
            kind, text = toks[j][0], toks[j][1]
            # 1) 括号项: 子查询 (SELECT ...), 括号包裹单表 (danmaku), 或括号包裹 join/逗号表列表
            if kind == "op" and text == "(":
                close_i = _find_matching_paren(j, limit)
                if close_i >= limit:
                    break
                inner = _skip_trivia(j + 1, close_i)
                is_subquery = (
                    inner < close_i
                    and toks[inner][0] == "ident"
                    and toks[inner][1].upper() in ("SELECT", "WITH", "VALUES")
                )
                if is_subquery:
                    # 派生表内层 SELECT 由外层循环独立扫到; 跳过整个 (...) 及可选别名后继续逗号列表
                    end_i, _ha, _at = _skip_alias(close_i + 1, limit)
                else:
                    single = _try_single_paren_table(j, close_i)
                    if single is not None:
                        raw, schema_prefix, inner_alias, inner_has = single
                        end_i, outer_has, outer_alias = _skip_alias(close_i + 1, limit)
                        end_i = _skip_indexed_by(end_i, limit)
                        if j not in seen_starts:
                            seen_starts.add(j)
                            refs.append((
                                j, end_i, raw, _unquote_ident(raw),
                                outer_has or inner_has, schema_prefix,
                                outer_alias or inner_alias,
                            ))
                    else:
                        # 括号包裹的复合表列表或 JOIN: 递归扫描内层, 再继续外层逗号列表
                        _scan_table_list(j + 1, close_i)
                        end_i, _ha, _at = _skip_alias(close_i + 1, limit)
                nxt = _skip_trivia(end_i, limit)
                if nxt < limit and toks[nxt][0] == "op" and toks[nxt][1] == ",":
                    j = nxt + 1
                    continue
                break

            # 2) 普通表名 / schema.表名 / 表值函数 (json_each(...))
            if kind in ("ident", "qident"):
                if kind == "ident" and text.upper() in _SQL_FROM_STOP_WORDS:
                    break
                start_i = j
                end_i = j + 1
                raw = text
                schema_prefix = ""
                # schema 限定名 main . tbl (允许点号前后出现空白与注释), start_i 保持在 main 处
                dot_i = _skip_trivia(end_i, limit)
                if dot_i < limit and toks[dot_i][0] == "op" and toks[dot_i][1] == ".":
                    tbl_i = _skip_trivia(dot_i + 1, limit)
                    if tbl_i < limit and toks[tbl_i][0] in ("ident", "qident"):
                        schema_prefix = text + "."
                        raw = toks[tbl_i][1]
                        end_i = tbl_i + 1
                # 表值函数 (json_each(...), main.json_each(...)): 跳过平衡括号及别名后继续逗号列表
                after_name = _skip_trivia(end_i, limit)
                if after_name < limit and toks[after_name][0] == "op" and toks[after_name][1] == "(":
                    close_i = _find_matching_paren(after_name, limit)
                    if close_i >= limit:
                        break
                    end_i, _ha, _at = _skip_alias(close_i + 1, limit)
                else:
                    end_i, has_alias, alias_text = _skip_alias(end_i, limit)
                    end_i = _skip_indexed_by(end_i, limit)
                    if start_i not in seen_starts:
                        seen_starts.add(start_i)
                        refs.append((
                            start_i, end_i, raw, _unquote_ident(raw),
                            has_alias, schema_prefix, alias_text,
                        ))
                nxt = _skip_trivia(end_i, limit)
                if nxt < limit and toks[nxt][0] == "op" and toks[nxt][1] == ",":
                    j = nxt + 1
                    continue
                break

            break

    i = 0
    while i < n:
        kind, text, _s, _e = toks[i]
        if kind == "ident" and text.upper() in ("FROM", "JOIN"):
            _scan_table_list(i + 1, n)
        i += 1

    return refs


def _extract_referenced_tables(sql: str) -> Tuple[FrozenSet[str], FrozenSet[str]]:
    """静态提取 SQL 中 FROM/JOIN 引用的表名与 WITH 定义的 CTE 名 (均小写)。"""
    toks = _sql_tokens(sql or "")
    if not toks:
        return frozenset(), frozenset()
    refs = _find_table_refs(toks)
    tables = frozenset(plain.lower() for _s, _e, _r, plain, _ha, _sp, _at in refs if plain)

    # 提取 WITH [RECURSIVE] cte_name [(cols)] AS (...) 中的 CTE 名称
    ctes: set = set()
    n = len(toks)

    def _skip(idx: int) -> int:
        while idx < n and toks[idx][0] in _SQL_TRIVIA:
            idx += 1
        return idx

    def _match_p(open_i: int) -> int:
        depth = 0
        k = open_i
        while k < n:
            if toks[k][0] == "op":
                if toks[k][1] == "(":
                    depth += 1
                elif toks[k][1] == ")":
                    depth -= 1
                    if depth == 0:
                        return k
            k += 1
        return n

    i = 0
    while i < n:
        if toks[i][0] == "ident" and toks[i][1].upper() == "WITH":
            j = _skip(i + 1)
            if j < n and toks[j][0] == "ident" and toks[j][1].upper() == "RECURSIVE":
                j = _skip(j + 1)
            while j < n and toks[j][0] in ("ident", "qident"):
                cname = _unquote_ident(toks[j][1]).lower()
                k = _skip(j + 1)
                if k < n and toks[k][0] == "op" and toks[k][1] == "(":
                    k = _skip(_match_p(k) + 1)
                if k < n and toks[k][0] == "ident" and toks[k][1].upper() == "AS":
                    ctes.add(cname)
                    m = _skip(k + 1)
                    if m < n and toks[m][0] == "ident" and toks[m][1].upper() in ("NOT", "MATERIALIZED"):
                        if toks[m][1].upper() == "NOT":
                            m = _skip(m + 1)
                        if m < n and toks[m][0] == "ident" and toks[m][1].upper() == "MATERIALIZED":
                            m = _skip(m + 1)
                    if m < n and toks[m][0] == "op" and toks[m][1] == "(":
                        after = _skip(_match_p(m) + 1)
                        if after < n and toks[after][0] == "op" and toks[after][1] == ",":
                            j = _skip(after + 1)
                            continue
                break
        i += 1

    return tables, frozenset(ctes)


def _rewrite_tenant_sql(sql: str, args: Sequence[Any], scope: TenantScope,
                        cols_of) -> Tuple[str, Tuple[Any, ...]]:
    """把租户过滤下推到 FROM/JOIN 的表上, 返回 (新 SQL, 新参数)。

    ``cols_of(table)`` 返回该表的列集合 (小写), 未知表返回空集合。

    实现要点:
      * 只改写只读语句 (SELECT / WITH), PRAGMA / 写语句原样放行;
      * 表引用出现在 FROM / JOIN 之后; 派生表 ``(SELECT ...) x`` 里的内层
        SELECT 会各自被独立扫到, 所以嵌套子查询同样受控;
      * 原有占位符按 SQLite 的编号规则重新写成显式 ``?N``, 新注入的过滤
        参数从 max(N)+1 开始 —— 这样无论注入点在原文的哪个位置, 参数绑定
        顺序都不会错位;
      * 表名/别名一律参数化或原样引用, 不把值拼进 SQL 字符串。
    """
    toks = _sql_tokens(sql)
    if not toks:
        return sql, tuple(args)

    first = next((t for t in toks if t[0] not in _SQL_TRIVIA), None)
    if first is None or first[1].upper() not in ("SELECT", "WITH"):
        return sql, tuple(args)

    # 管理员看全量 —— 不做任何过滤
    if scope.is_admin:
        return sql, tuple(args)

    # --- 1) 原占位符的 SQLite 编号 (匿名 ? 取当前最大编号 +1) ---
    param_idx: Dict[int, int] = {}
    next_auto = 1
    max_idx = 0
    for i, (kind, text, _s, _e) in enumerate(toks):
        if kind != "param":
            continue
        if text == "?":
            idx = next_auto
            next_auto += 1
        else:
            idx = int(text[1:])
            next_auto = max(next_auto, idx + 1)
        param_idx[i] = idx
        max_idx = max(max_idx, idx)

    # --- 2) 找 FROM / JOIN 后的表引用 ---
    refs = _find_table_refs(toks)

    # --- 3) 逐表决定过滤条件 ---
    edits: List[Tuple[int, int, str]] = []
    injected: List[Tuple[int, Any]] = []
    next_idx = max_idx + 1
    for start_i, end_i, raw, plain, has_alias, schema_prefix, alias_text in refs:
        cols = cols_of(plain)
        if not cols:
            continue
        preds: List[str] = []
        if "owner_id" in cols:
            # ⚠ 必须用**显式编号** ?N, 不能用匿名 ? ——
            # SQLite 给匿名 ? 分配的是"当前最大显式索引 +1"。原 SQL 里的
            # ?N 在文本上可能排在注入点**之后**, 于是匿名 ? 会抢到同一个
            # 索引 → "Incorrect number of bindings supplied"。
            preds.append("owner_id = ?%d" % next_idx)
            injected.append((next_idx, scope.owner_id))
            next_idx += 1
        if "account_id" in cols and plain.lower() not in _TENANT_EXEMPT_TABLES:
            if scope.account_ids:
                marks = []
                for aid in scope.account_ids:
                    marks.append("?%d" % next_idx)
                    injected.append((next_idx, aid))
                    next_idx += 1
                preds.append("account_id IN (%s)" % ",".join(marks))
            else:
                # 租户名下没有账号: 必须返回空集, 而不是全量
                preds.append("account_id IN (?%d)" % next_idx)
                injected.append((next_idx, None))
                next_idx += 1
        if not preds:
            continue
        derived = "(SELECT * FROM %s%s WHERE %s)" % (schema_prefix, raw,
                                                 " AND ".join(preds))
        # ⚠ 派生表只能带**一个**别名。原 SQL 的别名 token (end_i 已含它)
        # 会被整个替换掉, 所以这里必须把别名写进派生表 —— 写成
        # "AS tbl s" 是重复别名, SQLite 直接语法错误。
        effective_alias = _unquote_ident(alias_text) if alias_text else plain
        derived += " AS %s" % _quote_alias(effective_alias)
        edits.append((toks[start_i][2], toks[end_i - 1][3], derived))

    if not edits:
        return sql, tuple(args)

    # --- 4) 原占位符改写成显式编号 ---
    for i, idx in param_idx.items():
        if toks[i][1] == "?":
            edits.append((toks[i][2], toks[i][3], "?%d" % idx))

    # --- 5) 拼回 SQL 与参数 ---
    edits.sort(key=lambda e: e[0])
    parts: List[str] = []
    cursor = 0
    for start, end, text in edits:
        if start < cursor:      # 理论不会发生; 防御性跳过
            continue
        parts.append(sql[cursor:start])
        parts.append(text)
        cursor = end
    parts.append(sql[cursor:])
    new_sql = "".join(parts)

    injected.sort(key=lambda x: x[0])
    new_args = tuple(args) + tuple(v for _i, v in injected)
    return new_sql, new_args

class TenantMixin:
    """多租户 SQL 改写引擎与 ContextVar 作用域隔离。"""

    # ---------------------------------------------------------------- 租户隔离
    def set_tenant_scope(self, scope: Optional[TenantScope]) -> None:
        """设置当前请求的租户上下文 (api.py 每个请求调一次)。

        传 None 表示「无租户上下文」(进程级操作: 启动自愈、后台任务、
        管理员脚本等), 此时不做任何过滤 —— 等同 clear (回哨兵)。

        ⚠ 这是**请求级**状态, 存在模块级 ContextVar 里: 每个 HTTP 请求
        (asyncio task) 各持一份, 并发请求不会互踩 (2026-11-06 审计 P0-2
        修复)。api.py 的中间件负责 set + finally clear。
        """
        _tenant_scope_var.set(scope if scope is not None else _NO_SCOPE)

    def clear_tenant_scope(self) -> None:
        _tenant_scope_var.set(_NO_SCOPE)

    @property
    def tenant_scope(self) -> Optional[TenantScope]:
        """当前协程的租户作用域; 从未设置 (哨兵) 时返回 None。"""
        v = _tenant_scope_var.get()
        return None if v is _NO_SCOPE else v

    # P3-3: 拼 PRAGMA 前的表名 token 白名单。``table`` 参数来自改写器从
    # 用户 SQL 里剥出的 FROM/JOIN token —— 带引号标识符可以把任意字符
    # (引号/分号/注释/空白) 带进这里。虽然引号包裹使真正注入 PRAGMA 语法
    # 的难度极高 (fail-closed 的 re-raise 兜底也一直在), 但校验后拼接串里
    # 只可能出现裸标识符字符, 语法注入面直接清零, 不再依赖"恰好引号闭得
    # 对"这种脆弱推理。
    _TABLE_TOKEN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

    def _cols_of(self, table: str) -> FrozenSet[str]:
        """表列集合 (小写), 进程内缓存。未知表返回空集合。"""
        t = (table or "").lower().strip()
        if not t:
            return frozenset()
        if not self._TABLE_TOKEN_RE.match(t):
            # 非法 token 不拼 PRAGMA、不进缓存: 按"未知表"处理 → 改写器
            # 不对它注入过滤, 而这类表名在 SQLite 里本来就不是合法裸标识符,
            # 用户 SQL 随后的真实执行必然被拒绝 (fail-closed 路径不变)。
            return frozenset()
        cached = self._cols_cache.get(t)
        if cached is not None:
            return cached
        try:
            with self.read_connection() as conn:
                rows = conn.execute("PRAGMA table_info(%s)" % t).fetchall()
            cols = frozenset(str(r[1]).lower() for r in rows)
        except Exception:
            cols = frozenset()
        self._cols_cache[t] = cols
        return cols

    def _apply_tenant(self, sql: str, args: Sequence[Any]
                       ) -> Tuple[str, Tuple[Any, ...]]:
        """按当前租户上下文改写查询。

        三态语义 (2026-11-06 审计 P0-1/P0-2 修复后):
          * ContextVar 从未设置 (哨兵) → 后台任务上下文 (维护循环 rollup/
            prune、采集器、写入队列、插件后台任务) → **维持全量放行旧行为**:
            这些路径没有 HTTP 请求身份, 收紧会让维护任务读不到数据、采集
            写不进库。这是刻意保留的设计, 不是疏漏; 请求链路必须经
            中间件显式 set 真实身份, 绝不允许依赖这个缺省。
          * set 了真实身份 → admin 全量 / 普通租户按列过滤 (改写器内判定)。
          * set 了空租户 ("", False) → owner_id='' 匹配不到任何行、
            account_ids 为空 → 空集 (fail-closed, P0-1 的无身份兜底)。
        """
        scope = self.tenant_scope
        if scope is None:
            return sql, tuple(args)
        try:
            return _rewrite_tenant_sql(sql, args, scope, self._cols_of)
        except Exception:
            # 改写失败**不能静默放行全量数据** —— 那等于把隔离失效。
            # 宁可让这次查询失败, 也不能泄露别人的行。
            raise

__all__ = [
    "_TENANT_EXEMPT_TABLES",
    "TenantScope",
    "_NO_SCOPE",
    "_tenant_scope_var",
    "_SQL_TOKEN_RE",
    "_SQL_FROM_STOP_WORDS",
    "_sql_tokens",
    "_unquote_ident",
    "_quote_alias",
    "_SQL_TRIVIA",
    "_find_table_refs",
    "_extract_referenced_tables",
    "_rewrite_tenant_sql",
    "TenantMixin",
]
