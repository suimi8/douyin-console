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
    try: return data[off:end].decode('utf-8', errors='replace')
    except: return None

# 1) Resolve string args to do_sign_set callers
# Caller 0x180390720: lea rdx, [rip+0xe0] ; instr at 0x180390717, len 7, next=0x18039071e, target=0x18039071e+0xe0=0x1803907fe
# Caller 0x18061d479: lea rdx, [rip+0x27] ; instr at 0x18061d46f, len 7, next=0x18061d476, target=0x18061d476+0x27=0x18061d49d
print("=== do_sign_set string args ===")
for instr_va, lea_next, disp in [
    (0x180390717, 0x18039071e, 0xe0),
    (0x18061d46f, 0x18061d476, 0x27),
]:
    target = lea_next + disp
    s = read_cstr(target)
    if s is not None:
        s = s.encode('ascii', errors='replace').decode('ascii')
    print(f"  instr@{hex(instr_va)} -> str@{hex(target)}: {repr(s)}")

# 2) Find MD5 T-table: first value T[1]=0xd76aa478
md5_t1 = struct.pack('<I', 0xd76aa478)
pos = 0
md5_t_locs = []
while True:
    idx = data.find(md5_t1, pos)
    if idx<0: break
    va = off_to_va(idx)
    md5_t_locs.append((idx,va))
    pos=idx+1
print(f"\n=== MD5 T[1]=0xd76aa478 locations: {[(hex(i),hex(v) if v else None) for i,v in md5_t_locs]} ===")

# If found, dump the T-table (64 x 4 = 256 bytes)
if md5_t_locs:
    off0 = md5_t_locs[0][0]
    print("MD5 T-table (first 16):")
    for k in range(0, 64, 4):
        vals = struct.unpack_from('<4I', data, off0+k*4)
        print(f"  T[{k}..{k+3}]: {['%08x'%v for v in vals]}")

# 3) Find SHA-256 K-table: first value K[0]=0x428a2f98
sha256_k0 = struct.pack('<I', 0x428a2f98)
pos=0
sha_k_locs=[]
while True:
    idx=data.find(sha256_k0,pos)
    if idx<0: break
    va=off_to_va(idx)
    sha_k_locs.append((idx,va))
    pos=idx+1
print(f"\n=== SHA-256 K[0]=0x428a2f98 locations: {[(hex(i),hex(v) if v else None) for i,v in sha_k_locs]} ===")

# 4) Find XXTEA/TEA code: the mov rax, 0x9e3779b97f4a7c15 at 0x18004c424
# Dump surrounding function
print("\n=== TEA/XXTEA region function @ 0x18004c400 area ===")
va = 0x18004c3c0
chunk = read_va(va, 0xC0)
if chunk:
    for k in range(0,len(chunk),16):
        addr=va+k
        hexs=' '.join(f'{b:02x}' for b in chunk[k:k+16])
        print(f"  {addr:08x}  {hexs}")

# Find function start: look back for int3 padding
print("\n=== TEA func2 @ 0x18004eeaf area ===")
va = 0x18004ee80
chunk = read_va(va, 0x80)
if chunk:
    for k in range(0,len(chunk),16):
        addr=va+k
        hexs=' '.join(f'{b:02x}' for b in chunk[k:k+16])
        print(f"  {addr:08x}  {hexs}")

# 5) Search for SHA-256 init constants as immediates (mov r32, 0x6a09e667)
print("\n=== SHA-256 H0 immediate 0x6a09e667 in code ===")
imm = struct.pack('<I', 0x6a09e667)
pos=0
while True:
    idx=data.find(imm,pos)
    if idx<0: break
    va=off_to_va(idx)
    print(f"  off {hex(idx)} VA {hex(va) if va else None}")
    pos=idx+1

# 6) Look for hex-encoding helper: typically a loop that does "0123456789abcdef" table
hex_tab = b'0123456789abcdef'
idx = data.find(hex_tab)
while idx>=0:
    va=off_to_va(idx)
    print(f"\n  hex table '0123456789abcdef' at off {hex(idx)} VA {hex(va) if va else None}")
    idx=data.find(hex_tab, idx+1)

# Also uppercase
hex_tab2 = b'0123456789ABCDEF'
idx = data.find(hex_tab2)
while idx>=0:
    va=off_to_va(idx)
    print(f"  hex table '0123456789ABCDEF' at off {hex(idx)} VA {hex(va) if va else None}")
    idx=data.find(hex_tab2, idx+1)

# 7) Search for interesting strings near signing: "device_id", "did", "iid", "odin", "web_id"
for kw in [b'device_id', b'web_id', b'install_id', b'odin', b'X-Gorgon', b'gorgon', b'Gorgon', b'argus', b'Argus', b'khronos', b'ladon', b'tython']:
    idx = data.find(kw)
    locs=[]
    while idx>=0:
        va=off_to_va(idx)
        locs.append((idx,va))
        idx=data.find(kw, idx+1)
        if len(locs)>5: break
    if locs:
        print(f"\n  '{kw.decode()}' at: {[(hex(i),hex(v) if v else None) for i,v in locs]}")

# 8) Find Cronet_ClientOpaqueData_do_sign_get export
exports_of_interest = ['Cronet_ClientOpaqueData_do_sign_get','Cronet_ClientOpaqueData_do_sign_set',
                       'Cronet_ClientOpaqueData_algorithm_prefer_get','Cronet_ClientOpaqueData_algorithm_prefer_set']
for exp in pe.DIRECTORY_ENTRY_EXPORT.symbols:
    if exp.name and exp.name.decode() in exports_of_interest:
        print(f"\n  Export {exp.name.decode()} RVA {hex(exp.address)} VA {hex(img+exp.address)}")

print("\nDONE")
