# -*- coding: utf-8 -*-
"""step21: resolve MSBridgeML function slots, callers of set_http_cb, main.dll MssdkWrapper, metasecml dispatch IDs"""
import struct, sys, pefile
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

def load_pe(path):
    pe = pefile.PE(path, fast_load=True)
    pe.parse_data_directories()
    secs = []
    for s in pe.sections:
        secs.append((s.Name.rstrip(b"\x00").decode("ascii", "replace"),
                     s.VirtualAddress, s.Misc_VirtualSize, s.SizeOfRawData, s.PointerToRawData))
    return pe, secs, pe.OPTIONAL_HEADER.ImageBase

def make_mapper(secs, base):
    def va_to_off(va):
        rva = va - base
        for name, srva, vsz, rsz, praw in secs:
            if srva <= rva < srva + max(vsz, rsz):
                return praw + (rva - srva), name
        return None, None
    def off_to_va(off):
        for name, srva, vsz, rsz, praw in secs:
            if praw <= off < praw + rsz:
                return base + srva + (off - praw), name
        return None, None
    return va_to_off, off_to_va

def get_bytes(path, secs, base, va, n):
    rva = va - base
    for name, srva, vsz, rsz, praw in secs:
        if srva <= rva < srva + max(vsz, rsz):
            off = praw + (rva - srva)
            with open(path, "rb") as f:
                f.seek(off)
                return f.read(n)
    return b""

def ascii_s(b, maxlen=80):
    return "".join(chr(x) if 32 <= x < 127 else "." for x in b[:maxlen])

def hexdump(data, va, n=None):
    if n: data = data[:n]
    for i in range(0, len(data), 16):
        chunk = data[i:i+16]
        hx = " ".join(f"{c:02x}" for c in chunk)
        print(f"  0x{va+i:x} | {hx:<47} | {ascii_s(chunk)}")

def u32(b, i=0): return struct.unpack_from("<I", b, i)[0]
def i32(b, i=0): return struct.unpack_from("<i", b, i)[0]
def u64(b, i=0): return struct.unpack_from("<Q", b, i)[0]

def scan_rip_rel(tdata, rva_t, base):
    """One pass: yield (va, ea, kind) for LEA/MOV/CALL/FF15 rip-relative."""
    n = len(tdata)
    i = 0
    # only look for opcodes that start rex or ff/e8
    while i < n - 6:
        b0 = tdata[i]
        if b0 in (0x48, 0x4C):
            b1 = tdata[i+1]
            if b1 in (0x8D, 0x8B, 0x89):
                modrm = tdata[i+2]
                if (modrm & 0xC7) == 0x05:
                    va = base + rva_t + i
                    ea = va + 7 + i32(tdata, i+3)
                    yield va, ea, "lea/mov"
                    i += 7
                    continue
        elif b0 == 0xE8:
            va = base + rva_t + i
            ea = va + 5 + i32(tdata, i+1)
            yield va, ea, "call"
            i += 5
            continue
        elif b0 == 0xFF and tdata[i+1] == 0x15:
            va = base + rva_t + i
            ea = va + 6 + i32(tdata, i+2)
            yield va, ea, "ff15"
            i += 6
            continue
        i += 1

def scan_e8_only(tdata, rva_t, base):
    i = 0
    n = len(tdata)
    while i < n - 5:
        if tdata[i] == 0xE8:
            va = base + rva_t + i
            ea = va + 5 + i32(tdata, i+1)
            yield va, ea
            i += 5
        else:
            i += 1

SS = r"E:\douyin\8.7.0\sscronet.dll"
ML = r"E:\douyin\8.7.0\mssdk\metasecml.dll"
MAIN = r"E:\douyin\8.7.0\main.dll"

# ========== sscronet ==========
print("===== sscronet: decode 0x18003E25A global =====")
pe, secs, base = load_pe(SS)
va_to_off, off_to_va = make_mapper(secs, base)
blob = get_bytes(SS, secs, base, 0x18003E25A, 16)
print("bytes:", blob[:16].hex())
if blob[0:3] == b"\x48\x8d\x05":
    disp = i32(blob, 3)
    target = 0x18003E25A + 7 + disp
    print(f"  0x18003E25A LEA rax -> 0x{target:x}")
    off, sec = va_to_off(target)
    if off:
        with open(SS, "rb") as f:
            f.seek(off)
            g = f.read(64)
        hexdump(g, target)
        for i in range(0, 64, 8):
            print(f"    qword[{i//8}] = 0x{u64(g,i):x}")

print("\n===== sscronet: callers of set_http_cb reg (0x18003E270) via E8 =====")
text = None
for name, rva, vsz, rsz, praw in secs:
    if name == ".text":
        text = (rva, vsz, praw)
        break
rva_t, vsz_t, praw_t = text
with open(SS, "rb") as f:
    f.seek(praw_t)
    tdata = f.read(vsz_t)
print(f"sscronet .text size={len(tdata):x}")

callers = {0x18003E270: [], 0x18003E290: [], 0x18003E2B0: [], 0x18003E1D7: [], 0x18003E255: [], 0x18003E2E8: []}
for va, ea in scan_e8_only(tdata, rva_t, base):
    if ea in callers:
        callers[ea].append(va)
for tgt, lst in callers.items():
    print(f"  callers of 0x{tgt:x}: {len(lst)}")
    for c in lst[:12]:
        print(f"    CALL @ 0x{c:x}")

print("\n===== sscronet: dump 0x18003DFC0..0x18003E1D6 full (true loader) =====")
blob = get_bytes(SS, secs, base, 0x18003DFC0, 0x220)
hexdump(blob, 0x18003DFC0)

print("\n===== sscronet: who references GPA slots / bypass string? =====")
want_slots = {0x1808d4ee0, 0x1808de038, 0x1808de058, 0x1808d69f0, 0x1808d6a00, 0x1808d6a20, 0x1807b1c08}
hits = {s: [] for s in want_slots}
for va, ea, kind in scan_rip_rel(tdata, rva_t, base):
    if ea in hits:
        hits[ea].append((va, kind))
for s in sorted(want_slots):
    print(f"  refs to 0x{s:x}: {len(hits[s])}")
    for h, kind in hits[s][:10]:
        print(f"    @ 0x{h:x}  {kind}")

pe.close()

# ========== metasecml ==========
print("\n===== metasecml: export table + MSBridgeML full dump =====")
pe, secs, base = load_pe(ML)
print("exports:")
for exp in pe.DIRECTORY_ENTRY_EXPORT.symbols:
    if exp.address:
        print(f"  {exp.name} = 0x{base+exp.address:x} ord={exp.ordinal}")

va_to_off, off_to_va = make_mapper(secs, base)
blob = get_bytes(ML, secs, base, 0x18001eeb0, 0x120)
print("\nMSBridgeML @ 0x18001eeb0:")
hexdump(blob, 0x18001eeb0)

print("\nimm32 IDs in 0x18001eeb0..0x18001f200:")
blob2 = get_bytes(ML, secs, base, 0x18001eeb0, 0x350)
ids = []
for i in range(len(blob2)-6):
    if blob2[i] == 0x3D:
        imm = u32(blob2, i+1)
        if 0x100 < imm < 0x10000:
            ids.append((0x18001eeb0+i, imm))
    elif blob2[i] == 0x81 and 0xF8 <= blob2[i+1] <= 0xFF:
        imm = u32(blob2, i+2)
        if 0x100 < imm < 0x10000:
            ids.append((0x18001eeb0+i, imm))
    elif blob2[i] == 0x41 and blob2[i+1] == 0x81 and 0xF8 <= blob2[i+2] <= 0xFF:
        imm = u32(blob2, i+3)
        if 0x100 < imm < 0x10000:
            ids.append((0x18001eeb0+i, imm))
for a, v in ids:
    print(f"  @ 0x{a:x}  imm=0x{v:x} ({v})")

blob = get_bytes(ML, secs, base, 0x18001b040, 0x100)
print("\no0o0 @ 0x18001b040:")
hexdump(blob, 0x18001b040)

pe.close()

# ========== main.dll ==========
print("\n===== main.dll: load .text (cap 80MB) =====")
pe, secs, base = load_pe(MAIN)
va_to_off, off_to_va = make_mapper(secs, base)
for name, rva, vsz, rsz, praw in secs:
    if name == ".text":
        rva_t, vsz_t, praw_t = rva, vsz, praw
        break
with open(MAIN, "rb") as f:
    f.seek(praw_t)
    tdata = f.read(min(vsz_t, 80_000_000))
print(f"main .text size={len(tdata):x}")

needles = {
    0x18aea9eb1: "g_http_callback_for_mssdk",
    0x18aea9f7c: "MetaSecAPIFunc",
    0x18aeaa043: "MSInit func failed",
    0x18aeaa0a3: "MSBridgeML init failed",
    0x18aeaa0c2: "raw header str",
    0x18afe5914: "metasecml.dll MetaSecOV",
    0x18b6d79b0: "MSFrameSign",
    0x18b6d79be: "MSFrameSignDelete",
    0x18aea96a3: "MSBridgeML init failed@96a3",
}
hits = {k: [] for k in needles}
# also collect call targets into 0x18aea9000-0x18aeb0000 range (wrapper funcs)
call_hits = []
n = len(tdata)
i = 0
while i < n - 6:
    b0 = tdata[i]
    if b0 in (0x48, 0x4C):
        b1 = tdata[i+1]
        if b1 in (0x8D, 0x8B, 0x89):
            modrm = tdata[i+2]
            if (modrm & 0xC7) == 0x05:
                va = base + rva_t + i
                ea = va + 7 + i32(tdata, i+3)
                if ea in hits:
                    hits[ea].append(va)
                i += 7
                continue
    elif b0 == 0xE8:
        va = base + rva_t + i
        ea = va + 5 + i32(tdata, i+1)
        if 0x18aea9000 <= ea <= 0x18aeb0000:
            call_hits.append((va, ea))
        i += 5
        continue
    i += 1

for k, label in needles.items():
    print(f"  LEA to '{label}' (0x{k:x}): {['0x%x'%h for h in hits[k][:8]]}")
print(f"  E8 CALLs into 0x18aea9000..0x18aeb0000: {len(call_hits)}")
for va, ea in call_hits[:20]:
    print(f"    CALL @ 0x{va:x} -> 0x{ea:x}")

# UTF-16 MSBridgeML / MSBridgeOV
print("\nmain.dll UTF-16 MSBridgeML / MSBridgeOV:")
for label, s in [("MSBridgeML", b"M\x00S\x00B\x00r\x00i\x00d\x00g\x00e\x00M\x00L\x00"),
                 ("MSBridgeOV", b"M\x00S\x00B\x00r\x00i\x00d\x00g\x00e\x00O\x00V\x00")]:
    found_va = None
    for name, rva, vsz, rsz, praw in secs:
        if name in (".rdata", ".data", ".rsrc"):
            with open(MAIN, "rb") as f:
                f.seek(praw)
                blob = f.read(rsz)
            p = blob.find(s)
            if p >= 0:
                found_va = base + rva + p
                print(f"  {label} UTF-16 found @ 0x{found_va:x} in {name}")
                break
    if found_va:
        hits2 = []
        i = 0
        while i < n - 6:
            if tdata[i] in (0x48, 0x4C) and tdata[i+1] in (0x8D, 0x8B, 0x89):
                modrm = tdata[i+2]
                if (modrm & 0xC7) == 0x05:
                    va = base + rva_t + i
                    ea = va + 7 + i32(tdata, i+3)
                    if ea == found_va:
                        hits2.append(va)
            i += 1
        print(f"    LEA xrefs: {['0x%x'%h for h in hits2[:12]]}")

# dump string neighborhood
print("\nmain.dll dump around MSBridgeML init failed str:")
off, sec = va_to_off(0x18aeaa0a3)
if off:
    with open(MAIN, "rb") as f:
        f.seek(max(0, off - 0x20))
        blob = f.read(0x80)
    hexdump(blob, 0x18aeaa083)

# ascii scan first 3 sections
print("\nmain.dll ascii pattern scan (text/rdata/data):")
pats = [b"X-Gorgon", b"x-gorgon", b"X-Argus", b"x-argus", b"X-Khronos", b"x-khronos",
        b"X-SS-STUB", b"x-ss-stub", b"MSBridgeML", b"MssdkWrapper", b"frameSign",
        b"g_http_callback_for_mssdk", b"InitMSSDK"]
scanned = 0
for name, rva, vsz, rsz, praw in secs:
    if name not in (".text", ".rdata", ".data"):
        continue
    with open(MAIN, "rb") as f:
        f.seek(praw)
        blob = f.read(min(rsz, 10_000_000))
    scanned += len(blob)
    for pat in pats:
        p = 0
        while True:
            p = blob.find(pat, p)
            if p < 0: break
            print(f"  {pat.decode()} @ va={base+rva+p:#x} sec={name}")
            p += 1
print(f"  scanned {scanned} bytes")

pe.close()
print("\nDONE step21")
