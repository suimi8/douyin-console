import os as _os
_HERE = _os.path.dirname(_os.path.abspath(__file__))
_OUT = _os.path.abspath(_os.path.join(_HERE, "..", "out"))
import re, json, os
from urllib.parse import urlparse, parse_qs, unquote

F = _os.path.join(_OUT, "cookie_raw_strings.txt")
OUTURL = _os.path.join(_OUT, "real_urls.json")
text = open(F, encoding="utf-8", errors="replace").read()

# 所有 http(s) URL
urls = set()
for m in re.finditer(r"https?://[A-Za-z0-9._\-]+/[A-Za-z0-9._\-/%?&=:~+\[\]{}!$'()*,;@#|]*", text):
    u = m.group().rstrip('"\'.,;)]}')
    if len(u) > 25:
        urls.add(u)

def clean(u):
    """去掉尾部的非查询垃圾（cookie 串粘连）"""
    return u

parsed = {}
for u in sorted(urls):
    try:
        p = urlparse(u)
        path = p.path
        q = parse_qs(p.query)
        # 只保留像 API 路径的
        if not re.search(r"^/(aweme|snssdk|passport|general|webcast|ecpm|log|reading|hotsearch|live|api|tread)", path):
            continue
        rec = parsed.setdefault(path, {"hosts": set(), "query": {}, "samples": []})
        rec["hosts"].add(p.netloc)
        for k, v in q.items():
            rec["query"].setdefault(k, set()).add(unquote(v[0]))
        if len(rec["samples"]) < 2:
            rec["samples"].append(u[:400])
    except Exception:
        pass

print("API paths found in process memory: %d\n" % len(parsed))
for path in sorted(parsed):
    r = parsed[path]
    print("%-58s hosts=%s" % (path, ",".join(sorted(r["hosts"]))))
    keys = sorted(r["query"].keys())
    print("      params(%d): %s" % (len(keys), keys[:22]))
    for k in keys[:6]:
        vs = sorted(r["query"][k])[:2]
        print("         %-26s = %s" % (k, [v[:44] for v in vs]))

out = {p: {"hosts": sorted(r["hosts"]), "query": {k: sorted(v) for k, v in r["query"].items()}}
       for p, r in parsed.items()}
json.dump(out, open(OUTURL, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
print("\nwrote %s" % OUTURL)