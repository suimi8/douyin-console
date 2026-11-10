"""
抖音 PC 协议客户端 v4 —— 含 a_bogus / X-Bogus 签名
==================================================
纯 HTTP + 本地 Node 签名器（运行原版 mssdk SDK 字节码）。
不使用浏览器、不使用 CDP。

签名来源：lf-c-flwb.bytetos.com/obj/rc-client-security/c-webmssdk/1.0.0.53/webmssdk.es5.js
算法：payload(N) + XOR校验 → random salt → RC4 → base64
详见 docs/a_bogus_复刻.md
"""
import json, os, ssl, sys, time, urllib.error, urllib.parse, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from bogus_bridge import BogusSigner, ms_stub          # noqa: E402

OUT = os.path.join(HERE, "..", "out")
BASE = "https://www.douyin.com"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/138.0.0.0 Safari/537.36")
SEC_UID = "MS4wLjABAAAAGuWZCPfCWiYLUsCYB5o4rpYeYXr4XaxgcrRn71oPq_A"

COMMON = {
    "aid": "6383", "channel": "channel_pc_web", "pc_client_type": "2",
    "pc_libra_divert": "Windows", "version_code": "170400", "version_name": "17.4.0",
    "cookie_enabled": "true", "screen_width": "1707", "screen_height": "1067",
    "browser_language": "zh-CN", "browser_platform": "Win32", "browser_name": "Chrome",
    "browser_version": "138.0.0.0", "browser_online": "true", "engine_name": "Blink",
    "engine_version": "138.0.0.0", "os_name": "Windows", "os_version": "10",
    "cpu_core_num": "20", "device_memory": "31", "platform": "PC", "downlink": "10",
    "effective_type": "4g", "round_trip_time": "50",
    "webid": "7630150606146504226", "device_platform": "webapp",
}


def _load(name, default=None):
    p = os.path.join(OUT, name)
    if os.path.exists(p):
        return json.load(open(p, encoding="utf-8"))
    return default


class DouyinClient:
    def __init__(self, sign=True, verbose=True):
        self.c = _load("cookie_parsed.json", {})
        u = ""
        for p, r in (_load("real_urls.json", {}) or {}).items():
            for v in r.get("query", {}).get("uifid", []):
                if len(v) > len(u):
                    u = v
        self.uifid = u
        self.verbose = verbose
        self.ctx = ssl.create_default_context()
        self.ctx.check_hostname = False
        self.ctx.verify_mode = ssl.CERT_NONE
        self.signer = None
        if sign:
            self.signer = BogusSigner()      # 常驻 Node，0.07s 初始化
        self.stats = {"ok": 0, "http_err": 0, "sc_err": 0, "exc": 0}

    @property
    def cookie(self):
        return "; ".join("%s=%s" % (k, v) for k, v in self.c.items())

    def request(self, path, extra=None, method="GET", body=None, label=None, sign=True):
        q = dict(COMMON)
        if self.uifid:
            q["uifid"] = self.uifid
        if extra:
            q.update(extra)
        qs = urllib.parse.urlencode(q, safe="|")

        h = {"User-Agent": UA, "Referer": BASE + "/", "Origin": BASE,
             "Cookie": self.cookie, "Accept": "application/json, text/plain, */*",
             "Accept-Language": "zh-CN,zh;q=0.9",
             "sec-fetch-dest": "empty", "sec-fetch-mode": "cors", "sec-fetch-site": "same-origin"}
        if self.c.get("passport_csrf_token"):
            h["x-tt-passport-csrf-token"] = self.c["passport_csrf_token"]

        if sign and self.signer is not None:
            sig = self.signer.sign(qs)
            h["X-Bogus"] = sig["X-Bogus"]
            h["X-MS-STUB"] = sig["msStub"]
            h["X-SS-STUB"] = sig["msStub"]
            qs = qs + "&a_bogus=" + urllib.parse.quote(sig["X-Bogus"], safe="")

        url = BASE + path + ("&" if "?" in path else "?") + qs
        data = None
        if method == "POST":
            h["Content-Type"] = "application/json;charset=UTF-8"
            data = json.dumps(body or {}, ensure_ascii=False).encode()

        tag = label or path
        try:
            with urllib.request.urlopen(
                    urllib.request.Request(url, headers=h, data=data, method=method),
                    timeout=22, context=self.ctx) as r:
                raw = r.read()
                j = json.loads(raw.decode("utf-8", "replace"))
                sc = j.get("status_code")
                self.stats["ok" if sc == 0 else "sc_err"] += 1
                if self.verbose:
                    print("  %s %-36s sc=%-5s %8dB%s" % (
                        "OK " if sc == 0 else "ERR", tag[:36], sc, len(raw),
                        "" if sc == 0 else " " + str(j.get("status_msg") or "")[:38]))
                return j
        except urllib.error.HTTPError as e:
            t = e.read()[:110].decode("utf-8", "replace")
            self.stats["http_err"] += 1
            if self.verbose:
                print("  %-4s %-36s %s" % (e.code, tag[:36], t[:52]))
            return {"status_code": -e.code, "error": t}
        except Exception as e:
            self.stats["exc"] += 1
            if self.verbose:
                print("  EXC  %-36s %s" % (tag[:36], e))
            return {"status_code": -1, "error": str(e)}

    # ---------- 接口 ----------
    def detail(self, aweme_id):
        return self.request("/aweme/v1/web/multi/aweme/detail/", {"aweme_id": str(aweme_id)})

    def search(self, kw, offset=0, n=20):
        return self.request("/aweme/v1/web/general/search/single/",
                            {"keyword": kw, "offset": offset, "count": n,
                             "search_source": "normal_search", "query_correct_type": 1,
                             "is_filter_search": 0, "from_group_id": ""})

    def feed(self, n=20):
        return self.request("/aweme/v1/web/tab/feed/", {"count": n})

    def profile(self, sec=SEC_UID):
        return self.request("/aweme/v1/web/user/profile/other/", {"sec_user_id": sec})

    def hot_search(self):
        return self.request("/aweme/v1/web/hot/search/list/", {"detail_list": "1"})

    def ab_params(self):
        return self.request("/aweme/v1/web/ab/params/")

    def notice_count(self):
        return self.request("/aweme/v1/web/notice/count/")

    def user_settings(self):
        return self.request("/aweme/v1/web/user/settings/")

    def im_active_status(self):
        return self.request("/aweme/v1/web/im/user/active/status/")

    def page_turn_offline(self):
        return self.request("/aweme/v1/web/page/turn/offline")

    def close(self):
        if self.signer:
            self.signer.close()
            self.signer = None


def selftest():
    import time
    print("=" * 74)
    print("抖音协议客户端 v4  cookies=%d  uifid=%d  signer=%s" % (
        len(DouyinClient.__init__.__doc__ or "") and 0 or len(_load("cookie_parsed.json", {})), 0, "on"))
    print("=" * 74)
    t0 = time.time()
    c = DouyinClient(sign=True)
    print("签名器就绪 %.2fs\n" % (time.time() - t0))

    print("【核心内容】")
    r = c.detail("7466446546190276900")
    a = r.get("aweme_detail") or []
    if isinstance(a, list) and a:
        a = a[0].get("aweme_info", a[0])
    if isinstance(a, dict) and a:
        print("      详情 %s | %s" % (a.get("aweme_id"), (a.get("desc") or "")[:26]))
    time.sleep(0.4); c.feed(10)
    time.sleep(0.4); r = c.search("抖音")
    d = r.get("data") if isinstance(r.get("data"), list) else None
    if d:
        print("      搜索命中 %d 条" % len(d))
    time.sleep(0.4); r = c.profile()
    u = r.get("user") or {}
    print("      主页 %s / uid=%s" % (u.get("nickname"), u.get("uid")))
    time.sleep(0.4); r = c.hot_search()
    wl = (r.get("data") or {}).get("word_list") or []
    if wl:
        print("      热搜前3 %s" % [w.get("word") for w in wl[:3]])

    print("\n【账号 / 配置】")
    for f, n in [(c.notice_count, "notice_count"), (c.user_settings, "user_settings"),
                 (c.im_active_status, "im_active_status"),
                 (c.page_turn_offline, "page_turn_offline"),
                 (c.ab_params, "ab_params")]:
        f(); time.sleep(0.4)

    print("\n统计: %s" % c.stats)
    c.close()


if __name__ == "__main__":
    selftest()