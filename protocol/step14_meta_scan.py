import struct
from pathlib import Path

def load_pe(path):
    data = Path(path).read_bytes()
    e_lfanew = struct.unpack_from("<I", data, 0x3C)[0]
    coff = e_lfanew + 4
    nsec = struct.unpack_from("<H", data, coff + 2)[0]
    opt_size = struct.unpack_from("<H", data, coff + 16)[0]
    opt = coff + 20
    magic = struct.unpack_from("<H", data, opt)[0]
    if magic == 0x20b:
        image_base = struct.unpack_from("<Q", data, opt + 24)[0]
    else:
        image_base = struct.unpack_from("<I", data, opt + 28)[0]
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
    def va_of(rva):
        return image_base + rva
    def rva_of_va(va):
        return va - image_base
    def read_bytes(rva, n):
        off = rva_to_off(rva)
        if off is None:
            return None
        return data[off:off+n]
    def read_cstr(rva, maxlen=256):
        off = rva_to_off(rva)
        if off is None:
            return None
        end = data.find(b"\x00", off, off + maxlen)
        if end < 0:
            return data[off:off+maxlen]
        return data[off:end]
    return rva_to_off, off_to_rva, va_of, rva_of_va, read_bytes, read_cstr

# ---- sscronet: dump 0x180558710 ----
DLL = r"E:\douyin\8.7.0\sscronet.dll"
data, base, secs = load_pe(DLL)
r2o, o2r, va_of, rva_of_va, read_bytes, read_cstr = make_mapper(data, base, secs)

print("=== sscronet sections ===")
for s in secs:
    print("  %s va=0x%x vsize=0x%x raw=0x%x rawsize=0x%x" % s)
print("image_base=0x%x" % base)

# dump function candidate at 0x180558710
ENTRY = 0x180558710
start = rva_of_va(ENTRY)
print("\n=== dump 0x180558710 .. +0x200 ===")
blob = read_bytes(start, 0x200)
for i in range(0, len(blob), 16):
    rva = start + i
    row = blob[i:i+16]
    print("0x%x | %s | %s" % (
        va_of(rva), row.hex(),
        "".join(chr(b) if 32 <= b < 127 else "." for b in row),
    ))

# find prologue before 0x180558710 and callers
print("\n=== prologue search before 0x180558710 ===")
pre = read_bytes(start - 0x100, 0x100)
for i in range(len(pre) - 6):
    if pre[i:i+2] in (b"\x41\x57", b"\x41\x56", b"\x40\x53", b"\x40\x55") or pre[i:i+3] in (b"\x48\x89\x5c", b"\x48\x83\xec", b"\x48\x81\xec"):
        rva = start - 0x100 + i
        print("  0x%x: %s" % (va_of(rva), pre[i:i+8].hex()))

print("\n=== CALL rel32 to 0x180558710 ===")
text_va = 0x180001000
for s in secs:
    if s[0] == ".text":
        text_raw, text_size = s[3], s[4]
        break
found = []
for off in range(text_raw, text_raw + text_size - 5):
    if data[off] == 0xe8:
        disp = struct.unpack_from("<i", data, off + 1)[0]
        rva = o2r(off)
        if rva is None:
            continue
        if va_of(rva + 5 + disp) == ENTRY:
            found.append(va_of(rva))
print("callers of 0x180558710:", ["0x%x" % x for x in found[:30]], "count=", len(found))

# also find callers of StartTransaction-ish entry 0x180556f70 already known; find callers of 0x180555fbd
print("\n=== CALL rel32 to 0x180555fbd ===")
T2 = 0x180555fbd
found2 = []
for off in range(text_raw, text_raw + text_size - 5):
    if data[off] == 0xe8:
        disp = struct.unpack_from("<i", data, off + 1)[0]
        rva = o2r(off)
        if rva is None:
            continue
        if va_of(rva + 5 + disp) == T2:
            found2.append(va_of(rva))
print("callers:", ["0x%x" % x for x in found2[:20]], "count=", len(found2))

# ---- metasecml.dll scan ----
MML = r"E:\douyin\8.7.0\mssdk\metasecml.dll"
print("\n\n======== metasecml.dll ========")
mdata, mbase, msecs = load_pe(MML)
mr2o, mo2r, mva, mrva, mread, mcstr = make_mapper(mdata, mbase, msecs)
print("image_base=0x%x" % mbase)
for s in msecs:
    print("  %s va=0x%x vsize=0x%x raw=0x%x rawsize=0x%x" % s)

# exports
e_lfanew = struct.unpack_from("<I", mdata, 0x3C)[0]
opt = e_lfanew + 24
export_rva = struct.unpack_from("<I", mdata, opt + 112)[0]
if export_rva:
    exp = mr2o(export_rva)
    nnames = struct.unpack_from("<I", mdata, exp + 0x18)[0]
    names_rva = struct.unpack_from("<I", mdata, exp + 0x20)[0]
    nameptrs = struct.unpack_from("<I", mdata, exp + 0x10)
    print("\n=== metasecml exports (%d) ===" % nnames)
    for i in range(nnames):
        nrva = struct.unpack_from("<I", mdata, mo2r(names_rva) + i * 4)[0]
        s = mcstr(nrva)
        print("  %s" % (s.decode("ascii", errors="replace") if s else "?"))

# keyword search in metasecml
KEYWORDS = [
    b"x-gorgon", b"x-argus", b"x-khronos", b"x-ladon", b"x-tython",
    b"x-ss-dp", b"x-tt-bypass", b"md5", b"MD5", b"sha256", b"SHA256",
    b"xxtea", b"XXTEA", b"gorgon", b"argus", b"khronos",
    b"0404b0d3", b"9e3779b9",
]
print("\n=== keyword hits in metasecml ===")
for kw in KEYWORDS:
    idx = 0
    hits = []
    while True:
        j = mdata.find(kw, idx)
        if j < 0:
            break
        hits.append(j)
        idx = j + 1
        if len(hits) > 5:
            break
    if hits:
        for h in hits[:3]:
            rva = mo2r(h)
            print("  %r off=0x%x rva=%s va=%s" % (kw, h,
                  ("0x%x" % rva) if rva is not None else "-",
                  ("0x%x" % mva(rva)) if rva is not None else "-"))

# algorithm constants in metasecml text
print("\n=== const scans metasecml .text ===")
text = None
for s in msecs:
    if s[0] == ".text":
        text = mdata[s[3]:s[3]+s[4]]
        text_va = mbase + s[1]
        break
if text:
    CONSTS = {
        "md5_A": struct.pack("<I", 0x67452301),
        "md5_T1": struct.pack("<I", 0xd76aa478),
        "sha256_H0": struct.pack("<I", 0x6a09e667),
        "sha256_K0": struct.pack("<I", 0x428a2f98),
        "tea_delta32": struct.pack("<I", 0x9e3779b9),
        "xxtea_delta64": struct.pack("<Q", 0x9e3779b97f4a7c15),
        "aes_sbox_start": bytes([0x63,0x7c,0x77,0x7b,0xf2,0x6b,0x6f,0xc5]),
    }
    for name, pat in CONSTS.items():
        hits = []
        idx = 0
        while True:
            j = text.find(pat, idx)
            if j < 0:
                break
            hits.append(text_va + j)
            idx = j + 1
            if len(hits) > 8:
                break
        print("  %s: %s" % (name, ["0x%x" % h for h in hits]))

# sscronet: dump string_view targets fully
print("\n\n=== resolve sscronet string_view targets ===")
for va, ln in [
    (0x1807b46c0, 0x16), (0x1807de322, 0x0f), (0x1807b48d0, 0x16),
    (0x1807fcc80, 0x0a), (0x1807dc9e3, 0x1b), (0x1807acd28, 0x12),
    (0x1807b4698, 0x12), (0x18079640a, 0x01), (0x1807a7c1a, 0x04),
]:
    rva = rva_of_va(va)
    b = read_bytes(rva, ln)
    print("  0x%x len=%d: %r" % (va, ln, b))
