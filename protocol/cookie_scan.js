'use strict';
// 以【已知 cookie 值】为锚点定位内存中的完整 Cookie 头
const PID = Process.id;

// 已知明文值（来自 douyin_app_config 内嵌 API 响应）
const ANCHORS = [
  '<REDACTED_TTWID_PART>1JKSVz3GyrvD0_F',   // ttwid 中段
  '7630150606146504226'                 // webid / s_v_web_id
];

const PATS = [];
for (const a of ANCHORS) {
  // Frida scanSync 需要 hex 字节模式字符串
  const hex = Array.from(a).map(ch =>
    ch.charCodeAt(0).toString(16).padStart(2, '0')).join(' ');
  PATS.push({ name: a.slice(0, 16), pattern: hex, raw: a });
}
send({ kind: 'pat', pats: PATS.map(p => p.pattern.slice(0, 40)) });

let hits = {}, done = false, scannedBytes = 0, errCount = 0, rangeCount = 0;

function printableRun(u8, from, maxLen) {
  let n = 0;
  while (from + n < u8.length && n < maxLen) {
    const c = u8[from + n];
    if (c >= 32 && c < 127) n++;
    else break;
  }
  return n;
}

function handle(addr, r) {
  const limit = Math.min(400000, r.base.add(r.size).sub(addr).toUInt32());
  if (limit < 64) return;
  let raw;
  try { raw = addr.readByteArray(limit); } catch (e) { return; }
  const u8 = new Uint8Array(raw);
  // 转储全部可打印字符串（>=8 字符），保留偏移
  let i = 0, n = u8.length, out = [], cur = '', start = 0;
  for (; i < n; i++) {
    const c = u8[i];
    if (c >= 32 && c < 127) { if (!cur.length) start = i; cur += String.fromCharCode(c); }
    else {
      if (cur.length >= 8) out.push([start, cur]);
      cur = '';
    }
  }
  if (cur.length >= 8) out.push([start, cur]);
  if (!out.length) return;
  // 找出像 cookie 的条目
  let interesting = 0;
  for (const [off, s] of out) {
    const lo = s.toLowerCase();
    if (lo.indexOf('ttwid') >= 0 || lo.indexOf('sessionid') >= 0 ||
        lo.indexOf('passport') >= 0 || lo.indexOf('uifid') >= 0 ||
        lo.indexOf('s_v_web_id') >= 0 || lo.indexOf('odin_tt') >= 0 ||
        lo.indexOf('x-bogus') >= 0 || lo.indexOf('msToken') >= 0 ||
        lo.indexOf('cookie:') >= 0) interesting++;
  }
  if (!interesting) return;
  const key = out.length + '_' + addr.toString();
  if (hits[key]) return;
  hits[key] = 1;
  let payload = '';
  for (const [off, s] of out) payload += '@' + off + ' ' + s + '\n';
  send({ kind: 'cookie', pid: PID, addr: addr.toString(), strings: out.length, s: payload.slice(0, 60000) });
}

function scanOne(r) {
  rangeCount++;
  for (const p of PATS) {
    let ms = null;
    try { ms = Memory.scanSync(r.base, r.size, p.pattern); }
    catch (e) { if (errCount < 3) send({ kind: 'scan_err', e: String(e), base: r.base.toString(), size: r.size, prot: r.protection }); errCount++; continue; }
    if (!ms) continue;
    if (ms.length > 60) continue; // 命中过多=噪声
    for (const m of ms) handle(m.address, r);
  }
  scannedBytes += r.size;
}

function run() {
  // 只扫堆区(rw-)，单锚点，限区间大小 —— 最大化命中/耗时比
  let rs = [];
  try { rs = Process.enumerateRanges('rw-'); } catch (e) { }
  rs = rs.filter(r => r.size >= 0x10000 && r.size <= 64 * 1024 * 1024);
  const totalMB = Math.round(rs.reduce((a, b) => a + b.size, 0) / 1048576);
  send({ kind: 'start', pid: PID, ranges: rs.length, totalMB: totalMB });

  let i = 0;
  const CH = 4;
  function next() {
    for (const r of rs.slice(i, i + CH)) scanOne(r);
    i += CH;
    if (i % 40 === 0) send({ kind: 'progress', pid: PID, scannedMB: Math.round(scannedBytes / 1048576), done: i, of: rs.length });
    if (i < rs.length) setTimeout(next, 0);
    else {
      done = true;
      send({ kind: 'done', pid: PID, ranges: rangeCount, scannedMB: Math.round(scannedBytes / 1048576), err: errCount, hits: Object.keys(hits).length });
    }
  }
  next();
}

setTimeout(run, 400);
setTimeout(() => { if (!done) send({ kind: 'timeout', pid: PID, scannedMB: Math.round(scannedBytes / 1048576), hits: Object.keys(hits).length }); }, 120000);