# -*- coding: utf-8 -*-
"""广告位、自营商品商城配置、多租户插件状态与管理员策略。"""
from __future__ import annotations

import json
import logging
import time
from typing import Any, Dict, List, Optional, Sequence

log = logging.getLogger("console.store")

class PluginsCommerceMixin:
    """广告位、自营商品商城配置、多租户插件状态与管理员策略。"""

    # ------------------------------------------------- 商业推广与自营商品
    def _seed_default_ads_and_products(self) -> None:
        """首次初始化时植入高质感官方预留广告位与推荐自营商品种子数据。"""
        now = time.time()
        try:
            with self._lock:
                ad_count = (self.query_one("SELECT COUNT(*) AS c FROM ad_slots") or {}).get("c", 0)
                if ad_count == 0:
                    default_ads = [
                        (
                            "promote_hero_banner",
                            "✨ 站长精选推荐 · 优质商业合作与自营优品专区",
                            "精选源头供应链深度对接，提供直播选品、品牌推广与私域电商合作支持",
                            "官方合作",
                            "https://images.unsplash.com/photo-1607082348824-0a96f2a4b9da?w=1200&q=80",
                            "https://www.douyin.com",
                            "商务合作与咨询 ↗",
                            1,
                            0,
                            now,
                        ),
                        (
                            "cart_top_banner",
                            "🔥 站长自营品质选品直供 · 源头品质保障直达",
                            "精选高口碑源头好货，全链路把控，点击查看全部自营优选商品",
                            "站长主推",
                            "https://images.unsplash.com/photo-1472851294608-062f824d29cc?w=1200&q=80",
                            "#/promote",
                            "进入自营大厅 ↗",
                            1,
                            1,
                            now,
                        ),
                    ]
                    self._conn.executemany(
                        "INSERT OR IGNORE INTO ad_slots(slot_id, title, subtitle, badge, image_url, link_url, button_text, enabled, sort_order, updated_at) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        default_ads,
                    )
                    self._conn.commit()

                prod_count = (self.query_one("SELECT COUNT(*) AS c FROM self_products") or {}).get("c", 0)
                if prod_count == 0:
                    default_prods = [
                        (
                            "",
                            "【官方自营】抖音爆款多功能无线领夹麦克风 (降噪收音/低延迟)",
                            "直播带货必备 · DSP芯片深度主动降噪 · 20米稳定低延迟传输 · 苹果/安卓Type-C即插即用",
                            129.00,
                            299.00,
                            "已售 1.2万+ 件",
                            "https://images.unsplash.com/photo-1590658268037-6bf12165a8df?w=600&q=80",
                            '["https://images.unsplash.com/photo-1590658268037-6bf12165a8df?w=800&q=80","https://images.unsplash.com/photo-1583394838336-acd977736f90?w=800&q=80"]',
                            "创作者智造自营店",
                            "https://haohuo.jinritemai.com",
                            "👑 站长自营",
                            "数码配件",
                            "正常在售",
                            1,
                            1,
                            0,
                            now,
                            now,
                        ),
                        (
                            "",
                            "【站长主推】4K高清超低延迟桌面直播专业补光灯 (双色温/柔光护眼)",
                            "主播级面光神器 · 360°旋转云台 · 无极亮度与冷暖色温调节 · 柔光不刺眼",
                            189.00,
                            358.00,
                            "已售 8600+ 件",
                            "https://images.unsplash.com/photo-1516035069371-29a1b244cc32?w=600&q=80",
                            '["https://images.unsplash.com/photo-1516035069371-29a1b244cc32?w=800&q=80"]',
                            "创作者智造自营店",
                            "https://haohuo.jinritemai.com",
                            "⭐ 自有主推",
                            "直播设备",
                            "正常在售",
                            1,
                            1,
                            1,
                            now,
                            now,
                        ),
                        (
                            "",
                            "【独家首发】短视频爆款运营与脚本带货实操宝典 (精装全彩实战版)",
                            "千万级带货操盘手核心沉淀 · 100+爆款视频脚本拆解与公式 · 新手起号实操指南",
                            49.90,
                            99.00,
                            "已售 2.5万+ 件",
                            "https://images.unsplash.com/photo-1544716278-ca5e3f4abd8c?w=600&q=80",
                            '["https://images.unsplash.com/photo-1544716278-ca5e3f4abd8c?w=800&q=80"]',
                            "创作者学堂自营",
                            "https://haohuo.jinritemai.com",
                            "🔥 独家货源",
                            "知识实物",
                            "正常在售",
                            1,
                            1,
                            2,
                            now,
                            now,
                        ),
                    ]
                    self._conn.executemany(
                        "INSERT INTO self_products(account_id, title, highlight, price_yuan, original_price, sales_text, cover, images_json, shop_name, detail_url, tier_tag, category, stock_state, is_pinned, enabled, sort_order, created_at, updated_at) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        default_prods,
                    )
                    self._conn.commit()
        except Exception as e:
            log.warning("seed_default_ads_and_products error: %s", e)

    def list_ad_slots(self, enabled_only: bool = False) -> List[Dict[str, Any]]:
        if enabled_only:
            return self.query("SELECT * FROM ad_slots WHERE enabled=1 ORDER BY sort_order ASC, updated_at DESC")
        return self.query("SELECT * FROM ad_slots ORDER BY sort_order ASC, updated_at DESC")

    def get_ad_slot(self, slot_id: str) -> Optional[Dict[str, Any]]:
        return self.query_one("SELECT * FROM ad_slots WHERE slot_id=?", (slot_id,))

    def upsert_ad_slot(self, slot_id: str, title: str, subtitle: str = "",
                        badge: str = "商业推广", image_url: str = "",
                        link_url: str = "", button_text: str = "了解详情 ↗",
                        enabled: int = 1, sort_order: int = 0) -> None:
        now = time.time()
        with self._lock:
            self._conn.execute(
                "INSERT INTO ad_slots(slot_id, title, subtitle, badge, image_url, link_url, button_text, enabled, sort_order, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(slot_id) DO UPDATE SET "
                "title=excluded.title, subtitle=excluded.subtitle, badge=excluded.badge, "
                "image_url=excluded.image_url, link_url=excluded.link_url, "
                "button_text=excluded.button_text, enabled=excluded.enabled, "
                "sort_order=excluded.sort_order, updated_at=excluded.updated_at",
                (slot_id, title, subtitle, badge, image_url, link_url, button_text, int(enabled), int(sort_order), now)
            )
            self._conn.commit()

    def delete_ad_slot(self, slot_id: str) -> int:
        with self._lock:
            cur = self._conn.execute("DELETE FROM ad_slots WHERE slot_id=?", (slot_id,))
            n = cur.rowcount
            self._conn.commit()
        return int(n)

    def list_self_products(self, enabled_only: bool = False,
                           category: Optional[str] = None,
                           search: Optional[str] = None,
                           limit: int = 100, offset: int = 0) -> List[Dict[str, Any]]:
        conditions = []
        args: List[Any] = []
        if enabled_only:
            conditions.append("enabled = 1")
        if category and category != "all" and category != "全部":
            conditions.append("category = ?")
            args.append(category)
        if search and search.strip():
            kw = f"%{search.strip()}%"
            conditions.append("(title LIKE ? OR highlight LIKE ? OR shop_name LIKE ?)")
            args.extend([kw, kw, kw])
        where_clause = ("WHERE " + " AND ".join(conditions)) if conditions else ""
        sql = (
            f"SELECT * FROM self_products {where_clause} "
            f"ORDER BY is_pinned DESC, sort_order ASC, id DESC LIMIT ? OFFSET ?"
        )
        args.extend([limit, offset])
        return self.query(sql, tuple(args))

    def count_self_products(self, enabled_only: bool = False,
                            category: Optional[str] = None,
                            search: Optional[str] = None) -> int:
        conditions = []
        args: List[Any] = []
        if enabled_only:
            conditions.append("enabled = 1")
        if category and category != "all" and category != "全部":
            conditions.append("category = ?")
            args.append(category)
        if search and search.strip():
            kw = f"%{search.strip()}%"
            conditions.append("(title LIKE ? OR highlight LIKE ? OR shop_name LIKE ?)")
            args.extend([kw, kw, kw])
        where_clause = ("WHERE " + " AND ".join(conditions)) if conditions else ""
        sql = f"SELECT COUNT(*) AS c FROM self_products {where_clause}"
        row = self.query_one(sql, tuple(args))
        return int(row["c"]) if row else 0

    def get_self_product(self, product_id: int) -> Optional[Dict[str, Any]]:
        return self.query_one("SELECT * FROM self_products WHERE id=?", (product_id,))

    def get_mall_config(self) -> Dict[str, Any]:
        default_cfg = {
            "mall_enabled": True,
            "contact_tg": "@suimigg",
            "contact_tg_url": "https://t.me/suimigg",
            "contact_qr": "/tg_suimigg_qr.jpg",
            "show_cart_banner": True,
            "show_hero_banner": True,
            "notice": "",
        }
        val = self.get_setting("mall.config", None)
        if isinstance(val, dict):
            default_cfg.update(val)
        return default_cfg

    def set_mall_config(self, cfg: Dict[str, Any]) -> Dict[str, Any]:
        cur = self.get_mall_config()
        cur.update(cfg)
        now = time.time()
        val_json = json.dumps(cur, ensure_ascii=False)
        with self._lock:
            self._conn.execute(
                "INSERT INTO settings(key, value, updated_at, updated_by) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at, updated_by=excluded.updated_by",
                ("mall.config", val_json, now, "admin")
            )
            self._conn.commit()
        return cur

    def upsert_self_product(self, p: Dict[str, Any]) -> int:
        now = time.time()
        pid = p.get("id")
        title = str(p.get("title") or "").strip()
        highlight = str(p.get("highlight") or "").strip()
        price_yuan = float(p.get("price_yuan") or 0.0)
        original_price = float(p.get("original_price") or 0.0)
        sales_text = str(p.get("sales_text") or "").strip()
        cover = str(p.get("cover") or "").strip()
        images_json = p.get("images_json")
        if isinstance(images_json, list):
            images_json = json.dumps(images_json, ensure_ascii=False)
        elif not images_json:
            images_json = "[]"
        shop_name = str(p.get("shop_name") or "自营品质选品").strip()
        detail_url = str(p.get("detail_url") or "").strip()
        tier_tag = str(p.get("tier_tag") or "👑 站长自营").strip()
        category = str(p.get("category") or "数码配件").strip()
        stock_state = str(p.get("stock_state") or "正常在售").strip()
        is_pinned = 1 if p.get("is_pinned") else 0
        enabled = 1 if p.get("enabled", 1) else 0
        sort_order = int(p.get("sort_order") or 0)
        account_id = str(p.get("account_id") or "").strip()
        delivery_type = str(p.get("delivery_type") or "express").strip()
        delivery_note = str(p.get("delivery_note") or "").strip()
        platform = str(p.get("platform") or "Telegram私域").strip()
        contact_tg = str(p.get("contact_tg") or "@suimigg").strip()

        with self._lock:
            if pid:
                self._conn.execute(
                    "UPDATE self_products SET account_id=?, title=?, highlight=?, price_yuan=?, "
                    "original_price=?, sales_text=?, cover=?, images_json=?, shop_name=?, detail_url=?, "
                    "tier_tag=?, category=?, stock_state=?, is_pinned=?, enabled=?, sort_order=?, "
                    "delivery_type=?, delivery_note=?, platform=?, contact_tg=?, updated_at=? "
                    "WHERE id=?",
                    (account_id, title, highlight, price_yuan, original_price, sales_text, cover,
                     images_json, shop_name, detail_url, tier_tag, category, stock_state,
                     is_pinned, enabled, sort_order, delivery_type, delivery_note, platform, contact_tg, now, pid)
                )
                self._conn.commit()
                return int(pid)
            else:
                cur = self._conn.execute(
                    "INSERT INTO self_products(account_id, title, highlight, price_yuan, original_price, "
                    "sales_text, cover, images_json, shop_name, detail_url, tier_tag, category, "
                    "stock_state, is_pinned, enabled, sort_order, delivery_type, delivery_note, platform, contact_tg, "
                    "created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (account_id, title, highlight, price_yuan, original_price, sales_text, cover,
                     images_json, shop_name, detail_url, tier_tag, category, stock_state,
                     is_pinned, enabled, sort_order, delivery_type, delivery_note, platform, contact_tg, now, now)
                )
                new_id = cur.lastrowid
                self._conn.commit()
                return int(new_id)

    def delete_self_product(self, product_id: int) -> int:
        with self._lock:
            cur = self._conn.execute("DELETE FROM self_products WHERE id=?", (product_id,))
            n = cur.rowcount
            self._conn.commit()
        return int(n)

    # ------------------------------------------------------------ 多租户插件状态与管理员全局策略
    def get_user_plugins(self, user_id: str) -> Dict[str, Dict[str, Any]]:
        uid = str(user_id or "").strip()
        if not uid:
            return {}
        rows = self.query(
            "SELECT plugin_id, installed, enabled, installed_at, updated_at "
            "FROM user_plugins WHERE user_id=?",
            (uid,),
        )
        return {
            str(r["plugin_id"]): {
                "plugin_id": str(r["plugin_id"]),
                "installed": bool(r.get("installed")),
                "enabled": bool(r.get("enabled")),
                "installed_at": float(r.get("installed_at") or 0),
                "updated_at": float(r.get("updated_at") or 0),
            }
            for r in rows
            if r.get("plugin_id")
        }

    def get_user_plugin(self, user_id: str, plugin_id: str) -> Optional[Dict[str, Any]]:
        uid = str(user_id or "").strip()
        pid = str(plugin_id or "").strip()
        if not uid or not pid:
            return None
        r = self.query_one(
            "SELECT plugin_id, installed, enabled, installed_at, updated_at "
            "FROM user_plugins WHERE user_id=? AND plugin_id=?",
            (uid, pid),
        )
        if not r:
            return None
        return {
            "plugin_id": str(r["plugin_id"]),
            "installed": bool(r.get("installed")),
            "enabled": bool(r.get("enabled")),
            "installed_at": float(r.get("installed_at") or 0),
            "updated_at": float(r.get("updated_at") or 0),
        }

    async def set_user_plugin(
        self, user_id: str, plugin_id: str, *, installed: bool, enabled: bool
    ) -> Dict[str, Any]:
        uid = str(user_id or "").strip()
        pid = str(plugin_id or "").strip()
        now = time.time()
        cur = self.get_user_plugin(uid, pid)
        inst_at = float((cur or {}).get("installed_at") or now) if installed else 0.0
        await self.execute_write(
            "INSERT INTO user_plugins(user_id, plugin_id, installed, enabled, installed_at, updated_at) "
            "VALUES(?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(user_id, plugin_id) DO UPDATE SET "
            "installed=excluded.installed, enabled=excluded.enabled, "
            "installed_at=CASE WHEN excluded.installed=1 AND user_plugins.installed=0 "
            "THEN excluded.updated_at ELSE user_plugins.installed_at END, "
            "updated_at=excluded.updated_at",
            (uid, pid, 1 if installed else 0, 1 if (installed and enabled) else 0, inst_at, now),
        )
        return {
            "user_id": uid,
            "plugin_id": pid,
            "installed": bool(installed),
            "enabled": bool(installed and enabled),
            "updated_at": now,
        }

    def get_plugin_policies(self) -> Dict[str, Dict[str, Any]]:
        rows = self.query(
            "SELECT plugin_id, allow_users, note, updated_by, updated_at FROM plugin_policies"
        )
        return {
            str(r["plugin_id"]): {
                "plugin_id": str(r["plugin_id"]),
                "allow_users": bool(r.get("allow_users", 1)),
                "note": str(r.get("note") or ""),
                "updated_by": str(r.get("updated_by") or ""),
                "updated_at": float(r.get("updated_at") or 0),
            }
            for r in rows
            if r.get("plugin_id")
        }

    def get_plugin_policy(self, plugin_id: str) -> Dict[str, Any]:
        pid = str(plugin_id or "").strip()
        r = self.query_one(
            "SELECT plugin_id, allow_users, note, updated_by, updated_at "
            "FROM plugin_policies WHERE plugin_id=?",
            (pid,),
        )
        if not r:
            return {"plugin_id": pid, "allow_users": True, "note": "", "updated_by": "", "updated_at": 0.0}
        return {
            "plugin_id": str(r["plugin_id"]),
            "allow_users": bool(r.get("allow_users", 1)),
            "note": str(r.get("note") or ""),
            "updated_by": str(r.get("updated_by") or ""),
            "updated_at": float(r.get("updated_at") or 0),
        }

    async def set_plugin_policy(
        self, plugin_id: str, *, allow_users: bool, note: str = "", updated_by: str = "admin"
    ) -> Dict[str, Any]:
        pid = str(plugin_id or "").strip()
        now = time.time()
        await self.execute_write(
            "INSERT INTO plugin_policies(plugin_id, allow_users, note, updated_by, updated_at) "
            "VALUES(?, ?, ?, ?, ?) "
            "ON CONFLICT(plugin_id) DO UPDATE SET "
            "allow_users=excluded.allow_users, note=excluded.note, "
            "updated_by=excluded.updated_by, updated_at=excluded.updated_at",
            (pid, 1 if allow_users else 0, str(note or "")[:300], str(updated_by or "admin"), now),
        )
        return self.get_plugin_policy(pid)

    async def purge_legacy_plugins(self, legacy_ids: Sequence[str]) -> int:
        ids = [str(x).strip() for x in legacy_ids if str(x).strip()]
        if not ids:
            return 0
        ph = ",".join("?" for _ in ids)
        await self.execute_write(f"DELETE FROM plugins WHERE plugin_id IN ({ph})", tuple(ids))
        await self.execute_write(f"DELETE FROM user_plugins WHERE plugin_id IN ({ph})", tuple(ids))
        await self.execute_write(f"DELETE FROM plugin_policies WHERE plugin_id IN ({ph})", tuple(ids))
        return len(ids)

__all__ = [
    "PluginsCommerceMixin",
]
