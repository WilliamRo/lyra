"""Headless Chrome E2E tests for Task #369 Part A Stage 2 Senate Connectors UI & read-only configuration drawer."""
import json
import os
from pathlib import Path
import sys
import time
import unittest
import urllib.error
import urllib.request

TESTS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS_DIR))
sys.path.insert(0, str(TESTS_DIR / 'js'))

from cdp import CHROME_REQUIRED, Chrome, find_chrome  # noqa: E402
from qa_board import NO_PROXY, PASSWORD, Http, QAProxy, SeededBoard  # noqa: E402
import test_board_e2e as board_e2e  # noqa: E402
from test_task369_host_config import _sample_snapshot, _short_fp  # noqa: E402


def _http_status(base, path, *, cookie=None, token=None):
  req = urllib.request.Request(base + path, method='GET')
  req.add_header('Origin', base)
  if cookie:
    req.add_header('Cookie', cookie)
  if token:
    req.add_header('Authorization', 'Bearer ' + token)
  try:
    with NO_PROXY.open(req, timeout=15) as r:
      return r.status
  except urllib.error.HTTPError as exc:
    return exc.code


def _recompute_snapshot(snap, host_fp):
  body = {k: v for k, v in snap.items() if k not in ('fingerprint', 'host_fingerprint')}
  fp = _short_fp(body)
  out = dict(body)
  out['fingerprint'] = fp
  out['host_fingerprint'] = host_fp
  return out, fp, host_fp


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task369ConnectorsUIE2E(unittest.TestCase):
  board_click = board_e2e.WiredBoardTests.board_click
  board_key = staticmethod(board_e2e.WiredBoardTests.board_key)
  guest_browser = board_e2e.WiredBoardTests.guest_browser
  board_signin = board_e2e.WiredBoardTests.board_signin

  @classmethod
  def setUpClass(cls):
    if not find_chrome():
      raise RuntimeError(CHROME_REQUIRED)

  def setUp(self):
    self.board = SeededBoard()
    self.addCleanup(self.board.close)
    self.board.seed()
    self.proxy = QAProxy(self.board)
    self.addCleanup(self.proxy.close)
    self.seats = {}
    self._seed_connectors()

  def _join_seat(self, handle, display_name):
    inv = self.board.owner.call('POST', '/api/v1/admin/invites', {'display_name': display_name, 'handle': handle})
    cli = Http(self.board.base)
    joined = cli.call('POST', '/api/v1/join', {
      'invite_code': inv['code'],
      'client_key': f'qa369-{handle}-client-key-0123',
      'handle': handle,
      'host': 'lab-host',
      'provider': 'anthropic',
      'runtime': 'claude-stream-json',
      'connector': 'legatus',
      'address': f'anthropic://lab-host/{handle}',
      'modes': ['queue', 'jump'],
      'capabilities': {'images': True},
    })
    cli.token = joined['token']
    cli.pid = joined['principal']['id']
    cli.handle = handle
    self.seats[handle] = cli
    return cli

  def _checkin_seat(self, cli, *, release, caps=None, host_config=None, fp=None, hfp=None, billing_mode=None, api_account=None):
    payload = {
      'instance_id': f'qa369-{cli.handle}',
      'host': 'lab-host',
      'modes': ['queue', 'jump'],
      'connector': 'legatus',
      'runtime': 'claude-stream-json',
      'capabilities': {'images': True, **(caps or {})},
      'connector_release': release,
      'status': {'model': 'claude-opus-5-5', 'busy': False, 'attached': True},
      'host_metrics': {},
    }
    if host_config is not None:
      payload['host_config'] = host_config
    if fp is not None:
      payload['host_config_fingerprint'] = fp
    if hfp is not None:
      payload['host_config_host_fingerprint'] = hfp
    if billing_mode is not None:
      payload['billing_mode'] = billing_mode
    if api_account is not None:
      payload['api_account'] = api_account
    return cli.call('POST', '/api/v1/checkin', payload)

  def _seed_connectors(self):
    manifest = self.board.owner.call('GET', '/api/v1/admin/connectors')['manifest']
    self.current_release = {'tag': manifest['target_tag'], 'legatus_tree': manifest['legatus_tree'], 'protocol': manifest['min_protocol']}
    self.older_release = {'tag': 'live-20261204-91-3', 'legatus_tree': '1dc128f6727f2f5226c872307be5da8fcc1ab5b3', 'protocol': manifest['min_protocol']}
    self.current_caps = {cap: True for cap in manifest['recommended_capabilities']}

    cur = self._join_seat('cfg-cur', 'Current Seat')
    stale = self._join_seat('cfg-stale', 'Stale Seat')
    off = self._join_seat('cfg-off', 'Offline Seat')
    unrep = self._join_seat('cfg-unrep', 'Unreported Seat')
    inv = self._join_seat('cfg-inv', 'Invalid Seat')

    snap_cur, fp_cur, hfp_cur = _sample_snapshot(
      changed_since_load=False,
      permission_policy='full_access',
      teammate_policy='full_access',
      guest_policy='read_only',
      guest_policy_source='host',
      allow_bypass=True,
      max_turn_seconds=691200,
      host_fingerprint='aaaa1111',
    )
    self._checkin_seat(cur, release=self.current_release, caps=self.current_caps, host_config=snap_cur, fp=fp_cur, hfp=hfp_cur)

    snap_stale, _, _ = _sample_snapshot(
      changed_since_load=True,
      permission_policy='workspace_write',
      teammate_policy='read_only',
      guest_policy='deny_all',
      guest_policy_source='default',
      allow_bypass=False,
      full_access_senders=[],
      max_turn_seconds=1800,
      host_fingerprint='bbbb2222',
    )
    snap_stale['guest_isolation']['guest_quarantined'] = True
    snap_stale, fp_stale, hfp_stale = _recompute_snapshot(snap_stale, 'bbbb2222')
    self._checkin_seat(stale, release=self.older_release, caps=self.current_caps, host_config=snap_stale, fp=fp_stale, hfp=hfp_stale)

    snap_off, fp_off, hfp_off = _sample_snapshot(
      changed_since_load=False,
      model='claude-sonnet-4-6',
      effort='High',
      host_fingerprint='aaaa1111',
    )
    self._checkin_seat(off, release=self.current_release, caps=self.current_caps, host_config=snap_off, fp=fp_off, hfp=hfp_off)
    with self.board.app.db.tx() as c:
      c.execute('UPDATE presence SET online=0 WHERE principal_id=?', (off.pid,))

    self._checkin_seat(unrep, release=self.current_release, caps=self.current_caps)
    self._checkin_seat(inv, release=self.current_release, caps=self.current_caps, host_config={'bad': True})

  def _open_senate(self, width, height, theme='light'):
    c = Chrome().open_page(width, height, mobile=width < 960)
    self.addCleanup(c.close)
    c.send('Emulation.setEmulatedMedia', {'features': [{'name': 'prefers-color-scheme', 'value': theme}]})
    c.navigate(self.proxy.base + '/')
    c.wait_for("document.querySelectorAll('#roster .agent').length >= 5", timeout=15)
    self.board_click(c, '.tab[data-tab="senate"]')
    c.wait_for("!!document.querySelector('#connectors .conn-host[data-host=\"lab-host\"]')"
               " && !!document.querySelector('#senate-control .conn-cfg-btn')", timeout=12)
    return c

  @staticmethod
  def _press_enter(chrome):
    chrome.send('Input.dispatchKeyEvent', {
      'type': 'keyDown', 'key': 'Enter', 'code': 'Enter',
      'windowsVirtualKeyCode': 13, 'text': '\r', 'unmodifiedText': '\r',
    })
    chrome.send('Input.dispatchKeyEvent', {
      'type': 'keyUp', 'key': 'Enter', 'code': 'Enter', 'windowsVirtualKeyCode': 13,
    })

  def _filter_lab_host(self, c):
    self.board_click(c, '#connectors .conn-host[data-host="lab-host"] .conn-view-btn')
    c.wait_for("document.querySelectorAll('#senate-control .control-row').length === 5"
               " && !!document.querySelector('#senate-control .conn-cfg-btn')", timeout=8)

  def _open_drawer(self, c, handle):
    pid = self.seats[handle].pid
    btn = f'#senate-control .conn-cfg-btn[data-session-id="{pid}"]'
    if not c.eval(f"!!document.querySelector({json.dumps(btn)})"):
      self._filter_lab_host(c)
    self.board_click(c, btn)
    c.wait_for("document.getElementById('connector-config-dialog')?.open && !!document.querySelector('#connector-config-dialog .cfg-sec')", timeout=8)
    return pid, btn

  def test_connectors_states_drawer_copy_resize_and_live_refresh(self):
    for theme in ('light', 'dark'):
      with self.subTest(theme=theme):
        c = self._open_senate(1440, 900, theme)
        conn_got = c.eval("""(() => {
          const host = document.querySelector('#connectors .conn-host[data-host="lab-host"]');
          const head = host.querySelector('.conn-row');
          return {
            hasRefresh: !!document.querySelector('#connectors .conn-refresh'),
            releasePill: head.querySelector('.pill')?.textContent || '',
            mismatch: host.querySelector('.conn-mismatch')?.textContent || '',
            tag: head.querySelector('.conn-tag')?.textContent || '',
            hasCmd: !!document.querySelector('#connectors .conn-cmd code'),
            sessRowsInConn: host.querySelectorAll('.conn-sess-row').length,
          };
        })()""")
        self.assertTrue(conn_got['hasRefresh'])
        self.assertEqual(conn_got['releasePill'], 'Update available')
        self.assertEqual(conn_got['mismatch'], 'Host config mismatch')
        self.assertIn('Mixed', conn_got['tag'])
        self.assertTrue(conn_got['hasCmd'])
        self.assertEqual(conn_got['sessRowsInConn'], 0)

        self._filter_lab_host(c)
        rows = c.eval("""[...document.querySelectorAll('#senate-control .control-row')].map((r) => {
          const btn = r.querySelector('.conn-cfg-btn');
          return {
            id: Number(r.dataset.agentId),
            state: btn?.dataset.configState || '',
            tip: btn?.dataset.tip || '',
            handle: r.querySelector('.control-sub .muted')?.textContent || '',
            text: r.textContent,
          };
        })""")
        by_handle = {r['handle']: r for r in rows}
        self.assertEqual(by_handle['@cfg-cur']['state'], 'current')
        self.assertIn('Current', by_handle['@cfg-cur']['text'])
        self.assertEqual(by_handle['@cfg-stale']['state'], 'stale')
        self.assertIn('Stale', by_handle['@cfg-stale']['text'])
        self.assertIn('Guest quarantined', by_handle['@cfg-stale']['text'])
        self.assertEqual(by_handle['@cfg-off']['state'], 'offline')
        self.assertIn('Offline \u00b7 last known', by_handle['@cfg-off']['text'])
        self.assertEqual(by_handle['@cfg-unrep']['state'], 'unreported')
        self.assertIn('Not reported', by_handle['@cfg-unrep']['text'])
        self.assertEqual(by_handle['@cfg-inv']['state'], 'invalid')
        self.assertIn('Invalid', by_handle['@cfg-inv']['text'])
        self.assertIn('bad_schema', by_handle['@cfg-inv']['tip'])

    # Interactive drawer flow on desktop light theme (mutates cfg-cur state during live refresh checks).
    c = self._open_senate(1440, 900, 'light')
    cur_pid, cur_btn = self._open_drawer(c, 'cfg-cur')
    # Fix 6: desktop fresh open lands focus on Close (not .cfg-resize-handle).
    self.assertTrue(c.eval("document.activeElement === document.querySelector('#connector-config-dialog .cfg-close')"))
    info = c.eval(f"""(() => {{
      const d = document.getElementById('connector-config-dialog');
      const b = document.querySelector({json.dumps(cur_btn)});
      const labels = [...d.querySelectorAll('button')].map((x) => x.textContent.trim());
      return {{
        expanded: b.getAttribute('aria-expanded'),
        controls: b.getAttribute('aria-controls'),
        notice: d.querySelector('#cfg-readonly-notice')?.textContent.trim(),
        forms: d.querySelectorAll('form, input, select, textarea').length,
        writeBtns: labels.filter((t) => /^(save|apply|approve|override|reset)/i.test(t)),
        text: d.textContent,
        liveRole: d.querySelector('#cfg-live-status')?.getAttribute('aria-live'),
      }};
    }})()""")
    self.assertEqual(info['expanded'], 'true')
    self.assertEqual(info['controls'], 'connector-config-dialog')
    self.assertEqual(info['notice'], 'Reported by the connector (read-only). Edit host.json on the host and restart Legatus to change settings.')
    self.assertEqual(info['forms'], 0)
    self.assertEqual(info['writeBtns'], [])
    self.assertEqual(info['liveRole'], 'polite')
    for expected in ('Owner', 'Agent', 'System', 'Guest', 'full_access', 'read_only', 'Source: host', 'Source: session',
                     'Source: provider', '691200 s (8d)', 'Protected dirs count', 'Allowed read roots count', 'Host-level only'):
      self.assertIn(expected, info['text'])

    # Hierarchy-accurate Copy snippets + aria-live announcement.
    c.eval("""(() => {
      window.__copied = [];
      Object.defineProperty(navigator, 'clipboard', {
        configurable: true,
        value: { writeText: (t) => { window.__copied.push(t); return Promise.resolve(); } },
      });
    })()""")
    cases = [
      ('guest_policy', 'host', {'guest_policy': 'read_only'}, 'Copied host-level JSON snippet for guest_policy'),
      ('teammate_policy', 'session', {'sessions': [{'handle': 'cfg-cur', 'teammate_policy': 'full_access'}]},
       'Copied session override JSON snippet for teammate_policy'),
      ('permission_policy', 'host', {'permission_policy': 'full_access'}, 'Copied host-level JSON snippet for permission_policy'),
      ('allow_bypass', 'session', {'sessions': [{'handle': 'cfg-cur', 'allow_bypass': True}]},
       'Copied session override JSON snippet for allow_bypass'),
    ]
    for key, scope, expected_obj, announcement in cases:
      c.eval("window.__copied = []")
      self.board_click(c, f'#connector-config-dialog .cfg-copy-btn[data-copy-key="{key}"]')
      c.wait_for("window.__copied.length === 1", timeout=4)
      copied_raw = c.eval("window.__copied[0]")
      copied_scope = c.eval(f"document.querySelector('#connector-config-dialog .cfg-copy-btn[data-copy-key=\"{key}\"]').dataset.copyScope")
      self.assertEqual(copied_scope, scope)
      self.assertEqual(json.loads(copied_raw), expected_obj)
      if key == 'guest_policy':
        self.assertNotIn('sessions', copied_raw)
        # Fix 1: top-layer toast inside dialog visible via elementFromPoint + Copy button feedback.
        c.wait_for("!!document.querySelector('#connector-config-dialog .cfg-toasts .toast')", timeout=4)
        top_hit = c.eval("""(() => {
          const t = document.querySelector('#connector-config-dialog .cfg-toasts .toast');
          const r = t.getBoundingClientRect();
          const hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
          return t.contains(hit);
        })()""")
        self.assertTrue(top_hit)
        self.assertEqual(c.eval(f"document.querySelector('#connector-config-dialog .cfg-copy-btn[data-copy-key=\"{key}\"]').textContent"), 'Copied')
      c.wait_for(f"document.getElementById('cfg-live-status')?.textContent === {json.dumps(announcement)}", timeout=4)

    # Fix 1: failed copy shows top-layer error toast + 'Failed' button text.
    c.eval("""(() => {
      window.__origExec = document.execCommand;
      document.execCommand = () => false;
      Object.defineProperty(navigator, 'clipboard', {
        configurable: true,
        value: { writeText: () => Promise.reject(new Error('denied')) },
      });
    })()""")
    self.board_click(c, '#connector-config-dialog .cfg-copy-btn[data-copy-key="teammate_policy"]')
    c.wait_for("!!document.querySelector('#connector-config-dialog .cfg-toasts .toast.is-bad')", timeout=4)
    err_hit = c.eval("""(() => {
      const t = document.querySelector('#connector-config-dialog .cfg-toasts .toast.is-bad');
      const r = t.getBoundingClientRect();
      const hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
      return t.contains(hit);
    })()""")
    self.assertTrue(err_hit)
    self.assertEqual(c.eval("document.querySelector('#connector-config-dialog .cfg-copy-btn[data-copy-key=\"teammate_policy\"]').textContent"), 'Failed')
    c.eval("""(() => {
      if (window.__origExec) document.execCommand = window.__origExec;
      window.__copied = [];
      Object.defineProperty(navigator, 'clipboard', {
        configurable: true,
        value: { writeText: (t) => { window.__copied.push(t); return Promise.resolve(); } },
      });
    })()""")

    # Desktop keyboard & pointer resize within [360, min(780, 92vw)].
    c.eval("document.querySelector('#connector-config-dialog .cfg-resize-handle').focus()")
    self.board_key(c, 'Home', 36)
    self.assertEqual(c.eval("Math.round(document.getElementById('connector-config-dialog').getBoundingClientRect().width)"), 360)
    self.board_key(c, 'ArrowLeft', 37)
    self.assertEqual(c.eval("Math.round(document.getElementById('connector-config-dialog').getBoundingClientRect().width)"), 384)
    self.board_key(c, 'ArrowRight', 39)
    self.assertEqual(c.eval("Math.round(document.getElementById('connector-config-dialog').getBoundingClientRect().width)"), 360)
    self.board_key(c, 'End', 35)
    self.assertEqual(c.eval("Math.round(document.getElementById('connector-config-dialog').getBoundingClientRect().width)"), 780)
    # Pointer drag narrows drawer and keeps it open on release.
    pt = c.eval("(() => { const r = document.querySelector('#connector-config-dialog .cfg-resize-handle').getBoundingClientRect(); return [r.left + r.width / 2, r.top + 80]; })()")
    c.send('Input.dispatchMouseEvent', {'type': 'mousePressed', 'x': pt[0], 'y': pt[1], 'button': 'left', 'clickCount': 1})
    c.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': pt[0] + 160, 'y': pt[1], 'button': 'left', 'buttons': 1})
    c.send('Input.dispatchMouseEvent', {'type': 'mouseReleased', 'x': pt[0] + 160, 'y': pt[1], 'button': 'left', 'clickCount': 1})
    c.wait_for("Math.round(document.getElementById('connector-config-dialog').getBoundingClientRect().width) < 700", timeout=4)
    self.assertTrue(c.eval("document.getElementById('connector-config-dialog').open"))

    # Live Refresh keeps drawer open, retains focus, and updates content.
    updated_snap, updated_fp, updated_hfp = _sample_snapshot(
      changed_since_load=True,
      permission_policy='full_access',
      teammate_policy='full_access',
      guest_policy='read_only',
      guest_policy_source='host',
      allow_bypass=True,
      max_turn_seconds=720000,
      host_fingerprint='aaaa1111',
    )
    self._checkin_seat(self.seats['cfg-cur'], release=self.current_release, caps=self.current_caps,
                       host_config=updated_snap, fp=updated_fp, hfp=updated_hfp)
    self.board_click(c, '#connector-config-dialog .cfg-refresh')
    c.wait_for("document.getElementById('connector-config-dialog').textContent.includes('720000 s')", timeout=8)
    self.assertTrue(c.eval("document.getElementById('connector-config-dialog').open"))
    self.assertTrue(c.eval("document.getElementById('connector-config-dialog').contains(document.activeElement)"))
    self.assertIn('Restart needed', c.eval("document.getElementById('connector-config-dialog').textContent"))

    # Escape closes and returns focus to triggering Configuration button.
    self.board_key(c, 'Escape', 27)
    c.wait_for(f"!document.getElementById('connector-config-dialog').open && document.querySelector({json.dumps(cur_btn)}).getAttribute('aria-expanded') === 'false'", timeout=4)
    self.assertEqual(c.eval("document.activeElement?.dataset.sessionId"), str(cur_pid))

    # Close button and backdrop click both close and restore focus.
    self._open_drawer(c, 'cfg-cur')
    self.board_click(c, '#connector-config-dialog .cfg-close')
    c.wait_for("!document.getElementById('connector-config-dialog').open", timeout=4)
    self.assertEqual(c.eval("document.activeElement?.dataset.sessionId"), str(cur_pid))

    self._open_drawer(c, 'cfg-cur')
    c.send('Input.dispatchMouseEvent', {'type': 'mousePressed', 'x': 20, 'y': 200, 'button': 'left', 'clickCount': 1})
    c.send('Input.dispatchMouseEvent', {'type': 'mouseReleased', 'x': 20, 'y': 200, 'button': 'left', 'clickCount': 1})
    c.wait_for("!document.getElementById('connector-config-dialog').open", timeout=4)
    self.assertEqual(c.eval("document.activeElement?.dataset.sessionId"), str(cur_pid))

    # Check stale+quarantined (plus empty full_access_senders: []), offline, unreported, and invalid drawer states.
    stale_pid, _ = self._open_drawer(c, 'cfg-stale')
    stale_text = c.eval("document.getElementById('connector-config-dialog').textContent")
    self.assertIn('Guest lane quarantined', stale_text)
    self.assertIn('Restart needed', stale_text)
    self.assertEqual(c.eval("document.querySelector('#connector-config-dialog [data-policy-key=\"full_access_senders\"] .cfg-policy-val').textContent"), 'None')
    c.eval("window.__copied = []")
    self.board_click(c, '#connector-config-dialog .cfg-copy-btn[data-copy-key="full_access_senders"]')
    c.wait_for("window.__copied.length === 1", timeout=4)
    self.assertEqual(json.loads(c.eval("window.__copied[0]")), {'full_access_senders': []})
    self.board_key(c, 'Escape', 27)
    c.wait_for("!document.getElementById('connector-config-dialog').open", timeout=4)

    # Fix 3: rapid backdrop close + immediate reopen before async close event dispatch.
    self._open_drawer(c, 'cfg-cur')
    c.eval(f"""(() => {{
      const d = document.getElementById('connector-config-dialog');
      d.dispatchEvent(new MouseEvent('click', {{ bubbles: true, cancelable: true, clientX: 20, clientY: 200 }}));
      document.querySelector('#senate-control .conn-cfg-btn[data-session-id="{stale_pid}"]').click();
    }})()""")
    time.sleep(0.08)
    rapid = c.eval(f"""(() => ({{
      open: document.getElementById('connector-config-dialog').open,
      title: document.getElementById('cfg-drawer-title').textContent,
      staleExp: document.querySelector('#senate-control .conn-cfg-btn[data-session-id="{stale_pid}"]').getAttribute('aria-expanded'),
      curExp: document.querySelector('#senate-control .conn-cfg-btn[data-session-id="{cur_pid}"]').getAttribute('aria-expanded'),
    }}))()""")
    self.assertEqual(rapid, {'open': True, 'title': 'Stale Seat', 'staleExp': 'true', 'curExp': 'false'})
    self.board_click(c, '#connector-config-dialog .cfg-refresh')
    c.wait_for("document.querySelector('#connector-config-dialog .cfg-refresh').getAttribute('aria-disabled') === 'false'", timeout=8)
    self.assertEqual(c.eval("document.querySelector('#connector-config-dialog .cfg-refresh').textContent"), 'Refresh')
    self.board_key(c, 'Escape', 27)
    c.wait_for("!document.getElementById('connector-config-dialog').open", timeout=4)

    # Fix 5: delayed clipboard completion after retarget produces no bleed.
    self._open_drawer(c, 'cfg-cur')
    c.eval("""(() => {
      window.__resolveClip = null;
      Object.defineProperty(navigator, 'clipboard', {
        configurable: true,
        value: { writeText: () => new Promise((res) => { window.__resolveClip = res; }) },
      });
    })()""")
    self.board_click(c, '#connector-config-dialog .cfg-copy-btn[data-copy-key="guest_policy"]')
    c.wait_for("typeof window.__resolveClip === 'function'", timeout=4)
    c.eval(f"document.querySelector('#senate-control .conn-cfg-btn[data-session-id=\"{stale_pid}\"]').click()")
    c.eval("window.__resolveClip(true)")
    time.sleep(0.08)
    bleed = c.eval("""(() => ({
      live: document.getElementById('cfg-live-status').textContent,
      toasts: document.querySelector('#connector-config-dialog .cfg-toasts').children.length,
      btn: document.querySelector('#connector-config-dialog .cfg-copy-btn[data-copy-key="guest_policy"]').textContent,
    }))()""")
    self.assertEqual(bleed, {'live': '', 'toasts': 0, 'btn': 'Copy'})
    self.board_key(c, 'Escape', 27)
    c.wait_for("!document.getElementById('connector-config-dialog').open", timeout=4)

    self._open_drawer(c, 'cfg-off')
    self.assertIn('Offline (last known)', c.eval("document.getElementById('connector-config-dialog').textContent"))
    self.board_key(c, 'Escape', 27)
    c.wait_for("!document.getElementById('connector-config-dialog').open", timeout=4)

    self._open_drawer(c, 'cfg-unrep')
    self.assertIn('No host.json snapshot has been reported', c.eval("document.getElementById('connector-config-dialog').textContent"))
    self.board_key(c, 'Escape', 27)
    c.wait_for("!document.getElementById('connector-config-dialog').open", timeout=4)

    self._open_drawer(c, 'cfg-inv')
    inv_text = c.eval("document.getElementById('connector-config-dialog').textContent")
    self.assertIn('Invalid configuration snapshot (bad_schema)', inv_text)
    self.board_key(c, 'Escape', 27)
    c.wait_for("!document.getElementById('connector-config-dialog').open", timeout=4)

    # Fix 4: keyboard Refresh stays focusable while busy and restores focus after rebuild.
    hold = self.proxy.qa.hold_next('/api/v1/admin/connectors')
    c.eval("document.querySelector('#connectors .conn-refresh').focus()")
    self._press_enter(c)
    c.wait_for("document.querySelector('#connectors .conn-refresh').getAttribute('aria-disabled') === 'true'", timeout=4)
    busy_state = c.eval("""(() => {
      const b = document.querySelector('#connectors .conn-refresh');
      return { disabled: b.disabled, text: b.textContent, focused: document.activeElement === b };
    })()""")
    self.assertEqual(busy_state, {'disabled': False, 'text': 'Refreshing\u2026', 'focused': True})
    hold.set()
    c.wait_for("document.querySelector('#connectors .conn-refresh').getAttribute('aria-disabled') === 'false'", timeout=8)
    self.assertTrue(c.eval("document.activeElement === document.querySelector('#connectors .conn-refresh')"))

    # Fix 4: Escape during held read returns focus to cfg-cur button and keeps it after rebuild.
    self._open_drawer(c, 'cfg-cur')
    hold2 = self.proxy.qa.hold_next('/api/v1/admin/connectors')
    self.board_click(c, '#connector-config-dialog .cfg-refresh')
    c.wait_for("document.querySelector('#connector-config-dialog .cfg-refresh').getAttribute('aria-disabled') === 'true'", timeout=4)
    self.board_key(c, 'Escape', 27)
    c.wait_for("!document.getElementById('connector-config-dialog').open", timeout=4)
    self.assertEqual(c.eval("document.activeElement?.dataset.sessionId"), str(cur_pid))
    hold2.set()
    c.wait_for("document.querySelector('#connectors .conn-refresh').getAttribute('aria-disabled') === 'false'", timeout=8)
    self.assertEqual(c.eval("document.activeElement?.dataset.sessionId"), str(cur_pid))

    # Fix 4 + Catch 3: 503 during refresh hides config pills and falls back cleanly inside Agent control on drawer close.
    Http(self.proxy.base).call('GET', '/__qa/fail?path=/api/v1/admin/connectors&status=503&count=1')
    self._open_drawer(c, 'cfg-cur')
    self.board_click(c, '#connector-config-dialog .cfg-refresh')
    c.wait_for("document.getElementById('connector-config-dialog').textContent.includes('Could not refresh')", timeout=8)
    self.board_key(c, 'Escape', 27)
    c.wait_for("!document.getElementById('connector-config-dialog').open", timeout=4)
    self.assertTrue(c.eval("document.activeElement === document.getElementById('ac-search')"))
    # Keyboard refresh onto another 503 keeps focus on Refresh.
    c.eval("document.querySelector('#connectors .conn-refresh').focus()")
    fail_ev = self.proxy.qa.fail_held('/api/v1/admin/connectors', status=503)
    self._press_enter(c)
    c.wait_for("document.querySelector('#connectors .conn-refresh').getAttribute('aria-disabled') === 'true'", timeout=4)
    fail_ev.set()
    c.wait_for("document.querySelector('#connectors .conn-refresh').getAttribute('aria-disabled') === 'false'", timeout=8)
    self.assertTrue(c.eval("document.activeElement === document.querySelector('#connectors .conn-refresh')"))
    # Recover healthy list before disappearing-session check.
    hold_rec = self.proxy.qa.hold_next('/api/v1/admin/connectors')
    self._press_enter(c)
    c.wait_for("document.querySelector('#connectors .conn-refresh').getAttribute('aria-disabled') === 'true'", timeout=4)
    hold_rec.set()
    c.wait_for("!!document.querySelector('#connectors .conn-host[data-host=\"lab-host\"]')"
               " && !!document.querySelector('#senate-control .conn-cfg-btn')", timeout=8)

    # Disappearing session during live refresh shows unavailable notice without closing or losing focus,
    # and closing falls back cleanly inside #senate-control.
    self._open_drawer(c, 'cfg-cur')
    with self.board.app.db.tx() as tx:
      tx.execute('DELETE FROM presence WHERE principal_id=?', (cur_pid,))
    self.board_click(c, '#connector-config-dialog .cfg-refresh')
    c.wait_for("document.getElementById('connector-config-dialog').textContent.includes('no longer listed')", timeout=8)
    self.assertTrue(c.eval("document.getElementById('connector-config-dialog').open"))
    self.assertTrue(c.eval("document.getElementById('connector-config-dialog').contains(document.activeElement)"))
    self.board_key(c, 'Escape', 27)
    c.wait_for("!document.getElementById('connector-config-dialog').open", timeout=4)
    self.assertTrue(c.eval("!!document.activeElement?.closest('#senate-control')"))

    # Fix 5: delayed clipboard completion after sign-out reset produces no live-region or toast bleed.
    self._open_drawer(c, 'cfg-stale')
    c.eval("""(() => {
      window.__resolveClip = null;
      Object.defineProperty(navigator, 'clipboard', {
        configurable: true,
        value: { writeText: () => new Promise((res) => { window.__resolveClip = res; }) },
      });
    })()""")
    self.board_click(c, '#connector-config-dialog .cfg-copy-btn[data-copy-key="guest_policy"]')
    c.wait_for("typeof window.__resolveClip === 'function'", timeout=4)
    c.eval("LyraSpend.reset(); window.__resolveClip(true)")
    time.sleep(0.08)
    after_reset = c.eval("""(() => ({
      live: document.getElementById('cfg-live-status').textContent,
      toasts: document.querySelector('#connector-config-dialog .cfg-toasts').children.length,
    }))()""")
    self.assertEqual(after_reset, {'live': '', 'toasts': 0})

  def test_spend_sheet_overlap_does_not_strand_connectors_refresh(self):
    cur = self.seats['cfg-cur']
    api_account = {'provider': 'anthropic', 'key': 'a' * 32}
    snap_init, fp_init, hfp_init = _sample_snapshot(
      changed_since_load=False,
      permission_policy='full_access',
      teammate_policy='full_access',
      guest_policy='read_only',
      guest_policy_source='host',
      allow_bypass=True,
      max_turn_seconds=691200,
      host_fingerprint='aaaa1111',
    )
    self._checkin_seat(
      cur, release=self.current_release, caps=self.current_caps,
      host_config=snap_init, fp=fp_init, hfp=hfp_init,
      billing_mode='api', api_account=api_account,
    )

    c = self._open_senate(1440, 900, 'light')
    c.wait_for(
      "document.querySelector('#connectors .conn-refresh')?.getAttribute('aria-disabled') === 'false'"
      " && !!document.querySelector('#api-spend .spend-row button')",
      timeout=12,
    )
    cur_pid, _ = self._open_drawer(c, 'cfg-cur')

    snap_next, fp_next, hfp_next = _sample_snapshot(
      changed_since_load=True,
      permission_policy='full_access',
      teammate_policy='full_access',
      guest_policy='read_only',
      guest_policy_source='host',
      allow_bypass=True,
      max_turn_seconds=750000,
      host_fingerprint='aaaa1111',
    )
    self._checkin_seat(
      cur, release=self.current_release, caps=self.current_caps,
      host_config=snap_next, fp=fp_next, hfp=hfp_next,
      billing_mode='api', api_account=api_account,
    )

    def conn_count():
      return sum(1 for e in self.proxy.qa.log if e['path'] == '/api/v1/admin/connectors')

    def wait_conn_count(target):
      deadline = time.monotonic() + 6
      while conn_count() < target:
        self.assertLess(time.monotonic(), deadline, f'expected >= {target} connectors GETs, got {conn_count()}')
        time.sleep(0.05)

    before_count = conn_count()
    hold = self.proxy.qa.hold_next('/api/v1/admin/connectors')
    self.addCleanup(hold.set)
    self.board_click(c, '#connector-config-dialog .cfg-refresh')
    c.wait_for(
      "document.querySelector('#connector-config-dialog .cfg-refresh')?.getAttribute('aria-disabled') === 'true'"
      " && document.querySelector('#connector-config-dialog .cfg-refresh')?.textContent === 'Refreshing\\u2026'",
      timeout=4,
    )
    wait_conn_count(before_count + 1)

    self.board_key(c, 'Escape', 27)
    c.wait_for("!document.getElementById('connector-config-dialog').open", timeout=4)
    self.assertEqual(
      c.eval("(() => { const b = document.querySelector('#connectors .conn-refresh'); return [b.getAttribute('aria-disabled'), b.textContent]; })()"),
      ['true', 'Refreshing\u2026'],
    )

    # Open and close the API Spend sheet while the Connectors GET is still pending (bumping SP.seq twice).
    self.board_click(c, '#api-spend .spend-row button')
    c.wait_for("document.getElementById('spend-dialog')?.open === true && !!document.querySelector('#spend-dialog .sp-tiles')", timeout=8)
    self.board_click(c, '#spend-dialog .sp-close')
    c.wait_for("!document.getElementById('spend-dialog').open", timeout=4)

    hold.set()
    c.wait_for(
      "document.querySelector('#connectors .conn-refresh')?.getAttribute('aria-disabled') === 'false'"
      " && document.querySelector('#connectors .conn-refresh')?.textContent === 'Refresh'",
      timeout=8,
    )
    cfg_btn_state = c.eval(f"document.querySelector('#senate-control .conn-cfg-btn[data-session-id=\"{cur_pid}\"]')?.dataset.configState || ''")
    self.assertEqual(cfg_btn_state, 'stale')

    after_first = conn_count()
    self.assertEqual(after_first, before_count + 1)

    # Verify list Refresh issues a fresh GET and clears busy.
    hold2 = self.proxy.qa.hold_next('/api/v1/admin/connectors')
    self.addCleanup(hold2.set)
    self.board_click(c, '#connectors .conn-refresh')
    c.wait_for("document.querySelector('#connectors .conn-refresh')?.getAttribute('aria-disabled') === 'true'", timeout=4)
    wait_conn_count(after_first + 1)
    hold2.set()
    c.wait_for(
      "document.querySelector('#connectors .conn-refresh')?.getAttribute('aria-disabled') === 'false'"
      " && document.querySelector('#connectors .conn-refresh')?.textContent === 'Refresh'",
      timeout=8,
    )
    self.assertEqual(conn_count(), after_first + 1)

    # Reopen drawer, verify updated snapshot rendered, and verify drawer Refresh issues a fresh GET and clears busy.
    self._open_drawer(c, 'cfg-cur')
    self.assertIn('750000 s', c.eval("document.querySelector('#connector-config-dialog .cfg-body')?.textContent || ''"))
    hold3 = self.proxy.qa.hold_next('/api/v1/admin/connectors')
    self.addCleanup(hold3.set)
    self.board_click(c, '#connector-config-dialog .cfg-refresh')
    c.wait_for("document.querySelector('#connector-config-dialog .cfg-refresh')?.getAttribute('aria-disabled') === 'true'", timeout=4)
    wait_conn_count(after_first + 2)
    hold3.set()
    c.wait_for(
      "document.querySelector('#connector-config-dialog .cfg-refresh')?.getAttribute('aria-disabled') === 'false'"
      " && document.querySelector('#connector-config-dialog .cfg-refresh')?.textContent === 'Refresh'",
      timeout=8,
    )
    self.assertEqual(conn_count(), after_first + 2)
    self.assertEqual([e for e in c.console_problems() if 'favicon' not in e], [])

  def test_aborted_refresh_and_same_owner_relogin(self):
    auth_proxy = QAProxy(self.board, browser_auth=True)
    self.addCleanup(auth_proxy.close)
    c = Chrome().open_page(1440, 900, mobile=False)
    self.addCleanup(c.close)
    c.navigate(auth_proxy.base + '/')
    c.wait_for("!!document.querySelector('#login-user')", timeout=15)
    self.board_signin(c, 'owner', guest=False)
    self.board_click(c, '.tab[data-tab="senate"]')
    c.wait_for("!!document.querySelector('#connectors .conn-host[data-host=\"lab-host\"]')", timeout=12)

    hold = auth_proxy.qa.hold_next('/api/v1/admin/connectors')
    self.board_click(c, '#connectors .conn-refresh')
    c.wait_for("document.querySelector('#connectors .conn-refresh').getAttribute('aria-disabled') === 'true'", timeout=4)
    c.eval("signOut()")
    c.wait_for("!document.getElementById('login').hidden", timeout=8)
    hold.set()
    time.sleep(0.1)

    self.board_signin(c, 'owner', guest=False)
    self.board_click(c, '.tab[data-tab="senate"]')
    c.wait_for("!!document.querySelector('#connectors .conn-host[data-host=\"lab-host\"]')"
               " && !!document.querySelector('#senate-control .conn-cfg-btn')", timeout=12)

  def test_phone_viewport_stacking_overflow_and_tap_targets(self):
    for theme in ('light', 'dark'):
      with self.subTest(theme=theme):
        c = self._open_senate(390, 844, theme)
        outer = c.eval("""(() => {
          const box = document.getElementById('connectors');
          const r = document.querySelector('#connectors .conn-refresh').getBoundingClientRect();
          const b = document.querySelector('#senate-control .conn-cfg-btn').getBoundingClientRect();
          const cmd = document.querySelector('#connectors .conn-cmd-row button').getBoundingClientRect();
          return {
            overflow: box.scrollWidth > box.clientWidth + 1,
            pageOverflow: document.documentElement.scrollWidth > innerWidth + 1,
            refreshH: Math.round(r.height),
            cfgH: Math.round(b.height),
            cmdH: Math.round(cmd.height),
            cmdW: Math.round(cmd.width),
          };
        })()""")
        self.assertFalse(outer['overflow'], outer)
        self.assertFalse(outer['pageOverflow'], outer)
        self.assertGreaterEqual(outer['refreshH'], 44)
        self.assertGreaterEqual(outer['cfgH'], 44)
        self.assertGreaterEqual(outer['cmdH'], 44)
        self.assertGreaterEqual(outer['cmdW'], 44)

        cur_pid, _ = self._open_drawer(c, 'cfg-cur')
        # Fix 1: top-layer Copy toast visible on phone 390x844 via elementFromPoint.
        c.eval("""(() => {
          Object.defineProperty(navigator, 'clipboard', {
            configurable: true,
            value: { writeText: () => Promise.resolve() },
          });
        })()""")
        self.board_click(c, '#connector-config-dialog .cfg-copy-btn[data-copy-key="guest_policy"]')
        c.wait_for("!!document.querySelector('#connector-config-dialog .cfg-toasts .toast')", timeout=4)
        phone_hit = c.eval("""(() => {
          const t = document.querySelector('#connector-config-dialog .cfg-toasts .toast');
          const r = t.getBoundingClientRect();
          const hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
          return t.contains(hit);
        })()""")
        self.assertTrue(phone_hit)
        drawer = c.eval("""(() => {
          const d = document.getElementById('connector-config-dialog');
          const body = d.querySelector('.cfg-body');
          const hdl = d.querySelector('.cfg-resize-handle');
          return {
            width: Math.round(d.getBoundingClientRect().width),
            overflow: d.scrollWidth > d.clientWidth + 1 || body.scrollWidth > body.clientWidth + 1,
            handleDisplay: getComputedStyle(hdl).display,
            closeH: Math.round(d.querySelector('.cfg-close').getBoundingClientRect().height),
            refreshH: Math.round(d.querySelector('.cfg-refresh').getBoundingClientRect().height),
            copyH: Math.round(d.querySelector('.cfg-copy-btn').getBoundingClientRect().height),
          };
        })()""")
        self.assertEqual(drawer['width'], 390)
        self.assertFalse(drawer['overflow'], drawer)
        self.assertEqual(drawer['handleDisplay'], 'none')
        self.assertGreaterEqual(drawer['closeH'], 44)
        self.assertGreaterEqual(drawer['refreshH'], 44)
        self.assertGreaterEqual(drawer['copyH'], 44)
        self.board_key(c, 'Escape', 27)
        c.wait_for("!document.getElementById('connector-config-dialog').open", timeout=4)
        self.assertEqual(c.eval("document.activeElement?.dataset.sessionId"), str(cur_pid))

  def test_non_owner_and_guest_cannot_access_connectors_or_config(self):
    inv = self.board.owner.call('POST', '/api/v1/admin/guests/invites', {'label': 'Config guest'})
    guest = Http(self.board.base)
    guest.call('POST', '/api/v1/auth/guest/signup', {'code': inv['code'], 'username': 'cfgguest', 'password': PASSWORD})
    self.assertEqual(_http_status(self.board.base, '/api/v1/admin/connectors', cookie=guest.cookie), 403)
    self.assertEqual(_http_status(self.board.base, '/api/v1/admin/connectors', token=self.seats['cfg-cur'].token), 403)

    guest_proxy = QAProxy(self.board, browser_auth=True)
    self.addCleanup(guest_proxy.close)
    c = self.guest_browser(guest_proxy.base, 1440, 900, 'light')
    self.board_signin(c, 'cfgguest')
    time.sleep(0.5)
    self.assertEqual(c.eval("document.querySelectorAll('#connectors, #connector-config-dialog').length"), 0)
    self.assertEqual(c.eval("typeof window.LyraSpend"), 'undefined')
    self.assertIsNone(c.eval("""JSON.stringify(S.board).match(/"(host_config|config_disagreement)"/g)"""))


if __name__ == '__main__':
  unittest.main()
