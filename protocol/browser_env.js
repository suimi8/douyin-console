'use strict';
// Shared minimal browser environment for running ByteDance security SDKs in Node vm.
//
// 沙箱契约（v1.0.1.19 / v1.0.1.20 实测均满足）：
// - 必须提供 localStorage/sessionStorage（内存 Map 实现，含 _map 句柄），
//   否则 SDK 在 localStorage[e] = n 处抛 "Cannot set properties of null"。
// - 每个签名器实例务必使用独立的 sandbox（vm 上下文不共享），实测多签名器
//   混用同一上下文时 a_bogus 会互相污染（长度分布 192 -> 194-210）。
// - 注意 a_bogus 是 base64(混合表)，URL 里 %2F 一类转义会被 decodeURIComponent
//   还原成 '/'，统计 token 长度必须先 decode，否则会把 192 量成 194-210。
const crypto = require('crypto');

const UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/136.0.7103.59 Safari/537.36';

function storage() {
  const m = new Map();
  return {
    getItem: k => (m.has(String(k)) ? m.get(String(k)) : null),
    setItem: (k, v) => m.set(String(k), String(v)),
    removeItem: k => m.delete(String(k)),
    clear: () => m.clear(),
    key: i => [...m.keys()][i] ?? null,
    get length() { return m.size; },
    _map: m,
  };
}

function el(tag) {
  const e = {
    tagName: String(tag).toUpperCase(), nodeName: String(tag).toUpperCase(), nodeType: 1,
    style: {}, children: [], childNodes: [], attributes: {}, dataset: {},
    innerHTML: '', innerText: '', textContent: '', className: '', id: '', src: '', href: '',
    clientWidth: 1920, clientHeight: 1080, offsetWidth: 1920, offsetHeight: 1080,
    scrollWidth: 1920, scrollHeight: 1080, scrollLeft: 0, scrollTop: 0,
    parentNode: null, ownerDocument: null,
    appendChild(c) { this.children.push(c); this.childNodes.push(c); if (c && typeof c === 'object') c.parentNode = this; return c; },
    removeChild(c) { const i = this.children.indexOf(c); if (i >= 0) this.children.splice(i, 1); return c; },
    insertBefore(c) { this.children.unshift(c); if (c && typeof c === 'object') c.parentNode = this; return c; },
    replaceChild(c) { this.children = [c]; return c; },
    setAttribute(k, v) { this.attributes[k] = String(v); },
    getAttribute(k) { return Object.prototype.hasOwnProperty.call(this.attributes, k) ? this.attributes[k] : null; },
    hasAttribute(k) { return Object.prototype.hasOwnProperty.call(this.attributes, k); },
    removeAttribute(k) { delete this.attributes[k]; },
    addEventListener() {}, removeEventListener() {}, dispatchEvent() { return true; },
    querySelector() { return null; }, querySelectorAll() { return []; },
    getElementsByTagName() { return []; }, getElementsByClassName() { return []; },
    getBoundingClientRect() { return { x: 0, y: 0, width: 1920, height: 1080, top: 0, left: 0, right: 1920, bottom: 1080 }; },
    getContext() { return null; }, cloneNode() { return el(tag); },
    toDataURL() { return 'data:image/png;base64,'; },
    focus() {}, blur() {}, click() {}, scrollIntoView() {},
    get firstChild() { return this.children[0] || null; },
    get lastChild() { return this.children[this.children.length - 1] || null; },
    get nextSibling() { return null; }, get previousSibling() { return null; },
    get firstElementChild() { return this.children[0] || null; },
    get offsetParent() { return null; },
    get clientTop() { return 0; }, get clientLeft() { return 0; },
  };
  return e;
}

function buildSandbox(opts) {
  opts = opts || {};
  const ua = opts.userAgent || UA;
  const origin = opts.origin || 'https://www.douyin.com';
  const path = opts.path || '/';
  const href = origin + path + (opts.search || '');
  const head = el('head'), body = el('body'), html = el('html');
  html.appendChild(head); html.appendChild(body);

  const doc = {
    cookie: opts.cookie || '', referrer: opts.referer || '', title: '抖音', readyState: 'complete',
    documentElement: html, head, body, defaultView: null,
    createElement: el, createTextNode: t => ({ nodeType: 3, textContent: String(t) }),
    createDocumentFragment: () => el('fragment'), createEvent: () => ({ initEvent() {}, initCustomEvent() {} }),
    createElementNS: (ns, t) => el(t),
    getElementById: () => null,
    getElementsByTagName: t => { const s = String(t).toLowerCase(); return s === 'head' ? [head] : s === 'body' ? [body] : s === 'html' ? [html] : []; },
    getElementsByClassName: () => [],
    querySelector: sel => { const s = String(sel).toLowerCase(); return s === 'head' ? head : s === 'body' ? body : (s === 'html' || s === ':root') ? html : null; },
    querySelectorAll: () => [],
    addEventListener() {}, removeEventListener() {}, dispatchEvent() { return true; },
    location: null, cookieEnabled: true, characterSet: 'UTF-8', charset: 'UTF-8',
    compatMode: 'CSS1Compat', hidden: false, visibilityState: 'visible',
    hasFocus: () => true, write() {}, writeln() {}, open() {}, close() {},
    currentScript: null,
  };
  const loc = {
    href, protocol: 'https:', host: 'www.douyin.com', hostname: 'www.douyin.com', port: '',
    pathname: path, search: opts.search || '', hash: '', origin,
    toString() { return href; }, replace() {}, assign() {}, reload() {},
  };
  doc.location = loc;

  class XHR {
    constructor() { this.readyState = 0; this.status = 0; this.responseText = ''; this.response = ''; this.responseType = ''; this.withCredentials = false; this._headers = {}; }
    open(m, u, a) { this._method = m; this._url = u; this._async = a; this.readyState = 1; }
    setRequestHeader(k, v) { this._headers[k] = v; }
    send(b) { this._body = b; this.readyState = 4; this.status = 200; if (typeof this.onreadystatechange === 'function') this.onreadystatechange(); if (typeof this.onload === 'function') this.onload(); }
    abort() {} getAllResponseHeaders() { return ''; } addEventListener() {} removeEventListener() {}
  }

  const w = {
    document: doc, location: loc,
    navigator: {
      userAgent: ua, appVersion: '5.0 (Windows)', appName: 'Netscape', appCodeName: 'Mozilla',
      platform: 'Win32', product: 'Gecko', productSub: '20030101', vendor: 'Google Inc.', vendorSub: '',
      language: 'zh-CN', languages: ['zh-CN', 'zh', 'en'], hardwareConcurrency: 20, deviceMemory: 8,
      maxTouchPoints: 0, cookieEnabled: true, onLine: true, doNotTrack: null,
      plugins: { length: 0 }, mimeTypes: { length: 0 }, javaEnabled: () => false, sendBeacon: () => true,
      userAgentData: {
        brands: [{ brand: 'Chromium', version: '136' }, { brand: 'Not.A/Brand', version: '24' }, { brand: 'Google Chrome', version: '136' }],
        mobile: false, platform: 'Windows',
        getHighEntropyValues: () => Promise.resolve({ platform: 'Windows', platformVersion: '10.0.0', architecture: 'x86', bitness: '64', model: '', uaFullVersion: '136.0.7103.59' }),
      },
      connection: { effectiveType: '4g', rtt: 50, downlink: 10, saveData: false },
    },
    screen: { width: 1920, height: 1080, availWidth: 1920, availHeight: 1040, availLeft: 0, availTop: 0, colorDepth: 24, pixelDepth: 24, orientation: { angle: 0, type: 'landscape-primary' } },
    screenLeft: 0, screenTop: 0, screenX: 0, screenY: 0,
    innerWidth: 1920, innerHeight: 960, outerWidth: 1920, outerHeight: 1040,
    devicePixelRatio: 1, scrollX: 0, scrollY: 0, pageXOffset: 0, pageYOffset: 0,
    localStorage: storage(), sessionStorage: storage(),
    performance: { now: () => Date.now() % 100000, timeOrigin: Date.now() - 3600000, timing: { navigationStart: Date.now() - 3600000, loadEventEnd: Date.now() }, getEntriesByType: () => [], getEntriesByName: () => [], mark() {}, measure() {} },
    crypto: {
      subtle: {
        digest: (a, d) => {
          const alg = String(a).replace('-', '').toLowerCase();
          const h = crypto.createHash(['sha1', 'sha384', 'sha512'].includes(alg) ? alg : 'sha256');
          h.update(Buffer.from(d)); return Promise.resolve(h.digest().buffer);
        },
      },
      getRandomValues: a => { crypto.randomFillSync(a); return a; },
    },
    console: { log() {}, warn() {}, error() {}, info() {}, debug() {}, trace() {} },
    setTimeout, clearTimeout, setInterval, clearInterval, queueMicrotask,
    requestAnimationFrame: cb => setTimeout(() => cb(Date.now()), 16), cancelAnimationFrame: clearTimeout,
    addEventListener() {}, removeEventListener() {}, dispatchEvent() { return true; },
    postMessage() {}, matchMedia: () => ({ matches: false, addListener() {}, removeListener() {}, addEventListener() {}, removeEventListener() {} }),
    getComputedStyle: () => ({ getPropertyValue: () => '' }),
    history: { length: 1, state: null, pushState() {}, replaceState() {}, back() {}, forward() {}, go() {} },
    Image: function () { return el('img'); },
    XMLHttpRequest: XHR,
    fetch: () => Promise.resolve({ ok: true, status: 200, text: () => Promise.resolve(''), json: () => Promise.resolve({}) }),
    alert() {}, confirm: () => true, prompt: () => '', open: () => null, close() {},
    btoa: s => Buffer.from(String(s), 'binary').toString('base64'),
    atob: s => Buffer.from(String(s), 'base64').toString('binary'),
    TextEncoder, TextDecoder, URL, URLSearchParams,
    WebSocket: function () { return { send() {}, close() {}, addEventListener() {} }; },
    Worker: function () { return { postMessage() {}, terminate() {}, addEventListener() {} }; },
    MutationObserver: function () { return { observe() {}, disconnect() {}, takeRecords() { return []; } }; },
    IntersectionObserver: function () { return { observe() {}, disconnect() {}, unobserve() {} }; },
    Event: function (t) { this.type = t; },
    CustomEvent: function (t, o) { this.type = t; this.detail = o && o.detail; },
    Node: function () {}, Element: function () {}, HTMLElement: function () {},
    DOMParser: function () { return { parseFromString: () => doc }; },
    XMLSerializer: function () { return { serializeToString: () => '' }; },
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

module.exports = { buildSandbox, el, storage, UA };
