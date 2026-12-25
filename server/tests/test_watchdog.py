"""Task #260 Layer 3: the opt-in stall watchdog, the Lyra system principal and the legacy-host fallback."""
import json
import re
import sys
import unittest
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
  sys.path.insert(0, str(TESTS_DIR))

from test_server import Client, PASSWORD, ServerCase  # noqa: E402
from lyra_server.watchdog import IDLE_CHOICES  # noqa: E402

FIELDS = ('watchdog_enabled', 'watchdog_idle_sec', 'watchdog_nudges', 'watchdog_last_nudge_at', 'watchdog_tripped_at',
          'watchdog_dismissed_at')
CARD = '```lyra-questions\n' + json.dumps({'title': 'Pick', 'questions': [{'label': 'Which split?'}]}) + '\n```'


def watchdog_keys(obj, path=''):
  """Every dict key that starts with 'watchdog' anywhere in a JSON-like value (message text does not count)."""
  found = []
  if isinstance(obj, dict):
    for k, v in obj.items():
      if isinstance(k, str) and k.startswith('watchdog'):
        found.append(path + '/' + k)
      found.extend(watchdog_keys(v, path + '/' + str(k)))
  elif isinstance(obj, list):
    for i, v in enumerate(obj):
      found.extend(watchdog_keys(v, f'{path}[{i}]'))
  return found


class WatchdogBase(ServerCase):
  guests = '/api/v1/admin/guests'

  def setUp(self):
    self.app.throttle.clear('ip:127.0.0.1')
    self.o = self.owner()
    cls = type(self)
    if not hasattr(cls, 'pm'):
      cls.pm, cls.dev, cls.lead, cls.consul, cls.senator, cls.outsider = (
        self.agent(self.o, 'wd' + h) for h in ('pm', 'dev', 'lead', 'consul', 'senator', 'outsider'))
      for existing in self.api(self.o, 'GET', 'senate')['consuls']:
        if existing['id'] != cls.consul.pid:
          self.api(self.o, 'DELETE', f"senate/consuls/{existing['id']}")
      self.api(self.o, 'POST', 'senate/consuls', {'principal_id': cls.consul.pid})
      self.api(self.o, 'POST', 'senate/senators', {'principal_id': cls.senator.pid})
    self.settings.watchdog_tick_sec = 0                       # every call to sweep_watchdog looks
    self.project = self.api(self.o, 'POST', 'projects', {
      'name': f'Watch {self._testMethodName}', 'pm_principal_id': self.pm.pid,
      'member_ids': [self.pm.pid, self.dev.pid, self.lead.pid, self.consul.pid, self.senator.pid]})['project']
    self.pid = self.project['id']

  def tearDown(self):
    with self.app.db.tx() as c:
      c.execute('UPDATE tasks SET watchdog_enabled=0')
    self.app._init_watchdog()

  # --- fixtures ------------------------------------------------------------------------------------------------

  def make_task(self, status='in_progress', idle=600, enabled=True, active='dev', assignees=None, **extra):
    people = {'dev': self.dev, 'lead': self.lead, 'consul': self.consul, 'pm': self.pm, 'senator': self.senator}
    ids = [people[n].pid for n in (assignees or ('dev', 'lead', 'consul'))]
    body = {'title': 'Watched', 'status': status, 'assignee_ids': ids, 'leader_principal_id': self.lead.pid, **extra}
    if active:
      body['active_worker_id'] = people[active].pid
    if enabled:
      body.update(watchdog_enabled=True, watchdog_idle_sec=idle)
    task = self.api(self.o, 'POST', f'projects/{self.pid}/tasks', body)['task']
    self.tid, self.chat = task['id'], task['conversation_id']
    self.owner_says('@wddev please start')
    return task

  def owner_says(self, body):
    return self.api(self.o, 'POST', f'conversations/{self.chat}/messages', {'body': body})['message']

  def agent_says(self, who, body):
    return self.api(who, 'POST', f'conversations/{self.chat}/messages', {'body': body})['message']

  def row(self, tid=None):
    return self.app.db.one('SELECT * FROM tasks WHERE id=?', (tid or self.tid,))

  def state(self):
    r = self.row()
    return {k: r[k] for k in FIELDS}

  def lyra_messages(self):
    return self.app.db.all("SELECT m.id, m.body, m.created_at FROM messages m JOIN principals p ON p.id=m.sender_id "
                           "WHERE m.conversation_id=? AND p.kind='system' ORDER BY m.id", (self.chat,))

  def tick(self, seconds):
    self.clock.advance(seconds)
    return self.app.sweep_watchdog()

  def mentioned(self, body):
    return sorted(re.findall(r'@([a-z0-9_-]+)', body))

  def seat(self, kind):
    return {'dev': self.dev, 'lead': self.lead, 'consul': self.consul}[kind]


# =============================================================================================================
class PermissionAndVisibilityTests(WatchdogBase):
  def test_only_owner_consul_and_pm_can_change_it(self):
    task = self.make_task(enabled=False)
    path = f'tasks/{self.tid}'
    for who in (self.o, self.consul, self.pm):
      out = self.api(who, 'PATCH', path, {'watchdog_enabled': True, 'watchdog_idle_sec': 1800})['task']
      self.assertEqual(out['watchdog']['enabled'], True)
      self.assertEqual(out['watchdog']['idle_sec'], 1800)
      self.api(self.o, 'PATCH', path, {'watchdog_enabled': False})
    for who in (self.dev, self.lead, self.senator):                      # assignees and senators may edit the task, not this
      res = self.api(who, 'PATCH', path, {'watchdog_enabled': True}, expected=403)
      self.assertEqual(res['error'], 'watchdog_forbidden')
      self.api(who, 'PATCH', path, {'watchdog_idle_sec': 600}, expected=403)
    self.api(self.outsider, 'PATCH', path, {'watchdog_enabled': True}, expected=403)
    self.assertEqual(self.api(self.dev, 'PATCH', path, {'title': 'A fine edit'})['task']['title'], 'A fine edit')
    self.assertEqual(self.row()['watchdog_enabled'], 0)
    self.assertEqual(task['id'], self.tid)

  def test_only_the_two_settings_can_be_set_and_the_state_cannot_be_forged(self):
    self.make_task(enabled=False)
    for who in (self.o, self.pm):
      for forged in ({'watchdog_nudges': 5}, {'watchdog_tripped_at': 1.0}, {'watchdog_dismissed_at': 1.0},
                     {'watchdog_last_nudge_at': 1.0}, {'watchdog_mystery': True}):
        res = self.api(who, 'PATCH', f'tasks/{self.tid}', forged, expected=422)
        self.assertEqual(res['error'], 'bad_watchdog', forged)
    self.assertEqual(self.api(self.o, 'PATCH', f'projects/{self.pid}', {'watchdog_enabled': True}, expected=422)['error'],
                     'bad_watchdog')
    self.assertEqual(self.api(self.dev, 'PATCH', f'tasks/{self.tid}', {'watchdog_nudges': 5}, expected=403)['error'],
                     'watchdog_forbidden')                              # no hint about which fields exist
    self.assertEqual(self.state()['watchdog_nudges'], 0)

  def test_creating_a_task_needs_the_same_right_to_set_it(self):
    res = self.api(self.senator, 'POST', f'projects/{self.pid}/tasks',
                   {'title': 'Sneaky', 'assignee_ids': [self.dev.pid], 'watchdog_enabled': True}, expected=403)
    self.assertEqual(res['error'], 'watchdog_forbidden')
    ok = self.api(self.pm, 'POST', f'projects/{self.pid}/tasks',
                  {'title': 'Fine', 'assignee_ids': [self.dev.pid], 'watchdog_enabled': True})['task']
    self.assertTrue(ok['watchdog']['enabled'])

  def test_values_are_validated(self):
    self.make_task(enabled=False)
    for bad in ({'watchdog_idle_sec': 100}, {'watchdog_idle_sec': '900'}, {'watchdog_idle_sec': True},
                {'watchdog_enabled': 'yes'}, {'watchdog_enabled': 2}, {'watchdog_enabled': None}):
      res = self.api(self.o, 'PATCH', f'tasks/{self.tid}', bad, expected=422)
      self.assertEqual(res['error'], 'bad_watchdog', bad)
    for ok in IDLE_CHOICES:
      self.assertEqual(self.api(self.o, 'PATCH', f'tasks/{self.tid}', {'watchdog_idle_sec': ok})['task']['watchdog']['idle_sec'], ok)

  def test_project_default_has_the_same_gate_and_new_tasks_inherit_it(self):
    path = f'projects/{self.pid}'
    for who in (self.senator, self.dev):
      self.api(who, 'PATCH', path, {'watchdog_default': True}, expected=403)
    self.api(self.o, 'PATCH', path, {'watchdog_default': 'yes'}, expected=422)
    for who in (self.pm, self.consul, self.o):
      self.assertTrue(self.api(who, 'PATCH', path, {'watchdog_default': True})['project']['watchdog_default'])
      self.api(self.o, 'PATCH', path, {'watchdog_default': False})
    self.api(self.o, 'PATCH', path, {'watchdog_default': True})
    inherited = self.api(self.senator, 'POST', f'projects/{self.pid}/tasks',
                         {'title': 'Inherits', 'assignee_ids': [self.dev.pid]})['task']
    self.assertEqual(self.row(inherited['id'])['watchdog_enabled'], 1)
    self.assertEqual(self.row(inherited['id'])['watchdog_idle_sec'], 900)
    off = self.api(self.pm, 'POST', f'projects/{self.pid}/tasks',
                   {'title': 'Opts out', 'assignee_ids': [self.dev.pid], 'watchdog_enabled': False})['task']
    self.assertEqual(self.row(off['id'])['watchdog_enabled'], 0)
    new_project = self.api(self.o, 'POST', 'projects', {'name': 'Starts on', 'pm_principal_id': self.pm.pid,
                                                        'watchdog_default': True})['project']
    self.assertTrue(new_project['watchdog_default'])
    self.api(self.dev, 'POST', 'projects', {'name': 'Sneaky project', 'watchdog_default': True}, expected=403)

  def test_who_sees_the_watchdog_in_a_project_view(self):
    self.make_task()
    def task_in(view):
      return next(t for p in view['projects'] for t in p['tasks'] if t['id'] == self.tid)
    for who in (self.o, self.pm, self.consul):
      shown = task_in(self.api(who, 'GET', 'projects'))
      self.assertEqual(shown['watchdog']['state'], 'armed')
      self.assertFalse(any(k in shown for k in FIELDS))                 # the raw columns never travel
    for who in (self.dev, self.lead, self.senator):
      shown = task_in(self.api(who, 'GET', 'projects'))
      self.assertNotIn('watchdog', shown)
      self.assertFalse(any(k in shown for k in FIELDS))
      self.assertNotIn('watchdog_default', next(p for p in self.api(who, 'GET', 'projects')['projects'] if p['id'] == self.pid))
    board = self.api(self.o, 'GET', 'board')
    self.assertEqual(task_in(board)['watchdog']['enabled'], True)

  def test_compact_board_and_bootstrap_carry_it_for_those_who_see_it(self):
    # The board reads compact snapshots. Without the view there, its strip row and Needs-you card have nothing to show.
    self.make_task()
    def compact_task(who, path):
      view = self.api(who, 'GET', path)
      view = view.get('board', view)
      return next(t for p in view['projects'] if p['id'] == self.pid for t in p['tasks'] if t['id'] == self.tid)
    for path in ('board?compact=1', 'bootstrap?compact=1'):
      shown = compact_task(self.o, path)
      self.assertEqual(shown['watchdog']['state'], 'armed', path)
      self.assertEqual(shown['watchdog']['idle_sec'], 600, path)
      self.assertFalse(any(k in shown for k in FIELDS), path)
    # Agents read projects, not the browser board; guests are covered with the compact paths below.

  def test_guests_never_see_it_in_rest_or_events(self):
    self.make_task()
    st, code = self.o.call('POST', self.guests + '/invites', {'label': 'Reader', 'task_ids': [self.tid]})
    self.assertEqual(st, 200, code)
    guest = Client(self.base)
    st, data = guest.call('POST', '/api/v1/auth/guest/signup', {
      'code': code['code'], 'username': 'wdguest', 'password': PASSWORD, 'remember': True})
    self.assertEqual(st, 200, data)
    gp = self.app.db.one('SELECT * FROM principals WHERE id=?', (data['user']['principal_id'],))
    self.tick(601)                                                       # a nudge lands in the chat the guest can read
    self.assertEqual(len(self.lyra_messages()), 1)
    for path in ('/api/v1/projects', f'/api/v1/projects/{self.pid}', '/api/v1/board', '/api/v1/board?compact=1',
                 '/api/v1/bootstrap?compact=1'):
      st, body = guest.call('GET', path)
      if st == 200:
        self.assertEqual(watchdog_keys(body), [], path)
    seen = []
    for event in self.app.events.since(0, limit=5000):
      seen.extend(self.app.guest_event_updates(gp, event))
    self.assertTrue(seen)
    self.assertEqual(watchdog_keys(seen), [])
    st, history = guest.call('GET', f'/api/v1/conversations/{self.chat}/messages')
    self.assertEqual(st, 200, history)
    senders = {m['sender']['kind'] for m in history['messages']}
    self.assertIn('system', senders)                                     # the notice itself is readable
    self.assertEqual(watchdog_keys(history), [])


# =============================================================================================================
class EscalationTests(WatchdogBase):
  def test_quiet_time_idle_threshold_then_one_nudge_citing_the_last_message_and_waking_the_worker(self):
    self.make_task(idle=600)
    last = self.owner_says('what is the status?')
    self.assertFalse(self.tick(599))
    self.assertEqual(self.lyra_messages(), [])
    self.assertTrue(self.tick(2))
    [nudge] = self.lyra_messages()
    self.assertIn(f'#{last["id"]}', nudge['body'])
    self.assertEqual(self.mentioned(nudge['body']), ['wddev'])           # the active worker
    self.assertIn('not an instruction from the Owner', nudge['body'])
    row = self.row()
    self.assertEqual((row['watchdog_nudges'], row['watchdog_last_nudge_at']), (1, self.clock()))
    delivery = self.app.db.one('SELECT recipient_id, state FROM message_deliveries WHERE message_id=?', (nudge['id'],))
    self.assertEqual((delivery['recipient_id'], delivery['state']), (self.dev.pid, 'waiting'))
    self.assertFalse(self.tick(1))                                       # cooldown: nothing more yet
    self.assertEqual(len(self.lyra_messages()), 1)

  def test_second_nudge_goes_to_the_consuls_and_the_third_interval_trips_the_fuse(self):
    self.make_task(idle=600)
    self.tick(601)
    self.assertEqual(self.state()['watchdog_nudges'], 1)
    self.assertFalse(self.tick(599))
    self.assertTrue(self.tick(2))
    first, second = self.lyra_messages()
    self.assertEqual(self.mentioned(second['body']), ['wdconsul'])
    self.assertIn('last automatic nudge', second['body'])
    self.assertEqual(self.state()['watchdog_nudges'], 2)
    self.assertFalse(self.tick(599))
    self.assertTrue(self.tick(2))                                        # the third interval: the fuse
    self.assertEqual(len(self.lyra_messages()), 2)                       # and no message
    st = self.state()
    self.assertEqual((st['watchdog_nudges'], st['watchdog_tripped_at']), (2, self.clock()))
    for _ in range(4):
      self.assertFalse(self.tick(3000))                                  # a tripped fuse stays quiet for ever
    self.assertEqual(len(self.lyra_messages()), 2)
    shown = next(t for p in self.api(self.o, 'GET', 'board')['projects'] for t in p['tasks'] if t['id'] == self.tid)
    self.assertEqual((shown['watchdog']['state'], shown['watchdog']['needs_you']), ('tripped', True))

  def test_target_falls_back_from_worker_to_leader_to_pm_to_consuls(self):
    cases = [('dev', 'wddev'), ('lead', 'wdlead'), ('pm', 'wdpm'), ('consul', 'wdconsul')]
    revoke = []
    for _name, handle in cases:
      self.make_task(idle=600, assignees=('dev', 'lead', 'consul'))
      for pid in revoke:
        with self.app.db.tx() as c:
          c.execute("UPDATE principals SET status='revoked' WHERE id=?", (pid,))
      self.tick(601)
      [nudge] = self.lyra_messages()
      self.assertEqual(self.mentioned(nudge['body']), [handle])
      revoke.append({'wddev': self.dev, 'wdlead': self.lead, 'wdpm': self.pm}.get(handle, self.consul).pid)
      with self.app.db.tx() as c:                                         # tidy: later tasks need these admitted again
        c.execute('UPDATE tasks SET watchdog_enabled=0 WHERE id=?', (self.tid,))
    with self.app.db.tx() as c:
      c.execute("UPDATE principals SET status='admitted' WHERE handle IN ('wddev','wdlead','wdpm','wdconsul')")

  def test_nobody_reachable_goes_straight_to_the_owner_without_posting(self):
    self.make_task(idle=600)
    with self.app.db.tx() as c:
      c.execute("UPDATE principals SET status='revoked' WHERE handle IN ('wddev','wdlead','wdpm','wdconsul')")
    try:
      self.assertTrue(self.tick(601))
      self.assertEqual(self.lyra_messages(), [])
      self.assertIsNotNone(self.state()['watchdog_tripped_at'])
    finally:
      with self.app.db.tx() as c:
        c.execute("UPDATE principals SET status='admitted' WHERE handle IN ('wddev','wdlead','wdpm','wdconsul')")

  def test_lyra_s_own_message_is_not_activity(self):
    self.make_task(idle=600)
    self.tick(601)
    self.assertEqual(self.state()['watchdog_nudges'], 1)
    self.tick(10)                                                        # the nudge landed 10 s ago: still counted
    self.assertEqual(self.state()['watchdog_nudges'], 1)
    self.tick(600)
    self.assertEqual(self.state()['watchdog_nudges'], 2)                 # it did not reset itself


class PredicateTests(WatchdogBase):
  def nudged(self):
    return len(self.lyra_messages())

  def test_only_in_progress_and_in_review_tasks_are_watched(self):
    for status in ('open', 'planning', 'blocked', 'done', 'cancelled'):
      self.make_task(status=status)
      self.assertFalse(self.tick(5000), status)
      self.assertEqual(self.nudged(), 0, status)
    self.make_task(status='in_review')
    self.assertTrue(self.tick(5000))
    self.assertEqual(self.nudged(), 1)

  def test_off_by_default_and_when_switched_off(self):
    self.make_task(enabled=False)
    self.assertFalse(self.tick(5000))
    self.assertEqual(self.nudged(), 0)
    self.api(self.o, 'PATCH', f'tasks/{self.tid}', {'watchdog_enabled': True})
    self.assertTrue(self.tick(5000))
    self.api(self.o, 'PATCH', f'tasks/{self.tid}', {'watchdog_enabled': False})
    self.assertEqual(self.state()['watchdog_nudges'], 0)
    self.tick(100000)
    self.assertEqual(self.nudged(), 1)

  def test_an_open_owner_question_card_in_the_chat_suppresses_it(self):
    self.make_task(idle=600)
    card = self.agent_says(self.dev, 'Need a decision.\n' + CARD)
    self.assertFalse(self.tick(5000))
    self.assertEqual(self.nudged(), 0)
    self.api(self.o, 'POST', f"messages/{card['id']}/reply", {'body': '**Answers: Pick**\n- **Which split?** a'})
    self.assertTrue(self.tick(5000))                                     # answered: the chat is quiet and unattended again
    self.assertEqual(self.nudged(), 1)

  def test_an_agent_at_work_with_fresh_progress_suppresses_it(self):
    self.make_task(idle=600)
    turn = self.owner_says('@wddev go')
    self.clock.advance(590)
    self.api(self.dev, 'PUT', f"messages/{turn['id']}/progress", {'phase': 'working', 'summary': 'Reading the diff'})
    self.assertFalse(self.tick(30))                                      # fresh progress: at work, and activity just happened
    self.assertEqual(self.nudged(), 0)
    self.assertTrue(self.tick(595))                                      # the row stopped updating long ago: no longer work
    self.assertEqual(self.nudged(), 1)

  def test_a_message_queued_for_an_online_working_agent_is_not_a_stall_but_offline_or_idle_is(self):
    self.make_task(idle=600)
    self.clock.advance(595)
    self.checkin(self.dev, status={'busy': True})                       # online and busy right now
    self.assertFalse(self.tick(10))
    self.assertEqual(self.nudged(), 0)
    self.clock.advance(100)                                              # check-in lapsed: offline, same queued message
    self.assertTrue(self.app.sweep_watchdog())
    self.assertEqual(self.nudged(), 1)
    self.make_task(idle=600)
    self.clock.advance(599)
    self.checkin(self.dev, status={'busy': False})                       # online but idle with the message stuck
    self.assertTrue(self.tick(2))
    self.assertEqual(self.nudged(), 1)

  def test_a_message_from_anyone_but_lyra_a_task_edit_or_a_history_note_counts_as_activity(self):
    self.make_task(idle=600)
    self.clock.advance(590)
    self.agent_says(self.lead, 'Still thinking about the migration.')
    self.assertFalse(self.tick(20))
    self.api(self.o, 'PATCH', f'tasks/{self.tid}', {'title': 'Renamed'})
    self.assertFalse(self.tick(590))
    self.api(self.dev, 'POST', f'tasks/{self.tid}/history', {'summary': 'Built the first half'})
    self.assertFalse(self.tick(590))
    self.assertEqual(self.nudged(), 0)
    self.assertTrue(self.tick(20))
    self.assertEqual(self.nudged(), 1)

  def test_the_cooldown_is_a_full_interval_since_the_last_nudge(self):
    self.make_task(idle=1800)
    self.tick(1801)
    self.assertFalse(self.tick(1799))
    self.assertEqual(self.nudged(), 1)
    self.assertTrue(self.tick(2))
    self.assertEqual(self.nudged(), 2)


class ResetAndDismissTests(WatchdogBase):
  def nudge_twice(self):
    self.make_task(idle=600)
    self.tick(601)
    self.tick(601)
    self.assertEqual(self.state()['watchdog_nudges'], 2)

  def assert_clean(self):
    st = self.state()
    self.assertEqual((st['watchdog_nudges'], st['watchdog_last_nudge_at'], st['watchdog_tripped_at'],
                      st['watchdog_dismissed_at']), (0, None, None, None))

  def test_a_new_message_resets_the_count_and_the_next_stall_starts_again_at_one(self):
    self.nudge_twice()
    self.agent_says(self.dev, 'Back, working on it.')
    self.assertTrue(self.tick(5))
    self.assert_clean()
    self.tick(601)
    self.assertEqual(self.state()['watchdog_nudges'], 1)
    self.assertEqual(self.mentioned(self.lyra_messages()[-1]['body']), ['wddev'])   # worker again, not the consuls

  def test_progress_on_the_nudge_resets_it(self):
    self.make_task(idle=600)
    self.tick(601)
    [nudge] = self.lyra_messages()
    self.api(self.dev, 'PUT', f"messages/{nudge['id']}/progress", {'phase': 'working', 'summary': 'On it'})
    self.assertTrue(self.tick(5))
    self.assert_clean()

  def test_a_status_change_a_task_edit_or_switching_it_off_resets(self):
    for change in ({'status': 'in_review'}, {'status': 'blocked'}, {'title': 'Edited after the nudge'},
                   {'watchdog_enabled': False}, {'watchdog_idle_sec': 1800}):
      self.make_task(idle=600)
      self.tick(601)
      self.assertEqual(self.state()['watchdog_nudges'], 1)
      self.api(self.o, 'PATCH', f'tasks/{self.tid}', change)
      self.tick(1)
      self.assert_clean()
      with self.app.db.tx() as c:
        c.execute('UPDATE tasks SET watchdog_enabled=0 WHERE id=?', (self.tid,))

  def test_a_tripped_fuse_clears_on_real_activity(self):
    self.nudge_twice()
    self.tick(601)
    self.assertIsNotNone(self.state()['watchdog_tripped_at'])
    self.agent_says(self.consul, 'Taking a look now.')
    self.assertTrue(self.tick(5))
    self.assert_clean()

  def test_dismiss_hides_the_card_but_keeps_the_fuse_until_real_activity(self):
    self.nudge_twice()
    self.tick(601)
    path = f'tasks/{self.tid}/watchdog/dismiss'
    for who in (self.dev, self.senator, self.outsider):
      self.api(who, 'POST', path, {}, expected=403)
    shown = self.api(self.o, 'POST', path, {})
    self.assertEqual((shown['dismissed'], shown['watchdog']['state'], shown['watchdog']['needs_you']), (True, 'tripped', False))
    self.assertIsNotNone(self.state()['watchdog_dismissed_at'])
    for _ in range(3):
      self.assertFalse(self.tick(5000))                                  # an abandoned task never loops back into nudging
    self.assertEqual(len(self.lyra_messages()), 2)
    self.agent_says(self.dev, 'Actually, I am back.')
    self.tick(5)
    self.assert_clean()
    self.tick(601)
    self.assertEqual(self.state()['watchdog_nudges'], 1)                 # and it can trip again, visibly, later

  def test_dismiss_needs_a_tripped_fuse_and_the_right(self):
    self.make_task(idle=600)
    self.api(self.o, 'POST', f'tasks/{self.tid}/watchdog/dismiss', {}, expected=409)
    self.api(self.o, 'POST', 'tasks/999999/watchdog/dismiss', {}, expected=404)
    self.api(self.consul, 'POST', f'tasks/{self.tid}/watchdog/dismiss', {}, expected=409)
    self.api(self.pm, 'POST', f'tasks/{self.tid}/watchdog/dismiss', {}, expected=409)


class PersistenceAndCostTests(WatchdogBase):
  def test_a_restart_loses_nothing(self):
    self.make_task(idle=600)
    self.tick(601)
    saved = self.state()
    self.app._init_watchdog()                                            # what a restart does: reload from the database
    self.app._watchdog_next = 0.0
    self.assertTrue(self.app._watchdog_armed)
    self.assertEqual(self.state(), saved)
    self.assertFalse(self.tick(100))                                     # still inside the cooldown
    self.assertTrue(self.tick(501))
    self.assertEqual(self.state()['watchdog_nudges'], 2)                 # continues with nudge two, not one again
    self.app._init_watchdog()
    self.tick(601)
    self.assertIsNotNone(self.state()['watchdog_tripped_at'])
    saved = self.state()
    self.app._init_watchdog()
    self.assertEqual(self.state(), saved)
    self.assertFalse(self.tick(100000))                                  # a tripped fuse survives a restart too

  def test_no_sql_at_all_while_no_task_has_it_on(self):
    self.make_task(enabled=False)
    with self.app.db.tx() as c:
      c.execute('UPDATE tasks SET watchdog_enabled=0')
    self.app._init_watchdog()
    self.assertFalse(self.app._watchdog_armed)
    statements = []
    self.app.db.set_trace_callback(statements.append)
    try:
      for _ in range(5):
        self.assertFalse(self.tick(120))
    finally:
      self.app.db.set_trace_callback(None)
    self.assertEqual(statements, [])
    self.api(self.o, 'PATCH', f'tasks/{self.tid}', {'watchdog_enabled': True})
    self.assertTrue(self.app._watchdog_armed)                            # switching one on arms it

  def test_it_disarms_itself_when_the_last_task_is_switched_off(self):
    self.make_task()
    self.api(self.o, 'PATCH', f'tasks/{self.tid}', {'watchdog_enabled': False})
    self.tick(1)                                                         # one look finds nothing and stops looking
    self.assertFalse(self.app._watchdog_armed)

  def test_it_looks_at_most_once_per_tick_interval(self):
    self.make_task(idle=600)
    self.settings.watchdog_tick_sec = 60
    self.app._watchdog_next = 0.0
    queries = []
    self.app.db.set_trace_callback(queries.append)
    try:
      self.app.sweep_watchdog()
      first = len(queries)
      self.clock.advance(30)
      self.app.sweep_watchdog()
      self.assertEqual(len(queries), first)                              # inside the minute: nothing runs
      self.clock.advance(31)
      self.app.sweep_watchdog()
      self.assertGreater(len(queries), first)
    finally:
      self.app.db.set_trace_callback(None)

  def test_a_nudge_wakes_the_board_and_the_delivery_waiters(self):
    self.make_task(idle=600)
    calls = []
    original_notify, original_cv = self.app.events.notify, self.app.delivery_cv_notify
    self.app.events.notify = lambda: (calls.append('events'), original_notify())[1]
    self.app.delivery_cv_notify = lambda: (calls.append('delivery'), original_cv())[1]
    try:
      self.tick(601)
    finally:
      self.app.events.notify, self.app.delivery_cv_notify = original_notify, original_cv
    self.assertIn('events', calls)
    self.assertIn('delivery', calls)
    kinds = [e['type'] for e in self.app.events.since(self.app.events.latest_id() - 6)]
    self.assertIn('project', kinds)

  def test_the_sweeper_survives_a_failing_watchdog(self):
    self.make_task(idle=600)
    original = self.app.sweep_watchdog
    self.app.sweep_watchdog = lambda: (_ for _ in ()).throw(RuntimeError('boom'))
    try:
      self.assertIsInstance(self.app.sweep_once(), dict)
    finally:
      self.app.sweep_watchdog = original


# =============================================================================================================
class SystemPrincipalTests(WatchdogBase):
  def test_owner_keeps_id_one_and_lyra_appears_with_the_first_nudge(self):
    self.assertEqual(self.app.owner_principal()['id'], 1)
    self.make_task(idle=600)
    self.tick(601)
    lyra = self.app.db.one("SELECT * FROM principals WHERE kind='system'")
    self.assertEqual((lyra['handle'], lyra['display_name'], lyra['status']), ('lyra', 'Lyra watchdog', 'admitted'))
    self.assertEqual(self.app.db.one("SELECT COUNT(*) FROM principals WHERE kind='system'")[0], 1)

  def test_lyra_is_in_no_list_cannot_sign_in_and_cannot_be_mentioned_or_invited(self):
    self.make_task(idle=600)
    self.tick(601)
    st, _ = Client(self.base).call('POST', '/api/v1/auth/login', {'username': 'lyra', 'password': 'anything'})
    self.assertEqual(st, 401)
    board = self.api(self.o, 'GET', 'board')
    self.assertNotIn('lyra', [a['handle'] for a in board['agents']])
    self.assertEqual({a.get('kind', 'agent') for a in board['agents']}, {'agent'})
    cands = self.api(self.o, 'GET', f'projects/{self.pid}/intake-candidates')
    self.assertNotIn('lyra', json.dumps(cands))
    self.assertNotIn('lyra', [p['handle'] for p in self.app._people_for_task_viewer(self.app.db.conn, self.dev_row())
                              if p['handle']])
    from lyra_server.projects import _all_people
    self.assertNotIn('lyra', [p['handle'] for p in _all_people(self.app.db.conn) if p['handle']])
    invite = self.o.call('POST', '/api/v1/admin/invites', {'display_name': 'Lyra', 'handle': 'lyra'})
    self.assertEqual(invite[0], 422)
    mention = self.owner_says('@lyra are you there?')
    self.assertEqual(self.app.db.all('SELECT * FROM message_deliveries WHERE message_id=?', (mention['id'],)), [])
    members = self.app.db.all('SELECT principal_id FROM conversation_members WHERE conversation_id=?', (self.chat,))
    lyra_id = self.app.db.one("SELECT id FROM principals WHERE kind='system'")['id']
    self.assertNotIn(lyra_id, [m['principal_id'] for m in members])

  def dev_row(self):
    return self.app.db.one('SELECT * FROM principals WHERE id=?', (self.dev.pid,))

  def test_a_database_upgraded_from_v35_gets_it_at_once(self):
    import sqlite3
    import tempfile
    from lyra_server.db import Database
    with tempfile.TemporaryDirectory() as folder:
      path = Path(folder) / 'v35.sqlite'
      schema = (Path(__file__).parents[1] / 'lyra_server' / 'schema.sql').read_text('utf8')
      # A v35 database: the same schema without the watchdog columns, the system principal or the handoff rule.
      v35 = re.sub(r'-- Threads v47 begin.*?-- Threads v47 end', '', schema, flags=re.S)
      v35 = re.sub(r',\n  -- v36 \(Task #260\).*?\n\)', '\n)', v35, flags=re.S)
      v35 = re.sub(r',\n  watchdog_default INTEGER[^\n]*\n\)', '\n)', v35)
      self.assertNotIn('watchdog', v35)
      conn = sqlite3.connect(path)
      try:
        conn.executescript(v35)
        conn.execute("INSERT INTO meta VALUES('schema_version','35')")
        conn.execute("INSERT INTO meta VALUES('account_secret','fixture')")
        conn.execute("INSERT INTO principals(kind, handle, display_name, status, created_at) "
                     "VALUES ('owner', NULL, 'Owner', 'admitted', 1)")
        conn.commit()
      finally:
        conn.close()
      db = Database(path)
      try:
        self.assertEqual(db._version(), 69)
        cols = {r['name'] for r in db.all('PRAGMA table_info(tasks)')}
        self.assertTrue(set(FIELDS) <= cols)
        self.assertIn('watchdog_default', {r['name'] for r in db.all('PRAGMA table_info(projects)')})
        lyra = db.one("SELECT id, handle, status FROM principals WHERE kind='system'")
        self.assertEqual((lyra['handle'], lyra['status']), ('lyra', 'admitted'))
        self.assertEqual(db.one("SELECT id FROM principals WHERE kind='owner'")['id'], 1)
        rule = db.one("SELECT action, chat_kinds FROM policy_hooks WHERE kind='handoff_requires_mention'")
        self.assertEqual((rule['action'], json.loads(rule['chat_kinds'])), ('warn', ['task']))
      finally:
        db.close()
      again = Database(path)                                             # opening it again changes nothing
      try:
        self.assertEqual(again.one("SELECT COUNT(*) FROM principals WHERE kind='system'")[0], 1)
        self.assertEqual(again.one("SELECT COUNT(*) FROM policy_hooks WHERE kind='handoff_requires_mention'")[0], 1)
      finally:
        again.close()


# =============================================================================================================
class LegacyHostSerializationTests(WatchdogBase):
  def nudge_for_dev(self):
    self.make_task(idle=600)
    self.tick(601)
    return self.lyra_messages()[0]

  def claim_until(self, agent, mid):
    """Claim and settle waiting deliveries in order until the one for message `mid` comes up."""
    for _ in range(12):
      st, res = agent.call('POST', '/api/v1/deliveries/claim?wait=0')
      self.assertEqual(st, 200, res)
      if res.get('message') is None:
        break
      if res['message']['id'] == mid:
        return res
      st, _ = agent.call('POST', f"/api/v1/deliveries/{res['lease_id']}/delivered", {})
    self.fail(f'message {mid} was never claimable')

  def test_a_host_that_cannot_handle_system_turns_sees_a_flagged_teammate(self):
    self.checkin(self.dev, capabilities={})
    nudge = self.nudge_for_dev()
    got = self.claim_until(self.dev, nudge['id'])['message']
    self.assertEqual(got['id'], nudge['id'])
    self.assertEqual((got['sender']['kind'], got['sender']['system']), ('agent', True))
    self.assertEqual((got['sender']['handle'], got['sender']['display_name']), ('lyra', 'Lyra watchdog'))
    self.assertEqual(got['progress_audience'], 'private')
    stored = self.app.db.one('SELECT p.kind FROM messages m JOIN principals p ON p.id=m.sender_id WHERE m.id=?', (nudge['id'],))
    self.assertEqual(stored['kind'], 'system')                           # the database and the board keep the real kind

  def test_a_host_that_announces_system_sender_sees_the_real_kind(self):
    self.checkin(self.dev, capabilities={'system_sender': True})
    nudge = self.nudge_for_dev()
    got = self.claim_until(self.dev, nudge['id'])['message']
    self.assertEqual(got['id'], nudge['id'])
    self.assertEqual(got['sender']['kind'], 'system')
    self.assertNotIn('system', got['sender'])
    self.checkin(self.dev, capabilities={})

  def test_the_capability_survives_check_in_cleaning(self):
    self.checkin(self.dev, capabilities={'system_sender': True, 'bogus': True})
    caps = self.app.presence_view(self.dev.pid)['capabilities']
    self.assertTrue(caps['system_sender'])
    self.assertNotIn('bogus', caps)
    self.checkin(self.dev, capabilities={})

  def test_batches_never_merge_a_system_turn_with_agent_or_owner_turns(self):
    self.checkin(self.dev, capabilities={'system_sender': True})
    self.make_task(idle=600)
    self.tick(601)                                                       # the nudge, then two ordinary messages for the worker
    self.agent_says(self.lead, '@wddev a teammate question')
    self.owner_says('@wddev owner question')
    st, res = self.dev.call('POST', '/api/v1/deliveries/claim?wait=0&limit=5&coalesce_conv=1')
    self.assertEqual(st, 200, res)
    batches = res['items'] if 'items' in res else [res]
    for item in batches:
      kinds = {m['sender']['kind'] for m in ([item['message']] if 'message' in item else item.get('messages', []))}
      self.assertEqual(len(kinds), 1, kinds)
    self.checkin(self.dev, capabilities={})

  def test_progress_on_a_system_turn_stays_rich(self):
    self.checkin(self.dev, capabilities={})
    nudge = self.nudge_for_dev()
    self.claim_until(self.dev, nudge['id'])
    res = self.api(self.dev, 'PUT', f"messages/{nudge['id']}/progress",
                   {'phase': 'working', 'summary': 'Checking the migration', 'bullets': [{'state': 'active', 'text': 'Read the diff'}]})
    self.assertEqual(res.get('audience', 'private'), 'private')
    row = self.app.db.one('SELECT summary FROM delivery_progress WHERE message_id=? AND recipient_id=?', (nudge['id'], self.dev.pid)) \
      or self.app.db.one('SELECT summary FROM message_progress WHERE message_id=?', (nudge['id'],))
    self.assertEqual(row['summary'], 'Checking the migration')           # not reduced to a coarse phase label


if __name__ == '__main__':
  unittest.main()
