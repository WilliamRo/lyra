"""Headless Chromium E2E tests for Task #479: a floating widget dragged to the far-left edge snaps over the side rails.

Rules covered (all with real mouse and key input):
  1. a translucent preview of the Agents + Conversations place while dragging, the dock on release, the chat free
  2. Escape, pointercancel and blur give back the place the drag started from; off-edge button releases with a visible
     snap preview commit the dock (Task #513); an ordinary drag that shows no preview keeps the place it reached (Task #390)
  3. nothing happens where the rails are not beside the chat; the thread, the composer and Send stay usable
  4. the edge follows the live chat seam; dragging away brings the floating size back under the pointer; a header
     double-click goes snapped <-> full view; Backquote closes and reopens it snapped; Light and Dark
  5. one slot: a second widget sends the first one back to its floating place
"""

# === Imports and constants ===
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
from cdp import Chrome  # noqa: E402

PREFIX = 'lyra.widgets.floatRect.v1:'
FLOAT = {'x': 760, 'y': 200, 'w': 420, 'h': 300}
SHOTS = os.environ.get('LYRA_TASK479_SHOTS')
HTML = ('<!doctype html><html><body style="margin:0;padding:12px;font:14px system-ui"><h3>%s</h3>'
        '<p>Side by side with the chat.</p></body></html>')

GEO = """(() => {
  const box = (n) => { if (!n || !n.getClientRects().length) return null; const r = n.getBoundingClientRect();
    return { x: r.left, y: r.top, w: r.width, h: r.height, r: r.right, b: r.bottom }; };
  const card = document.querySelector(%s);
  const W = card && card._lw;
  return {
    card: box(card), head: box(card && card.querySelector('.lw-head')), title: box(card && card.querySelector('.lw-title')),
    snapped: !!card && card.classList.contains('is-snapped'), floating: !!card && card.classList.contains('is-floating'),
    expanded: !!card && card.classList.contains('is-expanded'),
    saved: W ? ((s) => s && { x: s.x, y: s.y, w: s.w, h: s.h })(JSON.parse(localStorage.getItem('""" + PREFIX + """' + W.key) || 'null')) : null,
    preview: box(document.querySelector('.lw-snap')), agents: box(document.getElementById('pane-agents')),
    list: box(document.querySelector('#pane-chats .conv-list-wrap')), view: box(document.querySelector('#pane-chats .conv-view')),
    dragging: document.body.classList.contains('is-lw-dragging') || document.body.classList.contains('is-lw-tracking'),
  };
})()"""


# === Tests ===
@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task479LeftEdgeSnapE2E(unittest.TestCase):

  # --- Helpers ---
  def setUp(self):
    self.home = board.SeededBoard()
    self.addCleanup(self.home.close)
    self.home.seed()
    self.conv = self.home.task_conv

  def _widget(self, title):
    return self.home.agents['dario'].call('POST', f'/api/v1/conversations/{self.conv}/widgets', {
      'html': HTML % title, 'mode': 'live', 'title': title, 'summary': f'Summary for {title}.', 'height_hint': 220,
      'public': {'n': 1},
    })['message']['id']

  def _page(self, rects, width=1440, height=900, theme='light'):
    c = Chrome().open_page(width, height, mobile=False)
    self.addCleanup(c.close)
    self._size(c, width, height)
    c.send('Emulation.setEmulatedMedia', {'features': [{'name': 'prefers-color-scheme', 'value': theme}]})
    seed = {PREFIX + (k if isinstance(k, str) else f'local:{k}'): v for k, v in rects.items()}
    c.send('Page.addScriptToEvaluateOnNewDocument', {'source': """
      window.__errs = [];
      window.addEventListener('error', (e) => window.__errs.push(String(e.message || e.error || e)));
      window.addEventListener('unhandledrejection', (e) => window.__errs.push(String(e.reason || e)));
      document.addEventListener('securitypolicyviolation', (e) => window.__errs.push('csp ' + e.violatedDirective));
      for (const [k, v] of Object.entries(%s)) localStorage.setItem(k, JSON.stringify(v));
    """ % json.dumps(seed)})
    name, _, val = self.home.owner.cookie.partition('=')
    c.send('Network.setCookie', {'name': name, 'value': val, 'domain': '127.0.0.1', 'path': '/'})
    c.navigate(self.home.base + '/')
    c.wait_for('!!S.board', timeout=12)
    c.eval(f'setTab("chats"); openConv({int(self.conv)}); true')
    c.wait_for('typeof widgetsUI !== "undefined" && !!widgetsUI && document.querySelectorAll("#messages .msg").length >= 1',
               timeout=10)
    return c

  def _size(self, c, width, height):
    c.send('Emulation.setDeviceMetricsOverride', {'width': width, 'height': height, 'deviceScaleFactor': 1, 'mobile': False})

  def _open(self, c, mid):
    c.eval(f'widgetsUI.openRuntime({mid}, {{ convId: {self.conv}, focus: true, skipAnim: true }}), true')
    sel = self._sel(mid)
    c.wait_for(f'!!document.querySelector({json.dumps(sel + ".is-floating iframe")})', timeout=12)
    self._settle(c)
    c.eval(f"""(() => {{ const f = document.querySelector({json.dumps(sel)} + ' iframe'); f.__same = true; return true; }})()""")
    return sel

  def _sel(self, mid):
    return f'#widget-stage > .lw-card[data-widget-mid="{mid}"]'

  def _settle(self, c, frames=4):
    c.eval('new Promise((r) => { let n = %d; const f = () => (n-- ? requestAnimationFrame(f) : r(true)); f(); })' % frames)

  def _geo(self, c, sel):
    return c.eval(GEO % json.dumps(sel))

  def _mouse(self, c, typ, x, y, buttons=1, count=1):
    ev = {'type': typ, 'x': x, 'y': y, 'button': 'left' if (buttons or typ == 'mouseReleased') else 'none', 'buttons': buttons}
    if typ != 'mouseMoved':
      ev['clickCount'] = count
    c.send('Input.dispatchMouseEvent', ev)

  def _grab(self, c, sel, share=None):
    """Press on the header: on its title, or at a share of its width."""
    g = self._geo(c, sel)
    x = g['title']['x'] + 12 if share is None else g['head']['x'] + g['head']['w'] * share
    y = g['head']['y'] + g['head']['h'] / 2
    self._mouse(c, 'mouseMoved', x, y, 0)
    self._mouse(c, 'mousePressed', x, y)
    return x, y

  def _move(self, c, a, b, steps=6):
    for i in range(1, steps + 1):
      self._mouse(c, 'mouseMoved', a[0] + (b[0] - a[0]) * i / steps, a[1] + (b[1] - a[1]) * i / steps)
      time.sleep(0.012)
    self._settle(c, 2)

  def _drag(self, c, sel, to, share=None, release=True):
    at = self._grab(c, sel, share)
    self._move(c, at, to)
    if release:
      self._mouse(c, 'mouseReleased', *to, 0)
      self._settle(c)
    return at

  def _dock(self, c, sel):
    self._drag(c, sel, (6, 420))
    g = self._geo(c, sel)
    self.assertTrue(g['snapped'], f'not snapped: {g}')
    return g

  def _key(self, c, key, code, vk, text=''):
    for typ in ('keyDown', 'keyUp'):
      ev = {'type': typ, 'key': key, 'code': code, 'windowsVirtualKeyCode': vk, 'nativeVirtualKeyCode': vk}
      if text and typ == 'keyDown':
        ev['text'] = text
      c.send('Input.dispatchKeyEvent', ev)

  def _shot(self, c, name):
    if SHOTS:
      import base64
      data = c.send('Page.captureScreenshot', {'format': 'png'})
      (Path(SHOTS) / f'{name}.png').write_bytes(base64.b64decode(data.get('result', data)['data']))

  def _frame_gap(self, c, sel):
    """How far the frame ends from the card's right and bottom edge (borders, and the live strip below it)."""
    time.sleep(0.3)                                                 # a height change outside a drag takes 160 ms
    return c.eval("""(() => { const k = document.querySelector(%s), f = k.querySelector('iframe').getBoundingClientRect(), b = k.getBoundingClientRect();
      return [Math.round(b.right - f.right), Math.round(b.bottom - f.bottom)]; })()""" % json.dumps(sel))

  def _covers_rails(self, g, key='card', label=''):
    r = g[key]
    left = (g['agents'] or g['list'])['x']
    self.assertIsNotNone(r, f'{label}: no {key}: {g}')
    self.assertAlmostEqual(r['x'], left, delta=1, msg=f'{label}: left {g}')
    self.assertAlmostEqual(r['r'], g['list']['r'], delta=1, msg=f'{label}: right {g}')
    self.assertAlmostEqual(r['y'], g['list']['y'], delta=1, msg=f'{label}: top {g}')
    self.assertAlmostEqual(r['b'], g['list']['b'], delta=1, msg=f'{label}: bottom {g}')
    self.assertLess(r['r'], g['view']['x'], f'{label}: reaches into the chat {g}')

  def _is_float(self, g, rect, label='', delta=1):
    self.assertFalse(g['snapped'], f'{label}: still snapped')
    self.assertIsNone(g['preview'], f'{label}: preview left behind')
    self.assertFalse(g['dragging'], f'{label}: drag state left behind')
    for a, b in (('x', 'x'), ('y', 'y'), ('w', 'w'), ('h', 'h')):
      self.assertAlmostEqual(g['card'][a], rect[b], delta=delta, msg=f'{label}: {a} of {g["card"]} vs {rect}')

  def _clean(self, c):
    self.assertEqual(c.eval('window.__errs'), [])

  # --- Rule 1 and 3: preview, dock, and a chat that still works ---
  def test_01_preview_dock_and_usable_chat(self):
    mid = self._widget('Side Panel')
    c = self._page({mid: FLOAT})
    sel = self._open(c, mid)
    self._is_float(self._geo(c, sel), FLOAT, 'start')

    # Near the edge but not at it: an ordinary drag.
    at = self._grab(c, sel)
    self._move(c, at, (120, 420))
    self.assertIsNone(self._geo(c, sel)['preview'], 'preview before the edge')
    # At the edge: the preview shows the exact place, the widget itself is not docked yet and lies above the preview.
    self._move(c, (120, 420), (6, 420))
    g = self._geo(c, sel)
    self._covers_rails(g, 'preview', 'preview')
    self.assertFalse(g['snapped'])
    self.assertAlmostEqual(g['card']['w'], FLOAT['w'], delta=1)
    look = c.eval("""(() => { const p = document.querySelector('.lw-snap'), s = getComputedStyle(p);
      const k = p.nextElementSibling; return { pe: s.pointerEvents, border: s.borderTopWidth, above: !!k && k.matches(%s) }; })()""" % json.dumps(sel))
    self.assertEqual(look, {'pe': 'none', 'border': '2px', 'above': True})
    # Away and back again before the release.
    self._move(c, (6, 420), (500, 420))
    self.assertIsNone(self._geo(c, sel)['preview'], 'preview stays after moving away')
    self._move(c, (500, 420), (6, 420))
    self.assertIsNotNone(self._geo(c, sel)['preview'])
    self._mouse(c, 'mouseReleased', 6, 420, 0)
    self._settle(c)
    g = self._geo(c, sel)
    self.assertTrue(g['snapped'])
    self.assertIsNone(g['preview'])
    self._covers_rails(g, 'card', 'dock')
    self.assertEqual(g['saved'], FLOAT, 'the floating place was overwritten')
    self.assertGreater(g['view']['w'], 440)

    # Every part of the chat pane still answers the pointer, and so does the handle between the list and the chat.
    v = g['view']
    blocked = c.eval("""((v) => { const bad = []; const pane = document.querySelector('#pane-chats .conv-view');
      for (let i = 0; i < 9; i++) for (let j = 0; j < 9; j++) {
        const x = v.x + 6 + (v.w - 12) * i / 8, y = v.y + 6 + (v.h - 12) * j / 8, n = document.elementFromPoint(x, y);
        if (!n || !(pane.contains(n))) bad.push([Math.round(x), Math.round(y), n && n.className]);
      } return bad; })(%s)""" % json.dumps(v))
    self.assertEqual(blocked, [], 'parts of the chat are covered')
    self.assertEqual(c.eval("""(() => { const r = document.getElementById('conv-resizer').getBoundingClientRect();
      return document.elementFromPoint(r.left + r.width / 2, r.top + 200).id; })()"""), 'conv-resizer')

    # Write and send with the mouse and the keyboard.
    pt = c.eval("""(() => { const r = document.querySelector('#composer textarea').getBoundingClientRect();
      return { x: r.left + r.width / 2, y: r.top + r.height / 2 }; })()""")
    self._mouse(c, 'mousePressed', pt['x'], pt['y'])
    self._mouse(c, 'mouseReleased', pt['x'], pt['y'], 0)
    self.assertTrue(c.eval('document.activeElement.matches("#composer textarea")'))
    c.send('Input.insertText', {'text': 'Sent beside a snapped widget'})
    pt = c.eval("""(() => { const b = document.querySelector('#composer button[type="submit"], #composer .send, #send');
      const r = b.getBoundingClientRect(); return { x: r.left + r.width / 2, y: r.top + r.height / 2 }; })()""")
    self._mouse(c, 'mousePressed', pt['x'], pt['y'])
    self._mouse(c, 'mouseReleased', pt['x'], pt['y'], 0)
    c.wait_for('[...document.querySelectorAll("#messages .msg")].some((m) => m.textContent.includes("Sent beside a snapped widget"))',
               timeout=8)
    self.assertTrue(self._geo(c, sel)['snapped'])

    # The thread scrolls.
    c.eval('(() => { const m = document.getElementById("messages"); m.firstElementChild.style.paddingTop = "2400px"; m.scrollTop = m.scrollHeight; return true; })()')
    self._settle(c)
    top = c.eval('document.getElementById("messages").scrollTop')
    c.send('Input.dispatchMouseEvent', {'type': 'mouseWheel', 'x': v['x'] + v['w'] - 20, 'y': v['y'] + 260, 'deltaX': 0, 'deltaY': -240})
    c.wait_for(f'document.getElementById("messages").scrollTop < {top - 40}', timeout=4)
    self.assertTrue(c.eval(f'document.querySelector({json.dumps(sel)} + " iframe").__same === true'), 'the frame was replaced')
    self._clean(c)

  def test_02_pushed_past_the_edge_by_a_wide_header(self):
    # Held at the right end of its header, the widget meets the edge long before the pointer does.
    mid = self._widget('Wide Widget')
    c = self._page({mid: {'x': 60, 'y': 200, 'w': 700, 'h': 300}})
    sel = self._open(c, mid)
    self._drag(c, sel, (480, 420), share=0.75, release=False)      # 105 px left: 45 px past the edge
    g = self._geo(c, sel)
    self.assertAlmostEqual(g['card']['x'], 8, delta=1)
    self.assertIsNone(g['preview'], 'an ordinary move to the edge must not snap')
    self._move(c, (480, 420), (440, 420))                          # 85 px past it
    self.assertIsNotNone(self._geo(c, sel)['preview'])
    self._mouse(c, 'mouseReleased', 440, 420, 0)
    self._settle(c)
    self._covers_rails(self._geo(c, sel))
    self._clean(c)

  # --- Rule 2: a drag that does not end with a release ---
  def _abort(self, c, sel, how):
    if how == 'escape':
      self._key(c, 'Escape', 'Escape', 27)
    elif how == 'blur':
      c.eval('window.dispatchEvent(new Event("blur")), true')
    elif how == 'button':                                           # the release happened where the page could not see it
      self._mouse(c, 'mouseMoved', 7, 421, 0)
    else:
      c.eval("""((sel, how) => { const h = document.querySelector(sel + ' .lw-head');
        h.dispatchEvent(new PointerEvent(how, { pointerId: window.__pid, buttons: 0, bubbles: true })); return true; })(%s, %s)"""
             % (json.dumps(sel), json.dumps(how)))
    c.wait_for('!document.body.classList.contains("is-lw-dragging")', timeout=3)
    self._settle(c)

  def test_03_every_abort_gives_the_old_place_back(self):
    mid = self._widget('Abort')
    c = self._page({mid: FLOAT})
    sel = self._open(c, mid)
    c.eval("""document.querySelector(%s + ' .lw-head').addEventListener('pointerdown', (e) => { window.__pid = e.pointerId; }, true), true""" % json.dumps(sel))
    aborts = ('escape', 'pointercancel', 'blur')
    for how in aborts:
      self._drag(c, sel, (6, 420), release=False)
      self.assertIsNotNone(self._geo(c, sel)['preview'], how)
      self._abort(c, sel, how)
      self._mouse(c, 'mouseReleased', 6, 420, 0)                   # a late release changes nothing
      self._settle(c)
      g = self._geo(c, sel)
      self._is_float(g, FLOAT, f'{how} with a preview')
      self.assertEqual(g['saved'], FLOAT, how)
    # The last move may still wait for its frame when the pointer is lost: it counts as a preview too.
    at = self._grab(c, sel)
    self._move(c, at, (300, 420))
    c.eval("""((sel) => { const o = { pointerId: window.__pid, buttons: 1, clientX: 5, clientY: 420, pointerType: 'mouse', bubbles: true };
      window.dispatchEvent(new PointerEvent('pointermove', o)); window.dispatchEvent(new PointerEvent('pointercancel', o)); return true; })(0)""")
    self._mouse(c, 'mouseReleased', 5, 420, 0)
    self._settle(c)
    self._is_float(self._geo(c, sel), FLOAT, 'pointercancel right after the edge')

    # Dragged away from the snap and aborted or lost: snapped again, wherever the pointer was.
    self._dock(c, sel)
    for how in ('escape', 'pointercancel', 'blur', 'lostpointercapture', 'button'):
      at = self._grab(c, sel, 0.5)
      self._move(c, at, (at[0] + 300, at[1] + 160))
      self.assertFalse(self._geo(c, sel)['snapped'], how)
      self._abort(c, sel, how)
      self._mouse(c, 'mouseReleased', at[0] + 300, at[1] + 160, 0)
      self._settle(c)
      g = self._geo(c, sel)
      self.assertTrue(g['snapped'], f'{how}: the snap was lost')
      self._covers_rails(g, 'card', how)
      self.assertEqual(g['saved'], FLOAT, how)
    self._clean(c)

  def test_04_a_drag_without_a_preview_still_keeps_its_place(self):
    mid = self._widget('Ordinary')
    c = self._page({mid: FLOAT})
    sel = self._open(c, mid)
    at = self._grab(c, sel)
    self._move(c, at, (at[0] + 90, at[1] + 70))
    c.eval('window.dispatchEvent(new Event("blur")), true')
    self._settle(c)
    self._mouse(c, 'mouseReleased', at[0] + 90, at[1] + 70, 0)
    want = {'x': FLOAT['x'] + 90, 'y': FLOAT['y'] + 70, 'w': FLOAT['w'], 'h': FLOAT['h']}
    g = self._geo(c, sel)
    self._is_float(g, want, 'Task #390')
    self.assertEqual(g['saved'], want)
    self._clean(c)

  # --- Rule 3: only where the rails are beside the chat ---
  def test_05_narrow_windows_and_other_pages(self):
    mid = self._widget('Narrow')
    rect = {'x': 420, 'y': 200, 'w': 360, 'h': 260}
    c = self._page({mid: rect}, width=1199)
    sel = self._open(c, mid)
    for width in (1199, 1000, 800):
      self._size(c, width, 900)
      self._settle(c, 6)
      self._drag(c, sel, (4, 420), release=False)
      self.assertIsNone(self._geo(c, sel)['preview'], f'preview at {width}px')
      self._mouse(c, 'mouseReleased', 4, 420, 0)
      self._settle(c)
      g = self._geo(c, sel)
      self.assertFalse(g['snapped'], f'snapped at {width}px')
      self.assertAlmostEqual(g['card']['x'], 8, delta=1)
      self.assertAlmostEqual(g['card']['w'], 360, delta=1)
    # Snapped in a wide window, then made narrow and wide again.
    self._size(c, 1440, 900)
    self._settle(c, 6)
    self._drag(c, sel, (700, 300))
    free = self._geo(c, sel)
    self._dock(c, sel)
    self._size(c, 1100, 900)
    self._settle(c, 6)
    g = self._geo(c, sel)
    self._is_float(g, free['card'], 'narrow window')
    self._size(c, 1440, 900)
    self._settle(c, 6)
    g = self._geo(c, sel)
    self.assertTrue(g['snapped'])
    self._covers_rails(g, 'card', 'wide again')
    # Another page has no chat seam: the widget floats at its own place there, and is snapped again back on Chats.
    c.eval('setTab("projects"), true')
    self._settle(c, 6)
    g = self._geo(c, sel)
    self._is_float(g, free['card'], 'projects page')
    self._drag(c, sel, (4, 420), release=False)
    self.assertIsNone(self._geo(c, sel)['preview'])
    self._abort(c, sel, 'escape')
    self._mouse(c, 'mouseReleased', 4, 420, 0)
    c.eval('setTab("chats"), true')
    self._settle(c, 6)
    self._covers_rails(self._geo(c, sel), 'card', 'back on chats')
    # Moved by hand on the other page, it stays a floating widget.
    c.eval('setTab("projects"), true')
    self._settle(c, 6)
    at = self._grab(c, sel)
    self._move(c, at, (at[0] + 60, at[1] + 40))
    self._mouse(c, 'mouseReleased', at[0] + 60, at[1] + 40, 0)
    c.eval('setTab("chats"), true')
    self._settle(c, 6)
    g = self._geo(c, sel)
    self.assertFalse(g['snapped'])
    self.assertAlmostEqual(g['card']['x'], free['card']['x'] + 60, delta=1)
    self._clean(c)

  # --- Rule 4: seam, tear-off, full view, close and reopen ---
  def test_06_follows_the_live_seam(self):
    mid = self._widget('Seam')
    c = self._page({mid: FLOAT}, width=1600)
    sel = self._open(c, mid)
    gap = self._frame_gap(c, sel)
    g0 = self._dock(c, sel)
    self.assertEqual(self._frame_gap(c, sel), gap)
    # The handle between the list and the chat, by hand, while the widget is snapped.
    pt = c.eval("""(() => { const r = document.getElementById('conv-resizer').getBoundingClientRect(); return { x: r.left + r.width / 2, y: r.top + 240 }; })()""")
    self._mouse(c, 'mouseMoved', pt['x'], pt['y'], 0)
    self._mouse(c, 'mousePressed', pt['x'], pt['y'])
    self._move(c, (pt['x'], pt['y']), (pt['x'] + 70, pt['y']))
    self._settle(c)
    g = self._geo(c, sel)
    self._covers_rails(g, 'card', 'while the seam moves')
    self.assertAlmostEqual(g['card']['w'] - g0['card']['w'], 70, delta=2)
    self._mouse(c, 'mouseReleased', pt['x'] + 70, pt['y'], 0)
    for label, js in (('wide sidebar', 'setSidebarWidth(480, false)'), ('narrow sidebar', 'setSidebarWidth(280, false)'),
                      ('no Agents rail', 'toggleSidebar()'), ('smallest list', 'setConvWidth(240, false)')):
      c.eval(js + ', true')
      self._settle(c, 6)
      g = self._geo(c, sel)
      self.assertTrue(g['snapped'], label)
      self._covers_rails(g, 'card', label)
      self.assertGreaterEqual(g['card']['w'], 239, label)
    self._shot(c, 'smallest')
    c.eval('toggleSidebar(), true')
    # A chat the Owner only reads has no composer whose size could tell: the seam itself is watched.
    c.eval('openConv(S.convs.find((x) => x.kind === "agent_agent").id), true')
    c.wait_for('S.conv?.kind === "agent_agent" && document.getElementById("composer").hidden', timeout=6)
    for label, js in (('read-only, wide list', 'setConvWidth(420, false)'), ('read-only, wide sidebar', 'setSidebarWidth(420, false)')):
      c.eval(js + ', true')
      self._settle(c, 6)
      self._covers_rails(self._geo(c, sel), 'card', label)
    self._size(c, 1500, 760)
    self._settle(c, 6)
    self._covers_rails(self._geo(c, sel), 'card', 'smaller window')
    self.assertEqual(self._geo(c, sel)['saved'], FLOAT)
    self.assertEqual(self._frame_gap(c, sel), gap, 'the frame does not fill the snapped card')
    self._clean(c)

  def test_07_tear_off_is_proportional_and_restores_the_size(self):
    mid = self._widget('Tear')
    c = self._page({mid: FLOAT})
    sel = self._open(c, mid)
    for share in (0.3, 0.5, 0.75):
      g0 = self._dock(c, sel)
      at = self._grab(c, sel, share)
      # A shaky click does not tear it off.
      self._mouse(c, 'mouseMoved', at[0] + 6, at[1] + 5)
      self._settle(c, 2)
      self.assertTrue(self._geo(c, sel)['snapped'], 'torn off by a few pixels')
      to = (at[0] + 420, at[1] + 150)
      self._move(c, at, to)
      g = self._geo(c, sel)
      self.assertFalse(g['snapped'])
      self.assertAlmostEqual(g['card']['w'], FLOAT['w'], delta=1)
      self.assertAlmostEqual(g['card']['h'], FLOAT['h'], delta=1)
      share0 = (at[0] - g0['card']['x']) / g0['card']['w']
      self.assertAlmostEqual((to[0] - g['card']['x']) / g['card']['w'], share0, delta=0.01, msg=f'grip share {share}')
      self.assertAlmostEqual(to[1] - g['card']['y'], at[1] - g0['card']['y'], delta=1.5)
      self._mouse(c, 'mouseReleased', *to, 0)
      self._settle(c)
      g2 = self._geo(c, sel)
      self._is_float(g2, g['card'], 'after the release')
      self.assertEqual(g2['saved'], {k: round(g['card'][k]) for k in ('x', 'y', 'w', 'h')})
    # Held near the end of the header and pulled up into the corner, it stays inside the window.
    self._dock(c, sel)
    at = self._drag(c, sel, (120, 4), share=0.7)
    g = self._geo(c, sel)
    self.assertGreaterEqual(g['card']['x'], 7)
    self.assertGreaterEqual(g['card']['y'], 7)
    self._clean(c)

  def test_08_double_click_keeps_the_floating_place(self):
    mid = self._widget('Cycle')
    c = self._page({mid: FLOAT})
    sel = self._open(c, mid)
    self._dock(c, sel)
    for _ in range(2):
      g = self._geo(c, sel)
      x, y = g['title']['x'] + 14, g['title']['y'] + g['title']['h'] / 2
      for n in (1, 2):
        self._mouse(c, 'mousePressed', x, y, 1, n)
        self._mouse(c, 'mouseReleased', x, y, 0, n)
      c.wait_for(f'!!document.querySelector({json.dumps(sel + ".is-expanded")})', timeout=4)
      self._settle(c)
      g = self._geo(c, sel)
      self.assertAlmostEqual(g['card']['w'], 1440, delta=1)
      x, y = g['title']['x'] + 14, g['title']['y'] + g['title']['h'] / 2
      for n in (1, 2):
        self._mouse(c, 'mousePressed', x, y, 1, n)
        self._mouse(c, 'mouseReleased', x, y, 0, n)
      c.wait_for(f'!!document.querySelector({json.dumps(sel + ".is-snapped")})', timeout=4)
      self._settle(c)
      g = self._geo(c, sel)
      self._covers_rails(g, 'card', 'back from full view')
      self.assertEqual(g['saved'], FLOAT)
    # Minimised and restored it is snapped too.
    c.eval(f'widgetsUI.minimizeRuntime({mid}), true')
    self._settle(c)
    c.eval(f'widgetsUI.restoreRuntime({mid}, {{ skipAnim: true }}), true')
    self._settle(c)
    self._covers_rails(self._geo(c, sel), 'card', 'restored')
    at = self._grab(c, sel, 0.5)
    self._move(c, at, (700, 500))
    self._mouse(c, 'mouseReleased', 700, 500, 0)
    self._settle(c)
    g = self._geo(c, sel)
    self.assertAlmostEqual(g['card']['w'], FLOAT['w'], delta=1)
    self.assertAlmostEqual(g['card']['h'], FLOAT['h'], delta=1)
    self.assertTrue(c.eval(f'document.querySelector({json.dumps(sel)} + " iframe").__same === true'), 'the frame was replaced')
    self._clean(c)

  def _focus_card(self, c, sel):
    g = self._geo(c, sel)
    x, y = g['title']['x'] + 10, g['title']['y'] + g['title']['h'] / 2
    self._mouse(c, 'mousePressed', x, y)
    self._mouse(c, 'mouseReleased', x, y, 0)
    c.wait_for(f'!!document.querySelector({json.dumps(sel + ".is-focused")})', timeout=4)

  def test_09_backquote_closes_and_reopens_snapped(self):
    a, b = self._widget('First'), self._widget('Second')
    other = {'x': 800, 'y': 420, 'w': 380, 'h': 260}
    c = self._page({a: FLOAT, b: other})
    sa = self._open(c, a)
    self._dock(c, sa)
    self._focus_card(c, sa)
    self._key(c, '`', 'Backquote', 192, '`')
    c.wait_for(f'!document.querySelector({json.dumps(sa)})', timeout=4)
    self._key(c, '`', 'Backquote', 192, '`')
    c.wait_for(f'!!document.querySelector({json.dumps(sa + ".is-snapped iframe")})', timeout=8)
    time.sleep(0.3)
    g = self._geo(c, sa)
    self._covers_rails(g, 'card', 'reopened')
    self.assertEqual(g['saved'], FLOAT)
    # The place was taken meanwhile: it comes back as a floating widget and the other one keeps the slot.
    self._focus_card(c, sa)
    self._key(c, '`', 'Backquote', 192, '`')
    c.wait_for(f'!document.querySelector({json.dumps(sa)})', timeout=4)
    sb = self._open(c, b)
    self._dock(c, sb)
    c.eval('document.querySelector("#composer textarea").focus(), document.activeElement.blur(), true')
    pt = c.eval("""(() => { const r = document.getElementById('messages').getBoundingClientRect(); return { x: r.right - 30, y: r.top + 40 }; })()""")
    self._mouse(c, 'mousePressed', pt['x'], pt['y'])
    self._mouse(c, 'mouseReleased', pt['x'], pt['y'], 0)
    self._key(c, '`', 'Backquote', 192, '`')
    c.wait_for(f'!!document.querySelector({json.dumps(sa + ".is-floating iframe")})', timeout=8)
    time.sleep(0.3)
    self._is_float(self._geo(c, sa), FLOAT, 'slot taken')
    self.assertTrue(self._geo(c, sb)['snapped'])
    # Closed with the button and opened again, it is a new floating window.
    c.eval(f'widgetsUI.closeRuntime({b}), true')
    self._settle(c)
    sb = self._open(c, b)
    self._is_float(self._geo(c, sb), other, 'opened again')
    self._clean(c)

  # --- Rule 5: one slot ---
  def test_10_second_widget_takes_the_slot(self):
    a, b = self._widget('First'), self._widget('Second')
    other = {'x': 800, 'y': 420, 'w': 380, 'h': 260}
    c = self._page({a: FLOAT, b: other})
    sa = self._open(c, a)
    self._dock(c, sa)
    sb = self._open(c, b)
    self._drag(c, sb, (6, 500), release=False)
    self.assertTrue(self._geo(c, sa)['snapped'], 'the first one moved before the release')
    above = c.eval("""((a) => { const p = document.querySelector('.lw-snap'), k = document.querySelector(a);
      return Number(getComputedStyle(p).zIndex) > Number(getComputedStyle(k).zIndex); })(%s)""" % json.dumps(sa))
    self.assertTrue(above, 'the preview is hidden under the snapped widget')
    self._shot(c, 'swap-preview')
    self._mouse(c, 'mouseReleased', 6, 500, 0)
    self._settle(c)
    self._is_float(self._geo(c, sa), FLOAT, 'sent back')
    g = self._geo(c, sb)
    self._covers_rails(g, 'card', 'second')
    self.assertEqual(g['saved'], other)
    self.assertEqual(c.eval('document.querySelectorAll(".lw-card.is-snapped").length'), 1)
    # A minimised owner gives the slot up as well.
    c.eval(f'widgetsUI.minimizeRuntime({b}), true')
    self._settle(c)
    self._dock(c, sa)
    c.eval(f'widgetsUI.restoreRuntime({b}, {{ skipAnim: true }}), true')
    self._settle(c)
    self._is_float(self._geo(c, sb), other, 'restored after the swap')
    self.assertTrue(self._geo(c, sa)['snapped'])
    # Aborting the swap leaves both where they were.
    self._drag(c, sb, (6, 500), release=False)
    self._key(c, 'Escape', 'Escape', 27)
    self._mouse(c, 'mouseReleased', 6, 500, 0)
    self._settle(c)
    self._is_float(self._geo(c, sb), other, 'aborted swap')
    self.assertTrue(self._geo(c, sa)['snapped'])
    self._clean(c)

  def test_14_full_view_of_another_widget_and_phone_width(self):
    a, b = self._widget('First'), self._widget('Second')
    c = self._page({a: FLOAT, b: {'x': 800, 'y': 420, 'w': 380, 'h': 260}})
    sa = self._open(c, a)
    self._dock(c, sa)
    # Under a widget in full view there are no rails to see, so a widget above it does not snap.
    sb = self._open(c, b)
    g = self._geo(c, sa)
    x, y = g['title']['x'] + 14, g['title']['y'] + g['title']['h'] / 2
    for n in (1, 2):
      self._mouse(c, 'mousePressed', x, y, 1, n)
      self._mouse(c, 'mouseReleased', x, y, 0, n)
    c.wait_for(f'!!document.querySelector({json.dumps(sa + ".is-expanded")})', timeout=4)
    self._settle(c)
    c.eval(f'widgetsUI.openRuntime({b}, {{ convId: {self.conv}, focus: true }}), true')
    self._settle(c)
    self._drag(c, sb, (6, 500), release=False)
    self.assertIsNone(self._geo(c, sb)['preview'], 'preview over a full view')
    self._mouse(c, 'mouseReleased', 6, 500, 0)
    self._settle(c)
    self.assertFalse(self._geo(c, sb)['snapped'])
    c.eval(f'widgetsUI.closeRuntime({b}), true')
    # Down to a phone's width and back: snapped again, with nothing left over on the way.
    self._size(c, 500, 900)
    self._settle(c, 8)
    self.assertEqual(c.eval('document.querySelectorAll(".is-snapped.is-floating, .lw-snap").length'), 0)
    self._size(c, 1440, 900)
    self._settle(c, 8)
    if self._geo(c, sa)['expanded']:
      self._key(c, 'Escape', 'Escape', 27)
      self._settle(c)
      if self._geo(c, sa)['expanded']:
        self._key(c, 'Escape', 'Escape', 27)
        self._settle(c)
    g = self._geo(c, sa)
    self.assertTrue(g['snapped'], g)
    self._covers_rails(g, 'card', 'after a phone width')
    self.assertEqual(g['saved'], FLOAT)
    self._clean(c)

  # --- Light and Dark, zoom, and a widget in the top layer ---
  def test_11_light_and_dark(self):
    mid = self._widget('Theme')
    fills = {}
    for theme in ('light', 'dark'):
      c = self._page({mid: FLOAT}, theme=theme)
      sel = self._open(c, mid)
      self._drag(c, sel, (6, 420), release=False)
      time.sleep(0.25)
      look = c.eval("""(() => { const s = getComputedStyle(document.querySelector('.lw-snap'));
        return { fill: s.backgroundColor, edge: s.borderTopColor, op: s.opacity }; })()""")
      self.assertEqual(look['op'], '1')
      self.assertNotEqual(look['fill'], look['edge'])
      fills[theme] = look['fill']
      self._shot(c, f'preview-{theme}')
      self._mouse(c, 'mouseReleased', 6, 420, 0)
      self._settle(c)
      self._covers_rails(self._geo(c, sel), 'card', theme)
      grip = c.eval(f'getComputedStyle(document.querySelector({json.dumps(sel)} + " .lw-grip")).display')
      self.assertEqual(grip, 'none')
      self._shot(c, f'docked-{theme}')
      self._clean(c)
    self.assertNotEqual(fills['light'], fills['dark'])

  def test_12_zoomed_board(self):
    mid = self._widget('Zoom')
    c = self._page({mid: {'x': 300, 'y': 200, 'w': 340, 'h': 240}})
    sel = self._open(c, mid)
    c.send('Input.dispatchKeyEvent', {'type': 'rawKeyDown', 'key': 'Alt', 'code': 'AltLeft', 'windowsVirtualKeyCode': 18, 'modifiers': 1})
    for _ in range(3):
      c.send('Input.dispatchMouseEvent', {'type': 'mouseWheel', 'x': 1, 'y': 300, 'deltaX': 0, 'deltaY': -110, 'modifiers': 1})
      time.sleep(0.03)
    c.wait_for('viewportScale() >= 1.3', timeout=6)
    c.send('Input.dispatchKeyEvent', {'type': 'keyUp', 'key': 'Alt', 'code': 'AltLeft', 'windowsVirtualKeyCode': 18})
    self._settle(c)
    self._drag(c, sel, (3, 420), release=False)
    g = self._geo(c, sel)
    for k in ('x', 'y', 'r', 'b'):
      self.assertAlmostEqual(g['preview'][k], (g['agents'] if k == 'x' else g['list'])[k], delta=2.5, msg=f'{k}: {g}')
    self._mouse(c, 'mouseReleased', 3, 420, 0)
    self._settle(c)
    g = self._geo(c, sel)
    self.assertTrue(g['snapped'])
    for k in ('x', 'y', 'r', 'b'):
      self.assertAlmostEqual(g['card'][k], (g['agents'] if k == 'x' else g['list'])[k], delta=2.5, msg=f'{k}: {g}')
    self._clean(c)

  def test_13_a_widget_that_floats_in_the_top_layer(self):
    mid = self._widget('Joined')
    msg = self.home.owner.call('GET', f'/api/v1/conversations/{self.conv}/messages')
    msg = [m for m in msg['messages'] if m['id'] == mid][0]
    c = self._page({f'ext:test:{mid}': FLOAT})
    c.eval("""((m) => { const box = document.createElement('div'), slot = document.createElement('div'); box.id = 't479-slot'; box.append(slot);
      document.getElementById('messages').append(box); widgetsUI.mount(slot, m, { scope: 'ext:test', convId: %d }); return true; })(%s)"""
           % (self.conv, json.dumps(msg)))
    c.wait_for('!!document.querySelector("#t479-slot .lw-tool.float")', timeout=8)
    c.eval('document.querySelector("#t479-slot .lw-tool.float").click(), true')
    sel = f'.lw-card.is-floating:not(.is-staged)[data-widget-mid="{mid}"]'
    c.wait_for(f'!!document.querySelector({json.dumps(sel + " iframe")})', timeout=8)
    self._settle(c)
    self._drag(c, sel, (6, 420), release=False)
    self._covers_rails(self._geo(c, sel), 'preview', 'top layer')
    self._mouse(c, 'mouseReleased', 6, 420, 0)
    self._settle(c)
    self._covers_rails(self._geo(c, sel), 'card', 'top layer')
    # Full view and back, then inline again: the slot is free.
    any_sel = f'.lw-card[data-widget-mid="{mid}"].'
    c.eval(f'document.querySelector({json.dumps(sel)} + " .lw-tool[aria-label=\\"Open full view\\"]").click(), true')
    c.wait_for(f'!!document.querySelector({json.dumps(any_sel + "is-expanded")})', timeout=4)
    self._settle(c)
    for _ in range(2):                                             # out of the frame, then out of full view
      self._key(c, 'Escape', 'Escape', 27)
      self._settle(c)
    c.wait_for(f'!!document.querySelector({json.dumps(any_sel + "is-snapped")})', timeout=4)
    self._settle(c)
    self._covers_rails(self._geo(c, sel), 'card', 'top layer, back from full view')
    c.eval('setTab("projects"), setTab("chats"), true')
    self._settle(c)
    self.assertEqual(c.eval('document.querySelectorAll(".lw-card.is-snapped, .lw-snap").length'), 0)
    self._clean(c)

  # --- Task #513: fast-release snap reliability ---
  def _undock_to_float(self, c, sel):
    """Tear a snapped widget back out to a clean floating place."""
    at = self._grab(c, sel, 0.5)
    self._move(c, at, (760, 215))
    self._mouse(c, 'mouseReleased', 760, 215, 0)
    self._settle(c)
    self.assertFalse(self._geo(c, sel)['snapped'])

  def test_15_fast_release_rebound_and_off_edge_snap(self):
    mid = self._widget('Fast Snap')
    c = self._page({mid: FLOAT})
    sel = self._open(c, mid)
    c.eval("""document.querySelector(%s + ' .lw-head').addEventListener('pointerdown', (e) => { window.__pid = e.pointerId; }, true), true""" % json.dumps(sel))

    # (a1) Fast fling + immediate release (< 16 ms, zero settle before mouseReleased): reliably docks.
    self._grab(c, sel)
    self._mouse(c, 'mouseMoved', 6, 420)
    self._mouse(c, 'mouseReleased', 6, 420, 0)
    self._settle(c)
    g = self._geo(c, sel)
    self.assertTrue(g['snapped'], f'fast fling did not dock: {g}')
    self._covers_rails(g, 'card', 'fast fling')
    self.assertEqual(g['saved'], FLOAT)

    # (a2) Ultra-fast flick (< 16 ms, before rAF paints) with slight rightward lift rebound: still docks.
    self._undock_to_float(c, sel)
    saved_before = self._geo(c, sel)['saved']
    self._grab(c, sel)
    self._mouse(c, 'mouseMoved', 6, 420)
    self._mouse(c, 'mouseReleased', 52, 420, 0)
    self._settle(c)
    g = self._geo(c, sel)
    self.assertTrue(g['snapped'], f'fast flick + rebound did not dock: {g}')
    self._covers_rails(g, 'card', 'fast flick + rebound')
    self.assertEqual(g['saved'], saved_before)

    # (b) Settled preview followed by finger-lift rightward micro-rebound (42 px inside hold & 84 px within 140 ms latch).
    for release_x, label in ((48, '42px hold rebound'), (90, '84px latch rebound')):
      self._undock_to_float(c, sel)
      self._drag(c, sel, (6, 420), release=False)
      self.assertIsNotNone(self._geo(c, sel)['preview'], label)
      self._mouse(c, 'mouseReleased', release_x, 420, 0)
      self._settle(c)
      g = self._geo(c, sel)
      self.assertTrue(g['snapped'], f'{label} failed to dock: {g}')
      self._covers_rails(g, 'card', label)

    # (c1) Intentional fast drag away ((6, 420) -> (240, 420)) clears preview and does NOT dock.
    self._undock_to_float(c, sel)
    self._drag(c, sel, (6, 420), release=False)
    self.assertIsNotNone(self._geo(c, sel)['preview'])
    self._mouse(c, 'mouseMoved', 240, 420)
    self._mouse(c, 'mouseReleased', 240, 420, 0)
    self._settle(c)
    g = self._geo(c, sel)
    self.assertFalse(g['snapped'], f'intentional drag away falsely docked: {g}')
    self.assertIsNone(g['preview'])

    # (c2) Dragging past hold zone to (110, 420) and pausing > 140 ms expires latch and does NOT dock.
    self._drag(c, sel, (6, 420), release=False)
    self.assertIsNotNone(self._geo(c, sel)['preview'])
    self._move(c, (6, 420), (110, 420))
    self.assertIsNone(self._geo(c, sel)['preview'], 'preview should clear past hold zone')
    time.sleep(0.18)
    self._mouse(c, 'mouseReleased', 110, 420, 0)
    self._settle(c)
    self.assertFalse(self._geo(c, sel)['snapped'], 'expired latch falsely docked')

    # (d) Fast off-window button release (lostpointercapture buttons===0 & re-entry pointermove buttons===0) commits dock.
    for how in ('lostpointercapture', 'button'):
      self._drag(c, sel, (6, 420), release=False)
      self.assertIsNotNone(self._geo(c, sel)['preview'], how)
      self._abort(c, sel, how)
      self._mouse(c, 'mouseReleased', 6, 420, 0)
      self._settle(c)
      g = self._geo(c, sel)
      self.assertTrue(g['snapped'], f'{how} with visible preview failed to dock: {g}')
      self._covers_rails(g, 'card', how)
      self._undock_to_float(c, sel)

    # Also verify pre-rAF pointermove at left edge + lostpointercapture(buttons=0) commits dock.
    at = self._grab(c, sel)
    self._move(c, at, (300, 420))
    c.eval("""((sel) => {
      const h = document.querySelector(sel + ' .lw-head');
      window.dispatchEvent(new PointerEvent('pointermove', { pointerId: window.__pid, buttons: 1, clientX: 5, clientY: 420, pointerType: 'mouse', bubbles: true }));
      h.dispatchEvent(new PointerEvent('lostpointercapture', { pointerId: window.__pid, buttons: 0, bubbles: true }));
      return true;
    })(%s)""" % json.dumps(sel))
    c.wait_for('!document.body.classList.contains("is-lw-dragging")', timeout=3)
    self._settle(c)
    g = self._geo(c, sel)
    self.assertTrue(g['snapped'], f'pre-rAF lostpointercapture(buttons=0) failed to dock: {g}')
    self._covers_rails(g, 'card', 'pre-rAF lostpointercapture')
    self._clean(c)


if __name__ == '__main__':
  unittest.main()
