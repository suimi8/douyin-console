# -*- coding: utf-8 -*-
"""直播录像：每路一个 ffmpeg 进程，FLV 原画 + 音频 + 10 分钟分段。

设计要点
--------
* 只做 **remux (-c copy)**：不转码，CPU 几乎为 0；实测原画约 7.7 Mbps，
  约 3.4 GB/小时/路。
* 拉流地址来自 ``room_info`` 的 ``stream_url.flv_pull_url``（带 sign，
  实测可直接访问，CORS=*）。录制前现取，避免 URL 过期。
* 自动模式：只录「采集房间」里已加入监控且正在直播的房间；手动模式：
  只认 API 显式启动。两种模式可通过 ``record.auto`` 热切换。
* 低磁盘保护：剩余空间低于 ``record.min_free_gb`` 时停止全部录制。
* 分段：``-f segment -segment_time 600``，文件名带主播名 + 房间号 + 时间。
"""
from __future__ import annotations

import asyncio
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from collections import deque
from datetime import datetime
from pathlib import Path
from typing import Any, Deque, Dict, List, Optional, Set, Tuple

from . import ffmpeg_utils
from . import live as livemod


def _notify(owner_id, level, category, title, message, payload=None, dedup_key=""):
    try:
        from console import notify_hub
        fn = getattr(notify_hub, "safe_emit", None)
        if fn:
            fn(owner_id or "", level, category, title, message, payload=payload, dedup_key=dedup_key)
        else:
            notify_hub.emit_notification(owner_id or "", level, category, title, message, payload=payload, dispatch_webhooks=False)
    except Exception:
        pass

PROJECT_ROOT = Path(__file__).resolve().parent.parent
_BAD_NAME = re.compile(r'[\\/:*?"<>|()\[\]%\r\n\t]+')
_FFMPEG_ENV = "DY_FFMPEG"

#: 单次自动清理的删除上限（条数 / 容量 GB）。
#: 没有上限的话，一次清理可能把整个录像库删光：用户毫无感知，
#: 事后也无法回溯「到底删了什么」，同时「磁盘不足 → 停录像」的保护
#: 会退化成「一删就全没」，而不是渐进回收。
_CLEANUP_MAX_FILES = 200
_CLEANUP_MAX_GB = 4.0

#: 磁盘压力回收时，只动「早于该时长」的旧文件（小时）。
#: 当天刚录的成片往往正是用户要留的，不该在磁盘紧张时被清掉。
_RECLAIM_MIN_AGE_H = 24.0

#: 磁盘回收的最小间隔（秒）：tick 每 10 秒跑一次，别每次都全盘扫。
_RECLAIM_INTERVAL_S = 300.0

#: 越权访问别人账号时返回的哨兵目录名（不可能与真实目录同名）。
_FORBIDDEN_DIR = "__forbidden__"


def _sanitize(name: str, fallback: str) -> str:
    text = _BAD_NAME.sub("_", (name or "").strip())
    text = re.sub(r"_{2,}", "_", text).strip(" ._")
    return (text[:60] or fallback)


def _room_pattern(anchor: str, room_id: str) -> str:
    """录像文件名模板。

    P3-15 (2026-11-06 审计): room_id 在 resolve_stream 失败兜底/异常数据
    路径上可能带 ``../`` ``..\\`` 之类片段, 直接拼进 strftime 模板会产出
    路径穿越的文件名 —— 拼接前必须过 :func:`_sanitize`（anchor 调用方
    已清洗过, 这里统一再兜一道）。
    """
    return "%s_%s_%%Y%%m%%d_%%H%%M%%S.mp4" % (
        _sanitize(str(anchor), "room"), _sanitize(str(room_id), "room"))


#: P3-16: 拉流地址协议白名单 —— ffmpeg ``-i`` 只接受 http(s)/rtmp(s)。
#: ``file://`` 等本地协议一律拒绝, 防「拉流地址」被用来读本地文件。
_STREAM_URL_RE = re.compile(r"^(https?|rtmps?)://", re.IGNORECASE)


from .live_stream_quality import (
    collect_stream_candidates,
    select_best_stream,
    validate_live_stream_url,
)


def check_stream_url(url: str) -> str:
    """校验拉流 URL 必须是安全的 http/https/rtmp/rtmps，防 SSRF/凭据注入/CRLF。"""
    return validate_live_stream_url(url, enforce_cdn_whitelist=False)


def find_ffmpeg() -> str:
    """定位完整版 ffmpeg (委托给全仓统一 ffmpeg_utils)。"""
    return ffmpeg_utils.find_ffmpeg() or ""


_SEG_ROOM_TS_RE = re.compile(r"_(\d{6,25})_(\d{8})_(\d{6})(?:_完整)?$")
_SEG_TS_ONLY_RE = re.compile(r"_(\d{8})_(\d{6})(?:_完整)?$")


def _parse_segment_filename(stem: str) -> Tuple[str, float]:
    """从录像分段文件名 stem 提取 ``(room_id, started_at_ts)``；解析失败返回空值。"""
    text = str(stem or "")
    m = _SEG_ROOM_TS_RE.search(text)
    if m:
        rid, ymd, hms = m.group(1), m.group(2), m.group(3)
        try:
            ts = datetime.strptime(f"{ymd}_{hms}", "%Y%m%d_%H%M%S").timestamp()
        except ValueError:
            ts = 0.0
        return rid, ts
    m2 = _SEG_TS_ONLY_RE.search(text)
    if m2:
        ymd, hms = m2.group(1), m2.group(2)
        try:
            ts = datetime.strptime(f"{ymd}_{hms}", "%Y%m%d_%H%M%S").timestamp()
        except ValueError:
            ts = 0.0
        return "", ts
    return "", 0.0


def _looks_like_mp4(path: Path) -> bool:
    try:
        with path.open("rb") as fp:
            head = fp.read(32)
        return len(head) >= 12 and (head[4:8] == b"ftyp" or b"ftyp" in head)
    except OSError:
        return False


def _free_gb(path: Path) -> float:
    try:
        target = path if path.exists() else PROJECT_ROOT
        return shutil.disk_usage(str(target)).free / (1024 ** 3)
    except Exception:                                    # noqa: BLE001
        return 0.0


class _Session:
    """一路录制会话 (ffmpeg 子进程 + 元数据)。"""

    def __init__(self, account_id: str, room_id: str, anchor_name: str,
                 out_dir: Path, pattern: str, source: str,
                 anchor_id: str = "") -> None:
        self.account_id = account_id
        self.room_id = room_id
        self.anchor_name = anchor_name
        self.anchor_id = anchor_id
        self.out_dir = out_dir
        self.pattern = pattern
        self.source = source
        self.proc: Optional[subprocess.Popen] = None
        self.started_at = time.time()
        self.status = "starting"
        self.error = ""
        self.pid: Optional[int] = None
        self.stderr: Deque[str] = deque(maxlen=30)
        self._reader: Optional[threading.Thread] = None
        self.restarts = 0

    @property
    def key(self) -> str:
        return "%s:%s" % (self.account_id, self.room_id)

    def _read_stderr(self) -> None:
        proc = self.proc
        if proc is None or proc.stderr is None:
            return
        try:
            for raw in proc.stderr:
                line = raw.decode("utf-8", "replace").rstrip()
                if line:
                    self.stderr.append(line[:300])
        except Exception:                                # noqa: BLE001
            pass

    def launch(self, ffmpeg: str, url: str, segment_s: int,
               audio: bool) -> None:
        from .live import WEB_HEADERS
        # P3-16: 单点兜底 —— 所有调用方传入的拉流 URL 都必须过协议白名单,
        # 拒绝 file:// 等本地协议经 ffmpeg -i 读任意文件。
        url = check_stream_url(url)
        ua = WEB_HEADERS.get("User-Agent") or ""
        self.out_dir.mkdir(parents=True, exist_ok=True)
        out = self.pattern
        proxy_args: List[str] = []
        if self.account_id:
            try:
                from .accounts import store
                acct = store().get(self.account_id)
                if hasattr(acct, "get_ffmpeg_proxy_args"):
                    proxy_args = acct.get_ffmpeg_proxy_args()
                elif getattr(acct, "proxy_url", None):
                    proxy_args = ["-http_proxy", str(acct.proxy_url)]
            except Exception:
                pass
        args = [ffmpeg, "-hide_banner", "-loglevel", "warning",
                "-fflags", "+genpts"]
        if proxy_args:
            args += proxy_args
        args += ["-user_agent", ua,
                "-headers", "Referer: https://live.douyin.com/\r\n",
                "-i", url,
                "-map", "0:v:0"]
        if audio:
            args += ["-map", "0:a:0?"]
        args += ["-c", "copy",
                 "-f", "segment",
                 "-segment_time", str(max(60, int(segment_s))),
                 "-reset_timestamps", "1",
                 "-segment_format", "mp4",
                 # 分片 MP4: moov 在文件头，进程被强杀也能播放已写入的部分。
                 "-segment_format_options", "movflags=frag_keyframe+empty_moov",
                 "-strftime", "1",
                 out]
        flags = 0
        if os.name == "nt":
            # CREATE_NO_WINDOW 在无控制台父进程下仍会拉起 conhost.exe（多一个黑窗口）。
            flags = getattr(subprocess, "DETACHED_PROCESS", 0)
        self.proc = subprocess.Popen(
            args, cwd=str(self.out_dir), stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE, creationflags=flags)
        self.pid = self.proc.pid
        self.status = "recording"
        self._reader = threading.Thread(target=self._read_stderr,
                                        name="rec-stderr-%s" % self.room_id,
                                        daemon=True)
        self._reader.start()

    def running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def public(self) -> Dict[str, Any]:
        return {
            "key": self.key,
            "account_id": self.account_id,
            "room_id": self.room_id,
            "anchor_name": self.anchor_name,
            "anchor_id": self.anchor_id,
            "source": self.source,
            "status": self.status if self.running() or self.status == "starting"
            else ("exited" if self.proc is not None and not self.error
                  else "error"),
            "pid": self.pid,
            "started_at": self.started_at,
            "uptime_s": round(time.time() - self.started_at, 1)
            if self.running() else 0,
            "out_dir": str(self.out_dir),
            "file_prefix": self.pattern.replace("_%Y%m%d_%H%M%S.mp4", ""),
            "restarts": self.restarts,
            "error": self.error,
            "stderr_tail": list(self.stderr)[-6:],
        }


class LiveRecorder:
    """录像任务总管 (单例)。"""

    TICK_S = 10.0

    def __init__(self, store: Any, settings: Any) -> None:
        self.store = store
        self.settings = settings
        self.sessions: Dict[str, _Session] = {}
        self._lock = asyncio.Lock()
        self._task: Optional[asyncio.Task] = None
        self._stopping = False
        self._last_disk_log = 0.0
        self._last_cleanup = 0.0
        self._last_warn = 0.0
        self._last_reclaim = 0.0
        self._stream_cache: Dict[str, Tuple[float, Dict[str, Any]]] = {}
        self.last_error = ""
        self.ffmpeg = find_ffmpeg()
        #: 正在被 ffmpeg 写入的成片路径（合并中），这些文件禁止删除。
        self._merge_outputs: Set[str] = set()
        self._merge_lock = threading.Lock()
        #: 录像目录归属表缓存 ``(时间戳, 表)``。
        self._owner_cache: Optional[Tuple[float, Dict[str, Set[str]]]] = None
        #: 已索引到 recording_segments 的文件快照 ``abs_path -> (size, mtime)``。
        self._indexed_segments: Dict[str, Tuple[int, float]] = {}
        self._seg_index_lock = threading.Lock()

    # ------------------------------------------------------------- 生命周期
    def start(self) -> None:
        if self._task is not None and not self._task.done():
            return
        self._stopping = False
        self._task = asyncio.create_task(self._loop(), name="live-recorder")

    async def stop(self) -> None:
        self._stopping = True
        task = self._task
        self._task = None
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
        await self.stop_all(reason="shutdown")

    async def _loop(self) -> None:
        while not self._stopping:
            try:
                await self._tick()
            except asyncio.CancelledError:
                raise
            except Exception as exc:                     # noqa: BLE001
                self.last_error = "%s: %s" % (type(exc).__name__, exc)
            await asyncio.sleep(self.TICK_S)

    # ------------------------------------------------------------- 配置
    def _cfg(self, key: str, default: Any) -> Any:
        try:
            return self.settings.get("record." + key, default)
        except Exception:                                # noqa: BLE001
            return default

    def _auto_enabled(self) -> bool:
        """自动录制开关。缺失或读取失败一律按关闭处理（REQ-3.2a）。"""
        try:
            return bool(self.settings.get("record.auto", False))
        except Exception:                                # noqa: BLE001
            return False

    def out_root(self) -> Path:
        env_dir = os.environ.get("DY_RECORD_DIR")
        if env_dir and env_dir.strip():
            p = Path(env_dir.strip())
            p.mkdir(parents=True, exist_ok=True)
            return p
        raw = str(self._cfg("dir", "") or "").strip()
        if raw and raw != "视频":
            path = Path(raw)
            if not path.is_absolute():
                path = PROJECT_ROOT / path
            path.mkdir(parents=True, exist_ok=True)
            return path
        if os.name != "nt" and os.path.isdir("/opt/douyin-console"):
            rec_dir = Path("/opt/douyin-console/recordings")
        else:
            rec_dir = PROJECT_ROOT / "recordings"
        try:
            rec_dir.mkdir(parents=True, exist_ok=True)
        except Exception:
            pass
        return rec_dir

    def _limit(self) -> int:
        try:
            return max(1, min(50, int(self._cfg("max_concurrent", 8))))
        except Exception:                                # noqa: BLE001
            return 8

    def _running_count(self) -> int:
        return sum(1 for s in self.sessions.values() if s.running())

    # ------------------------------------------------------------- 租户归属
    @staticmethod
    def _tenant_scope() -> Tuple[str, bool]:
        """当前请求的租户作用域 ``(owner_id, is_admin)``。

        仅当不处于 HTTP 请求链且无用户上下文时（后台守护 tick 自动清理）
        按管理员处理；HTTP 链内匿名/空上下文一律 fail-closed。
        """
        try:
            from .auth import get_current_user, current_user_var, in_http_request_var
            if current_user_var.get() is None and not in_http_request_var.get():
                return ("admin", True)
            u = get_current_user() or {}
        except Exception:                                # noqa: BLE001
            return ("", False)
        return (str(u.get("id") or ""),
                str(u.get("role") or "") == "admin")

    def _account_dir_map(self) -> Dict[str, Tuple[str, str]]:
        """``account_id -> (新录像目录名, owner_id)``。

        目录名取账号 label，但 label 是用户自定义的，不同租户很可能
        重名。重名时给**新写入**的目录加账号 ID 后缀，否则两个租户的
        录像会落进同一目录、互相可见互相删。

        保证生成的目录名**全局唯一**：后缀名本身也可能撞上别人的 label
        （例如 A 的 label 恰好叫 ``默认账号_<B的ID前缀>``），所以逐个
        校验并继续加长后缀。
        """
        accounts = self._all_accounts()
        bases: Dict[str, str] = {}
        base_owners: Dict[str, Set[str]] = {}
        for acct in accounts:
            aid = acct.account_id
            base = _sanitize(str(getattr(acct, "label", "") or ""), aid)
            bases[aid] = base
            base_owners.setdefault(base, set()).add(
                str(getattr(acct, "owner_id", "admin") or "admin"))
        # 先给"不重名"的账号定下目录名 (就是 label 本身), 再处理重名的。
        # 否则 A 的后缀名可能正好撞上 C 的 label。
        out: Dict[str, Tuple[str, str]] = {}
        used: Set[str] = set()
        collided: List[str] = []
        for acct in accounts:
            aid = acct.account_id
            base = bases[aid]
            owner = str(getattr(acct, "owner_id", "admin") or "admin")
            if len(base_owners.get(base, set())) > 1:
                collided.append(aid)
                continue
            name = base
            if name in used:              # 同租户内两个账号 label 相同
                collided.append(aid)
                continue
            used.add(name)
            out[aid] = (name, owner)
        # 重名的：加账号 ID 后缀, 并保证既不撞已用名, 也不撞任何 label。
        labels = set(bases.values())
        for aid in collided:
            base = bases[aid]
            owner = None
            for acct in accounts:
                if acct.account_id == aid:
                    owner = str(getattr(acct, "owner_id", "admin") or "admin")
                    break
            name = ""
            for cut in (8, 12, len(aid)):
                cand = "%s_%s" % (base, aid[:cut])
                if cand not in used and cand not in labels:
                    name = cand
                    break
            if not name:
                # 后缀仍撞名: 加序号, 保证唯一。
                idx = 2
                while True:
                    cand = "%s_%s_%d" % (base, aid, idx)
                    if cand not in used and cand not in labels:
                        name = cand
                        break
                    idx += 1
            used.add(name)
            out[aid] = (name, owner or "admin")
        return out

    def _label_owners(self) -> Dict[str, Set[str]]:
        """账号 label（目录基名） -> owner_id 集合。"""
        owners: Dict[str, Set[str]] = {}
        for acct in self._all_accounts():
            base = _sanitize(str(getattr(acct, "label", "") or ""),
                             acct.account_id)
            owners.setdefault(base, set()).add(
                str(getattr(acct, "owner_id", "admin") or "admin"))
        return owners

    @staticmethod
    def _all_accounts() -> List[Any]:
        """全部账号（跨租户）—— 用于判定目录归属与重名。"""
        try:
            from .accounts import store as account_store
            return list(account_store().list())
        except Exception:                                # noqa: BLE001
            return []

    def _dir_owners(self) -> Dict[str, Set[str]]:
        """录像目录名 -> owner_id 集合。

        同时登记**历史未加后缀**的基名目录：跨租户重名时，那个老目录
        里混着多个租户的录像，必须登记成"多人共享"，普通租户才看不到
        （否则就成了跨租户泄漏口）。
        """
        owners: Dict[str, Set[str]] = {}
        # 实际写入用的目录名 (可能带后缀)。
        for _aid, (name, owner) in self._account_dir_map().items():
            owners.setdefault(name, set()).add(owner)
        # 历史未加后缀的基名目录: 跨租户重名时归多人, 独占时归其主人。
        for acct in self._all_accounts():
            base = _sanitize(str(getattr(acct, "label", "") or ""),
                             acct.account_id)
            owner = str(getattr(acct, "owner_id", "admin") or "admin")
            owners.setdefault(base, set()).add(owner)
        return {k: v for k, v in owners.items() if v}

    def _owners_cached(self) -> Dict[str, Set[str]]:
        """带短 TTL 的归属表（扫描上千文件时别反复解密账号库）。"""
        now = time.time()
        if self._owner_cache and now - self._owner_cache[0] < 30.0:
            return self._owner_cache[1]
        owners = self._dir_owners()
        self._owner_cache = (now, owners)
        return owners

    def _dir_visible(self, top_dir: str) -> bool:
        """某个顶层目录对当前租户是否可见/可操作。

        * 管理员：全部可见。
        * 归属唯一的账号目录：只有目录主人可见。
        * 跨租户重名的历史目录（无后缀）：视为共享目录，普通租户不可见。
        * 未知/未归属目录（不在 owners 中）：对普通租户 fail-closed 不可见 (MED-01)。
        """
        owner_id, is_admin = self._tenant_scope()
        if is_admin:
            return True
        if not owner_id:
            return False
        name = str(top_dir or "")
        owners = self._owners_cached()
        if name not in owners:
            return False
        ows = owners.get(name) or set()
        if len(ows) > 1:
            return False
        return owner_id in ows

    def _path_allowed(self, top_dir: str) -> bool:
        """相对路径的顶层目录是否允许当前租户操作。"""
        return self._dir_visible(top_dir)

    def account_dir_name(self, account_id: Optional[str]) -> str:
        """账号隔离目录名：优先账号 label，回退 account_id。

        越权访问别的租户的账号时, ``client_for`` 会抛 PermissionError;
        这里不能把异常吞掉后返回一个"看起来像目录名"的值 (否则调用方
        会拿它去批量清理别人的文件), 也不能返回空串 —— 空串在
        ``cleanup_files(account=...)`` 里是"不过滤", 反而会误删本租户
        的全部文件。返回一个绝无可能命中的哨兵值, 让上层匹配不到任何
        目录 (即"什么也不删")。
        """
        if not account_id:
            return ""
        try:
            from .accounts import client_for
            _client, acct = client_for(account_id)
        except PermissionError:
            return _FORBIDDEN_DIR
        except Exception:                                # noqa: BLE001
            return _sanitize(str(account_id), _FORBIDDEN_DIR)
        aid = acct.account_id
        mapped = self._account_dir_map().get(aid)
        if mapped:
            return mapped[0]
        return _sanitize(str(getattr(acct, "label", "") or ""), aid)

    # ------------------------------------------------------------- 录像库
    def is_in_library(self, account_id: str, room_id: str = "",
                      anchor_id: str = "") -> bool:
        """是否已手动加入录像库（唯一录制许可来源）。"""
        st = getattr(self, "store", None)
        if st is None:
            return False
        try:
            rows = st.list_library(account_id)
        except Exception:                                # noqa: BLE001
            return False
        for row in rows:
            if not int(row.get("enabled") or 0):
                continue
            row_anchor = str(row.get("anchor_id") or "")
            if anchor_id and row_anchor == str(anchor_id):
                if room_id and str(row.get("room_id") or "") != str(room_id):
                    try:
                        st.update_library(account_id, row_anchor,
                                          room_id=str(room_id))
                    except Exception:                # noqa: BLE001
                        pass
                return True
            if room_id and str(row.get("room_id") or "") == str(room_id):
                return True
        return False

    def library_view(self, account_id: str) -> List[Dict[str, Any]]:
        """录像库列表 + 直播/录像状态（供 UI 显示「开始录制 / 停止」）。"""
        st = getattr(self, "store", None)
        if st is None:
            return []
        try:
            rows = st.list_library(account_id)
        except Exception:                                # noqa: BLE001
            return []
        try:
            followed = {str(r.get("anchor_id")): r
                        for r in st.list_followed(account_id)}
        except Exception:                                # noqa: BLE001
            followed = {}
        monitored = self._monitored()
        out: List[Dict[str, Any]] = []
        for row in rows:
            item = dict(row)
            anchor = str(row.get("anchor_id") or "")
            room_id = str(row.get("room_id") or "")
            live: Optional[bool] = None
            for m_rid, info in monitored.items():
                if str(info.get("account_id") or "") != account_id:
                    continue
                if (info.get("anchor_id") and
                        str(info["anchor_id"]) == anchor) or \
                        (room_id and m_rid == room_id):
                    live = bool(info.get("live"))
                    room_id = room_id or m_rid
                    break
            if live is None and anchor in followed:
                live = int(followed[anchor].get("live_status") or 0) == 1
                room_id = room_id or str(followed[anchor].get("room_id") or "")
            session = None
            for sess in self.sessions.values():
                if sess.account_id != account_id:
                    continue
                if (sess.anchor_id and sess.anchor_id == anchor) or \
                        (room_id and sess.room_id == room_id):
                    if sess.running() or sess.status == "starting":
                        session = sess
                        break
            item["room_id"] = room_id
            item["live"] = live
            item["followed"] = anchor in followed
            item["recording"] = session is not None
            item["session_status"] = session.status if session else ""
            item["source"] = session.source if session else ""
            out.append(item)
        return out

    # ------------------------------------------------------------- 拉流
    def _room_info(self, account_id: Optional[str], room_id: str) -> Dict[str, Any]:
        from .accounts import client_for
        client, acct = client_for(account_id)
        try:
            return livemod.room_info(client, acct, room_id)
        finally:
            try:
                client.close()
            except Exception:                            # noqa: BLE001
                pass

    def resolve_stream(self, account_id: Optional[str], room_id: str,
                       quality: Optional[str] = None,
                       force: bool = False) -> Dict[str, Any]:
        """返回 {ok, status, anchor, web_rid, flv, hls, quality, error}。

        带 60 秒缓存，播放器/录像共用，避免每列都打 70KB 的 room_info。
        ``force=True`` 跳过缓存 (播放器报错重试时用)。
        """
        key = "%s:%s" % (account_id or "", room_id)
        now = time.time()
        hit = self._stream_cache.get(key)
        if hit and not force and now - hit[0] < 60:
            return hit[1]
        try:
            resp = self._room_info(account_id, room_id)
        except Exception as exc:                         # noqa: BLE001
            return {"ok": False, "error": "%s: %s" % (type(exc).__name__, exc)}
        data = (resp or {}).get("data") or {}
        status = data.get("status")
        su = data.get("stream_url") or {}
        flv_map = su.get("flv_pull_url") or {}
        hls_map = su.get("hls_pull_url_map") or {}
        candidates = collect_stream_candidates(su, enforce_cdn_whitelist=False)
        want = (quality or str(self._cfg("resolution", "FULL_HD1"))
                or "FULL_HD1")
        order = [want] + [x for x in ("4K", "ORIGIN", "FULL_HD1", "HD1", "SD1", "SD2")
                         if x != want]
        flv = ""
        hls = ""
        picked = ""
        for res in order:
            if not flv and flv_map.get(res):
                flv = str(flv_map[res])
                picked = res
            if not hls and hls_map.get(res):
                hls = str(hls_map[res])
        if not flv:
            for c in candidates:
                if c.kind == "flv":
                    flv, picked = c.url, picked or c.quality
                    break
        if not hls:
            for c in candidates:
                if c.kind == "hls":
                    hls = c.url
                    if not picked:
                        picked = c.quality
                    break
        quality_metrics = None
        if candidates and bool(self._cfg("probe_quality", False)):
            best_cand, best_meas = select_best_stream(candidates)
            if best_cand is not None:
                if best_cand.kind == "flv":
                    flv = best_cand.url
                else:
                    hls = best_cand.url
                picked = best_cand.quality
                if best_meas is not None:
                    quality_metrics = {
                        "width": best_meas.width,
                        "height": best_meas.height,
                        "fps": best_meas.fps,
                        "kbps": round(best_meas.kbps, 1),
                    }
        owner = data.get("owner") or {}
        out = {
            "ok": bool(flv or hls),
            "status": status,
            "live": status == 2,
            "anchor": str(owner.get("nickname") or ""),
            "anchor_id": str(owner.get("id_str") or owner.get("id") or ""),
            "web_rid": str(owner.get("web_rid") or ""),
            "title": str(data.get("title") or ""),
            "quality": picked or want,
            "flv": flv,
            "hls": hls,
            "candidates_count": len(candidates),
            "quality_metrics": quality_metrics,
        }
        if not out["ok"]:
            out["error"] = "room_info 未返回拉流地址 (status=%s)" % status
        self._stream_cache[key] = (now, out)
        return out

    def _owner_for_account(self, account_id: Optional[str]) -> str:
        if not account_id:
            return ""
        try:
            mapped = self._account_dir_map().get(str(account_id))
            if mapped and mapped[1]:
                return str(mapped[1])
        except Exception:                                # noqa: BLE001
            pass
        return ""

    # ------------------------------------------------------------- 启动/停止
    async def start_rooms(self, room_ids: List[str],
                          account_id: Optional[str] = None,
                          source: str = "manual") -> Dict[str, Any]:
        async with self._lock:
            # 先并发把所有房间的拉流地址取好，再连续 spawn：8 路录制的
            # 起录时间差从数秒压到几十毫秒（同步录像）。
            prefetched = await self._prefetch(room_ids, account_id)
            results = []
            for rid in room_ids:
                results.append(await self._start_one(
                    str(rid), account_id, source, prefetched.get(str(rid))))
            return {"ok": any(r.get("ok") for r in results) if results else True,
                    "results": results, "running": self._running_count()}

    async def _prefetch(self, room_ids: List[str],
                        account_id: Optional[str]) -> Dict[str, Dict[str, Any]]:
        ids = [str(x) for x in (room_ids or [])]
        if not ids or not account_id:
            return {}
        try:
            from .accounts import client_for
            _client, acct = client_for(account_id)
            aid = acct.account_id
        except Exception:                                # noqa: BLE001
            return {}
        infos = await asyncio.gather(
            *[asyncio.to_thread(self.resolve_stream, aid, rid, None)
              for rid in ids],
            return_exceptions=True)
        return {rid: info for rid, info in zip(ids, infos)
                if isinstance(info, dict)}

    async def start_monitored(self,
                              account_id: Optional[str] = None) -> Dict[str, Any]:
        """手动一键录制：只录「录像库」里且在播的房间（白名单）。"""
        async with self._lock:
            targets = []
            for rid, info in self._monitored().items():
                if not info.get("live"):
                    continue
                if account_id and info.get("account_id") != account_id:
                    continue
                if not self.is_in_library(str(info.get("account_id") or ""),
                                          rid, str(info.get("anchor_id") or "")):
                    continue
                targets.append((rid, info))
            prefetched = await self._prefetch([rid for rid, _ in targets],
                                              account_id)
            results = []
            for rid, info in targets:
                results.append(await self._start_one(
                    rid, info.get("account_id"), "library",
                    prefetched.get(rid)))
            if not targets:
                return {"ok": True, "results": [],
                        "message": "录像库中没有正在直播的房间",
                        "running": self._running_count()}
            return {"ok": any(r.get("ok") for r in results),
                    "results": results, "running": self._running_count()}

    async def _start_one(self, room_id: str, account_id: Optional[str],
                         source: str,
                         prefetched: Optional[Dict[str, Any]] = None
                         ) -> Dict[str, Any]:
        from .accounts import client_for
        try:
            _client, acct = client_for(account_id)
            aid = acct.account_id
        except Exception as exc:                         # noqa: BLE001
            return {"ok": False, "room_id": room_id,
                    "error": "账号不可用: %s" % exc}
        key = "%s:%s" % (aid, room_id)
        old = self.sessions.get(key)
        if old is not None and old.running():
            return {"ok": True, "room_id": room_id, "status": "already",
                    "key": key}
        # 多账号隔离下仍只允许同一 room_id 全局录一路：若别的账号正在录，
        # 直接复用那一路，避免重复下载同一主播的直播流。
        for other in self.sessions.values():
            if other.room_id == room_id and other.running():
                return {"ok": True, "room_id": room_id,
                        "status": "already_room", "key": other.key,
                        "account_id": other.account_id}
        if not self.ffmpeg:
            return {"ok": False, "room_id": room_id,
                    "error": "未找到完整版 ffmpeg (tools/ffmpeg)"}
        limit = self._limit()
        if self._running_count() >= limit:
            return {"ok": False, "room_id": room_id,
                    "error": "已达同时录制上限 %d (record.max_concurrent)" % limit}
        min_free = 0.0
        try:
            min_free = float(self._cfg("min_free_gb", 10.0))
        except Exception:                                # noqa: BLE001
            min_free = 0.0
        free = _free_gb(self.out_root())
        if min_free > 0 and free < min_free:
            return {"ok": False, "room_id": room_id,
                    "error": "磁盘剩余 %.1fGB < 保护阈值 %.1fGB"
                             % (free, min_free)}
        info = prefetched or await asyncio.to_thread(
            self.resolve_stream, aid, room_id, None)
        if not info.get("ok"):
            return {"ok": False, "room_id": room_id,
                    "error": info.get("error") or "拉流失败"}
        if not info.get("live"):
            return {"ok": False, "room_id": room_id,
                    "error": "房间未开播 (status=%s)" % info.get("status")}
        anchor_id = str(info.get("anchor_id") or "")
        if not self.is_in_library(aid, room_id, anchor_id):
            return {"ok": False, "room_id": room_id, "need_library": True,
                    "error": "未加入录像库，禁止录像；请先在「录像库」页手动添加"}
        anchor = _sanitize(info.get("anchor") or "", room_id)
        # 多账号隔离: 视频/<账号目录>/<主播>/ ；旧库里的单层目录仍可回看。
        # 目录名走 _account_dir_map()：跨租户 label 重名时带账号 ID 后缀，
        # 否则两个租户的录像会落进同一目录，互相可见、互相删。
        label = self._account_dir_map().get(aid, (None, ""))[0] or \
            _sanitize(str(getattr(acct, "label", "") or ""), aid)
        out_dir = self.out_root() / label / anchor
        try:
            out_dir.mkdir(parents=True, exist_ok=True)
        except Exception as exc:                         # noqa: BLE001
            return {"ok": False, "room_id": room_id,
                    "error": "创建目录失败: %s" % exc}
        pattern = _room_pattern(anchor, room_id)
        session = _Session(aid, room_id, anchor, out_dir, pattern, source,
                           anchor_id=anchor_id)
        url = info.get("flv") or info.get("hls") or ""
        try:
            # P3-16: 协议白名单 —— file:// 等非流协议直接拒录。
            url = check_stream_url(url)
        except RuntimeError as exc:
            return {"ok": False, "room_id": room_id, "error": str(exc)}
        try:
            segment_s = int(self._cfg("segment_s", 600))
            audio = bool(self._cfg("audio", True))
            session.launch(self.ffmpeg, url, segment_s, audio)
        except Exception as exc:                         # noqa: BLE001
            return {"ok": False, "room_id": room_id,
                    "error": "ffmpeg 启动失败: %s" % exc}
        self.sessions[key] = session
        await self._log("live.record.start",
                        {"room_id": room_id, "account_id": aid,
                         "source": source, "quality": info.get("quality"),
                         "anchor": anchor, "out_dir": str(out_dir),
                         "pid": session.pid})
        _notify(
            self._owner_for_account(aid),
            "info",
            "live",
            "直播录制已开始 · %s" % anchor,
            "房间 %s（画质 %s）已启动录制" % (room_id, info.get("quality") or "-"),
            payload={"room_id": room_id, "account_id": aid, "anchor": anchor,
                     "quality": info.get("quality"), "source": source},
            dedup_key="live_rec_start:%s:%s" % (aid, room_id),
        )
        return {"ok": True, "room_id": room_id, "key": key,
                "status": "recording", "pid": session.pid,
                "out_dir": str(out_dir), "quality": info.get("quality")}

    async def stop_rooms(self, room_ids: Optional[List[str]] = None,
                         account_id: Optional[str] = None,
                         reason: str = "manual") -> Dict[str, Any]:
        async with self._lock:
            targets = []
            ids = set(str(x) for x in (room_ids or []))
            for key, session in list(self.sessions.items()):
                if account_id and session.account_id != account_id:
                    continue
                if ids and session.room_id not in ids:
                    continue
                targets.append((key, session))
            # 并发优雅退出：多路同步停录，而不是逐个等 12 秒。
            if targets:
                await asyncio.gather(
                    *[asyncio.to_thread(self._terminate, s)
                      for _, s in targets])
            for key, session in targets:
                self.sessions.pop(key, None)
                try:
                    await asyncio.to_thread(self._index_session_segments, session)
                except Exception:                        # noqa: BLE001
                    pass
                await self._log("live.record.stop",
                                {"room_id": session.room_id,
                                 "account_id": session.account_id,
                                 "reason": reason,
                                 "source": session.source})
                if reason == "disk_low":
                    _notify(
                        self._owner_for_account(session.account_id),
                        "error",
                        "live",
                        "磁盘不足，直播录制已停止 · %s" % session.anchor_name,
                        "房间 %s 因磁盘空间低于阈值已自动停录" % session.room_id,
                        payload={"room_id": session.room_id, "account_id": session.account_id,
                                 "anchor": session.anchor_name, "reason": reason},
                        dedup_key="live_rec_disk_low:%s:%s" % (session.account_id, session.room_id),
                    )
                elif reason != "shutdown":
                    _notify(
                        self._owner_for_account(session.account_id),
                        "success",
                        "live",
                        "直播录制已完成 · %s" % session.anchor_name,
                        "房间 %s 录制已结束（原因：%s）" % (session.room_id, reason),
                        payload={"room_id": session.room_id, "account_id": session.account_id,
                                 "anchor": session.anchor_name, "reason": reason,
                                 "source": session.source},
                    )
            return {"ok": True, "stopped": len(targets),
                    "running": self._running_count()}

    async def stop_all(self, reason: str = "manual") -> Dict[str, Any]:
        return await self.stop_rooms(None, None, reason)

    def _terminate(self, session: _Session) -> None:
        proc = session.proc
        if proc is None:
            return
        try:
            if proc.poll() is None and proc.stdin is not None:
                # ffmpeg 的交互式退出: 写完当前分片才会落 moov，直接
                # TerminateProcess 会留下 "moov atom not found" 的坏文件。
                try:
                    proc.stdin.write(b"q\n")
                    proc.stdin.flush()
                except Exception:                        # noqa: BLE001
                    pass
                try:
                    proc.wait(timeout=12)
                except subprocess.TimeoutExpired:
                    proc.terminate()
                    try:
                        proc.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        proc.kill()
        except Exception:                                # noqa: BLE001
            pass
        session.status = "stopped"

    # ------------------------------------------------------------- 采集器钩子
    async def on_collector_added(self, account_id: str, room_id: str) -> None:
        # 录像必须手动启动：加入监控只登记「可录制」，不创建 ffmpeg 会话。
        await self._log("live.record.available",
                        {"room_id": str(room_id), "account_id": account_id,
                         "source": "collector_added",
                         "auto_start_supported": False})

    async def on_collector_removed(self, account_id: str,
                                   room_id: str) -> None:
        key = "%s:%s" % (account_id, str(room_id))
        session = self.sessions.get(key)
        if session is None:
            return
        async with self._lock:
            await asyncio.to_thread(self._terminate, session)
            self.sessions.pop(key, None)
        try:
            await asyncio.to_thread(self._index_session_segments, session)
        except Exception:                                # noqa: BLE001
            pass
        await self._log("live.record.stop",
                        {"room_id": str(room_id), "account_id": account_id,
                         "reason": "monitor_removed", "source": session.source})

    # ------------------------------------------------------------- 监控
    async def _tick(self) -> None:
        # 存量自动源会话按租户「无人值守自动录制」开关决定：未开启的才收敛停录。
        for key, session in list(self.sessions.items()):
            if session.source != "auto":
                continue
            keep_auto = False
            try:
                mapped = self._account_dir_map().get(session.account_id)
                oid = str(mapped[1] or "").strip() if mapped else ""
                if oid and hasattr(self.store, "get_autopilot_rule"):
                    ap_rule = self.store.get_autopilot_rule(oid)
                    keep_auto = bool(ap_rule.get("enabled") and ap_rule.get("auto_record_on_live", True))
            except Exception:                            # noqa: BLE001
                keep_auto = False
            if keep_auto:
                continue
            await asyncio.to_thread(self._terminate, session)
            self.sessions.pop(key, None)
            await self._log("live.record.stop",
                            {"room_id": session.room_id,
                             "account_id": session.account_id,
                             "reason": "auto_start_retired",
                             "source": session.source})
        min_free = 0.0
        try:
            min_free = float(self._cfg("min_free_gb", 10.0))
        except Exception:                                # noqa: BLE001
            min_free = 0.0
        free = _free_gb(self.out_root())
        await self._check_disk_warn(free)
        if min_free > 0 and free < min_free:
            # 磁盘不足：先回收历史录像腾空间，只停录并不能腾出空间
            # （旧文件还占着，磁盘会一直卡在低位，录制长期不可用）。
            # 回收有节流, 别每个 tick (10s) 都去扫盘。
            if time.time() - self._last_reclaim >= _RECLAIM_INTERVAL_S:
                self._last_reclaim = time.time()
                reclaimed = await asyncio.to_thread(self.reclaim_for_disk,
                                                    min_free)
                if reclaimed.get("deleted"):
                    await self._log("live.record.reclaim", reclaimed)
                    free = _free_gb(self.out_root())
            if free < min_free and self.sessions:
                await self.stop_all(reason="disk_low")
                await self._alert(
                    "record_disk_stop", "磁盘不足，已停止全部录像", "critical",
                    value=round(free, 2), unit="GB",
                    context={"threshold_gb": min_free})
                if time.time() - self._last_disk_log > 300:
                    self._last_disk_log = time.time()
                    await self._log("live.record.disk_low",
                                    {"free_gb": round(free, 2),
                                     "threshold_gb": min_free})
                return
        monitored = self._monitored()
        # 1) 回收已退出的 ffmpeg
        for key, session in list(self.sessions.items()):
            if session.running() or session.status == "starting":
                continue
            code = session.proc.returncode if session.proc else None
            tail = "; ".join(list(session.stderr)[-2:])
            session.status = "exited" if code == 0 else "error"
            session.error = tail or ("ffmpeg exit=%s" % code)
            await self._log("live.record.exit",
                            {"room_id": session.room_id,
                             "account_id": session.account_id,
                             "code": code, "error": session.error[:200]})
            if code not in (0, None):
                await self._alert(
                    "record_failed", "录像中断 (ffmpeg 异常退出)", "warn",
                    value=code, unit="", room_id=session.room_id,
                    account_id=session.account_id,
                    context={"anchor": session.anchor_name,
                             "error": session.error[:200]})
                _notify(
                    self._owner_for_account(session.account_id),
                    "error",
                    "live",
                    "直播录制异常中断 · %s" % session.anchor_name,
                    "房间 %s 录制断流或退出 (code=%s): %s" % (session.room_id, code, session.error[:120]),
                    payload={"room_id": session.room_id, "account_id": session.account_id,
                             "anchor": session.anchor_name, "code": code,
                             "error": session.error[:200]},
                    dedup_key="live_rec_err:%s:%s" % (session.account_id, session.room_id),
                )
            else:
                _notify(
                    self._owner_for_account(session.account_id),
                    "success",
                    "live",
                    "直播录制已完成 · %s" % session.anchor_name,
                    "房间 %s 录制流已正常结束" % session.room_id,
                    payload={"room_id": session.room_id, "account_id": session.account_id,
                             "anchor": session.anchor_name, "code": code},
                )
            # 异常退出不重启：只告警并移出会话表（REQ-3.5a）。
            self.sessions.pop(key, None)
            try:
                await asyncio.to_thread(self._index_session_segments, session)
            except Exception:                            # noqa: BLE001
                pass
        # 1.5) 录制中的会话实时索引已切分落盘的旧分片（边录边自动触发无人值守剪辑）
        for session in list(self.sessions.values()):
            if session.running():
                try:
                    await asyncio.to_thread(self._index_session_segments, session)
                except Exception:                        # noqa: BLE001
                    pass
        # 2) 不再自动补录：录像只能由用户手动「开始录制」或由开播监控无人值守触发。

        # 3) 移除/下播的房间停止录制
        stop_offline = bool(self._cfg("stop_on_offline", True))
        if stop_offline:
            to_stop = []
            for key, session in list(self.sessions.items()):
                if session.source not in ("auto", "library"):
                    continue
                info = monitored.get(session.room_id)
                # info is None 只表示「采集器未在监控该房间」，不代表已下播；
                # 仅当采集器明确判定 offline（连续多轮 room_info 均非直播中）
                # 才按「下播」停止，避免无人值守录制被 10s tick 误杀后反复拉起。
                if info is not None and info.get("offline"):
                    to_stop.append(session.room_id)
            if to_stop:
                await self.stop_rooms(to_stop, reason="offline")
        # 3.5) 录像库被移除/停用的会话立即停止（白名单实时生效）。
        for key, session in list(self.sessions.items()):
            if session.source != "library":
                continue
            if not self.is_in_library(session.account_id, session.room_id,
                                      session.anchor_id):
                await asyncio.to_thread(self._terminate, session)
                self.sessions.pop(key, None)
                try:
                    await asyncio.to_thread(self._index_session_segments, session)
                except Exception:                        # noqa: BLE001
                    pass
                await self._log("live.record.library_stop",
                                {"room_id": session.room_id,
                                 "account_id": session.account_id,
                                 "anchor_id": session.anchor_id})
        # 4) 自动源会话已在 tick 开头统一收敛，此处不再重复处理。
        # 5) 自动清理：按天数 / 按主播配额（间隔由 cleanup_interval_s 控制）
        interval = 3600.0
        try:
            interval = float(self._cfg("cleanup_interval_s", 3600))
        except Exception:                                # noqa: BLE001
            interval = 3600.0
        if time.time() - self._last_cleanup >= max(60.0, interval):
            self._last_cleanup = time.time()
            try:
                res = await asyncio.to_thread(self.auto_cleanup)
                if res.get("deleted"):
                    await self._log("live.record.cleanup", res)
            except Exception as exc:                     # noqa: BLE001
                self.last_error = "cleanup: %s: %s" % (type(exc).__name__, exc)

    # ------------------------------------------------------------- 告警
    async def _alert(self, key: str, label: str, severity: str = "warn",
                     value: Any = None, unit: str = "",
                     room_id: str = "", account_id: str = "",
                     context: Optional[Dict[str, Any]] = None) -> None:
        """录像失败 / 磁盘告警接入统一告警器（含冷却与 webhook）。"""
        item = {"key": key, "label": label, "severity": severity,
                "value": value, "unit": unit, "room_id": room_id or None,
                "account_id": account_id or None,
                "cooldown_s": 600, "context": context or {},
                "ts": time.time()}
        try:
            from .alerting import get_alerter
            alerter = get_alerter()
        except Exception:                                # noqa: BLE001
            alerter = None
        if alerter is None:
            await self._log("live.record.alert", item)
            return
        try:
            await alerter.emit(item)
        except Exception as exc:                         # noqa: BLE001
            self.last_error = "alert: %s: %s" % (type(exc).__name__, exc)

    async def _check_disk_warn(self, free: float) -> None:
        try:
            warn = float(self._cfg("disk_warn_gb", 20.0))
        except Exception:                                # noqa: BLE001
            warn = 0.0
        if warn <= 0 or free >= warn:
            return
        if time.time() - self._last_warn < 1800:
            return
        self._last_warn = time.time()
        await self._alert("record_disk_low", "录像磁盘空间不足", "warn",
                          value=round(free, 2), unit="GB",
                          context={"threshold_gb": warn})

    def _monitored(self) -> Dict[str, Dict[str, Any]]:
        """采集器当前监控的直播间状态 (room_id -> {account_id, live, offline})。"""
        out: Dict[str, Dict[str, Any]] = {}
        try:
            from .collector import all_managers
            managers = all_managers()
        except Exception:                                # noqa: BLE001
            return out
        for manager in managers:
            for room_id, rc in list(getattr(manager, "rooms", {}).items()):
                try:
                    out[str(room_id)] = {
                        "account_id": manager.account_id,
                        "anchor_id": str(getattr(rc, "anchor_id", "") or ""),
                        "live": getattr(rc, "room_status", None) == 2,
                        "offline": (getattr(rc, "offline_cycles", 0) >= 3
                                    or getattr(rc, "stop_event", None)
                                    is not None
                                    and rc.stop_event.is_set()),
                    }
                except Exception:                        # noqa: BLE001
                    continue
        return out

    # ------------------------------------------------------------- 录像文件
    def _scan_all(self) -> List[Dict[str, Any]]:
        """扫描录像目录，返回带内部 Path 的清单（时间倒序）。

        目录布局兼容两种：
        * 新: ``视频/<账号>/<主播>/<主播>_<room>_<时间>.mp4``
        * 旧: ``视频/<主播>/...``
        """
        root = self.out_root()
        files: List[Dict[str, Any]] = []
        if not root.is_dir():
            return files
        for path in root.rglob("*.mp4"):
            try:
                st = path.stat()
            except OSError:
                continue
            rel = path.relative_to(root)
            parts = rel.parts
            if len(parts) >= 3:
                account, anchor = parts[0], parts[1]
            elif len(parts) == 2:
                account, anchor = "", parts[0]
            else:
                account, anchor = "", ""
            room_id = ""
            found = re.search(r"_(\d{6,25})_\d{8}_\d{6}$", path.stem)
            if found:
                room_id = found.group(1)
            files.append({
                "path": str(rel).replace("\\", "/"),
                "name": path.name,
                "anchor": anchor,
                "account": account,
                "room_id": room_id,
                "size": st.st_size,
                "mtime": st.st_mtime,
                "merged": "_完整" in path.stem,
                # 顶层目录：租户隔离判定用（account 层可能为空，旧布局没有）
                "top": rel.parts[0] if rel.parts else "",
                "abs": path,
            })
        files.sort(key=lambda x: -float(x.get("mtime") or 0))
        try:
            self._sync_segments_to_store(files)
        except Exception:                                # noqa: BLE001
            pass
        return files

    def _dir_account_owner_map(self) -> Dict[str, Tuple[str, str]]:
        """顶层目录名 -> ``(account_id, owner_id)``（用于录像分段归属索引）。"""
        mapping: Dict[str, Tuple[str, str]] = {}
        try:
            for aid, (dir_name, owner_id) in self._account_dir_map().items():
                if dir_name and dir_name not in mapping:
                    mapping[dir_name] = (str(aid), str(owner_id or ""))
        except Exception:                                # noqa: BLE001
            pass
        try:
            for dir_name, owners in self._owners_cached().items():
                if dir_name not in mapping and len(owners) == 1:
                    mapping[dir_name] = ("", str(next(iter(owners)) or ""))
        except Exception:                                # noqa: BLE001
            pass
        return mapping

    def _index_segment_file(
        self,
        path: Path,
        *,
        owner_id: str = "",
        account_id: str = "",
        room_id: str = "",
        anchor: str = "",
        mtime: Optional[float] = None,
        size_bytes: Optional[int] = None,
        allow_probe: bool = True,
    ) -> bool:
        """将单个录像分段写入 ``recording_segments``，异常静默不阻断主流程。"""
        st = getattr(self, "store", None)
        if st is None or not hasattr(st, "upsert_recording_segment"):
            return False
        try:
            abs_path = path.resolve()
            if not abs_path.is_file():
                return False
            if mtime is None or size_bytes is None:
                stat_res = abs_path.stat()
                file_mtime = float(stat_res.st_mtime)
                file_size = int(stat_res.st_size)
            else:
                file_mtime = float(mtime)
                file_size = int(size_bytes)

            # 正在写入中的活跃分片暂不固化，待分片静默或停录后再精确入库
            if self._file_active(abs_path) and (time.time() - file_mtime) < 3.0:
                return False

            fp_key = str(abs_path)
            sig = (file_size, round(file_mtime, 3))
            with self._seg_index_lock:
                if self._indexed_segments.get(fp_key) == sig:
                    return False

            parsed_rid, parsed_started = _parse_segment_filename(abs_path.stem)
            eff_rid = str(room_id or parsed_rid or "").strip()

            width = 0
            height = 0
            probed_dur = 0.0
            if allow_probe and file_size >= 64 and _looks_like_mp4(abs_path):
                probed = ffmpeg_utils.probe_media(abs_path)
                if probed.get("ok"):
                    width = int(probed.get("width") or 0)
                    height = int(probed.get("height") or 0)
                    probed_dur = float(probed.get("duration_s") or 0.0)

            if probed_dur > 0.0:
                duration_s = probed_dur
            elif parsed_started > 0.0 and file_mtime >= parsed_started:
                duration_s = round(file_mtime - parsed_started, 3)
            else:
                duration_s = 0.0

            if parsed_started > 0.0:
                started_at = parsed_started
            elif duration_s > 0.0:
                started_at = max(0.0, file_mtime - duration_s)
            else:
                started_at = file_mtime

            ended_at = (started_at + duration_s) if duration_s > 0.0 else file_mtime

            seg_row = st.upsert_recording_segment(
                owner_id=str(owner_id or ""),
                account_id=str(account_id or ""),
                room_id=eff_rid,
                anchor=str(anchor or ""),
                file_path=fp_key,
                started_at=started_at,
                ended_at=ended_at,
                duration_s=duration_s,
                size_bytes=file_size,
                width=width,
                height=height,
            )
            with self._seg_index_lock:
                if len(self._indexed_segments) > 10000:
                    self._indexed_segments.clear()
                self._indexed_segments[fp_key] = sig
            # 若该租户已开启「直播无人值守自动剪辑」，分段落盘后立刻异步触发自动价值判断与自动出片
            try:
                seg_id = str((seg_row or {}).get("id") or "").strip()
                if owner_id and seg_id and duration_s > 0.0:
                    from .auto_edit import get_autopilot
                    get_autopilot().schedule_segment(
                        str(owner_id),
                        segment_id=seg_id,
                        file_path=fp_key,
                        room_id=eff_rid,
                        anchor=str(anchor or ""),
                    )
            except Exception:                            # noqa: BLE001
                pass
            return True
        except Exception:                                # noqa: BLE001
            return False

    def _sync_segments_to_store(
        self,
        files: List[Dict[str, Any]],
        *,
        max_probes: int = 24,
    ) -> int:
        """批量把扫描到的录像分段同步索引到 ``recording_segments``。"""
        st = getattr(self, "store", None)
        if st is None or not hasattr(st, "upsert_recording_segment") or not files:
            return 0
        dir_map = self._dir_account_owner_map()
        indexed = 0
        probed_count = 0
        for item in files:
            abs_p = item.get("abs")
            if not isinstance(abs_p, Path):
                continue
            top = str(item.get("top") or "")
            aid, oid = dir_map.get(top, ("", ""))
            allow_probe = probed_count < max_probes
            ok = self._index_segment_file(
                abs_p,
                owner_id=oid,
                account_id=aid,
                room_id=str(item.get("room_id") or ""),
                anchor=str(item.get("anchor") or ""),
                mtime=float(item.get("mtime") or 0.0),
                size_bytes=int(item.get("size") or 0),
                allow_probe=allow_probe,
            )
            if ok:
                indexed += 1
                if allow_probe:
                    probed_count += 1
        return indexed

    def _index_session_segments(self, session: _Session) -> int:
        """录制会话结束/退出时，立即精确索引该会话产出的全部分段。"""
        st = getattr(self, "store", None)
        if st is None or not hasattr(st, "upsert_recording_segment"):
            return 0
        owner_id = ""
        try:
            mapped = self._account_dir_map().get(session.account_id)
            if mapped:
                owner_id = str(mapped[1] or "")
        except Exception:                                # noqa: BLE001
            owner_id = ""
        prefix = session.pattern.split("_%Y")[0]
        count = 0
        try:
            if not session.out_dir.is_dir():
                return 0
            cand_paths = [
                p for p in session.out_dir.glob("*.mp4")
                if not prefix or p.name.startswith(prefix)
            ]
            # 会话仍在录制时，按 mtime 排除最新 1 个正在写入的分片，避免未封尾 mp4 被提前投递给 Autopilot 导致永久跳过
            if session.running() and cand_paths:
                cand_paths.sort(key=lambda p: p.stat().st_mtime if p.is_file() else 0.0)
                cand_paths = cand_paths[:-1]
            for path in cand_paths:
                if self._index_segment_file(
                    path,
                    owner_id=owner_id,
                    account_id=session.account_id,
                    room_id=session.room_id,
                    anchor=session.anchor_name,
                    allow_probe=True,
                ):
                    count += 1
        except Exception:                                # noqa: BLE001
            pass
        return count

    def _tenant_visible(self, items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """按当前租户过滤录像清单（管理员不过滤）。

        录像目录是**所有租户共用**的磁盘目录，只靠"调用方传的 account"
        过滤不够：日期区间清理没带账号时会把别人的录像一起删掉。
        这里按目录归属做一次硬过滤，非本租户的一律看不见、也删不掉。
        """
        return [it for it in items
                if self._dir_visible(str(it.get("top") or ""))]

    def list_files(self, limit: int = 500) -> Dict[str, Any]:
        """扫描录像目录，返回按时间倒序的文件清单（相对路径）。"""
        files = self._tenant_visible(self._scan_all())
        total = len(files)
        cap = max(1, min(int(limit or 500), 2000))
        public = [{k: v for k, v in f.items() if k != "abs"}
                  for f in files[:cap]]
        return {"ok": True, "dir": str(self.out_root()), "total": total,
                "files": public}

    def resolve_file(self, rel_path: str) -> Optional[Path]:
        """把相对路径安全地解析到录像目录内（防目录穿越）。"""
        root = self.out_root().resolve()
        try:
            target = (root / rel_path).resolve()
            target.relative_to(root)
        except (ValueError, OSError):
            return None
        return target if target.is_file() else None

    def _file_active(self, target: Path) -> bool:
        """该文件是否正被某路录像写入（写入中禁止删除）。

        路径比较必须两侧都用 ``resolve()`` 后的绝对路径：``resolve_file()``
        返回的是已解析路径，而 ``session.out_dir`` 是拼接出来的原始路径，
        二者形态不一致时 ``relative_to()`` 会抛 ValueError，异常被吞掉后
        文件会被误判为"非活跃"从而在录制过程中被删掉。
        """
        try:
            resolved = target.resolve()
        except OSError:
            resolved = target
        for session in self.sessions.values():
            if not session.running():
                continue
            try:
                base = session.out_dir.resolve()
            except OSError:
                base = session.out_dir
            try:
                resolved.relative_to(base)
            except ValueError:
                continue
            prefix = session.pattern.split("_%Y")[0]
            if resolved.name.startswith(prefix):
                return True
        # 合并中的成片：ffmpeg 正在往里写，同样不能删。
        with self._merge_lock:
            if str(resolved) in self._merge_outputs:
                return True
        return False

    @staticmethod
    def _rel_top(rel: str) -> str:
        """相对路径的顶层目录名（租户隔离判定用）。"""
        parts = [p for p in str(rel).replace("\\", "/").split("/") if p]
        return parts[0] if parts else ""

    def delete_files(self, rel_paths: List[str]) -> Dict[str, Any]:
        """永久删除录像文件；正在写入的文件会被拒绝。"""
        deleted: List[str] = []
        blocked: List[Dict[str, str]] = []
        for rel in rel_paths or []:
            target = self.resolve_file(str(rel))
            if target is None:
                blocked.append({"path": str(rel), "error": "文件不存在"})
                continue
            if not self._path_allowed(self._rel_top(rel)):
                blocked.append({"path": str(rel),
                                "error": "无权操作其它租户的录像"})
                continue
            if self._file_active(target):
                blocked.append({"path": str(rel),
                                "error": "正在录制中，停止后再删"})
                continue
            try:
                target.unlink()
                deleted.append(str(rel))
            except OSError as exc:
                blocked.append({"path": str(rel),
                                "error": "%s: %s" % (type(exc).__name__, exc)})
        return {"ok": True, "deleted": len(deleted),
                "paths": deleted, "blocked": blocked}

    # ------------------------------------------------------------- 批量清理
    def cleanup_files(self, paths: Optional[List[str]] = None,
                      anchor: Optional[str] = None,
                      account: Optional[str] = None,
                      before: Optional[float] = None,
                      after: Optional[float] = None,
                      max_files: Optional[int] = None,
                      max_bytes: Optional[int] = None) -> Dict[str, Any]:
        """按条件批量永久删除：显式路径 / 主播 / 账号 / 日期区间。

        * ``before`` / ``after`` 为 Unix 时间戳（秒），筛选 mtime。
        * 正在写入的文件一律跳过，不会误删当前分段。
        * 只清理当前租户目录下的文件（管理员不受限）。
        * ``max_files`` / ``max_bytes`` 是单次删除上限：超过就停，
          剩下的留给下一轮 —— 一次删光会让用户毫无感知。
        """
        if paths:
            return self.delete_files(paths)
        if account == _FORBIDDEN_DIR:
            # 越权账号: 什么都不删 (连旧布局的共享目录也不能碰)。
            return {"ok": True, "deleted": 0, "paths": [],
                    "freed_bytes": 0, "blocked": [], "capped": False}
        targets: List[Dict[str, Any]] = []
        for item in self._tenant_visible(self._scan_all()):
            if anchor and str(item.get("anchor") or "") != anchor:
                continue
            # 旧布局（视频/<主播>/...）没有账号层，视为所有账号可见。
            item_account = str(item.get("account") or "")
            if account and item_account and item_account != account:
                continue
            mtime = float(item.get("mtime") or 0)
            if before is not None and mtime >= float(before):
                continue
            if after is not None and mtime < float(after):
                continue
            targets.append(item)
        deleted: List[str] = []
        blocked: List[Dict[str, str]] = []
        freed = 0
        capped = False
        for item in targets:
            if max_files is not None and len(deleted) >= int(max_files):
                capped = True
                break
            if max_bytes is not None and freed >= int(max_bytes):
                capped = True
                break
            path: Path = item["abs"]
            if self._file_active(path):
                blocked.append({"path": item["path"],
                                "error": "正在录制中，跳过"})
                continue
            try:
                size = int(item.get("size") or 0)
                path.unlink()
                deleted.append(item["path"])
                freed += size
            except OSError as exc:
                blocked.append({"path": item["path"],
                                "error": "%s: %s" % (type(exc).__name__, exc)})
        return {"ok": True, "deleted": len(deleted), "paths": deleted,
                "freed_bytes": freed, "blocked": blocked, "capped": capped}

    def _cleanup_caps(self) -> Tuple[int, int]:
        """单次自动清理的删除上限（条数 / 字节）。

        没有上限的话，一次 ``auto_cleanup`` 可能把整个录像库清空：
        用户毫无感知，事后也无法回溯「到底删了什么」。
        """
        try:
            max_files = int(self._cfg("cleanup_max_files",
                                      _CLEANUP_MAX_FILES) or _CLEANUP_MAX_FILES)
        except Exception:                                # noqa: BLE001
            max_files = _CLEANUP_MAX_FILES
        max_files = max(1, min(max_files, 5000))
        try:
            max_gb = float(self._cfg("cleanup_max_gb",
                                     _CLEANUP_MAX_GB) or _CLEANUP_MAX_GB)
        except Exception:                                # noqa: BLE001
            max_gb = _CLEANUP_MAX_GB
        return max_files, int(max(0.0, max_gb) * (1024 ** 3))

    def auto_cleanup(self) -> Dict[str, Any]:
        """自动清理：按天数保留 + 按主播配额。返回删除统计。

        单次运行有**条数与容量双重上限**（``record.cleanup_max_files`` /
        ``record.cleanup_max_gb``）：清不完就留到下一轮，而不是一轮把
        录像库全删光。
        """
        now = time.time()
        try:
            days = float(self._cfg("retention_days", 0) or 0)
        except Exception:                                # noqa: BLE001
            days = 0.0
        try:
            quota = float(self._cfg("anchor_quota_gb", 0) or 0)
        except Exception:                                # noqa: BLE001
            quota = 0.0
        max_files, max_bytes = self._cleanup_caps()
        deleted = 0
        freed = 0
        capped = False
        if days > 0:
            cutoff = now - days * 86400
            res = self.cleanup_files(before=cutoff, max_files=max_files,
                                     max_bytes=max_bytes)
            deleted += int(res.get("deleted") or 0)
            freed += int(res.get("freed_bytes") or 0)
            capped = bool(res.get("capped"))
        if quota > 0 and deleted < max_files and freed < max_bytes:
            limit_bytes = quota * (1024 ** 3)
            groups: Dict[Tuple[str, str], List[Dict[str, Any]]] = {}
            for item in self._scan_all():
                key = (str(item.get("account") or ""),
                       str(item.get("anchor") or ""))
                groups.setdefault(key, []).append(item)
            for _key, items in groups.items():
                # 完整成片也计入配额；超限时先删最旧的分段，再删成片。
                total = sum(int(x.get("size") or 0) for x in items)
                if total <= limit_bytes:
                    continue
                ordered = sorted(
                    items, key=lambda x: (bool(x.get("merged")),
                                          float(x.get("mtime") or 0)))
                for item in ordered:
                    if total <= limit_bytes:
                        break
                    if deleted >= max_files or freed >= max_bytes:
                        capped = True
                        break
                    path: Path = item["abs"]
                    if self._file_active(path):
                        continue
                    try:
                        path.unlink()
                        total -= int(item.get("size") or 0)
                        deleted += 1
                        freed += int(item.get("size") or 0)
                    except OSError:
                        continue
        return {"ok": True, "deleted": deleted, "freed_bytes": freed,
                "retention_days": days, "anchor_quota_gb": quota,
                "capped": capped, "max_files": max_files,
                "max_bytes": max_bytes}

    # ------------------------------------------------------------- 磁盘回收
    def reclaim_for_disk(self, target_gb: float,
                         max_files: Optional[int] = None,
                         max_bytes: Optional[int] = None) -> Dict[str, Any]:
        """磁盘紧张时回收历史录像，腾出空间让录制能继续。

        「磁盘不足就停录像」只解决了新数据不再写入，历史文件仍然占着
        空间，磁盘会长期卡在低位，录制功能随之长时间不可用。这里按
        最旧优先回收一批历史文件：

        * 只回收**非活跃**文件（正在录制的分段、正在合并的成片不动）。
        * 分段优先于成片（成片是用户要留的成果），同档内最旧优先。
        * 优先回收超过 ``_RECLAIM_MIN_AGE_H`` 的老文件；不够时才动
          较新的文件（仍跳过 1 小时内的新录像）。
        * 单次回收有条数与容量上限，避免一次把录像库搬空。
        """
        if max_files is None or max_bytes is None:
            cap_files, cap_bytes = self._cleanup_caps()
            max_files = cap_files if max_files is None else max_files
            max_bytes = cap_bytes if max_bytes is None else max_bytes
        need_bytes = max(0.0, float(target_gb) - _free_gb(self.out_root()))
        need_bytes = int(need_bytes * (1024 ** 3))
        if need_bytes <= 0:
            return {"ok": True, "deleted": 0, "freed_bytes": 0,
                    "skipped": "disk_ok"}
        now = time.time()
        items = self._tenant_visible(self._scan_all())
        # 分段优先、成片其次；同档内最旧优先。
        items.sort(key=lambda x: (bool(x.get("merged")),
                                   float(x.get("mtime") or 0)))
        old_cut = now - _RECLAIM_MIN_AGE_H * 3600
        fresh_cut = now - 3600
        deleted = 0
        freed = 0
        blocked = 0
        for phase in ("old", "recent"):
            if need_bytes <= 0 or deleted >= int(max_files):
                break
            for item in items:
                if need_bytes <= 0 or deleted >= int(max_files):
                    break
                if freed >= int(max_bytes):
                    break
                mtime = float(item.get("mtime") or 0)
                if phase == "old":
                    if mtime > old_cut:
                        continue
                else:
                    if mtime > fresh_cut:
                        continue
                path: Path = item["abs"]
                if self._file_active(path):
                    blocked += 1
                    continue
                size = int(item.get("size") or 0)
                try:
                    path.unlink()
                except OSError:
                    continue
                deleted += 1
                freed += size
                need_bytes -= size
        return {"ok": True, "deleted": deleted, "freed_bytes": freed,
                "blocked": blocked, "target_gb": round(float(target_gb), 2),
                "need_bytes": need_bytes}

    # ------------------------------------------------------------- 一键成片
    def group_sessions(self, anchor: Optional[str] = None,
                       account: Optional[str] = None,
                       room_id: Optional[str] = None,
                       min_parts: int = 2) -> List[Dict[str, Any]]:
        """把连续分段聚成「场次」：同账号/主播/房间，且相邻间隔不超过
        分段时长 + 90 秒。返回可合并的场次列表（时间正序）。"""
        try:
            seg = int(self._cfg("segment_s", 600) or 600)
        except Exception:                                # noqa: BLE001
            seg = 600
        gap = seg + 90
        if account == _FORBIDDEN_DIR:
            return []
        groups: Dict[Tuple[str, str, str], List[Dict[str, Any]]] = {}
        for item in self._tenant_visible(self._scan_all()):
            if item.get("merged"):
                continue
            if anchor and str(item.get("anchor") or "") != anchor:
                continue
            # 旧布局（视频/<主播>/...）没有账号层，视为所有账号可见。
            item_account = str(item.get("account") or "")
            if account and item_account and item_account != account:
                continue
            if room_id and str(item.get("room_id") or "") != room_id:
                continue
            key = (str(item.get("account") or ""),
                   str(item.get("anchor") or ""),
                   str(item.get("room_id") or ""))
            groups.setdefault(key, []).append(item)
        sessions: List[Dict[str, Any]] = []
        for (acct, anchor_name, rid), items in groups.items():
            items.sort(key=lambda x: float(x.get("mtime") or 0))
            run: List[Dict[str, Any]] = []
            last = 0.0
            for item in items:
                mtime = float(item.get("mtime") or 0)
                if run and mtime - last > gap:
                    if len(run) >= min_parts:
                        sessions.append(self._session_row(acct, anchor_name, rid,
                                                          run))
                    run = []
                run.append(item)
                last = mtime
            if len(run) >= min_parts:
                sessions.append(self._session_row(acct, anchor_name, rid, run))
        sessions.sort(key=lambda x: -float(x.get("end") or 0))
        return sessions

    @staticmethod
    def _session_row(account: str, anchor: str, room_id: str,
                     items: List[Dict[str, Any]]) -> Dict[str, Any]:
        start = float(items[0].get("mtime") or 0)
        end = float(items[-1].get("mtime") or 0)
        size = sum(int(x.get("size") or 0) for x in items)
        return {"account": account, "anchor": anchor, "room_id": room_id,
                "start": start, "end": end, "parts": len(items),
                "size": size, "paths": [x["path"] for x in items]}

    @staticmethod
    def _concat_line(path: Path) -> str:
        text = str(path).replace("\\", "/").replace("'", "'\\''")
        return "file '%s'\n" % text

    def _rel_to_root(self, path: Path) -> str:
        """录像根目录下的相对路径（斜杠分隔）。

        ``resolve_file()`` 返回的是已解析的绝对路径，而 ``out_root()``
        可能带符号链接/相对路径，直接 ``relative_to`` 会抛 ValueError。
        """
        try:
            root = self.out_root().resolve()
            return str(path.resolve().relative_to(root)).replace("\\", "/")
        except (ValueError, OSError):
            return path.name

    def merge_files(self, paths: List[str],
                    delete_parts: bool = False) -> Dict[str, Any]:
        """把一组连续分段 remux 成一个完整 MP4（-c copy，不转码）。"""
        if not self.ffmpeg:
            return {"ok": False, "error": "未找到完整版 ffmpeg"}
        targets: List[Path] = []
        for rel in paths:
            path = self.resolve_file(str(rel))
            if path is None:
                return {"ok": False, "error": "文件不存在: %s" % rel}
            # 合并会顺带删分段（delete_parts），必须先做租户校验。
            if not self._path_allowed(self._rel_top(str(rel))):
                return {"ok": False,
                        "error": "无权操作其它租户的录像: %s" % rel}
            targets.append(path)
        if len(targets) < 1:
            return {"ok": False, "error": "没有可合并的分段"}
        first = targets[0]
        stem = first.stem
        # 输出名: <主播>_<room>_<起始时间>_完整.mp4
        out_name = "%s_完整.mp4" % stem
        out_path = first.with_name(out_name)
        if out_path.exists():
            return {"ok": True, "output": out_path.name,
                    "path": self._rel_to_root(out_path),
                    "skipped": True, "size": out_path.stat().st_size}
        # 合并期间成片正在被 ffmpeg 写入，登记到保护集合，避免被清理删掉。
        out_key = str(out_path.resolve())
        with self._merge_lock:
            self._merge_outputs.add(out_key)
        try:
            return self._merge_run(targets, out_path, delete_parts)
        finally:
            with self._merge_lock:
                self._merge_outputs.discard(out_key)

    def _merge_run(self, targets: List[Path], out_path: Path,
                   delete_parts: bool) -> Dict[str, Any]:
        """真正执行 ffmpeg concat（异常路径也保证清理临时文件）。"""
        with tempfile.TemporaryDirectory(prefix="merge_") as tmp:
            list_file = Path(tmp) / "list.txt"
            list_file.write_text(
                "".join(self._concat_line(p) for p in targets),
                encoding="utf-8")
            args = [self.ffmpeg, "-hide_banner", "-loglevel", "warning",
                    "-y", "-f", "concat", "-safe", "0",
                    "-i", str(list_file), "-c", "copy",
                    "-movflags", "+faststart", str(out_path)]
            flags = 0
            if os.name == "nt":
                flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            try:
                proc = subprocess.run(args, capture_output=True, timeout=3600,
                                      creationflags=flags)
            except subprocess.TimeoutExpired:
                return {"ok": False, "error": "合并超时 (>1h)"}
            except OSError as exc:
                return {"ok": False,
                        "error": "ffmpeg 启动失败: %s" % exc}
            if proc.returncode != 0 or not out_path.is_file():
                tail = (proc.stderr or b"").decode("utf-8", "replace")[-500:]
                try:
                    if out_path.exists():
                        out_path.unlink()
                except OSError:
                    pass
                return {"ok": False,
                        "error": "ffmpeg 合并失败: %s" % (tail or "exit=%s"
                                                       % proc.returncode)}
        rel_out = self._rel_to_root(out_path)
        try:
            top_dir = self._rel_top(rel_out)
            aid, oid = self._dir_account_owner_map().get(top_dir, ("", ""))
            parts = [p for p in rel_out.split("/") if p]
            anchor_name = parts[1] if len(parts) >= 3 else (parts[0] if len(parts) == 2 else "")
            self._index_segment_file(
                out_path,
                owner_id=oid,
                account_id=aid,
                anchor=anchor_name,
                allow_probe=True,
            )
        except Exception:                                # noqa: BLE001
            pass
        freed = 0
        if delete_parts:
            for path in targets:
                if self._file_active(path):
                    continue
                try:
                    size = path.stat().st_size
                    path.unlink()
                    freed += size
                except OSError:
                    continue
        return {"ok": True, "output": out_path.name, "path": rel_out,
                "parts": len(targets), "size": out_path.stat().st_size,
                "deleted_parts": len(targets) if delete_parts else 0,
                "freed_bytes": freed}

    async def merge_session(self, paths: List[str],
                            delete_parts: bool = False) -> Dict[str, Any]:
        res = await asyncio.to_thread(self.merge_files, paths, delete_parts)
        if not res.get("ok"):
            await self._alert("record_merge_failed", "录像合并失败", "warn",
                              value=res.get("error"), room_id="")
        return res

    async def stop_room_if_source(self, account_id: str, room_id: str,
                                  source: str = "follow",
                                  reason: str = "follow_offline") -> Dict[str, Any]:
        """只停止指定来源的会话（避免误停用户手动录制的任务）。"""
        key = "%s:%s" % (account_id, str(room_id))
        session = self.sessions.get(key)
        if session is None or session.source != source:
            return {"ok": True, "stopped": 0}
        return await self.stop_rooms([str(room_id)], account_id, reason=reason)

    def _library_count(self, account_id: Optional[str] = None) -> int:
        try:
            if account_id:
                return len(self.store.list_library(account_id))
            row = self.store.query_one(
                "SELECT count(*) AS c FROM recording_library") or {}
            return int(row.get("c") or 0)
        except Exception:                                # noqa: BLE001
            return 0

    # ------------------------------------------------------------- 状态
    def status(self, account_id: Optional[str] = None) -> Dict[str, Any]:
        owner_id, is_admin = self._tenant_scope()
        allowed_aids: Optional[Set[str]] = None
        if not is_admin:
            if not owner_id:
                allowed_aids = set()
            else:
                try:
                    from .accounts import store as account_store
                    allowed_aids = {
                        a.account_id
                        for a in account_store().list(owner_id=owner_id, is_admin=False)
                    }
                except Exception:                        # noqa: BLE001
                    allowed_aids = set()
        visible = [
            s for s in self.sessions.values()
            if (not account_id or s.account_id == account_id)
            and (allowed_aids is None or s.account_id in allowed_aids)
        ]
        sessions = [s.public() for s in visible]
        root = self.out_root()
        return {
            "ok": True,
            "auto": self._auto_enabled(),
            "auto_start_supported": False,
            "auto_start_hint": "自动启动已停用，请在录像库手动开始录制",
            "max_concurrent": self._limit(),
            "resolution": str(self._cfg("resolution", "FULL_HD1")),
            "segment_s": int(self._cfg("segment_s", 600) or 600),
            "dir": str(root),
            "audio": bool(self._cfg("audio", True)),
            "min_free_gb": float(self._cfg("min_free_gb", 10.0) or 0.0),
            "disk_free_gb": round(_free_gb(root), 2),
            "disk_warn_gb": float(self._cfg("disk_warn_gb", 20.0) or 0.0),
            "retention_days": float(self._cfg("retention_days", 0) or 0),
            "anchor_quota_gb": float(self._cfg("anchor_quota_gb", 0.0) or 0.0),
            "cleanup_interval_s": float(self._cfg("cleanup_interval_s", 3600)),
            "cleanup_max_files": self._cleanup_caps()[0],
            "cleanup_max_gb": round(self._cleanup_caps()[1] / (1024 ** 3), 3),
            "last_cleanup": self._last_cleanup,
            "last_reclaim": self._last_reclaim,
            "ffmpeg": self.ffmpeg,
            "ffmpeg_ok": bool(self.ffmpeg),
            "running": self._running_count() if is_admin else sum(1 for s in visible if s.running()),
            "library_count": self._library_count(account_id),
            "sessions": sorted(sessions, key=lambda s: s["started_at"],
                               reverse=True),
            "last_error": self.last_error,
        }

    async def _log(self, kind: str, payload: Dict[str, Any]) -> None:
        try:
            await self.store.log_event(kind, payload)
        except Exception:                                # noqa: BLE001
            pass


# ------------------------------------------------------------------ 单例
_recorder: Optional[LiveRecorder] = None


def set_recorder(rec: Optional[LiveRecorder]) -> None:
    global _recorder
    _recorder = rec


def get_recorder() -> Optional[LiveRecorder]:
    return _recorder
