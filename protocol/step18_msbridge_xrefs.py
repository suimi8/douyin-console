# -*- coding: utf-8 -*-
"""step18: dump MSBridge/MSFrameSign string tables + LEA xrefs in sscronet."""
from __future__ import annotations
import struct, sys
from pathlib import Path

SSCRONET = Path(r"E:\douyin\8.7.0\sscronet.dll")
MAINDLL = Path(r"E:\douyin\8.7.0\main.dll")


def safe(b: bytes) -> str:
    return "".join(chr(x) if 32 <= x < 127 else "." for x in b)


def load_pe(path: Path):
    data = path.read_bytes()
    e_lfanew = struct.unpack_from("<I", data, 0x3C)[0]
    coff = e_lfanew + 4
    nsec = struct.unpack_from("<H", data, coff + 2)[0]
    opt_size = struct.unpack_from("<H", data, coff + 16)[0]
    opt = coff + 20
    magic = struct.unpack_from("<H", data, opt)[0]
    if magic != 0x20B:
        raise SystemExit("not PE32+")
    image_base = struct.unpack_from("<Q", data, opt + 24)[0]
    sec_off = opt + opt_size
    secs = []
    for i in range(nsec):
        off = sec_off + i * 40
        name = data[off:off + 8].rstrip(b"\x00")
        vsz = struct.unpack_from("<I", data, off + 8)[0]
        va = struct.unpack_from("<I", data, off + 12)[0]
        rsz = struct.unpack_from("<I", data, off + 16)[0]
        raw = struct.unpack_from("<I", data, off + 20)[0]
        secs.append((name, va, vsz, raw, rsz))
    return data, image_base, secs


def make_mapper(image_base, secs):
    def rva_to_off(rva: int) -> int | None:
        for _n, va, vsz, raw, rsz in secs:
            span = max(vsz, rsz)
            if va <= rva < va + span:
                return raw + (rva - va)
        return None

    def va_to_off(va: int) -> int | None:
        return rva_to_off(va - image_base)

    return va_to_off


def dump(data, base, va_to_off, start_va, end_va, label):
    print(f"=== {label} 0x{start_va:X}..0x{end_va:X} ===")
    off0 = va_to_off(start_va)
    off1 = va_to_off(end_va)
    if off0 is None or off1 is None:
        print("  UNMAPPED")
        return
    raw = data[off0:off1]
    for i in range(0, len(raw), 16):
        chunk = raw[i:i + 16]
        hx = " ".join(f"{b:02x}" for b in chunk)
        print(f"0x{start_va + i:09x} | {hx:<47} | {safe(chunk)}")


def find_ascii(data, needle: bytes) -> list[int]:
    offs, start = [], 0
    while True:
        i = data.find(needle, start)
        if i < 0:
            break
        offs.append(i)
        start = i + 1
    return offs


def lea_xrefs_to_range(data, image_base, secs, lo_va, hi_va):
    """Scan .text for LEA r64, [rip+disp32] pointing into [lo_va, hi_va)."""
    hits = []
    for name, va, vsz, raw, rsz in secs:
        if b".text" not in name and name not in (b"", b".code"):
            # still scan first exec-looking section by size
            pass
        if rsz < 16:
            continue
        # only scan likely code sections by name
        if name not in (b".text", b".text$mn", b".code") and not name.startswith(b".text"):
            continue
        blob = data[raw:raw + rsz]
        sec_va = image_base + va
        for i in range(len(blob) - 7):
            # LEA r64, [rip+disp32] : 48 8d 05/0d/15/1d/25/2d/35/3d  OR 4c 8d ...
            if blob[i] not in (0x48, 0x4C):
                continue
            if blob[i + 1] != 0x8D:
                continue
            modrm = blob[i + 2]
            if (modrm & 0xC7) != 0x05:  # mod=00, rm=101 rip-relative
                continue
            disp = struct.unpack_from("<i", blob, i + 3)[0]
            rip = sec_va + i + 7
            tgt = (rip + disp) & 0xFFFFFFFFFFFFFFFF
            if lo_va <= tgt < hi_va:
                hits.append((sec_va + i, tgt, blob[i:i + 7].hex()))
    return hits


def main():
    print("########## sscronet MSBridge string table dump ##########")
    data, base, secs = load_pe(SSCRONET)
    m = make_mapper(base, secs)
    dump(data, base, m, 0x180793F80, 0x180794380, "sscronet MSBridge strings")

    # also nearby metaSec / component path strings
    dump(data, base, m, 0x1807ABDE0, 0x1807ABE80, "sscronet x-metasec-redirect")
    dump(data, base, m, 0x1807B1BE0, 0x1807B1C80, "sscronet x-metasec-bypass-mssdk")

    print("\n########## sscronet LEA xrefs -> string table 0x180794000..0x180794400 ##########")
    hits = lea_xrefs_to_range(data, base, secs, 0x180794000, 0x180794400)
    print(f"  count={len(hits)}")
    for va, tgt, hx in hits[:80]:
        print(f"  LEA @ 0x{va:X} -> 0x{tgt:X}  bytes={hx}")

    print("\n########## sscronet: extra API strings ##########")
    for pat in (b"MSFrame", b"metasecov", b"metasecml", b"LoadLibrary",
                b"MSBridgeML", b"MSBridgeOV", b"Init failed", b"MetaSec"):
        offs = find_ascii(data, pat)
        print(f"  {pat!r} -> {len(offs)} hits")
        for o in offs[:8]:
            ctx = data[max(0, o - 32):o + 64]
            print(f"    off=0x{o:x} va=0x{base + o:x} ctx={safe(ctx)!r}")

    print("\n########## main.dll: MetaSec / MSFrame string dumps ##########")
    data2, base2, secs2 = load_pe(MAINDLL)
    m2 = make_mapper(base2, secs2)
    for pat in (b"MSBridgeML", b"MSBridgeOV", b"MSFrameSign", b"metasecml.dll",
                b"MetaSec MSBridgeML init failed", b"browser_metasec",
                b"ron_api_metasec"):
        offs = find_ascii(data2, pat)
        print(f"\n  pattern {pat!r} -> {len(offs)} hits")
        for o in offs[:6]:
            va = base2 + o
            ctx = data2[max(0, o - 48):o + 96]
            print(f"    off=0x{o:x} va=0x{va:x} ctx={safe(ctx)!r}")
            # dump aligned window
            w0 = (o - 48) & ~0xF
            dump(data2, base2, m2, base2 + w0, base2 + w0 + 160, f"main.dll @0x{va:X}")

    print("\nDONE step18")


if __name__ == "__main__":
    main()
