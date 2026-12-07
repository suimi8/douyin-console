import os, ssl, urllib.request, gzip, hashlib

OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), r"out\sdksrc")
os.makedirs(OUT, exist_ok=True)
CTX = ssl.create_default_context()
CTX.check_hostname = False
CTX.verify_mode = ssl.CERT_NONE

URLS = [
    "https://lf-c-flwb.bytetos.com/obj/rc-client-security/web/glue/1.0.0.66/sdk-glue.js",
    "https://lf-c-flwb.bytetos.com/obj/rc-client-security/web/glue/1.0.0.64-fix.01/sdk-glue.js",
    "https://lf-c-flwb.bytetos.com/obj/rc-client-security/c-webmssdk/1.0.0.53/webmssdk.es5.js",
    "https://lf-c-flwb.bytetos.com/obj/rc-client-security/c-webmssdk/1.0.0.20/webmssdk.es5.js",
    "https://lf-c-flwb.bytetos.com/obj/rc-client-security/web/stable/1.0.1.20/bdms.js",
    "https://lf-c-flwb.bytetos.com/obj/rc-client-security/web/stable/1.0.1.19-fix.01/bdms.js",
    "https://p-pc-weboff.byteimg.com/tos-cn-i-9r5gewecjs/bdms_1.0.1.19_fix.js",
]

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/138.0.0.0 Safari/537.36")

def fetch(url):
    h = {"User-Agent": UA, "Accept": "*/*", "Accept-Encoding": "gzip, deflate",
         "Referer": "https://www.douyin.com/"}
    req = urllib.request.Request(url, headers=h)
    with urllib.request.urlopen(req, timeout=40, context=CTX) as r:
        raw = r.read()
        enc = r.headers.get("Content-Encoding", "")
        if "gzip" in enc:
            try:
                raw = gzip.decompress(raw)
            except Exception:
                pass
        return raw, r.status, dict(r.headers)

print("=== 抓取 SDK 源码 ===")
ok = []
for u in URLS:
    name = u.rsplit("/", 1)[-1]
    ver = u.split("/")[-2]
    fn = "%s_%s" % (ver.replace(".", "_"), name)
    dst = os.path.join(OUT, fn)
    if os.path.exists(dst) and os.path.getsize(dst) > 1000:
        print("  [skip] %s (%d B)" % (fn, os.path.getsize(dst)))
        ok.append((u, fn)); continue
    try:
        b, st, hd = fetch(u)
        open(dst, "wb").write(b)
        txt = b.decode("utf-8", "replace")
        marks = {k: txt.count(k) for k in
                 ("a_bogus", "X-Bogus", "frontierSign", "msToken", "X-MS-STUB",
                  "getToken", "webmssdk", "_SdkGlueInit", "0123456789abcdef") if k in txt}
        print("  [OK %d] %-46s %9d B  sha256=%s  marks=%s" % (
            st, fn, len(b), hashlib.sha256(b).hexdigest()[:16], marks))
        ok.append((u, fn))
    except Exception as e:
        print("  [ERR] %-46s %s" % (fn, e))

print("\n=== 下载结果 ===")
for f in sorted(os.listdir(OUT)):
    p = os.path.join(OUT, f)
    t = open(p, encoding="utf-8", errors="replace").read()
    print("  %-44s %9d B  a_bogus=%d X-Bogus=%d frontierSign=%d msToken=%d" % (
        f, os.path.getsize(p), t.count("a_bogus"), t.count("X-Bogus"),
        t.count("frontierSign"), t.count("msToken")))