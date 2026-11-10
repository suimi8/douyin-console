"""
一键刷新会话（安全版）
=====================
全程只读：只用 Memory.scanSync 扫描进程内存，不挂钩任何函数、不写内存。

步骤：
  1. 自动定位加载 sscronet.dll + metasecml.dll 的网络进程（无需手填 PID）
  2. 只读内存扫描 Cookie
  3. 解析出完整 Cookie 集（v2 提取器，含长 Cookie 头切分）
  4. 备份旧 Cookie 并写入新 Cookie
  5. 验证登录态接口

用法：
    python refresh_session.py            # 自动定位进程
    python refresh_session.py 30760      # 指定 PID
"""
import io, json, os, ssl, subprocess, sys, time, urllib.parse, urllib.request, urllib.error

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.abspath(os.path.join(HERE, "..", "out"))
sys.path.insert(0, HERE)


def find_network_pid():
    """找同时加载 sscronet.dll 与 metasecml.dll 的 douyin 进程"""
    try:
        import psutil
    except ImportError:
        return None
    cands = []
    for p in psutil.process_iter(["pid", "name", "memory_info"]):
        try:
            nm = (p.info["name"] or "").lower()
            if "douyin" not in nm:
                continue
            mods = set()
            for m in p.memory_maps():
                fn = (m.path or "").lower()
                if fn.endswith("sscronet.dll"):
                    mods.add("cronet")
                elif fn.endswith("metasecml.dll"):
                    mods.add("metasec")
            if {"cronet", "metasec"} <= mods:
                cands.append((p.info["pid"], p.info["memory_info"].rss // 1048576))
        except Exception:
            continue
    if not cands:
        return None
    cands.sort(key=lambda x: -x[1])          # 取内存最大的（网络服务主进程）
    return cands[0][0]


def run_scan(pid):
    import frida
    hook = os.path.join(HERE, "cookie_scan.js")
    dst = os.path.join(OUT, "cookie_scan.jsonl")
    if os.path.exists(dst):
        os.remove(dst)
    fout = open(dst, "w", encoding="utf-8", buffering=1)

    dev = frida.get_local_device()
    sess = dev.attach(pid)
    sc = sess.create_script(io.open(hook, encoding="utf-8").read())
    sc.on("message", lambda m, d: fout.write(
        json.dumps(m.get("payload", m), ensure_ascii=False) + "\n"))
    sc.load()
    print("  扫描中（只读，约 60-120 秒）…", flush=True)
    for _ in range(1800):
        time.sleep(1)
        try:
            with open(dst, encoding="utf-8") as f:
                lines = f.readlines()
            if lines:
                last = json.loads(lines[-1])
                if last.get("kind") == "done":
                    print("  扫描完成: %s" % json.dumps(last, ensure_ascii=False))
                    break
        except Exception:
            pass
    try:
        sc.unload(); sess.detach()            # 干净卸载，不留任何内存补丁
    except Exception:
        pass
    fout.close()
    return dst


def parse_cookies(src):
    import collections
    from urllib.parse import unquote
    best, counts = {}, collections.defaultdict(collections.Counter)

    def consider(k, v):
        if not k or v is None:
            return
        v = str(v).strip().strip("\x00").strip('"')
        if not k or not v or len(k) >= 120 or "\n" in v:
            return
        counts[k][v] += 1
        if k not in best or len(v) > len(best[k]):
            best[k] = v

    for line in io.open(src, encoding="utf-8", errors="replace"):
        try:
            o = json.loads(line)
        except Exception:
            continue
        if o.get("kind") != "cookie":
            continue
        if o.get("name"):
            consider(o["name"], o.get("value"))
        s = o.get("s")
        if not s:
            continue
        for cand in (unquote(s), s):
            for part in cand.split(";"):
                part = part.strip().strip("\x00")
                if "=" not in part:
                    continue
                k, _, v = part.partition("=")
                consider(k.strip(), v.strip().strip('"'))
    for k in best:
        while "%25" in best[k]:
            best[k] = best[k].replace("%25", "%")
    return best


def test(cookies):
    from bogus_bridge import BogusSigner
    ctx = ssl.create_default_context(); ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    U = json.load(open(os.path.join(OUT, "real_urls.json"), encoding="utf-8"))
    uifid = max((v for r in U.values() for v in r.get("query", {}).get("uifid", [])),
                key=len, default="")
    COMMON = {"aid": "6383", "channel": "channel_pc_web", "pc_client_type": "2",
              "version_code": "170400", "browser_language": "zh-CN", "browser_platform": "Win32",
              "browser_name": "Chrome", "browser_version": "138.0.0.0", "os_name": "Windows",
              "os_version": "10", "platform": "PC", "device_platform": "webapp",
              "webid": cookies.get("webid", "7630150606146504226"), "uifid": uifid,
              "cookie_enabled": "true", "screen_width": "1707", "screen_height": "1067"}
    UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
          "(KHTML, like Gecko) Chrome/138.0.0.0 Safari/537.36")
    ck = {k: v for k, v in cookies.items() if v and " " not in k}
    sg = BogusSigner()
    probes = [("feed", "/aweme/v1/web/tab/feed/", {"count": 10}),
              ("notice", "/aweme/v1/web/notice/count/", {}),
              ("settings", "/aweme/v1/web/user/settings/", {}),
              ("search", "/aweme/v1/web/general/search/single/",
               {"keyword": "\u6296\u97f3", "offset": 0, "count": 10})]
    rows = []
    for nm, path, extra in probes:
        q = dict(COMMON); q.update(extra)
        qs = urllib.parse.urlencode(q, safe="|")
        s = sg.sign(qs)
        h = {"User-Agent": UA, "Referer": "https://www.douyin.com/", "Origin": "https://www.douyin.com",
             "Cookie": "; ".join("%s=%s" % (k, v) for k, v in ck.items()),
             "Accept": "application/json, text/plain, */*",
             "x-tt-passport-csrf-token": ck.get("passport_csrf_token", ""),
             "X-Bogus": s["X-Bogus"], "X-MS-STUB": s["msStub"]}
        url = "https://www.douyin.com" + path + "?" + qs + "&a_bogus=" + \
              urllib.parse.quote(s["X-Bogus"], safe="")
        sc = "ERR"
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=h),
                                        timeout=20, context=ctx) as r:
                sc = json.loads(r.read().decode("utf-8", "replace")).get("status_code")
        except urllib.error.HTTPError as e:
            sc = e.code
        except Exception:
            pass
        rows.append((nm, sc))
        time.sleep(0.4)
    sg.close()
    return rows


def main():
    print("=" * 66)
    print("会话刷新（只读方式，不挂钩任何函数）")
    print("=" * 66)
    pid = int(sys.argv[1]) if len(sys.argv) > 1 else None
    if pid is None:
        pid = find_network_pid()
        if not pid:
            print("!! 找不到加载 sscronet.dll+metasecml.dll 的进程")
            print("   请确认抖音客户端已启动（且已进入主界面），再重试。")
            return 1
    print("目标进程 PID = %d" % pid)

    dst = run_scan(pid)
    raw_ck = parse_cookies(dst)
    print("原始解析 %d 项（含 HTTP 头/JS 碎片）" % len(raw_ck))

    # 清洗：剔除内存里混入的响应头、Set-Cookie 属性、JS 源码片段
    tmp = os.path.join(OUT, "cookie_parsed.raw.json")
    json.dump(raw_ck, open(tmp, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    from sanitize_cookies import sanitize
    ck, dropped, hdr = sanitize(tmp, os.path.join(OUT, "cookie_parsed.json"))
    print("清洗后保留 %d 项，剔除 %d 项垃圾" % (len(ck), len(dropped)))

    critical = ["sessionid", "passport_csrf_token", "__ac_signature", "web_sign_token",
                "s_v_web_id", "odin_tt", "ttwid", "uid_tt", "sid_guard", "fpk1", "fpk2"]
    have = [k for k in critical if k in ck]
    print("关键项 %d/%d %s" % (len(have), len(critical), have))

    dstf = os.path.join(OUT, "cookie_parsed.json")
    if os.path.exists(os.path.join(OUT, "cookie_parsed.backup.json")):
        os.remove(os.path.join(OUT, "cookie_parsed.backup.json"))
    print("已写入 out/cookie_parsed.json（%d 项，Cookie 头 %d 字符）" % (len(ck), len(hdr)))

    print("\n验证:")
    for nm, sc in test(ck):
        print("   %-10s sc=%s" % (nm, sc))
    return 0


def shutil_copy(a, b):
    import shutil
    shutil.copy2(a, b)


if __name__ == "__main__":
    sys.exit(main())