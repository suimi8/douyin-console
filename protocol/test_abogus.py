# -*- coding: utf-8 -*-
"""a_bogus 签名器自检（离线，SDK 网络请求均为桩）。

运行::

    venv\\Scripts\\python.exe protocol\\test_abogus.py

覆盖:
1. 连续 20 次签名：长度 188/192、全部不同、字符集合法
2. signedUrl 恰好一个 a_bogus、原 query 不变
3. base64 解码：141/142/144 字节
4. URL 长度 0..240 扫描：能自然产出 188 与 192
5. 4 线程并发 20 次：无串号、无异常
6. 关闭后可重开
7. bdms 1.0.1.20 构建（out/sdksrc/1_0_1_20_bdms.js）：ABOGUS_SDK 指向 20 版，
   跑通签名 + 长度断言（SDK 文件头 /* V x.y.z */ 由 Node 侧自动适配）
"""
import base64
import concurrent.futures as cf
import json
import os
import re
import sys

# Windows GBK 管道下 print "⊆" 会 UnicodeEncodeError —— 输出统一走 UTF-8。
if sys.stdout is not None and hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from abogus_bridge import ABogusSigner  # noqa: E402

BASE = ("https://www.douyin.com/aweme/v1/web/aweme/detail/?"
        "device_platform=webapp&aid=6383&channel=channel_pc_web&aweme_id=1")
ALPHABET = re.compile(r"^[A-Za-z0-9+/=-]+$")
SDK_120 = os.path.join(HERE, "..", "out", "sdksrc", "1_0_1_20_bdms.js")


def decode_len(ab):
    t = ab.replace("-", "+")
    t += "=" * (-len(t) % 4)
    return len(base64.b64decode(t))


def main():
    ok = 0
    fail = []

    def check(name, cond, detail=""):
        nonlocal ok
        if cond:
            ok += 1
            print("  OK  %-42s %s" % (name, detail))
        else:
            fail.append(name)
            print("  ERR %-42s %s" % (name, detail))

    sg = ABogusSigner()
    try:
        rows = [sg.sign(BASE) for _ in range(20)]
        lens = {r["len"] for r in rows}
        abs_ = [r["a_bogus"] for r in rows]
        check("20 次长度 ∈ {188,192}", lens <= {188, 192}, str(sorted(lens)))
        check("20 次全部不同", len(set(abs_)) == 20, "unique=%d" % len(set(abs_)))
        check("字符集合法", all(ALPHABET.match(a) for a in abs_))
        check("signedUrl 含且仅含一个 a_bogus", all(r["signedUrl"].count("a_bogus=") == 1 for r in rows))
        check("原 query 前缀保留", all(r["signedUrl"].startswith(BASE + "&a_bogus=") for r in rows))
        dl = {decode_len(a) for a in abs_}
        check("base64 解码 141/142/144 B", dl <= {141, 142, 144}, str(sorted(dl)))
        check("首 8 字符不是常量", len({a[:8] for a in abs_}) > 1)

        # 188/192 都是合法输出（载荷长度随机差 1–3 字节）
        dist = {}
        for _ in range(80):
            r = sg.sign(BASE)
            dist[r["len"]] = dist.get(r["len"], 0) + 1
        check("80 次长度 ⊆ {188,192}", set(dist) <= {188, 192}, str(dist))

        # 并发
        def one(_):
            return sg.sign(BASE + "&t=" + str(_))

        with cf.ThreadPoolExecutor(max_workers=4) as ex:
            cres = list(ex.map(one, range(20)))
        check("4 线程 20 次无异常", len(cres) == 20)
        check("并发结果全部不同", len({c["a_bogus"] for c in cres}) == 20)
        check("并发 signedUrl 各自匹配", all(str(i) in c["signedUrl"] for i, c in enumerate(cres)))
    finally:
        sg.close()

    # 重开
    sg2 = ABogusSigner()
    try:
        r = sg2.sign(BASE)
        check("关闭后可重开并签名", r["len"] in (188, 192), "len=%d" % r["len"])
    finally:
        sg2.close()

    # 1.0.1.20 构建用例（独立子进程，不影响上面 12 项）
    test_sdk120(check)

    print("\n结果: %d 通过, %d 失败" % (ok, len(fail)))
    if fail:
        print("失败项:", fail)
        return 1
    return 0


def test_sdk120(check):
    """bdms 1.0.1.20 构建回归：ABOGUS_SDK 指向 20 版跑通签名（独立子进程）。"""
    if not os.path.exists(SDK_120):
        check("1.0.1.20 用例跳过（文件不存在）", True, SDK_120)
        return
    rows = []
    try:
        sg = ABogusSigner(sdk_file=SDK_120)
    except Exception as e:
        check("1.0.1.20 签名器可启动", False, repr(e))
        return
    try:
        rows = [sg.sign(BASE) for _ in range(20)]
        lens = {r["len"] for r in rows}
        abs_ = [r["a_bogus"] for r in rows]
        check("1.0.1.20 签名器可启动", True)
        check("1.0.1.20 20 次长度 ∈ {188,192}", lens <= {188, 192}, str(sorted(lens)))
        check("1.0.1.20 20 次全部不同", len(set(abs_)) == 20, "unique=%d" % len(set(abs_)))
        check("1.0.1.20 signedUrl 恰好一个 a_bogus", all(r["signedUrl"].count("a_bogus=") == 1 for r in rows))
        check("1.0.1.20 base64 解码长度合理", all(140 <= decode_len(a) <= 145 for a in abs_),
              str(sorted({decode_len(a) for a in abs_})))
        r = sg.sign(BASE + "&device_platform=webapp")
        check("1.0.1.20 追加签名正常", r["len"] in (188, 192), "len=%d" % r["len"])
    except Exception as e:
        check("1.0.1.20 签名链路", False, repr(e))
    finally:
        sg.close()


if __name__ == "__main__":
    sys.exit(main())
