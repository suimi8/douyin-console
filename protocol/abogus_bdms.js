'use strict';
/**
 * a_bogus signer driven by the real bdms SDK in Node.
 *
 * 支持的 SDK 构建（文件头 /* V x.y.z.w *​/ 自动识别，无需配置）：
 *   1.0.1.19-fix.01  _work/cdnsrc/bdms.js            (SHA256 A0E46F84…)
 *   1.0.1.20         out/sdksrc/1_0_1_20_bdms.js     (SHA256 E2753EEA…)
 *
 * The SDK installs an XMLHttpRequest wrapper at load time; calling
 * xhr.open(method, url) then xhr.send(body) makes it append `a_bogus`
 * to the query string. No network I/O happens because the XHR stub
 * only records the final URL.
 */
const fs = require('fs');
const path = require('path');
const vm = require('vm');
let buildSandbox;
try {
  buildSandbox = require('./browser_env.js').buildSandbox;
} catch (_) {
  buildSandbox = require('../_work/browser_env.js').buildSandbox;
}

const WORK_DIR = path.join(__dirname, '..', '_work');
const SDK_CANDIDATES = [
  path.join(__dirname, 'bdms.js'),
  path.join(WORK_DIR, 'cdnsrc', 'bdms.js'),            // 1.0.1.19-fix.01
  path.join(__dirname, '..', 'out', 'sdksrc', '1_0_1_20_bdms.js'), // 1.0.1.20
];

// 首个存在的候选文件（按优先级排序）；ABOGUS_SDK 环境变量始终可显式覆盖。
function defaultSdkFile() {
  if (process.env.ABOGUS_SDK) return process.env.ABOGUS_SDK;
  for (const p of SDK_CANDIDATES) {
    if (fs.existsSync(p)) return p;
  }
  return SDK_CANDIDATES[0];
}

// 读取 SDK 文件头 "/* V 1.0.1.19-fix.01 */" 一类版本横幅。
function sdkVersion(sdkFile) {
  try {
    const head = fs.readFileSync(sdkFile, 'utf8').slice(0, 64);
    const m = /\/\*\s*V\s*([0-9][0-9.\-a-z]*)\s*\*\//.exec(head);
    return m ? m[1] : 'unknown';
  } catch (e) {
    return 'unknown';
  }
}

const DEFAULT_SDK = defaultSdkFile();

class ABogusSigner {
  constructor(opts = {}) {
    this.sdkFile = opts.sdkFile || DEFAULT_SDK;
    this.aid = opts.aid || 6383;
    this.pageId = opts.pageId || 1;
    this.paths = opts.paths || ['.*'];
    this.cookie = opts.cookie || '';
    this.ready = false;
    this.load();
  }

  load() {
    const code = fs.readFileSync(this.sdkFile, 'utf8');
    const sandbox = buildSandbox({ cookie: this.cookie, path: '/user/self' });
    sandbox.console = { log() {}, warn() {}, error() {}, info() {}, debug() {} };
    const ctx = vm.createContext(sandbox);
    vm.runInContext(code, ctx, { filename: path.basename(this.sdkFile), timeout: 120000 });
    this.sandbox = sandbox;
    this.sdkVersion = sdkVersion(this.sdkFile);
    this.bdms = sandbox.window && sandbox.window.bdms;
    if (!this.bdms || typeof this.bdms.init !== 'function') {
      throw new Error('bdms not loaded: ' + this.sdkFile);
    }
    this.bdms.init({ aid: this.aid, pageId: this.pageId, paths: this.paths });
    this.ready = true;
  }

  /**
   * @param {string} url absolute URL
   * @param {string} method GET/POST
   * @param {Buffer|Uint8Array|string|null} body
   * @returns {{a_bogus:string, signedUrl:string, msToken:string}}
   */
  sign(url, method = 'GET', body = null) {
    const x = new this.sandbox.XMLHttpRequest();
    x.open(method, url, true);
    x.send(body);
    const signedUrl = x._url || url;
    const m = /[?&]a_bogus=([^&]*)/.exec(signedUrl);
    const mt = /[?&]msToken=([^&]*)/.exec(signedUrl);
    return {
      a_bogus: m ? decodeURIComponent(m[1]) : '',
      signedUrl,
      msToken: mt ? decodeURIComponent(mt[1]) : '',
    };
  }
}

module.exports = { ABogusSigner, DEFAULT_SDK, sdkVersion, SDK_CANDIDATES };

if (require.main === module) {
  const args = process.argv.slice(2);

  // Persistent JSON-lines server: {"id":1,"url":"...","method":"GET","body_b64":""}
  if (args[0] === '--serve') {
    const readline = require('readline');
    const signer = new ABogusSigner({ cookie: process.env.DY_COOKIE || '' });
    let ready = false;
    const queue = [];
    const handle = (req) => {
      try {
        let body = null;
        if (typeof req.body === 'string') {
          // 关键修复：bdms.js 在 vm 沙箱内通过字符串分支对 form/json POST body 参与哈希，
          // 传 Node host realm 的 Buffer 会被静默忽略（等同 body=null），导致写接口 403。
          body = req.body;
        } else if (req.body_b64) {
          const buf = Buffer.from(req.body_b64, 'base64');
          body = req.body_type === 'binary'
            ? new signer.sandbox.Uint8Array(buf)
            : buf.toString('utf8');
        }
        const r = signer.sign(req.url, req.method || 'GET', body);
        return { id: req.id, ok: !!r.a_bogus, len: r.a_bogus.length, ...r };
      } catch (e) {
        return { id: req.id, ok: false, error: String(e && e.message || e) };
      }
    };
    const rl = readline.createInterface({ input: process.stdin, terminal: false });
    rl.on('line', (line) => {
      line = line.trim();
      if (!line) return;
      let req;
      try { req = JSON.parse(line); } catch (e) { console.log(JSON.stringify({ ok: false, error: 'bad json' })); return; }
      if (!ready) { queue.push(req); return; }
      console.log(JSON.stringify(handle(req)));
    });
    setTimeout(() => {
      ready = true;
      for (const req of queue.splice(0)) console.log(JSON.stringify(handle(req)));
    }, 300);
    return;
  }

  const url = args[0] || 'https://www.douyin.com/aweme/v1/web/aweme/detail/?device_platform=webapp&aid=6383&aweme_id=1';
  const method = args[1] || 'GET';
  const signer = new ABogusSigner({ cookie: process.env.DY_COOKIE || '' });
  // give init's async token probe a tick
  setTimeout(() => {
    const r = signer.sign(url, method, null);
    console.log(JSON.stringify({ ok: !!r.a_bogus, sdk: signer.sdkFile, sdkVersion: signer.sdkVersion, len: r.a_bogus.length, ...r }, null, 1));
    process.exit(0);
  }, 300);
}
