'use strict';
/* 探索 frontierSign 的输出与配置关系，找出 188-192 字符的 a_bogus 生成路径 */
const fs = require('fs'), path = require('path'), vm = require('vm'), crypto = require('crypto');
const H = require('./mssdk_harness.js');

const SDK = pick(process.env.SDK_FILE || '1_0_0_53_webmssdk.es5.js');
function pick(f) { return f; }

const sandbox = H.sandbox;
const sdk = H.pickSDK();

function P(...a) { console.log(...a); }
function J(o) { return JSON.stringify(o); }

P('[1] SDK keys:', J(Object.keys(sdk)));

const QS = 'device_platform=webapp&aid=6383&channel=channel_pc_web&pc_client_type=2&version_code=170400&webid=7630150606146504226';
const md5 = s => crypto.createHash('md5').update(s).digest('hex');

P('\n[2] init with numeric aid');
for (const cfg of [
  { aid: 6383, isSDK: true, boe: false, boeHost: '', enablePathList: ['/aweme/v1/web/'], urlRewriteRules: [] },
  { aid: 6383, isSDK: false, boe: false, boeHost: '', enablePathList: [], urlRewriteRules: [] },
]) {
  try { sdk.init(cfg); P('  init ok  aid=%s isSDK=%s', cfg.aid, cfg.isSDK); break; }
  catch (e) { P('  init fail:', e && e.message || e); }
}

P('\n[3] setConfig / setTTWebid 可用性');
for (const fn of ['setConfig', 'setTTWebid', 'setTTWebidV2', 'setTTWid', 'setUserMode', 'getReferer', 'report']) {
  P('   %-14s type=%s len=%d', fn, typeof sdk[fn], (sdk[fn] || '').length);
}

P('\n[4] frontierSign 多次调用（观察随机性 / 长度）');
for (let i = 0; i < 5; i++) {
  const r = sdk.frontierSign({ 'X-MS-STUB': md5(QS) });
  const v = r && (r['X-Bogus'] || Object.values(r)[0]);
  P('   run%d -> len=%d val=%s', i, (v || '').length, v);
}

P('\n[5] 不同输入长度 → 输出长度关系');
const tests = [
  ['a=1', '极短'],
  ['a=1&b=2', '短'],
  [QS, '完整 QS'],
  [QS + '&x=' + 'y'.repeat(200), '加长 200B'],
  [QS + '&x=' + 'y'.repeat(1000), '加长 1000B'],
];
for (const [q, tag] of tests) {
  const r = sdk.frontierSign({ 'X-MS-STUB': md5(q) });
  const v = (r && (r['X-Bogus'] || Object.values(r)[0])) || '';
  P('   %-12s in=%-6d -> out len=%d', tag, q.length, v.length);
}

P('\n[6] 尝试 setConfig 打开完整签名 / 不同 path');
for (const opt of [
  { aid: 6383 },
  { aid: 6383, isSDK: true },
  { aid: 6383, enableSign: true },
  { aid: 6383, needSign: true },
  { aid: 6383, signVersion: 2 },
]) {
  try { sdk.setConfig(opt); } catch (e) { /* ignore */ }
}
try { sdk.setTTWebid('7630150606146504226'); } catch (e) {}
try { sdk.setTTWid('1|uFepjA_Pf0x3U7G1JKSVz3GyrvD0_FLIvnbovY_vJFA|1791860570|abc'); } catch (e) {}
for (let i = 0; i < 3; i++) {
  const r = sdk.frontierSign({ 'X-MS-STUB': md5(QS) });
  const v = (r && (r['X-Bogus'] || Object.values(r)[0])) || '';
  P('   after cfg run%d -> len=%d %s', i, v.length, v);
}

P('\n[7] 枚举 SDK 上所有可枚举属性/原型');
try {
  const own = Object.getOwnPropertyNames(sdk);
  P('   own props: %s', J(own));
  const proto = Object.getPrototypeOf(sdk);
  P('   proto: %s', proto ? J(Object.getOwnPropertyNames(proto)) : 'null');
} catch (e) { P('   %s', e.message); }

P('\n[8] 全局 window 上是否有额外签名入口');
const w = sandbox.window;
const cand = Object.getOwnPropertyNames(w).filter(k => /sign|bogus|token|signa|crypt|argus/i.test(k));
P('   %s', J(cand));
for (const k of cand) {
  const v = w[k];
  P('     %s -> %s', k, typeof v === 'function' ? 'fn(' + (v.length) + ')' : typeof v);
}