# -*- coding: utf-8 -*-
"""P4 插件 UI: Schema 驱动的前端渲染 (插件不写一行前端代码)。

模型
----
插件在 manifest 的 ``ui`` 里声明面板, 每个面板由若干**组件**组成。组件只描述
"我是什么" 与 "数据从哪来", 宿主负责取数、组装、前端负责纯渲染:

    {"key": "overview", "title": "概览", "components": [
        {"type": "card", "key": "kpi",   "title": "采样次数",
         "data_source": "kpi",   "refresh_interval_s": 10},
        {"type": "chart", "key": "trend", "title": "在线人数",
         "chart_type": "line", "data_source": "trend",
         "refresh_interval_s": 30, "props": {"x": "t", "y": "online"}}
    ]}

宿主提供 ``build_panel()`` 把声明 + 实际数据组装成前端可直接消费的 JSON:
组件类型 / props / data / error / refresh_interval_s 全在里面。

组件类型
--------
``table``   表格        需要 columns 或 data 为对象数组
``chart``   折线/柱/饼  ``chart_type`` = line|bar|pie
``card``    KPI 卡片    标量或 {value, delta, hint}
``markdown`` 文本块     字符串或 {markdown}
``form``    表单        字段声明 + 可保存配置 (保存走宿主接口
                        ``/api/plugins/<id>/config``, 宿主代写 plugin_config.<id>,
                        插件无需也不该自己持有 settings:write)
``log``     日志流      字符串数组或 {ts, level, message}
``tabs``    分页容器    纯容器, 数据由子组件自己声明

设计取舍
--------
* **每个叶子组件必须声明 ``data_source``**, 取插件对象上的同名方法
  (``def kpi(self, ctx)`` 或无参 ``def kpi()``)。数据来源必须是显式声明, 否则宿主
  就得靠"扫插件对象找出所有可调用属性"来猜, 那是不可审计的。
  ``tabs`` 是唯一的例外: 它不取数, 只承载子组件。
* **刷新间隔** ``refresh_interval_s`` 必填语义 (默认 30), 取值 ``[1, 86400]``;
  ``0`` 表示只在前端手动刷新时取数。间隔与"取数"解耦: 宿主只在被请求时才调
  ``data_source``, 不做后台预取, 避免插件定时跑无意义查询。
* **校验错误一律显式**, 不做静默纠正。未知组件类型/缺字段/非法间隔直接拒绝安装,
  理由: 插件作者看到的必须是真实报错, 否则会花时间查"为什么我的面板空白"。
* **取数失败不炸整个面板**: 单个组件出错只把 ``error`` 填进它的返回体, 其余组件
  照常渲染 (前端可以局部显示错误条)。
"""
from __future__ import annotations

import inspect
import time
from typing import Any, Callable, Dict, List, Optional, Sequence

# 组件类型白名单
COMPONENTS = ("table", "chart", "card", "markdown", "form", "log", "tabs")
CHART_TYPES = ("line", "bar", "pie")

# 叶子组件 (必须声明 data_source); tabs 是容器
LEAF_COMPONENTS = ("table", "chart", "card", "markdown", "form", "log")

FIELD_TYPES = ("text", "number", "bool", "select", "textarea", "password")
NUM_FORMATS = ("raw", "int", "float", "percent", "duration", "bytes", "compact")
LOG_LEVELS = ("debug", "info", "warn", "error")

DEFAULT_REFRESH_S = 30
MIN_REFRESH_S = 1
MAX_REFRESH_S = 86400


def _is_num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


# ====================================================================== 校验
def _check_props(props: Any, where: str, errors: List[str]) -> Dict[str, Any]:
    if props is None:
        return {}
    if not isinstance(props, dict):
        errors.append("props 必须是对象 (实际 %s)" % type(props).__name__)
        return {}
    for k, v in props.items():
        if not isinstance(k, str):
            errors.append("props 的键必须是字符串 (实际 %s)" % type(k).__name__)
    return dict(props)


def _refresh(raw: Any, where: str, errors: List[str]) -> int:
    """refresh_interval_s 校验: 缺省 30; 0=手动刷新; 其余必须落在 [1,86400] 的整数。"""
    if raw is None:
        return DEFAULT_REFRESH_S
    if not _is_num(raw):
        errors.append("refresh_interval_s 必须是数值 (实际 %s)" % type(raw).__name__)
        return DEFAULT_REFRESH_S
    if float(raw) != int(raw):
        errors.append("refresh_interval_s 必须是整数秒, 收到 %r" % raw)
        return DEFAULT_REFRESH_S
    v = int(raw)
    if v == 0:
        return 0
    if v < MIN_REFRESH_S or v > MAX_REFRESH_S:
        errors.append("refresh_interval_s=%d 超出范围 [%d, %d] (0 表示仅手动刷新)"
                      % (v, MIN_REFRESH_S, MAX_REFRESH_S))
        return DEFAULT_REFRESH_S
    return v


def _table_props(props: Dict[str, Any], where: str,
                 errors: List[str]) -> Dict[str, Any]:
    cols = props.get("columns")
    if cols is not None:
        if not isinstance(cols, list) or not cols:
            errors.append("table.props.columns 必须是非空数组")
        else:
            for i, c in enumerate(cols):
                if isinstance(c, str):
                    continue
                if not isinstance(c, dict):
                    errors.append("table.columns[%d] 必须是对象或字符串" % i)
                    continue
                if not c.get("key"):
                    errors.append("table.columns[%d] 缺少 key" % i)
                if c.get("format") and c["format"] not in NUM_FORMATS:
                    errors.append("table.columns[%d].format=%r 非法, 允许: %s"
                                  % (i, c["format"], list(NUM_FORMATS)))
                if c.get("align") and c["align"] not in ("left", "right", "center"):
                    errors.append("table.columns[%d].align 非法" % i)
    ps = props.get("page_size")
    if ps is not None and (not _is_num(ps) or ps < 1 or ps > 1000):
        errors.append("table.props.page_size 必须在 [1,1000]")
    return props


def _chart_props(props: Dict[str, Any], top: Dict[str, Any],
                 where: str, errors: List[str]) -> Dict[str, Any]:
    # chart_type 可以写在组件顶层, 也可以写在 props 里 (两个位置都认, 以顶层优先)
    ct = top.get("chart_type") or props.get("chart_type") or "line"
    if ct not in CHART_TYPES:
        errors.append("chart.chart_type=%r 非法, 允许: %s" % (ct, list(CHART_TYPES)))
        ct = "line"
    props["chart_type"] = ct
    if props.get("stacked") is not None and not isinstance(props["stacked"], bool):
        errors.append("chart.props.stacked 必须是布尔值")
    if props.get("legend") is not None and not isinstance(props["legend"], bool):
        errors.append("chart.props.legend 必须是布尔值")
    return props


def _card_props(props: Dict[str, Any], where: str,
                errors: List[str]) -> Dict[str, Any]:
    if props.get("format") and props["format"] not in NUM_FORMATS:
        errors.append("card.props.format=%r 非法, 允许: %s"
                      % (props["format"], list(NUM_FORMATS)))
    if props.get("delta_format") and props["delta_format"] not in NUM_FORMATS:
        errors.append("card.props.delta_format=%r 非法" % props["delta_format"])
    return props


def _form_props(props: Dict[str, Any], where: str,
                errors: List[str]) -> Dict[str, Any]:
    fields = props.get("fields")
    if not isinstance(fields, list) or not fields:
        errors.append("form.props.fields 必须是非空数组")
        return props
    seen = set()
    for i, f in enumerate(fields):
        if not isinstance(f, dict):
            errors.append("form.fields[%d] 必须是对象" % i)
            continue
        k = f.get("key")
        if not k:
            errors.append("form.fields[%d] 缺少 key" % i)
            continue
        if k in seen:
            errors.append("form.fields key %r 重复" % k)
        seen.add(k)
        ft = f.get("type") or "text"
        if ft not in FIELD_TYPES:
            errors.append("form.fields[%d].type=%r 非法, 允许: %s"
                          % (i, ft, list(FIELD_TYPES)))
        if ft == "select" and not isinstance(f.get("options"), list):
            errors.append("form.fields[%d] 是 select, 必须提供 options 数组" % i)
    if props.get("save_key") is not None and not isinstance(props["save_key"], str):
        errors.append("form.props.save_key 必须是字符串 (配置落库的键名)")
    return props


def _log_props(props: Dict[str, Any], where: str,
               errors: List[str]) -> Dict[str, Any]:
    ml = props.get("max_lines")
    if ml is not None and (not _is_num(ml) or ml < 1 or ml > 5000):
        errors.append("log.props.max_lines 必须在 [1,5000]")
    lv = props.get("level_filter")
    if lv is not None:
        lv = lv if isinstance(lv, list) else [lv]
        for x in lv:
            if x not in LOG_LEVELS:
                errors.append("log.props.level_filter 含非法级别 %r, 允许: %s"
                              % (x, list(LOG_LEVELS)))
        props["level_filter"] = lv
    return props


def _normalize_component(comp: Any, where: str,
                         errors: List[str]) -> Optional[Dict[str, Any]]:
    """把一个组件声明收敛成规范化 dict; 不合法返回 None。"""
    if not isinstance(comp, dict):
        errors.append("必须是对象 (实际 %s)" % type(comp).__name__)
        return None
    ctype = comp.get("type")
    if not ctype:
        errors.append("缺少 type (允许: %s)" % list(COMPONENTS))
        return None
    if ctype not in COMPONENTS:
        errors.append("未知组件类型 %r (允许: %s)" % (ctype, list(COMPONENTS)))
        return None
    key = comp.get("key")
    if not isinstance(key, str) or not key.strip():
        errors.append("缺少 key (面板内组件唯一标识)")
        return None
    if len(key) > 64:
        errors.append("key=%r 过长 (最多 64 字符)" % key)
        return None
    loc = "%s.%s" % (where, key)
    props = _check_props(comp.get("props"), loc, errors)
    refresh = _refresh(comp.get("refresh_interval_s"), loc, errors)
    out: Dict[str, Any] = {
        "key": key.strip(),
        "type": ctype,
        "title": comp.get("title") or key,
        "props": props,
        "refresh_interval_s": refresh,
        "data_source": comp.get("data_source"),
        "description": comp.get("description") or "",
    }
    if ctype == "tabs":
        items = comp.get("items") or comp.get("children")
        if not isinstance(items, list) or not items:
            errors.append("%s: tabs 必须提供非空 items (子组件数组)" % loc)
            return None
        out["items"] = [_normalize_component(x, loc, errors) for x in items]
        out["items"] = [x for x in out["items"] if x]
        if not out["items"]:
            return None
        # tabs 上的 data_source 允许省略 (容器自身不取数)
        if out["data_source"] is not None and not isinstance(out["data_source"], str):
            errors.append("%s: data_source 必须是字符串" % loc)
            return None
        return out
    # 叶子组件: data_source 必填
    ds = comp.get("data_source")
    if not isinstance(ds, str) or not ds.strip():
        errors.append("%s(%s): 缺少 data_source (指向插件对象上的取数方法名)"
                      % (loc, ctype))
        return None
    if ds.strip().startswith("_"):
        errors.append("%s: data_source 不能指向私有属性 (%s)" % (loc, ds))
        return None
    out["data_source"] = ds.strip()
    if ctype == "table":
        _table_props(out["props"], loc, errors)
    elif ctype == "chart":
        _chart_props(out["props"], comp, loc, errors)
        out["chart_type"] = out["props"].get("chart_type")
    elif ctype == "card":
        _card_props(out["props"], loc, errors)
    elif ctype == "form":
        _form_props(out["props"], loc, errors)
    elif ctype == "log":
        _log_props(out["props"], loc, errors)
    return out


def validate_panel(panel: Any, where: str = "panel") -> List[str]:
    """校验一个面板声明, 返回错误列表 (空 = 合法)。"""
    errs: List[str] = []
    if not isinstance(panel, dict):
        return ["必须是对象 (实际 %s)" % type(panel).__name__]
    if not isinstance(panel.get("key"), str) or not panel["key"].strip():
        errs.append("缺少 key (面板唯一标识)")
    comps = panel.get("components")
    if not isinstance(comps, list) or not comps:
        errs.append("components 必须是非空数组")
        return errs
    keys: set = set()
    norm: List[Dict[str, Any]] = []
    for c in comps:
        nc = _normalize_component(c, "%s(%s)" % (where, panel.get("key", "?")), errs)
        if nc:
            if nc["key"] in keys:
                errs.append("组件 key %r 重复" % nc["key"])
                continue
            keys.add(nc["key"])
            norm.append(nc)
    iv = panel.get("refresh_interval_s")
    if iv is not None and (not _is_num(iv) or int(iv) < 0 or int(iv) > MAX_REFRESH_S):
        errs.append("面板 refresh_interval_s 必须在 [0,%d]" % MAX_REFRESH_S)
    return errs


def normalize_panel(panel: Dict[str, Any]) -> Dict[str, Any]:
    """收敛面板声明 (假定已通过 validate_panel)。"""
    errs: List[str] = []
    comps = [c for c in (_normalize_component(x, "panel", errs)
                         for x in panel.get("components") or []) if c]
    return {
        "key": str(panel["key"]).strip(),
        "title": panel.get("title") or panel["key"],
        "description": panel.get("description") or "",
        "layout": panel.get("layout") or {"columns": 1},
        "refresh_interval_s": _refresh(panel.get("refresh_interval_s"),
                                        "panel", []),
        "components": comps,
    }


# ====================================================================== 数据整形
def _fit_columns(rows: Sequence[Dict[str, Any]],
                 declared: Optional[Sequence[Any]]) -> List[Dict[str, Any]]:
    cols: List[Dict[str, Any]] = []
    if declared:
        for c in declared:
            if isinstance(c, str):
                cols.append({"key": c, "label": c, "type": "auto"})
            else:
                cols.append(dict(c))
    else:
        seen: set = set()
        for r in rows[:50]:
            for k in r.keys():
                if k not in seen:
                    seen.add(k)
                    cols.append({"key": k, "label": k, "type": "auto"})
    for c in cols:
        if c.get("type") in (None, "auto"):
            c["type"] = _infer_type(rows, c.get("key"))
    return cols


def _infer_type(rows: Sequence[Dict[str, Any]], key: Any) -> str:
    vals = [r.get(key) for r in rows[:50] if key in r]
    if vals and all(isinstance(v, bool) for v in vals):
        return "bool"
    if vals and all(_is_num(v) for v in vals):
        return "number"
    if vals and all(isinstance(v, str) for v in vals):
        return "string"
    return "mixed"


def _shape_table(data: Any, props: Dict[str, Any]) -> Dict[str, Any]:
    """table 组件数据 -> {"columns": [...], "rows": [...], "total": n}"""
    meta: Dict[str, Any] = {}
    rows: List[Dict[str, Any]] = []
    if isinstance(data, dict):
        meta = {k: v for k, v in data.items()
                if k not in ("rows", "items", "columns", "total")}
        raw = data.get("rows") or data.get("items") or []
        declared = data.get("columns") or props.get("columns")
    else:
        raw = data or []
        declared = props.get("columns")
    if isinstance(raw, dict):
        raw = [raw]
    for r in list(raw)[:5000]:
        if isinstance(r, dict):
            rows.append(r)
    cols = _fit_columns(rows, declared)
    ps = int(props.get("page_size") or 0)
    if ps and len(rows) > ps:
        meta["page_size"] = ps
        meta["truncated"] = True
    meta["columns"] = cols
    meta["rows"] = rows
    meta["total"] = len(rows)
    return meta


def _shape_chart(data: Any, props: Dict[str, Any]) -> Dict[str, Any]:
    """chart 组件数据 -> {"labels": [...], "series": [{name, data}]}"""
    out: Dict[str, Any] = {"labels": [], "series": [], "x": props.get("x"),
                           "y": props.get("y")}
    if data is None:
        return out
    if isinstance(data, dict) and ("series" in data or "labels" in data):
        out["labels"] = list(data.get("labels") or [])
        out["series"] = [dict(s) if isinstance(s, dict) else {"name": str(i),
                                                              "data": list(s) or []}
                         for i, s in enumerate(data.get("series") or [])]
        if data.get("x"):
            out["x"] = data["x"]
        if data.get("y"):
            out["y"] = data["y"]
        return out
    rows = data if isinstance(data, list) else []
    xk = props.get("x")
    yk = props.get("y")
    if rows and isinstance(rows[0], dict):
        if xk is None:
            xk = next(iter(rows[0]), None)
        out["labels"] = [r.get(xk) for r in rows]
        if yk:
            out["series"] = [{"name": str(yk),
                              "data": [r.get(yk) for r in rows]}]
            out["y"] = yk
        else:
            ykeys = [k for k in rows[0] if k != xk][:6]
            out["series"] = [{"name": str(k), "data": [r.get(k) for r in rows]}
                             for k in ykeys]
    else:
        out["labels"] = [str(i) for i in range(len(rows))]
        out["series"] = [{"name": "value", "data": list(rows)}]
    out["x"] = xk
    return out


def _shape_card(data: Any, props: Dict[str, Any]) -> Dict[str, Any]:
    if isinstance(data, dict):
        out = dict(data)
    elif isinstance(data, (list, tuple)):
        out = {"value": data[0] if data else None}
    else:
        out = {"value": data}
    out.setdefault("label", props.get("label") or "")
    out.setdefault("unit", props.get("unit") or "")
    out.setdefault("hint", "")
    return out


def _shape_markdown(data: Any, props: Dict[str, Any]) -> Dict[str, Any]:
    if isinstance(data, dict):
        return {"markdown": str(data.get("markdown") or data.get("text") or "")}
    if data is None:
        return {"markdown": ""}
    return {"markdown": str(data)}


def _shape_log(data: Any, props: Dict[str, Any]) -> Dict[str, Any]:
    raw = data if isinstance(data, list) else (data or {}).get("lines") or []
    max_lines = int(props.get("max_lines") or 200)
    lv = set(props.get("level_filter") or [])
    rows: List[Dict[str, Any]] = []
    for it in list(raw)[:max_lines]:
        if isinstance(it, dict):
            lvl = str(it.get("level") or "info")
            if lv and lvl not in lv:
                continue
            rows.append({"ts": it.get("ts"), "level": lvl,
                         "message": str(it.get("message") or it.get("text") or "")})
        else:
            rows.append({"ts": None, "level": "info", "message": str(it)})
    return {"lines": rows, "max_lines": max_lines, "total": len(raw)}


def _shape_form(data: Any, props: Dict[str, Any]) -> Dict[str, Any]:
    cur = data if isinstance(data, dict) else {}
    values: Dict[str, Any] = {}
    for f in props.get("fields") or []:
        k = f.get("key") if isinstance(f, dict) else None
        if not k:
            continue
        values[k] = cur.get(k, (f.get("default")
                                if isinstance(f, dict) else None))
    return {"fields": props.get("fields") or [], "values": values,
            "save_key": props.get("save_key"), "submit_label":
            props.get("submit_label") or "保存"}


_SHAPERS = {
    "table": _shape_table,
    "chart": _shape_chart,
    "card": _shape_card,
    "markdown": _shape_markdown,
    "form": _shape_form,
    "log": _shape_log,
}


# ====================================================================== 组装
async def build_component(norm: Dict[str, Any],
                          fetch: Optional[Callable[[str], Any]],
                          params: Optional[Dict[str, Any]] = None
                          ) -> Dict[str, Any]:
    """取数 + 整形, 返回前端可直接渲染的组件对象。

    ``fetch`` 可以返回同步值或 awaitable —— 插件的 ``data_source`` 既能写成普通
    函数也能写成协程函数, 这里统一 await 归一化。
    """
    ctype = norm["type"]
    out: Dict[str, Any] = {
        "key": norm["key"],
        "type": ctype,
        "title": norm.get("title"),
        "description": norm.get("description") or "",
        "props": dict(norm.get("props") or {}),
        "data_source": norm.get("data_source"),
        "refresh_interval_s": norm.get("refresh_interval_s"),
        "data": None,
        "error": None,
    }
    if ctype == "tabs":
        out["chart_type"] = None
        out["items"] = [await build_component(x, fetch, params)
                        for x in norm.get("items") or []]
        return out
    out["chart_type"] = norm.get("chart_type")
    raw: Any = None
    if fetch is None:
        out["error"] = "插件未加载, 无法取数"
        return out
    try:
        raw = fetch(norm["data_source"], params)
        if inspect.isawaitable(raw):
            raw = await raw
    except Exception as exc:                               # 取数失败只坏一个组件
        out["error"] = "%s: %s" % (type(exc).__name__, exc)
        return out
    shaper = _SHAPERS.get(ctype)
    try:
        out["data"] = shaper(raw, out["props"]) if shaper else raw
    except Exception as exc:
        out["data"] = None
        out["error"] = "数据整形失败 %s: %s" % (type(exc).__name__, exc)
    return out


async def build_panel(plugin_id: str, panel: Dict[str, Any],
                      fetch: Optional[Callable[[str], Any]] = None,
                      params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """把一个面板声明 + 实际数据组装成前端可消费的 JSON。"""
    errs = validate_panel(panel)
    if errs:
        return {"plugin_id": plugin_id, "panel_key": panel.get("key"),
                "ok": False, "error": "; ".join(errs[:6]), "errors": errs,
                "components": [], "generated_at": time.time()}
    norm = normalize_panel(panel)
    theme = panel.get("theme")
    return {
        "plugin_id": plugin_id,
        "panel_key": norm["key"],
        "title": norm["title"],
        "description": norm["description"],
        "layout": norm["layout"],
        "refresh_interval_s": norm["refresh_interval_s"],
        "components": [await build_component(c, fetch, params)
                       for c in norm["components"]],
        "ok": True,
        "error": None,
        "generated_at": time.time(),
        # 插件可声明面板级主题覆盖（背景/文字/强调色），前端 scoped 注入。
        # 只透传 dict[str,str]；键值合法性由前端白名单二次校验。
        "theme": (theme if isinstance(theme, dict) and theme
                  and all(isinstance(k, str) and isinstance(v, str)
                          for k, v in theme.items()) else None),
    }


def panel_schemas(plugin_id: str,
                  panels: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """只返回 schema (不取数), 用于前端先渲染骨架。"""
    out: List[Dict[str, Any]] = []
    for p in panels or []:
        errs = validate_panel(p)
        out.append({
            "key": p.get("key") if isinstance(p, dict) else None,
            "title": (p.get("title") if isinstance(p, dict) else None),
            "valid": not errs,
            "errors": errs,
            "schema": normalize_panel(p) if not errs else None,
        })
    return out


def component_types() -> Dict[str, Any]:
    """组件能力表 (前端按此渲染)。"""
    return {
        "components": [
            {"type": "table", "label": "表格",
             "desc": "需要 columns 或对象数组数据",
             "props": {"columns": "[{key,label,type,format,align}]",
                       "page_size": "int"}},
            {"type": "chart", "label": "图表",
             "desc": "折线/柱状/饼图",
             "props": {"chart_type": list(CHART_TYPES), "x": "字段名",
                       "y": "字段名", "stacked": "bool", "legend": "bool"}},
            {"type": "card", "label": "KPI 卡片",
             "desc": "单值 + 环比",
             "props": {"label": "str", "unit": "str",
                       "format": list(NUM_FORMATS)}},
            {"type": "markdown", "label": "文本块",
             "desc": "Markdown 富文本", "props": {}},
            {"type": "form", "label": "表单", "desc": "可保存插件配置",
             "props": {"fields": "[{key,label,type,options,default}]",
                       "save_key": "str"}},
            {"type": "log", "label": "日志流", "desc": "滚动日志",
             "props": {"max_lines": "int", "level_filter": list(LOG_LEVELS)}},
            {"type": "tabs", "label": "分页", "desc": "纯容器, 子组件自行取数",
             "props": {"items": "组件数组"}},
        ],
        "chart_types": list(CHART_TYPES),
        "field_types": list(FIELD_TYPES),
        "number_formats": list(NUM_FORMATS),
        "log_levels": list(LOG_LEVELS),
        "refresh": {"default_s": DEFAULT_REFRESH_S,
                    "min_s": MIN_REFRESH_S, "max_s": MAX_REFRESH_S,
                    "manual": 0},
    }