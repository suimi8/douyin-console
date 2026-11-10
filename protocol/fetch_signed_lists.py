"""
带 x-secsdk-web-signature 的作品/收藏列表获取
=============================================
集成 out/secsdk/douyin_sign.py 的签名实现（6/6 样本验证通过），
补齐 msToken / fp / verifyFp / update_version_code / whale_cut_token 等参数。

用法：python fetch_signed_lists.py "https://v.douyin.com/xxxx/"
"""
import io, json, os, ssl, sys, time, urllib.parse, urllib.request, urllib.error

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, ".."))
OUT = os.path.join(ROOT, "out")
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(OUT, "secsdk"))
from bogus_bridge import BogusSigner
from douyin_sign import web_sign

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/136.0.7103.59 Safari/537.36")
CTX = ssl.create_default_context(); CTX.check_hostname = False; CTX.verify_mode = ssl.CERT_NONE

# 客户端真实请求的完整参数集（从 Chromium 缓存 cache key 还原）
CLIENT = {
    "device_platform": "webapp", "aid": "6383", "channel": "channel_pc_web",
    "pc_client_type": "2", "pc_libra_divert": "Windows",
    "support_h265": "1", "support_dash": "1",
    "webcast_sdk_version": "170400", "webcast_version_code": "170400",
    "version_name": "17.4.0", "cookie_enabled": "true",
    "screen_width": "1707", "screen_height": "1067", "browser_language": "zh-CN",
    "browser_platform": "Win32", "browser_name": "Chrome",
    "browser_version": "136.0.7103.59", "browser_online": "true",
    "engine_name": "Blink", "engine_version": "136.0.7103.59",
    "os_name": "Windows", "os_version": "10", "cpu_core_num": "20",
    "device_memory": "8", "platform": "PC", "downlink": "10",
    "effective_type": "4g", "round_trip_time": "0",
    "whale_cut_token": "", "cut_version": "1", "locate_query": "false",
    "publish_video_strategy_type": "2",
}

HOSTS = ["www-hj.douyin.com", "www.douyin.com"]
SG = None
HDR = {}
SIG = {}


def load():
    global HDR, SIG
    C = json.load(open(os.path.join(OUT, "cookie_parsed.json"), encoding="utf-8"))
    U = json.load(open(os.path.join(OUT, "real_urls.json"), encoding="utf-8"))
    SIG["webid"] = C.get("webid", "7630150606146504226")
    SIG["uifid"] = max((v for r in U.values()
                        for v in (r.get("query", {}) or {}).get("uifid", [])),
                       key=len, default="")
    for p, r in U.items():
        q = r.get("query", {}) or {}
        for k in ("msToken", "verifyFp", "fp"):
            if q.get(k):
                SIG.setdefault(k, q[k][0])
    SIG.setdefault("fp", C.get("s_v_web_id", ""))
    SIG.setdefault("verifyFp", C.get("s_v_web_id", ""))
    HDR = {"User-Agent": UA, "Origin": "https://www.douyin.com",
           "Cookie": "; ".join("%s=%s" % (k, v) for k, v in C.items()),
           "Accept": "application/json, text/plain, */*",
           "Accept-Language": "zh-CN,zh;q=0.9",
           "x-tt-passport-csrf-token": C.get("passport_csrf_token", "")}


def build(host, path, extra, version_code):
    q = dict(CLIENT)
    q["version_code"] = version_code
    q["webid"] = SIG["webid"]
    q["uifid"] = SIG["uifid"]
    for k in ("msToken", "fp", "verifyFp"):
        if SIG.get(k):
            q[k] = SIG[k]
    q.update(extra)
    return "https://%s%s?%s" % (host, path, urllib.parse.urlencode(q, safe="|"))


def fire(url, label, host):
    global SG
    # 顺序要点（对照客户端真实抓包）：
    #   query 原始顺序 = ...msToken, a_bogus, verifyFp, fp, timestamp, x-secsdk-web-signature
    #   1) 先把 a_bogus 拼进 query
    #   2) 再对【含 a_bogus 的完整 query】算 secsdk 签名
    #   3) web_sign 会自己补 timestamp 并追加到 URL 末尾
    qs = url.split("?", 1)[1]
    s = SG.sign(qs)
    base = url.split("?", 1)[0]
    with_ab = base + "?" + qs + "&a_bogus=" + urllib.parse.quote(s["X-Bogus"], safe="")
    # 2) secsdk 签名
    signed, sig, extra = web_sign(with_ab, HDR["Cookie"])
    h = dict(HDR)
    h["Referer"] = "https://%s/" % host
    h["X-Bogus"] = s["X-Bogus"]
    h["X-MS-STUB"] = s["msStub"]
    if sig:
        h["x-secsdk-web-signature"] = sig
        h["x-secsdk-web-expire"] = extra.get("x-secsdk-web-expire", "")
    try:
        with urllib.request.urlopen(urllib.request.Request(signed, headers=h),
                                    timeout=25, context=CTX) as r:
            b = r.read(); code = r.status
    except urllib.error.HTTPError as e:
        b = e.read(); code = e.code
    except Exception as e:
        print("    %-34s EXC %s" % (label, str(e)[:40]))
        return None
    try:
        j = json.loads(b.decode("utf-8", "replace"))
    except Exception:
        msg = b[:60].decode("utf-8", "replace").strip()
        print("    %-34s HTTP%-4s %s" % (label, code, msg[:40]))
        return None
    sc = j.get("status_code")
    lst = j.get("aweme_list") or []
    print("    %-34s HTTP%-4s sc=%-5s %7dB aweme_list=%-3d has_more=%s %s"
          % (label, code, sc, len(b), len(lst), j.get("has_more"),
             "★★打通" if lst else ("%s" % (j.get("status_msg") or "")[:24])))
    return j if lst else None


def resolve_secuid(arg):
    if arg.startswith("MS4w"):
        return arg
    op = urllib.request.build_opener(urllib.request.HTTPSHandler(context=CTX))
    url = arg
    import re
    for _ in range(6):
        try:
            r = op.open(urllib.request.Request(url, headers={"User-Agent": UA}), timeout=15)
            url = r.geturl(); html = r.read().decode("utf-8", "replace")
            for p in (r"sec_uid=([A-Za-z0-9_\-]{30,})", r"/user/([A-Za-z0-9_\-]{30,})"):
                m = re.search(p, url) or re.search(p, html)
                if m:
                    return m.group(1)
        except Exception:
            break
    return None


def dump(tag, j):
    lst = j.get("aweme_list") or []
    print("\n  ══ %s：%d 条 ══" % (tag, len(lst)))
    for a in lst[:10]:
        v = a.get("video") or {}
        pa = v.get("play_addr") or {}
        au = a.get("author") or {}
        print("   %s  %6.1fMB  %s" % (a.get("aweme_id"),
                                       (pa.get("data_size") or 0) / 1048576,
                                       (a.get("desc") or "")[:34]))
        if au.get("nickname"):
            print("        %s" % au["nickname"][:28])
    json.dump(j, open(os.path.join(OUT, "signed_%s.json" % tag), "w", encoding="utf-8"),
              ensure_ascii=False, indent=1)


def main():
    global SG
    arg = sys.argv[1] if len(sys.argv) > 1 else "https://v.douyin.com/3T2MtQ76XPk/"
    load()
    SG = BogusSigner()
    sec = resolve_secuid(arg)
    if not sec:
        print("!! 无法解析 sec_uid")
        SG.close()
        return 1
    print("sec_uid = %s" % sec)
    print("uifid   = %s..." % SIG["uifid"][:40])
    print("msToken = %s..." % SIG.get("msToken", "-")[:40])

    JOBS = [
        ("post", "/aweme/v1/web/aweme/post/", "290100",
         {"sec_user_id": sec, "max_cursor": 0, "locate_item_id": "", "count": 18}),
        ("favorite", "/aweme/v1/web/aweme/favorite/", "170400",
         {"sec_user_id": sec, "max_cursor": 0, "min_cursor": 0, "count": 18}),
        ("mixlist", "/aweme/v1/web/mix/list/", "170400",
         {"sec_user_id": sec, "cursor": 0, "count": 12, "req_from": "channel_pc_web",
          "read_new_mix": "true"}),
        ("listcollection", "/aweme/v1/web/aweme/listcollection/", "170400",
         {"sec_user_id": sec, "max_cursor": 0, "count": 20}),
    ]
    got = {}
    for tag, path, vc, extra in JOBS:
        print("\n【%s】%s  (version_code=%s)" % (tag, path, vc))
        for host in HOSTS:
            url = build(host, path, extra, vc)
            j = fire(url, "%s @%s" % (tag, host), host)
            if j:
                got[tag] = j
                break
            time.sleep(2.5)
    for tag, j in got.items():
        dump(tag, j)
    SG.close()
    print("\n成功: %s" % (list(got.keys()) or "无"))
    return 0


if __name__ == "__main__":
    sys.exit(main())