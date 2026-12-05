# -*- coding: utf-8 -*-
"""CI / PR 插件市场静态合规校验脚本。

校验 console/plugins/market/ 下所有插件：
1. 必备文件齐全：manifest.json / plugin.py / README.md；
2. manifest.json 通过 validate_manifest()，0 error、0 warning；
3. PluginMarket.static_check() 通过（含 P1-8 高危代码体扫描）；
4. 不含任何私有运行态数据或依赖目录（accounts.json / cards.txt / node_modules 等）；
5. 后端核心模块 console.api 可正常导入。
"""
from __future__ import annotations

import json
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


def main() -> int:
    mkt = REPO_ROOT / "console" / "plugins" / "market"
    assert mkt.is_dir(), f"Missing plugin market dir: {mkt}"
    pmkt = PluginMarket(lambda _k, d=None: d, store=None)

    plugin_dirs = sorted(
        p for p in mkt.iterdir()
        if p.is_dir() and not p.name.startswith(".") and p.name != "imported"
    )
    assert plugin_dirs, "No plugin directories found in console/plugins/market/"

    errors: list[str] = []
    for d in plugin_dirs:
        slug = d.name
        for req in ("manifest.json", "plugin.py", "README.md"):
            if not (d / req).is_file():
                errors.append(f"{slug}: 缺少必填文件 {req}")
        if not (d / "manifest.json").is_file():
            continue

        for f in d.rglob("*"):
            if f.is_dir() and f.name == "node_modules":
                errors.append(f"{slug}: 禁止提交 node_modules 目录 ({f})")
            elif f.is_file():
                if f.name.lower() in FORBIDDEN_FILES or f.suffix.lower() in FORBIDDEN_SUFFIXES:
                    errors.append(f"{slug}: 禁止提交私有或打包文件 ({f.relative_to(REPO_ROOT)})")

        mf = json.loads((d / "manifest.json").read_text(encoding="utf-8"))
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
