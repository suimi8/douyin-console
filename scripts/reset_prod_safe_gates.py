# -*- coding: utf-8 -*-
"""将 SQLite 配置表中的写操作与外发 Feature Flags 一键复位为生产 Fail-Closed 基线。

适用场景：从本地自用开发库迁移副本至多租户生产环境前，执行安全闸门复位。
默认以 ``--dry-run`` 只读预览运行，显式传入 ``--apply`` 才落盘修改。
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any, Dict

PROD_SAFE_GATES: Dict[str, Any] = {
    "security.allow_write": False,
    "security.allow_order": False,
    "im.kill_switch": True,
    "im.mode": "draft",
    "im.auto_reply_enabled": False,
    "im.auto_reply_dry_run": True,
    "im.allow_protocol_send": False,
    "comment_ai.enabled": False,
    "comment_ai.dry_run": True,
    "comment_ai.require_approval": True,
    "plugins.full_trust": False,
}


def inspect_and_reset(db_path: Path, apply: bool = False) -> Dict[str, Any]:
    if not db_path.is_file():
        raise FileNotFoundError(f"SQLite database not found: {db_path}")
    conn = sqlite3.connect(str(db_path))
    try:
        cur = conn.cursor()
        tables = {r[0] for r in cur.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "settings" not in tables:
            raise RuntimeError("Target SQLite database does not contain 'settings' table")
        cols = {r[1] for r in cur.execute("PRAGMA table_info(settings)")}
        has_updated_at = "updated_at" in cols
        has_updated_by = "updated_by" in cols
        changes: Dict[str, Dict[str, Any]] = {}
        now = time.time()
        for key, target_val in PROD_SAFE_GATES.items():
            db_key = key if key.startswith("cfg.") else f"cfg.{key}"
            row = cur.execute("SELECT value FROM settings WHERE key = ?", (db_key,)).fetchone()
            old_val = json.loads(row[0]) if row is not None else None
            if old_val != target_val:
                changes[db_key] = {"before": old_val, "after": target_val}
                if apply:
                    val_json = json.dumps(target_val, ensure_ascii=False)
                    if has_updated_at and has_updated_by:
                        cur.execute(
                            "INSERT INTO settings(key, value, updated_at, updated_by) VALUES(?, ?, ?, ?) "
                            "ON CONFLICT(key) DO UPDATE SET value=excluded.value, "
                            "updated_at=excluded.updated_at, updated_by=excluded.updated_by",
                            (db_key, val_json, now, "reset_prod_safe_gates"),
                        )
                    elif has_updated_at:
                        cur.execute(
                            "INSERT INTO settings(key, value, updated_at) VALUES(?, ?, ?) "
                            "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                            (db_key, val_json, now),
                        )
                    else:
                        cur.execute(
                            "INSERT INTO settings(key, value) VALUES(?, ?) "
                            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                            (db_key, val_json),
                        )
        if apply:
            conn.commit()
        integrity = cur.execute("PRAGMA integrity_check").fetchone()[0]
        return {"db": str(db_path), "apply": apply, "changed_count": len(changes),
                "changes": changes, "integrity_check": integrity}
    finally:
        conn.close()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Reset Douyin Console write gates to 100% fail-closed defaults.")
    ap.add_argument("--db", required=True, help="Target SQLite DB path (never point at active local dev DB unintentionally)")
    ap.add_argument("--apply", action="store_true", help="Apply changes (default is dry-run preview)")
    args = ap.parse_args(argv)
    res = inspect_and_reset(Path(args.db), apply=bool(args.apply))
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
