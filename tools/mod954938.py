import os, re, sys

P = os.path.expanduser(r"~\AppData\Roaming\douyin\Cache\Cache_Data\f_00625e")
data = open(P, "rb").read()

# find module 954938 definition: "954938:function("
for m in re.finditer(rb"954938:function\(", data):
    s = m.start()
    e = min(len(data), s + 3000)
    chunk = data[s:e].decode("utf-8", "replace")
    print("=" * 118)
    print(f"module 954938 @ off={s} (0x{s:x})")
    print("=" * 118)
    print(chunk[:2600])
    print()
    break

# Also search for COMMON_SEARCH_PARAMS object literal in this file
print("#" * 118)
print("COMMON_SEARCH_PARAMS occurrences in f_00625e")
print("#" * 118)
for m in re.finditer(rb"COMMON_SEARCH_PARAMS", data):
    s = max(0, m.start() - 700); e = min(len(data), m.end() + 900)
    print(f"--- off={m.start()} (0x{m.start():x}) ---")
    print(data[s:e].decode("utf-8", "replace"))
    print()