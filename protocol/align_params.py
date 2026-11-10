"""
对齐客户端真实参数集，补齐 msToken / fp / verifyFp
==================================================
客户端真实请求比我们的多这几个参数：
    msToken(184字符)  a_bogus(188字符)  fp(52)  verifyFp(52)
    support_h265      support_dash       update_version_code
其中 fp == verifyFp == s_v_web_id cookie。

本脚本做 A/B 对照，验证到底哪几个参数是 detail 接口放行所必需的。
"""
import io, json, os, ssl, sys, time, urllib.parse, urllib.request, urllib.error

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.abspath(os.path.join(HERE, "..", "out"))
sys.path.insert(0, HERE)
from bogus_bridge import BogusSigner

CTX = ssl.create_default_context(); CTX.check_hostname = False; CTX.verify_mode = ssl.CERT_NONE
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/138.0.0.0 Safari/537.36")

BASE_PARAMS = {"aid": "6383", "channel": "channel_pc_web", "pc_client_type": "2",
               "pc_libra_divert": "Windows", "version_code": "170400", "version_name": "17.4.0",
               "cookie_enabled": "true", "screen_width": "1707", "screen_height": "1067",
               "browser_language": "zh-CN", "browser_platform": "Win32", "browser_name": "Chrome",
               "browser_version": "138.0.0.0", "browser_online": "true",
               "engine_name": "Blink", "engine_version": "138.0.0.0",
               "os_name": "Windows", "os_version": "10", "cpu_core_num": "20",
               "device_memory": "31", "platform": "PC", "downlink": "10",
               "effective_type": "4g", "round_trip_time": "50",
               "webid": "7630150606146504226", "device_platform": "webapp"}


def harvest():
    """从客户端真实流量提取签名/指纹参数"""
    U = json.load(open(os.path.join(OUT, "real_urls.json"), encoding="utf-8"))
    C = json.load(open(os.path.join(OUT, "cookie_parsed.json"), encoding="utf-8"))
    got = {}
    for p, r in U.items():
        q = r.get("query", {}) or {}
        for k in ("msToken", "verifyFp", "fp", "a_bogus", "support_h265", "support_dash",
                  "update_version_code"):
            vals = q.get(k) or []
            if vals:
                got.setdefault(k, vals[0])
    got.setdefault("fp", got.get("verifyFp") or C.get("s_v_web_id", ""))
    got.setdefault("verifyFp", C.get("s_v_web_id", ""))
    # uifid
    got["uifid"] = max((v for r in U.values()
                        for v in (r.get("query", {}) or {}).get("uifid", [])), key=len, default="")
    return got


def build_hdr(C):
    return {"User-Agent": UA, "Referer": "https://www.douyin.com/",
            "Origin": "https://www.douyin.com",
            "Cookie": "; ".join("%s=%s" % (k, v) for k, v in C.items()),
            "Accept": "application/json, text/plain, */*",
            "x-tt-passport-csrf-token": C.get("passport_csrf_token", "")}


SG = None


def detail(hdr, aweme_id, extra, label):
    global SG
    q = dict(BASE_PARAMS)
    q.update(extra)
    q["aweme_id"] = aweme_id
    qs = urllib.parse.urlencode(q, safe="|")
    s = SG.sign(qs)
    h = dict(hdr)
    h["X-Bogus"] = s["X-Bogus"]
    h["X-MS-STUB"] = s["msStub"]
    url = ("https://www.douyin.com/aweme/v1/web/multi/aweme/detail/?" + qs +
           "&a_bogus=" + urllib.parse.quote(s["X-Bogus"], safe=""))
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=h),
                                    timeout=20, context=CTX) as r:
            b = r.read()
    except urllib.error.HTTPError as e:
        b = e.read()
    try:
        j = json.loads(b.decode("utf-8", "replace"))
    except Exception:
        print("  %-34s 非JSON %dB" % (label, len(b)))
        return None
    det = j.get("aweme_details")
    n = len(det) if isinstance(det, list) else 0
    vf = len(j.get("verification_filter_list") or [])
    print("  %-34s sc=%-5s %5dB  details=%d  verification=%d  %s"
          % (label, j.get("status_code"), len(b), n, vf,
             "★★拿到数据" if n else ""))
    if n:
        a = det[0].get("aweme_info") or det[0]
        return a
    return None


def main():
    global SG
    C = json.load(open(os.path.join(OUT, "cookie_parsed.json"), encoding="utf-8"))
    sig = harvest()
    hdr = build_hdr(C)
    SG = BogusSigner()
    AID = sys.argv[1] if len(sys.argv) > 1 else "7675046779854785832"

    print("=" * 84)
    print("参数对齐 A/B 测试   aweme_id=%s" % AID)
    print("=" * 84)
    print("捕获到的签名/指纹参数:")
    for k in ("msToken", "fp", "verifyFp", "a_bogus", "support_h265", "support_dash",
              "update_version_code", "uifid"):
        v = sig.get(k, "")
        print("   %-22s %s" % (k, (str(v)[:56] + "...") if len(str(v)) > 56 else v))

    COMMON_EXTRA = {k: sig[k] for k in ("support_h265", "support_dash", "update_version_code")
                    if k in sig}
    variants = [
        ("① 基础(仅公共参数)", {"uifid": sig["uifid"]}),
        ("② +support_h265/dash", dict(COMMON_EXTRA, uifid=sig["uifid"])),
        ("③ +fp/verifyFp", dict(COMMON_EXTRA, uifid=sig["uifid"],
                                 fp=sig["fp"], verifyFp=sig["verifyFp"])),
        ("④ +fp+msToken", dict(COMMON_EXTRA, uifid=sig["uifid"],
                                fp=sig["fp"], verifyFp=sig["verifyFp"],
                                msToken=sig.get("msToken", ""))),
        ("⑤ 全量(含真实a_bogus)", dict(COMMON_EXTRA, uifid=sig["uifid"],
                                        fp=sig["fp"], verifyFp=sig["verifyFp"],
                                        msToken=sig.get("msToken", ""),
                                        a_bogus=sig.get("a_bogus", ""))),
    ]
    print()
    hit = None
    for label, extra in variants:
        a = detail(hdr, AID, extra, label)
        if a:
            hit = a
            break
        time.sleep(3)

    SG.close()
    if hit:
        print("\n" + "=" * 84)
        print("★ detail 打通！参数组合: %s" % label)
        au = hit.get("author") or {}
        v = hit.get("video") or {}
        print("=" * 84)
        print("  aweme_id : %s" % hit.get("aweme_id"))
        print("  标题     : %s" % (hit.get("desc") or "")[:66])
        print("  作者     : %s" % au.get("nickname"))
        print("  时长     : %ss  %sx%s" % (v.get("duration"), v.get("width"), v.get("height")))
        print("  video 键 : %s" % list(v.keys())[:12])
        return 0
    print("\n结论: 5 种组合全部返回空壳，说明缺口不在这些参数。")
    print("      服务端返回 verification_filter_list 字段，属风控拦截。")
    return 1


if __name__ == "__main__":
    sys.exit(main())