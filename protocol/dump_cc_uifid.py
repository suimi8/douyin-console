import os, re, struct

CC = os.path.expanduser(r"~\AppData\Roaming\douyin\Code Cache\js")
out = []
def W(s): out.append(str(s))

def dump(path, label, maxstr=6000):
    data = open(path, "rb").read()
    W("#" * 78)
    W("### %s  (%s, %d bytes)" % (label, os.path.basename(path), len(data)))
    W("#" * 78)
    # 头部：Code Cache entry 前 128 字节常含 key/url 哈希与时间戳
    W("--- head hex (128B) ---")
    W(" ".join("%02x" % c for c in data[:128]))
    # 尝试在头部找 URL（ASCII）
    head = data[:4096]
    urls = re.findall(rb"https?://[\x20-\x7e]{10,300}", head)
    if urls:
        W("--- urls in head ---")
        for u in urls[:6]:
            W("  %s" % u.decode("latin1"))

    # V8 字节码里的字符串常量：提取所有 >=6 的可打印 ASCII
    W("--- string constants (>=6 chars) ---")
    seen = set()
    cnt = 0
    for m in re.finditer(rb"[\x20-\x7e]{6,}", data):
        s = m.group().decode("latin1")
        if s in seen:
            continue
        seen.add(s)
        W("  @0x%-7x %s" % (m.start(), s[:200]))
        cnt += 1
        if cnt >= maxstr:
            break
    W("  (total distinct=%d)" % len(seen))
    W("")

if __name__ == "__main__":
    targets = []
    for f in os.listdir(CC):
        p = os.path.join(CC, f)
        try:
            data = open(p, "rb").read()
        except Exception:
            continue
        if b"UIFID_SECRET_KEY" in data or b"UIFID_COOKIE_NAME" in data:
            targets.append((p, len(data)))
    W("UIFID-related code cache entries: %d" % len(targets))
    for p, sz in sorted(targets, key=lambda x: -x[1]):
        W("  %s  %d bytes" % (os.path.basename(p), sz))
    W("")
    for p, sz in sorted(targets, key=lambda x: -x[1])[:4]:
        dump(p, "UIFID SDK")

    dst = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), r"out\cc_uifid_strings.txt")
    open(dst, "w", encoding="utf-8").write("\n".join(out))
    print("wrote %s (%d lines)" % (dst, len(out)))