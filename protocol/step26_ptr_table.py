# -*- coding: utf-8 -*-
import pefile, os, struct, re

BASE = r"E:\douyin\8.7.0"
DLL = os.path.join(BASE, "sscronet.dll")
OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), r"out\step26_result.log")

# known string / table VAs (sscronet, ImageBase 0x180000000)
TARGETS = {
    0x1807FD094: "x-ss-dp.rdata",
    0x1807FD09C: "x-tt-bypass-dp.rdata",
    0x1807FD0D5: "x-khronos.rdata",
    0x1807FD0DF: "x-gorgon.rdata",
    0x1807FD0E8: "x-ladon.rdata",
    0x1807FD0F0: "x-tython.rdata",
    0x1807FD0F9: "x-argus.rdata",
    0x18079270D: "x-ss-stub.rdata",
    0x1805584A9: "x-gorgon.text",
    0x180558532: "x-tython.text",
    0x1807FD0C0: "strtab",
    0x1807FD128: "ptrtable",
    0x1807FD130: "ptrtable+8",
    0x1807FD138: "ptrtable+16",
    0x1807FD140: "ptrtable+24",
}
PTR_CANDIDATES = [0x18055CEB0, 0x180009130, 0x18009130, 0x18055D4D0]
HEADER_BUILDER_HINT = 0x1805584A7
MD5_HINT = 0x180428BD7
SHA256_HINT = 0x180423680

def log(f, s):
    f.write(s + "\n")

def va2off(pe, va):
    return pe.get_offset_from_rva(va - pe.OPTIONAL_HEADER.ImageBase)

def off2va(pe, off):
    for sec in pe.sections:
        if sec.PointerToRawData <= off < sec.PointerToRawData + sec.SizeOfRawData:
            return pe.OPTIONAL_HEADER.ImageBase + sec.VirtualAddress + (off - sec.PointerToRawData)
    return None

def cstr(data, off, maxlen=80):
    end = off
    n = min(len(data), off + maxlen)
    while end < n and data[end] != 0:
        end += 1
    raw = data[off:end]
    try:
        return raw.decode("ascii")
    except Exception:
        return repr(raw)

def parse_pdata(pe):
    """return sorted list of (begin_rva, end_rva, unwind_rva, file_off)"""
    ib = pe.OPTIONAL_HEADER.ImageBase
    ents = []
    for sec in pe.sections:
        sn = sec.Name.rstrip(b"\x00").decode("ascii", "replace")
        if sn != ".pdata":
            continue
        raw = pe.__data__[sec.PointerToRawData:sec.PointerToRawData + sec.SizeOfRawData]
        for i in range(0, len(raw) - 11, 12):
            b, e, u = struct.unpack_from("<III", raw, i)
            if 0 < b < e < 0x01000000:
                ents.append((b, e, u, sec.PointerToRawData + i))
        log(f, "  .pdata entries parsed: %d (raw=0x%x)" % (len(ents), len(raw)))
    ents.sort()
    return ents

def pdata_lookup(ents, rva):
    # linear scan is fine (tens of thousands of entries)
    for b, e, u, fo in ents:
        if b <= rva < e:
            return b, e, u, fo
    return None

def section_range(pe, name):
    ib = pe.OPTIONAL_HEADER.ImageBase
    for sec in pe.sections:
        sn = sec.Name.rstrip(b"\x00").decode("ascii", "replace")
        if sn == name:
            return (ib + sec.VirtualAddress,
                    ib + sec.VirtualAddress + sec.Misc_VirtualSize,
                    sec.PointerToRawData,
                    sec.SizeOfRawData)
    return None

with open(OUT, "w", encoding="utf-8") as f:
    log(f, "===== step26: pdata + ptrtable + .text xref scan =====")
    pe = pefile.PE(DLL, fast_load=False)
    data = pe.__data__
    ib = pe.OPTIONAL_HEADER.ImageBase

    for sec in pe.sections:
        sn = sec.Name.rstrip(b"\x00").decode("ascii", "replace")
        log(f, "  sec %s va=0x%x vsize=0x%x raw=0x%x file=0x%x" % (
            sn, ib + sec.VirtualAddress, sec.Misc_VirtualSize,
            sec.SizeOfRawData, sec.PointerToRawData))

    # ---- A. raw dump .text cluster 0x180558400-0x180558600 ----
    log(f, "")
    log(f, "##### A. raw dump .text 0x180558400-0x180558600 #####")
    a0, a1 = 0x180558400, 0x180558600
    off0 = va2off(pe, a0)
    chunk = data[off0:off0 + (a1 - a0)]
    for i in range(0, len(chunk), 16):
        row = chunk[i:i + 16]
        hx = " ".join("%02x" % b for b in row)
        asc = "".join(chr(b) if 32 <= b < 127 else "." for b in row)
        log(f, "  0x%x: %-47s |%s|" % (a0 + i, hx, asc))

    # ---- B. dump ptr table raw at 0x1807FD128 ----
    log(f, "")
    log(f, "##### B. ptr table @0x1807FD128 raw #####")
    pto = va2off(pe, 0x1807FD128)
    pt = data[pto:pto + 0x20]
    log(f, "  hex: {pt.hex()}")
    for i in range(0, len(pt), 8):
        lo, hi = struct.unpack_from("<II", pt, i)
        full = (hi << 32) | lo
        log(f, "  +0x%02x: lo=0x%08x hi=0x%08x full=0x%x" % (i, lo, hi, full))

    # ---- C. parse .pdata, locate functions ----
    log(f, "")
    log(f, "##### C. pdata function bounds #####")
    ents = parse_pdata(pe)
    probes = [("header-builder-hint", HEADER_BUILDER_HINT)]
    for va in PTR_CANDIDATES:
        probes.append(("ptr-cand 0x%x" % va, va))
    found_funcs = []
    for label, va in probes:
        rva = va - ib
        hit = pdata_lookup(ents, rva)
        if not hit:
            log(f, "  {label}: rva=0x%x -> NO pdata entry" % rva)
            continue
        b, e, u, fo = hit
        log(f, "  {label}: rva=0x%x -> func rva=0x%x-0x%x size=0x%x unwind=0x%x" % (
            rva, b, e, e - b, u))
        found_funcs.append((label, ib + b, ib + e, e - b))

    # also resolve containing func for exact 0x1805584a9 / 0x180558532
    for label, va in [("x-gorgon.text", 0x1805584A9), ("x-tython.text", 0x180558532)]:
        rva = va - ib
        hit = pdata_lookup(ents, rva)
        if hit:
            b, e, u, fo = hit
            log(f, "  {label}: -> func 0x%x-0x%x size=0x%x" % (ib + b, ib + e, e - b))
        else:
            log(f, "  {label}: NO pdata")

    # ---- D. capstone disasm each found function; list E8 call targets ----
    log(f, "")
    log(f, "##### D. disasm functions (calls to MD5/SHA hints highlighted) #####")
    try:
        from capstone import Cs, CS_ARCH_X86, CS_MODE_64
        md = Cs(CS_ARCH_X86, CS_MODE_64)
        md.detail = False
        have_cs = True
    except Exception as e:
        log(f, "  capstone unavailable: %r" % (e,))
        have_cs = False

    if have_cs:
        for label, fva, feva, fsz in found_funcs:
            log(f, "")
            log(f, "--- {label} func 0x%x-0x%x (0x%x bytes) ---" % (fva, feva, fsz))
            foff = va2off(pe, fva)
            code = data[foff:foff + fsz]
            count = 0
            calls = []
            for insn in md.disasm(code, fva):
                mark = ""
                if insn.mnemonic == "call" and insn.op_str.startswith("0x"):
                    try:
                        tgt = int(insn.op_str, 16)
                    except Exception:
                        tgt = None
                    if tgt is not None:
                        near_md5 = abs(tgt - MD5_HINT) < 0x400
                        near_sha = abs(tgt - SHA256_HINT) < 0x400
                        calls.append(tgt)
                        if near_md5:
                            mark = "  ; ~MD5 0x%x" % tgt
                        elif near_sha:
                            mark = "  ; ~SHA256_K 0x%x" % tgt
                log(f, "  0x%x: %s %s%s" % (insn.address, insn.mnemonic, insn.op_str, mark))
                count += 1
                if count >= 900:
                    log(f, "  ...truncated at 900 insns")
                    break
            log(f, "  [calls] total=%d unique=%d" % (len(calls), len(set(calls))))
            for t in sorted(set(calls)):
                log(f, "    -> 0x%x" % t)

    # ---- E. full .text xref scan: RIP-relative LEA + mov imm64 ----
    log(f, "")
    log(f, "##### E. .text xref scan (LEA rip-rel + mov r64,imm64) #####")
    tsec = section_range(pe, ".text")
    log(f, "  .text va=0x%x-0x%x file=0x%x len=0x%x" % (
        tsec[0], tsec[1], tsec[2], tsec[3]))
    text = data[tsec[2]:tsec[2] + tsec[3]]
    text_va0 = tsec[0]

    # LEA: 48/4C 8D + modrm in {05,0D,15,1D,25,2D,35,3D} (mod=00 rm=101) + disp32
    lea_re = re.compile(rb"[\x48\x4c]\x8d[\x05\x0d\x15\x1d\x25\x2d\x35\x3d]")
    # mov r64, imm64: 48/49 B8-BF + imm64
    imm_re = re.compile(rb"[\x48\x49][\xb8-\xbf]")

    lea_hits = {}
    for m in lea_re.finditer(text):
        ip = tsec[2] + m.start()
        va = text_va0 + m.start()
        disp = struct.unpack_from("<i", text, m.end())[0]
        tgt = va + m.start() + 7 + disp  # next insn = va+7 (48 8D xx disp32)
        # wait: insn len = 2 + 4 = 6?  48 8D 05 disp32 = 7 bytes total
        tgt = va + 7 + disp
        if tgt in TARGETS:
            lea_hits.setdefault(tgt, []).append(va)
    log(f, "  LEA hits on known targets: %d target(s), %d site(s)" % (
        len(lea_hits), sum(len(v) for v in lea_hits.values())))
    for tgt, sites in sorted(lea_hits.items()):
        for s in sites:
            log(f, "    LEA @0x%x -> 0x%x (%s)" % (s, tgt, TARGETS[tgt]))

    imm_hits = {}
    for m in imm_re.finditer(text):
        va = text_va0 + m.start()
        imm = struct.unpack_from("<Q", text, m.end())[0]
        if imm in TARGETS:
            imm_hits.setdefault(imm, []).append(va)
    log(f, "  imm64 hits on known targets: %d target(s), %d site(s)" % (
        len(imm_hits), sum(len(v) for v in imm_hits.values())))
    for tgt, sites in sorted(imm_hits.items()):
        for s in sites:
            log(f, "    MOV imm64 @0x%x -> 0x%x (%s)" % (s, tgt, TARGETS[tgt]))

    # also: LEA/imm64 whose target equals PTR_CANDIDATES
    for va in PTR_CANDIDATES:
        n_lea = len(lea_hits.get(va, []))
        n_imm = len(imm_hits.get(va, []))
        if n_lea or n_imm:
            log(f, "  ptr-cand 0x%x: lea=%d imm64=%d" % (va, n_lea, n_imm))

    # ---- F. .text bare header-name strings + imm64 prefix check ----
    log(f, "")
    log(f, "##### F. .text bare name strings / imm64 operands #####")
    NAMES = [b"x-gorgon", b"x-tython", b"x-argus", b"x-ladon",
             b"x-ss-dp", b"x-khronos", b"x-ss-stub", b"x-khronos"]
    seen = set()
    for nd in NAMES:
        start = 0
        found = 0
        while True:
            i = text.find(nd, start)
            if i < 0:
                break
            va = text_va0 + i
            prefix = text[max(0, i - 8):i]
            is_imm64 = (i >= 2 and text[i - 2] in (0x48, 0x49)
                        and 0xB8 <= text[i - 1] <= 0xBF)
            key = (nd, va, is_imm64)
            if key not in seen:
                seen.add(key)
                log(f, "  {nd!r} @0x%x imm64=%s pre=%s" % (
                    va, is_imm64, prefix.hex()))
                found += 1
            start = i + 1
            if found > 30:
                break

    # ---- G. exact prefix bytes before 0x1805584a9 ----
    log(f, "")
    log(f, "##### G. bytes before 0x1805584a9 (expect 48 B8 + imm64 'x-gorgon') #####")
    go = va2off(pe, 0x1805584A9)
    pre = data[go - 16:go + 16]
    log(f, "  file=0x%x: %s" % (go - 16, pre.hex()))
    log(f, "  ascii: %s" % "".join(chr(b) if 32 <= b < 127 else "." for b in pre))

    log(f, "")
    log(f, "##### G2. bytes before 0x180558532 (expect 48 B8 + imm64 'x-tython') #####")
    to = va2off(pe, 0x180558532)
    pre2 = data[to - 16:to + 16]
    log(f, "  file=0x%x: %s" % (to - 16, pre2.hex()))
    log(f, "  ascii: %s" % "".join(chr(b) if 32 <= b < 127 else "." for b in pre2))

    # ---- H. string-table region 0x1807FD0C0..0x1807FD160 full hex+ascii ----
    log(f, "")
    log(f, "##### H. region 0x1807FD0C0-0x1807FD160 hex+ascii #####")
    so = va2off(pe, 0x1807FD0C0)
    reg = data[so:so + 0xA0]
    for i in range(0, len(reg), 16):
        row = reg[i:i + 16]
        hx = " ".join("%02x" % b for b in row)
        asc = "".join(chr(b) if 32 <= b < 127 else "." for b in row)
        log(f, "  0x%x: %-47s |%s|" % (0x1807FD0C0 + i, hx, asc))

    pe.close()
    log(f, "")
    log(f, "DONE step26")
