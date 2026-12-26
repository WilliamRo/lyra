"""Task #447: smoother floating windows and faster opens, with no extra work for the server.

1. A drag carries the finished card as one layer: no layout per frame, and left/top are written once, at the end. Escape
   puts it back, losing the window keeps it, and a window resize mid-drag still clamps it. The same holds on a zoomed board.
2. A resize sizes the frame in the frame it was asked for (no height transition behind the pointer), and the widget hears
   of a new height only when there is one.
3. Opening a widget reads its state once. The empty shell loads beside the bundle, not after it, and any load that ends
   without running removes it with nothing sent into it.
4. The Owner's browser keeps verified bundles across reloads: hashed again before they run, bounded, one database per
   viewer, gone at sign-out. Guests and joined orgs' widgets are never stored.
5. Pointing at an Atrium app fetches only versioned static files.
"""

import collections
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sys
import threading
import time
import unittest

TESTS = Path(__file__).resolve().parent
for _p in (TESTS.parent, TESTS, TESTS / 'js'):
  if str(_p) not in sys.path:
    sys.path.insert(0, str(_p))

import test_board_e2e as board  # noqa: E402
import test_task351_e2e as t351  # noqa: E402
import test_task366_e2e as t366  # noqa: E402
import test_task437_bridge_e2e as t437  # noqa: E402
from cdp import Chrome  # noqa: E402
from lyra_server import web  # noqa: E402

J = json.dumps
STATIC = TESTS.parent / 'lyra_server' / 'static'
DB = 'lyra-widget-bundles-v1-'
HTML = """<!doctype html><html><head><title>%s</title></head><body><p id="n"></p><script>
  LyraWidget.onState((st) => { document.querySelector('#n').textContent = 'n ' + st.public.n; });
</script></body></html>"""

# Every page: what the widget frames posted, and answers to the widget API that a test holds or replaces.
SPY = """(() => {
  window.__lw = []; window.__rules = [];
  window.addEventListener('message', (e) => { if (e.origin === 'null' && e.data && /^lw:/.test(e.data.type)) window.__lw.push(e.data.type); }, true);
  const real = window.fetch;
  window.fetch = async function (input, init) {
    const url = String(input && input.url || input), rule = window.__rules.find((r) => new RegExp(r.match).test(url));
    if (!rule) return real.apply(this, arguments);
    window.__rules.splice(window.__rules.indexOf(rule), 1);
    const res = await real.apply(this, arguments);
    if (rule.hold) { window.__held = true; await new Promise((r) => { window.__release = r; }); }
    return rule.status ? new Response(JSON.stringify({ error: 'test' }), { status: rule.status, headers: { 'Content-Type': 'application/json' } }) : res;
  };
})();"""
# The bundle database of one viewer, or null when there is none.
READ_DB = """(async (name) => { if (!(await indexedDB.databases()).some((d) => d.name === name)) return null;
  const db = await new Promise((r, j) => { const q = indexedDB.open(name); q.onsuccess = () => r(q.result); q.onerror = j; });
  const all = (s, m) => new Promise((r) => { const q = db.transaction(s).objectStore(s)[m](); q.onsuccess = () => r(q.result); });
  const [keys, html, used, rows] = [await all('html', 'getAllKeys'), await all('html', 'getAll'), await all('used', 'getAllKeys'), await all('used', 'getAll')];
  db.close(); return { keys, sizes: html.map((h) => h.length), used, rows }; })(%s)"""
WRITE_DB = """(async (name, items) => {
  const db = await new Promise((r, j) => { const q = indexedDB.open(name, 1); q.onsuccess = () => r(q.result); q.onerror = j;
    q.onupgradeneeded = () => { q.result.createObjectStore('html'); q.result.createObjectStore('used'); }; });
  const tx = db.transaction(['html', 'used'], 'readwrite');
  for (const [sha, html, at, bytes] of items) { tx.objectStore('html').put(html, sha); tx.objectStore('used').put({ at, bytes }, sha); }
  await new Promise((r) => { tx.oncomplete = r; }); db.close(); return true; })(%s, %s)"""


def sha(text):
  return hashlib.sha256(text.encode()).hexdigest()


class Task447StaticTests(unittest.TestCase):
  def test_the_shell_address_names_the_file_and_the_policy_it_is_served_under(self):
    """The browser keeps the shell and its headers for good, so a change to either must change its address."""
    policy = '\n'.join((web.WIDGET_FRAME_CSP, web.WIDGET_FRAME_PERMISSIONS_POLICY, web.WIDGET_FRAME_CONNECTION_ALLOWLIST))
    want = f"?v={hashlib.sha256((STATIC / 'widget-frame.html').read_bytes()).hexdigest()[:8]}&p={sha(policy)[:8]}"
    got = re.search(r"const SHELL_QUERY = '([^']*)';", (STATIC / 'widgets.js').read_text(encoding='utf-8')).group(1)
    self.assertEqual(got, want, 'widget-frame.html or its policy changed: set SHELL_QUERY in widgets.js to the second value, then restamp')


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task447E2E(unittest.TestCase):
  click = board_click = board.WiredBoardTests.board_click
  board_signin = board.WiredBoardTests.board_signin
  guest_page = t366.Task366E2E.guest_page
  frame = t437.Task437BridgeE2E.frame
  until = t437.Task437BridgeE2E.until

  def setUp(self):
    home = self.home = board.SeededBoard()
    self.addCleanup(home.close)
    home.seed()
    self.conv = home.task_conv
    self.owner_id = home.owner.call('GET', '/api/v1/board')['owner']['id']
    self.away = next(cv['id'] for cv in home.owner.call('GET', '/api/v1/conversations')['conversations']
                     if cv['kind'] == 'owner_agent' and any(m['handle'] == 'dario' for m in cv['members']))
    # The test server runs in this process, so every GET it answers can be counted (and slowed) here.
    self.log, self.delay, real, log, case = [], 0, web.Handler.do_GET, [], self
    self.log = log

    def do_GET(handler):
      row = [handler.path, time.monotonic(), None]
      log.append(row)
      if case.delay and '/events' not in handler.path:
        time.sleep(case.delay)
      try:
        return real(handler)
      finally:
        row[2] = time.monotonic()

    web.Handler.do_GET = do_GET
    self.addCleanup(setattr, web.Handler, 'do_GET', real)

  # --- helpers ---------------------------------------------------------------------------------------------------

  def widget(self, title, html=None, **extra):
    return self.home.agents['dario'].call('POST', f'/api/v1/conversations/{self.conv}/widgets', dict(
      {'html': html or HTML % title, 'mode': 'live', 'title': title, 'summary': title, 'height_hint': 200, 'public': {'n': 1}}, **extra))['message']['id']

  def page(self, width=1440, height=900, theme='light', script='', base=None):
    c = Chrome().open_page(width, height, mobile=width < 640)
    self.addCleanup(c.close)
    c.send('Emulation.setEmulatedMedia', {'features': [{'name': 'prefers-color-scheme', 'value': theme}]})
    c.send('Page.addScriptToEvaluateOnNewDocument', {'source': SPY + script})
    name, _, value = self.home.owner.cookie.partition('=')
    c.send('Network.setCookie', {'name': name, 'value': value, 'domain': '127.0.0.1', 'path': '/'})
    c.navigate(self.home.base + '/')
    self.settle(c)
    return c

  def settle(self, c):
    """In a chat without the widget, so that opening one always starts from nothing."""
    c.wait_for('!!S.board && document.readyState === "complete"', timeout=20)
    c.eval(f'setTab("chats"); openConv({self.away}); true')
    c.wait_for(f'S.conv && S.conv.id === {self.away} && S.msgsConvId === {self.away}', timeout=12)

  def reload(self, c, http_cache=True):
    if not http_cache:
      c.send('Network.enable')
      c.send('Network.setCacheDisabled', {'cacheDisabled': True})
    c.eval('window.__old = true')
    c.send('Page.reload')
    c.wait_for('!window.__old && typeof S !== "undefined"', timeout=20)
    self.settle(c)
    c.eval('ensureWidgets().then(() => true)')
    del self.log[:]

  def launch(self, c, mid, **opts):
    """Start an open the way the Atrium does; returns at once."""
    c.eval(f"ensureWidgets().then((u) => {{ window.__open = null; u.openRuntime({mid}, {J(dict({'convId': self.conv, 'focus': True}, **opts))})"
           f".then((r) => {{ window.__open = r; }}); return true; }})")

  def open(self, c, mid, **opts):
    self.launch(c, mid, **opts)
    c.wait_for(f"document.querySelector({J(self.card(mid))})?.dataset.state === 'ready'", timeout=12)

  def card(self, mid):
    return f'#widget-stage .lw-card[data-widget-mid="{mid}"]'

  def asked(self):
    """Widget requests the server saw since the last clear, by kind."""
    kinds = (('bundle', r'/widget/bundle\?'), ('state', r'/widget$'), ('location', r'/location'), ('shell', r'/widget-frame\.html'))
    return dict(collections.Counter(k for path, *_ in list(self.log) for k, rx in kinds if re.search(rx, path)))

  def db(self, c, pid=None):
    return c.eval(READ_DB % J(DB + str(pid or self.owner_id)))

  def stored(self, c, digest):
    end = time.time() + 5
    while time.time() < end:
      got = self.db(c)
      if got and digest in got['keys']:
        return got
      time.sleep(.05)
    self.fail(f'{digest} was never stored: {got}')

  def clean(self, c):
    # The seeded avatars name files that are not there.
    self.assertEqual([p for p in c.console_problems() if '/static/avatars/' not in p], [])

  # --- 1, 2: the gestures ------------------------------------------------------------------------------------------

  def float_at(self, c, mid, x=520, y=200, w=400, h=300):
    c.eval(f"localStorage.setItem('lyra.widgets.floatRect.v1:local:{mid}', {J(J({'x': x, 'y': y, 'w': w, 'h': h}))}), true")
    self.open(c, mid, skipAnim=True)

  def zoom(self, c):
    alt = {'key': 'Alt', 'code': 'AltLeft', 'windowsVirtualKeyCode': 18}
    c.send('Input.dispatchKeyEvent', dict(alt, type='keyDown', modifiers=1))
    c.send('Input.dispatchMouseEvent', {'type': 'mouseWheel', 'x': 300, 'y': 450, 'deltaX': 0, 'deltaY': -240, 'modifiers': 1})
    c.wait_for('viewportScale() > 1.5', timeout=5)
    c.send('Input.dispatchKeyEvent', dict(alt, type='keyUp'))
    time.sleep(.4)

  def mouse(self, c, kind, x, y):
    c.send('Input.dispatchMouseEvent', dict({'type': kind, 'x': x, 'y': y, 'button': 'left', 'buttons': 0 if kind == 'mouseReleased' else 1},
                                            **({} if kind == 'mouseMoved' else {'clickCount': 1})))

  def tick(self, c):
    c.eval('new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(() => r(true))))')

  def look(self, c, mid):
    return c.eval(f"""(() => {{ const e = document.querySelector({J(self.card(mid))}), W = e._lw, r = e.getBoundingClientRect(), z = viewportScale();
      const f = W.frame.getBoundingClientRect(), b = W.body.getBoundingClientRect();
      return {{ at: [r.left, r.top, r.width, r.height].map((v) => Math.round(v * 10) / 10), style: [e.style.left, e.style.top], transform: e.style.transform,
        cls: ['is-dragging', 'is-resizing'].filter((k) => e.classList.contains(k)), placed: W.placedRect, zoom: z, frameH: f.height / z, styleH: parseFloat(W.frame.style.height),
        over: b.bottom - r.bottom, saved: JSON.parse(localStorage.getItem('lyra.widgets.floatRect.v1:local:{mid}')), nonce: W.nonce }}; }})()""")

  def grab(self, c, mid, part):
    """Press on the title or the resize grip and start moving; returns the pointer's place."""
    at = c.eval(f"(() => {{ const r = document.querySelector({J(self.card(mid) + ' ' + part)}).getBoundingClientRect(); return [r.left + Math.min(20, r.width / 2), r.top + r.height / 2]; }})()")
    self.mouse(c, 'mouseMoved', *at)
    self.mouse(c, 'mousePressed', *at)
    return at

  def layouts(self, c):
    return next(m['value'] for m in c.send('Performance.getMetrics')['metrics'] if m['name'] == 'LayoutCount')

  def test_a_drag_carries_one_layer_and_lands_once(self):
    for i in range(40):
      self.home.agents['gem'].call('POST', f'/api/v1/conversations/{self.conv}/messages', {
        'body': f'Filler {i}: **bold** `code`\n\n- a\n- b\n\n| a | b |\n|---|---|\n| 1 | 2 |'})
    mid = self.widget('Drag me')
    c = self.page()
    self.float_at(c, mid)
    # Freeze background SSE presence sweeps so SeededBoard's timer cannot inject an unrelated board repaint mid-drag.
    c.eval('stopEvents(), true')
    self.tick(c)
    c.send('Performance.enable')
    for zoomed in (False, True):
      with self.subTest(zoomed=zoomed):
        if zoomed:
          self.zoom(c)
        before = self.look(c, mid)
        x, y = self.grab(c, mid, '.lw-title')
        released = False
        try:
          self.mouse(c, 'mouseMoved', x - 20, y - 10)
          self.tick(c)
          n0, moves = self.layouts(c), 60
          for i in range(moves):
            k = i / moves * math.tau
            self.mouse(c, 'mouseMoved', x - 60 + 40 * math.cos(k), y - 30 + 30 * math.sin(k))
            c.eval('new Promise((r) => requestAnimationFrame(() => r(true)))')
          self.mouse(c, 'mouseMoved', x - 90, y + 44)
          self.tick(c)
          laid_out = self.layouts(c) - n0
          self.assertLessEqual(laid_out, 6, 'one layout for every move is what this replaced')
          mid_drag = self.look(c, mid)
          self.assertEqual(mid_drag['cls'], ['is-dragging'])
          self.assertIn('translate3d', mid_drag['transform'])
          self.assertEqual(mid_drag['style'], before['style'], 'left/top wait for the end of the drag')
          for axis, moved in ((0, -90), (1, 44)):
            self.assertAlmostEqual(mid_drag['at'][axis], before['at'][axis] + moved, delta=1.5)
          self.mouse(c, 'mouseReleased', x - 90, y + 44)
          released = True
          self.tick(c)
          after = self.look(c, mid)
          self.assertEqual((after['cls'], after['transform']), ([], ''))
          self.assertNotEqual(after['style'], before['style'])
          for a, b in zip(after['at'], mid_drag['at']):
            self.assertAlmostEqual(a, b, delta=1, msg='the card does not jump when it lands')
          self.assertEqual({k: after['saved'][k] for k in 'xywh'}, {k: after['placed'][k] for k in 'xywh'})
          self.assertEqual(after['nonce'], before['nonce'], 'the widget kept running')
        finally:
          if not released:
            self.mouse(c, 'mouseReleased', x - 90, y + 44)
            self.tick(c)
    self.clean(c)

  def test_escape_returns_it_and_losing_the_window_keeps_it(self):
    mid = self.widget('Undo me')
    c = self.page()
    self.float_at(c, mid)
    start = self.look(c, mid)
    x, y = self.grab(c, mid, '.lw-title')
    self.mouse(c, 'mouseMoved', x + 120, y + 60)
    self.tick(c)
    self.assertNotEqual(self.look(c, mid)['at'], start['at'])
    for kind in ('keyDown', 'keyUp'):
      c.send('Input.dispatchKeyEvent', {'type': kind, 'key': 'Escape', 'code': 'Escape', 'windowsVirtualKeyCode': 27})
    self.tick(c)
    back = self.look(c, mid)
    self.assertEqual((back['at'], back['style'], back['transform'], back['cls'], back['saved']),
                     (start['at'], start['style'], '', [], start['saved']))
    self.mouse(c, 'mouseReleased', x + 120, y + 60)
    # The window loses focus with the button down: the card stays where it had got to.
    x, y = self.grab(c, mid, '.lw-title')
    self.mouse(c, 'mouseMoved', x + 70, y - 40)
    self.tick(c)
    c.eval("window.dispatchEvent(new Event('blur')), true")
    self.tick(c)
    kept = self.look(c, mid)
    self.assertEqual((kept['transform'], kept['cls']), ('', []))
    self.assertEqual([round(kept['at'][0] - start['at'][0]), round(kept['at'][1] - start['at'][1])], [70, -40])
    self.mouse(c, 'mouseMoved', x + 200, y + 100)
    self.mouse(c, 'mouseReleased', x + 200, y + 100)
    self.tick(c)
    self.assertEqual(self.look(c, mid)['at'], kept['at'])
    self.clean(c)

  def test_a_fast_first_move_and_an_early_click_are_not_lost(self):
    mid = self.widget('Quick hands')
    c = self.page()
    self.float_at(c, mid)
    start = self.look(c, mid)
    # The first move after the press is already over the widget's own frame, which must not keep it.
    for part, moved in (('.lw-title', [30, 120, 0, 0]), ('.lw-grip', [30, 120, -90, -70])):
      with self.subTest(part=part):
        x, y = self.grab(c, mid, part)
        dx, dy = (30, 120) if part == '.lw-title' else (-90, -70)
        self.mouse(c, 'mouseMoved', x + dx, y + dy)
        self.mouse(c, 'mouseReleased', x + dx, y + dy)
        self.tick(c)
        self.assertEqual([round(a - b) for a, b in zip(self.look(c, mid)['at'], start['at'])], moved)
    # A press alone moves nothing and saves nothing new.
    saved = self.look(c, mid)['saved']
    x, y = self.grab(c, mid, '.lw-title')
    self.mouse(c, 'mouseReleased', x, y)
    self.assertEqual((self.look(c, mid)['saved'], self.look(c, mid)['cls'], c.eval("document.body.classList.contains('is-lw-dragging')"),
                      c.eval(f"document.querySelector({J(self.card(mid))})._lw.frame.style.pointerEvents")), (saved, [], False, ''))
    # Full view pressed while the card is still gliding in: the button does not slip away from under the pointer.
    c.eval(f"ensureWidgets().then((u) => u.closeRuntime('local:{mid}')).then(() => true)")
    self.launch(c, mid)
    c.wait_for(f"document.querySelector({J(self.card(mid))})?._lw.floatAnim?.playState === 'running'", timeout=8, interval=.005)
    x, y = self.grab(c, mid, '.lw-tool[aria-label="Open full view"]')
    self.mouse(c, 'mouseReleased', x, y)
    c.wait_for(f"document.querySelector({J(self.card(mid))})?.classList.contains('is-expanded')", timeout=3)
    self.clean(c)

  def test_a_drag_covers_the_composer_and_follows_a_smaller_window(self):
    mid = self.widget('Low')
    c = self.page()
    self.float_at(c, mid)
    c.eval(f'openConv({self.conv}), true')
    c.wait_for(f'S.conv.id === {self.conv} && S.msgsConvId === {self.conv}', timeout=10)
    x, y = self.grab(c, mid, '.lw-title')
    self.mouse(c, 'mouseMoved', x + 10, y + 900)
    self.tick(c)
    got = c.eval(f"""(() => {{ const r = document.querySelector({J(self.card(mid))}).getBoundingClientRect(), k = document.querySelector('#composer').getBoundingClientRect();
      const top = document.elementFromPoint(Math.max(r.left, k.left) + 30, (Math.max(k.top, r.top) + Math.min(k.bottom, r.bottom)) / 2);
      return [Math.round(r.bottom), innerHeight, r.bottom > k.top + 20, !!top.closest('.lw-card')]; }})()""")
    self.assertEqual(got, [got[1] - 8, got[1], True, True])
    # A smaller window while the button is still down: the card is inside it at once, and the drag goes on from there.
    c.send('Emulation.setDeviceMetricsOverride', {'width': 1100, 'height': 700, 'deviceScaleFactor': 1, 'mobile': False})
    c.wait_for('innerHeight === 700', timeout=5)
    self.tick(c)
    self.tick(c)
    now = self.look(c, mid)
    self.assertEqual(round(now['at'][1] + now['at'][3]), 692)
    self.mouse(c, 'mouseMoved', x - 100, y + 60)
    self.tick(c)
    moved = self.look(c, mid)
    self.assertEqual([round(moved['at'][0]), round(moved['at'][1])], [420, 260])
    self.mouse(c, 'mouseReleased', x - 100, y + 60)
    self.tick(c)
    self.assertEqual(self.look(c, mid)['at'], moved['at'])
    self.clean(c)

  def test_a_resize_keeps_up_with_the_pointer(self):
    mid = self.widget('Stretch me')
    c = self.page()
    self.float_at(c, mid, w=420)
    c.eval(f"""(() => {{ const W = document.querySelector({J(self.card(mid))})._lw, real = W.port.postMessage.bind(W.port);
      window.__sizes = []; W.port.postMessage = (m, t) => {{ if (m && m.type === 'lw:viewport') window.__sizes.push(m); return t ? real(m, t) : real(m); }}; return true; }})()""")
    transitions = f"['.lw-body', '.lw-frame'].map((s) => getComputedStyle(document.querySelector({J(self.card(mid))} + ' ' + s)).transitionProperty)"
    self.assertEqual(c.eval(transitions), ['height', 'height'])
    start = self.look(c, mid)
    x, y = self.grab(c, mid, '.lw-grip')
    # Wider and narrower at one height, down to where the header folds: the widget hears of nothing.
    for dx in (30, 60, -10, -60, -90):
      self.mouse(c, 'mouseMoved', x + dx, y)
      c.eval('new Promise((r) => requestAnimationFrame(() => r(true)))')
      now = self.look(c, mid)
      self.assertAlmostEqual(now['at'][2], start['at'][2] + dx, delta=1.5)
      self.assertLessEqual(now['over'], 1, 'the frame never hangs out of the card')
    self.mouse(c, 'mouseMoved', x, y)
    self.tick(c)
    self.assertEqual(c.eval('new Set(window.__sizes.map((m) => JSON.stringify(m))).size === window.__sizes.length'), True, 'no height is sent twice')
    self.assertEqual(c.eval(transitions), ['none', 'none'])
    for dy in (40, 90, 150, 60):
      self.mouse(c, 'mouseMoved', x, y + dy)
      self.tick(c)
      now = self.look(c, mid)
      self.assertEqual(now['cls'], ['is-resizing'])
      self.assertAlmostEqual(now['at'][3], start['at'][3] + dy, delta=1.5)
      self.assertAlmostEqual(now['frameH'], now['styleH'], delta=1, msg='the frame is already that tall, not on its way')
    self.mouse(c, 'mouseReleased', x, y + 60)
    self.tick(c)
    after = self.look(c, mid)
    self.assertEqual((after['cls'], after['saved']['h']), ([], start['placed']['h'] + 60))
    self.assertEqual(c.eval(transitions), ['height', 'height'])
    self.clean(c)

  # --- 3: one read, and a shell that never outlives its load ---------------------------------------------------------

  def test_an_open_reads_the_state_once_and_a_reload_reads_nothing_else(self):
    first, second = self.widget('First'), self.widget('Second', html=HTML % 'Second' + '<!-- other bytes -->')
    c = self.page()
    c.eval('ensureWidgets().then(() => true)')
    del self.log[:]
    self.delay = .09
    self.open(c, first)
    self.assertEqual(self.asked(), {'state': 1, 'bundle': 1, 'shell': 1})
    at = {k: next(r for r in self.log if re.search(rx, r[0])) for k, rx in (('bundle', '/widget/bundle'), ('shell', 'widget-frame'))}
    self.assertLess(at['shell'][1], at['bundle'][2], 'the shell is asked for while the bundle is still on its way')
    del self.log[:]
    self.open(c, second)
    self.assertEqual(self.asked(), {'state': 1, 'bundle': 1}, 'the browser kept the shell')
    self.stored(c, sha(HTML % 'First'))
    self.stored(c, sha(HTML % 'Second' + '<!-- other bytes -->'))
    self.reload(c)
    self.open(c, first)
    self.assertEqual(self.asked(), {'state': 1})
    # The browser's own cache is not what does it: without that, only the shell comes back.
    self.reload(c, http_cache=False)
    self.open(c, second)
    self.assertEqual(self.asked(), {'state': 1, 'shell': 1})
    self.until(c, 'Second', "document.querySelector('#n').textContent", 'n 1')
    self.assertEqual(c.eval("document.querySelectorAll('.lw-shell').length"), 0)
    self.clean(c)

  def test_news_during_that_read_is_read_again(self):
    mid = self.widget('Newest')
    c = self.page()
    c.eval('ensureWidgets().then(() => true)')
    del self.log[:]
    c.eval("window.__rules.push({ match: '/widget$', hold: true }), true")      # the answer (n = 1) is on its way …
    self.launch(c, mid)
    c.wait_for('window.__held', timeout=8)
    self.home.agents['dario'].call('PATCH', f'/api/v1/messages/{mid}/widget', {'expected_rev': 1, 'public': {'n': 2}})
    time.sleep(.8)                                                               # … when the event for n = 2 comes in
    c.eval('window.__release(), true')
    c.wait_for(f"document.querySelector({J(self.card(mid))})?.dataset.state === 'ready'", timeout=12)
    self.until(c, 'Newest', "document.querySelector('#n').textContent", 'n 2')
    self.assertEqual(self.asked()['state'], 2)
    self.clean(c)

  def test_a_load_that_ends_early_leaves_no_shell_and_boots_nothing(self):
    mids = {name: self.widget(f'Ends {name}') for name in ('404', '403', 'closed')}
    c = self.page()
    c.eval('ensureWidgets().then(() => true)')
    frames = "document.querySelectorAll('#widget-stage iframe').length"
    for name, mid in mids.items():
      with self.subTest(name=name):
        c.eval(f"window.__lw.length = 0; window.__held = false; window.__rules.push({{ match: '/widget/bundle', hold: true, status: {name if name != 'closed' else 'null'} }}), true")
        self.launch(c, mid)
        c.wait_for("window.__held && window.__lw.includes('lw:shell')", timeout=10)
        self.assertEqual(c.eval(f"[{frames}, document.querySelectorAll('#widget-stage .lw-shell').length]"), [1, 1])
        shell = c.eval("""(() => { const f = document.querySelector('#widget-stage .lw-shell'), s = getComputedStyle(f);
          return [f.getAttribute('sandbox'), f.getAttribute('aria-hidden'), f.tabIndex, s.visibility]; })()""")
        self.assertEqual(shell, ['allow-scripts', 'true', -1, 'hidden'])
        if name == 'closed':
          c.eval(f"ensureWidgets().then((u) => u.closeRuntime('local:{mid}')).then(() => true)")
          c.wait_for(f'{frames} === 0', timeout=4)
          c.eval('window.__release(), true')
          time.sleep(.5)
          self.assertIsNone(c.eval(f"document.querySelector({J(self.card(mid))})"))
        else:
          c.eval('window.__release(), true')
          c.wait_for(f"!['loading', 'ready'].includes(document.querySelector({J(self.card(mid))})?.dataset.state)", timeout=8)
        self.assertEqual(c.eval(f"[{frames}, window.__lw.filter((t) => t !== 'lw:shell')]"), [0, []])
        c.eval(f"ensureWidgets().then((u) => u.closeRuntime('local:{mid}')).then(() => true)")

  # --- 4: the kept bundles --------------------------------------------------------------------------------------------

  def test_a_changed_copy_is_never_run_and_is_replaced(self):
    mid, html = self.widget('Trusted'), HTML % 'Trusted'
    c = self.page()
    self.open(c, mid)
    self.stored(c, sha(html))
    self.reload(c, http_cache=False)
    evil = html.replace('<p id="n">', '<p id="evil">')
    self.assertTrue(c.eval(WRITE_DB % (J(DB + str(self.owner_id)), J([[sha(html), evil, 1, len(evil)]]))))
    self.open(c, mid)
    self.assertEqual(self.asked()['bundle'], 1, 'read from the server again')
    self.assertEqual(self.frame(c, 'Trusted', "[!!document.querySelector('#evil'), document.querySelector('#n').textContent]"), [False, 'n 1'])
    end = time.time() + 5
    while time.time() < end and self.db(c)['sizes'] != [len(html)]:
      time.sleep(.05)
    self.assertEqual(self.db(c)['sizes'], [len(html)])
    # Another viewer's copy, even a good one, is not this viewer's: it is not looked at.
    self.assertTrue(c.eval(WRITE_DB % (J(DB + '9999'), J([[sha(html), html, 1, len(html)]]))))
    c.eval(f"new Promise((r) => {{ const q = indexedDB.deleteDatabase({J(DB + str(self.owner_id))}); q.onsuccess = () => r(true); }})")
    self.reload(c, http_cache=False)
    self.open(c, mid)
    self.assertEqual(self.asked()['bundle'], 1)
    self.clean(c)

  def test_sign_out_and_an_account_purge_drop_every_copy(self):
    mid, digest = self.widget('Private'), sha(HTML % 'Private')
    c = self.page()
    self.open(c, mid)
    self.stored(c, digest)
    # Another tab signed this account out: nothing is left in the database or in memory.
    c.eval(f"ensureWidgets().then((u) => {{ u.closeRuntime('local:{mid}'); u.onAuthPurge('{self.owner_id}'); return true; }})")
    end = time.time() + 5
    while time.time() < end and self.db(c) is not None:
      time.sleep(.05)
    self.assertIsNone(self.db(c))
    del self.log[:]
    c.send('Network.enable')
    c.send('Network.setCacheDisabled', {'cacheDisabled': True})
    self.open(c, mid)
    self.assertEqual(self.asked()['bundle'], 1)
    self.stored(c, digest)
    # Sign-out drops it too, also on a page that never opened a widget.
    self.assertFalse(c.eval('window.__old = true, false'))
    c.send('Page.reload')
    c.wait_for('!window.__old && !!S.board && document.readyState === "complete"', timeout=20)
    self.assertFalse(c.eval('!!window.LyraWidgets'))
    self.assertIn(digest, self.db(c)['keys'])
    c.eval('signOut().then(() => true)')
    c.wait_for("!document.querySelector('#login').hidden", timeout=8)
    end = time.time() + 5
    while time.time() < end and self.db(c) is not None:
      time.sleep(.05)
    self.assertIsNone(self.db(c))

  def test_the_store_stays_small_and_nothing_waits_for_it(self):
    mid, html = self.widget('Bounded'), HTML % 'Bounded'
    mb = 1024 * 1024
    c = self.page()
    name = J(DB + str(self.owner_id))
    c.eval('ensureWidgets().then(() => true)')
    for label, rows, want in (
        ('count', [[f'{i:064x}', 'x', 1000 + i, 1] for i in range(40)], [f'{i:064x}' for i in range(9, 40)]),
        ('bytes', [[f'{i:064x}', 'x', 1000 + i, 3 * mb] for i in range(4)], [f'{i:064x}' for i in (2, 3)])):
      with self.subTest(label=label):
        c.eval(f"new Promise((r) => {{ const q = indexedDB.deleteDatabase({name}); q.onsuccess = () => r(true); }})")
        self.assertTrue(c.eval(WRITE_DB % (name, J(rows))))
        self.reload(c)
        self.open(c, mid)
        got = self.stored(c, sha(html))
        self.assertEqual(sorted(got['keys']), sorted(want + [sha(html)]), 'the least recently used go first')
        self.assertEqual(sorted(got['used']), sorted(got['keys']))
    self.clean(c)
    # No IndexedDB, or one that never answers: the widget opens from the server all the same.
    for label, script in (('missing', "Object.defineProperty(window, 'indexedDB', { value: undefined });"),
                          ('silent', "IDBFactory.prototype.open = () => ({});"),
                          ('refused', "IDBFactory.prototype.open = () => { throw new DOMException('no', 'SecurityError'); };")):
      with self.subTest(label=label):
        p = self.page(script=script)
        t0 = time.time()
        self.open(p, mid)
        self.assertLess(time.time() - t0, 5)
        self.until(p, 'Bounded', "document.querySelector('#n').textContent", 'n 1')
        self.clean(p)

  def test_a_guests_browser_keeps_nothing(self):
    self.people = self.home.seed_guests()['people']
    mid = self.widget('For guests')
    g = self.guest_page('alice')
    for _ in range(2):
      g.eval(f'openConv({self.conv}), true')
      g.wait_for(f"""document.querySelector('.lw-card[data-widget-mid="{mid}"]')?.dataset.state === 'ready'""", timeout=15)
      time.sleep(.4)
      self.assertEqual(g.eval(f"indexedDB.databases().then((all) => all.map((d) => d.name).filter((n) => n.startsWith({J(DB)})))"), [])
      g.eval('window.__old = true')
      g.send('Page.reload')
      g.wait_for('!window.__old && typeof S !== "undefined" && !!S.board', timeout=20)
    self.assertEqual(sum('/widget/bundle' in p for p, *_ in self.log), 2)

  # --- 5: pointing at an app -----------------------------------------------------------------------------------------

  def test_pointing_at_an_app_fetches_static_files_only(self):
    mids = [self.widget(f'App {i}') for i in range(3)]
    rev = self.home.owner.call('GET', '/api/v1/atrium')['rev']
    self.home.owner.call('POST', '/api/v1/atrium/ops', {'expected_rev': rev, 'ops': [{'op': 'pin', 'widget_message_id': m} for m in mids]})
    tile = f'#atrium-bar [data-at-mid="{mids[0]}"]'
    for way in ('pointer', 'focus', 'data saver'):
      with self.subTest(way=way):
        c = self.page()
        c.wait_for(f'!!document.querySelector({J(tile)})', timeout=12)
        time.sleep(1)                                                # idle work is done
        self.assertFalse(c.eval('!!window.LyraWidgets'), 'nothing is loaded before that')
        if way == 'data saver':
          c.eval('LyraLazy.isSaveData = () => true, true')
        del self.log[:]
        if way == 'focus':
          c.eval(f'document.querySelector({J(tile)}).focus(), true')
        else:
          for selector in (tile, f'#atrium-bar [data-at-mid="{mids[1]}"]', f'#atrium-bar [data-at-mid="{mids[2]}"]'):
            at = c.eval(f"(() => {{ const r = document.querySelector({J(selector)}).getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; }})()")
            c.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': at[0], 'y': at[1]})
            time.sleep(.1)
        if way != 'data saver':
          c.wait_for('!!window.LyraWidgets', timeout=8)
          end = time.time() + 5
          while time.time() < end and not self.asked().get('shell'):
            time.sleep(.05)
        time.sleep(.6)
        paths = [p for p, *_ in self.log]
        self.assertEqual([p for p in paths if '/api/v1/' in p and '/events' not in p], [])
        loaded = sorted(re.sub(r'.*/|\?.*', '', p) for p in paths if re.search(r'/widgets\.(js|css)|widget-frame', p))
        if way == 'data saver':
          self.assertEqual((loaded, c.eval('!!window.LyraWidgets')), ([], False))
          continue
        self.assertEqual(loaded, ['widget-frame.html', 'widgets.css', 'widgets.js'], 'each once')
        self.assertEqual(c.eval("[...document.querySelectorAll('iframe')].length"), 0, 'the warm-up frame is gone')
        self.assertTrue(all('?v=' in p for p in paths if re.search(r'/widgets\.|widget-frame', p)), paths)
        del self.log[:]
        c.eval(f'document.querySelector({J(tile)}).click(), true')
        c.wait_for(f"document.querySelector({J(self.card(mids[0]))})?.dataset.state === 'ready'", timeout=12)
        self.assertEqual(self.asked(), {'state': 1, 'bundle': 1})
        self.clean(c)


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task447JoinedOrgE2E(unittest.TestCase):
  """Another org's widget: its shell is parallel too, but nothing of it is kept, and a new version still asks first."""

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
  joined = _j.joined
  hold_before = _j.hold_before
  del _j

  @classmethod
  def setUpClass(cls):
    base = t351.Task351JoinedOrgE2E._base
    base.setUpClass()
    cls.openssl = base.openssl

  def test_a_version_swapped_while_loading_is_never_booted_and_nothing_is_kept(self):
    o, cid, mid = self.joined('v447', 'First chart')
    partner = o['partner']
    slow = self.hold_before(partner['ext'], lambda method, path: method == 'GET' and path.startswith(f'/api/v1/messages/{mid}/widget/bundle'))
    c = Chrome(ignore_cert_errors=True).open_page(1440, 900, mobile=False)
    self.addCleanup(c.close)
    c.send('Page.addScriptToEvaluateOnNewDocument', {'source': SPY})
    self._login_chrome_owner(c, o['home']['base'])
    self.go(c, o['partner_org'], cid)
    sel = f'#ext-thread-view .lw-card[data-widget-mid="{mid}"]'
    state, frames = f"document.querySelector({J(sel)})?.dataset.state", f"document.querySelectorAll({J(sel + ' iframe')}).length"
    c.wait_for(f"{state} === 'trust'", timeout=12)
    self.assertEqual(c.eval(frames), 0, 'no shell before the viewer agrees')
    slow['on'] = True
    self.board_click(c, sel + ' .lw-run')
    self.assertTrue(slow['seen'].wait(10))
    c.wait_for(f"window.__lw.includes('lw:shell') && {frames} === 1", timeout=8)
    partner['e_agent'].call('PATCH', f'/api/v1/messages/{mid}/widget', {'expected_rev': 1, 'html': t351.PROBE_V2, 'summary': 'Second chart'})
    slow['on'] = False
    slow['go'].set()
    c.wait_for(f"{state} === 'trust' && {frames} === 0", timeout=12)
    self.assertEqual(c.eval("window.__lw.filter((t) => t !== 'lw:shell')"), [], 'neither version ran')
    self.board_click(c, sel + ' .lw-run')
    c.wait_for(f"{state} === 'ready'", timeout=12)
    time.sleep(.4)
    self.assertEqual(c.eval(f"indexedDB.databases().then((all) => all.map((d) => d.name).filter((n) => n.startsWith({J(DB)})))"), [])


if __name__ == '__main__':
  unittest.main()
