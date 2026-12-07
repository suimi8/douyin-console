import os
import json, sys, collections
sys.stdout.reconfigure(encoding='utf-8')

d = json.load(open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), r"tools\out\endpoints.json"), encoding="utf-8"))
web = {k: v for k, v in d.items() if k.startswith("/aweme/v1/web")}
web2 = {k: v for k, v in d.items() if k.startswith("/aweme/v2/web")}
other = {k: v for k, v in d.items() if not k.startswith("/aweme/v1/web") and not k.startswith("/aweme/v2/web")}

lines = []
lines.append(f"/aweme/v1/web/*  distinct = {len(web)}")
lines.append(f"/aweme/v2/web/*  distinct = {len(web2)}")
lines.append(f"other /aweme/vN/* distinct = {len(other)}")
lines.append(f"TOTAL distinct /aweme/vN/ = {len(d)}")
lines.append("")
lines.append("=== /aweme/v1/web/ (complete, deduped, sorted) ===")
for k in sorted(web, key=lambda x: (x.count('/'), x)):
    lines.append(f"{web[k]['count']:>4}x  {k}")
lines.append("")
lines.append("=== /aweme/v2/web/ ===")
for k in sorted(web2):
    lines.append(f"{web2[k]['count']:>4}x  {k}")
lines.append("")
lines.append("=== detail-adjacent (all /aweme/vN/ containing 'detail' or 'play') ===")
for k in sorted(d):
    if "detail" in k or "play" in k:
        lines.append(f"{d[k]['count']:>4}x  {k}")

open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), r"tools\out\endpoint_list.txt"), "w", encoding="utf-8").write("\n".join(lines))
print("\n".join(lines[:3]))
print()
print("detail/play subset:")
for k in sorted(d):
    if "detail" in k or "play" in k:
        print(f"{d[k]['count']:>4}x  {k}")