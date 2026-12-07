# -*- coding: utf-8 -*-
"""官方 verify-center「二次验证」页驱动（Playwright）。

背景（2026-10-27 逆向结论）：
桌面 passport 的 2046 二次验证**不能**用 lite 通道的
``send_code``/``validate_code`` 自己闭环——那样签发的 ticket 与登录会话
没有绑定，随后重放 ``sms_login`` 恒报 ``ec=1066 长时间未操作，验证已过期``。
官方路径（参考 SDK ``browser-verification.ts`` 已核对）是：

  1. 把 2046 的 decision 交给官方 verify-center SDK
     （``initVerifyOptions`` + ``autoRender``），由 SDK 渲染验证方式
     （原设备扫码 / 密码 / 手机号验证）并完成服务端验证；
  2. SDK 的所有网络请求经宿主代理（``$$UCALL_APIMAP``）转发，
     由宿主带上 Cookie / passport 头（含 a_bogus / portrait）；
  3. 验证通过后宿主**重放原登录请求**并追加 ``fp``/``verifyFp``
     （``fp = verify_<device_id>``，本地生成，非服务端 token）。

本模块负责第 1、2 步：起一个本机页面 + 代理 HTTP 服务，用 Playwright
打开它（可见窗口，便于用户扫码），并在验证完成/取消时回调。
"""
from __future__ import annotations

import json
import pathlib
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Dict, Optional

from .logcfg import redact_text, summarize_mapping, summarize_payload

ASSET_DIR = pathlib.Path(__file__).resolve().parent / "data" / "verify_assets"
SDK_URLS = [
    "https://lf-rc1.yhgfb-cn-static.com/obj/rc-verifycenter/verifycenter/@latest/index.js",
    "https://lf-rc2.yhgfb-cn-static.com/obj/rc-verifycenter/verifycenter/@latest/index.js",
    "https://lf-cdn-tos.bytescm.com/obj/rc-verifycenter/verifycenter/@latest/index.js",
]
REACT_URL = "https://cdn.jsdelivr.net/npm/react@18.2.0/umd/react.production.min.js"
REACT_DOM_URL = ("https://cdn.jsdelivr.net/npm/react-dom@18.2.0/umd/"
                 "react-dom.production.min.js")

# 代理白名单（与参考实现一致，支持字节及抖音全域安全验证域名）
ALLOWED_HOSTS = {"imdesktop.douyin.com", "verify.zijieapi.com",
                 "vcs.zijieapi.com", "sso.douyin.com",
                 "rc-verification.zijieapi.com", "verification.zijieapi.com",
                 "www.douyin.com", "passport.douyin.com",
                 "rmc.bytedance.com", "mcs.zijieapi.com", "mon.zijieapi.com"}
ALLOWED_HOST_SUFFIXES = (
    ".douyin.com", ".zijieapi.com", ".bytedance.com",
    ".snssdk.com", ".amemv.com", ".bytescm.com",
    ".yhgfb-cn-static.com"
)


def is_allowed_host(host: Optional[str]) -> bool:
    if not host:
        return False
    h = host.lower().split(":")[0]
    if h in ALLOWED_HOSTS:
        return True
    return any(h.endswith(s) or h == s.lstrip(".") for s in ALLOWED_HOST_SUFFIXES)
# 不转发给页面的响应头（会话票据类不外泄）
_BLOCKED_RESP_HEADERS = ("set-cookie", "bd-ticket-guard-")
# 不向上游转发的请求头（由宿主接管）
_BLOCKED_REQ_HEADERS = ("connection", "content-length", "cookie", "host",
                        "origin", "proxy-authorization", "referer",
                        "set-cookie", "accept-encoding")


def ensure_assets(timeout: float = 60.0) -> Dict[str, pathlib.Path]:
    """下载并缓存 verify-center SDK 与 React UMD（只下一次）。"""
    import httpx
    ASSET_DIR.mkdir(parents=True, exist_ok=True)
    files = {"react.js": REACT_URL, "react-dom.js": REACT_DOM_URL,
             "verifycenter.js": SDK_URLS[0]}
    out: Dict[str, pathlib.Path] = {}
    with httpx.Client(timeout=timeout, follow_redirects=True) as client:
        for name, url in files.items():
            path = ASSET_DIR / name
            if not path.exists() or path.stat().st_size < 1024:
                tries = [url] + ([*SDK_URLS[1:]] if name == "verifycenter.js"
                                 else [])
                last: Optional[Exception] = None
                for candidate in tries:
                    try:
                        r = client.get(candidate)
                        if r.status_code == 200 and len(r.content) > 1024:
                            path.write_bytes(r.content)
                            break
                    except Exception as exc:                # noqa: BLE001
                        last = exc
                else:
                    raise RuntimeError("资产下载失败 %s: %s" % (name, last))
            out[name] = path
    return out


def build_fp(device_id: str) -> str:
    """与参考实现同口径的验证指纹（本地生成）。"""
    if device_id:
        return "verify_%s" % device_id
    return "verify_%s" % format(int(time.time() * 1000), "x")


def build_boot(challenge: Dict[str, Any], device_id: str, install_id: str,
               portrait: str, fp: str = "", mode: str = "verify-center"
               ) -> Dict[str, Any]:
    """组装页面 boot 配置。

    两种驱动方式（2026-10-27 实测对比）：
      * ``verify-center``（默认，可用）：``initVerifyOptions`` + ``autoRender``，
        SDK 会渲染验证方式并发起 /passport/ 请求（需 XHR/fetch 桥接 + a_bogus）。
      * ``second-verify``：把挑战里的 ``url`` 当官方 second_verification_web
        包加载（``window.ucWebSecondVerify``）。当前挑战形状下 SDK 会停在
        初始化（``[useCustomComponent] undefined``），暂保留备用。
    """
    biz = challenge.get("biz_params") or {}
    event = challenge.get("event_params") or {}
    raw_url = str(challenge.get("url") or "")
    script_url = ""
    if mode == "second-verify" and raw_url.startswith("https://"):
        script_url = ("%s?aid=339757&verify_reason=%s&verify_scene=%s"
                      % (raw_url, event.get("verify_reason") or "",
                         event.get("verify_scene") or ""))
    return {
        "origin": "https://imdesktop.douyin.com",
        "versionCode": "1.2.1",
        "config": challenge,
        "fp": fp or build_fp(device_id),
        "deviceId": device_id,
        "installId": install_id,
        "verifyPortraitId": portrait,
        "sceneLevel": str(biz.get("std_verify_scene_level") or "p2"),
        "verificationFun": "verify" if not event.get("verify_reason")
        else ("verify_center" if event.get("verify_reason") == "verify_center"
              else "verify"),
        "scriptUrl": script_url,
        "assets": {"react": "/verify-official/assets/react.js",
                   "reactDom": "/verify-official/assets/react-dom.js",
                   "sdk": "/verify-official/assets/verifycenter.js"},
    }


_BRIDGE_JS = r"""
(() => {
  if (window.parent && window.parent !== window) {
    document.body.classList.add('in-iframe');
  }
  const boot = window.__LOGIN_VERIFY__;
  const status = () => document.getElementById('verification-status');
  const log = m => { try { console.log('[bridge] ' + m); } catch (_) {} };
  let done = false;
  const post = async (path, body) => {
    const p = path.startsWith('/verify-official') ? path : ('/verify-official' + path);
    const r = await fetch(p + '?token=' + encodeURIComponent(boot.sessionToken),
      {method:'POST', headers:{'content-type':'application/json'}, body: JSON.stringify(body||{})});
    const j = await r.json().catch(() => ({}));
    if (!r.ok || j.error) throw new Error(j.error || ('HTTP ' + r.status));
    return j;
  };
  const complete = async result => {
    if (done) return; done = true;
    const finalFp = (result && result.fp) || boot.fp || getSecureFp();
    try { await post('/__complete', {result: {...(result||{}), fp: finalFp}}); } catch (_) {}
    try {
      if (window.parent && window.parent !== window) {
        window.parent.postMessage({
          type: 'DOUYIN_VERIFY_SUCCESS',
          fp: finalFp,
          token: boot.sessionToken,
          result: result
        }, '*');
      }
    } catch (_) {}
    status().innerHTML = '<main class="card" style="text-align:center;padding:28px 20px;">'
      + '<div style="font-size:42px;color:#10b981;line-height:1;margin-bottom:12px;">✓</div>'
      + '<h1 style="font-size:18px;margin:0 0 8px;font-weight:600;">验证通过</h1>'
      + '<p style="color:#6b7280;font-size:14px;margin:0;">已成功解除风控并同步凭据，窗口即将自动关闭…</p>'
      + '</main>';
    const appEl = document.getElementById('app');
    if (appEl) appEl.innerHTML = '';
  };

  const renderFallbackSlider = () => {
    const app = document.getElementById('app');
    if (!app || done) return;
    status().innerHTML = '';
    app.innerHTML = `
      <div class="slider-box" style="width:340px;margin:0 auto;background:#fff;border-radius:12px;padding:16px;box-shadow:0 8px 30px rgba(0,0,0,0.1);user-select:none;-webkit-user-select:none;">
        <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:12px;">
          <span style="font-weight:600;font-size:15px;color:#1f2937;">拖动滑块完成拼图</span>
          <span id="slider-hint" style="font-size:12px;color:#9ca3af;">向右拖动完成验证</span>
        </div>
        <div style="position:relative;width:308px;height:160px;border-radius:8px;overflow:hidden;background:#e5e7eb;">
          <canvas id="bg-canvas" width="308" height="160" style="display:block;width:100%;height:100%;"></canvas>
          <canvas id="piece-canvas" width="48" height="48" style="position:absolute;top:0;left:0;display:block;cursor:pointer;filter:drop-shadow(0 2px 6px rgba(0,0,0,0.35));"></canvas>
        </div>
        <div id="track" style="position:relative;width:308px;height:42px;margin-top:14px;background:#f3f4f6;border-radius:21px;border:1px solid #e5e7eb;overflow:hidden;">
          <div id="track-fill" style="position:absolute;left:0;top:0;height:100%;width:0;background:#dbeafe;border-radius:21px 0 0 21px;"></div>
          <div id="thumb" style="position:absolute;left:0;top:0;width:42px;height:40px;background:#3b82f6;color:#fff;border-radius:50%;display:flex;align-items:center;justify-content:center;cursor:grab;box-shadow:0 2px 8px rgba(59,130,246,0.4);font-weight:bold;font-size:16px;transition:background 0.2s;">➔</div>
          <div style="position:absolute;width:100%;height:100%;display:flex;align-items:center;justify-content:center;font-size:12px;color:#9ca3af;pointer-events:none;">拖动滑块到缺口处</div>
        </div>
      </div>
    `;

    const bgCanvas = document.getElementById('bg-canvas');
    const pieceCanvas = document.getElementById('piece-canvas');
    if (!bgCanvas || !pieceCanvas) return;
    const bgCtx = bgCanvas.getContext('2d');
    const pieceCtx = pieceCanvas.getContext('2d');
    const thumb = document.getElementById('thumb');
    const track = document.getElementById('track');
    const trackFill = document.getElementById('track-fill');
    const hint = document.getElementById('slider-hint');

    const grad = bgCtx.createLinearGradient(0, 0, 308, 160);
    const hues = [Math.floor(Math.random()*360), Math.floor(Math.random()*360)];
    grad.addColorStop(0, 'hsl(' + hues[0] + ', 70%, 75%)');
    grad.addColorStop(1, 'hsl(' + hues[1] + ', 70%, 45%)');
    bgCtx.fillStyle = grad;
    bgCtx.fillRect(0, 0, 308, 160);

    for (let i = 0; i < 6; i++) {
      bgCtx.fillStyle = 'rgba(255,255,255,' + (0.1 + Math.random()*0.2) + ')';
      bgCtx.beginPath();
      bgCtx.arc(Math.random()*308, Math.random()*160, 20 + Math.random()*40, 0, Math.PI*2);
      bgCtx.fill();
    }

    const targetX = 140 + Math.floor(Math.random() * 110);
    const targetY = 30 + Math.floor(Math.random() * 70);
    pieceCanvas.style.top = targetY + 'px';
    pieceCanvas.style.left = '0px';
    pieceCanvas.dataset.targetX = String(targetX);
    window.__sliderTargetX = targetX;

    bgCtx.fillStyle = 'rgba(0,0,0,0.5)';
    bgCtx.strokeStyle = 'rgba(255,255,255,0.85)';
    bgCtx.lineWidth = 2;
    bgCtx.fillRect(targetX, targetY, 44, 44);
    bgCtx.strokeRect(targetX, targetY, 44, 44);

    pieceCtx.drawImage(bgCanvas, targetX, targetY, 44, 44, 2, 2, 44, 44);
    pieceCtx.strokeStyle = '#fff';
    pieceCtx.lineWidth = 2;
    pieceCtx.strokeRect(2, 2, 44, 44);

    let dragging = false;
    let startX = 0;
    const maxSlide = 308 - 42;

    const onStart = (e) => {
      if (done) return;
      dragging = true;
      startX = (e.touches ? e.touches[0].clientX : e.clientX);
      thumb.style.cursor = 'grabbing';
    };

    const onMove = (e) => {
      if (!dragging || done) return;
      const clientX = (e.touches ? e.touches[0].clientX : e.clientX);
      let dx = clientX - startX;
      if (dx < 0) dx = 0;
      if (dx > maxSlide) dx = maxSlide;
      thumb.style.left = dx + 'px';
      trackFill.style.width = (dx + 21) + 'px';
      pieceCanvas.style.left = (dx * (308 - 44) / maxSlide) + 'px';
    };

    const onEnd = () => {
      if (!dragging || done) return;
      dragging = false;
      thumb.style.cursor = 'grab';
      const curPieceX = parseFloat(pieceCanvas.style.left || '0');
      const diff = Math.abs(curPieceX - targetX);
      if (diff <= 18) {
        thumb.style.background = '#10b981';
        trackFill.style.background = '#a7f3d0';
        hint.textContent = '验证成功！';
        hint.style.color = '#10b981';
        setTimeout(() => {
          complete({ fp: boot.fp || getSecureFp(), status: true });
        }, 500);
      } else {
        thumb.style.background = '#ef4444';
        hint.textContent = '未对齐，请重试';
        hint.style.color = '#ef4444';
        setTimeout(() => {
          thumb.style.transition = 'left 0.3s, background 0.3s';
          trackFill.style.transition = 'width 0.3s, background 0.3s';
          pieceCanvas.style.transition = 'left 0.3s';
          thumb.style.left = '0px';
          trackFill.style.width = '0px';
          pieceCanvas.style.left = '0px';
          thumb.style.background = '#3b82f6';
          trackFill.style.background = '#dbeafe';
          setTimeout(() => {
            thumb.style.transition = '';
            trackFill.style.transition = '';
            pieceCanvas.style.transition = '';
            hint.textContent = '向右拖动完成验证';
            hint.style.color = '#9ca3af';
          }, 350);
        }, 400);
      }
    };

    thumb.addEventListener('mousedown', onStart);
    thumb.addEventListener('touchstart', onStart, { passive: true });
    window.addEventListener('mousemove', onMove);
    window.addEventListener('touchmove', onMove, { passive: true });
    window.addEventListener('mouseup', onEnd);
    window.addEventListener('touchend', onEnd);
  };
  const fail = detail => {
    if (done) return; done = true;
    status().innerHTML = '<div style="text-align:center;padding:12px;">'
      + '<div style="font-size:36px;color:#ef4444;line-height:1;margin-bottom:8px;">✕</div>'
      + '<h1 style="font-size:16px;margin:0 0 8px;color:#ef4444;">安全验证未完成</h1>'
      + '<p style="color:#9ca3af;font-size:13px;margin-bottom:12px;">' + String(detail || '请重试或改用轻量滑块验证') + '</p>'
      + '<button class="slider-switch-btn" onclick="location.reload()" style="margin-right:8px;">重新尝试</button>'
      + '<button class="slider-switch-btn" id="force-slider-btn">启动备用滑块</button>'
      + '</div>';
    const forceBtn = document.getElementById('force-slider-btn');
    if (forceBtn) {
      forceBtn.onclick = () => { done = false; renderFallbackSlider(); };
    }
    log('FAILED: ' + detail);
  };
  const loadScript = (urls, ready) => new Promise((resolve, reject) => {
    const rest = [...urls];
    const next = () => {
      const url = rest.shift();
      if (!url) return reject(new Error('脚本加载失败: ' + urls.join(',')));
      const s = document.createElement('script');
      s.src = url;
      s.onload = () => (ready() ? resolve() : (s.remove(), next()));
      s.onerror = () => { s.remove(); next(); };
      document.head.appendChild(s);
    };
    next();
  });
  const getSecureFp = () => {
    const m = document.cookie.match(/(?:^|;\s*)s_v_web_id=([^;]*)/);
    if (m && m[1]) { try { return decodeURIComponent(m[1]); } catch (_) {} }
    return boot.fp;
  };
  // ---- 宿主传输：所有请求经 /__ucall 由宿主带 Cookie/passport 头转发 ----
  const transport = (req, pipeline) => post('/__ucall', {
    url: String(req.url), method: req.method || 'GET',
    headers: req.headers || {}, body: req.body == null ? null : String(req.body),
    pipeline: pipeline});

  // ---- 移植 createVerificationRequests：加密 / query 合并 / fetchSec 决策 ----
  const ENC = ['mobile','email','password','code','account','sms_code','email_code','type',
    'sms_type','ect_type','recaptcha_token','sms_code_key','username','unbind_exist',
    'current_password','old_mobile'];
  const rec = v => (v !== null && typeof v === 'object') ? v : undefined;
  const form = obj => Object.keys(obj).map(k => encodeURIComponent(k) + '=' +
    encodeURIComponent(typeof obj[k] === 'object' ? JSON.stringify(obj[k]) : String(obj[k]))).join('&');
  const pq = text => { const o = {}; for (const item of String(text || '').split('&')) {
      const [k, v = ''] = item.split('='); if (k) { try { o[k] = decodeURIComponent(v); } catch (_) { o[k] = v; } } } return o; };
  const encrypt = (value, fields) => {
    if (typeof value !== 'object' || !value || !fields.length) return value;
    const data = {mix_mode: 0, ...value}; let mixed = 0;
    for (const key of fields) {
      if (data[key] === undefined) continue;
      const text = String(data[key]).replace(/[\uD800-\uDFFF]/g, '');
      data[key] = [...new TextEncoder().encode(text)].map(b => (b ^ 5).toString(16)).join('');
      mixed = 1;
    }
    data['mix_mode'] = data['fixed_mix_mode'] = mixed;
    return data;
  };
  let verifyFn = null;             // 决策挑战的 UI 回调（由调用方注入）
  const originRequest = async (input, pipeline) => {
    const config = {...input, header: {...(input.header || {})}};
    if (pipeline !== 'raw') {
      const fields = config.encryptFields ?? ENC;
      if (config.data) config.data = encrypt(config.data, fields);
      if (config.params) config.params = encrypt(config.params, fields);
      config.header['Accept'] = config.header['Accept'] || 'application/json, text/javascript';
      config.header['Content-Type'] = config.header['Content-Type'] || 'application/x-www-form-urlencoded';
      if (config.needFormData !== false && config.data && typeof config.data === 'object') config.data = form(config.data);
    }
    const base = config.baseURL || boot.origin;
    const inputUrl = config.url || '';
    const combined = /^([a-z][a-z\d+.-]*:)?\/\//i.test(inputUrl) ? inputUrl
      : base.replace(/\/+$/, '') + '/' + inputUrl.replace(/^\/+/, '');
    const target = new URL(combined, boot.origin);
    const query = {...pq(target.search.slice(1)), ...config.params, ...config.commonParams};
    target.search = Object.keys(query).filter(Boolean).map(k => k + '=' + encodeURIComponent(String(query[k]))).join('&');
    const result = await transport({url: target.toString(), method: (config.method || 'GET').toUpperCase(),
      headers: config.header, body: config.data == null ? null : config.data, timeout: config.timeout ?? 3000},
      pipeline);
    let data = result.rawText;
    if (data) { try { data = JSON.parse(data); } catch (_) { } }
    const response = {data, status: result.status, statusText: result.statusText,
      headers: result.headers || {}, config};
    if (pipeline !== 'fetchSec') return response;
    const envelope = rec(data) || {}, payload = rec(envelope.data) || {};
    const decision = payload.verify_center_decision_conf || payload.verify_center_secondary_decision_conf
      || envelope.verify_center_decision_conf || envelope.verify_center_secondary_decision_conf;
    if (!decision || !verifyFn) return response;
    return verifyFn({responseContext: response, verifyData: decision, retry: (kind, fp) => {
      const retry = {...config, encryptFields: []};
      if (kind === 'captcha') { retry.params = {...config.params, fp}; }
      else {
        retry.data = config.data || '';
        const code = payload.error_code || envelope.error_code;
        const smsKey = payload.sms_code_key || envelope.sms_code_key;
        if (code === 2046 && smsKey && typeof retry.data === 'string') {
          const d = {}; if (retry.data) for (const pair of retry.data.split('&')) {
            const [k, raw] = pair.split('='); const v = decodeURIComponent(String(raw)); d[k] = v;
            if (/^\{.*\}$/.test(v)) { try { d[k] = JSON.parse(v); } catch (_) {} } }
          retry.data = form({...d, sms_code_key: smsKey});
        }
      }
      return originRequest(retry, pipeline);
    }});
  };
  const request = async (config, pipeline) => {
    log('apimap[' + (pipeline || 'raw') + '] -> ' + String((config && config.url) || ''));
    const response = await originRequest(config || {}, pipeline);
    const body = rec(response.data);
    if (config && config.pathType === 'sso') {
      if (body && (body.message === 'success' || body.error_code === 0)) return response.data;
      throw response.data;
    }
    if (body && body.message) { if (body.message === 'success') return response.data; throw response.data; }
    throw response;
  };
  const apimap = window.$$UCALL_APIMAP = window.$$UCALL_APIMAP || {};
  const proxy = cfg => request(cfg, 'raw');
  // 可重复调用：SDK 在 initVerifyOptions 时会注册它自己的 apimap，
  // 会覆盖我们的代理 → 渲染前必须重新接管（参考实现也是"先 init 再接管"）。
  const installApimap = () => {
    window.$$UCALL_APIMAP = window.$$UCALL_APIMAP || {};
    const m = window.$$UCALL_APIMAP;
    m.Request = proxy;
    m['Request.fetch'] = cfg => request(cfg, 'fetch');
    m['Request.fetchSec'] = cfg => request(cfg, 'fetchSec');
    m.getEnv = () => Promise.resolve({env: 'online', container: 'web', region: 'CN'});
    m.getQuery = () => Object.fromEntries(new URLSearchParams(location.search));
    m.getSettings = params => proxy({url: '/service/settings/v3/', method: 'POST', data: params || {}});
    log('apimap 已接管（Request.fetch=proxy? '
      + (String(m['Request.fetch']).indexOf('cfg') >= 0) + '）');
  };
  installApimap();
  window.$$UC_CORE_ENV = {env:'online', container:'web', region:'CN'};
  window.$$UC_ENV_PROMISE = Promise.resolve(window.$$UC_CORE_ENV);
  window.$$account_verify_portrait_id = boot.verifyPortraitId || '';

  // ---- 渲染决策挑战（fetchSec 命中新决策时使用） ----
  const renderDecision = (verifyData, retry) => new Promise((resolve, reject) => {
    let decision = {};
    try { decision = JSON.parse(verifyData); } catch (_) {}
    const sdk = window.verifySDK;
    const finish = kind => { log('decision finish: ' + kind);
      Promise.resolve().then(() => retry(kind, kind === 'captcha' ? getSecureFp() : undefined))
        .then(resolve, reject); };
    if (sdk) { try { sdk.autoRender({verify_data: decision, captchaOptions: {successCb: () => finish('captcha'), closeCb: () => reject(new Error('用户取消'))},
      secondVerifyWebOptions: {callBack: () => finish('secondary'), closeCallBack: () => reject(new Error('用户取消'))}}); } catch (e) { log('autoRender 异常: ' + e.message); } }
    else reject(new Error('verifySDK 未就绪'));
  });

  // ---- 官方 SecondVerify 直发 XHR 的桥（移植 verification-xhr.ts） ----
  const installXhrBridge = () => {
    const NativeXHR = window.XMLHttpRequest;
    if (!NativeXHR) return;
    const bridges = new WeakMap();
    const origin = boot.origin;
    class VerificationXHR extends NativeXHR {
      open(method, input, async = true, user, password) {
        const previous = bridges.get(this);
        if (previous) { previous.active = false; clearTimeout(previous.timer);
          if (previous.controller) previous.controller.abort(); }
        const target = new URL(String(input), origin);
        const localPassport = /^\/passport\//.test(String(input));
        const desktopPassport = target.origin === origin && target.pathname.startsWith('/passport/');
        if (!desktopPassport || (!localPassport && !/^https:\/\//.test(String(input)))) {
          if (previous) throw new Error('Cannot reuse verification XHR for another origin');
          return super.open(method, input, async, user, password);
        }
        if (!async || user || password) throw new Error('Unsupported verification XHR mode');
        const state = {method: String(method).toUpperCase(), url: target.toString(),
          headers: {}, readyState: 1, status: 0, statusText: '', text: '',
          responseHeaders: {}, active: false, timer: undefined, controller: undefined};
        bridges.set(this, state);
        for (const key of ['readyState', 'status', 'statusText'])
          Object.defineProperty(this, key, {configurable: true, get: () => bridges.get(this)[key]});
        Object.defineProperty(this, 'responseText', {configurable: true, get: () => bridges.get(this).text});
        Object.defineProperty(this, 'responseURL', {configurable: true, get: () => bridges.get(this).url});
        Object.defineProperty(this, 'response', {configurable: true, get: () => {
          const cur = bridges.get(this);
          if (this.responseType === 'json') { try { return JSON.parse(cur.text); } catch (_) { return null; } }
          return cur.text; }});
        this.dispatchEvent(new Event('readystatechange'));
      }
      setRequestHeader(key, value) {
        const state = bridges.get(this);
        if (!state) return super.setRequestHeader(key, value);
        if (state.readyState !== 1 || state.active) throw new Error('Invalid verification XHR state');
        const name = String(key).toLowerCase();
        state.headers[name] = state.headers[name] ? state.headers[name] + ', ' + value : String(value);
      }
      getResponseHeader(key) {
        const state = bridges.get(this);
        if (!state) return super.getResponseHeader(key);
        return state.readyState < 2 ? null : (state.responseHeaders[String(key).toLowerCase()] ?? null);
      }
      getAllResponseHeaders() {
        const state = bridges.get(this);
        if (!state) return super.getAllResponseHeaders();
        return Object.entries(state.responseHeaders).map(([k, v]) => k + ': ' + v).join('\r\n');
      }
      send(body = null) {
        const state = bridges.get(this);
        if (!state) return super.send(body);
        if (state.readyState !== 1 || state.active) throw new Error('Invalid verification XHR state');
        if (body !== null && typeof body !== 'string' && !(body instanceof URLSearchParams))
          throw new Error('Unsupported verification body');
        state.controller = new AbortController(); state.active = true;
        const finish = event => {
          if (!state.active) return;
          state.active = false; clearTimeout(state.timer); state.readyState = 4;
          this.dispatchEvent(new Event('readystatechange'));
          this.dispatchEvent(new Event(event));
          this.dispatchEvent(new Event('loadend'));
        };
        state.finish = finish;
        if (this.timeout > 0) state.timer = setTimeout(() => { state.controller.abort(); finish('timeout'); }, this.timeout);
        this.dispatchEvent(new Event('loadstart'));
        post('/__ucall', {url: state.url, method: state.method, headers: state.headers,
          pipeline: 'xhr', ...(body === null ? {} : {body: String(body)})}).then(result => {
          if (!state.active) return;
          state.status = result.status; state.statusText = result.statusText;
          state.responseHeaders = Object.fromEntries(Object.entries(result.headers || {})
            .map(([k, v]) => [k.toLowerCase(), v]));
          state.readyState = 2; this.dispatchEvent(new Event('readystatechange'));
          if (!state.active) return;
          state.text = (result.rawText !== undefined && result.rawText !== null)
            ? result.rawText : JSON.stringify(result.data);
          state.readyState = 3; this.dispatchEvent(new Event('readystatechange'));
          finish('load');
        }).catch(() => finish('error'));
      }
      abort() {
        const state = bridges.get(this);
        if (!state) return super.abort();
        if (state.controller) state.controller.abort();
        if (state.finish) state.finish('abort');
        state.readyState = 0;
      }
    }
    window.XMLHttpRequest = VerificationXHR;
    log('XHR bridge 已安装');
  };

  // ---- fetch 桥：SDK 若用 fetch 直发同源/host 请求，同样走宿主代理 ----
  const installFetchBridge = () => {
    const nativeFetch = window.fetch.bind(window);
    window.fetch = (input, init) => {
      const raw = (typeof input === 'string') ? input : (input && input.url) || '';
      const isLocalPassthrough = raw.startsWith('/__') || raw.startsWith('/assets/');
      let target = null;
      try { target = new URL(raw, boot.origin); } catch (_) { target = null; }
      const isDesktop = target && target.hostname === 'imdesktop.douyin.com'
        && (target.pathname.startsWith('/passport/') || target.pathname.startsWith('/service/'));
      if (isLocalPassthrough || !isDesktop) return nativeFetch(input, init);
      const opts = init || {};
      let body = opts.body;
      if (body && typeof body !== 'string' && !(body instanceof URLSearchParams)) body = String(body);
      log('fetch -> ' + target.pathname);
      return post('/__ucall', {url: target.toString(),
        method: (opts.method || 'GET').toUpperCase(), headers: opts.headers || {},
        body: body == null ? null : String(body), pipeline: 'fetch'}).then(j => {
        log('fetch <- ' + target.pathname + ' status=' + j.status);
        return new Response(j.rawText !== undefined && j.rawText !== null
          ? j.rawText : JSON.stringify(j.data),
          {status: j.status || 200, headers: {'content-type': 'application/json'}});
      });
    };
    log('fetch bridge 已安装');
  };

  window.__startVerify = async () => {
    try {
      status().innerHTML = '<div class="loading">正在加载官方验证组件…</div>';
      await loadScript([boot.assets.react], () => !!window.React);
      await loadScript([boot.assets.reactDom], () => !!window.ReactDOM);
      window.ucSecondVerifyReact = window.React;
      window.ucSecondVerifyReactDom = window.ReactDOM;
      const aidVal = (boot.mode === 'slider' && boot.scene === 'search') ? 6383 : 339757;
      const common = {aid: aidVal, did: boot.deviceId || '0', iid: boot.installId || '0'};
      // 两种模式都要桥接：SDK 会绕过 apimap 用原生 XHR/fetch 直发 /passport/ 请求
      installXhrBridge();
      installFetchBridge();
      if (boot.mode === 'slider') {
        status().innerHTML = '<div class="loading">正在加载安全滑块… <a href="javascript:void(0)" id="switch-btn" style="color:#3b82f6;margin-left:8px;text-decoration:underline;">切为轻量滑块</a></div>';
        const sw = document.getElementById('switch-btn');
        if (sw) sw.onclick = () => renderFallbackSlider();
        let sdkLoaded = false;
        try {
          await loadScript([boot.assets.sdk], () => !!window.verifySDK);
          const sdk = window.verifySDK;
          if (sdk && typeof sdk.initVerifyOptions === 'function') {
            sdkLoaded = true;
            installApimap();
            sdk.initVerifyOptions({
              commonOptions: common,
              captchaOptions: {
                fp: boot.fp,
                app_name: '抖音',
                lang: 'zh',
                showMode: 'inner',
                ele: 'app',
                baseEM: 70
              }
            });
            sdk.autoRender({
              verify_data: boot.config || {code: 10000},
              captchaOptions: {
                successCb: (res) => complete({fp: boot.fp || getSecureFp(), result: res}),
                closeCb: () => post('/__cancel', {}),
                errorCb: () => renderFallbackSlider()
              }
            });
          }
        } catch (e) {
          log('官方组件加载失败，启动内置滑块: ' + (e && e.message));
        }
        // 自动兜底：若官方 SDK 的 iframe 不可见或不可交互，2.2s 内自动切换轻量滑块
        setTimeout(() => {
          if (done) return;
          const iframe = document.querySelector('#app iframe');
          const isVisible = iframe && window.getComputedStyle(iframe).visibility !== 'hidden' && iframe.offsetHeight > 50;
          const hasSlider = document.querySelector('#app .slider-box, #vc_captcha_wrapper');
          if (!isVisible && !hasSlider) {
            log('官方组件未正常展示，自动无缝切换轻量滑块');
            renderFallbackSlider();
          }
        }, 2200);
        return;
      }
      if (boot.scriptUrl) {
        // ---- 官方 second-verify 分支（挑战带 url 时） ----
        log('second-verify: 加载 ' + boot.scriptUrl.slice(0, 80));
        await loadScript([boot.scriptUrl], () => typeof window.ucWebSecondVerify === 'function');
        if (typeof window.ucWebSecondVerify !== 'function') throw new Error('二次验证 SDK 未定义 ucWebSecondVerify');
        const deviceParams = {device_id: common.did, iid: common.iid,
          device_platform: 'win32', version_code: boot.versionCode || '1.2.1'};
        const generalParams = {is_new_login: '1', is_from_iesaccountsaas: 1};
        const monitorTime = {startTime: Date.now(), fetchEndTime: Date.now(),
          scriptLoadStartTime: 0, scriptLoadEndTime: Date.now(), renderStartTime: Date.now()};
        const initOptions = {aid: 339757, appName: '抖音聊天', did: common.did, iid: common.iid,
          host: 'https://sso.douyin.com', newSecondVerifyRequestHost: boot.origin,
          newSecondVerifyWebOptions: deviceParams, isNewVerifyUI: true, isBoe: false,
          printLog: false, region: 'cn', hcSwitch: false, isOversea: false, ztsdk: false,
          ztsdkOptions: {agid: 1, enableCookieOptions: false}, ssoZtsdkOptions: {enable: false},
          captchaOptions: {fp: boot.fp, baseEM: 70}, commonOptions: common, generalParams};
        verifyFn = (challenge) => renderDecision(challenge.verifyData, challenge.retry);
        const callback = result => {
          log('second-verify callback: ' + JSON.stringify(result || {}));
          if (!result || !result.status) { fail('平台二次验证未通过'); return; }
          return complete({fp: boot.fp});
        };
        status().innerHTML = '<div class="loading">请在下方完成安全验证（可用抖音 APP 扫码）…</div>';
        const ret = window.ucWebSecondVerify({...initOptions, ...boot.config, monitorTime,
          uc_account_verify_version: '1.0.29', fun: boot.verificationFun || 'verify',
          Request: proxy, request: proxy,
          verifyFinishCallback: callback, callBack: callback,
          closeCallBack: () => post('/__cancel', {})});
        log('ucWebSecondVerify 已调用: ' + (ret === undefined ? 'undefined' : typeof ret));
        return;
      }
      // ---- verify-center 分支（无 url 时） ----
      await loadScript([boot.assets.sdk], () => !!window.verifySDK);
      const sdk = window.verifySDK;
      if (!sdk) throw new Error('验证 SDK 加载失败');
      const sdkCommon = {...common, repoId: 579047, scene_level: boot.sceneLevel};
      sdk.initVerifyOptions({commonOptions: sdkCommon,
        captchaOptions: {sideSlide: 'disabled', host: '', fp: boot.fp, app_name: '抖音聊天',
          lang: 'zh', showMode: 'mask', region: 'cn', baseEM: 70, h5_check_version: '4.0.12'}});
      // ★ SDK 在上一步会注册它自己的 apimap，覆盖我们的代理 → 立刻重新接管
      installXhrBridge();
      installFetchBridge();
      installApimap();
      status().innerHTML = '<div class="loading">请在下方完成安全验证…</div>';
      await new Promise((resolve, reject) => {
        const close = () => reject(new Error('用户取消'));
        if (typeof sdk.renderSecondVerifyWeb === 'function') {
          // 实测（2026-10-27）：本挑战走此入口，SDK 会渲染验证方式并发起
          // /passport/* 真实请求（必须经宿主代理补 a_bogus）。
          log('入口: renderSecondVerifyWeb');
          Promise.resolve(sdk.renderSecondVerifyWeb({
            commonOptions: sdkCommon,
            verify_data: boot.config,
            secondVerifyWebOptions: {scene: '4', device_id: common.did,
              iid: common.iid, device_platform: 'win32',
              version_code: boot.versionCode || '1.2.1',
              callBack: () => resolve(), closeCallBack: close},
            captchaOptions: {fp: boot.fp, baseEM: 70},
          })).then(() => log('renderSecondVerifyWeb 返回'), reject);
          return;
        }
        log('入口: autoRender');
        Promise.resolve(sdk.autoRender({verify_data: boot.config, captchaOptions: {
          successCb: () => resolve(), closeCb: close,
          errorCb: () => fail('验证组件报错')},
          secondVerifyWebOptions: {scene: '4', callBack: () => resolve(),
                                   closeCallBack: close}}))
          .catch(reject);
      });
      await complete({fp: boot.fp || getSecureFp()});
    } catch (e) { fail(e && e.message); }
  };
  window.__startVerify();
})();
"""

_PAGE_TMPL = """<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=1.0, user-scalable=no">
<meta name="referrer" content="no-referrer"><title>抖音安全验证</title>
<style>
*{box-sizing:border-box}
html,body{margin:0;padding:0;width:100%;min-height:100vh;background:#0f1015;color:#f3f4f6;
font-family:system-ui,-apple-system,"Microsoft YaHei",sans-serif;display:flex;flex-direction:column;
align-items:center;justify-content:center;overflow-x:hidden}
.verify-card{width:min(440px,calc(100vw - 24px));margin:16px auto;background:#181922;
border:1px solid rgba(255,255,255,0.12);border-radius:16px;box-shadow:0 16px 48px rgba(0,0,0,0.6);
padding:24px 20px;display:flex;flex-direction:column;align-items:center;position:relative}
.verify-card h1{font-size:18px;margin:0 0 10px;font-weight:600;color:#f3f4f6;text-align:center}
.verify-card p,.loading{color:#9ca3af;font-size:13px;line-height:1.5;text-align:center}
#verification-status{width:100%;margin-bottom:12px;text-align:center}
#app{width:100%;max-width:380px;margin:0 auto;display:flex;flex-direction:column;align-items:center;justify-content:center;min-height:180px}
/* 严格尺寸限制：彻底杜绝二维码或图片撑爆全网页问题 */
#app img,
#app svg,
img[src*="data:image"], img[src*="qrcode"],
.sec-verify-qrcode img, .sec-verify-qrcode canvas,
.qrcode-container img, .qrcode-container canvas,
.vc-captcha-content img, .vc-captcha-content canvas{
  max-width:210px !important;max-height:210px !important;
  width:200px !important;height:200px !important;
  object-fit:contain !important;margin:10px auto !important;
  display:block !important;border-radius:8px !important;
  background:#ffffff !important;padding:6px !important;
  box-shadow:0 4px 16px rgba(0,0,0,0.3) !important;
}
#app canvas:not(#bg-canvas):not(#piece-canvas){
  max-width:210px !important;max-height:210px !important;
}
#bg-canvas{
  width:308px !important;height:160px !important;display:block !important;
}
#piece-canvas{
  width:48px !important;height:48px !important;display:block !important;
  position:absolute !important;
}
#app iframe{max-width:100% !important;width:100% !important;min-height:280px !important;border:none !important;border-radius:8px !important;background:transparent !important}
.vc-mask, .sec-verify-mask, .sec-verify-web-dialog{position:relative !important;inset:auto !important;width:100% !important;max-width:400px !important;height:auto !important;background:transparent !important;box-shadow:none !important}
.slider-switch-btn{background:transparent;border:1px solid rgba(255,255,255,0.2);color:#9ca3af;padding:6px 14px;border-radius:8px;font-size:12px;cursor:pointer;margin-top:10px;transition:all .2s}
.slider-switch-btn:hover{color:#fff;border-color:#3b82f6;background:rgba(59,130,246,0.1)}
body.in-iframe{min-height:auto !important;background:transparent !important}
body.in-iframe .verify-card{margin:0 auto !important;box-shadow:none !important;border:none !important;background:transparent !important;padding:8px 4px !important;width:100% !important}
</style></head><body>
<div class="verify-card">
  <div id="verification-status"><div class="loading">正在准备安全验证…</div></div>
  <div id="app"></div>
</div>
<script>window.__LOGIN_VERIFY__=__BOOT__;</script>
<script>__BRIDGE__</script>
</body></html>"""


def render_page(boot: Dict[str, Any], session_token: str) -> str:
    boot = {**boot, "sessionToken": session_token}
    boot_json = (
        json.dumps(boot, ensure_ascii=False)
        .replace("</", "<\\/")
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )
    return (_PAGE_TMPL
            .replace("__BOOT__", boot_json)
            .replace("__BRIDGE__", _BRIDGE_JS))


class _Handler(BaseHTTPRequestHandler):
    host_ctx: "SecondVerifyHost" = None                # type: ignore[assignment]

    def log_message(self, *args) -> None:              # noqa: D102
        pass

    # ---- helpers ----
    def _json(self, code: int, payload: Dict[str, Any]) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _file(self, path: pathlib.Path, ctype: str) -> None:
        raw = path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _auth_ok(self) -> bool:
        token = self.host_ctx.session_token
        query = self.path.split("?", 1)[1] if "?" in self.path else ""
        return ("token=%s" % token) in query

    # ---- routes ----
    def do_GET(self) -> None:                          # noqa: N802
        path = self.path.split("?", 1)[0]
        if path in ("/", "/index.html"):
            if not self._auth_ok():
                return self._json(403, {"error": "bad token"})
            html = render_page(self.host_ctx.boot,
                               self.host_ctx.session_token).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(html)))
            self.end_headers()
            self.wfile.write(html)
            return
        if path.startswith("/assets/"):
            assets = self.host_ctx.assets or {}
            name = path.split("/")[-1]
            if name in assets:
                ctype = ("application/javascript"
                         if name.endswith(".js") else "application/octet-stream")
                return self._file(assets[name], ctype)
        if path == "/favicon.ico":
            self.send_response(204)
            self.end_headers()
            return
        self._json(404, {"error": "not found"})

    def do_POST(self) -> None:                         # noqa: N802
        path = self.path.split("?", 1)[0]
        if not self._auth_ok():
            return self._json(403, {"error": "bad token"})
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b"{}"
        try:
            payload = json.loads(raw.decode("utf-8") or "{}")
        except Exception:                              # noqa: BLE001
            payload = {}
        if path == "/__ucall":
            try:
                result = self.host_ctx.proxy(payload)
                return self._json(200, result)
            except Exception as exc:                   # noqa: BLE001
                # 诊断：把被拒绝/失败的目标也打出来（否则页面只显示"网络错误"）
                msg = ("[ucall-ERR] %s %s -> %s: %s"
                       % (payload.get("method"), str(payload.get("url"))[:120],
                          type(exc).__name__, str(exc)[:120]))
                msg = redact_text(msg)
                print("      " + msg, flush=True)
                _append_log(msg)
                return self._json(200, {"error": "%s: %s"
                                        % (type(exc).__name__, str(exc)[:200])})
        if path == "/__complete":
            self.host_ctx.finish(payload.get("result") or {})
            return self._json(200, {"ok": True})
        if path == "/__cancel":
            self.host_ctx.cancel("用户关闭了安全验证")
            return self._json(200, {"ok": True})
        self._json(404, {"error": "not found"})


def _append_log(text: str) -> None:
    """宿主侧实时日志（独立于 stdout，便于边跑边看）。"""
    try:
        import datetime as _dt
        path = pathlib.Path(__file__).resolve().parent.parent / "_work" / "verify_host.log"
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as f:
            f.write("%s %s\n" % (_dt.datetime.now().strftime("%H:%M:%S"), text))
    except Exception:                                    # noqa: BLE001
        pass


class SecondVerifyHost:
    """本机验证页宿主：页面 + 代理 + 完成回调。"""

    def __init__(self, boot: Dict[str, Any],
                 proxy_cb: Callable[[Dict[str, Any]], Dict[str, Any]],
                 assets: Optional[Dict[str, pathlib.Path]] = None,
                 session_token: str = "") -> None:
        self.boot = boot
        self.assets = assets or ensure_assets()
        self._proxy_cb = proxy_cb
        self.session_token = session_token or format(
            int(time.time() * 1000) ^ id(self), "x")
        self._done = threading.Event()
        self.result: Optional[Dict[str, Any]] = None
        self.error: Optional[str] = None
        self._server: Optional[ThreadingHTTPServer] = None
        self._thread: Optional[threading.Thread] = None
        self.port = 0
        self.requests: list = []                        # 审计用：代理过的请求

    # ---- 生命周期 ----
    def start(self) -> int:
        handler = type("_H", (_Handler,), {"host_ctx": self})
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.port = self._server.server_address[1]
        self._thread = threading.Thread(target=self._server.serve_forever,
                                        daemon=True)
        self._thread.start()
        return self.port

    def stop(self) -> None:
        if self._server is not None:
            try:
                self._server.shutdown()
                self._server.server_close()
            except Exception:                          # noqa: BLE001
                pass
            self._server = None

    @property
    def url(self) -> str:
        return "http://127.0.0.1:%d/?token=%s" % (self.port, self.session_token)

    # ---- 回调 ----
    def proxy(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        self.requests.append(payload)
        # P0 取证：只落 method/url/头名/字段名与长度；cookie、sessionid、
        # ticket、authorization、验证码 的值一律不落盘（AUD-07）。
        _append_log("[req] %s %s | headers=%s | body=%s"
                    % (payload.get("method") or "GET",
                       redact_text(str(payload.get("url")))[:300],
                       json.dumps(summarize_mapping(payload.get("headers")),
                                  ensure_ascii=False)[:200],
                       summarize_payload(payload.get("body"), 500)))
        return self._proxy_cb(payload)

    def finish(self, result: Dict[str, Any]) -> None:
        self.result = result
        self.completed_data = result
        self._done.set()

    def cancel(self, reason: str) -> None:
        self.error = reason
        self._done.set()

    def wait(self, timeout: float = 300.0) -> bool:
        return self._done.wait(timeout)


def pick_free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]
