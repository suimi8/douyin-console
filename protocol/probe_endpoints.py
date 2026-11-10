import json, urllib.request, urllib.parse, time, ssl, sys, os, re

TTWID = "1|uFepjA_Pf0x3U7G1JKSVz3GyrvD0_FLIvnbovY_vJFA|1791478316|865af9a2efaeceed1ba9a8cede61fba56a4f515c2dd13a84baf6690888b4fb94"
WEBID = "7630150606146504226"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/138.0.0.0 Safari/537.36")
ctx = ssl.create_default_context()
ctx.check_hostname = False
ctx.verify_mode = ssl.CERT_NONE

COMMON = {
    "device_platform": "web_pc", "aid": "6383", "channel": "channel_pc_web",
    "pc_client_type": "1", "version_code": "190500", "version_name": "19.5.0",
    "cookie_enabled": "true", "screen_width": "1920", "screen_height": "1080",
    "browser_language": "zh-CN", "browser_platform": "Win32",
    "browser_name": "Chrome", "browser_version": "138.0.0.0",
    "browser_online": "true", "engine_name": "Blink", "engine_version": "138.0.0.0",
    "os_name": "Windows", "os_version": "10", "cpu_core_num": "8",
    "device_memory": "8", "platform": "PC", "downlink": "10",
    "effective_type": "4g", "round_trip_time": "50", "webid": WEBID,
}

COOKIE = "ttwid=%s; s_v_web_id=%s" % (TTWID, WEBID)


def probe(path, extra=None, method="GET", body=None):
    q = dict(COMMON)
    if extra:
        q.update(extra)
    qs = urllib.parse.urlencode(q, safe="|")
    sep = "&" if "?" in path else "?"
    url = "https://www.douyin.com" + path + sep + qs
    hdrs = {
        "User-Agent": UA, "Referer": "https://www.douyin.com/", "Cookie": COOKIE,
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "zh-CN,zh;q=0.9",
        "Origin": "https://www.douyin.com",
    }
    data = None
    if method == "POST":
        hdrs["Content-Type"] = "application/json;charset=UTF-8"
        data = json.dumps(body or {}).encode()
    req = urllib.request.Request(url, headers=hdrs, data=data, method=method)
    r = {"path": path, "method": method}
    try:
        with urllib.request.urlopen(req, timeout=18, context=ctx) as resp:
            b = resp.read()
            r["status"] = resp.status
            r["len"] = len(b)
            try:
                j = json.loads(b.decode("utf-8", "replace"))
                r["status_code"] = j.get("status_code")
                r["keys"] = list(j.keys())[:8]
                r["ok"] = (j.get("status_code") == 0)
            except Exception:
                r["ok"] = False
                r["raw"] = b[:120].decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        r["status"] = e.code
        r["raw"] = e.read()[:120].decode("utf-8", "replace")
        r["ok"] = False
    except Exception as e:
        r["status"] = 0
        r["raw"] = "%s: %s" % (type(e).__name__, e)
        r["ok"] = False
    return r


TARGETS = [
    ("/aweme/v1/web/ab/params/", "GET", None, None),
    ("/aweme/v1/web/aweme/second/", "POST", {"aweme_list": [], "cursor": 0, "count": 10}, None),
    ("/aweme/v1/web/general/search/single/", "GET", {"keyword": "\u4e4c\u59ac\u4e00", "offset": 0, "count": 10}, None),
    ("/aweme/v1/web/general/search/sug/", "GET", {"keyword": "\u4e4c\u59ac\u4e00"}, None),
    ("/aweme/v1/web/user/profile/other/", "GET", {"sec_user_id": "MS4wLjABAAAAGuWZCPfCWiYLUsCYB5o4rpYeYXr4XaxgcrRn71oPq_A"}, None),
    ("/aweme/v1/web/aweme/detail/", "GET", {"aweme_id": "7466446546190276900"}, None),
    ("/aweme/v1/web/notice/count/", "GET", None, None),
    ("/aweme/v1/web/notice/", "GET", None, None),
    ("/aweme/v1/web/hot/search/list/", "GET", {"detail_list": "1"}, None),
    ("/aweme/v1/web/module/feed/", "GET", {"count": 10}, None),
    ("/aweme/v1/web/tab/feed/", "GET", {"count": 10}, None),
    ("/aweme/v1/web/aweme/post/", "GET", {"sec_user_id": "MS4wLjABAAAAGuWZCPfCWiYLUsCYB5o4rpYeYXr4XaxgcrRn71oPq_A", "count": 10}, None),
    ("/aweme/v1/web/aweme/like/", "GET", None, None),
    ("/aweme/v1/web/user/followings/", "GET", {"sec_user_id": "MS4wLjABAAAAGuWZCPfCWiYLUsCYB5o4rpYeYXr4XaxgcrRn71oPq_A", "count": 10}, None),
    ("/aweme/v1/web/aweme/comment/list/", "GET", {"aweme_id": "7466446546190276900", "count": 10}, None),
    ("/aweme/v1/web/favorite/aweme/list/", "GET", {"max_cursor": 0, "count": 10}, None),
    ("/aweme/v1/web/ttregion/get_store_idc/", "GET", None, None),
    ("/aweme/v1/web/get_domains/v4/", "GET", None, None),
    ("/aweme/v1/web/im/user/info/", "GET", None, None),
    ("/aweme/v1/web/im/initmatrix/", "GET", None, None),
    ("/aweme/v1/web/service/settings/v3/", "GET", None, None),
    ("/aweme/v2/web/wallet/bundle/", "GET", None, None),
    ("/aweme/v1/web/passport/web/logout/", "GET", None, None),
]

if __name__ == "__main__":
    res = []
    for path, m, extra, body in TARGETS:
        r = probe(path, extra, m, body)
        res.append(r)
        flag = "OK " if r.get("ok") else "FAIL"
        print("%s %-4s %-48s st=%-4s sc=%-6s len=%-8s %s" % (
            flag, m, path[:48], r.get("status"), r.get("status_code"),
            r.get("len", "-"), (r.get("raw") or "")[:70]))
        time.sleep(0.7)
    ok = [r for r in res if r.get("ok")]
    print("\n%d/%d endpoints returned status_code=0 without signature" % (len(ok), len(res)))
    out = r"D:\Downloads\抖音逆向\out\probe_results.json"
    os.makedirs(os.path.dirname(out), exist_ok=True)
    json.dump(res, open(out, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print("saved %s" % out)