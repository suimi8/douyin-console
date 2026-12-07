import os
import sys, re
sys.stdout.reconfigure(encoding='utf-8')
t = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), r"tools\out\enums.txt"), encoding='utf-8').read()
blocks = [b for b in t.split("#" * 118) if b.strip()]
for b in blocks:
    h = b.strip().split("\n")[0]
    if any(k in h for k in ("RESOURCE_TYPE_VAL", "IM_RESOURCE_TYPE_VAL", "ORIGIN_ENUM", "REQ_SRC_VAL")):
        print("=" * 118)
        print(b.strip()[:2000])
        print()