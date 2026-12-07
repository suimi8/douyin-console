import os
import json, ssl, time, urllib.parse, urllib.request, urllib.error

C = json.load(open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), r"out\cookie_parsed.json"), encoding="utf-8"))
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/138.0.0.0 Safari/537.36")
CTX = ssl.create_default_context(); CTX.check_hostname = False; CTX.verify_mode = ssl.CERT_NONE
COOKIE = "; ".join("%s=%s" % (k, v) for k, v in C.items())

U = json.load(open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), r"out\real_urls.json"), encoding="utf-8"))
uifid = ""
for p, r in U.items():
    for v in r["query"].get("uifid", []):
        if len(v) > len(uifid):
            uifid = v

BASE = {
    "aid": "6383", "channel": "channel_pc_web", "pc_client_type": "2",
    "pc_libra_divert": "Windows", "version_code": "170400", "version_name": "17.4.0",
    "cookie_enabled": "true", "screen_width": "1707", "screen_height": "1067",
    "browser_language": "zh-CN", "browser_platform": "Win32", "browser_name": "Chrome",
    "browser_version": "138.0.0.0", "browser_online": "true", "engine_name": "Blink",
    "engine_version": "138.0.0.0", "os_name": "Windows", "os_version": "10",
    "cpu_core_num": "20", "device_memory": "31", "platform": "PC", "downlink": "10",
    "effective_type": "4g", "round_trip_time": "50", "webid": "7630150606146504226",
    "device_platform": "webapp", "uifid": uifid,
}

def go(path, tag, extra=None, aweme="7466446546190276900"):
    q = dict(BASE)
    if extra:
        q.update(extra)
    if aweme:
        q["aweme_id"] = aweme
    url = "https://www.douyin.com" + path + "?" + urllib.parse.urlencode(q, safe="|")
    h = {"User-Agent": UA, "Referer": "https://www.douyin.com/", "Origin": "https://www.douyin.com",
         "Cookie": COOKIE, "Accept": "application/json, text/plain, */*",
         "x-tt-passport-csrf-token": C.get("passport_csrf_token", "")}
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=h), timeout=20, context=CTX) as r:
            b = r.read()
            try:
                j = json.loads(b.decode("utf-8", "replace"))
            except Exception:
                print("  %-4s %-40s HTTP %s %dB non-json" % ("200", tag[:40], r.status, len(b)))
                return None
            sc = j.get("status_code")
            mark = "OK " if sc == 0 else "ERR"
            print("  %s %-40s sc=%-5s %8dB %s" % (mark, tag[:40], sc, len(b),
                  "" if sc == 0 else str(j.get("status_msg") or "")[:44]))
            if sc == 0:
                for key in ("aweme_detail", "aweme_details", "aweme_list"):
                    v = j.get(key)
                    if isinstance(v, list) and v:
                        a = v[0].get("aweme_info", v[0]) if isinstance(v[0], dict) else {}
                        print("        -> id=%s desc=%s digg=%s" % (
                            a.get("aweme_id"), (a.get("desc") or "")[:30],
                            (a.get("statistics") or {}).get("digg_count")))
                    elif isinstance(v, dict):
                        print("        -> id=%s desc=%s" % (v.get("aweme_id"), (v.get("desc") or "")[:34]))
            return j
    except urllib.error.HTTPError as e:
        print("  %-4s %-40s %s" % (e.code, tag[:40], e.read()[:52].decode("utf-8", "replace")))
    except Exception as e:
        print("  EXC  %-40s %s" % (tag[:40], e))
    return None

print("=== 正确路径 + uifid（免签尝试） ===")
go("/aweme/v1/web/multi/aweme/detail/", "multi/aweme/detail")
time.sleep(0.6)
go("/aweme/v1/web/multi/aweme/detail/", "multi/detail +aid", {"aid": "6383"})
time.sleep(0.6)
print("\n=== 对照：旧路径 ===")
go("/aweme/v1/web/aweme/detail/", "aweme/detail (旧路径)")
time.sleep(0.6)
print("\n=== 其它免签候选（正确路径族） ===")
for p, extra, tag in [
    ("/aweme/v1/web/notice/count/", None, "notice/count"),
    ("/aweme/v1/web/user/settings/", None, "user/settings"),
    ("/aweme/v1/web/im/user/active/status/", None, "im/user/active/status"),
    ("/aweme/v1/web/solution/resource/list/", {"sol_type": "1"}, "solution/resource/list"),
    ("/aweme/v1/web/page/turn/offline", None, "page/turn/offline"),
    ("/aweme/v1/web/app/installed/", None, "app/installed"),
    ("/aweme/v1/web/im/get/online_feedback/entrance/", None, "im/online_feedback"),
    ("/aweme/v1/web/multi/aweme/detail/", {"item_ids": "7466446546190276900"}, "multi/detail item_ids"),
]:
    go(p, tag, extra, aweme=None)
    time.sleep(0.5)