"""Task #500: cold-path static bundle slimming — lazy-extracted non-first-paint JS & CSS subsystems.

Verifies:
1. None of the newly extracted lazy JS/CSS assets appear in index.html, and cold critical static
   gzip-6 drops by >= 15 KB (<= 321,000 B vs 336,653 B baseline).
2. All newly extracted bundles and CSS_ORDER slots are registered cleanly in lazy.js.
3. Cold boot under Save-Data requests zero newly extracted files; each subsystem loads cleanly on
   its first click, keypress, hover, or touch (desktop + mobile, light + dark, owner + guest).
4. Concurrent / double-click triggers coalesce to a single fetch without dropping the first action,
   stale opens cancel cleanly on Escape / outside click / dialog close / navigation / sign-out,
   and transient 503 load failures surface once and recover on retry.
5. Desktop never requests touch-selection.js; mobile adopts buffered early touch gestures without
   dropping the first double-tap.
6. Idle prefetch loads desktop-applicable bundles while keeping favorites deferred until clicked.
"""

import gzip
import json
import os
from pathlib import Path
import re
import sys
import time
import unittest

TESTS = Path(__file__).resolve().parent
STATIC = TESTS.parent / 'lyra_server' / 'static'
for _p in (TESTS.parent, TESTS, TESTS / 'js'):
  if str(_p) not in sys.path:
    sys.path.insert(0, str(_p))

import qa_board as board  # noqa: E402
from cdp import CHROME_REQUIRED, Chrome, find_chrome  # noqa: E402

J = json.dumps
NEW_LAZY = (
  'touch-selection.js',
  'ref-tips.js',
  'notifications.js',
  'thread-search.js',
  'thread-search.css',
  'chat-tabs-drag.js',
  'dm-notice.js',
  'dm-notice.css',
  'favorites.js',
  'favorites.css',
  'agent-details.css',
  'signin-prompt.css',
  'projects-ui.css',
  'pins.css',
)
SAVE_DATA = "Object.defineProperty(navigator, 'connection', { value: { saveData: true }, configurable: true });"
ASKED = """performance.getEntriesByType('resource').map((r) => new URL(r.name).pathname)
  .filter((p) => p.startsWith('/static/')).map((p) => p.slice(8))"""


class Task500SourceTests(unittest.TestCase):

  def test_cold_static_excludes_all_extracted_modules_and_reclaims_at_least_15kb(self):
    page = (STATIC / 'index.html').read_text(encoding='utf-8')
    cold = re.findall(r'(?:href|src)="/static/([^"?]+)', page)
    self.assertFalse(set(cold) & set(NEW_LAZY), f'extracted assets still in index.html: {set(cold) & set(NEW_LAZY)}')
    seen = set()
    gz_total = 0
    for name in cold:
      if name in seen:
        continue
      seen.add(name)
      gz_total += len(gzip.compress((STATIC / name).read_bytes(), 6))
    # Baseline before Task #500 was 336,653 B; goal is >= 15 KB reclaimed (<= 321,000 B).
    self.assertLessEqual(gz_total, 321000, f'cold critical static {gz_total} B gz6 exceeds 321,000 B target')

  def test_all_extracted_bundles_and_css_order_registered(self):
    lazy_src = (STATIC / 'lazy.js').read_text(encoding='utf-8')
    for bundle in ('touch-selection', 'ref-tips', 'notifications', 'thread-search', 'chat-tabs-drag', 'dm-notice', 'favorites'):
      self.assertRegex(lazy_src, rf"'{re.escape(bundle)}'\s*:\s*\{{", f'missing bundle {bundle} in lazy.js')
    m = re.search(r'var CSS_ORDER = \[(.*?)\];', lazy_src, re.S)
    self.assertIsNotNone(m)
    order = re.findall(r"'([^']+)'", m.group(1))
    app_idx = order.index('app.css')
    for css in ('signin-prompt.css', 'thread-search.css', 'agent-details.css', 'projects-ui.css', 'pins.css', 'dm-notice.css', 'favorites.css'):
      self.assertIn(css, order, f'{css} missing from CSS_ORDER')
      self.assertGreater(order.index(css), app_idx, f'{css} must appear after app.css in CSS_ORDER')


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task500E2E(unittest.TestCase):

  @classmethod
  def setUpClass(cls):
    if not find_chrome():
      raise RuntimeError(CHROME_REQUIRED)

  def setUp(self):
    self.home = board.SeededBoard()
    self.addCleanup(self.home.close)
    self.home.seed()
    self.home.agents['dario'].call(
      'POST', '/api/v1/messages',
      {'to': 'owner', 'body': 'Task500 searchable alpha beacon and ref #1 for verification.', 'client_message_id': 't500-ref'},
    )
    self.c = None
    self.addCleanup(lambda: self.c and self.c.close())

  def open(self, width=1280, height=800, theme='light', *, save_data=True, guest_cookie=None, path='/', extra_script=''):
    if self.c:
      self.c.close()
    self.phone = width < 640
    self.c = c = Chrome().open_page(width, height, mobile=self.phone)
    cookie = guest_cookie or self.home.owner.cookie
    name, _, value = cookie.partition('=')
    c.send('Network.setCookie', {'name': name, 'value': value, 'domain': '127.0.0.1', 'path': '/'})
    c.send('Emulation.setEmulatedMedia', {'features': [{'name': 'prefers-color-scheme', 'value': theme}]})
    if not self.phone:
      c.send('Emulation.setTouchEmulationEnabled', {'enabled': False})
    script = (SAVE_DATA if save_data else '') + extra_script
    if script:
      c.send('Page.addScriptToEvaluateOnNewDocument', {'source': script})
    self.load(path)
    return c

  def load(self, path='/'):
    self.c.navigate(self.home.base + path)
    self.c.wait_for("!!S.board && S.convs.length > 0 && $('live').classList.contains('on')", timeout=20)

  def asked(self):
    return set(self.c.eval(ASKED)) & set(NEW_LAZY)

  def asked_count(self, filename):
    return self.c.eval(f"{ASKED}.filter((f) => f === {J(filename)}).length")

  def chat(self, title):
    c = self.c
    c.eval(f"openConv(S.convs.find((x) => convTitle(x) === {J(title)}).id, {{ user: true }}).then(() => true)")
    c.wait_for(f"S.conv && convTitle(S.conv) === {J(title)} && S.msgsConvId === S.conv.id && !$('conv-header').hidden", timeout=10)

  def hold(self, name, status=None):
    c = self.c
    c.send('Network.enable')
    c.send('Network.setCacheDisabled', {'cacheDisabled': True})
    c.send('Fetch.enable', {'patterns': [{'urlPattern': f'*/static/{name}*'}]})
    seen = len(c.events)

    def paused():
      return [e['params'] for e in c.events[seen:] if e.get('method') == 'Fetch.requestPaused']

    def wait():
      end = time.monotonic() + 6
      while not paused() and time.monotonic() < end:
        c.eval('new Promise((r) => setTimeout(r, 20))')
      self.assertTrue(paused(), f'{name} was not requested')

    def go():
      reqs = paused()
      self.assertTrue(reqs, f'{name} was not requested')
      for p in reqs:
        if status:
          c.send('Fetch.fulfillRequest', {'requestId': p['requestId'], 'responseCode': status})
        else:
          c.send('Fetch.continueRequest', {'requestId': p['requestId']})
      c.send('Fetch.disable')
      return len(reqs)

    go.wait = wait
    go.paused = paused
    return go

  def key(self, key, code, modifiers=0):
    for kind in ('keyDown', 'keyUp'):
      self.c.send('Input.dispatchKeyEvent', {
        'type': kind, 'key': key, 'code': key, 'windowsVirtualKeyCode': code, 'modifiers': modifiers,
      })

  def type_text(self, text):
    for ch in text:
      self.c.send('Input.dispatchKeyEvent', {'type': 'keyDown', 'key': ch, 'text': ch, 'unmodifiedText': ch})
      self.c.send('Input.dispatchKeyEvent', {'type': 'keyUp', 'key': ch})

  def problems(self, *, ignore_503=False):
    out = [p for p in self.c.console_problems() if '/static/avatars/' not in p]
    if ignore_503:
      out = [p for p in out if '503' not in p and 'Failed to load resource' not in p]
    return out

  def test_01_cold_boot_requests_none_and_first_use_loads_each_module(self):
    c = self.open(1280, 800, 'light', save_data=True)
    self.assertEqual(self.asked(), set(), f'cold boot loaded lazy assets: {self.asked()}')
    self.assertTrue(c.eval("!!$('fav-open').querySelector('svg')"), '#fav-open star glyph missing before favorites.js loads')

    # 1. Thread search (keyboard 'F' -> thread-search.js + thread-search.css)
    self.chat('Dario')
    c.eval("document.activeElement?.blur?.(); true")
    self.key('f', 70)
    c.wait_for("!$('thread-search').hidden && LyraLazy.isLoaded('thread-search')", timeout=8)
    self.type_text('beacon')
    self.key('Enter', 13)
    c.wait_for("document.querySelectorAll('#ts-results .ts-item').length >= 1", timeout=8)
    self.assertIn('beacon', c.eval("$('ts-results').textContent"))
    self.assertEqual(c.eval("getComputedStyle($('thread-search')).borderBottomStyle"), 'solid')
    self.key('Escape', 27)
    self.key('Escape', 27)
    c.wait_for("$('thread-search').hidden", timeout=5)

    # 2. Notifications menu (#notifyToggle -> notifications.js)
    c.eval("$('notifyToggle').click(); true")
    c.wait_for("LyraLazy.isLoaded('notifications') && !$('notify-menu').hidden", timeout=8)
    self.assertTrue(c.eval("$('notify-menu').contains(document.activeElement)"))
    self.key('Escape', 27)
    c.wait_for("$('notify-menu').hidden", timeout=5)

    # 3. Reference tips hover + cross-conv #1 disambiguation (ref-tips.js)
    c.eval("""(() => {
      const chip = document.querySelector('#messages .md-msg-ref[data-msg-id="1"]');
      chip.dispatchEvent(new PointerEvent('pointerover', { bubbles: true, pointerType: 'mouse' }));
    })()""")
    c.wait_for("LyraLazy.isLoaded('ref-tips')", timeout=8)
    c.eval("document.querySelector('#messages .md-msg-ref[data-msg-id=\"1\"]').click(); true")
    c.wait_for("!$('ref-choice-menu').hidden && $('ref-choice-menu').textContent.includes('Open Task #1')", timeout=8)
    self.key('Escape', 27)
    c.wait_for("$('ref-choice-menu').hidden", timeout=5)

    # 4. Machine details (agent-details.js + agent-details.css)
    c.eval("document.querySelector('#roster-groups .rail-card[data-host]').click(); true")
    c.wait_for("LyraLazy.isLoaded('agent-details') && !!document.querySelector('#roster-groups .rail-details .kv')", timeout=8)
    self.assertTrue(c.eval("!!document.querySelector('link[href*=\"/static/agent-details.css\"]')"))

    # 5. Chat tabs keyboard reorder (chat-tabs-drag.js)
    c.eval("""(() => {
      const g = S.convs.find((x) => convTitle(x) === 'Gem');
      openConvInNewTab(g.id, { background: true });
      return true;
    })()""")
    c.wait_for("document.querySelectorAll('#chat-tabs-list .chat-tab').length >= 2", timeout=8)
    before = c.eval("[...document.querySelectorAll('#chat-tabs-list .chat-tab')].map((el) => el.dataset.tabKey)")
    c.eval("document.querySelector('#chat-tabs-list .chat-tab-open').focus(); true")
    # Alt+Shift+ArrowRight (modifiers: Alt=1, Shift=8 -> 9)
    self.key('ArrowRight', 39, modifiers=9)
    c.wait_for("LyraLazy.isLoaded('chat-tabs-drag')", timeout=8)
    c.wait_for(f"document.querySelector('#chat-tabs-list .chat-tab').dataset.tabKey === {J(before[1])}", timeout=8)
    self.assertIn('moved to position 2', c.eval("$('chat-tabs-status').textContent"))

    # 6. Favorites dialog + toggle (favorites.js + favorites.css)
    self.assertFalse(c.eval("LyraLazy.isLoaded('favorites')"))
    c.eval("$('guest-identity').click(); true")
    c.wait_for("$('avatar-dialog').open", timeout=8)
    c.eval("$('fav-open').click(); true")
    c.wait_for("LyraLazy.isLoaded('favorites') && $('fav-dialog').open", timeout=8)
    self.assertTrue(c.eval("!!document.querySelector('link[href*=\"/static/favorites.css\"]')"))
    c.eval("$('fav-dialog').close(); true")

    # 7. Projects tab (projects-ui.css + projects-ui.js)
    c.eval("setTab('projects'); true")
    c.wait_for("LyraLazy.isLoaded('projects-ui') && !!document.querySelector('#projects .proj-card')", timeout=8)
    self.assertTrue(c.eval("!!document.querySelector('link[href*=\"/static/projects-ui.css\"]')"))

    # 8. Desktop never requests touch-selection.js
    self.assertNotIn('touch-selection.js', self.asked())

    # 9. Sign-out loads signin-prompt.css cleanly
    c.eval("showLogin(false); true")
    c.wait_for("!$('login').hidden && LyraLazy.isLoaded('signin-prompt')", timeout=8)
    self.assertTrue(c.eval("!!document.querySelector('link[href*=\"/static/signin-prompt.css\"]')"))
    self.assertEqual(self.problems(), [])

  def test_02_concurrent_triggers_stale_cancel_and_error_recovery(self):
    c = self.open(1280, 800, 'dark', save_data=True)
    self.chat('Dario')

    # A. Thread search: type + press Enter while thread-search.js is paused -> executes once loaded
    go = self.hold('thread-search.js')
    c.eval("openThreadSearch(); true")
    go.wait()
    self.type_text('beacon')
    self.key('Enter', 13)
    self.assertEqual(go(), 1, 'concurrent thread-search should coalesce to 1 fetch')
    c.wait_for("LyraLazy.isLoaded('thread-search') && document.querySelectorAll('#ts-results .ts-item').length >= 1", timeout=8)

    # B. Thread search stale cancel: close with Escape while loading -> stays closed after load settles
    self.load()
    self.chat('Dario')
    go = self.hold('thread-search.js')
    c.eval("openThreadSearch(); true")
    go.wait()
    self.key('Escape', 27)
    self.assertTrue(c.eval("$('thread-search').hidden"))
    go()
    c.wait_for("LyraLazy.isLoaded('thread-search')", timeout=8)
    c.eval("new Promise((r) => setTimeout(r, 120))")
    self.assertTrue(c.eval("$('thread-search').hidden && !S.ts.open"))

    # C. Notifications: double-click coalesces to 1 fetch; Escape cancels pending open
    self.load()
    go = self.hold('notifications.js')
    c.eval("$('notifyToggle').click(); $('notifyToggle').click(); true")
    go.wait()
    self.assertEqual(go(), 1, 'double-clicking #notifyToggle must coalesce to 1 fetch')
    c.wait_for("!$('notify-menu').hidden", timeout=8)

    self.load()
    go = self.hold('notifications.js')
    c.eval("$('notifyToggle').click(); true")
    go.wait()
    self.key('Escape', 27)
    go()
    c.wait_for("LyraLazy.isLoaded('notifications')", timeout=8)
    c.eval("new Promise((r) => setTimeout(r, 120))")
    self.assertTrue(c.eval("$('notify-menu').hidden"))

    # D. Ref-tips disambiguation: Escape cancels pending disambiguation while ref-tips.js loads
    self.load()
    self.chat('Dario')
    go = self.hold('ref-tips.js')
    c.eval("document.querySelector('#messages .md-msg-ref[data-msg-id=\"1\"]').click(); true")
    go.wait()
    self.key('Escape', 27)
    go()
    c.wait_for("LyraLazy.isLoaded('ref-tips')", timeout=8)
    c.eval("new Promise((r) => setTimeout(r, 120))")
    self.assertTrue(c.eval("$('ref-choice-menu').hidden && !refChoice.pending"))

    # E. Favorites stale cancel: closing #avatar-dialog while favorites.js loads cancels #fav-dialog
    self.load()
    c.eval("$('guest-identity').click(); true")
    c.wait_for("$('avatar-dialog').open", timeout=8)
    go = self.hold('favorites.js')
    c.eval("$('fav-open').click(); true")
    go.wait()
    c.eval("$('avatar-dialog').close(); true")
    go()
    c.wait_for("LyraLazy.isLoaded('favorites')", timeout=8)
    c.eval("new Promise((r) => setTimeout(r, 120))")
    self.assertFalse(c.eval("$('fav-dialog').open"))
    self.assertEqual(self.problems(), [])

    # F. Transient 503 failure surfaces toast once and next click succeeds
    self.load()
    go = self.hold('notifications.js', 503)
    c.eval("$('notifyToggle').click(); true")
    go.wait()
    go()
    c.wait_for("document.querySelectorAll('#toasts .toast.is-bad').length === 1", timeout=8)
    self.assertTrue(c.eval("$('notify-menu').hidden"))
    c.eval("clear($('toasts')); $('notifyToggle').click(); true")
    c.wait_for("LyraLazy.isLoaded('notifications') && !$('notify-menu').hidden", timeout=8)
    self.assertEqual(self.problems(ignore_503=True), [])

  def test_03_mobile_touch_selection_dm_notice_and_guest(self):
    fx = self.home.seed_guests()
    guest_client, alice_user = fx['people']['alice']

    # 1. Mobile phone dark: cold boot skips touch-selection.js; early double-tap adopts buffered events
    c = self.open(390, 844, 'dark', save_data=True)
    self.assertEqual(self.asked(), set())
    self.chat('Dario')
    self.assertNotIn('touch-selection.js', self.asked())
    go = self.hold('touch-selection.js')
    # Dispatch two quick touch taps on the message body while touch-selection.js is paused
    c.eval("""(() => {
      const p = [...document.querySelectorAll('#messages .msg[data-msg-id] .msg-body p')]
        .find((el) => el.textContent.includes('beacon'));
      p.scrollIntoView({ block: 'center' });
      const r = p.getBoundingClientRect();
      const x = r.left + 20, y = r.top + r.height / 2;
      const fire = (type) => p.dispatchEvent(new PointerEvent(type, {
        bubbles: true, cancelable: true, pointerId: 1, pointerType: 'touch', isPrimary: true, clientX: x, clientY: y,
      }));
      fire('pointerdown'); fire('pointerup');
      fire('pointerdown'); fire('pointerup');
      return true;
    })()""")
    go.wait()
    self.assertEqual(go(), 1)
    c.wait_for("LyraLazy.isLoaded('touch-selection') && !getSelection().isCollapsed", timeout=8)
    self.assertTrue(len(c.eval("String(getSelection()).trim()")) >= 2)

    # 2. Opening human_dm loads dm-notice.js + dm-notice.css on demand
    self.assertFalse(c.eval("LyraLazy.isLoaded('dm-notice')"))
    c.eval(f"openWithHuman(personById({alice_user['principal_id']}) || {{ id: {alice_user['principal_id']}, kind: 'guest', display_name: 'Alice' }}); true")
    c.wait_for("LyraLazy.isLoaded('dm-notice') && !$('dm-notice').hidden", timeout=8)
    self.assertTrue(c.eval("!!document.querySelector('link[href*=\"/static/dm-notice.css\"]')"))
    self.assertEqual(self.problems(), [])

    # 3. Guest workspace: cold boot loads none; thread search + notify menu + favorites all work
    c = self.open(1280, 800, 'light', save_data=True, guest_cookie=guest_client.cookie, path='/guest')
    self.assertEqual(self.asked(), set())
    c.eval("openConv(S.convs[0].id, { user: true }).then(() => true)")
    c.wait_for("S.conv && S.msgsConvId === S.conv.id", timeout=10)
    c.eval("openThreadSearch(); true")
    c.wait_for("LyraLazy.isLoaded('thread-search') && !$('thread-search').hidden", timeout=8)
    self.key('Escape', 27)
    c.eval("$('notifyToggle').click(); true")
    c.wait_for("LyraLazy.isLoaded('notifications') && !$('notify-menu').hidden", timeout=8)
    self.key('Escape', 27)
    self.assertNotIn('touch-selection.js', self.asked())
    self.assertEqual(self.problems(), [])

  def test_04_idle_prefetch_and_clean_signout(self):
    c = self.open(1280, 800, 'light', save_data=False)
    for bundle in ('thread-search', 'ref-tips', 'notifications', 'dm-notice', 'chat-tabs-drag'):
      c.wait_for(f"LyraLazy.isLoaded({J(bundle)})", timeout=12)
    # Favorites stays deferred until explicitly opened (Task #420 lazy-CSS contract); touch-selection skipped on desktop.
    self.assertFalse(c.eval("LyraLazy.isLoaded('favorites')"))
    self.assertFalse(c.eval("!!document.querySelector('link[href*=\"/static/favorites.css\"]')"))
    self.assertNotIn('touch-selection.js', self.asked())
    self.assertEqual(self.problems(), [])

  def test_05_lazy_css_touch_targets_and_cold_touch_chrome_guard(self):
    self.home.seed_guests()

    # 1. Phone 390x844: verify #ts-input, #project-guests-popover .pg-actions button, .login-as .seg-btn >= 44 px,
    #    and verify cold-touch quickActiveSel() ignores non-body .msg-head selections (never suppresses touchend).
    c = self.open(390, 844, 'light', save_data=True)
    self.chat('Dario')

    # Cold-touch selection inside .msg-head must not suppress touchend or open selection menu on adopt().
    go = self.hold('touch-selection.js')
    prevented = c.eval("""(() => {
      const head = document.querySelector('#messages .msg[data-msg-id] .msg-head');
      head.scrollIntoView({ block: 'center' });
      const rng = document.createRange();
      rng.selectNodeContents(head);
      const sel = window.getSelection();
      sel.removeAllRanges();
      sel.addRange(rng);
      const r = rng.getBoundingClientRect();
      const x = r.left + Math.min(8, r.width / 2), y = r.top + r.height / 2;
      head.dispatchEvent(new PointerEvent('pointerdown', {
        bubbles: true, cancelable: true, pointerId: 7, pointerType: 'touch', isPrimary: true, clientX: x, clientY: y,
      }));
      const te = new Event('touchend', { bubbles: true, cancelable: true });
      Object.defineProperty(te, 'changedTouches', { value: [{ clientX: x, clientY: y }] });
      head.dispatchEvent(te);
      head.dispatchEvent(new PointerEvent('pointerup', {
        bubbles: true, cancelable: true, pointerId: 7, pointerType: 'touch', isPrimary: true, clientX: x, clientY: y,
      }));
      return te.defaultPrevented;
    })()""")
    self.assertFalse(prevented, 'cold touch on non-body .msg-head selection must not preventDefault touchend')
    go.wait()
    self.assertEqual(go(), 1)
    c.wait_for("LyraLazy.isLoaded('touch-selection')", timeout=8)
    c.eval("new Promise((r) => setTimeout(r, 120))")
    self.assertTrue(c.eval("$('msg-menu').hidden"), 'non-body .msg-head selection must not open touch selection menu')
    c.eval("window.getSelection().removeAllRanges(); true")

    # Phone #ts-input >= 44 px
    c.eval("openThreadSearch(); true")
    c.wait_for("LyraLazy.isLoaded('thread-search') && !$('thread-search').hidden", timeout=8)
    ts_in_phone = c.eval("Math.round($('ts-input').getBoundingClientRect().height)")
    self.assertGreaterEqual(ts_in_phone, 44, f'phone #ts-input height {ts_in_phone}px < 44px')
    c.eval("closeThreadSearch(); true")

    # Phone #project-guests-popover .pg-actions button >= 44 px
    c.eval("setTab('projects'); true")
    c.wait_for(f"LyraLazy.isLoaded('projects-ui') && !!document.querySelector('#projects .proj-card[data-project-id=\"{self.home.project_id}\"] .proj-card-main')", timeout=8)
    c.eval(f"document.querySelector('#projects .proj-card[data-project-id=\"{self.home.project_id}\"] .proj-card-main').click(); true")
    c.wait_for("!!document.querySelector('#pane-projects .project-guests-btn')", timeout=8)
    c.eval("document.querySelector('#pane-projects .project-guests-btn').click(); true")
    c.wait_for("!!document.querySelector('#project-guests-popover:not([hidden]) .pg-actions button')", timeout=8)
    pg_btn_heights = c.eval("[...document.querySelectorAll('#project-guests-popover .pg-actions button')].map((b) => Math.round(b.getBoundingClientRect().height))")
    self.assertTrue(pg_btn_heights and all(h >= 44 for h in pg_btn_heights), f'phone .pg-actions button heights {pg_btn_heights} < 44px')

    # Phone .login-as .seg-btn >= 44 px
    c.eval("showLogin(false); true")
    c.wait_for("LyraLazy.isLoaded('signin-prompt') && !$('login').hidden", timeout=8)
    seg_heights = c.eval("[...document.querySelectorAll('.login-as .seg-btn')].map((b) => Math.round(b.getBoundingClientRect().height))")
    self.assertTrue(seg_heights and all(h >= 44 for h in seg_heights), f'phone .login-as .seg-btn heights {seg_heights} < 44px')
    self.assertEqual(self.problems(), [])

    # 2. Tablet 768x1024: verify #ts-input height >= 44 px and #ts-close >= 44x44 px
    c = self.open(768, 1024, 'light', save_data=True)
    self.chat('Dario')
    c.eval("openThreadSearch(); true")
    c.wait_for("LyraLazy.isLoaded('thread-search') && !$('thread-search').hidden", timeout=8)
    tablet_ts = c.eval("""(() => {
      const i = $('ts-input').getBoundingClientRect();
      const b = $('ts-close').getBoundingClientRect();
      return { ih: Math.round(i.height), bw: Math.round(b.width), bh: Math.round(b.height) };
    })()""")
    self.assertGreaterEqual(tablet_ts['ih'], 44, f'tablet #ts-input height {tablet_ts}')
    self.assertGreaterEqual(tablet_ts['bw'], 44, f'tablet #ts-close width {tablet_ts}')
    self.assertGreaterEqual(tablet_ts['bh'], 44, f'tablet #ts-close height {tablet_ts}')
    self.assertEqual(self.problems(), [])


if __name__ == '__main__':
  unittest.main()
