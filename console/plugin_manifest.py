# -*- coding: utf-8 -*-
"""P4 插件清单 (``manifest.json``) 的 schema 定义与严格校验。

清单是插件的唯一入口契约, 校验必须**早且狠**: 安装期放过去的脏数据, 到了运行时
会变成"加载任意文件""偷偷订阅不存在的事件""拿到没声明的权限"。所以这里宁可全部
报出来, 也不做静默兜底 —— 每个错误都带字段路径和原因, 前端可以直接显示。

字段
----
必填: ``plugin_id`` ``name`` ``version`` ``author`` ``description``
      ``entrypoint`` ``permissions``
可选: ``event_subscriptions`` (默认 ``[]``) / ``ui`` (默认 ``[]``) /
      ``config`` (默认 ``{}``) / ``requires`` (默认 ``{}``) /
      ``isolation`` (默认 ``"inprocess"``; 可选 ``"subprocess"``, 仅在
      ``plugins.sandbox_enabled=true`` 时生效)

设计取舍
--------
* **权限必须显式列出** (即使 ``plugins.full_trust=true``)。信任模式只影响*运行时*
  是否强制校验声明, 不影响*清单格式*: 保持 "声明是唯一的意图来源" 这条不变量, 审计
  和 UI 展示才有一致依据。
* **未知顶层键只警告不报错**。插件作者可以放自己的元数据 (icon/homepage),
  报错会让前向兼容变脆。
* 校验是**纯函数**, 不碰数据库/文件系统 (路径穿越检测只做字面量判断), 因此
  ``validate_manifest()`` 可以被 install 路由、单测、CLI 复用同一份逻辑。真实路径
  是否落在插件目录内, 由加载器在解包后再做一次 (见 ``plugin_host``)。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Set

from .events import EVENTS, known_event

# 宿主平台版本 (插件可用 requires.platform 声明最低版本)
PLATFORM_VERSION = "1.5.0"

# 插件进程隔离模式: 缺省 inprocess (与宿主同进程, 现有插件零感知);
# subprocess 是 **opt-in** —— 还需 plugins.sandbox_enabled=true 才真正生效。
ISOLATION_MODES = ("inprocess", "subprocess", "container")

# ====================================================================== 权限
# dangerous=True 的权限在 full_trust=true 时也**不会**自动获得运行时授权:
# 它们的最终放行还要过 PluginContext 里的统一闸门 (allow_write / provider 可用性)。
PERMISSIONS: Dict[str, Dict[str, Any]] = {
    "read:store": {
        "desc": "只读查询数据库 (仅允许 SELECT/WITH)",
        "group": "data", "dangerous": False,
    },
    "write:store": {
        "desc": "写入数据库 (仍需 security.allow_write 总开关)",
        "group": "data", "dangerous": True,
    },
    "net:http": {
        "desc": "发起 HTTP 请求 (GET/POST 走宿主连接池, 全程审计)",
        "group": "net", "dangerous": True,
    },
    "llm:call": {
        "desc": "调用 LLM (计入宿主额度与兜底链)",
        "group": "ai", "dangerous": True,
    },
    "read:accounts": {
        "desc": "读取账号公开信息 (不含 cookie 等凭据)",
        "group": "data", "dangerous": False,
    },
    "settings:read": {
        "desc": "读取设置项 (security.* 也可读, 但写一律拒绝)",
        "group": "config", "dangerous": False,
    },
    "settings:write": {
        "desc": "修改设置项 (security.* 与受保护危险开关硬禁止, 见 PROTECTED_SETTINGS)",
        "group": "config", "dangerous": True,
    },
    "events:publish": {
        "desc": "向事件总线发布自定义事件",
        "group": "events", "dangerous": False,
    },
    "events:subscribe": {
        "desc": "运行时动态订阅额外事件 (manifest 里声明的不需要此权限)",
        "group": "events", "dangerous": False,
    },
    "analytics:read": {
        "desc": "调用时序分析 (series/summary/top_speakers ...)",
        "group": "data", "dangerous": False,
    },
    "ui:panel": {
        "desc": "在控制台暴露 UI 面板 (声明 ui 即需要)",
        "group": "ui", "dangerous": False,
    },
}

# 插件无论如何都不能改的设置 (即使拿到 settings:write)。P1-10 (2026-11-06):
# 旧清单只有 ("security.", "plugins.full_trust"), 持 settings:write 的插件
# 可以静默把 im.kill_switch 翻成 false + im.allow_protocol_send 翻成 true,
# 自动回复循环随即真实群发私信, 全程走"合法"链路 —— 所以 IM 真发面、
# 评论 AI 公开发布面、插件自身安装面 (改 install_dir 可把解包目标指向
# 任意目录, 见审计 P2-9) 的**具体键**全部纳入保护。
# 为什么用具体键而不是 "im."/"comment_ai." 整段前缀: guard_setting 用
# == / startswith 匹配, 加前缀会把整个命名空间 (含 im.rate_limit_per_min
# 这类无害键) 一起禁改, 插件的合法配置面就被清空了。
PROTECTED_SETTINGS = (
    # 前缀规则: security.* 整个命名空间 (写总开关/审计/日志脱敏都在里面)
    "security.",
    # 危险权限总开关
    "plugins.full_trust",
    # ---- IM 发信与自动回复 (真发面) ----
    "im.kill_switch",            # False = 解除发送熔断 (危险方向)
    "im.allow_protocol_send",    # True = 允许纯协议发信 (发信总开关)
    "im.mode",                   # auto_whitelist/auto_full 会自动触达他人账号
    "im.auto_reply_enabled",     # True = 开启自动回复循环
    "im.auto_reply_dry_run",     # False = 自动回复从草稿切真发
    # ---- 评论 AI (公开发布面) ----
    "comment_ai.enabled",        # True = 开启评论自动回复
    "comment_ai.dry_run",        # False = 从草稿切真实发布
    "comment_ai.require_approval",  # False = 免人工审批直接发布
    # ---- 插件安装/市场面 (供应链) ----
    "plugins.install_dir",       # 指向任意目录 = 解包任意写
    "plugins.market_dir",
    "plugins.market_index_url",  # 远端索引 URL (SSRF/供应链入口)
    "plugins.allow_remote_index",
    # SEC-08: 敏感安全与出网配置保护
    "plugins.sandbox_enabled",   # 禁用沙箱总开关
    "alerts.webhook_url",        # 报警 Webhook (防 SSRF 与数据外发)
    "ai.allow_private_base_url", # 内网模型地址放行总开关
    # HIGH-05: 补全插件配置/审核门禁/IM人工确认与注入防护/AI密钥环境变量保护
    "plugin_config.",            # 禁止插件通过 settings:write 篡改任意插件配置
    "plugins.trust_source",      # 市场信任来源层级
    "plugins.require_ai_review", # 安装前强制 AI 审阅开关
    "plugins.ai_review",         # AI 审阅总开关
    "plugins.audit_denied",      # 权限拒绝审计开关
    "im.require_human_confirm",  # IM 真实发信人工确认开关
    "im.inject_guard",           # IM 提示词注入防护开关
    "ai.api_key_env",            # AI API Key 环境变量名
)


def permission_group(name: str) -> str:
    return (PERMISSIONS.get(name) or {}).get("group", "other")


def is_dangerous(permission: str) -> bool:
    return bool((PERMISSIONS.get(permission) or {}).get("dangerous"))


def permission_catalog() -> List[Dict[str, Any]]:
    """权限白名单视图 (给前端权限说明面板用)。"""
    return [{"name": k, "desc": v.get("desc", ""),
             "group": v.get("group", "other"),
             "dangerous": bool(v.get("dangerous"))}
            for k, v in PERMISSIONS.items()]


# ====================================================================== 正则
ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{1,63}$")
VER_RE = re.compile(r"^\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?$")
PLATFORM_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,31}$")

REQUIRED_FIELDS = ("plugin_id", "name", "version", "author", "description",
                   "entrypoint", "permissions")

KNOWN_TOP_LEVEL = set(REQUIRED_FIELDS) | {
    "event_subscriptions", "ui", "config", "requires",
    # 允许的纯元数据扩展 (未知键只警告)
    "icon", "homepage", "license", "tags", "icon_url", "description_cn",
    # P4 (2026-11-06): 进程隔离声明 (inprocess | subprocess)。登记在已知
    # 顶层键里, 否则每份 subprocess 清单都会多一条"未知顶层字段"警告。
    "isolation",
    # 强制隔离: 插件显式声明的数据目录白名单 (相对插件目录的相对路径)。
    "data_dirs",
    # 多平台聚合 Manifest v2: 声明插件归属平台 ("global" | "douyin" | "xiaohongshu" | ...)
    # 以及支持的多平台列表 (["*"] | ["douyin"] | ["douyin", "xiaohongshu"])
    "platform", "platforms",
}


def normalize_plugin_platforms(obj: Optional[Dict[str, Any]]) -> tuple[str, List[str]]:
    """从 manifest 或插件条目中提取归一化的 ``(platform, platforms)``。

    缺省值兼容所有历史插件: ``("global", ["*"])``。
    """
    if not isinstance(obj, dict):
        return "global", ["*"]
    mf = obj.get("manifest") if isinstance(obj.get("manifest"), dict) else {}
    raw_plat = obj.get("platform")
    if raw_plat is None:
        raw_plat = mf.get("platform")
    raw_plats = obj.get("platforms")
    if raw_plats is None:
        raw_plats = mf.get("platforms")

    plat = str(raw_plat or "").strip().lower()
    plats: List[str] = []
    if isinstance(raw_plats, (list, tuple)):
        seen = set()
        for x in raw_plats:
            s = str(x or "").strip().lower()
            if s and s not in seen:
                seen.add(s)
                plats.append(s)

    if not plat:
        if not plats or "*" in plats or "global" in plats:
            plat = "global"
        else:
            plat = plats[0]
    if not plats:
        plats = ["*"] if plat == "global" else [plat]
    elif plat != "global" and plat not in plats and "*" not in plats:
        plats.insert(0, plat)
    return plat, plats


def plugin_matches_platform(
    plugin_or_manifest: Optional[Dict[str, Any]],
    platform_id: Optional[str],
    *,
    strict: bool = False,
) -> bool:
    """判定一个插件是否适用于目标平台。

    * ``platform_id`` 为空或 ``"all"`` → 始终返回 True；
    * ``platform_id == "global"`` → 仅匹配全局/跨平台插件；
    * ``strict=False``（默认）：目标平台专属插件 **或** 全局插件 (`global` / `*`) 均匹配；
    * ``strict=True``：仅匹配显式声明支持该目标平台的插件（不含纯全局通配 `*`）。
    """
    target = str(platform_id or "").strip().lower()
    if not target or target == "all":
        return True
    plat, plats = normalize_plugin_platforms(plugin_or_manifest)
    is_global = (plat == "global") or ("*" in plats) or ("global" in plats)
    if target == "global":
        return is_global
    explicit = (plat == target) or (target in plats)
    if strict:
        return explicit
    return is_global or explicit


def _check_platform_scope(m: Dict[str, Any], errors: List[str]) -> tuple[str, List[str]]:
    raw_plat = m.get("platform")
    raw_plats = m.get("platforms")
    if raw_plat is not None:
        if not _is_str(raw_plat) or not raw_plat.strip():
            errors.append("platform: 必须是非空字符串 (如 'global' / 'douyin' / 'xiaohongshu')")
        else:
            p = raw_plat.strip().lower()
            if p != "global" and not PLATFORM_SLUG_RE.match(p):
                errors.append("platform: %r 格式非法 (仅允许小写字母/数字/_/-，2~32 位，或 'global')" % raw_plat)
    if raw_plats is not None:
        if not isinstance(raw_plats, list):
            errors.append("platforms: 必须是字符串列表")
        else:
            for idx, item in enumerate(raw_plats):
                if not _is_str(item) or not item.strip():
                    errors.append("platforms[%d]: 必须是非空字符串" % idx)
                    continue
                s = item.strip().lower()
                if s not in ("*", "global") and not PLATFORM_SLUG_RE.match(s):
                    errors.append("platforms[%d]: %r 格式非法" % (idx, item))
    return normalize_plugin_platforms(m)


def _ver_tuple(v: str) -> tuple:
    core = v.split("+", 1)[0].split("-", 1)[0]
    try:
        return tuple(int(x) for x in core.split(".")[:3])
    except Exception:
        return (0, 0, 0)


def version_at_least(have: str, want: str) -> bool:
    """宽松 semver 比较: 只比前三段数字, 忽略 -rc / +build。"""
    return _ver_tuple(have) >= _ver_tuple(want)


# ====================================================================== 校验
class ManifestError(ValueError):
    """清单不合法。``errors`` 保留全部问题, 便于一次性展示。"""

    def __init__(self, message: str, errors: Optional[Sequence[str]] = None):
        self.errors = list(errors or [])
        super().__init__(message if not self.errors
                         else "%s (%d 项: %s)" % (message, len(self.errors),
                                                 "; ".join(self.errors[:6])))


@dataclass
class Validation:
    """校验结果。``ok`` 为 False 时 ``errors`` 非空。"""

    ok: bool = True
    errors: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    manifest: Dict[str, Any] = field(default_factory=dict)

    def raise_if_invalid(self, message: str = "manifest 校验失败") -> Dict[str, Any]:
        if not self.ok:
            raise ManifestError(message, self.errors)
        return self.manifest

    def public(self) -> Dict[str, Any]:
        return {"ok": self.ok, "errors": list(self.errors),
                "warnings": list(self.warnings)}


def _is_str(v: Any) -> bool:
    return isinstance(v, str)


def _is_num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _check_entrypoint(value: Any, errors: List[str]) -> None:
    """entrypoint 安全校验: 必须是插件目录内的相对模块路径。"""
    if not _is_str(value) or not value.strip():
        errors.append("entrypoint: 必须是非空字符串")
        return
    ep = value.strip()
    mod = ep.split(":", 1)[0]
    if "\x00" in ep:
        errors.append("entrypoint: 含非法字符 \\x00")
        return
    if ":" in ep and not ep.split(":", 1)[1].strip():
        errors.append("entrypoint: ':' 后缺少属性名")
        return
    if mod.startswith(("/", "\\")) or re.match(r"^[A-Za-z]:", mod):
        errors.append("entrypoint: 拒绝绝对路径 (%s), 必须是插件目录内的相对路径" % ep)
        return
    if ".." in mod.replace("\\", "/").split("/"):
        errors.append("entrypoint: 拒绝路径穿越 '..' (%s)" % ep)
        return
    if "\\" in ep:
        errors.append("entrypoint: 请使用 '/' 作为分隔符 (%s)" % ep)
        return
    if not mod.strip("."):
        errors.append("entrypoint: 非法 (%s)" % ep)
        return


def _check_permissions(value: Any, errors: List[str],
                       warnings: List[str]) -> List[str]:
    if not isinstance(value, list):
        errors.append("permissions: 必须是数组 (声明式能力清单, 不可省略)")
        return []
    seen: Set[str] = set()
    out: List[str] = []
    for i, p in enumerate(value):
        loc = "permissions[%d]" % i
        if not _is_str(p):
            errors.append("%s: 必须是字符串 (实际 %s)" % (loc, type(p).__name__))
            continue
        if p not in PERMISSIONS:
            errors.append("%s: 未知权限 %r (允许: %s)"
                          % (loc, p, ", ".join(sorted(PERMISSIONS))))
            continue
        if p in seen:
            warnings.append("%s: 权限 %r 重复声明" % (loc, p))
            continue
        seen.add(p)
        out.append(p)
    return out


def _check_events(value: Any, errors: List[str],
                  warnings: List[str]) -> List[str]:
    if not isinstance(value, list):
        errors.append("event_subscriptions: 必须是数组")
        return []
    out: List[str] = []
    for i, e in enumerate(value):
        loc = "event_subscriptions[%d]" % i
        if not _is_str(e):
            errors.append("%s: 必须是字符串 (实际 %s)" % (loc, type(e).__name__))
            continue
        if not known_event(e):
            known_ns = sorted({n.rsplit(".", 1)[0] for n in EVENTS if "." in n})
            errors.append("%s: 未知事件 %r (命名空间须为 %s, 支持 'ns.*' 通配)"
                          % (loc, e, ", ".join(known_ns)))
            continue
        if e in out:
            warnings.append("%s: 事件 %r 重复订阅" % (loc, e))
            continue
        out.append(e)
    return out


def _check_ui(value: Any, errors: List[str],
              warnings: List[str]) -> List[Dict[str, Any]]:
    """UI 面板交给 plugin_ui 校验 (组件类型/字段/刷新间隔)。"""
    from .plugin_ui import validate_panel
    if not isinstance(value, list):
        errors.append("ui: 必须是数组 (面板声明列表, 不写前端代码只声明 schema)")
        return []
    out: List[Dict[str, Any]] = []
    keys: Set[str] = set()
    for i, p in enumerate(value):
        loc = "ui[%d]" % i
        if not isinstance(p, dict):
            errors.append("%s: 必须是对象" % loc)
            continue
        for err in validate_panel(p, where=loc):
            errors.append("%s: %s" % (loc, err))
        key = p.get("key")
        if isinstance(key, str) and key in keys:
            errors.append("%s: 面板 key %r 与前面重复" % (loc, key))
        if isinstance(key, str):
            keys.add(key)
        out.append(p)
    return out


def _check_requires(value: Any, errors: List[str],
                    known_plugin_ids: Optional[Sequence[str]],
                    platform_version: str) -> Dict[str, Any]:
    if not isinstance(value, dict):
        errors.append("requires: 必须是对象 {platform?, plugins?}")
        return {}
    out: Dict[str, Any] = {}
    plat = value.get("platform")
    if plat is not None:
        if not _is_str(plat) or not VER_RE.match(plat.strip()):
            errors.append("requires.platform: 需要 x.y.z 版本串 (实际 %r)" % (plat,))
        elif not version_at_least(platform_version, plat.strip()):
            errors.append("requires.platform: 需要平台 >= %s, 当前 %s"
                          % (plat.strip(), platform_version))
        else:
            out["platform"] = plat.strip()
    deps = value.get("plugins")
    if deps is not None:
        if not isinstance(deps, list):
            errors.append("requires.plugins: 必须是 plugin_id 数组")
        else:
            known = set(known_plugin_ids or ())
            clean: List[str] = []
            for i, d in enumerate(deps):
                loc = "requires.plugins[%d]" % i
                if not _is_str(d) or not d.strip():
                    errors.append("%s: 必须是非空 plugin_id" % loc)
                    continue
                if d == value.get("_self_id"):
                    errors.append("%s: 不能依赖自己" % loc)
                    continue
                if known_plugin_ids is not None and d not in known:
                    errors.append("%s: 依赖的插件未安装: %r (已安装: %s)"
                                  % (loc, d, ", ".join(sorted(known)) or "无"))
                    continue
                clean.append(d.strip())
            out["plugins"] = clean
    return out


def _check_config(value: Any, errors: List[str]) -> Dict[str, Any]:
    if not isinstance(value, dict):
        errors.append("config: 必须是对象 (插件自定义默认配置)")
        return {}
    for k, v in value.items():
        if not _is_str(k):
            errors.append("config: 键必须是字符串 (实际 %s)" % type(k).__name__)
    return value


def validate_manifest(manifest: Any,
                      known_plugin_ids: Optional[Sequence[str]] = None,
                      platform_version: str = PLATFORM_VERSION,
                      *,
                      allow_internal: bool = False,
                      ) -> Validation:
    """校验一份 manifest 原始 JSON。**纯函数**, 不读盘不联网。

    参数
    ----
    manifest: 解析后的 dict (允许已解析, 允许任何脏结构)
    known_plugin_ids: 宿主当前已安装的 plugin_id 集合; 传 ``None`` 表示跳过依赖存在性
        校验 (CLI 离线校验用)。
    platform_version: 宿主平台版本, 与 ``requires.platform`` 比对。
    allow_internal: 仅宿主加载已安装目录 (``installed/``) 时传 ``True``, 兼容并剥离
        历史落盘的内部保留键 ``installer_owner``; 市场/上传/安装入口默认 ``False`` 严禁伪造。
    """
    v = Validation()
    err, warn = v.errors, v.warnings
    if not isinstance(manifest, dict):
        err.append("manifest: 顶层必须是 JSON 对象 (实际 %s)"
                   % type(manifest).__name__)
        v.ok = False
        return v
    m = dict(manifest)

    # 1) 必填字段存在性 & 内部保留字段防伪造 (CRIT-06)
    if "installer_owner" in m:
        if not allow_internal:
            err.append("installer_owner: 禁止在插件清单中声明内部保留字段 installer_owner")
        else:
            m.pop("installer_owner", None)
    for f in REQUIRED_FIELDS:
        if f not in m:
            err.append("%s: 缺少必填字段" % f)
    # 2) 未知顶层键
    for k in m:
        if k == "installer_owner":
            continue
        if k not in KNOWN_TOP_LEVEL and not k.startswith("_"):
            warn.append("未知顶层字段 %r (已忽略, 建议清理)" % k)

    # 3) 基本类型 + 格式
    pid = m.get("plugin_id")
    if "plugin_id" in m:
        if not _is_str(pid):
            err.append("plugin_id: 必须是字符串")
        elif not ID_RE.match(pid):
            err.append("plugin_id: %r 不合法 (只允许小写字母/数字/. _ -, "
                       "2~64 字符, 需以字母数字开头)" % pid)
    for f in ("name", "author", "description"):
        if f in m and (not _is_str(m[f]) or not m[f].strip()):
            err.append("%s: 必须是非空字符串" % f)
    if "version" in m:
        if not _is_str(m["version"]):
            err.append("version: 必须是字符串")
        elif not VER_RE.match(m["version"].strip()):
            err.append("version: %r 不合法, 需要 x.y.z" % m["version"])
    if "entrypoint" in m:
        _check_entrypoint(m["entrypoint"], err)
    iso = m.get("isolation")
    if iso is None:
        iso = "inprocess"
    elif not _is_str(iso) or iso not in ISOLATION_MODES:
        err.append("isolation: 取值非法 %r (只允许 %s)"
                   % (iso, " / ".join(ISOLATION_MODES)))
    # 强制隔离的数据目录白名单: 必须是相对插件目录的相对路径, 禁止越界。
    # 这里只做**字面量**校验 (纯函数, 不碰文件系统); 真实路径是否落在插件
    # 目录内由隔离策略在加载时再判一次 (见 console/plugin_isolation.py)。
    data_dirs = m.get("data_dirs")
    if data_dirs is not None:
        if not isinstance(data_dirs, list) or \
                not all(_is_str(x) for x in data_dirs):
            err.append("data_dirs: 必须是字符串数组 (相对插件目录的相对路径)")
        else:
            for d in data_dirs:
                norm = d.replace("\\", "/")
                if (not norm.strip() or norm.startswith("/")
                        or norm.startswith("~") or ":" in norm
                        or ".." in norm.split("/")):
                    err.append("data_dirs: %r 非法 (必须是相对路径且不含 ..)"
                               % d)

    # 4) 权限 (白名单)
    if "permissions" in m:
        perms = _check_permissions(m["permissions"], err, warn)
        if "ui" in m and m.get("ui") and "ui:panel" not in perms:
            err.append("permissions: 声明了 ui 面板就必须同时声明权限 ui:panel")
        if any(p in PERMISSIONS and is_dangerous(p) for p in perms):
            pass  # 高危权限本身合法, 运行时还有闸门
    else:
        perms = []

    # 5) 事件订阅 (对照登记表)
    if "event_subscriptions" in m:
        subs = _check_events(m["event_subscriptions"], err, warn)
    else:
        subs = []

    # 6) UI 面板
    if "ui" in m:
        panels = _check_ui(m["ui"], err, warn)
    else:
        panels = []

    # 7) config / requires / platform
    cfg = _check_config(m.get("config", {}), err)
    plat_primary, plat_list = _check_platform_scope(m, err)
    probe = dict(m.get("requires") or {}) if isinstance(m.get("requires"), dict) else {}
    probe["_self_id"] = pid if _is_str(pid) else None
    req = _check_requires(
        probe if isinstance(m.get("requires"), dict) else m.get("requires", {}),
        err, known_plugin_ids, platform_version)

    v.ok = not err
    if v.ok:
        # 归一化: 补齐可选字段, 下游就不用到处写 .get()
        m["permissions"] = perms
        m["event_subscriptions"] = subs
        m["ui"] = panels
        m["config"] = cfg
        m["requires"] = req
        m["isolation"] = iso
        m["data_dirs"] = [str(x) for x in (data_dirs or [])]
        m["platform"] = plat_primary
        m["platforms"] = plat_list
        m["plugin_id"] = pid
        m["version"] = str(m["version"]).strip()
        m["name"] = str(m["name"]).strip()
        m["author"] = str(m["author"]).strip()
        m["description"] = str(m["description"]).strip()
        m["entrypoint"] = str(m["entrypoint"]).strip()
        v.manifest = m
    return v