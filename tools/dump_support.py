import os, re, json, sys

ROOTS = [
    os.path.expanduser(r"~\AppData\Roaming\douyin\Code Cache\js"),
    os.path.expanduser(r"~\AppData\Roaming\douyin\Cache\Cache_Data"),
    os.path.expanduser(r"~\AppData\Roaming\douyin\Code Cache\wasm"),
]

TARGETS = [
    b"COMMON_SEARCH_PARAMS",
    b"AWEME_PC_RESOURCE_TYPE",
    b"AWEME_IM_RESOURCE_TYPE",
    b"argus_security_custom",
    b"msToken",
    b"a_bogus",
    b"webid",
    b"verifyFp",
    b"fp",
    b"msToken",
    b"X-Bogus",
    b"s_v_web_id",
    b"ttwid",
    b"odin_tt",
    b"passport_csrf_token",
    b"channel:",
    b"version_code",
    b"versionName",
    b"aweme/v1/play",
    b"/aweme/v1/play",
    b"aweme/post/",
    b"sslocal://aweme/detail",
    b"RENDER_DATA",
    b"_ROUTER_DATA",
    b"SSR_RENDER_DATA",
]

files = []
for root in ROOTS:
    for dp, _, fns in os.walk(root):
        for fn in fns:
            files.append(os.path.join(dp, fn))

OUT = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), r"tools\out\support_context.txt"), "w", encoding="utf-8")

def dump(path, off, radius, needle):
    try:
        data = open(path, "rb").read()
    except OSError:
        return
    lo = max(0, off - radius); hi = min(len(data), off + radius)
    seg = data[lo:hi]
    txt = "".join(chr(c) if 0x20 <= c < 0x7F else ("\n" if c == 0x0A else ".") for c in seg)
    OUT.write("=" * 118 + "\n")
    OUT.write(f"[{needle}] {path}  off={off} (0x{off:x})  size={len(data)}\n")
    OUT.write("-" * 118 + "\n")
    OUT.write(txt + "\n")

counts = {t: 0 for t in TARGETS}
seen = set()
for p in files:
    try:
        data = open(p, "rb").read()
    except OSError:
        continue
    for t in TARGETS:
        start = 0
        while True:
            i = data.find(t, start)
            if i < 0:
                break
            counts[t] += 1
            key = (p, t, i)
            if key not in seen and counts[t] <= 6:
                seen.add(key)
                dump(p, i, 700, t.decode())
            start = i + 1
OUT.close()

print(f"{'target':<26} {'occurrences':>12}")
for t in TARGETS:
    print(f"{t.decode():<26} {counts[t]:>12}")