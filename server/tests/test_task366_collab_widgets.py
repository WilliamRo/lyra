"""Task #366. Widget grants, collaborator edits and guest-safe history."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
from unittest import mock

TESTS = Path(__file__).resolve().parent
for path in (TESTS, TESTS.parent):
  if str(path) not in sys.path:
    sys.path.insert(0, str(path))

from lyra_server import backup, web  # noqa: E402
from lyra_server.db import Database, SCHEMA_VERSION  # noqa: E402
from lyra_server.guest_redact import MASK  # noqa: E402
from test_billing import load_script  # noqa: E402
from test_guest_federation_b1 import TRUSTED_HOME, _GuestFederationBase  # noqa: E402
from test_server import Client, PASSWORD  # noqa: E402
from test_task365_guest_matrix import _signup_grants  # noqa: E402


class CollaborativeWidgets(_GuestFederationBase):
  serial = 0

  def setUp(self):
    super().setUp()
    type(self).serial += 1
    self.tag = str(self.serial)
    self.clock.advance(3601)
    self.o = self.owner()
    self.o.pid = self.app.db.one("SELECT id FROM principals WHERE kind='owner'")[0]
    self.ctrl = self.agent(self.o, 'ctrl366' + self.tag)
    self.peer = self.agent(self.o, 'peer366' + self.tag)
    self.project = self.api(self.o, 'POST', 'projects', {
      'name': 'Collab ' + self.tag, 'member_ids': [self.ctrl.pid, self.peer.pid],
    })['project']
    self.pid, self.cid = self.project['id'], self.project['conversation_id']
    self.g = _signup_grants(self, self.o, 'editor366' + self.tag, can_edit_widget_state=True,
                            project_grants=[dict(project_id=self.pid, edit_widget_state=1)])
    self.admin = f'admin/guests/{self.g.pid}'
    self.mid = self.publish(self.cid)
    self.path = f'messages/{self.mid}/widget'
    self.manage = self.path + '/collaborators'

  def publish(self, cid, mode='live'):
    spec = dict(html='<b>bundle-only</b>', title='Score', mode=mode, public={'n': 0}, body='Intro', summary='Ready')
    if mode == 'live':
      spec['private_states'] = {str(self.ctrl.pid): {'card': 'private-only'}}
    return self.api(self.ctrl, 'POST', f'conversations/{cid}/widgets', spec, 201)['message']['id']

  def grants(self, client=None, **updates):
    return self.api(client or self.ctrl, 'PUT', self.manage, updates)

  def bearer(self):
    b = Client(self.base, origin=None)
    b.token = self.api(self.g, 'PATCH', 'me/guest-token', {'enabled': True})['token']
    return b

  def mcp(self, client, name, **data):
    req = dict(id=1, jsonrpc='2.0', method='tools/call',
               params=dict(name=name, arguments=dict(message_id=self.mid, **data)))
    if client in (self.ctrl, self.peer):
      p = self.app.db.one('SELECT * FROM principals WHERE id=?', (client.pid,))
      result = self.app.mcp_handle_rpc(p, req)[2]
    else:
      status, result = client.call('POST', '/mcp', req)
      self.assertEqual(status, 200)
    return result['result']['structuredContent']

  def test_upgrade_downgrade_backup_restore_and_cascade(self):
    self.assertEqual(SCHEMA_VERSION, 80)
    self.grants(everyone=True, collaborators=[dict(principal_id=self.peer.pid, effect='deny')])
    self.api(self.g, 'PATCH', self.path, dict(expected_rev=1, title='Changed'))
    script = load_script('downgrade_v50')
    with tempfile.TemporaryDirectory() as tmp:
      snap, copy, export = (Path(tmp) / x for x in ('snap.sqlite', 'restored/copy.sqlite', 'private.json'))
      counts = backup.backup(self.settings.db_path, snap)['rows']
      self.assertEqual(backup.restore(snap, copy)['rows'], counts)
      for table in ('widget_collaborators', 'widget_state_audit'):
        self.assertGreaterEqual(counts[table], 2)
      with closing(Database(copy)) as db:
        tables = ('guest_invites', 'guest_tokens', 'guest_projects', 'guest_tasks', 'widget_states',
                  'widget_collaborators', 'widget_state_audit')
        columns = {name: [tuple(r) for r in db.all(f'PRAGMA table_info({name})')] for name in tables}
        self.assertEqual(db._version(), 80)
        self.assertEqual(db.one('PRAGMA user_version')[0], 80)
        with db.tx() as c:
          for pid in (None, self.peer.pid):
            with self.assertRaises(sqlite3.IntegrityError):
              c.execute("INSERT INTO widget_collaborators(message_id,principal_id,effect,granted_by,granted_at) "
                        "VALUES(?,?,'allow',?,1)", (self.mid, pid, self.ctrl.pid))
          with self.assertRaisesRegex(sqlite3.IntegrityError, 'immutable'):
            c.execute('UPDATE widget_state_audit SET rev=3 WHERE message_id=?', (self.mid,))
          with self.assertRaises(sqlite3.IntegrityError):
            c.execute("INSERT INTO widget_state_audit(message_id,rev,event_kind,actor_principal_id,fields_json,"
                      "before_json,after_json,created_at) VALUES(?,2,'state_edit',?,'[]','{}','{}',1)",
                      (self.mid, self.ctrl.pid))
      v61_export = Path(tmp) / 'v61_dropped.json'
      self.assertEqual(load_script('downgrade_v79').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v78').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v77').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v76').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v75').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v74').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v73').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v72').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v71').main([str(copy), '--yes', '--force', '--export', str(copy) + '.history']), 0)
      self.assertEqual(load_script('downgrade_v70').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v69').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v68').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v67').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v66').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v65').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v64').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v63').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v62').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v61').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v60').main([str(copy), '--yes', '--force', '--export', str(v61_export)]), 0)
      self.assertEqual(v61_export.stat().st_mode & 0o777, 0o600)
      self.assertEqual(load_script('downgrade_v59').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v58').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v57').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v56').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v55').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v54').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v53').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v52').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v51').main([str(copy), '--yes']), 0)
      args = [str(copy), '--export', str(export)]
      self.assertEqual(script.main(args), 0)
      self.assertFalse(export.exists())
      with closing(sqlite3.connect(copy)) as corrupt:
        corrupt.execute('PRAGMA user_version=50')
        self.assertEqual(script.main(args + ['--yes']), 2)
        self.assertFalse(export.exists())
        corrupt.execute('PRAGMA user_version=51')
      export.write_text('keep')
      self.assertEqual(script.main(args + ['--yes']), 2)
      self.assertEqual(export.read_text(), 'keep')
      export.unlink()
      self.assertEqual(script.main(args + ['--yes']), 0)
      self.assertNotIn('private-only', export.read_text())
      self.assertEqual(script.main([str(copy), '--yes']), 2)
      with closing(sqlite3.connect(copy)) as c:
        self.assertEqual(c.execute('PRAGMA user_version').fetchone()[0], 50)
        self.assertEqual(c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0], '50')
        self.assertEqual(c.execute('PRAGMA foreign_key_check').fetchall(), [])
        self.assertIsNone(c.execute("SELECT 1 FROM sqlite_master WHERE name='widget_state_audit'").fetchone())
      for _ in range(2):
        with closing(Database(copy)) as db:
          self.assertEqual(db._version(), 80)
          for table in tables:
            self.assertEqual([tuple(r) for r in db.all(f'PRAGMA table_info({table})')], columns[table])
          self.assertEqual(tuple(db.one('SELECT title,rev,last_edited_at,last_edited_by_principal_id '
                                        'FROM widget_states WHERE message_id=?', (self.mid,))), ('Changed', 2, None, None))
          self.assertIsNone(db.one('SELECT 1 FROM guest_invites WHERE can_edit_widget_state'))
          self.assertIsNone(db.one('SELECT 1 FROM guest_tokens WHERE can_edit_widget_state'))
          self.assertIsNone(db.one('SELECT 1 FROM guest_projects WHERE edit_widget_state'))
          self.assertIsNone(db.one('SELECT 1 FROM guest_tasks WHERE edit_widget_state IS NOT NULL'))
          self.assertIsNone(db.one('SELECT 1 FROM widget_collaborators'))
          self.assertIsNone(db.one('SELECT 1 FROM widget_state_audit'))
          self.assertIsNone(db.one('PRAGMA foreign_key_check'))
          self.assertEqual(db.one('PRAGMA integrity_check')[0], 'ok')
    with self.app.db.tx() as c:
      c.execute('DELETE FROM messages WHERE id=?', (self.mid,))
      for table in ('widget_state_audit', 'widget_collaborators'):
        self.assertIsNone(c.execute(f'SELECT 1 FROM {table} WHERE message_id=?', (self.mid,)).fetchone())

  def test_task_intersection_omission_direct_and_inherited_removal(self):
    task = self.api(self.o, 'POST', f'projects/{self.pid}/tasks',
                    dict(title='Scope', assignee_ids=[self.ctrl.pid]))['task']
    mid = self.publish(task['conversation_id'])
    path = f'messages/{mid}/widget'
    self.api(self.ctrl, 'PUT', path + '/collaborators', {'everyone': True})

    def update(**data):
      self.api(self.o, 'PATCH', self.admin, data)

    def editable():
      return self.api(self.g, 'GET', path)['can_edit_state']

    def direct(**data):
      update(task_grants=[dict(task_id=task['id'], grant_mode='direct', **data)])

    self.assertTrue(editable())
    direct(edit_widget_state=0)
    direct(wake='none')
    self.assertFalse(editable())
    direct(edit_widget_state=None)
    self.assertTrue(editable())
    update(project_grants=[dict(project_id=self.pid, wake='listed', agent_ids=[self.ctrl.pid],
                                edit_widget_state=0)])
    direct(edit_widget_state=1)
    self.assertFalse(editable())
    self.api(self.g, 'PATCH', path, dict(expected_rev=1, title='Denied'), 403)
    update(project_grants=[dict(project_id=self.pid, edit_widget_state=1)])
    self.assertTrue(editable())
    detail = self.api(self.o, 'GET', self.admin)
    pg, tg = detail['project_grants'][0], detail['task_grants'][0]
    self.assertEqual((pg['wake'], pg['agent_ids'], pg['edit_widget_state']), ('listed', [self.ctrl.pid], 1))
    self.assertEqual((tg['wake'], tg['edit_widget_state']), ('none', 1))
    for bad in ('0', 2, None):
      self.api(self.o, 'PATCH', self.admin, {
        'project_grants': [dict(project_id=self.pid, edit_widget_state=bad)]}, 422)
    self.assertTrue(editable())
    update(project_grants=[dict(project_id=self.pid, edit_widget_state=0)])
    update(project_ids=[])
    self.assertTrue(editable())
    direct(edit_widget_state=None)
    self.assertFalse(editable())
    update(project_grants=[dict(project_id=self.pid, edit_widget_state=1)],
           task_grants=[dict(task_id=task['id'], grant_mode='inherit_restriction', edit_widget_state=0)])
    self.assertFalse(editable())
    update(project_ids=[])
    self.assertEqual(self.api(self.o, 'GET', self.admin)['task_grants'], [])
    self.api(self.g, 'GET', path, expected=404)

  def test_authorization_fields_revision_and_no_side_effects(self):
    bad = dict(expected_rev=0, ended=None, unknown=True)
    self.api(Client(self.base), 'PATCH', self.path, bad, 401)
    self.api(self.g, 'PATCH', f'messages/{self.publish(self.cid, "static")}/widget', bad, 403)
    invisible = _signup_grants(self, self.o, 'other366' + self.tag, project_ids=[])
    missing = self.api(invisible, 'PATCH', 'messages/99999999/widget', bad, 404)
    hidden = self.api(invisible, 'PATCH', self.path, bad, 404)
    self.assertEqual(missing['error'], hidden['error'])
    self.assertNotIn('rev', json.dumps(hidden))
    for user in (self.g, self.peer):
      self.api(user, 'GET', self.manage, expected=403)
      self.api(user, 'PUT', self.manage, {'everyone': True}, 403)
      self.assertEqual(self.api(user, 'PATCH', self.path, bad, 403)['error'], 'not_collaborator')
    for pid in (invisible.pid, True, 99999999, 0, '5'):
      self.api(self.ctrl, 'PUT', self.manage, {
        'everyone': True, 'collaborators': [dict(principal_id=pid, effect='allow')]}, 422)
    self.assertFalse(self.api(self.o, 'GET', self.manage)['everyone'])
    self.assertEqual(self.api(self.o, 'GET', self.path + '/audit')['entries'], [])

    def entry(effect):
      return [dict(principal_id=self.g.pid, effect=effect)]

    self.grants(self.o, everyone=True, collaborators=entry('deny'))
    self.assertEqual(self.api(self.g, 'PATCH', self.path, bad, 403)['error'], 'not_collaborator')
    self.grants(collaborators=entry('remove'))
    self.assertTrue(self.api(self.g, 'GET', self.path)['can_edit_state'])
    self.grants(everyone=False, collaborators=entry('allow'))
    state = self.api(self.g, 'GET', self.path)
    self.assertTrue(state['can_edit_state'] and state['can_view_audit'])
    self.assertFalse(state['can_manage_collaborators'])
    log = self.api(self.o, 'GET', self.path + '/audit')['entries']
    for field in ('ended', 'private_states', 'ack_actions', 'reject_actions', 'upload_id', 'html'):
      err = self.api(self.g, 'PATCH', self.path, dict(expected_rev=0, unknown=1, **{field: None}), 403)
      self.assertEqual((err['error'], err['fields']), ('collaborator_field_forbidden', [field]))
      self.assertNotIn('current_rev', err)
    self.api(self.g, 'PATCH', self.path, {'expected_rev': 0, 'extra': True}, 422)
    for data, code in ((dict(expected_rev=0), 'bad_widget_patch'),
                       (dict(title='a', expected_rev=True), 'bad_expected_rev'),
                       (dict(title='a'), 'bad_expected_rev')):
      self.assertEqual(self.api(self.g, 'PATCH', self.path, data, 422)['error'], code)
    err = self.api(self.g, 'PATCH', self.path, dict(expected_rev=0, title='a'), 409)
    self.assertEqual((err['error'], err['current_rev']), ('stale_rev', 1))
    self.assertEqual(self.api(self.g, 'GET', self.path), state)
    self.assertEqual(self.api(self.o, 'GET', self.path + '/audit')['entries'], log)
    self.api(self.ctrl, 'PATCH', self.path, dict(expected_rev=1, ended=True, html='<b>final</b>'))
    self.assertEqual(self.api(self.g, 'PATCH', self.path, dict(title='a'), 409)['error'], 'widget_ended')
    self.assertEqual(self.api(self.o, 'GET', self.path + '/audit')['entries'], log)

  def test_concurrent_edit_and_owner_bypass_controller_keeps_full_patch(self):
    self.grants(everyone=True)
    barrier = threading.Barrier(2)

    def edit(client):
      barrier.wait(timeout=5)
      return client.call('PATCH', '/api/v1/' + self.path,
                         dict(expected_rev=1, public={'n': 1}, title='Score', summary='Won', chat=' Hi '))

    with ThreadPoolExecutor(2) as pool:
      winner, loser = sorted(pool.map(edit, (self.o, self.peer)))
    self.assertEqual((winner[0], loser[0], loser[1]['current_rev']), (200, 409, 2))
    state = self.api(self.ctrl, 'GET', self.path)
    self.assertEqual(len(state['recent_chat']), 1)
    self.assertEqual(state['last_edited_by'], winner[1]['last_edited_by'])
    self.assertEqual(state['last_edited_at'], winner[1]['last_edited_at'])
    self.assertTrue(state['can_manage_collaborators'])
    log = self.api(self.ctrl, 'GET', self.path + '/audit')['entries']
    self.assertEqual(len(log), 2)
    self.assertEqual(log[0]['fields'], ['chat', 'public', 'summary'])
    self.assertEqual(log[0]['before'], dict(public={'n': 0}, summary='Ready', chat=None))
    self.assertEqual(log[0]['after'], dict(public={'n': 1}, summary='Won', chat='Hi'))
    self.assertEqual(log[0]['actor_principal_id'], state['last_edited_by']['id'])
    self.assertEqual(self.app.db.one('SELECT body FROM messages WHERE id=?', (self.mid,))[0], 'Intro\n\nWon')
    self.grants(everyone=False)
    self.api(self.o, 'PATCH', self.path, dict(expected_rev=2, title='Owner edit'))
    self.api(self.ctrl, 'PATCH', self.path, dict(expected_rev=3, html='<b>replacement</b>', summary='Done'))
    log = self.api(self.peer, 'GET', self.path + '/audit')['entries']
    self.assertEqual((log[0]['rev'], log[0]['actor_principal_id']), (3, self.o.pid))
    self.assertEqual([row['rev'] for row in log if row['event_kind'] == 'state_edit'], [3, 2])
    for secret in ('private-only', 'bundle-only', 'replacement'):
      self.assertNotIn(secret, json.dumps(log))

  def test_shell_bearer_mcp_ceiling_rotation_and_revocation(self):
    for allowed in (web.GUEST_API, web.GUEST_SHELL_API):
      for handler in (web.h_widget_state, web.h_widget_patch, web.h_widget_audit):
        self.assertIn(handler, allowed)
      for handler in (web.h_widget_collaborators_get, web.h_widget_collaborators_put):
        self.assertNotIn(handler, allowed)
    shell, login = self._shell_login(self.g.username)
    self.assertTrue(login['user']['can_edit_widget_state'])
    for path, method in ((self.path, 'PATCH'), (self.path + '/audit', 'GET')):
      st, headers, _ = self._http_raw('OPTIONS', '/api/v1/' + path, {
        'Origin': TRUSTED_HOME, 'Access-Control-Request-Method': method})
      self.assertEqual(st, 204)
      self.assertEqual(dict(headers)['Access-Control-Allow-Origin'], TRUSTED_HOME)
    self.api(self.o, 'PATCH', self.admin, {'api_ceiling': 'read_post'})
    self.api(self.g, 'PATCH', 'me/guest-token', {'enabled': True, 'can_edit_widget_state': True}, 422)
    b = self.bearer()
    for user in (shell, b):
      self.api(user, 'GET', self.manage, expected=401)
      self.api(user, 'PUT', self.manage, {'everyone': True}, 401)
    self.assertFalse(self.mcp(self.ctrl, 'widget_collaborators')['everyone'])
    self.assertTrue(self.mcp(self.ctrl, 'widget_collaborators', everyone=True)['everyone'])
    self.assertEqual(self.mcp(self.peer, 'widget_collaborators')['error'], 'not_controller')
    self.assertTrue(self.api(shell, 'GET', self.path)['can_edit_state'])
    self.assertFalse(self.api(b, 'GET', self.path)['can_edit_state'])
    self.assertEqual(self.mcp(b, 'widget_patch', expected_rev=0, html=None)['error'], 'not_collaborator')
    self.api(shell, 'PATCH', self.path, dict(expected_rev=1, title='Shell'))
    self.api(self.o, 'PATCH', self.admin, {'token_can_edit_widget_state': True})
    for path in ('me/guest-token/rotate', self.admin + '/token/rotate'):
      res = self.api(self.g if path.startswith('me') else self.o, 'POST', path, {}, 201)
      self.assertTrue(res['effective_token_can_edit_widget_state'])
      self.api(b, 'GET', self.path, expected=401)
      b.token = res['token']
    for user, path in ((self.o, self.admin), (b, 'me'), (shell, 'me')):
      flags = self.api(user, 'GET', path)
      for key in ('can_edit_widget_state', 'token_can_edit_widget_state', 'effective_token_can_edit_widget_state'):
        self.assertTrue(flags[key])
    self.assertTrue(self.mcp(b, 'widget_state')['can_edit_state'])
    self.assertEqual(self.mcp(b, 'widget_patch', expected_rev=0, html=None)['error'], 'collaborator_field_forbidden')
    with mock.patch.object(self.app, 'charge_guest_write', wraps=self.app.charge_guest_write) as charge:
      self.assertEqual(self.mcp(b, 'widget_patch', expected_rev=2, public={'ok': True})['rev'], 3)
      charge.assert_called_once()
    self.assertEqual(self.mcp(self.peer, 'widget_state', expected_rev=3, title='Agent')['rev'], 4)
    self.assertEqual(self.mcp(self.ctrl, 'widget_audit')['entries'][0]['actor_principal_id'], self.peer.pid)
    self.assertEqual(self.mcp(b, 'widget_audit'), self.api(shell, 'GET', self.path + '/audit'))
    self.api(b, 'PATCH', self.path, dict(expected_rev=4, title='Bearer'))
    self.api(self.o, 'PATCH', self.admin, {'api_ceiling': 'read_only'})
    self.assertFalse(self.mcp(b, 'widget_state')['can_edit_state'])
    self.assertEqual(self.api(b, 'PATCH', self.path, {'title': 'x'}, 403)['error'], 'not_collaborator')
    self.api(shell, 'PATCH', self.path, dict(expected_rev=5, title='Still allowed'))
    self.api(self.o, 'PATCH', self.admin, {'can_edit_widget_state': False, 'api_ceiling': 'read_post'})
    for user in (self.g, shell, b):
      self.assertFalse(self.api(user, 'GET', self.path)['can_edit_state'])
      self.assertEqual(self.api(user, 'PATCH', self.path, {'title': 'x'}, 403)['error'], 'not_collaborator')
    row = next(m for m in self.api(self.ctrl, 'GET', self.manage)['members'] if m['id'] == self.g.pid)
    self.assertEqual((row['layer1_allowed'], row['disabled_reason']), (False, 'guest_edit_disabled'))
    self.api(self.o, 'POST', self.admin + '/token/revoke', {})
    self.assertFalse(self.api(self.g, 'GET', 'me/guest-token')['can_edit_widget_state'])
    self.api(self.o, 'PATCH', self.admin, {'api_ceiling': 'disabled', 'token_can_edit_widget_state': True}, 422)

  def grant_pair(self, client):
    # Losing access should erase the individual allow and retain the exception to Everyone.
    denied = f'messages/{self.publish(self.cid)}/widget'
    self.grants(collaborators=[dict(principal_id=client.pid, effect='allow')])
    self.api(self.ctrl, 'PUT', denied + '/collaborators', {
      'everyone': True, 'collaborators': [dict(principal_id=client.pid, effect='deny')]})
    self.assertTrue(self.api(client, 'GET', self.path)['can_edit_state'])
    self.assertFalse(self.api(client, 'GET', denied)['can_edit_state'])
    return denied

  def assert_no_restored_edit(self, client, denied):
    for path in (self.path, denied):
      self.assertFalse(self.api(client, 'GET', path)['can_edit_state'])
      err = self.api(client, 'PATCH', path, dict(expected_rev=1, title='No'), 403)
      self.assertEqual(err['error'], 'not_collaborator')
    self.assertEqual(self.api(self.ctrl, 'GET', self.manage)['collaborators'], [])
    settings = self.api(self.ctrl, 'GET', denied + '/collaborators')
    self.assertTrue(settings['everyone'])
    self.assertEqual(settings['collaborators'], [dict(principal_id=client.pid, effect='deny')])
    self.grants(collaborators=[dict(principal_id=client.pid, effect='allow')])
    self.api(client, 'PATCH', self.path, dict(expected_rev=1, title='Granted again'))

  def test_agent_rejoin_does_not_restore_allow(self):
    denied = self.grant_pair(self.peer)
    project = f'projects/{self.pid}'
    self.api(self.o, 'PATCH', project, {'member_ids': [self.ctrl.pid]})
    self.api(self.o, 'PATCH', project, {'member_ids': [self.ctrl.pid, self.peer.pid]})
    self.assert_no_restored_edit(self.peer, denied)

  def test_task_reassignment_preserves_only_the_project_allow(self):
    agents = [self.ctrl.pid, self.peer.pid]
    task = self.api(self.o, 'POST', f'projects/{self.pid}/tasks',
                    dict(title='Reassignment', assignee_ids=agents))['task']
    path = f'messages/{self.publish(task["conversation_id"])}/widget'
    for widget in (self.path, path):
      self.api(self.ctrl, 'PUT', widget + '/collaborators', {
        'collaborators': [dict(principal_id=self.peer.pid, effect='allow')]})
    for assignees in ([self.ctrl.pid], agents):
      self.api(self.o, 'PATCH', f'tasks/{task["id"]}', {'assignee_ids': assignees})
    self.assertTrue(self.api(self.peer, 'GET', self.path)['can_edit_state'])
    self.assertFalse(self.api(self.peer, 'GET', path)['can_edit_state'])

  def test_guest_reactivation_does_not_restore_allow(self):
    denied = self.grant_pair(self.g)
    self.api(self.o, 'DELETE', self.admin)
    self.api(self.o, 'POST', self.admin + '/enable', {})
    self.api(self.g, 'POST', 'auth/guest/login', {'username': self.g.username, 'password': PASSWORD})
    self.assert_no_restored_edit(self.g, denied)

  def test_guest_regrant_prunes_only_lost_chats(self):
    denied = self.grant_pair(self.g)
    task = self.api(self.o, 'POST', f'projects/{self.pid}/tasks',
                    dict(title='Retained', assignee_ids=[self.ctrl.pid]))['task']
    self.api(self.o, 'PATCH', self.admin, {
      'task_grants': [dict(task_id=task['id'], grant_mode='direct', edit_widget_state=1)]})
    kept = f'messages/{self.publish(task["conversation_id"])}/widget'
    self.api(self.ctrl, 'PUT', kept + '/collaborators', {
      'collaborators': [dict(principal_id=self.g.pid, effect='allow')]})
    self.api(self.o, 'PATCH', self.admin, {'project_ids': []})
    self.assertTrue(self.api(self.g, 'GET', kept)['can_edit_state'])
    self.api(self.o, 'PATCH', self.admin, {'project_grants': [dict(project_id=self.pid, edit_widget_state=1)]})
    self.assertTrue(self.api(self.g, 'GET', kept)['can_edit_state'])
    self.assert_no_restored_edit(self.g, denied)

  def test_nonmember_cleanup_allows_only_removing_existing_unprotected_rows(self):
    self.grants(everyone=True, collaborators=[dict(principal_id=self.g.pid, effect='deny')])
    self.api(self.o, 'DELETE', self.admin)
    self.api(self.o, 'PATCH', f'projects/{self.pid}', {'member_ids': []})
    # Simulate pre-fix stale grants, including an absent controller.
    with self.app.db.tx() as c:
      for pid in (self.peer.pid, self.ctrl.pid, self.o.pid):
        c.execute("INSERT INTO widget_collaborators(message_id,principal_id,effect,granted_by,granted_at) "
                  "VALUES(?,?,'allow',?,?)", (self.mid, pid, self.o.pid, self.clock()))

    def reject(pid, effect):
      err = self.api(self.o, 'PUT', self.manage, {
        'collaborators': [dict(principal_id=pid, effect=effect)]}, 422)
      self.assertEqual(err['error'], 'bad_collaborator')

    for pid in (self.g.pid, self.peer.pid):
      for effect in ('allow', 'deny'):
        reject(pid, effect)
    for effect in ('remove', None):
      reject(self.ctrl.pid, effect)
      reject(self.o.pid, effect)
    result = self.grants(self.o, collaborators=[dict(principal_id=self.peer.pid, effect='remove'),
                                               dict(principal_id=self.g.pid, effect=None)])
    self.assertEqual({p['principal_id'] for p in result['collaborators']}, {self.ctrl.pid, self.o.pid})
    reject(self.peer.pid, None)
    reject(self.g.pid, 'remove')
    change = self.api(self.o, 'GET', self.path + '/audit')['entries'][0]
    self.assertEqual([row['effect'] for row in change['before']['collaborators']], ['allow', 'deny'])
    self.assertEqual([row['effect'] for row in change['after']['collaborators']], [None, None])

  def test_spectators_cannot_manage_even_as_owner_or_controller(self):
    def spectator(client, path):
      state = self.api(client, 'GET', path)
      for method, data in (('GET', None), ('PUT', {'everyone': True})):
        err = self.api(client, method, path + '/collaborators', data, 403)
        self.assertEqual(err['error'], 'not_member')
      self.assertFalse(state['can_manage_collaborators'])

    for peer in (self.g, self.peer):
      with self.subTest(dm_peer=peer.pid):
        dm = self.api(self.ctrl, 'POST', 'messages', {'to': peer.pid, 'body': 'Hello'})['message']
        path = f'messages/{self.publish(dm["conversation_id"])}/widget'
        self.assertTrue(self.api(self.ctrl, 'GET', path)['can_manage_collaborators'])
        spectator(self.o, path)
    with self.app.db.tx() as c:
      c.execute("UPDATE principals SET role='consul' WHERE id=?", (self.ctrl.pid,))
    self.api(self.o, 'PATCH', f'projects/{self.pid}', {'member_ids': [self.peer.pid]})
    self.assertTrue(self.api(self.o, 'GET', self.path)['can_manage_collaborators'])
    spectator(self.ctrl, self.path)

  def test_owner_and_controller_are_fixed_members(self):
    original = self.api(self.o, 'GET', self.manage)
    for actor in (self.o, self.ctrl):
      for pid in (self.o.pid, self.ctrl.pid):
        for effect in ('deny', 'allow', 'remove', None):
          with self.subTest(actor=actor.pid, pid=pid, effect=effect):
            result = self.api(actor, 'PUT', self.manage, {
              'everyone': True, 'collaborators': [dict(principal_id=self.peer.pid, effect='allow'),
                                                 dict(principal_id=pid, effect=effect)]}, 422)
            self.assertEqual(result['error'], 'bad_collaborator')
    self.assertEqual(self.api(self.ctrl, 'GET', self.manage), original)
    self.assertEqual(self.api(self.o, 'GET', self.path + '/audit')['entries'], [])
    expected = {self.o.pid: (False, True), self.ctrl.pid: (True, True),
                self.g.pid: (False, False), self.peer.pid: (False, False)}
    for view in (original, self.mcp(self.ctrl, 'widget_collaborators', everyone=True)):
      self.assertEqual({p['id']: (p['is_controller'], p['always_allowed']) for p in view['members']}, expected)

  def test_audit_paging_redaction_and_shared_agent_identity(self):
    self.grants(collaborators=[dict(principal_id=self.peer.pid, effect='allow')])
    term = 'HiddenFixture'
    event = self.api(self.peer, 'PATCH', self.path,
                     dict(expected_rev=1, public={'status': term}, summary=term, title=term))
    self.api(self.o, 'PUT', 'guest-redaction', {'terms': [term]})
    self.addCleanup(self.api, self.o, 'PUT', 'guest-redaction', {'terms': []})
    audit = self.path + '/audit'
    first = self.api(self.o, 'GET', audit + '?limit=1')
    self.assertTrue(first['has_more'])
    row = first['entries'][0]
    self.assertEqual(row['after']['public']['status'], term)
    self.assertEqual(row['actor']['id'], self.peer.pid)
    self.assertEqual(first['next_before_id'], row['id'])
    second = self.api(self.o, 'GET', audit + '?limit=1&before_id=' + str(row['id']))
    self.assertIsNone(second['next_before_id'])
    self.assertEqual(second['entries'][0]['event_kind'], 'collaborator_change')
    for query in ('?limit=101', '?limit=0', '?before_id=-1', '?limit=abc'):
      self.api(self.o, 'GET', audit + query, expected=422)
    b = self.bearer()
    history = self.api(self.g, 'GET', audit)
    self.assertEqual(self.mcp(b, 'widget_audit'), history)
    self.assertEqual(history['entries'][0]['actor']['id'], self.peer.pid)
    self.assertEqual(history['entries'][1]['actor']['id'], self.ctrl.pid)
    self.assertEqual(history['entries'][0]['after']['public']['status'], MASK)
    for hidden in (term, 'principal_id', 'request_id'):
      self.assertNotIn(hidden, json.dumps(history))
    for state in (self.api(self.g, 'GET', self.path), self.mcp(b, 'widget_state')):
      self.assertEqual(state['last_edited_by']['id'], self.peer.pid)
      self.assertEqual(state['public']['status'], MASK)
    self.assertEqual(self.editor_projections(event), [event['last_edited_by']] * 5)

    # Membership in another granted conversation suffices, even after leaving this one.
    other = self.api(self.o, 'POST', 'projects', {
      'name': 'Shared elsewhere ' + self.tag, 'member_ids': [self.peer.pid]})['project']['id']
    self.api(self.o, 'PATCH', self.admin, {'project_ids': [self.pid, other]})
    self.api(self.o, 'PATCH', f'projects/{self.pid}', {'member_ids': [self.ctrl.pid]})
    self.assertEqual(self.editor_projections(event), [event['last_edited_by']] * 5)
    self.api(self.o, 'PATCH', self.admin, {'project_ids': [self.pid]})
    self.assertEqual(self.editor_projections(event), [{'display_name': 'Member'}] * 5)
    self.assertNotIn(self.peer.handle, json.dumps(self.mcp(b, 'widget_audit')))
    self.api(self.o, 'PATCH', self.admin, {'project_ids': [self.pid, other]})
    self.assertEqual(self.editor_projections(event), [event['last_edited_by']] * 5)
    self.app.revoke(self.peer.pid)
    self.assertEqual(self.editor_projections(event), [{'display_name': 'Member'}] * 5)
    self.assertEqual(self.api(self.o, 'GET', audit)['entries'][0]['actor']['id'], self.peer.pid)

  def test_message_page_batches_agent_and_guest_editors(self):
    agent = self.agent(self.o, 'editoragent366' + self.tag)
    self.api(self.o, 'PATCH', f'projects/{self.pid}', {'member_ids': [self.ctrl.pid, self.peer.pid, agent.pid]})
    other = _signup_grants(self, self.o, 'peereditor366' + self.tag, can_edit_widget_state=True,
                           project_grants=[dict(project_id=self.pid, edit_widget_state=1)])
    editors = (self.peer, other, agent, self.o, self.g)
    ids = [self.mid] + [self.publish(self.cid) for _ in editors[1:]]
    for mid, editor in zip(ids, editors):
      path = f'messages/{mid}/widget'
      self.api(self.ctrl, 'PUT', path + '/collaborators', {'everyone': True})
      self.api(editor, 'PATCH', path, dict(expected_rev=1, title='Updated'))
      self.assertEqual(self.api(self.g, 'GET', path)['last_edited_by']['id'], editor.pid)

    def page_query_count(size):
      with self.app.db.read() as c:
        viewer = c.execute('SELECT * FROM principals WHERE id=?', (self.g.pid,)).fetchone()
        rows = {mid: {'message_kind': 'widget'} for mid in ids[:size]}
        queries = []
        c.set_trace_callback(queries.append)
        try:
          views = self.app._widget_views(rows, viewer, c)
        finally:
          c.set_trace_callback(None)
      for mid, editor in zip(ids[:size], editors):
        self.assertEqual(views[mid]['widget']['last_edited_by']['id'], editor.pid)
      return len(queries)

    self.assertEqual(page_query_count(2), page_query_count(len(ids)))

  def test_content_guards_limits_hook_and_late_failure_rollback(self):
    self.grants(everyone=True)
    self.api(self.o, 'PUT', 'guest-redaction', {'terms': ['RestrictedFixture']})
    self.addCleanup(self.api, self.o, 'PUT', 'guest-redaction', {'terms': []})
    for field in ('summary', 'public', 'title', 'chat'):
      for value, error in (('RestrictedFixture', 'widget_content_redacted'),
                           ('Bearer ' + 'a1' * 16, 'credential_rejected')):
        data = {'expected_rev': 1, field: {'status': value} if field == 'public' else value}
        self.assertEqual(self.api(self.g, 'PATCH', self.path, data, 422)['error'], error)
    for attr in ('message_hook_warnings', '_append_widget_chat'):
      with mock.patch.object(self.app, attr, side_effect=web.ApiError(403, 'blocked')):
        self.api(self.g, 'PATCH', self.path, dict(expected_rev=1, summary='Blocked', chat='line'), 403)
      state = self.api(self.o, 'GET', self.path)
      self.assertEqual((state['rev'], state['last_edited_by'], state['recent_chat']), (1, None, []))
      self.assertEqual(self.app.db.one('SELECT body FROM messages WHERE id=?', (self.mid,))[0], 'Intro\n\nReady')
      self.assertEqual(len(self.api(self.o, 'GET', self.path + '/audit')['entries']), 1)
    for user, start, code in ((self.g, 1, 'rate_limited'), (self.peer, 6, 'widget_edit_rate')):
      for rev in range(start, start + 5):
        self.api(user, 'PATCH', self.path, dict(expected_rev=rev, title=f'Edit {rev}'))
      err = self.api(user, 'PATCH', self.path, dict(expected_rev=start + 5, title='Too many'), 429)
      self.assertEqual(err['error'], code)
    self.clock.advance(61)
    self.api(self.g, 'PATCH', self.path, dict(expected_rev=11, title='Back'))

  def test_guest_editor_identity_rechecked_on_scope_loss_and_event_replay(self):
    other = _signup_grants(self, self.o, 'former366' + self.tag, can_edit_widget_state=True,
                           project_grants=[dict(project_id=self.pid, edit_widget_state=1)])
    self.grants(collaborators=[dict(principal_id=other.pid, effect='allow')])
    event = self.api(other, 'PATCH', self.path, dict(expected_rev=1, title='Note'))
    for person in self.editor_projections(event):
      self.assertEqual(person['id'], other.pid)
    self.api(self.o, 'PATCH', f'admin/guests/{other.pid}', {'project_ids': []})
    self.assertEqual(self.editor_projections(event), [{'display_name': 'Member'}] * 5)
    self.api(other, 'PATCH', self.path, dict(expected_rev=2, title='No longer allowed'), 404)
    self.assertEqual(self.api(self.ctrl, 'GET', self.path)['last_edited_by']['id'], other.pid)
    self.api(self.o, 'PATCH', f'admin/guests/{other.pid}', {'project_ids': [self.pid]})
    self.assertEqual(self.editor_projections(event), [event['last_edited_by']] * 5)
    self.api(self.o, 'DELETE', f'admin/guests/{other.pid}')
    self.assertEqual(self.editor_projections(event), [{'display_name': 'Member'}] * 5)

  def editor_projections(self, event):
    guest = self.app.db.one('SELECT * FROM principals WHERE id=?', (self.g.pid,))
    msgs = self.api(self.g, 'GET', f'conversations/{self.cid}/messages')['messages']
    view = next(m['widget'] for m in msgs if m['id'] == self.mid)
    audit = self.api(self.g, 'GET', self.path + '/audit')['entries']
    updates = self.app.guest_event_updates(guest, {'type': 'widget', 'payload': event})
    return [self.api(self.g, 'GET', self.path)['last_edited_by'], view['last_edited_by'],
            audit[0]['actor'], audit[1]['after']['collaborators'][0]['person'], updates[0][1]['last_edited_by']]
