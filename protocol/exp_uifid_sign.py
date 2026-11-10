import json, sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from douyin_client import DouyinClient

c = DouyinClient(verbose=True)

print("\n=== A. feed 数据结构探查 ===")
r = c.feed(count=5)
d = r.get("data")
print("feed type=%s" % type(d).__name__)
if isinstance(d, dict):
    print("feed keys: %s" % list(d.keys())[:15])
    for k in ("aweme_list", "list", "items", "aweme_list_info"):
        if k in d:
            v = d[k]
            print("  %s -> %s len=%s" % (k, type(v).__name__,
                  len(v) if hasattr(v, "__len__") else "-"))
            if isinstance(v, list) and v:
                a = v[0].get("aweme_info", v[0]) if isinstance(v[0], dict) else {}
                print("  first aweme: id=%s author=%s" % (
                    a.get("aweme_id"),
                    (a.get("author") or {}).get("nickname")))
elif isinstance(d, list):
    print("list len=%d" % len(d))
    if d and isinstance(d[0], dict):
        a = d[0].get("aweme_info", d[0])
        print("first aweme: id=%s desc=%s" % (a.get("aweme_id"),
              (a.get("desc") or "")[:30]))

print("\n=== B. UIFID 变量验证 (detail) ===")
print("[B1] 无 UIFID:")
r1 = c.aweme_detail("7466446546190276900")
print("     -> sc=%s %s" % (r1.get("status_code"), (r1.get("error") or "")[:90]))

for cand in [
    "B97DDFA4-F9ECF790-20E0-0CD2DA996B65",
    "7630150606146504226",
    "00000000-0000-0000-0000-000000000000",
]:
    c.s["UIFID"] = cand
    print("[B2] UIFID=%s" % cand[:26])
    r2 = c.aweme_detail("7466446546190276900")
    print("     -> sc=%s %s" % (r2.get("status_code"), (r2.get("error") or "")[:90]))
    if r2.get("status_code") == 0:
        print("     *** 命中！detail 解锁 ***")
        break
c.s.pop("UIFID", None)

print("\n=== C. search 2483 探测 ===")
KW = "抖音"
VARIANTS = [
    ("baseline", {"keyword": KW, "offset": 0, "count": 10}),
    ("+search_channel", {"keyword": KW, "offset": 0, "count": 10, "search_channel": "aweme_general"}),
    ("+search_id", {"keyword": KW, "offset": 0, "count": 10, "search_id": "20261013110000000000000000000000"}),
    ("+from_group_id", {"keyword": KW, "offset": 0, "count": 10, "from_group_id": ""}),
    ("+is_filter_search", {"keyword": KW, "offset": 0, "count": 10, "is_filter_search": 0}),
    ("+publish_time", {"keyword": KW, "offset": 0, "count": 10, "publish_time": 0, "sort_type": 0}),
    ("sort_type=1", {"keyword": KW, "offset": 0, "count": 10, "sort_type": 1, "publish_time": 0}),
]
for name, extra in VARIANTS:
    c.verbose = False
    r = c.request("/aweme/v1/web/general/search/single/", extra)
    c.verbose = True
    body = json.dumps(r, ensure_ascii=False)[:110]
    print("  %-18s sc=%-6s %s" % (name, r.get("status_code"), body))

print("\n=== D. 其他候选路径可用性 ===")
CANDS = [
    "/aweme/v1/web/general/search/sug/",
    "/aweme/v1/web/search/item/",
    "/aweme/v1/web/search/single/",
    "/aweme/v1/web/aweme/comment/list/",
    "/aweme/v1/web/comment/list/",
    "/aweme/v1/web/aweme/favorite/",
    "/aweme/v1/web/aweme/collection/list/",
    "/aweme/v1/web/user/post/?sec_user_id=%s&count=10" % c.s["sec_uid"],
    "/aweme/v1/web/aweme/list/?sec_user_id=%s&count=10" % c.s["sec_uid"],
    "/aweme/v1/web/user/favorite/?count=10",
    "/aweme/v1/web/mix/info/",
    "/aweme/v1/web/topics/hot/",
    "/aweme/v1/web/challenge/list/",
    "/aweme/v1/web/music/list/",
]
for p in CANDS:
    c.verbose = False
    r = c.request(p)
    c.verbose = True
    mark = "OK " if r.get("status_code") == 0 else "-- "
    err = (r.get("error") or "")[:60]
    print("  %s %-52s sc=%-6s %s" % (mark, p[:52], r.get("status_code"), err))

print("\n统计: %s" % c.stats)