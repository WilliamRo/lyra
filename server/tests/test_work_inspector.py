"""Server tests for Task #152: Owner-only agent work & queue inspector."""

import json

from test_server import Client, PASSWORD, ServerCase


class WorkInspectorTests(ServerCase):

  def test_rbac_owner_only_and_limit_validation(self):
    owner = self.owner()
    worker = self.agent(owner, 'wi-worker')
    consul = self.agent(owner, 'wi-consul')
    self.api(owner, 'POST', 'senate/consuls', {'principal_id': consul.pid})
    project = self.api(owner, 'POST', 'projects', {'name': 'RBAC', 'member_ids': [worker.pid]})['project']
    task = self.api(owner, 'POST', f"projects/{project['id']}/tasks",
                    {'title': 'Guard', 'assignee_ids': [worker.pid]})['task']
    code = self.api(owner, 'POST', 'admin/guests/invites',
                    {'label': 'Guest', 'task_ids': [task['id']]})['code']
    guest = Client(self.base)
    self.api(guest, 'POST', 'auth/guest/signup',
             {'code': code, 'username': 'wi-guest', 'password': PASSWORD})

    path = f'admin/principals/{worker.pid}/work'
    # Unauthenticated -> 401
    anon = Client(self.base)
    self.api(anon, 'GET', path, expected=401)
    # Guest cookie -> 403
    body = self.api(guest, 'GET', path, expected=403)
    self.assertEqual(body.get('error'), 'forbidden')
    # Regular agent Bearer -> 403
    body = self.api(worker, 'GET', path, expected=403)
    self.assertEqual(body.get('error'), 'admin_only')
    # Sitting Consul agent Bearer -> 403
    body = self.api(consul, 'GET', path, expected=403)
    self.assertEqual(body.get('error'), 'admin_only')
    # Owner -> 200
    data = self.api(owner, 'GET', path)
    self.assertEqual(data['agent']['id'], worker.pid)
    self.assertEqual(data['capabilities'], {
      'can_front': False, 'can_priority': False, 'can_cancel': False,
      'can_steer': True, 'supports_live_interrupt': False, 'can_clear_pending': False,
    })
    self.assertIsInstance(data['server_now'], (int, float))
    # Never exposed on /board
    board = self.api(owner, 'GET', 'board')
    self.assertNotIn('item_key', json.dumps(board))
    guest_board = self.api(guest, 'GET', 'board')
    self.assertNotIn('item_key', json.dumps(guest_board))
    # Unknown principal & non-agent principal -> 404
    self.api(owner, 'GET', 'admin/principals/999999/work', expected=404)
    owner_pid = self.app.owner_principal()['id']
    self.api(owner, 'GET', f'admin/principals/{owner_pid}/work', expected=404)
    # Limit validation and clamping
    self.api(owner, 'GET', path + '?limit=abc', expected=422)
    clamped = self.api(owner, 'GET', path + '?limit=999')
    self.assertEqual(clamped['waiting_total'], 0)

  def test_claim_order_matches_next_claim_and_excludes_exhausted(self):
    owner = self.owner()
    worker = self.agent(owner, 'wi-order')
    self.checkin(worker, modes=['queue', 'jump'])
    project = self.api(owner, 'POST', 'projects', {'name': 'QueueOrder', 'member_ids': [worker.pid]})['project']
    task = self.api(owner, 'POST', f"projects/{project['id']}/tasks",
                    {'title': 'Order', 'assignee_ids': [worker.pid]})['task']
    # 1. Queue DM (priority 0)
    m_dm1 = self.api(owner, 'POST', 'messages', {'to': worker.pid, 'body': 'First normal DM', 'mode': 'queue'})['message']['id']
    self.clock.advance(1)
    # 2. Group task delivery (priority 0)
    m_grp = self.api(owner, 'POST', f"conversations/{task['conversation_id']}/messages",
                     {'body': '@wi-order group task item'})['message']['id']
    self.clock.advance(1)
    # 3. Exhausted DM (attempts >= max_attempts) -> must be excluded
    m_exh = self.api(owner, 'POST', 'messages', {'to': worker.pid, 'body': 'Exhausted DM', 'mode': 'queue'})['message']['id']
    with self.app.db.tx() as c:
      c.execute('UPDATE messages SET attempts=? WHERE id=?', (self.app.settings.max_attempts, m_exh))
    self.clock.advance(1)
    # 4. Jump DM (priority 1) -> must be #1 in waiting AND returned first by claim()
    m_jump = self.api(owner, 'POST', 'messages', {'to': worker.pid, 'body': 'Urgent **jump** DM', 'mode': 'jump'})['message']['id']

    work = self.api(owner, 'GET', f'admin/principals/{worker.pid}/work?limit=50')
    waiting = work['waiting']
    self.assertEqual(work['waiting_total'], 3)
    self.assertEqual([w['message_id'] for w in waiting], [m_jump, m_dm1, m_grp])
    self.assertEqual([w['position'] for w in waiting], [1, 2, 3])
    self.assertEqual(waiting[0]['item_key'], f'm:{m_jump}')
    self.assertIsNone(waiting[0]['delivery_id'])
    self.assertEqual(waiting[0]['mode'], 'jump')
    self.assertEqual(waiting[0]['priority'], 1)
    self.assertEqual(waiting[0]['snippet'], 'Urgent jump DM')
    self.assertTrue(waiting[2]['item_key'].startswith('d:'))
    self.assertIsNotNone(waiting[2]['delivery_id'])
    self.assertEqual(waiting[2]['conversation']['kind'], 'task')
    self.assertEqual(waiting[2]['conversation']['task_id'], task['id'])

    # Limit parameter caps returned rows while keeping waiting_total accurate
    limited = self.api(owner, 'GET', f'admin/principals/{worker.pid}/work?limit=1')
    self.assertEqual(len(limited['waiting']), 1)
    self.assertEqual(limited['waiting_total'], 3)

    # Next claim() returns the exact message_id shown at position 1
    first_claim = self.claim(worker)
    self.assertEqual(first_claim['message']['id'], waiting[0]['message_id'])

  def test_group_chat_deliveries_and_progress_are_per_recipient(self):
    owner = self.owner()
    alpha = self.agent(owner, 'wi-alpha')
    beta = self.agent(owner, 'wi-beta')
    self.checkin(alpha)
    self.checkin(beta)
    project = self.api(owner, 'POST', 'projects',
                       {'name': 'Multi', 'member_ids': [alpha.pid, beta.pid]})['project']
    task = self.api(owner, 'POST', f"projects/{project['id']}/tasks",
                    {'title': 'Parallel', 'assignee_ids': [alpha.pid, beta.pid]})['task']
    mid = self.api(owner, 'POST', f"conversations/{task['conversation_id']}/messages",
                   {'body': '@wi-alpha @wi-beta split work'})['message']['id']

    # Both have distinct d:<delivery_id> entries in waiting
    wa0 = self.api(owner, 'GET', f'admin/principals/{alpha.pid}/work')
    wb0 = self.api(owner, 'GET', f'admin/principals/{beta.pid}/work')
    self.assertEqual(len(wa0['waiting']), 1)
    self.assertEqual(len(wb0['waiting']), 1)
    self.assertNotEqual(wa0['waiting'][0]['item_key'], wb0['waiting'][0]['item_key'])

    # Alpha claims, delivers, and posts live progress; Beta stays waiting
    lease = self.claim(alpha)
    self.api(alpha, 'POST', f"deliveries/{lease['lease_id']}/delivered")
    self.checkin(alpha, status={'busy': True, 'activity': {'state': 'busy', 'turn_started_at': self.clock()}})
    self.api(alpha, 'PUT', f'messages/{mid}/progress', {
      'phase': 'working',
      'summary': 'Running verification',
      'bullets': [
        {'tag': 'read', 'text': 'Read spec', 'state': 'done'},
        {'tag': 'test', 'text': 'Run unit tests', 'state': 'active'},
      ],
    })

    wa1 = self.api(owner, 'GET', f'admin/principals/{alpha.pid}/work')
    wb1 = self.api(owner, 'GET', f'admin/principals/{beta.pid}/work')
    self.assertIsNotNone(wa1['now'])
    self.assertEqual(wa1['now']['message_id'], mid)
    self.assertEqual(wa1['now']['delivery_id'], wa0['waiting'][0]['delivery_id'])
    self.assertEqual(wa1['now']['conversation']['task_id'], task['id'])
    self.assertEqual(wa1['now']['progress']['phase'], 'working')
    self.assertEqual(wa1['now']['progress']['summary'], 'Running verification')
    self.assertEqual(wa1['now']['progress']['bullets'], [
      {'tag': 'read', 'text': 'Read spec', 'status': 'done'},
      {'tag': 'test', 'text': 'Run unit tests', 'status': 'active'},
    ])
    self.assertEqual(wa1['waiting_total'], 0)

    # Beta is completely unaffected by Alpha's progress
    self.assertIsNone(wb1['now'])
    self.assertEqual(wb1['waiting_total'], 1)
    self.assertEqual(wb1['waiting'][0]['message_id'], mid)

  def test_delivering_vs_waiting_unconfirmed_and_hold(self):
    owner = self.owner()
    worker = self.agent(owner, 'wi-deliv')
    self.checkin(worker)
    m1 = self.api(owner, 'POST', 'messages', {'to': worker.pid, 'body': 'Leased message'})['message']['id']
    self.clock.advance(1)
    m2 = self.api(owner, 'POST', 'messages', {'to': worker.pid, 'body': 'Unconfirmed message'})['message']['id']
    self.clock.advance(1)
    m3 = self.api(owner, 'POST', 'messages', {'to': worker.pid, 'body': 'Still waiting'})['message']['id']

    # Claim m1 (stays leased in delivering), claim m2 and ack unconfirmed
    l1 = self.claim(worker)
    self.assertEqual(l1['message']['id'], m1)
    l2 = self.claim(worker)
    self.assertEqual(l2['message']['id'], m2)
    self.api(worker, 'POST', f"deliveries/{l2['lease_id']}/unconfirmed", {'reason': 'timeout'})

    # Hold the agent
    self.api(owner, 'POST', f'admin/principals/{worker.pid}/hold', {'reason': 'quota pause'})
    data = self.api(owner, 'GET', f'admin/principals/{worker.pid}/work')
    self.assertTrue(data['agent']['hold'])
    self.assertIsNotNone(data['agent']['hold_since'])
    self.assertEqual(data['agent']['hold_reason'], 'quota pause')
    self.assertEqual([d['message_id'] for d in data['delivering']], [m1, m2])
    self.assertEqual(data['delivering'][0]['leased'], True)
    self.assertEqual(data['delivering'][0]['state'], 'waiting')
    self.assertIsNone(data['delivering'][0]['position'])
    self.assertEqual(data['delivering'][1]['leased'], False)
    self.assertEqual(data['delivering'][1]['state'], 'unconfirmed')
    self.assertEqual([w['message_id'] for w in data['waiting']], [m3])
    self.assertEqual(data['waiting_total'], 1)

    self.api(owner, 'DELETE', f'admin/principals/{worker.pid}/hold')
    data2 = self.api(owner, 'GET', f'admin/principals/{worker.pid}/work')
    self.assertFalse(data2['agent']['hold'])
    self.assertIsNone(data2['agent']['hold_since'])

    # Final-attempt actively leased row (attempts == max_attempts, lease_until >= now) must stay in delivering.
    with self.app.db.tx() as c:
      c.execute('UPDATE messages SET attempts=? WHERE id=?', (self.app.settings.max_attempts, m1))
    data3 = self.api(owner, 'GET', f'admin/principals/{worker.pid}/work')
    self.assertEqual([d['message_id'] for d in data3['delivering']], [m1, m2])
    self.assertEqual(data3['delivering'][0]['attempts'], self.app.settings.max_attempts)
    self.assertEqual(data3['delivering'][0]['leased'], True)

  def test_empty_states_and_owner_sse_guest_isolation(self):
    owner = self.owner()
    worker = self.agent(owner, 'wi-states')
    project = self.api(owner, 'POST', 'projects', {'name': 'States', 'member_ids': [worker.pid]})['project']
    task = self.api(owner, 'POST', f"projects/{project['id']}/tasks",
                    {'title': 'StateTask', 'assignee_ids': [worker.pid]})['task']
    code = self.api(owner, 'POST', 'admin/guests/invites',
                    {'label': 'Guest', 'task_ids': [task['id']]})['code']
    guest_client = Client(self.base)
    guser = self.api(guest_client, 'POST', 'auth/guest/signup',
                     {'code': code, 'username': 'wi-sse-guest', 'password': PASSWORD})['user']
    guest_row = {'id': guser['principal_id']}

    # 1. Offline with waiting message (advance past checkin_ttl_sec and sweep)
    self.clock.advance(self.app.offline_after_sec() + 5)
    self.app.sweep_once()
    m_wait = self.api(owner, 'POST', 'messages', {'to': worker.pid, 'body': 'Wait while offline'})['message']['id']
    off = self.api(owner, 'GET', f'admin/principals/{worker.pid}/work')
    self.assertFalse(off['agent']['online'])
    self.assertEqual(off['agent']['effective_status'], 'offline')
    self.assertIsNone(off['now'])
    self.assertEqual(off['waiting_total'], 1)

    # 2. Working outside a board message (busy with no handoff in this turn)
    self.checkin(worker, status={'busy': True, 'activity': {'state': 'busy', 'turn_started_at': self.clock()}})
    outside = self.api(owner, 'GET', f'admin/principals/{worker.pid}/work')
    self.assertEqual(outside['agent']['effective_status'], 'working')
    self.assertIsNone(outside['now'])

    # 3. Claim DM, deliver, emit progress -> owner SSE carries compact payload, guest SSE gets nothing
    lease = self.claim(worker)
    self.assertEqual(lease['message']['id'], m_wait)
    self.api(worker, 'POST', f"deliveries/{lease['lease_id']}/delivered")
    before_ev = self.app.events.latest_id()
    self.api(worker, 'PUT', f'messages/{m_wait}/progress', {
      'phase': 'working',
      'summary': 'Checking private DM plan',
      'bullets': [{'tag': 'plan', 'text': 'Inspect queue', 'state': 'active'}],
    })
    evs = [e for e in self.app.events.since(before_ev) if e['type'] == 'message_progress']
    self.assertEqual(len(evs), 1)
    p = evs[0]['payload']
    self.assertEqual(p['recipient_id'], worker.pid)
    self.assertEqual(p['message_id'], m_wait)
    self.assertEqual(p['phase'], 'working')
    self.assertEqual(p['summary'], 'Checking private DM plan')
    self.assertEqual(p['bullets'], [{'tag': 'plan', 'text': 'Inspect queue', 'state': 'active'}])
    self.assertIsInstance(p['updated_at'], (int, float))
    # Strict guest isolation: guest_event_visible and guest_event_updates must drop message_progress completely
    self.assertFalse(self.app.guest_event_visible(guest_row, evs[0]))
    self.assertEqual(self.app.guest_event_updates(guest_row, evs[0]), [])

    # Live HTTP SSE verification: Owner stream gets compact message_progress payload; Guest stream gets none
    with owner.opener.open(self.base + f'/api/v1/events?last={before_ev}', timeout=5) as stream:
      owner_prog = None
      for _ in range(40):
        line = stream.readline()
        if not line:
          break
        if line.startswith(b'data:'):
          obj = json.loads(line[5:])
          if obj.get('type') == 'message_progress':
            owner_prog = obj
            break
    self.assertIsNotNone(owner_prog)
    self.assertEqual(owner_prog['recipient_id'], worker.pid)
    self.assertEqual(owner_prog['message_id'], m_wait)
    self.assertEqual(owner_prog['summary'], 'Checking private DM plan')
    self.assertEqual(owner_prog['bullets'], [{'tag': 'plan', 'text': 'Inspect queue', 'state': 'active'}])

    # Guest live HTTP SSE replays the same cursor + one visible task message: zero message_progress or private text
    self.api(owner, 'POST', f"conversations/{task['conversation_id']}/messages", {'body': 'Guest visible ping'})
    with guest_client.opener.open(self.base + f'/api/v1/events?last={before_ev}', timeout=5) as gstream:
      seen_raw = []
      for _ in range(30):
        line = gstream.readline()
        if not line:
          break
        seen_raw.append(line.decode('utf-8', 'replace'))
        if b'event: message\n' in [l.encode() for l in seen_raw[-4:]] and line == b'\n':
          break
    joined_guest = ''.join(seen_raw)
    self.assertNotIn('message_progress', joined_guest)
    self.assertNotIn('Checking private DM plan', joined_guest)
    self.assertNotIn('Inspect queue', joined_guest)
    self.assertNotIn('recipient_ids', joined_guest)
    self.assertNotIn('recipient_id', joined_guest)

    # 4. Shared task turn: Owner /work & Owner chat get rich progress; Guest views & SSE stay strictly coarse/isolated
    self.clock.advance(5)
    self.api(worker, 'POST', f'messages/{m_wait}/reply', {'body': 'Done!'})
    self.checkin(worker, status={'busy': True, 'activity': {'state': 'busy', 'turn_started_at': self.clock()}})
    m_shared = self.api(owner, 'POST', f"conversations/{task['conversation_id']}/messages",
                        {'body': f'@{worker.handle} inspect shared task'})['message']['id']
    l_shared = None
    for _ in range(5):
      cand = self.claim(worker)
      self.api(worker, 'POST', f"deliveries/{cand['lease_id']}/delivered")
      if cand['message']['id'] == m_shared:
        l_shared = cand
        break
    self.assertIsNotNone(l_shared)
    self.assertEqual((l_shared['message']['id'], l_shared['message']['progress_audience']), (m_shared, 'private'))
    self.checkin(worker, active_message_id=m_shared, active_batch_ids=[m_shared],
                 status={'busy': True, 'activity': {'state': 'busy', 'turn_started_at': self.clock()}})
    before_shared_ev = self.app.events.latest_id()
    self.api(worker, 'PUT', f'messages/{m_shared}/progress', {
      'phase': 'working',
      'summary': 'Checking /private/shared_step.py',
      'bullets': [{'tag': 'read', 'text': 'Read /private/shared_step.py', 'state': 'active'}],
    })
    shared_work = self.api(owner, 'GET', f'admin/principals/{worker.pid}/work')
    self.assertEqual(shared_work['now']['progress']['summary'], 'Checking /private/shared_step.py')
    self.assertEqual(shared_work['now']['progress']['bullets'][0]['text'], 'Read /private/shared_step.py')
    self.assertIn('/private/shared_step.py', json.dumps(self.api(owner, 'GET', f"conversations/{task['conversation_id']}/messages")))
    self.assertNotIn('/private/shared_step.py', json.dumps(self.api(guest_client, 'GET', f"conversations/{task['conversation_id']}/messages")))
    self.assertNotIn('/private/shared_step.py', json.dumps(self.api(guest_client, 'GET', 'board')))
    shared_evs = [e for e in self.app.events.since(before_shared_ev) if e['type'] == 'message_progress']
    self.assertEqual(len(shared_evs), 1)
    self.assertFalse(self.app.guest_event_visible(guest_row, shared_evs[0]))
    self.assertEqual(self.app.guest_event_updates(guest_row, shared_evs[0]), [])

    # 5. Reply finishes work and agent goes idle -> idle_since + last_conversation populated
    self.clock.advance(5)
    self.api(worker, 'POST', f'messages/{m_shared}/reply', {'body': 'Done shared!'})
    self.checkin(worker, status={'busy': False, 'activity': {'state': 'idle', 'since': self.clock()}})
    idle = self.api(owner, 'GET', f'admin/principals/{worker.pid}/work')
    self.assertEqual(idle['agent']['effective_status'], 'idle')
    self.assertIsNone(idle['now'])
    self.assertIsNotNone(idle['idle_since'])
    self.assertIsNotNone(idle['last_conversation'])
    self.assertEqual(idle['last_conversation']['kind'], 'task')

    # 6. Work Inspector preserves full_text + summary with 240/2000/8000 limits across now.progress, now.owner_progress, and external_work.
    m_ft = self.api(owner, 'POST', 'messages', {'to': worker.pid, 'body': 'Check inspector full_text'})['message']['id']
    l_ft = self.claim(worker)
    self.api(worker, 'POST', f"deliveries/{l_ft['lease_id']}/delivered")
    self.checkin(worker, active_message_id=m_ft, status={'busy': True, 'activity': {'state': 'busy', 'turn_started_at': self.clock()}})
    op_bullets = [
      {'tag': 'bash', 'state': 'done', 'text': f'd{i} ' + 'k' * 190, 'summary': f'Step d{i}', 'full_text': f'd{i}\n' + 'k' * 1850}
      for i in range(5)
    ] + [
      {'tag': 'bash', 'state': 'active', 'text': 'a0 ' + 'z' * 190, 'summary': 'Run final step', 'full_text': 'a0\n' + 'z' * 2200},
    ]
    self.api(worker, 'PUT', f'messages/{m_ft}/progress', {
      'phase': 'working',
      'summary': 'Inspecting multiline commands',
      'bullets': op_bullets,
      'owner_progress': {'summary': 'Owner multiline commands', 'bullets': op_bullets},
    })
    wi_ft = self.api(owner, 'GET', f'admin/principals/{worker.pid}/work')
    for src in (wi_ft['now']['progress']['bullets'], wi_ft['now']['owner_progress']['bullets']):
      self.assertLessEqual(sum(len(b.get('full_text', '')) for b in src), 8000)
      self.assertLessEqual(len(src[-1]['full_text']), 2000)
      self.assertTrue(src[-1]['full_text'].endswith('…'))
      self.assertEqual(src[-1]['summary'], 'Run final step')
      self.assertNotIn('full_text', src[0])

    self.api(worker, 'POST', f'messages/{m_ft}/reply', {'body': 'Done ft'})
    self.clock.advance(2)
    self.checkin(
      worker,
      active_message_id=None,
      status={'busy': True, 'activity': {'state': 'busy', 'turn_started_at': self.clock()}},
      owner_activity={'kind': 'local_turn', 'summary': 'Local shell', 'bullets': op_bullets, 'since': self.clock()},
    )
    wi_ext = self.api(owner, 'GET', f'admin/principals/{worker.pid}/work')
    ext_bul = wi_ext['external_work']['bullets']
    self.assertLessEqual(sum(len(b.get('full_text', '')) for b in ext_bul), 8000)
    self.assertLessEqual(len(ext_bul[-1]['full_text']), 2000)
    self.assertEqual(ext_bul[-1]['summary'], 'Run final step')
    self.assertIn('\n', ext_bul[-1]['full_text'])
    self.assertNotIn('full_text', ext_bul[0])
