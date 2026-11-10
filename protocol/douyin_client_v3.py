"""抖音 PC 协议客户端 v3 —— 最终版（纯 HTTP，零浏览器 / 零 CDP）

会话来源：从本机抖音客户端进程内存提取的完整 Cookie 头（71 项）+ uifid。
签名需求：实测 detail/search/feed 等业务接口【均不需要 a_bogus】，
          早期 403 是因路径错误（aweme/detail 不存在，实为 multi/aweme/detail）。
"""
import json, os, ssl, time, urllib.error, urllib.parse, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "..", "out")
BASE = "https://www.douyin.com"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/138.0.0.0 Safari/537.36")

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

SEC_UID = "MS4wLjABAAAAGuWZCPfCWiYLUsCYB5o4rpYeYXr4XaxgcrRn71oPq_A"
IID = "MS4wLjABAAAANwkJuWIRFOzg5uCpDRpMj4OX-QryoDgn-yYlXQnRwQQ"


class DouyinClient:
    def __init__(self, verbose=True):
        self.c = json.load(open(os.path.join(OUT, "cookie_parsed.json"), encoding="utf-8"))
        u = ""
        p = os.path.join(OUT, "real_urls.json")
        if os.path.exists(p):
            for path, r in json.load(open(p, encoding="utf-8")).items():
                for v in r.get("query", {}).get("uifid", []):
                    if len(v) > len(u):
                        u = v
        self.uifid = u
        self.verbose = verbose
        self.ctx = ssl.create_default_context()
        self.ctx.check_hostname = False
        self.ctx.verify_mode = ssl.CERT_NONE
        self.stats = {"ok": 0, "http4xx": 0, "sc_err": 0, "exc": 0}

    @property
    def cookie(self):
        return "; ".join("%s=%s" % (k, v) for k, v in self.c.items())

    def request(self, path, extra=None, method="GET", body=None, label=None):
        q = dict(COMMON)
        if self.uifid:
            q["uifid"] = self.uifid
        if extra:
            q.update(extra)
        qs = urllib.parse.urlencode(q, safe="|")
        url = BASE + path + ("&" if "?" in path else "?") + qs
        h = {
            "User-Agent": UA, "Referer": BASE + "/", "Origin": BASE,
            "Cookie": self.cookie,
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "zh-CN,zh;q=0.9",
            "sec-fetch-dest": "empty", "sec-fetch-mode": "cors",
            "sec-fetch-site": "same-origin",
        }
        if self.c.get("passport_csrf_token"):
            h["x-tt-passport-csrf-token"] = self.c["passport_csrf_token"]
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
                    print("  %s %-38s sc=%-5s %8dB %s" % (
                        "OK " if sc == 0 else "ERR", tag[:38], sc, len(raw),
                        "" if sc == 0 else str(j.get("status_msg") or "")[:40]))
                return j
        except urllib.error.HTTPError as e:
            t = e.read()[:110].decode("utf-8", "replace")
            self.stats["http4xx"] += 1
            if self.verbose:
                print("  %-4s %-38s %s" % (e.code, tag[:38], t[:56]))
            return {"status_code": -e.code, "error": t}
        except Exception as e:
            self.stats["exc"] += 1
            if self.verbose:
                print("  EXC  %-38s %s" % (tag[:38], e))
            return {"status_code": -1, "error": str(e)}

    # ---------- 已验证接口 ----------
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

    def app_installed(self):
        return self.request("/aweme/v1/web/app/installed/")

    def im_feedback_entrance(self):
        return self.request("/aweme/v1/web/im/get/online_feedback/entrance/")

    def login_strategy(self):
        return self.request("/passport/general/login_guiding_strategy/")


def selftest():
    c = DouyinClient()
    print("=" * 78)
    print("抖音协议客户端 v3   cookies=%d  uifid=%d chars" % (len(c.c), len(c.uifid)))
    print("=" * 78)

    print("\n【核心内容】")
    r = c.detail("7466446546190276900")
    a = r.get("aweme_detail") or r.get("aweme_details") or []
    if isinstance(a, list) and a:
        a = a[0].get("aweme_info", a[0])
    if isinstance(a, dict) and a:
        print("      视频 %s | %s | 点赞 %s" % (
            a.get("aweme_id"), (a.get("desc") or "")[:26],
            (a.get("statistics") or {}).get("digg_count")))
    time.sleep(0.5)
    r = c.search("\u6296\u97f3")
    d = r.get("data")
    print("      搜索命中 %s 条" % (len(d) if isinstance(d, list) else "obj"))
    time.sleep(0.5)
    r = c.feed(10)
    print("      信息流 %d B" % len(json.dumps(r, ensure_ascii=False)))
    time.sleep(0.5)
    r = c.profile()
    u = r.get("user") or {}
    print("      主页 nickname=%s uid=%s secUid=%s" % (
        u.get("nickname"), u.get("uid"), (u.get("sec_uid") or "")[:26]))
    time.sleep(0.5)
    r = c.hot_search()
    wl = (r.get("data") or {}).get("word_list") or []
    print("      热搜前3: %s" % [w.get("word") for w in wl[:3]])

    print("\n【账号 / IM / 配置】")
    for fn, name in [(c.notice_count, "notice_count"), (c.user_settings, "user_settings"),
                     (c.im_active_status, "im_active_status"),
                     (c.page_turn_offline, "page_turn_offline"),
                     (c.app_installed, "app_installed"),
                     (c.im_feedback_entrance, "im_feedback_entrance"),
                     (c.login_strategy, "login_strategy"),
                     (c.ab_params, "ab_params")]:
        fn(); time.sleep(0.45)

    print("\n统计: %s" % c.stats)


if __name__ == "__main__":
    selftest()