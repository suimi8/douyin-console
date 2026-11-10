# -*- coding: utf-8 -*-
"""16688 开放平台 (Open API) 商家供货与采购对接核心客户端。

对接规范遵循 16688 官方开放平台文档:
https://www.16688.com.cn/api/purchase/docs/

功能:
1. 规范化参数排序与 HMAC-SHA256 签名计算 (精准匹配 16688 签名规范)
2. 网关请求封装: 自动注入 app_id、秒级时间戳 timestamp、16位随机字符串 nonce、sign
3. 支持商户钱包余额查询 (/openApi/merchant/balance)
4. 支持商品列表检索与详情透视 (/openApi/goods/list, /openApi/goods/detail)
5. 支持采购询价与自动提卡/采购下单 (/openApi/purchase/quotePrice, /openApi/purchase/create)
6. 支持连通性健康探测 (test_connection)
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import secrets
import time
from typing import Any, Dict, List, Optional, Tuple
import urllib.error
import urllib.parse
import urllib.request

logger = logging.getLogger("console.merchant_16688")

DEFAULT_GATEWAY = "https://www.16688.com.cn/openApi"


def endpoint_of(path: str) -> Tuple[str, str]:
    """解析 API 路径得到 controller 与 action (均为小写)。

    例如:
    - /openApi/merchant/balance -> ('merchant', 'balance')
    - /openApi/goods/list -> ('goods', 'list')
    - /openApi/stockSecret/invalidateAll -> ('stocksecret', 'invalidateall')
    """
    parts = [p for p in str(path).split("/") if p]
    try:
        at = [p.lower() for p in parts].index("openapi")
        rest = parts[at + 1 :]
    except ValueError:
        rest = parts

    controller = rest[0].lower() if len(rest) > 0 else ""
    action = rest[1].lower() if len(rest) > 1 else ""
    return controller, action


def normalize_sign_value(value: Any) -> Any:
    """递归规整签名参数中的数组/字典结构，确保 ksort 键名升序。"""
    if value is None or not isinstance(value, (dict, list)):
        return value
    if isinstance(value, list):
        return [normalize_sign_value(v) for v in value]
    if isinstance(value, dict):
        return {k: normalize_sign_value(value[k]) for k in sorted(value.keys())}
    return value


def canonical_value(value: Any) -> str:
    """按 16688 规范将各类值转换为签名所需的规范化字符串。

    - 布尔值: 'true' 或 'false'
    - 字典/列表: JSON 字符串 (无额外空格，键名升序，保留 Unicode)
    - None: 空字符串 ''
    - 其余: 字符串形式
    """
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (dict, list)):
        return json.dumps(normalize_sign_value(value), ensure_ascii=False, separators=(",", ":"))
    if value is None:
        return ""
    return str(value)


def calculate_sign(params: Dict[str, Any], method: str, controller: str, action: str, secret: str) -> str:
    """计算 16688 HMAC-SHA256 签名 (小写 64 位十六进制)。"""
    keys = sorted([k for k in params.keys() if k != "sign"])
    parts = [f"{k}={canonical_value(params[k])}" for k in keys]
    plain = f"{method.upper()}\n{controller}\n{action}\n" + "&".join(parts)
    return hmac.new(secret.encode("utf-8"), plain.encode("utf-8"), hashlib.sha256).hexdigest().lower()


class Client16688:
    """16688 开放平台 API 客户端封装。"""

    def __init__(self, gateway_url: str = DEFAULT_GATEWAY, app_id: str = "", secret: str = ""):
        self.gateway_url = (gateway_url or DEFAULT_GATEWAY).strip().rstrip("/")
        self.app_id = (app_id or "").strip()
        self.secret = (secret or "").strip()

    def is_configured(self) -> bool:
        """检查凭证是否已完整配置。"""
        return bool(self.app_id and self.secret)

    def _build_url(self, path: str) -> str:
        """根据网关地址与 endpoint 构建完整请求 URL。"""
        base = self.gateway_url
        if base.endswith("/openApi"):
            base = base[:-8]  # 去除末尾 /openApi 避免重复拼接
        clean_path = "/" + path.lstrip("/")
        return base + clean_path

    def call_api(self, path: str, biz_params: Optional[Dict[str, Any]] = None, timeout: float = 12.0) -> Dict[str, Any]:
        """发起签名请求并返回解析后的字典响应。"""
        if not self.is_configured():
            return {
                "code": 0,
                "msg": "未配置 16688 app_id 或 secret 凭证",
                "time": int(time.time()),
                "data": None,
            }

        params: Dict[str, Any] = dict(biz_params or {})
        params.pop("sign", None)
        params["app_id"] = self.app_id
        params["timestamp"] = str(int(time.time()))
        params["nonce"] = secrets.token_hex(16)

        controller, action = endpoint_of(path)
        params["sign"] = calculate_sign(params, "POST", controller, action, self.secret)

        req_url = self._build_url(path)
        req_data = json.dumps(params, ensure_ascii=False).encode("utf-8")

        req = urllib.request.Request(
            req_url,
            data=req_data,
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json",
                "User-Agent": "DouyinConsole-16688-Plugin/1.0",
            },
        )

        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw_text = resp.read().decode("utf-8", errors="ignore")
                try:
                    data = json.loads(raw_text)
                    return data
                except Exception:
                    return {
                        "code": 1 if resp.status == 200 else 0,
                        "msg": f"HTTP {resp.status}",
                        "raw": raw_text,
                        "time": int(time.time()),
                        "data": None,
                    }
        except urllib.error.HTTPError as e:
            err_body = e.read().decode("utf-8", errors="ignore")
            logger.warning("16688 API HTTPError [%s]: %s", e.code, err_body)
            try:
                err_json = json.loads(err_body)
                return err_json
            except Exception:
                return {
                    "code": 0,
                    "msg": f"HTTP {e.code}: {e.reason}",
                    "raw": err_body,
                    "time": int(time.time()),
                    "data": None,
                }
        except Exception as e:
            logger.error("16688 API 请求异常: %s", e)
            return {
                "code": 0,
                "msg": f"连接网关异常: {e}",
                "time": int(time.time()),
                "data": None,
            }

    def test_connection(self) -> Dict[str, Any]:
        """连通性健康探测 (调用 /openApi/merchant/balance 验证网关通信与凭证)。"""
        start = time.perf_counter()
        res = self.call_api("/openApi/merchant/balance")
        elapsed_ms = round((time.perf_counter() - start) * 1000, 2)
        code = res.get("code")
        msg = res.get("msg") or ""

        # 判定逻辑:
        # code == 1: 凭证有效且成功查询余额
        # code == 0 且包含 "应用不存在" / "签名错误": 通信畅通但密钥有误
        success = (code == 1)
        reachable = bool(code is not None)

        return {
            "ok": success,
            "reachable": reachable,
            "code": code,
            "msg": msg,
            "data": res.get("data"),
            "latency_ms": elapsed_ms,
            "gateway_url": self.gateway_url,
            "app_id": self.app_id,
        }

    def get_balance(self) -> Dict[str, Any]:
        """查询商户钱包余额。"""
        return self.call_api("/openApi/merchant/balance")

    def get_goods_list(
        self,
        page_no: int = 1,
        page_size: int = 20,
        keywords: str = "",
        source: str = "",
    ) -> Dict[str, Any]:
        """查询商品列表 (本地商品 + 供货货源)。"""
        return self.call_api(
            "/openApi/goods/list",
            {
                "page_no": page_no,
                "page_size": page_size,
                "keywords": keywords,
                "source": source,
            },
        )

    def get_goods_detail(self, goods_no: str) -> Dict[str, Any]:
        """查询商品详情透视。"""
        return self.call_api("/openApi/goods/detail", {"goods_no": goods_no})

    def quote_price(self, goods_no: str, quantity: int = 1) -> Dict[str, Any]:
        """货源商品采购询价。"""
        return self.call_api("/openApi/purchase/quotePrice", {"goods_no": goods_no, "quantity": quantity})

    def create_purchase(self, goods_no: str, quantity: int = 1, remark: str = "自营商城自动采购发卡") -> Dict[str, Any]:
        """发起采购下单 (自动提卡/扣除运营钱包)。"""
        return self.call_api(
            "/openApi/purchase/create",
            {"goods_no": goods_no, "quantity": quantity, "remark": remark},
        )

    def query_purchase(self, trade_no: str) -> Dict[str, Any]:
        """查询采购订单详情与提取已购卡密。"""
        return self.call_api("/openApi/purchase/query", {"trade_no": trade_no})
