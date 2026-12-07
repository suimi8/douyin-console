import os, sys, json

ROOTS = [
    os.path.expanduser(r"~\AppData\Roaming\douyin\Code Cache\js"),
    os.path.expanduser(r"~\AppData\Roaming\douyin\Code Cache\wasm"),
    os.path.expanduser(r"~\AppData\Roaming\douyin\GPUCache"),
    os.path.expanduser(r"~\AppData\Roaming\douyin\Cache\Cache_Data"),
]

total_files = 0
total_bytes = 0
rows = []

for root in ROOTS:
    if not os.path.isdir(root):
        print(f"[MISS] {root}")
        continue
    for dirpath, dirnames, filenames in os.walk(root):
        for fn in filenames:
            p = os.path.join(dirpath, fn)
            try:
                st = os.stat(p)
            except OSError as e:
                rows.append((p, -1, f"stat-error: {e}"))
                continue
            total_files += 1
            total_bytes += st.st_size
            rows.append((p, st.st_size, ""))

print(f"ROOT COUNT: {len(ROOTS)}")
print(f"TOTAL FILES: {total_files}")
print(f"TOTAL BYTES: {total_bytes} ({total_bytes/1024/1024:.2f} MiB)")
print("=" * 100)

for p, sz, err in sorted(rows, key=lambda r: -r[1]):
    tag = err if err else ""
    print(f"{sz:>12}  {tag:<8}  {p}")