"""
从 cookie_scan.jsonl 提取完整 Cookie 集
=======================================
数据源有两种：
  1) kind="cookie" 且带 name/value 字段  -> 结构化，直接取
  2) kind="cookie" 的 s 字段（长字符串）-> 里面是 "; k=v; k=v" 形式的 Cookie 头，需自行切分
另外 s 字段是 URL-encoded 的，需要解码。
"""
import io, json, os, sys, collections
from urllib.parse import unquote

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.abspath(os.path.join(HERE, "..", "out"))
SRC = os.path.join(OUT, "cookie_scan.jsonl")

best = {}          # name -> 最长/最完整值
by_count = collections.defaultdict(collections.Counter)


def consider(name, val):
    if not name or val is None:
        return
    val = val.strip()
    if not name or len(val) < 1:
        return
    by_count[name][val] += 1
    prev = best.get(name)
    if prev is None or len(val) > len(prev):
        best[name] = val


def split_header(s):
    """从长字符串里切出 k=v 对。URL-encoded 的 ';' 可能被编码为 %3b，故先解码再切。"""
    for cand in (unquote(s), s):
        for part in cand.split(";"):
            part = part.strip().strip("\x00")
            if not part or "=" not in part:
                continue
            k, _, v = part.partition("=")
            k = k.strip().strip("\x00")
            v = v.strip().strip('"').strip("\x00")
            if k and v and len(k) < 120 and "\n" not in v:
                consider(k, v)


n_lines = n_struct = n_str = 0
for line in io.open(SRC, encoding="utf-8", errors="replace"):
    n_lines += 1
    try:
        o = json.loads(line)
    except Exception:
        continue
    if o.get("kind") != "cookie":
        continue
    nm, vl = o.get("name"), o.get("value")
    if nm:
        n_struct += 1
        consider(nm, vl)
    s = o.get("s")
    if s:
        n_str += 1
        split_header(s)

print("jsonl 行 %d  结构化 %d  长字符串 %d" % (n_lines, n_struct, n_str))
print("提取到 %d 个唯一 Cookie 名" % len(best))

KEYS_OF_INTEREST = ["__ac_signature", "web_sign_token", "s_v_web_id", "fpk1", "fpk2",
                    "bd_ticket_guard_client_data", "sessionid", "sessionid_ss", "sid_tt",
                    "passport_csrf_token", "odin_tt", "ttwid", "uid_tt", "webid", "msToken"]
print("\n关键 Cookie:")
for k in KEYS_OF_INTEREST:
    v = best.get(k)
    n = len(by_count.get(k, ()))
    print("  %-30s %-8s %s" % (k, ("x%d" % n) if n else "MISS", (v[:50] + "...") if v and len(v) > 50 else v))

# 校验完整性
required = ["sessionid", "sessionid_ss", "passport_csrf_token", "odin_tt", "ttwid",
            "__ac_signature", "web_sign_token", "s_v_web_id"]
missing = [k for k in required if k not in best]
print("\n缺失必需项:", missing if missing else "无 ✅")

json.dump(best, open(os.path.join(OUT, "cookie_parsed_v2.json"), "w", encoding="utf-8"),
          ensure_ascii=False, indent=1)
print("\n写出 out/cookie_parsed_v2.json")