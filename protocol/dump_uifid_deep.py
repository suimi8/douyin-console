import os, re, glob

CC = os.path.expanduser(r"~\AppData\Roaming\douyin\Code Cache\js\04c462308a23c506_0")
CACHE = os.path.expanduser(r"~\AppData\Roaming\douyin\Cache\Cache_Data")
out = []
def W(s): out.append(str(s))

# ---------- A. 字节码常量池邻域 ----------
data = open(CC, "rb").read()
W("=" * 78)
W("### A. bytecode constant pool neighborhood (0x15E00 - 0x16200)")
W("=" * 78)
seg = data[0x15E00:0x16200]
W("--- ASCII projection ---")
W("".join(chr(c) if 32 <= c < 127 else "." for c in seg))
W("")
W("--- hex ---")
for i in range(0, len(seg), 32):
    row = seg[i:i + 32]
    W("%08x  %s  |%s|" % (0x15E00 + i,
                          " ".join("%02x" % c for c in row),
                          "".join(chr(c) if 32 <= c < 127 else "." for c in row)))
W("")

# ---------- B. 找高熵字面量（可能是密钥） ----------
W("=" * 78)
W("### B. high-entropy literals (16..64 chars, base64/hex-like)")
W("=" * 78)
cands = []
for m in re.finditer(rb"[\x20-\x7e]{16,64}", data):
    s = m.group().decode("latin1")
    if not re.fullmatch(r"[A-Za-z0-9+/=_\-]{16,64}", s):
        continue
    # 排除普通标识符/单词
    if re.fullmatch(r"[A-Za-z_$][A-Za-z0-9_$]*", s):
        continue
    import math
    freq = {}
    for ch in s:
        freq[ch] = freq.get(ch, 0) + 1
    H = -sum((c / len(s)) * math.log2(c / len(s)) for c in freq.values())
    if H < 3.4:
        continue
    cands.append((H, m.start(), s))
cands.sort(reverse=True)
for H, off, s in cands[:60]:
    W("  H=%.2f @0x%-7x len=%-3d %s" % (H, off, len(s), s))
W("  total=%d" % len(cands))
W("")

# ---------- C. HTTP cache index 里的 js 脚本 URL ----------
W("=" * 78)
W("### C. script URLs from HTTP cache index")
W("=" * 78)
urls = set()
for p in glob.glob(os.path.join(CACHE, "index*")) + glob.glob(os.path.join(CACHE, "f_*"))[:400]:
    try:
        if os.path.getsize(p) > 8 * 1024 * 1024:
            continue
        b = open(p, "rb").read()
    except Exception:
        continue
    for m in re.finditer(rb"https://[A-Za-z0-9._\-/%\?=&:~]{10,300}", b):
        u = m.group().decode("latin1")
        if ".js" in u and ("douyin" in u or "byte" in u or "sstatic" in u):
            urls.add(u)
for u in sorted(urls)[:60]:
    W("  %s" % u)
W("  total=%d" % len(urls))

dst = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), r"out\uifid_deep.txt")
open(dst, "w", encoding="utf-8").write("\n".join(out))
print("wrote %s (%d lines); urls=%d; lit=%d" % (dst, len(out), len(urls), len(cands)))