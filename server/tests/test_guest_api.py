"""D34. Exercise the browser, REST and MCP contracts against a temporary Board."""
import json
from pathlib import Path, PurePosixPath
import sqlite3
import sys
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_server import Client, PASSWORD, ServerCase
from schema_fixtures import as_v47
from test_billing import load_script
from lyra_server import __version__, backup, security
from lyra_server.db import Database
from lyra_server.events import ApiError
from lyra_server.guest_stream import GuestStream
from lyra_server.guest_redact import MASK, mask_credentials
from lyra_server.registry import clean_capabilities


# Synthetic POSIX paths must exercise the same redaction rules on every test OS.
SAMPLE_HOME = PurePosixPath('/', 'home', 'maskfixture')


class GuestApiTests(ServerCase):
  serial = 0

  def setUp(self):
    type(self).serial += 1
    tag = str(self.serial)
    self.clock.advance(3601)
    self.o = self.owner()
    self.a = self.agent(self.o, 'reader' + tag)
    self.proj = self.api(self.o, 'POST', 'projects',
                         {'name': 'Shared ' + tag, 'member_ids': [self.a.pid]})['project']
    self.cid = self.proj['conversation_id']
    self.path = f'conversations/{self.cid}/messages'
    self.g = self.signup('visitor' + tag, project_ids=[self.proj['id']])
    self.admin = f'admin/guests/{self.g.pid}'
    self.b = Client(self.base, origin=None)

  def signup(self, name, **grants):
    code = self.api(self.o, 'POST', 'admin/guests/invites', grants)['code']
    client = Client(self.base)
    user = self.api(client, 'POST', 'auth/guest/signup',
                    {'code': code, 'username': name, 'password': PASSWORD})['user']
    client.pid = user['principal_id']
    return client

  def activate(self, write=False):
    if write:
      self.api(self.o, 'PATCH', self.admin, {'api_ceiling': 'read_post'})
    self.b.token = self.api(self.g, 'PATCH', 'me/guest-token', {'enabled': True})['token']

  def rpc(self, method='tools/call', **params):
    st, response = self.b.call('POST', '/mcp', {'jsonrpc': '2.0', 'id': 1, 'method': method, 'params': params})
    self.assertEqual(st, 200, response)
    return response

  def tool(self, name, status=200, **args):
    response = self.rpc(name=name, arguments=args)
    self.assertIn('result', response, response)
    result = response['result']
    data = result['structuredContent']
    self.assertEqual(result['isError'], status != 200, result)
    if status != 200:
      self.assertEqual(data['status'], status, result)
    self.assertEqual(json.loads(result['content'][0]['text']), data)
    return data

  def task(self):
    return self.api(self.o, 'POST', f"projects/{self.proj['id']}/tasks",
                    {'title': 'Granted', 'assignee_ids': [self.a.pid]})['task']

  def test_controls_rotation_pause_revocation_and_account_disable(self):
    def meta():
      result = self.api(self.g, 'GET', 'me/guest-token')
      self.assertEqual(set(result), {'enabled', 'has_token', 'prefix', 'last_used_at', 'rotated_at', 'ceiling',
                                     'can_create_live_widget', 'invite_can_create_live_widget',
                                     'effective_can_create_live_widget', 'can_edit_widget_state',
                                     'invite_can_edit_widget_state', 'effective_can_edit_widget_state',
                                     'token_can_edit_widget_state', 'effective_token_can_edit_widget_state'})
      return result

    def revoked():
      self.assertEqual(self.api(self.b, 'GET', 'me', expected=401)['error'], 'guest_token_invalid')

    self.assertEqual(meta(), dict(ceiling='read_only', enabled=False, has_token=False,
                                  prefix=None, last_used_at=None, rotated_at=None,
                                  can_create_live_widget=False, invite_can_create_live_widget=False,
                                  effective_can_create_live_widget=False, can_edit_widget_state=False,
                                  invite_can_edit_widget_state=False, effective_can_edit_widget_state=False,
                                  token_can_edit_widget_state=False, effective_token_can_edit_widget_state=False))
    self.api(self.g, 'PATCH', 'me/guest-token', {'enabled': 1}, 422)
    self.api(self.o, 'PATCH', self.admin, {'api_ceiling': 'other'}, 422)
    self.api(self.g, 'POST', self.admin + '/token/rotate', {}, 403)
    self.api(self.g, 'PATCH', self.admin, {'api_ceiling': 'read_post'}, 403)
    self.activate()
    self.assertEqual(self.g.last_headers['Cache-Control'], 'no-store')
    self.assertRegex(self.b.token, r'^lyg_[\w-]{43}$')
    digest = security.token_hash(self.b.token)
    self.assertEqual(self.app.db.one('SELECT token_hash FROM guest_tokens WHERE principal_id=?',
                                     (self.g.pid,))[0], digest)
    self.assertNotIn('token', self.api(self.g, 'PATCH', 'me/guest-token', {'enabled': True}))
    now = self.clock()
    self.assertEqual(self.api(self.b, 'GET', 'me')['id'], self.g.pid)
    self.clock.advance(59)
    self.tool('get_me')
    self.assertEqual(meta()['last_used_at'], now)
    self.clock.advance(1)
    self.tool('get_me')
    self.assertEqual(meta()['last_used_at'], now + 60)
    view = next(r for r in self.api(self.o, 'GET', 'admin/guests')['guests'] if r['guest_id'] == self.g.pid)
    self.assertEqual((view['api_ceiling'], view['token_enabled'], view['has_token'], view['token_prefix']),
                     ('read_only', True, True, self.b.token[:10]))
    for secret in (digest, self.b.token):
      self.assertNotIn(secret, str(view))
    self.api(self.g, 'PATCH', 'me/guest-token', {'enabled': False})
    revoked()
    self.assertTrue(meta()['has_token'])
    self.assertNotIn('token', self.api(self.g, 'PATCH', 'me/guest-token', {'enabled': True}))
    self.tool('get_me')
    for who, path in [(self.g, 'me/guest-token/rotate'), (self.o, self.admin + '/token/rotate')]:
      changed = self.api(who, 'POST', path, {}, 201)
      self.assertEqual(who.last_headers['Cache-Control'], 'no-store')
      revoked()
      self.b.token = changed['token']
      self.assertIsNone(meta()['last_used_at'])
      self.tool('get_me')
    self.api(self.o, 'POST', self.admin + '/token/revoke', {})
    revoked()
    self.assertIsNone(meta()['prefix'])
    self.activate()
    self.api(self.o, 'PATCH', self.admin, {'api_ceiling': 'disabled'})
    revoked()
    self.assertFalse(meta()['has_token'])
    self.api(self.o, 'POST', self.admin + '/token/rotate', {}, 409)
    self.api(self.g, 'POST', 'me/guest-token/rotate', {}, 403)
    self.api(self.g, 'PATCH', 'me/guest-token', {'enabled': True}, 403)
    self.activate(write=True)
    self.api(self.o, 'DELETE', self.admin)
    revoked()
    self.api(self.o, 'POST', self.admin + '/enable', {})
    revoked()
    row = self.app.db.one('SELECT ceiling,token_hash,token_prefix,enabled FROM guest_tokens WHERE principal_id=?',
                          (self.g.pid,))
    self.assertEqual(tuple(row), ('read_post', None, None, 0))

  def test_closed_catalog_no_agent_presence_no_ambient_cookie_or_unlisted_routes(self):
    self.activate()
    for method, path in (('GET', 'auth/me'), ('GET', 'admin/guests'), ('GET', 'me/roles'),
                         ('GET', 'me/guest-token'), ('PATCH', 'me/guest-token'), ('POST', 'me/guest-token/rotate'),
                         ('GET', 'board'), ('POST', 'checkin'), ('POST', 'messages'), ('POST', 'attachments'),
                         ('GET', 'memory'), ('GET', 'skills'), ('POST', 'claim'), ('GET', 'unlisted')):
      result = self.api(self.b, method, path, expected=401)
      self.assertEqual(result['error'], 'guest_token_invalid')
    self.assertEqual(self.o.call('GET', '/api/v1/admin/guests',
                                 headers={'Authorization': 'Bearer ' + self.b.token})[0], 401)
    self.assertEqual(self.b.call('GET', '/mcp')[0], 401)
    with mock.patch.object(self.app, 'touch_mcp_presence') as touched:
      init = self.rpc('initialize')['result']
      self.assertNotIn('events', init['capabilities'])
      self.assertEqual(init['serverInfo'], {'name': 'lyra', 'version': __version__})
      catalog = self.rpc('tools/list')['result']['tools']
      self.assertEqual({t['name'] for t in catalog},
                       {'get_me', 'list_conversations', 'read_conversation', 'search_messages',
                        'get_message_location', 'get_task_timeline', 'read_attachment',
                        'mark_conversation_read', 'send_message', 'widget_send',
                        'widget_state', 'widget_patch', 'widget_audit'})
      self.assertEqual(len(catalog), 13)
      for action in ('list', 'create', 'history'):
        self.assertEqual(self.tool('calendar', status=403, action=action)['error'], 'forbidden')
      self.assertTrue(all(not t['inputSchema']['additionalProperties'] for t in catalog))
      for name in ('get_pending_messages', 'pin_message', 'write_diary', 'get_memory_delta', 'get_skill', 'react',
                   'update_avatar', 'ask_owner', 'upload_attachment', 'list_teammates', 'reply_message'):
        self.assertEqual(self.rpc(name=name)['error']['code'], -32602)
      self.assertEqual(self.rpc('events/list')['error']['code'], -32601)
      self.assertEqual(self.rpc(name='get_me', arguments={'principal_id': self.a.pid})['error']['code'], -32602)
      me = self.tool('get_me')
      self.assertEqual(me, self.api(self.b, 'GET', 'me'))
      self.assertEqual(set(me), {'id', 'name', 'ceiling', 'org_name', 'can_message_agents',
                                 'can_create_live_widget', 'can_edit_widget_state', 'token_can_edit_widget_state',
                                 'effective_token_can_edit_widget_state', 'federation_version', 'capabilities', 'avatar'})
      touched.assert_not_called()
    self.assertIsNone(self.app.db.one('SELECT 1 FROM presence WHERE principal_id=?', (self.g.pid,)))
    self.api(self.o, 'PATCH', self.admin, {'api_ceiling': 'read_post'})
    self.assertEqual(self.b.call('POST', '/mcp', {'jsonrpc': '2.0', 'method': 'tools/call',
      'params': {'name': 'send_message', 'arguments': {'body': 'notification', 'conversation_id': self.cid}}})[0], 202)
    self.assertEqual(self.app.db.one('SELECT count(*) FROM messages WHERE conversation_id=?', (self.cid,))[0], 0)

  def test_shared_projection_search_pagination_and_errors(self):
    self.activate()
    raw = f'Visible {SAMPLE_HOME}/private.md'
    task = self.task()
    for _ in range(51):
      self.app.send(self.app.owner_principal(), body=raw, conversation_id=self.cid)
    page = self.api(self.b, 'GET', self.path + '?limit=100')
    self.assertEqual(len(page['messages']), 50)
    mid = page['newest_id']
    self.assertEqual(self.tool('read_conversation', conversation_id=self.cid), page)
    self.assertEqual(self.api(self.g, 'GET', self.path + '?limit=50'), page)
    self.assertIn(MASK, page['messages'][0]['body'])
    self.assertNotIn('maskfixture', str(page))
    self.assertEqual(len(self.tool('read_conversation', conversation_id=self.cid, before=page['oldest_id'])['messages']), 1)
    self.assertEqual(self.tool('read_conversation', conversation_id=self.cid, after=mid)['messages'], [])
    self.assertEqual(self.tool('get_message_location', message_id=mid)['conversation_id'], self.cid)
    self.assertEqual(self.tool('search_messages', query='maskfixture')['results'], [])
    self.assertEqual(len(self.tool('search_messages', query='Visible', conversation_id=self.cid)['results']), 20)
    self.assertEqual(self.tool('get_task_timeline', task_id=task['id']),
                     self.api(self.b, 'GET', f"tasks/{task['id']}/timeline"))
    self.api(self.b, 'GET', 'attachments/limits')
    self.api(self.b, 'GET', f'conversations/{self.cid}/pins')
    self.assertEqual(self.api(self.b, 'POST', self.path, {'body': 'x'}, 403)['error'], 'guest_token_read_only')
    self.assertEqual(self.tool('send_message', 403, conversation_id=self.cid, body='x')['error'], 'guest_token_read_only')
    self.assertEqual(self.tool('mark_conversation_read', conversation_id=self.cid)['last_read_message_id'], mid)
    self.api(self.b, 'POST', f'conversations/{self.cid}/read', {'last_read_message_id': mid})
    self.api(self.o, 'PATCH', self.admin, {'project_ids': []})
    for path in ('conversations/{}', 'conversations/{}/messages', 'conversations/{}/pins',
                 'messages/search?q=Visible&conversation_id={}', 'messages/{}/location', 'tasks/{}/timeline'):
      visible_id = mid if path.startswith('messages/{}') else task['id'] if path.startswith('tasks/') else self.cid
      self.assertEqual(self.api(self.b, 'GET', path.format(visible_id), expected=404),
                       self.api(self.b, 'GET', path.format(9999999), expected=404))
    self.assertEqual(self.tool('get_message_location', 404, message_id=mid),
                     self.tool('get_message_location', 404, message_id=9999999))
    self.assertEqual(self.tool('read_conversation', 404, conversation_id=self.cid)['error'], 'not_found')
    self.assertEqual(self.tool('search_messages', 404, query='Visible', conversation_id=self.cid)['error'], 'not_found')
    self.assertNotIn('maskfixture', str(self.api(self.b, 'GET', self.path + f'?limit={SAMPLE_HOME}/x', expected=422)))

  def test_sources_replies_mention_limits_and_secret_floor(self):
    self.activate(write=True)
    b, c = [self.agent(self.o, 'extra' + str(self.serial) + x) for x in ('a', 'b')]
    cid = self.api(self.o, 'POST', 'projects', {'name': 'Peers', 'member_ids': [self.a.pid, b.pid, c.pid]})['project']
    self.api(self.o, 'PATCH', self.admin, {'project_ids': [cid['id']], 'can_message_agents': True})
    cid = cid['conversation_id']
    path = f'conversations/{cid}/messages'
    for text in ('@all', '@Everyone', f'@{self.a.handle} @{b.handle} @{c.handle}'):
      self.assertEqual(self.api(self.b, 'POST', path, {'body': text}, 422)['error'], 'too_many_mentions')
      self.assertEqual(self.tool('send_message', 422, conversation_id=cid, body=text)['error'], 'too_many_mentions')
    body = f'@{b.handle} @{self.a.handle} @{b.handle} @unlisted @owner'
    first = self.api(self.b, 'POST', path, {'body': body})['message']
    self.assertEqual(first['body'], body)
    self.assertEqual(first['mentions'], [b.handle, self.a.handle, 'owner'])
    self.assertEqual(self.app.db.one('SELECT count(*) FROM message_deliveries WHERE message_id=?', (first['id'],))[0], 2)
    second = self.tool('send_message', conversation_id=cid, body='ok', reply_to=first['id'])['message']
    self.assertEqual(second['reply_to']['id'], first['id'])
    for msg, source in [(first, 'guest_api'), (second, 'guest_mcp')]:
      self.assertNotIn('source', msg)
      self.assertEqual(tuple(self.app.db.one('SELECT source,mode FROM messages WHERE id=?', (msg['id'],))), (source, 'queue'))
    for key in ('attachment_ids', 'mode', 'source', 'comment_thread_id'):
      self.api(self.b, 'POST', path, {'body': 'x', key: 1}, 422)
    self.api(self.b, 'POST', path, {'body': 'x', 'reply_to': 999999}, 404)
    self.assertEqual(mask_credentials(self.b.token), MASK)
    for actor in (self.o, self.a, self.b):
      self.assertEqual(self.api(actor, 'POST', path, {'body': self.b.token}, 422)['error'], 'credential_rejected')
    self.assertNotIn('guest_api', str(self.tool('read_conversation', conversation_id=cid)))

  def dm(self, body='Guest parcel', **extra):
    return self.api(self.a, 'POST', 'messages', {'to': self.g.pid, 'body': body, **extra})['message']

  def test_agent_guest_first_delivery_and_one_way_after_scope_loss(self):
    self.activate(write=True)
    cookie = next(c.value for c in self.g.jar if c.name == 'lyra_session')
    guest = self.app.db.one('SELECT * FROM principals WHERE id=?', (self.g.pid,))
    stream = GuestStream(self.app, guest, cookie, True)
    with self.app.db.lock:
      stream.prime(self.app.events.session_seq)
    cursor = self.app.events.latest_id()
    msg = self.dm()
    cid, mid = msg['conversation_id'], msg['id']
    self.assertEqual((msg['conversation_kind'], msg['state'], msg['deliveries']), ('agent_guest', 'delivered', []))
    self.assertEqual(self.app.db.one('SELECT dm_pair_key FROM conversations WHERE id=?', (cid,))[0],
                     f'ag:{self.a.pid}:{self.g.pid}')
    batch = self.app.events.since(cursor)
    self.assertEqual(batch[-1]['payload']['conversation_kind'], 'agent_guest')
    active, updates = stream.process(batch, self.app.events.session_seq)
    self.assertTrue(active)
    self.assertEqual([p['id'] for _, k, p in updates if k == 'message'], [mid])
    self.assertFalse(self.app.db.one('SELECT 1 FROM message_deliveries WHERE message_id=?', (mid,)))
    self.assertEqual(self.api(self.a, 'POST', f'conversations/{cid}/messages', {'body': 'second'})['message']['state'],
                     'delivered')
    self.api(self.o, 'PATCH', self.admin, {'project_ids': []})
    chat, = self.tool('list_conversations')['conversations']
    self.assertTrue(chat['read_only'])
    self.assertEqual(chat['read_only_reason'], 'guest_dm_one_way')
    self.assertEqual({p['id'] for p in chat['members']}, {self.g.pid, self.a.pid})
    for person in chat['members']:
      self.assertEqual(set(person), {'id', 'display_name', 'handle', 'kind', 'avatar'})
    self.assertEqual(self.tool('read_conversation', conversation_id=cid)['read_only_reason'], 'guest_dm_one_way')
    self.assertEqual(self.tool('send_message', 403, conversation_id=cid, body='no')['error'], 'guest_dm_one_way')
    self.assertEqual(self.api(self.b, 'POST', f'conversations/{cid}/messages',
                              {'body': 'no'}, 403)['error'], 'guest_dm_one_way')
    for path, fields in [('messages', {'to': self.a.handle}), (f'conversations/{cid}/messages', {}),
                         (f'messages/{mid}/reply', {}), (f'messages/{mid}/comments', {'quote_text': 'Guest'})]:
      self.assertEqual(self.api(self.g, 'POST', path, {'body': 'no', **fields}, 403)['error'], 'guest_dm_one_way')
    self.api(self.g, 'PUT', f'messages/{mid}/reactions/%F0%9F%91%8D', {}, 403)
    self.assertEqual(self.api(self.a, 'POST', f'messages/{mid}/comments',
                              {'quote_text': 'Guest', 'body': 'no'}, 403)['error'], 'read_only')
    self.api(self.a, 'PUT', f'conversations/{cid}/pins/{mid}', {}, 403)
    self.api(self.g, 'POST', 'attachments?conversation_id=' + str(cid), b'\x89PNG\r\n\x1a\n' + b'x'*40, 403)
    self.assertEqual(self.api(self.a, 'POST', f'conversations/{cid}/messages', {'body': 'x'}, 403)['error'],
                     'no_shared_scope')
    self.assertEqual(self.api(self.a, 'POST', 'messages', {'to': self.g.pid, 'body': 'x'}, 404)['error'],
                     'no_recipient')
    self.api(self.o, 'PATCH', self.admin, {'project_ids': [self.proj['id']]})
    self.api(self.o, 'DELETE', self.admin)
    self.assertEqual(self.api(self.a, 'POST', 'messages', {'to': self.g.pid, 'body': 'x'}, 409)['error'],
                     'recipient_not_admitted')

  def test_direct_task_grant_and_group_only_posts(self):
    task = self.task()
    self.api(self.o, 'PATCH', self.admin, {'project_ids': [], 'task_ids': [task['id']]})
    self.activate(write=True)
    self.dm()
    post = self.tool('send_message', conversation_id=task['conversation_id'], body='task only')
    self.assertEqual(post['message']['body'], 'task only')
    self.api(self.b, 'POST', self.path, {'body': 'outside assignment'}, 404)
    dm = self.api(self.o, 'POST', 'messages', {'to': self.g.pid, 'body': 'browser only'})['message']
    cid = dm['conversation_id']
    self.assertEqual(self.tool('send_message', 403, conversation_id=cid, body='no')['error'], 'guest_dm_one_way')
    self.api(self.b, 'POST', f'conversations/{cid}/messages', {'body': 'no'}, 403)
    self.api(self.g, 'POST', f'conversations/{cid}/messages', {'body': 'human reply'})

  def test_one_way_attachments_owner_audit_and_read_all_isolation(self):
    self.activate()
    other = self.agent(self.o, 'auditor' + str(self.serial))
    self.api(self.o, 'POST', 'senate/consul', {'principal_id': other.pid})
    data = f'Guest document {SAMPLE_HOME}/file.txt'.encode()
    headers = {'X-Filename': 'hello.txt', 'Content-Type': 'text/plain'}
    status, view = self.a.call('POST', '/api/v1/attachments', data, headers)
    self.assertEqual(status, 200, view)
    aid = view['attachment']['id']
    self.api(self.b, 'GET', f'attachments/{aid}', expected=404)
    msg = self.dm('UniqueParcelD34', attachment_ids=[aid])
    mid, cid = msg['id'], msg['conversation_id']
    self.assertEqual(self.api(self.b, 'GET', f'attachments/{aid}'), data)
    attachment = self.tool('read_attachment', attachment_id=aid)
    self.assertIn(MASK, attachment['text'])
    self.assertNotIn('maskfixture', str(attachment))
    self.assertTrue(self.api(self.o, 'GET', f'conversations/{cid}/messages')['read_only'])
    self.api(self.o, 'POST', f'conversations/{cid}/messages', {'body': 'auditor'}, 403)
    self.assertEqual(self.api(self.o, 'GET', f'attachments/{aid}'), data)
    self.assertIn(cid, {r['id'] for r in self.api(self.a, 'GET', 'conversations')['conversations']})
    ordinary = self.agent(self.o, 'ordinary' + str(self.serial))
    self.assertNotIn(cid, {r['id'] for r in self.api(ordinary, 'GET', 'conversations')['conversations']})
    listing = {r['id']: r for r in self.api(other, 'GET', 'conversations')['conversations']}
    self.assertTrue(listing[cid]['read_only'])
    self.assertEqual(self.api(other, 'GET', f'attachments/{aid}'), data)
    self.assertEqual(self.api(ordinary, 'GET', 'messages/search?q=UniqueParcelD34')['results'], [])
    self.assertEqual(self.api(other, 'GET', 'messages/search?q=UniqueParcelD34')['results'][0]['id'], mid)
    for path in (f'conversations/{cid}', f'conversations/{cid}/messages', f'conversations/{cid}/pins',
                 f'messages/{mid}/location', f'messages/{mid}/lifecycle', f'attachments/{aid}',
                 f'messages/search?q=UniqueParcelD34&conversation_id={cid}'):
      self.api(ordinary, 'GET', path, expected=403)
      self.api(other, 'GET', path)
    self.api(other, 'POST', f'conversations/{cid}/messages', {'body': 'no'}, 403)
    self.assertIn(other.call('POST', '/api/v1/favorites', {'item_type': 'message', 'item_id': mid})[0], (403, 404))
    self.api(other, 'POST', 'diary', {'body': 'reference', 'message_id': mid}, 404)
    # A local Consul's native bearer carries no Remote MCP opt-in.
    for name, args in [('read_conversation', {'conversation_id': cid}), ('read_attachment', {'attachment_id': aid}),
                       ('get_message_location', {'message_id': mid})]:
      st, rpc = other.call('POST', '/mcp', {'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
                                            'params': {'name': name, 'arguments': args}})
      self.assertEqual(st, 200, rpc)
      self.assertTrue(rpc['result']['isError'], rpc)
      self.assertEqual(rpc['result']['structuredContent']['status'], 403)

    outsider = self.signup('different' + str(self.serial), project_ids=[self.proj['id']])
    for path in ('conversations/{}', 'conversations/{}/messages', 'messages/{}/location'):
      hidden = mid if path.startswith('messages/') else cid
      self.assertEqual(self.api(outsider, 'GET', path.format(hidden), expected=404),
                       self.api(outsider, 'GET', path.format(9999999), expected=404))
    self.api(outsider, 'POST', f'conversations/{cid}/messages', {'body': 'test'}, 404)
    self.api(outsider, 'POST', f'messages/{mid}/reply', {'body': 'test'}, 404)
    self.assertNotIn(cid, {r['id'] for r in self.api(outsider, 'GET', 'conversations')['conversations']})
    self.assertFalse(self.app.db.one('SELECT 1 FROM mcp_event_outbox WHERE conversation_id=?', (cid,)))

  def test_sliding_read_write_invalid_and_dm_limits(self):
    self.activate(write=True)
    for i in range(10):
      self.dm(str(i))
    self.api(self.a, 'POST', 'messages', {'to': self.g.pid, 'body': 'overflow'}, 429)
    for _ in range(119):
      self.api(self.b, 'GET', 'me')
    self.tool('get_me')
    self.api(self.b, 'GET', 'me', expected=429)
    self.assertGreaterEqual(int(self.b.last_headers['Retry-After']), 1)
    self.clock.advance(60)
    self.dm('open')
    self.tool('get_me')
    task1, task2 = self.task(), self.task()
    for minute in range(6):
      for _ in range(4):
        self.api(self.b, 'POST', self.path, {'body': 'rest'})
      self.tool('send_message', conversation_id=self.cid, body='mcp')
      if not minute:
        self.api(self.b, 'POST', self.path, {'body': 'per chat'}, 429)
      for _ in range(5):
        self.api(self.b, 'POST', f"conversations/{task1['conversation_id']}/messages", {'body': 'post'})
      if not minute:
        self.tool('send_message', 429, conversation_id=task2['conversation_id'], body='global')
      self.clock.advance(60)
    self.api(self.b, 'POST', self.path, {'body': 'hour'}, 429)
    self.clock.advance(3600)
    self.api(self.b, 'POST', self.path, {'body': 'reset'})
    self.b.token = 'lyg_' + 'test' * 10
    for _ in range(10):
      self.api(self.b, 'GET', 'me', expected=401)
    self.assertEqual(self.b.call('POST', '/mcp', {})[0], 429)
    self.clock.advance(60)
    self.assertEqual(self.b.call('POST', '/mcp', {})[0], 401)

  def test_recheck_in_transaction_and_policy_on_dm(self):
    self.activate(write=True)
    actor = self.app.guest_bearer(self.b.token, 'local')
    self.api(self.o, 'PATCH', self.admin, {'api_ceiling': 'read_only'})
    with self.assertRaises(ApiError) as caught:
      self.app.guest_post(actor, self.cid, {'body': 'late'}, 'guest_api')
    self.assertEqual(caught.exception.code, 'guest_token_read_only')
    self.api(self.g, 'POST', 'me/guest-token/rotate', {}, 201)
    with self.assertRaises(ApiError) as caught:
      self.app.mark_read(actor, self.cid, None)
    self.assertEqual(caught.exception.code, 'guest_token_invalid')
    self.api(self.a, 'POST', 'messages', {'to': self.g.pid, 'body': self.b.token}, 422)
    self.api(self.o, 'PATCH', 'hooks/3', {'action': 'hard_block', 'chat_kinds': ['agent_agent']})
    try:
      denied = self.api(self.a, 'POST', 'messages', {'to': self.g.pid, 'body': 'Bearer ' + 'sample' * 4}, 422)
      self.assertEqual(denied['error'], 'policy_rejected')
    finally:
      self.api(self.o, 'PATCH', 'hooks/3', {'action': 'warn', 'chat_kinds': ['owner_agent','agent_agent','project','task']})

  def test_v40_upgrade_and_export_before_downgrade(self):
    path = Path(self.dir) / 'downgrade.sqlite'
    script = load_script('downgrade_v41')
    self.activate(write=True)
    self.api(self.b, 'POST', self.path, {'body': 'APIgroup'})
    self.tool('send_message', conversation_id=self.cid, body='MCPgroup')
    headers = {'X-Filename': 'note.txt', 'Content-Type': 'text/plain'}
    aid = self.a.call('POST', '/api/v1/attachments', b'hello', headers)[1]['attachment']['id']
    msg = self.dm('export only', attachment_ids=[aid])
    cid = msg['conversation_id']
    self.api(self.b, 'POST', f'conversations/{cid}/read', {})
    self.api(self.g, 'POST', 'favorites', {'item_type': 'message', 'item_id': msg['id']})
    db = sqlite3.connect(path)
    with self.app.db.lock:
      self.app.db.conn.backup(db)
    db.close()
    as_v47(path)
    self.assertEqual(load_script('downgrade_v47').main([str(path), '--yes']), 0)
    self.assertEqual(load_script('downgrade_v46').main([str(path), '--yes']), 0)
    self.assertEqual(load_script('downgrade_v45').main(
      [str(path), '--export', str(path.with_suffix('.v45.json')), '--yes']), 0)
    self.assertEqual(load_script('downgrade_v44').main(
      [str(path), '--export', str(path.with_suffix('.v44.json')), '--yes']), 0)
    self.assertEqual(load_script('downgrade_v43').main(
      [str(path), '--export', str(path.with_suffix('.v43.json')), '--yes']), 0)
    self.assertEqual(load_script('downgrade_v42').main(
      [str(path), '--export', str(path.with_suffix('.v42.json')), '--yes']), 0)
    counts = backup.row_counts(path)
    export = path.with_suffix('.json')
    args = [str(path), '--export', str(export)]
    self.assertEqual(script.main(args), 0)
    self.assertFalse(export.exists())
    with mock.patch.object(script.os, 'fsync', side_effect=OSError('disk failure')), self.assertRaises(OSError):
      script.main(args + ['--yes'])
    self.assertEqual(script.main(args + ['--yes']), 2)
    self.assertEqual(backup.row_counts(path), counts)
    export.unlink()
    self.assertEqual(script.main(args + ['--yes']), 0)
    tables = json.loads(export.read_text('utf-8'))['tables']
    self.assertEqual(len(tables['guest_tokens']), counts['guest_tokens'])
    self.assertIn(aid, {r['id'] for r in tables['attachments']})
    self.assertIn(cid, {r['conversation_id'] for r in tables['conversation_reads']})
    self.assertEqual({r['source'] for r in tables['message_sources']}, {'guest_api', 'guest_mcp'})
    self.assertNotIn(self.b.token, str(tables))
    counts40 = backup.row_counts(path)
    self.assertNotIn('guest_tokens', counts40)
    self.assertEqual(counts40['messages'], counts['messages'] - len(tables['messages']))
    c = sqlite3.connect(path)
    try:
      self.assertEqual(c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0], '40')
      self.assertNotIn('source', [r[1] for r in c.execute('PRAGMA table_info(messages)')])
      self.assertEqual(c.execute("SELECT COUNT(*) FROM conversations WHERE kind='agent_guest'").fetchone()[0], 0)
      self.assertEqual(c.execute('PRAGMA integrity_check').fetchone()[0], 'ok')
      self.assertEqual(c.execute('PRAGMA foreign_key_check').fetchall(), [])
    finally:
      c.close()
    for _ in range(2):
      db = Database(path)
      try:
        self.assertEqual(db._version(), 75)
        self.assertEqual(db.all('PRAGMA foreign_key_check'), [])
        self.assertEqual(db.one("SELECT count(*) FROM messages WHERE source!='human'")[0], 0)
        self.assertEqual(tuple(db.one('SELECT enabled,ceiling,token_hash FROM guest_tokens WHERE principal_id=?',
                                      (self.g.pid,))), (0, 'read_only', None))
      finally:
        db.close()
    as_v47(path)
    self.assertEqual(load_script('downgrade_v47').main([str(path), '--yes']), 0)
    self.assertEqual(load_script('downgrade_v46').main([str(path), '--yes']), 0)
    self.assertEqual(load_script('downgrade_v45').main(
      [str(path), '--export', str(path.with_suffix('.repeat-v45.json')), '--yes']), 0)
    self.assertEqual(load_script('downgrade_v44').main(
      [str(path), '--export', str(path.with_suffix('.repeat-v44.json')), '--yes']), 0)
    self.assertEqual(load_script('downgrade_v43').main(
      [str(path), '--export', str(path.with_suffix('.repeat-v43.json')), '--yes']), 0)
    self.assertEqual(load_script('downgrade_v42').main(
      [str(path), '--export', str(path.with_suffix('.repeat-v42.json')), '--yes']), 0)
    self.assertEqual(script.main([str(path), '--export', str(path.with_suffix('.second.json')), '--yes']), 0)
    self.assertEqual(backup.row_counts(path), counts40)

  def test_guest_turns_tri_state_capability_and_offline_presence(self):
    for raw in (None, {}, {'guest_turns': None}, {'guest_turns': 0}, {'guest_turns': 1}, {'guest_turns': 'false'}):
      self.assertNotIn('guest_turns', clean_capabilities(raw))
    self.assertIs(clean_capabilities({'guest_turns': True})['guest_turns'], True)
    self.assertIs(clean_capabilities({'guest_turns': False})['guest_turns'], False)

    agent = self.agent(self.o, f'tristate{self.serial}', checkin=False)
    self.checkin(agent, capabilities={'images': True, 'files': True, 'guest_turns': False})
    view = self.app.presence_view(agent.pid)
    self.assertTrue(view['online'])
    self.assertIs(view['capabilities']['guest_turns'], False)
    self.assertTrue(view['capabilities']['images'])

    # Toggling guest_turns while online emits a presence event.
    cursor = self.app.events.latest_id()
    self.checkin(agent, capabilities={'images': True, 'files': True, 'guest_turns': True})
    events = [e for e in self.app.events.since(cursor) if e['type'] == 'presence' and e['payload'].get('id') == agent.pid]
    self.assertTrue(any(e['payload'].get('changed') for e in events), events)

    # Re-set to False and expire check-in TTL -> guest_turns persists offline while online-only caps clear.
    self.checkin(agent, capabilities={'images': True, 'files': True, 'guest_turns': False})
    self.clock.advance(self.app.offline_after_sec() + 5)
    off_false = self.app.presence_view(agent.pid)
    self.assertFalse(off_false['online'])
    self.assertIs(off_false['capabilities']['guest_turns'], False)
    self.assertFalse(off_false['capabilities']['images'])
    self.assertFalse(off_false['capabilities']['files'])

    # Explicit True also persists offline.
    self.checkin(agent, capabilities={'images': True, 'files': True, 'guest_turns': True})
    self.clock.advance(self.app.offline_after_sec() + 5)
    off_true = self.app.presence_view(agent.pid)
    self.assertFalse(off_true['online'])
    self.assertIs(off_true['capabilities']['guest_turns'], True)

    # Omitted guest_turns stays omitted online and offline.
    self.checkin(agent, capabilities={'images': True, 'files': True})
    self.assertNotIn('guest_turns', self.app.presence_view(agent.pid)['capabilities'])
    self.clock.advance(self.app.offline_after_sec() + 5)
    self.assertNotIn('guest_turns', self.app.presence_view(agent.pid)['capabilities'])

  def test_guest_delivery_skip_legacy_compatibility_privacy_and_fallback_prevention(self):
    tag = str(self.serial)
    nonrun = self.agent(self.o, f'nonrun{tag}', modes=('queue',), checkin=False)
    self.checkin(nonrun, modes=('queue',), capabilities={'images': False, 'files': False, 'guest_turns': False})
    runnable = self.agent(self.o, f'runnable{tag}', modes=('queue', 'jump'), checkin=False)
    self.checkin(runnable, modes=('queue', 'jump'), capabilities={'images': True, 'files': True, 'guest_turns': True})
    legacy = self.agent(self.o, f'legacy{tag}', modes=('queue',), checkin=False)
    self.checkin(legacy, modes=('queue',), capabilities={'images': True, 'files': True})

    proj = self.api(self.o, 'POST', 'projects', {
      'name': f'SkipProj{tag}',
      'pm_principal_id': nonrun.pid,
      'member_ids': [nonrun.pid, runnable.pid, legacy.pid],
    })['project']
    task = self.api(self.o, 'POST', f"projects/{proj['id']}/tasks", {
      'title': f'SkipTask{tag}',
      'leader_principal_id': nonrun.pid,
      'assignee_ids': [nonrun.pid, runnable.pid, legacy.pid],
    })['task']
    pcid, tcid = proj['conversation_id'], task['conversation_id']
    self.api(self.o, 'PATCH', self.admin, {'project_ids': [self.proj['id'], proj['id']], 'can_message_agents': True})
    self.activate(write=True)

    def deliveries(mid):
      return self.app.db.all('SELECT * FROM message_deliveries WHERE message_id=? ORDER BY id', (mid,))

    def msg_row(mid):
      return self.app.db.one('SELECT state, delivered_at FROM messages WHERE id=?', (mid,))

    # 1. No-mention guest sends in project & task where PM/leader has guest_turns=False:
    # message saves as 'delivered' for humans with 0 deliveries and NO fallback to bystanders.
    for conv_id in (pcid, tcid):
      msg = self.api(self.g, 'POST', f'conversations/{conv_id}/messages', {'body': 'hello world'})['message']
      row = msg_row(msg['id'])
      self.assertEqual(row['state'], 'delivered')
      self.assertIsNotNone(row['delivered_at'])
      self.assertEqual(deliveries(msg['id']), [])
      owner_view = self.api(self.o, 'GET', f'conversations/{conv_id}/messages')['messages']
      guest_view = self.api(self.g, 'GET', f'conversations/{conv_id}/messages')['messages']
      self.assertTrue(any(m['id'] == msg['id'] and m['state'] == 'delivered' for m in owner_view))
      self.assertTrue(any(m['id'] == msg['id'] for m in guest_view))
      for peer in (nonrun, runnable, legacy):
        self.assertIsNone(self.claim(peer)['message'])

    # 2. Explicit @nonrun via Web UI, REST API, MCP send_message, and reply_to nonrun's message.
    nonrun_msg = self.api(nonrun, 'POST', f'conversations/{pcid}/messages', {'body': 'Anchor note from nonrun'})['message']
    for sent in (
      self.api(self.g, 'POST', f'conversations/{pcid}/messages', {'body': f'@{nonrun.handle} web ping'})['message'],
      self.api(self.b, 'POST', f'conversations/{pcid}/messages', {'body': f'@{nonrun.handle} rest ping'})['message'],
      self.tool('send_message', conversation_id=pcid, body=f'@{nonrun.handle} mcp ping')['message'],
      self.api(self.g, 'POST', f"messages/{nonrun_msg['id']}/reply", {'body': 'plain reply to nonrun'})['message'],
    ):
      row = msg_row(sent['id'])
      self.assertEqual(row['state'], 'delivered')
      self.assertIsNotNone(row['delivered_at'])
      self.assertEqual(deliveries(sent['id']), [])
      self.assertIsNone(self.claim(nonrun)['message'])

    # 3. Group comment thread anchored on nonrun's message & explicit @nonrun reply in thread.
    st, c1 = self.g.call('POST', f"/api/v1/messages/{nonrun_msg['id']}/comments", {
      'quote_text': 'Anchor note', 'body': 'Question in thread',
    })
    self.assertEqual(st, 200, c1)
    self.assertEqual(msg_row(c1['message']['id'])['state'], 'delivered')
    self.assertEqual(deliveries(c1['message']['id']), [])
    tid = c1['thread']['id']
    st, c2 = self.g.call('POST', f'/api/v1/comments/{tid}/messages', {'body': f'@{nonrun.handle} follow-up'})
    self.assertEqual(st, 200, c2)
    self.assertEqual(msg_row(c2['message']['id'])['state'], 'delivered')
    self.assertEqual(deliveries(c2['message']['id']), [])
    self.assertIsNone(self.claim(nonrun)['message'])

    # 4. Mixed @runnable @nonrun with attachment + mode='jump': filters BEFORE attachment/mode checks.
    st, up1 = self.g.call('POST', f'/api/v1/attachments?conversation_id={pcid}', b'guest file note',
                           {'X-Filename': 'note.txt', 'Content-Type': 'text/plain'})
    self.assertEqual(st, 200, up1)
    aid1 = up1['attachment']['id']
    mixed = self.api(self.g, 'POST', f'conversations/{pcid}/messages', {
      'body': f'@{runnable.handle} @{nonrun.handle} jump with file',
      'attachment_ids': [aid1],
      'mode': 'jump',
    })['message']
    self.assertEqual(msg_row(mixed['id'])['state'], 'waiting')
    self.assertEqual([(d['recipient_id'], d['mode']) for d in deliveries(mixed['id'])], [(runnable.pid, 'jump')])
    c_run = self.claim(runnable)
    self.assertEqual(c_run['message']['id'], mixed['id'])
    self.api(runnable, 'POST', f"deliveries/{c_run['lease_id']}/delivered", {})

    # 5. Guest attachment mentioning ONLY @nonrun succeeds & binds attachment without 422.
    st, up2 = self.g.call('POST', f'/api/v1/attachments?conversation_id={pcid}', b'only nonrun',
                           {'X-Filename': 'solo.txt', 'Content-Type': 'text/plain'})
    self.assertEqual(st, 200, up2)
    aid2 = up2['attachment']['id']
    solo_att = self.api(self.g, 'POST', f'conversations/{pcid}/messages', {
      'body': f'@{nonrun.handle} attached file',
      'attachment_ids': [aid2],
    })['message']
    self.assertEqual(msg_row(solo_att['id'])['state'], 'delivered')
    self.assertEqual(deliveries(solo_att['id']), [])
    self.assertEqual([a['id'] for a in solo_att['attachments']], [aid2])

    # 6. Offline nonrun seat still skips guest deliveries and avoids queuing doomed work.
    self.clock.advance(self.app.offline_after_sec() + 5)
    self.assertFalse(self.app.presence_view(nonrun.pid)['online'])
    self.assertIs(self.app.presence_view(nonrun.pid)['capabilities']['guest_turns'], False)
    off_msg = self.api(self.g, 'POST', f'conversations/{pcid}/messages', {'body': f'@{nonrun.handle} offline ping'})['message']
    self.assertEqual(msg_row(off_msg['id'])['state'], 'delivered')
    self.assertEqual(deliveries(off_msg['id']), [])

    # 7. Legacy omitted guest_turns creates a delivery; pre-existing delivery is NOT stranded by claim()
    # even if legacy subsequently advertises guest_turns=False.
    self.checkin(nonrun, modes=('queue',), capabilities={'images': False, 'files': False, 'guest_turns': False})
    self.checkin(runnable, modes=('queue', 'jump'), capabilities={'images': True, 'files': True, 'guest_turns': True})
    self.checkin(legacy, modes=('queue',), capabilities={'images': True, 'files': True})
    leg_msg = self.api(self.g, 'POST', f'conversations/{pcid}/messages', {'body': f'@{legacy.handle} legacy check'})['message']
    self.assertEqual(msg_row(leg_msg['id'])['state'], 'waiting')
    self.assertEqual([d['recipient_id'] for d in deliveries(leg_msg['id'])], [legacy.pid])
    self.checkin(legacy, modes=('queue',), capabilities={'images': False, 'files': False, 'guest_turns': False})
    c_leg = self.claim(legacy)
    self.assertIsNotNone(c_leg['message'])
    self.assertEqual(c_leg['message']['id'], leg_msg['id'])
    self.api(legacy, 'POST', f"deliveries/{c_leg['lease_id']}/delivered", {})

    # 8. Owner and Agent sends to nonrun remain completely unaffected.
    owner_msg = self.api(self.o, 'POST', f'conversations/{pcid}/messages', {'body': f'@{nonrun.handle} owner ping'})['message']
    self.assertEqual([d['recipient_id'] for d in deliveries(owner_msg['id'])], [nonrun.pid])
    peer_msg = self.api(runnable, 'POST', f'conversations/{pcid}/messages', {'body': f'@{nonrun.handle} peer ping'})['message']
    self.assertEqual([d['recipient_id'] for d in deliveries(peer_msg['id'])], [nonrun.pid])

    # 9. Guest snapshots and MCP endpoints never leak presence capabilities or guest_turns.
    leaked_payloads = [
      self.api(self.g, 'GET', 'board'),
      self.api(self.g, 'GET', 'conversations'),
      self.api(self.b, 'GET', 'conversations'),
      self.api(self.b, 'GET', f'conversations/{pcid}'),
      self.tool('list_conversations'),
      self.tool('read_conversation', conversation_id=pcid),
    ]
    for payload in leaked_payloads:
      dumped = json.dumps(payload)
      self.assertNotIn('"capabilities"', dumped)
      self.assertNotIn('guest_turns', dumped)
