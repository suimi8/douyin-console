"""
接口参数补全器
==============
对返回"参数不合法"(sc=5/8) 的接口，逐个尝试候选参数，
找出哪个参数能改变 status_code，从而确定每个接口的必需参数。

用法：
    python fill_params.py survey   # 只扫描，列出待补参数的接口
    python fill_params.py probe    # 扫描 + 自动试参，输出结果
"""
import io, json, os, ssl, sys, time, urllib.parse, urllib.request, urllib.error

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.abspath(os.path.join(HERE, "..", "out"))
sys.path.insert(0, HERE)
from bogus_bridge import BogusSigner

BASE = "https://www.douyin.com"
CTX = ssl.create_default_context(); CTX.check_hostname = False; CTX.verify_mode = ssl.CERT_NONE
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/138.0.0.0 Safari/537.36")
SEC = "MS4wLjABAAAAGuWZCPfCWiYLUsCYB5o4rpYeYXr4XaxgcrRn71oPq_A"
AID = "7466446546190276900"

COMMON = {"aid": "6383", "channel": "channel_pc_web", "pc_client_type": "2",
          "pc_libra_divert": "Windows", "version_code": "170400", "version_name": "17.4.0",
          "cookie_enabled": "true", "screen_width": "1707", "screen_height": "1067",
          "browser_language": "zh-CN", "browser_platform": "Win32", "browser_name": "Chrome",
          "browser_version": "138.0.0.0", "browser_online": "true", "engine_name": "Blink",
          "engine_version": "138.0.0.0", "os_name": "Windows", "os_version": "10",
          "cpu_core_num": "20", "device_memory": "31", "platform": "PC", "downlink": "10",
          "effective_type": "4g", "round_trip_time": "50",
          "webid": "7630150606146504226", "device_platform": "webapp"}

# 候选参数库：(name, value)
CANDIDATES = [
    ("aweme_id", AID), ("item_id", AID), ("aweme_ids", AID),
    ("sec_user_id", SEC), ("sec_uid", SEC), ("user_id", SEC),
    ("cursor", "0"), ("max_cursor", "0"), ("count", "20"), ("offset", "0"), ("page", "1"),
    ("keyword", "\u6296\u97f3"), ("search_id", ""), ("search_source", "normal_search"),
    ("query_correct_type", "1"), ("is_filter_search", "0"),
    ("group_id", "0"), ("mix_id", "0"), ("collection_id", "0"), ("folder_id", "0"),
    ("cate_id", "0"), ("type", "0"), ("tab", "0"), ("tab_id", "0"),
    ("room_id", "0"), ("web_rid", "0"), ("live_id", "0"),
    ("music_id", "0"), ("sound_id", "0"), ("challenge_id", "0"),
    ("comment_id", "0"), ("reply_id", "0"), ("reply_to_reply_id", "0"),
    ("status", "0"), ("state", "0"), ("action_type", "0"), ("scene", "0"),
    ("device_id", "0"), ("install_id", "0"), ("iid", "0"),
    ("from_group_id", ""), ("source", "0"), ("from", "0"),
    ("detail_list", "1"), ("need_fields", "1"), ("with_sound", "1"),
    ("publish_video_strategy_type", "2"), ("verify_mark", "0"),
]


def load_ctx():
    C = json.load(open(os.path.join(OUT, "cookie_parsed.json"), encoding="utf-8"))
    U = json.load(open(os.path.join(OUT, "real_urls.json"), encoding="utf-8"))
    uf = max((v for r in U.values() for v in r.get("query", {}).get("uifid", [])), key=len, default="")
    COMMON["uifid"] = uf
    hdr = {"User-Agent": UA, "Referer": BASE + "/", "Origin": BASE,
           "Cookie": "; ".join("%s=%s" % (k, v) for k, v in C.items()),
           "Accept": "application/json, text/plain, */*",
           "x-tt-passport-csrf-token": C.get("passport_csrf_token", "")}
    return hdr


SG = None


def call(hdr, path, extra=None):
    global SG
    q = dict(COMMON)
    if extra:
        q.update(extra)
    qs = urllib.parse.urlencode(q, safe="|")
    s = SG.sign(qs)
    h = dict(hdr); h["X-Bogus"] = s["X-Bogus"]; h["X-MS-STUB"] = s["msStub"]
    url = BASE + path + "?" + qs + "&a_bogus=" + urllib.parse.quote(s["X-Bogus"], safe="")
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=h), timeout=15, context=CTX) as r:
            b = r.read()
            try:
                j = json.loads(b.decode("utf-8", "replace"))
                return j.get("status_code"), len(b), str(j.get("status_msg") or "")[:40]
            except Exception:
                return None, len(b), "NONJSON"
    except urllib.error.HTTPError as e:
        t = e.read()[:80].decode("utf-8", "replace")
        if "ArgusSecurity" in t:
            return "ARGUS", 0, "Argus"
        if "Unsupported path" in t:
            return "NO_PATH", 0, "Janus无路由"
        return e.code, 0, t.strip()[:40]
    except Exception as e:
        return "EXC", 0, str(e)[:30]


def endpoints():
    p = os.path.join(HERE, "..", "douyin_pc_api_paths.txt")
    return [l.strip() for l in io.open(p, encoding="utf-8") if l.strip().startswith("/aweme/v1/web/")]


def survey(hdr, delay=0.18):
    global SG
    SG = BogusSigner()
    buckets, detail = {}, []
    for i, ep in enumerate(endpoints()):
        sc, n, msg = call(hdr, ep)
        key = "OK" if sc == 0 else ("SC%d" % sc if isinstance(sc, int) else str(sc))
        buckets[key] = buckets.get(key, 0) + 1
        detail.append({"path": ep, "sc": sc, "bytes": n, "msg": msg})
        time.sleep(delay)
    SG.close()
    return buckets, detail


def probe(hdr, targets, delay=0.18):
    """对每个 sc=5/8 的接口，逐一试候选参数"""
    global SG
    SG = BogusSigner()
    results = []
    for t in targets:
        base_sc = t["sc"]
        found = {}
        for name, val in CANDIDATES:
            sc, n, msg = call(hdr, t["path"], {name: val})
            if sc != base_sc:
                found[name] = {"sc": sc, "bytes": n, "msg": msg}
            time.sleep(delay)
        results.append({"path": t["path"], "base_sc": base_sc, "changes": found})
        mark = ("✅ " + ", ".join("%s->%s" % (k, v["sc"]) for k, v in found.items())) if found else "—"
        print("  %-52s %s" % (t["path"][-52:], mark))
    SG.close()
    return results


def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else "survey"
    hdr = load_ctx()
    print("=" * 78)
    print("接口参数补全  模式=%s" % mode)
    print("=" * 78)
    buckets, detail = survey(hdr)
    print("\n现状汇总 (%d 条):" % len(detail))
    for k, v in sorted(buckets.items(), key=lambda x: -x[1]):
        print("   %-12s %d" % (k, v))
    json.dump({"buckets": buckets, "detail": detail},
              open(os.path.join(OUT, "survey.json"), "w", encoding="utf-8"),
              ensure_ascii=False, indent=1)

    todo = [d for d in detail if d["sc"] in (5, 8, 210003, 2154)]
    print("\n待补参数接口 %d 条:" % len(todo))
    for d in todo:
        print("   sc=%-7s %-52s %s" % (d["sc"], d["path"][-52:], d["msg"]))

    if mode == "probe" and todo:
        print("\n=== 逐接口试参 ===")
        res = probe(hdr, todo)
        json.dump(res, open(os.path.join(OUT, "param_probe.json"), "w", encoding="utf-8"),
                  ensure_ascii=False, indent=1)
        print("\n结果已存 out/param_probe.json")


if __name__ == "__main__":
    main()