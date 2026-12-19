# -*- coding: utf-8 -*-
"""A4: 空账号库的"诚实降级"守卫 —— _aw 的 RuntimeError/KeyError 必须 409。

背景: 账号库被清空(重新扫码/未导入)时, /api/user/* /api/me/* /api/hot_search
等曾把 RuntimeError("尚未导入任何账号...") 裸抛成 500 Internal Server Error,
页面只能看到"服务器错误"。正确语义是 409 dependency_missing, 让前端给扫码引导。
全部离线(伪造 store), 不联网。
"""
from __future__ import annotations

import asyncio
import unittest
from unittest import mock

from fastapi import HTTPException

from console import api as console_api


class AwEmptyStore409Test(unittest.TestCase):
    """_aw 必须把空账号库/失效账号 id 映射成 HTTPException(409)。"""

    def _run_aw(self, exc: Exception) -> HTTPException:
        with mock.patch.object(console_api, "client_for",
                               side_effect=exc, create=True):
            with self.assertRaises(HTTPException) as caught:
                asyncio.run(console_api._aw(None))
        return caught.exception

    def test_runtime_error_maps_to_409(self):
        e = self._run_aw(RuntimeError(
            "尚未导入任何账号, 请先 POST /api/accounts/import"))
        self.assertEqual(e.status_code, 409)
        self.assertIn("尚未导入", str(e.detail))

    def test_key_error_maps_to_409(self):
        e = self._run_aw(KeyError("old-account-id"))
        self.assertEqual(e.status_code, 409)
        self.assertIn("重新登录", str(e.detail))


if __name__ == "__main__":
    unittest.main()
