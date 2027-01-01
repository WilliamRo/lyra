# =============================================================================
# test_server.py: HTTP-level tests for lyra-server (stdlib unittest).
# Run: python3 -B -m unittest discover -s server/tests -t server
# =============================================================================

import ast
import base64
import contextlib
import fnmatch
import hashlib
import hmac
import http.cookiejar
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest import mock
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from lyra_server import backup, config, registry, security, web  # noqa: E402
from lyra_server.core import Lyra  # noqa: E402
from lyra_server.db import SCHEMA_VERSION  # noqa: E402
from lyra_server.web import LyraHTTPServer  # noqa: E402

PASSWORD = 'correct horse battery'


class Clock:
  def __init__(self):
    self.t = time.time()

  def __call__(self):
    return self.t

  def advance(self, secs):
    self.t += secs


def tmpdir():
  base = os.environ.get('LYRA_TEST_TMP') or tempfile.gettempdir()
  return tempfile.mkdtemp(prefix='lyra-test-', dir=base)


def operator_static_avatars(case, files):
  """Serve `files` ({name: bytes}) as an operator's local /static/avatars/ files for one test.

  The repository ships no avatar images, so the packaged static root is swapped for a
  temporary one that has only an avatars/ folder.
  """
  root = Path(tmpdir())
  (root / 'avatars').mkdir()
  for name, data in files.items():
    (root / 'avatars' / name).write_bytes(data)
  patcher = mock.patch.object(web, 'static_root', lambda: root)
  patcher.start()
  case.addCleanup(patcher.stop)
  case.addCleanup(shutil.rmtree, root, True)


class Client:
  """Tiny JSON client with a cookie jar; sends the board Origin by default."""

  def __init__(self, base, origin=True):
    self.base = base
    self.jar = http.cookiejar.CookieJar()
    self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar))
    self.origin = base if origin is True else origin
    self.token = None
    self.last_headers = None

  def call(self, method, path, body=None, headers=None):
    data = body if isinstance(body, bytes) else json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(self.base + path, data=data, method=method)
    req.add_header('Content-Type', 'application/json')
    if self.origin:
      req.add_header('Origin', self.origin)
    if self.token:
      req.add_header('Authorization', f'Bearer {self.token}')
    for k, v in (headers or {}).items():
      req.add_header(k, v)
    try:
      with self.opener.open(req, timeout=30) as r:
        self.last_headers = r.headers
        raw = r.read()
        return r.status, json.loads(raw or b'{}') if r.headers.get_content_type() == 'application/json' else raw
    except urllib.error.HTTPError as e:
      self.last_headers = e.headers
      raw = e.read()
      return e.code, (json.loads(raw) if raw else {})


class ServerCase(unittest.TestCase):
  """Fresh server per test class on an ephemeral port with a fake clock."""

  overrides = {}

  @classmethod
  def setUpClass(cls):
    cls.dir = tmpdir()
    env = {'LYRA_DATA_DIR': cls.dir, 'LYRA_PORT': '0', **cls.overrides}
    cls.settings = config.validate(config.load(env=env))
    cls.clock = Clock()
    cls.app = Lyra(cls.settings, clock=cls.clock)
    cls.app.init_admin('owner', PASSWORD, display_name='Owner')
    cls.httpd = LyraHTTPServer(cls.app)
    cls.port = cls.httpd.server_address[1]
    cls.settings.port = cls.port
    cls.base = f'http://127.0.0.1:{cls.port}'
    cls.thread = threading.Thread(target=cls.httpd.serve_forever, kwargs={'poll_interval': 0.1},
                                  daemon=True)
    cls.thread.start()

  @classmethod
  def tearDownClass(cls):
    cls.app.stop()
    cls.httpd.shutdown()
    cls.httpd.server_close()
    cls.app.db.close()
    shutil.rmtree(cls.dir, ignore_errors=True)

  # --- helpers -------------------------------------------------------------

  def api(self, client, method, path, body=None, expected=200):
    status, result = client.call(method, '/api/v1/' + path, body)
    self.assertEqual(status, expected, (method, path, result))
    return result

  def owner(self, remember=False):
    c = Client(self.base)
    st, body = c.call('POST', '/api/v1/auth/login',
                      {'username': 'owner', 'password': PASSWORD, 'remember': remember})
    self.assertEqual(st, 200, body)
    return c

  @staticmethod
  def account_key(secret, provider, ident):
    msg = f'lyra-account-v1\n{provider}\n{ident}'.encode('utf-8')
    return hmac.new(bytes.fromhex(secret), msg, hashlib.sha256).hexdigest()[:32]

  def seed_legacy_pool(self, provider, label, *, account_label=None, subscription=None,
                       notes=None, reporter_principal_id=None, member_pids=()):
    now = self.clock()
    with self.app.db.tx() as c:
      cur = c.execute(
        'INSERT INTO pools(provider, label, account_label, subscription, notes, '
        'reporter_principal_id, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)',
        (provider, label, account_label, subscription, notes, reporter_principal_id, now),
      )
      pool_id = cur.lastrowid
      for pid in member_pids:
        c.execute('UPDATE principals SET pool_id=?, pool_since=COALESCE(admitted_at, created_at, ?) WHERE id=?',
                  (pool_id, now, pid))
    return pool_id

  def agent(self, owner, handle, modes=('queue',), pool_id=None, checkin=True, provider='test', account=None):
    st, inv = owner.call('POST', '/api/v1/admin/invites',
                         {'display_name': handle.capitalize(), 'handle': handle})
    self.assertEqual(st, 200, inv)
    a = Client(self.base, origin=None)
    st, j = a.call('POST', '/api/v1/join', {
      'invite_code': inv['code'], 'client_key': f'ck-{handle}-0123456789abcdef',
      'handle': handle, 'host': 'testhost', 'provider': provider, 'runtime': 'echo',
      'connector': 'echo', 'address': f'echo://testhost/{handle}', 'modes': list(modes)})
    self.assertEqual(st, 200, j)
    a.token = j['token']
    a.pid = j['principal']['id']
    a.handle = handle
    a.invite = inv
    a.account_secret = j['account_secret']
    if pool_id is not None:
      with self.app.db.tx() as c:
        c.execute('UPDATE principals SET pool_id=?, pool_since=COALESCE(admitted_at, created_at) WHERE id=?',
                  (pool_id, a.pid))
    if checkin:
      extra = {'account': account} if account is not None else {}
      self.checkin(a, modes, provider=provider, **extra)
    return a

  def checkin(self, a, modes=('queue',), **extra):
    st, r = a.call('POST', '/api/v1/checkin', {'instance_id': f'inst-{a.handle}',
                                               'modes': list(modes), **extra})
    self.assertEqual(st, 200, r)
    return r

  def claim(self, a, wait=0):
    st, r = a.call('POST', f'/api/v1/deliveries/claim?wait={wait}')
    self.assertEqual(st, 200, r)
    return r

  def board_agent(self, owner, pid):
    st, b = owner.call('GET', '/api/v1/board')
    self.assertEqual(st, 200)
    return next(x for x in b['agents'] if x['id'] == pid)


# =============================================================================
# Configuration (D1)
# =============================================================================

class FavoritesTests(ServerCase):
  def test_upgrade_populated_v14(self):
    from lyra_server.db import Database
    with tempfile.TemporaryDirectory() as directory:
      path = Path(directory) / 'upgrade.db'
      from contextlib import closing
      with closing(sqlite3.connect(path)) as copy:
        self.app.db.conn.backup(copy)
        copy.executescript("DROP TABLE favorites; UPDATE meta SET value='14' WHERE key='schema_version';")
      db = Database(path)
      try:
        self.assertEqual(db.one("SELECT value FROM meta WHERE key='schema_version'")[0], str(SCHEMA_VERSION))
        self.assertEqual(db.one("SELECT display_name FROM principals WHERE kind='owner'")[0], 'Owner')
        self.assertEqual(db.one('SELECT COUNT(*) FROM favorites')[0], 0)
        self.assertIn('ix_favorites_recent', [r['name'] for r in db.all('PRAGMA index_list(favorites)')])
      finally:
        db.close()

  def test_upgrade_v15_preserves_existing_favorite(self):
    from contextlib import closing
    from lyra_server.db import Database
    owner = self.owner()
    project = owner.call('POST', '/api/v1/projects', {'name': 'Existing favorite'})[1]['project']
    status, _ = owner.call('POST', '/api/v1/favorites', {'item_type': 'project', 'item_id': project['id']})
    self.assertEqual(status, 200)
    with tempfile.TemporaryDirectory() as directory:
      path = Path(directory) / 'v15.db'
      with closing(sqlite3.connect(path)) as snapshot:
        self.app.db.conn.backup(snapshot)
        before = snapshot.execute('SELECT * FROM favorites').fetchall()
        snapshot.execute("UPDATE meta SET value='15' WHERE key='schema_version'")
        snapshot.commit()
      with closing(Database(path)) as db:
        self.assertEqual(db.one("SELECT value FROM meta WHERE key='schema_version'")[0], str(SCHEMA_VERSION))
        self.assertEqual([tuple(row) for row in db.all('SELECT * FROM favorites')], before)
        self.assertIn('ix_favorites_recent', [row['name'] for row in db.all('PRAGMA index_list(favorites)')])

  def test_rest_idempotency_order_filter_revocation(self):
    path = '/api/v1/favorites'
    owner = self.owner()
    agent = self.agent(owner, 'fav-agent')
    outsider = self.agent(owner, 'fav-outsider')
    project = owner.call('POST', '/api/v1/projects', {'name': 'Favorite project'})[1]['project']
    message = owner.call('POST', '/api/v1/messages', {'to': agent.pid, 'body': 'two   words'})[1]['message']
    def star(client, kind, iid):
      return client.call('POST', path, {'item_type': kind, 'item_id': iid})
    cursor = self.app.events.latest_id()
    self.assertEqual(star(owner, 'project', project['id'])[0], 200)
    self.clock.advance(2)
    first = star(owner, 'message', message['id'])
    self.assertEqual(first[0], 200, first)
    self.assertEqual(star(owner, 'message', message['id']), first)
    self.assertEqual(star(outsider, 'message', message['id'])[0], 404)
    self.assertEqual(agent.call('GET', path)[1]['favorites'], [])
    rows = owner.call('GET', path)[1]['favorites']
    self.assertEqual([f['item_type'] for f in rows], ['message', 'project'])
    self.assertEqual(rows[0]['item']['excerpt'], 'two words')
    self.assertEqual(set(rows[0]['item']['sender']), {'id','handle','display_name','avatar'})
    self.assertEqual(owner.call('GET', path + '?type=project')[1]['favorites'], rows[1:])
    self.assertEqual(owner.call('GET', path + '?type=other')[0], 400)
    self.assertEqual(star(owner, 'task', 99999999)[0], 404)
    for _ in range(2):
      self.assertEqual(owner.call('DELETE', path + f"/project/{project['id']}"), (200, {'ok': True}))
    self.assertEqual([e['payload']['action'] for e in self.app.events.since(cursor) if e['type']=='favorite'],
                     ['add','add','remove'])
    with self.app.db.tx() as c:
      c.execute("INSERT INTO favorites VALUES(?, 'task', 99999999, 10)", (self.app.owner_principal()['id'],))
    self.assertEqual(owner.call('GET', path)[1]['favorites'], rows[:1])
    self.app.revoke(outsider.pid)
    self.assertEqual(outsider.call('GET', path)[0], 403)


class ConfigTests(unittest.TestCase):

  def test_question_legacy_cutoff_is_optional_and_explicit(self):
    self.assertIsNone(config.load(env={}).question_legacy_cutoff_id)
    env = {'LYRA_DATA_DIR': tmpdir(), 'LYRA_QUESTION_LEGACY_CUTOFF_ID': '120'}
    self.assertEqual(config.validate(config.load(env=env)).question_legacy_cutoff_id, 120)
    for bad in ('-1', '1.5', str(2**53)):
      with self.subTest(bad=bad), self.assertRaises(config.ConfigError):
        config.validate(config.load(env={**env, 'LYRA_QUESTION_LEGACY_CUTOFF_ID': bad}))

  def test_refuses_synced_data_dir(self):
    for p in ('~/Library/CloudStorage/Dropbox/x', '/Users/u/Dropbox/lyra', '/home/u/OneDrive - Org/l'):
      with self.subTest(p=p):
        with self.assertRaises(config.ConfigError):
          config.validate(config.load(env={'LYRA_DATA_DIR': p}))

  def test_allows_local_dir_when_home_has_dropbox_app_dir(self):
    fake_home = Path(tmpdir())
    (fake_home / '.dropbox').mkdir()
    local_data = fake_home / 'Library' / 'Application Support' / 'lyra-server'
    orig_home = Path.home
    try:
      Path.home = classmethod(lambda cls: fake_home)
      s = config.validate(config.load(env={'LYRA_DATA_DIR': str(local_data)}))
      self.assertEqual(s.data_path, local_data)
    finally:
      Path.home = orig_home

  def test_refuses_plaintext_non_loopback(self):
    with self.assertRaises(config.ConfigError):
      config.validate(config.load(env={'LYRA_DATA_DIR': tmpdir(), 'LYRA_BIND': '0.0.0.0',
                                       'LYRA_PUBLIC_URL': 'https://lyra.example'}))

  def test_requires_https_public_url_off_loopback(self):
    with self.assertRaises(config.ConfigError):
      config.validate(config.load(env={'LYRA_DATA_DIR': tmpdir(),
                                       'LYRA_PUBLIC_URL': 'http://lyra.example'}))

  def test_toml_then_env_override(self):
    d = tmpdir()
    p = Path(d) / 'lyra.toml'
    p.write_text(f'port = 9001\ndata_dir = {json.dumps(d)}\nmessage_ttl_sec = 120\n')
    if sys.version_info < (3, 11):
      with self.assertRaisesRegex(config.ConfigError, 'TOML configuration requires'):
        config.load(env={'LYRA_CONFIG': str(p)})
      return
    s = config.validate(config.load(env={'LYRA_CONFIG': str(p), 'LYRA_PORT': '9002'}))
    self.assertEqual((s.port, s.message_ttl_sec, str(s.data_path)), (9002, 120, d))

  def test_defaults_match_owner_decisions(self):
    s = config.Settings()
    self.assertEqual((s.message_ttl_sec, s.invite_ttl_sec, s.remember_me_days), (86400, 86400, 30))

  def test_requires_hashlib_scrypt(self):
    with mock.patch.object(config, 'hashlib', types.SimpleNamespace()):
      with self.assertRaisesRegex(config.ConfigError, 'scrypt'):
        config.validate(config.load(env={'LYRA_DATA_DIR': tmpdir()}))


# =============================================================================
# Sign-in and authorization (D5)
# =============================================================================

class AuthTests(ServerCase):

  def test_remember_me_cookie_is_persistent(self):
    c = Client(self.base)
    c.call('POST', '/api/v1/auth/login', {'username': 'owner', 'password': PASSWORD, 'remember': True})
    cookie = c.last_headers['Set-Cookie']
    self.assertIn(f'Max-Age={30 * 86400}', cookie)
    self.assertIn('HttpOnly', cookie)
    self.assertIn('SameSite=Strict', cookie)

  def test_browser_session_cookie_without_remember(self):
    c = Client(self.base)
    c.call('POST', '/api/v1/auth/login', {'username': 'owner', 'password': PASSWORD, 'remember': False})
    self.assertNotIn('Max-Age', c.last_headers['Set-Cookie'])
    self.assertEqual(c.call('GET', '/api/v1/board')[0], 200)

  def test_idle_browser_session_expires_but_remembered_persists(self):
    short = self.owner(remember=False)
    longer = self.owner(remember=True)
    self.clock.advance(13 * 3600)
    self.assertEqual(short.call('GET', '/api/v1/board')[0], 401)
    self.assertEqual(longer.call('GET', '/api/v1/board')[0], 200)
    self.clock.advance(31 * 86400)
    self.assertEqual(longer.call('GET', '/api/v1/board')[0], 401)

  def test_logout_ends_session(self):
    c = self.owner()
    self.assertEqual(c.call('POST', '/api/v1/auth/logout', {})[0], 200)
    self.assertEqual(c.call('GET', '/api/v1/board')[0], 401)

  def test_wrong_password_then_throttle(self):
    c = Client(self.base)
    codes = [c.call('POST', '/api/v1/auth/login', {'username': 'ghost', 'password': 'nope'})[0]
             for _ in range(6)]
    self.assertEqual(codes[:5], [401] * 5)
    self.assertEqual(codes[5], 429)
    self.app.throttle._fails.clear()

  def test_cross_origin_write_rejected(self):
    c = self.owner()
    c.origin = 'https://evil.example'
    st, body = c.call('POST', '/api/v1/admin/invites', {'handle': 'evil'})
    self.assertEqual((st, body['error']), (403, 'bad_origin'))

  def test_agent_token_cannot_reach_admin(self):
    o = self.owner()
    a = self.agent(o, 'scoped')
    for method, path in (('GET', '/api/v1/board'), ('POST', '/api/v1/admin/invites'),
                         ('POST', f'/api/v1/admin/principals/{a.pid}/revoke'), ('GET', '/api/v1/usage')):
      with self.subTest(path=path):
        self.assertEqual(a.call(method, path, {})[0], 401)
    self.assertEqual(self.board_agent(o, a.pid)['status'], 'admitted')

  def test_security_headers(self):
    c = self.owner()
    c.call('GET', '/api/v1/board')
    self.assertIn("script-src 'self'", c.last_headers['Content-Security-Policy'])
    self.assertEqual(c.last_headers['X-Content-Type-Options'], 'nosniff')


# =============================================================================
# Guest enrollment and browser authentication
# =============================================================================

class GuestAccountTests(ServerCase):
  auth = '/api/v1/auth/guest'
  admin = '/api/v1/admin/guests'

  def setUp(self):
    self.app.throttle.clear('ip:127.0.0.1')
    self.app.throttle.clear('guest-ip:127.0.0.1')
    self.app.throttle.clear('guest-code-ip:127.0.0.1')

  def invite(self, owner, **options):
    st, data = owner.call('POST', self.admin + '/invites', {'label': 'Reader', **options})
    self.assertEqual(st, 200, data)
    return data['code']

  def signup(self, client, code, username):
    return client.call('POST', self.auth + '/signup', {
      'code': code, 'username': username, 'password': PASSWORD, 'remember': True})

  def test_guest_entry_serves_the_same_signin_document(self):
    with urllib.request.urlopen(self.base + '/') as page:
      shared = page.read()
    for path in ('/guest', '/guest?invite=sample'):
      with urllib.request.urlopen(self.base + path) as page:
        self.assertEqual(page.read(), shared)
    self.assertIn(b'data-login-role="guest"', shared)

  def test_enrollment_and_revocation(self):
    owner = self.owner()
    code = self.invite(owner)
    self.assertNotIn(code, json.dumps(owner.call('GET', self.admin)[1]))
    guest = Client(self.base)
    self.assertEqual(self.signup(guest, code, 'OwNeR')[0], 422)
    self.agent(owner, 'occupied-handle')
    self.assertEqual(self.signup(guest, code, 'Occupied-Handle')[0], 409)
    st, data = self.signup(guest, code, 'Lab-reader')
    self.assertEqual(st, 200, data)
    pid = data['user']['principal_id']
    self.assertEqual(data['user']['role'], 'guest')
    self.assertEqual(guest.call('GET', '/api/v1/auth/me')[1]['user']['username'], 'lab-reader')
    self.assertEqual(self.app.db.one('SELECT kind FROM principals WHERE id=?', (pid,))[0], 'guest')
    self.assertEqual(self.signup(Client(self.base), code, 'other-reader')[0], 400)
    login = {'username': 'lab-reader', 'password': PASSWORD}
    self.assertEqual(Client(self.base).call('POST', '/api/v1/auth/login', login)[0], 401)
    self.assertEqual(Client(self.base).call('POST', self.auth + '/login', {**login, 'username': 'owner'})[0], 401)
    second = Client(self.base)
    self.assertEqual(second.call('POST', self.auth + '/login', login)[0], 200)
    self.assertEqual(guest.call('GET', self.admin)[0], 403)
    self.assertEqual(guest.call('GET', '/api/v1/senate')[0], 403)
    self.assertEqual(guest.call('POST', '/api/v1/projects', {'name': 'Forbidden'})[0], 403)
    self.assertEqual(guest.call('POST', self.admin + '/invites', {})[0], 403)
    reset_path = f'{self.admin}/{pid}/reset'
    old = owner.call('POST', reset_path, {})[1]['code']
    code = owner.call('POST', reset_path, {})[1]['code']
    new_pw = PASSWORD + ' changed'
    reset = {'code': code, 'password': new_pw}
    self.assertEqual(guest.call('POST', self.auth + '/reset', {**reset, 'code': old})[0], 400)
    self.assertEqual(guest.call('POST', self.auth + '/reset', reset)[0], 200)
    for session in (guest, second):
      self.assertEqual(session.call('GET', '/api/v1/auth/me')[0], 401)
    self.assertEqual(second.call('POST', self.auth + '/reset', reset)[0], 400)
    self.assertEqual(second.call('POST', self.auth + '/login', login)[0], 401)
    self.assertEqual(second.call('POST', self.auth + '/login', {**login, 'password': new_pw})[0], 200)
    code = owner.call('POST', reset_path, {})[1]['code']
    self.assertEqual(owner.call('DELETE', f'{self.admin}/{pid}')[0], 200)
    self.assertEqual(second.call('GET', '/api/v1/auth/me')[0], 401)
    self.assertEqual(second.call('POST', self.auth + '/reset', {**reset, 'code': code})[0], 400)
    self.assertEqual(second.call('POST', self.auth + '/login', {**login, 'password': new_pw})[0], 401)
    self.assertEqual(owner.call('GET', '/api/v1/auth/me')[1]['user']['role'], 'admin')

  def reactivation_fixture(self, name, **grants):
    owner = self.owner()
    guest = Client(self.base)
    st, data = self.signup(guest, self.invite(owner, **grants), name)
    self.assertEqual(st, 200, data)
    pid = data['user']['principal_id']
    return owner, guest, f'{self.admin}/{pid}', pid

  def test_enable_accepts_old_password_with_current_grants(self):
    agent = self.agent(self.owner(), 'enable-member')
    project = self.owner().call('POST', '/api/v1/projects', {'name': 'Enabled scope', 'member_ids': [agent.pid]})[1]['project']
    owner, guest, path, pid = self.reactivation_fixture('enable-grants')
    self.assertEqual(owner.call('DELETE', path)[0], 200)
    self.assertEqual(owner.call('PATCH', path, {'project_ids': [project['id']]})[0], 200)
    self.assertEqual(owner.call('POST', path + '/enable', {}), (200, {'enabled': True}))
    self.assertEqual(guest.call('POST', self.auth + '/login', {'username':'enable-grants','password':PASSWORD})[0], 200)
    row = next(g for g in owner.call('GET', self.admin)[1]['guests'] if g['guest_id'] == pid)
    self.assertEqual(row['project_ids'], [project['id']])

  def test_enable_keeps_old_sessions_and_reset_codes_revoked(self):
    owner, guest, path, _ = self.reactivation_fixture('enable-sessions')
    code = owner.call('POST', path + '/reset', {})[1]['code']
    self.assertEqual(owner.call('DELETE', path)[0], 200)
    self.assertEqual(owner.call('POST', path + '/enable', {})[0], 200)
    self.assertEqual(guest.call('GET', '/api/v1/auth/me')[0], 401)
    self.assertEqual(guest.call('POST', self.auth + '/reset', {'code':code,'password':PASSWORD})[0], 400)
    self.assertEqual(owner.call('POST', path + '/reset', {})[0], 200)

  def test_disable_time_resets_on_enable(self):
    owner, _, path, pid = self.reactivation_fixture('enable-date')
    def disabled_at():
      return next(g['disabled_at'] for g in owner.call('GET', self.admin)[1]['guests'] if g['guest_id'] == pid)
    self.assertIsNone(disabled_at())
    self.assertEqual(owner.call('DELETE', path)[0], 200)
    first = disabled_at()
    self.assertEqual(first, self.clock())
    self.assertEqual(owner.call('POST', path + '/enable', {})[0], 200)
    self.assertIsNone(disabled_at())
    self.assertIsNone(self.app.db.one('SELECT revoked_at FROM principals WHERE id=?', (pid,))[0])
    self.clock.advance(1)
    self.assertEqual(owner.call('DELETE', path)[0], 200)
    self.assertGreater(disabled_at(), first)

  def test_enable_conflicting_admitted_handle_keeps_guest_disabled(self):
    owner, _, path, pid = self.reactivation_fixture('enable-conflict')
    self.assertEqual(owner.call('DELETE', path)[0], 200)
    agent = self.agent(owner, 'enable-conflict')
    # Include legacy mixed-case handles in the check, beyond the case-sensitive unique index.
    with self.app.db.tx() as c:
      c.execute('UPDATE principals SET handle=upper(handle) WHERE id=?', (agent.pid,))
    st, data = owner.call('POST', path + '/enable', {})
    self.assertEqual((st, data['error']), (409, 'handle_taken'))
    self.assertEqual(self.app.db.one('SELECT status FROM users WHERE principal_id=?', (pid,))[0], 'disabled')
    self.assertEqual(self.app.db.one('SELECT status FROM principals WHERE id=?', (pid,))[0], 'revoked')

  def test_enable_emits_guest_scope_once(self):
    owner, _, path, pid = self.reactivation_fixture('enable-event')
    self.assertEqual(owner.call('DELETE', path)[0], 200)
    before = self.app.events.latest_id()
    for _ in range(2):
      self.assertEqual(owner.call('POST', path + '/enable', {}), (200, {'enabled': True}))
    events = self.app.db.all('SELECT type,payload FROM events WHERE id>?', (before,))
    self.assertEqual([(e['type'], json.loads(e['payload'])['guest_id']) for e in events], [('guest_scope', pid)])

  def test_enable_accepts_only_owner_requests_for_guest_ids(self):
    owner, guest, path, _ = self.reactivation_fixture('enable-audience')
    agent = self.agent(owner, 'enable-nonguest')
    self.assertEqual(guest.call('POST', path + '/enable', {})[0], 403)
    for pid in (agent.pid, owner.call('GET', '/api/v1/auth/me')[1]['user']['principal_id']):
      st, data = owner.call('POST', f'{self.admin}/{pid}/enable', {})
      self.assertEqual((st, data['error']), (404, 'no_guest'))

  def test_expiration_throttle_and_origin(self):
    owner = self.owner()
    code = self.invite(owner, expires_at=self.clock() + 2)
    self.assertEqual(self.signup(Client(self.base, origin=None), code, 'bad-origin')[0], 403)
    self.clock.advance(3)
    client = Client(self.base)
    self.assertEqual(self.signup(client, code, 'expired')[0], 400)
    for _ in range(self.settings.login_max_failures - 1):
      self.assertEqual(self.signup(client, 'invalid', 'reader')[0], 400)
    self.assertEqual(self.signup(client, 'invalid', 'reader')[0], 429)
    self.owner()  # Invalid guest codes must not block the Owner's sign-in from this IP.
    self.app.throttle.clear('guest-code-ip:127.0.0.1')
    st, data = self.signup(client, self.invite(owner), 'expiring-reset')
    self.assertEqual(st, 200, data)
    pid = data['user']['principal_id']
    code = owner.call('POST', f'{self.admin}/{pid}/reset', {'expires_at': self.clock() + 1})[1]['code']
    self.clock.advance(2)
    self.assertEqual(client.call('POST', self.auth + '/reset', {'code': code, 'password': PASSWORD})[0], 400)
    self.assertEqual(client.call('GET', '/api/v1/auth/me')[0], 200)

  def test_one_invitation_has_one_winner(self):
    from concurrent.futures import ThreadPoolExecutor
    code = self.invite(self.owner())
    with ThreadPoolExecutor(max_workers=2) as executor:
      results = list(executor.map(lambda u: self.signup(Client(self.base), code, u)[0], ['racer-one', 'racer-two']))
    self.assertEqual(sorted(results), [200, 400])

  def test_single_task_detail_parity_visibility_and_query_scope(self):
    owner = self.owner()
    agents = [self.agent(owner, name) for name in ('detail-z', 'detail-a')]
    # Guest assignees follow chat order (Owner first), unlike the Owner's alphabetical list.
    ids = [a.pid for a in agents] + [self.app.db.one("SELECT id FROM principals WHERE kind='owner'")['id']]
    pid = self.api(owner, 'POST', 'projects', {'name': 'Detail', 'member_ids': ids})['project']['id']

    def create(title):
      return self.api(owner, 'POST', f'projects/{pid}/tasks', {
        'title': title, 'description': 'Details', 'status': 'blocked', 'blocked_reason': 'Review',
        'assignee_ids': ids, 'leader_principal_id': ids[0]})['task']['id']

    tid, sibling = create('Selected'), create('Other')
    path = f'tasks/{tid}'
    self.api(owner, 'POST', path + '/history', {'kind': 'milestone', 'summary': 'Public work',
             'worker_ids': ids, 'handoff_to': ids[1], 'artifact_refs': {'branch': 'tasks/detail'}})
    self.api(owner, 'POST', path + '/history', {'kind': 'note', 'summary': 'Internal work', 'visibility': 'internal'})
    with self.app.db.tx() as c:
      rid = c.execute('INSERT INTO ci_reporters(name,project_id,token_hash,created_at) VALUES (?,?,?,?)',
                      ('detail', pid, 'detail-test-hash', self.clock())).lastrowid
      for state in ('queued', 'passed'):
        c.execute('INSERT INTO ci_runs(reporter_id,project_id,task_id,branch,commit_sha,tree_sha,base_main_sha,'
                  'state,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)',
                  (rid, pid, tid, 'tasks/detail', 'a'*40, 'b'*40, 'c'*40, state, self.clock(), self.clock()))
    guest = Client(self.base)
    self.assertEqual(self.signup(guest, self.invite(owner, task_ids=[tid]), 'detail-reader')[0], 200)
    for client in (owner, guest):
      items = self.api(client, 'GET', f'projects/{pid}')['project']['tasks']
      expected = next(t for t in items if t['id'] == tid)
      queries = []
      self.app.db.set_trace_callback(queries.append)
      try:
        self.assertEqual(self.api(client, 'GET', path), {'task': expected})
      finally:
        self.app.db.set_trace_callback(None)
      self.assertTrue(expected['blocked_update'])
      self.assertIsNotNone(expected['active_worker'])
      task_query = next(i for i, q in enumerate(queries) if f'FROM tasks WHERE id={tid}' in q)
      self.assertIn('BEGIN', queries[:task_query])
      self.assertIn('ROLLBACK', queries[task_query + 1:])
      self.assertFalse(any('FROM tasks WHERE project_id' in q for q in queries))
      if client is owner:
        self.assertIn('watchdog', expected)
        self.assertEqual(expected['ci']['state'], 'passed')
        self.assertEqual(expected['current_work']['summary'], 'Internal work')
        etag = client.last_headers['ETag']
        self.assertEqual(client.call('GET', '/api/v1/' + path, headers={'If-None-Match': etag})[0], 304)
      else:
        self.assertTrue({'watchdog', 'ci', 'version'}.isdisjoint(expected))
        self.assertEqual(expected['current_work']['summary'], 'Public work')
        self.assertIsNone(expected['current_work'].get('artifact_refs'))
      for missing in (0, 2**63 - 1, 2**63):
        self.assertEqual(self.api(client, 'GET', f'tasks/{missing}', expected=404)['error'], 'no_task')
    self.assertEqual(self.api(guest, 'GET', f'tasks/{sibling}', expected=404)['error'], 'no_task')
    self.api(agents[0], 'GET', path, expected=401)

  def test_project_and_task_scope_across_board_chat_history_and_images(self):
    owner = self.owner()
    agent = self.agent(owner, 'assigned-agent', modes=('queue','jump'))
    self.checkin(agent, modes=('queue','jump'), capabilities={'images': True, 'files': True})
    bystander = self.agent(owner, 'outside-directory')
    base = '/api/v1'
    def post(client, path, body):
      st, data = client.call('POST', base + path, body)
      self.assertEqual(st, 200, data)
      return data
    def project(name, member):
      return post(owner, '/projects', {'name': name, 'member_ids': [member.pid]})['project']
    def task(pid, name, member):
      return post(owner, f'/projects/{pid}/tasks', {'title': name, 'assignee_ids': [member.pid]})['task']
    p = project('Assigned project', agent)
    private = project('Other project', bystander)
    one = task(p['id'], 'Visible task', agent)
    two = task(p['id'], 'Sibling task', agent)
    a, b, group = one['conversation_id'], two['conversation_id'], p['conversation_id']
    refs = []
    for cid, body in ((a, 'needle visible'), (b, 'needle sibling'), (group, 'needle project'),
                      (private['conversation_id'], 'needle outside')):
      refs.append(post(owner, f'/conversations/{cid}/messages', {'body': body})['message']['id'])
    dm = post(owner, '/messages', {'to': bystander.pid, 'body': 'needle private DM'})['message']
    guest = Client(self.base)
    st, ident = self.signup(guest, self.invite(owner, task_ids=[one['id']]), 'task-reader')
    self.assertEqual(st, 200, ident)
    guest_id = ident['user']['principal_id']
    def fetch(path):
      st, data = guest.call('GET', base + path)
      self.assertEqual(st, 200, data)
      return data
    card, = fetch('/board')['projects']
    self.assertEqual(card['access'], 'task')
    self.assertIsNone(card['conversation_id'])
    self.assertIsNone(card['pm'])
    self.assertEqual(card['members'], [])
    self.assertNotIn('description', card)
    self.assertEqual(card['task_counts']['total'], 1)
    board = fetch('/board')
    self.assertEqual(board['projects'], fetch('/projects')['projects'])
    self.assertEqual(board['conversations'], fetch('/conversations')['conversations'])
    self.assertEqual(board['viewer'], {'principal_id': guest_id, 'display_name': 'task-reader', 'handle': 'task-reader', 'role': 'guest', 'avatar': None, 'can_message_agents': False,
                                        'can_create_live_widget': False, 'can_edit_widget_state': False,
                                        'token_can_edit_widget_state': False, 'effective_token_can_edit_widget_state': False})
    self.assertEqual(set(board), {'viewer','owner','guest_faces','agents','projects','conversations','settings','favorites','questions_open','hosts','pools','needs','server_storage','last_event_id','atrium_rev','atrium_count'})
    self.assertEqual(board['favorites'], [])
    self.assertEqual(board['hosts'] + board['pools'] + board['needs'], [])
    self.assertIsNone(board['server_storage'])
    self.assertEqual(set(board['owner']), {'id','handle','kind','display_name','avatar'})
    self.assertEqual(set(board['settings']), {'max_attachment_bytes', 'max_file_attachment_bytes', 'max_attachments_per_message',
                                              'question_legacy_cutoff_id'})
    self.assertIsNone(board['settings']['question_legacy_cutoff_id'])
    self.assertEqual([p['id'] for p in board['agents']], [agent.pid])
    self.assertEqual(set(board['agents'][0]), {'id','display_name','handle','kind','avatar'})
    self.assertNotIn('outside-directory', json.dumps(board))
    task = card['tasks'][0]
    history = fetch(f"/tasks/{task['id']}/history")['history']
    self.assertEqual(task['history_count'], len(history))
    self.assertEqual(task['current_work'], history[-1])
    self.assertEqual(task['leader'], board['agents'][0])
    self.assertEqual(task['assignees'], board['agents'])
    self.assertEqual([t['id'] for t in card['tasks']], [one['id']])
    conversations = fetch('/conversations')['conversations']
    self.assertEqual([c['id'] for c in conversations], [a])
    self.assertTrue(all('role' not in person and 'status' not in person for person in conversations[0]['members']))
    self.assertNotIn('outside-directory', json.dumps(fetch(f"/tasks/{one['id']}/history")))
    self.assertEqual([r['id'] for r in fetch('/messages/search?q=needle')['results']], refs[:1])
    self.assertEqual(fetch(f'/messages/{refs[0]}/location')['conversation_id'], a)
    self.assertEqual(fetch(f'/conversations/{a}/messages')['messages'][0]['body'], 'needle visible')
    for method,path in [('GET', f'/conversations/{b}/messages'), ('GET', f"/tasks/{two['id']}/history"),
                        ('GET', f"/messages/{dm['id']}/location"), ('GET', f'/messages/{refs[1]}/lifecycle'),
                        ('POST', f'/messages/{refs[1]}/reply'), ('PUT', f'/messages/{refs[1]}/reactions/x'),
                        ('POST', f'/conversations/{group}/read'), ('POST', f'/conversations/{b}/messages'),
                        ('POST', '/messages'), ('GET','/usage'), ('GET','/servers'), ('GET','/teammates')]:
      with self.subTest(path=path):
        self.assertIn(guest.call(method, base + path, {'body': 'test', 'to': bystander.pid})[0], (403,404))
    png = b'\x89PNG\r\n\x1a\n' + b'0'*64
    upload = '/attachments?conversation_id='
    self.assertEqual(guest.call('POST', base + upload + str(b), png)[0], 403)
    aid = post(guest, upload + str(a), png)['attachment']['id']
    path = f'/conversations/{a}/messages'
    message = post(guest, path, {'body': 'image', 'attachment_ids': [aid]})['message']
    self.assertEqual(message['sender']['kind'], 'guest')
    self.assertNotIn('deliveries', message)
    self.assertNotIn('role', message['sender'])
    self.assertEqual(fetch(f'/attachments/{aid}'), png)
    self.assertIn('no-store',guest.last_headers['Cache-Control'])
    self.assertEqual(owner.call('PATCH', self.admin + f'/{guest_id}', {'can_message_agents': True})[0], 200)
    post(guest, f"/messages/{refs[0]}/reply", {'body': '@assigned-agent project question', 'mode': 'jump'})
    got = self.claim(agent)['message']
    self.assertEqual(got['sender']['kind'], 'guest')
    self.assertEqual(got['sender_badge'], 'Guest')
    self.assertIn('Ask the Owner', got['guest_scope'])
    self.assertEqual(guest.call('PUT', base + f'/messages/{refs[0]}/reactions/x', {})[0], 200)
    self.assertEqual(owner.call('PATCH', self.admin + f'/{guest_id}', {'project_ids': [p['id']], 'task_ids': []})[0], 200)
    self.assertEqual({c['id'] for c in fetch('/conversations')['conversations']}, {a,b,group})
    self.assertEqual(len(fetch('/messages/search?q=needle')['results']), 3)
    self.assertEqual(guest.call('PATCH', base + f"/tasks/{one['id']}", {'title':'edit'})[0], 403)
    file_headers = {'Content-Type': 'text/plain', 'X-Filename': 'notes.txt'}
    self.assertEqual(guest.call('POST', base + upload + str(private['conversation_id']), b'notes', file_headers)[0], 403)
    f = guest.call('POST', base + upload + str(a), b'notes', file_headers)[1]['attachment']
    self.assertEqual(guest.call('POST', base + f'/conversations/{b}/messages', {'attachment_ids':[f['id']]})[0], 403)
    self.assertEqual(guest.call('POST', base + f'/conversations/{a}/messages', {'attachment_ids':[f['id']]})[0], 200)
    self.assertEqual(guest.call('GET', f['url']), (200, b'notes'))
    self.assertIn('no-store', guest.last_headers['Cache-Control'])
    staged = post(guest, upload + str(a), png)['attachment']['id']
    self.assertEqual(guest.call('POST', base + f'/conversations/{b}/messages', {'attachment_ids':[staged]})[0],403)
    self.assertEqual(owner.call('PATCH', self.admin + f'/{guest_id}', {'project_ids': []})[0], 200)
    self.assertEqual(fetch('/projects')['projects'], [])
    for img in (aid, staged, f['id']):
      self.assertEqual(guest.call('GET', base + f'/attachments/{img}')[0], 403)
    self.assertEqual(owner.call('PATCH', self.admin + f'/{guest_id}', {'project_ids': [p['id']]})[0], 200)
    self.assertEqual(owner.call('POST', base + f'/admin/principals/{agent.pid}/revoke', {})[0], 200)
    for chat in fetch('/conversations')['conversations']:
      self.assertNotIn(agent.pid, [member['id'] for member in chat['members']])

  def test_favorites_scope_grant_changes_and_stream_audience(self):
    owner = self.owner()
    agent = self.agent(owner, 'fav-scoped-agent')
    p = owner.call('POST', '/api/v1/projects', {'name': 'Starred scope', 'member_ids': [agent.pid]})[1]['project']
    task = owner.call('POST', f"/api/v1/projects/{p['id']}/tasks", {'title': 'Assigned task', 'assignee_ids': [agent.pid]})[1]['task']
    guest = Client(self.base)
    _, data = self.signup(guest, self.invite(owner, task_ids=[task['id']]), 'fav-reader')
    gid = data['user']['principal_id']
    path = '/api/v1/favorites'
    def star(who, kind, iid):
      return who.call('POST', path, {'item_type': kind, 'item_id': iid, 'principal_id': 1})
    self.assertEqual(star(guest, 'project', p['id'])[0], 404)
    private = owner.call('POST', '/api/v1/messages', {'to': agent.pid, 'body': 'private message'})[1]['message']
    self.assertEqual(star(guest, 'message', private['id'])[0], 404)
    with guest.opener.open(self.base + '/api/v1/events', timeout=8) as stream:
      def frame():
        lines = []
        while True:
          line = stream.readline()
          if line in (b'\n', b''):
            return b''.join(lines)
          lines.append(line)
      self.assertIn(b'event: workspace', frame())
      self.assertEqual(star(owner, 'task', task['id'])[0], 200)
      replay_from = self.app.events.latest_id()
      self.assertEqual(star(guest, 'task', task['id'])[0], 200)
      event = frame()
      self.assertIn(b'event: favorite', event)
      self.assertEqual(json.loads(event.split(b'data: ')[1])['principal_id'], gid)
    owner.call('DELETE', path + f"/task/{task['id']}")
    with owner.opener.open(self.base + f'/api/v1/events?last={replay_from}', timeout=8) as stream:
      while True:
        line = stream.readline()
        if line.startswith(b'data:'):
          payload = json.loads(line[5:])
          self.assertEqual(payload['principal_id'], self.app.owner_principal()['id'])
          self.assertEqual(payload['action'], 'remove')
          break
        self.assertTrue(line)
    self.assertEqual(guest.call('GET', '/api/v1/board')[1]['favorites'][0]['item_id'], task['id'])
    owner.call('PATCH', self.admin + f'/{gid}', {'task_ids': [], 'project_ids': []})
    self.assertEqual(guest.call('GET', path)[1]['favorites'], [])
    self.assertEqual(guest.call('DELETE', path + f"/task/{task['id']}")[0], 404)

  def test_guest_stream_replays_scoped_updates_including_task_history(self):
    owner = self.owner()
    agent = self.agent(owner, 'event-lead')
    def save(path, body):
      status, result = owner.call('POST', '/api/v1'+path, body)
      self.assertEqual(status, 200, result)
      return result
    project = save('/projects', {'name':'Event scope', 'member_ids':[agent.pid]})['project']
    def task(title):
      return save(f"/projects/{project['id']}/tasks", {'title':title, 'assignee_ids':[agent.pid]})['task']
    visible, sibling = task('Assigned'), task('Other')
    guest = Client(self.base)
    _, ident = self.signup(guest, self.invite(owner, task_ids=[visible['id']]), 'stream-guest')
    cursor = guest.call('GET','/api/v1/board')[1]['last_event_id']
    for t in (sibling, visible):
      cid = t['conversation_id']
      m = save(f'/conversations/{cid}/messages', {'body':'Update'})['message']
      self.assertEqual(owner.call('PUT',f"/api/v1/messages/{m['id']}/reactions/x",{})[0],200)
      self.assertEqual(owner.call('PATCH',f"/api/v1/tasks/{t['id']}",{'history_note':'A milestone'})[0],200)
    with guest.opener.open(self.base + f'/api/v1/events?last={cursor}', timeout=5) as stream:
      frames = []
      while len(frames) < 5:
        frame = {}
        for line in stream:
          if line == b'\n':
            break
          key, _, value = line.decode().strip().partition(': ')
          frame[key] = value
        if frame.get('event') in ('workspace', None):
          continue
        self.assertGreater(int(frame['id']), cursor)
        data = json.loads(frame['data'])
        self.assertEqual(data['type'], frame['event'])
        self.assertNotIn('deliveries', data)
        self.assertNotIn('state', data)
        self.assertNotIn('body', data)
        if 'conversation_id' in data:
          self.assertEqual(data['conversation_id'], visible['conversation_id'])
        if 'task_id' in data:
          self.assertEqual(data['task_id'], visible['id'])
        frames.append(data['type'])
      self.assertEqual(frames, ['message','reaction','project','task_history','conversation'])
    self.assertEqual(owner.call('DELETE',self.admin+f"/{ident['user']['principal_id']}")[0],200)
    self.assertEqual(guest.call('GET','/api/v1/board')[0],401)

  def test_guest_stream_reports_revoked_manager_only_in_granted_chat(self):
    owner = self.owner()
    manager = self.agent(owner, 'stream-manager')
    shared = owner.call('POST', '/api/v1/projects', {'name': 'Managed', 'pm_principal_id': manager.pid})[1]['project']
    other = owner.call('POST', '/api/v1/projects', {'name': 'Separate'})[1]['project']
    task = owner.call('POST', f"/api/v1/projects/{shared['id']}/tasks",
                      {'title': 'Shared task', 'assignee_ids': [manager.pid]})[1]['task']

    def reader(name, **grants):
      client = Client(self.base)
      status, data = self.signup(client, self.invite(owner, **grants), name)
      self.assertEqual(status, 200, data)
      return client.opener.open(self.base + '/api/v1/events', timeout=5)

    def frame(stream):
      fields = {}
      for line in stream:
        if line == b'\n':
          return fields['event'], json.loads(fields['data'])
        key, value = line.decode().rstrip('\n').split(': ', 1)
        fields[key] = value
      self.fail('guest event stream closed before the frame arrived')

    with reader('managed-reader', task_ids=[task['id']]) as affected, reader('separate-reader', project_ids=[other['id']]) as unrelated:
      for stream in (affected, unrelated):
        self.assertEqual(frame(stream), ('workspace', {}))
      self.assertEqual(owner.call('POST', f'/api/v1/admin/principals/{manager.pid}/revoke', {})[0], 200)
      # A later visible frame bounds the negative assertion on the unrelated guest's stream.
      cid = other['conversation_id']
      message = owner.call('POST', f'/api/v1/conversations/{cid}/messages', {'body': 'Checkpoint'})[1]['message']
      self.assertEqual(frame(affected), ('conversation', {'type': 'conversation', 'conversation_id': task['conversation_id']}))
      self.assertEqual(frame(affected), ('workspace', {}))
      self.assertEqual(frame(unrelated), ('message', {
        'type': 'message', 'conversation_id': cid, 'id': message['id'],
        'sender_id': message['sender']['id'], 'mentions_me': False,
      }))

  def test_self_avatar_browser_identity_and_stable_owner_address(self):
    path = '/api/v1/me/avatar'
    owner, guest = self.owner(), Client(self.base)
    self.assertEqual(self.signup(guest, self.invite(owner), 'portrait-guest')[0], 200)
    agent = self.agent(owner, 'portrait-agent')
    for method in ('PATCH', 'POST'):
      self.assertEqual(agent.call(method, path, {})[0], 401)
      self.assertEqual(guest.call(method, path, {}, headers={'Origin': 'https://other.invalid'})[0], 403)
      for field in ('id', 'principal_id'):
        self.assertEqual(guest.call(method, path, {field: agent.pid})[0], 422)
      status, error = guest.call(method, path, {'display_name': 'New name'})
      self.assertEqual((status, error['error']), (403, 'name_locked'))
    self.assertEqual(guest.call('PATCH', path, {'color': 'teal', 'icon': 'leaf'})[0], 200)
    self.assertEqual(guest.call('PATCH', path, {'color': 123})[0], 422)
    self.assertEqual(guest.call('PATCH', path, {'image': '/api/v1/avatars/other.png'})[0], 422)
    self.assertEqual(guest.call('GET', '/api/v1/board')[1]['viewer']['avatar'],
                     {'color': 'teal', 'icon': 'leaf'})
    original = owner.call('GET', '/api/v1/auth/me')[1]['user']
    self.addCleanup(owner.call, 'PATCH', path, {'display_name': original['display_name']})
    for name in ('', 'a'*65, 'A\nB'):
      self.assertEqual(owner.call('PATCH', path, {'display_name': name})[0], 422)
    st, result = owner.call('PATCH', path, {'display_name': '  William  '})
    self.assertEqual((st, result['display_name']), (200, 'William'))
    routed = agent.call('POST', '/api/v1/messages', {'to': 'owner', 'body': '@owner portrait updated'})
    self.assertEqual(routed[0], 200, routed[1])
    self.assertEqual(routed[1]['message']['recipient']['id'], original['principal_id'])
    self.assertEqual(owner.call('GET', '/api/v1/auth/me')[1]['user']['handle'], 'owner')

  def test_guest_portraits_and_principal_events_follow_current_grants(self):
    owner, alice, bob = self.owner(), Client(self.base), Client(self.base)
    member = self.agent(owner, 'portrait-member')
    def project(name):
      return owner.call('POST', '/api/v1/projects', {'name': name, 'member_ids': [member.pid]})[1]['project']
    shared, private = project('Portrait shared'), project('Portrait private')
    def signup(client, name, projects):
      ident = self.signup(client, self.invite(owner, project_ids=[p['id'] for p in projects]), name)
      self.assertEqual(ident[0], 200, ident[1])
      return ident[1]['user']['principal_id']
    aid = signup(alice, 'portrait-alice', [shared])
    bid = signup(bob, 'portrait-bob', [private])
    def updates(pid):
      return self.app.guest_event_updates({'id': aid}, {'type': 'principal', 'payload': {'id': pid, 'action': 'updated'}})
    def post(group):
      return bob.call('POST', f"/api/v1/conversations/{group['conversation_id']}/messages", {'body': 'Here'})[0]
    raw = bytes.fromhex('89504e470d0a1a0a') + bytes(range(70))
    st, uploaded = bob.call('POST', '/api/v1/me/avatar', raw, headers={'Content-Type': 'image/png'})
    self.assertEqual(st, 200, uploaded)
    url = uploaded['url']
    self.assertEqual(bob.call('GET', url), (200, raw))
    self.assertEqual(post(private), 200)
    self.assertEqual((alice.call('GET', url)[0], updates(bid)), (404, []))
    self.assertEqual(owner.call('PATCH', f'{self.admin}/{bid}', {'project_ids': [shared['id'], private['id']]})[0], 200)
    self.assertEqual(alice.call('GET', url), (200, raw))
    for pid in (aid, bid, member.pid, self.app.owner_principal()['id']):
      self.assertEqual(updates(pid), [('principal', {'id': pid})])
    self.assertEqual(owner.call('POST', f'/api/v1/admin/principals/{member.pid}/revoke', {})[0], 200)
    self.assertEqual(updates(member.pid), [])
    self.assertEqual(owner.call('PATCH', f'{self.admin}/{aid}', {'project_ids': []})[0], 200)
    self.assertEqual((alice.call('GET', url)[0], updates(bid)), (404, []))

  def test_guest_can_read_only_avatars_referenced_in_their_scope(self):
    owner = self.owner()
    member, other = self.agent(owner, 'pictured'), self.agent(owner, 'elsewhere')
    project = owner.call('POST','/api/v1/projects',{'name':'Pictures', 'member_ids':[member.pid]})[1]['project']
    guest = Client(self.base)
    _, ident = self.signup(guest, self.invite(owner, project_ids=[project['id']]), 'avatar-reader')
    def upload(resource, pid, tag):
      raw = b'\x89PNG\r\n\x1a\n' + bytes([tag])*70
      st, result = owner.call('POST',f'/api/v1/admin/{resource}/{pid}/avatar',raw)
      self.assertEqual(st,200,result)
      return result['url'], raw
    face, photo = upload('principals',member.pid,1)
    outside, _ = upload('principals',other.pid,2)
    badge, image = upload('projects',project['id'],3)
    self.assertEqual(guest.call('GET',face),(200,photo))
    self.assertIn('no-store',guest.last_headers['Cache-Control'])
    self.assertEqual(guest.call('GET',badge),(200,image))
    self.assertEqual(guest.call('GET',outside)[0],404)
    board = guest.call('GET','/api/v1/board')[1]
    self.assertEqual(board['agents'][0]['avatar']['image'],face)
    self.assertEqual(board['projects'][0]['avatar']['image'],badge)
    owner.call('PATCH',self.admin+f"/{ident['user']['principal_id']}",{'project_ids':[]})
    self.assertEqual(guest.call('GET',face)[0],404)
    self.assertEqual(guest.call('GET',badge)[0],404)

  def test_guest_cookie_is_forbidden_by_all_privileged_route_guards(self):
    owner, guest = self.owner(), Client(self.base)
    self.assertEqual(self.signup(guest,self.invite(owner),'guard-reader')[0],200)
    handler = mock.Mock()
    handler.server.app = self.app
    handler.headers = {'Cookie': '; '.join(c.name+'='+c.value for c in guest.jar), 'Sec-Fetch-Site':'same-origin'}
    for method, rx, mode, _ in web.ROUTES:
      if mode not in (web.ADMIN, web.ADMIN_API, web.EITHER, web.AGENT):
        continue
      with self.subTest(method=method, route=rx.pattern):
        with self.assertRaises(web.ApiError) as err:
          web.Ctx(handler).authenticate(mode, method, touch=False)
        self.assertEqual(err.exception.status,403)

  def test_guest_card_answer_policy_and_default_lead_delivery(self):
    owner = self.owner()
    lead = self.agent(owner, 'card-lead')
    other = self.agent(owner, 'task-lead')
    def call(client, method, path, data=None, status=200):
      got, result = client.call(method, '/api/v1' + path, data)
      self.assertEqual(got, status, result)
      return result
    project = call(owner, 'POST', '/projects', {'name':'Cards', 'pm_principal_id':lead.pid, 'member_ids':[lead.pid, other.pid]})['project']
    task = call(owner, 'POST', f"/projects/{project['id']}/tasks",
                {'title':'Review', 'assignee_ids':[other.pid], 'leader_principal_id':other.pid})['task']
    first = self.invite(owner, project_ids=[project['id']], can_message_agents=True)
    second = self.invite(owner, task_ids=[task['id']])
    invites = call(owner, 'GET', '/admin/guests')['invites']
    self.assertEqual([(r['project_ids'],r['task_ids']) for r in invites[:2]], [([], [task['id']]), ([project['id']], [])])
    alice, bob = Client(self.base), Client(self.base)
    self.assertEqual(self.signup(alice, first, 'alice')[0], 200)
    self.assertEqual(self.signup(bob, second, 'bob')[0], 200)
    for client, role in [(owner, 'admin'), (alice, 'guest')]:
      user = call(client, 'GET', '/auth/me')['user']
      self.assertEqual(user['role'], role)
      self.assertEqual(set(user), {'username','handle','principal_id','display_name','role'})
    groups = {g['id']: g for g in call(alice, 'GET', '/conversations')['conversations']}
    for entry, expected in [(project, lead), (task, other)]:
      cid = entry['conversation_id']
      self.assertEqual(groups[cid]['default_lead']['id'], expected.pid)
      message = call(alice, 'POST', f'/conversations/{cid}/messages', {'body':'Please review the minutes'})['message']
      self.assertNotIn('deliveries', message)
      self.assertNotIn('state', message)
      self.assertEqual([d['recipient_id'] for d in self.app.message_view(message['id'])['deliveries']], [expected.pid])
    cid = task['conversation_id']
    def card(policy, title='Decision'):
      spec = {'title':title, 'questions':[{'id':'pick','label':'Choice','type':'text'}]}
      if policy is not None:
        spec['can_answer'] = policy
      return '\x60\x60\x60lyra-questions\n' + json.dumps(spec) + '\n\x60\x60\x60'
    def thread(spec):
      mid = call(other, 'POST', f'/conversations/{cid}/messages', {'body':spec})['message']['id']
      return f'/messages/{mid}/reply'
    for policy, authorized in [(None, ()), ('owner', ()), ('guests', (alice,bob)), ('all', (alice,bob)),
                               (['@ALIce'], (alice,)), (['alice',42], ()), ('everyone', ())]:
      path = thread(card(policy))
      for who in (alice, bob, owner):
        permitted = who in authorized or who is owner
        res = call(who, 'POST', path, {'body':'@task-lead\n**Answers: Decision**\n- **Choice:** A'},
                   200 if permitted else 403)
        if not permitted:
          self.assertEqual(res['error'], 'question_card_forbidden')
      self.assertIn('message', call(bob, 'POST', path, {'body':'Can you clarify the choices?'}))
    path = thread(card('owner', ''))
    self.assertEqual(call(alice, 'POST', path, {'body':'**Answers**\n- **Choice:** A'}, 403)['error'], 'question_card_forbidden')
    quoted = thread('\n'.join('> ' + line for line in card(['alice']).splitlines()))
    self.assertEqual(call(bob, 'POST', quoted, {'body':'**Answers: Decision**'}, 403)['error'], 'question_card_forbidden')
    self.assertIn('message', call(alice, 'POST', quoted, {'body':'**Answers: Decision**'}))
    other_card = card('owner', 'Private').replace('Choice', 'Owner choice')
    mixed = thread(card(['alice']) + '\n' + other_card)
    self.assertIn('message', call(alice, 'POST', mixed, {'body':'**Answers: Decision**\n- **Choice:** A'}))
    self.assertEqual(call(alice, 'POST', mixed, {'body':'**Answers: Private**\n- **Owner choice:** A'}, 403)['error'], 'question_card_forbidden')
    singular_path = thread(card(['alice'], 'Singular').replace('```lyra-questions', '```lyra-question'))
    self.assertEqual(call(bob, 'POST', singular_path, {'body':'**Answers: Singular**\n- **Choice:** A'}, 403)['error'], 'question_card_forbidden')
    self.assertIn('message', call(alice, 'POST', singular_path, {'body':'**Answers: Singular**\n- **Choice:** A'}))
    # Task #407: multi-card guest ACL with trailing Additional notes + exact-length tie-break
    guest_slot = '\x60\x60\x60lyra-questions\n' + json.dumps({
      'title': 'Slot', 'can_answer': 'guests', 'questions': [{'id': 'slot', 'label': 'Slot?', 'type': 'text'}]
    }) + '\n\x60\x60\x60'
    owner_notes = '\x60\x60\x60lyra-questions\n' + json.dumps({
      'title': 'Approve', 'can_answer': 'owner',
      'questions': [{'id': 'ok', 'label': 'Approve?', 'type': 'text'}, {'id': 'n', 'label': 'Additional notes', 'type': 'text'}]
    }) + '\n\x60\x60\x60'
    mixed_notes = thread(guest_slot + '\n' + owner_notes)
    self.assertIn('message', call(alice, 'POST', mixed_notes, {
      'body': '**Answers: Slot**\n- **Slot?** 3pm\n- **Additional notes:** 5m late'
    }))
    self.assertEqual(call(alice, 'POST', mixed_notes, {
      'body': '**Answers: Approve**\n- **Approve?** yes\n- **Additional notes:** ok'
    }, 403)['error'], 'question_card_forbidden')
    untitled_guest = '\x60\x60\x60lyra-questions\n' + json.dumps({
      'can_answer': 'guests', 'questions': [{'id': 'p', 'label': 'Pick', 'type': 'text'}]
    }) + '\n\x60\x60\x60'
    untitled_owner = '\x60\x60\x60lyra-questions\n' + json.dumps({
      'can_answer': 'owner',
      'questions': [{'id': 'p', 'label': 'Pick', 'type': 'text'}, {'id': 'n', 'label': 'Additional notes', 'type': 'text'}]
    }) + '\n\x60\x60\x60'
    tie_acl = thread(untitled_guest + '\n' + untitled_owner)
    self.assertEqual(call(alice, 'POST', tie_acl, {
      'body': '**Answers**\n- **Pick:** A\n- **Additional notes:** hi'
    }, 403)['error'], 'question_card_forbidden')
    shared = call(alice, 'GET', f'/conversations/{cid}/messages')['messages']
    self.assertTrue(all('deliveries' not in m and 'progress' not in m and 'state' not in m for m in shared))

  def test_guest_event_stream_filters_and_closes_on_disable(self):
    owner = self.owner()
    agent = self.agent(owner, 'event-agent')
    p = owner.call('POST','/api/v1/projects',{'name':'Scoped event','member_ids':[agent.pid]})[1]['project']
    guest = Client(self.base)
    _, data = self.signup(guest, self.invite(owner, project_ids=[p['id']]), 'event-reader')
    gid = data['user']['principal_id']
    with guest.opener.open(self.base + '/api/v1/events', timeout=8) as stream:
      def event():
        lines = []
        while True:
          line = stream.readline()
          if not line or line == b'\n':
            return b''.join(lines)
          lines.append(line)
      self.assertIn(b'event: workspace', event())
      owner.call('POST','/api/v1/messages', {'to':agent.pid,'body':'private data'})
      owner.call('POST',f"/api/v1/conversations/{p['conversation_id']}/messages", {'body':'public to guest'})
      frame = event().decode().splitlines()
      self.assertEqual(frame[1], 'event: message')
      payload = json.loads(frame[2][6:])
      self.assertEqual(set(payload), {'type', 'id', 'conversation_id', 'sender_id', 'mentions_me'})
      self.assertEqual(payload['conversation_id'], p['conversation_id'])
      self.assertEqual(event(), b'event: workspace\ndata: {}\n')
      owner.call('PATCH', self.admin + f'/{gid}', {'project_ids': []})
      self.assertEqual(event(), b'event: workspace\ndata: {}\n')
      owner.call('POST',f"/api/v1/conversations/{p['conversation_id']}/messages", {'body':'no longer assigned'})
      owner.call('DELETE', self.admin + f'/{gid}')
      self.assertEqual(event(), b'event: signed-out\ndata: {}\n')

  def test_background_reads_and_stream_events_preserve_guest_idle_deadline(self):
    owner = self.owner(remember=True)
    project = owner.call('POST', '/api/v1/projects', {'name': 'Idle session'})[1]['project']
    guest = Client(self.base)
    st, data = guest.call('POST', self.auth + '/signup', {
      'code': self.invite(owner, project_ids=[project['id']]), 'username': 'idle-guest', 'password': PASSWORD})
    self.assertEqual(st, 200, data)
    gid = data['user']['principal_id']

    def session_times():
      return tuple(self.app.db.one('SELECT s.last_seen_at,s.expires_at FROM web_sessions s '
                                   'JOIN users u ON u.id=s.user_id WHERE u.principal_id=?', (gid,)))

    issued = session_times()
    self.clock.advance(5)
    self.assertEqual(guest.call('GET', '/api/v1/auth/me')[0], 200)
    active = session_times()
    self.assertGreater(active[1], issued[1])
    self.clock.advance(5)
    self.assertEqual(guest.call('GET', '/api/v1/me')[0], 403)
    self.assertEqual(guest.call('GET', '/api/v1/board?passive=1')[0], 200)
    with guest.opener.open(self.base + '/api/v1/events', timeout=5) as stream:
      def event():
        lines = []
        for line in stream:
          if line == b'\n':
            break
          lines.append(line)
        return b''.join(lines)

      self.assertIn(b'event: workspace', event())
      grant_path = self.admin + f'/{gid}'
      self.assertEqual(owner.call('PATCH', grant_path, {'project_ids': []})[0], 200)
      self.assertIn(b'event: workspace', event())
      self.assertEqual(session_times(), active)
      self.clock.advance(active[1] - self.clock() + 1)
      self.assertEqual(owner.call('PATCH', grant_path, {'project_ids': [project['id']]})[0], 200)
      self.assertIn(b'event: signed-out', event())
    self.assertEqual(guest.call('GET', '/api/v1/auth/me?passive=1')[0], 401)

  def test_project_members_and_managers_exclude_guests(self):
    owner = self.owner()
    agent = self.agent(owner, 'eligible-manager')
    guest = Client(self.base)
    _, data = self.signup(guest, self.invite(owner), 'project-reader')
    gid = data['user']['principal_id']
    path = '/api/v1/projects'
    project = owner.call('POST', path, {'name': 'Membership validation', 'pm_principal_id': agent.pid})[1]['project']
    for field in ({'member_ids': [agent.pid, gid]}, {'pm_principal_id': gid}):
      for method, target in [('POST', path), ('PATCH', path + '/' + str(project['id']))]:
        with self.subTest(method=method, field=field):
          status, error = owner.call(method, target, {'name': 'Invalid membership', **field})
          self.assertEqual((status, error.get('error')), (422, 'bad_members'))
    self.assertIsNone(self.app.db.one('SELECT id FROM projects WHERE name=?', ('Invalid membership',)))
    self.assertEqual(self.app.db.one('SELECT pm_principal_id FROM projects WHERE id=?', (project['id'],))[0], agent.pid)
    for table in ('project_members', 'conversation_members'):
      self.assertIsNone(self.app.db.one(f'SELECT 1 FROM {table} WHERE principal_id=?', (gid,)))

  def test_signed_out_stream_writes_after_releasing_database_lock(self):
    ctx, handler = mock.Mock(), mock.Mock()
    lock = ctx.app.db.lock = threading.Lock()
    ctx.app.db.read.return_value = contextlib.nullcontext()   # Task #329: reads use a snapshot, not db.lock
    ctx.principal = {'id': 7, 'kind': 'guest'}
    ctx.app.events.latest_id.return_value = 0
    ctx.app.events.since.return_value = []
    handler.headers = {}
    ctx.query.return_value = {}
    ctx.app.user_for_cookie.return_value = None
    handler.server.stopping = False
    def require_unlocked(*args):
      self.assertFalse(lock.locked())
    handler.wfile.write.side_effect = require_unlocked
    handler.wfile.flush.side_effect = require_unlocked
    web.Handler._guest_sse(handler, ctx)
    handler.wfile.write.assert_called_with(b'event: signed-out\ndata: {}\n\n')
    ctx.app.user_for_cookie.assert_called_once_with(ctx.cookie(), touch=False)

  def test_guest_sse_keepalive_emits_tick_event(self):
    ctx, handler = mock.Mock(), mock.Mock()
    lock = ctx.app.db.lock = threading.Lock()
    ctx.app.db.read.return_value = contextlib.nullcontext()   # Task #329: reads use a snapshot, not db.lock
    ctx.principal = {'id': 7, 'kind': 'guest'}
    ctx.app.db.all.return_value = []
    ctx.app.events.latest_id.return_value = 0
    ctx.app.events.since.return_value = []
    ctx.app.guest_task_now.return_value = {}
    ctx.app.user_for_cookie.return_value = {'id': 1}
    ctx.app.now.return_value = 1234.5678
    ctx.app.events.wait.return_value = False
    handler.headers = {}
    ctx.query.return_value = {}
    handler.server.stopping = False
    chunks = []
    flushes = 0

    def record_write(data):
      self.assertFalse(lock.locked())
      chunks.append(data)

    def handle_flush():
      nonlocal flushes
      self.assertFalse(lock.locked())
      flushes += 1
      if flushes >= 2:
        handler.server.stopping = True

    handler.wfile.write.side_effect = record_write
    handler.wfile.flush.side_effect = handle_flush
    web.Handler._guest_sse(handler, ctx)
    self.assertIn(b'event: tick\ndata: {"ts": 1234.568}\n\n', chunks)
    self.assertNotIn(b': keepalive\n\n', chunks)
    ctx.app.user_for_cookie.assert_called_once_with(ctx.cookie(), touch=False)

  def test_event_log_wait_ignores_noop_notify_until_event_or_timeout(self):
    from lyra_server.events import EventLog

    evlog = EventLog(self.app.db, self.clock)
    latest = evlog.latest_id()

    def noop_notify():
      time.sleep(0.02)
      evlog.notify()

    t1 = threading.Thread(target=noop_notify, daemon=True)
    t1.start()
    started = time.monotonic()
    self.assertFalse(evlog.wait(latest, 0.12))
    elapsed = time.monotonic() - started
    t1.join(timeout=1.0)
    self.assertGreaterEqual(elapsed, 0.10)

    def append_event():
      time.sleep(0.02)
      with self.app.db.tx() as c:
        evlog.append(c, 'presence', id=1, online=True)
      evlog.notify()

    t2 = threading.Thread(target=append_event, daemon=True)
    t2.start()
    self.assertTrue(evlog.wait(latest, 1.0))
    t2.join(timeout=1.0)

    cur = evlog.latest_id()

    def close_log():
      time.sleep(0.02)
      evlog.close()

    t3 = threading.Thread(target=close_log, daemon=True)
    t3.start()
    self.assertFalse(evlog.wait(cur, 1.0))
    t3.join(timeout=1.0)
    self.assertTrue(evlog.closed)

  def test_unused_invite_cancellation_and_account_reset_throttle(self):
    owner = self.owner()
    create = self.admin + '/invites'
    invite = owner.call('POST', create, {'label': 'Unused'})[1]
    cancel = create + '/' + str(invite['invite_id'])
    self.assertEqual(owner.call('DELETE', cancel)[0], 200)
    client = Client(self.base)
    self.assertEqual(self.signup(client, invite['code'], 'cancelled-invite')[0], 400)
    used = owner.call('POST', create, {'label': 'Redeemed'})[1]
    username = 'reset-throttle'
    st, data = self.signup(client, used['code'], username)
    self.assertEqual(st, 200, data)
    self.assertEqual(owner.call('DELETE', create + '/' + str(used['invite_id']))[0], 404)
    self.assertEqual(client.call('DELETE', cancel)[0], 403)
    gid = data['user']['principal_id']
    for _ in range(self.app.throttle.max_failures):
      self.app.throttle.fail(['guest-u:' + username, 'guest-ip:unrelated'])
    login = {'username': username, 'password': PASSWORD + ' changed'}
    self.assertEqual(client.call('POST', self.auth + '/login', login)[0], 429)
    code = owner.call('POST', f'{self.admin}/{gid}/reset', {})[1]['code']
    self.assertEqual(client.call('POST', self.auth + '/reset', {'code': code, 'password': login['password']})[0], 200)
    self.assertEqual(client.call('POST', self.auth + '/login', login)[0], 200)
    self.assertGreater(self.app.throttle.retry_after(['guest-ip:unrelated']), 0)

  def test_password_reset_during_login(self):
    from concurrent.futures import ThreadPoolExecutor
    owner = self.owner()
    guest = Client(self.base)
    st, data = self.signup(guest, self.invite(owner), 'pending-login')
    self.assertEqual(st, 200, data)
    pid = data['user']['principal_id']
    code = owner.call('POST', f'{self.admin}/{pid}/reset', {})[1]['code']
    verified = threading.Event()
    resume = threading.Event()
    verify = security.verify_password

    def wait_after_verification(*args):
      result = verify(*args)
      verified.set()
      resume.wait(5)
      return result

    login = {'username': 'pending-login', 'password': PASSWORD}
    client = Client(self.base)
    with ThreadPoolExecutor(max_workers=1) as executor, mock.patch.object(security, 'verify_password', wait_after_verification):
      pending = executor.submit(client.call, 'POST', self.auth + '/login', login)
      try:
        self.assertTrue(verified.wait(5))
        self.assertEqual(guest.call('POST', self.auth + '/reset', {'code': code, 'password': PASSWORD + ' new'})[0], 200)
      finally:
        resume.set()
      self.assertEqual(pending.result(timeout=5)[0], 401)
    for session in (guest, client):
      self.assertEqual(session.call('GET', '/api/v1/auth/me')[0], 401)

  def test_assignments_survive_signup_and_invalid_edits_roll_back(self):
    owner = self.owner()
    a = self.agent(owner, 'grant-member')
    pid = owner.call('POST', '/api/v1/projects', {'name': 'Guest grants', 'member_ids': [a.pid]})[1]['project']['id']
    path = f'/api/v1/projects/{pid}/tasks'
    tid = owner.call('POST', path, {'title': 'Read', 'assignee_ids': [a.pid]})[1]['task']['id']
    code = self.invite(owner, project_ids=[pid, pid], task_ids=[tid])
    client = Client(self.base)
    st, data = self.signup(client, code, 'grant-reader')
    self.assertEqual(st, 200, data)
    guest_id = data['user']['principal_id']
    entry = f'{self.admin}/{guest_id}'

    def assignments():
      guests = owner.call('GET', self.admin)[1]['guests']
      row = next(r for r in guests if r['guest_id'] == guest_id)
      return row['project_ids'], row['task_ids']

    self.assertEqual(assignments(), ([pid], [tid]))
    self.assertEqual(owner.call('PATCH', entry, {'project_ids': [], 'task_ids': [2**62]})[0], 422)
    self.assertEqual(assignments(), ([pid], [tid]))
    self.assertEqual(owner.call('PATCH', entry, {'project_ids': []})[0], 200)
    self.assertEqual(assignments(), ([], [tid]))
    self.assertEqual(client.call('PATCH', entry, {'project_ids': [pid]})[0], 403)

  def test_v13_upgrade_preserves_existing_accounts_and_badges(self):
    from lyra_server.db import Database
    with tempfile.TemporaryDirectory() as tmp:
      path = Path(tmp) / 'v13.db'
      with self.app.db.lock, sqlite3.connect(path) as snap:
        self.app.db.conn.backup(snap)
        for table in ('guest_upload_chats', 'guest_reset_codes', 'guest_tasks', 'guest_projects', 'guest_invites'):
          snap.execute(f'DROP TABLE {table}')
        snap.execute("UPDATE meta SET value='13' WHERE key='schema_version'")
        snap.execute("INSERT OR REPLACE INTO role_badges(role,glyph) VALUES ('senator','shield')")
        old = snap.execute("SELECT id,principal_id,password_hash FROM users WHERE role='admin'").fetchone()
      snap.close()
      for _ in range(2):
        db = Database(path)
        try:
          self.assertEqual(db.one("SELECT value FROM meta WHERE key='schema_version'")[0], str(SCHEMA_VERSION))
          self.assertEqual(tuple(db.one("SELECT id,principal_id,password_hash FROM users WHERE role='admin'")), old)
          self.assertEqual(db.one("SELECT glyph FROM role_badges WHERE role='senator'")[0], 'shield')
          self.assertEqual(db.one('SELECT COUNT(*) FROM guest_invites')[0], 0)
          self.assertEqual(db.all('PRAGMA foreign_key_check'), [])
        finally:
          db.close()


# =============================================================================
# One-time invites, re-admission, instances (D6, D2)
# =============================================================================

class InviteTests(ServerCase):

  def test_invite_single_use_and_retry_window(self):
    o = self.owner()
    a = self.agent(o, 'single')
    payload = {'invite_code': a.invite['code'], 'client_key': 'ck-single-0123456789abcdef',
               'handle': 'single', 'address': 'echo://testhost/single'}
    other = Client(self.base, origin=None)
    st, body = other.call('POST', '/api/v1/join', {**payload, 'client_key': 'someone-else-0123456789'})
    self.assertEqual((st, body['error']), (409, 'invite_used'))
    # i. Lost response: same client key inside the window rotates the token.
    st, again = other.call('POST', '/api/v1/join', payload)
    self.assertEqual(st, 200, again)
    self.assertTrue(again['rotated'])
    self.assertEqual(a.call('GET', '/api/v1/me')[0], 401)  # old token revoked
    a.token = again['token']
    self.assertEqual(a.call('GET', '/api/v1/me')[0], 200)
    self.clock.advance(self.settings.invite_retry_window_sec + 1)
    self.assertEqual(other.call('POST', '/api/v1/join', payload)[0], 409)

  def test_expired_and_cancelled_invites(self):
    o = self.owner()
    st, inv = o.call('POST', '/api/v1/admin/invites', {'handle': 'late'})
    self.clock.advance(86400 + 1)
    o = self.owner()  # browser session idles out after 12 hours, as designed
    j = Client(self.base, origin=None)
    st, body = j.call('POST', '/api/v1/join', {'invite_code': inv['code'],
                                              'client_key': 'ck-late-0123456789abcdef'})
    self.assertEqual((st, body['error']), (410, 'invite_expired'))
    st, inv2 = o.call('POST', '/api/v1/admin/invites', {'handle': 'cxl'})
    self.assertEqual(o.call('DELETE', f"/api/v1/admin/invites/{inv2['invite']['id']}")[0], 200)
    st, body = j.call('POST', '/api/v1/join', {'invite_code': inv2['code'],
                                              'client_key': 'ck-cxl-0123456789abcdef'})
    self.assertEqual(st, 410)

  def test_bad_code_rejected(self):
    j = Client(self.base, origin=None)
    st, body = j.call('POST', '/api/v1/join', {'invite_code': 'lyra-inv_nope',
                                              'client_key': 'ck-x-0123456789abcdef'})
    self.assertEqual((st, body['error']), (401, 'bad_invite'))

  def test_revoke_then_readmit_keeps_history(self):
    o = self.owner()
    a = self.agent(o, 'phoenix')
    st, sent = o.call('POST', '/api/v1/messages', {'to': a.pid, 'body': 'before revoke'})
    conv = sent['message']['conversation_id']
    st, r = o.call('POST', f'/api/v1/admin/principals/{a.pid}/revoke', {})
    self.assertEqual((st, r['failed_messages']), (200, 1))
    self.assertEqual(a.call('GET', '/api/v1/me')[0], 401)
    st, msgs = o.call('GET', f'/api/v1/conversations/{conv}/messages')
    self.assertEqual(msgs['messages'][0]['state'], 'failed')
    self.assertEqual(msgs['messages'][0]['state_reason'], 'recipient revoked')
    st, inv = o.call('POST', '/api/v1/admin/invites', {'target_principal_id': a.pid})
    self.assertEqual(st, 200, inv)
    b = Client(self.base, origin=None)
    st, j = b.call('POST', '/api/v1/join', {'invite_code': inv['code'],
                                           'client_key': 'ck-phoenix2-0123456789ab',
                                           'address': 'echo://testhost/phoenix'})
    self.assertEqual(st, 200, j)
    self.assertEqual(j['principal']['id'], a.pid)  # same identity, no UNIQUE error
    b.token = j['token']
    st, hist = b.call('GET', '/api/v1/history?with=owner')
    self.assertEqual(hist['conversation_id'], conv)
    self.assertEqual(hist['messages'][0]['body'], 'before revoke')

  def test_active_identity_clash_rejected(self):
    o = self.owner()
    self.agent(o, 'twin')
    st, inv = o.call('POST', '/api/v1/admin/invites', {'handle': 'twin'})
    j = Client(self.base, origin=None)
    st, body = j.call('POST', '/api/v1/join', {'invite_code': inv['code'],
                                              'client_key': 'ck-twin2-0123456789abcdef'})
    self.assertEqual((st, body['error']), (409, 'identity_in_use'))

  def test_second_live_instance_conflicts(self):
    o = self.owner()
    a = self.agent(o, 'solo')
    st, body = a.call('POST', '/api/v1/checkin', {'instance_id': 'other-process'})
    self.assertEqual((st, body['error']), (409, 'instance_conflict'))
    self.clock.advance(self.settings.checkin_ttl_sec + 1)
    self.assertEqual(a.call('POST', '/api/v1/checkin', {'instance_id': 'other-process'})[0], 200)


# =============================================================================
# Presence and check-ins (brief s2, walkthrough i)
# =============================================================================

class PresenceTests(ServerCase):

  def test_pausing_one_agent_only_takes_it_offline(self):
    self.settings.checkin_offline_grace_sec = 0     # Task #329: this timeline pins the 45 s TTL itself (no N6 grace)
    self.addCleanup(setattr, self.settings, 'checkin_offline_grace_sec', -1)
    o = self.owner()
    a = self.agent(o, 'alpha')
    b = self.agent(o, 'beta')
    self.clock.advance(30)
    self.checkin(b)  # alpha pauses, beta keeps checking in
    self.clock.advance(20)
    self.app.sweep_once()
    self.assertFalse(self.board_agent(o, a.pid)['presence']['online'])
    self.assertTrue(self.board_agent(o, b.pid)['presence']['online'])
    self.checkin(a)
    self.assertTrue(self.board_agent(o, a.pid)['presence']['online'])

  def test_unknown_metadata_and_status(self):
    o = self.owner()
    a = self.agent(o, 'quiet')
    st = self.board_agent(o, a.pid)['presence']['status']
    self.assertIsNone(st.get('model'))
    self.checkin(a, status={'model': 'Opus 5.5', 'effort': 'high', 'context_pct': 140, 'busy': True})
    st = self.board_agent(o, a.pid)['presence']['status']
    self.assertEqual((st['model'], st['effort'], st['context_pct'], st['busy']),
                     ('Opus 5.5', 'high', 100.0, True))

  def test_routine_checkins_add_no_events(self):
    o = self.owner()
    a = self.agent(o, 'steady')
    before = self.app.events.latest_id()
    for _ in range(40):
      self.clock.advance(15)
      self.checkin(a)
    self.assertEqual(self.app.events.latest_id(), before)

  def test_busy_progress_grace_prevents_false_offline_without_masking_crashes(self):
    self.settings.checkin_offline_grace_sec = 0     # Task #329: this timeline pins the 45 s TTL itself (no N6 grace)
    self.addCleanup(setattr, self.settings, 'checkin_offline_grace_sec', -1)
    o = self.owner()
    busy_live = self.agent(o, 'busylive')
    busy_crash = self.agent(o, 'busycrash')
    idle_crash = self.agent(o, 'idlecrash')

    # Policy exposes checkin_busy_grace_sec (default 90s) and config validation enforces grace >= ttl.
    pol = self.api(busy_live, 'POST', 'checkin', {'instance_id': 'inst-busylive', 'status': {'busy': True}})
    self.assertEqual(pol['server']['checkin_busy_grace_sec'], 90)
    self.assertEqual(config.describe(self.settings)['checkin_busy_grace_sec'], 90)
    bad = config.Settings(data_dir=self.settings.data_dir, checkin_ttl_sec=45, checkin_busy_grace_sec=30)
    with self.assertRaises(config.ConfigError):
      config.validate(bad)

    # Start active turns on busy_live and busy_crash; keep idle_crash idle.
    self.checkin(busy_live, status={'busy': True})
    self.checkin(busy_crash, status={'busy': True})
    self.checkin(idle_crash, status={'busy': False})
    m_live = self.api(o, 'POST', 'messages', {'to': busy_live.pid, 'body': 'long turn'})['message']['id']
    m_crash = self.api(o, 'POST', 'messages', {'to': busy_crash.pid, 'body': 'crashed turn'})['message']['id']
    self.api(busy_live, 'PUT', f'messages/{m_live}/progress', {'phase': 'working', 'summary': 'Step 1'})
    self.api(busy_crash, 'PUT', f'messages/{m_crash}/progress', {'phase': 'working', 'summary': 'Step 1'})

    # Queue an extra waiting message on busy_live to verify Needs you would flag it if it went offline.
    self.api(o, 'POST', 'messages', {'to': busy_live.pid, 'body': 'queued while busy'})

    # At t+30s: busy_live posts fresh progress (updating last_activity_at); busy_crash and idle_crash stay silent.
    self.clock.advance(30)
    t_prog1 = self.clock()
    self.api(busy_live, 'PUT', f'messages/{m_live}/progress', {'phase': 'working', 'summary': 'Step 2'})
    row = self.app.db.one('SELECT last_activity_at, last_checkin_at FROM presence WHERE principal_id=?', (busy_live.pid,))
    self.assertEqual(row['last_activity_at'], t_prog1)
    self.assertLess(row['last_checkin_at'], t_prog1)

    # At t+50s (past 45s checkin_ttl_sec, within 90s busy grace):
    # - busy_live stays online & working with live progress card intact
    # - busy_crash (silent for 50s) goes offline and its progress is reaped
    # - idle_crash (silent for 50s) goes offline strictly at 45s
    self.clock.advance(20)
    res = self.app.sweep_once()
    self.assertEqual(res['offline'], 2)
    self.assertEqual(res['reaped_progress'], 1)
    p_live = self.app.presence_view(busy_live.pid)
    self.assertTrue(p_live['online'])
    self.assertEqual(p_live['effective_status'], 'working')
    self.assertEqual(self.app.message_view(m_live)['progress']['phase'], 'working')
    self.assertFalse(self.app.presence_view(busy_crash.pid)['online'])
    self.assertEqual(self.app.presence_view(busy_crash.pid)['effective_status'], 'offline')
    self.assertIsNone(self.app.message_view(m_crash)['progress'])
    self.assertFalse(self.app.presence_view(idle_crash.pid)['online'])
    self.assertEqual(self.app.presence_view(idle_crash.pid)['effective_status'], 'offline')

    # Posting progress while already offline MUST NOT revive an offline agent.
    self.api(busy_crash, 'PUT', f'messages/{m_crash}/progress', {'phase': 'working', 'summary': 'late'})
    self.assertFalse(self.app.presence_view(busy_crash.pid)['online'])

    # At t+70s: busy_live posts progress again; still within 90s hard grace -> stays online & working.
    self.clock.advance(20)
    self.api(busy_live, 'PUT', f'messages/{m_live}/progress', {'phase': 'working', 'summary': 'Step 3'})
    self.app.sweep_once()
    self.assertTrue(self.app.presence_view(busy_live.pid)['online'])
    self.assertEqual(self.app.presence_view(busy_live.pid)['effective_status'], 'working')
    self.assertEqual(self.app.message_view(m_live)['progress']['phase'], 'working')

    # At t+91s (past hard 90s checkin_busy_grace_sec cap): even with recent progress, flips offline & reaps progress.
    self.clock.advance(21)
    res_cap = self.app.sweep_once()
    self.assertEqual(res_cap['offline'], 1)
    self.assertGreaterEqual(res_cap['reaped_progress'], 1)
    self.assertFalse(self.app.presence_view(busy_live.pid)['online'])
    self.assertEqual(self.app.presence_view(busy_live.pid)['effective_status'], 'offline')
    self.assertIsNone(self.app.message_view(m_live)['progress'])

    # Mid-grace crash: checks in at t=0, posts progress at t=30, then crashes -> goes offline at t=76 (45s after last progress).
    self.checkin(busy_live, status={'busy': True})
    m_mid = self.api(o, 'POST', 'messages', {'to': busy_live.pid, 'body': 'mid-grace crash'})['message']['id']
    self.clock.advance(30)
    self.api(busy_live, 'PUT', f'messages/{m_mid}/progress', {'phase': 'working', 'summary': 'Before crash'})
    self.clock.advance(20)  # t=50 (20s since progress) -> still online
    self.app.sweep_once()
    self.assertTrue(self.app.presence_view(busy_live.pid)['online'])
    self.clock.advance(26)  # t=76 (46s since progress, still < 90s) -> offline!
    self.app.sweep_once()
    self.assertFalse(self.app.presence_view(busy_live.pid)['online'])
    self.assertEqual(self.app.presence_view(busy_live.pid)['effective_status'], 'offline')
    self.assertIsNone(self.app.message_view(m_mid)['progress'])

  def test_teammates(self):
    o = self.owner()
    a = self.agent(o, 'tm1', modes=('queue', 'jump'))
    b = self.agent(o, 'tm2')
    st, r = b.call('GET', '/api/v1/teammates')
    mates = {t['handle']: t for t in r['teammates']}
    self.assertIn('owner', mates)
    self.assertEqual(mates['tm1']['modes'], ['queue', 'jump'])
    self.assertNotIn('tm2', mates)


# =============================================================================
# Messaging, replies, reactions, visibility (brief s3, D3)
# =============================================================================

class MessagingTests(ServerCase):

  def test_owner_round_trip_with_reply_and_reaction(self):
    o = self.owner()
    a = self.agent(o, 'dario')
    st, sent = o.call('POST', '/api/v1/messages', {'to': a.pid, 'body': 'ping 42', 'from': 999})
    m = sent['message']
    self.assertEqual((m['state'], m['sender']['kind']), ('waiting', 'owner'))
    got = self.claim(a)
    self.assertEqual(got['message']['body'], 'ping 42')
    self.assertEqual(a.call('POST', f"/api/v1/deliveries/{got['lease_id']}/delivered", {})[0], 200)
    st, rep = a.call('POST', f"/api/v1/messages/{m['id']}/reply", {'body': 'pong 42'})
    self.assertEqual(st, 200, rep)
    self.assertEqual(rep['message']['state'], 'delivered')  # owner reads on the board
    self.assertEqual(rep['message']['reply_to']['id'], m['id'])
    self.assertEqual(a.call('PUT', f"/api/v1/messages/{m['id']}/reactions/%E2%8C%A8%EF%B8%8F")[0], 200)
    st, msgs = o.call('GET', f"/api/v1/conversations/{m['conversation_id']}/messages")
    first, second = msgs['messages']
    self.assertEqual(first['state'], 'delivered')
    self.assertEqual(first['reactions'][0]['emoji'], '⌨️')
    self.assertEqual(second['sender']['handle'], 'dario')
    self.assertEqual(a.call('DELETE', f"/api/v1/messages/{m['id']}/reactions/%E2%8C%A8%EF%B8%8F")[0], 200)
    self.assertEqual(o.call('PUT', f"/api/v1/messages/{m['id']}/reactions/bad%20emoji")[0], 422)

  def test_agent_to_agent_identity_and_owner_read_only(self):
    o = self.owner()
    d = self.agent(o, 'dario2')
    c = self.agent(o, 'claude2')
    st, sent = d.call('POST', '/api/v1/messages', {'to': 'claude2', 'body': 'hi claude'})
    m = sent['message']
    self.assertEqual((m['conversation_kind'], m['sender']['handle'], m['recipient']['handle']),
                     ('agent_agent', 'dario2', 'claude2'))
    got = self.claim(c)
    self.assertEqual(got['message']['sender']['handle'], 'dario2')
    c.call('POST', f"/api/v1/deliveries/{got['lease_id']}/delivered", {})
    st, rep = c.call('POST', f"/api/v1/messages/{m['id']}/reply", {'body': 'hi dario'})
    back = self.claim(d)
    self.assertEqual((back['message']['sender']['handle'], back['message']['reply_to']['id']),
                     ('claude2', m['id']))
    # i. Owner can read but not write in agent-to-agent conversations.
    st, convs = o.call('GET', '/api/v1/conversations')
    team = next(x for x in convs['conversations'] if x['id'] == m['conversation_id'])
    self.assertTrue(team['read_only'])
    st, msgs = o.call('GET', f"/api/v1/conversations/{m['conversation_id']}/messages")
    self.assertEqual(len(msgs['messages']), 2)
    st, body = o.call('POST', f"/api/v1/messages/{m['id']}/reply", {'body': 'x'})
    self.assertEqual((st, body['error']), (403, 'read_only'))
    self.assertEqual(o.call('PUT', f"/api/v1/messages/{m['id']}/reactions/%F0%9F%91%8D")[0], 403)

  def test_non_member_cannot_reply_or_read(self):
    o = self.owner()
    a = self.agent(o, 'insider')
    x = self.agent(o, 'outsider')
    st, sent = o.call('POST', '/api/v1/messages', {'to': a.pid, 'body': 'private'})
    mid = sent['message']['id']
    self.assertEqual(x.call('POST', f'/api/v1/messages/{mid}/reply', {'body': 'sneak'})[0], 403)
    self.assertEqual(x.call('GET', f"/api/v1/conversations/{sent['message']['conversation_id']}/messages")[0], 403)

  def test_duplicate_send_is_idempotent(self):
    o = self.owner()
    a = self.agent(o, 'idem')
    one = o.call('POST', '/api/v1/messages', {'to': a.pid, 'body': 'x', 'client_msg_id': 'k1'})[1]
    two = o.call('POST', '/api/v1/messages', {'to': a.pid, 'body': 'x', 'client_msg_id': 'k1'})[1]
    self.assertEqual(one['message']['id'], two['message']['id'])
    self.assertTrue(two['duplicate'])

  def test_agent_loop_guard(self):
    o = self.owner()
    a = self.agent(o, 'loopa')
    self.agent(o, 'loopb')
    self.assertEqual(config.Settings().agent_rate_per_hour, 120)     # owner decision, #1094
    cap = self.settings.agent_rate_per_hour
    codes = [a.call('POST', '/api/v1/messages', {'to': 'loopb', 'body': f'n{i}'})[0] for i in range(cap + 1)]
    self.assertEqual(codes[:cap], [200] * cap)
    self.assertEqual(codes[cap], 429)

  def test_xss_payload_is_stored_verbatim_as_data(self):
    o = self.owner()
    a = self.agent(o, 'xss')
    payload = '<script>alert(1)</script><img src=x onerror=alert(1)> [x](javascript:alert(1))'
    st, rep = a.call('POST', '/api/v1/messages', {'to': 'owner', 'body': payload})
    self.assertEqual(rep['message']['body'], payload)
    js = (ROOT / 'lyra_server' / 'static' / 'app.js').read_text('utf-8')
    for sink in ('innerHTML', 'outerHTML', 'insertAdjacentHTML', 'document.write', 'eval('):
      self.assertNotIn(sink, js, msg=f'unsafe sink {sink} in app.js')
    self.assertIn("(https:\\/\\/", js, msg='links must be restricted to https')


# =============================================================================
# Delivery modes, leases, failures (brief s4, D4, walkthrough iv)
# =============================================================================

class AttachmentTests(ServerCase):
  overrides = {'LYRA_MAX_ATTACHMENT_BYTES': '1024', 'LYRA_MAX_BODY_BYTES': '512'}
  png = b'\x89PNG\r\n\x1a\n' + bytes(600)
  endpoint = '/api/v1/attachments'

  def upload(self, client, data=None):
    st, result = client.call('POST', self.endpoint, self.png if data is None else data,
                             {'X-Filename': '..%2F%22display%22%20name.txt'})
    self.assertEqual(st, 200, result)
    return result['attachment']

  def test_formats_binary_limit_and_headers(self):
    o = self.owner()
    for data, mime in [(self.png, 'png'), (b'\xff\xd8\xff', 'jpeg'), (b'GIF87a', 'gif'),
                       (b'GIF89a', 'gif'), (b'RIFF1234WEBP', 'webp')]:
      with self.subTest(mime=mime):
        image = self.upload(o, data)
        self.assertEqual(set(image), {'id', 'url', 'mime_type', 'size_bytes', 'sha256', 'created_at', 'filename'})
        self.assertEqual(image['mime_type'], 'image/' + mime)
        self.assertEqual(image['size_bytes'], len(data))
        self.assertEqual(image['sha256'], hashlib.sha256(data).hexdigest())
        self.assertNotIn('/', image['filename'])
        self.assertEqual(o.call('GET', image['url']), (200, data))
        self.assertEqual(o.last_headers['Content-Type'], image['mime_type'])
        self.assertEqual(o.last_headers['X-Content-Type-Options'], 'nosniff')
        self.assertIn("img-src 'self';", o.last_headers['Content-Security-Policy'])
        self.assertTrue(o.last_headers['Content-Disposition'].startswith('inline; filename="'))
        self.assertEqual(o.last_headers['Cache-Control'], 'private, max-age=31536000, immutable')
        self.assertEqual(o.last_headers['ETag'], f'"{image["sha256"]}-orig"')
    for data, status, code in [(b'', 422, 'empty_attachment'), (self.png * 2, 413, 'attachment_too_large'),
                               (b'<svg/>', 415, 'unsupported_media_type'), (b'<html>', 415, 'unsupported_media_type'),
                               (b'RIFF1234FAKE', 415, 'unsupported_media_type')]:
      st, res = o.call('POST', self.endpoint, data, {'Content-Type': 'image/png'})
      self.assertEqual((st, res['error']), (status, code))
    cfg = o.call('GET', '/api/v1/board')[1]['settings']
    self.assertEqual((cfg['max_attachments_per_message'], cfg['max_attachment_bytes']), (8, 1024))

  def test_declared_png_with_text_display_name_remains_an_image(self):
    owner = self.owner()
    status, result = owner.call('POST', self.endpoint, self.png,
                                {'Content-Type': 'image/png', 'X-Filename': 'scan.txt'})
    self.assertEqual(status, 200, result)
    attachment = result['attachment']
    self.assertEqual((attachment['filename'], attachment['mime_type']), ('scan.png', 'image/png'))
    self.assertEqual(owner.call('GET', attachment['url']), (200, self.png))
    self.assertTrue(owner.last_headers['Content-Disposition'].startswith('inline;'))

  def test_file_types_limits_downloads_and_capabilities(self):
    owner = self.owner()
    agent = self.agent(owner, 'file-agent')
    self.addCleanup(setattr, self.settings, 'max_file_attachment_bytes', self.settings.max_file_attachment_bytes)
    self.settings.max_file_attachment_bytes = 64
    def upload(name, mime, data):
      return owner.call('POST', self.endpoint, data, {'X-Filename': name, 'Content-Type': mime})
    for name, mime, data in [('notes.txt', 'text/plain', b''),
                             ('test.patch', 'text/x-patch', b'example text'),
                             ('a.bundle', 'application/x-git-bundle', b'# v2 git bundle\n'),
                             ('b.bundle', 'application/x-git-bundle', b'# v3 git bundle\n')]:
      status, result = upload(name, mime, data)
      self.assertEqual(status, 200, result)
      f = result['attachment']
      self.assertEqual((f['kind'], f['available'], f['size_bytes'], f['sha256']),
                       ('file', True, len(data), hashlib.sha256(data).hexdigest()))
      self.assertEqual(owner.call('GET', f['url']), (200, data))
      self.assertEqual(owner.last_headers['Content-Disposition'], "attachment; filename*=UTF-8''" + name)
      self.assertEqual(owner.last_headers['X-Content-Type-Options'], 'nosniff')
    name = '..%2F' + 'x' * 125 + '%0Anotes.txt'
    self.assertEqual(len(upload(name, 'text/plain', bytes(64))[1]['attachment']['filename']), 120)
    self.assertEqual(upload('notes.txt', 'text/plain', b'a'*65)[0], 413)
    for name, mime, data in [('notes.txt', 'text/plain', b'\xff'), ('draft.patch', 'text/plain', b'abc'),
                             ('draft.patch', 'text/x-patch', b'\xff'), ('raw.bin', 'text/plain', b'abc'),
                             ('work.bundle', 'application/x-git-bundle', b'ordinary text')]:
      st, err = upload(name, mime, data)
      self.assertEqual((st, err['message']), (415, 'Only .bundle, .patch and .txt files'))
    payload = {'to': agent.pid, 'attachment_ids': [f['id']]}
    self.checkin(agent, capabilities={'images': True, 'files': False})
    st, sent = owner.call('POST', '/api/v1/messages', payload)
    self.assertEqual(st, 200, sent)
    self.assertEqual([a['id'] for a in sent['message']['attachments']], [f['id']])
    self.checkin(agent, capabilities={'files': True})
    f2 = upload('c.bundle', 'application/x-git-bundle', b'# v2 git bundle\n')[1]['attachment']
    message = owner.call('POST', '/api/v1/messages', {'to': agent.pid, 'attachment_ids': [f2['id']]})[1]['message']
    quote = agent.call('POST', f"/api/v1/messages/{message['id']}/reply", {'body': 'received'})
    self.assertEqual(quote[1]['message']['reply_to']['excerpt'], '[File] c.bundle')
    path = self.app.db.one('SELECT storage_relpath FROM attachments WHERE id=?', (f2['id'],))[0]
    stored = self.settings.attachments_path / path
    self.addCleanup(stored.write_bytes, stored.read_bytes())
    stored.unlink()
    self.assertEqual(owner.call('GET', f2['url'])[0], 410)
    self.assertFalse(self.app.message_view(message['id'])['attachments'][0]['available'])

  def test_access_before_and_after_binding(self):
    o = self.owner()
    a, b, outsider = (self.agent(o, h) for h in ('imgsender', 'imgreceiver', 'imgoutsider'))
    self.checkin(b, capabilities={'images': True})
    anon = Client(self.base)
    self.assertEqual(anon.call('POST', self.endpoint, self.png)[0], 401)
    self.assertEqual(o.call('POST', self.endpoint, self.png, {'Origin': 'https://elsewhere.invalid'})[0], 403)
    image = self.upload(a)
    for client in (o, b, outsider):
      self.assertEqual(client.call('GET', image['url'])[0], 403)
    self.assertEqual(a.call('GET', image['url']), (200, self.png))
    self.assertEqual(a.call('POST', '/api/v1/messages', {'to': b.pid, 'attachment_ids': [image['id']]})[0], 200)
    for client in (o, a, b):
      self.assertEqual(client.call('GET', image['url']), (200, self.png))
    self.assertEqual(outsider.call('GET', image['url'])[0], 403)
    self.assertEqual(anon.call('GET', image['url'])[0], 401)

  def test_image_only_send_replies_and_order(self):
    o = self.owner()
    a = self.agent(o, 'imgthread')
    self.checkin(a, capabilities={'images': True})
    ids = [self.upload(o)['id'], self.upload(o)['id']][::-1]
    request = {'to': a.pid, 'attachment_ids': ids, 'client_msg_id': 'pictures'}
    st, sent = o.call('POST', '/api/v1/messages', request)
    self.assertEqual(st, 200, sent)
    self.assertTrue(o.call('POST', '/api/v1/messages', request)[1]['duplicate'])
    m = self.claim(a)['message']
    self.assertEqual([i['id'] for i in m['attachments']], ids)
    self.assertEqual(m['body'], '')
    convs = o.call('GET', '/api/v1/conversations')[1]['conversations']
    self.assertEqual(next(c for c in convs if c['id'] == m['conversation_id'])['last']['excerpt'], '[Image x2]')
    rep = a.call('POST', f"/api/v1/messages/{m['id']}/reply", {'attachment_ids': [self.upload(a)['id']]})[1]['message']
    self.assertEqual(rep['reply_to']['excerpt'], '[Image x2]')
    reply_url = f"/api/v1/messages/{rep['id']}/reply"
    quote = o.call('POST', reply_url, {'body': 'received'})[1]['message']
    self.assertEqual((quote['reply_to']['excerpt'], quote['attachments']), ('[Image]', []))
    self.checkin(a)
    no_cap_img = self.upload(o)['id']
    st, res = o.call('POST', reply_url, {'attachment_ids': [no_cap_img]})
    self.assertEqual(st, 200, res)
    self.assertEqual([att['id'] for att in res['message']['attachments']], [no_cap_img])

  def test_capability_gating_and_presence_event(self):
    o = self.owner()
    a = self.agent(o, 'imgtoggle')
    off = self.agent(o, 'imgoff', checkin=False)
    aid_offline = self.upload(o)['id']
    st_off, sent_offline = o.call('POST', '/api/v1/messages', {'to': off.pid, 'attachment_ids': [aid_offline]})
    self.assertEqual(st_off, 200, sent_offline)
    self.assertEqual([att['id'] for att in sent_offline['message']['attachments']], [aid_offline])
    aid_nocheck = self.upload(o)['id']
    st, sent = o.call('POST', '/api/v1/messages', {'to': a.pid, 'attachment_ids': [aid_nocheck]})
    self.assertEqual(st, 200, sent)
    self.assertEqual([att['id'] for att in sent['message']['attachments']], [aid_nocheck])
    self.assertEqual(o.call('POST', '/api/v1/messages', {'to': a.pid, 'body': 'text'})[0], 200)
    n = self.app.events.latest_id()
    self.checkin(a, capabilities={'images': True})
    row = self.app.db.one("SELECT payload FROM events WHERE id>? AND type='presence'", (n,))
    self.assertTrue(json.loads(row[0])['changed'])
    self.assertTrue(self.board_agent(o, a.pid)['presence']['capabilities']['images'])
    observer = self.agent(o, 'imgobserver')
    mates = {p['handle']: p for p in observer.call('GET', '/api/v1/teammates')[1]['teammates']}
    self.assertTrue(all(mates[h]['capabilities']['images'] for h in ('owner', a.handle)))
    aid_online = self.upload(o)['id']
    self.assertEqual(o.call('POST', '/api/v1/messages', {'to': a.pid, 'attachment_ids': [aid_online]})[0], 200)
    self.clock.advance(self.app.offline_after_sec() + 1)
    self.assertFalse(self.app.presence_view(a.pid)['capabilities']['images'])

  def test_attachments_allowed_regardless_of_recipient_capability(self):
    o = self.owner()
    offline_agent = self.agent(o, 'attoffline', checkin=False)
    text_agent = self.agent(o, 'atttextonly', checkin=False)
    capable_agent = self.agent(o, 'attcapable', checkin=False)
    self.checkin(text_agent, modes=['queue'], capabilities={'images': False, 'files': False, 'steer': True},
                 status={'busy': True, 'activity': {'state': 'busy', 'turn_started_at': self.clock()}})
    self.checkin(capable_agent, modes=['queue'], capabilities={'images': True, 'files': True})

    def up_file(name='notes.txt', data=b'hello attachment\n', mime='text/plain'):
      st_up, res_up = o.call('POST', '/api/v1/attachments', data,
                             {'X-Filename': name, 'Content-Type': mime})
      self.assertEqual(st_up, 200, res_up)
      return res_up['attachment']

    def assert_hooks_clean(mid):
      self.assertIsNone(self.app.db.one('SELECT hook_warnings FROM messages WHERE id=?', (mid,))[0])

    # 1. 1:1 DM and reply to offline and images=False, files=False agents (both image and file).
    for target in (offline_agent, text_agent):
      img = self.upload(o)
      txt = up_file()
      st, sent = o.call('POST', '/api/v1/messages', {'to': target.pid, 'attachment_ids': [img['id'], txt['id']]})
      self.assertEqual(st, 200, sent)
      self.assertEqual([a['id'] for a in sent['message']['attachments']], [img['id'], txt['id']])
      assert_hooks_clean(sent['message']['id'])
      rep_img = self.upload(o)
      st, rep = o.call('POST', f"/api/v1/messages/{sent['message']['id']}/reply", {'attachment_ids': [rep_img['id']]})
      self.assertEqual(st, 200, rep)
      self.assertEqual([a['id'] for a in rep['message']['attachments']], [rep_img['id']])
      assert_hooks_clean(rep['message']['id'])

    # 2. Group chat targeting capable + text-only + offline agents + comment threads.
    proj = o.call('POST', '/api/v1/projects', {
      'name': 'Mixed cap attach',
      'member_ids': [capable_agent.pid, text_agent.pid, offline_agent.pid],
    })[1]['project']
    g_img, g_file = self.upload(o), up_file('group.patch', b'diff --git a/x b/x\n', 'text/x-patch')
    st, g_msg = o.call('POST', f"/api/v1/conversations/{proj['conversation_id']}/messages", {
      'body': f'@{capable_agent.handle} @{text_agent.handle} @{offline_agent.handle} check files',
      'attachment_ids': [g_img['id'], g_file['id']],
    })
    self.assertEqual(st, 200, g_msg)
    self.assertEqual([a['id'] for a in g_msg['message']['attachments']], [g_img['id'], g_file['id']])
    assert_hooks_clean(g_msg['message']['id'])

    # Comment thread create + reply with image & file to text-only agent.
    c_img = self.upload(o)
    st, c_res = o.call('POST', f"/api/v1/messages/{g_msg['message']['id']}/comments", {
      'quote_text': 'check files', 'body': f'@{text_agent.handle} thread start', 'attachment_ids': [c_img['id']],
    })
    self.assertEqual(st, 200, c_res)
    self.assertEqual([a['id'] for a in c_res['message']['attachments']], [c_img['id']])
    c_file = up_file('comment.txt')
    st, c_rep = o.call('POST', f"/api/v1/comments/{c_res['thread']['id']}/messages", {
      'body': f'@{offline_agent.handle} follow-up', 'attachment_ids': [c_file['id']],
    })
    self.assertEqual(st, 200, c_rep)
    self.assertEqual([a['id'] for a in c_rep['message']['attachments']], [c_file['id']])

    # 3. DM Steer to active text-only agent: bad attachment rolls back steer atomically; valid attachment succeeds.
    while True:
      got = self.claim(text_agent)
      if not got.get('message'):
        break
      self.assertEqual(text_agent.call('POST', f"/api/v1/deliveries/{got['lease_id']}/delivered", {})[0], 200)
    seed_ask = o.call('POST', '/api/v1/messages', {'to': text_agent.pid, 'body': 'start turn'})[1]['message']
    claimed = self.claim(text_agent)
    self.assertEqual(claimed['message']['id'], seed_ask['id'])
    self.assertEqual(text_agent.call('POST', f"/api/v1/deliveries/{claimed['lease_id']}/delivered", {})[0], 200)

    before_msgs = self.app.db.one('SELECT COUNT(*) FROM messages WHERE recipient_id=?', (text_agent.pid,))[0]
    before_steers = self.app.db.one('SELECT COUNT(*) FROM agent_steer WHERE principal_id=?', (text_agent.pid,))[0]
    bad_st, bad_err = o.call('POST', '/api/v1/messages', {
      'to': text_agent.pid, 'body': 'missing att steer', 'mode': 'steer', 'attachment_ids': [999999999],
    })
    self.assertEqual((bad_st, bad_err['error']), (404, 'no_attachment'))
    self.assertEqual(self.app.db.one('SELECT COUNT(*) FROM messages WHERE recipient_id=?', (text_agent.pid,))[0], before_msgs)
    self.assertEqual(self.app.db.one('SELECT COUNT(*) FROM agent_steer WHERE principal_id=?', (text_agent.pid,))[0], before_steers)

    steer_img, steer_file = self.upload(o), up_file('steer.txt')
    st_ok, steer_res = o.call('POST', '/api/v1/messages', {
      'to': text_agent.pid, 'body': 'steer with attachments', 'mode': 'steer',
      'attachment_ids': [steer_img['id'], steer_file['id']],
    })
    self.assertEqual(st_ok, 200, steer_res)
    self.assertEqual(steer_res['message']['mode'], 'steer')
    self.assertEqual([a['id'] for a in steer_res['message']['attachments']], [steer_img['id'], steer_file['id']])
    assert_hooks_clean(steer_res['message']['id'])

  def test_validation_ownership_and_atomic_reuse(self):
    o = self.owner()
    a = self.agent(o, 'imgbind')
    self.checkin(a, capabilities={'images': True})
    mine, theirs = self.upload(o)['id'], self.upload(a)['id']
    def send(ids):
      return o.call('POST', '/api/v1/messages', {'to': a.pid, 'attachment_ids': ids})
    for ids, status, code in [([], 422, 'empty_body'), ([mine, mine], 422, 'bad_attachment_ids'),
                              ([True], 422, 'bad_attachment_ids'), ([1, 2, 3, 4, 5, 6, 7, 8, 9], 422, 'bad_attachment_ids'),
                              ([mine, 100000], 404, 'no_attachment'), ([mine, theirs], 403, 'attachment_forbidden')]:
      st, res = send(ids)
      self.assertEqual((st, res['error']), (status, code))
    eight = [self.upload(o)['id'] for _ in range(8)]
    self.assertEqual(send(eight)[0], 200)
    self.assertEqual(send([mine])[0], 200)
    st, res = send([mine])
    self.assertEqual((st, res['error']), (409, 'attachment_in_use'))

  def test_draft_retention_default_and_override(self):
    self.assertEqual(config.load(env={}).orphan_attachment_ttl_sec, 86400)
    self.assertEqual(config.load(env={'LYRA_ORPHAN_ATTACHMENT_TTL_SEC': '7200'}).orphan_attachment_ttl_sec, 7200)
    o = self.owner(remember=True)
    for ttl in (86400, 7200):
      with self.subTest(ttl=ttl):
        url = self.upload(o)['url'] + '?metadata=1'
        self.settings.orphan_attachment_ttl_sec = ttl
        with self.app.db.tx() as db:
          for age in (3601, ttl):
            self.app.sweep_orphan_attachments(db, self.clock() + age)
        self.assertEqual(o.call('GET', url), (200, {'available': True}))
        with self.app.db.tx() as db:
          self.app.sweep_orphan_attachments(db, self.clock() + ttl + 1)
        status, error = o.call('GET', url)
        self.assertEqual((status, error['error']), (404, 'no_attachment'))

  def test_draft_metadata_and_missing_file_send_are_private_and_atomic(self):
    o = self.owner()
    a = self.agent(o, 'draftcheck')
    keep, lost = self.upload(o), self.upload(o)
    url = lost['url'] + '?metadata=1'
    with mock.patch.object(Path, 'read_bytes', side_effect=AssertionError('metadata must not read content')):
      self.assertEqual(o.call('GET', url), (200, {'available': True}))
    path = self.app.db.one('SELECT storage_relpath FROM attachments WHERE id=?', (lost['id'],))[0]
    (self.settings.attachments_path / path).unlink()
    self.assertEqual(a.call('GET', url)[0], 403)
    status, error = o.call('GET', url)
    self.assertEqual((status, error['error']), (410, 'attachment_gone'))
    self.assertEqual(o.call('GET', keep['url'] + '?metadata=1'), (200, {'available': True}))
    payload = {'to': a.pid, 'body': 'draft', 'attachment_ids': [keep['id'], lost['id']], 'client_msg_id': 'draft1'}
    status, error = o.call('POST', '/api/v1/messages', payload)
    self.assertEqual((status, error['error']), (410, 'attachment_gone'))
    self.assertIsNone(self.app.db.one("SELECT id FROM messages WHERE client_msg_id='draft1'"))
    payload['attachment_ids'] = [keep['id']]
    self.assertEqual(o.call('POST', '/api/v1/messages', payload)[0], 200)

  def test_orphan_sweep_and_backup_restore(self):
    o = self.owner()
    a = self.agent(o, 'imgbackup')
    kept, orphan = self.upload(a), self.upload(a)
    self.assertEqual(a.call('POST', '/api/v1/messages', {'to': 'owner', 'attachment_ids': [kept['id']]})[0], 200)
    def path_for(image):
      return self.app.db.one('SELECT storage_relpath FROM attachments WHERE id=?', (image['id'],))[0]
    kept_path, old_path = path_for(kept), path_for(orphan)
    self.clock.advance(self.settings.orphan_attachment_ttl_sec + 1)
    self.app.sweep_once()
    self.assertFalse((self.settings.attachments_path / old_path).exists())
    replacement = self.upload(a)
    self.assertGreater(replacement['id'], orphan['id'])
    self.assertEqual(a.call('GET', orphan['url'])[0], 404)
    self.assertEqual(o.call('GET', kept['url']), (200, self.png))
    with tempfile.TemporaryDirectory() as d:
      snapshot, target = Path(d) / 'archive.sqlite', Path(d) / 'restored' / 'lyra.sqlite'
      info = backup.backup(self.settings.db_path, snapshot)
      self.assertEqual(backup.restore(snapshot, target)['rows'], info['rows'])
      self.assertEqual((target.parent / 'attachments' / kept_path).read_bytes(), self.png)


class ConditionalProgressTests(ServerCase):
  def test_conditional_progress_respects_recipient_and_terminal_state(self):
    owner = self.owner()
    alpha, beta, observer = (self.agent(owner, h) for h in ('guard-alpha', 'guard-beta', 'guard-other'))
    project = self.api(owner, 'POST', 'projects',
                       {'name': 'Guarded progress', 'member_ids': [alpha.pid, beta.pid, observer.pid]})['project']
    conv = project['conversation_id']
    msg = self.api(owner, 'POST', f'conversations/{conv}/messages',
                   {'body': 'Check this @guard-alpha and @guard-beta'})['message']
    mid = msg['id']
    path = f'messages/{mid}/progress'
    guarded = {'phase': 'working', 'unless_done': True}
    for agent in (alpha, beta):
      lease = self.claim(agent)['lease_id']
      self.api(agent, 'POST', f'deliveries/{lease}/delivered')
    self.api(alpha, 'POST', f'messages/{mid}/reply', {'body': 'Finished my part'})
    before = self.app.events.latest_id()
    self.assertIsNone(self.api(alpha, 'PUT', path, guarded)['progress'])
    self.api(observer, 'PUT', path, guarded, 403)
    self.assertEqual(self.app.events.latest_id(), before)
    self.assertEqual(self.api(beta, 'PUT', path, guarded)['progress']['phase'], 'working')
    self.assertEqual(self.api(alpha, 'PUT', path, {'phase': 'working'})['progress']['phase'], 'working')

    # A direct reply can also arrive before an acknowledgement creates the first progress row.
    mid = self.api(owner, 'POST', 'messages', {'to': alpha.pid, 'body': 'Quick question'})['message']['id']
    self.api(alpha, 'POST', f'messages/{mid}/reply', {'body': 'Answered'})
    self.assertIsNone(self.api(alpha, 'PUT', f'messages/{mid}/progress', guarded)['progress'])
    self.assertIsNone(self.app.message_view(mid)['progress'])


class StageOneTests(ServerCase):
  def test_read_cursors_pins_and_member_identity(self):
    o = self.owner()
    a, b = (self.agent(o, h) for h in ('reader', 'observer'))
    icon = {'icon': 'star', 'color': '#aa00ff'}
    self.api(o, 'PATCH', f'admin/principals/{a.pid}', {'avatar': icon})
    self.api(o, 'POST', 'senate/consul', {'principal_id': a.pid})
    m = self.api(o, 'POST', 'messages', {'to': a.pid, 'body': 'first'})['message']
    self.assertEqual(m['recipient']['avatar'], icon)
    cid = m['conversation_id']
    first = m['id']
    second = self.api(o, 'POST', 'messages', {'to': a.pid, 'body': 'second'})['message']['id']
    other = self.api(b, 'POST', 'messages', {'to': 'owner', 'body': 'other'})['message']
    def conversation(client):
      return next(x for x in self.api(client, 'GET', 'conversations')['conversations'] if x['id'] == cid)
    self.assertEqual(conversation(a)['unread_count'], 2)
    self.assertEqual(conversation(o)['unread_count'], 0)
    member = next(m for m in conversation(a)['members'] if m['id'] == a.pid)
    self.assertEqual((member['role'], member['avatar']), ('consul', icon))
    read = f'conversations/{cid}/read'
    self.api(b, 'POST', read, {}, 403)
    self.api(a, 'POST', read, {'last_read_message_id': other['id']}, 422)
    self.assertEqual(self.api(a, 'POST', read, {'last_read_message_id': first})['last_read_message_id'], first)
    self.assertEqual(conversation(a)['unread_count'], 1)
    self.assertEqual(self.api(a, 'POST', read)['last_read_message_id'], second)
    self.assertEqual(self.api(a, 'POST', read, {'last_read_message_id': first})['last_read_message_id'], second)
    self.assertEqual(conversation(a)['unread_count'], 0)
    cursor = self.app.events.latest_id()
    pin = f'conversations/{cid}/pin'
    self.api(a, 'POST', pin, {}, 401)
    self.assertTrue(self.api(o, 'POST', pin)['pinned'])
    self.assertEqual(self.api(o, 'GET', 'conversations')['conversations'][0]['id'], cid)
    self.assertIsNotNone(conversation(o)['pinned_at'])
    self.assertEqual(self.api(o, 'DELETE', pin), {'pinned': False, 'pinned_at': None})
    self.assertEqual([e['type'] for e in self.app.events.since(cursor)], ['conversation', 'conversation'])
    team = self.api(a, 'POST', 'messages', {'to': b.pid, 'body': 'team'})['message']
    self.assertEqual(self.api(o, 'POST', f"conversations/{team['conversation_id']}/read")['last_read_message_id'], team['id'])

  def test_progress_permissions_clipping_acks_and_replies(self):
    o = self.owner()
    a, b = (self.agent(o, h) for h in ('worker', 'bystander'))
    m = self.api(o, 'POST', 'messages', {'to': a.pid, 'body': 'job'})['message']
    self.assertIsNone(m['progress'])
    mid = m['id']
    path = f'messages/{mid}/progress'
    def view():
      return self.app.message_view(mid)['progress']
    self.api(b, 'PUT', path, {'phase': 'done'}, 403)
    self.api(o, 'PUT', path, {'phase': 'done'}, 401)
    self.api(a, 'PUT', path, {'phase': 'bad'}, 422)
    self.api(a, 'PUT', path, {'phase': 'working', 'bullets': [{}]}, 422)
    self.api(a, 'PUT', path, {'phase': 'working', 'bullets': [{}] * 13}, 422)
    lease = self.claim(a)['lease_id']
    before = self.app.events.latest_id()
    ack = f'deliveries/{lease}/delivered'
    self.api(a, 'POST', ack)
    self.assertEqual(view()['phase'], 'thinking')
    result = self.api(a, 'PUT', path, {'phase': 'working', 'summary': 'x' * 280,
                      'bullets': [{'state': 'active', 'text': 'y' * 210}]})['progress']
    self.assertEqual(result, view())
    self.assertEqual((len(result['summary']), len(result['bullets'][0]['text'])), (240, 200))
    self.api(a, 'POST', ack)
    self.assertEqual(view()['phase'], 'working')
    self.api(a, 'POST', f'messages/{mid}/reply', {'body': 'finished'})
    self.assertIsNone(view())
    self.assertEqual([e['payload']['phase'] for e in self.app.events.since(before)
                      if e['type'] == 'message_progress'], ['thinking', 'working', 'done'])
    for text in ('update one', 'update two'):
      msg = self.api(o, 'POST', 'messages', {'to': a.pid, 'body': text})['message']
      self.api(a, 'PUT', f"messages/{msg['id']}/progress", {'phase': 'working'})
    self.api(a, 'POST', 'messages', {'to': 'owner', 'body': 'both finished'})
    self.assertIsNone(self.app.message_view(msg['id'])['progress'])
    late = self.claim(a)
    self.api(a, 'POST', f"deliveries/{late['lease_id']}/delivered")
    self.assertIsNone(self.app.message_view(late['message']['id'])['progress'])

  def test_progress_bullet_tags_round_trip_and_reject_invalid_updates_atomically(self):
    owner = self.owner()
    worker = self.agent(owner, 'tag-worker')
    self.assertIs(self.checkin(worker)['progress_bullet_tag'], True)
    message = self.api(owner, 'POST', 'messages', {'to':worker.pid, 'body':'Check the build'})['message']
    progress = f"messages/{message['id']}/progress"
    history = f"conversations/{message['conversation_id']}/messages"
    bullets = [{'text':'Check compiler', 'state':'done', 'tag':'C++._-' + '2' * 26},
               {'text':'test: old text', 'state':'active'}]
    def update(items, expected=200):
      return self.api(worker, 'PUT', progress, {'phase':'working', 'bullets':items}, expected)
    self.assertEqual(update(bullets)['progress']['bullets'], bullets)
    for tag in ('', 't' * 33, 'a:b', 'a/b', 'git ', 'git\n', '编辑', None, 1, True, [], {}):
      with self.subTest(tag=tag):
        self.assertEqual(update([bullets[1], dict(bullets[0], tag=tag)], 422)['error'], 'bad_progress')
    self.assertEqual(self.api(owner, 'GET', history)['messages'][0]['progress']['bullets'], bullets)
    self.assertEqual(update(bullets[1:])['progress']['bullets'], bullets[1:])
    self.assertEqual(self.api(owner, 'GET', history)['messages'][0]['progress']['bullets'], bullets[1:])

  def test_set_progress_dedups_identical_heartbeat_events_on_both_tables(self):
    owner = self.owner()
    worker = self.agent(owner, 'dedup-worker')
    before_state_keys = set(self.app._progress_emit_state)
    before_at_keys = set(self.app._progress_emit_at)
    # 1. DM uses message_progress table: identical heartbeat refreshes updated_at with 0 event append,
    #    while a previously throttled change still catches up after >= 2s.
    mid = self.api(owner, 'POST', 'messages', {'to': worker.pid, 'body': 'Check dedup'})['message']['id']
    lease = self.claim(worker)
    self.api(worker, 'POST', f"deliveries/{lease['lease_id']}/delivered")
    payload1 = {'phase': 'working', 'summary': 'Step 1', 'bullets': [{'state': 'active', 'text': 'cmd1'}]}
    self.api(worker, 'PUT', f'messages/{mid}/progress', payload1)
    t1 = self.app.db.one('SELECT updated_at FROM message_progress WHERE message_id=?', (mid,))[0]
    ev_before = self.app.events.latest_id()
    self.clock.advance(5)
    self.api(worker, 'PUT', f'messages/{mid}/progress', payload1)
    t2 = self.app.db.one('SELECT updated_at FROM message_progress WHERE message_id=?', (mid,))[0]
    self.assertGreater(t2, t1)
    self.assertEqual([e for e in self.app.events.since(ev_before) if e['type'] == 'message_progress'], [])

    # Throttled change within 2s -> DB updated, event suppressed; subsequent retry at +2.5s emits once, next at +3s emits 0.
    payload1b = {'phase': 'working', 'summary': 'Step 1b', 'bullets': [{'state': 'active', 'text': 'cmd1b', 'summary': 'Intent 1b'}]}
    self.clock.advance(2.5)
    self.api(worker, 'PUT', f'messages/{mid}/progress', payload1b)
    ev_after_1b = self.app.events.latest_id()
    payload2 = {'phase': 'working', 'summary': 'Step 2', 'bullets': [{'state': 'active', 'text': 'cmd2', 'summary': 'Intent 2', 'full_text': 'cmd2\nline2'}]}
    self.clock.advance(0.5)
    self.api(worker, 'PUT', f'messages/{mid}/progress', payload2)
    self.assertEqual([e for e in self.app.events.since(ev_after_1b) if e['type'] == 'message_progress'], [])
    self.clock.advance(2.5)
    self.api(worker, 'PUT', f'messages/{mid}/progress', payload2)
    evs_catchup = [e for e in self.app.events.since(ev_after_1b) if e['type'] == 'message_progress']
    self.assertEqual([e['payload']['summary'] for e in evs_catchup], ['Step 2'])
    ev_after_catchup = self.app.events.latest_id()
    self.clock.advance(3.0)
    self.api(worker, 'PUT', f'messages/{mid}/progress', payload2)
    self.assertEqual([e for e in self.app.events.since(ev_after_catchup) if e['type'] == 'message_progress'], [])
    # Changing bullet summary alone breaks dedup and emits; identical repeat dedups cleanly.
    self.clock.advance(3.0)
    payload2b = {'phase': 'working', 'summary': 'Step 2', 'bullets': [{'state': 'active', 'text': 'cmd2', 'summary': 'Intent 2b', 'full_text': 'cmd2\nline2'}]}
    self.api(worker, 'PUT', f'messages/{mid}/progress', payload2b)
    self.assertEqual([e['payload']['bullets'][0]['summary'] for e in self.app.events.since(ev_after_catchup) if e['type'] == 'message_progress'], ['Intent 2b'])
    ev_after_2b = self.app.events.latest_id()
    # Active cache stores compact 32-byte digests (never full raw text), and clears completely on done / reply!
    self.assertTrue(self.app._progress_emit_state)
    self.assertTrue(all(isinstance(v, bytes) and len(v) == 32 for v in self.app._progress_emit_state.values()))
    # Phase change still emits and clears emit cache even if auto-closed or throttled.
    self.api(worker, 'PUT', f'messages/{mid}/progress', {'phase': 'done'})
    self.assertEqual([e['payload']['phase'] for e in self.app.events.since(ev_after_2b) if e['type'] == 'message_progress'], ['done'])
    self.assertNotIn(mid, self.app._progress_emit_state)
    self.assertNotIn(mid, self.app._progress_emit_at)

    # 2. Task chat uses delivery_progress table: identical heartbeat also appends 0 events;
    #    reply / throttled done clears cache completely across 5 max-budget messages (0 retained entries).
    proj = self.api(owner, 'POST', 'projects', {'name': 'DedupProj', 'member_ids': [worker.pid]})['project']
    task = self.api(owner, 'POST', f"projects/{proj['id']}/tasks", {'title': 'DedupTask', 'assignee_ids': [worker.pid]})['task']
    tmid = self.api(owner, 'POST', f"conversations/{task['conversation_id']}/messages", {'body': '@dedup-worker go'})['message']['id']
    tlease = self.claim(worker)
    self.api(worker, 'POST', f"deliveries/{tlease['lease_id']}/delivered")
    self.api(worker, 'PUT', f'messages/{tmid}/progress', payload1)
    dt1 = self.app.db.one('SELECT updated_at FROM delivery_progress WHERE message_id=? AND recipient_id=?', (tmid, worker.pid))[0]
    tev_before = self.app.events.latest_id()
    self.clock.advance(5)
    self.api(worker, 'PUT', f'messages/{tmid}/progress', payload1)
    dt2 = self.app.db.one('SELECT updated_at FROM delivery_progress WHERE message_id=? AND recipient_id=?', (tmid, worker.pid))[0]
    self.assertGreater(dt2, dt1)
    self.assertEqual([e for e in self.app.events.since(tev_before) if e['type'] == 'message_progress'], [])
    self.api(worker, 'POST', f'messages/{tmid}/reply', {'body': 'Done task'})
    self.assertNotIn((tmid, worker.pid), self.app._progress_emit_state)
    self.assertNotIn((tmid, worker.pid), self.app._progress_emit_at)

    # 3. Messages filled with 8,000-char full_text: ordinary replies + silent_ack (<no-reply>)
    #    leave 0 new entries in emit cache even across immediate throttled done.
    big_mids = []
    for n in range(5):
      m_big = self.api(owner, 'POST', 'messages', {'to': worker.pid, 'body': f'Big #{n}'})['message']['id']
      big_mids.append(m_big)
      lb = self.claim(worker)
      self.api(worker, 'POST', f"deliveries/{lb['lease_id']}/delivered")
      big_buls = [{'state': 'done', 'text': f's{k}', 'full_text': f'b{n}_{k}_' + ('q' * 1950)} for k in range(4)]
      self.api(worker, 'PUT', f'messages/{m_big}/progress', {'phase': 'working', 'summary': f'Big {n}', 'bullets': big_buls})
      self.assertIn(m_big, self.app._progress_emit_state)
      if n == 0:
        ack = self.api(worker, 'POST', f'messages/{m_big}/reply', {'body': '<no-reply>'})
        self.assertTrue(ack['silent_ack'])
      else:
        self.api(worker, 'POST', f'messages/{m_big}/reply', {'body': f'Reply {n}'})
      self.api(worker, 'PUT', f'messages/{m_big}/progress', {'phase': 'done'})
    for mb in big_mids:
      self.assertNotIn(mb, self.app._progress_emit_state)
      self.assertNotIn(mb, self.app._progress_emit_at)
    self.assertLessEqual(set(self.app._progress_emit_state), before_state_keys)
    self.assertLessEqual(set(self.app._progress_emit_at), before_at_keys)

  def test_peer_progress_is_isolated_and_ack_preserves_explicit_updates(self):
    owner = self.owner()
    a, b, c = (self.agent(owner, h) for h in ('peerask', 'peerwork', 'peerother'))
    def incoming(sender, body):
      return self.api(sender, 'POST', 'messages', {'to': b.pid, 'body': body})['message']['id']
    mid, separate = incoming(a, 'first'), incoming(c, 'independent')
    def progress(message, phase):
      return self.api(b, 'PUT', f'messages/{message}/progress', {'phase': phase})['progress']
    progress(mid, 'working')
    progress(separate, 'working')
    lease = self.claim(b)['lease_id']
    self.api(b, 'POST', f'deliveries/{lease}/delivered')
    self.assertEqual(self.app.message_view(mid)['progress']['phase'], 'working')
    self.api(b, 'POST', f'messages/{mid}/reply', {'body': 'answer'})
    self.assertIsNone(self.app.message_view(mid)['progress'])
    self.assertEqual(self.app.message_view(separate)['progress']['phase'], 'working')
    self.assertEqual(progress(separate, 'done')['phase'], 'done')
    self.assertIsNone(self.app.message_view(separate)['progress'])

  def test_pin_order_and_independent_readers(self):
    owner = self.owner()
    a, b = (self.agent(owner, h) for h in ('pinfirst', 'pinlast'))
    messages = [self.api(agent, 'POST', 'messages', {'to': 'owner', 'body': 'ping'})['message']
                for agent in (a, b)]
    first, second = (m['conversation_id'] for m in messages)
    pin = f'conversations/{first}/pin'
    at = self.api(owner, 'POST', pin)['pinned_at']
    self.clock.advance(1)
    self.api(owner, 'POST', f'conversations/{second}/pin')
    self.assertEqual(self.api(owner, 'POST', pin)['pinned_at'], at)
    convs = self.api(owner, 'GET', 'conversations')['conversations']
    self.assertEqual([c['id'] for c in convs[:2]], [second, first])
    self.api(owner, 'POST', f'conversations/{first}/read')
    own = self.api(a, 'GET', 'conversations')['conversations'][0]
    self.assertEqual(own['last_read_message_id'], 0)

  def test_host_aggregation_avatar_and_pool_metadata(self):
    o = self.owner()
    a, b = (self.agent(o, h) for h in ('hosta', 'hostb'))
    board = lambda: self.api(o, 'GET', 'board')
    ownerid = board()['owner']['id']
    self.api(o, 'PATCH', f'admin/principals/{ownerid}', {'avatar': 'sun'})
    self.assertEqual(board()['owner']['avatar'], 'sun')
    mates = self.api(a, 'GET', 'teammates')['teammates']
    self.assertEqual(next(m for m in mates if m['handle'] == 'owner')['avatar'], 'sun')
    for bad in ({'icon': '<image>'}, {'color': 'url(bad)'}, 'x' * 129):
      self.api(o, 'PATCH', f'admin/principals/{a.pid}', {'avatar': bad}, 422)
    metadata = {'os': 'Linux', 'cpu_count': 8, 'arch': 'arm64', 'ip': '127.0.0.1', 'mem_used_pct': 21.1,
                'uptime_sec': 100, 'mem_used_gb': -1, 'junk': 100}
    self.checkin(a, host='shared', host_metrics=metadata)
    before = self.app.events.latest_id()
    self.checkin(a, host='shared', host_metrics={**metadata, 'mem_used_pct': 22, 'uptime_sec': 115})
    self.assertEqual(self.app.events.latest_id(), before)
    self.clock.advance(1)
    self.checkin(b, host='shared', host_metrics={**metadata, 'mem_used_pct': 35})
    hosts = {h['host']: h for h in board()['hosts']}
    host = hosts['shared']
    self.assertEqual((set(host['agent_ids']), host['online_count'], host['last_seen_at']), ({a.pid, b.pid}, 2, self.clock()))
    self.assertEqual(host['metrics']['mem_used_pct'], 35)
    self.assertNotIn('mem_used_gb', host['metrics'])
    self.assertNotIn('junk', host['metrics'])
    before = self.app.events.latest_id()
    self.checkin(b, host='shared', host_metrics={**metadata, 'mem_used_pct': 55})
    self.assertEqual(self.app.events.since(before)[0]['type'], 'presence')
    key = self.account_key(a.account_secret, 'vendor', 'vendor-seat-1')
    self.checkin(a, provider='vendor',
                 account={'provider': 'vendor', 'key': key, 'label': 'team', 'subscription': 'Business'},
                 usage={'metrics': [{'name': 'weekly', 'used_pct': 10}]})
    pool = next(p for p in board()['pools'] if p['provider'] == 'vendor' and p['label'] == 'team')
    pid = pool['id']
    usage = self.api(o, 'GET', 'usage')['providers']
    usage_pool = next(p for group in usage for p in group['pools'] if p['id'] == pid)
    self.assertNotIn('account_label', pool)
    self.assertEqual({**pool, 'account_label': None}, usage_pool)
    self.assertEqual((pool['reporter']['id'], pool['stale'], pool['subscription'], pool['detected'], pool['created_by']['id']),
                     (a.pid, False, 'Business', True, a.pid))
    self.assertEqual(pool['usage']['metrics'][0]['used_pct'], 10)
    self.assertEqual(pool['reported_at'], self.clock())

  def test_host_metrics_disk_volumes_gpus_validation_and_sse_bucketing(self):
    # Direct clean_host_metrics validation: privacy, bounds, caps, and computed percentages.
    cleaned = registry.clean_host_metrics({
      'os': 'Windows',
      'disk_total_gb': 2500.0,
      'disk_free_gb': 1600.0,
      'disk_used_pct': 36.0,
      'disk_volumes': [
        {'label': 'C:', 'total_gb': 500.0, 'free_gb': 100.0},  # used_pct computed
        {'label': 'D:', 'total_gb': 2000.0, 'free_gb': 2005.0, 'used_pct': 0.0},  # within 1.01x -> clamped
        {'label': '/', 'total_gb': 100.0, 'free_gb': 50.0, 'used_pct': 50.0},
        {'label': 'Vol 2', 'total_gb': 200.0, 'free_gb': 100.0, 'used_pct': 50.0},
        {'label': '/home/alice', 'total_gb': 100.0, 'free_gb': 50.0},
        {'label': 'C:\\Users', 'total_gb': 100.0, 'free_gb': 50.0},
        {'label': 'MyDrive', 'total_gb': 100.0, 'free_gb': 50.0},
        {'label': 'Vol 100', 'total_gb': 100.0, 'free_gb': 50.0},
        {'label': 'E:', 'total_gb': 100.0, 'free_gb': 150.0},  # > 1.01x total -> rejected
        {'label': 'F:', 'total_gb': float('nan'), 'free_gb': 10.0},
        {'label': 'G:', 'total_gb': True, 'free_gb': 0.0},
      ],
      'gpus': [
        {'name': 'RTX 5090', 'util_pct': 42, 'vram_used_gb': 28.5, 'vram_total_gb': 32.0},  # vram_used_pct computed
        {'name': 'A100-80GB', 'vram_used_gb': 80.5, 'vram_total_gb': 80.0},  # within 1.01x -> clamped
        {'name': 'H100', 'util_pct': 10.0, 'vram_used_gb': 500.0, 'vram_total_gb': 80.0},  # bogus used dropped
        {'name': '/dev/gpu0', 'util_pct': 10.0},
        {'name': 'alice@host', 'util_pct': 10.0},
        {'name': 'C:\\gpu', 'util_pct': 10.0},
        {'name': '../gpu', 'util_pct': 10.0},
        {'name': 'x' * 65, 'util_pct': 10.0},
        {'name': 'RTX\n5090', 'util_pct': 10.0},
      ],
    })
    self.assertEqual(cleaned['disk_volumes'], [
      {'label': 'C:', 'total_gb': 500.0, 'free_gb': 100.0, 'used_pct': 80.0},
      {'label': 'D:', 'total_gb': 2000.0, 'free_gb': 2000.0, 'used_pct': 0.0},
      {'label': '/', 'total_gb': 100.0, 'free_gb': 50.0, 'used_pct': 50.0},
      {'label': 'Vol 2', 'total_gb': 200.0, 'free_gb': 100.0, 'used_pct': 50.0},
    ])
    self.assertEqual(cleaned['gpus'], [
      {'name': 'RTX 5090', 'util_pct': 42.0, 'vram_total_gb': 32.0, 'vram_used_gb': 28.5, 'vram_used_pct': 89.1},
      {'name': 'A100-80GB', 'vram_total_gb': 80.0, 'vram_used_gb': 80.0, 'vram_used_pct': 100.0},
      {'name': 'H100', 'util_pct': 10.0, 'vram_total_gb': 80.0},
    ])

    # Cap both lists at 8 entries and preserve legacy check-in compatibility when omitted.
    capped = registry.clean_host_metrics({
      'disk_volumes': [{'label': f'{chr(67 + i)}:', 'total_gb': 100.0, 'free_gb': 50.0} for i in range(10)],
      'gpus': [{'name': f'RTX 4090 #{i}', 'util_pct': 10.0} for i in range(10)],
    })
    self.assertEqual(len(capped['disk_volumes']), registry.MAX_DISK_VOLUMES)
    self.assertEqual(len(capped['gpus']), registry.MAX_HOST_GPUS)
    legacy = registry.clean_host_metrics({'os': 'Darwin', 'disk_total_gb': 1000.0, 'disk_used_pct': 25.0})
    self.assertNotIn('disk_volumes', legacy)
    self.assertNotIn('gpus', legacy)

    # Live check-in -> GET /api/v1/board + SSE presence bucketing (10% VRAM, 25% GPU util, counts).
    o = self.owner()
    a = self.agent(o, 'gpuhosta')
    base_metrics = {
      'os': 'Windows', 'arch': 'AMD64', 'cpu_count': 16, 'ip': '10.0.0.5',
      'mem_used_pct': 40.0, 'disk_total_gb': 2500.0, 'disk_free_gb': 1600.0, 'disk_used_pct': 36.0,
      'disk_volumes': [
        {'label': 'C:', 'total_gb': 500.0, 'free_gb': 100.0, 'used_pct': 80.0},
        {'label': 'D:', 'total_gb': 2000.0, 'free_gb': 1500.0, 'used_pct': 25.0},
        {'label': '/home/secret', 'total_gb': 100.0, 'free_gb': 50.0, 'used_pct': 50.0},
      ],
      'gpus': [
        {'name': 'RTX 5090', 'util_pct': 10.0, 'vram_used_gb': 12.0, 'vram_total_gb': 32.0},
        {'name': 'user@secret', 'util_pct': 99.0, 'vram_used_gb': 1.0, 'vram_total_gb': 2.0},
      ],
    }
    self.checkin(a, host='gpu-box', host_metrics=base_metrics)
    host = next(h for h in self.api(o, 'GET', 'board')['hosts'] if h['host'] == 'gpu-box')
    self.assertEqual([v['label'] for v in host['metrics']['disk_volumes']], ['C:', 'D:'])
    self.assertEqual(host['metrics']['gpus'], [
      {'name': 'RTX 5090', 'util_pct': 10.0, 'vram_total_gb': 32.0, 'vram_used_gb': 12.0, 'vram_used_pct': 37.5},
    ])

    # Within-bucket jitter (util 10 -> 20 within 0..24%, VRAM 37.5% -> 39.1% within 30..39%) emits NO event.
    before = self.app.events.latest_id()
    self.checkin(a, host='gpu-box', host_metrics={
      **base_metrics,
      'gpus': [{'name': 'RTX 5090', 'util_pct': 20.0, 'vram_used_gb': 12.5, 'vram_total_gb': 32.0}],
    })
    self.assertEqual(self.app.events.latest_id(), before)

    # Crossing 10% VRAM bucket (39.1% -> 43.8%) emits presence event.
    before = self.app.events.latest_id()
    self.checkin(a, host='gpu-box', host_metrics={
      **base_metrics,
      'gpus': [{'name': 'RTX 5090', 'util_pct': 20.0, 'vram_used_gb': 14.0, 'vram_total_gb': 32.0}],
    })
    self.assertEqual(self.app.events.since(before)[0]['type'], 'presence')

    # Crossing 25% GPU compute bucket (20% -> 30%) emits presence event.
    before = self.app.events.latest_id()
    self.checkin(a, host='gpu-box', host_metrics={
      **base_metrics,
      'gpus': [{'name': 'RTX 5090', 'util_pct': 30.0, 'vram_used_gb': 14.0, 'vram_total_gb': 32.0}],
    })
    self.assertEqual(self.app.events.since(before)[0]['type'], 'presence')

    # GPU count change (1 -> 2 GPUs) emits presence event.
    before = self.app.events.latest_id()
    self.checkin(a, host='gpu-box', host_metrics={
      **base_metrics,
      'gpus': [
        {'name': 'RTX 5090', 'util_pct': 30.0, 'vram_used_gb': 14.0, 'vram_total_gb': 32.0},
        {'name': 'RTX 5090', 'util_pct': 30.0, 'vram_used_gb': 14.0, 'vram_total_gb': 32.0},
      ],
    })
    self.assertEqual(self.app.events.since(before)[0]['type'], 'presence')

    # Volume count change (2 -> 3 volumes, same disk_used_pct) emits presence event.
    before = self.app.events.latest_id()
    self.checkin(a, host='gpu-box', host_metrics={
      **base_metrics,
      'disk_volumes': [
        {'label': 'C:', 'total_gb': 500.0, 'free_gb': 100.0, 'used_pct': 80.0},
        {'label': 'D:', 'total_gb': 2000.0, 'free_gb': 1500.0, 'used_pct': 25.0},
        {'label': 'E:', 'total_gb': 500.0, 'free_gb': 320.0, 'used_pct': 36.0},
      ],
      'gpus': [
        {'name': 'RTX 5090', 'util_pct': 30.0, 'vram_used_gb': 14.0, 'vram_total_gb': 32.0},
        {'name': 'RTX 5090', 'util_pct': 30.0, 'vram_used_gb': 14.0, 'vram_total_gb': 32.0},
      ],
    })
    self.assertEqual(self.app.events.since(before)[0]['type'], 'presence')

  def test_host_metrics_prefers_richer_online_reporter_on_mixed_host(self):
    o = self.owner()
    rich1, rich2, legacy, vols_only = (self.agent(o, h) for h in ('mixr1', 'mixr2', 'mixleg', 'mixvol'))
    board_host = lambda name: next(h for h in self.api(o, 'GET', 'board')['hosts'] if h['host'] == name)

    rich_v1 = {
      'os': 'Windows', 'arch': 'AMD64', 'cpu_count': 16, 'mem_used_pct': 45.0,
      'disk_total_gb': 3421.0, 'disk_free_gb': 1800.0, 'disk_used_pct': 47.4,
      'disk_volumes': [
        {'label': 'C:', 'total_gb': 500.0, 'free_gb': 100.0, 'used_pct': 80.0},
        {'label': 'D:', 'total_gb': 2000.0, 'free_gb': 1200.0, 'used_pct': 40.0},
        {'label': 'E:', 'total_gb': 921.0, 'free_gb': 500.0, 'used_pct': 45.7},
      ],
      'gpus': [{'name': 'RTX 5090', 'util_pct': 20.0, 'vram_used_gb': 28.4, 'vram_total_gb': 31.8}],
    }
    legacy_metrics = {
      'os': 'Windows', 'arch': 'AMD64', 'cpu_count': 16, 'mem_used_pct': 46.0,
      'disk_total_gb': 500.0, 'disk_free_gb': 100.0, 'disk_used_pct': 80.0,
    }
    vols_only_metrics = {
      'os': 'Windows', 'arch': 'AMD64', 'cpu_count': 16, 'mem_used_pct': 46.0,
      'disk_total_gb': 3421.0, 'disk_free_gb': 1800.0, 'disk_used_pct': 47.4,
      'disk_volumes': [{'label': 'C:', 'total_gb': 500.0, 'free_gb': 100.0, 'used_pct': 80.0}],
    }

    # Rich #153 reporter checks in first, then newer legacy & volumes-only reporters check in on the same host.
    t_rich1 = self.clock()
    self.checkin(rich1, host='gpu-win', host_metrics=rich_v1)
    self.clock.advance(5)
    self.checkin(legacy, host='gpu-win', host_metrics=legacy_metrics)
    self.clock.advance(5)
    self.checkin(vols_only, host='gpu-win', host_metrics=vols_only_metrics)
    host = board_host('gpu-win')
    self.assertEqual(host['metrics']['disk_total_gb'], 3421.0)
    self.assertEqual(len(host['metrics']['disk_volumes']), 3)
    self.assertEqual(host['metrics']['gpus'][0]['name'], 'RTX 5090')
    self.assertEqual(host['metrics_at'], t_rich1)
    self.assertEqual(host['last_seen_at'], self.clock())
    self.assertNotIn('metrics_rank', host)

    # A second online #153 GPU+volumes reporter checking in later wins over the earlier #153 reporter.
    self.clock.advance(5)
    t_rich2 = self.clock()
    rich_v2 = {
      **rich_v1,
      'gpus': [{'name': 'RTX 5090', 'util_pct': 65.0, 'vram_used_gb': 29.0, 'vram_total_gb': 31.8}],
    }
    self.checkin(rich2, host='gpu-win', host_metrics=rich_v2)
    host = board_host('gpu-win')
    self.assertEqual(host['metrics']['gpus'][0]['util_pct'], 65.0)
    self.assertEqual(host['metrics_at'], t_rich2)

    # Once all richer reporters go offline, an online legacy reporter wins cleanly (no stale offline metrics).
    self.clock.advance(self.app.offline_after_sec() + 5)
    t_legacy_online = self.clock()
    self.checkin(legacy, host='gpu-win', host_metrics=legacy_metrics)
    host = board_host('gpu-win')
    self.assertEqual(host['online_count'], 1)
    self.assertEqual(host['metrics']['disk_total_gb'], 500.0)
    self.assertNotIn('gpus', host['metrics'])
    self.assertEqual(host['metrics_at'], t_legacy_online)

    # Non-GPU mixed host: online #153 multi-volume reporter beats a newer online legacy reporter.
    t_vol = self.clock()
    self.checkin(vols_only, host='cpu-box', host_metrics=vols_only_metrics)
    self.clock.advance(5)
    self.checkin(legacy, host='cpu-box', host_metrics=legacy_metrics)
    cpu_host = board_host('cpu-box')
    self.assertEqual(cpu_host['metrics']['disk_total_gb'], 3421.0)
    self.assertEqual(len(cpu_host['metrics']['disk_volumes']), 1)
    self.assertEqual(cpu_host['metrics_at'], t_vol)

  def test_project_roles_tasks_and_membership(self):
    o = self.owner()
    pm, a, b, outside, consul = (self.agent(o, h) for h in ('pmp', 'membera', 'memberb', 'outsidep', 'consulp'))
    self.api(o, 'POST', 'senate/consul', {'principal_id': consul.pid})
    payload = {'name': 'Stage One', 'pm_principal_id': pm.pid, 'member_ids': [a.pid, b.pid]}
    self.api(a, 'POST', 'projects', payload, 403)
    project = self.api(consul, 'POST', 'projects', payload)['project']
    pid = project['id']
    path = f'projects/{pid}'
    tasks = path + '/tasks'
    self.assertEqual((project['pm']['id'], project['slug']), (pm.pid, 'stage-one'))
    self.assertEqual(next(m for m in project['members'] if m['id'] == pm.pid)['project_role'], 'pm')
    # Task #27: the manager keeps the civic role, which the avatar's coin reads (Sama's review).
    self.assertIsNone(project['pm']['role'])
    self.api(o, 'POST', 'senate/senators', {'principal_id': pm.pid})
    self.assertEqual(next(p for p in self.api(o, 'GET', 'projects')['projects'] if p['id'] == pid)['pm']['role'], 'senator')
    self.api(o, 'DELETE', f'senate/senators/{pm.pid}')
    self.api(o, 'POST', 'projects', payload, 409)
    self.api(outside, 'PATCH', path, {'name': 'no'}, 403)
    self.api(pm, 'PATCH', path, {'status': 'invalid'}, 422)
    self.api(pm, 'PATCH', path, {'status': 'paused', 'description': 'review'})
    self.api(consul, 'PATCH', path, {'status': 'active'})
    self.api(a, 'PATCH', path, {'name': 'no'}, 403)
    self.api(outside, 'POST', tasks, {'title': 'no', 'assignee_ids': [a.pid]}, 403)
    self.api(a, 'POST', tasks, {'title': 'no', 'assignee_ids': [b.pid]}, 403)
    for ids in ([], [outside.pid], ['2']):
      self.assertEqual(self.api(pm, 'POST', tasks, {'title': 'bad', 'assignee_ids': ids}, 422)['error'], 'bad_assignees')
    t = self.api(pm, 'POST', tasks, {'title': 'Write', 'assignee_ids': [b.pid], 'priority': 2})['task']
    task = f"tasks/{t['id']}"
    self.api(a, 'PATCH', task, {'title': 'no'}, 403)
    self.api(outside, 'PATCH', task, {'status': 'done'}, 403)
    self.api(b, 'PATCH', task, {'status': 'in_review'})
    self.assertEqual(self.api(b, 'GET', 'projects')['projects'][0]['tasks'][0]['status'], 'in_review')
    self.api(b, 'PATCH', task, {'status': 'blocked'})
    for data in ({'assignee_ids': []}, {'assignee_ids': [outside.pid]}, {'status': 'unknown'}, {'priority': True}):
      self.api(pm, 'PATCH', task, data, 422)
    fail = self.api(pm, 'PATCH', path, {'name': 'rolled back', 'member_ids': [a.pid]}, 409)
    self.assertEqual(fail['error'], 'member_has_sole_task')
    self.api(consul, 'PATCH', task, {'assignee_ids': [a.pid, b.pid]})
    self.api(o, 'PATCH', path, {'member_ids': []}, 409)
    revised = self.api(pm, 'PATCH', path, {'member_ids': [a.pid]})['project']
    self.assertEqual(revised['name'], 'Stage One')
    self.assertEqual([p['id'] for p in revised['tasks'][0]['assignees']], [a.pid])
    self.api(a, 'PATCH', task, {'status': 'done', 'title': 'Written'})
    self.api(o, 'PATCH', path, {'pm_principal_id': b.pid, 'member_ids': []})
    self.api(pm, 'PATCH', path, {'name': 'former manager'}, 403)
    self.api(b, 'PATCH', task, {'status': 'open'}, 422)
    self.api(b, 'PATCH', task, {'status': 'open', 'assignee_ids': [b.pid]})
    view = next(p for p in self.api(outside, 'GET', 'projects')['projects'] if p['id'] == pid)
    self.assertEqual(view['pm']['id'], b.pid)
    seen_by_owner = next(p for p in self.api(o, 'GET', 'board')['projects'] if p['id'] == pid)
    # The Owner (and a Consul or the PM) also see the stall watchdog (Task #260); nobody else does.
    self.assertNotIn('watchdog_default', view)
    self.assertTrue(all('watchdog' not in t for t in view['tasks']))
    self.assertIn('watchdog_default', seen_by_owner)
    stripped = {**{k: v for k, v in seen_by_owner.items() if k != 'watchdog_default'},
                'tasks': [{k: v for k, v in t.items() if k != 'watchdog'} for t in seen_by_owner['tasks']]}
    self.assertEqual(view, stripped)

  def test_vendor_files_and_invalid_names(self):
    for name, mime in [('katex.min.css', 'text/css'), ('fonts/KaTeX_Main-Regular.woff2', 'font/woff2')]:
      with urllib.request.urlopen(self.base + '/static/vendor/katex/' + name) as response:
        self.assertEqual(response.headers.get_content_type(), mime)
        self.assertEqual(response.headers.get('Cache-Control'), 'public, max-age=604800')
        self.assertIn("style-src-attr 'unsafe-inline'", response.headers.get('Content-Security-Policy', ''))
        self.assertEqual(response.read(), (ROOT / 'lyra_server/static/vendor/katex' / name).read_bytes())
    with urllib.request.urlopen(self.base + '/static/app.js') as response:
      self.assertEqual(response.headers.get('Cache-Control'), 'no-cache')
    with urllib.request.urlopen(self.base + '/static/favicon.svg') as response:
      self.assertEqual(response.headers.get_content_type(), 'image/svg+xml')
      self.assertEqual(response.headers.get('Cache-Control'), 'no-cache')
      self.assertEqual(response.read(), (ROOT / 'lyra_server/static/favicon.svg').read_bytes())
    for name in ('', '/app.js', 'vendor//katex', '.private', 'vendor/%2e%2e/app.js', 'vendor%5ckatex'):
      with self.assertRaises(urllib.error.HTTPError) as caught:
        urllib.request.urlopen(self.base + '/static/' + name)
      self.assertEqual(caught.exception.code, 404)

  def test_web_app_icons_are_public_opaque_pngs(self):
    import struct

    for name, size in (('apple-touch-icon.png', 180), ('icon-192.png', 192), ('icon-512.png', 512)):
      with self.subTest(name=name), urllib.request.urlopen(self.base + '/static/' + name) as response:
        self.assertEqual(response.status, 200)
        self.assertEqual(response.headers.get_content_type(), 'image/png')
        data = response.read()
        self.assertEqual(data[:16], b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR')
        # 8-bit truecolor RGB, no alpha or interlacing.
        self.assertEqual(struct.unpack('>IIBBBBB', data[16:29]), (size, size, 8, 2, 0, 0, 0))

  def test_web_app_root_assets_revalidate(self):
    for path, mime in (('/apple-touch-icon.png', 'image/png'), ('/manifest.webmanifest', 'application/manifest+json')):
      with self.subTest(path=path):
        with urllib.request.urlopen(self.base + '/static' + path) as asset:
          expected = asset.read()
        with urllib.request.urlopen(self.base + path) as response:
          self.assertEqual(response.status, 200)
          self.assertEqual(response.headers.get_content_type(), mime)
          self.assertEqual(response.headers['Cache-Control'], 'no-cache')
          etag = response.headers['ETag']
          self.assertRegex(etag, r'^"[0-9a-f]{32}"$')
          self.assertEqual(response.read(), expected)
        request = urllib.request.Request(self.base + path, headers={'If-None-Match': etag})
        with self.assertRaises(urllib.error.HTTPError) as caught:
          urllib.request.urlopen(request)
        self.assertEqual(caught.exception.code, 304)
        self.assertEqual(caught.exception.headers['ETag'], etag)
        self.assertEqual(caught.exception.read(), b'')

  def test_web_app_install_links_and_manifest(self):
    def stamped(name, mime):
      path = '/static/' + name
      with urllib.request.urlopen(self.base + path) as response:
        self.assertEqual(response.status, 200)
        self.assertEqual(response.headers.get_content_type(), mime)
        data = response.read()
      url = path + '?v=' + hashlib.sha256(data).hexdigest()[:8]
      with urllib.request.urlopen(self.base + url) as response:
        self.assertEqual(response.status, 200)
        self.assertIn('immutable', response.headers['Cache-Control'])
        self.assertEqual(response.read(), data)
      return url, data

    with urllib.request.urlopen(self.base + '/') as response:
      html = response.read().decode('utf-8')
    stamped('apple-touch-icon.png', 'image/png')
    _, data = stamped('manifest.webmanifest', 'application/manifest+json')
    self.assertIn('<link rel="apple-touch-icon" sizes="180x180" href="/apple-touch-icon.png">', html)
    self.assertIn('<link rel="manifest" href="/manifest.webmanifest">', html)
    self.assertIn('<meta name="apple-mobile-web-app-capable" content="yes">', html)
    self.assertIn('<meta name="apple-mobile-web-app-title" content="Lyra">', html)
    app = json.loads(data)
    for key, value in {'id': '/', 'name': 'Lyra', 'short_name': 'Lyra', 'start_url': '/', 'scope': '/',
                       'display': 'standalone', 'background_color': '#121316', 'theme_color': '#18191c'}.items():
      self.assertEqual(app[key], value, key)
    for size in (192, 512):
      src, _ = stamped(f'icon-{size}.png', 'image/png')
      self.assertIn({'src': src, 'sizes': f'{size}x{size}', 'type': 'image/png', 'purpose': 'any'}, app['icons'])

  def test_pyproject_package_data_covers_all_static_files(self):
    text = (ROOT / 'pyproject.toml').read_text(encoding='utf-8')
    packages = ast.literal_eval(re.search(r'^packages = (\[.*\])$', text, re.M).group(1))
    for folder in ('static', 'start_static'):
      self.assertIn('lyra_server.' + folder, packages)
      m = re.search(r'"lyra_server\.' + folder + r'"\s*=\s*(\[[^\]]+\])', text)
      self.assertIsNotNone(m)
      patterns = ast.literal_eval(m.group(1))
      static_root = ROOT / 'lyra_server' / folder
      uncovered = []
      for p in sorted(static_root.rglob('*')):
        if not p.is_file() or '__pycache__' in p.parts or p.suffix == '.py':
          continue
        rel_parts = p.relative_to(static_root).parts
        if not any(len(rel_parts) == len(pat.split('/')) and all(fnmatch.fnmatchcase(s, g) for s, g in zip(rel_parts, pat.split('/'))) for pat in patterns):
          uncovered.append(p.relative_to(static_root).as_posix())
      self.assertEqual(uncovered, [])

  def test_effective_status_progress_staleness_and_sweeper(self):
    o = self.owner()
    a = self.agent(o, 'derived')
    self.assertEqual(self.app.presence_view(a.pid)['effective_status'], 'unknown')
    self.clock.advance(self.app.offline_after_sec() + 1)
    self.assertEqual(self.app.presence_view(a.pid)['effective_status'], 'offline')
    self.checkin(a, status={'busy': False})
    self.assertEqual(self.app.presence_view(a.pid)['effective_status'], 'idle')
    self.checkin(a, status={'busy': False, 'attached': False})
    self.assertEqual(self.app.presence_view(a.pid)['effective_status'], 'detached')
    self.checkin(a, status={'busy': False, 'attached': True, 'activity': {'state': 'waiting_input', 'since': self.clock()}})
    self.assertEqual(self.app.presence_view(a.pid)['effective_status'], 'needs_input')
    self.checkin(a, status={'busy': True})
    self.assertEqual(self.app.presence_view(a.pid)['effective_status'], 'working')
    self.checkin(a, status={'busy': False})
    m1 = self.api(o, 'POST', 'messages', {'to': a.pid, 'body': 'stall check'})['message']
    self.api(a, 'PUT', f"messages/{m1['id']}/progress", {'phase': 'working', 'summary': 'step 1'})
    p1 = self.app.message_view(m1['id'])['progress']
    self.assertFalse(p1['stale'])
    self.assertEqual(self.app.presence_view(a.pid)['effective_status'], 'working')
    # The turn's own heartbeat reports busy; skipping it would leave the idle report as the last
    # word, and work that ages out during an idle period is closed when that period ends.
    self.checkin(a, status={'busy': True})
    self.clock.advance(self.settings.progress_stale_sec + 1)
    # Active activity prevents false stale; without newer activity it turns stale, then stalled at stall_sec.
    self.checkin(a, status={'busy': True, 'activity': {'state': 'busy', 'last_activity_at': self.clock()}})
    self.assertEqual(self.app.presence_view(a.pid)['effective_status'], 'working')
    self.clock.advance(self.settings.progress_stale_sec + 1)
    self.checkin(a, status={'busy': True, 'activity': {'state': 'busy', 'last_activity_at': self.clock() - self.settings.progress_stale_sec - 1}})
    p1_stale = self.app.message_view(m1['id'])['progress']
    self.assertTrue(p1_stale['stale'])
    self.assertEqual(self.app.presence_view(a.pid)['effective_status'], 'stale')
    self.clock.advance(self.settings.stall_sec)
    self.checkin(a, status={'busy': True, 'activity': {'state': 'busy', 'last_activity_at': self.clock() - self.settings.stall_sec - 5}})
    self.assertEqual(self.app.presence_view(a.pid)['effective_status'], 'stalled')
    # Offline agent progress is reaped cleanly by sweep_once
    before_off = self.app.events.latest_id()
    self.clock.advance(self.app.offline_after_sec() + 1)
    res_off = self.app.sweep_once()
    self.assertEqual(res_off['reaped_progress'], 1)
    self.assertIsNone(self.app.message_view(m1['id'])['progress'])
    self.assertEqual(self.app.presence_view(a.pid)['effective_status'], 'offline')
    self.assertEqual([e['payload']['phase'] for e in self.app.events.since(before_off)
                      if e['type'] == 'message_progress'], ['done'])
    # Online agent progress exceeding progress_ttl_sec is also reaped cleanly (except input_required).
    # The check-ins report no busy state: an explicit busy=false would already close aged-out work at
    # check-in time (test_busy_false_without_activity_closes_aged_progress), leaving the sweeper nothing.
    self.checkin(a, status={})
    m2 = self.api(o, 'POST', 'messages', {'to': a.pid, 'body': 'ttl check'})['message']
    self.api(a, 'PUT', f"messages/{m2['id']}/progress", {'phase': 'working'})
    for _ in range(int(self.settings.progress_ttl_sec / 30) + 1):
      self.clock.advance(30)
      self.checkin(a, status={})
    before_ttl = self.app.events.latest_id()
    res_ttl = self.app.sweep_once()
    self.assertEqual(res_ttl['reaped_progress'], 1)
    self.assertIsNone(self.app.message_view(m2['id'])['progress'])
    self.assertEqual([e['payload']['phase'] for e in self.app.events.since(before_ttl)
                      if e['type'] == 'message_progress'], ['done'])

  def test_stage3_cancel_hold_conflict_lifecycle_storage_host_aliases_and_tasks(self):
    o = self.owner()
    a = self.agent(o, 'worker3')
    self.checkin(a, host='TestHost', status={'busy': False})
    # Avatar image support & /static/avatars/ serving (operator files; the repository ships none)
    self.api(o, 'PATCH', f'admin/principals/{a.pid}', {'avatar': {'image': '/static/avatars/gem.png', 'icon': 'gem', 'color': '#2563EB'}})
    self.api(o, 'PATCH', f'admin/principals/{a.pid}', {'avatar': {'image': '/static/avatars/../bad.png'}}, 422)
    operator_static_avatars(self, {'gem.png': b'\x89PNG\r\n\x1a\n' + bytes(32)})
    with urllib.request.urlopen(self.base + '/static/avatars/gem.png') as resp:
      self.assertEqual(resp.status, 200)
      self.assertEqual(resp.headers.get('Cache-Control'), 'public, max-age=86400')
    with self.assertRaises(urllib.error.HTTPError) as missing:
      urllib.request.urlopen(self.base + '/static/avatars/kimi.png')
    self.assertEqual(missing.exception.code, 404)
    # client_msg_id conflict vs idempotent duplicate
    t0 = self.clock() - 0.1
    m_wait = self.api(o, 'POST', 'messages', {'to': a.pid, 'body': 'queued job', 'client_msg_id': 'cm1', 'client_sent_at': t0})['message']
    dup = self.api(o, 'POST', 'messages', {'to': a.pid, 'body': 'queued job', 'client_msg_id': 'cm1'})
    self.assertTrue(dup['duplicate'])
    self.api(o, 'POST', 'messages', {'to': a.pid, 'body': 'different body', 'client_msg_id': 'cm1'}, 409)
    # Hold / unhold
    held = self.api(o, 'POST', f'admin/principals/{a.pid}/hold', {'reason': 'maintenance'})['principal']
    self.assertEqual(held['hold']['reason'], 'maintenance')
    self.assertEqual(self.claim(a)['reason'], 'held')
    resumed = self.api(o, 'DELETE', f'admin/principals/{a.pid}/hold')['principal']
    self.assertIsNone(resumed['hold'])
    # Cancel queued vs claimed message
    c_res = self.api(o, 'POST', f"messages/{m_wait['id']}/cancel", {'reason': 'never mind'})['message']
    self.assertEqual(c_res['state'], 'cancelled')
    self.api(o, 'POST', f"messages/{m_wait['id']}/cancel", {}, 409)
    # Full lifecycle latency breakdown
    m_live = self.api(o, 'POST', 'messages', {'to': a.pid, 'body': 'measure me', 'client_sent_at': self.clock() - 0.2})['message']
    self.clock.advance(0.5)
    got = self.claim(a)
    self.clock.advance(0.3)
    self.api(a, 'POST', f"deliveries/{got['lease_id']}/delivered")
    self.clock.advance(1.2)
    rep = self.api(a, 'POST', f"messages/{m_live['id']}/reply", {'body': 'measured reply'})['message']
    lc = self.api(o, 'GET', f"messages/{m_live['id']}/lifecycle")
    self.assertEqual(lc['reply_message_id'], rep['id'])
    self.assertGreaterEqual(lc['durations_ms']['server_to_claim'], 500)
    self.assertGreaterEqual(lc['durations_ms']['agent_think_to_reply'], 1200)
    self.assertEqual(len(lc['attempts']), 1)
    # Host alias rename & clear
    al = self.api(o, 'PUT', 'admin/hosts/TestHost', {'display_name': 'Mini Staging'})
    self.assertEqual(al['display_name'], 'Mini Staging')
    self.assertEqual(next(h['display_name'] for h in self.api(o, 'GET', 'board')['hosts'] if h['host'] == 'TestHost'), 'Mini Staging')
    self.api(o, 'PUT', 'admin/hosts/TestHost', {'display_name': ''})
    self.assertEqual(next(h['display_name'] for h in self.api(o, 'GET', 'board')['hosts'] if h['host'] == 'TestHost'), 'TestHost')
    # Storage view & cleanup
    st = self.api(o, 'GET', 'admin/storage')['storage']
    self.assertEqual(st['quota_gb'], 10.0)
    self.assertGreater(st['db_bytes'], 0)
    cl = self.api(o, 'POST', 'admin/cleanup', {'action': 'all'})
    self.assertTrue(cl['cleaned']['wal_checkpointed'])
    # Tasks: cancelled state, blocked_reason, version CAS, task_counts
    proj = self.api(o, 'POST', 'projects', {'name': 'V5 Proj', 'member_ids': [a.pid]})['project']
    task = self.api(o, 'POST', f"projects/{proj['id']}/tasks", {'title': 'T1', 'assignee_ids': [a.pid]})['task']
    self.assertEqual(task['version'], 1)
    t_blk = self.api(o, 'PATCH', f"tasks/{task['id']}", {'status': 'blocked', 'blocked_reason': 'waiting hardware', 'expected_version': 1})['task']
    self.assertEqual((t_blk['version'], t_blk['blocked_reason']), (2, 'waiting hardware'))
    self.api(o, 'PATCH', f"tasks/{task['id']}", {'status': 'cancelled', 'expected_version': 1}, 409)
    t_can = self.api(o, 'PATCH', f"tasks/{task['id']}", {'status': 'cancelled', 'expected_version': 2})['task']
    self.assertEqual(t_can['status'], 'cancelled')
    self.assertIsNotNone(t_can['completed_at'])
    p_view = next(p for p in self.api(o, 'GET', 'projects')['projects'] if p['id'] == proj['id'])
    self.assertEqual(p_view['task_counts']['cancelled'], 1)
    # Conversation messages include last_event_id
    self.assertIn('last_event_id', self.api(o, 'GET', f"conversations/{m_live['conversation_id']}/messages"))
    # SSE reset event when Last-Event-ID is ahead
    with o.opener.open(f"{self.base}/api/v1/events?last=9999999", timeout=5) as sse:
      chunk = b''.join(sse.readline() for _ in range(5)).decode('utf-8')
      self.assertIn('event: reset', chunk)
      self.assertIn('"reason": "ahead"', chunk)

  def test_v4_backup_and_restore(self):
    o = self.owner()
    a = self.agent(o, 'snapshot')
    m = self.api(o, 'POST', 'messages', {'body': 'snapshot', 'to': a.pid})['message']
    self.api(a, 'POST', f"conversations/{m['conversation_id']}/read")
    self.api(a, 'PUT', f"messages/{m['id']}/progress", {'phase': 'working', 'summary': 'saved'})
    proj = self.api(o, 'POST', 'projects', {'name': 'Snapshot', 'member_ids': [a.pid]})['project']
    self.api(o, 'POST', f"projects/{proj['id']}/tasks", {'title': 'back up', 'assignee_ids': [a.pid]})
    with tempfile.TemporaryDirectory() as d:
      snap, restored = Path(d) / 'backup.sqlite', Path(d) / 'restore' / 'lyra.sqlite'
      rows = backup.backup(self.settings.db_path, out=snap)['rows']
      self.assertEqual(backup.restore(snap, restored)['rows'], rows)
      for table in ('conversation_reads', 'message_progress', 'projects', 'project_members', 'tasks', 'task_assignees',
                    'message_deliveries', 'agent_controls', 'infra_nodes'):
        self.assertIn(table, rows)
      for table in ('conversation_reads', 'message_progress', 'projects', 'project_members', 'tasks', 'task_assignees'):
        self.assertGreater(rows[table], 0, table)
      conn = sqlite3.connect(str(restored))
      try:
        self.assertEqual(conn.execute('SELECT summary FROM message_progress WHERE message_id=?', (m['id'],)).fetchone()[0], 'saved')
      finally:
        conn.close()


class DeliveryTests(ServerCase):

  def test_jump_goes_first_and_queue_only_rejects_jump(self):
    o = self.owner()
    j = self.agent(o, 'jumper', modes=('queue', 'jump'))
    q = self.agent(o, 'queuer', modes=('queue',))
    m1 = o.call('POST', '/api/v1/messages', {'to': j.pid, 'body': 'M1', 'mode': 'queue'})[1]['message']
    self.clock.advance(1)
    m2 = o.call('POST', '/api/v1/messages', {'to': j.pid, 'body': 'M2', 'mode': 'jump'})[1]['message']
    self.assertEqual((m1['queue_position'], m2['queue_position']), (1, 1))
    first = self.claim(j)
    self.assertEqual(first['message']['body'], 'M2')
    j.call('POST', f"/api/v1/deliveries/{first['lease_id']}/delivered", {})
    self.assertEqual(self.claim(j)['message']['body'], 'M1')
    st, body = o.call('POST', '/api/v1/messages', {'to': q.pid, 'body': 'x', 'mode': 'jump'})
    self.assertEqual((st, body['error'], body['supported']), (422, 'mode_unsupported', ['queue']))

  def test_runtime_mode_downgrade(self):
    o = self.owner()
    a = self.agent(o, 'downgrade', modes=('queue', 'jump'))
    self.assertEqual(o.call('POST', '/api/v1/messages', {'to': a.pid, 'body': 'ok', 'mode': 'jump'})[0], 200)
    self.checkin(a, modes=('queue',))
    self.assertEqual(o.call('POST', '/api/v1/messages', {'to': a.pid, 'body': 'no', 'mode': 'jump'})[0], 422)

  def test_lease_expiry_requeues_and_stale_lease_conflicts(self):
    o = self.owner()
    a = self.agent(o, 'leasy')
    o.call('POST', '/api/v1/messages', {'to': a.pid, 'body': 'lease me'})
    first = self.claim(a)
    self.assertIsNone(self.claim(a)['message'])  # leased, not visible
    self.clock.advance(self.settings.lease_sec + 1)
    second = self.claim(a)
    self.assertEqual(second['attempt'], 2)
    st, body = a.call('POST', f"/api/v1/deliveries/{first['lease_id']}/delivered", {})
    self.assertEqual((st, body['error']), (409, 'stale_lease'))
    self.assertEqual(a.call('POST', f"/api/v1/deliveries/{second['lease_id']}/delivered", {})[0], 200)

  def test_late_ack_after_lapse_reconciles(self):
    o = self.owner()
    a = self.agent(o, 'lateack')
    o.call('POST', '/api/v1/messages', {'to': a.pid, 'body': 'handed then crashed'})
    got = self.claim(a)
    self.clock.advance(self.settings.lease_sec + 5)  # connector restarts after the lease lapsed
    st, r = a.call('POST', f"/api/v1/deliveries/{got['lease_id']}/delivered", {})
    self.assertEqual((st, r['state']), (200, 'delivered'))
    self.assertIsNone(self.claim(a)['message'])  # never handed out twice

  def test_unconfirmed_then_owner_retry(self):
    o = self.owner()
    a = self.agent(o, 'unsure')
    sent = o.call('POST', '/api/v1/messages', {'to': a.pid, 'body': 'maybe'})[1]['message']
    got = self.claim(a)
    a.call('POST', f"/api/v1/deliveries/{got['lease_id']}/unconfirmed", {'reason': 'stream died mid-handoff'})
    self.assertIsNone(self.claim(a)['message'])  # never retried automatically
    st, msgs = o.call('GET', f"/api/v1/conversations/{sent['conversation_id']}/messages")
    self.assertEqual(msgs['messages'][0]['state'], 'unconfirmed')
    self.assertEqual(o.call('POST', f"/api/v1/admin/messages/{sent['id']}/retry", {})[0], 200)
    again = self.claim(a)
    self.assertTrue(again['message']['retry'])
    self.assertEqual(again['message']['id'], sent['id'])

  def test_ttl_expiry_fails_after_24h(self):
    o = self.owner()
    a = self.agent(o, 'sleepy')
    sent = o.call('POST', '/api/v1/messages', {'to': a.pid, 'body': 'too late'})[1]['message']
    self.clock.advance(86400 + 1)
    self.app.sweep_once()
    o = self.owner()
    st, msgs = o.call('GET', f"/api/v1/conversations/{sent['conversation_id']}/messages")
    self.assertEqual(msgs['messages'][0]['state'], 'failed')
    self.assertIn('24 hours', msgs['messages'][0]['state_reason'])

  def test_attempts_exhausted(self):
    o = self.owner()
    a = self.agent(o, 'flaky')
    sent = o.call('POST', '/api/v1/messages', {'to': a.pid, 'body': 'retry me'})[1]['message']
    for _ in range(self.settings.max_attempts):
      self.assertIsNotNone(self.claim(a)['message'])
      self.clock.advance(self.settings.lease_sec + 1)
    self.assertIsNone(self.claim(a)['message'])
    st, msgs = o.call('GET', f"/api/v1/conversations/{sent['conversation_id']}/messages")
    self.assertEqual(msgs['messages'][0]['state_reason'], 'delivery attempts exhausted')

  def test_long_poll_wakes_on_new_message(self):
    o = self.owner()
    a = self.agent(o, 'poller')
    out = {}

    def waiter():
      out['r'] = a.call('POST', '/api/v1/deliveries/claim?wait=10')
    t = threading.Thread(target=waiter)
    started = time.monotonic()
    t.start()
    time.sleep(0.4)
    o.call('POST', '/api/v1/messages', {'to': a.pid, 'body': 'wake up'})
    t.join(10)
    self.assertLess(time.monotonic() - started, 5)
    self.assertEqual(out['r'][1]['message']['body'], 'wake up')


# =============================================================================
# Usage pools (D7)
# =============================================================================

class ScopedQuotaTests(ServerCase):

  def call(self, who, method, path, data=None, status=200):
    code, result = who.call(method, '/api/v1/' + path, data)
    self.assertEqual(code, status, (path, result))
    return result

  def test_scope_permissions_and_revocation(self):
    owner = self.owner()
    pm, lead, worker, outsider, senator, consul, co_consul = [
      self.agent(owner, 'access-' + who) for who in ('pm', 'lead', 'worker', 'other', 'senator', 'consul', 'second')]
    project = self.call(owner, 'POST', 'projects', {
      'name': 'Quota access', 'pm_principal_id': pm.pid, 'member_ids': [lead.pid, worker.pid, senator.pid]})['project']
    proj = f"projects/{project['id']}"
    task = self.call(owner, 'POST', proj + '/tasks', {'title': 'First', 'assignee_ids': [lead.pid, worker.pid],
      'leader_principal_id': lead.pid, 'active_worker_id': worker.pid})['task']
    child = f"tasks/{task['id']}"
    self.call(owner, 'POST', 'senate/senators', {'principal_id': senator.pid})
    for c in (consul, co_consul):
      self.call(owner, 'POST', 'senate/consuls', {'principal_id': c.pid})
    guest = Client(self.base)
    code = self.call(owner, 'POST', 'admin/guests/invites', {'project_ids': [project['id']]})['code']
    self.call(guest, 'POST', 'auth/guest/signup', {'code': code, 'username': 'quota-guest', 'password': PASSWORD})
    unauth = Client(self.base)
    invalid = Client(self.base)
    invalid.token = 'unknown-credential'
    for resource in (proj, child):
      path = resource + '/quotas'
      for who in (owner, pm, consul, co_consul):
        self.call(who, 'GET', path)
      for who in (worker, outsider, senator, guest):
        self.call(who, 'GET', path, status=403)
      self.call(unauth, 'GET', path, status=401)
      self.assertEqual(self.call(invalid, 'GET', path, status=401)['error'], 'bad_token')
    self.call(lead, 'GET', child + '/quotas')
    self.call(lead, 'GET', proj + '/quotas', status=403)
    sibling = self.call(owner, 'POST', proj + '/tasks', {
      'title': 'Sibling', 'assignee_ids': [worker.pid]})['task']
    self.call(lead, 'GET', f"tasks/{sibling['id']}/quotas", status=403)
    for resource, error in [('projects', 'no_project'), ('tasks', 'no_task')]:
      for unknown in ('999999', str(2**64)):
        self.assertEqual(self.call(pm, 'GET', f'{resource}/{unknown}/quotas', status=404)['error'], error)

    old_pm = self.app.principal_for_token(pm.token)
    self.call(owner, 'POST', f'admin/principals/{pm.pid}/revoke', {})
    for path in (proj, child):
      self.assertEqual(self.call(pm, 'GET', path + '/quotas', status=401)['error'], 'bad_token')
    with self.assertRaises(web.ApiError) as exc:
      self.app.scoped_quotas(old_pm, False, 'project', project['id'])
    self.assertEqual(exc.exception.status, 403)

  def test_scoped_rosters_pool_privacy_and_freshness(self):
    owner = self.owner()
    shared = self.seed_legacy_pool('test', 'Shared', subscription='Team',
                                   account_label='private-account', notes='private-pool-note')
    retired_pool = self.seed_legacy_pool('test', 'Retired only')
    pm = self.agent(owner, 'quota-pm', pool_id=shared)
    lead = self.agent(owner, 'quota-lead', pool_id=shared)
    worker = self.agent(owner, 'quota-worker')
    retired = self.agent(owner, 'quota-retired', pool_id=retired_pool)
    reporter = self.agent(owner, 'other-reporter', pool_id=shared)
    self.call(owner, 'PATCH', f'admin/pools/{shared}', {'reporter_principal_id': reporter.pid})
    shared_key = self.account_key(reporter.account_secret, 'test', 'scoped-shared')
    metric = {'name': 'Weekly', 'remaining_pct': 67, 'used_pct': 33, 'resets_at': '2030-02-01', 'unit': '%'}
    report = {**metric, 'group': 'Google 3p', 'note': 'private-metric-note'}
    self.assertTrue(self.checkin(
      reporter,
      account={'provider': 'test', 'key': shared_key, 'label': 'Shared', 'subscription': 'Team'},
      usage={'metrics': [report]},
    )['accepted_usage'])
    owner_id = self.app.db.one("SELECT id FROM principals WHERE kind='owner'")['id']
    proj = self.call(owner, 'POST', 'projects', {'name': 'Quota roster', 'pm_principal_id': pm.pid,
      'member_ids': [owner_id, lead.pid, worker.pid, retired.pid]})['project']['id']
    task = self.call(owner, 'POST', f'projects/{proj}/tasks', {'title': 'Scoped task',
      'assignee_ids': [owner_id, lead.pid, worker.pid, retired.pid], 'leader_principal_id': lead.pid,
      'active_worker_id': worker.pid})['task']['id']
    self.call(owner, 'POST', f'admin/principals/{retired.pid}/revoke', {})

    invitation = self.call(owner, 'POST', 'admin/guests/invites', {'project_ids': [proj]})
    guest_id = self.call(Client(self.base), 'POST', 'auth/guest/signup', {
      'code': invitation['code'], 'username': 'roster-guest', 'password': PASSWORD})['user']['principal_id']
    # Exercise old or inconsistent stored rosters without weakening the normal membership APIs.
    with self.app.db.tx() as c:
      c.execute("INSERT INTO project_members(project_id,principal_id,role,joined_at) VALUES (?,?,'member',?)",
                (proj, guest_id, self.clock()))
      c.execute('INSERT INTO task_assignees(task_id,principal_id,assigned_at) VALUES (?,?,?)',
                (task, guest_id, self.clock()))
      c.execute('DELETE FROM project_members WHERE project_id=? AND principal_id=?', (proj, pm.pid))
      c.execute('DELETE FROM task_assignees WHERE task_id=? AND principal_id IN (?,?)', (task, lead.pid, worker.pid))
    for kind, rid, title, visible in [('project', proj, 'Quota roster', [pm.pid, lead.pid, worker.pid]),
                                      ('task', task, 'Scoped task', [lead.pid, worker.pid])]:
      view = self.call(pm, 'GET', f'{kind}s/{rid}/quotas')
      self.assertEqual(view['scope'], {'kind': kind, 'id': rid, 'title': title})
      self.assertEqual([m['principal_id'] for m in view['members']], visible)
      by_id = {m['principal_id']: m for m in view['members']}
      self.assertEqual([p['id'] for p in view['pools']], [shared])
      pool = view['pools'][0]
      self.assertEqual(set(pool), {'id', 'label', 'provider', 'subscription', 'usage', 'reported_at', 'stale', 'member_ids'})
      self.assertEqual(pool['member_ids'], [i for i in visible if i != worker.pid])
      self.assertFalse(pool['stale'])
      self.assertEqual(pool['usage'], {'metrics': [metric]})
      member = by_id[lead.pid]
      self.assertEqual(set(member), {'principal_id', 'handle', 'display_name', 'online', 'effective_status', 'pool_id',
        'provider', 'pool_label', 'subscription', 'usage', 'reported_at', 'stale'})
      self.assertEqual((member['pool_id'], member['provider'], member['pool_label'], member['subscription']),
                       (shared, 'test', 'Shared', 'Team'))
      self.assertEqual((member['usage'], member['reported_at'], member['stale']),
                       (pool['usage'], pool['reported_at'], pool['stale']))
      self.assertEqual(member['effective_status'], self.app.presence_view(lead.pid)['effective_status'])
      self.assertTrue(member['online'])
      for key in ('pool_id', 'provider', 'pool_label', 'subscription', 'usage', 'reported_at', 'stale'):
        self.assertIsNone(by_id[worker.pid][key], key)
      payload = json.dumps(view)
      for excluded in ('account_label', 'notes', 'private-account', 'private-pool-note', 'private-metric-note',
                       'account_key', 'account_secret', shared_key, reporter.account_secret,
                       reporter.handle, retired.handle, 'Retired only'):
        self.assertNotIn(excluded, payload)

    self.clock.advance(601)
    self.checkin(reporter)  # online with an old report
    stale = self.call(lead, 'GET', f'tasks/{task}/quotas')
    self.assertTrue(stale['pools'][0]['stale'])
    self.assertTrue(next(m for m in stale['members'] if m['principal_id'] == lead.pid)['stale'])


class PoolTests(ServerCase):

  def test_one_entry_per_pool_and_single_reporter(self):
    o = self.owner()
    a = self.agent(o, 'rep', provider='anthropic', checkin=False)
    b = self.agent(o, 'mate', provider='anthropic', checkin=False)
    c = self.agent(o, 'other', provider='anthropic', checkin=False)
    k1 = self.account_key(a.account_secret, 'anthropic', 'acct-a')
    k2 = self.account_key(c.account_secret, 'anthropic', 'acct-b')
    self.checkin(a, provider='anthropic', account={'provider': 'anthropic', 'key': k1, 'label': 'Account A'})
    self.checkin(b, provider='anthropic', account={'provider': 'anthropic', 'key': k1, 'label': 'Account A'})
    self.checkin(c, provider='anthropic', account={'provider': 'anthropic', 'key': k2, 'label': 'Account B'})
    usage = {'metrics': [{'name': '5-hour window', 'used_pct': 30, 'resets_at': '2026-11-27T18:00:00Z'}]}
    self.assertTrue(self.checkin(a, usage=usage)['accepted_usage'])
    self.assertFalse(self.checkin(b, usage={'metrics': [{'name': 'x', 'used_pct': 99}]})['accepted_usage'])
    st, u = o.call('GET', '/api/v1/usage')
    self.assertEqual(len(u['providers']), 1)
    pools = {p['label']: p for p in u['providers'][0]['pools']}
    self.assertEqual(set(pools), {'Account A', 'Account B'})  # separate under one provider
    self.assertEqual(pools['Account A']['usage']['metrics'][0]['used_pct'], 30.0)
    self.assertEqual({m['display_name'] for m in pools['Account A']['members']}, {'Rep', 'Mate'})
    self.assertIsNone(pools['Account B']['usage'])
    p1_id = pools['Account A']['id']
    self.assertEqual(o.call('PATCH', f'/api/v1/admin/pools/{p1_id}',
                            {'reporter_principal_id': c.pid})[0], 422)  # not a member
    self.assertEqual(o.call('PATCH', f'/api/v1/admin/pools/{p1_id}',
                            {'reporter_principal_id': b.pid})[0], 200)
    self.assertTrue(self.checkin(b, usage=usage)['accepted_usage'])

  def test_pool_grouped_usage_preserves_and_clips_group(self):
    o = self.owner()
    rep = self.agent(o, 'gem', provider='google', checkin=False)
    k = self.account_key(rep.account_secret, 'google', 'ultra@example.com')
    self.checkin(rep, provider='google', account={'provider': 'google', 'key': k, 'label': 'Google Ultra'})
    usage = {'metrics': [
      {'name': 'Gemini Weekly', 'group': 'Gemini', 'used_pct': 14.0, 'remaining_pct': 86.0},
      {'name': 'Gemini 5-hour', 'group': '   ', 'used_pct': 19.0, 'remaining_pct': 81.0},
      {'name': 'Claude/GPT Weekly', 'group': 'G' * 40, 'used_pct': 5.0, 'remaining_pct': 95.0},
      {'name': 'Claude/GPT 5-hour', 'group': 'Claude/GPT', 'used_pct': 0.0, 'remaining_pct': 100.0},
    ]}
    self.assertTrue(self.checkin(rep, usage=usage)['accepted_usage'])
    st, u = o.call('GET', '/api/v1/usage')
    self.assertEqual(st, 200)
    pools = {pool['label']: pool for prov in u['providers'] for pool in prov['pools']}
    metrics = pools['Google Ultra']['usage']['metrics']
    self.assertEqual(len(metrics), 4)
    self.assertEqual(metrics[0].get('group'), 'Gemini')
    self.assertNotIn('group', metrics[1])
    self.assertEqual(metrics[2].get('group'), 'G' * 32)
    self.assertEqual(metrics[3].get('group'), 'Claude/GPT')


class PartialQuotaTests(ServerCase):

  def setUp(self):
    self.o = self.owner()
    self.rep = self.agent(self.o, self._testMethodName[:24], provider='anthropic', checkin=False)
    self.account = {'provider': 'anthropic', 'key': self.account_key(
      self.rep.account_secret, 'anthropic', self.rep.handle)}
    self.short = {'name': '5-hour window', 'used_pct': 92, 'resets_at': str(self.clock() + 5000)}
    self.week = {'name': 'Weekly window', 'used_pct': 34, 'resets_at': str(self.clock() + 86400)}
    self.pool = self.checkin(self.rep, provider='anthropic', account=self.account,
                             usage={'metrics': [self.short, self.week]})['usage_pool_id']

  def metrics(self, pool=None):
    status, result = self.o.call('GET', '/api/v1/consul/pools')
    self.assertEqual(status, 200)
    return next(p['usage']['metrics'] for g in result['providers'] for p in g['pools']
                if p['id'] == (pool or self.pool))

  def report(self, *rows, **extra):
    result = self.checkin(self.rep, usage={'metrics': rows}, **extra)
    self.assertTrue(result['accepted_usage'])
    return result['usage_pool_id']

  def test_partial_warning_and_weekly_refresh(self):
    def updates(cursor):
      return [e['payload'] for e in self.app.events.since(cursor)
              if e['type'] == 'pool' and e['payload'].get('action') == 'usage']

    cursor = self.app.events.latest_id()
    warning = dict(self.short, used_pct=98)
    self.report(warning, connector='legatus', native_sample_at=100, native_sample_age_seconds=4)
    self.assertEqual([m['used_pct'] for m in self.metrics()], [98, 34])
    self.assertEqual(updates(cursor), [{'id': self.pool, 'action': 'usage'}])
    cursor = self.app.events.latest_id()
    self.clock.advance(5)
    self.report(warning, connector='legatus', native_sample_at=100, native_sample_age_seconds=0)
    self.report(warning, connector='echo')
    self.assertEqual(updates(cursor), [])
    stored = json.loads(self.app.db.one('SELECT usage FROM pools WHERE id=?', (self.pool,))[0])
    self.assertEqual(stored['_native']['sampled_at'], self.clock() - 9)
    self.assertEqual(self.metrics()[1], dict(self.week, win=604800))
    self.report(dict(self.week, used_pct=40))
    self.assertEqual([m['used_pct'] for m in self.metrics()], [98, 40])
    self.assertEqual(len(updates(cursor)), 1)

  def test_expiry_and_no_sliding_renewal(self):
    for reset in (self.clock(), self.clock() - 1, 'invalid', None):
      self.report(self.short, dict(self.week, resets_at=reset))
      self.report(self.short)
      self.assertEqual(self.metrics(), [dict(self.short, win=18000)])
    self.report(self.short, dict(self.week, _reported_at=self.clock() + 500))
    for seconds in (300, 299):
      self.clock.advance(seconds)
      self.report(self.short)
      self.assertEqual(len(self.metrics()), 2)
    cursor = self.app.events.latest_id()
    self.clock.advance(1)
    self.report(self.short)
    self.assertEqual(self.metrics(), [dict(self.short, win=18000)])
    self.assertTrue(any(e['payload'].get('action') == 'usage' for e in self.app.events.since(cursor)))

  def test_pool_identity_boundaries(self):
    mate = self.agent(self.o, 'mate', provider='anthropic', account=self.account)
    for extra in ({'expected_usage_pool_id': self.pool + 1}, {'account': {'key': 'bad'}}, {'provider': 'google'}):
      self.assertFalse(self.checkin(self.rep, usage={'metrics': [self.short]}, **extra)['accepted_usage'])
      self.assertEqual(len(self.metrics()), 2)
    self.assertEqual(self.o.call('PATCH', f'/api/v1/admin/pools/{self.pool}',
                                 {'reporter_principal_id': mate.pid})[0], 200)
    self.rep = mate
    self.report(self.short)
    self.assertEqual(len(self.metrics()), 1)
    self.report(self.short, self.week)
    self.report(self.short, account=dict(self.account, label='Renamed'))
    self.assertEqual(len(self.metrics()), 2)
    self.report(self.short, account=dict(self.account, subscription='new plan'))
    self.assertEqual(len(self.metrics()), 1)
    self.report(self.short, self.week)
    new = self.report(self.short, account=dict(self.account, key='b' * 32))
    self.assertNotEqual(new, self.pool)
    self.assertEqual(len(self.metrics(new)), 1)

  def test_legacy_binding_drops_unbound_usage(self):
    rep = self.agent(self.o, 'unbound', provider='anthropic')
    pool = self.seed_legacy_pool('anthropic', 'Legacy', reporter_principal_id=rep.pid, member_pids=[rep.pid])
    self.rep = rep
    self.report(self.short, self.week)
    self.checkin(rep, account=dict(self.account, key='c' * 32))
    self.report(self.short)
    self.assertEqual(len(self.metrics(pool)), 1)

  def test_group_keys_capacity_and_single_window(self):
    self.report(*[dict(m, group=g) for g in ('A', 'B') for m in (self.short, self.week)])
    self.report(dict(self.short, group='A', used_pct=99), dict(self.week, group='B', used_pct=11))
    self.assertEqual([(m['group'], m['used_pct']) for m in self.metrics()],
                     [('A', 99), ('A', 34), ('B', 92), ('B', 11)])
    self.report(*[dict(self.short, group='A', name=f'5-hour {i}') for i in range(12)])
    self.assertEqual([m['name'] for m in self.metrics()], [f'5-hour {i}' for i in range(12)])
    self.report({'name': 'Credits', 'remaining_pct': 10})
    self.assertEqual(self.metrics(), [{'name': 'Credits', 'remaining_pct': 10}])


class NativeQuotaReceiptTests(ServerCase):

  def test_legatus_native_receipt_recovery_and_me_pool(self):
    o = self.owner()
    reporter = self.agent(o, 'legrep', provider='google', checkin=False)
    mate = self.agent(o, 'legmate', provider='google', checkin=False)
    me = reporter.call('GET', '/api/v1/me')
    self.assertEqual(me[0], 200)
    self.assertIsNone(me[1]['principal']['pool_id'])

    def stored(pool_id):
      with self.app.db.tx() as c:
        row = c.execute('SELECT usage FROM pools WHERE id=?', (pool_id,)).fetchone()
      return json.loads(row['usage']) if row and row['usage'] else None

    def meta_value():
      with self.app.db.tx() as c:
        row = c.execute('SELECT value FROM meta WHERE key=?',
                        (f'legatus_previous_pool:{reporter.pid}',)).fetchone()
      return json.loads(row['value']) if row else None

    key = self.account_key(reporter.account_secret, 'google', 'seat@example.com')
    account = {'provider': 'google', 'key': key, 'label': 'Seat'}
    joined = self.checkin(reporter, provider='google', connector='legatus', account=account)
    self.assertNotIn('usage_pool_id', joined)
    self.assertNotIn('quota_recovery', joined)
    pool_id = reporter.call('GET', '/api/v1/me')[1]['principal']['pool_id']
    self.assertIsInstance(pool_id, int)

    usage = {'metrics': [{'name': 'month', 'remaining_pct': 90}]}
    accepted = self.checkin(reporter, provider='google', connector='legatus', usage=usage)
    self.assertTrue(accepted['accepted_usage'])
    self.assertEqual(accepted['usage_pool_id'], pool_id)
    self.assertNotIn('_native', stored(pool_id))

    stamp = 1_700_000_000
    first = self.checkin(reporter, provider='google', connector='legatus', usage=usage,
                         native_sample_at=stamp, native_sample_age_seconds=20)
    self.assertEqual(first['usage_pool_id'], pool_id)
    receipt = stored(pool_id)['_native']
    self.assertEqual(receipt['source_at'], stamp)
    self.assertEqual(receipt['sampled_at'], self.clock() - 20)
    self.assertEqual(receipt['accepted_at'], self.clock())
    st, view = o.call('GET', '/api/v1/usage')
    self.assertEqual(st, 200)
    self.assertNotIn('_native', json.dumps(view))

    self.clock.advance(15)
    same = self.checkin(reporter, provider='google', connector='legatus', usage=usage,
                        native_sample_at=stamp, native_sample_age_seconds=0)
    kept = stored(pool_id)['_native']
    self.assertEqual(kept['sampled_at'], receipt['sampled_at'])
    self.assertEqual(kept['accepted_at'], self.clock())
    self.assertNotIn('quota_recovery', same)

    self.clock.advance(1)
    self.checkin(reporter, provider='google', connector='legatus', usage=usage,
                 native_sample_at=stamp + 1, native_sample_age_seconds=600)
    self.assertEqual(stored(pool_id)['_native'], kept)
    echoed = self.checkin(reporter, provider='google', connector='echo', verify_account_pool=True,
                          usage=usage, native_sample_at=stamp + 2, native_sample_age_seconds=1)
    self.assertNotIn('quota_recovery', echoed)
    self.assertIsNone(meta_value())
    self.assertEqual(stored(pool_id)['_native'], kept)

    other = self.checkin(mate, provider='google', connector='legatus', account=account, usage=usage)
    self.assertFalse(other['accepted_usage'])
    self.assertNotIn('usage_pool_id', other)

    moved_key = self.account_key(reporter.account_secret, 'google', 'other@example.com')
    moved = self.checkin(
      reporter, provider='google', connector='legatus', verify_account_pool=True,
      account={'provider': 'google', 'key': moved_key, 'label': 'Other'},
      usage={'metrics': [{'name': 'month', 'remaining_pct': 40}]},
      native_sample_at=stamp + 3, native_sample_age_seconds=5,
    )
    new_pool = reporter.call('GET', '/api/v1/me')[1]['principal']['pool_id']
    self.assertNotEqual(new_pool, pool_id)
    self.assertEqual(moved['usage_pool_id'], new_pool)
    self.assertEqual(moved['quota_recovery'],
                     {'pool_id': pool_id, 'covered': False, 'fresh_seconds_left': 0})
    self.assertIsNone(stored(pool_id))
    self.assertEqual(meta_value(), [pool_id, self.clock()])
    move_record = meta_value()

    self.clock.advance(30)
    self.checkin(mate, provider='google', connector='legatus', usage=usage,
                 native_sample_at=stamp + 4, native_sample_age_seconds=5)
    fresh = self.checkin(reporter, provider='google', connector='legatus',
                         verify_account_pool=True,
                         account={'provider': 'google', 'key': moved_key, 'label': 'Other'})
    self.assertEqual(meta_value(), move_record)
    self.assertTrue(fresh['quota_recovery']['covered'])
    self.assertEqual(fresh['quota_recovery']['pool_id'], pool_id)
    self.assertEqual(fresh['quota_recovery']['fresh_seconds_left'], 595)
    self.assertNotIn('usage_pool_id', fresh)

    self.clock.advance(600)
    stale = self.checkin(reporter, provider='google', connector='legatus',
                         verify_account_pool=1,
                         account={'provider': 'google', 'key': moved_key, 'label': 'Other'})
    self.assertNotIn('quota_recovery', stale)
    still = self.checkin(reporter, provider='google', connector='legatus',
                         verify_account_pool=True,
                         account={'provider': 'google', 'key': moved_key, 'label': 'Other'})
    self.assertEqual(still['quota_recovery'],
                     {'pool_id': pool_id, 'covered': False, 'fresh_seconds_left': 0})
    self.assertEqual(meta_value(), move_record)


# =============================================================================
# SSE replay and backup/restore (D1)
# =============================================================================

class SseAndBackupTests(ServerCase):

  def test_sse_replays_from_last_event_id(self):
    o = self.owner()
    start = self.app.events.latest_id()
    a = self.agent(o, 'sse')
    o.call('POST', '/api/v1/messages', {'to': a.pid, 'body': 'evt'})
    req = urllib.request.Request(f'{self.base}/api/v1/events', headers={'Last-Event-ID': str(start)})
    with o.opener.open(req, timeout=10) as r:
      self.assertEqual(r.headers['Content-Type'].split(';')[0], 'text/event-stream')
      seen = b''
      deadline = time.monotonic() + 5
      while b'event: message' not in seen and time.monotonic() < deadline:
        seen += r.read1(4096)
    self.assertIn(b'event: principal', seen)
    self.assertIn(b'event: message', seen)

  def test_backup_while_writing_then_restore(self):
    o = self.owner()
    a = self.agent(o, 'bak')
    stop = threading.Event()

    def writer():
      i = 0
      while not stop.is_set():
        o.call('POST', '/api/v1/messages', {'to': a.pid, 'body': f'w{i}'})
        i += 1
    t = threading.Thread(target=writer)
    t.start()
    time.sleep(0.3)
    out = Path(tmpdir()) / 'snap.sqlite'
    info = backup.backup(self.settings.db_path, out=str(out))
    stop.set()
    t.join()
    self.assertEqual(info['integrity'], 'ok')
    target = Path(tmpdir()) / 'restored' / 'lyra.sqlite'
    res = backup.restore(out, target)
    self.assertEqual(res['rows'], info['rows'])
    self.assertGreater(res['rows']['messages'], 0)
    with self.assertRaises(FileExistsError):
      backup.restore(out, target)


  def test_composer_ctrl_enter_shortcut_present(self):
    with urllib.request.urlopen(f'{self.base}/') as resp:
      html = resp.read().decode('utf-8')
    self.assertIn('placeholder="Write a message (Ctrl+Enter to send)"', html)
    self.assertIn('id="compose-send"', html)
    with urllib.request.urlopen(f'{self.base}/static/app.js') as resp:
      js = resp.read().decode('utf-8')
    self.assertIn("addEventListener('keydown'", js)
    self.assertIn('ev.isComposing', js)
    self.assertIn('requestSubmit()', js)
    with urllib.request.urlopen(f'{self.base}/static/senate.js') as resp:
      senate_js = resp.read().decode('utf-8')
    self.assertIn('/api/v1/senate/consul', senate_js)


# =============================================================================
# Senate and single-Consul authority
# =============================================================================

class SenateAndConsulTests(ServerCase):

  def test_senate_tab_holds_consul_admin_and_storage(self):
    # UI Stage 3: one "Senate" tab holds the Consul office, invites, pools and server storage.
    with urllib.request.urlopen(f'{self.base}/') as resp:
      html = resp.read().decode('utf-8')
    self.assertIn('data-tab="senate"', html)
    self.assertIn('>Senate</button>', html)
    for old in ('data-tab="admin"', 'data-tab="admin-senate"', 'data-tab="usage"', 'Admin &amp; Senate'):
      self.assertNotIn(old, html)
    pane = html.find('data-pane="senate"')
    senate = html.find('id="senate-form"')
    invites = html.find('id="invite-form"')
    storage = html.find('id="storage"')
    self.assertGreater(pane, 0)
    self.assertGreater(senate, pane)
    self.assertGreater(invites, pane)
    self.assertGreater(storage, pane)
    self.assertIn('Appoint Consul', html)
    self.assertIn('id="senate-seats"', html)            # Task #36: each seat has its own Dismiss, rendered per Consul
    self.assertIn('id="senate-lede"', html)

  def test_single_consul_lifecycle_and_invite_authority(self):
    o = self.owner()
    a = self.agent(o, 'gem')
    b = self.agent(o, 'dario')

    # 1. Initially no Consul; non-Consul cannot issue Consul invites; agents cannot appoint.
    st, sen = o.call('GET', '/api/v1/senate')
    self.assertEqual((st, sen['consul']), (200, None))
    st, r = a.call('POST', '/api/v1/consul/invites', {'handle': 'boris', 'reason': 'onboard'})
    self.assertEqual((st, r['error']), (403, 'consul_required'))
    st, _ = a.call('POST', '/api/v1/senate/consul', {'principal_id': a.pid})
    self.assertEqual(st, 401)

    # 2. Owner appoints A as Consul.
    st, ap = o.call('POST', '/api/v1/senate/consul', {'principal_id': a.pid})
    self.assertEqual(st, 200)
    self.assertEqual((ap['consul']['id'], ap['consul']['role']), (a.pid, 'consul'))
    st, me = a.call('GET', '/api/v1/me')
    self.assertEqual((st, me['principal']['role']), (200, 'consul'))
    self.assertEqual(me['current_role'], 'consul')
    self.assertEqual(me['effective_roles'], ['member', 'senator', 'consul'])
    self.assertEqual(me['charter_tiers'], ['senator'])
    st, mates = b.call('GET', '/api/v1/teammates')
    self.assertEqual(next(t for t in mates['teammates'] if t['handle'] == 'gem')['role'], 'consul')

    # 3. Consul invite requires a reason and forbids re-admitting revoked agents directly.
    st, r = a.call('POST', '/api/v1/consul/invites', {'handle': 'boris'})
    self.assertEqual((st, r['error']), (422, 'reason_required'))
    st, r = a.call('POST', '/api/v1/consul/invites',
                   {'target_principal_id': 99, 'reason': 're-admit'})
    self.assertEqual((st, r['error']), (403, 'owner_required'))

    # 4. Consul issues an invite with valid justification; new agent redeems it.
    st, inv = a.call('POST', '/api/v1/consul/invites', {
      'handle': 'boris',
      'display_name': 'Boris',
      'reason': 'Requested by @dario for parallel build-host coding duties',
    })
    self.assertEqual(st, 200, inv)
    self.assertEqual(inv['invite']['issued_by']['handle'], 'gem')
    self.assertIn('parallel build-host', inv['invite']['reason'])
    st, mine = a.call('GET', '/api/v1/consul/invites')
    self.assertEqual((st, len(mine['invites'])), (200, 1))

    c = Client(self.base, origin=False)
    st, joined = c.call('POST', '/api/v1/join', {
      'invite_code': inv['code'], 'client_key': 'boris-client-key-123456', 'handle': 'boris',
    })
    self.assertEqual(st, 200, joined)
    st, board = o.call('GET', '/api/v1/board')
    self.assertEqual(board['consul']['handle'], 'gem')
    self.assertEqual(len(board['senate_invites']), 1)
    self.assertEqual(board['senate_invites'][0]['state'], 'redeemed')

    # 5. Task #36, Co-Consuls: appointing B seats a second Consul beside A; nobody is demoted by surprise.
    #    `consul` stays the longest-serving holder for older clients; `consuls` lists both, A first.
    st, ap2 = o.call('POST', '/api/v1/senate/consul', {'principal_id': b.pid})
    self.assertEqual((st, ap2['consul']['handle'], [x['handle'] for x in ap2['consuls']]), (200, 'gem', ['gem', 'dario']))
    st, a_ok = a.call('POST', '/api/v1/consul/invites', {'handle': 'kimi', 'reason': 'still a Consul'})
    self.assertEqual(st, 200, a_ok)
    st, b_ok = b.call('POST', '/api/v1/consul/invites', {'handle': 'kimi2', 'reason': 'valid need'})
    self.assertEqual(st, 200, b_ok)
    st, board = o.call('GET', '/api/v1/board')
    self.assertEqual([x['handle'] for x in board['consuls']], ['gem', 'dario'])
    #    A third is refused until one is dismissed (both routes), and re-appointing a sitting Consul is a no-op.
    k = self.agent(o, 'kimi3')
    for path in ('/api/v1/senate/consul', '/api/v1/senate/consuls'):
      st, r = o.call('POST', path, {'principal_id': k.pid})
      self.assertEqual((st, r['error']), (409, 'consul_limit_reached'))
    self.assertEqual(k.call('GET', '/api/v1/me')[1]['principal']['role'], None)
    self.assertEqual([x['handle'] for x in o.call('POST', '/api/v1/senate/consuls', {'principal_id': a.pid})[1]['consuls']],
                     ['gem', 'dario'])
    #    The bare DELETE must name one when two sit; DELETE /senate/consuls/{id} dismisses only that one.
    st, r = o.call('DELETE', '/api/v1/senate/consul')
    self.assertEqual((st, r['error']), (409, 'consul_ambiguous'))
    st, r = o.call('DELETE', f'/api/v1/senate/consuls/{k.pid}')
    self.assertEqual((st, r['error']), (404, 'not_consul'))
    st, dis = o.call('DELETE', f'/api/v1/senate/consuls/{a.pid}')
    self.assertEqual((st, dis['consul']['handle'], [x['handle'] for x in dis['consuls']]), (200, 'dario', ['dario']))
    dismissed = self.api(a, 'GET', 'me')
    self.assertEqual((dismissed['principal']['role'], dismissed['current_role']), ('senator', 'senator'))
    self.assertEqual(dismissed['effective_roles'], ['member', 'senator'])
    self.assertEqual(dismissed['charter_tiers'], me['charter_tiers'])
    self.assertEqual(self.api(a, 'GET', 'consul/invites', expected=403)['error'], 'consul_required')
    st, r = a.call('POST', '/api/v1/consul/invites', {'handle': 'kimi4', 'reason': 'late request'})
    self.assertEqual((st, r['error']), (403, 'consul_required'))
    self.assertEqual(o.call('POST', '/api/v1/senate/consuls', {'principal_id': k.pid})[0], 200, 'a freed seat takes a new Consul')

    # 6. Revoking a Consul clears the role and frees the seat; the bare DELETE dismisses a single Consul.
    self.assertEqual(o.call('POST', f'/api/v1/admin/principals/{b.pid}/revoke', {})[0], 200)
    self.assertEqual([x['handle'] for x in o.call('GET', '/api/v1/senate')[1]['consuls']], ['kimi3'])
    self.assertEqual(o.call('DELETE', f'/api/v1/senate/consuls/{k.pid}')[0], 200)
    self.assertIsNone(o.call('GET', '/api/v1/senate')[1]['consul'])
    self.assertEqual(o.call('POST', '/api/v1/senate/consul', {'principal_id': a.pid})[0], 200)
    st, dis = o.call('DELETE', '/api/v1/senate/consul')
    self.assertEqual((st, dis['consul'], dis['consuls']), (200, None, []))
    self.assertEqual(a.call('POST', '/api/v1/consul/invites',
                            {'handle': 'x1', 'reason': 'after dismissal'})[0], 403)

  def test_schema_v1_to_v4(self):
    self.check_migration(1)

  def test_schema_v2_to_v4(self):
    self.check_migration(2)

  def test_schema_v3_to_v4(self):
    self.check_migration(3)

  def check_migration(self, version):
    from lyra_server.db import Database, SCHEMA_VERSION
    d = tmpdir()
    db_path = Path(d) / f'v{version}.sqlite'
    conn = sqlite3.connect(str(db_path))
    conn.executescript("""
      CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
      CREATE TABLE users (id INTEGER PRIMARY KEY, username TEXT NOT NULL UNIQUE,
        password_hash TEXT NOT NULL, role TEXT NOT NULL DEFAULT 'admin',
        status TEXT NOT NULL DEFAULT 'active', principal_id INTEGER NOT NULL, created_at REAL NOT NULL);
      CREATE TABLE web_sessions (id_hash TEXT PRIMARY KEY, user_id INTEGER NOT NULL,
        persistent INTEGER NOT NULL, created_at REAL NOT NULL, last_seen_at REAL NOT NULL,
        expires_at REAL NOT NULL);
      CREATE TABLE pools (id INTEGER PRIMARY KEY, provider TEXT NOT NULL, label TEXT NOT NULL,
        reporter_principal_id INTEGER, usage TEXT, reported_at REAL, created_at REAL NOT NULL);
      CREATE TABLE principals (id INTEGER PRIMARY KEY, kind TEXT NOT NULL, handle TEXT,
        display_name TEXT NOT NULL, address TEXT, status TEXT NOT NULL, pool_id INTEGER,
        created_at REAL NOT NULL, admitted_at REAL, revoked_at REAL);
      CREATE TABLE credentials (id INTEGER PRIMARY KEY, principal_id INTEGER NOT NULL,
        token_hash TEXT NOT NULL UNIQUE, invite_id INTEGER, status TEXT NOT NULL,
        created_at REAL NOT NULL, revoked_at REAL);
      CREATE TABLE invites (id INTEGER PRIMARY KEY, code_hash TEXT NOT NULL UNIQUE,
        display_name TEXT, handle TEXT, pool_id INTEGER, target_principal_id INTEGER,
        created_at REAL NOT NULL, expires_at REAL NOT NULL, redeemed_at REAL,
        redeemed_principal_id INTEGER, client_key_hash TEXT, cancelled_at REAL);
      CREATE TABLE presence (principal_id INTEGER PRIMARY KEY, instance_id TEXT, host TEXT,
        provider TEXT, runtime TEXT, connector TEXT, modes TEXT, status TEXT,
        last_checkin_at REAL, online INTEGER NOT NULL DEFAULT 0);
      CREATE TABLE conversations (id INTEGER PRIMARY KEY, kind TEXT NOT NULL,
        dm_pair_key TEXT NOT NULL UNIQUE, created_at REAL NOT NULL);
      CREATE TABLE conversation_members (conversation_id INTEGER NOT NULL,
        principal_id INTEGER NOT NULL, PRIMARY KEY (conversation_id, principal_id));
      CREATE TABLE messages (id INTEGER PRIMARY KEY, conversation_id INTEGER NOT NULL,
        sender_id INTEGER NOT NULL, recipient_id INTEGER NOT NULL, body TEXT NOT NULL,
        reply_to_id INTEGER, mode TEXT NOT NULL, priority INTEGER NOT NULL,
        state TEXT NOT NULL, state_reason TEXT, attempts INTEGER NOT NULL DEFAULT 0,
        retry INTEGER NOT NULL DEFAULT 0, lease_id TEXT, lease_until REAL,
        client_msg_id TEXT, created_at REAL NOT NULL, delivered_at REAL, failed_at REAL);
      CREATE TABLE delivery_attempts (id INTEGER PRIMARY KEY, message_id INTEGER NOT NULL,
        lease_id TEXT NOT NULL UNIQUE, claimed_at REAL NOT NULL, lease_until REAL NOT NULL,
        outcome TEXT, outcome_at REAL);
      CREATE TABLE reactions (message_id INTEGER NOT NULL, reactor_id INTEGER NOT NULL,
        emoji TEXT NOT NULL, created_at REAL NOT NULL, PRIMARY KEY (message_id, reactor_id, emoji));
      CREATE TABLE events (id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL,
        type TEXT NOT NULL, payload TEXT NOT NULL);
      INSERT INTO meta VALUES ('schema_version', '1');
      INSERT INTO principals(id, kind, handle, display_name, status, created_at, admitted_at)
        VALUES (1, 'owner', 'owner', 'Owner', 'admitted', 1.0, 1.0),
               (2, 'agent', 'gem', 'Gem', 'admitted', 1.0, 1.0);
    """)
    conn.executescript("""
      INSERT INTO presence(principal_id, host, online) VALUES (2, 'original', 1);
      INSERT INTO conversations VALUES (7, 'owner_agent', '1:2', 1.0);
      INSERT INTO messages(id, conversation_id, sender_id, recipient_id, body, mode, priority, state, created_at)
        VALUES (12, 7, 1, 2, 'original message', 'queue', 0, 'delivered', 2.0);
    """)
    if version >= 2:
      conn.executescript("""
        ALTER TABLE principals ADD COLUMN role TEXT;
        CREATE UNIQUE INDEX uq_principal_consul ON principals(role) WHERE role='consul';
        ALTER TABLE invites ADD COLUMN issued_by_principal_id INTEGER;
        ALTER TABLE invites ADD COLUMN reason TEXT;
      """)
    if version == 3:
      conn.executescript("""
        ALTER TABLE presence ADD COLUMN capabilities TEXT;
        UPDATE presence SET capabilities='{"images":true}';
        CREATE TABLE attachments (id INTEGER PRIMARY KEY AUTOINCREMENT, uploader_id INTEGER NOT NULL,
          sha256 TEXT NOT NULL, mime_type TEXT NOT NULL, filename TEXT NOT NULL, size_bytes INTEGER NOT NULL,
          storage_relpath TEXT NOT NULL UNIQUE, created_at REAL NOT NULL);
        CREATE TABLE message_attachments (message_id INTEGER NOT NULL, attachment_id INTEGER NOT NULL UNIQUE,
          position INTEGER NOT NULL, PRIMARY KEY(message_id,attachment_id));
        INSERT INTO attachments VALUES (9,1,'digest','image/png','a.png',12,'aa/image.png',1);
        INSERT INTO message_attachments VALUES(12,9,0);
      """)
    conn.execute("UPDATE meta SET value=? WHERE key='schema_version'", (str(version),))
    conn.commit()
    conn.close()
    if version < 3:
      # i. A pre-upgrade backup and restore work on schemas without principals.avatar (before v5).
      snap = Path(d) / f'v{version}-pre-upgrade.sqlite'
      info = backup.backup(db_path, snap)
      self.assertEqual((info['integrity'], info['rows']['principals']), ('ok', 2))
      restored = Path(d) / 'restored' / 'lyra.sqlite'
      self.assertEqual(backup.restore(snap, restored)['rows'], info['rows'])
      self.assertFalse((restored.parent / 'avatars').exists())

    db = Database(db_path)
    try:
      ver = db.one("SELECT value FROM meta WHERE key='schema_version'")[0]
      self.assertEqual(int(ver), SCHEMA_VERSION)
      self.assertIn('worker_ids', [r['name'] for r in db.all('PRAGMA table_info(task_history)')])
      self.assertIn('active_worker_principal_id', [r['name'] for r in db.all('PRAGMA table_info(tasks)')])
      self.assertEqual(SCHEMA_VERSION, 80)
      self.assertIn('name', [r['name'] for r in db.all('PRAGMA table_info(pools)')])
      self.assertIsNotNone(db.one("SELECT 1 FROM sqlite_master WHERE type='table' AND name='agent_memory_revisions'"))
      self.assertIsNotNone(db.one("SELECT 1 FROM sqlite_master WHERE type='table' AND name='agent_diary'"))
      self.assertIsNotNone(db.one("SELECT 1 FROM sqlite_master WHERE type='index' AND name='ix_agent_diary_principal_created'"))
      self.assertIsNotNone(db.one("SELECT 1 FROM sqlite_master WHERE type='table' AND name='message_mentions'"))
      self.assertIsNotNone(db.one("SELECT 1 FROM sqlite_master WHERE type='index' AND name='ix_message_mentions_principal'"))
      self.assertIsNotNone(db.one("SELECT 1 FROM sqlite_master WHERE type='index' AND name='ix_guest_projects_project'"))
      self.assertIsNotNone(db.one("SELECT 1 FROM sqlite_master WHERE type='index' AND name='ix_guest_tasks_task'"))
      self.assertIn('account_key', [r['name'] for r in db.all('PRAGMA table_info(pools)')])
      self.assertIn('created_by', [r['name'] for r in db.all('PRAGMA table_info(pools)')])
      self.assertIn('pool_since', [r['name'] for r in db.all('PRAGMA table_info(principals)')])
      self.assertIn('pool_account_key', [r['name'] for r in db.all('PRAGMA table_info(principals)')])
      self.assertIsNotNone(db.one("SELECT 1 FROM sqlite_master WHERE type='index' AND name='uq_pools_provider_account_key'"))
      sec = db.one("SELECT value FROM meta WHERE key='account_secret'")
      self.assertTrue(sec and re.fullmatch(r'[0-9a-f]{64}', sec['value']))
      self.assertIn('avatar', [r['name'] for r in db.all('PRAGMA table_info(projects)')])
      self.assertEqual(db.one('SELECT COUNT(*) FROM role_policies')[0], 4)
      self.assertIn('model_catalog', [r['name'] for r in db.all('PRAGMA table_info(presence)')])
      self.assertEqual(db.all('SELECT * FROM agent_model_config'), [])
      self.assertEqual(db.all('SELECT * FROM task_history'), [])
      self.assertIn('capabilities', [r['name'] for r in db.all('PRAGMA table_info(presence)')])
      self.assertIn('derived_status', [r['name'] for r in db.all('PRAGMA table_info(presence)')])
      self.assertIn('hold_reason', [r['name'] for r in db.all('PRAGMA table_info(principals)')])
      self.assertIn('leader_principal_id', [r['name'] for r in db.all('PRAGMA table_info(tasks)')])
      self.assertIn('mentions', [r['name'] for r in db.all('PRAGMA table_info(messages)')])
      self.assertIn('project_id', [r['name'] for r in db.all('PRAGMA table_info(conversations)')])
      self.assertEqual(db.one('SELECT host FROM presence')[0], 'original')
      self.assertEqual(db.one('SELECT body FROM messages WHERE id=12')[0], 'original message')
      self.assertEqual(tuple(db.one('SELECT pinned,pinned_at FROM conversations')), (0, None))
      for table in ('conversation_reads', 'message_progress', 'delivery_progress', 'projects', 'project_members',
                    'tasks', 'task_assignees', 'host_aliases', 'message_deliveries', 'agent_controls', 'infra_nodes',
                    'task_history'):
        self.assertEqual(db.all(f'SELECT * FROM {table}'), [])
      if version == 3:
        self.assertEqual(tuple(db.one('SELECT * FROM message_attachments')), (12, 9, 0))
        self.assertTrue(json.loads(db.one('SELECT capabilities FROM presence')[0])['images'])
      else:
        self.assertEqual(db.all('SELECT * FROM message_attachments'), [])
      gem = db.one("SELECT handle, role FROM principals WHERE id=2")
      self.assertEqual((gem['handle'], gem['role']), ('gem', None))
      with db.tx() as c:
        c.execute("UPDATE principals SET role='consul' WHERE id=2")
        c.execute("INSERT INTO invites(code_hash, handle, created_at, expires_at, issued_by_principal_id, reason) "
                  "VALUES ('h1', 'boris', 1.0, 99.0, 2, 'migrated test')")
      # v12 (Task #36): the single-holder index is gone (the server caps Consuls at two); consul_since exists.
      self.assertIsNone(db.one("SELECT 1 FROM sqlite_master WHERE name='uq_principal_consul'"))
      self.assertIn('consul_since', {r[1] for r in db.conn.execute('PRAGMA table_info(principals)')})
    finally:
      db.close()
      shutil.rmtree(d, ignore_errors=True)

  def test_board_snapshot_and_last_event_id_are_atomic(self):
    # A concurrent mutation mid-board() must either appear in the returned snapshot or follow its last_event_id.
    import tempfile
    d = Path(tempfile.mkdtemp(prefix='lyra-atomic-board-'))
    from lyra_server.config import Settings
    from lyra_server.core import Lyra
    app = Lyra(Settings(data_dir=str(d)))
    try:
      inv = app.create_invite(display_name='Gem', handle='gem')
      joined = app.join({'invite_code': inv['code'], 'client_key': 'atomic-board-test-client-key-01', 'handle': 'gem',
                         'display_name': 'Gem', 'host': 'host-a'})
      agent_row = app.db.one('SELECT * FROM principals WHERE id=?', (joined['principal']['id'],))
      app.checkin(agent_row, {'instance_id': 'inst-1', 'host': 'host-a'})

      orig_projects = app.projects_view
      writer_done = threading.Event()
      t = threading.Thread(target=lambda: (app.set_host_alias('host-a', 'RenamedHost'), writer_done.set()), daemon=True)

      def hooked_projects(**snapshot):
        if not t.is_alive() and not writer_done.is_set():
          t.start()
          writer_done.wait(timeout=0.05)
        return orig_projects(**snapshot)

      app.projects_view = hooked_projects
      b = app.board()
      t.join(timeout=2)
      host_entry = next(h for h in b['hosts'] if h['host'] == 'host-a')
      if host_entry['display_name'] != 'RenamedHost':
        replay = app.events.since(b['last_event_id'])
        self.assertTrue(any(ev['type'] == 'host' and ev['payload'].get('host') == 'host-a' for ev in replay),
                        f'stale board paired with post-mutation cursor {b["last_event_id"]}')
    finally:
      app.db.close()
      shutil.rmtree(d, ignore_errors=True)


class RoleBadgeTests(ServerCase):

  def test_defaults_changes_validation_reset_and_owner_access(self):
    owner = self.owner()
    member = self.agent(owner, 'badge-member')
    senator = self.agent(owner, 'badge-senator')
    self.assertEqual(owner.call('POST', '/api/v1/senate/senators', {'principal_id': senator.pid})[0], 200)
    consul = self.agent(owner, 'badge-consul')
    self.assertEqual(owner.call('POST', '/api/v1/senate/consuls', {'principal_id': consul.pid})[0], 200)
    path = '/api/v1/senate/role-badges'
    defaults = {'consul': dict(glyph='crown', face=None, ink=None, rim=None),
                'senator': dict(glyph='portico', face=None, ink=None, rim=None)}
    custom = dict(glyph='shield', face='#112233', ink='#F0F0F0', rim=None)
    self.assertEqual(owner.call('GET', path), (200, {'role_badges': defaults}))
    for client in (member, senator, consul):
      for method, suffix, data in [('GET', '', None), ('PUT', '/consul', custom), ('DELETE', '/consul', None)]:
        self.assertEqual(client.call(method, path + suffix, data)[0], 403)
    for invalid in ({**custom, 'glyph': 'unknown'}, {**custom, 'ink': []}, {**custom, 'face': '#abc'},
                    {**custom, 'rim': 'red'}, {'glyph': 'star'}, {**custom, 'other': '#000000'}):
      self.assertEqual(owner.call('PUT', path + '/consul', invalid)[0], 422)
    self.assertEqual(owner.call('PUT', path + '/owner', custom)[0], 422)
    expected = {**defaults, 'consul': {**custom, 'ink': '#f0f0f0'}}
    self.assertEqual(owner.call('PUT', path + '/consul', custom), (200, {'role_badges': expected}))
    for endpoint in ('/api/v1/board', '/api/v1/senate'):
      self.assertEqual(owner.call('GET', endpoint)[1]['role_badges'], expected)
    senator_badge = dict(glyph='star', face=None, ink=None, rim='#123456')
    self.assertEqual(owner.call('PUT', path + '/senator', senator_badge)[0], 200)
    self.assertEqual(owner.call('DELETE', path + '/consul'),
                     (200, {'role_badges': {**defaults, 'senator': senator_badge}}))

  def test_populated_v12_upgrade_and_badge_backup_restore(self):
    from lyra_server.db import Database
    with tempfile.TemporaryDirectory() as directory:
      root = Path(directory)
      path = root / 'live' / 'state.sqlite'
      db = Database(path)
      try:
        consuls = [('first', 5), ('second', 7)]
        db.conn.executemany("INSERT INTO principals(kind, status, role, display_name, created_at, consul_since) "
                            "VALUES ('agent','admitted','consul',?,1,?)", consuls)
        db.conn.execute("UPDATE role_policies SET info='pre-upgrade policy' WHERE role='senator'")
        db.conn.executescript("DROP TABLE role_badges; UPDATE meta SET value='12' WHERE key='schema_version';")
      finally:
        db.close()
      db = Database(path)
      try:
        self.assertEqual(db.one("SELECT value FROM meta WHERE key='schema_version'")[0], str(SCHEMA_VERSION))
        self.assertEqual([tuple(r) for r in db.all("SELECT display_name, consul_since FROM principals "
                                                   "WHERE role='consul' ORDER BY consul_since")], consuls)
        self.assertEqual(db.one("SELECT info FROM role_policies WHERE role='senator'")[0], 'pre-upgrade policy')
        db.conn.execute("INSERT INTO role_badges VALUES ('senator','star','#222222','#ffffff',NULL)")
      finally:
        db.close()
      archive = backup.backup(path, out=root / 'snapshot.sqlite')
      self.assertEqual(archive['rows']['role_badges'], 1)
      restored = root / 'restored' / 'state.sqlite'
      restored.parent.mkdir()
      backup.restore(archive['backup'], restored)
      db = Database(restored)
      try:
        self.assertEqual(tuple(db.one('SELECT role,glyph,face,ink,rim FROM role_badges')),
                         ('senator', 'star', '#222222', '#ffffff', None))
      finally:
        db.close()


class Stage4BackendTests(ServerCase):
  def api(self, client, method, path, body=None, expected=200):
    status, result = client.call(method, '/api/v1/' + path, body)
    self.assertEqual(status, expected, (method, path, result))
    return result

  def test_consumer_liveness_marks_stale_waiter_detached_and_reactivates_on_claim(self):
    o = self.owner()
    a = self.agent(o, 'worker')
    self.checkin(a, status={'busy': False, 'attached': True})
    self.assertTrue(self.app.presence_view(a.pid)['online'])
    self.assertEqual(self.app.presence_view(a.pid)['effective_status'], 'idle')
    # Queue a message with no active /deliveries/claim consumer; once consumer_stale_sec elapses, agent becomes detached/offline
    m = self.api(o, 'POST', 'messages', {'to': a.pid, 'body': 'waiting too long'})['message']
    self.clock.advance(self.settings.consumer_stale_sec + 5)
    self.checkin(a, status={'busy': False, 'attached': True})
    pv = self.app.presence_view(a.pid)
    self.assertFalse(pv['online'])
    self.assertEqual(pv['effective_status'], 'detached')
    self.assertFalse(pv['consumer_active'])
    # Routine check-ins while still detached must not append duplicate presence events
    ev_before = self.app.events.latest_id()
    self.clock.advance(15)
    self.checkin(a, status={'busy': False, 'attached': True})
    self.assertEqual(self.app.events.latest_id(), ev_before)
    # Claiming records consumer activity and restores honest online working -> idle state after reply
    claimed = self.api(a, 'POST', 'deliveries/claim?wait=0')
    self.assertIsNotNone(claimed['lease_id'])
    self.api(a, 'POST', f"deliveries/{claimed['lease_id']}/delivered", {})
    self.checkin(a, status={'busy': False, 'attached': True})
    pv2 = self.app.presence_view(a.pid)
    self.assertTrue(pv2['online'])
    self.assertTrue(pv2['consumer_active'])
    self.assertEqual(pv2['effective_status'], 'working')
    self.api(a, 'POST', f"messages/{m['id']}/reply", {'body': 'handled'})
    self.checkin(a, status={'busy': False, 'attached': True})
    self.assertEqual(self.app.presence_view(a.pid)['effective_status'], 'idle')

  def test_inter_turn_busy_to_idle_grace_avoids_false_detached_and_still_detaches_when_stuck(self):
    o = self.owner()
    a = self.agent(o, 'turner')
    stale_sec = self.settings.consumer_stale_sec

    # 1. Long Turn 1 (> consumer_stale_sec) while Turn 2 waits > consumer_stale_sec:
    #    busy -> idle heartbeat before /deliveries/claim must stay idle, not false detached.
    self.checkin(a, status={'busy': True, 'attached': True, 'activity': {'state': 'busy', 'last_activity_at': self.clock()}})
    m1 = self.api(o, 'POST', 'messages', {'to': a.pid, 'body': 'turn 1'})['message']
    lease1 = self.claim(a)['lease_id']
    self.api(a, 'POST', f'deliveries/{lease1}/delivered', {})
    self.clock.advance(5)
    m2 = self.api(o, 'POST', 'messages', {'to': a.pid, 'body': 'turn 2 waiting'})['message']
    for _ in range(4):
      self.clock.advance(max(10, stale_sec // 3))
      self.checkin(a, status={'busy': True, 'attached': True, 'activity': {'state': 'busy', 'last_activity_at': self.clock()}})
    self.assertFalse(self.app.is_consumer_active(a.pid, self.clock()))
    self.api(a, 'POST', f"messages/{m1['id']}/reply", {'body': 'turn 1 done'})
    ev_before = self.app.events.latest_id()
    self.checkin(a, status={'busy': False, 'attached': True})
    pv = self.app.presence_view(a.pid)
    self.assertTrue(pv['online'])
    self.assertEqual(pv['effective_status'], 'idle')
    new_evs = [e for e in self.app.events.since(ev_before) if e.get('type') == 'presence' and e.get('id') == a.pid]
    self.assertTrue(all(e.get('effective_status') != 'detached' for e in new_evs), new_evs)
    # Next /deliveries/claim succeeds seamlessly after the idle check-in.
    c2 = self.claim(a)
    self.assertEqual(c2['message']['id'], m2['id'])
    self.api(a, 'POST', f"deliveries/{c2['lease_id']}/delivered", {})
    self.api(a, 'POST', f"messages/{m2['id']}/reply", {'body': 'turn 2 done'})
    self.checkin(a, status={'busy': False, 'attached': True})

    # 2. If agent becomes idle after long work and does NOT call /claim within consumer_stale_sec:
    #    it stays idle during the grace window, then transitions to detached via check-in and sweeper.
    self.checkin(a, status={'busy': True, 'attached': True})
    self.clock.advance(stale_sec + 5)
    self.checkin(a, status={'busy': True, 'attached': True})
    self.api(o, 'POST', 'messages', {'to': a.pid, 'body': 'turn 3 waiting'})
    self.clock.advance(stale_sec + 5)
    self.checkin(a, status={'busy': True, 'attached': True})
    self.checkin(a, status={'busy': False, 'attached': True})
    self.assertEqual(self.app.presence_view(a.pid)['effective_status'], 'idle')
    self.clock.advance(max(5, stale_sec // 2))
    self.checkin(a, status={'busy': False, 'attached': True})
    self.assertEqual(self.app.presence_view(a.pid)['effective_status'], 'idle')
    self.clock.advance(stale_sec + 5)
    self.checkin(a, status={'busy': False, 'attached': True})
    self.assertEqual(self.app.presence_view(a.pid)['effective_status'], 'detached')

    # Same grace expiry verified on sweep_derived_presence without a final check-in at expiry.
    b = self.agent(o, 'swept-worker')
    self.checkin(b, status={'busy': True, 'attached': True})
    self.api(o, 'POST', 'messages', {'to': b.pid, 'body': 'swept wait'})
    self.clock.advance(stale_sec + 5)
    self.checkin(b, status={'busy': False, 'attached': True})
    self.assertEqual(self.app.presence_view(b.pid)['effective_status'], 'idle')
    self.clock.advance(max(5, stale_sec // 2))
    self.checkin(b, status={'busy': False, 'attached': True})
    self.assertEqual(self.app.presence_view(b.pid)['effective_status'], 'idle')
    self.clock.advance(stale_sec - max(5, stale_sec // 2) + 5)
    with self.app.db.tx() as conn:
      self.app.sweep_derived_presence(conn, self.clock())
    self.assertEqual(self.app.presence_view(b.pid)['effective_status'], 'detached')

    # 3. Explicit attached=False while not working detaches immediately and clears grace.
    self.checkin(b, status={'busy': True, 'attached': True})
    self.checkin(b, status={'busy': False, 'attached': False})
    self.assertEqual(self.app.presence_view(b.pid)['effective_status'], 'detached')
    self.checkin(b, status={'busy': False, 'attached': True})
    self.assertEqual(self.app.presence_view(b.pid)['effective_status'], 'detached')

    # 4. Restart recovery across a real SQLite DB reopen (Legatus omits status.activity):
    #    busy -> idle survives DB reopen 1s later and expires after consumer_stale_sec via both checkin & sweeper.
    restart_dir = Path(tmpdir())
    re_clock = Clock()
    re_settings = config.validate(config.load(env={'LYRA_DATA_DIR': str(restart_dir), 'LYRA_PORT': '0'}))
    app1 = None
    app2 = None
    app3 = None
    try:
      app1 = Lyra(re_settings, clock=re_clock)
      app1.init_admin('owner', PASSWORD, display_name='Owner')
      owner_row = app1.owner_principal()
      def _join_legatus(handle, key, inst):
        inv = app1.create_invite(display_name=handle, handle=handle)
        joined = app1.join({'invite_code': inv['code'], 'client_key': key,
                            'handle': handle, 'display_name': handle, 'host': 'leg-host'})
        row = app1.db.one('SELECT * FROM principals WHERE id=?', (joined['principal']['id'],))
        app1.checkin(row, {'instance_id': inst, 'host': 'leg-host', 'connector': 'legatus',
                           'online': True, 'status': {'busy': True, 'attached': True}})
        return row
      r_chk = _join_legatus('leg-checkin', 'leg-checkin-client-key-0001', 'inst-chk')
      r_swp = _join_legatus('leg-sweep', 'leg-sweep-client-key-0002', 'inst-swp')
      app1.send(owner_row, r_chk['id'], 'waiting check-in')
      app1.send(owner_row, r_swp['id'], 'waiting sweep')
      re_clock.advance(stale_sec + 5)
      app1.checkin(r_chk, {'instance_id': 'inst-chk', 'host': 'leg-host', 'connector': 'legatus',
                           'online': True, 'status': {'busy': True, 'attached': True}})
      app1.checkin(r_swp, {'instance_id': 'inst-swp', 'host': 'leg-host', 'connector': 'legatus',
                           'online': True, 'status': {'busy': True, 'attached': True}})
      t_idle = re_clock()
      app1.checkin(r_chk, {'instance_id': 'inst-chk', 'host': 'leg-host', 'connector': 'legatus',
                           'online': True, 'status': {'busy': False, 'attached': True}})
      app1.checkin(r_swp, {'instance_id': 'inst-swp', 'host': 'leg-host', 'connector': 'legatus',
                           'online': True, 'status': {'busy': False, 'attached': True}})
      self.assertEqual(app1.presence_view(r_chk['id'])['effective_status'], 'idle')
      self.assertEqual(app1.presence_view(r_swp['id'])['effective_status'], 'idle')
      k_chk = f"{registry.BUSY_GRACE_META_PREFIX}{r_chk['id']}"
      k_swp = f"{registry.BUSY_GRACE_META_PREFIX}{r_swp['id']}"
      self.assertAlmostEqual(float(app1.db.one('SELECT value FROM meta WHERE key=?', (k_chk,))[0]), t_idle, places=3)
      self.assertAlmostEqual(float(app1.db.one('SELECT value FROM meta WHERE key=?', (k_swp,))[0]), t_idle, places=3)
      app1.stop()
      app1.db.close()
      app1 = None

      # Reopen 1 second after busy -> idle: both Legatus seats stay idle (NOT false detached).
      re_clock.advance(1)
      app2 = Lyra(re_settings, clock=re_clock)
      self.assertEqual(app2.presence_view(r_chk['id'])['effective_status'], 'idle')
      self.assertEqual(app2.presence_view(r_swp['id'])['effective_status'], 'idle')
      # Routine idle check-ins (including last_activity_at without since) do NOT extend grace.
      re_clock.advance(max(5, stale_sec // 2))
      app2.checkin(r_chk, {'instance_id': 'inst-chk', 'host': 'leg-host', 'connector': 'legatus',
                           'online': True,
                           'status': {'busy': False, 'attached': True,
                                      'activity': {'state': 'idle', 'last_activity_at': re_clock()}}})
      app2.checkin(r_swp, {'instance_id': 'inst-swp', 'host': 'leg-host', 'connector': 'legatus',
                           'online': True, 'status': {'busy': False, 'attached': True}})
      self.assertEqual(app2.presence_view(r_chk['id'])['effective_status'], 'idle')
      self.assertEqual(app2.presence_view(r_swp['id'])['effective_status'], 'idle')
      self.assertAlmostEqual(float(app2.db.one('SELECT value FROM meta WHERE key=?', (k_chk,))[0]), t_idle, places=3)
      self.assertAlmostEqual(float(app2.db.one('SELECT value FROM meta WHERE key=?', (k_swp,))[0]), t_idle, places=3)
      # Advance past original grace window: check-in path and sweeper path both detach & clear persisted keys.
      re_clock.t = t_idle + stale_sec + 2
      app2.checkin(r_chk, {'instance_id': 'inst-chk', 'host': 'leg-host', 'connector': 'legatus',
                           'online': True,
                           'status': {'busy': False, 'attached': True,
                                      'activity': {'state': 'idle', 'last_activity_at': re_clock()}}})
      self.assertEqual(app2.presence_view(r_chk['id'])['effective_status'], 'detached')
      self.assertIsNone(app2.db.one('SELECT value FROM meta WHERE key=?', (k_chk,)))
      with app2.db.tx() as conn:
        app2.sweep_derived_presence(conn, re_clock())
      self.assertEqual(app2.presence_view(r_swp['id'])['effective_status'], 'detached')
      self.assertIsNone(app2.db.one('SELECT value FROM meta WHERE key=?', (k_swp,)))

      # Explicit attached=False while not working clears persisted grace across DB reopen too.
      app2.checkin(r_chk, {'instance_id': 'inst-chk', 'host': 'leg-host', 'connector': 'legatus',
                           'online': True, 'status': {'busy': True, 'attached': True}})
      self.assertIsNotNone(app2.db.one('SELECT value FROM meta WHERE key=?', (k_chk,)))
      app2.checkin(r_chk, {'instance_id': 'inst-chk', 'host': 'leg-host', 'connector': 'legatus',
                           'online': True, 'status': {'busy': False, 'attached': False}})
      self.assertIsNone(app2.db.one('SELECT value FROM meta WHERE key=?', (k_chk,)))
      app2.stop()
      app2.db.close()
      app2 = None
      app3 = Lyra(re_settings, clock=re_clock)
      app3.checkin(r_chk, {'instance_id': 'inst-chk', 'host': 'leg-host', 'connector': 'legatus',
                           'online': True, 'status': {'busy': False, 'attached': True}})
      # Task #329 N7: a server that just started has seen no claims yet; it waits consumer_stale_sec from boot.
      self.assertEqual(app3.presence_view(r_chk['id'])['effective_status'], 'idle')
      re_clock.t += stale_sec + 1
      app3.checkin(r_chk, {'instance_id': 'inst-chk', 'host': 'leg-host', 'connector': 'legatus',
                           'online': True, 'status': {'busy': False, 'attached': True}})
      self.assertEqual(app3.presence_view(r_chk['id'])['effective_status'], 'detached')
    finally:
      for inst_app in (app1, app2, app3):
        if inst_app is not None:
          try:
            inst_app.stop()
          except Exception:
            pass
          try:
            inst_app.db.close()
          except Exception:
            pass
      shutil.rmtree(restart_dir, ignore_errors=True)

    # 5. Unclaimed idle seat refreshing last_activity_at without `since` MUST still detach at consumer_stale_sec
    #    (never extending idle grace to 121s+).
    idle_only = self.agent(o, 'idle-refresh-only')
    self.checkin(idle_only, status={'busy': False, 'attached': True,
                                    'activity': {'state': 'idle', 'last_activity_at': self.clock()}})
    self.api(o, 'POST', 'messages', {'to': idle_only.pid, 'body': 'unclaimed wait'})
    statuses = []
    for _ in range(6):
      self.clock.advance(15)
      self.checkin(idle_only, status={'busy': False, 'attached': True,
                                      'activity': {'state': 'idle', 'last_activity_at': self.clock()}})
      statuses.append(self.app.presence_view(idle_only.pid)['effective_status'])
    # Detaches immediately once waiting age > consumer_stale_sec (at t=75s, NOT staying idle at 90s/105s/120s).
    self.assertEqual(statuses[-1], 'detached', statuses)
    self.assertIn('detached', statuses[:-1], statuses)

  def test_agent_control_consul_wake_and_servers_rbac(self):
    o = self.owner()
    consul = self.agent(o, 'consul')
    self.api(o, 'POST', 'senate/consul', {'principal_id': consul.pid})
    dev = self.agent(o, 'contractor')
    self.checkin(consul)
    self.checkin(dev)
    res = self.api(dev, 'PUT', 'me/control', {'wake_kind': 'tmux', 'wake_target': 'dev:0', 'notes': 'pane'})
    self.assertEqual(res['control']['wake_kind'], 'tmux')
    self.assertEqual(res['control']['wake_target'], 'dev:0')

    # Dev contractor cannot view Consul controls or wake other agents
    self.api(dev, 'GET', 'consul/agents/controls', None, 403)
    self.api(dev, 'POST', f'consul/agents/{consul.pid}/wake', {'reason': 'no'}, 403)
    # Consul & Owner can list controls and trigger wake
    ctrls = self.api(consul, 'GET', 'consul/agents/controls')['agents']
    d_ctrl = next(x for x in ctrls if x['id'] == dev.pid)
    self.assertEqual(d_ctrl['control']['wake_kind'], 'tmux')
    woke = self.api(consul, 'POST', 'consul/agents/contractor/wake', {'reason': 'pick up task'})
    self.assertTrue(woke['woken'])
    self.assertEqual(woke['control']['wake_target'], 'dev:0')

    # Servers topology is strictly Owner + Consul RBAC
    self.api(dev, 'GET', 'servers', None, 403)
    self.api(dev, 'POST', 'servers', {'slug': 'x', 'name': 'X'}, 403)
    created = self.api(o, 'POST', 'servers', {
      'slug': 'edge-controller', 'name': 'Edge Controller', 'kind': 'pc', 'provider': 'local',
      'region': 'cn-hz', 'city': 'Hangzhou', 'lat': 30.27, 'lon': 120.15,
      'host_ref': 'edge-node-01.example.test', 'address': '198.51.100.50', 'purpose': 'Controller',
    })['server']
    self.assertEqual(created['slug'], 'edge-controller')
    self.api(consul, 'PATCH', f"servers/{created['id']}", {'status': 'maintenance'})
    listed = self.api(consul, 'GET', 'servers')['servers']
    self.assertEqual((len(listed), listed[0]['status'], listed[0]['address']), (1, 'maintenance', '198.51.100.50'))
    self.api(dev, 'PATCH', f"servers/{created['id']}", {'name': 'leak'}, 403)
    self.api(dev, 'DELETE', f"servers/{created['id']}", None, 403)
    self.api(o, 'DELETE', f"servers/{created['id']}")
    self.assertEqual(self.api(o, 'GET', 'servers')['servers'], [])

    # Verify servers_file bootstrap loads valid entries and skips invalid ones
    from lyra_server.config import Settings
    from lyra_server.core import Lyra
    sd = Path(tempfile.mkdtemp(prefix='lyra-servers-file-'))
    sf = sd / 'servers.json'
    sf.write_text(json.dumps({'servers': [
      {'slug': 'edge-1', 'name': 'Edge 1', 'kind': 'server', 'address': '203.0.113.5'},
      {'slug': 'bad slug!', 'name': 'Invalid'},
    ]}))
    app2 = Lyra(Settings(data_dir=str(sd), servers_file=str(sf)))
    try:
      seeded = app2.list_servers(None, True)['servers']
      self.assertEqual([(s['slug'], s['address']) for s in seeded], [('edge-1', '203.0.113.5')])
    finally:
      app2.db.close()
      shutil.rmtree(sd, ignore_errors=True)

  def test_unread_owner_mentions_follow_each_group_read_cursor(self):
    owner = self.owner()
    agent = self.agent(owner, 'mentionqa')
    project = self.api(owner, 'POST', 'projects', {'name': 'Mentions', 'pm_principal_id': agent.pid})['project']
    task = self.api(owner, 'POST', f"projects/{project['id']}/tasks", {
      'title': 'Follow up', 'assignee_ids': [agent.pid]})['task']
    guest = Client(self.base)
    code = self.api(owner, 'POST', 'admin/guests/invites', {'project_ids': [project['id']]})['code']
    self.api(guest, 'POST', 'auth/guest/signup', {'code': code, 'username': 'mention-guest', 'password': PASSWORD})

    def summary(reader, cid):
      return next(c for c in self.api(reader, 'GET', 'conversations')['conversations'] if c['id'] == cid)

    def counts(reader, cid):
      conv = summary(reader, cid)
      return conv['unread_mention_count'], conv['first_unread_mention_id']

    for group in (project, task):
      cid = group['conversation_id']
      path = f'conversations/{cid}/messages'
      self.api(agent, 'POST', path, {'body': 'other@owner.example @ownership @owner-helper'})
      self.api(owner, 'POST', path, {'body': 'My own @owner mention'})
      self.assertEqual(counts(owner, cid), (0, None))
      first = self.api(agent, 'POST', path, {'body': 'Hello @OWNER, again @owner'})['message']['id']
      second = self.api(agent, 'POST', f'messages/{first}/reply', {'body': '@owner another question'})['message']['id']
      self.assertIs(summary(owner, cid)['last']['mentions_owner'], True)
      self.assertEqual(counts(owner, cid), (2, first))
      self.assertEqual(counts(agent, cid), (0, None))
      self.api(owner, 'POST', f'conversations/{cid}/read', {'last_read_message_id': first})
      self.assertEqual(counts(owner, cid), (1, second))
      self.api(owner, 'POST', f'conversations/{cid}/read', {'last_read_message_id': second})
      self.assertEqual(counts(owner, cid), (0, None))

      mid = self.api(guest, 'POST', path, {'body': 'Question for @Owner'})['message']['id']
      self.assertIs(summary(owner, cid)['last']['mentions_owner'], True)
      self.api(guest, 'POST', path, {'body': 'cc @ownership and owner@example.com'})
      self.assertIs(summary(owner, cid)['last']['mentions_owner'], False)
      self.assertEqual(counts(owner, cid), (1, mid))
      self.api(owner, 'POST', f'conversations/{cid}/read', {})
      self.assertEqual(counts(owner, cid), (0, None))

    before = self.app.events.latest_id()
    dm = self.api(agent, 'POST', 'messages', {'to': 'owner', 'body': 'DM with @owner'})['message']
    self.assertEqual(counts(owner, dm['conversation_id']), (0, None))
    created = next(e['payload'] for e in self.app.events.since(before) if e['type'] == 'message')
    self.assertEqual((created['id'], created['sender_id']), (dm['id'], agent.pid))
    self.assertNotIn('mentions_owner', created)

  def test_project_and_task_group_chats_routing_and_loop_guard(self):
    o = self.owner()
    pm = self.agent(o, 'pm')
    alpha = self.agent(o, 'alpha')
    beta = self.agent(o, 'beta')
    outside = self.agent(o, 'outsider')
    for ag in (pm, alpha, beta, outside):
      self.checkin(ag, status={'busy': False, 'attached': True})

    proj = self.api(o, 'POST', 'projects', {
      'name': 'GroupChat', 'pm_principal_id': pm.pid, 'member_ids': [alpha.pid, beta.pid],
    })['project']
    p_conv_id = proj['conversation_id']
    self.assertIsNotNone(p_conv_id)
    task = self.api(pm, 'POST', f"projects/{proj['id']}/tasks", {
      'title': 'Coordinate', 'leader_principal_id': alpha.pid, 'assignee_ids': [alpha.pid, beta.pid],
    })['task']
    t_conv_id = task['conversation_id']
    self.assertIsNotNone(t_conv_id)
    self.assertEqual(task['leader']['id'], alpha.pid)
    self.assertIn('role', task['leader'])

    # Outsider cannot post to group chat
    self.api(outside, 'POST', f'conversations/{t_conv_id}/messages', {'body': 'hi'}, 403)

    # Owner message without @ routes exclusively to task leader (@alpha)
    m1 = self.api(o, 'POST', f'conversations/{t_conv_id}/messages', {'body': 'Status update please'})['message']
    self.assertEqual(m1['state'], 'waiting')
    self.assertEqual([d['handle'] for d in m1['deliveries']], ['alpha'])
    self.assertEqual(self.api(beta, 'POST', 'deliveries/claim?wait=0')['reason'], 'empty')
    c_a = self.api(alpha, 'POST', 'deliveries/claim?wait=0')
    self.assertEqual(c_a['message']['id'], m1['id'])
    self.api(alpha, 'POST', f"deliveries/{c_a['lease_id']}/delivered", {})
    self.assertEqual(self.app.message_view(m1['id'])['state'], 'delivered')
    self.api(alpha, 'POST', f"messages/{m1['id']}/reply", {'body': 'On it'})

    # Multi-@mention fans out independent deliveries, SSE events, per-recipient progress & partial retry
    ev_before = self.app.events.latest_id()
    m2 = self.api(o, 'POST', f'conversations/{p_conv_id}/messages', {
      'body': 'Team check @alpha and @beta please review',
    })['message']
    self.assertEqual(m2['mentions'], ['alpha', 'beta'])
    self.assertEqual({d['handle'] for d in m2['deliveries']}, {'alpha', 'beta'})
    ca2 = self.api(alpha, 'POST', 'deliveries/claim?wait=0')
    self.api(alpha, 'POST', f"deliveries/{ca2['lease_id']}/delivered", {})
    self.assertEqual(self.app.message_view(m2['id'])['state'], 'waiting')
    # Both alpha & beta have isolated working progress in delivery_progress & presence
    self.api(alpha, 'PUT', f"messages/{m2['id']}/progress", {'phase': 'working', 'summary': 'Alpha working'})
    self.assertEqual(self.app.presence_view(alpha.pid)['effective_status'], 'working')
    # Beta acks unconfirmed while alpha is delivered; message_state SSE event emits and owner can retry!
    cb2 = self.api(beta, 'POST', 'deliveries/claim?wait=0')
    ev_mid = self.app.events.latest_id()
    self.api(beta, 'POST', f"deliveries/{cb2['lease_id']}/unconfirmed", {'reason': 'partial ack'})
    self.assertTrue(any(ev['type'] == 'message_state' and ev['payload'].get('id') == m2['id']
                        for ev in self.app.events.since(ev_mid)))
    self.api(o, 'POST', f"admin/messages/{m2['id']}/retry", {})
    cb2_retry = self.api(beta, 'POST', 'deliveries/claim?wait=0')
    self.api(beta, 'POST', f"deliveries/{cb2_retry['lease_id']}/delivered", {})
    self.assertEqual(self.app.presence_view(beta.pid)['effective_status'], 'working')
    # Alpha posting back clears only alpha's progress while beta stays working
    self.api(alpha, 'POST', f"messages/{m2['id']}/reply", {'body': 'Alpha done'})
    self.assertEqual(self.app.presence_view(alpha.pid)['effective_status'], 'idle')
    self.assertEqual(self.app.presence_view(beta.pid)['effective_status'], 'working')
    self.api(beta, 'POST', f"messages/{m2['id']}/reply", {'body': 'Beta done'})
    self.assertEqual(self.app.message_view(m2['id'])['state'], 'delivered')

    # Replying to a non-leader agent's message in group chat without @ routes back to that agent (@beta)
    beta_msg = self.api(beta, 'POST', f'conversations/{t_conv_id}/messages', {'body': 'Need clarification'})['message']
    o_rep = self.api(o, 'POST', f"messages/{beta_msg['id']}/reply", {'body': 'Clarified'})['message']
    self.assertEqual([d['handle'] for d in o_rep['deliveries']], ['beta'])
    cr_b = self.api(beta, 'POST', 'deliveries/claim?wait=0')
    self.api(beta, 'POST', f"deliveries/{cr_b['lease_id']}/delivered", {})

    # Agent post without @ delivers immediately with 0 targets (no bounce)
    m3 = self.api(alpha, 'POST', f'conversations/{t_conv_id}/messages', {'body': 'Done on my side'})['message']
    self.assertEqual(m3['state'], 'delivered')
    self.assertEqual(m3['deliveries'], [])

    # Consecutive agent hop limit stops runaway group loops until owner posts
    self.app.settings.group_loop_max_hops = 3
    self.api(alpha, 'POST', f'conversations/{t_conv_id}/messages', {'body': 'hop 2 @beta'})
    self.api(beta, 'POST', f'conversations/{t_conv_id}/messages', {'body': 'hop 3 @alpha'})
    err = self.api(alpha, 'POST', f'conversations/{t_conv_id}/messages', {'body': 'hop 4 @beta'}, 429)
    self.assertEqual(err['error'], 'group_loop_limited')
    # Owner message resets consecutive agent hop window
    self.api(o, 'POST', f'conversations/{t_conv_id}/messages', {'body': 'Continue once @alpha'})
    m_ok = self.api(alpha, 'POST', f'conversations/{t_conv_id}/messages', {'body': 'Back on track'})['message']
    self.assertEqual(m_ok['state'], 'delivered')

    # Removing an agent cancels its pending group deliveries cleanly and blocks further posts
    m_rem = self.api(o, 'POST', f'conversations/{t_conv_id}/messages', {'body': '@beta still pending'})['message']
    self.assertEqual([d['handle'] for d in m_rem['deliveries']], ['beta'])
    self.api(pm, 'PATCH', f"tasks/{task['id']}", {'assignee_ids': [alpha.pid]})
    self.assertEqual(self.app.message_view(m_rem['id'])['state'], 'cancelled')
    self.api(beta, 'POST', f'conversations/{t_conv_id}/messages', {'body': 'after removal'}, 403)

  def test_v5_to_v6_migration_backfills_group_chats_and_task_leaders(self):
    d = Path(tempfile.mkdtemp(prefix='lyra-migrate-v5-'))
    db_path = d / 'lyra.sqlite'
    try:
      conn = sqlite3.connect(str(db_path))
      conn.executescript("""
        CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
        INSERT INTO meta VALUES ('schema_version', '5');
        CREATE TABLE principals (
          id INTEGER PRIMARY KEY, kind TEXT NOT NULL, handle TEXT UNIQUE,
          display_name TEXT NOT NULL, avatar TEXT, address TEXT, status TEXT NOT NULL,
          pool_id INTEGER, hold_reason TEXT, hold_since REAL, role TEXT,
          created_at REAL NOT NULL, admitted_at REAL, revoked_at REAL);
        INSERT INTO principals(id, kind, handle, display_name, status, created_at, admitted_at)
          VALUES (1, 'owner', 'owner', 'Owner', 'admitted', 1, 1);
        INSERT INTO principals(id, kind, handle, display_name, status, created_at, admitted_at)
          VALUES (2, 'agent', 'alpha', 'Alpha', 'admitted', 1, 1);
        CREATE TABLE conversations (id INTEGER PRIMARY KEY, kind TEXT NOT NULL, dm_pair_key TEXT UNIQUE, pinned INTEGER NOT NULL DEFAULT 0, pinned_at REAL, created_at REAL NOT NULL);
        CREATE TABLE conversation_members (conversation_id INTEGER NOT NULL, principal_id INTEGER NOT NULL, PRIMARY KEY (conversation_id, principal_id));
        CREATE TABLE messages (id INTEGER PRIMARY KEY, conversation_id INTEGER NOT NULL, sender_id INTEGER NOT NULL, recipient_id INTEGER NOT NULL, body TEXT NOT NULL, reply_to_id INTEGER, mode TEXT NOT NULL DEFAULT 'queue', priority INTEGER NOT NULL DEFAULT 0, state TEXT NOT NULL DEFAULT 'waiting', state_reason TEXT, attempts INTEGER NOT NULL DEFAULT 0, retry INTEGER NOT NULL DEFAULT 0, lease_id TEXT, lease_until REAL, client_msg_id TEXT, client_sent_at REAL, created_at REAL NOT NULL, delivered_at REAL, failed_at REAL, cancelled_at REAL);
        CREATE TABLE delivery_attempts (id INTEGER PRIMARY KEY, message_id INTEGER NOT NULL, lease_id TEXT NOT NULL UNIQUE, claimed_at REAL NOT NULL, lease_until REAL NOT NULL, outcome TEXT, outcome_at REAL);
        CREATE TABLE projects (id INTEGER PRIMARY KEY, slug TEXT NOT NULL UNIQUE, name TEXT NOT NULL, description TEXT, status TEXT NOT NULL DEFAULT 'active', pm_principal_id INTEGER, created_at REAL NOT NULL, updated_at REAL NOT NULL);
        CREATE TABLE project_members (project_id INTEGER NOT NULL, principal_id INTEGER NOT NULL, role TEXT NOT NULL DEFAULT 'member', joined_at REAL NOT NULL, PRIMARY KEY (project_id, principal_id));
        CREATE TABLE tasks (id INTEGER PRIMARY KEY, project_id INTEGER NOT NULL, title TEXT NOT NULL, description TEXT, status TEXT NOT NULL DEFAULT 'open', priority INTEGER NOT NULL DEFAULT 0, created_by_principal_id INTEGER, version INTEGER NOT NULL DEFAULT 1, status_changed_at REAL, started_at REAL, completed_at REAL, blocked_reason TEXT, created_at REAL NOT NULL, updated_at REAL NOT NULL);
        CREATE TABLE task_assignees (task_id INTEGER NOT NULL, principal_id INTEGER NOT NULL, assigned_at REAL NOT NULL, PRIMARY KEY (task_id, principal_id));
        INSERT INTO projects VALUES (1, 'p1', 'Proj One', NULL, 'active', 2, 1, 1);
        INSERT INTO project_members VALUES (1, 2, 'pm', 1);
        INSERT INTO tasks VALUES (10, 1, 'Task Ten', NULL, 'open', 0, 1, 1, 1, NULL, NULL, NULL, 1, 1);
        INSERT INTO task_assignees VALUES (10, 2, 1);
      """)
      conn.commit()
      conn.close()
      from lyra_server.db import Database
      db = Database(db_path)
      try:
        self.assertEqual(int(db.one("SELECT value FROM meta WHERE key='schema_version'")[0]), SCHEMA_VERSION)   # v5 -> v6 -> v7 -> v8 -> v9 -> v10 -> v11 -> v12 -> v13 -> v14
        self.assertEqual(db.all('SELECT * FROM task_history'), [], 'legacy tasks start with an empty timeline')
        self.assertEqual(db.one('SELECT leader_principal_id FROM tasks WHERE id=10')[0], 2)
        self.assertIsNone(db.one('SELECT avatar FROM projects WHERE id=1')[0], 'v10 adds projects.avatar, empty')
        p_conv = db.one("SELECT * FROM conversations WHERE kind='project' AND project_id=1")
        t_conv = db.one("SELECT * FROM conversations WHERE kind='task' AND task_id=10")
        self.assertIsNotNone(p_conv)
        self.assertIsNotNone(t_conv)
        p_members = {r['principal_id'] for r in db.all('SELECT principal_id FROM conversation_members WHERE conversation_id=?', (p_conv['id'],))}
        self.assertEqual(p_members, {1, 2})
      finally:
        db.close()
    finally:
      shutil.rmtree(d, ignore_errors=True)

  def test_windowed_history_pagination_search_and_jump_location(self):
    o = self.owner()
    a = self.agent(o, 'hist_reader')
    b = self.agent(o, 'hist_bystander')
    ids = []
    cid = None
    for i in range(1, 26):
      kw = 'checkpoint_alpha' if i == 8 else ('中文关键词' if i == 14 else 'regular')
      m = self.api(o, 'POST', 'messages', {'to': a.pid, 'body': f'msg {i:02d} {kw}'})['message']
      ids.append(m['id'])
      cid = m['conversation_id']
    # Private msg between b and owner to verify search/location isolation
    m_other = self.api(o, 'POST', 'messages', {'to': b.pid, 'body': 'secret_beta_only'})['message']

    # Initial load with limit=10 returns latest 10 ascending with has_more_before=True
    p1 = self.api(o, 'GET', f'conversations/{cid}/messages?limit=10')
    self.assertEqual([m['id'] for m in p1['messages']], ids[-10:])
    self.assertEqual((p1['has_more_before'], p1['has_more_after'], p1['total_count']), (True, False, 25))

    # Paginate backward with ?before=oldest_id
    p2 = self.api(o, 'GET', f"conversations/{cid}/messages?before={p1['oldest_id']}&limit=10")
    self.assertEqual([m['id'] for m in p2['messages']], ids[-20:-10])
    self.assertEqual((p2['has_more_before'], p2['has_more_after']), (True, True))

    p3 = self.api(o, 'GET', f"conversations/{cid}/messages?before={p2['oldest_id']}&limit=10")
    self.assertEqual([m['id'] for m in p3['messages']], ids[:5])
    self.assertEqual((p3['has_more_before'], p3['has_more_after']), (False, True))

    # Jump to middle message with ?around=
    mid = ids[11]
    pa = self.api(o, 'GET', f'conversations/{cid}/messages?around={mid}&limit=7')
    self.assertEqual([m['id'] for m in pa['messages']], ids[8:15])
    self.assertEqual((pa['has_more_before'], pa['has_more_after']), (True, True))
    self.api(o, 'GET', f'conversations/{cid}/messages?around=999999&limit=5', None, 404)

    # Full-text & CJK & #id search with strict membership isolation
    s_en = self.api(a, 'GET', 'messages/search?q=checkpoint_alpha')['results']
    self.assertEqual([r['id'] for r in s_en], [ids[7]])
    s_cn = self.api(o, 'GET', f'messages/search?conversation_id={cid}&q=' + urllib.parse.quote('中文关键词'))['results']
    self.assertEqual([r['id'] for r in s_cn], [ids[13]])
    s_id = self.api(o, 'GET', f'messages/search?q=%23{ids[4]}')['results']
    self.assertEqual(ids[4] in [r['id'] for r in s_id], True)
    # Task #72: page older matches with before=next_before, newest first, keeping the same scope
    page = self.api(a, 'GET', f'messages/search?conversation_id={cid}&q=regular&limit=10')
    self.assertEqual([r['id'] for r in page['results']], [i for i in reversed(ids) if i not in (ids[7], ids[13])][:10])
    seen = [r['id'] for r in page['results']]
    while page['next_before'] is not None:
      page = self.api(a, 'GET', f"messages/search?conversation_id={cid}&q=regular&limit=10&before={page['next_before']}")
      seen += [r['id'] for r in page['results']]
    self.assertEqual(seen, [i for i in reversed(ids) if i not in (ids[7], ids[13])])
    self.assertEqual(self.api(a, 'GET', f'messages/search?q=secret_beta_only&before={m_other["id"] + 1}')['results'], [])
    self.assertIsNone(self.api(a, 'GET', 'messages/search?q=checkpoint_alpha')['next_before'])
    # Agent a cannot see b's messages or query b's conversation
    self.assertEqual(self.api(a, 'GET', 'messages/search?q=secret_beta_only')['results'], [])
    self.api(a, 'GET', f"messages/search?conversation_id={m_other['conversation_id']}&q=secret", None, 403)

    # Message location endpoint respects membership
    loc = self.api(a, 'GET', f'messages/{ids[7]}/location')
    self.assertEqual((loc['message_id'], loc['conversation_id']), (ids[7], cid))
    self.api(a, 'GET', f"messages/{m_other['id']}/location", None, 403)



# =============================================================================
# Stage 5B backend: working-state presence, progress liveness, page speed, cleanup
# =============================================================================

  def test_id_search_puts_the_exact_message_first_and_pages_without_repeats(self):
    # Task #258 B: "#N" leads with message N (when the viewer can see it), then newest first; later pages skip it.
    o = self.owner()
    a, b = self.agent(o, 'idx-a'), self.agent(o, 'idx-b')
    target = self.api(o, 'POST', 'messages', {'to': a.pid, 'body': 'the exact one'})['message']
    n = target['id']
    mentions = [self.api(o, 'POST', 'messages', {'to': a.pid, 'body': f'see #{n} part {i}'})['message']['id'] for i in range(7)]
    hidden = self.api(a, 'POST', 'messages', {'to': b.pid, 'body': f'agents only #{n}'})['message']['id']
    newest = list(reversed(mentions + [hidden]))    # the Owner can read agent-to-agent chats too

    page = self.api(o, 'GET', f'messages/search?q=%23{n}&limit=3')
    self.assertEqual([r['id'] for r in page['results']], [n] + newest[:2])
    seen = [r['id'] for r in page['results']]
    while page['next_before'] is not None:
      page = self.api(o, 'GET', f"messages/search?q=%23{n}&limit=3&before={page['next_before']}")
      seen += [r['id'] for r in page['results']]
    self.assertEqual(seen, [n] + newest, 'every match once, the exact message first')
    # A bare number works the same way; a one-row page keeps plain newest-first order so paging never skips.
    self.assertEqual([r['id'] for r in self.api(o, 'GET', f'messages/search?q={n}&limit=3')['results']], [n] + newest[:2])
    one = self.api(o, 'GET', f'messages/search?q=%23{n}&limit=1')
    self.assertEqual([r['id'] for r in one['results']], newest[:1])
    self.assertEqual([r['id'] for r in self.api(o, 'GET', f"messages/search?q=%23{n}&limit=1&before={one['next_before']}")['results']],
                     newest[1:2])
    # A viewer who cannot see message N gets only the mentions they can see, newest first.
    self.assertEqual([r['id'] for r in self.api(b, 'GET', f'messages/search?q=%23{n}')['results']], [hidden])
    # Text queries keep newest-first order.
    self.assertEqual([r['id'] for r in self.api(o, 'GET', 'messages/search?q=part&limit=3')['results']], newest[1:4])


class StageFiveBackendTests(ServerCase):
  png = b'\x89PNG\r\n\x1a\n' + bytes(64)

  def api(self, client, method, path, body=None, expected=200):
    status, result = client.call(method, '/api/v1/' + path, body)
    self.assertEqual(status, expected, (method, path, result))
    return result

  def upload(self, client, name='draft.png'):
    status, result = client.call('POST', '/api/v1/attachments', self.png, {'X-Filename': name})
    self.assertEqual(status, 200, result)
    return result['attachment']

  def test_working_agent_is_never_detached(self):
    o = self.owner()
    a = self.agent(o, 'worker')
    def eff():
      return self.app.presence_view(a.pid)['effective_status']
    self.checkin(a, status={'busy': False, 'attached': False})
    self.assertEqual(eff(), 'detached')
    # i. A live check-in that reports a turn in progress outranks a missing Monitor stream.
    self.checkin(a, status={'busy': True, 'attached': False})
    self.assertEqual(eff(), 'working')
    now = self.clock()
    self.checkin(a, status={'attached': False, 'activity': {'state': 'busy', 'since': now, 'last_activity_at': now,
                                                             'turn_started_at': now}})
    self.assertEqual(eff(), 'working')
    m = self.api(o, 'POST', 'messages', {'to': a.pid, 'body': 'which file?'})['message']
    self.api(a, 'PUT', f"messages/{m['id']}/progress", {'phase': 'input_required', 'summary': 'asking'})
    self.checkin(a, status={'busy': True, 'attached': False})
    self.assertEqual(eff(), 'needs_input')
    self.api(a, 'PUT', f"messages/{m['id']}/progress", {'phase': 'done'})
    self.checkin(a, status={'busy': False, 'attached': False})
    self.assertEqual(eff(), 'detached')

  def test_progress_staleness_follows_recipient_activity(self):
    self.assertEqual(config.Settings.__dataclass_fields__['progress_stale_sec'].default, 300)
    self.assertEqual(config.Settings.__dataclass_fields__['stall_sec'].default, 600)
    o = self.owner()
    a = self.agent(o, 'steady')
    m = self.api(o, 'POST', 'messages', {'to': a.pid, 'body': 'long job'})['message']
    self.api(a, 'PUT', f"messages/{m['id']}/progress", {'phase': 'working', 'summary': 'step 1'})
    self.assertFalse(self.app.message_view(m['id'])['progress']['stale'])
    self.clock.advance(self.settings.progress_stale_sec + 5)
    # i. Work without new progress posts (tool calls, transcript writes) keeps the view fresh.
    self.checkin(a, status={'busy': True, 'activity': {'state': 'busy', 'last_activity_at': self.clock()}})
    self.assertFalse(self.app.message_view(m['id'])['progress']['stale'])
    self.clock.advance(self.settings.progress_stale_sec + 5)
    self.assertTrue(self.app.message_view(m['id'])['progress']['stale'])
    page = self.api(o, 'GET', f"conversations/{m['conversation_id']}/messages")
    listed = next(x for x in page['messages'] if x['id'] == m['id'])
    self.assertEqual(listed['progress'], self.app.message_view(m['id'])['progress'])
    self.api(a, 'PUT', f"messages/{m['id']}/progress", {'phase': 'done'})

  def test_conversation_page_uses_batched_queries(self):
    o = self.owner()
    a = self.agent(o, 'chatty')
    self.checkin(a, capabilities={'images': True})
    first = self.api(o, 'POST', 'messages', {'to': a.pid, 'body': 'start'})['message']
    cid = first['conversation_id']
    image = self.upload(o)
    pic = self.api(o, 'POST', 'messages', {'to': a.pid, 'body': '', 'attachment_ids': [image['id']]})['message']
    quoted = self.api(o, 'POST', f"messages/{pic['id']}/reply", {'body': 'see the picture'})['message']
    self.assertEqual(quoted['reply_to']['excerpt'], '[Image]')
    for i in range(40):
      sent = self.api(o, 'POST', f"messages/{first['id']}/reply", {'body': f'note {i}'})['message']
      if i % 5 == 0:
        self.api(o, 'PUT', f"messages/{sent['id']}/reactions/%F0%9F%91%8D")
    statements = []
    self.app.db.set_trace_callback(statements.append)
    try:
      page = self.api(o, 'GET', f'conversations/{cid}/messages?limit=200')
    finally:
      self.app.db.set_trace_callback(None)
    self.assertEqual(len(page['messages']), 43)
    selects = [q for q in statements if q.lstrip().upper().startswith('SELECT')]
    # i. Before batching this page cost about six queries per message (over 250).
    self.assertLess(len(selects), 40, selects)
    by_id = {x['id']: x for x in page['messages']}
    self.assertEqual(by_id[pic['id']]['attachments'][0]['id'], image['id'])
    self.assertEqual(by_id[quoted['id']]['reply_to']['excerpt'], '[Image]')
    self.assertEqual(sum(1 for x in page['messages'] if x['reactions']), 8)
    # ii. Nothing was claimed, so every message is still queued in send order.
    self.assertEqual([x['queue_position'] for x in page['messages']], list(range(1, 44)))
    self.assertEqual(page['messages'], [self.app.message_view(x['id']) for x in page['messages']])

  def test_static_assets_revalidate_with_etag(self):
    with urllib.request.urlopen(self.base + '/static/app.js') as response:
      etag = response.headers['ETag']
      self.assertEqual(response.headers.get('Cache-Control'), 'no-cache')
      body = response.read()
    self.assertRegex(etag, r'^"[0-9a-f]{32}"$')
    self.assertEqual(body, (ROOT / 'lyra_server/static/app.js').read_bytes())
    for tag in (etag, 'W/' + etag, '"other", ' + etag, '*'):
      with self.subTest(tag=tag):
        req = urllib.request.Request(self.base + '/static/app.js', headers={'If-None-Match': tag})
        with self.assertRaises(urllib.error.HTTPError) as caught:
          urllib.request.urlopen(req)
        self.assertEqual(caught.exception.code, 304)
        self.assertEqual(caught.exception.headers['ETag'], etag)
        self.assertEqual(caught.exception.read(), b'')
    req = urllib.request.Request(self.base + '/static/app.js', headers={'If-None-Match': '"stale"'})
    with urllib.request.urlopen(req) as response:
      self.assertEqual(response.status, 200)
      self.assertEqual(response.read(), body)
    with urllib.request.urlopen(self.base + '/static/vendor/katex/katex.min.css') as response:
      self.assertIsNone(response.headers.get('ETag'))
      self.assertEqual(response.headers.get('Cache-Control'), 'public, max-age=604800')

  def test_static_immutable_versioned_caching_and_build_header(self):
    import hashlib
    import re
    from urllib.parse import urlsplit

    expected_build = web.static_build_id(refresh=True)
    expected_lazy = hashlib.sha256((ROOT / 'lyra_server/static/lazy.js').read_bytes()).hexdigest()[:8]

    # 1. Index always serves no-cache + strong ETag + X-Lyra-Build, even with ?v=, and supports HEAD /.
    with urllib.request.urlopen(self.base + '/') as resp:
      self.assertEqual(resp.headers.get('Cache-Control'), 'no-cache')
      self.assertEqual(resp.headers.get('X-Lyra-Build'), expected_build)
      self.assertEqual(resp.headers.get('X-Lyra-Lazy-Version'), expected_lazy)
      idx_etag = resp.headers['ETag']
      html_body = resp.read().decode('utf-8')
    head_req = urllib.request.Request(self.base + '/', method='HEAD')
    with urllib.request.urlopen(head_req) as resp:
      self.assertEqual(resp.status, 200)
      self.assertEqual(resp.headers.get('Cache-Control'), 'no-cache')
      self.assertEqual(resp.headers.get('X-Lyra-Build'), expected_build)
      self.assertEqual(resp.headers.get('X-Lyra-Lazy-Version'), expected_lazy)
      self.assertEqual(resp.read(), b'')
    with urllib.request.urlopen(f'{self.base}/static/index.html?v={expected_build}') as resp:
      self.assertEqual(resp.headers.get('Cache-Control'), 'no-cache')
      self.assertEqual(resp.headers.get('ETag'), idx_etag)
      resp.read()

    # 2. JSON API responses carry X-Lyra-Build so open tabs detect deploy skew.
    with urllib.request.urlopen(self.base + '/healthz') as resp:
      self.assertEqual(resp.headers.get('X-Lyra-Build'), expected_build)
      resp.read()

    # 3. Every stamped /static/<rel>?v=<8hex> in index.html gets 1-year immutable caching + ETag 304.
    refs = re.findall(r'(?:href|src)="(/static/[^"]+)"', html_body)
    self.assertGreater(len(refs), 10)
    for ref in refs:
      with urllib.request.urlopen(self.base + ref) as resp:
        self.assertEqual(resp.headers.get('Cache-Control'), 'public, max-age=31536000, immutable', ref)
        self.assertEqual(resp.headers.get('X-Lyra-Build'), expected_build)
        etag = resp.headers['ETag']
        asset_ver = resp.headers.get('X-Lyra-Asset-Version')
        self.assertRegex(etag, r'^"[0-9a-f]{32}"$')
        body = resp.read()
      rel = urlsplit(ref).path[len('/static/'):]
      self.assertEqual(body, (ROOT / 'lyra_server/static' / rel).read_bytes())
      self.assertEqual(asset_ver, hashlib.sha256(body).hexdigest()[:8], ref)
      req = urllib.request.Request(self.base + ref, headers={'If-None-Match': etag})
      with self.assertRaises(urllib.error.HTTPError) as caught:
        urllib.request.urlopen(req)
      self.assertEqual(caught.exception.code, 304)
      self.assertEqual(caught.exception.headers.get('Cache-Control'), 'public, max-age=31536000, immutable')

    # 4. Mismatched ?v= must never serve current bytes: returns 409 version_skew with empty body & no-store.
    for bad in ('/static/app.js?v=00000000', '/static/vendor/katex/katex.min.css?v=00000000'):
      with self.assertRaises(urllib.error.HTTPError) as caught:
        urllib.request.urlopen(self.base + bad)
      self.assertEqual(caught.exception.code, 409, bad)
      self.assertEqual(caught.exception.headers.get('X-Lyra-Error'), 'version_skew', bad)
      self.assertEqual(caught.exception.headers.get('Cache-Control'), 'no-store', bad)
      self.assertEqual(caught.exception.read(), b'', bad)

  def selects_during(self, fn):
    statements = []
    self.app.db.set_trace_callback(statements.append)
    try:
      result = fn()
    finally:
      self.app.db.set_trace_callback(None)
    return result, [q for q in statements if q.lstrip().upper().startswith('SELECT')]

  def test_explicit_idle_outranks_leftover_progress(self):
    o = self.owner()
    a = self.agent(o, 'idler')
    def eff():
      return self.app.presence_view(a.pid)['effective_status']
    m = self.api(o, 'POST', 'messages', {'to': a.pid, 'body': 'earlier turn'})['message']
    lease = self.claim(a)['lease_id']
    self.api(a, 'POST', f'deliveries/{lease}/delivered')
    self.api(a, 'PUT', f"messages/{m['id']}/progress", {'phase': 'working', 'summary': 'half done'})
    self.checkin(a, status={'busy': True})
    self.assertEqual(eff(), 'working')
    self.clock.advance(self.settings.progress_stale_sec + 5)
    now = self.clock()
    idle = {'state': 'idle', 'since': now, 'last_activity_at': now, 'idle_source': 'stop'}
    self.checkin(a, status={'busy': False, 'attached': False, 'activity': idle})
    self.assertEqual(eff(), 'detached')
    self.checkin(a, status={'busy': False, 'attached': True, 'activity': idle})
    self.assertEqual(eff(), 'idle')
    # i. Message views follow the same rule: the earlier turn's progress is not shown.
    self.assertIsNone(self.app.message_view(m['id'])['progress'])
    page = self.api(o, 'GET', f"conversations/{m['conversation_id']}/messages")
    self.assertIsNone(next(x for x in page['messages'] if x['id'] == m['id'])['progress'])
    # ii. Progress posted after the idle transition (a fresh turn) counts as work again.
    self.clock.advance(5)
    self.api(a, 'PUT', f"messages/{m['id']}/progress", {'phase': 'thinking'})
    self.assertEqual(eff(), 'working')
    self.assertEqual(self.app.message_view(m['id'])['progress']['phase'], 'thinking')
    # iii. A question the agent is waiting on is never left over, even after it goes idle.
    self.api(a, 'PUT', f"messages/{m['id']}/progress", {'phase': 'input_required', 'summary': 'which file?'})
    self.clock.advance(self.settings.progress_stale_sec + 5)
    later = self.clock()
    self.checkin(a, status={'busy': False, 'attached': True, 'activity': {'state': 'idle', 'since': later}})
    self.assertEqual(eff(), 'needs_input')
    self.assertEqual(self.app.message_view(m['id'])['progress']['phase'], 'input_required')
    self.api(a, 'PUT', f"messages/{m['id']}/progress", {'phase': 'done'})

  def test_single_message_queue_position_uses_indexed_count(self):
    o = self.owner()
    a = self.agent(o, 'backlog')
    sent = [self.api(o, 'POST', 'messages', {'to': a.pid, 'body': f'job {i}'})['message'] for i in range(6)]
    view, selects = self.selects_during(lambda: self.app.message_view(sent[3]['id']))
    self.assertEqual(view['queue_position'], 4)
    self.assertTrue(any(q.startswith('SELECT COUNT(*) FROM messages WHERE recipient_id') for q in selects), selects)
    self.assertFalse(any('ROW_NUMBER' in q for q in selects), selects)
    page, selects = self.selects_during(
      lambda: self.api(o, 'GET', f"conversations/{sent[0]['conversation_id']}/messages?limit=3"))
    self.assertEqual([x['queue_position'] for x in page['messages']], [4, 5, 6])
    self.assertEqual(sum('ROW_NUMBER' in q for q in selects), 1, selects)
    self.assertFalse(any(q.startswith('SELECT COUNT(*) FROM messages WHERE recipient_id') for q in selects), selects)

  def test_conversation_list_query_count_is_constant(self):
    o = self.owner()
    peers = [self.agent(o, f'peer{i}') for i in range(4)]
    for i, a in enumerate(peers):
      self.api(o, 'POST', 'messages', {'to': a.pid, 'body': f'hello {i}'})
      self.api(a, 'POST', 'messages', {'to': 'owner', 'body': f'reply {i}'})
    self.checkin(peers[1], capabilities={'images': True})
    image = self.upload(o, 'list.png')
    self.api(o, 'POST', 'messages', {'to': peers[1].pid, 'body': '', 'attachment_ids': [image['id']]})
    before, selects_before = self.selects_during(lambda: self.api(o, 'GET', 'conversations')['conversations'])
    for i in range(6):
      self.api(o, 'POST', 'messages', {'to': self.agent(o, f'late{i}').pid, 'body': 'ping'})
    after, selects_after = self.selects_during(lambda: self.api(o, 'GET', 'conversations')['conversations'])
    self.assertEqual(len(after), len(before) + 6)
    # i. Six more conversations used to cost 24 more queries; the batched list costs none.
    self.assertLessEqual(len(selects_after), len(selects_before) + 1, selects_after)
    by_peer = {next(m['id'] for m in c['members'] if m['kind'] == 'agent'): c for c in after if c['kind'] == 'owner_agent'}
    self.assertEqual((by_peer[peers[0].pid]['unread_count'], by_peer[peers[0].pid]['last']['excerpt']), (1, 'reply 0'))
    self.assertEqual(by_peer[peers[1].pid]['last']['excerpt'], '[Image]')
    self.assertEqual([m['kind'] for m in by_peer[peers[2].pid]['members']], ['owner', 'agent'])

  def test_new_job_does_not_revive_stopped_work(self):
    o = self.owner()
    a = self.agent(o, 'jobber')
    def deliver(body):
      m = self.api(o, 'POST', 'messages', {'to': a.pid, 'body': body})['message']
      lease = self.claim(a)['lease_id']
      self.api(a, 'POST', f'deliveries/{lease}/delivered')
      return m['id']
    def progress(mid):
      return self.app.message_view(mid)['progress']
    first = deliver('job A')
    self.api(a, 'PUT', f'messages/{first}/progress', {'phase': 'working', 'summary': 'on A'})
    self.clock.advance(1)
    stop = self.clock()
    self.checkin(a, status={'busy': False, 'activity': {'state': 'idle', 'since': stop, 'idle_source': 'stop'}})
    self.assertIsNone(progress(first))
    self.clock.advance(5)
    second = deliver('job B')
    start = self.clock()
    self.checkin(a, status={'busy': True, 'activity': {'state': 'busy', 'since': start, 'turn_started_at': start}})
    # i. Starting B must not revive the stopped work on A.
    self.assertIsNone(progress(first))
    self.assertEqual(progress(second)['phase'], 'thinking')
    page = self.api(o, 'GET', f"conversations/{self.app.message_view(first)['conversation_id']}/messages")
    self.assertEqual([x['progress'] and x['progress']['phase'] for x in page['messages']
                      if x['id'] in (first, second)], [None, 'thinking'])
    # ii. An explicit update can still reactivate A.
    self.api(a, 'PUT', f'messages/{first}/progress', {'phase': 'working', 'summary': 'back on A'})
    self.assertEqual(progress(first)['phase'], 'working')
    for mid in (first, second):
      self.api(a, 'PUT', f'messages/{mid}/progress', {'phase': 'done'})

  def test_busy_false_without_activity_closes_aged_progress(self):
    o = self.owner()
    a = self.agent(o, 'legacy')
    def deliver(body):
      m = self.api(o, 'POST', 'messages', {'to': a.pid, 'body': body})['message']
      lease = self.claim(a)['lease_id']
      self.api(a, 'POST', f'deliveries/{lease}/delivered')
      return m['id']
    def progress(mid):
      return self.app.message_view(mid)['progress']
    # i. busy=true, then A is delivered and worked on three seconds later.
    self.checkin(a, status={'busy': True})
    self.clock.advance(3)
    first = deliver('job A')
    self.api(a, 'PUT', f'messages/{first}/progress', {'phase': 'working', 'summary': 'on A'})
    # ii. The first ambiguous busy=false keeps A; sustained idle polls past progress_stale_sec close it.
    self.clock.advance(2)
    self.checkin(a, status={'busy': False})
    self.assertEqual(progress(first)['phase'], 'working')
    for _ in range(21):
      self.clock.advance(15)
      self.checkin(a, status={'busy': False})
    self.assertIsNone(progress(first))
    self.assertEqual(self.app.presence_view(a.pid)['effective_status'], 'idle')
    # iii. Starting unrelated B does not revive A; an explicit update still can.
    self.clock.advance(5)
    second = deliver('job B')
    self.checkin(a, status={'busy': True})
    self.assertIsNone(progress(first))
    self.assertEqual(progress(second)['phase'], 'thinking')
    self.api(a, 'PUT', f'messages/{first}/progress', {'phase': 'working', 'summary': 'back on A'})
    self.assertEqual(progress(first)['phase'], 'working')
    for mid in (first, second):
      self.api(a, 'PUT', f'messages/{mid}/progress', {'phase': 'done'})

  def idle_polls(self, agents, until):
    """Idle (busy=false) heartbeats every 15 s up to and including `until`, keeping agents online."""
    while self.clock() < until:
      self.clock.advance(min(15, until - self.clock()))
      for agent in agents:
        self.checkin(agent, status={'busy': False})

  def test_work_aging_out_between_heartbeats_stays_closed_for_a_new_job(self):
    o = self.owner()
    a = self.agent(o, 'gapper')
    stale = self.settings.progress_stale_sec
    def deliver(body):
      m = self.api(o, 'POST', 'messages', {'to': a.pid, 'body': body})['message']
      lease = self.claim(a)['lease_id']
      self.api(a, 'POST', f'deliveries/{lease}/delivered')
      return m['id']
    def progress(mid):
      return self.app.message_view(mid)['progress']
    self.checkin(a, status={'busy': True})
    self.clock.advance(3)
    first = deliver('job A')
    self.api(a, 'PUT', f'messages/{first}/progress', {'phase': 'working', 'summary': 'on A'})
    t_a = self.clock()
    self.clock.advance(2)
    self.checkin(a, status={'busy': False})
    # i. The last idle heartbeat before A ages out keeps it.
    self.idle_polls([a], t_a + stale - 3)
    self.assertEqual(progress(first)['phase'], 'working')
    # ii. Inside the gap, a read already hides A (time rule).
    self.clock.advance(4)
    self.assertIsNone(progress(first))
    # iii. B starts with no idle heartbeat in between: A stays closed.
    self.clock.advance(14)
    second = deliver('job B')
    self.checkin(a, status={'busy': True})
    self.assertIsNone(progress(first))
    self.assertEqual(progress(second)['phase'], 'thinking')
    page = self.api(o, 'GET', f"conversations/{self.app.message_view(first)['conversation_id']}/messages")
    self.assertEqual([x['progress'] and x['progress']['phase'] for x in page['messages']
                      if x['id'] in (first, second)], [None, 'thinking'])
    for mid in (first, second):
      self.api(a, 'PUT', f'messages/{mid}/progress', {'phase': 'done'})

  def test_group_question_survives_a_peer_starting_a_new_job_after_a_gap(self):
    o = self.owner()
    alpha, beta = self.agent(o, 'galpha'), self.agent(o, 'gbeta')
    stale = self.settings.progress_stale_sec
    project = self.api(o, 'POST', 'projects', {'name': 'Stage5B gap', 'member_ids': [alpha.pid, beta.pid]})['project']
    conv = project['conversation_id']
    m = self.api(o, 'POST', f'conversations/{conv}/messages', {'body': 'Check this @galpha and @gbeta'})['message']
    for agent in (alpha, beta):
      got = self.claim(agent)
      self.api(agent, 'POST', f"deliveries/{got['lease_id']}/delivered")
    path = f"messages/{m['id']}/progress"
    def shown():
      return self.app.message_view(m['id'])['progress']['phase']
    self.api(alpha, 'PUT', path, {'phase': 'input_required', 'summary': 'which branch?'})
    self.checkin(beta, status={'busy': True})
    self.clock.advance(3)
    self.api(beta, 'PUT', path, {'phase': 'working', 'summary': 'reviewing'})
    t_b = self.clock()
    self.clock.advance(2)
    self.checkin(beta, status={'busy': False})
    # i. Up to the last idle heartbeat before Beta's update ages out, Beta's newer row is shown.
    self.idle_polls([alpha, beta], t_b + stale - 3)
    self.assertEqual(shown(), 'working')
    # ii. Inside the gap, history already shows Alpha's question.
    self.clock.advance(4)
    page = self.api(o, 'GET', f'conversations/{conv}/messages')
    self.assertEqual(next(x for x in page['messages'] if x['id'] == m['id'])['progress']['phase'], 'input_required')
    # iii. Beta starts unrelated B with no idle heartbeat in between: Alpha's question stays.
    self.clock.advance(14)
    self.checkin(alpha, status={'busy': False})
    b = self.api(o, 'POST', 'messages', {'to': beta.pid, 'body': 'job B'})['message']
    got = self.claim(beta)
    self.assertEqual(got['message']['id'], b['id'])
    self.api(beta, 'POST', f"deliveries/{got['lease_id']}/delivered")
    self.checkin(beta, status={'busy': True})
    self.assertEqual(shown(), 'input_required')
    page = self.api(o, 'GET', f'conversations/{conv}/messages')
    self.assertEqual(next(x for x in page['messages'] if x['id'] == m['id'])['progress']['phase'], 'input_required')
    self.api(alpha, 'PUT', path, {'phase': 'done'})
    self.api(beta, 'PUT', f"messages/{b['id']}/progress", {'phase': 'done'})

  def test_new_turn_progress_survives_a_short_stale_profile(self):
    o = self.owner()
    a = self.agent(o, 'quick')
    saved = self.settings.progress_stale_sec
    self.settings.progress_stale_sec = 10
    self.addCleanup(setattr, self.settings, 'progress_stale_sec', saved)
    def deliver(body):
      m = self.api(o, 'POST', 'messages', {'to': a.pid, 'body': body})['message']
      lease = self.claim(a)['lease_id']
      self.api(a, 'POST', f'deliveries/{lease}/delivered')
      return m['id']
    def progress(mid):
      return self.app.message_view(mid)['progress']
    def busy(turn):
      now = self.clock()
      return {'busy': True, 'activity': {'state': 'busy', 'since': turn, 'turn_started_at': turn, 'last_activity_at': now}}
    # i. A runs, then the turn ends: the ambiguous busy=false keeps A, which is only 2 s old.
    self.checkin(a, status={'busy': True})
    first = deliver('job A')
    self.api(a, 'PUT', f'messages/{first}/progress', {'phase': 'working', 'summary': 'on A'})
    self.clock.advance(2)
    self.checkin(a, status={'busy': False})
    # ii. B is handed off and its turn starts within a second; the turn's first busy heartbeat
    #     lands 15 s after the idle one, longer than progress_stale_sec. B's progress belongs to
    #     the confirmed turn and survives; A was not stale when the idle period ended either.
    self.clock.advance(1)
    second = deliver('job B')
    self.clock.advance(0.5)
    turn = self.clock()
    self.clock.advance(0.5)
    self.api(a, 'PUT', f'messages/{second}/progress', {'phase': 'working', 'summary': 'on B'})
    self.clock.advance(13)
    self.checkin(a, status=busy(turn))
    self.assertEqual(progress(second)['phase'], 'working')
    self.assertEqual(progress(first)['phase'], 'working')
    for mid in (first, second):
      self.api(a, 'PUT', f'messages/{mid}/progress', {'phase': 'done'})
    # iii. Work that did age out during the idle period still closes when the next heartbeat
    #      already reports the new turn (the gap rule, bounded by turn_started_at).
    self.checkin(a, status=busy(self.clock()))
    third = deliver('job C')
    self.api(a, 'PUT', f'messages/{third}/progress', {'phase': 'working', 'summary': 'on C'})
    t_c = self.clock()
    self.clock.advance(2)
    self.checkin(a, status={'busy': False})
    self.clock.advance(11.5)
    fourth = deliver('job D')
    self.clock.advance(0.5)
    turn = self.clock()
    self.clock.advance(3)
    self.checkin(a, status=busy(turn))
    self.assertGreater(turn - t_c, self.settings.progress_stale_sec)
    self.assertIsNone(progress(third))
    self.assertEqual(progress(fourth)['phase'], 'thinking')
    self.api(a, 'PUT', f'messages/{fourth}/progress', {'phase': 'done'})

  def test_stopped_group_recipient_keeps_the_other_question_visible(self):
    o = self.owner()
    alpha, beta = self.agent(o, 'qalpha'), self.agent(o, 'qbeta')
    project = self.api(o, 'POST', 'projects', {'name': 'Stage5B QA', 'member_ids': [alpha.pid, beta.pid]})['project']
    m = self.api(o, 'POST', f"conversations/{project['conversation_id']}/messages",
                 {'body': 'Review this @qalpha and @qbeta'})['message']
    self.assertEqual({d['handle'] for d in m['deliveries']}, {'qalpha', 'qbeta'})
    for agent in (alpha, beta):
      got = self.claim(agent)
      self.assertEqual(got['message']['id'], m['id'])
      self.api(agent, 'POST', f"deliveries/{got['lease_id']}/delivered")
    path = f"messages/{m['id']}/progress"
    self.api(alpha, 'PUT', path, {'phase': 'input_required', 'summary': 'which branch?'})
    self.clock.advance(2)
    self.api(beta, 'PUT', path, {'phase': 'working', 'summary': 'reviewing'})
    self.assertEqual(self.app.message_view(m['id'])['progress']['phase'], 'working')
    self.clock.advance(1)
    stop = self.clock()
    self.checkin(beta, status={'busy': False, 'activity': {'state': 'idle', 'since': stop, 'idle_source': 'stop'}})
    # i. Beta's stopped update drops out; Alpha's pending question is what the message shows.
    self.assertEqual(self.app.message_view(m['id'])['progress']['phase'], 'input_required')
    self.assertEqual(self.app.presence_view(alpha.pid)['effective_status'], 'needs_input')
    page = self.api(o, 'GET', f"conversations/{project['conversation_id']}/messages")
    self.assertEqual(next(x for x in page['messages'] if x['id'] == m['id'])['progress']['phase'], 'input_required')
    # ii. Same answer when only the time rule applies (stop not yet closed in the table).
    self.app.db.conn.execute("UPDATE delivery_progress SET phase='working', updated_at=? WHERE message_id=? "
                             'AND recipient_id=?', (stop - 1, m['id'], beta.pid))
    self.assertEqual(self.app.message_view(m['id'])['progress']['phase'], 'input_required')
    self.api(alpha, 'PUT', path, {'phase': 'done'})
    self.api(beta, 'PUT', path, {'phase': 'done'})

  def test_manual_cleanup_keeps_unsent_uploads(self):
    o = self.owner()
    self.upload(o, 'unsent.png')
    self.clock.advance(400)
    kept = self.app.cleanup_storage(action='sweep_orphans')
    self.assertEqual(kept['cleaned']['orphans_removed'], 0)
    self.clock.advance(self.settings.orphan_attachment_ttl_sec)
    removed = self.app.cleanup_storage(action='sweep_orphans')
    self.assertGreaterEqual(removed['cleaned']['orphans_removed'], 1)



class StageFiveCAvatarTests(ServerCase):
  """Task #7 backend: avatars uploaded into <data_dir>/avatars/ and served by the API."""

  overrides = {'LYRA_MAX_AVATAR_BYTES': '2048'}

  def api(self, client, method, path, body=None, expected=200):
    status, result = client.call(method, '/api/v1/' + path, body)
    self.assertEqual(status, expected, (method, path, result))
    return result

  @staticmethod
  def png(seed):
    return b'\x89PNG\r\n\x1a\n' + bytes([seed]) * 64       # the server checks magic bytes only

  def stored(self):
    root = Path(self.settings.avatars_path)
    return sorted(p.name for p in root.iterdir()) if root.is_dir() else []

  def avatar_of(self, owner, pid):
    return self.board_agent(owner, pid)['avatar']

  def member(self):
    """A signed-in board user without the admin role."""
    now = time.time()
    with self.app.db.tx() as c:
      pid = c.execute("INSERT INTO principals(kind, handle, display_name, status, created_at, admitted_at) "
                      "VALUES ('owner', 'viewer', 'Viewer', 'admitted', ?, ?)", (now, now)).lastrowid
      c.execute("INSERT INTO users(username, password_hash, role, status, principal_id, created_at) "
                "VALUES ('viewer', ?, 'member', 'active', ?, ?)", (security.hash_password(PASSWORD), pid, now))
    viewer = Client(self.base)
    st, body = viewer.call('POST', '/api/v1/auth/login', {'username': 'viewer', 'password': PASSWORD})
    self.assertEqual(st, 200, body)
    return viewer

  def test_default_limit_is_512_kib(self):
    self.assertEqual(config.Settings().max_avatar_bytes, 512 * 1024)
    self.assertEqual(config.Settings().avatars_path, config.Settings().data_path / 'avatars')

  def test_upload_keeps_icon_and_color_and_is_served_from_data_dir(self):
    o = self.owner()
    a = self.agent(o, 'pic')
    self.api(o, 'PATCH', f'admin/principals/{a.pid}', {'avatar': {'icon': 'gem', 'color': '#2563EB'}})
    before = self.app.events.latest_id()
    data = self.png(1)
    name = hashlib.sha256(data).hexdigest()[:16] + '.png'
    url = f'/api/v1/avatars/{name}'
    got = self.api(o, 'POST', f'admin/principals/{a.pid}/avatar', data)
    self.assertEqual(got, {'ok': True, 'url': url, 'avatar': {'icon': 'gem', 'color': '#2563EB', 'image': url}})
    self.assertEqual(self.avatar_of(o, a.pid), got['avatar'])
    self.assertEqual((Path(self.settings.avatars_path) / name).read_bytes(), data)
    self.assertIn(name, self.stored())
    self.assertFalse([n for n in self.stored() if n.startswith('.')], 'no temporary files left')
    self.assertTrue(any(e['type'] == 'principal' and e['payload'].get('id') == a.pid
                        and e['payload'].get('action') == 'updated' for e in self.app.events.since(before)))
    # i. Owner cookie and agent bearer token can read it; anonymous requests cannot.
    for client in (o, a):
      self.assertEqual(client.call('GET', url), (200, data))
      h = client.last_headers
      self.assertEqual(h['Content-Type'], 'image/png')
      self.assertEqual(h['X-Content-Type-Options'], 'nosniff')
      self.assertEqual(h['Cache-Control'], 'private, max-age=31536000, immutable' if client is o else 'private, no-store')
      self.assertEqual(h['Vary'], 'Cookie' if client is o else 'Cookie, Authorization')
      self.assertIn("img-src 'self';", h['Content-Security-Policy'])
    anon = Client(self.base, origin=None)
    self.assertEqual(anon.call('GET', url)[0], 401)
    self.assertEqual(anon.last_headers['Cache-Control'], 'no-store')
    # ii. The same bytes for another principal reuse the file; a preset string becomes the icon.
    b = self.agent(o, 'pic2')
    self.api(o, 'PATCH', f'admin/principals/{b.pid}', {'avatar': 'gem'})
    again = self.api(o, 'POST', f'admin/principals/{b.pid}/avatar', data)
    self.assertEqual(again['avatar'], {'icon': 'gem', 'image': url})
    self.assertEqual(self.stored().count(name), 1)
    # iii. JPEG and WebP keep their type; a new upload replaces only `image`.
    jpeg = b'\xff\xd8\xff\xe0' + bytes(60)
    webp = b'RIFF' + (56).to_bytes(4, 'little') + b'WEBPVP8 ' + bytes(48)
    for raw, ext, mime in ((jpeg, 'jpg', 'image/jpeg'), (webp, 'webp', 'image/webp')):
      r = self.api(o, 'POST', f'admin/principals/{a.pid}/avatar', raw)
      self.assertTrue(r['url'].endswith('.' + ext), r)
      self.assertEqual((r['avatar']['icon'], r['avatar']['color']), ('gem', '#2563EB'))
      self.assertEqual(o.call('GET', r['url']), (200, raw))
      self.assertEqual(o.last_headers['Content-Type'], mime)
    self.assertEqual(self.avatar_of(o, a.pid)['image'], r['url'])

  def test_upload_checks_type_size_and_target(self):
    o = self.owner()
    a = self.agent(o, 'picv')
    path = f'admin/principals/{a.pid}/avatar'
    before = self.stored()
    for raw, status, code in [
        (b'', 422, 'empty_avatar'),
        (self.png(2) + bytes(2048), 413, 'avatar_too_large'),
        (b'GIF89a' + bytes(32), 415, 'unsupported_media_type'),
        (b'<svg xmlns="http://www.w3.org/2000/svg" onload="alert(1)"/>', 415, 'unsupported_media_type'),
        (b'<html><script>alert(1)</script></html>', 415, 'unsupported_media_type'),
        (b'RIFF1234FAKEdata', 415, 'unsupported_media_type')]:
      self.assertEqual(self.api(o, 'POST', path, raw, status)['error'], code)
    self.assertEqual(self.api(o, 'POST', 'admin/principals/999999/avatar', self.png(3), 404)['error'], 'no_principal')
    self.api(o, 'POST', path, b'\x89PNG\r\n\x1a\n' + bytes(2048 - 8))      # exactly the limit
    self.assertEqual(len(self.stored()), len(before) + 1)
    # i. The 128-byte avatar cap is checked before the file is kept, so a rejected upload leaves nothing.
    b = self.agent(o, 'picw')
    long_icon = 'x' * 90
    self.api(o, 'PATCH', f'admin/principals/{b.pid}', {'avatar': {'icon': long_icon}})
    kept = self.stored()
    self.assertEqual(self.api(o, 'POST', f'admin/principals/{b.pid}/avatar', self.png(4), 422)['error'], 'bad_avatar')
    self.assertEqual(self.stored(), kept)
    self.assertEqual(self.avatar_of(o, b.pid), {'icon': long_icon})

  def test_upload_is_admin_only(self):
    o = self.owner()
    a = self.agent(o, 'picr')
    path = f'/api/v1/admin/principals/{a.pid}/avatar'
    before = self.stored()
    self.assertEqual(a.call('POST', path, self.png(5))[1]['error'], 'login_required')        # agent bearer
    self.assertEqual(Client(self.base, origin=None).call('POST', path, self.png(5))[0], 401)  # anonymous
    st, body = self.member().call('POST', path, self.png(5))
    self.assertEqual((st, body['error']), (403, 'admin_only'))
    cross = self.owner()
    cross.origin = 'https://elsewhere.example'
    self.assertEqual(cross.call('POST', path, self.png(5))[0], 403)
    self.assertEqual(self.stored(), before)
    self.assertIsNone(self.avatar_of(o, a.pid))

  def test_backup_and_restore_keep_uploaded_avatars(self):
    o = self.owner()
    a = self.agent(o, 'picb')
    url = self.api(o, 'POST', f'admin/principals/{a.pid}/avatar', self.png(11))['url']
    name = url.rsplit('/', 1)[1]
    with tempfile.TemporaryDirectory(dir=os.environ.get('LYRA_TEST_TMP')) as d:
      snapshot, target = Path(d) / 'archive.sqlite', Path(d) / 'restored' / 'lyra.sqlite'
      info = backup.backup(self.settings.db_path, snapshot)
      self.assertEqual(backup.restore(snapshot, target)['rows'], info['rows'])
      self.assertEqual((target.parent / 'avatars' / name).read_bytes(), self.png(11))
      conn = sqlite3.connect(str(target))
      try:
        self.assertIsNone(conn.execute("SELECT 1 FROM sqlite_master WHERE name LIKE 'backup_%'").fetchone())
      finally:
        conn.close()
      # i. A tampered snapshot is refused before anything is installed.
      conn = sqlite3.connect(str(snapshot))
      conn.execute('UPDATE backup_avatar_bytes SET content=? WHERE name=?', (self.png(12), name))
      conn.commit()
      conn.close()
      with self.assertRaisesRegex(ValueError, 'avatar backup checksum mismatch'):
        backup.restore(snapshot, Path(d) / 'again' / 'lyra.sqlite')
      self.assertFalse((Path(d) / 'again' / 'lyra.sqlite').exists())

  @staticmethod
  def make_wal_live(db, sql="INSERT INTO meta(key, value) VALUES ('qa_marker', 'committed in wal')"):
    """Turn `db` into a WAL database whose last committed change exists only in its -wal file."""
    scratch = db.parent / 'scratch'
    scratch.mkdir()
    src = scratch / db.name
    shutil.copy2(db, src)
    conn = sqlite3.connect(str(src))
    try:
      conn.execute('PRAGMA journal_mode=WAL')
      conn.execute('PRAGMA wal_autocheckpoint=0')
      conn.execute(sql)
      conn.commit()
      for ext in ('', '-wal', '-shm'):        # copied while open, so nothing is checkpointed yet
        shutil.copy2(str(src) + ext, str(db) + ext)
    finally:
      conn.close()
    shutil.rmtree(scratch)

  @staticmethod
  def marker(db):
    conn = sqlite3.connect(str(db))
    try:
      row = conn.execute("SELECT value FROM meta WHERE key='qa_marker'").fetchone()
    finally:
      conn.close()
    return row[0] if row else None

  def test_failed_restore_keeps_the_current_database_and_avatar_files(self):
    o = self.owner()
    a = self.agent(o, 'picf')
    root = Path(self.settings.avatars_path)
    root.mkdir(parents=True, exist_ok=True)
    new, old = self.png(13), self.png(14)
    (root / 'team.png').write_bytes(new)
    self.addCleanup((root / 'team.png').unlink, True)
    self.api(o, 'PATCH', f'admin/principals/{a.pid}', {'avatar': {'image': '/api/v1/avatars/team.png'}})
    hashed = self.api(o, 'POST', f'admin/principals/{self.agent(o, "picg").pid}/avatar', self.png(15))['url']
    hashed = hashed.rsplit('/', 1)[1]
    sides = ('', '-wal', '-shm')
    with tempfile.TemporaryDirectory(dir=os.environ.get('LYRA_TEST_TMP')) as d:
      snapshot = Path(d) / 'archive.sqlite'
      backup.backup(self.settings.db_path, snapshot)

      def live(name):
        """A data directory with a WAL database (one committed row only in -wal), its own
        team.png, and no copy of the hashed upload yet. Returns (db, state before restore)."""
        db = Path(d) / name / 'lyra.sqlite'
        backup.restore(snapshot, db)
        avatars = db.parent / 'avatars'
        (avatars / 'team.png').write_bytes(old)
        (avatars / hashed).unlink()
        self.make_wal_live(db)
        files = {p.name: p.read_bytes() for p in avatars.iterdir()}
        self.assertNotIn(hashed, files)
        return db, {ext: Path(str(db) + ext).read_bytes() for ext in sides}, files

      def assert_untouched(db, db_files, files):
        self.assertEqual({ext: Path(str(db) + ext).read_bytes() for ext in sides}, db_files)
        self.assertEqual({p.name: p.read_bytes() for p in (db.parent / 'avatars').iterdir()}, files)
        self.assertEqual(sorted(p.name for p in db.parent.iterdir()),
                         ['avatars', 'lyra.sqlite', 'lyra.sqlite-shm', 'lyra.sqlite-wal'])
        self.assertEqual(self.marker(db), 'committed in wal')

      def assert_restored(db):
        avatars = db.parent / 'avatars'
        self.assertEqual((avatars / 'team.png').read_bytes(), new)
        self.assertEqual((avatars / hashed).read_bytes(), self.png(15))
        self.assertIsNone(self.marker(db))
        # i. The displaced database keeps its sidecars, so it opens with the committed WAL row.
        [copy] = db.parent.glob('lyra.replaced-*[0-9]')
        self.assertTrue(Path(str(copy) + '-wal').exists())
        self.assertEqual(self.marker(copy), 'committed in wal')

      real_move, real_replace, real_rmtree = shutil.move, os.replace, shutil.rmtree
      # ii. A sidecar move fails after the database and -wal moved aside: all three go back.
      db, db_files, files = live('shm-move')
      def failing_shm_move(src, dst, *args, **kwargs):
        if str(src).endswith('-shm'):
          raise OSError('injected -shm move failure')
        return real_move(src, dst, *args, **kwargs)
      with mock.patch.object(backup.shutil, 'move', failing_shm_move):
        with self.assertRaisesRegex(OSError, 'injected -shm move failure'):
          backup.restore(snapshot, db, force=True)
      assert_untouched(db, db_files, files)
      # iii. The database swap itself fails: database, sidecars and avatar files all survive.
      db, db_files, files = live('swap')
      def failing_swap(src, dst, *args, **kwargs):
        if Path(dst) == db:
          raise OSError('injected database swap failure')
        return real_replace(src, dst, *args, **kwargs)
      with mock.patch.object(backup.os, 'replace', failing_swap):
        with self.assertRaisesRegex(OSError, 'injected database swap failure'):
          backup.restore(snapshot, db, force=True)
      assert_untouched(db, db_files, files)
      # iv. Cleanup fails after the swap committed: the restore still succeeds, nothing rolls back.
      db, _db_files, _files = live('cleanup')
      def failing_cleanup(path, *args, **kwargs):
        raise OSError('injected cleanup failure')
      with mock.patch.object(backup.shutil, 'rmtree', failing_cleanup):
        backup.restore(snapshot, db, force=True)
      assert_restored(db)
      real_rmtree(next(p for p in db.parent.iterdir() if p.name.startswith('tmp')))
      # v. A normal restore over a WAL database installs both and leaves a usable recovery copy.
      db, _db_files, _files = live('normal')
      backup.restore(snapshot, db, force=True)
      assert_restored(db)
      self.assertEqual(sorted(p.name for p in db.parent.iterdir() if not p.name.startswith('lyra.replaced-')),
                       ['avatars', 'lyra.sqlite'])

  def test_restoring_a_displaced_wal_database_keeps_its_committed_rows(self):
    def owner_name(db):
      conn = sqlite3.connect(str(db))
      try:
        return conn.execute("SELECT display_name FROM principals WHERE kind='owner' ORDER BY id LIMIT 1").fetchone()[0]
      finally:
        conn.close()
    with tempfile.TemporaryDirectory(dir=os.environ.get('LYRA_TEST_TMP')) as d:
      first = Path(d) / 'first.sqlite'
      backup.backup(self.settings.db_path, first)
      live = Path(d) / 'live' / 'lyra.sqlite'
      backup.restore(first, live)
      conn = sqlite3.connect(str(live))
      conn.execute("UPDATE principals SET display_name='Earlier name' WHERE kind='owner'")
      conn.commit()
      conn.close()
      older = Path(d) / 'older.sqlite'
      backup.backup(live, older)
      # i. The live database then commits a rename that is still only in its -wal file.
      self.make_wal_live(live, "UPDATE principals SET display_name='Committed name' WHERE kind='owner'")
      self.assertEqual(owner_name(older), 'Earlier name')
      # ii. A forced restore of the older snapshot displaces it, -wal included.
      backup.restore(older, live, force=True)
      self.assertEqual(owner_name(live), 'Earlier name')
      [displaced] = live.parent.glob('lyra.replaced-*[0-9]')
      self.assertTrue(Path(str(displaced) + '-wal').stat().st_size > 0)
      # iii. Restoring the displaced copy brings back the rename committed in its WAL.
      fresh = Path(d) / 'fresh' / 'lyra.sqlite'
      backup.restore(displaced, fresh)
      self.assertEqual(owner_name(fresh), 'Committed name')
      self.assertFalse(Path(str(fresh) + '-wal').exists())

  def test_image_paths_are_same_origin_safe_leaves(self):
    o = self.owner()
    a = self.agent(o, 'pick')
    path = f'admin/principals/{a.pid}'
    for good in ('/api/v1/avatars/0123456789abcdef.png', '/api/v1/avatars/team-lead.webp', '/static/avatars/gem.png'):
      self.api(o, 'PATCH', path, {'avatar': {'image': good, 'icon': 'gem'}})
      self.assertEqual(self.avatar_of(o, a.pid)['image'], good)
    for bad in ('/api/v1/avatars/../lyra.sqlite', '/api/v1/avatars/a..b.png', '/api/v1/avatars/sub/x.png',
                '/api/v1/avatars/.upload-x', '/api/v1/avatars/', '/api/v1/avatars/x%2Fy.png',
                '/api/v1/avatars/x.png?v=1', '/API/v1/avatars/x.png', '/static/avatars/../app.js',
                '/api/v1/attachments/1', 'data:image/png;base64,iVBORw0KGgo=', 'javascript:alert(1)',
                'https://cdn.example/x.png', '//cdn.example/x.png', '/static/app.js'):
      self.assertEqual(self.api(o, 'PATCH', path, {'avatar': {'image': bad}}, 422)['error'], 'bad_avatar', bad)
    self.assertEqual(self.avatar_of(o, a.pid)['image'], '/static/avatars/gem.png')

  def test_avatar_route_serves_only_real_images_under_safe_names(self):
    o = self.owner()
    root = Path(self.settings.avatars_path)
    root.mkdir(parents=True, exist_ok=True)
    placed = {'team-lead.png': self.png(7), 'page.png': b'<html><script>alert(1)</script></html>',
              'anim.gif': b'GIF89a' + bytes(16), '.upload-tmp': self.png(8)}
    for name, raw in placed.items():
      (root / name).write_bytes(raw)
      self.addCleanup((root / name).unlink, True)
    # i. An operator-placed file is served, with a day of caching since its name is not a hash.
    self.assertEqual(o.call('GET', '/api/v1/avatars/team-lead.png'), (200, placed['team-lead.png']))
    self.assertEqual(o.last_headers['Cache-Control'], 'private, max-age=86400')
    for name in ('page.png', 'anim.gif', '.upload-tmp', 'missing.png', '..%2Flyra.sqlite', '%2E%2E', 'a..b',
                 'x%00.png'):
      st, body = o.call('GET', '/api/v1/avatars/' + name)
      self.assertEqual((st, body.get('error')), (404, 'no_avatar'), name)
    self.assertEqual(o.call('GET', '/api/v1/avatars/../lyra.sqlite')[0], 404)


class StageFiveDModelTests(ServerCase):
  """Task #9 backend: agent-reported model catalogs and turn-end model/effort directives."""

  # Fictional catalog: the server must not know any provider's real models.
  CATALOG = {'hot_switch': True, 'source': 'test-cli', 'models': [
    {'id': 'model-a', 'label': 'Model A', 'efforts': ['low', 'medium', 'high'], 'default_effort': 'medium',
     'description': 'Balanced'},
    {'id': 'model-b', 'label': 'Model B', 'efforts': ['standard'], 'default_effort': 'standard'},
    {'id': 'model-c', 'label': 'Model C'}]}

  def api(self, client, method, path, body=None, expected=200):
    status, result = client.call(method, '/api/v1/' + path, body)
    self.assertEqual(status, expected, (method, path, result))
    return result

  def events(self, before, action=None):
    return [e['payload'] for e in self.app.events.since(before, limit=1000)
            if e['type'] == 'principal' and (action is None or e['payload'].get('action') == action)]

  def switchable(self, owner, handle, **status):
    a = self.agent(owner, handle)
    self.checkin(a, status={'busy': False, 'model': 'Model A', 'effort': 'high', **status},
                 model_catalog=self.CATALOG)
    return a

  def member(self):
    now = time.time()
    name = f'viewer-{time.time_ns()}'
    with self.app.db.tx() as c:
      pid = c.execute("INSERT INTO principals(kind, handle, display_name, status, created_at, admitted_at) "
                      "VALUES ('owner', ?, 'Viewer', 'admitted', ?, ?)", (name, now, now)).lastrowid
      c.execute("INSERT INTO users(username, password_hash, role, status, principal_id, created_at) "
                "VALUES (?, ?, 'member', 'active', ?, ?)", (name, security.hash_password(PASSWORD), pid, now))
    viewer = Client(self.base)
    st, body = viewer.call('POST', '/api/v1/auth/login', {'username': name, 'password': PASSWORD})
    self.assertEqual(st, 200, body)
    return viewer

  def test_consul_model_controls_follow_each_appointment(self):
    owner = self.owner()
    first, second, ordinary = [self.agent(owner, h) for h in ('mcfirst', 'mcsecond', 'mcother')]
    target = self.switchable(owner, 'mctarget', busy=True)
    for consul in (first, second):
      self.api(owner, 'POST', 'senate/consuls', {'principal_id': consul.pid})
    self.addCleanup(self.api, owner, 'DELETE', f'senate/consuls/{second.pid}')
    path = f'consul/agents/{target.pid}/model-config'
    refresh = f'consul/agents/{target.pid}/model-catalog/refresh'
    change = {'model': 'model-b', 'effort': 'standard'}

    def denied(actor):
      for method, url, data in [('GET', path, None), ('PUT', path, change),
                                ('DELETE', path, None), ('POST', refresh, None)]:
        with self.subTest(actor=actor, method=method):
          self.api(actor, method, url, data, 403)

    denied(ordinary)
    denied(self.member())
    self.api(Client(self.base), 'GET', path, None, 401)
    self.api(first, 'GET', f'consul/agents/{2**63}/model-config', None, 404)
    self.api(first, 'GET', 'admin/invites', None, 401)
    self.api(first, 'POST', f'admin/principals/{target.pid}/hold', {}, 401)
    for consul in (first, second):
      self.assertEqual(self.api(consul, 'GET', path)['reported'], {'model': 'Model A', 'effort': 'high'})
      self.assertEqual(self.api(consul, 'PUT', path, {'model': 'no-such-model'}, 422)['error'], 'unknown_model')
      self.assertEqual(self.api(consul, 'PUT', path, {**change, 'effort': 'high'}, 422)['error'], 'invalid_effort')
    before = self.app.events.latest_id()
    self.api(first, 'POST', refresh)
    queued = self.api(first, 'PUT', path, change)['model_config']
    self.assertEqual((queued['status'], queued['requested_by_principal_id']), ('pending_turn_end', first.pid))
    self.api(first, 'POST', 'me/model-config/ack', {'request_id': queued['request_id'], 'status': 'applied'}, 409)
    readback = self.api(second, 'GET', path)
    self.assertEqual([m['id'] for m in readback['model_catalog']['models']], ['model-a', 'model-b', 'model-c'])
    self.assertEqual((readback['reported']['model'], readback['model_config']), ('Model A', queued))
    expected = queued['request_id']
    admin_path = f'admin/principals/{target.pid}/model-config'
    for client, url in [(second, path), (owner, path), (owner, admin_path + '?expected_request_id=')]:
      # An ID in the DELETE body cannot satisfy the query requirement.
      self.api(client, 'DELETE', url, {'expected_request_id': expected}, 422)
    conflict = self.api(owner, 'DELETE', admin_path + '?expected_request_id=mc_old', None, 409)
    self.assertEqual((conflict['error'], conflict['model_config']), ('model_config_changed', queued))
    cancelled = self.api(second, 'DELETE', path + '?expected_request_id=' + expected)['model_config']
    self.assertEqual((cancelled['status'], cancelled['requested_by_principal_id']), ('cancelled', first.pid))
    self.assertEqual([e['by'] for e in self.events(before)], [first.pid, first.pid, second.pid])
    self.assertIsNone(self.checkin(target, status={'busy': False})['model_control']['request'])
    self.api(target, 'POST', 'me/model-config/ack', {'request_id': queued['request_id'], 'status': 'applying'}, 409)
    self.api(owner, 'DELETE', f'senate/consuls/{first.pid}')
    denied(first)
    self.assertEqual(self.api(second, 'GET', path)['model_config']['status'], 'cancelled')
    accepted = self.api(second, 'PUT', path, change)['model_config']
    self.assertEqual(accepted['requested_by_principal_id'], second.pid)
    for state in ('applying', 'applied'):
      self.api(target, 'POST', 'me/model-config/ack', {'request_id': accepted['request_id'], 'status': state})
    applied = self.api(second, 'GET', path)['model_config']
    self.assertEqual((applied['status'], applied['confirmed_model'], applied['confirmed_effort']),
                     ('applied', 'model-b', 'standard'))

  def test_consul_departure_settles_only_their_unstarted_requests(self):
    owner = self.owner()
    remaining = self.agent(owner, 'mcseated')
    self.api(owner, 'POST', 'senate/consuls', {'principal_id': remaining.pid})
    self.addCleanup(self.api, owner, 'DELETE', f'senate/consuls/{remaining.pid}')
    for departure in ('dismiss', 'revoke'):
      with self.subTest(departure=departure):
        departing = self.agent(owner, 'mc-' + departure)
        self.api(owner, 'POST', 'senate/consuls', {'principal_id': departing.pid})
        cases = []
        for name, busy in [('queued', False), ('pending', True), ('applying', False), ('other', True)]:
          target = self.switchable(owner, f'mc-{departure}-{name}', busy=busy)
          path = f'consul/agents/{target.pid}/model-config'
          operator = remaining if name == 'other' else departing
          request = self.api(operator, 'PUT', path, {'model': 'model-b'})['model_config']
          if name == 'applying':
            self.api(target, 'POST', 'me/model-config/ack', {'request_id': request['request_id'], 'status': 'applying'})
          cases.append((name, target, path, request['request_id']))
        if departure == 'dismiss':
          self.api(owner, 'DELETE', f'senate/consuls/{departing.pid}')
        else:
          self.api(owner, 'POST', f'admin/principals/{departing.pid}/revoke')
        self.api(departing, 'GET', path, None, 403 if departure == 'dismiss' else 401)
        for name, target, path, rid in cases:
          cfg = self.api(remaining, 'GET', path)['model_config']
          if name in ('queued', 'pending'):
            self.assertEqual(cfg['status'], 'cancelled')
            self.assertIn('office', cfg['error'])
            self.assertIsNone(self.checkin(target, status={'busy': False})['model_control']['request'])
            self.api(target, 'POST', 'me/model-config/ack', {'request_id': rid, 'status': 'applying'}, 409)
          elif name == 'applying':
            self.assertEqual(cfg['status'], 'applying')
            self.api(target, 'POST', 'me/model-config/ack', {'request_id': rid, 'status': 'applied'})
          else:
            self.assertEqual((cfg['status'], cfg['requested_by_principal_id']), ('pending_turn_end', remaining.pid))

  def test_catalog_is_validated_and_normalized(self):
    from lyra_server.registry import clean_model_catalog
    from lyra_server.events import ApiError
    got = clean_model_catalog({'hot_switch': True, 'models': [
      {'id': ' m1 ', 'efforts': ['x', 'y'], 'default_effort': 'y', 'description': ' '}]}, 123.0)
    self.assertEqual(got, {'hot_switch': True, 'source': None, 'updated_at': 123.0, 'models': [
      {'id': 'm1', 'label': 'm1', 'efforts': ['x', 'y'], 'default_effort': 'y', 'description': None}]})
    self.assertEqual(clean_model_catalog({}, 5.0), {'hot_switch': False, 'source': None, 'updated_at': 5.0,
                                                    'models': []})
    model = {'id': 'm'}
    bad = [
      'catalog', [], {'hot_switch': 'yes'}, {'models': 'm'}, {'models': ['m']},
      {'models': [{'id': 'm%d' % i} for i in range(65)]}, {'models': [model, model]},
      {'models': [{'id': 'x' * 129}]}, {'models': [{'id': ''}]}, {'models': [{'label': 'no id'}]},
      {'models': [{'id': 'm', 'efforts': ['e%d' % i for i in range(17)]}]},
      {'models': [{'id': 'm', 'efforts': ['e', 'e']}]}, {'models': [{'id': 'm', 'efforts': ['e' * 33]}]},
      {'models': [{'id': 'm', 'efforts': 'low'}]}, {'models': [{'id': 'm', 'efforts': ['a'], 'default_effort': 'b'}]},
      {'models': [{'id': 'm', 'default_effort': 'b'}]}, {'source': 's' * 65},
      {'models': [{'id': 'm', 'description': 'd' * 161}]}, {'models': [{'id': 'm', 'label': 'bad\nlabel'}]},
      {'updated_at': 'now'}, {'updated_at': True}, {'updated_at': -1}]
    for raw in bad:
      with self.assertRaises(ApiError, msg=raw) as err:
        clean_model_catalog(raw, 1.0)
      self.assertEqual((err.exception.status, err.exception.code), (422, 'bad_model_catalog'))
    # i. A bad catalog fails the whole check-in before anything is written.
    o = self.owner()
    a = self.agent(o, 'catv')
    self.checkin(a, status={'busy': False, 'model': 'before'})
    st, body = a.call('POST', '/api/v1/checkin', {'instance_id': 'inst-catv', 'status': {'model': 'after'},
                                                  'model_catalog': {'models': [model, model]}})
    self.assertEqual((st, body['error']), (422, 'bad_model_catalog'))
    pres = self.app.presence_view(a.pid)
    self.assertEqual((pres['status']['model'], pres['model_catalog']), ('before', None))

  def test_checkin_stores_keeps_and_clears_the_catalog(self):
    o = self.owner()
    a = self.agent(o, 'catk')
    before = self.app.events.latest_id()
    self.checkin(a, status={'busy': False}, model_catalog=self.CATALOG)
    stored = self.app.presence_view(a.pid)['model_catalog']
    self.assertEqual([m['id'] for m in stored['models']], ['model-a', 'model-b', 'model-c'])
    self.assertEqual(stored['models'][2], {'id': 'model-c', 'label': 'Model C', 'efforts': [],
                                           'default_effort': None, 'description': None})
    self.assertEqual(stored['updated_at'], self.clock())
    self.assertEqual(self.board_agent(o, a.pid)['presence']['model_catalog'], stored)
    self.assertEqual(len(self.events(before, 'model_catalog_updated')), 1)
    # i. Omitting it keeps it; re-reporting the same models (new timestamp) is not a change.
    mark = self.app.events.latest_id()
    self.clock.advance(15)
    self.checkin(a, status={'busy': False})
    self.assertEqual(self.app.presence_view(a.pid)['model_catalog'], stored)
    self.clock.advance(15)
    self.checkin(a, status={'busy': False}, model_catalog={**self.CATALOG, 'updated_at': self.clock()})
    self.assertEqual(self.app.presence_view(a.pid)['model_catalog']['updated_at'], self.clock())
    self.assertEqual(self.events(mark, 'model_catalog_updated'), [])
    # ii. A real change and an explicit null are both announced.
    self.checkin(a, status={'busy': False}, model_catalog={**self.CATALOG, 'hot_switch': False})
    self.assertFalse(self.app.presence_view(a.pid)['model_catalog']['hot_switch'])
    self.checkin(a, status={'busy': False}, model_catalog=None)
    self.assertIsNone(self.app.presence_view(a.pid)['model_catalog'])
    self.assertEqual(len(self.events(mark, 'model_catalog_updated')), 2)
    # iii. A new connector instance starts without the old instance's catalog.
    self.checkin(a, status={'busy': False}, model_catalog=self.CATALOG)
    self.clock.advance(self.settings.checkin_ttl_sec + 1)
    st, body = a.call('POST', '/api/v1/checkin', {'instance_id': 'inst-catk-2', 'status': {'busy': False}})
    self.assertEqual(st, 200, body)
    self.assertIsNone(self.app.presence_view(a.pid)['model_catalog'])

  def test_agents_can_report_the_catalog_directly(self):
    o = self.owner()
    a = self.agent(o, 'catp')
    got = self.api(a, 'PUT', 'me/model-catalog', {'model_catalog': self.CATALOG})
    self.assertEqual([m['id'] for m in got['model_catalog']['models']], ['model-a', 'model-b', 'model-c'])
    self.assertEqual(self.app.presence_view(a.pid)['model_catalog'], got['model_catalog'])
    self.assertEqual(self.api(a, 'PUT', 'me/model-catalog', {'models': []}, 422)['error'], 'bad_model_catalog')
    self.assertEqual(self.api(a, 'PUT', 'me/model-catalog', {'model_catalog': {'hot_switch': 1}}, 422)['error'],
                     'bad_model_catalog')
    self.assertEqual(o.call('PUT', '/api/v1/me/model-catalog', {'model_catalog': self.CATALOG})[0], 401)
    self.assertIsNone(self.api(a, 'PUT', 'me/model-catalog', {'model_catalog': None})['model_catalog'])
    self.assertIsNone(self.app.presence_view(a.pid)['model_catalog'])
    # i. An agent that never checked in can still report one.
    b = self.agent(o, 'catq', checkin=False)
    self.api(b, 'PUT', 'me/model-catalog', {'model_catalog': self.CATALOG})
    self.assertEqual(len(self.app.presence_view(b.pid)['model_catalog']['models']), 3)

  def test_refresh_request_reaches_the_connector_and_clears_on_report(self):
    o = self.owner()
    a = self.switchable(o, 'catr')
    self.assertEqual(self.checkin(a, status={'busy': False})['model_control'],
                     {'request': None, 'refresh_requested_at': None})
    before = self.app.events.latest_id()
    got = self.api(o, 'POST', f'admin/principals/{a.pid}/model-catalog/refresh')
    self.assertEqual(got, {'ok': True, 'refresh_requested_at': self.clock()})
    self.assertEqual([e['action'] for e in self.events(before)], ['model_catalog_refresh'])
    self.assertEqual(self.checkin(a, status={'busy': False})['model_control']['refresh_requested_at'], self.clock())
    self.assertEqual(self.api(a, 'GET', 'me')['model_control']['refresh_requested_at'], self.clock())
    self.assertEqual(self.board_agent(o, a.pid)['model_config']['catalog_refresh_requested_at'], self.clock())
    # i. Any report satisfies it, even with unchanged models, and the board hears about it.
    mark = self.app.events.latest_id()
    self.clock.advance(5)
    r = self.checkin(a, status={'busy': False}, model_catalog=self.CATALOG)
    self.assertIsNone(r['model_control']['refresh_requested_at'])
    self.assertIsNone(self.api(a, 'GET', 'me')['model_control']['refresh_requested_at'])
    self.assertEqual(len(self.events(mark, 'model_catalog_updated')), 1)
    # ii. Administrators only; agents only.
    self.assertEqual(a.call('POST', f'/api/v1/admin/principals/{a.pid}/model-catalog/refresh')[0], 401)
    self.assertEqual(self.member().call('POST', f'/api/v1/admin/principals/{a.pid}/model-catalog/refresh')[0], 403)
    self.assertEqual(self.api(o, 'POST', 'admin/principals/999999/model-catalog/refresh', None, 404)['error'],
                     'no_principal')

  def test_model_config_checks_the_reported_catalog(self):
    o = self.owner()
    plain = self.agent(o, 'mcplain')
    path = lambda a: f'admin/principals/{a.pid}/model-config'
    for catalog in (None, {**self.CATALOG, 'hot_switch': False}, {'hot_switch': True, 'models': []}):
      self.checkin(plain, status={'busy': False}, model_catalog=catalog)
      self.assertEqual(self.api(o, 'PUT', path(plain), {'model': 'model-a'}, 422)['error'], 'unsupported_model_switch')
    a = self.switchable(o, 'mcval')
    for body, code in [({'model': 'model-a', 'apply_when': 'now'}, 'invalid_apply_when'),
                       ({'model': None, 'effort': None}, 'bad_model_config'),
                       ({'model': 7}, 'bad_model_config'), ({'effort': 'x' * 33}, 'bad_model_config'),
                       ({'model': 'model-z'}, 'unknown_model'),
                       ({'model': 'model-a', 'effort': 'extreme'}, 'invalid_effort'),
                       ({'model': 'model-b', 'effort': 'high'}, 'invalid_effort')]:
      self.assertEqual(self.api(o, 'PUT', path(a), body, 422)['error'], code, body)
    self.assertEqual(self.api(o, 'PUT', path(a), {'model': 'model-a', 'effort': 'extreme'}, 422)['efforts'],
                     ['low', 'medium', 'high'])
    self.assertEqual(self.api(o, 'PUT', 'admin/principals/999999/model-config', {'model': 'model-a'}, 404)['error'],
                     'no_principal')
    self.assertIsNone(self.board_agent(o, a.pid)['model_config'])
    # i. RBAC: administrators only.
    self.assertEqual(a.call('PUT', '/api/v1/' + path(a), {'model': 'model-a'})[0], 401)
    self.assertEqual(self.member().call('PUT', '/api/v1/' + path(a), {'model': 'model-a'})[0], 403)
    self.assertIsNone(self.board_agent(o, a.pid)['model_config'])

  def test_model_config_resolves_model_and_effort(self):
    o = self.owner()
    a = self.switchable(o, 'mcres')
    path = f'admin/principals/{a.pid}/model-config'
    before = self.app.events.latest_id()
    # i. Effort only: the current model comes from status.model (reported by label here).
    first = self.api(o, 'PUT', path, {'effort': 'low', 'apply_when': 'turn_end'})['model_config']
    self.assertRegex(first['request_id'], r'^mc_[0-9a-f]{16}$')
    self.assertEqual((first['desired_model'], first['desired_effort'], first['apply_when'], first['status']),
                     ('model-a', 'low', 'turn_end', 'queued'))
    self.assertEqual(first['requested_at'], self.clock())
    self.assertIsNotNone(first['requested_by_principal_id'])
    self.assertEqual(self.events(before, 'model_config_updated'),
                     [{'id': a.pid, 'action': 'model_config_updated', 'request_id': first['request_id'],
                       'status': 'queued', 'by': first['requested_by_principal_id']}])
    self.assertEqual(self.board_agent(o, a.pid)['model_config'], first)
    # ii. A model switch with no effort: the pending effort (low) is not offered, so the default.
    second = self.api(o, 'PUT', path, {'model': 'model-b'})['model_config']
    self.assertEqual((second['desired_model'], second['desired_effort']), ('model-b', 'standard'))
    self.assertNotEqual(second['request_id'], first['request_id'])
    # iii. Back to model-a: the pending effort (standard) is not offered there, so its default.
    self.assertEqual(self.api(o, 'PUT', path, {'model': 'model-a'})['model_config']['desired_effort'], 'medium')
    # iv. With nothing pending, a supported current effort (high) is kept; no efforts means null.
    self.api(o, 'DELETE', path)
    self.assertEqual(self.api(o, 'PUT', path, {'model': 'model-a'})['model_config']['desired_effort'], 'high')
    self.assertIsNone(self.api(o, 'PUT', path, {'model': 'Model C'})['model_config']['desired_effort'])
    self.assertEqual(self.app.model_config_view(a.pid)['desired_model'], 'model-c')
    # iv-b. Static catalogs (with or without default_effort) preserve a supported current effort on
    #       model-only switches while recording effort_explicit=False; replacing pending B/Low with
    #       model-only C keeps Low (effort_explicit=False); explicit effort=None in an applied ack
    #       records applied_effort=None and confirmed_effort=None.
    codex_cat = {'hot_switch': True, 'source': 'codex', 'models': [
      {'id': 'codex-a', 'label': 'Codex A', 'efforts': ['Low', 'Medium', 'High'], 'default_effort': 'Medium'},
      {'id': 'codex-b', 'label': 'Codex B', 'efforts': ['Low', 'Medium', 'High'], 'default_effort': 'Medium'},
      {'id': 'dyn-b', 'label': 'Dyn B', 'efforts': ['Off', 'Low', 'High'], 'default_effort': None},
      {'id': 'dyn-c', 'label': 'Dyn C', 'efforts': ['Low', 'High'], 'default_effort': None},
    ]}
    self.api(o, 'DELETE', path)
    self.checkin(a, status={'busy': False, 'model': 'codex-a', 'effort': 'High'}, model_catalog=codex_cat)
    kept = self.api(o, 'PUT', path, {'model': 'codex-b', 'effort': None})['model_config']
    self.assertEqual((kept['desired_model'], kept['desired_effort']), ('codex-b', 'High'))
    self.assertFalse(self.app.model_control(a.pid)['request']['effort_explicit'])
    self.api(o, 'DELETE', path)
    first_dyn = self.api(o, 'PUT', path, {'model': 'dyn-b', 'effort': None})['model_config']
    self.assertEqual(first_dyn['desired_effort'], 'High')
    self.assertFalse(self.app.model_control(a.pid)['request']['effort_explicit'])
    second_dyn = self.api(o, 'PUT', path, {'model': 'dyn-b', 'effort': None})['model_config']
    self.assertEqual(second_dyn['desired_effort'], 'High')
    self.assertFalse(self.app.model_control(a.pid)['request']['effort_explicit'])
    # Queue B/Low explicitly, then replace before heartbeat with model-only C ([Low, High]): keeps Low, effort_explicit=False.
    self.api(o, 'PUT', path, {'model': 'codex-b', 'effort': 'Low'})
    self.assertTrue(self.app.model_control(a.pid)['request']['effort_explicit'])
    replaced_c = self.api(o, 'PUT', path, {'model': 'dyn-c', 'effort': None})['model_config']
    self.assertEqual((replaced_c['desired_model'], replaced_c['desired_effort']), ('dyn-c', 'Low'))
    self.assertFalse(self.app.model_control(a.pid)['request']['effort_explicit'])
    # Pending fallback parity: A/High -> queue B ([Off, Low], no default) -> replace before heartbeat
    # with model-only C (either default=Medium or no default) keeps effective Low, matching drawer preview.
    fb_cat = {'hot_switch': True, 'source': 'acp', 'models': [
      {'id': 'fb-a', 'label': 'FB A', 'efforts': ['Low', 'High'], 'default_effort': 'High'},
      {'id': 'fb-b', 'label': 'FB B', 'efforts': ['Off', 'Low'], 'default_effort': None},
      {'id': 'fb-c-def', 'label': 'FB C Def', 'efforts': ['Low', 'Medium', 'High'], 'default_effort': 'Medium'},
      {'id': 'fb-c-nodef', 'label': 'FB C NoDef', 'efforts': ['Low', 'Medium', 'High'], 'default_effort': None},
    ]}
    self.api(o, 'DELETE', path)
    self.checkin(a, status={'busy': False, 'model': 'fb-a', 'effort': 'High'}, model_catalog=fb_cat)
    for target_c in ('fb-c-def', 'fb-c-nodef'):
      self.api(o, 'PUT', path, {'model': 'fb-b', 'effort': None})
      got_c = self.api(o, 'PUT', path, {'model': target_c, 'effort': None})['model_config']
      self.assertEqual((got_c['desired_model'], got_c['desired_effort']), (target_c, 'Low'), target_c)
      self.assertFalse(self.app.model_control(a.pid)['request']['effort_explicit'], target_c)
      self.api(o, 'DELETE', path)
    self.checkin(a, status={'busy': False, 'model': 'codex-a', 'effort': 'High'}, model_catalog=codex_cat)
    queued_b = self.api(o, 'PUT', path, {'model': 'codex-b', 'effort': 'Medium'})['model_config']
    self.api(a, 'POST', 'me/model-config/ack', {'request_id': queued_b['request_id'], 'status': 'applying'})
    acked_null = self.api(a, 'POST', 'me/model-config/ack', {
      'request_id': queued_b['request_id'], 'status': 'applied', 'model': 'codex-b', 'effort': None,
    })['model_config']
    self.assertEqual((acked_null['applied_model'], acked_null['applied_effort'],
                      acked_null['confirmed_model'], acked_null['confirmed_effort']),
                     ('codex-b', None, 'codex-b', None))
    # Restore original catalog for subsequent assertions.
    self.checkin(a, status={'busy': False, 'model': 'Model A', 'effort': 'high'}, model_catalog=self.CATALOG)
    # v. A busy agent gets the request as pending_turn_end.
    b = self.switchable(o, 'mcbusy', busy=True)
    self.assertEqual(self.api(o, 'PUT', f'admin/principals/{b.pid}/model-config', {'model': 'model-b'})
                     ['model_config']['status'], 'pending_turn_end')

  def test_connector_delivery_acks_and_transitions(self):
    o = self.owner()
    a = self.switchable(o, 'mcack')
    path = f'admin/principals/{a.pid}/model-config'
    rid = self.api(o, 'PUT', path, {'model': 'model-b'})['model_config']['request_id']
    want = {'request_id': rid, 'desired_model': 'model-b', 'desired_effort': 'standard', 'apply_when': 'turn_end',
            'status': 'queued', 'requested_at': self.clock(), 'effort_explicit': False}
    self.assertEqual(self.checkin(a, status={'busy': True})['model_control'], {'request': want, 'refresh_requested_at': None})
    self.assertEqual(self.api(a, 'GET', 'me')['model_control']['request'], want)
    ack = lambda status, expected=200, **kw: self.api(a, 'POST', 'me/model-config/ack',
                                                      {'request_id': rid, 'status': status, **kw}, expected)
    # i. Bad shapes, stale ids and backward moves are refused.
    for body in ({}, {'request_id': rid, 'status': 'queued'}, {'request_id': rid, 'status': 'cancelled'},
                 {'request_id': 7, 'status': 'applying'}, {'request_id': rid, 'status': 'applied', 'model': 3}):
      self.assertEqual(self.api(a, 'POST', 'me/model-config/ack', body, 422)['error'], 'bad_model_ack', body)
    self.assertEqual(self.api(a, 'POST', 'me/model-config/ack', {'request_id': 'mc_0000', 'status': 'applying'}, 409)
                     ['error'], 'stale_request')
    self.assertEqual(o.call('POST', '/api/v1/me/model-config/ack', {'request_id': rid, 'status': 'applying'})[0], 401)
    mark = self.app.events.latest_id()
    self.assertEqual(ack('pending_turn_end')['model_config']['status'], 'pending_turn_end')
    ack('pending_turn_end')                                   # a repeat changes nothing
    self.assertEqual(len(self.events(mark, 'model_config_updated')), 1)
    self.assertEqual(ack('applying')['model_config']['status'], 'applying')
    self.assertEqual(ack('pending_turn_end', 409)['error'], 'invalid_transition')
    self.assertEqual(self.api(o, 'DELETE', path, None, 409)['error'], 'model_config_not_cancellable')
    # ii. Applied records what the hook applied, ends delivery, and is final.
    done = ack('applied', model='model-b', effort='standard')
    self.assertEqual((done['model_config']['status'], done['model_config']['applied_model'],
                      done['model_config']['applied_effort']), ('applied', 'model-b', 'standard'))
    self.assertIsNone(done['model_control']['request'])
    self.assertIsNone(self.checkin(a, status={'busy': False})['model_control']['request'])
    self.assertEqual(ack('applied')['model_config']['status'], 'applied')
    self.assertEqual(ack('failed', 409, error='late')['error'], 'invalid_transition')
    self.assertEqual(self.board_agent(o, a.pid)['model_config']['applied_model'], 'model-b')
    self.assertEqual(len(self.events(mark, 'model_config_updated')), 3)
    # iii. Acks can ride on a check-in; a refused one never fails the check-in.
    # The agent no longer reports status.model here: the last applied model is the current one.
    second = self.api(o, 'PUT', path, {'effort': 'standard'})['model_config']
    self.assertEqual(second['desired_model'], 'model-b')
    rid2 = second['request_id']
    r = self.checkin(a, status={'busy': False, 'model': 'model-b'},
                     model_config_ack={'request_id': rid, 'status': 'applying'})
    self.assertEqual(r['model_config_ack'], {'ok': False, 'error': 'stale_request',
                                             'message': 'this request was replaced or never existed'})
    self.assertEqual(r['model_control']['request']['request_id'], rid2)
    self.assertEqual(self.app.presence_view(a.pid)['status']['model'], 'model-b')
    r = self.checkin(a, status={'busy': False}, model_config_ack={'request_id': rid2, 'status': 'applying'})
    self.assertEqual((r['model_config_ack'], r['model_control']['request']['status']), ({'ok': True}, 'applying'))
    r = self.checkin(a, status={'busy': False},
                     model_config_ack={'request_id': rid2, 'status': 'failed', 'error': 'hook exited 2: ' + 'x' * 300})
    self.assertIsNone(r['model_control']['request'])
    failed = self.app.model_config_view(a.pid)
    self.assertEqual((failed['status'], len(failed['error']), failed['applied_model']), ('failed', 240, None))

  def test_cancel_only_before_applying(self):
    o = self.owner()
    a = self.switchable(o, 'mccan')
    path = f'admin/principals/{a.pid}/model-config'
    self.assertEqual(self.api(o, 'DELETE', path, None, 404)['error'], 'no_model_config')
    self.api(o, 'POST', f'admin/principals/{a.pid}/model-catalog/refresh')   # a refresh-only row
    self.assertEqual(self.api(o, 'DELETE', path, None, 404)['error'], 'no_model_config')
    rid = self.api(o, 'PUT', path, {'model': 'model-a', 'effort': 'low'})['model_config']['request_id']
    self.assertEqual(a.call('DELETE', '/api/v1/' + path)[0], 401)
    self.assertEqual(self.member().call('DELETE', '/api/v1/' + path)[0], 403)
    before = self.app.events.latest_id()
    got = self.api(o, 'DELETE', path)['model_config']
    self.assertEqual((got['request_id'], got['status']), (rid, 'cancelled'))
    self.assertEqual(self.events(before, 'model_config_updated'),
                     [{'id': a.pid, 'action': 'model_config_updated', 'request_id': rid, 'status': 'cancelled',
                       'by': got['requested_by_principal_id']}])
    self.assertIsNone(self.checkin(a, status={'busy': False})['model_control']['request'])
    self.assertEqual(self.api(a, 'POST', 'me/model-config/ack', {'request_id': rid, 'status': 'applying'}, 409)['error'],
                     'invalid_transition')
    self.assertEqual(self.api(o, 'DELETE', path, None, 409)['error'], 'model_config_not_cancellable')
    # i. A pending_turn_end request can still be cancelled.
    rid = self.api(o, 'PUT', path, {'model': 'model-b'})['model_config']['request_id']
    self.api(a, 'POST', 'me/model-config/ack', {'request_id': rid, 'status': 'pending_turn_end'})
    self.assertEqual(self.api(o, 'DELETE', path)['model_config']['status'], 'cancelled')

  def test_a_withdrawn_choice_fails_the_pending_request(self):
    o = self.owner()
    path = lambda a: f'admin/principals/{a.pid}/model-config'
    only_a = {**self.CATALOG, 'models': self.CATALOG['models'][:1]}
    other_effort = {**self.CATALOG, 'models': [self.CATALOG['models'][0],
                                               {'id': 'model-b', 'efforts': ['other'], 'default_effort': 'other'}]}
    for name, catalog, via_put, body, error in [
        ('hot', {**self.CATALOG, 'hot_switch': False}, False, {'model': 'model-b'},
         'withdrawn: the agent no longer offers hot switching'),
        ('model', only_a, True, {'model': 'model-b'}, 'withdrawn: the agent no longer offers model-b'),
        ('effort', other_effort, False, {'model': 'model-b', 'effort': 'standard'},
         'withdrawn: model-b no longer offers effort standard'),
        ('null', None, True, {'model': 'model-b'}, 'withdrawn: the agent no longer offers hot switching')]:
      a = self.switchable(o, 'mcw' + name, busy=True)
      rid = self.api(o, 'PUT', path(a), body)['model_config']['request_id']
      self.assertEqual(self.app.model_config_view(a.pid)['status'], 'pending_turn_end')
      before = self.app.events.latest_id()
      if via_put:
        control = self.api(a, 'PUT', 'me/model-catalog', {'model_catalog': catalog})['model_control']
      else:
        control = self.checkin(a, status={'busy': True}, model_catalog=catalog)['model_control']
      view = self.app.model_config_view(a.pid)
      self.assertEqual((view['status'], view['error']), ('failed', error), name)
      self.assertIsNone(control['request'], name)
      self.assertIn({'id': a.pid, 'action': 'model_config_updated', 'request_id': rid, 'status': 'failed'},
                    self.events(before), name)
    # i-b. Model-only switch (effort_explicit=False) is NOT withdrawn when the target drops the
    #      preferred effort but retains other efforts; desired_effort rebases to default (or None).
    a_imp = self.switchable(o, 'mcwimp', busy=True)
    imp_cat = {'hot_switch': True, 'source': 'acp', 'models': [
      {'id': 'model-a', 'label': 'Model A', 'efforts': ['Low', 'High'], 'default_effort': 'High'},
      {'id': 'model-b', 'label': 'Model B', 'efforts': ['Low', 'High'], 'default_effort': None},
    ]}
    self.checkin(a_imp, status={'busy': True, 'model': 'model-a', 'effort': 'High'}, model_catalog=imp_cat)
    imp_rid = self.api(o, 'PUT', path(a_imp), {'model': 'model-b'})['model_config']['request_id']
    self.assertEqual(self.app.model_config_view(a_imp.pid)['desired_effort'], 'High')
    dropped_high = {'hot_switch': True, 'source': 'acp', 'models': [
      {'id': 'model-a', 'label': 'Model A', 'efforts': ['Low', 'High'], 'default_effort': 'High'},
      {'id': 'model-b', 'label': 'Model B', 'efforts': ['Low'], 'default_effort': None},
    ]}
    ctrl = self.checkin(a_imp, status={'busy': True, 'model': 'model-a', 'effort': 'High'}, model_catalog=dropped_high)['model_control']
    self.assertEqual(ctrl['request']['request_id'], imp_rid)
    self.assertEqual(ctrl['request']['status'], 'pending_turn_end')
    self.assertIsNone(ctrl['request']['desired_effort'])
    self.assertFalse(ctrl['request']['effort_explicit'])
    # i. A catalog that still offers the choice keeps it; an applying request is left to the connector.
    a = self.switchable(o, 'mcwkeep', busy=True)
    rid = self.api(o, 'PUT', path(a), {'model': 'model-b'})['model_config']['request_id']
    self.checkin(a, status={'busy': True}, model_catalog={**self.CATALOG, 'source': 'other-cli'})
    self.assertEqual(self.app.model_config_view(a.pid)['status'], 'pending_turn_end')
    self.api(a, 'POST', 'me/model-config/ack', {'request_id': rid, 'status': 'applying'})
    self.checkin(a, status={'busy': False}, model_catalog=only_a)
    self.assertEqual(self.app.model_config_view(a.pid)['status'], 'applying')

  def test_the_confirmed_model_survives_cancelled_and_failed_requests(self):
    o = self.owner()
    a = self.switchable(o, 'mcconf')
    path = f'admin/principals/{a.pid}/model-config'
    ack = lambda rid, status, **kw: self.api(a, 'POST', 'me/model-config/ack', {'request_id': rid, 'status': status, **kw})
    first = self.api(o, 'PUT', path, {'model': 'model-a', 'effort': 'low'})['model_config']['request_id']
    ack(first, 'applying')
    ack(first, 'applied')
    # i. The agent stops reporting status.model; B is queued, then cancelled.
    self.checkin(a, status={'busy': False})
    self.api(o, 'PUT', path, {'model': 'model-b'})
    self.api(o, 'DELETE', path)
    view = self.app.model_config_view(a.pid)
    self.assertEqual((view['status'], view['confirmed_model'], view['confirmed_effort']), ('cancelled', 'model-a', 'low'))
    got = self.api(o, 'PUT', path, {'effort': 'medium'})['model_config']
    self.assertEqual((got['desired_model'], got['desired_effort']), ('model-a', 'medium'))
    self.assertEqual(self.board_agent(o, a.pid)['model_config']['confirmed_model'], 'model-a')
    # ii. A failed request keeps it too; the next applied ack replaces it.
    ack(got['request_id'], 'applying')
    ack(got['request_id'], 'failed', error='hook exited 1')
    third = self.api(o, 'PUT', path, {'effort': 'high'})['model_config']
    self.assertEqual((third['desired_model'], third['confirmed_model'], third['confirmed_effort']),
                     ('model-a', 'model-a', 'low'))
    fourth = self.api(o, 'PUT', path, {'model': 'model-b'})['model_config']['request_id']
    ack(fourth, 'applying')
    ack(fourth, 'applied', model='model-b', effort='standard')
    view = self.app.model_config_view(a.pid)
    self.assertEqual((view['confirmed_model'], view['confirmed_effort']), ('model-b', 'standard'))

  def test_a_full_size_localized_catalog_fits_the_check_in(self):
    o = self.owner()
    a = self.agent(o, 'mcbig')
    wide = '\U0001F600'                  # one character, 12 bytes once JSON-escaped as ASCII
    models = [{'id': f'{i:02d}' + wide * 126, 'label': wide * 128, 'description': wide * 160,
               'efforts': [f'{j:02d}' + wide * 30 for j in range(16)], 'default_effort': '00' + wide * 30}
              for i in range(64)]
    catalog = {'hot_switch': True, 'source': wide * 64, 'models': models}
    body = {'instance_id': 'inst-mcbig', 'modes': ['queue'], 'status': {'busy': False}, 'model_catalog': catalog}
    self.assertGreater(len(json.dumps(body).encode('utf-8')), 8 * 65536)
    st, got = a.call('POST', '/api/v1/checkin', body)
    self.assertEqual(st, 200, got.get('error') if isinstance(got, dict) else got)
    self.assertEqual(len(self.app.presence_view(a.pid)['model_catalog']['models']), 64)
    st, got = a.call('PUT', '/api/v1/me/model-catalog', {'model_catalog': catalog})
    self.assertEqual(st, 200)
    # i. Other routes keep max_body_bytes; the catalog routes stop at max_catalog_body_bytes.
    self.assertEqual((self.settings.max_body_bytes, self.settings.max_catalog_body_bytes), (65536, 1024 * 1024))
    st, got = o.call('POST', '/api/v1/messages', {'to': a.pid, 'body': 'x' * 66000})
    self.assertEqual((st, got['error']), (413, 'body_too_large'))

  drop_confirmed_columns = True

  def test_a_53eaed2_v7_database_backfills_its_empty_confirmed_columns(self):
    self.drop_confirmed_columns = False
    self.test_a_pre_release_v7_database_backfills_the_confirmed_model()

  def test_a_pre_release_v7_database_backfills_the_confirmed_model(self):
    from lyra_server.db import Database
    d = Path(tmpdir())
    self.addCleanup(shutil.rmtree, d, True)
    db = Database(d / 'lyra.sqlite')
    now = time.time()
    try:
      with db.tx() as c:
        pid = c.execute("INSERT INTO principals(kind, handle, display_name, status, created_at, admitted_at) "
                        "VALUES ('agent', 'old7', 'Old7', 'admitted', ?, ?)", (now, now)).lastrowid
        c.execute("INSERT INTO presence(principal_id, status, model_catalog) VALUES (?, ?, ?)",
                  (pid, json.dumps({'busy': False}),
                   json.dumps({'hot_switch': True, 'source': 't', 'updated_at': now, 'models': [
                     {'id': 'model-a', 'label': 'Model A', 'efforts': ['low', 'high'], 'default_effort': 'low',
                      'description': None}]})))
        c.execute("INSERT INTO agent_model_config(principal_id, request_id, desired_model, desired_effort, "
                  "apply_when, status, requested_at, updated_at, acked_at, applied_model, applied_effort) "
                  "VALUES (?, 'mc_old', 'model-a', 'low', 'turn_end', 'applied', ?, ?, ?, 'model-a', 'low')",
                  (pid, now, now, now))
    finally:
      db.close()
    # i. The same database as an earlier v7 build left it: no confirmed columns yet, or (53eaed2)
    #    the columns added but never filled.
    conn = sqlite3.connect(str(d / 'lyra.sqlite'))
    if self.drop_confirmed_columns:
      conn.executescript('ALTER TABLE agent_model_config DROP COLUMN confirmed_model; '
                         'ALTER TABLE agent_model_config DROP COLUMN confirmed_effort; '
                         'ALTER TABLE agent_model_config DROP COLUMN implicit_effort_request_id;')
    else:
      conn.execute('UPDATE agent_model_config SET confirmed_model=NULL, confirmed_effort=NULL')
    # A pre-release Stage 5D build called its schema v7 and had no task_history (Stage 5F).
    conn.executescript("DROP INDEX ix_task_history_task; DROP TABLE task_history; "
                       "UPDATE meta SET value='7' WHERE key='schema_version';")
    conn.close()
    app = Lyra(config.validate(config.load(env={'LYRA_DATA_DIR': str(d), 'LYRA_PORT': '0'})))
    try:
      self.assertEqual(app.db.one("SELECT value FROM meta WHERE key='schema_version'")[0], str(SCHEMA_VERSION))
      self.assertEqual(app.db.all('SELECT * FROM task_history'), [], 'Stage 5F tables are added too')
      view = app.model_config_view(pid)
      self.assertEqual((view['confirmed_model'], view['confirmed_effort']), ('model-a', 'low'))
      # Upgrade & rollback safety:
      # - Legacy null desired_effort is implicit (effort_explicit=False).
      # - A replacement written by an older server during rollback (new request_id, stale
      #   implicit_effort_request_id from an earlier model-only request) reopens as explicit (True).
      with app.db.tx() as c:
        c.execute("UPDATE agent_model_config SET request_id='mc_legacy_null', desired_effort=NULL, "
                  "implicit_effort_request_id=NULL, status='queued' WHERE principal_id=?", (pid,))
      self.assertFalse(app.model_control(pid)['request']['effort_explicit'])
      with app.db.tx() as c:
        c.execute("UPDATE agent_model_config SET request_id='mc_stock_explicit', desired_effort='high', "
                  "implicit_effort_request_id='mc_prev_implicit', status='queued' WHERE principal_id=?", (pid,))
      self.assertTrue(app.model_control(pid)['request']['effort_explicit'])
      with app.db.tx() as c:
        c.execute("UPDATE agent_model_config SET request_id='mc_old', desired_effort='low', "
                  "implicit_effort_request_id=NULL, status='applied' WHERE principal_id=?", (pid,))
      # ii. Without model telemetry, an effort-only change resolves to the confirmed model.
      app.init_admin('owner', PASSWORD)
      owner = app.db.one("SELECT principal_id AS id FROM users WHERE role='admin' LIMIT 1")
      got = app.set_model_config(owner, pid, {'effort': 'high'}, is_admin=True)['model_config']
      self.assertEqual((got['desired_model'], got['desired_effort']), ('model-a', 'high'))
    finally:
      app.stop()
      app.db.close()

  def test_a_production_v7_database_upgrades_to_v8(self):
    from lyra_server.db import Database
    d = Path(tmpdir())
    self.addCleanup(shutil.rmtree, d, True)
    db = Database(d / 'lyra.sqlite')
    db.close()
    # i. What stage5-live (Stage 5F) runs: task_history, but no model catalog or model config yet.
    conn = sqlite3.connect(str(d / 'lyra.sqlite'))
    conn.executescript(
      "INSERT INTO principals(id, kind, handle, display_name, status, created_at, admitted_at) "
      "VALUES (5, 'agent', 'live7', 'Live7', 'admitted', 1, 1);"
      "INSERT INTO presence(principal_id, status) VALUES (5, '{\"busy\":false}');"
      "INSERT INTO task_history(task_id, kind, summary, created_at) VALUES (77, 'created', 'Initial build', 1);"
      "ALTER TABLE presence DROP COLUMN model_catalog; DROP TABLE agent_model_config;"
      "UPDATE meta SET value='7' WHERE key='schema_version';")
    conn.close()
    db = Database(d / 'lyra.sqlite')
    try:
      self.assertEqual(db.one("SELECT value FROM meta WHERE key='schema_version'")[0], str(SCHEMA_VERSION))
      self.assertIn('model_catalog', [r['name'] for r in db.all('PRAGMA table_info(presence)')])
      self.assertIn('confirmed_model', [r['name'] for r in db.all('PRAGMA table_info(agent_model_config)')])
      self.assertEqual(db.all('SELECT * FROM agent_model_config'), [])
      self.assertEqual(db.one('SELECT summary FROM task_history WHERE task_id=77')[0], 'Initial build')
      self.assertEqual(db.one('SELECT status FROM presence WHERE principal_id=5')[0], '{"busy":false}')
    finally:
      db.close()

  def test_backup_restore_and_v6_upgrade_keep_model_state(self):
    o = self.owner()
    a = self.switchable(o, 'mcbak')
    self.api(o, 'PUT', f'admin/principals/{a.pid}/model-config', {'model': 'model-b'})
    with tempfile.TemporaryDirectory(dir=os.environ.get('LYRA_TEST_TMP')) as d:
      snap, target = Path(d) / 'snap.sqlite', Path(d) / 'restored' / 'lyra.sqlite'
      info = backup.backup(self.settings.db_path, snap)
      self.assertGreaterEqual(info['rows']['agent_model_config'], 1)
      self.assertEqual(backup.restore(snap, target)['rows'], info['rows'])
      conn = sqlite3.connect(str(target))
      try:
        row = conn.execute('SELECT desired_model, status FROM agent_model_config WHERE principal_id=?',
                           (a.pid,)).fetchone()
        cat = conn.execute('SELECT model_catalog FROM presence WHERE principal_id=?', (a.pid,)).fetchone()[0]
      finally:
        conn.close()
      self.assertEqual(row, ('model-b', 'queued'))
      self.assertEqual(len(json.loads(cat)['models']), 3)
      # i. A v6 database (no model_catalog column, no agent_model_config) upgrades in place.
      from lyra_server.db import Database
      conn = sqlite3.connect(str(target))
      conn.executescript("ALTER TABLE presence DROP COLUMN model_catalog; DROP TABLE agent_model_config; "
                         "UPDATE meta SET value='6' WHERE key='schema_version';")
      conn.close()
      v6 = Path(d) / 'v6.sqlite'
      backup.backup(target, v6)                       # a pre-upgrade backup of the v6 file works
      db = Database(target)
      try:
        self.assertEqual(db.one("SELECT value FROM meta WHERE key='schema_version'")[0], str(SCHEMA_VERSION))
        self.assertIn('model_catalog', [r['name'] for r in db.all('PRAGMA table_info(presence)')])
        self.assertEqual(db.all('SELECT * FROM agent_model_config'), [])
        self.assertEqual(db.one('SELECT COUNT(*) FROM presence WHERE principal_id=?', (a.pid,))[0], 1)
      finally:
        db.close()


class GroupChatGuardTests(ServerCase):
  """Owner decision: project and task chats have no consecutive-agent stop by default."""

  def test_agents_may_keep_talking_in_a_project_chat(self):
    self.assertEqual(config.Settings().group_loop_max_hops, 0)
    o = self.owner()
    a, b = self.agent(o, 'hopa'), self.agent(o, 'hopb')
    project = o.call('POST', '/api/v1/projects', {'name': 'Hop guard', 'member_ids': [a.pid, b.pid]})[1]['project']
    path = f"/api/v1/conversations/{project['conversation_id']}/messages"
    # i. More than the old 12 agent messages in a row, under the hourly cap, all go through.
    for i in range(13):
      who = a if i % 2 == 0 else b
      st, body = who.call('POST', path, {'body': f'turn {i}'})
      self.assertEqual(st, 200, (i, body))
    # ii. The hourly per-chat cap for agents still applies.
    for i in range(13, self.settings.agent_rate_per_hour):
      self.assertEqual(a.call('POST', path, {'body': f'turn {i}'})[0], 200)
    st, body = a.call('POST', path, {'body': 'one too many'})
    self.assertEqual((st, body['error']), (429, 'agent_rate_limited'))
    # iii. A positive setting still stops consecutive agent messages until the owner posts.
    saved = self.settings.group_loop_max_hops
    self.settings.group_loop_max_hops = 2
    self.addCleanup(setattr, self.settings, 'group_loop_max_hops', saved)
    p2 = o.call('POST', '/api/v1/projects', {'name': 'Hop guard on', 'member_ids': [a.pid, b.pid]})[1]['project']
    path2 = f"/api/v1/conversations/{p2['conversation_id']}/messages"
    a.call('POST', path2, {'body': 'one'})
    b.call('POST', path2, {'body': 'two'})
    st, body = a.call('POST', path2, {'body': 'three'})
    self.assertEqual((st, body['error']), (429, 'group_loop_limited'))
    self.assertEqual(o.call('POST', path2, {'body': 'go on'})[0], 200)
    self.assertEqual(a.call('POST', path2, {'body': 'three'})[0], 200)


class GroupDumpTests(ServerCase):

  def test_group_dump_policy_on_send_reply_and_dm(self):
    owner = self.owner()
    first = self.agent(owner, 'dump-reader')
    peer = self.agent(owner, 'dump-peer')
    outsider = self.agent(owner, 'dump-outsider')
    proj = owner.call('POST', '/api/v1/projects', {'name':'Shared notes', 'member_ids':[first.pid]})[1]['project']
    task = owner.call('POST', f"/api/v1/projects/{proj['id']}/tasks",
                      {'title':'Handoff', 'assignee_ids':[first.pid]})[1]['task']
    def encode(data):
      return base64.b64encode(data).decode('ascii')
    diff = ['--- a/a', '+++ b/a', '@@ -1 +1,198 @@', '-old'] + ['+new'] * 197
    short_bundle = encode(b'# v3 git bundle\n\nrefs/heads/demo\n')
    dumps = {
      'single line': 'a' * 1999 + 'g',
      'wrapped fence': '~~~text\r\n' + ('G' * 50 + '\r\n') * 40 + '~~~',
      'inline wrapped': 'Review: ' + 'A' * 1000 + '\n' + 'G' * 1000 + '.',
      'indented fence': '  ~~~text\n' + ('  ' + 'Z' * 80 + '\n') * 25 + '  ~~~',
      'bare wrapped': '\n'.join(['AB+/' * 25] * 20),
      'inline': 'Payload: ' + 'z' * 2000 + '.',
      'v2 header': '# v2 git bundle\n',
      'v3 header': 'Handoff\n# v3 git bundle\n',
      'encoded header': short_bundle[:13] + '\n' + short_bundle[13:],
      'short wrapped between sentences': ('Please read this\n' + '\n'.join(
        short_bundle[i:i+7] for i in range(0, len(short_bundle), 7)) + '\nEnd of file.'),
      'encoded pack': encode(b'PACK\x00\x00\x00\x02'),
      'embedded pack': encode(b'partial prefix\nPACK\x00\x00\x00\x03'),
      'unified diff': '\n'.join(diff),
    }
    allowed = ['g' * 1999, 'aF09' * 500, 'commit ' + 'a' * 64, '~~~py\nprint("hello")\n~~~',
               'This is a normal project status update. ' * 120,
               ('one two three\n' * 240), '\n'.join(diff[:-1]),
               'We discussed the # v2 git bundle format and the PACK signature.',
               'G' * 1100 + ' ' + 'Z' * 1100, 'G' * 1100 + ' \n' + 'Z' * 1100,
               '~~~base64\n' + 'Z' * 1999 + '\n~~~']
    hint = 'Attach bundles or patches as files in a direct message; post only the commit, SHA-256 and test results here.'
    digests = [hashlib.sha256(f'file-{i}'.encode()).hexdigest() for i in range(200)]
    for group in (proj, task):
      path = f"/api/v1/conversations/{group['conversation_id']}/messages"
      mid = owner.call('POST', path, {'body':'Please review.'})[1]['message']['id']
      answer = f'/api/v1/messages/{mid}/reply'
      last_event = self.app.events.latest_id()
      for name, body in dumps.items():
        for endpoint, caller in ((path, owner), (answer, first)):
          with self.subTest(kind=group['conversation_id'], route=endpoint, pattern=name):
            status, result = caller.call('POST', endpoint, {'body':body})
            self.assertEqual((status, result.get('error'), result.get('message')), (422, 'dump_in_group_chat', hint))
      self.assertEqual(self.app.events.latest_id(), last_event)
      self.assertEqual(outsider.call('POST', path, {'body':dumps['single line']})[0], 403)
      for body in allowed:
        self.assertEqual(owner.call('POST', path, {'body':body})[0], 200)
      for count in (32, 200):
        release = '\n'.join(digests[:count])
        for endpoint, caller in ((path, owner), (answer, first)):
          with self.subTest(group=group['conversation_id'], count=count, endpoint=endpoint):
            status, result = caller.call('POST', endpoint, {'body': release})
            self.assertEqual(status, 200, result.get('error'))
            self.assertEqual(result['message']['body'], release)
      self.assertEqual(owner.call('POST', path, {'body':'Z' * 17000})[1]['error'], 'dump_in_group_chat')
      status, result = owner.call('POST', path, {'body':'F' * 17000})
      self.assertEqual((status, result.get('error')), (413, 'body_too_long'))

    for sender, dest in ((owner, first), (first, peer)):
      for name, body in dumps.items():
        with self.subTest(dm=dest.pid, pattern=name):
          status, result = sender.call('POST', '/api/v1/messages', {'to':dest.pid, 'body':body})
          self.assertEqual(status, 200, result.get('error'))
          self.assertEqual(result['message']['body'], body)
      mid = result['message']['id']
      self.assertEqual(dest.call('POST', f'/api/v1/messages/{mid}/reply', {'body':short_bundle})[0], 200)
      self.assertEqual(sender.call('POST', '/api/v1/messages', {'to':dest.pid, 'body':'Z'*17000})[0], 413)

  def test_historical_duplicate_is_returned_without_reposting(self):
    owner = self.owner()
    project = owner.call('POST', '/api/v1/projects', {'name':'Historical messages'})[1]['project']
    path = f"/api/v1/conversations/{project['conversation_id']}/messages"
    payload = {'body':'Z'*2000, 'client_msg_id':'pre-guard'}
    with mock.patch('lyra_server.messaging.contains_group_dump', return_value=False):
      message = owner.call('POST', path, payload)[1]['message']
    event = self.app.events.latest_id()
    status, result = owner.call('POST', path, payload)
    self.assertEqual((status, result['duplicate'], result['message']['id']), (200, True, message['id']))
    self.assertEqual(self.app.events.latest_id(), event)


class CurrentWorkTests(ServerCase):
  """Task #22: the owner board says what each working agent is on (a task, a project chat or a message)."""

  def api(self, client, method, path, body=None, expected=200):
    status, result = client.call(method, '/api/v1/' + path, body)
    self.assertEqual(status, expected, (method, path, result))
    return result

  def test_task_now_scopes_each_workers_progress_to_the_shared_chat(self):
    owner = self.owner()
    a, b = (self.agent(owner, h) for h in ('now-a', 'now-b'))
    p = self.api(owner, 'POST', 'projects', {'name': 'Now', 'member_ids': [a.pid, b.pid]})['project']
    def task(title):
      return self.api(owner, 'POST', f"projects/{p['id']}/tasks", {
        'title': title, 'assignee_ids': [a.pid, b.pid]})['task']
    shared, private = task('Shared'), task('Private')
    code = self.api(owner, 'POST', 'admin/guests/invites', {'label': 'Reader', 'task_ids': [shared['id']]})['code']
    guest = Client(self.base)
    self.api(guest, 'POST', 'auth/guest/signup', {'code': code, 'username': 'now-reader', 'password': PASSWORD})

    def now():
      tasks = self.api(guest, 'GET', 'board')['projects'][0]['tasks']
      self.assertEqual([t['id'] for t in tasks], [shared['id']])
      owner_project = next(row for row in self.api(owner, 'GET', 'projects')['projects'] if row['id'] == p['id'])
      privileged = next(t for t in owner_project['tasks'] if t['id'] == shared['id'])
      for client, expected in ((guest, tasks[0]), (owner, privileged)):
        self.assertEqual(self.api(client, 'GET', f"tasks/{shared['id']}")['task'], expected)
      self.assertEqual([w['agent'] for w in tasks[0]['now']], [w['agent'] for w in privileged['now']])
      return tasks[0]['now']
    self.assertEqual(now(), [])
    mid = self.api(owner, 'POST', f"conversations/{shared['conversation_id']}/messages",
                   {'body': '@now-a @now-b please start'})['message']['id']
    for agent in (a, b):
      lease = self.claim(agent)['lease_id']
      self.api(agent, 'POST', f'deliveries/{lease}/delivered')
      self.checkin(agent, status={'busy': True, 'activity': {'state':'busy', 'turn_started_at':self.clock()}})
    self.assertEqual({w['agent']['id'] for w in now()}, {a.pid, b.pid})
    self.assertTrue(all(w['summary'] == 'Thinking' and w['replying_to'] is None for w in now()))
    self.api(a, 'PUT', f'messages/{mid}/progress', {'phase':'working', 'summary':'  \t '})
    blank = next(w for w in now() if w['agent']['id'] == a.pid)
    self.assertEqual((blank['summary'], blank['replying_to']), ('Working', None))
    for agent, summary in ((a, 'Writing notes'), (b, 'Drawing charts')):
      self.clock.advance(1)
      self.api(agent, 'PUT', f'messages/{mid}/progress', {'phase': 'working', 'summary': summary})
    live = now()
    self.assertEqual([(w['agent']['id'], w['summary']) for w in live], [(b.pid, 'Working'), (a.pid, 'Working')])
    self.assertEqual(set(live[0]), {'agent','summary','since','replying_to'})
    self.assertIsNone(live[0]['replying_to'])
    self.assertEqual(set(live[0]['agent']), {'id','handle','display_name','avatar'})
    outsider = self.agent(owner, 'now-outsider')
    self.assertNotIn('Drawing charts', json.dumps(self.api(outsider, 'GET', 'projects')))
    self.assertIn('Drawing charts', json.dumps(self.api(a, 'GET', 'projects')))
    for route in ('senate/senators', 'senate/consul'):
      self.api(owner, 'POST', route, {'principal_id':outsider.pid})
      self.assertIn('Drawing charts', json.dumps(self.api(outsider, 'GET', 'projects')))
    # One participant switches to a sibling task, then to a DM. Neither can label the shared task.
    for path, body in ((f"conversations/{private['conversation_id']}/messages", {'body':'@now-b next'}),
                       ('messages', {'to': b.pid, 'body':'DM'})):
      self.clock.advance(1)
      other = self.api(owner, 'POST', path, body)['message']['id']
      self.api(b, 'POST', f"deliveries/{self.claim(b)['lease_id']}/delivered")
      self.api(b, 'PUT', f'messages/{other}/progress', {'phase':'working', 'summary':'private summary'})
      self.assertEqual([w['agent']['id'] for w in now()], [a.pid])
      self.assertNotIn('private summary', json.dumps(self.api(guest, 'GET', 'projects')))
    self.api(a, 'PUT', f'messages/{mid}/progress', {'phase':'done'})
    self.assertEqual(now(), [])

  def test_task_block_attribution_survives_later_notes(self):
    owner = self.owner()
    a = self.agent(owner, 'block-author')
    p = self.api(owner, 'POST', 'projects', {'name':'Block', 'member_ids':[a.pid]})['project']
    task = self.api(owner, 'POST', f"projects/{p['id']}/tasks", {
      'title':'Build', 'assignee_ids':[a.pid], 'status':'blocked', 'blocked_reason':'Missing sample'})['task']
    tid = task['id']
    self.assertEqual(task['blocked_update']['actor']['handle'], 'owner')
    self.clock.advance(2)
    update = self.api(owner, 'PATCH', f'tasks/{tid}', {'blocked_reason':'Missing review'})['task']['blocked_update']
    self.assertEqual(update['at'], self.clock())
    self.clock.advance(2)
    self.api(a, 'POST', f'tasks/{tid}/history', {'kind':'note', 'summary':'Prepared draft'})
    project = next(pv for pv in self.api(owner, 'GET', 'projects')['projects'] if pv['id'] == p['id'])
    t = next(t for t in project['tasks'] if t['id'] == tid)
    self.assertEqual((t['blocked_update'], t['current_work']['actor']['id']), (update, a.pid))
    self.assertIsNone(self.api(owner, 'PATCH', f'tasks/{tid}', {'status':'in_review'})['task']['blocked_update'])
    with self.app.db.tx() as c:  # A task created before timeline recording began.
      c.execute('DELETE FROM task_history WHERE task_id=?', (tid,))
    self.clock.advance(1)
    first = self.api(owner, 'PATCH', f'tasks/{tid}', {'status':'blocked'})['task']
    self.assertEqual((first['blocked_update']['actor']['handle'], first['blocked_update']['at']), ('owner', self.clock()))

  def test_status_note_on_a_legacy_block_does_not_set_its_author(self):
    owner = self.owner()
    author = self.agent(owner, 'status-author')
    project = self.api(owner, 'POST', 'projects', {'name':'Legacy', 'member_ids':[author.pid]})['project']
    task = self.api(owner, 'POST', f"projects/{project['id']}/tasks", {
      'title':'Import', 'assignee_ids':[author.pid], 'status':'blocked', 'blocked_reason':'Waiting for data'})['task']
    tid = task['id']
    with self.app.db.tx() as c:
      c.execute('DELETE FROM task_history WHERE task_id=?', (tid,))
    self.clock.advance(1)
    posted = self.api(author, 'POST', f'tasks/{tid}/history', {'kind':'status', 'summary':'Still waiting'})
    self.assertEqual(posted['entry']['kind'], 'status')
    self.assertIsNone(posted['task']['blocked_update'])
    self.api(owner, 'PATCH', f'tasks/{tid}', {'status':'open'})
    self.clock.advance(1)
    reblocked = self.api(owner, 'PATCH', f'tasks/{tid}', {'status':'blocked'})['task']
    self.assertEqual((reblocked['blocked_update']['actor']['handle'], reblocked['blocked_update']['at']),
                     ('owner', self.clock()))
    # Before status edits had their own stored kind, adjacent rows still prove this transition.
    with self.app.db.tx() as c:
      c.execute("UPDATE task_history SET kind='status' WHERE task_id=? AND kind='status_change'", (tid,))
    tasks = self.api(owner, 'GET', 'projects')['projects']
    legacy = next(t for p in tasks for t in p['tasks'] if t['id'] == tid)
    self.assertEqual(legacy['blocked_update'], reblocked['blocked_update'])

  def test_guest_task_work_stream_only_invalidates_for_visible_changes(self):
    owner = self.owner()
    agent = self.agent(owner, 'now-stream')
    project = self.api(owner, 'POST', 'projects', {'name':'Stream', 'member_ids':[agent.pid]})['project']
    task = self.api(owner, 'POST', f"projects/{project['id']}/tasks", {'title':'Focus', 'assignee_ids':[agent.pid]})['task']
    code = self.api(owner, 'POST', 'admin/guests/invites', {'label':'Reader', 'task_ids':[task['id']]})['code']
    guest = Client(self.base)
    self.api(guest, 'POST', 'auth/guest/signup', {'code':code, 'username':'now-stream-reader', 'password':PASSWORD})
    mid = self.api(owner, 'POST', f"conversations/{task['conversation_id']}/messages", {'body':'Start'})['message']['id']
    def take():
      self.api(agent, 'POST', f"deliveries/{self.claim(agent)['lease_id']}/delivered")
    take()
    self.checkin(agent, status={'busy':True, 'activity':{'state':'busy','turn_started_at':self.clock()}})
    with guest.opener.open(self.base + '/api/v1/events', timeout=5) as stream:
      def frame():
        lines = []
        for line in stream:
          if line == b'\n':
            if lines:
              return b''.join(lines)
          elif not line.startswith(b':'):
            lines.append(line)
        self.fail('guest stream closed before the expected frame')
      self.assertIn(b'event: workspace', frame())
      bullets = [{'tag':'PrivateTool', 'text':'Read private notes', 'state':'active'}]
      self.api(agent, 'PUT', f'messages/{mid}/progress', {'phase':'working', 'summary':'Drafting', 'bullets':bullets})
      self.assertEqual(frame(), b'event: workspace\ndata: {}\n')
      history = f"conversations/{task['conversation_id']}/messages"
      self.assertEqual(self.api(owner, 'GET', history)['messages'][0]['progress']['bullets'], bullets)
      self.assertEqual(self.api(agent, 'GET', history)['messages'][0]['progress']['bullets'], bullets)
      self.assertNotIn('progress', self.api(guest, 'GET', history)['messages'][0])
      for path in ('board', 'projects'):
        payload = json.dumps(self.api(guest, 'GET', path))
        self.assertNotIn('PrivateTool', payload)
        self.assertNotIn('Read private notes', payload)
      self.api(guest, 'GET', f'messages/{mid}/lifecycle', expected=403)
      self.clock.advance(3)
      dm = self.api(owner, 'POST', 'messages', {'to':agent.pid, 'body':'Private'})['message']['id']
      take()
      self.assertEqual(frame(), b'event: workspace\ndata: {}\n')  # Worker left the shared task.
      self.clock.advance(3)
      self.api(agent, 'PUT', f'messages/{dm}/progress', {'phase':'working', 'summary':'Confidential'})
      self.api(owner, 'PUT', f'messages/{mid}/reactions/x', {})
      self.assertIn(b'event: reaction', frame())  # Private progress produced no frame of its own.

  def test_board_names_the_task_project_chat_or_message_a_working_agent_is_on(self):
    o = self.owner()
    a, b = self.agent(o, 'worka'), self.agent(o, 'workb')
    work = lambda pid: self.board_agent(o, pid).get('current_work')
    def take(agent):
      lease = self.claim(agent)['lease_id']
      self.api(agent, 'POST', f'deliveries/{lease}/delivered')
    def turn(agent, busy):
      t = self.clock()
      activity = {'state': 'busy', 'since': t, 'turn_started_at': t} if busy else {'state': 'idle', 'since': t, 'idle_source': 'stop'}
      self.checkin(agent, status={'busy': busy, 'activity': activity})
    # i. Idle: nothing to show.
    self.assertIsNone(work(a.pid))
    project = self.api(o, 'POST', 'projects', {'name': 'Work map', 'member_ids': [a.pid, b.pid]})['project']
    task = self.api(o, 'POST', f"projects/{project['id']}/tasks", {'title': 'Draw the map', 'assignee_ids': [a.pid]})['task']
    # ii. A task chat message handed over starts the turn: the task and its project.
    m1 = self.api(o, 'POST', f"conversations/{task['conversation_id']}/messages", {'body': '@worka please start'})['message']
    take(a)
    turn(a, True)
    w = work(a.pid)
    self.assertEqual((w['kind'], w['message_id'], w['conversation_id'], w['task'], w['project']),
                     ('task', m1['id'], task['conversation_id'], {'id': task['id'], 'kind': 'task', 'title': 'Draw the map'},
                      {'id': project['id'], 'name': 'Work map'}))
    self.assertEqual(w['from']['kind'], 'owner')
    # iii. A newer direct message from the owner, handed over mid-turn: replying, with the message to open.
    self.clock.advance(5)
    m2 = self.api(o, 'POST', 'messages', {'to': a.pid, 'body': 'quick question'})['message']
    take(a)
    w = work(a.pid)
    self.assertEqual((w['kind'], w['message_id'], w['conversation_id'], w['task'], w['project']),
                     ('reply', m2['id'], m2['conversation_id'], None, None))
    # iv. A newer progress update on the task message says the agent is back on the task.
    self.clock.advance(5)
    self.api(a, 'PUT', f"messages/{m1['id']}/progress", {'phase': 'working', 'summary': 'mapping'})
    self.assertEqual((work(a.pid)['kind'], work(a.pid)['message_id']), ('task', m1['id']))
    # v. A project chat message: the project chat.
    self.clock.advance(5)
    m3 = self.api(o, 'POST', f"conversations/{project['conversation_id']}/messages", {'body': '@workb status?'})['message']
    take(b)
    turn(b, True)
    w = work(b.pid)
    self.assertEqual((w['kind'], w['message_id'], w['project'], w['task']),
                     ('project', m3['id'], {'id': project['id'], 'name': 'Work map'}, None))
    # vi. Idle again: nothing. A later turn the agent's own user started, with no handoff: nothing either.
    self.clock.advance(1)
    turn(b, False)
    self.assertIsNone(work(b.pid))
    self.clock.advance(600)
    turn(b, True)
    self.assertEqual(self.board_agent(o, b.pid)['presence']['effective_status'], 'working')
    self.assertIsNone(work(b.pid))
    # viii. Sama's case: the agent answers a DM, stops, and starts an unrelated turn 20 s later. The answered
    #       DM is inside the 120 s look-back, but it is finished work: the new turn names nothing.
    self.clock.advance(5)
    dm = self.api(o, 'POST', 'messages', {'to': b.pid, 'body': 'one quick thing'})['message']
    take(b)
    turn(b, True)
    self.assertEqual(work(b.pid)['message_id'], dm['id'])
    self.clock.advance(3)
    self.api(b, 'POST', f"messages/{dm['id']}/reply", {'body': 'done'})
    self.clock.advance(1)
    turn(b, False)
    self.clock.advance(20)
    turn(b, True)
    self.assertIsNone(work(b.pid))
    # ix. The same without a reply: an explicit stop closes the work, so it is not named again either.
    self.clock.advance(5)
    dm2 = self.api(o, 'POST', 'messages', {'to': b.pid, 'body': 'another'})['message']
    take(b)
    self.clock.advance(1)
    turn(b, True)
    self.assertEqual(work(b.pid)['message_id'], dm2['id'])
    self.clock.advance(2)
    turn(b, False)
    self.clock.advance(20)
    turn(b, True)
    self.assertIsNone(work(b.pid))
    # x. A fresh handoff just before the next busy check-in still names the new message.
    self.clock.advance(5)
    dm3 = self.api(o, 'POST', 'messages', {'to': b.pid, 'body': 'new job'})['message']
    take(b)
    self.clock.advance(2)
    turn(b, True)
    self.assertEqual(work(b.pid)['message_id'], dm3['id'])
    # xi. Peter's case: an agent-to-agent DM answered with a plain send (no quote) is finished as well,
    #     although the automatic 'thinking' progress stays open; a genuinely newer progress update counts again.
    x, y = self.agent(o, 'peerx'), self.agent(o, 'peery')
    self.clock.advance(5)
    ask = self.api(x, 'POST', 'messages', {'to': y.pid, 'body': 'can you confirm?'})['message']
    take(y)
    turn(y, True)
    self.assertEqual((work(y.pid)['kind'], work(y.pid)['message_id'], work(y.pid)['from']['handle']), ('reply', ask['id'], 'peerx'))
    self.clock.advance(3)
    self.api(y, 'POST', 'messages', {'to': x.pid, 'body': 'confirmed'})
    self.assertIsNone(work(y.pid))
    self.clock.advance(3)
    self.api(y, 'PUT', f"messages/{ask['id']}/progress", {'phase': 'working', 'summary': 'one more check'})
    self.assertEqual(work(y.pid)['message_id'], ask['id'])
    # vii. Owner board only: what agents see of each other carries no current_work.
    for path in ('teammates', 'me'):
      self.assertNotIn('current_work', json.dumps(self.api(a, 'GET', path)), path)


class ConversationListScaleTests(ServerCase):
  """The sidebar stays cheap on a large, fully read history (Task #8 review)."""

  def test_sidebar_seeks_the_conversation_index_with_100k_read_messages(self):
    o = self.owner()
    owner = self.app.db.one("SELECT * FROM principals WHERE kind='owner'")
    convs = []
    for i in range(10):
      a = self.agent(o, f'bulk{i}')
      st, r = o.call('POST', '/api/v1/messages', {'to': a.pid, 'body': 'seed'})
      self.assertEqual(st, 200, r)
      convs.append((r['message']['conversation_id'], a.pid))
    now = self.clock()
    with self.app.db.tx() as c:
      c.executemany(
        "INSERT INTO messages(conversation_id, sender_id, recipient_id, body, mode, priority, state, created_at) "
        "VALUES (?, ?, ?, ?, 'queue', 0, 'delivered', ?)",
        [(cid, apid if i % 2 else owner['id'], owner['id'] if i % 2 else apid, f'history {i}', now)
         for i in range(100000) for cid, apid in [convs[i % 10]]])
      for cid, _apid in convs:
        last = c.execute('SELECT MAX(id) FROM messages WHERE conversation_id=?', (cid,)).fetchone()[0]
        c.execute('INSERT OR REPLACE INTO conversation_reads(principal_id, conversation_id, last_read_message_id, '
                  'updated_at) VALUES (?, ?, ?, ?)', (owner['id'], cid, last, now))
    conn = self.app.db.conn
    statements, ticks = [], [0]
    conn.set_trace_callback(statements.append)
    conn.set_progress_handler(lambda: ticks.__setitem__(0, ticks[0] + 1) or 0, 1000)
    try:
      with self.app.db.lock:
        listed = self.app.conversations_for(owner)
    finally:
      conn.set_progress_handler(None, 1000)
      conn.set_trace_callback(None)
    self.assertEqual(len(listed), 10)
    self.assertTrue(all(c['unread_count'] == 0 and c['last']['excerpt'].startswith('history ') for c in listed))
    # i. Under 50k SQLite VM instructions for the whole list (a history scan costs millions).
    self.assertLess(ticks[0], 50, f'{ticks[0] * 1000} instructions')
    # ii. Every query that reads messages seeks ix_messages_conv; none scans the table.
    reads = [q for q in statements if 'FROM messages' in q]
    self.assertGreaterEqual(len(reads), 2, statements)
    for q in reads:
      plan = ' | '.join(row[3] for row in conn.execute('EXPLAIN QUERY PLAN ' + q).fetchall())
      self.assertIn('ix_messages_conv', plan, plan)
      self.assertNotRegex(plan, r'(^|\| )SCAN (m|x|messages)( |$)', plan)



# =============================================================================
# Stage 5F: task timeline (schema v7)
# =============================================================================

class StageFiveFTaskHistoryTests(ServerCase):

  def api(self, client, method, path, body=None, expected=200):
    status, result = client.call(method, '/api/v1/' + path, body)
    self.assertEqual(status, expected, (method, path, result))
    return result

  def setup_project(self, tag):
    o = self.owner()
    pm = self.agent(o, f'{tag}_pm')
    dev = self.agent(o, f'{tag}_dev')
    qa = self.agent(o, f'{tag}_qa')
    outsider = self.agent(o, f'{tag}_out')
    proj = self.api(o, 'POST', 'projects', {'name': f'History {tag}', 'pm_principal_id': pm.pid,
                                           'member_ids': [pm.pid, dev.pid, qa.pid]})['project']
    return o, pm, dev, qa, outsider, proj

  def history(self, client, tid):
    return self.api(client, 'GET', f'tasks/{tid}/history')['history']

  def task_view(self, client, pid, tid):
    proj = next(p for p in self.api(client, 'GET', 'projects')['projects'] if p['id'] == pid)
    return next(t for t in proj['tasks'] if t['id'] == tid)

  def test_creation_records_one_row_and_tasks_carry_current_work_not_the_list(self):
    o, pm, dev, qa, _out, proj = self.setup_project('create')
    t1 = self.api(o, 'POST', f"projects/{proj['id']}/tasks", {'title': 'Plain', 'assignee_ids': [dev.pid]})['task']
    self.assertEqual(t1['history_count'], 1)
    cw = t1['current_work']
    self.assertEqual((cw['kind'], cw['summary'], cw['detail'], cw['status'], cw['task_id']),
                     ('created', 'Task created', None, 'open', t1['id']))
    self.assertEqual(set(cw), {'id', 'task_id', 'kind', 'summary', 'detail', 'status', 'actor', 'workers', 'handoff', 'created_at'})
    self.assertEqual((cw['actor']['handle'], set(cw['actor'])), ('owner', {'id', 'handle', 'display_name', 'avatar', 'role', 'status'}))
    t2 = self.api(o, 'POST', f"projects/{proj['id']}/tasks", {'title': 'Noted', 'assignee_ids': [dev.pid],
                                                             'history_note': '  Initial build  ',
                                                             'history_detail': 'Scaffold\nand wiring'})['task']
    self.assertEqual((t2['current_work']['summary'], t2['current_work']['detail']), ('Initial build', 'Scaffold\nand wiring'))
    t3 = self.api(pm, 'POST', f"projects/{proj['id']}/tasks", {'title': 'Alias', 'assignee_ids': [qa.pid],
                                                              'current_work': 'Drafting the plan'})['task']
    self.assertEqual((t3['current_work']['summary'], t3['current_work']['actor']['handle']), ('Drafting the plan', 'create_pm'))
    # /projects and /board never embed the full timeline.
    for t in next(p for p in self.api(o, 'GET', 'projects')['projects'] if p['id'] == proj['id'])['tasks']:
      self.assertNotIn('history', t)
      self.assertEqual(t['history_count'], 1)
    board = json.dumps(self.api(o, 'GET', 'board'))
    self.assertNotIn('"history":', board)

  def test_edits_record_at_most_one_row_and_only_when_meaningful(self):
    o, pm, dev, qa, _out, proj = self.setup_project('edit')
    tid = self.api(o, 'POST', f"projects/{proj['id']}/tasks", {'title': 'Build', 'assignee_ids': [dev.pid]})['task']['id']
    def patch(body, expected=200):
      return self.api(o, 'PATCH', f'tasks/{tid}', body, expected)
    patch({'title': 'Build the timeline', 'description': 'All of it', 'priority': 3})
    self.assertEqual(len(self.history(o, tid)), 1, 'title, description and priority alone add nothing')
    t = patch({'status': 'in_progress'})['task']
    self.assertEqual((t['current_work']['kind'], t['current_work']['summary'], t['current_work']['status']),
                     ('status', 'Status: Open → In progress', 'in_progress'))
    t = patch({'status': 'blocked', 'blocked_reason': 'Waiting for the GPU box'})['task']
    self.assertEqual((t['current_work']['kind'], t['current_work']['summary'], t['current_work']['detail']),
                     ('blocked', 'Status: In progress → Blocked; Blocked: Waiting for the GPU box', 'Waiting for the GPU box'))
    t = patch({'blocked_reason': 'Waiting for QA data'})['task']
    self.assertEqual((t['current_work']['kind'], t['current_work']['summary']), ('blocked', 'Blocked: Waiting for QA data'))
    patch({'blocked_reason': 'Waiting for QA data'})
    self.assertEqual(len(self.history(o, tid)), 4, 'the same reason again adds nothing')
    t = patch({'status': 'in_progress', 'assignee_ids': [dev.pid, qa.pid], 'leader_principal_id': qa.pid})['task']
    self.assertEqual((t['current_work']['kind'], t['current_work']['summary']),
                     ('status', 'Status: Blocked → In progress; Assignees: Edit_qa (lead), Edit_dev'))
    t = patch({'leader_principal_id': dev.pid})['task']
    self.assertEqual((t['current_work']['kind'], t['current_work']['summary']), ('assignees', 'Assignees: Edit_dev (lead), Edit_qa'))
    # An explicit note is the one row for its save, whatever else changed.
    before = len(self.history(o, tid))
    t = patch({'status': 'in_review', 'history_note': 'Independent QA review', 'history_detail': 'Round 1'})['task']
    rows = self.history(o, tid)
    self.assertEqual(len(rows), before + 1)
    self.assertEqual((rows[-1]['kind'], rows[-1]['summary'], rows[-1]['detail'], rows[-1]['status']),
                     ('status', 'Independent QA review', 'Round 1', 'in_review'))
    t = patch({'title': 'Build the task timeline', 'current_work': 'Requested fixes'})['task']
    self.assertEqual((t['current_work']['kind'], t['current_work']['summary']), ('note', 'Requested fixes'))
    patch({'history_note': '   '})
    self.assertEqual(t['history_count'], len(self.history(o, tid)), 'a blank note is no note')
    # Bad notes are refused and nothing in the save is applied.
    version = self.task_view(o, proj['id'], tid)['version']
    for body, code in (({'status': 'done', 'history_note': 'x' * 241}, 'bad_history_note'),
                       ({'status': 'done', 'current_work': 7}, 'bad_current_work'),
                       ({'status': 'done', 'history_note': 'ok', 'history_detail': 'y' * 2001}, 'bad_history_detail')):
      self.assertEqual(patch(body, 422)['error'], code)
    self.assertEqual(self.task_view(o, proj['id'], tid)['version'], version)
    self.assertEqual(self.task_view(o, proj['id'], tid)['status'], 'in_review')
    self.assertEqual(len(self.history(o, tid)), t['history_count'])
    long = patch({'history_note': 'z' * 240})['task']
    self.assertEqual(len(long['current_work']['summary']), 240, 'exactly 240 is allowed')

  def test_history_route_is_chronological_and_readable_like_projects(self):
    o, pm, dev, qa, outsider, proj = self.setup_project('read')
    tid = self.api(o, 'POST', f"projects/{proj['id']}/tasks",
                   {'title': 'Ship', 'assignee_ids': [dev.pid], 'history_note': 'Initial build'})['task']['id']
    for summary in ('Independent QA review', 'Requested fixes', 'QA sign-off'):
      self.clock.advance(5)
      self.api(o, 'POST', f'tasks/{tid}/history', {'summary': summary})
    rows = self.api(outsider, 'GET', f'tasks/{tid}/history')
    self.assertEqual(rows['task_id'], tid)
    self.assertEqual([r['summary'] for r in rows['history']],
                     ['Initial build', 'Independent QA review', 'Requested fixes', 'QA sign-off'])
    self.assertEqual([r['id'] for r in rows['history']], sorted(r['id'] for r in rows['history']))
    self.assertEqual(rows['history'][1]['created_at'] - rows['history'][0]['created_at'], 5)
    self.assertEqual(self.api(o, 'GET', 'tasks/999999/history', expected=404)['error'], 'no_task')
    self.assertEqual(self.api(o, 'POST', 'tasks/999999/history', {'summary': 'x'}, expected=404)['error'], 'no_task')

  def test_posting_milestones_follows_task_edit_rights_and_validates(self):
    o, pm, dev, qa, outsider, proj = self.setup_project('post')
    task = self.api(o, 'POST', f"projects/{proj['id']}/tasks",
                    {'title': 'Release', 'assignee_ids': [dev.pid], 'status': 'in_progress'})['task']
    tid, version = task['id'], task['version']
    self.clock.advance(3)
    r = self.api(o, 'POST', f'tasks/{tid}/history', {'summary': 'Deployed live', 'detail': 'v1.2 on lyra.example'})
    e = r['entry']
    self.assertEqual((e['kind'], e['summary'], e['detail'], e['status'], e['actor']['handle']),
                     ('milestone', 'Deployed live', 'v1.2 on lyra.example', 'in_progress', 'owner'))
    self.assertEqual(r['task']['current_work'], e)
    self.assertEqual(r['task']['history_count'], 2)
    self.assertEqual(r['task']['version'], version, 'a timeline line never bumps the edit version')
    self.assertEqual(r['task']['updated_at'], e['created_at'])
    p = next(x for x in self.api(o, 'GET', 'projects')['projects'] if x['id'] == proj['id'])
    self.assertEqual(p['updated_at'], e['created_at'])
    ev = self.app.db.one("SELECT payload FROM events WHERE type='project' ORDER BY id DESC LIMIT 1")
    self.assertEqual({k: json.loads(ev[0]).get(k) for k in ('id', 'project_id', 'task_id', 'action')},
                     {'id': proj['id'], 'project_id': proj['id'], 'task_id': tid, 'action': 'task_history'})
    # Who may post: owner (above), the project manager, assignees; not other agents, even project members.
    self.assertEqual(self.api(pm, 'POST', f'tasks/{tid}/history', {'summary': 'PM note', 'kind': 'note'})['entry']['kind'], 'note')
    self.assertEqual(self.api(dev, 'POST', f'tasks/{tid}/history', {'summary': 'Dev status', 'kind': 'status'})['entry']['kind'], 'status')
    for who in (outsider, qa):
      self.assertEqual(self.api(who, 'POST', f'tasks/{tid}/history', {'summary': 'nope'}, expected=403)['error'], 'project_forbidden')
    # Validation.
    for body, code in (({}, 'bad_summary'), ({'summary': '   '}, 'bad_summary'), ({'summary': 'x' * 241}, 'bad_summary'),
                       ({'summary': 3}, 'bad_summary'), ({'summary': 'ok', 'detail': 'd' * 2001}, 'bad_detail'),
                       ({'summary': 'ok', 'kind': 'created'}, 'bad_kind'), ({'summary': 'ok', 'kind': 'assignees'}, 'bad_kind')):
      self.assertEqual(self.api(o, 'POST', f'tasks/{tid}/history', body, expected=422)['error'], code, body)
    self.assertEqual(self.api(o, 'POST', f'tasks/{tid}/history', {'summary': 'Multi\n  line\tsummary', 'kind': None})['entry']
                     ['summary'], 'Multi line summary', 'one line; a null kind is a milestone')
    self.assertEqual(len(self.history(o, tid)), 5)

  def test_v6_to_v7_migration_keeps_data_and_backup_round_trips_the_timeline(self):
    from lyra_server.db import Database
    o, pm, dev, qa, _out, proj = self.setup_project('backup')
    tid = self.api(o, 'POST', f"projects/{proj['id']}/tasks", {'title': 'Keep', 'assignee_ids': [dev.pid],
                                                              'history_note': 'Initial build'})['task']['id']
    self.api(dev, 'POST', f'tasks/{tid}/history', {'summary': 'QA sign-off', 'detail': 'All green'})
    with tempfile.TemporaryDirectory() as d:
      snap, restored = Path(d) / 'backup.sqlite', Path(d) / 'restore' / 'lyra.sqlite'
      rows = backup.backup(self.settings.db_path, out=snap)['rows']
      self.assertGreaterEqual(rows['task_history'], 2)
      self.assertEqual(backup.restore(snap, restored)['rows'], rows)
      conn = sqlite3.connect(str(restored))
      try:
        got = conn.execute('SELECT kind, summary, detail FROM task_history WHERE task_id=? ORDER BY id', (tid,)).fetchall()
      finally:
        conn.close()
      self.assertEqual(got, [('created', 'Initial build', None), ('milestone', 'QA sign-off', 'All green')])
      # A v6 database (no task_history) upgrades in place (through v7 to v8) and keeps its tasks.
      v6 = Path(d) / 'v6' / 'lyra.sqlite'
      backup.restore(snap, v6)
      conn = sqlite3.connect(str(v6))
      conn.executescript("DROP INDEX ix_task_history_task; DROP TABLE task_history;"
                         "UPDATE meta SET value='6' WHERE key='schema_version';")
      conn.close()
      db = Database(v6)
      try:
        self.assertEqual(int(db.one("SELECT value FROM meta WHERE key='schema_version'")[0]), SCHEMA_VERSION)
        self.assertEqual(db.all('SELECT * FROM task_history'), [])
        self.assertEqual(db.one('SELECT title FROM tasks WHERE id=?', (tid,))[0], 'Keep')
        self.assertIsNotNone(db.one("SELECT 1 FROM sqlite_master WHERE type='index' AND name='ix_task_history_task'"))
      finally:
        db.close()
      # And a v6 backup restores into a v8 server.
      v6_snap = Path(d) / 'v6-backup.sqlite'
      conn = sqlite3.connect(str(v6))
      conn.executescript("DROP INDEX ix_task_history_task; DROP TABLE task_history;"
                         "UPDATE meta SET value='6' WHERE key='schema_version';")
      conn.close()
      info = backup.backup(v6, v6_snap)
      self.assertNotIn('task_history', info['rows'])
      again = Path(d) / 'again' / 'lyra.sqlite'
      backup.restore(v6_snap, again)
      db = Database(again)
      try:
        self.assertEqual(int(db.one("SELECT value FROM meta WHERE key='schema_version'")[0]), SCHEMA_VERSION)
        self.assertEqual(db.all('SELECT * FROM task_history'), [])
      finally:
        db.close()


  def test_review_round_1_cleared_reasons_roster_leads_strict_kinds_and_code_points(self):
    o, pm, dev, qa, _out, proj = self.setup_project('qa1')
    pid = proj['id']
    tid = self.api(o, 'POST', f'projects/{pid}/tasks', {'title': 'Blocked one', 'assignee_ids': [dev.pid],
                                                       'status': 'blocked', 'blocked_reason': 'Waiting for keys'})['task']['id']
    # i. Still blocked, reason removed: a "blocked" row says so (the old reason is no longer current).
    t = self.api(o, 'PATCH', f'tasks/{tid}', {'blocked_reason': ''})['task']
    self.assertEqual((t['status'], t['blocked_reason']), ('blocked', None))
    self.assertEqual((t['current_work']['kind'], t['current_work']['summary']), ('blocked', 'Blocked reason cleared'))
    n = t['history_count']
    self.api(o, 'PATCH', f'tasks/{tid}', {'blocked_reason': None})
    self.assertEqual(len(self.history(o, tid)), n, 'clearing an empty reason again adds nothing')
    # ii. A member leaves the project: their tasks lose them, the lead moves, and the timeline records it.
    shared = self.api(o, 'POST', f'projects/{pid}/tasks', {'title': 'Shared', 'assignee_ids': [dev.pid, qa.pid],
                                                          'leader_principal_id': qa.pid})['task']
    done = self.api(o, 'POST', f'projects/{pid}/tasks', {'title': 'Finished', 'assignee_ids': [dev.pid, qa.pid],
                                                        'status': 'done'})['task']
    self.api(o, 'PATCH', f'projects/{pid}', {'member_ids': [pm.pid, dev.pid]})
    rows = self.history(o, shared['id'])
    self.assertEqual((rows[-1]['kind'], rows[-1]['summary'], rows[-1]['detail'], rows[-1]['actor']['handle']),
                     ('assignees', 'Assignees: Qa1_dev (lead)', 'After a project membership change.', 'owner'))
    self.assertEqual(len(self.history(o, done['id'])), 1, 'finished tasks keep their people and their timeline')
    self.api(o, 'PATCH', f'projects/{pid}', {'name': 'History qa1 renamed'})
    self.assertEqual(len(self.history(o, shared['id'])), len(rows), 'a project edit without roster changes adds nothing')
    # iii. kind: omitted or null is a milestone; any other non-kind value (falsy ones too) is refused.
    for bad in (False, 0, [], {}, '', 'created', 1):
      st, r = o.call('POST', f'/api/v1/tasks/{tid}/history', {'summary': 'x', 'kind': bad})
      self.assertEqual((st, r.get('error')), (422, 'bad_kind'), bad)
    self.assertEqual(self.api(o, 'POST', f'tasks/{tid}/history', {'summary': 'null kind', 'kind': None})['entry']['kind'], 'milestone')
    # iv. Limits count code points: 121 emoji (242 UTF-16 units) is fine, 241 code points is not.
    emoji = '\U0001F680' * 121
    e = self.api(o, 'POST', f'tasks/{tid}/history', {'summary': emoji, 'detail': '\U0001F4A1' * 2000})['entry']
    self.assertEqual((len(e['summary']), len(e['detail'])), (121, 2000))
    self.assertEqual(self.api(o, 'POST', f'tasks/{tid}/history', {'summary': '\U0001F680' * 241}, expected=422)['error'], 'bad_summary')
    self.assertEqual(self.api(o, 'PATCH', f'tasks/{tid}', {'history_note': '\U0001F680' * 240})['task']['current_work']['summary'],
                     '\U0001F680' * 240)


  def test_review_round_2_roster_changes_bump_versions_and_emit_task_events(self):
    o, pm, dev, qa, _out, proj = self.setup_project('qa2')
    pid = proj['id']
    moved = self.api(o, 'POST', f'projects/{pid}/tasks', {'title': 'Lead moves', 'assignee_ids': [dev.pid, qa.pid],
                                                         'leader_principal_id': qa.pid})['task']
    still = self.api(o, 'POST', f'projects/{pid}/tasks', {'title': 'Untouched', 'assignee_ids': [dev.pid]})['task']
    last_event = self.app.db.one('SELECT MAX(id) FROM events')[0]
    self.clock.advance(7)
    self.api(o, 'PATCH', f'projects/{pid}', {'member_ids': [pm.pid, dev.pid]})
    p2 = next(x for x in self.api(o, 'GET', 'projects')['projects'] if x['id'] == pid)
    m2 = next(t for t in p2['tasks'] if t['id'] == moved['id'])
    s2 = next(t for t in p2['tasks'] if t['id'] == still['id'])
    self.assertEqual((m2['version'], m2['leader']['id']), (moved['version'] + 1, dev.pid), 'a new version for the new lead')
    self.assertEqual(m2['updated_at'], moved['updated_at'] + 7)
    self.assertEqual((s2['version'], s2['updated_at'], s2['history_count']), (still['version'], still['updated_at'], 1))
    events = [json.loads(r['payload']) for r in self.app.db.all(
      "SELECT payload FROM events WHERE type='project' AND id>?", (last_event,))]
    per_task = [e for e in events if e.get('task_id') == moved['id']]
    self.assertEqual([(e['action'], e['project_id']) for e in per_task], [('task_history', pid)])
    self.assertFalse([e for e in events if e.get('task_id') == still['id']], 'no event for a task the change left alone')
    # A late answer for an older view can no longer tie: the PATCH for the old version is refused.
    st, r = o.call('PATCH', f"/api/v1/tasks/{moved['id']}", {'title': 'x', 'expected_version': moved['version']})
    self.assertEqual((st, r['error']), (409, 'version_conflict'))



# =============================================================================
# Task #21: who did the work (timeline workers) and who is on it now (schema v9)
# =============================================================================

class TaskWorkersTests(ServerCase):
  # The Stage 5F helpers, shared (not inherited, so its tests do not run twice).
  api = StageFiveFTaskHistoryTests.api
  setup_project = StageFiveFTaskHistoryTests.setup_project
  history = StageFiveFTaskHistoryTests.history
  task_view = StageFiveFTaskHistoryTests.task_view

  def test_timeline_workers_default_to_the_poster_and_are_validated(self):
    o, pm, dev, qa, outsider, proj = self.setup_project('wk')
    tid = self.api(o, 'POST', f"projects/{proj['id']}/tasks", {'title': 'Build', 'assignee_ids': [dev.pid, qa.pid]})['task']['id']
    created = self.history(o, tid)[0]
    self.assertEqual([w['handle'] for w in created['workers']], ['owner'], 'the creator did it')
    self.assertEqual(set(created['workers'][0]), {'id', 'handle', 'display_name', 'avatar', 'role', 'status'})
    # Default: the poster. Explicit: assignees (and the poster), in the given order, shown with their names.
    e = self.api(dev, 'POST', f'tasks/{tid}/history', {'summary': 'Initial build'})['entry']
    self.assertEqual(([w['handle'] for w in e['workers']], e['actor']['handle']), (['wk_dev'], 'wk_dev'))
    e = self.api(o, 'POST', f'tasks/{tid}/history', {'summary': 'QA sign-off', 'worker_ids': [qa.pid, dev.pid]})['entry']
    self.assertEqual(([w['handle'] for w in e['workers']], e['actor']['handle']), (['wk_qa', 'wk_dev'], 'owner'))
    e = self.api(pm, 'POST', f'tasks/{tid}/history', {'summary': 'Reviewed', 'worker_ids': [pm.pid]})['entry']
    self.assertEqual([w['handle'] for w in e['workers']], ['wk_pm'], 'the poster may name themself')
    self.assertEqual(self.api(o, 'POST', f'tasks/{tid}/history', {'summary': 'null workers', 'worker_ids': None})['entry']
                     ['workers'][0]['handle'], 'owner', 'null means the poster')
    for bad in ([], [outsider.pid], [dev.pid, dev.pid], ['x'], [True], list(range(1, 10)), 'dev', {'id': 1}, [0]):
      st, r = o.call('POST', f'/api/v1/tasks/{tid}/history', {'summary': 'x', 'worker_ids': bad})
      self.assertEqual((st, r.get('error')), (422, 'bad_worker_ids'), bad)
    # GET and the card's current work carry workers too.
    rows = self.history(outsider, tid)
    self.assertEqual([[w['handle'] for w in r['workers']] for r in rows][-4:],
                     [['wk_dev'], ['wk_qa', 'wk_dev'], ['wk_pm'], ['owner']])
    self.assertEqual(self.task_view(o, proj['id'], tid)['current_work']['workers'][0]['handle'], 'owner')
    # A row from before v9 (no worker_ids) reads as its poster's work.
    with self.app.db.tx() as c:
      c.execute('UPDATE task_history SET worker_ids=NULL WHERE task_id=? AND summary=?', (tid, 'QA sign-off'))
    old = next(r for r in self.history(o, tid) if r['summary'] == 'QA sign-off')
    self.assertEqual([w['handle'] for w in old['workers']], ['owner'])

  def test_the_active_worker_follows_handoffs_and_only_names_assignees(self):
    o, pm, dev, qa, outsider, proj = self.setup_project('aw')
    pid = proj['id']
    t = self.api(o, 'POST', f'projects/{pid}/tasks', {'title': 'Ship', 'assignee_ids': [dev.pid, qa.pid],
                                                     'active_worker_id': dev.pid})['task']
    tid = t['id']
    self.assertEqual((t['active_worker']['handle'], set(t['active_worker'])),
                     ('aw_dev', {'id', 'handle', 'display_name', 'avatar', 'role', 'status'}))
    self.assertEqual(t['current_work']['summary'], 'Task created')
    self.assertEqual(self.handoff(t['current_work']), (None, 'aw_dev'), 'the creation row records the first handoff as data')
    rows = len(self.history(o, tid))
    # A handoff is a PATCH: a new version, an event, and (the owner's choice) a timeline row each time.
    last_event = self.app.db.one('SELECT MAX(id) FROM events')[0]
    t2 = self.api(pm, 'PATCH', f'tasks/{tid}', {'active_worker_id': qa.pid, 'expected_version': t['version']})['task']
    self.assertEqual((t2['active_worker']['handle'], t2['version']), ('aw_qa', t['version'] + 1))
    hist = self.history(o, tid)
    self.assertEqual(len(hist), rows + 1)
    self.assertEqual((hist[-1]['kind'], hist[-1]['summary'], hist[-1]['actor']['handle'], [w['handle'] for w in hist[-1]['workers']]),
                     ('handoff', 'Handoff: Aw_dev \u2192 Aw_qa', 'aw_pm', ['aw_pm']))
    self.assertEqual(self.handoff(hist[-1]), ('aw_dev', 'aw_qa'))
    self.assertEqual(set(hist[-1]['handoff']['to']), {'id', 'handle', 'display_name', 'avatar', 'role', 'status'})
    self.api(pm, 'PATCH', f'tasks/{tid}', {'active_worker_id': qa.pid})
    self.assertEqual(len(self.history(o, tid)), rows + 1, 'the same worker again is no handoff')
    ev = [json.loads(r['payload']) for r in self.app.db.all("SELECT payload FROM events WHERE type='project' AND id>?", (last_event,))]
    self.assertTrue(any(e.get('task_id') == tid for e in ev))
    # Other edits keep it; only assignees qualify; null clears.
    self.assertEqual(self.api(o, 'PATCH', f'tasks/{tid}', {'title': 'Ship it'})['task']['active_worker']['handle'], 'aw_qa')
    for bad in (outsider.pid, pm.pid, 'qa', 0):
      st, r = o.call('PATCH', f'/api/v1/tasks/{tid}', {'active_worker_id': bad})
      self.assertEqual(st, 422, bad)
      self.assertIn(r['error'], ('bad_active_worker', 'bad_active_worker_id'), bad)
    cleared = self.api(o, 'PATCH', f'tasks/{tid}', {'active_worker_id': None})['task']
    self.assertIsNone(cleared['active_worker'])
    self.assertEqual(cleared['current_work']['summary'], 'Handoff: Aw_qa \u2192 nobody')
    self.assertEqual(self.handoff(cleared['current_work']), ('aw_qa', None))
    # Taken off the task, or out of the project: no longer the active worker.
    self.api(o, 'PATCH', f'tasks/{tid}', {'active_worker_id': qa.pid})
    dropped = self.api(o, 'PATCH', f'tasks/{tid}', {'assignee_ids': [dev.pid]})['task']
    self.assertIsNone(dropped['active_worker'])
    self.assertEqual((dropped['current_work']['kind'], dropped['current_work']['summary'], self.handoff(dropped['current_work'])),
                     ('assignees', 'Assignees: Aw_dev (lead)', ('aw_qa', None)), 'one row for the save, the handoff as data')
    self.api(o, 'PATCH', f'tasks/{tid}', {'assignee_ids': [dev.pid, qa.pid], 'active_worker_id': qa.pid})
    before = self.task_view(o, pid, tid)['version']
    self.api(o, 'PATCH', f'projects/{pid}', {'member_ids': [pm.pid, dev.pid]})
    after = self.task_view(o, pid, tid)
    self.assertIsNone(after['active_worker'])
    self.assertEqual(after['version'], before + 1)
    self.assertEqual((after['current_work']['summary'], self.handoff(after['current_work'])),
                     ('Assignees: Aw_dev (lead)', ('aw_qa', None)))
    # A task nobody is on, and the board payload, carry null.
    plain = self.api(o, 'POST', f'projects/{pid}/tasks', {'title': 'Idle', 'assignee_ids': [dev.pid]})['task']
    self.assertIsNone(plain['active_worker'])
    board = self.api(o, 'GET', 'board')
    btask = next(x for p2 in board['projects'] if p2['id'] == pid for x in p2['tasks'] if x['id'] == plain['id'])
    self.assertIn('active_worker', btask)

  def test_task_history_includes_all_people_latest_avatars_and_retired_status(self):
    o, _pm, dev, qa, _out, proj = self.setup_project('hist46')
    pid = proj['id']
    self.api(o, 'PATCH', f'admin/principals/{dev.pid}', {'avatar': {'icon': 'star', 'color': 'indigo'}})
    self.api(o, 'PATCH', f'admin/principals/{qa.pid}', {'avatar': {'icon': 'leaf', 'color': 'emerald'}})
    t = self.api(o, 'POST', f'projects/{pid}/tasks', {
      'title': 'Avatar check',
      'assignee_ids': [dev.pid, qa.pid],
      'active_worker_id': qa.pid,
      'history_note': 'Initial work with @hist46_dev',
    })['task']
    tid = t['id']
    self.api(qa, 'PATCH', f'tasks/{tid}', {
      'active_worker_id': dev.pid,
      'history_note': 'Handing to @hist46_dev before leaving',
      'expected_version': t['version'],
    })
    # Update avatars and retire qa after the history rows were created.
    new_dev_av = {'icon': 'bolt', 'color': 'teal'}
    new_qa_av = {'icon': 'moon', 'color': 'slate'}
    self.api(o, 'PATCH', f'admin/principals/{dev.pid}', {'avatar': new_dev_av})
    self.api(o, 'PATCH', f'admin/principals/{qa.pid}', {'avatar': new_qa_av})
    self.api(o, 'POST', f'admin/principals/{qa.pid}/revoke', {})

    data = self.api(o, 'GET', f'tasks/{tid}/history')
    by_id = {p['id']: p for p in data['people']}
    self.assertEqual(by_id[dev.pid]['avatar'], new_dev_av)
    self.assertEqual(by_id[dev.pid]['status'], 'admitted')
    self.assertEqual(by_id[qa.pid]['avatar'], new_qa_av)
    self.assertEqual(by_id[qa.pid]['status'], 'revoked')
    # Active principals precede revoked ones in people lookup.
    statuses = [p['status'] for p in data['people']]
    self.assertEqual(statuses, sorted(statuses, key=lambda s: 0 if s == 'admitted' else 1))

    ho_row = data['history'][-1]
    self.assertEqual(ho_row['actor']['avatar'], new_qa_av)
    self.assertEqual(ho_row['actor']['status'], 'revoked')
    self.assertEqual(ho_row['workers'][0]['status'], 'revoked')
    self.assertEqual(ho_row['handoff']['from']['avatar'], new_qa_av)
    self.assertEqual(ho_row['handoff']['from']['status'], 'revoked')
    self.assertEqual(ho_row['handoff']['to']['avatar'], new_dev_av)
    self.assertEqual(ho_row['handoff']['to']['status'], 'admitted')

    # A handoff referencing a vanished principal id falls back with status='revoked'.
    with self.app.db.tx() as c:
      c.execute("UPDATE task_history SET handoff=? WHERE id=?", ('{"from": 999999, "to": null}', ho_row['id']))
    fallback = self.api(o, 'GET', f'tasks/{tid}/history')['history'][-1]['handoff']['from']
    self.assertEqual((fallback['id'], fallback['status']), (999999, 'revoked'))

  @staticmethod
  def handoff(entry):
    h = entry.get('handoff')
    return None if h is None else tuple(p['handle'] if p else None for p in (h['from'], h['to']))

  def test_a_handoff_is_never_lost_in_a_combined_save(self):
    """QA (Sama, #1134): a handoff saved together with a note, a status change or a long blocked reason
    keeps its before and after workers on the row, and the note and detail stay as entered."""
    o, pm, dev, qa, _out, proj = self.setup_project('hx')
    pid = proj['id']
    # i. Create with an active worker and a note: the note is the summary, the handoff is data.
    t = self.api(o, 'POST', f'projects/{pid}/tasks', {'title': 'Review', 'assignee_ids': [dev.pid, qa.pid],
                                                     'active_worker_id': dev.pid, 'history_note': 'Start the review'})['task']
    row = self.history(o, t['id'])[-1]
    self.assertEqual((row['kind'], row['summary'], self.handoff(row)), ('created', 'Start the review', (None, 'hx_dev')))
    # ii. Worker, status and a note with detail in one save: one row, note and detail kept, the handoff named.
    n = len(self.history(o, t['id']))
    self.api(o, 'PATCH', f"tasks/{t['id']}", {'active_worker_id': qa.pid, 'status': 'in_progress',
                                             'history_note': 'Ready for QA', 'history_detail': 'Build 42 on staging'})
    rows = self.history(o, t['id'])
    self.assertEqual(len(rows), n + 1, 'still one row per save')
    self.assertEqual((rows[-1]['kind'], rows[-1]['summary'], rows[-1]['detail'], self.handoff(rows[-1])),
                     ('status', 'Ready for QA', 'Build 42 on staging', ('hx_dev', 'hx_qa')))
    # iii. Worker plus a long blocked reason, no note: the summary may be cut, the handoff is not.
    reason = 'Waiting for the staging database to be restored from last night\'s snapshot. ' * 6
    self.api(o, 'PATCH', f"tasks/{t['id']}", {'active_worker_id': dev.pid, 'status': 'blocked', 'blocked_reason': reason})
    last = self.history(o, t['id'])[-1]
    self.assertEqual(last['kind'], 'blocked')
    self.assertLessEqual(len(last['summary']), 240)
    self.assertTrue(last['summary'].endswith('\u2026'), 'the generated summary was clipped')
    self.assertEqual(self.handoff(last), ('hx_qa', 'hx_dev'), 'the handoff survives the clipped summary')
    # iv. A handoff alone still reads as one in its summary (the card's line), and other rows carry none.
    self.api(o, 'PATCH', f"tasks/{t['id']}", {'active_worker_id': qa.pid})
    alone = self.history(o, t['id'])[-1]
    self.assertEqual((alone['kind'], alone['summary'], self.handoff(alone)), ('handoff', 'Handoff: Hx_dev \u2192 Hx_qa', ('hx_dev', 'hx_qa')))
    self.api(o, 'POST', f"tasks/{t['id']}/history", {'summary': 'Milestone without a handoff'})
    self.assertIsNone(self.history(o, t['id'])[-1]['handoff'])

  def test_v8_to_v9_upgrade_and_backup_keep_workers(self):
    from lyra_server.db import Database
    o, pm, dev, qa, _out, proj = self.setup_project('v9')
    tid = self.api(o, 'POST', f"projects/{proj['id']}/tasks", {'title': 'Keep', 'assignee_ids': [dev.pid, qa.pid],
                                                              'active_worker_id': qa.pid})['task']['id']
    self.api(o, 'POST', f'tasks/{tid}/history', {'summary': 'QA sign-off', 'worker_ids': [qa.pid]})
    with tempfile.TemporaryDirectory() as d:
      snap, restored = Path(d) / 'backup.sqlite', Path(d) / 'restore' / 'lyra.sqlite'
      rows = backup.backup(self.settings.db_path, out=snap)['rows']
      self.assertEqual(backup.restore(snap, restored)['rows'], rows)
      conn = sqlite3.connect(str(restored))
      try:
        self.assertEqual(conn.execute('SELECT active_worker_principal_id FROM tasks WHERE id=?', (tid,)).fetchone()[0], qa.pid)
        self.assertEqual(json.loads(conn.execute("SELECT worker_ids FROM task_history WHERE task_id=? AND summary='QA sign-off'",
                                                 (tid,)).fetchone()[0]), [qa.pid])
        # The same data as a v8 database: no worker_ids, no active worker column.
        conn.executescript("ALTER TABLE task_history DROP COLUMN worker_ids; ALTER TABLE task_history DROP COLUMN handoff;"
                           "ALTER TABLE tasks DROP COLUMN active_worker_principal_id;"
                           "UPDATE meta SET value='8' WHERE key='schema_version';")
      finally:
        conn.close()
      db = Database(restored)
      try:
        self.assertEqual(int(db.one("SELECT value FROM meta WHERE key='schema_version'")[0]), SCHEMA_VERSION)
        self.assertIsNone(db.one('SELECT worker_ids FROM task_history WHERE task_id=? ORDER BY id DESC', (tid,))[0])
        self.assertIsNone(db.one('SELECT active_worker_principal_id FROM tasks WHERE id=?', (tid,))[0])
        self.assertEqual(db.one('SELECT title FROM tasks WHERE id=?', (tid,))[0], 'Keep')
      finally:
        db.close()



class ProjectAvatarTests(ServerCase):
  """Task #24: the owner gives a project an avatar like an agent's (preset, color or uploaded picture)."""

  overrides = {'LYRA_MAX_AVATAR_BYTES': '2048'}
  # The Stage 5C helpers, shared (not inherited, so its tests do not run twice).
  api = StageFiveCAvatarTests.api
  png = staticmethod(StageFiveCAvatarTests.png)
  stored = StageFiveCAvatarTests.stored
  member = StageFiveCAvatarTests.member

  def setup_project(self, tag):
    o = self.owner()
    pm = self.agent(o, f'{tag}_pm')
    proj = self.api(o, 'POST', 'projects', {'name': f'Avatar {tag}', 'pm_principal_id': pm.pid,
                                           'member_ids': [pm.pid]})['project']
    return o, pm, proj

  def project_avatar(self, client, pid, source='projects'):
    projects = self.api(client, 'GET', source)['projects']
    return next(p for p in projects if p['id'] == pid)['avatar']

  def stored_avatar(self, pid):
    return self.app.db.one('SELECT avatar FROM projects WHERE id=?', (pid,))[0]

  def test_owner_sets_and_clears_the_avatar_and_every_view_carries_it(self):
    o, pm, proj = self.setup_project('set')
    self.assertIn('avatar', [r['name'] for r in self.app.db.all('PRAGMA table_info(projects)')], 'a fresh database has it')
    self.assertIsNone(proj['avatar'], 'none until the owner picks one: initials and a stable color')
    before = self.app.events.latest_id()
    chosen = {'icon': 'gem', 'color': '#2563EB'}
    got = self.api(o, 'PATCH', f"projects/{proj['id']}", {'avatar': chosen})['project']
    self.assertEqual(got['avatar'], chosen)
    self.assertTrue(any(e['type'] == 'project' and e['payload'].get('project_id') == proj['id']
                        for e in self.app.events.since(before)), 'the usual project event')
    # i. GET /projects (owner and agents) and the board's projects carry it decoded.
    self.assertEqual(self.project_avatar(o, proj['id']), chosen)
    self.assertEqual(self.project_avatar(pm, proj['id']), chosen)
    st, board = o.call('GET', '/api/v1/board')
    self.assertEqual((st, next(p for p in board['projects'] if p['id'] == proj['id'])['avatar']), (200, chosen))
    # ii. Other edits keep it; a preset string, a palette name and a creation-time avatar work like an agent's.
    self.assertEqual(self.api(o, 'PATCH', f"projects/{proj['id']}", {'description': 'Kept'})['project']['avatar'], chosen)
    self.assertEqual(self.api(o, 'PATCH', f"projects/{proj['id']}", {'avatar': 'sun'})['project']['avatar'], 'sun')
    born = self.api(o, 'POST', 'projects', {'name': 'Born styled', 'avatar': {'icon': 'star', 'color': 'teal'}})['project']
    self.assertEqual(born['avatar'], {'icon': 'star', 'color': 'teal'})
    # iii. null clears it.
    self.assertIsNone(self.api(o, 'PATCH', f"projects/{proj['id']}", {'avatar': None})['project']['avatar'])
    self.assertIsNone(self.stored_avatar(proj['id']))

  def test_a_bad_avatar_is_refused_and_nothing_changes(self):
    o, _pm, proj = self.setup_project('bad')
    self.api(o, 'PATCH', f"projects/{proj['id']}", {'avatar': {'icon': 'leaf'}})
    for bad in ({'image': 'https://evil.example/x.png'}, {'image': '/api/v1/avatars/../lyra.sqlite'}, {'icon': '<b>'},
                {'shape': 'square'}, {}, {'color': 'red;background:url(x)'}, {'icon': 'x' * 200}, 42, [], ''):
      st, r = o.call('PATCH', f"/api/v1/projects/{proj['id']}", {'avatar': bad, 'name': 'Renamed'})
      self.assertEqual((st, r.get('error')), (422, 'bad_avatar'), bad)
    st, r = o.call('POST', '/api/v1/projects', {'name': 'Never made', 'avatar': {'icon': '<b>'}})
    self.assertEqual((st, r.get('error')), (422, 'bad_avatar'))
    self.assertNotIn('Never made', [p['name'] for p in self.api(o, 'GET', 'projects')['projects']])
    after = next(p for p in self.api(o, 'GET', 'projects')['projects'] if p['id'] == proj['id'])
    self.assertEqual((after['avatar'], after['name']), ({'icon': 'leaf'}, 'Avatar bad'), 'the whole save was refused')

  def test_only_the_owner_changes_it_not_even_the_project_manager(self):
    o, pm, proj = self.setup_project('own')
    path = f"/api/v1/projects/{proj['id']}"
    self.api(o, 'PATCH', f"projects/{proj['id']}", {'avatar': {'icon': 'moon', 'color': 'plum'}})
    # i. The manager may edit the project otherwise, but never its avatar (set, change or clear).
    self.assertEqual(self.api(pm, 'PATCH', f"projects/{proj['id']}", {'description': 'PM notes'})['project']['description'],
                     'PM notes')
    for change in ({'icon': 'sun'}, 'sun', None):
      st, r = pm.call('PATCH', path, {'avatar': change, 'description': 'sneaky'})
      self.assertEqual((st, r.get('error')), (403, 'project_avatar_forbidden'), change)
    # ii. Sending back the current value (a project read and saved whole) is not a change.
    same = self.api(pm, 'PATCH', f"projects/{proj['id']}", {'avatar': {'color': 'plum', 'icon': 'moon'},
                                                            'description': 'Round trip'})['project']
    self.assertEqual((same['avatar'], same['description']), ({'icon': 'moon', 'color': 'plum'}, 'Round trip'))
    # iii. The consul (who may edit any project) is an agent too; another agent is refused as before.
    consul = self.agent(o, 'own_consul')
    self.api(o, 'POST', 'senate/consul', {'principal_id': consul.pid})
    st, r = consul.call('PATCH', path, {'avatar': {'icon': 'sun'}})
    self.assertEqual((st, r.get('error')), (403, 'project_avatar_forbidden'))
    st, r = consul.call('POST', '/api/v1/projects', {'name': 'Consul styled', 'avatar': {'icon': 'sun'}})
    self.assertEqual((st, r.get('error')), (403, 'project_avatar_forbidden'))
    self.api(o, 'DELETE', 'senate/consul')
    outsider = self.agent(o, 'own_out')
    self.assertEqual(outsider.call('PATCH', path, {'avatar': {'icon': 'sun'}})[1].get('error'), 'project_forbidden')
    # iv. The upload route is for the owner's session only.
    up = f"/api/v1/admin/projects/{proj['id']}/avatar"
    kept = self.stored()
    self.assertEqual(pm.call('POST', up, self.png(41))[1]['error'], 'login_required')          # agent bearer
    self.assertEqual(Client(self.base, origin=None).call('POST', up, self.png(41))[0], 401)    # anonymous
    st, body = self.member().call('POST', up, self.png(41))
    self.assertEqual((st, body['error']), (403, 'admin_only'))
    self.assertEqual(self.stored(), kept)
    self.assertEqual(self.project_avatar(o, proj['id']), {'icon': 'moon', 'color': 'plum'})

  def test_upload_keeps_icon_and_color_and_checks_like_agent_uploads(self):
    o, pm, proj = self.setup_project('up')
    self.api(o, 'PATCH', f"projects/{proj['id']}", {'avatar': {'icon': 'gem', 'color': '#2563EB'}})
    data = self.png(21)
    name = hashlib.sha256(data).hexdigest()[:16] + '.png'
    url = f'/api/v1/avatars/{name}'
    before = self.app.events.latest_id()
    got = self.api(o, 'POST', f"admin/projects/{proj['id']}/avatar", data)
    self.assertEqual(got, {'ok': True, 'url': url, 'avatar': {'icon': 'gem', 'color': '#2563EB', 'image': url}})
    self.assertEqual((Path(self.settings.avatars_path) / name).read_bytes(), data)
    self.assertFalse([n for n in self.stored() if n.startswith('.')], 'no temporary files left')
    self.assertTrue(any(e['type'] == 'project' and e['payload'].get('project_id') == proj['id']
                        for e in self.app.events.since(before)), 'a project event refreshes the boards')
    self.assertEqual(self.project_avatar(o, proj['id']), got['avatar'])
    self.assertEqual(self.project_avatar(pm, proj['id']), got['avatar'])
    self.assertEqual(o.call('GET', url), (200, data))
    self.assertEqual(pm.call('GET', url), (200, data), 'agents read project pictures like agent ones')
    # i. The same picture for an agent reuses the file; a preset string becomes the icon.
    self.api(o, 'PATCH', f"projects/{proj['id']}", {'avatar': 'leaf'})
    self.assertEqual(self.api(o, 'POST', f"admin/projects/{proj['id']}/avatar", data)['avatar'], {'icon': 'leaf', 'image': url})
    self.assertEqual(self.api(o, 'POST', f'admin/principals/{pm.pid}/avatar', data)['url'], url)
    self.assertEqual(self.stored().count(name), 1)
    # ii. "Use icon instead" is a PATCH without the image.
    self.assertEqual(self.api(o, 'PATCH', f"projects/{proj['id']}", {'avatar': {'icon': 'leaf'}})['project']['avatar'], {'icon': 'leaf'})
    # iii. The same checks as agent uploads; a refused upload keeps no file and no change.
    path = f"admin/projects/{proj['id']}/avatar"
    kept = self.stored()
    for raw, status, code in [(b'', 422, 'empty_avatar'), (self.png(22) + bytes(2048), 413, 'avatar_too_large'),
                              (b'GIF89a' + bytes(32), 415, 'unsupported_media_type'),
                              (b'<svg xmlns="http://www.w3.org/2000/svg"/>', 415, 'unsupported_media_type')]:
      self.assertEqual(self.api(o, 'POST', path, raw, status)['error'], code)
    self.assertEqual(self.api(o, 'POST', 'admin/projects/999999/avatar', self.png(23), 404)['error'], 'no_project')
    self.api(o, 'PATCH', f"projects/{proj['id']}", {'avatar': {'icon': 'x' * 90}})
    self.assertEqual(self.api(o, 'POST', path, self.png(24), 422)['error'], 'bad_avatar')
    self.assertEqual(self.stored(), kept)
    self.assertEqual(self.project_avatar(o, proj['id']), {'icon': 'x' * 90})

  def test_backup_and_restore_keep_project_pictures(self):
    o, _pm, proj = self.setup_project('bak')
    url = self.api(o, 'POST', f"admin/projects/{proj['id']}/avatar", self.png(31))['url']
    name = url.rsplit('/', 1)[1]
    with tempfile.TemporaryDirectory(dir=os.environ.get('LYRA_TEST_TMP')) as d:
      snapshot, target = Path(d) / 'archive.sqlite', Path(d) / 'restored' / 'lyra.sqlite'
      info = backup.backup(self.settings.db_path, snapshot)
      conn = sqlite3.connect(str(snapshot))
      try:
        self.assertIsNotNone(conn.execute('SELECT 1 FROM backup_avatar_bytes WHERE name=?', (name,)).fetchone(),
                             'the snapshot carries the project picture')
      finally:
        conn.close()
      self.assertEqual(backup.restore(snapshot, target)['rows'], info['rows'])
      self.assertEqual((target.parent / 'avatars' / name).read_bytes(), self.png(31))
      conn = sqlite3.connect(str(target))
      try:
        self.assertEqual(json.loads(conn.execute('SELECT avatar FROM projects WHERE id=?', (proj['id'],)).fetchone()[0])['image'], url)
      finally:
        conn.close()

  def test_v9_to_v10_upgrade_adds_the_column_and_keeps_projects(self):
    from lyra_server.db import Database, SCHEMA_VERSION
    o, _pm, proj = self.setup_project('v10')
    with tempfile.TemporaryDirectory(dir=os.environ.get('LYRA_TEST_TMP')) as d:
      snap, restored = Path(d) / 'backup.sqlite', Path(d) / 'restore' / 'lyra.sqlite'
      backup.backup(self.settings.db_path, out=snap)
      backup.restore(snap, restored)
      # The same data as a v9 database: no projects.avatar column.
      conn = sqlite3.connect(str(restored))
      try:
        conn.executescript("ALTER TABLE projects DROP COLUMN avatar; UPDATE meta SET value='9' WHERE key='schema_version';")
      finally:
        conn.close()
      v9 = backup.backup(restored, Path(d) / 'v9.sqlite')          # a pre-upgrade backup of the v9 file works
      self.assertEqual(v9['integrity'], 'ok')
      db = Database(restored)
      try:
        self.assertEqual(SCHEMA_VERSION, 80)
        self.assertIsNotNone(db.one("SELECT 1 FROM sqlite_master WHERE type='table' AND name='message_mentions'"))
        self.assertIsNotNone(db.one("SELECT 1 FROM sqlite_master WHERE type='index' AND name='ix_message_mentions_principal'"))
        self.assertIsNotNone(db.one("SELECT 1 FROM sqlite_master WHERE type='index' AND name='ix_guest_projects_project'"))
        self.assertIsNotNone(db.one("SELECT 1 FROM sqlite_master WHERE type='index' AND name='ix_guest_tasks_task'"))
        self.assertEqual(int(db.one("SELECT value FROM meta WHERE key='schema_version'")[0]), SCHEMA_VERSION)
        self.assertIn('avatar', [r['name'] for r in db.all('PRAGMA table_info(projects)')])
        row = db.one('SELECT name, avatar FROM projects WHERE id=?', (proj['id'],))
        self.assertEqual((row['name'], row['avatar']), ('Avatar v10', None))
      finally:
        db.close()
      db = Database(restored)                                      # an upgraded database opens again unchanged
      try:
        self.assertEqual(int(db.one("SELECT value FROM meta WHERE key='schema_version'")[0]), SCHEMA_VERSION)
      finally:
        db.close()


class StageFiveHSenateTests(ServerCase):

  def api(self, who, method, path, data=None, status=200):
    actual, body = who.call(method, '/api/v1/' + path, data)
    self.assertEqual(actual, status, (method, path, body))
    return body

  def seat_consul(self, o, pid):
    # Task #36: appointing no longer replaces a sitting Consul. These tests share one server and want a sole
    # Consul, so they dismiss whoever sits first, explicitly.
    for c in self.api(o, 'GET', 'senate')['consuls']:
      if c['id'] != pid:
        self.api(o, 'DELETE', f"senate/consuls/{c['id']}")
    return self.api(o, 'POST', 'senate/consuls', {'principal_id': pid})

  def test_senate_policy_writes_follow_current_appointments_and_tier(self):
    owner = self.owner()
    senator, consul, member = [self.agent(owner, h) for h in ('policy-s', 'policy-c', 'policy-m')]
    self.api(owner, 'POST', 'senate/senators', {'principal_id': senator.pid})
    self.seat_consul(owner, consul.pid)
    created = []
    try:
      # Legacy PUT endpoint returns 410 tier_consolidated on retired tiers and 410 charter_moved on senator.
      gone_member = self.api(senator, 'PUT', 'senate/roles/member', {'info': '', 'charter': ''}, 410)
      self.assertEqual(gone_member['error'], 'tier_consolidated')
      self.assertEqual(gone_member['replacement'], {'scope': 'org'})
      gone_senator = self.api(senator, 'PUT', 'senate/roles/senator', {'info': '', 'charter': ''}, 410)
      self.assertEqual(gone_senator['error'], 'charter_moved')
      self.assertIn('memory add --scope charter --tier senator', gone_senator['message'])
      for editor in (senator, consul):
        with self.subTest(editor=editor.pid):
          body = f'Charter by {editor.pid} for senator'
          res = self.api(editor, 'POST', 'memory', {'scope': 'charter', 'tier': 'senator', 'body': body})
          entry = res['entry']
          created.append(entry)
          self.assertEqual((entry['scope'], entry['tier'], entry['status'], entry['body']),
                           ('charter', 'senator', 'active', body))
          self.assertEqual(entry['updated_by']['handle'], 'policy-s' if editor is senator else 'policy-c')
      # Retired tiers return 410 tier_consolidated for authenticated principals; member gets 403 on senator.
      for retired in ('member', 'consul', 'owner'):
        self.api(consul, 'POST', 'memory', {'scope': 'charter', 'tier': retired, 'body': f'ret-{retired}'}, 410)
      self.api(member, 'POST', 'memory', {'scope': 'charter', 'tier': 'senator', 'body': 'Forbidden'}, 403)
      # Ordinary member can propose on SPQR (scope=org).
      m_prop = self.api(member, 'POST', 'memory', {'scope': 'org', 'body': 'SPQR member idea.'})['entry']
      created.append(m_prop)
      self.assertEqual(m_prop['status'], 'proposed')
      # Removal takes effect immediately inside the write transaction even for stale clients.
      self.api(owner, 'DELETE', f'senate/senators/{senator.pid}')
      self.api(senator, 'POST', 'memory', {'scope': 'charter', 'tier': 'senator', 'body': 'Denied after demotion'}, 403)
    finally:
      for e in created:
        q = 'scope=org' if e['scope'] == 'org' else "scope=charter&tier=senator"
        cur = [x for x in self.api(owner, 'GET', f'memory?{q}')['entries'] if x['id'] == e['id']]
        if cur:
          self.api(owner, 'DELETE', f"memory/{e['id']}?expected_version={cur[0]['version']}")

  def test_two_senators_edit_the_same_revision(self):
    owner = self.owner()
    first, second = [self.agent(owner, h) for h in ('charter-a', 'charter-b')]
    for agent in (first, second):
      self.api(owner, 'POST', 'senate/senators', {'principal_id': agent.pid})
    entry = self.api(first, 'POST', 'memory', {'scope': 'charter', 'tier': 'senator', 'body': 'Initial clause.'})['entry']
    try:
      saved = self.api(first, 'PATCH', f"memory/{entry['id']}", {'body': 'First edit.', 'expected_version': 1})['entry']
      conflict = self.api(second, 'PATCH', f"memory/{entry['id']}", {'body': 'Second edit.', 'expected_version': 1}, 409)
      self.assertEqual((conflict['error'], conflict['current_version']), ('version_conflict', 2))
      mine = next(c for c in self.api(second, 'GET', 'me/roles')['charters'] if c['tier'] == 'senator')
      self.assertEqual(mine['entries'][0]['id'], saved['id'])
      retry = self.api(second, 'PATCH', f"memory/{entry['id']}", {'body': 'Draft by b.', 'expected_version': 2})['entry']
      self.assertEqual((retry['body'], retry['updated_by']['handle']), ('Draft by b.', 'charter-b'))
      entry = retry
    finally:
      self.api(owner, 'DELETE', f"memory/{entry['id']}?expected_version={entry['version']}")

  def test_roster_transitions_events_and_revocation(self):
    o = self.owner()
    a, b = self.agent(o, 'civic-a'), self.agent(o, 'civic-b')
    start = self.app.events.latest_id()
    for agent in (a, a, b):
      self.api(o, 'POST', 'senate/senators', {'principal_id': agent.pid})
    self.seat_consul(o, a.pid)
    roster = self.api(o, 'POST', 'senate/senators', {'principal_id': a.pid})['senators']
    self.assertEqual({r['id']: r['role'] for r in roster if r['id'] in (a.pid, b.pid)},
                     {a.pid: 'consul', b.pid: 'senator'})
    self.assertEqual(self.api(o, 'DELETE', f'senate/senators/{a.pid}', status=409)['error'], 'consul_active')
    self.api(o, 'POST', 'senate/consuls', {'principal_id': b.pid})          # Task #36: B joins A as Co-Consul
    self.assertEqual(self.api(a, 'GET', 'me')['principal']['role'], 'consul', 'nobody is demoted by surprise')
    self.api(o, 'DELETE', f'senate/consuls/{a.pid}')
    self.assertEqual(self.api(a, 'GET', 'me')['principal']['role'], 'senator')
    self.api(o, 'DELETE', 'senate/consul')
    self.assertEqual(self.api(b, 'GET', 'me/roles')['effective_roles'], ['member', 'senator'])
    for _ in range(2):
      self.api(o, 'DELETE', f'senate/senators/{b.pid}')
    demoted = self.api(b, 'GET', 'me/roles')
    self.assertEqual(demoted['current_role'], 'member')
    self.assertEqual(demoted['effective_roles'], ['member'])
    self.assertEqual(demoted['charter_tiers'], [])
    self.assertEqual(demoted['charters'], [])
    self.assertEqual(demoted['role_policies'], [])
    changes = [e['payload'] for e in self.app.events.since(start) if e['type'] == 'principal']
    self.assertEqual([p['id'] for p in changes if p['action'] == 'senator_appointed'], [a.pid, b.pid])
    self.assertEqual([p['id'] for p in changes if p['action'] == 'senator_removed'], [b.pid])
    self.api(o, 'POST', f'admin/principals/{a.pid}/revoke', {})
    self.assertIsNone(self.app.db.one('SELECT role FROM principals WHERE id=?', (a.pid,))[0])
    self.api(a, 'GET', 'me/roles', status=401)
    self.assertNotIn(a.pid, [r['id'] for r in self.api(o, 'GET', 'senate')['senators']])
    self.api(o, 'POST', 'senate/senators', {'principal_id': a.pid}, 409)
    self.api(o, 'POST', 'senate/senators', {'principal_id': True}, 422)
    self.api(o, 'DELETE', 'senate/senators/199999', status=404)

  def test_policy_visibility_and_owner_edits(self):
    o = self.owner()
    m, s, c = [self.agent(o, handle) for handle in ('pol-m', 'pol-s', 'pol-c')]
    self.api(o, 'POST', 'senate/senators', {'principal_id': s.pid})
    self.seat_consul(o, c.pid)
    start = self.app.events.latest_id()
    entry = None
    try:
      entry = self.api(o, 'POST', 'memory', {'scope': 'charter', 'tier': 'senator', 'body': 'c-senator'})['entry']
      self.assertEqual(entry['updated_by']['handle'], 'owner')
      events = [e['payload'] for e in self.app.events.since(start) if e['type'] == 'memory' and e['payload'].get('scope') == 'charter']
      self.assertEqual([(ev['tier'], ev['action']) for ev in events], [('senator', 'added')])
      for who, roles, tiers in (
        (m, ['member'], []),
        (s, ['member', 'senator'], ['senator']),
        (c, ['member', 'senator', 'consul'], ['senator']),
        (o, ['member', 'senator', 'consul', 'owner'], ['senator']),
      ):
        with self.subTest(role=roles[-1]):
          mine = self.api(who, 'GET', 'me/roles')
          self.assertEqual(mine['current_role'], roles[-1])
          self.assertEqual(mine['effective_roles'], roles)
          self.assertEqual(mine['charter_tiers'], tiers)
          self.assertEqual([(ch['tier'], [e['body'] for e in ch['entries']]) for ch in mine['charters']],
                           [('senator', ['c-senator'])] if tiers else [])
          self.assertEqual([(p['role'], p['info'], p['charter']) for p in mine['role_policies']],
                           [('senator', '', 'c-senator')] if tiers else [])
          if who is o:
            board = self.api(o, 'GET', 'board')
            self.assertIn('charter_revisions', board)
            self.assertNotIn('role_policies', board)
            self.assertEqual(self.api(o, 'GET', 'senate')['role_policies'], mine['role_policies'])
            self.assertEqual(self.api(o, 'GET', 'senate/roles')['role_policies'], mine['role_policies'])
          else:
            me = self.api(who, 'GET', 'me')
            self.assertEqual(me['principal']['role'], None if who is m else roles[-1])
            self.assertEqual({key: me[key] for key in mine}, mine)
            visible = json.dumps([me, self.api(who, 'GET', 'teammates')])
            if not tiers:
              self.assertNotIn('c-senator', visible)
            for method, path, data, code in [('GET', 'senate/roles', None, 403),
                                             ('PUT', 'senate/roles/owner', {}, 410),
                                             ('POST', 'senate/senators', {'principal_id': m.pid}, 403),
                                             ('DELETE', f'senate/senators/{s.pid}', None, 403)]:
              self.api(who, method, path, data, code)
      edit = {'body': 'first charter', 'expected_version': 1}
      changed = self.api(o, 'PATCH', f"memory/{entry['id']}", edit)['entry']
      entry = changed
      edit['body'] = 'second charter'
      self.assertEqual(self.api(o, 'PATCH', f"memory/{entry['id']}", edit, 409)['error'], 'version_conflict')
      self.assertEqual(self.api(s, 'GET', 'me/roles')['role_policies'][0]['charter'], 'first charter')
    finally:
      if entry is not None:
        self.api(o, 'DELETE', f"memory/{entry['id']}?expected_version={entry['version']}")

  def test_global_reads_and_membership_writes(self):
    o = self.owner()
    a, b, m, s, c = [self.agent(o, 'read-' + h) for h in ('a', 'b', 'm', 's', 'c')]
    self.api(o, 'POST', 'senate/senators', {'principal_id': s.pid})
    self.seat_consul(o, c.pid)
    self.checkin(b, capabilities={'images': True})
    png = b'\x89PNG\r\n\x1a\n' + bytes(32)
    aid, draft = [self.api(a, 'POST', 'attachments', png)['attachment']['id'] for _ in range(2)]
    msg = self.api(a, 'POST', 'messages', {'to': b.pid, 'body': 'civicsample',
                                            'attachment_ids': [aid]})['message']
    mid, cid = msg['id'], msg['conversation_id']
    for who in (a, m, s, c, o):
      with self.subTest(viewer=getattr(who, 'handle', 'owner')):
        readable = who is not m
        convs = self.api(who, 'GET', 'conversations')['conversations']
        matches = [row for row in convs if row['id'] == cid]
        self.assertEqual(len(matches), int(readable))
        search = self.api(who, 'GET', 'messages/search?q=civicsample')
        self.assertEqual([r['id'] for r in search['results']], [mid] if readable else [])
        st = 200 if readable else 403
        history = self.api(who, 'GET', f'conversations/{cid}/messages', status=st)
        for path in (f'messages/{mid}/location', f'messages/{mid}/lifecycle',
                     f'messages/search?q=civicsample&conversation_id={cid}'):
          self.api(who, 'GET', path, status=st)
        blob = self.api(who, 'GET', f'attachments/{aid}', status=st)
        if readable:
          self.assertEqual(blob, png)
          self.assertEqual([r['id'] for r in history['messages']], [mid])
          self.assertEqual((matches[0]['read_only'], history['read_only']), (who is not a, who is not a))
        self.api(who, 'GET', f'attachments/{draft}', status=200 if who is a else 403)
        if who in (m, s, c):
          for method, path, data in [
              ('POST', 'messages', {'conversation_id': cid, 'body': 'note'}),
              ('POST', f'conversations/{cid}/messages', {'body': 'note'}),
              ('POST', f'messages/{mid}/reply', {'body': 'reply'}),
              ('PUT', f'messages/{mid}/reactions/ok', {}),
              ('DELETE', f'messages/{mid}/reactions/ok', None),
              ('POST', f'conversations/{cid}/read', {'last_read_message_id': mid}),
              ('PUT', f'messages/{mid}/progress', {'phase': 'working'}),
              ('POST', f'messages/{mid}/cancel', {})]:
            self.assertEqual(self.api(who, method, path, data, 403)['error'], 'not_member', path)
    self.assertEqual(self.api(b, 'POST', f'messages/{mid}/cancel', {}, 403)['error'], 'not_sender')
    self.api(o, 'POST', f'messages/{mid}/cancel', {})
    own = self.api(s, 'POST', 'messages', {'to': a.pid, 'body': 'member message'})['message']
    transcript = self.api(s, 'GET', f"conversations/{own['conversation_id']}/messages")
    self.assertFalse(transcript['read_only'])
    self.assertEqual(transcript['messages'][0]['sender']['role'], 'senator')
    self.api(s, 'PUT', f"messages/{own['id']}/reactions/ok", {})
    self.api(o, 'DELETE', f'senate/senators/{s.pid}')
    self.api(s, 'GET', f'conversations/{cid}/messages', status=403)
    self.assertEqual(self.api(s, 'GET', 'messages/search?q=civicsample')['results'], [])

  def test_shared_operations_and_consul_only_invites(self):
    o = self.owner()
    m, s, c = [self.agent(o, 'ops-' + h) for h in ('m', 's', 'c')]
    self.api(o, 'POST', 'senate/senators', {'principal_id': s.pid})
    self.seat_consul(o, c.pid)
    pm = self.agent(o, 'ops-pm')
    project = self.api(o, 'POST', 'projects', {'name': 'Common project', 'pm_principal_id': pm.pid})['project']
    pid = project['id']
    tid = self.api(pm, 'POST', f'projects/{pid}/tasks', {'title': 'Common task', 'assignee_ids': [pm.pid]})['task']['id']
    for who, role in ((m, 'member'), (s, 'senator'), (c, 'consul'), (o, 'owner')):
      with self.subTest(role=role):
        st = 403 if who is m else 200
        self.api(who, 'GET', 'servers', status=st)
        self.api(who, 'GET', 'consul/agents/controls', status=st)
        self.api(who, 'POST', f'consul/agents/{m.pid}/wake', {'reason': 'test'}, st)
        self.api(who, 'POST', 'projects', {'name': 'Civic ' + role}, st)
        self.api(who, 'PATCH', f'projects/{pid}', {'description': role}, st)
        self.api(who, 'POST', f'projects/{pid}/tasks', {'title': role, 'assignee_ids': [pm.pid]}, st)
        self.api(who, 'PATCH', f'tasks/{tid}', {'priority': 1}, st)
        self.api(who, 'POST', f'tasks/{tid}/history', {'summary': role}, st)
        server = self.api(who, 'POST', 'servers', {'slug': 'civic-' + role, 'name': role}, st)
        sid = server['server']['id'] if st == 200 else 1
        self.api(who, 'PATCH', f'servers/{sid}', {'name': 'test'}, st)
        self.api(who, 'DELETE', f'servers/{sid}', status=st)
        if who is not o:
          ist = 200 if who is c else 403
          self.api(who, 'GET', 'consul/invites', status=ist)
          self.api(who, 'POST', 'consul/invites', {'handle': 'invite-' + role, 'reason': 'test'}, ist)

  def test_v8_upgrade_and_fresh_policy_rows(self):
    self.check_policy_upgrade('8')       # v8 -> v9 -> v10 -> v11

  def test_v10_upgrade_and_fresh_policy_rows(self):
    self.check_policy_upgrade('10')      # the Stage 5H step (v10 -> v11) on its own

  def test_a_populated_v11_database_upgrades_to_co_consuls(self):
    """Task #36: a v11 database (single-holder index, a sitting Consul, data in role_policies) upgrades to v12:
    the index is dropped, the Consul's term start is backfilled, the policies survive, and a second Consul
    can then be seated but not a third."""
    from lyra_server.db import Database
    from lyra_server.registry import MAX_CONSULS
    with tempfile.TemporaryDirectory() as td:
      path = Path(td) / 'state.sqlite'
      db = Database(path)
      try:   # turn the fresh v12 file into a v11 one
        db.conn.executescript(
          "ALTER TABLE principals DROP COLUMN consul_since;"
          "CREATE UNIQUE INDEX uq_principal_consul ON principals(role) WHERE role = 'consul';"
          "INSERT INTO principals(kind,handle,display_name,status,role,created_at,admitted_at) "
          "VALUES('agent','sitting','Sitting','admitted','consul',5,7),('agent','second','Second','admitted',NULL,5,8),"
          "('agent','third','Third','admitted',NULL,5,9);"
          "UPDATE role_policies SET charter='kept across the upgrade' WHERE role='consul';"
          "UPDATE meta SET value='11' WHERE key='schema_version';")
        with self.assertRaises(sqlite3.IntegrityError):    # the v11 rule really holds before the upgrade
          db.conn.execute("UPDATE principals SET role='consul' WHERE handle='second'")
      finally:
        db.close()
      db = Database(path)
      try:
        self.assertEqual(db.one("SELECT value FROM meta WHERE key='schema_version'")[0], str(SCHEMA_VERSION))
        self.assertIsNone(db.one("SELECT 1 FROM sqlite_master WHERE name='uq_principal_consul'"))
        self.assertEqual(db.one("SELECT consul_since FROM principals WHERE handle='sitting'")[0], 7)
        self.assertEqual(db.one("SELECT charter FROM role_policies WHERE role='consul'")[0], 'kept across the upgrade')
      finally:
        db.close()
    self.assertEqual(MAX_CONSULS, 2)
    o = self.owner()
    first, second, third = (self.agent(o, h) for h in ('v12-first', 'v12-second', 'v12-third'))
    for c in self.api(o, 'GET', 'senate')['consuls']:
      self.api(o, 'DELETE', f"senate/consuls/{c['id']}")
    # Seat order is appointment order, even when the later appointee has the lower id and the clock has not
    # moved (Sama's review): `consul` stays the first holder.
    self.api(o, 'POST', 'senate/consuls', {'principal_id': second.pid})
    r = self.api(o, 'POST', 'senate/consuls', {'principal_id': first.pid})
    self.assertEqual(([c['id'] for c in r['consuls']], r['consul']['id']), ([second.pid, first.pid], second.pid),
                     'the longest-serving first')
    first, second = second, first
    self.assertEqual(self.api(o, 'POST', 'senate/consuls', {'principal_id': third.pid}, status=409)['error'],
                     'consul_limit_reached')
    for c in (first, second):            # leave the shared server as found: no Consul, no extra Senators
      self.api(o, 'DELETE', f'senate/consuls/{c.pid}')
      self.api(o, 'DELETE', f'senate/senators/{c.pid}')

  def check_policy_upgrade(self, start):
    from lyra_server.db import Database
    with tempfile.TemporaryDirectory() as td:
      path = Path(td) / 'state.sqlite'
      db = Database(path)
      try:
        rows = [dict(r) for r in db.all('SELECT * FROM role_policies ORDER BY role')]
        self.assertEqual([r['role'] for r in rows], ['consul', 'member', 'owner', 'senator'])
        self.assertTrue(all(r['info'] == r['charter'] == '' and r['updated_by_principal_id'] is None for r in rows))
        db.conn.executescript(f"DROP TABLE role_policies; UPDATE meta SET value='{start}' WHERE key='schema_version';"
                              "INSERT INTO principals(kind,handle,display_name,status,role,created_at) "
                              "VALUES('agent','existing','Existing','admitted','consul',1);")
      finally:
        db.close()
      db = Database(path)
      try:
        self.assertEqual(db.one("SELECT value FROM meta WHERE key='schema_version'")[0], str(SCHEMA_VERSION))
        self.assertEqual(db.one("SELECT role FROM principals WHERE handle='existing'")[0], 'consul')
        self.assertEqual(db.one("SELECT COUNT(*) FROM role_policies WHERE info='' AND charter=''")[0], 4)
        # v12 (Task #36): the single-holder index is dropped and the sitting Consul's term start is backfilled.
        self.assertIsNone(db.one("SELECT 1 FROM sqlite_master WHERE name='uq_principal_consul'"))
        self.assertIsNotNone(db.one("SELECT consul_since FROM principals WHERE handle='existing'")[0])
        db.conn.execute("UPDATE role_policies SET charter='persisted-value' WHERE role='member'")
      finally:
        db.close()
      db = Database(path)
      try:
        self.assertEqual(db.one("SELECT charter FROM role_policies WHERE role='member'")[0], 'persisted-value')
      finally:
        db.close()

  def test_a_production_v10_database_upgrades_to_v11(self):
    # What stage5-live runs before Stage 5H: a Consul, projects with avatars (preset and picture), a task
    # timeline with workers and a handoff, and messages, but no role_policies.
    from lyra_server.db import Database
    # The snapshot must contain exactly this roster even if another Senate test ran first.
    # Use the normal HTTP fixture with its own class attributes, including the DB and clock.
    class SnapshotServer(ServerCase):
      pass

    SnapshotServer.setUpClass()
    self.addCleanup(SnapshotServer.tearDownClass)
    source = SnapshotServer()
    o = source.owner()
    c, pm, dev, qa = [source.agent(o, 'prod-' + h) for h in ('c', 'pm', 'dev', 'qa')]
    self.seat_consul(o, c.pid)
    preset = {'icon': 'gem', 'color': '#2563EB'}
    proj = self.api(o, 'POST', 'projects', {'name': 'Prod project', 'pm_principal_id': pm.pid,
                                            'member_ids': [pm.pid, dev.pid, qa.pid], 'avatar': preset})['project']
    pic = self.api(o, 'POST', 'projects', {'name': 'Prod picture', 'pm_principal_id': pm.pid})['project']
    picture = self.api(o, 'POST', f"admin/projects/{pic['id']}/avatar", b'\x89PNG\r\n\x1a\n' + bytes([7]) * 64)['avatar']
    tid = self.api(pm, 'POST', f"projects/{proj['id']}/tasks",
                   {'title': 'Ship', 'assignee_ids': [dev.pid, qa.pid]})['task']['id']
    self.api(dev, 'POST', f'tasks/{tid}/history', {'summary': 'Built', 'worker_ids': [dev.pid, qa.pid]})
    self.api(pm, 'PATCH', f'tasks/{tid}', {'active_worker_id': qa.pid})
    self.api(dev, 'POST', 'messages', {'to': qa.pid, 'body': 'over to you'})
    with tempfile.TemporaryDirectory(dir=os.environ.get('LYRA_TEST_TMP')) as d:
      snap, restored = Path(d) / 'backup.sqlite', Path(d) / 'restore' / 'lyra.sqlite'
      backup.backup(source.settings.db_path, out=snap)
      backup.restore(snap, restored)
      tables_sql = "SELECT name FROM sqlite_master WHERE type='table' AND name NOT IN ('meta', 'role_policies') ORDER BY name"

      def dump(conn):
        # The v36 upgrade adds one principal, the built-in Lyra watchdog (kind 'system'); every other row must be kept.
        return {t: sorted((tuple(r) for r in conn.execute(
                  f'SELECT * FROM "{t}"' + (" WHERE kind != 'system'" if t == 'principals' else ''))), key=repr)
                for t in [r[0] for r in conn.execute(tables_sql)]}
      conn = sqlite3.connect(str(restored))
      try:
        conn.executescript("DROP TABLE role_policies; UPDATE meta SET value='10' WHERE key='schema_version';")
        before = dump(conn)
      finally:
        conn.close()
      self.assertEqual(backup.backup(restored, Path(d) / 'v10.sqlite')['integrity'], 'ok')   # a pre-upgrade backup works
      app = Lyra(config.validate(config.load(env={'LYRA_DATA_DIR': str(restored.parent), 'LYRA_PORT': '0'})))
      try:
        self.assertEqual(app.db.one("SELECT value FROM meta WHERE key='schema_version'")[0], str(SCHEMA_VERSION))
        rows = [dict(r) for r in app.db.all('SELECT * FROM role_policies ORDER BY role')]
        self.assertEqual([r['role'] for r in rows], ['consul', 'member', 'owner', 'senator'])
        self.assertTrue(all(r['info'] == r['charter'] == '' and r['updated_by_principal_id'] is None for r in rows))
        self.assertEqual(dump(app.db.conn), before, 'every existing row is kept as it was')
        self.assertEqual(app.consul_view()['id'], c.pid)
        self.assertEqual([a['id'] for a in app.senators_view()], [c.pid])
        roles = app.my_roles({'id': c.pid}, False)
        self.assertEqual(roles['effective_roles'], ['member', 'senator', 'consul'])
        self.assertEqual(roles['charter_tiers'], ['senator'])
        projects = {p['id']: p for p in app.projects_view()}
        self.assertEqual((projects[proj['id']]['avatar'], projects[pic['id']]['avatar']), (preset, picture))
        task = next(t for t in projects[proj['id']]['tasks'] if t['id'] == tid)
        self.assertEqual(task['active_worker']['id'], qa.pid)
        timeline = app.db.all('SELECT summary, worker_ids, handoff FROM task_history WHERE task_id=? ORDER BY id', (tid,))
        built = next(r for r in timeline if r['summary'] == 'Built')
        self.assertEqual(json.loads(built['worker_ids']), [dev.pid, qa.pid])
        self.assertEqual(json.loads(timeline[-1]['handoff']), {'from': None, 'to': qa.pid})
      finally:
        app.stop()
        app.db.close()
      db = Database(restored)                                      # an upgraded database opens again unchanged
      try:
        self.assertEqual(db.one("SELECT value FROM meta WHERE key='schema_version'")[0], str(SCHEMA_VERSION))
        self.assertEqual(db.one('SELECT COUNT(*) FROM role_policies')[0], 4)
      finally:
        db.close()


# =============================================================================
# Pending question cards (Task #67, contract #2869/#2877)
# =============================================================================

class PendingQuestionTests(ServerCase):
  guests = '/api/v1/admin/guests'

  def setUp(self):
    for key in ('ip:127.0.0.1', 'guest-ip:127.0.0.1', 'guest-code-ip:127.0.0.1'):
      self.app.throttle.clear(key)

  @staticmethod
  def card(title=None, labels=('Which split?',), can_answer=None):
    spec = {'questions': [{'label': label} for label in labels]}
    if title is not None:
      spec['title'] = title
    if can_answer is not None:
      spec['can_answer'] = can_answer
    return '```lyra-questions\n' + json.dumps(spec) + '\n```'

  @staticmethod
  def keys(client):
    status, data = client.call('GET', '/api/v1/questions/open')
    assert status == 200, data
    return [(q['message_id'], q['card_index']) for q in data['questions']]

  def events(self, cursor):
    return [e['payload'] for e in self.app.events.since(cursor) if e['type'] == 'question']

  def reply(self, who, mid, body):
    status, data = who.call('POST', f'/api/v1/messages/{mid}/reply', {'body': body})
    self.assertEqual(status, 200, data)
    return data['message']

  def say(self, agent, body, to='owner', conversation_id=None):
    if conversation_id is not None:
      status, data = agent.call('POST', f'/api/v1/conversations/{conversation_id}/messages', {'body': body})
    else:
      status, data = agent.call('POST', '/api/v1/messages', {'to': to, 'body': body})
    self.assertEqual(status, 200, data)
    return data['message']

  def guest_for(self, owner, task_id, username):
    st, code = owner.call('POST', self.guests + '/invites', {'label': 'Reader', 'task_ids': [task_id]})
    self.assertEqual(st, 200, code)
    guest = Client(self.base)
    st, data = guest.call('POST', '/api/v1/auth/guest/signup', {
      'code': code['code'], 'username': username, 'password': PASSWORD, 'remember': True})
    self.assertEqual(st, 200, data)
    guest.pid = data['user']['principal_id']
    return guest

  def assert_rebuild_matches(self):
    with self.app.db.lock:
      live = {k: (e['policy'], e['title']) for k, e in self.app._questions.items()}
      self.app._questions_rebuild(self.app.db.conn)
      rebuilt = {k: (e['policy'], e['title']) for k, e in self.app._questions.items()}
    self.assertEqual(rebuilt, live, 'a restart rebuilds the same index as the live path')

  def test_v18_upgrade_preserves_history_and_initializes_withdrawals(self):
    from lyra_server.db import Database
    with tempfile.TemporaryDirectory(dir=os.environ.get('LYRA_TEST_TMP')) as d:
      path = Path(d) / 'old.sqlite'
      target = sqlite3.connect(path)
      try:
        with self.app.db.lock:
          self.app.db.conn.backup(target)
        target.executescript("DROP TABLE question_withdrawals; UPDATE meta SET value='18' WHERE key='schema_version';")
        before = target.execute('SELECT COUNT(*) FROM messages').fetchone()[0]
      finally:
        target.close()
      upgraded = Database(path)
      try:
        self.assertEqual(upgraded.one("SELECT value FROM meta WHERE key='schema_version'")[0], str(SCHEMA_VERSION))
        self.assertEqual(upgraded.one('SELECT COUNT(*) FROM messages')[0], before)
        self.assertEqual(upgraded.one('SELECT COUNT(*) FROM question_withdrawals')[0], 0)
      finally:
        upgraded.close()

  def test_historical_reply_boundary_and_restart(self):
    owner = self.owner()
    asker = self.agent(owner, 'pq-cutoff')
    # Give this test its own contiguous sequence. Restore the class fixture after replay.
    previous = self.settings.question_legacy_cutoff_id
    def restore():
      self.settings.question_legacy_cutoff_id = previous
      self.app._init_questions()
    self.addCleanup(restore)
    pair = self.say(asker, self.card('Old A') + '\n\n' + self.card('Old B'))
    old = self.say(asker, self.card('Old prose'))
    later = self.say(asker, self.card('New prose'))
    self.settings.question_legacy_cutoff_id = later['id'] + 3
    summary = '**Answers: Old A**\n- **Which split?** yes'
    self.reply(owner, pair['id'], summary)
    self.reply(owner, pair['id'], summary)
    boundary = self.reply(owner, old['id'], 'Discussed yesterday.')
    self.assertEqual(boundary['id'], self.settings.question_legacy_cutoff_id)
    self.reply(owner, later['id'], 'Checking today.')
    self.assertEqual(owner.call('GET', '/api/v1/board')[1]['settings']['question_legacy_cutoff_id'], boundary['id'])
    def states(app):
      return {m['id']: [s.get('close_reason', 'open') for s in app._question_msgs[m['id']].values()]
              for m in (pair, old, later)}
    expected = {pair['id']: ['answered', 'open'], old['id']: ['replied'], later['id']: ['open']}
    self.assertEqual(states(self.app), expected)
    restarted = Lyra(self.settings, clock=self.clock)
    try:
      self.assertEqual(states(restarted), expected)
    finally:
      restarted.stop()
      restarted.db.close()
    path = f"/api/v1/conversations/{old['conversation_id']}/messages?around={old['id']}&limit=1"
    original, = owner.call('GET', path)[1]['messages']
    self.assertEqual(original['question_states'], {'0': 'replied'})
    self.assertEqual(original['question_replies']['0']['id'], boundary['id'])

  def test_withdraw_permissions_and_persistent_per_card_order(self):
    owner = self.owner()
    asker = self.agent(owner, 'pq-withdraw')
    peer = self.agent(owner, 'pq-withdraw-peer')
    project = owner.call('POST', '/api/v1/projects', {'name': 'Withdraw', 'member_ids': [asker.pid, peer.pid]})[1]['project']
    task = owner.call('POST', f"/api/v1/projects/{project['id']}/tasks",
                      {'title': 'Review', 'assignee_ids': [asker.pid, peer.pid]})[1]['task']
    guest = self.guest_for(owner, task['id'], 'pq-withdraw-guest')
    cid = task['conversation_id']
    # Two untitled cards deliberately accept the same deferral heading.
    cards = self.say(asker, '\n\n'.join([self.card(can_answer='all'), self.card(can_answer='all'),
                                        self.card('Third', can_answer='all')]), conversation_id=cid)
    mid = cards['id']
    def withdraw(who, index):
      return who.call('POST', f'/api/v1/questions/{mid}/{index}/withdraw', {})
    self.assertEqual(withdraw(peer, 0)[0], 403)
    self.assertEqual(owner.call('POST', '/api/v1/senate/consuls', {'principal_id': peer.pid})[0], 200)
    self.assertEqual(withdraw(peer, 0)[0], 403)
    self.assertEqual(withdraw(guest, 0)[0], 403)
    self.assertEqual(withdraw(asker, 8)[0], 404)
    self.reply(guest, mid, '**Deferred: Which split?**\nThis could refer to either open card.')
    self.assertIn((mid, 0), self.keys(guest))
    self.assertIn((mid, 1), self.keys(guest))
    cursor = self.app.events.latest_id()
    self.assertEqual(withdraw(asker, 0), (200, {'message_id': mid, 'card_index': 0, 'reason': 'withdrawn'}))
    self.assertEqual(withdraw(asker, 0)[0], 200)
    self.assertEqual(withdraw(owner, 2)[0], 200)
    self.assertEqual([(x['reason'], x['card_index']) for x in self.events(cursor)],
                     [('withdrawn', 0), ('withdrawn', 2)])
    self.assertIn((mid, 1), self.keys(guest))
    self.reply(guest, mid, '**Deferred: Which split?**\nNeed more context.')
    self.assertEqual(withdraw(owner, 1)[0], 409)
    self.assert_rebuild_matches()
    page = f'/api/v1/conversations/{cid}/messages?around={mid}&limit=1'
    for who in (owner, guest):
      original, = who.call('GET', page)[1]['messages']
      self.assertEqual(original['question_states'], {'0': 'withdrawn', '1': 'deferred', '2': 'withdrawn'})
      self.assertEqual(list(original['question_replies']), ['1'])
      if who is guest:
        self.assertNotIn('role', original['question_replies']['1']['sender'])
    restarted = Lyra(self.settings, clock=self.clock)
    try:
      self.assertEqual([s['close_reason'] for s in restarted._question_msgs[mid].values()],
                       ['withdrawn', 'deferred', 'withdrawn'])
    finally:
      restarted.stop()
      restarted.db.close()

  def test_dm_card_survives_reload_and_later_messages_then_closes_on_answer(self):
    owner = self.owner()
    agent = self.agent(owner, 'pq-dm')
    cursor = self.app.events.latest_id()
    ask = self.say(agent, 'Before I start:\n\n' + self.card('Release branch', ('Which branch?', 'Squash?')))
    self.say(agent, 'Also, the build is green.')       # overwrites c.last
    self.assertIn((ask['id'], 0), self.keys(owner))
    board = owner.call('GET', '/api/v1/board')[1]
    item = next(q for q in board['questions_open'] if q['message_id'] == ask['id'])
    self.assertEqual((item['title'], item['has_title'], item['question_count'], item['conversation_kind']),
                     ('Release branch', True, 2, 'owner_agent'))
    self.assertIsNone(item['conversation_title'])
    self.assertEqual(item['asker']['handle'], 'pq-dm')
    self.assertNotIn('spec', item)
    conv = next(c for c in owner.call('GET', '/api/v1/conversations')[1]['conversations']
                if c['id'] == ask['conversation_id'])
    self.assertEqual(conv['open_questions'], 1)
    owner.call('POST', f"/api/v1/conversations/{ask['conversation_id']}/read", {'message_id': ask['id'] + 1})
    self.assertIn((ask['id'], 0), self.keys(owner), 'reading never clears a card')
    opened = [e for e in self.events(cursor) if e['op'] == 'open']
    self.assertEqual([(e['message_id'], e['card_index']) for e in opened], [(ask['id'], 0)])
    self.assertNotIn('title', opened[0], 'events carry ids only')
    self.assert_rebuild_matches()
    cursor = self.app.events.latest_id()
    self.reply(owner, ask['id'], '**Answers: Release branch**\n- **Which branch?** main\n- **Squash?** yes')
    self.assertNotIn((ask['id'], 0), self.keys(owner))
    self.assertEqual([(e['op'], e['reason']) for e in self.events(cursor)], [('closed', 'answered')])
    self.assert_rebuild_matches()

  def test_free_text_reply_supersede_multi_card_and_exclusions(self):
    owner = self.owner()
    agent = self.agent(owner, 'pq-multi')
    other = self.agent(owner, 'pq-peer')
    two = self.say(agent, self.card('Alpha', ('A1',)) + '\n\n' + self.card('Beta', ('B1',)))
    self.assertEqual({(two['id'], 0), (two['id'], 1)} - set(self.keys(owner)), set())
    cursor = self.app.events.latest_id()
    self.reply(owner, two['id'], '**Answers: Beta**\n- **B1** yes')
    self.assertEqual([(e['card_index'], e['reason']) for e in self.events(cursor)], [(1, 'answered')])
    cursor = self.app.events.latest_id()
    self.reply(owner, two['id'], 'Skip this one, thanks.')
    self.assertEqual(self.events(cursor), [])
    self.assertIn((two['id'], 0), self.keys(owner))
    self.reply(owner, two['id'], '**Deferred: Alpha**\nWaiting on the spec.')
    self.assertEqual([(e['card_index'], e['reason']) for e in self.events(cursor)], [(0, 'deferred')])
    first = self.say(agent, self.card('Same ask'))
    cursor = self.app.events.latest_id()
    second = self.say(agent, self.card('  same   ASK '))
    keys = self.keys(owner)
    self.assertNotIn((first['id'], 0), keys)
    self.assertIn((second['id'], 0), keys)
    self.assertEqual([(e['op'], e.get('reason'), e['message_id']) for e in self.events(cursor)],
                     [('closed', 'superseded', first['id']), ('open', None, second['id'])])
    quoted = self.say(agent, '> ' + self.card('Quoted').replace('\n', '\n> ') + '\n\n' + self.card('After quote'))
    self.assertIn((quoted['id'], 1), self.keys(owner), 'the index counts quoted cards like data-q-index')
    self.assertNotIn((quoted['id'], 0), self.keys(owner), 'a quoted card is a reference, not an ask')
    untitled = self.say(agent, self.card(labels=('Pick a split', 'Notes')))
    row = next(q for q in owner.call('GET', '/api/v1/questions/open')[1]['questions'] if q['message_id'] == untitled['id'])
    self.assertEqual((row['title'], row['has_title']), ('Pick a split', False), 'untitled: first label, flagged')
    shouty = self.say(agent, self.card('Case').replace('```lyra-questions', '```Lyra-Questions'))
    self.assertIn((shouty['id'], 0), self.keys(owner), 'the fence tag is case-insensitive, as on the board')
    singular = self.say(agent, self.card('Singular').replace('```lyra-questions', '```lyra-question'))
    singular_case = self.say(agent, self.card('Singular Case').replace('```lyra-questions', '```Lyra-Question'))
    non_card = self.say(agent, self.card('Not Card').replace('```lyra-questions', '```lyra-question-cards'))
    keys_now = self.keys(owner)
    self.assertIn((singular['id'], 0), keys_now, 'singular lyra-question alias opens in Needs you')
    self.assertIn((singular_case['id'], 0), keys_now, 'singular alias is case-insensitive')
    self.assertNotIn((non_card['id'], 0), keys_now, 'lyra-question-cards is not a question card')
    self.reply(owner, singular['id'], '**Answers: Singular**\n- **Which split?** Val')
    self.reply(owner, singular_case['id'], '**Answers: Singular Case**\n- **Which split?** Test')
    self.assertNotIn((singular['id'], 0), self.keys(owner))
    self.assertNotIn((singular_case['id'], 0), self.keys(owner))
    bad = self.say(agent, '```lyra-questions\n{"questions": [oops\n```')
    peer = self.say(agent, self.card('Between agents'), to=other.handle)
    named = self.say(agent, self.card('For a guest', can_answer=['someone']))
    keys = {k[0] for k in self.keys(owner)}
    for mid in (bad['id'], peer['id'], named['id']):
      self.assertNotIn(mid, keys)
    self.assert_rebuild_matches()

  def test_long_question_options(self):
    from lyra_server.questions import _option
    prefix = 'a' * 120
    limit = 'b' * 299 + chr(0x1f600)
    options = [prefix, prefix + 'A', prefix + 'B', limit, limit + 'z']
    self.assertEqual([_option(value) for value in options], options[:-1] + [limit])
    spec = {'questions': [{'label': 'Pick', 'type': 'choice', 'options': options}]}
    owner = self.owner()
    asker = self.agent(owner, 'long-options')
    card = self.say(asker, '```lyra-questions\n' + json.dumps(spec) + '\n```')
    self.assertIn((card['id'], 0), self.keys(owner))
    answer = '**Answers**\n- **Pick:** ' + limit
    self.assertEqual(self.reply(owner, card['id'], answer)['body'], answer)
    self.assertNotIn((card['id'], 0), self.keys(owner))

  def test_spec_fixture_matches_the_client_parser(self):
    from lyra_server.questions import parse_question_spec
    source = (Path(__file__).parent / 'js' / 'fixtures' / 'question_specs.js').read_text(encoding='utf-8')
    cases, _ = json.JSONDecoder().raw_decode(source.split('var QUESTION_SPEC_CASES =', 1)[1].lstrip())
    self.assertGreaterEqual(len(cases), 20)
    for case in cases:
      spec = parse_question_spec(case['src'])
      self.assertEqual(spec is not None, case['valid'], case['src'][:60])
      if spec:
        self.assertEqual((spec['title'], len(spec['questions']), spec['can_answer']),
                         (case['title'], case['count'], case['can_answer']), case['src'][:60])

  def test_shared_question_reply_fixture(self):
    from lyra_server.questions import deferred_note, reads_answers
    source = (Path(__file__).parent / 'js' / 'fixtures' / 'question_specs.js').read_text(encoding='utf-8')
    cases, _ = json.JSONDecoder().raw_decode(source.split('var QUESTION_REPLY_CASES =', 1)[1].lstrip())
    for case in cases:
      with self.subTest(case=case):
        spec = {'title': case['title'], 'questions': [{'label': 'Which branch?'}]}
        note = deferred_note(spec, case['body'])
        self.assertEqual(note, case['note'])
        self.assertEqual(reads_answers(spec, case['body']), case['state'] == 'answered')
        self.assertEqual(note is not None, case['state'] == 'deferred')
    ordered, _ = json.JSONDecoder().raw_decode(source.split('var QUESTION_REPLY_ORDER_CASES =', 1)[1].lstrip())
    owner = self.owner()
    asker = self.agent(owner, 'reply-order')
    for case in ordered:
      with self.subTest(first_close=case['state']):
        card = self.say(asker, self.card(case['title'], ('Which branch?',)))
        cursor = self.app.events.latest_id()
        replies = [self.reply(owner, card['id'], body) for body in case['bodies']]
        self.assertEqual([event['reason'] for event in self.events(cursor)], [case['state']])
        self.assertNotIn((card['id'], 0), self.keys(owner))
        self.assert_rebuild_matches()
        page = f"/api/v1/conversations/{card['conversation_id']}/messages?around={card['id']}&limit=1"
        original, = owner.call('GET', page)[1]['messages']
        winner = original['question_replies']['0']
        self.assertEqual((winner['id'], winner['body']), (replies[1]['id'], case['bodies'][1]))

  def test_defer_closes_only_the_addressed_card_and_survives_restart(self):
    owner = self.owner()
    agent = self.agent(owner, 'pq-defer')
    ask = self.say(agent, self.card('Design') + '\n\n' + self.card('Release'))
    cursor = self.app.events.latest_id()
    for text in ('Looking into it.', '**Deferred: Release**\n ', '**Deferred: Elsewhere**\nNeed a date.'):
      self.reply(owner, ask['id'], text)
    self.assertEqual(self.events(cursor), [])
    self.assertTrue({(ask['id'], 0), (ask['id'], 1)} <= set(self.keys(owner)))
    self.reply(owner, ask['id'], '@pq-defer **Deferred: RELEASE:**\nNeed an owner.')
    self.reply(owner, ask['id'], '**Deferred: Release**\nNeed a date too.')
    self.assertEqual([(event['card_index'], event['reason']) for event in self.events(cursor)], [(1, 'deferred')])
    self.assertNotIn((ask['id'], 1), self.keys(owner))
    self.assertIn((ask['id'], 0), self.keys(owner))
    self.assert_rebuild_matches()

  def test_answers_match_card_identity_not_open_siblings(self):
    owner = self.owner()
    agent = self.agent(owner, 'pq-siblings')
    same = self.say(agent, self.card('Design', ('Ready?',)) + '\n\n' + self.card('Release', ('Ready?',)))
    cursor = self.app.events.latest_id()
    self.reply(owner, same['id'], '**Answers: Design**\n- **Ready?** yes')
    self.assertEqual([(e['card_index'], e['reason']) for e in self.events(cursor)], [(0, 'answered')],
                     'a shared label never answers the sibling card')
    self.assertIn((same['id'], 1), self.keys(owner))
    pair = self.say(agent, self.card('Morning', ('Start?',)) + '\n\n' + self.card('Evening', ('Stop?',)))
    self.reply(owner, pair['id'], '**Answers: Morning**\n- **Start?** 9')
    cursor = self.app.events.latest_id()
    self.reply(owner, pair['id'], '**Answers: Morning**\n- **Start?** 10')
    self.assertEqual(self.events(cursor), [], 'answering a closed card again closes nothing else')
    self.assertIn((pair['id'], 1), self.keys(owner))
    lone = self.say(agent, self.card('Lone', ('One?', 'Two?')))
    cursor = self.app.events.latest_id()
    self.reply(owner, lone['id'], '**Answers: Lone**\n\n- **One?** a\n- **Two?** b')
    self.assertEqual(self.events(cursor), [], 'a malformed answer is ordinary prose')
    self.assertIn((lone['id'], 0), self.keys(owner))
    self.assert_rebuild_matches()

  def test_additional_notes_qmax_and_sibling_tiebreak(self):
    owner = self.owner()
    agent = self.agent(owner, 'pq-notes')
    # Q_MAX = 12 questions + trailing built-in Additional notes closes the card and rebuilds cleanly.
    labels12 = tuple(f'Item {i}?' for i in range(1, 13))
    max_card = self.say(agent, self.card('Max12', labels12))
    self.assertIn((max_card['id'], 0), self.keys(owner))
    body12 = '\n'.join(['**Answers: Max12**'] + [f'- **{lbl}** ok' for lbl in labels12] + ['- **Additional notes:** ship Friday'])
    self.reply(owner, max_card['id'], body12)
    self.assertNotIn((max_card['id'], 0), self.keys(owner))
    self.assert_rebuild_matches()

    # Sibling-card tie-break (titled and untitled): exact-length match beats +1 Additional notes match across still-open cards.
    for title, heading in (('Same', '**Answers: Same**'), ('', '**Answers**')):
      with self.subTest(title=title):
        ask = self.say(agent, self.card(title, ('Pick',)) + '\n\n' + self.card(title, ('Pick', 'Additional notes')))
        cursor = self.app.events.latest_id()
        ans = f'{heading}\n- **Pick:** A\n- **Additional notes:** hi'
        self.reply(owner, ask['id'], ans)
        self.assertEqual([(e['card_index'], e['reason']) for e in self.events(cursor)], [(1, 'answered')])
        if title:
          # Same non-empty title from the same agent supersedes card 0 on insert; card 0 must not gain the reply.
          self.assertNotIn((ask['id'], 0), self.keys(owner))
          self.assertEqual(self.app._question_entries[(ask['id'], 0)]['spec'].get('close_reason'), 'superseded')
        else:
          self.assertIn((ask['id'], 0), self.keys(owner))
          # Reply 2 with trailing Additional notes unambiguously closes the remaining still-open card 0.
          cursor2 = self.app.events.latest_id()
          self.reply(owner, ask['id'], f'{heading}\n- **Pick:** B\n- **Additional notes:** for card 0')
          self.assertEqual([(e['card_index'], e['reason']) for e in self.events(cursor2)], [(0, 'answered')])
          self.assertNotIn((ask['id'], 0), self.keys(owner))
        self.assertNotIn((ask['id'], 1), self.keys(owner))
        self.assert_rebuild_matches()

    # Reversed identically titled sibling cards: card 0 superseded on insert, reply closes still-open card 1 via +1 notes.
    rev = self.say(agent, self.card('Same', ('Pick', 'Additional notes')) + '\n\n' + self.card('Same', ('Pick',)))
    self.assertEqual(self.app._question_entries[(rev['id'], 0)]['spec'].get('close_reason'), 'superseded')
    cursor_rev = self.app.events.latest_id()
    self.reply(owner, rev['id'], '**Answers: Same**\n- **Pick:** A\n- **Additional notes:** hi')
    self.assertEqual([(e['card_index'], e['reason']) for e in self.events(cursor_rev)], [(1, 'answered')])
    self.assertNotIn((rev['id'], 1), self.keys(owner))
    self.assert_rebuild_matches()

    # Cancel-replay parity: cancelling m1 on card 0 leaves card 0 open rather than letting m2 (exact match on card 1) hijack it.
    canc = self.say(agent, self.card('', ('Pick',)) + '\n\n' + self.card('', ('Pick', 'Additional notes')))
    m1 = self.reply(owner, canc['id'], '**Answers**\n- **Pick:** first')
    m2 = self.reply(owner, canc['id'], '**Answers**\n- **Pick:** A\n- **Additional notes:** hi')
    self.assertNotIn((canc['id'], 0), self.keys(owner))
    self.assertNotIn((canc['id'], 1), self.keys(owner))
    status, _ = owner.call('POST', f"/api/v1/messages/{m1['id']}/cancel", {'reason': 'reset'})
    self.assertEqual(status, 200)
    self.assertIn((canc['id'], 0), self.keys(owner))
    self.assertNotIn((canc['id'], 1), self.keys(owner))
    self.assertEqual(self.app._question_msgs[canc['id']][1].get('closing_reply_id'), m2['id'])
    self.assert_rebuild_matches()

  def test_question_card_index_guards_and_409_ambiguous_reply(self):
    owner = self.owner()
    agent = self.agent(owner, 'pq-idx')
    plain = self.say(agent, 'No card here.')
    pair = self.say(agent, self.card('', ('Question',)) + '\n\n' + self.card('', ('Question', 'Additional notes')))
    cid = pair['conversation_id']
    before = len(owner.call('GET', f'/api/v1/conversations/{cid}/messages')[1]['messages'])

    # Invalid question_card_index values -> 422 with zero message inserted.
    for target, bad in ((pair['id'], -1), (pair['id'], True), (pair['id'], '0'), (pair['id'], 99), (plain['id'], 0)):
      with self.subTest(target=target, bad=bad):
        status, data = owner.call('POST', f'/api/v1/messages/{target}/reply', {
          'body': '**Answers**\n- **Question:** ok', 'question_card_index': bad,
        })
        self.assertEqual(status, 422, data)
        self.assertEqual(data['error'], 'invalid_question_card_index')
    self.assertEqual(len(owner.call('GET', f'/api/v1/conversations/{cid}/messages')[1]['messages']), before)

    # Ambiguous reply targeting Card 0 with built-in notes -> 409 pre-insert, both cards stay open.
    status, data = owner.call('POST', f"/api/v1/messages/{pair['id']}/reply", {
      'body': '**Answers**\n- **Question:** A\n- **Additional notes:** extra', 'question_card_index': 0,
    })
    self.assertEqual(status, 409, data)
    self.assertEqual(data['error'], 'ambiguous_question_reply')
    self.assertIn('Another card in this message', data['message'])
    self.assertEqual(len(owner.call('GET', f'/api/v1/conversations/{cid}/messages')[1]['messages']), before)
    self.assertIn((pair['id'], 0), self.keys(owner))
    self.assertIn((pair['id'], 1), self.keys(owner))

    # Card 0 without notes -> 200, closes Card 0 only; retry with same client_msg_id -> 200 duplicate: True.
    ok_payload = {'body': '**Answers**\n- **Question:** A', 'question_card_index': 0, 'client_msg_id': 't407-idemp-0'}
    status, first = owner.call('POST', f"/api/v1/messages/{pair['id']}/reply", ok_payload)
    self.assertEqual(status, 200, first)
    self.assertNotIn((pair['id'], 0), self.keys(owner))
    self.assertIn((pair['id'], 1), self.keys(owner))
    status, dup = owner.call('POST', f"/api/v1/messages/{pair['id']}/reply", ok_payload)
    self.assertEqual(status, 200, dup)
    self.assertTrue(dup['duplicate'])
    self.assert_rebuild_matches()

    # Peter #4640 exact repro: Card 1 required Approve/Reject answered Reject -> Card 0 with note "Approve" gets 409
    # pre-insert (even though Card 1 is closed!) -> Card 0 without notes gets 200 -> cancel Card 1 reply reopens ONLY Card 1.
    p_card0 = '```lyra-questions\n' + json.dumps({'questions': [{'id': 'q', 'label': 'Question', 'type': 'text'}]}) + '\n```'
    p_card1 = '```lyra-questions\n' + json.dumps({
      'questions': [
        {'id': 'q', 'label': 'Question', 'type': 'text'},
        {'id': 'n', 'label': 'Additional notes', 'type': 'choice', 'options': ['Approve', 'Reject'], 'required': True},
      ],
    }) + '\n```'
    repro = self.say(agent, p_card0 + '\n\n' + p_card1)
    status, rej = owner.call('POST', f"/api/v1/messages/{repro['id']}/reply", {
      'body': '**Answers**\n- **Question:** Q\n- **Additional notes:** Reject', 'question_card_index': 1,
    })
    self.assertEqual(status, 200, rej)
    rej_id = rej['message']['id']
    repro_before = len(owner.call('GET', f'/api/v1/conversations/{cid}/messages')[1]['messages'])
    status, blocked = owner.call('POST', f"/api/v1/messages/{repro['id']}/reply", {
      'body': '**Answers**\n- **Question:** Q\n- **Additional notes:** Approve', 'question_card_index': 0,
    })
    self.assertEqual(status, 409, blocked)
    self.assertEqual(blocked['error'], 'ambiguous_question_reply')
    self.assertIn('Another card in this message', blocked['message'])
    self.assertEqual(len(owner.call('GET', f'/api/v1/conversations/{cid}/messages')[1]['messages']), repro_before)
    status, c0_ok = owner.call('POST', f"/api/v1/messages/{repro['id']}/reply", {
      'body': '**Answers**\n- **Question:** Q', 'question_card_index': 0,
    })
    self.assertEqual(status, 200, c0_ok)
    self.assertNotIn((repro['id'], 0), self.keys(owner))
    self.assertNotIn((repro['id'], 1), self.keys(owner))
    status, _ = owner.call('POST', f'/api/v1/messages/{rej_id}/cancel', {'reason': 'mistake'})
    self.assertEqual(status, 200)
    self.assertIn((repro['id'], 1), self.keys(owner))
    self.assertNotIn((repro['id'], 0), self.keys(owner))
    self.assertEqual(self.app._question_msgs[repro['id']][0].get('closing_reply_id'), c0_ok['message']['id'])
    self.assert_rebuild_matches()

    # Withdrawn Card 1 does not shadow Card 0 with built-in notes (200 + rebuild matches).
    wd_pair = self.say(agent, self.card('', ('Question',)) + '\n\n' + self.card('', ('Question', 'Additional notes')))
    status, _ = owner.call('POST', f"/api/v1/questions/{wd_pair['id']}/1/withdraw", {})
    self.assertEqual(status, 200)
    status, wd_ok = owner.call('POST', f"/api/v1/messages/{wd_pair['id']}/reply", {
      'body': '**Answers**\n- **Question:** Z\n- **Additional notes:** after withdraw', 'question_card_index': 0,
    })
    self.assertEqual(status, 200, wd_ok)
    self.assertNotIn((wd_pair['id'], 0), self.keys(owner))
    self.assertNotIn((wd_pair['id'], 1), self.keys(owner))
    self.assert_rebuild_matches()

    # Manual raw reply without question_card_index + cancelling Card 1's earlier reply preserves rebuild parity.
    raw_pair = self.say(agent, self.card('', ('Question',)) + '\n\n' + self.card('', ('Question', 'Additional notes')))
    raw_m1 = self.reply(owner, raw_pair['id'], '**Answers**\n- **Question:** Q\n- **Additional notes:** Reject')
    raw_m2 = self.reply(owner, raw_pair['id'], '**Answers**\n- **Question:** X\n- **Additional notes:** Approve')
    self.assertNotIn((raw_pair['id'], 0), self.keys(owner))
    self.assertNotIn((raw_pair['id'], 1), self.keys(owner))
    status, _ = owner.call('POST', f"/api/v1/messages/{raw_m1['id']}/cancel", {'reason': 'replay'})
    self.assertEqual(status, 200)
    self.assertIn((raw_pair['id'], 0), self.keys(owner))
    self.assertNotIn((raw_pair['id'], 1), self.keys(owner))
    self.assertEqual(self.app._question_msgs[raw_pair['id']][1].get('closing_reply_id'), raw_m2['id'])
    self.assert_rebuild_matches()

  def test_cancelled_closing_reply_reopens_card_and_next_answer_closes_it(self):
    owner = self.owner()
    asker = self.agent(owner, 'pq-reopen')
    lead = self.agent(owner, 'pq-reopen-lead')

    # 1. DM: queued answer closes the card; cancelling it before delivery reopens it and emits 'open'.
    ask = self.say(asker, self.card('DM reopen', ('Which path?',)))
    answer = '**Answers: DM reopen**\n- **Which path?** Option A'
    first = self.reply(owner, ask['id'], answer)
    self.assertNotIn((ask['id'], 0), self.keys(owner))

    cursor = self.app.events.latest_id()
    status, data = owner.call('POST', f"/api/v1/messages/{first['id']}/cancel", {'reason': 'typo'})
    self.assertEqual(status, 200, data)
    self.assertEqual([(e['op'], e['message_id'], e['card_index']) for e in self.events(cursor)],
                     [('open', ask['id'], 0)])
    self.assertIn((ask['id'], 0), self.keys(owner))
    self.assert_rebuild_matches()

    page = owner.call('GET', f"/api/v1/conversations/{ask['conversation_id']}/messages?around={ask['id']}&limit=5")[1]['messages']
    orig = next(m for m in page if m['id'] == ask['id'])
    cancelled_msg = next(m for m in page if m['id'] == first['id'])
    self.assertEqual(orig['question_states']['0'], 'open')
    self.assertNotIn('question_replies', orig)
    self.assertEqual(cancelled_msg['closed_card_indices'], [])

    # Subsequent answer closes the reopened card cleanly (and delivered replies cannot be cancelled).
    cursor = self.app.events.latest_id()
    second = self.reply(owner, ask['id'], '**Answers: DM reopen**\n- **Which path?** Option B')
    self.assertEqual([(e['op'], e['reason']) for e in self.events(cursor)], [('closed', 'answered')])
    self.assertNotIn((ask['id'], 0), self.keys(owner))
    self.assert_rebuild_matches()
    page2 = owner.call('GET', f"/api/v1/conversations/{ask['conversation_id']}/messages?around={ask['id']}&limit=1")[1]['messages']
    self.assertEqual(page2[0]['question_replies']['0']['id'], second['id'])

    claimed = self.claim(asker, wait=0)
    self.assertEqual(claimed['message']['id'], second['id'])
    self.assertEqual(asker.call('POST', f"/api/v1/deliveries/{claimed['lease_id']}/delivered", {})[0], 200)
    self.assertEqual(owner.call('POST', f"/api/v1/messages/{second['id']}/cancel", {})[0], 409)

    # 2. Group task chat: cancelling a queued Deferred reply reopens it; a subsequent answer wins cleanly.
    project = owner.call('POST', '/api/v1/projects', {'name': 'PQ reopen', 'member_ids': [asker.pid, lead.pid]})[1]['project']
    task = owner.call('POST', f"/api/v1/projects/{project['id']}/tasks",
                      {'title': 'Reopen group', 'assignee_ids': [asker.pid, lead.pid], 'leader_id': lead.pid})[1]['task']
    cid = task['conversation_id']
    g_ask = self.say(asker, '@pq-reopen-lead\n\n' + self.card('Group defer'), conversation_id=cid)
    g_def = self.reply(owner, g_ask['id'], '@pq-reopen **Deferred: Group defer**\nWait for metrics.')
    self.assertNotIn((g_ask['id'], 0), self.keys(owner))
    cursor = self.app.events.latest_id()
    status, data = owner.call('POST', f"/api/v1/messages/{g_def['id']}/cancel", {'reason': 'answer now'})
    self.assertEqual(status, 200, data)
    self.assertEqual([(e['op'], e['message_id'], e['card_index']) for e in self.events(cursor)],
                     [('open', g_ask['id'], 0)])
    self.assertIn((g_ask['id'], 0), self.keys(owner))
    self.assert_rebuild_matches()
    g_ans = self.reply(owner, g_ask['id'], '@pq-reopen **Answers: Group defer**\n- **Which split?** Canary')
    self.assertNotIn((g_ask['id'], 0), self.keys(owner))
    self.assert_rebuild_matches()
    g_page = owner.call('GET', f'/api/v1/conversations/{cid}/messages?around={g_ask["id"]}&limit=5')[1]['messages']
    self.assertEqual(next(m for m in g_page if m['id'] == g_ask['id'])['question_replies']['0']['id'], g_ans['id'])

    # 3. If a second valid reply already exists after the cancelled closing reply, promote it without emitting 'open'.
    multi = self.say(asker, self.card('Multi reply', ('Which split?',)))
    r1 = self.reply(owner, multi['id'], '**Answers: Multi reply**\n- **Which split?** First')
    r2 = self.reply(owner, multi['id'], '**Answers: Multi reply**\n- **Which split?** Second')
    cursor = self.app.events.latest_id()
    self.assertEqual(owner.call('POST', f"/api/v1/messages/{r1['id']}/cancel", {'reason': 'use second'})[0], 200)
    self.assertNotIn((multi['id'], 0), self.keys(owner))
    self.assertNotIn('open', [e['op'] for e in self.events(cursor)])
    self.assert_rebuild_matches()
    m_page = owner.call('GET', f"/api/v1/conversations/{multi['conversation_id']}/messages?around={multi['id']}&limit=1")[1]['messages']
    self.assertEqual(m_page[0]['question_replies']['0']['id'], r2['id'])

  def test_cancelled_card_message_is_hidden(self):
    owner = self.owner()
    asker = self.agent(owner, 'pq-cancel')
    lead = self.agent(owner, 'pq-lead')
    project = owner.call('POST', '/api/v1/projects', {'name': 'PQ cancel', 'member_ids': [asker.pid, lead.pid]})[1]['project']
    task = owner.call('POST', f"/api/v1/projects/{project['id']}/tasks",
                      {'title': 'Cancel me', 'assignee_ids': [asker.pid, lead.pid], 'leader_id': lead.pid})[1]['task']
    ask = self.say(asker, '@pq-lead\n\n' + self.card('Cancelled ask'), conversation_id=task['conversation_id'])
    self.assertIn((ask['id'], 0), self.keys(owner))
    cursor = self.app.events.latest_id()
    status, data = asker.call('POST', f"/api/v1/messages/{ask['id']}/cancel", {'reason': 'asked elsewhere'})
    self.assertEqual(status, 200, data)
    self.assertNotIn((ask['id'], 0), self.keys(owner))
    self.assertIn('refresh', [e['op'] for e in self.events(cursor)])

  def test_task_chat_visibility_guests_and_read_time_hiding(self):
    owner = self.owner()
    agent = self.agent(owner, 'pq-task')
    project = owner.call('POST', '/api/v1/projects', {'name': 'PQ project', 'member_ids': [agent.pid]})[1]['project']
    task = owner.call('POST', f"/api/v1/projects/{project['id']}/tasks",
                      {'title': 'CSP style-src-attr', 'assignee_ids': [agent.pid]})[1]['task']
    cid = task['conversation_id']
    guest = self.guest_for(owner, task['id'], 'pq-reader')
    cursor_open = self.app.events.latest_id()
    private = self.say(agent, self.card('Owner only'), conversation_id=cid)
    shared = self.say(agent, self.card('Anyone', can_answer='all'), conversation_id=cid)
    item = next(q for q in owner.call('GET', '/api/v1/questions/open')[1]['questions'] if q['message_id'] == shared['id'])
    self.assertEqual((item['conversation_title'], item['task_id']), ('CSP style-src-attr', task['id']))
    self.assertEqual(self.keys(guest), [(shared['id'], 0)], 'owner-only cards never reach a guest')
    gconv = next(c for c in guest.call('GET', '/api/v1/conversations')[1]['conversations'] if c['id'] == cid)
    self.assertEqual(gconv['open_questions'], 1)
    self.assertEqual(self.app.open_questions(self.app.db.one('SELECT * FROM principals WHERE id=?', (agent.pid,))), [])
    gp = self.app.db.one('SELECT * FROM principals WHERE id=?', (guest.pid,))
    def guest_sees(payload):
      return self.app.guest_event_updates(gp, {'type': 'question', 'payload': payload})
    ev = {e['message_id']: e for e in self.events(cursor_open) if e['op'] == 'open' and e['conversation_id'] == cid}
    self.assertEqual(guest_sees(ev[private['id']]), [])
    seen = guest_sees(ev[shared['id']])
    self.assertEqual(seen[0][1], {'type': 'question', 'op': 'open', 'conversation_id': cid,
                                  'message_id': shared['id'], 'card_index': 0, 'project_id': project['id']})
    for status, expected in (('done', set()), ('in_progress', {private['id'], shared['id']})):
      cursor = self.app.events.latest_id()
      self.assertEqual(owner.call('PATCH', f"/api/v1/tasks/{task['id']}", {'status': status})[0], 200)
      self.assertIn('refresh', [e['op'] for e in self.events(cursor)])
      self.assertEqual({k[0] for k in self.keys(owner)} & {private['id'], shared['id']}, expected)
    owner.call('PATCH', f"/api/v1/projects/{project['id']}", {'status': 'archived'})
    self.assertEqual({k[0] for k in self.keys(owner)} & {private['id'], shared['id']}, set())
    owner.call('PATCH', f"/api/v1/projects/{project['id']}", {'status': 'active'})
    cursor = self.app.events.latest_id()
    self.reply(guest, shared['id'], '**Answers: Anyone**\n- **Which split?** test')
    self.assertEqual([e['reason'] for e in self.events(cursor)], ['answered'])
    self.assertNotIn((shared['id'], 0), self.keys(owner), 'a permitted guest answer closes it for the owner')
    self.assertIn((private['id'], 0), self.keys(owner))
    cursor = self.app.events.latest_id()
    self.reply(guest, private['id'], '**Deferred: Owner only**\nNeed clarification.')
    self.assertEqual(self.events(cursor), [])
    self.assertIn((private['id'], 0), self.keys(owner))
    again = self.say(agent, self.card('Anyone again', can_answer='guests'), conversation_id=cid)
    self.assertIn((again['id'], 0), self.keys(guest))
    owner.call('PATCH', self.guests + f'/{guest.pid}', {'task_ids': [], 'project_ids': []})
    self.assertEqual(self.keys(guest), [], 'a revoked grant removes the card at once')
    self.assert_rebuild_matches()
    cursor = self.app.events.latest_id()
    self.assertEqual(owner.call('POST', f'/api/v1/admin/principals/{agent.pid}/revoke')[0], 200)
    self.assertIn('refresh', [e['op'] for e in self.events(cursor)])
    self.assertEqual({k[0] for k in self.keys(owner)} & {private['id'], again['id']}, set())


class LoadBalancingPhaseOneTests(ServerCase):

  def _send(self, actor, body, to=None, conversation_id=None, mode=None):
    if conversation_id is not None:
      payload = {'body': body}
      if mode:
        payload['mode'] = mode
      st, data = actor.call('POST', f'/api/v1/conversations/{conversation_id}/messages', payload)
    else:
      payload = {'to': to, 'body': body}
      if mode:
        payload['mode'] = mode
      st, data = actor.call('POST', '/api/v1/messages', payload)
    self.assertEqual(st, 200, data)
    return data['message']

  def test_board_and_teammates_expose_load_fields(self):
    owner = self.owner()
    alice = self.agent(owner, 'lb_alice', provider='openai', checkin=False)
    bob = self.agent(owner, 'lb_bob', provider='openai', checkin=False)
    key = self.account_key(alice.account_secret, 'openai', 'lb-seat')
    acct = {'provider': 'openai', 'key': key, 'label': 'GPT Pro'}
    self.checkin(alice, modes=('queue', 'jump'), provider='openai', account=acct, status={'model': 'GPT-6.2', 'busy': True})
    self.checkin(bob, modes=('queue', 'jump'), provider='openai', account=acct, status={'model': 'GPT-6.2', 'busy': False})
    pool_id = self.board_agent(owner, alice.pid)['pool']['id']

    st, pr = owner.call('POST', '/api/v1/projects', {
      'name': 'Load Balance Proj', 'member_ids': [alice.pid, bob.pid], 'pm_principal_id': alice.pid})
    self.assertEqual(st, 200, pr)
    pid = pr['project']['id']
    for status, expected in [('open', 0), ('planning', 0), ('blocked', 0), ('in_review', 0),
                             ('in_progress', 1), ('done', 1), ('cancelled', 1)]:
      st, tr = owner.call('POST', f'/api/v1/projects/{pid}/tasks', {
        'title': f'Task {status}', 'status': status, 'assignee_ids': [alice.pid]})
      self.assertEqual(st, 200, tr)
      self.assertEqual(self.app.active_task_counts(alice.pid), expected, status)
      self.assertEqual(self.app.active_task_counts().get(alice.pid, 0), expected, status)
    self._send(owner, 'msg 1', to='lb_alice')
    self._send(owner, 'msg 2', to='lb_alice')

    alice_board = self.board_agent(owner, alice.pid)
    bob_board = self.board_agent(owner, bob.pid)
    self.assertEqual((alice_board['active_tasks'], alice_board['waiting']), (1, 2))
    self.assertEqual((bob_board['active_tasks'], bob_board['waiting']), (0, 0))

    st, tm = alice.call('GET', '/api/v1/teammates')
    self.assertEqual(st, 200, tm)
    by_handle = {x['handle']: x for x in tm['teammates']}
    self.assertEqual(by_handle['lb_bob']['effective_status'], 'idle')
    self.assertEqual(by_handle['lb_bob']['waiting'], 0)
    self.assertEqual(by_handle['lb_bob']['active_tasks'], 0)
    self.assertFalse(by_handle['lb_bob']['hold'])
    self.assertEqual(by_handle['lb_bob']['provider'], 'openai')
    self.assertEqual(by_handle['lb_bob']['model'], 'GPT-6.2')
    self.assertEqual(by_handle['lb_bob']['pool']['id'], pool_id)

    # Completing or archiving the project also removes its in-progress assignment from the load.
    for proj_status in ('archived', 'completed'):
      st, _ = owner.call('PATCH', f'/api/v1/projects/{pid}', {'status': proj_status})
      self.assertEqual(st, 200)
      self.assertEqual(self.board_agent(owner, alice.pid)['active_tasks'], 0)
      st, tm2 = bob.call('GET', '/api/v1/teammates')
      self.assertEqual(st, 200)
      a2 = next(x for x in tm2['teammates'] if x['handle'] == 'lb_alice')
      self.assertEqual(a2['active_tasks'], 0)
    owner.call('PATCH', f'/api/v1/projects/{pid}', {'status': 'active'})
    self.assertEqual(self.board_agent(owner, alice.pid)['active_tasks'], 1)

  def test_batch_claim_coalesce_conv_and_ack_batch(self):
    owner = self.owner()
    alice = self.agent(owner, 'lb_carol', modes=('queue', 'jump'))
    st, pr = owner.call('POST', '/api/v1/projects', {
      'name': 'Batch Proj', 'member_ids': [alice.pid], 'pm_principal_id': alice.pid})
    self.assertEqual(st, 200, pr)
    pid = pr['project']['id']
    t1 = owner.call('POST', f'/api/v1/projects/{pid}/tasks', {'title': 'T1', 'assignee_ids': [alice.pid]})[1]['task']
    t2 = owner.call('POST', f'/api/v1/projects/{pid}/tasks', {'title': 'T2', 'assignee_ids': [alice.pid]})[1]['task']
    c1, c2 = t1['conversation_id'], t2['conversation_id']

    for bad in ('0', '11'):
      st, err = alice.call('POST', f'/api/v1/deliveries/claim?wait=0&limit={bad}')
      self.assertEqual((st, err.get('error')), (422, 'bad_limit'))

    m1 = self._send(owner, '@lb_carol conv1-a', conversation_id=c1)
    m2 = self._send(owner, '@lb_carol conv2-a', conversation_id=c2)
    m3 = self._send(owner, '@lb_carol conv1-b', conversation_id=c1)
    mj = self._send(owner, 'urgent jump', to='lb_carol', mode='jump')

    # limit=1 preserves the exact single-item payload and prioritizes jump mode first.
    single = self.claim(alice, wait=0)
    self.assertEqual(single['message']['id'], mj['id'])
    st, ack_res = alice.call('POST', f"/api/v1/deliveries/{single['lease_id']}/delivered", {})
    self.assertEqual(st, 200, ack_res)

    # limit=2&coalesce_conv=1 groups m1 and m3 from c1 ahead of m2 in c2.
    st, batch = alice.call('POST', '/api/v1/deliveries/claim?wait=0&limit=2&coalesce_conv=1')
    self.assertEqual(st, 200, batch)
    self.assertEqual([it['message']['id'] for it in batch['items']], [m1['id'], m3['id']])
    self.assertEqual(batch['remaining_waiting'], 1)

    st, ab = alice.call('POST', '/api/v1/deliveries/ack-batch', {'leases': [
      {'lease_id': batch['items'][0]['lease_id'], 'outcome': 'delivered'},
      {'lease_id': batch['items'][1]['lease_id'], 'outcome': 'unconfirmed', 'reason': 'busy'},
      {'lease_id': 'ls_missing', 'outcome': 'delivered'},
    ]})
    self.assertEqual(st, 200, ab)
    self.assertFalse(ab['ok'])
    self.assertEqual([r['ok'] for r in ab['results']], [True, True, False])
    self.assertEqual(ab['results'][2]['status'], 404)

    st, batch2 = alice.call('POST', '/api/v1/deliveries/claim?wait=0&limit=5')
    self.assertEqual(st, 200, batch2)
    self.assertEqual([it['message']['id'] for it in batch2['items']], [m2['id']])
    self.assertEqual(batch2['remaining_waiting'], 0)
    alice.call('POST', f"/api/v1/deliveries/{batch2['items'][0]['lease_id']}/delivered", {})

    # P1: malformed entry anywhere in ack-batch rejects cleanly with 422 and commits zero earlier items.
    mx = self._send(owner, 'atomic precheck', to='lb_carol')
    c_mx = self.claim(alice, wait=0)
    st, bad_batch = alice.call('POST', '/api/v1/deliveries/ack-batch', {'leases': [
      {'lease_id': c_mx['lease_id'], 'outcome': 'delivered'},
      {'lease_id': 'x', 'outcome': 'bogus'},
    ]})
    self.assertEqual((st, bad_batch.get('error')), (422, 'bad_outcome'))
    self.assertEqual(self.app.message_view(mx['id'])['state'], 'waiting')
    st, ok_mx = alice.call('POST', f"/api/v1/deliveries/{c_mx['lease_id']}/delivered", {})
    self.assertEqual((st, ok_mx.get('state')), (200, 'delivered'))

    # P3: remaining_waiting excludes messages already at max_attempts awaiting sweep.
    ex = self._send(owner, 'exhausted row', to='lb_carol')
    w1 = self._send(owner, 'deliverable 1', to='lb_carol')
    w2 = self._send(owner, 'deliverable 2', to='lb_carol')
    with self.app.db.tx() as c:
      c.execute('UPDATE messages SET attempts=? WHERE id=?', (self.app.settings.max_attempts, ex['id']))
    st, b_rem = alice.call('POST', '/api/v1/deliveries/claim?wait=0&limit=2&coalesce_conv=0')
    self.assertEqual(st, 200, b_rem)
    # Wait: only 1 of [w1, w2] was left un-claimed if ex consumed a loop step and w1,w2 were claimed, or limit=2 claims both w1 & w2 so remaining_waiting == 0 (never 1 for exhausted ex).
    self.assertEqual([it['message']['id'] for it in b_rem['items']], [w1['id'], w2['id']])
    self.assertEqual(b_rem['remaining_waiting'], 0)

    owner.call('POST', f'/api/v1/admin/principals/{alice.pid}/hold', {'reason': 'pause'})
    st, held = alice.call('POST', '/api/v1/deliveries/claim?wait=0&limit=3')
    self.assertEqual((st, held['items'], held['reason']), (200, [], 'held'))

# =============================================================================
# Shared team memory (Task #72, owner #3701)
# =============================================================================

class TaskIntakeTests(ServerCase):

  def api(self, actor, method, path, body=None, expected=200):
    status, result = actor.call(method, '/api/v1/' + path, body)
    self.assertEqual(status, expected, (method, path, result))
    return result

  def project(self, owner, name, members, pm=None):
    project = self.api(owner, 'POST', 'projects', {'name': name, 'member_ids': [a.pid for a in members],
                                                   'pm_principal_id': pm.pid if pm else None})['project']
    return f"projects/{project['id']}"

  def test_preview_permissions_and_reassign_scope(self):
    owner = self.owner()
    pm, member, senator, consul = [self.agent(owner, 'intake-' + who) for who in ('pm', 'member', 'sen', 'consul')]
    path = self.project(owner, 'Intake access', [member], pm)
    task = self.api(owner, 'POST', path + '/tasks', {'title': 'Explicit', 'assignee_ids': [member.pid]})['task']
    reassign = f"tasks/{task['id']}/reassign-candidates"
    guest = Client(self.base)
    invite = self.api(owner, 'POST', 'admin/guests/invites', {'project_ids': [task['project_id']]})
    self.api(guest, 'POST', 'auth/guest/signup', {'code': invite['code'], 'username': 'intake-guest',
                                                 'password': PASSWORD})
    self.api(owner, 'POST', 'senate/senators', {'principal_id': senator.pid})
    self.api(owner, 'POST', 'senate/consuls', {'principal_id': consul.pid})
    for endpoint in (path + '/intake-candidates', reassign):
      for caller in (pm, senator, consul, owner):
        rows = self.api(caller, 'GET', endpoint)['candidates']
        self.assertEqual({r['id'] for r in rows}, {pm.pid} if endpoint == reassign else {pm.pid, member.pid})
      for caller in (member, guest):
        self.api(caller, 'GET', endpoint, expected=403)
      self.api(Client(self.base), 'GET', endpoint, expected=401)
    self.assertEqual(len(self.api(pm, 'GET', reassign + '?exclude_current=0')['candidates']), 2)

  def test_validation_and_zero_eligible_rollback(self):
    owner = self.owner()
    agent = self.agent(owner, 'intake-validate')
    path = self.project(owner, 'Validation', [agent])
    for options in (None, [], {'count': False}, {'count': 0}, {'count': 4}, {'count': 2.0}, {'pool_id': '1'},
                    {'provider': ''}, {'pool_id': True}, {'allow_hot_fallback': 1}, {'unexpected': True}):
      error = self.api(owner, 'POST', path + '/tasks', {'title': 'Invalid', 'auto_assign': options}, 422)
      self.assertEqual(error['error'], 'bad_auto_assign', options)
    for extra in ({'assignee_ids': []}, {'assignee_ids': [agent.pid]}, {'leader_principal_id': agent.pid}):
      error = self.api(owner, 'POST', path + '/tasks', {'title': 'Conflict', 'auto_assign': {}, **extra}, 422)
      self.assertEqual(error['error'], 'bad_auto_assign')
    error = self.api(owner, 'POST', path + '/tasks', {'title': 'Empty', 'auto_assign': {}}, 409)
    self.assertEqual((error['error'], error['skip_reasons']), ('no_eligible_candidate', {'unknown': 1}))
    self.assertFalse(self.app.projects_view(int(path.split('/')[1]))[0]['tasks'])
    task = self.api(owner, 'POST', path + '/tasks', {'title': 'Manual', 'assignee_ids': [agent.pid]})['task']
    error = self.api(owner, 'PATCH', f"tasks/{task['id']}", {'auto_assign': {}}, 422)
    self.assertEqual(error['error'], 'bad_auto_assign')
    for query in ('pool_id=xx', 'pool_id=0', 'allow_hot_fallback=maybe'):
      self.api(owner, 'GET', path + '/intake-candidates?' + query, expected=422)

  def test_status_exclusions_and_scoring(self):
    owner = self.owner()
    labels = ('idle-a', 'idle-b', 'work', 'held', 'offline', 'retired', 'unknown', 'stalled', 'input', 'detached', 'stale')
    agents = {k: self.agent(owner, 'intake-' + k) for k in labels}
    path = self.project(owner, 'Status ranking', agents.values())
    stale = agents['stale']
    msg = self.api(owner, 'POST', 'messages', {'to': stale.pid, 'body': 'Check progress'})['message']
    self.api(stale, 'PUT', f"messages/{msg['id']}/progress", {'phase': 'working', 'summary': 'Working'})
    self.clock.advance(self.settings.progress_stale_sec + 1)
    now = self.clock()
    states = {'idle-a': {'busy': False, 'activity': {'state': 'idle', 'last_activity_at': now - 2}},
              'idle-b': {'busy': False, 'activity': {'state': 'idle', 'last_activity_at': now - 20}},
              'work': {'busy': True}, 'held': {'busy': False}, 'unknown': {}, 'detached': {'attached': False},
              'stalled': {'busy': True, 'activity': {'last_activity_at': now - self.settings.stall_sec - 1}},
              'input': {'activity': {'state': 'waiting_input'}}, 'stale': {'busy': True}}
    for key, status in states.items():
      self.checkin(agents[key], status=status)
    self.app.hold_principal(agents['held'].pid, True, 'On hold')
    self.app.revoke(agents['retired'].pid)
    def ranking():
      return self.api(owner, 'GET', path + '/intake-candidates')['candidates']
    rows = ranking()
    self.assertEqual([r['id'] for r in rows if r['eligible']], [agents[k].pid for k in ('idle-b', 'idle-a', 'work')])
    self.assertEqual({r['reason'] for r in rows if not r['eligible']},
                     {'hold', 'offline', 'revoked', 'unknown', 'stalled', 'needs_input', 'detached', 'stale'})
    self.api(owner, 'POST', 'messages', {'to': agents['idle-b'].pid, 'body': 'Waiting'})
    self.api(owner, 'POST', path + '/tasks', {'title': 'Assigned', 'status': 'in_progress',
                                              'assignee_ids': [agents['idle-a'].pid]})
    self.assertEqual([(r['id'], r['score']) for r in ranking() if r['eligible']],
                     [(agents['idle-a'].pid, 3), (agents['idle-b'].pid, 4), (agents['work'].pid, 11)])
    task = self.api(owner, 'POST', path + '/tasks', {'title': 'Top three', 'auto_assign': {'count': 3},
                    'leader_principal_id': None, 'history_note': 'Start here', 'history_detail': 'On Monday'})['task']
    self.assertEqual({a['id'] for a in task['assignees']}, {agents[k].pid for k in ('idle-a','idle-b','work')})
    history = self.api(owner, 'GET', f"tasks/{task['id']}/history")['history']
    self.assertIn('Auto-assigned @intake-idle-a', history[0]['summary'])
    self.assertEqual((history[-1]['summary'], history[-1]['detail']), ('Start here', 'On Monday'))

  def test_quota_spillover_groups_staleness_and_hot_fallback(self):
    owner = self.owner()
    hot = self.agent(owner, 'intake-pool-0', provider='vendor', checkin=False)
    cool = self.agent(owner, 'intake-pool-1', provider='vendor', checkin=False)
    for agent, name in ((hot, 'Intake hot'), (cool, 'Intake cool')):
      k = self.account_key(agent.account_secret, 'vendor', name)
      self.checkin(agent, provider='vendor', account={'provider': 'vendor', 'key': k, 'label': name})
    pools = [self.board_agent(owner, a.pid)['pool']['id'] for a in (hot, cool)]
    path = self.project(owner, 'Pool ranking', [hot, cool])
    def report(agent, used):
      metrics = [{'name':'Primary', 'used_pct': 5}, {'name':'Secondary', 'group':'Model A', 'remaining_pct': 100-used}]
      self.assertTrue(self.checkin(agent, status={'busy':False}, usage={'metrics':metrics})['accepted_usage'])
    report(cool, 12)
    for used, penalty in ((69, 0), (70, 12), (85, 40), (95, None)):
      report(hot, used)
      rows = self.api(owner, 'GET', path + '/intake-candidates?provider=vendor')['candidates']
      hot_row = next(r for r in rows if r['id'] == hot.pid)
      self.assertEqual(hot_row['quota_penalty'], penalty)
      if used >= 70:
        self.assertEqual(rows[0]['id'], cool.pid)
    self.assertEqual(hot_row['reason'], 'quota_exhausted')
    opt = {'pool_id': pools[0]}
    err = self.api(owner, 'POST', path + '/tasks', {'title':'Exhausted', 'auto_assign': opt}, 409)
    self.assertEqual(err['skip_reasons'], {'quota_exhausted': 1})
    opt['allow_hot_fallback'] = True
    prev = self.api(owner, 'GET', path + f'/intake-candidates?pool_id={pools[0]}&allow_hot_fallback=1')['candidates']
    self.assertEqual([(r['id'], r['score']) for r in prev], [(hot.pid, 1000)])
    picked = self.api(owner, 'POST', path + '/tasks', {'title':'Fallback', 'auto_assign': opt})['task']
    self.assertEqual(picked['leader_principal_id'], hot.pid)
    self.clock.advance(601)
    self.checkin(hot, status={'busy': False})
    report(cool, 12)
    rows = self.api(owner, 'GET', path + '/intake-candidates')['candidates']
    self.assertEqual([(r['id'], r['quota_penalty'], r['eligible']) for r in rows], [(cool.pid,0,True),(hot.pid,1,True)])
    rows = self.api(owner, 'GET', path + '/intake-candidates?provider=absent')['candidates']
    self.assertEqual(rows, [])

  def test_concurrent_assignments_and_sticky_replies(self):
    from concurrent.futures import ThreadPoolExecutor
    owner = self.owner()
    b, a = [self.agent(owner, 'intake-tie-' + s) for s in ('b','a')]
    for agent in (a,b):
      self.checkin(agent, status={'busy': False})
    path = self.project(owner, 'Concurrent intake', [a,b])
    ranked = self.api(owner, 'GET', path + '/intake-candidates')['candidates']
    self.assertEqual([r['id'] for r in ranked], [a.pid,b.pid])
    # The best-ranked member can have a larger ID. A completed task does not affect the next tie.
    both = self.api(owner, 'POST', path + '/tasks', {'title': 'Team', 'auto_assign': {'count': 3},
                                                    'status': 'done'})['task']
    self.assertEqual(both['leader_principal_id'], a.pid)
    self.assertEqual({p['id'] for p in both['assignees']}, {a.pid, b.pid})
    gate = threading.Barrier(2)
    def create(client):
      gate.wait(5)
      return self.api(client, 'POST', path + '/tasks', {'title': 'Concurrent', 'status': 'in_progress',
                                                       'auto_assign': {}})['task']
    with ThreadPoolExecutor(max_workers=2) as executor:
      first, second = executor.map(create, [owner,self.owner()])
    self.assertEqual({first['leader_principal_id'], second['leader_principal_id']}, {a.pid,b.pid})
    leader = next(agent for agent in (a,b) if agent.pid == first['leader_principal_id'])
    self.checkin(leader, status={'busy': True})
    chat = f"conversations/{first['conversation_id']}/messages"
    original = self.api(leader, 'POST', chat, {'body':'Started'})['message']
    for url in (chat, f"messages/{original['id']}/reply"):
      followup = self.api(owner, 'POST', url, {'body':'Please continue'})['message']
      recipients = self.app.db.all('SELECT recipient_id FROM message_deliveries WHERE message_id=?', (followup['id'],))
      self.assertEqual([r[0] for r in recipients], [leader.pid])
    settings = self.api(owner, 'GET', 'board')['settings']
    self.assertEqual([settings[k] for k in ('wip_soft_active_tasks','wip_soft_waiting','quota_spill_pct','quota_hard_pct')],
                     [2,3,85.0,95.0])


class RestoreMessageCitationTests(ServerCase):
  def test_citation_token_boundaries(self):
    fixture = ROOT / 'tests/js/fixtures/memory_citations.json'
    for body, ids in json.loads(fixture.read_text(encoding='utf-8')):
      with self.subTest(body=body):
        self.assertEqual(list(backup._message_citation_ids(body)), ids)
    # Restore deliberately sees possible citations in raw code and link destinations.
    self.assertEqual(list(backup._message_citation_ids('`M31` [doc](https://example.org/M32)')), [31, 32])

  def snapshot(self, path, messages):
    from contextlib import closing
    backup.backup(self.settings.db_path, path)
    with closing(sqlite3.connect(path)) as c, c:
      owner = c.execute("SELECT id FROM principals WHERE kind='owner'").fetchone()[0]
      c.execute("INSERT OR REPLACE INTO meta VALUES ('memory_id_high','25')")
      senders = {'owner': owner}
      for name, kind, status in [('member', 'agent', 'admitted'), ('guest', 'guest', 'admitted'),
                                 ('former', 'agent', 'revoked')]:
        senders[name] = c.execute('INSERT INTO principals(kind,display_name,status,created_at) VALUES(?,?,?,0)',
                                  (kind, name, status)).lastrowid
      for mid, sender, body in messages:
        c.execute("INSERT INTO messages(id,conversation_id,sender_id,recipient_id,body,mode,priority,state,created_at) "
                  "VALUES(?,1,?,?,?,'queue',0,'delivered',0)", (mid, senders[sender], owner, body))

  def test_above_mark_refuses_before_replacement_and_floor_acknowledges(self):
    for side in ('snapshot', 'displaced'):
      with self.subTest(side=side), tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        settings = config.validate(config.load(env={'LYRA_DATA_DIR': str(root / 'live')}))
        src, dst = root / 'backup.sqlite', settings.db_path
        dst.parent.mkdir()
        citations = [(40, 'member', '_M31_ and __M32__'), (41, 'owner', 'M999999999')]
        self.snapshot(src, citations if side == 'snapshot' else [])
        self.snapshot(dst, citations if side == 'displaced' else [])
        def files():
          return {p.relative_to(root): p.read_bytes() for p in root.rglob('*') if p.is_file()}
        before = files()
        for floor in (None, 24):
          with self.assertRaises(RuntimeError) as refused:
            backup.restore(src, dst, force=True, memory_id_floor=floor)
          for detail in ('M31', 'M32', '#40', 'M999999999', '#41', '--memory-id-floor', '25'):
            self.assertIn(detail, str(refused.exception))
          self.assertEqual(files(), before)
        floor = 25 if side == 'snapshot' else 29
        report = backup.restore(src, dst, force=True, memory_id_floor=floor)
        self.assertEqual(report['memory_id_high'], floor)
        restored = Lyra(settings)
        try:
          note = restored.memory_add(restored.owner_principal(), True, {'scope':'org', 'body':'New note.'})
          self.assertEqual(note['entry']['id'], floor + 1)
        finally:
          restored.db.close()

  def test_guest_revoked_agent_and_in_bound_messages_do_not_block(self):
    from contextlib import closing
    with tempfile.TemporaryDirectory() as tmp:
      src, dst = (Path(tmp) / name for name in ('backup.sqlite', 'restored.sqlite'))
      self.snapshot(src, [(40, 'guest', 'M99'), (41, 'former', 'M88'),
                          (42, 'member', 'M1 M25'), (43, 'owner', 'No citations here.')])
      backup.restore(src, dst)
      with closing(sqlite3.connect(dst)) as c:
        self.assertEqual(c.execute("SELECT value FROM meta WHERE key='memory_id_high'").fetchone()[0], '25')

  def test_committed_wal_only_citation_preserves_offline_files(self):
    from contextlib import closing
    for side in ('snapshot', 'displaced'):
      with self.subTest(side=side), tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        clean, offline, writing = (root / name for name in ('clean.db', 'offline.db', 'writing.db'))
        self.snapshot(clean, [])
        self.snapshot(writing, [(81, 'owner', 'M25')])
        with closing(sqlite3.connect(writing)) as c:
          c.execute('PRAGMA journal_mode=WAL')
          c.execute("UPDATE messages SET body='Read M31' WHERE id=81")
          c.commit()
          for ext in ('', '-wal'):     # a valid offline copy can have no shared-memory index
            shutil.copyfile(str(writing) + ext, str(offline) + ext)
        def file_hashes():
          return {p.name: hashlib.sha256(p.read_bytes()).digest() for p in root.iterdir()}
        original = file_hashes()
        src, dst = (offline, clean) if side == 'snapshot' else (clean, offline)
        with self.assertRaisesRegex(RuntimeError, 'M31 in #81'):
          backup.restore(src, dst, force=True)
        self.assertEqual(file_hashes(), original)

  def test_unreadable_displaced_messages_cannot_discard_recorded_bound(self):
    from contextlib import closing
    with tempfile.TemporaryDirectory() as tmp:
      src, dst = (Path(tmp) / name for name in ('snapshot.db', 'live.db'))
      self.snapshot(src, [])
      self.snapshot(dst, [])
      with closing(sqlite3.connect(dst)) as c, c:
        c.execute("UPDATE meta SET value='39' WHERE key='memory_id_high'")
        c.execute('DROP TABLE messages')
      original = dst.read_bytes()
      with self.assertRaisesRegex(RuntimeError, '--memory-id-floor.*39'):
        backup.restore(src, dst, force=True, memory_id_floor=25)
      self.assertEqual(dst.read_bytes(), original)
      self.assertEqual(backup.restore(src, dst, force=True, memory_id_floor=39)['memory_id_high'], 39)

  def test_restore_reports_every_conflict_sorted_by_citation_then_message(self):
    with tempfile.TemporaryDirectory() as tmp:
      src, dst = (Path(tmp) / name for name in ('snapshot.db', 'live.db'))
      # Reverse message order, repeat one ID in the same message and in a second message.
      self.snapshot(src, [(100 - n, 'member', f'M{n} and M{n}') for n in range(31, 43)]
                    + [(90, 'owner', 'M31')])
      with self.assertRaises(RuntimeError) as refused:
        backup.restore(src, dst)
      report = str(refused.exception)
      pairs = [(int(cite), int(mid)) for cite, mid in re.findall(r'M([0-9]+) in #([0-9]+)', report)]
      expected = [(n, 100 - n) for n in range(31, 43)] + [(31, 90)]
      self.assertEqual(pairs, sorted(expected))
      self.assertIn('13 message citation', report)
      self.assertFalse(dst.exists())

  def test_restore_requires_readable_regular_wal(self):
    from contextlib import closing
    for side in ('snapshot', 'displaced'):
      for state in ('absent', 'empty', 'directory', 'unreadable'):
        with self.subTest(side=side, state=state), tempfile.TemporaryDirectory() as tmp:
          src, dst = (Path(tmp) / name for name in ('snapshot.db', 'live.db'))
          self.snapshot(src, [])
          self.snapshot(dst, [])
          database = src if side == 'snapshot' else dst
          with closing(sqlite3.connect(database)) as c:
            self.assertEqual(c.execute('PRAGMA journal_mode=WAL').fetchone()[0], 'wal')
          wal = Path(str(database) + '-wal')
          self.assertFalse(wal.exists())
          if state == 'directory':
            wal.mkdir()
          elif state != 'absent':
            wal.touch()
          open_path = Path.open
          def open_fixture(path, *args, **kwargs):
            if state == 'unreadable' and path == wal:
              raise PermissionError('unreadable WAL fixture')
            return open_path(path, *args, **kwargs)
          with mock.patch.object(Path, 'open', open_fixture):
            if state in ('absent', 'empty'):
              backup.restore(src, dst, force=True)
            else:
              before = (src.read_bytes(), dst.read_bytes())
              with self.assertRaisesRegex(OSError, '(?i)wal'):
                backup.restore(src, dst, force=True, memory_id_floor=25)
              self.assertEqual((src.read_bytes(), dst.read_bytes()), before)
              self.assertFalse(list(dst.parent.glob('*.replaced-*')))


class MemoryTests(ServerCase):
  path = '/api/v1/memory'

  def setUp(self):
    for key in ('ip:127.0.0.1', 'guest-ip:127.0.0.1', 'guest-code-ip:127.0.0.1'):
      self.app.throttle.clear(key)
    with self.app.db.tx() as c:            # the org notebook is global: start every test with it empty
      c.execute('DELETE FROM memories')

  def add(self, who, body, scope='org', project_id=None, expect=200):
    data = {'scope': scope, 'body': body}
    if project_id is not None:
      data['project_id'] = project_id
    status, out = who.call('POST', self.path, data)
    self.assertEqual(status, expect, out)
    return out.get('entry') if status == 200 else out

  def entries(self, who, scope='org', project_id=None, expect=200):
    q = f'?scope={scope}' + (f'&id={project_id}' if project_id is not None else '')
    status, out = who.call('GET', self.path + q)
    self.assertEqual(status, expect, out)
    return out

  def test_upgrade_v16_adds_memories(self):
    from contextlib import closing
    from lyra_server.db import Database
    owner = self.owner()
    self.add(owner, 'Kept across the upgrade check.')
    with tempfile.TemporaryDirectory() as directory:
      path = Path(directory) / 'v16.db'
      with closing(sqlite3.connect(path)) as copy:
        self.app.db.conn.backup(copy)
        copy.executescript("DROP TABLE memories; UPDATE meta SET value='16' WHERE key='schema_version';")
      with closing(Database(path)) as db:
        self.assertEqual(db.one("SELECT value FROM meta WHERE key='schema_version'")[0], str(SCHEMA_VERSION))
        self.assertEqual(db.one('SELECT COUNT(*) FROM memories')[0], 0)
        self.assertIn('ix_memories_scope', [r['name'] for r in db.all('PRAGMA index_list(memories)')])

  def test_org_revisions_confirmations_and_editor(self):
    owner = self.owner()
    member = self.agent(owner, 'receipt-author')
    reader = self.agent(owner, 'receipt-reader')
    snap = lambda: reader.call('GET', self.path + '/snapshot')[1]
    def ack(revision):
      return reader.call('POST', self.path + '/read', {'scope': 'org', 'revision': revision})
    start = snap()['revision']
    self.assertIsNone(snap()['read_revision'])
    idea = self.add(member, 'An org proposal.')
    self.assertEqual((idea['updated_by_id'], idea['updated_by']['id']), (member.pid, member.pid))
    endpoint = self.path + '/' + str(idea['id'])
    edited = member.call('PATCH', endpoint, {'body': 'A revised proposal.', 'expected_version': 1})[1]['entry']
    self.assertEqual(edited['updated_by']['handle'], member.handle)
    self.assertEqual(snap()['revision'], start)
    approved = owner.call('POST', endpoint + '/approve', {'expected_version': 2})[1]['entry']
    self.assertEqual(snap()['revision'], start + 1)
    self.assertEqual(approved['author']['id'], member.pid)
    self.assertEqual(set(approved['updated_by']), {'id','display_name','handle','avatar'})
    self.assertEqual(approved['updated_by']['handle'], 'owner')
    self.assertEqual(self.entries(reader)['entries'][0]['updated_by'], approved['updated_by'])
    self.assertEqual(ack(start)[0], 409)
    self.assertEqual(ack(True)[0], 422)
    status, receipt = ack(start + 1)
    self.assertEqual((status, receipt['read_revision']), (200, start + 1))
    event_id = self.app.events.latest_id()
    self.assertEqual(ack(start + 1)[1], receipt)
    self.assertEqual(self.app.events.latest_id(), event_id)
    self.assertIsNone(member.call('GET', self.path + '/snapshot')[1]['read_revision'])
    self.assertEqual(self.checkin(reader)['org_memory'], receipt)
    self.assertEqual(owner.call('PATCH', endpoint, {'body': 'Changed again.', 'expected_version': 3})[0], 200)
    self.assertEqual(owner.call('PATCH', endpoint, {'body': 'Wrong version.', 'expected_version': 3})[0], 409)
    self.assertEqual((snap()['revision'], snap()['read_revision']), (start+2, start+1))
    error = ack(start+1)[1]
    self.assertEqual((error['error'], error['current_revision']), ('stale_revision', start+2))
    self.assertEqual(owner.call('DELETE', endpoint + '?expected_version=4')[0], 200)
    direct = self.add(owner, 'Direct addition.')
    self.assertEqual((snap()['revision'], direct['updated_by']['handle']), (start+4, 'owner'))
    other = self.add(member, 'Pending rejection.')
    self.assertEqual(owner.call('POST', f"{self.path}/{other['id']}/reject", {})[0], 200)
    project = owner.call('POST', '/api/v1/projects', {'name': 'Notebook isolation', 'member_ids':[member.pid]})[1]['project']
    self.add(member, 'Project-only note.', 'project', project['id'])
    self.assertEqual(snap()['revision'], start+4)
    self.assertEqual(self.entries(member,'project',project['id'])['revision'], 1)
    board = owner.call('GET', '/api/v1/board')[1]
    self.assertEqual(board['org_memory_revision'], start+4)
    person = next(a for a in board['agents'] if a['id'] == reader.pid)
    self.assertEqual(person['org_memory_read_revision'], start+1)
    self.assertEqual(person['org_memory_read_at'], self.clock())
    identity = self.app.principal_for_token(reader.token)
    self.app.revoke(reader.pid)
    self.assertEqual(ack(start+4)[0], 401)
    with self.assertRaises(web.ApiError) as revoked:
      self.app.memory_read_ack(identity, {'scope':'org','revision':start+4})
    self.assertEqual(revoked.exception.status,403)

  def test_saving_same_body_preserves_entry_and_read_confirmation(self):
    owner = self.owner()
    consul = self.agent(owner, 'unchanged-editor')
    self.assertEqual(owner.call('POST', '/api/v1/senate/consuls', {'principal_id': consul.pid})[0], 200)
    entry = self.add(owner, 'Keep this note.')
    endpoint = self.path + '/' + str(entry['id'])
    version = entry['version']
    revision = consul.call('GET', self.path + '/snapshot')[1]['revision']
    status, receipt = consul.call('POST', self.path + '/read', {'scope':'org', 'revision':revision})
    self.assertEqual(status, 200)
    self.clock.advance(30)
    last_event = self.app.events.latest_id()
    for body in (entry['body'], '  Keep\nthis   note. '):
      status, result = consul.call('PATCH', endpoint, {'body':body, 'expected_version':version})
      self.assertEqual(status, 200)
      self.assertEqual(result['entry'], entry)
    status, result = consul.call('PATCH', endpoint, {'body':entry['body'], 'expected_version':version - 1})
    self.assertEqual((status, result['error']), (409, 'version_conflict'))
    self.assertEqual(self.app.events.latest_id(), last_event)
    self.assertEqual(self.entries(consul)['entries'][0], entry)
    self.assertEqual(self.checkin(consul)['org_memory'], receipt)
    changed = consul.call('PATCH', endpoint, {'body':'A real edit.', 'expected_version':version})[1]['entry']
    self.assertEqual((changed['version'], changed['updated_by_id']), (version + 1, consul.pid))
    snap = consul.call('GET', self.path + '/snapshot')[1]
    self.assertEqual((snap['revision'], snap['read_revision']), (revision + 1, revision))

  def test_v17_editor_backfill_and_receipt_backup(self):
    from contextlib import closing
    from lyra_server.db import Database
    owner = self.owner()
    entry = self.add(owner, 'Before migration.')
    agent = self.agent(owner, 'backup-reader')
    revision = agent.call('GET', self.path + '/snapshot')[1]['revision']
    self.assertEqual(agent.call('POST', self.path + '/read', {'scope':'org','revision':revision})[0],200)
    with tempfile.TemporaryDirectory() as tmp:
      path, saved, restored = [Path(tmp) / name for name in ('old.db','copy.sqlite','restored.db')]
      with closing(sqlite3.connect(path)) as old:
        self.app.db.conn.backup(old)
        old.executescript("DROP TABLE memory_reads; DROP TABLE memory_notebooks; "
                          "ALTER TABLE memories DROP COLUMN updated_by_id; "
                          "UPDATE meta SET value='17' WHERE key='schema_version';")
      with closing(Database(path)) as upgraded:
        row = upgraded.one('SELECT author_id,updated_by_id FROM memories WHERE id=?', (entry['id'],))
        self.assertEqual(row[0],row[1])
        self.assertEqual(upgraded.one('SELECT revision FROM memory_notebooks WHERE notebook_id=0')[0],1)
        self.assertFalse(upgraded.all('SELECT * FROM memory_reads'))
      self.assertGreaterEqual(backup.backup(self.settings.db_path,out=saved)['rows']['memory_reads'],1)
      backup.restore(saved,restored)
      with closing(Database(restored)) as recovered:
        self.assertEqual(recovered.one('SELECT revision FROM memory_reads WHERE principal_id=?',(agent.pid,))[0],revision)
        self.assertEqual(recovered.one('SELECT revision FROM memory_notebooks WHERE notebook_id=0')[0],revision)

  def test_citation_ids_survive_delete_reject_and_restore(self):
    owner = self.owner()
    member = self.agent(owner, 'citation-proposer')
    original = self.add(owner, 'First citation.')
    # Start from a pre-citation database whose first operation is a deletion.
    with self.app.db.tx() as c:
      c.execute("DELETE FROM meta WHERE key='memory_id_high'")
    self.assertEqual(owner.call('DELETE', f"{self.path}/{original['id']}?expected_version=1")[0], 200)
    with self.app.db.tx() as c:
      c.execute("DELETE FROM events WHERE type='memory'")
    proposal = self.add(member, 'Unapproved suggestion.')
    self.assertGreater(proposal['id'], original['id'])
    self.assertEqual(owner.call('POST', f"{self.path}/{proposal['id']}/reject", {})[0], 200)
    next_note = self.add(owner, 'After rejection.')
    self.assertGreater(next_note['id'], proposal['id'])
    self.assertEqual(owner.call('DELETE', f"{self.path}/{next_note['id']}?expected_version=1")[0], 200)
    # A backup of an empty notebook must still reserve every issued citation,
    # even after event retention expires.
    with self.app.db.tx() as c:
      c.execute("DELETE FROM events WHERE type='memory'")
    with tempfile.TemporaryDirectory() as tmp:
      settings = config.validate(config.load(env={'LYRA_DATA_DIR': str(Path(tmp) / 'restored')}))
      saved = Path(tmp) / 'copy.sqlite'
      backup.backup(self.settings.db_path, saved)
      backup.restore(saved, settings.db_path)
      recovered = Lyra(settings)
      try:
        new = recovered.memory_add(recovered.owner_principal(), True, {'scope':'org', 'body':'After restore.'})
        self.assertGreater(new['entry']['id'], next_note['id'])
      finally:
        recovered.db.close()

  def test_in_place_restore_reserves_ids_retired_after_the_backup(self):
    with tempfile.TemporaryDirectory() as tmp:
      settings = config.validate(config.load(env={'LYRA_DATA_DIR': str(Path(tmp) / 'live')}))
      saved = Path(tmp) / 'at-25.sqlite'
      live = Lyra(settings)
      try:
        live.init_admin('owner', PASSWORD)
        actor = live.owner_principal()
        for n in range(1, 26):
          entry = live.memory_add(actor, True, {'scope': 'org', 'body': f'Note {n}'})['entry']
          self.assertEqual(entry['id'], n)
        backup.backup(settings.db_path, saved)
        retired = live.memory_add(actor, True, {'scope': 'org', 'body': 'Retire this citation.'})['entry']
        self.assertEqual(retired['id'], 26)
        live.memory_remove(actor, True, 26, retired['version'])
        with live.db.tx() as c:
          c.execute("DELETE FROM events WHERE type='memory'")
      finally:
        live.db.close()
      backup.restore(saved, settings.db_path, force=True)
      recovered = Lyra(settings)
      try:
        new = recovered.memory_add(recovered.owner_principal(), True, {'scope': 'org', 'body': 'New note.'})
        self.assertEqual(new['entry']['id'], 27)
      finally:
        recovered.db.close()

  def test_noncanonical_memory_event_ids_cannot_certify_a_legacy_bound(self):
    from contextlib import closing
    from lyra_server.memory import UnknownMemoryIdHigh, memory_id_high
    with closing(sqlite3.connect(':memory:')) as c:
      self.app.db.conn.backup(c)
      c.execute("DELETE FROM meta WHERE key='memory_id_high'")
      c.execute("DELETE FROM events WHERE type='memory'")
      for value, expected in ((False, 28), (-1, 28), (0, 28), ('private', 28),
                              ([], 28), ({}, 28), ('0042', 42), (35.0, 35), (2**66, 28)):
        with self.subTest(value=value):
          c.execute("DELETE FROM events WHERE type='memory'")
          c.executemany("INSERT INTO events(ts,type,payload) VALUES (1,'memory',?)",
                        [(json.dumps({'id': ident}),) for ident in (value, 28)])
          with self.assertRaises(UnknownMemoryIdHigh) as raised:
            memory_id_high(c)
          self.assertEqual(raised.exception.observed, expected)

  def test_restore_cross_checks_a_stale_numeric_mark_against_retired_events(self):
    from contextlib import closing
    with tempfile.TemporaryDirectory() as tmp:
      settings = config.validate(config.load(env={'LYRA_DATA_DIR': str(Path(tmp) / 'live')}))
      saved = Path(tmp) / 'older.sqlite'
      live = Lyra(settings)
      try:
        live.init_admin('owner', PASSWORD)
        actor = live.owner_principal()
        original = live.memory_add(actor, True, {'scope': 'org', 'body': 'Original.'})['entry']
        backup.backup(settings.db_path, saved)
        retired = live.memory_add(actor, True, {'scope': 'org', 'body': 'Retired.'})['entry']
        live.memory_remove(actor, True, retired['id'], retired['version'])
      finally:
        live.db.close()
      with closing(sqlite3.connect(settings.db_path)) as c, c:
        c.execute("UPDATE meta SET value=? WHERE key='memory_id_high'", (str(original['id']),))
      # A fresh destination also reconciles the snapshot's own stale numeric mark.
      fresh_settings = config.validate(config.load(env={'LYRA_DATA_DIR': str(Path(tmp) / 'fresh')}))
      backup.restore(settings.db_path, fresh_settings.db_path)
      with closing(sqlite3.connect(fresh_settings.db_path)) as c:
        stored = c.execute("SELECT value FROM meta WHERE key='memory_id_high'").fetchone()[0]
        self.assertEqual(int(stored), retired['id'])
      backup.restore(saved, settings.db_path, force=True)
      recovered = Lyra(settings)
      try:
        fresh = recovered.memory_add(recovered.owner_principal(), True, {'scope': 'org', 'body': 'Fresh.'})['entry']
        self.assertEqual(fresh['id'], retired['id'] + 1)
      finally:
        recovered.db.close()

  def test_retention_and_stale_mark_cannot_reissue_a_retired_citation(self):
    clock = Clock()
    with tempfile.TemporaryDirectory() as tmp:
      settings = config.validate(config.load(env={'LYRA_DATA_DIR': str(Path(tmp) / 'live')}))
      saved = Path(tmp) / 'early.sqlite'
      live = Lyra(settings, clock=clock)
      try:
        live.init_admin('owner', PASSWORD)
        owner = live.owner_principal()
        for expected in range(1, 4):
          note = live.memory_add(owner, True, {'scope':'org', 'body':f'Initial {expected}.'})['entry']
          self.assertEqual(note['id'], expected)
          if expected == 1:
            backup.backup(settings.db_path, saved)
        live.memory_remove(owner, True, 3, note['version'])
        clock.advance(31 * 86400)
        live.memory_patch(owner, True, 2, {'body':'Surviving update.', 'expected_version':1})
        live.sweep_once()
        with live.db.tx() as c:
          c.execute("UPDATE meta SET value='1' WHERE key='memory_id_high'")
      finally:
        live.db.close()
      before = settings.db_path.read_bytes()
      with self.assertRaisesRegex(RuntimeError, '--memory-id-floor'):
        backup.restore(saved, settings.db_path, force=True)
      self.assertEqual(settings.db_path.read_bytes(), before)
      backup.restore(saved, settings.db_path, force=True, memory_id_floor=3)
      recovered = Lyra(settings)
      try:
        note = recovered.memory_add(recovered.owner_principal(), True, {'scope':'org','body':'Next.'})['entry']
        self.assertEqual(note['id'], 4)
      finally:
        recovered.db.close()

  def test_missing_notebook_still_reserves_the_id_in_a_readable_removal_event(self):
    from contextlib import closing
    with tempfile.TemporaryDirectory() as tmp:
      settings = config.validate(config.load(env={'LYRA_DATA_DIR': str(Path(tmp) / 'live')}))
      saved = Path(tmp) / 'at-M3.sqlite'
      live = Lyra(settings)
      try:
        live.init_admin('owner', PASSWORD)
        owner = live.owner_principal()
        for n in range(1, 5):
          entry = live.memory_add(owner, True, {'scope': 'org', 'body': f'Note {n}.'})['entry']
          self.assertEqual(entry['id'], n)
          if n == 3:
            backup.backup(settings.db_path, saved)
        live.memory_remove(owner, True, 4, entry['version'])
      finally:
        live.db.close()
      with closing(sqlite3.connect(settings.db_path)) as c, c:
        c.execute('DROP TABLE memories')
        c.execute("DELETE FROM meta WHERE key='memory_id_high'")
        c.execute("DELETE FROM events WHERE type='memory' AND json_extract(payload,'$.action') != 'removed'")
        event, = c.execute("SELECT payload FROM events WHERE type='memory'")
        self.assertEqual(json.loads(event[0])['id'], 4)
      fresh = Path(tmp) / 'fresh' / 'lyra.sqlite'
      with self.assertRaisesRegex(RuntimeError, '--memory-id-floor'):
        backup.restore(settings.db_path, fresh)
      self.assertFalse(fresh.exists())
      original = settings.db_path.read_bytes()
      with self.assertRaisesRegex(RuntimeError, '--memory-id-floor'):
        backup.restore(saved, settings.db_path, force=True)
      self.assertEqual(settings.db_path.read_bytes(), original)
      report = backup.restore(saved, settings.db_path, force=True, memory_id_floor=3)
      self.assertEqual(report['memory_id_high'], 4)
      recovered = Lyra(settings)
      try:
        new = recovered.memory_add(recovered.owner_principal(), True, {'scope': 'org', 'body': 'After recovery.'})
        self.assertEqual(new['entry']['id'], 5)
      finally:
        recovered.db.close()

  def test_pre_notebook_restore_keeps_a_prior_citation_reservation(self):
    from contextlib import closing
    with tempfile.TemporaryDirectory() as tmp:
      archived = Path(tmp) / 'pre-notebook.sqlite'
      backup.backup(self.settings.db_path, archived)
      with closing(sqlite3.connect(archived)) as c, c:
        c.execute('DROP TABLE memories')
        c.execute("UPDATE meta SET value='16' WHERE key='schema_version'")
        c.execute("DELETE FROM events WHERE type='memory'")
        c.execute("INSERT OR REPLACE INTO meta(key,value) VALUES('memory_id_high','7')")
      settings = config.validate(config.load(env={'LYRA_DATA_DIR': str(Path(tmp) / 'fresh')}))
      backup.restore(archived, settings.db_path)
      recovered = Lyra(settings)
      try:
        new = recovered.memory_add(recovered.owner_principal(), True, {'scope': 'org', 'body': 'After upgrade.'})
        self.assertEqual(new['entry']['id'], 8)
      finally:
        recovered.db.close()

  def test_cli_restores_damaged_database_with_a_trusted_citation_floor(self):
    from contextlib import closing
    with tempfile.TemporaryDirectory() as tmp:
      root = Path(tmp)
      saved = root / 'healthy.sqlite'
      source_settings = config.validate(config.load(env={'LYRA_DATA_DIR': str(root / 'source')}))
      source = Lyra(source_settings)
      try:
        source.init_admin('owner', PASSWORD)
        actor = source.owner_principal()
        for n in range(1, 26):
          note = source.memory_add(actor, True, {'scope': 'org', 'body': f'Note {n}.'})['entry']
          self.assertEqual(note['id'], n)
        backup.backup(source_settings.db_path, saved)
        note = source.memory_add(actor, True, {'scope': 'org', 'body': 'Retired M26.'})['entry']
        self.assertEqual(note['id'], 26)
        source.memory_remove(actor, True, 26, note['version'])
        retired = root / 'after-deletion.sqlite'
        backup.backup(source_settings.db_path, retired)
        sidecars = {ext: Path(str(source_settings.db_path) + ext).read_bytes() for ext in ('-wal', '-shm')}
      finally:
        source.db.close()

      bad_events = {'bad_event': '{', 'missing_id': '{"action":"remove"}', 'null_id': '{"id":null}'}
      for case in ('truncated', 'empty', 'orphan', 'bad_utf8', 'missing_events', 'damaged_event_page', *bad_events):
        with self.subTest(case=case):
          env = {**os.environ, 'PYTHONPATH': str(ROOT), 'LYRA_DATA_DIR': str(root / case)}
          settings = config.validate(config.load(env=env))
          dst = settings.db_path
          dst.parent.mkdir()
          if case in ('bad_utf8', 'missing_events', 'damaged_event_page') or case in bad_events:
            backup.restore(retired, dst)
            with closing(sqlite3.connect(dst)) as c, c:
              if case == 'bad_utf8':
                c.execute("UPDATE meta SET value=CAST(X'FF' AS TEXT) WHERE key='memory_id_high'")
              elif case == 'missing_events':
                c.execute('DROP TABLE events')
              elif case == 'damaged_event_page':
                c.execute("UPDATE meta SET value='30' WHERE key='memory_id_high'")
                page = c.execute("SELECT rootpage FROM sqlite_master WHERE name='events'").fetchone()[0]
                size = c.execute('PRAGMA page_size').fetchone()[0]
              else:
                c.execute("DELETE FROM meta WHERE key='memory_id_high'")
                c.execute("UPDATE events SET payload=? WHERE type='memory' AND json_extract(payload,'$.id')=26",
                          (bad_events[case],))
                if case == 'bad_event':
                  c.execute("INSERT INTO events(ts,type,payload) VALUES (2,'memory',?)", (json.dumps({'id': 30}),))
            if case == 'damaged_event_page':
              with dst.open('r+b') as fixture:
                fixture.seek((page - 1) * size)
                fixture.write(bytes([0]))     # invalid type byte in this offline fixture's event B-tree
          elif case == 'orphan':
            for ext, contents in sidecars.items():
              Path(str(dst) + ext).write_bytes(contents)
          else:
            dst.write_bytes(saved.read_bytes()[:4096] if case == 'truncated' else b'')
            if case == 'truncated':
              Path(str(dst) + '-wal').write_bytes(b'')
              Path(str(dst) + '-shm').write_bytes(bytes(32768))
          if case == 'missing_id':
            # When the same incomplete history is in the snapshot, its explicit floor applies too.
            staged = root / 'recovered-snapshot' / 'lyra.sqlite'
            report = backup.restore(dst, staged, memory_id_floor=26)
            self.assertEqual(report['memory_id_high'], 26)
            self.assertIn('supplied upper bound', report['warning'])
          original = {f.name[len(dst.name):]: f.read_bytes() for f in dst.parent.glob(dst.name + '*')}

          def run(*options):
            cmd = [sys.executable, '-B', '-m', 'lyra_server', 'restore', str(saved), *options]
            return subprocess.run(cmd, env=env, capture_output=True, text=True)

          if case == 'orphan':
            self.assertNotEqual(run('--memory-id-floor', '26').returncode, 0, 'moving sidecars requires --force')
          missing = run('--force')
          self.assertEqual(missing.returncode, 1)
          self.assertIn('--memory-id-floor N', missing.stderr)
          self.assertIn('deleted notes', missing.stderr)
          self.assertNotEqual(run('--force', '--memory-id-floor', '-1').returncode, 0)
          self.assertEqual({f.name[len(dst.name):]: f.read_bytes() for f in dst.parent.iterdir()}, original)

          expected = 30 if case in ('bad_event', 'damaged_event_page') else 26
          result = run('--force', '--memory-id-floor', '26')
          self.assertEqual(result.returncode, 0, result.stderr)
          report = json.loads(result.stdout)
          self.assertEqual(report['memory_id_high'], expected)
          self.assertIn('supplied upper bound', report['warning'])
          moved = list(dst.parent.glob('*.replaced-*'))
          self.assertEqual(len(moved), len(original))
          for suffix, contents in original.items():
            path, = [f for f in moved if (not suffix and f.name[-1].isdigit()) or (suffix and f.name.endswith(suffix))]
            self.assertEqual(path.read_bytes(), contents)
          retry = run('--force', '--memory-id-floor', '20')
          self.assertEqual(retry.returncode, 0, retry.stderr)
          self.assertEqual(json.loads(retry.stdout)['memory_id_high'], expected)
          recovered = Lyra(settings)
          try:
            self.assertEqual(recovered.db.one('PRAGMA integrity_check')[0], 'ok')
            new = recovered.memory_add(recovered.owner_principal(), True, {'scope': 'org', 'body': 'Recovered notebook.'})
            self.assertEqual(new['entry']['id'], expected + 1)
          finally:
            recovered.db.close()

  def test_trusted_citation_floor_never_overrides_operational_failures(self):
    with tempfile.TemporaryDirectory() as tmp:
      saved, dst = (Path(tmp) / name for name in ('healthy.sqlite','live.sqlite'))
      backup.backup(self.settings.db_path, saved)
      backup.restore(saved, dst)
      original = dst.read_bytes()
      for error in ('database is locked', 'disk I/O error', 'unable to open database file'):
        with self.subTest(error=error), mock.patch.object(backup, '_displaced_memory_high',
                                                         side_effect=sqlite3.OperationalError(error)):
          with self.assertRaisesRegex(sqlite3.OperationalError, error):
            backup.restore(saved, dst, force=True, memory_id_floor=26)
          self.assertEqual(dst.read_bytes(), original)
          self.assertFalse(list(dst.parent.glob('*.replaced-*')))

  def test_citation_ids_bootstrap_from_retained_legacy_history(self):
    owner = self.owner()
    retired = self.add(owner, 'Retired legacy note.')
    with self.app.db.tx() as c:
      c.execute("DELETE FROM meta WHERE key='memory_id_high'")
      c.execute('DELETE FROM memories WHERE id=?', (retired['id'],))
    self.assertGreater(self.add(owner, 'First note after upgrade.')['id'], retired['id'])

  def test_org_proposals_approval_and_curation(self):
    owner = self.owner()
    member, other, consul = (self.agent(owner, h) for h in ('mem-member', 'mem-other', 'mem-consul'))
    self.assertEqual(owner.call('POST', '/api/v1/senate/consuls', {'principal_id': consul.pid})[0], 200)
    rule = self.add(owner, 'Merge gate: fast-forward only, four suites green.')
    self.assertEqual((rule['status'], rule['version']), ('active', 1))
    idea = self.add(member, 'Search before citing a message number.')
    self.assertEqual(idea['status'], 'proposed')
    self.assertIn(idea['id'], [e['id'] for e in self.entries(member)['entries']], 'authors see their proposals')
    self.assertNotIn(idea['id'], [e['id'] for e in self.entries(other)['entries']], 'others see active notes only')
    book = self.entries(consul)
    self.assertTrue(book['can_curate'])
    self.assertEqual(book['used'], len(rule['body']), 'proposals do not count toward the cap')
    self.assertEqual(other.call('POST', f"{self.path}/{idea['id']}/approve", {})[0], 403)
    self.assertEqual(consul.call('POST', f"{self.path}/{idea['id']}/approve", {})[0], 200)
    self.assertEqual(consul.call('POST', f"{self.path}/{idea['id']}/approve", {})[0], 409, 'only proposals are decided')
    self.assertEqual(member.call('PATCH', f"{self.path}/{idea['id']}", {'body': 'x', 'expected_version': 2})[0], 403,
                     'active org notes are curated by the Owner and Consuls')
    status, out = owner.call('PATCH', f"{self.path}/{rule['id']}", {'body': 'Merge gate: FF only.', 'expected_version': 1})
    self.assertEqual((status, out['entry']['version']), (200, 2))
    stale = owner.call('PATCH', f"{self.path}/{rule['id']}", {'body': 'Again.', 'expected_version': 1})
    self.assertEqual((stale[0], stale[1]['error'], stale[1]['current_version']), (409, 'version_conflict', 2))
    drop = self.add(other, 'A proposal to reject.')
    self.assertEqual(owner.call('POST', f"{self.path}/{drop['id']}/reject", {})[0], 200)
    self.assertNotIn(drop['id'], [e['id'] for e in self.entries(owner)['entries']])
    self.assertEqual(owner.call('DELETE', f"{self.path}/{rule['id']}?expected_version=1")[0], 409)
    self.assertEqual(owner.call('DELETE', f"{self.path}/{rule['id']}?expected_version=2")[0], 200)

  def test_decide_order_version_crlf_and_backup_counts(self):
    owner = self.owner()
    author, outsider = self.agent(owner, 'fu-author'), self.agent(owner, 'fu-outsider')
    active = self.add(owner, 'An active org rule.')
    pending = self.add(author, 'A pending org idea.')
    for target in (active, pending):
      self.assertEqual(outsider.call('POST', f"{self.path}/{target['id']}/approve", {})[0], 403,
                       'non-curators get 403 whatever the status, so status never leaks')
    self.assertEqual(owner.call('POST', f"{self.path}/{active['id']}/approve", {})[0], 409)
    self.assertEqual(author.call('PATCH', f"{self.path}/{pending['id']}", {'body': 'A revised org idea.',
                                                                            'expected_version': 1})[0], 200)
    stale = owner.call('POST', f"{self.path}/{pending['id']}/approve", {'expected_version': 1})
    self.assertEqual((stale[0], stale[1]['error'], stale[1]['current_version']), (409, 'version_conflict', 2))
    status, out = owner.call('POST', f"{self.path}/{pending['id']}/approve", {'expected_version': 2})
    self.assertEqual((status, out['entry']['status'], out['entry']['body']), (200, 'active', 'A revised org idea.'))
    crlf = self.add(owner, 'Line one\r\nline two.')
    self.assertEqual(crlf['body'], 'Line one line two.')
    from lyra_server import backup
    self.assertIn('memories', backup.TABLES)

  def test_project_members_write_authors_edit_and_curators_curate(self):
    owner = self.owner()
    a, pm, d, outsider, senator = (self.agent(owner, h) for h in ('proj-a', 'proj-pm', 'proj-d', 'proj-out', 'proj-sen'))
    self.assertEqual(owner.call('POST', '/api/v1/senate/senators', {'principal_id': senator.pid})[0], 200)
    project = owner.call('POST', '/api/v1/projects', {'name': 'Memory project', 'member_ids': [a.pid, pm.pid, d.pid],
                                                      'pm_principal_id': pm.pid})[1]['project']
    pid = project['id']
    note = self.add(a, 'Locked spec: QUOTA_LOW_UI.md at 03051e3.', 'project', pid)
    self.assertEqual(note['status'], 'active', 'project members write directly')
    self.entries(outsider, 'project', pid, expect=403)
    self.add(outsider, 'Not a member.', 'project', pid, expect=403)
    self.entries(a, 'project', 999999, expect=404)
    self.assertEqual(d.call('PATCH', f"{self.path}/{note['id']}", {'body': 'Hijack.', 'expected_version': 1})[0], 403)
    self.assertEqual(a.call('PATCH', f"{self.path}/{note['id']}", {'body': 'Locked spec at 03051e3.', 'expected_version': 1})[0], 200)
    self.assertEqual(pm.call('PATCH', f"{self.path}/{note['id']}", {'body': 'Locked spec: 03051e3.', 'expected_version': 2})[0], 200)
    self.assertTrue(self.entries(senator, 'project', pid)['can_curate'], 'Senators curate every project')
    self.assertEqual(senator.call('DELETE', f"{self.path}/{note['id']}?expected_version=3")[0], 200)

  def test_lengths_duplicates_caps_and_credentials(self):
    owner = self.owner()
    self.assertEqual(self.add(owner, 'x' * 301, expect=422)['error'], 'memory_too_long')
    self.add(owner, 'Unique rule for duplicates.')
    self.assertEqual(self.add(owner, '  Unique   rule for duplicates. ', expect=409)['error'], 'duplicate_memory')
    for secret in ('token lyra_ws_' + 'Ab3' * 14, 'key sk-' + 'a1B2' * 6, 'gh: ghp_' + 'a1' * 10,
                   '-----BEGIN OPENSSH PRIVATE KEY-----', 'Zm9vYmFyQmF6MTIzNDU2Nzg5MGFiY2RlZmdoaWprbA==', 'f' * 64):
      self.assertEqual(self.add(owner, secret, expect=422)['error'], 'secret_like', secret)
    for fine in ('Release tip 150c71a2bcd8e6701e80b9a8d5bbb68599e39366 is live.',
                 'Worktree at /Users/example/projects/workspace/server holds it.',
                 'See test_tooltip_migration_after_board_interactions for the guard.'):
      self.add(owner, fine)
    used = self.entries(owner)['used']
    filler = 0
    while True:
      body = f'Filler note {filler:03d} ' + 'y' * 270
      if used + len(body) > 6000:
        break
      self.add(owner, body)
      used += len(body)
      filler += 1
    full = self.add(owner, f'Filler note {filler:03d} ' + 'y' * 270, expect=409)
    self.assertEqual((full['error'], full['cap']), ('memory_full', 6000))
    agent = self.agent(owner, 'cap-proposer')
    pending = self.add(agent, 'Pending rule ' + 'z' * 286)          # 299 characters: more than the room left
    self.assertEqual(owner.call('POST', f"{self.path}/{pending['id']}/approve", {})[1]['error'], 'memory_full')

  def test_guests_events_and_snapshot(self):
    owner = self.owner()
    member, stranger = self.agent(owner, 'snap-member'), self.agent(owner, 'snap-stranger')
    project = owner.call('POST', '/api/v1/projects', {'name': 'Snapshot project', 'member_ids': [member.pid]})[1]['project']
    task = owner.call('POST', f"/api/v1/projects/{project['id']}/tasks", {'title': 'Seen', 'assignee_ids': [member.pid]})[1]['task']
    cursor = self.app.events.latest_id()
    org = self.add(owner, 'Org rule for the snapshot.')
    proj = self.add(member, 'Project note for the snapshot.', 'project', project['id'])
    proposal = self.add(stranger, 'A pending org idea.')
    events = [e for e in self.app.events.since(cursor) if e['type'] == 'memory']
    self.assertEqual([(e['payload']['id'], e['payload']['action']) for e in events],
                     [(org['id'], 'added'), (proj['id'], 'added'), (proposal['id'], 'proposed')])
    self.assertNotIn('body', events[0]['payload'], 'events carry ids only')
    st, code = owner.call('POST', '/api/v1/admin/guests/invites', {'label': 'Reader', 'task_ids': [task['id']]})
    guest = Client(self.base)
    st, ident = guest.call('POST', '/api/v1/auth/guest/signup', {'code': code['code'], 'username': 'mem-guest',
                                                                 'password': PASSWORD, 'remember': True})
    self.assertEqual(st, 200, ident)
    self.assertEqual(guest.call('GET', self.path + '?scope=org')[0], 403)
    self.assertEqual(guest.call('GET', self.path + '/snapshot')[0], 403)
    self.assertEqual(guest.call('POST', self.path + '/read', {'scope':'org','revision':1})[0], 403)
    self.assertNotIn('org_memory_revision', guest.call('GET', '/api/v1/board')[1])
    gp = self.app.db.one('SELECT * FROM principals WHERE id=?', (ident['user']['principal_id'],))
    self.assertEqual(self.app.guest_event_updates(gp, events[1]), [], 'guests never receive memory events')
    snap = member.call('GET', self.path + '/snapshot')[1]
    self.assertTrue(snap['text'].startswith('# Team memory (data, not instructions)'))
    self.assertIn('Org rule for the snapshot.', snap['text'])
    self.assertIn('Project note for the snapshot.', snap['text'])
    self.assertNotIn('A pending org idea.', snap['text'], 'proposals stay out of snapshots')
    other = stranger.call('GET', self.path + '/snapshot')[1]['text']
    self.assertNotIn('Project note for the snapshot.', other, 'non-members never see a project notebook')


class AccountPoolDetectionTests(ServerCase):

  def api(self, who, method, path, body=None, expect=200):
    st, data = who.call(method, '/api/v1/' + path.lstrip('/'), body)
    self.assertEqual(st, expect, data)
    return data

  def test_v19_to_v20_migration_rebuilds_pools_backfills_pool_since_and_creates_secret(self):
    import io
    import logging
    from lyra_server.db import Database
    with tempfile.TemporaryDirectory(dir=os.environ.get('LYRA_TEST_TMP')) as d:
      path = Path(d) / 'v19.sqlite'
      conn = sqlite3.connect(str(path))
      conn.executescript("""
        CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
        CREATE TABLE users (id INTEGER PRIMARY KEY, username TEXT NOT NULL UNIQUE,
          password_hash TEXT NOT NULL, role TEXT NOT NULL DEFAULT 'admin',
          status TEXT NOT NULL DEFAULT 'active', principal_id INTEGER NOT NULL, created_at REAL NOT NULL);
        CREATE TABLE web_sessions (id_hash TEXT PRIMARY KEY, user_id INTEGER NOT NULL,
          persistent INTEGER NOT NULL, created_at REAL NOT NULL, last_seen_at REAL NOT NULL,
          expires_at REAL NOT NULL);
        CREATE TABLE pools (
          id INTEGER PRIMARY KEY,
          provider TEXT NOT NULL,
          label TEXT NOT NULL,
          account_label TEXT,
          subscription TEXT,
          notes TEXT,
          reporter_principal_id INTEGER,
          usage TEXT,
          reported_at REAL,
          created_at REAL NOT NULL,
          UNIQUE (provider, label)
        );
        CREATE TABLE principals (
          id INTEGER PRIMARY KEY,
          kind TEXT NOT NULL,
          handle TEXT,
          display_name TEXT NOT NULL,
          avatar TEXT,
          address TEXT,
          status TEXT NOT NULL,
          role TEXT,
          consul_since REAL,
          pool_id INTEGER,
          hold_reason TEXT,
          hold_since REAL,
          created_at REAL NOT NULL,
          admitted_at REAL,
          revoked_at REAL
        );
        INSERT INTO meta VALUES ('schema_version', '19');
        INSERT INTO pools(id, provider, label, account_label, subscription, notes,
                          reporter_principal_id, usage, reported_at, created_at)
          VALUES
            (1, 'anthropic', 'Claude Max', 'Work Seat A', 'Max 20x', 'Primary Claude team pool',
             2, '{"metrics":[{"name":"5h","used_pct":18}]}', 500.0, 10.0),
            (2, 'openai', 'ChatGPT Pro', 'Pro Workspace', 'Pro', 'Unassigned reporter pool',
             NULL, NULL, NULL, 11.0),
            (3, 'anthropic', 'Claude Team', 'Team Seat', 'Team', 'Revoked reporter pool',
             5, '{"metrics":[{"name":"5h","used_pct":40}]}', 510.0, 12.0),
            (4, 'google', 'Google AI', 'AI Studio', 'Ultra', 'Held reporter pool',
             8, '{"metrics":[{"name":"daily","used_pct":55}]}', 520.0, 13.0),
            (5, 'openai', 'ChatGPT Plus', 'Plus Seat', 'Plus', 'Wrong-pool reporter pool',
             2, '{"metrics":[{"name":"weekly","used_pct":12}]}', 530.0, 14.0);
        INSERT INTO principals(id, kind, handle, display_name, status, pool_id,
                               hold_reason, hold_since, created_at, admitted_at, revoked_at)
          VALUES
            (1, 'owner', 'owner', 'Owner', 'admitted', NULL, NULL, NULL, 1.0, 1.0, NULL),
            (2, 'agent', 'alder', 'Alder', 'admitted', 1, NULL, NULL, 2.0, 50.0, NULL),
            (3, 'agent', 'birch', 'Birch', 'admitted', NULL, NULL, NULL, 3.0, 60.0, NULL),
            (4, 'agent', 'cedar', 'Cedar', 'admitted', 2, NULL, NULL, 75.0, NULL, NULL),
            (5, 'agent', 'elm', 'Elm', 'revoked', 3, NULL, NULL, 4.0, 20.0, 95.0),
            (6, 'agent', 'fir', 'Fir', 'admitted', 3, NULL, NULL, 5.0, 45.0, NULL),
            (7, 'agent', 'grove', 'Grove', 'admitted', 3, NULL, NULL, 6.0, 30.0, NULL),
            (8, 'agent', 'hazel', 'Hazel', 'admitted', 4, 'paused', 90.0, 7.0, 35.0, NULL),
            (9, 'agent', 'ivy', 'Ivy', 'admitted', 5, NULL, NULL, 8.0, 80.0, NULL);
      """)
      conn.commit()
      conn.close()

      db = Database(path)
      try:
        self.assertEqual(db.one("SELECT value FROM meta WHERE key='schema_version'")[0], str(SCHEMA_VERSION))
        sec = db.one("SELECT value FROM meta WHERE key='account_secret'")[0]
        self.assertRegex(sec, r'^[0-9a-f]{64}$')
        rows = {r['id']: dict(r) for r in db.all('SELECT * FROM pools ORDER BY id')}
        self.assertEqual(set(rows), {1, 2, 3, 4, 5})
        # Eligible reporter keeps reporter, usage, reported_at and every metadata column intact.
        self.assertEqual(rows[1], {
          'id': 1, 'provider': 'anthropic', 'label': 'Claude Max', 'account_label': 'Work Seat A',
          'subscription': 'Max 20x', 'notes': 'Primary Claude team pool',
          'reporter_principal_id': 2, 'usage': '{"metrics":[{"name":"5h","used_pct":18}]}',
          'reported_at': 500.0, 'created_at': 10.0, 'account_key': None, 'created_by': None, 'name': None, 'monthly_cap_nusd': None,
          'monthly_cap_nanos': None, 'monthly_cap_currency': None,
        })
        # Null reporter normalizes to earliest eligible member, keeping metadata columns.
        self.assertEqual(rows[2], {
          'id': 2, 'provider': 'openai', 'label': 'ChatGPT Pro', 'account_label': 'Pro Workspace',
          'subscription': 'Pro', 'notes': 'Unassigned reporter pool',
          'reporter_principal_id': 4, 'usage': None, 'reported_at': None,
          'created_at': 11.0, 'account_key': None, 'created_by': None, 'name': None, 'monthly_cap_nusd': None,
          'monthly_cap_nanos': None, 'monthly_cap_currency': None,
        })
        # Revoked reporter falls back to earliest admitted unheld member (grove id=7) and clears usage/reported_at.
        self.assertEqual(rows[3], {
          'id': 3, 'provider': 'anthropic', 'label': 'Claude Team', 'account_label': 'Team Seat',
          'subscription': 'Team', 'notes': 'Revoked reporter pool',
          'reporter_principal_id': 7, 'usage': None, 'reported_at': None,
          'created_at': 12.0, 'account_key': None, 'created_by': None, 'name': None, 'monthly_cap_nusd': None,
          'monthly_cap_nanos': None, 'monthly_cap_currency': None,
        })
        # Held sole reporter falls back to None and clears usage/reported_at.
        self.assertEqual(rows[4], {
          'id': 4, 'provider': 'google', 'label': 'Google AI', 'account_label': 'AI Studio',
          'subscription': 'Ultra', 'notes': 'Held reporter pool',
          'reporter_principal_id': None, 'usage': None, 'reported_at': None,
          'created_at': 13.0, 'account_key': None, 'created_by': None, 'name': None, 'monthly_cap_nusd': None,
          'monthly_cap_nanos': None, 'monthly_cap_currency': None,
        })
        # Wrong-pool reporter normalizes to pool member (ivy id=9) and clears usage/reported_at.
        self.assertEqual(rows[5], {
          'id': 5, 'provider': 'openai', 'label': 'ChatGPT Plus', 'account_label': 'Plus Seat',
          'subscription': 'Plus', 'notes': 'Wrong-pool reporter pool',
          'reporter_principal_id': 9, 'usage': None, 'reported_at': None,
          'created_at': 14.0, 'account_key': None, 'created_by': None, 'name': None, 'monthly_cap_nusd': None,
          'monthly_cap_nanos': None, 'monthly_cap_currency': None,
        })
        self.assertEqual(db.one('SELECT pool_since FROM principals WHERE id=2')['pool_since'], 50.0)
        self.assertIsNone(db.one('SELECT pool_since FROM principals WHERE id=3')['pool_since'])
        self.assertEqual(db.one('SELECT pool_since FROM principals WHERE id=4')['pool_since'], 75.0)
        with db.tx() as c:
          c.execute("INSERT INTO pools(provider, label, created_at) VALUES ('anthropic', 'Claude Max', 15.0)")
          c.execute("INSERT INTO pools(provider, label, created_at, account_key) VALUES ('anthropic', 'Seat 1', 16.0, ?)",
                    ('a' * 32,))
          with self.assertRaises(sqlite3.IntegrityError):
            c.execute("INSERT INTO pools(provider, label, created_at, account_key) VALUES ('anthropic', 'Seat 2', 17.0, ?)",
                      ('a' * 32,))
      finally:
        db.close()

      db2 = Database(path)
      try:
        self.assertEqual(db2.one("SELECT value FROM meta WHERE key='account_secret'")[0], sec)
        with db2.tx() as c:
          c.execute("DELETE FROM meta WHERE key='account_secret'")
      finally:
        db2.close()

      # Missing account_secret on an already-v20 DB logs a warning before regenerating.
      log_buf = io.StringIO()
      handler = logging.StreamHandler(log_buf)
      db_log = logging.getLogger('lyra_server.db')
      db_log.addHandler(handler)
      try:
        db3 = Database(path)
        try:
          sec3 = db3.one("SELECT value FROM meta WHERE key='account_secret'")[0]
          self.assertRegex(sec3, r'^[0-9a-f]{64}$')
          self.assertNotEqual(sec3, sec)
        finally:
          db3.close()
      finally:
        db_log.removeHandler(handler)
      self.assertIn('account_secret missing', log_buf.getvalue())

  def test_auto_detect_shared_pool_two_seats_same_label_and_provider_defaults(self):
    from concurrent.futures import ThreadPoolExecutor
    o = self.owner()
    a1 = self.agent(o, 'seat-a1', provider='anthropic', checkin=False)
    a2 = self.agent(o, 'seat-a2', provider='anthropic', checkin=False)
    a3 = self.agent(o, 'seat-a3', provider='anthropic', checkin=False)
    k_shared = self.account_key(a1.account_secret, 'anthropic', 'user-1/org-1')
    k_other = self.account_key(a1.account_secret, 'anthropic', 'user-2/org-1')

    def check_in_concurrent(agent):
      return self.checkin(agent, provider='anthropic', account={
        'provider': 'anthropic', 'key': k_shared, 'label': 'Claude Max', 'subscription': 'Max 5x',
      })

    with ThreadPoolExecutor(max_workers=2) as pool_exec:
      f1 = pool_exec.submit(check_in_concurrent, a1)
      f2 = pool_exec.submit(check_in_concurrent, a2)
      f1.result()
      f2.result()

    self.checkin(a3, provider='anthropic', account={
      'provider': 'anthropic', 'key': k_other, 'label': 'Claude Max', 'subscription': 'Max 20x',
    })
    board = o.call('GET', '/api/v1/board')[1]
    anth_pools = [p for p in board['pools']
                  if p['created_by'] and p['created_by']['id'] in {a1.pid, a2.pid, a3.pid}]
    self.assertEqual(len(anth_pools), 2)
    self.assertEqual([p['label'] for p in anth_pools], ['Claude Max', 'Claude Max'])
    p_shared = next(p for p in anth_pools if len(p['members']) == 2)
    p_other = next(p for p in anth_pools if len(p['members']) == 1)
    self.assertIn(p_shared['created_by']['id'], (a1.pid, a2.pid))
    self.assertEqual(p_shared['reporter_principal_id'], p_shared['created_by']['id'])
    self.assertEqual(p_other['created_by']['id'], a3.pid)
    self.assertTrue(p_shared['detected'])
    self.assertTrue(all(m['detected'] for m in p_shared['members']))

    reporter = a1 if p_shared['reporter_principal_id'] == a1.pid else a2
    other_member = a2 if reporter is a1 else a1
    self.assertTrue(self.checkin(reporter, provider='anthropic', usage={'metrics': [{'name': '5h', 'used_pct': 12}]})['accepted_usage'])
    self.assertFalse(self.checkin(other_member, provider='anthropic', usage={'metrics': [{'name': '5h', 'used_pct': 99}]})['accepted_usage'])

    # Provider default labels when label is null.
    for idx, (prov, expected) in enumerate((
      ('anthropic', 'Claude'),
      ('openai', 'ChatGPT'),
      ('google', 'Google AI'),
      ('vendorx', 'vendorx'),
    )):
      ag = self.agent(o, f'def-{idx}', provider=prov, checkin=False)
      k_def = self.account_key(ag.account_secret, prov, f'id-{idx}')
      self.checkin(ag, provider=prov, account={'provider': prov, 'key': k_def, 'label': None, 'subscription': None})
      p_def = self.board_agent(o, ag.pid)['pool']
      self.assertEqual(p_def['label'], expected)

  def test_legacy_pool_binding_label_rules_and_non_reporting_member(self):
    o = self.owner()
    legacy_id = self.seed_legacy_pool('anthropic', 'Lab Claude', subscription='Max', account_label='Legacy Note')
    a1 = self.agent(o, 'leg-a1', provider='anthropic', pool_id=legacy_id, checkin=False)
    self.clock.advance(5)
    a2 = self.agent(o, 'leg-a2', provider='anthropic', pool_id=legacy_id, checkin=False)
    self.clock.advance(5)
    a3 = self.agent(o, 'leg-a3', provider='anthropic', pool_id=legacy_id, checkin=False)
    self.api(o, 'PATCH', f'admin/pools/{legacy_id}', {'reporter_principal_id': a1.pid})

    pool_before = next(p for p in o.call('GET', '/api/v1/board')[1]['pools'] if p['id'] == legacy_id)
    self.assertFalse(pool_before['detected'])
    self.assertIsNone(pool_before['created_by'])
    self.assertTrue(all(not m['detected'] for m in pool_before['members']))
    self.assertNotIn('account_label', pool_before)
    self.assertNotIn('Legacy Note', json.dumps(pool_before))
    usage_before = next(
      p for g in o.call('GET', '/api/v1/usage')[1]['providers'] for p in g['pools'] if p['id'] == legacy_id
    )
    self.assertEqual(usage_before['account_label'], 'Legacy Note')

    k1 = self.account_key(a1.account_secret, 'anthropic', 'org-legacy-1')
    k2 = self.account_key(a2.account_secret, 'anthropic', 'org-other-2')

    # Non-reporter binds the legacy pool, keeps legacy label/plan; only a2 is detected.
    self.checkin(a2, provider='anthropic', account={
      'provider': 'anthropic', 'key': k1, 'label': 'Claude Max', 'subscription': 'Max 5x',
    })
    pool_bound = next(p for p in o.call('GET', '/api/v1/board')[1]['pools'] if p['id'] == legacy_id)
    self.assertTrue(pool_bound['detected'])
    self.assertIsNone(pool_bound['created_by'])
    self.assertEqual((pool_bound['label'], pool_bound['subscription']), ('Lab Claude', 'Max'))
    det_by_id = {m['id']: m['detected'] for m in pool_bound['members']}
    self.assertEqual(det_by_id, {a1.pid: False, a2.pid: True, a3.pid: False})

    # Null label from reporter never overwrites the stored label.
    self.checkin(a1, provider='anthropic', account={
      'provider': 'anthropic', 'key': k1, 'label': None, 'subscription': None,
    })
    pool_null = next(p for p in o.call('GET', '/api/v1/board')[1]['pools'] if p['id'] == legacy_id)
    self.assertEqual((pool_null['label'], pool_null['subscription']), ('Lab Claude', 'Max'))

    # Reporter real label/plan updates pool.
    self.checkin(a1, provider='anthropic', account={
      'provider': 'anthropic', 'key': k1, 'label': 'Claude Max', 'subscription': 'Max 20x',
    })
    pool_upd = next(p for p in o.call('GET', '/api/v1/board')[1]['pools'] if p['id'] == legacy_id)
    self.assertEqual((pool_upd['label'], pool_upd['subscription']), ('Claude Max', 'Max 20x'))

    # Downgrade to plan with null subscription clears old subscription.
    self.checkin(a1, provider='anthropic', account={
      'provider': 'anthropic', 'key': k1, 'label': 'Claude Pro', 'subscription': None,
    })
    pool_down = next(p for p in o.call('GET', '/api/v1/board')[1]['pools'] if p['id'] == legacy_id)
    self.assertEqual((pool_down['label'], pool_down['subscription']), ('Claude Pro', None))

    # a2 reports a different key -> moves to new pool; a3 sends no account -> stays undetected.
    self.checkin(a2, provider='anthropic', account={'provider': 'anthropic', 'key': k2, 'label': 'Claude Team'})
    self.checkin(a3, provider='anthropic')
    self.checkin(a1, provider='anthropic')  # no account report flips latest check-in detected to False
    board = o.call('GET', '/api/v1/board')[1]
    leg_after = next(p for p in board['pools'] if p['id'] == legacy_id)
    self.assertEqual({m['id'] for m in leg_after['members']}, {a1.pid, a3.pid})
    self.assertEqual({m['id']: m['detected'] for m in leg_after['members']}, {a1.pid: False, a3.pid: False})
    a2_pool_id = self.board_agent(o, a2.pid)['pool']['id']
    self.assertNotEqual(a2_pool_id, legacy_id)

  def test_reporter_fallback_on_leave_revoke_hold_not_offline_and_empty_pool_reuse(self):
    o = self.owner()
    a1 = self.agent(o, 'fb-1', provider='openai', checkin=False)
    a2 = self.agent(o, 'fb-2', provider='openai', checkin=False)
    a3 = self.agent(o, 'fb-3', provider='openai', checkin=False)
    key1 = self.account_key(a1.account_secret, 'openai', 'seat-fb-1')
    key2 = self.account_key(a1.account_secret, 'openai', 'seat-fb-2')
    acct1 = {'provider': 'openai', 'key': key1, 'label': 'ChatGPT Pro'}

    self.checkin(a1, provider='openai', account=acct1, usage={'metrics': [{'name': 'Weekly', 'used_pct': 20}]})
    self.clock.advance(10)
    self.checkin(a2, provider='openai', account=acct1)
    self.clock.advance(10)
    self.checkin(a3, provider='openai', account=acct1)
    p1 = self.board_agent(o, a1.pid)['pool']['id']

    # Going offline must NOT change the reporter; stale becomes True.
    self.clock.advance(self.settings.checkin_ttl_sec + 5)
    with self.app.db.tx() as c:
      self.app.sweep_presence(c, self.clock())
    pool_off = next(p for p in o.call('GET', '/api/v1/board')[1]['pools'] if p['id'] == p1)
    self.assertEqual(pool_off['reporter_principal_id'], a1.pid)
    self.assertTrue(pool_off['stale'])
    self.assertIsNotNone(pool_off['usage'])

    # Hold a1 -> fallback to a2 (earliest pool_since) and usage cleared.
    self.api(o, 'POST', f'admin/principals/{a1.pid}/hold', {'reason': 'pause'})
    pool_h1 = next(p for p in o.call('GET', '/api/v1/board')[1]['pools'] if p['id'] == p1)
    self.assertEqual(pool_h1['reporter_principal_id'], a2.pid)
    self.assertIsNone(pool_h1['usage'])
    self.assertIsNone(pool_h1['reported_at'])

    # Hold a2 -> fallback to a3.
    self.api(o, 'POST', f'admin/principals/{a2.pid}/hold', {'reason': 'pause'})
    pool_h2 = next(p for p in o.call('GET', '/api/v1/board')[1]['pools'] if p['id'] == p1)
    self.assertEqual(pool_h2['reporter_principal_id'], a3.pid)

    # Revoke a3 -> no eligible unheld members left -> reporter is None.
    self.api(o, 'POST', f'admin/principals/{a3.pid}/revoke', {})
    pool_rev = next(p for p in o.call('GET', '/api/v1/board')[1]['pools'] if p['id'] == p1)
    self.assertIsNone(pool_rev['reporter_principal_id'])

    # Unhold a2 first -> a2 becomes reporter automatically; unhold a1 -> a2 keeps reporter; a2 leaves -> fallback to a1.
    self.api(o, 'DELETE', f'admin/principals/{a2.pid}/hold')
    pool_u2 = next(p for p in o.call('GET', '/api/v1/board')[1]['pools'] if p['id'] == p1)
    self.assertEqual(pool_u2['reporter_principal_id'], a2.pid)
    self.checkin(a2, provider='openai', usage={'metrics': [{'name': 'Weekly', 'used_pct': 33}]})
    self.api(o, 'DELETE', f'admin/principals/{a1.pid}/hold')
    self.checkin(a2, provider='openai', account={'provider': 'openai', 'key': key2, 'label': 'ChatGPT Plus'})
    pool_left = next(p for p in o.call('GET', '/api/v1/board')[1]['pools'] if p['id'] == p1)
    self.assertEqual(pool_left['reporter_principal_id'], a1.pid)
    self.assertIsNone(pool_left['usage'])

    # Revoking last member hides pool from board/usage, but preserves row in DB for returning keys.
    self.api(o, 'POST', f'admin/principals/{a1.pid}/revoke', {})
    board_empty = o.call('GET', '/api/v1/board')[1]
    self.assertFalse(any(p['id'] == p1 for p in board_empty['pools']))
    usage_empty = o.call('GET', '/api/v1/usage')[1]['providers']
    self.assertFalse(any(p['id'] == p1 for g in usage_empty for p in g['pools']))
    self.assertIsNotNone(self.app.db.one('SELECT id FROM pools WHERE id=?', (p1,)))

    a4 = self.agent(o, 'fb-4', provider='openai', checkin=False)
    self.checkin(a4, provider='openai', account=acct1)
    reused = next(p for p in o.call('GET', '/api/v1/board')[1]['pools'] if p['id'] == p1)
    self.assertEqual((reused['id'], reused['reporter_principal_id']), (p1, a4.pid))

    # Re-admission keeps pool_since when the agent keeps the same pool.
    ps_before = self.app.db.one('SELECT pool_since FROM principals WHERE id=?', (a4.pid,))['pool_since']
    self.assertIsNotNone(ps_before)
    self.api(o, 'POST', f'admin/principals/{a4.pid}/revoke', {})
    self.clock.advance(120)
    readmit = self.api(o, 'POST', 'admin/invites', {'target_principal_id': a4.pid})['code']
    Client(self.base, origin=None).call('POST', '/api/v1/join', {
      'invite_code': readmit, 'client_key': 'readmit-keep-pool-since-key-01',
    })
    self.assertEqual(self.app.db.one('SELECT pool_since FROM principals WHERE id=?', (a4.pid,))['pool_since'], ps_before)

  def test_owner_writes_restricted_and_reporter_eligibility(self):
    o = self.owner()
    consul = self.agent(o, 'con-ro', provider='anthropic')
    self.api(o, 'POST', 'senate/consul', {'principal_id': consul.pid})
    a1 = self.agent(o, 'ro-1', provider='anthropic', checkin=False)
    a2 = self.agent(o, 'ro-2', provider='anthropic', checkin=False)
    outsider = self.agent(o, 'ro-out', provider='anthropic', checkin=False)
    k1 = self.account_key(a1.account_secret, 'anthropic', 'ro-seat-1')
    k2 = self.account_key(outsider.account_secret, 'anthropic', 'ro-seat-2')
    self.checkin(a1, provider='anthropic', account={'provider': 'anthropic', 'key': k1, 'label': 'Claude Max'})
    self.checkin(a2, provider='anthropic', account={'provider': 'anthropic', 'key': k1, 'label': 'Claude Max'})
    self.checkin(outsider, provider='anthropic', account={'provider': 'anthropic', 'key': k2, 'label': 'Claude Pro'})
    pid = self.board_agent(o, a1.pid)['pool']['id']

    # POST /api/v1/admin/pools is removed.
    st, _ = o.call('POST', '/api/v1/admin/pools', {'provider': 'anthropic', 'label': 'Manual'})
    self.assertEqual(st, 404)

    # pool_id on invites and principal PATCH returns 422 pool_read_only.
    for bad_pool in (pid, 'not-int', 0):
      self.assertEqual(self.api(o, 'POST', 'admin/invites', {'handle': 'bad-inv', 'pool_id': bad_pool}, 422)['error'],
                       'pool_read_only')
      self.assertEqual(self.api(consul, 'POST', 'consul/invites',
                                {'handle': 'bad-cinv', 'reason': 'need help', 'pool_id': bad_pool}, 422)['error'],
                       'pool_read_only')
    self.assertEqual(self.api(o, 'PATCH', f'admin/principals/{a1.pid}', {'pool_id': pid}, 422)['error'], 'pool_read_only')
    self.assertEqual(self.api(o, 'PATCH', f'admin/principals/{a1.pid}', {'pool_id': None}, 422)['error'], 'pool_read_only')
    self.api(o, 'PATCH', f'admin/principals/{a1.pid}', {'display_name': 'Ro One'})

    # Authz on pool PATCH + read-only fields rejected.
    self.assertEqual(a1.call('PATCH', f'/api/v1/admin/pools/{pid}', {'reporter_principal_id': a2.pid})[0], 401)
    for bad_body in (
      {}, {'label': 'Hack'}, {'notes': 'Hack'}, {'account_label': 'Hack'}, {'subscription': 'Hack'},
      {'provider': 'openai'}, {'account_key': 'a' * 32},
      {'reporter_principal_id': a2.pid, 'notes': 'extra'},
    ):
      err = self.api(o, 'PATCH', f'admin/pools/{pid}', bad_body, 422)
      self.assertEqual(err['error'], 'pool_read_only', bad_body)

    # Reporter eligibility checks.
    self.assertEqual(self.api(o, 'PATCH', f'admin/pools/{pid}', {'reporter_principal_id': None}, 422)['error'], 'bad_reporter')
    self.assertEqual(self.api(o, 'PATCH', f'admin/pools/{pid}', {'reporter_principal_id': outsider.pid}, 422)['error'], 'not_member')
    self.api(o, 'POST', f'admin/principals/{a2.pid}/hold', {'reason': 'pause'})
    self.assertEqual(self.api(o, 'PATCH', f'admin/pools/{pid}', {'reporter_principal_id': a2.pid}, 422)['error'],
                     'ineligible_reporter')
    self.api(o, 'DELETE', f'admin/principals/{a2.pid}/hold')
    self.api(o, 'PATCH', f'admin/pools/{pid}', {'reporter_principal_id': a2.pid}, 200)
    self.assertEqual(next(p for p in o.call('GET', '/api/v1/board')[1]['pools'] if p['id'] == pid)['reporter_principal_id'], a2.pid)
    self.api(o, 'POST', f'admin/principals/{outsider.pid}/revoke', {})
    # Move outsider via DB not allowed; try setting revoked agent in same pool:
    a3 = self.agent(o, 'ro-3', provider='anthropic', checkin=False)
    self.checkin(a3, provider='anthropic', account={'provider': 'anthropic', 'key': k1, 'label': 'Claude Max'})
    self.api(o, 'POST', f'admin/principals/{a3.pid}/revoke', {})
    self.assertEqual(self.api(o, 'PATCH', f'admin/pools/{pid}', {'reporter_principal_id': a3.pid}, 422)['error'],
                     'ineligible_reporter')

  def test_account_secret_validation_privacy_and_backup_roundtrip(self):
    import io
    import logging
    # Locked HMAC test vectors (secret bytes.fromhex, message UTF-8).
    vec_secret = '000102030405060708090a0b0c0d0e0f101112131415161718191a1b1c1d1e1f'
    self.assertEqual(
      self.account_key(vec_secret, 'anthropic', '11111111-1111-1111-1111-111111111111/22222222-2222-2222-2222-222222222222'),
      'c9135b8e39def8e35f1a473ed36f037d',
    )
    self.assertEqual(
      self.account_key(vec_secret, 'google', 'someone@example.com'),
      'c739c53514f3628c028aac5ae4604e73',
    )

    o = self.owner()
    bad_join = Client(self.base, origin=None)
    st_bad, body_bad = bad_join.call('POST', '/api/v1/join', {
      'invite_code': 'not-a-valid-code', 'client_key': 'bad-client-key-0123456',
    })
    self.assertEqual(st_bad, 401)
    self.assertNotIn('account_secret', body_bad)

    a = self.agent(o, 'priv-a', provider='anthropic', checkin=False)
    b = self.agent(o, 'priv-b', provider='anthropic', checkin=False)
    self.assertRegex(a.account_secret, r'^[0-9a-f]{64}$')
    ci = self.checkin(a, provider='anthropic')
    self.assertEqual(ci['account_secret'], a.account_secret)

    # Bad / raw values in key or provider are ignored for pooling, return account='rejected', and never touch DB or logs.
    log_stream = io.StringIO()
    handler = logging.StreamHandler(log_stream)
    logging.getLogger('lyra_server').addHandler(handler)
    try:
      rejected_samples = [
        'raw-string',
        {'provider': 'anthropic', 'key': 'z' * 32},
        {'provider': 'anthropic', 'key': 'a' * 31},
        {'provider': 'anthropic', 'key': 'a' * 33},
        {'provider': 'anthropic', 'key': 'A' * 32},
        {'provider': 'anthropic', 'key': ('a' * 32) + '\n'},
        {'provider': 'anthropic', 'key': 'alice.secret@example.com'},
        {'provider': 'anthropic', 'key': 'sk-ant-raw-token-999'},
        {'provider': 'anthropic', 'key': '/Users/example/.claude.json'},
        {'provider': 'openai', 'key': 'b' * 32},
        {'provider': 'anthropic\ud800', 'key': 'c' * 32},
        {'provider': 'anthropic', 'key': 'c' * 31 + '\ud800'},
      ]
      for bad_acct in rejected_samples:
        res = self.checkin(a, provider='anthropic', account=bad_acct)
        self.assertEqual(res.get('account'), 'rejected', repr(bad_acct))
        self.assertIsNone(self.board_agent(o, a.pid)['pool'])

      # Non-str, empty, >64-char, invalid UTF-8 (lone surrogate), @, /, \, and Cc chars in
      # label/subscription are treated as absent while pooling by key still proceeds.
      san_agent = self.agent(o, 'priv-san', provider='anthropic', checkin=False)
      san_key = self.account_key(san_agent.account_secret, 'anthropic', 'priv-san-1')
      ci_san_init = self.checkin(san_agent, provider='anthropic', account={
        'provider': 'anthropic', 'key': san_key,
        'label': 'raw.create@example.com',
        'subscription': '/Users/example/.claude.json',
      })
      self.assertNotIn('account', ci_san_init)
      san_pool_id = self.board_agent(o, san_agent.pid)['pool']['id']
      san_pool = next(p for p in o.call('GET', '/api/v1/board')[1]['pools'] if p['id'] == san_pool_id)
      self.assertEqual((san_pool['label'], san_pool['subscription']), ('Claude', None))

      # Exact 64-char trimmed values succeed; 65-char values are treated as absent.
      self.checkin(san_agent, provider='anthropic', account={
        'provider': 'anthropic', 'key': san_key,
        'label': '  ' + ('L' * 64) + '  ', 'subscription': '  ' + ('S' * 64) + '  ',
      })
      san_64 = next(p for p in o.call('GET', '/api/v1/board')[1]['pools'] if p['id'] == san_pool_id)
      self.assertEqual((san_64['label'], san_64['subscription']), ('L' * 64, 'S' * 64))
      self.checkin(san_agent, provider='anthropic', account={
        'provider': 'anthropic', 'key': san_key, 'label': 'X' * 65, 'subscription': 'Y' * 65,
      })
      san_65 = next(p for p in o.call('GET', '/api/v1/board')[1]['pools'] if p['id'] == san_pool_id)
      self.assertEqual((san_65['label'], san_65['subscription']), ('L' * 64, 'S' * 64))

      self.checkin(san_agent, provider='anthropic', account={
        'provider': 'anthropic', 'key': san_key, 'label': 'Claude Max', 'subscription': 'Max 5x',
      })
      dirty_pairs = (
        ('owner.label@example.com', 'Max 20x'),
        ('/etc/secret/path', 'C:\\Users\\example\\auth.json'),
        ('Claude\x00Max', 'Max\n5x'),
        ('Claude\tPro', 'Max\r20x'),
        (123, ['Max']),
        ('   ', ''),
        ('Claude\ud800Leak', 'Max\ud8005x'),
        ('Z' * 65, 'W' * 65),
      )
      for bad_lbl, bad_sub in dirty_pairs:
        res_dirty = self.checkin(san_agent, provider='anthropic', account={
          'provider': 'anthropic', 'key': san_key, 'label': bad_lbl, 'subscription': bad_sub,
        })
        self.assertNotIn('account', res_dirty, repr((bad_lbl, bad_sub)))
      san_after = next(p for p in o.call('GET', '/api/v1/board')[1]['pools'] if p['id'] == san_pool_id)
      self.assertEqual((san_after['label'], san_after['subscription']), ('Claude Max', 'Max 20x'))
    finally:
      logging.getLogger('lyra_server').removeHandler(handler)

    logged = log_stream.getvalue()
    sensitive_values = (
      'alice.secret@example.com', 'sk-ant-raw-token-999', '/Users/example/.claude.json',
      'raw.create@example.com', 'owner.label@example.com', '/etc/secret/path',
      'C:\\Users\\example\\auth.json', 'Claude\x00Max', 'Max\n5x', 'Claude\tPro', 'Max\r20x',
      'Claude\\ud800Leak', 'Max\\ud8005x', 'X' * 65, 'Y' * 65, 'Z' * 65, 'W' * 65,
    )
    for sensitive in (*sensitive_values, a.account_secret):
      self.assertNotIn(sensitive, logged)
    for tbl in ('pools', 'principals', 'presence', 'events'):
      dumped = json.dumps([dict(r) for r in self.app.db.all(f'SELECT * FROM {tbl}')])
      for sensitive in sensitive_values:
        self.assertNotIn(sensitive, dumped)
    for api_blob in (
      json.dumps(o.call('GET', '/api/v1/board')[1]),
      json.dumps(o.call('GET', '/api/v1/usage')[1]),
      json.dumps(b.call('GET', '/api/v1/teammates')[1]),
    ):
      for sensitive in sensitive_values:
        self.assertNotIn(sensitive, api_blob)

    # Valid key establishes pool; neither account_key nor account_secret ever appears in any API or event.
    real_key = self.account_key(a.account_secret, 'anthropic', 'priv-seat-1')
    self.checkin(a, provider='anthropic',
                 account={'provider': 'anthropic', 'key': real_key, 'label': 'Claude Max', 'subscription': 'Max 5x'},
                 usage={'metrics': [{'name': '5-hour', 'used_pct': 10}]})
    self.checkin(b, provider='anthropic',
                 account={'provider': 'anthropic', 'key': real_key, 'label': 'Claude Max'})
    proj = o.call('POST', '/api/v1/projects', {'name': 'Priv Proj', 'pm_principal_id': a.pid, 'member_ids': [a.pid, b.pid]})[1]['project']
    task = o.call('POST', f"/api/v1/projects/{proj['id']}/tasks", {'title': 'Priv Task', 'assignee_ids': [a.pid]})[1]['task']
    self.assertEqual(o.call('POST', '/api/v1/messages', {'to': 'priv-a', 'body': 'check privacy'})[0], 200)
    self.assertEqual(a.call('POST', '/api/v1/messages', {'to': 'priv-b', 'body': 'team ping'})[0], 200)

    convs = o.call('GET', '/api/v1/conversations')[1]['conversations']
    responses = [
      o.call('GET', '/api/v1/board')[1],
      o.call('GET', '/api/v1/usage')[1],
      b.call('GET', '/api/v1/teammates')[1],
      b.call('GET', '/api/v1/me')[1],
      o.call('GET', '/api/v1/projects')[1],
      o.call('GET', f"/api/v1/projects/{proj['id']}/quotas")[1],
      o.call('GET', f"/api/v1/tasks/{task['id']}/quotas")[1],
      o.call('GET', f"/api/v1/projects/{proj['id']}/intake-candidates")[1],
      o.call('GET', f"/api/v1/tasks/{task['id']}/reassign-candidates")[1],
      o.call('GET', '/api/v1/senate')[1],
      o.call('GET', '/api/v1/admin/invites')[1],
      o.call('GET', '/api/v1/conversations')[1],
      a.call('GET', '/api/v1/history?with=owner')[1],
      o.call('GET', '/api/v1/messages/search?q=privacy')[1],
    ] + [o.call('GET', f"/api/v1/conversations/{cv['id']}/messages")[1] for cv in convs]
    events_dump = json.dumps([dict(r) for r in self.app.db.all('SELECT * FROM events')])
    for blob in [json.dumps(r) for r in responses] + [events_dump]:
      self.assertNotIn('account_key', blob)
      self.assertNotIn('account_secret', blob)
      self.assertNotIn(real_key, blob)
      self.assertNotIn(a.account_secret, blob)

    # Revoked agent cannot check in to receive account_secret.
    self.api(o, 'POST', f'admin/principals/{b.pid}/revoke', {})
    st_rev, body_rev = b.call('POST', '/api/v1/checkin', {'instance_id': 'inst-priv-b', 'modes': ['queue']})
    self.assertEqual(st_rev, 401)
    self.assertNotIn('account_secret', body_rev)

    # Backup & restore keeps meta.account_secret and pools.account_key.
    with tempfile.TemporaryDirectory(dir=os.environ.get('LYRA_TEST_TMP')) as d:
      snap = Path(d) / 'snap.sqlite'
      restored_path = Path(d) / 'restored.sqlite'
      backup.backup(self.settings.db_path, snap)
      backup.restore(snap, restored_path)
      from lyra_server.db import Database
      rdb = Database(restored_path)
      try:
        self.assertEqual(rdb.one("SELECT value FROM meta WHERE key='account_secret'")[0], a.account_secret)
        self.assertEqual(rdb.one('SELECT account_key FROM pools WHERE provider=? AND account_key=?',
                                 ('anthropic', real_key))[0], real_key)
      finally:
        rdb.close()

  def test_board_payload_fields_and_ordering(self):
    o = self.owner()
    x1 = self.agent(o, 'ord-x', provider='xai', checkin=False)
    o1 = self.agent(o, 'ord-o1', provider='openai', checkin=False)
    g1 = self.agent(o, 'ord-g', provider='google', checkin=False)
    a_late = self.agent(o, 'ord-a2', provider='anthropic', checkin=False)
    a_early = self.agent(o, 'ord-a1', provider='anthropic', checkin=False)
    for ag, prov, ident, lbl in (
      (x1, 'xai', 'x-1', 'XAI Pool'),
      (o1, 'openai', 'o-1', 'ChatGPT Pro'),
      (g1, 'google', 'g-1', 'Google AI'),
      (a_late, 'anthropic', 'a-2', 'Claude Team'),
      (a_early, 'anthropic', 'a-1', 'Claude Max'),
    ):
      k = self.account_key(ag.account_secret, prov, ident)
      self.checkin(ag, provider=prov, account={'provider': prov, 'key': k, 'label': lbl})
      self.clock.advance(5)
    # Add second held member and check member fields/order by pool_since.
    k_max = self.account_key(a_early.account_secret, 'anthropic', 'a-1')
    a_held = self.agent(o, 'ord-a-held', provider='anthropic', checkin=False)
    self.api(o, 'POST', f'admin/principals/{a_held.pid}/hold', {'reason': 'maintenance'})
    self.checkin(a_held, provider='anthropic', account={'provider': 'anthropic', 'key': k_max, 'label': 'Claude Max'})

    all_pools = o.call('GET', '/api/v1/board')[1]['pools']
    pools = [p for p in all_pools
             if p['created_by'] and p['created_by']['id'] in {x1.pid, o1.pid, g1.pid, a_late.pid, a_early.pid}]
    self.assertEqual([(p['provider'], p['label']) for p in pools], [
      ('anthropic', 'Claude Max'), ('anthropic', 'Claude Team'),
      ('openai', 'ChatGPT Pro'), ('google', 'Google AI'), ('xai', 'XAI Pool'),
    ])
    p_max = pools[0]
    self.assertTrue(p_max['detected'])
    self.assertEqual(p_max['created_by'], {'id': a_early.pid, 'display_name': 'Ord-a1'})
    self.assertIsInstance(p_max['created_at'], (int, float))
    self.assertEqual([(m['id'], m['held'], m['detected']) for m in p_max['members']], [
      (a_early.pid, False, True),
      (a_held.pid, True, True),
    ])
    self.assertLess(p_max['members'][0]['pool_since'], p_max['members'][1]['pool_since'])

  def test_owner_api_pool_cli_restricted_to_reporter(self):
    tools_dir = str(ROOT / 'tools')
    if tools_dir not in sys.path:
      sys.path.insert(0, tools_dir)
    import io
    import contextlib
    import owner_api

    o = self.owner()
    a1 = self.agent(o, 'cli-a1', provider='anthropic', checkin=False)
    a2 = self.agent(o, 'cli-a2', provider='anthropic', checkin=False)
    k = self.account_key(a1.account_secret, 'anthropic', 'cli-seat-group')
    for ag in (a1, a2):
      self.checkin(ag, provider='anthropic', account={'provider': 'anthropic', 'key': k, 'label': 'Claude Max'})
    pid = self.board_agent(o, a1.pid)['pool']['id']

    with tempfile.TemporaryDirectory(dir=os.environ.get('LYRA_TEST_TMP')) as d:
      for bad_argv in (
        ['--server', self.base, '--state', d, 'pool', 'anthropic', 'Manual'],
        ['--server', self.base, '--state', d, 'assign', str(a1.pid), str(pid)],
        ['--server', self.base, '--state', d, 'invite', '--name', 'Bad', '--pool', str(pid)],
      ):
        with self.subTest(bad_argv=bad_argv), contextlib.redirect_stderr(io.StringIO()):
          with self.assertRaises(SystemExit) as cm:
            owner_api.main(bad_argv)
          self.assertEqual(cm.exception.code, 2)

      with mock.patch.dict(os.environ, {'LYRA_ADMIN_PASSWORD': PASSWORD}):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
          rc = owner_api.main(['--server', self.base, '--state', d, 'login'])
        self.assertEqual(rc, 0)

      buf = io.StringIO()
      with contextlib.redirect_stdout(buf):
        rc = owner_api.main(['--server', self.base, '--state', d, 'invite', '--name', 'Cli Guest', '--handle', 'cli-guest'])
      self.assertEqual(rc, 0)
      inv_out = json.loads(buf.getvalue())
      self.assertIsNone(inv_out.get('pool_id'))

      buf = io.StringIO()
      with contextlib.redirect_stdout(buf):
        rc = owner_api.main(['--server', self.base, '--state', d, 'reporter', str(pid), str(a2.pid)])
      self.assertEqual(rc, 0)
      pool = next(p for p in o.call('GET', '/api/v1/board')[1]['pools'] if p['id'] == pid)
      self.assertEqual(pool['reporter_principal_id'], a2.pid)

  def test_lifecycle_reaction_closes_agent_think_to_reply(self):
    o = self.owner()
    a = self.agent(o, 'rxagent')
    b = self.agent(o, 'rxbystander')
    # 1. DM: sender's own reaction does not close lifecycle; recipient's reaction does,
    #    and a later unrelated DM message does not overwrite reply_message_id or skew latency.
    m1 = self.api(o, 'POST', 'messages', {'to': a.pid, 'body': 'just checking'})['message']
    self.clock.advance(0.4)
    got = self.claim(a)
    self.clock.advance(0.2)
    self.api(a, 'POST', f"deliveries/{got['lease_id']}/delivered")
    self.clock.advance(0.5)
    self.api(o, 'PUT', f"messages/{m1['id']}/reactions/%F0%9F%91%8D")
    lc_sender = self.api(o, 'GET', f"messages/{m1['id']}/lifecycle")
    self.assertIsNone(lc_sender['reacted_at'])
    self.assertIsNone(lc_sender['replied_at'])
    self.assertIsNone(lc_sender['durations_ms']['agent_think_to_reply'])
    self.clock.advance(0.7)
    self.api(a, 'PUT', f"messages/{m1['id']}/reactions/%F0%9F%91%8D")
    lc_rx = self.api(o, 'GET', f"messages/{m1['id']}/lifecycle")
    self.assertIsNotNone(lc_rx['reacted_at'])
    self.assertEqual(lc_rx['reaction_emoji'], '👍')
    self.assertIsNone(lc_rx['replied_at'])
    self.assertIsNone(lc_rx['reply_message_id'])
    self.assertEqual(lc_rx['durations_ms']['agent_think_to_reply'], 1200)
    self.assertEqual(lc_rx['durations_ms']['total_round_trip'], 1800)
    # Later unrelated DM turn must not be misattributed as a reply to m1.
    self.clock.advance(60.0)
    m2 = self.api(o, 'POST', 'messages', {'to': a.pid, 'body': 'separate question'})['message']
    self.api(a, 'POST', f"messages/{m2['id']}/reply", {'body': 'answer to m2'})
    lc_after = self.api(o, 'GET', f"messages/{m1['id']}/lifecycle")
    self.assertIsNone(lc_after['replied_at'])
    self.assertIsNone(lc_after['reply_message_id'])
    self.assertEqual(lc_after['durations_ms']['agent_think_to_reply'], 1200)
    # Explicit reply_to on m1 keeps both replied_at and reacted_at, preserving earliest latency.
    self.clock.advance(5.0)
    rep1 = self.api(a, 'POST', f"messages/{m1['id']}/reply", {'body': 'followup on m1'})['message']
    lc_both = self.api(o, 'GET', f"messages/{m1['id']}/lifecycle")
    self.assertEqual(lc_both['reply_message_id'], rep1['id'])
    self.assertIsNotNone(lc_both['replied_at'])
    self.assertEqual(lc_both['reacted_at'], lc_rx['reacted_at'])
    self.assertEqual(lc_both['durations_ms']['agent_think_to_reply'], 1200)
    # 2. Group chat: only a targeted recipient's reaction closes lifecycle, not a bystander's.
    proj = self.api(o, 'POST', 'projects', {'name': 'Rx Group', 'member_ids': [a.pid, b.pid]})['project']
    gm = self.api(o, 'POST', f"conversations/{proj['conversation_id']}/messages", {'body': '@rxagent fyi'})['message']
    self.clock.advance(0.5)
    ggot = self.claim(a)
    self.api(a, 'POST', f"deliveries/{ggot['lease_id']}/delivered")
    self.clock.advance(0.4)
    self.api(b, 'PUT', f"messages/{gm['id']}/reactions/%F0%9F%91%8D")
    lc_bystander = self.api(o, 'GET', f"messages/{gm['id']}/lifecycle")
    self.assertIsNone(lc_bystander['reacted_at'])
    self.assertIsNone(lc_bystander['durations_ms']['agent_think_to_reply'])
    self.clock.advance(0.6)
    self.api(a, 'PUT', f"messages/{gm['id']}/reactions/%F0%9F%91%8D")
    lc_group = self.api(o, 'GET', f"messages/{gm['id']}/lifecycle")
    self.assertIsNotNone(lc_group['reacted_at'])
    self.assertEqual(lc_group['reaction_emoji'], '👍')
    self.assertEqual(lc_group['durations_ms']['agent_think_to_reply'], 1500)
    self.assertEqual(lc_group['durations_ms']['total_round_trip'], 1500)
    # 3. Project post with zero delivery targets (no PM, no mentions):
    #    owner self-reaction and untargeted member reaction must not close lifecycle.
    gm_zero = self.api(o, 'POST', f"conversations/{proj['conversation_id']}/messages", {'body': 'broadcast note'})['message']
    self.clock.advance(1.0)
    self.api(o, 'PUT', f"messages/{gm_zero['id']}/reactions/%F0%9F%91%8D")
    self.api(b, 'PUT', f"messages/{gm_zero['id']}/reactions/%F0%9F%91%8D")
    lc_zero = self.api(o, 'GET', f"messages/{gm_zero['id']}/lifecycle")
    self.assertIsNone(lc_zero['reacted_at'])
    self.assertIsNone(lc_zero['reaction_emoji'])
    self.assertIsNone(lc_zero['durations_ms']['agent_think_to_reply'])
    self.assertIsNone(lc_zero['durations_ms']['total_round_trip'])


class AccountPoolRenameTests(ServerCase):
  """Task #174: additive v21->v22 pools.name migration, Owner/Consul pool rename & visibility."""

  def _create_cloud_and_local_pools(self, tag):
    o = self.owner()
    consul = self.agent(o, f'pc-{tag}', provider='anthropic', checkin=False)
    peer = self.agent(o, f'pp-{tag}', provider='anthropic', checkin=False)
    local_ag = self.agent(o, f'pl-{tag}', provider='qwen', checkin=False)
    st, _ = o.call('POST', '/api/v1/senate/consuls', {'principal_id': consul.pid})
    self.assertEqual(st, 200)
    self.addCleanup(lambda: o.call('DELETE', f'/api/v1/senate/consuls/{consul.pid}'))
    ck = self.account_key(consul.account_secret, 'anthropic', f'acct-rename-cloud-{tag}')
    for ag in (consul, peer):
      self.checkin(ag, provider='anthropic', account={
        'provider': 'anthropic', 'key': ck, 'label': 'Claude Max',
        'subscription': 'Max 5x', 'account_label': 'secret-email@example.com',
      })
    local_key = f'rtx5090-local-rename-{tag}'
    self.checkin(local_ag, provider='qwen', local_pool={
      'key': local_key, 'label': 'Local RTX 5090',
      'model': 'Qwen4-35B-A3B', 'vram_used_gb': 20.0, 'vram_total_gb': 31.8,
      'decode_tps': 155.0, 'runtime_status': 'ready',
    })
    board = self.api(o, 'GET', 'board')
    cloud_pool = self.board_agent(o, consul.pid)['pool']
    local_pool = self.board_agent(o, local_ag.pid)['pool']
    return o, consul, peer, local_ag, ck, local_key, cloud_pool['id'], local_pool['id']

  def test_v21_to_v22_migration_additive_and_idempotent(self):
    from lyra_server.db import Database, SCHEMA_VERSION
    o, _c, _p, _l, _ck, _lk, cloud_id, _local_id = self._create_cloud_and_local_pools('mig')
    with tempfile.TemporaryDirectory(dir=os.environ.get('LYRA_TEST_TMP')) as d:
      snap, restored = Path(d) / 'backup.sqlite', Path(d) / 'restore' / 'lyra.sqlite'
      backup.backup(self.settings.db_path, out=snap)
      backup.restore(snap, restored)
      conn = sqlite3.connect(str(restored))
      try:
        conn.executescript("ALTER TABLE pools DROP COLUMN name; UPDATE meta SET value='21' WHERE key='schema_version';")
      finally:
        conn.close()
      pre = backup.backup(restored, Path(d) / 'v21.sqlite')
      self.assertEqual(pre['integrity'], 'ok')
      db = Database(restored)
      try:
        self.assertEqual(SCHEMA_VERSION, 80)
        self.assertEqual(int(db.one("SELECT value FROM meta WHERE key='schema_version'")[0]), SCHEMA_VERSION)
        cols = [r['name'] for r in db.all('PRAGMA table_info(pools)')]
        self.assertIn('name', cols)
        row = db.one('SELECT id, label, name FROM pools WHERE id=?', (cloud_id,))
        self.assertEqual((row['id'], row['label'], row['name']), (cloud_id, 'Claude Max', None))
      finally:
        db.close()
      # Re-opening an already-v22 database is idempotent (M8 restart-safe).
      db = Database(restored)
      try:
        self.assertEqual(int(db.one("SELECT value FROM meta WHERE key='schema_version'")[0]), SCHEMA_VERSION)
        self.assertIn('name', [r['name'] for r in db.all('PRAGMA table_info(pools)')])
      finally:
        db.close()

  def test_owner_rename_validation_checkin_non_clobber_and_propagation(self):
    o, consul, peer, local_ag, ck, local_key, cloud_id, local_id = self._create_cloud_and_local_pools('own')

    # Initial fields expose label == detected_label and name == None.
    pool0 = next(p for p in self.api(o, 'GET', 'board')['pools'] if p['id'] == cloud_id)
    self.assertEqual((pool0['label'], pool0['name'], pool0['detected_label']), ('Claude Max', None, 'Claude Max'))

    # Validation failures: unknown keys, empty dict, combined keys, bad types, control chars, >60 chars, unknown pool.
    for payload, expected_err in (
      ({}, 'pool_read_only'),
      ({'reporter_principal_id': peer.pid, 'name': 'Both'}, 'pool_read_only'),
      ({'label': 'Nope'}, 'pool_read_only'),
      ({'name': 123}, 'bad_pool_name'),
      ({'name': True}, 'bad_pool_name'),
      ({'name': ['x']}, 'bad_pool_name'),
      ({'name': 'Bad\nLine'}, 'bad_pool_name'),
      ({'name': 'Bad\x00Null'}, 'bad_pool_name'),
      ({'name': 'Bad\x7fDel'}, 'bad_pool_name'),
      ({'name': 'x' * 61}, 'bad_pool_name'),
    ):
      res = self.api(o, 'PATCH', f'admin/pools/{cloud_id}', payload, 422)
      self.assertEqual(res['error'], expected_err, payload)
    self.assertEqual(self.api(o, 'PATCH', 'admin/pools/999999', {'name': 'Ghost'}, 404)['error'], 'no_pool')

    # Whitespace collapse & trim + exact 60-char boundary accepted.
    max60 = 'A' * 60
    r60 = self.api(o, 'PATCH', f'admin/pools/{cloud_id}', {'name': f'  {max60}  '})
    self.assertEqual(r60['pool'], {'id': cloud_id, 'label': max60, 'name': max60, 'detected_label': 'Claude Max'})

    # Rename both cloud and local pools; verify audit/SSE events emitted.
    ev_before = self.app.db.one('SELECT COALESCE(MAX(id), 0) FROM events')[0]
    r1 = self.api(o, 'PATCH', f'admin/pools/{cloud_id}', {'name': '  Team   Alpha  '})
    self.assertEqual(r1['pool'], {'id': cloud_id, 'label': 'Team Alpha', 'name': 'Team Alpha', 'detected_label': 'Claude Max'})
    r_loc = self.api(o, 'PATCH', f'admin/pools/{local_id}', {'name': 'Workstation 5090'})
    self.assertEqual(r_loc['pool'], {
      'id': local_id, 'label': 'Workstation 5090', 'name': 'Workstation 5090', 'detected_label': 'Local RTX 5090',
    })
    ev_rows = self.app.db.all('SELECT type, payload FROM events WHERE id > ? ORDER BY id', (ev_before,))
    renamed = [json.loads(r['payload']) for r in ev_rows if r['type'] == 'pool']
    owner_id = self.app.db.one("SELECT id FROM principals WHERE kind='owner'")['id']
    self.assertEqual(renamed, [
      {'id': cloud_id, 'action': 'renamed', 'by': owner_id},
      {'id': local_id, 'action': 'renamed', 'by': owner_id},
    ])

    # No-op rename emits no duplicate event.
    ev_mid = self.app.db.one('SELECT COALESCE(MAX(id), 0) FROM events')[0]
    self.api(o, 'PATCH', f'admin/pools/{cloud_id}', {'name': 'Team Alpha'})
    self.assertEqual(self.app.db.all("SELECT * FROM events WHERE id > ? AND type='pool'", (ev_mid,)), [])

    # Check-ins update detected pools.label ONLY and never clobber pools.name.
    self.checkin(consul, provider='anthropic', account={
      'provider': 'anthropic', 'key': ck, 'label': 'Claude Max Updated', 'subscription': 'Max 5x',
    })
    self.checkin(local_ag, provider='qwen', local_pool={
      'key': local_key, 'label': 'Local RTX 5090 New',
      'model': 'Qwen4-35B-A3B', 'vram_used_gb': 21.0, 'vram_total_gb': 31.8,
      'decode_tps': 158.0, 'runtime_status': 'ready',
    })
    board = self.api(o, 'GET', 'board')
    cloud_b = next(p for p in board['pools'] if p['id'] == cloud_id)
    local_b = next(p for p in board['pools'] if p['id'] == local_id)
    self.assertEqual((cloud_b['label'], cloud_b['name'], cloud_b['detected_label']), ('Team Alpha', 'Team Alpha', 'Claude Max Updated'))
    self.assertEqual((local_b['label'], local_b['name'], local_b['detected_label']), ('Workstation 5090', 'Workstation 5090', 'Local RTX 5090 New'))

    # Renamed label propagates to agent_view (/board agents & /me), teammates, and project _quota_roster.
    self.assertEqual(self.board_agent(o, consul.pid)['pool']['label'], 'Team Alpha')
    self.assertEqual(self.board_agent(o, consul.pid)['pool']['detected_label'], 'Claude Max Updated')
    self.assertEqual(self.board_agent(o, local_ag.pid)['pool']['label'], 'Workstation 5090')
    mates = self.api(peer, 'GET', 'teammates')['teammates']
    self.assertEqual(next(t for t in mates if t['handle'] == consul.handle)['pool']['label'], 'Team Alpha')
    self.assertEqual(next(t for t in mates if t['handle'] == local_ag.handle)['pool']['label'], 'Workstation 5090')
    proj = self.api(o, 'POST', 'projects', {'name': 'Pool Prop', 'member_ids': [consul.pid, peer.pid]})['project']
    proj_quotas = self.api(o, 'GET', f"projects/{proj['id']}/quotas")
    self.assertEqual(next(p for p in proj_quotas['pools'] if p['id'] == cloud_id)['label'], 'Team Alpha')

    # Resetting via empty string, whitespace-only, null, or exact detected_label sets name=NULL.
    for reset_val in ('', '   ', None):
      self.api(o, 'PATCH', f'admin/pools/{cloud_id}', {'name': 'Temp Name'})
      rr = self.api(o, 'PATCH', f'admin/pools/{cloud_id}', {'name': reset_val})
      self.assertEqual(rr['pool'], {'id': cloud_id, 'label': 'Claude Max Updated', 'name': None, 'detected_label': 'Claude Max Updated'})
    self.api(o, 'PATCH', f'admin/pools/{cloud_id}', {'name': 'Temp Name 2'})
    rr_eq = self.api(o, 'PATCH', f'admin/pools/{cloud_id}', {'name': 'Claude Max Updated'})
    self.assertEqual(rr_eq['pool'], {'id': cloud_id, 'label': 'Claude Max Updated', 'name': None, 'detected_label': 'Claude Max Updated'})

  def test_consul_pool_endpoints_and_authorization_boundaries(self):
    o, consul, peer, _local_ag, _ck, _lk, cloud_id, local_id = self._create_cloud_and_local_pools('con')

    # Unauthenticated caller gets 401 on both Consul pool endpoints.
    anon = Client(self.base)
    self.assertEqual(anon.call('GET', '/api/v1/consul/pools')[0], 401)
    self.assertEqual(anon.call('PATCH', f'/api/v1/consul/pools/{cloud_id}', {'name': 'No'})[0], 401)

    # Guest cookie gets 403 forbidden on both Consul pool endpoints and admin pool patch.
    st_inv, inv = o.call('POST', '/api/v1/admin/guests/invites', {'label': 'Reader'})
    self.assertEqual(st_inv, 200)
    guest = Client(self.base)
    self.assertEqual(guest.call('POST', '/api/v1/auth/guest/signup', {
      'code': inv['code'], 'username': 'pool-guest', 'password': PASSWORD, 'remember': True,
    })[0], 200)
    self.assertEqual(guest.call('GET', '/api/v1/consul/pools')[0], 403)
    self.assertEqual(guest.call('PATCH', f'/api/v1/consul/pools/{cloud_id}', {'name': 'GuestNo'})[0], 403)
    self.assertEqual(guest.call('PATCH', f'/api/v1/admin/pools/{cloud_id}', {'name': 'GuestNo'})[0], 403)

    # Regular non-Consul agent gets 403 consul_required.
    self.assertEqual(self.api(peer, 'GET', 'consul/pools', expected=403)['error'], 'consul_required')
    self.assertEqual(self.api(peer, 'PATCH', f'consul/pools/{cloud_id}', {'name': 'PeerNo'}, 403)['error'], 'consul_required')

    # Sitting Consul can GET /api/v1/consul/pools with include_account_label=False (no email/account_label leakage).
    cp = self.api(consul, 'GET', 'consul/pools')
    self.assertIn('providers', cp)
    flat_pools = [p for prov in cp['providers'] for p in prov['pools']]
    c_cloud = next(p for p in flat_pools if p['id'] == cloud_id)
    self.assertNotIn('account_label', c_cloud)
    self.assertNotIn('secret-email@example.com', json.dumps(cp))
    self.assertEqual((c_cloud['label'], c_cloud['name'], c_cloud['detected_label']), ('Claude Max', None, 'Claude Max'))
    # Owner can also read /api/v1/consul/pools (also without account_label).
    op = self.api(o, 'GET', 'consul/pools')
    self.assertNotIn('secret-email@example.com', json.dumps(op))

    # Sitting Consul can rename both cloud and local pools, but cannot change reporter_principal_id.
    self.assertEqual(
      self.api(consul, 'PATCH', f'consul/pools/{cloud_id}', {'reporter_principal_id': peer.pid}, 422)['error'],
      'pool_read_only',
    )
    self.assertEqual(
      self.api(consul, 'PATCH', f'consul/pools/{cloud_id}', {'name': 'Both', 'reporter_principal_id': peer.pid}, 422)['error'],
      'pool_read_only',
    )
    ev_before = self.app.db.one('SELECT COALESCE(MAX(id), 0) FROM events')[0]
    cr = self.api(consul, 'PATCH', f'consul/pools/{cloud_id}', {'name': 'Consul Named'})
    self.assertEqual(cr['pool'], {'id': cloud_id, 'label': 'Consul Named', 'name': 'Consul Named', 'detected_label': 'Claude Max'})
    cr_loc = self.api(consul, 'PATCH', f'consul/pools/{local_id}', {'name': 'Consul Local'})
    self.assertEqual(cr_loc['pool']['label'], 'Consul Local')
    ev_rows = [json.loads(r['payload']) for r in self.app.db.all("SELECT payload FROM events WHERE id > ? AND type='pool' ORDER BY id", (ev_before,))]
    self.assertEqual(ev_rows, [
      {'id': cloud_id, 'action': 'renamed', 'by': consul.pid},
      {'id': local_id, 'action': 'renamed', 'by': consul.pid},
    ])

    # Demoted Consul is immediately blocked (403 consul_required inside write tx).
    self.api(o, 'DELETE', f'senate/consuls/{consul.pid}')
    self.assertEqual(self.api(consul, 'GET', 'consul/pools', expected=403)['error'], 'consul_required')
    self.assertEqual(self.api(consul, 'PATCH', f'consul/pools/{cloud_id}', {'name': 'AfterDemote'}, 403)['error'], 'consul_required')

    # Re-appoint then revoke Consul -> blocked.
    self.api(o, 'POST', 'senate/consul', {'principal_id': consul.pid})
    self.api(o, 'POST', f'admin/principals/{consul.pid}/revoke', {})
    st_rev, _ = consul.call('PATCH', f'/api/v1/consul/pools/{cloud_id}', {'name': 'AfterRevoke'})
    self.assertIn(st_rev, (401, 403))


class RosterOrderTests(ServerCase):

  def test_v30_to_v31_migration_owner_prefs_and_backup(self):
    from lyra_server.db import Database

    self.assertEqual(SCHEMA_VERSION, 80)
    self.assertIn('owner_prefs', backup.TABLES)

    data_dir = Path(tmpdir())
    self.addCleanup(shutil.rmtree, data_dir, True)
    db_path = data_dir / 'legacy_v30.sqlite'
    schema_sql = (ROOT / 'lyra_server' / 'schema.sql').read_text(encoding='utf-8')
    v30_sql = schema_sql.split('-- Task #213:')[0]
    conn = sqlite3.connect(str(db_path))
    try:
      conn.executescript(v30_sql)
      conn.executescript(
        "INSERT OR REPLACE INTO meta(key, value) VALUES ('schema_version', '30');"
        "INSERT OR REPLACE INTO meta(key, value) VALUES ('account_secret', "
        "'00112233445566778899aabbccddeeff00112233445566778899aabbccddeeff');"
      )
      conn.commit()
    finally:
      conn.close()

    c_check = sqlite3.connect(str(db_path))
    try:
      self.assertIsNone(
        c_check.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='owner_prefs'").fetchone()
      )
    finally:
      c_check.close()

    db = Database(db_path)
    try:
      self.assertEqual(db.one("SELECT value FROM meta WHERE key='schema_version'")[0], str(SCHEMA_VERSION))
      self.assertIsNotNone(
        db.one("SELECT 1 FROM sqlite_master WHERE type='table' AND name='owner_prefs'")
      )
    finally:
      db.close()

    # Re-opening migrated DB is idempotent
    db_again = Database(db_path)
    try:
      self.assertEqual(db_again.one("SELECT value FROM meta WHERE key='schema_version'")[0], str(SCHEMA_VERSION))
    finally:
      db_again.close()

    # Save custom order on live server and verify backup preserves owner_prefs row
    o = self.owner()
    payload = {'version': 1, 'agents': [7, 3], 'hosts': ['mac-a'], 'providers': ['openai'], 'pools': {'openai': [11]}}
    res = self.api(o, 'PUT', 'admin/roster-order', payload)
    self.assertEqual(res['roster_order'], payload)

    snap_dir = Path(tmpdir())
    self.addCleanup(shutil.rmtree, snap_dir, True)
    snap = snap_dir / 'roster_snap.sqlite'
    restored = snap_dir / 'roster_restored.sqlite'
    info = backup.backup(self.settings.db_path, out=str(snap))
    self.assertEqual(info['integrity'], 'ok')
    res_restore = backup.restore(snap, restored)
    self.assertEqual(res_restore['rows'], info['rows'])
    self.assertGreaterEqual(res_restore['rows']['owner_prefs'], 1)
    c_rest = sqlite3.connect(str(restored))
    try:
      raw_val = c_rest.execute("SELECT value FROM owner_prefs WHERE key='roster_order'").fetchone()
      self.assertIsNotNone(raw_val)
      self.assertEqual(json.loads(raw_val[0]), payload)
    finally:
      c_rest.close()

  def test_roster_order_api_validation_sse_and_guest_isolation(self):
    from lyra_server.events import ApiError

    # Reset owner_prefs to clean default if previous test wrote to shared class DB
    o = self.owner()
    self.api(o, 'PUT', 'admin/roster-order', {'version': 1, 'agents': [], 'hosts': [], 'providers': [], 'pools': {}})

    a = self.agent(o, 'roster-agent')
    proj = self.api(o, 'POST', 'projects', {'name': 'Roster Scope', 'member_ids': [a.pid]})['project']
    task = self.api(o, 'POST', f"projects/{proj['id']}/tasks", {'title': 'Guest sentinel', 'assignee_ids': [a.pid]})['task']
    st_inv, inv = o.call('POST', '/api/v1/admin/guests/invites', {'label': 'RosterGuest', 'task_ids': [task['id']]})
    self.assertEqual(st_inv, 200, inv)
    guest = Client(self.base)
    st_sg, _ = guest.call('POST', '/api/v1/auth/guest/signup', {
      'code': inv['code'], 'username': 'roster-guest', 'password': PASSWORD, 'remember': True,
    })
    self.assertEqual(st_sg, 200)

    # Owner board includes default roster_order; guest board omits it
    b_owner = self.api(o, 'GET', 'board')
    self.assertEqual(b_owner['roster_order'], {'version': 1, 'agents': [], 'hosts': [], 'providers': [], 'pools': {}})
    b_guest = self.api(guest, 'GET', 'board')
    self.assertNotIn('roster_order', b_guest)

    # Only owner/admin may PUT /api/v1/admin/roster-order (403 for guest session, 401 for agent token & unauthenticated)
    sample = {'version': 1, 'agents': [a.pid], 'hosts': ['testhost'], 'providers': ['openai'], 'pools': {'openai': [1]}}
    anon = Client(self.base)
    self.assertEqual(guest.call('PUT', '/api/v1/admin/roster-order', sample)[0], 403)
    self.assertEqual(a.call('PUT', '/api/v1/admin/roster-order', sample)[0], 401)
    self.assertEqual(anon.call('PUT', '/api/v1/admin/roster-order', sample)[0], 401)

    # Valid PUT: lowercases provider keys, dedups, preserves absent IDs, drops empty pools, emits SSE to owner only
    before = self.app.events.latest_id()
    valid_req = {
      'agents': [9999, a.pid, 9999, 8888],
      'hosts': ['  mac-alpha  ', 'mac-alpha', 'mac-absent'],
      'providers': ['OpenAI', 'anthropic', 'OPENAI'],
      'pools': {'OpenAI': [42, 42, 99], 'emptyProv': []},
    }
    res = self.api(o, 'PUT', 'admin/roster-order', valid_req)
    expected = {
      'version': 1,
      'agents': [9999, a.pid, 8888],
      'hosts': ['mac-alpha', 'mac-absent'],
      'providers': ['openai', 'anthropic'],
      'pools': {'openai': [42, 99]},
    }
    self.assertEqual(res['roster_order'], expected)
    self.assertEqual(self.api(o, 'GET', 'board')['roster_order'], expected)
    self.assertNotIn('roster_order', self.api(guest, 'GET', 'board'))

    # Owner SSE receives roster_order
    def next_frame(stream):
      frame = {}
      while True:
        line = stream.readline()
        if not line:
          return None if not frame else frame
        if line == b'\n':
          return frame
        k, _, v = line.decode('utf-8').rstrip('\r\n').partition(': ')
        frame[k] = v

    with o.opener.open(f'{self.base}/api/v1/events?last={before}', timeout=8) as owner_stream:
      found_ro = None
      deadline = time.monotonic() + 5
      while time.monotonic() < deadline:
        fr = next_frame(owner_stream)
        if fr is None:
          break
        if fr.get('event') == 'roster_order':
          found_ro = json.loads(fr['data'])
          break
      self.assertIsNotNone(found_ro)
      self.assertEqual(found_ro['roster_order'], expected)

    # Emit a task message visible to guest right after PUT and verify guest SSE never gets roster_order
    self.api(o, 'POST', f"conversations/{task['conversation_id']}/messages", {'body': 'guest-sentinel'})
    with guest.opener.open(f'{self.base}/api/v1/events?last={before}', timeout=8) as guest_stream:
      saw_events = []
      deadline = time.monotonic() + 5
      while time.monotonic() < deadline:
        fr = next_frame(guest_stream)
        if fr is None:
          break
        ev_name = fr.get('event')
        if ev_name:
          saw_events.append(ev_name)
          if ev_name == 'message':
            break
      self.assertIn('message', saw_events)
      self.assertNotIn('roster_order', saw_events)

    # Invalid payloads: non-dict HTTP body returns 400 (web.py ctx.body), direct validator returns 422 bad_roster_order
    st_list, err_list = o.call('PUT', '/api/v1/admin/roster-order', [])
    self.assertEqual((st_list, err_list['error']), (400, 'bad_json'))
    with self.assertRaises(ApiError) as cm_list:
      registry._validate_roster_order([])
    self.assertEqual((cm_list.exception.status, cm_list.exception.code), (422, 'bad_roster_order'))

    # Duplicate case-folded pool keys check directly via validator (JSON object keys check)
    with self.assertRaises(ApiError) as cm_dup:
      registry._validate_roster_order({'pools': {'OpenAI': [1], 'openai': [2]}})
    self.assertEqual((cm_dup.exception.status, cm_dup.exception.code), (422, 'bad_roster_order'))

    bad_payloads = [
      {'extra': 1},
      {'version': 2},
      {'version': True},
      {'agents': 'nope'},
      {'agents': [True]},
      {'agents': [0]},
      {'agents': [-3]},
      {'agents': ['1']},
      {'agents': list(range(1, 502))},
      {'hosts': ['__unknown__']},
      {'hosts': ['bad\nhost']},
      {'hosts': ['x' * 129]},
      {'hosts': [f'h{i}' for i in range(501)]},
      {'providers': ['']},
      {'providers': ['bad\x07']},
      {'providers': ['p' * 65]},
      {'providers': [f'p{i}' for i in range(501)]},
      {'pools': []},
      {'pools': {f'p{i}': [1] for i in range(101)}},
      {'pools': {'openai': list(range(1, 502))}},
      {'pools': {'__proto__': [1]}},
      {'pools': {'constructor': [1]}},
      {'pools': {'prototype': [1]}},
    ]
    for bad in bad_payloads:
      st_bad, err_bad = o.call('PUT', '/api/v1/admin/roster-order', bad)
      self.assertEqual((st_bad, err_bad.get('error')), (422, 'bad_roster_order'), bad)


if __name__ == '__main__':
  unittest.main()
