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

def find_calls_to(data, o2r, va_of, text_raw, text_size, target):
    found = []
    for off in range(text_raw, text_raw + text_size - 5):
        b0 = data[off]
        if b0 in (0xe8, 0xe9):
            disp = struct.unpack_from("<i", data, off + 1)[0]
            rva = o2r(off)
            if rva is None:
                continue
            if va_of(rva + 5 + disp) == target:
                found.append((va_of(rva), "jmp" if b0 == 0xe9 else "call"))
    return found

def find_lea_rdata(data, o2r, va_of, rva_of_va, secs, target_va):
    """Find LEA rip-relative that resolve to target_va (or within 0x20 of it)."""
    t_rva = rva_of_va(target_va)
    found = []
    for s in secs:
        if s[0] != ".text":
            continue
        raw, size = s[3], s[4]
        for off in range(raw, raw + size - 7):
            # lea r64, [rip+disp32] : 48 8d XX disp32  or 4c 8d XX disp32
            if data[off] in (0x48, 0x4c) and data[off+1] == 0x8d:
                modrm = data[off+2]
                if (modrm & 0xC7) == 0x05:  # mod=00 rm=101 = rip-rel
                    disp = struct.unpack_from("<i", data, off + 3)[0]
                    rva = o2r(off)
                    if rva is None:
                        continue
                    abs_rva = rva + 7 + disp
                    if t_rva is not None and abs_rva == t_rva:
                        found.append(va_of(rva))
    return found

def dump_ascii(data, o2r, va_of, va, n=64):
    rva = va - 0x180000000
    off = o2r(rva)
    if off is None:
        return "?"
    blob = data[off:off+n]
    return "".join(chr(b) if 32 <= b < 127 else "." for b in blob)

# ---- 1) sscronet: find function start containing 0x180555fbd and its callers ----
DLL = r"E:\douyin\8.7.0\sscronet.dll"
data, base, secs = load_pe(DLL)
r2o, o2r, va_of, rva_of_va, read_bytes, read_cstr = make_mapper(data, base, secs)
text_raw = text_size = None
for s in secs:
    if s[0] == ".text":
        text_raw, text_size = s[3], s[4]
        break

print("=== find prologue before 0x180555fbd ===")
CALLSITE = 0x180555fbd
cs_rva = rva_of_va(CALLSITE)
pre = read_bytes(cs_rva - 0x200, 0x200)
for i in range(len(pre) - 8):
    if pre[i:i+2] in (b"\x41\x57", b"\x41\x56", b"\x41\x55", b"\x41\x54",
                       b"\x55", b"\x53", b"\x56", b"\x57") or \
       pre[i:i+3] in (b"\x48\x89\x5c", b"\x48\x83\xec", b"\x48\x81\xec", b"\x40\x53",
                      b"\x48\x8b\xec", b"\x48\x85\xdb", b"\x48\x8b\x05"):
        rva = cs_rva - 0x200 + i
        print("  0x%x: %s" % (va_of(rva), pre[i:i+12].hex()))

# look for FF 15 / FF 25 / E8 / E9 targeting 0x180555fbd's function (we'll try several starts)
print("\n=== scan CALL/JMP rel32 to mid-range 0x180555800-0x180556000 ===")
# find any E8/E9 whose target is in the StartTransaction function region
targets = set()
for off in range(text_raw, text_raw + text_size - 5):
    if data[off] in (0xe8, 0xe9):
        disp = struct.unpack_from("<i", data, off + 1)[0]
        rva = o2r(off)
        if rva is None:
            continue
        t = va_of(rva + 5 + disp)
        if 0x180555800 <= t <= 0x180556000:
            targets.add((va_of(rva), t, "jmp" if data[off] == 0xe9 else "call"))
for item in sorted(targets)[:40]:
    print("  CALL/JMP @ 0x%x -> 0x%x %s" % item)
print("count=", len(targets))

# LEA xrefs to MD5_T1 0x180428bd7 and hex lower table 0x1807978a4
print("\n=== LEA xrefs to MD5_T1 @ 0x180428bd7 ===")
for a in find_lea_rdata(data, o2r, va_of, rva_of_va, secs, 0x180428bd7)[:20]:
    print("  LEA @ 0x%x" % a)

print("\n=== LEA xrefs to hex_lower @ 0x1807978a4 ===")
for a in find_lea_rdata(data, o2r, va_of, rva_of_va, secs, 0x1807978a4)[:20]:
    print("  LEA @ 0x%x" % a)

print("\n=== LEA xrefs to SHA256_K @ 0x180423680 ===")
for a in find_lea_rdata(data, o2r, va_of, rva_of_va, secs, 0x180423680)[:20]:
    print("  LEA @ 0x%x" % a)

# dump around 0x180555fbd more (the call target context)
print("\n=== dump 0x180555f90 .. +0x80 (around CALL to StartTransaction) ===")
blob = read_bytes(rva_of_va(0x180555f90), 0x80)
for i in range(0, len(blob), 16):
    rva = rva_of_va(0x180555f90) + i
    row = blob[i:i+16]
    print("0x%x | %s | %s" % (va_of(rva), row.hex(),
          "".join(chr(b) if 32 <= b < 127 else "." for b in row)))

# ---- 2) metasecml.dll: fix exports, MD5 callers, more keywords ----
MML = r"E:\douyin\8.7.0\mssdk\metasecml.dll"
print("\n\n======== metasecml.dll (detailed) ========")
mdata, mbase, msecs = load_pe(MML)
mr2o, mo2r, mva, mrva, mread, mcstr = make_mapper(mdata, mbase, msecs)
mtext_raw = mtext_size = None
for s in msecs:
    if s[0] == ".text":
        mtext_raw, mtext_size = s[3], s[4]
        break

# proper export parse
e_lfanew = struct.unpack_from("<I", mdata, 0x3C)[0]
opt = e_lfanew + 24
export_rva = struct.unpack_from("<I", mdata, opt + 112)[0]
print("export_rva=0x%x" % export_rva)
if export_rva:
    exp = mr2o(export_rva)
    nnames = struct.unpack_from("<I", mdata, exp + 0x18)[0]
    names_rva = struct.unpack_from("<I", mdata, exp + 0x20)[0]
    funcs_rva = struct.unpack_from("<I", mdata, exp + 0x1C)[0]
    print("nnames=%d names_rva=0x%x funcs_rva=0x%x" % (nnames, names_rva, funcs_rva))
    names_off = mr2o(names_rva)
    funcs_off = mr2o(funcs_rva)
    for i in range(nnames):
        nrva = struct.unpack_from("<I", mdata, names_off + i * 4)[0]
        frva = struct.unpack_from("<I", mdata, funcs_off + i * 4)[0]
        s = mcstr(nrva)
        name = s.decode("ascii", errors="replace") if s else "?"
        print("  [%d] %s -> 0x%x" % (i, name, mva(frva)))

# broader keyword scan (ASCII, case-sensitive variants)
MORE_KW = [
    b"x-gorgon", b"X-Gorgon", b"x_argus", b"argus",
    b"signature", b"Signature", b"sig_head", b"SigHead",
    b"encrypt", b"Encrypt", b"decrypt", b"base64", b"Base64",
    b"device_id", b"DeviceId", b"iid", b"install_id",
    b"anti", b"Anti", b"sdk_key", b"secret", b"Secret",
    b"metasec", b"MSDK", b"msdk", b"bdc", b"BDC",
    b"lua", b"Lua", b"vm", b"VM",
    b"48 8b",  # no
]
print("\n=== broader keyword scan metasecml ===")
for kw in MORE_KW:
    idx = 0
    hits = []
    while True:
        j = mdata.find(kw, idx)
        if j < 0:
            break
        hits.append(j)
        idx = j + 1
        if len(hits) > 3:
            break
    if hits:
        for h in hits[:2]:
            rva = mo2r(h)
            ctx = mdata[h:h+32]
            print("  %r off=0x%x va=%s ctx=%r" % (kw, h,
                  ("0x%x" % mva(rva)) if rva is not None else "-",
                  "".join(chr(b) if 32 <= b < 127 else "." for b in ctx)))

# dump metasecml MD5 function at 0x1800ec443 (MD5_A) .. find prologue
print("\n=== metasecml MD5 region dump 0x1800ec400 .. +0x100 ===")
blob = mread(mrva(0x1800ec400), 0x100)
for i in range(0, len(blob), 16):
    rva = mrva(0x1800ec400) + i
    row = blob[i:i+16]
    print("0x%x | %s | %s" % (mva(rva), row.hex(),
          "".join(chr(b) if 32 <= b < 127 else "." for b in row)))

print("\n=== CALL rel32 to 0x1800ec443 region (function start candidates) ===")
# try common nearby aligned starts
for cand in (0x1800ec443, 0x1800ec400, 0x1800ec420, 0x1800ec430, 0x1800ec3f0):
    c = find_calls_to(mdata, mo2r, mva, mtext_raw, mtext_size, cand)
    if c:
        print("  target 0x%x: callers %s" % (cand, ["0x%x(%s)" % x for x in c[:10]]))

# TEA delta hits callers
print("\n=== TEA delta 0x9e3779b9 hits in metasecml .text ===")
tea_hits = []
idx = 0
pat = struct.pack("<I", 0x9e3779b9)
while True:
    j = mdata.find(pat, idx, mtext_raw + mtext_size)
    if j < 0:
        break
    tea_hits.append(mva(mo2r(j)))
    idx = j + 1
print("  hits:", ["0x%x" % h for h in tea_hits])

# dump .xs0 header (first 64 bytes) - huge section
for s in msecs:
    if s[0] == ".xs0":
        print("\n=== .xs0 first 128 bytes (raw off=0x%x) ===" % s[3])
        hdr = mdata[s[3]:s[3]+128]
        print(hdr[:64].hex())
        print(hdr[64:128].hex())
        # entropy rough
        from collections import Counter
        c = Counter(mdata[s[3]:s[3]+min(4096, s[4])])
        import math
        ent = -sum((n/4096.0) * math.log2(n/4096.0) for n in c.values())
        print("entropy(4k)=%.2f size=0x%x" % (ent, s[4]))
        break
