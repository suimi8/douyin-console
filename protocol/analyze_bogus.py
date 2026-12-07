import os, re, json

CD = os.path.expanduser(r"~\AppData\Roaming\douyin\Cache\Cache_Data")
OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), r"out")

# ---------- A. 全缓存扫描 acrawler 定义 ----------
print("=" * 78)
print("### A. 扫描全部 Cache_Data 找 byted_acrawler 定义 / frontierSign 定义")
print("=" * 78)
PATS = [
    ("def_obj",   rb"byted_acrawler\s*=\s*\{"),
    ("def_prop",  rb"frontierSign\s*:\s*function"),
    ("def_assign",rb"frontierSign\s*=\s*function"),
    ("def_arrow", rb"frontierSign\s*=\s*\("),
    ("jsvmprt",   rb"_\$jsvmprt"),
    ("jsvm",      rb"jsvm"),
    ("abogus_fn", rb"function\s+abogus|abogus\s*=\s*function"),
    ("bogus_str", rb"[aA]_?bogus"),
]
found = {}
for f in sorted(os.listdir(CD)):
    p = os.path.join(CD, f)
    try:
        if os.path.getsize(p) > 80 * 1024 * 1024 or os.path.getsize(p) == 0:
            continue
        d = open(p, "rb").read()
    except Exception:
        continue
    for name, pat in PATS:
        n = len(re.findall(pat, d))
        if n:
            found.setdefault(name, []).append((f, n, os.path.getsize(p)))
for name, lst in found.items():
    print("\n%s:" % name)
    for f, n, sz in sorted(lst, key=lambda x: -x[1])[:10]:
        print("   x%-4d %-16s %d B" % (n, f, sz))

# ---------- B. 完整签名 URL 样本分析 ----------
print("\n" + "=" * 78)
print("### B. 捕获的 a_bogus 样本结构分析")
print("=" * 78)
F = os.path.join(OUT, "cookie_raw_strings.txt")
text = open(F, encoding="utf-8", errors="replace").read()
urls = set()
for m in re.finditer(r"https?://[^\s\"'<>]*a_bogus=[^\s\"'<>]+", text):
    u = m.group().rstrip('.,;)]\'\"')
    if "a_bogus=" in u:
        urls.add(u)

samples = sorted(urls)
print("total signed URLs: %d\n" % len(samples))
for u in samples[:6]:
    print("-" * 70)
    print(u[:400])

# 统计 a_bogus 长度分布与字符集
from urllib.parse import urlparse, parse_qs
ab_vals, chars = [], set()
for u in urls:
    q = parse_qs(urlparse(u).query)
    for v in q.get("a_bogus", []):
        ab_vals.append(v)
        chars.update(v)
print("\n" + "=" * 78)
print("### C. a_bogus 值特征")
print("=" * 78)
lens = {}
for v in ab_vals:
    lens[len(v)] = lens.get(len(v), 0) + 1
print("lengths: %s" % sorted(lens.items()))
print("charset (%d): %s" % (len(chars), "".join(sorted(chars))))
import collections
print("first-char distribution: %s" % collections.Counter(v[0] for v in ab_vals).most_common())
print("\nall samples:")
for v in sorted(set(ab_vals)):
    print("  len=%-3d %s" % (len(v), v))