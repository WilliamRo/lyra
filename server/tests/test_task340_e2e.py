"""Task #340 Phase B: the boot shell paints and the first bootstrap read starts before app.js runs.

Chrome against the real server through the QA proxy. app.js is held at the proxy (headers sent, body
waiting), so the page is provably still on brand.js and the static shell when each check runs."""

import json
import os
from pathlib import Path
import sys
import time
import unittest

TESTS = Path(__file__).resolve().parent
for path in (TESTS.parent, TESTS, TESTS / 'js'):
  if str(path) not in sys.path:
    sys.path.insert(0, str(path))

import test_board_e2e as board
from cdp import Chrome
from e2e_helpers import hold

SHELL_UP = ("!!document.getElementById('boot-shell') && document.readyState !== 'loading'"
            " && typeof S === 'undefined'")   # app.js has not run: its top-level S does not exist yet
BOOTED = "typeof S !== 'undefined' && !!S.board && !$('main').hidden && !document.getElementById('boot-shell')"
SKEW_FETCH = """(() => {
  const real = window.fetch;
  window.fetch = function (input, init) {
    const url = String(typeof input === 'string' ? input : input.url);
    const p = real.apply(this, arguments);
    if (!url.startsWith('/api/v1/bootstrap') || typeof S !== 'undefined') return p;   // brand.js's read only
    return p.then(async (res) => {
      const h = new Headers(res.headers);
      h.set('X-Lyra-Build', 'skew0000');
      return new Response(await res.blob(), {status: res.status, statusText: res.statusText, headers: h});
    });
  };
})();"""


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task340BootShell(unittest.TestCase):
  board_click = board.WiredBoardTests.board_click

  def setUp(self):
    home = self.home = board.SeededBoard()
    self.addCleanup(home.close)
    home.seed()

  def page(self, width=1440, height=900, *, browser_auth=False, mobile=False):
    proxy = board.QAProxy(self.home, browser_auth=browser_auth)
    self.addCleanup(proxy.close)
    self.qa, self.base = proxy.qa, proxy.base
    c = Chrome().open_page(width, height, mobile=mobile)
    self.addCleanup(c.close)
    c.send('Network.enable', {})
    c.send('Network.setCacheDisabled', {'cacheDisabled': True})   # every load asks the proxy for app.js
    return c

  def held_load(self, c, path='/'):
    """Navigate with app.js held; return (gate, log index). Page.navigate is sent raw: load cannot fire."""
    with self.qa.lock:
      start = len(self.qa.log)
    gate = hold(self, self.qa, '/static/app.js', timeout=30)
    c.send('Page.navigate', {'url': self.base + path})
    self.assertTrue(gate.seen.wait(15), 'app.js was never requested')
    c.wait_for(SHELL_UP, timeout=10)
    return gate, start

  def entries(self, start, path):
    with self.qa.lock:
      return [dict(e) for e in self.qa.log[start:] if e['path'] == path]

  def wait_entry(self, start, path, done=False):
    until = time.monotonic() + 10
    while time.monotonic() < until:
      got = self.entries(start, path)
      if got and (not done or got[0]['status'] is not None):
        return got
      time.sleep(.02)
    self.fail(f'{path} never reached the proxy')

  def boot_auth_reads(self, start):
    """auth/me reads issued by this document's boot (after its bootstrap). The previous document's
    connection-lost check can still read auth/me while navigating away; that one starts earlier."""
    first = self.entries(start, '/api/v1/bootstrap')[0]['start']
    return [e for e in self.entries(start, '/api/v1/auth/me') if e['start'] > first]

  def rect(self, c, selector):
    return c.eval(f"(() => {{ const e = document.querySelector({json.dumps(selector)});"
                  " if (!e) return null; const r = e.getBoundingClientRect();"
                  " return {w: Math.round(r.width), h: Math.round(r.height), x: Math.round(r.left)}; })()")

  def visible(self, c, selector):
    r = self.rect(c, selector)
    return bool(r and r['w'] > 0 and r['h'] > 0)

  # --- signed in -------------------------------------------------------------------------------------------

  def test_owner_shell_and_single_bootstrap_while_app_js_is_held(self):
    c = self.page()
    c.navigate(self.base + '/')
    c.wait_for("typeof S !== 'undefined' && !!S.board", timeout=15)
    conv = self.home.task_conv
    c.eval(f"S.view.theme = 'dark'; saveView(); setSidebarWidth(420, true); setConvWidth(320, true);"
           f" openConv({conv}, {{user: true}}); true")
    c.wait_for(f"S.msgsConvId === {conv} && JSON.parse(localStorage.getItem('lyra.ui.v2.state')).selectedConvId === {conv}",
               timeout=10)
    gate, start = self.held_load(c)
    # The shell is painted in the stored theme and widths, and nothing interactive exists yet.
    self.assertEqual(c.eval("document.documentElement.dataset.theme"), 'dark')
    self.assertEqual(c.eval("document.documentElement.style.getPropertyValue('--sidebar-w')"), '420px')
    for sel in ('.boot-topbar', '.boot-sidebar', '.boot-conv-list', '.boot-thread'):
      self.assertTrue(self.visible(c, sel), sel)
    self.assertEqual(self.rect(c, '.boot-sidebar')['w'], 420)
    self.assertEqual(self.rect(c, '.boot-conv-list')['w'], 320)
    self.assertTrue(c.eval("document.getElementById('main').hidden && document.getElementById('login').hidden"))
    self.assertEqual(c.eval("document.querySelectorAll('#boot-shell button, #boot-shell input, #boot-shell a').length"), 0)
    # The bootstrap read already left the page, with the saved conversation, while app.js is still held.
    reads = self.wait_entry(start, '/api/v1/bootstrap')
    self.assertIn(f'conv_id={conv}', reads[0]['query'])
    self.assertTrue(c.eval("typeof S === 'undefined'"))
    gate.release.set()
    c.wait_for(BOOTED, timeout=15)
    c.wait_for(f"S.msgsConvId === {conv}", timeout=10)
    self.assertEqual(len(self.entries(start, '/api/v1/bootstrap')), 1)
    self.assertEqual(self.boot_auth_reads(start), [])
    self.assertIsNone(c.eval("document.documentElement.getAttribute('data-boot-sidebar')"))
    self.assertIsNone(c.eval("window.__lyraBootPreload"))
    self.assertTrue(c.eval("$('build-skew-banner').hidden"))
    self.assertEqual(c.console_problems(), [])

  def test_phone_shell_shows_only_the_chat_list(self):
    c = self.page(390, 844, mobile=True)
    gate, start = self.held_load(c)
    self.assertTrue(self.visible(c, '.boot-topbar'))
    self.assertTrue(self.visible(c, '.boot-conv-list'))
    self.assertFalse(self.visible(c, '.boot-sidebar'))
    self.assertFalse(self.visible(c, '.boot-thread'))
    self.assertLessEqual(c.eval("document.documentElement.scrollWidth"), 390)
    gate.release.set()
    c.wait_for(BOOTED, timeout=15)
    self.assertEqual(len(self.entries(start, '/api/v1/bootstrap')), 1)

  def test_preload_503_falls_back_without_signing_out(self):
    c = self.page()
    with self.qa.lock:
      start = len(self.qa.log)
    self.qa.fail_held('/api/v1/bootstrap', 503, method='GET').set()   # fail at once, no hold
    c.navigate(self.base + '/')
    c.wait_for(BOOTED, timeout=15)
    self.assertEqual([e['status'] for e in self.entries(start, '/api/v1/bootstrap')], [503])
    self.assertEqual(len(self.boot_auth_reads(start)), 1)
    self.assertTrue(c.eval("$('login').hidden"))
    self.assertEqual([e for e in c.console_problems() if '/api/v1/bootstrap' not in e], [])

  def test_preload_build_header_is_the_baseline_for_skew(self):
    c = self.page()
    c.send('Page.addScriptToEvaluateOnNewDocument', {'source': SKEW_FETCH})
    c.navigate(self.base + '/')
    c.wait_for(BOOTED, timeout=15)
    # The preload's build is the first one app.js observes, so the next ordinary response (real build)
    # reads as skew. Without the preload's header the real build would be the baseline and no banner shows.
    c.eval("api('GET', '/api/v1/auth/me').then(() => 0); true")
    c.wait_for("!$('build-skew-banner').hidden", timeout=10)

  # --- signed out and guest --------------------------------------------------------------------------------

  def test_signed_out_401_goes_straight_to_login(self):
    c = self.page(browser_auth=True)              # no cookie: the server answers 401
    gate, start = self.held_load(c)
    reads = self.wait_entry(start, '/api/v1/bootstrap', done=True)
    self.assertEqual(reads[0]['status'], 401)
    gate.release.set()
    c.wait_for("!$('login').hidden && !document.getElementById('boot-shell')", timeout=15)
    self.assertTrue(c.eval("$('main').hidden"))
    self.assertEqual(len(self.entries(start, '/api/v1/bootstrap')), 1)
    self.assertEqual(self.boot_auth_reads(start), [])
    self.assertEqual([e for e in c.console_problems() if not board.expected_login_401(e)], [])

  def test_guest_path_collapses_the_sidebar_and_sends_no_saved_ids(self):
    c = self.page()
    c.navigate(self.base + '/')
    c.wait_for("typeof S !== 'undefined' && !!S.board", timeout=15)
    conv = self.home.task_conv
    c.eval(f"openConv({conv}, {{user: true}}); true")
    c.wait_for(f"JSON.parse(localStorage.getItem('lyra.ui.v2.state')).selectedConvId === {conv}", timeout=10)
    gate, start = self.held_load(c, '/guest')
    self.assertEqual(c.eval("document.documentElement.getAttribute('data-boot-sidebar')"), 'collapsed')
    self.assertFalse(self.visible(c, '.boot-sidebar'))
    self.assertTrue(self.visible(c, '.boot-thread'))
    reads = self.wait_entry(start, '/api/v1/bootstrap')
    self.assertEqual(reads[0]['query'], 'compact=1')
    gate.release.set()
    c.wait_for("typeof S !== 'undefined' && !document.getElementById('boot-shell')", timeout=15)


  # --- review fixes: cross-tab identity (P1) and wide saved panes (P2) -------------------------------------

  def cross_tab_switch(self, width, height):
    self.home.seed_guests()
    mobile = width < 960
    c = self.page(width, height, browser_auth=True, mobile=mobile)
    tab_a = c.session
    c.navigate(self.base + '/')
    c.wait_for("!$('login').hidden", timeout=10)
    board.WiredBoardTests.board_signin(self, c, 'owner', guest=False)
    owner_ids = c.eval("S.convs.map((x) => x.id)")
    gate, start = self.held_load(c)                       # tab A reloads; its preload reads as the owner
    reads = self.wait_entry(start, '/api/v1/bootstrap', done=True)
    self.assertEqual(reads[0]['status'], 200)
    c.open_page(width, height, mobile=mobile)              # tab B: same browser context, same cookie jar
    c.send('Network.enable', {})
    c.send('Network.setCacheDisabled', {'cacheDisabled': True})   # never wait on tab A's held app.js cache entry
    c.navigate(self.base + '/')
    c.wait_for("typeof S !== 'undefined' && S.role === 'owner' && !!S.board", timeout=15)
    c.eval("signOut(); true")
    c.wait_for("!$('login').hidden", timeout=10)
    c.navigate(self.base + '/guest')
    c.wait_for("!$('login').hidden && document.activeElement.matches('#login-form input')", timeout=10)
    board.WiredBoardTests.board_signin(self, c, 'alice')  # the shared session is now Alice's
    alice_ids = c.eval("S.convs.map((x) => x.id)")
    dms = sorted(set(owner_ids) - set(alice_ids))
    self.assertTrue(dms, 'the owner has chats Alice must never see')
    c.session = tab_a
    with self.qa.lock:
      released = len(self.qa.log)
    gate.release.set()
    c.wait_for("typeof S !== 'undefined' && !!S.me && !document.getElementById('boot-shell')", timeout=15)
    time.sleep(.3)
    self.assertEqual(c.eval("S.me.username"), 'alice')
    leaked = c.eval(f"(() => {{ const ids = {json.dumps(dms)};"
                    " return ids.filter((id) => (S.convs || []).some((x) => x.id === id)"
                    " || !!document.querySelector(`.conv-row[data-conv-id=\"${id}\"]`)); })()")
    self.assertEqual(leaked, [])
    self.assertEqual(len(self.entries(released, '/api/v1/bootstrap')), 1)   # tab A discards its stale preload, reads fresh

  def test_cross_tab_guest_switch_discards_the_owner_preload_desktop(self):
    self.cross_tab_switch(1440, 900)

  def test_cross_tab_guest_switch_discards_the_owner_preload_phone(self):
    self.cross_tab_switch(390, 844)

  def test_wide_saved_panes_do_not_jump_at_1200(self):
    c = self.page(1200, 800)
    c.navigate(self.base + '/')
    c.wait_for("typeof S !== 'undefined' && !!S.board", timeout=15)
    gate = None
    c.eval("const k = 'lyra.ui.v2.state', v = JSON.parse(localStorage.getItem(k) || '{}');"
           " v.sidebarWidth = 560; v.convListWidth = 440; v.sidebarCollapsed = false; v.activeTab = 'chats';"
           " localStorage.setItem(k, JSON.stringify(v)); true")
    gate, start = self.held_load(c)
    self.assertEqual(c.eval("JSON.parse(localStorage.getItem('lyra.ui.v2.state')).sidebarWidth"), 560)
    shell = (self.rect(c, '.boot-sidebar'), self.rect(c, '.boot-conv-list'))
    gate.release.set()
    c.wait_for(BOOTED, timeout=15)
    c.eval("new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(() => r(1))))")
    live = (self.rect(c, '#pane-agents'), self.rect(c, '.conv-list-wrap'))
    for (s, l), name in zip(zip(shell, live), ('sidebar', 'conversation list')):
      self.assertLessEqual(abs((s['x'] + s['w']) - (l['x'] + l['w'])), 2, (name, shell, live))
    self.assertEqual(c.eval("document.documentElement.style.getPropertyValue('--conv-w')"), '')

  def test_guest_reload_keeps_its_own_list_width_not_the_owners(self):
    self.home.seed_guests()
    c = self.page(1440, 900, browser_auth=True)
    c.navigate(self.base + '/guest')
    c.wait_for("!$('login').hidden && document.activeElement.matches('#login-form input')", timeout=10)
    board.WiredBoardTests.board_signin(self, c, 'alice')
    c.eval("setConvWidth(260, true); true")                # Alice's own saved list width
    c.eval("const k = 'lyra.ui.v2.state', v = JSON.parse(localStorage.getItem(k) || '{}');"
           " v.convListWidth = 440; v.sidebarWidth = 560; localStorage.setItem(k, JSON.stringify(v)); true")   # the owner's
    gate, start = self.held_load(c, '/guest')
    shell = self.rect(c, '.boot-conv-list')
    self.assertEqual(c.eval("document.documentElement.getAttribute('data-boot-sidebar')"), 'collapsed')
    gate.release.set()
    c.wait_for("typeof S !== 'undefined' && S.role === 'guest' && !$('main').hidden && !document.getElementById('boot-shell')",
               timeout=15)
    c.eval("new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(() => r(1))))")
    live = self.rect(c, '.conv-list-wrap')
    self.assertEqual(live['w'], 260)
    self.assertLessEqual(abs((shell['x'] + shell['w']) - (live['x'] + live['w'])), 2, (shell, live))

if __name__ == '__main__':
  unittest.main()
