#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""step24: dump x-ss-stub LEA sites, x-gorgon-in-.text, and absolute-address
pointer-table xrefs for header-name strings; plus large dump of real HTTP body
0x1802221A0. Log = out/step24.log (ASCII-safe)."""
import struct, sys

DLL = r"E:\douyin\8.7.0\sscronet.dll"
IMAGE_BASE = 0x180000000

def log(*a):
    print(*a, flush=True)

def find_rva(data, off):
    e_lfanew = struct.unpack_from("<I", data, 0x3C)[0]
    nsec = struct.unpack_from("<H", data, e_lfanew + 6)[0]
    soh = struct.unpack_from("<H", data, e_lfanew + 20)[0]
    sec_off = e_lfanew + 24 + soh
    for i in range(nsec):
        o = sec_off + i * 40
        name = data[o:o+8].rstrip(b"\x00").decode("ascii", "replace")
        vsz, va, rsz, raw = struct.unpack_from("<IIII", data, o + 8)
        if va <= off < va + max(vsz, rsz):
            return name, raw + (off - va), va, IMAGE_BASE + va
    return None, None, None, None

def dump_hex(data, base_va, start, size):
    for addr in range(start, start + size, 16):
        chunk = data[addr:addr+16]
        if not chunk:
            break
        hexpart = " ".join(f"{b:02x}" for b in chunk)
        asc = "".join(chr(b) if 32 <= b < 127 else "." for b in chunk)
        log(f"  {base_va+addr:#x} | {hexpart:<47} | {asc}")

def decode_ops(data, start, size, limit=200):
    log("  --- LEA/CALL/MOV-imm decode ---")
    n = 0
    i = start
    end = start + size
    while i < end and n < limit:
        b = data[i]
        va = IMAGE_BASE + i
        # 48 8d xx disp32  / 4c 8d xx disp32
        if b in (0x48, 0x4c) and i + 6 < len(data) and data[i+1] == 0x8d:
            modrm = data[i+2]
            if (modrm & 0xC7) == 0x05:
                disp = struct.unpack_from("<i", data, i+3)[0]
                tgt = va + 7 + disp
                log(f"  {va:#x}: LEA -> {tgt:#x}")
                i += 7; n += 1; continue
        # e8 rel32
        if b == 0xe8 and i + 5 < len(data):
            rel = struct.unpack_from("<i", data, i+1)[0]
            log(f"  {va:#x}: CALL {va+5+rel:#x}")
            i += 5; n += 1; continue
        # e9 rel32
        if b == 0xe9 and i + 5 < len(data):
            rel = struct.unpack_from("<i", data, i+1)[0]
            log(f"  {va:#x}: JMP {va+5+rel:#x}")
            i += 5; n += 1; continue
        # 48 b8 imm64  / 48 b9 / 48 ba etc  (mov r64, imm64)
        if b == 0x48 and i + 10 <= len(data) and 0xb8 <= data[i+1] <= 0xbf:
            imm = struct.unpack_from("<Q", data, i+2)[0]
            reg = data[i+1] - 0xb8
            log(f"  {va:#x}: MOV r{reg}, {imm:#x}")
            i += 10; n += 1; continue
        # 48 8b 05 disp32 = mov rax,[rip+disp]
        if b == 0x48 and i + 7 <= len(data) and data[i+1] == 0x8b and (data[i+2] & 0xC7) == 0x05:
            disp = struct.unpack_from("<i", data, i+3)[0]
            log(f"  {va:#x}: MOV rax, [{va+7+disp:#x}]")
            i += 7; n += 1; continue
        i += 1

def main():
    data = open(DLL, "rb").read()
    text_off = 0
    # locate .text
    e_lfanew = struct.unpack_from("<I", data, 0x3C)[0]
    nsec = struct.unpack_from("<H", data, e_lfanew + 6)[0]
    soh = struct.unpack_from("<H", data, e_lfanew + 20)[0]
    sec_off = e_lfanew + 24 + soh
    for i in range(nsec):
        o = sec_off + i * 40
        name = data[o:o+8].rstrip(b"\x00").decode("ascii", "replace")
        vsz, va, rsz, raw = struct.unpack_from("<IIII", data, o + 8)
        if name == ".text":
            text_off = raw
            text_vsz = vsz
            break
    log(f"=== step24 ===")
    log(f".text file_off={text_off:#x} va_size={text_vsz:#x}")

    # ---- 1. large dump of real HTTP body 0x1802221A0 ----
    log("\n===== large dump HTTP real body 0x1802221A0 (0x600 bytes) =====")
    http_va = 0x1802221A0
    off = http_va - IMAGE_BASE
    dump_hex(data, IMAGE_BASE, off, 0x200)
    decode_ops(data, off, 0x600, limit=150)

    # ---- 2. x-ss-stub LEA sites ----
    for site in (0x18001f8e4, 0x180279620):
        log(f"\n===== x-ss-stub LEA site {site:#x} (context -0x40..+0x180) =====")
        soff = site - IMAGE_BASE
        dump_hex(data, IMAGE_BASE, soff - 0x40, 0x200)
        decode_ops(data, soff - 0x40, 0x200, limit=80)

    # ---- 3. x-gorgon in .text at 0x1805584a9 ----
    log("\n===== x-gorgon string in .text 0x1805584a9 (context) =====")
    gorg = 0x1805584a9 - IMAGE_BASE
    dump_hex(data, IMAGE_BASE, gorg - 0x80, 0x100)

    # ---- 4. absolute-address pointer xrefs: scan .text for LEA targets ==
    #       equal to header-name string VAs, and for absolute imm64 embeds
    targets = {
        0x1807FD0DF: "x-gorgon",
        0x1807FD0E1: "gorgon+2",
        0x1807FD0F9: "x-argus",
        0x1807FD0FB: "argus+2",
        0x1807FD0D5: "x-khronos",
        0x1807FD094: "x-ss-dp",
        0x1807FD09C: "x-tt-bypass-dp",
        0x18079270D: "x-ss-stub-str",
    }
    log("\n===== absolute imm64 embeds of header-name VAs in .text =====")
    # scan for little-endian 8-byte patterns of each target VA
    for tva, nm in targets.items():
        pat = struct.pack("<Q", tva)
        idx = 0
        hits = []
        while True:
            j = data.find(pat, idx)
            if j < 0:
                break
            # file offset j -> VA
            _, _, sva, sva_base = find_rva(data, j)
            if sva is not None:
                hits.append(sva_base + (j - (0 if False else 0)))
                # correct: sva_base is IMAGE_BASE+sva of section; j is file off
                # find_rva returns (name, raw, va, IMAGE_BASE+va)
            idx = j + 1
            if len(hits) > 20:
                break
        # recompute properly
        hits2 = []
        idx = 0
        while True:
            j = data.find(pat, idx)
            if j < 0:
                break
            secname, raw, sva, _ = find_rva(data, 0)  # dummy
            # map j via section scan
            for ii in range(nsec):
                o = sec_off + ii * 40
                vsz, va, rsz, raw = struct.unpack_from("<IIII", data, o + 8)
                if raw <= j < raw + rsz:
                    hits2.append(IMAGE_BASE + va + (j - raw))
                    break
            idx = j + 1
            if len(hits2) > 20:
                break
        log(f"  {nm} ({tva:#x}): imm64 embeds at {[hex(h) for h in hits2] if hits2 else 'NONE'}")

    # ---- 5. also scan for disp32 LEA that targets those strings (already done
    #      in step23, but reconfirm with full 7-byte LEA pattern including REX)
    log("\n===== reconfirm LEA xref (48/4c 8d + modrm 05) to header-name VAs =====")
    # precompute all LEA targets in .text for the 8 targets
    text_size = text_vsz
    found = {t: [] for t in targets}
    i = text_off
    end = text_off + text_size
    while i < end - 7:
        b = data[i]
        if b in (0x48, 0x4c) and data[i+1] == 0x8d and (data[i+2] & 0xC7) == 0x05:
            disp = struct.unpack_from("<i", data, i+3)[0]
            tgt = IMAGE_BASE + i + 7 + disp
            if tgt in found and len(found[tgt]) < 10:
                found[tgt].append(IMAGE_BASE + i)
            i += 7
        else:
            i += 1
    for tva, nm in targets.items():
        log(f"  {nm} ({tva:#x}): LEAs={[hex(x) for x in found[tva]] if found[tva] else 'NONE'}")

    # ---- 6. dump app_id LEA site 0x180278248 region ----
    log("\n===== app_id LEA site region 0x180278248 (context -0x40) =====")
    aoff = 0x180278248 - IMAGE_BASE
    dump_hex(data, IMAGE_BASE, aoff - 0x40, 0x180)
    decode_ops(data, aoff - 0x40, 0x180, limit=60)

    # ---- 7. device_id LEA site 0x18004916e ----
    log("\n===== device_id LEA site 0x18004916e (context -0x20) =====")
    doff = 0x18004916e - IMAGE_BASE
    dump_hex(data, IMAGE_BASE, doff - 0x20, 0x100)
    decode_ops(data, doff - 0x20, 0x100, limit=40)

    # ---- 8. x-ss-stub string neighborhood (maybe table of headers) ----
    log("\n===== x-ss-stub string 0x18079270d neighborhood (-0x40..+0x80) =====")
    so = 0x18079270D - IMAGE_BASE
    dump_hex(data, IMAGE_BASE, so - 0x40, 0x100)

    # ---- 9. header-name table 0x1807FD0D0 neighborhood ----
    log("\n===== header-name cluster 0x1807FD0D0 neighborhood =====")
    ho = 0x1807FD0C0 - IMAGE_BASE
    dump_hex(data, IMAGE_BASE, ho, 0x80)

    log("\nDONE step24")

if __name__ == "__main__":
    main()
