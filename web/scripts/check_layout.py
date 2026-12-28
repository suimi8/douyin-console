"""Offline Chromium regressions against a built web bundle; no backend or browser profile.

Run after rebuilding console/static. Every HTTP request and WebSocket is intercepted.
The default runs all checks; --section is useful for diagnosing an older bundle, not
an alternative to the complete post-build regression run.
"""
from argparse import ArgumentParser
import json
from pathlib import Path
import re
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

ORIGIN = 'https://offline.invalid'
CREATOR = 'plugins/commerce.insights.suite?tab=creator'
LIVE = 'plugins/live.ops.suite?tab=monitor'
PAGES = ('dashboard', 'content', LIVE, 'interaction', 'plugins', 'user/accounts',
         'user/profile', 'admin/settings', CREATOR)
SIZES = [(1440, 900), (1024, 768), (821, 820), (768, 960), (390, 844), (320, 568), (812, 375)]
THEMES = ('light', 'dark')
LANGUAGES = ('zh', 'en')
LONG_USERNAME = 'Offline_Admin_' + 'LongUnbrokenUsername0123456789' * 4 + '_模拟超长用户名称'
ACCOUNT_LABELS = [f'测试工作台很长的本地模拟账号名称{i}' for i in (1, 2)]
# The existing replay regression is the only intentionally exercised POST. It is
# synthetic, with LLM use explicitly disabled, and is fulfilled locally as well.
REPLAY_REQUEST = ('POST', '/api/creator/ai/replay')
SECTIONS = ('layouts', 'behavior', 'accessibility')


def fixture(path):
    if path == '/api/auth/me':
        return {'user': {'username': LONG_USERNAME, 'id': 'demo', 'role': 'admin',
                         'created_at': 1700000000, 'vip_level': 2, 'is_active': True}}
    if path == '/api/accounts':
        return {'accounts': [{'account_id': str(i), 'label': f'测试工作台很长的本地模拟账号名称{i}',
                              'enabled': True, 'platform': 'douyin', 'is_default': i == 1} for i in (1, 2)]}
    if path == '/api/creator/ai/history':
        return {'history': {'items': [{'report_id': 'offline-1', 'created_at_ms': 1700000000000}]}}
    if path == '/api/creator/ai/history/offline-1':
        return {'record': {'report': {'overview': {'summary': 'Original sample'}}}}
    if path == '/api/creator/ai/replay':
        return {'analysis_id': 'offline-2', 'original_report_id': 'offline-1',
                'report': {'overview': {'summary': 'Replayed sample'}},
                'diff': {'metric_changes': [], 'conclusion_changes': []}}
    if path == '/api/plugins':
        return {'plugins': [
            {'plugin_id': 'commerce.insights.suite', 'name': '商业洞察',
             'enabled': True, 'state': 'enabled', 'manifest': {'platforms': ['douyin']}},
            {'plugin_id': 'live.ops.suite', 'name': '直播全能运维',
             'enabled': True, 'state': 'enabled', 'manifest': {'platforms': ['douyin']}},
        ]}
    if path == '/api/platforms':
        return {'platforms': [{'platform_id': key, 'name': name, 'status': 'active'}
                              for key, name in [('douyin', '抖音'), ('bilibili', '哔哩哔哩')]]}
    if path == '/api/library':
        return {'items': [], 'total': 0, 'filtered_total': 0, 'by_kind': {}}
    if path.endswith('/login_check'):
        return {'logged_in': True}
    return {'items': [], 'total': 0, 'stats': {}, 'features': [], 'rooms': []}


class OfflineSession:
    """A fresh nonpersistent context with deny-by-default network/write handling."""

    def __init__(self, browser, root, theme, lang='zh', screenshots=None):
        self.root = root
        self.theme = theme
        self.lang = lang
        self.screenshots = screenshots
        self.i18n_errors = []
        self.errors = []
        self.external_requests = []
        self.unexpected_writes = []
        self.replays = []
        self.context = browser.new_context(service_workers='block', reduced_motion='reduce',
                                           color_scheme=theme, viewport={'width': 1440, 'height': 900})
        self.context.route('**/*', self.intercept)
        self.context.route_web_socket('**/*', self.intercept_socket)
        self.context.add_init_script(f"""
            if (location.origin === {json.dumps(ORIGIN)}) {{
                localStorage.setItem('console.token', 'saas.mock');
                localStorage.setItem('console.theme', {json.dumps(theme)});
                localStorage.setItem('console.lang', {json.dumps(lang)});
            }}
        """)
        # Record all pages' uncaught exceptions/translation diagnostics, including popups.
        def observe(page):
            page.on('pageerror', lambda exc: self.errors.append(str(exc)))
            page.on('console', lambda message: self.i18n_errors.append(message.text)
                    if '[i18n] missing key:' in message.text else None)
        self.context.on('page', observe)
        self.page = self.context.new_page()

    def text(self, zh, en):
        return zh if self.lang == 'zh' else en

    def assert_localized(self):
        expect(self.page.locator('html')).to_have_attribute('lang', self.text('zh-CN', 'en'))
        text = self.page.locator('body').inner_text()
        assert '（文案缺失）' not in text and '(missing translation)' not in text, (self.lang, self.page.url, text)
        if self.lang == 'en':
            # User-entered account labels/usernames (including their derived avatar
            # initials) stay verbatim, as does the language switch target label.
            # They are fixture values, not UI leaks.
            for value in (LONG_USERNAME, *ACCOUNT_LABELS, *(label[:1] for label in ACCOUNT_LABELS), '中文'):
                text = text.replace(value, '')
            leaks = re.findall(r'[^\n]*[㐀-鿿][^\n]*', text)
            assert not leaks, (self.theme, self.lang, self.page.url, 'untranslated UI', leaks)

    def set_language(self, lang):
        if lang == self.lang:
            return
        button = self.page.locator('.lang-switch')
        if not button.is_visible():
            self.page.locator('.tools-toggle').click()
        button.click()
        self.lang = lang
        self.assert_localized()
        if self.page.locator('.tools-toggle').is_visible():
            self.page.keyboard.press('Escape')
        self.assert_clean()

    def intercept_socket(self, ws):
        if urlsplit(ws.url).netloc != 'offline.invalid':
            self.external_requests.append(('WS', ws.url))
        ws.close()

    def intercept(self, route):
        request = route.request
        url = urlsplit(request.url)
        if url.scheme != 'https' or url.netloc != 'offline.invalid':
            self.external_requests.append((request.method, request.url))
            return route.abort()
        if request.method not in ('GET', 'HEAD'):
            if (request.method, url.path) != REPLAY_REQUEST:
                self.unexpected_writes.append((request.method, request.url, request.post_data))
                return route.fulfill(status=405, json={'ok': False, 'error': 'Offline regression forbids writes'})
            self.replays.append(request.post_data_json)
        if url.path.startswith('/api/'):
            return route.fulfill(json={'ok': True, **fixture(url.path)})
        asset = (self.root / (url.path.lstrip('/') or 'index.html')).resolve()
        if not asset.is_relative_to(self.root) or not asset.is_file():
            return route.fulfill(status=404)
        mime = {'.js': 'text/javascript', '.css': 'text/css', '.html': 'text/html; charset=utf-8'}
        return route.fulfill(path=asset, content_type=mime.get(asset.suffix))

    def assert_clean(self):
        assert not self.errors, (self.theme, self.lang, 'uncaught page errors', self.errors)
        assert not self.i18n_errors, (self.theme, self.lang, 'missing translations', self.i18n_errors)
        assert not self.external_requests, (self.theme, 'external traffic attempted (blocked)', self.external_requests)
        assert not self.unexpected_writes, (self.theme, 'forbidden writes attempted (blocked)', self.unexpected_writes)
        assert all(body == {'report_id': 'offline-1', 'use_llm': False} for body in self.replays), self.replays

    def navigate(self, path, destination=None):
        """Hash-only navigation keeps React state; a reload would invalidate draft tests."""
        if not self.page.url.startswith(ORIGIN):
            self.page.goto(f'{ORIGIN}/#/{path}')
        else:
            self.page.evaluate('(hash) => { location.hash = hash }', f'#/{path}')
        expect(self.page).to_have_url(f'{ORIGIN}/#/{destination or path}')
        self.page.wait_for_load_state('networkidle')
        expect(self.page.locator('main')).to_be_visible()
        expect(self.page.locator('html')).to_have_attribute('data-theme', self.theme)
        # Let effects/hidden alias components run before verifying redirects stayed put.
        self.page.evaluate('() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))')
        expect(self.page).to_have_url(f'{ORIGIN}/#/{destination or path}')
        self.assert_localized()
        self.assert_clean()


def check_layouts(session):
    page = session.page
    # Preserve all original nine-page/seven-viewport assertions in each theme.
    for path in PAGES:
        session.navigate(path)
        expect(page.locator('.user-nav-pill-trigger')).to_contain_text(LONG_USERNAME)
        for width, height in SIZES:
            page.set_viewport_size({'width': width, 'height': height})
            overflow = page.evaluate('''() => Array.from(document.querySelectorAll('.app-topbar, main'))
                .filter(el => el.scrollWidth > el.clientWidth + 1 || el.getBoundingClientRect().bottom > innerHeight + 1)
                .map(el => [el.className, el.scrollWidth, el.clientWidth])''')
            assert not overflow, (session.theme, path, width, height, overflow)
            expect(page.locator('.user-nav-pill-trigger')).to_be_in_viewport(ratio=1)
            if width <= 820:
                nav_leak = page.evaluate('''() => {
                    const nav = document.getElementById('workspace-nav');
                    if (!nav || nav.closest('.app.nav-open')) return null;
                    const style = getComputedStyle(nav);
                    const rect = nav.getBoundingClientRect();
                    return (style.visibility !== 'hidden' && rect.right > 0.5)
                        ? { visibility: style.visibility, right: rect.right, transform: style.transform }
                        : null;
                }''')
                assert not nav_leak, (session.theme, path, width, height, 'closed mobile nav overlaps viewport', nav_leak)
            if session.screenshots and path in ('dashboard', 'admin/settings', CREATOR) and width in (1440, 390):
                name = path.split('?')[0].replace('/', '-')
                page.screenshot(path=str(session.screenshots / f'{session.lang}-{session.theme}-{name}-{width}.png'))
        session.assert_clean()
    print(f'{session.lang}/{session.theme}: {len(PAGES) * len(SIZES)} layouts with long username passed', flush=True)


def check_menus(session):
    page = session.page
    session.navigate(CREATOR)
    page.set_viewport_size({'width': 390, 'height': 844})
    for trigger, panel in [('.topbar-menu-toggle', '#workspace-nav'), ('.tools-toggle', '#topbar-tools-panel'),
                           ('.topbar-account button.account-switch-single', '.topbar-account [role="listbox"]'),
                           ('.user-nav-pill-trigger', '.user-nav-pill-trigger + div')]:
        button = page.locator(trigger)
        button.click()
        expect(page.locator(panel)).to_be_in_viewport(ratio=0.99)
        page.keyboard.press('Escape')
        expect(button).to_have_attribute('aria-expanded', 'false')
        expect(button).to_be_focused()
    session.assert_clean()


def check_history_and_scope(session):
    page = session.page
    session.navigate(CREATOR)
    history = page.locator('main details:visible').filter(has_text=session.text('最近的博主报告', 'Recent creator reports'))
    history.locator('summary').click()
    history.get_by_text('offline-1', exact=False).click()
    expect(history.get_by_text('Original sample')).to_be_visible()
    history.get_by_role('button', name=session.text('用原样本生成新模板报告', 'Generate a new template report from this sample')).click()
    expect(history.get_by_text('Replayed sample')).to_be_visible()
    assert len(session.replays) == 1, session.replays
    target = page.locator('main input[placeholder]:visible').first
    target.fill('synthetic-draft')

    # Keep selected report, replay, expanded details, and draft across plugin tabs.
    page.get_by_role('button', name=session.text('带货综合分析', 'Commerce Analytics'), exact=False).click()
    expect(page).to_have_url(f'{ORIGIN}/#/plugins/commerce.insights.suite?tab=analytics')
    expect(history).to_be_hidden()
    page.get_by_role('button', name=session.text('博主洞察', 'Creator Insights'), exact=False).click()
    expect(history.get_by_text('Original sample')).to_be_visible()
    expect(history.get_by_text('Replayed sample')).to_be_visible()
    expect(target).to_have_value('synthetic-draft')
    expect(history).to_have_attribute('open', '')

    # Other workspaces' ?tab values must not change the hidden plugin tab state.
    session.navigate('content?tab=library')
    expect(history).to_be_hidden()
    session.navigate(CREATOR)
    expect(history.get_by_text('Replayed sample')).to_be_visible()
    expect(target).to_have_value('synthetic-draft')
    assert len(session.replays) == 1, 'Switching tabs/pages must not replay reports again'

    # Custom AccountSwitcher popover + Rule 6 keep-alive across managed account switches.
    account_btn = page.locator('.topbar-account button.account-switch-single')
    account_list = page.locator('.topbar-account [role="listbox"]')
    account_btn.click()
    expect(account_list).to_be_visible()
    page.keyboard.press('Escape')
    expect(account_list).to_be_hidden()
    expect(account_btn).to_have_attribute('aria-expanded', 'false')

    account_btn.click()
    expect(account_list).to_be_visible()
    page.locator('.topbar-breadcrumb').click()
    expect(account_list).to_be_hidden()
    expect(account_btn).to_have_attribute('aria-expanded', 'false')

    account_btn.click()
    expect(account_list).to_be_visible()
    page.locator('.topbar-account [role="option"]').nth(1).click()
    expect(account_list).to_be_hidden()
    expect(account_btn).to_have_attribute('aria-expanded', 'false')
    expect(account_btn).to_contain_text('测试工作台很长的本地模拟账号名称2')

    # Rule 6: switching managed account must NOT unmount or wipe user drafts.
    expect(target).to_have_value('synthetic-draft')
    history = page.locator('main details:visible').filter(has_text=session.text('最近的博主报告', 'Recent creator reports'))
    expect(history).to_have_attribute('open', '')

    # Switching to a platform that doesn't support the Douyin-only plugin still leaves its route.
    page.locator('.topbar-platform select').select_option('bilibili')
    expect(page).not_to_have_url(f'{ORIGIN}/#/{CREATOR}')
    session.assert_clean()


def check_content_draft(session):
    page = session.page
    session.navigate('content?tab=parse')
    draft = page.locator('main textarea:visible').first
    value = 'synthetic parse draft — not submitted https://offline.invalid/sample/123'
    draft.fill(value)
    original_lang = session.lang
    session.set_language('en' if original_lang == 'zh' else 'zh')
    expect(draft).to_have_value(value)
    expect(page.locator('.studio-tabs-bar:visible')).to_contain_text(session.text('资料库', 'Library'))
    session.set_language(original_lang)
    expect(draft).to_have_value(value)
    tabs = page.locator('.studio-tabs-bar:visible')
    # Library is a read-only mount and also exposes the shared Tabs primitive.
    tabs.locator('button').filter(has_text=session.text('资料库', 'Library')).click()
    expect(page).to_have_url(f'{ORIGIN}/#/content?tab=library')
    expect(draft).to_be_hidden()
    tabs.locator('button').first.click()
    expect(page).to_have_url(f'{ORIGIN}/#/content?tab=parse')
    draft = page.locator('main textarea:visible').first
    expect(draft).to_have_value(value)
    session.navigate('dashboard')
    expect(draft).to_be_hidden()
    session.navigate(CREATOR)
    # Return without a query: the plugin's ?tab=creator must not reset this tab.
    session.navigate('content')
    expect(tabs.locator('button').first).to_have_class('studio-tab on')
    expect(page.locator('main textarea:visible').first).to_have_value(value)
    # Also retain a non-default active tab when a hidden workspace sees ?tab=... .
    tabs.locator('button').filter(has_text=session.text('资料库', 'Library')).click()
    session.navigate(CREATOR)
    session.navigate('content')
    expect(tabs.locator('button').filter(has_text=session.text('资料库', 'Library'))).to_have_class('studio-tab on')
    expect(page.locator('main .studio-content textarea').first).to_be_hidden()
    tabs.locator('button').first.click()
    expect(page.locator('main textarea:visible').first).to_have_value(value)
    session.assert_clean()


def check_redirects(session):
    redirects = (
        ('accounts', 'user/accounts'),
        ('admin/plugins', 'plugins'),
        ('live', LIVE),
        ('analytics', 'plugins/commerce.insights.suite?tab=analytics'),
        ('discover', 'plugins/commerce.insights.suite?tab=discover'),
        ('plugins/creator-insights', CREATOR),
        ('plugins/creator.insights?tab=analytics', 'plugins/commerce.insights.suite?tab=analytics'),
        ('plugins/commerce-insights-suite?tab=creator', CREATOR),
        ('plugins/offline-uninstalled', 'plugins'),
    )
    for old, canonical in redirects:
        session.navigate(old, canonical)
        # A kept-alive Navigate must not hijack later visits to another workspace.
        session.navigate('dashboard')
    session.assert_clean()


def check_tabs_keyboard(session):
    page = session.page
    session.navigate('content?tab=library')
    tablist = page.locator('main .tabs[role="tablist"]:visible')
    expect(tablist).to_have_count(1)
    tabs = tablist.get_by_role('tab')
    count = tabs.count()
    assert count >= 3, 'The library fixture must expose real shared Tabs'

    def selected(index):
        expect(tabs.nth(index)).to_be_focused()
        expect(tabs.nth(index)).to_have_attribute('aria-selected', 'true')
        expect(tablist.locator('[role="tab"][aria-selected="true"]')).to_have_count(1)

    # Tabs retains native buttons rather than introducing roving-arrow behavior.
    # Assert keyboard reachability/activation and exactly one selected tab.
    tabs.first.click()
    selected(0)
    page.keyboard.press('Tab')
    expect(tabs.nth(1)).to_be_focused()
    page.keyboard.press('Enter')
    selected(1)
    page.keyboard.press('Tab')
    expect(tabs.nth(2)).to_be_focused()
    page.keyboard.press('Space')
    selected(2)
    page.keyboard.press('Shift+Tab')
    expect(tabs.nth(1)).to_be_focused()
    page.keyboard.press('Enter')
    selected(1)
    session.assert_clean()


def check_modal_keyboard(session):
    page = session.page
    session.navigate(CREATOR)
    trigger = page.get_by_role('button', name=session.text('全局卸载', 'Uninstall Globally'), exact=True)
    for width, height in [(1440, 900), (390, 844)]:
        page.set_viewport_size({'width': width, 'height': height})
        # Open a real shared Confirm/Modal, but never confirm the destructive action.
        trigger.click()
        dialog = page.get_by_role('dialog', name=session.text('全局卸载插件 commerce.insights.suite',
                                                               'Globally Uninstall Plugin commerce.insights.suite'), exact=True)
        expect(dialog).to_be_visible()
        expect(dialog).to_have_attribute('aria-modal', 'true')
        expect(dialog).to_be_in_viewport(ratio=0.99)
        assert dialog.evaluate('(el) => el.contains(document.activeElement)'), 'Modal must take initial focus'
        close = dialog.get_by_role('button', name=session.text('关闭', 'Close'), exact=True)
        cancel = dialog.get_by_role('button', name=session.text('取消', 'Cancel'), exact=True)
        confirm = dialog.get_by_role('button', name=session.text('确认全局卸载', 'Confirm Global Uninstall'), exact=True)
        close.focus()
        page.keyboard.press('Shift+Tab')
        expect(confirm).to_be_focused()
        page.keyboard.press('Tab')
        expect(close).to_be_focused()
        page.keyboard.press('Tab')
        expect(cancel).to_be_focused()
        page.keyboard.press('Tab')
        expect(confirm).to_be_focused()
        page.keyboard.press('Tab')
        expect(close).to_be_focused()
        page.keyboard.press('Escape')
        expect(dialog).to_be_hidden()
        expect(trigger).to_be_focused()
        trigger.click()
        dialog.get_by_role('button', name=session.text('取消', 'Cancel'), exact=True).click()
        expect(dialog).to_be_hidden()
        expect(trigger).to_be_focused()
        session.assert_clean()

    # A kept-alive page's portal must stop trapping focus when that page hides.
    original_overflow = page.locator('body').evaluate('(el) => el.style.overflow')
    trigger.click()
    expect(page.get_by_role('dialog')).to_be_visible()
    session.navigate('dashboard')
    expect(page.get_by_role('dialog')).to_have_count(0)
    expect(page.locator('.modal-mask:visible')).to_have_count(0)
    expect(page.locator('main')).not_to_have_attribute('inert', '')
    expect(page.locator('body')).not_to_have_attribute('inert', '')
    page.wait_for_function('(before) => document.body.style.overflow === before', arg=original_overflow)
    user_button = page.locator('.user-nav-pill-trigger')
    user_button.focus()
    expect(user_button).to_be_focused()
    page.keyboard.press('Tab')
    assert not page.locator('body').evaluate('() => document.activeElement?.closest(".modal-mask")'), \
        'Hidden workspace modal must not retain the focus trap'
    session.assert_clean()


def check(root, channel, section='all', screenshots=None):
    assert (root / 'index.html').is_file(), f'Build the web app first: missing {root / "index.html"}'
    if screenshots:
        screenshots.mkdir(parents=True, exist_ok=True)
    print(f'Testing built assets in {root}; rebuild after source changes before the final run.', flush=True)
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel=channel)
        try:
            for lang in LANGUAGES:
                for theme in THEMES:
                    # Separate sections prevent scope checks or visited aliases from
                    # polluting the draft/accessibility initial conditions.
                    for selected in SECTIONS if section == 'all' else (section,):
                        session = OfflineSession(browser, root, theme, lang, screenshots)
                        try:
                            if selected == 'layouts':
                                check_layouts(session)
                                check_menus(session)
                            elif selected == 'behavior':
                                check_content_draft(session)
                                check_redirects(session)
                                check_history_and_scope(session)
                            else:
                                check_tabs_keyboard(session)
                                check_modal_keyboard(session)
                            session.assert_clean()
                            print(f'{lang}/{theme}: {selected} passed; no page errors, missing translations, '
                                  'external traffic, or forbidden writes', flush=True)
                        finally:
                            session.context.close()
        finally:
            browser.close()
    print('All requested offline regressions passed', flush=True)


if __name__ == '__main__':
    parser = ArgumentParser(description=__doc__)
    parser.add_argument('root', nargs='?', type=Path, default=Path(__file__).resolve().parents[2] / 'console/static')
    parser.add_argument('--channel', help='Installed browser channel (e.g. chrome) instead of bundled Chromium')
    parser.add_argument('--section', choices=('all', *SECTIONS), default='all',
                        help='Default: all checks, in both languages and themes')
    parser.add_argument('--screenshots', type=Path, help='Optional directory for representative local screenshots')
    args = parser.parse_args()
    check(args.root.resolve(), args.channel, args.section, args.screenshots.resolve() if args.screenshots else None)
