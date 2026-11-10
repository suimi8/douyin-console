'use strict';
/**
 * 抖音 IM 安全签名器 (SecureSDK / dTrait)
 * ==================================================================
 * 用途: 为 POST /v1/message/send 生成信封里 field 15/17/19 那三个
 *      LZ4 压缩的 access 载荷 —— 没有它, 服务端一律回
 *      status=1 'invalid access param' (与 body 内容无关, 见 IM_FINDINGS 附录 A)。
 *
 * 来源: lf-douyin-pc-web.douyinstatic.com 的懒加载 chunk
 *      async/90775.0c663da7.js  (自包含, 内含模块 753437)
 *      由 _work/download_chunks.py 下载到 _work/im_capture/。
 *
 * 导出接口 (模块 753437):
 *      SecureSDK                            SDK 主类
 *      createSecureInstance                 建实例
 *      generateCertHeader                   生成证书头
 *      generateCertHeaderWithAutoKey        自动密钥版本
 *      loadOnlineSecureSDK                  载入在线 SDK
 *
 * 与 protocol/bogus_signer.js 同思路: 不起浏览器, 在 Node vm 里跑官方字节码。
 * 浏览器环境 stub 借�� bogus_signer.js 的做法 (window/document/localStorage/元素)。
 *
 * 常驻服务模式与 bogus_bridge.js 一致: stdin 一行 JSON -> stdout 一行 JSON。
 */
'use strict';

const fs = require('fs');
const path = require('path');
const vm = require('vm');

const CHUNK_DIR = path.join(__dirname, '..', '_work', 'im_capture');
const CHUNK_90775 = path.join(CHUNK_DIR, 'chunk_90775.js');
const CHUNK_73963 = path.join(CHUNK_DIR, 'chunk_73963.js');
const MODULE_ID = '753437';          // 导出 SecureSDK 的模块号

// ---------------------------------------------------------------- 环境 stub
function _storage() {
  const m = new Map();
  return {
    getItem: k => (m.has(k) ? m.get(k) : null),
    setItem: (k, v) => m.set(k, String(v)),
    removeItem: k => m.delete(k),
    clear: () => m.clear(),
    key: i => [...m.keys()][i] ?? null,
    get length() { return m.size; },
  };
}

function _el(tag) {
  const e = {
    tagName: String(tag).toUpperCase(),
    nodeName: String(tag).toUpperCase(),
    style: {}, children: [], childNodes: [], attributes: {}, dataset: {},
    innerHTML: '', innerText: '', textContent: '', className: '', id: '',
    clientWidth: 1920, clientHeight: 1080, offsetWidth: 1920, offsetHeight: 1080,
    parentNode: null,
    appendChild(c) { this.children.push(c); this.childNodes.push(c); if (c && typeof c === 'object') c.parentNode = this; return c; },
    removeChild(c) { return c; },
    insertBefore(c) { this.children.push(c); this.childNodes.push(c); if (c && typeof c === 'object') c.parentNode = this; return c; },
    setAttribute(k, v) { this.attributes[k] = v; },
    getAttribute(k) { return this.attributes[k] ?? null; },
    removeAttribute(k) { delete this.attributes[k]; },
    addEventListener() {}, removeEventListener() {}, dispatchEvent() { return true; },
    querySelector() { return null; }, querySelectorAll() { return []; },
    getElementsByTagName() { return []; },
    getBoundingClientRect() { return { x: 0, y: 0, width: 1920, height: 1080, top: 0, left: 0, right: 1920, bottom: 1080 }; },
    focus() {}, blur() {}, click() {},
    getBoundingClientRect() { return { x: 0, y: 0, width: 1920, height: 1080, top: 0, left: 0 }; },
    cloneNode() { return _el(tag); },
    contains() { return false; },
    ownerDocument: null,
  };
  return e;
}

function _makeDoc() {
  const byTag = new Map();          // tagName -> [element]
  const doc = {};

  const mk = (tag) => {
    const e = _el(tag);
    e.ownerDocument = doc;
    return e;
  };
  const html = mk('html');
  const head = mk('head');
  const body = mk('body');
  byTag.set('HTML', [html]);
  byTag.set('HEAD', [head]);
  byTag.set('BODY', [body]);

  doc.documentElement = html;
  doc.head = head;
  doc.body = body;

  doc.createElement = (t) => {
    const e = mk(t);
    const key = String(t).toUpperCase();
    if (!byTag.has(key)) byTag.set(key, []);
    byTag.get(key).push(e);
    return e;
  };
  doc.createElementNS = (_ns, t) => doc.createElement(t);
  doc.createTextNode = (t) => ({ nodeValue: t, textContent: t, ownerDocument: doc });
  doc.createDocumentFragment = () => mk('fragment');
  doc.createComment = (t) => ({ nodeValue: t, ownerDocument: doc });
  doc.createEvent = () => ({ initEvent() {}, initCustomEvent() {} });

  doc.getElementById = (id) => {
    for (const arr of byTag.values()) {
      for (const e of arr) if (e.id === id) return e;
    }
    return null;
  };
  doc.getElementsByTagName = (t) => byTag.get(String(t).toUpperCase()) || [];
  doc.getElementsByClassName = () => [];
  doc.querySelector = () => null;
  doc.querySelectorAll = () => [];
  doc.addEventListener = () => {};
  doc.removeEventListener = () => {};
  doc.dispatchEvent = () => true;

  // window / self 引用, 由外层补
  doc.readyState = 'complete';
  doc.referrer = 'https://www.douyin.com/';
  doc.title = '抖音';
  doc.URL = 'https://www.douyin.com/';
  doc.location = null;              // 外层补 window.location
  doc.cookie = '';
  return doc;
}

/**
 * 让 <script src> 注入真正生效。
 *
 * dTrait 会用 document.createElement('script') + src + head.appendChild 去拉
 * 在线 SDK (uc-secure-tool-detect / uc-secure-sdk-online)。stub 掉注入的话,
 * window.ZTSDK / window.ucSecureToolDetect 永远是 undefined, dTrait 拿不到
 * 设备指纹, 然后被 catch 静默吞掉 —— 表现就是 startDTrait 返回 true 但毫无产物。
 *
 * 所以这里把 appendChild 换成真的下载 + 在 sandbox 里执行。
 */
function _installScriptLoader(win, opts) {
  const net = require('./secsdk_net.js');
  const vm2 = require('vm');
  const ctx = win;
  const loaded = [];
  win.__loadedScripts = loaded;

  const head = win.document.head;
  const realAppend = head.appendChild.bind(head);
  head.appendChild = function (el) {
    if (el && el.tagName === 'SCRIPT' && el.src) {
      const src = String(el.src);
      loaded.push(src);
      const done = () => {
        el.readyState = 'loaded';
        if (typeof el.onload === 'function') el.onload();
        win.dispatchEvent && win.dispatchEvent({ type: 'load', target: el });
      };
      const fail = (e) => {
        el.readyState = 'error';
        if (typeof el.onerror === 'function') el.onerror(e);
      };
      net.rawRequest('GET', src, {}, null, 30000)
        .then(res => {
          if (res.status !== 200) return fail(new Error('HTTP ' + res.status));
          const code = res.body.toString('utf8');
          win.__lastScriptCode = code;
          try {
            vm2.runInContext(code, ctx, { filename: src, timeout: 60000 });
            done();
          } catch (e) {
            win.__scriptError = String(e && e.message);
            fail(e);
          }
        })
        .catch(fail);
      return el;              // 不真正插入 DOM, 但触发加载
    }
    return realAppend(el);
  };

  // head.appendChild 之外, 有些代码走 appendChild 到 body
  const realBodyAppend = win.document.body.appendChild.bind(win.document.body);
  win.document.body.appendChild = function (el) {
    if (el && el.tagName === 'SCRIPT' && el.src) return head.appendChild(el);
    return realBodyAppend(el);
  };
}

function _makeEnv(opts) {
  opts = opts || {};
  const ua = opts.userAgent
    || 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36';
  const ls = _storage();
  const doc = _makeDoc();

  const screen = { width: 1920, height: 1080, availWidth: 1920, availHeight: 1040,
                   colorDepth: 24, pixelDepth: 24 };

  const nav = {
    userAgent: ua,
    appVersion: ua.replace(/^Mozilla\//, ''),
    platform: 'Win32',
    language: 'zh-CN',
    languages: ['zh-CN', 'zh'],
    hardwareConcurrency: 8,
    deviceMemory: 8,
    maxTouchPoints: 0,
    vendor: 'Google Inc.',
    cookieEnabled: true,
    doNotTrack: null,
    webdriver: false,
    plugins: { length: 0 },
    mimeTypes: { length: 0 },
    javaEnabled: () => false,
    sendBeacon: () => true,
    userAgentData: undefined,
  };

  const win = {
    document: doc,
    navigator: nav,
    location: { href: 'https://www.douyin.com/', protocol: 'https:',
                host: 'www.douyin.com', hostname: 'www.douyin.com',
                origin: 'https://www.douyin.com', pathname: '/', search: '',
                hash: '', port: '', reload() {}, replace() {} },
    screen: screen,
    innerWidth: 1920, innerHeight: 1080, outerWidth: 1920, outerHeight: 1080,
    devicePixelRatio: 1,
    localStorage: ls, sessionStorage: _storage(),
    history: { length: 1, pushState() {}, replaceState() {}, go() {}, back() {}, forward() {} },
    addEventListener() {}, removeEventListener() {}, dispatchEvent() { return true; },
    setTimeout: (f, t) => setTimeout(f, t),
    clearTimeout: t => clearTimeout(t),
    setInterval: (f, t) => setInterval(f, t),
    clearInterval: t => clearInterval(t),
    requestAnimationFrame: f => setTimeout(() => f(Date.now()), 16),
    cancelAnimationFrame: t => clearTimeout(t),
    atob: s => Buffer.from(s, 'base64').toString('binary'),
    btoa: s => Buffer.from(s, 'binary').toString('base64'),
    performance: { now: () => Date.now() - (global.__t0 || Date.now()),
                   timing: {}, getEntriesByType: () => [] },
    crypto: global.crypto,
    indexedDB: undefined,
    fetch: undefined,
    XMLHttpRequest: function () { this.open = () => {}; this.send = () => {}; this.setRequestHeader = () => {}; this.addEventListener = () => {}; },
    console: console,
    WebSocket: undefined,
    Worker: undefined,
    Blob: typeof Blob !== 'undefined' ? Blob : undefined,
    Uint8Array, ArrayBuffer, DataView, TextEncoder, TextDecoder,
    Promise, Symbol, Map, Set, WeakMap, WeakSet, Proxy, Reflect,
    JSON: JSON, Math: Math, Date: Date, RegExp: RegExp, Error: Error,
  };
  win.window = win;
  win.self = win;
  win.top = win;
  win.parent = win;
  win.globalThis = win;
  doc.defaultView = win;
  doc.cookie = opts.cookie || '';
  doc.location = win.location;

  // 真实网络层: 挑战应答必须能把 bd-ticket-guard-* 发出去并收回服务端数据
  if (opts.net !== false) {
    try {
      require('./secsdk_net.js').install(win, {});
    } catch (e) {
      win.__netError = String(e && e.message);
    }
  }
  // <script src> 注入要真下载, 否则 dTrait 拿不到在线 SDK 而静默失败
  if (opts.scripts !== false) {
    try {
      _installScriptLoader(win, opts);
    } catch (e) {
      win.__scriptLoaderError = String(e && e.message);
    }
  }
  return win;
}

// ---------------------------------------------------------------- chunk 加载
/**
 * 加载 chunk, 收集它 push 进 webpackChunkdouyin_web 的模块表。
 * 只做收集, 不执行 —— 执行需要 webpack runtime 的 require。
 */
function collectModules(win, files) {
  const store = {};
  win.webpackChunkdouyin_web = win.webpackChunkdouyin_web || [];
  win.webpackChunkdouyin_web.push = function (entry) {
    // entry = [[chunkIds], modulesObj]
    if (!Array.isArray(entry) || entry.length < 2) return;
    const mods = entry[1];
    for (const k of Object.keys(mods || {})) store[k] = mods[k];
  };
  for (const f of files) {
    const src = fs.readFileSync(f, 'utf8');
    try {
      vm.runInContext(src, vm.createContext(win), { filename: f, timeout: 30000 });
    } catch (e) {
      // chunk 顶层只做 push, 出错说明环境缺失 —— 记录但不中断
      win.__chunkError = win.__chunkError || [];
      win.__chunkError.push({ file: path.basename(f), err: String(e && e.message) });
    }
  }
  return store;
}

/** 最小 webpack require: 支持 chunk 内已收集的模块, 并补齐 SDK 会用到的 runtime API。 */
function makeRequire(modules, win) {
  const cache = new Map();
  const installedChunks = { 90775: 0, 73963: 0 };

  function req(id) {
    id = String(id);
    if (cache.has(id)) return cache.get(id).exports;
    const fn = modules[id];
    if (!fn) throw new Error('模块不在 chunk 内: ' + id);
    const m = { exports: {} };
    cache.set(id, m);
    fn(m, m.exports, req, req.d, req.r, req.n, req.o, req.p, req);
    return m.exports;
  }

  // --- 导出定义 ---
  req.d = (exports, defs) => {
    for (const k of Object.keys(defs || {})) {
      if (!Object.prototype.hasOwnProperty.call(exports, k)) {
        Object.defineProperty(exports, k, { enumerable: true, get: defs[k] });
      }
    }
  };
  req.r = (exports) => {
    Object.defineProperty(exports, Symbol.toStringTag, { value: 'Module' });
    Object.defineProperty(exports, '__esModule', { value: true });
  };
  req.n = (mod) => {
    const getter = mod && mod.__esModule ? () => mod.default : () => mod;
    req.d(getter, { a: getter });
    return getter;
  };
  req.o = (o, p) => Object.prototype.hasOwnProperty.call(o, p);
  req.t = (value, mode) => {
    // 0:as-is 1:namespace 2:namespace+default 3:global
    if (mode & 2) {
      const ns = Object.create(null);
      if (mode & 1 && value) req.r(ns);
      if (value) {
        for (const k of Object.keys(value)) req.d(ns, { [k]: () => value[k] });
      }
      ns.default = value;
      req.r(ns);
      return ns;
    }
    return value;
  };
  req.g = (win && win) || globalThis;
  req.p = '';

  // --- 动态 chunk 加载: SDK 里有 Promise.resolve().then(r.bind(r, <id>))
  //     这类"内联模块"和 r.e(...) 两种形态, 这里都不做真实下载, 直接 resolve。
  req.e = (chunkId) => Promise.resolve();
  req.f = {};
  req.l = () => {};
  req.mmd = { id: 'node', loaded: 0, hot: undefined };
  req.oe = () => {};
  req.p = '';

  req.c = cache;
  req.modules = modules;
  return req;
}

function loadSDK(opts) {
  opts = opts || {};
  const win = _makeEnv(opts);
  global.__t0 = Date.now();

  // 主 chunk 必须先来; 抓包里补出来的零散模块随后 (含 chunk 缺失的依赖)
  const files = [CHUNK_90775];
  if (fs.existsSync(CHUNK_73963)) files.push(CHUNK_73963);
  if (fs.existsSync(CHUNK_DIR)) {
    const extra = fs.readdirSync(CHUNK_DIR)
      .filter(n => /^modules_.*\.js$/.test(n))
      .sort()
      .map(n => path.join(CHUNK_DIR, n));
    files.push(...extra);
  }

  const modules = collectModules(win, files);
  const req = makeRequire(modules, win);

  let sdk;
  try {
    const mod = req(MODULE_ID);
    sdk = mod;
  } catch (e) {
    return {
      ok: false,
      error: '加载模块 ' + MODULE_ID + ' 失败: ' + e.message,
      moduleIds: Object.keys(modules),
      chunkErrors: win.__chunkError || [],
    };
  }

  return {
    ok: true,
    sdk: sdk.SecureSDK,
    createSecureInstance: sdk.createSecureInstance,
    generateCertHeader: sdk.generateCertHeader,
    generateCertHeaderWithAutoKey: sdk.generateCertHeaderWithAutoKey,
    loadOnlineSecureSDK: sdk.loadOnlineSecureSDK,
    moduleIds: Object.keys(modules),
    exports: Object.keys(sdk),
    win: win,
    req: req,
    modules: modules,
  };
}

module.exports = { loadSDK, _makeEnv, collectModules, makeRequire,
                   CHUNK_90775, CHUNK_73963, MODULE_ID };

// ---------------------------------------------------------------- 自检
if (require.main === module) {
  const r = loadSDK({});
  console.log('chunk 文件存在:', fs.existsSync(CHUNK_90775));
  if (!r.ok) {
    console.log('加载失败:', r.error);
    console.log('收集到的模块:', (r.moduleIds || []).join(', '));
    if (r.chunkErrors && r.chunkErrors.length) {
      console.log('chunk 执行错误:', JSON.stringify(r.chunkErrors, null, 1));
    }
    process.exit(1);
  }
  console.log('模块号:', r.moduleIds.join(', '));
  console.log('模块 ' + MODULE_ID + ' 导出:', r.exports.join(', '));
  console.log('SecureSDK 类型:', typeof r.sdk);
  console.log('createSecureInstance 类型:', typeof r.createSecureInstance);
  console.log('generateCertHeader 类型:', typeof r.generateCertHeader);
  for (const [k, v] of Object.entries(r.sdk || {})) {
    console.log('  SecureSDK.' + k + ':', typeof v);
  }
  console.log('OK');
}
