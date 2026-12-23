"""Headless Chromium E2E tests for Task #440 (Widget & Atrium UX polish):
1. No widget card shows an "Edited by" / "Updated by" line (static or live, inline, float or Full View); the Details
   menu still names the editor.
2. Arrange mode has no Done button in the bar, the More popover or the phone sheet. A click or tap outside the Atrium
   ends it once that click has landed; clicks inside the bar and its popovers keep it; Esc and a click into a widget
   frame end it too.
3. Dragging reorders live in the bar and in a folder popover: a ghost follows the pointer, the tile's slot opens as a
   gap, siblings slide aside without oscillating, and the release glides into the gap and commits. Esc or a release
   outside slides everything home and commits nothing. The folder merge dwell and dragging a folder child onto the bar
   still work. Reduced motion skips the slide.
4. A float drags and resizes freely over the composer and draws above it; only its first placement avoids the composer.
5. Closing a widget (float, Full View, phone) never leaves focus or a ring on an Atrium tile, even from the keyboard.
6. On a zoomed board, Space held in a widget that leaves Space alone pans the board (trackpad swipe and drag), lets go
   on keyup and keeps the trackpad's momentum out of the widget; a widget that takes Space, and controls inside it,
   keep it. Space on a floating or Full View card's chrome arms panning, its header buttons keep Space.
7. In light mode the widget header matches the top bar (--bg-2), unfocused windows a calm grey; dark is unchanged.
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
from test_task426_e2e import _attach_widget_frame, _eval_frame  # noqa: E402

SHOTS = os.environ.get('TASK440_SHOT_DIR')
# Pinned bar tiles left to right, as mid numbers (folders as 'F<id>').
PINS = """(() => [...document.querySelectorAll('#atrium-bar .atrium-cell[data-at-key]')]
  .filter((e) => !e.getAttribute('data-at-temp') && !e.getAttribute('data-at-overflow'))
  .map((e) => e.getAttribute('data-at-folder') ? 'F' + e.getAttribute('data-at-folder') : Number(e.getAttribute('data-at-mid'))))()"""
# Where focus is, and whether any Atrium element holds focus or draws a keyboard ring.
FOCUS = """(() => { const a = document.activeElement;
  const at = (n) => !!(n && n.closest && n.closest('#atrium-bar, .atrium-bar, .atrium-pop'));
  const rings = [...document.querySelectorAll('#atrium-bar *, #atrium-bar, .atrium-pop *')].filter((n) => n.matches(':focus-visible') || n.matches(':focus'));
  return { inAtrium: at(a), rings: rings.length, id: a && a.id || '', tag: a && a.tagName || '',
    outline: a && a !== document.body ? getComputedStyle(a).outlineStyle : 'none' }; })()"""


def _press(c, key, code, vk, text=None):
  down = {'type': 'keyDown', 'key': key, 'code': code, 'windowsVirtualKeyCode': vk, 'nativeVirtualKeyCode': vk}
  if text:
    down['text'] = text
  c.send('Input.dispatchKeyEvent', down)
  c.send('Input.dispatchKeyEvent', dict({k: v for k, v in down.items() if k != 'text'}, type='keyUp'))


def _center(c, selector):
  pt = c.eval(f"""(() => {{ const e = document.querySelector({json.dumps(selector)}); if (!e) return null;
    const r = e.getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2, r.width, r.height]; }})()""")
  assert pt is not None, f'element not found: {selector}'
  return pt


def _click_at(c, x, y):
  c.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': x, 'y': y})
  for kind in ('mousePressed', 'mouseReleased'):
    c.send('Input.dispatchMouseEvent', {'type': kind, 'x': x, 'y': y, 'button': 'left', 'clickCount': 1})


def _click(c, selector):
  x, y, _w, _h = _center(c, selector)
  _click_at(c, x, y)


class Pointer:
  """A held mouse button moved in small steps, like a hand."""

  def __init__(self, c, x, y):
    self.c, self.x, self.y = c, x, y
    c.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': x, 'y': y})
    c.send('Input.dispatchMouseEvent', {'type': 'mousePressed', 'x': x, 'y': y, 'button': 'left', 'buttons': 1, 'clickCount': 1})

  def to(self, x, y, steps=8, pause=0.02):
    x0, y0 = self.x, self.y
    for i in range(1, steps + 1):
      self.x, self.y = x0 + (x - x0) * i / steps, y0 + (y - y0) * i / steps
      self.c.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': self.x, 'y': self.y, 'button': 'left', 'buttons': 1})
      time.sleep(pause)

  def up(self):
    self.c.send('Input.dispatchMouseEvent', {'type': 'mouseReleased', 'x': self.x, 'y': self.y, 'button': 'left', 'buttons': 0, 'clickCount': 1})


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task440E2E(unittest.TestCase):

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

  def _widget(self, title, mode='live'):
    handle, conv = self.senders[len(self.conv_of) % len(self.senders)]
    body = {'html': f'<!doctype html><html><body><p>{title}</p></body></html>', 'mode': mode, 'title': title,
            'summary': title, 'height_hint': 200}
    if mode == 'live':
      body['public'] = {}
    mid = self.home.agents[handle].call('POST', f'/api/v1/conversations/{conv}/widgets', body)['message']['id']
    self.conv_of[mid] = conv
    return mid

  def _ops(self, ops):
    cur = self.home.owner.call('GET', '/api/v1/atrium')
    return self.home.owner.call('POST', '/api/v1/atrium/ops', {'expected_rev': cur['rev'], 'ops': ops})

  def _layout(self):
    return self.home.owner.call('GET', '/api/v1/atrium')

  def _top_order(self):
    lay = self._layout()
    items = {i['id']: i['widget_message_id'] for i in lay['items']}
    return [items[e['id']] if e['kind'] == 'item' else 'F%d' % e['id'] for e in lay['order']]

  def _folder_order(self, fid):
    lay = self._layout()
    items = {i['id']: i['widget_message_id'] for i in lay['items']}
    f = next(f for f in lay['folders'] if f['id'] == fid)
    return [items[e['id']] for e in f['entries']]

  def _page(self, width=1440, height=900, theme='light', reduced=False, mobile=False, atrium=True):
    c = Chrome().open_page(width, height, mobile=mobile)
    self.addCleanup(c.close)
    feats = [{'name': 'prefers-color-scheme', 'value': theme}]
    if reduced:
      feats.append({'name': 'prefers-reduced-motion', 'value': 'reduce'})
    c.send('Emulation.setEmulatedMedia', {'features': feats})
    c.send('Page.addScriptToEvaluateOnNewDocument', {'source': """
      window.__errs = [];
      window.addEventListener('error', (e) => window.__errs.push(String(e.message || e.error || e)));
      window.addEventListener('unhandledrejection', (e) => window.__errs.push(String(e.reason || e)));
    """})
    name, _, val = self.home.owner.cookie.partition('=')
    c.send('Network.setCookie', {'name': name, 'value': val, 'domain': '127.0.0.1', 'path': '/'})
    c.navigate(self.home.base + '/')
    c.wait_for('!!S.board' + (' && !!document.querySelector("#atrium-bar .atrium-cell")' if atrium else ''), timeout=12)
    return c

  def _clean(self, c):
    self.assertEqual(c.eval('window.__errs'), [], 'page errors')

  def _shot(self, c, name):
    if SHOTS:
      c.screenshot(os.path.join(SHOTS, name + '.png'))

  def _arranging(self, c):
    return c.eval("document.getElementById('atrium-bar').classList.contains('is-arranging')")

  def _open_conv(self, c, conv):
    c.eval(f'openConv({conv}, {{ user: true }}), true')
    c.wait_for(f'S.conv && S.conv.id === {conv} && S.msgsConvId === {conv}', timeout=10)

  # === 1. No "Edited by" line on any card; Details still names the editor ===
  def test_01_no_edited_line_on_cards_details_keeps_the_editor(self):
    live = self._widget('Live edited')
    static = self._widget('Static note', mode='static')
    # A non-controller edit is what used to draw "Edited by Owner" under the card.
    self.home.owner.call('PATCH', f'/api/v1/messages/{live}/widget', {'expected_rev': 1, 'public': {'step': 2}})
    for theme in ('light', 'dark'):
      with self.subTest(theme=theme):
        c = self._page(theme=theme, atrium=False)
        self._open_conv(c, self.conv_of[live])
        k = f'.lw-card[data-widget-mid="{live}"]'
        c.wait_for(f"document.querySelector({json.dumps(k)})?.dataset.state === 'ready'", timeout=12)
        c.wait_for(f"!!document.querySelector({json.dumps(k)})?._lw?.state", timeout=12)
        self.assertEqual(c.eval("document.querySelectorAll('.lw-edited').length"), 0)
        # Details still says who edited it.
        c.eval(f"document.querySelector({json.dumps(k)})._lw.moreBtn.click(); true")
        c.wait_for("[...document.querySelectorAll('.lw-menu-meta-row')].some((r) => r.textContent === 'Edited by Owner')", timeout=6)
        _press(c, 'Escape', 'Escape', 27)
        # Full view and a float have no line either, and the frame keeps the full height under the header.
        c.eval(f"ensureWidgets().then((w) => w.floatById({live}, {self.conv_of[live]}, {{ focus: true }})); true")
        c.wait_for(f"!!document.querySelector({json.dumps(k + '.is-floating')})", timeout=8)
        self.assertEqual(c.eval("document.querySelectorAll('.lw-edited').length"), 0)
        self._open_conv(c, self.conv_of[static])
        ks = f'.lw-card[data-widget-mid="{static}"]'
        c.wait_for(f"document.querySelector({json.dumps(ks)})?.dataset.state === 'ready'", timeout=12)
        self.assertEqual(c.eval("document.querySelectorAll('.lw-edited').length"), 0)
        self._shot(c, f'01-cards-{theme}')
        self._clean(c)

  # === 2. Arrange mode without Done: outside clicks end it after they land ===
  def test_02_arrange_without_done_ends_on_outside_click_esc_and_frame_click(self):
    mids = [self._widget(t) for t in ('One', 'Two', 'Three')]
    self._ops([{'op': 'pin', 'widget_message_id': m} for m in reversed(mids)])
    for theme in ('light', 'dark'):
      with self.subTest(theme=theme):
        c = self._page(theme=theme)
        c.eval('atriumUI.openArrange(true)')
        c.wait_for("document.getElementById('atrium-bar').classList.contains('is-arranging')", timeout=5)
        self.assertEqual(c.eval("document.querySelectorAll('.atrium-done').length"), 0)
        self.assertFalse(c.eval("[...document.querySelectorAll('#atrium-bar button')].some((b) => b.textContent.trim() === 'Done')"))
        self._shot(c, f'02-arranging-{theme}')
        # Inside: a tile opens its menu, a click in that menu's empty part keeps arranging.
        _click(c, f'#atrium-bar [data-at-mid="{mids[1]}"]')
        c.wait_for("!!document.querySelector('.atrium-pop')", timeout=5)
        x, y, w, h = _center(c, '.atrium-pop')
        _click_at(c, x, y - h / 2 + 3)
        time.sleep(0.1)
        self.assertTrue(self._arranging(c))
        _press(c, 'Escape', 'Escape', 27)                 # first Esc closes the menu only
        c.wait_for("!document.querySelector('.atrium-pop')", timeout=4)
        self.assertTrue(self._arranging(c))
        # Outside: the click lands (Projects opens) and arranging ends.
        _click(c, '[data-tab="projects"]')
        c.wait_for("!document.getElementById('atrium-bar').classList.contains('is-arranging')", timeout=4)
        c.wait_for("!document.querySelector('#pane-projects').hidden", timeout=4)   # the click itself landed
        # Esc ends it with nothing open.
        c.eval('atriumUI.openArrange(true)')
        _press(c, 'Escape', 'Escape', 27)
        c.wait_for("!document.getElementById('atrium-bar').classList.contains('is-arranging')", timeout=4)
        # A click into a widget's frame ends it too (the frame takes focus; this document sees only a blur).
        c.eval(f"ensureWidgets().then((w) => w.floatById({mids[0]}, {self.conv_of[mids[0]]}, {{ focus: false }})); true")
        k = f'.lw-card[data-widget-mid="{mids[0]}"]'
        c.wait_for(f"document.querySelector({json.dumps(k)})?.dataset.state === 'ready'", timeout=12)
        c.eval(f"document.querySelector('#atrium-bar [data-at-mid=\"{mids[2]}\"]').focus(); true")
        c.eval('atriumUI.openArrange(true)')
        fx, fy, _fw, _fh = _center(c, k + ' iframe')
        _click_at(c, fx, fy)
        c.wait_for("!document.getElementById('atrium-bar').classList.contains('is-arranging')", timeout=4)
        self._clean(c)

  def test_03_more_popover_and_phone_sheet_have_arrange_but_no_done(self):
    mids = [self._widget(f'App {i}') for i in range(6)]
    self._ops([{'op': 'pin', 'widget_message_id': m} for m in reversed(mids)])
    c = self._page(width=1000, height=800)
    _click(c, '#atrium-bar [data-at-overflow="1"]')
    c.wait_for("!!document.querySelector('.atrium-pop.is-overflow [data-at-pop-act=\"ov-arrange\"]')", timeout=5)
    self.assertEqual(c.eval("document.querySelector('[data-at-pop-act=\"ov-arrange\"]').textContent"), 'Arrange')
    _click(c, '[data-at-pop-act="ov-arrange"]')
    c.wait_for("document.getElementById('atrium-bar').classList.contains('is-arranging')", timeout=4)
    self.assertEqual(c.eval("document.querySelectorAll('[data-at-pop-act=\"ov-arrange\"], .atrium-done').length"), 0)
    self.assertTrue(c.eval("!!document.activeElement.closest('.atrium-pop.is-overflow')"), 'keyboard stays in the popover')
    self._clean(c)
    # Phone: the sheet's header keeps Close and Arrange, and no Done appears while arranging; a tap on the scrim ends it.
    p = self._page(width=390, height=844, mobile=True)
    _click(p, '#atrium-bar [data-at-overflow="1"]')
    p.wait_for("!!document.querySelector('#atrium-drawer-sheet [data-at-pop-act=\"ov-arrange\"]')", timeout=5)
    _click(p, '#atrium-drawer-sheet [data-at-pop-act="ov-arrange"]')
    p.wait_for("document.querySelector('#atrium-drawer-sheet').classList.contains('is-arranging')", timeout=4)
    self.assertEqual(p.eval("document.querySelectorAll('#atrium-drawer-sheet [data-at-pop-act=\"ov-arrange\"], .atrium-done').length"), 0)
    self.assertTrue(p.eval("!!document.querySelector('#atrium-drawer-sheet [data-at-pop-act=\"ov-close\"]')"))
    self._shot(p, '03-sheet-arranging')
    if p.eval("!!document.querySelector('.atrium-scrim')"):
      _click_at(p, 195, 30)
      p.wait_for("!document.getElementById('atrium-bar').classList.contains('is-arranging')", timeout=4)
    self._clean(p)

  # === 3. Live drag reorder ===
  def _ghost(self, c):
    return c.eval("""(() => { const g = document.querySelector('.atrium-drag-ghost'); if (!g) return null;
      const r = g.getBoundingClientRect(); return { x: r.left, y: r.top, w: r.width, pe: getComputedStyle(g).pointerEvents }; })()""")

  def _lefts(self, c, mids):
    return c.eval(f"""{json.dumps(mids)}.map((m) => Math.round(document.querySelector('#atrium-bar [data-at-mid="' + m + '"]').getBoundingClientRect().left))""")

  def test_04_bar_drag_reorders_live_esc_and_outside_put_back_dwell_makes_a_folder(self):
    a, b, cc, d = [self._widget(t) for t in ('Alpha', 'Beta', 'Gamma', 'Delta')]
    self._ops([{'op': 'pin', 'widget_message_id': m} for m in (d, cc, b, a)])
    c = self._page()
    self.assertEqual(c.eval(PINS), [a, b, cc, d])
    c.eval('atriumUI.openArrange(true)')
    slots = self._lefts(c, [a, b, cc, d])
    step = slots[1] - slots[0]
    ax, ay, _w, _h = _center(c, f'#atrium-bar [data-at-mid="{a}"]')
    gx, _gy, gw, _gh = _center(c, f'#atrium-bar [data-at-mid="{cc}"]')
    rev0 = self._layout()['rev']
    # 1. Alpha to the right quarter of Gamma: Beta and Gamma slide left, Alpha's slot opens at the third place.
    hand = Pointer(c, ax, ay)
    hand.to(slots[1] + step * 0.85 + _w / 2 - step / 2, ay)   # Beta's right quarter
    time.sleep(0.3)
    hand.to(gx + gw * 0.4, ay, steps=6)                        # Gamma's right quarter
    time.sleep(0.35)
    ghost = self._ghost(c)
    self.assertIsNotNone(ghost)
    self.assertEqual(ghost['pe'], 'none')
    self.assertLess(abs(ghost['x'] + ghost['w'] / 2 - hand.x), ghost['w'], ghost)
    self.assertEqual(self._lefts(c, [b, cc, a, d]), slots, 'Beta, Gamma slid left and Alpha holds the gap at the third slot')
    self.assertEqual(c.eval(f"getComputedStyle(document.querySelector('#atrium-bar [data-at-mid=\"{a}\"]')).opacity"), '0')
    self.assertEqual(c.eval(PINS), [a, b, cc, d], 'the DOM waits for the drop')
    # A resting or trembling pointer never makes the row oscillate.
    seen = set()
    for i in range(8):
      hand.to(hand.x + (3 if i % 2 else -3), ay, steps=1)
      time.sleep(0.06)
      seen.add(tuple(self._lefts(c, [a, b, cc, d])))
    self.assertEqual(len(seen), 1, seen)
    self._shot(c, '04-bar-live-drag')
    hand.up()
    c.wait_for(f"JSON.stringify({PINS}) === {json.dumps(json.dumps([b, cc, a, d], separators=(',', ':')))}", timeout=6)
    self.assertEqual(self._top_order(), [b, cc, a, d])
    c.wait_for("!document.querySelector('.atrium-drag-ghost, .is-live-shift')", timeout=3)
    self.assertTrue(self._arranging(c), 'a drag keeps arranging on')
    # 2. Esc mid-drag: everything slides home and nothing is sent.
    rev1 = self._layout()['rev']
    self.assertGreater(rev1, rev0)
    dx, dy, _w2, _h2 = _center(c, f'#atrium-bar [data-at-mid="{d}"]')
    bx, _by, bw, _bh = _center(c, f'#atrium-bar [data-at-mid="{b}"]')
    hand = Pointer(c, dx, dy)
    hand.to(bx - bw * 0.4, dy, steps=10)
    time.sleep(0.3)
    self.assertNotEqual(self._lefts(c, [b, cc, a, d]), slots, 'the preview moved')
    _press(c, 'Escape', 'Escape', 27)
    time.sleep(0.35)
    hand.up()
    c.wait_for("!document.querySelector('.atrium-drag-ghost, .is-live-shift')", timeout=3)
    self.assertEqual(self._lefts(c, [b, cc, a, d]), slots)
    self.assertEqual(self._layout()['rev'], rev1)
    self.assertTrue(self._arranging(c), 'Esc during a drag cancels the move, not arrange mode')
    # 3. Released outside the bar: back home, nothing sent.
    hand = Pointer(c, dx, dy)
    hand.to(dx - step * 2, dy + 260, steps=10)
    time.sleep(0.25)
    hand.up()
    c.wait_for("!document.querySelector('.atrium-drag-ghost, .is-live-shift')", timeout=3)
    self.assertEqual(c.eval(PINS), [b, cc, a, d])
    self.assertEqual(self._layout()['rev'], rev1)
    # 4. Held over the middle of a tile: the dwell still makes a folder of the two.
    bx, by, _bw, _bh = _center(c, f'#atrium-bar [data-at-mid="{b}"]')
    ax, _ay, _aw, _ah = _center(c, f'#atrium-bar [data-at-mid="{a}"]')
    hand = Pointer(c, bx, by)
    hand.to(ax, by, steps=10)
    c.wait_for(f"document.querySelector('#atrium-bar [data-at-mid=\"{a}\"]').classList.contains('is-drop-folder')", timeout=3)
    hand.up()
    c.wait_for("!!document.querySelector('#atrium-bar [data-at-folder]')", timeout=6)
    lay = self._layout()
    folder = next(f for f in lay['folders'] if len(f['entries']) == 2)
    self.assertEqual(sorted(self._folder_order(folder['id'])), sorted([a, b]))
    _press(c, 'Escape', 'Escape', 27)                     # the new folder's rename dialog
    self._clean(c)

  def test_05_folder_popover_drag_reorders_live_and_drag_out_still_moves_to_top(self):
    x, y, z, top = [self._widget(t) for t in ('Xray', 'Yankee', 'Zulu', 'Topper')]
    made = self._ops([{'op': 'pin', 'widget_message_id': top}, {'op': 'folder_create', 'name': 'Kit', 'temp_id': 'k'}]
                     + [{'op': 'pin', 'widget_message_id': m, 'folder_id': 'k'} for m in (x, y, z)])
    fid = next(f['id'] for f in made['folders'] if f['name'] == 'Kit')
    for reduced in (False, True):
      with self.subTest(reduced=reduced):
        if reduced:
          self._ops([{'op': 'move', 'target': {'kind': 'item', 'id': next(i['id'] for i in self._layout()['items'] if i['widget_message_id'] == m)},
                      'folder_id': fid, 'before': None} for m in (x, y, z)])
        c = self._page(reduced=reduced)
        c.eval('atriumUI.openArrange(true)')
        _click(c, f'#atrium-bar [data-at-folder="{fid}"]')
        cell = lambda m: f'.atrium-pop.is-folder .atrium-grid-cell[data-at-mid="{m}"]'
        c.wait_for(f"!!document.querySelector({json.dumps(cell(z))})", timeout=5)
        start = self._folder_order(fid)
        first, second, third = start
        pos = lambda m: c.eval(f"(() => {{ const r = document.querySelector({json.dumps(cell(m))}).closest('.atrium-grid-item').getBoundingClientRect(); return [Math.round(r.left), Math.round(r.top)]; }})()")
        s0, s1, s2 = pos(first), pos(second), pos(third)
        fx, fy, _fw, _fh = _center(c, cell(first))
        tx, ty, tw, _th = _center(c, cell(third))
        hand = Pointer(c, fx, fy)
        sx, sy, sw, _sh = _center(c, cell(second))
        hand.to(sx + sw * 0.45, sy)
        time.sleep(0.3)
        hand.to(tx + tw * 0.45, ty, steps=6)
        time.sleep(0.3)
        if reduced:
          self.assertEqual(c.eval("getComputedStyle(document.querySelector('.atrium-grid-item.is-live-shift')).transitionDuration"), '0s')
        self.assertEqual([pos(second), pos(third), pos(first)], [s0, s1, s2])
        self.assertIsNotNone(self._ghost(c))
        hand.up()
        c.wait_for(f"!document.querySelector('.atrium-drag-ghost')", timeout=3)
        time.sleep(0.2)
        self.assertEqual(self._folder_order(fid), [second, third, first])
        self._clean(c)
    # A folder child dragged onto the bar leaves the folder for the top level (the grid slides back meanwhile).
    c.wait_for(f"!!document.querySelector({json.dumps(cell(first))})", timeout=5)
    fx, fy, _fw, _fh = _center(c, cell(first))
    px, py, pw, _ph = _center(c, f'#atrium-bar [data-at-mid="{top}"]')
    hand = Pointer(c, fx, fy)
    hand.to(px + pw * 0.4, py, steps=12)
    time.sleep(0.3)
    self.assertFalse(c.eval("[...document.querySelectorAll('.atrium-pop.is-folder .atrium-grid-item')].some((u) => u.style.transform)"))
    hand.up()
    c.wait_for(f"!!document.querySelector('#atrium-bar [data-at-mid=\"{first}\"]')", timeout=6)
    self.assertNotIn(first, self._folder_order(fid))

  # === 4. Floats move and resize over the composer ===
  def test_06_float_drags_and_resizes_over_the_composer_and_draws_above_it(self):
    mid = self._widget('Floaty')
    c = self._page(height=900, atrium=False)
    self._open_conv(c, self.conv_of[mid])
    c.wait_for("!!document.querySelector('.composer')?.getClientRects().length", timeout=8)
    c.eval(f"ensureWidgets().then((w) => w.floatById({mid}, {self.conv_of[mid]}, {{ focus: false }})); true")
    k = f'.lw-card[data-widget-mid="{mid}"].is-floating'
    c.wait_for(f"!!document.querySelector({json.dumps(k)}) && document.querySelector({json.dumps(k)}).getAnimations().length === 0", timeout=8)
    rect = lambda: c.eval(f"(() => {{ const r = document.querySelector({json.dumps(k)}).getBoundingClientRect(); return [r.left, r.top, r.width, r.height].map(Math.round); }})()")
    ctop = c.eval("Math.round(document.querySelector('.composer').getBoundingClientRect().top)")
    x0, y0, w0, h0 = rect()
    self.assertLessEqual(y0 + h0, ctop, 'a first placement still lands above the composer')
    # Drag it down over the composer.
    hand = Pointer(c, x0 + 60, y0 + 18)
    hand.to(x0 + 60, y0 + 18 + (ctop - y0 - h0) + 120, steps=10)
    hand.up()
    time.sleep(0.2)
    x1, y1, w1, h1 = rect()
    self.assertGreater(y1 + h1, ctop + 100, (y1, h1, ctop))
    self.assertLessEqual(y1 + h1, c.eval('innerHeight') - 8)
    # It draws above the composer, and its own controls take the click there.
    hit = c.eval(f"(() => {{ const e = document.elementFromPoint({x1 + w1 // 2}, {ctop + 20}); return !!e && !!e.closest({json.dumps(k)}); }})()")
    self.assertTrue(hit, 'the float covers the composer')
    # Resize from the corner, down to the window edge.
    hand = Pointer(c, x1 + w1 - 5, y1 + h1 - 5)
    hand.to(x1 + w1 - 5, y1 + h1 + 400, steps=8)
    hand.up()
    time.sleep(0.2)
    _x2, y2, _w2, h2 = rect()
    self.assertEqual(y2 + h2, c.eval('innerHeight') - 8)
    self.assertEqual(y2, y1, 'a resize keeps the corner it started from')
    # The composer still works where the float doesn't cover it.
    cx = c.eval("Math.round(document.querySelector('.composer textarea, .composer [contenteditable]').getBoundingClientRect().left + 30)")
    _click_at(c, cx, ctop + 24)
    self.assertTrue(c.eval("!!document.activeElement.closest('.composer')"))
    self._shot(c, '06-float-over-composer')
    self._clean(c)

  # === 5. Closing never leaves focus or a ring on an Atrium tile ===
  def _keyboard_open(self, c, mid):
    tile = f'#atrium-bar [data-at-mid="{mid}"]'
    _press(c, 'Shift', 'ShiftLeft', 16)                    # keyboard modality: focus moves draw rings from now on
    c.eval(f"document.querySelector({json.dumps(tile)}).focus(); true")
    self.assertTrue(c.eval(f"document.querySelector({json.dumps(tile)}).matches(':focus-visible')"))
    _press(c, 'Enter', 'Enter', 13, text='\r')
    c.wait_for(f"(() => {{ const r = widgetsUI?.getRuntime({mid}); return !!r && r.visible; }})()", timeout=10)

  def test_07_closing_a_widget_leaves_no_focus_or_ring_on_atrium(self):
    a, b = self._widget('Closer A'), self._widget('Closer B')
    self._ops([{'op': 'pin', 'widget_message_id': m} for m in (b, a)])
    c = self._page()
    self._open_conv(c, self.conv_of[a])
    # Float, opened and closed from the keyboard.
    self._keyboard_open(c, a)
    c.eval(f'widgetsUI.focusRuntime({a}, {{ focus: true }}); true')
    c.wait_for(f"!!document.activeElement.closest('.lw-card[data-widget-mid=\"{a}\"]') || document.activeElement.tagName === 'IFRAME'", timeout=5)
    c.eval(f'widgetsUI.closeRuntime({a}); true')
    time.sleep(0.25)
    f = c.eval(FOCUS)
    self.assertFalse(f['inAtrium'], f)
    self.assertEqual(f['rings'], 0, f)
    self.assertEqual(f['outline'], 'none', f)
    # Full view, left with Escape and the close button.
    self._keyboard_open(c, b)
    k = f'.lw-card[data-widget-mid="{b}"]'
    full_btn = json.dumps(k + ' .lw-tool[aria-label="Open full view"]')
    c.eval(f"document.querySelector({full_btn}).focus(); true")
    _press(c, 'Enter', 'Enter', 13, text='\r')
    c.wait_for(f"!!document.querySelector({json.dumps(k + '.is-expanded')})", timeout=6)
    c.eval(f"""[...document.querySelectorAll({json.dumps(k + ' .lw-tool')})].find((b) => /^(Close|Exit) full view$/.test(b.getAttribute('aria-label') || '')
      && b.getClientRects().length).focus(); true""")
    _press(c, 'Enter', 'Enter', 13, text='\r')
    c.wait_for(f"!document.querySelector({json.dumps(k + '.is-expanded')})", timeout=6)
    time.sleep(0.25)
    f = c.eval(FOCUS)
    self.assertFalse(f['inAtrium'], f)
    self.assertEqual(f['rings'], 0, f)
    c.eval(f'widgetsUI.closeRuntime({b}); true')
    time.sleep(0.25)
    f = c.eval(FOCUS)
    self.assertFalse(f['inAtrium'], f)
    self.assertEqual(f['rings'], 0, f)
    # Keyboard travel inside the Atrium still works.
    c.eval(f"document.querySelector('#atrium-bar [data-at-mid=\"{b}\"]').focus(); true")
    _press(c, 'ArrowRight', 'ArrowRight', 39)
    self.assertEqual(c.eval("Number(document.activeElement.getAttribute('data-at-mid'))"), a)
    self._clean(c)
    # Phone: Full View closed from its own button.
    p = self._page(width=390, height=844, mobile=True)
    self._open_conv(p, self.conv_of[a])
    p.eval(f"ensureWidgets().then((w) => w.openRuntime({a}, {{ convId: {self.conv_of[a]}, title: 'Closer A', focus: true, "
           f"triggerEl: document.querySelector('#atrium-bar .atrium-cell') }})); true")
    kp = f'.lw-card[data-widget-mid="{a}"].is-expanded'
    p.wait_for(f"!!document.querySelector({json.dumps(kp)})", timeout=10)
    _click(p, kp + ' button[aria-label="Close widget"]')
    p.wait_for(f"!document.querySelector({json.dumps(kp)})", timeout=6)
    time.sleep(0.3)
    f = p.eval(FOCUS)
    self.assertFalse(f['inAtrium'], f)
    self.assertEqual(f['rings'], 0, f)
    self._clean(p)


  # === 6. Space pans a zoomed board over a widget that leaves Space alone ===
  def _frame_widget(self, tag, script=''):
    handle, conv = self.senders[len(self.conv_of) % len(self.senders)]
    html = ('<!doctype html><html><body style="margin:0;font:14px sans-serif">'
            f'<p style="margin:8px">{tag}</p><input id="in" style="margin:8px;width:120px"><button id="btn" type="button">Go</button>'
            '<div style="height:2400px"></div>'
            f'<script>document.body.dataset.wid = {json.dumps(tag)}; window.__keys = [];'
            "addEventListener('keydown', (e) => window.__keys.push(e.code));"
            f'{script}</script></body></html>')
    mid = self.home.agents[handle].call('POST', f'/api/v1/conversations/{conv}/widgets', {
      'html': html, 'mode': 'live', 'title': tag, 'summary': tag, 'height_hint': 320, 'public': {}})['message']['id']
    self.conv_of[mid] = conv
    return mid

  def _focus_frame(self, c, card_sel):
    c.wait_for(f"""(async () => {{ const e = document.querySelector({json.dumps(card_sel + ' iframe')}); if (!e) return false;
      const a = e.getBoundingClientRect(); await new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
      const b = e.getBoundingClientRect(); return a.left === b.left && a.top === b.top && a.width === b.width; }})()""", timeout=6)
    for _ in range(2):
      x, y, w, h = _center(c, card_sel + ' iframe')
      # A blank spot at the frame's top right, kept inside the window (a zoomed frame can run past its edges).
      iw, ih = c.eval('[innerWidth, innerHeight]')
      _click_at(c, min(x + w / 2 - 30, iw - 30), min(max(y - h / 2 + 20, 70), ih - 30))
      try:
        c.wait_for("document.activeElement.tagName === 'IFRAME'", timeout=2)
        return x, y, w, h
      except Exception:
        time.sleep(0.3)
    c.wait_for("document.activeElement.tagName === 'IFRAME'", timeout=2)
    return x, y, w, h

  def _zoom_in(self, c, x, y):
    c.send('Input.dispatchKeyEvent', {'type': 'keyDown', 'key': 'Alt', 'code': 'AltLeft', 'windowsVirtualKeyCode': 18, 'modifiers': 1})
    c.send('Input.dispatchMouseEvent', {'type': 'mouseWheel', 'x': x, 'y': y, 'deltaX': 0, 'deltaY': -240, 'modifiers': 1})
    c.wait_for('window.LyraViewportZoom && viewportScale() > 1.2', timeout=5)
    c.send('Input.dispatchKeyEvent', {'type': 'keyUp', 'key': 'Alt', 'code': 'AltLeft', 'windowsVirtualKeyCode': 18})
    time.sleep(0.3)

  def _space(self, c, kind):
    ev = {'type': kind, 'key': ' ', 'code': 'Space', 'windowsVirtualKeyCode': 32, 'nativeVirtualKeyCode': 32}
    if kind == 'keyDown':
      ev['text'] = ' '
    c.send('Input.dispatchKeyEvent', ev)

  def _vz(self, c):
    return c.eval('(() => { const s = LyraViewportZoom.getActiveState(); return [Math.round(s.tx), Math.round(s.ty)]; })()')

  def _ready(self, c):
    return c.eval("document.body.classList.contains('is-viewport-pan-ready')")

  def test_08_space_pans_a_zoomed_board_over_a_widget_that_leaves_space_alone(self):
    free = self._frame_widget('SpaceFree')
    keeper = self._frame_widget('SpaceKeeper', "addEventListener('keydown', (e) => { if (e.code === 'Space') e.preventDefault(); });")
    c = self._page(height=900, atrium=False)
    self._open_conv(c, self.conv_of[free])
    k = f'.lw-card[data-widget-mid="{free}"]'
    c.wait_for(f"document.querySelector({json.dumps(k)})?.dataset.state === 'ready'", timeout=12)
    c.eval(f"document.querySelector({json.dumps(k)}).scrollIntoView({{ block: 'center' }}); true")
    time.sleep(0.3)
    fx, fy, fw, fh = _center(c, k + ' iframe')
    sid = _attach_widget_frame(c, 'SpaceFree')
    self.assertIsNotNone(sid)
    # At 100% Space belongs to the widget.
    self._focus_frame(c, k)
    self._space(c, 'keyDown')
    time.sleep(0.2)
    self.assertFalse(self._ready(c))
    self._space(c, 'keyUp')
    _eval_frame(c, sid, 'document.scrollingElement.scrollTop = 0, true')
    # Zoom the board, then hold Space in the widget: the board arms, a two-finger swipe and a drag pan it.
    self._zoom_in(c, fx, fy)
    fx, fy, fw, fh = self._focus_frame(c, k)
    v0 = self._vz(c)
    self._space(c, 'keyDown')
    c.wait_for("document.body.classList.contains('is-viewport-pan-ready')", timeout=3)
    for _ in range(4):
      c.send('Input.dispatchMouseEvent', {'type': 'mouseWheel', 'x': fx, 'y': fy, 'deltaX': 60, 'deltaY': 40})
      time.sleep(0.03)
    c.wait_for(f"JSON.stringify((() => {{ const s = LyraViewportZoom.getActiveState(); return [Math.round(s.tx), Math.round(s.ty)]; }})()) !== {json.dumps(json.dumps(v0, separators=(',', ':')))}", timeout=3)
    v1 = self._vz(c)
    self.assertNotEqual(v1, v0)
    self.assertTrue(self._ready(c), 'the swipe keeps Space armed while the frame has focus')
    time.sleep(0.35)
    hand = Pointer(c, fx, fy)
    hand.to(fx - 80, fy - 50, steps=6)
    hand.up()
    time.sleep(0.15)
    v2 = self._vz(c)
    self.assertNotEqual(v2, v1)
    self.assertEqual(c.eval("document.activeElement.tagName"), 'IFRAME', 'the drag leaves focus in the widget')
    self.assertEqual(_eval_frame(c, sid, 'document.scrollingElement.scrollTop'), 0, 'held Space never scrolled the widget')
    self._space(c, 'keyUp')
    c.wait_for("!document.body.classList.contains('is-viewport-pan-ready')", timeout=3)
    # A swipe released mid-motion: the momentum that follows never reaches the widget.
    self._space(c, 'keyDown')
    c.wait_for("document.body.classList.contains('is-viewport-pan-ready')", timeout=3)
    c.send('Input.dispatchMouseEvent', {'type': 'mouseWheel', 'x': fx, 'y': fy, 'deltaX': 0, 'deltaY': 60})
    self._space(c, 'keyUp')
    c.wait_for("document.body.classList.contains('is-viewport-pan-inertia')", timeout=2)
    for _ in range(3):
      c.send('Input.dispatchMouseEvent', {'type': 'mouseWheel', 'x': fx, 'y': fy, 'deltaX': 0, 'deltaY': 40})
      time.sleep(0.03)
    self.assertEqual(_eval_frame(c, sid, 'document.scrollingElement.scrollTop'), 0, 'momentum stayed out of the widget')
    c.wait_for("!document.body.classList.contains('is-viewport-pan-inertia')", timeout=3)
    self.assertFalse(self._ready(c))
    # Controls inside the widget keep Space: the input types it, the button gets it.
    _eval_frame(c, sid, "document.getElementById('in').focus(), true")
    self.assertEqual(_eval_frame(c, sid, 'document.activeElement.id'), 'in')
    self._space(c, 'keyDown')
    time.sleep(0.2)
    self.assertFalse(self._ready(c), 'Space in a text field types')
    self._space(c, 'keyUp')
    self.assertEqual(_eval_frame(c, sid, "document.getElementById('in').value"), ' ')
    _eval_frame(c, sid, "document.getElementById('btn').focus(), true")
    self._space(c, 'keyDown')
    time.sleep(0.2)
    self.assertFalse(self._ready(c), 'Space on a button presses it')
    self._space(c, 'keyUp')
    # A widget that takes Space keeps it whole.
    self._open_conv(c, self.conv_of[keeper])
    kk = f'.lw-card[data-widget-mid="{keeper}"]'
    c.wait_for(f"document.querySelector({json.dumps(kk)})?.dataset.state === 'ready'", timeout=12)
    c.eval(f"document.querySelector({json.dumps(kk)}).scrollIntoView({{ block: 'center' }}); true")
    time.sleep(0.3)
    ksid = _attach_widget_frame(c, 'SpaceKeeper')
    self._focus_frame(c, kk)
    self._space(c, 'keyDown')
    time.sleep(0.25)
    self.assertFalse(self._ready(c), 'the widget took Space')
    self._space(c, 'keyUp')
    self.assertIn('Space', _eval_frame(c, ksid, 'window.__keys'))
    self._clean(c)

  def test_09_space_on_zoomed_card_chrome_arms_header_buttons_keep_it(self):
    mid = self._frame_widget('ChromeSpace')
    c = self._page(height=900, atrium=False)
    self._open_conv(c, self.conv_of[mid])
    c.eval(f"ensureWidgets().then((w) => w.floatById({mid}, {self.conv_of[mid]}, {{ focus: false }})); true")
    k = f'.lw-card[data-widget-mid="{mid}"]'
    c.wait_for(f"document.querySelector({json.dumps(k + '.is-floating')})?.dataset.state === 'ready'", timeout=12)
    fx, fy, _fw, _fh = _center(c, k + ' iframe')
    self._zoom_in(c, fx, fy)
    for mode in ('float', 'full'):
      with self.subTest(mode=mode):
        if mode == 'full':
          full_btn = json.dumps(k + ' .lw-tool[aria-label="Open full view"]')
          c.eval(f"document.querySelector({full_btn}).click(); true")
          c.wait_for(f"!!document.querySelector({json.dumps(k + '.is-expanded')})", timeout=6)
          time.sleep(0.3)
        c.eval(f"document.querySelector({json.dumps(k + ' .lw-frame-box')}).focus(); true")
        self._space(c, 'keyDown')
        c.wait_for("document.body.classList.contains('is-viewport-pan-ready')", timeout=3)
        self._space(c, 'keyUp')
        c.wait_for("!document.body.classList.contains('is-viewport-pan-ready')", timeout=3)
        more_btn = json.dumps(k + ' .lw-tool[aria-label="More"]')
        c.eval(f"document.querySelector({more_btn}).focus(); true")
        self._space(c, 'keyDown')
        time.sleep(0.2)
        self.assertFalse(self._ready(c), 'a header button keeps Space')
        self._space(c, 'keyUp')
        _press(c, 'Escape', 'Escape', 27) if c.eval("!!document.querySelector('.lw-menu')") else None
    self._clean(c)

  # === 7. The light-mode widget header matches the top bar; dark is unchanged ===
  def test_10_light_header_matches_the_top_bar_and_dark_is_unchanged(self):
    a, b = self._widget('Header A'), self._widget('Header B')
    look = """(sel, expr) => { const cv = document.createElement('canvas').getContext('2d', { willReadFrequently: true });
      const rgb = (v) => { cv.clearRect(0, 0, 1, 1); cv.fillStyle = v; cv.fillRect(0, 0, 1, 1); return [...cv.getImageData(0, 0, 1, 1).data].slice(0, 3); };
      const L = (c) => { const [r, g, b] = c.map((n) => (n /= 255) <= .03928 ? n / 12.92 : ((n + .055) / 1.055) ** 2.4); return .2126 * r + .7152 * g + .0722 * b; };
      const ratio = (x, y) => { const [p, q] = [L(x), L(y)].sort((m, n) => n - m); return +((p + .05) / (q + .05)).toFixed(2); };
      const probe = document.createElement('div'); probe.style.background = expr; document.body.append(probe);
      const want = rgb(getComputedStyle(probe).backgroundColor); probe.remove();
      const head = document.querySelector(sel); const bg = rgb(getComputedStyle(head).backgroundColor);
      // Traffic-light dots show colour, not text, so they are not ink here.
      const ink = [...head.querySelectorAll('.lw-title, .lw-badge, .lw-tool:not(.is-tl)')].filter((e) => e.getClientRects().length)
        .map((e) => ratio(rgb(getComputedStyle(e).color), bg));
      return { bg, want, minInk: Math.min(...ink), topbar: rgb(getComputedStyle(document.querySelector('.topbar')).backgroundColor) }; }"""
    for theme in ('light', 'dark'):
      with self.subTest(theme=theme):
        c = self._page(theme=theme, atrium=False)
        self._open_conv(c, self.conv_of[a])
        ka = f'.lw-card[data-widget-mid="{a}"]'
        c.wait_for(f"document.querySelector({json.dumps(ka)})?.dataset.state === 'ready'", timeout=12)
        focused_expr = 'var(--bg-2)' if theme == 'light' else 'color-mix(in srgb, var(--text) 2.5%, var(--card))'
        inline = c.eval(f"({look})({json.dumps(ka + ' > .lw-head')}, {json.dumps(focused_expr)})")
        self.assertEqual(inline['bg'], inline['want'], inline)
        if theme == 'light':
          self.assertEqual(inline['bg'], inline['topbar'], inline)
        self.assertGreaterEqual(inline['minInk'], 4.5, inline)
        # Two floats: the one behind is unfocused.
        for m in (a, b):
          c.eval(f"ensureWidgets().then((w) => w.floatById({m}, {self.conv_of[m]}, {{ focus: true }})); true")
          fsel = json.dumps(f'.lw-card[data-widget-mid="{m}"].is-floating')
          c.wait_for(f"!!document.querySelector({fsel})", timeout=8)
          time.sleep(0.3)
        c.wait_for(f"!!document.querySelector({json.dumps(ka + '.is-unfocused')})", timeout=4)
        calm_expr = 'color-mix(in srgb, var(--bg) 40%, var(--bg-2))' if theme == 'light' else '#1b1c1f'
        calm = c.eval(f"({look})({json.dumps(ka + ' > .lw-head')}, {json.dumps(calm_expr)})")
        self.assertEqual(calm['bg'], calm['want'], calm)
        self.assertGreaterEqual(calm['minInk'], 4.5, calm)
        self._shot(c, f'10-headers-{theme}')
        self._clean(c)


if __name__ == '__main__':
  unittest.main()
