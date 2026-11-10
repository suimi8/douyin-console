import json, urllib.request, urllib.parse, time, ssl, os

TTWID = "1|uFepjA_Pf0x3U7G1JKSVz3GyrvD0_FLIvnbovY_vJFA|1791478316|865af9a2efaeceed1ba9a8cede61fba56a4f515c2dd13a84baf6690888b4fb94"
WEBID = "7630150606146504226"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/138.0.0.0 Safari/537.36")

ctx = ssl.create_default_context()

COMMON = {
    "device_platform": "web_pc",
    "aid": "6383",
    "channel": "channel_pc_web",
    "pc_client_type": "1",
    "version_code": "190500",
    "version_name": "19.5.0",
    "cookie_enabled": "true",
    "screen_width": "1920",
    "screen_height": "1080",
    "browser_language": "zh-CN",
    "browser_platform": "Win32",
    "browser_name": "Chrome",
    "browser_version": "138.0.0.0",
    "browser_online": "true",
    "engine_name": "Blink",
    "engine_version": "138.0.0.0",
    "os_name": "Windows",
    "os_version": "10",
    "cpu_core_num": "8",
    "device_memory": "8",
    "platform": "PC",
    "downlink": "10",
    "effective_type": "4g",
    "round_trip_time": "50",
    "webid": WEBID,
}

def get(path, extra=None, referer="https://www.douyin.com/", with_ttwid=True):
    q = dict(COMMON)
    if extra:
        q.update(extra)
    qs = urllib.parse.urlencode(q, safe="|")
    url = "https://www.douyin.com" + path + ("&" if "?" in path else "?") + qs
    hdrs = {
        "User-Agent": UA,
        "Referer": referer,
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "zh-CN,zh;q=0.9",
        "Origin": "https://www.douyin.com",
    }
    if with_ttwid:
        hdrs["Cookie"] = "ttwid=%s; s_v_web_id=%s" % (TTWID, WEBID)
    req = urllib.request.Request(url, headers=hdrs, method="GET")
    print("=" * 78)
    print("GET %s" % path)
    print("URL len=%d" % len(url))
    try:
        with urllib.request.urlopen(req, timeout=20, context=ctx) as r:
            body = r.read()
            print("STATUS %s  len=%d" % (r.status, len(body)))
            print("SET-COOKIE: %s" % (r.headers.get("Set-Cookie", "")[:200]))
            try:
                j = json.loads(body.decode("utf-8", "replace"))
                print("status_code=%s" % j.get("status_code"))
                keys = list(j.keys())[:14]
                print("keys=%s" % keys)
                if j.get("status_code") not in (0, None):
                    print("BODY: %s" % json.dumps(j, ensure_ascii=False)[:600])
                else:
                    for k in keys:
                        v = j[k]
                        print("   %-22s %s" % (k, str(v)[:110]))
            except Exception:
                print("RAW: %s" % body[:400])
            return j if body else None
    except urllib.error.HTTPError as e:
        print("HTTPError %s" % e.code)
        print(e.read()[:500])
    except Exception as e:
        print("ERR %s: %s" % (type(e).__name__, e))
    return None

if __name__ == "__main__":
    get("/aweme/v1/web/ab/params/", {"device_platform": "web_pc"})
    time.sleep(1)
    get("/aweme/v1/web/aweme/second/", {"device_platform": "web_pc"})
    time.sleep(1)
    get("/aweme/v1/web/webid/new/", {"device_platform": "web_pc"})
    time.sleep(1)
    get("/aweme/v1/web/notices/", {"device_platform": "web_pc"})