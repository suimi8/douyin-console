# -*- coding: utf-8 -*-
# step11: find callers of header-list builder 0x180557ae2 / 0x180557af0
import pefile, struct, sys
sys.stdout.reconfigure(encoding='utf-8', errors='replace')

DLL = r'E:\douyin\8.7.0\sscronet.dll'
pe = pefile.PE(DLL, fast_load=True)
base = pe.OPTIONAL_HEADER.ImageBase
text = next(s for s in pe.sections if s.Name.rstrip(b'\x00') == b'.text')
raw = open(DLL, 'rb').read()
scan = raw[text.PointerToRawData:text.PointerToRawData+text.SizeOfRawData]
text_va = text.VirtualAddress

# candidates for function entry
entries = {0x180557ae2, 0x180557af0, 0x180558300, 0x18055855a}

print('=== find CALL rel32 targeting header-builder region 0x180557ae0..0x180558600 ===')
callers = []
for i in range(len(scan) - 5):
    if scan[i] == 0xe8:
        disp = struct.unpack_from('<i', scan, i+1)[0]
        iva = base + text_va + i
        tgt = iva + 5 + disp
        if 0x180557ae0 <= tgt <= 0x180558600:
            callers.append((iva, tgt))
            print('  CALL @ 0x%x -> 0x%x' % (iva, tgt))

print()
print('=== find LEA that load function ptr (lea rax/rcx/rdx/r8, [rip+disp] -> 0x180557ae2) ===')
for i in range(len(scan) - 7):
    b0, b1 = scan[i], scan[i+1]
    if b0 in (0x48, 0x4c) and b1 == 0x8d and scan[i+2] in (0x05, 0x0d, 0x15, 0x1d, 0x25, 0x2d, 0x35, 0x3d):
        disp = struct.unpack_from('<i', scan, i+3)[0]
        iva = base + text_va + i
        tgt = iva + 7 + disp
        if tgt in entries or (0x180557ae0 <= tgt <= 0x180558600):
            print('  LEA @ 0x%x -> 0x%x' % (iva, tgt))

print()
print('DONE step11')
