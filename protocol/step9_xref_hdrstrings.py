# -*- coding: utf-8 -*-
# step9: xref to header-name strings -> locate real signer
import pefile, struct, sys
sys.stdout.reconfigure(encoding='utf-8', errors='replace')

DLL = r'E:\douyin\8.7.0\sscronet.dll'
pe = pefile.PE(DLL, fast_load=True)
base = pe.OPTIONAL_HEADER.ImageBase
text = None
for s in pe.sections:
    if s.Name.rstrip(b'\x00') == b'.text':
        text = s
        break
raw = open(DLL, 'rb').read()
text_off = text.PointerToRawData
text_va  = text.VirtualAddress
text_sz  = text.SizeOfRawData
text_raw = raw[text_off:text_off+text_sz]
# .rdata
rdata = None
for s in pe.sections:
    if s.Name.rstrip(b'\x00') == b'.rdata':
        rdata = s
        break
rd_raw = raw[rdata.PointerToRawData:rdata.PointerToRawData+rdata.SizeOfRawData]
rd_va  = rdata.VirtualAddress
rd_sz  = rdata.SizeOfRawData

# header-name string VAs (from step2)
targets = {
    0x1807fd094: 'x-ss-dp',
    0x1807fd09c: 'x-tt-bypass-dp',
    0x1807fd0d5: 'x-khronos',
    0x1807fd0df: 'x-gorgon',
    0x1807fd0e8: 'x-ladon',
    0x1807fd0f0: 'x-tython',
    0x1807fd0f9: 'x-argus',
}

def va2raw(va):
    rva = va - base
    for s in pe.sections:
        if s.VirtualAddress <= rva < s.VirtualAddress + s.Misc_VirtualSize:
            return s.PointerToRawData + (rva - s.VirtualAddress)
    return None

# scan .text for RIP-relative LEA (48 8d xx disp32) referencing each target
# also any 4c 8d (lea r8-r15) or 48 8d
print('=== LEA xrefs to header-name strings ===')
xref_hits = []
scan = text_raw
for i in range(len(scan) - 7):
    b0, b1 = scan[i], scan[i+1]
    # REX.W + LEA r64, [rip+disp32]  = 48 8d 05/0d/15/1d/25/2d/35/3d
    # REX.B + LEA r8-15              = 4c 8d 05/0d/15/1d/25/2d/35/3d
    if b0 in (0x48, 0x4c) and b1 == 0x8d and scan[i+2] in (0x05, 0x0d, 0x15, 0x1d, 0x25, 0x2d, 0x35, 0x3d):
        disp = struct.unpack_from('<i', scan, i+3)[0]
        instr_va = base + text_va + i
        rip = instr_va + 7
        tgt = rip + disp
        if tgt in targets:
            xref_hits.append((instr_va, tgt, targets[tgt]))
            print('  LEA @ 0x%x -> 0x%x  (%s)' % (instr_va, tgt, targets[tgt]))

# also scan .rdata itself for pointer refs (function ptr tables) - dword/qword
print()
print('=== absolute qword pointer refs in .rdata ===')
for i in range(0, len(rd_raw) - 7, 8):
    q = struct.unpack_from('<Q', rd_raw, i)[0]
    if q in targets:
        va = base + rd_va + i
        print('  ptr @ 0x%x -> 0x%x (%s)' % (va, q, targets[q]))

print()
print('DONE step9 xrefs, total LEA hits:', len(xref_hits))
