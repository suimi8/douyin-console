# -*- coding: utf-8 -*-
import pefile, os, struct, re

BASE = r"E:\douyin\8.7.0"
DLLS = {
    "sscronet": os.path.join(BASE, "sscronet.dll"),
    "metasecml": os.path.join(BASE, "mssdk", "metasecml.dll"),
    "main": os.path.join(BASE, "main.dll"),
}
OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), r"out\step25_result.log")

def log(f, s):
    f.write(s + "\n")

# ---- ASCII-safe string extract ----
def cstr(data, off, maxlen=80):
    end = off
    n = min(len(data), off + maxlen)
    while end < n and data[end] != 0:
        end += 1
    raw = data[off:end]
    try:
        s = raw.decode("ascii")
        return s
    except Exception:
        return repr(raw)

def dump_str(pe, va, f, maxlen=80):
    off = pe.get_offset_from_rva(va - pe.OPTIONAL_HEADER.ImageBase)
    if off is None or off < 0 or off >= len(pe.__data__):
        log(f, "   VA 0x%x -> unmapped" % va)
        return None
    s = cstr(pe.__data__, off, maxlen)
    log(f, "   VA 0x%x file=0x%x: %s" % (va, off, s))
    return s

# ---- header names to search ----
NEEDLES = [
    b"x-gorgon", b"gorgon", b"x-argus", b"argus",
    b"x-khronos", b"khronos", b"x-ss-stub",
    b"x-ss-dp", b"x-tt-bypass-dp", b"x-ladon", b"x-tython",
    b"0404b0d3", b"X-Gorgon", b"X-Argus", b"X-Khronos",
    b"X-SS-Stub", b"X-Gorgon", b"app_id", b"device_id",
    b"metasec", b"set_http_cb", b"MSBridge",
    b"x-bd-client-key", b"x-metasec", b"x-tt-env",
    b"x-use-sdk", b"x-khronos", b"webid", b"ttwid",
]

with open(OUT, "w", encoding="utf-8") as f:
    log(f, "===== step25: raw-byte string search + string dumps + capstone =====")

    for name, path in DLLS.items():
        log(f, "")
        log(f, "##### %s (%s) #####" % (name, path))
        pe = pefile.PE(path, fast_load=False)
        data = pe.__data__
        ib = pe.OPTIONAL_HEADER.ImageBase

        # locate sections
        for sec in pe.sections:
            sn = sec.Name.rstrip(b"\x00").decode("ascii", "replace")
            log(f, "  sec %s va=0x%x size=0x%x file=0x%x" % (
                sn, ib + sec.VirtualAddress, sec.Misc_VirtualSize, sec.PointerToRawData))

        # search each needle across whole file, report file offset + VA if in section
        for nd in NEEDLES:
            hits = []
            start = 0
            while True:
                i = data.find(nd, start)
                if i < 0:
                    break
                hits.append(i)
                start = i + 1
                if len(hits) > 20:
                    break
            if not hits:
                continue
            log(f, "  NEEDLE {nd!r}: {len(hits)} hits")
            for i in hits[:10]:
                # convert file offset -> VA
                va = None
                for sec in pe.sections:
                    if sec.PointerToRawData <= i < sec.PointerToRawData + sec.SizeOfRawData:
                        va = ib + sec.VirtualAddress + (i - sec.PointerToRawData)
                        break
                ctx = data[i:i+len(nd)+16]
                # also show nearby null-terminated printable
                end = i
                while end < len(data) and end < i + 80 and data[end] != 0 and 32 <= data[end] < 127:
                    end += 1
                full = data[i:end].decode("ascii", "replace")
                va_s = "VA=0x%x" % va if va else "VA=?"
                log(f, "    file=0x%x %s ctx=%s  fullstr=%r" % (i, va_s, ctx[:len(nd)+8].hex(), full))
        pe.close()

    # ---- dump known LEA string targets from HTTP handler 0x1802221A0 ----
    log(f, "")
    log(f, "##### string dumps (HTTP handler 0x1802221A0 refs) #####")
    pe = pefile.PE(DLLS["sscronet"], fast_load=False)
    ib = pe.OPTIONAL_HEADER.ImageBase
    for va in [
        0x1807b3b66, 0x1807b3bb0, 0x1807b3be8,   # HTTP body LEAs
        0x18078fc02, 0x18078fb13, 0x18078fc45, 0x18078fc25,  # error/log LEAs near 0x180222561
        0x18078fdc4, 0x18078fd5b, 0x18078fdb5, 0x1807b6780, 0x1807b6d4c,
        0x180792890, 0x1807928ad, 0x18078feb9,   # 0x180278248 region
        0x180793f76, 0x180793f8d, 0x180793f94, 0x180793f9c, 0x180793724,  # device_id region
        0x180794038, 0x180794044, 0x18079404e, 0x180794082, 0x1807940aa,  # bridge strings
        0x1807b3b50, 0x1807b3b70, 0x1807b3ba0, 0x1807b3bc0, 0x1807b3be0, 0x1807b3c00,
    ]:
        dump_str(pe, va, f)

    # dump a few bytes at 0x1807FD0C0 as uint32/uint16 pairs to identify format
    log(f, "")
    log(f, "===== 0x1807FD0C0 as uint32 le pairs =====")
    off = pe.get_offset_from_rva(0x1807FD0C0 - ib)
    chunk = pe.__data__[off:off+0x80]
    for i in range(0, len(chunk), 4):
        w = struct.unpack_from("<I", chunk, i)[0]
        log(f, "  +0x%02x: 0x%08x" % (i, w))

    # ---- capstone disasm HTTP handler 0x1802221A0 (limit ~0x800 bytes) ----
    log(f, "")
    log(f, "===== capstone: HTTP handler 0x1802221A0 =====")
    try:
        from capstone import Cs, CS_ARCH_X86, CS_MODE_64
        md = Cs(CS_ARCH_X86, CS_MODE_64)
        md.detail = False
        start_va = 0x1802221A0
        start_off = pe.get_offset_from_rva(start_va - ib)
        code = pe.__data__[start_off:start_off + 0x800]
        count = 0
        for insn in md.disasm(code, start_va):
            log(f, "  0x%x: %s %s" % (insn.address, insn.mnemonic, insn.op_str))
            count += 1
            if count > 400:
                log(f, "  ...truncated after 400 insns")
                break
    except Exception as e:
        log(f, "  capstone fail: %r" % (e,))

    # ---- capstone disasm 0x18001f8e4 (string builder) ----
    log(f, "")
    log(f, "===== capstone: 0x18001f8e4 =====")
    try:
        start_va = 0x18001f8e4
        start_off = pe.get_offset_from_rva(start_va - ib)
        code = pe.__data__[start_off:start_off + 0x200]
        count = 0
        for insn in md.disasm(code, start_va):
            log(f, "  0x%x: %s %s" % (insn.address, insn.mnemonic, insn.op_str))
            count += 1
            if count > 200:
                break
    except Exception as e:
        log(f, "  capstone fail: %r" % (e,))

    pe.close()
    log(f, "")
    log(f, "DONE step25")
