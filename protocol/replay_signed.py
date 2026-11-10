import os as _os
_HERE = _os.path.dirname(_os.path.abspath(__file__))
_OUT = _os.path.abspath(_os.path.join(_HERE, "..", "out"))
import json, re, ssl, time, urllib.parse, urllib.request, urllib.error

F = _os.path.join(_OUT, "cookie_raw_strings.txt")
C = json.load(open(_os.path.join(_OUT, "cookie_parsed.json"), encoding="utf-8"))
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/138.0.0.0 Safari/537.36")
CTX = ssl.create_default_context(); CTX.check_hostname = False; CTX.verify_mode = ssl.CERT_NONE
COOKIE = "; ".join("%s=%s" % (k, v) for k, v in C.items())

# ---- 1. 从原始内存串中提取所有含 a_bogus 的完整 URL ----
text = open(F, encoding="utf-8", errors="replace").read()
signed = set()
for m in re.finditer(r"https?://[^\s\"'<>]*a_bogus=[^\s\"'<>]+", text):
    u = m.group()
    u = u.rstrip('.,;)]\'\"')
    if "a_bogus=" in u and len(u) > 60:
        signed.add(u)
print("captured signed URLs: %d" % len(signed))

# 统计路径
byp = {}
for u in signed:
    p = urllib.parse.urlparse(u).path
    byp.setdefault(p, []).append(u)
print("distinct paths: %d" % len(byp))
for p in sorted(byp)[:25]:
    print("   %-56s x%d" % (p, len(byp[p])))

# ---- 2. 重放测试 ----
def replay(u):
    h = {"User-Agent": UA, "Referer": "https://www.douyin.com/", "Origin": "https://www.douyin.com",
         "Cookie": COOKIE, "Accept": "application/json, text/plain, */*",
         "x-tt-passport-csrf-token": C.get("passport_csrf_token", "")}
    try:
        with urllib.request.urlopen(urllib.request.Request(u, headers=h), timeout=20, context=CTX) as r:
            b = r.read()
            try:
                j = json.loads(b.decode("utf-8", "replace"))
                return r.status, j.get("status_code"), len(b), j
            except Exception:
                return r.status, None, len(b), None
    except urllib.error.HTTPError as e:
        t = e.read()[:90].decode("utf-8", "replace")
        return e.code, None, 0, t
    except Exception as e:
        return 0, None, 0, str(e)

print("\n=== 重放捕获的真实签名 URL ===")
okc = 0
for p in sorted(byp)[:14]:
    u = byp[p][0]
    st, sc, ln, j = replay(u)
    mark = "OK " if (sc == 0 or (st == 200 and sc is None and ln > 0)) else "-- "
    note = ""
    if isinstance(j, str):
        note = j[:52]
    elif isinstance(j, dict) and sc not in (0, None):
        note = str(j.get("status_msg") or "")[:52]
    print("  %s %-46s http=%-4s sc=%-5s %8sB %s" % (mark, p[-46:], st, sc, ln, note))
    if mark == "OK ":
        okc += 1
    time.sleep(0.5)
print("\n重放成功: %d/%d" % (okc, min(len(byp), 14)))