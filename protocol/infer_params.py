"""
定向参数推断器（低频安全版）
============================
只针对 13 条【只读】接口，按接口语义给出精准候选参数，
而非暴力遍历 38 个通用参数。请求间隔默认 3 秒，避免触发风控。

绝不触碰写操作接口（collect/like/block/delete/...），
因为试参会真实改变账号状态。

用法：
    python infer_params.py            # 默认 3 秒间隔
    python infer_params.py 5          # 自定义间隔秒数
"""
import io, json, os, ssl, sys, time, urllib.parse, urllib.request, urllib.error

if __name__ != "__main__":                      # 被导入时不重复包装 stdout
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
else:
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.abspath(os.path.join(HERE, "..", "out"))
sys.path.insert(0, HERE)
from bogus_bridge import BogusSigner

SEC = "MS4wLjABAAAAGuWZCPfCWiYLUsCYB5o4rpYeYXr4XaxgcrRn71oPq_A"
AID = "7466446546190276900"

BASE = "https://www.douyin.com"
CTX = ssl.create_default_context(); CTX.check_hostname = False; CTX.verify_mode = ssl.CERT_NONE
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/138.0.0.0 Safari/537.36")
COMMON = {"aid": "6383", "channel": "channel_pc_web", "pc_client_type": "2",
          "pc_libra_divert": "Windows", "version_code": "170400", "version_name": "17.4.0",
          "cookie_enabled": "true", "screen_width": "1707", "screen_height": "1067",
          "browser_language": "zh-CN", "browser_platform": "Win32", "browser_name": "Chrome",
          "browser_version": "138.0.0.0", "browser_online": "true", "engine_name": "Blink",
          "engine_version": "138.0.0.0", "os_name": "Windows", "os_version": "10",
          "cpu_core_num": "20", "device_memory": "31", "platform": "PC", "downlink": "10",
          "effective_type": "4g", "round_trip_time": "50",
          "webid": "7630150606146504226", "device_platform": "webapp"}

# 定向候选：每个接口只给语义上相关的 3-5 个参数
PLAN = [
    ("/aweme/v1/web/comment/list/", [
        ("aweme_id", AID), ("cursor", "0"), ("count", "20"), ("item_id", AID)]),
    ("/aweme/v1/web/series/list/", [
        ("sec_user_id", SEC), ("cursor", "0"), ("count", "20")]),
    ("/aweme/v1/web/series/detail/", [
        ("series_id", "0"), ("cursor", "0"), ("count", "20")]),
    ("/aweme/v1/web/series/aweme/", [
        ("series_id", "0"), ("cursor", "0"), ("count", "20"), ("sec_user_id", SEC)]),
    ("/aweme/v1/web/mix/recommend/", [
        ("sec_user_id", SEC), ("cursor", "0"), ("count", "20"), ("mix_id", "0")]),
    ("/aweme/v1/web/music/listcollection/", [
        ("cursor", "0"), ("count", "20"), ("sec_user_id", SEC)]),
    ("/aweme/v1/web/danmaku/list/", [
        ("item_id", AID), ("danmaku_type", "1"), ("cursor", "0"), ("count", "20")]),
    ("/aweme/v1/web/user/profile/scene/", [
        ("sec_user_id", SEC), ("scene", "0"), ("cursor", "0")]),
    ("/aweme/v1/web/lvideo/query/album/history/", [
        ("cursor", "0"), ("count", "20"), ("album_id", "0")]),
    ("/aweme/v1/web/ad/hotspot/", [
        ("cursor", "0"), ("count", "20"), ("type", "0"), ("detail_list", "1")]),
    ("/aweme/v1/web/activity/task/", [
        ("cursor", "0"), ("count", "20"), ("task_id", "0")]),
    ("/aweme/v1/web/query/account/type/", [
        ("sec_user_id", SEC), ("uid", SEC)]),
    ("/aweme/v1/web/brand/ad/impression/", [
        ("cursor", "0"), ("count", "20"), ("brand_id", "0")]),
]

# 明确禁碰的写操作路径（保险丝）
FORBIDDEN = ("/collect", "/cancel", "/delete", "/remove", "/clear", "/block",
             "/digg", "/like", "/publish", "/create", "/update", "/commit",
             "/receive", "/submit", "/upload", "/edit")


def load_hdr():
    C = json.load(open(os.path.join(OUT, "cookie_parsed.json"), encoding="utf-8"))
    U = json.load(open(os.path.join(OUT, "real_urls.json"), encoding="utf-8"))
    COMMON["uifid"] = max((v for r in U.values()
                           for v in r.get("query", {}).get("uifid", [])), key=len, default="")
    return {"User-Agent": UA, "Referer": BASE + "/", "Origin": BASE,
            "Cookie": "; ".join("%s=%s" % (k, v) for k, v in C.items()),
            "Accept": "application/json, text/plain, */*",
            "x-tt-passport-csrf-token": C.get("passport_csrf_token", "")}


SG = None


def call(hdr, path, extra=None):
    global SG
    if any(f in path for f in FORBIDDEN):
        raise RuntimeError("拒绝执行写操作: " + path)
    q = dict(COMMON)
    if extra:
        q.update(extra)
    qs = urllib.parse.urlencode(q, safe="|")
    s = SG.sign(qs)
    h = dict(hdr)
    h["X-Bogus"] = s["X-Bogus"]
    h["X-MS-STUB"] = s["msStub"]
    url = BASE + path + "?" + qs + "&a_bogus=" + urllib.parse.quote(s["X-Bogus"], safe="")
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=h),
                                    timeout=15, context=CTX) as r:
            b = r.read()
            try:
                j = json.loads(b.decode("utf-8", "replace"))
                return {"sc": j.get("status_code"), "bytes": len(b),
                        "msg": str(j.get("status_msg") or "")[:34]}
            except Exception:
                return {"sc": None, "bytes": len(b), "msg": "NONJSON"}
    except urllib.error.HTTPError as e:
        t = e.read()[:80].decode("utf-8", "replace")
        if "ArgusSecurity" in t:
            return {"sc": "ARGUS", "bytes": 0, "msg": "Argus"}
        if "Unsupported path" in t:
            return {"sc": "NO_PATH", "bytes": 0, "msg": "Janus无路由"}
        return {"sc": e.code, "bytes": 0, "msg": t.strip()[:34]}
    except Exception as e:
        return {"sc": "EXC", "bytes": 0, "msg": str(e)[:30]}


def main():
    global SG
    delay = float(sys.argv[1]) if len(sys.argv) > 1 else 3.0
    hdr = load_hdr()
    SG = BogusSigner()
    print("=" * 84)
    print("定向参数推断  只读接口 %d 条  间隔 %.1fs  总请求约 %d"
          % (len(PLAN), delay, sum(len(c) + 1 for _, c in PLAN)))
    print("=" * 84)
    total = sum(len(c) + 1 for _, c in PLAN)
    done = 0
    t0 = time.time()
    results = []

    for path, cands in PLAN:
        base = call(hdr, path)
        done += 1
        print("\n【%s】" % path)
        print("   裸请求        sc=%-6s %s" % (base["sc"], base["msg"]))
        time.sleep(delay)

        if base["sc"] == 0:
            print("   → 已可直接调用，无需参数")
            results.append({"path": path, "verdict": "no_param_needed", "result": base})
            continue
        if base["sc"] in ("NO_PATH", "ARGUS"):
            print("   → 跳过（路由不存在 / Argus 拦截）")
            results.append({"path": path, "verdict": "skip", "result": base})
            continue

        # 逐个试，累加式（从少到多），命中即停
        acc, hits = {}, {}
        for name, val in cands:
            acc[name] = val
            r = call(hdr, path, acc)
            done += 1
            changed = (r["sc"] != base["sc"])
            mark = "★变化" if changed else "  同"
            print("   +%-16s sc=%-6s %-8s %s" % (name, r["sc"], mark, r["msg"]))
            if changed:
                hits = dict(acc)
                break
            time.sleep(delay)

        if hits:
            print("   → 命中参数: %s" % json.dumps(hits, ensure_ascii=False))
            results.append({"path": path, "verdict": "params_found", "params": hits,
                            "result": call(hdr, path, hits)})
        else:
            print("   → 候选参数均无效（可能需真实业务 ID）")
            results.append({"path": path, "verdict": "no_candidate_worked"})
        time.sleep(delay)

    SG.close()
    el = time.time() - t0
    print("\n" + "=" * 84)
    ok = sum(1 for r in results if r["verdict"] in ("no_param_needed", "params_found"))
    print("完成：%d 条接口解决 / %d 条  用时 %.0fs / 请求 %d 次"
          % (ok, len(results), el, done))
    print("=" * 84)
    for r in results:
        if r["verdict"] == "params_found":
            print("  ✅ %-46s %s" % (r["path"][-46:], json.dumps(r["params"], ensure_ascii=False)))
        elif r["verdict"] == "no_param_needed":
            print("  ✅ %-46s 直接可调" % r["path"][-46:])
    json.dump(results, open(os.path.join(OUT, "infer_params.json"), "w", encoding="utf-8"),
              ensure_ascii=False, indent=1)
    print("\n-> out/infer_params.json")


if __name__ == "__main__":
    main()