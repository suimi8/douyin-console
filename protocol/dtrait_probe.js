'use strict';
/**
 * 追 dTrait: 看它到底产出什么, 以及在线 tool-detect SDK 能不能拉下来。
 *
 * 关注三件事:
 *   1. <script src> 注入是否真的下载并执行了 tool-detect / uc-secure-sdk-online
 *   2. window 上多出了哪些全局 (ZTCollector / createBrowserClient / ZTSDK / ucSecureToolDetect)
 *   3. startDTrait 之后有没有可观测产物, 以及 localStorage 新增了什么
 *
 * 安全: 全程不发任何 IM 请求, 只加载脚本。
 */
'use strict';

const { loadSDK } = require('./secsdk_signer.js');
const net = require('./secsdk_net.js');

const AID = 6383;
function hr(t) { console.log('\n' + '='.repeat(72) + '\n' + t + '\n' + '='.repeat(72)); }

(async () => {
  const cookie = process.env.DY_COOKIE || '';
  const webId = process.env.DY_WEBID || '';
  net.setRecord(true);

  const r = loadSDK({ cookie });
  if (!r.ok) { console.log('装载失败:', r.error); process.exit(1); }
  const sdk = r.sdk, win = r.win;
  console.log('模块数: %d', r.moduleIds.length);
  if (win.__scriptLoaderError) console.log('script loader 装不上:', win.__scriptLoaderError);
  if (win.__netError) console.log('net 装不上:', win.__netError);

  const globalsBefore = new Set(Object.keys(win));

  sdk.disableTccConfig(true);
  sdk.setConfig({
    aid: AID, scene: 'web_protect', certType: 'header',
    providerPathList: [],
    consumerPathList: ['/v1/message/send', '/2/user/info/'],
    urlRewriteRules: [], signVersion: 2,
  });
  if (webId) { try { sdk.setWebId(webId, AID); } catch (_) {} }

  hr('startDTrait({useBuildIn:true})');
  const t0 = Date.now();
  try {
    const res = await sdk.startDTrait({
      aid: AID, webId: webId || undefined, useBuildIn: true,
      consumerPathList: ['/v1/message/send', '/2/user/info/'],
      urlRewriteRules: [],
    });
    console.log('返回 %s  耗时 %d ms', res, Date.now() - t0);
  } catch (e) {
    console.log('抛错:', String(e && e.message).slice(0, 240));
  }

  hr('注入过的脚本');
  const scripts = win.__loadedScripts || [];
  if (!scripts.length) console.log('  (无 —— 说明 dTrait 没走 <script> 分支)');
  scripts.forEach(s => console.log('  ' + s));
  if (win.__scriptError) console.log('  脚本执行错误:', win.__scriptError);
  if (win.__lastScriptCode) {
    const c = win.__lastScriptCode;
    console.log('  最后一个脚本 %d B, 开头: %s', c.length, c.slice(0, 140).replace(/\n/g, ' '));
  }

  hr('window 新增的全局');
  const added = Object.keys(win).filter(k => !globalsBefore.has(k));
  console.log(added.length ? added.join(', ') : '(无)');

  hr('dTrait 相关全局的形态');
  for (const k of ['ZTCollector', 'ZTcreateBrowserClient', 'ZTSDK',
    'ucSecureToolDetect', 'securitySDK', '$SECURE_VERSION',
    '__UC_SECURE_CORE_STATUS__']) {
    const v = win[k];
    const t = v === undefined ? 'undefined'
      : (typeof v === 'function' ? 'function'
        : (Array.isArray(v) ? 'array(%d)' % v.length : typeof v));
    let extra = '';
    if (v && typeof v === 'object') {
      extra = ' keys=' + Object.keys(v).slice(0, 12).join(',');
      if (v.SecureSDK) extra += ' .SecureSDK=' + Object.keys(v.SecureSDK).length;
    }
    console.log('  %-28s %-12s%s', k, t, extra);
  }

  hr('start()');
  try { console.log('返回:', await sdk.start()); }
  catch (e) { console.log('失败:', String(e && e.message).slice(0, 200)); }

  hr('localStorage');
  const ls = win.localStorage;
  const keys = [];
  for (let i = 0; i < ls.length; i++) { const k = ls.key(i); if (k) keys.push(k); }
  console.log('共 %d 个键', keys.length);
  keys.forEach(k => {
    const v = String(ls.getItem(k) || '');
    console.log('  %s  %d B', String(k).padEnd(52), v.length);
    if (v.length < 400) console.log('      %s', v.slice(0, 380));
  });

  hr('网络往来 (去重 host+path)');
  const seen = new Set();
  net.peekTraffic().forEach(x => {
    if (!x.url) return;
    const u = String(x.url);
    const key = (x.kind.includes('response') || x.kind.includes('response')
      ? 'R ' : 'Q ') + u;
    if (seen.has(key)) return;
    seen.add(key);
    console.log('  %s %s', key, x.status ? '(' + x.status + ')' : '');
  });

  console.log('\nDONE');
  process.exit(0);
})().catch(e => { console.log('未捕获:', e && e.stack ? e.stack : e); process.exit(1); });
