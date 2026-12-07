# -*- coding: utf-8 -*-
"""CI / PR 插件市场静态合规校验脚本。

校验 console/plugins/market/ 下所有插件：
1. 市场根目录不含未托管的散落 .zip 或可执行文件；
2. 必备文件齐全：manifest.json / plugin.py / README.md；
3. manifest.json 禁止包含 installer_owner，且通过 validate_manifest()，0 error、0 warning；
4. PluginMarket.static_check() 通过（含 CRIT-07 AST 高危代码体扫描）；
5. 不含任何私有运行态数据、危险二进制、未审计脚本、package.json install 钩子或 node_modules；
6. 全量文本文件（.py/.json/.mjs/.js/.md/.txt/.ps1 等）通过泄露密钥正则扫描；
7. 后端核心模块 console.api 可正常导入。
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from console.plugin_manifest import validate_manifest
from console.plugin_market import PluginMarket

FORBIDDEN_FILES = {
    "accounts.json",
    "config.json",
    "cards.txt",
    "feimao_tokens.txt",
    "proxy_key.txt",
    "usage_stats.json",
    "batch_results.json",
    "console.token",
    "master.key",
    ".env",
}
FORBIDDEN_SUFFIXES = {".db", ".sqlite", ".sqlite3", ".pem", ".key", ".zip"}

# CRIT-07: 严禁入库的原生可执行二进制/脚本外壳
FORBIDDEN_BINARY_SUFFIXES = {
    ".exe", ".dll", ".so", ".dylib", ".msi", ".com", ".scr", ".vbs", ".hta",
}
SHELL_SCRIPT_SUFFIXES = {".ps1", ".sh", ".bat", ".cmd"}

# 经人工安全审计放行的非 Python 脚本显式白名单 (相对 console/plugins/market/)
AUDITED_SCRIPTS = frozenset({
    "ai-proxy-hub/runtime/claude/tools/accounts.ps1",
})

# package.json 危险生命周期钩子 (npm install 时自动执行任意命令)
FORBIDDEN_NPM_HOOKS = frozenset({
    "preinstall", "install", "postinstall",
    "preuninstall", "uninstall", "postuninstall",
    "prepare",
})

TEXT_SCAN_SUFFIXES = {
    ".py", ".json", ".mjs", ".js", ".md", ".txt", ".ps1", ".sh", ".bat", ".cmd",
    ".yml", ".yaml", ".html",
}

# 密钥/令牌泄露扫描规则: (规则名, 正则, 是否允许示例占位符豁免)
SECRET_PATTERNS = (
    ("PRIVATE_KEY", re.compile(r"-----BEGIN\s+(?:[A-Z0-9 ]+\s+)?PRIVATE KEY-----"), False),
    ("ANTHROPIC_TOKEN", re.compile(r"\bsk-ant-[A-Za-z0-9_-]{16,}"), True),
    ("MISTRAL_TOKEN", re.compile(r"\bsk-mistral-[A-Za-z0-9_-]{16,}"), True),
    ("OPENAI_PROJECT_KEY", re.compile(r"\bsk-proj-[A-Za-z0-9_-]{20,}"), True),
    ("GITHUB_PAT", re.compile(r"\b(?:ghp|gho|ghs|github_pat)_[A-Za-z0-9_]{20,}"), True),
    ("DY_CONSOLE_TOKEN", re.compile(r"\bDY_CONSOLE_TOKEN\s*=\s*['\"]?[A-Za-z0-9._-]{10,}"), True),
    ("ADMIN_TOKEN_LITERAL", re.compile(r"\bADMIN_TOKEN\s*=\s*['\"][^'\"]{8,}['\"]"), True),
)

_PLACEHOLDER_TOKEN_RE = re.compile(
    r"(?i)(?:placeholder|your[-_]|example|dummy|fake|mock|test[-_]session|"
    r"probe[-_]|missing[-_]|hascf[-_]|xxx{2,}|changeme|replace[-_]me)"
)


def _audit_package_json(pkg_file: Path, slug: str, errors: list[str]) -> None:
    rel = pkg_file.relative_to(REPO_ROOT).as_posix()
    try:
        data = json.loads(pkg_file.read_text(encoding="utf-8"))
    except Exception as exc:
        errors.append(f"{slug}: package.json 解析失败 ({rel}): {exc}")
        return
    if not isinstance(data, dict):
        return
    scripts = data.get("scripts")
    if isinstance(scripts, dict):
        for hook in sorted(scripts.keys()):
            if str(hook).lower() in FORBIDDEN_NPM_HOOKS:
                errors.append(
                    f"{slug}: package.json 禁止包含危险生命周期钩子 '{hook}' ({rel})"
                )


def _scan_secrets_in_file(f: Path, slug: str, errors: list[str]) -> None:
    if f.suffix.lower() not in TEXT_SCAN_SUFFIXES:
        return
    try:
        if f.stat().st_size > 2 * 1024 * 1024:
            return
        text = f.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return
    rel = f.relative_to(REPO_ROOT).as_posix()
    for rule_name, pat, allow_placeholder in SECRET_PATTERNS:
        for m in pat.finditer(text):
            matched = m.group(0)
            if allow_placeholder and _PLACEHOLDER_TOKEN_RE.search(matched):
                continue
            line = text.count("\n", 0, m.start()) + 1
            errors.append(
                f"{slug}: 疑似硬编码密钥/令牌 [{rule_name}] ({rel}:{line})"
            )
            break  # 每文件每规则报一次即可


def main() -> int:
    mkt = REPO_ROOT / "console" / "plugins" / "market"
    assert mkt.is_dir(), f"Missing plugin market dir: {mkt}"
    pmkt = PluginMarket(lambda _k, d=None: d, store=None)

    errors: list[str] = []

    # CRIT-07: 检查市场根目录是否存在未托管的 .zip 或散落文件
    plugin_dirs: list[Path] = []
    for child in sorted(mkt.iterdir()):
        if child.name == "__pycache__":
            continue
        if child.is_file():
            if child.suffix.lower() == ".zip":
                errors.append(f"市场根目录禁止存在未解包压缩包: {child.name}")
            elif child.name != "index.json":
                errors.append(f"市场根目录禁止存在未托管散落文件: {child.name}")
            continue
        if child.is_dir() and not child.name.startswith(".") and child.name != "imported":
            plugin_dirs.append(child)

    assert plugin_dirs, "No plugin directories found in console/plugins/market/"

    for d in plugin_dirs:
        slug = d.name
        for req in ("manifest.json", "plugin.py", "README.md"):
            if not (d / req).is_file():
                errors.append(f"{slug}: 缺少必填文件 {req}")
        if not (d / "manifest.json").is_file():
            continue

        for f in d.rglob("*"):
            if "__pycache__" in f.parts:
                continue
            if f.is_dir() and f.name == "node_modules":
                errors.append(f"{slug}: 禁止提交 node_modules 目录 ({f})")
                continue
            if not f.is_file():
                continue

            suf = f.suffix.lower()
            rel_mkt = f.relative_to(mkt).as_posix()
            if f.name.lower() in FORBIDDEN_FILES or suf in FORBIDDEN_SUFFIXES:
                errors.append(f"{slug}: 禁止提交私有或打包文件 ({f.relative_to(REPO_ROOT)})")
            if suf in FORBIDDEN_BINARY_SUFFIXES:
                errors.append(f"{slug}: 禁止提交可执行二进制/脚本 ({f.relative_to(REPO_ROOT)})")
            if suf in SHELL_SCRIPT_SUFFIXES and rel_mkt not in AUDITED_SCRIPTS:
                errors.append(
                    f"{slug}: 禁止提交未经审计的非 Python 脚本 ({rel_mkt})"
                )
            if f.name.lower() == "package.json":
                _audit_package_json(f, slug, errors)
            _scan_secrets_in_file(f, slug, errors)

        mf = json.loads((d / "manifest.json").read_text(encoding="utf-8"))
        if isinstance(mf, dict) and "installer_owner" in mf:
            errors.append(f"{slug}: manifest.json 禁止包含内部保留字段 installer_owner")
        v = validate_manifest(mf)
        if not v.ok or v.errors or v.warnings:
            errors.append(f"{slug}: manifest 校验不通过 errors={v.errors} warnings={v.warnings}")

        chk = pmkt.static_check(slug)
        if not chk.get("ok"):
            errors.append(f"{slug}: static_check 不通过 errors={chk.get('errors')}")
        else:
            print(f"[OK] {slug:<26} -> {mf.get('plugin_id')} v{mf.get('version')}")

    if errors:
        print("\nPlugin market compliance check FAILED:", file=sys.stderr)
        for e in errors:
            print("  -", e, file=sys.stderr)
        return 1

    import console.api  # noqa: F401
    print(f"\nAll {len(plugin_dirs)} market plugins & console.api verified cleanly.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
