"""抖音协议客户端 v2 —— 使用从客户端内存提取的完整真实 Cookie 头"""
import json, ssl, time, urllib.error, urllib.parse, urllib.request, os

BASE = "https://www.douyin.com"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/138.0.0.0 Safari/537.36")
HERE = os.path.dirname(os.path.abspath(__file__))
COOKIE_JSON = os.path.join(HERE, "..", "out", "cookie_parsed.json")

COMMON = {
    "device_platform": "web_pc", "aid": "6383", "channel": "channel_pc_web",
    "pc_client_type": "2", "pc_libra_divert": "Windows",
    "update_version_code": "807000", "support_h265": "1", "support_dash": "1",
    "version_code": "190500", "version_name": "19.5.0",
    "cookie_enabled": "true", "screen_width": "1707", "screen_height": "1067",
    "browser_language": "zh-CN", "browser_platform": "Win32",
    "browser_name": "Chrome", "browser_version": "138.0.0.0",
    "browser_online": "true", "engine_name": "Blink", "engine_version": "138.0.0.0",
    "os_name": "Windows", "os_version": "10", "cpu_core_num": "20",
    "device_memory": "31", "platform": "PC", "downlink": "10",
    "effective_type": "4g", "round_trip_time": "50",
}

SEC_UID = "MS4wLjABAAAAGuWZCPfCWiYLUsCYB5o4rpYeYXr4XaxgcrRn71oPq_A"
IID = "MS4wLjABAAAANwkJuWIRFOzg5uCpDRpMj4OX-QryoDgn-yYlXQnRwQQ"


class DouyinClient:
    def __init__(self, cookie_json=COOKIE_JSON, verbose=True):
        self.c = json.load(open(cookie_json, encoding="utf-8"))
        self.verbose = verbose
        self.ctx = ssl.create_default_context()
        self.ctx.check_hostname = False
        self.ctx.verify_mode = ssl.CERT_NONE
        self.stats = {"ok": 0, "uifid": 0, "login": 0, "path": 0, "err": 0}
        self.webid = None
        for k, v in self.c.items():
            if k == "ttwid":
                pass
        # webid 从 s_v_web_id/registry 已知值
        self.webid = "7630150606146504226"

    def cookie(self):
        return "; ".join("%s=%s" % (k, v) for k, v in self.c.items())

    def request(self, path, extra=None, method="GET", body=None, label=""):
        q = dict(COMMON)
        q["webid"] = self.webid
        if extra:
            q.update(extra)
        qs = urllib.parse.urlencode(q, safe="|")
        url = BASE + path + ("&" if "?" in path else "?") + qs
        hdrs = {
            "User-Agent": UA, "Referer": BASE + "/", "Origin": BASE,
            "Cookie": self.cookie(),
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "zh-CN,zh;q=0.9",
            "sec-fetch-dest": "empty", "sec-fetch-mode": "cors",
            "sec-fetch-site": "same-origin",
        }
        cs = self.c.get("passport_csrf_token")
        if cs:
            hdrs["x-tt-passport-csrf-token"] = cs
        data = None
        if method == "POST":
            hdrs["Content-Type"] = "application/json;charset=UTF-8"
            data = json.dumps(body or {}, ensure_ascii=False).encode()
        try:
            with urllib.request.urlopen(
                    urllib.request.Request(url, headers=hdrs, data=data, method=method),
                    timeout=22, context=self.ctx) as r:
                raw = r.read()
                j = json.loads(raw.decode("utf-8", "replace"))
                sc = j.get("status_code")
                self._cls(sc, raw)
                if self.verbose:
                    note = "" if sc == 0 else str(j.get("status_msg") or "")[:56]
                    print("  %s %-42s sc=%-6s %8dB %s" % (
                        "OK " if sc == 0 else "ERR", (label or path)[:42], sc, len(raw), note))
                return j
        except urllib.error.HTTPError as e:
            t = e.read()[:160].decode("utf-8", "replace")
            self._cls(-e.code, t.encode())
            if self.verbose:
                print("  HTTP%-3d %-42s %s" % (e.code, (label or path)[:42], t[:64]))
            return {"status_code": -e.code, "error": t}
        except Exception as e:
            self.stats["err"] += 1
            if self.verbose:
                print("  EXC  %-42s %s" % (label or path, e))
            return {"status_code": -1, "error": str(e)}

    def _cls(self, sc, raw):
        t = raw[:300].decode("utf-8", "replace")
        if sc == 0:
            self.stats["ok"] += 1
        elif "ArgusSecurityPlugin" in t or "Uifid" in t:
            self.stats["uifid"] += 1
        elif sc in (2483, 8, 8, 2154) or "登录" in t:
            self.stats["login"] += 1
        elif "Unsupported path" in t:
            self.stats["path"] += 1

    # 便捷方法
    def detail(self, aid):
        return self.request("/aweme/v1/web/aweme/detail/", {"aweme_id": str(aid)}, label="detail")

    def post(self, sec=SEC_UID, n=20, cur=0):
        return self.request("/aweme/v1/web/aweme/post/",
                            {"sec_user_id": sec, "max_cursor": cur, "count": n, "locate_query": "false",
                             "show_live_replay_strategy": 1, "need_time_list": 1, "time_list_query": 0,
                             "whale_cut_token": "", "cut_version": "1", "count": n},
                            label="user post")

    def favorite(self, n=20, cur=0):
        return self.request("/aweme/v1/web/aweme/favorite/",
                            {"max_cursor": cur, "count": n, "locate_query": "false",
                             "show_live_replay_strategy": 1, "need_time_list": 1, "time_list_query": 0},
                            label="favorite")

    def search(self, kw, offset=0, n=20):
        return self.request("/aweme/v1/web/general/search/single/",
                            {"keyword": kw, "offset": offset, "count": n, "search_source": "normal_search",
                             "query_correct_type": 1, "is_filter_search": 0, "from_group_id": "", "offset": offset},
                            label="search")

    def comment(self, aid, n=20, cur=0):
        return self.request("/aweme/v1/web/comment/list/",
                            {"aweme_id": str(aid), "cursor": cur, "count": n, "item_type": 0},
                            label="comments")

    def feed(self, n=20):
        return self.request("/aweme/v1/web/tab/feed/", {"count": n}, label="feed")

    def profile(self, sec=SEC_UID):
        return self.request("/aweme/v1/web/user/profile/other/", {"sec_user_id": sec}, label="profile")

    def hot(self):
        return self.request("/aweme/v1/web/hot/search/list/", {"detail_list": "1"}, label="hot search")

    def notice_count(self):
        return self.request("/aweme/v1/web/notice/count/", {}, label="notice count")


if __name__ == "__main__":
    c = DouyinClient()
    print("cookies=%d  UIFID_len=%d  s_v_web_id=%s" % (
        len(c.c), len(c.c.get("UIFID", "")), c.c.get("s_v_web_id", "")[:44]))
    print("\n=== 全接口复测（真实会话） ===")
    r = c.detail("7466446546190276900")
    if r.get("status_code") == 0:
        a = r.get("aweme_detail") or {}
        print("     detail: desc=%s  author=%s  stats=%s" % (
            (a.get("desc") or "")[:34], ((a.get("author") or {}).get("nickname") or "")[:16],
            a.get("statistics")))
    time.sleep(0.7); c.post()
    time.sleep(0.7); c.favorite()
    time.sleep(0.7); r = c.search("\u6296\u97f3")
    if r.get("status_code") == 0:
        d = r.get("data")
        print("     search results=%s" % (len(d) if isinstance(d, list) else "obj"))
    time.sleep(0.7); c.comment("7466446546190276900")
    time.sleep(0.7); c.feed(10)
    time.sleep(0.7); c.profile()
    time.sleep(0.7); c.hot()
    time.sleep(0.7); c.notice_count()
    print("\n统计: %s" % c.stats)