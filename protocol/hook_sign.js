'use strict';

const TAG = '[DY]';
const MAXLOG = 4000;
let logCount = 0;
const seen = new Set();

function emit(kind, obj) {
  if (logCount > MAXLOG) return;
  logCount++;
  send(Object.assign({ kind: kind }, obj));
}

function safeStr(ptr, len) {
  try {
    if (ptr.isNull()) return null;
    return ptr.readUtf8String(len) || null;
  } catch (e) { return null; }
}

function readStrArg(a0, a1) {
  // MSVC x64 std::string: a0 = char* data, a1 = length (or capacity)
  try {
    if (a0.isNull()) return null;
    let len = a1.toUInt32();
    if (len > 4096) len = 4096;
    return a0.readUtf8String(len);
  } catch (e) {
    try { return a0.readUtf8String(); } catch (e2) { return null; }
  }
}

function hex(buf) {
  let s = '';
  for (let i = 0; i < buf.length; i++) s += buf[i].toString(16).padStart(2, '0');
  return s;
}

// ---------- header-name registry ----------
const HEADER_NAMES = ['x-bogus', 'a_bogus', 'x-gorgon', 'x-argus', 'x-khronos',
  'x-tython', 'x-ladon', 'x-ss-stub', 'x-ss-dp', 'x-tt-token',
  'x-bd-client-key', 'x-bd-lanusk', 'x-bd-kms', 'msToken', 'odin_tt'];

function isSigHeader(s) {
  if (!s) return false;
  const l = s.toLowerCase();
  return HEADER_NAMES.some(h => l.indexOf(h) >= 0);
}

// ---------- 1. metasecml.dll bridge ----------
function hookMetaSec() {
  const ms = Process.findModuleByName('metasecml.dll');
  if (!ms) { emit('wait', { mod: 'metasecml.dll' }); return; }
  emit('mod', { name: ms.name, base: ms.base.toString(), size: ms.size });

  for (const en of ['MSBridgeML', 'MSBridgeOV', 'o0o0']) {
    const ex = ms.findExportByName(en);
    if (!ex) continue;
    try {
      Interceptor.attach(ex.address, {
        onEnter(args) {
          emit('call', {
            fn: en,
            a0: readStrArg(args[0], args[1]),
            a2: args[2].toString(), a3: args[3].toString(),
            a4: args[4].toString(), a5: args[5].toString(),
            sp: this.context.sp.toString()
          });
        },
        onLeave(retval) { emit('ret', { fn: en, rv: retval.toString() }); }
      });
      emit('hooked', { fn: en, addr: ex.address.toString() });
    } catch (e) { emit('err', { fn: en, e: String(e) }); }
  }
}

// ---------- 2. main.dll header builder 0x557AF0 ----------
function hookMainHeaders() {
  const md = Process.findModuleByName('main.dll');
  if (!md) { emit('wait', { mod: 'main.dll' }); return; }
  emit('mod', { name: md.name, base: md.base.toString(), size: md.size });

  // RVAs from static analysis (step5/step26)
  const cands = [0x557af0, 0x5584a7];
  for (const rva of cands) {
    const addr = md.base.add(rva);
    try {
      Interceptor.attach(addr, {
        onEnter(args) {
          emit('main_hdr_enter', { rva: '0x' + rva.toString(16), a0: args[0].toString() });
        },
        onLeave(retval) { emit('main_hdr_leave', { rva: '0x' + rva.toString(16) }); }
      });
      emit('hooked', { fn: 'main_hdr', addr: addr.toString() });
    } catch (e) { emit('err', { fn: 'main_hdr@' + rva.toString(16), e: String(e) }); }
  }
}

// ---------- 3. WinHTTP header add (catch real request headers) ----------
function hookWinHTTP() {
  const mods = ['winhttp.dll', 'wininet.dll'];
  for (const m of mods) {
    const mm = Process.findModuleByName(m);
    if (!mm) continue;
    const targets = ['WinHttpAddRequestHeaders', 'WinHttpAddRequestHeadersW',
      'HttpAddRequestHeadersW', 'HttpAddRequestHeadersA'];
    for (const t of targets) {
      const ex = mm.findExportByName(t);
      if (!ex) continue;
      try {
        Interceptor.attach(ex.address, {
          onEnter(args) {
            // hRequest, pwszHeaders, dwHeadersLength, dwModifiers
            let n = args[2].toUInt32();
            if (n === 0 || n > 65535) n = 4096;
            let s;
            try { s = args[1].readUtf16String(n); } catch (e) { s = null; }
            if (s) emit('winhttp_hdr', { fn: t, s: s.slice(0, 4000) });
          }
        });
        emit('hooked', { fn: t });
      } catch (e) { }
    }
  }
}

// ---------- 4. WSASend / send buffer (catch full request line + headers) ----------
function hookSend() {
  const ws = Process.findModuleByName('ws2_32.dll');
  if (!ws) return;
  for (const t of ['send', 'WSASend']) {
    const ex = ws.findExportByName(t);
    if (!ex) continue;
    try {
      Interceptor.attach(ex.address, {
        onEnter(args) {
          try {
            let buf = null;
            if (t === 'send') buf = args[1].readByteArray(args[2].toUInt32());
            else {
              const WSABUF = { len: Process.pointerSize, buf: Process.pointerSize };
              const p = args[2];
              const len = p.add(0).readU32();
              const bufp = p.add(8).readPointer();
              buf = bufp.readByteArray(Math.min(len, 16384));
            }
            if (!buf) return;
            const u8 = new Uint8Array(buf);
            let head = '';
            let printable = 0;
            for (let i = 0; i < u8.length; i++) {
              const c = u8[i];
              if (c >= 9 && c <= 126) printable++; else if (c > 126) break;
            }
            if (printable > 20) {
              head = Buffer.from(u8.slice(0, Math.min(u8.length, 8192))).toString('latin1');
            }
            if (head.indexOf('GET ') >= 0 || head.indexOf('POST ') >= 0 ||
                head.indexOf(':authority') >= 0 || head.indexOf('Cookie') >= 0) {
              emit('wire', { fn: t, s: head });
            }
          } catch (e) { }
        }
      });
      emit('hooked', { fn: t });
    } catch (e) { }
  }
}

// ---------- 5. sscronet AsyncProcessMssdk ----------
function hookCronet() {
  const cs = Process.findModuleByName('sscronet.dll');
  if (!cs) { emit('wait', { mod: 'sscronet.dll' }); return; }
  emit('mod', { name: cs.name, base: cs.base.toString(), size: cs.size });
  // find the string "AsyncProcessMssdk" xref approx: scan for exported symbols only
  let n = 0;
  try {
    cs.enumerateExports().forEach(e => {
      n++;
    });
  } catch (e) { }
  emit('info', { sscronet_exports: n });
}

// ---------- install ----------
function install() {
  try { hookMetaSec(); } catch (e) { emit('err', { f: 'metasec', e: String(e) }); }
  try { hookMainHeaders(); } catch (e) { emit('err', { f: 'main', e: String(e) }); }
  try { hookCronet(); } catch (e) { emit('err', { f: 'cronet', e: String(e) }); }
  try { hookWinHTTP(); } catch (e) { emit('err', { f: 'winhttp', e: String(e) }); }
  try { hookSend(); } catch (e) { emit('err', { f: 'send', e: String(e) }); }
}

const timer = setInterval(() => {
  const ms = Process.findModuleByName('metasecml.dll');
  const md = Process.findModuleByName('main.dll');
  const cs = Process.findModuleByName('sscronet.dll');
  if (ms && md && cs) {
    clearInterval(timer);
    setTimeout(install, 500);
  }
}, 300);

setTimeout(() => { clearInterval(timer); install(); }, 8000);

emit('ready', { pid: Process.id });