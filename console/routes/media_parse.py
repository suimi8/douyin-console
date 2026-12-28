"""媒体解析、访客限额、直链下载、SSRF 代理流与本地作品库路由（从 console.api 抽出）。"""
from __future__ import annotations

import asyncio
import json
import re
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urljoin, urlparse

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field

router = APIRouter()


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


def _h():
    """Run-time host module lookup so monkeypatch on console.api stays effective."""
    from .. import api as _api
    return _api

__all__ = [
    "ProbeIn",
    "DownloadIn",
    "probe_live",
    "_SHORT_URL_FAIL_HINT",
    "_expand_short_url",
    "_resolve_share_match",
    "_share_fail_cl",
    "_match_hints",
    "_EXPIRED_PARAM_RE",
    "_PLAY_FORBIDDEN_HINTS",
    "_is_expired_url",
    "_forbidden_signals",
    "_play_error_reason",
    "_resolve_share_id",
    "_guest_daily_limit",
    "_guest_admin_fallback_allowed",
    "_system_probe_account",
    "guest_status",
    "video_detail",
    "BatchParseIn",
    "video_batch_parse",
    "_detail_audit_log",
    "_classify_detail_fail",
    "_detail_fail_text",
    "_require_aweme",
    "image_text_detail",
    "download_media",
    "media_download_file",
    "_PROXY_STREAM_MAX_CONCURRENCY",
    "_PROXY_STREAM_SEM",
    "_PROXY_STREAM_MAX_BYTES",
    "_PROXY_STREAM_QUEUE_TIMEOUT",
    "_DOUYIN_CDN_DOMAINS",
    "_stream_with_ssrf_guard",
    "media_proxy_stream",
    "LibrarySaveIn",
    "library_stats",
    "library_list",
    "library_export",
    "library_import",
    "library_clear",
    "library_save",
    "library_get",
    "library_delete",
]

class ProbeIn(BaseModel):
    room_id: str = Field(..., description="真实直播间号 (webcast 探测必需)")
    account_id: Optional[str] = None
    only: Optional[List[str]] = None
    include_alt_host: bool = True


class DownloadIn(BaseModel):
    aweme_id: str = ""
    short_url: str = ""
    account_id: Optional[str] = None
    images_only: bool = False
    quality: str = ""          # 指定 gear_name；留空自动选体积最小且不超限的档
    max_mb: int = 200          # 单文件上限，防止误下几百 MB 长视频
    kind: str = "auto"         # auto|video|cover|audio|images|all
    category: str = ""         # 子目录名（如 user_batch），留空用 aweme_id



# ---------------- decisive probe ----------------

@router.post("/api/probe/live")
def probe_live(body: ProbeIn) -> Dict[str, Any]:
    """用真实 room_id 探测 webcast 端点族。只读, 不做写操作。"""
    if not body.room_id.strip():
        raise HTTPException(status_code=400, detail="room_id 不能为空")
    eff_aid = _h()._account_or_409(body.account_id).account_id if body.account_id else None
    try:
        results = _h().livemod.probe_targets(
            body.room_id.strip(), account_id=eff_aid,
            only=body.only, include_alt_host=body.include_alt_host)
    except PermissionError as e:
        raise HTTPException(status_code=403, detail=str(e))
    except RuntimeError as e:
        raise HTTPException(status_code=409, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail="%s: %s" % (type(e).__name__, e))
    return {"room_id": body.room_id, "results": results,
            "summary": _h().livemod.summarize(results)}


# ---------------- 已通功能 ----------------

_SHORT_URL_FAIL_HINT = ("请粘贴含 /video|note|slides|article/ 的作品分享链接，"
                        "或直接粘贴纯数字 aweme_id")

_SHARE_CMD_TOKEN_RE = re.compile(
    r"(?:\u203b\u203b([A-Za-z0-9]{6,24})(?:\u300a\u300a|\ufe3d\ufe3d)|"
    r"##([A-Za-z0-9]{6,24})##|"
    r"\u20b4([A-Za-z0-9]{6,24})\u20b4|"
    r"\uffe5([A-Za-z0-9]{6,24})\uffe5)"
)
_SHARE_CMD_TITLE_RE = re.compile(r"\u3010([^\u3011]{2,80})\u3011")


def _extract_share_command(raw: str) -> Optional[Tuple[str, str]]:
    """识别抖音 App 加密口令（无 http 短链），返回 (token, clean_title)。"""
    s = str(raw or "").strip()
    if not s or re.search(r"https?://", s, re.IGNORECASE):
        return None
    m = _SHARE_CMD_TOKEN_RE.search(s)
    is_hint = bool(re.search(r"复制打开抖音|打开抖音.*阅读文章", s))
    if not m and not is_hint:
        return None
    token = next((g for g in (m.groups() if m else ()) if g), "")
    tm = _SHARE_CMD_TITLE_RE.search(s)
    clean_title = re.sub(r"[:/\\]+\s*", "", tm.group(1)).strip() if tm else ""
    return token, clean_title


def _title_overlap_score(needle: str, hay: str) -> float:
    n = re.sub(r"[\s\W_]+", "", needle or "").lower()
    h = re.sub(r"[\s\W_]+", "", hay or "").lower()
    if not n or not h:
        return 0.0
    if n in h:
        return 1.0
    if len(n) < 4:
        return 0.0
    grams = {n[i:i + 2] for i in range(len(n) - 1)}
    hit = sum(1 for g in grams if g in h)
    return hit / max(1, len(grams))


def _resolve_share_command_via_search(c: Any, raw: str) -> Tuple[Optional[str], Dict[str, Any]]:
    """尝试用已登录账号搜索口令标题，高置信度精确匹配则返回 aweme_id。"""
    parsed = _extract_share_command(raw)
    if not parsed:
        return None, {}
    token, clean_title = parsed
    meta: Dict[str, Any] = {"token": token, "title": clean_title, "verify_check": False}
    if not clean_title or not hasattr(c, "search"):
        return None, meta
    try:
        res = c.search(clean_title, offset=0, n=15)
    except Exception as exc:
        meta["search_error"] = f"{type(exc).__name__}: {exc}"
        return None, meta
    if not isinstance(res, dict):
        return None, meta
    nil_type = str((res.get("search_nil_info") or {}).get("search_nil_type") or "")
    if nil_type == "verify_check":
        meta["verify_check"] = True
        return None, meta
    best_id, best_score = "", 0.0
    for item in (res.get("data") or []):
        aw = item.get("aweme_info") or {}
        aid = str(aw.get("aweme_id") or "")
        if not aid:
            continue
        cand_text = f"{aw.get('item_title') or ''} {aw.get('desc') or ''}"
        sc = _title_overlap_score(clean_title, cand_text)
        if sc > best_score:
            best_score, best_id = sc, aid
    meta["best_score"] = round(best_score, 3)
    if best_id and best_score >= 0.72:
        return best_id, meta
    return None, meta


# ---------------- 抖音口令：纯协议精确解析 ----------------
# 口令的转换接口 /aweme/v2/platform/share/command/trans/ 只校验 App 签名头，不依赖登录态；
# 签名在 console/platforms/douyin_command.py 里本地计算。下面的原因是「两条通道都没有
# 解析出作品」时下发给调用方的说明（中文；前端另按 reason_code 给双语文案）。
_SHARE_CMD_REASONS: Dict[str, Tuple[str, str]] = {
    "command_not_found": (
        "分享文案里没有找到口令（可能复制时不完整）",
        "请在抖音 App 里重新点「分享 → 复制口令」，把整段分享文案原样粘贴"),
    "command_not_configured": (
        "口令精确解析尚未启用（管理员还没有配置抖音 App 的设备号）",
        "管理员请在「解析」页的「口令解析设置」里填写 device_id，"
        "或设置环境变量 DY_DOUYIN_DEVICE_ID 后重启服务"),
    "command_invalid": (
        "抖音服务端不识别这条口令（可能已过期，或复制时不完整）",
        "请在抖音 App 里重新点「分享 → 复制口令」，把整段分享文案原样粘贴"),
    "command_device_rejected": (
        "抖音服务端不认可当前配置的设备号（device_id）",
        "请管理员更换为另一次真实安装的抖音 App 的 device_id"),
    "command_unreachable": (
        "暂时连不上抖音口令转换接口",
        "请稍后重试；若持续失败，请管理员检查服务器到抖音接口的网络"),
}
_SHARE_CMD_SEARCH_ONLY = (
    "口令没有翻译出作品，按标题搜索反查也没有找到",
    "请确认分享文案完整；管理员配置口令解析的设备号后可按口令精确解析")
_SHARE_CMD_SEARCH_BLOCKED = (
    "按标题搜索反查时遇到抖音的人机验证，且口令没有翻译出作品",
    "请稍后重试；管理员配置口令解析的设备号后可按口令精确解析")


def _looks_like_share_command(raw: str) -> bool:
    """分享文案像不像「口令」（本地判断，零外呼）。"""
    if _extract_share_command(raw):
        return True
    try:
        from ..platforms.douyin_command import looks_like_command
        return bool(looks_like_command(raw))
    except Exception:                                          # noqa: BLE001
        return False


def _plain_input_unrecognized(raw: str) -> bool:
    """不带链接的纯文本既识别不出作品 id、也不像口令分享（与批量解析同口径）。

    解析页把所有不带链接的文本都交给后端判断是不是口令分享，所以这类输入要在占用额度、
    选择账号之前判为「无法识别」，不会被当成短链送去上游。纯本地判断，不外呼。
    """
    s = str(raw or "").strip()
    if not s or s.lower().startswith("http"):
        return False
    match = _h()._match_target(s, "aweme")                     # 不注入展开回调：短链只识别、不展开
    if getattr(match, "aweme_id", None) or str(getattr(match, "kind", "") or "") == "short_url":
        return False
    return not _looks_like_share_command(s)


def _resolve_share_command_protocol(raw: str) -> Dict[str, Any]:
    """口令的纯协议精确解析。任何异常都归一成 reason_code，不向调用方抛。"""
    try:
        from ..platforms.douyin_command import resolve
        return resolve(raw)
    except Exception as exc:                                   # noqa: BLE001
        return {"ok": False, "reason_code": "command_unreachable",
                "error": ("%s: %s" % (type(exc).__name__, exc))[:200]}


def _command_brief(cmd: Dict[str, Any]) -> Dict[str, Any]:
    """放进响应里的口令解析摘要：只留展示要用的字段，不带口令本身与分享人标识。"""
    return {"via": "protocol", "share_scene": cmd.get("share_scene"),
            "schema_type": cmd.get("schema_type"),
            "title": cmd.get("title") or "", "author_name": cmd.get("author_name") or "",
            "cover": cmd.get("cover") or "", "aweme_type": cmd.get("aweme_type"),
            "media_type": cmd.get("media_type")}


def _resolve_share_command(c: Any, raw: str) -> Tuple[str, Dict[str, Any]]:
    """抖音口令 → (aweme_id, 诊断信息)；aweme_id 为空串表示没有解析出作品。

    两条通道：先走纯协议精确解析（服务端把口令翻译成作品，结果就是作品本身）。
    精确解析没有给出定论时（没有配置设备号 / 接口不可达 / 文案里抠不出口令）再退回
    原来的「按标题搜索反查」；服务端已经明确判定口令无效或设备号不被认可时不再按标题去猜，
    避免把标题相近的别的作品当成结果。
    """
    cmd = _resolve_share_command_protocol(raw)
    proto = {k: cmd.get(k) for k in ("reason_code", "status_code", "invalid_reason")}
    if cmd.get("ok") and cmd.get("aweme_id"):
        return str(cmd["aweme_id"]), {"protocol": proto, "command": _command_brief(cmd)}
    if proto.get("reason_code") in ("command_invalid", "command_device_rejected"):
        return "", {"protocol": proto}
    aid, meta = _resolve_share_command_via_search(c, raw)
    meta["protocol"] = proto
    return (aid or ""), meta


def _share_command_fail(cmd_meta: Dict[str, Any], raw: str) -> Tuple[str, Dict[str, Any], str]:
    """口令两条通道都没有解析出作品 -> (reason_code, 502 的 detail, 审计用的 status_msg)。

    detail 里带 ``code`` 与 ``reason_code`` 供前端显示双语文案，``error`` / ``hint``
    是给直接调用接口的客户端看的中文说明。
    """
    proto = cmd_meta.get("protocol") or {}
    rc = str(proto.get("reason_code") or "")
    reason, hint = _SHARE_CMD_REASONS.get(rc, ("", ""))
    if not reason:
        if cmd_meta.get("verify_check"):
            rc, (reason, hint) = "share_command_search_blocked", _SHARE_CMD_SEARCH_BLOCKED
        else:
            rc, (reason, hint) = "share_command_unresolved", _SHARE_CMD_SEARCH_ONLY
    status_msg = "抖音口令未能解析出作品（%s）" % rc
    return rc, {
        "code": "SHARE_COMMAND_UNRESOLVED",
        "reason_code": rc,
        "error": reason,
        "hint": hint,
    }, status_msg


def _aweme_usable(aw: Any) -> bool:
    """``detail()`` 的结果能不能当作作品用：非空 dict，且没有上游失败痕迹。"""
    return bool(isinstance(aw, dict) and aw and aw.get("ok") is not False
                and aw.get("status_code") in (None, 0))


def _command_detail_error(c: Any, aweme_id: str, aw: Any, err: str = "",
                          account_id: str = "") -> str:
    """口令已翻译出作品、但作品详情没取到时，给前端看的失败原因（不抛异常）。"""
    if err:
        return str(err)[:300]
    try:
        return _detail_fail_text(
            _classify_detail_fail(c, aweme_id, aw, account_id=account_id), "作品详情")
    except HTTPException as e:                                # 取证链自己失败时退回它的文案
        return str(e.detail)[:300]


def _command_only_aweme(aweme_id: str, brief: Dict[str, Any]) -> Dict[str, Any]:
    """口令已精确翻译出作品、但作品详情没取到时，用口令给出的信息拼出的最小作品数据。

    形状与上游 aweme 一致（标题 / 作者 / 封面），和正常作品一样交给 ``slim_aweme`` 输出；
    前端按普通作品渲染，再用 ``detail_error`` 说明详情缺失。
    """
    cover = str(brief.get("cover") or "")
    return {
        "aweme_id": aweme_id, "desc": brief.get("title") or "",
        "aweme_type": brief.get("aweme_type"),
        "author": {"uid": None, "nickname": brief.get("author_name") or None, "sec_uid": None},
        "statistics": {},
        "video": {"cover": {"url_list": [cover]} if cover else {}},
    }


def _expand_short_url(url: str) -> Tuple[str, str]:
    """统一层注入的短链展开器: 只对短链域外呼一次。

    短链展开器默认 timeout=5 s / hops=5, 即单次跳转上界 5 s;
    展开失败/超时不抛裸异常, 由 ``resolve_one`` 映射成 short_url_unresolved。
    """

    from protocol.douyin_client_v5 import resolve_short_url
    final, html = resolve_short_url(url)
    return final or "", html or ""


def _resolve_share_match(raw: str) -> Any:
    """作品识别 (entry=aweme): 纯数字直通 / ?vid= 与 modal_id 同级 / 短链域才展开。"""
    if not raw or not str(raw).strip():
        return None
    return _h()._match_target(raw, "aweme", expand=_h()._expand_short_url)


def _share_fail_cl(match: Any, detail: str = "") -> Dict[str, Any]:
    """短链/主页链接未解析出作品 id -> 结构化归类 (reason_code + hint)。"""
    rc = str(getattr(match, "reason_code", "") or "") or "short_url_unresolved"
    hint = _SHORT_URL_FAIL_HINT
    if str(getattr(match, "reason", "") or "") == "short_redirect":
        hint = "短链已展开但未含作品 id；" + hint
    return {"reason_code": rc, "status_code": None,
            "status_msg": "分享链接展开后不是作品页",
            "hint": "%s (%s)" % (hint, str(detail)[:60])}


def _match_hints(match: Any) -> List[str]:
    """识别诊断 -> 建议列表 (失败项回显; 与统一层 reason_code 同源)。"""
    hints: List[str] = []
    rc = str(getattr(match, "reason_code", "") or "")
    if rc:
        try:
            h = _h().awamod.reason_hint(rc)
        except Exception:                                 # noqa: BLE001
            h = ""
        if h:
            hints.append(str(h))
    if str(getattr(match, "kind", "") or "") == "short_url" \
            or rc == "short_url_unresolved":
        hints.append(_SHORT_URL_FAIL_HINT)
    else:
        hints.append("请粘贴作品链接、分享文案或纯数字 aweme_id")
    return list(dict.fromkeys(hints))


_EXPIRED_PARAM_RE = re.compile(
    r"(?:^|[?&#])(?:expire|expires|x-expires|x-expire)=(\d+)", re.I)
_PLAY_FORBIDDEN_HINTS = ("403", "forbidden", "风控", "risk", "captcha",
                         "slider", "verify", "blocked", "访问频繁", "访问过于频繁")


def _is_expired_url(url: str, now: float) -> bool:
    """URL 是否带 ``expire=`` 类过期参数且时间戳已过 (毫秒自动折算)。"""
    match = _EXPIRED_PARAM_RE.search(str(url or ""))
    if not match:
        return False
    try:
        ts = float(match.group(1))
    except (TypeError, ValueError):
        return False
    if ts > 1e12:                                 # 毫秒时间戳
        ts /= 1000.0
    return ts < now


def _forbidden_signals(aweme: Any, error: str = "") -> List[str]:
    """收集上游 403 / 风控关键词来源 (只看状态字段, 不扫整棵 aweme)。"""
    out = [str(error or "")]
    if isinstance(aweme, dict):
        for key in ("status_code", "status_msg", "filter_reason",
                    "reason_code", "error", "detail", "hint"):
            value = aweme.get(key)
            if value is not None:
                out.append(str(value))
    return [x.lower() for x in out if x]


def _play_error_reason(candidates: Any, aweme: Any = None, error: str = "",
                       now: Optional[float] = None) -> str:
    """推断播放失败原因: ``expired|forbidden|empty|unknown``。

    上游显式 403 / 风控关键词优先 (即使没拿到候选也能定位根因); 否则
    无候选记 ``empty``; 候选 URL 全带已过期的 ``expire=`` 记 ``expired``;
    其余 ``unknown``。
    """
    signal = " ".join(_forbidden_signals(aweme, error))
    if any(hint in signal for hint in _PLAY_FORBIDDEN_HINTS):
        return "forbidden"
    items = [c for c in (candidates or []) if isinstance(c, dict)]
    urls = [str(c.get("url") or "") for c in items]
    if not urls:
        return "empty"
    ts = time.time() if now is None else now
    if all(_is_expired_url(u, ts) for u in urls):
        return "expired"
    return "unknown"


def _resolve_share_id(raw: str) -> Optional[str]:
    """把分享链接展开成 15-22 位作品 id; 失败返回 None (调用方走旧路径)。

    识别口径统一走 ``target_resolve.resolve_one(entry="aweme")``:
    ``?vid=`` 与 ``modal_id/aweme_id`` 同级, 短链只在短链域展开 (≤5 s),
    绝不用 "整串任意 15-22 位数字" 兜底 —— 用户主页分享链里的 uid 也是
    19 位, 宽匹配会把作者 id 当作品 id 送进 detail 链 (误判短链可解析)。
    """
    m = _resolve_share_match(raw)
    aid = str(getattr(m, "aweme_id", "") or "")
    return aid or None



def _guest_daily_limit() -> int:
    from ..guest_quota import get_guest_settings
    return int(get_guest_settings()["daily_limit"])


def _guest_admin_fallback_allowed() -> bool:
    s = _h()._state.get("settings")
    return bool(s.get("guest.allow_admin_account_fallback", True)) if s else True


def _system_probe_account(prefer_default: bool):
    """Return the admin-owned probe account while preserving each caller's prior selection order."""
    from ..accounts import store as _acc_store
    st = _acc_store()
    a = st.default(owner_id="admin", is_admin=False) if prefer_default else None
    a = a or next(
        (acc for acc in st.list() if getattr(acc, "owner_id", "admin") == "admin" and acc.enabled),
        None,
    )
    if a is None:
        raise RuntimeError("系统解析探针初始化中，请稍后再试")
    return a


@router.get("/api/guest/status")
def guest_status(request: Request = None) -> Dict[str, Any]:
    """Return visitor guest status and remaining quota evaluated over IP+UA+Device Fingerprint."""
    u = _h()._current_user(request) if request else None
    if u and u.get("id"):
        return {
            "is_guest": False,
            "username": u.get("username"),
            "role": u.get("role"),
            "unlimited": (u.get("role") == "admin" or u.get("quota_daily_limit") == -1),
            "quota_limit": u.get("quota_daily_limit", 20),
            "quota_used": u.get("quota_daily_used", 0)
        }
    from ..guest_quota import get_guest_quota
    info = get_guest_quota(request)
    return info

@router.get("/api/video/detail")
def video_detail(aweme_id: str = "", short_url: str = "",
                 account_id: Optional[str] = None,
                 request: Request = None) -> Dict[str, Any]:
    if not aweme_id and not short_url:
        raise HTTPException(status_code=400, detail="需提供 aweme_id 或 short_url")
    if short_url and not (aweme_id and aweme_id.strip().isdigit()) \
            and _plain_input_unrecognized(short_url):
        # 前端不再自己枚举口令的包裹符（由抖音服务端下发，会变化），不带链接的文本一律送来
        # 由这里判断。既不是作品链接、也不像口令分享的纯文本：不占额度、不选账号、不外呼。
        raise HTTPException(status_code=400, detail={
            "code": "INPUT_UNRECOGNIZED", "reason_code": "unrecognized_input",
            "error": "无法识别作品 ID",
            "hint": "请粘贴作品链接、分享文案（含口令）或纯数字 aweme_id；"
                    "用户主页链接或 uid 不能当作品 id"})
    u = _h()._current_user(request)
    is_guest = not (u and u.get("id"))
    from ..audit_log import record_audit

    if is_guest:
        from ..guest_quota import get_client_ip, consume_guest_quota
        client_ip = get_client_ip(request)
        ok, quota_msg, rem_quota = consume_guest_quota(request, 1)
        if not ok:
            record_audit(
                user_id="guest", username=f"guest_{client_ip}", role="guest",
                action_group="PARSE", action_name="VIDEO_PARSE_BLOCKED",
                target_res=str(aweme_id or short_url)[:60], status="BLOCKED",
                details={"reason": quota_msg, "ip": client_ip}, request=request
            )
            raise HTTPException(status_code=429, detail=quota_msg)
    else:
        from ..user_auth import consume_user_quota
        ok, quota_msg, rem_quota = consume_user_quota(u["id"], 1)
        if not ok:
            record_audit(
                user_id=u["id"], username=u["username"], role=u.get("role", "user"),
                action_group="PARSE", action_name="VIDEO_PARSE_BLOCKED",
                target_res=str(aweme_id or short_url)[:60], status="BLOCKED",
                details={"reason": quota_msg}, request=request
            )
            raise HTTPException(status_code=429, detail=quota_msg)

    _t_parse_start = time.time()
    used_system_probe = False
    try:
        if is_guest:
            if account_id:
                raise HTTPException(status_code=403, detail="未登录状态下禁止指定托管账号")
            if not _guest_admin_fallback_allowed():
                raise HTTPException(status_code=403, detail="游客解析未启用系统账号兜底，请登录后使用")
            from ..accounts import AccountClient
            a = _system_probe_account(prefer_default=True)
            used_system_probe = True
            c = AccountClient.build(a)
        else:
            try:
                c, a = _h().client_for(account_id)
            except PermissionError as e:
                raise HTTPException(status_code=403, detail=str(e))
            except RuntimeError:
                if account_id:
                    raise
                from ..accounts import AccountClient
                a = _system_probe_account(prefer_default=False)
                used_system_probe = True
                c = AccountClient.build(a)
    except RuntimeError as e:
        raise HTTPException(status_code=409, detail=str(e))
    # 短链先展开成数字 id 再进 detail: 上游失败时 _require_aweme 的兜底链
    # 才能用正确 aweme_id 取证归类 (登录失效/过滤/滑块), 而不是
    # 把"短链没解析出 id"误判成根因。
    # 识别口径与统一层一致: ?vid= 与 modal_id/aweme_id 同级, 先本地识别
    # (0 外呼), 短链域才交给 _resolve_share_id 展开 (≤5 s)。
    share_match = None
    share_aid = ""
    cmd_meta: Dict[str, Any] = {}
    if short_url and not (aweme_id and aweme_id.strip().isdigit()):
        share_match = _h()._match_target(short_url, "aweme")
        share_aid = str(getattr(share_match, "aweme_id", "") or "")
        if not share_aid:
            share_aid = _h()._resolve_share_id(short_url) or ""
        if not share_aid and _looks_like_share_command(short_url):
            # 口令：纯协议精确解析优先（不依赖登录态），解析不出作品时才退回按标题搜索反查。
            cmd_aid, cmd_meta = _resolve_share_command(c, short_url)
            if cmd_aid:
                share_aid = cmd_aid
            else:
                rc, cl, status_msg = _share_command_fail(cmd_meta, short_url)
                _detail_audit_log({
                    "aweme_id": str(cmd_meta.get("token") or short_url)[:40],
                    "reason_code": rc,
                    "status_code": None, "status_msg": status_msg,
                    "filter_reason": None, "hops": [],
                    "via": "share_command_route"}, account_id=a.account_id)
                raise HTTPException(status_code=502, detail=cl)
    # 口令已被服务端精确翻译成作品：详情这一步失败时仍可下发口令给出的信息。
    cmd_brief: Optional[Dict[str, Any]] = cmd_meta.get("command")
    detail_error = ""
    try:
        if aweme_id and aweme_id.strip().isdigit():
            aw = c.detail(aweme_id)
        elif share_aid:
            aw = c.detail(share_aid)
        elif short_url:
            try:
                aw = c.detail_by_short_url(short_url)
            except ValueError as ve:
                # 分享链接展开后不是作品页 (作者主页 / 干净空白):
                # 统一成 reason_code 结构化 502, 不裸抛 ValueError; 与
                # _classify_detail_fail 的 short_url_unresolved 同样落审计。
                cl = _share_fail_cl(share_match, ve)
                _detail_audit_log({
                    "aweme_id": str(short_url)[:40],
                    "reason_code": cl["reason_code"],
                    "status_code": None, "status_msg": cl["status_msg"],
                    "filter_reason": None, "hops": [],
                    "via": "short_url_route"}, account_id=a.account_id)
                raise HTTPException(status_code=502,
                                    detail=_detail_fail_text(cl))
        else:
            aw = c.detail(aweme_id)
    except HTTPException:
        raise
    except Exception as e:
        if not cmd_brief:
            raise HTTPException(status_code=502, detail="%s: %s" % (type(e).__name__, e))
        aw, detail_error = None, "%s: %s" % (type(e).__name__, e)
    if cmd_brief and not detail_error and not _aweme_usable(aw):
        # 口令已经精确翻译出作品，但详情这一步没取到（登录态失效 / 被过滤 / 空壳）：
        # 仍把口令给出的标题、作者、封面回给前端，并附上详情失败的原因。
        detail_error = _command_detail_error(c, str(share_aid), aw, account_id=a.account_id)
        aw = None
    if aw is None and cmd_brief:
        aw = _command_only_aweme(str(share_aid), cmd_brief)
    aw = _h()._require_aweme(c, aw, str(aweme_id or share_aid or ""),
                             account_id=a.account_id)
    slim = _h()._slim_aweme(aw)
    # P1-05 只增字段: 播放候选已在 slim 内 (order0 == play_url), 这里补失败
    # 原因与识别诊断, 旧字段一个不少。
    slim["play_error_reason"] = _play_error_reason(
        slim.get("play_candidates") or [], aw)
    slim["resolve"] = _h()._resolve_diag(
        str(aweme_id or short_url or share_aid or ""), aw, entry="aweme")
    from ..parse_media import article_of
    article = article_of(aw)
    if article:
        slim["article"] = article
    if cmd_brief:
        slim["command"] = cmd_brief
    if detail_error:
        slim["detail_error"] = detail_error
    if not is_guest and aw is not None and not detail_error:
        try:
            _h()._store().library_upsert_sync(
                "image_text" if slim.get("has_images") else "video",
                str(slim.get("aweme_id") or aweme_id or share_aid),
                str(slim.get("desc") or ""), slim, "parse")
        except Exception:
            pass
    record_audit(
        user_id=u["id"] if not is_guest else "guest",
        username=u["username"] if not is_guest else f"guest_{client_ip}",
        role=u.get("role", "user") if not is_guest else "guest",
        action_group="PARSE", action_name="VIDEO_PARSE",
        target_res=str(aweme_id or short_url or share_aid or "")[:60], status="SUCCESS",
        cost_quota=1, duration_ms=int((time.time() - _t_parse_start) * 1000),
        details={"aweme_id": str(slim.get("aweme_id") or ""),
                 **({"via": "share_command"} if cmd_brief else {}),
                 **({"detail_error": detail_error} if detail_error else {})},
        request=request
    )
    res_dict = {"account": "" if used_system_probe else (a.account_id if a else ""), "aweme": slim}
    if is_guest:
        res_dict["_guest"] = {
            "is_guest": True,
            "ip": client_ip,
            "remaining": rem_quota,
            "limit": _guest_daily_limit(),
        }
    return res_dict


class BatchParseIn(BaseModel):
    items: List[str] = []
    account_id: Optional[str] = None
    limit: int = 20


@router.post("/api/video/batch_parse")
def video_batch_parse(b: BatchParseIn) -> Dict[str, Any]:
    """批量解析：每行一个分享文案 / 链接 / aweme_id，逐条串行（带间隔）。"""
    _h()._require_feature("batch_scrape")
    items = [str(x).strip() for x in (b.items or []) if str(x).strip()]
    if not items:
        raise HTTPException(status_code=400, detail="items 不能为空")
    items = items[:max(1, min(int(b.limit or 20), 30))]
    try:
        c, a = _h().client_for(b.account_id)
    except RuntimeError as e:
        raise HTTPException(status_code=409, detail=str(e))
    results: List[Dict[str, Any]] = []
    for raw in items:
        aw = None
        err = None
        aid = ""
        cmd_meta: Dict[str, Any] = {}
        cmd_rc = ""
        cmd_hints: List[str] = []
        match = _resolve_share_match(raw)
        aid = str(getattr(match, "aweme_id", "") or "")
        try:
            if aid:
                # 与 video_detail 同口径: 先本地识别 (?vid=/modal_id/纯数字),
                # 短链域才由统一层展开, 展开结果仍是数字 id 直进 detail。
                aw = c.detail(aid)
            elif str(getattr(match, "kind", "") or "") == "short_url" \
                    or raw.startswith("http"):
                aw = c.detail_by_short_url(raw)
                if isinstance(aw, dict):
                    aid = str(aw.get("aweme_id") or "")
                else:
                    aid = raw[:40]
            elif _looks_like_share_command(raw):
                # 抖音口令: 与单条解析同口径 (纯协议精确解析优先, 标题反查兜底)。
                cmd_aid, cmd_meta = _resolve_share_command(c, raw)
                if cmd_aid:
                    aid = cmd_aid
                    aw = c.detail(cmd_aid)
                else:
                    cmd_rc, fail, _status = _share_command_fail(cmd_meta, raw)
                    err = "；".join(x for x in (fail["error"], fail["hint"]) if x)
                    cmd_hints = [fail["hint"]]
            else:
                err = "无法识别作品 ID"
        except Exception as e:                              # noqa: BLE001
            if isinstance(e, ValueError) \
                    and str(getattr(match, "kind", "") or "") == "short_url":
                # 与 video_detail 同口径: 短链形态异常 -> 结构化文案, 不裸抛。
                err = _detail_fail_text(_share_fail_cl(match, str(e)), "批量解析")
            else:
                err = "%s: %s" % (type(e).__name__, e)
        detail_error = ""
        cmd_brief = cmd_meta.get("command")
        if cmd_brief and not _aweme_usable(aw):
            # 口令已精确翻译出作品、但详情没取到：与单条解析同口径，下发口令给出的
            # 标题/作者/封面并附上失败原因（detail_error），没有详情就不落库。
            detail_error = _command_detail_error(c, str(aid), aw, err, account_id=a.account_id)
            err = None
            aw = _command_only_aweme(str(aid), cmd_brief)
        if isinstance(aw, dict) and aw:
            slim = _h()._slim_aweme(aw)
            # P1-06 批量响应控体: 候选只保留前 3 条 (play_url 仍取 order0)。
            cands = slim.get("play_candidates") or []
            slim["play_candidates"] = cands[:3]
            try:
                if not detail_error:
                    _h()._store().library_upsert_sync(
                        "image_text" if slim.get("has_images") else "video",
                        str(slim.get("aweme_id") or ""),
                        str(slim.get("desc") or ""), slim, "batch_parse")
            except Exception:
                pass
            if cmd_brief:
                slim["command"] = cmd_brief
            if detail_error:
                slim["detail_error"] = detail_error
            from ..parse_media import article_of
            article = article_of(aw)
            if article:
                slim["article"] = article
            results.append({"input": raw, "ok": True, "aweme": slim,
                            "reason_code": None, "hints": [],
                            **_h()._match_brief(match)})
        elif err:
            results.append({"input": raw, "ok": False, "error": err,
                            "reason_code": cmd_rc or str(
                                getattr(match, "reason_code", "") or "unrecognized_input"),
                            "hints": cmd_hints or _match_hints(match)})
        else:
            cl = _classify_detail_fail(c, str(aid or raw[:40]), aw,
                                       account_id=a.account_id)
            results.append({"input": raw, "ok": False,
                            "error": _detail_fail_text(cl, "批量解析"),
                            "reason_code": cl.get("reason_code"),
                            "status_code": cl.get("status_code"),
                            "hints":
                            [str(cl.get("hint") or "").strip()
                             or "请确认作品是否已删除/私密/地区限制，"
                                "或更换账号重试"]})
        time.sleep(0.8)
    ok_cnt = sum(1 for x in results if x["ok"])
    fail_cnt = sum(1 for x in results if not x["ok"])
    try:
        owner_id = str(getattr(a, "owner_id", "") or "")
        if not owner_id:
            owner_id = str(_h()._tenant_scope()[0] or "")
    except Exception:
        owner_id = ""
    _notify(
        owner_id,
        "success" if fail_cnt == 0 else "warn",
        "parse_collect",
        "批量内容解析完成" if fail_cnt == 0 else "批量内容解析完成（含失败项）",
        "共处理 %d 条：成功 %d 条，失败 %d 条" % (len(results), ok_cnt, fail_cnt),
        payload={"count": len(results), "ok": ok_cnt, "failed": fail_cnt,
                 "account_id": getattr(a, "account_id", "")},
    )
    return {"count": len(results),
            "ok": ok_cnt,
            "failed": fail_cnt,
            "results": results}


def _detail_audit_log(payload: Dict[str, Any], account_id: str = "",
                      topic: str = "parse.detail.fail") -> None:
    """同步 def 路由的解析失败审计 (直写 event_log, 与 library_upsert_sync 同锁)。"""
    try:
        st = _h()._store()
        with st._lock:
            cur = st._conn.cursor()
            cur.execute(
                "INSERT INTO event_log(ts,topic,room_id,payload,source,account_id)"
                " VALUES(?,?,?,?,?,?)",
                (time.time(), topic, None,
                 json.dumps(payload, ensure_ascii=False,
                            default=str)[:8000], "parse",
                 str(account_id or "")))
            st._conn.commit()
            cur.close()
    except Exception:                                       # noqa: BLE001
        pass


def _classify_detail_fail(c: Any, aweme_id: str, aw: Any = None,
                          account_id: str = "",
                          audit: bool = True) -> Dict[str, Any]:
    """解析失败的统一归类: 兜底链取证 + parse.detail.fail 审计。

    返回 {"reason_code", "status_code", "status_msg", "hops", "hint", …}。
    上游残留的失败壳 (ok=False / status_code≠0) 优先采信原证据, 不再重复打链。
    """
    cl: Dict[str, Any] = {}
    if isinstance(aw, dict) and (aw.get("ok") is False
                                 or aw.get("status_code") not in (None, 0)):
        sc = aw.get("status_code")
        cl = {
            "reason_code": str(aw.get("reason_code")
                               or ("web_login_invalid" if sc == 8
                                   else "upstream_error")),
            "status_code": sc,
            "status_msg": str(aw.get("status_msg")
                              or aw.get("nil_info") or ""),
            "hops": aw.get("hops") or [],
            "filter_reason": aw.get("filter_reason"),
        }
    elif isinstance(aweme_id, str) and aweme_id.isdigit() \
            and 15 <= len(aweme_id) <= 22:
        cl = _h().awamod._detail_sync_chain(c, aweme_id)
    else:
        cl = {"reason_code": "short_url_unresolved", "status_code": None,
              "status_msg": "", "hops": [], "filter_reason": None,
              "hint": "短链未能展开出有效的 15-22 位 aweme_id；请直接粘贴作品链接或纯数字 ID"}
    cl.setdefault("hint", "")
    try:
        cl["hint"] = _h().awamod.reason_hint(cl.get("reason_code")) or cl.get("hint")
    except Exception:                                    # noqa: BLE001
        pass
    if audit:
        _detail_audit_log({
            "aweme_id": str(aweme_id),
            "reason_code": cl.get("reason_code"),
            "status_code": cl.get("status_code"),
            "status_msg": cl.get("status_msg"),
            "filter_reason": cl.get("filter_reason"),
            "hops": (cl.get("hops") or [])[:6],
        }, account_id=account_id)
    return cl


def _detail_fail_text(cl: Dict[str, Any], stage: str = "") -> str:
    """把归类结果渲染成 502 detail 文案 (含 status_code / reason_code / 指引)。"""
    reason = str(cl.get("reason_code") or "upstream_empty")
    sc = cl.get("status_code")
    sm = str((cl.get("status_msg") or "").strip())
    if reason == _h().awamod._REASON_FILTER and cl.get("filter_reason") is not None:
        return ("作品解析失败：服务端过滤了该作品（reason=%s），"
                "可能已删除、私密、地区限制或账号无权限" % cl.get("filter_reason"))
    parts = ["作品解析失败"] + ([stage] if stage else [])
    parts.append("reason_code=%s" % reason)
    if sc is not None:
        parts.append("status_code=%s" % sc)
    if sm:
        parts.append(sm[:60])
    hint = str((cl.get("hint") or _h().awamod.reason_hint(reason) or "").strip())
    if hint:
        parts.append("建议：%s" % hint)
    return "；".join(parts) + "。"


def _require_aweme(c: Any, aw: Any, aweme_id: str,
                   account_id: str = "") -> Dict[str, Any]:
    """detail() 返回 None 时给出可操作、可分辨根因的 502, 而不是静默回壳。

    抖音 multi_detail 在作品被过滤时返回 ``aweme_details: null`` +
    ``filter_list: [{aweme_id, reason}]``; 常见 reason=8 (不可见/已删除/地区限制)。
    上游空壳 (Janus) / 滑块 / sc=8 登录态失效 都会跑兜底链归类后落审计再回 502。
    """
    if isinstance(aw, dict) and aw:
        # 上游失败痕迹（aweme_async: 非 JSON 空壳 / ok=False / status_code 非 0）不再假装成功，
        # 连同 status_code/status_msg 一起透出，便于分辨签名失效、过滤还是接口下线。
        if aw.get("ok") is False or aw.get("status_code") not in (None, 0):
            cl = _classify_detail_fail(c, aweme_id, aw, account_id=account_id)
            raise HTTPException(status_code=502,
                                detail=_detail_fail_text(cl, "上游接口异常"))
        return aw
    cl = _classify_detail_fail(c, aweme_id, aw, account_id=account_id)
    raise HTTPException(status_code=502, detail=_detail_fail_text(cl))


@router.get("/api/image_text/detail")
def image_text_detail(aweme_id: str, account_id: Optional[str] = None, request: Request = None) -> Dict[str, Any]:
    u = _h()._current_user(request) if request else None
    is_guest = not (u and u.get("id"))
    from ..audit_log import record_audit

    if is_guest:
        from ..guest_quota import get_client_ip, consume_guest_quota
        client_ip = get_client_ip(request)
        ok, quota_msg, rem_quota = consume_guest_quota(request, 1)
        if not ok:
            record_audit(
                user_id="guest", username=f"guest_{client_ip}", role="guest",
                action_group="PARSE", action_name="IMAGE_TEXT_PARSE_BLOCKED",
                target_res=str(aweme_id)[:60], status="BLOCKED",
                details={"reason": quota_msg, "ip": client_ip}, request=request
            )
            raise HTTPException(status_code=429, detail=quota_msg)
    else:
        from ..user_auth import consume_user_quota
        ok, quota_msg, rem_quota = consume_user_quota(u["id"], 1)
        if not ok:
            record_audit(
                user_id=u["id"], username=u["username"], role=u.get("role", "user"),
                action_group="PARSE", action_name="IMAGE_TEXT_PARSE_BLOCKED",
                target_res=str(aweme_id)[:60], status="BLOCKED",
                details={"reason": quota_msg}, request=request
            )
            raise HTTPException(status_code=429, detail=quota_msg)
    used_system_probe = False
    try:
        if is_guest:
            if account_id:
                raise HTTPException(status_code=403, detail="未登录状态下禁止指定托管账号")
            if not _guest_admin_fallback_allowed():
                raise HTTPException(status_code=403, detail="游客解析未启用系统账号兜底，请登录后使用")
            from ..accounts import AccountClient
            a = _system_probe_account(prefer_default=True)
            used_system_probe = True
            c = AccountClient.build(a)
        else:
            try:
                c, a = _h().client_for(account_id)
            except PermissionError as e:
                raise HTTPException(status_code=403, detail=str(e))
            except RuntimeError:
                if account_id:
                    raise
                from ..accounts import AccountClient
                a = _system_probe_account(prefer_default=False)
                used_system_probe = True
                c = AccountClient.build(a)
    except RuntimeError as e:
        raise HTTPException(status_code=409, detail=str(e))
    try:
        aw = c.detail(aweme_id)
    except Exception as e:
        raise HTTPException(status_code=502, detail="%s: %s" % (type(e).__name__, e))
    aw = _h()._require_aweme(c, aw, aweme_id, account_id=a.account_id)
    if not c.is_image_post(aw):
        return {"account": "" if used_system_probe else a.account_id, "is_image_text": False,
                "hint": "该作品不是图文, 走 /api/video/detail"}
    slim = _h()._slim_aweme(aw)
    if not is_guest:
        try:
            _h()._store().library_upsert_sync("image_text", str(aweme_id),
                                         str(slim.get("desc") or ""), slim, "parse")
        except Exception:
            pass
    return {"account": "" if used_system_probe else a.account_id, "is_image_text": True,
            # pick_images 返回 (index, kind, w, h, ext, url) 元组; 前端只认
            # string[], 必须在 API 边界拍平, 不能把元组直接下发。
            "images": _h().parse_media.image_urls_from_pick(c.pick_images(aw)),
            "image_items": _h().parse_media.pick_image_items(aw),
            "aweme": slim}


@router.post("/api/download")
def download_media(body: DownloadIn) -> Dict[str, Any]:
    """把作品媒体（视频 / 图文原图）下载到 out/downloads/<aweme_id>/。

    只允许写这个目录，aweme_id 必须是纯数字，避免路径穿越。
    """
    if not body.aweme_id and not body.short_url:
        raise HTTPException(status_code=400, detail="需要 aweme_id 或 short_url")
    try:
        c, a = _h().client_for(body.account_id)
    except RuntimeError as e:
        raise HTTPException(status_code=409, detail=str(e))
    try:
        aw = (c.detail_by_short_url(body.short_url) if body.short_url
              else c.detail(body.aweme_id))
    except Exception as e:
        raise HTTPException(status_code=502, detail="%s: %s" % (type(e).__name__, e))
    aw = _h()._require_aweme(c, aw, str(body.aweme_id or ""), account_id=a.account_id)
    aid = str(aw.get("aweme_id") or body.aweme_id or "").strip()
    if not aid.isdigit():
        raise HTTPException(status_code=400, detail="aweme_id 非数字，拒绝写入")
    sub = (body.category or aid).strip()
    if not re.match(r"^[0-9A-Za-z_.-]{1,40}$", sub):
        raise HTTPException(status_code=400, detail="category 只允许字母/数字/._-")
    out_dir = Path(__file__).resolve().parent.parent / "out" / "downloads" / sub
    out_dir.mkdir(parents=True, exist_ok=True)
    max_bytes = max(1, int(body.max_mb)) * 1024 * 1024
    slim = _h()._slim_aweme(aw)
    is_img = c.is_image_post(aw)
    kind = (body.kind or "auto").lower()
    if body.images_only:
        kind = "images"
    if kind == "auto":
        kind = "images" if is_img else "video"
    if kind not in ("video", "cover", "audio", "images", "all"):
        raise HTTPException(status_code=400, detail="kind 非法: %s" % kind)
    if kind == "images" and not is_img:
        raise HTTPException(status_code=400, detail="该作品不是图文，不能只下图片")

    files: List[Dict[str, Any]] = []

    def _dl(url: str, name: str, label: str) -> None:
        if not url:
            return
        dst = out_dir / name
        n = c.download(url, str(dst))
        files.append({"kind": label, "file": dst.name, "bytes": n, "url": url})

    try:
        if kind in ("video", "all") and not is_img:
            # 视频：复用播放候选同一排序器 (design §2.6), 默认不超 max_mb；
            # 不再用 download_post_media（它会挑最高码率，22 分钟视频能到 800MB+）。
            v = aw.get("video") or {}
            cands = _h().play_candidates_mod.build(v)
            if not cands:
                raise HTTPException(status_code=502, detail="作品没有可下载的视频地址")
            pick = None
            if body.quality:
                pick = next((x for x in cands
                             if (x.get("gear") or x.get("source")) == body.quality),
                            None)
                if pick is None:
                    raise HTTPException(status_code=400, detail="没有该清晰度: %s" % body.quality)
            else:
                sized = [x for x in cands if int(x.get("size") or 0) > 0]
                pick = next((x for x in sized
                             if int(x.get("size") or 0) <= max_bytes), None)
                if pick is None and not sized:
                    pick = cands[0]          # 服务端没给 data_size：先下，不误报超限
                if pick is None:
                    smallest = sized[0]
                    raise HTTPException(
                        status_code=413,
                        detail="视频体积 %.1f MB 超过上限 %d MB（最小档 %s）；"
                               "可提高 max_mb 或指定 quality"
                               % (smallest["size"] / 1048576.0, body.max_mb,
                                  smallest.get("gear") or smallest.get("source")))
            pick_size = int(pick.get("size") or 0)
            if pick_size > max_bytes:
                raise HTTPException(
                    status_code=413,
                    detail="视频体积 %.1f MB 超过上限 %d MB"
                           % (pick_size / 1048576.0, body.max_mb))
            _dl(str(pick.get("url") or ""), "%s.mp4" % aid,
                str(pick.get("gear") or pick.get("source") or "video"))
        if kind in ("cover", "all"):
            _dl(str(slim.get("cover") or ""), "%s_cover.jpg" % aid, "cover")
        if kind in ("audio", "all"):
            _dl(str((slim.get("music") or {}).get("play_url") or ""),
                "%s_audio.mp3" % aid, "audio")
        if kind in ("images", "all") and is_img:
            files.extend(c.download_post_images(aw, str(out_dir)))
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=502, detail="下载失败: %s: %s" % (type(e).__name__, e))
    if not files:
        raise HTTPException(status_code=502, detail="下载没有产生任何文件（接口返回空）")
    for f in files:
        f["path"] = str((out_dir / str(f.get("file") or "")).resolve())
    return {
        "account": a.account_id,
        "aweme_id": aid,
        "kind": kind,
        "dir": str(out_dir.resolve()),
        "files": files,
        "total_bytes": sum(int(f.get("bytes") or 0) for f in files),
    }

@router.get("/api/media/download_file")
def media_download_file(
    category: str = "parse",
    filename: str = "",
    request: Request = None
) -> FileResponse:
    """允许使用者将服务端已下载好的解析媒体文件通过浏览器直接下载保存到本地计算机"""
    category = (category or "parse").strip()
    if category != "parse":
        u = _h()._current_user(request) if request is not None else _h().get_current_user()
        if not str((u or {}).get("id") or "").strip() or str((u or {}).get("role") or "").strip().lower() == "anonymous":
            raise HTTPException(status_code=401, detail="需要登录")

    # SEC-14: category 严格禁止 . 与路径分隔符；基于 resolve().is_relative_to 彻底杜绝路径穿越
    category = (category or "parse").strip()
    filename = (filename or "").strip()
    if not re.match(r"^[0-9A-Za-z_-]{1,50}$", category) or not re.match(r"^[0-9A-Za-z_.-]{1,120}$", filename) or ".." in filename:
        raise HTTPException(status_code=400, detail="Invalid filename or category")

    base_downloads = (Path(__file__).resolve().parent.parent / "out" / "downloads").resolve()
    out_dir = (base_downloads / category).resolve()
    target = (out_dir / filename).resolve()
    try:
        target.relative_to(base_downloads)
        target.relative_to(out_dir)
    except ValueError:
        raise HTTPException(status_code=403, detail="Access denied")
    if not target.is_file():
        raise HTTPException(status_code=404, detail="File not found")

    ext = target.suffix.lower()
    media_types = {
        ".mp4": "video/mp4",
        ".mp3": "audio/mpeg",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".png": "image/png",
        ".webp": "image/webp",
    }
    media_type = media_types.get(ext, "application/octet-stream")

    return FileResponse(
        str(target),
        filename=filename,
        media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'}
    )


# P3-4 (2026-11-06): proxy_stream 直连 ``client.send`` 绕过了共享池的
# ``_sem`` —— max_concurrent/限流统计对它全部失效。这里给代理流单独设
# 全局并发闸与体量上限 (Content-Length 预检 + 流式累计双闸)。
_PROXY_STREAM_MAX_CONCURRENCY = 8
_PROXY_STREAM_SEM = asyncio.Semaphore(_PROXY_STREAM_MAX_CONCURRENCY)
_PROXY_STREAM_MAX_BYTES = 512 * 1024 * 1024   # 512MB
_PROXY_STREAM_QUEUE_TIMEOUT = 30.0            # 排队等闸超时, 防饿死


_DOUYIN_CDN_DOMAINS: Tuple[str, ...] = (
    ".douyinvod.com", ".douyinpic.com", ".bytegos.com", ".douyincdn.com",
    ".amemv.com", ".volces.com", ".tiktokcdn.com", ".snssdk.com", ".ixigua.com",
)


async def _stream_with_ssrf_guard(
    client,
    url: str,
    headers: Dict[str, str],
    max_hops: int = 5,
    allowed_domains: Optional[Tuple[str, ...]] = None,
):
    """逐跳复检 SSRF 闸（及可选域名白名单）的流式 GET，返回最终一跳的 httpx 流式 Response。

    为什么存在 (2026-11-06 审计 P0-3): 共享连接池 (console/http.py) 固定
    ``follow_redirects=True``，httpx 自动跟随 3xx 时**跳转目标完全不经过
    _host_permissions_ok 复检** —— 攻击者用公网 302 → 169.254.169.254
    即可把云元数据经本端点流回浏览器。这里改为手动逐跳: 每一跳的
    Location (相对地址经 urljoin 解析) 都重新过闸，302/303/307/308
    一视同仁，跳数上限 max_hops (超限/被拒/缺 Location 抛 HTTPException)。
    若指定 ``allowed_domains``，则每一跳同样复检域名白名单，防止 CDN 开放重定向跳出至第三方域名。

    参考实现: console/websearch.py fetch_page 的手动逐跳循环
    (websearch.py:450-455) 是全项目第一处正确的重定向处理；后续应把
    插件 http_get 等同类路径统一收敛到本 helper (本轮范围控制，未动
    websearch.py 与插件路径)。

    调用方持有返回的流式 Response，负责 ``await resp.aclose()``。
    """
    from ..plugin_host import _host_permissions_ok
    cur = url
    for hop in range(max_hops + 1):
        if allowed_domains:
            hop_host = (urlparse(cur).hostname or "").lower()
            if not any(hop_host.endswith(d) or hop_host == d.lstrip(".") for d in allowed_domains):
                raise HTTPException(status_code=400, detail="只允许代理抖音及官方媒体 CDN 资源")
        ok, why = _host_permissions_ok(cur)
        if not ok:
            raise HTTPException(status_code=400, detail="Invalid URL: %s" % why)
        req = client.build_request("GET", cur, headers=headers, timeout=20.0)
        resp = await client.send(req, follow_redirects=False, stream=True)
        if resp.status_code in (301, 302, 303, 307, 308):
            loc = resp.headers.get("location") or ""
            await resp.aclose()
            if not loc:
                raise HTTPException(status_code=502,
                                    detail="Upstream redirect without Location")
            if hop >= max_hops:
                raise HTTPException(status_code=400, detail="Too many redirects")
            # Location 可能是相对地址 (相对当前跳的 path/query) —— 必须
            # urljoin 解析成绝对地址再过闸，否则闸拿到残缺 URL 会误判。
            cur = urljoin(cur, loc)
            continue
        return resp
    raise HTTPException(status_code=400, detail="Too many redirects")


@router.get("/api/media/proxy_stream")
async def media_proxy_stream(
    url: str,
    filename: str = "media_download.mp4",
    request: Request = None
) -> StreamingResponse:
    """直接以流式传输将上游 CDN 资源代理下载至使用者浏览器本地计算机，无需等待服务器落盘"""
    # guest allowed for public douyin cdn media stream

    # SSRF 闸门 (2026-11 加固): 只校验协议前缀等于"完全不设防" ——
    # http://169.254.169.254/latest/meta-data/ (云元数据)、
    # http://127.0.0.1:1635/api/health (本机内部服务)、
    # http://10.x.x.x/ (内网) 全都能被这个接口当"媒体 CDN"代理出去。
    # 这里复用插件宿主已实测的 _host_permissions_ok (拒 localhost / 私网 /
    # loopback / link-local / 保留地址), 不另写一套判定逻辑。
    #
    # 已知限制: 它只挡 **字面 IP** —— 域名解析到内网 (DNS rebinding) 仍可能
    # 穿透, 详见 console/plugin_host.py 里该函数的 docstring。
    from ..plugin_host import _host_permissions_ok
    import urllib.parse
    # SEC-31: 限制仅允许代理抖音及火山引擎官方媒体 CDN 域名，杜绝开放代理（含每一跳重定向）
    parsed_u = urllib.parse.urlparse(url)
    h_domain = (parsed_u.hostname or "").lower()
    if not any(h_domain.endswith(d) or h_domain == d.lstrip(".") for d in _DOUYIN_CDN_DOMAINS):
        raise HTTPException(status_code=400, detail="只允许代理抖音及官方媒体 CDN 资源")
    ok, why = _host_permissions_ok(url)
    if not ok:
        raise HTTPException(status_code=400, detail="Invalid URL: %s" % why)

    from ..session_guard import CANONICAL_WEB_UA as _CDN_UA
    headers = {
        "User-Agent": _CDN_UA,
        "Referer": "https://www.douyin.com/",
    }
    # 用项目自带的异步 HTTP 池 (共享连接池/超时/并发闸), 不要用同步 requests:
    # 同步库会阻塞事件循环, 代理大文件时能把整个 worker 卡死。
    h = _h()._state.get("http") or _h().get_http()
    try:
        client = h.client
    except RuntimeError:      # 池子还没 open (嵌入式/单测直调场景)
        await h.open()
        client = h.client
    # 逐跳 SSRF 校验的流式 GET (2026-11-06 审计 P0-3): 共享连接池固定
    # follow_redirects=True, httpx 自动跟随 3xx 时跳转目标不经过复检 ——
    # 公网 302 → 169.254.169.254 即可把云元数据流回浏览器。改手动逐跳。
    #
    # P3-4: 本端点直连 ``client.send`` 绕过共享池 _sem —— 在这里用独立
    # 信号量把「取上游连接 + 整个流式回传」全程包住, 并加 512MB 体量
    # 双闸 (Content-Length 预检 + 流式累计超限中断)。排队超时防饿死。
    try:
        await asyncio.wait_for(_PROXY_STREAM_SEM.acquire(),
                               timeout=_PROXY_STREAM_QUEUE_TIMEOUT)
    except asyncio.TimeoutError:
        raise HTTPException(status_code=503,
                            detail="媒体代理并发已满 (max %d), 请稍后重试"
                            % _PROXY_STREAM_MAX_CONCURRENCY)
    try:
        upstream = await _h()._stream_with_ssrf_guard(
            client, url, headers, allowed_domains=_DOUYIN_CDN_DOMAINS
        )
        if upstream.status_code >= 400:
            await upstream.aclose()
            raise HTTPException(status_code=upstream.status_code,
                                detail="Upstream media fetch failed")
        try:
            clen = int(upstream.headers.get("content-length") or 0)
        except (TypeError, ValueError):
            clen = 0
        if clen > _PROXY_STREAM_MAX_BYTES:
            await upstream.aclose()
            raise HTTPException(status_code=413,
                                detail="上游媒体超过 %dMB 上限"
                                % (_PROXY_STREAM_MAX_BYTES // (1024 * 1024)))

        async def stream_gen():
            sent = 0
            try:
                async for chunk in upstream.aiter_bytes(chunk_size=65536):
                    if chunk:
                        sent += len(chunk)
                        if sent > _PROXY_STREAM_MAX_BYTES:
                            # 流式累计超限: 中断转发 (响应被截断),
                            # 不能让无上限的上游流把内存/带宽打满。
                            break
                        yield chunk
            finally:
                await upstream.aclose()
                _PROXY_STREAM_SEM.release()

        clean_fn = re.sub(r'[^\w\.-]', '_', filename)
        return StreamingResponse(
            stream_gen(),
            media_type=upstream.headers.get("content-type",
                                            "application/octet-stream"),
            headers={"Content-Disposition": f'attachment; filename="{clean_fn}"'}
        )
    except BaseException:
        # 取流/预检阶段失败: 闸还没交给 stream_gen 释放, 这里必须归还,
        # 否则 8 个失败请求就把代理并发打空 (信号量泄漏)。
        _PROXY_STREAM_SEM.release()
        raise


class LibrarySaveIn(BaseModel):
    kind: str = ""
    items: List[Dict[str, Any]] = []
    source: str = "manual"


@router.get("/api/library/stats")
def library_stats() -> Dict[str, Any]:
    return _h()._store().library_stats()


@router.get("/api/library")
def library_list(kind: Optional[str] = None, q: Optional[str] = None,
                 user: Optional[str] = None, hours: int = 0,
                 limit: int = 100, offset: int = 0,
                 platform: Optional[str] = None) -> Dict[str, Any]:
    since = time.time() - max(0, int(hours)) * 3600 if int(hours or 0) > 0 else None
    rows = _h()._store().library_list(kind, q, limit, offset, since=since, user=user, platform=platform)
    total = _h()._store().library_count(kind, q, since=since, user=user, platform=platform)
    st = _h()._store().library_stats()
    return {"count": len(rows), "items": rows, "offset": offset,
            "limit": limit, "total": total, "platform": platform or "all",
            "total_all": st.get("total"), "by_kind": st.get("by_kind") or {},
            "db_path": st.get("db_path"), "db_bytes": st.get("db_bytes")}


@router.get("/api/library/export")
def library_export(kind: Optional[str] = None) -> StreamingResponse:
    _h()._require_feature("export_csv")
    rows = _h()._store().library_list(kind, None, 100000, 0)
    payload = {"version": 1, "exported_at": time.time(),
               "kind": kind, "count": len(rows), "items": rows}
    data = json.dumps(payload, ensure_ascii=False, default=str)
    return StreamingResponse(
        iter([data]), media_type="application/json; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="douyin_library.json"'})


@router.post("/api/library/import")
async def library_import(body: Dict[str, Any]) -> Dict[str, Any]:
    items = body.get("items") or []
    if not isinstance(items, list):
        raise HTTPException(status_code=400, detail="items 必须是数组")
    # SEC-56: 限制单次导入数量不超过 1000，防止 DoS
    if len(items) > 1000:
        raise HTTPException(status_code=400, detail="单次导入条目数不能超过 1000")
    n = 0
    for it in items:
        if not isinstance(it, dict):
            continue
        payload = it.get("payload") or {}
        if len(json.dumps(payload, ensure_ascii=False, default=str)) > 65536:
            raise HTTPException(status_code=400, detail="单个条目 payload 体积超出限制 (最大 64KB)")
        if not isinstance(it, dict):
            continue
        kind = str(it.get("kind") or "")
        iid = str(it.get("item_id") or "")
        if not kind or not iid:
            continue
        await _h()._store().library_upsert(
            kind, iid, str(it.get("title") or ""),
            it.get("payload") or {}, it.get("source") or "import")
        n += 1
    await _h()._store().flush()
    return {"ok": True, "imported": n}


@router.post("/api/library/clear")
async def library_clear(body: Dict[str, Any]) -> Dict[str, Any]:
    """本地资料库删除/清空 (任务 9)。

    请求体三选一:
      ids=[..]        点选删除 (多选)
      kind='video'    清空某一类别 (confirm 必须 true)
      confirm=true    清空全部 (危险, 必须 confirm)
    返回删除条数与删除后的分类统计。
    """
    ids = body.get("ids")
    kind = str(body.get("kind") or "").strip()
    confirm = _h()._as_bool_or_400(body.get("confirm"), "confirm", False)
    if ids is not None:
        if not isinstance(ids, list):
            raise HTTPException(status_code=400, detail="ids 必须是数组")
        if not confirm:
            raise HTTPException(status_code=400,
                                detail="点选删除需要 confirm=true")
        n = await _h()._store().library_delete_many(ids)
    elif kind:
        if not confirm:
            raise HTTPException(status_code=400, detail="清空需要 confirm=true")
        n = int((_h()._store().library_stats().get("by_kind") or {}).get(kind) or 0)
        await _h()._store().library_clear(kind)
    elif confirm:
        n = int(_h()._store().library_stats().get("total") or 0)
        await _h()._store().library_clear(None)
    else:
        raise HTTPException(status_code=400, detail="传 ids=点选删除, kind+confirm=清空某类, confirm=清空全部")
    await _h()._store().flush()
    return {"ok": True, "deleted": n, "by_kind": _h()._store().library_stats().get("by_kind") or {}}


@router.post("/api/library/save")
async def library_save(b: LibrarySaveIn) -> Dict[str, Any]:
    if not b.kind:
        raise HTTPException(status_code=400, detail="kind 不能为空")
    n = await _h()._store().library_upsert_many(b.kind, b.items, b.source)
    await _h()._store().flush()
    return {"ok": True, "saved": n, "kind": b.kind}


@router.get("/api/library/{rid}")
def library_get(rid: int) -> Dict[str, Any]:
    row = _h()._store().library_get(rid)
    if not row:
        raise HTTPException(status_code=404, detail="记录不存在")
    return row


@router.delete("/api/library/{rid}")
async def library_delete(rid: int) -> Dict[str, Any]:
    deleted = await _h()._store().library_delete(rid)
    if not deleted:
        raise HTTPException(status_code=404, detail="记录不存在或无权删除")
    await _h()._store().log_event("library.delete_one", {"id": rid})
    return {"ok": True, "id": rid}
