# -*- coding: utf-8 -*-
"""console 层日志统一配置 + 凭据脱敏（AUD-07）。

设计要点
--------
* :func:`setup` 幂等：重复调用不会叠加 handler / filter；级别默认 INFO，
  可由环境变量 ``DY_CONSOLE_LOG_LEVEL`` 覆盖。
* :class:`RedactFilter` 只作用于 ``LogRecord.msg`` 与 ``LogRecord.args``，
  对 ``cookie / sessionid / ticket / authorization / 验证码`` 的值统一
  掩码为 ``***``，**不**输出原文前 N 位。
* :func:`summarize_mapping` / :func:`summarize_payload` 供落盘前的请求
  摘要使用：敏感字段只留**字段名与值长度**，不改变过滤器语义。
"""
from __future__ import annotations

import json
import logging
import os
import re
import threading
from typing import Any, Dict, Mapping

DEFAULT_LEVEL = "INFO"
LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s %(message)s"
LOG_DATEFMT = "%Y-%m-%d %H:%M:%S"
ENV_LEVEL = "DY_CONSOLE_LOG_LEVEL"
ENV_HTTPX_LEVEL = "DY_CONSOLE_HTTPX_LOG_LEVEL"
MASK = "***"
REDACTED_FMT = "<redacted len=%d>"

_SENSITIVE_KEYS = (
    "cookie", "sessionid", "session_id", "ticket", "authorization",
    "secret", "password", "token", "api_key", "webhook_url", "验证码",
    "mstoken", "a_bogus", "x_bogus", "x-bogus", "uifid",
    "x-secsdk-web-signature",
)
_SCALAR_TYPES = (int, float, bool, type(None))
# 验证码在请求体/query 里通常叫 code（单独成词，不误伤 status_code 等）
_ALIAS_KEYS = ("code",)
_KEY_PATTERN = "|".join(
    re.escape(k) for k in sorted(_SENSITIVE_KEYS, key=len, reverse=True))
_KEY_ALT = r"(?P<key>(?<![A-Za-z0-9_\-])code|" + _KEY_PATTERN + r")"

# key[:=value]，兼容 "key": "value" / key='value' / key=value / 验证码：1234
_TEXT_RE = re.compile(
    _KEY_ALT +
    r"(?P<sep>\s*[\"']?\s*[:=：]\s*)"
    r"(?P<val>\"[^\"]*\"|'[^']*'|(?:(?:bearer|basic)\s+)?[^\"'\s,;&)\]}>]+)",
    re.I)
# 表单/query 串（敏感值只保留长度）
_FORM_RE = re.compile(r"(?P<key>[^&=]+?)(?P<sep>=)(?P<val>[^&]*)")
# %-格式化占位符：%(name)s / %s / %r ...（排除 URL 百分号编码如 %3D / %2F / %df）
_POS_RE = re.compile(r"%(?:\((?P<map>[^)]+)\))?[sdfr]")
_PLACEHOLDER_RE = re.compile(r"%(?:\([^)]+\)[sdfr]|[sr]|(?![0-9A-Fa-f]{2})[df])")
# msg 尾部形如 "cookie=" / '"ticket": "' 时，后面的占位符对应敏感值
_TAIL_RE = re.compile(
    _KEY_ALT +
    r"(?P<sep>\s*[\"']?\s*[:=：]\s*)[\"']?$",
    re.I)

_LOCK = threading.Lock()
_configured = False


def is_sensitive_key(key: Any) -> bool:
    """字段名是否属于需脱敏的凭据类别（含验证码别名 ``code``）。"""
    name = str(key).strip().strip("\"'").lower()
    if not name:
        return False
    if "验证码" in str(key) or name in _ALIAS_KEYS:
        return True
    return any(k in name for k in _SENSITIVE_KEYS if k != "验证码")


def redact_text(text: Any) -> str:
    """把文本中敏感 key 对应的值替换为 ``***``（保留 key 与分隔符）。"""
    if not isinstance(text, str):
        text = str(text)

    def _mask(match: "re.Match[str]") -> str:
        # %-格式化占位符交由 args 侧脱敏，避免破坏 getMessage()
        if _PLACEHOLDER_RE.search(match.group("val")):
            return match.group(0)
        return match.group("key") + match.group("sep") + MASK

    try:
        return _TEXT_RE.sub(_mask, text)
    except Exception:                                    # noqa: BLE001
        return MASK


def redact_obj(value: Any) -> Any:
    """递归脱敏任意结构（落盘前用；不改变 :class:`RedactFilter` 语义）。"""
    return _redact_value(value)


def _redact_value(value: Any) -> Any:
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, (bytes, bytearray)):
        try:
            return redact_text(bytes(value).decode("utf-8", "replace"))
        except Exception:                                # noqa: BLE001
            return MASK
    if isinstance(value, Mapping):
        out: Dict[Any, Any] = {}
        for key, val in value.items():
            out[key] = MASK if is_sensitive_key(key) else _redact_value(val)
        return out
    if isinstance(value, (list, tuple)):
        return type(value)(_redact_value(v) for v in value)
    if not isinstance(value, _SCALAR_TYPES):
        try:
            raw = str(value)
            redacted = redact_text(raw)
            if redacted != raw:
                return redacted
        except Exception:                                # noqa: BLE001
            pass
    return value


class RedactFilter(logging.Filter):
    """只处理 ``LogRecord.msg`` 与 ``LogRecord.args`` 的凭据掩码过滤器。"""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            args = record.args
            if isinstance(record.msg, str):
                if isinstance(args, tuple):
                    args = _mask_positional(record.msg, args)
                record.msg = redact_text(record.msg)
            if args:
                record.args = _redact_value(args)
        except Exception:                                # noqa: BLE001
            pass
        return True


def _mask_positional(msg: str, args: tuple) -> tuple:
    """``"cookie=%s" % (value,)``：按占位符位置把敏感值替换为 ``***``。"""
    masked = list(args)
    index = 0
    for match in _POS_RE.finditer(msg):
        if match.group("map"):
            continue
        if index >= len(masked):
            break
        if _TAIL_RE.search(msg[:match.start()]):
            masked[index] = MASK
        index += 1
    return tuple(masked)


def resolve_level(level: Any = None) -> int:
    """解析级别：显式参数 > ``DY_CONSOLE_LOG_LEVEL`` > INFO。"""
    if level is None:
        level = os.environ.get(ENV_LEVEL) or DEFAULT_LEVEL
    if isinstance(level, str):
        text = level.strip().upper()
        if text.isdigit():
            return int(text)
        value = logging.getLevelName(text)
        return value if isinstance(value, int) else logging.INFO
    try:
        return int(level)
    except (TypeError, ValueError):
        return logging.INFO


def setup(level: Any = None) -> int:
    """幂等初始化根日志：格式、级别、脱敏过滤器。返回生效级别。"""
    global _configured
    resolved = resolve_level(level)
    with _LOCK:
        root = logging.getLogger()
        if not root.handlers:
            logging.basicConfig(level=resolved, format=LOG_FORMAT,
                                datefmt=LOG_DATEFMT)
        root.setLevel(resolved)
        httpx_raw = (os.environ.get(ENV_HTTPX_LEVEL) or "").strip()
        httpx_level = resolve_level(httpx_raw) if httpx_raw else logging.WARNING
        for dep_name in ("httpx", "httpcore"):
            dep_lg = logging.getLogger(dep_name)
            dep_lg.setLevel(httpx_level)
            if not any(isinstance(f, RedactFilter) for f in dep_lg.filters):
                dep_lg.addFilter(RedactFilter())
        for logger_name in (
            "", "uvicorn", "uvicorn.error", "uvicorn.access", "httpx", "httpcore",
        ):
            lg = logging.getLogger(logger_name) if logger_name else root
            for handler in list(lg.handlers):
                if not any(isinstance(f, RedactFilter) for f in handler.filters):
                    handler.addFilter(RedactFilter())
        _configured = True
    return resolved


def install_redact_filter(level: Any = None) -> int:
    """安装凭据脱敏过滤器（setup 的显式语义别名，幂等）。"""
    return setup(level)


configure_logging = setup


def summarize_mapping(data: Any, preview: int = 48) -> Dict[str, str]:
    """映射摘要：敏感字段只留字段名与值长度，其余值脱敏后截断。"""
    out: Dict[str, str] = {}
    try:
        items = dict(data or {}).items()
    except (TypeError, ValueError):
        return out
    for key, value in items:
        name = str(key)
        if is_sensitive_key(name):
            out[name] = REDACTED_FMT % len(str(value))
        else:
            out[name] = redact_text(str(value))[:preview]
    return out


def _summarize_nested(value: Any, depth: int = 0, max_depth: int = 20) -> Any:
    # SEC-58: 增加递归深度限制，杜绝深层嵌套报文引发的 RecursionError
    if depth >= max_depth:
        return "<...max_depth...>"
    if isinstance(value, Mapping):
        out: Dict[str, Any] = {}
        for key, val in value.items():
            name = str(key)
            out[name] = (REDACTED_FMT % len(str(val))
                         if is_sensitive_key(name)
                         else _summarize_nested(val, depth + 1, max_depth))
        return out
    if isinstance(value, (list, tuple)):
        return [_summarize_nested(v, depth + 1, max_depth) for v in value]
    if isinstance(value, str):
        return redact_text(value)
    return value


def summarize_payload(payload: Any, limit: int = 500) -> str:
    """请求 body 摘要：JSON 走结构化脱敏，表单串只留敏感值长度。"""
    if payload is None:
        return "len=0"
    if isinstance(payload, (bytes, bytearray)):
        payload = bytes(payload).decode("utf-8", "replace")
    if isinstance(payload, (dict, list, tuple)):
        text = json.dumps(_summarize_nested(payload), ensure_ascii=False,
                          default=str)
        return text[:limit]
    text = str(payload)
    parsed = _try_json(text)
    if parsed is not None:
        text = json.dumps(_summarize_nested(parsed), ensure_ascii=False,
                          default=str)
    elif "=" in text and "&" in text:
        text = _summarize_form(text)
    else:
        text = redact_text(text)
    return text[:limit]


def _try_json(text: str) -> Any:
    stripped = text.strip()
    if not stripped or stripped[0] not in "[{":
        return None
    try:
        parsed = json.loads(stripped)
    except (ValueError, TypeError):
        return None
    return parsed if isinstance(parsed, (dict, list)) else None


def _summarize_form(text: str) -> str:
    parts = []
    for match in _FORM_RE.finditer(text):
        key = match.group("key")
        val = match.group("val")
        if is_sensitive_key(key):
            parts.append("%s=%s" % (key, REDACTED_FMT % len(val)))
        else:
            parts.append("%s=%s" % (key, redact_text(val)))
    return "&".join(parts) if parts else redact_text(text)