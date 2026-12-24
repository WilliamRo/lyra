"""Task #454 in real headless Chrome: LyraWidget.storage, small personal data a static widget keeps in this browser.

- A value outlives closing the widget, reloading the page and signing out, for the same account only.
- One map per viewer and widget: no widget reads, lists or clears another's, or anything of Lyra's own.
- 64 keys and 64 KB per widget, 1 MB for all of them. A refusal is a plain error, and the board carries on.
- Offered to this org's static widgets only: not to Guests, joined orgs, live widgets or code a Guest wrote. The board
  refuses these again if a frame asks anyway.
- A widget that has read local files changes nothing saved, so a later run cannot send what it read.
"""

import json
import os
from pathlib import Path
import re
import sys
import time
import unittest

TESTS = Path(__file__).resolve().parent
STATIC = TESTS.parent / 'lyra_server' / 'static'
for path in (TESTS.parent, TESTS, TESTS / 'js'):
  if str(path) not in sys.path:
    sys.path.insert(0, str(path))

from cdp import Chrome  # noqa: E402
import test_task400_e2e as t400  # noqa: E402
import test_task422_phase1_e2e as t422  # noqa: E402
import test_task437_bridge_e2e as t437  # noqa: E402  (module import: its TestCases do not run twice)

J = json.dumps
PREFIX = 'lyra:wstore:v1:'
KB = 1024
# A game that shows its best score. It asks for saved values while the page is still loading.
GAME = """<!doctype html><html><head><title>%s</title></head><body style="margin:0;height:160px"><p id="best"></p>
<script>
  const st = LyraWidget.storage;
  window.code = (p) => p.then((r) => (r === undefined ? 'ok' : r), (e) => e.code);
  window.__boot = st ? st.get('best') : Promise.resolve('no storage');
  window.__many = st ? Promise.all(Array.from({ length: 63 }, (_, i) => code(st.get('k' + i)))) : null;
  window.__boot.then((v) => { document.getElementById('best').textContent = 'best ' + v; });
</script></body></html>"""
OFFERED = '[LyraWidget.features.storage, typeof LyraWidget.storage]'
STORE = "(() => Object.fromEntries(Object.keys(localStorage).filter((k) => k.startsWith('%s')).map((k) => [k, localStorage.getItem(k)])))()" % PREFIX
OWN = "(() => Object.fromEntries(Object.keys(localStorage).filter((k) => !k.startsWith('%s')).sort().map((k) => [k, localStorage.getItem(k)])))()" % PREFIX
# Asks the board as this widget's frame would, past the frame's own code: what a frame without the API could try.
FORGE = """(() => { window.__forge = (mid, op, key, json) => new Promise((resolve) => {
  const port = document.querySelector('.lw-card[data-widget-mid="' + mid + '"]')._lw.port, real = port.postMessage;
  port.postMessage = function (m) { if (m.id !== 'forged') return real.apply(port, arguments); port.postMessage = real; resolve(m.ok ? { ok: m.result ?? null } : m.error.code); };
  port.onmessage({ data: { type: 'lw:storage', id: 'forged', op, key, json } }); }); return true; })()"""


class Task454StaticTests(unittest.TestCase):
  def test_the_frame_only_asks(self):
    src = (STATIC / 'widgets.js').read_text(encoding='utf-8')
    bridge = re.search(r'  function bridge\(NONCE, FEAT\) \{.*?\n  \}\n', src, re.S).group(0)
    self.assertIn('storage: !!(FEAT && FEAT.storage)', bridge)
    for word in ('localStorage', 'STORE_PREFIX', PREFIX):
      self.assertNotIn(word, bridge)
    # Nothing saved is ever sent to a server.
    store = re.search(r'    function storageOn\(W\) \{.*?\n    async function chatList', src, re.S).group(0)
    for word in ('W.api', 'host.api', 'fetch('):
      self.assertNotIn(word, store)


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task454E2E(unittest.TestCase):
  page = t437.Task437BridgeE2E.page
  open_conv = t437.Task437BridgeE2E.open_conv
  card = t437.Task437BridgeE2E.card
  ready = t437.Task437BridgeE2E.ready
  show = t437.Task437BridgeE2E.show
  frame = t437.Task437BridgeE2E.frame
  until = t437.Task437BridgeE2E.until
  press = t437.Task437BridgeE2E.press
  widget = t437.Task437BridgeE2E.widget
  click = board_click = t437.Task437BridgeE2E.board_click
  guest_page = t437.Task437BridgeE2E.guest_page
  board_signin = t437.Task437BridgeE2E.board_signin
  seed_opfs_stubs = t437.Task437BridgeE2E.seed_opfs_stubs

  def setUp(self):
    t437.Task437BridgeE2E.setUp(self)
    self.me = self.owner_id

  # --- helpers ---------------------------------------------------------------------------------------------------

  def game(self, title='Game', **extra):
    return self.widget(GAME % title, title, **extra)

  def key(self, mid, who=None):
    return f'{PREFIX}{who or self.me}:{mid}'

  def st(self, c, call, title='Game'):
    """What one storage call settles with: its value, 'ok' for nothing, or the error's code."""
    return self.frame(c, title, f'code(LyraWidget.storage.{call})')

  def stored(self, c):
    return {k: json.loads(v) for k, v in c.eval(STORE).items()}

  def reload(self, c):
    c.eval('window.__old = true')
    c.send('Page.reload')
    c.wait_for('!window.__old && typeof S !== "undefined" && !!S.board', timeout=20)

  # --- keeping ---------------------------------------------------------------------------------------------------

  def test_values_come_back_as_they_were(self):
    mid = self.game()
    c = self.page()
    self.show(c, mid)
    self.assertEqual(self.frame(c, 'Game', OFFERED + '.concat(Object.isFrozen(LyraWidget.storage), Object.keys(LyraWidget.storage))'),
                     [True, 'object', True, 'get', 'set', 'remove', 'clear', 'keys'])
    self.assertEqual(self.frame(c, 'Game', '__boot'), None)
    self.assertEqual(self.frame(c, 'Game', '__many'), [None] * 63)
    values = {'n': 41.5, 'zero': 0, 'text': '最高分 🎮 "quoted"', 'empty': '', 'no': False, 'nil': None, 'list': [1, [2, {'a': None}]],
              'map': {'level': 3, 'done': [True, False]}, 'toString': 'a plain key', 'k' * 64: 1, '键': 'any text', ' ': 'a space'}
    for k, v in values.items():
      self.assertEqual(self.st(c, f'set({J(k)}, {J(v)})'), 'ok', k)
    self.assertEqual(sorted(self.st(c, 'keys()')), sorted(values))
    for k, v in values.items():
      self.assertEqual(self.frame(c, 'Game', f'LyraWidget.storage.get({J(k)})'), v, k)
    self.assertEqual(self.stored(c), {self.key(mid): values})
    for name in ('missing', 'valueOf', 'hasOwnProperty'):          # never something every object has
      self.assertIsNone(self.st(c, f'get({J(name)})'))
    # The value is taken at the moment of the call.
    self.assertEqual(self.frame(c, 'Game', "(() => { const v = { n: 1 }, p = LyraWidget.storage.set('map', v); v.n = 2; return p.then(() => LyraWidget.storage.get('map')); })()"), {'n': 1})
    self.assertEqual([self.st(c, "remove('map')"), self.st(c, "remove('map')"), self.st(c, "get('map')")], ['ok', 'ok', None])
    self.assertEqual([self.st(c, 'clear()'), self.st(c, 'keys()')], ['ok', []])
    self.assertEqual(c.eval(STORE), {})                             # nothing kept, not even an empty entry
    self.st(c, "set('a', 1)")
    self.st(c, "remove('a')")
    self.assertEqual(c.eval(STORE), {})
    self.assertEqual(c.console_problems(), [])

  def test_a_score_outlives_closing_and_reloading(self):
    mid = self.game()
    c = self.page()
    self.open_conv(c)
    launch = lambda: (c.eval(f'ensureWidgets().then((u) => u.openRuntime({mid}, {{ convId: {self.conv} }})), true'), self.ready(c, mid))
    shown = "document.querySelector('#best').textContent"
    launch()
    self.until(c, 'Game', shown, 'best null')
    self.assertEqual(self.st(c, "set('best', 120)"), 'ok')
    c.eval(f"widgetsUI.closeRuntime('local:{mid}'), true")
    c.wait_for(f"!document.querySelector('#widget-stage .lw-card[data-widget-mid=\"{mid}\"]')", timeout=6)
    launch()
    self.until(c, 'Game', shown, 'best 120')
    self.reload(c)
    self.show(c, mid)
    self.until(c, 'Game', shown, 'best 120')

  # --- apart -----------------------------------------------------------------------------------------------------

  def test_widgets_and_lyra_keep_apart(self):
    a, b = self.game('One'), self.game('Two')
    c = self.page()
    self.show(c, a)
    self.show(c, b)
    c.eval("localStorage.setItem('lyra:wstore:v2:x', 'not ours'), localStorage.setItem('lyra.sample', 'kept'), true")
    own = c.eval(OWN)
    self.st(c, "set('best', 1)", 'One')
    self.st(c, "set('best', 2)", 'Two')
    self.st(c, "set('extra', 3)", 'Two')
    self.assertEqual((self.st(c, "get('best')", 'One'), self.st(c, 'keys()', 'One'), self.st(c, "get('extra')", 'One')), (1, ['best'], None))
    # A key that spells out another entry's name is only a key.
    for name in (self.key(b), f'{self.me}:{b}', f'../{b}', 'lyra.sample'):
      self.assertIsNone(self.st(c, f'get({J(name)})', 'One'))
      self.assertEqual(self.st(c, f'remove({J(name)})', 'One'), 'ok')
    self.assertEqual(self.st(c, f'set({J(self.key(b))}, "mine")', 'One'), 'ok')
    self.assertEqual(self.stored(c)[self.key(b)], {'best': 2, 'extra': 3})
    self.assertEqual(self.st(c, 'clear()', 'One'), 'ok')
    self.assertEqual(self.stored(c), {self.key(b): {'best': 2, 'extra': 3}})
    self.assertEqual(c.eval(OWN), own)
    # The widget's own localStorage is still out of reach.
    self.assertEqual(self.frame(c, 'One', "(() => { try { return typeof window.localStorage; } catch (e) { return e.name; } })()"), 'SecurityError')

  def test_another_account_in_the_same_browser_has_its_own(self):
    mid = self.game()
    c = self.page()
    c.eval(f"localStorage.setItem('{self.key(mid, 9999)}', JSON.stringify({{ best: 7, secret: 'theirs' }})), true")
    self.show(c, mid)
    self.assertEqual((self.st(c, "get('best')"), self.st(c, 'keys()')), (None, []))
    self.st(c, "set('best', 1)")
    self.st(c, 'clear()')
    self.st(c, "set('best', 2)")
    theirs = {'best': 7, 'secret': 'theirs'}
    self.assertEqual(self.stored(c), {self.key(mid, 9999): theirs, self.key(mid): {'best': 2}})
    # The board changes hands while the widget is still on screen: its card belongs to the first account.
    c.eval('window.__viewer = viewer, viewer = () => ({ ...window.__viewer(), id: 9999 }), true')
    for call in ("get('secret')", 'keys()', "set('best', 3)", "remove('best')", 'clear()'):
      self.assertEqual(self.st(c, call), 'not_allowed', call)
    # A card made for the second account reads that account's map.
    c.eval("widgetsUI.dropScope('local'), S.msgsConvId = null, true")
    self.show(c, mid)
    self.assertEqual(self.st(c, "get('best')"), 7)
    self.assertEqual(self.st(c, "set('best', 8)"), 'ok')
    self.assertEqual(self.stored(c), {self.key(mid, 9999): {**theirs, 'best': 8}, self.key(mid): {'best': 2}})
    c.eval('viewer = () => null, true')                             # signed out: nobody's
    self.assertEqual(self.st(c, "get('best')"), 'not_allowed')

  def test_signing_out_and_in_as_someone_else(self):
    self.people = self.home.seed_guests()['people']
    mid = self.game(by=self.owner)
    proxy = t437.board.QAProxy(self.home, browser_auth=True)       # one address, so one localStorage, for whoever signs in
    self.addCleanup(proxy.close)
    c = Chrome().open_page(1440, 900)
    self.addCleanup(c.close)

    def sign_in(path, who, guest):
      c.navigate(proxy.base + path)
      c.wait_for("!document.querySelector('#login').hidden && document.activeElement.matches('#login-form input')", timeout=10)
      self.board_signin(c, who, guest=guest)
      c.wait_for('!!S.board', timeout=12)
      c.eval(FORGE)
      self.show(c, mid)

    def sign_out():
      c.eval('signOut().then(() => true)')
      c.wait_for("!document.querySelector('#login').hidden", timeout=8)
      self.assertEqual(c.eval("document.querySelectorAll('.lw-card iframe').length"), 0)
      self.assertEqual(self.stored(c), {self.key(mid): {'best': 120}})

    sign_in('/', 'owner', False)
    self.assertEqual(self.st(c, "set('best', 120)"), 'ok')
    sign_out()
    sign_in('/guest', 'alice', True)
    self.assertEqual(self.frame(c, 'Game', OFFERED), [False, 'undefined'])
    for op in ('get', 'set', 'remove', 'clear', 'keys'):
      self.assertEqual(c.eval(f"__forge({mid}, {J(op)}, 'best', '1')"), 'not_allowed', op)
    sign_out()
    sign_in('/', 'owner', False)
    self.until(c, 'Game', "document.querySelector('#best').textContent", 'best 120')

  # --- what is refused -------------------------------------------------------------------------------------------

  def test_bad_keys_and_values_change_nothing(self):
    mid = self.game()
    c = self.page()
    c.eval(FORGE)
    self.show(c, mid)
    self.st(c, "set('kept', 1)")
    for key in ("'__proto__'", "'constructor'", "'prototype'", "''", "'k'.repeat(65)", '5', 'null', 'undefined', '{}', "['a']", 'Symbol()', '() => 1'):
      for call in (f'get({key})', f'set({key}, 1)', f'remove({key})'):
        self.assertEqual(self.st(c, call), 'bad_key', call)
    circle = '(() => { const a = {}; a.a = a; return a; })()'
    for value in ('undefined', '() => 1', 'Symbol()', '10n', circle, '{ toJSON() { throw new Error("no"); } }', '{ toJSON() {} }'):
      self.assertEqual(self.st(c, f"set('kept', {value})"), 'bad_value', value)
    self.assertEqual(self.st(c, "set('kept')"), 'bad_value')
    # However deep a value is, it is either refused or readable again.
    for depth in (500, 2000, 4000, 8000, 16000, 32000):
      got = self.frame(c, 'Game', f'''(async () => {{ let v = 1; for (let i = 0; i < {depth}; i++) v = [v];
        const said = await code(LyraWidget.storage.set('deep', v)); if (said !== 'ok') return said;
        let back = await LyraWidget.storage.get('deep'), n = 0; while (Array.isArray(back)) {{ back = back[0]; n++; }}
        await LyraWidget.storage.remove('deep'); return n; }})()''')
      self.assertIn(got, (depth, 'bad_value'))
      if depth <= 500:
        self.assertEqual(got, depth)
    # The board checks for itself what the frame's own code checked first.
    for op, key, text in (('set', '__proto__', '{"x":1}'), ('get', '__proto__', None), ('set', 5, '1'), ('set', ['a'], '1'), ('remove', '', None)):
      self.assertEqual(c.eval(f'__forge({mid}, {J(op)}, {J(key)}, {J(text)})'), 'bad_key', (op, key))
    for text in ('undefined', '{bad', '', None, 5, {'a': 1}):
      self.assertEqual(c.eval(f"__forge({mid}, 'set', 'kept', {J(text)})"), 'bad_value', text)
    for op in ('drop', '__proto__', None, {'a': 1}):
      self.assertEqual(c.eval(f"__forge({mid}, {J(op)}, 'kept')"), 'bad_args', op)
    self.assertEqual(self.stored(c), {self.key(mid): {'kept': 1}})
    self.assertEqual(self.frame(c, 'Game', '[({}).x, LyraWidget.storage.x]'), [None, None])
    self.assertIsNone(c.eval('({}).x ?? null'))
    self.assertEqual(c.console_problems(), [])

  def test_one_widget_holds_64_keys_and_64_kilobytes(self):
    mid = self.game()
    c = self.page()
    self.show(c, mid)
    fill = "(async () => { for (let i = 0; i < 64; i++) await LyraWidget.storage.set('k' + i, i); return (await LyraWidget.storage.keys()).length; })()"
    self.assertEqual(self.frame(c, 'Game', fill), 64)
    for name in ('one more', 'valueOf'):                           # a name every object has is still a new key
      self.assertEqual(self.st(c, f'set({J(name)}, 1)'), 'too_many_keys', name)
    self.assertEqual((self.st(c, "set('k0', 'changed')"), self.st(c, "get('k0')")), ('ok', 'changed'))
    self.st(c, "remove('k1')")
    self.assertEqual(self.st(c, "set('one more', 1)"), 'ok')
    self.st(c, 'clear()')
    # The limit is on the bytes really stored: {"a":"..."} is 8 more than the text, and a Chinese character is three.
    self.assertEqual(self.st(c, f"set('a', 'x'.repeat({64 * KB - 8}))"), 'ok')
    self.assertEqual(c.eval(f"localStorage.getItem('{self.key(mid)}').length"), 64 * KB)
    self.assertEqual(self.st(c, f"set('a', 'x'.repeat({64 * KB - 7}))"), 'too_large')
    self.assertEqual(self.st(c, "set('b', 1)"), 'too_large')
    self.assertEqual(self.st(c, f"set('a', '分'.repeat({(64 * KB - 8) // 3 + 1}))"), 'too_large')
    self.assertEqual(self.st(c, "get('a').then((v) => v.length)"), 64 * KB - 8)        # what was there stays
    self.assertEqual(self.st(c, f"set('a', '分'.repeat({(64 * KB - 8) // 3}))"), 'ok')
    self.assertEqual(self.st(c, "set('big', 'x'.repeat(3e6))"), 'too_large')
    self.assertEqual(self.st(c, 'keys()'), ['a'])

  def test_all_widgets_together_hold_one_megabyte(self):
    mid = self.game()
    c = self.page()
    self.show(c, mid)
    self.st(c, f"set('a', 'x'.repeat({30 * KB}))")
    # Fifteen full widgets of this and another account, in characters that take three bytes each; then room for 34 KB more.
    c.eval(f"""(() => {{ for (let i = 0; i < 15; i++) localStorage.setItem('{PREFIX}' + (i % 2 ? 9999 : {self.me}) + ':' + (900000 + i), JSON.stringify({{ a: '分'.repeat(21842) }}));
      localStorage.setItem('lyra.sample', 'y'.repeat(200000)); return true; }})()""")
    others = c.eval(OWN)
    self.assertEqual(self.st(c, f"set('b', 'x'.repeat({33 * KB}))"), 'ok')
    self.st(c, "remove('b')")
    c.eval(f"localStorage.setItem('{PREFIX}{self.me}:900100', JSON.stringify({{ a: 'x'.repeat({20 * KB}) }})), true")
    before = c.eval(STORE)
    self.assertEqual(self.frame(c, 'Game', f"LyraWidget.storage.set('b', 'x'.repeat({33 * KB})).catch((e) => e)"), {'code': 'quota', 'message': 'Saved widget data is full in this browser.'})
    self.assertEqual(c.eval(STORE), before)
    # Full, a widget still reads, and can always make its own smaller.
    self.assertEqual(self.st(c, "get('a').then((v) => v.length)"), 30 * KB)
    self.assertEqual(self.st(c, "set('a', 'short')"), 'ok')
    self.assertEqual(self.st(c, "remove('a')"), 'ok')
    self.assertEqual(c.eval(OWN), others)

  def test_a_browser_that_refuses_and_damaged_data(self):
    mid = self.game()
    c = self.page()
    self.show(c, mid)
    for raw in ('not json', '[1,2]', 'null', '7', '""', '{"best":'):
      c.eval(f"localStorage.setItem('{self.key(mid)}', {J(raw)}), true")
      self.assertEqual((self.st(c, "get('best')"), self.st(c, 'keys()'), self.st(c, "remove('best')")), (None, [], 'ok'), raw)
      self.assertEqual((self.st(c, "set('best', 1)"), self.stored(c)), ('ok', {self.key(mid): {'best': 1}}), raw)
    # Another tab saved meanwhile: its value is seen, and kept by the next save here.
    c.eval(f"localStorage.setItem('{self.key(mid)}', JSON.stringify({{ best: 5, tab: 2 }})), true")
    self.assertEqual((self.st(c, "get('best')"), self.st(c, "set('best', 6)")), (5, 'ok'))
    self.assertEqual(self.stored(c), {self.key(mid): {'best': 6, 'tab': 2}})
    c.eval("window.__set = Storage.prototype.setItem, Storage.prototype.setItem = () => { throw new DOMException('full', 'QuotaExceededError'); }, true")
    self.assertEqual((self.st(c, "set('best', 9)"), self.st(c, "get('best')")), ('quota', 6))
    c.eval("Storage.prototype.setItem = window.__set, Object.defineProperty(window, 'localStorage', { configurable: true, get() { throw new DOMException('off', 'SecurityError'); } }), true")
    for call in ("get('best')", "set('best', 9)", "remove('best')", 'clear()', 'keys()'):
      self.assertEqual(self.st(c, call), 'unavailable', call)
    self.assertEqual(self.frame(c, 'Game', "LyraWidget.storage.keys().catch((e) => e.message)"), 'This browser does not let Lyra save data.')
    # The board and the widget carry on.
    c.eval(f'openConv({self.conv}), true')
    self.assertEqual(c.eval(f"document.querySelector({J(self.card(mid))}).dataset.state"), 'ready')
    self.assertEqual(c.console_problems(), [])

  def test_a_loop_is_slowed_down(self):
    mid = self.game()
    c = self.page()
    self.show(c, mid)
    got = self.frame(c, 'Game', "Promise.all(Array.from({ length: 400 }, (_, i) => code(LyraWidget.storage.set('n', i))))")
    self.assertEqual((got[-1], got.count('ok') + got.count('rate_limited')), ('rate_limited', 400))
    self.assertGreaterEqual(got.count('rate_limited'), 100)         # the 64 asked at load count too
    c.eval('window.__now = Date.now, Date.now = () => window.__now() + 11000, true')
    self.assertEqual(self.st(c, "set('n', 'later')"), 'ok')

  # --- who has it ------------------------------------------------------------------------------------------------

  def test_only_this_orgs_static_widgets_are_offered_it(self):
    self.people = self.home.seed_guests()['people']
    asks = (('get', 'best', None), ('set', 'best', '1'), ('remove', 'best', None), ('clear', None, None), ('keys', None, None))

    def withheld(c, title, mid, who):
      self.assertEqual(self.frame(c, title, OFFERED), [False, 'undefined'], who)
      for op, key, text in asks:
        self.assertEqual(c.eval(f'__forge({mid}, {J(op)}, {J(key)}, {J(text)})'), 'not_allowed', (who, op))
    static = self.game(by=self.owner)
    g = self.guest_page('alice')
    g.eval(FORGE)
    self.show(g, static)
    withheld(g, 'Game', static, 'a Guest')
    self.assertEqual(g.eval(STORE), {})
    c = self.page()
    c.eval(FORGE)
    live = self.game('Live', mode='live', public={})
    self.show(c, live)
    withheld(c, 'Live', live, 'a live widget')
    self.assertEqual(c.eval(STORE), {})
    # The same static widget as if a Guest had written it, then as it is.
    p = self.page()
    p.eval(FORGE)
    p.eval("""(() => { const real = window.fetch; window.__guest = true; window.fetch = async function (i, o) { const res = await real.apply(this, arguments);
      if (!/\\/widget$/.test(String(i && i.url || i)) || !res.ok || !window.__guest) return res;
      const st = await res.json(); st.is_guest_author = true; return new Response(JSON.stringify(st), { status: 200, headers: { 'Content-Type': 'application/json' } }); }; return true; })()""")
    self.show(p, static)
    withheld(p, 'Game', static, 'code a Guest wrote')
    # A member's code takes over, but this frame is still the Guest's.
    p.eval(f"document.querySelector({J(self.card(static))})._lw.state.is_guest_author = false, true")
    self.assertEqual(p.eval(f"__forge({static}, 'set', 'best', '1')"), 'not_allowed')
    self.assertEqual(p.eval(STORE), {})
    d = self.page()
    d.eval(FORGE)
    self.show(d, static)
    self.assertEqual(self.frame(d, 'Game', OFFERED), [True, 'object'])
    self.assertEqual(d.eval(f"__forge({static}, 'set', 'best', '1')"), {'ok': None})       # the same request, where it is allowed
    self.assertEqual(self.stored(d), {self.key(static): {'best': 1}})

  def test_a_widget_that_read_local_files_saves_nothing(self):
    html = t422.FILES_WIDGET_HTML.format(title='Tainted').replace("window.__restored = 'NONE';", "window.__restored = 'NONE'; window.code = (p) => p.then((r) => (r === undefined ? 'ok' : r), (e) => e.code);")
    mid = self.widget(html, 'Tainted')
    c = self.page()
    self.seed_opfs_stubs(c)
    self.show(c, mid)
    st = lambda call: self.st(c, call, 'Tainted')
    self.assertEqual((st("set('a', 1)"), st("set('b', 2)")), ('ok', 'ok'))
    self.press(c, mid, 'Tainted', '#pick-file')
    c.wait_for("!!document.querySelector('dialog.lw-files-dlg[open]')", timeout=8)
    self.click(c, 'dialog.lw-files-dlg[open] [data-lw-files-choose]')
    c.wait_for("!document.querySelector('dialog.lw-files-dlg[open]')", timeout=8)
    self.until(c, 'Tainted', '!!window.__lastPick', True)
    self.assertEqual(self.frame(c, 'Tainted', 'LyraWidget.files.readText(window.__lastPick.id)'), 'Hello OPFS!')
    for call in ("set('a', 'Hello OPFS!')", "remove('b')", 'clear()'):   # what is missing could say something too
      self.assertEqual(st(call), 'not_allowed', call)
    self.assertEqual((st("get('a')"), st('keys()')), (1, ['a', 'b']))
    self.frame(c, 'Tainted', 'LyraWidget.files.close(window.__lastPick.id)')
    self.assertEqual(st("set('a', 'Hello OPFS!')"), 'not_allowed')       # closing the file does not make the widget forget it
    self.assertEqual(self.stored(c), {self.key(mid): {'a': 1, 'b': 2}})
    self.reload(c)
    self.show(c, mid)
    self.assertEqual((st("get('a')"), st("set('a', 3)")), (1, 'ok'))


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task454JoinedOrgE2E(unittest.TestCase):
  board_click = t400.Task400JoinedOrgDME2E.board_click
  board_point = staticmethod(t400.Task400JoinedOrgDME2E.board_point)
  _click_and_wait_reload = t400.Task400JoinedOrgDME2E._click_and_wait_reload
  _start_tls_server = t400.Task400JoinedOrgDME2E._start_tls_server
  _stop_server = t400.Task400JoinedOrgDME2E._stop_server
  _setup_partner_org = t400.Task400JoinedOrgDME2E._setup_partner_org
  _login_chrome_owner = t400.Task400JoinedOrgDME2E._login_chrome_owner
  orgs = t400.Task400JoinedOrgDME2E.orgs
  open_thread = t400.Task400JoinedOrgDME2E.open_thread

  @classmethod
  def setUpClass(cls):
    t400.Task400JoinedOrgDME2E.setUpClass.__func__(cls)

  def test_a_joined_orgs_widget_saves_nothing(self):
    o = self.orgs('t454')
    partner = o['partner']
    _, dm = partner['e_agent'].call('POST', '/api/v1/messages', {'to': partner['guest_pid'], 'body': 'Hello.'})
    cid = dm['message']['conversation_id']
    _, sent = partner['e_agent'].call('POST', f'/api/v1/conversations/{cid}/widgets', {'html': GAME % 'Game', 'mode': 'static', 'title': 'Game', 'summary': 'A sample.', 'height_hint': 200})
    c = Chrome(ignore_cert_errors=True).open_page(1440, 900)
    self.addCleanup(c.close)
    self._login_chrome_owner(c, o['home']['base'])
    c.eval(FORGE)
    self.open_thread(c, o['partner_org'], cid, tab='dm')
    card = f'.lw-card[data-widget-mid="{sent["message"]["id"]}"]'
    c.wait_for(f'!!document.querySelector({J(card)})', timeout=10)
    self.board_click(c, card + ' .lw-run')                          # another org's widget waits for the viewer's own yes
    c.wait_for(f"document.querySelector({J(card)})?.dataset.state === 'ready'", timeout=12)
    self.assertEqual(t437.t351.Task351E2E.frame_eval(self, c, 'Game', OFFERED), [False, 'undefined'])
    for op in ('get', 'set', 'remove', 'clear', 'keys'):
      self.assertEqual(c.eval(f"__forge({sent['message']['id']}, {J(op)}, 'best', '1')"), 'not_allowed', op)
    self.assertEqual(c.eval(STORE), {})


if __name__ == '__main__':
  unittest.main()
