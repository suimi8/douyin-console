import pefile, struct, json, os

DLL = r"E:\douyin\8.7.0\sscronet.dll"
OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), r"out")

pe = pefile.PE(DLS := DLL)
img = pe.OPTIONAL_HEADER.ImageBase

def rva_to_off(rva):
    return pe.get_offset_from_rva(rva)

def va_to_off(va):
    return rva_to_off(va - img)

def off_to_va(off):
    try:
        return img + pe.get_rva_from_offset(off)
    except Exception:
        return None

# read whole file as bytes for scanning
with open(DLL, 'rb') as f:
    data = f.read()

def read_va(va, n):
    off = va_to_off(va)
    if off is None or off < 0 or off >= len(data):
        return None
    return data[off:off+n]

# Target function: header construction
TARGET = 0x180558300
toff = va_to_off(TARGET)
print(f"Target VA {hex(TARGET)} -> off {hex(toff)}")

# 1) Dump raw bytes from target backwards to find prologue
# Look back up to 0x600 bytes for function start (sub rsp / push)
back = read_va(TARGET - 0x800, 0x800)
if back:
    # find function prologues: 48 89 5c / 48 83 ec / 40 53 / 48 89 6c etc
    # We look for common MSVC prologues near end
    print("\n=== bytes before TARGET (looking for prologue) ===")
    # scan for ret/int3 gaps to find start
    # Find last sequence of int3 (cc) before target that's >= 4 bytes
    i = len(back)-1
    # find boundary: look for run of 0xCC (padding) which separates functions
    run_start = None
    for j in range(len(back)-1, -1, -1):
        if back[j] == 0xCC:
            # start of a run
            k = j
            while k >= 0 and back[k] == 0xCC:
                k -= 1
            # run length
            run_len = j - k
            if run_len >= 4:
                run_start = k+1
                break
            j = k
    if run_start is not None:
        func_va = TARGET - 0x800 + run_start
        print(f"Likely function start (after int3 padding): {hex(func_va)}")
        # dump from func_va to TARGET
        dump_va = func_va
        dump_off = va_to_off(dump_va)
        chunk = data[dump_off:dump_off+0x300]
        # print hexdump
        for k in range(0, min(len(chunk), 0x180), 16):
            addr = dump_va + k
            hexs = ' '.join(f'{b:02x}' for b in chunk[k:k+16])
            print(f"  {addr:08x}  {hexs}")
    else:
        print("No clear int3 padding boundary found; dumping raw around target")
        chunk = data[toff-0x100:toff+0x100]
        for k in range(0, len(chunk), 16):
            addr = TARGET - 0x100 + k
            hexs = ' '.join(f'{b:02x}' for b in chunk[k:k+16])
            print(f"  {addr:08x}  {hexs}")

# 2) Find CALL instructions targeting the header function / related
# Scan for E8 rel32 where rel32 points to TARGET
print("\n=== CALLs to header function (E8 -> 0x180558300) ===")
# scan whole .text
text = None
for s in pe.sections:
    if s.Name.rstrip(b'\x00') == b'.text':
        text = s
        break
t_va = img + text.VirtualAddress
t_off = text.PointerToRawData
t_size = text.Misc_VirtualSize
tdata = data[t_off:t_off+t_size]

callers = []
for i in range(len(tdata)-5):
    if tdata[i] == 0xE8:
        rel = struct.unpack_from('<i', tdata, i+1)[0]
        src_va = t_va + i
        dst_va = src_va + 5 + rel
        if dst_va == TARGET:
            callers.append(src_va)
print(f"Found {len(callers)} direct callers:")
for c in callers[:20]:
    print(f"  {hex(c)}")

# Also find calls to do_sign export at RVA 0x30870 -> VA 0x180030870
DO_SIGN_SET = img + 0x30870
print(f"\n=== CALLs to Cronet_ClientOpaqueData_do_sign_set VA {hex(DO_SIGN_SET)} ===")
ds_callers = []
for i in range(len(tdata)-5):
    if tdata[i] == 0xE8:
        rel = struct.unpack_from('<i', tdata, i+1)[0]
        src_va = t_va + i
        dst_va = src_va + 5 + rel
        if dst_va == DO_SIGN_SET:
            ds_callers.append(src_va)
print(f"Found {len(ds_callers)} callers:")
for c in ds_callers[:20]:
    print(f"  {hex(c)}")

# 3) Search for MD5 related constants/strings near signing
# MD5: look for hex encoding loops - search for references to format "%08x" string VA
# First find the VA of "%08x" and "%016llx" and "%02x"
import re
patterns = {
    'pct02x': b'%02x',
    'pct08x': b'%08x',
    'pct016llx': b'%016llx',
    'pctllx': b'%llx',
}
print("\n=== format string locations ===")
fmt_va = {}
for name, pat in patterns.items():
    pos = 0
    locs = []
    while True:
        idx = data.find(pat, pos)
        if idx < 0: break
        va = off_to_va(idx)
        if va: locs.append((idx, va))
        pos = idx+1
    print(f"{name}: {len(locs)} occurrences, first 5: {[(hex(i),hex(v)) for i,v in locs[:5]]}")
    fmt_va[name] = locs

# 4) Find xrefs to "%08x" first location
if fmt_va.get('pct08x'):
    _, pct08_va = fmt_va['pct08x'][0]
    print(f"\n=== xrefs to %08x at {hex(pct08_va)} ===")
    # scan for rel32 that resolve to pct08_va (LEA with RIP-relative: 48 8d xx rel32, or 4c 8d, or lea without REX)
    # Simpler: any instruction where a disp32 at offset+/-3 points to pct08_va
    xrefs = []
    for i in range(len(tdata)-7):
        # check for 48 8d / 4c 8d with modrm RIP-relative (mod=00, rm=101)
        if tdata[i] in (0x48, 0x4c, 0x4d, 0x49) and tdata[i+1] == 0x8d:
            # modrm at i+2
            modrm = tdata[i+2]
            if (modrm & 0xC7) == 0x05:  # RIP-relative
                disp = struct.unpack_from('<i', tdata, i+3)[0]
                instr_end = t_va + i + 7
                if instr_end + disp == pct08_va:
                    xrefs.append((t_va+i, 'lea rex'))
    print(f"LEA xrefs to %08x: {[(hex(a),b) for a,b in xrefs]}")

if fmt_va.get('pct016llx'):
    _, pct_va = fmt_va['pct016llx'][0]
    print(f"\n=== xrefs to %016llx at {hex(pct_va)} ===")
    xrefs = []
    for i in range(len(tdata)-7):
        if tdata[i] in (0x48, 0x4c, 0x4d, 0x49) and tdata[i+1] == 0x8d:
            modrm = tdata[i+2]
            if (modrm & 0xC7) == 0x05:
                disp = struct.unpack_from('<i', tdata, i+3)[0]
                instr_end = t_va + i + 7
                if instr_end + disp == pct_va:
                    xrefs.append(t_va+i)
    print(f"LEA xrefs to %016llx: {[hex(a) for a in xrefs]}")

# 5) Look for MD5 state init constants (0x67452301, 0xefcdab89, 0x98badcfe, 0x10325476)
print("\n=== MD5 init constants ===")
md5_consts = {
    0x67452301: 'A',
    0xefcdab89: 'B',
    0x98badcfe: 'C',
    0x10325476: 'D',
    0xC3D2E1F0: 'K_tail',
    0x5A827999: 'SHA1_K',
    0x6ED9EBA1: 'SHA1_K2',
    0x8F1BBCDC: 'SHA1_K3',
    0xCA62C1D6: 'SHA1_K4',
}
# Search in .rdata (constants)
rdata = None
for s in pe.sections:
    if s.Name.rstrip(b'\x00') == b'.rdata':
        rdata = s
        break
r_va = img + rdata.VirtualAddress
r_off = rdata.PointerToRawData
r_size = rdata.Misc_VirtualSize
rdata_bytes = data[r_off:r_off+r_size]

for val, name in md5_consts.items():
    le = struct.pack('<I', val)
    be = struct.pack('>I', val)
    pos = data.find(le)
    if pos >= 0:
        va = off_to_va(pos)
        print(f"  {name} ({hex(val)}) LE at off {hex(pos)} VA {hex(va) if va else None}")
    pos = data.find(be)
    if pos >= 0:
        va = off_to_va(pos)
        print(f"  {name} ({hex(val)}) BE at off {hex(pos)} VA {hex(va) if va else None}")

# 6) Search for TEA delta 0x9e3779b9, and XOR constants
print("\n=== TEA/AES constants ===")
tea_const = {
    0x9e3779b9: 'TEA_DELTA',
    0x9e3779b97f4a7c15: 'TEA_DELTA64',
    0x404b0d3: 'gorgon? (small)',
}
for val, name in tea_const.items():
    if val < 2**32:
        le = struct.pack('<I', val)
    else:
        le = struct.pack('<Q', val)
    pos = data.find(le)
    if pos >= 0:
        va = off_to_va(pos)
        print(f"  {name} LE at off {hex(pos)} VA {hex(va) if va else None}")

# 7) Search for AES S-box first bytes (0x63 0x7c 0x77 0x7b)
aes_sbox = bytes([0x63, 0x7c, 0x77, 0x7b, 0xf2, 0x6b, 0x6f, 0xc5])
pos = data.find(aes_sbox)
if pos >= 0:
    va = off_to_va(pos)
    print(f"  AES S-box at off {hex(pos)} VA {hex(va) if va else None}")
else:
    print("  AES S-box not found")

# Also search in metasecml
ML = r"E:\douyin\8.7.0\mssdk\metasecml.dll"
with open(ML,'rb') as f:
    mdata = f.read()
pe2 = pefile.PE(ML)
img2 = pe2.OPTIONAL_HEADER.ImageBase
def m_off_to_va(off):
    try: return img2 + pe2.get_rva_from_offset(off)
    except: return None
print("\n=== metasecml constants ===")
for val, name in md5_consts.items():
    le = struct.pack('<I', val)
    pos = mdata.find(le)
    if pos>=0:
        va = m_off_to_va(pos)
        print(f"  {name} LE at off {hex(pos)} VA {hex(va) if va else None}")
pos = mdata.find(bytes([0x63,0x7c,0x77,0x7b]))
if pos>=0:
    print(f"  AES S-box in metasecml at off {hex(pos)} VA {hex(m_off_to_va(pos))}")
pos = mdata.find(struct.pack('<I', 0x9e3779b9))
if pos>=0:
    print(f"  TEA_DELTA in metasecml at off {hex(pos)} VA {hex(m_off_to_va(pos))}")

print("\nDONE")
