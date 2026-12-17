"""Task #310 Batch 2 real two-server TLS HTTPS Chrome E2E tests."""

import io
import json
import os
from pathlib import Path
import secrets
import shutil
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from urllib.parse import urlsplit

TESTS = Path(__file__).resolve().parent
SERVER = TESTS.parent
for _p in (str(SERVER), str(TESTS), str(TESTS / 'js')):
  if _p not in sys.path:
    sys.path.insert(0, _p)

from cdp import Chrome, find_chrome  # noqa: E402
from browser_fixtures import bind_for_chrome, quiet_tls_disconnects  # noqa: E402
from lyra_server import config  # noqa: E402
from lyra_server.core import Lyra  # noqa: E402
from lyra_server.web import Handler, LyraHTTPServer  # noqa: E402
from qa_board import PASSWORD, png_bytes  # noqa: E402
import test_board_e2e as board_e2e  # noqa: E402


def _find_openssl():
  for candidate in ('/opt/homebrew/bin/openssl', '/usr/local/bin/openssl', shutil.which('openssl')):
    if candidate and Path(candidate).is_file():
      return candidate
  return None


def _make_san_cert(openssl_bin, out_dir):
  cert = out_dir / 'cert.pem'
  key = out_dir / 'key.pem'
  cfg = out_dir / 'san.cnf'
  cfg.write_text(
    '[req]\n'
    'distinguished_name = dn\n'
    'x509_extensions = v3_ext\n'
    'prompt = no\n'
    '[dn]\n'
    'CN = 127.0.0.1\n'
    '[v3_ext]\n'
    'subjectAltName = IP:127.0.0.1\n'
    'basicConstraints = CA:FALSE\n'
    'keyUsage = digitalSignature, keyEncipherment\n'
    'extendedKeyUsage = serverAuth\n',
    encoding='utf-8',
  )
  proc = subprocess.run(
    [openssl_bin, 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '2',
     '-keyout', str(key), '-out', str(cert), '-config', str(cfg)],
    capture_output=True, text=True, check=False,
  )
  if proc.returncode != 0:
    raise RuntimeError(f'openssl failed: {proc.stderr}')
  return cert, key


class _HttpsClient:
  def __init__(self, base, ssl_ctx, cookie=None, token=None):
    self.base = base
    self.opener = urllib.request.build_opener(
      urllib.request.ProxyHandler({}),
      urllib.request.HTTPSHandler(context=ssl_ctx),
    )
    self.cookie = cookie
    self.token = token

  def call(self, method, path, body=None, raw=None, headers=None, expected=200):
    data = raw if raw is not None else (json.dumps(body).encode('utf-8') if body is not None else None)
    req = urllib.request.Request(self.base + path, data=data, method=method)
    if raw is None and data is not None:
      req.add_header('Content-Type', 'application/json')
    req.add_header('Origin', self.base)
    if self.token:
      req.add_header('Authorization', 'Bearer ' + self.token)
    if self.cookie:
      req.add_header('Cookie', self.cookie)
    for k, v in (headers or {}).items():
      req.add_header(k, v)
    try:
      with self.opener.open(req, timeout=20) as resp:
        sc = resp.headers.get('Set-Cookie')
        if sc and not self.cookie:
          self.cookie = sc.split(';', 1)[0]
        raw_out = resp.read()
        return resp.status, (json.loads(raw_out) if raw_out else {})
    except urllib.error.HTTPError as err:
      raw_err = err.read()
      parsed = json.loads(raw_err) if raw_err else {}
      if expected is not None and err.code != expected:
        raise AssertionError(f'{method} {path} -> {err.code} {parsed}') from None
      return err.code, parsed


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task310Batch2TwoServerHttpsE2E(unittest.TestCase):
  board_click = board_e2e.WiredBoardTests.board_click
  board_key = staticmethod(board_e2e.WiredBoardTests.board_key)

  def _click_and_wait_reload(self, c, selector, timeout=15):
    c.send('Page.setLifecycleEventsEnabled', {'enabled': True})
    frame = c.send('Page.getFrameTree')['frameTree']['frame']
    event_start = len(c.events)
    self.board_click(c, selector)
    deadline = time.monotonic() + timeout
    while not any(
      e.get('method') == 'Page.lifecycleEvent'
      and e.get('sessionId') == c.session
      and e['params']['name'] == 'load'
      and e['params']['frameId'] == frame['id']
      and e['params']['loaderId'] != frame['loaderId']
      for e in c.events[event_start:]
    ):
      self.assertLess(time.monotonic(), deadline, f'timed out waiting for reload after {selector}')
      time.sleep(0.05)

  @classmethod
  def setUpClass(cls):
    if not find_chrome():
      raise RuntimeError('Chrome not found')
    cls.openssl = _find_openssl()
    if not cls.openssl:
      raise unittest.SkipTest('openssl binary not available for TLS test certificates')

  def _start_tls_server(self, data_dir, cert, key, extra_env=None, record_requests=False,
                        port=0, init_owner=True, slow_message_text=None, slow_delay_sec=0.65):
    env = {
      'LYRA_DATA_DIR': str(data_dir),
      'LYRA_PORT': str(port),
      'LYRA_TLS_CERT': str(cert),
      'LYRA_TLS_KEY': str(key),
    }
    if extra_env:
      env.update(extra_env)
    settings = config.validate(config.load(env=env))
    app = Lyra(settings)
    if init_owner and not app.admin_exists():
      app.init_admin('owner', PASSWORD, display_name='Owner')
    # A restart reuses the already checked Home port so the browser keeps its origin.
    httpd = LyraHTTPServer(app) if settings.port else bind_for_chrome(LyraHTTPServer, app)
    quiet_tls_disconnects(self)
    records = []
    rec_lock = threading.Lock()
    if record_requests or slow_message_text:
      class _CustomHandler(Handler):
        def _dispatch(self, method):
          u = urlsplit(self.path)
          if record_requests:
            with rec_lock:
              records.append((method, u.path))
          if slow_message_text and method == 'POST' and u.path.endswith('/messages'):
            cl = int(self.headers.get('Content-Length') or 0)
            body_raw = self.rfile.read(cl) if cl > 0 else b''
            if slow_message_text.encode('utf-8') in body_raw:
              time.sleep(slow_delay_sec)
            orig_cl = self.headers.get('Content-Length')
            self.rfile = io.BytesIO(body_raw)
            if orig_cl is not None:
              self.headers.replace_header('Content-Length', str(len(body_raw)))
          return super()._dispatch(method)
      httpd.RequestHandlerClass = _CustomHandler
    settings.port = httpd.server_address[1]
    base = f'https://127.0.0.1:{settings.port}'
    thread = threading.Thread(target=httpd.serve_forever, kwargs={'poll_interval': 0.05}, daemon=True)
    thread.start()
    app.start(interval=1.0)
    return {
      'app': app, 'httpd': httpd, 'base': base, 'port': settings.port,
      'records': records, 'rec_lock': rec_lock, 'stopped': False,
    }

  def _stop_server(self, srv):
    if not srv or srv.get('stopped'):
      return
    srv['stopped'] = True
    srv['app'].stop()
    srv['httpd'].shutdown()
    srv['httpd'].server_close()
    srv['app'].db.close()

  def test_browser_direct_federation_and_ui_redesign_end_to_end(self):
    tmp = Path(tempfile.mkdtemp(prefix='lyra-310-e2e-', dir=os.environ.get('LYRA_TEST_TMP') or None))
    self.addCleanup(lambda: shutil.rmtree(tmp, ignore_errors=True))
    cert, key = _make_san_cert(self.openssl, tmp)
    ssl_ctx = ssl.create_default_context(cafile=str(cert))

    home_dir = tmp / 'home'
    ext_dir = tmp / 'ext'
    home_dir.mkdir()
    ext_dir.mkdir()

    home = self._start_tls_server(
      home_dir, cert, key,
      extra_env={'LYRA_ORG_NAME': 'Home Cockpit', 'LYRA_GUEST_TRUSTED_ORIGINS': 'https://env-trusted.example'},
      record_requests=True,
    )
    self.addCleanup(lambda: self._stop_server(home))

    ext = self._start_tls_server(
      ext_dir, cert, key,
      extra_env={'LYRA_ORG_NAME': 'External Partner Lab'},
      record_requests=False,
    )
    self.addCleanup(lambda: self._stop_server(ext))

    # Seed Home server (local agent, local project, local guest)
    h_owner = _HttpsClient(home['base'], ssl_ctx)
    h_owner.call('POST', '/api/v1/auth/login', {'username': 'owner', 'password': PASSWORD, 'remember': True})
    _, h_inv = h_owner.call('POST', '/api/v1/admin/invites', {'display_name': 'LocalScout', 'handle': 'localscout'})
    h_agent = _HttpsClient(home['base'], ssl_ctx)
    _, h_j = h_agent.call('POST', '/api/v1/join', {
      'invite_code': h_inv['code'], 'client_key': 'home-scout-key-01234567', 'handle': 'localscout',
      'host': 'home-box', 'provider': 'codex', 'runtime': 'codex', 'connector': 'lyra-link',
      'address': 'codex://home-box/localscout', 'modes': ['queue'],
    })
    h_agent.token = h_j['token']
    _, h_proj_res = h_owner.call('POST', '/api/v1/projects', {
      'name': 'Home Core', 'description': 'Local home project.',
      'pm_principal_id': h_j['principal']['id'], 'member_ids': [h_j['principal']['id']],
    })
    h_proj = h_proj_res['project']
    _, h_ginv = h_owner.call('POST', '/api/v1/admin/guests/invites', {'label': 'Home Guest', 'project_ids': [h_proj['id']]})
    h_guest = _HttpsClient(home['base'], ssl_ctx)
    _, h_gsign = h_guest.call('POST', '/api/v1/auth/guest/signup', {
      'code': h_ginv['code'], 'username': 'homeguest', 'password': PASSWORD,
    })
    home_guest_pid = h_gsign['user']['principal_id']

    # Seed External server (agent, project + task + PNG attachment, guest_ext + per-guest trusted_origin)
    e_owner = _HttpsClient(ext['base'], ssl_ctx)
    e_owner.call('POST', '/api/v1/auth/login', {'username': 'owner', 'password': PASSWORD, 'remember': True})

    _, e_inv = e_owner.call('POST', '/api/v1/admin/invites', {'display_name': 'PartnerBot', 'handle': 'partnerbot'})
    e_agent = _HttpsClient(ext['base'], ssl_ctx)
    _, e_j = e_agent.call('POST', '/api/v1/join', {
      'invite_code': e_inv['code'], 'client_key': 'ext-bot-key-01234567', 'handle': 'partnerbot',
      'host': 'ext-box', 'provider': 'claude', 'runtime': 'claude-code', 'connector': 'lyra-link',
      'address': 'claude://ext-box/partnerbot', 'modes': ['queue'],
    })
    e_agent.token = e_j['token']

    # Offset External IDs so zero-proxy assertions check distinct project/conv/attachment IDs.
    e_owner.call('POST', '/api/v1/projects', {
      'name': 'External Internal Only', 'pm_principal_id': e_j['principal']['id'],
      'member_ids': [e_j['principal']['id']],
    })
    e_owner.call('POST', '/api/v1/attachments', raw=png_bytes(16, 16),
                 headers={'Content-Type': 'image/png', 'X-Filename': 'spacer.png'})

    _, e_proj_res = e_owner.call('POST', '/api/v1/projects', {
      'name': 'Partner Alpha', 'description': 'Cross-org shared workspace.',
      'pm_principal_id': e_j['principal']['id'], 'member_ids': [e_j['principal']['id']],
    })
    e_proj = e_proj_res['project']
    _, e_task_res = e_owner.call('POST', f"/api/v1/projects/{e_proj['id']}/tasks", {
      'title': 'Cross-Org Deliverable', 'assignee_ids': [e_j['principal']['id']],
    })
    e_task = e_task_res['task']
    _, e_ginv = e_owner.call('POST', '/api/v1/admin/guests/invites', {
      'label': 'Partner Guest', 'project_ids': [e_proj['id']], 'task_ids': [e_task['id']],
    })
    e_guest = _HttpsClient(ext['base'], ssl_ctx)
    _, e_gsign = e_guest.call('POST', '/api/v1/auth/guest/signup', {
      'code': e_ginv['code'], 'username': 'guest_ext', 'password': PASSWORD,
    })
    ext_guest_pid = e_gsign['user']['principal_id']
    e_owner.call('PATCH', f'/api/v1/admin/guests/{ext_guest_pid}', {'trusted_origin': home['base']})

    e_conv_id = e_proj['conversation_id']
    _, att_up = e_owner.call('POST', '/api/v1/attachments', raw=png_bytes(160, 90),
                             headers={'Content-Type': 'image/png', 'X-Filename': 'diagram.png'})
    att_id = att_up['attachment']['id']
    _, first_post = e_owner.call('POST', f'/api/v1/conversations/{e_conv_id}/messages', {
      'body': 'Initial remote brief from External partner',
      'attachment_ids': [att_id],
    })
    first_ext_mid = first_post['message']['id']

    c = Chrome(ignore_cert_errors=True).open_page(1440, 900, mobile=False)
    self.addCleanup(c.close)
    c.navigate(home['base'] + '/')
    c.wait_for("!document.querySelector('#login').hidden && document.activeElement.matches('#login-form input')", timeout=10)
    c.eval("window.__preLoginMarker = 'kept'; document.querySelector('#login-user').value='owner';document.querySelector('#login-pass').value=" + json.dumps(PASSWORD))
    self.board_click(c, '#login-submit')
    c.wait_for("document.body?.dataset?.role === 'owner' && !document.querySelector('#main')?.hidden && document.querySelector('#live')?.classList.contains('on')", timeout=12)

    # Lazy Owner CSP reload: when has_saved_orgs is false, initial Owner login MUST NOT reload.
    self.assertEqual(c.eval("window.__preLoginMarker"), 'kept')

    # 1. Cold boot MUST NOT load federation.js before any org is joined or Joined orgs opened.
    self.assertEqual(c.eval("typeof window.LyraFederation"), 'undefined')
    self.assertFalse(c.eval("performance.getEntriesByType('resource').some(r => r.name.includes('federation.js'))"))

    # 2. #1623 footer removal & #ext-orgs-sidebar hidden when 0 joined orgs.
    conv_list_text = c.eval("document.querySelector('#conv-list')?.textContent || ''")
    self.assertNotIn('Paused or finished work', conv_list_text)
    self.assertNotIn('older chats', conv_list_text)
    self.assertTrue(c.eval("document.querySelector('#ext-orgs-sidebar').hidden"))
    self.assertIsNone(c.eval("document.querySelector('#projects .proj-seg')"))

    # 3. Senate redesign: hidden .senate-tabs, unreachable Servers, 4 muted captions & reordered nav.
    self.board_click(c, '[data-tab="senate"]')
    c.wait_for("document.querySelectorAll('#gov-nav-list .gov-nav-group').length === 4", timeout=8)
    senate_info = c.eval("""(() => ({
      tabsHidden: !!document.querySelector('#pane-senate .senate-tabs')?.hidden,
      serversTabHidden: !!document.querySelector('#senate-tab-servers')?.hidden,
      captions: [...document.querySelectorAll('#gov-nav-list .gov-nav-group')].map(n => n.textContent.trim()),
      links: [...document.querySelectorAll('#gov-nav-list .gov-link')].map(n => n.textContent.trim()),
    }))()""")
    self.assertTrue(senate_info['tabsHidden'], senate_info)
    self.assertTrue(senate_info['serversTabHidden'], senate_info)
    self.assertEqual(senate_info['captions'], ['Agent', 'Knowledge', 'Infrastructure', 'Rules'])
    self.assertLess(senate_info['links'].index('Agent control'), senate_info['links'].index('SPQR Knowledge'))
    self.assertLess(senate_info['links'].index('Invites and access'), senate_info['links'].index('SPQR Knowledge'))

    # 4. Guests pane redesign + read-only env trusted origins footer + per-guest origin UI + #1624 toast feedback.
    self.board_click(c, '[data-tab="guests"]')
    c.wait_for("!!document.querySelector('.guest-env-origins')", timeout=8)
    self.assertEqual(c.eval("document.querySelectorAll('#guests-nav .gov-link').length"), 2)
    env_origin_text = c.eval("document.querySelector('.guest-env-origins')?.textContent || ''")
    self.assertIn('https://env-trusted.example', env_origin_text)
    self.assertIsNone(c.eval("document.querySelector('.guest-origin-form')"))

    # Expand local guest card -> set and clear per-guest trusted origin + save access (#1624 toast + sr-only live region)
    row_sel = f'#guest-admin-content [data-guest-id="{home_guest_pid}"]'
    c.wait_for(f"!!document.querySelector('{row_sel} .guest-row-toggle')", timeout=8)
    self.board_click(c, row_sel + ' .guest-row-toggle')
    c.wait_for(f"!!document.querySelector('{row_sel} .guest-origin-edit')", timeout=8)
    self.board_click(c, row_sel + ' .guest-origin-edit')
    c.wait_for(f"!!document.querySelector('{row_sel} .guest-origin-input')", timeout=6)
    c.eval(f"document.querySelector({json.dumps(row_sel + ' .guest-origin-input')}).value = 'https://friend-test.example'")
    self.board_click(c, row_sel + ' .guest-origin-save')
    c.wait_for(f"document.querySelector({json.dumps(row_sel + ' .guest-origin-val')})?.textContent.includes('https://friend-test.example')", timeout=8)
    self.board_click(c, row_sel + ' .guest-origin-clear')
    c.wait_for(f"document.querySelector({json.dumps(row_sel + ' .guest-origin-val')})?.textContent.includes('Not set')", timeout=8)

    self.board_click(c, row_sel + ' .guest-edit')
    c.wait_for(f"!!document.querySelector('{row_sel} .guest-access-editor button.primary')", timeout=6)
    self.board_click(c, row_sel + ' .guest-access-editor button.primary')
    c.wait_for("document.querySelector('#toasts .toast')?.textContent.includes('Access saved')", timeout=8)
    status_rect = c.eval("(() => { const r = document.querySelector('#guest-admin-status').getBoundingClientRect(); return { width: r.width, height: r.height }; })()")
    self.assertLessEqual(status_rect['width'], 2, status_rect)
    self.assertLessEqual(status_rect['height'], 2, status_rect)

    # 5. Open Guests -> Joined orgs (lazy-loads federation bundle)
    self._click_and_wait_reload(c, '#guests-tab-orgs')
    c.wait_for("!!document.querySelector('#fed-join-form')", timeout=10)
    self.assertEqual(c.eval("typeof window.LyraFederation"), 'object')
    join_boxes = c.eval("[...document.querySelectorAll('#fed-join-form input[type=\"checkbox\"]')].map(el => Math.round(el.getBoundingClientRect().width))")
    self.assertTrue(all(w >= 17 for w in join_boxes), join_boxes)

    # Reject http:// URL client-side before any remote request
    c.eval("""(() => {
      const f = document.querySelector('#fed-join-form');
      f.querySelector('input[name="server_url"]').value = 'http://127.0.0.1:9999';
      f.querySelector('input[name="username"]').value = 'guest_ext';
      f.querySelector('input[name="password"]').value = 'somepass';
    })()""")
    self.board_click(c, '#fed-join-form button[type="submit"]')
    c.wait_for("!document.querySelector('#fed-join-form .error').hidden", timeout=5)
    self.assertIn('https://', c.eval("document.querySelector('#fed-join-form .error').textContent.toLowerCase()"))

    # Join real HTTPS External org
    c.eval(f"""(() => {{
      const f = document.querySelector('#fed-join-form');
      f.querySelector('input[name="server_url"]').value = {json.dumps(ext['base'])};
      f.querySelector('input[name="memo_name"]').value = 'Friend Lab';
      f.querySelector('input[name="username"]').value = 'guest_ext';
      f.querySelector('input[name="password"]').value = {json.dumps(PASSWORD)};
      const chks = f.querySelectorAll('input[type="checkbox"]');
      chks[0].checked = true;
      chks[1].checked = true;
    }})()""")
    self.board_click(c, '#fed-join-form button[type="submit"]')
    c.wait_for("!!document.querySelector('.fed-org-card')", timeout=12)
    c.wait_for("document.querySelector('.fed-org-card .fed-org-status')?.textContent === 'Connected'", timeout=10)
    self.assertLessEqual(c.eval("document.querySelectorAll('.fed-org-card button.primary').length"), 1)
    self.assertEqual(c.eval("document.querySelector('.fed-org-card .fed-monogram')?.textContent"), 'FL')
    self.assertEqual(c.eval("document.querySelector('.fed-org-card .fed-org-memo')?.textContent"), 'Friend Lab')

    # Edit memo name inline -> persisted in Home SQLite
    self.board_click(c, '.fed-org-card .fed-edit-memo-btn')
    c.wait_for("!!document.querySelector('.fed-org-card input[aria-label=\"Memo name\"]')", timeout=5)
    c.eval("document.querySelector('.fed-org-card input[aria-label=\"Memo name\"]').value = 'Partner Studio'")
    self.board_click(c, '.fed-org-card .fed-org-inline-form button[type="submit"]')
    c.wait_for("document.querySelector('.fed-org-card .fed-org-memo')?.textContent === 'Partner Studio'", timeout=8)
    saved_row = home['app'].db.one('SELECT memo_name, cred_kind FROM saved_guest_orgs')
    self.assertEqual(saved_row['memo_name'], 'Partner Studio')
    self.assertEqual(saved_row['cred_kind'], 'shell_token')

    # Change remote guest avatar via per-org Worker -> verified on External /api/v1/me
    self.board_click(c, '.fed-org-card .fed-change-avatar-btn')
    c.wait_for("!!document.querySelector('.fed-org-card .fed-avatar-editor .fed-swatch')", timeout=6)
    self.board_click(c, '.fed-org-card .fed-avatar-editor .fed-swatch:nth-child(2)')
    c.wait_for("document.querySelector('.fed-org-card .fed-avatar-editor .muted')?.textContent.includes('Saved on Partner Studio')", timeout=8)
    av_after = ext['app'].db.one('SELECT avatar FROM principals WHERE id=?', (ext_guest_pid,))
    self.assertIn('teal', av_after['avatar'])
    self.board_click(c, '.fed-org-card .fed-change-avatar-btn')

    # 6. Projects unified switcher inside #projects .proj-list + reused detail
    self.board_click(c, '[data-tab="projects"]')
    c.wait_for("!!document.querySelector('#projects .proj-seg [data-projects-scope=\"joined\"]')", timeout=8)
    self.board_click(c, '#projects .proj-seg [data-projects-scope="joined"]')
    c.wait_for("(document.querySelector('#projects .proj-list')?.textContent || '').includes('Partner Alpha') && (document.querySelector('#projects .proj-detail')?.textContent || '').includes('Cross-Org Deliverable')", timeout=8)
    self.board_click(c, '#projects .proj-detail .proj-head button.chat-btn')

    # 7. Remote thread view: header, placeholder, blob: attachment, reply_to
    c.wait_for("document.querySelector('.conv-view').classList.contains('is-ext-thread') && document.querySelector('#ext-thread-view').textContent.includes('Initial remote brief from External partner')", timeout=10)
    self.assertEqual(c.eval("document.querySelector('.ext-thread-context').textContent"), 'Partner Studio · as guest_ext')
    self.assertEqual(c.eval("document.querySelector('.ext-composer textarea').placeholder"), 'Message Partner Studio as guest_ext...')
    c.wait_for("document.querySelector('#ext-thread-view .image-strip img')?.src.startsWith('blob:') && document.querySelector('#ext-thread-view .image-strip img').naturalWidth > 0", timeout=10)

    # Reply within remote chat
    self.board_click(c, f'#ext-thread-view [data-ext-msg-id="{first_ext_mid}"] .msg-foot button')
    c.wait_for("document.querySelector('#ext-thread-view .ext-reply-bar')?.textContent.includes('Replying to')", timeout=5)
    c.eval("""(() => {
      const ta = document.querySelector('#ext-thread-view .ext-composer textarea');
      ta.value = 'Remote reply from cockpit';
      ta.dispatchEvent(new Event('input', { bubbles: true }));
    })()""")
    self.board_click(c, '#ext-thread-view .ext-composer button[type="submit"]')
    c.wait_for("document.querySelector('#ext-thread-view').textContent.includes('Remote reply from cockpit')", timeout=10)
    replied = ext['app'].db.one('SELECT reply_to_id FROM messages WHERE body=? AND conversation_id=?',
                                ('Remote reply from cockpit', e_conv_id))
    self.assertIsNotNone(replied)
    self.assertEqual(replied['reply_to_id'], first_ext_mid)

    # Switch back to a local Home chat, verify remote thread closes, then trigger remote unread dot without inflating Home #tab-unread
    home_badge_before = c.eval("document.querySelector('#tab-unread').textContent")
    c.eval(f"openConv({h_proj['conversation_id']}, {{ user: true }})")
    c.wait_for("!document.querySelector('.conv-view').classList.contains('is-ext-thread')", timeout=6)
    e_owner.call('POST', f'/api/v1/conversations/{e_conv_id}/messages', {'body': '@guest_ext Fresh unread ping from Partner'})
    c.wait_for("!document.querySelector('#tab-ext-unread').hidden", timeout=10)
    home_badge_after = c.eval("document.querySelector('#tab-unread').textContent")
    self.assertEqual(home_badge_before, home_badge_after)

    # 8. Sign out -> clears remote session & hides Projects switcher
    self.board_click(c, '[data-tab="guests"]')
    c.wait_for("!!document.querySelector('.fed-org-card .fed-signout-org-btn')", timeout=6)
    self.board_click(c, '.fed-org-card .fed-signout-org-btn')
    c.wait_for("document.querySelector('.fed-org-card .fed-org-status')?.textContent === 'Signed out'", timeout=8)
    self.assertIsNone(c.eval("document.querySelector('#projects .proj-seg')"))

    # Re-sign in and then disable remote guest -> SSE signed-out revokes cleanly
    self.board_click(c, '.fed-org-card .fed-signin-org-btn')
    c.wait_for("!!document.querySelector('.fed-org-card .fed-org-inline-form input[type=\"password\"]')", timeout=5)
    c.eval("document.querySelector('.fed-org-card .fed-org-inline-form input[type=\"password\"]').value = " + json.dumps(PASSWORD))
    self.board_click(c, '.fed-org-card .fed-org-inline-form button[type="submit"]')
    c.wait_for("document.querySelector('.fed-org-card .fed-org-status')?.textContent === 'Connected'", timeout=10)

    e_owner.call('DELETE', f'/api/v1/admin/guests/{ext_guest_pid}')
    c.wait_for("document.querySelector('.fed-org-card .fed-org-status')?.textContent === 'Access revoked'", timeout=10)

    # 9. Zero-proxy guarantee: Home never received External conversation/project/message/attachment traffic
    with home['rec_lock']:
      home_paths = list(home['records'])
    for _method, req_path in home_paths:
      self.assertNotIn('Partner Alpha', req_path)
      self.assertNotIn('/auth/guest/shell-', req_path)
      if e_conv_id != h_proj['conversation_id']:
        self.assertNotEqual(req_path, f'/api/v1/conversations/{e_conv_id}')
        self.assertNotEqual(req_path, f'/api/v1/conversations/{e_conv_id}/messages')
      self.assertNotEqual(req_path, f'/api/v1/attachments/{att_id}')

    # Home SQLite never stores plaintext password or remote messages
    all_saved = home['app'].db.all('SELECT * FROM saved_guest_orgs')
    dumped = json.dumps([dict(r) for r in all_saved], default=str)
    self.assertNotIn(PASSWORD, dumped)
    self.assertNotIn('Remote reply from cockpit', dumped)

    # Zero JS exceptions or CSP violations
    probs = [e for e in c.console_problems()
             if '401' not in e and '404' not in e and 'Unauthorized' not in e]
    self.assertEqual(probs, [], probs)

  def _seed_home_and_ext_pair(self, tmp, *, slow_message_text=None, slow_delay_sec=0.65):
    cert, key = _make_san_cert(self.openssl, tmp)
    ssl_ctx = ssl.create_default_context(cafile=str(cert))
    home_dir = tmp / 'home'
    ext_dir = tmp / 'ext'
    home_dir.mkdir()
    ext_dir.mkdir()
    home = self._start_tls_server(home_dir, cert, key, extra_env={'LYRA_ORG_NAME': 'Home Rework'})
    ext = self._start_tls_server(
      ext_dir, cert, key,
      extra_env={'LYRA_ORG_NAME': 'External Rework'},
      slow_message_text=slow_message_text,
      slow_delay_sec=slow_delay_sec,
    )
    return cert, key, ssl_ctx, home_dir, ext_dir, home, ext

  def test_missing_key_restore_and_quick_signin_recovery(self):
    # Sama #2286: recovering from a missing/rotated federation.key with Save quick sign-in unchecked
    # clears Home cred_box via PATCH {cred_kind:'none'} for both remember=true and remember=false,
    # and PATCH failures surface cleanly on the inline sign-in form.
    tmp = Path(tempfile.mkdtemp(prefix='lyra-310-keyrec-', dir=os.environ.get('LYRA_TEST_TMP') or None))
    self.addCleanup(lambda: shutil.rmtree(tmp, ignore_errors=True))
    cert, key, ssl_ctx, home_dir, _ext_dir, home, ext = self._seed_home_and_ext_pair(tmp)
    home_box = [home]
    self.addCleanup(lambda: self._stop_server(home_box[0]))
    self.addCleanup(lambda: self._stop_server(ext))

    e_owner = _HttpsClient(ext['base'], ssl_ctx)
    e_owner.call('POST', '/api/v1/auth/login', {'username': 'owner', 'password': PASSWORD, 'remember': True})
    _, e_inv = e_owner.call('POST', '/api/v1/admin/invites', {'display_name': 'ExtBot', 'handle': 'extbot'})
    e_agent = _HttpsClient(ext['base'], ssl_ctx)
    _, e_j = e_agent.call('POST', '/api/v1/join', {
      'invite_code': e_inv['code'], 'client_key': 'ext-rec-key-01234567', 'handle': 'extbot',
      'host': 'ext-box', 'provider': 'claude', 'runtime': 'claude-code', 'connector': 'lyra-link',
      'address': 'claude://ext-box/extbot', 'modes': ['queue'],
    })
    _, e_proj = e_owner.call('POST', '/api/v1/projects', {
      'name': 'Key Recovery', 'pm_principal_id': e_j['principal']['id'], 'member_ids': [e_j['principal']['id']],
    })
    _, e_ginv = e_owner.call('POST', '/api/v1/admin/guests/invites', {
      'label': 'Recovery Guest', 'project_ids': [e_proj['project']['id']],
    })
    e_guest = _HttpsClient(ext['base'], ssl_ctx)
    _, e_gsign = e_guest.call('POST', '/api/v1/auth/guest/signup', {
      'code': e_ginv['code'], 'username': 'guest_rec', 'password': PASSWORD,
    })
    e_owner.call('PATCH', f"/api/v1/admin/guests/{e_gsign['user']['principal_id']}", {'trusted_origin': home['base']})

    c = Chrome(ignore_cert_errors=True).open_page(1440, 900, mobile=False)
    self.addCleanup(c.close)
    c.navigate(home['base'] + '/')
    c.wait_for("!document.querySelector('#login').hidden && document.activeElement.matches('#login-form input')", timeout=10)
    c.eval("document.querySelector('#login-user').value='owner';document.querySelector('#login-pass').value=" + json.dumps(PASSWORD))
    self.board_click(c, '#login-submit')
    c.wait_for("document.body?.dataset?.role === 'owner' && !document.querySelector('#main')?.hidden", timeout=10)
    self.board_click(c, '[data-tab="guests"]')
    c.wait_for("!!document.querySelector('#guests-tab-orgs')", timeout=6)
    self._click_and_wait_reload(c, '#guests-tab-orgs')
    c.wait_for("!!document.querySelector('#fed-join-form')", timeout=12)

    c.eval(f"""(() => {{
      const f = document.querySelector('#fed-join-form');
      f.querySelector('input[name="server_url"]').value = {json.dumps(ext['base'])};
      f.querySelector('input[name="memo_name"]').value = 'Key Lab';
      f.querySelector('input[name="username"]').value = 'guest_rec';
      f.querySelector('input[name="password"]').value = {json.dumps(PASSWORD)};
      const chks = f.querySelectorAll('input[type="checkbox"]');
      chks[0].checked = true;
      chks[1].checked = true;
    }})()""")
    self.board_click(c, '#fed-join-form button[type="submit"]')
    c.wait_for("document.querySelector('.fed-org-card .fed-org-status')?.textContent === 'Connected'", timeout=10)
    row_before = home_box[0]['app'].db.one('SELECT cred_kind, cred_box FROM saved_guest_orgs')
    self.assertEqual(row_before['cred_kind'], 'shell_token')
    self.assertIsNotNone(row_before['cred_box'])

    def rotate_key_and_clear_idb():
      home_port = home_box[0]['port']
      self._stop_server(home_box[0])
      (home_dir / 'federation.key').write_text(secrets.token_hex(32) + '\n', encoding='utf-8')
      home_box[0] = self._start_tls_server(
        home_dir, cert, key, extra_env={'LYRA_ORG_NAME': 'Home Rework'}, port=home_port, init_owner=False,
      )
      c.eval("(async () => { await new Promise((res) => { const r = indexedDB.deleteDatabase('lyra-fed-v1'); r.onsuccess = r.onerror = r.onblocked = () => res(); }); return true; })()")
      c.navigate(home_box[0]['base'] + '/')
      c.wait_for("document.body?.dataset?.role === 'owner' && !document.querySelector('#main')?.hidden", timeout=12)
      self.board_click(c, '[data-tab="guests"]')
      c.wait_for("!!document.querySelector('#guests-tab-orgs')", timeout=6)
      self.board_click(c, '#guests-tab-orgs')
      c.wait_for("document.querySelector('.fed-org-card .fed-org-status')?.textContent === 'Sign in again' && !!document.querySelector('.fed-org-card .fed-org-inline-form input[type=\"password\"]')", timeout=10)

    # Case A: remember=true, saveServer=false after missing-key restore (inline form already open on locked card)
    rotate_key_and_clear_idb()
    c.eval(f"""(() => {{
      const f = document.querySelector('.fed-org-card .fed-org-inline-form');
      f.querySelector('input[type="password"]').value = {json.dumps(PASSWORD)};
      const chks = f.querySelectorAll('input[type="checkbox"]');
      chks[0].checked = true;
      chks[1].checked = false;
    }})()""")
    self.board_click(c, '.fed-org-card .fed-org-inline-form button[type="submit"]')
    c.wait_for("document.querySelector('.fed-org-card .fed-org-status')?.textContent === 'Connected'", timeout=10)
    self.assertIsNone(c.eval("document.querySelector('.fed-org-card .error')"))
    row_a = home_box[0]['app'].db.one('SELECT cred_kind, cred_box FROM saved_guest_orgs')
    self.assertEqual(row_a['cred_kind'], 'none')
    self.assertIsNone(row_a['cred_box'])

    # Reload Home: IndexedDB vault unlocks org cleanly without any key mismatch error.
    c.navigate(home_box[0]['base'] + '/')
    c.wait_for("document.body?.dataset?.role === 'owner' && !document.querySelector('#main')?.hidden", timeout=12)
    self.board_click(c, '[data-tab="guests"]')
    self.board_click(c, '#guests-tab-orgs')
    c.wait_for("document.querySelector('.fed-org-card .fed-org-status')?.textContent === 'Connected'", timeout=10)
    self.assertIsNone(c.eval("document.querySelector('.fed-org-card .error')"))

    # Case B: remember=false, saveServer=false after another missing-key restore
    self.board_click(c, '.fed-org-card .fed-signout-org-btn')
    c.wait_for("document.querySelector('.fed-org-card .fed-org-status')?.textContent === 'Signed out'", timeout=8)
    self.board_click(c, '.fed-org-card .fed-signin-org-btn')
    c.wait_for("!!document.querySelector('.fed-org-card .fed-org-inline-form input[type=\"password\"]')", timeout=6)
    c.eval(f"""(() => {{
      const f = document.querySelector('.fed-org-card .fed-org-inline-form');
      f.querySelector('input[type="password"]').value = {json.dumps(PASSWORD)};
      const chks = f.querySelectorAll('input[type="checkbox"]');
      chks[0].checked = false;
      chks[1].checked = true;
    }})()""")
    self.board_click(c, '.fed-org-card .fed-org-inline-form button[type="submit"]')
    c.wait_for("document.querySelector('.fed-org-card .fed-org-status')?.textContent === 'Connected'", timeout=10)

    rotate_key_and_clear_idb()
    c.eval(f"""(() => {{
      const f = document.querySelector('.fed-org-card .fed-org-inline-form');
      f.querySelector('input[type="password"]').value = {json.dumps(PASSWORD)};
      const chks = f.querySelectorAll('input[type="checkbox"]');
      chks[0].checked = false;
      chks[1].checked = false;
    }})()""")
    self.board_click(c, '.fed-org-card .fed-org-inline-form button[type="submit"]')
    c.wait_for("document.querySelector('.fed-org-card .fed-org-status')?.textContent === 'Connected'", timeout=10)
    row_b = home_box[0]['app'].db.one('SELECT cred_kind, cred_box FROM saved_guest_orgs')
    self.assertEqual(row_b['cred_kind'], 'none')
    self.assertIsNone(row_b['cred_box'])

    c.navigate(home_box[0]['base'] + '/')
    c.wait_for("document.body?.dataset?.role === 'owner' && !document.querySelector('#main')?.hidden", timeout=12)
    self.board_click(c, '[data-tab="guests"]')
    self.board_click(c, '#guests-tab-orgs')
    c.wait_for("document.querySelector('.fed-org-card .fed-org-status')?.textContent === 'Signed out'", timeout=10)
    self.assertIsNone(c.eval("document.querySelector('.fed-org-card .error')"))

    # Case C: PATCH failure on Home surfaces cleanly inside inline form error and does not sign in.
    self.board_click(c, '.fed-org-card .fed-signin-org-btn')
    c.wait_for("!!document.querySelector('.fed-org-card .fed-org-inline-form input[type=\"password\"]')", timeout=6)
    c.eval(f"""(() => {{
      window.__origFetchFed = window.fetch;
      window.fetch = async (url, opts) => {{
        if (String(url).includes('/api/v1/federation/saved-orgs/') && (opts?.method || 'GET').toUpperCase() === 'PATCH') {{
          return new Response(JSON.stringify({{error: 'patch_fail', message: 'Home PATCH rejected test'}}),
            {{status: 500, headers: {{'Content-Type': 'application/json'}}}});
        }}
        return window.__origFetchFed(url, opts);
      }};
      const f = document.querySelector('.fed-org-card .fed-org-inline-form');
      f.querySelector('input[type="password"]').value = {json.dumps(PASSWORD)};
      const chks = f.querySelectorAll('input[type="checkbox"]');
      chks[0].checked = true;
      chks[1].checked = false;
    }})()""")
    self.board_click(c, '.fed-org-card .fed-org-inline-form button[type="submit"]')
    c.wait_for("(() => { const el = document.querySelector('.fed-org-card .fed-org-inline-form .error'); return !!el && !el.hidden; })()", timeout=8)
    self.assertIn('Home PATCH rejected test', c.eval("document.querySelector('.fed-org-card .fed-org-inline-form .error').textContent"))
    self.assertNotEqual(c.eval("document.querySelector('.fed-org-card .fed-org-status')?.textContent"), 'Connected')
    c.eval("if (window.__origFetchFed) window.fetch = window.__origFetchFed; true")

    # Case D (Sama #2292): Sign in with saveServer=true, then fail Home PATCH on Sign out ->
    # local sign-out succeeds, card surfaces Cleanup failed + error + toast + Retry cleanup, and Retry succeeds.
    c.eval(f"""(() => {{
      const f = document.querySelector('.fed-org-card .fed-org-inline-form');
      f.querySelector('input[type="password"]').value = {json.dumps(PASSWORD)};
      const chks = f.querySelectorAll('input[type="checkbox"]');
      chks[0].checked = true;
      chks[1].checked = true;
    }})()""")
    self.board_click(c, '.fed-org-card .fed-org-inline-form button[type="submit"]')
    c.wait_for("document.querySelector('.fed-org-card .fed-org-status')?.textContent === 'Connected'", timeout=10)
    row_d1 = home_box[0]['app'].db.one('SELECT cred_kind, cred_box FROM saved_guest_orgs')
    self.assertEqual(row_d1['cred_kind'], 'shell_token')
    self.assertIsNotNone(row_d1['cred_box'])

    c.eval("""(() => {
      window.__origFetchFed2 = window.fetch;
      window.fetch = async (url, opts) => {
        if (String(url).includes('/api/v1/federation/saved-orgs/') && (opts?.method || 'GET').toUpperCase() === 'PATCH') {
          return new Response(JSON.stringify({error: 'cleanup_fail', message: 'Home cleanup rejected'}),
            {status: 500, headers: {'Content-Type': 'application/json'}});
        }
        return window.__origFetchFed2(url, opts);
      };
    })()""")
    self.board_click(c, '.fed-org-card .fed-signout-org-btn')
    c.wait_for("document.querySelector('.fed-org-card .fed-org-status')?.textContent === 'Cleanup failed'", timeout=8)
    self.assertIn('Home cleanup rejected', c.eval("document.querySelector('.fed-org-card .error')?.textContent || ''"))
    self.assertIn('failed to clear saved quick sign-in', c.eval("document.querySelector('#toasts')?.textContent || ''"))
    self.assertTrue(c.eval("!!document.querySelector('.fed-org-card .fed-retry-cleanup-btn')"))
    row_d2 = home_box[0]['app'].db.one('SELECT cred_kind, cred_box FROM saved_guest_orgs')
    self.assertEqual(row_d2['cred_kind'], 'shell_token')

    c.eval("if (window.__origFetchFed2) window.fetch = window.__origFetchFed2; true")
    self.board_click(c, '.fed-org-card .fed-retry-cleanup-btn')
    c.wait_for("document.querySelector('.fed-org-card .fed-org-status')?.textContent === 'Signed out' && !document.querySelector('.fed-org-card .fed-retry-cleanup-btn')", timeout=8)
    self.assertIsNone(c.eval("document.querySelector('.fed-org-card .error')"))
    row_d3 = home_box[0]['app'].db.one('SELECT cred_kind, cred_box FROM saved_guest_orgs')
    self.assertEqual(row_d3['cred_kind'], 'none')
    self.assertIsNone(row_d3['cred_box'])

    c.navigate(home_box[0]['base'] + '/')
    c.wait_for("document.body?.dataset?.role === 'owner' && !document.querySelector('#main')?.hidden", timeout=12)
    self.board_click(c, '[data-tab="guests"]')
    self.board_click(c, '#guests-tab-orgs')
    c.wait_for("document.querySelector('.fed-org-card .fed-org-status')?.textContent === 'Signed out'", timeout=10)
    self.assertIsNone(c.eval("document.querySelector('.fed-org-card .error')"))

  def test_rework_mobile_autoread_drafts_memo_pins_pagination_perms_refs(self):
    # John #2287 (a)-(e), #2293 rapid Ctrl+Enter / remount inFlight / 2-card focus, and #2294 reload wait.
    tmp = Path(tempfile.mkdtemp(prefix='lyra-310-ux-', dir=os.environ.get('LYRA_TEST_TMP') or None))
    self.addCleanup(lambda: shutil.rmtree(tmp, ignore_errors=True))
    _cert, _key, ssl_ctx, _home_dir, _ext_dir, home, ext = self._seed_home_and_ext_pair(
      tmp, slow_message_text='Slow ', slow_delay_sec=0.85,
    )
    self.addCleanup(lambda: self._stop_server(home))
    self.addCleanup(lambda: self._stop_server(ext))

    # Seed Home local agent + project for cross-org warnings and openProjectTab reset
    h_owner = _HttpsClient(home['base'], ssl_ctx)
    h_owner.call('POST', '/api/v1/auth/login', {'username': 'owner', 'password': PASSWORD, 'remember': True})
    _, h_inv = h_owner.call('POST', '/api/v1/admin/invites', {'display_name': 'LocalScout', 'handle': 'localscout'})
    h_agent = _HttpsClient(home['base'], ssl_ctx)
    _, h_j = h_agent.call('POST', '/api/v1/join', {
      'invite_code': h_inv['code'], 'client_key': 'home-ux-key-01234567', 'handle': 'localscout',
      'host': 'home-box', 'provider': 'codex', 'runtime': 'codex', 'connector': 'lyra-link',
      'address': 'codex://home-box/localscout', 'modes': ['queue'],
    })
    _, h_proj_res = h_owner.call('POST', '/api/v1/projects', {
      'name': 'Home Target', 'pm_principal_id': h_j['principal']['id'], 'member_ids': [h_j['principal']['id']],
    })
    h_proj = h_proj_res['project']

    # Seed External partner server with 53-message task conv, pin, timeline milestone, multi-ref, and question card
    e_owner = _HttpsClient(ext['base'], ssl_ctx)
    e_owner.call('POST', '/api/v1/auth/login', {'username': 'owner', 'password': PASSWORD, 'remember': True})
    _, e_inv = e_owner.call('POST', '/api/v1/admin/invites', {'display_name': 'PartnerBot', 'handle': 'partnerbot'})
    e_agent = _HttpsClient(ext['base'], ssl_ctx)
    _, e_j = e_agent.call('POST', '/api/v1/join', {
      'invite_code': e_inv['code'], 'client_key': 'ext-ux-key-01234567', 'handle': 'partnerbot',
      'host': 'ext-box', 'provider': 'claude', 'runtime': 'claude-code', 'connector': 'lyra-link',
      'address': 'claude://ext-box/partnerbot', 'modes': ['queue'],
    })
    e_agent.token = e_j['token']
    _, e_proj_res = e_owner.call('POST', '/api/v1/projects', {
      'name': 'Ext UX Suite', 'pm_principal_id': e_j['principal']['id'], 'member_ids': [e_j['principal']['id']],
    })
    e_proj = e_proj_res['project']
    _, e_task_res = e_owner.call('POST', f"/api/v1/projects/{e_proj['id']}/tasks", {
      'title': 'UX Verification Task', 'assignee_ids': [e_j['principal']['id']],
    })
    e_task = e_task_res['task']
    e_conv_id = e_task['conversation_id']
    _, e_ginv = e_owner.call('POST', '/api/v1/admin/guests/invites', {
      'label': 'UX Guest', 'project_ids': [e_proj['id']], 'task_ids': [e_task['id']],
    })
    e_guest = _HttpsClient(ext['base'], ssl_ctx)
    _, e_gsign = e_guest.call('POST', '/api/v1/auth/guest/signup', {
      'code': e_ginv['code'], 'username': 'guest_ux', 'password': PASSWORD,
    })
    ext_guest_pid = e_gsign['user']['principal_id']
    e_owner.call('PATCH', f'/api/v1/admin/guests/{ext_guest_pid}', {'trusted_origin': home['base']})
    _, e_shell = e_guest.call('POST', '/api/v1/auth/guest/shell-login', {
      'username': 'guest_ux', 'password': PASSWORD, 'remember': True,
    }, headers={'Origin': home['base']})
    h_owner.call('POST', '/api/v1/federation/saved-orgs', {
      'memo_name': 'Partner Studio',
      'server_url': ext['base'],
      'username': 'guest_ux',
      'cred_kind': 'shell_token',
      'token': e_shell['token'],
      'cred_expires_at': e_shell['expires_at'],
    })

    h_owner.call('POST', '/api/v1/federation/saved-orgs', {
      'memo_name': 'Partner Two',
      'server_url': ext['base'],
      'username': 'guest_ux2',
      'cred_kind': 'none',
    })

    # Seed 50 base messages + 2 target ref messages + 1 rich ref+qcard message = 53 messages
    for idx in range(1, 51):
      e_owner.call('POST', f'/api/v1/conversations/{e_conv_id}/messages', {'body': f'Seed history #{idx}'})
    m_ref1 = e_owner.call('POST', f'/api/v1/conversations/{e_conv_id}/messages', {'body': 'Alpha ref target'})[1]['message']['id']
    m_ref2 = e_owner.call('POST', f'/api/v1/conversations/{e_conv_id}/messages', {'body': 'Beta ref target'})[1]['message']['id']
    rich_body = (
      f'Check #{m_ref1} and #{m_ref2} together.\n\n'
      '```lyra-questions\n'
      '{"title":"Deploy Gate","questions":[{"id":"ship","label":"Ship tonight?","type":"choice","options":["Yes","No"]}]}\n'
      '```'
    )
    m_rich = e_owner.call('POST', f'/api/v1/conversations/{e_conv_id}/messages', {'body': rich_body})[1]['message']['id']
    e_owner.call('PUT', f'/api/v1/conversations/{e_conv_id}/pins/{m_ref1}', {})
    e_agent.call('POST', f'/api/v1/tasks/{e_task["id"]}/history', {
      'kind': 'milestone', 'stage': 'build', 'verdict': 'passed', 'summary': 'Timeline milestone visible',
    })

    def ext_read_cursor():
      row = ext['app'].db.one(
        'SELECT last_read_message_id FROM conversation_reads WHERE principal_id=? AND conversation_id=?',
        (ext_guest_pid, e_conv_id),
      )
      return row['last_read_message_id'] if row else 0

    # Lazy CSP when has_saved_orgs=true: signing in reloads once cleanly and auto-hydrates saved org.
    c = Chrome(ignore_cert_errors=True).open_page(1440, 900, mobile=False)
    self.addCleanup(c.close)
    c.navigate(home['base'] + '/')
    c.wait_for("!document.querySelector('#login').hidden && document.activeElement.matches('#login-form input')", timeout=10)
    c.eval("window.__reloadProbe = 'before'; document.querySelector('#login-user').value='owner';document.querySelector('#login-pass').value=" + json.dumps(PASSWORD))
    self._click_and_wait_reload(c, '#login-submit')
    c.wait_for("!!document.querySelector('#ext-orgs-sidebar .ext-org-group') && !!document.querySelector('.conv-seg [data-conv-tab=\"group\"]')", timeout=15)
    self.board_click(c, '.conv-seg [data-conv-tab="group"]')
    c.wait_for(f"!!document.querySelector('#ext-orgs-sidebar .conv-row[data-ext-conv=\"{e_proj['conversation_id']}\"] .conv-expand')", timeout=10)
    self.board_click(c, f'#ext-orgs-sidebar .conv-row[data-ext-conv="{e_proj["conversation_id"]}"] .conv-expand')
    c.wait_for(f"!!document.querySelector('#ext-orgs-sidebar .conv-row[data-ext-conv=\"{e_conv_id}\"] .conv-main')", timeout=8)
    self.assertIsNone(c.eval("window.__reloadProbe ?? null"))

    # (a) & (c) First-open on mobile 390x844: single tap opens visible thread immediately;
    # Pins & Timeline work on first open; pagination loads all 53 messages.
    c.send('Emulation.setDeviceMetricsOverride', {'width': 390, 'height': 844, 'deviceScaleFactor': 2, 'mobile': True})
    c.wait_for(f"document.querySelector('.chats')?.dataset.view === 'list' && !!document.querySelector('#ext-orgs-sidebar .conv-row[data-ext-conv=\"{e_conv_id}\"] .conv-main')", timeout=8)
    self.board_click(c, f'#ext-orgs-sidebar .conv-row[data-ext-conv="{e_conv_id}"] .conv-main')
    c.wait_for(f"document.querySelector('.chats')?.dataset.view === 'thread' && !document.querySelector('#ext-thread-view').hidden && document.querySelectorAll('#ext-thread-view .msg').length === 50", timeout=10)
    t_wait = time.time() + 8
    while ext_read_cursor() < m_rich and time.time() < t_wait:
      time.sleep(0.05)
    self.assertEqual(ext_read_cursor(), m_rich)

    # First-open Pins & Timeline drawers
    self.board_click(c, '#ext-thread-view .ext-pins-btn')
    c.wait_for(f"!document.querySelector('#ext-thread-view .ext-drawer').hidden && document.querySelector('#ext-thread-view .ext-drawer').textContent.includes('#{m_ref1}')", timeout=8)
    self.board_click(c, '#ext-thread-view .ext-tl-btn')
    c.wait_for("document.querySelector('#ext-thread-view .ext-drawer').textContent.includes('Timeline milestone visible')", timeout=8)
    self.board_click(c, '#ext-thread-view .ext-drawer-head button')
    c.wait_for("document.querySelector('#ext-thread-view .ext-drawer').hidden", timeout=5)

    # Pagination 50 -> 53 (has_more_before) and preserve history across later message #54
    self.assertFalse(c.eval("document.querySelector('#ext-thread-view .ext-older-bar').hidden"))
    self.board_click(c, '#ext-thread-view .ext-older-bar button')
    c.wait_for("document.querySelectorAll('#ext-thread-view .msg').length === 53 && document.querySelector('#ext-thread-view .ext-older-bar').hidden", timeout=10)

    # Multiple #id refs in same paragraph + question label rendering (e)
    qcard_text = c.eval("document.querySelector('#ext-thread-view .md-q.is-readonly')?.textContent || ''")
    self.assertIn('Deploy Gate', qcard_text)
    self.assertIn('Ship tonight?', qcard_text)
    self.assertIn('Yes', qcard_text)
    self.board_click(c, f'#ext-thread-view [data-ext-msg-id="{m_rich}"] .md-msg-ref:nth-of-type(1)')
    c.wait_for(f"document.querySelector('#ext-thread-view [data-ext-msg-id=\"{m_ref1}\"]')?.classList.contains('is-jump-target')", timeout=6)
    self.assertFalse(c.eval(f"!!document.querySelector('#ext-thread-view [data-ext-msg-id=\"{m_ref2}\"]')?.classList.contains('is-jump-target')"))
    self.board_click(c, f'#ext-thread-view [data-ext-msg-id="{m_rich}"] .md-msg-ref:nth-of-type(2)')
    c.wait_for(f"document.querySelector('#ext-thread-view [data-ext-msg-id=\"{m_ref2}\"]')?.classList.contains('is-jump-target')", timeout=6)

    # Mobile Back closes remote thread; SSE message while on list does NOT call /read
    self.board_click(c, '#ext-thread-view .ext-back-btn')
    c.wait_for("document.querySelector('.chats')?.dataset.view === 'list' && !window.LyraFederation.hasActiveThread()", timeout=6)
    m_54 = e_owner.call('POST', f'/api/v1/conversations/{e_conv_id}/messages', {'body': '@guest_ux Unread on mobile list'})[1]['message']['id']
    c.wait_for(f"!!document.querySelector('#ext-orgs-sidebar .conv-row[data-ext-conv=\"{e_conv_id}\"] .count-badge')", timeout=10)
    self.assertEqual(ext_read_cursor(), m_rich)

    # Desktop: open thread -> switch to Projects -> SSE m_55 must NOT mark read until returning to Chats!
    c.send('Emulation.clearDeviceMetricsOverride')
    c.send('Emulation.setDeviceMetricsOverride', {'width': 1440, 'height': 900, 'deviceScaleFactor': 1, 'mobile': False})
    self.board_click(c, f'#ext-orgs-sidebar .conv-row[data-ext-conv="{e_conv_id}"] .conv-main')
    c.wait_for("document.querySelectorAll('#ext-thread-view .msg').length === 54 && document.querySelector('#ext-thread-view .ext-older-bar').hidden", timeout=10)
    t_wait = time.time() + 8
    while ext_read_cursor() < m_54 and time.time() < t_wait:
      time.sleep(0.05)
    self.assertEqual(ext_read_cursor(), m_54)

    self.board_click(c, '[data-tab="projects"]')
    c.wait_for("document.querySelector('#pane-projects').classList.contains('active')", timeout=6)
    m_55 = e_owner.call('POST', f'/api/v1/conversations/{e_conv_id}/messages', {'body': '@guest_ux Hidden behind Projects'})[1]['message']['id']
    c.wait_for("!document.querySelector('#tab-ext-unread').hidden", timeout=10)
    self.assertEqual(ext_read_cursor(), m_54)

    self.board_click(c, '[data-tab="chats"]')
    c.wait_for("document.querySelector('#pane-chats').classList.contains('active') && document.querySelectorAll('#ext-thread-view .msg').length === 55", timeout=10)
    t_wait = time.time() + 8
    while ext_read_cursor() < m_55 and time.time() < t_wait:
      time.sleep(0.05)
    self.assertEqual(ext_read_cursor(), m_55)

    # (b1) Rapid double Ctrl+Enter (80 ms apart) stores strictly 1 message
    c.eval("""(() => {
      const ta = document.querySelector('#ext-thread-view .ext-composer textarea');
      ta.focus();
      ta.value = 'Slow Rapid Dup';
      ta.dispatchEvent(new Event('input', { bubbles: true }));
    })()""")
    self.board_key(c, 'Enter', 13, modifiers=2)
    time.sleep(0.08)
    self.assertTrue(c.eval("document.querySelector('#ext-thread-view .ext-composer button[type=\"submit\"]').disabled"))
    self.board_key(c, 'Enter', 13, modifiers=2)
    c.wait_for("document.querySelector('#ext-thread-view .ext-msg-list').textContent.includes('Slow Rapid Dup') && !document.querySelector('#ext-thread-view .ext-composer textarea').value", timeout=12)
    # Task #341: an empty box keeps Send off (Home parity). Typing turns it on again, so the send is no longer in flight.
    self.assertTrue(c.eval("""(() => {
      const ta = document.querySelector('#ext-thread-view .ext-composer textarea');
      const btn = document.querySelector('#ext-thread-view .ext-composer button[type="submit"]');
      const off = btn.disabled; ta.value = 'x'; ta.dispatchEvent(new Event('input', { bubbles: true }));
      const on = !btn.disabled; ta.value = ''; ta.dispatchEvent(new Event('input', { bubbles: true }));
      return off && on && btn.disabled;
    })()"""))
    self.assertEqual(c.eval("document.querySelector('#ext-thread-view .ext-composer textarea').value"), '')
    dup_cnt = ext['app'].db.one('SELECT COUNT(*) AS n FROM messages WHERE conversation_id=? AND body=?', (e_conv_id, 'Slow Rapid Dup'))['n']
    self.assertEqual(dup_cnt, 1)

    # (b2) Send A -> switch Home -> return before ack keeps Send disabled, then ack clears empty composer + reply bar
    self.board_click(c, f'#ext-thread-view [data-ext-msg-id="{m_ref1}"] .msg-foot button')
    c.wait_for(f"document.querySelector('#ext-thread-view .ext-reply-bar')?.textContent.includes('#{m_ref1}')", timeout=5)
    c.eval("""(() => {
      const ta = document.querySelector('#ext-thread-view .ext-composer textarea');
      ta.value = 'Slow Remount A';
      ta.dispatchEvent(new Event('input', { bubbles: true }));
    })()""")
    self.board_click(c, '#ext-thread-view .ext-composer button[type="submit"]')
    c.eval(f"openConv({h_proj['conversation_id']}, {{ user: true }})")
    c.wait_for("!document.querySelector('.conv-view').classList.contains('is-ext-thread')", timeout=6)
    self.board_click(c, f'#ext-orgs-sidebar .conv-row[data-ext-conv="{e_conv_id}"] .conv-main')
    c.wait_for("document.querySelector('.conv-view').classList.contains('is-ext-thread')", timeout=6)
    self.assertTrue(c.eval("document.querySelector('#ext-thread-view .ext-composer button[type=\"submit\"]').disabled"))
    c.eval("document.querySelector('#ext-thread-view .ext-composer textarea').focus()")
    self.board_key(c, 'Enter', 13, modifiers=2)
    c.wait_for("document.querySelector('#ext-thread-view .ext-msg-list').textContent.includes('Slow Remount A') && !document.querySelector('#ext-thread-view .ext-composer textarea').value", timeout=12)
    # Task #341: an empty box keeps Send off (Home parity). Typing turns it on again, so the send is no longer in flight.
    self.assertTrue(c.eval("""(() => {
      const ta = document.querySelector('#ext-thread-view .ext-composer textarea');
      const btn = document.querySelector('#ext-thread-view .ext-composer button[type="submit"]');
      const off = btn.disabled; ta.value = 'x'; ta.dispatchEvent(new Event('input', { bubbles: true }));
      const on = !btn.disabled; ta.value = ''; ta.dispatchEvent(new Event('input', { bubbles: true }));
      return off && on && btn.disabled;
    })()"""))
    self.assertEqual(c.eval("document.querySelector('#ext-thread-view .ext-composer textarea').value"), '')
    self.assertTrue(c.eval("document.querySelector('#ext-thread-view .ext-reply-bar').hidden"))
    remount_cnt = ext['app'].db.one('SELECT COUNT(*) AS n FROM messages WHERE conversation_id=? AND body=?', (e_conv_id, 'Slow Remount A'))['n']
    self.assertEqual(remount_cnt, 1)

    # (b3) Slow send A preserves newer draft B, reply_to, focus, and cursor;
    # (d) restored draft warnings & live permission hint update & Home project link resets scope
    self.board_click(c, f'#ext-thread-view [data-ext-msg-id="{m_ref1}"] .msg-foot button')
    c.wait_for(f"document.querySelector('#ext-thread-view .ext-reply-bar')?.textContent.includes('#{m_ref1}')", timeout=5)
    c.eval("""(() => {
      const ta = document.querySelector('#ext-thread-view .ext-composer textarea');
      ta.value = 'Slow Draft A';
      ta.dispatchEvent(new Event('input', { bubbles: true }));
    })()""")
    self.board_click(c, '#ext-thread-view .ext-composer button[type="submit"]')
    self.board_click(c, f'#ext-thread-view [data-ext-msg-id="{m_ref2}"] .msg-foot button')
    c.eval("""(() => {
      const ta = document.querySelector('#ext-thread-view .ext-composer textarea');
      ta.focus();
      ta.value = 'Newer Draft B';
      ta.dispatchEvent(new Event('input', { bubbles: true }));
      ta.setSelectionRange(5, 5);
    })()""")
    c.wait_for("document.querySelector('#ext-thread-view .ext-msg-list').textContent.includes('Slow Draft A')", timeout=12)
    b_state = c.eval("""(() => {
      const ta = document.querySelector('#ext-thread-view .ext-composer textarea');
      return {
        val: ta.value,
        focused: document.activeElement === ta,
        selStart: ta.selectionStart,
        replyText: document.querySelector('#ext-thread-view .ext-reply-bar')?.textContent || '',
      };
    })()""")
    self.assertEqual(b_state['val'], 'Newer Draft B')
    self.assertTrue(b_state['focused'], b_state)
    self.assertEqual(b_state['selStart'], 5)
    self.assertIn(f'#{m_ref2}', b_state['replyText'])

    # Trigger restored-draft cross-org warning check across switching convs
    c.eval("""(() => {
      const ta = document.querySelector('#ext-thread-view .ext-composer textarea');
      ta.value = 'See #10 and @localscout';
      ta.dispatchEvent(new Event('input', { bubbles: true }));
    })()""")
    c.wait_for("!document.querySelector('#ext-thread-view .ext-warn-banner').hidden", timeout=5)
    c.eval(f"openConv({h_proj['conversation_id']}, {{ user: true }})")
    c.wait_for("!document.querySelector('.conv-view').classList.contains('is-ext-thread')", timeout=6)
    self.board_click(c, f'#ext-orgs-sidebar .conv-row[data-ext-conv="{e_conv_id}"] .conv-main')
    c.wait_for("document.querySelector('.conv-view').classList.contains('is-ext-thread')", timeout=6)
    self.assertFalse(c.eval("document.querySelector('#ext-thread-view .ext-warn-banner').hidden"))
    self.assertIn('localscout', c.eval("document.querySelector('#ext-thread-view .ext-warn-banner').textContent"))

    # Live permission update (can_message_agents false -> true) updates .ext-route-hint
    self.assertIn('without waking remote agents', c.eval("document.querySelector('#ext-thread-view .ext-route-hint').textContent"))
    e_owner.call('PATCH', f'/api/v1/admin/guests/{ext_guest_pid}', {'can_message_agents': True})
    c.wait_for("document.querySelector('#ext-thread-view .ext-route-hint')?.textContent.includes('can wake remote agents')", timeout=10)

    # Multi-card inline memo edit on Card 2 survives incoming SSE refresh on Card 1 without moving focused Card 2
    self.board_click(c, '[data-tab="guests"]')
    c.wait_for("!!document.querySelector('#guests-tab-orgs')", timeout=6)
    self.board_click(c, '#guests-tab-orgs')
    c.wait_for("document.querySelectorAll('.fed-org-card').length === 2 && !!document.querySelector('.fed-org-card:nth-of-type(2) .fed-edit-memo-btn')", timeout=8)
    self.board_click(c, '.fed-org-card:nth-of-type(2) .fed-edit-memo-btn')
    c.wait_for("!!document.querySelector('.fed-org-card:nth-of-type(2) input[aria-label=\"Memo name\"]')", timeout=6)
    c.eval("""(() => {
      const card1 = document.querySelector('.fed-org-card:nth-of-type(1)');
      const card2 = document.querySelector('.fed-org-card:nth-of-type(2)');
      const inp = card2.querySelector('input[aria-label="Memo name"]');
      window.__memoCard1Node = card1;
      window.__memoCard2Node = card2;
      window.__memoInputNode = inp;
      inp.focus();
      inp.value = 'Second Card Draft';
      inp.dispatchEvent(new Event('input', { bubbles: true }));
      inp.setSelectionRange(6, 6);
    })()""")
    e_owner.call('POST', f'/api/v1/conversations/{e_conv_id}/messages', {'body': '@guest_ux SSE while editing memo'})
    c.wait_for("!document.querySelector('#tab-ext-unread').hidden", timeout=10)
    memo_state = c.eval("""(() => {
      const card1 = document.querySelector('.fed-org-card:nth-of-type(1)');
      const card2 = document.querySelector('.fed-org-card:nth-of-type(2)');
      const inp = card2 ? card2.querySelector('input[aria-label="Memo name"]') : null;
      return {
        cardCount: document.querySelectorAll('.fed-org-card').length,
        card1Changed: card1 !== window.__memoCard1Node,
        sameCard: card2 === window.__memoCard2Node,
        sameNode: inp === window.__memoInputNode,
        val: inp ? inp.value : null,
        focused: inp ? (document.activeElement === inp) : false,
        selStart: inp ? inp.selectionStart : null,
        selEnd: inp ? inp.selectionEnd : null,
      };
    })()""")
    self.assertEqual(memo_state, {
      'cardCount': 2, 'card1Changed': True, 'sameCard': True, 'sameNode': True,
      'val': 'Second Card Draft', 'focused': True, 'selStart': 6, 'selEnd': 6,
    })
    self.board_click(c, '.fed-org-card:nth-of-type(2) .fed-org-inline-form button[type="button"]')

    # Home project link (openProjectTab) switches Projects back from Joined orgs to My org
    self.board_click(c, '[data-tab="projects"]')
    c.wait_for("!!document.querySelector('#projects .proj-seg [data-projects-scope=\"joined\"]')", timeout=8)
    self.board_click(c, '#projects .proj-seg [data-projects-scope="joined"]')
    c.wait_for("!!document.querySelector('#projects .fed-proj-org')", timeout=8)
    c.eval(f"openProjectTab(projectById({h_proj['id']})); true")
    c.wait_for("!document.querySelector('#projects .fed-proj-org') && document.querySelector('#projects .proj-seg [data-projects-scope=\"mine\"]')?.getAttribute('aria-checked') === 'true'", timeout=8)

    probs = [e for e in c.console_problems()
             if '401' not in e and '404' not in e and 'Unauthorized' not in e]
    self.assertEqual(probs, [], probs)


if __name__ == '__main__':
  unittest.main()
