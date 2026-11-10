import struct
from collections import namedtuple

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

# Scan backward from 0x180556fd2 for function prologue patterns.
# Typical x64 prologues: 48 89 5c 24 08 / 48 89 74 24 10 / 40 53 / 48 83 EC xx / 4c 8b dc / 48 81 EC
CALL_VA = 0x180556fd2
CALL_RVA = rva_of_va(CALL_VA)
SEARCH_BACK = 0x800  # search up to 2KB back
start_rva = CALL_RVA - SEARCH_BACK
chunk = read_bytes(start_rva, SEARCH_BACK)
chunk_off_in = 0

PROLOGUES = [
    (b"\x48\x89\x5c\x24\x08", "mov [rsp+8], rbx"),
    (b"\x48\x89\x6c\x24\x08", "mov [rsp+8], rbp"),
    (b"\x48\x89\x74\x24\x10", "mov [rsp+10h], rsi"),
    (b"\x48\x89\x7c\x24\x10", "mov [rsp+10h], rdi"),
    (b"\x40\x53", "push rbx"),
    (b"\x40\x55", "push rbp"),
    (b"\x40\x56", "push rsi"),
    (b"\x40\x57", "push rdi"),
    (b"\x41\x54", "push r12"),
    (b"\x41\x55", "push r13"),
    (b"\x41\x56", "push r14"),
    (b"\x41\x57", "push r15"),
    (b"\x48\x83\xec", "sub rsp, imm8"),
    (b"\x48\x81\xec", "sub rsp, imm32"),
    (b"\x4c\x8b\xdc", "mov r11, rsp"),
    (b"\x4c\x89\x4c\x24\x08", "mov [rsp+8], r9"),
    (b"\x4c\x89\x44\x24\x08", "mov [rsp+8], r8"),
]

candidates = []
for pat, desc in PROLOGUES:
    idx = 0
    while True:
        j = chunk.find(pat, idx)
        if j < 0:
            break
        rva = start_rva + j
        # must be before CALL
        if rva < CALL_RVA:
            candidates.append((rva, desc, pat))
        idx = j + 1

candidates.sort(key=lambda x: x[0], reverse=True)

print("=== prologue candidates before CALL 0x180556fd2 (search 0x%x..0x%x) ===" % (start_rva, CALL_RVA))
print("count:", len(candidates))
for rva, desc, pat in candidates[:30]:
    print("  rva=0x%x va=0x%x  %s  [%s]" % (rva, va_of(rva), desc, pat.hex()))

# Also look for RET before call (function-end marker)
rets = []
idx = 0
while True:
    j = chunk.find(b"\xc3", idx)
    if j < 0:
        break
    rva = start_rva + j
    if rva < CALL_RVA:
        rets.append(rva)
    idx = j + 1

# Keep only rets that follow something that looks like end (preceded by int3 padding 0xcc or another ret)
print("\n=== ret (0xc3) before CALL, keep those after 0xcc padding or after call ===")
last_pro = None
shown = 0
for rva in rets:
    # check if previous bytes are 0xcc or 0xc3 or call
    prev = read_bytes(rva - 4, 4)
    if prev and (prev[:4] == b"\xcc\xcc\xcc\xcc" or prev[3:4] == b"\xc3"):
        print("  ret rva=0x%x va=0x%x (after padding/ret)" % (rva, va_of(rva)))
        shown += 1
print("shown:", shown, "total rets:", len(rets))

# Choose the closest good prologue: nearest 48 89 5c 24 08 / 48 81 EC / sub rsp before call
best = None
for pat, desc in PROLOGUES:
    j = chunk.rfind(pat, 0, CALL_RVA - start_rva)
    if j < 0:
        continue
    rva = start_rva + j
    # distance to call
    dist = CALL_RVA - rva
    score = (desc in ("sub rsp, imm8", "sub rsp, imm32", "mov [rsp+8], rbx"), -dist)
    if best is None or score > best[0]:
        best = (score, rva, desc, pat)

if best:
    func_rva = best[1]
    print("\n=== best prologue candidate: rva=0x%x va=0x%x  %s" % (func_rva, va_of(func_rva), best[2]))

    # dump 0x100 bytes before prologue too (in case real entry is earlier)
    dump_start = max(func_rva - 0x40, TEXT_RVA)
    dump_end = CALL_RVA + 0x200
    dump_len = dump_end - dump_start
    blob = read_bytes(dump_start, dump_len)
    print("\n=== dump caller 0x%x..0x%x (va 0x%x..0x%x) ===" % (dump_start, dump_end, va_of(dump_start), va_of(dump_end)))
    for i in range(0, len(blob), 16):
        rva = dump_start + i
        row = blob[i:i+16]
        print("0x%x | %s | %s" % (
            va_of(rva),
            row.hex(),
            "".join(chr(b) if 32 <= b < 127 else "." for b in row),
        ))

    # scan LEA + CALL in the caller region
    print("\n=== LEA rip-relative in caller ===")
    i = 0
    while i < len(blob) - 6:
        if blob[i] == 0x4c and blob[i+1] == 0x8d and blob[i+2] & 0xc7 == 0x05:
            # lea r8, [rip+disp32]  rex.wb lea r8
            disp = struct.unpack_from("<i", blob, i + 3)[0]
            insn_rva = dump_start + i
            target_rva = insn_rva + 7 + disp
            print("  lea r8  @ 0x%x -> 0x%x" % (va_of(insn_rva), va_of(target_rva)))
            i += 7
            continue
        if blob[i] == 0x48 and blob[i+1] == 0x8d and blob[i+2] & 0xc7 == 0x05:
            disp = struct.unpack_from("<i", blob, i + 3)[0]
            insn_rva = dump_start + i
            reg = (blob[i+2] >> 3) & 7
            target_rva = insn_rva + 7 + disp
            regs = ["rax","rcx","rdx","rbx","rsp","rbp","rsi","rdi"]
            print("  lea %s  @ 0x%x -> 0x%x" % (regs[reg], va_of(insn_rva), va_of(target_rva)))
            i += 7
            continue
        if blob[i] == 0x4d and blob[i+1] == 0x8d and blob[i+2] & 0xc7 == 0x05:
            disp = struct.unpack_from("<i", blob, i + 3)[0]
            insn_rva = dump_start + i
            reg = (blob[i+2] >> 3) & 7
            regs = ["r8","r9","r10","r11","r12","r13","r14","r15"]
            target_rva = insn_rva + 7 + disp
            print("  lea %s  @ 0x%x -> 0x%x" % (regs[reg], va_of(insn_rva), va_of(target_rva)))
            i += 7
            continue
        i += 1

    print("\n=== CALL rel32 in caller ===")
    i = 0
    while i < len(blob) - 5:
        if blob[i] == 0xe8:
            disp = struct.unpack_from("<i", blob, i + 1)[0]
            insn_rva = dump_start + i
            target_rva = insn_rva + 5 + disp
            print("  CALL @ 0x%x -> 0x%x" % (va_of(insn_rva), va_of(target_rva)))
            i += 5
            continue
        i += 1
else:
    print("no good prologue found")
