# -*- coding: utf-8 -*-
"""插件 HTTP 出口的 SSRF 闸 (_host_permissions_ok)。

两道闸:
  1. 字面 IP 判定 —— 直接写 IP 的内网探测全拒;
  2. DNS 解析后校验 —— 域名解析到私网/回环也拒 (DNS rebinding)。

第 2 道闸的残留风险: 校验用的是**这次**的解析结果, 实际连接时底层
客户端可能再解析一次 (TOCTOU)。彻底解决需要"解析 → 校验 → 用该 IP
直连"或出口代理 + 网络层 ACL —— 已在函数 docstring 里写明。
"""
from __future__ import annotations

import socket
import unittest
from unittest import mock

from console import plugin_host


class LiteralIpGate(unittest.TestCase):
    """第 1 道闸: 字面 IP。"""

    def test_private_and_loopback_rejected(self):
        for host in ("127.0.0.1", "10.0.0.1", "192.168.1.1",
                     "172.16.0.1", "169.254.169.254", "::1",
                     "0.0.0.0", "100.64.0.1"):
            url = "http://%s/x" % host
            ok, why = plugin_host._host_permissions_ok(url)
            self.assertFalse(ok, "%s 应被拒" % host)
            self.assertTrue(why)

    def test_localhost_names_rejected(self):
        for host in ("localhost", "localhost.localdomain"):
            ok, _ = plugin_host._host_permissions_ok("http://%s/" % host)
            self.assertFalse(ok, host)

    def test_public_ip_allowed(self):
        ok, why = plugin_host._host_permissions_ok("http://8.8.8.8/x")
        self.assertTrue(ok, why)

    def test_non_http_scheme_rejected(self):
        for url in ("file:///etc/passwd", "ftp://x/y", "gopher://x"):
            ok, _ = plugin_host._host_permissions_ok(url)
            self.assertFalse(ok, url)

    def test_missing_host_rejected(self):
        ok, _ = plugin_host._host_permissions_ok("http:///path")
        self.assertFalse(ok)


class DnsRebindingGate(unittest.TestCase):
    """第 2 道闸: 域名解析到内网要拒。"""

    def _fake_getaddrinfo(self, mapping):
        """构造与真实 socket.getaddrinfo 相同形状的返回值。

        真实返回是 5 元组, 其中 info[4] 是 (ip, port[, flowinfo, scopeid])。
        ⚠ mapping 的值必须是 **IP 列表** —— 传字符串会被逐字符迭代。
        """
        def _fn(host, port, *a, **kw):
            if host not in mapping:
                raise socket.gaierror("not found")
            ips = mapping[host]
            if isinstance(ips, str):
                ips = [ips]
            out = []
            for ip in ips:
                if ":" in ip:                       # IPv6
                    out.append((socket.AF_INET6, socket.SOCK_STREAM, 6, "",
                                (ip, 0, 0, 0)))
                else:                              # IPv4
                    out.append((socket.AF_INET, socket.SOCK_STREAM, 6, "",
                                (ip, 0)))
            return out
        return _fn

    def test_domain_resolving_to_private_rejected(self):
        with mock.patch.object(plugin_host.socket, "getaddrinfo",
                               self._fake_getaddrinfo(
                                   {"evil.example.com": "127.0.0.1"})):
            ok, why = plugin_host._host_permissions_ok(
                "http://evil.example.com/x")
        self.assertFalse(ok, "解析到 127.0.0.1 的域名必须被拒")
        self.assertIn("127.0.0.1", why)

    def test_domain_resolving_to_metadata_rejected(self):
        with mock.patch.object(plugin_host.socket, "getaddrinfo",
                               self._fake_getaddrinfo(
                                   {"meta.example.com": "169.254.169.254"})):
            ok, _ = plugin_host._host_permissions_ok(
                "http://meta.example.com/latest/meta-data/")
        self.assertFalse(ok)

    def test_domain_resolving_to_public_allowed(self):
        with mock.patch.object(plugin_host.socket, "getaddrinfo",
                               self._fake_getaddrinfo(
                                   {"good.example.com": "93.184.216.34"})):
            ok, why = plugin_host._host_permissions_ok(
                "http://good.example.com/x")
        self.assertTrue(ok, why)

    def test_dns_failure_rejected(self):
        """解析失败一律拒绝 —— 宁可少放行。"""
        with mock.patch.object(plugin_host.socket, "getaddrinfo",
                               self._fake_getaddrinfo({})):
            ok, why = plugin_host._host_permissions_ok(
                "http://nonexistent.invalid/x")
        self.assertFalse(ok)

    def test_dns_check_can_be_disabled(self):
        """resolve_dns=False 时只做字面判定 (给不需要 DNS 的调用方用)。"""
        with mock.patch.object(plugin_host.socket, "getaddrinfo",
                               self._fake_getaddrinfo(
                                   {"evil.example.com": "127.0.0.1"})):
            ok, _ = plugin_host._host_permissions_ok(
                "http://evil.example.com/x", resolve_dns=False)
        self.assertTrue(ok, "关闭 DNS 校验时只做字面判定")

    def test_multiple_ips_all_checked(self):
        """一个域名解析出多个 IP 时, 任一个是内网就拒。"""
        def _fn(host, port, *a, **kw):
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 0))
                    for ip in ("93.184.216.34", "10.1.2.3")]
        with mock.patch.object(plugin_host.socket, "getaddrinfo", _fn):
            ok, _ = plugin_host._host_permissions_ok(
                "http://mixed.example.com/x")
        self.assertFalse(ok, "只要有一个解析结果是内网就该拒")

    def test_cgnat_range_rejected(self):
        """100.64.0.0/10 (CGNAT) 不是私有地址, 但不该被代理访问。"""
        with mock.patch.object(plugin_host.socket, "getaddrinfo",
                               self._fake_getaddrinfo(
                                   {"cgnat.example.com": "100.64.0.1"})):
            ok, why = plugin_host._host_permissions_ok(
                "http://cgnat.example.com/x")
        self.assertFalse(ok, "CGNAT 地址必须被拒")


if __name__ == "__main__":
    unittest.main()
