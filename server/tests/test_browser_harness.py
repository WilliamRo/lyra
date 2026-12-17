"""Regression tests for the Chrome harness, including small browser-only interaction tests."""

import io
import logging
import os
from pathlib import Path
import ssl
import sys
import threading
import unittest
from unittest import mock

TESTS = Path(__file__).resolve().parent
for path in (TESTS, TESTS / 'js'):
  if str(path) not in sys.path:
    sys.path.insert(0, str(path))

from browser_fixtures import bind_for_chrome, quiet_tls_disconnects
from cdp import CDPError, Chrome
from e2e_helpers import hold
from qa_board import QAState
from test_js_modules import dump_dom


class BrowserHarnessTests(unittest.TestCase):
  def test_rejects_restricted_ports_and_keeps_the_successful_listener(self):
    ports = [6000, 6566, *range(6665, 6670), 6697, 10080, 43210]
    servers = [mock.Mock(server_address=('127.0.0.1', port)) for port in ports]
    factory = mock.Mock(side_effect=servers)
    self.assertIs(bind_for_chrome(factory), servers[-1])
    for server in servers[:-1]:
      server.server_close.assert_called_once_with()
    servers[-1].server_close.assert_not_called()
    with self.assertRaisesRegex(RuntimeError, 'Chromium-safe'):
      bind_for_chrome(mock.Mock(return_value=servers[0]))
    with self.assertRaisesRegex(OSError, 'bind failed'):
      bind_for_chrome(mock.Mock(side_effect=OSError('bind failed')))

  def test_only_disconnects_are_quiet_and_cleanup_restores_logging(self):
    case = unittest.TestCase()
    logger = logging.getLogger('lyra.web')
    with self.assertLogs(logger, 'ERROR') as logs:
      quiet_tls_disconnects(case)
      try:
        for error in (ssl.SSLEOFError, BrokenPipeError, ConnectionResetError, ConnectionAbortedError, ValueError):
          try:
            raise error()
          except error:
            logger.exception(error.__name__)
      finally:
        case.doCleanups()
      logger.error('restored', exc_info=(BrokenPipeError, BrokenPipeError(), None))
    self.assertEqual([r.msg for r in logs.records], ['ValueError', 'restored'])

  def test_chrome_launch_failure_and_nonzero_exit(self):
    with self.assertRaisesRegex(RuntimeError, 'cannot launch headless Chrome'):
      dump_dom([str(TESTS / 'no-such-browser')])
    with self.assertRaisesRegex(RuntimeError, r'exited with code 9:\s+startup failed'):
      dump_dom([sys.executable, '-c', 'import sys; print("startup failed", file=sys.stderr); sys.exit(9)'])

  def test_reference_error_during_reload_and_after_settling(self):
    c = Chrome.__new__(Chrome)
    c.events, c.session = [], 'tab'
    missing = CDPError('eval failed: ReferenceError: S is not defined')
    for readiness in ('loading', 'interactive', CDPError('Execution context was destroyed')):
      c.eval = mock.Mock(side_effect=[missing, readiness, 'ready'])
      self.assertEqual(c.wait_for('S.ready', interval=0), 'ready')
      self.assertEqual(c.eval.call_args_list[1], mock.call('document.readyState'))
    c.eval = mock.Mock(side_effect=[missing, 'complete'])
    with self.assertRaisesRegex(CDPError, 'ReferenceError'):
      c.wait_for('S.ready', interval=0)
    c.eval = mock.Mock(side_effect=CDPError('eval failed: TypeError: broken'))
    with self.assertRaisesRegex(CDPError, 'TypeError'):
      c.wait_for('S.ready')
    c.eval.assert_called_once()

  def test_gate_ignores_fixture_traffic_and_releases_a_buffered_response(self):
    class Handler:
      path = '/data'

      def _dispatch(self, method):
        self.wfile.write(b'answer')

    case = unittest.TestCase()
    server = mock.Mock(RequestHandlerClass=Handler)
    base = 'https://partner.example.org'
    gate = hold(case, {'base': base, 'httpd': server}, lambda m, p: m == 'GET' and p == '/data')
    gate.mode = 'after'
    handler = server.RequestHandlerClass()
    output = handler.wfile = io.BytesIO()
    handler.headers = {'Origin': base}
    handler._dispatch('GET')
    self.assertFalse(gate.seen.is_set())
    self.assertEqual(output.getvalue(), b'answer')
    handler.headers = {'Origin': 'https://home.example.org'}
    worker = threading.Thread(target=handler._dispatch, args=('GET',))
    worker.start()
    try:
      self.assertTrue(gate.seen.wait(2))
      self.assertEqual(output.getvalue(), b'answer')
    finally:
      case.doCleanups()
      worker.join(2)
    self.assertFalse(worker.is_alive())
    self.assertEqual(output.getvalue(), b'answeranswer')
    self.assertIs(server.RequestHandlerClass, Handler)

  def test_proxy_gate_targets_one_get_and_releases_on_cleanup(self):
    case, qa = unittest.TestCase(), QAState()
    gate = hold(case, qa, '/data')
    self.assertIsNone(qa.take(qa.hold, '/data', method='POST'))
    rule = qa.take(qa.hold, '/data', method='GET')
    self.assertIsNone(qa.take(qa.hold, '/data', method='GET'))
    self.assertIs(rule['seen'], gate.seen)
    self.assertFalse(rule['event'].is_set())
    case.doCleanups()
    self.assertTrue(rule['event'].is_set())


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class BrowserHelperSmokeTests(unittest.TestCase):
  def setUp(self):
    self.c = Chrome().open_page(900, 600)
    self.addCleanup(self.c.close)
    self.c.navigate('data:text/html,<!doctype html><title>Harness</title><body>pending')

  def test_wait_timeout_samples_state_only_on_failure(self):
    c = self.c
    sample = mock.Mock(return_value={'status': 'waiting'})
    c.wait_for('true', diagnose=sample)
    sample.assert_not_called()
    for diagnostic, text in [('document.body.textContent', 'pending'), (sample, 'waiting')]:
      with self.assertRaises(CDPError) as caught:
        c.wait_for('false', timeout=0.05, diagnose=diagnostic)
      self.assertIn('Observed:', str(caught.exception))
      self.assertIn(text, str(caught.exception))
      self.assertIn('Navigation:', str(caught.exception))
    sample.assert_called_once_with()
    with self.assertRaisesRegex(CDPError, 'timed out waiting for false'):
      c.wait_for('false', timeout=0.05, diagnose='noSuchDiagnostic')
    with self.assertRaisesRegex(CDPError, 'ReferenceError'):
      c.wait_for('noSuchVariable', timeout=1)

  def test_reference_error_while_a_new_document_is_loading(self):
    c = self.c
    c.eval("""document.open(); document.write('<title>Reloading</title>');
      setTimeout(() => { window.newBoard = {status:'ready'}; document.close(); }, 250);
      true""")
    self.assertEqual(c.wait_for('newBoard.status', interval=.02, timeout=3), 'ready')

  def test_scroll_settles_then_click_hits_sticky_child_without_scrolling(self):
    c = self.c
    c.eval("""document.body.innerHTML = '<div id="box" style="height:120px;overflow:auto">' +
      '<button id="sticky" style="position:sticky;top:0"><span>Jump</span></button>' +
      '<div style="height:1000px"></div></div>';
      window.hits = 0;
      sticky.onclick = e => { if (e.isTrusted) hits++; };
      Element.prototype.scrollIntoView = () => { throw Error('unexpected scroll'); };
      requestAnimationFrame(function move(){box.scrollTop += 15; if (box.scrollTop < 75) requestAnimationFrame(move)});
      true""")
    self.assertEqual(c.wait_scroll_settled('#box'), 75)
    c.click_in_place('#sticky')
    self.assertEqual(c.eval('[hits,box.scrollTop]'), [1, 75])
    c.eval("""const cover = document.createElement('div'); cover.id = 'cover';
      cover.style.cssText = 'position:fixed;inset:0'; document.body.append(cover)""")
    with self.assertRaisesRegex(CDPError, 'cover'):
      c.click_in_place('#sticky')
    self.assertEqual(c.eval('[hits,box.scrollTop]'), [1, 75])
    c.eval('box.scrollTop = 0')
    self.assertEqual(c.wait_scroll_settled('#box'), 0)

  def test_dialog_open_precedes_lazy_control_readiness(self):
    c = self.c
    c.eval("""document.body.innerHTML = '<dialog id="edit"><div id="panel" inert>' +
      '<button id="save" disabled aria-busy="true">Save</button></div></dialog>'; edit.showModal()""")
    self.assertTrue(c.eval('edit.open'))
    for attrs in ('save.disabled = true', 'panel.inert = true', "save.setAttribute('aria-busy', 'true')"):
      c.eval("save.disabled = false; panel.inert = false; save.removeAttribute('aria-busy'); " + attrs)
      with self.assertRaisesRegex(CDPError, 'timed out'):
        c.wait_dialog_ready('#edit', '#save', timeout=.15)
    c.eval("setTimeout(() => save.removeAttribute('aria-busy'), 50)")
    c.wait_dialog_ready('#edit', '#save')
    self.assertTrue(c.eval("edit.open && !save.disabled && !save.hasAttribute('aria-busy')"))
