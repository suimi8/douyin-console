# -*- coding: utf-8 -*-
"""msToken 本地格式复刻器（诚实语义版）。

结论先行（证据见 _work/agent_notes/MS_TOKEN_ALGO.md，2026-10-20 实测）：
1. msToken 的值不是由 "ua/timestamp/seed 表" 经过确定性算法算出来的。
   它是一个 base64url 字母表上的均匀随机串：
     - msToken = base64url(N 字节) 无 '=' padding，N = len/4*3；
     - len==184 → 138 字节；len∈{120,124,132,144} → 90/93/99/108 字节；
     - 实测两次服务端下发 token 逐位差异 182/184 → 独立随机；
     - header x-ms-token 与 Set-Cookie msToken 同值（同一次下发双份）。
2. 长度家族 = 服务端按上报 strData 的"环境指纹质量"给的信任等级：
     - 无种子/裸 /web/report      → 132 家族（fresh SDK 沙箱体, ms_algo_net.js A 组）
     - /web/common?ms_appid=6383&msToken=<184种子> + fresh SDK 体 → 144 家族（B 组）
     - 同 URL + 2026-10-15 真 PC 抓包体 → 184 家族（C 组；cache 里 6 天后仍 3/3 复现）
   即：拿到多长由服务端定, 本地算不出 184；184 的来源是真 PC 客户端的 strData 快照。
3. webmssdk.es5.js 1.0.0.20 里没有 msToken 生成器——只有状态机：
     - localStorage['xmst']=token、['xmstr']={"sTm":ms时间戳,"acc":累计行为数}
     - init 时读 xmst → state.msToken（状态 msStatus='asgw'）
     - 轮换：SDK 自建 /web/report 的响应头 x-ms-token 被换写进 xmst（VM 字节码
       _0xd6beea 里可见 `getResponseHeader_` + `x-ms-token` + `msToken` 字符串）。
   6 个本地 SDK 副本（webmssdk/glue/bdms）全部搜不到 '/web/common' 与 'ms_appid'
   字面量——那条 URL 契约属于真实页面(1.0.1.x 家族)的运行时行为。
4. 因此本模块只做两件能诚实做到的事：
     - gen_mstoken(): 发纯 Python 的格式兼容随机 token（等价于页面首访 bootstrap
       的随机 msToken：服务端不校验其值, EVIDENCE_a_bogus.md D 组伪 token 也不拒）；
     - validate()/xmstr_companion(): 供缓存与诊断用。
   想要 184 家族真 token，走 console/mstoken.py 的 cache/http 路径。
"""
from __future__ import annotations

import base64
import secrets
import time
import json

ALPHABET = "-0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ_abcdefghijklmnopqrstuvwxyz"
# 上面是 64 个字符的正确 url-safe base64 变体（'-' '_' 各 1 个）。
# 生成用标准库等价实现, 这里只作展示/校验常量。

OBSERVED_LENGTHS = (132, 144, 184)      # 2026-10-20 实测下发家族
HISTORY_LENGTHS = (120, 124)            # X1_ws_mstoken.md 记录的无种子家族
# 长度⇔裸字节数(标准 base64url, 184 家族无 padding, 其余恰 1 个 '='):
#   120⇔89B, 124⇔92B, 132⇔98B, 144⇔107B, 184⇔138B
# （实测证据: node 沙箱 /web/report 家族的 token 中出现 '=' ——
#   见 _work/agent_notes/MS_TOKEN_ALGO.md §1/§4.4 与探针 ms_algo_test.py。）

STATE_KEYS = ("xmst", "xmstr")          # webmssdk 的 localStorage 镜像键


def gen_mstoken(length: int = 184) -> str:
    """生成格式兼容的随机 msToken。

    length 必须是 4 的倍数（base64 不留 '=' padding 的唯一保证）。
    184 → 138 字节熵 = 1104 bit。实现 = secrets.token_bytes + urlsafe_b64encode。
    """
    if length % 4 != 0 or length <= 0:
        raise ValueError("length 必须是 4 的倍数 (实测家族 120/124/132/144/184)")
    n_bytes = length * 3 // 4
    raw = base64.urlsafe_b64encode(secrets.token_bytes(n_bytes))
    return raw.decode("ascii").rstrip("=")


def validate(token: str) -> dict:
    """只做格式判定：len∈家族、字符集 ⊆ 64 字母表、无 '='/'+'/'/'。"""
    tok = token or ""
    bad = sorted({c for c in tok if c not in ALPHABET})
    return {
        "len": len(tok),
        "charset_ok": not bad,
        "bad_chars": bad if bad else None,
        "len_family_observed": len(tok) in set(OBSERVED_LENGTHS) | set(HISTORY_LENGTHS),
    }


def xmstr_companion(acc_delta: int = 0, s_tms: int | None = None) -> dict:
    """与 xmst 配套的 xmstr 记录 {"sTm": 毫秒时间戳, "acc": 行为计数}。

    webmssdk 在 init 时 `_0xc96f44()` 读它, 行为上报后回写 (Node 沙箱实测
    acc 从 0→8, sTm 一次性刷新为当前毫秒时间戳)。acc 不是 token 请求的契约项。
    """
    return {"sTm": int(s_tms if s_tms is not None else time.time() * 1000),
            "acc": int(acc_delta)}


def describe_cache(path: str) -> dict:
    """读取 console/data/mstoken.json 的诊断摘要（token 全文永不返回）。"""
    try:
        with open(path, "r", encoding="utf-8") as f:
            doc = json.load(f)
    except Exception:
        return {"cached": False}
    tok = doc.get("token") or ""
    return {
        "cached": bool(tok),
        "len": len(tok),
        "format": validate(tok) if tok else None,
        "source": doc.get("source"),
        "head": tok[:6] + "..." if tok else "",
    }


if __name__ == "__main__":            # 自测：不打印完整 token
    samples = [gen_mstoken(184) for _ in range(2)]
    for t in samples:
        v = validate(t)
        print("gen len=%d charset_ok=%s head=[%s...] tail=[...%s]" % (
            v["len"], v["charset_ok"], t[:8], t[-4:]))
    diff = sum(1 for a, b in zip(samples[0], samples[1]) if a != b)
    print("diff_positions/len=%d/%d" % (diff, len(samples[0])))
    print("xmstr=", json.dumps(xmstr_companion(acc_delta=8)))
