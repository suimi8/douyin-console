#!/usr/bin/env python3
"""Step6: find do_sign callback registrars in sscronet + search main.dll for gorgon/argus algorithm."""
import pefile, struct, os

OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), r"out")
os.makedirs(OUT, exist_ok=True)

def to_log(*a):
    s = " ".join(str(x) for x in a)
    return s.encode("ascii", errors="replace").decode("ascii")

def rva_of(pe, va):
    return va - pe.OPTIONAL_HEADER.ImageBase

def file_off(pe, rva):
    return pe.get_offset_from_rva(rva)

def read_va(pe, f, va, n):
    try:
        o = file_off(pe, rva_of(pe, va))
        f.seek(o); return f.read(n)
    except Exception:
        return b""

def lea_targets_at(pe, f, va, span):
    """scan LEA R64, [rip+disp32] = 48 8d xx disp32 or 4c 8d xx disp32; return target VAs."""
    b = read_va(pe, f, va, span)
    if not b: return []
    out = []
    for i in range(len(b) - 6):
        mod = b[i]
        if mod not in (0x48, 0x4C): continue
        if b[i+1] != 0x8D: continue
        rm = b[i+2]
        if (rm & 0xC7) != 0x05: continue  # RIP-relative
        disp = struct.unpack_from("<i", b, i+3)[0]
        tgt = va + i + 7 + disp
        out.append((va + i, tgt))
    return out

def dump_ascii(pe, f, va, n):
    b = read_va(pe, f, va, n)
    return b.rstrip(b"\x00") if b else b""

def hexdump_at(pe, f, va, n, prefix):
    b = read_va(pe, f, va, n)
    print(to_log(f"\n{prefix} @ 0x{va:x} ({len(b)} bytes):"))
    for i in range(0, len(b), 16):
        print(to_log(f"  {va+i:012x}  {b[i:i+16].hex(' ')}"))

print("=" * 80)
print("PART A: do_sign_set callers in sscronet — find callback being registered")
print("=" * 80)

SS = r"E:\douyin\8.7.0\sscronet.dll"
pe = pefile.PE(SS, fast_load=True)
pe.parse_data_directories()
IB = pe.OPTIONAL_HEADER.ImageBase

CALLERS = [0x180390720, 0x18061d479]
DO_SIGN_SET = 0x180030870

with open(SS, "rb") as f:
    for cur in CALLERS:
        # find function start: scan back for int3 padding
        start = cur
        # read a chunk before and after
        back_va = max(IB + 0x1000, cur - 0x200)
        b = read_va(pe, f, back_va, 0x300)
        if not b: continue
        # find last run of 0xcc before (cur-back_va)
        off = cur - back_va
        j = off
        while j > 0 and b[j-1] == 0xCC: j -= 1
        # back up to end of previous non-int3 region's padding start: scan further back to find 2+ cc gap then function start
        # simpler: scan back to first 0xCC after code, function starts after cc run
        # find previous function end by looking for cc run of >=2 before j
        k = j
        while k > 3:
            if b[k-1] == 0xCC and b[k-2] == 0xCC:
                # walk back through cc
                m = k
                while m > 0 and b[m-1] == 0xCC: m -= 1
                # m is now after previous function's last real byte; function start = m if we want this region start
                # Actually current function starts after the int3 run ending at j. The int3 run may start earlier.
                break
            k -= 1
        # walk back from j through all cc
        m = j
        while m > 0 and b[m-1] == 0xCC: m -= 1
        start = back_va + m
        print(to_log(f"\nCaller 0x{cur:x} → function start ~0x{start:x}"))
        # dump from start, search for call/lea relative to DO_SIGN_SET or string setup
        dump_va = start
        span = 0x800
        chunk = read_va(pe, f, dump_va, span)
        # find E8 rel32 calls and check if target == DO_SIGN_SET
        print(to_log(f"  scanning calls in [0x{dump_va:x}, 0x{dump_va+span:x}) for target {DO_SIGN_SET:#x}:"))
        for i in range(len(chunk) - 5):
            if chunk[i] == 0xE8:
                rel = struct.unpack_from("<i", chunk, i+1)[0]
                tgt = dump_va + i + 5 + rel
                if tgt == DO_SIGN_SET:
                    print(to_log(f"    CALL do_sign_set at 0x{dump_va+i:x}"))
            # also lea of string args near call
        # LEA targets (likely string args / vtables)
        targets = lea_targets_at(pe, f, dump_va, span)
        # dedupe
        seen = set(); uniq = []
        for site, tgt in targets:
            if tgt in seen: continue
            seen.add(tgt); uniq.append((site, tgt))
        print(to_log(f"  LEA targets in region ({len(uniq)} unique):"))
        for site, tgt in uniq[:40]:
            s = dump_ascii(pe, f, tgt, 48)
            try:
                txt = s.decode("utf-8", errors="replace")
            except Exception:
                txt = repr(s)
            # printable filter
            txt = "".join(c if 32 <= ord(c) < 127 else "." for c in txt)
            print(to_log(f"    lea @0x{site:x} → 0x{tgt:x}  \"{txt}\""))

print("\n" + "=" * 80)
print("PART B: search main.dll (199MB) for signing strings/constants")
print("=" * 80)

MD = r"E:\douyin\8.7.0\main.dll"
sz = os.path.getsize(MD)
print(to_log(f"main.dll size: {sz:,} bytes"))

# memory-map and search raw bytes (do NOT full pefile parse 199MB)
import mmap
with open(MD, "rb") as f:
    mm = mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ)

    def find_all(pat, label, cap=40):
        hits = []
        pos = 0
        while len(hits) < cap:
            i = mm.find(pat, pos)
            if i < 0: break
            hits.append(i)
            pos = i + 1
        print(to_log(f"\n[{label}] pattern {pat[:20]!r}...  hits={len(hits)}{'+' if len(hits)>=cap else ''}"))
        for h in hits[:cap]:
            # show context ascii
            ctx = mm[max(0,h-16):h+32]
            txt = "".join(chr(c) if 32<=c<127 else "." for c in ctx)
            print(to_log(f"  off 0x{h:x} ({h/1048576:.1f}MB)  ctx={txt!r}"))
        return hits

    # key strings
    for pat, lab in [
        (b"x-gorgon", "x-gorgon"),
        (b"x-argus", "x-argus"),
        (b"x-khronos", "x-khronos"),
        (b"x-ladon", "x-ladon"),
        (b"0404b0d3", "0404b0d3"),
        (b"X-GORGON", "X-GORGON-upper"),
        (b"X-ARGUS", "X-ARGUS-upper"),
        (b"do_sign", "do_sign"),
        (b"sign_request", "sign_request"),
        (b"gorgon", "gorgon-any"),
    ]:
        find_all(pat, lab)

    # hex alphabet lowercase in .rdata-like area
    print(to_log("\n[hex lower] searching b'0123456789abcdef' in main.dll:"))
    find_all(b"0123456789abcdef", "hex-lower")

    # MD5 init A as LE dword sequence
    md5_abcd = struct.pack("<IIII", 0x67452301, 0xefcdab89, 0x98badcfe, 0x10325476)
    find_all(md5_abcd, "MD5 ABCD contiguous")

    # SHA256 init H0 contiguous 8 dwords
    sha256_h = struct.pack("<8I", 0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a,
                           0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19)
    find_all(sha256_h, "SHA256 H0 contiguous")

    # XXTEA delta64 LE
    find_all(struct.pack("<Q", 0x9e3779b97f4a7c15), "TEA delta64")
    # TEA delta32 LE
    find_all(struct.pack("<I", 0x9e3779b9), "TEA delta32")

    # AES S-box start
    find_all(bytes.fromhex("637c777bf26b6fc5"), "AES S-box")

    # MD5 T[1]=0xd76aa478 then T[2]=0xe8c7b756 contiguous would be strong
    find_all(struct.pack("<II", 0xd76aa478, 0xe8c7b756), "MD5 T1+T2 contiguous")

    # device_id / aid / tt_webid context strings
    for pat, lab in [
        (b"x-bd-device-id", "x-bd-device-id"),
        (b"x-ss-stub", "x-ss-stub"),
        (b"x-tt-bypass-dp", "x-tt-bypass-dp"),
        (b"passport", "passport"),
        (b"bdturing", "bdturing"),
    ]:
        find_all(pat, lab)

    mm.close()

print("\n" + "=" * 80)
print("DONE step6")
print("=" * 80)
