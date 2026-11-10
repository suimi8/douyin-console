'use strict';
const crypto = require('crypto');
const H = require('./mssdk_harness.js');
const sdk = H.pickSDK();
const md5 = s => crypto.createHash('md5').update(s).digest('hex');

const QS = 'device_platform=webapp&aid=6383&channel=channel_pc_web&pc_client_type=2&version_code=170400&webid=7630150606146504226';
const PATH = '/aweme/v1/web/multi/aweme/detail/';
const URL = 'https://www-hj.douyin.com' + PATH + '?' + QS;

try { sdk.init({ aid: 6383, isSDK: true, boe: false, boeHost: '', enablePathList: ['/aweme/v1/web/'], urlRewriteRules: [] }); } catch (e) {}

const b64blob = Buffer.from('tsinfo:v2:' + QS).toString('base64');
const shapes = {
  'stub only': { 'X-MS-STUB': md5(QS) },
  'stub+url': { 'X-MS-STUB': md5(QS), url: URL },
  'stub+path': { 'X-MS-STUB': md5(QS), url: PATH },
  'url key': { url: URL, 'X-MS-STUB': md5(QS) },
  'location.href': { 'X-MS-STUB': md5(QS), location: URL },
  'stub+referer': { 'X-MS-STUB': md5(QS), referer: 'https://www.douyin.com/' },
  'blob arg': { 'X-MS-STUB': md5(QS), 'X-Bogus-Blob': b64blob },
  'v2 blob': { 'X-MS-STUB': md5(QS), blob: b64blob },
  'empty': {},
  'stub+v2': { 'X-MS-STUB': md5(QS), v: '2', blob: b64blob },
};

console.log('--- input shape -> output length ---');
for (const [tag, obj] of Object.entries(shapes)) {
  try {
    const r = sdk.frontierSign(obj);
    const v = r && (r['X-Bogus'] || Object.values(r)[0]);
    console.log('  %-16s keys=%d len=%-4d %s', tag, Object.keys(r || {}).length, (v || '').length, v);
  } catch (e) {
    console.log('  %-16s ERR %s', tag, e.message);
  }
}

// 环境相关量
console.log('\n--- 环境/签名状态 ---');
for (const fn of ['setTTWebid', 'setTTWebidV2', 'setTTWid', 'setUserMode', 'setConfig', 'getReferer', 'report']) {
  try {
    const t = typeof sdk[fn];
    let r = '';
    if (t === 'function') {
      if (fn.startsWith('setTT')) r = String(sdk[fn]('7630150606146504226'));
      else if (fn === 'setConfig') r = String(sdk[fn]({ aid: 6383, envcode: 0 }));
      else if (fn === 'getReferer') r = String(sdk[fn]());
    }
    console.log('  %-14s %s -> %s', fn, t, r.slice(0, 60));
  } catch (e) { console.log('  %-14s ERR %s', fn, e.message); }
}

// 连续签名长度是否随 env 变化
console.log('\n--- 稳定性（10 次长度分布）---');
const lens = {};
for (let i = 0; i < 10; i++) {
  const r = sdk.frontierSign({ 'X-MS-STUB': md5(QS + i) });
  const v = (r && (r['X-Bogus'] || Object.values(r)[0])) || '';
  lens[v.length] = (lens[v.length] || 0) + 1;
}
console.log('  %s', JSON.stringify(lens));

// setTTWebid 之后再签
console.log('\n--- setTTWebid 前后的输出 ---');
const a = sdk.frontierSign({ 'X-MS-STUB': md5(QS) });
sdk.setTTWebid('7630150606146504226');
const b = sdk.frontierSign({ 'X-MS-STUB': md5(QS) });
console.log('  before=%s', JSON.stringify(a));
console.log('  after =%s', JSON.stringify(b));
console.log('\nDONE');