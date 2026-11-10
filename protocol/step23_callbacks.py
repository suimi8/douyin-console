# -*- coding: utf-8 -*-
"""step23: dump sscronet callback functions HTTP 0x180222150 / WS 0x180255470 / FREE 0x180222170
   + helper 0x180005EB4 + jmp target 0x18075B904"""
import struct, sys, pefile
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

DLL = r"E:\douyin\8.7.0\sscronet.dll"

def load_pe(path):
    pe = pefile.PE(path, fast_load=True)
    pe.parse_data_directories()
    secs = []
    for s in pe.sections:
        secs.append((s.Name.rstrip(b"\x00").decode("ascii", "replace"),
                     s.VirtualAddress, s.Misc_VirtualSize, s.SizeOfRawData, s.PointerToRawData))
    return secs, pe.OPTIONAL_HEADER.ImageBase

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

def ascii_at(path, secs, base, va, maxlen=64):
    data = get_bytes(path, secs, base, va, maxlen)
    if not data:
        return None
    out = []
    for x in data:
        if x == 0:
            break
        if 32 <= x < 127:
            out.append(chr(x))
        else:
            break
    return "".join(out) if out else None

def disasm_leas(path, secs, base, body, body_va):
    """Decode LEA rip-relative targets and CALLs inside a body."""
    print("  --- LEA/CALL decode ---")
    i = 0
    n = len(body)
    while i < n - 6:
        b0 = body[i]
        va = body_va + i
        # REX + lea r64,[rip+d32]  or lea r32
        if b0 in (0x48, 0x4C) and body[i+1] == 0x8D and (body[i+2] & 0xC7) == 0x05:
            ea = va + 7 + i32(body, i+3)
            s = ascii_at(path, secs, base, ea)
            print(f"  0x{va:x}: LEA -> 0x{ea:x}" + (f"  str='{s}'" if s else ""))
            i += 7
            continue
        # E8 call rel32
        if b0 == 0xE8:
            tgt = va + 5 + i32(body, i+1)
            print(f"  0x{va:x}: CALL 0x{tgt:x}")
            i += 5
            continue
        # E9 jmp rel32
        if b0 == 0xE9:
            tgt = va + 5 + i32(body, i+1)
            print(f"  0x{va:x}: JMP 0x{tgt:x}")
            i += 5
            continue
        # FF 15 disp32 = call [rip+d]
        if b0 == 0xFF and body[i+1] == 0x15:
            ea = va + 6 + i32(body, i+2)
            print(f"  0x{va:x}: CALL [0x{ea:x}]")
            i += 6
            continue
        # 48 89 05 disp32 = mov [rip+d], rax
        if b0 == 0x48 and body[i+1] == 0x89 and (body[i+2] & 0xC7) == 0x05:
            ea = va + 7 + i32(body, i+3)
            print(f"  0x{va:x}: MOV [0x{ea:x}], r64")
            i += 7
            continue
        # 48 8B 05 disp32 = mov rax, [rip+d]
        if b0 == 0x48 and body[i+1] == 0x8B and (body[i+2] & 0xC7) == 0x05:
            ea = va + 7 + i32(body, i+3)
            print(f"  0x{va:x}: MOV r64, [0x{ea:x}]")
            i += 7
            continue
        i += 1

def scan_string_xrefs(path, secs, base, tdata, rva_t, needles):
    """Single pass LEA xref for needles (bytes) in .text."""
    print("\n===== string LEA xrefs in .text =====")
    for needle in needles:
        # find string VA
        hits_str = []
        for name, srva, vsz, rsz, praw in secs:
            with open(path, "rb") as f:
                f.seek(praw)
                blob = f.read(min(rsz, vsz if vsz else rsz))
            start = 0
            nb = needle.encode("ascii") if isinstance(needle, str) else needle
            while True:
                p = blob.find(nb, start)
                if p < 0:
                    break
                va = base + srva + p
                s = ascii_at(path, secs, base, va, len(nb)+8)
                if s and s.startswith(needle if isinstance(needle, str) else nb.decode("latin1")):
                    hits_str.append(va)
                start = p + 1
        print(f"\n  '{needle}':")
        if not hits_str:
            print("    (string not found)")
            continue
        targets = set(hits_str)
        lea_hits = {t: [] for t in targets}
        i = 0
        n = len(tdata)
        while i < n - 6:
            if tdata[i] in (0x48, 0x4C, 0x4D) and tdata[i+1] in (0x8D, 0x8B, 0x89):
                if (tdata[i+2] & 0xC7) == 0x05:
                    va = base + rva_t + i
                    ea = va + 7 + i32(tdata, i+3)
                    if ea in lea_hits:
                        lea_hits[ea].append(va)
                    i += 7
                    continue
            i += 1
        for sv, xs in lea_hits.items():
            print(f"    0x{sv:x}  LEAs={['0x%x'%x for x in xs[:12]]}" +
                  (" TRUNC" if len(xs) > 12 else ""))

def main():
    secs, base = load_pe(DLL)
    t = find_text(secs)
    if not t:
        print("NO .text")
        return
    rva_t, vsz_t, praw_t = t
    with open(DLL, "rb") as f:
        f.seek(praw_t)
        tdata = f.read(min(vsz_t, 0x500000))

    print("===== dump callback 0x180222150 (HTTP) =====")
    body = get_bytes(DLL, secs, base, 0x180222150, 0x400)
    if body:
        hexdump(body, 0x180222150, 0x200)
        disasm_leas(DLL, secs, base, body, 0x180222150)

    print("\n===== dump callback 0x180255470 (WS) =====")
    body = get_bytes(DLL, secs, base, 0x180255470, 0x400)
    if body:
        hexdump(body, 0x180255470, 0x200)
        disasm_leas(DLL, secs, base, body, 0x180255470)

    print("\n===== dump callback 0x180222170 (FREE) =====")
    body = get_bytes(DLL, secs, base, 0x180222170, 0x80)
    if body:
        hexdump(body, 0x180222170, 0x80)
        disasm_leas(DLL, secs, base, body, 0x180222170)

    print("\n===== dump helper 0x180005EB4 =====")
    body = get_bytes(DLL, secs, base, 0x180005EB4, 0x100)
    if body:
        hexdump(body, 0x180005EB4, 0x100)
        disasm_leas(DLL, secs, base, body, 0x180005EB4)

    print("\n===== dump jmp target 0x18075B904 =====")
    body = get_bytes(DLL, secs, base, 0x18075B904, 0x200)
    if body:
        hexdump(body, 0x18075B904, 0x180)
        disasm_leas(DLL, secs, base, body, 0x18075B904)

    # string scan in sscronet for sign-related
    needles = ["x-gorgon", "gorgon", "x-argus", "argus", "x-khronos",
               "0404b0d3", "x-ss-stub", "x-ss-dp", "x-tt-bypass",
               "device_id", "app_id", "CreateMSConfig", "MSBridge",
               "metasec", "set_http", "set_ws", "http_cb", "mssdk"]
    scan_string_xrefs(DLL, secs, base, tdata, rva_t, needles)

    print("\nDONE step23")

if __name__ == "__main__":
    main()
