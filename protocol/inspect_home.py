import re, os

p = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), r"out\webjs\home.html")
h = open(p, encoding="utf-8", errors="replace").read()
print("len=%d" % len(h))

# 1) 所有 .js 路径
paths = sorted(set(re.findall(r"[\w\-./:%]+\.js", h)))
print("\n### .js paths (%d)" % len(paths))
for x in paths[:40]:
    print("  " + x)

# 2) script 标签
tags = re.findall(r"<script[^>]*>", h)
print("\n### <script> tags: %d" % len(tags))
for t in tags[:12]:
    print("  " + t[:160])

# 3) 是否被风控/验证页
for kw in ["验证", "滑块", "captcha", "verify", "RENDER_DATA", "_ROUTER_DATA",
           "__pace_f", "secsdk", "location.href", "window.location"]:
    if kw in h:
        i = h.find(kw)
        print("\n### contains %r @%d" % (kw, i))
        print("   " + h[max(0, i - 150):i + 250].replace("\n", " ")[:400])

# 4) 前 900 字符
print("\n### head 900")
print(h[:900])

# 5) 所有外链域名
hosts = sorted(set(re.findall(r"https?://([A-Za-z0-9.\-]+)", h)))
print("\n### hosts (%d)" % len(hosts))
for x in hosts[:30]:
    print("  " + x)