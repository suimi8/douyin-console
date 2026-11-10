#!/usr/bin/env python3
"""step17: StartTransaction post-header callee 0x180032f80; main.dll metasec bridge strings; sign-adjacent functions in sscronet."""
import struct, os, sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

def load_pe(path):
    data = Path(path).read_bytes()
    e_lfanew = struct.unpack_from("<I", data, 0x3C)[0]
    nsec = struct.unpack_from("<H", data, e_lfanew + 6)[0]
    opt_size = struct.unpack_from("<H", data, e_lfanew + 20)[0]
    opt = e_lfanew + 24
    magic = struct.unpack_from("<H", data, opt)[0]
    if magic == 0x20B:
        image_base = struct.unpack_from("<Q", data, opt + 24)[0]
    else:
        image_base = struct.unpack_from("<I", data, opt + 28)[0]
    sec_off = opt + opt_size
    secs = []
    for i in range(nsec):
        off = sec_off + i * 40
        name = data[off:off+8].split(b"\x00")[0]
        vsz, va, rsz, raw = struct.unpack_from("<IIII", data, off + 8)
        secs.append((name, va, vsz, raw, rsz))
    return data, image_base, secs

def make_mapper(secs, image_base):
    def rva_to_off(rva):
        for name, va, vsz, raw, rsz in secs:
            if va <= rva < va + max(vsz, rsz):
                return raw + (rva - va), name
        return None, None
    def va_to_off(va_addr):
        rva = va_addr - image_base
        return rva_to_off(rva)
    return rva_to_off, va_to_off

def safe(b):
    return "".join(chr(x) if 32 <= x < 127 else "." for x in b)

def dump(data, off, length, base_va=None):
    lines = []
    for i in range(0, length, 16):
        chunk = data[off+i:off+i+16]
        if not chunk:
            break
        hexpart = " ".join(f"{b:02x}" for b in chunk)
        addr = f"{base_va+i:x}" if base_va else f"+{i:x}"
        lines.append(f"0x{addr} | {hexpart:<47} | {safe(chunk)}")
    return "\n".join(lines)

def find_calls(data, start_off, end_off, start_va, image_base):
    """Find E8 rel32 calls in range."""
    calls = []
    i = start_off
    while i < end_off - 4:
        if data[i] == 0xE8:
            rel = struct.unpack_from("<i", data, i + 1)[0]
            src_va = image_base + (i - 0)  # will fix with mapper
            calls.append((i, rel))
        i += 1
    return calls

def find_calls_mapped(data, rva_to_off, off_to_rva, start_va, end_va, image_base):
    """Scan for E8 rel32 between two VAs; return (src_va, dst_va)."""
    start_off, _ = rva_to_off(start_va - image_base)
    end_off, _ = rva_to_off(end_va - image_base)
    if start_off is None or end_off is None:
        return []
    out = []
    i = start_off
    while i < end_off - 4:
        if data[i] == 0xE8:
            rel = struct.unpack_from("<i", data, i + 1)[0]
            src_va = image_base + off_to_rva(i) if off_to_rva else None
            # compute properly
            rva = None
            # reverse map
            out.append((i, rel))
        i += 1
    return out

def off_to_rva(secs, off):
    for name, va, vsz, raw, rsz in secs:
        if raw <= off < raw + rsz:
            return va + (off - raw)
    return None

SS = r"E:\douyin\8.7.0\sscronet.dll"
META = r"E:\douyin\8.7.0\mssdk\metasecml.dll"
MAIN = r"E:\douyin\8.7.0\main.dll"

data, base, secs = load_pe(SS)
r2o, v2o = make_mapper(secs, base)

print("======== 0x180032f80 (called from StartTransaction @ 0x1805571a0) ========")
off, _ = v2o(0x180032f80)
print("--- dump +0x200 ---")
print(dump(data, off, 0x200, 0x180032f80))

# CALLs and LEAs inside 0x180032f80 .. +0x200
print("\n--- LEA rip-relative in 0x180032f80..+0x200 ---")
for i in range(off, off + 0x200):
    # 48 8d XX rel32  or 4c 8d XX rel32
    if data[i] in (0x48, 0x4c) and data[i+1] == 0x8d:
        modrm = data[i+2]
        if (modrm & 0xC7) == 0x05:  # [rip+rel32]
            rel = struct.unpack_from("<i", data, i+3)[0]
            src_va = base + off_to_rva(secs, i)
            tgt = src_va + 7 + rel
            reg = (modrm >> 3) & 7
            regs = ["rax","rcx","rdx","rbx","rsp","rbp","rsi","rdi"]
            r8s = ["r8","r9","r10","r11","r12","r13","r14","r15"]
            rname = (r8s if data[i]==0x4c else regs)[reg]
            # try read string at target
            toff, _ = v2o(tgt)
            preview = ""
            if toff is not None:
                s = data[toff:toff+32]
                preview = safe(s.split(b"\x00")[0][:24])
            print(f"  lea {rname} @ 0x{src_va:x} -> 0x{tgt:x}  [{preview}]")

print("\n--- CALL rel32 in 0x180032f80..+0x200 ---")
i = off
end = off + 0x200
while i < end - 4:
    if data[i] == 0xE8:
        rel = struct.unpack_from("<i", data, i+1)[0]
        src_va = base + off_to_rva(secs, i)
        dst = src_va + 5 + rel
        print(f"  CALL @ 0x{src_va:x} -> 0x{dst:x}")
    i += 1

# Broader: nearby functions 0x180030000-0x180032000 (do_sign region)
print("\n======== sscronet 0x180030000..0x180033000: function prologues & key strings ========")
off0, _ = v2o(0x180030000)
off1, _ = v2o(0x180033000)
# scan for common prologues
prologue_pats = [
    (b"\x40\x53", "push rbx"),
    (b"\x40\x55", "push rbp"),
    (b"\x40\x56", "push rsi"),
    (b"\x40\x57", "push rdi"),
    (b"\x41\x54", "push r12"),
    (b"\x41\x55", "push r13"),
    (b"\x41\x56", "push r14"),
    (b"\x41\x57", "push r15"),
    (b"\x53", "push rbx"),
    (b"\x55", "push rbp"),
    (b"\\x56", "push rsi"),
    (b"\x57", "push rdi"),
]
found = []
i = off0
while i < off1 - 8:
    for pat, name in prologue_pats:
        if data[i:i+len(pat)] == pat:
            # heuristic: next bytes look like more prologue
            nxt = data[i+len(pat):i+len(pat)+6]
            if nxt[:1] in (b"\x40", b"\x41", b"\x48", b"\x48", b"\x53", b"\x55", b"\x56", b"\x57", b"\x83", b"\x81", b"\x48") or nxt[:2] in (b"\x48\x83", b"\x48\x81", b"\x48\x89", b"\x48\x8b"):
                va = base + off_to_rva(secs, i)
                found.append((va, name))
            break
    i += 1
# dedupe consecutive
uniq = []
for va, name in found:
    if not uniq or va - uniq[-1][0] > 16:
        uniq.append((va, name))
print(f"  prologue-like count: {len(uniq)}")
for va, name in uniq[:40]:
    print(f"  0x{va:x}  {name}")

# Search interesting strings in whole sscronet .rdata
print("\n======== sscronet: search sign/gorgon/argus/bridge strings ========")
needles = [b"x-gorgon", b"x-argus", b"x-khronos", b"MSBridge", b"metasec", b"Gorgon", b"Argus",
           b"sign_request", b"gen_gorgon", b"gen_argus", b"0404b0d3", b"device_id",
           b"x-ss-stub", b"bd-client", b"cronet_", b"User-Agent", b"sign"]
for needle in needles:
    pos = 0
    hits = []
    while True:
        idx = data.find(needle, pos)
        if idx < 0:
            break
        va = base + off_to_rva(secs, idx) if off_to_rva(secs, idx) else None
        ctx = safe(data[max(0,idx-8):idx+len(needle)+24])
        hits.append((idx, va, ctx))
        pos = idx + 1
        if len(hits) >= 5:
            break
    if hits:
        print(f"  '{needle.decode('ascii','replace')}' -> {len(hits)}+ hits")
        for idx, va, ctx in hits[:3]:
            print(f"    off=0x{idx:x} va={('0x%x'%va) if va else '?'}  ctx={ctx!r}")
    else:
        print(f"  '{needle.decode('ascii','replace')}' -> none")

# IAT / import scan for metasecml
print("\n======== sscronet imports (DLL names) ========")
e_lfanew = struct.unpack_from("<I", data, 0x3C)[0]
opt = e_lfanew + 24
# PE32+ data directories: import table at opt+112 (index 1)
imp_rva, imp_sz = struct.unpack_from("<II", data, opt + 112 + 8)  # entry 1
print(f"  import dir rva=0x{imp_rva:x} size=0x{imp_sz:x}")
if imp_rva:
    ioff, _ = r2o(imp_rva)
    i = 0
    while True:
        entry = data[ioff+i*20:ioff+i*20+20]
        if entry[:4] == b"\x00"*4:
            break
        name_rva = struct.unpack_from("<I", entry, 12)[0]
        noff, _ = r2o(name_rva)
        if noff:
            dll = data[noff:noff+64].split(b"\x00")[0]
            print(f"  import[{i}] = {dll}")
        i += 1
        if i > 80:
            break

print("\n======== main.dll: search metasec / MSBridge / o0o0 / gorgon / argus ========")
mdata, mbase, msecs = load_pe(MAIN)
mr2o, mv2o = make_mapper(msecs, mbase)
mneedles = [b"MSBridgeML", b"MSBridgeOV", b"o0o0", b"metasecml", b"metasec",
            b"x-gorgon", b"x-argus", b"x-khronos", b"x-ss-stub",
            b"Gorgon", b"Argus", b"0404b0d3", b"gen_gorgon",
            b"ms_device", b"device_id", b"sign_request"]
for needle in mneedles:
    pos = 0
    hits = []
    while True:
        idx = mdata.find(needle, pos)
        if idx < 0:
            break
        offr = msecs[0]  # placeholder
        # map off->va
        rva = None
        for name, va, vsz, raw, rsz in msecs:
            if raw <= idx < raw + rsz:
                rva = va + (idx - raw)
                break
        va = mbase + rva if rva else None
        ctx = safe(mdata[max(0,idx-8):idx+len(needle)+32])
        hits.append((idx, va, ctx))
        pos = idx + 1
        if len(hits) >= 5:
            break
    if hits:
        print(f"  '{needle.decode('ascii','replace')}' -> {len(hits)}+ hits")
        for idx, va, ctx in hits[:3]:
            print(f"    off=0x{idx:x} va={('0x%x'%va) if va else '?'}  ctx={ctx!r}")
    else:
        print(f"  '{needle.decode('ascii','replace')}' -> none")

# main.dll imports of interest
print("\n======== main.dll import DLLs matching mssdk / ms / net ========")
e_lfanew = struct.unpack_from("<I", mdata, 0x3C)[0]
opt = e_lfanew + 24
imp_rva, imp_sz = struct.unpack_from("<II", mdata, opt + 112 + 8)
if imp_rva:
    ioff, _ = mr2o(imp_rva)
    i = 0
    while True:
        entry = mdata[ioff+i*20:ioff+i*20+20]
        if entry[:4] == b"\x00"*4:
            break
        name_rva = struct.unpack_from("<I", entry, 12)[0]
        noff, _ = mr2o(name_rva)
        if noff:
            dll = mdata[noff:noff+64].split(b"\x00")[0]
            dl = dll.lower()
            if any(k in dl for k in (b"mssdk", b"ms", b"net", b"sec", b"meta", b"ss", b"cronet", b"sign")):
                print(f"  import[{i}] = {dll}")
        i += 1
        if i > 200:
            break

# main.dll: LoadLibrary / GetProcAddress string refs for metasec
print("\n======== main.dll: LoadLibraryA/W and GetProcAddress xrefs near metasec strings ========")
# just find "metasecml.dll" exact
for needle in [b"metasecml.dll", b"MetasecML.dll", b"METASECML.dll", b"msbridge", b"MSBridge"]:
    idx = mdata.find(needle)
    print(f"  {needle!r}: {'found off=0x%x'%idx if idx>=0 else 'none'}")

print("\nDONE step17")
