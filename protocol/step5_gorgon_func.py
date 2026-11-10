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
def read_va(va, n):
    off = va_to_off(va)
    if off is None or off<0 or off>=len(data): return None
    return data[off:off+n]
def read_cstr(va, maxlen=200):
    off = va_to_off(va)
    if off is None: return None
    end = data.find(b'\x00', off, off+maxlen)
    if end<0: end=off+maxlen
    try: return data[off:end].decode('ascii', errors='replace')
    except: return None

# 1) Find function containing gorgon string construction at 0x1805584ab
# Scan backwards for int3 padding boundary
print("=== gorgon construction function ===")
va_start = 0x180558000
chunk = read_va(va_start, 0x558500-0x180558000+0x200)
# Actually let's find the function start by looking for int3 runs before 0x1805584ab
search_va = 0x180557000
search_off = va_to_off(search_va)
search_len = 0x1805584ab - search_va + 0x100
region = data[search_off:search_off+search_len]
# find last run of cc >= 8 bytes before the gorgon construction
gorgon_off_in_region = 0x1805584ab - search_va
func_start = None
i = gorgon_off_in_region
while i > 0:
    if region[i] == 0xCC:
        # count run
        j = i
        while j > 0 and region[j] == 0xCC:
            j -= 1
        run_len = i - j
        if run_len >= 8:
            func_start = search_va + j + 1
            break
        i = j
    else:
        i -= 1
if func_start:
    print(f"Function start (after int3): {hex(func_start)}")
    # dump from func_start
    dump = read_va(func_start, min(0x400, 0x180558560-func_start))
    for k in range(0, len(dump), 16):
        addr = func_start + k
        hexs = ' '.join(f'{b:02x}' for b in dump[k:k+16])
        # try to decode stack string moves
        print(f"  {addr:08x}  {hexs}")
else:
    print("No clear function start found before 0x1805584ab")

# 2) Dump do_sign_set implementation at 0x180030870
print("\n=== do_sign_set @ 0x180030870 ===")
va = 0x180030870
dump = read_va(va, 0x80)
for k in range(0, len(dump), 16):
    addr = va+k
    hexs = ' '.join(f'{b:02x}' for b in dump[k:k+16])
    print(f"  {addr:08x}  {hexs}")

# 3) Dump do_sign_get at 0x1800309f0
print("\n=== do_sign_get @ 0x1800309f0 ===")
va = 0x1800309f0
dump = read_va(va, 0x80)
for k in range(0, len(dump), 16):
    addr = va+k
    hexs = ' '.join(f'{b:02x}' for b in dump[k:k+16])
    print(f"  {addr:08x}  {hexs}")

# 4) Dump algorithm_prefer_set @ 0x180030860
print("\n=== algorithm_prefer_set @ 0x180030860 ===")
va = 0x180030860
dump = read_va(va, 0x40)
for k in range(0, len(dump), 16):
    addr = va+k
    hexs = ' '.join(f'{b:02x}' for b in dump[k:k+16])
    print(f"  {addr:08x}  {hexs}")

# 5) Dump algorithm_prefer_get @ 0x1800309e0
print("\n=== algorithm_prefer_get @ 0x1800309e0 ===")
va = 0x1800309e0
dump = read_va(va, 0x40)
for k in range(0, len(dump), 16):
    addr = va+k
    hexs = ' '.join(f'{b:02x}' for b in dump[k:k+16])
    print(f"  {addr:08x}  {hexs}")

# 6) Search for "0404b0d3" as ASCII hex string
print("\n=== search for 0404b0d3 as ascii ===")
for pat in [b'0404b0d3', b'0404B0D3', b'\x04\x04\xb0\xd3', b'\xd3\xb0\x04\x04']:
    idx = data.find(pat)
    locs=[]
    while idx>=0:
        va=off_to_va(idx)
        locs.append((hex(idx),hex(va) if va else None))
        idx=data.find(pat, idx+1)
        if len(locs)>5: break
    if locs:
        print(f"  {pat!r}: {locs}")

# 7) Find references to lowercase hex table at 0x1807978a4
print("\n=== LEA xrefs to hex table lowercase 0x1807978a4 ===")
tdata_off = va_to_off(img + 0x1000)  # .text
text_sec = None
for s in pe.sections:
    if s.Name.rstrip(b'\x00')==b'.text':
        text_sec=s; break
t_va = img + text_sec.VirtualAddress
t_off = text_sec.PointerToRawData
t_size = text_sec.Misc_VirtualSize
td = data[t_off:t_off+t_size]

def find_lea(target_va):
    refs=[]
    for i in range(len(td)-7):
        b0=td[i]
        if b0 in (0x48,0x4c,0x49,0x4d) and td[i+1]==0x8d:
            modrm=td[i+2]
            if (modrm&0xC7)==0x05:
                disp=struct.unpack_from('<i',td,i+3)[0]
                if t_va+i+7+disp==target_va:
                    refs.append(t_va+i)
        elif b0==0x8d:
            modrm=td[i+1]
            if (modrm&0xC7)==0x05:
                disp=struct.unpack_from('<i',td,i+2)[0]
                if t_va+i+6+disp==target_va:
                    refs.append(t_va+i)
    return refs

for name, target in [
    ('hex lower 0x1807978a4', 0x1807978a4),
    ('hex upper 0x180797870', 0x180797870),
    ('hex upper2 0x180797894', 0x180797894),
    ('MD5 T[0] region 0x180428c57', 0x180428c57),
    ('SHA256 K 0x180423680', 0x180423680),
    ('SHA256 H0 code 0x18029da54', 0x18029da54),
    ('gorgon str 0x1807fd0e1', 0x1807fd0e1),
    ('khronos str 0x1807fd0d7', 0x1807fd0d7),
    ('argus str 0x1807fd0fb', 0x1807fd0fb),
    ('device_id 0x18079430a', 0x18079430a),
    ('device_id2 0x180794a61', 0x180794a61),
]:
    refs = find_lea(target)
    if refs:
        print(f"  {name}: {[hex(r) for r in refs]}")

# 8) Dump the SHA-256 H0 immediate context at 0x18029da54
print("\n=== SHA-256 H0 immediate context 0x18029da54 ===")
va=0x18029da40
dump=read_va(va,0x80)
for k in range(0,len(dump),16):
    addr=va+k
    hexs=' '.join(f'{b:02x}' for b in dump[k:k+16])
    print(f"  {addr:08x}  {hexs}")

# 9) Look for "X-TT-LOGID", "bdturing", "msToken", "passport" near signing
for kw in [b'msToken', b'mstoken', b'X-Ms-Token', b'bdturing', b'passport', b'starling', b'TTGuard', b'TTData']:
    idx=data.find(kw)
    locs=[]
    while idx>=0:
        va=off_to_va(idx)
        locs.append((hex(idx),hex(va) if va else None))
        idx=data.find(kw,idx+1)
        if len(locs)>3: break
    if locs:
        print(f"  '{kw.decode()}' at: {locs}")

print("\nDONE")
