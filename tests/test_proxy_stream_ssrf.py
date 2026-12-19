# -*- coding: utf-8 -*-
"""proxy_stream 重定向 SSRF 闸回归 (2026-11-06 审计 P0-3)。

背景: ``media_proxy_stream`` 只对初始 URL 调 ``_host_permissions_ok``,
随后用共享 DouyinHttp (follow_redirects=True) 发请求 —— 302 跳转目标
完全不校验, 响应流式回显浏览器。攻击者用公网 302 →
http://169.254.169.254/latest/meta-data/ 即可把云元数据流回浏览器。

修复后走 ``_stream_with_ssrf_guard``: 每一跳 (含相对 Location) 都重新
过闸, 302/303/307/308 一视同仁, 跳数上限 5。

测试全部走 ``httpx.MockTransport`` —— 不经过真实传输层
(AsyncHTTPTransport), conftest 的离线拦截不触发, 也不出网。
初始/跳转 URL 全部用**字面公网 IP** (93.184.216.34 / 8.8.8.8): SSRF 闸
的第一道判定是字面 IP, 无需 DNS 解析, 离线可复现。
"""
from __future__ import annotations

import os
import unittest

os.environ.setdefault("DY_CONSOLE_TOKEN", "test-ssrf-guard-token-0123456789-abc")

import httpx                                     # noqa: E402
from fastapi import HTTPException                # noqa: E402

from console.api import _stream_with_ssrf_guard  # noqa: E402

# 字面公网 IP, 换真实业务时与 DNS 域名行为一致 (闸对两者都过 DNS 复检)
PUB_ORIGIN = "93.184.216.34"                     # example.net 历史地址
PUB_TARGET = "8.8.8.8"                           # 公网 DNS
META = "http://169.254.169.254/latest/meta-data/"


def _handler(request: httpx.Request) -> httpx.Response:
    """模拟上游: 公网入口 → 302 → 内网元数据 / 公网资源 / 自循环。"""
    u = str(request.url)
    if u == "https://%s/r" % PUB_ORIGIN:
        # 攻击载荷: 公网 302 跳云元数据 (P0-3 原始漏洞路径)
        return httpx.Response(302, headers={"location": META})
    if u.startswith("http://169.254.169.254"):
        return httpx.Response(200, content=b'{"AccessKeyId":"LEAK"}')
    if u == "https://%s/pub" % PUB_ORIGIN:
        return httpx.Response(302, headers={
            "location": "http://%s/file.mp4" % PUB_TARGET})
    if u == "https://%s/rel" % PUB_ORIGIN:
        # 相对地址 Location: 必须 urljoin 解析成绝对地址再过闸
        return httpx.Response(302, headers={"location": "/media/pub.mp4"})
    if u == "https://%s/media/pub.mp4" % PUB_ORIGIN:
        return httpx.Response(200, content=b"REL-OK")
    if u == "https://%s/r307" % PUB_ORIGIN:
        return httpx.Response(307, headers={
            "location": "http://%s/t307.mp4" % PUB_TARGET})
    if u == "https://%s/r303" % PUB_ORIGIN:
        return httpx.Response(303, headers={
            "location": "http://%s/t303.mp4" % PUB_TARGET})
    if u == "https://%s/loop" % PUB_ORIGIN:
        # 自循环: 触发跳数上限
        return httpx.Response(302, headers={"location": "/loop"})
    if u == "https://%s/noloc" % PUB_ORIGIN:
        return httpx.Response(302)               # 3xx 缺 Location
    if u.startswith("http://%s" % PUB_TARGET):
        return httpx.Response(200, content=b"PUBLIC-MEDIA")
    return httpx.Response(200, content=b"OK")


def _client() -> httpx.AsyncClient:
    # 故意配 follow_redirects=True: 模拟共享连接池的真实配置, 证明
    # helper 内部显式 follow_redirects=False 生效 (不被 client 默认值带偏)。
    return httpx.AsyncClient(transport=httpx.MockTransport(_handler),
                             follow_redirects=True)


class SsrfGuardRedirectTest(unittest.IsolatedAsyncioTestCase):
    async def test_redirect_to_metadata_blocked(self):
        """★ 公网 302 → 169.254.169.254 必须被拦 (400), 元数据不回传。"""
        async with _client() as c:
            with self.assertRaises(HTTPException) as ctx:
                await _stream_with_ssrf_guard(
                    c, "https://%s/r" % PUB_ORIGIN, {})
        self.assertEqual(ctx.exception.status_code, 400)
        self.assertIn("Invalid URL", str(ctx.exception.detail))

    async def test_initial_private_ip_rejected(self):
        """初始 URL 就是内网: 第一跳直接拒绝。"""
        async with _client() as c:
            with self.assertRaises(HTTPException) as ctx:
                await _stream_with_ssrf_guard(c, META, {})
        self.assertEqual(ctx.exception.status_code, 400)

    async def test_redirect_to_public_followed(self):
        """302 → 公网: 正常跟随, 拿到最终资源与最终 URL。"""
        async with _client() as c:
            resp = await _stream_with_ssrf_guard(
                c, "https://%s/pub" % PUB_ORIGIN, {})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(str(resp.url), "http://%s/file.mp4" % PUB_TARGET)
        body = b"".join([chunk async for chunk in resp.aiter_bytes()])
        await resp.aclose()
        self.assertEqual(body, b"PUBLIC-MEDIA")

    async def test_relative_location_resolved_and_followed(self):
        """相对地址 Location: urljoin 解析后过闸并跟随。"""
        async with _client() as c:
            resp = await _stream_with_ssrf_guard(
                c, "https://%s/rel" % PUB_ORIGIN, {})
        self.assertEqual(resp.status_code, 200)
        body = b"".join([chunk async for chunk in resp.aiter_bytes()])
        await resp.aclose()
        self.assertEqual(body, b"REL-OK")

    async def test_307_and_303_followed(self):
        """307/303 与 302 同等处理 (临时重定向家族全覆盖)。"""
        async with _client() as c:
            for entry in ("r307", "r303"):
                resp = await _stream_with_ssrf_guard(
                    c, "https://%s/%s" % (PUB_ORIGIN, entry), {})
                self.assertEqual(resp.status_code, 200)
                body = b"".join([ch async for ch in resp.aiter_bytes()])
                await resp.aclose()
                self.assertEqual(body, b"PUBLIC-MEDIA")

    async def test_redirect_hop_limit(self):
        """自循环重定向: 超过 5 跳上限必须 400, 不无限跟随。"""
        async with _client() as c:
            with self.assertRaises(HTTPException) as ctx:
                await _stream_with_ssrf_guard(
                    c, "https://%s/loop" % PUB_ORIGIN, {})
        self.assertEqual(ctx.exception.status_code, 400)
        self.assertEqual(str(ctx.exception.detail), "Too many redirects")

    async def test_redirect_without_location_rejected(self):
        """3xx 缺 Location: 显式 502, 不静默当 200 回传。"""
        async with _client() as c:
            with self.assertRaises(HTTPException) as ctx:
                await _stream_with_ssrf_guard(
                    c, "https://%s/noloc" % PUB_ORIGIN, {})
        self.assertEqual(ctx.exception.status_code, 502)


if __name__ == "__main__":
    unittest.main()