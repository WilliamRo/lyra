"""Task #259 Batch B: the in-memory event ring, the guest stream filter, session endings and the guest tick."""

import contextlib
import json
import threading
import time
import unittest
from unittest import mock

from lyra_server import web
from lyra_server.events import EventLog
from lyra_server.guest_stream import GuestStream
from test_server import Client, PASSWORD, ServerCase

OLD_TASK_NOW_TYPES = ('presence', 'message', 'message_state', 'message_progress', 'guest_scope', 'project', 'principal')
QUESTION = '```lyra-questions\n{"title": "Pick one", "questions": [{"id": "q1", "type": "choice", "prompt": "Which?", "options": ["A", "B"]}]}\n```'


def old_guest_batch(app, guest, batch, live_tasks, resume2):
  """The guest loop body before Task #259 B (web.py _guest_sse at 7a16c73), minus the session check."""
  updates = [(event['id'], kind, payload) for event in batch for kind, payload in app.guest_event_updates(guest, event)]
  if any(e['type'] in OLD_TASK_NOW_TYPES for e in batch):
    current = app.guest_task_now(guest)
    if current != live_tasks:
      if resume2:
        if not any(kind == 'workspace' for _, kind, _ in updates):
          changed_ids = sorted(tid for tid in (set(live_tasks) | set(current)) if live_tasks.get(tid) != current.get(tid))
          updates.append((batch[-1]['id'], 'task_work', {'task_ids': changed_ids}))
      elif not updates:
        updates.append((batch[-1]['id'], 'workspace', {}))
    live_tasks = current
  return updates, live_tasks


class SignedIn(GuestStream):
  """A stream whose session is always valid, so the comparison is about the event filter alone."""

  def _auth(self, s_seq):
    self.active, self.auth_seq, self.auth_at = True, s_seq, time.monotonic()


class CountingLock:
  """Wraps db.lock and counts acquisitions made by one thread."""

  def __init__(self, inner, thread):
    self.inner, self.thread, self.count = inner, thread, 0

  def _note(self):
    if threading.current_thread() is self.thread:
      self.count += 1

  def acquire(self, *args, **kwargs):
    self._note()
    return self.inner.acquire(*args, **kwargs)

  def release(self):
    return self.inner.release()

  def __enter__(self):
    self._note()
    return self.inner.__enter__()

  def __exit__(self, *exc):
    return self.inner.__exit__(*exc)


class EventRingTests(ServerCase):
  def test_cached_reads_serve_the_ring_and_sql_reads_see_their_own_writes(self):
    log = self.app.events
    top = log.refresh(force=True)
    with self.app.db.tx() as c:
      log.append(c, 'probe', n=1)
    sql = log.since(top)
    self.assertEqual([(e['type'], e['payload']) for e in sql], [('probe', {'n': 1})], 'SQL reads see the write at once')
    self.assertEqual(log.since(top, cached=True), [], 'the ring has not read it yet')
    log.notify()
    self.assertGreater(log.refresh(), top)
    cached = log.since(top, cached=True)
    self.assertEqual(cached, sql)
    cached[0]['payload']['n'] = 99
    self.assertEqual(log.since(top, cached=True)[0]['payload'], {'n': 1}, 'callers get copies')
    self.assertEqual(log.since(top, max_id=sql[0]['id'] + 5, cached=True), sql, 'past the ring top: SQL')

  def test_a_full_ring_moves_its_floor_and_older_cursors_read_sql(self):
    log = EventLog(self.app.db, self.clock, ring_size=3)
    start = log.refresh(force=True)
    with self.app.db.tx() as c:
      for n in range(5):
        log.append(c, 'probe', n=n)
    log.notify()
    log.refresh()
    ids = [e['id'] for e in log.since(start)]
    self.assertEqual(len(ids), 5)
    self.assertEqual([e['id'] for e in log.since(ids[1], cached=True)], ids[2:], 'inside the ring')
    with mock.patch.object(self.app.db, 'all', wraps=self.app.db.all) as sql:
      self.assertEqual([e['id'] for e in log.since(ids[0], cached=True)], ids[1:], 'below the floor: SQL')
      self.assertEqual(sql.call_count, 1)
      log.since(ids[2], cached=True)
      self.assertEqual(sql.call_count, 1, 'a covered cursor reads no SQL')

  def test_wait_reads_memory_and_still_finds_appends_that_never_notify(self):
    log = EventLog(self.app.db, self.clock)
    top = log.refresh(force=True)
    counting = CountingLock(self.app.db.lock, threading.current_thread())
    with mock.patch.object(self.app.db, 'lock', counting):
      started = time.monotonic()
      self.assertFalse(log.wait(top, 0.3))
      self.assertEqual(counting.count, 0, 'a quiet wait takes no database lock')
      self.assertLess(time.monotonic() - started, 1.0)
    with self.app.db.tx() as c:
      log.append(c, 'silent')                   # no notify: found when the wait times out, as before
    time.sleep(1.05)
    started = time.monotonic()
    self.assertTrue(log.wait(top, 1.5))
    self.assertLess(time.monotonic() - started, 0.5, 'a reader that comes back after a second reads again at once')
    top = log.refresh()
    with self.app.db.tx() as c:
      log.append(c, 'loud')
    threading.Timer(0.1, log.notify).start()
    started = time.monotonic()
    self.assertTrue(log.wait(top, 5))
    self.assertLess(time.monotonic() - started, 0.8, 'a notify wakes the reader at once')


class GuestStreamTests(ServerCase):
  admin = '/api/v1/admin/guests'

  def setUp(self):
    self.app.throttle.clear('guest-code-ip:127.0.0.1')
    self.app.throttle.clear('guest-ip:127.0.0.1')

  def guest(self, owner, name, **grants):
    code = self.api(owner, 'POST', 'admin/guests/invites', {'label': name, **grants})['code']
    client = Client(self.base)
    data = self.api(client, 'POST', 'auth/guest/signup', {'code': code, 'username': name, 'password': PASSWORD})
    client.gid = data['user']['principal_id']
    return client

  def principal(self, pid):
    return dict(self.app.db.one('SELECT * FROM principals WHERE id=?', (pid,)))

  def world(self):
    owner = self.owner()
    tag = str(len(self.app.db.all('SELECT id FROM projects')))
    a1, a2, a3 = (self.agent(owner, f'gs{tag}-{n}', modes=('queue', 'jump')) for n in ('one', 'two', 'three'))
    p1 = self.api(owner, 'POST', 'projects', {'name': f'Granted {tag}', 'member_ids': [a1.pid, a2.pid]})['project']
    p2 = self.api(owner, 'POST', 'projects', {'name': f'Private {tag}', 'member_ids': [a3.pid]})['project']
    t1 = self.api(owner, 'POST', f"projects/{p1['id']}/tasks", {'title': 'Shared work', 'assignee_ids': [a1.pid]})['task']
    t2 = self.api(owner, 'POST', f"projects/{p2['id']}/tasks", {'title': 'Hidden work', 'assignee_ids': [a3.pid]})['task']
    t3 = self.api(owner, 'POST', f"projects/{p2['id']}/tasks", {'title': 'One task', 'assignee_ids': [a3.pid]})['task']
    g1 = self.guest(owner, f'gs{tag}-reader', project_ids=[p1['id']])
    g2 = self.guest(owner, f'gs{tag}-tasker', task_ids=[t3['id']])
    g3 = self.guest(owner, f'gs{tag}-empty')
    return owner, (a1, a2, a3), (p1, p2), (t1, t2, t3), (g1, g2, g3)

  def test_old_and_new_guest_loops_send_the_same_frames_for_mixed_streams(self):
    owner, (a1, a2, a3), (p1, p2), (t1, t2, t3), guests = self.world()
    app = self.app
    streams = {}
    for g in guests:
      for resume2 in (False, True):
        row = self.principal(g.gid)
        new = SignedIn(app, row, None, resume2)
        with app.db.lock:
          new.prime(app.events.session_seq)
          live = app.guest_task_now(row)
        streams[(g.gid, resume2)] = [row, new, live]
    cursor = app.events.latest_id()
    compared = {'events': 0, 'frames': 0, 'lock_free': 0, 'task_work': 0}

    def step(label, action):
      nonlocal cursor
      action()
      batch = app.events.since(cursor)
      if not batch:
        return
      cursor = batch[-1]['id']
      compared['events'] += len(batch)
      s_seq = app.events.session_seq
      for key, state in streams.items():
        row, new, live = state
        with app.db.lock:
          want, state[2] = old_guest_batch(app, row, batch, live, key[1])
        counting = CountingLock(app.db.lock, threading.current_thread())
        with mock.patch.object(app.db, 'lock', counting):
          active, got = new.process(batch, s_seq)
        compared['lock_free'] += counting.count == 0
        compared['task_work'] += sum(kind in ('task_work', 'workspace') for _, kind, _ in got)
        self.assertTrue(active)
        self.assertEqual(got, want, (label, key, [e['type'] for e in batch]))
        self.assertEqual(new.live_tasks, state[2], (label, key))
        compared['frames'] += len(got)

    path = lambda cid: f'conversations/{cid}/messages'
    step('owner in the granted project chat', lambda: self.api(owner, 'POST', path(p1['conversation_id']), {'body': '@' + a2.handle + ' hello'}))
    step('owner in a private project chat', lambda: self.api(owner, 'POST', path(p2['conversation_id']), {'body': 'not for guests'}))
    task_msg = {}
    step('owner asks in the shared task chat', lambda: task_msg.setdefault('m', self.api(owner, 'POST', path(t1['conversation_id']), {'body': '@' + a1.handle + ' start'})['message']))
    lease = {}
    step('the task agent claims', lambda: lease.setdefault('c', self.claim(a1)))
    step('and confirms delivery', lambda: self.api(a1, 'POST', f"deliveries/{lease['c']['lease_id']}/delivered"))
    step('progress on that work', lambda: self.api(a1, 'PUT', f"messages/{lease['c']['message']['id']}/progress",
                                                     {'phase': 'working', 'summary': 'Reading', 'bullets': [{'state': 'active', 'text': 'Ran a command'}]}))
    step('presence of the task agent', lambda: self.checkin(a1, ('queue', 'jump'), status={'busy': True}))
    step('presence of an unrelated agent', lambda: self.checkin(a3, ('queue', 'jump'), status={'busy': True}))
    step('progress outside every guest scope', lambda: self.api(owner, 'POST', 'messages', {'to': a3.pid, 'body': 'side job'}))
    side = {}
    step('the unrelated agent claims', lambda: side.setdefault('c', self.claim(a3)))
    step('and works', lambda: (self.api(a3, 'POST', f"deliveries/{side['c']['lease_id']}/delivered"),
                               self.api(a3, 'PUT', f"messages/{side['c']['message']['id']}/progress", {'phase': 'working', 'summary': 'Private'})))
    shared = {}
    step('an agent reply in the granted chat', lambda: shared.setdefault('m', self.api(a2, 'POST', path(p1['conversation_id']), {'body': 'reply ' + QUESTION})['message']))
    step('a reaction there', lambda: self.api(owner, 'PUT', f"messages/{shared['m']['id']}/reactions/x", {}))
    step('a pin there', lambda: self.api(owner, 'PUT', f"conversations/{p1['conversation_id']}/pins/{shared['m']['id']}", {}))
    step('a comment thread there', lambda: self.api(owner, 'POST', f"messages/{shared['m']['id']}/comments",
                                                      {'quote_text': 'reply', 'anchor_kind': 'body', 'body': 'Check this'}))
    step('a shared task history entry', lambda: self.api(a1, 'POST', f"tasks/{t1['id']}/history", {'summary': 'Shared note'}))
    step('an internal task history entry', lambda: self.api(a1, 'POST', f"tasks/{t1['id']}/history", {'summary': 'Internal note', 'visibility': 'internal'}))
    step('a hidden task history entry', lambda: self.api(a3, 'POST', f"tasks/{t2['id']}/history", {'summary': 'Hidden note'}))
    step('a new task in the granted project', lambda: self.api(owner, 'POST', f"projects/{p1['id']}/tasks", {'title': 'Fresh', 'assignee_ids': [a2.pid]}))
    step('a guest favorite', lambda: self.api(guests[0], 'POST', 'favorites', {'item_type': 'project', 'item_id': p1['id']}))
    step('the empty guest gets the private project', lambda: self.api(owner, 'PATCH', f'admin/guests/{guests[2].gid}', {'project_ids': [p2['id']]}))
    step('owner writes there now', lambda: self.api(owner, 'POST', path(p2['conversation_id']), {'body': 'now visible to one guest'}))
    step('owner DM to the task agent', lambda: self.api(owner, 'POST', 'messages', {'to': a1.pid, 'body': 'urgent', 'mode': 'jump'}))
    dm = {}
    step('the task agent leaves for that private DM', lambda: dm.setdefault('c', self.claim(a1)))
    step('and works there', lambda: (self.api(a1, 'POST', f"deliveries/{dm['c']['lease_id']}/delivered"),
                                     self.api(a1, 'PUT', f"messages/{dm['c']['message']['id']}/progress", {'phase': 'working', 'summary': 'Private'})))
    step('an agent profile change', lambda: self.api(owner, 'PATCH', f'admin/principals/{a2.pid}', {'display_name': 'Renamed two'}))
    step('the grant is taken back', lambda: self.api(owner, 'PATCH', f'admin/guests/{guests[2].gid}', {'project_ids': []}))
    step('an agent is revoked', lambda: self.api(owner, 'POST', f'admin/principals/{a3.pid}/revoke', {}))
    self.assertGreater(compared['events'], 25)
    self.assertGreater(compared['frames'], 10)
    self.assertGreater(compared['lock_free'], 20, compared)     # batches a guest stream decided without the lock
    self.assertGreaterEqual(compared['task_work'], 4, compared)  # live work entered and then left a guest task

  def test_events_outside_a_guest_scope_take_no_database_lock(self):
    owner, (a1, a2, a3), (p1, p2), (t1, t2, t3), (g1, g2, g3) = self.world()
    app = self.app
    stream = SignedIn(app, self.principal(g1.gid), None, True)
    with app.db.lock:
      stream.prime(app.events.session_seq)
    cursor = app.events.latest_id()
    self.api(owner, 'POST', f"conversations/{p2['conversation_id']}/messages", {'body': 'private chat'})
    self.api(owner, 'POST', 'messages', {'to': a3.pid, 'body': 'private DM'})
    claim = self.claim(a3)
    self.api(a3, 'POST', f"deliveries/{claim['lease_id']}/delivered")
    self.api(a3, 'PUT', f"messages/{claim['message']['id']}/progress", {'phase': 'working', 'summary': 'Private'})
    self.checkin(a3, ('queue', 'jump'), status={'busy': True})
    self.api(a3, 'POST', f"tasks/{t2['id']}/history", {'summary': 'Hidden note'})
    batch = app.events.since(cursor)
    self.assertGreaterEqual(len(batch), 6)
    self.assertTrue({'message', 'message_state', 'message_progress', 'presence', 'project'} <= {e['type'] for e in batch})
    out_of_scope = [e for e in batch if e['type'] != 'project']    # a project event can change scope: always checked
    counting = CountingLock(app.db.lock, threading.current_thread())
    with mock.patch.object(app.db, 'lock', counting):
      self.assertEqual(stream.process(out_of_scope, app.events.session_seq), (True, []))
      self.assertEqual(counting.count, 0, [e['type'] for e in out_of_scope])
      # The same stream does take the lock for an event in its scope.
      cursor = app.events.latest_id()
      self.api(owner, 'POST', f"conversations/{p1['conversation_id']}/messages", {'body': 'for the guest'})
      active, updates = stream.process(app.events.since(cursor), app.events.session_seq)
      self.assertEqual([kind for _, kind, _ in updates], ['message'])
      self.assertGreater(counting.count, 0)

  def test_a_quiet_stream_still_rereads_its_session_every_30_seconds(self):
    owner = self.owner()
    guest = self.guest(owner, 'quiet-expiry')
    token = next(c.value for c in guest.jar if c.name == 'lyra_session')
    stream = GuestStream(self.app, self.principal(guest.gid), token, True)
    with self.app.db.lock:
      stream.prime(self.app.events.session_seq)
    self.assertTrue(stream.active)
    with self.app.db.tx() as c:
      c.execute('UPDATE web_sessions SET expires_at=0 WHERE user_id=(SELECT id FROM users WHERE principal_id=?)', (guest.gid,))
    self.assertEqual(stream.process([], self.app.events.session_seq), (True, []), 'not due yet: no lock, no read')
    stream.auth_at -= 31
    self.assertEqual(stream.process([], self.app.events.session_seq), (False, []))

  def test_every_session_ending_signs_an_open_guest_stream_out_within_a_second(self):
    owner = self.owner()
    project = self.api(owner, 'POST', 'projects', {'name': 'Session ends'})['project']

    def ends(label, end):
      guest = self.guest(owner, f'end-{label}', project_ids=[project['id']])
      with guest.opener.open(self.base + '/api/v1/events?resume=2', timeout=10) as stream:
        self.assertEqual(stream.readline(), b'retry: 3000\n')
        time.sleep(0.3)                           # the stream is now waiting
        end(guest)
        started = time.monotonic()
        for line in stream:
          if line.startswith(b'event: signed-out'):
            break
        elapsed = time.monotonic() - started
      self.assertLess(elapsed, 1.0, label)

    ends('logout', lambda g: g.call('POST', '/api/v1/auth/logout'))
    ends('disable', lambda g: self.api(owner, 'DELETE', f'admin/guests/{g.gid}'))

    def recover(g):
      code = self.api(owner, 'POST', f'admin/guests/{g.gid}/reset', {})['code']
      self.api(Client(self.base), 'POST', 'auth/guest/reset', {'code': code, 'password': PASSWORD + '-new'})
    ends('recovery', recover)
    ends('password', lambda g: self.app.reset_password(self.principal(g.gid)['handle'], PASSWORD + '-two'))

  def test_a_quiet_guest_stream_ticks_every_25_seconds_without_the_lock(self):
    self.assertEqual(web.GUEST_TICK_SEC, 25)
    ctx, handler = mock.Mock(), mock.Mock()
    lock = ctx.app.db.lock = threading.Lock()
    ctx.app.db.read.return_value = contextlib.nullcontext()   # Task #329: reads use a snapshot, not db.lock
    ctx.principal = {'id': 7, 'kind': 'guest'}
    ctx.app.db.all.return_value = []
    ctx.app.events.latest_id.return_value = 0
    ctx.app.events.since.return_value = []
    ctx.app.guest_task_now.return_value = {}
    ctx.app.user_for_cookie.return_value = {'id': 1}
    ctx.app.now.return_value = 1.0
    ctx.app.events.wait.return_value = False
    handler.headers = {}
    ctx.query.return_value = {}
    handler.server.stopping = False
    ticks = []

    def write(data):
      self.assertFalse(lock.locked())
      if data.startswith(b'event: tick'):
        ticks.append(data)
        if len(ticks) == 3:
          handler.server.stopping = True

    handler.wfile.write.side_effect = write
    web.Handler._guest_sse(handler, ctx)
    self.assertEqual(len(ticks), 3)
    # Task #329 N2: each wait lasts what is left of the 25 s since the last write.
    self.assertTrue(all(24 < c.args[1] <= 25 for c in ctx.app.events.wait.call_args_list),
                    [c.args[1] for c in ctx.app.events.wait.call_args_list])
    ctx.app.user_for_cookie.assert_called_once_with(ctx.cookie(), touch=False)


if __name__ == '__main__':
  unittest.main()
