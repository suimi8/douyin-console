/**
 * external-tools.mjs —— 外挂工具模块（DuckDuckGo 网页搜索、网页内容抓取、HTML 实体解码）
 *
 * 特性：
 * - 复用网络优化器的代理/TUN 连接池（支持系统代理、Clash TUN Fake-IP 与自定义出站代理）；
 * - 搜索主链路优先 DuckDuckGo（HTML → Lite → Instant Answer API），当当前代理节点对 DDG 超时/限流时
 *   自动降级至 Bing 公网搜索，确保联网搜索始终可用；
 * - 网页抓取继续执行严格 SSRF 校验（拦截一切回环、内网、链路本地、元数据、CGNAT、ULA 及字面 Fake-IP 地址），
 *   仅在合法公网域名经本机 Clash TUN 解析为 198.18.0.0/15 Fake-IP 时放行出网；
 * - 内置 LRU + TTL 缓存与并发请求去重。
 */
import { lookup } from 'node:dns/promises';
import { BlockList, isIP } from 'node:net';
import { fetch as undiciFetch } from 'undici';
import { isPublicIP, publicURL } from './public-http.mjs';
import { getSharedDispatcher } from './network-optimizer.mjs';

const SEARCH_CACHE_TTL = 10 * 60 * 1000;
const FETCH_CACHE_TTL = 5 * 60 * 1000;
const MAX_SEARCH_CACHE = 200;
const MAX_FETCH_CACHE = 100;

const BROWSER_UA =
  'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36';

// RFC 2544 Clash / Mihomo TUN Fake-IP 段：仅允许合法公网域名在 TUN 模式下经系统 DNS 返回此段，严禁字面 IP 传入
const FAKE_IP_NET = new BlockList();
FAKE_IP_NET.addSubnet('198.18.0.0', 15, 'ipv4');

function isFakeIpOnly(address) {
  return isIP(address) === 4 && FAKE_IP_NET.check(address, 'ipv4');
}

export const SEARCH_CACHE = new Map();
export const FETCH_CACHE = new Map();
const IN_FLIGHT_SEARCHES = new Map();

function makeAbortError(signal) {
  if (signal?.reason instanceof Error) return signal.reason;
  const msg = typeof signal?.reason === 'string' && signal.reason ? signal.reason : 'The operation was aborted';
  return Object.assign(new Error(msg), { name: 'AbortError' });
}

export function joinInFlight(flight, signal) {
  if (!signal) {
    flight.totalWaiters += 1;
    return flight.promise.finally(() => {
      flight.totalWaiters -= 1;
    });
  }
  if (signal.aborted) {
    if (flight.totalWaiters <= 0 && !flight.settled) flight.controller.abort();
    return Promise.reject(makeAbortError(signal));
  }
  flight.totalWaiters += 1;
  flight.abortableWaiters += 1;
  return new Promise((resolve, reject) => {
    let done = false;
    const cleanup = () => {
      if (typeof signal.removeEventListener === 'function') {
        signal.removeEventListener('abort', onAbort);
      }
    };
    const onAbort = () => {
      if (done) return;
      done = true;
      cleanup();
      flight.totalWaiters -= 1;
      flight.abortableWaiters -= 1;
      if (flight.totalWaiters <= 0 && !flight.settled) {
        flight.controller.abort();
      }
      reject(makeAbortError(signal));
    };
    if (typeof signal.addEventListener === 'function') {
      signal.addEventListener('abort', onAbort, { once: true });
    }
    flight.promise.then(
      (res) => {
        if (done) return;
        done = true;
        cleanup();
        flight.totalWaiters -= 1;
        flight.abortableWaiters -= 1;
        resolve(res);
      },
      (err) => {
        if (done) return;
        done = true;
        cleanup();
        flight.totalWaiters -= 1;
        flight.abortableWaiters -= 1;
        reject(err);
      },
    );
  });
}

export function clearExternalToolsCache() {
  SEARCH_CACHE.clear();
  FETCH_CACHE.clear();
  IN_FLIGHT_SEARCHES.clear();
}

export function getExternalToolsCacheStats() {
  const now = Date.now();
  let searchActive = 0;
  for (const item of SEARCH_CACHE.values()) {
    if (item.expiresAt > now) searchActive++;
  }
  let fetchActive = 0;
  for (const item of FETCH_CACHE.values()) {
    if (item.expiresAt > now) fetchActive++;
  }
  return {
    searchEntries: SEARCH_CACHE.size,
    searchActive,
    fetchEntries: FETCH_CACHE.size,
    fetchActive,
    inFlightSearches: IN_FLIGHT_SEARCHES.size,
  };
}

const HTML_NAMED_ENTITIES = {
  amp: '&',
  lt: '<',
  gt: '>',
  quot: '"',
  apos: "'",
  nbsp: ' ',
  ensp: ' ',
  emsp: ' ',
  middot: '·',
};

function decodeSafeCodePoint(match, cp) {
  if (!Number.isInteger(cp) || cp < 0 || cp > 0x10ffff || (cp >= 0xd800 && cp <= 0xdfff)) {
    return match;
  }
  return String.fromCodePoint(cp);
}

export function decodeHtmlEntities(str) {
  if (typeof str !== 'string') return '';
  return str.replace(/&(?:#(\d+)|#[xX]([0-9a-fA-F]+)|(amp|lt|gt|quot|apos|nbsp|ensp|emsp|middot));/g, (match, dec, hex, named) => {
    if (named) return HTML_NAMED_ENTITIES[named];
    const cp = dec !== undefined ? Number.parseInt(dec, 10) : Number.parseInt(hex, 16);
    return decodeSafeCodePoint(match, cp);
  });
}

function combineSignal(timeoutMs, outerSignal) {
  const t = AbortSignal.timeout(timeoutMs);
  return outerSignal ? AbortSignal.any([t, outerSignal]) : t;
}

async function fetchEngineText(url, { method = 'GET', body = undefined, headers = {}, timeoutMs = 6000, signal = null } = {}) {
  const dispatcher = getSharedDispatcher();
  const res = await undiciFetch(url, {
    method,
    body,
    dispatcher,
    redirect: 'follow',
    signal: combineSignal(timeoutMs, signal),
    headers: {
      'user-agent': BROWSER_UA,
      'accept-language': 'zh-CN,zh;q=0.9,en;q=0.8',
      ...headers,
    },
  });
  if (!res.ok) {
    throw Object.assign(new Error(`HTTP ${res.status}`), { status: res.status });
  }
  return await res.text();
}

function parseDdgHtml(html, maxCount, source = 'duckduckgo') {
  const results = [];
  const parts = html.split(/class="[^"]*result\s+results_links[^"]*"/i);
  for (let i = 1; i < parts.length && results.length < maxCount; i++) {
    const chunk = parts[i];
    const titleMatch = chunk.match(/<a[^>]*class="result__a"[^>]*href="([^"]+)"[^>]*>([\s\S]*?)<\/a>/i);
    const snippetMatch = chunk.match(/<a[^>]*class="result__snippet"[^>]*>([\s\S]*?)<\/a>/i);
    if (titleMatch) {
      let rawUrl = titleMatch[1];
      if (rawUrl.includes('uddg=')) {
        try {
          const u = new URL(rawUrl.startsWith('//') ? `https:${rawUrl}` : rawUrl);
          const decoded = u.searchParams.get('uddg');
          if (decoded) rawUrl = decoded;
        } catch {}
      }
      const title = decodeHtmlEntities(titleMatch[2].replace(/<[^>]+>/g, '').trim());
      const snippet = snippetMatch ? decodeHtmlEntities(snippetMatch[1].replace(/<[^>]+>/g, '').trim()) : '';
      if (rawUrl && title) {
        results.push({ url: rawUrl, title, snippet: snippet || title, summary: snippet || title, date: null, source });
      }
    }
  }
  return results;
}

function parseDdgLite(html, maxCount) {
  const results = [];
  const linkRe = /<a[^>]*class="result-link"[^>]*href="([^"]+)"[^>]*>([\s\S]*?)<\/a>/gi;
  const snippetRe = /<td[^>]*class="result-snippet"[^>]*>([\s\S]*?)<\/td>/gi;
  const links = [...html.matchAll(linkRe)];
  const snippets = [...html.matchAll(snippetRe)];
  for (let i = 0; i < links.length && results.length < maxCount; i++) {
    let rawUrl = links[i][1];
    if (rawUrl.includes('uddg=')) {
      try {
        const u = new URL(rawUrl.startsWith('//') ? `https:${rawUrl}` : rawUrl);
        const decoded = u.searchParams.get('uddg');
        if (decoded) rawUrl = decoded;
      } catch {}
    }
    const title = decodeHtmlEntities(links[i][2].replace(/<[^>]+>/g, '').trim());
    const snippet = snippets[i] ? decodeHtmlEntities(snippets[i][1].replace(/<[^>]+>/g, '').trim()) : '';
    if (rawUrl && title) {
      results.push({ url: rawUrl, title, snippet: snippet || title, summary: snippet || title, date: null, source: 'duckduckgo-lite' });
    }
  }
  return results;
}

function parseDdgInstant(rawJson, maxCount) {
  const data = JSON.parse(rawJson);
  const results = [];
  if (data.AbstractText && data.AbstractURL) {
    results.push({
      url: String(data.AbstractURL),
      title: decodeHtmlEntities(String(data.Heading || 'DuckDuckGo')),
      snippet: decodeHtmlEntities(String(data.AbstractText)).slice(0, 300),
      summary: decodeHtmlEntities(String(data.AbstractText)).slice(0, 300),
      date: null,
      source: 'duckduckgo-api',
    });
  }
  const walk = (items) => {
    for (const it of items || []) {
      if (results.length >= maxCount) break;
      if (Array.isArray(it?.Topics)) { walk(it.Topics); continue; }
      if (it?.FirstURL && it?.Text) {
        const text = decodeHtmlEntities(String(it.Text));
        results.push({
          url: String(it.FirstURL),
          title: text.split(' - ')[0].slice(0, 120),
          snippet: text.slice(0, 300),
          summary: text.slice(0, 300),
          date: null,
          source: 'duckduckgo-api',
        });
      }
    }
  };
  walk(data.RelatedTopics);
  return results.slice(0, maxCount);
}

function decodeBingUrl(raw) {
  const s = decodeHtmlEntities(String(raw || '').trim());
  try {
    const u = new URL(s);
    if (u.hostname.endsWith('bing.com') && u.pathname.startsWith('/ck/')) {
      const enc = u.searchParams.get('u');
      if (enc && enc.startsWith('a1')) {
        const b64 = enc.slice(2).replace(/-/g, '+').replace(/_/g, '/');
        const decoded = Buffer.from(b64, 'base64').toString('utf8');
        if (/^https?:\/\//i.test(decoded)) return decoded;
      }
    }
  } catch {}
  return s;
}

function parseBingHtml(html, maxCount) {
  const results = [];
  const blocks = html.split(/<li[^>]*class="[^"]*\bb_algo\b[^"]*"[^>]*>/i).slice(1);
  for (const b of blocks) {
    if (results.length >= maxCount) break;
    const m = b.match(/<h2[^>]*>[\s\S]*?<a[^>]*href="([^"]+)"[^>]*>([\s\S]*?)<\/a>/i);
    if (!m) continue;
    const url = decodeBingUrl(m[1]);
    const title = decodeHtmlEntities(m[2].replace(/<[^>]+>/g, '').replace(/\s+/g, ' ').trim());
    const p = b.match(/<p[^>]*>([\s\S]*?)<\/p>/i) || b.match(/<div[^>]*class="[^"]*b_caption[^"]*"[^>]*>([\s\S]*?)<\/div>/i);
    const snippet = p ? decodeHtmlEntities(p[1].replace(/<[^>]+>/g, '').replace(/\s+/g, ' ').trim()) : '';
    if (url && /^https?:\/\//i.test(url) && title) {
      results.push({
        url,
        title,
        snippet: snippet || title,
        summary: snippet || title,
        date: null,
        source: 'bing-fallback',
      });
    }
  }
  return results;
}

function parseWikiOpenSearch(rawJson, maxCount) {
  const arr = JSON.parse(rawJson);
  if (!Array.isArray(arr) || arr.length < 4) return [];
  const [, titles = [], descs = [], urls = []] = arr;
  const out = [];
  for (let i = 0; i < titles.length && out.length < maxCount; i++) {
    if (urls[i] && titles[i]) {
      out.push({
        url: String(urls[i]),
        title: String(titles[i]),
        snippet: String(descs[i] || titles[i]),
        summary: String(descs[i] || titles[i]),
        date: null,
        source: 'wikipedia-fallback',
      });
    }
  }
  return out;
}

async function firstNonEmpty(tasks, outerSignal = null) {
  if (!Array.isArray(tasks) || tasks.length === 0) return [];
  if (outerSignal?.aborted) throw makeAbortError(outerSignal);

  const stageController = new AbortController();
  const stageSignal = outerSignal
    ? AbortSignal.any([stageController.signal, outerSignal])
    : stageController.signal;

  return await new Promise((resolve, reject) => {
    let pending = tasks.length;
    let settled = false;
    let anyResolvedEmpty = false;
    let lastErr = null;

    const finishResolve = (rows) => {
      if (settled) return;
      settled = true;
      stageController.abort(new Error('firstNonEmpty winner resolved'));
      resolve(rows);
    };

    const finishReject = (err) => {
      if (settled) return;
      settled = true;
      stageController.abort(err);
      reject(err);
    };

    for (const fn of tasks) {
      Promise.resolve()
        .then(() => fn(stageSignal))
        .then((rows) => {
          if (settled) return;
          if (Array.isArray(rows) && rows.length > 0) {
            finishResolve(rows);
            return;
          }
          anyResolvedEmpty = true;
          if (--pending === 0) {
            finishResolve([]);
          }
        })
        .catch((e) => {
          if (settled) return;
          lastErr = e;
          if (--pending === 0) {
            if (outerSignal?.aborted) finishReject(makeAbortError(outerSignal));
            else if (anyResolvedEmpty) finishResolve([]);
            else if (lastErr) finishReject(lastErr);
            else finishResolve([]);
          }
        });
    }
  });
}

/**
 * 底层执行联网搜索：
 * 1) 并行请求 DuckDuckGo（HTML / Lite / Instant API，3.5s 竞速），任一命中即刻返回并中止其余慢请求；
 * 2) 若当前网络节点对 DDG 全超时/空结果，立即并行降级至 cn.bing.com / www.bing.com / Wikipedia。
 */
async function doFetchDuckDuckGo(cleanQuery, maxCount, signal) {
  const ddgTasks = [
    async (stageSignal) => {
      const html = await fetchEngineText(
        `https://html.duckduckgo.com/html/?q=${encodeURIComponent(cleanQuery)}`,
        { headers: { accept: 'text/html' }, timeoutMs: 3500, signal: stageSignal },
      );
      return parseDdgHtml(html, maxCount, 'duckduckgo');
    },
    async (stageSignal) => {
      const html = await fetchEngineText(
        'https://lite.duckduckgo.com/lite/',
        {
          method: 'POST',
          body: `q=${encodeURIComponent(cleanQuery)}`,
          headers: { 'content-type': 'application/x-www-form-urlencoded', accept: 'text/html' },
          timeoutMs: 3500,
          signal: stageSignal,
        },
      );
      return parseDdgLite(html, maxCount);
    },
    async (stageSignal) => {
      const raw = await fetchEngineText(
        `https://api.duckduckgo.com/?q=${encodeURIComponent(cleanQuery)}&format=json&no_html=1&skip_disambig=1`,
        { headers: { accept: 'application/json' }, timeoutMs: 3000, signal: stageSignal },
      );
      return parseDdgInstant(raw, maxCount);
    },
  ];

  try {
    const ddgRes = await firstNonEmpty(ddgTasks, signal);
    if (ddgRes.length > 0) return ddgRes;
  } catch (e) {
    if (signal?.aborted) throw makeAbortError(signal);
  }

  const fallbackTasks = [
    async (stageSignal) => {
      const html = await fetchEngineText(
        `https://cn.bing.com/search?q=${encodeURIComponent(cleanQuery)}`,
        { headers: { accept: 'text/html' }, timeoutMs: 6500, signal: stageSignal },
      );
      return parseBingHtml(html, maxCount);
    },
    async (stageSignal) => {
      const html = await fetchEngineText(
        `https://www.bing.com/search?q=${encodeURIComponent(cleanQuery)}&setlang=zh-CN`,
        { headers: { accept: 'text/html' }, timeoutMs: 6500, signal: stageSignal },
      );
      return parseBingHtml(html, maxCount);
    },
    async (stageSignal) => {
      const wikiHost = /[\u4e00-\u9fff]/.test(cleanQuery) ? 'zh.wikipedia.org' : 'en.wikipedia.org';
      const raw = await fetchEngineText(
        `https://${wikiHost}/w/api.php?action=opensearch&search=${encodeURIComponent(cleanQuery)}&limit=${maxCount}&format=json`,
        {
          headers: {
            accept: 'application/json',
            'user-agent': 'DouyinConsoleProxy/1.0 (https://localhost; web-search)',
          },
          timeoutMs: 6500,
          signal: stageSignal,
        },
      );
      return parseWikiOpenSearch(raw, maxCount);
    },
  ];

  try {
    return await firstNonEmpty(fallbackTasks, signal);
  } catch (e) {
    if (signal?.aborted) throw makeAbortError(signal);
    return [];
  }
}

/**
 * 免费 DuckDuckGo（含自动降级）网页搜索
 */
export async function searchDuckDuckGo(query, count = 10, signal) {
  if (!query || typeof query !== 'string' || !query.trim()) {
    return [];
  }
  const cleanQuery = query.trim();
  const maxCount = Math.max(1, Math.min(Number.isFinite(count) ? Math.floor(count) : 10, 50));
  const cacheKey = `${cleanQuery.toLowerCase()}:${maxCount}`;

  const cached = SEARCH_CACHE.get(cacheKey);
  if (cached) {
    if (Date.now() < cached.expiresAt) {
      SEARCH_CACHE.delete(cacheKey);
      SEARCH_CACHE.set(cacheKey, cached);
      return cached.results;
    }
    SEARCH_CACHE.delete(cacheKey);
  }

  if (IN_FLIGHT_SEARCHES.has(cacheKey)) {
    return joinInFlight(IN_FLIGHT_SEARCHES.get(cacheKey), signal);
  }

  if (signal?.aborted) {
    return Promise.reject(makeAbortError(signal));
  }

  const controller = new AbortController();
  const flight = { controller, totalWaiters: 0, abortableWaiters: 0, settled: false, promise: null };
  flight.promise = (async () => {
    try {
      let results = await doFetchDuckDuckGo(cleanQuery, maxCount, controller.signal);

      if ((!results || !results.length) && /["'+\\-]/i.test(cleanQuery)) {
        const simplified = cleanQuery.replace(/["'+\\-]/g, ' ').replace(/\s+/g, ' ').trim();
        if (simplified && simplified !== cleanQuery) {
          try {
            results = await doFetchDuckDuckGo(simplified, maxCount, controller.signal);
          } catch {}
        }
      }

      if (Array.isArray(results) && results.length > 0) {
        if (SEARCH_CACHE.has(cacheKey)) SEARCH_CACHE.delete(cacheKey);
        SEARCH_CACHE.set(cacheKey, {
          results,
          expiresAt: Date.now() + SEARCH_CACHE_TTL,
        });
        while (SEARCH_CACHE.size > MAX_SEARCH_CACHE) {
          SEARCH_CACHE.delete(SEARCH_CACHE.keys().next().value);
        }
      }
      return results;
    } finally {
      flight.settled = true;
      IN_FLIGHT_SEARCHES.delete(cacheKey);
    }
  })();

  IN_FLIGHT_SEARCHES.set(cacheKey, flight);
  return joinInFlight(flight, signal);
}

/**
 * 校验公网抓取目标 URL（严格 SSRF 防护 + 兼容本机 Clash TUN 对公网域名返回的 Fake-IP）
 */
async function assertSafePublicUrl(targetUrl) {
  const u = publicURL(targetUrl);
  const host = u.hostname.replace(/^\[|\]$/g, '').replace(/\.$/, '').toLowerCase();
  // 字面 IP 已在 publicURL() 中严格拦截（含 127.x / 10.x / 169.254.x / 198.18.x / ::1 等）
  if (isIP(host)) return u;
  const rows = await lookup(host, { all: true, verbatim: true });
  if (!rows.length) {
    throw Object.assign(new Error('域名无法解析'), { status: 400 });
  }
  const hasRealPrivate = rows.some((r) => !isPublicIP(r.address) && !isFakeIpOnly(r.address));
  if (hasRealPrivate) {
    throw Object.assign(new Error('域名解析到内网/保留地址，已拦截'), { status: 403 });
  }
  return u;
}

/**
 * 免费公网网页抓取（内置 5 分钟 TTL 缓存 + 严格 SSRF 校验 + 代理/TUN 适配）
 */
export async function fetchWebContent(targetUrl, signal) {
  if (!targetUrl || typeof targetUrl !== 'string' || !targetUrl.trim()) {
    const err = new Error('url is required');
    err.status = 400;
    throw err;
  }
  const cleanUrl = targetUrl.trim();

  const cached = FETCH_CACHE.get(cleanUrl);
  if (cached) {
    if (Date.now() < cached.expiresAt) {
      FETCH_CACHE.delete(cleanUrl);
      FETCH_CACHE.set(cleanUrl, cached);
      return cached.content;
    }
    FETCH_CACHE.delete(cleanUrl);
  }

  let current = await assertSafePublicUrl(cleanUrl);
  const dispatcher = getSharedDispatcher();
  let html = '';
  for (let hop = 0; hop < 5; hop++) {
    const res = await undiciFetch(current.toString(), {
      dispatcher,
      redirect: 'manual',
      signal: combineSignal(15000, signal),
      headers: {
        accept: 'text/html,text/plain;q=0.9,*/*;q=0.5',
        'user-agent': BROWSER_UA,
      },
    });
    if ([301, 302, 303, 307, 308].includes(res.status)) {
      const loc = res.headers.get('location');
      if (!loc) throw Object.assign(new Error('重定向缺少 Location'), { status: 502 });
      current = await assertSafePublicUrl(new URL(loc, current).toString());
      continue;
    }
    if (!res.ok) {
      throw Object.assign(new Error(`目标网页返回 HTTP ${res.status}`), { status: res.status >= 400 ? res.status : 502 });
    }
    const buf = Buffer.from(await res.arrayBuffer());
    if (buf.length > 2 * 1024 * 1024) {
      html = buf.subarray(0, 2 * 1024 * 1024).toString('utf8');
    } else {
      html = buf.toString('utf8');
    }
    break;
  }

  const text = html
    .replace(/<script[\s\S]*?<\/script>/gi, '')
    .replace(/<style[\s\S]*?<\/style>/gi, '')
    .replace(/<!--[\s\S]*?-->/g, '')
    .replace(/<[^>]+>/g, ' ')
    .replace(/\s{2,}/g, ' ')
    .trim();
  const content = text.slice(0, 50000);

  if (FETCH_CACHE.has(cleanUrl)) FETCH_CACHE.delete(cleanUrl);
  FETCH_CACHE.set(cleanUrl, {
    content,
    expiresAt: Date.now() + FETCH_CACHE_TTL,
  });
  while (FETCH_CACHE.size > MAX_FETCH_CACHE) {
    FETCH_CACHE.delete(FETCH_CACHE.keys().next().value);
  }

  return content;
}
