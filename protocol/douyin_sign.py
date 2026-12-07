"""
抖音网页端 x-secsdk-web-signature 纯 Python 复现
================================================
来源: @byted/secsdk-strategy v1.0.42  ->  自定义栈式 VM 字节码 (blob B)
      模块 registToGlobal("webSignUrl", ...)
算法已用 6 组客户端真实请求 100% 验证 (6/6)。

算法:
    parts  = [ k+"="+v  for (k,v) in url.searchParams.entries() ]      # URL 原始顺序
    if "uifid"     not in url: parts.append("uifid="     + uifid)
    if "timestamp" not in url: parts.append("timestamp=" + str(int(time.time())))
    joined = "&".join(parts)

    md_input = uifid + "_" + timestamp + "_" + SALT + "_" + joined
    signature = MD5(md_input).hexdigest()          # 32 位小写十六进制

SALT (VM 字符串表 [39], 硬编码常量):
    A96D855A08C0A9707F8BEF0D9A527E4E

uifid 解析优先级 (VM 00084..00171):
    url.searchParams.uifid | uifid_temp | uifidtemp
    cookie.uifid | UIFID | UIFID_TEMP | UIFIDTEMP
    -> 仍为空则整个签名跳过 (原样返回 URL)
"""
import os
import hashlib
import time
from urllib.parse import urlsplit

SALT = "A96D855A08C0A9707F8BEF0D9A527E4E"
SIGN_KEY = "x-secsdk-web-signature"

# 由 webSign 策略决定需要加签的路径 (VM/strategy 配置, GET+POST 合并)
WEB_SIGN_PATHS = (
    "/aweme/v1/web/aweme/detail/",
    "/aweme/v1/web/aweme/post/",
    "/aweme/v1/web/aweme/favorite/",
    "/aweme/v1/web/aweme/listcollection/",
    "/aweme/v1/web/mix/aweme/",
    "/aweme/v1/web/tab/feed/",
    "/aweme/v1/web/mix/list/",
    "/aweme/v1/web/music/aweme/",
    "/aweme/v1/web/music/list/",
    "/aweme/v1/web/mix/detail/",
    "/aweme/v1/web/mix/listcollection/",
    "/aweme/v1/web/music/detail/",
    "/aweme/v1/web/collects/list/",
    "/aweme/v1/web/collects/video/list/",
)
WEB_SIGN_HOSTS = ("www.douyin.com", "www-hj.douyin.com")

UIFID_PARAM_NAMES = ("uifid", "uifid_temp", "uifidtemp")
UIFID_COOKIE_NAMES = ("uifid", "UIFID", "UIFID_TEMP", "UIFIDTEMP")


def needs_web_sign(url):
    sp = urlsplit(url)
    return sp.hostname in WEB_SIGN_HOSTS and sp.path in WEB_SIGN_PATHS


def resolve_uifid(query_pairs, cookie_dict):
    for n in UIFID_PARAM_NAMES:
        for k, v in query_pairs:
            if k == n and v:
                return v
    for n in UIFID_COOKIE_NAMES:
        if cookie_dict.get(n):
            return cookie_dict[n]
    return ""


def parse_cookie(cookie_str):
    out = {}
    for part in (cookie_str or "").split(";"):
        part = part.strip()
        if not part or "=" not in part:
            continue
        k, v = part.split("=", 1)
        out[k.strip()] = v.strip()
    return out


def split_pairs(raw_query):
    """保留原始顺序与原始编码, 不做任何 re-encode (签名基于线上的原始 query 串)"""
    pairs = []
    for seg in raw_query.split("&"):
        if not seg:
            continue
        k, _, v = seg.partition("=")
        pairs.append((k, v))
    return pairs


def web_sign(url, cookie_str="", now=None, uifid=None):
    """
    返回 (signed_url, signature, headers)
    headers 含 uifid / x-secsdk-web-signature / x-secsdk-web-expire / headers
    """
    sp = urlsplit(url)
    raw_q = sp.query

    # 已带签名 -> 原样返回 (VM 00326..00339)
    for k, _ in split_pairs(raw_q):
        if k == SIGN_KEY:
            return url, None, {}

    cookies = parse_cookie(cookie_str)
    if uifid is None:
        uifid = resolve_uifid(split_pairs(raw_q), cookies)
    if not uifid:
        return url, None, {}

    ts = str(int(now if now is not None else time.time()))

    parts = ["%s=%s" % (k, v) for k, v in split_pairs(raw_q)]
    names = {k for k, _ in split_pairs(raw_q)}
    if "uifid" not in names:
        parts.append("uifid=" + uifid)
    if "timestamp" not in names:
        parts.append("timestamp=" + ts)

    # 已在 query 里的 uifid / timestamp 取其真实值
    kv = dict(split_pairs(raw_q))
    uifid_eff = kv.get("uifid", uifid)
    ts_eff = kv.get("timestamp", ts)

    joined = "&".join(parts)
    md_input = "_".join([uifid_eff, ts_eff, SALT, joined])
    sig = hashlib.md5(md_input.encode("utf-8")).hexdigest()

    base = url.split("?", 1)[0]
    signed = base + "?" + joined + "&" + SIGN_KEY + "=" + sig
    headers = {
        "uifid": uifid_eff,
        SIGN_KEY: sig,
        "x-secsdk-web-expire": ts_eff,
    }
    return signed, sig, headers


if __name__ == "__main__":
    import re, sys

    DATA2 = os.path.expanduser(r"~\AppData\Roaming\douyin\TTNetCache\disk_cache\data_2")
    txt = open(DATA2, "rb").read().decode("latin-1")
    seen = {}
    for m in re.finditer(r"https://[^\s\"\x00]{20,2000}?" + re.escape(SIGN_KEY) + r"=([0-9a-f]{32})", txt):
        seen[m.group(0)] = re.search(re.escape(SIGN_KEY) + r"=([0-9a-f]{32})", m.group(0)).group(1)

    ok = bad = 0
    for u, expected in seen.items():
        # 抓包 URL 已带签名; 先剥离再重算 (函数本身对已签名 URL 原样返回, 与 VM 00326 一致)
        i = u.find("&" + SIGN_KEY)
        clean = u[:i] if i != -1 else u
        ts = re.search(r"[?&]timestamp=(\d+)", clean)
        _, sig, _ = web_sign(clean, now=int(ts.group(1)) if ts else None)
        good = sig == expected
        ok += good
        bad += not good
        print("%-5s %-40s %s" % ("PASS" if good else "FAIL", urlsplit(u).path, u.split("?")[0]))
    print("\n%d/%d PASS" % (ok, ok + bad))
    sys.exit(0 if bad == 0 else 1)