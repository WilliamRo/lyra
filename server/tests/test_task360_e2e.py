"""Task #360 end-to-end tests: a personal "Pin to banner" for Home live widgets, in Chrome.

A viewer pins one live widget per chat (More, then Pin to banner). While it is scrolled out of view above the reader, the
pinned bar shows it with Float (desktop), Jump to widget and Unpin, ahead of the automatic banner (a live widget with
the viewer's private part or pending action). The pin is stored per viewer and chat in localStorage (ids only), never
reaches another viewer or account, is replaced by a second pin, survives a reload outside the loaded history, and goes
on Unpin or once the widget ends. Static, ended and joined org widgets offer no pin.
"""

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
from cdp import Chrome  # noqa: E402
from qa_board import PASSWORD  # noqa: E402

KEY = 'lyra.widget.bannerPin.v1'
BANNER = """(() => { const p = document.querySelector('.lw-pin'); if (!p) return null;
  return { title: p.querySelector('.lw-pin-title').textContent, buttons: [...p.querySelectorAll('button')].map((b) => b.textContent.trim()) }; })()"""


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task360E2E(unittest.TestCase):
  click = board.WiredBoardTests.board_click
  key = staticmethod(board.WiredBoardTests.board_key)
  setUp = t351.Task351E2E.setUp
  page = t351.Task351E2E.page
  open_conv = t351.Task351E2E.open_conv
  send_widget = t351.Task351E2E.send_widget
  card = t351.Task351E2E.card
  ready = t351.Task351E2E.ready
  clean = t351.Task351E2E.clean
  show = t356.Task356E2E.show
  frame_eval = t351.Task351E2E.frame_eval

  # --- helpers -----------------------------------------------------------------------------------------------------

  def live(self, title, private=None, sender='dario', height_hint=140):
    extra = {'private_states': {str(k): {'code': 1} for k in private}} if private else {}
    return self.send_widget(sender, t356.PROBE, 'live', title=title, summary=title + ' summary', height_hint=height_hint, public={}, **extra)['id']

  def menu(self, c, mid):
    # R2 hardening: no menu is left from before, the card is ready, and the menu read is this card's own.
    c.wait_for("!document.querySelector('.lw-menu')", timeout=3)
    self.show(c, mid)
    self.ready(c, mid)
    more = self.card(mid) + ' .lw-tool[aria-label="More"]'
    c.wait_for(f"!!document.querySelector({json.dumps(more)})?.getClientRects().length", timeout=3)
    own = json.dumps(self.card(mid) + ' .lw-menu .ctx-item')
    for attempt in (1, 2):                            # one retry if the press did not open this card's menu (#3164)
      if c.eval(f"document.querySelector({json.dumps(self.card(mid))}).matches(':popover-open')"):
        self.tap(c, more)                             # a full-view or floating card: already in view, never scrolled
      else:
        self.click(c, more)
        c.__dict__['_tapped'] = time.time()
      try:
        c.wait_for(f"!!document.querySelector({own})", timeout=3,
                   diagnose=lambda: c.eval("[document.querySelectorAll('.lw-menu').length, document.activeElement.getAttribute('aria-label')]"))
        break
      except Exception:                               # noqa: BLE001
        if attempt == 2:
          raise
        c.eval("document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' })), true")
        c.wait_for("!document.querySelector('.lw-menu')", timeout=3)
    return c.eval(f"[...document.querySelectorAll({json.dumps(self.card(mid) + ' .lw-menu .ctx-item')})].map((b) => b.textContent)")

  def tap(self, c, sel):
    """A real click at an element's centre without scrolling it first (an open menu or toast is already in view; in a
    phone's full-screen top-layer card, scrollIntoView before the click swallows it)."""
    # Like board_point (a rect that holds still for two frames, and the element is what a click there hits), minus the scroll.
    x, y = c.wait_for(f"""(async () => {{ const e = document.querySelector({json.dumps(sel)}); if (!e || !e.getClientRects().length) return false;
      const a = e.getBoundingClientRect(); await new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
      const b = e.getBoundingClientRect(); if (a.x !== b.x || a.y !== b.y || a.width !== b.width || a.height !== b.height) return false;
      const x = b.left + b.width / 2, y = b.top + b.height / 2; return e.contains(document.elementFromPoint(x, y)) && [x, y]; }})()""", timeout=4)
    # Phone emulation turns clicks into taps: two within a moment read as a double tap and the second is dropped.
    if c.eval('innerWidth <= 640'):
      time.sleep(max(0.0, 0.45 - (time.time() - c.__dict__.get('_tapped', 0.0))))
    for kind in ('mousePressed', 'mouseReleased'):
      c.send('Input.dispatchMouseEvent', {'type': kind, 'x': x, 'y': y, 'button': 'left', 'clickCount': 1})
    c.__dict__['_tapped'] = time.time()

  def choose(self, c, mid, label):
    items = self.menu(c, mid)
    self.assertIn(label, items)
    self.tap(c, self.card(mid) + f' .lw-menu .ctx-item:nth-child({items.index(label) + 1})')
    c.wait_for("!document.querySelector('.lw-menu')", timeout=3)

  def chip(self, c, mid):
    """Task #361: whether the card's header shows the Pinned chip (None when the card is not mounted)."""
    return c.eval(f"(() => {{ const p = document.querySelector({json.dumps(self.card(mid) + ' .lw-head .lw-pinned')}); return p ? !p.hidden : null; }})()")

  def toasts(self, c):
    return c.eval("[...document.querySelectorAll('#toasts .toast .toast-text')].map((x) => x.textContent)")

  def end(self, mid, rev=1):
    self.home.agents['dario'].call('PATCH', f'/api/v1/messages/{mid}/widget', {'expected_rev': rev, 'ended': True})

  def push(self, c, tag, n=14):
    for i in range(n):
      self.home.agents['gem'].call('POST', f'/api/v1/conversations/{self.conv}/messages', {'body': f'{tag} note {i + 1}, to push the widgets up.'})
    c.wait_for(f"S.msgs.filter((m) => m.body && m.body.startsWith('{tag} note')).length === {n}", timeout=12)
    self.bottom(c)

  def bottom(self, c):
    c.eval("document.getElementById('messages').scrollTop = 1e9, true")
    time.sleep(0.5)

  def stored(self, c):
    return c.eval(f"JSON.parse(localStorage.getItem({json.dumps(KEY)}) || 'null')")

  def wait_banner(self, c, title, buttons, timeout=4):
    want = json.dumps({'title': title, 'buttons': buttons} if title else None, separators=(',', ':'))
    c.wait_for(f"JSON.stringify({BANNER}) === {json.dumps(want)}", timeout=timeout)

  def signin(self, c, username, guest):
    c.wait_for("!document.querySelector('#login').hidden && typeof showLoginState === 'function'", timeout=10)
    c.eval(f"showLoginState({json.dumps('login' if guest else 'owner')}), true")     # the form's owner or guest side
    c.eval("document.querySelector('#login-user').value=" + json.dumps(username) + ";document.querySelector('#login-pass').value=" + json.dumps(PASSWORD))
    self.click(c, '#login-submit')
    role = 'guest' if guest else 'owner'
    c.wait_for(f"document.body?.dataset?.role === '{role}' && !document.querySelector('#main')?.hidden && typeof S !== 'undefined' && !!S.board", timeout=15)

  # --- tests -------------------------------------------------------------------------------------------------------

  def test_a_pin_shows_float_jump_and_unpin_for_its_viewer_only(self):
    people = self.home.seed_guests()['people']
    alice = people['alice']
    mid = self.live('Public poll')
    c = self.page()
    self.open_conv(c)
    self.choose(c, mid, 'Pin to banner')
    self.assertEqual(self.stored(c), {str(self.owner_id): {str(self.conv): mid}})
    m = self.menu(c, mid)
    self.assertIn('Unpin from banner', m)
    self.assertNotIn('Pin to banner', m)
    self.assertEqual(m[-1], 'Copy link')
    self.key(c, 'Escape', 27)
    # i. Scrolled out of view above: the banner names it, with Float, Unpin and Jump (a public widget: no automatic banner).
    self.push(c, 'First')
    self.wait_banner(c, 'Public poll', ['Float', 'Unpin', 'Jump to widget'])
    self.click(c, '.lw-pin .lw-jump')
    c.wait_for(f"(() => {{ const r = document.querySelector({json.dumps(self.card(mid))}).getBoundingClientRect(), b = document.getElementById('messages').getBoundingClientRect();"
               " return r.top < b.bottom && r.bottom > b.top; })() && !document.querySelector('.lw-pin')", timeout=6)
    self.bottom(c)
    self.wait_banner(c, 'Public poll', ['Float', 'Unpin', 'Jump to widget'])
    self.click(c, '.lw-pin .lw-pin-float')
    c.wait_for(f"document.querySelector({json.dumps(self.card(mid))}).classList.contains('is-floating') && !document.querySelector('.lw-pin')", timeout=2)
    self.key(c, 'Escape', 27)                         # focus is on Dock: back inline, above the reader again
    self.wait_banner(c, 'Public poll', ['Float', 'Unpin', 'Jump to widget'])
    # ii. Another viewer of the same chat and widget sees no banner and has nothing pinned.
    gproxy = board.QAProxy(self.home, browser_auth=True)
    self.addCleanup(gproxy.close)
    g = self.page(base=gproxy.base, cookie=alice[0].cookie)
    self.open_conv(g)
    self.assertIn('Pin to banner', self.menu(g, mid))
    self.key(g, 'Escape', 27)
    self.bottom(g)
    time.sleep(0.5)
    self.assertIsNone(g.eval(BANNER))
    self.clean(c)
    self.clean(g)

  def test_switching_accounts_on_one_browser_never_shows_another_viewers_pin(self):
    people = self.home.seed_guests()['people']
    alice_id = people['alice'][1]['principal_id']
    mid = self.live('Shared board')
    gproxy = board.QAProxy(self.home, browser_auth=True)
    self.addCleanup(gproxy.close)
    c = Chrome().open_page(1440, 900, mobile=False)
    self.addCleanup(c.close)
    c.navigate(gproxy.base + '/')
    self.signin(c, 'owner', guest=False)
    self.open_conv(c)
    self.choose(c, mid, 'Pin to banner')
    self.push(c, 'Owner')
    self.wait_banner(c, 'Shared board', ['Float', 'Unpin', 'Jump to widget'])
    # The owner signs out; Alice signs in on the same browser (same storage): no banner, nothing pinned for her.
    c.eval("signOut(), true")
    self.signin(c, 'alice', guest=True)
    self.assertIsNone(c.eval(BANNER))
    self.open_conv(c)
    self.bottom(c)
    time.sleep(0.5)
    self.assertIsNone(c.eval(BANNER))
    self.assertIn('Pin to banner', self.menu(c, mid))
    self.assertFalse(self.chip(c, mid))                      # Task #361: the owner's chip never shows for Alice
    self.key(c, 'Escape', 27)
    self.choose(c, mid, 'Pin to banner')
    self.assertEqual(self.stored(c), {str(self.owner_id): {str(self.conv): mid}, str(alice_id): {str(self.conv): mid}})
    # Alice unpins hers; signing out leaves no banner, and the owner's own pin is still the owner's.
    self.bottom(c)
    self.wait_banner(c, 'Shared board', ['Float', 'Unpin', 'Jump to widget'])
    self.click(c, '.lw-pin .lw-pin-unpin')
    c.wait_for("!document.querySelector('.lw-pin')", timeout=3)
    self.assertEqual(self.stored(c), {str(self.owner_id): {str(self.conv): mid}})
    c.eval("signOut(), true")
    c.wait_for("!document.querySelector('#login').hidden && !document.querySelector('.lw-pin')", timeout=10)
    self.signin(c, 'owner', guest=False)
    self.open_conv(c)
    self.bottom(c)
    self.wait_banner(c, 'Shared board', ['Float', 'Unpin', 'Jump to widget'], timeout=8)
    self.assertTrue(self.chip(c, mid))                       # and it is back for the owner

  def test_a_second_pin_replaces_the_first_and_a_pin_beats_the_automatic_banner_until_it_cannot_show(self):
    auto = self.live('Private hand', private=[self.owner_id])     # the automatic banner's candidate (private part)
    first = self.live('First board')
    second = self.live('Second board')
    c = self.page()
    self.open_conv(c)
    self.choose(c, first, 'Pin to banner')
    self.choose(c, second, 'Pin to banner')
    self.assertEqual(self.stored(c), {str(self.owner_id): {str(self.conv): second}})
    self.assertIn('Pin to banner', self.menu(c, first))       # replaced: the first is no longer pinned
    self.key(c, 'Escape', 27)
    self.push(c, 'Prio')
    self.wait_banner(c, 'Second board', ['Float', 'Unpin', 'Jump to widget'])
    fallback = ['Float', 'Jump to widget']
    # Collapsed, floating or in full view, the pinned widget gives way to the automatic banner (which has no Unpin).
    self.show(c, second)
    self.click(c, self.card(second) + ' .lw-tool[aria-label="Collapse widget"]')
    self.bottom(c)
    self.wait_banner(c, 'Private hand', fallback)
    self.show(c, second)
    self.click(c, self.card(second) + ' .lw-tool[aria-label="Expand widget"]')
    self.ready(c, second)
    self.bottom(c)
    self.wait_banner(c, 'Second board', ['Float', 'Unpin', 'Jump to widget'])
    self.click(c, '.lw-pin .lw-pin-float')
    self.wait_banner(c, 'Private hand', fallback)
    c.eval(f"document.querySelector({json.dumps(self.card(second) + ' .lw-tool.float')}).focus(), true")
    self.key(c, 'Escape', 27)
    self.wait_banner(c, 'Second board', ['Float', 'Unpin', 'Jump to widget'])
    self.show(c, second)
    self.click(c, self.card(second) + ' .lw-tool[aria-label="Open full view"]')
    c.wait_for(f"document.querySelector({json.dumps(self.card(second))}).classList.contains('is-expanded')", timeout=3)
    self.wait_banner(c, 'Private hand', fallback)
    self.key(c, 'Escape', 27)
    c.wait_for(f"!document.querySelector({json.dumps(self.card(second))}).classList.contains('is-expanded')", timeout=3)
    # Unpin on the banner: the automatic banner returns, the stored pin goes, the keyboard lands on Jump.
    self.bottom(c)
    self.wait_banner(c, 'Second board', ['Float', 'Unpin', 'Jump to widget'])
    self.click(c, '.lw-pin .lw-pin-unpin')
    self.wait_banner(c, 'Private hand', fallback)
    self.assertIsNone(self.stored(c))
    self.assertEqual(c.eval("document.activeElement.classList.contains('lw-jump')"), True)
    # Pinned again, then ended by its controller: unpinned for good, and the automatic banner shows.
    self.choose(c, second, 'Pin to banner')
    self.bottom(c)
    self.wait_banner(c, 'Second board', ['Float', 'Unpin', 'Jump to widget'])
    self.home.agents['dario'].call('PATCH', f'/api/v1/messages/{second}/widget', {'expected_rev': 1, 'ended': True})
    self.wait_banner(c, 'Private hand', fallback, timeout=8)
    self.assertIsNone(self.stored(c))
    self.clean(c)

  def test_a_pin_outside_the_loaded_history_shows_from_its_record_and_gains_float_once_older_messages_load(self):
    mid = self.live('Old board')
    c = self.page()
    self.open_conv(c)
    self.choose(c, mid, 'Pin to banner')
    self.push(c, 'Later', n=30)                       # more than the first page (25): after a reload it is not loaded
    c.send('Page.reload', {})
    time.sleep(0.5)
    c.wait_for('!!S.board', timeout=12)
    self.open_conv(c)
    self.bottom(c)
    # Kept, and (Task #363) shown from its record: no card, the history still has an earlier page, no Float yet.
    self.wait_banner(c, 'Old board', ['Unpin', 'Jump to widget'])
    self.assertEqual(c.eval(f"[S.msgs.some((m) => m.id === {mid}), !!document.querySelector({json.dumps(self.card(mid))}), S.win.hasBefore]"), [False, False, True])
    self.assertEqual(self.stored(c), {str(self.owner_id): {str(self.conv): mid}})
    # Loading earlier messages mounts it above the reader: the banner shows at once, with Float, Unpin and Jump.
    c.eval("loadEarlier(), true")
    c.wait_for(f"!!document.querySelector({json.dumps(self.card(mid))})", timeout=8)
    self.wait_banner(c, 'Old board', ['Float', 'Unpin', 'Jump to widget'])
    self.click(c, '.lw-pin .lw-jump')
    c.wait_for("!document.querySelector('.lw-pin')", timeout=6)
    self.clean(c)

  def test_static_and_ended_widgets_offer_no_pin_and_the_phone_banner_fits(self):
    stat = self.send_widget('gem', t356.STATIC, 'static', title='Static chart', height_hint=140)['id']
    ended = self.live('Finished game')
    self.home.agents['dario'].call('PATCH', f'/api/v1/messages/{ended}/widget', {'expected_rev': 1, 'ended': True})
    mid = self.live('Phone board')
    c = self.page()
    self.open_conv(c)
    self.assertNotIn('Pin to banner', self.menu(c, stat))
    self.key(c, 'Escape', 27)
    items = self.menu(c, ended)
    self.assertFalse(any('banner' in x for x in items), items)
    self.key(c, 'Escape', 27)
    c.close()
    p = self.page(390, 844)
    self.open_conv(p)
    self.choose(p, mid, 'Pin to banner')
    self.push(p, 'Phone')
    self.wait_banner(p, 'Phone board', ['Unpin', 'Jump to widget'])
    fit = p.eval("""(() => { const p = document.querySelector('.lw-pin');
      return { overflow: p.scrollWidth > p.clientWidth + 1, right: p.getBoundingClientRect().right <= innerWidth,
        tall: [...p.querySelectorAll('button')].every((b) => b.getBoundingClientRect().height >= 44) }; })()""")
    self.assertEqual(fit, {'overflow': False, 'right': True, 'tall': True})
    self.clean(p)

  # --- R2 regressions (#3163) --------------------------------------------------------------------------------------

  def test_r2_an_end_clears_the_pin_with_widgets_unloaded_or_another_chat_open(self):
    cold = self.live('Cold board')
    c = self.page()
    self.open_conv(c)
    self.choose(c, cold, 'Pin to banner')
    self.push(c, 'Cold', n=30)
    convs = self.home.owner.call('GET', '/api/v1/conversations')
    cid2 = next(cv['id'] for cv in (convs.get('conversations') or convs) if cv['id'] != self.conv)
    self.open_conv(c, cid2)                           # Task #363: a chat with no pin and no widget keeps widgets.js unloaded
    c.send('Page.reload', {})
    time.sleep(0.5)
    c.wait_for('!!S.board', timeout=12)
    self.open_conv(c, cid2)
    time.sleep(0.6)
    # i. widgets.js is not even loaded here (no widget nor pin in this chat), yet an end clears the stored pin.
    self.assertEqual(c.eval("widgetsUI === null"), True)
    self.assertEqual(self.stored(c), {str(self.owner_id): {str(self.conv): cold}})
    self.end(cold)
    c.wait_for(f"localStorage.getItem({json.dumps(KEY)}) === null", timeout=8)
    self.assertEqual(c.eval("widgetsUI === null"), True)
    # ii. Another chat open (the event is not for the chat on screen): the end still clears the pin.
    self.open_conv(c)
    warm = self.live('Warm board')
    self.choose(c, warm, 'Pin to banner')
    self.open_conv(c, cid2)
    self.end(warm)
    c.wait_for(f"localStorage.getItem({json.dumps(KEY)}) === null", timeout=8)
    self.clean(c)

  def test_r2_a_menu_left_open_never_pins_an_ended_widget_or_drops_the_earlier_pin(self):
    first = self.live('Kept board')
    second = self.live('Ending board')
    c = self.page()
    self.open_conv(c)
    self.choose(c, first, 'Pin to banner')
    self.assertIn('Pin to banner', self.menu(c, second))     # its menu stays open while the widget ends
    self.end(second)
    c.wait_for(f"document.querySelector({json.dumps(self.card(second) + ' .lw-badge')}).textContent === 'Ended'", timeout=8)
    item = self.card(second) + ' .lw-menu .ctx-item'
    c.eval("document.getElementById('toasts').replaceChildren(), true")
    labels = c.eval(f"[...document.querySelectorAll({json.dumps(item)})].map((b) => b.textContent)")
    if 'Pin to banner' in labels:                            # a stale item, if one is still there, changes nothing
      c.eval(f"[...document.querySelectorAll({json.dumps(item)})].find((b) => b.textContent === 'Pin to banner').click(), true")
    time.sleep(0.4)
    self.assertEqual(labels, [])                             # the end closed the menu
    self.assertEqual(self.stored(c), {str(self.owner_id): {str(self.conv): first}})
    # Task #361: no pin toast, and the earlier widget keeps its Pinned chip.
    self.assertFalse(any('Pinned' in x for x in self.toasts(c)), self.toasts(c))
    self.assertEqual([self.chip(c, first), self.chip(c, second)], [True, False])
    self.clean(c)

  def test_r2_unsafe_ids_in_storage_are_never_read_and_go_on_the_next_write(self):
    mid = self.live('Safe board')
    c = self.page()
    self.open_conv(c)
    big = '9007199254740992'                                  # 2^53: not a safe integer
    c.eval(f"localStorage.setItem({json.dumps(KEY)}, JSON.stringify({{ [{json.dumps(big)}]: {{ '1': 2 }},"
           f" [{json.dumps(str(self.owner_id))}]: {{ [{json.dumps(str(self.conv))}]: {mid}, [{json.dumps(big)}]: 5 }} }})), true")
    self.push(c, 'Safe')
    self.wait_banner(c, 'Safe board', ['Float', 'Unpin', 'Jump to widget'])      # the valid entry still reads
    self.click(c, '.lw-pin .lw-pin-unpin')
    c.wait_for("!document.querySelector('.lw-pin')", timeout=3)
    self.assertIsNone(c.eval(f"localStorage.getItem({json.dumps(KEY)})"))      # the last valid pin went, and the unsafe keys with it
    self.clean(c)

  # --- Task #361: the toast and the header's Pinned chip -----------------------------------------------------------

  def test_361_pins_and_unpins_show_a_toast_and_the_pinned_chip_follows(self):
    first = self.live('Board A')
    second = self.live('Board B')
    c = self.page()
    self.open_conv(c)
    pinned, unpinned = 'Pinned to banner — shows when scrolled past', 'Unpinned from banner'
    # i. Pinned on screen: a toast, the chip at once, no banner (the widget is in view).
    self.choose(c, first, 'Pin to banner')
    c.wait_for(f"[...document.querySelectorAll('#toasts .toast-text')].some((x) => x.textContent === {json.dumps(pinned)})", timeout=3)
    self.assertEqual([self.chip(c, first), self.chip(c, second), c.eval("!!document.querySelector('.lw-pin')")], [True, False, False])
    # ii. A second pin moves the chip.
    self.choose(c, second, 'Pin to banner')
    self.assertEqual([self.chip(c, first), self.chip(c, second)], [False, True])
    # iii. Unpinned from More, then from the banner: the chip goes and a toast says so.
    c.eval("document.getElementById('toasts').replaceChildren(), true")
    self.choose(c, second, 'Unpin from banner')
    self.assertEqual(self.chip(c, second), False)
    self.assertIn(unpinned, self.toasts(c))
    self.choose(c, second, 'Pin to banner')
    self.push(c, 'Chip')
    self.wait_banner(c, 'Board B', ['Float', 'Unpin', 'Jump to widget'])
    c.eval("document.getElementById('toasts').replaceChildren(), true")
    self.click(c, '.lw-pin .lw-pin-unpin')
    c.wait_for("!document.querySelector('.lw-pin')", timeout=3)
    self.assertEqual(self.chip(c, second), False)
    self.assertIn(unpinned, self.toasts(c))
    # iv. An end (over the event stream) takes the chip away.
    self.choose(c, second, 'Pin to banner')
    self.assertTrue(self.chip(c, second))
    self.end(second)
    c.wait_for(f"document.querySelector({json.dumps(self.card(second) + ' .lw-head .lw-pinned')}).hidden", timeout=8)
    self.clean(c)

  def test_361_the_chip_fits_a_300_px_float_and_a_phone_as_an_icon(self):
    mid = self.live('A board with a long title for the narrow header')
    c = self.page()
    self.open_conv(c)
    self.choose(c, mid, 'Pin to banner')
    self.click(c, self.card(mid) + ' .lw-tool[aria-label="Float widget"]')
    k = json.dumps(self.card(mid))
    c.wait_for(f"document.querySelector({k}).classList.contains('is-floating')", timeout=3)
    r = c.eval(f"(() => {{ const b = document.querySelector({k}).getBoundingClientRect(); return [b.left, b.top, b.width, b.height]; }})()")
    t356.Task356E2E.drag(self, c, r[0] + r[2] - 5, r[1] + r[3] - 5, -5000, -5000)
    fit = (f"(() => {{ const k = document.querySelector({k}), h = k.querySelector('.lw-head'), p = h.querySelector('.lw-pinned');"
           " return { width: Math.round(k.getBoundingClientRect().width), shown: !p.hidden && p.getClientRects().length > 0,"
           " icon: p.querySelector('.lw-pinned-txt').getBoundingClientRect().width <= 1, overflow: h.scrollWidth > h.clientWidth + 1,"
           " name: p.textContent.trim() }; })()")
    self.assertEqual(c.eval(fit), {'width': 300, 'shown': True, 'icon': True, 'overflow': False, 'name': 'Pinned'})
    self.clean(c)
    c.close()
    p = self.page(390, 844)                          # a separate browser profile: pinned here too
    self.open_conv(p)
    self.choose(p, mid, 'Pin to banner')
    got = p.eval(fit)
    self.assertEqual({x: got[x] for x in ('shown', 'icon', 'overflow', 'name')}, {'shown': True, 'icon': True, 'overflow': False, 'name': 'Pinned'})
    self.clean(p)

  def test_361_a_storage_write_that_fails_shows_no_pin(self):
    mid = self.live('Unsaved board')
    c = self.page()
    self.open_conv(c)
    c.eval("Storage.prototype.setItem = function () { throw new DOMException('Storage is full', 'QuotaExceededError'); }, true")
    c.eval("document.getElementById('toasts').replaceChildren(), true")
    self.choose(c, mid, 'Pin to banner')
    time.sleep(0.4)
    self.assertFalse(any('Pinned' in x for x in self.toasts(c)), self.toasts(c))
    self.assertEqual([self.chip(c, mid), self.stored(c)], [False, None])
    self.assertIn('Pin to banner', self.menu(c, mid))
    self.key(c, 'Escape', 27)
    self.clean(c)

  # --- Task #361 R2 (#3179) ----------------------------------------------------------------------------------------

  def test_361_r2_full_view_toasts_show_above_the_card_and_leave_with_the_thread(self):
    mid = self.live('Stage board')
    convs = self.home.owner.call('GET', '/api/v1/conversations')
    cid2 = next(cv['id'] for cv in (convs.get('conversations') or convs) if cv['id'] != self.conv)
    k = json.dumps(self.card(mid))
    top = ("(() => { const t = document.querySelector('.lw-toasts:popover-open .toast:last-child'); if (!t) return null;"
           " const r = t.getBoundingClientRect(), hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);"
           " return [t.querySelector('.toast-text').textContent, !!hit && !!hit.closest('.lw-toasts .toast')]; })()")
    for width, height in ((1440, 900), (390, 844)):
      c = self.page(width, height)
      self.open_conv(c)
      self.show(c, mid)
      self.ready(c, mid)
      self.click(c, self.card(mid) + ' .lw-tool[aria-label="Open full view"]')
      c.wait_for(f"document.querySelector({k}).classList.contains('is-expanded')", timeout=3)
      # The confirmation shows in the top layer, above the full-view card (a click there reaches the toast).
      self.choose(c, mid, 'Pin to banner')
      c.wait_for(f"JSON.stringify({top}) === {json.dumps(json.dumps(['Pinned to banner — shows when scrolled past', True], separators=(',', ':'), ensure_ascii=False))}", timeout=3)
      self.choose(c, mid, 'Unpin from banner')
      c.wait_for(f"JSON.stringify({top}) === {json.dumps(json.dumps(['Unpinned from banner', True], separators=(',', ':')))}", timeout=3)
      # Dismiss closes each; with none left the layer is closed.
      while c.eval("document.querySelectorAll('.lw-toasts .toast').length"):
        self.tap(c, '.lw-toasts .toast:last-child .toast-close')
        time.sleep(0.1)
      self.assertEqual(c.eval("document.querySelector('.lw-toasts').matches(':popover-open')"), False)
      # A toast still up when the viewer leaves (another chat on a desktop, signing out on the phone) goes with the thread.
      self.choose(c, mid, 'Pin to banner')
      c.wait_for("!!document.querySelector('.lw-toasts:popover-open .toast')", timeout=3)
      if width > 640:
        self.open_conv(c, cid2)
      else:
        c.eval("showLogin(true), true")
      c.wait_for("!document.querySelector('.lw-toasts .toast') && !document.querySelector('.lw-toasts').matches(':popover-open')", timeout=3)
      self.clean(c)
      c.close()

  def test_361_r2_a_refused_unpin_changes_nothing_on_the_banner(self):
    mid = self.live('Stubborn board')
    c = self.page()
    self.open_conv(c)
    self.choose(c, mid, 'Pin to banner')
    self.push(c, 'Refused')
    self.wait_banner(c, 'Stubborn board', ['Float', 'Unpin', 'Jump to widget'])
    mine = {str(self.owner_id): {str(self.conv): mid}}
    other = {str(self.owner_id): {str(self.conv): mid, '987654': 4321}}       # a second chat's pin: the unpin must setItem
    for method, seed in (('removeItem', mine), ('setItem', other)):
      c.eval(f"localStorage.setItem({json.dumps(KEY)}, {json.dumps(json.dumps(seed))}), true")
      c.eval(f"window.__orig = Storage.prototype.{method}; Storage.prototype.{method} = function () {{ throw new DOMException('No', 'SecurityError'); }}, true")
      c.eval("document.getElementById('toasts').replaceChildren(), document.querySelector('.lw-toasts')?.replaceChildren(), true")
      self.click(c, '.lw-pin .lw-pin-unpin')                 # a real click: the button has focus
      time.sleep(0.4)
      got = c.eval(f"""[JSON.parse(localStorage.getItem({json.dumps(KEY)})), !!document.querySelector('.lw-pin .lw-pin-unpin'),
        [...document.querySelectorAll('.toast-text')].map((x) => x.textContent), [...document.querySelectorAll('.sr-only[aria-live]')].map((x) => x.textContent),
        document.activeElement.className]""")
      self.assertEqual(got[0], seed, method)
      self.assertTrue(got[1], method)
      self.assertNotIn('Unpinned from banner', got[2], method)
      self.assertNotIn('Unpinned from the banner.', got[3], method)
      self.assertEqual(got[4], 'lw-pin-unpin', method)
      c.eval(f"Storage.prototype.{method} = window.__orig, true")
    self.clean(c)

  # --- Task #361 R3 (#3191) ----------------------------------------------------------------------------------------

  def type_in_frame(self, c, mid, text):
    """A real click into the draft input inside the widget frame, then real typing (the board never sees it). Returns
    the field's value, which keeps what was typed before."""
    before = self.frame_eval(c, 'Draft356', "document.getElementById('draft').value")
    # The browser routes input to an out-of-process frame by its last composited position: let a move settle first.
    c.eval("new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(() => setTimeout(() => r(true), 150))))")
    x, y = c.eval(f"(() => {{ const r = document.querySelector({json.dumps(self.card(mid) + ' iframe')}).getBoundingClientRect(); return [r.left + 60, r.top + 56]; }})()")
    if c.eval('innerWidth <= 640'):
      time.sleep(max(0.0, 0.45 - (time.time() - c.__dict__.get('_tapped', 0.0))))
    for kind in ('mousePressed', 'mouseReleased'):
      c.send('Input.dispatchMouseEvent', {'type': kind, 'x': x, 'y': y, 'button': 'left', 'clickCount': 1})
    c.__dict__['_tapped'] = time.time()
    c.wait_for("document.activeElement.tagName === 'IFRAME'", timeout=3)
    c.send('Input.insertText', {'text': text})
    now = self.frame_eval(c, 'Draft356', "document.getElementById('draft').value")
    self.assertEqual(now.replace(text, '', 1), before, now)    # typed where the click put the caret; nothing else changed
    return now

  def back_inline_at_cap(self, width, height, n_peers, cap, paths, banner):
    # R5 (#3216): the pinned widget (with a draft field) is sent, shown and pinned before any peer exists, so no peer takes
    # its frame on the first load. Then the peers (two senders stay under the per-agent send rate) and a few notes: the
    # thread's bottom hides the pinned card while a little higher it and every peer fit on one tall screen.
    pinned = self.send_widget('gem', t356.DRAFT, 'live', title='Pinned peer', summary='Pinned peer summary', height_hint=140, public={})['id']
    c = self.page(width, height)
    self.open_conv(c)
    card = lambda mid: json.dumps(self.card(mid))
    self.choose(c, pinned, 'Pin to banner')
    peers = [self.live(f'Peer {i}', sender='dario' if i % 2 else 'gem') for i in range(n_peers)]
    c.wait_for(f"{json.dumps([self.card(p) for p in peers])}.every((s) => !!document.querySelector(s))", timeout=10)
    self.push(c, 'Cap', n=6)
    frames = "[widgetsUI.frames(), document.querySelectorAll('.lw-frame').length]"
    for path in paths:
      # i. Scrolled away (the observer says it is not visible), the pinned card floats or opens full view; a draft is typed.
      self.bottom(c)
      self.wait_banner(c, 'Pinned peer', banner)
      if path == 'float':
        self.click(c, '.lw-pin .lw-pin-float')
        c.wait_for(f"document.querySelector({card(pinned)}).classList.contains('is-floating')", timeout=3)
      else:
        c.eval(f"document.querySelector({card(pinned)} + ' .lw-tool[aria-label=\"Open full view\"]').click(), true")
        c.wait_for(f"document.querySelector({card(pinned)}).classList.contains('is-expanded')", timeout=3)
      self.ready(c, pinned)                            # R5 (#3217): full view always has room for the frame it opens
      draft = self.type_in_frame(c, pinned, f' typed during {path}')
      # ii. Behind it the thread moves up: its place and every peer on screen, each peer with a frame (cap + 1 in all).
      c.eval("document.querySelector('.lw-held').scrollIntoView({ block: 'start' }), true")
      for p in peers:
        c.wait_for(f"!!document.querySelector({card(p)} + ' iframe') || (document.querySelector({card(p)} + ' .lw-tool[aria-label=\"Reload widget\"]')?.click(), false)", timeout=8)
      c.wait_for(f"JSON.stringify({frames}) === '[{cap + 1},{cap + 1}]'", timeout=6)
      c.eval(f"window.__back = document.querySelector({card(pinned)} + ' iframe'), true")
      # iii. Back inline at once (normal motion): at its inline height (never the stage's), keeping its frame and its draft;
      # a peer gives up its frame instead, still so half a second later.
      tool = '.lw-tool.float' if path == 'float' else '.lw-tool[aria-label="Close full view"]'
      c.eval(f"document.querySelector({card(pinned)} + {json.dumps(' ' + tool)}).focus(), true")
      self.key(c, 'Escape', 27)
      c.wait_for(f"!document.querySelector({card(pinned)}).matches('.is-floating, .is-expanded')", timeout=3)
      inline = c.eval(f"Math.round(parseFloat(document.querySelector({card(pinned)} + ' iframe').style.height))")
      self.assertLess(inline, 300, (path, 'the stage height came back inline'))
      time.sleep(0.6)
      self.assertEqual(c.eval(f"[document.querySelector({card(pinned)} + ' iframe') === window.__back, {frames}.every((n) => n <= {cap})]"),
                       [True, True], (path, c.eval(frames)))
      self.assertEqual(self.frame_eval(c, 'Draft356', "document.getElementById('draft').value"), draft, path)
    # iv. Scrolled away again, the pinned card still brings the banner back (settle() leaves the observer's reading).
    self.bottom(c)
    self.wait_banner(c, 'Pinned peer', banner)
    self.clean(c)

  def test_361_r3_a_card_back_inline_at_the_frame_cap_keeps_its_frame_the_cap_and_the_banner(self):
    self.back_inline_at_cap(1440, 2400, 6, 6, ('full view', 'float'), ['Float', 'Unpin', 'Jump to widget'])

  def test_361_r4_on_a_phone_closing_full_view_at_the_cap_keeps_the_frame(self):
    self.back_inline_at_cap(390, 1250, 3, 3, ('full view',), ['Unpin', 'Jump to widget'])
  def test_361_r6_peers_arriving_during_full_view_never_take_the_returning_frame(self):
    # #3223 on a phone: the pinned draft widget is alone when pinned and opened in full view; three live peers and six notes
    # arrive while it is open; its place comes back on screen and Escape closes full view at once (nothing settles first).
    pinned = self.send_widget('gem', t356.DRAFT, 'live', title='Pinned peer', summary='Pinned peer summary', height_hint=140, public={})['id']
    c = self.page(390, 1250)
    self.open_conv(c)
    card = json.dumps(self.card(pinned))
    self.choose(c, pinned, 'Pin to banner')
    self.show(c, pinned)
    self.ready(c, pinned)
    self.click(c, self.card(pinned) + ' .lw-tool[aria-label="Open full view"]')
    c.wait_for(f"document.querySelector({card}).classList.contains('is-expanded')", timeout=3)
    draft = self.type_in_frame(c, pinned, 'an unsaved draft')
    # The peers' bundle reads are held until just after the return, so their loads are still out when the card comes back
    # (the race #3223 traced: an observer batch, then a peer's load making room).
    c.send('Fetch.enable', {'patterns': [{'urlPattern': '*/widget/bundle*'}]})
    c.events.clear()
    # Short peers, and the pinned card's place at the top: on this layout all three peers then fit on screen beside it.
    peers = [self.live(f'Peer {i}', sender='dario' if i % 2 else 'gem', height_hint=96) for i in range(3)]
    c.wait_for(f"{json.dumps([self.card(p) for p in peers])}.every((s) => !!document.querySelector('#messages ' + s))", timeout=10)
    self.push(c, 'Late', n=6)
    c.eval("document.querySelector('.lw-held').scrollIntoView({ block: 'start' }), true")
    c.eval(f"window.__back = document.querySelector({card} + ' iframe'), document.querySelector({card} + ' .lw-tool[aria-label=\"Close full view\"]').focus(), true")
    self.key(c, 'Escape', 27)
    c.wait_for(f"!document.querySelector({card}).classList.contains('is-expanded')", timeout=3)
    self.assertLess(c.eval(f"Math.round(parseFloat(document.querySelector({card} + ' iframe').style.height))"), 300)
    in_view = (f"(() => {{ const b = document.getElementById('messages').getBoundingClientRect(); return {json.dumps([self.card(p) for p in [pinned] + peers])}"
               ".map((s) => { const r = document.querySelector(s).getBoundingClientRect(); return r.bottom > b.top && r.top < b.bottom; }); })()")
    self.assertEqual(c.eval(in_view), [True, True, True, True], 'the returned card and all three peers should be on screen')
    # Make the returned card the least recently seen, as #3223's DOM-ordered observer batch did: the peers leave the screen
    # and come back (seen again, after it) while it stays in view. Then their loads complete and make room.
    c.eval("(() => { const m = document.getElementById('messages'); window.__top = m.scrollTop; m.scrollTop = Math.max(0, m.scrollTop - 800); })(), true")
    time.sleep(0.3)
    self.assertEqual(c.eval(in_view)[0], True)
    c.eval("document.getElementById('messages').scrollTop = window.__top, true")
    time.sleep(0.3)
    self.assertEqual(c.eval(in_view), [True, True, True, True])
    held = [m['params']['requestId'] for m in list(c.events) if m.get('method') == 'Fetch.requestPaused']
    self.assertTrue(held, 'no peer bundle read was held')
    for rid in held:
      try:
        c.send('Fetch.continueRequest', {'requestId': rid})
      except Exception:  # noqa: BLE001  (a read the board already gave up on)
        pass
    c.send('Fetch.disable', {})
    time.sleep(0.6)
    frames = "[widgetsUI.frames(), document.querySelectorAll('.lw-frame').length]"
    self.assertEqual(c.eval(f"[document.querySelector({card} + ' iframe') === window.__back, {frames}.every((n) => n <= 3)]"), [True, True], c.eval(frames))
    self.assertEqual(self.frame_eval(c, 'Draft356', "document.getElementById('draft').value"), draft)
    self.bottom(c)
    self.wait_banner(c, 'Pinned peer', ['Unpin', 'Jump to widget'])
    self.clean(c)


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task360JoinedOrgE2E(unittest.TestCase):
  """A joined org's live widget offers no banner pin (the Task #335 harness)."""

  _j = t351.Task351JoinedOrgE2E
  board_click = _j.board_click
  board_point = _j.board_point
  _click_and_wait_reload = _j._click_and_wait_reload
  _start_tls_server = _j._start_tls_server
  _stop_server = _j._stop_server
  _setup_partner_org = _j._setup_partner_org
  _login_chrome_owner = _j._login_chrome_owner
  orgs = _j.orgs
  open_thread = _j.open_thread
  go = _j.go
  del _j

  @classmethod
  def setUpClass(cls):
    base = t351.Task351JoinedOrgE2E._base
    base.setUpClass()
    cls.openssl = base.openssl

  def test_a_joined_widget_offers_no_pin_to_banner(self):
    o = self.orgs('pin')
    home, partner, org_id = o['home'], o['partner'], o['partner_org']
    cid, gpid = partner['e_proj']['conversation_id'], partner['guest_pid']
    _, sent = partner['e_agent'].call('POST', f'/api/v1/conversations/{cid}/widgets', {
      'html': t356.PROBE, 'mode': 'live', 'title': 'Partner board', 'summary': 'A live board from the partner org', 'height_hint': 140,
      'public': {}})
    mid = sent['message']['id']
    c = Chrome(ignore_cert_errors=True).open_page(1440, 900, mobile=False)
    self.addCleanup(c.close)
    self._login_chrome_owner(c, home['base'])
    self.go(c, org_id, cid)
    card = f'#ext-thread-view .lw-card[data-widget-mid="{mid}"]'
    c.wait_for(f"document.querySelector({json.dumps(card)})?.dataset.state === 'trust'", timeout=12)
    self.board_click(c, card + ' .lw-run')
    c.wait_for(f"document.querySelector({json.dumps(card)})?.dataset.state === 'ready'", timeout=12)
    self.board_click(c, card + ' .lw-tool[aria-label="More"]')
    c.wait_for("!!document.querySelector('.lw-menu')", timeout=3)
    items = c.eval("[...document.querySelectorAll('.lw-menu .ctx-item')].map((b) => b.textContent)")
    self.assertFalse(any('banner' in x for x in items), items)
    self.assertEqual(c.eval(f"localStorage.getItem({json.dumps(KEY)})"), None)
    problems = [p for p in c.console_problems() if not ('status of 401 (Unauthorized)' in p and '/api/v1/bootstrap?compact=1]' in p)]
    self.assertEqual(problems, [], problems)

  def test_r2_an_ended_joined_widget_never_clears_a_home_pin_with_the_same_ids(self):
    o = self.orgs('pin2')
    home, partner, org_id = o['home'], o['partner'], o['partner_org']
    cid = partner['e_proj']['conversation_id']
    _, board_ = o['h_owner'].call('GET', '/api/v1/board')
    me = board_['owner']['id']
    post = lambda title: partner['e_agent'].call('POST', f'/api/v1/conversations/{cid}/widgets', {
      'html': t356.PROBE, 'mode': 'live', 'title': title, 'summary': title, 'height_hint': 140, 'public': {}})[1]['message']['id']
    done, running = post('Ended before'), post('Ends later')
    partner['e_agent'].call('PATCH', f'/api/v1/messages/{done}/widget', {'expected_rev': 1, 'ended': True})
    c = Chrome(ignore_cert_errors=True).open_page(1440, 900, mobile=False)
    self.addCleanup(c.close)
    self._login_chrome_owner(c, home['base'])
    seed = lambda mid: c.eval(f"localStorage.setItem({json.dumps(KEY)}, JSON.stringify({{ [{json.dumps(str(me))}]: {{ [{json.dumps(str(cid))}]: {mid} }} }})), true")
    want = lambda mid: {str(me): {str(cid): mid}}
    stored = lambda: c.eval(f"JSON.parse(localStorage.getItem({json.dumps(KEY)}) || 'null')")
    # i. A Home pin with the same chat and message ids as a joined widget that has already ended: mounting it changes nothing.
    seed(done)
    self.go(c, org_id, cid)
    card = lambda mid: f'#ext-thread-view .lw-card[data-widget-mid="{mid}"]'
    c.wait_for(f"!!document.querySelector({json.dumps(card(done))}) && !!document.querySelector({json.dumps(card(running))})", timeout=12)
    time.sleep(0.6)
    self.assertEqual(stored(), want(done))
    # Task #361: a joined widget with the same ids never shows the Pinned chip.
    seed(running)
    c.eval(f"document.querySelector({json.dumps(card(running))}).scrollIntoView({{block: 'center'}}), true")
    time.sleep(0.4)
    self.assertEqual(c.eval(f"[{json.dumps(card(done))}, {json.dumps(card(running))}].map((s) => document.querySelector(s + ' .lw-pinned').hidden)"), [True, True])
    # ii. The same for a joined widget that ends while shown (its refresh reads the ended state).
    seed(running)
    partner['e_agent'].call('PATCH', f'/api/v1/messages/{running}/widget', {'expected_rev': 1, 'ended': True})
    c.wait_for(f"document.querySelector({json.dumps(card(running) + ' .lw-badge')})?.textContent === 'Ended'", timeout=12)
    time.sleep(0.6)
    self.assertEqual(stored(), want(running))
    problems = [p for p in c.console_problems() if not ('status of 401 (Unauthorized)' in p and '/api/v1/bootstrap?compact=1]' in p)]
    self.assertEqual(problems, [], problems)


if __name__ == '__main__':
  unittest.main()
