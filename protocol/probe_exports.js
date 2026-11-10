'use strict';
const PID = Process.id;

function toHex(ab) {
  if (!ab) return null;
  const u8 = new Uint8Array(ab);
  let s = '';
  for (let i = 0; i < u8.length && i < 24; i++) {
    s += ('0' + u8[i].toString(16)).slice(-2) + ' ';
  }
  return s;
}

function probe(mod, names) {
  const m = Process.findModuleByName(mod);
  if (!m) { send({ kind: 'nomod', pid: PID, mod: mod }); return; }
  send({ kind: 'mod', pid: PID, mod: mod, base: m.base.toString(), size: m.size });
  let exs = [];
  try { exs = m.enumerateExports(); } catch (e) { send({ kind: 'noexp', pid: PID, e: String(e) }); }
  send({ kind: 'expcount', pid: PID, mod: mod, n: exs.length });
  for (const n of names) {
    const e = exs.find(x => x.name === n);
    if (!e) { send({ kind: 'notfound', pid: PID, mod: mod, fn: n }); continue; }
    let back = null;
    try { back = toHex(e.address.readByteArray(24)); } catch (x) { }
    send({ kind: 'exp', pid: PID, mod: mod, fn: n, addr: e.address.toString(), type: e.type, bytes: back });
    // 变体1：直接 attach
    try {
      Interceptor.attach(e.address, { onEnter() { send({ kind: 'hit', pid: PID, fn: n, v: 1 }); } });
      send({ kind: 'attached', pid: PID, fn: n, v: 1 });
    } catch (x) { send({ kind: 'attachfail', pid: PID, fn: n, v: 1, e: String(x) }); }
  }
}

probe('ws2_32.dll', ['send', 'WSASend']);
probe('winhttp.dll', ['WinHttpAddRequestHeadersW']);

// 变体2：用 NativeCallback + replace（绕过 attach 限制）
try {
  const ws = Process.findModuleByName('ws2_32.dll');
  if (ws) {
    const ex = ws.findExportByName('send');
    if (ex) {
      const p = new NativePointer(ex.address);
      const f = new NativeFunction(p, 'int', ['pointer', 'pointer', 'int', 'int']);
      send({ kind: 'calltest', pid: PID, r: String(f(Process.allocate(0), 0, 0, 0)) });
    }
  }
} catch (e) { send({ kind: 'callfail', pid: PID, e: String(e) }); }

send({ kind: 'done', pid: PID });