"""Contract safety-net tests locking console.api routes, exports, and low-coverage endpoints."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

BASELINE_PATH = Path(__file__).parent / "fixtures" / "api_refactor_baseline.json"

_LOW_COVERAGE_EXPECTED_STATUS = [
    ("GET", "/api/mall/config", (200,)),
    ("GET", "/api/ads/slots", (200,)),
    ("GET", "/api/self_products", (200,)),
    ("PUT", "/api/mall/config", (401, 403)),
    ("GET", "/api/merchant/16688/config", (401, 403)),
    ("POST", "/api/verify/slider/start", (401, 403)),
    ("GET", "/api/audit/logs", (401, 403)),
    ("GET", "/api/export/chat.csv", (401, 403)),
    ("GET", "/api/analytics/summary", (401, 403)),
    ("GET", "/api/rank/room", (401, 403)),
    ("GET", "/api/schedule", (401, 403)),
    ("GET", "/api/runtime/status", (401, 403)),
    ("GET", "/api/mstoken/status", (401, 403)),
    ("GET", "/api/collector/rooms", (401, 403)),
    ("GET", "/api/comment_ai/status", (401, 403)),
]


def test_console_api_route_table_and_spa_order_unchanged():
    import console.api as api

    baseline = json.loads(BASELINE_PATH.read_text(encoding="utf-8"))
    current = [
        {
            "path": getattr(r, "path", None),
            "methods": sorted(getattr(r, "methods", None) or []),
            "endpoint": getattr(getattr(r, "endpoint", None), "__name__", None),
        }
        for r in api.app.router.routes
        if getattr(r, "path", None) is not None
    ]
    has_static = (Path(__file__).resolve().parent.parent / "console" / "static" / "index.html").is_file()
    if has_static:
        assert current[-1]["path"] == "/{spa_path:path}"
    expected_set = {
        (r["path"], tuple(r["methods"]), r["endpoint"])
        for r in baseline["routes"]
        if has_static or r["path"] != "/{spa_path:path}"
    }
    if not has_static:
        expected_set.add(("/", ("GET",), "_no_web"))
    current_set = {(r["path"], tuple(r["methods"]), r["endpoint"]) for r in current}
    missing = expected_set - current_set
    assert not missing, f"Missing routes after refactor: {sorted(missing)[:10]}"
    assert len(current) == len(expected_set)


def test_console_api_legacy_exports_preserved():
    import console.api as api

    baseline = json.loads(BASELINE_PATH.read_text(encoding="utf-8"))
    # Ignore private one-off loop temporaries created during import (and SPA exports when static dir is absent in CI)
    has_static = (Path(__file__).resolve().parent.parent / "console" / "static" / "index.html").is_file()
    skip_tmp = {"_name", "_export", "_mw_name", "_mw_cls", "_mw_count", "_e", "_le_new_routes", "_le_keep"}
    if not has_static:
        skip_tmp |= {"StaticFiles", "_spa_fallback"}
    missing = [
        name for name in baseline["exports"]
        if name not in skip_tmp and not hasattr(api, name)
    ]
    assert not missing, f"Missing legacy exports on console.api: {missing[:20]}"


@pytest.mark.parametrize("method,path,expected", _LOW_COVERAGE_EXPECTED_STATUS)
def test_low_coverage_routes_remain_mounted_and_status_unchanged(
    method: str, path: str, expected: tuple[int, ...]
):
    import console.api as api

    client = TestClient(api.app, raise_server_exceptions=False)
    resp = client.request(method, path)
    assert resp.status_code in expected, f"{method} {path} returned {resp.status_code}, expected {expected}"


def test_verify_official_page_fails_closed_without_token():
    import console.api as api

    client = TestClient(api.app, raise_server_exceptions=False)
    resp = client.get("/verify-official")
    assert resp.status_code == 403
