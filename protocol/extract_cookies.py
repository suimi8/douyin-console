import os as _os
_HERE = _os.path.dirname(_os.path.abspath(__file__))
_OUT = _os.path.abspath(_os.path.join(_HERE, "..", "out"))
import json, re, os, sys

SRC = _os.path.join(_OUT, "cookie_scan.jsonl")
DST = _os.path.join(_OUT, "session_cookies.json")

COOKIE_NAMES = [
    "ttwid", "s_v_web_id", "UIFID", "UIFID_TEMP", "odin_tt", "msToken",
    "sessionid", "sessionid_ss", "sid_tt", "sid_guard", "sid_tlb_tag",
    "sid_ucp_v1", "ssid_ucp_v1", "uid_tt", "uid_tt_ss", "passport_csrf_token",
    "passport_csrf_token_default", "passport_mfa_token", "passport_assist_user",
    "bp", "fp", "fpk1", "fpk2", "tfp", "__ac_signature", "__ac_nonce",
    "__security_server_data_status", "d_ticket", "webid", "iid",
    "msToken", "X-Bogus", "a_bogus", "web_sign_token", "n_mh",
    "passport_auth_mix_state", "passport_last_login_platform",
    "LOGIN_STATUS", "LOGIN_TYPE", "is_staff_user", "e2e_st",
]

found = {}
lines = 0
raw_lines = []
with open(SRC, encoding="utf-8") as f:
    for line in f:
        lines += 1
        try:
            rec = json.loads(line)
        except Exception:
            continue
        if rec.get("kind") != "cookie":
            continue
        s = rec.get("s", "")
        raw_lines.append(s)
        # 形如 "@123 name=value" 的行
        for m in re.finditer(r"^@(\d+) (.+)$", s, re.M):
            frag = m.group(2)
            # 整块 cookie header
            if "ttwid=" in frag and ";" in frag:
                for part in frag.split(";"):
                    if "=" in part:
                        k, v = part.strip().split("=", 1)
                        if k.strip():
                            found.setdefault(k.strip(), set()).add(v.strip())
            # 单独的 name=value
            for name in COOKIE_NAMES:
                if re.search(r"(?:^|[\s;,])" + re.escape(name) + r"=", frag):
                    mm = re.search(re.escape(name) + r"=([^\s;,&\"']+)", frag)
                    if mm and len(mm.group(1)) >= 4:
                        found.setdefault(name, set()).add(mm.group(1))

print("scanned lines=%d, cookie hits=%d" % (lines, len(raw_lines)))

out = {}
for k, vs in sorted(found.items()):
    vals = sorted(vs, key=len, reverse=True)
    out[k] = vals
    print("  %-32s %d val(s)  %s" % (k, len(vals), [v[:44] for v in vals[:2]]))

json.dump(out, open(DST, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
print("\nwrote %s" % DST)

# 单独保存原始 dump 便于人工查
open(_os.path.join(_OUT, "cookie_raw_strings.txt"), "w", encoding="utf-8").write("\n".join(raw_lines))
print("wrote cookie_raw_strings.txt")

# 关键判定
KEY = ["ttwid", "s_v_web_id", "sessionid", "sessionid_ss", "UIFID", "odin_tt",
       "passport_csrf_token", "sid_tt", "uid_tt", "msToken", "bp", "fp"]
print("\n=== 关键 cookie 命中情况 ===")
for k in KEY:
    print("  %-24s %s" % (k, "YES (%d)" % len(out[k]) if k in out else "-- MISSING --"))