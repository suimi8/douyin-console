import os, re, sys

ROOTS = [
    r"C:\Users\suimi\AppData\Roaming\douyin\Cache\Cache_Data",
    r"C:\Users\suimi\AppData\Roaming\douyin\Code Cache\js",
]

QUERIES = [
    ("COMMON_SEARCH_PARAMS",  rb"COMMON_SEARCH_PARAMS"),
    ("RESOURCE_TYPE_VAL",     rb"AWEME_PC_RESOURCE_TYPE\s*:\s*(\S{1,12})"),
    ("IM_RESOURCE_TYPE_VAL",  rb"AWEME_IM_RESOURCE_TYPE\s*:\s*(\S{1,12})"),
    ("ORIGIN_ENUM",           rb"origin_type\s*:\s*[\"']([a-z_]{2,20})[\"']"),
    ("REQ_SRC_VAL",           rb"request_source\s*:\s*[\"']?(\d{1,3})"),
    ("ORIGIN_TYPE_USAGE",     rb"origin_type"),
]

OUT = open(r"D:\Downloads\抖音逆向\tools\out\enums.txt", "w", encoding="utf-8")
counts = {t: 0 for t, _ in QUERIES}
MAXP = 6

files = []
for root in ROOTS:
    for dp, _, fns in os.walk(root):
        for fn in fns:
            files.append(os.path.join(dp, fn))

for p in files:
    try:
        data = open(p, "rb").read()
    except OSError:
        continue
    for tag, pat in QUERIES:
        if counts[tag] >= MAXP:
            continue
        for m in re.finditer(pat, data):
            if counts[tag] >= MAXP:
                break
            s = max(0, m.start() - 500); e = min(len(data), m.end() + 700)
            chunk = data[s:e]
            asc = sum(1 for c in chunk if 0x20 <= c < 0x7F or c in (0x0A, 0x09))
            if asc / max(1, len(chunk)) < 0.60:
                continue
            counts[tag] += 1
            OUT.write("#" * 118 + "\n")
            OUT.write(f"[{tag}] {p} off={m.start()} (0x{m.start():x})  MATCH={m.group(0)!r}\n")
            OUT.write("#" * 118 + "\n")
            OUT.write(chunk.decode("utf-8", "replace") + "\n\n")
OUT.close()
for k, v in counts.items():
    print(f"{k:<22} {v}")