# -*- coding: utf-8 -*-
"""布尔入参的兼容式严格解析（ADR-B / GATE-2）。

``bool("false")`` 在 Python 里是 ``True`` —— 这正是「字符串 false 被当成
真发许可」的根因。本模块在**不破坏现网调用习惯**的前提下收紧解析：

* JSON ``true``/``false``、``1``/``0``：原值返回；
* 字符串 ``"true"``/``"false"``（大小写不敏感、去首尾空白）、
  ``"1"``/``"0"``：转为对应布尔（``"false"`` → **False**）；
* ``None``/缺省：取调用方给定的 ``default``；
* 其余（``"yes"``/``"on"``/``"fals"``/``2``/对象/浮点）：抛
  ``ValueError``，文案含字段名，由 API 层转 400。

设计取舍见 ``design.md`` ADR-B：不用 ``StrictBool``，因为它会把现网
大量合法的 ``"false"``/``"0"`` 字符串调用方一并打成 422。
"""
from __future__ import annotations

from typing import Any, Callable

_TRUE_TOKENS = frozenset(("true", "1"))
_FALSE_TOKENS = frozenset(("false", "0"))


def as_bool(value: Any, field: str, default: bool) -> bool:
    """把 ``value`` 严格解析为布尔；非法值抛含 ``field`` 的 ValueError。"""
    if value is None:
        return bool(default)
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        if value == 1:
            return True
        if value == 0:
            return False
        raise ValueError("%s 需为布尔值" % field)
    if isinstance(value, str):
        token = value.strip().lower()
        if token in _TRUE_TOKENS:
            return True
        if token in _FALSE_TOKENS:
            return False
    raise ValueError("%s 需为布尔值" % field)


def bool_parser(field: str, default: bool) -> Callable[[Any], bool]:
    """构造 Pydantic ``BeforeValidator`` 可用的解析函数。"""

    def _parse(value: Any) -> bool:
        return as_bool(value, field, default)

    return _parse