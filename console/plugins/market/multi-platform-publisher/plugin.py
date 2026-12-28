# -*- coding: utf-8 -*-
"""多平台发布预检与计划中心插件 (multi.platform.publisher)。

基于 MIT 开源项目 social-auto-upload 的通用校验模型与平台规格精简改造：
- 仅使用纯 Python 标准库，零 subprocess / Playwright / Patchright / OpenCV / sqlite3；
- 将重型浏览器自动化与 biliup 二进制严格隔离在核心服务镜像之外（可由外部 Worker 消费本插件生成的标准发布计划）；
- 提供视频/图片后缀校验、定时发布提前量校验（默认 >= 2 小时）、10 平台发布规格约束校验，
  以及默认 ``dry_run=True`` 的结构化发布计划生成与查询。
"""
from __future__ import annotations

from collections import deque
from datetime import datetime, timedelta
from pathlib import Path
import time
from typing import Any, Deque, Dict, List, Optional

SUPPORTED_VIDEO_EXTENSIONS = frozenset({
    ".mp4",
    ".mov",
    ".avi",
    ".mkv",
    ".m4v",
    ".webm",
    ".flv",
    ".wmv",
})
SUPPORTED_IMAGE_EXTENSIONS = frozenset({
    ".jpg",
    ".jpeg",
    ".png",
    ".webp",
    ".bmp",
})

PLATFORM_SPECS: Dict[str, Dict[str, Any]] = {
    "douyin": {
        "name": "抖音",
        "media_types": ["video", "image"],
        "title_limit": 55,
        "max_tags": 5,
        "schedule_lead_h": 2,
        "executor_mode": "host_native",
    },
    "xiaohongshu": {
        "name": "小红书",
        "media_types": ["video", "image"],
        "title_limit": 20,
        "max_tags": 10,
        "schedule_lead_h": 2,
        "executor_mode": "host_native",
    },
    "bilibili": {
        "name": "B站",
        "media_types": ["video"],
        "title_limit": 80,
        "max_tags": 12,
        "schedule_lead_h": 2,
        "executor_mode": "external_worker",
    },
    "kuaishou": {
        "name": "快手",
        "media_types": ["video", "image"],
        "title_limit": 30,
        "max_tags": 5,
        "schedule_lead_h": 2,
        "executor_mode": "external_worker",
    },
    "wechat_channels": {
        "name": "微信视频号",
        "media_types": ["video", "image"],
        "title_limit": 32,
        "max_tags": 10,
        "schedule_lead_h": 2,
        "executor_mode": "external_worker",
    },
    "baijiahao": {
        "name": "百家号",
        "media_types": ["video", "article"],
        "title_limit": 64,
        "max_tags": 5,
        "schedule_lead_h": 2,
        "executor_mode": "external_worker",
    },
    "weibo": {
        "name": "微博",
        "media_types": ["video", "image"],
        "title_limit": 140,
        "max_tags": 6,
        "schedule_lead_h": 2,
        "executor_mode": "external_worker",
    },
    "zhihu": {
        "name": "知乎",
        "media_types": ["video", "article"],
        "title_limit": 100,
        "max_tags": 5,
        "schedule_lead_h": 2,
        "executor_mode": "external_worker",
    },
    "xueqiu": {
        "name": "雪球",
        "media_types": ["article"],
        "title_limit": 80,
        "max_tags": 5,
        "schedule_lead_h": 2,
        "executor_mode": "external_worker",
    },
    "youtube": {
        "name": "YouTube",
        "media_types": ["video"],
        "title_limit": 100,
        "max_tags": 15,
        "schedule_lead_h": 2,
        "executor_mode": "external_worker",
    },
}

_MAX_PLANS = 200
_DEFAULT_CONFIG: Dict[str, Any] = {
    "default_dry_run": True,
    "min_schedule_lead_hours": 2,
    "worker_endpoint_hint": "",
}


def _fmt_ts(ts: Optional[float] = None) -> str:
    val = time.time() if ts is None else float(ts)
    return datetime.fromtimestamp(val).strftime("%Y-%m-%d %H:%M:%S")


def _clamp_int(value: Any, default: int, low: int, high: int) -> int:
    try:
        if isinstance(value, bool):
            return default
        num = int(value)
    except (TypeError, ValueError):
        return default
    return max(low, min(high, num))


def _parse_iso_datetime(value: str) -> datetime:
    raw = str(value or "").strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    return datetime.fromisoformat(raw)


def _normalize_tags(raw_tags: Any) -> List[str]:
    if raw_tags is None:
        return []
    if isinstance(raw_tags, str):
        parts = [p.strip().lstrip("#") for p in raw_tags.replace("，", ",").split(",")]
        return [p for p in parts if p]
    if isinstance(raw_tags, (list, tuple)):
        return [str(p or "").strip().lstrip("#") for p in raw_tags if str(p or "").strip()]
    return []


class MultiPlatformPublisherPlugin:
    """轻量多平台发布预检与计划中心插件。"""

    def __init__(self, ctx: Any) -> None:
        self.ctx = ctx
        self._enabled = False
        self.started_at: Optional[str] = None
        self._plan_seq = 0
        self._plans: Deque[Dict[str, Any]] = deque(maxlen=_MAX_PLANS)

    # ---------------------------------------------------------------- 生命周期
    def on_enable(self) -> None:
        self._enabled = True
        self.started_at = _fmt_ts()

    def on_disable(self) -> None:
        self._enabled = False

    # ---------------------------------------------------------------- 配置
    def _cfg(self) -> Dict[str, Any]:
        cfg = dict(_DEFAULT_CONFIG)
        getter = getattr(self.ctx, "get_config", None)
        if callable(getter):
            try:
                user_cfg = getter()
                if isinstance(user_cfg, dict):
                    cfg.update(user_cfg)
            except Exception:
                pass
        cfg["default_dry_run"] = bool(cfg.get("default_dry_run", True))
        cfg["min_schedule_lead_hours"] = _clamp_int(
            cfg.get("min_schedule_lead_hours"), 2, 1, 48
        )
        cfg["worker_endpoint_hint"] = str(cfg.get("worker_endpoint_hint") or "").strip()
        return cfg

    # ---------------------------------------------------------------- 声明式 UI 数据源
    def kpi_platforms(self) -> Dict[str, Any]:
        native = sum(1 for v in PLATFORM_SPECS.values() if v["executor_mode"] == "host_native")
        ext = len(PLATFORM_SPECS) - native
        return {
            "value": len(PLATFORM_SPECS),
            "label": "已建模平台",
            "unit": "个",
            "hint": f"宿主原生 {native} 个（抖音/小红书）| 外部 Worker 槽位 {ext} 个",
        }

    def kpi_plans(self) -> Dict[str, Any]:
        return {
            "value": len(self._plans),
            "label": "累计计划数",
            "unit": "份",
            "hint": f"内存环形缓冲上限 {_MAX_PLANS} 份",
        }

    def kpi_mode(self) -> Dict[str, Any]:
        dry_run = self._cfg()["default_dry_run"]
        return {
            "value": "演练保护" if dry_run else "待人工确认",
            "label": "执行保护",
            "hint": "本插件只生成预检计划，实际投递由宿主发布执行器或独立 Worker 接管",
        }

    def publisher_settings_form(self) -> Dict[str, Any]:
        return self._cfg()

    def platforms_table(self) -> Dict[str, Any]:
        rows = []
        for pid, spec in PLATFORM_SPECS.items():
            rows.append(
                {
                    "platform": pid,
                    "name": spec["name"],
                    "media_types": " / ".join(spec["media_types"]),
                    "title_limit": spec["title_limit"],
                    "executor_mode": "宿主原生" if spec["executor_mode"] == "host_native" else "外部 Worker",
                    "schedule_lead_h": spec["schedule_lead_h"],
                }
            )
        return {"rows": rows}

    def plans_table(self) -> Dict[str, Any]:
        rows = []
        for plan in list(self._plans)[:50]:
            rows.append(
                {
                    "plan_id": plan["plan_id"],
                    "platform": plan["platform"],
                    "title": plan["title"][:60],
                    "media_count": len(plan["media_files"]),
                    "mode": "dry_run" if plan["dry_run"] else "ready",
                    "created_at": plan["created_at"],
                }
            )
        return {"rows": rows}

    def guide_markdown(self) -> Dict[str, Any]:
        return {
            "markdown": (
                "### 🚀 多平台发布预检与计划中心 (`multi.platform.publisher`)\n\n"
                "本插件借鉴 MIT 开源项目 **social-auto-upload** 的 `BaseVideoUploader` 校验规则与多平台参数规范，"
                "采用**轻量化解耦架构**：\n\n"
                "- **零重依赖**：不引入 `patchright` / `playwright` / `opencv-python` / `biliup` 二进制，"
                "不污染核心服务端 Docker 镜像。\n"
                "- **合规边界**：`douyin` / `xiaohongshu` 走宿主原生执行器；B站、快手、视频号等平台以"
                "标准预检计划交由外部隔离 Worker（如 `social-auto-upload` CLI）消费。\n"
                "- **安全默认**：`dry_run=true` 为默认保护，所有媒体格式、标题长度、标签数量与定时发布"
                "提前量（默认 `>= 2h`）均在生成计划前完成校验。"
            )
        }

    # ---------------------------------------------------------------- 校验逻辑
    def action_list_platforms(self) -> Dict[str, Any]:
        return {
            "ok": True,
            "count": len(PLATFORM_SPECS),
            "platforms": [
                {"platform": pid, **spec}
                for pid, spec in PLATFORM_SPECS.items()
            ],
        }

    def action_validate_media(
        self,
        file_path: str,
        media_type: str = "video",
    ) -> Dict[str, Any]:
        raw = str(file_path or "").strip()
        if not raw:
            return {"ok": False, "valid": False, "error": "file_path 不能为空"}
        mtype = str(media_type or "video").strip().lower()
        suffix = Path(raw).suffix.lower()
        if mtype == "video":
            allowed = SUPPORTED_VIDEO_EXTENSIONS
        elif mtype == "image":
            allowed = SUPPORTED_IMAGE_EXTENSIONS
        else:
            return {"ok": False, "valid": False, "error": f"不支持的 media_type: {mtype}"}

        if suffix not in allowed:
            return {
                "ok": True,
                "valid": False,
                "media_type": mtype,
                "suffix": suffix,
                "allowed": sorted(allowed),
                "error": f"不支持的{mtype}格式: {suffix or '(无后缀)'}",
            }
        return {
            "ok": True,
            "valid": True,
            "media_type": mtype,
            "file_name": Path(raw).name,
            "suffix": suffix,
        }

    def action_validate_schedule(
        self,
        publish_at: Optional[str] = None,
        min_lead_hours: Optional[int] = None,
    ) -> Dict[str, Any]:
        if publish_at in (None, "", 0, "0"):
            return {"ok": True, "valid": True, "scheduled": False, "publish_at": None}
        cfg = self._cfg()
        lead_h = _clamp_int(min_lead_hours, cfg["min_schedule_lead_hours"], 1, 48)
        try:
            dt = _parse_iso_datetime(str(publish_at))
        except Exception:
            return {
                "ok": True,
                "valid": False,
                "scheduled": True,
                "error": "publish_at 必须是合法的 ISO-8601 时间字符串",
            }
        now = datetime.now(tz=dt.tzinfo) if dt.tzinfo else datetime.now()
        if dt <= now:
            return {
                "ok": True,
                "valid": False,
                "scheduled": True,
                "error": "定时发布时间必须晚于当前时间",
            }
        if dt <= now + timedelta(hours=lead_h):
            return {
                "ok": True,
                "valid": False,
                "scheduled": True,
                "min_lead_hours": lead_h,
                "error": f"定时发布时间必须大于当前时间 {lead_h} 小时",
            }
        return {
            "ok": True,
            "valid": True,
            "scheduled": True,
            "publish_at": dt.isoformat(),
            "min_lead_hours": lead_h,
        }

    def action_build_publish_plan(
        self,
        platform: str,
        title: str,
        media_files: Optional[List[str]] = None,
        media_type: str = "video",
        description: str = "",
        tags: Any = None,
        publish_at: Optional[str] = None,
        dry_run: Optional[bool] = None,
    ) -> Dict[str, Any]:
        pid = str(platform or "").strip().lower()
        spec = PLATFORM_SPECS.get(pid)
        if spec is None:
            return {
                "ok": False,
                "error": f"不支持的平台: {pid}",
                "supported_platforms": sorted(PLATFORM_SPECS.keys()),
            }

        clean_title = str(title or "").strip()
        if not clean_title:
            return {"ok": False, "error": "title 不能为空"}

        mtype = str(media_type or "video").strip().lower()
        issues: List[str] = []
        warnings: List[str] = []

        if mtype not in spec["media_types"]:
            issues.append(f"平台 {spec['name']} 不支持媒体类型 {mtype}（允许: {', '.join(spec['media_types'])}）")

        if len(clean_title) > spec["title_limit"]:
            issues.append(f"标题长度 {len(clean_title)} 超过 {spec['name']} 上限 {spec['title_limit']}")

        clean_tags = _normalize_tags(tags)
        if len(clean_tags) > spec["max_tags"]:
            warnings.append(f"标签数量 {len(clean_tags)} 超过建议上限 {spec['max_tags']}，将截断保留前 {spec['max_tags']} 个")
            clean_tags = clean_tags[: spec["max_tags"]]

        files = [str(f).strip() for f in (media_files or []) if str(f or "").strip()]
        if mtype in ("video", "image"):
            if not files:
                issues.append(f"媒体类型 {mtype} 至少需要 1 个素材文件")
            for f in files:
                vr = self.action_validate_media(f, media_type=mtype)
                if not vr.get("valid"):
                    issues.append(vr.get("error") or f"无效素材: {f}")

        sched = self.action_validate_schedule(
            publish_at=publish_at,
            min_lead_hours=max(self._cfg()["min_schedule_lead_hours"], spec["schedule_lead_h"]),
        )
        if not sched.get("valid"):
            issues.append(sched.get("error") or "定时发布时间不合规")

        if issues:
            return {
                "ok": False,
                "valid": False,
                "platform": pid,
                "issues": issues,
                "warnings": warnings,
            }

        cfg = self._cfg()
        effective_dry_run = cfg["default_dry_run"] if dry_run is None else bool(dry_run)
        self._plan_seq += 1
        plan_id = f"pubplan_{int(time.time())}_{self._plan_seq}"
        plan: Dict[str, Any] = {
            "plan_id": plan_id,
            "platform": pid,
            "platform_name": spec["name"],
            "executor_mode": spec["executor_mode"],
            "title": clean_title,
            "description": str(description or "").strip(),
            "media_type": mtype,
            "media_files": files,
            "tags": clean_tags,
            "publish_at": sched.get("publish_at"),
            "dry_run": effective_dry_run,
            "status": "dry_run_ready" if effective_dry_run else "awaiting_executor",
            "warnings": warnings,
            "created_at": _fmt_ts(),
        }
        self._plans.appendleft(plan)
        return {"ok": True, "valid": True, "plan": plan}

    def action_list_plans(self, limit: int = 20) -> Dict[str, Any]:
        lim = _clamp_int(limit, 20, 1, 100)
        return {
            "ok": True,
            "count": min(lim, len(self._plans)),
            "total": len(self._plans),
            "plans": list(self._plans)[:lim],
        }

    def action_status(self) -> Dict[str, Any]:
        return {
            "ok": True,
            "plugin_id": "multi.platform.publisher",
            "enabled": self._enabled,
            "started_at": self.started_at,
            "platform_count": len(PLATFORM_SPECS),
            "plan_count": len(self._plans),
            "config": self._cfg(),
        }
