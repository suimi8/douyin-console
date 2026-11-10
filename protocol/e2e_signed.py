"""端到端验证：协议客户端 + a_bogus 签名器"""
import json, os, sys, time, ssl, urllib.parse, urllib.request, urllib.error

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from bogus_bridge import BogusSigner, ms_stub

OUT = os.path.join(HERE, "..", "out")
C = json.load(open(os.path.join(OUT, "cookie_parsed.json"), encoding="utf-8"))
U = json.load(open(os.path.join(OUT, "real_urls.json"), encoding="utf-8"))
uifid = ""
for p, r in U.items():
    for v in r.get("query", {}).get("uifid", []):
        if len(v) > len(uifid):
            uifid = v

BASE = "https://www.douyin.com"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/138.0.0.0 Safari/537.36")
CTX = ssl.create_default_context(); CTX.check_hostname = False; CTX.verify_mode = ssl.CERT_NONE
COOKIE = "; ".join("%s=%s" % (k, v) for k, v in C.items())

COMMON = {
    "aid": "6383", "channel": "channel_pc_web", "pc_client_type": "2",
    "pc_libra_divert": "Windows", "version_code": "170400", "version_name": "17.4.0",
    "cookie_enabled": "true", "screen_width": "1707", "screen_height": "1067",
    "browser_language": "zh-CN", "browser_platform": "Win32", "browser_name": "Chrome",
    "browser_version": "138.0.0.0", "browser_online": "true", "engine_name": "Blink",
    "engine_version": "138.0.0.0", "os_name": "Windows", "os_version": "10",
    "cpu_core_num": "20", "device_memory": "31", "platform": "PC", "downlink": "10",
    "effective_type": "4g", "round_trip_time": "50",
    "webid": "7630150606146504226", "device_platform": "webapp", "uifid": uifid,
}

print("=" * 76)
print("端到端验证：协议客户端 + a_bogus 签名")
print("=" * 76)

t0 = time.time()
sg = BogusSigner()
print("[1] 签名器就绪 %.2fs" % (time.time() - t0))


def call(path, extra=None, sign=True, label=None):
    q = dict(COMMON)
    if extra:
        q.update(extra)
    qs = urllib.parse.urlencode(q, safe="|")
    hdrs = {
        "User-Agent": UA, "Referer": BASE + "/", "Origin": BASE, "Cookie": COOKIE,
        "Accept": "application/json, text/plain, */*",
        "x-tt-passport-csrf-token": C.get("passport_csrf_token", ""),
    }
    note = ""
    if sign:
        t = time.time()
        sig = sg.sign(qs)
        qs2 = qs + "&a_bogus=" + urllib.parse.quote(sig["X-Bogus"], safe="")
        hdrs["X-Bogus"] = sig["X-Bogus"]
        hdrs["X-MS-STUB"] = sig["msStub"]
        hdrs["X-SS-STUB"] = sig["msStub"]
        note = " signed(%.0fms)" % ((time.time() - t) * 1000)
    url = BASE + path + "?" + qs2 if sign else BASE + path + "?" + qs
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=hdrs), timeout=22, context=CTX) as r:
            b = r.read()
            try:
                j = json.loads(b.decode("utf-8", "replace"))
                sc = j.get("status_code")
                print("  %s %-34s sc=%-5s %8dB%s" % ("OK " if sc == 0 else "ERR", (label or path)[:34], sc, len(b), note))
                return j
            except Exception:
                print("  ??  %-34s HTTP %s %dB%s" % (label or path, r.status, len(b), note))
                return None
    except urllib.error.HTTPError as e:
        print("  %-4s %-34s %s%s" % (e.code, (label or path)[:34],
              e.read()[:50].decode("utf-8", "replace"), note))
    except Exception as e:
        print("  EXC  %-34s %s%s" % (label or path, e, note))
    return None


print("\n[2] 免签基线")
call("/aweme/v1/web/multi/aweme/detail/", {"aweme_id": "7466446546190276900"}, sign=False, label="detail(免签)")
time.sleep(0.5)
call("/aweme/v1/web/tab/feed/", {"count": 10}, sign=False, label="feed(免签)")

print("\n[3] 接入签名后")
call("/aweme/v1/web/multi/aweme/detail/", {"aweme_id": "7466446546190276900"}, sign=True, label="detail(签名)")
time.sleep(0.5)
call("/aweme/v1/web/tab/feed/", {"count": 10}, sign=True, label="feed(签名)")
time.sleep(0.5)
r = call("/aweme/v1/web/general/search/single/",
         {"keyword": "\u6296\u97f3", "offset": 0, "count": 20}, sign=True, label="search(签名)")
if r and r.get("status_code") == 0:
    d = r.get("data")
    print("       搜索命中 %s 条", len(d) if isinstance(d, list) else "obj")
time.sleep(0.5)
call("/aweme/v1/web/hot/search/list/", {"detail_list": "1"}, sign=True, label="hot search(签名)")
time.sleep(0.5)
call("/aweme/v1/web/user/profile/other/",
     {"sec_user_id": "MS4wLjABAAAAGuWZCPfCWiYLUsCYB5o4rpYeYXr4XaxgcrRn71oPq_A"},
     sign=True, label="profile(签名)")

print("\n[4] 签名性能")
q = urllib.parse.urlencode(COMMON, safe="|")
ts = []
for _ in range(20):
    t = time.time(); sg.sign(q); ts.append((time.time() - t) * 1000)
ts.sort()
print("   20 次签名: min=%.2fms  p50=%.2fms  p95=%.2fms  max=%.2fms" % (
    ts[0], ts[10], ts[18], ts[-1]))

sg.close()
print("\nDONE")