"""Task #262 Batch A: fast-CI run reports, reporter tokens, the compact task summary and guest isolation."""
import json
import shutil
import sqlite3
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

TESTS_DIR = Path(__file__).resolve().parent
ROOT = TESTS_DIR.parent
if str(TESTS_DIR) not in sys.path:
  sys.path.insert(0, str(TESTS_DIR))

from lyra_server import backup, ci  # noqa: E402
from lyra_server.db import SCHEMA_VERSION, Database  # noqa: E402
from lyra_server.snapshots import TASK_FIELDS  # noqa: E402
from test_guest_stream import CountingLock, SignedIn  # noqa: E402  (helpers only; their tests are not collected here)
from test_server import Client, PASSWORD, ServerCase, tmpdir  # noqa: E402

COMMIT, TREE, BASE = 'a' * 40, 'b' * 40, 'c' * 40


def keys_named(obj, name, path=''):
  found = []
  if isinstance(obj, dict):
    for k, v in obj.items():
      if k == name:
        found.append(path + '/' + k)
      found.extend(keys_named(v, name, path + '/' + str(k)))
  elif isinstance(obj, list):
    for i, v in enumerate(obj):
      found.extend(keys_named(v, name, f'{path}[{i}]'))
  return found


class CiBase(ServerCase):
  def setUp(self):
    self.app.throttle.clear('ci-token-ip:127.0.0.1')
    self.app.throttle.clear('ip:127.0.0.1')
    self.app.throttle.clear('guest-code-ip:127.0.0.1')
    self.app.throttle.clear('guest-ip:127.0.0.1')
    self.o = self.owner()
    cls = type(self)
    if not hasattr(cls, 'dev'):
      cls.dev, cls.other = self.agent(self.o, 'cidev'), self.agent(self.o, 'ciother')
    tag = len(self.app.db.all('SELECT id FROM projects'))
    self.project = self.api(self.o, 'POST', 'projects', {'name': f'CI {tag}', 'member_ids': [self.dev.pid]})['project']
    self.hidden = self.api(self.o, 'POST', 'projects', {'name': f'CI hidden {tag}', 'member_ids': [self.other.pid]})['project']
    self.task = self.api(self.o, 'POST', f"projects/{self.project['id']}/tasks",
                         {'title': 'Software task', 'assignee_ids': [self.dev.pid]})['task']
    self.plain = self.api(self.o, 'POST', f"projects/{self.project['id']}/tasks",
                          {'title': 'Not software', 'assignee_ids': [self.dev.pid]})['task']
    self.foreign = self.api(self.o, 'POST', f"projects/{self.hidden['id']}/tasks",
                            {'title': 'Elsewhere', 'assignee_ids': [self.other.pid]})['task']
    self.reporter, self.token = self.make_reporter(self.project['id'])
    self.runner = Client(self.base, origin=None)
    self.runner.token = self.token

  def make_reporter(self, project_id, name='fast-ci'):
    out = self.api(self.o, 'POST', 'admin/ci/reporters', {'name': name, 'project_id': project_id}, expected=201)
    return out['reporter'], out['token']

  def report(self, client=None, expected=201, **fields):
    body = {'branch': 'main', 'commit_sha': COMMIT, 'tree_sha': TREE, 'base_main_sha': BASE, 'state': 'passed',
            'checks': [{'name': 'diff check', 'state': 'passed', 'duration_ms': 12}], **fields}
    body = {k: v for k, v in body.items() if v is not None}
    status, out = (client or self.runner).call('POST', '/api/v1/ci/runs', body)
    self.assertEqual(status, expected, out)
    return out

  _guests = 0

  def guest(self, name, **grants):
    CiBase._guests += 1
    name = f'{name}-{CiBase._guests}'
    self.app.throttle.clear('guest-code-ip:127.0.0.1')
    self.app.throttle.clear('guest-ip:127.0.0.1')
    code = self.api(self.o, 'POST', 'admin/guests/invites', {'label': name, **grants})['code']
    client = Client(self.base)
    data = self.api(client, 'POST', 'auth/guest/signup', {'code': code, 'username': name, 'password': PASSWORD})
    client.gid = data['user']['principal_id']
    return client

  def counts(self):
    return tuple(self.app.db.one(f'SELECT COUNT(*) FROM {t}')[0] for t in ('messages', 'message_deliveries', 'delivery_attempts'))


class CiSchemaTests(unittest.TestCase):
  def test_v36_database_migrates_to_37_and_is_idempotent(self):
    self.assertEqual(SCHEMA_VERSION, 37)
    for table in ('ci_reporters', 'ci_runs'):
      self.assertIn(table, backup.TABLES)
    data_dir = Path(tmpdir())
    self.addCleanup(shutil.rmtree, data_dir, True)
    path = data_dir / 'lyra.sqlite'
    Database(path).close()
    conn = sqlite3.connect(str(path))
    conn.executescript("DROP TABLE ci_runs; DROP TABLE ci_reporters; "
                       "UPDATE meta SET value='36' WHERE key='schema_version';")
    conn.commit()
    conn.close()
    db = Database(path)
    try:
      self.assertEqual(db.one("SELECT value FROM meta WHERE key='schema_version'")[0], '37')
      reporter_cols = [r[1] for r in db.conn.execute('PRAGMA table_info(ci_reporters)')]
      run_cols = [r[1] for r in db.conn.execute('PRAGMA table_info(ci_runs)')]
      self.assertEqual(reporter_cols, ['id', 'name', 'project_id', 'token_hash', 'created_at', 'revoked_at', 'last_used_at'])
      self.assertEqual(run_cols, ['id', 'reporter_id', 'project_id', 'branch', 'commit_sha', 'tree_sha', 'base_main_sha',
                                  'task_id', 'state', 'checks_json', 'cold_gzip_bytes', 'audit_findings', 'tier0_eligible',
                                  'started_at', 'finished_at', 'created_at', 'updated_at'])
      indexes = {r[1] for r in db.conn.execute("PRAGMA index_list('ci_runs')")}
      self.assertTrue({'idx_ci_runs_task', 'idx_ci_runs_branch'} <= indexes)
      db._migrate_v37()                       # running it again changes nothing and does not fail
      self.assertEqual(db.one("SELECT value FROM meta WHERE key='schema_version'")[0], '37')
    finally:
      db.close()
    Database(path).close()                    # reopening a v37 database is a no-op

  def test_fresh_database_has_the_tables_and_task_fields_list_ci(self):
    data_dir = Path(tmpdir())
    self.addCleanup(shutil.rmtree, data_dir, True)
    db = Database(data_dir / 'fresh.sqlite')
    try:
      self.assertEqual(db.one("SELECT value FROM meta WHERE key='schema_version'")[0], '37')
      for table in ('ci_reporters', 'ci_runs'):
        self.assertIsNotNone(db.one("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)))
    finally:
      db.close()
    self.assertIn('ci', TASK_FIELDS)


class CiScrubTests(unittest.TestCase):
  def test_secrets_paths_and_private_addresses_are_scrubbed(self):
    secrets = ['gh' + 'p_' + 'A1b2C3d4E5f6G7h8I9j0', 'sk-' + 'proj-abcdefghijklmnop', 'AKIA' + 'ABCDEFGHIJKLMNOP',
               'Bearer ' + 'abcdefghijklmnop1234', 'lyra_' + 'ci_' + 'abcdefghijklmnopqrstuv',
               'eyJ' + 'hbGciOiJIUzI1NiJ9.' + 'eyJzdWIiOiIxMjM0NTY3ODkwIn0.' + 'abcdefghijklmnop12']
    text = '\n'.join([
      'FAIL server/tests/test_x.py:12 AssertionError',
      'File "/Users/' + 'someone/work/lyra/server/x.py", line 3', 'cwd=/home/' + 'runner/build/job-9',
      'C:\\Users\\' + 'someone\\proj\\x.py', 'tmp /private/var/' + 'folders/zz/T/lyra-probe',
      'connect to 192.168.' + '1.20:8080 and 10.0.' + '0.7 and 172.16.' + '4.4, loopback 127.0.' + '0.1',
      'mail dev@' + 'example.com host build-box.' + 'local', 'token=' + 'hunter2hunter2', 'password: "' + 'p@ss word"',
      '-----BEGIN ' + 'PRIVATE KEY-----\nMIIBVQIBADANBgkq\n-----END ' + 'PRIVATE KEY-----',
    ] + secrets)
    out = ci.scrub_text(text)
    for leaked in secrets + ['/Users/' + 'someone', '/home/' + 'runner', 'C:\\Users\\', '/private/var', '192.168.' + '1.20',
                             '10.0.' + '0.7', '172.16.' + '4.4', '127.0.' + '0.1', 'dev@' + 'example.com', 'build-box',
                             'hunter2', 'p@ss word', 'MIIBVQ']:
      self.assertNotIn(leaked, out)
    self.assertIn('server/tests/test_x.py:12 AssertionError', out)      # relative paths and the failure stay readable
    self.assertIn('<path>', out)
    self.assertIn('<private ip>', out)

  def test_every_kind_of_local_path_is_removed(self):
    home, user = '/Users/' + 'jane', 'jane'
    cases = {
      'windows with spaces': ('C:\\Program Files\\Git\\bin\\bash.exe', ['Program Files', 'bash.exe']),
      'windows spaces and parentheses': ('C:\\Program Files (x86)\\Git\\bin\\bash.exe ok', ['Program', 'bash.exe']),
      'windows forward slashes': ('c:/Program Files/Git/bin/bash.exe not found', ['Program', 'bash.exe']),
      'windows user dir': ('C:/Users/' + user + '/proj/x.py:12', [user, 'proj']),
      'windows escaped backslashes': ('C:\\\\Users\\\\' + user + '\\\\x.py', [user, 'x.py']),
      'file url': ('file:///' + home.lstrip('/') + '/x.py', [user, 'x.py']),
      'file url with drive': ('file:///C:/Users/' + user + '/x.py', [user, 'x.py']),
      'file url with host': ('file://build-box/share/x.log', ['build-box', 'share']),
      'unc': ('\\\\build-host\\share\\job\\x.log)', ['build-host', 'share']),
      'unc forward slashes': ('//build-host/share/x.log', ['build-host', 'share']),
      'path list': ('PATH=/usr/bin:/home/' + 'runner/.local/bin:/opt/' + 'tool/bin', ['runner', 'tool', '/usr']),
      'tilde': ('~/' + 'work/x and ~' + 'alice/work/y', ['work', 'alice']),
      'home variables': ('$HOME/work/x %USERPROFILE%\\work\\x $env:USERPROFILE\\x', ['work']),
      'posix with spaces': (home + '/Jane Doe/My Project/x.py failed', ['Jane', 'Project', 'x.py']),
      'quoted and bracketed': ('cwd="' + home + '/p/x" (see ' + home + '/p/y.py)', [user, 'p/x', 'y.py']),
      'private tmp': ('at /tmp/' + 'job-9/out.log: missing', ['job-9', 'out.log']),
    }
    for label, (text, gone) in cases.items():
      with self.subTest(label):
        out = ci.scrub_text(text)
        for leaked in gone:
          self.assertNotIn(leaked, out, (text, out))
        self.assertIn('<path>', out)
    # What the failure still says survives around a removed path.
    self.assertEqual(ci.scrub_text('c:/Program Files/Git/bin/bash.exe not found'), '<path> not found')
    self.assertEqual(ci.scrub_text('(see ' + home + '/p/y.py)'), '(see <path>)')
    self.assertEqual(ci.scrub_text('at ' + home + '/Jane Doe/x.py: boom'), 'at <path>: boom')

  def test_urls_relative_paths_and_plain_text_with_slashes_survive(self):
    for text in ('https://github.com/a/b/commit/abc?x=1', 'see https://example.org/docs/page.html.',
                 'server/lyra_server/x.py:12', 'a/b and/or 12/15 passed, 3 / 4', 'x.py:3:7 error', 'see docs/API.md#ci',
                 'HEAD~1..HEAD ' + 'f' * 40, 'port 8080/tcp', 'ratio 1/2/3', 'git diff --check: trailing whitespace'):
      with self.subTest(text):
        self.assertEqual(ci.scrub_text(text), text)

  def test_scrubbing_stays_fast_on_hostile_text(self):
    started = time.monotonic()
    for hostile in ('/a b c/' * 1500, 'C:\\ x ' * 1500, 'x/' * 4000, ' ' * 9000 + '/' + 'w ' * 3000, '\\\\' * 3000):
      ci.scrub_text(hostile)
    self.assertLess(time.monotonic() - started, 2.0)

  def test_commit_shas_urls_and_ordinary_numbers_survive(self):
    text = 'checked ' + 'f' * 40 + ' at https://github.com/x/y/commit/abc123 in 12.5s, 3 of 11 checks, port 8080'
    self.assertEqual(ci.scrub_text(text), text)

  def test_text_is_bounded_and_printable(self):
    out = ci.scrub_text('x' * 10_000 + '\x00\x07')
    self.assertLessEqual(len(out), ci.MAX_EXCERPT)
    self.assertTrue(out.endswith('…'))
    self.assertEqual(ci.scrub_text('a\x00b\x1bc'), 'abc')
    self.assertEqual(ci.scrub_text(None), '')


class CiReporterAuthTests(CiBase):
  def test_reporter_lifecycle_token_shown_once_and_revocation_is_immediate(self):
    out = self.api(self.o, 'POST', 'admin/ci/reporters', {'name': 'second', 'project_id': self.project['id']}, expected=201)
    self.assertTrue(out['token'].startswith('lyra_ci_'))
    self.assertEqual(set(out['reporter']), {'id', 'name', 'project_id', 'created_at', 'revoked_at', 'last_used_at'})
    row = self.app.db.one('SELECT * FROM ci_reporters WHERE id=?', (out['reporter']['id'],))
    self.assertNotEqual(row['token_hash'], out['token'])
    self.assertEqual(len(row['token_hash']), 64)
    listed = self.api(self.o, 'GET', 'admin/ci/reporters')['reporters']
    self.assertNotIn(out['token'], json.dumps(listed))
    self.assertFalse(any('token' in r for r in listed))
    runner = Client(self.base, origin=None)
    runner.token = out['token']
    self.report(runner)
    self.assertIsNotNone(self.app.db.one('SELECT last_used_at FROM ci_reporters WHERE id=?', (out['reporter']['id'],))[0])
    revoked = self.api(self.o, 'POST', f"admin/ci/reporters/{out['reporter']['id']}/revoke")['reporter']
    self.assertIsNotNone(revoked['revoked_at'])
    self.report(runner, expected=401)
    self.assertEqual(self.api(self.o, 'POST', f"admin/ci/reporters/{out['reporter']['id']}/revoke")['reporter']['revoked_at'],
                     revoked['revoked_at'])                      # revoking twice changes nothing
    self.api(self.o, 'POST', 'admin/ci/reporters/99999/revoke', expected=404)

  def reporter_routes(self):
    """(label, method, path, payload) for the three management routes, aimed at an existing reporter."""
    return (('create', 'POST', 'admin/ci/reporters', {'name': 'probe', 'project_id': self.project['id']}),
            ('list', 'GET', 'admin/ci/reporters', None),
            ('revoke', 'POST', f"admin/ci/reporters/{self.reporter['id']}/revoke", {}))

  def seated(self, handle, role):
    """An agent whose role is set directly, undone afterwards (the server is shared by the tests of this class)."""
    agent = self.agent(self.o, handle)
    with self.app.db.tx() as c:
      c.execute('UPDATE principals SET role=? WHERE id=?', (role, agent.pid))
    self.addCleanup(self.unseat, agent)
    return agent

  def unseat(self, agent):
    with self.app.db.tx() as c:
      c.execute("UPDATE principals SET role='member' WHERE id=?", (agent.pid,))

  def test_management_is_for_the_owner_and_a_sitting_consul_only(self):
    consul = self.seated('ci-mgmt-consul', 'consul')
    senator = self.seated('ci-mgmt-senator', 'senator')
    guest = self.guest('ci-mgmt-guest')
    nobody = Client(self.base)
    reporter_token = Client(self.base, origin=None)
    reporter_token.token = self.token
    allowed = {'create': 201, 'list': 200, 'revoke': 200}
    for who, name in ((self.o, 'owner'), (consul, 'consul')):
      for label, method, path, payload in self.reporter_routes():
        if label == 'revoke':                                  # revoke a fresh one, so the shared reporter keeps working
          path = f"admin/ci/reporters/{self.make_reporter(self.project['id'], 'to-revoke')[0]['id']}/revoke"
        out = self.api(who, method, path, payload, expected=allowed[label])
        if label == 'revoke':
          self.assertIsNotNone(out['reporter']['revoked_at'], name)
    for who, name, status in ((senator, 'senator', 403), (self.dev, 'plain agent', 403), (guest, 'guest', 403),
                              (nobody, 'signed out', 401), (reporter_token, 'reporter token', 401)):
      for label, method, path, payload in self.reporter_routes():
        with self.subTest(who=name, route=label):
          self.api(who, method, path, payload, expected=status)
    self.app.throttle.clear('ci-token-ip:127.0.0.1')
    self.assertIsNone(self.app.db.one('SELECT revoked_at FROM ci_reporters WHERE id=?', (self.reporter['id'],))[0],
                      'nothing refused above touched the shared reporter')
    self.assertEqual(self.app.db.one("SELECT COUNT(*) FROM ci_reporters WHERE name='probe'")[0], 2,
                     'only the Owner and the Consul created a reporter')
    # Validation and unknown ids behave the same for a Consul as for the Owner.
    for who in (self.o, consul):
      self.api(who, 'POST', 'admin/ci/reporters', {'name': '', 'project_id': self.project['id']}, expected=422)
      self.api(who, 'POST', 'admin/ci/reporters', {'name': 'x', 'project_id': 'one'}, expected=422)
      self.api(who, 'POST', 'admin/ci/reporters', {'name': 'x', 'project_id': 99999}, expected=404)
      self.api(who, 'POST', 'admin/ci/reporters/99999/revoke', expected=404)
    self.assertEqual(len(self.api(self.o, 'GET', 'admin/ci/reporters')['reporters']),
                     self.app.db.one('SELECT COUNT(*) FROM ci_reporters')[0])

  def test_a_consul_who_is_no_longer_admitted_is_refused(self):
    consul = self.seated('ci-mgmt-gone', 'consul')
    self.api(consul, 'GET', 'admin/ci/reporters')
    self.app.revoke(consul.pid)                                              # the Consul's seat is revoked
    self.api(consul, 'GET', 'admin/ci/reporters', expected=401)              # the token no longer authenticates at all
    gone = self.app.db.one('SELECT * FROM principals WHERE id=?', (consul.pid,))
    self.assertNotEqual(gone['status'], 'admitted')
    # And the guard itself, with the principal row in hand (the window between authenticating and acting).
    for call in (lambda: self.app.ci_reporter_create(gone, False, 'late', self.project['id']), lambda: self.app.ci_reporters(gone, False),
                 lambda: self.app.ci_reporter_revoke(gone, False, self.reporter['id'])):
      with self.assertRaises(ci.ApiError) as ctx:
        call()
      self.assertEqual((ctx.exception.status, ctx.exception.code), (403, 'consul_required'))
    self.assertEqual(self.app.db.one("SELECT COUNT(*) FROM ci_reporters WHERE name='late'")[0], 0)

  def test_a_token_a_consul_minted_works_for_reports_and_the_owner_can_see_and_revoke_it(self):
    consul = self.seated('ci-mgmt-minter', 'consul')
    out = self.api(consul, 'POST', 'admin/ci/reporters', {'name': 'minted by a consul', 'project_id': self.project['id']}, expected=201)
    self.assertTrue(out['token'].startswith('lyra_ci_'))
    self.assertEqual(set(out['reporter']), {'id', 'name', 'project_id', 'created_at', 'revoked_at', 'last_used_at'})
    runner = Client(self.base, origin=None)
    runner.token = out['token']
    self.report(runner)
    listed = self.api(consul, 'GET', 'admin/ci/reporters')['reporters']
    self.assertIn(out['reporter']['id'], [r['id'] for r in listed])
    self.assertNotIn(out['token'], json.dumps(listed))
    self.assertIn(out['reporter']['id'], [r['id'] for r in self.api(self.o, 'GET', 'admin/ci/reporters')['reporters']])
    self.api(self.o, 'POST', f"admin/ci/reporters/{out['reporter']['id']}/revoke")
    self.report(runner, expected=401)
    self.assertIsNone(self.api(consul, 'GET', 'admin/ci/reporters')['reporters'][0].get('token'))

  def test_only_an_active_reporter_token_can_report(self):
    for token in (None, '', 'lyra_ci_' + 'x' * 40, 'not-a-token', 'Bearer'):
      bad = Client(self.base, origin=None)
      bad.token = token
      self.report(bad, expected=401)
    self.app.throttle.clear('ci-token-ip:127.0.0.1')
    runs_before = self.app.db.one('SELECT COUNT(*) FROM ci_runs')[0]
    self.report(Client(self.base), expected=401)                          # the owner's cookie is not a reporter
    self.report(self.owner(), expected=401)
    self.report(self.dev, expected=401)                                   # nor is an agent's credential
    self.assertEqual(self.app.db.one('SELECT COUNT(*) FROM ci_runs')[0], runs_before)
    self.report(self.runner)

  def test_a_reporter_token_opens_no_other_route(self):
    self.report(self.runner)
    for method, path, body in (('GET', '/api/v1/me', None), ('GET', '/api/v1/ci/runs', None),
                               ('GET', '/api/v1/board', None), ('POST', '/api/v1/checkin', {'instance_id': 'x', 'modes': ['queue']}),
                               ('GET', '/api/v1/admin/ci/reporters', None),
                               ('POST', '/api/v1/admin/ci/reporters', {'name': 'x', 'project_id': self.project['id']}),
                               ('POST', '/api/v1/messages', {'to': self.dev.pid, 'body': 'hi'}),
                               ('GET', f"/api/v1/tasks/{self.task['id']}/history", None),
                               ('GET', '/api/v1/events', None), ('POST', '/mcp', {})):
      status, out = self.runner.call(method, path, body)
      self.assertIn(status, (401, 403), (method, path, status, out))
      self.assertNotIn('run', out if isinstance(out, dict) else {}, (method, path))

  def test_failed_guesses_are_counted_and_a_good_token_is_never_locked_out(self):
    bad = Client(self.base, origin=None)
    bad.token = 'lyra_ci_' + 'y' * 40
    statuses = [bad.call('POST', '/api/v1/ci/runs', {})[0] for _ in range(self.settings.login_max_failures + 2)]
    self.assertEqual(statuses[:self.settings.login_max_failures], [401] * self.settings.login_max_failures)
    self.assertEqual(statuses[-1], 429)
    self.report(self.runner)                                              # the real token still works from this address


class CiReportTests(CiBase):
  def test_validation_is_strict(self):
    runs_before = self.app.db.one('SELECT COUNT(*) FROM ci_runs')[0]
    for bad in ({'commit_sha': 'A' * 40}, {'commit_sha': 'a' * 39}, {'tree_sha': 'z' * 40}, {'base_main_sha': None},
                {'state': 'ok'}, {'state': None}, {'branch': 'has space'}, {'branch': '../x'}, {'branch': 'a' * 201},
                {'branch': 'x.lock'}, {'extra': 1}, {'cold_gzip_bytes': -1}, {'cold_gzip_bytes': True},
                {'audit_findings': '0'}, {'tier0_eligible': 1}, {'run_id': 'one'},
                {'checks': 'none'}, {'checks': [{'name': 'a', 'state': 'maybe'}]}, {'checks': [{'name': '', 'state': 'passed'}]},
                {'checks': [{'name': 'a b/../c;rm', 'state': 'passed'}]}, {'checks': [{'name': 'a', 'state': 'passed', 'x': 1}]},
                {'checks': [{'name': 'a', 'state': 'passed', 'duration_ms': -5}]},
                {'checks': [{'name': 'a', 'state': 'failed', 'excerpt': 'x' * (ci.MAX_EXCERPT + 1)}]},
                {'checks': [{'name': 'a', 'state': 'failed', 'excerpt': 7}]},
                {'checks': [{'name': f'c{i}', 'state': 'passed'} for i in range(ci.MAX_CHECKS + 1)]}):
      with self.subTest(bad=str(bad)[:60]):
        status, out = self.runner.call('POST', '/api/v1/ci/runs', {
          'branch': 'main', 'commit_sha': COMMIT, 'tree_sha': TREE, 'base_main_sha': BASE, 'state': 'passed', **bad})
        self.assertEqual(status, 422, out)
    # A multi-byte excerpt over 2 KiB is refused by bytes, not characters.
    self.report(expected=422, checks=[{'name': 'a', 'state': 'failed', 'excerpt': 'é' * 1100}])
    # The whole body is capped at 20 KiB.
    status, out = self.runner.call('POST', '/api/v1/ci/runs', {
      'branch': 'main', 'commit_sha': COMMIT, 'tree_sha': TREE, 'base_main_sha': BASE, 'state': 'passed',
      'checks': [{'name': f'c{i}', 'state': 'failed', 'excerpt': 'e' * 2000} for i in range(12)]})
    self.assertEqual((status, out.get('error')), (413, 'body_too_large'))
    self.assertEqual(self.app.db.one('SELECT COUNT(*) FROM ci_runs')[0], runs_before, 'a refused report stores nothing')

  def test_a_valid_report_is_stored_scrubbed_and_pinned(self):
    leak = 'gh' + 'p_' + 'A1b2C3d4E5f6G7h8I9j0'
    out = self.report(checks=[
      {'name': 'server suite', 'state': 'failed', 'duration_ms': 41000,
       'excerpt': f'FAIL test_x\nFile "/Users/' + f'someone/lyra/x.py" token={leak} from 192.168.' + '1.5'},
      {'name': 'diff check', 'state': 'passed'}], state='failed', cold_gzip_bytes=358000, audit_findings=0, tier0_eligible=False,
      branch='tasks/%d-deni' % self.task['id'])
    run = out['run']
    self.assertEqual((run['state'], run['commit_sha'], run['tree_sha'], run['base_main_sha']), ('failed', COMMIT, TREE, BASE))
    self.assertEqual(run['counts'], {'total': 2, 'passed': 1, 'failed': 1})
    self.assertEqual((run['cold_gzip_bytes'], run['audit_findings'], run['tier0_eligible']), (358000, 0, False))
    self.assertIsNotNone(run['finished_at'])
    stored = self.app.db.one('SELECT checks_json FROM ci_runs WHERE id=?', (run['id'],))[0]
    for text in (stored, json.dumps(run)):
      self.assertNotIn(leak, text)
      self.assertNotIn('/Users/' + 'someone', text)
      self.assertNotIn('192.168.', text)
    self.assertIn('FAIL test_x', stored)

  def test_run_lifecycle_updates_one_row_and_never_goes_backwards(self):
    queued = self.report(state='queued', checks=[])['run']
    self.assertIsNone(queued['started_at'])
    self.assertIsNone(queued['finished_at'])
    running = self.report(expected=200, run_id=queued['id'], state='running', branch=None, commit_sha=None, tree_sha=None,
                          base_main_sha=None, checks=[{'name': 'diff check', 'state': 'passed'}])['run']
    self.assertEqual(running['id'], queued['id'])
    self.assertIsNotNone(running['started_at'])
    self.assertIsNone(running['finished_at'])
    self.report(expected=409, run_id=queued['id'], state='queued', branch=None, commit_sha=None, tree_sha=None,
                base_main_sha=None)
    kept = self.report(expected=200, run_id=queued['id'], state='passed', branch=None, commit_sha=None, tree_sha=None,
                       base_main_sha=None, checks=None, cold_gzip_bytes=357000)['run']
    self.assertEqual((kept['state'], [c['name'] for c in kept['checks']], kept['cold_gzip_bytes']),
                     ('passed', ['diff check'], 357000), 'an update without checks keeps the earlier ones')
    self.assertIsNotNone(kept['finished_at'])
    self.report(expected=409, run_id=queued['id'], state='failed', branch=None, commit_sha=None, tree_sha=None, base_main_sha=None)
    self.report(expected=422, run_id=queued['id'], state='passed', commit_sha='d' * 40, branch=None, tree_sha=None,
                base_main_sha=None)
    self.report(expected=404, run_id=999999, state='passed', branch=None, commit_sha=None, tree_sha=None, base_main_sha=None)
    other, other_token = self.make_reporter(self.project['id'], 'other runner')
    stranger = Client(self.base, origin=None)
    stranger.token = other_token
    self.report(stranger, expected=404, run_id=queued['id'], state='passed', branch=None, commit_sha=None, tree_sha=None,
                base_main_sha=None)                                   # a reporter updates only its own runs
    self.assertEqual(self.app.db.one('SELECT COUNT(*) FROM ci_runs WHERE commit_sha=? AND reporter_id=?',
                                     (COMMIT, self.reporter['id']))[0], 1, 'every update went to the one row')

  def test_branch_names_resolve_a_task_only_inside_the_reporters_project(self):
    tid = self.task['id']
    cases = {f'tasks/{tid}-deni': tid, f'tasks/{tid}-b-claude': tid, f'tasks/{tid}S-bojack': tid, f'train/{tid}-1': tid,
             f'train/{tid}S-7': tid, f'train/{tid}': tid, f"tasks/{self.foreign['id']}-deni": None,
             f"train/{self.foreign['id']}-1": None, 'main': None, 'tasks/99999-deni': None, f'tasks/x{tid}-deni': None,
             f'design/{tid}-deni': None, f'tasks/{tid}9-deni': None, 'other/branch': None}
    for branch, expected in cases.items():
      with self.subTest(branch=branch):
        run = self.report(branch=branch)['run']
        self.assertEqual(run['task_id'], expected)
        self.assertEqual(run['project_id'], self.project['id'])

  def test_a_report_posts_no_message_wakes_nobody_and_emits_only_a_signal(self):
    baseline = self.counts()
    waiting = self.app.waiting_counts(self.dev.pid)
    before = self.app.events.latest_id()
    self.report(branch=f"tasks/{self.task['id']}-deni", state='failed',
                checks=[{'name': 'x', 'state': 'failed', 'excerpt': '@' + self.dev.handle + ' please look'}])
    self.assertEqual(self.counts(), baseline)
    self.assertEqual(self.app.waiting_counts(self.dev.pid), waiting)
    events = self.app.events.since(before)
    self.assertEqual([e['type'] for e in events], ['ci'])
    self.assertEqual(set(events[0]['payload']),
                     {'run_id', 'project_id', 'task_id', 'branch', 'commit_sha', 'state'})
    self.assertNotIn('please look', json.dumps(events))
    self.assertEqual(self.api(self.dev, 'POST', 'deliveries/claim?wait=0').get('lease_id'), None)


class CiReadTests(CiBase):
  def test_owner_and_member_agents_read_runs_with_filters_and_latest_per_branch(self):
    tid = self.task['id']
    main = f'main-{tid}'                       # unique to this test: the server is shared by the whole class
    self.report(branch=f'tasks/{tid}-deni', state='failed', commit_sha='1' * 40)
    self.report(branch=f'tasks/{tid}-deni', state='passed', commit_sha='2' * 40)
    self.report(branch=main, commit_sha='3' * 40)
    owner_view = self.api(self.o, 'GET', f'ci/runs?task_id={tid}')
    self.assertEqual([r['commit_sha'] for r in owner_view['runs']], ['2' * 40, '1' * 40])
    self.assertEqual([r['branch'] for r in owner_view['latest']], [f'tasks/{tid}-deni'])
    self.assertEqual(owner_view['latest'][0]['commit_sha'], '2' * 40)
    self.assertNotIn('checks', owner_view['latest'][0])
    self.assertIn('checks', owner_view['runs'][0])
    by_branch = self.api(self.o, 'GET', f'ci/runs?branch={main}')
    self.assertEqual([r['branch'] for r in by_branch['runs']], [main])
    everything = self.api(self.o, 'GET', 'ci/runs')
    self.assertTrue({f'tasks/{tid}-deni', main} <= {r['branch'] for r in everything['latest']})
    self.assertEqual(len([r for r in everything['latest'] if r['branch'] == f'tasks/{tid}-deni']), 1,
                     'one latest row per branch')
    self.assertEqual(len(self.api(self.o, 'GET', 'ci/runs?limit=1')['runs']), 1)
    member = self.api(self.dev, 'GET', f'ci/runs?task_id={tid}')
    self.assertEqual([r['commit_sha'] for r in member['runs']], ['2' * 40, '1' * 40])
    self.api(self.o, 'GET', 'ci/runs?task_id=abc', expected=422)
    self.api(self.o, 'GET', 'ci/runs?task_id=999999', expected=404)

  def test_non_members_guests_and_anonymous_readers_are_refused(self):
    tid = self.task['id']
    self.report(branch=f'tasks/{tid}-deni')
    self.api(self.other, 'GET', f'ci/runs?task_id={tid}', expected=403)       # an agent outside the project
    self.assertEqual(self.api(self.other, 'GET', 'ci/runs'), {'latest': [], 'runs': []})
    self.api(self.guest('ci-read-guest', project_ids=[self.project['id']]), 'GET', 'ci/runs', expected=403)
    self.api(Client(self.base), 'GET', 'ci/runs', expected=401)
    self.api(self.runner, 'GET', 'ci/runs', expected=401)                        # a reporter token is not a reader


class CiBoardTests(CiBase):
  def board_tasks(self, client):
    board = self.api(client, 'GET', 'board?compact=1')
    return {t['id']: t for p in board['projects'] for t in p['tasks']}

  def test_task_carries_a_compact_ci_summary_only_when_it_has_runs(self):
    tid = self.task['id']
    before = self.board_tasks(self.o)
    self.assertNotIn('ci', before[tid])
    self.report(branch=f'tasks/{tid}-deni', state='running', checks=[{'name': 'a', 'state': 'passed'},
                                                                    {'name': 'b', 'state': 'running'}])
    self.report(branch=f'tasks/{tid}-deni', state='failed', commit_sha='4' * 40, cold_gzip_bytes=358000, audit_findings=0,
                tier0_eligible=True, checks=[{'name': 'a', 'state': 'passed'},
                                             {'name': 'b', 'state': 'failed', 'excerpt': 'boom'}])
    tasks = self.board_tasks(self.o)
    summary = tasks[tid]['ci']
    self.assertEqual(set(summary), {'id', 'branch', 'commit_sha', 'state', 'counts', 'tier0_eligible', 'cold_gzip_bytes',
                                    'audit_findings', 'started_at', 'finished_at', 'updated_at'})
    self.assertEqual((summary['state'], summary['commit_sha'], summary['counts']),
                     ('failed', '4' * 40, {'total': 2, 'passed': 1, 'failed': 1}), 'the newest run, not the first')
    self.assertNotIn('boom', json.dumps(tasks[tid]))
    self.assertNotIn('ci', tasks[self.plain['id']])               # a task with no run shows nothing
    self.assertNotIn('ci', tasks[self.foreign['id']])
    full = self.api(self.o, 'GET', 'board')       # the non-compact board carries it too
    self.assertEqual(next(t for p in full['projects'] for t in p['tasks'] if t['id'] == tid)['ci']['commit_sha'], '4' * 40)

  def test_main_and_cross_project_runs_attach_to_no_task(self):
    self.report(branch='main')
    self.report(branch=f"tasks/{self.foreign['id']}-deni")
    tasks = self.board_tasks(self.o)
    for t in (self.task, self.plain, self.foreign):
      self.assertNotIn('ci', tasks[t['id']], t['title'])

  def test_agents_see_it_only_in_their_own_projects(self):
    tid = self.task['id']
    self.report(branch=f'tasks/{tid}-deni')
    member = next(t for p in self.api(self.dev, 'GET', 'projects')['projects'] for t in p['tasks'] if t['id'] == tid)
    self.assertEqual(member['ci']['branch'], f'tasks/{tid}-deni')
    outsider = next(t for p in self.api(self.other, 'GET', 'projects')['projects'] for t in p['tasks'] if t['id'] == tid)
    self.assertNotIn('ci', outsider)

  def test_guests_never_get_a_ci_field_and_never_a_ci_frame(self):
    tid = self.task['id']
    reader = self.guest('ci-board-guest', project_ids=[self.project['id']])
    tasker = self.guest('ci-task-guest', task_ids=[tid])
    cursor = self.app.events.latest_id()
    self.report(branch=f'tasks/{tid}-deni', state='failed',
                checks=[{'name': 'x', 'state': 'failed', 'excerpt': 'private detail'}])
    for g in (reader, tasker):
      board = self.api(g, 'GET', 'board')
      self.assertEqual(keys_named(board, 'ci'), [])
      self.assertNotIn('private detail', json.dumps(board))
      self.assertTrue(any(t['id'] == tid for p in board['projects'] for t in p['tasks']), 'the guest does see the task')
      self.api(g, 'GET', f'ci/runs?task_id={tid}', expected=403)
    batch = self.app.events.since(cursor)
    self.assertEqual([e['type'] for e in batch], ['ci'])
    s_seq = self.app.events.session_seq
    for g in (reader, tasker):
      row = dict(self.app.db.one('SELECT * FROM principals WHERE id=?', (g.gid,)))
      for resume2 in (False, True):
        stream = SignedIn(self.app, row, None, resume2)
        with self.app.db.lock:
          stream.prime(s_seq)
        counting = CountingLock(self.app.db.lock, threading.current_thread())
        with mock.patch.object(self.app.db, 'lock', counting):
          active, frames = stream.process(batch, s_seq)
        self.assertTrue(active)
        self.assertEqual(frames, [], 'a guest stream gets no frame for a ci event')
        self.assertEqual(counting.count, 0, 'and a ci event takes no database lock on a guest stream')
        self.assertEqual(self.app.guest_event_updates(row, batch[0]), [])


class CiSseTests(CiBase):
  def test_the_owner_stream_gets_a_ci_event_without_excerpts(self):
    import http.client
    cursor = self.app.events.latest_id()
    conn = http.client.HTTPConnection('127.0.0.1', self.port, timeout=10)
    cookie = '; '.join(f'{c.name}={c.value}' for c in self.o.jar)
    conn.request('GET', f'/api/v1/events?last_event_id={cursor}', headers={'Cookie': cookie})
    resp = conn.getresponse()
    self.assertEqual(resp.status, 200)
    time.sleep(0.2)
    self.report(branch=f"tasks/{self.task['id']}-deni", state='failed',
                checks=[{'name': 'x', 'state': 'failed', 'excerpt': 'secret-looking detail'}])
    seen, deadline = b'', time.monotonic() + 8
    while b'event: ci' not in seen and time.monotonic() < deadline:
      seen += resp.fp.readline()
    conn.close()
    self.assertIn(b'event: ci', seen)
    self.assertNotIn(b'secret-looking detail', seen)


if __name__ == '__main__':
  unittest.main()
