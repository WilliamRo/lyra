"""Tests for pooled Chrome reuse and per-test BrowserContext isolation (Task #118)."""
from http.server import BaseHTTPRequestHandler
import os
from pathlib import Path
import sys
import threading
import time
import unittest
from unittest.mock import patch

JS = Path(__file__).resolve().parent / 'js'
sys.path.insert(0, str(JS))
import cdp  # noqa: E402
from browser_fixtures import BrowserHTTPServer, bind_for_chrome  # noqa: E402


class _FakeBrowser:
  def __init__(self):
    self.calls = []
    self.proc = None
    self.profile = '/tmp/fake-cdp'
    self._active_contexts = set()
    self._sessions = {}

  def is_alive(self):
    return True

  def mark_unhealthy(self):
    pass

  def register_session(self, sid, owner):
    self._sessions[sid] = owner

  def unregister_sessions(self, sids):
    for sid in sids:
      self._sessions.pop(sid, None)

  def send(self, method, params=None, session_id=None, timeout=30):
    self.calls.append((method, dict(params or {}), session_id, timeout))
    if method == 'Target.createBrowserContext':
      return {'browserContextId': 'ctx-fake-1'}
    return {}

  def close(self):
    pass


class PoolUnitTests(unittest.TestCase):
  """Cross-platform unit tests (no Chrome binary required)."""

  def test_reuse_and_max_contexts_config(self):
    with patch.dict(os.environ, {}, clear=False):
      os.environ.pop('LYRA_CHROME_REUSE', None)
      os.environ.pop('LYRA_CHROME_MAX_CONTEXTS', None)
      self.assertTrue(cdp._reuse_enabled(None))
      self.assertFalse(cdp._reuse_enabled(False))
      self.assertEqual(cdp._max_contexts(), cdp._DEFAULT_MAX_CONTEXTS)
    with patch.dict(os.environ, {'LYRA_CHROME_REUSE': '0', 'LYRA_CHROME_MAX_CONTEXTS': '12'}):
      self.assertFalse(cdp._reuse_enabled(None))
      self.assertTrue(cdp._reuse_enabled(True))
      self.assertEqual(cdp._max_contexts(), 12)
    with patch.dict(os.environ, {'LYRA_CHROME_MAX_CONTEXTS': 'not-a-number'}):
      self.assertEqual(cdp._max_contexts(), cdp._DEFAULT_MAX_CONTEXTS)
    with patch.dict(os.environ, {'LYRA_CHROME_MAX_CONTEXTS': '-5'}):
      self.assertEqual(cdp._max_contexts(), 0)

  def test_browser_commands_scope_to_browser_context_without_mutating_caller(self):
    fake = _FakeBrowser()
    chrome = object.__new__(cdp.Chrome)
    chrome._closed = False
    chrome._browser = fake
    chrome._pooled = True
    chrome.browser_context_id = 'ctx-42'
    chrome.session = 'sess-1'
    chrome._sessions = {'sess-1'}
    chrome._targets = []
    chrome.events = []

    raw_dl = {'behavior': 'allow', 'downloadPath': '/tmp/dl'}
    chrome.send('Browser.setDownloadBehavior', raw_dl)
    self.assertNotIn('browserContextId', raw_dl)
    self.assertEqual(fake.calls[-1][:3], (
      'Browser.setDownloadBehavior',
      {'behavior': 'allow', 'downloadPath': '/tmp/dl', 'browserContextId': 'ctx-42'},
      None,
    ))

    chrome.grant('http://127.0.0.1:9999', ['notifications'])
    self.assertEqual(fake.calls[-1][:3], (
      'Browser.grantPermissions',
      {'origin': 'http://127.0.0.1:9999', 'permissions': ['notifications'], 'browserContextId': 'ctx-42'},
      None,
    ))

    # Session-level commands keep the active sessionId and do not inject browserContextId.
    chrome.send('Runtime.evaluate', {'expression': '1+1'})
    self.assertEqual(fake.calls[-1][:3], ('Runtime.evaluate', {'expression': '1+1'}, 'sess-1'))

  @unittest.skipIf(os.name == 'nt', 'POSIX pipe transport only')
  def test_pipe_transport_wires_fds_3_and_4_without_shell(self):
    # Hold >=10 dummy fds open so cr/cw exceed fd 9; verifies fd 3/4 wiring without /bin/sh (dash).
    held = [os.open(os.devnull, os.O_RDONLY) for _ in range(12)]
    transport = None
    try:
      transport = cdp._PipeTransport([
        sys.executable, '-c',
        'import os; d = os.read(3, 64).split(b"\\0", 1)[0]; os.write(4, d.upper() + b"\\0")',
      ])
      self.assertGreater(transport.proc.pid, 0)
      transport.send(b'ping')
      reply = next(transport.messages())
      self.assertEqual(reply, b'PING')
      self.assertEqual(transport.proc.wait(timeout=5), 0)
      self.assertEqual(transport.proc.poll(), 0)
    finally:
      if transport is not None:
        if transport.proc.poll() is None:
          transport.proc.kill()
          transport.proc.wait(timeout=2)
        transport.close()
      for fd in held:
        os.close(fd)


class _BlankHandler(BaseHTTPRequestHandler):
  def do_GET(self):
    body = (b'<!doctype html><html><head><meta name="viewport" content="width=device-width,initial-scale=1">'
            b'<title>CDP Pool Test</title></head><body>ok</body></html>')
    self.send_response(200)
    self.send_header('Content-Type', 'text/html; charset=utf-8')
    self.send_header('Content-Length', str(len(body)))
    self.end_headers()
    self.wfile.write(body)

  def log_message(self, *_args):
    pass


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run browser tests')
class PoolBrowserTests(unittest.TestCase):
  """Real headless Chrome tests for context isolation, crash recovery, and recycling."""

  @classmethod
  def setUpClass(cls):
    if not cdp.find_chrome():
      raise RuntimeError(cdp.CHROME_REQUIRED)
    cls.httpd = bind_for_chrome(BrowserHTTPServer, ('127.0.0.1', 0), _BlankHandler)
    cls.base = f'http://127.0.0.1:{cls.httpd.server_address[1]}'
    cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
    cls.thread.start()

  @classmethod
  def tearDownClass(cls):
    cdp.close_shared_browsers()
    cls.httpd.shutdown()
    cls.httpd.server_close()

  def test_navigation_waits_for_the_new_document_when_the_previous_one_finishes(self):
    second_requested = threading.Event()
    first_loaded = threading.Event()
    state_checked = threading.Event()
    chrome = cdp.Chrome().open_page(640, 480)
    self.addCleanup(chrome.close)
    chrome.send('Page.setLifecycleEventsEnabled', {'enabled': True})

    class Handler(_BlankHandler):
      def do_GET(self):
        if self.path == '/first':
          body = b'<title>First</title><img src="/first-image">'
        elif self.path == '/first-image':
          second_requested.wait(5)
          body = b''
        elif self.path == '/second':
          second_requested.set()
          deadline = time.monotonic() + 5
          while time.monotonic() < deadline:
            if any(e.get('method') == 'Page.lifecycleEvent' and e.get('sessionId') == chrome.session
                   and e['params']['loaderId'] == first_loader and e['params']['name'] == 'load'
                   for e in chrome.events):
              first_loaded.set()
              break
            time.sleep(0.01)
          body = b'<title>Second</title><img src="/second-image">'
        elif self.path == '/second-image':
          # If navigate returns early, keep the image pending until the test reads readyState.
          state_checked.wait(2)
          body = b''
        else:
          body = b''
        self.send_response(200)
        self.send_header('Content-Type', 'text/html' if body else 'image/png')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    httpd = bind_for_chrome(BrowserHTTPServer, ('127.0.0.1', 0), Handler)
    self.addCleanup(httpd.server_close)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    self.addCleanup(httpd.shutdown)
    base = f'http://127.0.0.1:{httpd.server_port}'
    first_loader = chrome.send('Page.navigate', {'url': base + '/first'})['loaderId']
    try:
      chrome.navigate(base + '/second')
      self.assertTrue(first_loaded.is_set(), 'the old document must finish during the new navigation')
      self.assertEqual(chrome.eval('[document.title, document.readyState]'), ['Second', 'complete'])
    finally:
      state_checked.set()

  def test_reuses_one_chrome_with_strict_context_isolation_and_multitab_sharing(self):
    cdp.close_shared_browsers()
    c1 = cdp.Chrome().open_page(1280, 720, mobile=False, dpr=1)
    try:
      pid1 = c1.proc.pid
      ctx1 = c1.browser_context_id
      self.assertTrue(ctx1)
      c1.navigate(self.base + '/')
      default_dark = c1.eval("matchMedia('(prefers-color-scheme: dark)').matches")
      default_reduced = c1.eval("matchMedia('(prefers-reduced-motion: reduce)').matches")
      flipped_scheme = 'light' if default_dark else 'dark'
      flipped_motion = 'no-preference' if default_reduced else 'reduce'
      c1.send('Emulation.setEmulatedMedia', {'features': [
        {'name': 'prefers-color-scheme', 'value': flipped_scheme},
        {'name': 'prefers-reduced-motion', 'value': flipped_motion},
      ]})
      c1.grant(self.base, ['notifications'])
      c1.eval("""(() => {
        document.cookie = 'lyra_test=bleed1; path=/';
        localStorage.setItem('k1', 'v1');
        sessionStorage.setItem('s1', 'v1');
        console.error('c1-only-error');
        window.onbeforeunload = () => 'unsaved';
        return true;
      })()""")
      self.assertEqual(c1.eval("matchMedia('(prefers-color-scheme: dark)').matches"), not default_dark)
      self.assertEqual(c1.eval("matchMedia('(prefers-reduced-motion: reduce)').matches"), not default_reduced)
      self.assertEqual(c1.eval("Notification.permission"), 'granted')
      self.assertTrue(any('c1-only-error' in p for p in c1.console_problems()))
    finally:
      c1.close()

    # Second Chrome() reuses the exact same headless Chrome PID with a clean ephemeral BrowserContext.
    c2 = cdp.Chrome().open_page(390, 844, mobile=True, dpr=2)
    c3 = cdp.Chrome().open_page(1024, 768, mobile=False, dpr=1)
    try:
      self.assertEqual(c2.proc.pid, pid1)
      self.assertEqual(c3.proc.pid, pid1)
      self.assertNotEqual(c2.browser_context_id, ctx1)
      self.assertNotEqual(c3.browser_context_id, c2.browser_context_id)

      c2.navigate(self.base + '/')
      state = c2.eval("""({
        cookie: document.cookie,
        ls: localStorage.length,
        ss: sessionStorage.length,
        dark: matchMedia('(prefers-color-scheme: dark)').matches,
        reduced: matchMedia('(prefers-reduced-motion: reduce)').matches,
        notif: Notification.permission,
        w: innerWidth, h: innerHeight, dpr: devicePixelRatio,
      })""")
      self.assertEqual(state['cookie'], '')
      self.assertEqual(state['ls'], 0)
      self.assertEqual(state['ss'], 0)
      self.assertEqual(state['dark'], default_dark)
      self.assertEqual(state['reduced'], default_reduced)
      self.assertNotEqual(state['notif'], 'granted')
      self.assertEqual((state['w'], state['h'], state['dpr']), (390, 844, 2))
      self.assertEqual(c2.console_problems(), [])

      # Concurrent contexts stay isolated for storage and console events.
      c2.eval("localStorage.setItem('owner', 'yes')")
      c3.navigate(self.base + '/')
      self.assertIsNone(c3.eval("localStorage.getItem('owner')"))
      c3.eval("console.error('c3-only-error')")
      self.assertTrue(any('c3-only-error' in p for p in c3.console_problems()))
      self.assertEqual(c2.console_problems(), [])

      # A second tab opened on the SAME Chrome() shares its BrowserContext (multi-tab tests).
      tab1 = c2.session
      c2.open_page(390, 844, mobile=True, dpr=2)
      c2.navigate(self.base + '/')
      self.assertEqual(c2.eval("localStorage.getItem('owner')"), 'yes')
      c2.session = tab1
      self.assertEqual(c2.eval("localStorage.getItem('owner')"), 'yes')
    finally:
      c3.close()
      c2.close()

  def test_recovers_automatically_after_chrome_crash(self):
    cdp.close_shared_browsers()
    c1 = cdp.Chrome().open_page(800, 600)
    pid1 = c1.proc.pid
    proc1 = c1.proc
    c1.close()

    # Simulate an unexpected mid-run crash of the shared Chrome process.
    proc1.kill()
    proc1.wait(timeout=5)

    c2 = cdp.Chrome().open_page(800, 600)
    try:
      self.assertNotEqual(c2.proc.pid, pid1)
      self.assertEqual(c2.eval('2 + 2'), 4)
    finally:
      c2.close()

  def test_recycles_when_idle_after_max_contexts_and_cleans_up_on_close_all(self):
    cdp.close_shared_browsers()
    with patch.dict(os.environ, {'LYRA_CHROME_MAX_CONTEXTS': '2'}):
      c1 = cdp.Chrome().open_page(640, 480)
      pid1, proc1, profile1 = c1.proc.pid, c1.proc, c1.profile
      c1.close()

      c2 = cdp.Chrome().open_page(640, 480)
      self.assertEqual(c2.proc.pid, pid1)
      c2.close()

      c3 = cdp.Chrome().open_page(640, 480)
      pid2, proc2, profile2 = c3.proc.pid, c3.proc, c3.profile
      try:
        self.assertNotEqual(pid2, pid1)
        self.assertIsNotNone(proc1.poll())
        self.assertFalse(os.path.exists(profile1))
        self.assertEqual(c3.eval('3 * 7'), 21)
      finally:
        c3.close()

    cdp.close_shared_browsers()
    self.assertIsNotNone(proc2.poll())
    self.assertFalse(os.path.exists(profile2))

  def test_reuse_false_uses_dedicated_process(self):
    c = cdp.Chrome(reuse=False).open_page(640, 480)
    proc, profile = c.proc, c.profile
    try:
      self.assertIsNone(c.browser_context_id)
      self.assertEqual(c.eval('10 + 5'), 15)
    finally:
      c.close()
    self.assertIsNotNone(proc.poll())
    self.assertFalse(os.path.exists(profile))

  def test_desktop_fine_hover_and_mobile_coarse_touch_media_queries(self):
    query = ("({ hoverHover: matchMedia('(hover: hover)').matches,"
             " hoverNone: matchMedia('(hover: none)').matches,"
             " ptrFine: matchMedia('(pointer: fine)').matches,"
             " ptrCoarse: matchMedia('(pointer: coarse)').matches,"
             " maxTouch: navigator.maxTouchPoints })")
    desktop = cdp.Chrome().open_page(1440, 900, mobile=False)
    try:
      desktop.navigate(self.base + '/')
      self.assertEqual(desktop.eval(query), {
        'hoverHover': True, 'hoverNone': False, 'ptrFine': True, 'ptrCoarse': False, 'maxTouch': 0,
      })
      desktop.send('Emulation.setTouchEmulationEnabled', {'enabled': True, 'maxTouchPoints': 5})
      desktop.wait_for("matchMedia('(hover: none) and (pointer: coarse)').matches", timeout=5)
      desktop.send('Emulation.setTouchEmulationEnabled', {'enabled': False})
      desktop.navigate(self.base + '/')
      desktop.wait_for("matchMedia('(hover: hover) and (pointer: fine)').matches", timeout=5)
      self.assertEqual(desktop.eval(query), {
        'hoverHover': True, 'hoverNone': False, 'ptrFine': True, 'ptrCoarse': False, 'maxTouch': 0,
      })
    finally:
      desktop.close()

    mobile = cdp.Chrome().open_page(390, 844, mobile=True, dpr=2)
    try:
      mobile.navigate(self.base + '/')
      got = mobile.eval(query)
      self.assertFalse(got['hoverHover'])
      self.assertTrue(got['hoverNone'])
      self.assertFalse(got['ptrFine'])
      self.assertTrue(got['ptrCoarse'])
      self.assertGreater(got['maxTouch'], 0)
    finally:
      mobile.close()

    desktop2 = cdp.Chrome().open_page(1440, 900, mobile=False)
    try:
      desktop2.navigate(self.base + '/')
      self.assertEqual(desktop2.eval(query), {
        'hoverHover': True, 'hoverNone': False, 'ptrFine': True, 'ptrCoarse': False, 'maxTouch': 0,
      })
    finally:
      desktop2.close()

  def test_mobile_tap_dispatches_click(self):
    c = cdp.Chrome().open_page(390, 844, mobile=True, dpr=2)
    try:
      c.navigate(self.base + '/')
      pt = c.eval("""(() => {
        window.__tapEvents = [];
        const btn = document.createElement('button');
        btn.id = 'tap-probe';
        btn.textContent = 'Tap';
        btn.style.cssText = 'position:fixed;inset:20px;width:200px;height:60px;';
        btn.addEventListener('pointerdown', ev => window.__tapEvents.push('pointerdown:' + ev.pointerType));
        btn.addEventListener('click', () => window.__tapEvents.push('click'));
        document.body.append(btn);
        const r = btn.getBoundingClientRect();
        return { x: r.left + r.width / 2, y: r.top + r.height / 2 };
      })()""")
      c.tap(pt['x'], pt['y'])
      c.wait_for("window.__tapEvents.includes('click')", timeout=5)
      events = c.eval("window.__tapEvents.slice()")
      self.assertIn('pointerdown:touch', events)
      self.assertIn('click', events)

      # Also exercise the pipelined touchStart+touchEnd send_batch path on all platforms (Linux/Windows tap()).
      c.eval("window.__tapEvents = []; true")
      c._browser.send_batch([
        ('Input.dispatchTouchEvent', {'type': 'touchStart', 'touchPoints': [{'x': pt['x'], 'y': pt['y']}]}),
        ('Input.dispatchTouchEvent', {'type': 'touchEnd', 'touchPoints': []}),
      ], session_id=c.session)
      c.wait_for("window.__tapEvents.includes('click')", timeout=5)
      batch_events = c.eval("window.__tapEvents.slice()")
      self.assertIn('pointerdown:touch', batch_events)
      self.assertIn('click', batch_events)
    finally:
      c.close()


if __name__ == '__main__':
  unittest.main()
