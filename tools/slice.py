import sys, re
sys.stdout.reconfigure(encoding='utf-8')
t = open(r'D:\Downloads\抖音逆向\tools\out\enums.txt', encoding='utf-8').read()
blocks = [b for b in t.split("#" * 118) if b.strip()]
for b in blocks:
    h = b.strip().split("\n")[0]
    if any(k in h for k in ("RESOURCE_TYPE_VAL", "IM_RESOURCE_TYPE_VAL", "ORIGIN_ENUM", "REQ_SRC_VAL")):
        print("=" * 118)
        print(b.strip()[:2000])
        print()