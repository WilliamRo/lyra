"""Isolated headless Chromium E2E tests for Task #396:
Per-app floating widget shape & position memory in localStorage ('lyra.widgets.floatRect.v1:<key>').

Covers:
  (a) Distinct portrait (A) and wide landscape (B) shapes persist independently across
      close/reopen and full page reload with monotonic MRU timestamps; legacy sessionStorage
      'lyra.widgets.float' is ignored.
  (b) Unsaved Widget C opens at defaultRect() dimensions (cascaded position only, never inherits
      another widget's custom resized shape) and writes nothing to localStorage.
  (c) Cancelled drag/resize (Escape on unsaved & saved, minimize mid-drag on saved) does not
      write or overwrite localStorage.
  (d) Out-of-bounds stored rect clamps safely inside a smaller viewport.
  (e) Bounded 200-entry MRU eviction prunes corrupted JSON and invalid rects before omitted-t
      (t=0) and older valid entries while leaving unrelated keys untouched; throwing localStorage
      (getItem/setItem/key/removeItem) keeps float gestures working.
  (f) True two-target concurrent pointerup commits across independent CDP targets sharing an
      origin (including at-cap 200 -> 202 eviction) preserve both updated rects after reload.
  (g) Selective localStorage.getItem throws while setItem works preserve existing rects and
      abort eviction immediately (both immediate and mid-scan throw at > 200 entries).
  (h) Zero JS errors and zero CSP violations across all cases.
"""

import json
import os
from pathlib import Path
import sys
import threading
import time
import unittest

TESTS = Path(__file__).resolve().parent
for _p in (TESTS.parent, TESTS, TESTS / 'js'):
  if str(_p) not in sys.path:
    sys.path.insert(0, str(_p))

import qa_board as board  # noqa: E402
from cdp import CDPError, Chrome  # noqa: E402

FLOAT_RECT_PREFIX = 'lyra.widgets.floatRect.v1:'
FLOAT_RECT_LOCK = 'lyra.widgets.floatRect.v1'
FLOAT_RECT_SEQ_KEY = 'lyra.widgets.floatRectSeq.v1'
LEGACY_FLOAT_KEY = 'lyra.widgets.float'
WIDGET_HTML = (
  '<!doctype html><html><body style="margin:0;padding:8px">'
  '<p>Synthetic per-app float memory widget</p>'
  '</body></html>'
)


def _rect_key(widget_key):
  return FLOAT_RECT_PREFIX + widget_key


def _key(c, typ, key, code, vk):
  c.send('Input.dispatchKeyEvent', {
    'type': typ, 'key': key, 'code': code, 'windowsVirtualKeyCode': vk,
    'nativeVirtualKeyCode': vk, 'modifiers': 0,
  })


def _drag(c, x0, y0, dx, dy, steps=6, release=True):
  c.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': x0, 'y': y0, 'button': 'none', 'buttons': 0})
  c.send('Input.dispatchMouseEvent', {'type': 'mousePressed', 'x': x0, 'y': y0, 'button': 'left', 'buttons': 1, 'clickCount': 1})
  for i in range(1, steps + 1):
    nx = x0 + dx * i / steps
    ny = y0 + dy * i / steps
    c.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': nx, 'y': ny, 'button': 'left', 'buttons': 1})
    time.sleep(0.015)
  if release:
    c.send('Input.dispatchMouseEvent', {'type': 'mouseReleased', 'x': x0 + dx, 'y': y0 + dy, 'button': 'left', 'buttons': 0, 'clickCount': 1})


class _TabProxy:
  """Secondary CDP page target sharing a Chrome instance's browser context (origin/cookies/localStorage)."""

  def __init__(self, base_chrome, width=1440, height=900, mobile=False, dpr=1):
    self._browser = base_chrome._browser
    self.events = []
    self._events_lock = threading.Lock()
    self._navigations = {}
    params = {'url': 'about:blank'}
    if base_chrome.browser_context_id:
      params['browserContextId'] = base_chrome.browser_context_id
    target = self._browser.send('Target.createTarget', params, session_id=None, timeout=30)['targetId']
    base_chrome._targets.append(target)
    sid = self._browser.send('Target.attachToTarget', {'targetId': target, 'flatten': True}, session_id=None, timeout=30)['sessionId']
    base_chrome._sessions.add(sid)
    self._browser.register_session(sid, self)
    self.session = sid
    for m in ('Page.enable', 'Runtime.enable', 'Log.enable'):
      self.send(m)
    self.send('Page.setLifecycleEventsEnabled', {'enabled': True})
    self.send('Emulation.setDeviceMetricsOverride', {
      'width': width, 'height': height, 'deviceScaleFactor': dpr, 'mobile': mobile,
    })
    if mobile:
      self.send('Emulation.setTouchEmulationEnabled', {'enabled': True, 'maxTouchPoints': 5})
    self.send('Emulation.setFocusEmulationEnabled', {'enabled': True})

  def _on_event(self, msg):
    with self._events_lock:
      self.events.append(msg)

  def _events_since(self, start):
    with self._events_lock:
      return list(self.events[start:])

  def _event_count(self):
    with self._events_lock:
      return len(self.events)

  def send(self, method, params=None, session=True, timeout=30):
    sid = self.session if session else None
    return self._browser.send(method, params or {}, session_id=sid, timeout=timeout)

  def navigate(self, url, timeout=20):
    sid = self.session
    event_start = self._event_count()
    result = self.send('Page.navigate', {'url': url})
    self._navigations[sid] = {'requestedUrl': url, 'result': result}
    if result.get('errorText'):
      raise CDPError('page navigation failed' + self._navigation_diagnostics())
    loader = result.get('loaderId')
    if not loader:
      return
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
      for e in self._events_since(event_start):
        if e.get('method') == 'Page.lifecycleEvent' and e.get('sessionId') == sid:
          p = e['params']
          if p['name'] == 'load' and p['frameId'] == result['frameId'] and p['loaderId'] == loader:
            return
      time.sleep(0.05)
    raise CDPError('page load timed out' + self._navigation_diagnostics())

  def _navigation_diagnostics(self):
    nav = self._navigations.get(self.session)
    return '' if nav is None else '\nNavigation: ' + json.dumps(nav, ensure_ascii=False)

  def eval(self, expr, timeout=30):
    r = self.send('Runtime.evaluate', {
      'expression': expr, 'awaitPromise': True, 'returnByValue': True, 'userGesture': True,
    }, timeout=timeout)
    if 'exceptionDetails' in r:
      d = r['exceptionDetails']
      raise CDPError('eval failed: ' + str((d.get('exception') or {}).get('description') or d.get('text'))
                     + self._navigation_diagnostics())
    return r.get('result', {}).get('value')

  def _navigating(self, event_start):
    try:
      if self.eval('document.readyState') != 'complete':
        return True
    except CDPError as exc:
      if Chrome._context_lost(exc):
        return True
      raise
    return any(
      e.get('sessionId') == self.session and e.get('method') in (
        'Page.frameNavigated', 'Page.frameStartedLoading', 'Page.loadEventFired',
        'Runtime.executionContextsCleared', 'Runtime.executionContextDestroyed',
      )
      for e in self._events_since(event_start)
    )

  def wait_for(self, expr, timeout=60, interval=0.1):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
      start = self._event_count()
      try:
        v = self.eval(expr)
      except CDPError as exc:
        if not Chrome._context_lost(exc) and not (
            str(exc).startswith('eval failed: ReferenceError:') and self._navigating(start)):
          raise
      else:
        if v:
          return v
      time.sleep(min(interval, max(0, deadline - time.monotonic())))
    raise CDPError('timed out waiting for ' + expr + self._navigation_diagnostics())


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task396PerAppFloatRectsE2E(unittest.TestCase):
  def setUp(self):
    self.home = board.SeededBoard()
    self.addCleanup(self.home.close)
    self.home.seed()
    self.conv = self.home.task_conv

  def _send_widget(self, title):
    return self.home.agents['dario'].call('POST', f'/api/v1/conversations/{self.conv}/widgets', {
      'html': WIDGET_HTML,
      'mode': 'live',
      'title': title,
      'summary': f'Summary for {title}.',
      'height_hint': 220,
      'public': {'n': 1},
    })['message']

  def _probe_script(self, preload_js=''):
    return f"""
      window.__errs = [];
      window.__csp = [];
      window.addEventListener('error', (e) => window.__errs.push(String(e.message || e.error || e)));
      window.addEventListener('unhandledrejection', (e) => window.__errs.push(String(e.reason || e)));
      document.addEventListener('securitypolicyviolation', (e) => window.__csp.push(e.violatedDirective + ':' + e.blockedURI));
      {preload_js}
    """

  def _open_page(self, width=1440, height=900, preload_js=''):
    c = Chrome().open_page(width, height, mobile=False)
    self.addCleanup(c.close)
    c.send('Emulation.setDeviceMetricsOverride', {
      'width': width, 'height': height, 'deviceScaleFactor': 1, 'mobile': False,
    })
    c.send('Page.addScriptToEvaluateOnNewDocument', {'source': self._probe_script(preload_js)})
    name, _, val = self.home.owner.cookie.partition('=')
    c.send('Network.setCookie', {'name': name, 'value': val, 'domain': '127.0.0.1', 'path': '/'})
    self._navigate_conv(c)
    return c

  def _open_second_tab(self, base_chrome, width=1440, height=900, preload_js=''):
    tab = _TabProxy(base_chrome, width=width, height=height, mobile=False)
    tab.send('Page.addScriptToEvaluateOnNewDocument', {'source': self._probe_script(preload_js)})
    self._navigate_conv(tab)
    return tab

  def _navigate_conv(self, c):
    c.navigate(self.home.base + '/')
    c.wait_for('!!S.board', timeout=12)
    c.eval(f'setTab("chats"); openConv({int(self.conv)}); true')
    c.wait_for('typeof widgetsUI !== "undefined" && !!widgetsUI && document.querySelectorAll("#messages .msg").length >= 1', timeout=10)

  def _assert_clean(self, c):
    res = c.eval('({ errs: window.__errs || [], csp: window.__csp || [] })')
    self.assertEqual(res['errs'], [], f'JS errors: {res["errs"]}')
    self.assertEqual(res['csp'], [], f'CSP violations: {res["csp"]}')

  def _wait_raf(self, c):
    c.eval('new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(() => r(true))))')

  def _open_float(self, c, mid):
    c.eval(f'widgetsUI.openRuntime({mid}, {{ convId: {self.conv}, focus: true, skipAnim: true }}), true')
    sel = f'#widget-stage .lw-card.is-staged.is-floating[data-widget-mid="{mid}"]'
    c.wait_for(f'!!document.querySelector({json.dumps(sel)}) && !!document.querySelector({json.dumps(sel + " iframe")})', timeout=12)
    self._wait_raf(c)
    return sel

  def _close_float(self, c, mid):
    c.eval(f'widgetsUI.closeRuntime({mid}, {{ reason: "close" }}), true')
    sel = f'#widget-stage .lw-card.is-staged[data-widget-mid="{mid}"]'
    c.wait_for(f'!document.querySelector({json.dumps(sel)})', timeout=5)
    self._wait_raf(c)

  def _card_rect(self, c, sel):
    s = json.dumps(sel)
    return c.eval(f"""(() => {{
      const card = document.querySelector({s});
      const r = card.getBoundingClientRect();
      const title = card.querySelector('.lw-title').getBoundingClientRect();
      const grip = card.querySelector('.lw-grip').getBoundingClientRect();
      return {{
        x: Math.round(parseFloat(card.style.left) || r.left),
        y: Math.round(parseFloat(card.style.top) || r.top),
        w: Math.round(parseFloat(card.style.width) || r.width),
        h: Math.round(parseFloat(card.style.height) || r.height),
        hx: title.left + Math.min(24, title.width / 2),
        hy: title.top + title.height / 2,
        gx: grip.left + grip.width / 2,
        gy: grip.top + grip.height / 2,
      }};
    }})()""")

  def _stored_map(self, c):
    return c.eval(f"""(() => {{
      const prefix = {json.dumps(FLOAT_RECT_PREFIX)};
      const out = {{}};
      for (let i = 0; i < localStorage.length; i++) {{
        const k = localStorage.key(i);
        if (k && k.startsWith(prefix)) {{
          const raw = localStorage.getItem(k);
          try {{ out[k.slice(prefix.length)] = JSON.parse(raw); }}
          catch (_e) {{ out[k.slice(prefix.length)] = raw; }}
        }}
      }}
      return out;
    }})()""")

  def _stored_keys(self, c):
    return sorted(self._stored_map(c).keys())

  def _stored_raw(self, c, widget_key):
    return c.eval(f'localStorage.getItem({json.dumps(_rect_key(widget_key))})')

  def _clear_float_storage(self, c):
    c.eval(f"""(() => {{
      const prefix = {json.dumps(FLOAT_RECT_PREFIX)};
      const drop = [];
      for (let i = 0; i < localStorage.length; i++) {{
        const k = localStorage.key(i);
        if (k && k.startsWith(prefix)) drop.push(k);
      }}
      for (const k of drop) localStorage.removeItem(k);
      return true;
    }})()""")

  def _seed_float_entries(self, c, entries):
    c.eval(f"""(() => {{
      const prefix = {json.dumps(FLOAT_RECT_PREFIX)};
      const data = {json.dumps(entries)};
      for (const [k, v] of Object.entries(data)) {{
        localStorage.setItem(prefix + k, typeof v === 'string' ? v : JSON.stringify(v));
      }}
      return true;
    }})()""")

  def _default_wh(self, w, h):
    return min(480, max(300, round(w * 0.34))), min(400, max(200, round(h * 0.42)))

  def _flush_float_locks(self, c):
    c.eval(f'(navigator.locks && navigator.locks.request) ? navigator.locks.request({json.dumps(FLOAT_RECT_LOCK)}, () => true) : true')

  def _run_sync_release(self, tab1, x1, y1, tab2, x2, y2):
    deadline = [0.0]

    def _set_deadline():
      deadline[0] = time.monotonic() + 0.025

    barrier = threading.Barrier(2, action=_set_deadline)
    errors = []

    def _release(tab, x, y, idx):
      try:
        barrier.wait(timeout=5)
        while time.monotonic() < deadline[0]:
          time.sleep(0.001)
        tab.send('Input.dispatchMouseEvent', {
          'type': 'mouseReleased', 'x': x, 'y': y, 'button': 'left', 'buttons': 0, 'clickCount': 1,
        })
      except BaseException as exc:
        errors.append((idx, exc))

    t1 = threading.Thread(target=_release, args=(tab1, x1, y1, 1))
    t2 = threading.Thread(target=_release, args=(tab2, x2, y2, 2))
    t1.start()
    t2.start()
    t1.join(timeout=10)
    t2.join(timeout=10)
    self.assertEqual(errors, [], f'sync release errors: {errors}')

  def _assert_rect_close(self, got, want, delta=2, label=''):
    for k in ('x', 'y', 'w', 'h'):
      self.assertAlmostEqual(got[k], want[k], delta=delta, msg=f'{label} {k}: got={got} want={want}')

  def test_independent_app_shapes_persist_across_reopen_and_reload(self):
    w_a = self._send_widget('App Alpha')
    w_b = self._send_widget('App Beta')
    w_c = self._send_widget('App Gamma')
    mid_a, mid_b, mid_c = w_a['id'], w_b['id'], w_c['id']
    ka, kb, kc = f'local:{mid_a}', f'local:{mid_b}', f'local:{mid_c}'
    legacy_val = json.dumps({'x': 40, 'y': 40, 'w': 300, 'h': 200})
    def_w, def_h = self._default_wh(1440, 900)

    c = self._open_page(1440, 900, preload_js=f'sessionStorage.setItem({json.dumps(LEGACY_FLOAT_KEY)}, {json.dumps(legacy_val)});')

    # Open Widget A -> ignores legacy sessionStorage rect, opens at default dimensions.
    sel_a = self._open_float(c, mid_a)
    ra0 = self._card_rect(c, sel_a)
    self.assertEqual((ra0['w'], ra0['h']), (def_w, def_h), ra0)
    self.assertNotEqual((ra0['x'], ra0['y']), (40, 40), ra0)

    # Drag A left & up, then resize A into a distinct portrait shape (w≈320, h≈500).
    _drag(c, ra0['hx'], ra0['hy'], 120 - ra0['x'], 100 - ra0['y'])
    self._wait_raf(c)
    self._flush_float_locks(c)
    ra1 = self._card_rect(c, sel_a)
    _drag(c, ra1['gx'], ra1['gy'], 320 - ra1['w'], 500 - ra1['h'])
    self._wait_raf(c)
    self._flush_float_locks(c)
    ra = self._card_rect(c, sel_a)
    self.assertLess(ra['w'], ra['h'], f'expected portrait A: {ra}')
    self.assertAlmostEqual(ra['w'], 320, delta=4, msg=ra)
    self.assertAlmostEqual(ra['h'], 500, delta=4, msg=ra)
    m_after_a = self._stored_map(c)
    self.assertIn(ka, m_after_a)
    self.assertIsInstance(m_after_a[ka]['t'], (int, float))
    self._assert_rect_close(m_after_a[ka], ra, delta=2, label='A saved')

    # Open Widget B while A is open -> cascades position but keeps defaultRect() dimensions (NOT A's portrait).
    sel_b = self._open_float(c, mid_b)
    rb0 = self._card_rect(c, sel_b)
    self.assertEqual((rb0['w'], rb0['h']), (def_w, def_h), f'B inherited A shape: A={ra}, B={rb0}')
    self.assertAlmostEqual(rb0['x'], ra['x'] + 28, delta=2, msg=f'B cascade x: A={ra}, B={rb0}')
    self.assertAlmostEqual(rb0['y'], ra['y'] + 28, delta=2, msg=f'B cascade y: A={ra}, B={rb0}')

    # Drag B right & down, then resize B into a distinct wide landscape shape (w≈680, h≈230).
    _drag(c, rb0['hx'], rb0['hy'], 520 - rb0['x'], 160 - rb0['y'])
    self._wait_raf(c)
    self._flush_float_locks(c)
    rb1 = self._card_rect(c, sel_b)
    _drag(c, rb1['gx'], rb1['gy'], 680 - rb1['w'], 230 - rb1['h'])
    self._wait_raf(c)
    self._flush_float_locks(c)
    rb = self._card_rect(c, sel_b)
    self.assertGreater(rb['w'], rb['h'] * 2, f'expected wide landscape B: {rb}')
    self.assertAlmostEqual(rb['w'], 680, delta=4, msg=rb)
    self.assertAlmostEqual(rb['h'], 230, delta=4, msg=rb)
    m_after_b = self._stored_map(c)
    self.assertEqual(set(m_after_b.keys()), {ka, kb})
    self.assertGreater(m_after_b[kb]['t'], m_after_b[ka]['t'], (m_after_a[ka], m_after_b[kb]))
    self._assert_rect_close(m_after_b[ka], ra, delta=2, label='A still intact')
    self._assert_rect_close(m_after_b[kb], rb, delta=2, label='B saved')

    # Open unsaved Widget C while A & B are visible -> cascades from B with defaultRect() dimensions; NOT saved.
    sel_c = self._open_float(c, mid_c)
    rc0 = self._card_rect(c, sel_c)
    self.assertEqual((rc0['w'], rc0['h']), (def_w, def_h), f'C inherited peer shape: B={rb}, C={rc0}')
    self.assertAlmostEqual(rc0['x'], rb['x'] + 28, delta=2, msg=f'C cascade x: B={rb}, C={rc0}')
    self.assertAlmostEqual(rc0['y'], rb['y'] + 28, delta=2, msg=f'C cascade y: B={rb}, C={rc0}')
    self.assertIsNone(self._stored_raw(c, kc))

    # Close all 3 and reopen in same session -> A & B restore their distinct saved rects; C uses default size.
    for mid in (mid_a, mid_b, mid_c):
      self._close_float(c, mid)
    self._assert_rect_close(self._card_rect(c, self._open_float(c, mid_a)), ra, delta=2, label='A reopen')
    self._assert_rect_close(self._card_rect(c, self._open_float(c, mid_b)), rb, delta=2, label='B reopen')
    rc_reopen = self._card_rect(c, self._open_float(c, mid_c))
    self.assertEqual((rc_reopen['w'], rc_reopen['h']), (def_w, def_h), rc_reopen)
    self.assertIsNone(self._stored_raw(c, kc))

    # Full page reload -> A & B persist from localStorage; C stays default; legacy sessionStorage untouched.
    self._navigate_conv(c)
    self._assert_rect_close(self._card_rect(c, self._open_float(c, mid_a)), ra, delta=2, label='A reload')
    self._assert_rect_close(self._card_rect(c, self._open_float(c, mid_b)), rb, delta=2, label='B reload')
    rc_reload = self._card_rect(c, self._open_float(c, mid_c))
    self.assertEqual((rc_reload['w'], rc_reload['h']), (def_w, def_h), rc_reload)
    self.assertIsNone(self._stored_raw(c, kc))
    self.assertEqual(c.eval(f'sessionStorage.getItem({json.dumps(LEGACY_FLOAT_KEY)})'), legacy_val)
    self._assert_clean(c)

  def test_cancel_invariance_and_viewport_clamping(self):
    w_a = self._send_widget('Cancel Probe')
    mid_a = w_a['id']
    ka = f'local:{mid_a}'

    # 1. Unsaved widget: Escape during drag and resize reverts and writes nothing.
    c = self._open_page(1440, 900)
    sel_a = self._open_float(c, mid_a)
    r0 = self._card_rect(c, sel_a)

    _drag(c, r0['hx'], r0['hy'], -180, -120, release=False)
    self._wait_raf(c)
    _key(c, 'rawKeyDown', 'Escape', 'Escape', 27)
    _key(c, 'keyUp', 'Escape', 'Escape', 27)
    c.wait_for('!document.body.classList.contains("is-lw-dragging")', timeout=3)
    self._assert_rect_close(self._card_rect(c, sel_a), r0, delta=2, label='unsaved drag Esc')
    self.assertIsNone(self._stored_raw(c, ka))

    _drag(c, r0['gx'], r0['gy'], -80, -60, release=False)
    self._wait_raf(c)
    _key(c, 'rawKeyDown', 'Escape', 'Escape', 27)
    _key(c, 'keyUp', 'Escape', 'Escape', 27)
    c.wait_for('!document.body.classList.contains("is-lw-dragging")', timeout=3)
    self._assert_rect_close(self._card_rect(c, sel_a), r0, delta=2, label='unsaved resize Esc')
    self.assertIsNone(self._stored_raw(c, ka))

    # 2. Seeded saved widget (without t): restores cleanly; Escape on drag/resize & minimize mid-drag preserve exact entry.
    saved0 = {'x': 220, 'y': 140, 'w': 380, 'h': 310}
    c.eval(f'localStorage.setItem({json.dumps(_rect_key(ka))}, JSON.stringify({json.dumps(saved0)})); true')
    self._navigate_conv(c)
    sel_a = self._open_float(c, mid_a)
    r_saved = self._card_rect(c, sel_a)
    self._assert_rect_close(r_saved, saved0, delta=1, label='saved open')

    _drag(c, r_saved['hx'], r_saved['hy'], 160, 90, release=False)
    self._wait_raf(c)
    _key(c, 'rawKeyDown', 'Escape', 'Escape', 27)
    _key(c, 'keyUp', 'Escape', 'Escape', 27)
    c.wait_for('!document.body.classList.contains("is-lw-dragging")', timeout=3)
    self.assertEqual(self._stored_map(c)[ka], saved0)

    _drag(c, r_saved['gx'], r_saved['gy'], 140, 120, release=False)
    self._wait_raf(c)
    _key(c, 'rawKeyDown', 'Escape', 'Escape', 27)
    _key(c, 'keyUp', 'Escape', 'Escape', 27)
    c.wait_for('!document.body.classList.contains("is-lw-dragging")', timeout=3)
    self.assertEqual(self._stored_map(c)[ka], saved0)

    _drag(c, r_saved['hx'], r_saved['hy'], 180, 100, release=False)
    self._wait_raf(c)
    c.eval(f'widgetsUI.minimizeRuntime({mid_a}, {{ skipAnim: true }}), true')
    c.wait_for('!document.body.classList.contains("is-lw-dragging")', timeout=3)
    self.assertEqual(self._stored_map(c)[ka], saved0)
    self._assert_clean(c)

    # 3. Out-of-bounds stored rect clamps safely into a smaller 900x620 viewport.
    oob = {'x': 2400, 'y': 1800, 'w': 960, 'h': 820}
    c2 = self._open_page(
      900, 620,
      preload_js=f'localStorage.setItem({json.dumps(_rect_key(ka))}, JSON.stringify({json.dumps(oob)}));',
    )
    sel2 = self._open_float(c2, mid_a)
    got = c2.eval(f"""(() => {{
      const card = document.querySelector({json.dumps(sel2)});
      const r = card.getBoundingClientRect();
      const comp = document.getElementById('composer');
      const cr = comp ? comp.getBoundingClientRect() : null;
      return {{
        x: Math.round(r.left), y: Math.round(r.top), w: Math.round(r.width), h: Math.round(r.height),
        iw: innerWidth, ih: innerHeight, compTop: cr && cr.height ? Math.round(cr.top) : innerHeight,
      }};
    }})()""")
    self.assertGreaterEqual(got['x'], 8, got)
    self.assertGreaterEqual(got['y'], 8, got)
    self.assertLessEqual(got['x'] + got['w'], got['iw'] - 8, got)
    self.assertLessEqual(got['y'] + got['h'], got['ih'] - 8, got)       # Task #440: a saved rect may cover the composer
    self.assertGreaterEqual(got['w'], 300, got)
    self.assertGreaterEqual(got['h'], 200, got)
    self._assert_clean(c2)

  def test_lru_cap_200_corrupted_first_and_storage_resilience(self):
    w_a = self._send_widget('MRU Alpha')
    w_b = self._send_widget('MRU Beta')
    w_c = self._send_widget('MRU Gamma')
    mid_a, mid_b, mid_c = w_a['id'], w_b['id'], w_c['id']
    ka, kb, kc = f'local:{mid_a}', f'local:{mid_b}', f'local:{mid_c}'

    # 1. Seed unrelated key + 200 prefixed entries:
    #    local:90001 = malformed JSON (t=-1), local:90002 = invalid rect (t=-1),
    #    local:90003 = valid rect with omitted t (defaults to t=0),
    #    local:90004..local:90200 = valid rects with t=104..300.
    seed = {
      'local:90001': '{bad',
      'local:90002': {'x': 'bad', 'y': 10, 'w': -50, 'h': 0},
      'local:90003': {'x': 12, 'y': 20, 'w': 320, 'h': 220},
    }
    for i in range(4, 201):
      seed[f'local:{90000 + i}'] = {'x': 10 + (i % 50), 'y': 20, 'w': 320, 'h': 220, 't': 100 + i}
    self.assertEqual(len(seed), 200)

    c = self._open_page(1440, 900)
    c.eval('localStorage.setItem("lyra.test.unrelated", "keep-me"); true')
    self._seed_float_entries(c, seed)

    # Commit A -> 201 -> evicts malformed JSON (local:90001) FIRST.
    sel_a = self._open_float(c, mid_a)
    ra = self._card_rect(c, sel_a)
    _drag(c, ra['hx'], ra['hy'], -120, -60)
    self._wait_raf(c)
    self._flush_float_locks(c)
    m1 = self._stored_map(c)
    self.assertEqual(len(m1), 200)
    self.assertNotIn('local:90001', m1)
    self.assertIn('local:90002', m1)
    self.assertIn('local:90003', m1)
    self.assertIn(ka, m1)
    self.assertEqual(c.eval('localStorage.getItem("lyra.test.unrelated")'), 'keep-me')

    # Commit B -> 201 -> evicts invalid rect (local:90002) NEXT.
    sel_b = self._open_float(c, mid_b)
    rb = self._card_rect(c, sel_b)
    _drag(c, rb['hx'], rb['hy'], -90, -50)
    self._wait_raf(c)
    self._flush_float_locks(c)
    m2 = self._stored_map(c)
    self.assertEqual(len(m2), 200)
    self.assertNotIn('local:90002', m2)
    self.assertIn('local:90003', m2)
    self.assertIn(kb, m2)
    self.assertGreater(m2[kb]['t'], m2[ka]['t'])

    # Commit C -> 201 -> evicts omitted-t entry (local:90003, t=0) BEFORE valid t=104 (local:90004).
    sel_c = self._open_float(c, mid_c)
    rc = self._card_rect(c, sel_c)
    _drag(c, rc['hx'], rc['hy'], -60, -40)
    self._wait_raf(c)
    self._flush_float_locks(c)
    m3 = self._stored_map(c)
    self.assertEqual(len(m3), 200)
    self.assertNotIn('local:90003', m3)
    self.assertIn('local:90004', m3)
    self.assertIn(kc, m3)
    self.assertGreater(m3[kc]['t'], m3[kb]['t'])
    self.assertEqual(c.eval('localStorage.getItem("lyra.test.unrelated")'), 'keep-me')
    self._assert_clean(c)

    # 2. Malformed JSON and invalid rect values on a per-widget key fall back to defaultRect() cleanly.
    def_w, def_h = self._default_wh(1440, 900)
    c_bad = self._open_page(1440, 900, preload_js=f'localStorage.setItem({json.dumps(_rect_key(ka))}, "{{bad");')
    r_bad = self._card_rect(c_bad, self._open_float(c_bad, mid_a))
    self.assertEqual((r_bad['w'], r_bad['h']), (def_w, def_h), r_bad)
    self._assert_clean(c_bad)

    bad_rect = {'x': 'bad', 'y': 10, 'w': -50, 'h': 0}
    c_inv = self._open_page(
      1440, 900,
      preload_js=f'localStorage.setItem({json.dumps(_rect_key(ka))}, JSON.stringify({json.dumps(bad_rect)}));',
    )
    r_inv = self._card_rect(c_inv, self._open_float(c_inv, mid_a))
    self.assertEqual((r_inv['w'], r_inv['h']), (def_w, def_h), r_inv)
    self._assert_clean(c_inv)

    # 3. Throwing localStorage (getItem/setItem/key/removeItem) keeps open, drag, resize, minimize & restore working.
    throw_js = f"""
      const prefix = {json.dumps(FLOAT_RECT_PREFIX)};
      const origGet = Storage.prototype.getItem;
      const origSet = Storage.prototype.setItem;
      const origKey = Storage.prototype.key;
      const origRm = Storage.prototype.removeItem;
      Storage.prototype.getItem = function (k) {{
        if (typeof k === 'string' && k.startsWith(prefix)) throw new DOMException('blocked', 'SecurityError');
        return origGet.call(this, k);
      }};
      Storage.prototype.setItem = function (k, v) {{
        if (typeof k === 'string' && k.startsWith(prefix)) throw new DOMException('quota', 'QuotaExceededError');
        return origSet.call(this, k, v);
      }};
      Storage.prototype.key = function (i) {{
        if (this === localStorage) throw new DOMException('blocked', 'SecurityError');
        return origKey.call(this, i);
      }};
      Storage.prototype.removeItem = function (k) {{
        if (typeof k === 'string' && k.startsWith(prefix)) throw new DOMException('blocked', 'SecurityError');
        return origRm.call(this, k);
      }};
    """
    c_priv = self._open_page(1440, 900, preload_js=throw_js)
    sel_p = self._open_float(c_priv, mid_a)
    rp0 = self._card_rect(c_priv, sel_p)
    _drag(c_priv, rp0['hx'], rp0['hy'], -120, -60)
    self._wait_raf(c_priv)
    rp1 = self._card_rect(c_priv, sel_p)
    self.assertGreater(abs(rp1['x'] - rp0['x']), 40, (rp0, rp1))
    _drag(c_priv, rp1['gx'], rp1['gy'], -80, -60)
    self._wait_raf(c_priv)
    rp2 = self._card_rect(c_priv, sel_p)
    self.assertGreater(abs(rp2['w'] - rp1['w']), 30, (rp1, rp2))
    c_priv.eval(f'widgetsUI.minimizeRuntime({mid_a}, {{ skipAnim: true }}), true')
    c_priv.wait_for(f'document.querySelector({json.dumps(sel_p)}).classList.contains("is-minimized")', timeout=4)
    c_priv.eval(f'widgetsUI.restoreRuntime({mid_a}, {{ skipAnim: true }}), true')
    c_priv.wait_for(f'!document.querySelector({json.dumps(sel_p)}).classList.contains("is-minimized")', timeout=4)
    self._assert_clean(c_priv)

  def test_two_target_oldest_update_vs_new_save_at_200_cap(self):
    w_a = self._send_widget('Oldest Alpha')
    w_b = self._send_widget('New Save Beta')
    mid_a, mid_b = w_a['id'], w_b['id']
    ka, kb = f'local:{mid_a}', f'local:{mid_b}'

    tab1 = self._open_page(1440, 900)
    tab2 = self._open_second_tab(tab1, 1440, 900)
    sel_a = self._open_float(tab1, mid_a)
    sel_b = self._open_float(tab2, mid_b)

    for trial in range(10):
      self._clear_float_storage(tab1)
      seed = {f'local:{90001 + i}': {'x': 20, 'y': 20, 'w': 320, 'h': 220, 't': 1001 + i} for i in range(199)}
      seed[ka] = {'x': 120, 'y': 120, 'w': 360, 'h': 260, 't': 1}
      self.assertEqual(len(seed), 200)
      self._seed_float_entries(tab1, seed)

      ra0 = self._card_rect(tab1, sel_a)
      rb0 = self._card_rect(tab2, sel_b)
      target_ax, target_ay = 80 + trial * 26, 85 + trial * 18
      target_bx, target_by = 660 - trial * 24, 110 + trial * 22
      dax, day = target_ax - ra0['x'], target_ay - ra0['y']
      dbx, dby = target_bx - rb0['x'], target_by - rb0['y']

      _drag(tab1, ra0['hx'], ra0['hy'], dax, day, release=False)
      _drag(tab2, rb0['hx'], rb0['hy'], dbx, dby, release=False)
      tab1.wait_for('document.body.classList.contains("is-lw-dragging")', timeout=3)
      tab2.wait_for('document.body.classList.contains("is-lw-dragging")', timeout=3)

      self._run_sync_release(tab1, ra0['hx'] + dax, ra0['hy'] + day, tab2, rb0['hx'] + dbx, rb0['hy'] + dby)
      tab1.wait_for('!document.body.classList.contains("is-lw-dragging")', timeout=3)
      tab2.wait_for('!document.body.classList.contains("is-lw-dragging")', timeout=3)
      self._flush_float_locks(tab1)
      self._flush_float_locks(tab2)
      self._wait_raf(tab1)
      self._wait_raf(tab2)

      ra_want = self._card_rect(tab1, sel_a)
      rb_want = self._card_rect(tab2, sel_b)
      stored = self._stored_map(tab1)
      self.assertLessEqual(len(stored), 200, f'trial {trial}: len={len(stored)}')
      self.assertNotIn(FLOAT_RECT_SEQ_KEY, stored)
      self.assertIn(ka, stored, f'trial {trial}: lost oldest Widget A')
      self.assertIn(kb, stored, f'trial {trial}: lost new Widget B')
      self._assert_rect_close(stored[ka], ra_want, delta=2, label=f'oldest-vs-new trial {trial} A')
      self._assert_rect_close(stored[kb], rb_want, delta=2, label=f'oldest-vs-new trial {trial} B')

      if trial in (4, 9):
        self._navigate_conv(tab1)
        self._navigate_conv(tab2)
        sel_a = self._open_float(tab1, mid_a)
        sel_b = self._open_float(tab2, mid_b)
        self._assert_rect_close(self._card_rect(tab1, sel_a), ra_want, delta=2, label=f'oldest-vs-new trial {trial} reload A')
        self._assert_rect_close(self._card_rect(tab2, sel_b), rb_want, delta=2, label=f'oldest-vs-new trial {trial} reload B')
        self._assert_clean(tab1)
        self._assert_clean(tab2)

  def test_two_target_two_brand_new_saves_at_200_cap(self):
    w_a = self._send_widget('BrandNew Alpha')
    w_b = self._send_widget('BrandNew Beta')
    mid_a, mid_b = w_a['id'], w_b['id']
    ka, kb = f'local:{mid_a}', f'local:{mid_b}'

    tab1 = self._open_page(1440, 900)
    tab2 = self._open_second_tab(tab1, 1440, 900)
    sel_a = self._open_float(tab1, mid_a)
    sel_b = self._open_float(tab2, mid_b)

    for trial in range(10):
      self._clear_float_storage(tab1)
      seed = {f'local:{90001 + i}': {'x': 20, 'y': 20, 'w': 320, 'h': 220, 't': i + 1} for i in range(200)}
      self.assertEqual(len(seed), 200)
      self._seed_float_entries(tab1, seed)

      ra0 = self._card_rect(tab1, sel_a)
      rb0 = self._card_rect(tab2, sel_b)
      target_ax, target_ay = 95 + trial * 25, 95 + trial * 17
      target_bx, target_by = 650 - trial * 25, 115 + trial * 21
      dax, day = target_ax - ra0['x'], target_ay - ra0['y']
      dbx, dby = target_bx - rb0['x'], target_by - rb0['y']

      _drag(tab1, ra0['hx'], ra0['hy'], dax, day, release=False)
      _drag(tab2, rb0['hx'], rb0['hy'], dbx, dby, release=False)
      tab1.wait_for('document.body.classList.contains("is-lw-dragging")', timeout=3)
      tab2.wait_for('document.body.classList.contains("is-lw-dragging")', timeout=3)

      self._run_sync_release(tab1, ra0['hx'] + dax, ra0['hy'] + day, tab2, rb0['hx'] + dbx, rb0['hy'] + dby)
      tab1.wait_for('!document.body.classList.contains("is-lw-dragging")', timeout=3)
      tab2.wait_for('!document.body.classList.contains("is-lw-dragging")', timeout=3)
      self._flush_float_locks(tab1)
      self._flush_float_locks(tab2)
      self._wait_raf(tab1)
      self._wait_raf(tab2)

      ra_want = self._card_rect(tab1, sel_a)
      rb_want = self._card_rect(tab2, sel_b)
      stored = self._stored_map(tab1)
      self.assertEqual(len(stored), 200, f'trial {trial}: expected exact 200, got {len(stored)}')
      self.assertNotIn(FLOAT_RECT_SEQ_KEY, stored)
      self.assertNotIn('local:90001', stored, f'trial {trial}: oldest 90001 not evicted')
      self.assertNotIn('local:90002', stored, f'trial {trial}: second oldest 90002 not evicted')
      self.assertIn(ka, stored, f'trial {trial}: lost new Widget A')
      self.assertIn(kb, stored, f'trial {trial}: lost new Widget B')
      self._assert_rect_close(stored[ka], ra_want, delta=2, label=f'two-new trial {trial} A')
      self._assert_rect_close(stored[kb], rb_want, delta=2, label=f'two-new trial {trial} B')

      if trial in (4, 9):
        self._navigate_conv(tab1)
        self._navigate_conv(tab2)
        sel_a = self._open_float(tab1, mid_a)
        sel_b = self._open_float(tab2, mid_b)
        self.assertEqual(len(self._stored_map(tab1)), 200)
        self._assert_rect_close(self._card_rect(tab1, sel_a), ra_want, delta=2, label=f'two-new trial {trial} reload A')
        self._assert_rect_close(self._card_rect(tab2, sel_b), rb_want, delta=2, label=f'two-new trial {trial} reload B')
        self._assert_clean(tab1)
        self._assert_clean(tab2)

  def test_selective_getitem_throw_preserves_existing_and_aborts_eviction(self):
    w_a = self._send_widget('Protected Alpha')
    w_b = self._send_widget('Writer Beta')
    mid_a, mid_b = w_a['id'], w_b['id']
    ka, kb = f'local:{mid_a}', f'local:{mid_b}'
    ra_saved = {'x': 110, 'y': 95, 'w': 330, 'h': 480, 't': 1}

    # Sub-case A: below cap with Widget A already saved; getItem throws on prefixed keys while setItem works.
    c = self._open_page(1440, 900)
    self._seed_float_entries(c, {ka: ra_saved})
    sel_b = self._open_float(c, mid_b)
    c.eval(f"""(() => {{
      const prefix = {json.dumps(FLOAT_RECT_PREFIX)};
      window.__rmCount = 0;
      const origGet = Storage.prototype.getItem;
      const origRm = Storage.prototype.removeItem;
      Storage.prototype.getItem = function (k) {{
        if (typeof k === 'string' && k.startsWith(prefix)) throw new DOMException('blocked', 'SecurityError');
        return origGet.call(this, k);
      }};
      Storage.prototype.removeItem = function (k) {{
        if (typeof k === 'string' && k.startsWith(prefix)) window.__rmCount++;
        return origRm.call(this, k);
      }};
      return true;
    }})()""")
    rb0 = self._card_rect(c, sel_b)
    _drag(c, rb0['hx'], rb0['hy'], -150, -80)
    self._wait_raf(c)
    self._flush_float_locks(c)
    rb_want = self._card_rect(c, sel_b)
    self.assertEqual(c.eval('window.__rmCount'), 0)
    self._assert_clean(c)

    self._navigate_conv(c)
    stored_a = self._stored_map(c)
    self.assertEqual(stored_a.get(ka), ra_saved)
    self._assert_rect_close(stored_a.get(kb), rb_want, delta=2, label='subcase A B saved')
    self._assert_rect_close(self._card_rect(c, self._open_float(c, mid_a)), ra_saved, delta=2, label='subcase A A reload')
    self._assert_rect_close(self._card_rect(c, self._open_float(c, mid_b)), rb_want, delta=2, label='subcase A B reload')
    self._assert_clean(c)

    # Sub-case B1: at cap (200 entries, Widget A is the OLDEST t=1); immediate getItem throw aborts eviction.
    c2 = self._open_page(1440, 900)
    seed = {f'local:{90001 + i}': {'x': 20 + (i % 40), 'y': 24, 'w': 320, 'h': 220, 't': 1001 + i} for i in range(199)}
    seed[ka] = ra_saved
    self.assertEqual(len(seed), 200)
    self._seed_float_entries(c2, seed)
    sel_b2 = self._open_float(c2, mid_b)
    c2.eval(f"""(() => {{
      const prefix = {json.dumps(FLOAT_RECT_PREFIX)};
      const seqKey = {json.dumps(FLOAT_RECT_SEQ_KEY)};
      window.__getThrows = 0;
      window.__rmCount = 0;
      const origGet = Storage.prototype.getItem;
      const origRm = Storage.prototype.removeItem;
      Storage.prototype.getItem = function (k) {{
        if (typeof k === 'string' && (k.startsWith(prefix) || k === seqKey)) {{
          window.__getThrows++;
          throw new DOMException('blocked', 'SecurityError');
        }}
        return origGet.call(this, k);
      }};
      Storage.prototype.removeItem = function (k) {{
        if (typeof k === 'string' && k.startsWith(prefix)) window.__rmCount++;
        return origRm.call(this, k);
      }};
      return true;
    }})()""")
    rb2_0 = self._card_rect(c2, sel_b2)
    _drag(c2, rb2_0['hx'], rb2_0['hy'], -110, -70)
    self._wait_raf(c2)
    self._flush_float_locks(c2)
    rb2_want = self._card_rect(c2, sel_b2)
    self.assertGreaterEqual(c2.eval('window.__getThrows'), 1)
    self.assertEqual(c2.eval('window.__rmCount'), 0)
    self._assert_clean(c2)

    self._navigate_conv(c2)
    stored_b1 = self._stored_map(c2)
    self.assertEqual(len(stored_b1), 201, f'expected 201 entries after aborted eviction, got {len(stored_b1)}')
    self.assertEqual(stored_b1.get(ka), ra_saved)
    self._assert_rect_close(stored_b1.get(kb), rb2_want, delta=2, label='subcase B1 B saved')
    self._assert_rect_close(self._card_rect(c2, self._open_float(c2, mid_a)), ra_saved, delta=2, label='subcase B1 A reload')
    self._assert_rect_close(self._card_rect(c2, self._open_float(c2, mid_b)), rb2_want, delta=2, label='subcase B1 B reload')
    self._assert_clean(c2)

    # Sub-case B2: still 201 > 200 entries; mid-scan getItem throw on the 5th prefixed read aborts eviction.
    c2.eval(f"""(() => {{
      const prefix = {json.dumps(FLOAT_RECT_PREFIX)};
      window.__getCalls = 0;
      window.__getThrows = 0;
      window.__rmCount = 0;
      const origGet = Storage.prototype.getItem;
      const origRm = Storage.prototype.removeItem;
      Storage.prototype.getItem = function (k) {{
        if (typeof k === 'string' && k.startsWith(prefix)) {{
          window.__getCalls++;
          if (window.__getCalls >= 5) {{
            window.__getThrows++;
            throw new DOMException('mid-scan blocked', 'SecurityError');
          }}
        }}
        return origGet.call(this, k);
      }};
      Storage.prototype.removeItem = function (k) {{
        if (typeof k === 'string' && k.startsWith(prefix)) window.__rmCount++;
        return origRm.call(this, k);
      }};
      return true;
    }})()""")
    rb2_1 = self._card_rect(c2, sel_b2)
    _drag(c2, rb2_1['hx'], rb2_1['hy'], 95, 55)
    self._wait_raf(c2)
    self._flush_float_locks(c2)
    rb2_final = self._card_rect(c2, sel_b2)
    self.assertGreaterEqual(c2.eval('window.__getThrows'), 1)
    self.assertEqual(c2.eval('window.__rmCount'), 0)
    self._assert_clean(c2)

    self._navigate_conv(c2)
    stored_b2 = self._stored_map(c2)
    self.assertEqual(len(stored_b2), 201, f'expected 201 entries after mid-scan abort, got {len(stored_b2)}')
    self.assertEqual(stored_b2.get(ka), ra_saved)
    self._assert_rect_close(stored_b2.get(kb), rb2_final, delta=2, label='subcase B2 B saved')
    self._assert_rect_close(self._card_rect(c2, self._open_float(c2, mid_a)), ra_saved, delta=2, label='subcase B2 A reload')
    self._assert_rect_close(self._card_rect(c2, self._open_float(c2, mid_b)), rb2_final, delta=2, label='subcase B2 B reload')
    self._assert_clean(c2)


if __name__ == '__main__':
  unittest.main()
