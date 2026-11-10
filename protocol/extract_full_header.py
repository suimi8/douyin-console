import os as _os
_HERE = _os.path.dirname(_os.path.abspath(__file__))
_OUT = _os.path.abspath(_os.path.join(_HERE, "..", "out"))
import re, json, os

F = _os.path.join(_OUT, "cookie_raw_strings.txt")
OUT = _os.path.join(_OUT, "full_cookie_header.txt")

lines = open(F, encoding="utf-8").read().split("\n")

def body(l):
    m = re.match(r"^@\d+ (.*)$", l)
    return m.group(1) if m else None

cands = []
for l in lines:
    b = body(l)
    if not b:
        continue
    # cookie header：含多个 "; name=" 且含 ttwid 或 UIFID
    n = len(re.findall(r";\s*[A-Za-z_][A-Za-z0-9_]*=", b))
    has = any(k in b for k in ("ttwid", "UIFID", "sessionid", "odin_tt"))
    if n >= 5 and has:
        cands.append((n, len(b), b))

# 去重（按内容）
uniq = {}
for n, ln, b in cands:
    uniq[b] = (n, ln)
print("cookie-header candidates: %d (unique %d)" % (len(cands), len(uniq)))

best = sorted(uniq.items(), key=lambda kv: -kv[1][1])[:6]
with open(OUT, "w", encoding="utf-8") as w:
    for b, (n, ln) in best:
        print("\n===== pairs=%d len=%d =====" % (n, ln))
        # 打印每个 cookie 名称 + 值长度 + 值前 60
        parts = [p.strip() for p in b.split(";")]
        parsed = {}
        for p in parts:
            if "=" in p:
                k, v = p.split("=", 1)
                parsed[k.strip()] = v.strip()
                print("  %-38s %4d  %s" % (k.strip(), len(v.strip()), v.strip()[:60]))
        w.write("\n===== pairs=%d len=%d =====\n%s\n" % (n, ln, b))
        # 保存最完整的一份的解析
        if ln == best[0][1][1]:
            json.dump(parsed, open(_os.path.join(_OUT, "cookie_parsed.json"), "w",
                                  encoding="utf-8"), ensure_ascii=False, indent=1)
print("\nwrote %s" % OUT)