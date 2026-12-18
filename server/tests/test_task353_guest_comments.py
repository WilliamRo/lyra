"""Task #353: a Home's guest shell (lygs_) uses quoted comment threads and project detail on the org that invited it.

Comments from a shell follow its posting rules (session, grant and read-and-post ceiling re-checked, the Guest
message limits shared with chat messages), guests dismiss or reopen only their own threads, and every answer and
live event is the guest projection."""

import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_guest_federation_b1 import _GuestFederationBase, TRUSTED_HOME, UNTRUSTED_ORIGIN  # noqa: E402
from lyra_server.guest_redact import MASK  # noqa: E402
from lyra_server.guest_stream import GuestStream  # noqa: E402

ACCOUNT = 'opalfixture'                                 # the Guest redaction suite's fixtures
PATH = '/Users/' + ACCOUNT + '/research/private.md'
LOCAL = 'lilacfixture' + '.local'
IP = '.'.join(map(str, (100, 89, 41, 12)))
RAW = f'Visible {ACCOUNT} on {LOCAL} at {IP} reads {PATH}'


class Task353GuestShellComments(_GuestFederationBase):

  def setUp(self):
    super().setUp()
    self.o = self.owner()
    self.ag = self.agent(self.o, f'cmagent{self.clock()}'.split('.')[0])
    self.p = self.api(self.o, 'POST', 'projects', {'name': self._testMethodName, 'member_ids': [self.ag.pid]})['project']
    self.cid = self.p['conversation_id']
    self.hidden = self.api(self.o, 'POST', 'projects', {'name': 'Hidden ' + self._testMethodName, 'member_ids': [self.ag.pid]})['project']
    self.mid = self.api(self.o, 'POST', f'conversations/{self.cid}/messages', {'body': 'Quote me, please.'})['message']['id']

  def guest(self, name, **kw):
    kw.setdefault('can_message_agents', True)
    g = self._signup(self.o, name, project_ids=[self.p['id']], **kw)
    shell, login = self._shell_login(name)
    return g, shell, login

  def shell_call(self, shell, method, path, body=None, origin=TRUSTED_HOME, token=None):
    headers = {'Origin': origin, 'Authorization': f'Bearer {token or shell.token}'}
    raw = None
    if body is not None:
      raw = json.dumps(body).encode()
      headers['Content-Type'] = 'application/json'
    return self._http_raw(method, '/api/v1/' + path, headers=headers, body=raw)

  def test_a_shell_creates_reads_replies_and_dismisses_only_its_own_threads(self):
    g, shell, login = self.guest('cmguest')
    self.assertTrue(login['capabilities']['comments_v1'])
    # i. Create, read, reply, dismiss and reopen, from the trusted Home, with CORS for it.
    st, pairs, made = self.shell_call(shell, 'POST', f'messages/{self.mid}/comments', {'quote_text': 'Quote me', 'body': 'Why?'})
    self.assertEqual(st, 200, made)
    self.assertEqual({k.lower(): v for k, v in pairs}.get('access-control-allow-origin'), TRUSTED_HOME)
    tid = made['thread']['id']
    self.assertEqual((made['thread']['quote_text'], made['thread']['created_by']['id']), ('Quote me', g.pid))
    self.assertEqual(self.app.db.one('SELECT source FROM messages WHERE comment_thread_id=?', (tid,))[0], 'guest_api')
    st, _, got = self.shell_call(shell, 'GET', f'comments/{tid}')
    self.assertEqual((st, [m['body'] for m in got['messages']]), (200, ['Why?']))
    st, _, res = self.shell_call(shell, 'POST', f'comments/{tid}/messages', {'body': 'Following up.'})
    self.assertEqual((st, res['thread']['message_count']), (200, 2))
    st, _, res = self.shell_call(shell, 'PATCH', f'comments/{tid}', {'dismissed': True})
    self.assertEqual(st, 200, res)
    self.assertIsNotNone(res['thread']['dismissed_at'])
    st, _, res = self.shell_call(shell, 'PATCH', f'comments/{tid}', {'dismissed': False})
    self.assertEqual((st, res['thread']['dismissed_at']), (200, None))
    # ii. Someone else's thread: read and reply, never dismiss or reopen.
    other = self.api(self.o, 'POST', f'messages/{self.mid}/comments', {'quote_text': 'please', 'body': 'Owner note'})['thread']['id']
    self.assertEqual(self.shell_call(shell, 'GET', f'comments/{other}')[0], 200)
    st, _, res = self.shell_call(shell, 'PATCH', f'comments/{other}', {'dismissed': True})
    self.assertEqual((st, res['error']), (403, 'forbidden'))
    # iii. Not in a project it was never given, not in a one-way chat with an agent.
    hidden_mid = self.api(self.o, 'POST', f"conversations/{self.hidden['conversation_id']}/messages", {'body': 'not yours'})['message']['id']
    st, _, res = self.shell_call(shell, 'POST', f'messages/{hidden_mid}/comments', {'quote_text': 'not', 'body': 'x'})
    self.assertIn(st, (403, 404), res)
    dm = self.api(self.ag, 'POST', 'messages', {'to': g.pid, 'body': 'one-way note'})['message']
    st, _, res = self.shell_call(shell, 'POST', f"messages/{dm['id']}/comments", {'quote_text': 'one-way', 'body': 'x'})
    self.assertEqual((st, res['error']), (403, 'guest_dm_one_way'))
    # iv. Not from an untrusted origin, not with the MCP token, and not once the guest is revoked.
    st, pairs, _ = self.shell_call(shell, 'GET', f'comments/{tid}', origin=UNTRUSTED_ORIGIN)
    self.assertIn(st, (401, 403))
    self.assertFalse(any(k.lower().startswith('access-control-') for k, _ in pairs))
    mcp_tok = self.api(g, 'PATCH', 'me/guest-token', {'enabled': True})['token']
    st, _, res = self._http_raw('GET', f'/api/v1/comments/{tid}', headers={'Authorization': f'Bearer {mcp_tok}'})
    self.assertEqual((st, res['error']), (401, 'guest_token_invalid'))
    self.api(self.o, 'DELETE', f'admin/guests/{g.pid}')
    self.assertIn(self.shell_call(shell, 'POST', f'comments/{tid}/messages', {'body': 'after revoke'})[0], (401, 403))
    self.assertEqual(self.app.db.one('SELECT COUNT(*) FROM messages WHERE comment_thread_id=? AND body=?', (tid, 'after revoke'))[0], 0)

  def test_a_shell_cannot_tell_a_private_chat_from_a_missing_id_and_stops_once_revoked(self):
    """R2 (#3078): the same 404 not_found for a chat outside the grant, an owner-agent DM and an id that does not
    exist, on every comment endpoint; 401 once the shell session is revoked."""
    g, shell, _ = self.guest('cmoracle')
    hidden_mid = self.api(self.o, 'POST', f"conversations/{self.hidden['conversation_id']}/messages", {'body': 'private'})['message']['id']
    hidden_tid = self.api(self.o, 'POST', f'messages/{hidden_mid}/comments', {'quote_text': 'private', 'body': 'x'})['thread']['id']
    dm_mid = self.api(self.o, 'POST', 'messages', {'to': self.ag.pid, 'body': 'owner and agent only'})['message']['id']
    dm_tid = self.api(self.o, 'POST', f'messages/{dm_mid}/comments', {'quote_text': 'owner and agent', 'body': 'x'})['thread']['id']
    missing = 2 ** 40
    for mid, tid in ((hidden_mid, hidden_tid), (dm_mid, dm_tid), (missing, missing)):
      for method, path, body in (('POST', f'messages/{mid}/comments', {'quote_text': 'q', 'body': 'b'}),
                                 ('GET', f'comments/{tid}', None),
                                 ('POST', f'comments/{tid}/messages', {'body': 'b'}),
                                 ('PATCH', f'comments/{tid}', {'dismissed': True})):
        st, _, res = self.shell_call(shell, method, path, body)
        self.assertEqual((st, res.get('error')), (404, 'not_found'), (method, path, res))
    self.api(self.o, 'POST', f'admin/guests/{g.pid}/shell-sessions/revoke')
    for method, path, body in (('GET', f'comments/{hidden_tid}', None), ('POST', f'messages/{hidden_mid}/comments', {'quote_text': 'q', 'body': 'b'}),
                               ('GET', f'comments/{missing}', None)):
      self.assertEqual(self.shell_call(shell, method, path, body)[0], 401, (method, path))
    # A cookie guest keeps its own answers (403 for a chat it may not use).
    st, res = g.call('POST', f'/api/v1/messages/{hidden_mid}/comments', {'quote_text': 'q', 'body': 'b'})
    self.assertEqual(st, 403, res)

  def test_shell_comments_are_queued_within_the_attachment_cap_and_a_replay_is_never_charged(self):
    """R2 (#3078): no jump or awaiting-owner from a shell, at most the shell's attachments per message, and a
    client_msg_id replay at the message limit answers with the original instead of 429."""
    _, shell, _ = self.guest('cmmode')
    tid = self.shell_call(shell, 'POST', f'messages/{self.mid}/comments', {'quote_text': 'Quote', 'body': 'first', 'client_msg_id': 'c-1'})[2]['thread']['id']
    for extra in ({'mode': 'jump'}, {'mode': 'steer'}, {'awaiting_owner': True}, {'attachment_ids': list(range(1, 10))}):
      st, _, res = self.shell_call(shell, 'POST', f'comments/{tid}/messages', dict({'body': 'x'}, **extra))
      self.assertEqual(st, 422, (extra, res))
      st, _, res = self.shell_call(shell, 'POST', f'messages/{self.mid}/comments', dict({'quote_text': 'Quote', 'body': 'x'}, **extra))
      self.assertEqual(st, 422, (extra, res))
    self.assertEqual(self.app.db.one("SELECT COUNT(*) FROM messages WHERE comment_thread_id=? AND mode!='queue'", (tid,))[0], 0)
    # Up to the per-chat limit (5 a minute), then replays of both a reply and a thread are answered, not refused.
    for i in range(3):
      self.assertEqual(self.shell_call(shell, 'POST', f'comments/{tid}/messages', {'body': f'r{i}', 'client_msg_id': f'r-{i}'})[0], 200)
    reply_id = self.app.db.one('SELECT id FROM messages WHERE client_msg_id=?', ('r-2',))[0]
    self.assertEqual(self.shell_call(shell, 'POST', f'conversations/{self.cid}/messages', {'body': 'chat'})[0], 200)
    st, _, res = self.shell_call(shell, 'POST', f'comments/{tid}/messages', {'body': 'r3', 'client_msg_id': 'r-3'})
    self.assertEqual((st, res['error']), (429, 'rate_limited'))
    st, _, res = self.shell_call(shell, 'POST', f'comments/{tid}/messages', {'body': 'r2', 'client_msg_id': 'r-2'})
    self.assertEqual((st, res['message']['id'], res.get('duplicate')), (200, reply_id, True))
    st, _, res = self.shell_call(shell, 'POST', f'messages/{self.mid}/comments', {'quote_text': 'Quote', 'body': 'first', 'client_msg_id': 'c-1'})
    self.assertEqual((st, res['thread']['id'], res.get('duplicate')), (200, tid, True))
    self.assertEqual(self.app.db.one('SELECT COUNT(*) FROM comment_threads WHERE parent_message_id=?', (self.mid,))[0], 1)

  def test_shell_comment_writes_share_the_guest_message_limits_and_a_read_only_shell_cannot_write(self):
    _, shell, _ = self.guest('cmlimit')
    # Five Guest messages a minute in one chat, chat messages and comments counted together.
    for i in range(3):
      st, _, res = self.shell_call(shell, 'POST', f'conversations/{self.cid}/messages', {'body': f'chat {i}'})
      self.assertEqual(st, 200, res)
    tid = self.shell_call(shell, 'POST', f'messages/{self.mid}/comments', {'quote_text': 'Quote', 'body': 'c1'})[2]['thread']['id']
    self.assertEqual(self.shell_call(shell, 'POST', f'comments/{tid}/messages', {'body': 'c2'})[0], 200)
    st, _, res = self.shell_call(shell, 'POST', f'comments/{tid}/messages', {'body': 'c3'})
    self.assertEqual((st, res['error']), (429, 'rate_limited'))
    st, _, res = self.shell_call(shell, 'POST', f'messages/{self.mid}/comments', {'quote_text': 'me', 'body': 'c4'})
    self.assertEqual((st, res['error']), (429, 'rate_limited'))
    self.assertEqual(self.app.db.one("SELECT COUNT(*) FROM messages WHERE conversation_id=? AND comment_thread_id IS NOT NULL"
                                     " AND source='guest_api'", (self.cid,))[0], 2)
    # Dismissing writes no message: the limit does not stop it.
    self.assertEqual(self.shell_call(shell, 'PATCH', f'comments/{tid}', {'dismissed': True})[0], 200)

  def test_shell_answers_and_live_comment_events_are_the_guest_projection(self):
    g, shell, _ = self.guest('cmmask')
    start = self.app.events.latest_id()
    st, _, made = self.shell_call(shell, 'POST', f'messages/{self.mid}/comments', {'quote_text': 'Quote me', 'body': 'Looking.'})
    tid = made['thread']['id']
    # Someone else writes host and account details into the thread; the shell reads them masked.
    self.api(self.o, 'POST', f'comments/{tid}/messages', {'body': RAW})
    for path in (f'comments/{tid}', f'conversations/{self.cid}/messages'):
      st, _, page = self.shell_call(shell, 'GET', path)
      self.assertEqual(st, 200, page)
      encoded = json.dumps(page)
      self.assertIn(MASK, encoded)
      for value in (ACCOUNT, LOCAL, IP, 'private.md'):
        self.assertNotIn(value, encoded)
    self.assertEqual(self.api(self.o, 'GET', f'comments/{tid}')['messages'][-1]['body'], RAW)
    # The live stream: 'comment' events reach the shell, with ids and flags only.
    principal = self.app.guest_shell_bearer(shell.token, TRUSTED_HOME, '127.0.0.1')
    stream = GuestStream(self.app, principal, shell.token, True, auth_mode='shell_bearer')
    with self.app.db.read():
      stream.prime(self.app.events.session_seq)
    active, frames = stream.process(self.app.events.since(start), self.app.events.session_seq)
    self.assertTrue(active)
    comments = [payload for _, kind, payload in frames if kind == 'comment']
    self.assertTrue(comments)
    for payload in comments:
      self.assertLessEqual(set(payload), {'type', 'op', 'thread_id', 'parent_message_id', 'conversation_id', 'dismissed',
                                          'sender_id', 'message_id', 'mentions_me'})
      self.assertNotIn(ACCOUNT, json.dumps(payload))

  def test_shell_project_detail_reads_its_projects_only(self):
    _, shell, _ = self.guest('cmproj')
    task = self.api(self.o, 'POST', f"projects/{self.p['id']}/tasks", {'title': 'Shell detail task', 'assignee_ids': [self.ag.pid]})['task']
    st, pairs, res = self.shell_call(shell, 'GET', f"projects/{self.p['id']}")
    self.assertEqual(st, 200, res)
    self.assertEqual({k.lower(): v for k, v in pairs}.get('access-control-allow-origin'), TRUSTED_HOME)
    self.assertIn(task['id'], [t['id'] for t in res['project']['tasks']])
    self.assertIn(self.shell_call(shell, 'GET', f"projects/{self.hidden['id']}")[0], (403, 404))


if __name__ == '__main__':
  unittest.main()
