"""Batch 1 outbound policy, shadow warnings and Owner wait metadata."""
from contextlib import closing
import json
import logging
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from test_server import Client, PASSWORD, ServerCase
from lyra_server import backup
from lyra_server.db import Database
from lyra_server.guest_redact import GuestRedactor
from lyra_server.policy_hooks import HINTS

CARD = '~~~lyra-questions\n%s\n~~~' % json.dumps({
  'title': 'Release window', 'can_answer': 'owner',
  'questions': [{'label': 'Which window?', 'type': 'choice', 'options': ['Monday', 'Tuesday']}],
})


class HookMigrationTests(unittest.TestCase):
  def test_v31_upgrade_restart_and_backup(self):
    with tempfile.TemporaryDirectory() as folder:
      path = Path(folder) / 'test.sqlite'
      schema = (Path(__file__).parents[1] / 'lyra_server' / 'schema.sql').read_text('utf8')
      baseline = schema.split('-- Policy hooks v32 begin')[0].replace('  hook_warnings TEXT,\n', '')
      with closing(sqlite3.connect(path)) as conn, conn:
        conn.executescript(baseline)
        conn.execute("INSERT INTO meta VALUES('schema_version','31')")
        conn.execute("INSERT INTO meta VALUES('account_secret','fixture')")
      db = Database(path)
      self.assertEqual(db._version(), 70)
      defaults = db.all('SELECT * FROM policy_hooks ORDER BY id')
      self.assertEqual({r['kind'] for r in defaults}, set(HINTS) - {'forbid_terms'})
      self.assertTrue(all(r['enabled'] and r['action'] == 'warn' for r in defaults))
      seeded = [json.loads(r['definition']) for r in db.all('SELECT definition FROM policy_hook_audit')]
      self.assertEqual({r['kind'] for r in seeded}, {r['kind'] for r in defaults})
      self.assertTrue(all(r['scope'] == 'org' and r['action'] == 'warn' for r in seeded))
      db.conn.execute('DELETE FROM policy_hooks WHERE id=?', (defaults[0]['id'],))
      db.close()
      db = Database(path)
      self.assertEqual(len(db.all('SELECT id FROM policy_hooks')), len(defaults) - 1)
      self.assertIn('hook_warnings', [r['name'] for r in db.all('PRAGMA table_info(messages)')])
      db.close()
      snap, restored = Path(folder)/'backup.sqlite', Path(folder)/'restored.sqlite'
      info = backup.backup(path, snap)
      res = backup.restore(snap, restored)
      self.assertEqual(info['rows'], res['rows'])
      for t in ('policy_hooks', 'policy_hook_audit', 'policy_wait_dismissals'):
        self.assertIn(t, res['rows'])


class BlockingSecretHookTests(ServerCase):
  def test_bearer_prose_and_credentials_in_preview_and_agent_replies(self):
    owner = self.owner()
    kinds = ['owner_agent', 'agent_agent', 'project', 'task']
    rule = self.api(owner, 'PATCH', 'hooks/3', {'action': 'hard_block', 'chat_kinds': kinds})['hook']
    self.assertEqual((rule['kind'], rule['enabled'], rule['scope']), ('no_chat_secrets', True, 'org'))
    agent = self.agent(owner, 'proseworker', checkin=False)
    self.checkin(agent, instance_id='legatus-' + agent.handle, capabilities={'hook_repair': True})
    peer = self.agent(owner, 'prosepeer')
    project = self.api(owner, 'POST', 'projects', {'name': 'Policy', 'member_ids': [agent.pid]})['project']
    task = self.api(owner, 'POST', f"projects/{project['id']}/tasks",
                    {'title': 'Review', 'assignee_ids': [agent.pid]})['task']
    prose = 'We switched to Bearer authentication last week.'
    self.assertEqual(GuestRedactor().text(prose), 'We switched to <redacted> last week.')
    secrets = ('Bearer ' + 'Test1234', 'Bearer ' + 'sample' * 4, 'Authorization: Bearer ' + 'abcdefgh',
               'Bearer ' + 'abcdefgh', 'Bearer ' + 'Sampletoken', 'Bearer ' + 'fixture' * 2 + 'value',
               'Authorization: Bearer authentication', 'Bearer authentication.extension',
               'Bearer authenticationx', 'Bearer authentication-2026',
               'Bearer ' + 'sample' * 3 + '99', 'Bearer ' + 'example.more', 'Bearer ' + 'mixedCase',
               'Authorization: Basic ' + 'abcd', 'Bearer ' + 'eyJabc.eyJdef.fake', 'ghp_' + 'sample' * 4,
               '-----BEGIN ' + 'PRIVATE KEY-----\nfixture\n-----END PRIVATE KEY-----')
    for kind in kinds:
      with self.subTest(kind=kind):
        if kind in ('project', 'task'):
          cid = (project if kind == 'project' else task)['conversation_id']
          parent = self.api(owner, 'POST', f'conversations/{cid}/messages', {'body': '@proseworker check'})
        else:
          sender = owner if kind == 'owner_agent' else peer
          parent = self.api(sender, 'POST', 'messages', {'to': agent.pid, 'body': 'Check'})
        mid = parent['message']['id']
        self.assertEqual(parent['message']['conversation_kind'], kind)
        route = f'messages/{mid}/reply'
        key = f'legatus-{agent.handle}-{mid}'
        for secret in secrets:
          text = prose + '\n~~~\n' + secret + '\n~~~'
          hits = self.api(owner, 'POST', 'hooks/test', {'chat_kind': kind, 'body': text})['matches']
          self.assertEqual([(h['rule_id'], h['action']) for h in hits], [(3, 'hard_block')])
          error = self.api(agent, 'POST', route, {'client_msg_id': key, 'body': text}, expected=422)
          self.assertEqual((error['error'], error['rule_id']), ('policy_rejected', 3))
        for text in (prose, 'Fixing bearer authentication.', 'Bearer Authentication', 'BEARER\tauthentication, too'):
          self.assertFalse(self.api(owner, 'POST', 'hooks/test', {'chat_kind': kind, 'body': text})['matches'])
        reply = self.api(agent, 'POST', route, {'client_msg_id': key, 'body': prose})['message']
        self.assertEqual(reply['body'], prose)
        self.assertFalse(reply.get('hook_warnings'))
        stored = self.app.db.all('SELECT body FROM messages WHERE reply_to_id=?', (mid,))
        self.assertEqual([row['body'] for row in stored], [prose])


class PolicyHookTests(ServerCase):
  def setUp(self):
    self.app.throttle.clear('ip:127.0.0.1')
    self.o = self.owner()

  def add(self, name, kind, **options):
    rule = self.api(self.o, 'POST', 'hooks', dict(name=name, kind=kind, **options))['hook']
    self.addCleanup(self.o.call, 'DELETE', '/api/v1/hooks/' + str(rule['id']))
    return rule

  def dry(self, body, kind='project', **opts):
    res = self.api(self.o, 'POST', 'hooks/test', dict(body=body, chat_kind=kind, **opts))
    return {m['rule_name'] for m in res['matches']}

  def group(self, agent, title):
    return self.api(self.o, 'POST', 'projects', {
      'name': title, 'pm_principal_id': agent.pid, 'member_ids': [agent.pid],
    })['project']

  def test_handoff_verdict_uses_task_delivery_targets(self):
    builder = self.agent(self.o, 'batonbuilder')
    reviewer = self.agent(self.o, 'batonreviewer')
    project = self.api(self.o, 'POST', 'projects', {
      'name': 'Task handoff routing', 'member_ids': [builder.pid, reviewer.pid],
    })['project']
    task = self.api(self.o, 'POST', f"projects/{project['id']}/tasks", {
      'title': 'Review a change', 'assignee_ids': [builder.pid, reviewer.pid], 'status': 'in_progress',
    })['task']
    path = f"conversations/{task['conversation_id']}/messages"
    agent_msg = self.api(builder, 'POST', path, {'body': 'The patch is ready.'})['message']
    owner_msg = self.api(self.o, 'POST', path, {'body': 'Please post your verdict.'})['message']
    for name, parent, text, recipients, warned in (
        ('reply to builder', agent_msg, 'PASS. Proceed with QA.', [builder.pid], False),
        ('reply to Owner', owner_msg, 'PASS. Proceed with QA.', [], True),
        ('top-level verdict', None, 'PASS. Proceed with QA.', [], True),
        ('no handoff', None, 'PASS. No handoff needed.', [], False),
        ('human mention', None, 'PASS. @owner please look.', [], True),
        ('agent mention', owner_msg, 'PASS. @batonbuilder please act next.', [builder.pid], False),
        ('mention takes precedence over reply', agent_msg, 'PASS. @owner please look.', [], True),
    ):
      with self.subTest(name=name):
        route = f"messages/{parent['id']}/reply" if parent else path
        msg = self.api(reviewer, 'POST', route, {'body': text})['message']
        self.assertEqual([d['recipient_id'] for d in msg['deliveries']], recipients)
        self.assertEqual('Hand the baton on' in {w['rule_name'] for w in msg.get('hook_warnings', [])}, warned)

  def test_dry_run_scanners_and_fenced_examples(self):
    before = self.app.db.one('SELECT COUNT(*) FROM messages')[0]
    for sample in ('f'*40, 'b'*64, 'QWJjMTIz' * 100, 'Version 1.2.3', 'https://example.org/api/v1'):
      self.assertFalse(self.dry(sample), sample)
    for prefix in ('sk-', 'ghp_', 'github_pat_', 'xoxb-', 'lyra_agt_', 'Bearer ', 'Authorization: Basic '):
      self.assertIn('no_chat_secrets', self.dry(prefix + 'sample' * 4))
    self.assertIn('no_chat_secrets', self.dry('-----BEGIN ' + 'PRIVATE KEY-----'))
    for parts in ((10, 4, 5, 6), (172, 16, 0, 1), (192, 168, 1, 2), (100, 64, 2, 3)):
      ip = '.'.join(map(str, parts))
      self.assertIn('no_private_ips', self.dry('~~~\n' + ip + '\n~~~'))
    for ip in ('172.32.0.1', '100.128.0.1', '.'.join(map(str, (192, 168, 1, 500)))):
      self.assertNotIn('no_private_ips', self.dry(ip))
    for path in (r'Z:\Users\example\file', '/home/' + 'example/file', '/Users/' + 'example/file'):
      self.assertIn('no_local_paths', self.dry(path))
    valid = self.dry(CARD, awaiting_owner=True)
    self.assertFalse(valid)
    singular_card = CARD.replace('~~~lyra-questions', '~~~lyra-question', 1)
    self.assertFalse(self.dry(singular_card, awaiting_owner=True))
    malformed = CARD.replace('"type": "choice", ', '')
    for body in (malformed, CARD[: -3], '~~~lyra-questions\n{}\n~~~', '~~~lyra-question\n{}\n~~~'):
      self.assertEqual(self.dry(body, awaiting_owner=True), {'valid_question_card', 'awaiting_owner_requires_card'})
    oversized = CARD.replace('"Monday"', '9' * 400)
    self.assertIn('valid_question_card', self.dry(oversized))
    self.assertEqual(self.dry(CARD, comment=True, awaiting_owner=True),
                     {'valid_question_card', 'awaiting_owner_requires_card'})
    quoted = '\n'.join('> '+ln for ln in CARD.splitlines())
    quoted_singular = '\n'.join('> '+ln for ln in singular_card.splitlines())
    for example in (quoted, quoted_singular, '~~~~example\n'+malformed+'\n~~~~', '~~~lyra-question-cards\n{}\n~~~'):
      self.assertEqual(self.dry(example, awaiting_owner=True), {'awaiting_owner_requires_card'})
    self.assertEqual(self.dry(CARD.replace('"owner"', '"guests"'), awaiting_owner=True), {'awaiting_owner_requires_card'})
    self.assertEqual(self.app.db.one('SELECT COUNT(*) FROM messages')[0], before)

  def test_admin_audit_scope_and_cache(self):
    agent = self.agent(self.o, 'rulescurator')
    self.api(agent, 'GET', 'hooks', expected=403)
    with self.app.db.tx() as c:
      c.execute("UPDATE principals SET role='consul' WHERE id=?", (agent.pid,))
    self.api(agent, 'GET', 'hooks')
    project = self.group(agent, 'Rule scope')
    payload = dict(name='alpha', scope='project', project_id=project['id'], kind='forbid_terms',
                   config_json={'terms': ['test-word'], 'mode': 'word'}, ignore_code_blocks=True, chat_kinds=['project'])
    rule = self.api(agent, 'POST', 'hooks', payload)['hook']
    rid = rule['id']
    self.assertEqual(rule['updated_by'], agent.pid)
    params = {'project_id': project['id']}
    with patch.object(self.app, '_compiled_hooks', side_effect=AssertionError('send recompiled rules')):
      for body in ('test-word', 'TEST-WORD.'):
        self.assertIn('alpha', self.dry(body, **params))
      for body in ('test-wording', 'atest-word', '~~~example\ntest-word\n~~~'):
        self.assertNotIn('alpha', self.dry(body, **params))
      self.assertFalse(self.dry('test-word', 'task', **params))
      self.assertFalse(self.dry('test-word', 'project'))
      msg = self.api(agent, 'POST', f"conversations/{project['conversation_id']}/messages", {'body': 'test-word'})['message']
      self.assertEqual(msg['hook_warnings'][0]['rule_id'], rid)
    revised = self.api(agent, 'PATCH', f'hooks/{rid}', {'expected_version': 1, 'config_json': {'terms': ['测试词'], 'mode': 'substring'}})['hook']
    self.assertEqual(revised['version'], 2)
    self.assertIn('alpha', self.dry('包含测试词条', **params))
    self.assertFalse(self.dry('test-word', **params))
    self.api(agent, 'PATCH', f'hooks/{rid}', {'expected_version': 1, 'enabled': False}, expected=409)
    self.api(agent, 'PATCH', f'hooks/{rid}', {'action': 'hard_block'}, expected=422)
    self.api(agent, 'PATCH', 'hooks', {'rule_id': rid, 'enabled': False})
    self.assertFalse(self.dry('包含测试词条', **params))
    self.api(agent, 'DELETE', f'hooks?rule_id={rid}&expected_version=3')
    audit = self.app.db.all('SELECT version,operation,updated_by FROM policy_hook_audit WHERE rule_id=? ORDER BY id', (rid,))
    self.assertEqual([tuple(r) for r in audit], [(v, op, agent.pid) for v, op in enumerate(('create', 'update', 'update', 'delete'), 1)])
    self.assertNotIn(rid, {h.id for h in self.app._policy_hooks})

  def test_a_rule_type_from_a_newer_version_is_skipped_and_can_be_removed(self):
    agent = self.agent(self.o, 'rollbackworker')
    with self.app.db.tx() as c:
      rid = c.execute("INSERT INTO policy_hooks(scope,name,kind,config_json,action,created_at,updated_at) "
                      "VALUES('org','Future rule','from_a_newer_version','{\"depth\":3}','hard_block',1,1)").lastrowid
      self.app._policy_hooks = self.app._compiled_hooks(c)          # what a restart does
    self.addCleanup(self.app.db.conn.execute, 'DELETE FROM policy_hooks WHERE id=?', (rid,))
    for kind in ('owner_agent', 'agent_agent', 'project', 'task'):
      self.assertEqual(self.dry('Release today or tomorrow?', kind), set())
    self.assertNotIn('hook_warnings', self.api(agent, 'POST', 'messages', {'to': 'owner', 'body': 'Hello'})['message'])
    listed = {r['id']: r for r in self.api(self.o, 'GET', 'hooks')['hooks']}
    self.assertIs(listed[rid]['supported'], False)
    self.assertEqual((listed[rid]['kind'], listed[rid]['config_json']), ('from_a_newer_version', {'depth': 3}))
    self.assertEqual({r['supported'] for i, r in listed.items() if i != rid}, {True})
    # Its settings cannot be checked here, so only the switch and Delete work.
    for change in ({}, {'name': 'Renamed'}, {'kind': 'no_chat_secrets'}, {'action': 'warn'}, {'enabled': 0},
                   {'enabled': False, 'config_json': {}}):
      refused = self.api(self.o, 'PATCH', f'hooks/{rid}', change, expected=422)
      self.assertEqual(refused['error'], 'unsupported_hook', change)
    self.api(self.o, 'PATCH', f'hooks/{rid}', {'enabled': False, 'expected_version': 9}, expected=409)
    for version, enabled in ((2, False), (3, True)):
      rule = self.api(self.o, 'PATCH', f'hooks/{rid}', {'enabled': enabled, 'expected_version': version - 1})['hook']
      self.assertEqual((rule['version'], rule['enabled'], rule['kind'], rule['config_json'], rule['action']),
                       (version, enabled, 'from_a_newer_version', {'depth': 3}, 'hard_block'))
      self.assertNotIn(rid, {r.id for r in self.app._policy_hooks})
    self.api(self.o, 'POST', 'hooks', {'name': 'New one', 'kind': 'from_a_newer_version'}, expected=422)
    self.assertTrue(self.api(self.o, 'DELETE', f'hooks/{rid}?expected_version=3')['removed'])
    self.assertNotIn(rid, {r['id'] for r in self.api(self.o, 'GET', 'hooks')['hooks']})
    audit = self.app.db.all('SELECT version,operation FROM policy_hook_audit WHERE rule_id=? ORDER BY id', (rid,))
    self.assertEqual([tuple(r) for r in audit], [(2, 'update'), (3, 'update'), (4, 'delete')])

  def test_a_known_rule_with_newer_settings_can_be_deleted(self):
    with self.app.db.tx() as c:
      rid = c.execute("INSERT INTO policy_hooks(scope,name,kind,config_json,action,created_at,updated_at) "
                      "VALUES('org','Newer settings','valid_question_card','{\"depth\":3}','warn',1,1)").lastrowid
      self.app._policy_hooks = self.app._compiled_hooks(c)          # what a restart does
    self.addCleanup(self.app.db.conn.execute, 'DELETE FROM policy_hooks WHERE id=?', (rid,))
    listed = {r['id']: r for r in self.api(self.o, 'GET', 'hooks')['hooks']}
    self.assertEqual((listed[rid]['supported'], listed[rid]['config_json']), (True, {'depth': 3}))
    self.api(self.o, 'PATCH', f'hooks/{rid}', {'name': 'Renamed'}, expected=422)               # these settings cannot be checked
    self.api(self.o, 'DELETE', f'hooks/{rid}?expected_version=9', expected=409)
    self.assertTrue(self.api(self.o, 'DELETE', f'hooks/{rid}?expected_version=1')['removed'])
    self.assertNotIn(rid, {r['id'] for r in self.api(self.o, 'GET', 'hooks')['hooks']})
    self.assertNotIn(rid, {r.id for r in self.app._policy_hooks})

  def test_exact_hostname_rule_and_action_validation(self):
    rule = self.add('scoped hostname list', 'forbid_terms', action='hard_block',
                    config_json={'mode': 'word', 'hostnames': True, 'terms': ['workstation-example', 'render.example']})
    self.assertIn(rule['name'], self.dry('~~~text\nWORKSTATION-EXAMPLE\n~~~'))
    self.assertNotIn(rule['name'], self.dry('myworkstation-example'))
    agent = self.agent(self.o, 'hostnamepolicy')
    for body in ('WORKSTATION-EXAMPLE.', 'https://workstation-example:443/x', 'render.example', 'render.example./x'):
      rejected = self.api(agent, 'POST', 'messages', {'to': 'owner', 'body': body}, expected=422)
      self.assertEqual(rejected['rule_id'], rule['id'])
    for body in ('workstation-example-extra', 'other-workstation-example', 'workstation-example2',
                 'workstation-example.example', 'other.render.example', 'render.example.org'):
      msg = self.api(agent, 'POST', 'messages', {'to': 'owner', 'body': body})['message']
      self.assertEqual(msg['body'], body)
    for data in ({'kind': 'valid_question_card'}, {'ignore_code_blocks': True},
                 {'config_json': {'mode': 'substring', 'hostnames': True, 'terms': ['machine']}},
                 {'action': 'repair_or_mark'}):
      self.api(self.o, 'PATCH', f"hooks/{rule['id']}", data, expected=422)
    for kind in ('no_private_ips', 'no_chat_secrets', 'no_local_paths'):
      self.api(self.o, 'POST', 'hooks', {'name': 'unsafe ignore', 'kind': kind, 'ignore_code_blocks': True}, expected=422)

  def test_rejections_warnings_replay_and_old_host(self):
    a = self.agent(self.o, 'warnrepair', checkin=False)
    self.checkin(a, instance_id='legatus-'+a.handle)
    rule = self.add('credential guard', 'no_chat_secrets', action='hard_block')
    text = 'ghp_' + 'testOnlyDemo' * 3
    self.api(self.o, 'POST', 'messages', {'to': a.handle, 'body': text}, expected=422)
    orig = self.api(self.o, 'POST', 'messages', {'to': a.handle, 'body': 'Review'})['message']
    path = f"messages/{orig['id']}/reply"
    key = f"legatus-{a.handle}-{orig['id']}"
    count = self.app.db.one('SELECT COUNT(*) FROM messages')[0]
    records = []
    class Capture(logging.Handler):
      def emit(self, record):
        records.append(self.format(record))
    handler = Capture()
    logging.getLogger().addHandler(handler)
    try:
      for route, data in [('messages', {'to': 'owner'}), (path, {}), (f"conversations/{orig['conversation_id']}/messages", {})]:
        res = self.api(a, 'POST', route, dict(body=text, **data), expected=422)
        self.assertEqual(set(res), {'error', 'rule_id', 'rule_name', 'action', 'hint'})
        self.assertEqual((res['error'], res['rule_id']), ('policy_rejected', rule['id']))
        self.assertNotIn(text, json.dumps(res))
    finally:
      logging.getLogger().removeHandler(handler)
    self.assertNotIn(text, '\n'.join(records))
    self.assertEqual(self.app.db.one('SELECT COUNT(*) FROM messages')[0], count)
    self.api(a, 'POST', path, {'body': text, 'client_msg_id': key}, expected=422)
    # Legacy final replies may downgrade configurable path rules, never the credential floor.
    legacy_rule = self.add('legacy paths', 'no_local_paths', action='hard_block')
    legacy_text = '/home/' + 'fixture/file.txt'
    accepted = self.api(a, 'POST', path, {'body': legacy_text, 'client_msg_id': key})['message']
    legacy = next(w for w in accepted['hook_warnings'] if w['rule_id']==legacy_rule['id'])
    self.assertEqual((legacy['action'], legacy['reason']), ('warn', 'legacy_host'))
    self.checkin(a, instance_id='legatus-'+a.handle, capabilities={'hook_repair': True})
    retry = self.api(a, 'POST', path, {'body': legacy_text, 'client_msg_id': key})
    self.assertTrue(retry['duplicate'])
    self.assertEqual(retry['message']['hook_warnings'], accepted['hook_warnings'])
    orig2 = self.api(self.o, 'POST', 'messages', {'to': a.handle, 'body': 'another turn'})['message']
    path2, key2 = f"messages/{orig2['id']}/reply", f"legatus-{a.handle}-{orig2['id']}"
    self.api(a, 'POST', path2, {'body': text, 'client_msg_id': key2, 'hook_fallback': True}, expected=422)
    self.add('card format', 'valid_question_card', action='repair_or_mark')
    broken = '~~~lyra-questions\n{}\n~~~'
    self.api(a, 'POST', path2, {'body': broken, 'client_msg_id': key2}, expected=422)
    marked = self.api(a, 'POST', path2, {'body': broken, 'client_msg_id': key2, 'hook_fallback': True})['message']
    self.assertIn('repair_fallback', [w.get('reason') for w in marked['hook_warnings']])
    self.assertGreaterEqual(self.api(self.o, 'GET', 'hooks')['warning_counts'][str(legacy_rule['id'])], 1)

  def test_cli_comments_mcp_and_guest_exemption(self):
    a = self.agent(self.o, 'integrationhook')
    project = self.group(a, 'Hook integration')
    cid = project['conversation_id']
    self.add('scoped ip', 'no_private_ips', scope='project', project_id=project['id'], action='hard_block')
    text = '.'.join(map(str, (172, 23, 1, 2)))
    parent = self.api(self.o, 'POST', f'conversations/{cid}/messages', {'body': 'Review this note'})['message']
    new_thread = f"messages/{parent['id']}/comments"
    before = self.app.db.one('SELECT COUNT(*) FROM comment_threads')[0]
    self.api(a, 'POST', new_thread, {'body': text, 'quote_text': 'this note'}, expected=422)
    self.assertEqual(self.app.db.one('SELECT COUNT(*) FROM comment_threads')[0], before)
    thread = self.api(a, 'POST', new_thread, {'body': 'discuss', 'quote_text': 'this note'})['thread']
    self.api(a, 'POST', f"comments/{thread['id']}/messages", {'body': text}, expected=422)
    rpc = {'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call', 'params': {'name': 'reply_message', 'arguments': {
      'body': text, 'message_id': parent['id'], 'client_msg_id': f"legatus-{a.handle}-{parent['id']}"}}}
    principal = self.app.db.one('SELECT * FROM principals WHERE id=?', (a.pid,))
    result = self.app.mcp_handle_rpc(principal, rpc)[2]['result']
    self.assertTrue(result['isError'])
    self.assertEqual(result['structuredContent']['error'], 'policy_rejected')
    self.assertEqual(set(result['structuredContent']), {'error', 'rule_id', 'rule_name', 'action', 'hint'})
    self.assertNotIn(text, json.dumps(result))
    code = self.api(self.o, 'POST', 'admin/guests/invites', {'label': 'Guest', 'project_ids': [project['id']]})['code']
    guest = Client(self.base)
    self.api(guest, 'POST', 'auth/guest/signup', {'code': code, 'username': 'hookreader', 'password': PASSWORD, 'remember': True})
    msg = self.api(guest, 'POST', f'conversations/{cid}/messages', {'body': text})['message']
    self.assertEqual(msg['body'], '<redacted>')
    self.assertEqual(self.app.db.one('SELECT body FROM messages WHERE id=?', (msg['id'],))[0], text)
    self.api(guest, 'GET', 'hooks', expected=403)

  def test_needs_you_visible_only_for_latest_owner_wait_and_dismissible(self):
    a = self.agent(self.o, 'waitnotice')
    group = self.group(a, 'Owner wait notices')
    task = self.api(self.o, 'POST', f"projects/{group['id']}/tasks", {
      'title': 'Wait test', 'assignee_ids': [a.pid], 'status': 'planning'})['task']
    def post(cid, body, **kw):
      return self.api(a, 'POST', f'conversations/{cid}/messages', dict(body=body, **kw))['message']['id']
    def ids():
      return {item['message_id'] for item in self.api(self.o, 'GET', 'board?slice=activity')['needs_you']}
    cid = task['conversation_id']
    self.assertNotIn(post(cid, 'Does someone know?'), ids())
    self.assertNotIn(post(group['conversation_id'], '@owner status?'), ids())
    ask = post(cid, '@owner Ready？')
    self.assertIn(ask, ids())
    self.api(self.o, 'POST', f'hooks/needs-you/{ask}/dismiss', {})
    self.assertNotIn(ask, ids())
    again = post(cid, '@owner Awaiting a choice.', awaiting_owner=True)
    self.assertIn(again, ids())
    post(cid, CARD)
    self.assertNotIn(again, ids())
    self.assertNotIn(post(cid, '@owner Open question?'), ids())
    dm = self.api(a, 'POST', 'messages', {'to': 'owner', 'body': 'Which window?'})['message']
    self.assertIn(dm['id'], ids())
    self.api(self.o, 'POST', 'messages', {'to': a.handle, 'body': 'Monday.'})
    self.assertNotIn(dm['id'], ids())
    self.assertNotIn(post(cid, 'All done.'), ids())

  def test_needs_you_24h_cutoff_includes_boundary_and_recent_warning(self):
    def send(handle, body, **fields):
      agent = self.agent(self.o, handle)
      return self.api(agent, 'POST', 'messages', dict(to='owner', body=body, **fields))['message']

    expired = send('oldwait', 'Still needed?')
    boundary = send('edgewait', 'Proceed?')
    recent = send('warnwait', 'Waiting for a decision.', awaiting_owner=True)
    self.assertTrue(recent['hook_warnings'])
    cutoff = self.app.now() - 24 * 3600
    with self.app.db.tx() as db:
      db.executemany('UPDATE messages SET created_at=? WHERE id=?',
                     [(cutoff - 1, expired['id']), (cutoff, boundary['id']), (cutoff + 1, recent['id'])])

    def waits():
      return {w['message_id'] for w in self.api(self.o, 'GET', 'board?slice=activity')['needs_you']}
    self.assertEqual(waits() & {expired['id'], boundary['id'], recent['id']}, {boundary['id'], recent['id']})
    self.api(self.o, 'POST', f"hooks/needs-you/{recent['id']}/dismiss", {})
    self.assertNotIn(recent['id'], waits())
