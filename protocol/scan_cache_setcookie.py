import os, re, glob

ROOTS = [
    os.path.expanduser(r"~\AppData\Roaming\douyin\Cache"),
    os.path.expanduser(r"~\AppData\Roaming\douyin\Code Cache"),
    os.path.expanduser(r"~\AppData\Roaming\douyin\Network"),
    os.path.expanduser(r"~\AppData\Roaming\douyin\Session Storage"),
    os.path.expanduser(r"~\AppData\Roaming\douyin\Local Storage"),
    os.path.expanduser(r"~\AppData\Roaming\douyin\Service Worker"),
    os.path.expanduser(r"~\AppData\Roaming\douyin\WebStorage"),
    os.path.expanduser(r"~\AppData\Roaming\douyin\GPUCache"),
]

NEEDLES = [b"set-cookie", b"Set-Cookie", b"sessionid_ss", b"sessionid=",
           b"UIFID", b"odin_tt", b"passport_csrf_token", b"ttwid=",
           b"s_v_web_id", b"__ac_nonce", b"msToken"]

hits = {}
nf = 0
for root in ROOTS:
    if not os.path.isdir(root):
        continue
    for dp, dn, fn in os.walk(root):
        for f in fn:
            p = os.path.join(dp, f)
            try:
                if os.path.getsize(p) > 64 * 1024 * 1024:
                    continue
                data = open(p, "rb").read()
            except Exception:
                continue
            nf += 1
            for n in NEEDLES:
                for m in re.finditer(re.escape(n), data):
                    i = m.start()
                    seg = data[max(0, i - 120): i + 700]
                    pr = "".join(chr(c) if 32 <= c < 127 else "." for c in seg)
                    hits.setdefault(n.decode(), []).append((p, i, pr))

print("files scanned: %d" % nf)
for n, lst in sorted(hits.items(), key=lambda x: -len(x[1])):
    print("\n########## %s : %d ##########" % (n, len(lst)))
    shown = 0
    for p, i, pr in lst:
        # 过滤纯键名噪声（后面不是 = 或 :）
        print("  [%s @0x%x]" % (p.replace(os.path.expanduser(r"~\AppData\Roaming\douyin") + os.sep, ""), i))
        print("    %s" % pr[:600])
        shown += 1
        if shown >= 5:
            break