"""
第二轮参数推断：使用真实业务 ID
=================================
第一轮拿不到参数的接口，改用 harvest_ids.py 从 feed/profile 采集到的
真实 mix_id / music_id / aweme_id 重试。仍然只读、限速。

用法：python infer_params2.py [间隔秒]
"""
import io, json, os, ssl, sys, time, urllib.parse, urllib.request, urllib.error

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.abspath(os.path.join(HERE, "..", "out"))
sys.path.insert(0, HERE)
from infer_params import (load_hdr, call, FORBIDDEN, COMMON)   # 复用
import infer_params as IP

SEC = "MS4wLjABAAAAGuWZCPfCWiYLUsCYB5o4rpYeYXr4XaxgcrRn71oPq_A"


def build_plan(ids):
    a0 = (ids.get("aweme_id") or ["0"])[0]
    m0 = (ids.get("mix_id") or ["0"])[0]
    u0 = (ids.get("music_id") or ["0"])[0]
    al = (ids.get("album_id") or ["0"])[0]
    plan = [
        ("/aweme/v1/web/mix/recommend/", [
            {"mix_id": m0, "sec_user_id": SEC, "cursor": 0, "count": 20},
            {"mix_id": m0, "cursor": 0, "count": 20},
            {"sec_user_id": SEC, "mix_id": m0, "type": 0},
        ]),
        ("/aweme/v1/web/series/aweme/", [
            {"series_id": 0, "cursor": 0, "count": 20},
            {"series_id": 0, "sec_user_id": SEC, "cursor": 0, "count": 20},
        ]),
        ("/aweme/v1/web/danmaku/list/", [
            {"item_id": a0, "danmaku_type": 1, "cursor": 0, "count": 20},
            {"item_id": a0, "cursor": 0, "count": 20},
            {"item_id": a0, "danmaku_type": 2, "cursor": 0, "count": 20},
            {"aweme_id": a0, "danmaku_type": 1, "cursor": 0, "count": 20},
        ]),
        ("/aweme/v1/web/user/profile/scene/", [
            {"sec_user_id": SEC, "scene": "home", "cursor": 0},
            {"sec_user_id": SEC, "scene": "1", "cursor": 0, "count": 20},
            {"sec_user_id": SEC, "cursor": 0, "count": 20},
        ]),
        ("/aweme/v1/web/query/account/type/", [
            {"uid": "78385063547"}, {"uid": "78385063547", "sec_user_id": SEC},
        ]),
        ("/aweme/v1/web/ad/hotspot/", [
            {"type": 1, "cursor": 0, "count": 20},
            {"cursor": 0, "count": 20, "city": "1", "district": "1"},
            {"aweme_id": a0},
        ]),
        ("/aweme/v1/web/activity/task/", [
            {"activity_id": "0"}, {"task_type": "1"},
            {"cursor": 0, "count": 20, "activity_id": "0", "task_type": "1"},
        ]),
        ("/aweme/v1/web/brand/ad/impression/", [
            {"brand_id": "0"}, {"impr_id": (ids.get("impr_id") or ["0"])[0]},
        ]),
        ("/aweme/v1/web/music/listcollection/", [
            {"music_id": u0, "cursor": 0, "count": 20},
        ]),
    ]
    return plan


def main():
    delay = float(sys.argv[1]) if len(sys.argv) > 1 else 3.0
    ids = json.load(open(os.path.join(OUT, "real_ids.json"), encoding="utf-8"))
    print("可用真实 ID: aweme=%s mix=%s music=%s"
          % (ids.get("aweme_id", ["-"])[:1], ids.get("mix_id", ["-"])[:1],
             ids.get("music_id", ["-"])[:1]))
    hdr = load_hdr()
    IP.SG = IP.BogusSigner() if hasattr(IP, "BogusSigner") else None
    import bogus_bridge
    bogus_bridge.SG = IP.SG = bogus_bridge.BogusSigner()

    plan = build_plan(ids)
    print("\n" + "=" * 80)
    print("第二轮：真实 ID 试参  %d 条接口  间隔 %.1fs" % (len(plan), delay))
    print("=" * 80)
    results = []
    for path, combos in plan:
        if any(f in path for f in FORBIDDEN):
            print("\n【%s】跳过（写操作）" % path); continue
        base = IP.call(hdr, path)
        print("\n【%s】裸请求 sc=%s %s" % (path, base["sc"], base["msg"]))
        time.sleep(delay)
        hit = None
        for i, combo in enumerate(combos):
            r = IP.call(hdr, path, combo)
            star = "★" if r["sc"] == 0 else ("~" if r["sc"] != base["sc"] else " ")
            print("   方案%d %-6s sc=%-6s %s" % (i + 1, star, r["sc"], r["msg"]))
            if r["sc"] == 0:
                hit = combo
                print("   → 成功: %s" % json.dumps(combo, ensure_ascii=False))
                break
            time.sleep(delay)
        results.append({"path": path, "params": hit, "result": r, "base": base})
        time.sleep(delay)

    bogus_bridge.SG.close()
    ok = [r for r in results if r["params"]]
    print("\n" + "=" * 80)
    print("第二轮成功 %d / %d" % (len(ok), len(results)))
    for r in ok:
        print("  ✅ %-44s %s" % (r["path"][-44:], json.dumps(r["params"], ensure_ascii=False)))
    json.dump(results, open(os.path.join(OUT, "infer_params2.json"), "w", encoding="utf-8"),
              ensure_ascii=False, indent=1)
    print("\n-> out/infer_params2.json")


if __name__ == "__main__":
    main()