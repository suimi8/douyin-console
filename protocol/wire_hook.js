'use strict';
// 截获出网 HTTP 头（Cookie / 签名头）。注意：Frida 16 QuickJS 无 Buffer，全用 latin1 手工解码。
const PID = Process.id;
const SIG = ['cookie:', 'x-bogus', 'a_bogus', 'x-gorgon', 'x-argus', 'x-khronos',
             'passport_csrf_token', 'sessionid_ss'];
let hits = 0;
const seenCookie = new Set();

function latin1(u8, from, to) {
  let s = '';
  for (let i = from; i < to && i < u8.length; i++) s += String.fromCharCode(u8[i]);
  return s;
}

function inspect(buf, len, tag) {
  if (!buf || len < 30) return;
  const cap = Math.min(len, 16384);
  let u8;
  try { u8 = new Uint8Array(buf.slice(0, cap)); } catch (e) { return; }
  let pr = 0;
  while (pr < u8.length && ((u8[pr] >= 32 && u8[pr] < 127) || u8[pr] === 9 || u8[pr] === 10 || u8[pr] === 13)) pr++;
  if (pr < 30) return;
  // 只在 HTTP 头块（以 CRLF 结束或含多行）时处理
  const head = latin1(u8, 0, Math.min(pr, 12000));
  const low = head.toLowerCase();
  let matched = false;
  for (let i = 0; i < SIG.length; i++) { if (low.indexOf(SIG[i]) >= 0) { matched = true; break; } }
  if (!matched) return;
  // 去重：cookie 头按内容前缀
  const ck = low.indexOf('cookie:');
  if (ck >= 0) {
    const k = head.slice(ck, ck + 120);
    if (seenCookie.has(k)) return;
    seenCookie.add(k);
  }
  hits++;
  send({ kind: 'wire', pid: PID, tag: tag, len: pr, s: head.slice(0, 9000) });
}

function hookFromExports(modName, fnNames, argIdx, wsabuf) {
  const m = Process.findModuleByName(modName);
  if (!m) return false;
  let exs = [];
  try { exs = m.enumerateExports(); } catch (e) { return false; }
  let any = false;
  for (const n of fnNames) {
    const e = exs.find(x => x.name === n);
    if (!e) continue;
    try {
      Interceptor.attach(e.address, {
        onEnter(args) {
          try {
            if (!wsabuf) {
              inspect(args[1].readByteArray(args[2].toUInt32()), args[2].toUInt32(), n);
            } else {
              const p = args[2];
              const len = p.readU32();
              const bufp = p.add(8).readPointer();
              if (len > 0 && len < 262144) inspect(bufp.readByteArray(len), len, n);
            }
          } catch (e) { }
        }
      });
      send({ kind: 'hooked', pid: PID, mod: modName, fn: n, addr: e.address.toString() });
      any = true;
    } catch (x) { send({ kind: 'attachfail', pid: PID, fn: n, e: String(x) }); }
  }
  return any;
}

let tries = 0;
const iv = setInterval(() => {
  const a = hookFromExports('ws2_32.dll', ['send'], 1, false);
  const b = hookFromExports('ws2_32.dll', ['WSASend', 'WSASendMsg'], 2, true);
  const c = hookFromExports('winhttp.dll', ['WinHttpAddRequestHeadersW', 'WinHttpSendRequestW'], 1, false);
  if ((a || b) && tries > 2) clearInterval(iv);
  if (++tries > 80) clearInterval(iv);
}, 400);

setTimeout(() => send({ kind: 'summary', pid: PID, hits: hits }), 120000);
send({ kind: 'ready', pid: PID });