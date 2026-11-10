'use strict';
/**
 * 抖音 a_bogus / X-Bogus 签名器
 * ==================================================================
 * 实现来源：lf-c-flwb.bytetos.com/obj/rc-client-security/
 *   - c-webmssdk/1.0.0.53/webmssdk.es5.js   （mssdk SDK 原始字节码）
 *   - web/glue/1.0.0.66/sdk-glue.js
 * 算法（从 SDK 反混淆读出，函数 _0x4145f8 / _0x21db29 / _0x1633f2）：
 *
 *   payload = Uint8Array(N)                 // 版本位|时间戳|envcode|ubcode|md5[0..1]|dec[0..1]|rand
 *   ck      = XOR(payload)                  // 校验字节
 *   buf     = payload ++ ck
 *   r       = random(0..255)                // 随机盐
 *   s       = String.fromCharCode(null, buf)
 *   rc4     = RC4( String.fromCharCode(r), s )      // _0x21db29 = 标准 RC4
 *   out     = char(ver) ++ char(r) ++ rc4
 *   sig     = base64(out)
 *
 * 本模块直接加载原版 SDK 字节码执行，保证与客户端逐字节一致。
 * 无浏览器、无 CDP —— 纯 Node.js 进程内运行。
 */
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const crypto = require('crypto');

const SDK_DIR = path.join(__dirname, '..', 'out', 'sdksrc');
const DEFAULT_SDK = '1_0_0_53_webmssdk.es5.js';
const UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/138.0.0.0 Safari/537.36';
const AID = 6383;

// ---------------------------------------------------------------- 环境 stub
function _storage() {
  const m = new Map();
  return { getItem: k => (m.has(k) ? m.get(k) : null), setItem: (k, v) => m.set(k, String(v)),
    removeItem: k => m.delete(k), clear: () => m.clear(), key: i => [...m.keys()][i] ?? null, get length() { return m.size; } };
}
function _el(tag) {
  const e = { tagName: String(tag).toUpperCase(), nodeName: String(tag).toUpperCase(),
    style: {}, children: [], childNodes: [], attributes: {}, dataset: {},
    innerHTML: '', innerText: '', textContent: '', className: '', id: '',
    clientWidth: 1920, clientHeight: 1080, offsetWidth: 1920, offsetHeight: 1080,
    parentNode: null, appendChild(c) { this.children.push(c); this.childNodes.push(c); if (c && typeof c === 'object') c.parentNode = this; return c; },
    removeChild(c) { return c; }, insertBefore(c) { this.children.push(c); if (c && typeof c === 'object') c.parentNode = this; return c; },
    setAttribute(k, v) { this.attributes[k] = v; }, getAttribute(k) { return this.attributes[k] ?? null; },
    removeAttribute(k) { delete this.attributes[k]; }, addEventListener() {}, removeEventListener() {},
    dispatchEvent() { return true; }, querySelector() { return null; }, querySelectorAll() { return []; },
    getElementsByTagName() { return []; },
    getBoundingClientRect() { return { x: 0, y: 0, width: 1920, height: 1080, top: 0, left: 0, right: 1920, bottom: 1080 }; },
    getContext() { return null; }, cloneNode() { return _el(tag); }, toDataURL() { return 'data:image/png;base64,'; },
    focus() {}, blur() {}, click() {}, get firstChild() { return this.children[0] || null; },
    get lastChild() { return this.children[this.children.length - 1] || null; }, get nextSibling() { return null; } };
  return e;
}

function buildSandbox(opts) {
  opts = opts || {};
  const ua = opts.userAgent || UA;
  const origin = opts.origin || 'https://www.douyin.com';
  const href = origin + (opts.path || '/');

  const head = _el('head'), body = _el('body'), html = _el('html');
  html.appendChild(head); html.appendChild(body);
  const doc = {
    cookie: opts.cookie || '', referrer: opts.referer || '', title: '抖音', readyState: 'complete',
    documentElement: html, head, body,
    createElement: _el, createTextNode: t => ({ nodeType: 3, textContent: t }),
    createDocumentFragment: () => _el('fragment'), createEvent: () => ({ initEvent() {} }),
    getElementById: () => null,
    getElementsByTagName: t => { const s = String(t).toLowerCase();
      return s === 'head' ? [head] : s === 'body' ? [body] : s === 'html' ? [html] : []; },
    getElementsByClassName: () => [],
    querySelector: sel => { const s = String(sel).toLowerCase();
      return s === 'head' ? head : s === 'body' ? body : (s === 'html' || s === ':root') ? html : null; },
    querySelectorAll: () => [], addEventListener() {}, removeEventListener() {}, dispatchEvent() { return true; },
    location: null, cookieEnabled: true, characterSet: 'UTF-8', charset: 'UTF-8',
    compatMode: 'CSS1Compat', hidden: false, visibilityState: 'visible',
    hasFocus: () => true, write() {}, writeln() {}, open() {}, close() {},
  };
  const loc = { href, protocol: 'https:', host: 'www.douyin.com', hostname: 'www.douyin.com', port: '',
    pathname: opts.path || '/', search: opts.search || '', hash: '', origin,
    toString() { return href; }, replace() {}, assign() {}, reload() {} };
  doc.location = loc;

  const w = {
    document: doc, location: loc,
    navigator: {
      userAgent: ua, appVersion: '5.0 (Windows)', appName: 'Netscape', appCodeName: 'Mozilla',
      platform: 'Win32', product: 'Gecko', productSub: '20030101', vendor: 'Google Inc.', vendorSub: '',
      language: 'zh-CN', languages: ['zh-CN', 'zh', 'en'], hardwareConcurrency: 20, deviceMemory: 8,
      maxTouchPoints: 0, cookieEnabled: true, onLine: true, doNotTrack: null,
      plugins: { length: 0 }, mimeTypes: { length: 0 }, javaEnabled: () => false, sendBeacon: () => true,
      userAgentData: { brands: [{ brand: 'Chromium', version: '138' }, { brand: 'Not.A/Brand', version: '99' }],
        mobile: false, platform: 'Windows',
        getHighEntropyValues: () => Promise.resolve({ platform: 'Windows', platformVersion: '10.0.0', architecture: 'x86', bitness: '64', model: '', uaFullVersion: '138.0.0.0' }) },
      connection: { effectiveType: '4g', rtt: 50, downlink: 10, saveData: false },
    },
    screen: { width: opts.screenW || 1920, height: opts.screenH || 1080, availWidth: opts.screenW || 1920,
      availHeight: 1040, availLeft: 0, availTop: 0, colorDepth: 24, pixelDepth: 24,
      orientation: { angle: 0, type: 'landscape-primary' } },
    screenLeft: 0, screenTop: 0, screenX: 0, screenY: 0,
    innerWidth: opts.winW || 1920, innerHeight: 960, outerWidth: opts.winW || 1920, outerHeight: 1040,
    devicePixelRatio: 1,
    localStorage: _storage(), sessionStorage: _storage(),
    performance: { now: () => Date.now() % 100000, timeOrigin: Date.now() - 3600000,
      timing: { navigationStart: Date.now() - 3600000, loadEventEnd: Date.now() },
      getEntriesByType: () => [], getEntriesByName: () => [], mark() {}, measure() {} },
    crypto: {
      subtle: { digest: (a, d) => { const alg = String(a).replace('-', '').toLowerCase();
        const h = crypto.createHash(['sha1', 'sha384', 'sha512'].includes(alg) ? alg : 'sha256');
        h.update(Buffer.from(d)); return Promise.resolve(h.digest().buffer); } },
      getRandomValues: a => { crypto.randomFillSync(a); return a; },
    },
    console: { log() {}, warn() {}, error() {}, info() {}, debug() {} },
    setTimeout, clearTimeout, setInterval, clearInterval,
    requestAnimationFrame: cb => setTimeout(() => cb(Date.now()), 16), cancelAnimationFrame: clearTimeout,
    addEventListener() {}, removeEventListener() {}, dispatchEvent() { return true; },
    postMessage() {},
    matchMedia: () => ({ matches: false, addListener() {}, removeListener() {}, addEventListener() {}, removeEventListener() {} }),
    getComputedStyle: () => ({ getPropertyValue: () => '' }),
    history: { length: 1, state: null, pushState() {}, replaceState() {}, back() {}, forward() {}, go() {} },
    Image: function () { return _el('img'); },
    XMLHttpRequest: function () { return { open() {}, send() {}, setRequestHeader() {}, addEventListener() {}, abort() {}, readyState: 0, status: 0, responseText: '', response: '' }; },
    fetch: () => Promise.resolve({ ok: true, status: 200, text: () => Promise.resolve(''), json: () => Promise.resolve({}) }),
    alert() {}, confirm: () => true, prompt: () => '', open: () => null, close() {},
    btoa: s => Buffer.from(s, 'binary').toString('base64'),
    atob: s => Buffer.from(s, 'base64').toString('binary'),
    TextEncoder, TextDecoder, URL, URLSearchParams,
    WebSocket: function () { return { send() {}, close() {}, addEventListener() {} }; },
    Worker: function () { return { postMessage() {}, terminate() {}, addEventListener() {} }; },
  };
  w.window = w; w.self = w; w.top = w; w.parent = w; w.frames = w;
  w.globalThis = w; doc.defaultView = w;
  for (const k of ['Symbol', 'Promise', 'Math', 'Date', 'JSON', 'String', 'Number', 'Boolean', 'Array',
    'Object', 'Error', 'RegExp', 'Map', 'Set', 'WeakMap', 'WeakSet', 'Function', 'eval', 'parseInt',
    'parseFloat', 'isNaN', 'isFinite', 'encodeURIComponent', 'decodeURIComponent', 'encodeURI',
    'decodeURI', 'Intl', 'Proxy', 'Reflect', 'ArrayBuffer', 'Uint8Array', 'Int8Array', 'Uint16Array',
    'Int16Array', 'Uint32Array', 'Int32Array', 'Float32Array', 'Float64Array', 'DataView', 'BigInt']) {
    if (typeof globalThis[k] !== 'undefined' && w[k] === undefined) w[k] = globalThis[k];
  }
  return w;
}

// ---------------------------------------------------------------- 签名器
class Signer {
  constructor(opts) {
    opts = opts || {};
    this.opts = opts;
    this.sdkFile = opts.sdkFile || DEFAULT_SDK;
    this.sandbox = buildSandbox(opts);
    this.ctx = vm.createContext(this.sandbox);
    const code = fs.readFileSync(path.join(SDK_DIR, this.sdkFile), 'utf8');
    this.loadErr = null;
    try { vm.runInContext(code, this.ctx, { filename: this.sdkFile, timeout: 60000 }); }
    catch (e) { this.loadErr = String(e && e.message || e); }
    this.sdk = (this.sandbox.window && this.sandbox.window.byted_acrawler) || this.sandbox.byted_acrawler || null;
    if (this.sdk && typeof this.sdk.init === 'function') {
      try {
        this.sdk.init({ aid: opts.aid || AID, isSDK: opts.isSDK !== false, boe: false, boeHost: '',
          enablePathList: opts.enablePathList || ['/aweme/v1/web/', '/aweme/v2/web/', '/passport/'],
          urlRewriteRules: [] });
      } catch (e) { this.initErr = String(e && e.message || e); }
    }
    if (this.twid && this.sdk && this.sdk.setTTWid) { try { this.sdk.setTTWid(this.twid); } catch (e) {} }
  }

  setTTWid(v) { this.twid = v; try { this.sdk && this.sdk.setTTWid && this.sdk.setTTWid(v); } catch (e) {} }
  setTTWebid(v) { try { this.sdk && this.sdk.setTTWebid && this.sdk.setTTWebid(v); } catch (e) {} }
  setTTWebidV2(v) { try { this.sdk && this.sdk.setTTWebidV2 && this.sdk.setTTWebidV2(v); } catch (e) {} }
  setConfig(c) { try { this.sdk && this.sdk.setConfig && this.sdk.setConfig(c); } catch (e) {} }

  /** md5(排序无关的原始 param 串)，即 SDK 需要的 X-MS-STUB */
  static msStub(paramString) {
    return crypto.createHash('md5').update(paramString).digest('hex');
  }

  /**
   * 生成签名。
   * @param {object} p
   *   p.query     完整 query string（不含 a_bogus）
   *   p.url       完整 URL（可选，部分接口需要）
   * @returns {{X-Bogus:string, msStub:string, query:string}}
   */
  sign(p) {
    p = p || {};
    const query = p.query || '';
    const stub = Signer.msStub(query);
    if (!this.sdk || typeof this.sdk.frontierSign !== 'function') {
      throw new Error('SDK not loaded: ' + (this.loadErr || 'frontierSign missing'));
    }
    const r = this.sdk.frontierSign({ 'X-MS-STUB': stub }) || {};
    const xbogus = r['X-Bogus'] || '';
    return { 'X-Bogus': xbogus, msStub: stub, query };
  }

  /** 把 a_bogus 追加到 query（客户端同名 query 参数） */
  appendABogus(query, bogus) {
    return query ? query + '&a_bogus=' + bogus : 'a_bogus=' + bogus;
  }
}

module.exports = { Signer, SDK_DIR, DEFAULT_SDK, AID, UA };

if (require.main === module) {
  const s = new Signer({ twid: process.env.TTWID || '' });
  const q = process.argv[2] || 'device_platform=webapp&aid=6383&channel=channel_pc_web&webid=7630150606146504226';
  const sig = s.sign({ query: q });
  console.log(JSON.stringify({
    ok: !!sig['X-Bogus'], len: sig['X-Bogus'].length,
    msStub: sig.msStub, xBogus: sig['X-Bogus'],
  }, null, 1));
  console.error('loadErr=%s initErr=%s', s.loadErr || 'none', s.initErr || 'none');
}