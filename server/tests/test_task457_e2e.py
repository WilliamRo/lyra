"""Headless Chromium E2E tests for Task #457 (Atrium arrange mode):
1. The phone sheet and the desktop More popover have no Arrange button. A long press on an icon, or Arrange in an
   icon's menu, starts arranging.
2. A tap or click on blank space inside the sheet, the More popover or a folder popover ends arranging and leaves the
   popover open, so the next tap opens an app. It never opens anything itself, even when the sheet gets shorter.
3. Scrolling the sheet, dragging across blank space, an empty folder's row and dragging icons all keep arrange mode on.
   With an icon's menu open, the first blank tap closes the menu only.
4. A tap on the dark area closes the sheet, ends arranging and does not reach the page below. Where the bar is one
   button with no icons (phones, small tablets), arrange mode never outlives the sheet, however it closes; where the bar
   shows icons, Close and Esc keep it.
"""

import json
import os
from pathlib import Path
import sys
import time
import unittest

TESTS = Path(__file__).resolve().parent
for _p in (TESTS.parent, TESTS, TESTS / 'js'):
  if str(_p) not in sys.path:
    sys.path.insert(0, str(_p))

import qa_board as board  # noqa: E402
from cdp import CHROME_REQUIRED, Chrome, find_chrome  # noqa: E402

SHOTS = os.environ.get('TASK457_SHOT_DIR')
SHEET = '#atrium-drawer-sheet'
MORE = '.atrium-pop.is-overflow'
LAUNCHER = '#atrium-bar [data-at-overflow="1"]'
OPEN_CARDS = "document.querySelectorAll('#widget-stage .lw-card').length"


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task457E2E(unittest.TestCase):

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
    self.made = 0

  # === Helpers ===
  def _widget(self, title):
    handle, conv = self.senders[self.made % len(self.senders)]
    self.made += 1
    if self.made % (4 * len(self.senders)) == 0:
      with self.home.app.db.tx() as cx:                      # step past the upload limit's window
        cx.execute('UPDATE widget_uploads SET created_at = created_at - 120')
    body = {'html': f'<!doctype html><html><body><p>{title}</p></body></html>', 'mode': 'live', 'title': title,
            'summary': title, 'height_hint': 200, 'public': {}}
    return self.home.agents[handle].call('POST', f'/api/v1/conversations/{conv}/widgets', body)['message']['id']

  def _ops(self, ops):
    cur = self.home.owner.call('GET', '/api/v1/atrium')
    return self.home.owner.call('POST', '/api/v1/atrium/ops', {'expected_rev': cur['rev'], 'ops': ops})

  def _pin(self, n):
    """n pinned widgets; the first in the list is the first tile."""
    mids = [self._widget(f'App {i + 1}') for i in range(n)]
    self._ops([{'op': 'pin', 'widget_message_id': m} for m in reversed(mids)])
    return mids

  def _order(self):
    lay = self.home.owner.call('GET', '/api/v1/atrium')
    items = {i['id']: i['widget_message_id'] for i in lay['items']}
    return [items[e['id']] if e['kind'] == 'item' else 'F' for e in lay['order']]

  def _page(self, width=390, height=844, theme='light', touch=True):
    c = Chrome().open_page(width, height, mobile=touch)
    self.addCleanup(c.close)
    c.send('Emulation.setEmulatedMedia', {'features': [{'name': 'prefers-color-scheme', 'value': theme}]})
    if touch:
      c.send('Emulation.setTouchEmulationEnabled', {'enabled': True, 'maxTouchPoints': 1})
    c.send('Page.addScriptToEvaluateOnNewDocument', {'source': """
      window.__errs = [];
      window.addEventListener('error', (e) => window.__errs.push(String(e.message || e.error || e)));
      window.addEventListener('unhandledrejection', (e) => window.__errs.push(String(e.reason || e)));
    """})
    name, _, val = self.home.owner.cookie.partition('=')
    c.send('Network.setCookie', {'name': name, 'value': val, 'domain': '127.0.0.1', 'path': '/'})
    c.navigate(self.home.base + '/')
    c.wait_for('!!S.board && !!document.querySelector("#atrium-bar .atrium-cell")', timeout=12)
    return c

  def _clean(self, c):
    self.assertEqual(c.eval('window.__errs'), [], 'page errors')

  def _shot(self, c, name):
    if SHOTS:
      c.screenshot(os.path.join(SHOTS, name + '.png'))

  def _box(self, c, selector):
    r = c.eval(f"""(() => {{ const e = document.querySelector({json.dumps(selector)}); if (!e) return null;
      const r = e.getBoundingClientRect(); return [r.left, r.top, r.width, r.height]; }})()""")
    self.assertIsNotNone(r, f'not found: {selector}')
    return r

  def _mid(self, c, selector):
    x, y, w, h = self._box(c, selector)
    return x + w / 2, y + h / 2

  def _touch(self, c, kind, *pt):
    c.send('Input.dispatchTouchEvent', {'type': kind, 'touchPoints': [{'x': pt[0], 'y': pt[1]}] if pt else []})

  def _tap(self, c, x, y, hold=0.03):
    self._touch(c, 'touchStart', x, y)
    time.sleep(hold)
    self._touch(c, 'touchEnd')

  def _swipe(self, c, x0, y0, x1, y1, steps=8, hold=0.0):
    self._touch(c, 'touchStart', x0, y0)
    time.sleep(hold)
    for i in range(1, steps + 1):
      self._touch(c, 'touchMove', x0 + (x1 - x0) * i / steps, y0 + (y1 - y0) * i / steps)
      time.sleep(0.02)

  def _mouse(self, c, kind, x, y, button='left'):
    c.send('Input.dispatchMouseEvent', {'type': kind, 'x': x, 'y': y, 'button': button if kind != 'mouseMoved' else 'none',
                                        'buttons': 1 if kind == 'mousePressed' else 0, 'clickCount': 0 if kind == 'mouseMoved' else 1})

  def _click(self, c, x, y, button='left'):
    for kind in ('mouseMoved', 'mousePressed', 'mouseReleased'):
      self._mouse(c, kind, x, y, button)

  def _esc(self, c):
    for kind in ('keyDown', 'keyUp'):
      c.send('Input.dispatchKeyEvent', {'type': kind, 'key': 'Escape', 'code': 'Escape', 'windowsVirtualKeyCode': 27})

  def _state(self, c):
    return c.eval("""({ arranging: document.getElementById('atrium-bar').classList.contains('is-arranging'),
      pops: document.querySelectorAll('.atrium-pop').length, cards: %s })""" % OPEN_CARDS)

  def _arrange(self, c, on=True):
    c.eval(f'atriumUI.openArrange({json.dumps(on)}); true')
    self.assertEqual(self._state(c)['arranging'], on)

  def _wait_arranging(self, c, on, why=''):
    for _ in range(80):
      if self._state(c)['arranging'] == on:
        return
      time.sleep(0.05)
    self.fail(f'arranging never became {on}: {why} {self._state(c)}')

  def _settled(self, c, want, why):
    """The state holds after everything a tap can set off has run."""
    time.sleep(0.25)
    self.assertEqual(self._state(c), want, why)

  def _open_sheet(self, c):
    self._tap(c, *self._mid(c, LAUNCHER))
    c.wait_for(f"!!document.querySelector('{SHEET}')", timeout=5)
    time.sleep(0.2)

  def _blank_spots(self, c, pop):
    """Named blank points of an open popover: on screen, and holding no control."""
    spots = c.eval("""((sel) => {
      const p = document.querySelector(sel), r = p.getBoundingClientRect();
      const cells = [...p.querySelectorAll('.atrium-grid-cell')].map((e) => e.getBoundingClientRect());
      const head = p.querySelector('.atrium-pop-head').getBoundingClientRect(), last = cells[cells.length - 1];
      const row = cells.filter((q) => Math.abs(q.top - cells[0].top) < 4);
      const out = { title: [head.left + 12, head.top + head.height / 2], header: [head.left + head.width / 2, head.top + head.height / 2],
        edge: [r.left + 4, cells[0].top + 20] };
      if (row.length > 1) out.gap = [(row[0].right + row[1].left) / 2, row[0].top + row[0].height / 2];
      if (last.right + 20 < r.right - 8) out.afterLast = [Math.min(last.right + 30, r.right - 8), last.top + last.height / 2];
      const low = Math.max(...cells.map((q) => q.bottom));
      if (r.bottom - low > 6) out.below = [r.left + r.width / 2, Math.min(low + (r.bottom - low) / 2, innerHeight - 3)];
      for (const [k, [x, y]] of Object.entries(out)) {
        const hit = document.elementFromPoint(x, y);
        if (!hit || !p.contains(hit) || hit.closest('button')) delete out[k];
      }
      return out;
    })(%s)""" % json.dumps(pop))
    self.assertGreaterEqual(len(spots), 3, spots)
    return spots

  # === 1. Phone: long press in, blank taps out, and the next tap opens an app ===
  def test_01_phone_long_press_in_and_blank_tap_out(self):
    mids = self._pin(6)
    for theme in ('light', 'dark'):
      with self.subTest(theme=theme):
        c = self._page(theme=theme)
        self._open_sheet(c)
        heads = c.eval(f"[...document.querySelectorAll('{SHEET} .atrium-pop-head button')].map((b) => b.getAttribute('aria-label') || b.textContent)")
        self.assertEqual(heads, ['Close Atrium'])
        self.assertFalse(c.eval(f"/arrange/i.test(document.querySelector('{SHEET}').textContent)"))
        self._shot(c, f'01-sheet-{theme}')
        x, y = self._mid(c, f'{SHEET} [data-at-mid="{mids[1]}"]')
        self._tap(c, x, y, hold=0.7)
        self._wait_arranging(c, True)
        self._settled(c, {'arranging': True, 'pops': 1, 'cards': 0}, 'lifting the finger keeps arranging and opens nothing')
        self._shot(c, f'02-sheet-arranging-{theme}')
        for name, (bx, by) in self._blank_spots(c, SHEET).items():
          self._arrange(c)
          self._tap(c, bx, by)
          self._wait_arranging(c, False, name)
          self._settled(c, {'arranging': False, 'pops': 1, 'cards': 0}, f'{name}: the sheet stays and nothing opens')
          self.assertFalse(c.eval(f"document.querySelector('{SHEET}').classList.contains('is-arranging')"), name)
        self._tap(c, *self._mid(c, f'{SHEET} [data-at-mid="{mids[0]}"]'))
        c.wait_for(f'{OPEN_CARDS} === 1', timeout=12)
        self.assertEqual(self._state(c)['pops'], 0)
        self._clean(c)

  # === 2. Scrolling and dragging keep arrange mode ===
  def test_02_phone_scroll_and_icon_drag_keep_arranging(self):
    mids = self._pin(14)
    c = self._page(width=360, height=560)
    self._open_sheet(c)
    self._arrange(c)
    top = f"document.querySelector('{SHEET}').scrollTop"
    self.assertGreater(c.eval(f"document.querySelector('{SHEET}').scrollHeight - document.querySelector('{SHEET}').clientHeight"), 60)
    x, y = self._blank_spots(c, SHEET)['header']
    self._swipe(c, x, y, x, y - 90)
    self._touch(c, 'touchEnd')
    c.wait_for(f'{top} > 20', timeout=4)
    self._settled(c, {'arranging': True, 'pops': 1, 'cards': 0}, 'scrolling is not a tap')
    # Sideways across blank space there is nothing to scroll, and it is still no tap.
    c.eval(f'{top} = 0; true')
    self._swipe(c, x, y, x - 70, y)
    self._touch(c, 'touchEnd')
    self._settled(c, {'arranging': True, 'pops': 1, 'cards': 0}, 'a sideways swipe is not a tap')
    # An icon dragged to the first place, and one let go over blank space.
    fx, fy = self._mid(c, f'{SHEET} [data-at-mid="{mids[2]}"]')
    tx, ty, tw, _th = self._box(c, f'{SHEET} [data-at-mid="{mids[0]}"]')
    self._swipe(c, fx, fy, tx + tw * 0.2, fy, steps=12)
    time.sleep(0.3)
    self._touch(c, 'touchEnd')
    c.wait_for(f"document.querySelector('{SHEET} .atrium-grid-cell').getAttribute('data-at-mid') === '{mids[2]}'", timeout=6)
    self.assertEqual(self._order()[:3], [mids[2], mids[0], mids[1]])
    time.sleep(0.4)
    self._settled(c, {'arranging': True, 'pops': 1, 'cards': 0}, 'a drag keeps arranging')
    fx, fy = self._mid(c, f'{SHEET} [data-at-mid="{mids[0]}"]')
    self._swipe(c, fx, fy, x, y, steps=12)
    self._touch(c, 'touchEnd')
    time.sleep(0.4)
    self._settled(c, {'arranging': True, 'pops': 1, 'cards': 0}, 'an icon let go over the header keeps arranging')
    # Held over another icon it still makes a folder.
    fx, fy = self._mid(c, f'{SHEET} [data-at-mid="{mids[0]}"]')
    tx, ty = self._mid(c, f'{SHEET} [data-at-mid="{mids[2]}"]')
    self._swipe(c, fx, fy, tx, ty, steps=12)
    c.wait_for(f"document.querySelector('{SHEET} [data-at-mid=\"{mids[2]}\"]').classList.contains('is-drop-folder')", timeout=4)
    self._touch(c, 'touchEnd')
    c.wait_for(f"!!document.querySelector('{SHEET} [data-at-folder]')", timeout=6)
    self.assertIn('F', self._order())
    self.assertTrue(self._state(c)['arranging'])
    self._clean(c)

  def test_03_phone_sheet_that_shrinks_opens_nothing(self):
    mids = self._pin(4)
    self._ops([{'op': 'folder_create', 'name': 'Empty', 'temp_id': 'e'}])
    c = self._page()
    self._open_sheet(c)
    self._arrange(c)
    full = self._box(c, SHEET)
    # An empty folder's row holds Rename and Delete: a near miss there keeps arranging.
    rx, ry, _rw, rh = self._box(c, f'{SHEET} .atrium-empty-row')
    self._tap(c, rx + 20, ry + rh / 2)
    self._settled(c, {'arranging': True, 'pops': 1, 'cards': 0}, 'an empty folder row is not blank space')
    # The list of empty folders goes away with arrange mode, so an icon moves down to where the finger is.
    _x, y, _w, h = self._box(c, f'{SHEET} .atrium-sec-head')
    x, _y = self._mid(c, f'{SHEET} [data-at-mid="{mids[0]}"]')
    self._tap(c, x, y + h / 2)
    self._wait_arranging(c, False)
    under = c.eval(f"document.elementFromPoint({x}, {y + h / 2}).closest('[data-at-mid]')?.getAttribute('data-at-mid')")
    self.assertEqual(under, str(mids[0]), 'the test needs an icon to land under the finger')
    self.assertLess(self._box(c, SHEET)[3], full[3] - 40)
    self._settled(c, {'arranging': False, 'pops': 1, 'cards': 0}, 'the icon that moved under the finger stays closed')
    self.assertEqual(self._order()[:4], mids)
    self._clean(c)

  # === 3. Phone: arrange mode ends with the sheet, and the dark area keeps the tap ===
  def test_04_phone_closing_the_sheet_ends_arranging(self):
    mids = self._pin(5)
    made = self._ops([{'op': 'folder_create', 'name': 'Kit', 'temp_id': 'k'}]
                     + [{'op': 'pin', 'widget_message_id': self._widget(t), 'folder_id': 'k'} for t in ('In 1', 'In 2')])
    fid = made['folders'][0]['id']
    c = self._page()
    search = self._mid(c, '#qs-open')

    def closed(why):
      c.wait_for("!document.querySelector('.atrium-pop, .atrium-scrim')", timeout=4)
      self._wait_arranging(c, False)
      self._settled(c, {'arranging': False, 'pops': 0, 'cards': 0}, why)
      self.assertFalse(c.eval("!!document.querySelector('dialog[open]')"), f'{why}: the tap went through to Search')
      self.assertNotEqual(c.eval('document.activeElement.tagName'), 'BODY', why)
      self._open_sheet(c)
      self.assertEqual(self._state(c), {'arranging': False, 'pops': 1, 'cards': 0}, f'{why}: opened again')

    self._open_sheet(c)
    self._tap(c, *search)
    closed('dark area, not arranging')
    self._arrange(c)
    # Lifting the finger there changes nothing by itself: only the click does, so no redraw can get in before it.
    self._swipe(c, *search, search[0], search[1] + 150)
    self._touch(c, 'touchEnd')
    self._settled(c, {'arranging': True, 'pops': 1, 'cards': 0}, 'a swipe over the dark area')
    self._tap(c, *search)
    closed('dark area')
    self._arrange(c)
    self._tap(c, *self._mid(c, f'{SHEET} [data-at-pop-act="ov-close"]'))
    closed('Close')
    self._arrange(c)
    self._esc(c)
    closed('Esc')
    # In a folder: a blank tap ends arranging and stays in the folder; Close there ends it as well.
    self._arrange(c)
    self._tap(c, *self._mid(c, f'{SHEET} [data-at-folder="{fid}"]'))
    c.wait_for(f"document.querySelector('{SHEET}').classList.contains('is-folder')", timeout=4)
    time.sleep(0.25)
    self._settled(c, {'arranging': True, 'pops': 1, 'cards': 0}, 'going into a folder keeps arranging')
    self._tap(c, *self._blank_spots(c, SHEET)['afterLast'])
    self._wait_arranging(c, False)
    self._settled(c, {'arranging': False, 'pops': 1, 'cards': 0}, 'blank tap in a folder')
    self.assertTrue(c.eval(f"document.querySelector('{SHEET}').classList.contains('is-folder')"))
    self._arrange(c)
    self._tap(c, *self._mid(c, f'{SHEET} [data-at-pop-act="f-close:{fid}"]'))
    closed('Close in a folder')
    # Opening an app from its menu while arranging closes the sheet, and arrange mode with it.
    self._arrange(c)
    self._tap(c, *self._mid(c, f'{SHEET} [data-at-mid="{mids[0]}"]'))
    c.wait_for("!!document.querySelector('.atrium-pop.is-menu')", timeout=4)
    time.sleep(0.2)
    c.eval("[...document.querySelectorAll('.atrium-menu-item')].find((b) => b.textContent === 'Open').click(); true")
    c.wait_for(f'{OPEN_CARDS} === 1', timeout=12)
    self._wait_arranging(c, False)
    self._clean(c)

  # === 4. Desktop More popover and folder popover ===
  def test_05_desktop_popovers(self):
    mids = self._pin(12)
    made = self._ops([{'op': 'folder_create', 'name': 'Kit', 'temp_id': 'k'}]
                     + [{'op': 'pin', 'widget_message_id': self._widget(t), 'folder_id': 'k'} for t in ('In 1', 'In 2', 'In 3')])
    fid = made['folders'][0]['id']
    for theme in ('light', 'dark'):
      with self.subTest(theme=theme):
        c = self._page(width=1000, height=800, theme=theme, touch=False)
        self._click(c, *self._mid(c, LAUNCHER))
        c.wait_for(f"!!document.querySelector('{MORE}')", timeout=5)
        self.assertEqual(c.eval(f"document.querySelectorAll('{MORE} .atrium-pop-head button').length"), 0)
        self.assertTrue(c.eval(f"document.activeElement === document.querySelector('{MORE}')"), 'a mouse open rests on the popover')
        self._shot(c, f'03-more-{theme}')
        tile = f'{MORE} .atrium-grid-cell[data-at-mid]'
        self._click(c, *self._mid(c, tile), button='right')
        c.wait_for("!!document.querySelector('.atrium-pop.is-menu')", timeout=4)
        c.eval("[...document.querySelectorAll('.atrium-menu-item')].find((b) => b.textContent === 'Arrange').click(); true")
        self._wait_arranging(c, True)
        self._shot(c, f'04-more-arranging-{theme}')
        spots = self._blank_spots(c, MORE)
        # A press that travels is no click, even when it comes back.
        x, y = spots['title']
        for path in ([(x + 60, y)], [(x + 60, y), (x, y)]):
          self._mouse(c, 'mousePressed', x, y)
          for px, py in path:
            c.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': px, 'y': py, 'button': 'left', 'buttons': 1})
          self._mouse(c, 'mouseReleased', *path[-1])
          self._settled(c, {'arranging': True, 'pops': 1, 'cards': 0}, f'a press moved along {path}')
        self._click(c, x, y, button='right')
        self._settled(c, {'arranging': True, 'pops': 1, 'cards': 0}, 'a right click is not a tap')
        # With an icon's menu open, one click closes one layer.
        self._click(c, *self._mid(c, tile))
        c.wait_for("!!document.querySelector('.atrium-pop.is-menu')", timeout=4)
        self._click(c, x, y)
        c.wait_for("!document.querySelector('.atrium-pop.is-menu')", timeout=4)
        self._settled(c, {'arranging': True, 'pops': 1, 'cards': 0}, 'the menu goes first')
        for name, (bx, by) in spots.items():
          self._arrange(c)
          self._click(c, bx, by)
          self._wait_arranging(c, False, name)
          self._settled(c, {'arranging': False, 'pops': 1, 'cards': 0}, name)
        # Esc closes the popover and the bar goes on arranging, as before.
        self._arrange(c)
        self._esc(c)
        self._settled(c, {'arranging': True, 'pops': 0, 'cards': 0}, 'Esc 1')
        self._esc(c)
        self._settled(c, {'arranging': False, 'pops': 0, 'cards': 0}, 'Esc 2')
        # Folder popover: a blank click ends arranging, the folder stays, and the next click opens an app.
        face = f'.atrium-cell[data-at-folder="{fid}"]'
        if not c.eval(f'!!document.querySelector({json.dumps(face)})'):
          self._click(c, *self._mid(c, LAUNCHER))
          c.wait_for(f"!!document.querySelector('{MORE}')", timeout=5)
          face = f'{MORE} [data-at-folder="{fid}"]'
        self._arrange(c)
        self._click(c, *self._mid(c, face))
        c.wait_for("!!document.querySelector('.atrium-pop.is-folder')", timeout=5)
        self._click(c, *self._blank_spots(c, '.atrium-pop.is-folder')['title'])
        self._wait_arranging(c, False)
        self._settled(c, {'arranging': False, 'pops': 1, 'cards': 0}, 'folder popover')
        self._click(c, *self._mid(c, '.atrium-pop.is-folder .atrium-grid-cell'))
        c.wait_for(f'{OPEN_CARDS} === 1', timeout=12)
        self._clean(c)
    self.assertEqual(len(mids), 12)

  # === 5. Tablet: the same as a phone while the bar is one button; with icons in the bar, Close keeps arranging ===
  def test_06_tablet_sheet(self):
    made = self._ops([{'op': 'folder_create', 'name': 'Kit', 'temp_id': 'k'}]
                     + [{'op': 'pin', 'widget_message_id': self._widget(t), 'folder_id': 'k'} for t in ('In 1', 'In 2')])
    face = f'#atrium-bar [data-at-folder="{made["folders"][0]["id"]}"]'
    c = self._page(width=768, height=1024)
    self._arrange(c)
    x, y, w, h = self._box(c, face)
    for how in ('close', 'dark'):
      self._tap(c, x + w * 0.8, y + h / 2)                   # clear of the remove badge, which draws nearby touches
      c.wait_for("!!document.querySelector('.atrium-pop.is-folder.is-sheet')", timeout=5)
      time.sleep(0.2)
      self._tap(c, *(self._mid(c, '.atrium-pop.is-folder [data-at-pop-act^="f-close"]') if how == 'close' else (384, 300)))
      # The icons in the bar still show arrange mode, so Close keeps it. The dark area closes the sheet and ends it.
      self._settled(c, {'arranging': how == 'close', 'pops': 0, 'cards': 0}, how)
    self._pin(12)
    c.wait_for(f"!!document.querySelector('{LAUNCHER}') && document.querySelectorAll('#atrium-bar .atrium-cell').length === 1", timeout=10)
    for how in ('blank', 'close', 'dark'):
      self._tap(c, *self._mid(c, LAUNCHER))
      c.wait_for(f"!!document.querySelector('{MORE}.is-sheet')", timeout=5)
      time.sleep(0.2)
      self.assertFalse(self._state(c)['arranging'], how)
      self.assertEqual(c.eval(f"[...document.querySelectorAll('{MORE} .atrium-pop-head button')].map((b) => b.textContent)"), ['Close'])
      self._arrange(c)
      if how == 'blank':
        self._shot(c, '05-tablet-arranging')
        self._tap(c, *self._blank_spots(c, MORE)['header'])
        self._wait_arranging(c, False, how)
        self._settled(c, {'arranging': False, 'pops': 1, 'cards': 0}, 'blank tap')
        self._esc(c)
        c.wait_for("!document.querySelector('.atrium-pop')", timeout=4)
        continue
      self._tap(c, *(self._mid(c, f'{MORE} [data-at-pop-act="ov-close"]') if how == 'close' else (384, 300)))
      c.wait_for("!document.querySelector('.atrium-pop, .atrium-scrim')", timeout=4)
      self._wait_arranging(c, False, how)
      self._settled(c, {'arranging': False, 'pops': 0, 'cards': 0}, how)
    self._clean(c)


if __name__ == '__main__':
  unittest.main()
