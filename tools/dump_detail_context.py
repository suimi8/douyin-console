import os, re, json, collections, sys

OUT = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), r"tools\out\detail_context.txt"), "w", encoding="utf-8")
_real_print = print
def print(*a, **k):
    k["file"] = OUT
    _real_print(*a, **k)

hits = json.load(open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), r"tools\out\hits.json"), encoding="utf-8"))

def readable(b, lo, hi):
    """Extract readable ASCII/UTF-8 text runs from byte window, keeping offsets."""
    seg = b[lo:hi]
    out = []
    i = 0
    n = len(seg)
    while i < n:
        c = seg[i]
        if 0x20 <= c < 0x7F:
            j = i
            while j < n and 0x20 <= seg[j] < 0x7F:
                j += 1
            if (j - i) >= 4:
                out.append((lo + i, seg[i:j].decode('ascii')))
            i = j
        else:
            i += 1
    return out

def show(path, off, enc, radius, tag):
    try:
        with open(path, "rb") as f:
            data = f.read()
    except OSError as e:
        print(f"  !! {e}")
        return
    lo = max(0, off - radius)
    hi = min(len(data), off + radius)
    print("-" * 118)
    print(f"[{tag}] {os.path.basename(path)}  size={len(data)}  offset={off} (0x{off:x}) enc={enc}")
    print(f"   window [{lo} .. {hi})")
    needle_len = len("aweme/detail")
    runs = readable(data, lo, hi)
    for o, txt in runs:
        mark = ""
        if o <= off < o + len(txt):
            mark = "  <<<<<< HIT"
        print(f"  {o:>10} (0x{o:08x}) len={len(txt):>4} | {txt}{mark}")

# Priority needles, detail-focused
PRIORITY = ["aweme/detail", "aweme_details", "aweme_detail", "multi/aweme", "play_addr", "RENDER_DATA"]

for needle in PRIORITY:
    lst = hits.get(needle, [])
    if not lst:
        continue
    print()
    print("#" * 118)
    print(f"# NEEDLE '{needle}'  -> {len(lst)} hits in {len({x['p'] for x in lst})} files")
    print("#" * 118)
    seen = set()
    for rec in sorted(lst, key=lambda x: x["p"]):
        path, off, enc = rec["p"], rec["o"], rec["e"]
        show(path, off, enc, 600, needle)
OUT.close()