# -*- coding: utf-8 -*-
"""流式容错解析 HAR（文件尾部被截断时也能提取出完整 entries）。"""
import json, os, sys, base64, collections
from urllib.parse import urlparse, parse_qsl

P = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), r"抖音IM窗口+消息查询和发送.har")

def iter_entries(path):
    """逐个吐出 log.entries 里的元素（JSON 对象）。容忍尾部截断。"""
    dec = json.JSONDecoder()
    buf = ""
    total = len(buf)
    with open(path, 'r', encoding='utf-8', errors='replace') as f:
        # 找到 "entries" 后的第一个 [
        CH = 1 << 22
        pos = None
        pre = ""
        while pos is None:
            chunk = f.read(CH)
            if not chunk:
                return
            pre += chunk
            i = pre.find('"entries"')
            if i != -1:
                j = pre.find('[', i)
                if j != -1:
                    pos = j + 1
                    rest = pre[j+1:]
                    break
            pre = pre[-32:] if len(pre) > 64 else pre
        buf = rest
        while True:
            k = 0
            L = len(buf)
            while k < L and buf[k] in ' \t\r\n,':
                k += 1
            if k >= L:
                chunk = f.read(CH)
                if not chunk: return
                buf = buf[k:] + chunk; continue
            if buf[k] == ']':
                return
            if buf[k] != '{':
                # 跳到下一个 { 或 ]
                buf = buf[k+1:]; continue
            try:
                obj, end = dec.raw_decode(buf, k)
            except ValueError:
                chunk = f.read(CH)
                if not chunk:
                    return
                buf = buf[k:] + chunk; continue
            yield obj
            buf = buf[end:]
            # 周期性裁剪已消费前缀，控制内存
            if len(buf) > (8 << 20):
                buf = buf[-1024:]

if __name__ == '__main__':
    hosts = collections.Counter()
    n = 0
    bad = 0
    apis = []
    for e in iter_entries(P):
        n += 1
        try:
            req = e.get('request', {})
            u = req.get('url', '')
            net = urlparse(u).netloc
            hosts[net] += 1
            if 'imapi' in net or 'im.' in net.split('.')[0:1] or 'message' in u:
                apis.append(e)
        except Exception:
            bad += 1
    print("解析到的 entry 数:", n, " 异常:", bad)
    print("总大小 MB:", round(os.path.getsize(P)/1048576,1))
    print("\n=== host 分布 (top 40) ===")
    for k,v in hosts.most_common(40):
        print(f"  {v:5d}  {k}")
