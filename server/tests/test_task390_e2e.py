"""Isolated headless Chromium E2E tests for Task #390:
Floating widget drag & resize snap-back fix on pointer capture loss, pointercancel, and blur.

Covers both drag (.lw-head) and resize (.lw-grip), for both staged (#widget-stage) and
non-staged (showPopover()) floating cards, at 100% and zoomed (viewportScale() >= 1.8):
  (a) lostpointercapture without pointerup AND before same-tick pointerup -> commits, persists
  (b) lostpointercapture with buttons===1 -> continues via window listeners, commits on pointerup
      (plus stray pointerId events are ignored)
  (c) pointercancel mid-drag/resize -> commits, no snap-back
  (d) window blur mid-drag/resize -> commits, no snap-back, clears is-lw-dragging
  (e) setPointerCapture throwing -> drag/resize still works via window listeners and commits
  (f) Escape mid-drag and mid-resize -> reverts to r0, releases capture, restores iframe.pointerEvents
  Plus dragstart prevention on .lw-head / .lw-grip and user-select: none on .lw-grip.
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
from cdp import Chrome  # noqa: E402

FLOAT_PREFIX = 'lyra.widgets.floatRect.v1:'
WIDGET_HTML = (
  '<!doctype html><html><body style="margin:0;padding:8px">'
  '<p>Synthetic float drag/resize widget</p>'
  '</body></html>'
)


def _key(c, typ, key, code, vk, modifiers=0):
  c.send('Input.dispatchKeyEvent', {
    'type': typ, 'key': key, 'code': code, 'windowsVirtualKeyCode': vk,
    'nativeVirtualKeyCode': vk, 'modifiers': modifiers,
  })


def _wheel(c, x, y, dy, count=3, modifiers=1):
  for _ in range(count):
    c.send('Input.dispatchMouseEvent', {
      'type': 'mouseWheel', 'x': x, 'y': y, 'deltaX': 0, 'deltaY': dy, 'modifiers': modifiers,
    })
    time.sleep(0.03)


def _drag(c, x0, y0, dx, dy, steps=5, release=False):
  c.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': x0, 'y': y0, 'button': 'none', 'buttons': 0})
  c.send('Input.dispatchMouseEvent', {'type': 'mousePressed', 'x': x0, 'y': y0, 'button': 'left', 'buttons': 1, 'clickCount': 1})
  for i in range(1, steps + 1):
    nx = x0 + dx * i / steps
    ny = y0 + dy * i / steps
    c.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': nx, 'y': ny, 'button': 'left', 'buttons': 1})
    time.sleep(0.015)
  if release:
    c.send('Input.dispatchMouseEvent', {'type': 'mouseReleased', 'x': x0 + dx, 'y': y0 + dy, 'button': 'left', 'buttons': 0, 'clickCount': 1})


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task390FloatDragSnapbackE2E(unittest.TestCase):
  def setUp(self):
    self.home = board.SeededBoard()
    self.addCleanup(self.home.close)
    self.home.seed()
    self.conv = self.home.task_conv

  def _send_widget(self, title='Float Probe'):
    return self.home.agents['dario'].call('POST', f'/api/v1/conversations/{self.conv}/widgets', {
      'html': WIDGET_HTML,
      'mode': 'live',
      'title': title,
      'summary': f'Summary for {title}.',
      'height_hint': 220,
      'public': {'n': 1},
    })['message']

  def _open_page(self, widget_key, init_rect=None):
    rect = init_rect or {'x': 260, 'y': 180, 'w': 360, 'h': 240}
    c = Chrome().open_page(1440, 900, mobile=False)
    self.addCleanup(c.close)
    c.send('Emulation.setDeviceMetricsOverride', {
      'width': 1440, 'height': 900, 'deviceScaleFactor': 1, 'mobile': False,
    })
    c.send('Page.addScriptToEvaluateOnNewDocument', {'source': f"""
      window.__errs = [];
      window.__csp = [];
      window.addEventListener('error', (e) => window.__errs.push(String(e.message || e.error || e)));
      window.addEventListener('unhandledrejection', (e) => window.__errs.push(String(e.reason || e)));
      document.addEventListener('securitypolicyviolation', (e) => window.__csp.push(e.violatedDirective + ':' + e.blockedURI));
      localStorage.setItem({json.dumps(FLOAT_PREFIX + widget_key)}, JSON.stringify({json.dumps(rect)}));
    """})
    name, _, val = self.home.owner.cookie.partition('=')
    c.send('Network.setCookie', {'name': name, 'value': val, 'domain': '127.0.0.1', 'path': '/'})
    c.navigate(self.home.base + '/')
    c.wait_for('!!S.board', timeout=12)
    c.eval(f'setTab("chats"); openConv({int(self.conv)}); true')
    c.wait_for('typeof widgetsUI !== "undefined" && !!widgetsUI && document.querySelectorAll("#messages .msg").length >= 1', timeout=10)
    return c

  def _assert_clean(self, c):
    res = c.eval('({ errs: window.__errs || [], csp: window.__csp || [] })')
    self.assertEqual(res['errs'], [], f'JS errors: {res["errs"]}')
    self.assertEqual(res['csp'], [], f'CSP violations: {res["csp"]}')

  def _open_staged_float(self, c, msg):
    mid = msg['id']
    c.eval(f'widgetsUI.openRuntime({mid}, {{ convId: {self.conv}, focus: true }}), true')
    sel = f'#widget-stage .lw-card.is-staged.is-floating[data-widget-mid="{mid}"]'
    c.wait_for(f'!!document.querySelector({json.dumps(sel)}) && !!document.querySelector({json.dumps(sel + " iframe")})', timeout=12)
    self._wait_raf(c)
    self._install_pid_spy(c, sel)
    return sel

  def _open_non_staged_float(self, c, msg):
    mid = msg['id']
    msg_js = json.dumps(msg)
    c.eval(f"""(() => {{
      let host = document.getElementById('t390-ext-slot');
      if (host) host.remove();
      host = document.createElement('div');
      host.id = 't390-ext-slot';
      const inner = document.createElement('div');
      host.appendChild(inner);
      document.getElementById('messages').appendChild(host);
      widgetsUI.mount(inner, {msg_js}, {{ scope: 'ext:test', convId: {self.conv} }});
      return true;
    }})()""")
    slot_sel = '#t390-ext-slot .lw-card'
    c.wait_for(f'!!document.querySelector({json.dumps(slot_sel + " .lw-tool.float")})', timeout=10)
    c.eval(f'document.querySelector({json.dumps(slot_sel + " .lw-tool.float")}).click(), true')
    sel = f'.lw-card.is-floating:not(.is-staged)[data-widget-mid="{mid}"]'
    c.wait_for(f'!!document.querySelector({json.dumps(sel)}) && !!document.querySelector({json.dumps(sel + " iframe")})', timeout=12)
    self._wait_raf(c)
    self._install_pid_spy(c, sel)
    return sel

  def _install_pid_spy(self, c, sel):
    s = json.dumps(sel)
    c.eval(f"""(() => {{
      const card = document.querySelector({s});
      window.__t390Pid = null;
      for (const part of ['.lw-head', '.lw-grip']) {{
        const el = card.querySelector(part);
        el.addEventListener('pointerdown', (e) => {{ window.__t390Pid = e.pointerId; }}, true);
      }}
      return true;
    }})()""")

  def _wait_raf(self, c):
    c.eval('new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(() => r(true))))')

  def _rect(self, c, sel):
    s = json.dumps(sel)
    return c.eval(f"""(() => {{
      const card = document.querySelector({s});
      const title = card.querySelector('.lw-title').getBoundingClientRect();
      const grip = card.querySelector('.lw-grip').getBoundingClientRect();
      const key = card._lw ? card._lw.key : null;
      const saved = key ? JSON.parse(localStorage.getItem({json.dumps(FLOAT_PREFIX)} + key) || 'null') : null;
      const pe = getComputedStyle(card.querySelector('iframe')).pointerEvents;
      return {{
        left: parseFloat(card.style.left) || 0,
        top: parseFloat(card.style.top) || 0,
        width: parseFloat(card.style.width) || card.offsetWidth,
        height: parseFloat(card.style.height) || card.offsetHeight,
        hx: title.left + Math.min(20, title.width / 2), hy: title.top + title.height / 2,
        gx: grip.left + grip.width / 2, gy: grip.top + grip.height / 2,
        saved, pe,
        dragging: document.body.classList.contains('is-lw-dragging'),
      }};
    }})()""")

  def _zoom_in(self, c):
    _key(c, 'rawKeyDown', 'Alt', 'AltLeft', 18, modifiers=1)
    _wheel(c, 720, 450, dy=-160, count=3, modifiers=1)
    c.wait_for('viewportScale() >= 1.8', timeout=6)
    _key(c, 'keyUp', 'Alt', 'AltLeft', 18, modifiers=0)
    self._wait_raf(c)

  def _start_gesture(self, c, sel, mode, dx, dy):
    r0 = self._rect(c, sel)
    x0, y0 = (r0['hx'], r0['hy']) if mode == 'drag' else (r0['gx'], r0['gy'])
    _drag(c, x0, y0, dx, dy, steps=5, release=False)
    self._wait_raf(c)
    self.assertTrue(c.eval('document.body.classList.contains("is-lw-dragging")'), f'{mode} did not enter dragging state')
    rmid = self._rect(c, sel)
    return r0, rmid, (x0 + dx, y0 + dy)

  def _assert_committed(self, label, r0, r_after, mode):
    self.assertFalse(r_after['dragging'], f'{label}: is-lw-dragging stayed set')
    self.assertEqual(r_after['pe'], 'auto', f'{label}: iframe.pointerEvents not restored')
    self.assertIsNotNone(r_after['saved'], f'{label}: localStorage float rect missing')
    if mode == 'drag':
      self.assertGreater(abs(r_after['left'] - r0['left']), 15, f'{label}: drag snapped back X: {r0} -> {r_after}')
      self.assertGreater(abs(r_after['top'] - r0['top']), 15, f'{label}: drag snapped back Y: {r0} -> {r_after}')
    else:
      self.assertGreater(abs(r_after['width'] - r0['width']), 15, f'{label}: resize snapped back W: {r0} -> {r_after}')
      self.assertGreater(abs(r_after['height'] - r0['height']), 15, f'{label}: resize snapped back H: {r0} -> {r_after}')

  def _assert_saved_matches_moved(self, label, r_after, mode, _scale):
    # Verify localStorage persisted the moved/resized CSS layout rect (not the stale pre-gesture rect).
    sv = r_after['saved']
    self.assertIsNotNone(sv, f'{label}: missing saved rect')
    if mode == 'drag':
      self.assertAlmostEqual(sv['x'], r_after['left'], delta=2, msg=f'{label}: {sv} vs {r_after}')
      self.assertAlmostEqual(sv['y'], r_after['top'], delta=2, msg=f'{label}: {sv} vs {r_after}')
    else:
      self.assertAlmostEqual(sv['w'], r_after['width'], delta=2, msg=f'{label}: {sv} vs {r_after}')
      self.assertAlmostEqual(sv['h'], r_after['height'], delta=2, msg=f'{label}: {sv} vs {r_after}')

  def _run_matrix(self, c, sel, prefix):
    s = json.dumps(sel)
    scale = c.eval('typeof viewportScale === "function" ? viewportScale() : 1')

    # CSS user-select on .lw-grip + dragstart prevention on .lw-head & .lw-grip.
    hygiene = c.eval(f"""(() => {{
      const card = document.querySelector({s});
      const grip = card.querySelector('.lw-grip');
      const head = card.querySelector('.lw-head');
      const gcs = getComputedStyle(grip);
      const evH = new Event('dragstart', {{ bubbles: true, cancelable: true }});
      const evG = new Event('dragstart', {{ bubbles: true, cancelable: true }});
      head.dispatchEvent(evH);
      grip.dispatchEvent(evG);
      return {{
        gripSelect: gcs.userSelect,
        headPrevented: evH.defaultPrevented,
        gripPrevented: evG.defaultPrevented,
      }};
    }})()""")
    self.assertEqual(hygiene['gripSelect'], 'none', f'{prefix}: {hygiene}')
    self.assertTrue(hygiene['headPrevented'], f'{prefix}: head dragstart not prevented')
    self.assertTrue(hygiene['gripPrevented'], f'{prefix}: grip dragstart not prevented')

    step_scale = max(1.0, min(scale, 2.2))
    for mode, part, base_dx, base_dy in (('drag', '.lw-head', 48, 36), ('resize', '.lw-grip', 54, 42)):
      lbl = f'{prefix}-{mode}'
      dx, dy = round(base_dx * step_scale), round(base_dy * step_scale)
      ex_dx, ex_dy = round(30 * step_scale), round(24 * step_scale)

      # (a1) lostpointercapture (buttons=0) without pointerup -> commits after 0ms fallback timer.
      r0, _rmid, _pt = self._start_gesture(c, sel, mode, dx, dy)
      c.eval(f"""(() => {{
        const el = document.querySelector({s} + ' {part}');
        el.dispatchEvent(new PointerEvent('lostpointercapture', {{ pointerId: window.__t390Pid, buttons: 0 }}));
        return true;
      }})()""")
      c.wait_for('!document.body.classList.contains("is-lw-dragging")', timeout=3)
      ra = self._rect(c, sel)
      self._assert_committed(f'{lbl}-a-lost-no-up', r0, ra, mode)
      self._assert_saved_matches_moved(f'{lbl}-a-lost-no-up', ra, mode, scale)

      # (a2) lostpointercapture (buttons=0) followed in same tick by pointerup at final coords -> final coords win.
      r0, _rmid, (ex, ey) = self._start_gesture(c, sel, mode, -dx, -dy)
      fx, fy = ex - ex_dx, ey - ex_dy
      c.eval(f"""(() => {{
        const el = document.querySelector({s} + ' {part}');
        el.dispatchEvent(new PointerEvent('lostpointercapture', {{ pointerId: window.__t390Pid, buttons: 0 }}));
        window.dispatchEvent(new PointerEvent('pointerup', {{
          pointerId: window.__t390Pid, button: 0, buttons: 0, clientX: {fx}, clientY: {fy}, bubbles: true, cancelable: true,
        }}));
        return true;
      }})()""")
      c.wait_for('!document.body.classList.contains("is-lw-dragging")', timeout=3)
      ra2 = self._rect(c, sel)
      self._assert_committed(f'{lbl}-a-lost-before-up', r0, ra2, mode)
      if mode == 'drag':
        self.assertGreater(_rmid['left'] - ra2['left'], 8, f'{lbl}-a2: final pointerup coords lost: {_rmid} -> {ra2}')
      else:
        self.assertGreater(_rmid['width'] - ra2['width'], 8, f'{lbl}-a2: final pointerup coords lost: {_rmid} -> {ra2}')

      # (b) lostpointercapture with buttons===1 -> keeps tracking via window; stray pointerId ignored.
      r0, rmid, (ex, ey) = self._start_gesture(c, sel, mode, dx, dy)
      c.eval(f"""(() => {{
        const el = document.querySelector({s} + ' {part}');
        el.dispatchEvent(new PointerEvent('lostpointercapture', {{ pointerId: window.__t390Pid, buttons: 1 }}));
        // Stray pointerId events must be ignored completely.
        const stray = window.__t390Pid + 99;
        window.dispatchEvent(new PointerEvent('pointermove', {{ pointerId: stray, buttons: 1, clientX: 5, clientY: 5, bubbles: true }}));
        window.dispatchEvent(new PointerEvent('pointerup', {{ pointerId: stray, buttons: 0, clientX: 5, clientY: 5, bubbles: true }}));
        window.dispatchEvent(new PointerEvent('pointercancel', {{ pointerId: stray, bubbles: true }}));
        el.dispatchEvent(new PointerEvent('lostpointercapture', {{ pointerId: stray, buttons: 0 }}));
        return true;
      }})()""")
      self.assertTrue(c.eval('document.body.classList.contains("is-lw-dragging")'), f'{lbl}-b: buttons=1 lost capture ended drag')
      # Move far outside the element and release via window capture listeners.
      fx2, fy2 = ex + round(44 * step_scale), ey + round(34 * step_scale)
      c.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': fx2, 'y': fy2, 'button': 'left', 'buttons': 1})
      self._wait_raf(c)
      c.send('Input.dispatchMouseEvent', {'type': 'mouseReleased', 'x': fx2, 'y': fy2, 'button': 'left', 'buttons': 0, 'clickCount': 1})
      c.wait_for('!document.body.classList.contains("is-lw-dragging")', timeout=3)
      rb = self._rect(c, sel)
      self._assert_committed(f'{lbl}-b-lost-buttons1', r0, rb, mode)
      if mode == 'drag':
        self.assertGreater(rb['left'] - rmid['left'], 10, f'{lbl}-b: window move did not advance drag: {rmid} -> {rb}')
      else:
        self.assertGreater(rb['width'] - rmid['width'], 10, f'{lbl}-b: window move did not advance resize: {rmid} -> {rb}')

      # (c) pointercancel mid-drag/resize -> commits, no snap-back.
      r0, _rmid, _pt = self._start_gesture(c, sel, mode, -dx, -dy)
      c.eval(f"""(() => {{
        const el = document.querySelector({s} + ' {part}');
        el.dispatchEvent(new PointerEvent('pointercancel', {{ pointerId: window.__t390Pid, bubbles: true }}));
        return true;
      }})()""")
      c.wait_for('!document.body.classList.contains("is-lw-dragging")', timeout=3)
      rc = self._rect(c, sel)
      self._assert_committed(f'{lbl}-c-pointercancel', r0, rc, mode)

      # (d) window blur mid-drag/resize -> commits, no snap-back, clears is-lw-dragging.
      r0, _rmid, _pt = self._start_gesture(c, sel, mode, dx, dy)
      c.eval('window.dispatchEvent(new Event("blur")), true')
      c.wait_for('!document.body.classList.contains("is-lw-dragging")', timeout=3)
      rd = self._rect(c, sel)
      self._assert_committed(f'{lbl}-d-blur', r0, rd, mode)

      # (e) setPointerCapture throwing -> drag/resize still works via window listeners and commits.
      c.eval(f"""(() => {{
        const el = document.querySelector({s} + ' {part}');
        el.__origCap = el.setPointerCapture;
        el.setPointerCapture = () => {{ throw new DOMException('blocked', 'NotFoundError'); }};
        return true;
      }})()""")
      r0, _rmid, _pt = self._start_gesture(c, sel, mode, -dx, -dy)
      c.send('Input.dispatchMouseEvent', {'type': 'mouseReleased', 'x': _pt[0], 'y': _pt[1], 'button': 'left', 'buttons': 0, 'clickCount': 1})
      c.wait_for('!document.body.classList.contains("is-lw-dragging")', timeout=3)
      re_res = self._rect(c, sel)
      c.eval(f"""(() => {{
        const el = document.querySelector({s} + ' {part}');
        if (el.__origCap) {{ el.setPointerCapture = el.__origCap; delete el.__origCap; }}
        return true;
      }})()""")
      self._assert_committed(f'{lbl}-e-cap-throw', r0, re_res, mode)

      # (f) Explicit Escape mid-drag/resize -> reverts to r0, releases capture, restores iframe.pointerEvents.
      r0, _rmid, _pt = self._start_gesture(c, sel, mode, dx, dy)
      _key(c, 'rawKeyDown', 'Escape', 'Escape', 27)
      _key(c, 'keyUp', 'Escape', 'Escape', 27)
      c.wait_for('!document.body.classList.contains("is-lw-dragging")', timeout=3)
      rf = self._rect(c, sel)
      cap_held = c.eval(f'document.querySelector({s} + " {part}").hasPointerCapture(window.__t390Pid)')
      self.assertFalse(cap_held, f'{lbl}-f: Escape did not release pointer capture')
      self.assertEqual(rf['pe'], 'auto', f'{lbl}-f: iframe.pointerEvents not restored')
      self.assertAlmostEqual(rf['left'], r0['left'], delta=1.5, msg=f'{lbl}-f: Escape did not revert X: {r0} vs {rf}')
      self.assertAlmostEqual(rf['top'], r0['top'], delta=1.5, msg=f'{lbl}-f: Escape did not revert Y: {r0} vs {rf}')
      self.assertAlmostEqual(rf['width'], r0['width'], delta=1.5, msg=f'{lbl}-f: Escape did not revert W: {r0} vs {rf}')
      self.assertAlmostEqual(rf['height'], r0['height'], delta=1.5, msg=f'{lbl}-f: Escape did not revert H: {r0} vs {rf}')

  def test_staged_100pct_drag_and_resize_all_scenarios(self):
    msg = self._send_widget('Staged 100%')
    c = self._open_page(f'local:{msg["id"]}')
    sel = self._open_staged_float(c, msg)
    self._run_matrix(c, sel, 'staged-100')
    self._assert_clean(c)

  def test_non_staged_100pct_drag_and_resize_all_scenarios(self):
    msg = self._send_widget('NonStaged 100%')
    c = self._open_page(f'ext:test:{msg["id"]}')
    sel = self._open_non_staged_float(c, msg)
    self._run_matrix(c, sel, 'nonstaged-100')
    self._assert_clean(c)

  def test_zoomed_staged_and_non_staged_drag_and_resize(self):
    m1 = self._send_widget('Staged Zoom')
    c1 = self._open_page(f'local:{m1["id"]}', init_rect={'x': 560, 'y': 310, 'w': 320, 'h': 220})
    sel1 = self._open_staged_float(c1, m1)
    self._zoom_in(c1)
    self._run_matrix(c1, sel1, 'staged-zoom')
    self._assert_clean(c1)

    m2 = self._send_widget('NonStaged Zoom')
    c2 = self._open_page(f'ext:test:{m2["id"]}', init_rect={'x': 560, 'y': 310, 'w': 320, 'h': 220})
    sel2 = self._open_non_staged_float(c2, m2)
    self._zoom_in(c2)
    self._run_matrix(c2, sel2, 'nonstaged-zoom')
    self._assert_clean(c2)


if __name__ == '__main__':
  unittest.main()
