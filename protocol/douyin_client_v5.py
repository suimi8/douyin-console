"""
抖音 PC 协议客户端 v5
=====================
纯 HTTP + 本地签名，全程不使用浏览器/CDP。

本版整合了全部逆向成果：
  · a_bogus / X-Bogus      —— webmssdk 1.0.0.53 逆向，1ms/次
  · x-secsdk-web-signature —— @byted/secsdk-strategy 1.0.42 VM 逆向，6/6 样本验证
  · Argus 绕过              —— 参数顺序敏感：先 a_bogus 再 secsdk 签名
  · detail 正确格式         —— aweme_ids 必须为 "[id]" 方括号数组串

已实测可用接口见 ENDPOINTS。

安全约束：
  · 默认 2 秒限速，避免触发风控导致会话作废
  · 内置写操作保险丝（collect/like/block/delete...），默认不执行
  · 不做批量并发，单线程顺序请求

用法：
    from douyin_client_v5 import DouyinClient
    with DouyinClient() as c:
        c.feed()
        c.detail("7675046779854785832")
        for a in c.user_posts("MS4wLjABAAAA..."):     # 自动分页
            print(a["aweme_id"])
        c.download_all("MS4wLjABAAAA...", out_dir="./dl")
"""
import io, json, os, ssl, sys, time, hashlib, urllib.parse, urllib.request, urllib.error

sys.stdout = reconfigure_stdout = sys.stdout
HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, ".."))
OUT = os.path.join(ROOT, "out")
sys.path.insert(0, HERE)
for _p in (os.path.join(OUT, "secsdk"),):
    if _p not in sys.path:
        sys.path.insert(0, _p)

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

from bogus_bridge import BogusSigner
from douyin_sign import web_sign

# ---------------------------------------------------------------- 真 a_bogus 桥
# 常驻单例：bridge 初始化 ~0.4s，绝不能每次签名新起进程。
_ABOGUS_BRIDGE = None
_ABOGUS_TRIED = False


def _get_abogus_bridge():
    """懒加载常驻 ABogusSigner；失败只试一次，之后返回 None 走兜底。"""
    global _ABOGUS_BRIDGE, _ABOGUS_TRIED
    if _ABOGUS_BRIDGE is not None:
        return _ABOGUS_BRIDGE
    if _ABOGUS_TRIED:
        return None
    _ABOGUS_TRIED = True
    try:
        from abogus_bridge import ABogusSigner
        _ABOGUS_BRIDGE = ABogusSigner()
        return _ABOGUS_BRIDGE
    except Exception:
        return None

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/136.0.7103.59 Safari/537.36")
BASE = "https://www.douyin.com"
HOST_HJ = "www-hj.douyin.com"
HOST_MAIN = "www.douyin.com"
CTX = ssl.create_default_context()

# 客户端真实参数集（Chromium 缓存还原）
CLIENT_PARAMS = {
    "device_platform": "webapp", "aid": "6383", "channel": "channel_pc_web",
    "pc_client_type": "2", "pc_libra_divert": "Windows",
    "support_h265": "1", "support_dash": "1",
    "webcast_sdk_version": "170400", "webcast_version_code": "170400",
    "version_name": "17.4.0", "update_version_code": "807000", "cookie_enabled": "true",
    "screen_width": "1707", "screen_height": "1067", "browser_language": "zh-CN",
    "browser_platform": "Win32", "browser_name": "Chrome",
    "browser_version": "136.0.7103.59", "browser_online": "true",
    "engine_name": "Blink", "engine_version": "136.0.7103.59",
    "os_name": "Windows", "os_version": "10", "cpu_core_num": "20",
    "device_memory": "8", "platform": "PC", "downlink": "10",
    "effective_type": "4g", "round_trip_time": "0",
    "whale_cut_token": "", "cut_version": "1", "locate_query": "false",
    "publish_video_strategy_type": "2",
}

# 需要 secsdk 签名（webSign 策略保护）的路径
SECSDK_PATHS = {
    "/aweme/v1/web/aweme/detail/", "/aweme/v1/web/aweme/post/",
    "/aweme/v1/web/aweme/favorite/", "/aweme/v1/web/aweme/listcollection/",
    "/aweme/v1/web/mix/aweme/", "/aweme/v1/web/tab/feed/",
    "/aweme/v1/web/mix/list/", "/aweme/v1/web/music/aweme/",
    "/aweme/v1/web/music/list/", "/aweme/v1/web/mix/detail/",
    "/aweme/v1/web/mix/listcollection/", "/aweme/v1/web/music/detail/",
    "/aweme/v1/web/collects/list/", "/aweme/v1/web/collects/video/list/",
    "/aweme/v1/web/mix/detail/",
    "/aweme/v1/web/aweme/listcollection/", "/aweme/v1/web/history/read/",
    "/aweme/v1/web/user/recommend/", "/aweme/v1/web/comment/list/reply/",
    "/aweme/v1/web/user/profile/self/", "/aweme/v1/web/comment/publish/",
    "/aweme/v1/web/comment/publish",
    "/aweme/v1/web/general/search/single/",
    "/aweme/v1/web/search/item/",
}

# 写操作保险丝
WRITE_OPS = ("/collect", "/cancel", "/delete", "/remove", "/clear", "/block",
             "/digg", "/like", "/publish", "/create", "/update", "/commit",
             "/receive", "/submit", "/upload", "/edit", "/follow")

ENDPOINTS = {
    "feed":            ("/aweme/v1/web/tab/feed/",                          "170400"),
    "search":          ("/aweme/v1/web/general/search/single/",             "190600"),
    "search_sug":      ("/aweme/v1/web/search/sug/",                       "170400"),
    "hot_search":      ("/aweme/v1/web/hot/search/list/",                  "170400"),
    "comment_list":    ("/aweme/v1/web/comment/list/",                     "170400"),
    "profile":         ("/aweme/v1/web/user/profile/other/",               "170400"),
    "user_settings":   ("/aweme/v1/web/user/settings/",                    "170400"),
    "notice_count":    ("/aweme/v1/web/notice/count/",                     "170400"),
    "im_active":       ("/aweme/v1/web/im/user/active/status/",            "170400"),
    "page_offline":    ("/aweme/v1/web/page/turn/offline",                 "170400"),
    "ab_params":       ("/aweme/v1/web/ab/params/",                        "170400"),
    "danmaku_list":    ("/aweme/v1/web/danmaku/list/",                     "170400"),
    "series_list":     ("/aweme/v1/web/series/list/",                      "170400"),
    "music_listcoll":  ("/aweme/v1/web/music/listcollection/",             "170400"),
    "lvideo_history":  ("/aweme/v1/web/lvideo/query/album/history/",       "170400"),
    "profile_scene":   ("/aweme/v1/web/user/profile/scene/",               "170400"),
    "multi_detail":    ("/aweme/v1/web/multi/aweme/detail/",               "170400"),
    "aweme_post":      ("/aweme/v1/web/aweme/post/",                       "290100"),
    "aweme_favorite":  ("/aweme/v1/web/aweme/favorite/",                   "170400"),
    "mix_list":        ("/aweme/v1/web/mix/list/",                         "170400"),
    "mix_aweme":       ("/aweme/v1/web/mix/aweme/",                        "170400"),
    "mix_detail":      ("/aweme/v1/web/mix/detail/",                       "170400"),
    "collects_list":   ("/aweme/v1/web/collects/list/",                    "170400"),
    "collects_video":  ("/aweme/v1/web/collects/video/list/",              "170400"),
    "user_recommend":  ("/aweme/v1/web/user/recommend/",                   "170400"),
    # ---- 登录账号自己的内容 / 评论回复 ----
    "im_user_info":    ("/aweme/v1/web/im/user/info/",                     "170400"),
    "listcollection":  ("/aweme/v1/web/aweme/listcollection/",             "170400"),
    "history_read":    ("/aweme/v1/web/history/read/",                     "170400"),
    "comment_reply_list": ("/aweme/v1/web/comment/list/reply/",            "170400"),
    "comment_publish": ("/aweme/v1/web/comment/publish",                  "170400"),
    "user_collect_count": ("/aweme/v1/web/user/collect/count/",            "170400"),
    "profile_self":    ("/aweme/v1/web/user/profile/self/",                "170400"),
}


def resolve_short_url(url, timeout=5, hops=5):
    """短链 -> 最终页面 URL（同步阻塞上界 timeout 秒 / hops 跳）。"""
    op = urllib.request.build_opener(urllib.request.HTTPSHandler(context=CTX))
    cur = url
    for _ in range(hops):
        try:
            r = op.open(urllib.request.Request(cur, headers={"User-Agent": UA}), timeout=timeout)
            nxt = r.geturl()
            html = r.read().decode("utf-8", "replace")
            if nxt == cur:
                return cur, html
            cur = nxt
        except Exception:
            break
    return cur, ""


class DouyinClient:
    def __init__(self, sign=True, delay=2.0, verbose=True, allow_write=False,
                 use_ms_token=None, abogus=None, proxy_url=None):
        """
        use_ms_token: None=自动(有就带)  True=强制带  False=完全不带
                      实测 A/B 对照显示 msToken 非必需：10 个接口（含 Argus 保护的
                      aweme/post、aweme/favorite）带与不带结果完全一致，均 sc=0。
                      它是服务端签发的风控令牌，非登录态凭证，本地无法生成。
        abogus: None=按环境变量 DY_ABOGUS 决定  "bdms"=用真 a_bogus(188/192)
                "off"=不用。真 a_bogus 走 protocol/abogus_bdms.js 常驻桥，
                单次 ~2ms；X-Bogus(16 字符) 仅作为兜底，不是 a_bogus。
        """
        self.verbose = verbose
        self.delay = delay
        self.allow_write = allow_write
        self.use_ms_token = use_ms_token
        self.proxy_url = proxy_url
        self.ctx = CTX
        if self.proxy_url:
            proxy_handler = urllib.request.ProxyHandler({"http": self.proxy_url, "https": self.proxy_url})
            self._opener = urllib.request.build_opener(proxy_handler, urllib.request.HTTPSHandler(context=self.ctx))
        else:
            self._opener = None
        self.signer = BogusSigner() if sign else None
        mode = abogus if abogus is not None else os.environ.get("DY_ABOGUS", "")
        self.abogus = None
        if mode == "bdms":
            self.abogus = _get_abogus_bridge()
            if self.abogus is None and self.verbose:
                print("  [abogus] bdms 桥不可用, 回退 X-Bogus")
        self.cookies = self._load_cookies()
        self.sig = self._load_sign_material()
        self.stats = {"ok": 0, "sc_err": 0, "http_err": 0, "exc": 0}
        self._last = 0.0
        self._warn_material()

    # ---------- 签名物料健康检查 ----------
    def material_status(self):
        """返回 (msToken, uifid, fp) 三项的存在性与长度"""
        return {
            "msToken": {"present": bool(self.sig.get("msToken")),
                        "len": len(self.sig.get("msToken") or ""), "required": False},
            "uifid": {"present": bool(self.sig.get("uifid")),
                      "len": len(self.sig.get("uifid") or ""), "required": True},
            "fp": {"present": bool(self.sig.get("fp")),
                   "len": len(self.sig.get("fp") or ""), "required": False},
            "webid": {"present": bool(self.sig.get("webid")),
                      "len": len(self.sig.get("webid") or ""), "required": True},
        }

    def _warn_material(self):
        if not self.verbose:
            return
        st = self.material_status()
        miss_req = [k for k, v in st.items() if v["required"] and not v["present"]]
        if miss_req:
            print("  ⚠ 缺少必需签名物料: %s" % ", ".join(miss_req))
            if "uifid" in miss_req:
                print("    uifid 是 x-secsdk-web-signature 的计算输入，缺失将导致"
                      "受保护接口返回 Argus Sign Invalid。")
                print("    修复: python refresh_session.py")
        if not st["msToken"]["present"]:
            print("  · msToken 未取到 —— 实测非必需，可正常调用（服务端签发项，本地无法生成）")
        elif self.use_ms_token is False:
            print("  · msToken 已按设置禁用")

    # ---------- 加载 ----------
    def _load_cookies(self):
        p = os.path.join(OUT, "cookie_parsed.json")
        if not os.path.exists(p):
            raise FileNotFoundError(
                "缺少 out/cookie_parsed.json —— 请先运行: python refresh_session.py")
        return json.load(open(p, encoding="utf-8"))

    def _load_sign_material(self):
        s = {}
        s["webid"] = self.cookies.get("webid", "7630150606146504226")
        s["uifid"] = self.cookies.get("UIFID") or self.cookies.get("uifid", "")
        up = os.path.join(OUT, "real_urls.json")
        if os.path.exists(up):
            U = json.load(open(up, encoding="utf-8"))
            cand = [v for r in U.values()
                    for v in (r.get("query", {}) or {}).get("uifid", [])]
            if cand:
                s["uifid"] = max(cand, key=len)
            for _, r in U.items():
                q = r.get("query", {}) or {}
                for k in ("msToken", "verifyFp", "fp"):
                    if q.get(k) and k not in s:
                        s[k] = q[k][0]
        s.setdefault("fp", self.cookies.get("s_v_web_id", ""))
        s.setdefault("verifyFp", self.cookies.get("s_v_web_id", ""))
        return s

    @property
    def cookie_str(self):
        return "; ".join("%s=%s" % (k, v) for k, v in self.cookies.items())

    # ---------- 底层请求 ----------
    def _throttle(self):
        dt = time.time() - self._last
        if dt < self.delay:
            time.sleep(self.delay - dt)
        self._last = time.time()

    def _transport_request(self, url, method, headers, body_bytes):
        """优先走 console.http_impersonate (Chrome TLS/HTTP2 指纹)，不可用时无缝回退 urllib.request。"""
        imp = None
        try:
            if ROOT not in sys.path:
                sys.path.insert(0, ROOT)
            from console import http_impersonate as _imp
            imp = _imp
        except Exception:
            imp = None

        if (
            (self._opener is None or isinstance(self._opener, urllib.request.OpenerDirector))
            and imp is not None
            and imp.has_curl_cffi()
        ):
            resp = imp.sync_request(
                method,
                url,
                headers=headers,
                data=body_bytes,
                proxy=self.proxy_url,
                timeout=25.0,
                impersonate="chrome",
                follow_redirects=False,
                trust_env=False,
            )
            return resp.content, resp.status_code

        req = urllib.request.Request(url, data=body_bytes, headers=headers, method=method)
        call_open = (
            self._opener.open
            if self._opener is not None
            else lambda q, **kw: urllib.request.urlopen(q, timeout=25, context=self.ctx)
        )
        with call_open(req) as r:
            return r.read(), r.status

    def request(self, name, extra=None, host=None, label=None, raw=False, method="GET", data=None):
        if name not in ENDPOINTS:
            raise KeyError("未知接口: %s" % name)
        path, vcode = ENDPOINTS[name]
        if not self.allow_write and any(w in path for w in WRITE_OPS):
            raise PermissionError("写操作接口已禁用: %s" % path)
        host = host or HOST_HJ
        q = dict(CLIENT_PARAMS)
        q["version_code"] = vcode
        q["webid"] = self.sig["webid"]
        if self.sig.get("uifid"):
            q["uifid"] = self.sig["uifid"]
        for k in ("fp", "verifyFp"):
            if self.sig.get(k):
                q[k] = self.sig[k]
        # msToken 为可选物料：服务端签发、本地无法生成、实测非必需
        if self.use_ms_token is not False and self.sig.get("msToken"):
            q["msToken"] = self.sig["msToken"]
        if extra:
            q.update(extra)
        qs = urllib.parse.urlencode(q, safe="|")

        headers = {"User-Agent": UA, "Referer": "https://%s/" % host,
                   "Origin": "https://www.douyin.com", "Cookie": self.cookie_str,
                   "Accept": "application/json, text/plain, */*",
                   "Accept-Language": "zh-CN,zh;q=0.9",
                   "x-tt-passport-csrf-token": self.cookies.get("passport_csrf_token", "")}
        body_bytes = None
        if method.upper() == "POST" and data is not None:
            if isinstance(data, dict):
                body_bytes = urllib.parse.urlencode(data).encode("utf-8")
            elif isinstance(data, str):
                body_bytes = data.encode("utf-8")
            elif isinstance(data, (bytes, bytearray)):
                body_bytes = bytes(data)
            headers["Content-Type"] = "application/x-www-form-urlencoded; charset=UTF-8"
        if self.abogus is not None:
            # 真 a_bogus：bdms 1.0.1.19 原版 VM，188/192 字符。
            # URL 里不再带 X-Bogus（它 16 字符，是另一个签名，混带反而可疑）。
            try:
                r = self.abogus.sign("https://%s%s?%s" % (host, path, qs),
                                     method=method.upper(), body=body_bytes)
                ab = r.get("a_bogus") or ""
            except Exception:
                ab = ""
            if ab:
                url = "https://%s%s?%s&a_bogus=%s" % (
                    host, path, qs, urllib.parse.quote(ab, safe=""))
            else:
                url = "https://%s%s?%s" % (host, path, qs)
            if self.signer:
                s = self.signer.sign(qs)
                headers["X-MS-STUB"] = s["msStub"]
        elif self.signer:
            s = self.signer.sign(qs)
            headers["X-Bogus"] = s["X-Bogus"]
            headers["X-MS-STUB"] = s["msStub"]
            url = "https://%s%s?%s&a_bogus=%s" % (
                host, path, qs, urllib.parse.quote(s["X-Bogus"], safe=""))
        else:
            url = "https://%s%s?%s" % (host, path, qs)

        if path in SECSDK_PATHS and self.signer:
            url, sig, extra_h = web_sign(url, self.cookie_str)
            if sig:
                headers["x-secsdk-web-signature"] = sig
                headers["x-secsdk-web-expire"] = extra_h.get("x-secsdk-web-expire", "")

        self._throttle()
        try:
            b, code = self._transport_request(url, method.upper(), headers, body_bytes)
        except urllib.error.HTTPError as e:
            b = e.read(); code = e.code
        except Exception as e:
            self.stats["exc"] += 1
            if self.verbose:
                print("  EXC  %-26s %s" % ((label or name)[:26], str(e)[:40]))
            return None
        try:
            j = json.loads(b.decode("utf-8", "replace"))
        except Exception:
            self.stats["http_err"] += 1
            if self.verbose:
                print("  HTTP%-4s %-26s %s" % (code, (label or name)[:26],
                                                b[:44].decode("utf-8", "replace")))
            return None
        sc = j.get("status_code")
        if raw:
            return j
        if sc == 0:
            self.stats["ok"] += 1
        else:
            self.stats["sc_err"] += 1
        if self.verbose:
            tag = (label or name)[:26]
            print("  %-6s %-26s sc=%-5s %8dB" % ("OK" if sc == 0 else "SC%d" % sc
                                                if isinstance(sc, int) else str(sc),
                                                tag, sc, len(b)))
        return j

    # ---------- 公开接口 ----------
    def feed(self, n=20):
        return self.request("feed", {"count": n})

    def search(self, kw, offset=0, n=20):
        return self.request("search", {"keyword": kw, "offset": offset, "count": n,
                                       "search_source": "normal_search",
                                       "search_channel": "aweme_general",
                                       "enable_history": 1,
                                       "query_correct_type": 1, "is_filter_search": 0},
                            host=HOST_MAIN)

    def hot_search(self):
        return self.request("hot_search", {"detail_list": "1"})

    def comments(self, aweme_id, cursor=0, n=20):
        return self.request("comment_list", {"aweme_id": str(aweme_id),
                                             "cursor": cursor, "count": n})

    def profile(self, sec_uid):
        return self.request("profile", {"sec_user_id": sec_uid}, host=HOST_MAIN, label="profile")

    def _comment_publish_sync(self, aweme_id: str, text: str, reply_id: str = "0", reply_to_reply_id: str = "0"):
        """真实发表评论/回复评论 (同步)"""
        if not self.allow_write:
            raise PermissionError("写接口已禁用 (allow_write=False)")
        form_data = {
            "aweme_id": str(aweme_id),
            "text": str(text),
            "channel_id": "0",
            "text_extra": "[]",
        }
        if str(reply_id) not in ("0", ""):
            form_data["reply_id"] = str(reply_id)
        if str(reply_to_reply_id) not in ("0", ""):
            form_data["reply_to_reply_id"] = str(reply_to_reply_id)
        res = self.request("comment_publish", host=HOST_MAIN, label="comment_publish",
                           method="POST", data=form_data, raw=True)
        if isinstance(res, dict):
            res["ok"] = (res.get("status_code") == 0)
        return res or {"ok": False, "status_msg": "请求无响应"}

    async def comment_publish(self, aweme_id: str, text: str, reply_id: str = "0", reply_to_reply_id: str = "0"):
        """真实发表评论/回复评论 (异步封装)"""
        import asyncio
        return await asyncio.to_thread(self._comment_publish_sync, aweme_id, text, reply_id, reply_to_reply_id)

    def notice_count(self):
        return self.request("notice_count")

    def ab_params(self):
        return self.request("ab_params")

    def danmaku(self, item_id, dtype=1, cursor=0, n=20):
        return self.request("danmaku_list", {"item_id": str(item_id),
                                             "danmaku_type": dtype,
                                             "cursor": cursor, "count": n})

    # ---------- 详情 ----------
    def detail(self, aweme_id):
        """返回 aweme_info 字典；aweme_ids 必须是 [id] 方括号格式"""
        j = self.request("multi_detail",
                         {"aweme_ids": "[%s]" % aweme_id,
                          "request_source": "600", "origin_type": "quick_player"},
                         host=HOST_MAIN, label="detail")
        if not j:
            return None
        d = j.get("aweme_details")
        if not isinstance(d, list) or not d:
            return None
        a = d[0]
        if isinstance(a, dict) and "aweme_info" in a:
            a = a["aweme_info"]
        return a

    def detail_by_short_url(self, short_url):
        """短链 -> 详情"""
        final, _ = resolve_short_url(short_url)
        import re
        m = re.search(r"/(?:video|note|slides|article)/(\d{15,22})", final)
        if not m:
            m = re.search(r"[?&](?:modal_id|aweme_id)=(\d{15,22})", final)
        if not m:
            raise ValueError("无法从短链解析 aweme_id: %s" % final)
        return self.detail(m.group(1))

    # ---------- 用户作品 / 收藏（分页） ----------
    def user_posts(self, sec_uid, pages=5, per=24):
        """作品列表，自动分页"""
        out, cursor, seen = [], 0, set()
        for i in range(pages):
            j = self.request("aweme_post",
                             {"sec_user_id": sec_uid, "max_cursor": cursor,
                              "count": per, "locate_item_id": "",
                              "show_live_replay_strategy": "1",
                              "need_time_list": "0", "time_list_query": "0",
                              "from_user_page": "0"},
                             label="post p%d" % (i + 1))
            if not j:
                break
            lst = j.get("aweme_list") or []
            new = [a for a in lst if a.get("aweme_id") not in seen]
            for a in new:
                seen.add(a.get("aweme_id"))
            out.extend(new)
            if self.verbose:
                print("        +%d (累计 %d) has_more=%s"
                      % (len(new), len(out), j.get("has_more")))
            if not j.get("has_more") or not new:
                break
            nc = j.get("max_cursor")
            if not nc or nc == cursor:
                break
            cursor = nc
            time.sleep(self.delay)
        return out

    def user_favorites(self, sec_uid, pages=5, per=18):
        """收藏列表，自动分页"""
        out, cursor, seen = [], 0, set()
        for i in range(pages):
            j = self.request("aweme_favorite",
                             {"sec_user_id": sec_uid, "max_cursor": cursor,
                              "min_cursor": 0, "count": per},
                             label="fav p%d" % (i + 1))
            if not j:
                break
            lst = j.get("aweme_list") or []
            new = [a for a in lst if a.get("aweme_id") not in seen]
            for a in new:
                seen.add(a.get("aweme_id"))
            out.extend(new)
            if self.verbose:
                print("        +%d (累计 %d) has_more=%s"
                      % (len(new), len(out), j.get("has_more")))
            if not j.get("has_more") or not new:
                break
            nc = j.get("max_cursor")
            if not nc or nc == cursor:
                break
            cursor = nc
            time.sleep(self.delay)
        return out

    def user_mixes(self, sec_uid, count=20):
        """用户合集列表。响应字段是 mix_infos（不是 mix_list）。"""
        j = self.request("mix_list", {"sec_user_id": sec_uid, "cursor": 0,
                                      "count": count, "req_from": "channel_pc_web"},
                         label="mixes")
        return (j or {}).get("mix_infos") or []

    def mix_videos(self, mix_id, pages=3, per=20):
        """合集内作品，自动分页。响应含 item_id_to_episode（集数映射）"""
        out, cursor, seen = [], 0, set()
        for i in range(pages):
            j = self.request("mix_aweme", {"mix_id": str(mix_id), "cursor": cursor,
                                            "count": per},
                             label="mix p%d" % (i + 1))
            if not j:
                break
            lst = j.get("aweme_list") or []
            new = [a for a in lst if a.get("aweme_id") not in seen]
            for a in new:
                seen.add(a.get("aweme_id"))
            out.extend(new)
            if self.verbose:
                print("        +%d (累计 %d) has_more=%s"
                      % (len(new), len(out), j.get("has_more")))
            if not j.get("has_more") or not new:
                break
            nc = j.get("cursor")
            if not nc or nc == cursor:
                break
            cursor = nc
            time.sleep(self.delay)
        return out

    def mix_episode_map(self, mix_id):
        """合集的集数映射。响应 item_id_to_episode 可能是 JSON 字符串或 dict。"""
        j = self.request("mix_aweme", {"mix_id": str(mix_id), "cursor": 0, "count": 1},
                         label="mix map")
        raw = (j or {}).get("item_id_to_episode") or {}
        if isinstance(raw, str):
            try:
                raw = json.loads(raw)
            except Exception:
                return {}
        return raw if isinstance(raw, dict) else {}

    def my_collects(self, count=20):
        """当前登录账号的收藏夹（合集形式）。注意：该接口不传 sec_user_id，
        靠 cookie 定位当前用户，因此只能查自己。"""
        j = self.request("collects_list", {"cursor": 0, "count": count},
                         label="my collects")
        return (j or {}).get("collects_list") or []

    def collects_videos(self, collects_id, pages=3, per=20):
        """收藏夹内的视频"""
        out, cursor, seen = [], 0, set()
        for i in range(pages):
            j = self.request("collects_video", {"collects_id": str(collects_id),
                                                 "cursor": cursor, "count": per},
                             label="collects p%d" % (i + 1))
            if not j:
                break
            lst = j.get("aweme_list") or []
            new = [a for a in lst if a.get("aweme_id") not in seen]
            for a in new:
                seen.add(a.get("aweme_id"))
            out.extend(new)
            if not j.get("has_more") or not new:
                break
            nc = j.get("cursor")
            if not nc or nc == cursor:
                break
            cursor = nc
            time.sleep(self.delay)
        return out

    # ---------- 视频 / 图文 ----------
    @staticmethod
    def is_image_post(a):
        """图文作品判定：aweme_type=68(0x44) 或 images 非空。None 视为非图文。"""
        if not isinstance(a, dict):
            return False
        return bool(a.get("aweme_type") == 68 or a.get("images")
                    or a.get("image_infos"))

    @staticmethod
    def pick_images(a, prefer_original=True):
        """提取图文作品的图片直链，每张图只返回最优的一条。
        返回 [(index, kind, width, height, ext, url), ...]

        实测结构（aweme_type=68，每张图 23 张样本）：
            images[i].url_list           3 条 CDN 镜像，前 2 条 WebP 压缩图(~110KB)
            images[i].download_url_list  3 条 CDN 镜像，含原图 JPEG(~395KB)
        同一张图在两个列表里重复出现，需按图片索引去重；
        同图内按「格式优先 + 体积」择优：原图 JPEG > 原图 WebP > 压缩 WebP。
        """
        imgs = (a.get("images") or []) if isinstance(a, dict) else []
        ext_rank = {".jpg": 0, ".png": 0, ".heic": 1, ".webp": 2}
        out = []
        for idx, im in enumerate(imgs, 1):
            if not isinstance(im, dict):
                continue
            w, h = im.get("width") or 0, im.get("height") or 0
            cands = []
            for kind, urls in (("original", im.get("download_url_list") or []),
                               ("compressed", im.get("url_list") or [])):
                for u in urls:
                    if not u:
                        continue
                    ext = (".webp" if "webp" in u.lower() else
                           ".png" if ".png" in u.lower() else
                           ".heic" if "heic" in u.lower() else ".jpg")
                    # 排序键：原图优先 -> 位图格式优先 -> 路径里的质量标记越大越好
                    q = 1 if ("tplv" in u and "q" in u) else 0
                    cands.append((0 if kind == "original" else 1,
                                  ext_rank.get(ext, 9), -q, kind, w, h, ext, u))
            if not cands:
                continue
            best = min(cands)          # 原图 + jpg/png 优先
            out.append((idx, best[3], best[4], best[5], best[6], best[7]))
        return out

    @staticmethod
    def pick_video(a, quality=None):
        """从 aweme_info 提取 (label, url, bytes)。quality 形如 'normal_1080_0'"""
        v = a.get("video") or {}
        cands = []
        for br in (v.get("bit_rate") or []):
            pa = br.get("play_addr") or {}
            urls = pa.get("url_list") or []
            if urls:
                cands.append((br.get("gear_name") or "", pa.get("data_size") or 0, urls[0]))
        pa = v.get("play_addr") or {}
        if pa.get("url_list"):
            cands.append(("play_addr", pa.get("data_size") or 0, pa["url_list"][0]))
        if v.get("download_addr", {}) and isinstance(v.get("download_addr"), dict) \
                and (v["download_addr"].get("url_list")):
            cands.append(("download_addr",
                          v["download_addr"].get("data_size") or 0,
                          v["download_addr"]["url_list"][0]))
        if not cands:
            return None
        if quality:
            for n, sz, u in cands:
                if n == quality:
                    return n, sz, u
        best = max(cands, key=lambda x: x[1])
        return best[0], best[1], best[2]

    def download(self, url, dst, referer="https://www.douyin.com/"):
        total = 0
        req = urllib.request.Request(url, headers={"User-Agent": UA, "Referer": referer})
        with urllib.request.urlopen(req, timeout=120, context=self.ctx) as r, \
                open(dst, "wb") as f:
            while True:
                chunk = r.read(524288)
                if not chunk:
                    break
                f.write(chunk)
                total += len(chunk)
        return total

    def download_post_media(self, aweme, out_dir, prefix=None, prefer_original=True,
                            fetch_video=True):
        """下载单个作品的全部媒体（视频或图文自动判别）"""
        os.makedirs(out_dir, exist_ok=True)
        aid = aweme.get("aweme_id")
        stem = prefix or str(aid)
        got = []
        if self.is_image_post(aweme):
            picks = self.pick_images(aweme, prefer_original)
            for idx, kind, w, h, ext, url in picks:
                dst = os.path.join(out_dir, "%s_%02d%s" % (stem, idx, ext))
                try:
                    n = self.download_image(url, dst)
                    got.append({"index": idx, "kind": kind, "size": "%dx%d" % (w, h),
                                "file": os.path.basename(dst), "bytes": n, "url": url})
                    if self.verbose:
                        print("      [%02d/%d] %-5s %6.1fKB %sx%d %s"
                              % (idx, len(picks), ext, n / 1024, w, h, kind))
                except Exception as e:
                    print("      [%02d] 失败 %s" % (idx, str(e)[:40]))
                time.sleep(0.4)
            # 图文也可能带一个封面视频
            if fetch_video and (aweme.get("video") or {}).get("play_addr"):
                p = self.pick_video(aweme)
                if p:
                    dst = os.path.join(out_dir, "%s_cover%s" % (stem, ".mp4"))
                    try:
                        n = self.download(p[2], dst)
                        got.append({"index": 0, "kind": "cover_video",
                                    "file": os.path.basename(dst), "bytes": n})
                        if self.verbose:
                            print("      [cover] %.1fMB" % (n / 1048576))
                    except Exception as e:
                        print("      [cover] 失败 %s" % str(e)[:40])
            return got
        p = self.pick_video(aweme)
        if p:
            dst = os.path.join(out_dir, "%s%s" % (stem, ".mp4"))
            n = self.download(p[2], dst)
            got.append({"kind": p[0], "file": os.path.basename(dst), "bytes": n,
                        "url": p[2]})
            if self.verbose:
                print("      video %.1fMB %s" % (n / 1048576, p[0]))
        return got

    def download_post_images(self, aweme, out_dir, prefer_original=True):
        """只下载图文作品的图片"""
        return self.download_post_media(aweme, out_dir,
                                        prefer_original=prefer_original,
                                        fetch_video=False)

    def download_image(self, url, dst, referer="https://www.douyin.com/"):
        total = 0
        req = urllib.request.Request(url, headers={"User-Agent": UA, "Referer": referer})
        with urllib.request.urlopen(req, timeout=60, context=self.ctx) as r, \
                open(dst, "wb") as f:
            while True:
                c = r.read(262144)
                if not c:
                    break
                f.write(c); total += len(c)
        return total

    def download_posts(self, sec_uid, out_dir, pages=3, quality=None, limit=None):
        """按用户批量下载作品（视频 + 图文自动判别）"""
        os.makedirs(out_dir, exist_ok=True)
        items = self.user_posts(sec_uid, pages=pages)
        if limit:
            items = items[:limit]
        print("\n批量下载 %d 个作品 -> %s" % (len(items), out_dir))
        ok = fail = 0
        manifest = []
        for i, a in enumerate(items):
            aid = a.get("aweme_id")
            safe = "".join(ch for ch in (a.get("desc") or "")[:28]
                           if ch not in '\\/:*?"<>|\n\r\t').strip() or aid
            base = "%s_%s" % (aid, safe)

            # 图文作品走图片分支
            if self.is_image_post(a):
                sub = os.path.join(out_dir, base)
                if os.path.isdir(sub) and os.listdir(sub):
                    print("  [%d/%d] %s 图文已存在" % (i + 1, len(items), aid))
                    ok += 1
                    continue
                print("  [%d/%d] %s 图文 %d 张"
                      % (i + 1, len(items), aid, len(a.get("images") or [])))
                got = self.download_post_media(a, sub, prefix="img")
                if got:
                    manifest.append({"aweme_id": aid, "type": "image_post",
                                     "dir": os.path.basename(sub),
                                     "files": got, "desc": (a.get("desc") or "")[:80]})
                    ok += 1
                else:
                    fail += 1
                time.sleep(1.0)
                continue

            pick = self.pick_video(a, quality)
            if not pick:
                print("  [%d/%d] %s 无直链，跳过" % (i + 1, len(items), aid))
                fail += 1
                continue
            label, sz, url = pick
            ext = ".mp4"
            dst = os.path.join(out_dir, "%s%s" % (base, ext))
            if os.path.exists(dst):
                print("  [%d/%d] %s 已存在" % (i + 1, len(items), aid))
                ok += 1
                continue
            try:
                t0 = time.time()
                got = self.download(url, dst)
                el = time.time() - t0
                print("  [%d/%d] %s  %6.1fMB  %s  %.1fs"
                      % (i + 1, len(items), aid, got / 1048576, label, el))
                manifest.append({"aweme_id": aid, "type": "video", "file": os.path.basename(dst),
                                 "bytes": got, "quality": label,
                                 "desc": (a.get("desc") or "")[:80]})
                ok += 1
            except Exception as e:
                print("  [%d/%d] %s 失败: %s" % (i + 1, len(items), aid, str(e)[:40]))
                fail += 1
            time.sleep(1.0)
        mf = os.path.join(out_dir, "manifest.json")
        json.dump(manifest, open(mf, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        print("\n完成: 成功 %d 失败 %d  清单 -> %s" % (ok, fail, mf))
        return manifest

    def close(self):
        if self.signer:
            self.signer.close()
            self.signer = None

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


SEC = "MS4wLjABAAAAvhavx8JY6mwaNvcAanZP3Hb03UShO06VVlb8yyvNalLqJBAkVUPlDxSnKZsAZX8h"


def selftest():
    print("=" * 76)
    print("抖音协议客户端 v5")
    print("=" * 76)
    c = DouyinClient(delay=2.0)
    st = c.material_status()
    print("签名物料: " + "  ".join(
        "%s=%s" % (k, ("%d字符" % v["len"]) if v["present"] else "缺失")
        for k, v in st.items()))
    print("cookie=%d 项  msToken=%s\n"
          % (len(c.cookies), "启用" if c.use_ms_token is not False else "禁用"))

    print("【基础】")
    c.feed(20); time.sleep(1)
    r = c.search("抖音")
    d = (r or {}).get("data")
    if isinstance(d, list) and d:
        print("       搜索命中 %d 条" % len(d))
    time.sleep(1)
    c.hot_search(); time.sleep(1)
    c.profile(SEC)

    print("\n【详情】")
    a = c.detail_by_short_url("https://v.douyin.com/Hrx_PkN6mH8/")
    if a:
        v = a.get("video") or {}
        pa = v.get("play_addr") or {}
        print("       %s | %s" % (a.get("aweme_id"), (a.get("desc") or "")[:30]))
        print("       %d 字段  %.1fMB  %d 档码率"
              % (len(a), (pa.get("data_size") or 0) / 1048576, len(v.get("bit_rate") or [])))
    time.sleep(1)

    print("\n【用户作品】")
    posts = c.user_posts(SEC, pages=1)
    print("       作品 %d 条" % len(posts))
    for x in posts[:3]:
        p = c.pick_video(x)
        print("         %s  %s  %s" % (x.get("aweme_id"),
                                       "%.1fMB" % (p[1] / 1048576) if p else "-",
                                       (x.get("desc") or "")[:24]))
    time.sleep(1)

    print("\n【用户收藏】")
    favs = c.user_favorites(SEC, pages=1)
    print("       收藏 %d 条" % len(favs))

    print("\n【用户合集】")
    mixes = c.user_mixes(SEC)
    print("       合集 %d 个" % len(mixes))
    for m in mixes[:3]:
        st = m.get("statis") or {}
        print("         %-20s %-14s 更新至%d集"
              % (m.get("mix_id"), (m.get("mix_name") or "")[:14],
                 st.get("updated_to_episode", 0)))
    if mixes:
        mid = mixes[0].get("mix_id")
        mv = c.mix_videos(mid, pages=1, per=6)
        print("       首个合集内作品 %d 条" % len(mv))

    print("\n统计: %s" % c.stats)
    c.close()


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--status":
        c = DouyinClient(verbose=False)
        st = c.material_status()
        print("=" * 60)
        print("签名物料健康检查")
        print("=" * 60)
        for k, v in st.items():
            flag = "必需" if v["required"] else "可选"
            state = "OK   %d 字符" % v["len"] if v["present"] else "缺失"
            print("  %-10s [%s]  %s" % (k, flag, state))
        print("\ncookie: %d 项" % len(c.cookies))
        for k in ("sessionid", "odin_tt", "s_v_web_id", "UIFID", "passport_csrf_token"):
            v = c.cookies.get(k)
            print("  %-22s %s" % (k, (v[:26] + "...") if v else "缺失"))
        miss = [k for k, v in st.items() if v["required"] and not v["present"]]
        print("\n结论: %s" % ("物料齐全，可正常运行" if not miss
                             else "缺失必需项 %s，需跑 refresh_session.py" % miss))
        c.close()
    else:
        selftest()