"""
用户作品 / 收藏列表获取
=======================
尝试 4 种路径 × 2 个域名（www.douyin.com / www-hj.douyin.com）：
    /aweme/v1/web/aweme/post/       用户作品
    /aweme/v1/web/aweme/favorite/   用户收藏
    /aweme/v1/web/mix/list/         用户合集
    /aweme/v1/web/user/profile/other/ 主页（基线对照）

之前 www.douyin.com 上被 ArgusSecurityPlugin 拦截，
子代理发现客户端还有 www-hj.douyin.com 备用域名，走 multi 风格路径。

用法：
    python fetch_user_lists.py "https://v.douyin.com/3T2MtQ76XPk/"
    python fetch_user_lists.py MS4wLjABAAAA...
"""
import io, json, os, ssl, sys, time, urllib.parse, urllib.request, urllib.error

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.abspath(os.path.join(HERE, "..", "out"))
sys.path.insert(0, HERE)
from bogus_bridge import BogusSigner

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/136.0.7103.59 Safari/537.36")
CTX = ssl.create_default_context(); CTX.check_hostname = False; CTX.verify_mode = ssl.CERT_NONE

CLIENT_PARAMS = {
    "device_platform": "webapp", "aid": "6383", "channel": "channel_pc_web",
    "pc_client_type": "2", "pc_libra_divert": "Windows",
    "support_h265": "1", "support_dash": "1",
    "webcast_sdk_version": "170400", "webcast_version_code": "170400",
    "version_code": "807000", "version_name": "17.4.0", "cookie_enabled": "true",
    "screen_width": "1707", "screen_height": "1067", "browser_language": "zh-CN",
    "browser_platform": "Win32", "browser_name": "Chrome",
    "browser_version": "136.0.7103.59", "browser_online": "true",
    "engine_name": "Blink", "engine_version": "136.0.7103.59",
    "os_name": "Windows", "os_version": "10", "cpu_core_num": "20",
    "device_memory": "8", "platform": "PC", "downlink": "10",
    "effective_type": "4g", "round_trip_time": "0",
}

HOSTS = ["www.douyin.com", "www-hj.douyin.com"]
SG = None
HDR = {}


def load():
    global HDR
    C = json.load(open(os.path.join(OUT, "cookie_parsed.json"), encoding="utf-8"))
    U = json.load(open(os.path.join(OUT, "real_urls.json"), encoding="utf-8"))
    COMMON["webid"] = C.get("webid", "7630150606146504226")
    COMMON["uifid"] = max((v for r in U.values()
                           for v in (r.get("query", {}) or {}).get("uifid", [])),
                          key=len, default="")
    HDR = {"User-Agent": UA, "Referer": "https://www.douyin.com/", "Origin": "https://www.douyin.com",
           "Cookie": "; ".join("%s=%s" % (k, v) for k, v in C.items()),
           "Accept": "application/json, text/plain, */*",
           "x-tt-passport-csrf-token": C.get("passport_csrf_token", "")}


COMMON = {}


def resolve_secuid(arg):
    """短链 → sec_user_id"""
    if arg.startswith("MS4w"):
        return arg
    print("【0】解析短链 %s" % arg)
    op = urllib.request.build_opener(urllib.request.HTTPSHandler(context=CTX))
    url = arg
    for i in range(6):
        try:
            r = op.open(urllib.request.Request(url, headers={"User-Agent": UA}), timeout=15)
            url = r.geturl()
            html = r.read().decode("utf-8", "replace")
            print("    -> %s" % url[:110])
            import re
            for p in (r"sec_uid=([A-Za-z0-9_\-]{30,})", r"sec_user_id=([A-Za-z0-9_\-]{30,})",
                      r"/user/([A-Za-z0-9_\-]{30,})"):
                m = re.search(p, url) or re.search(p, html)
                if m:
                    print("    sec_uid = %s" % m.group(1))
                    return m.group(1)
        except Exception as e:
            print("    hop%d %s" % (i + 1, str(e)[:50]))
            break
    return None


def call(host, path, extra, label):
    global SG
    q = dict(COMMON)          # webid + uifid（缺 uifid 会报 "Uifid Not Found"）
    q.update(CLIENT_PARAMS)
    q.update(extra)
    qs = urllib.parse.urlencode(q, safe="|")
    s = SG.sign(qs)
    h = dict(HDR)
    h["X-Bogus"] = s["X-Bogus"]; h["X-MS-STUB"] = s["msStub"]
    h["Referer"] = "https://%s/" % host
    url = "https://%s%s?%s&a_bogus=%s" % (host, path, qs, urllib.parse.quote(s["X-Bogus"], safe=""))
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=h),
                                    timeout=20, context=CTX) as r:
            b = r.read()
            code = r.status
    except urllib.error.HTTPError as e:
        b = e.read(); code = e.code
    except Exception as e:
        print("    %-38s EXC %s" % (label, str(e)[:36]))
        return None
    try:
        j = json.loads(b.decode("utf-8", "replace"))
    except Exception:
        msg = b[:56].decode("utf-8", "replace").strip()
        tag = "Argus" if "ArgusSecurity" in msg else ("404" if "Unsupported path" in msg else "非JSON")
        print("    %-38s HTTP%-4s %-8s %s" % (label, code, tag, msg[:34]))
        return None
    sc = j.get("status_code")
    lst = j.get("aweme_list") or []
    print("    %-38s HTTP%-4s sc=%-5s %7dB aweme_list=%d %s"
          % (label, code, sc, len(b), len(lst), "★" if lst else ""))
    return j if lst or sc == 0 else None


def summarize(tag, j):
    lst = j.get("aweme_list") or []
    print("\n  ── %s：%d 条作品 ──" % (tag, len(lst)))
    for a in lst[:8]:
        if not isinstance(a, dict):
            continue
        au = a.get("author") or {}
        v = a.get("video") or {}
        pa = v.get("play_addr") or {}
        print("    %s  %5.1fMB  %s" % (a.get("aweme_id"),
                                       (pa.get("data_size") or 0) / 1048576,
                                       (a.get("desc") or "")[:36]))
        if au.get("nickname"):
            print("         作者: %s" % au["nickname"][:30])
    json.dump(j, open(os.path.join(OUT, "user_%s.json" % tag), "w", encoding="utf-8"),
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
    print("\n" + "=" * 88)
    print("sec_uid = %s" % sec)
    print("=" * 88)

    probes = [
        ("profile", "/aweme/v1/web/user/profile/other/", {"sec_user_id": sec}),
        ("post", "/aweme/v1/web/aweme/post/",
         {"sec_user_id": sec, "max_cursor": 0, "count": 18,
          "locate_query": "false", "publish_video_strategy_type": 2}),
        ("favorite", "/aweme/v1/web/aweme/favorite/",
         {"sec_user_id": sec, "max_cursor": 0, "min_cursor": 0, "count": 18,
          "publish_video_strategy_type": 2}),
        ("mixlist", "/aweme/v1/web/mix/list/",
         {"sec_user_id": sec, "cursor": 0, "count": 12, "req_from": "channel_pc_web"}),
    ]
    got = {}
    for tag, path, extra in probes:
        print("\n【%s】%s" % (tag, path))
        for host in HOSTS:
            j = call(host, path, extra, "%s @%s" % (tag, host))
            if j and j.get("aweme_list"):
                got[tag] = (host, j)
                break
            time.sleep(2.5)
    for tag, (host, j) in got.items():
        summarize(tag, j)
    SG.close()
    print("\n" + "=" * 88)
    print("成功: %s" % (list(got.keys()) or "无"))
    print("=" * 88)
    return 0


if __name__ == "__main__":
    sys.exit(main())