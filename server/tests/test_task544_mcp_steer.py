"""Task #544. Exercise steering through the agent and Guest JSON-RPC endpoints."""
from pathlib import Path
import sys
import threading
import unittest
from unittest import mock

TESTS = Path(__file__).resolve().parent
sys.path[:0] = [str(TESTS.parent), str(TESTS)]
from test_server import Client, PASSWORD, ServerCase  # noqa: E402


class McpSteerTests(ServerCase):
  seq = 0

  def setUp(self):
    type(self).seq += 1
    self.own = self.owner()
    self.sen = self.agent(self.own, f'lead{self.seq}')
    self.bot = self.agent(self.own, f'worker{self.seq}')
    self.api(self.own, 'POST', 'senate/senators', {'principal_id': self.sen.pid})

  def rpc(self, method, actor=None, **params):
    status, data = (actor or self.sen).call('POST', '/mcp', {
      'jsonrpc': '2.0', 'id': 71, 'method': method, 'params': params})
    self.assertEqual(status, 200, data)
    self.assertEqual(data['id'], 71)
    return data

  def call(self, actor=None, error=None, **args):
    name = 'reply_message' if 'message_id' in args else 'send_message'
    data = self.rpc('tools/call', actor, name=name, arguments={'body': 'Please read this next', **args})
    if error == -32602:
      self.assertEqual(data['error']['code'], error, data)
      return
    result = data['result']
    self.assertEqual(result['isError'], error is not None, result)
    value = result['structuredContent']
    if error:
      self.assertEqual((value['status'], value['error']), error)
    return value

  def group(self, task=False):
    ids = [self.sen.pid, self.bot.pid]
    project = self.api(self.own, 'POST', 'projects', {'name': f'Example {self.seq}', 'member_ids': ids})['project']
    if task:
      return self.api(self.own, 'POST', f"projects/{project['id']}/tasks",
                      {'title': 'Task', 'assignee_ids': ids})['task']['conversation_id']
    return project['conversation_id']

  def active(self, capable=True):
    self.checkin(self.bot, modes=['queue', 'jump'], capabilities={'steer': capable},
                 status={'busy': True, 'activity': {'state': 'busy', 'turn_started_at': self.clock()}})
    self.api(self.own, 'POST', 'messages', {'to': self.bot.pid, 'body': 'Initial work'})
    item = self.api(self.bot, 'POST', 'deliveries/claim?wait=0&limit=10&coalesce_conv=1')['items'][0]
    self.api(self.bot, 'POST', f"deliveries/{item['lease_id']}/delivered")

  def signal(self):
    return self.api(self.bot, 'GET', 'me')['steer_control']['request']

  def rows(self):
    return self.app.db.all('SELECT * FROM agent_steer WHERE principal_id=? ORDER BY id', (self.bot.pid,))

  def interrupt(self, **args):
    self.active()
    waiter = threading.Event()
    with self.app._control_lock:
      self.app._control_waiters[self.bot.pid] = waiter
    try:
      result = self.call(mode='steer', client_msg_id='priority', **args)
      self.assertTrue(waiter.is_set())
    finally:
      with self.app._control_lock:
        self.app._control_waiters.pop(self.bot.pid, None)
    self.assertFalse(result['duplicate'])
    msg = result['message']
    row, = self.rows()
    self.assertEqual((row['message_id'], row['sender_id'], row['priority'], row['sender_tier'], row['status']),
                     (msg['id'], self.sen.pid, 2, 'senator', 'queued'))
    self.assertEqual(result['steer'], {
      'request_id': row['request_id'], 'target_id': self.bot.pid, 'target_handle': self.bot.handle,
      'priority': 2, 'sender_tier': 'senator', 'status': 'queued', 'supports_steer': True})
    self.assertTrue(msg['steer_interrupted'])
    # Only a real connector acknowledgement moves the pending request to interrupting.
    self.assertEqual(self.signal()['request_id'], row['request_id'])
    self.api(self.bot, 'POST', 'me/steer/ack', {'request_id': row['request_id'], 'status': 'interrupting'})
    self.assertEqual(self.rows()[0]['status'], 'interrupting')
    with mock.patch.object(self.app, '_notify_control_waiters') as notify:
      again = self.call(mode='steer', client_msg_id='priority', **args)
      self.assertTrue(again['duplicate'])
      self.assertEqual(again['steer'], {**result['steer'], 'status': 'interrupting'})
      notify.assert_not_called()
    return msg

  def test_initialize_catalog_and_guest_tools(self):
    self.assertEqual(self.rpc('initialize')['result']['serverInfo']['version'], '1.2.12')
    tools = {t['name']: t for t in self.rpc('tools/list')['result']['tools']}
    for name in ('send_message', 'reply_message'):
      schema = tools[name]['inputSchema']
      self.assertEqual(schema['properties']['mode']['enum'], ['queue', 'jump', 'steer'])
      self.assertNotIn('steer_target', schema['required'])
      types = schema['properties']['steer_target']['oneOf']
      self.assertEqual([t['type'] for t in types], ['string', 'integer'])
      self.assertEqual(types[1]['minimum'], 1)
      self.assertIn('safe boundary', tools[name]['description'])
    cid = self.group()
    project = self.app.db.one('SELECT project_id FROM conversations WHERE id=?', (cid,))[0]
    code = self.api(self.own, 'POST', 'admin/guests/invites', {'label': 'Visitor', 'project_ids': [project]})['code']
    guest = Client(self.base)
    self.api(guest, 'POST', 'auth/guest/signup', {'code': code, 'username': 'visitor544', 'password': PASSWORD})
    client = Client(self.base, origin=None)
    client.token = self.api(guest, 'PATCH', 'me/guest-token', {'enabled': True})['token']
    guest_tools = {t['name']: t['inputSchema']['properties'] for t in self.rpc('tools/list', client)['result']['tools']}
    self.assertNotIn('reply_message', guest_tools)
    self.assertTrue({'mode', 'steer_target'}.isdisjoint(guest_tools['send_message']))
    for route in ({'conversation_id': cid}, {'message_id': 1}):
      self.call(client, mode='steer', steer_target=self.bot.pid, error=-32602, **route)
    self.call(mode='steer', conversation_id=cid, steer_target='@visitor544', error=(404, 'no_principal'))

  def test_dm_join_cap_and_owner_priority(self):
    msg = self.interrupt(to=self.bot.handle)
    for i in range(9):
      follow = self.call(message_id=msg['id'], mode='steer', body=f'Follow-up {i}')
      self.assertEqual(follow['steer'], {
        'request_id': None, 'target_id': self.bot.pid, 'target_handle': self.bot.handle,
        'sender_tier': 'senator', 'priority': 2, 'status': 'joined', 'supports_steer': True})
    self.call(mode='steer', to=self.bot.handle, error=(409, 'steer_already_open'))
    own = self.api(self.own, 'POST', f'admin/principals/{self.bot.pid}/steer', {'body': 'Owner update'})
    self.assertEqual([r['priority'] for r in self.rows()], [2, 3])
    self.assertEqual(self.signal()['request_id'], own['steer']['request_id'])

  def test_project_send_handle_overrides_mentions(self):
    msg = self.interrupt(conversation_id=self.group(), steer_target='@' + self.bot.handle.upper(),
                         body=f'For @{self.sen.handle} and others')
    self.assertEqual([d['recipient_id'] for d in msg['deliveries']], [self.bot.pid])

  def test_task_reply_id_overrides_author(self):
    cid = self.group(task=True)
    mid = self.api(self.own, 'POST', 'messages', {'conversation_id': cid, 'body': 'Question'})['message']['id']
    msg = self.interrupt(message_id=mid, steer_target=self.bot.pid)
    self.assertEqual(msg['reply_to']['id'], mid)
    self.assertEqual([d['recipient_id'] for d in msg['deliveries']], [self.bot.pid])

  def test_fallback_reports_online_capability_separately_from_activity(self):
    self.api(self.own, 'POST', 'senate/consuls', {'principal_id': self.sen.pid})
    offline = self.agent(self.own, 'off544', checkin=False)
    idle = self.agent(self.own, 'idle544')
    self.checkin(idle, capabilities={'steer': True}, status={'busy': False})
    self.active(capable=False)
    for peer, capable in ((self.bot, False), (offline, False), (idle, True)):
      with self.subTest(peer=peer.handle):
        res = self.call(mode='steer', to=peer.handle, steer_target=peer.pid)
        steer = res['steer']
        self.assertEqual((steer['status'], steer['supports_steer'], steer['priority'], steer['sender_tier']),
                         ('fallback_queued', capable, 2, 'senator'))
        self.assertTrue(steer['request_id'])
        follow = self.call(mode='steer', conversation_id=res['message']['conversation_id'], steer_target=peer.handle)
        # Only the busy peer has claimed with coalescing, independent of stop support.
        status = 'joined' if peer is self.bot else 'fallback_queued'
        self.assertEqual((follow['steer']['status'], follow['steer']['request_id']), (status, None))
    self.assertIsNone(self.signal())

  def test_ordinary_agent_denied_before_lookups_and_after_role_change(self):
    for route in ({'to': 'unknown'}, {'conversation_id': 987654}, {'message_id': 987654}):
      for selector in ({}, {'steer_target': True}, {'steer_target': 'unknown'}, {'steer_target': self.bot.pid}):
        self.call(self.bot, error=(403, 'steer_forbidden'), mode='steer', **route, **selector)
    dispatch = self.app._mcp_call_tool

    def demote(principal, name, args):
      with self.app.db.tx() as c:
        c.execute('UPDATE principals SET role=NULL WHERE id=?', (principal['id'],))
      return dispatch(principal, name, args)

    with mock.patch.object(self.app, '_mcp_call_tool', demote):
      self.call(mode='steer', to=self.bot.handle, steer_target='unknown', error=(403, 'steer_forbidden'))
    self.assertEqual(self.rows(), [])

  def test_pending_owner_request_cannot_be_displaced(self):
    self.active()
    own = self.api(self.own, 'POST', f'admin/principals/{self.bot.pid}/steer', {'body': 'Owner first'})
    result = self.call(mode='steer', to=self.bot.handle)
    self.assertEqual((result['steer']['status'], result['steer']['supports_steer']), ('fallback_queued', True))
    self.assertEqual(self.signal()['request_id'], own['steer']['request_id'])

  def test_invalid_selectors_and_implicit_group_never_write(self):
    cid = self.group()
    msg = self.api(self.own, 'POST', 'messages', {'conversation_id': cid, 'body': 'Question'})['message']
    outsider = self.agent(self.own, 'outsider544')
    revoked = self.agent(self.own, 'revoked544')
    self.app.revoke(revoked.pid)
    self.call(mode='steer', to=self.bot.handle, conversation_id=cid, steer_target=self.bot.pid, error=-32602)
    for route in ({'conversation_id': cid}, {'message_id': msg['id']}):
      self.call(**route, mode='steer', body='@' + self.bot.handle, error=(422, 'steer_target_required'))
      for invalid in (None, False, True, 0, -1, 1.0, 2**63, [], {}, '', '  ', '@', '@@x', 'a b', 'a@b', 'a' * 33):
        self.call(**route, mode='steer', steer_target=invalid, error=-32602)
      for delivery in ({}, {'mode': 'queue'}, {'mode': 'jump'}):
        self.call(**route, **delivery, steer_target=self.bot.pid, error=-32602)
      for value, err in (
          (self.sen.pid, (422, 'self_steer')), ('owner', (404, 'no_principal')),
          (outsider.handle, (422, 'target_not_member')), (revoked.pid, (409, 'recipient_not_admitted')),
          (revoked.handle, (409, 'recipient_not_admitted')), ('missing', (404, 'no_principal'))):
        self.call(**route, mode='steer', steer_target=value, error=err)
    self.assertFalse(self.app.db.one('SELECT 1 FROM messages WHERE sender_id=?', (self.sen.pid,)))
    self.assertFalse(self.rows())

  def test_dm_peer_mismatch_sentinel_and_implicit_self_rejected(self):
    peer = self.agent(self.own, 'other544')
    msg = self.call(to=self.bot.handle)['message']
    for route in ({'to': self.bot.handle}, {'conversation_id': msg['conversation_id']}, {'message_id': msg['id']}):
      self.call(**route, mode='steer', steer_target=peer.pid, error=(422, 'steer_target_mismatch'))
      self.call(**route, mode='steer', steer_target=self.sen.handle, error=(422, 'self_steer'))
    self.call(to=self.sen.handle, mode='steer', error=(422, 'self_steer'))
    self.call(to='owner', mode='steer', error=(404, 'no_principal'))
    self.call(message_id=msg['id'], mode='steer', body='NO_REPLY', error=(422, 'no_reply_sentinel_rejected'))
    self.app.revoke(peer.pid)
    self.call(to=peer.handle, mode='steer', error=(409, 'recipient_not_admitted'))
    self.assertFalse(self.rows())

  def test_replay_cannot_change_the_target_or_upgrade_a_queue(self):
    second = self.agent(self.own, 'second544')
    ids = [self.sen.pid, self.bot.pid, second.pid]
    cid = self.api(self.own, 'POST', 'projects', {'name': 'Retry', 'member_ids': ids})['project']['conversation_id']
    self.call(conversation_id=cid, client_msg_id='plain')
    self.call(conversation_id=cid, client_msg_id='plain', mode='steer', steer_target=self.bot.pid,
              error=(409, 'client_msg_id_conflict'))
    args = {'conversation_id': cid, 'mode': 'steer', 'client_msg_id': 'steer'}
    first = self.call(**args, steer_target=self.bot.pid)
    self.call(**args, steer_target=second.pid, error=(409, 'client_msg_id_conflict'))
    self.assertEqual(first['steer'], self.call(**args, steer_target=self.bot.handle)['steer'])
    self.assertEqual(len(self.rows()), 1)

  def test_matching_dm_handle_and_existing_rate_limit(self):
    dm = self.call(to=self.bot.handle)['message']
    result = self.call(message_id=dm['id'], mode='steer', steer_target=' @' + self.bot.handle + ' ')
    self.assertEqual(result['steer']['target_id'], self.bot.pid)
    with mock.patch.object(self.settings, 'agent_rate_per_hour', 2):
      self.call(mode='steer', to=self.bot.handle, error=(429, 'agent_rate_limited'))

  def test_jump_and_queue_leave_active_turn_alone(self):
    self.active()
    with mock.patch.object(self.app, '_notify_control_waiters') as notify:
      queued = self.call(to=self.bot.handle)
      jump = self.call(mode='jump', message_id=queued['message']['id'])
      notify.assert_not_called()
    for result in (queued, jump):
      self.assertEqual(set(result), {'message', 'duplicate'})
    self.assertFalse(self.rows())
    self.assertIsNone(self.signal())
    self.assertEqual(self.claim(self.bot)['message']['id'], jump['message']['id'])


if __name__ == '__main__':
  unittest.main()
