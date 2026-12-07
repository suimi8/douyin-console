#!/usr/bin/env python3
"""Step8: dump do_sign callback functions, resolve LEA/E8, recursive call-graph exploration."""
import pefile, struct, os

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

SS = r"E:\douyin\8.7.0\sscronet.dll"
pe = pefile.PE(SS, fast_load=True)
pe.parse_data_directories()
IB = pe.OPTIONAL_HEADER.ImageBase

# known interesting targets
KNOWN = {
    0x180030870: "do_sign_set",
    0x1800309f0: "do_sign_get",
    0x180030860: "algorithm_prefer_set",
    0x1800309e0: "algorithm_prefer_get",
}

def dump_ascii_at(pe, f, va, n):
    b = read_va(pe, f, va, n)
    if not b: return ""
    s = b.split(b"\x00")[0][:60]
    return "".join(chr(c) if 32 <= c < 127 else "." for c in s)

def resolve_leas(pe, f, va, span):
    """Return list of (site, target, string_preview)."""
    b = read_va(pe, f, va, span)
    out = []
    if not b: return out
    for i in range(len(b) - 6):
        mod = b[i]
        if mod not in (0x48, 0x4C): continue
        if b[i+1] != 0x8D: continue
        rm = b[i+2]
        if (rm & 0xC7) != 0x05: continue
        disp = struct.unpack_from("<i", b, i+3)[0]
        tgt = va + i + 7 + disp
        s = dump_ascii_at(pe, f, tgt, 48)
        out.append((va + i, tgt, s))
    return out

def resolve_calls(pe, f, va, span):
    """Return list of (site, target)."""
    b = read_va(pe, f, va, span)
    out = []
    if not b: return out
    for i in range(len(b) - 5):
        if b[i] == 0xE8:
            rel = struct.unpack_from("<i", b, i+1)[0]
            tgt = va + i + 5 + rel
            out.append((va + i, tgt))
    return out

def dump_fn(pe, f, va, span, label, depth=0, seen=None, max_depth=2):
    if seen is None: seen = set()
    if va in seen: return
    seen.add(va)
    indent = "  " * depth
    name = KNOWN.get(va, "")
    print(to_log(f"\n{indent}=== {label} @ 0x{va:x} {name} (span 0x{span:x}) ==="))
    b = read_va(pe, f, va, span)
    if not b:
        print(to_log(f"{indent}  <read fail>")); return
    # hexdump first 0x80
    for i in range(0, min(len(b), 0x100), 16):
        print(to_log(f"{indent}  {va+i:012x}  {b[i:i+16].hex(' ')}"))
    # LEAs
    leas = resolve_leas(pe, f, va, span)
    print(to_log(f"{indent}  LEAs ({len(leas)}):"))
    for site, tgt, s in leas:
        tag = KNOWN.get(tgt, "")
        print(to_log(f"{indent}    0x{site:x} → 0x{tgt:x} {tag}  \"{s}\""))
    # CALLs
    calls = resolve_calls(pe, f, va, span)
    print(to_log(f"{indent}  CALLs ({len(calls)}):"))
    call_targets = []
    for site, tgt in calls:
        tag = KNOWN.get(tgt, "")
        # skip obviously bad (outside module text)
        ok = IB + 0x1000 <= tgt < IB + 0x790000
        mark = " [TEXT]" if ok else " [skip]"
        print(to_log(f"{indent}    0x{site:x} → 0x{tgt:x} {tag}{mark}"))
        if ok and tgt not in KNOWN and depth < max_depth:
            call_targets.append(tgt)
    # recurse into a few unknown text targets (cap 6)
    for tgt in call_targets[:6]:
        # guess function length: read until 5 consecutive int3 or ret+int3
        dump_fn(pe, f, tgt, 0x120, "callee", depth+1, seen, max_depth-1 if depth+1>=max_depth else max_depth)

with open(SS, "rb") as f:
    # 1) Confirm callback target for call@0x18061d476 lea
    # lea rdx,[rip+0x27] @ 0x18061d476 → target = 0x18061d47d+0x27 = 0x18061d4a4
    # But function likely starts at 0x18061d4a0 (push rsi). Dump both.
    print(to_log("=" * 80))
    print(to_log("PART A: callback 2 (TTNLM init path) near 0x18061d4a0"))
    print(to_log("=" * 80))
    # dump from 0x18061d49e to find exact prologue
    b = read_va(pe, f, 0x18061d498, 0x40)
    print(to_log("bytes 0x18061d498: " + b.hex(" ")))
    dump_fn(pe, f, 0x18061d4a0, 0x200, "callback_ttnlm", seen=set(), max_depth=2)

    # 2) Callback for call@0x180390716 lea rdx,[rip+0xe0]
    # site 0x180390716? From dump: at 0x180390716: 48 8d 15 e0 00 00 00 is at offset
    # call site dump line 000180390719: 0e 48 8d 15 e0 00 00 00 → lea at 0x18039071a
    # RIP=0x180390721, rdx=0x180390721+0xe0=0x180390801
    # Need to find function containing 0x180390801 - likely mid-function or a separate thunk
    print(to_log("\n" + "=" * 80))
    print(to_log("PART B: callback 1 (0x180390720 path) lea target ~0x180390801"))
    print(to_log("=" * 80))
    # dump region around 0x1803907f0-0x180390900 to find function boundary
    b = read_va(pe, f, 0x1803907e0, 0x80)
    print(to_log("bytes 0x1803907e0: " + b.hex(" ")))
    # search back for int3 before 0x180390801
    b2 = read_va(pe, f, 0x180390780, 0x90)
    # find int3 runs
    for i in range(len(b2)-3):
        if b2[i]==0xCC and b2[i+1]==0xCC and b2[i+2]==0xCC:
            nxt = i+1
            while nxt < len(b2) and b2[nxt]==0xCC: nxt += 1
            start = 0x180390780 + nxt
            print(to_log(f"  function start after int3 run @ 0x{start:x}"))
    # try dump at 0x1803907fc (might be push rsi before lea target 0x801)
    for start in (0x1803907f8, 0x1803907fc, 0x180390800, 0x180390801):
        bb = read_va(pe, f, start, 8)
        print(to_log(f"  @0x{start:x}: {bb.hex(' ')}"))
    dump_fn(pe, f, 0x1803907fc, 0x200, "callback1_candidate", seen=set(), max_depth=2)

    # 3) Also dump the area around known MD5/TEA constants to find enclosing functions
    print(to_log("\n" + "=" * 80))
    print(to_log("PART C: functions around MD5/TEA code constants"))
    print(to_log("=" * 80))
    # MD5 T1@0x180428c57, TEA delta64@0x18004c424, SHA256 K@0x180423680
    for va, lab in [(0x180428c57, "MD5_T1"), (0x18004c424, "TEA_delta64_a"), (0x18004eeaf, "TEA_delta64_b"), (0x180423680, "SHA256_K")]:
        # find enclosing function: scan back 0x200 for int3 padding then prologue
        chunk = read_va(pe, f, va - 0x200, 0x280)
        if not chunk: continue
        rel = 0x200
        # walk back to int3
        j = rel
        while j > 0 and chunk[j-1] != 0xCC: j -= 1
        m = j
        while m > 0 and chunk[m-1] == 0xCC: m -= 1
        enc_start = va - 0x200 + m
        print(to_log(f"\n[{lab}] const @0x{va:x}, enclosing ~0x{enc_start:x}"))
        dump_fn(pe, f, enc_start, 0x150, lab, seen=set(), max_depth=1)

    # 4) The function at 0x180557ae2 (header builder) - follow its calls
    print(to_log("\n" + "=" * 80))
    print(to_log("PART D: header-builder 0x180557ae2 — follow calls (may reach signer)"))
    print(to_log("=" * 80))
    dump_fn(pe, f, 0x180557ae2, 0x300, "header_builder", seen=set(), max_depth=1)

print("\n" + "=" * 80)
print("DONE step8")
print("=" * 80)
