# -*- coding: utf-8 -*-
"""step22: main.dll MetaSec init (0x181091000+), set_http_cb LEAs, metasecml real MSBridge body 0x18001E790"""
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

def va_to_off(secs, base, va):
    rva = va - base
    for name, srva, vsz, rsz, praw in secs:
        if srva <= rva < srva + max(vsz, rsz):
            return praw + (rva - srva), name
    return None, None

def get_bytes(path, secs, base, va, n):
    off, name = va_to_off(secs, base, va)
    if off is None:
        return b""
    with open(path, "rb") as f:
        f.seek(off)
        return f.read(n)

def ascii_s(b, maxlen=80):
    return "".join(chr(x) if 32 <= x < 127 else "." for x in b[:maxlen])

def hexdump(data, va, n=None):
    if n: data = data[:n]
    for i in range(0, len(data), 16):
        chunk = data[i:i+16]
        hx = " ".join(f"{c:02x}" for c in chunk)
        print(f"  0x{va+i:x} | {hx:<47} | {ascii_s(chunk)}")

def i32(b, i=0): return struct.unpack_from("<i", b, i)[0]
def u32(b, i=0): return struct.unpack_from("<I", b, i)[0]
def u64(b, i=0): return struct.unpack_from("<Q", b, i)[0]

def find_text(secs):
    for name, rva, vsz, rsz, praw in secs:
        if name == ".text":
            return rva, vsz, praw
    return None

def scan_lea_to(secs, base, tdata, rva_t, targets):
    """targets: set of EA; return dict ea -> [caller_va]"""
    hits = {t: [] for t in targets}
    i = 0
    n = len(tdata)
    while i < n - 6:
        if tdata[i] in (0x48, 0x4C, 0x4D):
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
        i += 1
    return hits

def find_func_start(secs, base, tdata, rva_t, addr, window=0x800):
    """Walk back from addr looking for common prologue."""
    # addr is VA; convert to offset in tdata
    off = addr - base - rva_t
    if off < 0 or off >= len(tdata):
        return None
    start = max(0, off - window)
    best = None
    for j in range(off - 3, start, -1):
        # ret of previous? look for c3 followed by padding then prologue
        # common: 48 89 5c 24 xx (mov [rsp+x],rbx) or 40 53 / 55 / 41 54-57 or 48 83 ec
        if tdata[j:j+2] == b"\x40\x53" or tdata[j:j+2] == b"\x55\x48" or tdata[j:j+4] == b"\x48\x89\x5c\x24":
            best = base + rva_t + j
        if tdata[j] == 0xC3 and j + 1 < len(tdata):
            # function boundary candidate: next bytes look like prologue
            k = j + 1
            while k < min(j + 16, len(tdata)) and tdata[k] in (0xCC, 0x90):
                k += 1
            if k < len(tdata) - 4:
                # check for prologue patterns
                if tdata[k] in (0x40, 0x41, 0x44, 0x48, 0x4C, 0x53, 0x55, 0x56, 0x57, 0x83, 0x89):
                    cand = base + rva_t + k
                    if cand <= addr:
                        best = cand
    return best

SS = r"E:\douyin\8.7.0\sscronet.dll"
ML = r"E:\douyin\8.7.0\mssdk\metasecml.dll"
MAIN = r"E:\douyin\8.7.0\main.dll"

# ========== main.dll MetaSec init region ==========
print("===== main.dll: find set_http_cb / set_ws_cb / set_mssdk_free string VAs + LEAs =====")
pe, secs, base = load_pe(MAIN)
rva_t, vsz_t, praw_t = find_text(secs)
with open(MAIN, "rb") as f:
    f.seek(praw_t)
    tdata = f.read(min(vsz_t, 80_000_000))
print(f"main .text size={len(tdata):x}")

# find strings in rdata
str_vas = {}
for name, rva, vsz, rsz, praw in secs:
    if name not in (".rdata", ".data"):
        continue
    with open(MAIN, "rb") as f:
        f.seek(praw)
        blob = f.read(rsz)
    for s in [b"set_http_cb\x00", b"set_ws_cb\x00", b"set_mssdk_free\x00",
              b"MSBridgeML\x00", b"MSBridgeOV\x00", b"metasecml.dll\x00",
              b"CreateMSConfigByAppID\x00", b"InitMSSDK"]:
        p = 0
        while True:
            p = blob.find(s, p)
            if p < 0: break
            va = base + rva + p
            key = s.rstrip(b"\x00").decode()
            str_vas.setdefault(key, []).append(va)
            p += 1
    if name == ".data":
        break

for k, vlist in sorted(str_vas.items()):
    print(f"  '{k}': {['0x%x'%v for v in vlist[:6]]}")

# LEA to those strings
all_str = set()
for vlist in str_vas.values():
    all_str.update(vlist)
leas = scan_lea_to(secs, base, tdata, rva_t, all_str)
for k, vlist in sorted(str_vas.items()):
    for va in vlist[:2]:
        print(f"  LEAs to '{k}' @ 0x{va:x}: {['0x%x'%h for h in leas.get(va, [])[:8]]}")

# dump around known MetaSec LEAs
print("\n===== main.dll: dump MetaSec init funcs =====")
for anchor, label in [
    (0x181091351, "g_http_callback_for_mssdk LEA"),
    (0x18109265b, "raw header str LEA"),
    (0x181092932, "MSInit func failed LEA"),
    (0x1810929ea, "MSBridgeML init failed LEA"),
    (0x18132526c, "metasecml MetaSecOV LEA"),
]:
    fstart = find_func_start(secs, base, tdata, rva_t, anchor)
    fs = f"0x{fstart:x}" if fstart else "None"
    print(f"\n--- {label} @ 0x{anchor:x}  func_start~{fs} ---")
    dump_va = fstart if fstart else (anchor - 0x80)
    blob = get_bytes(MAIN, secs, base, dump_va, 0x180)
    hexdump(blob, dump_va)

pe.close()

# ========== sscronet: LEA to set_* register functions (function pointers) ==========
print("\n===== sscronet: LEA/MOV to reg funcs 0x18003E270/290/2B0 (take address) =====")
pe, secs, base = load_pe(SS)
rva_t, vsz_t, praw_t = find_text(secs)
with open(SS, "rb") as f:
    f.seek(praw_t)
    tdata = f.read(vsz_t)
# also scan 48 8d 05/0d/15/1d/25/2d/35/3d (lea rXX,[rip+x]) targeting function starts
targets = {0x18003E270, 0x18003E290, 0x18003E2B0, 0x18003E1D7, 0x18003E2E8, 0x18003DB00, 0x18003DD40}
hits = scan_lea_to(secs, base, tdata, rva_t, targets)
for t in sorted(targets):
    print(f"  LEA/MOV to 0x{t:x}: {['0x%x'%h for h in hits.get(t, [])[:10]]}")

# dump 0x18003E270..0x18003E2D0 (register setters)
print("\n--- sscronet set_http_cb family dump ---")
blob = get_bytes(SS, secs, base, 0x18003E270, 0xC0)
hexdump(blob, 0x18003E270)
pe.close()

# ========== metasecml real body ==========
print("\n===== metasecml: dump real MSBridge body 0x18001E790 =====")
pe, secs, base = load_pe(ML)
# MSBridgeML export calls 0x18001E790; dump large window
for start, n, label in [
    (0x18001E790, 0x200, "call target of thin wrapper"),
    (0x18001EEB0, 0x10, "export stub"),
    (0x18001E700, 0x90, "before call target"),
]:
    blob = get_bytes(ML, secs, base, start, n)
    print(f"\n--- {label} @ 0x{start:x} ---")
    hexdump(blob, start)

# search for known sign-related strings in metasecml
print("\nmetasecml string scan (sign-related):")
needles = [b"x-gorgon", b"X-Gorgon", b"gorgon", b"argus", b"Argus",
           b"khronos", b"0404b0d3", b"0404B0D3", b"MSBridge", b"x-ss-stub",
           b"device_id", b"app_id", b"license", b"CreateMSConfig"]
for name, rva, vsz, rsz, praw in secs:
    with open(ML, "rb") as f:
        f.seek(praw)
        blob = f.read(min(rsz, 8_000_000))
    for pat in needles:
        p = 0
        while True:
            p = blob.find(pat, p)
            if p < 0: break
            print(f"  {pat.decode()} @ va={base+rva+p:#x} sec={name}")
            p += 1
    if name == ".rdata":
        # don't break; scan data too if small
        pass

# find LEA to interesting strings
print("\nmetasecml LEA to string hits:")
rva_t, vsz_t, praw_t = find_text(secs)
with open(ML, "rb") as f:
    f.seek(praw_t)
    tdata = f.read(vsz_t)
# collect string VAs from scan
str_targets = {}
for name, rva, vsz, rsz, praw in secs:
    if name not in (".rdata", ".data"):
        continue
    with open(ML, "rb") as f:
        f.seek(praw)
        blob = f.read(rsz)
    for pat in needles:
        p = 0
        while True:
            p = blob.find(pat, p)
            if p < 0: break
            va = base + rva + p
            str_targets.setdefault(pat, set()).add(va)
            p += 1
all_ea = set()
for s in str_targets.values():
    all_ea |= s
leas = scan_lea_to(secs, base, tdata, rva_t, all_ea)
for pat, vset in sorted(str_targets.items()):
    for va in sorted(vset)[:3]:
        hs = leas.get(va, [])
        print(f"  '{pat.decode()}' @ 0x{va:x}  LEAs={['0x%x'%h for h in hs[:6]]}")

pe.close()
print("\nDONE step22")
