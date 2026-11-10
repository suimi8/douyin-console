#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""step19: dump sscronet metasec loader @0x18003E000, resolve MSBridgeML slot + callers."""
import struct, sys, os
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

def hexdump(data, base_va, start, end):
    for off in range(start, end, 16):
        chunk = data[off:off+16]
        if not chunk:
            break
        hexpart = " ".join("%02x" % b for b in chunk)
        asc = "".join(chr(b) if 32 <= b < 127 else "." for b in chunk)
        print("0x%x | %-47s | %s" % (base_va + off, hexpart, asc))

def main():
    dll = r"E:\douyin\8.7.0\sscronet.dll"
    data, image_base, secs = load_pe(dll)
    rva_to_off, va_to_off, off_to_va = make_mapper(image_base, secs)

    # --- dump loader function region ---
    print("=== sscronet loader region 0x18003DF00..0x18003E400 ===")
    o0 = va_to_off(0x18003DF00)
    o1 = va_to_off(0x18003E400)
    hexdump(data, image_base, o0, o1)

    # --- find function start: scan backward for int3/zero padding or common prologues ---
    print()
    print("=== function boundary probe: 0x18003DE00..0x18003DF10 ===")
    o0 = va_to_off(0x18003DE00)
    o1 = va_to_off(0x18003DF10)
    hexdump(data, image_base, o0, o1)

    # --- LEA xref targets in 0x180794066 (metasecml.dll) / MSBridgeML / metasecov / MSBridgeOV ---
    print()
    print("=== full LEA xref dump for bridge string VAs ===")
    targets = {
        0x180794066: "metasecml.dll",
        0x180794082: "MSBridgeML",
        0x18079408E: "metasecov.dll",
        0x1807940AA: "MSBridgeOV",
        0x180794038: "set_http_cb",
        0x180794044: "set_ws_cb",
        0x18079404E: "set_mssdk_free",
        0x1807b1c08: "x-metasec-bypass-mssdk",
    }
    # scan .text for LEA rip-relative
    text = None
    for name, va, vsz, raw, rsz in secs:
        if name == ".text":
            text = (va, vsz, raw, rsz)
            break
    if text:
        tva, tsz, traw, trsz = text
        lea_hits = []
        for i in range(trsz - 7):
            b = data[traw+i]
            # 48 8d / 4c 8d + modrm rip-relative (mod=00, rm=101)
            if b in (0x48, 0x4c) and data[traw+i+1] == 0x8d:
                modrm = data[traw+i+2]
                if (modrm & 0xC7) == 0x05:  # mod=00 rm=101
                    disp = struct.unpack_from("<i", data, traw+i+3)[0]
                    insn_va = image_base + tva + i
                    tgt = insn_va + 7 + disp
                    if tgt in targets:
                        lea_hits.append((insn_va, tgt, data[traw+i:traw+i+7]))
        for insn_va, tgt, rawb in lea_hits:
            print("  LEA @ 0x%x -> 0x%x (%s)  bytes=%s" % (
                insn_va, tgt, targets[tgt],
                "".join("%02x" % x for x in rawb)))

    # --- scan for CALL (E8) within loader region that target LoadLibrary/GetProcAddress ---
    # resolve imports of sscronet
    print()
    print("=== sscronet imports (LoadLibrary/GetProcAddress) ===")
    # parse import directory
    opt = struct.unpack_from("<I", data, 0x3C)[0] + 24
    # PE32+ data directories at opt+112, import dir is index 1
    imp_rva = struct.unpack_from("<I", data, opt + 112 + 8)[0]
    imp_off = rva_to_off(imp_rva)
    if imp_off:
        i = 0
        while True:
            ilt_rva, _, _, name_rva, iat_rva = struct.unpack_from("<IIIII", data, imp_off + i*20)
            if ilt_rva == 0 and name_rva == 0:
                break
            no = rva_to_off(name_rva)
            dllname = data[no:no+64].split(b"\x00")[0].decode("ascii", "replace")
            # walk ILT
            thunk_rva = ilt_rva if ilt_rva else iat_rva
            to = rva_to_off(thunk_rva)
            j = 0
            while True:
                val = struct.unpack_from("<Q", data, to + j*8)[0]
                if val == 0:
                    break
                if val & (1 << 63):
                    print("  %s: ordinal %d  IAT=0x%x" % (dllname, val & 0xFFFF, image_base + iat_rva + j*8))
                else:
                    fo = rva_to_off(val)
                    hint = struct.unpack_from("<H", data, fo)[0]
                    fname = data[fo+2:fo+64].split(b"\x00")[0].decode("ascii", "replace")
                    if "LoadLibrary" in fname or "GetProcAddress" in fname or "FreeLibrary" in fname:
                        print("  %s!%s  hint=%d  IAT=0x%x" % (dllname, fname, hint, image_base + iat_rva + j*8))
                j += 1
                if j > 2000:
                    break
            i += 1
            if i > 200:
                break

    # --- dump pointer table near 0x180794030 (set_http_cb etc) ---
    print()
    print("=== pointer table 0x180793F80..0x180794060 (code ptrs before cb names) ===")
    o0 = va_to_off(0x180793F80)
    o1 = va_to_off(0x180794060)
    hexdump(data, image_base, o0, o1)

    # decode each qword as possible code VA in .text
    print("  decoded qwords 0x180793F80..0x180794060:")
    for va in range(0x180793F80, 0x180794060, 8):
        o = va_to_off(va)
        q = struct.unpack_from("<Q", data, o)[0]
        mark = ""
        if 0x180000000 <= q < 0x181000000:
            # is it in a code section?
            for name, sva, vsz, raw, rsz in secs:
                if sva <= (q - image_base) < sva + vsz and name == ".text":
                    mark = " CODE"
                    break
            else:
                for name, sva, vsz, raw, rsz in secs:
                    if sva <= (q - image_base) < sva + vsz:
                        mark = " in " + name
                        break
        if q != 0:
            print("    0x%x: 0x%016x%s" % (va, q, mark))

    # --- look for global data slots that might hold MSBridgeML fn ptr ---
    # search for the absolute VA 0x180794082 as an immediate (LEA already found);
    # also search for MOV of IAT result. Look for rip-relative MOV to .data/.bss
    print()
    print("=== scan CALL E8 in 0x18003DF00..0x18003E400 ===")
    o0 = va_to_off(0x18003DF00)
    o1 = va_to_off(0x18003E400)
    for i in range(o0, o1 - 5):
        if data[i] == 0xE8:
            disp = struct.unpack_from("<i", data, i+1)[0]
            insn_va = image_base + i
            tgt = insn_va + 5 + disp
            # classify: import thunk region vs internal
            print("  CALL @ 0x%x -> 0x%x" % (insn_va, tgt))
        # FF 15 = call [rip+disp]
        if data[i] == 0xFF and data[i+1] == 0x15:
            disp = struct.unpack_from("<i", data, i+2)[0]
            insn_va = image_base + i
            mem = insn_va + 6 + disp
            print("  CALL [rip] @ 0x%x -> mem 0x%x" % (insn_va, mem))

    # --- x-metasec-bypass-mssdk xrefs ---
    print()
    print("=== x-metasec-bypass-mssdk context dump ===")
    o0 = va_to_off(0x1807b1BF0)
    o1 = va_to_off(0x1807b1C80)
    hexdump(data, image_base, o0, o1)

    # find LEA xrefs to 0x1807b1c08
    if text:
        tva, tsz, traw, trsz = text
        for i in range(trsz - 7):
            b = data[traw+i]
            if b in (0x48, 0x4c) and data[traw+i+1] == 0x8d:
                modrm = data[traw+i+2]
                if (modrm & 0xC7) == 0x05:
                    disp = struct.unpack_from("<i", data, traw+i+3)[0]
                    insn_va = image_base + tva + i
                    tgt = insn_va + 7 + disp
                    if tgt == 0x1807b1c08:
                        print("  LEA @ 0x%x -> x-metasec-bypass-mssdk" % insn_va)

    # --- more metasec* strings anywhere ---
    print()
    print("=== ASCII/UTF16 'metasec' full string scan in sscronet ===")
    # ASCII
    needle = b"metasec"
    idx = 0
    while True:
        j = data.find(needle, idx)
        if j < 0:
            break
        ctx = data[max(0,j-16):j+48]
        va = off_to_va(j)
        print("  ASCII 0x%x: %s" % (va, "".join(chr(b) if 32<=b<127 else "." for b in ctx)))
        idx = j + 1
    # UTF16
    needle16 = "metasec".encode("utf-16le")
    idx = 0
    while True:
        j = data.find(needle16, idx)
        if j < 0:
            break
        ctx = data[max(0,j-16):j+64]
        va = off_to_va(j)
        print("  UTF16 0x%x: %s" % (va, "".join(chr(b) if 32<=b<127 else "." for b in ctx)))
        idx = j + 1

    # --- MSFrameSign / MSFrameSignDel scan in metasecml ---
    print()
    print("=== metasecml exports full dump + MSFrame strings ===")
    mml = r"E:\douyin\8.7.0\mssdk\metasecml.dll"
    data2, ib2, secs2 = load_pe(mml)
    r2, v2, o2f = make_mapper(ib2, secs2)
    opt2 = struct.unpack_from("<I", data2, 0x3C)[0] + 24
    exp_rva = struct.unpack_from("<I", data2, opt2 + 112)[0]
    if exp_rva:
        eo = r2(exp_rva)
        nfunc = struct.unpack_from("<I", data2, eo + 20)[0]
        nname = struct.unpack_from("<I", data2, eo + 24)[0]
        addr_rva = struct.unpack_from("<I", data2, eo + 28)[0]
        names_rva = struct.unpack_from("<I", data2, eo + 32)[0]
        ords_rva = struct.unpack_from("<I", data2, eo + 36)[0]
        print("  exports: nfunc=%d nname=%d" % (nfunc, nname))
        for i in range(min(nname, 100)):
            no = r2(struct.unpack_from("<I", data2, r2(names_rva) + i*4)[0])
            name = data2[no:no+64].split(b"\x00")[0].decode("ascii", "replace")
            ord_i = struct.unpack_from("<H", data2, r2(ords_rva) + i*2)[0]
            func_rva = struct.unpack_from("<I", data2, r2(addr_rva) + ord_i*4)[0]
            print("    [%d] %-40s -> 0x%x" % (i, name, ib2 + func_rva))
    for pat in (b"MSFrameSign", b"MSFrameSignDel", b"frameSign", b"setParams", b"x-gorgon", b"x-argus", b"x-khronos", b"x-ss-stub"):
        idx = 0
        while True:
            j = data2.find(pat, idx)
            if j < 0:
                break
            ctx = data2[max(0,j-16):j+48]
            va = o2f(j)
            print("  metasecml %s @ 0x%x: %s" % (pat.decode(), va, "".join(chr(b) if 32<=b<127 else "." for b in ctx)))
            idx = j + 1

    # --- main.dll: locate frameSign / setParams string VAs and LEA xrefs ---
    print()
    print("=== main.dll frameSign / setParams / MSFrameSign strings + xrefs ===")
    mmain = r"E:\douyin\8.7.0\main.dll"
    data3, ib3, secs3 = load_pe(mmain)
    r3, v3, o3f = make_mapper(ib3, secs3)
    text3 = None
    for name, va, vsz, raw, rsz in secs3:
        if name == ".text":
            text3 = (va, vsz, raw, rsz)
            break
    pats3 = (b"frameSign", b"setParams", b"MSFrameSign", b"MSFrameSignDel", b"set_http_cb", b"set_mssdk_free")
    for pat in pats3:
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
            ctx = data3[max(0,j-8):j+40]
            print("  main.dll %s @ 0x%x ctx=%s" % (pat.decode(), va, "".join(chr(b) if 32<=b<127 else "." for b in ctx)))
            # find LEA xrefs (limit: only first 30)
            if text3 and hits < 30:
                tva3, tsz3, traw3, trsz3 = text3
                # only scan a window around likely code? full scan is 200MB - too slow.
                # Instead: search for rip-relative LEA that resolve to this VA.
                # We'll do a targeted scan: for LEA, tgt = insn+7+disp = va => disp = va - insn - 7
                # So for each possible insn position... too many.
                # Faster: search raw LEA patterns only near the string? No, xrefs are in code.
                # Use a stride scan of all LEA rip-rel in .text - 200MB is heavy but ok (~30s).
                # We'll do it only once below for a combined set.
            idx = j + 1
            hits += 1
            if hits > 40:
                break

    # Combined LEA xref scan in main.dll for a small target set
    # collect exact VAs
    target_vas = set()
    for pat in (b"frameSign", b"setParams", b"MSFrameSign", b"MSFrameSignDel"):
        idx = 0
        while True:
            j = data3.find(pat, idx)
            if j < 0:
                break
            va = o3f(j)
            if va:
                target_vas.add(va)
            idx = j + 1
    print()
    print("  scanning main.dll .text for LEA -> targets (%d) ..." % len(target_vas))
    if text3:
        tva3, tsz3, traw3, trsz3 = text3
        # scan in chunks; only need LEA rip-rel
        hits = 0
        for i in range(0, trsz3 - 7, 1):
            b = data3[traw3+i]
            if b not in (0x48, 0x4c):
                continue
            if data3[traw3+i+1] != 0x8d:
                continue
            modrm = data3[traw3+i+2]
            if (modrm & 0xC7) != 0x05:
                continue
            disp = struct.unpack_from("<i", data3, traw3+i+3)[0]
            insn_va = ib3 + tva3 + i
            tgt = insn_va + 7 + disp
            if tgt in target_vas:
                print("    LEA @ 0x%x -> 0x%x" % (insn_va, tgt))
                hits += 1
                if hits > 80:
                    print("    ... truncated")
                    break
        print("  total LEA hits: %d" % hits)

    print()
    print("DONE step19")

if __name__ == "__main__":
    main()
