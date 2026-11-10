"""
Cookie 集清洗器
===============
内存扫描会把 HTTP 响应头、JS 源码、Set-Cookie 等非 Cookie 内容一起捞出来，
必须严格过滤后才拼 Cookie 头，否则 urllib 会抛 "Invalid header value"。

过滤规则：
  - 名称：只允许 [A-Za-z0-9_.-]，长度 <= 100
  - 值：禁止 CR/LF/NUL/双引号/反斜杠，禁止控制字符，长度 <= 8000
  - 丢弃明显不是 Cookie 的名字（max-age / catch / @数字 / return / Secure 等）
  - 对已知必需项不做过度裁剪

用法：
    python sanitize_cookies.py           # 就地清洗 out/cookie_parsed.json（自动备份）
    python sanitize_cookies.py in.json out.json
"""
import io, json, os, re, sys

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.abspath(os.path.join(HERE, "..", "out"))

NAME_RE = re.compile(r"^[A-Za-z0-9_.\-]{1,100}$")
BAD_NAME_HINT = re.compile(
    r"(max-age|catch|return|function|const |let |var |@|^\d+$|Secure$|"
    r"charset|boundary|Expires|GMT|HttpOnly|Path=|Domain=|SameSite|"
    r"charset|utf-8|https|http/|\{|\}|\(|\)|<|>)", re.I)

REQUIRED = ["sessionid", "sessionid_ss", "sid_tt", "sid_guard", "passport_csrf_token",
            "odin_tt", "ttwid", "uid_tt", "webid", "__ac_signature", "web_sign_token",
            "s_v_web_id", "fpk1", "fpk2", "bd_ticket_guard_client_data", "msToken",
            "ttwid", "passport_auth_status", "passport_csrf_token_default"]


def ok_name(k):
    if not isinstance(k, str) or not NAME_RE.match(k):
        return False
    if BAD_NAME_HINT.search(k):
        return False
    # 纯数字 / 含 @ 的（如 "@10481"）不是 cookie 名
    if "@" in k or " " in k:
        return False
    return True


def ok_value(v):
    if not isinstance(v, str) or not v:
        return False
    if len(v) > 8000:
        return False
    for ch in v:
        if ord(ch) < 0x20 or ord(ch) == 0x7F:     # 控制字符（含 \r \n \t）
            return False
    if '"' in v or "\\" in v:                     # 会破坏 header 解析
        return False
    return True


def sanitize(src, dst):
    raw = json.load(io.open(src, encoding="utf-8"))
    keep, drop = {}, []
    for k, v in raw.items():
        if ok_name(k) and ok_value(v):
            keep[k] = v.strip()
        else:
            drop.append((k, str(v)[:60]))
    # 校验 Cookie 头可拼接
    hdr = "; ".join("%s=%s" % (k, v) for k, v in keep.items())
    assert "\n" not in hdr and "\r" not in hdr, "Cookie 头仍含换行"
    json.dump(keep, io.open(dst, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    return keep, drop, hdr


def main():
    a = sys.argv[1] if len(sys.argv) > 1 else os.path.join(OUT, "cookie_parsed.json")
    b = sys.argv[2] if len(sys.argv) > 2 else a
    if a == b:
        bak = a.replace(".json", ".raw.json")
        import shutil
        shutil.copy2(a, bak)
        print("原文件已备份 -> %s" % os.path.basename(bak))
    keep, drop, hdr = sanitize(a, b)
    print("保留 %d 项，剔除 %d 项" % (len(keep), len(drop)))
    if drop:
        print("剔除明细（前 20）:")
        for k, v in drop[:20]:
            print("   %-38s %s" % (repr(k)[:38], v.replace("\n", "\\n")[:34]))
    print("\n关键项检查:")
    miss = [k for k in REQUIRED if k not in keep]
    for k in REQUIRED:
        print("   %-32s %s" % (k, "OK" if k in keep else "-- 缺失 --"))
    print("\nCookie 头长度: %d 字符，可安全发送" % len(hdr))
    if miss:
        print("注意缺失: %s" % miss)


if __name__ == "__main__":
    main()