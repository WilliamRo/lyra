"""Task #563: Owner queue management and expiry for on-demand Remote MCP seats."""

from pathlib import Path
import sys
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_server import Client, PASSWORD, ServerCase, config


class McpQueueTests(ServerCase):
  def setUp(self):
    self.own = self.owner(remember=True)
    self.mcp = self.agent(self.own, 'remote-' + self._testMethodName.split('_')[1])
    self.pid = self.mcp.pid
    self.work = f'admin/principals/{self.pid}/work'
    self.clear = self.work + '/clear-pending'
    self.activity = self.clock() - 60
    with self.app.db.tx() as c:
      c.execute("UPDATE presence SET connector='mcp', online=0, last_activity_at=? WHERE principal_id=?",
                (self.activity, self.pid))

  def direct(self, body='Check this item'):
    return self.api(self.own, 'POST', 'messages', dict(to=self.pid, body=body))['message']['id']

  def group(self, peer):
    project = self.api(self.own, 'POST', 'projects', dict(name=f'Queue {self.pid}', member_ids=[self.pid, peer.pid]))['project']
    return self.api(self.own, 'POST', f"conversations/{project['conversation_id']}/messages",
                    dict(body=f'@{self.mcp.handle} @{peer.handle} review'))['message']['id']

  def row(self, mid, pid=None):
    if pid is None:
      return self.app.db.one('SELECT * FROM messages WHERE id=?', (mid,))
    return self.app.db.one('SELECT * FROM message_deliveries WHERE message_id=? AND recipient_id=?', (mid, pid))

  def assert_settled(self, row, reason, at):
    self.assertEqual((row['state'], row['state_reason'], row['delivered_at']), ('delivered', reason, at))
    self.assertIsNone(row['failed_at'])
    self.assertIsNone(row['lease_id'])
    self.assertIsNone(row['lease_until'])

  def test_access_and_connector(self):
    regular = self.agent(self.own, 'queue-peer')
    self.api(self.own, 'POST', 'senate/consuls', dict(principal_id=regular.pid))
    project = self.api(self.own, 'POST', 'projects', dict(name='Access', member_ids=[self.pid]))['project']
    task = self.api(self.own, 'POST', f"projects/{project['id']}/tasks", dict(title='Fixture', assignee_ids=[self.pid]))['task']
    code = self.api(self.own, 'POST', 'admin/guests/invites', dict(label='Guest', task_ids=[task['id']]))['code']
    guest = Client(self.base)
    self.api(guest, 'POST', 'auth/guest/signup', dict(code=code, username='queue-guest', password=PASSWORD))
    mid = self.direct()
    for actor, status in ((Client(self.base), 401), (guest, 403), (regular, 403), (self.mcp, 403)):
      self.api(actor, 'POST', self.clear, {}, status)
    for pid in (self.app.owner_principal()['id'], 99999999):
      error = self.api(self.own, 'POST', f'admin/principals/{pid}/work/clear-pending', {}, 404)
      self.assertEqual(error['error'], 'no_principal')
    path = f'admin/principals/{regular.pid}/work'
    work = self.api(self.own, 'GET', path)
    self.assertFalse(work['capabilities']['can_clear_pending'])
    self.assertFalse(work['agent']['is_mcp'])
    self.assertEqual(work['agent']['connector'], 'echo')
    self.assertEqual(self.api(self.own, 'POST', path + '/clear-pending', {}, 409)['error'], 'not_mcp_agent')
    with self.app.db.tx() as c:
      c.execute("UPDATE presence SET connector='legatus' WHERE principal_id=?", (self.pid,))
    self.assertEqual(self.api(self.own, 'POST', self.clear, {}, 409)['error'], 'not_mcp_agent')
    self.assertEqual(self.row(mid)['state'], 'waiting')

  def test_clear_all_recipients_attempts_and_refresh(self):
    peer = self.agent(self.own, 'queue-other')
    direct = self.direct()
    group = self.group(peer)
    leases = [self.claim(self.mcp)['lease_id'] for _ in range(2)]
    other = self.claim(peer)['lease_id']
    self.clock.advance(self.settings.lease_sec + 1)
    last = self.direct('Third item')
    with self.app.db.tx() as c:
      c.execute('UPDATE messages SET delivered_at=1 WHERE id=?', (direct,))
      c.execute('UPDATE message_deliveries SET delivered_at=2 WHERE message_id=? AND recipient_id=?', (group, self.pid))
    view = self.api(self.own, 'GET', self.work + '?limit=1')
    self.assertEqual((view['waiting_total'], len(view['waiting'])), (3, 1))
    self.assertEqual(view['agent']['connector'], 'mcp')
    self.assertTrue(view['agent']['is_mcp'])
    self.assertEqual(view['agent']['last_activity_at'], self.activity)
    self.assertTrue(view['capabilities']['can_clear_pending'])
    start = self.app.events.latest_id()
    with patch.object(self.app.events, 'notify', wraps=self.app.events.notify) as notify:
      response = self.api(self.own, 'POST', self.clear, {})
      notify.assert_called_once()
    self.assertEqual(response, dict(ok=True, cleared=3, waiting_total=0))
    reason = 'owner_cleared_mcp_pending'
    self.assert_settled(self.row(direct), reason, 1)
    self.assert_settled(self.row(group, self.pid), reason, 2)
    self.assert_settled(self.row(last), reason, self.clock())
    self.assertEqual(self.row(group, peer.pid)['state'], 'waiting')
    self.assertEqual(self.row(group)['state'], 'waiting')
    for lease in leases:
      row = self.app.db.one('SELECT outcome, outcome_at FROM delivery_attempts WHERE lease_id=?', (lease,))
      self.assertEqual(tuple(row), ('delivered', self.clock()))
    self.assertIsNone(self.app.db.one('SELECT outcome FROM delivery_attempts WHERE lease_id=?', (other,))[0])
    events = self.app.events.since(start)
    self.assertEqual({e['payload']['id'] for e in events if e['type'] == 'message_state'}, {direct, group, last})
    self.assertEqual([e['payload']['id'] for e in events if e['type'] == 'agent'], [self.pid])
    end = self.app.events.latest_id()
    self.assertEqual(self.api(self.own, 'POST', self.clear, {}), dict(ok=True, cleared=0, waiting_total=0))
    self.assertEqual(self.app.events.latest_id(), end)
    self.assertEqual(self.api(self.own, 'GET', self.work)['waiting_total'], 0)
    self.assertEqual(self.board_agent(self.own, self.pid)['waiting'], 0)
    self.assertTrue(self.api(self.mcp, 'POST', f'deliveries/{leases[0]}/delivered')['idempotent'])
    self.api(peer, 'POST', f'deliveries/{other}/delivered')
    self.assertEqual(self.row(group)['state'], 'delivered')

  def test_leases_survive_clear_and_sweep_until_lapsed(self):
    peer = self.agent(self.own, 'lease-other')
    first = self.direct()
    group = self.group(peer)
    self.api(peer, 'POST', f"deliveries/{self.claim(peer)['lease_id']}/delivered")
    self.clock.advance(86401)
    leases = [self.claim(self.mcp)['lease_id'] for _ in range(2)]
    self.clock.advance(self.settings.lease_sec)
    self.app.sweep_once(maintenance=False)
    self.assertEqual(self.api(self.own, 'POST', self.clear, {})['cleared'], 0)
    work = self.api(self.own, 'GET', self.work)
    self.assertEqual({item['message_id'] for item in work['delivering']}, {first, group})
    self.assertEqual({self.row(first)['lease_id'], self.row(group, self.pid)['lease_id']}, set(leases))
    self.clock.advance(1)
    self.app.sweep_once(maintenance=False)
    for row in (self.row(first), self.row(group, self.pid)):
      self.assert_settled(row, 'mcp_stale_archived', self.clock())
    for lease in leases:
      self.assertTrue(self.api(self.mcp, 'POST', f'deliveries/{lease}/delivered')['idempotent'])
    self.assertEqual(self.row(group)['state'], 'delivered')

  def test_expiry_boundary_and_no_failure_wakeup(self):
    self.assertEqual(self.settings.mcp_waiting_ttl_sec, 86400)
    peer = self.agent(self.own, 'expiry-other')
    old = self.direct('Old')
    group = self.group(peer)
    self.api(peer, 'POST', f"deliveries/{self.claim(peer)['lease_id']}/delivered")
    self.clock.advance(86400)
    new = self.direct('Recent')
    self.app.sweep_once(maintenance=False)
    self.assertEqual(self.row(old)['state'], 'waiting')
    self.assertEqual(self.row(group, self.pid)['state'], 'waiting')
    self.clock.advance(1)
    start = self.app.events.latest_id()
    with patch.object(self.app, '_wakeup_on_message_failed', wraps=self.app._wakeup_on_message_failed) as fail:
      self.app.sweep_once(maintenance=False)
      self.assertNotIn(old, [call.args[1] for call in fail.call_args_list])
      self.assertNotIn(group, [call.args[1] for call in fail.call_args_list])
    self.assert_settled(self.row(old), 'mcp_stale_archived', self.clock())
    self.assert_settled(self.row(group, self.pid), 'mcp_stale_archived', self.clock())
    self.assertEqual(self.row(new)['state'], 'waiting')
    events = self.app.events.since(start)
    self.assertTrue({old, group} <= {e['payload']['id'] for e in events if e['type'] == 'message_state'})
    self.assertEqual(self.app.waiting_counts(self.pid)['waiting'], 1)

  def test_custom_ttl_independent_of_connector_failure_ttl(self):
    custom = config.load(env={'LYRA_MCP_WAITING_TTL_SEC': '120'})
    self.assertEqual(custom.mcp_waiting_ttl_sec, 120)
    with patch.object(self.settings, 'mcp_waiting_ttl_sec', custom.mcp_waiting_ttl_sec):
      worker = self.agent(self.own, 'ttl-other')
      mid = self.direct()
      other = self.api(self.own, 'POST', 'messages', dict(to=worker.pid, body='Legacy'))['message']['id']
      self.clock.advance(121)
      self.app.sweep_once(maintenance=False)
      self.assert_settled(self.row(mid), 'mcp_stale_archived', self.clock())
      self.assertEqual(self.row(other)['state'], 'waiting')
      self.clock.advance(self.settings.message_ttl_sec)
      self.app.sweep_once(maintenance=False)
      self.assertEqual(self.row(other)['state'], 'failed')

  def test_wakeup_expiry_respects_mcp_archive_boundary(self):
    cid = self.row(self.direct())['conversation_id']
    self.api(self.own, 'POST', self.clear, {})
    wid = self.api(self.mcp, 'POST', 'wakeups', {
      'conversation_id': cid, 'kind': 'time', 'delay_sec': 60,
    }, expected=201)['wakeup']['id']
    # A second, non-MCP reminder makes the shared expiry scan run at exactly 24h.
    peer = self.agent(self.own, 'wake-other')
    chat = self.api(self.own, 'POST', 'messages', dict(to=peer.pid, body='Reminder'))['message']
    other = self.api(peer, 'POST', 'wakeups', {
      'conversation_id': chat['conversation_id'], 'kind': 'time', 'delay_sec': 60,
    }, expected=201)['wakeup']['id']
    self.clock.advance(61)
    self.assertTrue(self.app.sweep_wakeups())
    mid = self.app.db.one('SELECT message_id FROM agent_wakeups WHERE id=?', (wid,))[0]
    self.clock.advance(86400)
    self.app.sweep_once(maintenance=False)
    self.assertEqual(self.app.db.one('SELECT state FROM agent_wakeups WHERE id=?', (other,))[0], 'failed')
    self.assertEqual(self.row(mid)['state'], 'waiting')
    self.clock.advance(1)
    self.app.sweep_once(maintenance=False)
    self.assert_settled(self.row(mid), 'mcp_stale_archived', self.clock())
    self.assertEqual(self.app.db.one('SELECT state FROM agent_wakeups WHERE id=?', (wid,))[0], 'fired')

  def test_rollback_if_event_write_fails(self):
    mid = self.direct()
    group = self.group(self.agent(self.own, 'rollback-other'))
    lease = self.claim(self.mcp)['lease_id']
    self.clock.advance(self.settings.lease_sec + 1)
    start = self.app.events.latest_id()
    append = self.app.events.append

    def fail_on_agent(c, kind, **payload):
      if kind == 'agent':
        raise RuntimeError('event write failed')
      return append(c, kind, **payload)

    with patch.object(self.app.events, 'append', side_effect=fail_on_agent), patch.object(self.app.events, 'notify') as notify:
      with self.assertRaisesRegex(RuntimeError, 'event write failed'):
        self.app.clear_mcp_pending(self.pid)
      notify.assert_not_called()
    self.assertEqual(self.app.events.latest_id(), start)
    self.assertEqual(self.row(mid)['state'], 'waiting')
    self.assertEqual(self.row(group, self.pid)['state'], 'waiting')
    self.assertIsNone(self.app.db.one('SELECT outcome FROM delivery_attempts WHERE lease_id=?', (lease,))[0])
    self.assertEqual(self.api(self.own, 'POST', self.clear, {})['cleared'], 2)

  def steer(self, **fields):
    return self.api(self.own, 'POST', f'admin/principals/{self.pid}/steer',
                    {'body': 'Read this next', **fields})['steer']

  def assert_steer(self, mid, status, reason):
    row = self.app.db.one('SELECT status, note FROM agent_steer WHERE principal_id=? AND message_id=?',
                          (self.pid, mid))
    self.assertIsNotNone(row)
    self.assertEqual(tuple(row), (status, reason))
    self.assertEqual(self.app.message_view(mid)['steer_status'], status)

  def test_steer_clear_releases_slot_for_live_interrupt(self):
    first = self.steer()
    self.assertEqual(first['status'], 'fallback_queued')
    self.assertEqual(self.api(self.own, 'POST', self.clear, {})['cleared'], 1)
    self.assert_steer(first['message_id'], 'expired', 'owner_cleared_mcp_pending')

    self.checkin(self.mcp, connector='legatus', modes=['queue', 'jump', 'steer'], capabilities={'steer': True},
                 status={'busy': True, 'activity': {'state': 'busy', 'turn_started_at': self.clock()}})
    live = self.steer()
    self.assertTrue(live['did_interrupt'])
    self.assertIsNotNone(live['request_id'])
    self.clock.advance(2)  # Let the connector's post-delivery stop hold elapse.
    signal = self.api(self.mcp, 'GET', 'me')['steer_control']['request']
    self.assertIsNotNone(signal)
    self.assertEqual(signal['request_id'], live['request_id'])

  def test_archive_group_steer_promotes_only_unread_followup(self):
    project = self.api(self.own, 'POST', 'projects', dict(name='Break-ins', member_ids=[self.pid]))['project']
    first = self.steer(conversation_id=project['conversation_id'])
    mid = first['message_id']
    self.assertEqual(self.row(mid, self.pid)['state'], 'waiting')
    self.assertEqual(first['status'], 'fallback_queued')
    self.clock.advance(86400)
    newer = self.steer()
    self.assertIsNone(newer['request_id'])
    self.clock.advance(1)
    self.app.sweep_once(maintenance=False)
    self.assert_settled(self.row(mid, self.pid), 'mcp_stale_archived', self.clock())
    self.assert_steer(mid, 'expired', 'mcp_stale_archived')
    self.assertEqual(self.row(newer['message_id'])['state'], 'waiting')
    self.assert_steer(newer['message_id'], 'fallback_queued', None)

  def test_read_applies_steer_instead_of_expiring_it(self):
    first = self.steer()
    self.api(self.mcp, 'POST', f"conversations/{first['conversation_id']}/read",
             {'last_read_message_id': first['message_id']})
    self.assert_settled(self.row(first['message_id']), 'mcp_auto_settled', self.clock())
    self.assert_steer(first['message_id'], 'applied', 'mcp_auto_settled')
    self.assertIsNotNone(self.steer()['request_id'])
