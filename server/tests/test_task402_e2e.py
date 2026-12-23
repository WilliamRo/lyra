"""Task #402 end-to-end tests in real headless Chrome (synthetic fixtures only).

Covers all four frozen contract deliverables:
1. Keyboard shortcut isolation (floating & edge-to-edge full-screen cards), viewport-zoom
   harmony (Space guard inside cards, Alt+gameKey disarm on cold/lazy/bridge), Option B
   2-step Escape inside floating iframes, and canvas/game lw:focus + pointerdown focus.
2. Header dblclick maximize/restore (desktop floating & inline, ignoring controls and
   narrow phones) and 4px drag deadzone (zero micro-drags, zero spurious localStorage writes,
   exact 1:1 tracking past 4px, and iframe focus preservation across drags).
3. True edge-to-edge full-screen maximize (inset: 0, width/height: auto, border: 0,
   border-radius: 0, zero horizontal overflow, stacking above Atrium & closing Atrium popovers,
   and html[data-kb="1"] height override).
4. Custom inline SVG robot icon inside .lw-bot (12x12, flex: none, viewBox 0 0 16 16) and
   ico('bot', 16), dropping redundant literal "(bot)" text while preserving full aria-label /
   data-tip, active/offline/expired Light & Dark tokens, unfocused dim, and 300px header fit.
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

import test_board_e2e as board  # noqa: E402
import test_task351_e2e as t351  # noqa: E402
import test_task356_e2e as t356  # noqa: E402
import test_task366_e2e as t366  # noqa: E402
from qa_board import Http  # noqa: E402

CANVAS_GAME = """<!doctype html><html><head><title>CanvasGame402</title></head>
<body style="margin:0;overflow:hidden">
<canvas id="c" width="320" height="180" style="display:block;width:100%;height:140px;background:#1e293b"></canvas>
<script>
  window.__keys = [];
  window.__swallowEsc = false;
  window.addEventListener('keydown', (e) => {
    window.__keys.push({ k: e.key, code: e.code, alt: e.altKey, ctrl: e.ctrlKey, meta: e.metaKey });
    if (e.key === 'Escape' && window.__swallowEsc) e.preventDefault();
  });
</script></body></html>"""

PROBE_402 = """<!doctype html><html><head><title>Probe402</title></head>
<body style="margin:0">
<div id="root" style="height:var(--lw-full-h,auto);min-height:120px;padding:8px">
  <button id="act" type="button" style="width:120px;height:36px">Action</button>
</div>
<script>
  window.__keys = [];
  window.addEventListener('keydown', (e) => window.__keys.push(e.key));
  window.addEventListener('load', () => LyraWidget.resize(140));
</script></body></html>"""

TWO_CTRL_402 = """<!doctype html><html><head><title>TwoCtrl402</title></head>
<body style="margin:0">
<div id="root" style="height:var(--lw-full-h,auto);min-height:120px;padding:8px;display:flex;flex-direction:column;gap:8px;align-items:flex-start">
  <button id="b1" type="button" style="width:120px;height:36px">First</button>
  <input id="in2" type="text" value="abcdef" aria-label="Second" style="width:180px;height:32px">
</div>
<script>
  window.addEventListener('load', () => LyraWidget.resize(140));
</script></body></html>"""

SVG_TAB_402 = """<!doctype html><html><head><title>SvgTab402</title></head>
<body style="margin:0">
<div id="root" style="height:var(--lw-full-h,auto);min-height:120px;padding:8px;display:flex;flex-direction:column;gap:8px;align-items:flex-start">
  <button id="b1" type="button" style="width:120px;height:36px">First</button>
  <svg id="sv1" tabindex="0" width="40" height="40" role="button" aria-label="SvgFocus"><rect width="40" height="40" fill="#3b82f6"/></svg>
  <svg id="sv_neg" tabindex="-1" width="20" height="20"><rect width="20" height="20" fill="#94a3b8"/></svg>
</div>
<script>
  window.__frameErrs = [];
  window.addEventListener('error', (e) => window.__frameErrs.push(String((e && e.message) || e)));
  window.addEventListener('unhandledrejection', (e) => window.__frameErrs.push(String((e && e.reason) || e)));
  window.addEventListener('load', () => LyraWidget.resize(140));
</script></body></html>"""

EDITABLE_402 = """<!doctype html><html><head><title>Editable402</title></head>
<body style="margin:0">
<div id="root" style="height:var(--lw-full-h,auto);min-height:120px;padding:8px;display:flex;flex-direction:column;gap:8px;align-items:flex-start">
  <button id="b1" type="button" style="width:120px;height:36px">Save</button>
  <div id="ed1" contenteditable="true" style="min-width:180px;min-height:28px;border:1px solid #888;padding:4px">Outer <span id="nested_ed" contenteditable="true">Nested</span></div>
  <div id="ed_neg" contenteditable="true" tabindex="-1" style="min-width:120px;min-height:24px">SkipNeg</div>
  <div id="ed_inert" contenteditable="true" inert style="min-width:120px;min-height:24px">SkipInert</div>
  <div id="ed_hid" contenteditable="true" hidden>SkipHid</div>
</div>
<script>
  window.__frameErrs = [];
  window.addEventListener('error', (e) => window.__frameErrs.push(String((e && e.message) || e)));
  window.addEventListener('unhandledrejection', (e) => window.__frameErrs.push(String((e && e.reason) || e)));
  window.addEventListener('load', () => LyraWidget.resize(140));
</script></body></html>"""


def _dispatch_key(c, key, code=None, vk=0, modifiers=0, text=None):
  msg = {'type': 'keyDown', 'key': key, 'code': code or key, 'modifiers': modifiers}
  if vk:
    msg['windowsVirtualKeyCode'] = vk
    msg['nativeVirtualKeyCode'] = vk
  if text is not None:
    msg['text'] = text
  c.send('Input.dispatchKeyEvent', msg)
  up = {'type': 'keyUp', 'key': key, 'code': code or key, 'modifiers': modifiers}
  if vk:
    up['windowsVirtualKeyCode'] = vk
    up['nativeVirtualKeyCode'] = vk
  c.send('Input.dispatchKeyEvent', up)


def _dblclick(c, x, y, button='left'):
  for n in (1, 2):
    c.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': x, 'y': y})
    c.send('Input.dispatchMouseEvent', {'type': 'mousePressed', 'x': x, 'y': y, 'button': button, 'clickCount': n})
    c.send('Input.dispatchMouseEvent', {'type': 'mouseReleased', 'x': x, 'y': y, 'button': button, 'clickCount': n})
    time.sleep(0.03)
  time.sleep(0.12)


def _drag_step(c, x, y, dx, dy, steps=5):
  c.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': x, 'y': y})
  c.send('Input.dispatchMouseEvent', {'type': 'mousePressed', 'x': x, 'y': y, 'button': 'left', 'clickCount': 1})
  for i in range(1, steps + 1):
    c.send('Input.dispatchMouseEvent', {
      'type': 'mouseMoved', 'x': x + dx * i / steps, 'y': y + dy * i / steps, 'button': 'left', 'buttons': 1})
    time.sleep(0.025)
  c.send('Input.dispatchMouseEvent', {'type': 'mouseReleased', 'x': x + dx, 'y': y + dy, 'button': 'left', 'clickCount': 1})
  time.sleep(0.12)


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task402E2E(unittest.TestCase):
  click = board.WiredBoardTests.board_click
  key = staticmethod(board.WiredBoardTests.board_key)
  setUp = t351.Task351E2E.setUp
  page = t351.Task351E2E.page
  open_conv = t351.Task351E2E.open_conv
  send_widget = t351.Task351E2E.send_widget
  card = t351.Task351E2E.card
  ready = t351.Task351E2E.ready
  click_frame = t351.Task351E2E.click_frame
  frame_eval = t351.Task351E2E.frame_eval
  clean = t351.Task351E2E.clean
  show = t356.Task356E2E.show
  watch_loads = t356.Task356E2E.watch_loads
  same_frame = t356.Task356E2E.same_frame
  rect = t356.Task356E2E.rect
  controller = t366.Task366E2E.controller
  gid = t366.Task366E2E.gid

  def _page_opts(self, width=1440, height=900, theme='light', coarse=False, no_move_before=False):
    c = t351.Chrome().open_page(width, height, mobile=width < 640)
    self.addCleanup(c.close)
    feats = [{'name': 'prefers-color-scheme', 'value': theme}]
    if coarse:
      c.send('Emulation.setTouchEmulationEnabled', {'enabled': True, 'maxTouchPoints': 5})
      feats.extend([{'name': 'hover', 'value': 'none'}, {'name': 'pointer', 'value': 'coarse'}])
    else:
      feats.extend([{'name': 'hover', 'value': 'hover'}, {'name': 'pointer', 'value': 'fine'}])
    c.send('Emulation.setEmulatedMedia', {'features': feats})
    if no_move_before:
      c.send('Page.addScriptToEvaluateOnNewDocument', {'source': 'window.__LYRA_FORCE_NO_MOVE_BEFORE = true;'})
    board.qa_shots._start(c, self.proxy.base)
    return c

  def _game_widget(self, title='Canvas Game', html=CANVAS_GAME):
    return self.send_widget('dario', html, 'live', title=title, summary='Game ready', height_hint=160,
                            public={'n': 0}, private_states={str(self.owner_id): {'code': 1}})

  def _issue_bot(self, mid, label='RainthunderBot'):
    agent = self.home.agents['dario']
    got = agent.call('POST', f'/api/v1/messages/{mid}/widget/bot', {
      'label': label,
      'scopes': ['read_state', 'write_public', 'write_private', 'checkpoint', 'consume_actions', 'widget_chat',
                 'wake_agents', 'escalate_actions'],
      'delivery_mode': 'bot_strict',
    })
    return got, Http(self.home.base, token=got['token']), None, agent

  def _ensure_no_host_popups(self, c):
    return c.eval("""(() => {
      const qs = document.getElementById('qs-dialog');
      const unread = document.getElementById('unread-menu');
      const help = document.querySelector('dialog.help-dialog[open], #shortcuts-dialog[open]');
      return {
        qsOpen: !!(qs && qs.open),
        unreadOpen: !!(unread && !unread.hidden && unread.getClientRects().length),
        helpOpen: !!help,
        composeFocused: document.activeElement?.id === 'compose-body',
        panReady: document.body.classList.contains('is-viewport-pan-ready'),
        zoomArmed: document.documentElement.classList.contains('lw-zoom-armed'),
      };
    })()""")

  def test_01_keyboard_isolation_float_and_fullscreen_plus_canvas_focus(self):
    w = self._game_widget()
    mid = w['id']
    k = json.dumps(self.card(mid))
    c = self.page()
    self.open_conv(c)
    self.ready(c, mid)

    # Float card and focus card chrome (W.box).
    self.click(c, self.card(mid) + ' .lw-tool[aria-label="Float widget"]')
    c.wait_for(f"document.querySelector({k}).classList.contains('is-floating')", timeout=4)
    c.eval(f"document.querySelector({k} + ' .lw-frame-box').focus(), true")
    for ch, code, vk in (('w', 'KeyW', 87), ('a', 'KeyA', 65), ('d', 'KeyD', 68),
                         ('j', 'KeyJ', 74), ('k', 'KeyK', 75), ('m', 'KeyM', 77),
                         ('i', 'KeyI', 73), ('/', 'Slash', 191), ('?', 'Slash', 191)):
      _dispatch_key(c, ch, code, vk, modifiers=(8 if ch == '?' else 0), text=ch)
    _dispatch_key(c, 'k', 'KeyK', 75, modifiers=2)  # Ctrl+K
    _dispatch_key(c, 'Tab', 'Tab', 9)
    st = self._ensure_no_host_popups(c)
    self.assertEqual((st['qsOpen'], st['unreadOpen'], st['helpOpen'], st['composeFocused']), (False, False, False, False), st)

    # Enter canvas-only game via Enter on W.box -> document.body gets tabIndex=-1 and receives keys!
    c.eval(f"document.querySelector({k} + ' .lw-frame-box').focus(), true")
    _dispatch_key(c, 'Enter', 'Enter', 13)
    c.wait_for("document.activeElement.tagName === 'IFRAME'", timeout=4)
    self.assertGreaterEqual(self.frame_eval(c, 'CanvasGame402', 'document.body.tabIndex'), -1)
    self.assertEqual(self.frame_eval(c, 'CanvasGame402', 'document.activeElement === document.body'), True)
    _dispatch_key(c, 'w', 'KeyW', 87, text='w')
    _dispatch_key(c, ' ', 'Space', 32, text=' ')
    deadline = time.time() + 4
    while time.time() < deadline:
      ks = self.frame_eval(c, 'CanvasGame402', 'window.__keys.map(x => x.k)')
      if 'w' in ks and ' ' in ks:
        break
      time.sleep(0.1)
    self.assertIn('w', ks)
    self.assertIn(' ', ks)

    # Alt+q inside iframe disarms html.lw-zoom-armed immediately (never stuck pointer-events: none; Alt+w now closes the focused widget in Task #426).
    c.send('Input.dispatchKeyEvent', {'type': 'keyDown', 'key': 'Alt', 'code': 'AltLeft', 'windowsVirtualKeyCode': 18, 'modifiers': 1})
    c.wait_for("document.documentElement.classList.contains('lw-zoom-armed')", timeout=3)
    _dispatch_key(c, 'q', 'KeyQ', 81, modifiers=1, text='q')
    c.wait_for("!document.documentElement.classList.contains('lw-zoom-armed')", timeout=3)
    c.send('Input.dispatchKeyEvent', {'type': 'keyUp', 'key': 'Alt', 'code': 'AltLeft', 'windowsVirtualKeyCode': 18})

    # Alt+wheel still zooms smoothly and Alt+0 resets; Task #440: Space on zoomed floating chrome (not a button) arms
    # the board's pan and lets go on keyup.
    fx, fy = c.eval(f"(() => {{ const r = document.querySelector({k} + ' iframe').getBoundingClientRect(); return [r.left + 80, r.top + 60]; }})()")
    c.send('Input.dispatchKeyEvent', {'type': 'keyDown', 'key': 'Alt', 'code': 'AltLeft', 'windowsVirtualKeyCode': 18, 'modifiers': 1})
    c.send('Input.dispatchMouseEvent', {'type': 'mouseWheel', 'x': fx, 'y': fy, 'deltaX': 0, 'deltaY': -240, 'modifiers': 1})
    c.wait_for("window.LyraViewportZoom && viewportScale() > 1.2", timeout=5)
    c.send('Input.dispatchKeyEvent', {'type': 'keyUp', 'key': 'Alt', 'code': 'AltLeft', 'windowsVirtualKeyCode': 18})
    c.eval(f"document.querySelector({k} + ' .lw-frame-box').focus(), true")
    c.send('Input.dispatchKeyEvent', {'type': 'keyDown', 'key': ' ', 'code': 'Space', 'windowsVirtualKeyCode': 32, 'text': ' '})
    c.wait_for("document.body.classList.contains('is-viewport-pan-ready')", timeout=3)
    c.send('Input.dispatchKeyEvent', {'type': 'keyUp', 'key': ' ', 'code': 'Space', 'windowsVirtualKeyCode': 32})
    c.wait_for("!document.body.classList.contains('is-viewport-pan-ready')", timeout=3)
    self.assertTrue(c.eval(f"document.querySelector({k}).matches('.is-floating:not(.is-expanded)')"))
    _dispatch_key(c, '0', 'Digit0', 48, modifiers=1)
    c.wait_for("viewportScale() === 1", timeout=4)

    # Host Alt+q disarm check too (lazy viewport-zoom.js path; Alt+w now closes the focused widget in Task #426).
    c.eval("document.body.focus(), true")
    c.send('Input.dispatchKeyEvent', {'type': 'keyDown', 'key': 'Alt', 'code': 'AltLeft', 'windowsVirtualKeyCode': 18, 'modifiers': 1})
    c.wait_for("document.documentElement.classList.contains('lw-zoom-armed')", timeout=3)
    _dispatch_key(c, 'q', 'KeyQ', 81, modifiers=1, text='q')
    c.wait_for("!document.documentElement.classList.contains('lw-zoom-armed')", timeout=3)
    c.send('Input.dispatchKeyEvent', {'type': 'keyUp', 'key': 'Alt', 'code': 'AltLeft', 'windowsVirtualKeyCode': 18})

    # Host shortcuts work normally when focus is outside the floating card (composer).
    c.eval("document.getElementById('compose-body').focus(), true")
    c.wait_for("document.activeElement?.id === 'compose-body'", timeout=3)
    _dispatch_key(c, 'k', 'KeyK', 75, modifiers=2)
    c.wait_for("!!document.getElementById('qs-dialog')?.open", timeout=6)
    self.key(c, 'Escape', 27)
    c.wait_for("!document.getElementById('qs-dialog')?.open", timeout=3)

    # Canvas pointerdown anchors keyboard focus inside the iframe.
    self.click_frame(c, mid, 80, 60)
    c.wait_for("document.activeElement.tagName === 'IFRAME'", timeout=4)

    # Option B Escape #1: when game calls preventDefault(), game keeps Escape and stays focused & floating.
    self.frame_eval(c, 'CanvasGame402', 'window.__swallowEsc = true; window.__keys = []; true')
    self.key(c, 'Escape', 27)
    time.sleep(0.15)
    self.assertEqual(self.frame_eval(c, 'CanvasGame402', 'window.__keys.map(x => x.k)'), ['Escape'])
    self.assertTrue(c.eval(f"document.querySelector({k}).classList.contains('is-floating') && document.activeElement.tagName === 'IFRAME'"))

    # Option B Escape #2: unhandled Escape moves focus out to W.box (card still floating); 2nd Escape docks.
    self.frame_eval(c, 'CanvasGame402', 'window.__swallowEsc = false; true')
    self.key(c, 'Escape', 27)
    c.wait_for(f"document.querySelector({k}).classList.contains('is-floating') && document.activeElement === document.querySelector({k} + ' .lw-frame-box')", timeout=3)
    self.key(c, 'Escape', 27)
    c.wait_for(f"!document.querySelector({k}).classList.contains('is-floating')", timeout=3)

    # Full-screen keyboard isolation: Tab/Shift+Tab cycle strictly inside W.card; body keys do not trigger host actions.
    self.click(c, self.card(mid) + ' .lw-tool[aria-label="Open full view"]')
    c.wait_for(f"document.querySelector({k}).matches('.is-expanded:popover-open')", timeout=4)
    for _ in range(10):
      _dispatch_key(c, 'Tab', 'Tab', 9)
      inside = c.eval(f"document.querySelector({k}).contains(document.activeElement)")
      self.assertTrue(inside, c.eval("document.activeElement?.outerHTML?.slice(0, 120)"))
    self.assertFalse(self._ensure_no_host_popups(c)['unreadOpen'])
    _dispatch_key(c, 'Tab', 'Tab', 9, modifiers=8)
    self.assertTrue(c.eval(f"document.querySelector({k}).contains(document.activeElement)"))
    # Dispatch key directly targeting document.body while maximized -> blocked before reaching host!
    c.eval("""(() => {
      document.body.dispatchEvent(new KeyboardEvent('keydown', { key: 'k', code: 'KeyK', ctrlKey: true, bubbles: true, cancelable: true }));
      document.body.dispatchEvent(new KeyboardEvent('keydown', { key: '/', code: 'Slash', bubbles: true, cancelable: true }));
      return true;
    })()""")
    self.assertEqual(self._ensure_no_host_popups(c)['qsOpen'], False)
    self.assertEqual(self._ensure_no_host_popups(c)['composeFocused'], False)
    # Zero Task #400 sentinels on desktop >= 640px.
    self.assertEqual(c.eval(f"document.querySelectorAll({k} + ' .sr-only[tabindex=\"0\"]').length"), 0)
    # If Tab/Shift+Tab left focus inside the canvas iframe, 1st Escape exits the iframe to header; next Escape collapses Full View.
    if c.eval("document.activeElement.tagName === 'IFRAME'"):
      self.key(c, 'Escape', 27)
      c.wait_for(f"document.activeElement.tagName !== 'IFRAME' && document.querySelector({k}).classList.contains('is-expanded')", timeout=4)
    self.key(c, 'Escape', 27)
    c.wait_for(f"!document.querySelector({k}).classList.contains('is-expanded')", timeout=4)
    self.clean(c)

  def test_02_header_dblclick_maximize_restore_and_drag_deadzone(self):
    w = self._game_widget(title='Drag & DblClick Test', html=PROBE_402)
    mid = w['id']
    k = json.dumps(self.card(mid))
    c = self.page()
    self.open_conv(c)
    self.ready(c, mid)
    self.watch_loads(c, mid)

    # Inline header dblclick maximizes edge-to-edge (focusFrame: true) and restores inline with 0 reloads.
    c.wait_for(f"(() => {{ const fr = document.querySelector({k} + ' iframe'); return !!fr?.style.height && Math.round(fr.getBoundingClientRect().height) === Math.round(parseFloat(fr.style.height)); }})()", timeout=4)
    hx, hy = c.eval(f"(() => {{ const r = document.querySelector({k} + ' .lw-title').getBoundingClientRect(); return [r.left + 16, r.top + r.height / 2]; }})()")
    _dblclick(c, hx, hy)
    c.wait_for(f"document.querySelector({k}).matches('.is-expanded:popover-open')", timeout=4)
    self.assertEqual(self.rect(c, self.card(mid)), [0, 0, 1440, 900])
    self.assertEqual(self.same_frame(c, mid), [True, 0])
    self.assertEqual(c.eval("String(getSelection())"), '')
    c.wait_for("document.activeElement.tagName === 'IFRAME'", timeout=4)
    self.assertTrue(self.frame_eval(c, 'Probe402', 'document.activeElement === document.body'))
    hx2, hy2 = c.eval(f"(() => {{ const r = document.querySelector({k} + ' .lw-title').getBoundingClientRect(); return [r.left + 16, r.top + r.height / 2]; }})()")
    _dblclick(c, hx2, hy2)
    c.wait_for(f"!document.querySelector({k}).classList.contains('is-expanded')", timeout=4)
    self.assertEqual(self.same_frame(c, mid), [True, 0])

    # Float card, drag to custom rect, and verify deadzone spies.
    self.click(c, self.card(mid) + ' .lw-tool[aria-label="Float widget"]')
    c.wait_for(f"document.querySelector({k}).classList.contains('is-floating')", timeout=4)
    x0, y0, w0, h0 = self.rect(c, self.card(mid))
    _drag_step(c, x0 + 110, y0 + 16, -200, -100)
    saved_rect = self.rect(c, self.card(mid))
    self.assertEqual(saved_rect, [x0 - 200, y0 - 100, w0, h0])

    c.eval("""(() => {
      window.__lsWrites = 0; window.__bcPosts = 0;
      const origSet = Storage.prototype.setItem;
      Storage.prototype.setItem = function (...a) { if (String(a[0]).includes('floatRect')) window.__lsWrites++; return origSet.apply(this, a); };
      if (typeof BroadcastChannel === 'function') {
        const origPost = BroadcastChannel.prototype.postMessage;
        BroadcastChannel.prototype.postMessage = function (...a) { window.__bcPosts++; return origPost.apply(this, a); };
      }
      return true;
    })()""")

    # 0px click & 2px jitter drag on floating header: 0 move, 0 localStorage/BC writes, no dragging class.
    tx, ty = c.eval(f"(() => {{ const r = document.querySelector({k} + ' .lw-title').getBoundingClientRect(); return [r.left + 20, r.top + r.height / 2]; }})()")
    _drag_step(c, tx, ty, 0, 0, steps=1)
    _drag_step(c, tx, ty, 2, 1, steps=2)
    self.assertEqual(self.rect(c, self.card(mid)), saved_rect)
    self.assertEqual(c.eval("[window.__lsWrites, window.__bcPosts, document.body.classList.contains('is-lw-dragging')]"), [0, 0, False])

    # dblclick on interactive control (More button) does NOT maximize.
    mx, my = c.eval(f"(() => {{ const r = document.querySelector({k} + ' .lw-tool.is-head-left').getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; }})()")
    _dblclick(c, mx, my)
    time.sleep(0.1)
    self.assertFalse(c.eval(f"document.querySelector({k}).classList.contains('is-expanded')"))

    # dblclick on floating header maximizes edge-to-edge (0 localStorage writes, 0 reloads, focuses iframe) and restores exact rect.
    if c.eval("!!document.querySelector('.lw-menu')"):
      self.key(c, 'Escape', 27)
    tx, ty = c.eval(f"(() => {{ const r = document.querySelector({k} + ' .lw-title').getBoundingClientRect(); return [r.left + 20, r.top + r.height / 2]; }})()")
    _dblclick(c, tx, ty)
    c.wait_for(f"document.querySelector({k}).matches('.is-expanded:popover-open')", timeout=4)
    self.assertEqual(self.rect(c, self.card(mid)), [0, 0, 1440, 900])
    self.assertEqual(c.eval('window.__lsWrites'), 0)
    self.assertEqual(self.same_frame(c, mid), [True, 0])
    c.wait_for("document.activeElement.tagName === 'IFRAME'", timeout=4)
    self.assertTrue(self.frame_eval(c, 'Probe402', 'document.activeElement === document.body'))

    tx2, ty2 = c.eval(f"(() => {{ const r = document.querySelector({k} + ' .lw-title').getBoundingClientRect(); return [r.left + 20, r.top + r.height / 2]; }})()")
    _dblclick(c, tx2, ty2)
    c.wait_for(f"document.querySelector({k}).classList.contains('is-floating') && !document.querySelector({k}).classList.contains('is-expanded')", timeout=4)
    self.assertEqual(self.rect(c, self.card(mid)), saved_rect)
    self.assertEqual(self.same_frame(c, mid), [True, 0])

    # Real drag (> 4px) while focus is inside iframe tracks 1:1, saves localStorage, and restores iframe focus!
    self.click_frame(c, mid, 60, 20)
    c.wait_for("document.activeElement.tagName === 'IFRAME'", timeout=4)
    dx_x, dx_y = c.eval(f"(() => {{ const r = document.querySelector({k} + ' .lw-title').getBoundingClientRect(); return [r.left + 20, r.top + r.height / 2]; }})()")
    _drag_step(c, dx_x, dx_y, 80, 40)
    after = self.rect(c, self.card(mid))
    self.assertEqual(after, [saved_rect[0] + 80, saved_rect[1] + 40, saved_rect[2], saved_rect[3]])
    self.assertGreaterEqual(c.eval('window.__lsWrites'), 1)
    c.wait_for("document.activeElement.tagName === 'IFRAME'", timeout=4)
    self.clean(c)
    c.close()

    # Phone (< 640px) preview header dblclick does NOT maximize.
    p = self.page(390, 844)
    self.open_conv(p)
    self.show(p, mid)
    p.wait_for(f"!!document.querySelector({k} + ' .lw-head')", timeout=8)
    px, py = p.eval(f"(() => {{ const r = document.querySelector({k} + ' .lw-title').getBoundingClientRect(); return [r.left + 12, r.top + r.height / 2]; }})()")
    _dblclick(p, px, py)
    time.sleep(0.15)
    self.assertFalse(p.eval(f"document.querySelector({k}).classList.contains('is-expanded')"))
    self.clean(p)

  def test_03_fullscreen_edge_to_edge_geometry_stacking_and_kb(self):
    w = self._game_widget(title='Fullscreen 402', html=PROBE_402)
    mid = w['id']
    k = json.dumps(self.card(mid))
    # Pin widget to Atrium before opening the page so #atrium-bar mounts cleanly with the tile.
    rev = self.home.owner.call('GET', '/api/v1/atrium')['rev']
    self.home.owner.call('POST', '/api/v1/atrium/ops', {
      'expected_rev': rev, 'ops': [{'op': 'pin', 'widget_message_id': mid, 'label': 'Full402'}],
    })
    c = self.page()
    self.open_conv(c)
    self.ready(c, mid)

    # Float into #widget-stage (.lw-stage), open a real Atrium context popover, then maximize widget ->
    # real Atrium popover closes & z-index 90 holds.
    c.wait_for(f"!!document.querySelector('#atrium-bar [data-at-mid=\"{mid}\"]')", timeout=8)
    self.click(c, self.card(mid) + ' .lw-tool[aria-label="Float widget"]')
    c.wait_for(f"document.querySelector({k}).matches('.is-staged.is-floating')", timeout=4)
    c.eval(f"""(() => {{
      const tile = document.querySelector('#atrium-bar [data-at-mid="{mid}"]');
      const r = tile.getBoundingClientRect();
      tile.dispatchEvent(new MouseEvent('contextmenu', {{ bubbles: true, cancelable: true, clientX: r.left + 8, clientY: r.top + 8, button: 2 }}));
      return true;
    }})()""")
    c.wait_for("!!document.querySelector('.atrium-pop')", timeout=4)
    c.eval(f"document.querySelector({k} + ' .lw-tool[aria-label=\"Open full view\"]').click(), true")
    c.wait_for(f"document.querySelector({k}).matches('.is-expanded:popover-open') && !document.querySelector('.atrium-pop')", timeout=4)
    # Wait for the 160ms iframe height transition to finish settling to innerHeight - head - strip.
    c.wait_for(f"(() => {{ const card = document.querySelector({k});"
               " const want = Math.round(innerHeight - card.querySelector('.lw-head').offsetHeight - card.querySelector('.lw-strip').offsetHeight);"
               " return Math.round(card.querySelector('iframe').getBoundingClientRect().height) === want; })()", timeout=5)

    geo = c.eval(f"""(() => {{
      const card = document.querySelector({k});
      const r = card.getBoundingClientRect();
      const cs = getComputedStyle(card);
      const fr = card.querySelector('iframe').getBoundingClientRect();
      const hd = card.querySelector('.lw-head').offsetHeight;
      const st = card.querySelector('.lw-strip').offsetHeight;
      const pts = [[1, 1], [innerWidth - 2, 1], [1, innerHeight - 2], [innerWidth - 2, innerHeight - 2], [innerWidth / 2, innerHeight / 2]];
      const hitsOk = pts.every(([x, y]) => card.contains(document.elementFromPoint(x, y)));
      return {{
        rect: [Math.round(r.left), Math.round(r.top), Math.round(r.width), Math.round(r.height)],
        bw: cs.borderTopWidth, br: cs.borderRadius,
        overflowX: document.documentElement.scrollWidth > innerWidth,
        frameH: Math.round(fr.height), wantH: Math.round(innerHeight - hd - st),
        hitsOk,
        stageZ: getComputedStyle(card.parentElement).zIndex,
        cardZ: cs.zIndex,
      }};
    }})()""")
    self.assertEqual(geo['rect'], [0, 0, 1440, 900], geo)
    self.assertEqual(geo['bw'], '0px', geo)
    self.assertEqual(geo['br'], '0px', geo)
    self.assertFalse(geo['overflowX'], geo)
    self.assertEqual(geo['frameH'], geo['wantH'], geo)
    self.assertTrue(geo['hitsOk'], geo)
    self.assertEqual((geo['stageZ'], geo['cardZ']), ('90', '90'), geo)

    # Also verify html[data-kb="1"] still overrides maximized height via --app-top / --app-h.
    c.eval("""(() => {
      document.documentElement.dataset.kb = '1';
      document.documentElement.style.setProperty('--app-top', '40px');
      document.documentElement.style.setProperty('--app-h', '500px');
      window.dispatchEvent(new Event('lyra:kb'));
      return true;
    })()""")
    c.wait_for(f"Math.round(document.querySelector({k}).getBoundingClientRect().height) === 500", timeout=4)
    kb_rect = self.rect(c, self.card(mid))
    self.assertEqual((kb_rect[1], kb_rect[3]), (40, 500), kb_rect)
    c.eval("""(() => {
      delete document.documentElement.dataset.kb;
      document.documentElement.style.removeProperty('--app-top');
      document.documentElement.style.removeProperty('--app-h');
      window.dispatchEvent(new Event('lyra:kb'));
      return true;
    })()""")
    c.wait_for(f"Math.round(document.querySelector({k}).getBoundingClientRect().height) === 900", timeout=4)
    self.clean(c)

  def test_04_robot_bot_icon_states_themes_and_narrow_float(self):
    w = self._game_widget(title='A fairly long widget title for bot pill truncation test', html=PROBE_402)
    mid = w['id']
    k = json.dumps(self.card(mid))
    _issued, bot, _ctrl, _agent = self._issue_bot(mid, label='RainthunderBot')
    c = self.page()
    self.open_conv(c)
    self.ready(c, mid)

    def inspect_bot():
      return c.eval(f"""(() => {{
        const b = document.querySelector({k} + ' .lw-bot');
        const svg = b.querySelector('svg.lw-bot-ico[data-icon="bot"]');
        const nm = b.querySelector('.lw-bot-name');
        const sr = svg.getBoundingClientRect();
        const scs = getComputedStyle(svg);
        const bcs = getComputedStyle(b);
        return {{
          hidden: b.hidden,
          cls: b.className,
          text: nm.textContent,
          fullText: b.textContent,
          aria: b.getAttribute('aria-label'),
          tip: b.dataset.tip,
          hasSvg: !!svg,
          ariaHidden: svg.getAttribute('aria-hidden'),
          vb: svg.getAttribute('viewBox'),
          svgW: Math.round(sr.width),
          svgH: Math.round(sr.height),
          flexShrink: scs.flexShrink,
          parts: [...svg.children].map((n) => n.tagName.toLowerCase()),
          color: bcs.color,
          bg: bcs.backgroundColor,
          bd: bcs.borderTopColor,
          icoColor: scs.color,
        }};
      }})()""")

    # Active state in Light and Dark themes.
    c.eval("document.documentElement.dataset.theme = 'light'; true")
    c.wait_for(f"document.querySelector({k} + ' .lw-bot')?.hidden === false", timeout=8)
    light_act = inspect_bot()
    self.assertEqual(light_act['text'], 'RainthunderBot')
    self.assertEqual(light_act['fullText'], 'RainthunderBot')
    self.assertEqual(light_act['aria'], 'RainthunderBot (bot)')
    self.assertEqual(light_act['tip'], "RainthunderBot is this widget's bot")
    self.assertEqual((light_act['vb'], light_act['ariaHidden'], light_act['svgW'], light_act['svgH'], light_act['flexShrink']),
                     ('0 0 16 16', 'true', 12, 12, '0'))
    self.assertEqual(light_act['parts'], ['circle', 'path', 'rect', 'path', 'circle', 'circle', 'path'])

    c.eval("document.documentElement.dataset.theme = 'dark'; true")
    dark_act = inspect_bot()
    self.assertNotEqual(dark_act['bg'], light_act['bg'], (light_act, dark_act))

    # Offline state.
    with self.home.app.db.tx() as conn:
      conn.execute('UPDATE widget_bot_tokens SET last_seen_at=?, created_at=? WHERE widget_message_id=? AND revoked_at IS NULL',
                   (time.time() - 600, time.time() - 600, mid))
    self.home.app.sweep_widget_bots()
    c.wait_for(f"document.querySelector({k} + ' .lw-bot')?.classList.contains('is-offline')", timeout=8)
    off = inspect_bot()
    self.assertEqual(off['text'], 'RainthunderBot · offline')
    self.assertEqual(off['aria'], 'RainthunderBot (bot · offline)')
    self.assertEqual(off['tip'], "RainthunderBot (this widget's bot) is offline")
    bot.call('GET', f'/api/v1/messages/{mid}/widget')
    c.wait_for(f"!document.querySelector({k} + ' .lw-bot')?.classList.contains('is-offline')", timeout=8)

    # Widget Bot... menu item shares the matching 15x15 robot glyph (matching menu icon size).
    self.click(c, self.card(mid) + ' .lw-tool[aria-label="More"]')
    c.wait_for("!!document.querySelector('.lw-menu')", timeout=3)
    menu_svg = c.eval("""(() => {
      const it = [...document.querySelectorAll('.lw-menu .ctx-item')].find((b) => b.textContent.includes('Widget Bot'));
      const svg = it && it.querySelector('svg[data-icon="bot"]');
      return svg ? { w: svg.getAttribute('width'), h: svg.getAttribute('height'), n: svg.children.length } : null;
    })()""")
    self.assertEqual(menu_svg, {'w': '15', 'h': '15', 'n': 7})
    self.key(c, 'Escape', 27)
    c.wait_for("!document.querySelector('.lw-menu')", timeout=3)

    # 300x200 narrow floating card: robot icon unclipped (12x12), name truncates, zero header overflow.
    c.eval(f"localStorage.setItem('lyra.widgets.floatRect.v1:local:{mid}', JSON.stringify({{ x: 420, y: 120, w: 300, h: 200 }})); true")
    self.click(c, self.card(mid) + ' .lw-tool[aria-label="Float widget"]')
    c.wait_for(f"document.querySelector({k}).classList.contains('is-floating')", timeout=4)
    fit = c.eval(f"""(() => {{
      const card = document.querySelector({k});
      const h = card.querySelector('.lw-head');
      const b = card.querySelector('.lw-bot');
      const svg = b.querySelector('svg.lw-bot-ico');
      const nm = b.querySelector('.lw-bot-name');
      return {{
        headOverflow: h.scrollWidth > h.clientWidth + 1,
        svgW: Math.round(svg.getBoundingClientRect().width),
        svgH: Math.round(svg.getBoundingClientRect().height),
        truncated: nm.scrollWidth > nm.clientWidth,
        bHeight: Math.round(b.getBoundingClientRect().height),
      }};
    }})()""")
    self.assertFalse(fit['headOverflow'], fit)
    self.assertEqual((fit['svgW'], fit['svgH'], fit['bHeight']), (12, 12, 20), fit)
    self.assertTrue(fit['truncated'], fit)

    # Measure opacity & WCAG contrast across Light/Dark x Focused/Unfocused x Active/Offline/Expired.
    contrast_js = f"""(() => {{
      const card = document.querySelector({k});
      const head = card.querySelector('.lw-head');
      const b = card.querySelector('.lw-bot');
      const svg = b.querySelector('svg.lw-bot-ico');
      const cv = document.createElement('canvas'); cv.width = 1; cv.height = 1;
      const ctx = cv.getContext('2d');
      const toRgba = (col) => {{
        ctx.clearRect(0, 0, 1, 1);
        ctx.fillStyle = '#000';
        ctx.fillStyle = col;
        ctx.fillRect(0, 0, 1, 1);
        const d = ctx.getImageData(0, 0, 1, 1).data;
        return [d[0], d[1], d[2], d[3] / 255];
      }};
      const over = (fg, bg) => {{
        const a = fg[3], ba = bg[3], outA = a + ba * (1 - a);
        if (outA <= 0) return [255, 255, 255, 1];
        return [
          (fg[0] * a + bg[0] * ba * (1 - a)) / outA,
          (fg[1] * a + bg[1] * ba * (1 - a)) / outA,
          (fg[2] * a + bg[2] * ba * (1 - a)) / outA,
          outA,
        ];
      }};
      const lum = ([r, g, bb]) => {{
        const f = (v) => {{ const s = v / 255; return s <= 0.03928 ? s / 12.92 : Math.pow((s + 0.055) / 1.055, 2.4); }};
        return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(bb);
      }};
      const cr = (c1, c2) => {{
        const l1 = lum(c1), l2 = lum(c2);
        return (Math.max(l1, l2) + 0.05) / (Math.min(l1, l2) + 0.05);
      }};
      const bcs = getComputedStyle(b), scs = getComputedStyle(svg);
      const hcs = getComputedStyle(head), ccs = getComputedStyle(card);
      const bg = over(toRgba(bcs.backgroundColor), over(toRgba(hcs.backgroundColor), toRgba(ccs.backgroundColor)));
      const fg = over(toRgba(bcs.color), bg);
      const ico = over(toRgba(scs.color), bg);
      return {{
        botOp: parseFloat(bcs.opacity),
        icoOp: parseFloat(scs.opacity),
        textCr: cr(fg, bg),
        icoCr: cr(ico, bg),
      }};
    }})()"""
    for theme in ('light', 'dark'):
      c.send('Emulation.setEmulatedMedia', {'features': [{'name': 'prefers-color-scheme', 'value': theme}]})
      c.eval(f"document.documentElement.dataset.theme = {json.dumps(theme)}; document.documentElement.style.colorScheme = {json.dumps(theme)}; true")
      for unfocused in (False, True):
        c.eval(f"document.querySelector({k}).classList.toggle('is-unfocused', {json.dumps(unfocused)}); true")
        for cls in ('', 'is-offline', 'is-expired'):
          c.eval(f"""(() => {{
            const b = document.querySelector({k} + ' .lw-bot');
            b.classList.remove('is-offline', 'is-expired');
            if ({json.dumps(cls)}) b.classList.add({json.dumps(cls)});
            return true;
          }})()""")
          res = c.eval(contrast_js)
          tag = f"{theme}/unfocused={unfocused}/{cls or 'active'}"
          self.assertEqual(res['botOp'], 1.0, (tag, res))
          self.assertEqual(res['icoOp'], 1.0, (tag, res))
          self.assertGreaterEqual(res['textCr'], 4.5, (tag, res))
          self.assertGreaterEqual(res['icoCr'], 3.0, (tag, res))
    self.clean(c)

  def test_05_desktop_maximized_iframe_tab_wrap_and_no_sentinels(self):
    w_one = self._game_widget(title='SingleCtrl', html=PROBE_402)
    w_two = self._game_widget(title='TwoCtrl', html=TWO_CTRL_402)
    for no_mb in (False, True):
      with self.subTest(no_move_before=no_mb):
        c = self._page_opts(1440, 900, theme='light', coarse=False, no_move_before=no_mb)
        self.open_conv(c)
        for i_w, (w, title, inner_ids) in enumerate(((w_one, 'Probe402', ['act']), (w_two, 'TwoCtrl402', ['b1', 'in2']))):
          mid = w['id']
          k = json.dumps(self.card(mid))
          if i_w == 1:
            # Verify fallback sibling stage-inline card is already visible (not stuck .is-clipped-out) BEFORE any scroll event.
            c.eval("new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(() => r(true))))")
            sib = c.eval(f"""(() => {{
              const anc = document.querySelector('[data-widget-anchor="{mid}"]');
              const card = document.querySelector({k});
              const box = document.getElementById('messages');
              if (!anc || !card || !box) return {{ applicable: false }};
              const ar = anc.getBoundingClientRect(), br = box.getBoundingClientRect();
              const inView = ar.width > 0 && ar.bottom > br.top + 1 && ar.top < br.bottom - 1;
              const btn = card.querySelector('.lw-tool[aria-label="Open full view"]');
              return {{
                applicable: true,
                inView,
                clippedOut: card.classList.contains('is-clipped-out'),
                openBtnRects: btn ? btn.getClientRects().length : 0,
              }};
            }})()""")
            if no_mb and sib.get('applicable') and sib.get('inView'):
              self.assertFalse(sib['clippedOut'], sib)
              self.assertGreater(sib['openBtnRects'], 0, sib)
          self.show(c, mid)
          self.ready(c, mid)
          # Test both inline maximized and floated-staged maximized.
          for float_first in (False, True):
            if float_first:
              self.click(c, self.card(mid) + ' .lw-tool[aria-label="Float widget"]')
              c.wait_for(f"document.querySelector({k}).classList.contains('is-floating')", timeout=4)
            self.click(c, self.card(mid) + ' .lw-tool[aria-label="Open full view"]')
            c.wait_for(f"document.querySelector({k}).matches('.is-expanded:popover-open')", timeout=4)
            self.assertEqual(c.eval(f"document.querySelectorAll({k} + ' .sr-only[tabindex=\"0\"]').length"), 0)

            # Focus More button and step forward through header -> iframe controls -> back to More.
            c.eval(f"document.querySelector({k} + ' .lw-tool[aria-label=\"More\"]').focus({{preventScroll:true}}), true")
            header_count = c.eval(f"""(() => {{
              const card = document.querySelector({k});
              return [...card.querySelectorAll('button:not([disabled]):not([tabindex="-1"])')]
                .filter(b => b.getClientRects().length > 0 && !b.closest('[hidden],[inert],[aria-hidden="true"],.lw-menu')).length;
            }})()""")
            for _ in range(header_count):
              _dispatch_key(c, 'Tab', 'Tab', 9)
              if c.eval("document.activeElement.tagName === 'IFRAME'"):
                break
            c.wait_for("document.activeElement.tagName === 'IFRAME' && document.hasFocus()", timeout=4)
            for want_id in inner_ids:
              deadline = time.time() + 4
              got_id = None
              while time.time() < deadline:
                got_id = self.frame_eval(c, title, 'document.activeElement && document.activeElement.id')
                if got_id == want_id:
                  break
                time.sleep(0.05)
              self.assertEqual(got_id, want_id, (no_mb, title, float_first, inner_ids))
              _dispatch_key(c, 'Tab', 'Tab', 9)
            c.wait_for(f"document.hasFocus() && document.activeElement === document.querySelector({k} + ' .lw-tool[aria-label=\"More\"]')", timeout=4)

            # Reverse Shift+Tab from More -> last inner control -> ... -> first inner control -> last header button.
            _dispatch_key(c, 'Tab', 'Tab', 9, modifiers=8)
            c.wait_for("document.activeElement.tagName === 'IFRAME' && document.hasFocus()", timeout=4)
            for want_id in reversed(inner_ids):
              deadline = time.time() + 4
              got_id = None
              while time.time() < deadline:
                got_id = self.frame_eval(c, title, 'document.activeElement && document.activeElement.id')
                if got_id == want_id:
                  break
                time.sleep(0.05)
              self.assertEqual(got_id, want_id, ('rev', no_mb, title, float_first))
              _dispatch_key(c, 'Tab', 'Tab', 9, modifiers=8)
            c.wait_for(f"document.hasFocus() && document.activeElement.tagName === 'BUTTON' && document.querySelector({k}).contains(document.activeElement)", timeout=4)
            self.assertNotEqual(c.eval("document.activeElement.getAttribute('aria-label')"), 'More')

            self.key(c, 'Escape', 27)
            c.wait_for(f"!document.querySelector({k}).classList.contains('is-expanded')", timeout=4)
            if float_first:
              self.key(c, 'Escape', 27)
              c.wait_for(f"!document.querySelector({k}).classList.contains('is-floating')", timeout=4)
        self.clean(c)
        c.close()

  def test_06_post_escape_stationary_float_click_and_input_drag_preservation(self):
    # Item 2: 10 consecutive stationary post-Escape Float widget first-clicks (no blind sleeps).
    w = self._game_widget(title='HitTest402', html=t356.PROBE)
    mid = w['id']
    k = json.dumps(self.card(mid))
    c = self.page()
    self.open_conv(c)
    self.ready(c, mid)
    for i in range(10):
      self.click(c, self.card(mid) + ' .lw-tool[aria-label="Open full view"]')
      c.wait_for(f"document.querySelector({k}).matches('.is-expanded:popover-open')", timeout=3)
      if i == 0:
        geo = c.eval(f"(() => {{ const cs = getComputedStyle(document.querySelector({k})); return [cs.borderRadius, cs.borderTopWidth]; }})()")
        self.assertEqual(geo, ['0px', '0px'])
      for label in ('View as text', 'Hide text'):
        self.click(c, self.card(mid) + ' .lw-tool[aria-label="More"]')
        c.wait_for("!!document.querySelector('.lw-menu .lw-menu-details-btn')", timeout=3)
        c.eval("document.querySelector('.lw-menu .lw-menu-details-btn').click(), true")
        c.wait_for("document.querySelector('.lw-menu .lw-menu-details-btn')?.getAttribute('aria-expanded') === 'true'", timeout=3)
        c.eval(f"[...document.querySelectorAll('.lw-menu .ctx-item')].find((b) => b.textContent === {json.dumps(label)}).click(), true")
        c.wait_for(f"document.querySelector({k} + ' .lw-text').hidden === {json.dumps(label == 'Hide text')}", timeout=3)
      self.key(c, 'Escape', 27)
      c.wait_for(f"!document.querySelector({k}).matches(':popover-open')", timeout=3)
      self.click(c, self.card(mid) + ' .lw-tool[aria-label="Float widget"]')
      self.assertTrue(c.eval(f"document.querySelector({k}).classList.contains('is-floating')"), f'post-Escape Float missed on iter {i}')
      self.key(c, 'Escape', 27)
      c.wait_for(f"document.activeElement === document.querySelector({k} + ' .lw-frame-box')", timeout=3)
      self.key(c, 'Escape', 27)
      c.wait_for(f"!document.querySelector({k}).classList.contains('is-floating')", timeout=3)
    self.clean(c)
    c.close()

    # Item 3: 0px header click and 60px drag preserve active inner <input> and caret position.
    w2 = self._game_widget(title='InputPreserve402', html=TWO_CTRL_402)
    mid2 = w2['id']
    k2 = json.dumps(self.card(mid2))
    c2 = self.page()
    self.open_conv(c2)
    self.ready(c2, mid2)
    self.click(c2, self.card(mid2) + ' .lw-tool[aria-label="Float widget"]')
    c2.wait_for(f"document.querySelector({k2}).classList.contains('is-floating')", timeout=4)
    self.click_frame(c2, mid2, 50, 68)
    c2.wait_for("document.activeElement.tagName === 'IFRAME'", timeout=4)
    self.frame_eval(c2, 'TwoCtrl402', "(() => { const el = document.getElementById('in2'); el.focus(); el.setSelectionRange(3, 3); return true; })()")
    self.assertEqual(self.frame_eval(c2, 'TwoCtrl402', "[document.activeElement.id, document.activeElement.selectionStart, document.activeElement.selectionEnd]"), ['in2', 3, 3])

    tx, ty = c2.eval(f"(() => {{ const r = document.querySelector({k2} + ' .lw-title').getBoundingClientRect(); return [r.left + 20, r.top + r.height / 2]; }})()")
    _drag_step(c2, tx, ty, 0, 0, steps=1)
    c2.wait_for("document.activeElement.tagName === 'IFRAME'", timeout=4)
    self.assertEqual(self.frame_eval(c2, 'TwoCtrl402', "[document.activeElement.id, document.activeElement.selectionStart, document.activeElement.selectionEnd]"), ['in2', 3, 3])

    before = self.rect(c2, self.card(mid2))
    _drag_step(c2, tx, ty, -60, -20)
    after = self.rect(c2, self.card(mid2))
    self.assertEqual(after, [before[0] - 60, before[1] - 20, before[2], before[3]])
    c2.wait_for("document.activeElement.tagName === 'IFRAME'", timeout=4)
    self.assertEqual(self.frame_eval(c2, 'TwoCtrl402', "[document.activeElement.id, document.activeElement.selectionStart, document.activeElement.selectionEnd]"), ['in2', 3, 3])
    self.clean(c2)

  def test_07_underlying_manual_popover_float_isolation_and_640_dblclick(self):
    # Item 4: manual-popover floating widget B underneath maximized A does not break A's isolation or Escape.
    wa = self._game_widget(title='WidgetA402', html=PROBE_402)
    wb = self._game_widget(title='WidgetB402', html=PROBE_402)
    ka, kb = json.dumps(self.card(wa['id'])), json.dumps(self.card(wb['id']))
    c = self.page()
    self.open_conv(c)
    self.ready(c, wa['id'])
    self.ready(c, wb['id'])
    # Simulate non-staged joined-org manual-popover float B underneath maximized A.
    c.eval(f"""(() => {{
      const b = document.querySelector({kb});
      b.classList.add('is-floating');
      b.popover = 'manual';
      b.showPopover();
      return b.matches('.is-floating:popover-open');
    }})()""")
    self.click(c, self.card(wa['id']) + ' .lw-tool[aria-label="Open full view"]')
    c.wait_for(f"document.querySelector({ka}).matches('.is-expanded:popover-open')", timeout=4)
    _dispatch_key(c, 'Tab', 'Tab', 9)
    self.assertTrue(c.eval(f"document.querySelector({ka}).contains(document.activeElement)"))
    _dispatch_key(c, 'k', 'KeyK', 75, modifiers=2)
    self.assertFalse(self._ensure_no_host_popups(c)['qsOpen'])
    # Foreground menu on A still intercepts Escape first.
    self.click(c, self.card(wa['id']) + ' .lw-tool[aria-label="More"]')
    c.wait_for("!!document.querySelector('.lw-menu')", timeout=3)
    self.key(c, 'Escape', 27)
    c.wait_for(f"!document.querySelector('.lw-menu') && document.querySelector({ka}).classList.contains('is-expanded')", timeout=3)
    # Next Escape closes A's Full View cleanly while manual-popover float B remains open.
    self.key(c, 'Escape', 27)
    c.wait_for(f"!document.querySelector({ka}).classList.contains('is-expanded') && document.querySelector({kb}).matches('.is-floating:popover-open')", timeout=4)
    self.clean(c)
    c.close()

    # Item 6: header dblclick boundary at 640px fine vs 639px fine vs 640px coarse.
    for width, coarse, should_max in ((640, False, True), (639, False, False), (640, True, False)):
      with self.subTest(width=width, coarse=coarse):
        cp = self._page_opts(width, 800, theme='light', coarse=coarse)
        self.open_conv(cp)
        self.show(cp, wa['id'])
        cp.wait_for(f"!!document.querySelector({ka} + ' .lw-title')", timeout=8)
        if not should_max:
          time.sleep(0.15)
        hx, hy = cp.eval(f"(() => {{ const r = document.querySelector({ka} + ' .lw-title').getBoundingClientRect(); return [r.left + 12, r.top + r.height / 2]; }})()")
        _dblclick(cp, hx, hy)
        if should_max:
          cp.wait_for(f"document.querySelector({ka}).matches('.is-expanded:popover-open')", timeout=4)
          hx2, hy2 = cp.eval(f"(() => {{ const r = document.querySelector({ka} + ' .lw-title').getBoundingClientRect(); return [r.left + 12, r.top + r.height / 2]; }})()")
          _dblclick(cp, hx2, hy2)
          cp.wait_for(f"!document.querySelector({ka}).classList.contains('is-expanded')", timeout=4)
        else:
          time.sleep(0.15)
          self.assertFalse(cp.eval(f"document.querySelector({ka}).classList.contains('is-expanded')"))
        self.clean(cp)
        cp.close()

  def test_08_svg_and_implicit_contenteditable_tab_traversal(self):
    w_svg = self._game_widget(title='SvgTab', html=SVG_TAB_402)
    w_ed = self._game_widget(title='EditableTab', html=EDITABLE_402)
    for no_mb in (False, True):
      with self.subTest(no_move_before=no_mb):
        c = self._page_opts(1440, 900, theme='light', coarse=False, no_move_before=no_mb)
        self.open_conv(c)
        for w, title, inner_ids in ((w_svg, 'SvgTab402', ['b1', 'sv1']), (w_ed, 'Editable402', ['b1', 'ed1'])):
          mid = w['id']
          k = json.dumps(self.card(mid))
          self.show(c, mid)
          self.ready(c, mid)
          if title == 'Editable402':
            ed_meta = self.frame_eval(c, title, "(() => { const el = document.getElementById('ed1'); return { ti: el.tabIndex, ce: el.isContentEditable }; })()")
            self.assertEqual(ed_meta, {'ti': -1, 'ce': True}, ed_meta)
          for float_first in (False, True):
            if float_first:
              self.click(c, self.card(mid) + ' .lw-tool[aria-label="Float widget"]')
              c.wait_for(f"document.querySelector({k}).classList.contains('is-floating')", timeout=4)
            self.click(c, self.card(mid) + ' .lw-tool[aria-label="Open full view"]')
            c.wait_for(f"document.querySelector({k}).matches('.is-expanded:popover-open')", timeout=4)
            self.assertEqual(c.eval(f"document.querySelectorAll({k} + ' .sr-only[tabindex=\"0\"]').length"), 0)

            # Forward Tab: More -> header -> inner_ids -> wraps straight back to More.
            c.eval(f"document.querySelector({k} + ' .lw-tool[aria-label=\"More\"]').focus({{preventScroll:true}}), true")
            header_count = c.eval(f"""(() => {{
              const card = document.querySelector({k});
              return [...card.querySelectorAll('button:not([disabled]):not([tabindex="-1"])')]
                .filter(b => b.getClientRects().length > 0 && !b.closest('[hidden],[inert],[aria-hidden="true"],.lw-menu')).length;
            }})()""")
            for _ in range(header_count):
              _dispatch_key(c, 'Tab', 'Tab', 9)
              if c.eval("document.activeElement.tagName === 'IFRAME'"):
                break
            c.wait_for("document.activeElement.tagName === 'IFRAME' && document.hasFocus()", timeout=4)
            for want_id in inner_ids:
              deadline = time.time() + 4
              got_id = None
              while time.time() < deadline:
                got_id = self.frame_eval(c, title, 'document.activeElement && document.activeElement.id')
                if got_id == want_id:
                  break
                time.sleep(0.05)
              self.assertEqual(got_id, want_id, ('fwd', no_mb, title, float_first))
              _dispatch_key(c, 'Tab', 'Tab', 9)
            c.wait_for(f"document.hasFocus() && document.activeElement === document.querySelector({k} + ' .lw-tool[aria-label=\"More\"]')", timeout=4)

            # Reverse Shift+Tab: More -> reversed(inner_ids) -> header button.
            _dispatch_key(c, 'Tab', 'Tab', 9, modifiers=8)
            c.wait_for("document.activeElement.tagName === 'IFRAME' && document.hasFocus()", timeout=4)
            for want_id in reversed(inner_ids):
              deadline = time.time() + 4
              got_id = None
              while time.time() < deadline:
                got_id = self.frame_eval(c, title, 'document.activeElement && document.activeElement.id')
                if got_id == want_id:
                  break
                time.sleep(0.05)
              self.assertEqual(got_id, want_id, ('rev', no_mb, title, float_first))
              _dispatch_key(c, 'Tab', 'Tab', 9, modifiers=8)
            c.wait_for(f"document.hasFocus() && document.activeElement.tagName === 'BUTTON' && document.querySelector({k}).contains(document.activeElement)", timeout=4)
            self.assertNotEqual(c.eval("document.activeElement.getAttribute('aria-label')"), 'More')
            self.assertEqual(self.frame_eval(c, title, 'window.__frameErrs'), [], (no_mb, title, float_first))

            self.key(c, 'Escape', 27)
            c.wait_for(f"!document.querySelector({k}).classList.contains('is-expanded')", timeout=4)
            if float_first:
              self.key(c, 'Escape', 27)
              c.wait_for(f"!document.querySelector({k}).classList.contains('is-floating')", timeout=4)
        self.clean(c)
        c.close()


if __name__ == '__main__':
  unittest.main()
