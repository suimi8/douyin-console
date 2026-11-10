/* 抖音 mssdk / acrawler Node harness
 * 目的：在 Node 中运行原版 webmssdk.es5.js，取得精确的签名实现。
 * 无浏览器、无 CDP；仅本地执行 SDK 字节码。
 */
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const crypto = require('crypto');

const SDK_DIR = path.join(__dirname, '..', 'out', 'sdksrc');
const SDK_FILE = process.env.SDK_FILE || '1_0_0_53_webmssdk.es5.js';
const UA = process.env.UA ||
  'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/138.0.0.0 Safari/537.36';

const ORIGIN = 'https://www.douyin.com';
const HREF = ORIGIN + '/';

// ---------- 最小 DOM / 浏览器 stub ----------
function makeStorage() {
  const m = new Map();
  return {
    getItem: k => (m.has(k) ? m.get(k) : null),
    setItem: (k, v) => { m.set(k, String(v)); },
    removeItem: k => { m.delete(k); },
    clear: () => m.clear(),
    key: i => Array.from(m.keys())[i] ?? null,
    get length() { return m.size; },
  };
}

function fakeEl(tag) {
  const el = {
    tagName: String(tag).toUpperCase(), nodeName: String(tag).toUpperCase(),
    style: {}, children: [], childNodes: [], attributes: {},
    dataset: {}, innerHTML: '', innerText: '', textContent: '', className: '',
    id: '', clientWidth: 1920, clientHeight: 1080, offsetWidth: 1920, offsetHeight: 1080,
    parentNode: null, ownerDocument: null,
    appendChild(c) { this.children.push(c); this.childNodes.push(c); if (c && typeof c === 'object') c.parentNode = this; return c; },
    removeChild(c) { return c; },
    insertBefore(c) { this.children.push(c); if (c && typeof c === 'object') c.parentNode = this; return c; },
    setAttribute(k, v) { this.attributes[k] = v; },
    getAttribute(k) { return this.attributes[k] ?? null; },
    removeAttribute(k) { delete this.attributes[k]; },
    addEventListener() {}, removeEventListener() {}, dispatchEvent() { return true; },
    querySelector() { return null; }, querySelectorAll() { return []; },
    getElementsByTagName() { return []; },
    getBoundingClientRect() { return { x: 0, y: 0, width: 1920, height: 1080, top: 0, left: 0, right: 1920, bottom: 1080 }; },
    getContext() { return null; },
    cloneNode() { return fakeEl(tag); },
    toDataURL() { return 'data:image/png;base64,'; },
    focus() {}, blur() {}, click() {},
    get firstChild() { return this.children[0] || null; },
    get lastChild() { return this.children[this.children.length - 1] || null; },
    get nextSibling() { return null; },
  };
  return el;
}

const cookieJar = {};
const head = fakeEl('head');
const bodyEl = fakeEl('body');
const htmlEl = fakeEl('html');
htmlEl.appendChild(head); htmlEl.appendChild(bodyEl);
const doc = {
  cookie: '',
  referrer: '',
  title: '抖音',
  readyState: 'complete',
  documentElement: htmlEl,
  head: head,
  body: bodyEl,
  createElement: fakeEl,
  createTextNode: t => ({ nodeType: 3, textContent: t }),
  createDocumentFragment: () => fakeEl('fragment'),
  createEvent: () => ({ initEvent() {} }),
  getElementById: () => null,
  getElementsByTagName: (t) => {
    const s = String(t).toLowerCase();
    if (s === 'head') return [head];
    if (s === 'body') return [bodyEl];
    if (s === 'html') return [htmlEl];
    if (s === 'script') return [];
    return [];
  },
  getElementsByClassName: () => [],
  querySelector: (sel) => {
    const s = String(sel).toLowerCase();
    if (s === 'head') return head;
    if (s === 'body') return bodyEl;
    if (s === 'html' || s === ':root') return htmlEl;
    return null;
  },
  querySelectorAll: () => [],
  addEventListener() {}, removeEventListener() {}, dispatchEvent() { return true; },
  location: null,
  cookieEnabled: true,
  characterSet: 'UTF-8',
  charset: 'UTF-8',
  compatMode: 'CSS1Compat',
  hidden: false,
  visibilityState: 'visible',
  hasFocus: () => true,
  write() {}, writeln() {}, open() {}, close() {},
};

const win = {
  document: doc,
  location: {
    href: HREF, protocol: 'https:', host: 'www.douyin.com', hostname: 'www.douyin.com',
    port: '', pathname: '/', search: '', hash: '', origin: ORIGIN,
    toString() { return HREF; },
    replace() {}, assign() {}, reload() {},
  },
  navigator: {
    userAgent: UA,
    appVersion: '5.0 (Windows)',
    appName: 'Netscape',
    appCodeName: 'Mozilla',
    platform: 'Win32',
    product: 'Gecko',
    productSub: '20030107',
    vendor: 'Google Inc.',
    vendorSub: '',
    language: 'zh-CN',
    languages: ['zh-CN', 'zh', 'en'],
    hardwareConcurrency: 20,
    deviceMemory: 8,
    maxTouchPoints: 0,
    cookieEnabled: true,
    onLine: true,
    doNotTrack: null,
    plugins: { length: 0 },
    mimeTypes: { length: 0 },
    javaEnabled: () => false,
    sendBeacon: () => true,
    userAgentData: {
      brands: [{ brand: 'Chromium', version: '138' }, { brand: 'Not.A/Brand', version: '99' }],
      mobile: false, platform: 'Windows',
      getHighEntropyValues: () => Promise.resolve({ platform: 'Windows', platformVersion: '10.0.0', architecture: 'x86', bitness: '64', model: '', uaFullVersion: '138.0.0.0' }),
    },
    connection: { effectiveType: '4g', rtt: 50, downlink: 10, saveData: false },
  },
  screen: {
    width: 1920, height: 1080, availWidth: 1920, availHeight: 1040,
    availLeft: 0, availTop: 0, colorDepth: 24, pixelDepth: 24,
    orientation: { angle: 0, type: 'landscape-primary' },
  },
  screenLeft: 0, screenTop: 0, screenX: 0, screenY: 0,
  innerWidth: 1920, innerHeight: 960, outerWidth: 1920, outerHeight: 1040,
  devicePixelRatio: 1,
  localStorage: makeStorage(),
  sessionStorage: makeStorage(),
  indexedDB: undefined,
  performance: {
    now: () => Date.now() % 100000,
    timeOrigin: Date.now() - 3600000,
    timing: { navigationStart: Date.now() - 3600000, loadEventEnd: Date.now() },
    getEntriesByType: () => [],
    getEntriesByName: () => [],
    mark: () => {}, measure: () => {},
  },
  crypto: {
    subtle: {
      digest: (algo, data) => {
        const alg = String(algo).replace('-', '').toLowerCase();
        const h = crypto.createHash(alg === 'sha1' ? 'sha1' : alg === 'sha384' ? 'sha384' : 'sha256');
        h.update(Buffer.from(data));
        return Promise.resolve(h.digest().buffer);
      },
    },
    getRandomValues: (a) => { crypto.randomFillSync(a); return a; },
  },
  console: console,
  setTimeout: setTimeout, clearTimeout: clearTimeout,
  setInterval: setInterval, clearInterval: clearInterval,
  requestAnimationFrame: (cb) => setTimeout(() => cb(Date.now()), 16),
  cancelAnimationFrame: clearTimeout,
  addEventListener() {}, removeEventListener() {}, dispatchEvent() { return true; },
  postMessage() {}, matchMedia: () => ({ matches: false, addListener() {}, removeListener() {}, addEventListener() {}, removeEventListener() {} }),
  getComputedStyle: () => ({ getPropertyValue: () => '' }),
  history: { length: 1, state: null, pushState() {}, replaceState() {}, back() {}, forward() {}, go() {} },
  Image: function () { return fakeEl('img'); },
  XMLHttpRequest: function () {
    return { open() {}, send() {}, setRequestHeader() {}, addEventListener() {}, abort() {},
             readyState: 0, status: 0, responseText: '', response: '' };
  },
  fetch: () => Promise.resolve({ ok: true, status: 200, text: () => Promise.resolve(''), json: () => Promise.resolve({}) }),
  alert() {}, confirm: () => true, prompt: () => '', open: () => null, close() {},
  btoa: s => Buffer.from(s, 'binary').toString('base64'),
  atob: s => Buffer.from(s, 'base64').toString('binary'),
  TextEncoder, TextDecoder,
  WebSocket: function () { return { send() {}, close() {}, addEventListener() {} }; },
  Worker: function () { return { postMessage() {}, terminate() {}, addEventListener() {} }; },
  Blob: typeof Blob !== 'undefined' ? Blob : function () {},
  URL, URLSearchParams,
  Symbol, Promise, Math, Date, JSON, String, Number, Boolean, Array, Object, Error, RegExp, Map, Set, WeakMap, WeakSet,
  Function, eval, parseInt, parseFloat, isNaN, isFinite, encodeURIComponent, decodeURIComponent,
  encodeURI, decodeURI, Intl, Proxy, Reflect, ArrayBuffer, Uint8Array, Int8Array, Uint16Array,
  Int16Array, Uint32Array, Int32Array, Float32Array, Float64Array, DataView, BigInt,
};
win.window = win;
win.self = win;
win.globalThis = win;
win.top = win;
win.parent = win;
win.frames = win;
doc.location = win.location;
doc.defaultView = win;

const sandbox = win;
const ctx = vm.createContext(sandbox);

// ---------- 加载 SDK ----------
const code = fs.readFileSync(path.join(SDK_DIR, SDK_FILE), 'utf8');
let loadErr = null;
try {
  vm.runInContext(code, ctx, { filename: SDK_FILE, timeout: 60000 });
} catch (e) {
  loadErr = e;
}

function pickSDK() {
  if (sandbox.window && sandbox.window.byted_acrawler) return sandbox.window.byted_acrawler;
  if (sandbox.byted_acrawler) return sandbox.byted_acrawler;
  return null;
}

function api() {
  const sdk = pickSDK();
  return {
    loaded: !!sdk,
    keys: sdk ? Object.keys(sdk) : [],
    hasFrontierSign: !!(sdk && typeof sdk.frontierSign === 'function'),
    err: loadErr ? String(loadErr.message || loadErr) : null,
  };
}

// ---------- 命令行接口 ----------
if (require.main === module) {
  const info = api();
  console.error('[harness] SDK=%s', SDK_FILE);
  console.error('[harness] loaded=%s frontierSign=%s', info.loaded, info.hasFrontierSign);
  console.error('[harness] keys=%s', JSON.stringify(info.keys));
  if (info.err) console.error('[harness] loadError=%s', info.err);

  const arg = process.argv[2] || 'info';
  if (arg === 'info') { console.log(JSON.stringify(info, null, 1)); process.exit(0); }

  if (arg === 'sign') {
    // sign <queryString>   -> 输出 {X-Bogus, X-MS-STUB}
    const qs = process.argv[3] || '';
    const sdk = pickSDK();
    if (!sdk) { console.error('SDK not loaded'); process.exit(2); }
    const md5 = crypto.createHash('md5').update(qs).digest('hex');
    try {
      const r = sdk.frontierSign({ 'X-MS-STUB': md5 });
      console.log(JSON.stringify(r, null, 1));
    } catch (e) {
      console.error('sign failed: %s', e && e.stack || e);
      process.exit(3);
    }
  }

  if (arg === 'init') {
    const sdk = pickSDK();
    if (!sdk) { console.error('SDK not loaded'); process.exit(2); }
    const aid = process.argv[3] || '6383';
    const paths = (process.argv[4] || '/aweme/v1/web/').split(',');
    try {
      if (typeof sdk.init === 'function') {
        sdk.init({ aid, isSDK: true, boe: false, boeHost: '', enablePathList: paths, urlRewriteRules: [] });
        console.log('init ok');
      } else {
        console.log('no init fn; keys=%s', JSON.stringify(Object.keys(sdk)));
      }
    } catch (e) { console.error('init failed: %s', e && e.stack || e); }
  }
}

module.exports = { makeCtx: () => ctx, api, pickSDK, sandbox };