import struct

DLL = r"E:\douyin\8.7.0\sscronet.dll"
IMAGE_BASE = 0x180000000

with open(DLL, "rb") as f:
    data = f.read()

TEXT_RVA = 0x1000
TEXT_RAW = 0x400
TEXT_SIZE = 0x78e800
RDATA_RVA = 0x790000
RDATA_RAW = 0x78ec00
RDATA_SIZE = 0x609c00

def rva_to_off(rva):
    if TEXT_RVA <= rva < TEXT_RVA + TEXT_SIZE:
        return TEXT_RAW + (rva - TEXT_RVA)
    if RDATA_RVA <= rva < RDATA_RVA + RDATA_SIZE:
        return RDATA_RAW + (rva - RDATA_RVA)
    return None

def off_to_rva(off):
    if TEXT_RAW <= off < TEXT_RAW + TEXT_SIZE:
        return TEXT_RVA + (off - TEXT_RAW)
    if RDATA_RAW <= off < RDATA_RAW + RDATA_SIZE:
        return RDATA_RVA + (off - RDATA_RAW)
    return None

def va_of(rva):
    return IMAGE_BASE + rva

def rva_of_va(va):
    return va - IMAGE_BASE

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

def safe_ascii(b):
    if b is None:
        return "<unmapped>"
    return "".join(chr(c) if 32 <= c < 127 else "." for c in b)

# LEA targets from step12 caller function
TARGETS = [
    0x1807fcc50, 0x1807fcc60, 0x1807fcc70, 0x1807fcc90,
    0x1807fcca0, 0x1807fccb0, 0x1807fccc0, 0x1807fccd0,
    0x1807fccf0, 0x1807a7c1a,
]

print("=== LEA target strings in caller 0x180556f70 ===")
for va in TARGETS:
    rva = rva_of_va(va)
    raw = read_bytes(rva, 64)
    s = read_cstr(rva)
    print("  0x%x: %r  ascii=%r" % (va, raw[:32] if raw else None, safe_ascii(s)))

# Also dump 0x1807fcc00..0x1807fcd20 to see nearby strings
print("\n=== rdata neighborhood 0x1807fcc00..0x1807fcd40 ===")
rva0 = rva_of_va(0x1807fcc00)
blob = read_bytes(rva0, 0x140)
for i in range(0, len(blob), 16):
    rva = rva0 + i
    row = blob[i:i+16]
    print("0x%x | %s | %s" % (
        va_of(rva),
        row.hex(),
        "".join(chr(b) if 32 <= b < 127 else "." for b in row),
    ))

# Continue dump of caller: 0x1805571d2 .. 0x180557a80 (up to header-builder entry)
print("\n=== caller continued 0x1805571d2..0x180557af0 ===")
start = rva_of_va(0x1805571d2)
end = rva_of_va(0x180557af0)
blob = read_bytes(start, end - start)
for i in range(0, len(blob), 16):
    rva = start + i
    row = blob[i:i+16]
    print("0x%x | %s | %s" % (
        va_of(rva),
        row.hex(),
        "".join(chr(b) if 32 <= b < 127 else "." for b in row),
    ))

print("\n=== LEA rip-relative continued ===")
i = 0
while i < len(blob) - 6:
    b0 = blob[i]
    # 48 8d xx disp32  where xx & c7 == 05
    if b0 in (0x48, 0x4c, 0x4d) and blob[i+1] == 0x8d and (blob[i+2] & 0xc7) == 0x05:
        disp = struct.unpack_from("<i", blob, i + 3)[0]
        insn_rva = start + i
        target_rva = insn_rva + 7 + disp
        rex = b0
        reg = (blob[i+2] >> 3) & 7
        if rex == 0x48:
            regs = ["rax","rcx","rdx","rbx","rsp","rbp","rsi","rdi"]
        else:
            regs = ["r8","r9","r10","r11","r12","r13","r14","r15"]
        print("  lea %s  @ 0x%x -> 0x%x" % (regs[reg], va_of(insn_rva), va_of(target_rva)))
        i += 7
        continue
    i += 1

print("\n=== CALL rel32 continued ===")
i = 0
while i < len(blob) - 5:
    if blob[i] == 0xe8:
        disp = struct.unpack_from("<i", blob, i + 1)[0]
        insn_rva = start + i
        target_rva = insn_rva + 5 + disp
        print("  CALL @ 0x%x -> 0x%x" % (va_of(insn_rva), va_of(target_rva)))
        i += 5
        continue
    i += 1

# find callers of caller function entry 0x180556f70
print("\n=== xrefs TO caller entry 0x180556f70 (CALL rel32 only) ===")
FUNC = 0x180556f70
found = []
for off in range(TEXT_RAW, TEXT_RAW + TEXT_SIZE - 5):
    if data[off] == 0xe8:
        disp = struct.unpack_from("<i", data, off + 1)[0]
        rva = off_to_rva(off)
        if rva is None:
            continue
        target = rva + 5 + disp
        if va_of(target) == FUNC:
            found.append(va_of(rva))
print("callers:", ["0x%x" % x for x in found])

# also search LEA of entry (function pointer?)
print("\n=== LEA rip-relative targeting 0x180556f70 ===")
text = data[TEXT_RAW:TEXT_RAW+TEXT_SIZE]
i = 0
hits = []
while i < len(text) - 7:
    b0 = text[i]
    if b0 in (0x48, 0x4c, 0x4d) and text[i+1] == 0x8d and (text[i+2] & 0xc7) == 0x05:
        disp = struct.unpack_from("<i", text, i + 3)[0]
        rva = TEXT_RVA + i
        target = rva + 7 + disp
        if va_of(target) == FUNC:
            hits.append(va_of(rva))
        i += 7
        continue
    i += 1
print("lea hits:", ["0x%x" % x for x in hits])
