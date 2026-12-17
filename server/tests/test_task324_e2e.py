"""Task #324 real multi-server TLS HTTPS Chrome E2E tests:
1. Mention-only external group unreads + quiet-dot vs badge parity + read-ack watermark floor & retry.
2. Multi-org stacking (online -> connecting -> offline), per-viewer hide/show toggle, keyboard & mobile 44px.
3. Full local .msg / renderBody / fileChip thread renderer reuse, byte-preserving SHA-256 download,
   visible Jump-to-latest when hasNewer, and cross-org late-image lightbox guard.
"""

import json
import os
from pathlib import Path
import re
import shutil
import ssl
import sys
import tempfile
import threading
import time
import unittest
from urllib.parse import urlsplit

TESTS = Path(__file__).resolve().parent
SERVER = TESTS.parent
for _p in (str(SERVER), str(TESTS), str(TESTS / 'js')):
  if _p not in sys.path:
    sys.path.insert(0, _p)

from cdp import Chrome, find_chrome  # noqa: E402
from browser_fixtures import CLIENT_DISCONNECTS, bind_for_chrome, quiet_tls_disconnects  # noqa: E402
from lyra_server import config  # noqa: E402
from lyra_server.core import Lyra  # noqa: E402
from lyra_server.web import Handler, LyraHTTPServer  # noqa: E402
from qa_board import PASSWORD, png_bytes  # noqa: E402
import test_board_e2e as board_e2e  # noqa: E402
import test_task310_b2_e2e as _t310  # noqa: E402


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task324FederationPolishE2E(unittest.TestCase):
  board_click = board_e2e.WiredBoardTests.board_click
  board_key = staticmethod(board_e2e.WiredBoardTests.board_key)
  _click_and_wait_reload = _t310.Task310Batch2TwoServerHttpsE2E._click_and_wait_reload

  @classmethod
  def setUpClass(cls):
    if not find_chrome():
      raise RuntimeError('Chrome not found')
    cls.openssl = _t310._find_openssl()
    if not cls.openssl:
      raise unittest.SkipTest('openssl binary not available for TLS test certificates')

  def _start_tls_server(self, data_dir, cert, key, extra_env=None, hooks=None):
    env = {
      'LYRA_DATA_DIR': str(data_dir),
      'LYRA_PORT': '0',
      'LYRA_TLS_CERT': str(cert),
      'LYRA_TLS_KEY': str(key),
    }
    if extra_env:
      env.update(extra_env)
    settings = config.validate(config.load(env=env))
    app = Lyra(settings)
    if not app.admin_exists():
      app.init_admin('owner', PASSWORD, display_name='Owner')
    httpd = bind_for_chrome(LyraHTTPServer, app)
    quiet_tls_disconnects(self)
    records = []
    rec_lock = threading.Lock()
    state = hooks if hooks is not None else {}
    state.setdefault('records', records)
    state.setdefault('lock', rec_lock)

    class _HookHandler(Handler):
      def _drain_req_body(self):
        try:
          cl = int(self.headers.get('Content-Length') or 0)
        except ValueError:
          cl = 0
        if cl > 0:
          self.rfile.read(cl)

      def _set_hook_cors(self):
        origin = self._single_origin()
        if origin and self.server.app.is_trusted_guest_origin(origin):
          self._cors_origin = origin
        elif origin:
          self._cors_origin = origin

      def _send_hook_json(self, status, obj):
        self._drain_req_body()
        self._set_hook_cors()
        self._json(status, obj)

      def _dispatch(self, method):
        u = urlsplit(self.path)
        with rec_lock:
          records.append((method, u.path))
        try:
          hold_unlock = state.get('hold_unlock_event')
          if hold_unlock is not None and method == 'POST' and u.path == state.get('hold_unlock_path'):
            hold_unlock.wait(timeout=15)
          if method == 'POST' and re.match(r'^/api/v1/conversations/\d+/read$', u.path):
            if state.get('fail_reads'):
              with rec_lock:
                state['injected_read_500_count'] = state.get('injected_read_500_count', 0) + 1
              self._send_hook_json(500, {'error': 'injected_read_failure'})
              return
            read_hold = state.get('hold_read_event')
            if read_hold is not None:
              entered = state.get('read_entered_event')
              if entered is not None:
                entered.set()
              read_hold.wait(timeout=15)
          if method == 'GET' and u.path == '/api/v1/conversations':
            hold_convs = state.get('hold_convs_event')
            if hold_convs is not None:
              with rec_lock:
                payload = state.pop('hold_convs_payload', None)
                entered = state.pop('hold_convs_entered', None)
                state['hold_convs_event'] = None
              if entered is not None:
                entered.set()
              hold_convs.wait(timeout=15)
              with rec_lock:
                state['held_convs_released_count'] = state.get('held_convs_released_count', 0) + 1
              if payload is not None:
                self._send_hook_json(200, payload)
                return
            if state.get('stale_convs_payload') is not None:
              with rec_lock:
                payload = state.pop('stale_convs_payload', None)
                if payload is not None:
                  state['injected_stale_convs_count'] = state.get('injected_stale_convs_count', 0) + 1
              if payload is not None:
                self._send_hook_json(200, payload)
                return
          if state.get('fail_pins_503') and method == 'GET' and re.match(r'^/api/v1/conversations/\d+/pins$', u.path):
            with rec_lock:
              state['injected_pins_503_count'] = state.get('injected_pins_503_count', 0) + 1
            self._send_hook_json(503, {'error': 'injected_pins_unavailable'})
            return
          if state.get('fail_timeline_503') and method == 'GET' and re.match(r'^/api/v1/tasks/\d+/timeline$', u.path):
            with rec_lock:
              state['injected_timeline_503_count'] = state.get('injected_timeline_503_count', 0) + 1
            self._send_hook_json(503, {'error': 'injected_timeline_unavailable'})
            return
          hold_view_id = state.get('hold_view_att_id')
          if hold_view_id is not None and method == 'GET' and u.path == f'/api/v1/attachments/{hold_view_id}' and 'view=1' in (u.query or ''):
            with rec_lock:
              state['hold_view_att_id'] = None
              view_entered = state.pop('hold_view_entered', None)
              view_ev = state.get('hold_view_event')
            if view_entered is not None:
              view_entered.set()
            if view_ev is not None:
              view_ev.wait(timeout=15)
            with rec_lock:
              state['held_view_released_count'] = state.get('held_view_released_count', 0) + 1
          corrupt_att_id = state.get('corrupt_att_id')
          if corrupt_att_id is not None and method == 'GET' and u.path == f'/api/v1/attachments/{corrupt_att_id}' and not (u.query or ''):
            with rec_lock:
              state['corrupt_att_id'] = None
              state['corrupted_att_count'] = state.get('corrupted_att_count', 0) + 1
            bad_bytes = b'tampered bytes\n'
            self._set_hook_cors()
            self._headers(200, 'text/plain', len(bad_bytes))
            self.wfile.write(bad_bytes)
            return
        except CLIENT_DISCONNECTS:
          self.close_connection = True
          return
        except Exception as exc:
          with rec_lock:
            state.setdefault('handler_errors', []).append(repr(exc))
          raise
        return super()._dispatch(method)

    httpd.RequestHandlerClass = _HookHandler
    settings.port = httpd.server_address[1]
    base = f'https://127.0.0.1:{settings.port}'
    thread = threading.Thread(target=httpd.serve_forever, kwargs={'poll_interval': 0.05}, daemon=True)
    thread.start()
    app.start(interval=1.0)
    return {
      'app': app, 'httpd': httpd, 'base': base, 'port': settings.port,
      'records': records, 'lock': rec_lock, 'hooks': state, 'stopped': False,
    }

  def _stop_server(self, srv):
    if not srv or srv.get('stopped'):
      return
    hooks = srv.get('hooks') or {}
    for ev_key in ('hold_unlock_event', 'hold_read_event', 'hold_convs_event', 'hold_view_event'):
      ev = hooks.get(ev_key)
      if ev is not None:
        ev.set()
    _t310._HttpsClient  # keeps lint quiet about reuse
    srv['stopped'] = True
    srv['app'].stop()
    srv['httpd'].shutdown()
    srv['httpd'].server_close()
    srv['app'].db.close()

  def _setup_partner_org(self, tmp_name, cert, key, ssl_ctx, home, ext_name, guest_username, hooks=None):
    ext_dir = tmp_name / ('ext_' + guest_username)
    ext_dir.mkdir(exist_ok=True)
    ext = self._start_tls_server(ext_dir, cert, key, extra_env={'LYRA_ORG_NAME': ext_name}, hooks=hooks)
    self.addCleanup(lambda: self._stop_server(ext))

    e_owner = _t310._HttpsClient(ext['base'], ssl_ctx)
    e_owner.call('POST', '/api/v1/auth/login', {'username': 'owner', 'password': PASSWORD, 'remember': True})
    e_owner.call('POST', '/api/v1/me/avatar', raw=png_bytes(40, 40), headers={'Content-Type': 'image/png'})

    _, e_inv = e_owner.call('POST', '/api/v1/admin/invites', {'display_name': 'RelayBot', 'handle': 'relaybot'})
    e_agent = _t310._HttpsClient(ext['base'], ssl_ctx)
    _, e_j = e_agent.call('POST', '/api/v1/join', {
      'invite_code': e_inv['code'], 'client_key': 'relay-bot-client-key-' + guest_username, 'handle': 'relaybot',
      'host': 'ext-box', 'provider': 'codex', 'runtime': 'codex', 'connector': 'lyra-link',
      'address': 'codex://ext-box/relaybot', 'modes': ['queue'],
    })
    e_agent.token = e_j['token']
    e_pid = e_j['principal']['id']
    e_owner.call('POST', f'/api/v1/admin/principals/{e_pid}/avatar', raw=png_bytes(40, 40),
                 headers={'Content-Type': 'image/png'})

    _, e_proj_res = e_owner.call('POST', '/api/v1/projects', {
      'name': 'Federation Suite',
      'description': 'Partner workspace for delivery and QA.',
      'pm_principal_id': e_pid,
      'member_ids': [e_pid],
    })
    e_proj = e_proj_res['project']
    e_owner.call('POST', f"/api/v1/admin/projects/{e_proj['id']}/avatar", raw=png_bytes(48, 48),
                 headers={'Content-Type': 'image/png'})
    _, e_task_res = e_owner.call('POST', f"/api/v1/projects/{e_proj['id']}/tasks", {
      'title': 'Cross-Org Renderer Task',
      'assignee_ids': [e_pid],
    })
    e_task = e_task_res['task']

    _, e_ginv = e_owner.call('POST', '/api/v1/admin/guests/invites', {
      'label': 'Partner Guest ' + guest_username,
      'project_ids': [e_proj['id']],
      'task_ids': [e_task['id']],
    })
    e_guest = _t310._HttpsClient(ext['base'], ssl_ctx)
    _, e_gsign = e_guest.call('POST', '/api/v1/auth/guest/signup', {
      'code': e_ginv['code'], 'username': guest_username, 'password': PASSWORD,
    })
    ext_guest_pid = e_gsign['user']['principal_id']
    e_owner.call('PATCH', f'/api/v1/admin/guests/{ext_guest_pid}', {'trusted_origin': home['base']})
    _, e_shell = e_guest.call('POST', '/api/v1/auth/guest/shell-login', {
      'username': guest_username, 'password': PASSWORD, 'remember': True,
    }, headers={'Origin': home['base']})

    return {
      'ext': ext, 'e_owner': e_owner, 'e_agent': e_agent, 'e_guest': e_guest,
      'e_proj': e_proj, 'e_task': e_task, 'e_pid': e_pid,
      'guest_pid': ext_guest_pid, 'guest_username': guest_username, 'shell': e_shell,
    }

  def _login_chrome_owner(self, c, home_base, username='owner', password=PASSWORD):
    c.navigate(home_base + '/')
    c.wait_for("!document.querySelector('#login').hidden && document.activeElement.matches('#login-form input')", timeout=10)
    c.eval("document.querySelector('#login-user').value=" + json.dumps(username)
           + ";document.querySelector('#login-pass').value=" + json.dumps(password))
    self._click_and_wait_reload(c, '#login-submit')
    c.wait_for("!document.querySelector('#main')?.hidden && document.querySelector('#live')?.classList.contains('on')", timeout=12)

  def _assert_clean_console(self, c, extra_allowed=()):
    problems = [
      p for p in c.console_problems()
      if not ('status of 401 (Unauthorized)' in p and '/api/v1/bootstrap?compact=1]' in p)
      and not any(sub in p for sub in extra_allowed)
    ]
    self.assertEqual(problems, [], problems)

  def test_mention_only_group_unreads_read_ack_watermark_and_retry(self):
    tmp = Path(tempfile.mkdtemp(prefix='lyra-324-unreads-', dir=os.environ.get('LYRA_TEST_TMP') or None))
    self.addCleanup(lambda: shutil.rmtree(tmp, ignore_errors=True))
    cert, key = _t310._make_san_cert(self.openssl, tmp)
    ssl_ctx = ssl.create_default_context(cafile=str(cert))

    home_dir = tmp / 'home'
    home_dir.mkdir()
    home = self._start_tls_server(home_dir, cert, key, extra_env={'LYRA_ORG_NAME': 'Home Cockpit'})
    self.addCleanup(lambda: self._stop_server(home))

    h_owner = _t310._HttpsClient(home['base'], ssl_ctx)
    h_owner.call('POST', '/api/v1/auth/login', {'username': 'owner', 'password': PASSWORD, 'remember': True})
    _, h_inv = h_owner.call('POST', '/api/v1/admin/invites', {'display_name': 'HomeAgent', 'handle': 'homeagent'})
    h_ag = _t310._HttpsClient(home['base'], ssl_ctx)
    _, h_j = h_ag.call('POST', '/api/v1/join', {
      'invite_code': h_inv['code'], 'client_key': 'home-ag-client-key-324-alpha', 'handle': 'homeagent',
      'host': 'home-box', 'provider': 'codex', 'runtime': 'codex', 'connector': 'lyra-link',
      'address': 'codex://home-box/homeagent', 'modes': ['queue'],
    })
    h_ag.token = h_j['token']
    h_owner.call('POST', '/api/v1/projects', {
      'name': 'Local Baseline', 'pm_principal_id': h_j['principal']['id'], 'member_ids': [h_j['principal']['id']],
    })

    ext_hooks = {}
    partner = self._setup_partner_org(tmp, cert, key, ssl_ctx, home, 'Apex Partner', 'guest_apex', hooks=ext_hooks)
    ext = partner['ext']
    e_owner = partner['e_owner']
    e_guest = partner['e_guest']
    e_proj_cid = partner['e_proj']['conversation_id']
    e_task_cid = partner['e_task']['conversation_id']

    # Seed enough tall task messages beforehand so the thread genuinely overflows desktop scroller height.
    for i in range(1, 26):
      e_owner.call('POST', f'/api/v1/conversations/{e_task_cid}/messages', {
        'body': f'Baseline overflow message #{i}\nExtra line for vertical scroll height in desktop view.',
      })
    # Acknowledge baseline on ext as guest_apex so initial unreads start at 0/0 cleanly.
    _, task_msgs = e_guest.call('GET', f'/api/v1/conversations/{e_task_cid}/messages')
    base_last_id = task_msgs['messages'][-1]['id']
    e_guest.call('POST', f'/api/v1/conversations/{e_task_cid}/read', {'last_read_message_id': base_last_id})

    # Post an UNMENTIONED group message in e_proj -> must ONLY show quiet-unread-dot, never numeric badge!
    e_owner.call('POST', f'/api/v1/conversations/{e_proj_cid}/messages', {
      'body': 'Background status note with no mention.',
    })

    h_owner.call('POST', '/api/v1/federation/saved-orgs', {
      'memo_name': 'Apex Partner',
      'server_url': ext['base'],
      'username': 'guest_apex',
      'cred_kind': 'shell_token',
      'token': partner['shell']['token'],
      'cred_expires_at': partner['shell']['expires_at'],
    })

    c = Chrome(ignore_cert_errors=True).open_page(1440, 900, mobile=False)
    self.addCleanup(c.close)
    self._login_chrome_owner(c, home['base'])

    c.wait_for("!!document.querySelector('.conv-seg .seg-btn[data-conv-tab=\"group\"] .quiet-unread-dot')", timeout=15)
    quiet_audit = c.eval("""(() => ({
      tabExtHidden: document.querySelector('#tab-ext-unread')?.hidden,
      projSegBadge: document.querySelector('.conv-seg .seg-btn[data-conv-tab="group"] .count-badge')?.textContent || null,
      projSegQuiet: !!document.querySelector('.conv-seg .seg-btn[data-conv-tab="group"] .quiet-unread-dot'),
    }))()""")
    self.assertTrue(quiet_audit['tabExtHidden'], quiet_audit)
    self.assertIsNone(quiet_audit['projSegBadge'], quiet_audit)
    self.assertTrue(quiet_audit['projSegQuiet'], quiet_audit)

    # Switch to Projects chat sub-tab: org header & collapsed project row show quiet-unread-dot only (no numeric badge).
    self.board_click(c, '.conv-seg .seg-btn[data-conv-tab="group"]')
    c.wait_for(f"!!document.querySelector('#ext-orgs-sidebar .conv-row[data-ext-conv=\"{e_proj_cid}\"] .quiet-unread-dot')", timeout=10)
    proj_quiet = c.eval(f"""(() => ({{
      orgBadge: document.querySelector('#ext-orgs-sidebar .ext-org-group-toggle .count-badge')?.textContent || null,
      orgQuiet: !!document.querySelector('#ext-orgs-sidebar .ext-org-group-toggle .quiet-unread-dot'),
      rowBadge: document.querySelector('#ext-orgs-sidebar .conv-row[data-ext-conv="{e_proj_cid}"] .count-badge')?.textContent || null,
      rowQuiet: !!document.querySelector('#ext-orgs-sidebar .conv-row[data-ext-conv="{e_proj_cid}"] .quiet-unread-dot'),
    }}))()""")
    self.assertIsNone(proj_quiet['orgBadge'], proj_quiet)
    self.assertTrue(proj_quiet['orgQuiet'], proj_quiet)
    self.assertIsNone(proj_quiet['rowBadge'], proj_quiet)
    self.assertTrue(proj_quiet['rowQuiet'], proj_quiet)

    # Check Projects tab -> Joined orgs dot is absent for unmentioned group messages.
    self.board_click(c, '[data-tab="projects"]')
    c.wait_for("!!document.querySelector('#projects .proj-seg')", timeout=8)
    self.assertIsNone(c.eval("document.querySelector('#projects .proj-seg .tab-ext-dot')"), 'unmentioned group traffic must not alert Joined orgs dot')
    self.board_click(c, '[data-tab="chats"]')
    c.wait_for("document.querySelector('#pane-chats')?.classList.contains('active')", timeout=6)

    # Now mention @guest_apex in e_task (project stays collapsed -> collapsed parent rolls up mention badge).
    _, mention_res = e_owner.call('POST', f'/api/v1/conversations/{e_task_cid}/messages', {
      'body': '@guest_apex Please review this release gate update.',
    })
    m_mention_id = mention_res['message']['id']

    c.wait_for("document.querySelector('#ext-orgs-sidebar .ext-org-group-toggle .count-badge.mention-badge')?.textContent === '@'", timeout=12)
    mention_audit = c.eval(f"""(() => ({{
      tabExtHidden: document.querySelector('#tab-ext-unread')?.hidden,
      orgBadge: document.querySelector('#ext-orgs-sidebar .ext-org-group-toggle .count-badge.mention-badge')?.textContent || null,
      orgAria: document.querySelector('#ext-orgs-sidebar .ext-org-group-toggle .count-badge.mention-badge')?.getAttribute('aria-label') || null,
      expandHasUnread: !!document.querySelector('#ext-orgs-sidebar .conv-row[data-ext-conv="{e_proj_cid}"] .conv-expand.has-unread'),
      expandText: document.querySelector('#ext-orgs-sidebar .conv-row[data-ext-conv="{e_proj_cid}"] .conv-expand')?.textContent || '',
      parentQuiet: !!document.querySelector('#ext-orgs-sidebar .conv-row[data-ext-conv="{e_proj_cid}"] .quiet-unread-dot'),
    }}))()""")
    self.assertFalse(mention_audit['tabExtHidden'], mention_audit)
    self.assertEqual(mention_audit['orgBadge'], '@', mention_audit)
    self.assertEqual(mention_audit['orgAria'], '1 unread mention of you', mention_audit)
    self.assertTrue(mention_audit['expandHasUnread'], mention_audit)
    self.assertIn('@', mention_audit['expandText'], mention_audit)
    self.assertTrue(mention_audit['parentQuiet'], mention_audit)

    # Inactive Projects > Joined orgs dot now appears because a real mention is unread.
    self.board_click(c, '[data-tab="projects"]')
    c.wait_for("!!document.querySelector('#projects .proj-seg .tab-ext-dot')", timeout=8)
    self.board_click(c, '[data-tab="chats"]')
    c.wait_for("document.querySelector('#pane-chats')?.classList.contains('active')", timeout=6)

    # Also verify Direct (DM) unread still counts unread_count on org header, inactive Direct badge, and #tab-ext-unread.
    e_owner.call('POST', '/api/v1/messages', {'to': 'guest_apex', 'body': 'Direct check-in for DM badge'})
    c.wait_for("document.querySelector('.conv-seg .seg-btn[data-conv-tab=\"dm\"] .count-badge')?.textContent === '1'", timeout=10)
    self.board_click(c, '.conv-seg .seg-btn[data-conv-tab="dm"]')
    c.wait_for("document.querySelector('#ext-orgs-sidebar .ext-org-group-toggle .count-badge.tnum')?.textContent === '1'", timeout=8)
    self.board_click(c, '#ext-orgs-sidebar .conv-row .conv-main')
    c.wait_for("!document.querySelector('#ext-orgs-sidebar .ext-org-group-toggle .count-badge')", timeout=8)
    # Group mention keeps #tab-ext-unread visible even after DM is read.
    self.assertFalse(c.eval("document.querySelector('#tab-ext-unread')?.hidden"))

    # Capture pre-read /conversations payload for delayed stale response race test, then arm fail_next_read first!
    _, pre_read_convs = e_guest.call('GET', '/api/v1/conversations')
    self.board_click(c, '.conv-seg .seg-btn[data-conv-tab="group"]')
    c.wait_for(f"!!document.querySelector('#ext-orgs-sidebar .conv-row[data-ext-conv=\"{e_proj_cid}\"] .conv-expand')", timeout=6)
    self.board_click(c, f'#ext-orgs-sidebar .conv-row[data-ext-conv="{e_proj_cid}"] .conv-expand')
    c.wait_for(f"!!document.querySelector('#ext-orgs-sidebar .conv-row[data-ext-conv=\"{e_task_cid}\"]')", timeout=6)

    # Verify /read failure retry: arm fail_reads = True, open e_task -> /read returns 500 -> badge restores on refresh.
    ext_hooks['fail_reads'] = True
    self.board_click(c, f'#ext-orgs-sidebar .conv-row[data-ext-conv="{e_task_cid}"] .conv-main')
    c.wait_for(
      f"(document.querySelector('#ext-orgs-sidebar .conv-row[data-ext-conv=\"{e_task_cid}\"] .count-badge')?.textContent === '1') "
      "&& document.querySelectorAll('#ext-thread-view .ext-msg-list > .msg').length >= 1",
      timeout=12,
    )
    ext_hooks['fail_reads'] = False
    self.assertGreaterEqual(ext_hooks.get('injected_read_500_count', 0), 1)

    # Also test Item 2 out-of-order suppression: start and hold a REAL pre-read GET /conversations (cursor 25)
    # on a threading Event BEFORE cursor 27 (m_mention_id) is read-acked, then ack cursor 27 and refresh caught-up 27
    # FIRST, before releasing the held pre-read response!
    held_convs_ev = threading.Event()
    held_convs_entered = threading.Event()
    self.addCleanup(held_convs_ev.set)
    ext_hooks['hold_convs_event'] = held_convs_ev
    ext_hooks['hold_convs_entered'] = held_convs_entered
    ext_hooks['hold_convs_payload'] = pre_read_convs
    e_owner.call('PATCH', f"/api/v1/projects/{partner['e_proj']['id']}", {'description': 'Start held pre-read GET'})
    self.assertTrue(held_convs_entered.wait(timeout=8), 'held GET /conversations did not enter handler')

    # Now scroll away from tail and scroll right back to tail while newCount === 0, holding POST /read via read_hold.
    read_hold = threading.Event()
    read_entered = threading.Event()
    self.addCleanup(read_hold.set)
    ext_hooks['hold_read_event'] = read_hold
    ext_hooks['read_entered_event'] = read_entered
    c.eval("""(() => {
      const sc = document.querySelector('#ext-thread-view .messages.ext-thread-scroll');
      sc.scrollTop = 0;
      sc.dispatchEvent(new Event('scroll'));
      sc.scrollTop = sc.scrollHeight;
      sc.dispatchEvent(new Event('scroll'));
    })()""")
    self.assertTrue(read_entered.wait(timeout=8), 'POST /read did not fire on scroll-to-tail retry with newCount === 0')

    # While POST /read is still in-flight, verify optimistic watermark already cleared badge & #tab-ext-unread!
    c.wait_for("!!document.querySelector('#tab-ext-unread')?.hidden && !document.querySelector('#ext-orgs-sidebar .ext-org-group-toggle .count-badge')", timeout=6)

    # Release POST /read -> 200 OK sets readAckedId & persistent monotonic floor (>= m_mention_id),
    # then trigger a caught-up GET /conversations (returning cursor >= 27, higher convReqSeq)!
    read_hold.set()
    ext_hooks['hold_read_event'] = None
    ext_hooks['read_entered_event'] = None
    before_caughtup_count = sum(1 for m, p in ext['records'] if m == 'GET' and p == '/api/v1/conversations')
    e_owner.call('PATCH', f"/api/v1/projects/{partner['e_proj']['id']}", {'description': 'Caught-up GET after ack'})
    deadline = time.time() + 8
    while sum(1 for m, p in ext['records'] if m == 'GET' and p == '/api/v1/conversations') <= before_caughtup_count:
      self.assertLess(time.time(), deadline, 'timed out waiting for caught-up GET /conversations')
      time.sleep(0.05)
    time.sleep(0.15)
    self.assertIsNone(c.eval("document.querySelector('#ext-orgs-sidebar .ext-org-group-toggle .count-badge')"))
    self.assertTrue(c.eval("document.querySelector('#tab-ext-unread')?.hidden"))

    # Release the held pre-read cursor-25 GET /conversations AFTER caught-up response was already applied!
    held_convs_ev.set()
    time.sleep(0.2)
    self.assertEqual(ext_hooks.get('held_convs_released_count'), 1)
    self.assertIsNone(c.eval("document.querySelector('#ext-orgs-sidebar .ext-org-group-toggle .count-badge')"))
    self.assertIsNone(c.eval(f"document.querySelector('#ext-orgs-sidebar .conv-row[data-ext-conv=\"{e_task_cid}\"] .quiet-unread-dot')"))
    self.assertTrue(c.eval("document.querySelector('#tab-ext-unread')?.hidden"))

    # ALSO inject a fresh higher-seq delayed/stale cursor-25 GET /conversations payload to verify monotonic floor persists even across caught-up responses!
    ext_hooks['stale_convs_payload'] = pre_read_convs
    before_stale_count = sum(1 for m, p in ext['records'] if m == 'GET' and p == '/api/v1/conversations')
    e_owner.call('PATCH', f"/api/v1/projects/{partner['e_proj']['id']}", {'description': 'Stale replica GET check'})
    deadline = time.time() + 8
    while sum(1 for m, p in ext['records'] if m == 'GET' and p == '/api/v1/conversations') <= before_stale_count:
      self.assertLess(time.time(), deadline, 'timed out waiting for stale GET /conversations replay')
      time.sleep(0.05)
    time.sleep(0.2)
    self.assertEqual(ext_hooks.get('injected_stale_convs_count'), 1)
    self.assertIsNone(c.eval("document.querySelector('#ext-orgs-sidebar .ext-org-group-toggle .count-badge')"))
    self.assertIsNone(c.eval(f"document.querySelector('#ext-orgs-sidebar .conv-row[data-ext-conv=\"{e_task_cid}\"] .quiet-unread-dot')"))
    self.assertTrue(c.eval("document.querySelector('#tab-ext-unread')?.hidden"))

    # Verify ext DB read cursor genuinely advanced to >= m_mention_id clearing both unread & mention counts.
    row = ext['app'].db.one(
      'SELECT last_read_message_id FROM conversation_reads WHERE principal_id=? AND conversation_id=?',
      (partner['guest_pid'], e_task_cid),
    )
    self.assertIsNotNone(row)
    self.assertGreaterEqual(row['last_read_message_id'], m_mention_id)

    # Clear the quiet unmentioned e_proj message by opening e_proj and assert zero unread & clean console_problems
    # (aside from the expected single HTTP 500 resource log during our injected failure test).
    self.board_click(c, f'#ext-orgs-sidebar .conv-row[data-ext-conv="{e_proj_cid}"] .conv-main')
    c.wait_for(f"!document.querySelector('#ext-orgs-sidebar .conv-row[data-ext-conv=\"{e_proj_cid}\"] .quiet-unread-dot')", timeout=8)
    self.assertEqual(ext_hooks.get('handler_errors', []), [])
    self._assert_clean_console(c, extra_allowed=('status of 500',))

  def test_offline_orgs_stacking_hide_toggle_and_full_local_message_renderer(self):
    tmp = Path(tempfile.mkdtemp(prefix='lyra-324-render-', dir=os.environ.get('LYRA_TEST_TMP') or None))
    self.addCleanup(lambda: shutil.rmtree(tmp, ignore_errors=True))
    cert, key = _t310._make_san_cert(self.openssl, tmp)
    ssl_ctx = ssl.create_default_context(cafile=str(cert))

    home_dir = tmp / 'home'
    home_dir.mkdir()
    home_hooks = {}
    home = self._start_tls_server(home_dir, cert, key, extra_env={'LYRA_ORG_NAME': 'Home Cockpit'}, hooks=home_hooks)
    self.addCleanup(lambda: self._stop_server(home))

    h_owner = _t310._HttpsClient(home['base'], ssl_ctx)
    h_owner.call('POST', '/api/v1/auth/login', {'username': 'owner', 'password': PASSWORD, 'remember': True})
    _, h_inv = h_owner.call('POST', '/api/v1/admin/invites', {'display_name': 'HomeAgent', 'handle': 'homeagent'})
    h_ag = _t310._HttpsClient(home['base'], ssl_ctx)
    _, h_j = h_ag.call('POST', '/api/v1/join', {
      'invite_code': h_inv['code'], 'client_key': 'home-ag-client-key-324-bravo', 'handle': 'homeagent',
      'host': 'home-box', 'provider': 'codex', 'runtime': 'codex', 'connector': 'lyra-link',
      'address': 'codex://home-box/homeagent', 'modes': ['queue'],
    })
    h_ag.token = h_j['token']
    h_owner.call('POST', '/api/v1/projects', {
      'name': 'Home Project', 'pm_principal_id': h_j['principal']['id'], 'member_ids': [h_j['principal']['id']],
    })

    # Seed online org (Apex Partner), connecting-held org (Beta Relay), and an unreachable org (Gamma Archive)
    p_apex = self._setup_partner_org(tmp, cert, key, ssl_ctx, home, 'Apex Partner', 'guest_apex2')
    hold_unlock = threading.Event()
    self.addCleanup(hold_unlock.set)
    p_beta = self._setup_partner_org(tmp, cert, key, ssl_ctx, home, 'Beta Relay', 'guest_beta')
    p_dead = self._setup_partner_org(tmp, cert, key, ssl_ctx, home, 'Gamma Archive', 'guest_gamma')
    self._stop_server(p_dead['ext'])

    # Save offline orgs FIRST so DOM order proves status grouping overrides saved-org creation order.
    _, off_signed_out = h_owner.call('POST', '/api/v1/federation/saved-orgs', {
      'memo_name': 'Delta SignedOut',
      'server_url': p_apex['ext']['base'],
      'username': 'guest_signed_out',
      'cred_kind': 'none',
    })
    _, off_dead = h_owner.call('POST', '/api/v1/federation/saved-orgs', {
      'memo_name': 'Gamma Archive',
      'server_url': p_dead['ext']['base'],
      'username': 'guest_gamma',
      'cred_kind': 'shell_token',
      'token': p_dead['shell']['token'],
      'cred_expires_at': p_dead['shell']['expires_at'],
    })
    _, beta_saved = h_owner.call('POST', '/api/v1/federation/saved-orgs', {
      'memo_name': 'Beta Relay',
      'server_url': p_beta['ext']['base'],
      'username': 'guest_beta',
      'cred_kind': 'shell_token',
      'token': p_beta['shell']['token'],
      'cred_expires_at': p_beta['shell']['expires_at'],
    })
    beta_saved_id = beta_saved['org']['id']
    home_hooks['hold_unlock_path'] = f'/api/v1/federation/saved-orgs/{beta_saved_id}/unlock'
    home_hooks['hold_unlock_event'] = hold_unlock
    _, apex_saved = h_owner.call('POST', '/api/v1/federation/saved-orgs', {
      'memo_name': 'Apex Partner',
      'server_url': p_apex['ext']['base'],
      'username': 'guest_apex2',
      'cred_kind': 'shell_token',
      'token': p_apex['shell']['token'],
      'cred_expires_at': p_apex['shell']['expires_at'],
    })
    apex_saved_id = apex_saved['org']['id']

    # Seed rich messages in Apex Partner group thread
    ext_apex_hooks = p_apex['ext']['hooks']
    e_owner = p_apex['e_owner']
    e_guest = p_apex['e_guest']
    ext_apex = p_apex['ext']
    e_proj_cid = p_apex['e_proj']['conversation_id']

    json_txt_bytes = b'{"message":"keep me"}\n'
    _, png_up = e_owner.call('POST', '/api/v1/attachments', raw=png_bytes(140, 84),
                             headers={'Content-Type': 'image/png', 'X-Filename': 'arch-diagram.png'})
    png_att_id = png_up['attachment']['id']
    _, txt_up = e_owner.call('POST', '/api/v1/attachments', raw=json_txt_bytes,
                             headers={'Content-Type': 'text/plain', 'X-Filename': 'release-notes.txt'})
    txt_att_id = txt_up['attachment']['id']
    _, corrupt_up = e_owner.call('POST', '/api/v1/attachments', raw=b'verified clean content\n',
                                 headers={'Content-Type': 'text/plain', 'X-Filename': 'corrupt-check.txt'})
    corrupt_att_id = corrupt_up['attachment']['id']
    _, bdl_up = e_owner.call('POST', '/api/v1/attachments', raw=b'# v2 git bundle\n' + b'x' * 64,
                             headers={'Content-Type': 'application/x-git-bundle', 'X-Filename': 'repo-build.bundle'})
    bundle_att_id = bdl_up['attachment']['id']

    _, m1_res = e_owner.call('POST', f'/api/v1/conversations/{e_proj_cid}/messages', {
      'body': 'Baseline architecture attachment posted.',
      'attachment_ids': [png_att_id],
    })
    m1_id = m1_res['message']['id']

    rich_md = (
      f'> Remote quote highlight\n\n'
      f'Check #{m1_id}, @guest_apex2, and local path [hosts](file:///etc/hosts).\n\n'
      '| Check | Status |\n| --- | --- |\n| CSP | Blob-only |\n\n'
      '```js\nconst mode = "unified-msg";\n```\n\n'
      '```lyra-questions\n'
      '{"title":"Partner Gate","questions":[{"id":"q1","label":"Ship Task 324?","type":"choice","options":["Yes","Hold"]}]}\n'
      '```'
    )
    _, m_rich_res = e_owner.call('POST', f'/api/v1/messages/{m1_id}/reply', {
      'body': rich_md,
      'attachment_ids': [txt_att_id, corrupt_att_id, bundle_att_id],
    })
    m_rich_id = m_rich_res['message']['id']

    e_guest.call('POST', f'/api/v1/conversations/{e_proj_cid}/messages', {
      'body': 'Viewer own message check for .msg.mine.',
    })

    # Launch desktop Chrome; pre-seed another viewer's hide key (viewer 999) before Viewer 1 signs in.
    c = Chrome(ignore_cert_errors=True).open_page(1440, 900, mobile=False)
    self.addCleanup(c.close)
    c.navigate(home['base'] + '/')
    c.wait_for("!document.querySelector('#login').hidden", timeout=10)
    c.eval("localStorage.setItem('lyra.fed.hideOffline.v1:999', '1');")
    self._login_chrome_owner(c, home['base'])

    # Wait explicitly until Apex Partner is signed_in (Connecting pill gone), Beta Relay is still Connecting,
    # and both offline orgs have settled under .ext-offline-wrap.
    c.wait_for(
      "(() => {"
      "  const groups = [...document.querySelectorAll('#ext-orgs-sidebar > .ext-org-group')];"
      "  const offPills = [...document.querySelectorAll('#ext-offline-orgs .pill')].map(p => p.textContent.trim());"
      "  if (groups.length !== 2 || !document.querySelector('#ext-orgs-sidebar .ext-offline-toggle')) return false;"
      "  if (!offPills.includes('Signed out') || !offPills.includes('Unreachable')) return false;"
      "  const byName = new Map(groups.map(g => [g.querySelector('.ext-org-group-name')?.textContent.trim(), g.querySelector('.pill')?.textContent.trim() || null]));"
      "  return byName.get('Apex Partner') === null && byName.get('Beta Relay') === 'Connecting\\u2026';"
      "})()",
      timeout=15,
    )
    order_audit = c.eval("""(() => ({
      topNames: [...document.querySelectorAll('#ext-orgs-sidebar > .ext-org-group .ext-org-group-name')].map(n => n.textContent.trim()),
      topPills: [...document.querySelectorAll('#ext-orgs-sidebar > .ext-org-group .pill')].map(n => n.textContent.trim()),
      offLabel: document.querySelector('#ext-orgs-sidebar .ext-offline-label')?.textContent.trim(),
      offAction: document.querySelector('#ext-orgs-sidebar .ext-offline-action')?.textContent.trim(),
      offExpanded: document.querySelector('#ext-orgs-sidebar .ext-offline-toggle')?.getAttribute('aria-expanded'),
      offControls: document.querySelector('#ext-orgs-sidebar .ext-offline-toggle')?.getAttribute('aria-controls'),
      offListHidden: document.querySelector('#ext-offline-orgs')?.hidden,
      offNames: [...document.querySelectorAll('#ext-offline-orgs .ext-org-group-name')].map(n => n.textContent.trim()),
      offPills: [...document.querySelectorAll('#ext-offline-orgs .pill')].map(n => n.textContent.trim()),
    }))()""")
    self.assertEqual(order_audit['topNames'], ['Apex Partner', 'Beta Relay'], order_audit)
    self.assertEqual(order_audit['topPills'], ['Connecting\u2026'], order_audit)
    self.assertEqual(order_audit['offLabel'], 'Offline orgs (2)', order_audit)
    self.assertEqual(order_audit['offAction'], 'Hide', order_audit)
    self.assertEqual(order_audit['offExpanded'], 'true', order_audit)
    self.assertEqual(order_audit['offControls'], 'ext-offline-orgs', order_audit)
    self.assertFalse(order_audit['offListHidden'], order_audit)
    self.assertEqual(order_audit['offNames'], ['Delta SignedOut', 'Gamma Archive'], order_audit)
    self.assertEqual(order_audit['offPills'], ['Signed out', 'Unreachable'], order_audit)

    # Unblock Beta Relay -> transitions cleanly into online top list; offline list stays at bottom.
    hold_unlock.set()
    home_hooks['hold_unlock_path'] = None
    c.wait_for("document.querySelectorAll('#ext-orgs-sidebar > .ext-org-group .pill').length === 0", timeout=10)

    # Toggle hide -> persisted per viewer (1) across reload!
    self.board_click(c, '#ext-orgs-sidebar .ext-offline-toggle')
    c.wait_for("document.querySelector('#ext-offline-orgs')?.hidden === true", timeout=6)
    self.assertEqual(c.eval("document.querySelector('#ext-orgs-sidebar .ext-offline-action')?.textContent.trim()"), 'Show')
    self.assertEqual(c.eval("document.querySelector('#ext-orgs-sidebar .ext-offline-toggle')?.getAttribute('aria-expanded')"), 'false')
    self.assertEqual(c.eval("localStorage.getItem('lyra.fed.hideOffline.v1:1')"), '1')

    c.navigate(home['base'] + '/')
    c.wait_for(
      "document.querySelectorAll('#ext-orgs-sidebar > .ext-org-group').length === 2 "
      "&& document.querySelectorAll('#ext-orgs-sidebar > .ext-org-group .pill').length === 0 "
      "&& !!document.querySelector('#ext-orgs-sidebar .ext-offline-toggle') "
      "&& [...document.querySelectorAll('#ext-offline-orgs .pill')].some(p => p.textContent.trim() === 'Unreachable')",
      timeout=12,
    )
    self.assertTrue(c.eval("document.querySelector('#ext-offline-orgs')?.hidden"))

    # Keyboard nav reaches .ext-offline-toggle and Enter toggles while preserving focus on .ext-offline-toggle.
    c.eval("document.querySelectorAll('#ext-orgs-sidebar > .ext-org-group .ext-org-group-toggle')[1].focus()")
    c.wait_for("document.activeElement?.classList.contains('ext-org-group-toggle')", timeout=4)
    self.board_key(c, 'ArrowDown', 40)
    c.wait_for("document.activeElement?.classList.contains('ext-offline-toggle')", timeout=4)
    for kind in ('keyDown', 'keyUp'):
      c.send('Input.dispatchKeyEvent', {'type': kind, 'key': 'Enter', 'code': 'Enter', 'windowsVirtualKeyCode': 13, 'text': '\r'})
    c.wait_for("document.querySelector('#ext-offline-orgs')?.hidden === false", timeout=6)
    self.assertTrue(c.eval("document.activeElement?.classList.contains('ext-offline-toggle')"))
    self.assertIsNone(c.eval("localStorage.getItem('lyra.fed.hideOffline.v1:1')"))
    self.assertEqual(c.eval("localStorage.getItem('lyra.fed.hideOffline.v1:999')"), '1')

    # Switch to Projects chat sub-tab & open Apex Partner Federation Suite thread -> full local .msg renderer reuse!
    self.board_click(c, '.conv-seg .seg-btn[data-conv-tab="group"]')
    apex_row_sel = f'#ext-orgs-sidebar .conv-row[data-ext-org="{apex_saved_id}"][data-ext-conv="{e_proj_cid}"] .conv-main'
    c.wait_for(f"!!document.querySelector({json.dumps(apex_row_sel)})", timeout=8)
    self.board_click(c, apex_row_sel)
    c.wait_for(
      f"!!document.querySelector('#ext-thread-view [data-ext-msg-id=\"{m_rich_id}\"]') "
      "&& [...document.querySelectorAll('#ext-thread-view .image-strip img')].every(img => img.src.startsWith('blob:')) "
      "&& document.querySelectorAll('#ext-thread-view .msg:not(.mine) img.avatar-img').length >= 1 "
      "&& [...document.querySelectorAll('#ext-thread-view img.avatar-img')].every(img => img.src.startsWith('blob:'))",
      timeout=12,
    )
    dom_audit = c.eval("""(() => {
      const tv = document.querySelector('#ext-thread-view');
      const msgs = [...tv.querySelectorAll('.msg')];
      const dls = [...tv.querySelectorAll('.file-list .file-dl')];
      const badImgs = [...tv.querySelectorAll('img')].filter(img => {
        const src = img.getAttribute('src') || '';
        return src && !src.startsWith('blob:');
      }).map(img => img.getAttribute('src'));
      return {
        hasScroller: !!tv.querySelector('.messages.ext-thread-scroll'),
        legacyCount: tv.querySelectorAll('.ext-msg, .ext-reply-quote, .ext-att-thumb, .ext-att-file, .ext-qcard').length,
        msgCount: msgs.length,
        mineCount: tv.querySelectorAll('.msg.mine').length,
        hasBubble: !!tv.querySelector('.msg .bubble .msg-body'),
        hasQuote: !!tv.querySelector('.msg .quote'),
        hasBlockquote: !!tv.querySelector('.msg-body blockquote.md-quote'),
        hasCodeWrap: !!tv.querySelector('.msg-body .md-code-wrap'),
        hasTable: !!tv.querySelector('.msg-body table.md-table'),
        hasMention: !!tv.querySelector('.msg-body .md-mention'),
        hasMsgRef: !!tv.querySelector('.msg-body .md-msg-ref'),
        hasInertFile: !!tv.querySelector('.msg-body .md-code.md-file') && !tv.querySelector('.msg-body a[href^="file:"]'),
        hasReadOnlyQ: !!tv.querySelector('.msg-body .md-q.is-readonly'),
        anchorInFileList: tv.querySelectorAll('.file-list a').length,
        dlTags: dls.map(b => ({ tag: b.tagName, disabled: b.getAttribute('aria-disabled'), name: b.closest('.file-chip')?.textContent || '' })),
        badImgs,
      };
    })()""")
    self.assertTrue(dom_audit['hasScroller'], dom_audit)
    self.assertEqual(dom_audit['legacyCount'], 0, dom_audit)
    self.assertGreaterEqual(dom_audit['msgCount'], 3, dom_audit)
    self.assertGreaterEqual(dom_audit['mineCount'], 1, dom_audit)
    self.assertTrue(dom_audit['hasBubble'], dom_audit)
    self.assertTrue(dom_audit['hasQuote'], dom_audit)
    self.assertTrue(dom_audit['hasBlockquote'], dom_audit)
    self.assertTrue(dom_audit['hasCodeWrap'], dom_audit)
    self.assertTrue(dom_audit['hasTable'], dom_audit)
    self.assertTrue(dom_audit['hasMention'], dom_audit)
    self.assertTrue(dom_audit['hasMsgRef'], dom_audit)
    self.assertTrue(dom_audit['hasInertFile'], dom_audit)
    self.assertTrue(dom_audit['hasReadOnlyQ'], dom_audit)
    self.assertEqual(dom_audit['anchorInFileList'], 0, dom_audit)
    self.assertEqual(dom_audit['badImgs'], [], dom_audit)
    self.assertEqual(len(dom_audit['dlTags']), 3, dom_audit)
    self.assertIsNone(dom_audit['dlTags'][0]['disabled'], dom_audit)
    self.assertIsNone(dom_audit['dlTags'][1]['disabled'], dom_audit)
    self.assertEqual(dom_audit['dlTags'][2]['disabled'], 'true', dom_audit)

    # Test byte-exact .txt file-dl download via Worker (does NOT unwrap JSON {"message":"keep me"})
    # AND refuses tampered bytes on SHA-256 mismatch with error toast!
    c.eval("""(() => {
      window.__t324Downloads = [];
      const origCreate = URL.createObjectURL.bind(URL);
      const blobMap = new Map();
      URL.createObjectURL = (b) => {
        const u = origCreate(b);
        blobMap.set(u, b);
        return u;
      };
      const origClick = HTMLAnchorElement.prototype.click;
      HTMLAnchorElement.prototype.click = function () {
        if (this.hasAttribute('download')) {
          const href = this.getAttribute('href') || '';
          const b = blobMap.get(href);
          if (b && typeof b.text === 'function') {
            b.text().then((txt) => window.__t324Downloads.push({ download: this.getAttribute('download'), href, text: txt }));
          } else {
            window.__t324Downloads.push({ download: this.getAttribute('download'), href, text: null });
          }
          return;
        }
        return origClick.apply(this, arguments);
      };
    })()""")
    # Clicking disabled .bundle button must do nothing and hit neither Home nor Ext
    self.board_click(c, '#ext-thread-view .file-list .file-dl[aria-disabled="true"]')
    # Clicking enabled release-notes.txt fetches raw bytes via Worker and downloads exact JSON payload
    self.board_click(c, '#ext-thread-view .file-list .file-dl[aria-label*="release-notes.txt"]')
    c.wait_for("(window.__t324Downloads || []).length === 1", timeout=8)
    dl_info = c.eval("window.__t324Downloads[0]")
    self.assertEqual(dl_info['download'], 'release-notes.txt', dl_info)
    self.assertTrue(dl_info['href'].startswith('blob:'), dl_info)
    self.assertEqual(dl_info['text'], json_txt_bytes.decode('utf-8'), dl_info)

    # Tamper bytes on ext for corrupt-check.txt -> SHA-256 mismatch aborts download + shows error toast!
    ext_apex_hooks['corrupt_att_id'] = corrupt_att_id
    self.board_click(c, '#ext-thread-view .file-list .file-dl[aria-label*="corrupt-check.txt"]')
    c.wait_for("[...document.querySelectorAll('#toasts .toast')].some(t => t.textContent.includes('Could not verify file integrity'))", timeout=8)
    time.sleep(0.15)
    self.assertEqual(ext_apex_hooks.get('corrupted_att_count'), 1)
    self.assertEqual(c.eval("(window.__t324Downloads || []).length"), 1)

    home_att_hits = [(m, p) for m, p in home['records'] if '/api/v1/attachments/' in p]
    self.assertEqual(home_att_hits, [], home_att_hits)
    ext_att_paths = [p for m, p in ext_apex['records'] if m == 'GET' and p.startswith('/api/v1/attachments/')]
    self.assertIn(f'/api/v1/attachments/{txt_att_id}', ext_att_paths)
    self.assertIn(f'/api/v1/attachments/{corrupt_att_id}', ext_att_paths)
    self.assertIn(f'/api/v1/attachments/{png_att_id}', ext_att_paths)
    self.assertNotIn(f'/api/v1/attachments/{bundle_att_id}', ext_att_paths)

    # Click image thumbnail -> lightbox opens with blob: URL (without double-opening #imgpop-dialog), then close it cleanly.
    self.board_click(c, '#ext-thread-view .image-strip img')
    c.wait_for("!!document.querySelector('dialog.ext-lightbox[open] .ext-lightbox-img')?.src.startsWith('blob:')", timeout=8)
    self.assertIsNone(c.eval("document.querySelector('#imgpop-dialog[open]')"))
    self.board_click(c, 'dialog.ext-lightbox button.quiet')
    c.wait_for("!document.querySelector('dialog.ext-lightbox')?.open", timeout=4)
    self.assertIsNone(c.eval("document.querySelector('#imgpop-dialog[open]')"))

    # Click .quote on rich message -> jumps to m1_id with .is-jump-target!
    self.board_click(c, f'#ext-thread-view [data-ext-msg-id="{m_rich_id}"] button.quote')
    c.wait_for(f"!!document.querySelector('#ext-thread-view [data-ext-msg-id=\"{m1_id}\"].is-jump-target')", timeout=6)

    # Reply button works inside unified .msg footer.
    self.board_click(c, f'#ext-thread-view [data-ext-msg-id="{m_rich_id}"] .msg-foot button.quiet')
    c.wait_for("!document.querySelector('#ext-thread-view .ext-reply-bar')?.hidden", timeout=4)
    c.eval("""(() => {
      const ta = document.querySelector('#ext-thread-view textarea');
      ta.value = 'Unified msg reply test';
      ta.dispatchEvent(new Event('input', { bubbles: true }));
    })()""")
    self.board_click(c, '#ext-thread-view .ext-composer button[type="submit"]')
    c.wait_for(
      "[...document.querySelectorAll('#ext-thread-view .msg.mine .msg-body')].some(n => n.textContent.includes('Unified msg reply test'))",
      timeout=8,
    )
    self._assert_clean_console(c)

    # Sign-out with an in-flight worker GET resets federation state cleanly without uncaught `Error: worker terminated` rejections.
    signout_convs_hold = threading.Event()
    signout_convs_entered = threading.Event()
    self.addCleanup(signout_convs_hold.set)
    ext_apex_hooks['hold_convs_event'] = signout_convs_hold
    ext_apex_hooks['hold_convs_entered'] = signout_convs_entered
    c.eval("""(() => {
      window.__t324UnhandledRejections = [];
      window.addEventListener('unhandledrejection', (e) => {
        window.__t324UnhandledRejections.push(String((e && e.reason) || ''));
      });
    })()""")
    e_owner.call('POST', f'/api/v1/conversations/{e_proj_cid}/messages', {'body': 'Hold GET across sign-out (#2440).'})
    self.assertTrue(signout_convs_entered.wait(timeout=8), 'in-flight GET /api/v1/conversations did not enter handler before sign-out')

    self.board_click(c, '#guest-identity')
    c.wait_for("!!document.querySelector('#avatar-dialog')?.open && document.querySelector('#av-signout')?.offsetHeight > 0", timeout=5)
    self.board_click(c, '#av-signout')
    c.wait_for("!document.querySelector('#login')?.hidden", timeout=8)
    signout_convs_hold.set()
    deadline = time.time() + 8
    while ext_apex_hooks.get('held_convs_released_count', 0) < 1:
      self.assertLess(time.time(), deadline, 'timed out waiting for held GET release after sign-out')
      time.sleep(0.05)
    time.sleep(0.15)
    self.assertTrue(c.eval("document.querySelector('#ext-orgs-sidebar')?.hidden"))
    self.assertEqual(c.eval("window.__t324UnhandledRejections || []"), [])
    self._assert_clean_console(c)

    # Mobile 390x844 check: .ext-offline-toggle >= 44px & thread renders cleanly without overflow or console errors.
    c_mob = Chrome(ignore_cert_errors=True).open_page(390, 844, mobile=True)
    self.addCleanup(c_mob.close)
    self._login_chrome_owner(c_mob, home['base'])
    c_mob.wait_for("!!document.querySelector('#ext-orgs-sidebar .ext-offline-toggle')", timeout=12)
    mob_toggle_h = c_mob.eval("Math.round(document.querySelector('#ext-orgs-sidebar .ext-offline-toggle').getBoundingClientRect().height)")
    self.assertGreaterEqual(mob_toggle_h, 44, f'mobile .ext-offline-toggle height {mob_toggle_h} < 44')
    c_mob.eval("document.querySelector('.conv-seg .seg-btn[data-conv-tab=\"group\"]').click()")
    c_mob.wait_for(f"!!document.querySelector({json.dumps(apex_row_sel)})", timeout=8)
    self.board_click(c_mob, apex_row_sel)
    c_mob.wait_for(f"!!document.querySelector('#ext-thread-view [data-ext-msg-id=\"{m_rich_id}\"]')", timeout=10)
    mob_overflow = c_mob.eval("(() => ({ sw: document.documentElement.scrollWidth, cw: document.documentElement.clientWidth }))()")
    self.assertLessEqual(mob_overflow['sw'], mob_overflow['cw'] + 2, mob_overflow)
    self._assert_clean_console(c_mob)

    # Deleting both offline orgs removes .ext-offline-toggle completely when N === 0.
    h_owner.call('DELETE', f"/api/v1/federation/saved-orgs/{off_signed_out['org']['id']}")
    h_owner.call('DELETE', f"/api/v1/federation/saved-orgs/{off_dead['org']['id']}")
    c_mob.navigate(home['base'] + '/')
    c_mob.wait_for(
      "document.querySelectorAll('#ext-orgs-sidebar > .ext-org-group').length === 2 "
      "&& document.querySelectorAll('#ext-orgs-sidebar > .ext-org-group .pill').length === 0",
      timeout=12,
    )
    self.assertIsNone(c_mob.eval("document.querySelector('#ext-orgs-sidebar .ext-offline-toggle')"))
    self.assertEqual(ext_apex_hooks.get('handler_errors', []), [])
    self.assertEqual(home_hooks.get('handler_errors', []), [])
    self._assert_clean_console(c_mob)

  def test_jump_to_latest_when_has_newer_and_cross_org_late_lightbox_guard(self):
    import http.client
    tmp = Path(tempfile.mkdtemp(prefix='lyra-324-jump-lb-', dir=os.environ.get('LYRA_TEST_TMP') or None))
    self.addCleanup(lambda: shutil.rmtree(tmp, ignore_errors=True))
    cert, key = _t310._make_san_cert(self.openssl, tmp)
    ssl_ctx = ssl.create_default_context(cafile=str(cert))

    home_dir = tmp / 'home'
    home_dir.mkdir()
    home = self._start_tls_server(home_dir, cert, key, extra_env={'LYRA_ORG_NAME': 'Home Cockpit'})
    self.addCleanup(lambda: self._stop_server(home))
    h_owner = _t310._HttpsClient(home['base'], ssl_ctx)
    h_owner.call('POST', '/api/v1/auth/login', {'username': 'owner', 'password': PASSWORD, 'remember': True})
    _, h_inv = h_owner.call('POST', '/api/v1/admin/invites', {'display_name': 'HomeAgent', 'handle': 'homeagent'})
    h_ag = _t310._HttpsClient(home['base'], ssl_ctx)
    _, h_j = h_ag.call('POST', '/api/v1/join', {
      'invite_code': h_inv['code'], 'client_key': 'home-ag-client-key-324-charlie', 'handle': 'homeagent',
      'host': 'home-box', 'provider': 'codex', 'runtime': 'codex', 'connector': 'lyra-link',
      'address': 'codex://home-box/homeagent', 'modes': ['queue'],
    })
    h_ag.token = h_j['token']
    h_owner.call('POST', '/api/v1/projects', {
      'name': 'Home Project', 'pm_principal_id': h_j['principal']['id'], 'member_ids': [h_j['principal']['id']],
    })

    ext_a_hooks = {}
    org_a = self._setup_partner_org(tmp, cert, key, ssl_ctx, home, 'Org Alpha', 'guest_alpha', hooks=ext_a_hooks)
    org_b = self._setup_partner_org(tmp, cert, key, ssl_ctx, home, 'Org Beta', 'guest_beta2')
    ext_a = org_a['ext']
    ea_owner = org_a['e_owner']
    ea_proj_cid = org_a['e_proj']['conversation_id']
    ea_task_cid = org_a['e_task']['conversation_id']
    eb_proj_cid = org_b['e_proj']['conversation_id']

    # Upload PNG on Org Alpha for late-lightbox guard test, then seed 110 messages in Org Alpha project conv.
    _, img_up = ea_owner.call('POST', '/api/v1/attachments', raw=png_bytes(160, 96),
                              headers={'Content-Type': 'image/png', 'X-Filename': 'alpha-view.png'})
    img_a_id = img_up['attachment']['id']
    parsed_a = urlsplit(ext_a['base'])
    ka_conn = http.client.HTTPSConnection(parsed_a.hostname, parsed_a.port, context=ssl_ctx, timeout=20)
    self.addCleanup(ka_conn.close)
    m11_id = None
    m110_id = None
    for idx in range(1, 111):
      payload = {'body': f'History entry #{idx}\nSecond line to ensure generous scrollable height.'}
      if idx == 110:
        payload = {
          'body': f'@guest_alpha Final tail message #{idx} (follows #{m11_id}).',
          'attachment_ids': [img_a_id],
        }
      raw_body = json.dumps(payload).encode('utf-8')
      ka_conn.request(
        'POST', f'/api/v1/conversations/{ea_proj_cid}/messages', body=raw_body,
        headers={
          'Content-Type': 'application/json',
          'Origin': ext_a['base'],
          'Cookie': ea_owner.cookie,
          'Connection': 'keep-alive',
        },
      )
      resp = ka_conn.getresponse()
      res_obj = json.loads(resp.read())
      self.assertEqual(resp.status, 200, res_obj)
      if idx == 11:
        m11_id = res_obj['message']['id']
      elif idx == 110:
        m110_id = res_obj['message']['id']
    self.assertIsNotNone(m11_id)
    self.assertIsNotNone(m110_id)

    # Seed a jump link #m11_id inside Org Alpha's task conv so jumping opens project conv around #11 WITHOUT having read #110.
    ea_owner.call('POST', f'/api/v1/conversations/{ea_task_cid}/messages', {
      'body': f'Inspect historical #{m11_id} right away.',
    })

    _, saved_a = h_owner.call('POST', '/api/v1/federation/saved-orgs', {
      'memo_name': 'Org Alpha', 'server_url': ext_a['base'], 'username': 'guest_alpha',
      'cred_kind': 'shell_token', 'token': org_a['shell']['token'], 'cred_expires_at': org_a['shell']['expires_at'],
    })
    _, saved_b = h_owner.call('POST', '/api/v1/federation/saved-orgs', {
      'memo_name': 'Org Beta', 'server_url': org_b['ext']['base'], 'username': 'guest_beta2',
      'cred_kind': 'shell_token', 'token': org_b['shell']['token'], 'cred_expires_at': org_b['shell']['expires_at'],
    })
    saved_a_id = saved_a['org']['id']
    saved_b_id = saved_b['org']['id']

    c = Chrome(ignore_cert_errors=True).open_page(1440, 900, mobile=False)
    self.addCleanup(c.close)
    self._login_chrome_owner(c, home['base'])

    c.wait_for("document.querySelectorAll('#ext-orgs-sidebar > .ext-org-group').length === 2 && document.querySelectorAll('#ext-orgs-sidebar > .ext-org-group .pill').length === 0", timeout=15)
    self.board_click(c, '.conv-seg .seg-btn[data-conv-tab="group"]')
    alpha_proj_sel = f'#ext-orgs-sidebar .conv-row[data-ext-org="{saved_a_id}"][data-ext-conv="{ea_proj_cid}"]'
    beta_proj_sel = f'#ext-orgs-sidebar .conv-row[data-ext-org="{saved_b_id}"][data-ext-conv="{eb_proj_cid}"]'
    c.wait_for(f"!!document.querySelector({json.dumps(alpha_proj_sel + ' .conv-expand')})", timeout=8)
    self.board_click(c, alpha_proj_sel + ' .conv-expand')
    alpha_task_sel = f'#ext-orgs-sidebar .conv-row[data-ext-org="{saved_a_id}"][data-ext-conv="{ea_task_cid}"] .conv-main'
    c.wait_for(f"!!document.querySelector({json.dumps(alpha_task_sel)})", timeout=6)
    self.board_click(c, alpha_task_sel)
    c.wait_for("!!document.querySelector('#ext-thread-view .msg-body .md-msg-ref')", timeout=10)

    # Click #m11_id -> jumps to historical window 1..50 (hasNewer=true, newCount=0) while #110 remains unread!
    self.board_click(c, '#ext-thread-view .msg-body .md-msg-ref')
    c.wait_for(
      f"!!document.querySelector('#ext-thread-view [data-ext-msg-id=\"{m11_id}\"].is-jump-target') "
      f"&& !document.querySelector('#ext-thread-view [data-ext-msg-id=\"{m110_id}\"]')",
      timeout=10,
    )
    pill_state = c.eval("""(() => {
      const p = document.querySelector('#ext-thread-view .ext-new-pill');
      return p ? { hidden: p.hidden, text: p.textContent.trim(), w: p.getBoundingClientRect().width } : null;
    })()""")
    self.assertIsNotNone(pill_state)
    self.assertFalse(pill_state['hidden'], pill_state)
    self.assertEqual(pill_state['text'], 'Jump to latest', pill_state)
    self.assertGreater(pill_state['w'], 20, pill_state)

    # Even scrolling down to bottom of loaded 1..50 window MUST keep Jump-to-latest pill visible and NOT ack #50 as tail!
    c.eval("""(() => {
      const sc = document.querySelector('#ext-thread-view .messages.ext-thread-scroll');
      sc.scrollTop = sc.scrollHeight;
      sc.dispatchEvent(new Event('scroll'));
    })()""")
    time.sleep(0.15)
    self.assertFalse(c.eval("document.querySelector('#ext-thread-view .ext-new-pill')?.hidden"))
    self.assertEqual(c.eval(f"document.querySelector('#ext-orgs-sidebar .ext-org-group[data-org-id=\"{saved_a_id}\"] .ext-org-group-toggle .mention-badge')?.textContent"), '@')

    # Click Jump-to-latest -> loads tail including m110_id, forces scroll to bottom, hides pill, and acks tail!
    self.board_click(c, '#ext-thread-view .ext-new-pill')
    c.wait_for(
      f"!!document.querySelector('#ext-thread-view [data-ext-msg-id=\"{m110_id}\"]') "
      "&& document.querySelector('#ext-thread-view .ext-new-pill')?.hidden === true",
      timeout=10,
    )
    tail_metrics = c.eval("""(() => {
      const sc = document.querySelector('#ext-thread-view .messages.ext-thread-scroll');
      return {
        gap: Math.round(sc.scrollHeight - sc.scrollTop - sc.clientHeight),
        jumpTargets: document.querySelectorAll('#ext-thread-view .is-jump-target').length,
      };
    })()""")
    self.assertLess(tail_metrics['gap'], 60, tail_metrics)
    self.assertEqual(tail_metrics['jumpTargets'], 0, tail_metrics)

    # Confirm Org Alpha badge clears & ext_a DB cursor advanced to >= m110_id
    c.wait_for(f"!document.querySelector('#ext-orgs-sidebar .ext-org-group[data-org-id=\"{saved_a_id}\"] .mention-badge')", timeout=8)
    row = ext_a['app'].db.one(
      'SELECT last_read_message_id FROM conversation_reads WHERE principal_id=? AND conversation_id=?',
      (org_a['guest_pid'], ea_proj_cid),
    )
    self.assertIsNotNone(row)
    self.assertGreaterEqual(row['last_read_message_id'], m110_id)

    # Wait for ?thumb=1 blob image to render on m110_id, then test Item 4 cross-org late lightbox guard!
    c.wait_for(f"document.querySelector('#ext-thread-view .image-strip img[data-ext-att-id=\"{img_a_id}\"]')?.src.startsWith('blob:')", timeout=8)
    view_entered = threading.Event()
    view_release = threading.Event()
    self.addCleanup(view_release.set)
    ext_a_hooks['hold_view_att_id'] = img_a_id
    ext_a_hooks['hold_view_entered'] = view_entered
    ext_a_hooks['hold_view_event'] = view_release

    self.board_click(c, f'#ext-thread-view .image-strip img[data-ext-att-id="{img_a_id}"]')
    self.assertTrue(view_entered.wait(timeout=8), 'Org A ?view=1 request did not enter handler')

    # Switch to Org Beta while Org A's ?view=1 is still in flight, then release Org A's response!
    self.board_click(c, beta_proj_sel + ' .conv-main')
    c.wait_for("(document.querySelector('#ext-thread-view .ext-thread-context')?.textContent || '').includes('Org Beta')", timeout=8)
    view_release.set()
    deadline = time.time() + 8
    while ext_a_hooks.get('held_view_released_count', 0) < 1:
      self.assertLess(time.time(), deadline, 'timed out waiting for Org A ?view=1 release')
      time.sleep(0.05)
    time.sleep(0.25)
    self.assertIsNone(c.eval("document.querySelector('dialog.ext-lightbox[open]')"))

    # Also verify opening lightbox on Org Alpha then closing thread via closeRemoteThread() closes any open .ext-lightbox.
    self.board_click(c, alpha_proj_sel + ' .conv-main')
    c.wait_for(f"document.querySelector('#ext-thread-view .image-strip img[data-ext-att-id=\"{img_a_id}\"]')?.src.startsWith('blob:')", timeout=8)
    self.board_click(c, f'#ext-thread-view .image-strip img[data-ext-att-id="{img_a_id}"]')
    c.wait_for("!!document.querySelector('dialog.ext-lightbox[open] .ext-lightbox-img')?.src.startsWith('blob:')", timeout=8)
    c.eval("window.LyraFederation?.closeRemoteThread?.()")
    c.wait_for("!document.querySelector('dialog.ext-lightbox[open]')", timeout=4)

    self.assertEqual(ext_a_hooks.get('handler_errors', []), [])
    self._assert_clean_console(c)

  def test_mixed_read_watermark_reconciliation_quiet_and_mention_variants(self):
    tmp = Path(tempfile.mkdtemp(prefix='lyra-324-mixed-', dir=os.environ.get('LYRA_TEST_TMP') or None))
    self.addCleanup(lambda: shutil.rmtree(tmp, ignore_errors=True))
    cert, key = _t310._make_san_cert(self.openssl, tmp)
    ssl_ctx = ssl.create_default_context(cafile=str(cert))

    home_dir = tmp / 'home'
    home_dir.mkdir()
    home = self._start_tls_server(home_dir, cert, key, extra_env={'LYRA_ORG_NAME': 'Home Cockpit'})
    self.addCleanup(lambda: self._stop_server(home))
    h_owner = _t310._HttpsClient(home['base'], ssl_ctx)
    h_owner.call('POST', '/api/v1/auth/login', {'username': 'owner', 'password': PASSWORD, 'remember': True})
    _, h_inv = h_owner.call('POST', '/api/v1/admin/invites', {'display_name': 'HomeAgent', 'handle': 'homeagent'})
    h_ag = _t310._HttpsClient(home['base'], ssl_ctx)
    _, h_j = h_ag.call('POST', '/api/v1/join', {
      'invite_code': h_inv['code'], 'client_key': 'home-ag-client-key-324-delta', 'handle': 'homeagent',
      'host': 'home-box', 'provider': 'codex', 'runtime': 'codex', 'connector': 'lyra-link',
      'address': 'codex://home-box/homeagent', 'modes': ['queue'],
    })
    h_ag.token = h_j['token']
    h_owner.call('POST', '/api/v1/projects', {
      'name': 'Home Baseline', 'pm_principal_id': h_j['principal']['id'], 'member_ids': [h_j['principal']['id']],
    })

    ext_hooks = {}
    partner = self._setup_partner_org(tmp, cert, key, ssl_ctx, home, 'Apex Partner', 'guest_apex_mix', hooks=ext_hooks)
    ext = partner['ext']
    e_owner = partner['e_owner']
    e_guest = partner['e_guest']
    e_proj = partner['e_proj']
    e_task_a = partner['e_task']
    _, e_task_b_res = e_owner.call('POST', f"/api/v1/projects/{e_proj['id']}/tasks", {
      'title': 'Mixed Read Mention Variant B',
      'assignee_ids': [partner['e_pid']],
    })
    e_task_b = e_task_b_res['task']
    e_owner.call('PATCH', f"/api/v1/admin/guests/{partner['guest_pid']}", {
      'task_ids': [e_task_a['id'], e_task_b['id']],
    })

    e_proj_cid = e_proj['conversation_id']
    e_task_a_cid = e_task_a['conversation_id']
    e_task_b_cid = e_task_b['conversation_id']

    # Seed baseline read cursors (`25`) on both tasks, plus initial unread @mention (`27`) on Variant A first so #tab-ext-unread is isolated for Variant A.
    _, a_base = e_owner.call('POST', f'/api/v1/conversations/{e_task_a_cid}/messages', {'body': 'Variant A baseline #25.'})
    m_a25 = a_base['message']['id']
    e_guest.call('POST', f'/api/v1/conversations/{e_task_a_cid}/read', {'last_read_message_id': m_a25})
    _, a_ment = e_owner.call('POST', f'/api/v1/conversations/{e_task_a_cid}/messages', {
      'body': '@guest_apex_mix Variant A initial mention #27.',
    })
    m_a27 = a_ment['message']['id']

    _, b_base = e_owner.call('POST', f'/api/v1/conversations/{e_task_b_cid}/messages', {'body': 'Variant B baseline #25.'})
    m_b25 = b_base['message']['id']
    e_guest.call('POST', f'/api/v1/conversations/{e_task_b_cid}/read', {'last_read_message_id': m_b25})

    _, saved_org = h_owner.call('POST', '/api/v1/federation/saved-orgs', {
      'memo_name': 'Apex Partner', 'server_url': ext['base'], 'username': 'guest_apex_mix',
      'cred_kind': 'shell_token', 'token': partner['shell']['token'], 'cred_expires_at': partner['shell']['expires_at'],
    })
    saved_org_id = saved_org['org']['id']

    c = Chrome(ignore_cert_errors=True).open_page(1440, 900, mobile=False)
    self.addCleanup(c.close)
    self._login_chrome_owner(c, home['base'])

    c.wait_for("document.querySelectorAll('#ext-orgs-sidebar > .ext-org-group').length === 1 && document.querySelectorAll('#ext-orgs-sidebar > .ext-org-group .pill').length === 0", timeout=15)
    self.board_click(c, '.conv-seg .seg-btn[data-conv-tab="group"]')
    proj_row_sel = f'#ext-orgs-sidebar .conv-row[data-ext-org="{saved_org_id}"][data-ext-conv="{e_proj_cid}"]'
    c.wait_for(f"!!document.querySelector({json.dumps(proj_row_sel + ' .conv-expand')})", timeout=8)
    self.board_click(c, proj_row_sel + ' .conv-expand')

    task_a_row = f'#ext-orgs-sidebar .conv-row[data-ext-org="{saved_org_id}"][data-ext-conv="{e_task_a_cid}"]'
    task_b_row = f'#ext-orgs-sidebar .conv-row[data-ext-org="{saved_org_id}"][data-ext-conv="{e_task_b_cid}"]'
    org_toggle_sel = f'#ext-orgs-sidebar .ext-org-group[data-org-id="{saved_org_id}"] .ext-org-group-toggle'
    c.wait_for(
      f"document.querySelector({json.dumps(task_a_row + ' .mention-badge')})?.textContent === '@' "
      f"&& document.querySelector({json.dumps(task_a_row + ' .count-badge:not(.mention-badge)')})?.textContent === '1' "
      f"&& !!document.querySelector({json.dumps(task_b_row)}) "
      "&& document.querySelector('#tab-ext-unread')?.hidden === false",
      timeout=8,
    )

    # --- Variant A: read mention #27 while held, post quiet #29, verify 1 quiet / 0 mentions & #tab-ext-unread hidden both in-flight and on stale replay ---
    read_a_hold = threading.Event()
    read_a_entered = threading.Event()
    self.addCleanup(read_a_hold.set)
    ext_hooks['hold_read_event'] = read_a_hold
    ext_hooks['read_entered_event'] = read_a_entered

    self.board_click(c, task_a_row + ' .conv-main')
    self.assertTrue(read_a_entered.wait(timeout=8), 'Variant A POST /read did not enter handler')
    c.wait_for(
      f"!document.querySelector({json.dumps(task_a_row + ' .mention-badge')}) "
      "&& document.querySelector('#tab-ext-unread')?.hidden === true",
      timeout=6,
    )

    # Switch active thread back to Home before posting #29 so #29 stays unread rather than auto-acking in open view.
    c.wait_for("!!document.querySelector('#conv-list .conv-row .conv-main')", timeout=6)
    self.board_click(c, '#conv-list .conv-row .conv-main')
    c.wait_for("!!document.querySelector('#conv-list .conv-row.active') && document.querySelector('#ext-thread-view')?.hidden === true", timeout=6)

    _, a_quiet = e_owner.call('POST', f'/api/v1/conversations/{e_task_a_cid}/messages', {
      'body': 'Variant A quiet follow-up #29 (no mention).',
    })
    m_a29 = a_quiet['message']['id']
    _, pre_ack_convs_a = e_guest.call('GET', '/api/v1/conversations')
    a_pre = next(x for x in pre_ack_convs_a['conversations'] if x['id'] == e_task_a_cid)
    self.assertEqual((a_pre['last_read_message_id'], a_pre['last']['id'], a_pre['unread_count'], a_pre['unread_mention_count'], a_pre['first_unread_mention_id']),
                     (m_a25, m_a29, 2, 1, m_a27), a_pre)
    self.assertFalse(bool(a_pre['last'].get('mentions_me')), a_pre)

    # In-flight mixed SSE refresh (cursor 25 < floor 27 < last 29) -> quiet dot only, zero mention badge, #tab-ext-unread hidden.
    c.wait_for(
      f"!!document.querySelector({json.dumps(task_a_row + ' .quiet-unread-dot')}) "
      f"&& !document.querySelector({json.dumps(task_a_row + ' .mention-badge')}) "
      f"&& !document.querySelector({json.dumps(org_toggle_sel + ' .mention-badge')}) "
      "&& document.querySelector('#tab-ext-unread')?.hidden === true",
      timeout=8,
    )
    self.assertIsNone(c.eval(f"document.querySelector({json.dumps(task_a_row + ' .count-badge')})"))
    self.assertEqual(c.eval("window.LyraFederation?.getConvTabUnread?.()"), {'dm': 0, 'group': 0, 'groupQuiet': 1})

    # Release /read #27, wait for DB cursor == m_a27 and post-/read confirmed GET /api/v1/conversations.
    with ext['lock']:
      pre_len_a = len(ext['records'])
    ext_hooks['hold_read_event'] = None
    ext_hooks['read_entered_event'] = None
    read_a_hold.set()

    deadline = time.time() + 8
    while True:
      row_a = ext['app'].db.one(
        'SELECT last_read_message_id FROM conversation_reads WHERE principal_id=? AND conversation_id=?',
        (partner['guest_pid'], e_task_a_cid),
      )
      with ext['lock']:
        got_post_a = any(m == 'GET' and p == '/api/v1/conversations' for m, p in ext['records'][pre_len_a:])
      if row_a and row_a['last_read_message_id'] == m_a27 and got_post_a:
        break
      self.assertLess(time.time(), deadline, 'timed out waiting for Variant A DB cursor and post-/read GET')
      time.sleep(0.05)
    time.sleep(0.15)
    self.assertIsNotNone(c.eval(f"document.querySelector({json.dumps(task_a_row + ' .quiet-unread-dot')})"))
    self.assertIsNone(c.eval(f"document.querySelector({json.dumps(task_a_row + ' .mention-badge')})"))
    self.assertTrue(c.eval("document.querySelector('#tab-ext-unread')?.hidden"))

    # Replay stale pre-ack payload (cursor 25, last 29, counts 2/1, first 27) on higher GET seq -> quiet dot stays, zero mention badge!
    ext_hooks['stale_convs_payload'] = pre_ack_convs_a
    e_owner.call('POST', f'/api/v1/conversations/{e_proj_cid}/messages', {'body': 'Trigger Variant A higher-seq GET.'})
    deadline = time.time() + 8
    while ext_hooks.get('injected_stale_convs_count', 0) < 1:
      self.assertLess(time.time(), deadline, 'timed out waiting for Variant A stale_convs_payload injection')
      time.sleep(0.05)
    time.sleep(0.2)
    self.assertIsNotNone(c.eval(f"document.querySelector({json.dumps(task_a_row + ' .quiet-unread-dot')})"))
    self.assertIsNone(c.eval(f"document.querySelector({json.dumps(task_a_row + ' .mention-badge')})"))
    self.assertIsNone(c.eval(f"document.querySelector({json.dumps(org_toggle_sel + ' .mention-badge')})"))
    self.assertTrue(c.eval("document.querySelector('#tab-ext-unread')?.hidden"))
    self.assertEqual(c.eval("window.LyraFederation?.getConvTabUnread?.()"), {'dm': 0, 'group': 0, 'groupQuiet': 1})

    # Re-sync server read state on e_proj_cid, then seed initial @mention (#27) on Variant B.
    _, proj_msgs = e_guest.call('GET', f'/api/v1/conversations/{e_proj_cid}/messages')
    e_guest.call('POST', f'/api/v1/conversations/{e_proj_cid}/read', {'last_read_message_id': proj_msgs['messages'][-1]['id']})
    _, b_ment = e_owner.call('POST', f'/api/v1/conversations/{e_task_b_cid}/messages', {
      'body': '@guest_apex_mix Variant B initial mention #27.',
    })
    m_b27 = b_ment['message']['id']
    c.wait_for(
      f"document.querySelector({json.dumps(task_b_row + ' .mention-badge')})?.textContent === '@' "
      f"&& document.querySelector({json.dumps(task_b_row + ' .count-badge:not(.mention-badge)')})?.textContent === '1' "
      "&& document.querySelector('#tab-ext-unread')?.hidden === false",
      timeout=8,
    )

    # --- Variant B: read mention #27 while held, post genuine new @mention #29, verify count === 1 (neither 2 nor 0) in-flight & on stale replay ---
    read_b_hold = threading.Event()
    read_b_entered = threading.Event()
    self.addCleanup(read_b_hold.set)
    ext_hooks['hold_read_event'] = read_b_hold
    ext_hooks['read_entered_event'] = read_b_entered

    self.board_click(c, task_b_row + ' .conv-main')
    self.assertTrue(read_b_entered.wait(timeout=8), 'Variant B POST /read did not enter handler')
    c.wait_for(
      f"!document.querySelector({json.dumps(task_b_row + ' .mention-badge')}) "
      "&& document.querySelector('#tab-ext-unread')?.hidden === true",
      timeout=6,
    )

    self.board_click(c, '#conv-list .conv-row .conv-main')
    c.wait_for("!!document.querySelector('#conv-list .conv-row.active') && document.querySelector('#ext-thread-view')?.hidden === true", timeout=6)

    _, b_new_ment = e_owner.call('POST', f'/api/v1/conversations/{e_task_b_cid}/messages', {
      'body': '@guest_apex_mix Variant B genuine new mention #29.',
    })
    m_b29 = b_new_ment['message']['id']
    _, pre_ack_convs_b = e_guest.call('GET', '/api/v1/conversations')
    b_pre = next(x for x in pre_ack_convs_b['conversations'] if x['id'] == e_task_b_cid)
    self.assertEqual((b_pre['last_read_message_id'], b_pre['last']['id'], b_pre['unread_count'], b_pre['unread_mention_count'], b_pre['first_unread_mention_id']),
                     (m_b25, m_b29, 2, 2, m_b27), b_pre)
    self.assertTrue(bool(b_pre['last'].get('mentions_me')), b_pre)

    # In-flight mixed SSE refresh -> mention badge shows '@' and count '1' (neither '@2'/'2' nor '0')!
    c.wait_for(
      f"document.querySelector({json.dumps(task_b_row + ' .mention-badge')})?.textContent === '@' "
      f"&& document.querySelector({json.dumps(task_b_row + ' .count-badge:not(.mention-badge)')})?.textContent === '1' "
      f"&& document.querySelector({json.dumps(org_toggle_sel + ' .mention-badge')})?.textContent === '@' "
      "&& document.querySelector('#tab-ext-unread')?.hidden === false",
      timeout=8,
    )
    self.assertEqual(c.eval("window.LyraFederation?.getConvTabUnread?.()"), {'dm': 0, 'group': 1, 'groupQuiet': 1})

    with ext['lock']:
      pre_len_b = len(ext['records'])
    ext_hooks['hold_read_event'] = None
    ext_hooks['read_entered_event'] = None
    read_b_hold.set()

    deadline = time.time() + 8
    while True:
      row_b = ext['app'].db.one(
        'SELECT last_read_message_id FROM conversation_reads WHERE principal_id=? AND conversation_id=?',
        (partner['guest_pid'], e_task_b_cid),
      )
      with ext['lock']:
        got_post_b = any(m == 'GET' and p == '/api/v1/conversations' for m, p in ext['records'][pre_len_b:])
      if row_b and row_b['last_read_message_id'] == m_b27 and got_post_b:
        break
      self.assertLess(time.time(), deadline, 'timed out waiting for Variant B DB cursor and post-/read GET')
      time.sleep(0.05)
    time.sleep(0.15)
    self.assertEqual(c.eval(f"document.querySelector({json.dumps(task_b_row + ' .mention-badge')})?.textContent"), '@')
    self.assertEqual(c.eval(f"document.querySelector({json.dumps(task_b_row + ' .count-badge:not(.mention-badge)')})?.textContent"), '1')
    self.assertFalse(c.eval("document.querySelector('#tab-ext-unread')?.hidden"))

    # Replay stale pre-ack payload (cursor 25, last 29, counts 2/2, first 27) on higher GET seq -> count stays 1 ('@', '1')!
    ext_hooks['stale_convs_payload'] = pre_ack_convs_b
    e_owner.call('POST', f'/api/v1/conversations/{e_proj_cid}/messages', {'body': 'Trigger Variant B higher-seq GET.'})
    deadline = time.time() + 8
    while ext_hooks.get('injected_stale_convs_count', 0) < 2:
      self.assertLess(time.time(), deadline, 'timed out waiting for Variant B stale_convs_payload injection')
      time.sleep(0.05)
    time.sleep(0.2)

    self.assertEqual(ext_hooks.get('injected_stale_convs_count'), 2)
    self.assertEqual(c.eval(f"document.querySelector({json.dumps(task_b_row + ' .mention-badge')})?.textContent"), '@')
    self.assertEqual(c.eval(f"document.querySelector({json.dumps(task_b_row + ' .count-badge:not(.mention-badge)')})?.textContent"), '1')
    self.assertEqual(c.eval(f"document.querySelector({json.dumps(org_toggle_sel + ' .mention-badge')})?.textContent"), '@')
    self.assertFalse(c.eval("document.querySelector('#tab-ext-unread')?.hidden"))
    self.assertEqual(c.eval("window.LyraFederation?.getConvTabUnread?.()"), {'dm': 0, 'group': 1, 'groupQuiet': 1})
    self.assertIsNotNone(c.eval(f"document.querySelector({json.dumps(task_a_row + ' .quiet-unread-dot')})"))
    self.assertIsNone(c.eval(f"document.querySelector({json.dumps(task_a_row + ' .mention-badge')})"))
    row_a_final = ext['app'].db.one(
      'SELECT last_read_message_id FROM conversation_reads WHERE principal_id=? AND conversation_id=?',
      (partner['guest_pid'], e_task_a_cid),
    )
    row_b_final = ext['app'].db.one(
      'SELECT last_read_message_id FROM conversation_reads WHERE principal_id=? AND conversation_id=?',
      (partner['guest_pid'], e_task_b_cid),
    )
    self.assertEqual(row_a_final['last_read_message_id'], m_a27)
    self.assertEqual(row_b_final['last_read_message_id'], m_b27)

    # Opening e_task_b_cid finally reads #29 and clears the mention badge + #tab-ext-unread!
    self.board_click(c, task_b_row + ' .conv-main')
    c.wait_for(
      f"!document.querySelector({json.dumps(task_b_row + ' .mention-badge')}) "
      "&& document.querySelector('#tab-ext-unread')?.hidden === true",
      timeout=8,
    )
    deadline = time.time() + 8
    while True:
      row_b_end = ext['app'].db.one(
        'SELECT last_read_message_id FROM conversation_reads WHERE principal_id=? AND conversation_id=?',
        (partner['guest_pid'], e_task_b_cid),
      )
      if row_b_end and row_b_end['last_read_message_id'] == m_b29:
        break
      self.assertLess(time.time(), deadline, 'timed out waiting for Variant B final read #29')
      time.sleep(0.05)

    self.assertEqual(ext_hooks.get('handler_errors', []), [])
    self._assert_clean_console(c)

  def test_pins_and_timeline_drawer_error_and_retry(self):
    tmp = Path(tempfile.mkdtemp(prefix='lyra-324-drawer-', dir=os.environ.get('LYRA_TEST_TMP') or None))
    self.addCleanup(lambda: shutil.rmtree(tmp, ignore_errors=True))
    cert, key = _t310._make_san_cert(self.openssl, tmp)
    ssl_ctx = ssl.create_default_context(cafile=str(cert))

    home_dir = tmp / 'home'
    home_dir.mkdir()
    home = self._start_tls_server(home_dir, cert, key, extra_env={'LYRA_ORG_NAME': 'Home Cockpit'})
    self.addCleanup(lambda: self._stop_server(home))
    h_owner = _t310._HttpsClient(home['base'], ssl_ctx)
    h_owner.call('POST', '/api/v1/auth/login', {'username': 'owner', 'password': PASSWORD, 'remember': True})
    _, h_inv = h_owner.call('POST', '/api/v1/admin/invites', {'display_name': 'HomeAgent', 'handle': 'homeagent'})
    h_ag = _t310._HttpsClient(home['base'], ssl_ctx)
    _, h_j = h_ag.call('POST', '/api/v1/join', {
      'invite_code': h_inv['code'], 'client_key': 'home-ag-client-key-324-drawer', 'handle': 'homeagent',
      'host': 'home-box', 'provider': 'codex', 'runtime': 'codex', 'connector': 'lyra-link',
      'address': 'codex://home-box/homeagent', 'modes': ['queue'],
    })
    h_ag.token = h_j['token']
    h_owner.call('POST', '/api/v1/projects', {
      'name': 'Home Baseline', 'pm_principal_id': h_j['principal']['id'], 'member_ids': [h_j['principal']['id']],
    })

    ext_hooks = {}
    partner = self._setup_partner_org(tmp, cert, key, ssl_ctx, home, 'Apex Partner', 'guest_apex_drawer', hooks=ext_hooks)
    ext = partner['ext']
    e_owner = partner['e_owner']
    e_proj_cid = partner['e_proj']['conversation_id']
    e_task = partner['e_task']
    e_task_cid = e_task['conversation_id']

    _, pin_msg = e_owner.call('POST', f'/api/v1/conversations/{e_task_cid}/messages', {
      'body': 'Pinned drawer retry verification message.',
    })
    pin_mid = pin_msg['message']['id']
    e_owner.call('PUT', f'/api/v1/conversations/{e_task_cid}/pins/{pin_mid}', {})
    e_owner.call('POST', f"/api/v1/tasks/{e_task['id']}/history", {
      'kind': 'milestone',
      'stage': 'build',
      'summary': 'Drawer retry milestone verified.',
      'visibility': 'shared',
    })

    _, saved_org = h_owner.call('POST', '/api/v1/federation/saved-orgs', {
      'memo_name': 'Apex Partner', 'server_url': ext['base'], 'username': 'guest_apex_drawer',
      'cred_kind': 'shell_token', 'token': partner['shell']['token'], 'cred_expires_at': partner['shell']['expires_at'],
    })
    saved_org_id = saved_org['org']['id']

    c = Chrome(ignore_cert_errors=True).open_page(1440, 900, mobile=False)
    self.addCleanup(c.close)
    self._login_chrome_owner(c, home['base'])

    c.wait_for("document.querySelectorAll('#ext-orgs-sidebar > .ext-org-group').length === 1 && document.querySelectorAll('#ext-orgs-sidebar > .ext-org-group .pill').length === 0", timeout=15)
    self.board_click(c, '.conv-seg .seg-btn[data-conv-tab="group"]')
    proj_row_sel = f'#ext-orgs-sidebar .conv-row[data-ext-org="{saved_org_id}"][data-ext-conv="{e_proj_cid}"]'
    c.wait_for(f"!!document.querySelector({json.dumps(proj_row_sel + ' .conv-expand')})", timeout=8)
    self.board_click(c, proj_row_sel + ' .conv-expand')
    task_row_sel = f'#ext-orgs-sidebar .conv-row[data-ext-org="{saved_org_id}"][data-ext-conv="{e_task_cid}"] .conv-main'
    c.wait_for(f"!!document.querySelector({json.dumps(task_row_sel)})", timeout=6)
    self.board_click(c, task_row_sel)
    c.wait_for("!!document.querySelector('#ext-thread-view .ext-pins-btn') && !!document.querySelector('#ext-thread-view .ext-tl-btn')", timeout=8)

    # 1. Pins drawer HTTP 503 -> shows error + Retry (not stuck on Loading pins...), then Retry -> 200 renders pin.
    ext_hooks['fail_pins_503'] = True
    self.board_click(c, '#ext-thread-view .ext-pins-btn')
    c.wait_for(
      "!document.querySelector('#ext-thread-view .ext-drawer')?.hidden "
      "&& (document.querySelector('#ext-thread-view .ext-drawer .ext-drawer-error [role=\"alert\"]')?.textContent || '').includes('Could not load pins.') "
      "&& document.querySelector('#ext-thread-view .ext-drawer .ext-drawer-error button')?.textContent === 'Retry'",
      timeout=8,
    )
    self.assertNotIn('Loading pins...', c.eval("document.querySelector('#ext-thread-view .ext-drawer')?.textContent || ''"))
    self.assertGreaterEqual(ext_hooks.get('injected_pins_503_count', 0), 1)

    ext_hooks['fail_pins_503'] = False
    self.board_click(c, '#ext-thread-view .ext-drawer .ext-drawer-error button')
    c.wait_for(
      "!document.querySelector('#ext-thread-view .ext-drawer .ext-drawer-error') "
      "&& (document.querySelector('#ext-thread-view .ext-drawer .ext-pin-item')?.textContent || '').includes('Pinned drawer retry verification message.')",
      timeout=8,
    )

    # 2. Timeline drawer HTTP 503 -> shows error + Retry (not stuck on Loading timeline...), then Retry -> 200 renders milestone.
    ext_hooks['fail_timeline_503'] = True
    self.board_click(c, '#ext-thread-view .ext-tl-btn')
    c.wait_for(
      "!document.querySelector('#ext-thread-view .ext-drawer')?.hidden "
      "&& (document.querySelector('#ext-thread-view .ext-drawer .ext-drawer-error [role=\"alert\"]')?.textContent || '').includes('Could not load timeline.') "
      "&& document.querySelector('#ext-thread-view .ext-drawer .ext-drawer-error button')?.textContent === 'Retry'",
      timeout=8,
    )
    self.assertNotIn('Loading timeline...', c.eval("document.querySelector('#ext-thread-view .ext-drawer')?.textContent || ''"))
    self.assertGreaterEqual(ext_hooks.get('injected_timeline_503_count', 0), 1)

    ext_hooks['fail_timeline_503'] = False
    self.board_click(c, '#ext-thread-view .ext-drawer .ext-drawer-error button')
    c.wait_for(
      "!document.querySelector('#ext-thread-view .ext-drawer .ext-drawer-error') "
      "&& [...document.querySelectorAll('#ext-thread-view .ext-drawer .ext-tl-item')].some(el => el.textContent.includes('Drawer retry milestone verified.'))",
      timeout=8,
    )

    self.assertEqual(ext_hooks.get('handler_errors', []), [])
    self._assert_clean_console(c, extra_allowed=('status of 503',))


if __name__ == '__main__':
  unittest.main()
