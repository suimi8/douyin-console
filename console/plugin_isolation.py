# -*- coding: utf-8 -*-
"""第三方插件的**强制隔离策略** (audit | enforce 两种模式)。

为什么要有这个模块
------------------
宿主对插件的隔离能力只有两档, 而且都是 **opt-in**:

* ``manifest.isolation="subprocess"`` + ``plugins.sandbox_enabled=true``
  -> 插件在子进程里跑 (见 :mod:`console.plugin_sandbox`), 有硬超时、干净环境
  变量、ctx 权限双重校验;
* 否则插件与宿主 **同进程** (``inprocess``) —— 理论上 ``import os`` 就能
  读写真机上的任意文件。

官方市场插件 (console/plugins/market/ 下的 7 个) 全部走 inprocess, 行为一行
不能变。而**导入 / 第三方插件**是外部代码: 它们既没有声明 isolation, 又可能
随手 ``open()`` 任意路径 —— 这正是 ``plugins.audit_unclassified_isolation``
一直在审计、但只审计不拦截的洞。

本模块把"审计"升级成可执行的策略:

* **audit 模式 (默认)**: 与今天完全一致 —— 只写审计事件
  (``plugin.isolation_unclassified``), **不阻断**加载。
* **enforce 模式**: 非官方插件必须显式声明可验证的隔离边界, 否则
  **fail-closed** —— 拒绝加载该插件并写审计
  (``plugin.isolation_blocked``)。判定失败绝不降级放行。

判定表 (非官方插件)
--------------------

========================  ======  ======  =====================
声明                      audit   enforce 结果
========================  ======  ======  =====================
未声明 isolation           放行    **阻断** 无白名单 / 无进程边界
``inprocess``              放行    **阻断** 无白名单 / 无进程边界
``subprocess``             放行    放行*   有白名单 / 子进程
``container``              放行    放行*   有白名单 / 子进程
========================  ======  ======  =====================

\\* 前提是 ``plugins.sandbox_enabled=true``; 沙箱开关关闭时 enforce 模式
**阻断** (fail-closed), 绝不悄悄退回同进程执行。

``container`` 声明: 宿主本机没有可验证的容器运行时, 因此它按
``subprocess`` 对待 (仍由宿主拉子进程 + 强制文件系统白名单)。这一点在
health / 审计文案里会写明, 不做过度承诺。

文件系统白名单
--------------
无论走哪条路径, 插件可访问的目录只有:

* **插件自身目录** (由宿主按实际安装路径计算, 不需要声明);
* **显式声明的数据目录** (manifest 顶层 ``data_dirs``, 相对插件目录)。

声明非法 (绝对路径 / ``..`` 穿越 / 指向敏感目录 / 含非法字符) 时:
audit 模式剔除该项并审计; enforce 模式**直接阻断** —— 一个声明都写不对的
插件, 没有理由相信它的其余声明。

真正执行白名单的是子进程侧的 :func:`install_fs_guard` (Python 审计钩子,
拦截 ``open`` / ``os.*`` / ``shutil.*`` / 子进程创建), 因此 "禁止任意路径
读写" 是**真执行**, 不是声明。

设计取舍
--------
* **不引入新的运行时依赖**: 判定逻辑是纯函数, 便于单测与 CLI 复用。
* **官方插件判定以"市场根目录条目"为准** (与
  ``plugin_host._is_official_market_plugin`` 同口径): 导入到
  ``market/imported/`` 的第三方插件**不算**官方。
* 本模块不 import 任何 console 包 —— 避免与 plugin_manifest / plugin_host
  形成循环依赖。
"""
from __future__ import annotations

import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

#: 隔离策略模式 (与 settings.plugins.enforce_isolation 同口径)
POLICY_AUDIT = "audit"
POLICY_ENFORCE = "enforce"
POLICY_MODES = (POLICY_AUDIT, POLICY_ENFORCE)

#: 插件可声明的隔离模型 (与 manifest.isolation 同口径)
ISOLATION_INPROCESS = "inprocess"
ISOLATION_SUBPROCESS = "subprocess"
ISOLATION_CONTAINER = "container"

#: 宿主承认"存在进程边界"的隔离模型 (enforce 模式只放行这些)
BOUNDED_ISOLATIONS = (ISOLATION_SUBPROCESS, ISOLATION_CONTAINER)

#: 仓库根 (console/ 的上一级)
REPO_ROOT = Path(__file__).resolve().parent.parent

#: 数据目录声明允许的字符 (相对路径, 不含盘符 / ``..`` / 通配符)
_DATA_DIR_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.\- /]{0,127}$")

#: 任何路径段命中这些名字即视为敏感目录 (无论读写都拒绝)
DENY_SEGMENTS = frozenset({
    ".ssh", ".gnupg", ".aws", ".azure", ".kube", ".docker", ".gnome",
    "secrets", "credentials", "private_keys",
    "system32", "syswow64", "windows",
})

#: 宿主侧永远不可被插件触达的路径 (即使在 allow 名单里)
_DENY_RELPATHS = (
    "console/data",        # 账号物料 / DB / token / 私钥
    "console/data/accounts.json",
    "console/data/console.token",
)


# ====================================================================== 判定结果
@dataclass
class IsolationDecision:
    """一次隔离判定的结果 (纯数据, 不含副作用)。"""

    #: 生效的策略模式 (audit | enforce)
    policy: str = POLICY_AUDIT
    #: 插件 id
    plugin_id: str = ""
    #: 是否官方插件 (官方插件不受本策略约束)
    official: bool = False
    #: manifest 声明的隔离模型 (未声明 = inprocess)
    declared: str = ISOLATION_INPROCESS
    #: 是否**显式**声明了 isolation 字段
    declared_explicitly: bool = False
    #: 允许读写的目录 (插件自身目录 + 声明的数据目录)
    allowed_paths: List[str] = field(default_factory=list)
    #: 被拒绝的数据目录声明 (非法 / 敏感)
    rejected_data_dirs: List[str] = field(default_factory=list)
    #: 是否放行 (False = fail-closed 阻断)
    allowed: bool = True
    #: 阻断原因 (仅在 allowed=False 时有值)
    reason: str = ""
    #: 阻断原因码 (机器可读)
    reason_code: str = ""

    @property
    def blocked(self) -> bool:
        return not self.allowed

    def public(self) -> Dict[str, Any]:
        """给 health / 审计用的可 JSON 化快照。"""
        return {
            "policy": self.policy,
            "plugin_id": self.plugin_id,
            "official": self.official,
            "declared": self.declared,
            "declared_explicitly": self.declared_explicitly,
            "allowed": self.allowed,
            "reason_code": self.reason_code,
            "reason": self.reason,
            "allowed_paths": list(self.allowed_paths),
            "rejected_data_dirs": list(self.rejected_data_dirs),
            "fs_sandbox_enforced": self.policy == POLICY_ENFORCE,
        }


class IsolationPolicyError(RuntimeError):
    """enforce 模式下判定不通过 —— 宿主据此拒绝加载该插件 (fail-closed)。"""


# ====================================================================== 小工具
def _norm_rel(raw: Any) -> str:
    """把数据目录声明归一化成相对 posix 路径 (去空白 / 去首尾斜杠)。"""
    s = str(raw or "").strip().replace("\\", "/")
    while s.startswith("./"):
        s = s[2:]
    return s.strip("/")


def data_dir_error(raw: Any) -> str:
    """校验一条数据目录声明。返回 "" 表示合法, 否则返回中文原因。"""
    s = str(raw or "").strip()
    if not s:
        return "不能为空"
    if s.startswith("~"):
        return "不得使用 ~ 展开的路径 (必须是相对插件目录的相对路径)"
    if s.startswith("/") or s.startswith("\\") or re.match(r"^[A-Za-z]:", s):
        return "必须是相对路径 (不得是绝对路径或盘符路径)"
    rel = _norm_rel(s)
    if not rel:
        return "不能为空"
    if any(p == ".." for p in rel.split("/")):
        return "不得包含 .. 路径穿越"
    if not _DATA_DIR_RE.match(rel):
        return "含非法字符 (只允许字母/数字/下划线/点/横线/空格/斜杠)"
    for seg in rel.lower().split("/"):
        if seg in DENY_SEGMENTS:
            return "指向敏感目录, 不允许作为插件数据目录"
    return ""


def _resolve_under(root: Path, rel: str) -> Optional[Path]:
    """把相对路径解析到 root 之下; 越界 (含 ``..`` / 符号链接逃逸) 返回 None。"""
    if not rel or rel.startswith("/") or ":" in rel:
        return None
    parts = [p for p in rel.split("/") if p and p != "."]
    if not parts:
        return None
    if any(p == ".." for p in parts):
        return None
    try:
        root_resolved = root.resolve()
        target = (root_resolved / Path(*parts)).resolve()
    except (OSError, RuntimeError):
        return None
    try:
        target.relative_to(root_resolved)
    except ValueError:
        return None
    return target


def plugin_data_dirs(manifest: Dict[str, Any]) -> List[str]:
    """读取 manifest 声明的数据目录 (顶层 ``data_dirs`` 列表)。

    返回**原始声明字符串** (未校验) —— 校验统一在 :func:`evaluate` 与
    plugin_manifest 的清单校验里做, 避免两处口径漂移。
    """
    if not isinstance(manifest, dict):
        return []
    raw = manifest.get("data_dirs")
    if not isinstance(raw, (list, tuple)):
        return []
    out: List[str] = []
    seen = set()
    for x in raw:
        s = str(x).strip()
        if s and s not in seen:
            seen.add(s)
            out.append(s)
    return out


def declared_isolation(manifest: Dict[str, Any]) -> Tuple[str, bool]:
    """返回 ``(隔离模型, 是否显式声明)``。

    未声明 -> ``("inprocess", False)``。
    """
    if not isinstance(manifest, dict):
        return (ISOLATION_INPROCESS, False)
    raw = manifest.get("isolation")
    if isinstance(raw, str) and raw.strip():
        return (raw.strip().lower(), True)
    return (ISOLATION_INPROCESS, False)


def _deny_paths() -> List[str]:
    """宿主侧永远拒绝的路径 (绝对路径)。"""
    out: List[str] = []
    for rel in _DENY_RELPATHS:
        p = (REPO_ROOT / rel).resolve()
        out.append(str(p))
    return out


# ====================================================================== 判定
def evaluate(manifest: Dict[str, Any], plugin_root: Any,
             policy: str = POLICY_AUDIT,
             official: bool = False,
             plugin_id: str = "",
             sandbox_enabled: bool = True) -> IsolationDecision:
    """对一个插件做隔离判定 (纯函数: 不碰数据库, 不写文件)。

    参数
    ----
    manifest: 插件 manifest (原始 dict —— 显式声明与否只能看原始键)
    plugin_root: 插件自身目录 (绝对路径或可解析的相对路径)
    policy: ``audit`` (只审计) 或 ``enforce`` (强制阻断)
    official: 是否官方插件 (官方插件一律豁免)
    plugin_id: 插件 id (仅用于回填决策对象)
    sandbox_enabled: 宿主子进程沙箱总开关是否打开
    """
    mode = str(policy or POLICY_AUDIT).strip().lower()
    if mode not in POLICY_MODES:
        mode = POLICY_AUDIT
    declared, explicit = declared_isolation(manifest)
    dec = IsolationDecision(policy=mode, plugin_id=str(plugin_id or ""),
                            official=bool(official), declared=declared,
                            declared_explicitly=explicit)

    # 官方插件: 行为一律不变 (与宿主同进程是既定事实)。
    if official:
        dec.allowed = True
        dec.reason_code = "official_exempt"
        dec.reason = "官方插件, 不受强制隔离策略约束"
        return dec

    root = Path(str(plugin_root)) if plugin_root else Path(".")
    try:
        root_resolved = root.resolve()
    except (OSError, RuntimeError):
        root_resolved = root

    # ---- 文件系统白名单: 插件自身目录永远允许
    allowed_paths: List[str] = []
    if root_resolved.exists():
        allowed_paths.append(str(root_resolved))

    # ---- 显式声明的数据目录
    for raw_dir in plugin_data_dirs(manifest):
        if data_dir_error(raw_dir):
            dec.rejected_data_dirs.append(raw_dir)
            continue
        resolved = _resolve_under(root_resolved, _norm_rel(raw_dir))
        if resolved is None:
            dec.rejected_data_dirs.append(raw_dir)
            continue
        allowed_paths.append(str(resolved))

    dec.allowed_paths = allowed_paths

    # ---- audit 模式: 照旧只审计, 不阻断 (与今天的行为完全一致)。
    if mode != POLICY_ENFORCE:
        return dec

    # ---- enforce 模式: fail-closed 判定
    if not explicit:
        dec.allowed = False
        dec.reason_code = "isolation_undeclared"
        dec.reason = ("非官方插件未声明 isolation; enforce 模式下拒绝加载 "
                      "(需在 manifest 中声明 isolation=subprocess|container "
                      "并列出 data_dirs)")
        return dec

    if declared not in BOUNDED_ISOLATIONS:
        dec.allowed = False
        dec.reason_code = "isolation_not_bounded"
        dec.reason = ("非官方插件声明的隔离模型 %r 不具备进程边界 "
                      "(仅 subprocess / container 受支持); enforce 模式下拒绝加载"
                      % declared)
        return dec

    if not sandbox_enabled:
        dec.allowed = False
        dec.reason_code = "sandbox_disabled"
        dec.reason = ("plugins.sandbox_enabled=false, 宿主无法提供进程边界; "
                      "enforce 模式下拒绝加载 (不降级为同进程执行)")
        return dec

    if dec.rejected_data_dirs:
        dec.allowed = False
        dec.reason_code = "data_dirs_invalid"
        dec.reason = ("非官方插件声明的数据目录非法或指向敏感位置: %s; "
                      "enforce 模式下拒绝加载"
                      % ", ".join(dec.rejected_data_dirs[:5]))
        return dec

    return dec


def enforce(decision: IsolationDecision) -> None:
    """enforce 模式下阻断即抛异常 (fail-closed)。"""
    if decision.allowed:
        return
    raise IsolationPolicyError(
        "插件 %s 隔离校验未通过 [%s]: %s"
        % (decision.plugin_id or "?", decision.reason_code, decision.reason))


def describe_paths(decision: IsolationDecision) -> str:
    """把白名单渲染成审计文案 (只给目录, 不给文件内容)。"""
    return ", ".join(decision.allowed_paths) or "(无)"


# ====================================================================== 子进程侧
def build_fs_guard_spec(manifest: Dict[str, Any], plugin_root: Any,
                        policy: str = POLICY_AUDIT,
                        sandbox_enabled: bool = True) -> Optional[Dict[str, Any]]:
    """构造给子进程用的文件系统白名单 spec (None = 不装审计钩子)。

    只有 enforce 模式 + 可验证的隔离模型 + 沙箱开关打开时才装 ——
    audit 模式下子进程行为与今天完全一致。
    """
    mode = str(policy or POLICY_AUDIT).strip().lower()
    if mode != POLICY_ENFORCE:
        return None
    if not sandbox_enabled:
        return None
    declared, _explicit = declared_isolation(manifest)
    if declared not in BOUNDED_ISOLATIONS:
        return None
    root = Path(str(plugin_root)) if plugin_root else Path(".")
    try:
        root_resolved = root.resolve()
    except (OSError, RuntimeError):
        root_resolved = root
    write: List[str] = []
    if root_resolved.exists():
        write.append(str(root_resolved))
    for raw_dir in plugin_data_dirs(manifest):
        if data_dir_error(raw_dir):
            continue
        resolved = _resolve_under(root_resolved, _norm_rel(raw_dir))
        if resolved is not None:
            write.append(str(resolved))
    return {
        "write": write,
        "deny": _deny_paths(),
        "deny_segments": sorted(DENY_SEGMENTS),
        # 宿主源码树允许读 (插件可能 import console.*), 但 console/data 等
        # 敏感路径在 deny 里, 读写都拒绝。
        "read_extra": [str(REPO_ROOT)],
    }


def runtime_read_roots() -> List[str]:
    """子进程自身的只读根 (解释器 / 标准库 / site-packages)。

    没有它们插件连 ``import json`` 都做不了; 这些路径**只读**。
    """
    roots: List[str] = []
    for p in (sys.prefix, sys.base_prefix, sys.exec_prefix, sys.base_exec_prefix):
        if p:
            roots.append(str(p))
    try:
        import sysconfig
        paths = sysconfig.get_paths()
        for key in ("stdlib", "platstdlib", "purelib", "platlib"):
            v = paths.get(key)
            if v:
                roots.append(str(v))
    except Exception:
        pass
    try:
        import site
        roots.extend([str(p) for p in site.getsitepackages()])
    except Exception:
        pass
    exe = getattr(sys, "executable", "") or ""
    if exe:
        roots.append(os.path.dirname(exe))
    return roots


#: 写类事件 (路径必须在 write 白名单里)
_WRITE_EVENTS = {
    "os.mkdir", "os.rmdir", "os.remove", "os.rename", "os.replace",
    "os.link", "os.symlink", "os.chmod", "os.chown", "os.truncate",
    "os.utime", "os.chdir",
    "shutil.copyfile", "shutil.copytree", "shutil.move", "shutil.rmtree",
}
#: 读类事件 (路径必须在 read 白名单里)
_READ_EVENTS = {
    "os.listdir", "os.scandir",
}
#: 直接拒绝创建子进程 / 执行外部命令
_EXEC_EVENTS = {
    "subprocess.Popen", "os.system", "os.exec", "os.posix_spawn",
    "os.spawn", "os.fork",
}


def _paths_of(event: str, args: Sequence[Any]) -> List[Any]:
    """从审计事件参数里取出路径列表。"""
    if not args:
        return []
    if event in ("os.rename", "os.replace", "os.link", "os.symlink",
                 "shutil.copyfile", "shutil.copytree", "shutil.move"):
        return [args[0], args[1] if len(args) > 1 else None]
    return [args[0]]


def install_fs_guard(spec: Dict[str, Any],
                     runtime_roots: Optional[Sequence[str]] = None) -> None:
    """在当前进程安装文件系统白名单审计钩子 (真执行, 不是声明)。

    允许写: ``spec["write"]`` (插件自身目录 + 声明的数据目录);
    允许读: 上述 + 解释器/标准库只读根 + ``spec["read_extra"]``;
    永远拒绝: ``spec["deny"]`` 之下、命中 ``deny_segments`` 的路径段,
    以及任何创建子进程 / 执行外部命令的动作。
    """
    if not isinstance(spec, dict):
        return

    def _norm(paths: Sequence[Any]) -> List[str]:
        out: List[str] = []
        for p in paths or []:
            try:
                s = os.fspath(p)
            except TypeError:
                continue
            if not isinstance(s, str) or not s:
                continue
            try:
                out.append(os.path.normcase(os.path.abspath(s)))
            except (OSError, ValueError):
                continue
        return out

    write_roots = _norm(spec.get("write") or [])
    deny_roots = _norm(spec.get("deny") or [])
    read_roots = list(write_roots) + _norm(spec.get("read_extra") or []) \
        + _norm(runtime_roots if runtime_roots is not None
                else runtime_read_roots())
    deny_segments = {str(s).lower() for s in (spec.get("deny_segments") or [])}

    def _under(path: str, roots: Sequence[str]) -> bool:
        for r in roots:
            if path == r or path.startswith(r + os.sep):
                return True
        return False

    def _norm_path(raw: Any) -> str:
        try:
            s = os.fspath(raw)
        except TypeError:
            return ""
        if not isinstance(s, str) or not s:
            return ""
        try:
            return os.path.normcase(os.path.abspath(s))
        except (OSError, ValueError):
            return ""

    def _denied(path: str) -> bool:
        if _under(path, deny_roots):
            return True
        if not deny_segments:
            return False
        parts = os.path.normpath(path).replace("\\", "/").split("/")
        return any(p.lower() in deny_segments for p in parts if p)

    def _hook(event: str, args: Tuple[Any, ...]) -> None:
        if event in _EXEC_EVENTS:
            raise PermissionError(
                "插件沙箱禁止创建子进程/执行外部命令 (%s)" % event)
        if event == "open":
            if not args:
                return
            path = _norm_path(args[0])
            if not path:
                return
            mode = str(args[1]) if len(args) > 1 and args[1] else "r"
            write = any(ch in mode for ch in "wxa+")
            if _denied(path):
                raise PermissionError(
                    "插件沙箱禁止访问该路径: %s" % args[0])
            roots = write_roots if write else read_roots
            if not _under(path, roots):
                raise PermissionError(
                    "插件沙箱仅允许访问白名单目录: %s" % args[0])
            return
        if event in _WRITE_EVENTS:
            for raw in _paths_of(event, args):
                path = _norm_path(raw)
                if not path:
                    continue
                if _denied(path):
                    raise PermissionError(
                        "插件沙箱禁止修改该路径: %s" % raw)
                if not _under(path, write_roots):
                    raise PermissionError(
                        "插件沙箱仅允许写入白名单目录: %s" % raw)
            return
        if event in _READ_EVENTS:
            for raw in _paths_of(event, args):
                path = _norm_path(raw)
                if not path:
                    continue
                if _denied(path):
                    raise PermissionError(
                        "插件沙箱禁止访问该路径: %s" % raw)
                if not _under(path, read_roots):
                    raise PermissionError(
                        "插件沙箱仅允许访问白名单目录: %s" % raw)

    sys.addaudithook(_hook)
