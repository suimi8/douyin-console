# -*- coding: utf-8 -*-
"""抖音小店商品库与巨量千川投流套件单元测试与 AST 安全扫描验证。"""
from __future__ import annotations

import json
from pathlib import Path

from console import ecommerce_suite as es
from console.plugin_market import _scan_single_ast


def test_doudian_csv_import_and_sku_fallback(tmp_path: Path):
    db = tmp_path / "ec_test.db"
    csv_text = (
        "sku_code,product_id,title,price_yuan,stock,status,fallback_product_id,shop_name\n"
        "SKU-MAIN,P1001,爆款防晒衣,89.9,0,on_sale,P1002,主力旗舰店\n"
        "SKU-BK,P1002,同款防晒衣备用链接,92.0,50,on_sale,,主力旗舰店\n"
        "SKU-OFF,P1003,已下架外套,199,20,off_shelf,P1002,主力旗舰店\n"
    )
    res = es.import_products_csv("user_a", csv_text, db_path=db)
    assert res["imported"] == 3
    assert res["skipped"] == 0

    items = es.list_products("user_a", db_path=db)
    by_sku = {i["sku_code"]: i for i in items}
    # 库存为 0 自动归一化为 out_of_stock
    assert by_sku["SKU-MAIN"]["status"] == "out_of_stock"
    assert by_sku["SKU-BK"]["status"] == "on_sale"

    # 主商品缺货 -> 自动兜底到 P1002
    m1 = es.match_product_by_sku("user_a", "SKU-MAIN", db_path=db)
    assert m1["matched"] is True
    assert m1["used_fallback"] is True
    assert m1["effective"]["product_id"] == "P1002"

    # 主商品下架 -> 自动兜底到 P1002
    m2 = es.match_product_by_sku("user_a", "SKU-OFF", db_path=db)
    assert m2["matched"] is True
    assert m2["used_fallback"] is True
    assert m2["effective"]["sku_code"] == "SKU-BK"

    # 在售主商品直接命中，不走兜底
    m3 = es.match_product_by_sku("user_a", "SKU-BK", db_path=db)
    assert m3["matched"] is True
    assert m3["used_fallback"] is False
    assert m3["effective"]["sku_code"] == "SKU-BK"


def test_cart_quota_tiers_and_consumption(tmp_path: Path):
    db = tmp_path / "ec_quota.db"
    assert es.compute_daily_cart_quota(500)["daily_limit"] == 2
    assert es.compute_daily_cart_quota(3500)["daily_limit"] == 5
    assert es.compute_daily_cart_quota(55000)["daily_limit"] == 10
    assert es.compute_daily_cart_quota(250000)["daily_limit"] == 20

    # 新手档 2/日：前两次扣减成功，第三次被拦截
    r1 = es.check_and_consume_cart_quota("user_a", "acc_1", 800, consume=True, quota_date="2026-12-26", db_path=db)
    assert r1["allowed"] is True and r1["consumed"] is True and r1["remaining"] == 1
    r2 = es.check_and_consume_cart_quota("user_a", "acc_1", 800, consume=True, quota_date="2026-12-26", db_path=db)
    assert r2["allowed"] is True and r2["consumed"] is True and r2["remaining"] == 0
    r3 = es.check_and_consume_cart_quota("user_a", "acc_1", 800, consume=True, quota_date="2026-12-26", db_path=db)
    assert r3["allowed"] is False and r3["consumed"] is False and r3["used_today"] == 2


def test_qianchuan_coverage_and_group_roi(tmp_path: Path):
    db = tmp_path / "ec_qc.db"
    es.upsert_product("user_a", {"sku_code": "SKU-1", "product_id": "P1", "title": "商品1", "stock": 10, "status": "on_sale"}, db_path=db)
    es.upsert_product("user_a", {"sku_code": "SKU-2", "product_id": "P2", "title": "商品2", "stock": 15, "status": "on_sale"}, db_path=db)
    es.upsert_product("user_a", {"sku_code": "SKU-3", "product_id": "P3", "title": "缺货品", "stock": 0, "status": "out_of_stock"}, db_path=db)

    csv_plans = (
        "adv_id,plan_name,sku_code,plan_group,spend_yuan,gmv_yuan,orders,stat_date,status\n"
        "ADV1,计划A,SKU-1,爆品组,500,2000,25,2026-12-26,active\n"
        "ADV1,计划B,SKU-1,测试组,200,500,6,2026-12-26,active\n"
    )
    imp = es.import_qc_plans_csv("user_a", csv_plans, db_path=db)
    assert imp["imported"] == 2

    rep = es.compute_coverage_report("user_a", db_path=db)
    assert rep["total_on_sale_skus"] == 2
    assert rep["covered_count"] == 1
    assert rep["uncovered_count"] == 1
    assert rep["coverage_rate"] == 50.0
    assert [u["sku_code"] for u in rep["uncovered_skus"]] == ["SKU-2"]
    assert rep["total_spend_yuan"] == 700.0
    assert rep["total_gmv_yuan"] == 2500.0
    assert round(rep["overall_roi"], 2) == round(2500.0 / 700.0, 2)
    grp_map = {g["plan_group"]: g for g in rep["groups"]}
    assert grp_map["爆品组"]["roi"] == 4.0
    assert grp_map["测试组"]["roi"] == 2.5


def test_diff_plan_sheets():
    sheet_a = (
        "plan_name,sku_code,plan_group,spend_yuan,gmv_yuan,orders\n"
        "计划1,SKU-1,爆品组,100,300,5\n"
        "计划2,SKU-2,测款组,50,100,2\n"
        "计划3,SKU-3,爆品组,80,160,3\n"
    )
    sheet_b = (
        "plan_name,sku_code,plan_group,spend_yuan,gmv_yuan,orders\n"
        "计划1,SKU-1,爆品组,150,600,10\n"
        "计划3,SKU-3,爆品组,80,160,3\n"
        "计划4,SKU-4,新品组,200,700,12\n"
    )
    diff = es.diff_plan_sheets(sheet_a, sheet_b)
    assert [r["plan_name"] for r in diff["added"]] == ["计划4"]
    assert [r["plan_name"] for r in diff["removed"]] == ["计划2"]
    assert len(diff["changed"]) == 1
    assert diff["changed"][0]["plan_name"] == "计划1"
    assert diff["changed"][0]["spend_delta"] == 50.0
    assert diff["changed"][0]["roi_delta"] == 1.0
    assert diff["unchanged_count"] == 1
    assert diff["summary"]["spend_delta"] == 200.0


def test_tenant_isolation(tmp_path: Path):
    db = tmp_path / "ec_iso.db"
    p_a = es.upsert_product("tenant_a", {"sku_code": "SKU-ISO", "product_id": "P9", "title": "A商品", "stock": 10}, db_path=db)
    es.upsert_qc_account("tenant_a", {"adv_id": "ADV-A", "name": "A账户"}, db_path=db)
    assert len(es.list_products("tenant_a", db_path=db)) == 1
    assert len(es.list_products("tenant_b", db_path=db)) == 0
    assert es.match_product_by_sku("tenant_b", "SKU-ISO", db_path=db)["matched"] is False
    assert es.delete_product("tenant_b", p_a["id"], db_path=db) is False
    assert len(es.list_qc_accounts("tenant_b", db_path=db)) == 0


def test_plugin_ast_scan_and_manifest_platform_isolation():
    root = Path(__file__).resolve().parent.parent
    for bucket in ("market", "installed"):
        pdir = root / "console" / "plugins" / bucket / "douyin-ecommerce-suite"
        if bucket == "installed" and not pdir.is_dir():
            continue
        plugin_py = pdir / "plugin.py"
        manifest_json = pdir / "manifest.json"
        assert plugin_py.exists() and manifest_json.exists()

        findings = _scan_single_ast(plugin_py.read_text(encoding="utf-8"), str(plugin_py))
        blocks = [f for f in findings if f.startswith("block:")]
        assert blocks == [], f"AST block findings in {bucket}: {blocks}"

        manifest = json.loads(manifest_json.read_text(encoding="utf-8"))
        assert manifest["plugin_id"] == "douyin.ecommerce.suite"
        assert manifest["platform"] == "douyin"
        assert manifest["platforms"] == ["douyin"]
