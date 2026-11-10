import pefile, struct

DLL = r"E:\douyin\8.7.0\sscronet.dll"
pe = pefile.PE(DLL)
img = pe.OPTIONAL_HEADER.ImageBase
with open(DLL,'rb') as f:
    data = f.read()

def va_to_off(va):
    return pe.get_offset_from_rva(va - img)
def off_to_va(off):
    try: return img + pe.get_rva_from_offset(off)
    except: return None

# Get .text
text = None
for s in pe.sections:
    if s.Name.rstrip(b'\x00') == b'.text':
        text = s; break
t_va = img + text.VirtualAddress
t_off = text.PointerToRawData
t_size = text.Misc_VirtualSize
tdata = data[t_off:t_off+t_size]

# Find LEA xrefs (RIP-relative) to a given VA
def find_lea_xrefs(target_va, tdata, t_va):
    xrefs = []
    for i in range(len(tdata)-7):
        b0 = tdata[i]
        # REX prefix
        if b0 in (0x48,0x4c,0x49,0x4d,0x4a,0x4b):
            if tdata[i+1] == 0x8d:  # lea
                modrm = tdata[i+2]
                if (modrm & 0xC7) == 0x05:  # RIP-relative
                    disp = struct.unpack_from('<i', tdata, i+3)[0]
                    instr_end = t_va + i + 7
                    if instr_end + disp == target_va:
                        xrefs.append(t_va+i)
            # lea with 0x8d also has 8d without rex for 32-bit lea
        elif b0 == 0x8d:  # lea without rex
            modrm = tdata[i+1]
            if (modrm & 0xC7) == 0x05:
                disp = struct.unpack_from('<i', tdata, i+2)[0]
                instr_end = t_va + i + 6
                if instr_end + disp == target_va:
                    xrefs.append(t_va+i)
    return xrefs

# Also find any disp32 references (including mov with rip-rel)
def find_rip_refs(target_va, tdata, t_va):
    refs = []
    for i in range(len(tdata)-7):
        # look for instruction with modrm RIP-rel pattern
        # generic: check every offset for disp32 that resolves correctly assuming 7-byte instr (REX+op+modrm+disp32)
        # We'll check common patterns: 48 8b, 48 8d, 48 89, 4c 8d, 0f b6, etc
        # Simpler: for each i, try interpreting tdata[i+3:i+7] as disp32 if the byte before is modrm with rip-rel
        # Actually scan for REX+op+modrm where modrm&0xC7==0x05
        pass
    # Do comprehensive: for each possible instr_start, check
    for i in range(len(tdata)-7):
        b0 = tdata[i]
        if b0 in (0x48,0x4c,0x49,0x4d,0x4a,0x4b):
            # could be REX.W or REX with op
            # check if next is an opcode that takes modrm
            # common opcodes: 0x8b (mov), 0x89 (mov), 0x8d (lea), 0x8b, 0x01 (add), 0x29 (sub), 0x31 (xor), 0x39 (cmp)
            op = tdata[i+1]
            if op in (0x8b,0x89,0x8d,0x01,0x29,0x31,0x39,0x87,0x03,0x0b,0x23,0x2b,0x33,0x3b,0x85,0x87,0x63,0x85):
                modrm = tdata[i+2]
                if (modrm & 0xC7) == 0x05:
                    disp = struct.unpack_from('<i', tdata, i+3)[0]
                    instr_end = t_va + i + 7
                    if instr_end + disp == target_va:
                        refs.append(t_va+i)
    return refs

# MD5 init A at 0x1807b7e80
print("=== xrefs to MD5 init A (0x1807b7e80) ===")
refs = find_lea_xrefs(0x1807b7e80, tdata, t_va)
print(f"LEA: {[hex(r) for r in refs]}")
refs2 = find_rip_refs(0x1807b7e80, tdata, t_va)
print(f"Other RIP: {[hex(r) for r in refs2]}")

# TEA_DELTA at 0x18004c428
print("\n=== xrefs to TEA_DELTA (0x18004c428) ===")
refs = find_lea_xrefs(0x18004c428, tdata, t_va)
print(f"LEA: {[hex(r) for r in refs]}")
refs2 = find_rip_refs(0x18004c428, tdata, t_va)
print(f"Other RIP: {[hex(r) for r in refs2]}")

# TEA_DELTA64 at 0x18004c424
print("\n=== xrefs to TEA_DELTA64 (0x18004c424) ===")
refs = find_lea_xrefs(0x18004c424, tdata, t_va)
print(f"LEA: {[hex(r) for r in refs]}")

# K_tail SHA at 0x1802ba524
print("\n=== xrefs to SHA1 K_tail (0x1802ba524) ===")
refs = find_lea_xrefs(0x1802ba524, tdata, t_va)
print(f"LEA: {[hex(r) for r in refs]}")

# Dump hex around MD5 init constants to see structure
print("\n=== hex around MD5 init A (0x1807b7e80) ===")
off = va_to_off(0x1807b7e80)
chunk = data[off-0x40:off+0x80]
for k in range(0, len(chunk), 16):
    addr = 0x1807b7e80 - 0x40 + k
    hexs = ' '.join(f'{b:02x}' for b in chunk[k:k+16])
    asc = ''.join(chr(b) if 32<=b<127 else '.' for b in chunk[k:k+16])
    print(f"  {addr:08x}  {hexs}  {asc}")

# Dump hex around TEA delta
print("\n=== hex around TEA delta (0x18004c424) ===")
off = va_to_off(0x18004c424)
chunk = data[off-0x20:off+0x40]
for k in range(0, len(chunk), 16):
    addr = 0x18004c424 - 0x20 + k
    hexs = ' '.join(f'{b:02x}' for b in chunk[k:k+16])
    asc = ''.join(chr(b) if 32<=b<127 else '.' for b in chunk[k:k+16])
    print(f"  {addr:08x}  {hexs}  {asc}")

# Dump callers of do_sign_set
for caller in [0x180390720, 0x18061d479]:
    print(f"\n=== dump around do_sign_set caller {hex(caller)} ===")
    off = va_to_off(caller)
    chunk = data[off-0x40:off+0x80]
    for k in range(0, len(chunk), 16):
        addr = caller - 0x40 + k
        hexs = ' '.join(f'{b:02x}' for b in chunk[k:k+16])
        print(f"  {addr:08x}  {hexs}")

# Find MD5 function: look for typical MD5 structure - init constants referenced
# The MD5 init is at 0x1807b7e80. Let's see what's around it and find the function that loads them.
# The MD5 function likely does: mov [ctx], 0x67452301 etc. So it might not reference the const array.
# Instead search for immediate 0x67452301 in code (mov r32, imm32)
print("\n=== searching for mov r32, 0x67452301 imm32 in code ===")
target_imm = struct.pack('<I', 0x67452301)
pos = 0
found = []
while True:
    idx = tdata.find(target_imm, pos)
    if idx < 0: break
    found.append(t_va+idx)
    pos = idx+1
print(f"Found {len(found)} at {[hex(x) for x in found]}")

# Also check TEA delta immediate usage
print("\n=== searching for TEA delta 0x9e3779b9 as immediate in code ===")
target_imm = struct.pack('<I', 0x9e3779b9)
pos = 0
found = []
while True:
    idx = tdata.find(target_imm, pos)
    if idx < 0: break
    found.append(t_va+idx)
    pos = idx+1
print(f"Found {len(found)} at {[hex(x) for x in found]}")

print("\nDONE")
