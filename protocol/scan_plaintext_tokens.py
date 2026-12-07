import os, re, json

ROOT = os.path.expanduser(r"~\AppData\Roaming\douyin")
KEYS = [b"msToken", b"ms_token", b"sessionid", b"sessionid_ss", b"sid_tt", b"uid_tt",
        b"UIFID", b"odin_tt", b"passport_csrf_token", b"web_sign_token", b"ttwid",
        b"s_v_web_id", b"webid", b"web_id", b"device_id", b"iid", b"sec_uid",
        b"__ac_signature", b"verification_token", b"x-bogus", b"a_bogus",
        b"fp", b"bd_ticket"]

# 只扫 <= 8MB 的文件
MAXSZ = 8 * 1024 * 1024
files = []
for dp, dn, fn in os.walk(ROOT):
    for f in fn:
        p = os.path.join(dp, f)
        try:
            sz = os.path.getsize(p)
        except OSError:
            continue
        if 0 < sz <= MAXSZ:
            files.append((p, sz))
print("candidate files: %d" % len(files))

hits = {}
for p, sz in files:
    try:
        data = open(p, "rb").read()
    except Exception:
        continue
    for k in KEYS:
        for m in re.finditer(re.escape(k), data):
            i = m.start()
            seg = data[max(0, i - 60): i + 260]
            pr = "".join(chr(c) if 32 <= c < 127 else "." for c in seg)
            rel = os.path.relpath(p, ROOT)
            # 只保留有实际值的（后面跟着 = 或 : 且有内容）
            tail = pr[60:]
            if re.match(r"^[^A-Za-z0-9]{0,4}[A-Za-z0-9_\-]{6,}", tail):
                hits.setdefault(k.decode(), []).append((rel, i, pr))

for k, lst in sorted(hits.items(), key=lambda x: -len(x[1])):
    print("\n===== %s : %d =====" % (k, len(lst)))
    shown = 0
    for rel, i, pr in lst:
        # 过滤掉明显是 URL/键名列表的噪声
        if k in ("webid", "web_id", "fp", "iid", "did") and "://" in pr:
            continue
        print("  [%s @0x%x]" % (rel, i))
        print("    %s" % pr[:300])
        shown += 1
        if shown >= 4:
            break