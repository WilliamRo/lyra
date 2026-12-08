"""HTTP and persistence coverage for agent silent acknowledgements."""

from unittest.mock import patch

from test_server import Client, PASSWORD, ServerCase


SENTINELS = ('NO_REPLY', '<no-reply>', 'no-reply', ' \t<No-RePlY>\n', '\n No_RePlY ', ' NO-RePlY\t')
SILENT_ACK = {
  'message': None, 'duplicate': False, 'suppressed': True, 'silent_ack': True,
  'reason': 'no_reply_sentinel', 'to_owner': True,
}


class SilentSentinelTests(ServerCase):
  def message_counts(self):
    return (
      self.app.db.one('SELECT COUNT(*) FROM messages')[0],
      self.app.db.one('SELECT COUNT(*) FROM message_deliveries')[0],
    )

  def progress(self, agent, mid):
    self.api(agent, 'PUT', f'messages/{mid}/progress', {
      'phase': 'working', 'summary': 'Working on the request.',
      'owner_progress': {'summary': 'Private work in progress.'},
    })

  def group(self, owner, *agents):
    pids = [a.pid for a in agents]
    project = self.api(owner, 'POST', 'projects', {
      'name': f'Silent ack project for {agents[0].handle}', 'member_ids': pids,
    })['project']
    task = self.api(owner, 'POST', f"projects/{project['id']}/tasks", {
      'title': 'Silent ack task', 'assignee_ids': pids,
    })['task']
    return project, task

  def assert_ack(self, agent, path, body):
    counts = self.message_counts()
    with patch.object(self.app, 'delivery_cv_notify', wraps=self.app.delivery_cv_notify) as wake:
      self.assertEqual(self.api(agent, 'POST', path, body), SILENT_ACK)
      wake.assert_not_called()
    self.assertEqual(self.message_counts(), counts)

  def test_dm_aliases_close_progress_and_add_one_reaction_without_a_delivery(self):
    owner = self.owner()
    alice = self.agent(owner, 'silent-alice')
    bob = self.agent(owner, 'silent-bob')
    orig = self.api(bob, 'POST', 'messages', {'to': alice.pid, 'body': 'Background update'})['message']
    mid = orig['id']
    delivery = self.claim(alice)
    self.assertEqual(delivery['message']['id'], mid)
    self.api(alice, 'POST', f"deliveries/{delivery['lease_id']}/delivered")
    self.progress(alice, mid)
    since = self.app.events.latest_id()

    for sentinel in SENTINELS:
      with self.subTest(sentinel=sentinel), patch.object(self.app.events, 'notify', wraps=self.app.events.notify) as notify:
        self.assert_ack(alice, f'messages/{mid}/reply', {'body': sentinel, 'client_msg_id': 'silent-ack'})
        notify.assert_called_once()
    self.assertIsNone(self.claim(bob).get('message'))
    self.assertEqual(self.app.db.one('SELECT phase FROM message_progress WHERE message_id=?', (mid,))[0], 'done')
    work = self.app.db.one('SELECT owner_progress_message_id FROM owner_work_detail WHERE principal_id=?', (alice.pid,))
    self.assertIsNone(work[0])
    events = self.app.events.since(since)
    self.assertEqual([e['type'] for e in events], ['reaction', 'message_progress'])
    self.assertEqual(events[0]['payload']['message_id'], mid)
    self.assertEqual(events[1]['payload']['phase'], 'done')
    stored = self.app.db.all('SELECT reactor_id, emoji FROM reactions WHERE message_id=?', (mid,))
    self.assertEqual([tuple(r) for r in stored], [(alice.pid, '👍')])

    self.assert_ack(bob, f'messages/{mid}/reply', {'body': 'NO_REPLY'})
    self.assertEqual(self.app.events.since(events[-1]['id']), [])

  def test_group_and_comment_replies_close_only_the_senders_progress_in_that_thread(self):
    owner = self.owner()
    agent = self.agent(owner, 'silent-worker')
    peer = self.agent(owner, 'silent-peer')
    project, task = self.group(owner, agent, peer)
    mentions = f'@{agent.handle} @{peer.handle}'
    for group in (project, task):
      with self.subTest(conversation=group['conversation_id']):
        path = f"conversations/{group['conversation_id']}/messages"
        orig = self.api(owner, 'POST', path, {'body': f'{mentions} Main request'})['message']
        mid = orig['id']
        comment = self.api(owner, 'POST', f'messages/{mid}/comments', {
          'quote_text': 'Main request', 'body': f'{mentions} Thread request',
        })
        cmid = comment['message']['id']
        tid = comment['thread']['id']
        for actor in (agent, peer):
          for target in (mid, cmid):
            self.progress(actor, target)

        def phases():
          rows = self.app.db.all(
            'SELECT message_id, recipient_id, phase FROM delivery_progress WHERE message_id IN (?, ?)',
            (mid, cmid),
          )
          return {(r['message_id'], r['recipient_id']): r['phase'] for r in rows}

        since = self.app.events.latest_id()
        self.assert_ack(agent, f'comments/{tid}/messages', {'body': '<no-reply>', 'reply_to_id': cmid})
        self.assert_ack(agent, f'messages/{cmid}/reply', {'body': 'no-reply'})
        self.assertEqual(phases(), {
          (mid, agent.pid): 'working', (mid, peer.pid): 'working',
          (cmid, agent.pid): 'done', (cmid, peer.pid): 'working',
        })
        events = self.app.events.since(since)
        self.assertEqual([e['type'] for e in events], ['reaction', 'message_progress'])
        self.assertEqual(events[1]['payload']['comment_thread_id'], tid)
        self.assertEqual(events[1]['payload']['parent_message_id'], mid)
        self.assert_ack(agent, f'messages/{mid}/reply', {'body': 'NO_REPLY'})
        self.assertEqual(phases()[(mid, agent.pid)], 'done')
        self.assertEqual(phases()[(mid, peer.pid)], 'working')

  def test_proactive_standalone_sends_are_rejected_after_authorization(self):
    owner = self.owner()
    alice = self.agent(owner, 'silent-send')
    bob = self.agent(owner, 'silent-target')
    _, task = self.group(owner, alice, bob)
    dm = self.api(alice, 'POST', 'messages', {'to': bob.pid, 'body': 'First update'})['message']
    group_path = f"conversations/{task['conversation_id']}/messages"
    paths = (
      ('messages', {'to': bob.pid}),
      (f"conversations/{dm['conversation_id']}/messages", {}),
      (group_path, {}),
    )
    counts = self.message_counts()
    since = self.app.events.latest_id()
    with patch.object(self.app, 'delivery_cv_notify', wraps=self.app.delivery_cv_notify) as wake:
      for path, target in paths:
        for sentinel in SENTINELS:
          with self.subTest(path=path, sentinel=sentinel):
            error = self.api(alice, 'POST', path, {'body': sentinel, **target}, expected=422)
            self.assertEqual(error['error'], 'no_reply_sentinel_rejected')
      stranger = self.agent(owner, 'silent-stranger')
      self.api(stranger, 'POST', f"messages/{dm['id']}/reply", {'body': 'NO_REPLY'}, expected=403)
      self.api(stranger, 'POST', group_path, {'body': 'NO_REPLY'}, expected=403)
      wake.assert_not_called()
    self.assertEqual(self.message_counts(), counts)
    self.assertFalse(any(e['type'] in ('message', 'reaction', 'comment') for e in self.app.events.since(since)))

  def test_prose_attachments_and_human_senders_are_unchanged(self):
    owner = self.owner()
    agent = self.agent(owner, 'silent-controls')
    _, task = self.group(owner, agent)
    owner_msg = self.api(owner, 'POST', 'messages', {'to': agent.pid, 'body': 'NO_REPLY'})['message']
    self.assertEqual(owner_msg['body'], 'NO_REPLY')
    reply_path = f"messages/{owner_msg['id']}/reply"
    prose = 'Confirmed NO_REPLY works.\n<no-reply>'
    self.assertEqual(self.api(agent, 'POST', reply_path, {'body': prose})['message']['body'], prose)

    for path in (reply_path, 'messages'):
      status, attachment = agent.call('POST', '/api/v1/attachments', b'\x89PNG\r\n\x1a\n' + bytes(70))
      self.assertEqual(status, 200, attachment)
      aid = attachment['attachment']['id']
      res = self.api(agent, 'POST', path, {'to': 'owner', 'body': '<no-reply>', 'attachment_ids': [aid]})
      self.assertEqual(res['message']['body'], '<no-reply>')
      self.assertEqual([a['id'] for a in res['message']['attachments']], [aid])

    invite = self.api(owner, 'POST', 'admin/guests/invites', {'label': 'Reader', 'task_ids': [task['id']]})
    guest = Client(self.base)
    self.api(guest, 'POST', 'auth/guest/signup', {
      'code': invite['code'], 'username': 'sentinel-guest', 'password': PASSWORD,
    })
    path = f"conversations/{task['conversation_id']}/messages"
    self.assertEqual(self.api(guest, 'POST', path, {'body': 'no-reply'})['message']['body'], 'no-reply')
