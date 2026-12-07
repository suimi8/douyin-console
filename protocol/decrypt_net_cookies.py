import base64, ctypes, hashlib, json, os, shutil, sqlite3
from ctypes import wintypes
from Crypto.Cipher import AES

SRC = os.path.expanduser(r"~\AppData\Roaming\douyin")
WORK = os.path.expanduser(r"~\AppData\Local\Temp\opencode\dy_state")
os.makedirs(WORK, exist_ok=True)

class BLOB(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

def dpapi(d):
    i = BLOB(len(d), ctypes.cast(ctypes.create_string_buffer(d), ctypes.POINTER(ctypes.c_char)))
    o = BLOB()
    if not ctypes.windll.crypt32.CryptUnprotectData(ctypes.byref(i), None, None, None, None, 1, ctypes.byref(o)):
        raise OSError("dpapi")
    b = ctypes.string_at(o.pbData, o.cbData)
    ctypes.windll.kernel32.LocalFree(o.pbData)
    return b

ls = json.load(open(os.path.join(SRC, "Local State"), encoding="utf-8"))
KEY = dpapi(base64.b64decode(ls["os_crypt"]["encrypted_key"])[5:])[-32:]
print("aes_key=%s" % base64.b64encode(KEY).decode())

for src_name in ["Network\\Cookies", "tt_Cookies"]:
    sp = os.path.join(SRC, src_name)
    if not os.path.exists(sp):
        print("missing %s" % src_name); continue
    dst = os.path.join(WORK, "c_" + src_name.replace("\\", "_"))
    shutil.copyfile(sp, dst)
    # WAL/journal 合并
    for ext in ["-journal", "-wal"]:
        p = sp + ext
        if os.path.exists(p) and os.path.getsize(p) > 0:
            shutil.copyfile(p, dst + ext)
    con = sqlite3.connect(dst)
    try:
        rows = con.execute("SELECT host_key,name,encrypted_value,path,is_secure FROM cookies").fetchall()
    except Exception as e:
        print("%s: %s" % (src_name, e)); con.close(); continue
    con.close()
    print("\n=== %s : %d cookies ===" % (src_name, len(rows)))
    prefixes = {}
    for h, n, ev, p, sec in rows:
        if ev:
            pre = ev[:8].decode("latin1", "replace")
            prefixes[pre] = prefixes.get(pre, 0) + 1
    print("  ciphertext prefixes: %s" % prefixes)

    got = {}
    for h, n, ev, p, sec in rows:
        if not ev:
            continue
        for strip in (0, 3, 4):
            pl = ev[strip:]
            if len(pl) < 32 or (len(pl) - 16) % 16:
                continue
            for ivn, iv in (("embedded", pl[:16]), ("zero", b"\0" * 16), ("space", b" " * 16)):
                body = pl[16:] if ivn == "embedded" else pl
                if len(body) % 16 or not body:
                    continue
                try:
                    pt = AES.new(KEY, AES.MODE_CBC, iv).decrypt(body)
                except Exception:
                    continue
                pad = pt[-1]
                if not (1 <= pad <= 16):
                    continue
                pt = pt[:-pad]
                try:
                    s = pt.decode("utf-8")
                except Exception:
                    continue
                if sum(1 for c in s if 32 <= ord(c) < 127) / max(len(s), 1) > 0.95:
                    got[n] = (h, s, "strip%d/%s" % (strip, ivn))
                    break
            if n in got:
                break
    print("  decrypted: %d" % len(got))
    for n, (h, v, how) in sorted(got.items()):
        print("    %-42s %-18s = %s   [%s]" % (n, h, v[:70], how))
    if got:
        json.dump({n: v for n, (h, v, _) in got.items()},
                  open(os.path.join(WORK, "plain_cookies_%s.json" % src_name.replace("\\", "_")),
                       "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        print("  -> saved plain_cookies_%s.json" % src_name.replace("\\", "_"))