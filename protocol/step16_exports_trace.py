import struct, math
from pathlib import Path
from collections import Counter

def load_pe(path):
    data = Path(path).read_bytes()
    e_lfanew = struct.unpack_from("<I", data, 0x3C)[0]
    coff = e_lfanew + 4
    nsec = struct.unpack_from("<H", data, coff + 2)[0]
    opt_size = struct.unpack_from("<H", data, coff + 16)[0]
    opt = coff + 20
    magic = struct.unpack_from("<H", data, opt)[0]
    image_base = struct.unpack_from("<Q", data, opt + 24)[0] if magic == 0x20b else struct.unpack_from("<I", data, opt + 28)[0]
    sec_off = opt + opt_size
    secs = []
    for i in range(nsec):
        o = sec_off + i * 40
        name = data[o:o+8].split(b"\x00", 1)[0].decode("ascii", errors="replace")
        vsize = struct.unpack_from("<I", data, o + 8)[0]
        va = struct.unpack_from("<I", data, o + 12)[0]
        rawsize = struct.unpack_from("<I", data, o + 16)[0]
        raw = struct.unpack_from("<I", data, o + 20)[0]
        secs.append((name, va, vsize, raw, rawsize))
    return data, image_base, secs

def make_mapper(data, image_base, secs):
    def rva_to_off(rva):
        for name, va, vsize, raw, rawsize in secs:
            size = max(vsize, rawsize)
            if va <= rva < va + size:
                return raw + (rva - va)
        return None
    def off_to_rva(off):
        for name, va, vsize, raw, rawsize in secs:
            if raw <= off < raw + rawsize:
                return va + (off - raw)
        return None
    def va_of(rva): return image_base + rva
    def rva_of_va(va): return va - image_base
    def read_bytes(rva, n):
        off = rva_to_off(rva)
        return None if off is None else data[off:off+n]
    def read_cstr(rva, maxlen=256):
        off = rva_to_off(rva)
        if off is None: return None
        end = data.find(b"\x00", off, off + maxlen)
        return data[off:end if end >= 0 else off+maxlen]
    return rva_to_off, off_to_rva, va_of, rva_of_va, read_bytes, read_cstr

def find_calls_to(data, o2r, va_of, text_raw, text_size, target):
    found = []
    for off in range(text_raw, text_raw + text_size - 5):
        b0 = data[off]
        if b0 in (0xe8, 0xe9):
            disp = struct.unpack_from("<i", data, off + 1)[0]
            rva = o2r(off)
            if rva is None: continue
            if va_of(rva + 5 + disp) == target:
                found.append((va_of(rva), "jmp" if b0 == 0xe9 else "call"))
    return found

def dump_fn(data, o2r, va_of, rva_of_va, va, n=0x80):
    rva = rva_of_va(va)
    blob = read_bytes(rva, n) if False else None
    off = o2r(rva)
    if off is None:
        print("  (unmapped 0x%x)" % va)
        return
    blob = data[off:off+n]
    for i in range(0, len(blob), 16):
        r = rva + i
        row = blob[i:i+16]
        print("0x%x | %s | %s" % (va_of(r), row.hex(),
              "".join(chr(b) if 32 <= b < 127 else "." for b in row)))

# ---- metasecml ----
MML = r"E:\douyin\8.7.0\mssdk\metasecml.dll"
mdata, mbase, msecs = load_pe(MML)
mr2o, mo2r, mva, mrva, mread, mcstr = make_mapper(mdata, mbase, msecs)
mtext_raw = mtext_size = None
for s in msecs:
    if s[0] == ".text":
        mtext_raw, mtext_size = s[3], s[4]
        break

print("======== MSBridgeML / MSBridgeOV @ 0x18001eeb0 ========")
print("--- dump 0x18001eeb0 .. +0x120 ---")
dump_fn(mdata, mo2r, mva, mrva, 0x18001eeb0, 0x120)
print("\n--- callers of 0x18001eeb0 ---")
c = find_calls_to(mdata, mo2r, mva, mtext_raw, mtext_size, 0x18001eeb0)
print("  count=%d" % len(c))
for a, k in c[:30]:
    print("  %s @ 0x%x" % (k, a))

print("\n======== o0o0 @ 0x18001b040 ========")
print("--- dump 0x18001b040 .. +0x120 ---")
dump_fn(mdata, mo2r, mva, mrva, 0x18001b040, 0x120)
print("\n--- callers of 0x18001b040 ---")
c2 = find_calls_to(mdata, mo2r, mva, mtext_raw, mtext_size, 0x18001b040)
print("  count=%d" % len(c2))
for a, k in c2[:30]:
    print("  %s @ 0x%x" % (k, a))

print("\n======== MD5 wrapper @ 0x1800ec420 callers of caller 0x180066f4d ========")
print("--- dump 0x180066f20 .. +0x60 ---")
dump_fn(mdata, mo2r, mva, mrva, 0x180066f20, 0x60)
print("\n--- callers of 0x180066f4d region: try 0x180066f00 as start ---")
for cand in (0x180066f00, 0x180066f10, 0x180066f20, 0x180066f30, 0x180066f40, 0x180066f4d):
    cc = find_calls_to(mdata, mo2r, mva, mtext_raw, mtext_size, cand)
    if cc:
        print("  0x%x callers: %s" % (cand, ["0x%x" % a for a, _ in cc[:10]]))

print("\n======== TEA delta sites ========")
for tea_va in (0x18006f80d, 0x18006f849, 0x1800e99e2, 0x18017fd85):
    print("--- context 0x%x ---" % (tea_va - 0x10))
    dump_fn(mdata, mo2r, mva, mrva, tea_va - 0x10, 0x30)

# search base64 alphabet / gorgon-ish constants
print("\n======== metasecml: base64 alphabet & special constants ========")
for kw in [
    b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/",
    b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_",
    b"0404b0d3", b"0404B0D3",
    bytes([0x04, 0x04, 0xb0, 0xd3]),
    b"0404",
]:
    idx = 0
    hits = []
    while True:
        j = mdata.find(kw, idx)
        if j < 0: break
        hits.append(j)
        idx = j + 1
        if len(hits) > 3: break
    if hits:
        for h in hits[:2]:
            rva = mo2r(h)
            print("  %r off=0x%x va=%s" % (kw[:40], h, ("0x%x" % mva(rva)) if rva is not None else "-"))
    else:
        print("  %r: none" % (kw[:40],))

# scan metasecml .text for absolute qword 0x0404b0d3 or gorgon-ish immediates as LE
print("\n======== metasecml immediate scan: 0x0404b0d3 / 0xd3b00404 ========")
for pat, label in [
    (struct.pack("<I", 0x0404b0d3), "0404b0d3"),
    (struct.pack("<I", 0xd3b00404), "d3b00404"),
    (struct.pack("<I", 0xb0d30404), "b0d30404"),
]:
    hits = []
    idx = 0
    while True:
        j = mdata.find(pat, idx, mtext_raw + mtext_size)
        if j < 0: break
        hits.append(mva(mo2r(j)))
        idx = j + 1
        if len(hits) > 5: break
    print("  %s: %s" % (label, ["0x%x" % h for h in hits] or "none"))

# sscronet: also scan for 0404b0d3 as immediate
print("\n======== sscronet immediate scan: 0404b0d3 ========")
SDLL = r"E:\douyin\8.7.0\sscronet.dll"
sdata, sbase, ssecs = load_pe(SDLL)
sr2o, so2r, sva, srva, sread, scstr = make_mapper(sdata, sbase, ssecs)
stext_raw = stext_size = None
for s in ssecs:
    if s[0] == ".text":
        stext_raw, stext_size = s[3], s[4]
        break
for pat, label in [
    (struct.pack("<I", 0x0404b0d3), "0404b0d3"),
    (struct.pack("<I", 0xd3b00404), "d3b00404"),
]:
    hits = []
    idx = 0
    while True:
        j = sdata.find(pat, idx, stext_raw + stext_size)
        if j < 0: break
        hits.append(sva(so2r(j)))
        idx = j + 1
        if len(hits) > 5: break
    print("  %s: %s" % (label, ["0x%x" % h for h in hits] or "none"))

# dump 0x18055dd0 callers' context (who calls StartTransaction-ish)
print("\n======== sscronet: dump around CALL sites to 0x18055dd0 ========")
for site in (0x180555656, 0x1805567d2, 0x180559bc3):
    print("--- CALL site 0x%x ---" % site)
    dump_fn(sdata, so2r, sva, srva, site - 0x20, 0x40)

# list nearby douyin DLLs that might hold the signer
print("\n======== douyin tree DLL inventory (mssdk + root, top-level) ========")
root = Path(r"E:\douyin\8.7.0")
for p in sorted(root.rglob("*.dll")):
    try:
        sz = p.stat().st_size
        print("  %8d  %s" % (sz, p.relative_to(root)))
    except Exception as e:
        print("  ERR %s %s" % (p, e))
