# -*- coding: utf-8 -*-
"""抖音视频内容全自动识别引擎（链接/ID 解析 + 元数据 + 热评上下文 + 多模态视觉识图）。

输入任意抖音分享文案、短链 (`https://v.douyin.com/...`)、网页视频链接或纯数字 `aweme_id`，
自动识别视频真实内容并输出结构化摘要，供「给别人视频写评论」与「试测预览」直接围绕视频内容生成自然评论。

识别维度（多信号并发 + 自动降级，单个信号失败绝不阻塞整体）：
1. 视频基础元数据：标题文案、话题标签、作者昵称、背景配乐、POI 地点、图文/视频类型与时长；
2. 评论区热议焦点：并发抓取前 5 条高赞评论，快速捕捉视频里的核心梗、细节或讨论点；
3. AI 视觉画面识别：优先抽取视频封面 / 图文首图（以及可选 `ffmpeg` 中段关键帧），
   通过统一反代多模态模型（Claude / Mistral Vision）客观描述画面主体、动作、场景与醒目字幕。
"""
from __future__ import annotations

import asyncio
import base64
import collections
import json
import logging
import re
import shutil
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urljoin

import httpx

logger = logging.getLogger("console.video_recognizer")

# 30 分钟进程内识别缓存（按 (uid, aweme_id) 隔离并限制 LRU 上限）：同一视频反复试测或批量评论时 0ms 复用
_CACHE_TTL_S = 1800.0
_CACHE_MAX_ENTRIES = 200
_CACHE: "collections.OrderedDict[Tuple[str, str], Tuple[float, Dict[str, Any]]]" = collections.OrderedDict()
_MAX_IMAGE_BYTES = 1_500_000
_MAX_IMAGE_REDIRECTS = 3

_DOUYIN_URL_RE = re.compile(
    r"(https?://[^\s]*?(?:douyin\.com|iesdouyin\.com|douyinvod\.com)[^\s]*)",
    re.I,
)
_PURE_AWEME_ID_RE = re.compile(r"^\d{15,22}$")
_INLINE_VIDEO_ID_RE = re.compile(
    r"(?:/(?:video|note|slides|article)/|(?:modal_id|aweme_id|vid)=)(\d{15,22})",
    re.I,
)
_HASHTAG_RE = re.compile(r"#([^\s#@，。！？、；：,.!?;:]{1,24})")


def looks_like_video_ref(raw: str) -> bool:
    """判断用户输入是否为抖音视频链接、分享文案或纯数字 aweme_id（而非手写的纯文字描述）。"""
    s = str(raw or "").strip()
    if not s:
        return False
    if _PURE_AWEME_ID_RE.fullmatch(s):
        return True
    if _DOUYIN_URL_RE.search(s):
        return True
    if _INLINE_VIDEO_ID_RE.search(s):
        return True
    return False


def _expand_short_url_sync(url: str) -> Tuple[str, str]:
    try:
        from protocol.douyin_client_v5 import resolve_short_url
        final, html = resolve_short_url(url)
        return str(final or ""), str(html or "")
    except Exception:
        return "", ""


def _resolve_aweme_id_sync(raw: str) -> Tuple[str, str]:
    """同步提取 aweme_id（纯数字/长链零外呼，短链域外呼一次展开）。"""
    s = str(raw or "").strip()
    if not s:
        return "", "输入为空"
    if _PURE_AWEME_ID_RE.fullmatch(s):
        return s, ""
    m = _INLINE_VIDEO_ID_RE.search(s)
    if m:
        return m.group(1), ""
    try:
        from .target_resolve import resolve_one
        res = resolve_one(s, "aweme", expand=_expand_short_url_sync)
        aid = str(getattr(res, "aweme_id", "") or "").strip()
        if aid:
            return aid, ""
        return "", str(getattr(res, "reason_code", "") or "未在链接中识别出作品 ID")
    except Exception as exc:
        return "", f"解析链接失败: {exc}"


async def extract_video_id(raw: str) -> Tuple[str, str]:
    """异步提取抖音作品 aweme_id。"""
    return await asyncio.to_thread(_resolve_aweme_id_sync, raw)


def _extract_tags(desc: str, text_extra: Any) -> List[str]:
    tags: List[str] = []
    seen: set[str] = set()
    if isinstance(text_extra, list):
        for it in text_extra:
            if isinstance(it, dict):
                name = str(it.get("hashtag_name") or "").strip().lstrip("#")
                if name and name not in seen:
                    seen.add(name)
                    tags.append(name)
    for m in _HASHTAG_RE.findall(str(desc or "")):
        name = m.strip()
        if name and name not in seen:
            seen.add(name)
            tags.append(name)
    return tags[:8]


def _pick_first_url(obj: Any) -> str:
    if isinstance(obj, str) and obj.startswith(("http://", "https://")):
        return obj
    if isinstance(obj, dict):
        ul = obj.get("url_list")
        if isinstance(ul, list):
            for u in ul:
                if isinstance(u, str) and u.startswith(("http://", "https://")):
                    return u
    return ""


def _extract_metadata(aweme: Dict[str, Any], aweme_id: str) -> Dict[str, Any]:
    desc = str(aweme.get("desc") or "").strip()
    au = aweme.get("author") or {}
    author = str(au.get("nickname") or "").strip()
    va = aweme.get("video") or {}
    mu = aweme.get("music") or {}
    st = aweme.get("statistics") or {}
    poi = aweme.get("poi_info") or {}
    imgs = aweme.get("images") or []
    is_images = isinstance(imgs, list) and len(imgs) > 0

    tags = _extract_tags(desc, aweme.get("text_extra"))
    music_title = str(mu.get("title") or "").strip()
    poi_name = str(poi.get("poi_name") or "").strip()
    duration_ms = va.get("duration") or 0
    try:
        duration_s = round(float(duration_ms) / 1000.0, 1) if duration_ms else 0.0
    except Exception:
        duration_s = 0.0

    # 收集高质量视觉图片 URL（图文优先前 2 张，视频优先 origin_cover / cover）
    image_urls: List[str] = []
    if is_images:
        for im in imgs[:2]:
            u = _pick_first_url(im) or _pick_first_url((im or {}).get("download_url_list"))
            if u and u not in image_urls:
                image_urls.append(u)
    cover = (
        _pick_first_url(va.get("origin_cover"))
        or _pick_first_url(va.get("cover"))
        or _pick_first_url(va.get("dynamic_cover"))
        or (image_urls[0] if image_urls else "")
    )
    if cover and not is_images:
        image_urls.append(cover)

    play_urls: List[str] = []
    if not is_images:
        try:
            from . import play_candidates
            for cand in play_candidates.build(va) or []:
                u = str((cand or {}).get("url") or "").strip()
                if u.startswith(("http://", "https://")) and u not in play_urls:
                    play_urls.append(u)
        except Exception:
            pass
        pa = _pick_first_url(va.get("play_addr"))
        if pa and pa not in play_urls:
            play_urls.append(pa)

    return {
        "aweme_id": str(aweme.get("aweme_id") or aweme_id),
        "kind": "image_text" if is_images else "video",
        "title": desc,
        "author": author,
        "tags": tags,
        "music": music_title,
        "poi": poi_name,
        "duration_s": duration_s,
        "digg_count": int(st.get("digg_count") or 0),
        "comment_count": int(st.get("comment_count") or 0),
        "cover": cover,
        "image_urls": image_urls[:2],
        "play_urls": play_urls[:2],
    }


def _lookup_local_video_meta(store: Any, aweme_id: str) -> Optional[Dict[str, Any]]:
    """当上游详情接口偶发空壳时，尝试从本地已采集库中回退读取该视频基础信息。"""
    if store is None or not aweme_id:
        return None
    try:
        row = store.query_one(
            "SELECT payload FROM my_content WHERE aweme_id=? ORDER BY updated_at DESC LIMIT 1",
            (aweme_id,),
        )
        if row and row.get("payload"):
            obj = json.loads(row["payload"])
            if isinstance(obj, dict) and (obj.get("desc") or obj.get("aweme_id")):
                return obj
    except Exception:
        pass
    try:
        row = store.query_one(
            "SELECT aweme_id, desc, author_name, cover_url FROM lead_videos WHERE aweme_id=? LIMIT 1",
            (aweme_id,),
        )
        if row and row.get("aweme_id"):
            return {
                "aweme_id": row["aweme_id"],
                "desc": row.get("desc") or "",
                "author": {"nickname": row.get("author_name") or ""},
                "video": {"cover": {"url_list": [row["cover_url"]]}} if row.get("cover_url") else {},
            }
    except Exception:
        pass
    return None


async def _download_image_data_url(url: str, timeout: float = 3.5) -> Optional[str]:
    """下载封面/图文图片并转为 data:image/...;base64,...（严格 SSRF 逐跳校验 + 流式上限 1.5MB）。"""
    if not url or not url.startswith(("http://", "https://")):
        return None
    from .plugin_host import _host_permissions_ok, _peer_addr_ok

    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
        "Referer": "https://www.douyin.com/",
    }
    cur = url
    try:
        async with httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=timeout) as client:
            for hop in range(_MAX_IMAGE_REDIRECTS + 1):
                ok, _why = await asyncio.to_thread(_host_permissions_ok, cur)
                if not ok:
                    return None
                async with client.stream("GET", cur, headers=headers) as r:
                    peer_ok, _pwhy = _peer_addr_ok(r.extensions)
                    if not peer_ok:
                        return None
                    if r.status_code in (301, 302, 303, 307, 308):
                        if hop >= _MAX_IMAGE_REDIRECTS:
                            return None
                        loc = (r.headers.get("location") or "").strip()
                        if not loc:
                            return None
                        nxt = urljoin(cur, loc)
                        if cur.lower().startswith("https://") and not nxt.lower().startswith("https://"):
                            return None
                        cur = nxt
                        continue
                    if r.status_code != 200:
                        return None
                    ctype = (r.headers.get("content-type") or "image/jpeg").split(";")[0].strip().lower()
                    if not ctype.startswith("image/"):
                        return None
                    # Claude/Mistral 对 webp/jpeg/png 均支持良好；若是 avif/heic 则尽量跳过以免上游报错
                    if any(x in ctype for x in ("avif", "heic", "heif")):
                        return None
                    cl_hdr = (r.headers.get("content-length") or "").strip()
                    if cl_hdr.isdigit() and int(cl_hdr) > _MAX_IMAGE_BYTES:
                        return None
                    buf = bytearray()
                    async for chunk in r.aiter_bytes():
                        if not chunk:
                            continue
                        buf.extend(chunk)
                        if len(buf) > _MAX_IMAGE_BYTES:
                            return None
                    if not buf:
                        return None
                    b64 = base64.b64encode(bytes(buf)).decode("ascii")
                    return f"data:{ctype};base64,{b64}"
    except Exception:
        return None
    return None


async def _extract_ffmpeg_mid_frame(play_url: str, duration_s: float = 0.0, timeout: float = 4.5) -> Optional[str]:
    """尝试用本机 ffmpeg 从视频流快速抽取 1 张中段关键帧（严格 SSRF 校验 + 协议白名单 + 随机临时文件）。"""
    ff = shutil.which("ffmpeg")
    if not ff or not play_url:
        return None
    from .plugin_host import _host_permissions_ok

    ok, _why = await asyncio.to_thread(_host_permissions_ok, play_url)
    if not ok:
        return None

    seek_s = 1.5
    if duration_s >= 8.0:
        seek_s = min(6.0, round(duration_s * 0.25, 1))
    tmp_path: Optional[Path] = None
    proc = None
    try:
        tmp_fd = tempfile.NamedTemporaryFile(prefix="dy_vrec_", suffix=".jpg", delete=False)
        tmp_path = Path(tmp_fd.name)
        tmp_fd.close()
        cmd = [
            ff, "-y", "-hide_banner", "-loglevel", "error",
            "-protocol_whitelist", "https,http,tls,tcp",
            "-headers", "Referer: https://www.douyin.com/\r\nUser-Agent: Mozilla/5.0\r\n",
            "-ss", str(seek_s),
            "-i", play_url,
            "-frames:v", "1",
            "-vf", "scale=512:-2",
            "-q:v", "6",
            str(tmp_path),
        ]
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        await asyncio.wait_for(proc.wait(), timeout=timeout)
        if tmp_path.is_file():
            raw = tmp_path.read_bytes()
            if 500 < len(raw) < 600_000:
                return "data:image/jpeg;base64," + base64.b64encode(raw).decode("ascii")
    except Exception:
        if proc is not None and proc.returncode is None:
            try:
                proc.kill()
            except Exception:
                pass
    finally:
        if tmp_path is not None:
            try:
                if tmp_path.is_file():
                    tmp_path.unlink()
            except Exception:
                pass
    return None


async def _recognize_visual_frames(
    meta: Dict[str, Any],
    *,
    uid: str = "admin",
    is_admin: bool = True,
    reg: Any = None,
    ds_web: Any = None,
    timeout_s: float = 35.0,
) -> str:
    """利用统一多模态视觉出口识别视频封面/中段画面，返回 25~60 字客观画面摘要。"""
    img_urls = list(meta.get("image_urls") or [])
    play_urls = list(meta.get("play_urls") or [])
    tasks = [_download_image_data_url(u, timeout=3.0) for u in img_urls[:2]]
    if meta.get("kind") == "video" and play_urls:
        tasks.append(_extract_ffmpeg_mid_frame(play_urls[0], float(meta.get("duration_s") or 0.0), timeout=2.5))
    if not tasks:
        return ""

    results = await asyncio.gather(*tasks, return_exceptions=True)
    data_urls = [r for r in results if isinstance(r, str) and r.startswith("data:image/")]
    if not data_urls:
        return ""
    # 最多发 2 张图（封面 + 中段关键帧 / 图文前两图），兼顾速度与识别准度
    data_urls = data_urls[:2]

    hint_title = str(meta.get("title") or "").strip()[:160]
    prompt_text = (
        "请用 25~60 字概括这组抖音视频画面最抓人的核心看点："
        "主角是谁（人/宠物/物品）、正在做什么、神态情绪或反差萌点/笑点是什么，以及画面上醒目的字幕文字（忽略无关墙面、衣柜、风扇等背景杂物）。"
        "只输出一句简洁描述，不要点评、不要加引号、不要写「图中展示了」之类的前缀。"
    )
    if hint_title:
        prompt_text += f"\n（参考原视频标题：{hint_title}）"

    content_parts: List[Dict[str, Any]] = [{"type": "text", "text": prompt_text}]
    for du in data_urls:
        content_parts.append({"type": "image_url", "image_url": {"url": du}})

    try:
        from .ai_proxy_unified import unified_chat_non_stream
        res = await asyncio.wait_for(
            unified_chat_non_stream(
                {
                    "model": "auto",
                    "messages": [{"role": "user", "content": content_parts}],
                    "max_tokens": 120,
                    "temperature": 0.2,
                    "thinking": False,
                    "reasoning_effort": "none",
                    "stream": False,
                },
                uid=uid,
                is_admin=is_admin,
                reg=reg,
                ds_web=ds_web,
                timeout=timeout_s,
            ),
            timeout=timeout_s + 1.0,
        )
        if not res.get("ok"):
            return ""
        data = res.get("data") or {}
        txt = str((((data.get("choices") or [{}])[0].get("message") or {}).get("content")) or "").strip()
        txt = re.sub(r"\s+", " ", txt).strip("“”\"' ")
        return txt[:180]
    except Exception as exc:
        logger.debug("[video_recognizer] visual recognition skipped: %s", exc)
        return ""


async def _fetch_hot_comments(ac: Any, aweme_id: str, timeout: float = 4.0) -> List[str]:
    """抓取视频前几条高赞评论摘要，补充评论区语境（超时/失败静默返回空）。"""
    if ac is None or not aweme_id:
        return []
    try:
        cm = await asyncio.wait_for(ac.comments_batch(aweme_id, max_items=6), timeout=timeout)
        items = (cm or {}).get("items") or []
        out: List[str] = []
        for c in items:
            txt = re.sub(r"\s+", " ", str((c or {}).get("text") or "").strip())
            if len(txt) >= 4 and txt not in out:
                out.append(txt[:60])
            if len(out) >= 3:
                break
        return out
    except Exception:
        return []


def build_recognized_summary(
    meta: Dict[str, Any],
    *,
    visual_summary: str = "",
    hot_comments: Optional[List[str]] = None,
) -> str:
    """将多维度识别信号拼成精炼、结构化的视频内容摘要。"""
    parts: List[str] = []
    if visual_summary:
        parts.append(f"画面内容：{visual_summary}")
    title = str(meta.get("title") or "").strip()
    if title:
        parts.append(f"视频标题/文案：{title[:260]}")
    tags = meta.get("tags") or []
    if tags:
        parts.append("话题标签：" + " ".join(f"#{t}" for t in tags[:6]))
    author = str(meta.get("author") or "").strip()
    if author:
        parts.append(f"作者：{author}")
    music = str(meta.get("music") or "").strip()
    if music and music not in title:
        parts.append(f"配乐：{music[:50]}")
    poi = str(meta.get("poi") or "").strip()
    if poi:
        parts.append(f"地点：{poi[:40]}")
    hots = [h for h in (hot_comments or []) if h]
    if hots:
        parts.append("评论区网友在聊：" + " / ".join(hots[:3]))
    return "；".join(parts)


async def recognize_video(
    raw_or_id: str,
    *,
    ac: Any = None,
    store: Any = None,
    reg: Any = None,
    ds_web: Any = None,
    uid: str = "admin",
    is_admin: bool = True,
    with_vision: bool = True,
    with_comments: bool = True,
    force_refresh: bool = False,
    vision_timeout_s: float = 35.0,
) -> Dict[str, Any]:
    """从抖音链接 / 分享文案 / aweme_id 全自动识别视频内容。"""
    aid, err = await extract_video_id(raw_or_id)
    if not aid:
        return {
            "ok": False,
            "error": err or "未能从输入中识别出抖音作品 ID，请粘贴完整分享链接或 19 位数字视频 ID",
        }

    now = time.time()
    cache_key = (str(uid or "admin"), aid)
    cached = _CACHE.get(cache_key)
    if cached and (now - cached[0]) >= _CACHE_TTL_S:
        _CACHE.pop(cache_key, None)
        cached = None
    if cached and not force_refresh:
        # 若此前未做视觉识别但本次请求需要视觉，则补一次；否则直接秒回缓存
        if (not with_vision) or cached[1].get("visual_summary"):
            _CACHE.move_to_end(cache_key)
            return {**cached[1], "cached": True}

    aweme: Optional[Dict[str, Any]] = None
    detail_err = ""
    if ac is not None:
        try:
            d = await asyncio.wait_for(ac.aweme_detail(aid), timeout=10.0)
            if isinstance(d, dict) and d.get("aweme_id") and d.get("ok") is not False:
                aweme = d
            elif isinstance(d, dict):
                detail_err = str(d.get("hint") or d.get("status_msg") or "")
        except Exception as exc:
            detail_err = str(exc)

    if aweme is None:
        aweme = _lookup_local_video_meta(store, aid)

    if aweme is None:
        # 最后兜底：如果能拉到热评，也允许仅凭热评识别视频大意；否则返回清晰错误
        hots_only = await _fetch_hot_comments(ac, aid, timeout=4.0) if with_comments else []
        if not hots_only:
            return {
                "ok": False,
                "aweme_id": aid,
                "error": detail_err or "未能获取到该视频详情（可能已删除、私密或账号登录态需刷新），请换一条链接或手动补充描述",
            }
        aweme = {"aweme_id": aid, "desc": "", "author": {"nickname": ""}}

    meta = _extract_metadata(aweme, aid)

    # 并发执行：AI 视觉画面识别 + 热评语义提取
    vision_coro = (
        _recognize_visual_frames(
            meta, uid=uid, is_admin=is_admin, reg=reg, ds_web=ds_web, timeout_s=vision_timeout_s
        )
        if with_vision
        else asyncio.sleep(0, result="")
    )
    comments_coro = (
        _fetch_hot_comments(ac, aid, timeout=4.0)
        if with_comments
        else asyncio.sleep(0, result=[])
    )
    visual_summary, hot_comments = await asyncio.gather(vision_coro, comments_coro)
    visual_summary = str(visual_summary or "").strip()
    hot_comments = list(hot_comments or [])

    signals: List[str] = []
    if meta.get("title") or meta.get("tags"):
        signals.append("标题与标签")
    if visual_summary:
        signals.append("AI 画面视觉识别")
    if hot_comments:
        signals.append("评论区热议焦点")
    if meta.get("music"):
        signals.append("背景配乐")

    summary = build_recognized_summary(meta, visual_summary=visual_summary, hot_comments=hot_comments)
    if not summary:
        return {
            "ok": False,
            "aweme_id": aid,
            "error": "该视频暂无标题、画面和评论信息可供识别，请手动补充简短描述",
        }

    result = {
        "ok": True,
        "cached": False,
        "aweme_id": meta["aweme_id"],
        "kind": meta["kind"],
        "title": meta["title"],
        "author": meta["author"],
        "tags": meta["tags"],
        "music": meta["music"],
        "poi": meta["poi"],
        "duration_s": meta["duration_s"],
        "cover": meta["cover"],
        "visual_summary": visual_summary,
        "hot_comments": hot_comments,
        "signals": signals,
        "recognized_summary": summary,
    }
    _CACHE[cache_key] = (now, result)
    _CACHE.move_to_end(cache_key)
    while len(_CACHE) > _CACHE_MAX_ENTRIES:
        _CACHE.popitem(last=False)
    return result
