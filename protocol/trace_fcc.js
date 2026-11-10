'use strict';
const crypto = require('crypto');
const H = require('./mssdk_harness.js');
const sdk = H.pickSDK();
const md5 = s => crypto.createHash('md5').update(s).digest('hex');
const QS = 'device_platform=webapp&aid=6383&channel=channel_pc_web&pc_client_type=2&webid=7630150606146504226';

try { sdk.init({ aid: 6383, isSDK: true, boe: false, boeHost: '', enablePathList: ['/aweme/v1/web/'], urlRewriteRules: [] }); } catch (e) {}

const SFC = String.fromCharCode;
let recording = false;
const calls = [];
String.fromCharCode = function (...args) {
  const r = SFC.apply(String, args);
  if (recording) {
    calls.push({
      n: args.length,
      types: args.map(a => ArrayBuffer.isView(a) ? ('TA[' + a.constructor.name + ':' + a.length + ']')
        : typeof a === 'number' ? ('n:' + a) : typeof a),
      retLen: r.length,
      retHex: r.length <= 64 ? Array.from(r).map(c => c.charCodeAt(0).toString(16).padStart(2, '0')).join(' ') : '(len=' + r.length + ')',
    });
  }
  return r;
};

recording = true;
const out = sdk.frontierSign({ 'X-MS-STUB': md5(QS) });
recording = false;
String.fromCharCode = SFC;

console.log('OUTPUT:', JSON.stringify(out));
console.log('fromCharCode calls during sign: %d', calls.length);
for (const c of calls) console.log('  args=%d [%s] -> retLen=%d %s', c.n, c.types.join(', '), c.retLen, c.retHex.slice(0, 90));

// 确认 JS 语义
const ua = new Uint8Array([1, 2, 3]);
console.log('\nString.fromCharCode(null, uint8arr) =>',
  JSON.stringify(SFC(null, ua)), 'len=', SFC(null, ua).length);
console.log('String.fromCharCode(uint8arr)     =>',
  JSON.stringify(SFC(ua)).slice(0, 40), 'len=', SFC(ua).length);
console.log('String.fromCharCode(...uint8arr)  =>',
  JSON.stringify(SFC.apply(String, [...ua])), 'len=', SFC.apply(String, [...ua]).length);

// 直接实现算法验证
function rc4(key, data) {
  const k = [], out = [];
  for (let i = 0; i < 256; i++) k[i] = i;
  let j = 0;
  for (let i = 0; i < 256; i++) { j = (j + k[i] + key.charCodeAt(i % key.length)) % 256; [k[i], k[j]] = [k[j], k[i]]; }
  let a = 0; j = 0;
  for (let i = 0; i < data.length; i++) {
    a = (a + 1) % 256; j = (j + k[a]) % 256; [k[a], k[j]] = [k[j], k[a]];
    out.push(data.charCodeAt(i) ^ k[(k[a] + k[j]) % 256]);
  }
  return String.fromCharCode.apply(null, out);
}
console.log('\nRC4 sanity:', JSON.stringify(rc4('Key', 'Plaintext')));
console.log('(expect "BI..\\u0003\\u0000\\u0002\\u0005" style, standard RC4 vector)');
console.log('DONE');