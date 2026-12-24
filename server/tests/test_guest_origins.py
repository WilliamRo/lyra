"""Task #321 A2: admin contracts, migration of proven bindings and fail-closed rollback."""

from contextlib import closing
from dataclasses import replace
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from schema_fixtures import as_v47
from test_billing import load_script
from test_server import Client, PASSWORD, ServerCase
from lyra_server import backup
from lyra_server.core import Lyra
from lyra_server.db import Database, SCHEMA_VERSION
from lyra_server.events import ApiError
from lyra_server.guest_tokens import TRUSTED_ORIGINS_KEY, guest_shell_session_hash


ALPHA = 'https://alpha.example'
BETA = 'https://beta.example'


class GuestOriginTests(ServerCase):
  overrides = {'LYRA_GUEST_TRUSTED_ORIGINS': 'https://env.example'}

  def signup(self, owner, username, **grants):
    invite = self.api(owner, 'POST', 'admin/guests/invites', {'label': 'Legacy', **grants})
    client = Client(self.base)
    user = self.api(client, 'POST', 'auth/guest/signup', {
      'code': invite['code'], 'username': username, 'password': PASSWORD})['user']
    return client, user['principal_id']

  def test_pagination_detail_and_owner_only_contract(self):
    owner = self.owner()
    agent = self.agent(owner, 'pageagent')
    project = self.api(owner, 'POST', 'projects', {'name': 'Page', 'member_ids': [agent.pid]})['project']
    task = self.api(owner, 'POST', f"projects/{project['id']}/tasks",
                    {'title': 'Page task', 'assignee_ids': [agent.pid]})['task']
    # Inexpensive directory fixtures. The real account below takes the ordinary invitation path.
    with self.app.db.tx() as c:
      for n in range(51):
        uname = f'pageguest{n:02d}'
        gid = c.execute("INSERT INTO principals(kind,handle,display_name,status,created_at) "
                        "VALUES ('guest',?,?,'admitted',?)", (uname, uname, self.clock())).lastrowid
        c.execute("INSERT INTO users(username,password_hash,role,principal_id,created_at) "
                  "VALUES (?,'','guest',?,?)", (uname, gid, self.clock()))
        c.execute('INSERT INTO guest_tokens(principal_id,updated_at) VALUES (?,?)', (gid, self.clock()))
        c.execute('INSERT INTO guest_invites(code_hash,label,created_at,expires_at,redeemed_at,guest_id) '
                  "VALUES (?,'Partner',?,?,?,?)",
                  (uname, self.clock(), self.clock() + 1000, self.clock(), gid))
    self.api(owner, 'DELETE', f'admin/guests/{gid}')
    guest, gid = self.signup(owner, 'pageguest51', label='Partner', project_ids=[project['id']], task_ids=[task['id']],
                             can_message_agents=True)
    path = f'admin/guests/{gid}'
    token = self.api(guest, 'PATCH', 'me/guest-token', {'enabled': True})['token']
    self.api(owner, 'PATCH', path, {'trusted_origin': ALPHA})
    shell = Client(self.base, origin=ALPHA)
    shell.token = self.api(shell, 'POST', 'auth/guest/shell-login', {
      'username': 'pageguest51', 'password': PASSWORD, 'remember': True})['token']
    invite = self.api(owner, 'POST', 'admin/guests/invites', {'label': 'Open', 'project_ids': [project['id']]})
    closed = self.api(owner, 'POST', 'admin/guests/invites', {'label': 'Closed'})
    self.api(owner, 'DELETE', f"admin/guests/invites/{closed['invite_id']}")

    legacy = self.api(owner, 'GET', 'admin/guests')
    self.assertEqual(set(legacy), {'guests', 'invites'})
    old_guest = next(r for r in legacy['guests'] if r['guest_id'] == gid)
    self.assertNotIn('trusted_origin', old_guest)
    self.assertNotIn('shell_sessions', old_guest)
    self.assertEqual(old_guest['project_ids'], [project['id']])
    self.assertEqual(old_guest['task_ids'], [task['id']])
    self.assertIn(closed['invite_id'], [r['invite_id'] for r in legacy['invites']])

    page = self.api(owner, 'GET', 'admin/guests?q=PaRtNeR')
    self.assertEqual((page['total'], page['active_count'], page['disabled_count']), (52, 51, 1))
    self.assertEqual((page['page'], page['limit'], len(page['guests'])), (1, 10, 10))
    self.assertEqual(page['env_trusted_origins'], ['https://env.example'])
    self.assertEqual(page['invites'][0]['invite_id'], invite['invite_id'])
    self.assertEqual(page['invites'][0]['project_count'], 1)
    self.assertNotIn(closed['invite_id'], [r['invite_id'] for r in page['invites']])
    summary = page['guests'][0]
    self.assertEqual(summary, {
      'invite_id': old_guest['invite_id'], 'guest_id': gid, 'label': 'Partner', 'username': 'pageguest51',
      'status': 'active', 'disabled_at': None, 'can_message_agents': True,
      'can_create_live_widget': False, 'token_can_create_live_widget': False, 'project_count': 1,
      'can_edit_widget_state': False, 'token_can_edit_widget_state': False, 'effective_token_can_edit_widget_state': False,
      'task_count': 1, 'has_trusted_origin': True, 'trusted_origin': ALPHA, 'shell_session_count': 1,
      'api_ceiling': 'read_only', 'has_token': True})
    ids = []
    for n in range(1, 7):
      data = self.api(owner, 'GET', f'admin/guests?q=PAGEGuest&page={n}&limit=10&status=all')
      ids.extend(row['invite_id'] for row in data['guests'])
    self.assertEqual(ids, [r['invite_id'] for r in legacy['guests'] if r['username'].startswith('pageguest')])
    disabled = self.api(owner, 'GET', 'admin/guests?status=disabled&q=pageguest')
    self.assertEqual((disabled['total'], disabled['active_count'], disabled['disabled_count']), (1, 51, 1))
    self.assertEqual(disabled['guests'][0]['username'], 'pageguest50')
    self.assertIsNotNone(disabled['guests'][0]['disabled_at'])
    self.assertEqual(self.api(owner, 'GET', 'admin/guests?status=active&q=pageguest')['total'], 51)
    self.assertEqual(self.api(owner, 'GET', 'admin/guests?q=%25')['total'], 0)
    self.assertEqual(self.api(owner, 'GET', 'admin/guests?q=&page=999')['guests'], [])
    for query in ('page=0', 'limit=-1', 'limit=51', 'page=oops', 'status=unknown', 'q=' + 'x' * 161):
      self.api(owner, 'GET', 'admin/guests?' + query, expected=422)

    detail = self.api(owner, 'GET', path)
    for key, value in old_guest.items():
      self.assertEqual(detail[key], value)
    self.assertEqual(detail['trusted_origin'], ALPHA)
    self.assertEqual(detail['shell_sessions'], {'active_count': 1, 'last_used_at': self.clock()})
    self.assertTrue(detail['token_enabled'])
    self.clock.advance(65)
    self.api(shell, 'GET', 'me')
    self.assertEqual(self.api(owner, 'GET', path)['shell_sessions']['last_used_at'], self.clock())
    for obj in (detail, page):
      for secret in (token, shell.token, invite['code'], 'id_hash', 'code_hash', 'token_hash'):
        self.assertNotIn(secret, json.dumps(obj))
    for who, code in ((guest, 403), (agent, 403), (shell, 401), (Client(self.base), 401)):
      for route in (path, 'admin/guests?page=1'):
        self.api(who, 'GET', route, expected=code)
        self.assertIsNone(who.last_headers.get('Access-Control-Allow-Origin'))
    for route in ('me', 'projects', f"projects/{project['id']}", 'conversations'):
      self.assertNotIn(ALPHA, json.dumps(self.api(shell, 'GET', route)))
    self.api(owner, 'GET', 'admin/guests/999999', expected=404)
    self.api(owner, 'GET', 'admin/guests/' + '9' * 128, expected=404)
    self.api(owner, 'POST', 'admin/guests/999999/shell-sessions/revoke', {}, expected=404)

  def test_migration_live_proof_legacy_read_only_backup_and_offline_rollback(self):
    self.assertEqual(SCHEMA_VERSION, 66)
    owner = self.owner()
    guests = [self.signup(owner, 'migration' + str(n))[1] for n in range(6)]
    now = self.clock()
    with tempfile.TemporaryDirectory() as scratch:
      folder = Path(scratch)
      dbfile = folder / 'lyra.sqlite'
      with self.app.db.lock, closing(sqlite3.connect(dbfile)) as c:
        self.app.db.conn.backup(c)
        c.execute('DROP TABLE guest_shell_origins')
        c.execute('DROP INDEX ix_web_sessions_user_hash')
        c.execute("UPDATE meta SET value='44' WHERE key='schema_version'")
        c.execute('INSERT INTO owner_prefs VALUES (?,?,?)', (TRUSTED_ORIGINS_KEY, json.dumps([ALPHA, BETA]), now))
        c.execute("DELETE FROM web_sessions WHERE id_hash GLOB 'gs:*'")
        for i, (idx, origin, age, ttl) in enumerate([
            (0, ALPHA, 60, 60), (0, ALPHA, 90, 120), (0, BETA, 120, -1),
            (1, ALPHA, 60, 60), (1, BETA, 60, 60), (2, BETA, 60, -1),
            (3, ALPHA, 91 * 86400, 100), (4, 'https://unknown.example', 60, 120)]):
          sid = guest_shell_session_hash(origin, str(i))
          uid = c.execute('SELECT id FROM users WHERE principal_id=?', (guests[idx],)).fetchone()[0]
          c.execute('INSERT INTO web_sessions VALUES (?,?,?,?,?,?)', (sid, uid, 1, now - age, now, now + ttl))
        c.commit()
      with closing(Database(dbfile, clock=self.clock)) as db:
        self.assertEqual(db._version(), 66)
        self.assertEqual([tuple(r) for r in db.all('SELECT principal_id,origin FROM guest_shell_origins')],
                         [(guests[0], ALPHA)])
        self.assertEqual(json.loads(db.one('SELECT value FROM owner_prefs WHERE key=?', (TRUSTED_ORIGINS_KEY,))[0]),
                         [ALPHA, BETA])
      # Restart from the upgraded copy. Only the one proven binding enters the preflight cache.
      app = Lyra(replace(self.settings, data_dir=str(folder)), clock=self.clock)
      try:
        self.assertEqual(app.list_trusted_guest_origins()['db_origins'], [ALPHA, BETA])
        self.assertIsNone(app.is_trusted_guest_origin(BETA))
        self.assertEqual(app.is_trusted_guest_origin(ALPHA), ALPHA)
        self.assertEqual(app.guest_shell_bearer('0', ALPHA, '127.0.0.1')['id'], guests[0])
        with self.assertRaises(ApiError) as denied:
          app.guest_shell_bearer('3', ALPHA, '127.0.0.1')
        self.assertEqual(denied.exception.status, 401)
      finally:
        app.stop()
        app.db.close()
      snap, restored = folder / 'backup.sqlite', folder / 'restored.sqlite'
      self.assertEqual(backup.backup(dbfile, snap)['rows']['guest_shell_origins'], 1)
      self.assertEqual(backup.restore(snap, restored)['rows']['guest_shell_origins'], 1)
      with closing(Database(restored)) as db:
        self.assertEqual(db.one('SELECT origin FROM guest_shell_origins WHERE principal_id=?', (guests[0],))[0], ALPHA)
        cookies = db.one("SELECT count(*) FROM web_sessions WHERE id_hash NOT GLOB 'gs:*'")[0]
        self.assertGreater(cookies, 0)

      as_v47(restored)
      self.assertEqual(load_script('downgrade_v47').main([str(restored), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v46').main([str(restored), '--yes']), 0)
      script = load_script('downgrade_v45')
      export = folder / 'private.json'
      args = [str(restored), '--export', str(export)]
      self.assertEqual(script.main(args + ['--dry-run']), 0)
      self.assertFalse(export.exists())
      export.write_text('keep')
      self.assertEqual(script.main(args + ['--yes']), 2)
      self.assertEqual(export.read_text(), 'keep')
      export.unlink()
      with mock.patch.object(script, 'check', side_effect=[None, RuntimeError('rollback')]):
        with self.assertRaises(RuntimeError):
          script.main(args + ['--yes'])
      with closing(sqlite3.connect(restored)) as c:
        self.assertEqual(c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0], '45')
        self.assertEqual(c.execute('SELECT count(*) FROM guest_shell_origins').fetchone()[0], 1)
        self.assertEqual(c.execute("SELECT count(*) FROM web_sessions WHERE id_hash GLOB 'gs:*'").fetchone()[0], 8)
      export.unlink()
      self.assertEqual(script.main(args + ['--yes']), 0)
      if os.name != 'nt':
        self.assertEqual(export.stat().st_mode & 0o777, 0o600)
      tables = json.loads(export.read_text('utf-8'))['tables']
      self.assertEqual(tables['guest_shell_origins'][0]['principal_id'], guests[0])
      self.assertEqual(json.loads(tables['owner_prefs'][0]['value']), [ALPHA, BETA])
      self.assertNotIn('web_sessions', tables)
      with closing(sqlite3.connect(restored)) as c:
        self.assertEqual(c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0], '44')
        self.assertFalse(c.execute('SELECT 1 FROM owner_prefs WHERE key=?', (TRUSTED_ORIGINS_KEY,)).fetchone())
        self.assertEqual(c.execute('SELECT count(*) FROM web_sessions').fetchone()[0], cookies)
        self.assertEqual(c.execute('PRAGMA integrity_check').fetchone()[0], 'ok')
        self.assertFalse(c.execute('PRAGMA foreign_key_check').fetchall())
      with closing(Database(restored)) as db:
        self.assertEqual(db._version(), 66)
        self.assertEqual(db.all('SELECT * FROM guest_shell_origins'), [])
