import os, re, sys
sys.stdout.reconfigure(encoding='utf-8')

TARGET = os.path.expanduser(r"~\AppData\Roaming\douyin\Code Cache\js\04c462308a23c506_0")
print("=== user-referenced file ===")
print("exists:", os.path.exists(TARGET))
if os.path.exists(TARGET):
    print("size:", os.path.getsize(TARGET))
    d = open(TARGET, "rb").read()
    for n in (b"aweme/detail", b"multi/aweme", b"UIFID_SECRET_KEY", b"/aweme/v1/"):
        print(f"  {n.decode():<20} occurrences={d.count(n)}")
    print("  first 64 bytes hex:", d[:64].hex())

print()
print("=== /aweme/v1/play context ===")
import glob
ROOTS = [os.path.expanduser(r"~\AppData\Roaming\douyin\Cache\Cache_Data"),
         os.path.expanduser(r"~\AppData\Roaming\douyin\Code Cache\js")]
n = 0
for root in ROOTS:
    for dp, _, fns in os.walk(root):
        for fn in fns:
            p = os.path.join(dp, fn)
            try:
                data = open(p, "rb").read()
            except OSError:
                continue
            for m in re.finditer(rb"/aweme/v1/play", data):
                s = max(0, m.start() - 350); e = min(len(data), m.end() + 350)
                ch = data[s:e]
                asc = sum(1 for c in ch if 0x20 <= c < 0x7F or c in (0x0A, 9))
                if asc / max(1, len(ch)) < 0.7:
                    continue
                print("-" * 100)
                print(f"{p} off={m.start()} (0x{m.start():x})")
                print(ch.decode('utf-8', 'replace'))
                n += 1
                if n >= 4:
                    break
        if n >= 4:
            break
    if n >= 4:
        break