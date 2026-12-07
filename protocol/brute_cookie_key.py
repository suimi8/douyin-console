import base64, ctypes, hashlib, json, os, shutil, sqlite3, itertools
from ctypes import wintypes
from Crypto.Cipher import AES

SRC = os.path.expanduser(r"~\AppData\Roaming\douyin")
WORK = os.path.expanduser(r"~\AppData\Local\Temp\opencode\dy_state")

class BLOB(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

def dpapi(data):
    i = BLOB(len(data), ctypes.cast(ctypes.create_string_buffer(data), ctypes.POINTER(ctypes.c_char)))
    o = BLOB()
    ok = ctypes.windll.crypt32.CryptUnprotectData(ctypes.byref(i), None, None, None, None, 1, ctypes.byref(o))
    if not ok:
        raise OSError("dpapi fail")
    b = ctypes.string_at(o.pbData, o.cbData)
    ctypes.windll.kernel32.LocalFree(o.pbData)
    return b

ls = json.load(open(os.path.join(SRC, "Local State"), encoding="utf-8"))
blob = dpapi(base64.b64decode(ls["os_crypt"]["encrypted_key"])[5:])
KEY = blob[-32:]
prefs = json.load(open(os.path.join(SRC, "Preferences"), encoding="utf-8"))
SALT = prefs.get("electron", {}).get("media", {}).get("device_id_salt", "")
saltb = bytes.fromhex(SALT)

print("aes_key      = %s" % base64.b64encode(KEY).decode())
print("device_salt  = %s" % SALT)

# ---------- candidate keys ----------
cands = {}
cands["dpapi32"] = KEY
cands["dpapi32_rev"] = KEY[::-1]
cands["salt16"] = saltb[:16]
cands["md5(saltb)"] = hashlib.md5(saltb).digest()
cands["md5(saltstr)"] = hashlib.md5(SALT.encode()).digest()
cands["sha256(saltb)"] = hashlib.sha256(saltb).digest()
cands["sha256(saltstr)"] = hashlib.sha256(SALT.encode()).digest()
cands["md5(key+salt)"] = hashlib.md5(KEY + saltb).digest()
cands["md5(salt+key)"] = hashlib.md5(saltb + KEY).digest()
for n in (1000, 10000):
    cands["pbkdf2_%d" % n] = hashlib.pbkdf2_hmac("sha1", KEY, saltb, n, 32)
    cands["pbkdf2s_%d" % n] = hashlib.pbkdf2_hmac("sha1", SALT.encode(), saltb, n, 32)
cands["xor"] = bytes(a ^ b for a, b in zip(KEY, (saltb * 2)[:32]))
cands["saltstr16"] = (SALT.encode()[:16] + b"\0" * 16)[:32]
cands["md5(KEY)"] = hashlib.md5(KEY).digest()

IVS = {
    "embedded": None,
    "zero16": b"\x00" * 16,
    "space16": b" " * 16,
    "peanuts": hashlib.md5(b"peanuts").digest(),
}

def try_dec(key, payload, ivmode):
    try:
        if ivmode == "embedded":
            if len(payload) <= 16 or (len(payload) - 16) % 16:
                return None
            iv, body = payload[:16], payload[16:]
        else:
            iv, body = ivmode, payload
        if len(body) % 16 or not body:
            return None
        pt = AES.new(key, AES.MODE_CBC, iv).decrypt(body)
        pad = pt[-1]
        if not (1 <= pad <= 16):
            return None
        pt = pt[:-pad]
        return pt
    except Exception:
        return None

def looks_text(b):
    if not b or len(b) < 3:
        return None
    try:
        s = b.decode("utf-8")
    except Exception:
        return None
    if sum(1 for c in s if 32 <= ord(c) < 127) / len(s) < 0.95:
        return None
    return s

# ---------- load cookies ----------
dst = os.path.join(WORK, "tt_Cookies_copy")
shutil.copyfile(os.path.join(SRC, "tt_Cookies"), dst)
con = sqlite3.connect(dst)
rows = con.execute("SELECT host_key,name,encrypted_value FROM cookies "
                   "WHERE encrypted_value IS NOT NULL AND length(encrypted_value)>10").fetchall()
con.close()
print("cookies with ciphertext: %d\n" % len(rows))

STRIPS = [0, 3, 4, 5, 6, 7, 8]
B64 = [False, True]

winners = {}
for host, name, ev in rows:
    for strip in STRIPS:
        payload = ev[strip:]
        if not payload or len(payload) < 16:
            continue
        cands_payload = [("raw", payload)]
        if B64 and strip >= 3:
            try:
                dec = base64.b64decode(payload, validate=False)
                if len(dec) >= 16:
                    cands_payload.append(("b64", dec))
            except Exception:
                pass
        for tag, pl in cands_payload:
            for kn, k in cands.items():
                for ivn, iv in IVS.items():
                    pt = try_dec(k, pl, iv)
                    if not pt:
                        continue
                    s = looks_text(pt)
                    if s:
                        key_id = "%s|%s|strip%d|%s|%s" % (kn, tag, strip, ivn, name)
                        winners.setdefault("%s|%s|strip%d|%s" % (kn, tag, strip, ivn),
                                           {})[name] = (host, s)

if not winners:
    print("!! no winning key/prefix/IV combination found")
else:
    for combo, d in winners.items():
        print("=== WINNER %s : %d cookies ===" % (combo, len(d)))
        for n, (h, v) in sorted(d.items()):
            print("   %-46s %-18s = %s" % (n, h, v[:100]))
        print()

json.dump({k: {n: [h, v] for n, (h, v) in d.items()} for k, d in winners.items()},
          open(os.path.join(WORK, "cookie_winners.json"), "w", encoding="utf-8"),
          ensure_ascii=False, indent=1)
print("done")