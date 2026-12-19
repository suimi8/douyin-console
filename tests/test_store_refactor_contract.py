"""Contract tests locking console.store exports, signatures, schema & core behavior."""
from __future__ import annotations

import asyncio
import inspect
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import pytest

from console import store as store_mod
from console.store import Store, StoreWriteError, TenantScope

BASELINE_PATH = Path(__file__).parent / "fixtures" / "store_refactor_baseline.json"


def _load_baseline() -> dict:
    return json.loads(BASELINE_PATH.read_text(encoding="utf-8"))


def test_module_exports_contract():
    baseline = _load_baseline()["exports"]
    missing = [name for name in baseline if not hasattr(store_mod, name)]
    assert not missing, f"Missing console.store exports: {missing}"
    for name, expected in baseline.items():
        obj = getattr(store_mod, name)
        actual_kind = type(obj).__name__
        if name == "_store" and expected["kind"] == "NoneType":
            assert actual_kind in ("NoneType", "Store"), (
                f"Export {name} kind mismatch: {actual_kind}"
            )
        else:
            assert actual_kind == expected["kind"], f"Export {name} kind mismatch"
        if "signature" in expected:
            assert str(inspect.signature(obj)) == expected["signature"], (
                f"Export {name} signature mismatch"
            )
            assert inspect.iscoroutinefunction(obj) == expected["is_coro"]


def test_store_methods_and_signatures_contract():
    baseline = _load_baseline()["store_methods"]
    missing = [name for name in baseline if not hasattr(Store, name)]
    assert not missing, f"Missing Store members: {missing}"
    for name, expected in baseline.items():
        attr = getattr(Store, name)
        if "signature" in expected:
            assert str(inspect.signature(attr)) == expected["signature"], (
                f"Store.{name} signature changed"
            )
            assert inspect.iscoroutinefunction(attr) == expected["is_coro"], (
                f"Store.{name} async/sync mismatch"
            )
            if expected["kind"] == "staticmethod":
                raw = inspect.getattr_static(Store, name)
                assert isinstance(raw, staticmethod), f"Store.{name} must stay staticmethod"
            elif expected["kind"] == "classmethod":
                raw = inspect.getattr_static(Store, name)
                assert isinstance(raw, classmethod), f"Store.{name} must stay classmethod"
        else:
            raw = inspect.getattr_static(Store, name)
            assert type(raw).__name__ == expected["kind"], f"Store.{name} attr type mismatch"


def test_schema_tables_columns_and_indexes_contract(tmp_path: Path):
    baseline = _load_baseline()
    db_path = tmp_path / "contract.db"
    st = Store(str(db_path))
    try:
        conn = sqlite3.connect(str(db_path))
        tables = {}
        for (tname,) in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND name NOT LIKE 'sqlite_%' ORDER BY name"
        ).fetchall():
            tables[tname] = [
                {"name": r[1], "type": r[2], "notnull": r[3], "dflt": r[4], "pk": r[5]}
                for r in conn.execute(f'PRAGMA table_info("{tname}")').fetchall()
            ]
        indexes = [
            {"name": r[0], "table": r[1]}
            for r in conn.execute(
                "SELECT name, tbl_name FROM sqlite_master WHERE type='index' "
                "AND name NOT LIKE 'sqlite_autoindex_%' ORDER BY name"
            ).fetchall()
        ]
        conn.close()
    finally:
        asyncio.run(st.close())

    assert tables == baseline["tables"]
    assert indexes == baseline["indexes"]


def test_wal_read_pool_concurrent_reads_and_writes(tmp_path: Path):
    async def _run():
        db_path = tmp_path / "wal_contract.db"
        st = Store(str(db_path))
        await st.start()
        try:
            await st.set_setting("k1", {"v": 42})
            assert await st.flush()
            assert st.get_setting("k1") == {"v": 42}

            def _worker(i: int):
                with st.read_connection() as conn:
                    row = conn.execute("SELECT value FROM settings WHERE key='k1'").fetchone()
                    assert row is not None
                return st.query_one("SELECT key FROM settings WHERE key='k1'")

            with ThreadPoolExecutor(max_workers=6) as ex:
                results = list(ex.map(_worker, range(18)))
            assert all(r == {"key": "k1"} for r in results)

            rows = [{"server_message_id": f"m{i}", "content": f"c{i}"} for i in range(4)]
            with patch.object(store_mod, "BATCH_SIZE", 2):
                n = await st.write_im_messages("acc_a", rows, strict=True)
            assert n == 4
            st.set_tenant_scope(TenantScope(account_ids=frozenset({"acc_a"}), owner_id=1))
            try:
                assert st.tenant_scope is not None
                got = st.query("SELECT server_message_id FROM im_messages ORDER BY server_message_id")
                assert len(got) == 4
            finally:
                st.clear_tenant_scope()
            assert st.tenant_scope is None
            st.set_tenant_scope(TenantScope(account_ids=frozenset({"acc_b"}), owner_id=2))
            try:
                got_other = st.query("SELECT server_message_id FROM im_messages")
                assert got_other == []
            finally:
                st.clear_tenant_scope()
            with pytest.raises(StoreWriteError):
                await st.write_im_messages("acc_a", [{"server_message_id": "bad", "content": []}], strict=True)
        finally:
            await st.close()

    asyncio.run(_run())
