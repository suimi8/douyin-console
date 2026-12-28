# -*- coding: utf-8 -*-
"""抖音小店商品库与巨量千川投流分析 API 路由（``/api/ecommerce_suite``）。

严格按当前登录用户 ``owner_id`` 多租户隔离。
"""
from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import APIRouter, HTTPException, Request

from .. import auth as auth_mod
from .. import ecommerce_suite as es

router = APIRouter(prefix="/api/ecommerce_suite", tags=["ecommerce_suite"])


def _notify(owner_id, level, category, title, message, payload=None, dedup_key=""):
    try:
        from console import notify_hub
        fn = getattr(notify_hub, "safe_emit", None)
        if fn:
            fn(owner_id or "", level, category, title, message, payload=payload, dedup_key=dedup_key)
        else:
            notify_hub.emit_notification(owner_id or "", level, category, title, message, payload=payload, dispatch_webhooks=False)
    except Exception:
        pass


def _require_owner(request: Request) -> str:
    u = auth_mod.current_user_var.get()
    if not u and request is not None:
        try:
            u = request.scope.get("state", {}).get("user")
        except Exception:
            u = None
    if not isinstance(u, dict):
        raise HTTPException(status_code=401, detail="需要登录后才能访问抖音电商与千川套件")
    role = str(u.get("role") or "").strip().lower()
    uid = str(u.get("id") or "").strip()
    if not uid and role == "admin":
        uid = "admin"
    if not uid:
        raise HTTPException(status_code=401, detail="需要登录后才能访问抖音电商与千川套件")
    return uid


@router.get("/products")
async def api_list_products(
    request: Request,
    status: Optional[str] = None,
    q: Optional[str] = None,
) -> Dict[str, Any]:
    owner_id = _require_owner(request)
    items = es.list_products(owner_id, status=status, q=q)
    return {"ok": True, "items": items, "total": len(items)}


@router.post("/products")
async def api_upsert_product(request: Request, body: Dict[str, Any]) -> Dict[str, Any]:
    owner_id = _require_owner(request)
    try:
        item = es.upsert_product(owner_id, body or {})
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"ok": True, "item": item}


@router.delete("/products/{row_id}")
async def api_delete_product(request: Request, row_id: int) -> Dict[str, Any]:
    owner_id = _require_owner(request)
    deleted = es.delete_product(owner_id, row_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="商品记录不存在或无权删除")
    return {"ok": True, "deleted": True}


@router.post("/products/import_csv")
async def api_import_products_csv(request: Request, body: Dict[str, Any]) -> Dict[str, Any]:
    owner_id = _require_owner(request)
    csv_text = str((body or {}).get("csv_text") or "")
    res = es.import_products_csv(owner_id, csv_text)
    if res.get("imported", 0) > 0:
        _notify(
            owner_id, "success", "ecommerce",
            "抖店商品 CSV 批量导入完成",
            f"成功导入 {res['imported']} 条商品，跳过 {res.get('skipped', 0)} 条",
            payload={"imported": res["imported"], "skipped": res.get("skipped", 0)},
        )
    return {"ok": True, **res}


@router.post("/products/match")
async def api_match_product(request: Request, body: Dict[str, Any]) -> Dict[str, Any]:
    owner_id = _require_owner(request)
    sku_code = str((body or {}).get("sku_code") or "").strip()
    res = es.match_product_by_sku(owner_id, sku_code)
    return {"ok": True, **res}


@router.post("/cart_quota")
async def api_cart_quota(request: Request, body: Dict[str, Any]) -> Dict[str, Any]:
    owner_id = _require_owner(request)
    payload = body or {}
    account_id = str(payload.get("account_id") or "default").strip()
    followers = int(payload.get("followers") or 0)
    consume = bool(payload.get("consume", False))
    quota_date = payload.get("quota_date")
    res = es.check_and_consume_cart_quota(
        owner_id,
        account_id=account_id,
        followers=followers,
        consume=consume,
        quota_date=str(quota_date).strip() if quota_date else None,
    )
    return {"ok": True, **res}


@router.get("/qianchuan/accounts")
async def api_list_qc_accounts(
    request: Request,
    group_name: Optional[str] = None,
) -> Dict[str, Any]:
    owner_id = _require_owner(request)
    items = es.list_qc_accounts(owner_id, group_name=group_name)
    return {"ok": True, "items": items, "total": len(items)}


@router.post("/qianchuan/accounts")
async def api_upsert_qc_account(request: Request, body: Dict[str, Any]) -> Dict[str, Any]:
    owner_id = _require_owner(request)
    try:
        item = es.upsert_qc_account(owner_id, body or {})
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"ok": True, "item": item}


@router.delete("/qianchuan/accounts/{row_id}")
async def api_delete_qc_account(request: Request, row_id: int) -> Dict[str, Any]:
    owner_id = _require_owner(request)
    deleted = es.delete_qc_account(owner_id, row_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="千川账户不存在或无权删除")
    return {"ok": True, "deleted": True}


@router.get("/qianchuan/plans")
async def api_list_qc_plans(
    request: Request,
    adv_id: Optional[str] = None,
    plan_group: Optional[str] = None,
    sku_code: Optional[str] = None,
) -> Dict[str, Any]:
    owner_id = _require_owner(request)
    items = es.list_qc_plans(owner_id, adv_id=adv_id, plan_group=plan_group, sku_code=sku_code)
    return {"ok": True, "items": items, "total": len(items)}


@router.post("/qianchuan/plans")
async def api_upsert_qc_plan(request: Request, body: Dict[str, Any]) -> Dict[str, Any]:
    owner_id = _require_owner(request)
    try:
        item = es.upsert_qc_plan(owner_id, body or {})
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"ok": True, "item": item}


@router.delete("/qianchuan/plans/{row_id}")
async def api_delete_qc_plan(request: Request, row_id: int) -> Dict[str, Any]:
    owner_id = _require_owner(request)
    deleted = es.delete_qc_plan(owner_id, row_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="千川计划不存在或无权删除")
    return {"ok": True, "deleted": True}


@router.post("/qianchuan/plans/import_csv")
async def api_import_qc_plans_csv(request: Request, body: Dict[str, Any]) -> Dict[str, Any]:
    owner_id = _require_owner(request)
    csv_text = str((body or {}).get("csv_text") or "")
    res = es.import_qc_plans_csv(owner_id, csv_text)
    if res.get("imported", 0) > 0:
        _notify(
            owner_id, "success", "ecommerce",
            "千川投流计划 CSV 批量导入完成",
            f"成功导入 {res['imported']} 条投流计划，跳过 {res.get('skipped', 0)} 条",
            payload={"imported": res["imported"], "skipped": res.get("skipped", 0)},
        )
    return {"ok": True, **res}


@router.get("/qianchuan/coverage")
async def api_qc_coverage(request: Request) -> Dict[str, Any]:
    owner_id = _require_owner(request)
    report = es.compute_coverage_report(owner_id, notify=True)
    return {"ok": True, **report}


@router.post("/qianchuan/diff")
async def api_qc_diff(request: Request, body: Dict[str, Any]) -> Dict[str, Any]:
    _require_owner(request)
    payload = body or {}
    csv_a = str(payload.get("csv_a") or "")
    csv_b = str(payload.get("csv_b") or "")
    diff = es.diff_plan_sheets(csv_a, csv_b)
    return {"ok": True, **diff}
