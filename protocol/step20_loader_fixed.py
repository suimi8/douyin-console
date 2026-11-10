#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""step20: fix VA mapping, dump loader@0x18003E000, FF15->IAT, fn-ptr slot, sn1_sig in main.dll."""
import struct, sys
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

def load_pe(path):
    with open(path, "rb") as f:
        data = f.read()
    e_lfanew = struct.unpack_from("<I", data, 0x3C)[0]
    nsec = struct.unpack_from("<H", data, e_lfanew + 6)[0]
    opt = e_lfanew + 24
    magic = struct.unpack_from("<H", data, opt)[0]
    pe32p = magic == 0x20B
    size_opt = struct.unpack_from("<H", data, e_lfanew + 20)[0]
    image_base = struct.unpack_from("<Q", data, opt + 24)[0] if pe32p else struct.unpack_from("<I", data, opt + 28)[0]
    sec_off = opt + size_opt
    secs = []
    for i in range(nsec):
        o = sec_off + i * 40
        name = data[o:o+8].rstrip(b"\x00").decode("ascii", "replace")
        vsz = struct.unpack_from("<I", data, o + 8)[0]
        va = struct.unpack_from("<I", data, o + 12)[0]
        rsz = struct.unpack_from("<I", data, o + 16)[0]
        raw = struct.unpack_from("<I", data, o + 20)[0]
        secs.append((name, va, vsz, raw, rsz))
    return data, image_base, secs

def make_mapper(image_base, secs):
    def rva_to_off(rva):
        for name, va, vsz, raw, rsz in secs:
            if va <= rva < va + max(vsz, rsz):
                return raw + (rva - va)
        return None
    def va_to_off(va):
        return rva_to_off(va - image_base)
    def off_to_va(off):
        for name, va, vsz, raw, rsz in secs:
            if raw <= off < raw + rsz:
                return image_base + va + (off - raw)
        return None
    return rva_to_off, va_to_off, off_to_va

def hexdump_va(data, va_to_off, va_start, length):
    off = va_to_off(va_start)
    for i in range(0, length, 16):
        chunk = data[off+i:off+i+16]
        if not chunk:
            break
        hexpart = " ".join("%02x" % b for b in chunk)
        asc = "".join(chr(b) if 32 <= b < 127 else "." for b in chunk)
        print("0x%x | %-47s | %s" % (va_start + i, hexpart, asc))

def find_text(secs):
    for name, va, vsz, raw, rsz in secs:
        if name == ".text":
            return (va, vsz, raw, rsz)
    return None

def scan_lea_targets(data, image_base, text, targets):
    """Return list of (insn_va, tgt) for LEA rip-rel matching targets set."""
    tva, tsz, traw, trsz = text
    hits = []
    for i in range(trsz - 7):
        b = data[traw+i]
        if b not in (0x48, 0x4c):
            continue
        if data[traw+i+1] != 0x8d:
            continue
        modrm = data[traw+i+2]
        if (modrm & 0xC7) != 0x05:
            continue
        disp = struct.unpack_from("<i", data, traw+i+3)[0]
        insn_va = image_base + tva + i
        tgt = insn_va + 7 + disp
        if tgt in targets:
            hits.append((insn_va, tgt))
    return hits

def main():
    dll = r"E:\douyin\8.7.0\sscronet.dll"
    data, image_base, secs = load_pe(dll)
    rva_to_off, va_to_off, off_to_va = make_mapper(image_base, secs)
    text = find_text(secs)

    # --- loader function: known LEAs at 0x18003E076..0x18003E2BD; prologue before 0x18003E076 ---
    # scan backward from 0x18003E076 for function start (int3/cc padding or push prologue)
    print("=== loader prologue probe: 0x18003DFC0..0x18003E080 ===")
    hexdump_va(data, va_to_off, 0x18003DFC0, 0xC0)

    print()
    print("=== loader body: 0x18003E000..0x18003E380 ===")
    hexdump_va(data, va_to_off, 0x18003E000, 0x380)

    # --- known IAT slots ---
    iat = {
        0x1808aeda0: "FreeLibrary",
        0x1808aeda8: "FreeLibraryAndExitThread",
        0x1808aeec0: "GetProcAddress",
        0x1808aefe0: "LoadLibraryExA",
        0x1808aefe8: "LoadLibraryExW",
        0x1808aeff0: "LoadLibraryW",
    }

    # --- scan whole .text for FF15 to these IAT slots ---
    print()
    print("=== all FF15 [rip] calls to LoadLibrary/GetProcAddress/FreeLibrary IAT ===")
    tva, tsz, traw, trsz = text
    ff15_hits = []
    for i in range(trsz - 6):
        if data[traw+i] == 0xFF and data[traw+i+1] == 0x15:
            disp = struct.unpack_from("<i", data, traw+i+2)[0]
            insn_va = image_base + tva + i
            mem = insn_va + 6 + disp
            if mem in iat:
                print("  CALL [%s] @ 0x%x  (mem=0x%x)" % (iat[mem], insn_va, mem))
                ff15_hits.append((insn_va, mem, iat[mem]))

    # --- find where GetProcAddress result is stored (MOV [rip+disp], rax after CALL) ---
    # Also look for RIP-relative MOV that write into .data/.bss a function pointer.
    # Strategy: for each GetProcAddress CALL, look ahead 80 bytes for 48 89 05 disp32
    print()
    print("=== after each GetProcAddress/LoadLibraryW CALL: look for MOV [rip],rax store ===")
    for insn_va, mem, name in ff15_hits:
        off = va_to_off(insn_va)
        if off is None:
            continue
        window = data[off:off+96]
        for j in range(len(window) - 6):
            # 48 89 05 = mov [rip+disp], rax
            if window[j] == 0x48 and window[j+1] == 0x89 and window[j+2] == 0x05:
                disp = struct.unpack_from("<i", window, j+3)[0]
                store_va = insn_va + j + 7 + disp
                print("  after %s @0x%x: MOV [0x%x], RAX  @insn=0x%x" % (name, insn_va, store_va, insn_va+j))
            # 48 89 15 = mov [rip+disp], rdx
            if window[j] == 0x48 and window[j+1] == 0x89 and window[j+2] == 0x15:
                disp = struct.unpack_from("<i", window, j+3)[0]
                store_va = insn_va + j + 7 + disp
                print("  after %s @0x%x: MOV [0x%x], RDX  @insn=0x%x" % (name, insn_va, store_va, insn_va+j))

    # --- LEA xrefs TO the pointer-table slots (0x180793F80..0x180794030) to find who reads them ---
    # Also: who writes the CODE ptrs into the table?
    print()
    print("=== LEA xrefs into pointer table 0x180793F80..0x180794030 ===")
    table_vas = set(range(0x180793F80, 0x180794038, 8))
    hits = scan_lea_targets(data, image_base, text, table_vas)
    for insn_va, tgt in hits:
        print("  LEA @ 0x%x -> table slot 0x%x" % (insn_va, tgt))
    print("  total: %d" % len(hits))

    # --- also FF15 [rip] whose mem is a table slot (call through table) ---
    print()
    print("=== FF15 [rip] whose mem lands in pointer table ===")
    for i in range(trsz - 6):
        if data[traw+i] == 0xFF and data[traw+i+1] == 0x15:
            disp = struct.unpack_from("<i", data, traw+i+2)[0]
            insn_va = image_base + tva + i
            mem = insn_va + 6 + disp
            if mem in table_vas:
                print("  CALL [table 0x%x] @ 0x%x" % (mem, insn_va))

    # --- dump function @0x18003dd40 (ptr in 0x180794030, next to set_http_cb) ---
    print()
    print("=== function @ 0x18003DD40 (candidate set_http_cb impl) first 0x80 ===")
    hexdump_va(data, va_to_off, 0x18003DD40, 0x80)

    # --- function @ 0x18003db00 (another table entry) ---
    print()
    print("=== function @ 0x18003DB00 first 0x60 ===")
    hexdump_va(data, va_to_off, 0x18003DB00, 0x60)

    # --- main.dll: sn1 / sn1_sig strings ---
    print()
    print("=== main.dll sn1 / sn1_sig string scan ===")
    mmain = r"E:\douyin\8.7.0\main.dll"
    data3, ib3, secs3 = load_pe(mmain)
    r3, v3, o3f = make_mapper(ib3, secs3)
    for pat in (b"sn1_sig", b"sn_sig", b"sn_sign", b"tt_sign", b"X-Gorgon", b"x-gorgon", b"X-Argus", b"X-Khronos"):
        idx = 0
        hits = 0
        while True:
            j = data3.find(pat, idx)
            if j < 0:
                break
            va = o3f(j)
            if va is None:
                idx = j + 1
                continue
            ctx = data3[max(0,j-16):j+48]
            print("  main %s @ 0x%x: %s" % (pat.decode("ascii","replace"), va,
                "".join(chr(b) if 32<=b<127 else "." for b in ctx)))
            idx = j + 1
            hits += 1
            if hits > 25:
                print("  ... truncated for", pat)
                break

    # --- main.dll: more context around 0x18ae216b6 (sn1_sig.setParams) ---
    print()
    print("=== main.dll context around 0x18ae216b6 (sn1_sig.setParams) ===")
    o = v3(0x18ae21640)
    if o:
        chunk = data3[o:o+0x100]
        print("".join(chr(b) if 32<=b<127 else "." for b in chunk))

    # --- main.dll: MSFrameSign context wider ---
    print()
    print("=== main.dll MSFrameSign area 0x18b6d7980..0x18b6d7a80 ===")
    o = v3(0x18b6d7980)
    if o:
        chunk = data3[o:o+0x100]
        print("".join(chr(b) if 32<=b<127 else "." for b in chunk))

    # --- main.dll: electron_api_metasec area ---
    print()
    print("=== main.dll electron_api_metasec / MetaSec area strings ===")
    for pat in (b"electron_api_metasec", b"browser_metasec", b"Metasec", b"MetaSec",
                b"metaSecO", b"frame_sign", b"FrameSign"):
        idx = 0
        hits = 0
        while True:
            j = data3.find(pat, idx)
            if j < 0:
                break
            va = o3f(j)
            if va is None:
                idx = j + 1
                continue
            ctx = data3[max(0,j-8):j+56]
            print("  %s @ 0x%x: %s" % (pat.decode("ascii","replace"), va,
                "".join(chr(b) if 32<=b<127 else "." for b in ctx)))
            idx = j + 1
            hits += 1
            if hits > 15:
                break

    # --- sscronet: who calls the loader? xrefs to 0x18003E000 region ---
    print()
    print("=== sscronet: LEA/CALL xrefs into loader 0x18003DFC0..0x18003E300 ===")
    loader_lo, loader_hi = 0x18003DFC0, 0x18003E300
    # E8 call
    tva, tsz, traw, trsz = text
    for i in range(trsz - 5):
        if data[traw+i] == 0xE8:
            disp = struct.unpack_from("<i", data, traw+i+1)[0]
            insn_va = image_base + tva + i
            tgt = insn_va + 5 + disp
            if loader_lo <= tgt < loader_hi:
                print("  CALL @ 0x%x -> loader 0x%x" % (insn_va, tgt))

    # --- also: absolute VA immediates of loader start as imm64 ---
    print()
    print("=== sscronet: search imm64 of 0x18003E000 / 0x18003e000 region as qword in data ===")
    # too broad; search only in .rdata/.data for the exact code ptrs we know
    known_code = [0x18003e000, 0x18003e076, 0x18003dd40, 0x18003db00]
    for name, va, vsz, raw, rsz in secs:
        if name.startswith("."):
            pass
    # search entire file for qword values
    for target in (0x000000018003e000, 0x000000018003dd40, 0x000000018003db00):
        pat = struct.pack("<Q", target)
        idx = 0
        while True:
            j = data.find(pat, idx)
            if j < 0:
                break
            va = off_to_va(j)
            print("  qword 0x%x found @ file 0x%x va=0x%x" % (target, j, va))
            idx = j + 1

    print()
    print("DONE step20")

if __name__ == "__main__":
    main()
