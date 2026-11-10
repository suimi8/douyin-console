'use strict';
/**
 * 签名挑战应答往返 —— 走 SDK 自己的拦截器。
 *
 * 上一版的两处修正 (都是实测踩出来的):
 *  1. 签名头必须由 SDK 的 fetch/XHR 拦截器注入。手写 net.rawRequest 带 certHeader
 *     打过去, 响应里**没有** bd-ticket-guard-*, 说明那条路没经过 processResponseConfig。
 *     正确做法: 直接调 win.fetch —— SDK 在构造时已把它打了补丁。
 *  2. generateCertHeaderWithAutoKey 生成的 EC 密钥对**不自动持久化**, 下一次
 *     generateCertHeader 仍报 'ecPublicKey 为空'。要把密钥喂回去 (进 signData),
 *     并按 SDK 期望的格式播种 localStorage。
 *
 * 安全: 实际请求只用只读端点 /2/user/info/。
 *       /v1/message/send 仅作为签名输入的 url 字符串, 不会被请求。
 */
'use strict';

const { loadSDK } = require('./secsdk_signer.js');
const net = require('./secsdk_net.js');

const AID = 6383;
const SIGN_TARGET = 'https://imapi.douyin.com/v1/message/send';  // 仅签名输入
// 换票请求必须打在**服务端自己那份 consumerPathList** 里的路径上,
// 否则服务端不发 bd-ticket-guard-server-data。官方列表里与账号态相关的只读项
// 是 /2/user/info/ (aweme 侧 JSON 接口, 不是 imapi 的 protobuf)。
const BOOTSTRAP = 'https://www.douyin.com/2/user/info/';

// 合法 IM 请求信封 (与 console/im.py envelope(cmd, inner, field) 同构):
//   field1=cmd  field5=refer(1)  field6=inbox_type(0)
//   field11=device_platform("web")  field18=auth_type(1 SESSION_AUTH)
//   field8 = field2017 = <空 inner>
// config/get 是 cmd 2017, inner 为空 —— 这是已知能通的服务端接口。
function vi(n) {
  const out = [];
  do { let b = n & 0x7f; n >>>= 7; if (n) b |= 0x80; out.push(b); } while (n);
  return Buffer.from(out);
}
function tg(field, wire) { return vi((field << 3) | wire); }
function fv(field, v) { return Buffer.concat([tg(field, 0), vi(v)]); }
function fs(field, s) {
  const b = Buffer.from(s, 'utf8');
  return Buffer.concat([tg(field, 2), vi(b.length), b]);
}
function fm(field, blob) { return Buffer.concat([tg(field, 2), vi(blob.length), blob]); }
function imEnvelope(cmd, inner, field) {
  return Buffer.concat([
    fv(1, cmd), fv(5, 1), fv(6, 0), fs(11, 'web'), fv(18, 1),
    fm(8, fm(field, inner)),
  ]);
}
const BOOTSTRAP_BODY = imEnvelope(2017, Buffer.alloc(0), 2017);

function hr(t) { console.log('\n' + '='.repeat(72) + '\n' + t + '\n' + '='.repeat(72)); }
const SDK_CRYPT_KEY = 'security-sdk/s_sdk_crypt_sdk';
const SDK_SIGN_KEY = 'security-sdk/s_sdk_sign_data_key/web_protect';

(async () => {
  const cookie = process.env.DY_COOKIE || '';
  const webId = process.env.DY_WEBID || '';
  net.setRecord(true);
  const r = loadSDK({ cookie });
  if (!r.ok) { console.log('加载失败:', r.error); process.exit(1); }
  const sdk = r.sdk, win = r.win;

  sdk.disableTccConfig(true);
  sdk.setConfig({
    aid: AID, scene: 'web_protect', certType: 'header',
    providerPathList: [],
    consumerPathList: ['/v1/config/get', '/v1/message/send',
      '/2/user/info/', '/aweme/v1/report/submit', '/webcast/user/report/commit'],
    urlRewriteRules: [], signVersion: 2,
  });
  if (webId) {
    // webid 缺失时服务端无从把 ticket 绑定到登录态, 之前拿不到 server-data
    try { sdk.setWebId(webId, AID); console.log('setWebId(%s)', webId); }
    catch (e) { console.log('setWebId 失败:', String(e && e.message).slice(0, 120)); }
  }
  await sdk.startDTrait({ aid: AID, webId: webId || undefined, useBuildIn: true,
    consumerPathList: ['/v1/config/get', '/v1/message/send'] });
  console.log('start() ->', await sdk.start());
  console.log('fetch 已被 SDK 补丁:', win.fetch['__proto__'] !== undefined ||
    String(win.fetch).indexOf('bd') >= 0 ? '看起来是' : '不确定');

  hr('1) AutoKey 生成 EC 密钥对');
  const boot = await sdk.generateCertHeaderWithAutoKey({
    url: SIGN_TARGET, method: 'POST', scene: 'web_protect', signVersion: 2, data: '',
  });
  console.log('bootstrap 头: %s', Object.keys(boot.certHeader || {}).join(', '));

  hr('2) 播种 localStorage (SDK 期望的格式)');
  win.localStorage.setItem(SDK_CRYPT_KEY,
    JSON.stringify({ ec_publicKey: boot.publicKey, ec_privateKey: boot.privateKey }));
  console.log('%s = %d B', SDK_CRYPT_KEY, String(win.localStorage.getItem(SDK_CRYPT_KEY)).length);

  hr('3) 走 SDK 补丁过的 win.fetch 打只读端点 (换 ticket)');
  let gotTicket = false;
  try {
    const res = await win.fetch(BOOTSTRAP, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        Accept: 'application/json, text/plain, */*',
        Origin: 'https://www.douyin.com',
        Referer: 'https://www.douyin.com/',
        ...(cookie ? { Cookie: cookie } : {}),
      },
      body: JSON.stringify({ device_platform: 'webapp', aid: AID,
        channel: 'channel_pc_web', version_code: '190500',
        version_name: '19.5.0', cookie_enabled: true, platform: 'PC' }),
    });
    console.log('HTTP %s  %d B', res.status, (await res.arrayBuffer()).byteLength);
    console.log('响应头 (bd-* / logid):');
    const oh = (res.headers && res.headers.toObject) ? res.headers.toObject() : (res.headers || {});
    for (const [k, v] of Object.entries(oh)) {
      const lk = k.toLowerCase();
      if (lk.startsWith('bd-') || lk.includes('logid') || lk.includes('dtrait')) {
        console.log('   %s: %s', k, String(v).slice(0, 180));
        if (lk.startsWith('bd-ticket-guard-server-data')) gotTicket = true;
      }
    }
  } catch (e) {
    console.log('fetch 失败:', String(e && e.message).slice(0, 240));
  }
  console.log('拿到 server-data:', gotTicket);

  hr('4) 服务端数据是否被 SDK 存进 localStorage');
  const keys = [];
  for (let i = 0; i < win.localStorage.length; i++) { const k = win.localStorage.key(i); if (k) keys.push(k); }
  console.log('共 %d 个键:', keys.length);
  keys.forEach(k => {
    const v = String(win.localStorage.getItem(k) || '');
    console.log('  %s  %d B  %s', k.padEnd(50), v.length, v.slice(0, 100));
  });

  hr('5) 再签 /v1/message/send (显式带上密钥对)');
  const signIn = {
    url: SIGN_TARGET, method: 'POST', scene: 'web_protect', signVersion: 2,
    data: 'probe-body',
    ecPublicKey: boot.publicKey,
    ecPrivateKey: boot.privateKey,
  };
  for (const [label, fn] of [
    ['generateCertHeader', () => sdk.generateCertHeader(signIn)],
    ['getBdTicketGuardHeader', () => sdk.getBdTicketGuardHeader(signIn)],
  ]) {
    try {
      const h = await fn();
      console.log('[%s] 成功:', label);
      console.log(JSON.stringify(h, (k, v) =>
        (typeof v === 'string' && v.length > 260 ? v.slice(0, 260) + '…' : v), 2));
      break;
    } catch (e) {
      console.log('[%s] 失败: %s', label, String(e && e.message).slice(0, 220));
    }
  }

  hr('6) 网络往来');
  net.peekTraffic().forEach((x, i) => {
    if (x.kind === 'request' || x.kind === 'xhr') {
      console.log('  [%d] %s %s', i, x.method, x.url);
      Object.entries(x.headers || {}).forEach(([k, v]) => {
        const lk = k.toLowerCase();
        if (lk.startsWith('bd-') || lk.includes('logid'))
          console.log('       %s: %s', k, String(v).slice(0, 150));
      });
    } else if (x.headers) {
      const hits = Object.entries(x.headers).filter(([k]) =>
        k.toLowerCase().startsWith('bd-') || k.toLowerCase().includes('logid'));
      if (hits.length) {
        console.log('  [%d] <- %s %s', i, x.status, x.url);
        hits.forEach(([k, v]) => console.log('       %s: %s', k, String(v).slice(0, 150)));
      }
    }
  });

  console.log('\nDONE');
  process.exit(0);
})().catch(e => { console.log('未捕获:', e && e.stack ? e.stack : e); process.exit(1); });
