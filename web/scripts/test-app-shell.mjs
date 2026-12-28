#!/usr/bin/env node
// Offline contracts for the real shell modules. No app/API/browser is started.
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { createRequire } from 'node:module'
import { fileURLToPath } from 'node:url'
import { runInNewContext } from 'node:vm'
import test from 'node:test'
import * as React from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import ts from 'typescript'

const require = createRequire(import.meta.url)
const sourceRoot = new URL('../src/', import.meta.url)

// Transpile in memory so TSX contracts require no test framework, emitted files,
// or imports of API modules. Unexpected dependencies fail closed.
function loadSource(relativePath, dependencies = {}) {
  const file = new URL(relativePath, sourceRoot)
  const { outputText } = ts.transpileModule(readFileSync(file, 'utf8'), {
    compilerOptions: {
      jsx: ts.JsxEmit.ReactJSX,
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2022,
    },
  })
  const exports = {}
  runInNewContext(outputText, {
    exports,
    URLSearchParams,
    require(id) {
      if (Object.hasOwn(dependencies, id)) return dependencies[id]
      if (id === 'react' || id === 'react/jsx-runtime') return require(id)
      throw new Error(`Unexpected dependency in offline shell test: ${id}`)
    },
  }, { filename: fileURLToPath(file) })
  return exports
}

function Navigate() { return null }
function PlaceholderPage() { return null }
const activity = loadSource('app/PageActivityContext.tsx')
const keepAliveLru = loadSource('lib/keepAliveLru.ts')
const keepAlivePin = loadSource('app/keepAlivePin.ts')
const chromeDict = loadSource('i18n/chrome.ts', { '../i18n': { dict: (zh, en) => ({ zh, en }) } }).CHROME_DICT
const i18nStub = {
  getLang: () => 'zh',
  hasKey: (k) => Object.hasOwn(chromeDict.zh, k),
  t: (k, _values, fallback) => chromeDict.zh[k] ?? fallback ?? k,
}
const registry = loadSource('lib/pluginRegistry.ts', {
  '../i18n': i18nStub,
  './pluginI18n': { pluginDisplayName: (meta) => meta?.name || meta?.plugin_id || '' },
})
const navigation = loadSource('app/navigation.tsx', {
  'react-router-dom': { Navigate },
  '../lib/lazyRetry': { lazyWithRetry: () => PlaceholderPage },
  '../i18n': i18nStub,
  '../PlatformContext': { platformDisplayName: (m) => m?.name || '' },
  '../lib/pluginRegistry': registry,
  '../pages/Login': { default: PlaceholderPage },
  '../components/Icons': new Proxy({}, { get: () => PlaceholderPage }),
})
const { PageActivityProvider: Provider, usePageActive } = activity
const flatten = groups => groups.flatMap(group => group.items)
const paths = items => Array.from(items, item => item.to)
const allStaticPages = [
  ...flatten(navigation.USER_NAV), ...flatten(navigation.PERSONAL_NAV),
  ...flatten(navigation.ADMIN_PANEL_NAV), ...flatten(navigation.SYSTEM_NAV),
  ...navigation.LEGACY_ROUTES,
]

// Only React hook scheduling is simulated for KeepAlivePages. Production routing,
// scope classification, permission checks, aliases, elements and keys are used.
// This checks rendered/cache contracts, not browser reconciliation or effects.
function cacheHarness({ authenticated = true, admin = false, features = [], status = null } = {}) {
  let mounted = {}, effects = [], pathname = '/dashboard', search = '', scope = 'account-A'
  const plugins = navigation.buildPluginPages(registry.pluginRoutes([], 'douyin'))
  const KeepAlivePages = loadSource('app/KeepAlivePages.tsx', {
    react: {
      ...React,
      useMemo: fn => fn(),
      useState: () => [mounted, update => { mounted = update(mounted) }],
      useEffect: fn => effects.push(fn),
    },
    'react-router-dom': { Navigate, useLocation: () => ({ pathname, search }) },
    '../AuthContext': { useAuth: () => ({ isAuthenticated: authenticated }) },
    '../hooks/usePermissions': { usePermissions: () => ({ isAdmin: admin, can: name => features.includes(name) }) },
    '../i18n': { ...i18nStub, useLang: () => ['zh', () => {}] },
    '../lib/pluginRegistry': registry,
    '../lib/keepAliveLru': keepAliveLru,
    './keepAlivePin': keepAlivePin,
    './navigation': navigation,
    './PageActivityContext': activity,
  }).default
  return (path, options = {}) => {
    pathname = path
    search = options.search ?? ''
    scope = options.scope ?? scope
    effects = []
    const props = { scope, pluginItems: plugins, pluginStatus: status }
    KeepAlivePages(props)
    effects.forEach(effect => effect())
    effects = []
    const tree = KeepAlivePages(props)
    const [rendered, redirect] = tree.props.children
    return { slots: rendered.filter(Boolean), redirect, mounted: { ...mounted } }
  }
}
const slot = (view, key) => view.slots.find(item => item.key === key)
const active = item => item.props.children.props.active

test('activity defaults true and nested providers cannot reactivate a hidden ancestor', () => {
  function Probe() { return React.createElement('span', null, String(usePageActive())) }
  const probe = React.createElement(Probe)
  assert.equal(renderToStaticMarkup(probe), '<span>true</span>')
  for (const outer of [false, true]) {
    assert.equal(renderToStaticMarkup(React.createElement(Provider, { active: outer }, probe)), `<span>${outer}</span>`)
    for (const inner of [false, true]) {
      const nested = React.createElement(Provider, { active: outer }, React.createElement(Provider, { active: inner }, probe))
      assert.equal(renderToStaticMarkup(nested), `<span>${outer && inner}</span>`)
    }
  }
})

test('static route inventory and every legacy redirect remain explicit', () => {
  assert.deepEqual([navigation.USER_NAV, navigation.PERSONAL_NAV, navigation.ADMIN_PANEL_NAV, navigation.SYSTEM_NAV].map(groups => flatten(groups).length), [4, 5, 4, 3])
  assert.equal(navigation.LEGACY_ROUTES.length, 28)
  assert.equal(new Set(paths(allStaticPages)).size, 44)
  const aliases = Object.fromEntries(navigation.LEGACY_ROUTES.filter(page => page.el.type === Navigate).map(page => [page.to, page.el.props.to]))
  assert.deepEqual(aliases, {
    '/accounts': '/user/accounts', '/admin/plugins': '/plugins',
    '/user/deepseek': '/plugins/ai.proxy.hub?tab=deepseek',
    '/discover': '/plugins/commerce.insights.suite?tab=discover',
    '/live': '/plugins/live.ops.suite?tab=monitor',
    '/rooms': '/plugins/live.ops.suite?tab=monitor',
    '/recordings': '/plugins/live.ops.suite?tab=recorder',
    '/analytics': '/plugins/commerce.insights.suite?tab=analytics',
    '/live-rank': '/plugins/live.ops.suite?tab=rank', '/rank': '/plugins/live.ops.suite?tab=rank',
    '/comment-ai': '/plugins/douyin.engagement.suite?tab=comment',
    '/leads': '/plugins/growth.outbound.suite?tab=radar',
    '/outbound': '/plugins/growth.outbound.suite?tab=outbound',
    '/ai': '/plugins/commerce.insights.suite?tab=reports',
  })
})

test('navigation respects guests, features, platform and installed plugin visibility', () => {
  const build = overrides => flatten(navigation.buildCreatorNavigation({
    can: () => false, routes: [], isAuthenticated: true, activePlatform: 'douyin', ...overrides,
  }))
  assert.deepEqual(paths(build({ isAuthenticated: false })), ['/dashboard', '/content'])
  assert.deepEqual(paths(build({})), ['/dashboard', '/content', '/plugins'])
  assert.deepEqual(paths(build({ can: () => true })), ['/dashboard', '/content', '/interaction', '/plugins'])
  assert.deepEqual(paths(build({ activePlatform: 'xiaohongshu', can: () => true })), ['/dashboard', '/platform-hub', '/plugins'])
  const routes = registry.pluginRoutes([{ plugin_id: 'ai.proxy.hub', name: 'Gateway', enabled: false, platform: 'global' }], 'xiaohongshu')
  const plugins = build({ routes }).find(item => item.to === '/plugins')
  assert.deepEqual(paths(plugins.subItems), ['/plugins/ai.proxy.hub'])
  assert.ok(plugins.subItems[0].label.includes('停用'))
  assert.ok(routes.every(route => !['live.ops.suite', 'commerce.insights.suite', 'growth.outbound.suite'].includes(route.canonicalId)))
  const personal = flatten(navigation.buildPersonalNavigation(
    [{ platform_id: 'douyin', name: 'Douyin' }, { platform_id: 'xiaohongshu', name: 'XHS' }],
    [{}, { platform: 'DOUYIN' }, { platform: 'xiaohongshu' }],
  )).find(item => item.to === '/user/accounts')
  assert.deepEqual(Array.from(personal.subItems, item => item.badge), [2, 1])
  for (const [path, expected] of [['/user/accounts/douyin', 'personal'], ['/admin/users', 'admin'], ['/admin/plugins', 'system'], ['/plugins/ai.proxy.hub', 'creator']]) {
    assert.equal(navigation.getPortalMode(path), expected)
  }
})

test('cache mounts visited pages only, preserves shared state, and scopes account pages', () => {
  const visit = cacheHarness()
  assert.equal(visit('/content').slots.length, 1)
  let view = visit('/dashboard')
  assert.equal(view.slots.length, 2)
  assert.equal(active(slot(view, 'shared:/content')), false)
  assert.equal(active(slot(view, 'account-A:/dashboard')), true)
  visit('/plugins/ai.proxy.hub')
  visit('/plugins/commerce.insights.suite')
  view = visit('/plugins/commerce.insights.suite', { scope: 'account-B' })
  assert.ok(slot(view, 'shared:/content'))
  assert.ok(slot(view, 'shared:/plugins/ai.proxy.hub'))
  assert.ok(!slot(view, 'account-A:/dashboard'))
  assert.ok(!Object.values(view.mounted).includes('account-A'))
  assert.equal(active(slot(view, 'account-B:/plugins/commerce.insights.suite')), true)
  view = visit('/user/accounts/xiaohongshu')
  assert.equal(active(slot(view, 'shared:/user/accounts')), true)
  view = visit('/accounts')
  assert.ok(view.slots.every(item => !active(item)))
  assert.equal(view.redirect.props.children.props.to, '/user/accounts')
  assert.ok(!Object.hasOwn(view.mounted, '/accounts'))
})

test('plugin aliases preserve queries and existing tab, with catalog and unknown fallbacks', () => {
  const visit = cacheHarness()
  let view = visit('/plugins/creator-insights', { search: '?q=keep' })
  assert.equal(view.redirect.props.to.pathname, '/plugins/commerce.insights.suite')
  assert.equal(view.redirect.props.to.search, 'q=keep&tab=creator')
  view = visit('/plugins/creator-insights', { search: '?tab=reports&q=keep' })
  assert.equal(view.redirect.props.to.search, 'tab=reports&q=keep')
  assert.equal(visit('/plugins/unknown').redirect.props.to, '/plugins')
  assert.equal(visit('/unknown').redirect.props.to, '/dashboard')
  const loading = React.createElement('span', null, 'catalog pending')
  assert.equal(cacheHarness({ status: loading })('/plugins/creator-insights').redirect, loading)
})

test('permissions gate direct routes as well as aliases without mounting denied pages', () => {
  const denied = cacheHarness()
  for (const path of ['/live', '/rooms', '/recordings', '/analytics', '/interaction', '/im', '/comment-ai', '/assistant', '/ai', '/leads', '/outbound', '/admin/users', '/settings', '/capability', '/alerts']) {
    const view = denied(path)
    assert.equal(view.redirect.props.to, '/dashboard', path)
    assert.equal(view.slots.length, 0, path)
  }
  const guest = cacheHarness({ authenticated: false })
  assert.equal(guest('/content').redirect, null)
  assert.equal(guest('/plugins').redirect.props.to, '/dashboard')
  assert.equal(cacheHarness({ features: ['live_monitor'] })('/live').redirect.props.children.props.to, '/plugins/live.ops.suite?tab=monitor')
  assert.equal(cacheHarness({ features: ['ai_copywriting'] })('/interaction').redirect, null)
  assert.equal(cacheHarness({ admin: true })('/admin/users').redirect, null)
})

test('plugin suite routes enforce feature permissions and keep interactive pages alive across scope changes', () => {
  const denied = cacheHarness()
  for (const path of [
    '/plugins/growth.outbound.suite',
    '/plugins/lead.growth.radar',
    '/plugins/live.ops.suite',
    '/plugins/live-recorder',
    '/plugins/douyin.engagement.suite',
    '/plugins/comment-ai-bot',
  ]) {
    const view = denied(path)
    assert.equal(view.redirect.props.to, '/dashboard', path)
    assert.equal(view.slots.length, 0, path)
  }
  const permitted = cacheHarness({ features: ['live_monitor', 'im_bot', 'ai_copywriting'] })
  assert.equal(permitted('/live').redirect.props.children.props.to, '/plugins/live.ops.suite?tab=monitor')
  assert.equal(permitted('/interaction').redirect, null)
  assert.equal(permitted('/plugins/live.ops.suite').redirect, null)
  assert.equal(permitted('/plugins/growth.outbound.suite').redirect, null)
  assert.equal(permitted('/plugins/douyin.engagement.suite').redirect, null)
  const afterScopeChange = permitted('/dashboard', { scope: 'account-B' })
  assert.ok(slot(afterScopeChange, 'shared:/interaction'))
  assert.ok(slot(afterScopeChange, 'shared:/plugins/live.ops.suite'))
  assert.ok(slot(afterScopeChange, 'shared:/plugins/growth.outbound.suite'))
  assert.ok(slot(afterScopeChange, 'shared:/plugins/douyin.engagement.suite'))
})

test('shared multi-route pages mount a single canonical keep-alive slot without duplicates', () => {
  const visit = cacheHarness({ features: ['im_bot', 'ai_copywriting'] })
  for (const path of ['/user/profile', '/user/vip', '/user/accounts', '/user/accounts/douyin', '/user/audit', '/user/security', '/user/center']) {
    const view = visit(path)
    assert.equal(view.redirect, null, path)
    assert.equal(active(slot(view, 'shared:/user/accounts')), true, path)
  }
  assert.equal(Object.keys(visit('/user/profile').mounted).filter(k => k.startsWith('/user/')).length, 1)
  for (const path of ['/content', '/parse', '/user', '/library', '/me']) {
    const view = visit(path)
    assert.equal(view.redirect, null, path)
    assert.equal(active(slot(view, 'shared:/content')), true, path)
  }
  for (const path of ['/interaction', '/im', '/assistant']) {
    const view = visit(path)
    assert.equal(view.redirect, null, path)
    assert.equal(active(slot(view, 'shared:/interaction')), true, path)
  }
  const finalView = visit('/interaction')
  assert.equal(finalView.slots.length, 3)
})

test('KeepAlivePages LRU evicts oldest unpinned read-only pages while protecting pinned and core pages', () => {
  keepAlivePin.clearAllKeepAlivePins()
  const visit = cacheHarness({ admin: true })
  // Pin /admin/overview with two independent keys; releasing one keeps it pinned.
  keepAlivePin.pinKeepAlivePage('/admin/overview', 'task-a')
  keepAlivePin.pinKeepAlivePage('/admin/overview', 'task-b')
  assert.equal(keepAlivePin.isPagePinned('/admin/overview'), true)
  keepAlivePin.unpinKeepAlivePage('/admin/overview', 'task-a')
  assert.equal(keepAlivePin.isPagePinned('/admin/overview'), true)

  // Visit core protected pages + pinned page + > MAX_INACTIVE_PAGES read-only pages
  const sequence = [
    '/dashboard',
    '/content',
    '/admin/overview',
    '/admin/users',
    '/admin/accounts',
    '/admin/audit',
    '/admin/settings',
    '/admin/capability',
    '/admin/alerts',
    '/settings',
    '/capability',
    '/alerts',
    '/plugins',
    '/mall',
  ]
  let view
  for (const p of sequence) view = visit(p)

  // Core workbenches and pinned page must never be evicted
  assert.ok(Object.hasOwn(view.mounted, '/dashboard'))
  assert.ok(Object.hasOwn(view.mounted, '/content'))
  assert.ok(Object.hasOwn(view.mounted, '/admin/overview'))
  // Oldest unpinned non-protected page (/admin/users) should be evicted
  assert.ok(!Object.hasOwn(view.mounted, '/admin/users'))
  assert.ok(Object.hasOwn(view.mounted, '/mall'))

  keepAlivePin.unpinKeepAlivePage('/admin/overview', 'task-b')
  assert.equal(keepAlivePin.isPagePinned('/admin/overview'), false)
})
