#!/usr/bin/env python3
"""Step7: dump do_sign_set call sites to get callback address; inventory Douyin DLLs; scan them for gorgon/argus."""
import pefile, struct, os, glob, mmap

OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), r"out")
os.makedirs(OUT, exist_ok=True)

def to_log(*a):
    return " ".join(str(x) for x in a).encode("ascii", errors="replace").decode("ascii")

def rva_of(pe, va): return va - pe.OPTIONAL_HEADER.ImageBase
def file_off(pe, rva): return pe.get_offset_from_rva(rva)

def read_va(pe, f, va, n):
    try:
        o = file_off(pe, rva_of(pe, va))
        f.seek(o); return f.read(n)
    except Exception:
        return b""

def hexdump_at(pe, f, va, n, prefix):
    b = read_va(pe, f, va, n)
    print(to_log(f"\n{prefix} @ 0x{va:x} ({len(b)} bytes):"))
    for i in range(0, len(b), 16):
        print(to_log(f"  {va+i:012x}  {b[i:i+16].hex(' ')}"))

print("=" * 80)
print("PART A: dump instructions before do_sign_set calls to find RDX = callback ptr")
print("=" * 80)

SS = r"E:\douyin\8.7.0\sscronet.dll"
pe = pefile.PE(SS, fast_load=True)
pe.parse_data_directories()
with open(SS, "rb") as f:
    # dump 0x80 bytes before each call to do_sign_set
    CALLS = [0x180390720, 0x18061d479]
    for c in CALLS:
        hexdump_at(pe, f, c - 0x60, 0x80, f"call site {c:#x} context (-0x60)")
    # also dump function start of TTNLM init area (0x18061d000-ish)
    # search backwards from 0x18061d479 for function prologue / int3 padding
    b = read_va(pe, f, 0x18061d000, 0x500)
    # find last int3 run before 0x479 offset
    off = 0x479
    j = off
    while j > 0 and b[j-1] != 0xCC: j -= 1
    # walk back through cc
    m = j
    while m > 0 and b[m-1] == 0xCC: m -= 1
    print(to_log(f"\nTTNLM init function start candidates near 0x{0x18061d000+m:x}"))
    hexdump_at(pe, f, 0x18061d000 + max(0, m-16), 0x120, "TTNLM init region")

print("\n" + "=" * 80)
print("PART B: inventory E:\\douyin\\8.7.0 DLLs and scan for gorgon/argus strings")
print("=" * 80)

base = r"E:\douyin\8.7.0"
dlls = sorted(glob.glob(os.path.join(base, "*.dll")) + glob.glob(os.path.join(base, "**", "*.dll"), recursive=True))
print(to_log(f"Found {len(dlls)} DLLs under {base}"))

patterns = [
    b"x-gorgon", b"x-argus", b"x-khronos", b"x-ladon", b"x-ss-stub",
    b"x-tt-bypass-dp", b"0404b0d3", b"do_sign", b"gorgon", b"argus",
    b"bdturing", b"set_token_md5", b"new_sign",
]

hits_summary = []
for path in dlls:
    sz = os.path.getsize(path)
    rel = os.path.relpath(path, base)
    try:
        with open(path, "rb") as f:
            mm = mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ)
            local = {}
            for pat in patterns:
                cnt = 0; first = None
                pos = 0
                while True:
                    i = mm.find(pat, pos)
                    if i < 0: break
                    cnt += 1
                    if first is None: first = i
                    pos = i + 1
                    if cnt >= 20: break
                if cnt:
                    # context of first hit
                    ctx = mm[max(0, first-12):first+40]
                    txt = "".join(chr(c) if 32<=c<127 else "." for c in ctx)
                    local[pat.decode()] = (cnt, first, txt)
            mm.close()
            if local:
                hits_summary.append((rel, sz, local))
                print(to_log(f"\n[{rel}] size={sz:,}"))
                for k, (cnt, off, txt) in local.items():
                    print(to_log(f"  {k!r}: {cnt}{'+' if cnt>=20 else ''} hits, first @0x{off:x}  ctx={txt!r}"))
    except Exception as e:
        print(to_log(f"  ERROR {rel}: {e}"))

if not hits_summary:
    print(to_log("\nNo DLLs under 8.7.0 contain any signing string patterns."))

print("\n" + "=" * 80)
print("PART C: look at parent E:\\douyin for other versions / dirs")
print("=" * 80)
for root in [r"E:\douyin"]:
    if os.path.isdir(root):
        for name in sorted(os.listdir(root)):
            p = os.path.join(root, name)
            kind = "DIR" if os.path.isdir(p) else "FILE"
            sz = os.path.getsize(p) if os.path.isfile(p) else "-"
            print(to_log(f"  {kind} {name}  {sz}"))

print("\n" + "=" * 80)
print("DONE step7")
print("=" * 80)
