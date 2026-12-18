"""Task #363 end-to-end tests: a pinned widget's banner outside the loaded history, across switches and tabs, in Chrome.

A viewer's banner pin whose widget is not in the loaded window (a cold open under newer messages, or a jump away) shows
from a record of its own: Jump to widget and Unpin, never Float, until its card mounts. The record is read once (its
location, then its state) under late-response guards: an end, a chat switch or a sign-out voids a read still out. The pin
goes only on a confirmed end, a static widget, 404 or 403; a 401, a 5xx or a location in another chat keeps it. The bar
comes back with its thread (Chats tab, the phone's list, a joined chat), without a frame over a card already on screen.
"""

import base64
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

import test_board_e2e as board  # noqa: E402  (module import: its TestCases do not run twice)
import test_task351_e2e as t351  # noqa: E402
import test_task356_e2e as t356  # noqa: E402
import test_task360_e2e as t360  # noqa: E402
from cdp import Chrome  # noqa: E402

KEY, BANNER = t360.KEY, t360.BANNER
UNLOADED = ['Unpin', 'Jump to widget']
MOUNTED = ['Float', 'Unpin', 'Jump to widget']
# The card's place against the thread's scroller, now.
IN_VIEW = """(() => { const c = document.querySelector(%s), b = document.getElementById('messages').getBoundingClientRect();
  if (!c) return false; const r = c.getBoundingClientRect(); return r.bottom > b.top && r.top < b.bottom; })()"""


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task363E2E(unittest.TestCase):
  _t = t360.Task360E2E
  click = _t.click
  key = staticmethod(board.WiredBoardTests.board_key)
  setUp = _t.setUp
  page = _t.page
  open_conv = _t.open_conv
  send_widget = _t.send_widget
  card = _t.card
  ready = _t.ready
  clean = _t.clean
  show = _t.show
  live = _t.live
  menu = _t.menu
  tap = _t.tap
  choose = _t.choose
  end = _t.end
  push = _t.push
  bottom = _t.bottom
  stored = _t.stored
  wait_banner = _t.wait_banner
  signin = _t.signin
  del _t

  # --- helpers -----------------------------------------------------------------------------------------------------

  def other_conv(self):
    convs = self.home.owner.call('GET', '/api/v1/conversations')
    return next(cv['id'] for cv in (convs.get('conversations') or convs) if cv['id'] != self.conv)

  def pinned_away(self, c, title, n=30):
    """A live widget pinned, then pushed out of the first page (25) by newer notes. Returns its message id."""
    mid = self.live(title)
    self.open_conv(c)
    self.choose(c, mid, 'Pin to banner')
    self.push(c, title.split()[0], n=n)
    return mid

  def seed(self, c, mid, conv=None):
    c.eval(f"localStorage.setItem({json.dumps(KEY)}, JSON.stringify({{ [{json.dumps(str(self.owner_id))}]: "
           f"{{ [{json.dumps(str(conv or self.conv))}]: {mid} }} }})), true")

  def want(self, mid):
    return {str(self.owner_id): {str(self.conv): mid}}

  def reload(self, c, hold=None):
    """Reload; with hold, pause these reads (CDP Fetch url patterns) from the first request on."""
    if hold:
      c.send('Fetch.enable', {'patterns': [{'urlPattern': p} for p in hold]})
    c.events.clear()
    c.send('Page.reload', {})
    time.sleep(0.5)
    c.wait_for('!!S.board', timeout=12)

  def paused(self, c, part, timeout=8):
    """The id of a paused request whose URL ends with part (each is answered once)."""
    seen = c.__dict__.setdefault('_answered', set())
    deadline = time.time() + timeout
    while time.time() < deadline:
      for m in list(c.events):
        if m.get('method') != 'Fetch.requestPaused':
          continue
        p = m['params']
        if p['requestId'] not in seen and p['request']['url'].split('?')[0].endswith(part):
          seen.add(p['requestId'])
          return p['requestId']
      time.sleep(0.05)
    self.fail(f'no paused read for {part}: ' + json.dumps([m['params']['request']['url'] for m in list(c.events)
                                                           if m.get('method') == 'Fetch.requestPaused']))

  def answer(self, c, part, code, body):
    rid = self.paused(c, part)
    c.send('Fetch.fulfillRequest', {'requestId': rid, 'responseCode': code,
                                    'responseHeaders': [{'name': 'Content-Type', 'value': 'application/json'}],
                                    'body': base64.b64encode(json.dumps(body).encode()).decode()})

  def go_on(self, c, rid):
    try:
      c.send('Fetch.continueRequest', {'requestId': rid})
    except Exception:  # noqa: BLE001  (a read the board already gave up on)
      pass

  def reads(self, c, part):
    """How many reads for this URL suffix were sent (each pauses under the Fetch patterns, answered or not)."""
    return sum(1 for m in list(c.events) if m.get('method') == 'Fetch.requestPaused'
               and m['params']['request']['url'].split('?')[0].endswith(part))

  def spam(self, c):
    """resume() and scroll events, five of each, inside a second."""
    for _ in range(5):
      c.eval("widgetsUI.resume(), document.getElementById('messages').dispatchEvent(new Event('scroll')), true")
      time.sleep(0.12)
    time.sleep(0.4)

  def warm(self, c, title, hold):
    """A cold reload whose record is read and shown, then held reads (hold) and a reconnect that reads it again."""
    mid = self.pinned_away(c, title)
    self.reload(c)
    self.open_conv(c)
    self.bottom(c)
    self.wait_banner(c, title, UNLOADED)
    c.send('Fetch.enable', {'patterns': [{'urlPattern': p.format(mid=mid)} for p in hold]})
    c.events.clear()
    c.eval("widgetsUI.connection(true), true")          # the host's SSE reconnect: the record is read again
    return mid

  def text_nodes(self, c):
    return c.eval("[...document.querySelector('.lw-pin').childNodes].filter((n) => n.nodeType === 3).map((n) => n.textContent)")

  def unloaded(self, c, mid):
    return c.eval(f"[S.msgs.some((m) => m.id === {mid}), !!document.querySelector({json.dumps(self.card(mid))}), S.win.hasBefore]")

  # --- tests -------------------------------------------------------------------------------------------------------

  def test_a_cold_reload_shows_the_unloaded_pin_and_jump_brings_back_its_card_and_float(self):
    c = self.page()
    mid = self.pinned_away(c, 'Old board')
    self.reload(c)
    self.open_conv(c)
    self.bottom(c)
    # i. No widget in the loaded window: widgets.js loads for the pin alone and the banner shows from its record.
    self.assertEqual(self.unloaded(c, mid), [False, False, True])
    self.wait_banner(c, 'Old board', UNLOADED)
    self.assertEqual(c.eval("[document.querySelector('.lw-pin .lw-pin-sum').textContent, document.querySelectorAll('.lw-card').length]"),
                     ['Old board summary', 0])
    self.assertEqual(self.stored(c), self.want(mid))
    # ii. Jump to widget opens the window around it and focuses the card once it mounts; no banner over it.
    self.click(c, '.lw-pin .lw-jump')
    c.wait_for(f"{IN_VIEW % json.dumps(self.card(mid))} && document.activeElement === document.querySelector({json.dumps(self.card(mid) + ' .lw-frame-box')})"
               " && !document.querySelector('.lw-pin')", timeout=8)
    # iii. Scrolled out of view above again, the mounted card's banner has Float back.
    c.eval(f"(() => {{ const m = document.getElementById('messages'), r = document.querySelector({json.dumps(self.card(mid))}).getBoundingClientRect();"
           " m.scrollTop += r.bottom - m.getBoundingClientRect().top + 40; })(), true")
    self.wait_banner(c, 'Old board', MOUNTED)
    self.click(c, '.lw-pin .lw-pin-float')
    c.wait_for(f"document.querySelector({json.dumps(self.card(mid))}).classList.contains('is-floating') && !document.querySelector('.lw-pin')", timeout=3)
    self.key(c, 'Escape', 27)
    self.clean(c)

  def test_unpin_from_the_unloaded_banner_clears_the_pin(self):
    c = self.page()
    mid = self.pinned_away(c, 'Unpin board')
    self.reload(c)
    self.open_conv(c)
    self.bottom(c)
    self.wait_banner(c, 'Unpin board', UNLOADED)
    self.click(c, '.lw-pin .lw-pin-unpin')
    c.wait_for(f"!document.querySelector('.lw-pin') && localStorage.getItem({json.dumps(KEY)}) === null", timeout=4)
    self.assertIn('Unpinned from banner', c.eval("[...document.querySelectorAll('#toasts .toast .toast-text')].map((x) => x.textContent)"))
    self.assertEqual(self.unloaded(c, mid)[:2], [False, False])
    self.clean(c)

  def test_a_late_read_never_brings_back_an_ended_pin_nor_crosses_a_chat_switch_or_sign_out(self):
    c = self.page()
    first = self.pinned_away(c, 'Ending board')
    # i. Its state read is held; the widget ends meanwhile. The pin and the bar go and stay gone when the read lands.
    self.reload(c, hold=[f'*/api/v1/messages/{first}/widget'])
    self.open_conv(c)
    self.bottom(c)
    rid = self.paused(c, f'/messages/{first}/widget')
    self.end(first)
    c.wait_for(f"localStorage.getItem({json.dumps(KEY)}) === null", timeout=8)
    self.go_on(c, rid)
    time.sleep(0.8)
    self.assertIsNone(c.eval(BANNER))
    self.assertIsNone(self.stored(c))
    c.send('Fetch.disable', {})
    # ii. A read held across a chat switch: dropped there, never shown nor cleared; back in its chat, a fresh read shows it.
    second = self.pinned_away(c, 'Switch board')
    other = self.other_conv()
    self.reload(c, hold=[f'*/api/v1/messages/{second}/widget'])
    self.open_conv(c)
    self.bottom(c)
    rid = self.paused(c, f'/messages/{second}/widget')
    self.open_conv(c, other)
    self.go_on(c, rid)
    time.sleep(0.8)
    self.assertIsNone(c.eval(BANNER))
    self.assertEqual(self.stored(c), self.want(second))
    c.send('Fetch.disable', {})
    self.open_conv(c)
    self.bottom(c)
    self.wait_banner(c, 'Switch board', UNLOADED)
    self.clean(c)
    # iii. A read held across a sign-out (a browser signed in through the form, so it can sign out and in again):
    # nothing shown on the sign-in screen, the pin kept; signed in again, a fresh read shows it.
    gproxy = board.QAProxy(self.home, browser_auth=True)
    self.addCleanup(gproxy.close)
    g = Chrome().open_page(1440, 900, mobile=False)
    self.addCleanup(g.close)
    g.navigate(gproxy.base + '/')
    self.signin(g, 'owner', guest=False)
    self.seed(g, second)
    g.send('Fetch.enable', {'patterns': [{'urlPattern': f'*/api/v1/messages/{second}/widget'}]})
    g.events.clear()
    self.open_conv(g)
    self.bottom(g)
    rid = self.paused(g, f'/messages/{second}/widget')
    g.eval("signOut(), true")
    g.wait_for("!document.querySelector('#login').hidden", timeout=10)
    self.go_on(g, rid)
    time.sleep(0.6)
    self.assertIsNone(g.eval(BANNER))
    self.assertEqual(self.stored(g), self.want(second))
    g.send('Fetch.disable', {})
    self.signin(g, 'owner', guest=False)
    self.open_conv(g)
    self.bottom(g)
    self.wait_banner(g, 'Switch board', UNLOADED)
    self.clean(g, allow=('status of 401',))

  def test_a_location_in_another_chat_401_and_5xx_keep_the_pin_while_404_403_ended_and_static_clear_it(self):
    c = self.page()
    mid = self.pinned_away(c, 'Kept board')
    loc, state = f'*/api/v1/messages/{mid}/location', f'*/api/v1/messages/{mid}/widget'
    # i. Its location names another chat: never shown, no state read, the pin kept.
    self.reload(c, hold=[loc, state])
    self.open_conv(c)
    self.bottom(c)
    self.answer(c, f'/messages/{mid}/location', 200, {'conversation_id': self.other_conv(), 'message_id': mid})
    time.sleep(0.8)
    self.assertIsNone(c.eval(BANNER))
    self.assertEqual(self.stored(c), self.want(mid))
    self.assertFalse(any(m.get('method') == 'Fetch.requestPaused' and m['params']['request']['url'].endswith('/widget') for m in list(c.events)))
    # ii. A 5xx on the state read keeps it (no bar for now); the next open, with the server well, shows it.
    self.reload(c, hold=[state])
    self.open_conv(c)
    self.bottom(c)
    self.answer(c, f'/messages/{mid}/widget', 503, {'error': 'unavailable'})
    time.sleep(0.8)
    self.assertIsNone(c.eval(BANNER))
    self.assertEqual(self.stored(c), self.want(mid))
    c.send('Fetch.disable', {})
    self.reload(c)
    self.open_conv(c)
    self.bottom(c)
    self.wait_banner(c, 'Kept board', UNLOADED)
    # iii. 404 on its location, then 403 on its state: each clears the pin.
    for hold, part, code in ((loc, f'/messages/{mid}/location', 404), (state, f'/messages/{mid}/widget', 403)):
      self.seed(c, mid)
      self.reload(c, hold=[hold])
      self.open_conv(c)
      self.bottom(c)
      self.answer(c, part, code, {'error': 'gone'})
      c.wait_for(f"localStorage.getItem({json.dumps(KEY)}) === null", timeout=6)
      self.assertIsNone(c.eval(BANNER))
      c.send('Fetch.disable', {})
    # iv. Ended while no page was open (the pin is still stored), and a static widget: the state read clears each.
    self.end(mid)
    stat = self.send_widget('gem', t356.STATIC, 'static', title='Static chart', height_hint=140)['id']
    self.push(c, 'Static', n=30)
    for gone in (mid, stat):
      self.seed(c, gone)
      self.reload(c)
      self.open_conv(c)
      self.bottom(c)
      c.wait_for(f"localStorage.getItem({json.dumps(KEY)}) === null", timeout=6)
      self.assertIsNone(c.eval(BANNER))
    # v. A 401 shows the sign-in screen and keeps the pin.
    live = self.pinned_away(c, 'Session board')
    self.reload(c, hold=[f'*/api/v1/messages/{live}/location'])
    self.open_conv(c)
    self.bottom(c)
    self.answer(c, f'/messages/{live}/location', 401, {'error': 'unauthorized'})
    c.wait_for("!document.querySelector('#login').hidden", timeout=8)
    self.assertEqual(self.stored(c), self.want(live))
    c.send('Fetch.disable', {})
    self.clean(c, allow=('status of 503', 'status of 404', 'status of 403', 'status of 401'))

  def test_the_bar_comes_back_with_the_chats_tab_and_never_shows_for_a_frame_over_a_card_on_screen(self):
    c = self.page()
    mid = self.live('Tab board')
    self.open_conv(c)
    self.choose(c, mid, 'Pin to banner')
    self.push(c, 'Tab')
    self.wait_banner(c, 'Tab board', MOUNTED)
    # i. Projects and back: the bar goes with the tab and comes back with it (no scroll needed).
    self.click(c, '.tabs [data-tab="projects"]')
    c.wait_for("S.view.activeTab === 'projects' && !document.querySelector('.lw-pin')", timeout=3)
    self.live('Arrives meanwhile')                     # an event while hidden repaints nothing there
    time.sleep(0.8)
    self.assertIsNone(c.eval(BANNER))
    self.click(c, '.tabs [data-tab="chats"]')
    self.wait_banner(c, 'Tab board', MOUNTED, timeout=2)
    # ii. With the card on screen, Projects and back never insert the bar, not even for one frame.
    self.click(c, '.lw-pin .lw-jump')
    c.wait_for(f"{IN_VIEW % json.dumps(self.card(mid))} && !document.querySelector('.lw-pin')", timeout=6)
    c.eval(f"""(() => {{ window.__flash = 0; const card = {json.dumps(self.card(mid))};
      window.__mo = new MutationObserver((recs) => {{ for (const r of recs) for (const n of r.addedNodes)
        if (n.classList && n.classList.contains('lw-pin') && {IN_VIEW % 'card'}) window.__flash++; }});
      window.__mo.observe(document.getElementById('messages').parentElement, {{ childList: true }}); }})(), true""")
    for _ in range(3):
      self.click(c, '.tabs [data-tab="projects"]')
      c.wait_for("S.view.activeTab === 'projects'", timeout=3)
      time.sleep(0.3)
      self.click(c, '.tabs [data-tab="chats"]')
      c.wait_for("S.view.activeTab === 'chats'", timeout=3)
      time.sleep(0.6)
    self.assertEqual(c.eval(f"[window.__flash, {IN_VIEW % json.dumps(self.card(mid))}, !!document.querySelector('.lw-pin')]"), [0, True, False])
    # iii. A joined chat (the federation host's own entry and exit): no bar and no read there; the Home chat brings it back.
    self.bottom(c)
    self.wait_banner(c, 'Tab board', MOUNTED)
    c.eval("fedHost.enterRemoteThread(), true")
    c.wait_for("!S.conv && !document.querySelector('.lw-pin')", timeout=3)
    time.sleep(0.6)
    self.assertIsNone(c.eval(BANNER))
    c.eval("fedHost.exitRemoteThread(), true")
    self.open_conv(c)
    self.bottom(c)
    self.wait_banner(c, 'Tab board', MOUNTED)
    self.clean(c)

  def test_on_a_phone_back_to_the_list_and_reopening_the_chat_repaints_the_bar(self):
    p = self.page(390, 844)
    mid = self.live('Phone board')
    self.open_conv(p)
    self.choose(p, mid, 'Pin to banner')
    self.push(p, 'Phone')
    self.wait_banner(p, 'Phone board', UNLOADED)   # a phone's bar has no Float either way
    self.click(p, '.conv-back:not(.ext-back-btn)')
    p.wait_for("S.view.mobileChatView === 'list' && !document.querySelector('.lw-pin')", timeout=3)
    time.sleep(0.6)
    self.assertIsNone(p.eval(BANNER))
    p.eval(f"openConv({self.conv}, {{ user: true }}), true")      # the list row's own action
    p.wait_for(f"S.view.mobileChatView === 'thread' && S.msgsConvId === {self.conv}", timeout=6)
    self.wait_banner(p, 'Phone board', UNLOADED, timeout=3)
    # The same with the pin outside the loaded window (a cold reload): the record's bar comes back too.
    self.push(p, 'More', n=30)
    self.reload(p)
    self.open_conv(p)
    self.bottom(p)
    self.wait_banner(p, 'Phone board', UNLOADED)
    self.assertEqual(self.unloaded(p, mid)[:2], [False, False])
    self.click(p, '.conv-back:not(.ext-back-btn)')
    p.wait_for("S.view.mobileChatView === 'list' && !document.querySelector('.lw-pin')", timeout=3)
    p.eval(f"openConv({self.conv}, {{ user: true }}), true")
    p.wait_for(f"S.view.mobileChatView === 'thread' && S.msgsConvId === {self.conv}", timeout=6)
    self.bottom(p)
    self.wait_banner(p, 'Phone board', UNLOADED, timeout=3)
    self.clean(p)

  # --- R2 regressions (#3254) --------------------------------------------------------------------------------------

  def test_r2_a_404_or_403_with_storage_refusing_the_clear_hides_the_bar_and_never_reads_again(self):
    c = self.page()
    mid = self.pinned_away(c, 'Stuck board')
    refuse = ("(() => { for (const k of ['setItem', 'removeItem']) Storage.prototype[k] = () => { throw new DOMException('full', 'QuotaExceededError'); };"
              " return true; })()")
    # i. Cold: the location read says 404 and storage refuses the clear. No bar, and no read after it.
    self.reload(c, hold=[f'*/api/v1/messages/{mid}/location', f'*/api/v1/messages/{mid}/widget'])
    c.eval(refuse)
    self.open_conv(c)
    self.bottom(c)
    self.answer(c, f'/messages/{mid}/location', 404, {'error': 'gone'})
    time.sleep(0.6)
    self.spam(c)
    self.assertIsNone(c.eval(BANNER))
    self.assertEqual(self.stored(c), self.want(mid))
    self.assertEqual([self.reads(c, f'/messages/{mid}/location'), self.reads(c, f'/messages/{mid}/widget')], [1, 0])
    c.send('Fetch.disable', {})
    # ii. Warm: a shown bar whose read again says 403, storage refusing the clear: the bar goes at once, nothing more is read.
    self.reload(c)
    self.open_conv(c)
    self.bottom(c)
    self.wait_banner(c, 'Stuck board', UNLOADED)
    c.send('Fetch.enable', {'patterns': [{'urlPattern': f'*/api/v1/messages/{mid}/widget'}]})
    c.events.clear()
    c.eval(refuse)
    c.eval("widgetsUI.connection(true), true")
    self.answer(c, f'/messages/{mid}/widget', 403, {'error': 'forbidden'})
    c.wait_for("!document.querySelector('.lw-pin')", timeout=3)
    self.spam(c)
    self.assertIsNone(c.eval(BANNER))
    self.assertEqual(self.stored(c), self.want(mid))
    self.assertEqual(self.reads(c, f'/messages/{mid}/widget'), 1)
    c.send('Fetch.disable', {})
    self.clean(c, allow=('status of 404', 'status of 403'))

  def test_r2_a_warm_bar_whose_location_names_another_chat_goes_at_once_and_keeps_the_pin(self):
    c = self.page()
    mid = self.warm(c, 'Moved board', ['*/api/v1/messages/{mid}/location', '*/api/v1/messages/{mid}/widget'])
    self.answer(c, f'/messages/{mid}/location', 200, {'conversation_id': self.other_conv(), 'message_id': mid})
    c.wait_for("!document.querySelector('.lw-pin')", timeout=3)
    self.spam(c)
    self.assertIsNone(c.eval(BANNER))
    self.assertEqual(self.stored(c), self.want(mid))
    self.assertEqual([self.reads(c, f'/messages/{mid}/location'), self.reads(c, f'/messages/{mid}/widget')], [1, 0])
    c.send('Fetch.disable', {})
    self.clean(c)

  def test_r2_a_warm_429_or_503_waits_out_the_cooldown_across_resume_and_scroll(self):
    c = self.page()
    mid = self.warm(c, 'Busy board', ['*/api/v1/messages/{mid}/widget'])
    for code in (503, 429):
      if code == 429:                                   # a reconnect reads again at once (it clears the cooldown)
        c.events.clear()
        c.eval("widgetsUI.connection(true), true")
      self.answer(c, f'/messages/{mid}/widget', code, {'error': 'busy'})
      time.sleep(0.3)
      self.spam(c)
      # One read inside the cooldown; the bar keeps its text meanwhile and the pin stays.
      self.assertEqual(self.reads(c, f'/messages/{mid}/widget'), 1, code)
      self.wait_banner(c, 'Busy board', UNLOADED)
      self.assertEqual(self.stored(c), self.want(mid))
    c.send('Fetch.disable', {})
    self.clean(c, allow=('status of 503', 'status of 429'))

  def test_r2_the_bar_holds_no_null_text_on_desktop_or_a_phone_unloaded_pinned_or_automatic(self):
    for width, height, float_ in ((1440, 900, ['Float']), (390, 844, [])):
      c = self.page(width, height)
      title = f'Null{width} board'                       # its own push tag on each page
      mid = self.pinned_away(c, title)
      # i. The record's bar after a cold reload, then the mounted pinned card's bar.
      self.reload(c)
      self.open_conv(c)
      self.bottom(c)
      self.wait_banner(c, title, UNLOADED)
      self.assertEqual(self.text_nodes(c), [], width)
      self.click(c, '.lw-pin .lw-jump')
      c.wait_for(f"{IN_VIEW % json.dumps(self.card(mid))} && !document.querySelector('.lw-pin')", timeout=8)
      c.eval(f"(() => {{ const m = document.getElementById('messages'), r = document.querySelector({json.dumps(self.card(mid))}).getBoundingClientRect();"
             " m.scrollTop += r.bottom - m.getBoundingClientRect().top + 40; })(), true")
      self.wait_banner(c, title, float_ + UNLOADED)
      self.assertEqual(self.text_nodes(c), [], width)
      # ii. The automatic banner (a widget with the viewer's private part, not pinned): no Unpin, and no null either.
      self.click(c, '.lw-pin .lw-pin-unpin')
      c.wait_for("!document.querySelector('.lw-pin')", timeout=4)
      self.reload(c)
      self.open_conv(c)
      auto = self.live(f'Auto board {width}', private=[self.owner_id])
      c.wait_for(f"!!document.querySelector({json.dumps(self.card(auto))})", timeout=8)
      self.show(c, auto)
      self.ready(c, auto)
      self.push(c, f'Auto{width}')
      self.wait_banner(c, f'Auto board {width}', float_ + ['Jump to widget'])
      self.assertEqual(self.text_nodes(c), [], width)
      self.clean(c)
      c.close()


if __name__ == '__main__':
  unittest.main()
