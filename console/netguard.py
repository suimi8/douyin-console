# -*- coding: utf-8 -*-
"""公共 SSRF/IP 黑名单 (P2-15: 两套黑名单收敛为单一实现)。

为什么收敛
----------
2026-11-06 审计 P2-15: ``plugin_host._host_permissions_ok`` 的字面判定与
``websearch._PRIVATE_NETS`` 是两套独立实现, 黑名单互有缺口 (websearch 缺
CGNAT 100.64.0.0/10; 两边都缺 NAT64 64:ff9b::/96)。凡是"这个 IP/主机能不
能出网"的问题都应该来这里要答案 —— 新增网段只改一处, 不会再漂移。

为什么属性判定之上还要叠显式网段
--------------------------------
``ipaddress`` 的 is_private / is_loopback 等属性随解释器版本演进 (例如
3.9.5 才修正 IPv4-mapped 地址的判定), 只依赖属性层等于把安全边界押在
Python 版本上。显式网段列表是**双重保险**: 两个来源结论不一致时按更严的算。

为什么只依赖标准库
------------------
本模块处在所有网络出口 (插件 http / websearch / 市场索引 / api 代理) 的
公共依赖路径上, 引入三方依赖会同时扩大供应链面与循环 import 风险;
ipaddress + socket 已完全够用。
"""
from __future__ import annotations

import ipaddress
import socket
from typing import Tuple

# ---------------------------------------------------------------- 显式网段
# IPv4 黑名单 (websearch 旧列表 + CGNAT 100.64.0.0/10, 即两套实现的并集):
#   0.0.0.0/8      "本网络" 段, 不可路由
#   10.0.0.0/8     RFC1918 私网
#   100.64.0.0/10  CGNAT (RFC 6598): is_private 对它返回 False, 必须显式列
#   127.0.0.0/8    回环
#   169.254.0.0/16 链路本地 (含云元数据 169.254.169.254)
#   172.16.0.0/12  RFC1918 私网
#   192.168.0.0/16 RFC1918 私网
#   224.0.0.0/4    组播
#   240.0.0.0/4    保留
_BLACK_V4 = tuple(ipaddress.ip_network(x) for x in (
    "0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8",
    "169.254.0.0/16", "172.16.0.0/12", "192.168.0.0/16",
    "224.0.0.0/4", "240.0.0.0/4",
))

# IPv6 黑名单 (websearch 旧列表 + 新增段):
#   ::1/128        回环
#   fc00::/7       ULA 私网
#   fe80::/10      链路本地
#   ff00::/8       组播
#   64:ff9b::/96   NAT64 (RFC 6052): 目的地址内嵌真实 IPv4, NAT64 网关会把
#                  流量转成内嵌 IPv4 发往 IPv4 网络 —— 内嵌内网地址即内网穿透
#   ::ffff:0:0/96  IPv4-mapped: Python >= 3.9.5 的属性判定已能识别映射的
#                  loopback 等, 但显式整段拉黑做双重保险 (真实公网地址本就
#                  不应以映射形式出现, 全拒无功能损失)
_BLACK_V6 = tuple(ipaddress.ip_network(x) for x in (
    "::1/128", "fc00::/7", "fe80::/10", "ff00::/8",
    "64:ff9b::/96", "::ffff:0:0/96",
))

# 供旧引用 (websearch._PRIVATE_NETS) 兼容: 合并后的总表
PRIVATE_NETS = _BLACK_V4 + _BLACK_V6

_NAT64_NET = ipaddress.ip_network("64:ff9b::/96")


def _embedded_ipv4(ip: "ipaddress.IPv4Address | ipaddress.IPv6Address"
                   ) -> "ipaddress.IPv4Address | None":
    """从 IPv6 地址里提取内嵌的 IPv4 (mapped / NAT64), 无则返回 None。"""
    if ip.version != 6:
        return None
    mapped = getattr(ip, "ipv4_mapped", None)
    if mapped is not None:
        return mapped
    if ip in _NAT64_NET:
        return ipaddress.IPv4Address(ip.packed[12:16])
    return None


def is_public_ip(ip) -> Tuple[bool, str]:
    """单个 IP 的黑名单判断: 属性层 + 显式网段层 + 内嵌 IPv4 复检。

    返回 (是否放行, 拒绝原因)。为什么三层都跑: 属性层拦"语义上私有的"
    (含未来新增的保留段), 网段层兜住"属性判定随版本漂移"的缺口,
    内嵌 IPv4 复检处理 mapped/NAT64 这类"伪装成 IPv6 的 IPv4"。
    """
    if (ip.is_private or ip.is_loopback or ip.is_link_local
            or ip.is_reserved or ip.is_multicast or ip.is_unspecified):
        return False, "内网/保留地址 %s" % ip
    for net in (_BLACK_V4 if ip.version == 4 else _BLACK_V6):
        if ip in net:
            return False, "黑名单网段 %s 命中 %s" % (net, ip)
    v4 = _embedded_ipv4(ip)
    if v4 is not None:
        ok, why = is_public_ip(v4)
        if not ok:
            return False, "%s 内嵌 IPv4 %s 落在内网" % (ip, v4)
    return True, ""


def literal_ip_ok(host: str) -> Tuple[bool, str] | None:
    """把 host 当 IP 字面量判定; 不是 IP 字面量时返回 None (调用方再走 DNS)。"""
    try:
        ip = ipaddress.ip_address((host or "").strip().strip("[]"))
    except ValueError:
        return None
    return is_public_ip(ip)


def resolved_ips_ok(host: str) -> Tuple[bool, str]:
    """DNS 解析并校验**每一个**解析结果都在公网段。

    解析失败 (域名不存在 / DNS 不可用) 一律拒绝 —— 宁可少放行。
    注意: 这里的解析结果与实际连接时的解析是两次独立查询 (TOCTOU 窗口),
    彻底消除需要"解析 → 校验 → 用该 IP 直连"或连接后 peer 复检,
    见 plugin_host._default_http_getter 的连接后复检。
    """
    try:
        infos = socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)
    except Exception as exc:
        return False, "域名解析失败 %s (%s)" % (host, type(exc).__name__)
    if not infos:
        return False, "域名解析无结果 %s" % host
    for info in infos:
        ip_s = info[4][0]
        try:
            ip = ipaddress.ip_address(ip_s)
        except ValueError:
            return False, "无法解析地址 %s" % ip_s
        ok, why = is_public_ip(ip)
        if not ok:
            return False, "域名 %s 解析到 %s" % (host, why)
    return True, ""


def is_public_host(host: str) -> bool:
    """bool 简化语义 (websearch._is_public_host 的委托目标): 任何不确定都 False。"""
    ok, _ = resolved_ips_ok(host)
    return ok