"""
真实业务 ID 采集器
==================
从 feed / profile / 评论 等已可用接口的响应里，挖出真实的
mix_id / music_id / series_id / album_id / aweme_id 等业务 ID，
供 infer_params.py 第二轮使用。

不发额外的大批量请求，只请求 4-5 个已验证可用的接口。
"""
import io, json, os, ssl, sys, time, urllib.parse, urllib.request

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.abspath(os.path.join(HERE, "..", "out"))
sys.path.insert(0, HERE)
from bogus_bridge import BogusSigner

SEC = "MS4wLjABAAAAGuWZCPfCWiYLUsCYB5o4rpYeYXr4XaxgcrRn71oPq_A"
BASE = "https://www.douyin.com"
CTX = ssl.create_default_context(); CTX.check_hostname = False; CTX.verify_mode = ssl.CERT_NONE
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/138.0.0.0 Safari/537.36")
COMMON = {"aid": "6383", "channel": "channel_pc_web", "pc_client_type": "2",
          "pc_libra_divert": "Windows", "version_code": "170400", "version_name": "17.4.0",
          "cookie_enabled": "true", "screen_width": "1707", "screen_height": "1067",
          "browser_language": "zh-CN", "browser_platform": "Win32", "browser_name": "Chrome",
          "browser_version": "138.0.0.0", "browser_online": "true", "engine_name": "Blink",
          "engine_version": "138.0.0.0", "os_name": "Windows", "os_version": "10",
          "cpu_core_num": "20", "device_memory": "31", "platform": "PC", "downlink": "10",
          "effective_type": "4g", "round_trip_time": "50",
          "webid": "7630150606146504226", "device_platform": "webapp"}

SG = None


def load_hdr():
    C = json.load(open(os.path.join(OUT, "cookie_parsed.json"), encoding="utf-8"))
    U = json.load(open(os.path.join(OUT, "real_urls.json"), encoding="utf-8"))
    COMMON["uifid"] = max((v for r in U.values()
                           for v in r.get("query", {}).get("uifid", [])), key=len, default="")
    return {"User-Agent": UA, "Referer": BASE + "/", "Origin": BASE,
            "Cookie": "; ".join("%s=%s" % (k, v) for k, v in C.items()),
            "Accept": "application/json, text/plain, */*",
            "x-tt-passport-csrf-token": C.get("passport_csrf_token", "")}


def get(hdr, path, extra=None):
    global SG
    q = dict(COMMON)
    if extra:
        q.update(extra)
    qs = urllib.parse.urlencode(q, safe="|")
    s = SG.sign(qs)
    h = dict(hdr); h["X-Bogus"] = s["X-Bogus"]; h["X-MS-STUB"] = s["msStub"]
    url = BASE + path + "?" + qs + "&a_bogus=" + urllib.parse.quote(s["X-Bogus"], safe="")
    with urllib.request.urlopen(urllib.request.Request(url, headers=h), timeout=20, context=CTX) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def walk(obj, sink, depth=0):
    """递归收集所有非空标量，按 key 名归档"""
    if depth > 14:
        return
    if isinstance(obj, dict):
        for k, v in obj.items():
            if isinstance(v, (str, int)) and v not in ("", 0, None):
                if k in sink or k.endswith("_id") or k.endswith("Id"):
                    sink.setdefault(k, set())
                    if isinstance(sink[k], set):
                        sink[k].add(str(v))
            else:
                walk(v, sink, depth + 1)
    elif isinstance(obj, list):
        for it in obj[:60]:
            walk(it, sink, depth + 1)


def main():
    global SG
    hdr = load_hdr()
    SG = BogusSigner()
    ids = {}
    print("采集真实业务 ID …\n")

    # 1) feed —— aweme_list 在顶层，不在 data 下
    try:
        j = get(hdr, "/aweme/v1/web/tab/feed/", {"count": 20})
        lst = j.get("aweme_list") or j.get("data") or []
        if isinstance(lst, dict):
            lst = lst.get("aweme_list") or []
        n = 0
        for a in lst:
            if not isinstance(a, dict):
                continue
            a = a.get("aweme_info") or a
            if a.get("aweme_id"):
                ids.setdefault("aweme_id", set()).add(str(a["aweme_id"]))
                n += 1
            mix = a.get("mix_info") or {}
            if mix.get("mix_id"):
                ids.setdefault("mix_id", set()).add(str(mix["mix_id"]))
            if mix.get("mix_name"):
                ids.setdefault("mix_name", set()).add(str(mix["mix_name"]))
            mu = a.get("music") or {}
            if mu.get("mid"):
                ids.setdefault("music_id", set()).add(str(mu["mid"]))
            if a.get("series_id"):
                ids.setdefault("series_id", set()).add(str(a["series_id"]))
            if a.get("aweme_type") == 68:            # 图文
                ids.setdefault("image_aweme", set()).add(str(a.get("aweme_id")))
            for ia in (a.get("images") or []):
                if isinstance(ia, dict) and ia.get("album_id"):
                    ids.setdefault("album_id", set()).add(str(ia["album_id"]))
        print("  feed: %d 条视频, has_more=%s" % (n, j.get("has_more")))
    except Exception as e:
        print("  feed 失败:", str(e)[:50])
    time.sleep(3)

    # 2) profile —— 拿用户自己的合集
    try:
        j = get(hdr, "/aweme/v1/web/user/profile/other/", {"sec_user_id": SEC})
        walk(j, ids)
        print("  profile ok")
    except Exception as e:
        print("  profile 失败:", str(e)[:50])
    time.sleep(3)

    # 3) series/list —— 真实 series_id 来源
    try:
        j = get(hdr, "/aweme/v1/web/series/list/",
                {"sec_user_id": SEC, "cursor": 0, "count": 20})
        walk(j, ids)
        print("  series/list ok")
    except Exception as e:
        print("  series/list 失败:", str(e)[:50])

    SG.close()
    out = {}
    print("\n采集结果:")
    for k in sorted(ids):
        v = ids[k]
        if isinstance(v, set):
            out[k] = sorted(v)
            print("  %-18s x%-4d %s" % (k, len(v), sorted(v)[:4]))
    json.dump(out, open(os.path.join(OUT, "real_ids.json"), "w", encoding="utf-8"),
              ensure_ascii=False, indent=1)
    print("\n-> out/real_ids.json")


if __name__ == "__main__":
    main()