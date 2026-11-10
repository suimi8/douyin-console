# -*- coding: utf-8 -*-
# step10b: dump tail of header-builder (0x180557ee0 .. 0x180558600)
import pefile, struct, sys
sys.stdout.reconfigure(encoding='utf-8', errors='replace')

DLL = r'E:\douyin\8.7.0\sscronet.dll'
pe = pefile.PE(DLL, fast_load=True)
base = pe.OPTIONAL_HEADER.ImageBase
text = next(s for s in pe.sections if s.Name.rstrip(b'\x00') == b'.text')
raw = open(DLL, 'rb').read()
scan = raw[text.PointerToRawData:text.PointerToRawData+text.SizeOfRawData]
text_va = text.VirtualAddress

start_va = 0x180557ee0
span = 0x720  # to ~0x180558600
soff = start_va - base - text_va
chunk = scan[soff:soff+span]

print('=== dump 0x%x.. (span 0x%x) ===' % (start_va, span))
for i in range(0, len(chunk), 16):
    row = chunk[i:i+16]
    print('  %016x  %s' % (start_va + i, ' '.join('%02x' % b for b in row)))

print()
print('=== LEAs ===')
for i in range(len(chunk) - 7):
    b0, b1 = chunk[i], chunk[i+1]
    if b0 in (0x48, 0x4c) and b1 == 0x8d and chunk[i+2] in (0x05, 0x0d, 0x15, 0x1d, 0x25, 0x2d, 0x35, 0x3d):
        disp = struct.unpack_from('<i', chunk, i+3)[0]
        iva = start_va + i
        tgt = iva + 7 + disp
        rva = tgt - base
        s = ''
        for sec in pe.sections:
            if sec.VirtualAddress <= rva < sec.VirtualAddress + sec.Misc_VirtualSize:
                raw_off = sec.PointerToRawData + (rva - sec.VirtualAddress)
                ba = raw[raw_off:raw_off+80]
                z = ba.find(b'\x00')
                if 0 < z <= 70:
                    try:
                        s = ba[:z].decode('ascii')
                    except Exception:
                        s = ''
                break
        print('  LEA @ 0x%x -> 0x%x  %r' % (iva, tgt, s))

print()
print('=== CALLs (rel32) ===')
for i in range(len(chunk) - 5):
    if chunk[i] == 0xe8:
        disp = struct.unpack_from('<i', chunk, i+1)[0]
        iva = start_va + i
        tgt = iva + 5 + disp
        if 0x180000000 <= tgt <= 0x181000000:
            print('  CALL @ 0x%x -> 0x%x' % (iva, tgt))

print()
print('DONE step10b')
