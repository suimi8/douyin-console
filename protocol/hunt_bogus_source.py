import os, re, zlib

ROOTS = [
    os.path.expanduser(r"~\AppData\Roaming\douyin\Cache\Cache_Data"),
    os.path.expanduser(r"~\AppData\Roaming\douyin\Code Cache\js"),
    os.path.expanduser(r"~\AppData\Roaming\douyin\Code Cache\wasm"),
    os.path.expanduser(r"~\AppData\Roaming\douyin\Service Worker\CacheStorage"),
    os.path.expanduser(r"~\AppData\Roaming\douyin\GPUCache"),
]

# a_bogus 实现里必然出现的特征串
NEEDLES = [
    b"a_bogus", b"abogus", b"aBogus", b"A_BOGUS",
    b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/",  # b64 表
    b"0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ",
    b"get_bogus", b"genBogus", b"makeBogus", b"bogusSignature",
    b"_0x5a2b", b"window.bdms", b"byted_acrawler", b"acrawler",
    b"ntesla", b"X-Bogus",
]

hits = {}
nf = 0
for root in ROOTS:
    if not os.path.isdir(root):
        print("skip %s" % root); continue
    for dp, dn, fn in os.walk(root):
        for f in fn:
            p = os.path.join(dp, f)
            try:
                sz = os.path.getsize(p)
                if sz > 64 * 1024 * 1024 or sz == 0:
                    continue
                data = open(p, "rb").read()
            except Exception:
                continue
            nf += 1
            rel = p.split("douyin\\")[-1]
            for n in NEEDLES:
                c = data.count(n)
                if c:
                    hits.setdefault(n.decode("latin1"), []).append((rel, c, sz))

print("files scanned: %d" % nf)
print("\n### 命中统计")
for k in sorted(hits, key=lambda x: -sum(c for _, c, _ in hits[x])):
    tot = sum(c for _, c, _ in hits[k])
    print("\n%s  total=%d" % (k, tot))
    for rel, c, sz in sorted(hits[k], key=lambda x: -x[1])[:8]:
        print("   x%-5d %-60s %dB" % (c, rel[:60], sz))