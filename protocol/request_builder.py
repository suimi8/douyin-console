"""
douyin PC (8.7.0) protocol request builder.

Pure-HTTP reconstruction of the request construction chain confirmed in the
Electron main/renderer bundles:

  URL      = {origin}{path}?{iA fingerprint}&{iN public}&{user params}
  queryParams merge order = {...iA(), ...iN, ...user}   (page_wallpaper.js:ij)
  headers  = AnnieSession injected headers + content-type default
             (main_bridge2/net_request.js:request)
  GET handler identity = main_bridge2/net_request.js:request  ("GET")
  POST     = same request() with body
  TCC      = ly + lb + "-" + env   (x-tt-env from getEnvHeader)

Signature (X-Bogus / a_bogus / msToken) is produced by www.douyin.com remote
acrawler JS and is NOT present in any local dy_key / asar / node / dll file.
Bridge-path requests (wallpaper ij) do NOT sign. Remote web path (aweme/v1 web
endpoints via www.douyin.com origin) typically requires acrawler output.

AnnieSession actual injected headers come from native CansMain.init(config)
-> config.session.headers. Not recoverable statically; fill at runtime or use
the static defaults below.
"""

from __future__ import annotations
import os

import hashlib
import json
import random
import string
import time
from urllib.parse import urlencode, quote, urlparse, parse_qsl
from typing import Any, Dict, Iterable, List, Optional, Tuple


# ---------------------------------------------------------------------------
# Origins (confirmed from dy_key/page_wallpaper.js + settings + tcc)
# ---------------------------------------------------------------------------

ORIGIN_WEBAPP = "https://www.douyin.com"
ORIGIN_TOUTIAO = "https://api.toutiaoapi.com"
ORIGIN_MCS = "https://mcs.zijieapi.com"
ORIGIN_MCS_OVERSEA = "https://maliva-mcs.byteoversea.com"
ORIGIN_TCC = "https://lf3-config.bytetcc.com"

# TCC path constants (page_wallpaper.js @446194 / @446230)
TCC_LY = ORIGIN_TCC
TCC_LB = "/obj/tcc-config-web/tcc-v2-data-douyin.pc.web-default"

# App identity (root_package.json)
APP_AID = 6383
APP_VERSION = "8.7.0"
APP_BUILD_ID = "495279540"
APP_NAME = "douyin"
BROWSER_BID = "electron_douyin_pc"
DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    f"AppleWebKit/537.36 (KHTML, like Gecko) Chrome/{APP_VERSION}.0.0.0 Safari/537.36"
)


# ---------------------------------------------------------------------------
# iN  public params  (page_wallpaper.js @393642)
# ---------------------------------------------------------------------------

def build_public_params() -> Dict[str, Any]:
    """iN — public request params, always present on webapp bridge requests."""
    return {
        "device_platform": "webapp",
        "aid": APP_AID,
        "channel": "channel_pc_web",
    }


# ---------------------------------------------------------------------------
# iA  fingerprint  (page_wallpaper.js @391369, full field list)
# ---------------------------------------------------------------------------

class Fingerprint:
    """iA — web fingerprint built by UAParser (new iO().getResult())."""

    __slots__ = (
        "cookie_enabled", "screen_width", "screen_height",
        "browser_language", "browser_platform", "browser_name",
        "browser_version", "browser_online", "engine_name",
        "engine_version", "os_name", "os_version", "cpu_core_num",
        "device_memory", "platform", "downlink", "effective_type",
        "round_trip_time",
    )

    def __init__(
        self,
        *,
        screen_width: int = 1920,
        screen_height: int = 1080,
        browser_language: str = "zh-CN",
        browser_platform: str = "Win32",
        browser_name: str = "Chrome",
        browser_version: str = "",
        browser_online: bool = True,
        engine_name: str = "Blink",
        engine_version: str = "",
        os_name: str = "Windows",
        os_version: str = "",          # default ""
        cpu_core_num: str = "",        # default ""
        device_memory: str = "",       # default ""
        platform: str = "PC",
        downlink: float = 10.0,
        effective_type: str = "4g",
        round_trip_time: int = 50,
        cookie_enabled: bool = True,
    ):
        self.cookie_enabled = cookie_enabled
        self.screen_width = screen_width
        self.screen_height = screen_height
        self.browser_language = browser_language
        self.browser_platform = browser_platform
        self.browser_name = browser_name
        self.browser_version = browser_version or f"{APP_VERSION}.0.0.0"
        self.browser_online = browser_online
        self.engine_name = engine_name
        self.engine_version = engine_version or self.browser_version
        self.os_name = os_name
        self.os_version = os_version
        self.cpu_core_num = cpu_core_num
        self.device_memory = device_memory
        self.platform = platform
        self.downlink = downlink
        self.effective_type = effective_type
        self.round_trip_time = round_trip_time

    def to_dict(self) -> Dict[str, Any]:
        return {
            "cookie_enabled": self.cookie_enabled,
            "screen_width": self.screen_width,
            "screen_height": self.screen_height,
            "browser_language": self.browser_language,
            "browser_platform": self.browser_platform,
            "browser_name": self.browser_name,
            "browser_version": self.browser_version,
            "browser_online": self.browser_online,
            "engine_name": self.engine_name,
            "engine_version": self.engine_version,
            "os_name": self.os_name,
            "os_version": self.os_version,
            "cpu_core_num": self.cpu_core_num,
            "device_memory": self.device_memory,
            "platform": self.platform,
            "downlink": self.downlink,
            "effective_type": self.effective_type,
            "round_trip_time": self.round_trip_time,
        }


def build_fingerprint(fp: Optional[Fingerprint] = None) -> Dict[str, Any]:
    return (fp or Fingerprint()).to_dict()


# ---------------------------------------------------------------------------
# Session headers (AnnieSession / net_request)
# ---------------------------------------------------------------------------

def build_common_headers(
    *,
    ttwid: str = "",
    ms_token: str = "",
    extra: Optional[Dict[str, str]] = None,
    x_tt_env: str = "",
    x_use_boe: bool = False,
    x_use_ppe: bool = False,
    referer: str = "https://www.douyin.com/",
    origin: str = "https://www.douyin.com",
    user_agent: str = DEFAULT_UA,
) -> Dict[str, str]:
    """
    Headers used on the wire.

    net_request.js applies: delete null/undefined keys, then injects
      content-type: application/json; charset=utf-8   (when body present)

    AnnieSession.onBeforeSendHeaders merges config.session.headers (native)
    and sets x-tt-env / X-USE-BOE / x-use-ppe from env/channel.
    """
    h: Dict[str, str] = {
        "content-type": "application/json; charset=utf-8",
        "user-agent": user_agent,
        "origin": origin,
        "referer": referer,
        "accept": "*/*",
        "accept-language": "zh-CN,zh;q=0.9",
    }
    if ttwid:
        h["ttwid"] = ttwid
    if ms_token:
        h["cookie"] = f"msToken={ms_token}"
    if x_tt_env:
        h["x-tt-env"] = x_tt_env
    if x_use_boe:
        h["X-USE-BOE"] = "1"
    if x_use_ppe:
        h["x-use-ppe"] = "1"
    if extra:
        h.update({k: v for k, v in extra.items() if v is not None})
    # drop empty values (net_request deletes null/undefined)
    return {k: v for k, v in h.items() if v not in (None, "")}


# ---------------------------------------------------------------------------
# Query-string builder (mirrors net_request.js objectToQueryString)
# ---------------------------------------------------------------------------

def _qs_val(v: Any) -> str:
    if isinstance(v, (dict, list)):
        return quote(json.dumps(v, ensure_ascii=False, separators=(",", ":")))
    return quote(str(v), safe="")


def build_query_string(params: Dict[str, Any]) -> str:
    """
    objectToQueryString: skip undefined/null; stringify objects/arrays;
    encodeURIComponent values. Booleans become 'true'/'false'.
    """
    parts: List[str] = []
    for k, v in params.items():
        if v is None:
            continue
        if isinstance(v, bool):
            parts.append(f"{k}={'true' if v else 'false'}")
        else:
            parts.append(f"{k}={_qs_val(v)}")
    return "&".join(parts)


# ---------------------------------------------------------------------------
# Unified request builder  (the "ij" + net_request path)
# ---------------------------------------------------------------------------

def build_common_params(
    user_params: Optional[Dict[str, Any]] = None,
    fp: Optional[Fingerprint] = None,
) -> Dict[str, Any]:
    """
    Full queryParams for a bridge GET:
      {...iA fingerprint, ...iN public, ...user}
    """
    merged = build_fingerprint(fp)
    merged.update(build_public_params())
    if user_params:
        merged.update(user_params)
    return merged


def build_request(
    path: str,
    params: Optional[Dict[str, Any]] = None,
    *,
    body: Any = None,
    method: str = "GET",
    origin: str = ORIGIN_WEBAPP,
    fingerprint: bool = True,
    ttwid: str = "",
    ms_token: str = "",
    x_tt_env: str = "",
    x_use_boe: bool = False,
    x_use_ppe: bool = False,
    referer: str = "https://www.douyin.com/",
    user_agent: str = DEFAULT_UA,
    extra_headers: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """
    Build a complete request descriptor.

    Returns dict:
      method, url, headers, body, params (full queryParams used)
    """
    method = method.upper()
    if fingerprint:
        qp = build_common_params(params)
    else:
        qp = dict(params or {})

    qs = build_query_string(qp)
    url = f"{origin}{path}" + (f"?{qs}" if qs else "")

    headers = build_common_headers(
        ttwid=ttwid,
        ms_token=ms_token,
        x_tt_env=x_tt_env,
        x_use_boe=x_use_boe,
        x_use_ppe=x_use_ppe,
        referer=referer,
        origin=origin,
        user_agent=user_agent,
        extra=extra_headers,
    )

    body_str: Optional[str] = None
    if body is not None:
        if isinstance(body, (dict, list)):
            body_str = json.dumps(body, ensure_ascii=False)
        else:
            body_str = str(body)
        headers.setdefault("content-type", "application/json; charset=utf-8")

    return {
        "method": method,
        "url": url,
        "headers": headers,
        "body": body_str,
        "params": qp,
        "origin": origin,
        "path": path,
        "signed": False,  # bridge path — no acrawler signature
    }


# ---------------------------------------------------------------------------
# TCC config URL builder
# ---------------------------------------------------------------------------

def build_tcc_url(env: Optional[str] = None) -> str:
    """
    tcc = ly + lb [+ "-" + env]
    env comes from getEnvHeader() -> x-tt-env.
    """
    base = f"{TCC_LY}{TCC_LB}"
    if env:
        return f"{base}-{env}"
    return base


# ---------------------------------------------------------------------------
# browserClient init payload (page_wallpaper.js @330078)
# ---------------------------------------------------------------------------

def build_browser_client_init(
    *,
    page: str = "",
    user_id: str = "",   # ttwid
    device_id: str = "", # guid
    version: str = APP_VERSION,
    build_id: str = APP_BUILD_ID,
    is_mas: bool = False,
) -> Dict[str, Any]:
    return {
        "bid": BROWSER_BID,
        "pid": page,
        "userId": user_id,
        "deviceId": device_id,
        "release": f"{version}-{build_id}",
        "version": version,
        "guid": device_id,
        "ttWid": user_id,
        "isMas": is_mas,
        "buildId": build_id,
    }


# ---------------------------------------------------------------------------
# Template builders for the ~7 core endpoint families
# ---------------------------------------------------------------------------

def build_aweme_second(count: int = 10, cursor: int = 0, **kw) -> Dict[str, Any]:
    """GET /aweme/v1/web/aweme/second/"""
    return build_request(
        "/aweme/v1/web/aweme/second/",
        {"count": count, "cursor": cursor, **kw},
    )


def build_ab_params(platform: str = "pc", **kw) -> Dict[str, Any]:
    """GET /aweme/v1/web/ab/params/"""
    return build_request(
        "/aweme/v1/web/ab/params/",
        {"platform": platform, **kw},
    )


def build_user_profile_other(sec_uid: str, **kw) -> Dict[str, Any]:
    """GET /aweme/v1/web/user/profile/other/"""
    return build_request(
        "/aweme/v1/web/user/profile/other/",
        {"sec_user_id": sec_uid, **kw},
    )


def build_search(keyword: str, offset: int = 0, count: int = 10, **kw) -> Dict[str, Any]:
    """GET /aweme/v1/web/search/"""
    return build_request(
        "/aweme/v1/web/search/",
        {"keyword": keyword, "offset": offset, "count": count, **kw},
    )


def build_comment_list(item_id: str, cursor: int = 0, count: int = 10, **kw) -> Dict[str, Any]:
    """GET /aweme/v1/web/comment/list/"""
    return build_request(
        "/aweme/v1/web/comment/list/",
        {"aweme_id": item_id, "cursor": cursor, "count": count, **kw},
    )


def build_aweme_detail(item_id: str, **kw) -> Dict[str, Any]:
    """GET /aweme/v1/web/aweme/detail/"""
    return build_request(
        "/aweme/v1/web/aweme/detail/",
        {"aweme_id": item_id, **kw},
    )


def build_wallpaper_item(
    count: int = 20, cursor: int = 0, version: int = 2,
    need_aweme_image: bool = False, **kw
) -> Dict[str, Any]:
    """
    GET /aweme/v1/web/wallpaper/item/
    Confirmed call-site merge: {count:20, cursor, version:2, need_aweme_image}
    """
    return build_request(
        "/aweme/v1/web/wallpaper/item/",
        {
            "count": count,
            "cursor": cursor,
            "version": version,
            "need_aweme_image": need_aweme_image,
            **kw,
        },
    )


# ---------------------------------------------------------------------------
# Minimal real HTTP sender (stdlib only) for smoke-test
# ---------------------------------------------------------------------------

def send(req: Dict[str, Any], timeout: float = 10.0):
    """
    Execute with urllib. Returns (status, headers, body_text).
    Signature must be attached by an external acrawler step when required.
    """
    import urllib.request

    data = req["body"].encode("utf-8") if req["body"] is not None else None
    r = urllib.request.Request(
        req["url"],
        data=data,
        headers=req["headers"],
        method=req["method"],
    )
    try:
        with urllib.request.urlopen(r, timeout=timeout) as resp:
            return resp.status, dict(resp.headers), resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read().decode("utf-8", "replace")


# ---------------------------------------------------------------------------
# CLI self-check (prints builders, no network)
# ---------------------------------------------------------------------------

def _demo() -> None:
    out_lines = []

    def p(title, obj):
        out_lines.append(f"===== {title} =====")
        if isinstance(obj, dict) and "url" in obj:
            out_lines.append(f"METHOD : {obj['method']}")
            out_lines.append(f"URL    : {obj['url']}")
            out_lines.append(f"BODY   : {obj['body']}")
            out_lines.append("HEADERS:")
            for k, v in obj["headers"].items():
                out_lines.append(f"  {k}: {v}")
            out_lines.append(f"PARAMS : {json.dumps(obj['params'], ensure_ascii=False, sort_keys=True)[:400]}")
        else:
            out_lines.append(json.dumps(obj, ensure_ascii=False, indent=2, sort_keys=True)[:1200])
        out_lines.append("")

    p("iN public params", build_public_params())
    p("iA fingerprint", build_fingerprint())
    p("merged common (iA+iN)", build_common_params({"count": 20}))
    p("TCC url (no env)", build_tcc_url())
    p("TCC url (env=channel)", build_tcc_url("channel"))
    p("browserClient init", build_browser_client_init(
        page="main", user_id="<ttwid>", device_id="<guid>"))

    p("aweme second", build_aweme_second())
    p("ab params", build_ab_params())
    p("user profile other", build_user_profile_other("MS4wLjABAAAA_test"))
    p("search", build_search("python", count=10))
    p("comment list", build_comment_list("7123456789012345678"))
    p("aweme detail", build_aweme_detail("7123456789012345678"))
    p("wallpaper item", build_wallpaper_item(cursor=0))

    # merge-order proof
    merged = build_common_params({"zzz_last": 1})
    keys = list(merged.keys())
    out_lines.append("===== merge order proof =====")
    out_lines.append(f"fingerprint first : {keys[0]}")
    out_lines.append(f"public mid        : device_platform@{keys.index('device_platform')}")
    out_lines.append(f"user last         : zzz_last@{keys.index('zzz_last')}")
    out_lines.append("")

    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), r"protocol\request_builder_demo.txt")
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(out_lines))
    print(f"wrote {path}")


if __name__ == "__main__":
    _demo()
