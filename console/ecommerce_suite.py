# -*- coding: utf-8 -*-
"""抖音小店（抖店）商品库与巨量千川投流分析持久化层。

严格按 ``owner_id`` 多租户隔离，使用 SQLite WAL 模式存储，
不依赖 ``console/plugins/`` 沙箱内的禁用模块。
"""
from __future__ import annotations

import csv
import io
import sqlite3
import time
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from .db_paths import console_db_path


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


VALID_PRODUCT_STATUSES = ("on_sale", "out_of_stock", "off_shelf")

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS doudian_products (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    owner_id TEXT NOT NULL,
    sku_code TEXT NOT NULL,
    product_id TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL DEFAULT '',
    price_yuan REAL NOT NULL DEFAULT 0.0,
    stock INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'on_sale',
    fallback_product_id TEXT NOT NULL DEFAULT '',
    shop_name TEXT NOT NULL DEFAULT '',
    cart_url TEXT NOT NULL DEFAULT '',
    updated_at REAL NOT NULL DEFAULT 0.0,
    UNIQUE(owner_id, sku_code)
);
CREATE INDEX IF NOT EXISTS idx_dd_prod_owner_pid
    ON doudian_products(owner_id, product_id);

CREATE TABLE IF NOT EXISTS doudian_cart_quotas (
    owner_id TEXT NOT NULL,
    account_id TEXT NOT NULL,
    follower_tier TEXT NOT NULL DEFAULT 'starter',
    daily_limit INTEGER NOT NULL DEFAULT 2,
    used_today INTEGER NOT NULL DEFAULT 0,
    quota_date TEXT NOT NULL,
    updated_at REAL NOT NULL DEFAULT 0.0,
    PRIMARY KEY (owner_id, account_id, quota_date)
);

CREATE TABLE IF NOT EXISTS qianchuan_accounts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    owner_id TEXT NOT NULL,
    adv_id TEXT NOT NULL,
    name TEXT NOT NULL DEFAULT '',
    group_name TEXT NOT NULL DEFAULT '默认分组',
    status TEXT NOT NULL DEFAULT 'active',
    daily_budget_yuan REAL NOT NULL DEFAULT 0.0,
    note TEXT NOT NULL DEFAULT '',
    updated_at REAL NOT NULL DEFAULT 0.0,
    UNIQUE(owner_id, adv_id)
);

CREATE TABLE IF NOT EXISTS qianchuan_plans (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    owner_id TEXT NOT NULL,
    adv_id TEXT NOT NULL DEFAULT '',
    plan_name TEXT NOT NULL,
    sku_code TEXT NOT NULL DEFAULT '',
    plan_group TEXT NOT NULL DEFAULT '默认分组',
    spend_yuan REAL NOT NULL DEFAULT 0.0,
    gmv_yuan REAL NOT NULL DEFAULT 0.0,
    roi REAL NOT NULL DEFAULT 0.0,
    orders INTEGER NOT NULL DEFAULT 0,
    stat_date TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'active',
    updated_at REAL NOT NULL DEFAULT 0.0,
    UNIQUE(owner_id, adv_id, plan_name, stat_date)
);
CREATE INDEX IF NOT EXISTS idx_qc_plans_owner_sku
    ON qianchuan_plans(owner_id, sku_code);
"""


def _resolve_db(db_path: Optional[str | Path] = None) -> Path:
    p = Path(db_path) if db_path else console_db_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


@contextmanager
def _connect(db_path: Optional[str | Path] = None):
    p = _resolve_db(db_path)
    conn = sqlite3.connect(str(p), timeout=15.0)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=15000")
        conn.executescript(_SCHEMA_SQL)
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _clean_owner(owner_id: str) -> str:
    oid = str(owner_id or "").strip()
    if not oid:
        raise ValueError("owner_id 不能为空")
    return oid


def _to_float(val: Any, default: float = 0.0) -> float:
    try:
        s = str(val or "").strip().replace(",", "").replace("¥", "").replace("￥", "")
        return float(s) if s else default
    except (ValueError, TypeError):
        return default


def _to_int(val: Any, default: int = 0) -> int:
    try:
        s = str(val or "").strip().replace(",", "")
        return int(float(s)) if s else default
    except (ValueError, TypeError):
        return default


def _normalize_status(raw: Any, stock: int) -> str:
    s = str(raw or "").strip().lower()
    mapping = {
        "on_sale": "on_sale",
        "在售": "on_sale",
        "上架": "on_sale",
        "销售中": "on_sale",
        "out_of_stock": "out_of_stock",
        "缺货": "out_of_stock",
        "售罄": "out_of_stock",
        "无货": "out_of_stock",
        "off_shelf": "off_shelf",
        "下架": "off_shelf",
        "停售": "off_shelf",
    }
    norm = mapping.get(s, "on_sale" if s not in VALID_PRODUCT_STATUSES else s)
    if norm == "on_sale" and stock <= 0:
        return "out_of_stock"
    return norm


def upsert_product(
    owner_id: str,
    data: Dict[str, Any],
    db_path: Optional[str | Path] = None,
) -> Dict[str, Any]:
    oid = _clean_owner(owner_id)
    sku_code = str(data.get("sku_code") or "").strip()
    product_id = str(data.get("product_id") or "").strip()
    if not sku_code and product_id:
        sku_code = product_id
    if not sku_code:
        raise ValueError("sku_code 或 product_id 至少填写一项")
    title = str(data.get("title") or "").strip()
    price_yuan = max(0.0, _to_float(data.get("price_yuan"), 0.0))
    stock = max(0, _to_int(data.get("stock"), 0))
    status = _normalize_status(data.get("status"), stock)
    fallback_pid = str(data.get("fallback_product_id") or "").strip()
    shop_name = str(data.get("shop_name") or "").strip()
    cart_url = str(data.get("cart_url") or "").strip()
    now = time.time()

    with _connect(db_path) as conn:
        conn.execute(
            """
            INSERT INTO doudian_products (
                owner_id, sku_code, product_id, title, price_yuan, stock,
                status, fallback_product_id, shop_name, cart_url, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(owner_id, sku_code) DO UPDATE SET
                product_id = excluded.product_id,
                title = excluded.title,
                price_yuan = excluded.price_yuan,
                stock = excluded.stock,
                status = excluded.status,
                fallback_product_id = excluded.fallback_product_id,
                shop_name = excluded.shop_name,
                cart_url = excluded.cart_url,
                updated_at = excluded.updated_at
            """,
            (
                oid, sku_code, product_id, title, price_yuan, stock,
                status, fallback_pid, shop_name, cart_url, now,
            ),
        )
        row = conn.execute(
            "SELECT * FROM doudian_products WHERE owner_id = ? AND sku_code = ?",
            (oid, sku_code),
        ).fetchone()
    return dict(row) if row else {}


def delete_product(
    owner_id: str,
    product_row_id: int,
    db_path: Optional[str | Path] = None,
) -> bool:
    oid = _clean_owner(owner_id)
    with _connect(db_path) as conn:
        cur = conn.execute(
            "DELETE FROM doudian_products WHERE owner_id = ? AND id = ?",
            (oid, int(product_row_id)),
        )
    return cur.rowcount > 0


def list_products(
    owner_id: str,
    status: Optional[str] = None,
    q: Optional[str] = None,
    db_path: Optional[str | Path] = None,
) -> List[Dict[str, Any]]:
    oid = _clean_owner(owner_id)
    clauses = ["owner_id = ?"]
    params: List[Any] = [oid]
    if status and status.strip():
        clauses.append("status = ?")
        params.append(status.strip())
    if q and q.strip():
        like = f"%{q.strip()}%"
        clauses.append("(sku_code LIKE ? OR product_id LIKE ? OR title LIKE ? OR shop_name LIKE ?)")
        params.extend([like, like, like, like])
    sql = f"SELECT * FROM doudian_products WHERE {' AND '.join(clauses)} ORDER BY updated_at DESC, id DESC"
    with _connect(db_path) as conn:
        rows = conn.execute(sql, params).fetchall()
    return [dict(r) for r in rows]


_PRODUCT_CSV_MAP = {
    "sku_code": ("sku_code", "sku", "商品编码", "货号", "商家编码"),
    "product_id": ("product_id", "商品id", "商品编号", "抖店商品id"),
    "title": ("title", "商品标题", "商品名称", "标题", "名称"),
    "price_yuan": ("price_yuan", "price", "价格", "售价", "单价"),
    "stock": ("stock", "库存", "可售库存"),
    "status": ("status", "状态", "商品状态"),
    "fallback_product_id": ("fallback_product_id", "备用商品id", "兜底商品id", "替代商品id", "fallback"),
    "shop_name": ("shop_name", "店铺", "店铺名称", "店铺名"),
    "cart_url": ("cart_url", "url", "商品链接", "挂车链接"),
}


def _extract_row(raw_row: Dict[str, Any], field_map: Dict[str, Tuple[str, ...]]) -> Dict[str, Any]:
    norm = {str(k or "").strip().lower(): (v if v is not None else "") for k, v in raw_row.items()}
    out: Dict[str, Any] = {}
    for target, aliases in field_map.items():
        for alias in aliases:
            if alias.lower() in norm and str(norm[alias.lower()]).strip() != "":
                out[target] = str(norm[alias.lower()]).strip()
                break
    return out


def import_products_csv(
    owner_id: str,
    csv_text: str,
    db_path: Optional[str | Path] = None,
) -> Dict[str, Any]:
    oid = _clean_owner(owner_id)
    text = (csv_text or "").lstrip("\ufeff").strip()
    if not text:
        return {"imported": 0, "skipped": 0, "errors": ["CSV 内容为空"]}
    reader = csv.DictReader(io.StringIO(text))
    imported = 0
    skipped = 0
    errors: List[str] = []
    for idx, raw in enumerate(reader, start=2):
        rec = _extract_row(raw, _PRODUCT_CSV_MAP)
        if not rec.get("sku_code") and not rec.get("product_id"):
            skipped += 1
            errors.append(f"第 {idx} 行缺少 sku_code 与 product_id")
            continue
        try:
            upsert_product(oid, rec, db_path=db_path)
            imported += 1
        except Exception as exc:
            skipped += 1
            errors.append(f"第 {idx} 行导入失败: {exc}")
    return {"imported": imported, "skipped": skipped, "errors": errors[:20]}


def match_product_by_sku(
    owner_id: str,
    sku_code: str,
    db_path: Optional[str | Path] = None,
) -> Dict[str, Any]:
    oid = _clean_owner(owner_id)
    key = str(sku_code or "").strip()
    if not key:
        return {"matched": False, "used_fallback": False, "primary": None, "effective": None, "reason": "empty_sku"}
    with _connect(db_path) as conn:
        row = conn.execute(
            "SELECT * FROM doudian_products WHERE owner_id = ? AND (sku_code = ? OR product_id = ?) LIMIT 1",
            (oid, key, key),
        ).fetchone()
        if not row:
            return {"matched": False, "used_fallback": False, "primary": None, "effective": None, "reason": "not_found"}
        primary = dict(row)
        if primary["status"] == "on_sale" and int(primary["stock"]) > 0:
            return {"matched": True, "used_fallback": False, "primary": primary, "effective": primary, "reason": "on_sale"}
        fb_id = str(primary.get("fallback_product_id") or "").strip()
        if fb_id:
            fb_row = conn.execute(
                "SELECT * FROM doudian_products WHERE owner_id = ? AND (product_id = ? OR sku_code = ?) LIMIT 1",
                (oid, fb_id, fb_id),
            ).fetchone()
            if fb_row:
                fb = dict(fb_row)
                if fb["status"] == "on_sale" and int(fb["stock"]) > 0:
                    _notify(
                        oid, "warn", "ecommerce",
                        "商品 SKU 已切换至兜底商品",
                        f"主商品 {primary['sku_code']} ({primary['status']}) 不可售，已自动切换至备用商品 {fb.get('sku_code') or fb.get('product_id')}",
                        payload={"sku_code": primary["sku_code"], "primary_status": primary["status"], "fallback_sku": fb.get("sku_code"), "fallback_product_id": fb.get("product_id")},
                        dedup_key=f"sku_fb:{sku_code}",
                    )
                    return {"matched": True, "used_fallback": True, "primary": primary, "effective": fb, "reason": f"fallback_from_{primary['status']}"}
                return {"matched": False, "used_fallback": False, "primary": primary, "effective": None, "reason": f"fallback_unavailable_{fb['status']}"}
    return {"matched": False, "used_fallback": False, "primary": primary, "effective": None, "reason": f"primary_{primary['status']}_no_fallback"}


def compute_daily_cart_quota(followers: int) -> Dict[str, Any]:
    """根据抖音达人粉丝量计算每日挂车视频/图文配额档位。"""
    f = max(0, int(followers))
    if f < 1000:
        tier, limit, label = "starter", 2, "< 1,000 粉 (新手档)"
    elif f < 10000:
        tier, limit, label = "growing", 5, "1,000 - 9,999 粉 (成长档)"
    elif f < 100000:
        tier, limit, label = "mid", 10, "10,000 - 99,999 粉 (腰部档)"
    else:
        tier, limit, label = "top", 20, ">= 100,000 粉 (头部档)"
    return {
        "followers": f,
        "follower_tier": tier,
        "tier_label": label,
        "daily_limit": limit,
    }


def check_and_consume_cart_quota(
    owner_id: str,
    account_id: str,
    followers: int,
    consume: bool = False,
    quota_date: Optional[str] = None,
    db_path: Optional[str | Path] = None,
) -> Dict[str, Any]:
    oid = _clean_owner(owner_id)
    acc = str(account_id or "").strip() or "default"
    qdate = (quota_date or date.today().isoformat()).strip()
    tier_info = compute_daily_cart_quota(followers)
    daily_limit = int(tier_info["daily_limit"])
    now = time.time()

    with _connect(db_path) as conn:
        row = conn.execute(
            """
            SELECT * FROM doudian_cart_quotas
            WHERE owner_id = ? AND account_id = ? AND quota_date = ?
            """,
            (oid, acc, qdate),
        ).fetchone()
        used = int(row["used_today"]) if row else 0
        allowed = used < daily_limit
        consumed = False
        if consume and allowed:
            used += 1
            consumed = True
        conn.execute(
            """
            INSERT INTO doudian_cart_quotas (
                owner_id, account_id, follower_tier, daily_limit, used_today, quota_date, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(owner_id, account_id, quota_date) DO UPDATE SET
                follower_tier = excluded.follower_tier,
                daily_limit = excluded.daily_limit,
                used_today = excluded.used_today,
                updated_at = excluded.updated_at
            """,
            (oid, acc, tier_info["follower_tier"], daily_limit, used, qdate, now),
        )
    remaining = max(0, daily_limit - used)
    if not allowed:
        _notify(
            oid, "warn", "ecommerce",
            "挂车每日配额已达上限",
            f"账号 {acc} 今日挂车配额已用尽 ({used}/{daily_limit}，档位: {tier_info['tier_label']})",
            payload={"account_id": acc, "quota_date": qdate, "used_today": used, "daily_limit": daily_limit, "follower_tier": tier_info["follower_tier"]},
            dedup_key=f"cart_quota:{account_id}",
        )
    return {
        **tier_info,
        "account_id": acc,
        "quota_date": qdate,
        "used_today": used,
        "remaining": remaining,
        "allowed": allowed,
        "consumed": consumed,
    }


def upsert_qc_account(
    owner_id: str,
    data: Dict[str, Any],
    db_path: Optional[str | Path] = None,
) -> Dict[str, Any]:
    oid = _clean_owner(owner_id)
    adv_id = str(data.get("adv_id") or "").strip()
    if not adv_id:
        raise ValueError("adv_id（千川广告主 ID）不能为空")
    name = str(data.get("name") or "").strip() or adv_id
    group_name = str(data.get("group_name") or "").strip() or "默认分组"
    status = str(data.get("status") or "active").strip() or "active"
    budget = max(0.0, _to_float(data.get("daily_budget_yuan"), 0.0))
    note = str(data.get("note") or "").strip()
    now = time.time()
    with _connect(db_path) as conn:
        conn.execute(
            """
            INSERT INTO qianchuan_accounts (
                owner_id, adv_id, name, group_name, status, daily_budget_yuan, note, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(owner_id, adv_id) DO UPDATE SET
                name = excluded.name,
                group_name = excluded.group_name,
                status = excluded.status,
                daily_budget_yuan = excluded.daily_budget_yuan,
                note = excluded.note,
                updated_at = excluded.updated_at
            """,
            (oid, adv_id, name, group_name, status, budget, note, now),
        )
        row = conn.execute(
            "SELECT * FROM qianchuan_accounts WHERE owner_id = ? AND adv_id = ?",
            (oid, adv_id),
        ).fetchone()
    return dict(row) if row else {}


def delete_qc_account(
    owner_id: str,
    row_id: int,
    db_path: Optional[str | Path] = None,
) -> bool:
    oid = _clean_owner(owner_id)
    with _connect(db_path) as conn:
        cur = conn.execute(
            "DELETE FROM qianchuan_accounts WHERE owner_id = ? AND id = ?",
            (oid, int(row_id)),
        )
    return cur.rowcount > 0


def list_qc_accounts(
    owner_id: str,
    group_name: Optional[str] = None,
    db_path: Optional[str | Path] = None,
) -> List[Dict[str, Any]]:
    oid = _clean_owner(owner_id)
    clauses = ["owner_id = ?"]
    params: List[Any] = [oid]
    if group_name and group_name.strip():
        clauses.append("group_name = ?")
        params.append(group_name.strip())
    sql = f"SELECT * FROM qianchuan_accounts WHERE {' AND '.join(clauses)} ORDER BY updated_at DESC, id DESC"
    with _connect(db_path) as conn:
        rows = conn.execute(sql, params).fetchall()
    return [dict(r) for r in rows]


def upsert_qc_plan(
    owner_id: str,
    data: Dict[str, Any],
    db_path: Optional[str | Path] = None,
) -> Dict[str, Any]:
    oid = _clean_owner(owner_id)
    plan_name = str(data.get("plan_name") or "").strip()
    if not plan_name:
        raise ValueError("plan_name（计划名称）不能为空")
    adv_id = str(data.get("adv_id") or "").strip()
    sku_code = str(data.get("sku_code") or "").strip()
    plan_group = str(data.get("plan_group") or "").strip() or "默认分组"
    spend_yuan = max(0.0, _to_float(data.get("spend_yuan"), 0.0))
    gmv_yuan = max(0.0, _to_float(data.get("gmv_yuan"), 0.0))
    raw_roi = data.get("roi")
    if raw_roi is not None and str(raw_roi).strip() != "":
        roi = max(0.0, _to_float(raw_roi, 0.0))
    else:
        roi = round(gmv_yuan / spend_yuan, 4) if spend_yuan > 0 else 0.0
    orders = max(0, _to_int(data.get("orders"), 0))
    stat_date = str(data.get("stat_date") or "").strip() or date.today().isoformat()
    status = str(data.get("status") or "active").strip() or "active"
    now = time.time()

    with _connect(db_path) as conn:
        conn.execute(
            """
            INSERT INTO qianchuan_plans (
                owner_id, adv_id, plan_name, sku_code, plan_group,
                spend_yuan, gmv_yuan, roi, orders, stat_date, status, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(owner_id, adv_id, plan_name, stat_date) DO UPDATE SET
                sku_code = excluded.sku_code,
                plan_group = excluded.plan_group,
                spend_yuan = excluded.spend_yuan,
                gmv_yuan = excluded.gmv_yuan,
                roi = excluded.roi,
                orders = excluded.orders,
                status = excluded.status,
                updated_at = excluded.updated_at
            """,
            (
                oid, adv_id, plan_name, sku_code, plan_group,
                spend_yuan, gmv_yuan, roi, orders, stat_date, status, now,
            ),
        )
        row = conn.execute(
            "SELECT * FROM qianchuan_plans WHERE owner_id = ? AND adv_id = ? AND plan_name = ? AND stat_date = ?",
            (oid, adv_id, plan_name, stat_date),
        ).fetchone()
    return dict(row) if row else {}


def delete_qc_plan(
    owner_id: str,
    row_id: int,
    db_path: Optional[str | Path] = None,
) -> bool:
    oid = _clean_owner(owner_id)
    with _connect(db_path) as conn:
        cur = conn.execute(
            "DELETE FROM qianchuan_plans WHERE owner_id = ? AND id = ?",
            (oid, int(row_id)),
        )
    return cur.rowcount > 0


def list_qc_plans(
    owner_id: str,
    adv_id: Optional[str] = None,
    plan_group: Optional[str] = None,
    sku_code: Optional[str] = None,
    db_path: Optional[str | Path] = None,
) -> List[Dict[str, Any]]:
    oid = _clean_owner(owner_id)
    clauses = ["owner_id = ?"]
    params: List[Any] = [oid]
    if adv_id and adv_id.strip():
        clauses.append("adv_id = ?")
        params.append(adv_id.strip())
    if plan_group and plan_group.strip():
        clauses.append("plan_group = ?")
        params.append(plan_group.strip())
    if sku_code and sku_code.strip():
        clauses.append("sku_code = ?")
        params.append(sku_code.strip())
    sql = f"SELECT * FROM qianchuan_plans WHERE {' AND '.join(clauses)} ORDER BY stat_date DESC, spend_yuan DESC, id DESC"
    with _connect(db_path) as conn:
        rows = conn.execute(sql, params).fetchall()
    return [dict(r) for r in rows]


_QC_PLAN_CSV_MAP = {
    "adv_id": ("adv_id", "广告主id", "账户id", "千川账户id"),
    "plan_name": ("plan_name", "计划名称", "计划名", "广告计划"),
    "sku_code": ("sku_code", "sku", "商品编码", "商品id", "货号"),
    "plan_group": ("plan_group", "计划组", "分组", "组名", "项目组"),
    "spend_yuan": ("spend_yuan", "spend", "消耗", "花费", "总消耗"),
    "gmv_yuan": ("gmv_yuan", "gmv", "成交金额", "成交额", "销售额"),
    "roi": ("roi", "支付roi", "直接roi", "投产比"),
    "orders": ("orders", "成交订单数", "订单数", "单量"),
    "stat_date": ("stat_date", "日期", "统计日期", "date"),
    "status": ("status", "状态", "计划状态"),
}


def import_qc_plans_csv(
    owner_id: str,
    csv_text: str,
    db_path: Optional[str | Path] = None,
) -> Dict[str, Any]:
    oid = _clean_owner(owner_id)
    text = (csv_text or "").lstrip("\ufeff").strip()
    if not text:
        return {"imported": 0, "skipped": 0, "errors": ["CSV 内容为空"]}
    reader = csv.DictReader(io.StringIO(text))
    imported = 0
    skipped = 0
    errors: List[str] = []
    for idx, raw in enumerate(reader, start=2):
        rec = _extract_row(raw, _QC_PLAN_CSV_MAP)
        if not rec.get("plan_name"):
            skipped += 1
            errors.append(f"第 {idx} 行缺少 plan_name（计划名称）")
            continue
        try:
            upsert_qc_plan(oid, rec, db_path=db_path)
            imported += 1
        except Exception as exc:
            skipped += 1
            errors.append(f"第 {idx} 行导入失败: {exc}")
    return {"imported": imported, "skipped": skipped, "errors": errors[:20]}


_ACTIVE_PLAN_STATUSES = {"active", "running", "enabled", "投放中", "启用", ""}


def compute_coverage_report(
    owner_id: str,
    db_path: Optional[str | Path] = None,
    notify: bool = False,
) -> Dict[str, Any]:
    """核对在售抖店 SKU 与在投千川计划的覆盖情况，并按计划组汇总 ROI。"""
    oid = _clean_owner(owner_id)
    products = list_products(oid, db_path=db_path)
    plans = list_qc_plans(oid, db_path=db_path)

    on_sale = [p for p in products if p.get("status") == "on_sale" and int(p.get("stock") or 0) > 0]
    active_plans = [
        pl for pl in plans
        if str(pl.get("status") or "").strip().lower() in _ACTIVE_PLAN_STATUSES
    ]

    covered_keys = set()
    for pl in active_plans:
        sc = str(pl.get("sku_code") or "").strip()
        if sc:
            covered_keys.add(sc)

    covered_skus: List[Dict[str, Any]] = []
    uncovered_skus: List[Dict[str, Any]] = []
    for prod in on_sale:
        sc = str(prod.get("sku_code") or "").strip()
        pid = str(prod.get("product_id") or "").strip()
        if (sc and sc in covered_keys) or (pid and pid in covered_keys):
            covered_skus.append(prod)
        else:
            uncovered_skus.append(prod)

    total_spend = 0.0
    total_gmv = 0.0
    total_orders = 0
    group_map: Dict[str, Dict[str, Any]] = {}
    for pl in plans:
        grp = str(pl.get("plan_group") or "默认分组").strip() or "默认分组"
        spend = float(pl.get("spend_yuan") or 0.0)
        gmv = float(pl.get("gmv_yuan") or 0.0)
        orders = int(pl.get("orders") or 0)
        total_spend += spend
        total_gmv += gmv
        total_orders += orders
        bucket = group_map.setdefault(
            grp,
            {"plan_group": grp, "plan_count": 0, "spend_yuan": 0.0, "gmv_yuan": 0.0, "orders": 0, "roi": 0.0},
        )
        bucket["plan_count"] += 1
        bucket["spend_yuan"] += spend
        bucket["gmv_yuan"] += gmv
        bucket["orders"] += orders

    groups: List[Dict[str, Any]] = []
    for bucket in group_map.values():
        sp = bucket["spend_yuan"]
        gm = bucket["gmv_yuan"]
        bucket["spend_yuan"] = round(sp, 2)
        bucket["gmv_yuan"] = round(gm, 2)
        bucket["roi"] = round(gm / sp, 4) if sp > 0 else 0.0
        groups.append(bucket)
    groups.sort(key=lambda x: x["spend_yuan"], reverse=True)

    total_on_sale = len(on_sale)
    cov_rate = round((len(covered_skus) / total_on_sale) * 100.0, 2) if total_on_sale > 0 else 0.0
    if notify and len(uncovered_skus) > 0:
        _notify(
            oid, "info", "ecommerce",
            "千川投流存在未覆盖在售 SKU",
            f"当前共有 {len(uncovered_skus)}/{total_on_sale} 个在售商品未被活跃千川计划覆盖（覆盖率 {cov_rate}%）",
            payload={"uncovered_count": len(uncovered_skus), "total_on_sale_skus": total_on_sale, "coverage_rate": cov_rate},
            dedup_key="qc_coverage_gap",
        )
    return {
        "total_products": len(products),
        "total_on_sale_skus": total_on_sale,
        "covered_count": len(covered_skus),
        "uncovered_count": len(uncovered_skus),
        "coverage_rate": cov_rate,
        "covered_skus": covered_skus,
        "uncovered_skus": uncovered_skus,
        "total_plans": len(plans),
        "active_plans": len(active_plans),
        "total_spend_yuan": round(total_spend, 2),
        "total_gmv_yuan": round(total_gmv, 2),
        "overall_roi": round(total_gmv / total_spend, 4) if total_spend > 0 else 0.0,
        "total_orders": total_orders,
        "groups": groups,
    }


def _parse_plan_sheet(csv_text: str) -> Dict[Tuple[str, str], Dict[str, Any]]:
    text = (csv_text or "").lstrip("\ufeff").strip()
    if not text:
        return {}
    reader = csv.DictReader(io.StringIO(text))
    rows: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for raw in reader:
        rec = _extract_row(raw, _QC_PLAN_CSV_MAP)
        pname = str(rec.get("plan_name") or "").strip()
        sku = str(rec.get("sku_code") or "").strip()
        if not pname and not sku:
            continue
        spend = max(0.0, _to_float(rec.get("spend_yuan"), 0.0))
        gmv = max(0.0, _to_float(rec.get("gmv_yuan"), 0.0))
        raw_roi = rec.get("roi")
        roi = max(0.0, _to_float(raw_roi, 0.0)) if raw_roi else (round(gmv / spend, 4) if spend > 0 else 0.0)
        orders = max(0, _to_int(rec.get("orders"), 0))
        key = (pname, sku)
        if key in rows:
            rows[key]["spend_yuan"] = round(rows[key]["spend_yuan"] + spend, 2)
            rows[key]["gmv_yuan"] = round(rows[key]["gmv_yuan"] + gmv, 2)
            rows[key]["orders"] += orders
            sp_sum = rows[key]["spend_yuan"]
            rows[key]["roi"] = round(rows[key]["gmv_yuan"] / sp_sum, 4) if sp_sum > 0 else 0.0
        else:
            rows[key] = {
                "plan_name": pname,
                "sku_code": sku,
                "plan_group": str(rec.get("plan_group") or "默认分组").strip(),
                "spend_yuan": round(spend, 2),
                "gmv_yuan": round(gmv, 2),
                "roi": round(roi, 4),
                "orders": orders,
            }
    return rows


def diff_plan_sheets(csv_a: str, csv_b: str) -> Dict[str, Any]:
    """对比两份千川计划导出 CSV（基准表 A vs 新表 B），输出新增/移除/消耗与 ROI 变化。"""
    map_a = _parse_plan_sheet(csv_a)
    map_b = _parse_plan_sheet(csv_b)
    keys_a = set(map_a.keys())
    keys_b = set(map_b.keys())

    added = [map_b[k] for k in sorted(keys_b - keys_a)]
    removed = [map_a[k] for k in sorted(keys_a - keys_b)]
    changed: List[Dict[str, Any]] = []
    unchanged_count = 0

    for k in sorted(keys_a & keys_b):
        a = map_a[k]
        b = map_b[k]
        d_spend = round(b["spend_yuan"] - a["spend_yuan"], 2)
        d_gmv = round(b["gmv_yuan"] - a["gmv_yuan"], 2)
        d_roi = round(b["roi"] - a["roi"], 4)
        d_orders = int(b["orders"] - a["orders"])
        if d_spend == 0 and d_gmv == 0 and d_roi == 0 and d_orders == 0:
            unchanged_count += 1
        else:
            changed.append({
                "plan_name": b["plan_name"],
                "sku_code": b["sku_code"],
                "plan_group": b["plan_group"],
                "spend_a": a["spend_yuan"],
                "spend_b": b["spend_yuan"],
                "spend_delta": d_spend,
                "gmv_a": a["gmv_yuan"],
                "gmv_b": b["gmv_yuan"],
                "gmv_delta": d_gmv,
                "roi_a": a["roi"],
                "roi_b": b["roi"],
                "roi_delta": d_roi,
                "orders_delta": d_orders,
            })

    tot_spend_a = round(sum(r["spend_yuan"] for r in map_a.values()), 2)
    tot_spend_b = round(sum(r["spend_yuan"] for r in map_b.values()), 2)
    tot_gmv_a = round(sum(r["gmv_yuan"] for r in map_a.values()), 2)
    tot_gmv_b = round(sum(r["gmv_yuan"] for r in map_b.values()), 2)
    roi_a = round(tot_gmv_a / tot_spend_a, 4) if tot_spend_a > 0 else 0.0
    roi_b = round(tot_gmv_b / tot_spend_b, 4) if tot_spend_b > 0 else 0.0
    return {
        "added": added,
        "removed": removed,
        "changed": changed,
        "unchanged_count": unchanged_count,
        "summary": {
            "rows_a": len(map_a),
            "rows_b": len(map_b),
            "spend_a": tot_spend_a,
            "spend_b": tot_spend_b,
            "spend_delta": round(tot_spend_b - tot_spend_a, 2),
            "gmv_a": tot_gmv_a,
            "gmv_b": tot_gmv_b,
            "gmv_delta": round(tot_gmv_b - tot_gmv_a, 2),
            "roi_a": roi_a,
            "roi_b": roi_b,
            "roi_delta": round(roi_b - roi_a, 4),
        },
    }
