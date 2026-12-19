"""Headless Chromium E2E tests for Task #370 (Widget Viewport Zoom & Pan):
- In-widget middle-drag panning when zoomed across inline, full-view, and floating widgets (tracking OS screenX/screenY,
  suppressing autoscroll and post-drag auxclick, preserving <5px stationary middle-clicks, untrusted events ignored,
  left-click & Space-drag preserved, clean cancel on Escape/collapseFull/dock/reset).
- Desktop floating widget (.lw-card.is-floating:not(.is-dock)) viewport zoom support: cold first-wheel tick,
  Alt+wheel zoom, Alt+0 reset, top-layer scaling, clickable #zoom-hud above float, middle-drag pan inside float iframe,
  Space+left-drag pan on title bar / grip / iframe without moving or resizing float, 1:1 left-click drag & corner resize
  while zoomed, and dock() clearing transform/transformOrigin and restoring inline behavior.
- Phone top-dock (.lw-card.is-dock) remains dormant and unscaled at 390x844.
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

import qa_shots  # noqa: E402
import test_board_e2e as board  # noqa: E402
import test_task351_e2e as t351  # noqa: E402
import test_task356_e2e as t356  # noqa: E402
from cdp import Chrome  # noqa: E402

IS_MAC = sys.platform == 'darwin'

PROBE370 = """<!doctype html><html><head><title>Probe370</title></head><body style="margin:0;user-select:text">
<div id="app" style="height:var(--lw-full-h,auto);min-height:180px;display:flex;flex-direction:column;gap:8px;padding:8px">
  <div style="display:flex;gap:8px;align-items:center">
    <button id="act" type="button" style="width:96px;height:32px">Tap</button>
    <input id="draft" aria-label="Draft" style="width:160px;height:28px" value="">
    <span id="cnt">0</span>
  </div>
  <div id="pan-zone" style="flex:1;min-height:110px;border:1px solid #999;padding:8px">Drag surface inside sandboxed iframe</div>
</div>
<script>
  window.__midDown = [];
  window.__aux = 0;
  window.__actAux = 0;
  window.__actUp = 0;
  window.__zoneAux = 0;
  window.__zoneUp = 0;
  window.__clicks = 0;
  const actEl = document.getElementById('act');
  const zoneEl = document.getElementById('pan-zone');
  actEl.addEventListener('click', () => {
    window.__clicks += 1;
    document.getElementById('cnt').textContent = String(window.__clicks);
  });
  actEl.addEventListener('auxclick', (e) => { if (e.button === 1) window.__actAux += 1; });
  actEl.addEventListener('pointerup', (e) => { if (e.button === 1) window.__actUp += 1; });
  zoneEl.addEventListener('auxclick', (e) => { if (e.button === 1) window.__zoneAux += 1; });
  zoneEl.addEventListener('pointerup', (e) => { if (e.button === 1) window.__zoneUp += 1; });
  window.addEventListener('mousedown', (e) => {
    if (e.button === 1) window.__midDown.push({ prevented: e.defaultPrevented, target: e.target && e.target.id || '' });
  });
  window.addEventListener('auxclick', (e) => {
    if (e.button === 1) window.__aux += 1;
  });
</script></body></html>"""


def _key(c, kind, key, code, vk, modifiers=0, text=''):
  payload = {
    'type': kind,
    'key': key,
    'code': code,
    'windowsVirtualKeyCode': vk,
    'nativeVirtualKeyCode': vk,
    'modifiers': modifiers,
  }
  if text and kind in ('keyDown', 'char'):
    payload['text'] = text
    payload['unmodifiedText'] = text
  c.send('Input.dispatchKeyEvent', payload)


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task370E2ETests(unittest.TestCase):
  click = board.WiredBoardTests.board_click
  key = staticmethod(board.WiredBoardTests.board_key)
  setUp = t351.Task351E2E.setUp
  open_conv = t351.Task351E2E.open_conv
  send_widget = t351.Task351E2E.send_widget
  card = t351.Task351E2E.card
  ready = t351.Task351E2E.ready
  click_frame = t351.Task351E2E.click_frame
  frame_eval = t351.Task351E2E.frame_eval
  clean = t351.Task351E2E.clean
  show = t356.Task356E2E.show
  drag = t356.Task356E2E.drag

  def page(self, width=1440, height=900, theme='light', mobile=None, save_data=False):
    c = Chrome().open_page(width, height, mobile=(width < 960 if mobile is None else mobile))
    self.addCleanup(c.close)
    if save_data:
      c.send('Page.addScriptToEvaluateOnNewDocument', {
        'source': "Object.defineProperty(navigator, 'connection', { configurable: true, get: () => ({ saveData: true }) });",
      })
    c.send('Emulation.setEmulatedMedia', {'features': [
      {'name': 'prefers-color-scheme', 'value': theme},
      {'name': 'prefers-reduced-motion', 'value': 'reduce'},
    ]})
    qa_shots._start(c, self.proxy.base)
    c.wait_for("!!S.board", timeout=12)
    return c

  def probe(self, title='Probe370'):
    return self.send_widget('dario', PROBE370, 'live', title=title, summary='Probe ready', height_hint=240, public={'n': 0})

  def _center(self, c, sel):
    return c.eval(f"(() => {{ const r = document.querySelector({json.dumps(sel)}).getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; }})()")

  def _wheel(self, c, x, y, dx=0, dy=-160, count=1, modifiers=0):
    c.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': x, 'y': y, 'modifiers': modifiers})
    for _ in range(count):
      c.send('Input.dispatchMouseEvent', {
        'type': 'mouseWheel', 'x': x, 'y': y, 'deltaX': dx, 'deltaY': dy, 'modifiers': modifiers,
      })

  def _arm_alt(self, c):
    _key(c, 'rawKeyDown', 'Alt', 'AltLeft', 18, modifiers=1)
    c.wait_for("document.documentElement.classList.contains('lw-zoom-armed')", timeout=3)

  def _sync_hit(self, c):
    c.eval("new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(() => r(true))))")

  def _disarm_alt(self, c):
    _key(c, 'keyUp', 'Alt', 'AltLeft', 18, modifiers=0)
    c.wait_for("!document.documentElement.classList.contains('lw-zoom-armed')", timeout=3)
    self._sync_hit(c)

  def _middle_drag(self, c, x, y, dx, dy, steps=6, release=True):
    c.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': x, 'y': y, 'button': 'none', 'buttons': 0})
    c.send('Input.dispatchMouseEvent', {'type': 'mousePressed', 'x': x, 'y': y, 'button': 'middle', 'buttons': 4, 'clickCount': 1})
    samples = []
    for i in range(1, steps + 1):
      nx = x + dx * i / steps
      ny = y + dy * i / steps
      c.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': nx, 'y': ny, 'button': 'middle', 'buttons': 4})
      c.eval("new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(() => r(true))))")
      samples.append(c.eval("LyraViewportZoom.getActiveState()"))
    if release:
      c.send('Input.dispatchMouseEvent', {'type': 'mouseReleased', 'x': x + dx, 'y': y + dy, 'button': 'middle', 'buttons': 0, 'clickCount': 1})
      c.eval("new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(() => r(true))))")
    return samples

  def _frame_point(self, c, mid, inner_sel):
    pos = self.frame_eval(c, 'Probe370', f"(() => {{ const r = document.querySelector({json.dumps(inner_sel)}).getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; }})()")
    fr = c.eval(f"(() => {{ const i = document.querySelector({json.dumps(self.card(mid) + ' iframe')}); const r = i.getBoundingClientRect(); return [r.left, r.top, r.width / i.offsetWidth]; }})()")
    return fr[0] + pos[0] * fr[2], fr[1] + pos[1] * fr[2]

  def test_inline_zoomed_middle_drag_inside_iframe_pans_smoothly_and_suppresses_autoscroll(self):
    mid = self.probe()['id']
    c = self.page()
    self.open_conv(c)
    self.show(c, mid)
    self.ready(c, mid)
    self._sync_hit(c)
    c.wait_for("!!window.LyraViewportZoom", timeout=8)
    card_sel = self.card(mid)
    k = json.dumps(card_sel)

    # 1. At 100%, middle-click inside iframe does NOT suppress mousedown default and auxclick fires.
    px, py = self._frame_point(c, mid, '#pan-zone')
    self.frame_eval(c, 'Probe370', "window.__midDown = []; window.__aux = 0; window.__actAux = 0; window.__actUp = 0; window.__zoneAux = 0; window.__zoneUp = 0; true")
    c.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': px, 'y': py, 'button': 'none', 'buttons': 0})
    c.send('Input.dispatchMouseEvent', {'type': 'mousePressed', 'x': px, 'y': py, 'button': 'middle', 'buttons': 4, 'clickCount': 1})
    c.send('Input.dispatchMouseEvent', {'type': 'mouseReleased', 'x': px, 'y': py, 'button': 'middle', 'buttons': 0, 'clickCount': 1})
    time.sleep(0.08)
    unzoomed = self.frame_eval(c, 'Probe370', "({ mid: window.__midDown, aux: window.__aux })")
    self.assertEqual(len(unzoomed['mid']), 1, unzoomed)
    self.assertFalse(unzoomed['mid'][0]['prevented'], unzoomed)
    self.assertEqual(unzoomed['aux'], 1, unzoomed)

    # 2. Zoom to ~2x around iframe center; middle-drag inside iframe suppresses autoscroll and pans monotonically.
    fx, fy = self._center(c, card_sel + ' iframe')
    self._arm_alt(c)
    self._wheel(c, fx, fy, dy=-180, count=2, modifiers=1)
    c.wait_for("viewportScale() > 1.7", timeout=6)
    self._disarm_alt(c)

    px, py = self._frame_point(c, mid, '#pan-zone')
    st0 = c.eval("LyraViewportZoom.getActiveState()")
    self.frame_eval(c, 'Probe370', "window.__midDown = []; window.__aux = 0; window.__actAux = 0; window.__actUp = 0; window.__zoneAux = 0; window.__zoneUp = 0; true")
    # Drag toward top-left -> tx and ty should decrease monotonically (or stay clamped at minX/minY).
    drag_dx = -108 if st0['tx'] > -500 else 108
    drag_dy = -72 if st0['ty'] > -400 else 72
    samples = self._middle_drag(c, px, py, drag_dx, drag_dy, steps=6, release=False)
    self.assertTrue(c.eval("document.body.classList.contains('is-viewport-panning')"))
    dbg = (c.eval(f"document.querySelector({k}).className"), px, py, st0, samples, self.frame_eval(c, 'Probe370', "window.__midDown"))
    self.assertTrue(c.eval(f"document.querySelector({k}).classList.contains('is-lw-panning')"), dbg)
    self.assertEqual(c.eval(f"getComputedStyle(document.querySelector({json.dumps(card_sel + ' iframe')})).pointerEvents"), 'auto')
    self.assertTrue(self.frame_eval(c, 'Probe370', "document.documentElement.classList.contains('lw-panning')"))

    # Release and verify monotonic deltas (zero feedback jitter), autoscroll prevented, auxclick suppressed, and 2D settle.
    c.send('Input.dispatchMouseEvent', {'type': 'mouseReleased', 'x': px + drag_dx, 'y': py + drag_dy, 'button': 'middle', 'buttons': 0, 'clickCount': 1})
    c.wait_for(f"!document.body.classList.contains('is-viewport-panning') && !document.querySelector({k}).classList.contains('is-lw-panning')", timeout=3)
    self.assertFalse(self.frame_eval(c, 'Probe370', "document.documentElement.classList.contains('lw-panning')"))
    st1 = c.eval("LyraViewportZoom.getActiveState()")
    self.assertAlmostEqual(st1['tx'] - st0['tx'], drag_dx, delta=4, msg=(st0, st1, samples))
    self.assertAlmostEqual(st1['ty'] - st0['ty'], drag_dy, delta=4, msg=(st0, st1, samples))
    xs = [s['tx'] for s in samples]
    ys = [s['ty'] for s in samples]
    if drag_dx < 0:
      self.assertTrue(all(xs[i] >= xs[i + 1] - 0.5 for i in range(len(xs) - 1)), samples)
    else:
      self.assertTrue(all(xs[i] <= xs[i + 1] + 0.5 for i in range(len(xs) - 1)), samples)
    if drag_dy < 0:
      self.assertTrue(all(ys[i] >= ys[i + 1] - 0.5 for i in range(len(ys) - 1)), samples)
    else:
      self.assertTrue(all(ys[i] <= ys[i + 1] + 0.5 for i in range(len(ys) - 1)), samples)
    zoomed_ev = self.frame_eval(c, 'Probe370', "({ mid: window.__midDown, aux: window.__aux, zoneAux: window.__zoneAux })")
    self.assertTrue(zoomed_ev['mid'] and zoomed_ev['mid'][0]['prevented'], zoomed_ev)
    self.assertEqual(zoomed_ev['aux'], 0, zoomed_ev)
    self.assertEqual(zoomed_ev['zoneAux'], 0, zoomed_ev)
    time.sleep(0.18)
    self.assertTrue(c.eval("$('main').style.transform.startsWith('translate(')"))

    # 3. Stationary (0,0) and under-threshold (2,1)px middle-clicks while zoomed hit target directly without capture.
    def reset_counters():
      self.frame_eval(c, 'Probe370', "window.__midDown = []; window.__aux = 0; window.__actAux = 0; window.__actUp = 0; window.__zoneAux = 0; window.__zoneUp = 0; true")

    def mid_click_delta(sel, dx, dy):
      px0, py0 = self._frame_point(c, mid, sel)
      reset_counters()
      c.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': px0, 'y': py0, 'button': 'none', 'buttons': 0})
      c.send('Input.dispatchMouseEvent', {'type': 'mousePressed', 'x': px0, 'y': py0, 'button': 'middle', 'buttons': 4, 'clickCount': 1})
      if dx or dy:
        c.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': px0 + dx, 'y': py0 + dy, 'button': 'middle', 'buttons': 4})
      c.send('Input.dispatchMouseEvent', {'type': 'mouseReleased', 'x': px0 + dx, 'y': py0 + dy, 'button': 'middle', 'buttons': 0, 'clickCount': 1})
      time.sleep(0.08)
      self.assertFalse(c.eval("document.body.classList.contains('is-viewport-panning')"))
      return self.frame_eval(c, 'Probe370', "({ aux: window.__aux, actAux: window.__actAux, actUp: window.__actUp, zoneAux: window.__zoneAux, zoneUp: window.__zoneUp })")

    self.assertEqual(mid_click_delta('#act', 0, 0), {'aux': 1, 'actAux': 1, 'actUp': 1, 'zoneAux': 0, 'zoneUp': 0})
    self.assertEqual(mid_click_delta('#act', 2, 1), {'aux': 1, 'actAux': 1, 'actUp': 1, 'zoneAux': 0, 'zoneUp': 0})
    self.assertEqual(mid_click_delta('#pan-zone', 2, 1), {'aux': 1, 'actAux': 0, 'actUp': 0, 'zoneAux': 1, 'zoneUp': 1})

    # Moved drag starting directly on #act suppresses #act's own auxclick and window auxclick.
    ax, ay = self._frame_point(c, mid, '#act')
    st_act = c.eval("LyraViewportZoom.getActiveState()")
    act_dx = -60 if st_act['tx'] > -400 else 60
    act_dy = -40 if st_act['ty'] > -300 else 40
    reset_counters()
    self._middle_drag(c, ax, ay, act_dx, act_dy, steps=4, release=True)
    c.wait_for("!document.body.classList.contains('is-viewport-panning')", timeout=3)
    self.assertEqual(self.frame_eval(c, 'Probe370', "({ aux: window.__aux, actAux: window.__actAux })"), {'aux': 0, 'actAux': 0})

    # 4. Untrusted synthetic middle pointerdown inside iframe is ignored.
    st_syn = c.eval("LyraViewportZoom.getActiveState()")
    self.frame_eval(c, 'Probe370', """(() => {
      window.dispatchEvent(new PointerEvent('pointerdown', { button: 1, buttons: 4, pointerType: 'mouse', screenX: 200, screenY: 200, bubbles: true, cancelable: true }));
      window.dispatchEvent(new PointerEvent('pointermove', { button: 1, buttons: 4, pointerType: 'mouse', screenX: 280, screenY: 260, bubbles: true, cancelable: true }));
      return true;
    })()""")
    time.sleep(0.06)
    self.assertFalse(c.eval("document.body.classList.contains('is-viewport-panning')"))
    self.assertEqual(c.eval("LyraViewportZoom.getActiveState()"), st_syn)

    # 5. Ordinary left-click button inside zoomed iframe still works, and Space+left-drag over iframe still pans.
    bx, by = self._frame_point(c, mid, '#act')
    c.send('Input.dispatchMouseEvent', {'type': 'mousePressed', 'x': bx, 'y': by, 'button': 'left', 'buttons': 1, 'clickCount': 1})
    c.send('Input.dispatchMouseEvent', {'type': 'mouseReleased', 'x': bx, 'y': by, 'button': 'left', 'buttons': 0, 'clickCount': 1})
    deadline = time.time() + 2
    while self.frame_eval(c, 'Probe370', "window.__clicks") < 1 and time.time() < deadline:
      time.sleep(0.05)
    self.assertEqual(self.frame_eval(c, 'Probe370', "window.__clicks"), 1)

    c.eval("document.getElementById('messages').focus({ preventScroll: true }), true")
    st_sp0 = c.eval("LyraViewportZoom.getActiveState()")
    _key(c, 'rawKeyDown', ' ', 'Space', 32)
    c.wait_for("document.body.classList.contains('is-viewport-pan-ready')", timeout=3)
    fx, fy = self._center(c, card_sel + ' iframe')
    self.drag(c, fx, fy, 40, 30)
    _key(c, 'keyUp', ' ', 'Space', 32)
    c.wait_for("!document.body.classList.contains('is-viewport-pan-ready') && !document.body.classList.contains('is-viewport-panning')", timeout=3)
    st_sp1 = c.eval("LyraViewportZoom.getActiveState()")
    self.assertNotEqual((st_sp1['tx'], st_sp1['ty']), (st_sp0['tx'], st_sp0['ty']))
    self.clean(c)

  def test_full_view_zoomed_middle_drag_inside_iframe_and_escape_cancel(self):
    mid = self.probe()['id']
    c = self.page()
    self.open_conv(c)
    self.show(c, mid)
    self.ready(c, mid)
    c.wait_for("!!window.LyraViewportZoom", timeout=8)
    card_sel = self.card(mid)
    k = json.dumps(card_sel)

    self.click(c, card_sel + ' .lw-tool[aria-label="Open full view"]')
    c.wait_for(f"document.querySelector({k}).matches('.is-expanded:popover-open')", timeout=4)
    fx, fy = self._center(c, card_sel + ' iframe')
    self._arm_alt(c)
    self._wheel(c, fx, fy, dy=-180, count=2, modifiers=1)
    c.wait_for("viewportScale() > 1.7", timeout=6)
    self._disarm_alt(c)

    px, py = self._frame_point(c, mid, '#pan-zone')
    st0 = c.eval("LyraViewportZoom.getActiveState()")
    drag_dx = -96 if st0['tx'] > -500 else 96
    drag_dy = -60 if st0['ty'] > -350 else 60
    self.frame_eval(c, 'Probe370', "window.__midDown = []; window.__aux = 0; window.__actAux = 0; window.__actUp = 0; window.__zoneAux = 0; window.__zoneUp = 0; true")
    samples = self._middle_drag(c, px, py, drag_dx, drag_dy, steps=6, release=True)
    c.wait_for(f"!document.body.classList.contains('is-viewport-panning') && !document.querySelector({k}).classList.contains('is-lw-panning')", timeout=3)
    st1 = c.eval("LyraViewportZoom.getActiveState()")
    self.assertAlmostEqual(st1['tx'] - st0['tx'], drag_dx, delta=4, msg=(st0, st1, samples))
    self.assertAlmostEqual(st1['ty'] - st0['ty'], drag_dy, delta=4, msg=(st0, st1, samples))
    self.assertTrue(self.frame_eval(c, 'Probe370', "window.__midDown[0]?.prevented === true && window.__aux === 0"))

    # Start middle-drag inside expanded iframe and press Escape (collapseFull) mid-drag -> clean cancellation.
    px, py = self._frame_point(c, mid, '#pan-zone')
    self._middle_drag(c, px, py, 36, 24, steps=3, release=False)
    self.assertTrue(c.eval("document.body.classList.contains('is-viewport-panning')"))
    self.assertTrue(c.eval(f"document.querySelector({k}).classList.contains('is-lw-panning')"))
    self.key(c, 'Escape', 27)
    c.wait_for(f"!document.querySelector({k}).classList.contains('is-expanded')", timeout=4)
    c.wait_for("!document.body.classList.contains('is-viewport-panning')", timeout=3)
    self.assertFalse(c.eval(f"document.querySelector({k}).classList.contains('is-lw-panning')"))
    self.assertFalse(self.frame_eval(c, 'Probe370', "document.documentElement.classList.contains('lw-panning')"))
    self.assertEqual(c.eval(f"(() => {{ const s = document.querySelector({k}).style; return [s.transform, s.transformOrigin]; }})()"), ['', ''])
    c.send('Input.dispatchMouseEvent', {'type': 'mouseReleased', 'x': px + 36, 'y': py + 24, 'button': 'middle', 'buttons': 0, 'clickCount': 1})
    self.clean(c)

  def test_floating_widget_cold_and_warm_zoom_pan_drag_resize_and_dock(self):
    mid = self.probe()['id']
    card_sel = self.card(mid)
    k = json.dumps(card_sel)

    # 1. Cold first-wheel zoom over desktop floating widget (saveData: true, viewport-zoom.js not loaded yet).
    c = self.page(save_data=True)
    self.open_conv(c)
    self.show(c, mid)
    self.ready(c, mid)
    self.assertTrue(c.eval("!window.LyraViewportZoom"))

    self.click(c, card_sel + ' .lw-tool[aria-label="Float widget"]')
    c.wait_for(f"document.querySelector({k}).matches('.is-floating.is-staged')", timeout=4)
    self.click_frame(c, mid, dx=40, dy=22)
    c.wait_for(f"document.activeElement === document.querySelector({json.dumps(card_sel + ' iframe')})", timeout=4)
    self._arm_alt(c)
    fx, fy = self._center(c, card_sel + ' iframe')
    self._wheel(c, fx, fy, dy=-180, count=1, modifiers=1)
    c.wait_for("!!window.LyraViewportZoom && viewportScale() > 1.2", timeout=8)
    self._disarm_alt(c)
    c.wait_for(f"getComputedStyle($('main')).transform !== 'none' && getComputedStyle(document.querySelector({k})).transform === 'none'", timeout=4)
    ratio = c.eval(f"(() => {{ const card = document.querySelector({k}); return card.getBoundingClientRect().width / card.offsetWidth; }})()")
    self.assertAlmostEqual(ratio, c.eval("viewportScale()"), delta=0.03)

    # Alt+0 while focus is inside floating iframe resets zoom to 100% and clears transform.
    _key(c, 'rawKeyDown', 'Alt', 'AltLeft', 18, modifiers=1)
    c.wait_for("document.documentElement.classList.contains('lw-zoom-armed')", timeout=3)
    _key(c, 'keyDown', '\u00ba' if IS_MAC else '0', 'Digit0', 48, modifiers=1)
    _key(c, 'keyUp', '\u00ba' if IS_MAC else '0', 'Digit0', 48, modifiers=1)
    _key(c, 'keyUp', 'Alt', 'AltLeft', 18, modifiers=0)
    c.wait_for("viewportScale() === 1 && $('zoom-hud').hidden", timeout=4)
    self.assertEqual(c.eval(f"(() => {{ const s = document.querySelector({k}).style; return [s.transform, s.transformOrigin]; }})()"), ['', ''])

    # 2. Warm Alt+wheel zoom over floating widget to ~1.7x; HUD stays clickable above floating popover.
    hx, hy = self._center(c, card_sel + ' .lw-head')
    self._arm_alt(c)
    self._wheel(c, hx, hy, dy=-140, count=2, modifiers=1)
    c.wait_for("viewportScale() > 1.4 && viewportScale() < 2.2", timeout=6)
    self._disarm_alt(c)
    hud_hit = c.eval("""(() => {
      const r = $('zoom-hud-reset').getBoundingClientRect();
      const el = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
      return !!(el && (el === $('zoom-hud-reset') || $('zoom-hud').contains(el)));
    })()""")
    self.assertTrue(hud_hit, 'HUD must remain clickable above floating widget')

    # Move float near center so title bar, grip, and iframe all remain inside viewport.
    r_pre = c.eval(f"(() => {{ const r = document.querySelector({k}).getBoundingClientRect(); return [r.left, r.top, r.width, r.height]; }})()")
    self.drag(c, r_pre[0] + 60, r_pre[1] + 18, 520 - r_pre[0], 180 - r_pre[1])

    # 3. Middle-drag inside zoomed floating iframe pans viewport without moving float style.left/top.
    style_before = c.eval(f"(() => {{ const s = document.querySelector({k}).style; return [s.left, s.top, s.width, s.height]; }})()")
    st0 = c.eval("LyraViewportZoom.getActiveState()")
    px, py = self._frame_point(c, mid, '#pan-zone')
    drag_dx = -72 if st0['tx'] > -350 else 72
    drag_dy = -48 if st0['ty'] > -250 else 48
    self.frame_eval(c, 'Probe370', "window.__midDown = []; window.__aux = 0; window.__actAux = 0; window.__actUp = 0; window.__zoneAux = 0; window.__zoneUp = 0; true")
    samples = self._middle_drag(c, px, py, drag_dx, drag_dy, steps=5, release=True)
    c.wait_for("!document.body.classList.contains('is-viewport-panning')", timeout=3)
    st1 = c.eval("LyraViewportZoom.getActiveState()")
    self.assertAlmostEqual(st1['tx'] - st0['tx'], drag_dx, delta=4, msg=(st0, st1, drag_dx, drag_dy, samples))
    self.assertAlmostEqual(st1['ty'] - st0['ty'], drag_dy, delta=4, msg=(st0, st1, drag_dx, drag_dy, samples))
    self.assertEqual(c.eval(f"(() => {{ const s = document.querySelector({k}).style; return [s.left, s.top, s.width, s.height]; }})()"), style_before)
    self.assertTrue(self.frame_eval(c, 'Probe370', "window.__midDown[0]?.prevented === true && window.__aux === 0"))

    # 4. Space+left-drag on float title bar, resize grip, and iframe pans viewport WITHOUT moving or resizing float.
    for label, sel, off_xy, delta_xy in [
      ('titlebar', card_sel + ' .lw-head', (80, 18), (36, 28)),
      ('grip', card_sel + ' .lw-grip', (9, 9), (-36, -28)),
      ('iframe', card_sel + ' iframe', None, (36, 24)),
    ]:
      c.eval("document.getElementById('messages').focus({ preventScroll: true }), true")
      style_sp = c.eval(f"(() => {{ const s = document.querySelector({k}).style; return [s.left, s.top, s.width, s.height]; }})()")
      st_sp0 = c.eval("LyraViewportZoom.getActiveState()")
      if off_xy is None:
        sx, sy = self._center(c, sel)
      else:
        rect = c.eval(f"(() => {{ const r = document.querySelector({json.dumps(sel)}).getBoundingClientRect(); return [r.left, r.top]; }})()")
        sx, sy = rect[0] + off_xy[0], rect[1] + off_xy[1]
      _key(c, 'rawKeyDown', ' ', 'Space', 32)
      c.wait_for("document.body.classList.contains('is-viewport-pan-ready')", timeout=3)
      self.drag(c, sx, sy, delta_xy[0], delta_xy[1])
      _key(c, 'keyUp', ' ', 'Space', 32)
      c.wait_for("!document.body.classList.contains('is-viewport-pan-ready') && !document.body.classList.contains('is-viewport-panning')", timeout=3)
      st_sp1 = c.eval("LyraViewportZoom.getActiveState()")
      self.assertNotEqual((st_sp1['tx'], st_sp1['ty']), (st_sp0['tx'], st_sp0['ty']), f'{label} should pan viewport')
      self.assertEqual(c.eval(f"(() => {{ const s = document.querySelector({k}).style; return [s.left, s.top, s.width, s.height]; }})()"), style_sp, f'{label} must not move/resize float')

    # 5. Ordinary left-click title-bar drag & corner resize track 1:1 in screen pixels while zoomed.
    r0 = c.eval(f"(() => {{ const r = document.querySelector({k}).getBoundingClientRect(); return [r.left, r.top, r.width, r.height]; }})()")
    self.drag(c, r0[0] + 70, r0[1] + 18, -90, -50)
    r1 = c.eval(f"(() => {{ const r = document.querySelector({k}).getBoundingClientRect(); return [r.left, r.top, r.width, r.height]; }})()")
    self.assertAlmostEqual(r1[0] - r0[0], -90, delta=4, msg=(r0, r1))
    self.assertAlmostEqual(r1[1] - r0[1], -50, delta=4, msg=(r0, r1))

    gx, gy = self._center(c, card_sel + ' .lw-grip')
    self.drag(c, gx, gy, 60, 48)
    r2 = c.eval(f"(() => {{ const r = document.querySelector({k}).getBoundingClientRect(); return [r.left, r.top, r.width, r.height]; }})()")
    self.assertAlmostEqual(r2[2] - r1[2], 60, delta=4, msg=(r1, r2))
    self.assertAlmostEqual(r2[3] - r1[3], 48, delta=4, msg=(r1, r2))

    # 6. dock() while zoomed clears transform/transformOrigin and restores inline behavior (including middle-drag pan).
    self.click(c, card_sel + ' .lw-tool[aria-label="Dock widget"]')
    c.wait_for(f"!document.querySelector({k}).matches('.is-floating')", timeout=4)
    self.assertEqual(c.eval(f"(() => {{ const s = document.querySelector({k}).style; return [s.transform, s.transformOrigin]; }})()"), ['', ''])
    self.assertGreater(c.eval("viewportScale()"), 1.3)
    self.clean(c)

  def test_phone_dock_remains_dormant_and_unscaled(self):
    mid = self.probe()['id']
    c = self.page(390, 844, mobile=True)
    self.open_conv(c)
    self.show(c, mid)
    self.ready(c, mid)
    card_sel = self.card(mid)
    self.click(c, card_sel + ' .lw-tool[aria-label="Dock at the top"]')
    c.wait_for(f"document.querySelector({json.dumps(card_sel)}).matches('.is-floating.is-dock.is-staged')", timeout=3)
    _key(c, 'rawKeyDown', 'Alt', 'AltLeft', 18, modifiers=1)
    fx, fy = self._center(c, card_sel + ' iframe')
    self._wheel(c, fx, fy, dy=-180, count=2, modifiers=1)
    time.sleep(0.12)
    _key(c, 'keyUp', 'Alt', 'AltLeft', 18, modifiers=0)
    self.assertEqual(c.eval("viewportScale()"), 1)
    self.assertFalse(c.eval("document.documentElement.classList.contains('lw-zoom-armed')"))
    self.assertEqual(c.eval(f"getComputedStyle(document.querySelector({json.dumps(card_sel)})).transform"), 'none')
    self.clean(c)

  def test_excluded_modal_mid_pan_cancels_immediately_without_resume(self):
    mid = self.probe()['id']
    c = self.page()
    self.open_conv(c)
    self.show(c, mid)
    self.ready(c, mid)
    self._sync_hit(c)
    c.wait_for("!!window.LyraViewportZoom", timeout=8)
    c.eval("MOD.lazy.load('imgpop').then(() => true)")
    c.wait_for("!!window.LyraImgPop", timeout=6)
    card_sel = self.card(mid)
    k = json.dumps(card_sel)

    fx, fy = self._center(c, card_sel + ' iframe')
    self._arm_alt(c)
    self._wheel(c, fx, fy, dy=-160, count=2, modifiers=1)
    c.wait_for("viewportScale() > 1.5", timeout=6)
    self._disarm_alt(c)

    def run_modal_case(open_js, close_js):
      self._sync_hit(c)
      px, py = self._frame_point(c, mid, '#pan-zone')
      st0 = c.eval("LyraViewportZoom.getActiveState()")
      dx = -48 if st0['tx'] > -350 else 48
      dy = -36 if st0['ty'] > -250 else 36
      self.frame_eval(c, 'Probe370', "window.__aux = 0; window.__actAux = 0; true")
      self._middle_drag(c, px, py, dx, dy, steps=4, release=False)
      self.assertTrue(c.eval("document.body.classList.contains('is-viewport-panning')"))
      self.assertTrue(c.eval(f"document.querySelector({k}).classList.contains('is-lw-panning')"))
      self.assertTrue(self.frame_eval(c, 'Probe370', "document.documentElement.classList.contains('lw-panning')"))

      c.eval(open_js)
      c.wait_for(f"!document.body.classList.contains('is-viewport-panning') && !document.querySelector({k}).classList.contains('is-lw-panning')", timeout=3)
      deadline = time.time() + 2
      while self.frame_eval(c, 'Probe370', "document.documentElement.classList.contains('lw-panning')") and time.time() < deadline:
        time.sleep(0.03)
      self.assertFalse(self.frame_eval(c, 'Probe370', "document.documentElement.classList.contains('lw-panning')"))

      # Close modal while middle button remains held -> further moves MUST NOT resume panning.
      c.eval(close_js)
      self._sync_hit(c)
      st_closed = c.eval("LyraViewportZoom.getActiveState()")
      c.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': px + dx + 40, 'y': py + dy + 30, 'button': 'middle', 'buttons': 4})
      self._sync_hit(c)
      self.assertFalse(c.eval("document.body.classList.contains('is-viewport-panning')"))
      self.assertFalse(self.frame_eval(c, 'Probe370', "document.documentElement.classList.contains('lw-panning')"))
      self.assertEqual(c.eval("LyraViewportZoom.getActiveState()"), st_closed)

      # Delayed release (> 500ms) over #act suppresses auxclick, and next fresh middle-click fires on #act.
      time.sleep(0.55)
      ax, ay = self._frame_point(c, mid, '#act')
      c.send('Input.dispatchMouseEvent', {'type': 'mouseReleased', 'x': ax, 'y': ay, 'button': 'middle', 'buttons': 0, 'clickCount': 1})
      time.sleep(0.08)
      self.assertEqual(self.frame_eval(c, 'Probe370', "({ aux: window.__aux, actAux: window.__actAux })"), {'aux': 0, 'actAux': 0})

      self.frame_eval(c, 'Probe370', "window.__aux = 0; window.__actAux = 0; true")
      c.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': ax, 'y': ay, 'button': 'none', 'buttons': 0})
      c.send('Input.dispatchMouseEvent', {'type': 'mousePressed', 'x': ax, 'y': ay, 'button': 'middle', 'buttons': 4, 'clickCount': 1})
      c.send('Input.dispatchMouseEvent', {'type': 'mouseReleased', 'x': ax, 'y': ay, 'button': 'middle', 'buttons': 0, 'clickCount': 1})
      time.sleep(0.08)
      self.assertEqual(self.frame_eval(c, 'Probe370', "window.__actAux"), 1)

    run_modal_case(
      "(() => { const d = document.createElement('dialog'); d.id = 't370-gantt'; d.className = 'is-gantt'; document.body.appendChild(d); d.showModal(); return true; })()",
      "(() => { const d = document.getElementById('t370-gantt'); if (d) { d.close(); d.remove(); } return true; })()",
    )
    run_modal_case(
      "window.LyraImgPop.open('/static/favicon.svg', { alt: 'T370 modal cancel' }); true",
      "window.LyraImgPop.close(); true",
    )
    self.clean(c)

  def test_cancelled_moved_drag_suppresses_delayed_release_auxclick_across_alt0_dock_and_blur(self):
    mid = self.probe()['id']
    c = self.page()
    self.open_conv(c)
    self.show(c, mid)
    self.ready(c, mid)
    self._sync_hit(c)
    c.wait_for("!!window.LyraViewportZoom", timeout=8)
    card_sel = self.card(mid)
    k = json.dumps(card_sel)

    def zoom_over_card():
      fx, fy = self._center(c, card_sel + ' iframe')
      self._arm_alt(c)
      self._wheel(c, fx, fy, dy=-160, count=2, modifiers=1)
      c.wait_for("viewportScale() > 1.5", timeout=6)
      self._disarm_alt(c)

    def start_moved_from_act():
      ax, ay = self._frame_point(c, mid, '#act')
      st0 = c.eval("LyraViewportZoom.getActiveState()")
      dx = -48 if st0['tx'] > -350 else 48
      dy = -32 if st0['ty'] > -250 else 32
      self.frame_eval(c, 'Probe370', "window.__aux = 0; window.__actAux = 0; true")
      self._middle_drag(c, ax, ay, dx, dy, steps=4, release=False)
      self.assertTrue(c.eval("document.body.classList.contains('is-viewport-panning')"))
      self.assertTrue(c.eval(f"document.querySelector({k}).classList.contains('is-lw-panning')"))
      self.assertTrue(self.frame_eval(c, 'Probe370', "document.documentElement.classList.contains('lw-panning')"))

    def assert_cancelled_and_delayed_release(label):
      c.wait_for(f"!document.body.classList.contains('is-viewport-panning') && !document.querySelector({k}).classList.contains('is-lw-panning')", timeout=3)
      deadline = time.time() + 2
      while self.frame_eval(c, 'Probe370', "document.documentElement.classList.contains('lw-panning')") and time.time() < deadline:
        time.sleep(0.03)
      self.assertFalse(self.frame_eval(c, 'Probe370', "document.documentElement.classList.contains('lw-panning')"), label)
      self._sync_hit(c)
      time.sleep(0.55)
      rx, ry = self._frame_point(c, mid, '#act')
      c.send('Input.dispatchMouseEvent', {'type': 'mouseReleased', 'x': rx, 'y': ry, 'button': 'middle', 'buttons': 0, 'clickCount': 1})
      time.sleep(0.08)
      got = self.frame_eval(c, 'Probe370', "({ aux: window.__aux, actAux: window.__actAux })")
      self.assertEqual(got, {'aux': 0, 'actAux': 0}, (label, got))
      # Immediately following fresh middle-click must fire auxclick on #act.
      self.frame_eval(c, 'Probe370', "window.__aux = 0; window.__actAux = 0; true")
      c.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': rx, 'y': ry, 'button': 'none', 'buttons': 0})
      c.send('Input.dispatchMouseEvent', {'type': 'mousePressed', 'x': rx, 'y': ry, 'button': 'middle', 'buttons': 4, 'clickCount': 1})
      c.send('Input.dispatchMouseEvent', {'type': 'mouseReleased', 'x': rx, 'y': ry, 'button': 'middle', 'buttons': 0, 'clickCount': 1})
      time.sleep(0.08)
      self.assertEqual(self.frame_eval(c, 'Probe370', "window.__actAux"), 1, label)

    # 1. Alt+0 cancel on zoomed inline widget.
    zoom_over_card()
    start_moved_from_act()
    _key(c, 'rawKeyDown', 'Alt', 'AltLeft', 18, modifiers=1)
    _key(c, 'keyDown', '\u00ba' if IS_MAC else '0', 'Digit0', 48, modifiers=1)
    _key(c, 'keyUp', '\u00ba' if IS_MAC else '0', 'Digit0', 48, modifiers=1)
    _key(c, 'keyUp', 'Alt', 'AltLeft', 18, modifiers=0)
    c.wait_for("viewportScale() === 1", timeout=4)
    assert_cancelled_and_delayed_release('alt0')

    # 2. dock() cancel on zoomed floating widget.
    self.click(c, card_sel + ' .lw-tool[aria-label="Float widget"]')
    c.wait_for(f"document.querySelector({k}).matches('.is-floating.is-staged')", timeout=4)
    zoom_over_card()
    r_pre = c.eval(f"(() => {{ const r = document.querySelector({k}).getBoundingClientRect(); return [r.left, r.top]; }})()")
    self.drag(c, r_pre[0] + 60, r_pre[1] + 18, 500 - r_pre[0], 180 - r_pre[1])
    self._sync_hit(c)
    start_moved_from_act()
    dock_sel = json.dumps(card_sel + ' .lw-tool[aria-label="Dock widget"]')
    c.eval(f"document.querySelector({dock_sel}).click(); true")
    c.wait_for(f"!document.querySelector({k}).matches('.is-floating')", timeout=4)
    assert_cancelled_and_delayed_release('dock')

    # 3. blur cancel on zoomed inline widget.
    self._sync_hit(c)
    start_moved_from_act()
    self.frame_eval(c, 'Probe370', "window.dispatchEvent(new Event('blur')); true")
    assert_cancelled_and_delayed_release('blur')
    self.clean(c)

  def test_cross_edge_middle_press_and_exit_to_board_does_not_strand_pan_or_wheel(self):
    # Seed enough messages so #messages scrolls vertically after exiting the iframe.
    filler = '\n'.join(f'edge pad {k}' for k in range(4))
    for i in range(18):
      self.home.agents['gem'].call('POST', f'/api/v1/conversations/{self.conv}/messages', {'body': f'lead370 {i}\n{filler}'})
    mid = self.probe()['id']
    for i in range(10):
      self.home.agents['gem'].call('POST', f'/api/v1/conversations/{self.conv}/messages', {'body': f'tail370 {i}\n{filler}'})

    c = self.page()
    self.open_conv(c)
    self.show(c, mid)
    self.ready(c, mid)
    self._sync_hit(c)
    c.wait_for("!!window.LyraViewportZoom", timeout=8)
    card_sel = self.card(mid)
    fsel = json.dumps(card_sel + ' iframe')
    k = json.dumps(card_sel)

    # Zoom ~1.7x anchored slightly left of the iframe so both the iframe left edge and open #messages board stay on-screen.
    ir0 = c.eval(f"(() => {{ const r = document.querySelector({fsel}).getBoundingClientRect(); return [r.left, r.top, r.width, r.height]; }})()")
    anchor_x = max(240, ir0[0] - 120)
    anchor_y = min(700, max(200, ir0[1] + ir0[3] / 2))
    self._arm_alt(c)
    self._wheel(c, anchor_x, anchor_y, dy=-140, count=2, modifiers=1)
    c.wait_for("viewportScale() > 1.4 && viewportScale() < 2.2", timeout=6)
    self._disarm_alt(c)
    self._sync_hit(c)

    def ensure_left_edge_visible():
      # Pan via Space+drag if needed so iframe left edge has >= 60px of #messages visible to its left.
      for _ in range(4):
        info = c.eval(f"(() => {{ const r = document.querySelector({fsel}).getBoundingClientRect(); const m = $('messages').getBoundingClientRect(); return {{ ir: [r.left, r.top, r.width, r.height], ml: m.left, mr: m.right, mt: m.top, mb: m.bottom }}; }})()")
        ir = info['ir']
        if ir[0] >= info['ml'] + 60 and ir[0] <= 1200 and ir[1] >= 80 and ir[1] + ir[3] <= 860:
          return info
        c.eval("document.getElementById('messages').focus({ preventScroll: true }), true")
        dx = 160 if ir[0] < info['ml'] + 60 else (-160 if ir[0] > 1200 else 0)
        dy = 120 if ir[1] < 80 else (-120 if ir[1] + ir[3] > 860 else 0)
        _key(c, 'rawKeyDown', ' ', 'Space', 32)
        c.wait_for("document.body.classList.contains('is-viewport-pan-ready')", timeout=3)
        self.drag(c, 500, 400, dx, dy)
        _key(c, 'keyUp', ' ', 'Space', 32)
        c.wait_for("!document.body.classList.contains('is-viewport-pan-ready') && !document.body.classList.contains('is-viewport-panning')", timeout=3)
        self._sync_hit(c)
      return c.eval(f"(() => {{ const r = document.querySelector({fsel}).getBoundingClientRect(); const m = $('messages').getBoundingClientRect(); return {{ ir: [r.left, r.top, r.width, r.height], ml: m.left, mr: m.right, mt: m.top, mb: m.bottom }}; }})()")

    def recenter_card():
      c.eval(f"document.querySelector({k}).scrollIntoView({{ block: 'center', behavior: 'instant' }}); true")
      self._sync_hit(c)

    def assert_board_wheel_and_space_wheel_ok(label):
      self.assertFalse(c.eval("document.body.classList.contains('is-viewport-panning')"), label)
      self.assertFalse(c.eval(f"document.querySelector({k}).classList.contains('is-lw-panning')"), label)
      self.assertFalse(self.frame_eval(c, 'Probe370', "document.documentElement.classList.contains('lw-panning')"), label)
      info = ensure_left_edge_visible()
      ir = info['ir']
      bx = max(info['ml'] + 16, ir[0] - 40)
      by = min(min(660, info['mb'] - 40), max(max(140, info['mt'] + 40), ir[1] + ir[3] / 2))
      hit_in_msgs = c.eval(f"(() => {{ const e = document.elementFromPoint({bx}, {by}); return !!(e && $('messages').contains(e)); }})()")
      self.assertTrue(hit_in_msgs, (label, bx, by, info))
      # Pick a direction with scroll room.
      sc_info = c.eval("(() => { const m = $('messages'); return { top: m.scrollTop, max: m.scrollHeight - m.clientHeight }; })()")
      self.assertGreater(sc_info['max'], 80, (label, sc_info))
      wdy = -160 if sc_info['top'] > 40 else 160
      c.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': bx, 'y': by, 'button': 'none', 'buttons': 0})
      self._wheel(c, bx, by, dx=0, dy=wdy, count=2, modifiers=0)
      c.wait_for(f"$('messages').scrollTop !== {sc_info['top']}", timeout=4)

      # Verify Space+wheel still pans viewport cleanly too.
      c.eval("document.getElementById('messages').focus({ preventScroll: true }), true")
      st_before = c.eval("LyraViewportZoom.getActiveState()")
      sw_dx = -40 if st_before['tx'] > -300 else 40
      sw_dy = -40 if st_before['ty'] > -200 else 40
      _key(c, 'rawKeyDown', ' ', 'Space', 32)
      c.wait_for("document.body.classList.contains('is-viewport-pan-ready')", timeout=3)
      self._wheel(c, bx, by, dx=-sw_dx, dy=-sw_dy, count=2, modifiers=0)
      time.sleep(0.12)
      _key(c, 'keyUp', ' ', 'Space', 32)
      c.wait_for("!document.body.classList.contains('is-viewport-pan-ready') && !document.body.classList.contains('is-viewport-wheel-panning')", timeout=3)
      st_after = c.eval("LyraViewportZoom.getActiveState()")
      self.assertNotEqual((st_before['tx'], st_before['ty']), (st_after['tx'], st_after['ty']), (label, st_before, st_after))
      time.sleep(0.18)
      self._sync_hit(c)

    # Case A: press 2px inside left edge, move 4px left over board (<5px threshold), release over board.
    ir = ensure_left_edge_visible()['ir']
    sx, sy = ir[0] + 2, ir[1] + ir[3] / 2
    c.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': sx, 'y': sy, 'button': 'none', 'buttons': 0})
    c.send('Input.dispatchMouseEvent', {'type': 'mousePressed', 'x': sx, 'y': sy, 'button': 'middle', 'buttons': 4, 'clickCount': 1})
    c.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': sx - 4, 'y': sy, 'button': 'middle', 'buttons': 4})
    c.send('Input.dispatchMouseEvent', {'type': 'mouseReleased', 'x': sx - 4, 'y': sy, 'button': 'middle', 'buttons': 0, 'clickCount': 1})
    c.wait_for(f"!document.body.classList.contains('is-viewport-panning') && !document.querySelector({k}).classList.contains('is-lw-panning')", timeout=3)
    assert_board_wheel_and_space_wheel_ok('cross_edge_under_threshold')

    # Case B: press 2px inside left edge, drag 60px left over board, release over board.
    recenter_card()
    ir = ensure_left_edge_visible()['ir']
    sx, sy = ir[0] + 2, ir[1] + ir[3] / 2
    st_b0 = c.eval("LyraViewportZoom.getActiveState()")
    self._middle_drag(c, sx, sy, 60 if st_b0['tx'] < -100 else -60, 0, steps=4, release=True)
    c.wait_for(f"!document.body.classList.contains('is-viewport-panning') && !document.querySelector({k}).classList.contains('is-lw-panning')", timeout=3)
    st_b1 = c.eval("LyraViewportZoom.getActiveState()")
    self.assertNotEqual(st_b1['tx'], st_b0['tx'], (st_b0, st_b1))
    assert_board_wheel_and_space_wheel_ok('cross_edge_moved_drag')

    # Case C: pressed child element detaches mid-press (capture loss), move to board, release over board.
    self.frame_eval(c, 'Probe370', """(() => {
      const el = document.createElement('div');
      el.id = 'ephemeral-pad';
      el.style.cssText = 'position:fixed;left:0;top:0;width:48px;height:100%;z-index:99;background:transparent';
      el.addEventListener('pointerdown', () => { setTimeout(() => el.remove(), 0); }, { once: true });
      document.body.appendChild(el);
      return true;
    })()""")
    recenter_card()
    info_c = ensure_left_edge_visible()
    ir = info_c['ir']
    sx, sy = ir[0] + 4, ir[1] + ir[3] / 2
    c.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': sx, 'y': sy, 'button': 'none', 'buttons': 0})
    c.send('Input.dispatchMouseEvent', {'type': 'mousePressed', 'x': sx, 'y': sy, 'button': 'middle', 'buttons': 4, 'clickCount': 1})
    time.sleep(0.08)
    c.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': max(info_c['ml'] + 12, ir[0] - 24), 'y': sy, 'button': 'middle', 'buttons': 4})
    c.send('Input.dispatchMouseEvent', {'type': 'mouseReleased', 'x': max(info_c['ml'] + 12, ir[0] - 24), 'y': sy, 'button': 'middle', 'buttons': 0, 'clickCount': 1})
    c.wait_for(f"!document.body.classList.contains('is-viewport-panning') && !document.querySelector({k}).classList.contains('is-lw-panning')", timeout=3)
    assert_board_wheel_and_space_wheel_ok('capture_loss_detach')
    self.clean(c)


if __name__ == '__main__':
  unittest.main()
