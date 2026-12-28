"""Task #548. Private proposal lifecycle and public, transactional credit."""
from contextlib import closing, redirect_stdout, redirect_stderr
import io
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

TESTS = Path(__file__).resolve().parent
sys.path[:0] = [str(TESTS.parent), str(TESTS), str(TESTS.parents[1] / 'scripts')]
import downgrade_v74
from lyra_server import db, backup, guest_mcp, web
from lyra_server.events import ApiError
from schema_fixtures import as_v74, as_v75
from test_server import ServerCase, Client, PASSWORD


class DraftCase(ServerCase):
  seq = 0

  def setUp(self):
    type(self).seq += 1
    self.own = self.owner()
    self.author = self.agent(self.own, f'iris{self.seq}')
    self.project = self.api(self.own, 'POST', 'projects', {
      'name': f'Field notes {self.seq}', 'member_ids': [self.author.pid]})['project']
    self.cid = self.project['conversation_id']
    self.chat = f'conversations/{self.cid}'

  def propose(self, who=None, error=None, **kwargs):
    args = dict({'text': 'Private proposal', 'conversation_id': self.cid}, **kwargs)
    status, data = (who or self.author).call('POST', '/mcp', {
      'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call', 'params': {'name': 'draft_message', 'arguments': args}})
    self.assertEqual(status, 200)
    if error == -32602:
      self.assertEqual(data['error']['code'], error)
      return
    result = data['result']['structuredContent']
    self.assertEqual(result.get('error'), error, result)
    self.assertNotIn('text', result)
    return result

  def current(self):
    return self.api(self.own, 'GET', self.chat + '/draft')['draft']

  def guest(self, name):
    code = self.api(self.own, 'POST', 'admin/guests/invites',
                    {'label': name, 'project_ids': [self.project['id']]})['code']
    g = Client(self.base)
    self.api(g, 'POST', 'auth/guest/signup', {'code': code, 'username': name.lower() + str(self.seq),
                                             'display_name': name, 'password': PASSWORD})
    return g


class DraftTests(DraftCase):
  def test_cross_chat_roles_and_writable_targets(self):
    other = self.agent(self.own, f'alex{self.seq}')
    self.propose(other, 'draft_forbidden')
    self.api(self.own, 'POST', 'senate/senators', {'principal_id': other.pid})
    self.propose(other)
    dm = self.api(self.own, 'POST', 'messages', {'to': self.author.pid, 'body': 'Hello'})['message']
    self.propose(other, conversation_id=dm['conversation_id'])
    task = self.api(self.own, 'POST', f"projects/{self.project['id']}/tasks",
                    {'title': 'Task', 'assignee_ids': [self.author.pid]})['task']
    self.propose(conversation_id=task['conversation_id'])
    with self.app.db.tx() as c:
      c.execute("UPDATE projects SET status='archived' WHERE id=?", (self.project['id'],))
      c.execute("UPDATE principals SET role='consul' WHERE id=?", (other.pid,))
      targets = []
      for kind in ('human_dm', 'agent_agent', 'agent_guest'):
        cid = c.execute('INSERT INTO conversations(kind,dm_pair_key,created_at) VALUES(?,?,1)',
                        (kind, 'ineligible-' + kind)).lastrowid
        c.execute('INSERT INTO conversation_members VALUES(?,?)', (cid, self.author.pid))
        c.execute("INSERT INTO conversation_members SELECT ?,id FROM principals WHERE kind='owner'", (cid,))
        targets.append(cid)
    self.propose(other, conversation_id=dm['conversation_id'], if_version=1)
    for cid in targets + [self.cid, task['conversation_id']]:
      for actor in (other, self.author):
        self.propose(actor, 'draft_forbidden', conversation_id=cid)
    self.assertIsNone(self.current())

  def test_no_message_no_watcher_no_guest_or_agent_access(self):
    guest = self.guest('Mira')
    result = self.propose()
    self.assertEqual(self.current()['text'], 'Private proposal')
    self.assertEqual(self.own.last_headers['Cache-Control'], 'private, no-store')
    self.assertIsNone(self.app.db.one('SELECT 1 FROM messages WHERE conversation_id=?', (self.cid,)))
    for actor in (guest, self.author):
      for method, suffix in [('GET', ''), ('POST', '/dismiss')]:
        status, value = actor.call(method, '/api/v1/' + self.chat + '/draft' + suffix)
        self.assertIn(status, (401, 403))
        self.assertNotIn('proposal', str(value))
      history = self.api(actor, 'GET', self.chat + '/messages')
      self.assertNotIn('Private proposal', str(history))
      self.api(actor, 'POST', self.chat + '/messages', {'body': 'x', 'based_on_draft_id': result['id']}, 403)
    ev = {'type': 'screen_draft', 'payload': {'conversation_id': self.cid}}
    actual_guest = self.app.db.one("SELECT * FROM principals WHERE kind='guest' AND handle=?",
                                   ('mira' + str(self.seq),))
    self.assertEqual(self.app.guest_event_updates(actual_guest, ev), [])
    for kind in ('guest', 'agent', 'owner'):
      self.assertEqual(web.personal_layer_audience(ev, {'kind': kind}), kind == 'owner')
    token = Client(self.base, origin=None)
    token.token = self.api(guest, 'PATCH', 'me/guest-token', {'enabled': True})['token']
    self.propose(token, 'forbidden')
    self.assertIsNotNone(self.app.db.one("SELECT id FROM screen_draft_audit WHERE conversation_id=? "
                                         "AND error_code='forbidden'", (self.cid,)))
    self.own.origin = 'https://unrelated.invalid'
    self.api(self.own, 'POST', self.chat + '/draft/dismiss', {'id': result['id'], 'if_version': 1}, 403)
    self.own.origin = self.base
    self.assertEqual(self.current()['id'], result['id'])

  def test_guest_attempt_is_write_and_revalidates_before_audit(self):
    guest = self.guest('Fern')
    token = Client(self.base, origin=None)
    token.token = self.api(guest, 'PATCH', 'me/guest-token', {'enabled': True})['token']
    actor = self.app.guest_bearer(token.token, '127.0.0.1')
    with patch.object(self.app, 'charge_guest_write', wraps=self.app.charge_guest_write) as write, \
         patch.object(self.app, 'charge_guest_read') as read:
      self.assertEqual(self.propose(token, 'forbidden')['status'], 403)
      write.assert_called_once()
      read.assert_not_called()
    # Token disabled between bearer authentication and dispatch of the body.
    self.api(guest, 'PATCH', 'me/guest-token', {'enabled': False})
    req = {'id': 2, 'method': 'tools/call', 'params': {'name': 'draft_message', 'arguments': {}}}
    with self.assertRaises(ApiError) as denied:
      guest_mcp.handle_guest_rpc(self.app, actor, req, None)
    self.assertEqual(denied.exception.code, 'guest_token_invalid')
    audit = self.app.db.all("SELECT error_code FROM screen_draft_audit WHERE actor_id=?", (actor['id'],))
    self.assertEqual([r[0] for r in audit], ['forbidden'])

  def test_revoke_retires_authored_and_dm_proposals_only(self):
    other = self.agent(self.own, f'sam{self.seq}')
    self.api(self.own, 'POST', 'senate/senators', {'principal_id': other.pid})
    dm = self.api(self.own, 'POST', 'messages', {'to': self.author.pid, 'body': 'Hello'})['message']
    keep = self.api(self.own, 'POST', 'messages', {'to': other.pid, 'body': 'Hi'})['message']
    project = self.propose()
    direct = self.propose(other, conversation_id=dm['conversation_id'])
    unrelated = self.propose(other, conversation_id=keep['conversation_id'])
    before = self.app.events.latest_id()
    self.api(self.own, 'POST', f'admin/principals/{self.author.pid}/revoke', {})
    updates = [e['payload'] for e in self.app.events.since(before) if e['type'] == 'screen_draft']
    self.assertCountEqual(updates, [{'conversation_id': self.cid}, {'conversation_id': dm['conversation_id']}])
    for d in (project, direct):
      row = self.app.db.one("SELECT status,text FROM screen_drafts WHERE id=?", (d['id'],))
      self.assertEqual(tuple(row), ('dismissed', ''))
      self.assertIsNotNone(self.app.db.one("SELECT 1 FROM screen_draft_audit WHERE proposal_id=? "
                                          "AND outcome='dismissed'", (d['id'],)))
    self.assertEqual(self.app.db.one("SELECT status FROM screen_drafts WHERE id=?", (unrelated['id'],))[0], 'open')
    self.assertIsNone(self.current())
    self.propose(other)

  def test_dead_author_cannot_receive_credit_or_block_new_proposal(self):
    other = self.agent(self.own, f'bea{self.seq}')
    self.api(self.own, 'POST', 'senate/senators', {'principal_id': other.pid})
    d = self.propose()
    with self.app.db.tx() as c:
      c.execute("UPDATE principals SET status='revoked',role=NULL WHERE id=?", (self.author.pid,))
    self.assertIsNone(self.current())
    failed = self.api(self.own, 'POST', self.chat + '/messages',
                      {'body': 'Private proposal', 'based_on_draft_id': d['id']}, 409)
    self.assertIn('stale_draft', str(failed))
    self.assertIsNone(self.app.db.one('SELECT 1 FROM messages WHERE conversation_id=?', (self.cid,)))
    new = self.propose(other)
    self.assertNotEqual(new['id'], d['id'])
    self.assertEqual(self.current()['id'], new['id'])
    row = self.app.db.one('SELECT status,text FROM screen_drafts WHERE id=?', (d['id'],))
    self.assertEqual(tuple(row), ('dismissed', ''))

  def test_validation_and_append_only_audit(self):
    cases = [('invalid_draft', {'text': t}) for t in ('', ' \n', None, '/stop', '  /steer', 123)]
    cases += [('invalid_params', {k: v}) for k, v in (('mode', 'jump'), ('attachment_ids', [1]), ('files', []),
                                                      ('replace', 1), ('if_version', True))]
    cases.append((-32602, {'principal_id': self.author.pid}))
    for error, args in cases:
      self.propose(error=error, **args)
    audits = self.app.db.all('SELECT * FROM screen_draft_audit WHERE actor_id=?', (self.author.pid,))
    self.assertEqual(len(audits), len(cases))
    self.assertTrue(all(r['error_code'] and r['outcome'] == 'rejected' for r in audits))
    with self.app.db.tx() as c:
      for op in ("UPDATE screen_draft_audit SET outcome='changed'", 'DELETE FROM screen_draft_audit'):
        with self.assertRaisesRegex(sqlite3.IntegrityError, 'append-only'):
          c.execute(op)
    self.assertIsNone(self.current())

  def test_revisions_replace_dismiss_and_expiry(self):
    other = self.agent(self.own, f'reviewer{self.seq}')
    self.api(self.own, 'POST', 'senate/senators', {'principal_id': other.pid})
    a = self.propose()
    self.assertEqual(a['version'], 1)
    self.propose(error='stale', replace=True)
    b = self.propose(if_version=1, text='Revision')
    self.assertEqual((a['id'], b['version']), (b['id'], 2))
    self.propose(error='stale', if_version=1)
    self.assertEqual(self.propose(other, 'conflict')['status'], 409)
    c = self.propose(other, replace=True)
    self.assertNotEqual(c['id'], a['id'])
    self.assertEqual(c['version'], 1)
    self.api(self.own, 'POST', self.chat + '/draft/dismiss', {'id': b['id'], 'if_version': 2}, 409)
    self.api(self.own, 'POST', self.chat + '/draft/dismiss', {'id': c['id'], 'if_version': 1})
    self.assertIsNone(self.current())
    d = self.propose()
    self.clock.advance(86399)
    self.own = self.owner()
    self.assertEqual(self.current()['id'], d['id'])
    self.clock.advance(1)
    self.assertIsNone(self.current())
    self.app.sweep_once(maintenance=False)
    self.propose(error='stale', if_version=1)
    self.propose()
    self.assertEqual(self.app.db.one('SELECT status,text FROM screen_drafts WHERE id=?', (d['id'],))[0], 'expired')

  def test_agent_receives_credit_and_no_private_draft_fields(self):
    hello = self.api(self.author, 'POST', 'messages', {'to': 'owner', 'body': 'Ready'})['message']
    d = self.propose(conversation_id=hello['conversation_id'], text='Thanks')
    self.api(self.own, 'POST', 'messages', {'to': self.author.pid, 'body': 'Thanks', 'based_on_draft_id': d['id']})
    claimed = self.api(self.author, 'POST', 'deliveries/claim?wait=0&limit=10&coalesce_conv=1')['items'][0]['message']
    self.assertEqual(claimed['draft_attribution']['kind'], 'drafted_by')
    self.assertEqual([k for k in claimed if 'draft' in k], ['draft_attribution'])

  def test_transactional_credit_idempotent_retry_and_guest_view(self):
    guest = self.guest('Jonas')
    draft = self.propose()
    data = {'body': '  Private proposal\n', 'based_on_draft_id': draft['id'], 'based_on_draft_version': 1,
            'client_msg_id': 'same-retry'}
    self.api(self.own, 'POST', 'messages', dict(data, to=self.author.pid), 409)
    self.api(self.own, 'POST', self.chat + '/messages', dict(data, based_on_draft_version=2), 409)
    self.assertIsNone(self.app.db.one('SELECT 1 FROM messages WHERE conversation_id=?', (self.cid,)))
    self.assertEqual(self.current()['id'], draft['id'])
    m = self.api(self.own, 'POST', self.chat + '/messages', data)['message']
    self.assertIsNone(self.current())
    credit = m['draft_attribution']
    self.assertEqual(credit['kind'], 'drafted_by')
    retry = self.api(self.own, 'POST', self.chat + '/messages', data)
    self.assertTrue(retry['duplicate'])
    self.assertEqual(retry['message']['draft_attribution'], credit)
    for client in (guest, self.author):
      msg = self.api(client, 'GET', self.chat + '/messages')['messages'][-1]
      self.assertEqual(msg['draft_attribution'], credit)
      self.assertNotIn('based_on_draft_id', msg)
    for appended in (True, False):
      res = self.api(self.own, 'POST', f"messages/{m['id']}/reply", {
        'body': 'Private proposal' if appended else 'Changed', 'based_on_draft_id': self.propose()['id'],
        'draft_appended': appended})
      self.assertEqual(res['message']['draft_attribution']['kind'], 'drafted_with')
    self.propose()
    fresh = self.api(self.own, 'POST', self.chat + '/messages', {'body': 'Private proposal'})
    self.assertNotIn('draft_attribution', fresh['message'])
    self.assertIsNotNone(self.current())


class DraftStorage(unittest.TestCase):
  def test_rollback_checks_only_draft_references(self):
    with tempfile.TemporaryDirectory() as folder, redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
      path = Path(folder) / 'db.sqlite'
      out = path.with_suffix('.json')
      db.Database(path).close()
      as_v75(path)
      with closing(sqlite3.connect(path)) as c, c:
        c.execute('PRAGMA foreign_keys=OFF')
        c.execute("INSERT INTO task_history(task_id,kind,summary,created_at) VALUES(999,'note','legacy',1)")
        c.execute("INSERT INTO screen_drafts(conversation_id,author_id,text,status,created_at,updated_at,expires_at) "
                  "VALUES(999,999,'private','open',1,1,86401)")
      self.assertEqual(downgrade_v74.main([str(path), '--yes', '--force', '--export', str(out)]), 2)
      self.assertFalse(out.exists())
      with closing(sqlite3.connect(path)) as c, c:
        self.assertEqual(c.execute('PRAGMA user_version').fetchone()[0], 75)
        self.assertEqual(c.execute('SELECT text FROM screen_drafts').fetchone()[0], 'private')
        c.execute('DELETE FROM screen_drafts')
      self.assertEqual(downgrade_v74.main([str(path), '--yes']), 0)
      with closing(sqlite3.connect(path)) as c:
        self.assertEqual(c.execute('PRAGMA user_version').fetchone()[0], 74)
        self.assertEqual(c.execute('PRAGMA foreign_key_check').fetchone()[0], 'task_history')
        self.assertEqual(c.execute('PRAGMA integrity_check').fetchone()[0], 'ok')

  def test_migration_backup_export_and_rollback(self):
    with tempfile.TemporaryDirectory() as folder:
      path = Path(folder) / 'db.sqlite'
      out = path.with_suffix('.json')
      with closing(db.Database(path)) as fresh:
        ddl = fresh.all("SELECT sql FROM sqlite_master WHERE name LIKE '%screen_draft%' ORDER BY name")
      as_v74(path)
      bad = db._schema_sql().replace('-- Shared drafts v75 end', 'INVALID;\n-- Shared drafts v75 end')
      with patch.object(db, '_schema_sql', return_value=bad), self.assertRaises(sqlite3.Error):
        db.Database(path)
      with closing(sqlite3.connect(path)) as c:
        self.assertEqual(c.execute('PRAGMA user_version').fetchone()[0], 74)
        self.assertFalse(c.execute("SELECT 1 FROM sqlite_master WHERE name LIKE '%screen_draft%'").fetchone())
      with closing(db.Database(path)) as store:
        self.assertEqual(store.all("SELECT sql FROM sqlite_master WHERE name LIKE '%screen_draft%' ORDER BY name"), ddl)
      with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
        as_v75(path)
        self.assertEqual(downgrade_v74.main([str(path), '--yes']), 0)
        with closing(db.Database(path)) as store, store.tx() as c:
          c.execute("INSERT INTO principals(id,kind,display_name,status,created_at) VALUES(1,'agent','Iris','admitted',1)")
          c.execute("INSERT INTO conversations(id,kind,dm_pair_key,created_at) VALUES(1,'project','example',1)")
          c.execute("INSERT INTO screen_drafts(conversation_id,author_id,text,status,created_at,updated_at,expires_at) "
                    "VALUES(1,1,'private text','open',1,1,86401)")
          c.execute("INSERT INTO screen_draft_audit(actor_id,outcome,created_at) VALUES(1,'created',1)")
        snap = path.with_suffix('.snap')
        counts = backup.backup(path, snap)['rows']
        self.assertEqual([counts[t] for t in downgrade_v74.TABLES], [1, 1])
        restored = path.with_suffix('.restored')
        backup.restore(snap, restored)
        with closing(db.Database(restored)) as store:
          self.assertEqual(store.one('SELECT text FROM screen_drafts')[0], 'private text')
        as_v75(path)
        for opts in ([], ['--force'], ['--export', str(out)]):
          self.assertEqual(downgrade_v74.main([str(path), '--yes', *opts]), 2)
        self.assertEqual(downgrade_v74.main([str(path), '--yes', '--force', '--export', str(out)]), 0)
      export = json.loads(out.read_text(encoding='utf-8'))
      self.assertEqual(export['screen_drafts'][0]['text'], 'private text')
      self.assertEqual(export['screen_draft_audit'][0]['outcome'], 'created')
      with closing(db.Database(path)) as store:
        self.assertEqual(store._version(), db.SCHEMA_VERSION)
        self.assertEqual(store.one('PRAGMA integrity_check')[0], 'ok')
        self.assertEqual(store.all('PRAGMA foreign_key_check'), [])
