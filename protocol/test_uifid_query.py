import os
import json, ssl, urllib.parse, urllib.request, urllib.error, time

U = json.load(open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), r"out\real_urls.json"), encoding="utf-8")) if False else \
  json.load(open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), r"out\real_urls.json"), encoding="utf-8"))
C = json.load(open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), r"out\cookie_parsed.json"), encoding="utf-8"))

uifid_q = sorted(U.get("/aweme/v1/web/page/turn/offline", {}).get("query", {}).get("uifid", []), key=len, reverse=True)
fp_q = sorted(U.get("/aweme/v1/web/page/turn/offline", {}).get("query", {}).get("fp", []), key=len, reverse=True)
ms_q = sorted(U.get("/aweme/v1/web/page/turn/offline", {}).get("query", {}).get("msToken", []), key=len, reverse=True)
print("uifid(q) len=%d" % (len(uifid_q[0]) if uifid_q else 0))
print("uifid(q) = %s" % (uifid_q[0] if uifid_q else "-"))
print("UIFID(cookie) len=%d" % len(C.get("UIFID", "")))
print("match_prefix=%s" % (uifid_q[0][:64] == C.get("UIFID", "")[:64] if uifid_q else False))

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/138.0.0.0 Safari/537.36")
CTX = ssl.create_default_context(); CTX.check_hostname = False; CTX.verify_mode = ssl.CERT_NONE
COOKIE = "; ".join("%s=%s" % (k, v) for k, v in C.items())

BASE = {
    "aid": "6383", "channel": "channel_pc_web", "pc_client_type": "2",
    "pc_libra_divert": "Windows", "version_code": "170400", "version_name": "17.4.0",
    "cookie_enabled": "true", "screen_width": "1707", "screen_height": "1067",
    "browser_language": "zh-CN", "browser_platform": "Win32", "browser_name": "Chrome",
    "browser_version": "138.0.0.0", "browser_online": "true", "engine_name": "Blink",
    "engine_version": "138.0.0.0", "os_name": "Windows", "os_version": "10",
    "cpu_core_num": "20", "device_memory": "31", "platform": "PC", "downlink": "10",
    "effective_type": "4g", "round_trip_time": "50", "support_h265": "1", "support_dash": "1",
    "webid": "7630150606146504226", "device_platform": "webapp",
}

def go(path, tag, extra, aweme="7466446546190276900"):
    q = dict(BASE)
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
            j = json.loads(b.decode("utf-8", "replace"))
            sc = j.get("status_code")
            print("  OK  %-40s sc=%-5s %8dB" % (tag, sc, len(b)))
            if sc == 0:
                a = j.get("aweme_detail") or {}
                if a:
                    print("       desc=%s | author=%s | digg=%s" % (
                        (a.get("desc") or "")[:38],
                        ((a.get("author") or {}).get("nickname") or "")[:14],
                        (a.get("statistics") or {}).get("digg_count")))
            else:
                print("       msg=%s" % str(j.get("status_msg") or "")[:70])
            return j
    except urllib.error.HTTPError as e:
        print("  %-3d %-40s %s" % (e.code, tag, e.read()[:66].decode("utf-8", "replace")))
    except Exception as e:
        print("  EXC %-40s %s" % (tag, e))
    return None

print("\n=== detail：uifid 作为 query 参数 ===")
go("/aweme/v1/web/aweme/detail/", "uifid(query)", {"uifid": uifid_q[0]} if uifid_q else {})
time.sleep(0.6)
go("/aweme/v1/web/aweme/detail/", "uifid+msToken+fp",
   {"uifid": uifid_q[0], "msToken": ms_q[0], "fp": fp_q[0]} if uifid_q else {})
time.sleep(0.6)
# UIFID_TEMP 也试
if "UIFID_TEMP" in C:
    go("/aweme/v1/web/aweme/detail/", "uifid=UIFID_TEMP值", {"uifid": C["UIFID_TEMP"]})

print("\n=== 其它接口带 uifid ===")
time.sleep(0.6)
go("/aweme/v1/web/aweme/post/", "post+uifid",
   {"uifid": uifid_q[0], "sec_user_id": "MS4wLjABAAAA_REDACTED_SEC_UID",
    "max_cursor": 0, "count": 20}, aweme=None)
time.sleep(0.6)
go("/aweme/v1/web/aweme/favorite/", "favorite+uifid",
   {"uifid": uifid_q[0], "max_cursor": 0, "count": 20}, aweme=None)
time.sleep(0.6)
go("/aweme/v1/web/page/turn/offline", "page/turn/offline(复现真实URL)", {"uifid": uifid_q[0]}, aweme=None)