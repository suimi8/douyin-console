"""
抖音 PC 端协议客户端 (纯 HTTP，无浏览器 / 无 CDP)
=================================================
来源：E:\\douyin 8.7.0 逆向 + 实测验证

已实测 status_code=0 可用（仅需 webid + ttwid，无需 a_bogus）：
  /aweme/v1/web/ab/params/           AB 实验配置 (~1MB)
  /aweme/v1/web/tab/feed/            推荐信息流 (~260KB)
  /aweme/v1/web/user/profile/other/  用户主页 (~8KB)
  /aweme/v1/web/hot/search/list/     热搜榜 (~69KB)
  /aweme/v1/web/im/user/info/        IM 用户信息

受限接口（实测）：
  /aweme/v1/web/aweme/detail/  /aweme/v1/web/aweme/post/
      -> 403 "Blocked by ArgusSecurityPlugin Uifid Not Found"  (缺 UIFID cookie)
  /aweme/v1/web/general/search/single/
      -> status_code=2483 (需签名 a_bogus)
  大量路径 -> 404 "Unsupported path(Janus)" (路由网关拒绝，路径需重新核对)
"""
import json, ssl, time, urllib.error, urllib.parse, urllib.request

BASE = "https://www.douyin.com"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/138.0.0.0 Safari/537.36")

# ---- 从本机客户端提取的会话参数 (来源见 dump_state.py) ----
DEFAULT_SESSION = {
    "webid": "7630150606146504226",
    "ttwid": ("1|uFepjA_Pf0x3U7G1JKSVz3GyrvD0_FLIvnbovY_vJFA|1791478316|"
              "865af9a2efaeceed1ba9a8cede61fba56a4f515c2dd13a84baf6690888b4fb94"),
    "s_v_web_id": "7630150606146504226",
    "sec_uid": "MS4wLjABAAAAGuWZCPfCWiYLUsCYB5o4rpYeYXr4XaxgcrRn71oPq_A",
    "iid": "MS4wLjABAAAANwkJuWIRFOzg5uCpDRpMj4OX-QryoDgn-yYlXQnRwQQ",
    "uid": "78385063547",
}

# ---- 公共参数模板（逆向自 app.asar / 实测对齐） ----
COMMON_PARAMS = {
    "device_platform": "web_pc",
    "aid": "6383",
    "channel": "channel_pc_web",
    "pc_client_type": "1",
    "version_code": "190500",
    "version_name": "19.5.0",
    "cookie_enabled": "true",
    "screen_width": "1920",
    "screen_height": "1080",
    "browser_language": "zh-CN",
    "browser_platform": "Win32",
    "browser_name": "Chrome",
    "browser_version": "138.0.0.0",
    "browser_online": "true",
    "engine_name": "Blink",
    "engine_version": "138.0.0.0",
    "os_name": "Windows",
    "os_version": "10",
    "cpu_core_num": "8",
    "device_memory": "8",
    "platform": "PC",
    "downlink": "10",
    "effective_type": "4g",
    "round_trip_time": "50",
}


class DouyinClient:
    def __init__(self, session=None, timeout=20, verbose=True):
        self.s = dict(DEFAULT_SESSION)
        if session:
            self.s.update(session)
        self.ctx = ssl.create_default_context()
        self.ctx.check_hostname = False
        self.ctx.verify_mode = ssl.CERT_NONE
        self.timeout = timeout
        self.verbose = verbose
        self.stats = {"ok": 0, "blocked_uifid": 0, "need_sign": 0, "bad_path": 0, "err": 0}

    # ---------- 内部 ----------
    def cookie_header(self):
        order = ["ttwid", "s_v_web_id", "UIFID", "odin_tt", "msToken",
                 "sessionid", "sessionid_ss", "sid_tt", "sid_guard", "uid_tt",
                 "passport_csrf_token", "bp", "fp"]
        parts = []
        for k in order:
            v = self.s.get(k)
            if v:
                parts.append("%s=%s" % (k, v))
        for k, v in self.s.items():
            if k.startswith("extra_") and v:
                parts.append("%s=%s" % (k[6:], v))
        return "; ".join(parts)

    def build(self, path, extra=None, method="GET", body=None):
        q = dict(COMMON_PARAMS)
        q["webid"] = self.s["webid"]
        if extra:
            q.update(extra)
        qs = urllib.parse.urlencode(q, safe="|")
        sep = "&" if "?" in path else "?"
        url = BASE + path + sep + qs
        hdrs = {
            "User-Agent": UA,
            "Referer": BASE + "/",
            "Origin": BASE,
            "Cookie": self.cookie_header(),
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "zh-CN,zh;q=0.9",
            "sec-fetch-dest": "empty",
            "sec-fetch-mode": "cors",
            "sec-fetch-site": "same-origin",
        }
        data = None
        if method == "POST":
            hdrs["Content-Type"] = "application/json;charset=UTF-8"
            data = json.dumps(body or {}, ensure_ascii=False).encode("utf-8")
        return url, hdrs, data

    def request(self, path, extra=None, method="GET", body=None, raw=False):
        url, hdrs, data = self.build(path, extra, method, body)
        req = urllib.request.Request(url, headers=hdrs, data=data, method=method)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout, context=self.ctx) as r:
                rawb = r.read()
                self._set_cookie(r.headers.get("Set-Cookie"))
                try:
                    j = json.loads(rawb.decode("utf-8", "replace"))
                except Exception:
                    if raw:
                        return rawb
                    raise
                sc = j.get("status_code")
                if sc == 0:
                    self.stats["ok"] += 1
                else:
                    self._classify(sc, rawb)
                if self.verbose:
                    print("  [%s] %s sc=%s bytes=%d" % (
                        "OK " if sc == 0 else "ERR", path, sc, len(rawb)))
                return j if not raw else rawb
        except urllib.error.HTTPError as e:
            b = e.read()
            txt = b[:160].decode("utf-8", "replace")
            if e.code == 403 and "ArgusSecurityPlugin" in txt:
                self.stats["blocked_uifid"] += 1
            self.stats["err"] += 1
            if self.verbose:
                print("  [HTTP %d] %s :: %s" % (e.code, path, txt[:100]))
            return {"status_code": -e.code, "error": txt}
        except Exception as e:
            self.stats["err"] += 1
            if self.verbose:
                print("  [EXC] %s :: %s: %s" % (path, type(e).__name__, e))
            return {"status_code": -1, "error": str(e)}

    def _classify(self, sc, body):
        t = body[:400].decode("utf-8", "replace")
        if sc == 2483:
            self.stats["need_sign"] += 1
        elif "Unsupported path" in t:
            self.stats["bad_path"] += 1

    def _set_cookie(self, sc_hdr):
        if not sc_hdr:
            return
        for c in sc_hdr.split(","):
            kv = c.split(";")[0].strip()
            if "=" in kv:
                k, v = kv.split("=", 1)
                if k.strip():
                    self.s[k.strip()] = v.strip()

    # ---------- 已验证接口 ----------
    def ab_params(self):
        return self.request("/aweme/v1/web/ab/params/")

    def feed(self, count=20, **kw):
        e = {"count": count, "device_platform": "web_pc"}
        e.update(kw)
        return self.request("/aweme/v1/web/tab/feed/", e)

    def user_profile(self, sec_user_id=None):
        return self.request("/aweme/v1/web/user/profile/other/",
                            {"sec_user_id": sec_user_id or self.s["sec_uid"]})

    def hot_search(self, detail=1):
        return self.request("/aweme/v1/web/hot/search/list/",
                            {"detail_list": str(detail)})

    def im_user_info(self):
        return self.request("/aweme/v1/web/im/user/info/")

    # ---------- 受限接口（需 UIFID / 签名） ----------
    def aweme_detail(self, aweme_id):
        return self.request("/aweme/v1/web/aweme/detail/", {"aweme_id": str(aweme_id)})

    def aweme_post(self, sec_user_id=None, count=20):
        return self.request("/aweme/v1/web/aweme/post/",
                            {"sec_user_id": sec_user_id or self.s["sec_uid"],
                             "count": count})

    def search(self, keyword, offset=0, count=10):
        return self.request("/aweme/v1/web/general/search/single/",
                            {"keyword": keyword, "offset": offset, "count": count})


def selftest():
    c = DouyinClient()
    print("=" * 72)
    print("协议客户端自测 —— webid=%s" % c.s["webid"])
    print("=" * 72)
    results = {}

    r = c.ab_params()
    results["ab_params"] = (r.get("status_code"), len(json.dumps(r)))
    print("   -> ab_params data keys: %s" % list(r.get("data", {}).keys())[:8])

    r = c.feed(count=10)
    results["feed"] = (r.get("status_code"), len(json.dumps(r)))
    aw = r.get("data") or []
    if isinstance(aw, list) and aw:
        first = aw[0]
        if isinstance(first, dict):
            a = first.get("aweme_info", first)
            print("   -> feed 首个视频: id=%s desc=%s" % (
                a.get("aweme_id"), (a.get("desc") or "")[:40]))
    elif isinstance(r.get("data"), dict):
        print("   -> feed data keys: %s" % list(r["data"].keys())[:8])

    r = c.user_profile()
    results["user_profile"] = (r.get("status_code"), len(json.dumps(r)))
    u = (r.get("user") or {})
    print("   -> profile: nickname=%s uid=%s" % (u.get("nickname"), u.get("uid")))

    r = c.hot_search()
    results["hot_search"] = (r.get("status_code"), len(json.dumps(r)))
    ws = r.get("data", {}).get("word_list") if isinstance(r.get("data"), dict) else None
    if ws:
        print("   -> 热搜前3: %s" % [w.get("word") for w in ws[:3]])

    r = c.im_user_info()
    results["im_user_info"] = (r.get("status_code"), len(json.dumps(r)))

    print("\n--- 受限接口 ---")
    r = c.aweme_detail("7466446546190276900")
    results["aweme_detail"] = r.get("status_code")
    r = c.search("抖音")
    results["search"] = r.get("status_code")

    print("\n统计: %s" % c.stats)
    return results


if __name__ == "__main__":
    selftest()