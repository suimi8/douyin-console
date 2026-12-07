# -*- coding: utf-8 -*-
"""Step1: 提取 metasecml.dll / sscronet.dll 导出表 + 关键字符串上下文."""
import pefile
import os
import re
import json
import sys

sys.stdout.reconfigure(encoding="utf-8")

MSSDK = r"E:\douyin\8.7.0\mssdk\metasecml.dll"
SSCRONET = r"E:\douyin\8.7.0\sscronet.dll"
OUTDIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), r"out")

KEYWORDS = [
    b"sign", b"token", b"gorgon", b"argus", b"khronos", b"md5", b"aes", b"hmac",
    b"base64", b"sha1", b"sha256", b"crc", b"time", b"device_id", b"app_id",
    b"x-ss", b"x-tt", b"bypass", b"mssdk", b"sting", b"ms_token", b"captcha",
    b"verify", b"encrypt", b"decrypt", b"seca", b"lantern", b"bds", b"pair",
    b"helper", b"sdk", b"policy", b"cfg", b"watermark", b"sscronet",
]


def get_exports(path):
    pe = pefile.PE(path, fast_load=True)
    pe.parse_data_directories(
        directories=[pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_EXPORT"]]
    )
    out = []
    if hasattr(pe, "DIRECTORY_ENTRY_EXPORT"):
        for exp in pe.DIRECTORY_ENTRY_EXPORT.symbols:
            out.append({
                "name": exp.name.decode("utf-8", "replace") if exp.name else None,
                "ordinal": exp.ordinal,
                "addr": hex(exp.address),
            })
    pe.close()
    return out


def extract_strings(data, min_len=4):
    """提取 ASCII 与 UTF-16LE 字符串."""
    ascii_res = []
    for m in re.finditer(rb"[\x20-\x7e]{%d,}" % min_len, data):
        ascii_res.append((m.start(), m.group().decode("latin-1")))
    utf16_res = []
    for m in re.finditer(rb"(?:[\x20-\x7e]\x00){%d,}" % min_len, data):
        try:
            utf16_res.append((m.start(), m.group().decode("utf-16-le")))
        except Exception:
            pass
    return ascii_res, utf16_res


def keyword_context(strings, path, keywords, before=2, after=2, limit=400):
    """按命中关键字取附近字符串上下文."""
    hits = []
    for idx, (off, s) in enumerate(strings):
        low = s.lower()
        if any(k.decode() in low for k in keywords):
            lo = max(0, idx - before)
            hi = min(len(strings), idx + after + 1)
            ctx = [{"off": hex(strings[i][0]), "s": strings[i][1]} for i in range(lo, hi)]
            hits.append({"off": hex(off), "s": s, "ctx": ctx})
            if len(hits) >= limit:
                break
    return hits


def run(path, label):
    print(f"===== {label}: {path} =====")
    size = os.path.getsize(path)
    print(f"size = {size}")
    exports = get_exports(path)
    print(f"exports = {len(exports)}")
    with open(os.path.join(OUTDIR, f"{label}_exports.json"), "w", encoding="utf-8") as f:
        json.dump(exports, f, ensure_ascii=False, indent=1)

    with open(path, "rb") as f:
        data = f.read()

    ascii_s, utf16_s = extract_strings(data)
    print(f"ascii strings = {len(ascii_s)}, utf16 strings = {len(utf16_s)}")

    # 关键字命中统计
    stat = {}
    for off, s in ascii_s + utf16_s:
        low = s.lower()
        for k in KEYWORDS:
            if k.decode() in low:
                stat[k.decode()] = stat.get(k.decode(), 0) + 1
    print("keyword hit counts:", json.dumps(stat, ensure_ascii=False))

    hits = keyword_context(ascii_s + utf16_s, path, KEYWORDS, before=3, after=3, limit=800)
    with open(os.path.join(OUTDIR, f"{label}_keyword_ctx.json"), "w", encoding="utf-8") as f:
        json.dump(hits, f, ensure_ascii=False, indent=1)
    print(f"keyword context records = {len(hits)}")

    # 纯头名相关字符串全量导出
    hdr_pat = re.compile(r"(x-[a-z0-9\-]+|X-[A-Z0-9\-]+)", re.I)
    hdrs = sorted({m.group(0) for _, s in ascii_s + utf16_s for m in hdr_pat.finditer(s)})
    with open(os.path.join(OUTDIR, f"{label}_headers.json"), "w", encoding="utf-8") as f:
        json.dump(hdrs, f, ensure_ascii=False, indent=1)
    print(f"header-like strings = {len(hdrs)}")
    print("headers:", hdrs[:120])
    print()
    return exports, ascii_s, utf16_s


def main():
    os.makedirs(OUTDIR, exist_ok=True)
    e1, a1, u1 = run(MSSDK, "metasecml")
    e2, a2, u2 = run(SSCRONET, "sscronet")
    print("=== metasecml export names (all) ===")
    for e in e1:
        print(f"  {e['ordinal']:>4} {e['addr']} {e['name']}")


if __name__ == "__main__":
    main()
