'use strict';
/* 常驻签名服务：stdin 读一行 JSON，stdout 回一行 JSON */
const { Signer } = require('./bogus_signer.js');
const readline = require('readline');

let signer = null;

function out(o) { process.stdout.write(JSON.stringify(o) + '\n'); }

function handle(msg) {
  const cmd = msg.cmd, d = msg.data || {};
  if (cmd === 'init') {
    try {
      signer = new Signer({ twid: d.twid || '', userAgent: d.userAgent || undefined });
      out({ ok: true, loaded: !!signer.sdk, err: signer.loadErr || null });
    } catch (e) { out({ ok: false, error: String(e.message || e) }); }
    return;
  }
  if (cmd === 'sign') {
    if (!signer) return out({ ok: false, error: 'not initialised' });
    try {
      const r = signer.sign({ query: d.query || '', url: d.url || '' });
      out(Object.assign({ ok: true }, r));
    } catch (e) { out({ ok: false, error: String(e.message || e) }); }
    return;
  }
  if (cmd === 'setTTWid') { signer && signer.setTTWid(d.v); return out({ ok: true }); }
  if (cmd === 'setTTWebid') { signer && signer.setTTWebid(d.v); return out({ ok: true }); }
  if (cmd === 'quit') { out({ ok: true }); process.exit(0); }
  out({ ok: false, error: 'unknown cmd ' + cmd });
}

const rl = readline.createInterface({ input: process.stdin, terminal: false });
rl.on('line', (l) => {
  if (!l.trim()) return;
  try { handle(JSON.parse(l)); } catch (e) { out({ ok: false, error: 'parse: ' + e.message }); }
});
process.on('uncaughtException', (e) => { out({ ok: false, error: 'uncaught: ' + (e.message || e) }); });