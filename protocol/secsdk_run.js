'use strict';
/**
 * 驱动 SecureSDK 走一遍完整签名流程:
 *   setConfig -> setWebId -> startDTrait(useBuildIn) -> start() -> generateCertHeader
 * 并把每一步的网络往来记录下来。
 *
 * 用法: node protocol/secsdk_run.js <webId> [cookie]
 */
'use strict';

const path = require('path');
const { loadSDK } = require('./secsdk_signer.js');
const net = require('./secsdk_net.js');

const AID = 6383;
const webId = process.argv[2] || '';
const cookie = process.argv[3] || '';

function hr(t) { console.log('\n' + '='.repeat(70) + '\n' + t + '\n' + '='.repeat(70)); }

// 缺失模块是自愈循环的信号: 打清楚, 不要让进程带着栈退出
process.on('unhandledRejection', (e) => {
  const m = /模块不在 chunk 内: (\d+)/.exec(String(e && e.message));
  console.log('MISSING_MODULE ' + (m ? m[1] : '?') + ' :: ' +
    String(e && e.message).slice(0, 160));
  process.exit(3);
});
process.on('uncaughtException', (e) => {
  const m = /模块不在 chunk 内: (\d+)/.exec(String(e && e.message));
  console.log('MISSING_MODULE ' + (m ? m[1] : '?') + ' :: ' +
    String(e && e.message).slice(0, 160));
  process.exit(3);
});

(async () => {
  net.setRecord(true);
  const r = loadSDK({ cookie });
  if (!r.ok) { console.log('加载失败:', r.error); process.exit(1); }

  const sdk = window_sdk(r);
  function window_sdk(x) { return x.sdk; }

  hr('SDK 装载');
  console.log('模块数:', r.moduleIds.length);
  console.log('导出:', Object.keys(r.sdk).filter(k => typeof r.sdk[k] === 'function').join(', '));
  const win = r.win;
  console.log('网络层:', win.fetch ? 'ok' : '缺', '| XHR:', win.XMLHttpRequest ? 'ok' : '缺');

  hr('setConfig (secure_sdk_config 等价)');
  const CFG = {
    aid: AID,
    scene: 'web_protect',
    certType: 'header',
    providerPathList: [],
    consumerPathList: [
      '/2/user/info/', '/aweme/v1/report/submit',
      '/webcast/user/report/commit', '/v1/message/send',
    ],
    urlRewriteRules: [],
    signVersion: 2,
  };
  sdk.disableTccConfig(true);
  try { sdk.setConfig(CFG); console.log('OK'); }
  catch (e) { console.log('失败:', e && e.message); }

  if (webId) {
    hr('setWebId');
    try { sdk.setWebId(webId, AID); console.log('OK webId=' + webId); }
    catch (e) { console.log('失败:', e && e.message); }
  }

  hr('startDTrait({useBuildIn:true})');
  let dTraitRes;
  try {
    dTraitRes = await sdk.startDTrait({
      aid: AID,
      webId: webId || undefined,
      useBuildIn: true,
      consumerPathList: CFG.consumerPathList,
    });
    console.log('返回:', dTraitRes);
  } catch (e) { console.log('失败:', e && e.message); }

  hr('start()');
  try {
    const s = await sdk.start();
    console.log('返回:', s);
  } catch (e) {
    console.log('失败:', e && e.message);
    console.log(e && e.stack ? String(e.stack).split('\n').slice(0, 6).join('\n') : '');
  }

  hr('generateCertHeader (目标: /v1/message/send)');
  const signData = {
    url: 'https://imapi.douyin.com/v1/message/send',
    method: 'POST',
    scene: 'web_protect',
    signVersion: 2,
    data: '',
  };

  async function tryGen(label, fn) {
    try {
      const h = await fn();
      console.log('[%s] 成功, 类型=%s' % (label, typeof h));
      console.log(JSON.stringify(h, (k, v) =>
        (typeof v === 'string' && v.length > 300 ? v.slice(0, 300) + '…' : v), 2));
      return h;
    } catch (e) {
      console.log('[%s] 失败: %s' % (label, String(e && e.message).slice(0, 220)));
      return null;
    }
  }

  let hdr = await tryGen('generateCertHeader',
    () => sdk.generateCertHeader(signData));
  if (!hdr) {
    hdr = await tryGen('generateCertHeaderWithAutoKey',
      () => sdk.generateCertHeaderWithAutoKey(signData));
  }
  if (!hdr) {
    hdr = await tryGen('getBdTicketGuardHeader',
      () => sdk.getBdTicketGuardHeader(signData));
  }

  hr('网络往来记录');
  const t = net.peekTraffic();
  if (!t.length) console.log('  (无)');
  t.forEach((x, i) => {
    if (x.kind === 'request' || x.kind === 'xhr') {
      console.log('  [%d] %s %s' % (i, x.method, x.url));
      const hs = x.headers || {};
      for (const [k, v] of Object.entries(hs)) {
        if (String(k).toLowerCase().startsWith('bd-') ||
            String(k).toLowerCase().includes('dtrait') ||
            String(k).toLowerCase().includes('ticket')) {
          console.log('        %s: %s' % k, String(v).slice(0, 160));
        }
      }
      if (x.body) console.log('        body: %s' % String(x.body).slice(0, 200));
    } else {
      console.log('  [%d] <- %s %s  (%d B)' % (i, x.status, x.url, x.bodyLen || 0));
      const hs = x.headers || {};
      for (const k of Object.keys(hs)) {
        if (k.toLowerCase().startsWith('bd-') || k.toLowerCase().includes('logid') ||
            k.toLowerCase().includes('dtrait')) {
          console.log('        %s: %s' % k, String(hs[k]).slice(0, 160));
        }
      }
    }
  });

  hr('localStorage 里 SDK 落了什么');
  try {
    const ls = win.localStorage;
    const keys = [];
    for (let i = 0; i < ls.length; i++) {
      const k = ls.key(i);
      if (k) keys.push(k);
    }
    console.log('  共 %d 个键:' % keys.length);
    keys.forEach(k => {
      const v = String(ls.getItem(k) || '');
      console.log('   %-52s %d B  %s', k, v.length, v.slice(0, 90));
    });
  } catch (e) { console.log('  读取失败:', e && e.message); }

  console.log('\nDONE');
  // SDK 起了定时器, 主动退出避免挂住
  process.exit(0);
})().catch(e => {
  console.log('未捕获异常:', e && e.stack ? e.stack : e);
  process.exit(1);
});
