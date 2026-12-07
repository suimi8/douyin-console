import os, re, sys, json, collections

ROOTS = [
    os.path.expanduser(r"~\AppData\Roaming\douyin\Code Cache\js"),
    os.path.expanduser(r"~\AppData\Roaming\douyin\Code Cache\wasm"),
    os.path.expanduser(r"~\AppData\Roaming\douyin\GPUCache"),
    os.path.expanduser(r"~\AppData\Roaming\douyin\Cache\Cache_Data"),
]

def u16(s):
    return s.encode('utf-16-le')

NEEDLES = [
    # group A: detail related
    "aweme/detail", "aweme_details", "aweme_detail", "multi/aweme",
    "aweme/info", "aweme_info", "iteminfo", "item_info",
    # group B: video payload fields
    "play_addr", "url_list", "bit_rate", "video_id", "playApi", "video_tag",
    "play_addr_h264", "playApi", "download_addr", "cover_url", "dynamic_cover",
    # group C: batch / id params
    "modal_id", "item_ids", "aweme_ids", "aweme_id_list", "item_id_list",
    # group D: SSR / hydration markers
    "RENDER_DATA", "_ROUTER_DATA", "__INITIAL_STATE__", "SSR_HYDRATED",
    "loaderData", "loader_data",
    # group E: play endpoints
    "video/play", "video/playurl", "playurl", "video_tos",
    # group F: misc signature
    "/aweme/v1/", "/aweme/v2/", "/aweme/v3/", "/aweme/v1/web/",
]

# Build one alternation regex per encoding
ascii_pat = re.compile(b"|".join(re.escape(n.encode()) for n in NEEDLES))
utf16_pat = re.compile(b"|".join(re.escape(u16(n)) for n in NEEDLES))

# Path extraction patterns (aweme API paths)
path_ascii = re.compile(rb'/aweme/v[0-9]+(?:/[A-Za-z0-9_\-~%.]+)*')
path_utf16 = re.compile(ur16_safe := (rb'/aweme/v[0-9](?:/[A-Za-z0-9_\-~%.]\x00)*'))

# Broad URL-ish extraction for endpoint discovery
url_ascii = re.compile(rb'https?://[A-Za-z0-9_\-\.]{2,60}\.(?:com|net|org|io|cn)(?:/[A-Za-z0-9_\-~%/\.]{0,80})?')

hits = collections.defaultdict(list)   # needle -> [(path, offset, enc)]
files_scanned = 0
bytes_scanned = 0
hit_files = set()
web_paths = collections.Counter()       # decoded path -> count
web_path_files = collections.defaultdict(set)
errors = []

files = []
for root in ROOTS:
    for dp, _, fns in os.walk(root):
        for fn in fns:
            files.append(os.path.join(dp, fn))

print(f"[*] scanning {len(files)} files ...", flush=True)

for p in files:
    try:
        with open(p, "rb") as f:
            data = f.read()
    except OSError as e:
        errors.append((p, str(e)))
        continue
    files_scanned += 1
    bytes_scanned += len(data)

    fh = False
    for m in ascii_pat.finditer(data):
        needle = m.group().decode()
        hits[needle].append((p, m.start(), "ascii"))
        fh = True
    for m in utf16_pat.finditer(data):
        raw = m.group()
        needle = raw.decode('utf-16-le')
        hits[needle].append((p, m.start(), "utf16"))
        fh = True

    # endpoint extraction
    for m in path_ascii.finditer(data):
        s = m.group().decode('ascii', 'replace')
        if len(s) > 4:
            web_paths[s] += 1
            web_path_files[s].add(p)
    for m in path_utf16.finditer(data):
        try:
            s = m.group().decode('utf-16-le')
        except Exception:
            continue
        if len(s) > 4:
            web_paths[s] += 1
            web_path_files[s].add(p)

    if fh:
        hit_files.add(p)

    if files_scanned % 500 == 0:
        print(f"    ... {files_scanned}/{len(files)} files, {bytes_scanned/1048576:.1f} MiB", flush=True)

print()
print("=" * 110)
print(f"FILES SCANNED : {files_scanned}")
print(f"BYTES SCANNED : {bytes_scanned} ({bytes_scanned/1048576:.2f} MiB)")
print(f"FILES WITH >=1 NEEDLE HIT: {len(hit_files)}")
if errors:
    print(f"READ ERRORS: {len(errors)}")
    for p, e in errors[:10]:
        print(f"   {p} :: {e}")
print("=" * 110)

print()
print("### KEYWORD HIT TABLE")
print(f"{'needle':<20} {'hits':>8} {'files':>7}")
for n in NEEDLES:
    lst = hits.get(n, [])
    nf = len({x[0] for x in lst})
    mark = "  <<<" if n in ("aweme/detail","aweme_details","aweme_detail","multi/aweme","/aweme/v1/web/") and lst else ""
    print(f"{n:<20} {len(lst):>8} {nf:>7}{mark}")

print()
print("### ZERO-HIT NEEDLES")
print(", ".join(n for n in NEEDLES if not hits.get(n)) or "(none)")

with open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), r"tools\out\hits.json"), "w", encoding="utf-8") as f:
    json.dump({n: [{"p": p, "o": o, "e": e} for p, o, e in hits[n]] for n in hits}, f, ensure_ascii=False)

with open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), r"tools\out\endpoints.json"), "w", encoding="utf-8") as f:
    json.dump({k: {"count": v, "files": sorted(web_path_files[k])} for k, v in web_paths.items()},
              f, ensure_ascii=False, indent=1)

print()
print(f"### DISTINCT /aweme/vN/ PATHS FOUND: {len(web_paths)}")
for k, v in sorted(web_paths.items(), key=lambda kv: -kv[1]):
    print(f"{v:>6}x  {k}")

print()
print("### HIT FILES (keyword-bearing), top 30 by hit count")
fc = collections.Counter()
for n, lst in hits.items():
    for p, o, e in lst:
        fc[p] += 1
for p, c in fc.most_common(30):
    sz = os.path.getsize(p)
    print(f"{c:>6} hits  {sz:>10}B  {p}")
print(f"total hit files: {len(fc)}")