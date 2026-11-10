'use strict';
/*
 * mstoken_node.js — best-effort Node path for the msToken provider.
 *
 * Evidence chain (see console/IM_FINDINGS.md / _work/agent_notes/X1_ws_mstoken.md):
 *   webmssdk.js  -> _0x5e4ff6()/_0x53074b(['/web/report'])
 *   POST https://mssdk.bytedance.com/web/common?ms_appid=6383&msToken=<seed>
 *   body {"magic":538969122,"version":1,"dataType":8,"strData":"...","tspFromClient":...,"ulr":1}
 *   response header x-ms-token = new 184-char token (also Set-Cookie msToken=...)
 *
 * This harness loads the real webmssdk in a minimal browser sandbox, lets the SDK
 * build its own /web/common request, and (if it does) performs that request with
 * Node https to read x-ms-token.  It prints one JSON line.  Failure is reported,
 * never invented.
 *
 * Usage: node _work/mstoken_node.js [seedToken]
 */
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const https = require('https');
const { URL } = require('url');
const { buildSandbox } = require('./browser_env.js');

const ROOT = path.dirname(__dirname);
const CAP = path.join(ROOT, '_work', 'im_capture');
const seed = process.argv[2] || '';

function out(obj) {
  process.stdout.write(JSON.stringify(obj) + '\n');
}

function httpPost(urlStr, body, headers) {
  return new Promise((resolve, reject) => {
    const u = new URL(urlStr);
    const req = https.request({
      hostname: u.hostname, port: 443, path: u.pathname + u.search,
      method: 'POST',
      headers: Object.assign({
        'Content-Type': 'text/plain;charset=UTF-8',
        'Content-Length': Buffer.byteLength(body),
        'Origin': 'https://www.douyin.com',
        'Referer': 'https://www.douyin.com/',
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/136.0.7103.59 Safari/537.36',
        'Accept': '*/*',
      }, headers || {}),
      timeout: 15000,
    }, (res) => {
      const chunks = [];
      res.on('data', (c) => chunks.push(c));
      res.on('end', () => resolve({
        status: res.statusCode,
        headers: res.headers,
        body: Buffer.concat(chunks).toString('utf8'),
      }));
    });
    req.on('timeout', () => req.destroy(new Error('timeout')));
    req.on('error', reject);
    req.end(body);
  });
}

(async () => {
  const result = { token: null, source: 'node', error: null, request: null };
  try {
    const sandbox = buildSandbox({ origin: 'https://www.douyin.com', path: '/' });
    // webmssdk checks `Request instanceof Object` at module init (see bundle
    // 0x2aa7e4 / 0x2b58b8); Node 22 has these globals but vm contexts do not
    // inherit them, so copy them in explicitly.
    for (const k of ['Request', 'Headers', 'Response', 'AbortController', 'Blob', 'FormData']) {
      if (typeof globalThis[k] !== 'undefined' && sandbox[k] === undefined) sandbox[k] = globalThis[k];
    }
    if (seed) {
      sandbox.localStorage.setItem('xmst', seed);
      sandbox.localStorage.setItem('xmstr', JSON.stringify({ sTm: 0, acc: 0 }));
    }
    // Capture what the SDK tries to send.  The real request is replayed by Node
    // so we can read the x-ms-token response header (the SDK itself would only
    // write it to localStorage in a browser).
    const captured = [];
    function CaptureXHR() {
      this.readyState = 0; this.status = 0; this.responseText = ''; this.response = '';
      this.responseType = ''; this.withCredentials = false; this._headers = {};
      this.open = (m, u) => { this._method = m; this._url = u; this.readyState = 1; };
      this.setRequestHeader = (k, v) => { this._headers[k] = v; };
      this.send = (b) => {
        this._body = b;
        captured.push({ method: this._method, url: this._url, body: b, headers: this._headers });
        this.readyState = 4; this.status = 200;
        if (typeof this.onreadystatechange === 'function') this.onreadystatechange();
        if (typeof this.onload === 'function') this.onload();
      };
      this.getResponseHeader = () => null;
      this.getAllResponseHeaders = () => '';
      this.addEventListener = () => {};
      this.removeEventListener = () => {};
      this.abort = () => {};
    }
    sandbox.XMLHttpRequest = CaptureXHR;
    sandbox.fetch = (input, init) => {
      const url = (input && typeof input === 'object') ? input.url : String(input || '');
      captured.push({ method: (init && init.method) || 'GET', url: url,
                      body: (init && init.body) || '', headers: (init && init.headers) || {} });
      return Promise.resolve({ ok: true, status: 200, text: () => Promise.resolve('{}'),
        json: () => Promise.resolve({}), headers: { get: () => null } });
    };
    sandbox.navigator.sendBeacon = (url, data) => {
      captured.push({ method: 'BEACON', url: String(url), body: data, headers: {} });
      return true;
    };

    const ctx = vm.createContext(sandbox);
    const src = fs.readFileSync(path.join(CAP, 'webmssdk.js'), 'utf8');
    const mod = { exports: {} };
    const fn = vm.runInContext(
      '(function(module, exports, require, window, self, global, globalThis){' + src + '\n})',
      ctx, { filename: 'webmssdk.js' });
    fn(mod, mod.exports, require, sandbox, sandbox, sandbox, sandbox);
    const A = sandbox.byted_acrawler || mod.exports;
    result.acrawler = !!(A && typeof A === 'object');
    // The SDK exposes report(0/1) for the UI-behaviour reporter; token fetch is
    // also kicked off by module init.  Try both and give timers time to fire.
    try { if (A && typeof A.init === 'function') A.init({ aid: '6383', webid: '7630150606146504226' }); } catch (e) {}
    try { if (A && typeof A.report === 'function') A.report(0); } catch (e) {}
    await new Promise((r) => setTimeout(r, 4000));

    const hits = captured.filter((x) => /\/web\/(common|report)/.test(String(x.url || '')));
    result.captured = captured.map((x) => ({ method: x.method, url: String(x.url || '').slice(0, 160),
                                             bodyLen: String(x.body || '').length }));
    if (!hits.length) {
      result.error = 'webmssdk 在 Node 沙箱内未发出 /web/common 或 /web/report 请求 (' +
        captured.length + ' 个其他请求)';
      out(result); return;
    }
    const hit = hits[0];
    result.request = { url: String(hit.url), bodyLen: String(hit.body || '').length };
    const resp = await httpPost(String(hit.url), String(hit.body || ''), hit.headers || {});
    const tok = resp.headers['x-ms-token'] || '';
    result.status = resp.status;
    result.response_body = String(resp.body || '').slice(0, 120);
    if (tok) {
      result.token = tok;
      result.source = 'node';
    } else {
      result.error = 'Node 请求 HTTP ' + resp.status + ' 但响应无 x-ms-token';
    }
    out(result);
  } catch (e) {
    result.error = (e && e.stack ? e.stack : String(e)).slice(0, 800);
    out(result);
  }
})();
