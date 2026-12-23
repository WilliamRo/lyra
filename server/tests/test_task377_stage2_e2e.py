"""Headless Chromium E2E tests for Task #377 Stage 2:
Persistent #widget-stage, Element.moveBefore() & forced fallback inline-anchor paths,
multi-window caps / concurrent slot reservation / close chooser / desktop->phone grandfathering,
200% zoom + 125% DPR single-transform inheritance & mid-drag recovery,
Task #373 live WebRTC P2P audio continuity across tabs, single audible player & playback intent fence,
two-tab active-transfer staging isolation, off-chat SSE + reconnect recovery,
definitive 403/404 revocation + cache purge, ended full detach, sign-out/cross-tab purge, and zero cold footprint.
"""

import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest

TESTS = Path(__file__).resolve().parent
for _p in (TESTS.parent, TESTS, TESTS / 'js'):
  if str(_p) not in sys.path:
    sys.path.insert(0, str(_p))

import qa_board as board  # noqa: E402
import test_task373_e2e as t373  # noqa: E402
from cdp import Chrome, remove_profile  # noqa: E402

STATEFUL_WIDGET_HTML = """<!doctype html><html><head><title>Stateful</title></head><body style="margin:0;padding:8px">
<input id="draft" type="text" value="" placeholder="draft" style="width:140px">
<button id="act" type="button">Act</button>
<span id="meta">init</span>
<script>
  window.__loads = (window.__loads || 0) + 1;
  window.__vps = [];
  window.__states = [];
  window.__chats = [];
  window.__lastActErr = null;
  const meta = document.getElementById('meta');
  const paint = () => {
    const vp = LyraWidget.viewport || {};
    const st = LyraWidget.state || {};
    meta.textContent = 'l=' + window.__loads + ' r=' + (st.rev || 0) + ' m=' + (vp.mode || '') + ' c=' + window.__chats.length;
  };
  LyraWidget.onViewport((v) => { window.__vps.push(v); paint(); });
  LyraWidget.onState((s) => { window.__states.push(s); paint(); });
  if (LyraWidget.chat) LyraWidget.chat.onMessage((msg) => { window.__chats.push(msg); paint(); });
  document.getElementById('act').onclick = () => {
    LyraWidget.act('ping', { ok: true }).then(() => { window.__lastActErr = null; }, (e) => { window.__lastActErr = e.code || String(e); });
  };
  paint();
</script></body></html>"""


def _key(c, typ, key, code, vk, modifiers=0):
  c.send('Input.dispatchKeyEvent', {
    'type': typ, 'key': key, 'code': code, 'windowsVirtualKeyCode': vk,
    'nativeVirtualKeyCode': vk, 'modifiers': modifiers,
  })


def _wheel(c, x, y, dy, count=2, modifiers=1):
  for _ in range(count):
    c.send('Input.dispatchMouseEvent', {
      'type': 'mouseWheel', 'x': x, 'y': y, 'deltaX': 0, 'deltaY': dy, 'modifiers': modifiers,
    })
    time.sleep(0.03)


def _drag(c, x0, y0, dx, dy, steps=6, release=True):
  c.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': x0, 'y': y0, 'button': 'none', 'buttons': 0})
  c.send('Input.dispatchMouseEvent', {'type': 'mousePressed', 'x': x0, 'y': y0, 'button': 'left', 'buttons': 1, 'clickCount': 1})
  for i in range(1, steps + 1):
    nx = x0 + dx * i / steps
    ny = y0 + dy * i / steps
    c.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': nx, 'y': ny, 'button': 'left', 'buttons': 1})
    time.sleep(0.02)
  if release:
    c.send('Input.dispatchMouseEvent', {'type': 'mouseReleased', 'x': x0 + dx, 'y': y0 + dy, 'button': 'left', 'buttons': 0, 'clickCount': 1})


class _TabHandle:
  """Independent CDP target/session inside one Chrome process (avoids Chrome.open_page aliasing)."""

  def __init__(self, ch, width=1440, height=900):
    self._browser = ch._browser
    self._sessions = ch._sessions
    self._targets = ch._targets
    self.browser_context_id = ch.browser_context_id
    params = {'url': 'about:blank'}
    if self.browser_context_id:
      params['browserContextId'] = self.browser_context_id
    self.target_id = self._browser.send('Target.createTarget', params, session_id=None)['targetId']
    self._targets.append(self.target_id)
    self.session = self._browser.send(
      'Target.attachToTarget', {'targetId': self.target_id, 'flatten': True}, session_id=None,
    )['sessionId']
    self._sessions.add(self.session)
    self._browser.register_session(self.session, self)
    self.events = []
    for m in ('Page.enable', 'Runtime.enable', 'Log.enable'):
      self.send(m)
    self.send('Emulation.setDeviceMetricsOverride', {'width': width, 'height': height, 'deviceScaleFactor': 1, 'mobile': False})
    self.send('Emulation.setFocusEmulationEnabled', {'enabled': True})

  def _on_event(self, msg):
    self.events.append(msg)

  def send(self, method, params=None, *, session=True, timeout=30):
    p = dict(params or {})
    sid = self.session if session else None
    return self._browser.send(method, p, session_id=sid, timeout=timeout)

  def eval(self, expr, timeout=30):
    r = self.send('Runtime.evaluate', {'expression': expr, 'awaitPromise': True, 'returnByValue': True, 'userGesture': True}, timeout=timeout)
    if 'exceptionDetails' in r:
      d = r['exceptionDetails']
      raise AssertionError('eval failed: ' + str((d.get('exception') or {}).get('description') or d.get('text')))
    return r.get('result', {}).get('value')

  def wait_for(self, expr, timeout=12):
    deadline = time.time() + timeout
    while True:
      if self.eval(expr):
        return True
      if time.time() > deadline:
        raise AssertionError('timed out waiting for ' + expr)
      time.sleep(0.1)

  def navigate(self, url, timeout=20):
    self.send('Page.navigate', {'url': url}, timeout=timeout)
    self.wait_for("document.readyState === 'complete'", timeout=timeout)

  def close(self):
    try:
      self._browser.send('Target.closeTarget', {'targetId': self.target_id}, session_id=None)
    except Exception:
      pass
    self._browser.unregister_sessions([self.session])


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task377Stage2E2E(unittest.TestCase):
  @classmethod
  def setUpClass(cls):
    cls.fixture_bytes, cls.fixture_sha, cls.fixture_dur_ms = t373.build_test_m4a()

  def setUp(self):
    self.home = board.SeededBoard()
    self.addCleanup(self.home.close)
    self.home.seed()
    self.broker = t373.AudioBrokerState(self.fixture_bytes, self.fixture_sha, self.fixture_dur_ms)
    self.proxy = t373.AudioProxy(self.home, self.broker, browser_auth=False)
    self.addCleanup(self.proxy.close)
    self.conv = self.home.task_conv
    self.owner_id = self.home.owner.call('GET', '/api/v1/board')['owner']['id']
    convs = self.home.owner.call('GET', '/api/v1/conversations')['conversations']
    self.other_conv = next((cv['id'] for cv in convs if cv['id'] != self.conv), None)
    if self.other_conv is None:
      self.other_conv = self.home.owner.call('GET', '/api/v1/board')['conversations'][0]['id']

  def send_widget(self, html, title='Audio Widget', mode='live', handle=None):
    if handle is None:
      handle = 'dario' if mode == 'live' else 'gem'
    body = {'html': html, 'mode': mode, 'title': title, 'summary': 'Audio test widget.', 'height_hint': 140}
    if mode == 'live':
      body['public'] = {}
    return self.home.agents[handle].call('POST', f'/api/v1/conversations/{self.conv}/widgets', body)['message']

  def send_stateful(self, title='Stateful', html=STATEFUL_WIDGET_HTML, mode='live', handle=None):
    if handle is None:
      handle = 'dario' if mode == 'live' else 'gem'
    body = {
      'html': html, 'mode': mode, 'title': title,
      'summary': f'Summary for {title}.', 'height_hint': 140,
    }
    if mode == 'live':
      body['public'] = {'n': 0}
    return self.home.agents[handle].call('POST', f'/api/v1/conversations/{self.conv}/widgets', body)['message']

  def assert_clean_page(self, c):
    res = c.eval('({ errs: window.__errs || [], csp: window.__csp || [] })')
    self.assertEqual(res['errs'], [], f'uncaught JS errors: {res["errs"]}')
    self.assertEqual(res['csp'], [], f'CSP violations: {res["csp"]}')

  def _init_page(self, c, *, theme='light', base=None, cookie=None, spy_pc=False, init_js=None):
    c.send('Emulation.setEmulatedMedia', {'features': [{'name': 'prefers-color-scheme', 'value': theme}]})
    if spy_pc:
      c.send('Page.addScriptToEvaluateOnNewDocument', {'source': """
        window.__errs = [];
        window.__csp = [];
        window.addEventListener('error', (e) => window.__errs.push(String(e.message || e.error || e)));
        window.addEventListener('unhandledrejection', (e) => window.__errs.push(String(e.reason || e)));
        document.addEventListener('securitypolicyviolation', (e) => window.__csp.push(e.violatedDirective + ':' + e.blockedURI));
        window.__pcCount = 0;
        const _PC = window.RTCPeerConnection;
        if (_PC) {
          window.RTCPeerConnection = function (...args) {
            window.__pcCount += 1;
            return new _PC(...args);
          };
          window.RTCPeerConnection.prototype = _PC.prototype;
        }
      """})
    else:
      c.send('Page.addScriptToEvaluateOnNewDocument', {'source': """
        window.__errs = [];
        window.__csp = [];
        window.addEventListener('error', (e) => window.__errs.push(String(e.message || e.error || e)));
        window.addEventListener('unhandledrejection', (e) => window.__errs.push(String(e.reason || e)));
        document.addEventListener('securitypolicyviolation', (e) => window.__csp.push(e.violatedDirective + ':' + e.blockedURI));
      """})
    if init_js:
      c.send('Page.addScriptToEvaluateOnNewDocument', {'source': init_js})
    if cookie:
      name, _, value = cookie.partition('=')
      c.send('Network.setCookie', {'name': name, 'value': value, 'domain': '127.0.0.1', 'path': '/'})
    c.navigate((base or self.proxy.base) + '/')
    c.wait_for('!!S.board', timeout=12)
    return c

  def open_page(self, width=1440, height=900, theme='light', base=None, cookie=None, spy_pc=False, init_js=None):
    c = Chrome().open_page(width, height, mobile=width < 640)
    self.addCleanup(c.close)
    return self._init_page(c, theme=theme, base=base, cookie=cookie, spy_pc=spy_pc, init_js=init_js)

  def open_browser(self, profile):
    t373._clear_stale_devtools_port(profile)
    cdp_mod = t373.cdp_mod
    orig_mkdtemp = cdp_mod.tempfile.mkdtemp
    orig_rm = cdp_mod.remove_profile
    cdp_mod.tempfile.mkdtemp = lambda *a, **kw: profile
    cdp_mod.remove_profile = lambda _p: None
    try:
      ch = Chrome(reuse=False)
    finally:
      cdp_mod.tempfile.mkdtemp = orig_mkdtemp
      cdp_mod.remove_profile = orig_rm
    closed = {'done': False}
    def _close_browser():
      if closed['done']:
        return
      closed['done'] = True
      orig_r = cdp_mod.remove_profile
      cdp_mod.remove_profile = lambda _p: None
      try:
        ch.close()
      finally:
        cdp_mod.remove_profile = orig_r
        t373._clear_stale_devtools_port(profile)
    self.addCleanup(_close_browser)
    return ch

  def open_sender(self, mid, mode='normal', asset=None):
    s = Chrome().open_page(400, 300)
    self.addCleanup(s.close)
    qs = f'mid={mid}&mode={mode}' + (f'&asset={asset}' if asset is not None else '')
    s.navigate(f'{self.proxy.base}/__audio/sender.html?{qs}')
    return s

  def open_conv(self, c):
    c.eval(f'openConv({self.conv}, {{ user: true }}), true')
    c.wait_for(f'S.conv && S.conv.id === {self.conv} && S.msgsConvId === {self.conv} && document.querySelector("#messages").getBoundingClientRect().height > 0', timeout=10)

  def card(self, mid):
    return f'.lw-card[data-widget-mid="{mid}"]'

  def wait_ready(self, c, mid):
    c.wait_for(f'document.querySelector({json.dumps(self.card(mid))})?.dataset.state === "ready"', timeout=12)

  def click_frame_btn(self, c, mid, idx_offset_y=20, dx=42):
    sel = json.dumps(self.card(mid) + ' iframe')
    c.eval(f'document.querySelector({sel}).scrollIntoView({{block: "center"}}), true')
    c.eval('new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(() => setTimeout(() => r(true), 150))))')
    r = c.eval(f'(() => {{ const b = document.querySelector({sel}).getBoundingClientRect(); return [b.left, b.top]; }})()')
    x, y = r[0] + dx, r[1] + idx_offset_y
    c.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': x, 'y': y})
    c.send('Input.dispatchMouseEvent', {'type': 'mousePressed', 'x': x, 'y': y, 'button': 'left', 'clickCount': 1})
    c.send('Input.dispatchMouseEvent', {'type': 'mouseReleased', 'x': x, 'y': y, 'button': 'left', 'clickCount': 1})

  def wait_audio_state(self, c, mid, state, timeout=15):
    sel = json.dumps(self.card(mid) + ' .lw-audio')
    c.wait_for(f'document.querySelector({sel})?.dataset.audioState === {json.dumps(state)}', timeout=timeout)

  def frame_eval(self, c, title, expr, timeout=8):
    """Evaluate inside the widget frame whose author <title> is `title` (OOPIF-safe via Target.attachToTarget)."""
    sessions = c.__dict__.setdefault('_lw_frames', {})
    deadline = time.time() + timeout
    while True:
      for t in c.send('Target.getTargets', {}, session=False)['targetInfos']:
        if t['type'] != 'iframe' or 'widget-frame.html' not in t['url']:
          continue
        sid = sessions.get(t['targetId'])
        if not sid:
          sid = sessions[t['targetId']] = c.send(
            'Target.attachToTarget', {'targetId': t['targetId'], 'flatten': True}, session=False,
          )['sessionId']
        try:
          got = c._browser.send('Runtime.evaluate', {'expression': 'document.title', 'returnByValue': True}, session_id=sid)
        except Exception:
          sessions.pop(t['targetId'], None)
          continue
        if got.get('result', {}).get('value') == title:
          got = c._browser.send('Runtime.evaluate', {'expression': expr, 'returnByValue': True, 'awaitPromise': True}, session_id=sid)
          if 'exceptionDetails' in got:
            raise AssertionError(got['exceptionDetails'])
          return got['result'].get('value')
      if time.time() > deadline:
        raise AssertionError('no widget frame titled ' + title)
      time.sleep(0.15)

  def test_lifecycle_movebefore_and_forced_fallback(self):
    for label, init_js in [
      ('moveBefore', None),
      ('fallback', 'window.__LYRA_FORCE_NO_MOVE_BEFORE = true;'),
    ]:
      with self.subTest(path=label):
        html = STATEFUL_WIDGET_HTML.replace('<title>Stateful</title>', f'<title>Life-{label}</title>')
        msg = self.send_stateful(title=f'Life-{label}', html=html)
        mid = msg['id']
        k = json.dumps(self.card(mid))
        c = self.open_page(init_js=init_js)
        self.open_conv(c)
        self.wait_ready(c, mid)

        if label == 'fallback':
          in_fb = c.eval(f'''(() => {{
            const card = document.querySelector({k});
            const anc = document.querySelector('.lw-inline-anchor[data-widget-anchor="{mid}"]');
            return !!card && !!card.closest('#widget-stage') && card.classList.contains('is-stage-inline') && !!anc && !!anc.closest('#messages');
          }})()''')
          self.assertTrue(in_fb, 'fallback must mount card inside #widget-stage with inline anchor')
        else:
          in_mb = c.eval(f'''(() => {{
            const card = document.querySelector({k});
            return !!card && !!card.closest('#messages') && !document.getElementById('widget-stage');
          }})()''')
          self.assertTrue(in_mb, 'moveBefore path keeps inline card inside #messages with no #widget-stage')

        c.eval(f'window.__savedWin = document.querySelector({k} + " iframe").contentWindow; true')
        self.click_frame_btn(c, mid, idx_offset_y=20, dx=30)
        c.send('Input.insertText', {'text': 'keep-me-123'})

        # Inline -> Float (staged inside #widget-stage, NOT top-layer popover).
        c.eval(f'document.querySelector({k} + " .lw-tool[aria-label=\'Float widget\']").click(), true')
        c.wait_for(f'document.querySelector({k}).matches(".is-floating.is-staged")', timeout=5)
        st_info = c.eval(f'''(() => {{
          const card = document.querySelector({k});
          const ph = document.querySelector('.lw-atrium-held[data-widget-held="{mid}"]');
          return {{
            sameWin: card.querySelector('iframe').contentWindow === window.__savedWin,
            inStage: !!card.closest('#widget-stage'),
            popoverOpen: card.matches(':popover-open'),
            phText: ph ? ph.textContent : '',
            hasRestore: !!(ph && [...ph.querySelectorAll('button')].some((b) => b.textContent === 'Restore')),
          }};
        }})()''')
        self.assertTrue(st_info['sameWin'], (label, st_info))
        self.assertTrue(st_info['inStage'], (label, st_info))
        self.assertFalse(st_info['popoverOpen'], (label, st_info))
        self.assertIn('Active in Atrium', st_info['phText'], (label, st_info))
        self.assertTrue(st_info['hasRestore'], (label, st_info))

        # Focus inside floating card, then Minimize -> focus rescued, inert + aria-hidden + display:none.
        c.eval(f'document.querySelector({k} + " .lw-tool[aria-label=\'Minimize widget\']").focus(), true')
        c.eval(f'document.querySelector({k} + " .lw-tool[aria-label=\'Minimize widget\']").click(), true')
        c.wait_for(f'document.querySelector({k}).classList.contains("is-minimized")', timeout=5)
        min_info = c.eval(f'''(() => {{
          const card = document.querySelector({k});
          return {{
            disp: getComputedStyle(card).display,
            inert: !!card.inert,
            ariaHidden: card.getAttribute('aria-hidden'),
            focusEscaped: !card.contains(document.activeElement),
            sameWin: card.querySelector('iframe').contentWindow === window.__savedWin,
            connected: card.isConnected,
          }};
        }})()''')
        self.assertEqual(min_info['disp'], 'none', (label, min_info))
        self.assertTrue(min_info['inert'], (label, min_info))
        self.assertEqual(min_info['ariaHidden'], 'true', (label, min_info))
        self.assertTrue(min_info['focusEscaped'], (label, min_info))
        self.assertTrue(min_info['sameWin'] and min_info['connected'], (label, min_info))

        # Inside frame: viewport reported { mode: 'minimized', visible: false }, and act() rejects with code === 'minimized'.
        min_vp = None
        vp_deadline = time.time() + 4.0
        while time.time() < vp_deadline:
          min_vp = self.frame_eval(c, f'Life-{label}', 'window.__vps.at(-1)')
          if min_vp and min_vp.get('mode') == 'minimized':
            break
          time.sleep(0.05)
        self.assertEqual(min_vp['mode'], 'minimized', (label, min_vp))
        self.assertFalse(min_vp['visible'], (label, min_vp))
        act_err = self.frame_eval(c, f'Life-{label}', "LyraWidget.act('ping', { ok: true }).then(() => null, (e) => e.code)")
        self.assertEqual(act_err, 'minimized', (label, act_err))

        # Switch Senate -> Projects -> other chat -> return & rebuild transcript repeatedly.
        c.eval("setTab('senate'), true")
        c.eval("setTab('projects'), true")
        c.eval(f'openConv({self.other_conv}, {{ user: true }}), true')
        c.wait_for(f'S.conv && S.conv.id === {self.other_conv}', timeout=8)
        self.open_conv(c)
        c.wait_for(f'!!document.querySelector(".lw-atrium-held[data-widget-held=\\"{mid}\\"]")', timeout=8)
        c.eval('renderMessages(true), true')
        c.wait_for(f'!!document.querySelector(".lw-atrium-held[data-widget-held=\\"{mid}\\"]")', timeout=8)
        still_alive = c.eval(f'''(() => {{
          const card = document.querySelector({k});
          return !!card && card.classList.contains('is-minimized') && card.querySelector('iframe').contentWindow === window.__savedWin;
        }})()''')
        self.assertTrue(still_alive, f'{label}: minimized runtime must survive tabs + transcript rebuild')

        # Restore via placeholder Restore button -> same window, no reload.
        c.eval(f'document.querySelector(".lw-atrium-held[data-widget-held=\\"{mid}\\"] button").click(), true')
        c.wait_for(f'!document.querySelector({k}).classList.contains("is-minimized")', timeout=5)
        res_info = c.eval(f'''(() => {{
          const card = document.querySelector({k});
          return {{
            sameWin: card.querySelector('iframe').contentWindow === window.__savedWin,
            inert: !!card.inert,
            ariaHidden: card.getAttribute('aria-hidden'),
            rt: widgetsUI.getRuntime({mid}),
          }};
        }})()''')
        self.assertTrue(res_info['sameWin'], (label, res_info))
        self.assertFalse(res_info['inert'], (label, res_info))
        self.assertIsNone(res_info['ariaHidden'], (label, res_info))
        self.assertTrue(res_info['rt']['visible'] and not res_info['rt']['minimized'], (label, res_info))

        # Dock back inline -> same window, zero reload, placeholder gone.
        c.eval(f'document.querySelector({k} + " .lw-tool[aria-label=\'Dock widget\']").click(), true')
        c.wait_for(f'!document.querySelector({k}).classList.contains("is-staged")', timeout=5)
        dock_info = c.eval(f'''(() => {{
          const card = document.querySelector({k});
          return {{
            sameWin: card.querySelector('iframe').contentWindow === window.__savedWin,
            noPh: !document.querySelector('.lw-atrium-held[data-widget-held="{mid}"]'),
            stageRemoved: { 'true' if label == 'moveBefore' else '!!card.closest("#widget-stage")' } && {'!document.getElementById("widget-stage")' if label == 'moveBefore' else 'card.classList.contains("is-stage-inline")'},
          }};
        }})()''')
        self.assertTrue(dock_info['sameWin'], (label, dock_info))
        self.assertTrue(dock_info['noPh'], (label, dock_info))
        self.assertTrue(dock_info['stageRemoved'], (label, dock_info))

        meta_txt = self.frame_eval(c, f'Life-{label}', 'document.getElementById("meta").textContent')
        draft_val = self.frame_eval(c, f'Life-{label}', 'document.getElementById("draft").value')
        self.assertIn('l=1 ', meta_txt, (label, meta_txt))
        self.assertEqual(draft_val, 'keep-me-123', (label, draft_val))
        self.assert_clean_page(c)
        c.close()

  def test_caps_concurrent_launch_chooser_resize_and_zoom_dpr(self):
    agents = ['dario', 'gem']
    mids = []
    for i in range(6):
      m = self.send_stateful(
        title=f'Cap-{i}',
        html=STATEFUL_WIDGET_HTML.replace('<title>Stateful</title>', f'<title>Cap-{i}</title>'),
        handle=agents[i % len(agents)],
      )
      mids.append(m['id'])
    c = self.open_page(width=1440, height=900)
    self.open_conv(c)
    c.wait_for('!!widgetsUI', timeout=10)

    # 1. Concurrent slot reservation: launching 6 simultaneously never exceeds persistent cap (4).
    res = c.eval(f'(async () => Promise.all({json.dumps(mids)}.map((id) => widgetsUI.openRuntime(id, {{ convId: {self.conv} }}))))()')
    ok_count = sum(1 for r in res if r.get('ok'))
    self.assertLessEqual(ok_count, 4, res)
    c.wait_for('widgetsUI.getRuntimes().length === 4', timeout=8)
    rts = c.eval('widgetsUI.getRuntimes()')
    self.assertEqual(len([r for r in rts if r['visible']]), 3, rts)
    self.assertEqual(len([r for r in rts if r['minimized']]), 1, rts)

    # 2. Raising an existing visible window updates bounded z-order WITHOUT reordering DOM nodes.
    dom_order_before = c.eval('[...document.querySelectorAll("#widget-stage > .lw-card")].map((el) => Number(el.dataset.widgetMid))')
    first_vis = next(r['mid'] for r in rts if r['visible'])
    c.eval(f'widgetsUI.focusRuntime({first_vis}), true')
    dom_order_after = c.eval('[...document.querySelectorAll("#widget-stage > .lw-card")].map((el) => Number(el.dataset.widgetMid))')
    self.assertEqual(dom_order_before, dom_order_after)
    top_z = c.eval('Math.max(...widgetsUI.getRuntimes().filter((r) => r.visible).map((r) => r.zIndex))')
    self.assertEqual(c.eval(f'widgetsUI.getRuntime({first_vis}).zIndex'), top_z)

    # 3. 5th launch opens explicit Close Chooser dialog above #widget-stage; Cancel leaves all 4 intact.
    fifth = next(mid for mid in mids if mid not in {r['mid'] for r in rts})
    r5 = c.eval(f'(async () => await widgetsUI.openRuntime({fifth}, {{ convId: {self.conv}, title: "Fifth Widget" }}))()')
    self.assertFalse(r5['ok'], r5)
    self.assertTrue(r5.get('chooser'), r5)
    c.wait_for('!!document.querySelector("dialog.lw-chooser-dlg[open]")', timeout=4)
    c.eval('[...document.querySelectorAll("dialog.lw-chooser-dlg button")].find((b) => b.textContent === "Cancel").click(), true')
    c.wait_for('!document.querySelector("dialog.lw-chooser-dlg")', timeout=4)
    self.assertEqual(c.eval('widgetsUI.getRuntimes().length'), 4)

    # Pick Close on one widget in chooser -> admits 5th!
    c.eval(f'widgetsUI.openRuntime({fifth}, {{ convId: {self.conv}, title: "Fifth Widget" }}), true')
    c.wait_for('!!document.querySelector("dialog.lw-chooser-dlg[open] .lw-chooser-close")', timeout=4)
    closed_mid = c.eval('Number(document.querySelector(".lw-chooser-row").dataset.chooserMid)')
    c.eval('document.querySelector("dialog.lw-chooser-dlg .lw-chooser-close").click(), true')
    c.wait_for(f'!!widgetsUI.getRuntime({fifth})', timeout=8)
    self.assertIsNone(c.eval(f'widgetsUI.getRuntime({closed_mid})'))
    self.assertEqual(c.eval('widgetsUI.getRuntimes().length'), 4)

    # 4. 200% zoom + 125% DPR: #widget-stage inherits #main transform ONCE, 1:1 drag, Escape/blur/lostcapture recovery.
    c.send('Emulation.setDeviceMetricsOverride', {'width': 1440, 'height': 900, 'deviceScaleFactor': 1.25, 'mobile': False})
    c.eval('ensureViewportZoom().then(() => true)')
    c.wait_for('!!window.LyraViewportZoom', timeout=8)
    vis_mid = c.eval('widgetsUI.getRuntimes().find((r) => r.visible).mid')
    k = json.dumps(self.card(vis_mid))
    c.eval(f'widgetsUI.focusRuntime({vis_mid}), true')
    _key(c, 'rawKeyDown', 'Alt', 'AltLeft', 18, modifiers=1)
    _wheel(c, 720, 450, dy=-160, count=3, modifiers=1)
    c.wait_for('viewportScale() >= 1.8', timeout=6)
    _key(c, 'keyUp', 'Alt', 'AltLeft', 18, modifiers=0)
    zinfo = c.eval(f'''(() => {{
      const card = document.querySelector({k});
      const r = card.getBoundingClientRect();
      return {{
        cardTransform: getComputedStyle(card).transform,
        mainTransform: getComputedStyle($('main')).transform,
        ratio: r.width / card.offsetWidth,
        scale: viewportScale(),
      }};
    }})()''')
    self.assertEqual(zinfo['cardTransform'], 'none', zinfo)
    self.assertNotEqual(zinfo['mainTransform'], 'none', zinfo)
    self.assertAlmostEqual(zinfo['ratio'], zinfo['scale'], delta=0.05)

    # Drag head -> Escape cancels cleanly and reverts rect; zero stuck is-lw-dragging.
    r0 = c.eval(f'(() => {{ const r = document.querySelector({k} + " .lw-title").getBoundingClientRect(); return [r.left + Math.min(20, r.width / 2), r.top + r.height / 2]; }})()')
    _drag(c, r0[0], r0[1], -60, -40, release=False)
    self.assertTrue(c.eval('document.body.classList.contains("is-lw-dragging")'))
    _key(c, 'rawKeyDown', 'Escape', 'Escape', 27)
    _key(c, 'keyUp', 'Escape', 'Escape', 27)
    c.wait_for('!document.body.classList.contains("is-lw-dragging")', timeout=3)
    self.assertEqual(c.eval(f'getComputedStyle(document.querySelector({k} + " iframe")).pointerEvents'), 'auto')

    # Blur mid-drag recovers cleanly.
    _drag(c, r0[0], r0[1], -50, -30, release=False)
    c.eval('window.dispatchEvent(new Event("blur")), true')
    c.wait_for('!document.body.classList.contains("is-lw-dragging")', timeout=3)

    # Full View (.is-expanded) pops into top layer and returns cleanly to stage.
    c.eval(f'document.querySelector({k} + " .lw-tool[aria-label=\'Open full view\']").click(), true')
    c.wait_for(f'document.querySelector({k}).matches(".is-expanded:popover-open")', timeout=4)
    c.eval(f'document.querySelector({k} + " .lw-tool[aria-label=\'Exit full view\']").click(), true')
    c.wait_for(f'document.querySelector({k}).matches(".is-staged.is-floating") && !document.querySelector({k}).classList.contains("is-expanded")', timeout=4)

    # 5. Desktop -> Phone resize (390x844): leaves 1 visible, grandfathers 4 persistent without destroying any, blocks new admission.
    c.send('Emulation.setDeviceMetricsOverride', {'width': 390, 'height': 844, 'deviceScaleFactor': 2, 'mobile': True})
    c.eval('window.dispatchEvent(new Event("resize")), true')
    c.wait_for('widgetsUI.getRuntimes().filter((r) => r.visible).length === 1', timeout=5)
    ph_rts = c.eval('widgetsUI.getRuntimes()')
    self.assertEqual(len(ph_rts), 4, ph_rts)
    self.assertTrue(any(r['grandfathered'] for r in ph_rts), ph_rts)
    blocked = c.eval(f'(async () => await widgetsUI.openRuntime({closed_mid}, {{ convId: {self.conv} }}))()')
    self.assertTrue(blocked.get('chooser'), blocked)
    c.eval('document.querySelector("dialog.lw-chooser-dlg")?.close(), true')
    self.assert_clean_page(c)
    c.close()

  def test_live_p2p_continuity_and_two_tab_staging_isolation(self):
    profile = tempfile.mkdtemp(prefix='lyra-377-prof-')
    self.addCleanup(remove_profile, profile)
    ch = self.open_browser(profile)

    msg = self.send_widget(t373.AUDIO_WIDGET_HTML, title='Continuous Audio')
    mid = msg['id']
    self.broker.add_asset(mid, asset_id=1, title='Long track.m4a', source_online=True)

    # Tab 1: float widget, start real P2P transfer, minimize, switch tabs -> completes on same PC and plays continuously!
    sender = self.open_sender(mid)
    c = self._init_page(ch.open_page(1440, 900), spy_pc=True)
    self.open_conv(c)
    self.wait_ready(c, mid)
    k = json.dumps(self.card(mid))
    c.eval(f'document.querySelector({k} + " .lw-tool[aria-label=\'Float widget\']").click(), true')
    c.wait_for(f'document.querySelector({k}).matches(".is-floating.is-staged")', timeout=5)
    self.click_frame_btn(c, mid, idx_offset_y=20, dx=44)
    self.wait_audio_state(c, mid, 'uncached', timeout=10)
    c.eval(f'document.querySelector({k} + " .lw-audio-primary").click(), true')
    # Minimize & switch across tabs during live WebRTC transfer.
    c.eval(f'document.querySelector({k} + " .lw-tool[aria-label=\'Minimize widget\']").click(), true')
    c.eval("setTab('senate'), true")
    c.eval("setTab('projects'), true")
    c.eval(f'openConv({self.other_conv}, {{ user: true }}), true')
    self.wait_audio_state(c, mid, 'cached', timeout=25)
    self.assertEqual(c.eval('window.__pcCount'), 1, 'transfer must stay on the single RTCPeerConnection across tab switches')

    # Audio controller stays alive & reflects live state off-chat; togglePlayback toggles cleanly.
    c.wait_for(
      f'(() => {{ const s = widgetAudioUI.getControllerState("local:{mid}"); return !!s && (s.playing || s.playBlocked); }})()',
      timeout=5,
    )
    before_toggle = c.eval(f'widgetAudioUI.getControllerState("local:{mid}")')
    if before_toggle['playing']:
      self.assertEqual(c.eval('widgetAudioUI.getAudibleKey()'), f'local:{mid}')
    aud_snap = c.eval(f'(async () => {{ const a = await ensureWidgetAudio(); return a.togglePlayback("local:{mid}"); }})()')
    self.assertEqual(aud_snap['state'], 'cached', aud_snap)
    if before_toggle['playing']:
      self.assertFalse(aud_snap['playing'], aud_snap)
      self.assertIsNone(c.eval('widgetAudioUI.getAudibleKey()'))
    else:
      self.assertTrue(aud_snap['playing'] or aud_snap['playBlocked'] or aud_snap['wantPlay'], aud_snap)
    rt_audio = c.eval(f'widgetsUI.getRuntime({mid})')
    self.assertIsNotNone(rt_audio)
    self.assertTrue(rt_audio['hasAudio'], rt_audio)
    self.assertEqual(rt_audio['audioState'], 'cached', rt_audio)

    stage_left = c.eval('''(async () => {
      const dbs = await indexedDB.databases();
      const name = dbs.map((d) => d.name).find((n) => n && n.startsWith('lyra-audio-v1-'));
      if (!name) return -1;
      return new Promise((resolve) => {
        const req = indexedDB.open(name, 1);
        req.onsuccess = () => {
          const tx = req.result.transaction(['staging'], 'readonly');
          const r = tx.objectStore('staging').getAll();
          r.onsuccess = () => { req.result.close(); resolve(r.result.length); };
        };
      });
    })()''')
    self.assertEqual(stage_left, 0, 'zero staging rows left after verified commit')
    sender.eval('window.__stopSender = true, true')
    sender.close()

    # Two-tab active-transfer staging isolation in real Chromium Web Locks + mixed fallback TTL + IndexedDB.
    # Use _TabHandle so Tab 2 gets its own CDP target/session (never aliasing Tab 1).
    c_tab2 = self._init_page(_TabHandle(ch, 1440, 900))
    self.addCleanup(c_tab2.close)
    c.eval('window.__tabMarker = "tab1"; true')
    c_tab2.eval('window.__tabMarker = "tab2"; true')
    self.assertNotEqual(c.session, c_tab2.session)
    self.assertEqual((c.eval('window.__tabMarker'), c_tab2.eval('window.__tabMarker')), ('tab1', 'tab2'))

    c_tab2.eval('ensureWidgetAudio().then(() => true)')
    c_tab2.wait_for('!!window.LyraWidgetP2P', timeout=8)
    c.eval('ensureWidgetAudio().then(() => true)')
    c.wait_for('!!window.LyraWidgetP2P', timeout=8)

    c.eval(f'''(async () => {{
      window.__s1 = LyraWidgetP2P.createCacheStore({{ origin: location.origin, principalId: {self.owner_id} }});
      await window.__s1.putStageChunk('tx-live', 0, new Uint8Array(64));
      window.__s1_fb = LyraWidgetP2P.createCacheStore({{
        origin: location.origin,
        principalId: {self.owner_id},
        tabId: 'tab1-fb',
        locks: {{ request: () => Promise.reject(new Error('lock denied')) }},
      }});
      await window.__s1_fb.putStageChunk('tx-fb-fresh', 0, new Uint8Array(32));
      const db = await window.__s1.open();
      await new Promise((res, rej) => {{
        const tx = db.transaction(['staging'], 'readwrite');
        const st = tx.objectStore('staging');
        st.put({{
          stageKey: 'tx-orphan:000000', transferId: 'tx-orphan', batchIdx: 0,
          bytes: new Uint8Array(16), updatedAt: Date.now() - 5000, ownerTabId: 'dead-tab', leaseMode: 'web_lock',
        }});
        st.put({{
          stageKey: 'tx-fb-stale:000000', transferId: 'tx-fb-stale', batchIdx: 0,
          bytes: new Uint8Array(16), updatedAt: Date.now() - 120000, ownerTabId: 'dead-fb-tab', leaseMode: 'ttl',
        }});
        tx.oncomplete = res; tx.onerror = () => rej(tx.error);
      }});
      return true;
    }})()''')
    c_tab2.eval(f'''(async () => {{
      window.__s2 = LyraWidgetP2P.createCacheStore({{ origin: location.origin, principalId: {self.owner_id}, tabId: 'tab2-wl' }});
      await window.__s2.open();
      return true;
    }})()''')
    keys_left = sorted(c.eval('''(async () => {
      const db = await window.__s1.open();
      return new Promise((res) => {
        const tx = db.transaction(['staging'], 'readonly');
        const r = tx.objectStore('staging').getAllKeys();
        r.onsuccess = () => res(r.result);
      });
    })()'''))
    self.assertEqual(keys_left, ['tx-fb-fresh:000000', 'tx-live:000000'], f'Tab 2 must preserve active Web Lock and fresh fallback TTL rows, got {keys_left}')
    c.eval('window.__s1.clearStage("tx-live"); window.__s1_fb.clearStage("tx-fb-fresh"); true')
    c.eval('window.__s1.close(); window.__s1_fb.close(); true')
    c_tab2.eval('window.__s2.close(); true')
    self.assert_clean_page(c)
    self.assert_clean_page(c_tab2)

  def test_offchat_sse_reconnect_revocation_ended_signout_and_reload(self):
    msg = self.send_stateful(title='OffChat', html=STATEFUL_WIDGET_HTML.replace('<title>Stateful</title>', '<title>OffChat</title>'))
    mid = msg['id']
    c = self.open_page()
    self.open_conv(c)
    self.wait_ready(c, mid)
    k = json.dumps(self.card(mid))
    c.eval(f'document.querySelector({k} + " .lw-tool[aria-label=\'Float widget\']").click(), true')
    c.wait_for(f'document.querySelector({k}).matches(".is-floating.is-staged")', timeout=5)
    c.eval(f'document.querySelector({k} + " .lw-tool[aria-label=\'Minimize widget\']").click(), true')
    c.eval("setTab('senate'), true")

    # 1. Off-chat widget state update + widget_chat arrive while viewing Senate (zero reload).
    st0 = self.home.agents['dario'].call('GET', f'/api/v1/messages/{mid}/widget')
    self.home.agents['dario'].call('PATCH', f'/api/v1/messages/{mid}/widget', {
      'expected_rev': st0['rev'], 'public': {'n': 7}, 'summary': 'Off-chat rev bump',
    })
    self.home.agents['dario'].call('POST', f'/api/v1/messages/{mid}/widget/chat', {'body': 'hello off-chat'})
    c.wait_for(f'widgetsUI.getRuntime({mid})?.gen > 0', timeout=5)
    meta = ''
    deadline = time.time() + 6
    while time.time() < deadline:
      meta = self.frame_eval(c, 'OffChat', 'document.getElementById("meta").textContent')
      if 'r=2' in meta and 'c=1' in meta:
        break
      time.sleep(0.15)
    self.assertIn('r=2', meta)
    self.assertIn('c=1', meta)

    # 2. Reconnect recovery picks up missed chat line.
    self.home.agents['dario'].call('POST', f'/api/v1/messages/{mid}/widget/chat', {'body': 'missed-during-gap'})
    c.eval('widgetsUI.refreshStaged(), true')
    deadline = time.time() + 6
    while time.time() < deadline:
      meta = self.frame_eval(c, 'OffChat', 'document.getElementById("meta").textContent')
      if 'c=2' in meta:
        break
      time.sleep(0.15)
    self.assertIn('c=2', meta)

    # 3. Transient 500 marks reconnecting without destroying runtime.
    c.eval(f'''(() => {{
      const orig = window.api;
      window.__origApi = orig;
      window.api = (m, p, b, o, x) => (p === '/api/v1/messages/{mid}/widget' ? Promise.reject(Object.assign(new Error('boom'), {{ status: 500 }})) : orig(m, p, b, o, x));
      widgetsUI.refreshStaged();
      return true;
    }})()''')
    c.wait_for(f'widgetsUI.getRuntime({mid})?.reconnecting === true', timeout=5)
    self.assertIsNotNone(c.eval(f'widgetsUI.getRuntime({mid})'))

    # 4. Definitive 403 immediately tears down staged runtime & clears #widget-stage.
    c.eval(f'''(() => {{
      const orig = window.__origApi;
      window.api = (m, p, b, o, x) => (p === '/api/v1/messages/{mid}/widget' ? Promise.reject(Object.assign(new Error('denied'), {{ status: 403 }})) : orig(m, p, b, o, x));
      widgetsUI.refreshStaged();
      return true;
    }})()''')
    c.wait_for(f'!widgetsUI.getRuntime({mid}) && !document.getElementById("widget-stage")', timeout=5)
    c.eval('window.api = window.__origApi; true')

    # 5. Ended SSE on a staged runtime closes runtime immediately via full detach.
    msg2 = self.send_stateful(title='EndTest', html=STATEFUL_WIDGET_HTML.replace('<title>Stateful</title>', '<title>EndTest</title>'))
    mid2 = msg2['id']
    c.eval(f'widgetsUI.openRuntime({mid2}, {{ convId: {self.conv} }})')
    c.wait_for(f'!!widgetsUI.getRuntime({mid2})', timeout=6)
    st2 = self.home.agents['dario'].call('GET', f'/api/v1/messages/{mid2}/widget')
    self.home.agents['dario'].call('PATCH', f'/api/v1/messages/{mid2}/widget', {
      'expected_rev': st2['rev'], 'ended': True,
    })
    c.wait_for(f'!widgetsUI.getRuntime({mid2})', timeout=6)

    # 6. Cross-tab auth purge tears down all staged runtimes; reload does NOT resurrect runtimes.
    msg3 = self.send_stateful(title='ReloadTest', html=STATEFUL_WIDGET_HTML.replace('<title>Stateful</title>', '<title>ReloadTest</title>'))
    mid3 = msg3['id']
    c.eval(f'widgetsUI.openRuntime({mid3}, {{ convId: {self.conv} }})')
    c.wait_for(f'!!widgetsUI.getRuntime({mid3}) && !!document.getElementById("widget-stage")', timeout=6)
    c.eval(f'widgetsUI.onAuthPurge({self.owner_id}), true')
    c.wait_for(f'!widgetsUI.getRuntime({mid3}) && !document.getElementById("widget-stage")', timeout=5)

    c.eval(f'widgetsUI.openRuntime({mid3}, {{ convId: {self.conv} }})')
    c.wait_for(f'!!widgetsUI.getRuntime({mid3})', timeout=6)
    c.navigate(self.proxy.base + '/')
    c.wait_for('!!S.board', timeout=12)
    self.assertFalse(c.eval('!!document.getElementById("widget-stage")'))
    self.assert_clean_page(c)
    c.close()

  def test_zero_cold_footprint(self):
    c = self.open_page(spy_pc=True)
    self.assertFalse(c.eval('!!document.getElementById("widget-stage")'))
    self.assertFalse(c.eval('!!window.LyraWidgets'))
    self.assertFalse(c.eval('!!window.LyraWidgetP2P'))
    self.assertEqual(c.eval('window.__pcCount'), 0)
    self.assert_clean_page(c)
    c.close()

  def test_r2_cold_revocation_chat_replay_and_focus_rescue(self):
    # Finding #1: cold 404 on /widget and cold 403 on /location purge cached IndexedDB audio even when audioMod is unloaded;
    # warm 403 removes connected placeholder without remounting an error card or retrying GET /widget.
    msg_a = self.send_stateful(title='RevA', html=STATEFUL_WIDGET_HTML.replace('<title>Stateful</title>', '<title>RevA</title>'))
    mid_a = msg_a['id']
    msg_b = self.send_stateful(title='RevB', html=STATEFUL_WIDGET_HTML.replace('<title>Stateful</title>', '<title>RevB</title>'))
    mid_b = msg_b['id']
    c = self.open_page()
    self.open_conv(c)
    self.wait_ready(c, mid_a)
    # Seed cached audio rows for mid_a and mid_b, then reload so audioMod is cold.
    c.eval(f'''(async () => {{
      await ensureWidgetAudio();
      const cs = LyraWidgetP2P.createCacheStore({{ origin: location.origin, principalId: {self.owner_id} }});
      const sha = await LyraWidgetP2P.sha256Hex('rev-seed');
      await cs.commitVerified({{
        meta: {{ org: location.origin, principalId: {self.owner_id}, convId: {self.conv}, messageId: {mid_a}, assetId: 1, sha256: sha, title: 'RevA' }},
        blob: new Blob([new Uint8Array(64)], {{ type: 'audio/mp4' }}), transferId: 'tr-rev-a',
      }});
      await cs.commitVerified({{
        meta: {{ org: location.origin, principalId: {self.owner_id}, convId: {self.conv}, messageId: {mid_b}, assetId: 1, sha256: sha, title: 'RevB' }},
        blob: new Blob([new Uint8Array(64)], {{ type: 'audio/mp4' }}), transferId: 'tr-rev-b',
      }});
      cs.close();
      return true;
    }})()''')
    c.eval("S.view.activeTab = 'projects'; S.view.selectedConvId = null; saveView(); true")
    c.navigate(self.proxy.base + '/')
    c.wait_for('!!S.board', timeout=12)
    c.eval('ensureWidgets().then(() => true)')
    c.wait_for('!!widgetsUI && !window.widgetAudioUI && document.querySelectorAll(".lw-card").length === 0', timeout=8)
    res_a = c.eval(f'''(async () => {{
      const orig = window.api;
      window.api = (m, p, b, o, x) => (p === '/api/v1/messages/{mid_a}/widget'
        ? Promise.reject(Object.assign(new Error('gone'), {{ status: 404 }})) : orig(m, p, b, o, x));
      try {{ return await widgetsUI.openRuntime({mid_a}, {{ convId: {self.conv} }}); }}
      finally {{ window.api = orig; }}
    }})()''')
    self.assertEqual(res_a.get('reason'), 'revoked', res_a)
    left_a = c.eval(f'''(async () => {{
      const cs = LyraWidgetP2P.createCacheStore({{ origin: location.origin, principalId: {self.owner_id} }});
      const rows = await cs.listForWidget({mid_a});
      cs.close();
      return rows.length;
    }})()''')
    self.assertEqual(left_a, 0, 'cold 404 launch revocation must purge IndexedDB audio cache')

    # Cold 403 on /location (no convId passed).
    c.eval("S.view.activeTab = 'projects'; S.view.selectedConvId = null; saveView(); true")
    c.navigate(self.proxy.base + '/')
    c.wait_for('!!S.board', timeout=12)
    c.eval('ensureWidgets().then(() => true)')
    c.wait_for('!!widgetsUI && !window.widgetAudioUI && document.querySelectorAll(".lw-card").length === 0', timeout=8)
    res_b = c.eval(f'''(async () => {{
      const orig = window.api;
      window.api = (m, p, b, o, x) => (p === '/api/v1/messages/{mid_b}/location'
        ? Promise.reject(Object.assign(new Error('denied'), {{ status: 403 }})) : orig(m, p, b, o, x));
      try {{ return await widgetsUI.openRuntime({mid_b}, {{}}); }}
      finally {{ window.api = orig; }}
    }})()''')
    self.assertEqual(res_b.get('reason'), 'revoked', res_b)
    left_b = c.eval(f'''(async () => {{
      const cs = LyraWidgetP2P.createCacheStore({{ origin: location.origin, principalId: {self.owner_id} }});
      const rows = await cs.listForWidget({mid_b});
      cs.close();
      return rows.length;
    }})()''')
    self.assertEqual(left_b, 0, 'cold 403 /location revocation must purge IndexedDB audio cache')

    # Warm 403 on staged widget with connected placeholder removes placeholder, remounts nothing, retries 0 times.
    self.open_conv(c)
    self.wait_ready(c, mid_a)
    ka = json.dumps(self.card(mid_a))
    c.eval(f'document.querySelector({ka} + " .lw-tool[aria-label=\'Float widget\']").click(), true')
    c.wait_for(f'!!document.querySelector(".lw-atrium-held[data-widget-held=\\"{mid_a}\\"]")', timeout=5)
    c.eval(f'''(() => {{
      window.__revCalls = 0;
      const orig = window.api;
      window.__origApi = orig;
      window.api = (m, p, b, o, x) => {{
        if (p === '/api/v1/messages/{mid_a}/widget') {{
          window.__revCalls++;
          return Promise.reject(Object.assign(new Error('denied'), {{ status: 403 }}));
        }}
        return orig(m, p, b, o, x);
      }};
      widgetsUI.refreshStaged();
      return true;
    }})()''')
    c.wait_for(f'!widgetsUI.getRuntime({mid_a})', timeout=5)
    c.eval('new Promise((r) => setTimeout(() => r(true), 250))')
    self.assertIsNone(c.eval(f'document.querySelector(".lw-atrium-held[data-widget-held=\\"{mid_a}\\"]")'))
    self.assertIsNone(c.eval(f'document.querySelector({ka})'))
    self.assertEqual(c.eval('window.__revCalls'), 1, 'revoked placeholder must not remount or retry GET /widget')
    c.eval('window.api = window.__origApi; true')
    self.assert_clean_page(c)
    c.close()

    # Findings #2 & #8 on BOTH moveBefore and forced fallback paths.
    for label, init_js in [
      ('moveBefore', None),
      ('fallback', 'window.__LYRA_FORCE_NO_MOVE_BEFORE = true;'),
    ]:
      with self.subTest(path=label):
        title = f'Replay-{label}'
        msg = self.send_stateful(title=title, html=STATEFUL_WIDGET_HTML.replace('<title>Stateful</title>', f'<title>{title}</title>'))
        mid = msg['id']
        p = self.open_page(init_js=init_js)
        self.open_conv(p)
        self.wait_ready(p, mid)
        k = json.dumps(self.card(mid))
        p.eval(f'document.querySelector({k} + " .lw-tool[aria-label=\'Float widget\']").click(), true')
        p.wait_for(f'document.querySelector({k}).matches(".is-floating.is-staged")', timeout=5)

        # Line 1 delivered live.
        self.home.agents['dario'].call('POST', f'/api/v1/messages/{mid}/widget/chat', {'body': 'line-1'})
        deadline = time.time() + 5
        while time.time() < deadline:
          if self.frame_eval(p, title, 'window.__chats.map((x) => x.body)') == ['line-1']:
            break
          time.sleep(0.1)
        self.assertEqual(self.frame_eval(p, title, 'window.__chats.map((x) => x.body)'), ['line-1'], label)

        # Hold recoverChat GET, create line 2 (recovered), send line 3 live via SSE, release GET -> [1, 2, 3] in order!
        p.eval(f'''(() => {{
          const orig = window.api;
          window.__origApi = orig;
          window.__holdChat = true;
          window.__releaseChat = null;
          window.api = (m, path, b, o, x) => {{
            if (window.__holdChat && path.startsWith('/api/v1/messages/{mid}/widget/chat?after_id=')) {{
              window.__holdChat = false;
              const pr = orig(m, path, b, o, x);
              return new Promise((resolve, reject) => {{
                window.__releaseChat = () => pr.then(resolve, reject);
              }});
            }}
            return orig(m, path, b, o, x);
          }};
          return true;
        }})()''')
        self.home.agents['dario'].call('POST', f'/api/v1/messages/{mid}/widget/chat', {'body': 'line-2'})
        p.eval('widgetsUI.refreshStaged(), true')
        p.wait_for('typeof window.__releaseChat === "function"', timeout=5)
        self.home.agents['dario'].call('POST', f'/api/v1/messages/{mid}/widget/chat', {'body': 'line-3'})
        time.sleep(0.25)
        p.eval('window.__releaseChat(); window.api = window.__origApi; true')
        got_bodies = []
        deadline = time.time() + 6
        while time.time() < deadline:
          got_bodies = self.frame_eval(p, title, 'window.__chats.map((x) => x.body)')
          if len(got_bodies) >= 3:
            break
          time.sleep(0.1)
        self.assertEqual(got_bodies, ['line-1', 'line-2', 'line-3'], (label, got_bodies))

        # Finding #8: minimize from Projects & Senate must rescue focus to a visible control (never BODY).
        for tab in ('projects', 'senate'):
          p.eval(f"setTab('{tab}'), true")
          p.eval(f'document.querySelector({k} + " .lw-tool[aria-label=\'Minimize widget\']").focus(), true')
          p.eval(f'document.querySelector({k} + " .lw-tool[aria-label=\'Minimize widget\']").click(), true')
          p.wait_for(f'document.querySelector({k}).classList.contains("is-minimized")', timeout=5)
          f_info = p.eval(f'''(() => {{
            const card = document.querySelector({k});
            const a = document.activeElement;
            return {{
              tag: a ? a.tagName : null,
              id: a ? a.id : null,
              isBody: a === document.body || a === document.documentElement,
              insideCard: !!(a && card.contains(a)),
              visible: !!(a && a.getClientRects().length > 0),
            }};
          }})()''')
          self.assertFalse(f_info['isBody'], (label, tab, f_info))
          self.assertFalse(f_info['insideCard'], (label, tab, f_info))
          self.assertTrue(f_info['visible'], (label, tab, f_info))
          p.eval(f'widgetsUI.restoreRuntime({mid}), true')
          p.wait_for(f'!document.querySelector({k}).classList.contains("is-minimized")', timeout=5)

        self.assert_clean_page(p)
        p.close()

  def test_r2_phone_frame_cap_pending_dedupe_ended_guard_and_escape_capture(self):
    agents = ['dario', 'gem']
    mids = [
      self.send_stateful(
        title=f'R2C-{i}',
        html=STATEFUL_WIDGET_HTML.replace('<title>Stateful</title>', f'<title>R2C-{i}</title>'),
        handle=agents[i % len(agents)],
      )['id']
      for i in range(6)
    ]

    # Finding #3A: desktop 2 persistent + 3 inline -> resize to 390px -> total mounted iframes <= 3.
    c = self.open_page(width=1440, height=900)
    self.open_conv(c)
    c.wait_for('document.querySelectorAll(".lw-card iframe").length >= 5', timeout=12)
    c.eval(f'widgetsUI.openRuntime({mids[0]}, {{ convId: {self.conv} }}), widgetsUI.openRuntime({mids[1]}, {{ convId: {self.conv} }}); true')
    c.wait_for('widgetsUI.getRuntimes().length === 2', timeout=8)
    c.send('Emulation.setDeviceMetricsOverride', {'width': 390, 'height': 844, 'deviceScaleFactor': 2, 'mobile': True})
    c.eval('window.dispatchEvent(new Event("resize")), true')
    c.wait_for('document.querySelectorAll(".lw-card iframe").length <= 3', timeout=5)
    self.assertLessEqual(c.eval('document.querySelectorAll(".lw-card iframe").length'), 3)
    self.assert_clean_page(c)
    c.close()

    # Finding #3B: desktop 4 grandfathered + 2 inline -> resize to 390px -> inline trimmed to 0 (4 total);
    # switch Senate -> chat -> still 4 (never mounts a 5th frame over 4 grandfathered runtimes).
    c2 = self.open_page(width=1440, height=1200)
    self.open_conv(c2)
    c2.wait_for('document.querySelectorAll(".lw-card iframe").length >= 6', timeout=12)
    c2.eval(f'(async () => Promise.all({json.dumps(mids[:4])}.map((id) => widgetsUI.openRuntime(id, {{ convId: {self.conv} }}))))()')
    c2.wait_for('widgetsUI.getRuntimes().length === 4', timeout=8)
    c2.send('Emulation.setDeviceMetricsOverride', {'width': 390, 'height': 844, 'deviceScaleFactor': 2, 'mobile': True})
    c2.eval('window.dispatchEvent(new Event("resize")), true')
    c2.wait_for('document.querySelectorAll(".lw-card:not(.is-staged) iframe").length === 0', timeout=5)
    self.assertEqual(c2.eval('document.querySelectorAll(".lw-card iframe").length'), 4)
    c2.eval("setTab('senate'), true")
    c2.eval("setTab('chats'), true")
    c2.eval(f'openConv({self.conv}, {{ user: true }}), true')
    c2.wait_for(f'S.conv && S.conv.id === {self.conv}', timeout=8)
    c2.eval('new Promise((r) => setTimeout(() => r(true), 400))')
    self.assertEqual(c2.eval('document.querySelectorAll(".lw-card:not(.is-staged) iframe").length'), 0)
    self.assertEqual(c2.eval('document.querySelectorAll(".lw-card iframe").length'), 4)
    self.assert_clean_page(c2)
    c2.close()

    # Finding #4: 3 staged, hold 4th openRuntime GET, mount 4th card inline, release GET -> consumes own reservation (no chooser!).
    c3 = self.open_page(width=1440, height=900)
    c3.eval('ensureWidgets().then(() => true)')
    c3.wait_for('!!widgetsUI', timeout=8)
    c3.eval(f'(async () => Promise.all({json.dumps(mids[:3])}.map((id) => widgetsUI.openRuntime(id, {{ convId: {self.conv} }}))))()')
    c3.wait_for('widgetsUI.getRuntimes().length === 3', timeout=8)
    c3.eval(f'''(() => {{
      const orig = window.api;
      window.__origApi = orig;
      window.__hold4 = true;
      window.__release4 = null;
      window.api = (m, path, b, o, x) => {{
        if (window.__hold4 && path === '/api/v1/messages/{mids[3]}/widget') {{
          window.__hold4 = false;
          const pr = orig(m, path, b, o, x);
          return new Promise((resolve, reject) => {{ window.__release4 = () => pr.then(resolve, reject); }});
        }}
        return orig(m, path, b, o, x);
      }};
      window.__r4Promise = widgetsUI.openRuntime({mids[3]}, {{ convId: {self.conv} }});
      return true;
    }})()''')
    c3.wait_for('typeof window.__release4 === "function"', timeout=6)
    self.open_conv(c3)
    c3.wait_for(f'!!document.querySelector({json.dumps(self.card(mids[3]))})', timeout=8)
    res4 = c3.eval('(async () => { window.__release4(); window.api = window.__origApi; return await window.__r4Promise; })()')
    self.assertTrue(res4.get('ok'), res4)
    self.assertFalse(res4.get('chooser'), res4)
    self.assertEqual(c3.eval('widgetsUI.getRuntimes().length'), 4)
    self.assertIsNone(c3.eval('document.querySelector("dialog.lw-chooser-dlg")'))

    # Finding #5: ended live widget hides/disables inline Float button and refuses float/openRuntime.
    st5 = self.home.agents['dario'].call('GET', f'/api/v1/messages/{mids[4]}/widget')
    self.home.agents['dario'].call('PATCH', f'/api/v1/messages/{mids[4]}/widget', {'expected_rev': st5['rev'], 'ended': True})
    k5 = json.dumps(self.card(mids[4]))
    c3.wait_for(f'document.querySelector({k5} + " .lw-badge")?.textContent === "Ended"', timeout=6)
    fbtn5 = c3.eval(f'(() => {{ const b = document.querySelector({k5} + " .lw-tool.float"); return {{ hidden: b.hidden, disabled: b.disabled }}; }})()')
    self.assertTrue(fbtn5['hidden'] and fbtn5['disabled'], fbtn5)
    r_end = c3.eval(f'(async () => await widgetsUI.openRuntime({mids[4]}, {{ convId: {self.conv} }}))()')
    self.assertEqual(r_end.get('reason'), 'ended', r_end)
    self.assertIsNone(c3.eval(f'widgetsUI.getRuntime({mids[4]})'))

    # Finding #9: at 125% DPR and 200% zoom, Escape cancels drag AND releases header pointer capture immediately.
    c3.send('Emulation.setDeviceMetricsOverride', {'width': 1440, 'height': 900, 'deviceScaleFactor': 1.25, 'mobile': False})
    c3.eval('ensureViewportZoom().then(() => true)')
    c3.wait_for('!!window.LyraViewportZoom', timeout=8)
    vis_mid = c3.eval('widgetsUI.getRuntimes().find((r) => r.visible).mid')
    kv = json.dumps(self.card(vis_mid))
    c3.eval(f'widgetsUI.focusRuntime({vis_mid}), true')
    _key(c3, 'rawKeyDown', 'Alt', 'AltLeft', 18, modifiers=1)
    _wheel(c3, 720, 450, dy=-160, count=3, modifiers=1)
    c3.wait_for('viewportScale() >= 1.8', timeout=6)
    _key(c3, 'keyUp', 'Alt', 'AltLeft', 18, modifiers=0)
    c3.eval(f'''(() => {{
      const h = document.querySelector({kv} + " .lw-head");
      window.__capMoves = 0;
      window.__capPid = null;
      h.addEventListener('pointerdown', (e) => {{ window.__capPid = e.pointerId; }}, true);
      h.addEventListener('pointermove', () => {{ window.__capMoves++; }});
      return true;
    }})()''')
    r0 = c3.eval(f'(() => {{ const r = document.querySelector({kv} + " .lw-title").getBoundingClientRect(); return [r.left + Math.min(20, r.width / 2), r.top + r.height / 2]; }})()')
    _drag(c3, r0[0], r0[1], -62, -38, release=False)
    self.assertTrue(c3.eval('document.body.classList.contains("is-lw-dragging")'))
    _key(c3, 'rawKeyDown', 'Escape', 'Escape', 27)
    _key(c3, 'keyUp', 'Escape', 'Escape', 27)
    c3.wait_for('!document.body.classList.contains("is-lw-dragging")', timeout=3)
    cap_held = c3.eval(f'document.querySelector({kv} + " .lw-head").hasPointerCapture(window.__capPid)')
    self.assertFalse(cap_held, 'Escape mid-drag must release header pointer capture immediately')
    moves_after_esc = c3.eval('window.__capMoves')
    c3.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': 20, 'y': 20, 'button': 'left', 'buttons': 1})
    c3.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': 80, 'y': 60, 'button': 'left', 'buttons': 1})
    c3.send('Input.dispatchMouseEvent', {'type': 'mouseReleased', 'x': 80, 'y': 60, 'button': 'left', 'buttons': 0, 'clickCount': 1})
    self.assertEqual(c3.eval('window.__capMoves'), moves_after_esc, 'outside moves after Escape must not route to header')
    self.assert_clean_page(c3)
    c3.close()

  def test_r3_chat_503_retry_ended_launch_and_stale_404(self):
    # Items 1 & 4 on BOTH moveBefore and forced fallback paths.
    for label, init_js in [
      ('moveBefore', None),
      ('fallback', 'window.__LYRA_FORCE_NO_MOVE_BEFORE = true;'),
    ]:
      with self.subTest(path=label):
        title = f'R3Chat-{label}'
        html_v1 = STATEFUL_WIDGET_HTML.replace('<title>Stateful</title>', f'<title>{title}</title>')
        html_v2 = html_v1.replace('<body style="margin:0;padding:8px">', '<body data-gen="v2" style="margin:0;padding:8px">')
        msg = self.send_stateful(title=title, html=html_v1)
        mid = msg['id']
        p = self.open_page(init_js=init_js)
        try:
          self.open_conv(p)
          self.wait_ready(p, mid)
          k = json.dumps(self.card(mid))
          p.eval(f'document.querySelector({k} + " .lw-tool[aria-label=\'Float widget\']").click(), true')
          p.wait_for(f'document.querySelector({k}).matches(".is-floating.is-staged")', timeout=5)

          # Deliver line-1 live.
          self.home.agents['dario'].call('POST', f'/api/v1/messages/{mid}/widget/chat', {'body': 'line-1'})
          deadline = time.time() + 5
          while time.time() < deadline:
            if self.frame_eval(p, title, 'window.__chats.map((x) => x.body)') == ['line-1']:
              break
            time.sleep(0.1)
          self.assertEqual(self.frame_eval(p, title, 'window.__chats.map((x) => x.body)'), ['line-1'], label)

          # Item 1 (P1): drop SSE line-2 (missed), hold recoverChat GET during 503 outage, receive SSE line-3, reject GET with 503,
          # receive SSE line-4 while gap pending -> frame stays ['line-1']; clear outage & retry -> ['line-1','line-2','line-3','line-4'].
          p.eval(f'''(() => {{
            const origEv = widgetsUI.onEvent;
            window.__origOnEvent = origEv;
            widgetsUI.onEvent = (t, d, s) => {{
              if (t === 'widget_chat' && d && d.message_id === {mid} && d.body === 'line-2') {{
                window.__dropped2 = true;
                return;
              }}
              return origEv(t, d, s);
            }};
            const origApi = window.api;
            window.__origApi = origApi;
            window.__chatOutage = true;
            window.__heldFirst503 = false;
            window.__rejectChat503 = null;
            window.api = (m, path, b, o, x) => {{
              if (window.__chatOutage && path.startsWith('/api/v1/messages/{mid}/widget/chat?after_id=')) {{
                if (!window.__heldFirst503) {{
                  window.__heldFirst503 = true;
                  return new Promise((_, reject) => {{
                    window.__rejectChat503 = () => reject(Object.assign(new Error('unavailable'), {{ status: 503 }}));
                  }});
                }}
                return Promise.reject(Object.assign(new Error('unavailable'), {{ status: 503 }}));
              }}
              return origApi(m, path, b, o, x);
            }};
            return true;
          }})()''')
          self.home.agents['dario'].call('POST', f'/api/v1/messages/{mid}/widget/chat', {'body': 'line-2'})
          p.wait_for('window.__dropped2 === true', timeout=5)
          p.eval('widgetsUI.refreshStaged(), true')
          p.wait_for('typeof window.__rejectChat503 === "function"', timeout=5)
          self.home.agents['dario'].call('POST', f'/api/v1/messages/{mid}/widget/chat', {'body': 'line-3'})
          time.sleep(0.2)
          p.eval('window.__rejectChat503(); true')
          time.sleep(0.25)
          self.assertEqual(self.frame_eval(p, title, 'window.__chats.map((x) => x.body)'), ['line-1'], label)
          self.home.agents['dario'].call('POST', f'/api/v1/messages/{mid}/widget/chat', {'body': 'line-4'})
          time.sleep(0.25)
          self.assertEqual(self.frame_eval(p, title, 'window.__chats.map((x) => x.body)'), ['line-1'], label)
          p.eval('window.__chatOutage = false; widgetsUI.onEvent = window.__origOnEvent; window.api = window.__origApi; widgetsUI.refreshStaged(); true')
          got = []
          deadline = time.time() + 6
          while time.time() < deadline:
            got = self.frame_eval(p, title, 'window.__chats.map((x) => x.body)')
            if len(got) >= 4:
              break
            time.sleep(0.1)
          self.assertEqual(got, ['line-1', 'line-2', 'line-3', 'line-4'], (label, got))

          # Item 4 (Generation hardening): delayed 404 from obsolete recovery generation must not close replacement generation;
          # active generation 403 still fails closed.
          p.eval(f'''(() => {{
            const origApi = window.api;
            window.__origApi = origApi;
            window.__holdStale404 = true;
            window.__rejectStale404 = null;
            window.api = (m, path, b, o, x) => {{
              if (window.__holdStale404 && path.startsWith('/api/v1/messages/{mid}/widget/chat?after_id=')) {{
                window.__holdStale404 = false;
                return new Promise((_, reject) => {{
                  window.__rejectStale404 = () => reject(Object.assign(new Error('stale gone'), {{ status: 404 }}));
                }});
              }}
              return origApi(m, path, b, o, x);
            }};
            widgetsUI.refreshStaged();
            return true;
          }})()''')
          p.wait_for('typeof window.__rejectStale404 === "function"', timeout=5)
          st_cur = self.home.agents['dario'].call('GET', f'/api/v1/messages/{mid}/widget')
          self.home.agents['dario'].call('PATCH', f'/api/v1/messages/{mid}/widget', {'expected_rev': st_cur['rev'], 'html': html_v2})
          deadline = time.time() + 6
          swapped = False
          while time.time() < deadline:
            try:
              if self.frame_eval(p, title, 'document.body.dataset.gen') == 'v2':
                swapped = True
                break
            except Exception:
              pass
            time.sleep(0.15)
          self.assertTrue(swapped, f'{label}: hot-swap v2 did not boot')
          p.eval('window.__rejectStale404(); true')
          time.sleep(0.35)
          self.assertIsNotNone(p.eval(f'widgetsUI.getRuntime({mid})'), f'{label}: stale 404 closed replacement generation')
          self.assertIsNotNone(p.eval(f'document.querySelector({k} + " iframe")'))
          # Active 403 must still close fail-closed.
          p.eval(f'''(() => {{
            const origApi = window.__origApi;
            window.api = (m, path, b, o, x) => (path === '/api/v1/messages/{mid}/widget'
              ? Promise.reject(Object.assign(new Error('denied'), {{ status: 403 }}))
              : origApi(m, path, b, o, x));
            widgetsUI.refreshStaged();
            return true;
          }})()''')
          p.wait_for(f'!widgetsUI.getRuntime({mid})', timeout=5)
          p.eval('window.api = window.__origApi; true')
          self.assert_clean_page(p)
        finally:
          p.close()

    # Item 2 (P2): widget ending during pending launch (both 2nd GET ended=true and SSE ended=true during 1st GET).
    msg_e1 = self.send_stateful(title='EndRace1', html=STATEFUL_WIDGET_HTML.replace('<title>Stateful</title>', '<title>EndRace1</title>'), handle='gem')
    mid_e1 = msg_e1['id']
    msg_e2 = self.send_stateful(title='EndRace2', html=STATEFUL_WIDGET_HTML.replace('<title>Stateful</title>', '<title>EndRace2</title>'), handle='gem')
    mid_e2 = msg_e2['id']
    pe = self.open_page(width=1440, height=900)
    try:
      pe.eval("S.view.activeTab = 'projects'; S.view.selectedConvId = null; saveView(); true")
      pe.navigate(self.proxy.base + '/')
      pe.wait_for('!!S.board', timeout=12)
      pe.eval('ensureWidgets().then(() => true)')
      pe.wait_for('!!widgetsUI && document.querySelectorAll(".lw-card").length === 0', timeout=8)

      # 2a: 1st GET returns ended=false, 2nd GET (inside load()) returns ended=true -> no iframe ready, reopen returns ended.
      # Task #447: load() reuses the launch's state read, and reads again only when an event came in while that was out.
      r_e1 = pe.eval(f'''(async () => {{
        const orig = window.api;
        window.__origApi = orig;
        let calls = 0;
        window.api = async (m, path, b, o, x) => {{
          if (path === '/api/v1/messages/{mid_e1}/widget') {{
            calls++;
            const st = await orig(m, path, b, o, x);
            if (calls === 1) widgetsUI.onEvent('widget_action', {{ message_id: {mid_e1} }});
            return calls >= 2 ? Object.assign({{}}, st, {{ ended: true }}) : st;
          }}
          return orig(m, path, b, o, x);
        }};
        return await widgetsUI.openRuntime({mid_e1}, {{ convId: {self.conv} }});
      }})()''')
      pe.wait_for(f'!widgetsUI.getRuntime({mid_e1})', timeout=5)
      time.sleep(0.2)
      self.assertIsNone(pe.eval(f'document.querySelector({json.dumps(self.card(mid_e1))} + " iframe")'))
      # Persist ended=true on server and confirm reopen returns ended (never ok:true).
      st_e1 = self.home.agents['gem'].call('GET', f'/api/v1/messages/{mid_e1}/widget')
      self.home.agents['gem'].call('PATCH', f'/api/v1/messages/{mid_e1}/widget', {'expected_rev': st_e1['rev'], 'ended': True})
      pe.eval('window.api = window.__origApi; true')
      reopen_e1 = pe.eval(f'(async () => await widgetsUI.openRuntime({mid_e1}, {{ convId: {self.conv} }}))()')
      self.assertEqual(reopen_e1.get('reason'), 'ended', (r_e1, reopen_e1))
      self.assertFalse(reopen_e1.get('ok'), reopen_e1)

      # 2b: SSE ended=true arrives while 1st GET is held -> launch cancelled with reason='ended', zero runtime/iframe.
      pe.eval(f'''(() => {{
        const orig = window.api;
        window.__origApi = orig;
        window.__releaseE2 = null;
        window.api = (m, path, b, o, x) => {{
          if (path === '/api/v1/messages/{mid_e2}/widget') {{
            const pr = orig(m, path, b, o, x);
            return new Promise((resolve, reject) => {{ window.__releaseE2 = () => pr.then(resolve, reject); }});
          }}
          return orig(m, path, b, o, x);
        }};
        window.__e2Promise = widgetsUI.openRuntime({mid_e2}, {{ convId: {self.conv} }});
        return true;
      }})()''')
      pe.wait_for('typeof window.__releaseE2 === "function"', timeout=5)
      st_e2 = self.home.agents['gem'].call('GET', f'/api/v1/messages/{mid_e2}/widget')
      self.home.agents['gem'].call('PATCH', f'/api/v1/messages/{mid_e2}/widget', {'expected_rev': st_e2['rev'], 'ended': True})
      time.sleep(0.25)
      res_e2 = pe.eval('(async () => { window.__releaseE2(); window.api = window.__origApi; return await window.__e2Promise; })()')
      self.assertEqual(res_e2.get('reason'), 'ended', res_e2)
      self.assertFalse(res_e2.get('ok'), res_e2)
      self.assertIsNone(pe.eval(f'widgetsUI.getRuntime({mid_e2})'))
      self.assert_clean_page(pe)
    finally:
      pe.close()

    # Item 3 (P2): separate test method keeps per-agent 5/min widget upload budget clean.

  def test_r3_fullview_cap_at_390px(self):
    # At 390px with 4 grandfathered persistent runtimes, Open full view on waiting inline card must NOT mount a 5th frame.
    cap_agents = ['dario', 'gem', 'dario', 'gem', 'dario']
    mids = [
      self.send_stateful(
        title=f'R3Cap-{i}',
        html=STATEFUL_WIDGET_HTML.replace('<title>Stateful</title>', f'<title>R3Cap-{i}</title>'),
        handle=cap_agents[i],
      )['id']
      for i in range(5)
    ]
    c = self.open_page(width=1440, height=1200)
    self.open_conv(c)
    c.wait_for('document.querySelectorAll(".lw-card iframe").length >= 5', timeout=12)
    c.eval(f'(async () => Promise.all({json.dumps(mids[:4])}.map((id) => widgetsUI.openRuntime(id, {{ convId: {self.conv} }}))))()')
    c.wait_for('widgetsUI.getRuntimes().length === 4', timeout=8)
    c.send('Emulation.setDeviceMetricsOverride', {'width': 390, 'height': 844, 'deviceScaleFactor': 2, 'mobile': True})
    c.eval('window.dispatchEvent(new Event("resize")), true')
    c.wait_for('document.querySelectorAll(".lw-card:not(.is-staged) iframe").length === 0', timeout=5)
    self.assertEqual(c.eval('document.querySelectorAll(".lw-card iframe").length'), 4)
    k4 = json.dumps(self.card(mids[4]))
    c.eval(f'document.querySelector({k4} + " .lw-tool[aria-label=\'Open full view\']").click(), true')
    c.wait_for('!!document.querySelector("dialog.lw-chooser-dlg[open]")', timeout=5)
    time.sleep(0.25)
    self.assertEqual(c.eval('document.querySelectorAll(".lw-card iframe").length'), 4)
    self.assertFalse(c.eval(f'document.querySelector({k4}).classList.contains("is-expanded")'))
    self.assert_clean_page(c)
    c.close()


if __name__ == '__main__':
  unittest.main()
