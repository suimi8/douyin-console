# -*- coding: utf-8 -*-
"""直播直推回归：store 解析、地址脱敏、有效期、ffmpeg 命令构建。"""

from __future__ import annotations

import json
import os
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from console import live_push

SAMPLE_URL = (
    "rtmp://push-rtmp-c26.douyincdn.com/third/stream-696810222371210088"
    "?arch_hrchy=c1&exp_hrchy=w1&sign=deadbeef&t_id=037-token"
)


# 有效期必须相对当前时间生成：写死的时间戳会随时间流逝变成"已过期"，
# 让 test_reads_living_room_and_fields 变成定时炸弹。
FUTURE_EXPIRE_HEX = format(int(time.time()) + 86400, "x")


def _write_store(root: Path, *, status: int, url: str,
                 expire_hex: str = FUTURE_EXPIRE_HEX) -> Path:
    body = {
        "roomStore": {
            "status": status,
            "settings": {
                "id_str": "7702366095491418914",
                "title": "小小的碎米正在直播",
                "start_time": 1793346878,
                "finish_time": 1793346872 if status == 4 else None,
                "stream_url": {
                    "rtmp_push_url": url + "&expire=" + expire_hex,
                    "rtmps_push_url": url.replace("rtmp://", "rtmps://") + "&expire=" + expire_hex,
                    "push_urls": [{"rtmp_push_url": url + "&expire=" + expire_hex}],
                },
            },
        }
    }
    p = root / "roomStore.json"
    p.write_text(json.dumps(body, ensure_ascii=False), encoding="utf-8")
    return p


class PushStoreTest(unittest.TestCase):
    def setUp(self) -> None:
        self._env = {k: os.environ.get(k) for k in ("LIVE_MATE_STORE", "LIVE_PUSH_URL")}
        os.environ.pop("LIVE_PUSH_URL", None)
        self.tmp = TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self) -> None:
        for k, v in self._env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.tmp.cleanup()

    def test_reads_living_room_and_fields(self) -> None:
        p = _write_store(self.root, status=2, url=SAMPLE_URL)
        os.environ["LIVE_MATE_STORE"] = str(p)
        info = live_push.read_push_target()
        self.assertTrue(info["ok"])
        self.assertTrue(info["living"])
        self.assertFalse(info["expired"])
        self.assertEqual(info["status"], "living")
        self.assertEqual(info["room_id"], "7702366095491418914")
        self.assertEqual(info["push_urls"],
                         [SAMPLE_URL + "&expire=" + FUTURE_EXPIRE_HEX])
        self.assertEqual(info["expire_at"], int(FUTURE_EXPIRE_HEX, 16))

    def test_finished_room_is_not_living(self) -> None:
        p = _write_store(self.root, status=4, url=SAMPLE_URL)
        os.environ["LIVE_MATE_STORE"] = str(p)
        info = live_push.read_push_target()
        self.assertTrue(info["ok"])
        self.assertFalse(info["living"])
        self.assertEqual(info["status"], "finished")

    def test_expired_url_flagged(self) -> None:
        p = _write_store(self.root, status=2, url=SAMPLE_URL, expire_hex="5f000000")
        os.environ["LIVE_MATE_STORE"] = str(p)
        info = live_push.read_push_target()
        self.assertTrue(info["expired"])

    def test_missing_store_reports_reason(self) -> None:
        os.environ["LIVE_MATE_STORE"] = str(self.root / "absent.json")
        info = live_push.read_push_target()
        self.assertFalse(info["ok"])
        self.assertEqual(info["error"], "store_missing")

    def test_env_override_wins(self) -> None:
        os.environ["LIVE_PUSH_URL"] = SAMPLE_URL + "&expire=6aed87b8"
        info = live_push.read_push_target()
        self.assertTrue(info["ok"])
        self.assertEqual(info["source"], "env")

    def test_mask_hides_secrets(self) -> None:
        masked = live_push.mask_url(SAMPLE_URL)
        self.assertIn("sign=***", masked)
        self.assertIn("t_id=***", masked)
        self.assertNotIn("deadbeef", masked)
        self.assertNotIn("037-token", masked)


class PushCommandTest(unittest.TestCase):
    def setUp(self) -> None:
        self._orig_ffmpeg = live_push.ffmpeg_path
        live_push.ffmpeg_path = lambda: 'tools/ffmpeg/bin/ffmpeg.exe'

    def tearDown(self) -> None:
        live_push.ffmpeg_path = self._orig_ffmpeg

    def test_build_command_with_region(self) -> None:
        svc = live_push.LivePushService()
        target = {"push_url": SAMPLE_URL, "ok": True}
        cmd, info = svc.build_command(
            target, region={"x": 10, "y": 20, "w": 1081, "h": 1921},
            audio_device="virtual-audio-capturer", fps=30, bitrate_kbps=4000)
        joined = " ".join(cmd)
        self.assertIn("-f gdigrab", joined)
        self.assertIn("-offset_x 10", joined)
        self.assertIn("-video_size 1080x1920", joined)
        self.assertIn("audio=virtual-audio-capturer", joined)
        self.assertEqual(cmd[-1], SAMPLE_URL)  # 非 dry_run 时输出即推流地址
        self.assertEqual(info["audio"], "virtual-audio-capturer")

    def test_build_command_without_audio_uses_an(self) -> None:
        svc = live_push.LivePushService()
        cmd, info = svc.build_command(
            {"push_url": SAMPLE_URL}, region={"x": 0, "y": 0, "w": 1080, "h": 1920},
            audio_device="")
        self.assertIn("-an", cmd)
        self.assertEqual(info["audio"], "none")

    def test_missing_url_raises(self) -> None:
        svc = live_push.LivePushService()
        with self.assertRaises(RuntimeError):
            svc.build_command({"push_url": ""}, region={"x": 0, "y": 0, "w": 10, "h": 10})


class WindowPinningTest(unittest.TestCase):
    def test_empty_title_is_noop(self) -> None:
        # 空标题不触发任何窗口调用，且不能抛异常
        self.assertEqual(live_push._find_hwnd(""), 0)
        self.assertFalse(live_push.pin_window(""))
        self.assertIsNone(live_push.find_window_rect(""))

    def test_pin_window_missing_title_returns_false(self) -> None:
        self.assertFalse(live_push.pin_window("__不存在的窗口标题__"))


class OneClickTest(unittest.TestCase):
    """一键开播编排：不触碰真实窗口/ffmpeg，只验证分支与错误码。"""

    def setUp(self) -> None:
        self.svc = mock.MagicMock()
        self.svc.status.return_value = {"running": False, "status": "idle", "frame": 0}
        self.svc.start.return_value = {"ok": True, "info": {}}
        patcher = mock.patch.object(live_push.time, "sleep", lambda *a, **k: None)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _run(self, target, status_seq=None, start_ret=None, window_ok=True, rect=True):
        if status_seq is not None:
            self.svc.status.side_effect = status_seq
        if start_ret is not None:
            self.svc.start.return_value = start_ret
        geometry = {"x": 40, "y": 60, "w": 792, "h": 1408} if rect else None
        with mock.patch.object(live_push, "get_service", return_value=self.svc), \
                mock.patch.object(live_push, "read_push_target", return_value=target), \
                mock.patch.object(live_push, "ensure_cast_window",
                                  return_value={"ok": window_ok, "launched": True}), \
                mock.patch.object(live_push, "fit_cast_window", return_value=geometry):
            return live_push.one_click()

    def test_already_running_short_circuits(self) -> None:
        self.svc.status.return_value = {"running": True, "status": "running", "frame": 99}
        res = self._run({"ok": True, "living": True})
        self.assertTrue(res["ok"])
        self.assertTrue(res["already"])
        self.svc.start.assert_not_called()

    def test_missing_push_url(self) -> None:
        res = self._run({"ok": False, "living": False, "error": "store_missing"})
        self.assertFalse(res["ok"])
        self.assertEqual(res["error"], "no_push_url")

    def test_room_not_living(self) -> None:
        res = self._run({"ok": True, "living": False, "status": "finished"})
        self.assertFalse(res["ok"])
        self.assertEqual(res["error"], "room_not_living")
        self.svc.start.assert_not_called()

    def test_expired_url(self) -> None:
        res = self._run({"ok": True, "living": True, "expired": True})
        self.assertFalse(res["ok"])
        self.assertEqual(res["error"], "push_url_expired")

    def test_window_failure(self) -> None:
        res = self._run({"ok": True, "living": True, "expired": False}, window_ok=False)
        self.assertFalse(res["ok"])
        self.assertEqual(res["error"], "cast_window_failed")

    def test_geometry_failure(self) -> None:
        res = self._run({"ok": True, "living": True, "expired": False}, rect=False)
        self.assertFalse(res["ok"])
        self.assertEqual(res["error"], "cast_window_unavailable")

    def test_happy_path_verifies_frames(self) -> None:
        seq = [
            {"running": False, "status": "idle", "frame": 0},
            {"running": True, "status": "running", "frame": 120, "fps": "30"},
        ]
        res = self._run({"ok": True, "living": True, "expired": False}, status_seq=seq)
        self.assertTrue(res["ok"])
        self.assertEqual([s["name"] for s in res["steps"]],
                         ["target", "window", "geometry", "push", "verify"])
        self.svc.start.assert_called_once()

    def test_duplicate_is_translated(self) -> None:
        seq = [
            {"running": False, "status": "idle", "frame": 0},
            {"running": False, "status": "error", "frame": 8,
             "error": "rtmp://[rtmp @ 0x1] Server error: param:nssSession:duplicate"},
        ]
        res = self._run({"ok": True, "living": True, "expired": False}, status_seq=seq)
        self.assertFalse(res["ok"])
        self.assertEqual(res["hint"], "duplicate")


if __name__ == "__main__":
    unittest.main()