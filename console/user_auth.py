# -*- coding: utf-8 -*-
"""SaaS 多租户会员等级与用户鉴权系统 (console/user_auth.py)。

功能模块:
---------
1. 用户持久化存储 (SQLite `console/data/console.db` 中的 `users` 表);
2. 工业级加盐哈希密码存储 (PBKDF2-HMAC-SHA256, 600,000 轮迭代, 防彩虹表与时序侧信道);
3. 安全无状态签名 Token (HMAC-SHA256), 兼容系统管理员 console.token 直通;
   载荷含 token_epoch: 改密码 / 禁用用户即整体撤销存量令牌 (P2-5);
4. 初始管理员自动播种 (admin / admin123456);
5. 租户角色体系 (admin / user) 与状态管控 (active / disabled);
6. 完整的四级 SaaS 会员等级管理制度 (VIP0 体验 / VIP1 创作者 / VIP2 专业 / VIP3 旗舰);
7. 每日配额自动日切重置、配额消耗扣减、账号绑定数量上限控制与会员到期优雅降级。
"""
from __future__ import annotations

import datetime
import hashlib
import hmac
import logging
import os
import secrets
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .cryptobox import secure_file_permissions

logger = logging.getLogger("console.user_auth")

DB_PATH = Path(__file__).resolve().parent / "data" / "console.db"
_DB_LOCK = threading.RLock()

# 默认签名密钥来源
_SECRET_KEY: Optional[bytes] = None

# ---------------------------------------------------------------- 会员等级标准配置
VIP_TIERS: Dict[int, Dict[str, Any]] = {
    0: {
        "tier": 0,
        "name": "免费体验版 (VIP0)",
        "badge": "VIP0 体验",
        "daily_quota": 20,
        "max_accounts": 1,
        "max_concurrency": 1,
        "limits": {
            "batch_scrape": False,
            "batch_max_items": 0,
            "export_csv": False,
            "live_monitor": False,
            "live_record": False,
            "record_max_minutes": 0,
            "im_bot": False,
            "ai_copywriting": True,
        },
        "features": ["base_parse", "ai_copywriting"],
        "desc": "新注册体验账号，支持单条视频/图文基础解析，每日 20 次额度，不可批量采集与导出",
    },
    1: {
        "tier": 1,
        "name": "创作者会员 (VIP1)",
        "badge": "VIP1 创作者",
        "daily_quota": 200,
        "max_accounts": 5,
        "max_concurrency": 3,
        "features": ["base_parse", "batch_scrape", "export_csv", "live_danmaku", "live_monitor", "ai_copywriting"],
        "limits": {
            "batch_scrape": True,
            "batch_max_items": 50,
            "export_csv": True,
            "live_monitor": True,
            "live_record": False,
            "record_max_minutes": 0,
            "im_bot": False,
            "ai_copywriting": True,
        },
        "desc": "自媒体创作者日常运营，解锁主页作品批量采集(50条/次)、CSV/Excel导出与直播间实时弹幕抓取",
    },
    2: {
        "tier": 2,
        "name": "专业机构工作室版 (VIP2)",
        "badge": "VIP2 专业",
        "daily_quota": 1000,
        "max_accounts": 20,
        "max_concurrency": 8,
        "features": ["base_parse", "batch_scrape", "export_csv", "live_danmaku", "live_monitor", "live_record", "im_bot", "ai_copywriting"],
        "limits": {
            "batch_scrape": True,
            "batch_max_items": 500,
            "export_csv": True,
            "live_monitor": True,
            "live_record": True,
            "record_max_minutes": 120,
            "im_bot": True,
            "ai_copywriting": True,
        },
        "desc": "MCN 机构与矩阵工作室，解锁大批量采集、120分钟直播长时间录像、智能私信机器人与 AI 爆款文案生成",
    },
    3: {
        "tier": 3,
        "name": "企业旗舰独享版 (VIP3)",
        "badge": "VIP3 旗舰",
        "daily_quota": 10000,
        "max_accounts": 100,
        "max_concurrency": 20,
        "features": ["*"],
        "limits": {
            "batch_scrape": True,
            "batch_max_items": 2000,
            "export_csv": True,
            "live_monitor": True,
            "live_record": True,
            "record_max_minutes": 720,
            "im_bot": True,
            "ai_copywriting": True,
            "priority_queue": True,
        },
        "desc": "企业级自媒体独享矩阵，超高每日配额(10000次/天)、百号同时托管与全特权优先通道",
    },
    99: {
        "tier": 99,
        "name": "系统最高管理员",
        "badge": "👑 管理员",
        "daily_quota": -1,  # -1 表示无限制
        "max_accounts": 999,
        "max_concurrency": 999,
        "features": ["*"],
        "limits": {
            "batch_scrape": True,
            "batch_max_items": 99999,
            "export_csv": True,
            "live_monitor": True,
            "live_record": True,
            "record_max_minutes": 99999,
            "im_bot": True,
            "ai_copywriting": True,
            "priority_queue": True,
        },
        "desc": "拥有系统最高权限与无限制资源额度",
    },
}


def _get_secret_key() -> bytes:
    """获取 Token 签名密钥。

    优先级:
      1. ``console/data/console.token`` (由部署生成, 运维持有)
      2. ``console/data/saas_secret.key`` (缺失时随机生成并持久化)

    ⚠ **不再有静态回落常量**。旧实现在两者都缺失时用
    ``sha256(b"saas_douyin_console_static_secret_salt_2026")`` ——
    那是个**写在源码里的公开常量**, 任何拿到代码的人都能伪造
    任意租户的 ``saas.*`` 令牌。多租户形态下这是致命的。

    现在两者都拿不到时: 尝试生成随机密钥并落盘; 连落盘都失败
    (只读文件系统 / 权限不足) 就**抛异常拒绝启动** —— 宁可服务
    起不来, 也不能用一个可预测的密钥给所有租户签发令牌。
    """
    global _SECRET_KEY
    if _SECRET_KEY is not None:
        return _SECRET_KEY
    data_dir = Path(__file__).resolve().parent / "data"
    tok_file = data_dir / "console.token"
    if tok_file.is_file():
        try:
            content = tok_file.read_text(encoding="utf-8").strip()
            if content:
                _SECRET_KEY = hashlib.sha256(
                    ("saas_auth_salt:" + content).encode("utf-8")).digest()
                return _SECRET_KEY
        except Exception:
            pass
    # 随机密钥: 持久化到独立文件, 权限 0600
    secret_file = data_dir / "saas_secret.key"
    try:
        if secret_file.is_file():
            content = secret_file.read_text(encoding="utf-8").strip()
            if content:
                _SECRET_KEY = bytes.fromhex(content)
                return _SECRET_KEY
    except Exception:
        pass
    _SECRET_KEY = secrets.token_bytes(32)
    try:
        data_dir.mkdir(parents=True, exist_ok=True)
        # 先写临时文件再原子改名, 避免并发启动时读到半个密钥
        tmp = secret_file.with_suffix(".key.tmp")
        tmp.write_text(_SECRET_KEY.hex(), encoding="utf-8")
        try:
            os.chmod(tmp, 0o600)
        except Exception:
            pass                    # Windows 上 chmod 语义有限, 忽略
        os.replace(str(tmp), str(secret_file))
        # HD-05: 跨平台凭证文件权限加固 (Windows NTFS DACL 阻断继承)
        secure_file_permissions(secret_file)
    except Exception as exc:
        raise RuntimeError(
            "无法持久化 SaaS Token 签名密钥 (%s); "
            "拒绝使用可预测的静态密钥启动。请检查 %s 的写入权限, "
            "或手动创建 console/data/console.token。" % (exc, data_dir)
        ) from exc
    return _SECRET_KEY


def _get_conn() -> sqlite3.Connection:
    """获取 SQLite 连接并配置 WAL 模式。"""
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH), timeout=10.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    return conn


def _migrate_users_schema(conn: sqlite3.Connection) -> None:
    """平滑升级 users 表字段 (添加会员与配额管理字段)。"""
    cur = conn.execute("PRAGMA table_info(users);")
    existing_cols = {row["name"] for row in cur.fetchall()}

    columns_to_add = [
        ("vip_level", "INTEGER NOT NULL DEFAULT 0"),
        ("vip_expire_at", "REAL DEFAULT NULL"),
        ("quota_daily_limit", "INTEGER NOT NULL DEFAULT 20"),
        ("quota_daily_used", "INTEGER NOT NULL DEFAULT 0"),
        ("quota_reset_date", "TEXT NOT NULL DEFAULT ''"),
        ("max_accounts", "INTEGER NOT NULL DEFAULT 1"),
        # P2-5 (2026-11-06): token 撤销纪元。改密码 / 禁用用户时 +1,
        # 签名载荷纳入 epoch —— 旧令牌的 epoch 落后于库内值即失效。
        ("token_epoch", "INTEGER NOT NULL DEFAULT 0"),
    ]

    for col_name, col_def in columns_to_add:
        if col_name not in existing_cols:
            try:
                conn.execute(f"ALTER TABLE users ADD COLUMN {col_name} {col_def};")
                logger.info("[user_auth] users 表已扩展字段: %s", col_name)
            except Exception as e:
                logger.warning("[user_auth] 扩展字段 %s 异常: %s", col_name, e)


def init_user_db() -> None:
    """初始化 users 表、升级会员体系字段并播种默认管理员。"""
    with _DB_LOCK:
        conn = _get_conn()
        try:
            with conn:
                conn.execute("""
                    CREATE TABLE IF NOT EXISTS users (
                        id                 TEXT PRIMARY KEY,
                        username           TEXT UNIQUE NOT NULL COLLATE NOCASE,
                        password_hash      TEXT NOT NULL,
                        role               TEXT NOT NULL DEFAULT 'user',
                        status             TEXT NOT NULL DEFAULT 'active',
                        note               TEXT DEFAULT '',
                        created_at         REAL NOT NULL,
                        last_login_at      REAL,
                        vip_level          INTEGER NOT NULL DEFAULT 0,
                        vip_expire_at      REAL DEFAULT NULL,
                        quota_daily_limit  INTEGER NOT NULL DEFAULT 20,
                        quota_daily_used   INTEGER NOT NULL DEFAULT 0,
                        quota_reset_date   TEXT NOT NULL DEFAULT '',
                        max_accounts       INTEGER NOT NULL DEFAULT 1,
                        token_epoch        INTEGER NOT NULL DEFAULT 0
                    );
                """)
                conn.execute("CREATE INDEX IF NOT EXISTS ix_users_username ON users(username);")

                # 字段平滑热迁移
                _migrate_users_schema(conn)

                # 检查是否存在用户, 无用户时播种系统管理员 admin
                cur = conn.execute("SELECT COUNT(*) as cnt FROM users;")
                row = cur.fetchone()
                if not row or row["cnt"] == 0:
                    now = time.time()
                    env_pwd = os.environ.get("DY_ADMIN_PASSWORD", "").strip()
                    if len(env_pwd) >= 8:
                        init_pwd = env_pwd
                        pwd_source = "DY_ADMIN_PASSWORD"
                    else:
                        if env_pwd:
                            logger.warning(
                                "[user_auth] DY_ADMIN_PASSWORD 长度不足 8 位 (%d)，已忽略并回退默认口令！",
                                len(env_pwd),
                            )
                        init_pwd = "admin123456"
                        pwd_source = "default"
                        logger.warning(
                            "[user_auth] !! 安全警告: 系统管理员 admin 使用了默认初始密码 "
                            "(未设置 >=8 位 DY_ADMIN_PASSWORD 环境变量)，请立即登录并修改密码 !!"
                        )
                    conn.execute("""
                        INSERT OR IGNORE INTO users (
                            id, username, password_hash, role, status, note, created_at,
                            vip_level, vip_expire_at, quota_daily_limit, quota_daily_used, max_accounts
                        ) VALUES ('admin', 'admin', ?, 'admin', 'active', '系统管理员 (默认)', ?, 99, NULL, -1, 0, 999)
                    """, (hash_password(init_pwd), now))
                    logger.info("[user_auth] 已初始化系统管理员: admin (口令来源: %s)", pwd_source)
                else:
                    # 确保 admin 用户始终拥有最高管理员等级 vip_level=99
                    conn.execute("""
                        UPDATE users SET vip_level = 99, quota_daily_limit = -1, max_accounts = 999
                        WHERE (role = 'admin' OR id = 'admin' OR username = 'admin') AND vip_level < 99
                    """)
        finally:
            conn.close()


# ---------------------------------------------------------------- 防篡改印章 (Capability Seal)
def generate_capability_seal(user: Dict[str, Any]) -> str:
    """服务端使用私钥签发的防篡改功能印章 (HMAC-SHA256)。
    
    即便攻击者在客户端或通过中间人篡改了 response JSON 中的 vip_level/role，
    印章也无法伪造。
    """
    secret = _get_secret_key()
    uid = str(user.get("id") or "")
    role = str(user.get("role") or "user")
    v_lvl = str(user.get("vip_level") or 0)
    max_acc = str(user.get("max_accounts") or 1)
    exp = str(user.get("vip_expire_at") or "")
    raw = f"cap_seal:{uid}:{role}:{v_lvl}:{max_acc}:{exp}".encode("utf-8")
    return hmac.new(secret, raw, hashlib.sha256).hexdigest()


def verify_capability_seal(user: Dict[str, Any], seal: str) -> bool:
    """校验防篡改印章。"""
    expected = generate_capability_seal(user)
    return hmac.compare_digest(expected, seal or "")


# ---------------------------------------------------------------- 密码哈希
# P2-6 (2026-11-06): OWASP 2024 对 PBKDF2-HMAC-SHA256 的建议迭代数为
# 600,000。verify 按哈希字段值取轮数, 新哈希写 600k, 旧 100k 哈希自然
# 兼容 —— 登录成功时若发现旧轮数会静默重哈希 (渐进升级)。
PBKDF2_ITERATIONS = 600_000


def hash_password(password: str) -> str:
    """PBKDF2-HMAC-SHA256 加盐哈希。"""
    salt = secrets.token_hex(16)
    kdf = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt.encode("utf-8"),
        PBKDF2_ITERATIONS)
    return f"pbkdf2:sha256:{PBKDF2_ITERATIONS}:{salt}:{kdf.hex()}"


def verify_password(password: str, hashed: str) -> bool:
    """常量时间校验密码。"""
    try:
        parts = hashed.split(":")
        if len(parts) != 5 or parts[0] != "pbkdf2" or parts[1] != "sha256":
            return False
        iterations = int(parts[2])
        salt = parts[3].encode("utf-8")
        expected_hex = parts[4]
        calc = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
        return hmac.compare_digest(calc.hex(), expected_hex)
    except Exception as e:
        logger.error("[user_auth] 密码校验异常: %s", e)
        return False


# ---------------------------------------------------------------- Token 生成与验证
def _get_token_epoch(conn: sqlite3.Connection, user_id: str) -> int:
    """读取用户当前 token 撤销纪元 (轻量查询, 不触发 VIP 状态刷新)。

    列尚不存在 (极端时序: 迁移未跑完) 时按 0 处理 —— 与旧格式令牌的
    隐含 epoch 一致, 保持兼容。
    """
    try:
        row = conn.execute(
            "SELECT token_epoch FROM users WHERE id = ?", (user_id,)).fetchone()
        return int(row["token_epoch"] or 0) if row else 0
    except sqlite3.OperationalError:
        return 0


def _bump_token_epoch(user_id: str) -> None:
    """撤销纪元 +1: 使该用户全部存量签名令牌立即失效 (P2-5)。

    触发点: 改密码 (update_user_password) 与禁用用户
    (update_user_profile status="disabled")。写失败仅记日志不抛 ——
    撤销是纵深防御, 不应阻断主流程。
    """
    with _DB_LOCK:
        conn = _get_conn()
        try:
            with conn:
                conn.execute(
                    "UPDATE users SET token_epoch = token_epoch + 1 WHERE id = ?",
                    (user_id,))
                logger.info("[user_auth] 用户 %s 的 token 撤销纪元已 +1, 存量令牌全部失效",
                            user_id)
        except Exception as e:
            logger.error("[user_auth] 递增 token_epoch 失败 (%s): %s", user_id, e)
        finally:
            conn.close()


def create_user_token(user_id: str, expire_days: int = 14) -> str:
    """生成带签名的安全 Session Token。

    格式: saas.<user_id>.<expires_epoch>.<token_epoch>.<hmac_signature>
    (P2-5: 签名载荷纳入撤销纪元, 改密码/禁用后旧令牌整体失效)。
    """
    expires_at = int(time.time() + expire_days * 86400)
    with _DB_LOCK:
        conn = _get_conn()
        try:
            epoch = _get_token_epoch(conn, user_id)
        finally:
            conn.close()
    payload = f"{user_id}:{expires_at}:{epoch}"
    sig = hmac.new(_get_secret_key(), payload.encode("utf-8"), hashlib.sha256).hexdigest()[:32]
    return f"saas.{user_id}.{expires_at}.{epoch}.{sig}"


def verify_user_token(token: str) -> Optional[Dict[str, Any]]:
    """验证 Token 签名和有效期, 并返回用户信息。

    兼容两种格式 (P2-5):
      * 旧格式 4 段 ``saas.<uid>.<exp>.<sig>``: 载荷无 epoch, 视为 0 ——
        存量令牌在用户从未改密码/禁用时继续有效, 不批量失效;
      * 新格式 5 段 ``saas.<uid>.<exp>.<epoch>.<sig>``: epoch 必须**等于**
        库内当前值, 落后即已被撤销。
    """
    if not token or not token.startswith("saas."):
        return None
    parts = token.split(".")
    if len(parts) not in (4, 5):
        return None
    _, user_id, exp_str, sig = parts[0], parts[1], parts[2], parts[-1]
    try:
        expires_at = int(exp_str)
    except ValueError:
        return None
    if time.time() > expires_at:
        return None

    # 旧格式 (4 段) 无 epoch 字段, 视为 0; 新格式 (5 段) 取 parts[3]
    if len(parts) == 5:
        try:
            token_epoch = int(parts[3])
        except ValueError:
            return None
        payload = f"{user_id}:{expires_at}:{token_epoch}"
    else:
        token_epoch = 0
        payload = f"{user_id}:{expires_at}"

    expected_sig = hmac.new(
        _get_secret_key(),
        payload.encode("utf-8"),
        hashlib.sha256
    ).hexdigest()[:32]

    if not hmac.compare_digest(sig, expected_sig):
        return None

    # 从数据库获取活跃用户 (含当前撤销纪元)
    user = get_user_by_id(user_id)
    if not user or user.get("status") != "active":
        return None
    # epoch 不一致 = 已被改密码/禁用撤销 (旧格式隐含 0, 库内已 >0 即失效)
    if token_epoch != int(user.get("token_epoch") or 0):
        return None

    return user


# ---------------------------------------------------------------- 会员等级与配额核心管控逻辑
def _today_str() -> str:
    """获取今日自然日标识 (YYYY-MM-DD)。"""
    return datetime.datetime.now().strftime("%Y-%m-%d")


def refresh_user_vip_state(u: Dict[str, Any]) -> Dict[str, Any]:
    """计算会员到期、日切配额重置，并同步持久化回数据库。"""
    now = time.time()
    today = _today_str()
    user_id = u["id"]
    role = u.get("role", "user")

    need_update = False
    updates = []
    params = []

    # 1. 管理员强制享有 VIP99 与无限配额
    if role == "admin" and u.get("vip_level", 0) != 99:
        u["vip_level"] = 99
        u["quota_daily_limit"] = -1
        u["max_accounts"] = 999
        need_update = True
        updates.extend(["vip_level = 99", "quota_daily_limit = -1", "max_accounts = 999"])

    # 2. 会员到期判定 (针对非管理员普通用户)
    vip_level = u.get("vip_level", 0)
    expire_at = u.get("vip_expire_at")
    is_expired = False
    if role != "admin" and vip_level > 0 and expire_at is not None:
        if now > expire_at:
            is_expired = True
            vip_level = 0
            base_cfg = VIP_TIERS[0]
            u["vip_level"] = 0
            u["vip_expire_at"] = None
            u["quota_daily_limit"] = base_cfg["daily_quota"]
            u["max_accounts"] = base_cfg["max_accounts"]
            need_update = True
            updates.extend([
                "vip_level = 0",
                "vip_expire_at = NULL",
                "quota_daily_limit = ?",
                "max_accounts = ?"
            ])
            params.extend([base_cfg["daily_quota"], base_cfg["max_accounts"]])
            logger.info("[user_auth] 用户 %s 的 VIP 已到期, 自动降级为 VIP0 体验版", u["username"])

    # 3. 日切配额重置 (每日 00:00 自动将已用额度归零)
    last_reset_date = u.get("quota_reset_date") or ""
    if last_reset_date != today:
        u["quota_daily_used"] = 0
        u["quota_reset_date"] = today
        need_update = True
        updates.extend(["quota_daily_used = 0", "quota_reset_date = ?"])
        params.append(today)

    # 4. 会员等级基准配额自动对齐 (确保升级后的用户配额与账号上限至少具备该会员等级标准基线)
    tier_info = VIP_TIERS.get(vip_level, VIP_TIERS[0])
    tier_min_accounts = tier_info.get("max_accounts", 1)
    if u.get("max_accounts", 1) < tier_min_accounts:
        u["max_accounts"] = tier_min_accounts
        need_update = True
        updates.append("max_accounts = ?")
        params.append(tier_min_accounts)

    tier_min_quota = tier_info.get("daily_quota", 20)
    if tier_min_quota == -1:
        if u.get("quota_daily_limit") != -1:
            u["quota_daily_limit"] = -1
            need_update = True
            updates.append("quota_daily_limit = -1")
    elif u.get("quota_daily_limit", 20) < tier_min_quota:
        u["quota_daily_limit"] = tier_min_quota
        need_update = True
        updates.append("quota_daily_limit = ?")
        params.append(tier_min_quota)

    if need_update:
        params.append(user_id)
        with _DB_LOCK:
            conn = _get_conn()
            try:
                with conn:
                    conn.execute(f"UPDATE users SET {', '.join(updates)} WHERE id = ?", tuple(params))
            except Exception as e:
                logger.error("[user_auth] 更新用户会员状态异常: %s", e)
            finally:
                conn.close()

    # 组装完整的 VIP 属性
    tier_info = VIP_TIERS.get(vip_level, VIP_TIERS[0])
    u["vip_name"] = tier_info["name"]
    u["vip_badge"] = tier_info["badge"]
    u["max_concurrency"] = tier_info["max_concurrency"]
    u["features"] = tier_info["features"]

    # 剩余有效天数计算
    if u.get("vip_expire_at"):
        secs_left = u["vip_expire_at"] - now
        u["days_left"] = max(0, int(secs_left // 86400))
    else:
        u["days_left"] = None  # 永久有效

    # 剩余额度计算
    limit = u.get("quota_daily_limit", 20)
    used = u.get("quota_daily_used", 0)
    u["quota_remaining"] = -1 if limit == -1 else max(0, limit - used)

    # 签发防篡改印章
    u["cap_seal"] = generate_capability_seal(u)

    return u


def get_user_vip_profile(user_id: str) -> Optional[Dict[str, Any]]:
    """获取指定用户的 VIP 权益与配额视图。"""
    u = get_user_by_id(user_id)
    if not u:
        return None
    return {
        "user_id": u["id"],
        "username": u["username"],
        "role": u["role"],
        "vip_level": u["vip_level"],
        "vip_name": u["vip_name"],
        "vip_badge": u["vip_badge"],
        "vip_expire_at": u["vip_expire_at"],
        "days_left": u["days_left"],
        "quota_daily_limit": u["quota_daily_limit"],
        "quota_daily_used": u["quota_daily_used"],
        "quota_remaining": u["quota_remaining"],
        "max_accounts": u["max_accounts"],
        "max_concurrency": u["max_concurrency"],
        "features": u["features"],
        "cap_seal": u.get("cap_seal") or generate_capability_seal(u),
        "all_tiers": VIP_TIERS,
    }


def consume_user_quota(user_id: str, amount: int = 1) -> Tuple[bool, str, int]:
    """原子扣减用户今日解析/采集配额。

    返回值: (是否成功扣减, 提示信息, 扣减后的剩余额度)
    """
    if amount <= 0:
        return True, "", -1

    with _DB_LOCK:
        conn = _get_conn()
        try:
            with conn:
                cur = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,))
                row = cur.fetchone()
                if not row:
                    return False, "用户不存在", 0
                u = refresh_user_vip_state(dict(row))

                # 管理员无限额度
                if u.get("role") == "admin" or u.get("quota_daily_limit") == -1:
                    conn.execute("UPDATE users SET quota_daily_used = quota_daily_used + ? WHERE id = ?", (amount, user_id))
                    return True, "管理员无限配额", -1

                limit = u.get("quota_daily_limit", 20)
                used = u.get("quota_daily_used", 0)

                if used + amount > limit:
                    msg = (
                        f"今日解析配额已用尽 (当前会员等级: {u.get('vip_badge')}, "
                        f"每日限额: {limit} 次, 今日已用: {used} 次)。"
                        "请升级会员等级以解锁更多额度，或明日零点自动重置后使用。"
                    )
                    return False, msg, max(0, limit - used)

                # 扣减配额
                conn.execute("UPDATE users SET quota_daily_used = quota_daily_used + ? WHERE id = ?", (amount, user_id))
                remaining = limit - (used + amount)
                return True, "扣减成功", remaining
        except Exception as e:
            logger.error("[user_auth] 扣减配额异常: %s", e)
            return False, f"系统扣减额度异常: {e}", 0
        finally:
            conn.close()


def check_account_binding_limit(user_id: str, current_count: int) -> Tuple[bool, str]:
    """核验租户名下已绑定账号数是否超出当前会员等级配额。"""
    u = get_user_by_id(user_id)
    if not u:
        return False, "用户不存在"
    if u.get("role") == "admin":
        return True, ""

    max_allowed = u.get("max_accounts", 1)
    if current_count >= max_allowed:
        msg = (
            f"已达当前会员等级允许绑定的账号上限 (当前绑定: {current_count} 个 / 最大允许: {max_allowed} 个, "
            f"会员等级: {u.get('vip_badge')})。请删除闲置账号或升级至更高级别会员。"
        )
        return False, msg
    return True, ""


def check_user_feature(user_id: str, feature: str, **kwargs) -> Tuple[bool, str, Dict[str, Any]]:
    """
    检查指定用户的 VIP 等级是否具备某项特定功能的调用权限。
    若会员已过期，自动平滑降级为 VIP0。

    返回: (allowed: bool, reason: str, limits: dict)

    支持 feature 标识:
      - 'base_parse': 基础视频/图文去水印解析 (VIP0+)
      - 'batch_scrape': 主页作品批量采集 (VIP1+ 限制 50条/次, VIP2+ 大批量采集)
      - 'export_csv': 数据导出 CSV/Excel (VIP1+)
      - 'live_monitor': 直播间监控与实时弹幕抓取 (VIP1+)
      - 'live_record': 直播流长时间录像 (VIP2+ 限制 120分钟, VIP3+)
      - 'im_bot': 智能私信机器人与自动互动 (VIP2+)
      - 'ai_copywriting': AI 爆款文案生成与智能评论 (VIP2+)
    """
    u = get_user_by_id(user_id)
    if not u:
        return False, "用户不存在或未登录", {}

    if u.get("role") == "admin":
        return True, "", VIP_TIERS[99]["limits"]

    vip_level = int(u.get("vip_level") or 0)
    vip_expire_at = u.get("vip_expire_at")
    now = time.time()

    # 会员过期平滑降级
    if vip_level > 0 and vip_expire_at is not None and now > float(vip_expire_at):
        with _DB_LOCK:
            conn = _get_conn()
            try:
                with conn:
                    conn.execute("""
                        UPDATE users 
                        SET vip_level = 0, quota_daily_limit = 20, max_accounts = 1, vip_expire_at = NULL
                        WHERE id = ?;
                    """, (user_id,))
            except Exception as e:
                logger.error("[user_auth] 会员到期降级失败: %s", e)
            finally:
                conn.close()
        vip_level = 0

    tier_cfg = VIP_TIERS.get(vip_level, VIP_TIERS[0])
    features = tier_cfg.get("features", [])
    limits = tier_cfg.get("limits", {})

    # 管理员或企业版全部通配放行
    if "*" in features:
        return True, "", limits

    # 1. 基础解析 (VIP0+)
    if feature == "base_parse":
        return True, "", limits

    # 2. 主页作品批量采集 (VIP1+ 限制 50 条/次)
    if feature == "batch_scrape":
        if "batch_scrape" not in features:
            return False, "主页作品批量采集为 VIP1 创作者会员专属特权，当前免费体验版不可使用。请升级会员！", limits
        req_count = int(kwargs.get("count") or 0)
        batch_max = int(limits.get("batch_max_items") or 50)
        if req_count > batch_max:
            return False, f"您当前会员等级单次批量采集上限为 {batch_max} 条（本次请求采集: {req_count} 条）。升级至 VIP2 可解锁更大批量！", limits
        return True, "", limits

    # 3. 数据导出 CSV/Excel (VIP1+)
    if feature == "export_csv":
        if "export_csv" not in features:
            return False, "数据导出 CSV/Excel 为 VIP1 创作者会员专属特权，当前免费体验版不可使用。请升级会员！", limits
        return True, "", limits

    # 4. 直播监控与实时弹幕抓取 (VIP1+)
    if feature in ("live_monitor", "live_danmaku"):
        if "live_danmaku" not in features and "live_monitor" not in features:
            return False, "直播监控与实时弹幕抓取为 VIP1 创作者会员专属特权，当前免费体验版不可使用。请升级会员！", limits
        return True, "", limits

    # 5. 直播流长时间录像 (VIP2+ 限制 120 分钟)
    if feature == "live_record":
        if "live_record" not in features:
            return False, "直播流录像为 VIP2 专业机构工作室及以上会员专属特权，当前等级不可使用。请升级会员！", limits
        req_min = float(kwargs.get("duration_minutes") or 0)
        rec_max = float(limits.get("record_max_minutes") or 120)
        if req_min > rec_max:
            return False, f"您当前会员等级单次录像最长支持 {int(rec_max)} 分钟（本次请求: {int(req_min)} 分钟）。企业旗舰版支持更长时间！", limits
        return True, "", limits

    # 6. 智能私信机器人与自动互动 (VIP2+)
    if feature == "im_bot":
        if "im_bot" not in features:
            return False, "智能私信机器人与自动互动为 VIP2 专业机构工作室及以上会员专属特权，当前等级不可使用。请升级会员！", limits
        return True, "", limits

    # 7. AI 爆款文案生成与智能评论 (只要登录即可使用 DeepSeek 反代模型)
    if feature == "ai_copywriting":
        return True, "", limits

    return False, f"功能 [{feature}] 暂未对您当前的会员等级开放", limits


# ---------------------------------------------------------------- 用户 CRUD
def get_user_by_id(user_id: str) -> Optional[Dict[str, Any]]:
    """按 ID 查询用户并自动计算 VIP 状态。"""
    with _DB_LOCK:
        conn = _get_conn()
        try:
            cur = conn.execute(
                """SELECT id, username, role, status, note, created_at, last_login_at,
                          vip_level, vip_expire_at, quota_daily_limit, quota_daily_used, quota_reset_date, max_accounts, token_epoch
                   FROM users WHERE id = ?""",
                (user_id,)
            )
            row = cur.fetchone()
            if not row:
                return None
            return refresh_user_vip_state(dict(row))
        finally:
            conn.close()


def get_user_by_username(username: str, include_password: bool = False) -> Optional[Dict[str, Any]]:
    """按用户名查询用户。"""
    with _DB_LOCK:
        conn = _get_conn()
        try:
            fields = """id, username, role, status, note, created_at, last_login_at,
                        vip_level, vip_expire_at, quota_daily_limit, quota_daily_used, quota_reset_date, max_accounts, token_epoch"""
            if include_password:
                fields += ", password_hash"
            cur = conn.execute(f"SELECT {fields} FROM users WHERE username = ? COLLATE NOCASE", (username.strip(),))
            row = cur.fetchone()
            if not row:
                return None
            u = dict(row)
            pwd = u.pop("password_hash", None)
            u = refresh_user_vip_state(u)
            if include_password and pwd is not None:
                u["password_hash"] = pwd
            return u
        finally:
            conn.close()


def list_users() -> List[Dict[str, Any]]:
    """管理员列出所有用户及其会员状态。"""
    with _DB_LOCK:
        conn = _get_conn()
        try:
            cur = conn.execute(
                """SELECT id, username, role, status, note, created_at, last_login_at,
                          vip_level, vip_expire_at, quota_daily_limit, quota_daily_used, quota_reset_date, max_accounts, token_epoch
                   FROM users ORDER BY created_at ASC"""
            )
            raw_users = [dict(r) for r in cur.fetchall()]
            return [refresh_user_vip_state(u) for u in raw_users]
        finally:
            conn.close()


def create_user(
    username: str,
    password: str,
    role: str = "user",
    note: str = "",
    vip_level: int = 0,
    vip_days: Optional[int] = None,
) -> Dict[str, Any]:
    """创建新用户 (默认赋予初始会员等级与对应配额)。"""
    username = username.strip()
    if not username or len(username) < 3:
        raise ValueError("用户名至少需要 3 个字符")
    if not password or len(password) < 6:
        raise ValueError("密码至少需要 6 个字符")
    if role not in ("admin", "user"):
        role = "user"

    # 根据等级赋予默认配额
    if role == "admin":
        vip_level = 99
        tier_cfg = VIP_TIERS[99]
        expire_at = None
    else:
        tier_cfg = VIP_TIERS.get(vip_level, VIP_TIERS[0])
        now = time.time()
        expire_at = now + (vip_days * 86400) if (vip_days and vip_days > 0) else None

    with _DB_LOCK:
        conn = _get_conn()
        try:
            with conn:
                existing = conn.execute("SELECT id FROM users WHERE username = ? COLLATE NOCASE", (username,)).fetchone()
                if existing:
                    raise ValueError(f"用户名 '{username}' 已存在")
                user_id = "u_" + secrets.token_hex(6)
                pwd_hash = hash_password(password)
                now = time.time()
                today = _today_str()
                conn.execute("""
                    INSERT INTO users (
                        id, username, password_hash, role, status, note, created_at,
                        vip_level, vip_expire_at, quota_daily_limit, quota_daily_used, quota_reset_date, max_accounts
                    ) VALUES (?, ?, ?, ?, 'active', ?, ?, ?, ?, ?, 0, ?, ?)
                """, (
                    user_id, username, pwd_hash, role, note, now,
                    vip_level, expire_at, tier_cfg["daily_quota"], today, tier_cfg["max_accounts"]
                ))
        finally:
            conn.close()
    return get_user_by_id(user_id) or {}


def authenticate_user(username: str, password: str) -> Optional[Dict[str, Any]]:
    """验证用户登录, 成功则返回用户基础信息并更新 last_login_at。"""
    u = get_user_by_username(username, include_password=True)
    if not u:
        return None
    if u.get("status") != "active":
        return None
    if not verify_password(password, u.get("password_hash") or ""):
        return None

    # P2-6: 渐进升级 —— 登录成功时发现旧轮数哈希 (如 100k) 则静默重哈希
    # 到当前 PBKDF2_ITERATIONS。verify 按字段值取轮数, 升级对用户透明;
    # 一次成功登录最多触发一次重哈希, 之后字段值已等于当前轮数。
    try:
        stored_iters = int((u.get("password_hash") or "").split(":")[2])
    except (IndexError, ValueError):
        stored_iters = PBKDF2_ITERATIONS
    if stored_iters < PBKDF2_ITERATIONS:
        with _DB_LOCK:
            conn = _get_conn()
            try:
                with conn:
                    conn.execute(
                        "UPDATE users SET password_hash = ? WHERE id = ?",
                        (hash_password(password), u["id"]))
                logger.info("[user_auth] 用户 %s 的密码哈希已从 %d 轮静默升级到 %d 轮",
                            u["username"], stored_iters, PBKDF2_ITERATIONS)
            except Exception as e:
                logger.warning("[user_auth] 密码哈希升级失败 (%s): %s", u["id"], e)
            finally:
                conn.close()

    # 更新最近登录时间
    with _DB_LOCK:
        conn = _get_conn()
        try:
            with conn:
                conn.execute("UPDATE users SET last_login_at = ? WHERE id = ?", (time.time(), u["id"]))
        except Exception:
            pass
        finally:
            conn.close()

    u.pop("password_hash", None)
    return u


def update_user_password(user_id: str, new_password: str) -> bool:
    """修改指定用户密码。

    P2-5: 成功后撤销纪元 +1 —— 该用户全部存量签名令牌立即失效,
    改密码后旧 token 不再可用 (需重新登录)。
    """
    if not new_password or len(new_password) < 6:
        raise ValueError("新密码至少需要 6 个字符")
    pwd_hash = hash_password(new_password)
    with _DB_LOCK:
        conn = _get_conn()
        try:
            with conn:
                cur = conn.execute("UPDATE users SET password_hash = ? WHERE id = ?", (pwd_hash, user_id))
                ok = cur.rowcount > 0
        finally:
            conn.close()
    if ok:
        _bump_token_epoch(user_id)
    return ok


def update_user_profile(
    user_id: str,
    role: Optional[str] = None,
    status: Optional[str] = None,
    note: Optional[str] = None
) -> Optional[Dict[str, Any]]:
    """管理员更新用户信息 (角色/启禁用状态/备注)。

    P2-5: 禁用用户 (status="disabled") 时撤销纪元 +1, 使其全部存量
    令牌立即失效 —— 否则被禁用账号手里的 14 天令牌仍可通过校验
    (校验里的 status 检查依赖每次查库, 但降级场景下 epoch 兜底更稳)。
    """
    disabled_now = False
    demoted_now = False
    with _DB_LOCK:
        conn = _get_conn()
        try:
            with conn:
                user = get_user_by_id(user_id)
                if not user:
                    return None
                # 禁止禁用/降级唯一的 admin
                if (user["username"] == "admin" or user.get("id") == "admin") and (status == "disabled" or (role and role != "admin")):
                    raise ValueError("不能禁用或降级系统主管理员")

                updates = []
                params = []
                if role in ("admin", "user"):
                    updates.append("role = ?")
                    params.append(role)
                    if role == "admin":
                        updates.extend(["vip_level = 99", "quota_daily_limit = -1", "max_accounts = 999"])
                    elif role == "user" and (user.get("role") == "admin" or int(user.get("vip_level") or 0) == 99):
                        demoted_now = True
                        tier0 = VIP_TIERS[0]
                        updates.extend([
                            "vip_level = 0",
                            "vip_expire_at = NULL",
                            "quota_daily_limit = ?",
                            "max_accounts = ?",
                        ])
                        params.extend([tier0["daily_quota"], tier0["max_accounts"]])
                if status in ("active", "disabled"):
                    updates.append("status = ?")
                    params.append(status)
                    disabled_now = (status == "disabled" and user.get("status") != "disabled")
                if note is not None:
                    updates.append("note = ?")
                    params.append(note)

                if updates:
                    params.append(user_id)
                    conn.execute(f"UPDATE users SET {', '.join(updates)} WHERE id = ?", tuple(params))
        finally:
            conn.close()
    if disabled_now or demoted_now:
        _bump_token_epoch(user_id)
    return get_user_by_id(user_id)


def admin_update_user_vip(
    user_id: str,
    vip_level: int,
    duration_days: Optional[int] = None,
    expire_at: Optional[float] = None,
    custom_quota: Optional[int] = None,
    custom_max_accounts: Optional[int] = None,
    reset_today_quota: bool = False,
) -> Optional[Dict[str, Any]]:
    """管理员直接调整租户的 VIP 会员等级、有效期与配额上限。"""
    user = get_user_by_id(user_id)
    if not user:
        return None
    if (user["username"] == "admin" or user.get("id") == "admin") and vip_level != 99:
        raise ValueError("主管理员始终拥有最高管理员等级")

    if vip_level not in VIP_TIERS:
        vip_level = 0
    tier_cfg = VIP_TIERS[vip_level]

    now = time.time()
    final_expire: Optional[float] = None
    if expire_at is not None:
        final_expire = expire_at
    elif duration_days is not None:
        if duration_days <= 0:
            final_expire = None  # 永久有效
        else:
            final_expire = now + (duration_days * 86400)
    else:
        # 继承或重置
        if vip_level == 0:
            final_expire = None
        else:
            final_expire = user.get("vip_expire_at") or (now + 30 * 86400)

    daily_quota = custom_quota if (custom_quota is not None and custom_quota >= -1) else tier_cfg["daily_quota"]
    max_accounts = custom_max_accounts if (custom_max_accounts is not None and custom_max_accounts >= 1) else tier_cfg["max_accounts"]

    updates = [
        "vip_level = ?",
        "vip_expire_at = ?",
        "quota_daily_limit = ?",
        "max_accounts = ?",
    ]
    params: List[Any] = [vip_level, final_expire, daily_quota, max_accounts]

    if reset_today_quota:
        updates.append("quota_daily_used = 0")

    params.append(user_id)

    with _DB_LOCK:
        conn = _get_conn()
        try:
            with conn:
                conn.execute(f"UPDATE users SET {', '.join(updates)} WHERE id = ?", tuple(params))
        finally:
            conn.close()
    return get_user_by_id(user_id)


def reset_user_today_quota(user_id: str) -> bool:
    """仅重置指定用户今日已用配额为 0, 不改动 VIP 等级、有效期或自定义配额上限。"""
    today = _today_str()
    with _DB_LOCK:
        conn = _get_conn()
        try:
            with conn:
                cur = conn.execute(
                    "UPDATE users SET quota_daily_used = 0, quota_reset_date = ? WHERE id = ?",
                    (today, user_id),
                )
                return cur.rowcount > 0
        finally:
            conn.close()


def delete_user(user_id: str) -> bool:
    """删除用户 (禁止删除 admin)。"""
    user = get_user_by_id(user_id)
    if not user:
        return False
    if user["username"] == "admin" or user.get("id") == "admin":
        raise ValueError("禁止删除系统主管理员")

    with _DB_LOCK:
        conn = _get_conn()
        try:
            with conn:
                cur = conn.execute("DELETE FROM users WHERE id = ?", (user_id,))
                return cur.rowcount > 0
        finally:
            conn.close()


# 模块加载时自动建表、升级字段并播种
init_user_db()
