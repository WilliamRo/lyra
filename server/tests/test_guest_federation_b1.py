"""Task #310 Batch 1: Trusted HTTPS origins, 90-day revocable guest shell auth, closed CORS & 20+ guest perf."""
import http.client
import json
import sys
import threading
import time
from pathlib import Path
from unittest import mock
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_mcp_task253 import PNG
from test_server import Client, PASSWORD, ServerCase
from lyra_server.events import ApiError
from lyra_server.guest_redact import MASK, mask_credentials
from lyra_server.guest_tokens import guest_shell_origin_hash, guest_shell_session_hash


TRUSTED_HOME = 'https://home.example'
TRUSTED_PORT = 'https://friend.example:8443'
UNTRUSTED_ORIGIN = 'https://evil.example'


def _read_sse_until(resp, predicate, *, timeout=4.0):
  """Read SSE lines up to timeout without closing early until predicate(events) holds."""
  lines = []
  deadline = time.monotonic() + timeout
  cur = {}
  events = []
  sock = resp.fp.raw._sock if hasattr(resp.fp, 'raw') and hasattr(resp.fp.raw, '_sock') else None
  while time.monotonic() < deadline:
    if sock is not None:
      sock.settimeout(max(0.05, deadline - time.monotonic()))
    try:
      raw = resp.fp.readline()
    except OSError:
      break
    if not raw:
      break
    line = raw.decode('utf-8', 'replace').rstrip('\r\n')
    lines.append(line)
    if line == '':
      if cur:
        events.append(cur)
        cur = {}
        if predicate(events):
          return events
      continue
    if line.startswith(':'):
      continue
    k, _, v = line.partition(':')
    v = v[1:] if v.startswith(' ') else v
    cur[k] = v
  if cur:
    events.append(cur)
  return events


class _CountingLock:
  def __init__(self, inner):
    self.inner = inner
    self.count = 0

  def acquire(self, *args, **kwargs):
    self.count += 1
    return self.inner.acquire(*args, **kwargs)

  def release(self):
    return self.inner.release()

  def __enter__(self):
    self.count += 1
    return self.inner.__enter__()

  def __exit__(self, *exc):
    return self.inner.__exit__(*exc)


class _GuestFederationBase(ServerCase):
  """Shared setup and helpers. No tests of its own: subclasses are the test classes, each with its own server, so
  Fast CI's per-class shards stay balanced (Task #335)."""
  overrides = {'LYRA_GUEST_TRUSTED_ORIGINS': 'https://env.example'}

  def setUp(self):
    super().setUp()
    with self.app.guest_origin_transaction() as c:
      c.execute('DELETE FROM guest_shell_origins')
      c.execute("DELETE FROM owner_prefs WHERE key='guest_trusted_origins'")
      c.execute('DELETE FROM web_sessions')
    with self.app._guest_limit_lock:
      self.app._shell_session_touches.clear()
      self.app._guest_last_used.clear()
      self.app._guest_sse_by_principal.clear()
      self.app._guest_sse_slots.clear()
      self.app._guest_sse_total = 0
    self.clock.advance(1000)

  def _http_raw(self, method, path, headers=None, body=None, timeout=5):
    u = urlsplit(self.base)
    conn = http.client.HTTPConnection(u.hostname, u.port, timeout=timeout)
    data = json.dumps(body).encode() if isinstance(body, dict) else body
    pairs = list(headers.items()) if isinstance(headers, dict) else list(headers or ())
    if isinstance(body, dict) and not any(k.lower() == 'content-type' for k, _ in pairs):
      pairs.append(('Content-Type', 'application/json'))
    conn.putrequest(method, path)
    if data is not None and not any(k.lower() == 'content-length' for k, _ in pairs):
      pairs.append(('Content-Length', str(len(data))))
    for k, v in pairs:
      conn.putheader(k, v)
    conn.endheaders(data)
    resp = conn.getresponse()
    raw = resp.read()
    hdr_pairs = resp.getheaders()
    conn.close()
    parsed = json.loads(raw) if raw and resp.getheader('Content-Type', '').startswith('application/json') else raw
    return resp.status, hdr_pairs, parsed

  def _open_sse(self, path, headers=None):
    u = urlsplit(self.base)
    conn = http.client.HTTPConnection(u.hostname, u.port, timeout=5)
    conn.request('GET', path, headers=headers or {})
    resp = conn.getresponse()
    return conn, resp

  def _signup(self, owner, username, *, project_ids=(), task_ids=(), can_message_agents=False):
    code = self.api(owner, 'POST', 'admin/guests/invites', {
      'label': username,
      'project_ids': list(project_ids),
      'task_ids': list(task_ids),
      'can_message_agents': can_message_agents,
    })['code']
    client = Client(self.base)
    user = self.api(client, 'POST', 'auth/guest/signup', {
      'code': code, 'username': username, 'password': PASSWORD,
    })['user']
    client.pid = user['principal_id']
    client.username = username
    self._trust(owner, client, TRUSTED_HOME)
    return client

  def _trust(self, owner, guest, origin):
    return self.api(owner, 'PATCH', f'admin/guests/{guest.pid}', {'trusted_origin': origin})

  def _shell_login(self, username, origin=TRUSTED_HOME, *, password=PASSWORD, remember=True, expected=200):
    c = Client(self.base, origin=origin)
    res = self.api(c, 'POST', 'auth/guest/shell-login', {
      'username': username, 'password': password, 'remember': remember,
    }, expected=expected)
    if expected == 200:
      c.token = res['token']
      c.pid = res['user']['principal_id']
    return c, res


class GuestFederationB1Tests(_GuestFederationBase):
  def test_trusted_origins_validation_crud_env_merge_and_wipe(self):
    owner = self.owner()
    agent = self.agent(owner, 'origagent')
    proj = self.api(owner, 'POST', 'projects', {'name': 'OriginProj', 'member_ids': [agent.pid]})['project']
    g = self._signup(owner, 'origguest', project_ids=[proj['id']])

    # Only Owner (cookie ADMIN_API) may manage trusted origins.
    self.assertEqual(self.api(g, 'GET', 'admin/guests/trusted-origins', expected=403)['error'], 'forbidden')
    self.assertEqual(self.api(agent, 'GET', 'admin/guests/trusted-origins', expected=403)['error'], 'admin_only')
    anon = Client(self.base, origin=None)
    self.assertEqual(self.api(anon, 'GET', 'admin/guests/trusted-origins', expected=401)['error'], 'login_required')

    # Env fallback is surfaced automatically with db_origins / env_origins metadata.
    view0 = self.api(owner, 'GET', 'admin/guests/trusted-origins')
    self.assertEqual(view0['origins'], ['https://env.example'])
    self.assertEqual(view0['db_origins'], [])
    self.assertEqual(view0['env_origins'], ['https://env.example'])

    # Strict validation rejects HTTP, wildcards, null, userinfo, paths, queries, fragments, bad ports, extra keys.
    for bad in (
      'http://home.example',
      'https://*.home.example',
      'null',
      'https://user@home.example',
      'https://home.example/path',
      'https://home.example/',
      'https://home.example?q=1',
      'https://home.example#frag',
      'https://bad host.example',
      'https://home.example:99999',
      '',
      123,
    ):
      self.assertEqual(self.api(owner, 'PATCH', f'admin/guests/{g.pid}',
                                {'trusted_origin': bad}, expected=422)['error'], 'bad_origin')
    self.assertTrue(view0['legacy'])
    for method in ('POST', 'DELETE'):
      self.assertEqual(self.api(owner, method, 'admin/guests/trusted-origins',
                                {'origin': TRUSTED_HOME}, expected=410)['error'], 'use_per_guest_origin')

    # Normalization lowercases and strips :443, keeps explicit non-443 ports and IPv6.
    for raw, canonical in (('https://[::1]:8443', 'https://[::1]:8443'), (TRUSTED_PORT, TRUSTED_PORT),
                           (' HTTPS://Home.Example:443 ', TRUSTED_HOME)):
      self._trust(owner, g, raw)
      self.assertEqual(self.api(owner, 'GET', f'admin/guests/{g.pid}')['trusted_origin'], canonical)

    sibling = self._signup(owner, 'origsibling')
    self._trust(owner, sibling, TRUSTED_PORT)
    shell_env, _ = self._shell_login('origguest', origin='https://env.example')
    shell_a, _ = self._shell_login('origguest')
    shell_b, _ = self._shell_login('origsibling', origin=TRUSTED_PORT)
    mcp_client = Client(self.base, origin=TRUSTED_HOME)
    mcp_client.token = self.api(g, 'PATCH', 'me/guest-token', {'enabled': True})['token']
    self.assertEqual(self.api(mcp_client, 'GET', 'me')['id'], g.pid)
    self.assertIsNone(mcp_client.last_headers.get('Access-Control-Allow-Origin'))
    self._shell_login('origguest', origin=TRUSTED_PORT, expected=403)
    self._shell_login('origsibling', origin=TRUSTED_HOME, expected=403)
    self.assertEqual(self.api(shell_env, 'GET', 'me')['id'], g.pid)

    # Open live SSE stream for origin A.
    conn_a, resp_a = self._open_sse('/api/v1/events?resume=2', headers={
      'Origin': TRUSTED_HOME, 'Authorization': f'Bearer {shell_a.token}',
    })
    try:
      self.assertEqual(resp_a.status, 200)
      self.assertEqual(resp_a.getheader('Access-Control-Allow-Origin'), TRUSTED_HOME)
      events_init = _read_sse_until(resp_a, lambda evs: any(e.get('event') == 'replay_end' for e in evs))
      self.assertTrue(any(e.get('event') == 'replay_end' for e in events_init))

      # Clearing this guest also revokes their environment-origin sessions.
      self._trust(owner, g, None)
      self.assertEqual(shell_env.call('GET', '/api/v1/me')[0], 401)
      self.assertEqual(shell_a.call('GET', '/api/v1/me')[0], 403)
      hash_a = guest_shell_session_hash(TRUSTED_HOME, shell_a.token)
      self.assertIsNone(self.app.db.one('SELECT 1 FROM web_sessions WHERE id_hash=?', (hash_a,)))

      # Live SSE stream A gets signed-out immediately.
      events_end = _read_sse_until(resp_a, lambda evs: any(e.get('event') == 'signed-out' for e in evs), timeout=3.0)
      self.assertTrue(any(e.get('event') == 'signed-out' for e in events_end), events_end)
    finally:
      resp_a.close()
      conn_a.close()

    # Sibling sessions (cookie, origin B shell, MCP lyg_) all stay alive!
    self.assertEqual(g.call('GET', '/api/v1/auth/me')[0], 200)
    self.assertEqual(shell_b.call('GET', '/api/v1/me')[0], 200)
    self.assertEqual(mcp_client.call('GET', '/api/v1/me')[0], 200)
    self.assertIsNotNone(self.app.db.one('SELECT 1 FROM web_sessions WHERE id_hash=?',
                                         (guest_shell_session_hash(TRUSTED_PORT, shell_b.token),)))
    # Multiple guests sharing one origin use one slot. Replacing the sole binding frees its slot.
    with mock.patch('lyra_server.guest_tokens.TRUSTED_ORIGIN_CAP', 1):
      self._trust(owner, g, TRUSTED_PORT)
      self.assertEqual(self.api(owner, 'PATCH', f'admin/guests/{g.pid}',
                                {'trusted_origin': TRUSTED_HOME}, expected=422)['error'], 'too_many_origins')
      self.assertEqual(self.api(owner, 'GET', f'admin/guests/{g.pid}')['trusted_origin'], TRUSTED_PORT)
      self._trust(owner, sibling, None)
      self._trust(owner, g, TRUSTED_HOME)

  def test_shared_origin_change_and_revoke_scope_rollback_and_sse(self):
    owner = self.owner()
    g = self._signup(owner, 'shared_a')
    other = self._signup(owner, 'shared_b')
    sibling, _ = self._shell_login(other.username, remember=False)
    mcp = Client(self.base, origin=None)
    mcp.token = self.api(g, 'PATCH', 'me/guest-token', {'enabled': True})['token']
    path = f'admin/guests/{g.pid}'
    for action in ('change', 'revoke', 'clear'):
      self._trust(owner, g, TRUSTED_HOME)
      sh, _ = self._shell_login(g.username, remember=False)
      env, _ = self._shell_login(g.username, origin='https://env.example')
      self.clock.advance(65)
      cached = self.app.guest_shell_bearer(sh.token, TRUSTED_HOME, '127.0.0.1')
      sid = cached['shell_session_hash']
      self.assertIn(sid, self.app._shell_session_touches)
      self.api(sibling, 'GET', 'me')
      sibling_sid = guest_shell_session_hash(TRUSTED_HOME, sibling.token)

      # Same normalized binding, an omitted field and a rolled-back multi-field PATCH preserve sessions.
      self._trust(owner, g, 'https://HOME.example:443')
      self.api(owner, 'PATCH', path, {'can_message_agents': True})
      self.api(owner, 'PATCH', path, {'trusted_origin': TRUSTED_PORT, 'task_ids': [-1]}, expected=422)
      self.assertIsNone(self.app.is_trusted_guest_origin(TRUSTED_PORT))
      self.assertIn(sid, self.app._shell_session_touches)
      detail = self.api(owner, 'GET', path)
      self.assertEqual(detail['shell_sessions'], {'active_count': 2, 'last_used_at': self.clock()})
      conn, resp = self._open_sse('/api/v1/events?resume=2', headers={
        'Origin': TRUSTED_HOME, 'Authorization': f'Bearer {sh.token}',
      })
      try:
        self.assertEqual(resp.status, 200)
        first = _read_sse_until(resp, lambda events: events[-1].get('event') == 'replay_end')
        self.assertEqual(first[-1]['event'], 'replay_end')
        if action == 'revoke':
          for who, code in ((g, 403), (sh, 401), (mcp, 401)):
            self.api(who, 'POST', path + '/shell-sessions/revoke', {}, expected=code)
            self.assertIsNone(who.last_headers.get('Access-Control-Allow-Origin'))
          self.assertEqual(self.api(owner, 'POST', path + '/shell-sessions/revoke', {}), {
            'revoked_count': 2, 'shell_sessions': {'active_count': 0, 'last_used_at': None}})
          self.assertEqual(self.api(owner, 'POST', path + '/shell-sessions/revoke', {})['revoked_count'], 0)
          self.assertEqual(self.api(owner, 'GET', path)['trusted_origin'], TRUSTED_HOME)
        else:
          self._trust(owner, g, TRUSTED_PORT if action == 'change' else None)
        end = _read_sse_until(resp, lambda events: events[-1].get('event') == 'signed-out', timeout=3)
        self.assertEqual(end[-1]['event'], 'signed-out')
      finally:
        resp.close()
        conn.close()
      self.assertNotIn(sid, self.app._shell_session_touches)
      self.assertIn(sibling_sid, self.app._shell_session_touches)
      self.api(sh, 'GET', 'me', expected=401)
      self.api(env, 'GET', 'me', expected=401)
      for client in (sibling, mcp):
        self.assertEqual(self.api(client, 'GET', 'me')['id'], other.pid if client is sibling else g.pid)
      self.api(g, 'GET', 'auth/me')
      with self.assertRaises(ApiError) as denied:
        self.app.guest_post(cached, 1, {'body': 'revoked'}, 'guest_api')
      self.assertEqual(denied.exception.status, 401)

  def test_origin_membership_cache_and_per_guest_reauthorization(self):
    owner = self.owner()
    a = self._signup(owner, 'bound_a')
    b = self._signup(owner, 'bound_b')
    self._trust(owner, b, TRUSTED_PORT)

    def preflight(origin, expected):
      st, pairs, _ = self._http_raw('OPTIONS', '/api/v1/me', headers={
        'Origin': origin, 'Access-Control-Request-Method': 'GET'})
      self.assertEqual(st, expected)
      self.assertEqual(dict(pairs).get('Access-Control-Allow-Origin'), origin if expected == 204 else None)

    spy = _CountingLock(self.app.db.lock)
    with mock.patch.object(self.app.db, 'lock', spy):
      preflight(TRUSTED_HOME, 204)
      preflight(TRUSTED_PORT, 204)
      preflight('https://env.example', 204)
      preflight(UNTRUSTED_ORIGIN, 403)
    self.assertEqual(spy.count, 0)
    self.api(owner, 'DELETE', f'admin/guests/{a.pid}')
    preflight(TRUSTED_HOME, 403)
    self.api(owner, 'POST', f'admin/guests/{a.pid}/enable', {})
    preflight(TRUSTED_HOME, 204)
    sh, _ = self._shell_login(a.username)
    saved = self.app.guest_shell_bearer(sh.token, TRUSTED_HOME, '127.0.0.1')
    # Simulate a surviving pre-v45 session. The union still permits the origin for B.
    self._trust(owner, b, TRUSTED_HOME)
    with self.app.guest_origin_transaction() as c:
      c.execute('UPDATE guest_shell_origins SET origin=? WHERE principal_id=?', (TRUSTED_PORT, a.pid))
    preflight(TRUSTED_HOME, 204)
    self.api(sh, 'GET', 'me', expected=401)
    self._shell_login(a.username, expected=403)
    with self.app.db.lock:
      self.assertFalse(self.app.guest_shell_session_valid(self.app.db.conn, saved))
      self.assertFalse(self.app.guest_shell_session_valid(self.app.db.conn, dict(saved, id=b.pid)))
    self.assertEqual(self.api(owner, 'GET', f'admin/guests/{a.pid}')['shell_sessions']['active_count'], 0)
    with self.assertRaises(ApiError) as denied:
      self.app.mark_read(saved, 1, 1)
    self.assertEqual(denied.exception.status, 401)

  def test_guest_shell_login_90_day_expiry_isolation_and_logout(self):
    owner = self.owner()
    sibling = self._signup(owner, 'shellsibling')
    self._trust(owner, sibling, TRUSTED_PORT)
    proj = self.api(owner, 'POST', 'projects', {'name': 'ShellProj', 'member_ids': []})['project']
    g = self._signup(owner, 'shellguest', project_ids=[proj['id']], can_message_agents=True)

    # Untrusted / null / HTTP origin rejected cleanly with no CORS headers.
    for bad_origin in (None, 'null', 'http://home.example', UNTRUSTED_ORIGIN):
      hdrs = {'Origin': bad_origin} if bad_origin is not None else {}
      st, pairs, err = self._http_raw('POST', '/api/v1/auth/guest/shell-login', headers=hdrs,
                                      body={'username': 'shellguest', 'password': PASSWORD, 'remember': True})
      self.assertEqual(st, 403, (bad_origin, err))
      self.assertEqual(err['error'], 'origin_not_allowed')
      self.assertFalse(any(k.lower().startswith('access-control-') for k, _ in pairs))

    # Leave MCP guest_tokens at default disabled/ceiling='read_only' & toggle disabled explicitly:
    # shell-login still works independently of MCP ceiling!
    self.api(owner, 'PATCH', f'admin/guests/{g.pid}', {'api_ceiling': 'disabled'})
    t0 = self.clock()
    sh_persist, login_res = self._shell_login('shellguest', origin=TRUSTED_HOME, remember=True)
    self.assertRegex(sh_persist.token, r'^lygs_[\w-]{43}$')
    self.assertEqual(sh_persist.last_headers['Cache-Control'], 'no-store')
    self.assertIsNone(sh_persist.last_headers.get('Set-Cookie'))
    self.assertEqual(self.settings.remember_me_days, 30)
    self.assertTrue(login_res['persistent'])
    self.assertAlmostEqual(login_res['expires_at'], t0 + 90 * 86400, places=3)
    self.assertEqual(login_res['capabilities']['shell_remember_days'], 90)
    self.assertEqual(login_res['federation_version'], 1)

    # Non-persistent shell login has 12h rolling expiry capped at 90d from creation.
    sh_ephem, eph_res = self._shell_login('shellguest', origin=TRUSTED_HOME, remember=False)
    self.assertFalse(eph_res['persistent'])
    self.assertAlmostEqual(eph_res['expires_at'], t0 + 12 * 3600, places=3)

    # Token is origin-bound: presenting shell A token with Origin B returns 401.
    wrong_origin = Client(self.base, origin=TRUSTED_PORT)
    wrong_origin.token = sh_persist.token
    self.assertEqual(self.api(wrong_origin, 'GET', 'me', expected=401)['error'], 'guest_token_invalid')

    # Check policy_hooks blocking & redaction on lygs_* tokens.
    self.assertEqual(mask_credentials(sh_persist.token), MASK)
    self.assertEqual(
      self.api(owner, 'POST', f"conversations/{proj['conversation_id']}/messages",
               {'body': sh_persist.token}, expected=422)['error'],
      'credential_rejected',
    )

    # Shell tokens are hard-blocked from admin, board, MCP, and cookie auth routes.
    for method, path in (
      ('GET', 'admin/guests'),
      ('GET', 'board'),
      ('GET', 'auth/me'),
      ('GET', 'me/guest-token'),
      ('POST', 'auth/login'),
      ('POST', 'auth/guest/login'),
      ('POST', 'auth/logout'),
      ('POST', 'me/guest-token/rotate'),
    ):
      st, pairs, err = self._http_raw(method, f'/api/v1/{path}', headers={
        'Origin': TRUSTED_HOME, 'Authorization': f'Bearer {sh_persist.token}',
      }, body={} if method == 'POST' else None)
      self.assertEqual(st, 401, (method, path, err))
      self.assertFalse(any(k.lower().startswith('access-control-') for k, _ in pairs))
    self.assertEqual(self._http_raw('POST', '/mcp', headers={
      'Origin': TRUSTED_HOME, 'Authorization': f'Bearer {sh_persist.token}',
    }, body={'jsonrpc': '2.0', 'id': 1, 'method': 'initialize'})[0], 401)

    # Persistent 90-day session has no infinite auto-renewal: advancing 89d keeps it valid; advancing past 90d expires it!
    self.clock.advance(89 * 86400)
    self.assertEqual(self.api(sh_persist, 'GET', 'me')['id'], g.pid)
    # Ephemeral token expired at 12h (never extended while unused).
    self.assertEqual(self.api(sh_ephem, 'GET', 'me', expected=401)['error'], 'guest_token_invalid')
    self.clock.advance(86400 + 5)
    self.assertEqual(self.api(sh_persist, 'GET', 'me', expected=401)['error'], 'guest_token_invalid')

    # Fresh rolling token respects 90d hard cap even if actively used.
    sh_roll, _ = self._shell_login('shellguest', origin=TRUSTED_HOME, remember=False)
    for _ in range(4):
      self.clock.advance(6 * 3600)
      self.assertEqual(self.api(sh_roll, 'GET', 'me')['id'], g.pid)
    sh_roll2, _ = self._shell_login('shellguest', origin=TRUSTED_HOME, remember=False)
    self.app.flush_guest_activity(force=True)
    sid_roll2 = guest_shell_session_hash(TRUSTED_HOME, sh_roll2.token)
    with self.app.db.tx() as c:
      created = c.execute('SELECT created_at FROM web_sessions WHERE id_hash=?', (sid_roll2,)).fetchone()[0]
      c.execute('UPDATE web_sessions SET created_at=?, last_seen_at=?, expires_at=? WHERE id_hash=?',
                (created - (89 * 86400 + 20 * 3600), self.clock() - 100, self.clock() + 3600, sid_roll2))
    self.assertEqual(self.api(sh_roll2, 'GET', 'me')['id'], g.pid)
    self.clock.advance(5 * 3600)
    self.assertEqual(self.api(sh_roll2, 'GET', 'me', expected=401)['error'], 'guest_token_invalid')

    # Owner's initial cookie expired during the 90-day jump; re-authenticate Owner cleanly.
    owner = self.owner()

    # Shell logout deletes only that session and terminates its live SSE immediately.
    sh_live, _ = self._shell_login('shellguest', origin=TRUSTED_HOME, remember=True)
    sh_sibling, _ = self._shell_login('shellguest', origin=TRUSTED_HOME, remember=True)
    conn_s, resp_s = self._open_sse('/api/v1/events?resume=2', headers={
      'Origin': TRUSTED_HOME, 'Authorization': f'Bearer {sh_live.token}',
    })
    try:
      _read_sse_until(resp_s, lambda evs: any(e.get('event') == 'replay_end' for e in evs))
      self.assertEqual(self.api(sh_live, 'POST', 'auth/guest/shell-logout', {}), {'ok': True})
      self.assertEqual(self.api(sh_live, 'GET', 'me', expected=401)['error'], 'guest_token_invalid')
      self.assertEqual(self.api(sh_sibling, 'GET', 'me')['id'], g.pid)
      evs = _read_sse_until(resp_s, lambda evs: any(e.get('event') == 'signed-out' for e in evs), timeout=3.0)
      self.assertTrue(any(e.get('event') == 'signed-out' for e in evs), evs)
    finally:
      resp_s.close()
      conn_s.close()

    # Password reset, reset-code redemption, and disable_guest kill remaining shell sessions.
    self.app.reset_password('shellguest', PASSWORD + '-upd1')
    self.assertEqual(self.api(sh_sibling, 'GET', 'me', expected=401)['error'], 'guest_token_invalid')

    sh_reset, _ = self._shell_login('shellguest', origin=TRUSTED_HOME, password=PASSWORD + '-upd1', remember=True)
    rcode = self.api(owner, 'POST', f'admin/guests/{g.pid}/reset', {})['code']
    self.api(Client(self.base), 'POST', 'auth/guest/reset', {'code': rcode, 'password': PASSWORD + '-upd2'})
    self.assertEqual(self.api(sh_reset, 'GET', 'me', expected=401)['error'], 'guest_token_invalid')

    sh_dis, _ = self._shell_login('shellguest', origin=TRUSTED_HOME, password=PASSWORD + '-upd2', remember=True)
    self.api(owner, 'DELETE', f'admin/guests/{g.pid}')
    self.assertEqual(self.api(sh_dis, 'GET', 'me', expected=403)['error'], 'origin_not_allowed')

    # Failed shell-login triggers 429 + Retry-After header.
    self.api(owner, 'POST', f'admin/guests/{g.pid}/enable', {})
    self.clock.advance(905)
    for _ in range(5):
      self._shell_login('shellguest', origin=TRUSTED_HOME, password='wrong-password', expected=401)
    c429, res429 = self._shell_login('shellguest', origin=TRUSTED_HOME, password=PASSWORD + '-upd2', expected=429)
    self.assertEqual(res429['error'], 'too_many_attempts')
    self.assertGreaterEqual(int(c429.last_headers['Retry-After']), 1)

  def test_closed_guest_shell_cors_preflight_and_negative_isolation(self):
    owner = self.owner()
    agent = self.agent(owner, 'corsagent')
    proj = self.api(owner, 'POST', 'projects', {'name': 'CorsProj', 'member_ids': [agent.pid]})['project']
    task = self.api(owner, 'POST', f"projects/{proj['id']}/tasks",
                    {'title': 'CorsTask', 'assignee_ids': [agent.pid]})['task']
    g = self._signup(owner, 'corsguest', project_ids=[proj['id']])
    cid = proj['conversation_id']
    sh, _ = self._shell_login('corsguest', origin=TRUSTED_HOME, remember=True)

    # Positive OPTIONS preflights on closed allowlist.
    allowed_preflights = [
      ('/api/v1/auth/guest/shell-login', 'POST'),
      ('/api/v1/auth/guest/shell-logout', 'POST'),
      ('/api/v1/me', 'GET'),
      ('/api/v1/me/avatar', 'PATCH'),
      ('/api/v1/me/avatar', 'POST'),
      ('/api/v1/projects', 'GET'),
      (f"/api/v1/projects/{proj['id']}", 'GET'),
      ('/api/v1/avatars/sample.png', 'GET'),
      ('/api/v1/attachments/1', 'GET'),
      ('/api/v1/attachments/limits', 'GET'),
      ('/api/v1/conversations', 'GET'),
      (f'/api/v1/conversations/{cid}', 'GET'),
      (f'/api/v1/conversations/{cid}/messages', 'GET'),
      (f'/api/v1/conversations/{cid}/messages', 'POST'),
      (f'/api/v1/conversations/{cid}/pins', 'GET'),
      ('/api/v1/messages/search', 'GET'),
      ('/api/v1/messages/1/location', 'GET'),
      (f"/api/v1/tasks/{task['id']}/timeline", 'GET'),
      (f'/api/v1/conversations/{cid}/read', 'POST'),
      ('/api/v1/messages/1/reactions/%F0%9F%91%8D', 'PUT'),       # Task #335: joined-org reactions
      ('/api/v1/messages/1/reactions/%F0%9F%91%8D', 'DELETE'),
      ('/api/v1/events', 'GET'),
    ]
    for path, req_m in allowed_preflights:
      st, pairs, _ = self._http_raw('OPTIONS', path, headers={
        'Origin': TRUSTED_HOME,
        'Access-Control-Request-Method': req_m,
        'Access-Control-Request-Headers': 'Authorization, Content-Type',
      })
      self.assertEqual(st, 204, (path, req_m))
      hdrs = {k.lower(): v for k, v in pairs}
      self.assertEqual(hdrs.get('access-control-allow-origin'), TRUSTED_HOME)
      self.assertNotIn('access-control-allow-credentials', hdrs)
      self.assertIn('Origin', hdrs.get('vary', ''))
      self.assertIn('Retry-After', hdrs.get('access-control-expose-headers', ''))
      self.assertIn(req_m, hdrs.get('access-control-allow-methods', ''))

    # Preflights reject disallowed methods & untrusted origins with zero CORS headers.
    for path, req_m, origin, exp in (
      (f'/api/v1/conversations/{cid}/pins', 'POST', TRUSTED_HOME, 405),
      (f"/api/v1/projects/{proj['id']}", 'DELETE', TRUSTED_HOME, 405),
      ('/api/v1/me/avatar', 'PUT', TRUSTED_HOME, 405),
      ('/api/v1/admin/guests', 'GET', TRUSTED_HOME, 405),
      ('/api/v1/board', 'GET', TRUSTED_HOME, 405),
      ('/api/v1/auth/login', 'POST', TRUSTED_HOME, 405),
      ('/api/v1/auth/guest/login', 'POST', TRUSTED_HOME, 405),
      ('/api/v1/auth/logout', 'POST', TRUSTED_HOME, 405),
      ('/api/v1/me/guest-token', 'GET', TRUSTED_HOME, 405),
      ('/api/v1/agent/avatar', 'PATCH', TRUSTED_HOME, 405),
      ('/mcp', 'POST', TRUSTED_HOME, 405),
      ('/static/app.js', 'GET', TRUSTED_HOME, 405),
      ('/', 'GET', TRUSTED_HOME, 405),
      ('/api/v1/messages/1/reply', 'POST', TRUSTED_HOME, 405),
      ('/api/v1/messages/1/reactions/%F0%9F%91%8D', 'POST', TRUSTED_HOME, 405),
      ('/api/v1/messages/1/reactions/%F0%9F%91%8D', 'GET', TRUSTED_HOME, 405),
      ('/api/v1/messages/1/reactions/%F0%9F%91%8D', 'PUT', UNTRUSTED_ORIGIN, 403),
      ('/api/v1/me', 'GET', UNTRUSTED_ORIGIN, 403),
      ('/api/v1/me', 'GET', TRUSTED_HOME.upper(), 403),
      ('/api/v1/me', 'GET', 'null', 403),
      ('/api/v1/me', 'GET', 'http://home.example', 403),
    ):
      st, pairs, _ = self._http_raw('OPTIONS', path, headers={
        'Origin': origin, 'Access-Control-Request-Method': req_m,
      })
      self.assertEqual(st, exp, (path, req_m, origin))
      self.assertFalse(any(k.lower().startswith('access-control-') for k, _ in pairs), (path, pairs))
    _, err_upper = self._shell_login('corsguest', origin=TRUSTED_HOME.upper(), expected=403)
    self.assertEqual(err_upper['error'], 'origin_not_allowed')

    # Cookie sessions (both Owner and guest) NEVER receive CORS headers even with approved Origin.
    for browser_client in (owner, g):
      cookie = '; '.join(f'{c.name}={c.value}' for c in browser_client.jar)
      st, pairs, _ = self._http_raw('GET', '/api/v1/projects', headers={
        'Origin': TRUSTED_HOME, 'Cookie': cookie,
      })
      self.assertEqual(st, 200)
      self.assertFalse(any(k.lower().startswith('access-control-') for k, _ in pairs), pairs)

    # Ambient Owner cookie sent alongside Bearer lygs_ is ignored (resolves guest, NOT Owner).
    owner_cookie = '; '.join(f'{c.name}={c.value}' for c in owner.jar)
    st, pairs, me = self._http_raw('GET', '/api/v1/me', headers={
      'Origin': TRUSTED_HOME, 'Cookie': owner_cookie, 'Authorization': f'Bearer {sh.token}',
    })
    self.assertEqual(st, 200)
    self.assertEqual(me['id'], g.pid)
    hdrs = {k.lower(): v for k, v in pairs}
    self.assertEqual(hdrs.get('access-control-allow-origin'), TRUSTED_HOME)
    self.assertNotIn('access-control-allow-credentials', hdrs)

    # Duplicate Origin or duplicate Authorization headers are rejected cleanly.
    st_dup_o, pairs_dup_o, err_dup_o = self._http_raw('GET', '/api/v1/me', headers=[
      ('Origin', TRUSTED_HOME), ('Origin', TRUSTED_HOME), ('Authorization', f'Bearer {sh.token}'),
    ])
    self.assertEqual((st_dup_o, err_dup_o['error']), (403, 'origin_not_allowed'))
    self.assertFalse(any(k.lower().startswith('access-control-') for k, _ in pairs_dup_o))

    st_dup_a, _, err_dup_a = self._http_raw('GET', '/api/v1/me', headers=[
      ('Origin', TRUSTED_HOME),
      ('Authorization', f'Bearer {sh.token}'),
      ('Authorization', 'Bearer extra_token'),
    ])
    self.assertEqual((st_dup_a, err_dup_a['error']), (401, 'guest_token_invalid'))

  def test_guest_shell_projects_avatars_self_avatar_and_post(self):
    owner = self.owner()
    agent = self.agent(owner, 'projagent')
    proj = self.api(owner, 'POST', 'projects', {'name': 'WorkProj', 'member_ids': [agent.pid]})['project']
    task = self.api(owner, 'POST', f"projects/{proj['id']}/tasks",
                    {'title': 'WorkTask', 'assignee_ids': [agent.pid]})['task']
    cid = proj['conversation_id']
    # Upload project & agent avatars to verify guest_avatar access and db.lock release before read_bytes.
    st_up, p_av = owner.call('POST', f"/api/v1/admin/projects/{proj['id']}/avatar", PNG, {'Content-Type': 'image/png'})
    self.assertEqual(st_up, 200, p_av)
    p_av_name = p_av['url'].rsplit('/', 1)[1]
    self.api(owner, 'POST', f"conversations/{cid}/messages", {'body': 'hello in project'})

    g = self._signup(owner, 'workguest', project_ids=[proj['id']], can_message_agents=True)
    sh, _ = self._shell_login('workguest', origin=TRUSTED_HOME, remember=True)
    self.api(owner, 'PATCH', f'admin/guests/{g.pid}', {'api_ceiling': 'read_only'})
    mcp_tok = self.api(g, 'PATCH', 'me/guest-token', {'enabled': True})['token']
    mcp_b = Client(self.base, origin=None)
    mcp_b.token = mcp_tok

    # Both lygs_ and lyg_ see /me capabilities and scoped projects/detail/avatars; self_avatar is shell-only.
    _, sh_login_res = self._shell_login('workguest', origin=TRUSTED_HOME, remember=True)
    self.assertEqual(sh_login_res['capabilities']['self_avatar'], True)
    for client in (sh, mcp_b):
      me = self.api(client, 'GET', 'me')
      self.assertEqual(me['capabilities']['projects'], True)
      self.assertEqual(me['capabilities']['guest_sse'], True)
      self.assertEqual(me['capabilities']['avatars'], True)
      self.assertEqual(me['capabilities']['self_avatar'], client is sh)
      self.assertEqual(me['can_message_agents'], True)
      projects = self.api(client, 'GET', 'projects')['projects']
      self.assertEqual([p['id'] for p in projects], [proj['id']])
      detail = self.api(client, 'GET', f"projects/{proj['id']}")['project']
      self.assertEqual([t['id'] for t in detail['tasks']], [task['id']])
      raw_av = self.api(client, 'GET', f'avatars/{p_av_name}')
      self.assertEqual(raw_av, PNG)
      self.assertEqual(client.last_headers['Cache-Control'], 'private, no-store')
    mcp_get_me = mcp_b.call('POST', '/mcp', {
      'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call', 'params': {'name': 'get_me', 'arguments': {}},
    })[1]['result']['structuredContent']
    self.assertEqual(mcp_get_me['capabilities']['self_avatar'], False)

    # guest_avatar releases db.lock BEFORE read_avatar file read!
    observed_acquirable = []
    orig_read = self.app.read_avatar

    def spy_read(name):
      res = []
      def probe():
        acquired = self.app.db.lock.acquire(blocking=False)
        if acquired:
          self.app.db.lock.release()
        res.append(acquired)
      t = threading.Thread(target=probe)
      t.start()
      t.join(timeout=2)
      observed_acquirable.extend(res)
      return orig_read(name)

    with mock.patch.object(self.app, 'read_avatar', side_effect=spy_read):
      self.assertEqual(self.api(sh, 'GET', f'avatars/{p_av_name}'), PNG)
    self.assertEqual(observed_acquirable, [True])

    # Self-avatar updates on lygs_ (preset + PNG upload + guardrails); blocked on lyg_.
    self.assertEqual(self.api(mcp_b, 'PATCH', 'me/avatar', {'icon': 'star'}, expected=401)['error'], 'guest_token_invalid')
    self.assertEqual(self.api(sh, 'PATCH', 'me/avatar', {'display_name': 'Hack'}, expected=403)['error'], 'name_locked')
    self.assertEqual(self.api(sh, 'PATCH', 'me/avatar', {'principal_id': self.app.owner_principal()['id']}, expected=422)['error'], 'invalid_target')
    patched = self.api(sh, 'PATCH', 'me/avatar', {'icon': 'leaf', 'color': 'teal'})
    self.assertEqual(patched['avatar'], {'icon': 'leaf', 'color': 'teal'})
    st_self, self_up = sh.call('POST', '/api/v1/me/avatar', PNG, {'Content-Type': 'image/png'})
    self.assertEqual(st_self, 200, self_up)
    self_av_name = self_up['url'].rsplit('/', 1)[1]
    self.assertEqual(self.api(sh, 'GET', f'avatars/{self_av_name}'), PNG)
    # Avatar upload rate limit (10/3600s) emits 429 + Retry-After header.
    self.assertEqual(sh.last_headers['Access-Control-Allow-Origin'], TRUSTED_HOME)
    for _ in range(9):
      st_u, _ = sh.call('POST', '/api/v1/me/avatar', PNG, {'Content-Type': 'image/png'})
      self.assertEqual(st_u, 200)
    st_u429, err_u429 = sh.call('POST', '/api/v1/me/avatar', PNG, {'Content-Type': 'image/png'})
    self.assertEqual(st_u429, 429, err_u429)
    self.assertGreaterEqual(int(sh.last_headers['Retry-After']), 1)

    # Messaging (send + reply_to + /read + /location + transactional 429 Retry-After) works on lygs_.
    msgs = self.api(sh, 'GET', f'conversations/{cid}/messages')['messages']
    first_mid = msgs[0]['id']
    self.assertEqual(self.api(sh, 'GET', f'messages/{first_mid}/location')['conversation_id'], cid)
    self.assertEqual([e['kind'] for e in self.api(sh, 'GET', f"tasks/{task['id']}/timeline")['entries']], ['created'])
    sent = self.api(sh, 'POST', f'conversations/{cid}/messages', {'body': 'from shell', 'reply_to': first_mid})['message']
    self.assertEqual(sent['reply_to']['id'], first_mid)
    read_ack = self.api(sh, 'POST', f'conversations/{cid}/read', {'last_read_message_id': sent['id']})
    self.assertEqual(read_ack['last_read_message_id'], sent['id'])

    # 5 messages per minute per conv triggers transactional 429 with HTTP Retry-After header!
    for i in range(4):
      self.api(sh, 'POST', f'conversations/{cid}/messages', {'body': f'm{i}'})
    self.api(sh, 'POST', f'conversations/{cid}/messages', {'body': 'over'}, expected=429)
    self.assertGreaterEqual(int(sh.last_headers['Retry-After']), 1)

    # read_attachment & guest_avatar revalidate shell/token revocation inside db.lock (no TOCTOU bypass).
    st_att, att_view = owner.call('POST', '/api/v1/attachments', b'hello-att',
                                  {'X-Filename': 'note.txt', 'Content-Type': 'text/plain'})
    self.assertEqual(st_att, 200, att_view)
    aid = att_view['attachment']['id']
    self.api(owner, 'POST', f'conversations/{cid}/messages', {'body': 'with att', 'attachment_ids': [aid]})
    self.assertEqual(self.api(sh, 'GET', f'attachments/{aid}'), b'hello-att')
    cached_sh = self.app.guest_shell_bearer(sh.token, TRUSTED_HOME, '127.0.0.1')
    cached_lyg = self.app.guest_bearer(mcp_b.token, '127.0.0.1')
    self.api(sh, 'POST', 'auth/guest/shell-logout', {})
    self.api(g, 'PATCH', 'me/guest-token', {'enabled': False})
    for stale_principal in (cached_sh, cached_lyg):
      with self.assertRaises(ApiError) as av_cm:
        self.app.guest_avatar(stale_principal, p_av_name)
      self.assertEqual((av_cm.exception.status, av_cm.exception.code), (401, 'guest_token_invalid'))
      with self.assertRaises(ApiError) as at_cm:
        self.app.read_attachment(stale_principal, aid)
      self.assertEqual((at_cm.exception.status, at_cm.exception.code), (401, 'guest_token_invalid'))

  def test_twenty_guests_debounced_activity_lockfree_throttles_and_unified_sse_caps(self):
    owner = self.owner()
    proj = self.api(owner, 'POST', 'projects', {'name': 'ScaleProj', 'member_ids': []})['project']
    cid = proj['conversation_id']

    # Provision 22 linked guests.
    guests = []
    shells = []
    mcps = []
    for i in range(22):
      g = self._signup(owner, f'scale_g{i}', project_ids=[proj['id']])
      tok = self.api(g, 'PATCH', 'me/guest-token', {'enabled': True})['token']
      mc = Client(self.base, origin=None)
      mc.token = tok
      sh, _ = self._shell_login(f'scale_g{i}', origin=TRUSTED_HOME, remember=False)
      guests.append(g)
      mcps.append(mc)
      shells.append(sh)

    # All 22 guests authenticate & read concurrently-style without calling db.tx() (zero DB writes on read!).
    t0 = self.clock()
    with mock.patch.object(self.app.db, 'tx', wraps=self.app.db.tx) as tx_spy:
      for mc, sh in zip(mcps, shells):
        self.assertEqual(self.api(mc, 'GET', 'me')['id'], sh.pid)
        self.assertEqual(self.api(sh, 'GET', 'projects')['projects'][0]['id'], proj['id'])
    self.assertEqual(tx_spy.call_count, 0)

    # In-memory last_used_at is immediately visible in admin/guests & me/guest-token before SQLite flush.
    self.assertIsNone(self.app.db.one('SELECT last_used_at FROM guest_tokens WHERE principal_id=?', (guests[0].pid,))[0])
    admin_view = self.api(owner, 'GET', 'admin/guests')['guests']
    by_gid = {r['guest_id']: r for r in admin_view}
    for g in guests:
      self.assertEqual(by_gid[g.pid]['token_last_used_at'], t0)

    # Throttles take zero db.lock acquisitions.
    spy_lock = _CountingLock(self.app.db.lock)
    with mock.patch.object(self.app, 'db', wraps=self.app.db):
      with mock.patch.object(self.app.db, 'lock', spy_lock):
        self.app.charge_guest_read({'id': guests[0].pid})
        self.app.charge_guest_write({'id': guests[0].pid})
        self.app.charge_guest_sse_connect({'id': guests[0].pid})
    self.assertEqual(spy_lock.count, 0)

    # Debounced sweep_once flushes after >= 300s, and preserves active rolling shell sessions across prune_sessions!
    self.clock.advance(11 * 3600)
    self.api(shells[0], 'GET', 'me')  # updates rolling _shell_session_touches past 12h old deadline
    self.clock.advance(2 * 3600)      # now > original 12h expires_at (old DB expires_at < now), within new touched expiry!
    # Flush interval passed (>= 300s since last touch) AND prune_sessions runs in sweep_once:
    self.clock.advance(301)
    self.app.sweep_once()
    for g in guests:
      self.assertIsNotNone(self.app.db.one('SELECT last_used_at FROM guest_tokens WHERE principal_id=?', (g.pid,))[0])
    # Active rolling shell[0] must NOT have been pruned, and its last_seen_at flushed to SQLite!
    sh0_hash = guest_shell_session_hash(TRUSTED_HOME, shells[0].token)
    self.assertIsNotNone(self.app.db.one('SELECT last_seen_at FROM web_sessions WHERE id_hash=?', (sh0_hash,)))
    self.assertEqual(self.api(shells[0], 'GET', 'me')['id'], guests[0].pid)

    # Stop flushes remaining dirty timestamps even < 300s old, and rotation invalidates stale dirty timestamp.
    owner = self.owner()
    self.clock.advance(65)
    self.api(mcps[1], 'GET', 'me')
    old_g2_token = mcps[2].token
    self.api(mcps[2], 'GET', 'me')
    new_g2 = self.api(owner, 'POST', f'admin/guests/{guests[2].pid}/token/rotate', {}, expected=201)
    mcps[2].token = new_g2['token']
    g2_meta = next(r for r in self.api(owner, 'GET', 'admin/guests')['guests'] if r['guest_id'] == guests[2].pid)
    self.assertIsNone(g2_meta['token_last_used_at'])
    t_recent = self.clock()
    self.app.flush_guest_activity(force=True)
    self.assertEqual(
      self.app.db.one('SELECT last_used_at FROM guest_tokens WHERE principal_id=?', (guests[1].pid,))[0],
      t_recent,
    )
    self.assertIsNone(self.app.db.one('SELECT last_used_at FROM guest_tokens WHERE principal_id=?', (guests[2].pid,))[0])
    self.assertNotEqual(old_g2_token, mcps[2].token)

    # Unified SSE slot cap: 2 per guest across cookie + lygs_ + lyg_; 3rd gets 429 Retry-After: 15.
    owner = self.owner()
    g0, sh0, mc0 = guests[0], shells[0], mcps[0]
    self.api(g0, 'POST', 'auth/guest/login', {'username': g0.username, 'password': PASSWORD, 'remember': True})
    g0_cookie = '; '.join(f'{c.name}={c.value}' for c in g0.jar)
    s1_conn, s1_resp = self._open_sse('/api/v1/events?resume=2', headers={'Cookie': g0_cookie})
    s2_conn, s2_resp = self._open_sse('/api/v1/events?resume=2', headers={
      'Origin': TRUSTED_HOME, 'Authorization': f'Bearer {sh0.token}',
    })
    try:
      self.assertEqual(s1_resp.status, 200)
      self.assertEqual(s2_resp.status, 200)
      _read_sse_until(s1_resp, lambda evs: any(e.get('event') == 'replay_end' for e in evs))
      _read_sse_until(s2_resp, lambda evs: any(e.get('event') == 'replay_end' for e in evs))
      # 3rd SSE via lyg_ hits unified per-guest limit!
      st3, pairs3, err3 = self._http_raw('GET', '/api/v1/events?resume=2', headers={
        'Authorization': f'Bearer {mc0.token}',
      })
      self.assertEqual(st3, 429, err3)
      self.assertEqual(err3['error'], 'too_many_streams')
      hdrs3 = {k.lower(): v for k, v in pairs3}
      self.assertEqual(hdrs3.get('retry-after'), '15')

      # Live message invalidation delivers on lygs_ SSE, and token-based lyg_ SSE works + wakes on revoke.
      self.api(owner, 'POST', f'conversations/{cid}/messages', {'body': 'ping sse'})
      evs2 = _read_sse_until(s2_resp, lambda evs: any(e.get('event') == 'message' for e in evs), timeout=3.0)
      self.assertTrue(any(e.get('event') == 'message' for e in evs2), evs2)
    finally:
      s1_resp.close()
      s2_resp.close()
      s1_conn.close()
      s2_conn.close()

    # Closed sockets are reaped cleanly before next acquire without waiting for the 25s tick.
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline:
      self.app.reap_dead_guest_sse_slots()
      if self.app._guest_sse_by_principal.get(g0.pid, 0) == 0:
        break
      time.sleep(0.02)
    self.assertEqual(self.app._guest_sse_by_principal.get(g0.pid, 0), 0)

    # Also verify automatic lazy reaping on acquire when two closed sockets are still registered.
    s3_conn, s3_resp = self._open_sse('/api/v1/events?resume=2', headers={'Cookie': g0_cookie})
    s4_conn, s4_resp = self._open_sse('/api/v1/events?resume=2', headers={'Authorization': f'Bearer {mc0.token}'})
    _read_sse_until(s3_resp, lambda evs: any(e.get('event') == 'replay_end' for e in evs))
    _read_sse_until(s4_resp, lambda evs: any(e.get('event') == 'replay_end' for e in evs))
    s3_resp.close()
    s4_resp.close()
    s3_conn.close()
    s4_conn.close()
    # Immediate reconnect for g0 succeeds (200) via lazy dead-socket reaping even < 100ms after close!
    s5_conn = s5_resp = None
    for _ in range(10):
      s5_conn, s5_resp = self._open_sse('/api/v1/events?resume=2', headers={'Authorization': f'Bearer {mc0.token}'})
      if s5_resp.status == 200:
        break
      s5_resp.close()
      s5_conn.close()
      time.sleep(0.02)
    try:
      self.assertEqual(s5_resp.status, 200)
    finally:
      if s5_resp is not None:
        s5_resp.close()
      if s5_conn is not None:
        s5_conn.close()
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline:
      self.app.reap_dead_guest_sse_slots()
      if self.app._guest_sse_total == 0:
        break
      time.sleep(0.02)
    self.assertEqual(self.app._guest_sse_total, 0)

    # Test lyg_ SSE wakeup on token revoke AND global cap enforcement.
    with mock.patch.object(self.app.settings, 'guest_max_sse_total', 2):
      c_a, r_a = self._open_sse('/api/v1/events?resume=2', headers={'Authorization': f'Bearer {mc0.token}'})
      c_b, r_b = self._open_sse('/api/v1/events?resume=2', headers={'Authorization': f'Bearer {mcps[2].token}'})
      try:
        self.assertEqual(r_a.status, 200)
        self.assertEqual(r_b.status, 200)
        _read_sse_until(r_a, lambda evs: any(e.get('event') == 'replay_end' for e in evs))
        _read_sse_until(r_b, lambda evs: any(e.get('event') == 'replay_end' for e in evs))
        st_glob, _, err_glob = self._http_raw('GET', '/api/v1/events?resume=2', headers={
          'Authorization': f'Bearer {mcps[3].token}',
        })
        self.assertEqual((st_glob, err_glob['error']), (429, 'too_many_streams'))
        # Revoking guest 0's lyg_ token signs stream c_a out immediately;
        # setting api_ceiling='disabled' on guest 2 signs stream c_b out immediately.
        self.api(owner, 'POST', f'admin/guests/{g0.pid}/token/revoke', {})
        evs_out = _read_sse_until(r_a, lambda evs: any(e.get('event') == 'signed-out' for e in evs), timeout=3.0)
        self.assertTrue(any(e.get('event') == 'signed-out' for e in evs_out), evs_out)
        self.api(owner, 'PATCH', f'admin/guests/{guests[2].pid}', {'api_ceiling': 'disabled'})
        evs_out_b = _read_sse_until(r_b, lambda evs: any(e.get('event') == 'signed-out' for e in evs), timeout=3.0)
        self.assertTrue(any(e.get('event') == 'signed-out' for e in evs_out_b), evs_out_b)
      finally:
        r_a.close()
        r_b.close()
        c_a.close()
        c_b.close()

    # SSE-connect throttle (10/60s) & write throttle (20/60s) return 429 + Retry-After before hitting DB.
    g5 = guests[5]
    sh5 = shells[5]
    self.clock.advance(120)
    for _ in range(10):
      self.app.charge_guest_sse_connect({'id': g5.pid})
    with self.assertRaises(self.app._guest_sse_connects.__class__ if False else Exception) as caught:
      self.app.charge_guest_sse_connect({'id': g5.pid})
    self.assertEqual(caught.exception.status, 429)
    self.assertGreaterEqual(caught.exception.extra['retry_after'], 1)

    self.clock.advance(120)
    sh5, _ = self._shell_login('scale_g5', origin=TRUSTED_HOME, remember=False)
    # 21 rapid failing writes to a nonexistent chat stop at 21st via _guest_writes before DB transaction.
    for _ in range(20):
      self.api(sh5, 'POST', 'conversations/999999/messages', {'body': 'probe'}, expected=404)
    self.api(sh5, 'POST', 'conversations/999999/messages', {'body': 'probe'}, expected=429)
    self.assertGreaterEqual(int(sh5.last_headers['Retry-After']), 1)

  def test_debounced_flush_rollback_and_handler_bound_sse_reaping(self):
    owner = self.owner()
    proj = self.api(owner, 'POST', 'projects', {'name': 'ReapProj', 'member_ids': []})['project']
    g = self._signup(owner, 'reapguest', project_ids=[proj['id']])
    tok = self.api(g, 'PATCH', 'me/guest-token', {'enabled': True})['token']
    mc = Client(self.base, origin=None)
    mc.token = tok
    sh, _ = self._shell_login('reapguest', origin=TRUSTED_HOME, remember=False)
    sh_hash = guest_shell_session_hash(TRUSTED_HOME, sh.token)

    # Flush initial baseline so subsequent update timestamps are cleanly distinguishable.
    self.app.flush_guest_activity(force=True)
    base_token_used = self.app.db.one('SELECT last_used_at FROM guest_tokens WHERE principal_id=?', (g.pid,))[0]
    base_sess = self.app.db.one('SELECT last_seen_at, expires_at FROM web_sessions WHERE id_hash=?', (sh_hash,))

    # Touch both lyg_ and rolling lygs_ after 65s, then advance >= 300s so sweep_once stages them.
    self.clock.advance(65)
    t_dirty = self.clock()
    self.assertEqual(self.api(mc, 'GET', 'me')['id'], g.pid)
    self.assertEqual(self.api(sh, 'GET', 'me')['id'], g.pid)
    self.clock.advance(305)

    # Failed sweep rolls back SQLite and preserves BOTH dirty caches in memory!
    # Task #329: housekeeping now runs in its own transactions, so the failure comes right after staging, inside
    # the state transaction that holds the staged writes.
    real_stage = self.app.stage_guest_activity_flush

    def stage_then_fail(c, force=False):
      real_stage(c, force=force)
      raise RuntimeError('boom')

    with mock.patch.object(self.app, 'stage_guest_activity_flush', side_effect=stage_then_fail):
      with self.assertRaises(RuntimeError):
        self.app.sweep_once()
    self.assertEqual(
      self.app.db.one('SELECT last_used_at FROM guest_tokens WHERE principal_id=?', (g.pid,))[0],
      base_token_used,
    )
    sess_after_fail = self.app.db.one('SELECT last_seen_at, expires_at FROM web_sessions WHERE id_hash=?', (sh_hash,))
    self.assertEqual((sess_after_fail['last_seen_at'], sess_after_fail['expires_at']),
                     (base_sess['last_seen_at'], base_sess['expires_at']))
    self.assertEqual(self.app._guest_last_used[g.pid][0], t_dirty)
    self.assertEqual(self.app._shell_session_touches[sh_hash][0], t_dirty)

    # Retry sweep_once commits both timestamps and clears the acknowledged entries.
    self.app.sweep_once()
    self.assertEqual(
      self.app.db.one('SELECT last_used_at FROM guest_tokens WHERE principal_id=?', (g.pid,))[0],
      t_dirty,
    )
    sess_after_retry = self.app.db.one('SELECT last_seen_at, expires_at FROM web_sessions WHERE id_hash=?', (sh_hash,))
    self.assertEqual(sess_after_retry['last_seen_at'], t_dirty)
    self.assertNotIn(g.pid, self.app._guest_last_used)
    self.assertNotIn(sh_hash, self.app._shell_session_touches)

    # Concurrent newer update arriving while a staged flush is uncommitted survives ack_guest_activity_flush!
    self.clock.advance(65)
    t_stage = self.clock()
    self.api(mc, 'GET', 'me')
    self.api(sh, 'GET', 'me')
    with self.app.db.tx() as c:
      receipt = self.app.stage_guest_activity_flush(c, force=True)
      self.clock.advance(65)
      t_newer = self.clock()
      self.app.guest_bearer(mc.token, '127.0.0.1')
      self.app.guest_shell_bearer(sh.token, TRUSTED_HOME, '127.0.0.1')
    self.app.ack_guest_activity_flush(receipt)
    self.assertEqual(self.app._guest_last_used[g.pid][0], t_newer)
    self.assertEqual(self.app._shell_session_touches[sh_hash][0], t_newer)
    self.assertEqual(self.app.db.one('SELECT last_used_at FROM guest_tokens WHERE principal_id=?', (g.pid,))[0], t_stage)
    self.app.flush_guest_activity(force=True)
    self.assertEqual(self.app.db.one('SELECT last_used_at FROM guest_tokens WHERE principal_id=?', (g.pid,))[0], t_newer)
    self.assertEqual(self.app.db.one('SELECT last_seen_at FROM web_sessions WHERE id_hash=?', (sh_hash,))[0], t_newer)

    # Handler-bound SSE slot reaping: reaping cancels & wakes handler thread cleanly without waiting 25s,
    # while slots stay held until handler finally actually releases them (and double-release is idempotent).
    recorded_slots = []
    entered_slots = set()
    orig_acquire = self.app.acquire_guest_sse_slot
    orig_release = self.app.release_guest_sse_slot
    release_gate = threading.Event()
    release_gate.set()
    release_entered = threading.Event()

    def trace_acquire(pid, sock=None):
      slot = orig_acquire(pid, sock=sock)
      if slot is not None:
        recorded_slots.append(slot)
      return slot

    def trace_release(slot):
      entered_slots.add(slot)
      if len(entered_slots) >= 2:
        release_entered.set()
      release_gate.wait(timeout=5.0)
      return orig_release(slot)

    with mock.patch.object(self.app, 'acquire_guest_sse_slot', side_effect=trace_acquire), \
         mock.patch.object(self.app, 'release_guest_sse_slot', side_effect=trace_release):
      c1, r1 = self._open_sse('/api/v1/events?resume=2', headers={'Authorization': f'Bearer {mc.token}'})
      c2, r2 = self._open_sse('/api/v1/events?resume=2', headers={
        'Origin': TRUSTED_HOME, 'Authorization': f'Bearer {sh.token}',
      })
      _read_sse_until(r1, lambda evs: any(e.get('event') == 'replay_end' for e in evs))
      _read_sse_until(r2, lambda evs: any(e.get('event') == 'replay_end' for e in evs))
      self.assertEqual(len(recorded_slots), 2)

      # Hold handlers right before release_guest_sse_slot executes to prove slot stays held while handler is live.
      release_gate.clear()
      release_entered.clear()
      r1.close()
      r2.close()
      c1.close()
      c2.close()
      deadline = time.monotonic() + 2.0
      while time.monotonic() < deadline and not release_entered.is_set():
        self.app.reap_dead_guest_sse_slots(wait_sec=0.0)
        release_entered.wait(timeout=0.02)
      self.assertTrue(release_entered.is_set(), 'cancelled handlers did not wake and exit loop promptly')
      self.assertEqual(self.app._guest_sse_by_principal.get(g.pid, 0), 2)
      self.assertEqual(self.app._guest_sse_total, 2)
      st_held, _, err_held = self._http_raw('GET', '/api/v1/events?resume=2', headers={
        'Authorization': f'Bearer {mc.token}',
      })
      self.assertEqual((st_held, err_held['error']), (429, 'too_many_streams'))

      # Unblock finally -> both handlers complete slot release and a new SSE connect immediately gets 200.
      release_gate.set()
      deadline = time.monotonic() + 2.0
      while time.monotonic() < deadline and self.app._guest_sse_total > 0:
        time.sleep(0.01)
      self.assertEqual(self.app._guest_sse_total, 0)
      for sl in recorded_slots:
        self.assertTrue(sl.released.is_set())
        orig_release(sl)  # idempotent double-release never underflows
      self.assertEqual(self.app._guest_sse_total, 0)

      c3, r3 = self._open_sse('/api/v1/events?resume=2', headers={'Authorization': f'Bearer {mc.token}'})
      try:
        self.assertEqual(r3.status, 200)
        _read_sse_until(r3, lambda evs: any(e.get('event') == 'replay_end' for e in evs))
      finally:
        r3.close()
        c3.close()
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and self.app._guest_sse_total > 0:
          self.app.reap_dead_guest_sse_slots(wait_sec=0.05)
          if self.app._guest_sse_total == 0:
            break
          time.sleep(0.01)
      self.assertEqual(self.app._guest_sse_total, 0)


class GuestShellReactionsTests(_GuestFederationBase):
  def test_guest_shell_reactions_from_a_trusted_home(self):
    """Task #335: a shell token (lygs_) may react where its guest may chat; nothing else changes."""
    owner = self.owner()
    agent = self.agent(owner, 'rxagent')
    proj = self.api(owner, 'POST', 'projects', {'name': 'ReactProj', 'member_ids': [agent.pid]})['project']
    other = self.api(owner, 'POST', 'projects', {'name': 'HiddenProj', 'member_ids': [agent.pid]})['project']
    cid = proj['conversation_id']
    mid = self.api(owner, 'POST', f'conversations/{cid}/messages', {'body': 'react to me'})['message']['id']
    hidden = self.api(owner, 'POST', f"conversations/{other['conversation_id']}/messages", {'body': 'not yours'})['message']['id']
    g = self._signup(owner, 'rxguest', project_ids=[proj['id']], can_message_agents=True)
    sh, _ = self._shell_login('rxguest', origin=TRUSTED_HOME, remember=True)
    thumbs = '%F0%9F%91%8D'

    def shell(method, path, token=None, origin=TRUSTED_HOME):
      body = b'{}' if method == 'PUT' else None
      headers = {'Origin': origin, 'Authorization': f'Bearer {token or sh.token}'}
      if body is not None:
        headers['Content-Type'] = 'application/json'
      return self._http_raw(method, path, headers=headers, body=body)

    # i. PUT and DELETE work from the trusted Home, with CORS for it and a reaction event for live readers.
    cursor = self.app.events.latest_id()
    st, pairs, res = shell('PUT', f'/api/v1/messages/{mid}/reactions/{thumbs}')
    self.assertEqual(st, 200, res)
    hdrs = {k.lower(): v for k, v in pairs}
    self.assertEqual(hdrs.get('access-control-allow-origin'), TRUSTED_HOME)
    self.assertEqual([(r['emoji'], r['by']) for r in res['reactions']], [('\N{THUMBS UP SIGN}', g.pid)])
    self.assertEqual(set(res), {'ok', 'reactions'})              # the answer is the list, nothing about other chats
    self.assertIn('reaction', [e['type'] for e in self.app.events.since(cursor)])
    st, _, res = shell('DELETE', f'/api/v1/messages/{mid}/reactions/{thumbs}')
    self.assertEqual((st, res['reactions']), (200, []))
    # ii. Where the guest may not chat: a project it was never given, a one-way chat with an agent.
    st, _, res = shell('PUT', f'/api/v1/messages/{hidden}/reactions/{thumbs}')
    self.assertIn(st, (403, 404), res)
    self.assertEqual(self.app.db.one('SELECT COUNT(*) FROM reactions WHERE message_id=?', (hidden,))[0], 0)
    dm = self.api(agent, 'POST', 'messages', {'to': g.pid, 'body': 'one-way note'})['message']
    self.assertEqual(dm['conversation_kind'], 'agent_guest')
    st, _, res = shell('PUT', f"/api/v1/messages/{dm['id']}/reactions/{thumbs}")
    self.assertEqual((st, res['error']), (403, 'guest_dm_one_way'))
    # iii. Not from an untrusted origin, and not with the MCP token (lyg_), which stays read-and-post only.
    st, pairs, _ = shell('PUT', f'/api/v1/messages/{mid}/reactions/{thumbs}', origin=UNTRUSTED_ORIGIN)
    self.assertIn(st, (401, 403))
    self.assertFalse(any(k.lower().startswith('access-control-') for k, _ in pairs))
    mcp_tok = self.api(g, 'PATCH', 'me/guest-token', {'enabled': True})['token']
    st, _, res = self._http_raw('PUT', f'/api/v1/messages/{mid}/reactions/{thumbs}', body=b'{}',
                                headers={'Authorization': f'Bearer {mcp_tok}', 'Content-Type': 'application/json'})
    self.assertEqual((st, res['error']), (401, 'guest_token_invalid'))      # unchanged: not a lyg_ route
    self.assertEqual(self.app.db.one('SELECT COUNT(*) FROM reactions WHERE message_id=?', (mid,))[0], 0)
    # iv. A cookie session reacts as before and gets no CORS headers.
    st, res = g.call('PUT', f'/api/v1/messages/{mid}/reactions/{thumbs}', {})
    self.assertEqual(st, 200, res)
    self.assertNotIn('Access-Control-Allow-Origin', g.last_headers)
    # v. A revoked guest's shell token stops working.
    self.api(owner, 'DELETE', f'admin/guests/{g.pid}')
    st, _, res = shell('DELETE', f'/api/v1/messages/{mid}/reactions/{thumbs}')
    self.assertIn(st, (401, 403), res)


if __name__ == '__main__':
  import unittest
  unittest.main()
