import os, re

D = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), r"out\acrawler")
CAND = ["f_006229_raw.js", "f_006250_raw.js", "f_00631b_raw.js", "f_00631d_raw.js",
        "f_006264_raw.js", "f_0062a8_raw.js", "f_006201_raw.js"]
out = []
def W(s):
    out.append(str(s))

for fn in CAND:
    p = os.path.join(D, fn)
    if not os.path.exists(p):
        continue
    t = open(p, encoding="utf-8", errors="replace").read()
    W("=" * 80)
    W("### %s  (%d chars)" % (fn, len(t)))
    W("=" * 80)
    # 头部特征
    W("head 400: %s" % t[:400].replace("\n", " "))
    W("")
    for kw in ["byted_acrawler", "acrawler", "X-Bogus", "X-MS-STUB", "frontierSign",
               "0123456789abcdefghijklmnopqrstuvwxyz"]:
        for m in re.finditer(re.escape(kw), t):
            i = m.start()
            W("--- %s @%d ---" % (kw, i))
            W(t[max(0, i - 500): i + 700].replace("\n", " "))
            W("")
            break   # 每文件每关键词只看第一处
    W("")

open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), r"out\acrawler_candidates.txt"), "w", encoding="utf-8").write("\n".join(out))
print("wrote acrawler_candidates.txt (%d lines)" % len(out))