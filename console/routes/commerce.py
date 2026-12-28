"""商业化推广、自营商品与 16688 货源路由（从 console.api 抽出）。"""
from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import APIRouter, HTTPException

from ..merchant_16688 import Client16688, DEFAULT_GATEWAY

router = APIRouter()


def _h():
    """Run-time host module lookup so monkeypatch on console.api stays effective."""
    from .. import api as _api
    return _api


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

__all__ = [
    "get_mall_config",
    "set_mall_config",
    "list_ad_slots",
    "get_ad_slot",
    "upsert_ad_slot",
    "delete_ad_slot",
    "list_self_products",
    "get_self_product",
    "upsert_self_product",
    "delete_self_product",
    "Client16688",
    "DEFAULT_GATEWAY",
    "_get_16688_client",
    "get_16688_config",
    "save_16688_config",
    "test_16688_connection",
    "get_16688_balance",
    "get_16688_goods",
    "sync_16688_to_mall",
]

# ===========================================================================
# 商业推广广告位与自营优选商品库 (2026-11-04)
# ===========================================================================

@router.get("/api/mall/config")
async def get_mall_config() -> Dict[str, Any]:
    """获取自营优选与商业推广全局配置（总开关、TG联系方式、扫码图）。"""
    st = _h()._store()
    u = _h().get_current_user()
    is_admin = (u.get("role") == "admin")
    cfg = st.get_mall_config()
    return {"ok": True, "config": cfg, "is_admin": is_admin}


@router.post("/api/mall/config")
async def set_mall_config(body: Dict[str, Any]) -> Dict[str, Any]:
    """修改自营优选与商业推广全局配置（系统管理员特权）。"""
    u = _h().get_current_user()
    if u.get("role") != "admin":
        raise HTTPException(status_code=403, detail="仅系统管理员有权修改自营商城与联系配置")

    st = _h()._store()
    updated = st.set_mall_config(body)
    return {"ok": True, "config": updated}


@router.get("/api/ads/slots")
async def list_ad_slots(enabled_only: bool = True) -> Dict[str, Any]:
    """获取广告位配置列表（公开接口，未传 Token 或普通用户仅展示启用中展位）。"""
    st = _h()._store()
    u = _h().get_current_user()
    is_admin = (u.get("role") == "admin")
    cfg = st.get_mall_config()
    mall_enabled = bool(cfg.get("mall_enabled", True))

    if not mall_enabled and not is_admin:
        return {"ok": True, "slots": [], "mall_enabled": False, "is_admin": False}

    slots = st.list_ad_slots(enabled_only=(enabled_only and not is_admin))
    return {"ok": True, "slots": slots, "is_admin": is_admin, "mall_enabled": mall_enabled, "config": cfg}


@router.get("/api/ads/slots/{slot_id}")
async def get_ad_slot(slot_id: str) -> Dict[str, Any]:
    """获取指定广告位内容。"""
    st = _h()._store()
    slot = st.get_ad_slot(slot_id)
    if not slot:
        raise HTTPException(status_code=404, detail="广告展位不存在")
    return {"ok": True, "slot": slot}


@router.post("/api/ads/slots")
async def upsert_ad_slot(body: Dict[str, Any]) -> Dict[str, Any]:
    """新增或更新广告位配置（管理员独享特权）。"""
    u = _h().get_current_user()
    if u.get("role") != "admin":
        raise HTTPException(status_code=403, detail="仅系统管理员有权配置商业广告位")

    slot_id = str(body.get("slot_id") or "").strip()
    title = str(body.get("title") or "").strip()
    if not slot_id or not title:
        raise HTTPException(status_code=400, detail="广告位标识 (slot_id) 与广告标题 (title) 为必填项")

    subtitle = str(body.get("subtitle") or "").strip()
    badge = str(body.get("badge") or "商业推广").strip()
    image_url = str(body.get("image_url") or "").strip()
    link_url = str(body.get("link_url") or "").strip()
    button_text = str(body.get("button_text") or "了解详情 ↗").strip()
    enabled = 1 if _h()._as_bool_or_400(body.get("enabled"), "enabled", True) else 0
    sort_order = int(body.get("sort_order") or 0)

    st = _h()._store()
    st.upsert_ad_slot(
        slot_id=slot_id,
        title=title,
        subtitle=subtitle,
        badge=badge,
        image_url=image_url,
        link_url=link_url,
        button_text=button_text,
        enabled=enabled,
        sort_order=sort_order,
    )
    return {"ok": True, "slot": st.get_ad_slot(slot_id)}


@router.delete("/api/ads/slots/{slot_id}")
async def delete_ad_slot(slot_id: str) -> Dict[str, Any]:
    """删除指定广告位（管理员独享特权）。"""
    u = _h().get_current_user()
    if u.get("role") != "admin":
        raise HTTPException(status_code=403, detail="仅系统管理员有权删除商业广告位")

    st = _h()._store()
    n = st.delete_ad_slot(slot_id)
    if n == 0:
        raise HTTPException(status_code=404, detail="未找到要删除的广告位")
    return {"ok": True, "deleted": slot_id}


@router.get("/api/self_products")
async def list_self_products(
    category: Optional[str] = None,
    search: Optional[str] = None,
    limit: int = 50,
    offset: int = 0,
    include_all: bool = False,
) -> Dict[str, Any]:
    """获取自营优选商品列表（支持分类、关键字搜索；普通用户默认只返回上架中商品）。"""
    st = _h()._store()
    u = _h().get_current_user()
    is_admin = (u.get("role") == "admin")
    cfg = st.get_mall_config()
    mall_enabled = bool(cfg.get("mall_enabled", True))

    if not mall_enabled and not is_admin:
        return {
            "ok": True,
            "total": 0,
            "products": [],
            "limit": limit,
            "offset": offset,
            "mall_enabled": False,
            "is_admin": False,
            "config": cfg,
        }

    enabled_only = not (is_admin and include_all)
    limit = max(1, min(limit, 200))
    offset = max(0, offset)

    products = st.list_self_products(
        enabled_only=enabled_only,
        category=category,
        search=search,
        limit=limit,
        offset=offset,
    )
    total = st.count_self_products(
        enabled_only=enabled_only,
        category=category,
        search=search,
    )
    return {
        "ok": True,
        "total": total,
        "products": products,
        "limit": limit,
        "offset": offset,
        "mall_enabled": mall_enabled,
        "is_admin": is_admin,
        "config": cfg,
    }


@router.get("/api/self_products/{product_id}")
async def get_self_product(product_id: int) -> Dict[str, Any]:
    """获取指定自营商品详情。"""
    st = _h()._store()
    prod = st.get_self_product(product_id)
    if not prod:
        raise HTTPException(status_code=404, detail="未找到该自营商品")
    return {"ok": True, "product": prod}


@router.post("/api/self_products")
async def upsert_self_product(body: Dict[str, Any]) -> Dict[str, Any]:
    """新增或更新自营商品信息（管理员独享特权）。"""
    u = _h().get_current_user()
    if u.get("role") != "admin":
        raise HTTPException(status_code=403, detail="仅系统管理员有权上架与维护自营商品")

    title = str(body.get("title") or "").strip()
    if not title:
        raise HTTPException(status_code=400, detail="商品标题为必填项")

    st = _h()._store()
    pid = st.upsert_self_product(body)
    saved = st.get_self_product(pid)
    return {"ok": True, "id": pid, "product": saved}


@router.delete("/api/self_products/{product_id}")
async def delete_self_product(product_id: int) -> Dict[str, Any]:
    """下架/删除自营商品（管理员独享特权）。"""
    u = _h().get_current_user()
    if u.get("role") != "admin":
        raise HTTPException(status_code=403, detail="仅系统管理员有权下架/删除自营商品")

    st = _h()._store()
    n = st.delete_self_product(product_id)
    if n == 0:
        raise HTTPException(status_code=404, detail="商品不存在或已删除")
    return {"ok": True, "deleted_id": product_id}




# ===========================================================================
# 指定第三方商家对接: 16688 开放平台插件与管理接口 (2026-11-04)
# ===========================================================================


def _get_16688_client(override_cfg: Optional[Dict[str, Any]] = None) -> Client16688:
    st = _h()._store()
    cfg = st.get_setting("plugin_config.merchant.16688", {}) or {}
    if override_cfg:
        cfg = {**cfg, **override_cfg}
    gw = cfg.get("gateway_url") or DEFAULT_GATEWAY
    app_id = cfg.get("app_id") or ""
    secret = cfg.get("secret") or ""
    return Client16688(gateway_url=gw, app_id=app_id, secret=secret)


@router.get("/api/merchant/16688/config")
async def get_16688_config() -> Dict[str, Any]:
    """获取 16688 商家对接网关地址与凭证配置（管理员特权）。"""
    u = _h().get_current_user()
    if u.get("role") != "admin":
        raise HTTPException(status_code=403, detail="仅系统管理员有权查看商家对接配置")

    st = _h()._store()
    cfg = st.get_setting("plugin_config.merchant.16688", {}) or {}
    gw = cfg.get("gateway_url") or DEFAULT_GATEWAY
    app_id = cfg.get("app_id") or ""
    secret = cfg.get("secret") or ""
    enabled = bool(cfg.get("enabled", 1))

    pm = _h()._state.get("plugin_manager")
    rec = pm.records.get("merchant.16688") if pm else None
    plugin_info = {
        "installed": bool(rec),
        "state": rec.state if rec else "not_installed",
        "name": (rec.manifest.get("name") if rec and rec.manifest else "16688 商家与自动供货对接"),
        "version": (rec.manifest.get("version") if rec and rec.manifest else "1.0.0"),
    }

    return {
        "ok": True,
        "config": {
            "gateway_url": gw,
            "app_id": app_id,
            "secret": secret,
            "enabled": enabled,
            "is_configured": bool(app_id and secret),
        },
        "plugin": plugin_info,
    }


@router.post("/api/merchant/16688/config")
async def save_16688_config(body: Dict[str, Any]) -> Dict[str, Any]:
    """保存 16688 商家对接网关地址、app_id与secret（管理员特权，插件形式同步生效）。"""
    u = _h().get_current_user()
    if u.get("role") != "admin":
        raise HTTPException(status_code=403, detail="仅系统管理员有权修改商家对接配置")

    st = _h()._store()
    cur = st.get_setting("plugin_config.merchant.16688", {}) or {}
    updated = {
        **cur,
        "gateway_url": (body.get("gateway_url") or DEFAULT_GATEWAY).strip(),
        "app_id": (body.get("app_id") or "").strip(),
        "secret": (body.get("secret") or "").strip(),
        "enabled": 1 if _h()._as_bool_or_400(body.get("enabled"), "enabled", True) else 0,
    }

    # 1. 存入 store settings 表
    await st.set_setting("plugin_config.merchant.16688", updated)

    # 2. 如果 settings 包装层存在，同步落库并通知热更新
    try:
        sg = _h()._settings()
        if sg:
            await sg.set("plugin_config.merchant.16688", updated, by="merchant-config:16688")
    except Exception:
        pass

    # 3. 同步至插件实例运行时上下文
    pm = _h()._state.get("plugin_manager")
    if pm:
        rec = pm.records.get("merchant.16688")
        if rec and rec.ctx:
            rec.ctx.config = dict(updated)

    return {"ok": True, "config": updated}


@router.post("/api/merchant/16688/test")
async def test_16688_connection(body: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """测试 16688 网关与 HMAC-SHA256 签名鉴权连通性（管理员特权）。"""
    u = _h().get_current_user()
    if u.get("role") != "admin":
        raise HTTPException(status_code=403, detail="仅系统管理员有权执行连通性探测")

    client = _get_16688_client(override_cfg=body)
    res = client.test_connection()
    if isinstance(res, dict) and not res.get("ok"):
        _notify(
            str(u.get("id") or "admin"), "error", "ecommerce",
            "16688 商家网关连通性测试失败",
            str(res.get("error") or res.get("message") or "无法连接 16688 开放平台网关")[:200],
            payload={"res": res},
            dedup_key="16688_conn_err",
        )
    return res


@router.get("/api/merchant/16688/balance")
async def get_16688_balance() -> Dict[str, Any]:
    """实时查询 16688 商户可用运营钱包余额。"""
    u = _h().get_current_user()
    if u.get("role") != "admin":
        raise HTTPException(status_code=403, detail="仅系统管理员有权查询商户余额")

    client = _get_16688_client()
    res = client.get_balance()
    uid = str(u.get("id") or "admin")
    if isinstance(res, dict):
        if not res.get("ok"):
            _notify(
                uid, "error", "ecommerce",
                "16688 商户余额查询失败",
                str(res.get("error") or res.get("message") or "查询 16688 钱包余额失败")[:200],
                dedup_key="16688_balance_err",
            )
        else:
            data_obj = res.get("data") if isinstance(res.get("data"), dict) else res
            raw_bal = data_obj.get("balance") if data_obj.get("balance") is not None else data_obj.get("available_balance")
            try:
                if raw_bal is not None and float(raw_bal) < 100.0:
                    bal_val = float(raw_bal)
                    _notify(
                        uid, "warn", "ecommerce",
                        "16688 商户钱包余额不足预警",
                        f"当前可用余额 ¥{bal_val:.2f}，低于 ¥100.00 预警线，请及时充值以免自动发卡中断",
                        payload={"balance": bal_val},
                        dedup_key="16688_low_balance",
                    )
            except (TypeError, ValueError):
                pass
    return res


@router.get("/api/merchant/16688/goods")
async def get_16688_goods(
    page_no: int = 1,
    page_size: int = 20,
    keywords: str = "",
    source: str = "",
) -> Dict[str, Any]:
    """查询 16688 供货商品列表。"""
    u = _h().get_current_user()
    if u.get("role") != "admin":
        raise HTTPException(status_code=403, detail="仅系统管理员有权检索商家商品")

    client = _get_16688_client()
    res = client.get_goods_list(page_no=page_no, page_size=page_size, keywords=keywords, source=source)
    if isinstance(res, dict) and res.get("ok") is False:
        _notify(
            str(u.get("id") or "admin"), "error", "ecommerce",
            "16688 供货商品检索异常",
            str(res.get("error") or res.get("message") or "拉取 16688 商品列表失败")[:200],
            dedup_key="16688_goods_err",
        )
    return res


@router.post("/api/merchant/16688/sync_to_mall")
async def sync_16688_to_mall(body: Dict[str, Any]) -> Dict[str, Any]:
    """一键将 16688 货源商品上架导入到自营优选商城中（发货类型自动设为自动发卡/提卡，对接平台标记为16688）。"""
    u = _h().get_current_user()
    if u.get("role") != "admin":
        raise HTTPException(status_code=403, detail="仅系统管理员有权导入货源商品")

    goods_no = body.get("goods_no")
    if not goods_no:
        raise HTTPException(status_code=400, detail="必须提供 16688 商品编号 goods_no")

    client = _get_16688_client()
    detail_res = client.get_goods_detail(goods_no)
    goods_info = detail_res.get("data") or {}

    title = body.get("title") or goods_info.get("name") or f"16688 优质货源商品 #{goods_no}"
    price = float(body.get("price") or goods_info.get("price") or 99.0)
    market_price = float(body.get("market_price") or (price * 1.5))
    cover = goods_info.get("image") or body.get("cover_url") or "https://images.unsplash.com/photo-1542744094-3a3172722180?w=600&auto=format&fit=crop&q=80"
    stock = int(goods_info.get("available_quantity") or 999)

    product_payload = {
        "product_id": f"16688_{goods_no}",
        "title": title,
        "category": "数字资产",
        "sub_category": "16688货源",
        "price": price,
        "market_price": market_price,
        "cover_url": cover,
        "sales_count": int(goods_info.get("sales_count") or 100),
        "stock": stock,
        "tags": ["16688供货", "自动发卡", "秒级提卡"],
        "badge": "官方货源",
        "detail_desc": goods_info.get("description") or f"16688 官方货源直供商品 (商品编号: {goods_no})，支持自动秒级发卡兑换。",
        "buy_url": "https://t.me/suimigg",
        "delivery_type": "auto_faka",
        "delivery_note": "16688 开放平台直连 · 下单全自动秒级提卡",
        "platform": "16688商家供货",
        "contact_tg": "@suimigg",
        "enabled": 1,
        "sort_order": 90,
    }

    st = _h()._store()
    pid = st.upsert_self_product(product_payload)
    saved = st.get_self_product(pid)
    return {"ok": True, "id": pid, "product": saved}

