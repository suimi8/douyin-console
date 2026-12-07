import os, re, sys

ROOTS = [
    os.path.expanduser(r"~\AppData\Roaming\douyin\Cache\Cache_Data"),
    os.path.expanduser(r"~\AppData\Roaming\douyin\Code Cache\js"),
]

QUERIES = [
    ("COMMON_SEARCH_PARAMS_DEF",   rb"COMMON_SEARCH_PARAMS\s*[:=]\s*\{"),
    ("RESOURCE_TYPE_ENUM",        rb"AWEME_PC_RESOURCE_TYPE\s*[:=]\s*[\"'\d]"),
    ("IM_RESOURCE_TYPE_ENUM",     rb"AWEME_IM_RESOURCE_TYPE\s*[:=]\s*[\"'\d]"),
    ("ORIGIN_TYPE_ENUM",          rb"origin_?[Tt]ype\s*[:=]\s*[\"'](?:general|chat|discover|h5)"),
    ("ARGUS_RULE_TABLE",          rb"argus_security_custom"),
    ("DETAIL_CALL_SINGLE",        rb"/aweme/v1/web/aweme/detail/"),
    ("DETAIL_CALL_MULTI",         rb"/aweme/v1/web/multi/aweme/detail/"),
    ("U2_REQ_HELPER",             rb"U2\s*:\s*function|U2\s*=\s*function"),
    ("SIGN_HOSTS",                rb"www-hj\.douyin\.com"),
]

OUT = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), r"tools\out\extract_defs.txt"), "w", encoding="utf-8")
found = {q[0]: 0 for q in QUERIES}

def clean(b):
    return b.decode("utf-8", "replace")

files = []
for root in ROOTS:
    for dp, _, fns in os.walk(root):
        for fn in fns:
            files.append(os.path.join(dp, fn))

MAXPER = 4
for p in files:
    try:
        data = open(p, "rb").read()
    except OSError:
        continue
    for tag, pat in QUERIES:
        if found[tag] >= MAXPER:
            continue
        for m in re.finditer(pat, data):
            if found[tag] >= MAXPER:
                break
            s = max(0, m.start() - 400)
            e = min(len(data), m.end() + 900)
            chunk = data[s:e]
            # only keep if it looks like JS source text (high ascii density)
            asc = sum(1 for c in chunk if 0x20 <= c < 0x7F or c in (0x0A, 0x09))
            if asc / max(1, len(chunk)) < 0.55:
                continue
            found[tag] += 1
            OUT.write("#" * 118 + "\n")
            OUT.write(f"[{tag}] {p}  off={m.start()} (0x{m.start():x})\n")
            OUT.write("#" * 118 + "\n")
            OUT.write(clean(chunk) + "\n\n")
OUT.close()

for k, v in found.items():
    print(f"{k:<26} extracted {v}")