"""Headless Chromium E2E tests for Task #364 (Widget Viewport Zoom):
- Modifier gate (html.lw-zoom-armed) & minimal private bridge (lw:zoom-arm, lw:zoom-reset), zero wheel listeners or public zoom API.
- Inline board-focus & iframe-focus Alt+wheel (+ macOS Cmd+wheel) zooming, Alt keyup suppression, Alt+0/Cmd+0 reset, and cold startup arm+replay.
- Ctrl+wheel untouched, invalid modifier combinations rejected, and plain wheel scrolls zoomed inline frame natively.
- Full View (.lw-card.is-expanded) transform-free centering, top-layer scaling (100%-300%), HUD repromotion, --lw-full-h & W.held unscaled height, openMore() anchoring, and clean inline return preserving iframe & draft.
- Float (.lw-card.is-floating) excluded at 100%, unscaled W.held/unload() height, unscaled composerTop() clamping, and 1:1 drag/resize under zoom.
- Space+drag & Space+wheel panning over inline frames via pointer-events gate; Space inside focused widget untouched.
- Untrusted synthetic bridge events ignored, port rate-limiting, and independent parent auto-disarm on pointermove/pointerdown/wheel/blur/modal/2s watchdog.
- Mobile 390x844 dormancy & phone dock compatibility.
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
import test_board_e2e as board  # noqa: E402  (module import: its TestCases do not run twice)
import test_task351_e2e as t351  # noqa: E402
import test_task356_e2e as t356  # noqa: E402
from cdp import Chrome  # noqa: E402

IS_MAC = sys.platform == 'darwin'
ZOOM_MOD = 4 if IS_MAC else 1

PROBE364 = """<!doctype html><html><head><title>Probe364</title></head><body style="margin:0">
<div id="app" style="height:var(--lw-full-h,auto);min-height:140px;display:flex;flex-direction:column;gap:6px;padding:6px">
  <div style="display:flex;gap:6px;align-items:center;flex:none">
    <button id="act" style="width:90px;height:32px">Focus</button>
    <input id="draft" aria-label="Draft" style="width:180px;height:28px" value="">
  </div>
  <div id="scroller" style="height:140px;overflow-y:auto;border:1px solid #999;flex:none">
    <div style="height:900px;padding:6px">Scroll content top<div style="height:820px"></div>Bottom</div>
  </div>
  <div style="flex:1"></div>
</div>
<script>
  window.__altKeyups = [];
  window.__altZeroKeydowns = [];
  window.__wheels = 0;
  window.addEventListener('keyup', (e) => {
    if (e.key === 'Alt') window.__altKeyups.push({ key: e.key, defaultPrevented: e.defaultPrevented });
  });
  window.addEventListener('keydown', (e) => {
    if (e.code === 'Digit0' && e.altKey) window.__altZeroKeydowns.push({ key: e.key, defaultPrevented: e.defaultPrevented });
  });
  window.addEventListener('wheel', () => { window.__wheels += 1; }, { passive: true });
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
class Task364E2ETests(unittest.TestCase):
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
  watch_loads = t356.Task356E2E.watch_loads
  same_frame = t356.Task356E2E.same_frame
  drag = t356.Task356E2E.drag

  def page(self, width=1440, height=900, theme='light', mobile=None):
    c = Chrome().open_page(width, height, mobile=(width < 960 if mobile is None else mobile))
    self.addCleanup(c.close)
    c.send('Emulation.setEmulatedMedia', {'features': [
      {'name': 'prefers-color-scheme', 'value': theme},
      {'name': 'prefers-reduced-motion', 'value': 'reduce'},
    ]})
    qa_shots._start(c, self.proxy.base)
    c.wait_for("!!S.board", timeout=12)
    return c

  def probe(self, html=PROBE364, title='Probe364', mode='live'):
    extra = {'public': {'n': 0}} if mode == 'live' else {}
    return self.send_widget('dario', html, mode, title=title, summary='Probe ready', height_hint=240, **extra)

  def _center(self, c, sel):
    return c.eval(f"(() => {{ const r = document.querySelector({json.dumps(sel)}).getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; }})()")

  def _wheel(self, c, x, y, dx=0, dy=-140, count=1, modifiers=0):
    c.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': x, 'y': y, 'modifiers': modifiers})
    for _ in range(count):
      c.send('Input.dispatchMouseEvent', {
        'type': 'mouseWheel', 'x': x, 'y': y, 'deltaX': dx, 'deltaY': dy, 'modifiers': modifiers,
      })

  def _arm_alt(self, c):
    _key(c, 'rawKeyDown', 'Alt', 'AltLeft', 18, modifiers=1)
    c.wait_for("document.documentElement.classList.contains('lw-zoom-armed')", timeout=3)

  def _disarm_alt(self, c):
    _key(c, 'keyUp', 'Alt', 'AltLeft', 18, modifiers=0)
    c.wait_for("!document.documentElement.classList.contains('lw-zoom-armed')", timeout=3)

  def _wait_height_settled(self, c, mid):
    sel = json.dumps(self.card(mid) + ' .lw-body')
    expected_h = self.frame_eval(
      c, 'Probe364',
      "new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(() => r(Math.ceil(document.documentElement.getBoundingClientRect().height)))))",
    )
    c.wait_for(f"""(async () => {{
      const b = document.querySelector({sel});
      if (!b) return false;
      const h1 = Math.round(b.offsetHeight);
      const sh = Math.round(parseFloat(b.style.height) || 0);
      if (Math.abs(h1 - {expected_h}) > 1 || Math.abs(sh - {expected_h}) > 1) return false;
      await new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
      return Math.round(b.offsetHeight) === h1;
    }})()""", timeout=4)

  # --- math & modifier matrix -------------------------------------------------------------------------------------

  def test_zoom_modifier_predicates_on_mac_and_non_mac(self):
    c = self.page()
    c.wait_for("!!window.LyraViewportZoom", timeout=8)
    out = c.eval("""(() => {
      const m = LyraViewportZoom.math;
      return {
        winAltWheel: m.isZoomModifierEvent({ altKey: true, metaKey: false, ctrlKey: false, shiftKey: false }, false),
        winCmdWheel: m.isZoomModifierEvent({ altKey: false, metaKey: true, ctrlKey: false, shiftKey: false }, false),
        macAltWheel: m.isZoomModifierEvent({ altKey: true, metaKey: false, ctrlKey: false, shiftKey: false }, true),
        macCmdWheel: m.isZoomModifierEvent({ altKey: false, metaKey: true, ctrlKey: false, shiftKey: false }, true),
        macBothWheel: m.isZoomModifierEvent({ altKey: true, metaKey: true, ctrlKey: false, shiftKey: false }, true),
        ctrlAltWheel: m.isZoomModifierEvent({ altKey: true, metaKey: false, ctrlKey: true, shiftKey: false }, false),
        shiftAltWheel: m.isZoomModifierEvent({ altKey: true, metaKey: false, ctrlKey: false, shiftKey: true }, false),
        winAltKey: m.isZoomArmKey({ key: 'Alt', altKey: true, metaKey: false, ctrlKey: false, shiftKey: false, isComposing: false }, false),
        winMetaKey: m.isZoomArmKey({ key: 'Meta', altKey: false, metaKey: true, ctrlKey: false, shiftKey: false, isComposing: false }, false),
        macAltKey: m.isZoomArmKey({ key: 'Alt', altKey: true, metaKey: false, ctrlKey: false, shiftKey: false, isComposing: false }, true),
        macMetaKey: m.isZoomArmKey({ key: 'Meta', altKey: false, metaKey: true, ctrlKey: false, shiftKey: false, isComposing: false }, true),
        macBothKey: m.isZoomArmKey({ key: 'Meta', altKey: true, metaKey: true, ctrlKey: false, shiftKey: false, isComposing: false }, true),
        compKey: m.isZoomArmKey({ key: 'Alt', altKey: true, metaKey: false, ctrlKey: false, shiftKey: false, isComposing: true }, false),
      };
    })()""")
    self.assertEqual(out, {
      'winAltWheel': True,
      'winCmdWheel': False,
      'macAltWheel': True,
      'macCmdWheel': True,
      'macBothWheel': False,
      'ctrlAltWheel': False,
      'shiftAltWheel': False,
      'winAltKey': True,
      'winMetaKey': False,
      'macAltKey': True,
      'macMetaKey': True,
      'macBothKey': False,
      'compKey': False,
    })
    self.clean(c)

  # --- inline zoom: board-focus, iframe-focus, Alt/Cmd, native scroll & reset --------------------------------------

  def test_inline_board_and_iframe_focus_zoom_reset_and_native_scroll(self):
    w = self.probe()
    mid = w['id']
    c = self.page()
    self.open_conv(c)
    self.show(c, mid)
    self.ready(c, mid)
    c.wait_for("!!window.LyraViewportZoom", timeout=8)

    # 1. Zero author-facing zoom API on LyraWidget.
    keys = self.frame_eval(c, 'Probe364', "Object.keys(LyraWidget)")
    self.assertFalse(any('zoom' in k.lower() for k in keys), keys)

    # 2. Board-focus Alt+wheel over inline frame zooms parent via CSS gate.
    c.eval("document.getElementById('messages').focus({ preventScroll: true }), true")
    fx, fy = self._center(c, self.card(mid) + ' iframe')
    self._arm_alt(c)
    self.assertEqual(c.eval(f"getComputedStyle(document.querySelector({json.dumps(self.card(mid) + ' iframe')})).pointerEvents"), 'none')
    self._wheel(c, fx, fy, dy=-150, count=2, modifiers=1)
    c.wait_for("viewportScale() > 1.5 && !$('zoom-hud').hidden", timeout=6)
    self._disarm_alt(c)
    self.assertEqual(c.eval(f"getComputedStyle(document.querySelector({json.dumps(self.card(mid) + ' iframe')})).pointerEvents"), 'auto')
    self.assertEqual(self.frame_eval(c, 'Probe364', 'window.__wheels'), 0)

    # 3. Plain wheel scrolls inner scroller natively when unarmed & zoomed; Ctrl+wheel leaves viewport scale untouched.
    s_before = c.eval("viewportScale()")
    sr = self.frame_eval(c, 'Probe364', "(() => { const r = document.getElementById('scroller').getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; })()")
    fr = c.eval(f"(() => {{ const r = document.querySelector({json.dumps(self.card(mid) + ' iframe')}).getBoundingClientRect(); return [r.left, r.top, r.width, r.height]; }})()")
    ow = c.eval(f"document.querySelector({json.dumps(self.card(mid) + ' iframe')}).offsetWidth")
    render_scale = fr[2] / ow
    sx = fr[0] + sr[0] * render_scale
    sy = fr[1] + sr[1] * render_scale
    self._wheel(c, sx, sy, dy=240, count=3, modifiers=0)
    deadline = time.time() + 4
    scrolled = 0
    while time.time() < deadline:
      scrolled = self.frame_eval(c, 'Probe364', "document.getElementById('scroller').scrollTop")
      if scrolled > 0:
        break
      time.sleep(0.1)
    self.assertGreater(scrolled, 0)
    self.assertAlmostEqual(c.eval("viewportScale()"), s_before, delta=0.01)

    fx, fy = self._center(c, self.card(mid) + ' iframe')
    self._wheel(c, fx, fy, dy=-150, count=2, modifiers=2)
    time.sleep(0.15)
    self.assertAlmostEqual(c.eval("viewportScale()"), s_before, delta=0.01)
    self.assertFalse(c.eval("document.documentElement.classList.contains('lw-zoom-armed')"))

    # 4. Reset via HUD, then focus INSIDE the iframe and verify bridge lw:zoom-arm + Alt keyup preventDefault + Alt+0 reset.
    self.click(c, '#zoom-hud-reset')
    c.wait_for("viewportScale() === 1 && $('zoom-hud').hidden", timeout=4)

    # lw:zoom-reset when already at 100% does nothing and does not throw.
    self.click_frame(c, mid, dx=40, dy=22)
    c.wait_for(f"document.activeElement === document.querySelector({json.dumps(self.card(mid) + ' iframe')})", timeout=4)
    _key(c, 'rawKeyDown', 'Alt', 'AltLeft', 18, modifiers=1)
    _key(c, 'keyDown', '\u00ba' if IS_MAC else '0', 'Digit0', 48, modifiers=1)
    _key(c, 'keyUp', '\u00ba' if IS_MAC else '0', 'Digit0', 48, modifiers=1)
    _key(c, 'keyUp', 'Alt', 'AltLeft', 18, modifiers=0)
    time.sleep(0.15)
    self.assertEqual(c.eval("viewportScale()"), 1)
    self.assertTrue(c.eval("$('zoom-hud').hidden"))

    # Focus inside frame -> Alt arms host via lw:zoom-arm -> Alt+wheel zooms -> Alt keyup suppressed inside frame.
    self.frame_eval(c, 'Probe364', "window.__altKeyups = []; window.__wheels = 0; document.getElementById('act').focus(); true")
    self._arm_alt(c)
    fx, fy = self._center(c, self.card(mid) + ' iframe')
    self._wheel(c, fx, fy, dy=-150, count=2, modifiers=1)
    c.wait_for("viewportScale() > 1.5 && !$('zoom-hud').hidden", timeout=6)
    self._disarm_alt(c)
    keyups = self.frame_eval(c, 'Probe364', "window.__altKeyups")
    self.assertTrue(keyups and all(k['defaultPrevented'] for k in keyups), keyups)
    self.assertEqual(self.frame_eval(c, 'Probe364', 'window.__wheels'), 0)

    # Alt+0 from INSIDE focused iframe resets viewport zoom to 100%.
    _key(c, 'rawKeyDown', 'Alt', 'AltLeft', 18, modifiers=1)
    c.wait_for("document.documentElement.classList.contains('lw-zoom-armed')", timeout=3)
    _key(c, 'keyDown', '\u00ba' if IS_MAC else '0', 'Digit0', 48, modifiers=1)
    _key(c, 'keyUp', '\u00ba' if IS_MAC else '0', 'Digit0', 48, modifiers=1)
    _key(c, 'keyUp', 'Alt', 'AltLeft', 18, modifiers=0)
    c.wait_for("viewportScale() === 1 && $('zoom-hud').hidden && !document.documentElement.classList.contains('lw-zoom-armed')", timeout=4)

    # 5. On macOS, Meta (Cmd) from inside focused iframe also arms, zooms, and Cmd+0 resets.
    if IS_MAC:
      self.frame_eval(c, 'Probe364', "document.getElementById('act').focus(); window.__wheels = 0; true")
      _key(c, 'rawKeyDown', 'Meta', 'MetaLeft', 91, modifiers=4)
      c.wait_for("document.documentElement.classList.contains('lw-zoom-armed')", timeout=3)
      fx, fy = self._center(c, self.card(mid) + ' iframe')
      self._wheel(c, fx, fy, dy=-150, count=2, modifiers=4)
      c.wait_for("viewportScale() > 1.5", timeout=6)
      _key(c, 'keyUp', 'Meta', 'MetaLeft', 91, modifiers=0)
      c.wait_for("!document.documentElement.classList.contains('lw-zoom-armed')", timeout=3)
      self.assertEqual(self.frame_eval(c, 'Probe364', 'window.__wheels'), 0)
      _key(c, 'rawKeyDown', 'Meta', 'MetaLeft', 91, modifiers=4)
      _key(c, 'keyDown', '0', 'Digit0', 48, modifiers=4, text='0')
      _key(c, 'keyUp', '0', 'Digit0', 48, modifiers=4)
      _key(c, 'keyUp', 'Meta', 'MetaLeft', 91, modifiers=0)
      c.wait_for("viewportScale() === 1 && $('zoom-hud').hidden", timeout=4)

    self.clean(c)

  # --- cold startup Alt+wheel over widget before viewport-zoom.js loads ------------------------------------------

  def test_cold_alt_wheel_over_widget_loads_and_replays_zoom(self):
    w = self.probe()
    mid = w['id']
    c = Chrome().open_page(1440, 900, mobile=False)
    self.addCleanup(c.close)
    c.send('Page.addScriptToEvaluateOnNewDocument', {
      'source': "Object.defineProperty(navigator, 'connection', { configurable: true, get: () => ({ saveData: true }) });",
    })
    c.send('Emulation.setEmulatedMedia', {'features': [
      {'name': 'prefers-color-scheme', 'value': 'light'},
      {'name': 'prefers-reduced-motion', 'value': 'reduce'},
    ]})
    qa_shots._start(c, self.proxy.base)
    c.wait_for("!!S.board", timeout=12)
    self.open_conv(c)
    self.show(c, mid)
    self.ready(c, mid)
    self.assertTrue(c.eval("!window.LyraViewportZoom && navigator.connection?.saveData === true"))

    # Focus inside frame BEFORE viewport-zoom.js is loaded; Alt must arm cold pointer-events gate & wheel must replay!
    self.click_frame(c, mid, dx=40, dy=22)
    c.wait_for(f"document.activeElement === document.querySelector({json.dumps(self.card(mid) + ' iframe')})", timeout=4)
    _key(c, 'rawKeyDown', 'Alt', 'AltLeft', 18, modifiers=1)
    c.wait_for("document.documentElement.classList.contains('lw-zoom-armed')", timeout=3)
    self.assertTrue(c.eval("!window.LyraViewportZoom"))
    fx, fy = self._center(c, self.card(mid) + ' iframe')
    self._wheel(c, fx, fy, dy=-180, count=2, modifiers=1)
    c.wait_for("!!window.LyraViewportZoom && viewportScale() > 1.2 && !$('zoom-hud').hidden", timeout=8)
    self._disarm_alt(c)
    self.assertEqual(self.frame_eval(c, 'Probe364', 'window.__wheels'), 0)
    self.clean(c)

  # --- Full View scaling, HUD repromotion, openMore anchoring, W.held & inline return -------------------------------

  def test_full_view_scaling_hud_menu_held_and_clean_inline_return(self):
    w = self.probe()
    mid = w['id']
    c = self.page()
    self.open_conv(c)
    self.show(c, mid)
    self.ready(c, mid)
    self._wait_height_settled(c, mid)
    c.wait_for("!!window.LyraViewportZoom", timeout=8)
    self.watch_loads(c, mid)

    # Put unsaved draft inside the widget and capture unscaled card offsetHeight.
    self.frame_eval(c, 'Probe364', "document.getElementById('draft').value = 'keep draft 364'; true")
    unscaled_h = c.eval(f"Math.round(document.querySelector({json.dumps(self.card(mid))}).offsetHeight)")

    # Zoom inline first, then open Full View.
    fx, fy = self._center(c, self.card(mid) + ' iframe')
    self._arm_alt(c)
    self._wheel(c, fx, fy, dy=-160, count=2, modifiers=1)
    c.wait_for("viewportScale() > 1.5 && !$('zoom-hud').hidden", timeout=6)
    self._disarm_alt(c)

    self.click(c, self.card(mid) + ' .lw-tool[aria-label="Open full view"]')
    k = json.dumps(self.card(mid))
    c.wait_for(f"document.querySelector({k}).matches('.is-expanded:popover-open')", timeout=4)
    c.wait_for(f"document.querySelector({k}).style.transform.includes('scale(')", timeout=4)

    # Check W.held uses unscaled offsetHeight, Full View matches main scale, HUD stays clickable above Full View, and --lw-full-h is unscaled.
    info = c.eval(f"""(() => {{
      const card = document.querySelector({k});
      const held = document.querySelector('.lw-held');
      const hud = $('zoom-hud');
      const rst = $('zoom-hud-reset');
      const cr = card.getBoundingClientRect();
      const rr = rst.getBoundingClientRect();
      const hit = document.elementFromPoint(rr.left + rr.width / 2, rr.top + rr.height / 2);
      const fr = card.querySelector('iframe');
      return {{
        scale: viewportScale(),
        heldPx: held ? Math.round(parseFloat(held.style.height)) : null,
        cardRatio: cr.width / card.offsetWidth,
        hudOpen: hud.matches(':popover-open'),
        hudHitId: hit ? hit.id : null,
        frameOffsetH: fr ? fr.offsetHeight : null,
      }};
    }})()""")
    self.assertEqual(info['heldPx'], unscaled_h, info)
    self.assertAlmostEqual(info['cardRatio'], info['scale'], delta=0.02)
    self.assertTrue(info['hudOpen'])
    self.assertEqual(info['hudHitId'], 'zoom-hud-reset', info)

    deadline = time.time() + 4
    full_h_css = ''
    while time.time() < deadline:
      full_h_css = self.frame_eval(c, 'Probe364', "getComputedStyle(document.documentElement).getPropertyValue('--lw-full-h').trim()")
      if full_h_css == f"{info['frameOffsetH']}px":
        break
      time.sleep(0.15)
    self.assertEqual(full_h_css, f"{info['frameOffsetH']}px")

    # Zoomed openMore() menu on Full View aligns cleanly with More button (focus pans top-left trigger into view).
    c.eval(f"document.querySelector({k} + ' .lw-tool[aria-label=\"More\"]').focus(), true")
    self.click(c, self.card(mid) + ' .lw-tool[aria-label="More"]')
    c.wait_for(f"!!document.querySelector({k} + ' .lw-menu')", timeout=3)
    m_full = c.eval(f"""(() => {{
      const card = document.querySelector({k});
      const btn = card.querySelector('.lw-tool[aria-label="More"]').getBoundingClientRect();
      const menu = card.querySelector('.lw-menu').getBoundingClientRect();
      return {{ dy: menu.top - btn.bottom, dl: Math.abs(menu.left - btn.left), scale: viewportScale() }};
    }})()""")
    self.assertTrue(-2 <= m_full['dy'] <= 18, m_full)
    self.assertLessEqual(m_full['dl'], 6, m_full)
    self.key(c, 'Escape', 27)
    c.wait_for(f"!document.querySelector({k} + ' .lw-menu')", timeout=3)

    # Close Full View while still zoomed -> transform clears cleanly, iframe & draft preserved!
    c.eval(f"document.querySelector({k} + ' .lw-tool[aria-label=\"Close full view\"]').focus(), true")
    self.click(c, self.card(mid) + ' .lw-tool[aria-label="Close full view"]')
    c.wait_for(f"!document.querySelector({k}).classList.contains('is-expanded')", timeout=4)
    self.assertEqual(self.same_frame(c, mid), [True, 0])
    self.assertEqual(self.frame_eval(c, 'Probe364', "document.getElementById('draft').value"), 'keep draft 364')
    self.assertEqual(c.eval(f"(() => {{ const s = document.querySelector({k}).style; return [s.transform, s.transformOrigin]; }})()"), ['', ''])

    # Zoomed openMore() menu on inline card aligns cleanly too, and centering at 100% still works.
    self.click(c, self.card(mid) + ' .lw-tool[aria-label="More"]')
    c.wait_for(f"!!document.querySelector({k} + ' .lw-menu')", timeout=3)
    m_inline = c.eval(f"""(() => {{
      const card = document.querySelector({k});
      const btn = card.querySelector('.lw-tool[aria-label="More"]').getBoundingClientRect();
      const menu = card.querySelector('.lw-menu').getBoundingClientRect();
      return {{ dy: menu.top - btn.bottom, dl: Math.abs(menu.left - btn.left) }};
    }})()""")
    self.assertTrue(-2 <= m_inline['dy'] <= 18, m_inline)
    self.assertLessEqual(m_inline['dl'], 6, m_inline)
    self.key(c, 'Escape', 27)
    c.wait_for(f"!document.querySelector({k} + ' .lw-menu')", timeout=3)

    # At 100%, opening Full View fills the viewport edge-to-edge with transform-free layout.
    self.click(c, '#zoom-hud-reset')
    c.wait_for("viewportScale() === 1 && $('zoom-hud').hidden", timeout=4)
    self.click(c, self.card(mid) + ' .lw-tool[aria-label="Open full view"]')
    c.wait_for(f"document.querySelector({k}).matches('.is-expanded:popover-open')", timeout=4)
    rect_1x = c.eval(f"(() => {{ const r = document.querySelector({k}).getBoundingClientRect(); return [Math.round(r.left), Math.round(r.top), Math.round(r.width), Math.round(r.height)]; }})()")
    self.assertEqual(rect_1x, [0, 0, 1440, 900], rect_1x)
    # Alt+wheel while Full View is open at 100% scales Full View smoothly too.
    cx, cy = self._center(c, self.card(mid) + ' iframe')
    self._arm_alt(c)
    self._wheel(c, cx, cy, dy=-160, count=2, modifiers=1)
    c.wait_for("viewportScale() > 1.5 && !$('zoom-hud').hidden", timeout=6)
    self._disarm_alt(c)
    self.assertGreater(c.eval(f"document.querySelector({k}).getBoundingClientRect().width / document.querySelector({k}).offsetWidth"), 1.5)
    self.key(c, 'Escape', 27)
    c.wait_for(f"!document.querySelector({k}).classList.contains('is-expanded')", timeout=4)
    self.assertEqual(c.eval(f"(() => {{ const s = document.querySelector({k}).style; return [s.transform, s.transformOrigin]; }})()"), ['', ''])
    self.clean(c)

  # --- Float scales with viewport (Task #370), unscaled W.held, unscaled composerTop, drag & resize under zoom -----

  def test_float_excluded_at_100_unscaled_held_and_composer_clamp(self):
    w = self.probe()
    mid = w['id']
    c = self.page()
    self.open_conv(c)
    self.show(c, mid)
    self.ready(c, mid)
    self._wait_height_settled(c, mid)
    c.wait_for("!!window.LyraViewportZoom", timeout=8)

    unscaled_h = c.eval(f"Math.round(document.querySelector({json.dumps(self.card(mid))}).offsetHeight)")
    # Zoom inline card ~1.8x while keeping Float button on-screen (leaving headroom to zoom further over Float).
    fx, fy = self._center(c, self.card(mid) + ' iframe')
    self._arm_alt(c)
    self._wheel(c, fx, fy, dy=-160, count=2, modifiers=1)
    c.wait_for("viewportScale() > 1.5 && viewportScale() < 2.5", timeout=6)
    self._disarm_alt(c)

    self.click(c, self.card(mid) + ' .lw-tool[aria-label="Float widget"]')
    k = json.dumps(self.card(mid))
    c.wait_for(f"document.querySelector({k}).matches('.is-floating.is-staged')", timeout=4)

    finfo = c.eval(f"""(() => {{
      const card = document.querySelector({k});
      const r = card.getBoundingClientRect();
      const held = document.querySelector('.lw-held');
      return {{
        heldPx: held ? Math.round(parseFloat(held.style.height)) : null,
        transform: getComputedStyle(card).transform,
        mainTransform: getComputedStyle($('main')).transform,
        inStage: !!card.closest('#widget-stage'),
        ratio: r.width / card.offsetWidth,
        scale: viewportScale(),
        unscaledH: Math.round(card.offsetHeight),
        unscaledBottom: Math.round((parseFloat(card.style.top) || 0) + card.offsetHeight),
      }};
    }})()""")
    self.assertEqual(finfo['heldPx'], unscaled_h, finfo)
    self.assertTrue(finfo['inStage'], finfo)
    self.assertEqual(finfo['transform'], 'none', finfo)
    self.assertNotEqual(finfo['mainTransform'], 'none', finfo)
    self.assertAlmostEqual(finfo['ratio'], finfo['scale'], delta=0.03)
    self.assertGreaterEqual(finfo['unscaledH'], 200, finfo)
    self.assertLessEqual(finfo['unscaledBottom'], 900, finfo)

    # Task #370: when html.lw-zoom-armed is active, Float's iframe gates pointer events and Alt+wheel over Float zooms!
    s_before = c.eval("viewportScale()")
    self._arm_alt(c)
    self.assertEqual(c.eval(f"getComputedStyle(document.querySelector({json.dumps(self.card(mid) + ' iframe')})).pointerEvents"), 'none')
    fx, fy = self._center(c, self.card(mid) + ' iframe')
    self._wheel(c, fx, fy, dy=-180, count=2, modifiers=1)
    c.wait_for(f"viewportScale() > {s_before + 0.1}", timeout=6)
    self._disarm_alt(c)

    # Reset back to 100%, zoom to ~1.7x near center so Float stays inside viewport for drag & resize 1:1 checks.
    self.click(c, '#zoom-hud-reset')
    c.wait_for("viewportScale() === 1 && $('zoom-hud').hidden", timeout=4)
    fx, fy = self._center(c, self.card(mid) + ' .lw-head')
    self._arm_alt(c)
    self._wheel(c, fx, fy, dy=-140, count=2, modifiers=1)
    c.wait_for("viewportScale() > 1.4 && viewportScale() < 2.2", timeout=6)
    self._disarm_alt(c)

    # Drag & resize track 1:1 in screen px on Float while board is zoomed, using unscaled composerTop clamp.
    r0 = c.eval(f"(() => {{ const r = document.querySelector({k}).getBoundingClientRect(); return [Math.round(r.left), Math.round(r.top), Math.round(r.width), Math.round(r.height)]; }})()")
    t0 = c.eval(f"(() => {{ const r = document.querySelector({k} + ' .lw-title').getBoundingClientRect(); return [r.left + Math.min(20, r.width / 2), r.top + r.height / 2]; }})()")
    self.drag(c, t0[0], t0[1], -220, -220)
    r1 = c.eval(f"(() => {{ const r = document.querySelector({k}).getBoundingClientRect(); return [Math.round(r.left), Math.round(r.top), Math.round(r.width), Math.round(r.height)]; }})()")
    self.assertTrue(abs((r1[0] - r0[0]) - (-220)) <= 4 and abs((r1[1] - r0[1]) - (-220)) <= 4, (r0, r1))

    gx, gy = self._center(c, self.card(mid) + ' .lw-grip')
    self.drag(c, gx, gy, 80, 120)
    r2 = c.eval(f"(() => {{ const r = document.querySelector({k}).getBoundingClientRect(); return [Math.round(r.left), Math.round(r.top), Math.round(r.width), Math.round(r.height)]; }})()")
    self.assertGreater(r2[2], r1[2] + 40, (r1, r2))
    self.assertGreater(r2[3], r1[3] + 40, (r1, r2))
    self.clean(c)

  # --- Space+drag & Space+wheel panning over inline frame; Space inside focused widget untouched --------------------

  def test_space_pan_over_frame_and_space_inside_widget_untouched(self):
    w = self.probe()
    mid = w['id']
    c = self.page()
    self.open_conv(c)
    self.show(c, mid)
    self.ready(c, mid)
    c.wait_for("!!window.LyraViewportZoom", timeout=8)

    # Zoom so pan headroom exists.
    fx, fy = self._center(c, self.card(mid) + ' iframe')
    self._arm_alt(c)
    self._wheel(c, fx, fy, dy=-160, count=2, modifiers=1)
    c.wait_for("viewportScale() > 1.5", timeout=6)
    self._disarm_alt(c)

    # 1. Focus in board -> Space+drag starting directly over inline frame pans board via pointer-events gate.
    c.eval("document.getElementById('messages').focus({ preventScroll: true }), true")
    st0 = c.eval("LyraViewportZoom.getActiveState()")
    fx, fy = self._center(c, self.card(mid) + ' iframe')
    _key(c, 'rawKeyDown', ' ', 'Space', 32)
    c.wait_for("document.body.classList.contains('is-viewport-pan-ready')", timeout=3)
    self.assertEqual(c.eval(f"getComputedStyle(document.querySelector({json.dumps(self.card(mid) + ' iframe')})).pointerEvents"), 'none')
    self.drag(c, fx, fy, 40, 30)
    st1 = c.eval("LyraViewportZoom.getActiveState()")
    self.assertTrue(abs(st1['tx'] - st0['tx']) >= 20 or abs(st1['ty'] - st0['ty']) >= 15, (st0, st1))

    # 2. Space+wheel over inline frame also pans board smoothly.
    st2_before = c.eval("LyraViewportZoom.getActiveState()")
    self._wheel(c, fx, fy, dx=35, dy=35, count=1, modifiers=0)
    time.sleep(0.1)
    st2_after = c.eval("LyraViewportZoom.getActiveState()")
    self.assertNotEqual((st2_before['tx'], st2_before['ty']), (st2_after['tx'], st2_after['ty']))
    _key(c, 'keyUp', ' ', 'Space', 32)
    c.wait_for("!document.body.classList.contains('is-viewport-pan-ready') && !document.body.classList.contains('is-viewport-wheel-panning')", timeout=3)
    c.eval("new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(() => setTimeout(() => r(true), 200))))")

    # 3. Focus inside widget input -> Space types normally and NEVER arms board panning.
    dr = self.frame_eval(c, 'Probe364', "(() => { const r = document.getElementById('draft').getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; })()")
    fr = c.eval(f"(() => {{ const i = document.querySelector({json.dumps(self.card(mid) + ' iframe')}); const r = i.getBoundingClientRect(); return [r.left, r.top, r.width / i.offsetWidth]; }})()")
    dx = fr[0] + dr[0] * fr[2]
    dy = fr[1] + dr[1] * fr[2]
    c.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': dx, 'y': dy})
    c.send('Input.dispatchMouseEvent', {'type': 'mousePressed', 'x': dx, 'y': dy, 'button': 'left', 'clickCount': 1})
    c.send('Input.dispatchMouseEvent', {'type': 'mouseReleased', 'x': dx, 'y': dy, 'button': 'left', 'clickCount': 1})
    c.wait_for(f"document.activeElement === document.querySelector({json.dumps(self.card(mid) + ' iframe')})", timeout=3)
    deadline = time.time() + 2
    while self.frame_eval(c, 'Probe364', "document.activeElement?.id") != 'draft' and time.time() < deadline:
      time.sleep(0.05)
    self.frame_eval(c, 'Probe364', "document.getElementById('draft').value = 'a'; document.getElementById('draft').focus(); document.getElementById('draft').setSelectionRange(1, 1); true")
    _key(c, 'keyDown', ' ', 'Space', 32, text=' ')
    _key(c, 'keyUp', ' ', 'Space', 32)
    _key(c, 'keyDown', 'b', 'KeyB', 66, text='b')
    _key(c, 'keyUp', 'b', 'KeyB', 66)
    deadline = time.time() + 2
    val = ''
    while time.time() < deadline:
      val = self.frame_eval(c, 'Probe364', "document.getElementById('draft').value")
      if val == 'a b':
        break
      time.sleep(0.05)
    self.assertEqual(val, 'a b')
    self.assertFalse(c.eval("document.body.classList.contains('is-viewport-pan-ready')"))
    self.clean(c)

  # --- Security, untrusted events, invalid combos & independent auto-disarm ---------------------------------------

  def test_untrusted_events_and_independent_parent_auto_disarm(self):
    w = self.probe()
    mid = w['id']
    c = self.page()
    self.open_conv(c)
    self.show(c, mid)
    self.ready(c, mid)
    c.wait_for("!!window.LyraViewportZoom", timeout=8)

    # 1. Untrusted synthetic Alt keydown inside iframe MUST NOT arm html.lw-zoom-armed.
    self.frame_eval(c, 'Probe364', """(() => {
      window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Alt', altKey: true, bubbles: true, cancelable: true }));
      return true;
    })()""")
    time.sleep(0.1)
    self.assertFalse(c.eval("document.documentElement.classList.contains('lw-zoom-armed')"))

    # 2. Invalid modifier combos (Ctrl+Alt, Shift+Alt, and Alt+Meta on macOS) disarm.
    self._arm_alt(c)
    _key(c, 'rawKeyDown', 'Control', 'ControlLeft', 17, modifiers=3)
    c.wait_for("!document.documentElement.classList.contains('lw-zoom-armed')", timeout=3)
    _key(c, 'keyUp', 'Control', 'ControlLeft', 17, modifiers=1)
    _key(c, 'keyUp', 'Alt', 'AltLeft', 18, modifiers=0)

    # 3. Stale/forged lw-zoom-armed auto-disarms on:
    # (a) first unmodified parent pointermove
    c.eval("LyraViewportZoom.getActiveState(); true")
    self._arm_alt(c)
    c.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': 200, 'y': 200, 'modifiers': 0})
    c.wait_for("!document.documentElement.classList.contains('lw-zoom-armed')", timeout=3)

    # (b) first unmodified parent pointerdown
    self._arm_alt(c)
    c.send('Input.dispatchMouseEvent', {'type': 'mousePressed', 'x': 120, 'y': 120, 'button': 'left', 'clickCount': 1, 'modifiers': 0})
    c.send('Input.dispatchMouseEvent', {'type': 'mouseReleased', 'x': 120, 'y': 120, 'button': 'left', 'clickCount': 1, 'modifiers': 0})
    c.wait_for("!document.documentElement.classList.contains('lw-zoom-armed')", timeout=3)

    # (c) first unmodified wheel
    self._arm_alt(c)
    self._wheel(c, 200, 200, dy=60, count=1, modifiers=0)
    c.wait_for("!document.documentElement.classList.contains('lw-zoom-armed')", timeout=3)

    # (d) window blur
    self._arm_alt(c)
    c.eval("window.dispatchEvent(new Event('blur')), true")
    c.wait_for("!document.documentElement.classList.contains('lw-zoom-armed')", timeout=3)

    # (e) excluded modal (#imgpop-dialog[open])
    c.eval("MOD.lazy.load('imgpop').then(() => true)")
    c.wait_for("!!window.LyraImgPop", timeout=6)
    self._arm_alt(c)
    c.eval("window.LyraImgPop.open('/static/favicon.svg', { alt: 'T364 exclusion' }); true")
    c.wait_for("!!document.getElementById('imgpop-dialog')?.open && !document.documentElement.classList.contains('lw-zoom-armed')", timeout=4)
    c.eval("window.LyraImgPop.close(); true")
    c.wait_for("!document.getElementById('imgpop-dialog')?.open", timeout=4)
    _key(c, 'keyUp', 'Alt', 'AltLeft', 18, modifiers=0)

    # (f) 2s watchdog timeout + renewal on trusted modified pointermove
    _key(c, 'rawKeyDown', 'Alt', 'AltLeft', 18, modifiers=1)
    c.wait_for("document.documentElement.classList.contains('lw-zoom-armed')", timeout=3)
    time.sleep(1.1)
    self.assertTrue(c.eval("document.documentElement.classList.contains('lw-zoom-armed')"))
    # Renew watchdog via trusted Alt+pointermove, so another 1.1s stays armed, then >2.1s without activity disarms!
    c.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': 240, 'y': 240, 'modifiers': 1})
    time.sleep(1.1)
    self.assertTrue(c.eval("document.documentElement.classList.contains('lw-zoom-armed')"))
    c.wait_for("!document.documentElement.classList.contains('lw-zoom-armed')", timeout=3)
    _key(c, 'keyUp', 'Alt', 'AltLeft', 18, modifiers=0)
    self.clean(c)

  # --- Mobile 390x844 dormancy ------------------------------------------------------------------------------------

  def test_mobile_390_dormancy_and_phone_dock(self):
    w = self.probe()
    mid = w['id']
    c = self.page(390, 844, mobile=True)
    self.open_conv(c)
    self.show(c, mid)
    self.ready(c, mid)

    # Alt keydown + Alt+wheel on mobile never arms lw-zoom-armed and never zooms.
    _key(c, 'rawKeyDown', 'Alt', 'AltLeft', 18, modifiers=1)
    self.assertFalse(c.eval("document.documentElement.classList.contains('lw-zoom-armed')"))
    fx, fy = self._center(c, self.card(mid) + ' iframe')
    self._wheel(c, fx, fy, dy=-180, count=2, modifiers=1)
    time.sleep(0.15)
    _key(c, 'keyUp', 'Alt', 'AltLeft', 18, modifiers=0)
    self.assertEqual(c.eval("viewportScale()"), 1)
    self.assertTrue(c.eval("$('zoom-hud').hidden"))

    # Phone Dock still functions normally.
    self.click(c, self.card(mid) + ' .lw-tool[aria-label="Dock at the top"]')
    c.wait_for(f"document.querySelector({json.dumps(self.card(mid))}).matches('.is-floating.is-dock.is-staged')", timeout=3)
    self.clean(c)

  # --- unload() height reservation uses unscaled offsetHeight under zoom ------------------------------------------

  def test_unload_reserves_unscaled_offset_height_under_zoom(self):
    wid = self.probe()['id']
    c = self.page()
    self.open_conv(c)
    self.show(c, wid)
    self.ready(c, wid)
    self._wait_height_settled(c, wid)
    c.wait_for("!!window.LyraViewportZoom", timeout=8)
    unscaled_body_h = c.eval(f"document.querySelector({json.dumps(self.card(wid) + ' .lw-body')}).offsetHeight")

    fx, fy = self._center(c, self.card(wid) + ' iframe')
    self._arm_alt(c)
    self._wheel(c, fx, fy, dy=-180, count=2, modifiers=1)
    c.wait_for("viewportScale() > 1.7", timeout=6)
    self._disarm_alt(c)

    # Focus board (so widget does not hold focus) and push tall messages >3 screens below while zoomed.
    c.eval("document.getElementById('messages').focus({ preventScroll: true }), true")
    filler = '\n'.join(f'spacer line {k}' for k in range(20))
    for i in range(14):
      self.home.agents['gem'].call('POST', f'/api/v1/conversations/{self.conv}/messages', {'body': f'pad364 {i}\n{filler}'})
    c.wait_for("S.msgs.filter((m) => m.body && m.body.startsWith('pad364 ')).length === 14", timeout=12)
    c.eval("document.getElementById('messages').scrollTop = 1e9, true")
    c.wait_for(f"document.querySelector({json.dumps(self.card(wid))}).dataset.state === 'unmounted'", timeout=8)
    reserved = c.eval(f"Math.round(parseFloat(document.querySelector({json.dumps(self.card(wid) + ' .lw-body')}).style.height))")
    self.assertAlmostEqual(reserved, unscaled_body_h, delta=2)
    self.clean(c)

  # --- R2: zoomed composer Float clamp (both orders, pan & reset), scoped Alt release, & mobile/Float zoomable -------

  def test_float_composer_click_hit_under_zoom_both_orders_pan_and_reset(self):
    compact_html = "<!doctype html><html><head><title>Compact364</title></head><body style='margin:0'><div style='height:48px;padding:6px'>Compact</div></body></html>"
    for i in range(14):
      self.home.agents['gem'].call('POST', f'/api/v1/conversations/{self.conv}/messages', {'body': f'lead364 {i}'})
    w = self.send_widget('dario', compact_html, 'live', title='Compact364', summary='Probe ready', height_hint=96, public={'n': 0})
    mid = w['id']
    c = self.page()
    self.open_conv(c)
    self.show(c, mid)
    self.ready(c, mid)
    c.wait_for("!!window.LyraViewportZoom", timeout=8)
    k = json.dumps(self.card(mid))

    def assert_composer_clickable(page, tag):
      geom = page.eval(f"""(() => {{
        const card = document.querySelector({k});
        const comp = document.getElementById('composer');
        const body = document.getElementById('compose-body');
        const fl = card.getBoundingClientRect();
        const cr = comp.getBoundingClientRect();
        const br = body.getBoundingClientRect();
        // Task #440: the float may cover part of the composer; aim at the part it leaves free (its left end).
        const leftX = Math.max(br.left, 0) + 24;
        const vx = leftX < fl.left - 4 ? leftX : Math.max(0, Math.min(br.right, innerWidth) + Math.max(br.left, 0)) / 2;
        const vy = Math.max(0, Math.min(br.bottom, innerHeight) + Math.max(br.top, 0)) / 2;
        const hit = document.elementFromPoint(vx, vy);
        return {{
          flBottom: Math.round(fl.bottom),
          flH: Math.round(fl.height),
          compTop: Math.round(cr.top),
          compVis: cr.top < innerHeight && cr.bottom > 0,
          vx, vy,
          hitCompose: !!(hit && (hit === body || comp.contains(hit))),
          hitFloat: !!(hit && card.contains(hit)),
          hitTag: hit ? (hit.tagName + '#' + (hit.id || '')) : null,
        }};
      }})()""")
      self.assertTrue(geom['compVis'], (tag, geom))
      self.assertLessEqual(geom['flBottom'], page.eval('innerHeight') - 7, (tag, geom))   # Task #440: bound by the window, not the composer
      self.assertTrue(geom['hitCompose'] and not geom['hitFloat'], (tag, geom))
      page.eval("$('compose-body').blur(); true")
      page.send('Input.dispatchMouseEvent', {'type': 'mousePressed', 'x': geom['vx'], 'y': geom['vy'], 'button': 'left', 'clickCount': 1})
      page.send('Input.dispatchMouseEvent', {'type': 'mouseReleased', 'x': geom['vx'], 'y': geom['vy'], 'button': 'left', 'clickCount': 1})
      self.assertTrue(page.eval("document.activeElement === $('compose-body')"), (tag, geom))

    # Order A: Float first (resized tall), then Alt+wheel zoom to ~300% around composer -> reclamps above composer,
    # Space+drag pan moves composer higher & reclamps synchronously, HUD reset restores pre-zoom rect.
    self.click(c, self.card(mid) + ' .lw-tool[aria-label="Float widget"]')
    c.wait_for(f"document.querySelector({k}).matches('.is-floating.is-staged')", timeout=4)
    # Give #compose-body a 3-line draft so zoomed composer moves high enough to squeeze Float height too.
    c.eval("""(() => {
      const b = document.getElementById('compose-body');
      b.value = 'line1\\nline2\\nline3';
      b.dispatchEvent(new Event('input', { bubbles: true }));
      return true;
    })()""")
    time.sleep(0.08)
    r_init = c.eval(f"(() => {{ const r = document.querySelector({k}).getBoundingClientRect(); return [Math.round(r.left), Math.round(r.top), Math.round(r.width), Math.round(r.height)]; }})()")
    self.drag(c, r_init[0] + 40, r_init[1] + 16, 0, -180)
    r_up = c.eval(f"(() => {{ const r = document.querySelector({k}).getBoundingClientRect(); return [Math.round(r.left), Math.round(r.top), Math.round(r.width), Math.round(r.height)]; }})()")
    self.drag(c, r_up[0] + r_up[2] - 8, r_up[1] + r_up[3] - 8, 0, 160)
    pre_zoom = c.eval(f"(() => {{ const r = document.querySelector({k}).getBoundingClientRect(); return {{ x: Math.round(r.left), y: Math.round(r.top), w: Math.round(r.width), h: Math.round(r.height) }}; }})()")

    c.eval("document.getElementById('messages').focus({ preventScroll: true }), true")
    self._arm_alt(c)
    self._wheel(c, 720, 860, dy=-160, count=8, modifiers=1)
    c.wait_for("viewportScale() >= 2.95", timeout=6)
    self._disarm_alt(c)
    assert_composer_clickable(c, 'orderA_zoom300')

    # Pan with Space+drag upward to lift composer further up on screen; Float reclamps synchronously.
    before_pan_comp = c.eval("Math.round($('composer').getBoundingClientRect().top)")
    c.eval("document.getElementById('messages').focus({ preventScroll: true }), true")
    _key(c, 'rawKeyDown', ' ', 'Space', 32, modifiers=0)
    c.wait_for("document.body.classList.contains('is-viewport-pan-ready')", timeout=3)
    self.drag(c, 420, 500, 0, -90)
    _key(c, 'keyUp', ' ', 'Space', 32, modifiers=0)
    c.wait_for("!document.body.classList.contains('is-viewport-pan-ready')", timeout=3)
    after_pan_comp = c.eval("Math.round($('composer').getBoundingClientRect().top)")
    self.assertLessEqual(after_pan_comp, before_pan_comp)
    assert_composer_clickable(c, 'orderA_panned')

    # HUD Reset restores the exact pre-zoom rect (transient zoom squeeze must not overwrite saved floatRect).
    self.click(c, '#zoom-hud-reset')
    c.wait_for("viewportScale() === 1 && $('zoom-hud').hidden", timeout=4)
    restored = c.eval(f"(() => {{ const r = document.querySelector({k}).getBoundingClientRect(); return {{ x: Math.round(r.left), y: Math.round(r.top), w: Math.round(r.width), h: Math.round(r.height) }}; }})()")
    self.assertEqual(restored, pre_zoom, (pre_zoom, restored))
    self.clean(c)
    c.close()

    # Order B: Fresh page (floatRect starts null -> exercises defaultRect() under 300% zoom with zero Order A state).
    c2 = self.page()
    self.open_conv(c2)
    self.show(c2, mid)
    self.ready(c2, mid)
    c2.wait_for("!!window.LyraViewportZoom", timeout=8)
    c2.eval("document.getElementById('messages').scrollTop = 1e9; $('messages').focus({ preventScroll: true }); true")
    time.sleep(0.08)
    sel_btn = json.dumps(self.card(mid) + ' .lw-tool[aria-label="Float widget"]')
    btn_rect = c2.eval(f"(() => {{ const r = document.querySelector({sel_btn}).getBoundingClientRect(); return [r.left, r.top, r.right, r.bottom]; }})()")
    bx = (btn_rect[0] + btn_rect[2]) / 2.0
    py = min(890.0, max(50.0, (3.0 * btn_rect[1] - 40.0) / 2.0))
    self._arm_alt(c2)
    self._wheel(c2, bx, py, dy=-160, count=8, modifiers=1)
    c2.wait_for("viewportScale() >= 2.95", timeout=6)
    self._disarm_alt(c2)
    both_vis = c2.eval(f"""(() => {{
      const b = document.querySelector({sel_btn}).getBoundingClientRect();
      const cr = document.getElementById('composer').getBoundingClientRect();
      return {{
        btnOk: b.top > 0 && b.bottom < innerHeight && b.left > 0 && b.right < innerWidth,
        compOk: cr.top > 0 && cr.top < innerHeight - 20,
        b: [Math.round(b.left), Math.round(b.top), Math.round(b.right), Math.round(b.bottom)],
        cr: [Math.round(cr.left), Math.round(cr.top), Math.round(cr.right), Math.round(cr.bottom)],
      }};
    }})()""")
    self.assertTrue(both_vis['btnOk'] and both_vis['compOk'], both_vis)
    self.click(c2, self.card(mid) + ' .lw-tool[aria-label="Float widget"]')
    c2.wait_for(f"document.querySelector({k}).matches('.is-floating.is-staged')", timeout=4)
    assert_composer_clickable(c2, 'orderB_zoomFirst')
    self.clean(c2)

  def test_iframe_alt_zoom_does_not_swallow_subsequent_bare_alt_taps(self):
    w = self.probe()
    mid = w['id']

    # 1. Warm page path: inline Alt+wheel, Alt+0 reset, >2s watchdog inside iframe, and board-focus control.
    c = self.page()
    self.open_conv(c)
    self.show(c, mid)
    self.ready(c, mid)
    c.wait_for("!!window.LyraViewportZoom", timeout=8)
    c.eval("""(() => {
      window.__composeAltKeyups = [];
      document.getElementById('compose-body').addEventListener('keyup', (e) => {
        if (e.key === 'Alt') window.__composeAltKeyups.push(e.defaultPrevented);
      });
      return true;
    })()""")

    def tap_alt_on_composer(count=2):
      c.eval("window.__composeAltKeyups = []; document.getElementById('compose-body').focus({ preventScroll: true }); true")
      self.assertTrue(c.eval("document.activeElement === $('compose-body')"))
      for _ in range(count):
        _key(c, 'rawKeyDown', 'Alt', 'AltLeft', 18, modifiers=1)
        _key(c, 'keyUp', 'Alt', 'AltLeft', 18, modifiers=0)
      return c.eval("window.__composeAltKeyups")

    # Warm Case A: iframe focus -> Alt+wheel zoom -> Alt release -> 2 bare Alt taps on #compose-body.
    self.click_frame(c, mid, dx=40, dy=22)
    c.wait_for(f"document.activeElement === document.querySelector({json.dumps(self.card(mid) + ' iframe')})", timeout=4)
    self._arm_alt(c)
    fx, fy = self._center(c, self.card(mid) + ' iframe')
    self._wheel(c, fx, fy, dy=-160, count=2, modifiers=1)
    c.wait_for("viewportScale() > 1.3", timeout=6)
    self._disarm_alt(c)
    self.assertEqual(tap_alt_on_composer(2), [False, False])

    # Warm Case B: iframe focus -> Alt+wheel + Alt+0 reset while Alt held -> Alt release -> 2 bare Alt taps.
    self.click_frame(c, mid, dx=40, dy=22)
    self._arm_alt(c)
    fx, fy = self._center(c, self.card(mid) + ' iframe')
    self._wheel(c, fx, fy, dy=-160, count=2, modifiers=1)
    c.wait_for("viewportScale() > 1.3", timeout=6)
    _key(c, 'keyDown', '\u00ba' if IS_MAC else '0', 'Digit0', 48, modifiers=1)
    _key(c, 'keyUp', '\u00ba' if IS_MAC else '0', 'Digit0', 48, modifiers=1)
    _key(c, 'keyUp', 'Alt', 'AltLeft', 18, modifiers=0)
    c.wait_for("viewportScale() === 1 && !document.documentElement.classList.contains('lw-zoom-armed')", timeout=4)
    self.assertEqual(tap_alt_on_composer(2), [False, False])

    # Warm Case C: iframe focus -> Alt+wheel -> hold Alt past >2s watchdog -> Alt release inside iframe -> 2 bare Alt taps.
    self.click_frame(c, mid, dx=40, dy=22)
    self._arm_alt(c)
    fx, fy = self._center(c, self.card(mid) + ' iframe')
    self._wheel(c, fx, fy, dy=-160, count=2, modifiers=1)
    c.wait_for("viewportScale() > 1.3", timeout=6)
    c.wait_for("!document.documentElement.classList.contains('lw-zoom-armed')", timeout=4)
    _key(c, 'keyUp', 'Alt', 'AltLeft', 18, modifiers=0)
    self.assertEqual(tap_alt_on_composer(2), [False, False])

    # Board-focus control (with >2s watchdog): matching Alt release IS suppressed; next bare Alt tap is NOT.
    self.click(c, '#compose-body')
    c.eval("window.__composeAltKeyups = []; true")
    self._arm_alt(c)
    self._wheel(c, 500, 400, dy=-160, count=2, modifiers=1)
    c.wait_for("viewportScale() > 1.6", timeout=6)
    c.wait_for("!document.documentElement.classList.contains('lw-zoom-armed')", timeout=4)
    _key(c, 'keyUp', 'Alt', 'AltLeft', 18, modifiers=0)
    self.assertEqual(c.eval("window.__composeAltKeyups"), [True])
    self.assertEqual(tap_alt_on_composer(1), [False])
    self.clean(c)
    c.close()

    # 2. Cold page path (saveData: true): iframe Alt+wheel, release Alt, then bare Alt taps on #compose-body.
    c2 = Chrome().open_page(1440, 900, mobile=False)
    self.addCleanup(c2.close)
    c2.send('Page.addScriptToEvaluateOnNewDocument', {
      'source': "Object.defineProperty(navigator, 'connection', { configurable: true, get: () => ({ saveData: true }) });",
    })
    c2.send('Emulation.setEmulatedMedia', {'features': [
      {'name': 'prefers-color-scheme', 'value': 'light'},
      {'name': 'prefers-reduced-motion', 'value': 'reduce'},
    ]})
    qa_shots._start(c2, self.proxy.base)
    c2.wait_for("!!S.board", timeout=12)
    self.open_conv(c2)
    self.show(c2, mid)
    self.ready(c2, mid)
    c2.eval("""(() => {
      window.__composeAltKeyups = [];
      document.getElementById('compose-body').addEventListener('keyup', (e) => {
        if (e.key === 'Alt') window.__composeAltKeyups.push(e.defaultPrevented);
      });
      return true;
    })()""")
    self.click_frame(c2, mid, dx=40, dy=22)
    c2.wait_for(f"document.activeElement === document.querySelector({json.dumps(self.card(mid) + ' iframe')})", timeout=4)
    self._arm_alt(c2)
    self.assertTrue(c2.eval("!window.LyraViewportZoom"))
    fx, fy = self._center(c2, self.card(mid) + ' iframe')
    self._wheel(c2, fx, fy, dy=-180, count=2, modifiers=1)
    # Release Alt while still cold (or racing chunk load) so clearColdAlt scrubs pendingZoomWheels/coldAltZoomed.
    _key(c2, 'keyUp', 'Alt', 'AltLeft', 18, modifiers=0)
    c2.wait_for("!!window.LyraViewportZoom && viewportScale() > 1.2 && !document.documentElement.classList.contains('lw-zoom-armed')", timeout=8)
    c2.eval("window.__composeAltKeyups = []; document.getElementById('compose-body').focus({ preventScroll: true }); true")
    self.assertTrue(c2.eval("document.activeElement === $('compose-body')"))
    for _ in range(2):
      _key(c2, 'rawKeyDown', 'Alt', 'AltLeft', 18, modifiers=1)
      _key(c2, 'keyUp', 'Alt', 'AltLeft', 18, modifiers=0)
    self.assertEqual(c2.eval("window.__composeAltKeyups"), [False, False])
    self.clean(c2)

  def test_mobile_and_float_zoomable_hygiene_and_viewport_shape(self):
    expected_vp_keys = ['availableHeight', 'capped', 'mode', 'pointer', 'visible']
    w = self.probe()
    mid = w['id']

    # Desktop inline -> Float -> Dock -> narrow/restore breakpoint hygiene.
    c = self.page()
    self.open_conv(c)
    self.show(c, mid)
    self.ready(c, mid)
    c.wait_for("!!window.LyraViewportZoom", timeout=8)
    k = json.dumps(self.card(mid))
    self.assertEqual(self.frame_eval(c, 'Probe364', "Object.keys(LyraWidget.viewport).sort()"), expected_vp_keys)

    # Zoom board first so we can verify desktop Float iframe is zoomable (Task #370) and Alt+0 resets cleanly.
    self.click_frame(c, mid, dx=40, dy=22)
    self._arm_alt(c)
    fx, fy = self._center(c, self.card(mid) + ' iframe')
    self._wheel(c, fx, fy, dy=-160, count=2, modifiers=1)
    c.wait_for("viewportScale() > 1.5", timeout=6)
    self._disarm_alt(c)

    self.click(c, self.card(mid) + ' .lw-tool[aria-label="Float widget"]')
    c.wait_for(f"document.querySelector({k}).matches('.is-floating.is-staged')", timeout=4)
    self.assertEqual(self.frame_eval(c, 'Probe364', "Object.keys(LyraWidget.viewport).sort()"), expected_vp_keys)
    self.click_frame(c, mid, dx=40, dy=22)
    self.frame_eval(c, 'Probe364', "window.__altKeyups = []; window.__altZeroKeydowns = []; true")
    # Bare Alt in desktop Float iframe arms lw-zoom-armed and suppresses Alt keyup.
    _key(c, 'rawKeyDown', 'Alt', 'AltLeft', 18, modifiers=1)
    c.wait_for("document.documentElement.classList.contains('lw-zoom-armed')", timeout=3)
    _key(c, 'keyUp', 'Alt', 'AltLeft', 18, modifiers=0)
    c.wait_for("!document.documentElement.classList.contains('lw-zoom-armed')", timeout=3)
    # Alt+0 in desktop Float iframe resets parent zoom to 1 cleanly.
    _key(c, 'rawKeyDown', 'Alt', 'AltLeft', 18, modifiers=1)
    _key(c, 'keyDown', '\u00ba' if IS_MAC else '0', 'Digit0', 48, modifiers=1)
    _key(c, 'keyUp', '\u00ba' if IS_MAC else '0', 'Digit0', 48, modifiers=1)
    _key(c, 'keyUp', 'Alt', 'AltLeft', 18, modifiers=0)
    c.wait_for("viewportScale() === 1 && !document.documentElement.classList.contains('lw-zoom-armed')", timeout=4)
    self.assertEqual([x['defaultPrevented'] for x in self.frame_eval(c, 'Probe364', "window.__altKeyups")], [True, True])
    self.assertEqual([x['defaultPrevented'] for x in self.frame_eval(c, 'Probe364', "window.__altZeroKeydowns")], [True])

    # Dock back inline: zoomable remains true, zoom in and Alt+0 resets cleanly.
    self.click(c, self.card(mid) + ' .lw-tool[aria-label="Dock widget"]')
    c.wait_for(f"!document.querySelector({k}).matches('.is-floating')", timeout=4)
    self.click_frame(c, mid, dx=40, dy=22)
    self._arm_alt(c)
    fx, fy = self._center(c, self.card(mid) + ' iframe')
    self._wheel(c, fx, fy, dy=-160, count=2, modifiers=1)
    c.wait_for("viewportScale() > 1.5", timeout=6)
    _key(c, 'keyDown', '\u00ba' if IS_MAC else '0', 'Digit0', 48, modifiers=1)
    _key(c, 'keyUp', '\u00ba' if IS_MAC else '0', 'Digit0', 48, modifiers=1)
    _key(c, 'keyUp', 'Alt', 'AltLeft', 18, modifiers=0)
    c.wait_for("viewportScale() === 1", timeout=4)

    # Dynamic mqViewportZoom media transition (1440 -> 800 -> 1440) syncs zoomable into open inline widget.
    c.send('Emulation.setDeviceMetricsOverride', {'width': 800, 'height': 900, 'deviceScaleFactor': 1, 'mobile': False})
    time.sleep(0.08)
    self.frame_eval(c, 'Probe364', "window.__altKeyups = []; window.__altZeroKeydowns = []; true")
    _key(c, 'rawKeyDown', 'Alt', 'AltLeft', 18, modifiers=1)
    self.assertFalse(c.eval("document.documentElement.classList.contains('lw-zoom-armed')"))
    _key(c, 'keyDown', '\u00ba' if IS_MAC else '0', 'Digit0', 48, modifiers=1)
    _key(c, 'keyUp', '\u00ba' if IS_MAC else '0', 'Digit0', 48, modifiers=1)
    _key(c, 'keyUp', 'Alt', 'AltLeft', 18, modifiers=0)
    self.assertEqual([x['defaultPrevented'] for x in self.frame_eval(c, 'Probe364', "window.__altKeyups")], [False])
    self.assertEqual([x['defaultPrevented'] for x in self.frame_eval(c, 'Probe364', "window.__altZeroKeydowns")], [False])
    c.send('Emulation.setDeviceMetricsOverride', {'width': 1440, 'height': 900, 'deviceScaleFactor': 1, 'mobile': False})
    time.sleep(0.08)
    _key(c, 'rawKeyDown', 'Alt', 'AltLeft', 18, modifiers=1)
    c.wait_for("document.documentElement.classList.contains('lw-zoom-armed')", timeout=3)
    _key(c, 'keyUp', 'Alt', 'AltLeft', 18, modifiers=0)
    self.clean(c)
    c.close()

    # Mobile 390x844 page: inline iframe never arms, Alt and Alt+0 never preventDefault, viewport keys clean.
    cm = self.page(390, 844, mobile=True)
    self.open_conv(cm)
    self.show(cm, mid)
    self.ready(cm, mid)
    self.assertEqual(self.frame_eval(cm, 'Probe364', "Object.keys(LyraWidget.viewport).sort()"), expected_vp_keys)
    self.click_frame(cm, mid, dx=150, dy=22)
    cm.wait_for(f"document.activeElement === document.querySelector({json.dumps(self.card(mid) + ' iframe')})", timeout=4)
    self.assertTrue(self.frame_eval(cm, 'Probe364', "document.getElementById('draft').focus(); window.__altKeyups = []; window.__altZeroKeydowns = []; document.hasFocus()"))
    _key(cm, 'rawKeyDown', 'Alt', 'AltLeft', 18, modifiers=1)
    self.assertFalse(cm.eval("document.documentElement.classList.contains('lw-zoom-armed')"))
    _key(cm, 'keyDown', '\u00ba' if IS_MAC else '0', 'Digit0', 48, modifiers=1)
    _key(cm, 'keyUp', '\u00ba' if IS_MAC else '0', 'Digit0', 48, modifiers=1)
    _key(cm, 'keyUp', 'Alt', 'AltLeft', 18, modifiers=0)
    self.assertEqual([x['defaultPrevented'] for x in self.frame_eval(cm, 'Probe364', "window.__altKeyups")], [False])
    self.assertEqual([x['defaultPrevented'] for x in self.frame_eval(cm, 'Probe364', "window.__altZeroKeydowns")], [False])
    self.clean(cm)

  def test_modal_blocking_does_not_poison_zoomable_and_blocks_live_zoom(self):
    # 1. Widget mounting while #imgpop-dialog[open] is active must still get zoomable=true once dismissed.
    c = self.page()
    self.open_conv(c)
    c.wait_for("!!window.LyraViewportZoom", timeout=8)
    c.eval("MOD.lazy.load('imgpop').then(() => true)")
    c.wait_for("!!window.LyraImgPop", timeout=6)
    c.eval("window.LyraImgPop.open('/static/favicon.svg', { alt: 'R3 mount modal' }); true")
    c.wait_for("!!document.getElementById('imgpop-dialog')?.open", timeout=4)

    mid = self.probe()['id']
    self.show(c, mid)
    self.ready(c, mid)
    self.watch_loads(c, mid)

    c.eval("window.LyraImgPop.close(); true")
    c.wait_for("!document.getElementById('imgpop-dialog')?.open", timeout=4)
    self.assertTrue(self.same_frame(c, mid))

    self.click_frame(c, mid, dx=40, dy=22)
    c.wait_for(f"document.activeElement === document.querySelector({json.dumps(self.card(mid) + ' iframe')})", timeout=4)
    self.frame_eval(c, 'Probe364', "window.__wheels = 0; true")
    self._arm_alt(c)
    fx, fy = self._center(c, self.card(mid) + ' iframe')
    self._wheel(c, fx, fy, dy=-160, count=2, modifiers=1)
    c.wait_for("viewportScale() > 1.5 && !$('zoom-hud').hidden", timeout=6)
    self._disarm_alt(c)
    self.assertEqual(self.frame_eval(c, 'Probe364', 'window.__wheels'), 0)

    _key(c, 'rawKeyDown', 'Alt', 'AltLeft', 18, modifiers=1)
    c.wait_for("document.documentElement.classList.contains('lw-zoom-armed')", timeout=3)
    _key(c, 'keyDown', '\u00ba' if IS_MAC else '0', 'Digit0', 48, modifiers=1)
    _key(c, 'keyUp', '\u00ba' if IS_MAC else '0', 'Digit0', 48, modifiers=1)
    _key(c, 'keyUp', 'Alt', 'AltLeft', 18, modifiers=0)
    c.wait_for("viewportScale() === 1 && $('zoom-hud').hidden", timeout=4)

    # 2. Live host-side zoomBlocked() still blocks arming, wheel zoom, and Alt+0 reset while dialog[open].is-gantt / #imgpop-dialog[open] is open.
    self.click_frame(c, mid, dx=40, dy=22)
    self._arm_alt(c)
    self._wheel(c, fx, fy, dy=-160, count=2, modifiers=1)
    c.wait_for("viewportScale() > 1.5", timeout=6)
    self._disarm_alt(c)
    s_zoomed = c.eval("viewportScale()")

    c.eval("""(() => {
      const d = document.createElement('dialog');
      d.className = 'is-gantt';
      d.id = 'r3-gantt-modal';
      d.style.cssText = 'position:fixed;left:0;top:0;width:4px;height:4px;padding:0;margin:0;border:0;opacity:0;pointer-events:none;';
      document.body.appendChild(d);
      d.show();
      return true;
    })()""")
    c.wait_for("!!document.querySelector('dialog[open].is-gantt')", timeout=3)
    self.click_frame(c, mid, dx=40, dy=22)
    c.wait_for(f"document.activeElement === document.querySelector({json.dumps(self.card(mid) + ' iframe')})", timeout=4)
    _key(c, 'rawKeyDown', 'Alt', 'AltLeft', 18, modifiers=1)
    time.sleep(0.08)
    self.assertFalse(c.eval("document.documentElement.classList.contains('lw-zoom-armed')"))
    fx, fy = self._center(c, self.card(mid) + ' iframe')
    self._wheel(c, fx, fy, dy=-160, count=2, modifiers=1)
    _key(c, 'keyDown', '\u00ba' if IS_MAC else '0', 'Digit0', 48, modifiers=1)
    _key(c, 'keyUp', '\u00ba' if IS_MAC else '0', 'Digit0', 48, modifiers=1)
    _key(c, 'keyUp', 'Alt', 'AltLeft', 18, modifiers=0)
    time.sleep(0.08)
    self.assertAlmostEqual(c.eval("viewportScale()"), s_zoomed, delta=0.01)
    c.eval("document.getElementById('r3-gantt-modal')?.close(); document.getElementById('r3-gantt-modal')?.remove(); true")

    c.eval("window.LyraImgPop.open('/static/favicon.svg', { alt: 'R3 live block modal' }); true")
    c.wait_for("!!document.getElementById('imgpop-dialog')?.open", timeout=4)
    _key(c, 'rawKeyDown', 'Alt', 'AltLeft', 18, modifiers=1)
    time.sleep(0.08)
    self.assertFalse(c.eval("document.documentElement.classList.contains('lw-zoom-armed')"))
    self._wheel(c, 500, 400, dy=-160, count=2, modifiers=1)
    _key(c, 'keyDown', '\u00ba' if IS_MAC else '0', 'Digit0', 48, modifiers=1)
    _key(c, 'keyUp', '\u00ba' if IS_MAC else '0', 'Digit0', 48, modifiers=1)
    _key(c, 'keyUp', 'Alt', 'AltLeft', 18, modifiers=0)
    time.sleep(0.08)
    self.assertAlmostEqual(c.eval("viewportScale()"), s_zoomed, delta=0.01)
    c.eval("window.LyraImgPop.close(); true")
    c.wait_for("!document.getElementById('imgpop-dialog')?.open", timeout=4)

    self.click_frame(c, mid, dx=40, dy=22)
    _key(c, 'rawKeyDown', 'Alt', 'AltLeft', 18, modifiers=1)
    c.wait_for("document.documentElement.classList.contains('lw-zoom-armed')", timeout=3)
    _key(c, 'keyDown', '\u00ba' if IS_MAC else '0', 'Digit0', 48, modifiers=1)
    _key(c, 'keyUp', '\u00ba' if IS_MAC else '0', 'Digit0', 48, modifiers=1)
    _key(c, 'keyUp', 'Alt', 'AltLeft', 18, modifiers=0)
    c.wait_for("viewportScale() === 1 && $('zoom-hud').hidden", timeout=4)
    self.assertTrue(self.same_frame(c, mid))

    # 3. Crossing 800 -> 1440 while #imgpop-dialog[open] is active syncs zoomable=true so dismiss works with zero reload.
    c.send('Emulation.setDeviceMetricsOverride', {'width': 800, 'height': 900, 'deviceScaleFactor': 1, 'mobile': False})
    time.sleep(0.08)
    self.click_frame(c, mid, dx=40, dy=22)
    _key(c, 'rawKeyDown', 'Alt', 'AltLeft', 18, modifiers=1)
    time.sleep(0.05)
    self.assertFalse(c.eval("document.documentElement.classList.contains('lw-zoom-armed')"))
    _key(c, 'keyUp', 'Alt', 'AltLeft', 18, modifiers=0)

    c.eval("window.LyraImgPop.open('/static/favicon.svg', { alt: 'R3 resize modal' }); true")
    c.wait_for("!!document.getElementById('imgpop-dialog')?.open", timeout=4)
    c.send('Emulation.setDeviceMetricsOverride', {'width': 1440, 'height': 900, 'deviceScaleFactor': 1, 'mobile': False})
    time.sleep(0.08)
    c.eval("window.LyraImgPop.close(); true")
    c.wait_for("!document.getElementById('imgpop-dialog')?.open", timeout=4)
    self.assertTrue(self.same_frame(c, mid))

    self.click_frame(c, mid, dx=40, dy=22)
    c.wait_for(f"document.activeElement === document.querySelector({json.dumps(self.card(mid) + ' iframe')})", timeout=4)
    self.frame_eval(c, 'Probe364', "window.__wheels = 0; true")
    self._arm_alt(c)
    fx, fy = self._center(c, self.card(mid) + ' iframe')
    self._wheel(c, fx, fy, dy=-160, count=2, modifiers=1)
    c.wait_for("viewportScale() > 1.5 && !$('zoom-hud').hidden", timeout=6)
    self._disarm_alt(c)
    self.assertEqual(self.frame_eval(c, 'Probe364', 'window.__wheels'), 0)

    _key(c, 'rawKeyDown', 'Alt', 'AltLeft', 18, modifiers=1)
    c.wait_for("document.documentElement.classList.contains('lw-zoom-armed')", timeout=3)
    _key(c, 'keyDown', '\u00ba' if IS_MAC else '0', 'Digit0', 48, modifiers=1)
    _key(c, 'keyUp', '\u00ba' if IS_MAC else '0', 'Digit0', 48, modifiers=1)
    _key(c, 'keyUp', 'Alt', 'AltLeft', 18, modifiers=0)
    c.wait_for("viewportScale() === 1 && $('zoom-hud').hidden", timeout=4)
    self.assertTrue(self.same_frame(c, mid))
    self.clean(c)


if __name__ == '__main__':
  unittest.main()
