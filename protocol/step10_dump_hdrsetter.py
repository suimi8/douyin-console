# -*- coding: utf-8 -*-
# step10: dump function containing the 7 header-name LEAs (x-ss-dp..x-argus)
import pefile, struct, sys
sys.stdout.reconfigure(encoding='utf-8', errors='replace')

DLL = r'E:\douyin\8.7.0\sscronet.dll'
pe = pefile.PE(DLL, fast_load=True)
base = pe.OPTIONAL_HEADER.ImageBase
text = next(s for s in pe.sections if s.Name.rstrip(b'\x00') == b'.text')
raw = open(DLL, 'rb').read()
text_off, text_va, text_sz = text.PointerToRawData, text.VirtualAddress, text.SizeOfRawData
scan = raw[text_off:text_off+text_sz]

# walk back from 0x180558300 to find function prologue (sub rsp / push rbp / endbr64 / cc padding)
target_va = 0x180558300
off0 = target_va - base - text_va
# scan backwards for a sequence of 0xcc padding followed by real code, or standard prologue
func_start = None
for i in range(off0, max(0, off0 - 0x2000), -1):
    # look for `cc cc ... <prologue>` : find 8+ consecutive cc then a push/sub
    if scan[i] == 0xcc and scan[i+1] == 0xcc and scan[i+2] in (0x55, 0x53, 0x41, 0x48, 0xf3):
        # verify next real insn looks like prologue
        j = i
        while j < len(scan) and scan[j] == 0xcc:
            j += 1
        if j < len(scan) and scan[j] in (0x55, 0x53, 0x41, 0x48, 0xf3):
            func_start = base + text_va + j
            break

if func_start is None:
    # fallback: scan back to nearest 16-aligned gap of cc
    func_start = 0x180558200  # conservative

print('func_start guess: 0x%x' % func_start)
span = 0x400
soff = func_start - base - text_va
chunk = scan[soff:soff+span]

print('=== dump function @ 0x%x (span 0x%x) ===' % (func_start, span))
for i in range(0, len(chunk), 16):
    row = chunk[i:i+16]
    print('  %016x  %s' % (func_start + i, ' '.join('%02x' % b for b in row)))

# find LEAs and CALLs in this span
print()
print('=== LEAs ===')
for i in range(len(chunk) - 7):
    b0, b1 = chunk[i], chunk[i+1]
    if b0 in (0x48, 0x4c) and b1 == 0x8d and chunk[i+2] in (0x05, 0x0d, 0x15, 0x1d, 0x25, 0x2d, 0x35, 0x3d):
        disp = struct.unpack_from('<i', chunk, i+3)[0]
        iva = func_start + i
        tgt = iva + 7 + disp
        # try read string at tgt
        rva = tgt - base
        s = ''
        for sec in pe.sections:
            if sec.VirtualAddress <= rva < sec.VirtualAddress + sec.Misc_VirtualSize:
                raw_off = sec.PointerToRawData + (rva - sec.VirtualAddress)
                ba = raw[raw_off:raw_off+64]
                z = ba.find(b'\x00')
                if 0 < z <= 60:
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
        iva = func_start + i
        tgt = iva + 5 + disp
        if 0x180000000 <= tgt <= 0x181000000:
            print('  CALL @ 0x%x -> 0x%x' % (iva, tgt))

print()
print('DONE step10')
