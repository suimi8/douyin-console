# -*- coding: utf-8 -*-
"""登录域进程内限速器 (2026-11-06 审计 P1-1 / P2-16 配套, P2-17 的
password_warning 数据源)。

为什么用进程内内存而不是 Redis:
README 明令禁止多 worker 部署 (单进程单 worker), 内存级状态即全局状态;
引入外部存储反而扩大部署面与故障面。多 worker 场景出现时本模块需同步升级。

三组能力:
* 登录失败锁定: (ip, username) 维度, 5 次失败锁 15 分钟, 之后每次再失败
  窗口指数翻倍, 封顶 60 分钟; 成功登录即清零。
* 注册配额: 每 IP 每小时最多 3 次 (进入注册即占额), 缓解「批量注册刷 AI 配额」。
* 播种默认口令检测: 登录响应 password_warning 字段的数据源 (仅提示不阻断,
  现网 admin/admin123456 仍在用, 强制改密会锁死本人)。
"""
from __future__ import annotations

import math
import os
import threading
import time
from collections import OrderedDict
from typing import Dict, List, Optional, Tuple

# ---------------------------------------------------------------- 常量
FAIL_THRESHOLD = 5
IP_FAIL_THRESHOLD = 25             # 单 IP 跨用户名累计失败上限，防多账号撞库喷洒
IP_FAIL_WINDOW_SECONDS = 3600      # 单 IP 累计计数滑动窗口: 1 小时
BASE_LOCK_SECONDS = 15 * 60        # 首次锁定: 15 分钟
MAX_LOCK_SECONDS = 60 * 60         # 指数退避封顶: 60 分钟
REG_WINDOW_SECONDS = 3600          # 注册配额窗口: 1 小时
REG_MAX_PER_WINDOW = 3             # 每窗口每 IP 最多 3 次注册尝试
MAX_ENTRIES = 10000                # LRU 上限, 防内存被海量假 IP 撑爆

SEED_DEFAULT_PASSWORD = os.environ.get("DY_ADMIN_INITIAL_PASSWORD", "")

# 值结构: [fail_count, lock_until_epoch]; lock_until<=now 表示未在锁定期
_FAIL_STORE: "OrderedDict[Tuple[str, str], List[float]]" = OrderedDict()
# 单 IP 跨用户名聚合失败存储: [fail_count, lock_until_epoch, window_start_epoch]
_IP_FAIL_STORE: "OrderedDict[str, List[float]]" = OrderedDict()
# 值结构: [used_count, window_start_epoch]
_REG_STORE: "OrderedDict[str, List[float]]" = OrderedDict()
_SEED_CHECK_CACHE: "OrderedDict[Tuple[str, str], bool]" = OrderedDict()
_SEED_CACHE_MAX = 64
_MUTEX = threading.Lock()


def _norm_username(username: str) -> str:
    """大小写不敏感归一（与 SQLite COLLATE NOCASE 对齐，防大小写变体绕过锁定）。"""
    return (username or "").strip().lower()


def _evict(store: OrderedDict, cap: int) -> None:
    """超上限时从最旧端淘汰 (LRU)。"""
    while len(store) > cap:
        store.popitem(last=False)


def check_locked(ip: str, username: str) -> Optional[int]:
    """该 (ip, username) 或该 ip 整体是否处于锁定期。锁定则返回剩余秒数, 否则 None。"""
    now = time.time()
    uname = _norm_username(username)
    key = (ip, uname)
    remain = 0.0
    with _MUTEX:
        entry = _FAIL_STORE.get(key)
        if entry is not None and entry[1] > now:
            _FAIL_STORE.move_to_end(key)
            remain = max(remain, entry[1] - now)
        ip_entry = _IP_FAIL_STORE.get(ip)
        if ip_entry is not None and ip_entry[1] > now:
            _IP_FAIL_STORE.move_to_end(ip)
            remain = max(remain, ip_entry[1] - now)
    return int(math.ceil(remain)) if remain > 0 else None


def record_fail(ip: str, username: str) -> None:
    """登录失败计数; 达到阈值即锁定, 窗口随失败次数指数翻倍; 同步计入单 IP 聚合阈值。"""
    now = time.time()
    uname = _norm_username(username)
    key = (ip, uname)
    with _MUTEX:
        entry = _FAIL_STORE.get(key)
        if entry is None:
            entry = [0, 0.0]
        entry[0] += 1
        n = entry[0]
        if n >= FAIL_THRESHOLD:
            # 第 5 次: 15 分钟; 第 6 次: 30 分钟; 第 7 次起封顶 60 分钟
            lock_s = min(BASE_LOCK_SECONDS * (2 ** (n - FAIL_THRESHOLD)),
                         MAX_LOCK_SECONDS)
            entry[1] = now + lock_s
        _FAIL_STORE[key] = entry
        _FAIL_STORE.move_to_end(key)
        _evict(_FAIL_STORE, MAX_ENTRIES)

        ip_entry = _IP_FAIL_STORE.get(ip)
        if ip_entry is None or (ip_entry[1] <= now and (now - ip_entry[2]) >= IP_FAIL_WINDOW_SECONDS):
            ip_entry = [0, 0.0, now]
        ip_entry[0] += 1
        if ip_entry[0] >= IP_FAIL_THRESHOLD:
            ip_entry[1] = max(ip_entry[1], now + BASE_LOCK_SECONDS)
        _IP_FAIL_STORE[ip] = ip_entry
        _IP_FAIL_STORE.move_to_end(ip)
        _evict(_IP_FAIL_STORE, MAX_ENTRIES)


def record_success(ip: str, username: str) -> None:
    """成功登录清零失败计数 (正常用户偶发手误不应累积成锁)。"""
    uname = _norm_username(username)
    key = (ip, uname)
    with _MUTEX:
        _FAIL_STORE.pop(key, None)


def register_quota_consume(ip: str) -> Optional[int]:
    """注册按 IP 限速: 尝试即占一格。放行返回 None; 超限返回剩余等待秒数。"""
    now = time.time()
    with _MUTEX:
        entry = _REG_STORE.get(ip)
        if entry is not None and now - entry[1] < REG_WINDOW_SECONDS:
            if entry[0] >= REG_MAX_PER_WINDOW:
                _REG_STORE.move_to_end(ip)
                return int(math.ceil(entry[1] + REG_WINDOW_SECONDS - now))
            entry[0] += 1
            _REG_STORE.move_to_end(ip)
            return None
        _REG_STORE[ip] = [1, now]
        _REG_STORE.move_to_end(ip)
        _evict(_REG_STORE, MAX_ENTRIES)
        return None


def is_default_seed_password(username: str) -> bool:
    """用户当前密码是否仍是首启播种的默认口令 (提示用, 不阻断)。"""
    uname = _norm_username(username)
    if uname != "admin" or not SEED_DEFAULT_PASSWORD:
        return False
    try:
        from .user_auth import get_user_by_username, verify_password
        u = get_user_by_username(uname, include_password=True)
        if not u:
            return False
        h = u.get("password_hash") or ""
        cache_key = (uname, h)
        with _MUTEX:
            if cache_key in _SEED_CHECK_CACHE:
                _SEED_CHECK_CACHE.move_to_end(cache_key)
                return _SEED_CHECK_CACHE[cache_key]
        res = bool(verify_password(SEED_DEFAULT_PASSWORD, h))
        with _MUTEX:
            _SEED_CHECK_CACHE[cache_key] = res
            _SEED_CHECK_CACHE.move_to_end(cache_key)
            _evict(_SEED_CHECK_CACHE, _SEED_CACHE_MAX)
        return res
    except Exception:
        return False


def reset_all() -> None:
    """清空全部限速状态 (测试隔离 / 运维手动解锁用)。"""
    with _MUTEX:
        _FAIL_STORE.clear()
        _IP_FAIL_STORE.clear()
        _REG_STORE.clear()
        _SEED_CHECK_CACHE.clear()