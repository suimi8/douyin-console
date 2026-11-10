'use strict';
/**
 * 给 secsdk_signer.js 用的真实网络层。
 *
 * 为什么需要: SecureSDK 的签名是**挑战应答** —— generateCertHeader 产出
 * bd-ticket-guard-client-data, 必须把它发出去让服务端校验, 响应头再回填
 * (processResponseConfig)。harness 里如果 XHR/fetch 是空壳, 往返出不去。
 *
 * 这里用 Node 内置 https 实现 fetch / XMLHttpRequest / Headers / Response,
 * 保持与浏览器一致的语义 (含 getAllResponseHeaders / set-cookie 多值)。
 * 额外暴露一张**请求记录表**, 便于分析 SDK 到底发了什么出去。
 */
'use strict';

const https = require('https');
const http = require('http');
const zlib = require('zlib');
const { URL } = require('url');

/** 记录所有流经的请求/响应, 供分析用。 */
const traffic = [];
let recordTraffic = false;
function setRecord(v) { recordTraffic = !!v; }
function takeTraffic() { const t = traffic.slice(); traffic.length = 0; return t; }
function peekTraffic() { return traffic.slice(); }

function decodeBody(buf, enc) {
  const e = String(enc || '').toLowerCase();
  try {
    if (e.includes('br')) return zlib.brotliDecompressSync(buf);
    if (e.includes('gzip')) return zlib.gunzipSync(buf);
    if (e.includes('deflate')) return zlib.inflateSync(buf);
  } catch (_) { /* 原样返回 */ }
  return buf;
}

/** 底层请求: 返回 {status, headers, body(Buffer), url} */
function rawRequest(method, urlStr, headers, body, timeoutMs) {
  return new Promise((resolve, reject) => {
    let u;
    try { u = new URL(urlStr); } catch (e) { return reject(e); }
    const mod = u.protocol === 'http:' ? http : https;
    const h = {};
    for (const [k, v] of Object.entries(headers || {})) {
      if (v === undefined || v === null) continue;
      h[k] = Array.isArray(v) ? v : String(v);
    }
    const payload = body === undefined || body === null ? null
      : (Buffer.isBuffer(body) ? body
        : (typeof body === 'string' ? Buffer.from(body, 'utf8')
          : Buffer.from(JSON.stringify(body), 'utf8')));
    if (payload) h['content-length'] = String(payload.length);

    const req = mod.request({
      protocol: u.protocol,
      hostname: u.hostname,
      port: u.port || (u.protocol === 'http:' ? 80 : 443),
      path: u.pathname + u.search,
      method: method || 'GET',
      headers: h,
      rejectUnauthorized: false,
      servername: u.hostname,
    }, (res) => {
      const chunks = [];
      res.on('data', c => chunks.push(c));
      res.on('end', () => {
        const raw = Buffer.concat(chunks);
        const bodyBuf = decodeBody(raw, res.headers['content-encoding']);
        resolve({
          status: res.statusCode,
          headers: res.headers,
          body: bodyBuf,
          url: urlStr,
        });
      });
    });
    req.on('error', reject);
    req.setTimeout(timeoutMs || 30000, () => { req.destroy(new Error('timeout')); });
    if (payload) req.write(payload);
    req.end();
  });
}

// ---------------------------------------------------------------- Headers
class H {
  constructor(init) {
    this._m = new Map();
    if (init instanceof H) {
      init.forEach((v, k) => this.append(k, v));
    } else if (init && typeof init === 'object') {
      for (const [k, v] of Object.entries(init)) this.append(k, v);
    }
  }
  append(k, v) {
    const lk = String(k).toLowerCase();
    const cur = this._m.get(lk);
    if (cur === undefined) this._m.set(lk, [String(v)]);
    else cur.push(String(v));
  }
  set(k, v) { this._m.set(String(k).toLowerCase(), [String(v)]); }
  get(k) {
    const v = this._m.get(String(k).toLowerCase());
    return v === undefined ? null : v.join(', ');
  }
  getSetCookie() { return this._m.get('set-cookie') || []; }
  has(k) { return this._m.has(String(k).toLowerCase()); }
  delete(k) { this._m.delete(String(k).toLowerCase()); }
  forEach(fn, thisArg) {
    for (const [k, arr] of this._m) {
      if (k === 'set-cookie') arr.forEach(v => fn.call(thisArg, v, k, this));
      else fn.call(thisArg, arr.join(', '), k, this);
    }
  }
  keys() { const a = []; this.forEach((v, k) => a.push(k)); return a[Symbol.iterator](); }
  entries() { const a = []; this.forEach((v, k) => a.push([k, v])); return a[Symbol.iterator](); }
  [Symbol.iterator]() { return this.entries(); }
  toObject() {
    const o = {};
    for (const [k, arr] of this._m) o[k] = k === 'set-cookie' ? arr.slice() : arr.join(', ');
    return o;
  }
}

// ---------------------------------------------------------------- Response
class R {
  constructor(body, opts) {
    opts = opts || {};
    this._body = Buffer.isBuffer(body) ? body : Buffer.from(body || '');
    this.status = opts.status || 200;
    this.statusText = opts.statusText || '';
    this.ok = this.status >= 200 && this.status < 300;
    this.headers = opts.headers instanceof H ? opts.headers : new H(opts.headers);
    this.url = opts.url || '';
    this.redirected = false;
    this.bodyUsed = false;
  }
  async text() { return this._body.toString('utf8'); }
  async json() { return JSON.parse(await this.text()); }
  async arrayBuffer() { return this._body.buffer.slice(this._body.byteOffset, this._body.byteOffset + this._body.byteLength); }
  async blob() { return this._body; }
  clone() { return new R(this._body, { status: this.status, headers: this.headers.toObject(), url: this.url }); }
}

// ---------------------------------------------------------------- fetch
async function fetchImpl(input, init) {
  init = init || {};
  let url, method = 'GET', headers = {};
  if (typeof input === 'string' || input instanceof URL) {
    url = String(input);
  } else if (input && typeof input === 'object') {
    url = input.url || String(input);
    method = input.method || 'GET';
    if (input.headers) {
      const hh = input.headers instanceof H ? input.headers.toObject() : input.headers;
      headers = { ...hh };
    }
  }
  if (init.method) method = init.method;
  if (init.headers) {
    const hh = init.headers instanceof H ? init.headers.toObject() : init.headers;
    headers = { ...headers, ...hh };
  }
  let body = init.body;
  if (body && typeof body === 'object' && !Buffer.isBuffer(body) && !(body instanceof Uint8Array)) {
    body = JSON.stringify(body);
    if (!Object.keys(headers).some(k => k.toLowerCase() === 'content-type')) {
      headers['Content-Type'] = 'application/json';
    }
  }
  if (recordTraffic) {
    traffic.push({ kind: 'request', method, url,
      headers: JSON.parse(JSON.stringify(headers)),
      body: body ? Buffer.from(body).toString('utf8').slice(0, 4000) : null });
  }
  const res = await rawRequest(method, url, headers, body, init.timeout);
  if (recordTraffic) {
    traffic.push({ kind: 'response', url: res.url, status: res.status,
      headers: res.headers, bodyLen: res.body.length });
  }
  return new R(res.body, { status: res.status, headers: res.headers, url: res.url });
}

// ---------------------------------------------------------------- XMLHttpRequest
class XHR {
  constructor() {
    this.readyState = 0;
    this.status = 0;
    this.statusText = '';
    this.responseText = '';
    this.response = '';
    this.responseType = '';
    this._headers = new H();
    this._respHeaders = new H();
    this._listeners = {};
    this._on = {};
    this.timeout = 0;
    this.withCredentials = false;
  }
  open(method, url) {
    this._method = method;
    this._url = url;
    this.readyState = 1;
  }
  setRequestHeader(k, v) { this._headers.append(k, v); }
  getAllResponseHeaders() {
    const o = this._respHeaders.toObject();
    const lines = [];
    for (const [k, v] of Object.entries(o)) {
      if (Array.isArray(v)) v.forEach(x => lines.push(`${k}: ${x}`));
      else lines.push(`${k}: ${v}`);
    }
    return lines.join('\r\n');
  }
  getResponseHeader(k) { return this._respHeaders.get(k); }
  abort() { this.readyState = 0; }
  addEventListener(t, f) { (this._listeners[t] = this._listeners[t] || []).push(f); }
  removeEventListener(t, f) {
    const a = this._listeners[t] || [];
    const i = a.indexOf(f);
    if (i >= 0) a.splice(i, 1);
  }
  _emit(t, ev) {
    for (const f of (this._listeners[t] || [])) {
      try { f.call(this, ev); } catch (_) { /* 忽略监听器异常 */ }
    }
    const h = this._on[t];
    if (typeof h === 'function') h.call(this, ev);
  }
  send(body) {
    if (recordTraffic) {
      traffic.push({ kind: 'xhr', method: this._method, url: this._url,
        headers: this._headers.toObject(),
        body: body ? Buffer.from(body).toString('utf8').slice(0, 4000) : null });
    }
    rawRequest(this._method, this._url, this._headers.toObject(), body,
      this.timeout || 30000)
      .then(res => {
        if (recordTraffic) {
          traffic.push({ kind: 'xhr-response', url: res.url, status: res.status,
            headers: res.headers, bodyLen: res.body.length });
        }
        this.status = res.status;
        this.statusText = String(res.status);
        this._respHeaders = res.headers instanceof H ? res.headers : new H(res.headers);
        this.responseText = res.body.toString('utf8');
        this.response = this.responseType === 'json'
          ? (() => { try { return JSON.parse(this.responseText); } catch (_) { return null; } })()
          : (this.responseType === 'arraybuffer' ? res.body : this.responseText);
        this.readyState = 4;
        this._emit('readystatechange', { type: 'readystatechange' });
        this._emit('load', { type: 'load' });
        this._emit('loadend', { type: 'loadend' });
      })
      .catch(err => {
        this.status = 0;
        this.readyState = 4;
        this.error = err;
        this._emit('error', { type: 'error', error: err });
        this._emit('loadend', { type: 'loadend' });
      });
  }
}

// ---------------------------------------------------------------- 安装
function install(win, opts) {
  opts = opts || {};
  win.XMLHttpRequest = XHR;
  win.fetch = fetchImpl;
  win.Headers = H;
  win.Response = R;
  win.Request = class Req {
    constructor(input, init) {
      this.url = typeof input === 'string' ? input : (input && input.url) || '';
      init = init || {};
      this.method = init.method || (input && input.method) || 'GET';
      this.headers = new H(init.headers || (input && input.headers) || {});
    }
  };
  if (!win.URL) win.URL = URL;
  if (opts.Credential) win.__credential = opts.Credential;
  return win;
}

module.exports = {
  install, fetchImpl, XHR, Headers: H, Response: R, rawRequest,
  setRecord, takeTraffic, peekTraffic,
};
