import os as _os
_HERE = _os.path.dirname(_os.path.abspath(__file__))
_OUT = _os.path.abspath(_os.path.join(_HERE, "..", "out"))
import json, os, sys, urllib.parse, time, ssl, urllib.request

DST = _os.path.join(_OUT, "session_cookies.json")
raw = json.load(open(DST, encoding="utf-8"))

def dec(vals):
    """URL 解码并按长度排序取最长"""
    outs = []
    for v in vals:
        try:
            d = urllib.parse.unquote(v)
        except Exception:
            d = v
        if d not in outs:
            outs.append(d)
    return sorted(outs, key=len, reverse=True)

def pick(name, prefer=None):
    if prefer and prefer in raw:
        return prefer
    if name not in raw:
        return None
    return dec(raw[name])[0]

SESSION = {
    "ttwid":      pick("ttwid"),
    "s_v_web_id": "7630150606146504226",          # 用已确认值（扫到的 verify_* 是验证码上下文噪声）
    "webid":      "7630150606146504226",
    "UIFID":      pick("UIFID"),
    "UIFID_TEMP": pick("UIFID_TEMP"),
    "odin_tt":    pick("odin_tt"),
    "sessionid":  pick("sessionid"),
    "sessionid_ss": pick("sessionid_ss"),
    "sid_tt":     pick("sid_tt"),
    "sid_guard":  pick("sid_guard"),
    "sid_ucp_v1": pick("sid_ucp_v1"),
    "ssid_ucp_v1": pick("ssid_ucp_v1"),
    "uid_tt":     pick("uid_tt"),
    "uid_tt_ss":  pick("uid_tt_ss"),
    "passport_csrf_token": pick("passport_csrf_token"),
    "passport_csrf_token_default": pick("passport_csrf_token_default"),
    "passport_mfa_token": pick("passport_mfa_token"),
    "passport_auth_mix_state": pick("passport_auth_mix_state"),
    "passport_assist_user": pick("passport_assist_user"),
    "__ac_signature": pick("__ac_signature"),
    "web_sign_token": pick("web_sign_token"),
    "d_ticket":   pick("d_ticket"),
    "csrf_session_id": pick("csrf_session_id"),
    "n_mh":       pick("n_mh"),
    "bit_env":    pick("bit_env"),
    "session_tlb_tag": pick("session_tlb_tag"),
    "__security_server_data_status": pick("__security_server_data_status"),
    "fpk1":       pick("fpk1"),
    "fpk2":       pick("fpk2"),
    "sec_uid": "MS4wLjABAAAAGuWZCPfCWiYLUsCYB5o4rpYeYXr4XaxgcrRn71oPq_A",
    "iid": "MS4wLjABAAAANwkJuWIRFOzg5uCpDRpMj4OX-QryoDgn-yYlXQnRwQQ",
}

SESSION = {k: v for k, v in SESSION.items() if v}
print("=== 解码后的会话 cookie (%d) ===" % len(SESSION))
for k, v in SESSION.items():
    print("  %-30s %s" % (k, v[:78] + ("..." if len(v) > 78 else "")))

COOKIE_ORDER = ["ttwid", "s_v_web_id", "UIFID", "UIFID_TEMP", "odin_tt",
                "msToken", "sessionid", "sessionid_ss", "sid_tt", "sid_guard",
                "sid_ucp_v1", "ssid_ucp_v1", "uid_tt", "uid_tt_ss",
                "passport_csrf_token", "passport_csrf_token_default",
                "passport_mfa_token", "n_mh", "d_ticket", "csrf_session_id",
                "bit_env", "session_tlb_tag", "__ac_signature",
                "__security_server_data_status", "fpk1", "fpk2"]
COOKIE = "; ".join("%s=%s" % (k, SESSION[k]) for k in COOKIE_ORDER if SESSION.get(k))

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/138.0.0.0 Safari/537.36")
CTX = ssl.create_default_context()
CTX.check_hostname = False
CTX.verify_mode = ssl.CERT_NONE

COMMON = {
    "device_platform": "web_pc", "aid": "6383", "channel": "channel_pc_web",
    "pc_client_type": "1", "version_code": "190500", "version_name": "19.5.0",
    "cookie_enabled": "true", "screen_width": "1707", "screen_height": "1067",
    "browser_language": "zh-CN", "browser_platform": "Win32",
    "browser_name": "Chrome", "browser_version": "138.0.0.0",
    "browser_online": "true", "engine_name": "Blink", "engine_version": "138.0.0.0",
    "os_name": "Windows", "os_version": "10", "cpu_core_num": "20",
    "device_memory": "31", "platform": "PC", "downlink": "10",
    "effective_type": "4g", "round_trip_time": "50",
    "webid": SESSION["webid"],
}

def probe(path, extra=None, label=""):
    q = dict(COMMON)
    if extra:
        q.update(extra)
    qs = urllib.parse.urlencode(q, safe="|")
    url = "https://www.douyin.com" + path + ("&" if "?" in path else "?") + qs
    hdrs = {
        "User-Agent": UA, "Referer": "https://www.douyin.com/", "Origin": "https://www.douyin.com",
        "Cookie": COOKIE,
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "zh-CN,zh;q=0.9",
        "x-tt-passport-csrf-token": SESSION.get("passport_csrf_token", ""),
        "sec-fetch-dest": "empty", "sec-fetch-mode": "cors", "sec-fetch-site": "same-origin",
    }
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=hdrs), timeout=20, context=CTX) as r:
            b = r.read()
            try:
                j = json.loads(b.decode("utf-8", "replace"))
                sc = j.get("status_code")
                mark = "OK " if sc == 0 else "ERR"
                note = ""
                if sc not in (0, None):
                    note = str(j.get("status_msg") or j.get("status_msg_detail") or "")[:70]
                print("  %s %-46s sc=%-6s %8dB  %s" % (mark, (label or path)[:46], sc, len(b), note))
                return j
            except Exception:
                print("  ??  %-46s HTTP %s %dB (non-json)" % (label or path, r.status, len(b)))
                return None
    except urllib.error.HTTPError as e:
        t = e.read()[:130].decode("utf-8", "replace")
        print("  HTTP %-3d %-46s %s" % (e.code, (label or path)[:46], t[:80]))
        return None
    except Exception as e:
        print("  EXC  %-46s %s" % (label or path, e))
        return None


if __name__ == "__main__":
    print("\n=== 用真实会话重测此前被拒接口 ===")
    r = probe("/aweme/v1/web/aweme/detail/", {"aweme_id": "7466446546190276900"}, "detail (was 403 UIFID)")
    if r and r.get("status_code") == 0:
        a = (r.get("aweme_detail") or {})
        print("     -> desc=%s author=%s" % ((a.get("desc") or "")[:40],
              ((a.get("author") or {}).get("nickname") or "")))
    time.sleep(0.8)
    probe("/aweme/v1/web/aweme/post/", {"sec_user_id": SESSION["sec_uid"], "max_cursor": 0, "count": 10}, "user post")
    time.sleep(0.8)
    r = probe("/aweme/v1/web/general/search/single/", {"keyword": "\u6296\u97f3", "offset": 0, "count": 10}, "search (was 2483)")
    if r and r.get("status_code") == 0:
        lst = r.get("data") or []
        print("     -> results=%d" % len(lst) if isinstance(lst, list) else "     -> keys=%s" % list(r.get("data", {}).keys())[:6])
    time.sleep(0.8)
    probe("/aweme/v1/web/aweme/favorite/", {"max_cursor": 0, "count": 10}, "favorite")
    time.sleep(0.8)
    probe("/aweme/v1/web/user/followings/", {"sec_user_id": SESSION["sec_uid"], "count": 10}, "followings")
    time.sleep(0.8)
    probe("/aweme/v1/web/aweme/comment/list/", {"aweme_id": "7466446546190276900", "count": 10}, "comments")
    time.sleep(0.8)
    probe("/aweme/v1/web/notice/count/", {}, "notice count (was sc=8)")
    time.sleep(0.8)
    probe("/aweme/v1/web/aweme/like/", {}, "aweme like")
    time.sleep(0.8)
    probe("/aweme/v1/web/hot/search/list/", {"detail_list": "1"}, "hot search (baseline)")
    time.sleep(0.8)
    probe("/aweme/v1/web/tab/feed/", {"count": 10}, "feed (baseline)")

    json.dump(SESSION, open(_os.path.join(_OUT, "session_final.json"), "w",
                            encoding="utf-8"), ensure_ascii=False, indent=1)
    print("\nwrote out/session_final.json")