"""Task #360 / #361 / #381 end-to-end tests: unified conversation pins replacing legacy BANNER_KEY, plus frame-cap invariants.

Task #381 removed the personal localStorage widget banner pin (lyra.widget.bannerPin.v1 / .lw-pin / .lw-pinned / Pin to banner)
and unified widget pinning into shared conversation message pins (#pinned-bar, More -> Pin message / Unpin message).
The frame-cap return invariants from Task #361 R3/R4/R6 and joined-org isolation remain covered here.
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
    c.wait_for("!document.querySelector('.lw-menu')", timeout=3)
    self.show(c, mid)
    self.ready(c, mid)
    more = self.card(mid) + ' .lw-tool[aria-label="More"]'
    c.wait_for(f"!!document.querySelector({json.dumps(more)})?.getClientRects().length", timeout=3)
    own = json.dumps(self.card(mid) + ' .lw-menu .ctx-item')
    for attempt in (1, 2):
      if c.eval(f"document.querySelector({json.dumps(self.card(mid))}).matches(':popover-open')"):
        self.tap(c, more)
      else:
        self.click(c, more)
        c.__dict__['_tapped'] = time.time()
      try:
        c.wait_for(f"!!document.querySelector({own})", timeout=3,
                   diagnose=lambda: c.eval("[document.querySelectorAll('.lw-menu').length, document.activeElement.getAttribute('aria-label')]"))
        break
      except Exception:  # noqa: BLE001
        if attempt == 2:
          raise
        c.eval("document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' })), true")
        c.wait_for("!document.querySelector('.lw-menu')", timeout=3)
    return c.eval(f"[...document.querySelectorAll({json.dumps(self.card(mid) + ' .lw-menu .ctx-item')})].map((b) => b.textContent)")

  def tap(self, c, sel):
    x, y = c.wait_for(f"""(async () => {{ const e = document.querySelector({json.dumps(sel)}); if (!e || !e.getClientRects().length) return false;
      const a = e.getBoundingClientRect(); await new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
      const b = e.getBoundingClientRect(); if (a.x !== b.x || a.y !== b.y || a.width !== b.width || a.height !== b.height) return false;
      const x = b.left + b.width / 2, y = b.top + b.height / 2; return e.contains(document.elementFromPoint(x, y)) && [x, y]; }})()""", timeout=4)
    if c.eval('innerWidth <= 640'):
      time.sleep(max(0.0, 0.45 - (time.time() - c.__dict__.get('_tapped', 0.0))))
    for kind in ('mousePressed', 'mouseReleased'):
      c.send('Input.dispatchMouseEvent', {'type': kind, 'x': x, 'y': y, 'button': 'left', 'clickCount': 1})
    c.__dict__['_tapped'] = time.time()

  def choose(self, c, mid, label):
    items = self.menu(c, mid)
    self.assertIn(label, items)
    c.eval(f"[...document.querySelectorAll({json.dumps(self.card(mid) + ' .lw-menu .ctx-item')})].find((b) => b.textContent === {json.dumps(label)}).click(), true")
    c.wait_for("!document.querySelector('.lw-menu')", timeout=3)

  def end(self, mid, rev=1):
    self.home.agents['dario'].call('PATCH', f'/api/v1/messages/{mid}/widget', {'expected_rev': rev, 'ended': True})

  def push(self, c, tag, n=14):
    for i in range(n):
      self.home.agents['gem'].call('POST', f'/api/v1/conversations/{self.conv}/messages', {'body': f'{tag} note {i + 1}, to push the widgets up.'})
    c.wait_for(f"S.msgs.filter((m) => m.body && m.body.startsWith('{tag} note')).length === {n}", timeout=12)
    self.bottom(c)

  def bottom(self, c):
    c.eval("document.getElementById('messages').scrollTop = 1e9, true")
    time.sleep(0.4)

  def stored(self, c):
    return c.eval(f"JSON.parse(localStorage.getItem({json.dumps(KEY)}) || 'null')")

  def signin(self, c, username, guest):
    c.wait_for("!document.querySelector('#login').hidden && typeof showLoginState === 'function'", timeout=10)
    c.eval(f"showLoginState({json.dumps('login' if guest else 'owner')}), true")
    c.eval("document.querySelector('#login-user').value=" + json.dumps(username) + ";document.querySelector('#login-pass').value=" + json.dumps(PASSWORD))
    self.click(c, '#login-submit')
    role = 'guest' if guest else 'owner'
    c.wait_for(f"document.body?.dataset?.role === '{role}' && !document.querySelector('#main')?.hidden && typeof S !== 'undefined' && !!S.board", timeout=15)

  def type_in_frame(self, c, mid, text):
    before = self.frame_eval(c, 'Draft356', "document.getElementById('draft').value")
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
    self.assertEqual(now.replace(text, '', 1), before, now)
    return now

  # --- Task #381 unified-pin & BANNER_KEY removal tests ------------------------------------------------------------

  def test_legacy_banner_key_scrubbed_never_migrated_and_no_lw_pin(self):
    mid = self.live('Public poll', private=[self.owner_id])
    c = self.page()
    # Seed stale BANNER_KEY before opening chat: widgets.js init scrubs it and NEVER migrates it into shared pins.
    c.eval(f"localStorage.setItem({json.dumps(KEY)}, JSON.stringify({{ [{json.dumps(str(self.owner_id))}]: {{ [{json.dumps(str(self.conv))}]: {mid} }} }})), true")
    self.open_conv(c)
    self.ready(c, mid)
    self.assertIsNone(self.stored(c))
    self.assertTrue(c.eval("document.getElementById('pinned-bar').hidden"))
    self.assertIsNone(c.eval(f"document.querySelector({json.dumps(self.card(mid) + ' .lw-pinned')})"))
    items = self.menu(c, mid)
    self.assertIn('Pin message', items)
    self.assertNotIn('Pin to banner', items)
    self.key(c, 'Escape', 27)
    # Scrolling past a live widget with a private part must NEVER render the removed automatic .lw-pin banner.
    self.push(c, 'Scroll')
    self.assertFalse(c.eval("!!document.querySelector('.lw-pin')"))
    self.clean(c)

  def test_unified_pin_message_toggle_and_guest_readonly(self):
    people = self.home.seed_guests()['people']
    alice = people['alice']
    mid = self.live('Team board')
    c = self.page()
    self.open_conv(c)
    self.choose(c, mid, 'Pin message')
    c.wait_for("!!document.querySelector('#pinned-bar:not([hidden]) .pinned-bar-jump')", timeout=6)
    self.assertIsNone(self.stored(c))
    self.assertIn('Unpin message', self.menu(c, mid))
    self.key(c, 'Escape', 27)
    # Guest sees the shared conversation pin bar, has no Pin/Unpin controls, and never writes BANNER_KEY.
    g = self.page(base=self.home.base, cookie=alice[0].cookie)
    g.wait_for('S.me && S.me.role === "guest" && !!S.board', timeout=10)
    self.open_conv(g)
    g.wait_for("!!document.querySelector('#pinned-bar:not([hidden]) .pinned-bar-jump')", timeout=6)
    g_items = self.menu(g, mid)
    self.assertNotIn('Pin message', g_items)
    self.assertNotIn('Unpin message', g_items)
    self.assertNotIn('Pin to banner', g_items)
    self.key(g, 'Escape', 27)
    self.assertIsNone(self.stored(g))
    self.clean(g, allow=('qa-gem.png',))
    g.close()
    # Owner unpins via More -> Unpin message: #pinned-bar hides cleanly.
    self.choose(c, mid, 'Unpin message')
    c.wait_for("document.getElementById('pinned-bar').hidden", timeout=6)
    self.clean(c)

  # --- Task #361 R3/R4/R6 surviving frame-cap invariants -----------------------------------------------------------

  def back_inline_at_cap(self, width, height, n_peers, cap, paths):
    pinned = self.send_widget('gem', t356.DRAFT, 'live', title='Pinned peer', summary='Pinned peer summary', height_hint=140, public={})['id']
    c = self.page(width, height)
    self.open_conv(c)
    card = lambda mid: json.dumps(self.card(mid))
    self.choose(c, pinned, 'Pin message')
    c.wait_for("!!document.querySelector('#pinned-bar:not([hidden])')", timeout=6)
    peers = [self.live(f'Peer {i}', sender='dario' if i % 2 else 'gem') for i in range(n_peers)]
    c.wait_for(f"{json.dumps([self.card(p) for p in peers])}.every((s) => !!document.querySelector(s))", timeout=10)
    self.push(c, 'Cap', n=6)
    frames = "[widgetsUI.frames(), document.querySelectorAll('.lw-frame').length]"
    for path in paths:
      self.bottom(c)
      self.assertFalse(c.eval("!!document.querySelector('.lw-pin')"))
      if path == 'float':
        c.eval(f"widgetsUI.openRuntime({pinned}, {{ convId: {self.conv} }}), true")
        c.wait_for(f"document.querySelector({card(pinned)}).classList.contains('is-floating')", timeout=3)
      else:
        c.eval(f"document.querySelector({card(pinned)} + ' .lw-tool[aria-label=\"Open full view\"]').click(), true")
        c.wait_for(f"document.querySelector({card(pinned)}).classList.contains('is-expanded')", timeout=3)
      self.ready(c, pinned)
      draft = self.type_in_frame(c, pinned, f' typed during {path}')
      c.eval("document.querySelector('.lw-held').scrollIntoView({ block: 'start' }), true")
      for p in peers:
        c.wait_for(f"!!document.querySelector({card(p)} + ' iframe') || (document.querySelector({card(p)} + ' .lw-tool[aria-label=\"Reload widget\"]')?.click(), false)", timeout=8)
      c.wait_for(f"JSON.stringify({frames}) === '[{cap + 1},{cap + 1}]'", timeout=6)
      c.eval(f"window.__back = document.querySelector({card(pinned)} + ' iframe'), true")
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
    self.clean(c)

  def test_361_r3_a_card_back_inline_at_the_frame_cap_keeps_its_frame_and_the_cap(self):
    self.back_inline_at_cap(1440, 2400, 6, 6, ('full view',))

  def test_361_r4_on_a_phone_closing_full_view_at_the_cap_keeps_the_frame(self):
    self.back_inline_at_cap(390, 1250, 3, 3, ('full view',))

  def test_361_r6_peers_arriving_during_full_view_never_take_the_returning_frame(self):
    pinned = self.send_widget('gem', t356.DRAFT, 'live', title='Pinned peer', summary='Pinned peer summary', height_hint=140, public={})['id']
    c = self.page(390, 1250)
    self.open_conv(c)
    card = json.dumps(self.card(pinned))
    self.show(c, pinned)
    self.ready(c, pinned)
    self.click(c, self.card(pinned) + ' .lw-tool[aria-label="Open full view"]')
    c.wait_for(f"document.querySelector({card}).classList.contains('is-expanded')", timeout=3)
    draft = self.type_in_frame(c, pinned, 'an unsaved draft')
    c.send('Fetch.enable', {'patterns': [{'urlPattern': '*/widget/bundle*'}]})
    c.events.clear()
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
      except Exception:  # noqa: BLE001
        pass
    c.send('Fetch.disable', {})
    time.sleep(0.6)
    frames = "[widgetsUI.frames(), document.querySelectorAll('.lw-frame').length]"
    self.assertEqual(c.eval(f"[document.querySelector({card} + ' iframe') === window.__back, {frames}.every((n) => n <= 3)]"), [True, True], c.eval(frames))
    self.assertEqual(self.frame_eval(c, 'Draft356', "document.getElementById('draft').value"), draft)
    self.clean(c)


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task360JoinedOrgE2E(unittest.TestCase):
  """A joined org's live widget offers no banner or Home pin controls (Task #335 harness)."""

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

  def test_a_joined_widget_offers_no_pin_to_banner_or_home_pin(self):
    o = self.orgs('pin')
    home, partner, org_id = o['home'], o['partner'], o['partner_org']
    cid = partner['e_proj']['conversation_id']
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
    self.assertNotIn('Pin message', items)
    self.assertNotIn('Rename…', items)
    self.assertIsNone(c.eval(f"document.querySelector({json.dumps(card + ' .lw-pinned')})"))
    self.assertEqual(c.eval(f"localStorage.getItem({json.dumps(KEY)})"), None)
    problems = [p for p in c.console_problems() if not ('status of 401 (Unauthorized)' in p and '/api/v1/bootstrap?compact=1]' in p)]
    self.assertEqual(problems, [], problems)


if __name__ == '__main__':
  unittest.main()
