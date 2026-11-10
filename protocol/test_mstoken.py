"""
msToken 必要性实测
==================
逐个接口做 有/无 msToken 的 A/B 对照，判断：
  1. msToken 是否真的必需
  2. 哪些接口强依赖、哪些无所谓
  3. 当前 msToken 是否还有效

用法：python test_mstoken.py
"""
import io, json, os, ssl, sys, time, urllib.parse, urllib.request, urllib.error

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.abspath(os.path.join(HERE, "..", "out"))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(OUT, "secsdk"))
from bogus_bridge import BogusSigner
from douyin_sign import web_sign
import douyin_client_v5 as V5

C = json.load(open(os.path.join(OUT, "cookie_parsed.json"), encoding="utf-8"))
U = json.load(open(os.path.join(OUT, "real_urls.json"), encoding="utf-8"))
COOK = "; ".join("%s=%s" % (k, v) for k, v in C.items())
CTX = ssl.create_default_context(); CTX.check_hostname = False; CTX.verify_mode = ssl.CERT_NONE
UA = V5.UA

MS = {}
for _, r in U.items():
    q = r.get("query", {}) or {}
    for v in (q.get("msToken") or []):
        MS.setdefault(v, []).append(r.get("path"))
UIFID = max((v for r in U.values() for v in (r.get("query", {}) or {}).get("uifid", [])),
            key=len, default="")
MS_LIST = list(MS.keys())

print("=" * 78)
print("msToken 现状")
print("=" * 78)
print("uifid 长度 : %d" % len(UIFID))
print("msToken 数 : %d 个不同值" % len(MS_LIST))
for t, paths in MS.items():
    print("   len=%-4d %s..." % (len(t), t[:52]))
    print("        用于 %d 个请求: %s" % (len(paths), paths[:3]))

PROBES = [
    ("feed",         "tab/feed",              {"count": 10}),
    ("hot_search",   "hot/search/list",       {"detail_list": "1"}),
    ("search",       "search/single",         {"keyword": "\u6296\u97f3", "offset": 0, "count": 10}),
    ("profile",      "user/profile/other",    {"sec_user_id": V5.SEC}),
    ("comment",      "comment/list",          {"aweme_id": "7675046779854785832", "count": 10}),
    ("notice_count", "notice/count",          {}),
    ("user_settings", "user/settings",        {}),
    ("multi_detail", "multi/aweme/detail",    {"aweme_ids": "[7675046779854785832]",
                                                "request_source": "600", "origin_type": "quick_player"}),
    ("aweme_post",   "aweme/post",            {"sec_user_id": V5.SEC, "max_cursor": 0, "count": 10}),
    ("aweme_favorite", "aweme/favorite",      {"sec_user_id": V5.SEC, "max_cursor": 0,
                                                "min_cursor": 0, "count": 10}),
]


def fire(sg, path, extra, use_ms, ms_val=None):
    q = dict(V5.CLIENT_PARAMS)
    q["version_code"] = "170400"
    q["webid"] = C.get("webid", "7630150606146504226")
    q["uifid"] = UIFID
    if use_ms and ms_val:
        q["msToken"] = ms_val
    q["fp"] = q["verifyFp"] = C.get("s_v_web_id", "")
    q.update(extra)
    qs = urllib.parse.urlencode(q, safe="|")
    s = sg.sign(qs)
    h = {"User-Agent": UA, "Referer": "https://www-hj.douyin.com/",
         "Origin": "https://www.douyin.com", "Cookie": COOK,
         "Accept": "application/json, text/plain, */*",
         "x-tt-passport-csrf-token": C.get("passport_csrf_token", ""),
         "X-Bogus": s["X-Bogus"], "X-MS-STUB": s["msStub"]}
    url = "https://www-hj.douyin.com" + path + "?" + qs + "&a_bogus=" + \
          urllib.parse.quote(s["X-Bogus"], safe="")
    if "/multi/" not in path:
        url, sig, eh = web_sign(url, COOK)
        if sig:
            h["x-secsdk-web-signature"] = sig
            h["x-secsdk-web-expire"] = eh.get("x-secsdk-web-expire", "")
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=h),
                                    timeout=25, context=CTX) as r:
            b = r.read(); code = r.status
    except urllib.error.HTTPError as e:
        b = e.read(); code = e.code
    except Exception as e:
        return "EXC", 0, str(e)[:30]
    try:
        j = json.loads(b.decode("utf-8", "replace"))
    except Exception:
        return "HTTP%d" % code, len(b), b[:40].decode("utf-8", "replace").strip()
    sc = j.get("status_code")
    n = len(j.get("aweme_list") or []) if isinstance(j.get("aweme_list"), list) else 0
    return sc, len(b), ("aweme_list=%d" % n) if n else str(j.get("status_msg") or "")[:26]


sg = BogusSigner()
print("\n" + "=" * 78)
print("A/B 对照：带 msToken  vs  不带")
print("=" * 78)
print("%-16s %-22s %-22s" % ("接口", "带 msToken", "不带 msToken"))
print("-" * 78)
best_ms = MS_LIST[0] if MS_LIST else ""
need, notreq = [], []
for name, short, extra in PROBES:
    path = "/aweme/v1/web/%s/" % short
    a, ab, am = fire(sg, path, extra, True, best_ms)
    time.sleep(2.5)
    b, bb, bm = fire(sg, path, extra, False)
    time.sleep(2.5)
    same = (a == b)
    mark = "同" if same else "★差异"
    print("%-16s %-22s %-22s %s" % (name, "sc=%s" % a, "sc=%s" % b, mark))
    if a == 0:
        need.append(name)
    if b == 0:
        notreq.append(name)
sg.close()
print("\n带 msToken 可用 : %s" % (need or "无"))
print("不带可用       : %s" % (notreq or "无"))
print("\n仅靠 msToken 才能用的: %s" % [x for x in need if x not in notreq] or "无")