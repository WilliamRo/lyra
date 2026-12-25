"""Comprehensive backend tests for Task #172: quote-anchored inline comment threads."""

import json
from pathlib import Path
import shutil
import sqlite3
import sys
import threading
import unittest
import urllib.error
import urllib.request

TESTS_DIR = Path(__file__).resolve().parent
ROOT = TESTS_DIR.parent
for _p in (str(ROOT), str(TESTS_DIR)):
  if _p not in sys.path:
    sys.path.insert(0, _p)

from lyra_server import backup, config  # noqa: E402
from lyra_server.comments import MAX_QUOTE_CHARS, MAX_THREADS_PER_PARENT  # noqa: E402
from lyra_server.core import Lyra  # noqa: E402
from lyra_server.db import SCHEMA_VERSION  # noqa: E402
from lyra_server.web import LyraHTTPServer  # noqa: E402
from test_server import Clock, Client, PASSWORD, ServerCase, tmpdir  # noqa: E402


def _sse_frame(stream):
  fields = {}
  for line in stream:
    if line == b'\n':
      return fields.get('event'), json.loads(fields.get('data') or '{}')
    decoded = line.decode('utf-8').rstrip('\r\n')
    if not decoded or decoded.startswith(':'):
      continue
    key, value = decoded.split(': ', 1)
    fields[key] = value
  raise AssertionError('SSE stream closed before complete frame arrived')


def _next_event(stream, target_event, *, thread_id=None, limit=40):
  for _ in range(limit):
    ev, data = _sse_frame(stream)
    if ev == target_event and (thread_id is None or data.get('thread_id') == thread_id):
      return ev, data
  raise AssertionError(f'Did not receive {target_event!r} within {limit} frames')


class CommentsTests(ServerCase):
  admin_guests = '/api/v1/admin/guests'
  auth_guest = '/api/v1/auth/guest'

  def setUp(self):
    self.app.throttle.clear('ip:127.0.0.1')
    self.app.throttle.clear('guest-ip:127.0.0.1')
    self.app.throttle.clear('guest-code-ip:127.0.0.1')

  def _enroll_guest(self, owner, username, **grants):
    st, inv = owner.call('POST', self.admin_guests + '/invites', {'label': username, **grants})
    self.assertEqual(st, 200, inv)
    c = Client(self.base)
    st, data = c.call('POST', self.auth_guest + '/signup', {
      'code': inv['code'], 'username': username, 'password': PASSWORD, 'remember': True,
    })
    self.assertEqual(st, 200, data)
    c.pid = data['user']['principal_id']
    c.handle = data['user']['username']
    return c

  def _setup_group(self, owner, tag):
    pm = self.agent(owner, f'pm-{tag}')
    lead = self.agent(owner, f'lead-{tag}')
    worker = self.agent(owner, f'worker-{tag}')
    proj = self.api(owner, 'POST', 'projects', {
      'name': f'Comments Proj {tag}', 'pm_principal_id': pm.pid,
      'member_ids': [pm.pid, lead.pid, worker.pid],
    })['project']
    task = self.api(owner, 'POST', f"projects/{proj['id']}/tasks", {
      'title': f'Comments Task {tag}', 'leader_principal_id': lead.pid,
      'assignee_ids': [lead.pid, worker.pid],
    })['task']
    return proj, task, pm, lead, worker

  def test_v24_to_v25_migration_and_restart_persistence(self):
    self.assertIn('comment_threads', backup.TABLES)
    self.assertIn('charter_revisions', backup.TABLES)
    self.assertEqual(SCHEMA_VERSION, 71)
    data_dir = Path(tmpdir())
    try:
      clock = Clock()
      env = {'LYRA_DATA_DIR': str(data_dir), 'LYRA_PORT': '0'}
      settings = config.validate(config.load(env=env))
      conn = sqlite3.connect(str(settings.db_path))
      try:
        schema_sql = (ROOT / 'lyra_server' / 'schema.sql').read_text(encoding='utf-8')
        v24_sql = schema_sql.replace('  comment_thread_id INTEGER REFERENCES comment_threads(id),\n', '')
        conn.executescript(v24_sql)
        conn.executescript(
          'DROP TABLE IF EXISTS comment_threads;'
          'DROP INDEX IF EXISTS ix_comment_threads_parent;'
          'DROP INDEX IF EXISTS ix_comment_threads_conv;'
          "INSERT OR REPLACE INTO meta(key, value) VALUES ('schema_version', '24');"
          "INSERT OR REPLACE INTO meta(key, value) VALUES ('account_secret', '00112233445566778899aabbccddeeff00112233445566778899aabbccddeeff');"
        )
        conn.commit()
      finally:
        conn.close()

      app1 = Lyra(settings, clock=clock)
      app1.init_admin('owner', PASSWORD, display_name='Owner')
      httpd1 = LyraHTTPServer(app1)
      settings.port = httpd1.server_address[1]
      t1 = threading.Thread(target=httpd1.serve_forever, kwargs={'poll_interval': 0.1}, daemon=True)
      t1.start()
      base1 = f'http://127.0.0.1:{httpd1.server_address[1]}'
      try:
        with app1.db.lock:
          self.assertEqual(app1.db.one("SELECT value FROM meta WHERE key='schema_version'")[0], str(SCHEMA_VERSION))
          mcols = {r[1] for r in app1.db.conn.execute('PRAGMA table_info(messages)')}
          self.assertIn('comment_thread_id', mcols)
          idxs = {r[0] for r in app1.db.conn.execute("SELECT name FROM sqlite_master WHERE type='index'")}
          self.assertTrue({'ix_messages_comment_thread', 'ix_messages_conv_main', 'ix_messages_conv_comments',
                           'ix_comment_threads_parent', 'ix_comment_threads_conv'}.issubset(idxs))
          rc = backup.row_counts(settings.db_path)
          self.assertIn('comment_threads', rc)

        owner_p = Client(base1)
        st, _ = owner_p.call('POST', '/api/v1/auth/login', {'username': 'owner', 'password': PASSWORD})
        self.assertEqual(st, 200)
        st, inv = owner_p.call('POST', '/api/v1/admin/invites', {'display_name': 'Helper', 'handle': 'helper'})
        self.assertEqual(st, 200)
        ag = Client(base1, origin=None)
        st, j = ag.call('POST', '/api/v1/join', {
          'invite_code': inv['code'], 'client_key': 'ck-helper-0123456789abcdef',
          'handle': 'helper', 'host': 'testhost', 'provider': 'test', 'runtime': 'echo',
          'connector': 'echo', 'address': 'echo://testhost/helper', 'modes': ['queue'],
        })
        self.assertEqual(st, 200, j)
        ag.token = j['token']
        st, dm = owner_p.call('POST', '/api/v1/messages', {'to': 'helper', 'body': 'Alpha\nline two\nline three'})
        self.assertEqual(st, 200)
        parent_id = dm['message']['id']
        conv_id = dm['message']['conversation_id']

        st, created = owner_p.call('POST', f'/api/v1/messages/{parent_id}/comments', {
          'quote_text': 'line two', 'anchor_kind': 'body', 'body': 'Check line two',
        })
        self.assertEqual(st, 200, created)
        tid = created['thread']['id']
      finally:
        httpd1.shutdown()
        httpd1.server_close()
        app1.db.close()

      # Restart Lyra against the same v24 DB
      settings2 = config.validate(config.load(env=env))
      app2 = Lyra(settings2, clock=clock)
      httpd2 = LyraHTTPServer(app2)
      settings2.port = httpd2.server_address[1]
      t2 = threading.Thread(target=httpd2.serve_forever, kwargs={'poll_interval': 0.1}, daemon=True)
      t2.start()
      base2 = f'http://127.0.0.1:{httpd2.server_address[1]}'
      try:
        owner2 = Client(base2)
        st, _ = owner2.call('POST', '/api/v1/auth/login', {'username': 'owner', 'password': PASSWORD})
        self.assertEqual(st, 200)
        st, conv_res = owner2.call('GET', f'/api/v1/conversations/{conv_id}/messages')
        self.assertEqual(st, 200)
        self.assertEqual(len(conv_res['messages']), 1)
        self.assertEqual(len(conv_res['messages'][0]['comment_threads']), 1)
        self.assertEqual(conv_res['messages'][0]['comment_threads'][0]['quote_text'], 'line two')
        st, got = owner2.call('GET', f'/api/v1/comments/{tid}')
        self.assertEqual(st, 200)
        self.assertEqual([m['body'] for m in got['messages']], ['Check line two'])
      finally:
        httpd2.shutdown()
        httpd2.server_close()
        app2.db.close()
    finally:
      shutil.rmtree(data_dir, ignore_errors=True)

  def test_validation_cap_idempotency_dismiss_reopen_and_delete_absent(self):
    o = self.owner()
    ag = self.agent(o, 'cval')
    parent = self.api(o, 'POST', 'messages', {'to': ag.pid, 'body': 'Parent paragraph'})['message']
    pid = parent['id']

    for payload, err in [
      ({'quote_text': '   ', 'body': 'hi'}, 'bad_quote'),
      ({'quote_text': 'x' * (MAX_QUOTE_CHARS + 1), 'body': 'hi'}, 'quote_too_long'),
      ({'quote_text': 'Parent', 'anchor_kind': 'invalid', 'body': 'hi'}, 'bad_anchor_kind'),
      ({'quote_text': 'Parent', 'body': '   '}, 'empty_body'),
    ]:
      st, res = o.call('POST', f'/api/v1/messages/{pid}/comments', payload)
      self.assertEqual(st, 422, (payload, res))
      self.assertEqual(res['error'], err)

    # Create + client_msg_id idempotency & conflict
    st, r1 = o.call('POST', f'/api/v1/messages/{pid}/comments', {
      'quote_text': 'Parent', 'body': 'First note', 'client_msg_id': 'c-dup-1',
    })
    self.assertEqual(st, 200, r1)
    self.assertFalse(r1['duplicate'])
    tid = r1['thread']['id']
    cmid = r1['message']['id']

    st, r2 = o.call('POST', f'/api/v1/messages/{pid}/comments', {
      'quote_text': 'Parent', 'body': 'First note', 'client_msg_id': 'c-dup-1',
    })
    self.assertEqual(st, 200, r2)
    self.assertTrue(r2['duplicate'])
    self.assertEqual(r2['thread']['id'], tid)
    self.assertEqual(r2['message']['id'], cmid)

    st, rconf = o.call('POST', f'/api/v1/messages/{pid}/comments', {
      'quote_text': 'Parent', 'body': 'Different note', 'client_msg_id': 'c-dup-1',
    })
    self.assertEqual(st, 409, rconf)

    # Replay with different quote_text or anchor_kind also rejects with 409 client_msg_id_conflict
    st, qconf = o.call('POST', f'/api/v1/messages/{pid}/comments', {
      'quote_text': 'Parent paragraph', 'body': 'First note', 'client_msg_id': 'c-dup-1',
    })
    self.assertEqual(st, 409, qconf)
    self.assertEqual(qconf['error'], 'client_msg_id_conflict')
    st, aconf = o.call('POST', f'/api/v1/messages/{pid}/comments', {
      'quote_text': 'Parent', 'anchor_kind': 'question_card', 'body': 'First note', 'client_msg_id': 'c-dup-1',
    })
    self.assertEqual(st, 409, aconf)
    self.assertEqual(aconf['error'], 'client_msg_id_conflict')

    # Nested comment is rejected (422 nested_comment_unsupported)
    st, nested = o.call('POST', f'/api/v1/messages/{cmid}/comments', {
      'quote_text': 'First', 'body': 'Nested',
    })
    self.assertEqual(st, 422, nested)
    self.assertEqual(nested['error'], 'nested_comment_unsupported')

    # DELETE endpoint does not exist; dismiss retains rows; reply reopens automatically
    st, _del = o.call('DELETE', f'/api/v1/comments/{tid}')
    self.assertIn(st, (404, 405))

    st, d_bad = o.call('PATCH', f'/api/v1/comments/{tid}', {'dismissed': 'yes'})
    self.assertEqual(st, 422, d_bad)

    st, d1 = o.call('PATCH', f'/api/v1/comments/{tid}', {'dismissed': True})
    self.assertEqual(st, 200, d1)
    self.assertIsNotNone(d1['thread']['dismissed_at'])

    # Reopen explicitly, then dismiss again and test auto-reopen on reply
    st, d2 = o.call('PATCH', f'/api/v1/comments/{tid}', {'dismissed': False})
    self.assertEqual(st, 200, d2)
    self.assertIsNone(d2['thread']['dismissed_at'])
    o.call('PATCH', f'/api/v1/comments/{tid}', {'dismissed': True})

    st, rep = o.call('POST', f'/api/v1/comments/{tid}/messages', {
      'body': 'Reopening with follow-up', 'client_msg_id': 'cr-1',
    })
    self.assertEqual(st, 200, rep)
    self.assertIsNone(rep['thread']['dismissed_at'])
    self.assertEqual(rep['thread']['message_count'], 2)

    # Idempotent comment reply
    st, rep_dup = o.call('POST', f'/api/v1/comments/{tid}/messages', {
      'body': 'Reopening with follow-up', 'client_msg_id': 'cr-1',
    })
    self.assertEqual(st, 200, rep_dup)
    self.assertTrue(rep_dup['duplicate'])

    # Soft cap 50 threads per parent (we currently have 1, create 49 more -> 51st fails 409)
    for i in range(MAX_THREADS_PER_PARENT - 1):
      s_i, r_i = o.call('POST', f'/api/v1/messages/{pid}/comments', {
        'quote_text': 'Parent', 'body': f'Thread {i}',
      })
      self.assertEqual(s_i, 200, r_i)
    st, over = o.call('POST', f'/api/v1/messages/{pid}/comments', {
      'quote_text': 'Parent', 'body': 'Over limit',
    })
    self.assertEqual(st, 409, over)
    self.assertEqual(over['error'], 'comment_limit_reached')

  def test_routing_matrix_reply_inheritance_and_claim_envelope_metadata(self):
    o = self.owner()
    _proj, task, pm, lead, worker = self._setup_group(o, 'r1')
    tcid = task['conversation_id']

    # Worker posts a root message in task chat; Owner comments -> defaults to worker
    worker_root = self.api(worker, 'POST', f'conversations/{tcid}/messages', {'body': 'Worker proposal'})['message']
    st, c1 = o.call('POST', f"/api/v1/messages/{worker_root['id']}/comments", {
      'quote_text': 'Worker', 'body': 'Why this approach?',
    })
    self.assertEqual(st, 200, c1)
    tid1 = c1['thread']['id']
    self.assertEqual(c1['thread']['default_target']['id'], worker.pid)
    self.assertEqual([d['recipient_id'] for d in c1['message']['deliveries']], [worker.pid])

    # Worker claims comment -> comment_thread metadata attached!
    claim = self.api(worker, 'POST', 'deliveries/claim?wait=0', {})
    claimed_msg = claim['message']
    self.assertEqual(claimed_msg['id'], c1['message']['id'])
    self.assertEqual(claimed_msg['comment_thread']['id'], tid1)
    self.assertEqual(claimed_msg['comment_thread']['parent_message_id'], worker_root['id'])
    self.assertEqual(claimed_msg['comment_thread']['quote_text'], 'Worker')
    self.api(worker, 'POST', f"deliveries/{claim['lease_id']}/delivered", {})

    # Legacy POST /api/v1/messages/<comment_mid>/reply inherits comment_thread_id + zero agent fan-out
    st, legacy_reply = worker.call('POST', f"/api/v1/messages/{c1['message']['id']}/reply", {
      'body': 'Because it is O(log N)',
    })
    self.assertEqual(st, 200, legacy_reply)
    self.assertEqual(legacy_reply['message']['comment_thread_id'], tid1)
    self.assertEqual(legacy_reply['message']['deliveries'], [])

    # Explicit @mention wins over default target & target_principal_id
    st, c2 = o.call('POST', f'/api/v1/comments/{tid1}/messages', {
      'body': '@pm-r1 please sanity check', 'target_principal_id': worker.pid,
    })
    self.assertEqual(st, 200, c2)
    self.assertEqual([d['recipient_id'] for d in c2['message']['deliveries']], [pm.pid])

    # target_principal_id override without @mention routes to override & updates default_target
    st, c3 = o.call('POST', f'/api/v1/comments/{tid1}/messages', {
      'body': 'Now check edge cases', 'target_principal_id': lead.pid,
    })
    self.assertEqual(st, 200, c3)
    self.assertEqual([d['recipient_id'] for d in c3['message']['deliveries']], [lead.pid])
    self.assertEqual(c3['thread']['default_target']['id'], lead.pid)

    # PM replies in thread -> subsequent Owner follow-up without @mention routes to PM (last admitted agent)
    self.api(pm, 'POST', f'comments/{tid1}/messages', {'body': 'PM weighed in'})
    st, c4 = o.call('POST', f'/api/v1/comments/{tid1}/messages', {'body': 'Thanks, one more detail'})
    self.assertEqual(st, 200, c4)
    self.assertEqual([d['recipient_id'] for d in c4['message']['deliveries']], [pm.pid])

    # Owner posts root message in task chat -> Owner comment without @mention defaults to Task Leader
    owner_root = self.api(o, 'POST', f'conversations/{tcid}/messages', {'body': '@worker-r1 Owner task spec'})['message']
    st, c_lead = o.call('POST', f"/api/v1/messages/{owner_root['id']}/comments", {
      'quote_text': 'Owner task spec', 'body': 'Leader please review',
    })
    self.assertEqual(st, 200, c_lead)
    self.assertEqual(c_lead['thread']['default_target']['id'], lead.pid)
    self.assertEqual([d['recipient_id'] for d in c_lead['message']['deliveries']], [lead.pid])

  def test_timeline_questions_isolation_and_restart_rebuild(self):
    data_dir = Path(tmpdir())
    try:
      clock = Clock()
      env = {'LYRA_DATA_DIR': str(data_dir), 'LYRA_PORT': '0'}
      settings = config.validate(config.load(env=env))
      app1 = Lyra(settings, clock=clock)
      app1.init_admin('owner', PASSWORD, display_name='Owner')
      httpd1 = LyraHTTPServer(app1)
      settings.port = httpd1.server_address[1]
      threading.Thread(target=httpd1.serve_forever, kwargs={'poll_interval': 0.1}, daemon=True).start()
      base1 = f'http://127.0.0.1:{httpd1.server_address[1]}'
      try:
        o = Client(base1)
        o.call('POST', '/api/v1/auth/login', {'username': 'owner', 'password': PASSWORD})
        _, inv = o.call('POST', '/api/v1/admin/invites', {'display_name': 'Asker', 'handle': 'asker'})
        asker = Client(base1, origin=None)
        _, j = asker.call('POST', '/api/v1/join', {
          'invite_code': inv['code'], 'client_key': 'ck-asker-0123456789abcdef',
          'handle': 'asker', 'host': 'testhost', 'provider': 'test', 'runtime': 'echo',
          'connector': 'echo', 'address': 'echo://testhost/asker', 'modes': ['queue'],
        })
        asker.token = j['token']

        q_spec = {'title': 'DB Choice', 'questions': [{'label': 'Which index?', 'type': 'choice', 'options': ['Partial', 'Full']}]}
        q_body = '```lyra-questions\n' + json.dumps(q_spec) + '\n```'
        _, sent = asker.call('POST', '/api/v1/messages', {'to': 'owner', 'body': q_body})
        qmid = sent['message']['id']
        qcid = sent['message']['conversation_id']

        # Owner posts a comment containing formal **Answers: DB Choice** syntax -> MUST NOT close the card!
        st, c1 = o.call('POST', f'/api/v1/messages/{qmid}/comments', {
          'quote_text': 'Which index?', 'anchor_kind': 'question_card',
          'body': '**Answers: DB Choice**\n- **Which index?** Partial (just discussing)',
        })
        self.assertEqual(st, 200, c1)
        cmid = c1['message']['id']

        st, open_qs = o.call('GET', '/api/v1/questions/open')
        self.assertEqual(st, 200)
        self.assertEqual([(q['message_id'], q['card_index']) for q in open_qs['questions']], [(qmid, 0)])

        # Main timeline still has ONLY 1 message and conversations_for last/unread exclude comments
        _, conv_msgs = o.call('GET', f'/api/v1/conversations/{qcid}/messages')
        self.assertEqual([m['id'] for m in conv_msgs['messages']], [qmid])
        self.assertEqual(conv_msgs['total_count'], 1)
        self.assertEqual(conv_msgs['messages'][0]['comment_threads'][0]['anchor_kind'], 'question_card')

        # ?around=<comment_mid> resolves to parent message + returns focus_comment_thread_id
        _, around_res = o.call('GET', f'/api/v1/conversations/{qcid}/messages?around={cmid}')
        self.assertEqual([m['id'] for m in around_res['messages']], [qmid])
        self.assertEqual(around_res['focus_comment_thread_id'], c1['thread']['id'])
        self.assertEqual(around_res['focus_comment_message_id'], cmid)
      finally:
        httpd1.shutdown()
        httpd1.server_close()
        app1.db.close()

      # Restart server: _questions_rebuild must STILL keep the card open!
      app2 = Lyra(settings, clock=clock)
      try:
        owner_p = app2.owner_principal()
        open_qs2 = app2.open_questions(owner_p)
        self.assertEqual([(q['message_id'], q['card_index']) for q in open_qs2], [(qmid, 0)])
      finally:
        app2.db.close()
    finally:
      shutil.rmtree(data_dir, ignore_errors=True)

  def test_agent_agent_read_only_guest_isolation_and_owner_comment_needs(self):
    o = self.owner()
    proj, _task, pm, lead, _worker = self._setup_group(o, 'g1')
    alice = self._enroll_guest(o, 'alice-c', project_ids=[proj['id']])
    bob = self._enroll_guest(o, 'bob-c', project_ids=[proj['id']])
    unshared_proj = self.api(o, 'POST', 'projects', {'name': 'Private Proj', 'pm_principal_id': pm.pid})['project']

    # agent_agent 403 read_only for owner on writes, readable via GET
    aa_msg = self.api(pm, 'POST', 'messages', {'to': lead.handle, 'body': 'Agent sync note'})['message']
    st, r_create = o.call('POST', f"/api/v1/messages/{aa_msg['id']}/comments", {'quote_text': 'sync', 'body': 'Owner chime'})
    self.assertEqual(st, 403, r_create)
    self.assertEqual(r_create['error'], 'read_only')
    st, pm_c = pm.call('POST', f"/api/v1/messages/{aa_msg['id']}/comments", {'quote_text': 'sync', 'body': 'Self note'})
    self.assertEqual(st, 200, pm_c)
    st, owner_read_aa = o.call('GET', f"/api/v1/comments/{pm_c['thread']['id']}")
    self.assertEqual(st, 200, owner_read_aa)
    st, owner_dis_aa = o.call('PATCH', f"/api/v1/comments/{pm_c['thread']['id']}", {'dismissed': True})
    self.assertEqual(st, 403, owner_dis_aa)

    # Check guest_board exact key contract is preserved
    st, gb = alice.call('GET', '/api/v1/board')
    self.assertEqual(st, 200, gb)
    self.assertEqual(set(gb), {
      'viewer', 'guest_faces', 'owner', 'agents', 'projects', 'conversations', 'settings',
      'hosts', 'pools', 'needs', 'server_storage', 'last_event_id', 'favorites', 'questions_open',
      'atrium_rev', 'atrium_count',
    })

    # Guest can create comment on shared project chat (even on a question card, skipping _check_guest_card_reply)
    # and cannot touch unshared project comments.
    priv_msg = self.api(o, 'POST', f"conversations/{unshared_proj['conversation_id']}/messages",
                        {'body': 'Private owner note'})['message']
    st, priv_res = alice.call('POST', f"/api/v1/messages/{priv_msg['id']}/comments", {'quote_text': 'Private', 'body': 'Leak?'})
    self.assertEqual(st, 403, priv_res)

    q_spec = {'title': 'Release Gate', 'questions': [{'label': 'Ready?', 'type': 'choice', 'options': ['Yes', 'No']}]}
    pm_q = self.api(pm, 'POST', f"conversations/{proj['conversation_id']}/messages", {
      'body': '```lyra-questions\n' + json.dumps(q_spec) + '\n```',
    })['message']

    # Guest SSE stream receives shared project comment event and excludes human_dm with another peer
    sse_stream = bob.opener.open(self.base + '/api/v1/events', timeout=5)
    self.addCleanup(sse_stream.close)

    # Open owner SSE stream too, then test guest<->guest human_dm isolation from Owner SSE!
    owner_sse = o.opener.open(self.base + '/api/v1/events', timeout=5)
    self.addCleanup(owner_sse.close)

    st, alice_c = alice.call('POST', f"/api/v1/messages/{pm_q['id']}/comments", {
      'quote_text': 'Ready?', 'anchor_kind': 'question_card', 'body': 'Needs check',
    })
    self.assertEqual(st, 200, alice_c)
    self.assertNotIn('deliveries', alice_c['message'])
    tid_shared = alice_c['thread']['id']

    ev_bob, data_bob = _next_event(sse_stream, 'comment')
    self.assertEqual(ev_bob, 'comment')
    self.assertEqual(data_bob['thread_id'], tid_shared)
    self.assertEqual(data_bob['conversation_id'], proj['conversation_id'])

    # Bob cannot dismiss Alice's comment thread; Alice can dismiss her own
    st, bob_dis = bob.call('PATCH', f'/api/v1/comments/{tid_shared}', {'dismissed': True})
    self.assertEqual(st, 403, bob_dis)
    st, alice_dis = alice.call('PATCH', f'/api/v1/comments/{tid_shared}', {'dismissed': True})
    self.assertEqual(st, 200, alice_dis)

    # Mark proj read first, then PM agent replies -> Owner comment_needs & unread_comment_count fire!
    o.call('POST', f"/api/v1/conversations/{proj['conversation_id']}/read", {})
    st, b_before = o.call('GET', '/api/v1/board')
    self.assertEqual(st, 200)
    self.assertEqual(b_before['comment_needs'], [])

    st, pm_reply = pm.call('POST', f'/api/v1/comments/{tid_shared}/messages', {'body': 'PM answered here'})
    self.assertEqual(st, 200, pm_reply)
    # Drain Bob's SSE event from pm_reply before checking human_dm SSE below
    _, _pm_ev = _next_event(sse_stream, 'comment')
    # Dismissed thread auto-reopened and fires Owner Needs You
    st, b_after = o.call('GET', '/api/v1/board')
    self.assertEqual(st, 200)
    self.assertEqual(len(b_after['comment_needs']), 1)
    self.assertEqual(b_after['comment_needs'][0]['thread_id'], tid_shared)
    self.assertEqual(b_after['comment_needs'][0]['unread_count'], 1)
    st, convs = o.call('GET', '/api/v1/conversations')
    self.assertEqual(st, 200)
    proj_conv = next(c for c in convs['conversations'] if c['id'] == proj['conversation_id'])
    self.assertEqual(proj_conv['unread_comment_count'], 1)
    self.assertEqual(proj_conv['first_unread_comment_thread_id'], tid_shared)
    self.assertEqual(proj_conv['unread_count'], 0)  # Main unread untouched!

    # Dismiss clears Needs You without advancing main read cursor
    o.call('PATCH', f'/api/v1/comments/{tid_shared}', {'dismissed': True})
    self.assertEqual(o.call('GET', '/api/v1/board')[1]['comment_needs'], [])

    # Human DM between Alice and Bob: comment events go to Bob's SSE, NEVER Owner's SSE!
    st, hdm = alice.call('POST', '/api/v1/messages', {'to': bob.pid, 'body': 'Private guest pair msg'})
    self.assertEqual(st, 200, hdm)
    st, hdm_c = alice.call('POST', f"/api/v1/messages/{hdm['message']['id']}/comments", {
      'quote_text': 'Private guest pair', 'body': 'Side note between guests',
    })
    self.assertEqual(st, 200, hdm_c)
    ev_bob_dm, data_bob_dm = _next_event(sse_stream, 'comment', thread_id=hdm_c['thread']['id'])
    self.assertEqual(ev_bob_dm, 'comment')
    self.assertEqual(data_bob_dm['thread_id'], hdm_c['thread']['id'])
    self.assertNotIn('deliveries', hdm_c['message'])
    with self.app.db.lock:
      self.assertEqual(
        self.app.db.one('SELECT COUNT(*) FROM message_deliveries WHERE message_id=?', (hdm_c['message']['id'],))[0],
        0,
      )
    # Owner cannot read or write this guest<->guest DM comment thread
    st, owner_forbidden = o.call('GET', f"/api/v1/comments/{hdm_c['thread']['id']}")
    self.assertEqual(st, 403, owner_forbidden)
    # Trigger a marker event visible to Owner SSE so we assert Owner SSE never received hdm_c before it
    o_dm = self.api(o, 'POST', 'messages', {'to': pm.pid, 'body': 'Owner marker'})
    seen_owner_cids = []
    for _ in range(30):
      ev_name, ev_data = _sse_frame(owner_sse)
      if ev_name == 'comment':
        seen_owner_cids.append(ev_data.get('conversation_id'))
      if ev_name == 'message' and ev_data.get('id') == o_dm['message']['id']:
        break
    self.assertNotIn(hdm['message']['conversation_id'], seen_owner_cids)

    # Owner GET /api/v1/board must NEVER include Guest<->Guest human_dm comments in comment_needs!
    st_b, b_hdm = o.call('GET', '/api/v1/board')
    self.assertEqual(st_b, 200, b_hdm)
    self.assertFalse(
      any(item['conversation_id'] == hdm['message']['conversation_id'] for item in b_hdm['comment_needs']),
      b_hdm['comment_needs'],
    )

    # Owner<->Guest human_dm comment DOES surface in Owner comment_needs when unread
    st_og, og_dm = alice.call('POST', '/api/v1/messages', {'to': 'owner', 'body': 'Owner and Alice note'})
    self.assertEqual(st_og, 200, og_dm)
    st_ogc, og_c = alice.call('POST', f"/api/v1/messages/{og_dm['message']['id']}/comments", {
      'quote_text': 'Owner and Alice', 'body': 'Followup for owner',
    })
    self.assertEqual(st_ogc, 200, og_c)
    st_b2, b_og = o.call('GET', '/api/v1/board')
    self.assertEqual(st_b2, 200, b_og)
    self.assertTrue(
      any(item['thread_id'] == og_c['thread']['id'] for item in b_og['comment_needs']),
      b_og['comment_needs'],
    )

    # Verify owner_comment_needs uses ix_messages_comment_thread and avoids full table scan on messages
    with self.app.db.lock:
      owner_row = self.app.owner_principal()
      traced = []
      self.app.db.set_trace_callback(traced.append)
      try:
        self.app.owner_comment_needs(self.app.db.conn, owner_row['id'])
      finally:
        self.app.db.set_trace_callback(None)
      q_list = [q for q in traced if 'FROM comment_threads' in q]
      self.assertEqual(len(q_list), 1, traced)
      plan = ' | '.join(r[3] for r in self.app.db.conn.execute('EXPLAIN QUERY PLAN ' + q_list[0]).fetchall())
      self.assertIn('ix_messages_comment_thread', plan, plan)
      self.assertNotRegex(plan, r'(^|\| )SCAN (m|messages)( |$)', plan)

    # Verify close_stopped_progress attaches comment_thread_id & parent_message_id on stopped comment turns
    st_stop, stop_parent = o.call('POST', '/api/v1/messages', {'to': pm.pid, 'body': 'Stop progress parent'})
    self.assertEqual(st_stop, 200, stop_parent)
    st_sc, sc = o.call('POST', f"/api/v1/messages/{stop_parent['message']['id']}/comments", {
      'quote_text': 'Stop progress', 'body': 'Comment turn',
    })
    self.assertEqual(st_sc, 200, sc)
    # Claim & ack all pending messages for pm (including earlier o_dm), so comment sc is active in message_progress
    cl_batch = self.api(pm, 'POST', 'deliveries/claim?wait=0&limit=10', {})
    claimed = cl_batch.get('items') or ([cl_batch] if cl_batch.get('lease_id') else [])
    for item in claimed:
      self.api(pm, 'POST', f"deliveries/{item['lease_id']}/delivered", {})
    self.assertTrue(any(item['message']['id'] == sc['message']['id'] for item in claimed), claimed)
    with self.app.db.tx() as cx:
      last_before = self.app.events.latest_id()
      self.app.close_stopped_progress(cx, pm.pid, self.app.now() + 10, self.app.now())
    evs = [e for e in self.app.events.since(last_before) if e['type'] == 'message_progress']
    matched = [e for e in evs if e['payload'].get('message_id') == sc['message']['id']]
    self.assertTrue(matched, evs)
    self.assertEqual(matched[0]['payload'].get('comment_thread_id'), sc['thread']['id'])
    self.assertEqual(matched[0]['payload'].get('parent_message_id'), stop_parent['message']['id'])


if __name__ == '__main__':
  unittest.main()
