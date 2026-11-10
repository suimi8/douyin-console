"""设备指纹 (fp / verifyFp) 生成与校验。

格式依据 (F1)
------------
2026-10-21 从本仓库既有账号 (登录态 accounts.json 解密后) 观测到的真实样本:

  * 总长 52, 无 ``|`` 分隔, 以 ``verify_`` 开头;
  * 下划线分段: ``verify_`` + 8 _ 8 _ 4 _ 4 _ 4 _ 12 (段长及下划线位置
    underscores=[6,15,24,29,34,39] 与段长 8/8/4/4/4/12 一一对应);
  * 每段字符均由 [A-Za-z0-9] 以任意比例混排 (样本 7 段 class 分布:
    aaaaaa / aaaaaa0a / AaaaAAA0 / AAa0 / 0a0a / 0AaA / A0aa0AaAaaaa);
  * 同账号观测内 ``fp`` 与 ``verifyFp`` 与 cookie ``s_v_web_id`` 为同一值,
    即 fp == verifyFp (沿用该关系作为随机生成的默认约定)。

生成器严格按该结构随机生成; 校验只看格式 (非空 + 字符集/长度/前缀),
**不对"能通过任何风控检测"做任何承诺** —— 指纹仅影响后续请求参数与登录
风控面。

设备 ID 非密钥
--------------
fp / verifyFp 会出现在请求 URL 参数与 API 响应里, 属设备标识, 可以展示;
但**绝不能把 cookie 凭据值 (sessionid / msToken 等) 填进这两个字段**:
自定义模式 (:func:`validate_custom`) 对凭据值与换行做硬性拦截。
"""
from __future__ import annotations

import re
import secrets
import string
from typing import Any, Dict, Optional, Tuple

# 观测到的段长结构: verify_ + 6 段 (8-8-4-4-4-12)
# 总长 = 前缀(含自带的 1 个下划线) 7 + 段 40 + 段间分隔下划线 5 = 52
GROUP_LENS = (8, 8, 4, 4, 4, 12)
TOTAL_LEN = 7 + sum(GROUP_LENS) + (len(GROUP_LENS) - 1)    # 7 + 40 + 5 = 52
FP_ALPHABET = string.ascii_letters + string.digits          # [A-Za-z0-9]

VERIFY_FP_RE = re.compile(
    r"^verify_[A-Za-z0-9]{8}_[A-Za-z0-9]{8}_[A-Za-z0-9]{4}"
    r"_[A-Za-z0-9]{4}_[A-Za-z0-9]{4}_[A-Za-z0-9]{12}$")

# 仅用于弹窗 placeholder / 文档的格式样例 (非真实凭据)
CANONICAL_EXAMPLE = "verify_xxxxxxxx_xxxxxxxx_xxxx_xxxx_xxxx_xxxxxxxxxxxx"

# cookie 里属于身份/凭据性质的键; 自定义指纹不得包含这些值。
# 不要把 s_v_web_id / ttwid / UIFID 一类**设备 ID**算进来 —— 那类值本来
# 就是合法指纹形态 (观测样本里 verifyFp == s_v_web_id)。
SENSITIVE_COOKIE_KEYS = (
    "sessionid", "sessionid_ss", "sid_tt", "sid_guard",
    "uid_tt", "uid_tt_ss",
    "msToken", "mstoken", "odin_tt",
    "passport_csrf_token", "passport_authlist",
)


def random_fingerprint() -> Tuple[str, str]:
    """按观测格式随机生成 (fp, verifyFp) —— 调用方保证互不相同时再自行区分。

    生成规则 (以观测样本为准, 不凭空发明): ``verify_`` 前缀 + 下划线分隔
    的 8/8/4/4/4/12 六段, 每段从 [A-Za-z0-9] 用 secrets 均匀取字符;
    随机生成时 fp 与 verifyFp 取同一值 (与观测到的 fp=verifyFp 关系一致)。
    """
    segs = [
        "".join(secrets.choice(FP_ALPHABET) for _ in range(n))
        for n in GROUP_LENS
    ]
    value = "verify_" + "_".join(segs)
    return value, value


def is_canonical(value: str) -> bool:
    """是否严格符合观测格式 (verify_ 前缀 + 分段)。"""
    return bool(VERIFY_FP_RE.match(value or ""))


def validate(fp: str, verify_fp: str) -> Tuple[bool, str]:
    """严格格式校验 (非空 + 字符集 + 长度 + verify_ 前缀与分段结构)。

    只校验格式本身, 不要求 fp 与 verifyFp 相同字符串 (结构一致即可)。
    返回 ``(ok, reason)``; ok=False 时 reason 为可直接展示的中文原因。
    """
    for name, v in (("fp", fp), ("verifyFp", verify_fp)):
        if not isinstance(v, str) or not v.strip():
            return False, "%s 为空" % name
        if len(v) != TOTAL_LEN:
            return False, ("%s 长度应为 %d, 实际 %d"
                           % (name, TOTAL_LEN, len(v)))
        if not VERIFY_FP_RE.match(v):
            if not v.startswith("verify_"):
                return False, "%s 必须以 verify_ 开头" % name
            return False, ("%s 分段结构应为 verify_ 后 8/8/4/4/4/12 段, "
                           "且每段只含字母数字下划线" % name)
    return True, ""


def reject_reason_for_cookie_leak(value: str, cookies: Optional[Dict[str, Any]]
                                  ) -> str:
    """自定义值若包含 cookie 凭据值, 返回原因; 否则返回空串。"""
    v = str(value or "")
    if not cookies or not v:
        return ""
    for k in SENSITIVE_COOKIE_KEYS:
        cv = str(cookies.get(k) or "")
        if len(cv) < 12:
            continue
        if cv in v or (len(v) >= 12 and v in cv):
            return ("不能包含 cookie 凭据值 (%s …) —— 指纹字段是对外下发的"
                    "设备 ID, 填入凭据等于把凭据写进请求参数" % k)
    return ""


def validate_custom(fp: str, verify_fp: str,
                    cookies: Optional[Dict[str, Any]] = None
                    ) -> Tuple[bool, str]:
    """自定义模式的硬性校验 (用户希望的形状优先)。

    唯一硬性要求: 非空、不含换行/空白字符、不含 cookie 凭据值。
    不强制观测格式 (用户写自定义形状由用户负责, 风险见模块注释)。
    """
    for name, v in (("fp", fp), ("verifyFp", verify_fp)):
        if not isinstance(v, str) or not v.strip():
            return False, "%s 为空" % name
        if any(ch.isspace() or ch in "\r\n\t" for ch in v):
            return False, ("%s 含空白或换行字符 —— 会被 URL 参数/cookie "
                           "截断, 请去掉" % name)
        reason = reject_reason_for_cookie_leak(v, cookies)
        if reason:
            return False, reason
    return True, ""
