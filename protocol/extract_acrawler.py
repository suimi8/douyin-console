import os, re, zlib, gzip, io, brotli  # noqa

CD = os.path.expanduser(r"~\AppData\Roaming\douyin\Cache\Cache_Data")
OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), r"out\acrawler")
os.makedirs(OUT, exist_ok=True)

def try_decompress(data):
    """返回 (标签, bytes) 列表"""
    outs = [("raw", data)]
    # zlib
    try:
        outs.append(("zlib", zlib.decompress(data)))
    except Exception:
        pass
    try:
        outs.append(("raw-deflate", zlib.decompress(data, -15)))
    except Exception:
        pass
    try:
        outs.append(("gzip", gzip.decompress(data)))
    except Exception:
        pass
    try:
        outs.append(("br", brotli.decompress(data)))
    except Exception:
        pass
    return outs

def looks_js(b):
    if len(b) < 200:
        return False
    head = b[:4000]
    return (b"<html" in head.lower() or b"<!DOCTYPE" in head[:200]) is False and (
        b"function" in head or b"var " in head or b"=function" in head or b"webpack" in head
        or b"{" in head and b"}" in head)

TARGETS = ["f_00625e", "f_006229", "f_006250", "f_0061c3", "f_0062a8",
           "f_00631b", "f_00631d", "f_006208", "f_00621f", "f_00622a",
           "f_006235", "f_00623b", "f_006245", "f_00624b", "f_006264",
           "f_006201"]

report = []
for name in TARGETS:
    p = os.path.join(CD, name)
    if not os.path.exists(p):
        continue
    data = open(p, "rb").read()
    best = None
    for tag, b in try_decompress(data):
        if len(b) > len(data) and looks_js(b):
            if best is None or len(b) > len(best[1]):
                best = (tag, b)
    if best is None:
        # 原始就是 js？
        if looks_js(data):
            best = ("raw", data)
    if best is None:
        report.append("%s: no JS payload (size=%d head=%r)" % (name, len(data), data[:40]))
        continue
    tag, js = best
    dst = os.path.join(OUT, "%s_%s.js" % (name, tag))
    open(dst, "wb").write(js)
    txt = js.decode("utf-8", "replace")
    marks = {n.decode("latin1"): js.count(n) for n in
             (b"a_bogus", b"X-Bogus", b"byted_acrawler", b"acrawler",
              b"0123456789abcdefghijklmnopqrstuvwxyz", b"__ac_signature",
              b"window.byted_acrawler", b"get_sign") if n in js}
    report.append("%s: %s %d -> %s  marks=%s" % (name, tag, len(js), os.path.basename(dst), marks))

print("\n".join(report))
print("\n=== output dir: %s ===" % OUT)
for f in sorted(os.listdir(OUT)):
    print("  %-34s %d B" % (f, os.path.getsize(os.path.join(OUT, f))))