import os, re, sys

OUT = r"D:\Users"  # placeholder
D = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), r"out\acrawler")
OUTTXT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), r"out\frontier_ctx.txt")

lines = []
def W(s):
    lines.append(str(s))

for fn in ["f_0061c3_raw.js", "f_0062a8_raw.js", "f_006229_raw.js", "f_006250_raw.js",
           "f_00621f_raw.js", "f_006235_raw.js", "f_00625e_raw.js", "f_006245_raw.js"]:
    p = os.path.join(D, fn)
    if not os.path.exists(p):
        continue
    t = open(p, encoding="utf-8", errors="replace").read()
    for kw in ["frontierSign", "msToken", "getToken", "secsdk", "X-MS-STUB"]:
        for m in re.finditer(re.escape(kw), t):
            i = m.start()
            ctx = t[max(0, i - 700): i + 900]
            W("#" * 78)
            W("### %s :: %s @ %d" % (fn, kw, i))
            W("#" * 78)
            W(ctx)
            W("")

open(OUTTXT, "w", encoding="utf-8").write("\n".join(lines))
print("wrote %s (%d lines, %d chars)" % (OUTTXT, len(lines),
      os.path.getsize(OUTTXT)))