"""Headless Chromium E2E tests for Task #430:
A. A newly pinned top-level app appears at the far left of the pinned group; inside a folder it goes last.
B. The bar reads [temporary apps] | [More] [pinned apps] (Task #440 removed Done): temporary apps grow to the left, newest first, and
   the pinned apps beside Search never shift. Arrow keys follow the visual order.
C. A widget minimized from Full View goes straight back to Full View (shortcut, tile, eviction) with no reload and no
   floating frame in between; leaving Full View still returns to the saved floating rect.
"""

import json
import os
from pathlib import Path
import sys
import unittest

TESTS = Path(__file__).resolve().parent
for _p in (TESTS.parent, TESTS, TESTS / 'js'):
  if str(_p) not in sys.path:
    sys.path.insert(0, str(_p))

import qa_board as board  # noqa: E402
from cdp import CHROME_REQUIRED, Chrome, find_chrome  # noqa: E402

SHOTS = os.environ.get('TASK430_SHOT_DIR')
# The bar left to right: one word per cell plus its rect. Keys: mid:<id>, folder, more, done, |.
BAR = """(() => [...document.getElementById('atrium-bar').children].filter((e) => !e.classList.contains('atrium-drop-line')).map((e) => {
  const r = e.getBoundingClientRect();
  const k = e.classList.contains('atrium-sep') ? '|' : e.classList.contains('atrium-done') ? 'done'
    : e.getAttribute('data-at-overflow') ? 'more' : e.getAttribute('data-at-folder') ? 'folder'
    : (e.getAttribute('data-at-temp') ? 'temp:' : 'mid:') + e.getAttribute('data-at-mid');
  return { k, x: Math.round(r.left * 10) / 10, r: Math.round(r.right * 10) / 10 };
}))()"""

# Resolves once the window has the width and the bar has looked the same for four frames: it lays out again in later frames.
SETTLED = """((width) => new Promise((done, fail) => {
  const end = performance.now() + 5000; let last = '', same = 0;
  const step = () => { const now = JSON.stringify(%s); same = now === last ? same + 1 : 0; last = now;
    if (innerWidth === width && same >= 4) done(true);
    else if (performance.now() > end) fail(new Error('the bar never settled at ' + width + 'px: ' + now));
    else requestAnimationFrame(step); };
  requestAnimationFrame(step); }))""" % BAR


def _resize(c, width, height, mobile=False):
  c.send('Emulation.setDeviceMetricsOverride', {'width': width, 'height': height, 'deviceScaleFactor': 1, 'mobile': mobile})
  c.eval(f'{SETTLED}({width})')


def _press(c, key, code, vk, text=None):
  down = {'type': 'keyDown', 'key': key, 'code': code, 'windowsVirtualKeyCode': vk, 'nativeVirtualKeyCode': vk}
  if text:
    down['text'] = text
  c.send('Input.dispatchKeyEvent', down)
  c.send('Input.dispatchKeyEvent', dict({k: v for k, v in down.items() if k != 'text'}, type='keyUp'))


def _digit(c, d):
  _press(c, str(d), f'Digit{d}', 48 + d, text=str(d))


def _click(c, selector):
  pt = c.eval(f"""(() => {{ const e = document.querySelector({json.dumps(selector)}); if (!e) return null;
    const r = e.getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; }})()""")
  assert pt is not None, f'element not found: {selector}'
  c.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': pt[0], 'y': pt[1]})
  for kind in ('mousePressed', 'mouseReleased'):
    c.send('Input.dispatchMouseEvent', {'type': kind, 'x': pt[0], 'y': pt[1], 'button': 'left', 'clickCount': 1})


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task430AtriumE2E(unittest.TestCase):

  @classmethod
  def setUpClass(cls):
    if not find_chrome():
      raise RuntimeError(CHROME_REQUIRED)

  def setUp(self):
    self.home = board.SeededBoard()
    self.addCleanup(self.home.close)
    self.home.seed()
    # The upload limit is per sender, so widgets rotate through the agents' direct chats.
    self.senders = [(m['handle'], cv['id']) for cv in self.home.owner.call('GET', '/api/v1/conversations')['conversations']
                    if cv['kind'] == 'owner_agent' for m in cv['members'] if m['handle'] in self.home.agents and m['handle'] != 'old']
    self.conv_of = {}

  def _widget(self, title):
    handle, conv = self.senders[len(self.conv_of) % len(self.senders)]
    mid = self.home.agents[handle].call('POST', f'/api/v1/conversations/{conv}/widgets', {
      'html': f'<!doctype html><html><body><p>{title}</p></body></html>', 'mode': 'live', 'title': title,
      'summary': title, 'height_hint': 200, 'public': {}})['message']['id']
    self.conv_of[mid] = conv
    return mid

  def _float_temp(self, c, mid):
    c.eval(f'ensureWidgets().then((w) => w.floatById({mid}, {self.conv_of[mid]}, {{ focus: true }})); true')
    c.wait_for(f'!!document.querySelector(\'#atrium-bar [data-at-temp][data-at-mid="{mid}"]\')', timeout=10)

  def _ops(self, ops):
    cur = self.home.owner.call('GET', '/api/v1/atrium')
    return self.home.owner.call('POST', '/api/v1/atrium/ops', {'expected_rev': cur['rev'], 'ops': ops})

  def _page(self, width=1440, height=900, theme='light', reduced=False):
    c = Chrome().open_page(width, height, mobile=False)
    self.addCleanup(c.close)
    feats = [{'name': 'prefers-color-scheme', 'value': theme}]
    if reduced:
      feats.append({'name': 'prefers-reduced-motion', 'value': 'reduce'})
    c.send('Emulation.setEmulatedMedia', {'features': feats})
    c.send('Page.addScriptToEvaluateOnNewDocument', {'source': """
      window.__errs = [];
      window.addEventListener('error', (e) => window.__errs.push(String(e.message || e.error || e)));
      window.addEventListener('unhandledrejection', (e) => window.__errs.push(String(e.reason || e)));
      document.addEventListener('securitypolicyviolation', (e) => window.__errs.push(e.violatedDirective + ':' + e.blockedURI));
    """})
    name, _, val = self.home.owner.cookie.partition('=')
    c.send('Network.setCookie', {'name': name, 'value': val, 'domain': '127.0.0.1', 'path': '/'})
    c.navigate(self.home.base + '/')
    c.wait_for('!!S.board && !!document.querySelector("#atrium-bar .atrium-cell")', timeout=12)
    return c

  def _keys(self, c):
    return [e['k'] for e in c.eval(BAR)]

  def _shot(self, c, name):
    if SHOTS:
      c.screenshot(os.path.join(SHOTS, name + '.png'))

  # === A and B: order in the bar ===
  def test_bar_order_new_pins_left_and_temps_left_of_divider(self):
    mids = [self._widget(t) for t in ('Alpha', 'Beta', 'In Folder 1', 'In Folder 2', 'Temp 1', 'Temp 2')]
    alpha, beta, in1, in2, t1, t2 = mids
    self._ops([
      {'op': 'folder_create', 'name': 'Tools', 'temp_id': 'f'},
      {'op': 'pin', 'widget_message_id': in1, 'folder_id': 'f'},
      {'op': 'pin', 'widget_message_id': alpha},
    ])
    for theme in ('light', 'dark'):
      with self.subTest(theme=theme):
        c = self._page(theme=theme)
        self.assertEqual(self._keys(c), [f'mid:{alpha}', 'folder'])
        pinned0 = c.eval(BAR)
        # 1. Two temporary apps: newest far left, divider next, and the pinned apps stay put. With the first one open,
        #    Arrange plus an empty folder puts Done and the manage button in front, and neither group moves.
        self._float_temp(c, t1)
        before = c.eval(BAR)
        made = self._ops([{'op': 'folder_create', 'name': 'Empty', 'temp_id': 'e'}])
        empty = next(f['id'] for f in made['folders'] if f['name'] == 'Empty')
        c.wait_for(f'atriumUI.getState().rev === {made["rev"]}', timeout=8)
        c.eval('atriumUI.openArrange(true)')
        c.wait_for('document.getElementById("atrium-bar").classList.contains("is-arranging")', timeout=5)
        self.assertEqual(self._keys(c), ['more', f'temp:{t1}', '|', f'mid:{alpha}', 'folder'])   # Task #440: no Done
        self.assertEqual(c.eval(BAR)[1:], before)
        self._shot(c, f'bar-arrange-{theme}')
        c.eval('atriumUI.openArrange(false)')
        self._float_temp(c, t2)
        c.eval('atriumUI.openArrange(true)')            # Task #444: with room left, both temps stay beside the manage button
        self.assertEqual(self._keys(c), ['more', f'temp:{t2}', f'temp:{t1}', '|', f'mid:{alpha}', 'folder'])
        self.assertEqual(c.eval(BAR)[-2:], pinned0)
        c.eval('atriumUI.openArrange(false)')
        self.assertEqual(self._keys(c), [f'temp:{t2}', f'temp:{t1}', '|', f'mid:{alpha}', 'folder'])
        self.assertEqual(c.eval(BAR)[-2:], pinned0, 'pinned apps must not shift when temporary apps appear')
        self._shot(c, f'bar-temps-{theme}')
        # 2. Arrow keys follow the visual order, both ways and around the ends.
        c.eval(f'document.querySelector(\'#atrium-bar [data-at-mid="{t2}"]\').focus()')
        walk = []
        for _ in range(4):
          _press(c, 'ArrowRight', 'ArrowRight', 39)
          walk.append(c.eval("document.activeElement.getAttribute('data-at-folder') ? 'folder' : Number(document.activeElement.getAttribute('data-at-mid'))"))
        self.assertEqual(walk, [t1, alpha, 'folder', t2])
        _press(c, 'ArrowLeft', 'ArrowLeft', 37)
        self.assertTrue(c.eval("!!document.activeElement.getAttribute('data-at-folder')"))
        # 3. Pin one of the temporary apps live, then one more: each leads the pinned group; the folder appends.
        self._ops([{'op': 'folder_delete', 'folder_id': empty, 'items': 'move_to_top'}])
        res = self._ops([{'op': 'pin', 'widget_message_id': t1}, {'op': 'pin', 'widget_message_id': beta},
                         {'op': 'pin', 'widget_message_id': in2, 'folder_id': made['folders'][0]['id']}])
        c.wait_for(f'atriumUI.getState().rev === {res["rev"]}', timeout=8)
        self.assertEqual(self._keys(c), [f'temp:{t2}', '|', f'mid:{beta}', f'mid:{t1}', f'mid:{alpha}', 'folder'])
        self.assertEqual(c.eval(BAR)[-2:], pinned0, 'older pinned apps must not shift when a new one is added')
        _click(c, '#atrium-bar [data-at-folder]')
        c.wait_for('document.querySelectorAll(".atrium-pop.is-folder .atrium-grid-cell").length === 2', timeout=5)
        self.assertEqual(c.eval("[...document.querySelectorAll('.atrium-pop.is-folder .atrium-grid-cell')].map((e) => Number(e.getAttribute('data-at-mid')))"), [in1, in2])
        self._shot(c, f'bar-pinned-{theme}')
        self.assertEqual(c.eval('window.__errs'), [])
        c.close()
        # Back to the starting layout for the next theme.
        items = {x['widget_message_id']: x['id'] for x in res['items']}
        self._ops([{'op': 'unpin', 'item_id': items[m]} for m in (t1, beta, in2)])

  def test_width_pressure_and_temps_without_pins(self):
    mids = [self._widget(f'App {i}') for i in range(7)]
    temp = mids.pop()
    self._ops([{'op': 'pin', 'widget_message_id': m} for m in mids] + [{'op': 'folder_create', 'name': 'Later'}])
    c = self._page(width=1100, height=800)
    # 1. Two cells: the temporary app is kept, then the divider, then More with every pinned app. Tab labels differ between
    #    fonts, so narrow the window until exactly two fit.
    self._float_temp(c, temp)
    for width in range(1090, 960, -10):
      _resize(c, width, 800)
      if c.eval('document.querySelectorAll("#atrium-bar .atrium-cell").length') <= 2:
        break
    self.assertEqual(self._keys(c), [f'temp:{temp}', '|', 'more'])
    # 2. More room: More sits left of the pinned apps, and the newest pins are the ones that stay visible.
    _resize(c, 1160, 800)
    self.assertGreater(c.eval('document.querySelectorAll("#atrium-bar .atrium-cell").length'), 3)
    keys = self._keys(c)
    self.assertEqual(keys[:3], [f'temp:{temp}', '|', 'more'])
    self.assertEqual(keys[3:], [f'mid:{m}' for m in reversed(mids)][:len(keys) - 3])
    self.assertGreaterEqual(len(keys), 5)
    self._shot(c, 'bar-overflow')
    # Moving an app out to the end of the bar still goes last.
    first = next(x['id'] for x in self.home.owner.call('GET', '/api/v1/atrium')['items'] if x['widget_message_id'] == mids[-1])
    order = self._ops([{'op': 'move', 'target': {'kind': 'item', 'id': first}, 'folder_id': None, 'before': None}])['order']
    self.assertEqual(order[-1], {'kind': 'item', 'id': first})
    # 3. Nothing pinned, arranging with an empty folder: the divider never dangles at the right edge.
    items = self.home.owner.call('GET', '/api/v1/atrium')['items']
    rev = self._ops([{'op': 'unpin', 'item_id': x['id']} for x in items])['rev']
    c.wait_for(f'atriumUI.getState().rev === {rev}', timeout=8)
    self.assertEqual(self._keys(c), [f'temp:{temp}'])
    at = c.eval(BAR)
    c.eval('atriumUI.openArrange(true)')
    c.wait_for('document.getElementById("atrium-bar").classList.contains("is-arranging")', timeout=5)
    self.assertEqual(self._keys(c), ['more', '|', f'temp:{temp}'])
    self.assertEqual(c.eval(BAR)[-1:], at)
    self.assertEqual(c.eval('window.__errs'), [])

  # === C: Full View survives a minimize ===
  WATCH = """((sel) => {
    // Samples every painted frame, and tags the iframe so a reload or a replacement shows.
    const card = document.querySelector(sel), f = card.querySelector('iframe');
    if (!f.__t430) { f.__t430 = true; window.__loads = 0; f.addEventListener('load', () => window.__loads++); }
    window.__frames = []; cancelAnimationFrame(window.__raf);
    const step = () => { if (!card.classList.contains('is-minimized') && card.getClientRects().length) {
        const r = card.getBoundingClientRect();
        window.__frames.push([card.classList.contains('is-expanded'), Math.round(r.width), Math.round(r.height)]); }
      window.__raf = requestAnimationFrame(step); };
    window.__raf = requestAnimationFrame(step); return true;
  })"""

  def _rt(self, c, mid):
    return c.eval(f'(() => {{ const r = widgetsUI.getRuntime({mid}); return r && {{ min: r.minimized, full: r.expanded, vis: r.visible }}; }})()')

  def _wait_rt(self, c, mid, expr):
    c.wait_for(f'(() => {{ const r = widgetsUI?.getRuntime({mid}); return !!r && {expr}; }})()', timeout=8)

  def _rect(self, c, sel):
    c.wait_for(f'document.querySelector({json.dumps(sel)}).getAnimations().length === 0', timeout=4)
    return c.eval(f'(() => {{ const r = document.querySelector({json.dumps(sel)}).getBoundingClientRect(); return [r.left, r.top, r.width, r.height].map(Math.round); }})()')

  def _open_pinned(self, c, mid, digit):
    sel = f'.lw-card[data-widget-mid="{mid}"]'
    _digit(c, digit)
    self._wait_rt(c, mid, 'r.visible && r.hasPort')
    return sel

  def _hotkeys(self, c, mids):
    c.eval(f"""localStorage.setItem('lyra.atrium.hotkeys.v1', JSON.stringify({json.dumps({str(i + 1): {'kind': 'item', 'mid': m} for i, m in enumerate(mids)})})); true""")

  def test_full_view_minimize_restores_full_view(self):
    a, b = self._widget('Alpha'), self._widget('Beta')
    self._ops([{'op': 'pin', 'widget_message_id': m} for m in (a, b)])
    for theme, reduced in (('light', False), ('dark', True)):
      with self.subTest(theme=theme, reduced=reduced):
        c = self._page(theme=theme, reduced=reduced)
        self._hotkeys(c, (a, b))
        ka = self._open_pinned(c, a, 1)
        full, unfull = f'{ka} .lw-tool[aria-label="Open full view"]', f'{ka} .lw-tool[aria-label="Exit full view"]'
        c.eval(f'{self.WATCH}({json.dumps(ka)})')
        home = self._rect(c, ka)
        # 1. A floating widget still comes back floating, at the same place.
        _digit(c, 1)
        self._wait_rt(c, a, 'r.minimized')
        _digit(c, 1)
        self._wait_rt(c, a, 'r.visible')
        self.assertEqual(self._rt(c, a), {'min': False, 'full': False, 'vis': True})
        self.assertEqual(self._rect(c, ka), home)
        # 2. Full View: the shortcut minimizes it, and the shortcut or the tile brings Full View straight back.
        for how in ('shortcut', 'tile', 'button then shortcut'):
          if not self._rt(c, a)['full']:
            _click(c, full)
            self._wait_rt(c, a, 'r.expanded')
          if how.startswith('button'):
            _click(c, f'{ka} .lw-tool[aria-label="Minimize widget"]')
          else:
            _digit(c, 1)
          self._wait_rt(c, a, 'r.minimized')
          self.assertFalse(self._rt(c, a)['full'])
          c.wait_for(f'(() => {{ const e = document.querySelector({json.dumps(ka)}); return e.classList.contains("is-minimized") && !e.getAnimations().length; }})()', timeout=5)
          c.eval('window.__frames = []')
          if how == 'tile':
            _click(c, f'#atrium-bar [data-at-mid="{a}"]')
          else:
            _digit(c, 1)
          self._wait_rt(c, a, 'r.visible')
          self.assertEqual(self._rt(c, a), {'min': False, 'full': True, 'vis': True}, how)
          c.wait_for('window.__frames.length >= 18', timeout=8)       # 0.3 s of painted frames, however slowly they come
          frames = c.eval('window.__frames')
          self.assertEqual({tuple(f) for f in frames}, {(True, 1440, 900)}, f'{how}: every painted frame must be Full View')
          self.assertTrue(c.eval(f'widgetsUI.isRuntimeTopmost({a}) && document.querySelector({json.dumps(ka)}).matches(".is-focused:popover-open") '
                                 f'&& document.querySelector({json.dumps(ka)}).contains(document.activeElement)'), how)
          self.assertFalse(c.eval(f'document.querySelector({json.dumps(ka)}).inert || document.querySelector({json.dumps(ka)}).hasAttribute("aria-hidden")'))
        self._shot(c, f'full-restored-{theme}')
        # 3. Leaving Full View goes back to the saved floating place, and that is what the next minimize restores.
        _click(c, unfull)
        self._wait_rt(c, a, '!r.expanded && r.visible')
        self.assertEqual(self._rect(c, ka), home)
        _digit(c, 1)
        self._wait_rt(c, a, 'r.minimized')
        _digit(c, 1)
        self._wait_rt(c, a, 'r.visible')
        self.assertFalse(self._rt(c, a)['full'], 'the Full View memory must not outlive a normal exit')
        self.assertEqual(self._rect(c, ka), home)
        # 4. Another app opens above the restored Full View, and Escape there still leaves Full View normally.
        _click(c, full)
        self._wait_rt(c, a, 'r.expanded')
        _digit(c, 1)
        self._wait_rt(c, a, 'r.minimized')
        _digit(c, 1)
        self._wait_rt(c, a, 'r.expanded')
        self._open_pinned(c, b, 2)
        c.wait_for(f'widgetsUI.isRuntimeTopmost({b})', timeout=4)
        self.assertTrue(self._rt(c, a)['full'])
        _digit(c, 2)
        self._wait_rt(c, b, 'r.minimized')
        c.wait_for(f'widgetsUI.isRuntimeTopmost({a}) && document.activeElement?.tagName === "IFRAME"', timeout=4)
        _press(c, 'Escape', 'Escape', 27)                # the first Escape leaves the widget's content, the second Full View
        c.wait_for('document.activeElement?.matches(".lw-frame-box")', timeout=4)
        _press(c, 'Escape', 'Escape', 27)
        self._wait_rt(c, a, '!r.expanded && r.visible')
        self.assertEqual(self._rect(c, ka), home)
        # 5. Closing a widget minimized from Full View forgets it: the next open floats.
        _click(c, full)
        self._wait_rt(c, a, 'r.expanded')
        _digit(c, 1)
        self._wait_rt(c, a, 'r.minimized')
        self.assertEqual(c.eval('[window.__loads, !!document.querySelector(' + json.dumps(ka + ' iframe') + ').__t430]'), [0, True], 'the frame never reloads')
        c.eval(f'widgetsUI.closeRuntime({a}); true')
        c.wait_for(f'!widgetsUI.getRuntime({a})', timeout=5)
        self._open_pinned(c, a, 1)
        self.assertFalse(self._rt(c, a)['full'])
        self.assertEqual(c.eval('window.__errs'), [])
        c.close()

  def test_evicted_full_view_returns_to_full_view(self):
    mids = [self._widget(f'Full {i}') for i in range(4)]
    self._ops([{'op': 'pin', 'widget_message_id': m} for m in mids])
    c = self._page()
    self._hotkeys(c, mids)
    for i, mid in enumerate(mids[:3]):
      sel = self._open_pinned(c, mid, i + 1)
      _click(c, f'{sel} .lw-tool[aria-label="Open full view"]')
      self._wait_rt(c, mid, 'r.expanded')
    # Opening a fourth app minimizes the least recent Full View; its shortcut brings it back in Full View.
    self._open_pinned(c, mids[3], 4)
    self._wait_rt(c, mids[0], 'r.minimized')
    _digit(c, 1)
    self._wait_rt(c, mids[0], 'r.visible')
    self.assertEqual(self._rt(c, mids[0]), {'min': False, 'full': True, 'vis': True})
    self.assertEqual(c.eval('widgetsUI.getRuntimes().filter((r) => r.visible).length'), 3)
    self.assertTrue(self._rt(c, mids[3])['min'], 'the floating app gives way first')
    _digit(c, 4)
    self._wait_rt(c, mids[3], 'r.visible')
    self.assertFalse(self._rt(c, mids[3])['full'], 'an evicted floating app returns floating')
    self.assertEqual(c.eval('window.__errs'), [])

  def test_phone_minimize_does_not_open_full_view_on_desktop(self):
    a = self._widget('Alpha')
    self._ops([{'op': 'pin', 'widget_message_id': a}])
    c = self._page()
    self._hotkeys(c, (a,))
    ka = self._open_pinned(c, a, 1)
    home = self._rect(c, ka)

    def resize(w, h, mobile):
      _resize(c, w, h, mobile)
      self.assertEqual(c.eval('matchMedia("(width < 640px)").matches'), w < 640)

    def minimize_and_restore(before=None):
      c.eval(f'widgetsUI.minimizeRuntime({a}); true')
      self._wait_rt(c, a, 'r.minimized')
      for size in before or ():
        resize(*size)
      c.eval(f'widgetsUI.restoreRuntime({a}, {{ focus: true }}); true')
      self._wait_rt(c, a, 'r.visible')
      return self._rt(c, a)['full']

    # A desktop Full View minimize survives a trip through phone width; a phone minimize never sets it.
    _click(c, f'{ka} .lw-tool[aria-label="Open full view"]')
    self._wait_rt(c, a, 'r.expanded')
    self.assertTrue(minimize_and_restore([(390, 844, True), (1440, 900, False)]))
    self.assertTrue(minimize_and_restore([(390, 844, True)]), 'a phone always opens in Full View')
    self.assertFalse(minimize_and_restore([(1440, 900, False)]))
    self.assertEqual(self._rect(c, ka), home)
    self.assertEqual(c.eval('window.__errs'), [])


if __name__ == '__main__':
  unittest.main()
