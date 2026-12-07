import re, ssl, urllib.request, urllib.parse, os, json, gzip, io

TTWID = ("<REDACTED_TTWID>"
         "865af9a2efaeceed1ba9a8cede61fba56a4f515c2dd13a84baf6690888b4fb94")
WEBID = "7630150606146504226"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/138.0.0.0 Safari/537.36")
CTX = ssl.create_default_context()
CTX.check_hostname = False
CTX.verify_mode = ssl.CERT_NONE

OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), r"out\webjs")
os.makedirs(OUT, exist_ok=True)
log = []
def W(s):
    log.append(str(s))
    print(s, flush=True)

HDRS = {
    "User-Agent": UA,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "zh-CN,zh;q=0.9",
    "Accept-Encoding": "gzip, deflate",
    "Cookie": "ttwid=%s; s_v_web_id=%s" % (TTWID, WEBID),
    "Upgrade-Insecure-Requests": "1",
}

def fetch(url, referer="https://www.douyin.com/", timeout=25):
    h = dict(HDRS)
    h["Referer"] = referer
    req = urllib.request.Request(url, headers=h)
    with urllib.request.urlopen(req, timeout=timeout, context=CTX) as r:
        raw = r.read()
        enc = r.headers.get("Content-Encoding", "")
        if "gzip" in enc:
            try: raw = gzip.decompress(raw)
            except Exception: pass
        return raw

W("[1] fetch homepage")
try:
    home = fetch("https://www.douyin.com/")
    W("  homepage bytes=%d" % len(home))
    html = home.decode("utf-8", "replace")
    open(os.path.join(OUT, "home.html"), "w", encoding="utf-8").write(html)
except Exception as e:
    W("  ERR %s: %s" % (type(e).__name__, e))
    html = ""

# 收集脚本 URL
urls = []
for m in re.finditer(r'(?:src|href)=["\']([^"\']+\.js[^"\']*)["\']', html):
    u = m.group(1)
    if u.startswith("//"): u = "https:" + u
    elif u.startswith("/"): u = "https://www.douyin.com" + u
    elif not u.startswith("http"): continue
    urls.append(u)
# 去掉扩展名 hash 差异，取唯一 base
seen = set()
uniq = []
for u in urls:
    k = re.sub(r"\.[0-9a-f]{8,}\.js", ".js", u)
    if k in seen: continue
    seen.add(k); uniq.append(u)
W("[2] script urls: %d (unique base %d)" % (len(urls), len(uniq)))
for u in uniq[:40]:
    W("   %s" % u)

NEEDLES = [b"UIFID_SECRET_KEY", b"UIFID_COOKIE_NAME", b"FP_SECRET_KEY",
           b"EvpKDF", b"removeUifidCookie", b"MAX_AGE", b"UA_COOKIE_NAME"]

W("[3] download & grep")
found = []
for i, u in enumerate(uniq[:60]):
    try:
        b = fetch(u)
    except Exception as e:
        W("   [%d] ERR %s :: %s" % (i, u.split("/")[-1][:50], e)); continue
    hits = [n.decode() for n in NEEDLES if n in b]
    name = "js_%02d_%s" % (i, re.sub(r"[^A-Za-z0-9._-]", "_", u.split("/")[-1])[:60])
    open(os.path.join(OUT, name), "wb").write(b)
    if hits:
        W("   *** [%d] %s  bytes=%d  HITS=%s" % (i, u.split("/")[-1][:60], len(b), hits))
        found.append((u, name, hits, len(b)))
    else:
        W("   [%d] %s bytes=%d" % (i, u.split("/")[-1][:60], len(b)))

W("")
W("[4] SUMMARY")
for u, n, h, sz in found:
    W("   %s -> %s (%d) %s" % (u, n, sz, h))
if not found:
    W("   (no UIFID SDK in homepage scripts; may be lazy-loaded chunk)")

open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), r"out\webjs_fetch.log"), "w", encoding="utf-8").write("\n".join(log))