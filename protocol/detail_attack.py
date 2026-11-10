"""
detail 接口攻坚：验证单数路径 + 客户端真实参数组合
====================================================
两个子代理从 V8 字节码缓存独立发现：
  1. 视频详情页走【单数】/aweme/v1/web/aweme/detail/（aweme_id=单个）
  2. multi/aweme/detail/ 只属于 IM 聊天模块，aweme_ids 必须是 [id1,id2] 数组串
  3. 关键参数：request_source=600  origin_type=quick_player
               timestamp  x-secsdk-web-signature(MD5)  uifid

本脚本按证据逐级加参数，定位放行所需的最小组合。
全程 3 秒限速，只用 GET，不触发写操作。
"""
import io, json, os, ssl, sys, time, hashlib, urllib.parse, urllib.request, urllib.error

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.abspath(os.path.join(HERE, "..", "out"))
sys.path.insert(0, HERE)
from bogus_bridge import BogusSigner

CTX = ssl.create_default_context(); CTX.check_hostname = False; CTX.verify_mode = ssl.CERT_NONE
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/136.0.7103.59 Safari/537.36")

# 客户端真实 URL 里 version_code=807000 / browser 136，不是我们之前用的 170400/138
CLIENT_PARAMS = {
    "device_platform": "webapp", "aid": "6383", "channel": "channel_pc_web",
    "pc_client_type": "2", "pc_libra_divert": "Windows",
    "support_h265": "1", "support_dash": "1",
    "webcast_sdk_version": "170400", "webcast_version_code": "170400",
    "version_code": "807000", "version_name": "17.4.0",
    "cookie_enabled": "true", "screen_width": "1707", "screen_height": "1067",
    "browser_language": "zh-CN", "browser_platform": "Win32", "browser_name": "Chrome",
    "browser_version": "136.0.7103.59", "browser_online": "true",
    "engine_name": "Blink", "engine_version": "136.0.7103.59",
    "os_name": "Windows", "os_version": "10", "cpu_core_num": "20",
    "device_memory": "8", "platform": "PC",
    "downlink": "10", "effective_type": "4g", "round_trip_time": "0",
}

TARGET = "7675046779854785832"
SG = None


def load():
    C = json.load(open(os.path.join(OUT, "cookie_parsed.json"), encoding="utf-8"))
    U = json.load(open(os.path.join(OUT, "real_urls.json"), encoding="utf-8"))
    sig = {}
    for p, r in U.items():
        q = r.get("query", {}) or {}
        for k in ("msToken", "verifyFp", "fp", "a_bogus"):
            if q.get(k):
                sig.setdefault(k, q[k][0])
    sig.setdefault("fp", C.get("s_v_web_id", ""))
    sig.setdefault("verifyFp", C.get("s_v_web_id", ""))
    sig["uifid"] = max((v for r in U.values()
                        for v in (r.get("query", {}) or {}).get("uifid", [])), key=len, default="")
    sig["webid"] = C.get("webid", "7630150606146504226")
    hdr = {"User-Agent": UA, "Referer": "https://www.douyin.com/", "Origin": "https://www.douyin.com",
           "Cookie": "; ".join("%s=%s" % (k, v) for k, v in C.items()),
           "Accept": "application/json, text/plain, */*",
           "x-tt-passport-csrf-token": C.get("passport_csrf_token", "")}
    return sig, hdr


def try_req(path, q, hdr, label, method="GET", sign=True):
    global SG
    qs = urllib.parse.urlencode(q, safe="|")
    h = dict(hdr)
    if sign:
        s = SG.sign(qs)
        h["X-Bogus"] = s["X-Bogus"]
        h["X-MS-STUB"] = s["msStub"]
    url = "https://www.douyin.com" + path + "?" + qs
    if sign:
        url += "&a_bogus=" + urllib.parse.quote(h["X-Bogus"], safe="")
    data = None
    if method == "POST":
        data = b"{}"
        h["Content-Type"] = "application/json"
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=h, data=data,
                                                            method=method),
                                    timeout=20, context=CTX) as r:
            b = r.read()
            code = r.status
    except urllib.error.HTTPError as e:
        b = e.read(); code = e.code
    except Exception as e:
        print("  %-40s EXC %s" % (label, str(e)[:40]))
        return None
    try:
        j = json.loads(b.decode("utf-8", "replace"))
    except Exception:
        print("  %-40s HTTP%s 非JSON %dB  %s" % (label, code, len(b), b[:50].decode("utf-8", "replace")))
        return None
    sc = j.get("status_code")
    det = j.get("aweme_detail")
    nd = len(j.get("aweme_details") or []) if isinstance(j.get("aweme_details"), list) else 0
    hit = bool(det) or nd > 0
    print("  %-40s HTTP%-3s sc=%-6s %5dB detail=%s details=%d %s"
          % (label, code, sc, len(b),
             "有" if det else "无", nd, "★★打通" if hit else ""))
    if hit:
        return det[0].get("aweme_info") if isinstance(det, list) and det else (
            det.get("aweme_info") if isinstance(det, dict) and "aweme_info" in det else det)
    return None


def main():
    global SG
    sig, hdr = load()
    SG = BogusSigner()
    print("=" * 86)
    print("detail 攻坚  target=%s" % TARGET)
    print("=" * 86)
    print("msToken=%s..." % sig.get("msToken", "-")[:34])
    print("uifid  =%s..." % sig["uifid"][:34])
    print()

    base = dict(CLIENT_PARAMS)
    base["webid"] = sig["webid"]

    print("【阶段1】单数路径 + 客户端真实参数（GET）")
    q = dict(base, aweme_id=TARGET, request_source="600", origin_type="quick_player")
    r = try_req("/aweme/v1/web/aweme/detail/", q, hdr, "single + src600 + quick_player")
    if r:
        return done(r)
    time.sleep(3)

    q2 = dict(q, uifid=sig["uifid"])
    r = try_req("/aweme/v1/web/aweme/detail/", q2, hdr, "  +uifid")
    if r:
        return done(r)
    time.sleep(3)

    q3 = dict(q2, msToken=sig.get("msToken", ""), verifyFp=sig["verifyFp"], fp=sig["fp"])
    r = try_req("/aweme/v1/web/aweme/detail/", q3, hdr, "  +msToken/verifyFp/fp")
    if r:
        return done(r)
    time.sleep(3)

    print("\n【阶段2】加 timestamp + x-secsdk-web-signature（MD5）")
    ts = str(int(time.time()))
    q4 = dict(q3, timestamp=ts)
    q4["x-secsdk-web-signature"] = hashlib.md5(q4["aweme_id"].encode()).hexdigest()
    r = try_req("/aweme/v1/web/aweme/detail/", q4, hdr, "  +timestamp+md5(aweme_id)")
    if r:
        return done(r)
    time.sleep(3)

    print("\n【阶段3】multi 路径：aweme_ids 用方括号数组串")
    q5 = dict(base, aweme_ids="[%s]" % TARGET, request_source="600",
              origin_type="quick_player", uifid=sig["uifid"])
    r = try_req("/aweme/v1/web/multi/aweme/detail/", q5, hdr, "multi aweme_ids=[id]")
    if r:
        return done(r)
    time.sleep(3)

    q6 = dict(q5, origin_type="chat", request_source="3")
    r = try_req("/aweme/v1/web/multi/aweme/detail/", q6, hdr, "multi origin=chat src=3")
    if r:
        return done(r)
    time.sleep(3)

    print("\n【阶段4】POST 方式")
    r = try_req("/aweme/v1/web/multi/aweme/detail/", q5, hdr, "multi POST [id]", method="POST")
    if r:
        return done(r)
    time.sleep(3)

    SG.close()
    print("\n结论：本轮全部未放行。")
    return 1


def done(a):
    global SG
    SG.close()
    print("\n" + "=" * 86)
    print("★ detail 打通")
    print("=" * 86)
    au = a.get("author") or {}
    v = a.get("video") or {}
    print("  aweme_id : %s" % a.get("aweme_id"))
    print("  标题     : %s" % (a.get("desc") or "")[:66])
    print("  作者     : %s" % au.get("nickname"))
    print("  时长     : %.1fs  %sx%s" % ((v.get("duration") or 0) / 1000,
                                           v.get("width"), v.get("height")))
    pa = v.get("play_addr") or {}
    print("  直链     : %s" % ((pa.get("url_list") or ["-"])[0][:82]))
    print("  大小     : %.1f MB" % ((pa.get("data_size") or 0) / 1048576))
    print("  码率档数 : %d" % len(v.get("bit_rate") or []))
    json.dump(a, open(os.path.join(OUT, "detail_ok.json"), "w", encoding="utf-8"),
              ensure_ascii=False, indent=1)
    print("  -> out/detail_ok.json")
    return 0


if __name__ == "__main__":
    sys.exit(main())