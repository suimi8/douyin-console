"""
抖音视频直链解析器
==================
输入：分享短链 (https://v.douyin.com/xxxx/)
输出：aweme_id / sec_user_id / 视频直链 / 封面 / 音乐 等元数据

链路：
  1. 跟随 302 拿到真实页面 URL（含 modal_id=aweme_id）
  2. 用协议客户端调 multi/aweme/detail 拿完整元数据
  3. 提取 play_addr / play_addr_h264 / bit_rate 各档清晰度
  4. 校验直链可下载（Range 请求测 Content-Length + 首字节）

用法：
    python resolve_video.py "https://v.douyin.com/Hrx_PkN6mH8/"
    python resolve_video.py --probe <url>      # 只测直链可用性
"""
import io, json, os, ssl, sys, time, urllib.parse, urllib.request, urllib.error

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.abspath(os.path.join(HERE, "..", "out"))
sys.path.insert(0, HERE)
from bogus_bridge import BogusSigner

BASE = "https://www.douyin.com"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/136.0.7103.59 Safari/537.36")
CTX = ssl.create_default_context(); CTX.check_hostname = False; CTX.verify_mode = ssl.CERT_NONE
SEC_FALLBACK = "MS4wLjABAAAAGuWZCPfCWiYLUsCYB5o4rpYeYXr4XaxgcrRn71oPq_A"

COMMON = {"aid": "6383", "channel": "channel_pc_web", "pc_client_type": "2",
          "pc_libra_divert": "Windows", "version_code": "170400", "version_name": "17.4.0",
          "cookie_enabled": "true", "screen_width": "1707", "screen_height": "1067",
          "browser_language": "zh-CN", "browser_platform": "Win32", "browser_name": "Chrome",
          "browser_version": "138.0.0.0", "browser_online": "true", "engine_name": "Blink",
          "engine_version": "138.0.0.0", "os_name": "Windows", "os_version": "10",
          "cpu_core_num": "20", "device_memory": "31", "platform": "PC", "downlink": "10",
          "effective_type": "4g", "round_trip_time": "50",
          "webid": "7630150606146504226", "device_platform": "webapp"}

# 客户端真实请求的补充参数（来自 Chromium HTTP 缓存的 cache key）
CLIENT_PARAMS = {"support_h265": "1", "support_dash": "1",
                 "webcast_sdk_version": "170400", "webcast_version_code": "170400",
                 "version_code": "807000", "device_memory": "8",
                 "browser_version": "136.0.7103.59", "engine_version": "136.0.7103.59",
                 "round_trip_time": "0"}


def load_hdr():
    C = json.load(open(os.path.join(OUT, "cookie_parsed.json"), encoding="utf-8"))
    U = json.load(open(os.path.join(OUT, "real_urls.json"), encoding="utf-8"))
    COMMON["uifid"] = max((v for r in U.values()
                           for v in r.get("query", {}).get("uifid", [])), key=len, default="")
    return {"User-Agent": UA, "Referer": BASE + "/", "Origin": BASE,
            "Cookie": "; ".join("%s=%s" % (k, v) for k, v in C.items()),
            "Accept": "application/json, text/plain, */*",
            "x-tt-passport-csrf-token": C.get("passport_csrf_token", "")}


# ---------------- 1. 短链解析 ----------------
def resolve_short(short):
    """跟随 302，取最终页面 URL 里的 modal_id / aweme_id"""
    print("【1】解析短链: %s" % short)
    hops, url = [], short
    for i in range(8):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            op = urllib.request.build_opener(
                urllib.request.HTTPSHandler(context=CTX),
                urllib.request.HTTPRedirectHandler())
            r = op.open(req, timeout=15)
            fin = r.geturl()
            body = r.read()
            hops.append(fin)
            print("    hop%d -> %s (%dB)" % (i + 1, fin[:110], len(body)))
            if fin == url:
                break
            url = fin
            # 页面里往往直接带 modal_id
            m = re_search_ids(body.decode("utf-8", "replace"))
            if m:
                print("    页面内直出 aweme_id: %s" % m[0])
                return m[0], hops, body
        except urllib.error.HTTPError as e:
            print("    hop%d HTTP %d -> %s" % (i + 1, e.code, e.headers.get("Location", "")[:90]))
            loc = e.headers.get("Location")
            if loc:
                url = urllib.parse.urljoin(url, loc); hops.append(url)
                continue
            break
        except Exception as e:
            print("    hop%d 异常 %s" % (i + 1, str(e)[:60]))
            break
    q = urllib.parse.urlparse(url).query
    for k in ("modal_id", "aweme_id", "vid"):
        if k in urllib.parse.parse_qs(q):
            return urllib.parse.parse_qs(q)[k][0], hops, None
    m = re_search_ids(url)
    return (m[0] if m else None), hops, None


def re_search_ids(text):
    import re
    pats = [r"modal_id[=:](\d{15,22})", r"aweme_id[=:\"](\d{15,22})",
            r"/video/(\d{15,22})", r"note/(\d{15,22})"]
    for p in pats:
        m = re.search(p, text)
        if m:
            return [m.group(1)]
    return None


# ---------------- 2. 详情 ----------------
def fetch_detail(hdr, sg, aweme_id):
    """关键：multi/detail 的 aweme_ids 必须是带方括号的数组字符串 [id]
       否则服务端返回 sc=0 + aweme_details:null 的 260 字节空壳（极具迷惑性）。
       来源：客户端 V8 字节码 cache 中 @pc-im/im 模块的 batchFetchAwemeDetail。"""
    print("\n【2】请求详情 multi/aweme/detail  aweme_id=%s" % aweme_id)
    q = dict(COMMON)
    q.update(CLIENT_PARAMS)
    q["aweme_ids"] = "[%s]" % aweme_id          # ← 方括号是硬性要求
    q["request_source"] = "600"
    q["origin_type"] = "quick_player"
    qs = urllib.parse.urlencode(q, safe="|")
    s = sg.sign(qs)
    h = dict(hdr); h["X-Bogus"] = s["X-Bogus"]; h["X-MS-STUB"] = s["msStub"]
    url = (BASE + "/aweme/v1/web/multi/aweme/detail/?" + qs +
           "&a_bogus=" + urllib.parse.quote(s["X-Bogus"], safe=""))
    with urllib.request.urlopen(urllib.request.Request(url, headers=h), timeout=25,
                                context=CTX) as r:
        j = json.loads(r.read().decode("utf-8", "replace"))
    print("    status_code = %s  %d bytes" % (j.get("status_code"), len(json.dumps(j))))
    d = j.get("aweme_details")
    if not isinstance(d, list) or not d:
        print("    aweme_details 为空，filter_list=%s" % (j.get("filter_list") or []))
        return None
    a = d[0]
    if isinstance(a, dict) and "aweme_info" in a:
        a = a["aweme_info"]
    print("    ✔ 拿到 %d 个字段" % len(a))
    return a


# ---------------- 3. 抽直链 ----------------
def pick_urls(a):
    v = a.get("video") or {}
    out = []
    if v.get("play_addr"):
        out.append(("play_addr(默认)", v["play_addr"]))
    for br in (v.get("bit_rate") or []):
        nm = "bit_rate %s×%s kbps" % (br.get("gear_name", ""), br.get("bit_rate", "?"))
        if br.get("play_addr"):
            out.append((nm, br["play_addr"]))
    if v.get("play_addr_h264"):
        out.append(("play_addr_h264", v["play_addr_h264"]))
    if v.get("download_addr"):
        out.append(("download_addr(无水印候选)", v["download_addr"]))
    if v.get("play_addr_265"):
        out.append(("play_addr_265", v["play_addr_265"]))
    return out


def probe(url, label=""):
    """测直链可下载性：Range 拿前 1KB + Content-Range 拿总长"""
    try:
        req = urllib.request.Request(url, headers={
            "User-Agent": UA, "Referer": BASE + "/", "Range": "bytes=0-1023"})
        with urllib.request.urlopen(req, timeout=20, context=CTX) as r:
            data = r.read(1024)
            cr = r.headers.get("Content-Range") or ""
            cl = r.headers.get("Content-Length") or ""
            ct = r.headers.get("Content-Type") or ""
        total = None
        if "/" in cr:
            total = int(cr.split("/")[-1])
        elif cl:
            total = int(cl)
        return {"ok": True, "status": r.status, "total": total,
                "ctype": ct, "head": data[:8].hex(), "label": label}
    except Exception as e:
        return {"ok": False, "err": str(e)[:70], "label": label}


def human(n):
    if not n:
        return "?"
    for u in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return "%.1f%s" % (n, u)
        n /= 1024
    return "%.1fTB" % n


def main():
    if len(sys.argv) > 1 and sys.argv[1] == "--probe":
        for u in sys.argv[2:]:
            print(probe(u))
        return
    short = sys.argv[1] if len(sys.argv) > 1 else "https://v.douyin.com/Hrx_PkN6mH8/"
    print("=" * 78)
    print("抖音视频直链解析  (纯 HTTP + 本地签名，无浏览器/CDP)")
    print("=" * 78)
    hdr = load_hdr()
    sg = BogusSigner()

    aid, hops, _ = resolve_short(short)
    if not aid:
        print("\n!! 未能解析出 aweme_id")
        sg.close()
        return 1
    time.sleep(2)
    a = fetch_detail(hdr, sg, aid)
    if not a:
        print("\n!! 详情获取失败")
        sg.close()
        return 1

    au = a.get("author") or {}
    mu = a.get("music") or {}
    print("\n【3】视频信息")
    print("    aweme_id : %s" % a.get("aweme_id"))
    print("    标题     : %s" % (a.get("desc") or "")[:70])
    print("    作者     : %s (uid=%s)" % (au.get("nickname"), au.get("uid")))
    print("    sec_uid  : %s" % au.get("sec_uid"))
    print("    时长     : %ss  分辨率 %sx%s" % ((a.get("video") or {}).get("duration"),
                                                (a.get("video") or {}).get("width"),
                                                (a.get("video") or {}).get("height")))
    print("    音乐     : %s" % (mu.get("title") or "")[:40])
    print("    创建     : %s" % a.get("create_time"))
    cv = a.get("cover") or {}
    print("    封面     : %s" % ((cv.get("url_list") or [""])[0][:88]))

    urls = pick_urls(a)
    print("\n【4】直链可用性测试（共 %d 条）" % len(urls))
    results = []
    for label, u in urls:
        u = u.get("url_list", [u])[0] if isinstance(u, dict) else u
        r = probe(u, label)
        results.append((label, u, r))
        if r.get("ok"):
            print("    ✅ %-26s %8s  %s  %s" % (label[:26], human(r["total"]),
                                              r["ctype"][:26], r["head"][:12]))
        else:
            print("    ❌ %-26s %s" % (label[:26], r.get("err")))
        time.sleep(1.2)

    ok = [r for r in results if r[2].get("ok")]
    print("\n" + "=" * 78)
    print("结论: %d / %d 条直链可用" % (len(ok), len(results)))
    if ok:
        best = max(ok, key=lambda x: x[2].get("total") or 0)
        print("最佳: %s  %s  (%s)" % (best[0], human(best[2]["total"]), best[1][:70]))
    print("=" * 78)
    json.dump({"aweme_id": aid, "short": short, "video": a,
               "urls": [{"label": l, "url": u, "probe": r} for l, u, r in results]},
              open(os.path.join(OUT, "resolved_video.json"), "w", encoding="utf-8"),
              ensure_ascii=False, indent=1)
    print("-> out/resolved_video.json")
    sg.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
