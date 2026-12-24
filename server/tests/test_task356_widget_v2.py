"""Widget chat is public to conversation readers, independent of the delivery queue."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, redirect_stdout
import io
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from schema_fixtures import as_v48, as_v49
from test_guest_federation_b1 import _GuestFederationBase, TRUSTED_HOME
from test_server import Client, PASSWORD
from lyra_server import backup, cli, config, db
from lyra_server.core import Lyra
from lyra_server.events import ApiError
from lyra_server.guest_stream import GuestStream
from lyra_server.mcp_tools import JsonRpcError
from lyra_server.starter_skills import STARTER_SKILLS


class StarterTests(unittest.TestCase):
  def test_seed_cli_default_opt_out_and_preservation(self):
    slugs = ['lyra-question-cards', 'lyra-html-widgets']
    for opt_out in (False, True):
      with self.subTest(opt_out=opt_out), tempfile.TemporaryDirectory() as tmp:
        settings = config.validate(config.load(env={'LYRA_DATA_DIR': tmp, 'LYRA_PORT': '0'}))

        def command(*args):
          out = io.StringIO()
          with mock.patch.object(cli, '_settings', return_value=settings), redirect_stdout(out), \
               mock.patch.object(sys, 'stdin', io.StringIO(PASSWORD + '\n')):
            self.assertEqual(cli.main(args), 0)
          return json.loads(out.getvalue())

        app = Lyra(settings)
        try:
          with self.assertRaisesRegex(RuntimeError, 'Owner'):
            app.seed_starter_skills()
        finally:
          app.db.close()
        command('init-admin', '--username', 'owner', '--password-stdin', *(['--no-starter-skills'] if opt_out else []))
        with closing(db.Database(settings.db_path)) as store:
          self.assertEqual(store.one('SELECT count(*) FROM skills')[0], 0 if opt_out else 2)
        self.assertEqual(command('seed-skills'), dict(seeded=slugs if opt_out else [], skipped=[] if opt_out else slugs))
        with closing(db.Database(settings.db_path)) as store:
          owner = store.one("SELECT id FROM principals WHERE kind='owner'")[0]
          skills = store.all("SELECT * FROM skills WHERE scope='org' AND scope_id IS NULL ORDER BY id")
          self.assertEqual([r['slug'] for r in skills], slugs)
          for row, spec in zip(skills, STARTER_SKILLS):
            self.assertEqual({k: row[k] for k in spec}, spec)
            self.assertEqual((row['author_id'], row['updated_by_id'], row['status'], row['version']),
                             (owner, owner, 'active', 1))
          for term in ('LyraWidget.avatars', '--lw-full-h', 'LyraWidget.chat', 'widget_chat_list', 'widget-chat'):
            self.assertIn(term, skills[1]['body'])
          with store.tx() as c:
            c.execute("UPDATE skills SET status='archived' WHERE slug=?", (slugs[0],))
            c.execute("UPDATE skills SET body='Edited',version=2 WHERE slug=?", (slugs[1],))
        self.assertEqual(command('seed-skills'), dict(seeded=[], skipped=slugs))
        with closing(db.Database(settings.db_path)) as store:
          self.assertEqual(store.one("SELECT revision FROM skill_revisions WHERE bucket='org'")[0], 2)
          self.assertEqual(store.one('SELECT status FROM skills WHERE slug=?', (slugs[0],))[0], 'archived')
          self.assertEqual(tuple(store.one('SELECT body,version FROM skills WHERE slug=?', (slugs[1],))), ('Edited', 2))
          with store.tx() as c:
            c.execute("UPDATE skills SET status='proposed' WHERE slug=?", (slugs[1],))
        self.assertEqual(command('seed-skills'), dict(seeded=[], skipped=slugs))

  def test_upgrade_from_48(self):
    with tempfile.TemporaryDirectory() as tmp:
      path = Path(tmp) / 'db.sqlite'
      with closing(db.Database(path)) as store:
        self.assertEqual(store._version(), 66)
        sql = [tuple(r) for r in store.all("SELECT name,sql FROM sqlite_master WHERE name LIKE '%widget_chat%' ORDER BY name")]
      as_v48(path)
      for _ in range(2):
        with closing(db.Database(path)) as store:
          self.assertEqual(store._version(), 66)
          self.assertEqual([tuple(r) for r in store.all(
            "SELECT name,sql FROM sqlite_master WHERE name LIKE '%widget_chat%' ORDER BY name")], sql)
          self.assertIsNone(store.one('PRAGMA foreign_key_check'))


class WidgetChatTests(_GuestFederationBase):
  def setUp(self):
    super().setUp()
    self.o = self.owner()
    self.ctrl = self.agent(self.o, 'chat' + str(int(self.clock())))
    self.p = self.api(self.o, 'POST', 'projects', dict(name=self._testMethodName, member_ids=[self.ctrl.pid]))['project']
    self.cid = self.p['conversation_id']
    self.spec = dict(mode='live', title='Widget', summary='Ready', html='<p>Example</p>')
    self.mid = self.publish()
    self.path = f'messages/{self.mid}/widget'
    self.chat = self.path + '/chat'

  def publish(self, **changes):
    return self.api(self.ctrl, 'POST', f'conversations/{self.cid}/widgets', dict(self.spec, **changes), 201)['message']['id']

  def post(self, text, expected=201, actor=None):
    return self.api(actor or self.o, 'POST', self.chat, {'body': text}, expected)

  def test_silent_retention_validation_and_paging(self):
    static = self.publish(mode='static')
    url = f'messages/{static}/widget'
    self.assertEqual(self.api(self.o, 'GET', url)['recent_chat'], [])
    self.assertEqual(self.api(self.o, 'POST', url + '/chat', {'body': 'no'}, 409)['error'], 'widget_not_live')
    for bad in (' ', '', 1, None, 'a\0b', '界' * 301):
      self.post(bad, 422)
    with self.assertRaises(ApiError):
      self.app.widget_chat_send(self.app.owner_principal(), self.mid, {'body': '\ud800'})
    self.assertEqual(self.post('Bearer ' + 'a7' * 15, 422)['error'], 'credential_rejected')
    self.api(self.o, 'POST', self.chat, {'body': 'hi', 'sender_id': 1}, 422)
    for query in ('limit=0', 'limit=101', 'limit=1.1', 'after_id=-1', 'after_id=', 'after_id=9223372036854775808'):
      self.api(self.o, 'GET', self.chat + '?' + query, expected=422)

    def counts():
      return [self.app.db.one(f'SELECT count(*) FROM {t}')[0] for t in ('messages', 'message_deliveries', 'widget_actions')]

    before = counts()
    owner = self.app.owner_principal()
    with mock.patch.object(self.app, 'delivery_cv_notify') as wake:
      self.assertEqual(self.post('  ' + '界' * 300 + ' ')['message']['body'], '界' * 300)
      for i in range(1, 105):
        if i % 5 == 0:
          self.clock.advance(10)
        self.app.widget_chat_send(owner, self.mid, {'body': str(i)})
      self.assertEqual(self.post('over', 429)['error'], 'widget_chat_rate')
      self.post('second sender', actor=self.ctrl)
      wake.assert_not_called()
    self.assertEqual(before, counts())
    self.assertEqual(self.app.db.one('SELECT count(*) FROM widget_chat_messages WHERE widget_message_id=?', (self.mid,))[0], 100)
    lines = self.api(self.o, 'GET', self.chat + '?limit=100')['messages']
    self.assertEqual([m['body'] for m in lines], [str(i) for i in range(6, 105)] + ['second sender'])
    self.assertEqual(self.api(self.o, 'GET', self.chat)['messages'], lines[-50:])
    self.assertEqual(self.api(self.ctrl, 'GET', self.path)['recent_chat'], lines[-20:])
    self.assertEqual(self.api(self.o, 'GET', self.chat + '?after_id=0&limit=2')['messages'], lines[:2])
    self.assertEqual(self.api(self.o, 'GET', self.chat + f"?after_id={lines[91]['id']}&limit=2")['messages'], lines[92:94])
    self.assertEqual(set(lines[-1]), {'id', 'widget_message_id', 'sender', 'created_at', 'body'})
    self.assertEqual(set(lines[-1]['sender']), {'id', 'kind', 'handle', 'display_name'})
    self.assertEqual(lines[-1]['sender']['id'], self.ctrl.pid)
    self.assertEqual(self.api(self.o, 'GET', self.path)['rev'], 1)
    sibling = self.publish()
    self.api(self.o, 'POST', f'messages/{sibling}/widget/chat', {'body': 'separate'}, 201)
    self.assertEqual(self.api(self.o, 'GET', self.chat + '?limit=100')['messages'], lines)

  def test_action_retry_patch_farewell_and_atomic_failure(self):
    start = self.app.events.latest_id()
    action = dict(action='mark', expected_rev=1, client_action_id='key', chat='Here')
    send = self.path + '/actions'
    self.api(self.o, 'POST', send, dict(action, chat=''), 422)
    first = self.api(self.o, 'POST', send, action, 202)
    self.assertEqual(self.api(self.o, 'POST', send, action, 202), first)
    for change in (dict(action, chat='Changed'), {k: v for k, v in action.items() if k != 'chat'}):
      self.assertEqual(self.api(self.o, 'POST', send, change, 409)['error'], 'client_action_id_conflict')
    self.api(self.o, 'POST', send, dict(action, client_action_id='busy'), 409)
    end = dict(expected_rev=1, ended=True, chat='Bye', ack_actions=[first['action']['id']])
    self.api(self.o, 'PATCH', self.path, end, 403)
    self.api(self.ctrl, 'PATCH', self.path, dict(end, expected_rev=2), 409)
    self.api(self.ctrl, 'PATCH', self.path, dict(end, chat='x'*301), 422)
    self.assertEqual(self.api(self.o, 'GET', self.path)['my_action']['status'], 'pending')
    self.api(self.ctrl, 'PATCH', self.path, end)
    self.assertEqual(self.post('Too late', 409)['error'], 'widget_ended')
    lines = self.api(self.o, 'GET', self.chat)['messages']
    self.assertEqual([m['body'] for m in lines], ['Here', 'Bye'])
    self.assertEqual(self.api(self.o, 'GET', self.path)['recent_chat'], lines)
    events = [e['payload'] for e in self.app.events.since(start) if e['type'] == 'widget_chat']
    self.assertEqual([e['chat_id'] for e in events], [m['id'] for m in lines])
    self.assertEqual(set(events[0]), {'conversation_id', 'message_id', 'chat_id', 'sender', 'body', 'created_at'})
    self.assertEqual(self.api(self.o, 'POST', send, action, 202)['action']['status'], 'applied')

  def test_quota_is_atomic_shared_and_independent_of_pruning(self):
    owner = self.app.owner_principal()

    def write(i):
      try:
        self.app.widget_chat_send(owner, self.mid, {'body': str(i)})
        return 'sent'
      except ApiError as e:
        return e.code

    with ThreadPoolExecutor(max_workers=6) as pool:
      self.assertCountEqual(pool.map(write, range(9)), ['sent'] * 5 + ['widget_chat_rate'] * 4)
    action = dict(action='mark', expected_rev=1, client_action_id='quota', chat='Blocked')
    self.api(self.o, 'POST', self.path + '/actions', action, 429)
    self.assertIsNone(self.api(self.o, 'GET', self.path)['my_action'])
    self.assertIsNone(self.app.db.one('SELECT id FROM messages WHERE widget_message_id=?', (self.mid,)))
    # Emulate eviction by other viewers. Rate accounting must not depend on visible lines.
    with self.app.db.tx() as c:
      c.execute('DELETE FROM widget_chat_messages WHERE widget_message_id=?', (self.mid,))
    self.post('still capped', 429)
    self.clock.advance(10)
    self.api(self.o, 'POST', self.path + '/actions', action, 202)
    for i in range(5):
      self.post(str(i), actor=self.ctrl)
    self.api(self.ctrl, 'PATCH', self.path, dict(expected_rev=1, chat='capped', ended=True), 429)
    self.assertEqual(self.api(self.o, 'GET', self.path)['rev'], 1)

  def test_guest_read_write_scope_redaction_and_replay(self):
    guest = self._signup(self.o, 'chatreader', project_ids=[self.p['id']])
    other = self._signup(self.o, 'chatother')
    shell, login = self._shell_login(guest.username)
    self.assertTrue(login['capabilities']['widget_v2'])
    self.assertTrue(self.api(shell, 'GET', 'me')['capabilities']['widget_v2'])
    rest = Client(self.base, origin=None)
    rest.token = self.api(guest, 'PATCH', 'me/guest-token', {'enabled': True})['token']
    self.assertNotIn('widget_v2', self.api(rest, 'GET', 'me')['capabilities'])
    self.assertEqual(self.post('no', 403, rest)['error'], 'guest_token_read_only')
    for method, data in (('GET', None), ('POST', {'body': 'hi'})):
      missing = self.api(other, method, 'messages/99999999/widget/chat', data, 404)
      self.assertEqual(missing['error'], 'not_found')
      self.assertEqual(self.api(other, method, self.chat, data, 404), missing)
    term = 'HostOnlyAlias'
    self.api(self.o, 'PUT', 'guest-redaction', {'terms': [term, 'agent', self.ctrl.handle]})
    self.addCleanup(self.api, self.o, 'PUT', 'guest-redaction', {'terms': []})
    with self.app.db.tx() as c:
      c.execute('UPDATE principals SET display_name=? WHERE id=?', (term, self.ctrl.pid))
    start = self.app.events.latest_id()
    body = ' '.join([term, 'agent', '/'.join(('', 'Users', 'tester', 'note'))])
    self.assertEqual(self.post(body, actor=self.ctrl)['message']['body'], body)
    for client in (guest, shell, rest):
      line = self.api(client, 'GET', self.chat)['messages'][-1]
      self.assertEqual(line['sender']['kind'], 'agent')
      self.assertEqual(line['sender']['handle'], '<redacted>')
      self.assertEqual(line['sender']['display_name'], '<redacted>')
      self.assertNotIn('agent', line['body'])
      self.assertNotIn(term, line['body'])
      self.assertNotIn('tester', line['body'])
    for client in (guest, shell):
      recent = self.api(client, 'GET', self.path)['recent_chat'][-1]
      self.assertEqual(recent['sender']['kind'], 'agent')
      self.assertEqual(recent, line)
    principal = self.app.guest_shell_bearer(shell.token, TRUSTED_HOME, '127.0.0.1')
    stream = GuestStream(self.app, principal, shell.token, True, auth_mode='shell_bearer')
    with self.app.db.read():
      stream.prime(self.app.events.session_seq)
    active, frames = stream.process(self.app.events.since(start), self.app.events.session_seq)
    self.assertTrue(active)
    updates = [payload for _, kind, payload in frames if kind == 'widget_chat']
    self.assertEqual(len(updates), 1)
    self.assertEqual(updates[0]['body'], line['body'])
    self.assertEqual(updates[0]['sender']['kind'], 'agent')
    self.assertEqual(updates[0]['sender'], line['sender'])
    self.assertEqual(updates[0]['message_id'], self.mid)
    self.assertNotIn(term, str(updates))
    self.assertEqual(self.post(term, actor=shell)['message']['body'], '<redacted>')
    self.api(self.o, 'PATCH', f'admin/guests/{guest.pid}', {'api_ceiling': 'read_post'})
    self.post('allowed', actor=rest)
    self.api(self.o, 'PATCH', f'admin/guests/{guest.pid}', {'project_ids': []})
    for client in (shell, guest, rest):
      self.api(client, 'GET', self.chat, expected=404)
      self.post('revoked', 404, client)

  def test_guest_budgets_across_chat_and_posts(self):
    guest = self._signup(self.o, 'chatmeter', project_ids=[self.p['id']], can_message_agents=True)
    shell, _ = self._shell_login(guest.username)
    for i in range(4):
      self.post(str(i), actor=shell)
    self.clock.advance(11)
    self.api(guest, 'POST', f'conversations/{self.cid}/widgets', dict(self.spec, mode='static'), 201)
    self.assertEqual(self.post('over', 429, shell)['error'], 'rate_limited')
    self.clock.advance(61)
    other = self.api(self.o, 'POST', 'projects', {'name': 'more posts'})['project']['conversation_id']
    for n in (10, 50):
      with self.app.db.tx() as c:
        c.executemany("INSERT INTO messages(conversation_id,sender_id,recipient_id,priority,body,source,mode,state,created_at) "
                      "VALUES(?,?,?,0,'post','guest_mcp','queue','waiting',?)",
                      [(other, guest.pid, self.ctrl.pid, self.clock())] * n)
      self.post('over', 429, shell)
      self.clock.advance(61)
    self.post('hourly', 429, guest)
    self.clock.advance(3601)
    self.post('again', actor=shell)
    for i in range(3):
      self.post(str(i), actor=guest)
    # With one slot left, a two-entry write fails atomically. A single action still fits.
    request = dict(action='mark', client_action_id='meter', expected_rev=1)
    self.api(shell, 'POST', self.path + '/actions', dict(request, chat='extra'), 429)
    self.assertIsNone(self.api(shell, 'GET', self.path)['my_action'])
    self.api(shell, 'POST', self.path + '/actions', request, 202)
    self.assertNotIn('extra', [m['body'] for m in self.api(shell, 'GET', self.chat)['messages']])

  def test_backup_and_reversible_rollback(self):
    line = self.post('preserved')['message']
    with tempfile.TemporaryDirectory() as tmp:
      root = Path(tmp)
      snap, path = root / 'snapshot.sqlite', root / 'copy' / 'lyra.sqlite'
      result = backup.backup(self.settings.db_path, snap)
      self.assertGreaterEqual(result['rows']['widget_chat_messages'], 1)
      backup.restore(snap, path)
      as_v49(path)
      script = Path(__file__).resolve().parents[2] / 'scripts' / 'downgrade_v48.py'
      for flag, version in (('--dry-run', '49'), ('--yes', '48')):
        proc = subprocess.run([sys.executable, str(script), str(path), flag], capture_output=True, text=True, timeout=20)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        with closing(sqlite3.connect(path)) as c:
          self.assertEqual(c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0], version)
          table = 'widget_chat_messages' if version == '49' else 'v49_widget_chat_messages'
          self.assertEqual(c.execute(f'SELECT body FROM {table} WHERE id=?', (line['id'],)).fetchone()[0], 'preserved')
      with closing(db.Database(path)) as store:
        self.assertEqual(store._version(), 66)
        self.assertEqual(store.one('SELECT body FROM widget_chat_messages WHERE id=?', (line['id'],))[0], 'preserved')
        self.assertIsNotNone(store.one('SELECT 1 FROM widget_chat_receipts WHERE chat_id=?', (line['id'],)))
        self.assertIsNone(store.one('PRAGMA foreign_key_check'))
        with store.tx() as c:
          c.execute('DELETE FROM widget_states WHERE message_id=?', (self.mid,))
          self.assertIsNone(c.execute('SELECT 1 FROM widget_chat_messages WHERE id=?', (line['id'],)).fetchone())

  def _mcp(self, agent, name, **fields):
    actor = self.app.db.one('SELECT * FROM principals WHERE id=?', (agent.pid,))
    req = dict(id=1, method='tools/call', jsonrpc='2.0', params=dict(name=name, arguments=fields))
    return self.app.mcp_handle_rpc(actor, req)[2]['result']['structuredContent']

  def test_controller_patch_rechecks_agent_guest_scope(self):
    for account, status, code in (('scopegone', 403, 'no_shared_scope'),
                                  ('disabledpeer', 409, 'recipient_not_admitted')):
      guest = self._signup(self.o, account, project_ids=[self.p['id']])
      dm = self.api(self.ctrl, 'POST', 'messages', {'to': guest.pid, 'body': 'Hello'})['message']
      path = f"conversations/{dm['conversation_id']}/widgets"
      mids = [self.api(self.ctrl, 'POST', path, self.spec, 201)['message']['id'] for _ in range(2)]
      admin = f'admin/guests/{guest.pid}'
      if account == 'scopegone':
        self.api(self.o, 'PATCH', admin, {'project_ids': []})
      else:
        self.api(self.o, 'DELETE', admin)
      for transport, mid in zip(('HTTP', 'MCP'), mids):
        with self.subTest(account=account, transport=transport):
          patch = dict(expected_rev=1, chat='Blocked', ended=True)
          if transport == 'HTTP':
            error = self.api(self.ctrl, 'PATCH', f'messages/{mid}/widget', patch, status)
          else:
            error = self._mcp(self.ctrl, 'widget_state', message_id=mid, **patch)
            self.assertEqual(error.get('status'), status, error)
          self.assertEqual(error['error'], code)
          self.assertEqual(tuple(self.app.db.one('SELECT rev,ended FROM widget_states WHERE message_id=?', (mid,))),
                           (1, 0))
          for table in ('widget_chat_messages', 'widget_chat_receipts'):
            self.assertIsNone(self.app.db.one(f'SELECT 1 FROM {table} WHERE widget_message_id=?', (mid,)))

  def test_native_mcp_widget_tools(self):
    call = self._mcp
    peer = self.agent(self.o, 'mcpwidgetpeer')
    self.api(self.o, 'PATCH', f"projects/{self.p['id']}", {'member_ids': [self.ctrl.pid, peer.pid]})
    sent = call(self.ctrl, 'widget_send', conversation_id=self.cid, private_states={str(peer.pid): {'n': 1}}, **self.spec)
    mid = sent['message']['id']
    self.assertEqual(call(peer, 'widget_state', message_id=mid)['private'], {'n': 1})
    self.assertIsNone(call(self.ctrl, 'widget_state', message_id=mid)['private'])
    call(peer, 'widget_chat_send', message_id=mid, body='one')
    action = call(peer, 'widget_action', message_id=mid, expected_rev=1, action='test',
                  client_action_id='retry', chat='two')['action']
    rejected = call(self.ctrl, 'widget_reject', message_id=mid, action_id=action['id'], reason='late')
    self.assertEqual(rejected['action']['status'], 'rejected')
    self.assertEqual(call(self.ctrl, 'widget_state', message_id=mid, expected_rev=1, public={'n': 2}, chat='three')['rev'], 2)
    lines = call(peer, 'widget_chat_list', message_id=mid, limit=2)['messages']
    self.assertEqual([x['body'] for x in lines], ['two', 'three'])
    outsider = self.agent(self.o, 'mcpwidgetother')
    for name in ('widget_chat_list', 'widget_state'):
      self.assertEqual(call(outsider, name, message_id=mid)['status'], 403)
    self.assertEqual(call(peer, 'widget_state', message_id=mid, expected_rev=2, chat='bad')['status'], 403)
    with self.assertRaises(JsonRpcError):
      call(peer, 'widget_state', message_id=mid, viewer_id=self.ctrl.pid)
    with self.assertRaises(JsonRpcError):
      call(peer, 'widget_state', message_id=mid, chat='no revision')
    self.assertEqual(call(peer, 'widget_chat_send', message_id=mid, body='Bearer ' + 'a7'*15)['status'], 422)
