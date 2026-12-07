import sqlite3, shutil, os, json, re, sys

SRC = os.path.expanduser(r"~\AppData\Roaming\douyin")
WORK = os.path.expanduser(r"~\AppData\Local\Temp\opencode\dy_state")
os.makedirs(WORK, exist_ok=True)
out = []

def W(s):
    out.append(str(s))

W("=" * 70)
W("### tt_Cookies (SQLite)")
W("=" * 70)
cp = os.path.join(SRC, "tt_Cookies")
dst = os.path.join(WORK, "tt_Cookies_copy")
shutil.copyfile(cp, dst)
con = sqlite3.connect(dst)
cur = con.cursor()
cur.execute("SELECT name FROM sqlite_master WHERE type='table'")
tabs = [r[0] for r in cur.fetchall()]
W("tables: %s" % tabs)
for t in tabs:
    try:
        cur.execute("PRAGMA table_info(%s)" % t)
        cols = [c[1] for c in cur.fetchall()]
        W("  %s cols: %s" % (t, cols))
        cur.execute("SELECT * FROM %s" % t)
        rows = cur.fetchall()
        W("  rows: %d" % len(rows))
        for r in rows:
            W("   %s" % (r,))
    except Exception as e:
        W("  ERR %s: %s" % (t, e))
con.close()

W("")
W("=" * 70)
W("### config.json / tray_setting.json / app_guard_config.json")
W("=" * 70)
for f in ["config.json", "tray_setting.json", "app_guard_config.json", "Preferences"]:
    fp = os.path.join(SRC, f)
    if not os.path.exists(fp):
        continue
    W("--- %s ---" % f)
    try:
        txt = open(fp, encoding="utf-8", errors="replace").read()
        W(txt[:3000])
    except Exception as e:
        W("ERR %s" % e)

W("")
W("=" * 70)
W("### binary string scan for ids in MMKV / config blobs")
W("=" * 70)
KEYS = [b"webid", b"web_id", b"device_id", b"deviceId", b"iid", b"install_id",
        b"odin_tt", b"ttwid", b"msToken", b"ms_token", b"sessionid", b"sid_tt",
        b"uid_tt", b"passport", b"sec_uid", b"account", b"device_id_str",
        b"openudid", b"cdid", b"android_id", b"serial", b"guid", b"uuid",
        b"did", b"res", b"ab_version", b"version_code", b"channel", b"language"]
for f in ["douyin_app_config", "client_config_temp", "native_config_temp",
          "tt_electron_config", "douyin", "douyin-safe-mmkv", "log_sdk_v2.db"]:
    fp = os.path.join(SRC, f)
    if not os.path.exists(fp):
        continue
    data = open(fp, "rb").read()
    W("--- %s (%d bytes) ---" % (f, len(data)))
    hits = {}
    for k in KEYS:
        idxs = [m.start() for m in re.finditer(re.escape(k), data, re.I)][:4]
        if idxs:
            hits[k.decode()] = idxs
    for k, idxs in hits.items():
        for i in idxs:
            seg = data[max(0, i - 80): i + 200]
            # printable projection
            pr = "".join(chr(c) if 32 <= c < 127 else "." for c in seg)
            W("  [%s @0x%x] %s" % (k, i, pr))

W("")
W("=" * 70)
W("### Registry")
W("=" * 70)
import winreg
try:
    k = winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\ByteDance\douyin")
    i = 0
    while True:
        try:
            n, v, t = winreg.EnumValue(k, i)
            W("  %s = %s" % (n, v))
        except OSError:
            break
        i += 1
except Exception as e:
    W("ERR %s" % e)

open(os.path.join(WORK, "state_dump.txt"), "w", encoding="utf-8").write("\n".join(out))
print("lines=%d -> %s" % (len(out), os.path.join(WORK, "state_dump.txt")))