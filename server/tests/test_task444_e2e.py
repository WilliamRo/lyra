"""Headless Chromium E2E tests for Task #444: the Atrium bar uses all the room between the Guests tab and Search.

1. At 1440 and 1920 px more than 7 tiles show, and at 1024 and 1280 px the count follows the free room, not a fixed cap.
   The bar never comes closer than 8 px to the last tab, never reaches Search, and leaves less than one tile unused.
   Search and a strip beside the tabs are 180 px together (Task #561): what Search gives up stays free for an agent's capsule.
2. Unread badges that grow, and any control placed between the tabs and the bar, shrink the bar at once. It grows back
   when they leave. Unread counts from 0 to 99 never move the icons or redraw them, and a press keeps its click even when
   the room changes under it.
3. Touch screens (44 px tiles) and a zoomed board keep the same rules. Tablets and phones keep one launcher.
4. Live drag reorder works across the wider bar, and a bar that was removed comes back measuring correctly.
"""

import os
from pathlib import Path
import sys
import time
import unittest

TESTS = Path(__file__).resolve().parent
for _p in (TESTS.parent, TESTS, TESTS / 'js'):
  if str(_p) not in sys.path:
    sys.path.insert(0, str(_p))

import test_task440_e2e as t440  # noqa: E402

SHOTS = os.environ.get('TASK444_SHOT_DIR')
ROW = """(() => { const q = (s) => document.querySelector(s), box = (n) => n.getBoundingClientRect();
  const k = box(q('.topbar')).width / q('.topbar').offsetWidth, bar = q('#atrium-bar'), cells = [...bar.querySelectorAll('.atrium-cell')];
  const tabs = [...document.querySelectorAll('.tabs .tab')].filter((t) => box(t).width > 0);
  const guests = Math.max(...tabs.map((t) => box(t).right)), spare = q('#spare'), next = spare && box(spare).width ? spare : bar;
  const unread = box(q('#tab-unread')).width / k;
  const strip = innerWidth < 960 ? 0 : 180 - q('#qs-open').offsetWidth;
  return { cells: cells.length, kept: unread ? Math.max(0, 24 - unread) : 30, strip, tile: Math.round(box(cells[0]).width / k), more: !!bar.querySelector('[data-at-overflow]'),
    left: (box(next).left - parseFloat(getComputedStyle(next).marginLeft) - guests) / k, beside: next === bar ? 0 : (box(bar).left - box(next).right) / k, right: (box(q('#qs-open')).left - box(bar).right) / k,
    sideways: document.documentElement.scrollWidth - innerWidth, clipped: q('.tabs').scrollWidth - q('.tabs').clientWidth }; })()"""


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task444E2E(unittest.TestCase):
  setUpClass = classmethod(t440.Task440E2E.setUpClass.__func__)
  setUp = t440.Task440E2E.setUp
  _widget, _ops, _layout, _top_order = (getattr(t440.Task440E2E, n) for n in ('_widget', '_ops', '_layout', '_top_order'))
  _page, _clean, _zoom_in = (getattr(t440.Task440E2E, n) for n in ('_page', '_clean', '_zoom_in'))

  def pin(self, n):
    mids = [self._widget(f'App {i}', mode='static') for i in range(n)]
    self._ops([{'op': 'pin', 'widget_message_id': m} for m in reversed(mids)])       # a new pin goes to the left
    return mids

  def row(self, c, cells=None):
    """The settled row. With `cells`, wait until that many are drawn."""
    if cells is not None:
      c.wait_for(f'document.querySelectorAll("#atrium-bar .atrium-cell").length === {cells}', timeout=5)
    last = None
    for _ in range(40):
      # A change is measured in one frame and drawn in the next, so let a few pass before looking.
      c.wait_for('new Promise((done) => { let n = 6; const step = () => (n-- ? requestAnimationFrame(step) : done(true)); step(); })', timeout=5)
      now = c.eval(ROW)
      if now == last:
        return now
      last = now
    self.fail(f'the row never settles: {last}')

  def fits(self, r, note=''):
    self.assertGreaterEqual(r['left'] - r['strip'], 8, (note, r))
    self.assertGreaterEqual(min(r['right'], r['beside']), 0, (note, r))
    self.assertEqual((r['sideways'], r['clipped']), (0, 0), (note, r))
    if r['more']:                                              # something is hidden, so no whole tile may be left unused,
      self.assertLess(r['left'] - r['strip'], 8 + 8 + r['tile'] + r['kept'], (note, r))      # besides the room kept for a two-digit unread count

  def test_01_the_bar_fills_the_room_at_every_desktop_width(self):
    self.pin(16)
    seen = {}
    for width, height, theme in ((1920, 1080, 'dark'), (1440, 900, 'light'), (1280, 800, 'light'), (1024, 768, 'dark')):
      with self.subTest(width=width):
        c = self._page(width=width, height=height, theme=theme)
        r = seen[width] = self.row(c)
        self.fits(r, width)
        self.assertEqual(r['tile'], 42)
        if SHOTS:
          c.screenshot(os.path.join(SHOTS, f'bar-{width}-{theme}.png'))
        self._clean(c)
    self.assertEqual((seen[1920]['cells'], seen[1920]['more']), (16, False), 'everything fits on a wide screen')
    self.assertGreater(seen[1440]['cells'], 7)
    self.assertGreater(seen[1280]['cells'], 5)
    self.assertGreaterEqual(seen[1024]['cells'], 2)
    # One window, resized: the bar follows without a reload.
    c = self._page(width=1920, height=1080)
    counts = []
    for width in range(1230, 1290, 6):                         # past more than one whole tile, so the tightest fit comes up too
      c.send('Emulation.setDeviceMetricsOverride', {'width': width, 'height': 900, 'deviceScaleFactor': 1, 'mobile': False})
      r = self.row(c)
      self.fits(r, width)
      counts.append(r['cells'])
    self.assertEqual(counts, sorted(counts))
    self.assertGreaterEqual(counts[-1] - counts[0], 1, counts)
    for width in (1280, 1440, 1024, 1920):
      c.send('Emulation.setDeviceMetricsOverride', {'width': width, 'height': 900, 'deviceScaleFactor': 1, 'mobile': False})
      self.assertEqual(self.row(c, seen[width]['cells'])['more'], seen[width]['more'], width)
    self._clean(c)

  def own_badges(self, c):
    """The board writes the real counts on every refresh. Take the badges over, so that only the test changes them."""
    c.wait_for("S.convs.length > 0 && !!document.querySelector('#atrium-bar .atrium-cell')", timeout=10)
    c.eval("""(() => { const text = Object.getOwnPropertyDescriptor(Node.prototype, 'textContent'), hidden = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'hidden');
      for (const id of ['tab-unread', 'tab-mentions', 'tab-questions', 'tab-needs']) { const b = document.getElementById(id);
        for (const [name, d] of [['textContent', text], ['hidden', hidden]]) Object.defineProperty(b, name, { configurable: true, get() { return d.get.call(b); }, set() {} }); }
      window.__badge = (id, value) => { const b = document.getElementById(id); text.set.call(b, value); hidden.set.call(b, !value); };
      window.__tiles = () => [...document.querySelectorAll('#atrium-bar .atrium-cell')];
      window.__keep = () => { window.__kept = __tiles(); return __kept.map((n) => n.getBoundingClientRect().left); };
      window.__same = () => { const now = __tiles(); return now.length === __kept.length && now.every((n, i) => n === __kept[i]); }; return true; })()""")
    c.eval("__badge('tab-unread', ''); __badge('tab-mentions', ''); __badge('tab-questions', ''); true")
    return self.row(c)

  def test_02_badges_and_new_controls_push_the_bar_back(self):
    self.pin(16)
    c = self._page()
    start = self.own_badges(c)
    self.fits(start, 'no badges')
    # A long count takes a tile's place, and gives it back.
    c.eval("__badge('tab-unread', '9999+'); true")
    c.wait_for(f'document.querySelectorAll("#atrium-bar .atrium-cell").length < {start["cells"]}', timeout=5)
    self.fits(self.row(c), 'long badge')
    c.eval("__badge('tab-unread', ''); true")
    self.fits(self.row(c, start['cells']), 'badge gone')
    # A few pixels that cost no tile leave the tiles alone.
    kept = 0
    for width in range(1398, 1440, 7):
      c.send('Emulation.setDeviceMetricsOverride', {'width': width, 'height': 900, 'deviceScaleFactor': 1, 'mobile': False})
      before = self.row(c)
      c.eval("__keep(); document.querySelector('.tab[data-tab=\"senate\"]').style.paddingRight = '20px'; true")
      after = self.row(c)
      self.assertNotEqual(after['left'], before['left'])
      if after['cells'] == before['cells']:
        kept += 1
        self.assertTrue(c.eval('__same()'), (width, 'drawn again for a few pixels'))
      c.eval("document.querySelector('.tab[data-tab=\"senate\"]').style.paddingRight = ''; true")
    self.assertGreaterEqual(kept, 3)
    c.send('Emulation.setDeviceMetricsOverride', {'width': 1440, 'height': 900, 'deviceScaleFactor': 1, 'mobile': False})
    self.row(c, start['cells'])
    # A control that appears between the tabs and the bar, grows, hides and leaves.
    c.eval("""(() => { const s = document.createElement('span'); s.id = 'spare'; s.style.cssText = 'flex: none; width: 90px; height: 20px; margin-left: 10px;';
      document.querySelector('.topbar').insertBefore(s, document.getElementById('atrium-bar')); return true; })()""")
    c.wait_for(f'document.querySelectorAll("#atrium-bar .atrium-cell").length < {start["cells"]}', timeout=5)
    small = self.row(c)
    self.fits(small, 'new control')
    c.eval("document.getElementById('spare').style.width = '200px'; true")
    c.wait_for(f'document.querySelectorAll("#atrium-bar .atrium-cell").length < {small["cells"]}', timeout=5)
    self.fits(self.row(c), 'wider control')
    c.eval("document.getElementById('spare').style.display = 'none'; true")
    self.row(c, start['cells'])
    c.eval("document.getElementById('spare').remove(); true")
    self.assertEqual(self.row(c, start['cells'])['left'], start['left'])
    self._clean(c)

  def test_05_everyday_unread_counts_never_move_the_icons(self):
    self.pin(16)
    for theme, mobile, zoomed, widths in (('light', False, False, range(1010, 1460, 37)), ('dark', True, False, range(1010, 1460, 75)), ('light', False, True, (1440,))):
      with self.subTest(touch=mobile, zoomed=zoomed):
        c = self._page(theme=theme, mobile=mobile)
        self.own_badges(c)
        if zoomed:
          self._zoom_in(c, 1100, 500)
        for width in widths:
          if not zoomed:
            c.send('Emulation.setDeviceMetricsOverride', {'width': width, 'height': 900, 'deviceScaleFactor': 1, 'mobile': mobile})
          self.assertTrue(self.row(c)['more'], width)                    # with everything visible, nothing could move anyway
          moved = c.wait_for("""(async () => {                            // the whole walk in one go, a few frames per step
            const lefts = JSON.stringify(__keep()), out = [], edge = () => Math.max(...[...document.querySelectorAll('.tabs .tab')].map((t) => t.getBoundingClientRect().right));
            for (const count of ['1', '7', '11', '40', '88', '99', '9', '']) {
              __badge('tab-unread', count);
              for (let i = 0; i < 4; i++) await new Promise(requestAnimationFrame);
              if (!__same()) out.push([count, 'drawn again', __tiles().length, __kept.length]);
              if (JSON.stringify(__tiles().map((n) => n.getBoundingClientRect().left)) !== lefts) out.push([count, 'moved']);
              if (document.querySelector('#atrium-bar').getBoundingClientRect().left - edge() < 8) out.push([count, 'too close to Guests']);
            }
            return { out };
          })()""", timeout=8)['out']
          self.assertEqual(moved, [], width)
        self._clean(c)

  def test_07_the_divider_beside_running_apps_counts_too(self):
    self.pin(16)
    running = self._widget('Running')
    c = self._page()
    self.own_badges(c)
    c.eval(f"atriumUI.onRuntimes([{{ mid: {running}, convId: {self.conv_of[running]}, title: 'Running', visible: false, minimized: true, audioPlaying: false, needsYou: false }}]); true")
    c.wait_for("!!document.querySelector('#atrium-bar .atrium-sep')", timeout=5)
    for width in range(1230, 1276, 4):                         # one whole tile, so some widths lack only the divider's 8px
      c.send('Emulation.setDeviceMetricsOverride', {'width': width, 'height': 900, 'deviceScaleFactor': 1, 'mobile': False})
      c.eval("__badge('tab-unread', ''); true")
      self.row(c)
      c.eval("__badge('tab-unread', '9999+'); true")
      r = self.row(c)
      self.assertGreaterEqual(r['left'], 15, (width, r))       # the row's gap and the 8px kept beside Guests
    self._clean(c)

  def test_06_a_press_keeps_its_click_when_the_room_changes_under_it(self):
    self.pin(16)
    c = self._page()
    start = self.own_badges(c)
    c.eval("""(() => { __keep(); window.__clicks = []; document.addEventListener('click', (e) => { const t = e.target.closest('.atrium-cell');
      if (t) { __clicks.push(__kept.indexOf(t)); e.preventDefault(); e.stopImmediatePropagation(); } }, true); return true; })()""")
    x, y, _w, _h = t440._center(c, '#atrium-bar .atrium-cell:nth-last-child(2)')
    for kind in ('mouseMoved', 'mousePressed'):
      c.send('Input.dispatchMouseEvent', {'type': kind, 'x': x, 'y': y, 'button': 'left' if kind == 'mousePressed' else 'none', 'clickCount': 1})
    c.eval("__badge('tab-unread', '9999+'); true")                          # needs a tile's place while the button is down
    self.row(c)
    self.assertTrue(c.eval('__same()'), 'no redraw under the pointer')
    c.send('Input.dispatchMouseEvent', {'type': 'mouseReleased', 'x': x, 'y': y, 'button': 'left', 'clickCount': 1})
    self.assertLess(self.row(c)['cells'], start['cells'], 'the redraw follows the release at once')
    self.assertEqual(c.eval('__clicks'), [start['cells'] - 2])
    self.fits(self.row(c), 'after the release')
    self._clean(c)

  def test_03_touch_zoom_tablet_and_phone(self):
    self.pin(16)
    c = self._page(width=1366, height=1024, mobile=True)                # a touch screen at desktop width
    r = self.row(c)
    self.assertEqual(r['tile'], 44)
    self.assertGreater(r['cells'], 5)
    self.fits(r, 'touch')
    for width in range(1310, 1366, 7):                                 # with 42px tiles in mind, some of these would run into Guests
      c.send('Emulation.setDeviceMetricsOverride', {'width': width, 'height': 1024, 'deviceScaleFactor': 1, 'mobile': True})
      self.fits(self.row(c), f'touch {width}')
    for width, height in ((768, 1024), (390, 844)):
      with self.subTest(width=width):
        p = self._page(width=width, height=height, mobile=True)
        r = self.row(p)
        self.assertEqual((r['cells'], r['more'], r['sideways']), (1, True, 0))
        self._clean(p)
    z = self._page()
    flat = self.own_badges(z)
    self._zoom_in(z, 1100, 500)
    self.assertGreater(z.eval("document.querySelector('.topbar').getBoundingClientRect().width / document.querySelector('.topbar').offsetWidth"), 1.05)
    z.eval("__badge('tab-unread', '9999+'); true")                      # makes it measure again
    z.wait_for(f'document.querySelectorAll("#atrium-bar .atrium-cell").length < {flat["cells"]}', timeout=5)
    r = self.row(z)
    self.assertGreaterEqual(r['left'] - r['strip'], 8, r)
    self.assertLess(r['left'] - r['strip'], 8 + 8 + r['tile'] + r['kept'], r)
    self._clean(z)

  def test_04_drag_across_the_wide_bar_and_a_bar_that_comes_back(self):
    mids = self.pin(12)
    c = self._page(width=1920, height=1080)
    self.assertEqual(self.row(c)['cells'], 12)
    at = lambda m: t440._center(c, f'#atrium-bar [data-at-mid="{m}"]')
    c.eval("atriumUI.openArrange(true); true")
    c.wait_for("document.getElementById('atrium-bar').classList.contains('is-arranging')", timeout=4)
    (x0, y0, _w, _h), (x9, _y, w9, _h9) = at(mids[0]), at(mids[9])
    hand = t440.Pointer(c, x0, y0)
    hand.to(x9 + w9 * 0.4, y0, steps=24)
    hand.up()
    want = mids[1:10] + mids[:1] + mids[10:]
    c.wait_for(f"JSON.stringify({t440.PINS}) === JSON.stringify({want})", timeout=6)
    deadline = time.time() + 6
    while self._top_order() != want and time.time() < deadline:
      time.sleep(0.05)
    self.assertEqual(self._top_order(), want)
    # Unpin everything, change the badges while there is no bar, then pin again.
    items = self._layout()['items']
    self._ops([{'op': 'unpin', 'item_id': i['id']} for i in items[1:]])
    self._ops([{'op': 'unpin', 'item_id': items[0]['id']}])
    c.wait_for("!document.getElementById('atrium-bar')", timeout=8)
    c.eval("document.getElementById('tab-unread').textContent = '77'; true")
    time.sleep(0.2)
    self._ops([{'op': 'pin', 'widget_message_id': m} for m in mids])
    self.fits(self.row(c, 12), 'after coming back')
    self._clean(c)


if __name__ == '__main__':
  unittest.main()
