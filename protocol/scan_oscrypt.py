import re, os, sys

DLL = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), r"main_8.7.0.dll")
if not os.path.exists(DLL):
    DLL = r"E:\douyin\8.7.0\main.dll"

data = open(DLL, "rb").read()
print("loaded %s (%d bytes)" % (DLL, len(data)))

PATTERNS = [b"v10_tt", b"v10_", b"os_crypt", b"encrypted_key", b"device_id_salt",
            b"OSCrypt", b"EncryptCookie", b"DecryptCookie", b"AesEncrypt",
            b"CookieCrypto", b"cookie_crypt", b"tt_", b"scheme"]
out = []
for p in PATTERNS:
    idxs = [m.start() for m in re.finditer(re.escape(p), data)]
    print("%-18s hits=%d" % (p.decode(errors="replace"), len(idxs)))
    for i in idxs[:8]:
        seg = data[max(0, i - 120): i + 260]
        pr = "".join(chr(c) if 32 <= c < 127 else "." for c in seg)
        out.append("[%s @0x%x] %s" % (p.decode(errors="replace"), i, pr))

# also look for 32-byte constants near scheme strings
print("\n--- 32-byte literals in .rdata that look like keys (entropy-ish scan) ---")
sec = re.compile(rb"[\x20-\x7e]{8,}")
found = 0
for m in sec.finditer(data):
    s = m.group()
    if len(s) in (24, 32, 43, 44, 64) and re.fullmatch(rb"[A-Za-z0-9+/=]{22,64}", s):
        out.append("[b64? @0x%x len=%d] %s" % (m.start(), len(s), s.decode()))
        found += 1
        if found > 60:
            break

open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), r"out\oscrypt_scan.txt"), "w", encoding="utf-8").write("\n".join(out))
print("wrote out/oscrypt_scan.txt (%d lines)" % len(out))