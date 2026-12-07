import json
import time
import unittest
import urllib.request

from test_server import Client, PASSWORD, ServerCase


def _read_sse_until(stream, stop_fn, *, timeout=5.0, ignore_tick=True):
  """Read SSE frames until stop_fn(frames) returns True or deadline expires."""
  frames = []
  deadline = time.monotonic() + timeout
  stream._sock.settimeout(max(0.2, timeout)) if hasattr(stream, '_sock') else None
  while time.monotonic() < deadline:
    ev = {'id': None, 'event': None, 'data': []}
    saw_line = False
    while True:
      line = stream.readline()
      if not line:
        return frames
      saw_line = True
      text = line.decode('utf-8', errors='replace').rstrip('\r\n')
      if text == '':
        break
      if text.startswith(':'):
        continue
      if text.startswith('id:'):
        ev['id'] = text[3:].strip()
      elif text.startswith('event:'):
        ev['event'] = text[6:].strip()
      elif text.startswith('data:'):
        ev['data'].append(text[5:].lstrip())
    if saw_line and (ev['event'] or ev['data'] or ev['id']):
      if ignore_tick and ev['event'] == 'tick':
        continue
      raw_data = '\n'.join(ev['data'])
      try:
        parsed = json.loads(raw_data) if raw_data else {}
      except ValueError:
        parsed = raw_data
      frames.append({'id': ev['id'], 'event': ev['event'], 'data': parsed, 'raw': raw_data})
      if stop_fn(frames):
        return frames
  return frames


class Phase2ABoardSliceTests(ServerCase):
  def _make_guest(self, owner, username, *, project_ids=(), task_ids=()):
    st, inv = owner.call('POST', '/api/v1/admin/guests/invites', {
      'label': username, 'project_ids': list(project_ids), 'task_ids': list(task_ids),
    })
    self.assertEqual(st, 200, inv)
    guest = Client(self.base)
    st, signup = guest.call('POST', '/api/v1/auth/guest/signup', {
      'code': inv['code'], 'username': username, 'password': PASSWORD,
    })
    self.assertEqual(st, 200, signup)
    return guest, signup['user']['principal_id']

  def test_owner_activity_and_presence_slices_match_full_board_and_compact(self):
    owner = self.owner()
    pool_id = self.seed_legacy_pool('google', 'alpha-pool')
    catalog = {'source': 'slice-test', 'hot_switch': True, 'models': [
      {'id': 'm1', 'label': 'Model One', 'efforts': ['low', 'high'], 'default_effort': 'high'},
    ]}
    worker = self.agent(owner, 'slice-worker', pool_id=pool_id, provider='google',
                        account={'provider': 'google', 'key': 'k1', 'label': 'Alpha'})
    other = self.agent(owner, 'slice-idle', checkin=False)
    self.api(worker, 'POST', 'checkin', {
      'host': 'testhost', 'provider': 'google', 'instance_id': 'inst-slice-worker',
      'online': True, 'status': {'busy': True, 'text': 'Working'},
      'model_catalog': {**catalog, 'updated_at': self.clock()},
    })
    self.api(owner, 'PUT', 'admin/hosts/testhost', {'display_name': 'Primary Lab'})
    self.api(owner, 'PATCH', f'admin/pools/{pool_id}', {'name': 'Renamed Pool'})

    proj = self.api(owner, 'POST', 'projects', {
      'name': 'Slice Project', 'member_ids': [worker.pid, other.pid], 'pm_principal_id': worker.pid,
    })['project']
    task = self.api(owner, 'POST', f"projects/{proj['id']}/tasks", {
      'title': 'Active Slice Task', 'assignee_ids': [worker.pid, other.pid],
    })['task']

    # Create active work (claimed + progress) and an unread comment thread.
    msg = self.api(owner, 'POST', f"conversations/{task['conversation_id']}/messages", {
      'body': '@slice-worker Please inspect the build output carefully.',
    })['message']
    claimed = self.claim(worker)
    self.assertEqual(claimed['message']['id'], msg['id'])
    self.api(worker, 'PUT', f"messages/{msg['id']}/progress", {
      'phase': 'working', 'summary': 'Inspecting build logs',
    })
    self.api(other, 'POST', f"messages/{msg['id']}/comments", {
      'quote_text': 'build output', 'body': 'Found a warning here',
    })

    full = self.api(owner, 'GET', 'board')
    act = self.api(owner, 'GET', 'board?slice=activity')
    pres = self.api(owner, 'GET', 'board?slice=presence')

    self.assertEqual(act['slice'], 'activity')
    self.assertEqual(pres['slice'], 'presence')
    self.assertNotIn('now', act)
    self.assertNotIn('now', pres)
    self.assertEqual(act['last_event_id'], full['last_event_id'])
    self.assertEqual(pres['last_event_id'], full['last_event_id'])
    self.assertEqual(act['comment_needs'], full['comment_needs'])
    self.assertEqual(pres['comment_needs'], full['comment_needs'])
    self.assertEqual(len(act['comment_needs']), 1)

    expected_task_work = {
      str(t['id']): {'now': t['now']}
      for p in full['projects'] for t in p['tasks'] if t.get('now')
    }
    self.assertIn(str(task['id']), expected_task_work)
    self.assertEqual(act['task_work'], expected_task_work)
    self.assertEqual(pres['task_work'], expected_task_work)

    for full_a in full['agents']:
      aid = str(full_a['id'])
      aa = act['agents'][aid]
      pa = pres['agents'][aid]
      for k in ('waiting', 'unconfirmed', 'active_tasks', 'current_work'):
        self.assertEqual(aa[k], full_a[k])
        self.assertEqual(pa[k], full_a[k])
      self.assertEqual(aa['presence'], {
        'online': full_a['presence']['online'],
        'effective_status': full_a['presence']['effective_status'],
        'effective_since': full_a['presence']['effective_since'],
        'last_checkin_at': full_a['presence']['last_checkin_at'],
      })
      self.assertEqual(pa['presence'], full_a['presence'])
      self.assertEqual(pa['pool'], full_a['pool'])
    self.assertIsNotNone(act['agents'][str(worker.pid)]['current_work'])

    self.assertEqual(pres['hosts'], full['hosts'])
    self.assertEqual(pres['pools'], full['pools'])
    self.assertNotIn('hosts', act)
    self.assertNotIn('pools', act)

    # Compact slices match CompactSnapshot output shapes.
    act_c = self.api(owner, 'GET', 'board?slice=activity&compact=1')
    pres_c = self.api(owner, 'GET', 'board?slice=presence&compact=1')
    self.assertIn(str(worker.pid), act_c['principals'])
    self.assertIn('agent_id', act_c['task_work'][str(task['id'])]['now'][0])
    self.assertNotIn('agent', act_c['task_work'][str(task['id'])]['now'][0])
    self.assertNotIn('model_catalog', pres_c['agents'][str(worker.pid)]['presence'])
    cat_id = pres_c['agents'][str(worker.pid)]['presence']['model_catalog_id']
    self.assertIn(cat_id, pres_c['model_catalogs'])

  def test_guest_slice_isolation_validation_and_etag_304(self):
    owner = self.owner()
    worker = self.agent(owner, 'guest-slice-worker')
    pub = self.api(owner, 'POST', 'projects', {
      'name': 'Public Proj', 'member_ids': [worker.pid],
    })['project']
    priv = self.api(owner, 'POST', 'projects', {
      'name': 'Private Proj', 'member_ids': [worker.pid],
    })['project']
    pub_task = self.api(owner, 'POST', f"projects/{pub['id']}/tasks", {
      'title': 'Public Task', 'assignee_ids': [worker.pid],
    })['task']
    priv_task = self.api(owner, 'POST', f"projects/{priv['id']}/tasks", {
      'title': 'Private Task', 'assignee_ids': [worker.pid],
    })['task']
    guest, _ = self._make_guest(owner, 'slice-guest', project_ids=[pub['id']], task_ids=[pub_task['id']])

    # Put worker actively on priv_task first -> guest must NOT see it.
    msg_priv = self.api(owner, 'POST', f"conversations/{priv_task['conversation_id']}/messages", {
      'body': '@guest-slice-worker private job',
    })['message']
    self.claim(worker)
    self.api(worker, 'PUT', f"messages/{msg_priv['id']}/progress", {'phase': 'working', 'summary': 'Secret work'})
    g_act0 = self.api(guest, 'GET', 'board?slice=activity')
    self.assertEqual(set(g_act0.keys()), {'slice', 'task_work', 'last_event_id'})
    self.assertEqual(g_act0['task_work'], {})

    # Finish private job and move worker onto pub_task.
    self.api(worker, 'POST', f"conversations/{priv_task['conversation_id']}/messages", {'body': 'Done private'})
    msg_pub = self.api(owner, 'POST', f"conversations/{pub_task['conversation_id']}/messages", {
      'body': '@guest-slice-worker public job',
    })['message']
    self.claim(worker)
    self.api(worker, 'PUT', f"messages/{msg_pub['id']}/progress", {'phase': 'working', 'summary': 'Visible step'})

    g_act = self.api(guest, 'GET', 'board?slice=activity&compact=1')
    self.assertEqual(set(g_act.keys()), {'slice', 'task_work', 'last_event_id', 'principals'})
    self.assertEqual(list(g_act['task_work'].keys()), [str(pub_task['id'])])
    self.assertIn(str(worker.pid), g_act['principals'])

    # Guest forbidden on slice=presence; bogus slice -> 422.
    self.assertEqual(guest.call('GET', '/api/v1/board?slice=presence')[0], 403)
    for who in (owner, guest):
      st, err = who.call('GET', '/api/v1/board?slice=bogus')
      self.assertEqual((st, err.get('error')), (422, 'bad_slice'))

    # Owner slice ETag stays 304 across clock advance AND unrelated events, then 200 on TTL expiry.
    for ep in ('board?slice=activity&compact=1', 'board?slice=presence&compact=1'):
      st, _ = owner.call('GET', '/api/v1/' + ep)
      self.assertEqual(st, 200)
      tag = owner.last_headers['ETag']
      self.clock.advance(0.7)
      self.assertEqual(owner.call('GET', '/api/v1/' + ep, headers={'If-None-Match': tag}), (304, {}))
      # Unrelated favorite event bumps last_event_id without changing slice content.
      self.api(owner, 'POST', 'favorites', {'item_type': 'project', 'item_id': pub['id']})
      self.assertEqual(owner.call('GET', '/api/v1/' + ep, headers={'If-None-Match': tag}), (304, {}))

    # Presence TTL expiry invalidates ETag even without an event.
    st, before = owner.call('GET', '/api/v1/board?slice=activity')
    self.assertEqual(st, 200)
    tag = owner.last_headers['ETag']
    self.assertTrue(before['agents'][str(worker.pid)]['presence']['online'])
    self.clock.advance(max(self.settings.checkin_ttl_sec, self.settings.checkin_busy_grace_sec) + 1)
    st, after = owner.call('GET', '/api/v1/board?slice=activity', headers={'If-None-Match': tag})
    self.assertEqual(st, 200)
    self.assertFalse(after['agents'][str(worker.pid)]['presence']['online'])


class Phase2AConversationDeltaTests(ServerCase):
  def _make_guest(self, owner, username, *, project_ids=(), task_ids=()):
    st, inv = owner.call('POST', '/api/v1/admin/guests/invites', {
      'label': username, 'project_ids': list(project_ids), 'task_ids': list(task_ids),
    })
    self.assertEqual(st, 200, inv)
    guest = Client(self.base)
    st, signup = guest.call('POST', '/api/v1/auth/guest/signup', {
      'code': inv['code'], 'username': username, 'password': PASSWORD,
    })
    self.assertEqual(st, 200, signup)
    return guest, signup['user']['principal_id']

  def test_surgical_delta_full_fallback_privacy_and_removal(self):
    owner = self.owner()
    a1 = self.agent(owner, 'delta-a1')
    a2 = self.agent(owner, 'delta-a2')
    proj = self.api(owner, 'POST', 'projects', {
      'name': 'Delta Project', 'member_ids': [a1.pid, a2.pid], 'pm_principal_id': a1.pid,
    })['project']
    task = self.api(owner, 'POST', f"projects/{proj['id']}/tasks", {
      'title': 'Delta Task', 'assignee_ids': [a1.pid],
    })['task']
    guest1, gid1 = self._make_guest(owner, 'delta-guest1', project_ids=[proj['id']], task_ids=[task['id']])
    guest2, gid2 = self._make_guest(owner, 'delta-guest2', project_ids=[proj['id']], task_ids=[task['id']])

    # Unrelated presence event -> empty delta.
    cur = self.app.events.latest_id()
    self.checkin(a1, status={'busy': True})
    empty = self.api(owner, 'GET', f'conversations?since_event={cur}')
    self.assertTrue(empty['delta'])
    self.assertEqual(empty['conversations'], [])
    self.assertEqual(empty['removed_ids'], [])
    self.assertGreater(empty['last_event_id'], cur)

    # ETag 304 on identical delta read.
    tag = owner.last_headers['ETag']
    self.clock.advance(0.5)
    self.assertEqual(owner.call('GET', f'/api/v1/conversations?since_event={cur}',
                                headers={'If-None-Match': tag}), (304, {}))

    # Post message + comment in task conv; only task conv returns in delta, matching full list.
    cur = self.app.events.latest_id()
    m1 = self.api(owner, 'POST', f"conversations/{task['conversation_id']}/messages", {'body': 'Delta msg'})['message']
    self.api(a1, 'POST', f"messages/{m1['id']}/comments", {'quote_text': 'Delta', 'body': 'Unread comment'})
    delta = self.api(owner, 'GET', f'conversations?compact=1&since_event={cur}')
    full_c = self.api(owner, 'GET', 'conversations?compact=1')
    self.assertTrue(delta['delta'])
    self.assertEqual([c['id'] for c in delta['conversations']], [task['conversation_id']])
    full_task_conv = next(c for c in full_c['conversations'] if c['id'] == task['conversation_id'])
    self.assertEqual(delta['conversations'][0], full_task_conv)
    self.assertIn('principals', delta)

    # Operational principal event (hold/resume) does NOT trigger full fallback.
    cur = self.app.events.latest_id()
    self.api(owner, 'POST', f'admin/principals/{a1.pid}/hold', {'reason': 'pause'})
    hold_delta = self.api(owner, 'GET', f'conversations?since_event={cur}')
    self.assertTrue(hold_delta.get('delta'))
    self.assertEqual(hold_delta['conversations'], [])
    self.api(owner, 'DELETE', f'admin/principals/{a1.pid}/hold')

    # Conversation pin & question open/close dirty only the targeted conversation.
    cur = self.app.events.latest_id()
    self.api(owner, 'POST', f"conversations/{proj['conversation_id']}/pin")
    q_msg = self.api(a1, 'POST', f"conversations/{task['conversation_id']}/messages", {
      'body': '**Questions: Review?**\n- **Target:** @owner\n- **Choice:** Ok / Skip',
    })
    pin_q_delta = self.api(owner, 'GET', f'conversations?since_event={cur}')
    self.assertTrue(pin_q_delta.get('delta'))
    self.assertEqual({c['id'] for c in pin_q_delta['conversations']},
                     {proj['conversation_id'], task['conversation_id']})

    # Task rename emits project event -> project/task conv title updated in delta.
    cur = self.app.events.latest_id()
    self.api(owner, 'PATCH', f"tasks/{task['id']}", {'title': 'Renamed Delta Task'})
    rename_delta = self.api(owner, 'GET', f'conversations?since_event={cur}')
    self.assertTrue(rename_delta.get('delta'))
    self.assertEqual(rename_delta['conversations'][0]['title'], 'Renamed Delta Task')

    # Removing non-admin agent a2 from project removes project conv in removed_ids.
    cur_agent = self.app.events.latest_id()
    self.api(owner, 'PATCH', f"projects/{proj['id']}", {'member_ids': [a1.pid], 'pm_principal_id': a1.pid})
    a2_delta = self.api(a2, 'GET', f'conversations?since_event={cur_agent}')
    self.assertTrue(a2_delta.get('delta'))
    self.assertIn(proj['conversation_id'], a2_delta['removed_ids'])

    # Privacy checks:
    # 1. Guest-to-guest human_dm does NOT leak to owner's delta.
    cur_dm = self.app.events.latest_id()
    self.api(guest1, 'POST', 'messages', {'to': gid2, 'body': 'peer guest secret'})
    owner_dm_delta = self.api(owner, 'GET', f'conversations?since_event={cur_dm}')
    self.assertTrue(owner_dm_delta.get('delta'))
    self.assertEqual((owner_dm_delta['conversations'], owner_dm_delta['removed_ids']), ([], []))

    # 2. Owner-agent DM does NOT leak to guest1's delta.
    cur_g = self.app.events.latest_id()
    self.api(owner, 'POST', 'messages', {'to': a1.pid, 'body': 'owner private dm'})
    g_priv_delta = self.api(guest1, 'GET', f'conversations?since_event={cur_g}')
    self.assertTrue(g_priv_delta.get('delta'))
    self.assertEqual((g_priv_delta['conversations'], g_priv_delta['removed_ids']), ([], []))

    # Full fallback triggers:
    # 1. guest_scope change.
    cur_scope = self.app.events.latest_id()
    self.api(owner, 'PATCH', f'admin/guests/{gid1}', {'project_ids': []})
    scope_res = self.api(guest1, 'GET', f'conversations?since_event={cur_scope}')
    self.assertTrue(scope_res.get('full'))

    # 2. Structural principal update (name edit).
    cur_p = self.app.events.latest_id()
    self.api(owner, 'PATCH', f'admin/principals/{a1.pid}', {'display_name': 'Delta A1 Renamed'})
    p_res = self.api(owner, 'GET', f'conversations?since_event={cur_p}')
    self.assertTrue(p_res.get('full'))

    # 3. Ahead cursor, expired cursor, and >500 event gap.
    ahead = self.api(owner, 'GET', f'conversations?since_event={self.app.events.latest_id() + 50}')
    self.assertTrue(ahead.get('full'))

    oldest = self.app.events.oldest_id()
    self.api(owner, 'POST', 'messages', {'to': a1.pid, 'body': 'fresh before prune window'})
    with self.app.db.tx() as db:
      db.execute('DELETE FROM events WHERE id <= ?', (oldest + 1,))
    expired = self.api(owner, 'GET', f'conversations?since_event={oldest - 1}')
    self.assertTrue(expired.get('full'))

    cur_many = self.app.events.latest_id()
    with self.app.db.tx() as db:
      for i in range(505):
        self.app.events.append(db, 'presence', id=a1.pid, seq=i)
    many = self.api(owner, 'GET', f'conversations?since_event={cur_many}')
    self.assertTrue(many.get('full'))

    # Validation: invalid or negative since_event -> 422 bad_since_event.
    for bad in ('abc', '-1', '1.5'):
      st, err = owner.call('GET', f'/api/v1/conversations?since_event={bad}')
      self.assertEqual((st, err.get('error')), (422, 'bad_since_event'))

  def test_delta_scope_recent_boot_eligible_and_archive_meta(self):
    owner = self.owner()
    owner_id = self.app.owner_principal()['id']
    a = self.agent(owner, 'arch-delta-agent')
    proj = self.api(owner, 'POST', 'projects', {
      'name': 'Delta Archive Proj', 'member_ids': [a.pid], 'pm_principal_id': a.pid,
    })['project']
    t_arch = self.api(owner, 'POST', f"projects/{proj['id']}/tasks", {'title': 'Archived A', 'assignee_ids': [a.pid]})['task']
    t_fav = self.api(owner, 'POST', f"projects/{proj['id']}/tasks", {'title': 'Archived B', 'assignee_ids': [a.pid]})['task']
    t_arch_cid = t_arch['conversation_id']
    t_fav_cid = t_fav['conversation_id']
    m1 = self.api(owner, 'POST', f'conversations/{t_arch_cid}/messages', {'body': 'old A'})['message']['id']
    m2 = self.api(owner, 'POST', f'conversations/{t_fav_cid}/messages', {'body': 'old B'})['message']['id']
    self.api(owner, 'PATCH', f"tasks/{t_arch['id']}", {'status': 'done'})
    self.api(owner, 'PATCH', f"tasks/{t_fav['id']}", {'status': 'done'})

    old_ts = self.clock() - 20 * 86400
    with self.app.db.tx() as db:
      for cid, mid in ((t_arch_cid, m1), (t_fav_cid, m2)):
        db.execute('UPDATE conversations SET created_at=? WHERE id=?', (old_ts, cid))
        db.execute('UPDATE messages SET created_at=? WHERE conversation_id=?', (old_ts, cid))
        db.execute(
          'INSERT OR REPLACE INTO conversation_reads(principal_id, conversation_id, last_read_message_id, updated_at) '
          'VALUES (?, ?, ?, ?)', (owner_id, cid, mid, old_ts),
        )

    boot = self.api(owner, 'GET', 'bootstrap?compact=1')
    self.assertEqual(boot['conversations_archive']['by_group']['group'], 2)
    boot_ids = {c['id'] for c in boot['conversations']}
    self.assertNotIn(t_arch_cid, boot_ids)
    self.assertNotIn(t_fav_cid, boot_ids)

    # 1. Non-promoting event on archived chat (rename task) -> boot_eligible=False and unchanged by_group.
    c0 = self.app.events.latest_id()
    self.api(owner, 'PATCH', f"tasks/{t_arch['id']}", {'title': 'Renamed Old Task'})
    d1 = self.api(owner, 'GET', f'conversations?compact=1&scope=recent&since_event={c0}')
    self.assertTrue(d1.get('delta'))
    row1 = next(c for c in d1['conversations'] if c['id'] == t_arch_cid)
    self.assertEqual(row1['title'], 'Renamed Old Task')
    self.assertFalse(row1['boot_eligible'])
    self.assertEqual(d1['conversations_archive']['by_group']['group'], 2)

    # 2. Promoting event via favorite -> boot_eligible=True and archived group count decrements.
    c1 = self.app.events.latest_id()
    self.api(owner, 'POST', 'favorites', {'item_type': 'task', 'item_id': t_fav['id']})
    d2 = self.api(owner, 'GET', f'conversations?compact=1&scope=recent&since_event={c1}')
    self.assertTrue(d2.get('delta'))
    row2 = next(c for c in d2['conversations'] if c['id'] == t_fav_cid)
    self.assertTrue(row2['boot_eligible'])
    self.assertEqual(d2['conversations_archive']['by_group']['group'], 1)

    # 3. Promoting event via new message -> boot_eligible=True and archived group count drops to 0.
    c2 = self.app.events.latest_id()
    self.api(owner, 'POST', f'conversations/{t_arch_cid}/messages', {'body': 'revive chat'})
    d3 = self.api(owner, 'GET', f'conversations?compact=1&scope=recent&since_event={c2}')
    row3 = next(c for c in d3['conversations'] if c['id'] == t_arch_cid)
    self.assertTrue(row3['boot_eligible'])
    self.assertEqual(d3['conversations_archive']['by_group']['group'], 0)

    # 4. Full fallback under scope=recent returns recent list + conversations_archive, and scope=archived+since_event -> 422.
    full_fb = self.api(owner, 'GET', f'conversations?compact=1&scope=recent&since_event={self.app.events.latest_id() + 20}')
    self.assertTrue(full_fb.get('full'))
    self.assertIn('conversations_archive', full_fb)
    st, err = owner.call('GET', '/api/v1/conversations?scope=archived&since_event=0')
    self.assertEqual((st, err.get('error')), (422, 'bad_scope'))


class Phase2AResumeSseTests(ServerCase):
  def _make_guest(self, owner, username, *, project_ids=()):
    st, inv = owner.call('POST', '/api/v1/admin/guests/invites', {
      'label': username, 'project_ids': list(project_ids),
    })
    self.assertEqual(st, 200, inv)
    guest = Client(self.base)
    st, signup = guest.call('POST', '/api/v1/auth/guest/signup', {
      'code': inv['code'], 'username': username, 'password': PASSWORD,
    })
    self.assertEqual(st, 200, signup)
    return guest, signup['user']['principal_id']

  def test_owner_sse_resume2_replay_end_and_too_many_vs_legacy(self):
    owner = self.owner()
    a = self.agent(owner, 'sse-r2-agent')

    # 1. Zero missed events -> immediate replay_end.
    latest = self.app.events.latest_id()
    with owner.opener.open(f'{self.base}/api/v1/events?last={latest}&resume=2', timeout=5) as s:
      frames = _read_sse_until(s, lambda fs: any(f['event'] == 'replay_end' for f in fs))
      self.assertEqual(frames[-1]['event'], 'replay_end')
      self.assertEqual(frames[-1]['id'], str(latest))
      self.assertEqual(frames[-1]['data'], {'latest_id': latest})

    # 2. N missed events -> streamed in order, followed by replay_end at replay target, then live events.
    start = self.app.events.latest_id()
    self.api(owner, 'POST', 'messages', {'to': a.pid, 'body': 'missed-1'})
    self.api(owner, 'POST', 'messages', {'to': a.pid, 'body': 'missed-2'})
    target = self.app.events.latest_id()
    with owner.opener.open(f'{self.base}/api/v1/events?last={start}&resume=2', timeout=5) as s:
      replay = _read_sse_until(s, lambda fs: any(f['event'] == 'replay_end' for f in fs))
      msg_frames = [f for f in replay[:-1] if f['event'] == 'message']
      self.assertEqual(len(msg_frames), 2)
      self.assertEqual(replay[-1]['event'], 'replay_end')
      self.assertEqual(replay[-1]['id'], str(target))
      self.assertEqual(replay[-1]['data'], {'latest_id': target})

      # Live event after replay_end still arrives.
      self.api(owner, 'POST', 'messages', {'to': a.pid, 'body': 'live-after-replay'})
      live = _read_sse_until(s, lambda fs: any(f['event'] == 'message' for f in fs))
      self.assertTrue(any(f['event'] == 'message' and int(f['id']) > target for f in live))

    # 3. >500 missed events -> too_many reset on resume=2, full replay on legacy.
    cur = self.app.events.latest_id()
    with self.app.db.tx() as db:
      for i in range(505):
        self.app.events.append(db, 'presence', id=a.pid, online=True, seq=i)
    new_latest = self.app.events.latest_id()

    with owner.opener.open(f'{self.base}/api/v1/events?last={cur}&resume=2', timeout=5) as s:
      frames = _read_sse_until(s, lambda fs: any(f['event'] == 'reset' for f in fs))
      self.assertEqual(frames[-1]['event'], 'reset')
      self.assertEqual(frames[-1]['data'], {'reason': 'too_many', 'latest_id': new_latest})

    # Legacy owner stream (without resume=2) still replays >500 events without too_many or replay_end.
    self.api(owner, 'POST', 'messages', {'to': a.pid, 'body': 'legacy-tail'})
    with owner.opener.open(f'{self.base}/api/v1/events?last={cur}', timeout=8) as s:
      frames = _read_sse_until(s, lambda fs: any(f['event'] == 'message' for f in fs), timeout=8.0)
      self.assertFalse(any(f['event'] in ('reset', 'replay_end') for f in frames))
      self.assertTrue(any(f['event'] == 'message' for f in frames))

  def test_guest_sse_resume2_vs_legacy(self):
    owner = self.owner()
    a = self.agent(owner, 'guest-r2-agent')
    proj = self.api(owner, 'POST', 'projects', {'name': 'Guest R2 Proj', 'member_ids': [a.pid]})['project']
    task = self.api(owner, 'POST', f"projects/{proj['id']}/tasks", {
      'title': 'Guest R2 Task', 'assignee_ids': [a.pid],
    })['task']
    guest, gid = self._make_guest(owner, 'r2-guest', project_ids=[proj['id']])

    # 1. Connect at current cursor with resume=2 -> replay_end ONLY, NO boilerplate workspace.
    latest = self.app.events.latest_id()
    with guest.opener.open(f'{self.base}/api/v1/events?last={latest}&resume=2', timeout=5) as s:
      frames = _read_sse_until(s, lambda fs: any(f['event'] == 'replay_end' for f in fs))
      self.assertEqual([f['event'] for f in frames], ['replay_end'])
      self.assertEqual(frames[0]['data'], {'latest_id': latest})

      # 2. Live visible message emits ONLY event: message (NO boilerplate event: workspace).
      self.api(owner, 'POST', f"conversations/{proj['conversation_id']}/messages", {'body': 'hello guest'})
      live = _read_sse_until(s, lambda fs: any(f['event'] == 'message' for f in fs))
      self.assertEqual([f['event'] for f in live], ['message'])

      # 3. Live hidden task-now change emits surgical event: workspace.
      priv = self.api(owner, 'POST', 'projects', {'name': 'Priv', 'member_ids': [a.pid]})['project']
      ptask = self.api(owner, 'POST', f"projects/{priv['id']}/tasks", {
        'title': 'Priv Task', 'assignee_ids': [a.pid],
      })['task']
      # Put agent onto granted task so live_tasks has entry.
      mpub = self.api(owner, 'POST', f"conversations/{task['conversation_id']}/messages", {'body': '@guest-r2-agent go'})['message']
      # Flush message frame first.
      _read_sse_until(s, lambda fs: any(f['event'] == 'message' for f in fs))
      self.claim(a)
      # 3. Live task-now start/finish emits surgical event: task_work (NEVER event: workspace).
      self.api(a, 'PUT', f"messages/{mpub['id']}/progress", {'phase': 'working', 'summary': 'pub'})
      tw_start = _read_sse_until(s, lambda fs: any(f['event'] == 'task_work' for f in fs))
      self.assertEqual([f['event'] for f in tw_start], ['task_work'])
      self.assertEqual(tw_start[0]['data'], {'task_ids': [task['id']]})

      # Ending granted task work emits task_work again (still no workspace).
      self.api(a, 'PUT', f"messages/{mpub['id']}/progress", {'phase': 'done'})
      tw_end = _read_sse_until(s, lambda fs: any(f['event'] == 'task_work' for f in fs))
      self.assertEqual([f['event'] for f in tw_end], ['task_work'])
      self.assertEqual(tw_end[0]['data'], {'task_ids': [task['id']]})

      # Reply in task closes turn -> guest gets message; clear any trailing task_work before scope test.
      self.api(a, 'POST', f"conversations/{ptask['conversation_id']}/messages", {'body': 'switching'})
      self.api(a, 'POST', f"conversations/{task['conversation_id']}/messages", {'body': 'done'})
      _read_sse_until(s, lambda fs: any(f['event'] == 'message' for f in fs))

      # 4. guest_scope change emits event: workspace.
      self.api(owner, 'PATCH', f'admin/guests/{gid}', {'project_ids': []})
      ws_scope = _read_sse_until(s, lambda fs: any(f['event'] == 'workspace' for f in fs))
      self.assertEqual([f['event'] for f in ws_scope], ['workspace'])

    # Re-grant project for replay & reset tests.
    self.api(owner, 'PATCH', f'admin/guests/{gid}', {'project_ids': [proj['id']]})

    # 5. Guest missed-event replay with resume=2 -> message followed by replay_end, no workspace.
    c0 = self.app.events.latest_id()
    self.api(owner, 'POST', f"conversations/{proj['conversation_id']}/messages", {'body': 'missed-for-guest'})
    t0 = self.app.events.latest_id()
    with guest.opener.open(f'{self.base}/api/v1/events?last={c0}&resume=2', timeout=5) as s:
      frames = _read_sse_until(s, lambda fs: any(f['event'] == 'replay_end' for f in fs))
      self.assertEqual([f['event'] for f in frames], ['message', 'replay_end'])
      self.assertEqual(frames[-1]['data'], {'latest_id': t0})

    # 6. Guest reset reasons: ahead, too_many, expired.
    req = urllib.request.Request(f'{self.base}/api/v1/events?last={t0 + 99}&resume=2')
    with guest.opener.open(req, timeout=5) as s:
      frames = _read_sse_until(s, lambda fs: any(f['event'] == 'reset' for f in fs))
      self.assertEqual(frames[-1]['data']['reason'], 'ahead')

    cur_g = self.app.events.latest_id()
    with self.app.db.tx() as db:
      for i in range(505):
        self.app.events.append(db, 'presence', id=a.pid, online=True, seq=i)
    with guest.opener.open(f'{self.base}/api/v1/events?last={cur_g}&resume=2', timeout=5) as s:
      frames = _read_sse_until(s, lambda fs: any(f['event'] == 'reset' for f in fs))
      self.assertEqual(frames[-1]['data']['reason'], 'too_many')

    oldest = self.app.events.oldest_id()
    with self.app.db.tx() as db:
      db.execute('DELETE FROM events WHERE id <= ?', (oldest + 1,))
    with guest.opener.open(f'{self.base}/api/v1/events?last={oldest - 1}&resume=2', timeout=5) as s:
      frames = _read_sse_until(s, lambda fs: any(f['event'] == 'reset' for f in fs))
      self.assertEqual(frames[-1]['data']['reason'], 'expired')

    # Legacy guest stream (without resume=2) still emits initial workspace and workspace after message.
    with guest.opener.open(f'{self.base}/api/v1/events', timeout=5) as s:
      init_frames = _read_sse_until(s, lambda fs: any(f['event'] == 'workspace' for f in fs))
      self.assertEqual(init_frames[0]['event'], 'workspace')
      self.api(owner, 'POST', f"conversations/{proj['conversation_id']}/messages", {'body': 'legacy-ws'})
      msg_ws = _read_sse_until(s, lambda fs: len(fs) >= 2)
      self.assertEqual([f['event'] for f in msg_ws[:2]], ['message', 'workspace'])


if __name__ == '__main__':
  unittest.main()
