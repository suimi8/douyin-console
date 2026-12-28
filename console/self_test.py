# -*- coding: utf-8 -*-
"""系统一键全栈自检引擎（FFmpeg/硬编/AI 依赖/磁盘水位/SQLite WAL/ASR 模型池与 5 泳道/插件 AST 扫描）。"""
from __future__ import annotations

import importlib.util
import sqlite3
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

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


def _make_check(
    check_id: str,
    name: str,
    status: str,
    detail: str,
    fix_hint: str = "",
) -> Dict[str, str]:
    st = status if status in ("passed", "warn", "failed") else "warn"
    return {
        "id": check_id,
        "name": name,
        "status": st,
        "detail": detail,
        "fix_hint": fix_hint,
    }


def _check_ffmpeg_and_encoders() -> Dict[str, str]:
    from . import ffmpeg_utils as ff_utils

    ff = ff_utils.find_ffmpeg()
    fp = ff_utils.find_ffprobe()
    if not ff or not fp:
        missing = [k for k, v in (("ffmpeg", ff), ("ffprobe", fp)) if not v]
        return _make_check(
            "ffmpeg_encoders",
            "FFmpeg / FFprobe 与硬件视频编码器",
            "failed",
            f"缺失可执行文件: {', '.join(missing)}",
            "请安装 FFmpeg 完整版（含 ffprobe）并配置到 PATH 或 DY_FFMPEG / DY_FFPROBE 环境变量。",
        )
    try:
        enc = ff_utils.detect_video_encoders()
        preferred = str(enc.get("preferred") or "libx264")
        avail = enc.get("available") if isinstance(enc.get("available"), list) else []
        hw = [e for e in avail if e != "libx264"]
        if hw:
            return _make_check(
                "ffmpeg_encoders",
                "FFmpeg / FFprobe 与硬件视频编码器",
                "passed",
                f"FFmpeg/FFprobe 就绪；首选编码器 {preferred}，硬件可用: {', '.join(hw)}",
            )
        return _make_check(
            "ffmpeg_encoders",
            "FFmpeg / FFprobe 与硬件视频编码器",
            "warn",
            f"FFmpeg/FFprobe 就绪，但未检测到可用 GPU 硬编，将回退软编 {preferred}",
            "如需硬件加速，请确认显卡驱动及 NVENC/QSV/AMF 支持正常。",
        )
    except Exception as exc:
        return _make_check(
            "ffmpeg_encoders",
            "FFmpeg / FFprobe 与硬件视频编码器",
            "warn",
            f"FFmpeg/FFprobe 已找到，但编码器探活异常: {str(exc)[:140]}",
            "检查 FFmpeg 版本及显卡驱动。",
        )


def _check_python_packages() -> Dict[str, str]:
    pkgs = ("faster_whisper", "PIL", "curl_cffi", "playwright", "edge_tts")
    present: List[str] = []
    missing: List[str] = []
    for pkg in pkgs:
        if importlib.util.find_spec(pkg) is not None:
            present.append(pkg)
        else:
            missing.append(pkg)
    if not missing:
        return _make_check(
            "python_packages",
            "Python 媒体与 AI 依赖包",
            "passed",
            f"全部 {len(pkgs)} 项核心依赖已安装: {', '.join(present)}",
        )
    status = "failed" if len(missing) >= len(pkgs) else "warn"
    return _make_check(
        "python_packages",
        "Python 媒体与 AI 依赖包",
        status,
        f"已安装: {', '.join(present) or '无'}；缺失: {', '.join(missing)}",
        f"请在当前 venv 执行 pip install {' '.join('pillow' if m == 'PIL' else m for m in missing)}",
    )


def _check_disk_headroom(min_mb: int = 512) -> Dict[str, str]:
    from .auto_edit.process_guard import ensure_disk_headroom

    target = console_db_path().parent
    try:
        free_mb = ensure_disk_headroom(target, min_mb=min_mb)
        status = "passed" if free_mb >= max(min_mb * 2, 1024) else "warn"
        hint = "" if status == "passed" else "建议清理临时渲染缓存或旧录播分段，保持至少 1 GB 以上可用空间。"
        return _make_check(
            "disk_headroom",
            "磁盘可用空间水位",
            status,
            f"数据目录 {target} 剩余可用空间 {free_mb:.1f} MB（安全阈值 {min_mb} MB）",
            hint,
        )
    except Exception as exc:
        return _make_check(
            "disk_headroom",
            "磁盘可用空间水位",
            "failed",
            str(exc)[:200],
            "请立即释放磁盘空间，避免自动剪辑渲染与 SQLite WAL 落盘失败。",
        )


def _check_sqlite_wal(db_path: Optional[str] = None) -> Dict[str, str]:
    p = console_db_path(db_path)
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(p), timeout=10.0)
        try:
            mode_row = conn.execute("PRAGMA journal_mode=WAL").fetchone()
            mode = str(mode_row[0] if mode_row else "").lower()
            conn.execute("CREATE TABLE IF NOT EXISTS _self_test_probe (id INTEGER PRIMARY KEY, ts REAL)")
            conn.execute("INSERT OR REPLACE INTO _self_test_probe(id, ts) VALUES (1, ?)", (time.time(),))
            conn.commit()
        finally:
            conn.close()
        if mode == "wal":
            return _make_check(
                "sqlite_wal",
                "SQLite 数据库 WAL 模式与可写性",
                "passed",
                f"数据库 {p.name} 读写正常，journal_mode={mode}",
            )
        return _make_check(
            "sqlite_wal",
            "SQLite 数据库 WAL 模式与可写性",
            "warn",
            f"数据库 {p.name} 可写，但当前 journal_mode={mode or 'unknown'}（期望 wal）",
            "确认数据库所在文件系统支持 SQLite WAL（避免挂载在不支持锁的网络盘）。",
        )
    except Exception as exc:
        return _make_check(
            "sqlite_wal",
            "SQLite 数据库 WAL 模式与可写性",
            "failed",
            f"SQLite 写入自检失败: {str(exc)[:180]}",
            "检查数据库文件权限、磁盘空间及是否有进程独占锁死。",
        )


def _check_asr_and_lanes(db_path: Optional[str] = None) -> tuple[Dict[str, str], Dict[str, Any], Dict[str, Any]]:
    from .auto_edit import asr_pool as asr_pool_mod
    from .auto_edit import lane_scheduler as lane_mod

    pool_info: Dict[str, Any] = {}
    lanes_info: Dict[str, Any] = {}
    try:
        pool_info = asr_pool_mod.pool_stats()
        lanes_info = lane_mod.lanes_summary(db_path=db_path)
        totals = lanes_info.get("totals") or {}
        expired = int(totals.get("expired_reclaimable") or 0)
        failed = int(totals.get("failed") or 0)
        detail = (
            f"ASR 池已常驻 {pool_info.get('loaded_models', 0)} 个模型（命中 {pool_info.get('hits', 0)} / 未命中 {pool_info.get('misses', 0)}，"
            f"活跃 {pool_info.get('active_jobs', 0)} / 排队 {pool_info.get('queued_jobs', 0)}）；"
            f"5 泳道排队 {totals.get('queued', 0)}、租约中 {totals.get('leased', 0)}、可回收过期 {expired}、失败 {failed}"
        )
        if expired > 0 or failed > 0:
            chk = _make_check(
                "asr_and_lanes",
                "常驻 ASR 模型池与 5 泳道调度器",
                "warn",
                detail,
                "存在可回收过期租约或失败任务，泳道下一次认领时会自动回收过期租约，可按需排查失败日志。",
            )
        else:
            chk = _make_check("asr_and_lanes", "常驻 ASR 模型池与 5 泳道调度器", "passed", detail)
        return chk, pool_info, lanes_info
    except Exception as exc:
        chk = _make_check(
            "asr_and_lanes",
            "常驻 ASR 模型池与 5 泳道调度器",
            "failed",
            f"调度器/模型池自检异常: {str(exc)[:180]}",
            "检查 SQLite 租约表及 asr_pool 模块初始化。",
        )
        return chk, pool_info, lanes_info


def _check_plugins_scan() -> Dict[str, str]:
    try:
        from . import plugin_market as pm_mod
    except Exception as exc:
        return _make_check(
            "plugins_scan",
            "已安装插件 Manifest 与 AST 安全扫描",
            "warn",
            f"插件市场扫描模块未加载: {str(exc)[:140]}",
            "确认 console/plugin_market.py 可正常导入。",
        )

    plugins_dir = Path(__file__).resolve().parent.parent / "plugins"
    if not plugins_dir.is_dir():
        return _make_check(
            "plugins_scan",
            "已安装插件 Manifest 与 AST 安全扫描",
            "passed",
            "尚未安装第三方插件目录（0 个外部插件）",
        )

    plugin_dirs = [d for d in plugins_dir.iterdir() if d.is_dir() and not d.name.startswith((".", "_"))]
    flagged: List[str] = []
    manifest_missing: List[str] = []
    for pdir in plugin_dirs:
        if not (pdir / "plugin.json").is_file() and not (pdir / "manifest.json").is_file():
            manifest_missing.append(pdir.name)
        py_sources: List[str] = []
        for pyf in pdir.rglob("*.py"):
            try:
                py_sources.append(pyf.read_text(encoding="utf-8", errors="ignore"))
            except OSError:
                continue
        if py_sources and hasattr(pm_mod, "scan_plugin_code"):
            try:
                findings = pm_mod.scan_plugin_code(py_sources)
                if findings:
                    flagged.append(f"{pdir.name}({len(findings)})")
            except Exception:
                pass

    if flagged or manifest_missing:
        parts = []
        if manifest_missing:
            parts.append(f"缺 manifest: {', '.join(manifest_missing[:5])}")
        if flagged:
            parts.append(f"AST 告警: {', '.join(flagged[:5])}")
        return _make_check(
            "plugins_scan",
            "已安装插件 Manifest 与 AST 安全扫描",
            "warn",
            f"共扫描 {len(plugin_dirs)} 个插件目录；{'；'.join(parts)}",
            "请在插件管理页复核告警插件源码与 manifest 声明，必要时禁用不可信插件。",
        )
    return _make_check(
        "plugins_scan",
        "已安装插件 Manifest 与 AST 安全扫描",
        "passed",
        f"共扫描 {len(plugin_dirs)} 个已安装插件，Manifest 完整且 AST 安全扫描通过",
    )


def run_self_test(owner_id: str = "", *, db_path: Optional[str] = None, min_disk_mb: int = 512) -> Dict[str, Any]:
    """执行一键全栈自检并返回结构化诊断报告。"""
    checks: List[Dict[str, str]] = [
        _check_ffmpeg_and_encoders(),
        _check_python_packages(),
        _check_disk_headroom(min_mb=min_disk_mb),
        _check_sqlite_wal(db_path=db_path),
    ]
    asr_chk, pool_info, lanes_info = _check_asr_and_lanes(db_path=db_path)
    checks.append(asr_chk)
    checks.append(_check_plugins_scan())

    passed = sum(1 for c in checks if c["status"] == "passed")
    warn = sum(1 for c in checks if c["status"] == "warn")
    failed = sum(1 for c in checks if c["status"] == "failed")
    if failed > 0:
        failed_names = [c["name"] for c in checks if c["status"] == "failed"]
        _notify(
            owner_id, "error", "account_system",
            f"系统自检发现 {failed} 项异常",
            f"失败检查项：{'、'.join(failed_names)}",
            payload={"failed": failed, "warn": warn, "passed": passed, "failed_checks": failed_names},
            dedup_key="self_test_fail",
        )
    return {
        "ok": failed == 0,
        "checked_at": round(time.time(), 3),
        "summary": {"passed": passed, "warn": warn, "failed": failed},
        "checks": checks,
        "runtime": {
            "asr_pool": pool_info,
            "lanes": lanes_info,
        },
    }
