import os, re, collections

ROOTS = [
    os.path.expanduser(r"~\AppData\Roaming\douyin\Cache\Cache_Data"),
    os.path.expanduser(r"~\AppData\Roaming\douyin\Code Cache\js"),
    os.path.expanduser(r"~\AppData\Roaming\douyin\Service Worker\CacheStorage"),
]
KEYS = [b"mssdk", b"_SdkGlueInit", b"SdkGlue", b"bdms", b"mssdk-boe",
        b"bytedance.net", b"snssdk.com/src/server", b"jsb.snssdk",
        b"acrawler", b"frontierSign", b"X-MS-STUB", b"_mssdk", b"glue"]

urls = collections.Counter()
url_ctx = {}
nf = 0
for root in ROOTS:
    if not os.path.isdir(root):
        continue
    for dp, dn, fn in os.walk(root):
        for f in fn:
            p = os.path.join(dp, f)
            try:
                sz = os.path.getsize(p)
                if sz == 0 or sz > 80 * 1024 * 1024:
                    continue
                d = open(p, "rb").read()
            except Exception:
                continue
            nf += 1
            for m in re.finditer(rb"https?://[A-Za-z0-9._\-/%\?&=:~+\[\]{}!$'()*,;@#|]{6,200}", d):
                u = m.group().decode("latin1")
                if any(k.decode() in u for k in KEYS):
                    base = u.split("?")[0]
                    urls[base] += 1
                    if base not in url_ctx:
                        i = m.start()
                        seg = d[max(0, i - 260): i + 320]
                        url_ctx[base] = "".join(chr(c) if 32 <= c < 127 else "." for c in seg)

print("files=%d  distinct sdk urls=%d" % (nf, len(urls)))
print("\n### SDK 相关 URL（按出现次数）")
for u, c in urls.most_common(45):
    print("  x%-4d %s" % (c, u[:140]))

print("\n### 上下文样本（前 12 个）")
for u, _ in urls.most_common(12):
    print("\n--- %s" % u[:110])
    print("    %s" % url_ctx[u][:560])

# 字节数组拼接的 URL（防明文规避）
print("\n### charCode 拼接的域名（形如 [104,116,...]）")
found = 0
for root in ROOTS:
    if not os.path.isdir(root):
        continue
    for dp, dn, fn in os.walk(root):
        for f in fn:
            p = os.path.join(dp, f)
            try:
                if os.path.getsize(p) > 40 * 1024 * 1024 or os.path.getsize(p) == 0:
                    continue
                t = open(p, encoding="utf-8", errors="replace").read()
            except Exception:
                continue
            for m in re.finditer(r"\[((?:\s*\d{2,3}\s*,){6,}\s*\d{2,3}\s*)\]", t):
                try:
                    nums = [int(x) for x in re.findall(r"\d+", m.group(1))]
                    s = "".join(chr(x) for x in nums)
                    if s.startswith("http") and len(s) > 12:
                        print("  %-56s  [%s]" % (s[:56], p.split("douyin\\")[-1][:44]))
                        found += 1
                        if found > 25:
                            break
                except Exception:
                    pass
            if found > 25:
                break
    if found > 25:
        break