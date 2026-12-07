import os

ROOTS = {
    "code_cache_js": os.path.expanduser(r"~\AppData\Roaming\douyin\Code Cache\js"),
    "code_cache_wasm": os.path.expanduser(r"~\AppData\Roaming\douyin\Code Cache\wasm"),
    "gpu_cache": os.path.expanduser(r"~\AppData\Roaming\douyin\GPUCache"),
    "cache_data": os.path.expanduser(r"~\AppData\Roaming\douyin\Cache\Cache_Data"),
}

summary = []
all_rows = []

for name, root in ROOTS.items():
    nf, nb, small = 0, 0, 0
    if not os.path.isdir(root):
        summary.append((name, "MISSING", 0, 0))
        continue
    for dirpath, _, filenames in os.walk(root):
        for fn in filenames:
            p = os.path.join(dirpath, fn)
            try:
                sz = os.stat(p).st_size
            except OSError:
                continue
            nf += 1
            nb += sz
            if sz < 1024:
                small += 1
            all_rows.append((sz, p))
    summary.append((name, root, nf, nb))

print("### DIRECTORY SUMMARY")
print(f"{'root':<18} {'files':>7} {'bytes':>14} {'MiB':>9} {'<1KiB':>7}  path")
for name, root, nf, nb in summary:
    print(f"{name:<18} {nf:>7} {nb:>14} {nb/1048576:>9.2f} {'':>7}  {root}")

tn = sum(s[2] for s in summary)
tb = sum(s[3] for s in summary)
print("-" * 110)
print(f"{'TOTAL':<18} {tn:>7} {tb:>14} {tb/1048576:>9.2f}")

print()
print(f"### GRAND TOTAL: {len(all_rows)} files, {sum(r[0] for r in all_rows)} bytes ({sum(r[0] for r in all_rows)/1048576:.2f} MiB)")

print()
print("### TOP 40 LARGEST FILES")
for sz, p in sorted(all_rows, key=lambda r: -r[0])[:40]:
    print(f"{sz:>12}  {p}")

print()
print("### SIZE HISTOGRAM (all roots)")
buckets = [(0, 1024, "<1KiB"), (1024, 65536, "1-64KiB"), (65536, 1048576, "64KiB-1MiB"),
           (1048576, 8*1048576, "1-8MiB"), (8*1048576, 64*1048576, "8-64MiB"), (64*1048576, 1<<62, ">64MiB")]
for lo, hi, lab in buckets:
    c = sum(1 for r in all_rows if lo <= r[0] < hi)
    b = sum(r[0] for r in all_rows if lo <= r[0] < hi)
    print(f"{lab:>12} : {c:>6} files, {b/1048576:>10.2f} MiB")

print()
print("### FILES >= 1MiB (candidate real bytecode caches)")
big = [(s, p) for s, p in all_rows if s >= 1048576]
for s, p in sorted(big, key=lambda r: -r[0]):
    print(f"{s:>12}  {p}")
print(f"count >=1MiB: {len(big)}")