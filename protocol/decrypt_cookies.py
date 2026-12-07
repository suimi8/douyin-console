import base64, json, os, sqlite3, shutil, ctypes, hashlib
from ctypes import wintypes

SRC = os.path.expanduser(r"~\AppData\Roaming\douyin")
WORK = os.path.expanduser(r"~\AppData\Local\Temp\opencode\dy_state")
OUT = os.path.join(WORK, "cookies_decrypted.txt")

lines = []
def W(s): lines.append(str(s))

# ---------- DPAPI ----------
class DATA_BLOB(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]
CRYPTPROTECT_UI_FORBIDDEN = 0x01

def dpapi_unprotect(data: bytes) -> bytes:
    inb = DATA_BLOB(len(data), ctypes.cast(ctypes.create_string_buffer(data), ctypes.POINTER(ctypes.c_char)))
    outb = DATA_BLOB()
    ok = ctypes.windll.crypt32.CryptUnprotectData(
        ctypes.byref(inb), None, None, None, None, CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(outb))
    if not ok:
        raise OSError("CryptUnprotectData failed %d" % ctypes.GetLastError())
    buf = ctypes.string_at(outb.pbData, outb.cbData)
    ctypes.windll.kernel32.LocalFree(outb.pbData)
    return buf

# ---------- Local State key ----------
ls = json.load(open(os.path.join(SRC, "Local State"), encoding="utf-8"))
enc = base64.b64decode(ls["os_crypt"]["encrypted_key"])
assert enc[:5] == b"DPAPI", enc[:8]
key_blob = dpapi_unprotect(enc[5:])
aes_key = key_blob[-32:] if len(key_blob) >= 32 else key_blob
W("### os_crypt")
W("dpapi unwrapped len=%d aes_key(b64)=%s" % (len(key_blob), base64.b64encode(aes_key).decode()))

prefs = json.load(open(os.path.join(SRC, "Preferences"), encoding="utf-8"))
salt = prefs.get("electron", {}).get("media", {}).get("device_id_salt", "")
W("device_id_salt=%s" % salt)

# ---------- AES ----------
try:
    from Crypto.Cipher import AES
    HAVE_CRYPTO = True
except Exception:
    HAVE_CRYPTO = False
if not HAVE_CRYPTO:
    try:
        import cryptography
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
        HAVE_CRYPTO = "cryptography"
    except Exception:
        HAVE_CRYPTO = False

def try_aes_cbc(key, data, ivmode="zero"):
    """data already stripped of the scheme prefix"""
    if not HAVE_CRYPTO:
        return None
    try:
        if ivmode == "embedded":
            iv, body = data[:16], data[16:]
        else:
            iv, body = b" " * 16, data
        if HAVE_CRYPTO == "cryptography":
            d = Cipher(algorithms.AES(key), modes.CBC(iv)).decryptor()
            pt = d.update(body) + d.finalize()
            return pt
        else:
            return AES.new(key, AES.MODE_CBC, iv).decrypt(body)
    except Exception:
        return None

def is_plain(s):
    if not s or len(s) < 2:
        return False
    try:
        s.encode("ascii")
    except Exception:
        return False
    ok = sum(1 for c in s if 32 <= ord(c) < 127)
    return ok / len(s) > 0.95

def show(pt):
    if not pt:
        return None
    # strip PKCS7
    pad = pt[-1]
    if 1 <= pad <= 16:
        pt = pt[:-pad]
    return pt

# ---------- load cookies ----------
cp = os.path.join(SRC, "tt_Cookies")
dst = os.path.join(WORK, "tt_Cookies_copy")
shutil.copyfile(cp, dst)
con = sqlite3.connect(dst)
cur = con.cursor()
cur.execute("SELECT host_key,name,encrypted_value,path,is_secure,is_httponly,expires_utc FROM cookies ORDER BY host_key,name")
rows = cur.fetchall()
con.close()

W("")
W("### decryption attempts (%d cookies)" % len(rows))

KEYS = {}
KEYS["os_crypt_aes"] = aes_key
if salt:
    s = bytes.fromhex(salt)
    KEYS["salt_raw16"] = s[:16]
    KEYS["md5_salt"] = hashlib.md5(s).digest()
    KEYS["md5_salt_ud"] = hashlib.md5(s + SRC.encode()).digest()

# scheme prefixes to strip: full length matters (v10_tt is 7 bytes, may embed IV)
PREFIXES = [b"v10_tt", b"v10_", b"v11_tt"]

results = {}
for host, name, encv, path, sec, http, exp in rows:
    if not encv:
        continue
    for pref in PREFIXES:
        if not encv.startswith(pref):
            continue
        payload = encv[len(pref):]
        for kn, k in KEYS.items():
            for ivmode in ("embedded", "zero"):
                pt = show(try_aes_cbc(k, payload, ivmode))
                if not pt:
                    continue
                try:
                    s = pt.decode("utf-8")
                except Exception:
                    continue
                if is_plain(s):
                    results.setdefault(kn + "/" + pref.decode() + "/" + ivmode, {})[name] = (host, s)
                    break

W("decryption scheme winners: %s" % list(results.keys()))
for kn, d in results.items():
    W("")
    W("=== scheme %s : %d cookies ===" % (kn, len(d)))
    for name, (host, val) in sorted(d.items()):
        W("  %-40s %-20s = %s" % (name, host, val[:120]))

open(OUT, "w", encoding="utf-8").write("\n".join(lines))
print("wrote %s (%d lines); schemes=%s" % (OUT, len(lines), list(results.keys())))
for name, (host, val) in sorted(results.get("os_crypt_aes", {}).items()):
    print("  %-30s = %s" % (name, val[:80]))