'use strict';
/**
 * 决定性实验: 把 SDK 生成的 bd-ticket-guard-* 头打到 /v1/message/send,
 * 看 `invalid access param` 到底变不变。
 *
 * 对照组 (无头) 已在 IM_FINDINGS 附录 A 测过: 恒为
 *   status=1 'invalid access param', 且与 body 内容完全无关。
 *
 * 安全: conversation_id 用不存在的 peer_uid=0 构造 (0:1:0:0),
 *       消息在物理上无法投递给任何真人。
 *
 * 判读:
 *   报错变了 -> 签名头确实是 access 校验的一部分, 继续补齐 ticket 往返
 *   报错不变 -> 签名头与该端点无关, access 校验看的是信封 LZ4 字段(15/17/19)
 */
'use strict';

const { loadSDK } = require('./secsdk_signer.js');
const net = require('./secsdk_net.js');
const { pbDecode } = require('./pbmini.js');

const AID = 6383;
const SEND_URL = 'https://imapi.douyin.com/v1/message/send';
const FAKE_CONV = '0:1:0:0';

// ---------- protobuf 最小编码 (与 console/im.py 同构) ----------
function vi(n) { const o = []; do { let b = n & 0x7f; n >>>= 7; if (n) b |= 0x80; o.push(b); } while (n); return Buffer.from(o); }
function tg(f, w) { return vi((f << 3) | w); }
function fv(f, v) { return Buffer.concat([tg(f, 0), vi(v)]); }
function fs(f, s) { const b = Buffer.from(s, 'utf8'); return Buffer.concat([tg(f, 2), vi(b.length), b]); }
function fm(f, blob) { return Buffer.concat([tg(f, 2), vi(blob.length), blob]); }

/** SendMessageRequestBody (IM_FINDINGS 2.2) + 外层信封 (field 802) */
function sendBody(conv, content) {
  let b = Buffer.alloc(0);
  b = Buffer.concat([b, fs(1, conv)]);          // conversation_id
  b = Buffer.concat([b, fv(2, 1)]);             // conversation_type = 单聊
  b = Buffer.concat([b, fv(3, 0)]);             // conversation_short_id
  b = Buffer.concat([b, fm(4, Buffer.from(content, 'utf8'))]); // content
  b = Buffer.concat([b, fv(6, 1)]);             // message_type = 文本
  b = Buffer.concat([b, fs(8, 'probe-' + Date.now())]);        // client_message_id
  b = Buffer.concat([b, fv(10, 1)]);            // ignore_badge_count
  return Buffer.concat([
    fv(1, 100), fv(5, 1), fv(6, 0), fs(11, 'web'), fv(18, 1),
    fm(8, fm(802, b)),
  ]);
}

const BASE_HEADERS = {
  'Content-Type': 'application/x-protobuf',
  Accept: '*/*',
  Origin: 'https://www.douyin.com',
  Referer: 'https://www.douyin.com/',
  'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36',
};

(async () => {
  const cookie = process.env.DY_COOKIE || '';
  const webId = process.env.DY_WEBID || '';
  const r = loadSDK({ cookie });
  if (!r.ok) { console.log('SDK 装载失败:', r.error); process.exit(1); }
  const sdk = r.sdk;

  sdk.disableTccConfig(true);
  sdk.setConfig({
    aid: AID, scene: 'web_protect', certType: 'header',
    providerPathList: [],
    consumerPathList: ['/v1/message/send'],
    urlRewriteRules: [], signVersion: 2,
  });
  if (webId) { try { sdk.setWebId(webId, AID); } catch (_) {} }
  await sdk.startDTrait({ aid: AID, webId: webId || undefined, useBuildIn: true,
    consumerPathList: ['/v1/message/send'] });
  await sdk.start();

  const content = JSON.stringify({ text: 'probe' });
  const body = sendBody(FAKE_CONV, content);

  async function fire(label, extraHeaders) {
    const res = await net.rawRequest('POST', SEND_URL,
      Object.assign({}, BASE_HEADERS,
        cookie ? { Cookie: cookie } : {}, extraHeaders || {}),
      body, 30000);
    const d = pbDecode(res.body);
    const st = d[3] === undefined ? 0 : d[3];
    const msg = d[4] === undefined ? '' : String(d[4]);
    console.log('[%s] HTTP %s  status=%s  msg=%r', label, res.status, st, msg.slice(0, 90));
    const bd = Object.keys(res.headers).filter(k => k.toLowerCase().startsWith('bd-'));
    if (bd.length) bd.forEach(k => console.log('        响应 %s: %s', k, String(res.headers[k]).slice(0, 120)));
    return { st, msg };
  }

  console.log('\nconversation_id = %s  (peer=0, 不存在)\n', FAKE_CONV);

  const base = await fire('A 无签名头 (基线)', null);

  let signHdrs = null;
  try {
    // generateCertHeader 需要密钥对; generateCertHeaderWithAutoKey 会生成一对
    const boot = await sdk.generateCertHeaderWithAutoKey({
      url: SEND_URL, method: 'POST', scene: 'web_protect', signVersion: 2, data: content,
    });
    const g = await sdk.generateCertHeader({
      url: SEND_URL, method: 'POST', scene: 'web_protect', signVersion: 2, data: content,
      ecPublicKey: boot.publicKey, ecPrivateKey: boot.privateKey,
    });
    signHdrs = g.certHeader || {};
    console.log('\nSDK 签名头: %s\n', Object.keys(signHdrs).join(', '));
  } catch (e) {
    console.log('\ngenerateCertHeader 失败:', String(e && e.message).slice(0, 200));
  }

  let signed = null;
  if (signHdrs) {
    signed = await fire('B 带 SDK 签名头', signHdrs);
  }

  // 再叠加几个猜测的访问头, 看是否有任一组合能改变报错
  for (const [label, extra] of [
    ['C +client-data', { 'bd-ticket-guard-client-data': '1' }],
    ['D +server-data', { 'bd-ticket-guard-server-data': '1' }],
    ['E +web-sign-type=1', { 'bd-ticket-guard-web-sign-type': '1' }],
  ]) {
    if (!signHdrs) break;
    await fire(label, Object.assign({}, signHdrs, extra));
  }

  console.log('\n判定: %s', (signed && signed.msg !== base.msg)
    ? '**报错变了** -> 签名头确实是 access 校验的一部分'
    : '报错不变 -> 签名头与该端点无关, access 看的是信封 LZ4 字段(15/17/19)');

  process.exit(0);
})().catch(e => { console.log('未捕获:', e && e.stack ? e.stack : e); process.exit(1); });
