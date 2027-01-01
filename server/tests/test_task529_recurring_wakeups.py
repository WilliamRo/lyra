"""Recurring calendar, delivery, privacy and v72 compatibility tests."""
from contextlib import closing, redirect_stderr, redirect_stdout
from datetime import datetime, timezone
import io
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_task472_wakeups import Client, Database, WakeupBase, load_script  # noqa: E402
from lyra_server import read_scope, wakeup_schedule  # noqa: E402
from lyra_server.security import token_hash  # noqa: E402


BASE = 'wakeup-schedules'
NOTE = 'Internal reminder for the receiving agent'


def stamp(value):
  return datetime.fromisoformat(value).replace(tzinfo=timezone.utc).timestamp()


class CalendarTests(unittest.TestCase):
  def test_gap_first_valid_instant_and_first_fold_only(self):
    slots = wakeup_schedule.surrounding_slots
    ny = 'America/New_York'
    self.assertEqual(slots('02:35', '', ny, stamp('2026-03-08T07:00')),
                     (stamp('2026-03-08T07:00'), stamp('2026-03-09T06:35')))
    # The first 01:30 already ran, even though the clock currently displays 01:00 again.
    self.assertEqual(slots('01:30', '7', ny, stamp('2026-11-01T06:00')),
                     (stamp('2026-11-01T05:30'), stamp('2026-11-08T06:30')))
    self.assertEqual(slots('02:20', '', 'Australia/Lord_Howe', stamp('2026-10-03T15:29'))[1],
                     stamp('2026-10-03T15:30'))


class ScheduleTests(WakeupBase):
  def tearDown(self):
    with self.app.db.tx() as c:
      c.execute('DELETE FROM agent_wakeup_schedules')
    super().tearDown()

  def payload(self, **kw):
    return dict({'conversation_id': self.cid, 'kind': 'daily', 'time_hhmm': '11:00',
                 'timezone': 'Asia/Shanghai', 'note': NOTE}, **kw)

  def create(self, **kw):
    return self.api(self.dev, 'POST', BASE, self.payload(**kw), 201)['schedule']

  def row(self, sid):
    return self.app.db.one('SELECT * FROM agent_wakeup_schedules WHERE id=?', (sid,))

  def materialize(self, schedule):
    self.clock.advance(schedule['next_due_at'] - self.clock())
    with self.app.db.tx() as c:
      self.assertTrue(self.app._materialize_schedules(c, self.clock()))
      self.app._refresh_wakeup_cache(c)
    return self.row(schedule['id'])['last_wakeup_id']

  def test_rule_validation_quota_and_upsert(self):
    for tz in ('', None, 'Z', 'localtime', '+08:00', 'Etc/Unknown', '../UTC', 'UTC\x00', {}):
      res = self.api(self.dev, 'POST', BASE, self.payload(timezone=tz), 422)
      self.assertEqual(res['error'], 'bad_timezone')
    for bad in ({'time_hhmm': '11:60'}, {'time_hhmm': '24:00'}, {'time_hhmm': '1:30'},
                {'kind': 'cron'}, {'weekdays': [1]}, {'kind': 'weekly'}, {'kind': 'weekly', 'weekdays': [0]},
                {'kind': 'weekly', 'weekdays': [True]}, {'kind': 'weekly', 'weekdays': [1, 1]},
                {'grace_sec': 59}, {'grace_sec': 86401}, {'misfire_policy': 'all'},
                {'key': 'x' * 129}, {'note': 'x' * 501}, {'principal_id': self.peer.pid}):
      self.api(self.dev, 'POST', BASE, self.payload(**bad), 422)
    schedule = self.create(kind='weekly', weekdays=[7, 1, 4])
    self.assertEqual(schedule['weekdays'], [1, 4, 7])
    sid = schedule['id']
    self.assertEqual(self.row(sid)['weekdays'], '1,4,7')
    self.api(self.dev, 'POST', f'{BASE}/{sid}/pause', {})
    for n in range(19):
      self.create(key=str(n))
    self.api(self.dev, 'POST', BASE, self.payload(key='overflow'), 429)
    updated = self.api(self.dev, 'POST', BASE, self.payload(), 200)['schedule']
    self.assertEqual((updated['id'], updated['status'], updated['next_due_at']), (sid, 'paused', None))
    self.api(self.dev, 'POST', f'{BASE}/{sid}/cancel', {})
    self.assertNotEqual(self.create()['id'], sid)

  def test_grace_coalescing_restart_no_reply_and_slot_uniqueness(self):
    s = self.create()
    sid, first = s['id'], s['next_due_at']
    # Even an identical-looking one-shot key cannot alias a schedule occurrence.
    self.api(self.dev, 'POST', 'wakeups', dict(conversation_id=self.cid, kind='time', delay_sec=600,
                                              key=f'schedule:{sid}:{int(first)}'))
    latest = first + 2 * 86400
    self.clock.advance(latest + 21600 - self.clock())
    self.app._init_wakeups()
    self.assertTrue(self.app.sweep_wakeups())
    row = self.row(sid)
    self.assertEqual((row['last_scheduled_for'], row['next_due_at'], row['last_outcome']),
                     (latest, latest + 86400, 'fired'))
    w = self.wakeup_row(row['last_wakeup_id'])
    self.assertEqual((w['schedule_id'], w['scheduled_for'], w['due_at']), (sid, latest, self.clock()))
    runs = self.api(self.dev, 'GET', f'{BASE}/{sid}/runs')['runs']
    self.assertEqual([r['outcome'] for r in runs], ['queued', 'skipped_misfire'])
    with self.app.db.tx() as c:
      c.execute('UPDATE agent_wakeup_schedules SET next_due_at=? WHERE id=?', (latest, sid))
    self.app._init_wakeups()
    self.app.sweep_wakeups()
    self.assertEqual(self.app.db.one('SELECT count(*) FROM agent_wakeups WHERE schedule_id=?', (sid,))[0], 1)
    self.clock.advance(86400 - 21600)
    self.app.sweep_wakeups()
    self.assertEqual(self.row(sid)['last_scheduled_for'], latest + 86400)
    self.assertNotEqual(self.row(sid)['last_wakeup_id'], w['id'])
    self.assertEqual(self.row(sid)['last_outcome'], 'fired')
    self.assertEqual(self.app.db.one('SELECT count(*) FROM agent_wakeups WHERE schedule_id=?', (sid,))[0], 2)

  def test_skip_fires_on_time_and_at_tolerance_even_after_an_earlier_miss(self):
    s = self.create(misfire_policy='skip')
    first = s['next_due_at']
    for days, delay, outcome in ((0, 0, 'fired'), (2, 60, 'fired'), (3, 61, 'skipped_misfire')):
      slot = first + days * 86400
      self.clock.advance(slot + delay - self.clock())
      self.assertTrue(self.app.sweep_wakeups())
      row = self.row(s['id'])
      self.assertEqual((row['last_outcome'], row['last_scheduled_for'], row['next_due_at']),
                       (outcome, slot, slot + 86400))
    runs = self.api(self.dev, 'GET', f"{BASE}/{s['id']}/runs")['runs']
    self.assertEqual([(r['scheduled_for'], r['fired_at']) for r in runs],
                     [(first + 3 * 86400, None), (first + 2 * 86400, first + 2 * 86400 + 60),
                      (first + 86400, None), (first, first)])

  def test_deferred_occurrence_records_actual_fire_time(self):
    s = self.create()
    sid, due = s['id'], s['next_due_at']
    self.clock.advance(due - self.clock())
    with self.app.db.tx() as c:
      c.executemany("INSERT INTO agent_wakeups(principal_id,conversation_id,kind,due_at,dedupe_key,"
                    "state,created_at,fired_at) VALUES (?,?,'time',?,?,'fired',?,?)",
                    [(self.dev.pid, self.proj_cid, due, f'seed-{i}', due, due) for i in range(12)])
    self.assertTrue(self.app.sweep_wakeups())
    row = self.row(sid)
    self.assertEqual((row['last_outcome'], row['last_fired_at']), ('armed', None))
    self.assertEqual(self.wakeup_row(row['last_wakeup_id'])['next_try_at'], due + 3600)
    self.clock.advance(3600)
    self.assertTrue(self.app.sweep_wakeups())
    run = self.api(self.dev, 'GET', f'{BASE}/{sid}/runs')['runs'][0]
    self.assertEqual(run['fired_at'], due + 3600)
    self.assertEqual(self.row(sid)['last_fired_at'], run['fired_at'])
    self.materialize(self.row(sid))
    self.assertEqual(self.row(sid)['last_fired_at'], run['fired_at'])

  def test_skip_and_late_advance_once_and_limit_recent_runs(self):
    a, b = self.create(), self.create(key='skip', misfire_policy='skip')
    self.clock.advance(a['next_due_at'] + 21601 - self.clock())
    self.assertTrue(self.app.sweep_wakeups())
    for s in (a, b):
      r = self.row(s['id'])
      self.assertEqual(r['last_outcome'], 'skipped_misfire')
      self.assertEqual(r['next_due_at'], a['next_due_at'] + 86400)
      self.assertIsNone(r['last_wakeup_id'])
    self.api(self.dev, 'POST', f"{BASE}/{a['id']}/pause", {})
    for _ in range(21):
      self.clock.advance(self.row(b['id'])['next_due_at'] + 61 - self.clock())
      self.assertTrue(self.app.sweep_wakeups())
    self.assertFalse(self.app.db.all('SELECT * FROM agent_wakeups'))
    runs = self.api(self.dev, 'GET', f"{BASE}/{b['id']}/runs")['runs']
    self.assertEqual(len(runs), 20)
    self.assertEqual([r['scheduled_for'] for r in runs], [self.clock() - 61 - n * 86400 for n in range(20)])

  def test_cancel_one_pause_resume_and_cancel_all_armed(self):
    s = self.create()
    sid = s['id']
    wid = self.materialize(s)
    next_due = self.row(sid)['next_due_at']
    self.o = self.owner()  # The clock may have advanced beyond the session lifetime.
    cancel = self.api(self.o, 'POST', f'wakeups/{wid}/cancel', {})
    self.assertNotIn('note', cancel['wakeup'])
    row = self.row(sid)
    self.assertEqual((row['last_outcome'], row['next_due_at'], row['status']), ('cancelled', next_due, 'active'))
    url = f'{BASE}/{sid}'
    self.api(self.o, 'POST', url + '/pause', {'reason': 'brief break'})
    self.assertIsNone(self.row(sid)['next_due_at'])
    self.clock.advance(next_due + 30 - self.clock())
    self.app.sweep_wakeups()
    resumed = self.api(self.dev, 'POST', url + '/resume', {})['schedule']
    self.assertEqual(resumed['next_due_at'], next_due + 86400)
    self.assertIsNone(self.row(sid)['paused_at'])
    wid2 = self.materialize(resumed)
    self.api(self.dev, 'POST', url + '/cancel', {})
    self.assertEqual(self.wakeup_row(wid2)['state'], 'cancelled')
    self.assertEqual(self.row(sid)['cancelled_by'], self.dev.pid)
    self.assertFalse(self.api(self.dev, 'GET', BASE)['schedules'])
    self.assertEqual(len(self.api(self.dev, 'GET', BASE + '?status=cancelled')['schedules']), 1)
    self.api(self.dev, 'POST', url + '/resume', {}, 409)
    self.assertEqual([r[0] for r in self.app.db.all('SELECT action FROM agent_wakeup_schedule_audit '
                                                   'WHERE schedule_id=? ORDER BY id', (sid,))],
                     ['create', 'pause', 'resume', 'cancel'])

  def test_private_context_only_on_receiving_agent_claim(self):
    s = self.create(key='private-key')
    self.clock.advance(s['next_due_at'] - self.clock())
    self.app.sweep_wakeups()
    sid = s['id']
    row = self.row(sid)
    wid = row['last_wakeup_id']
    for client in (self.owner(), self.dev):
      for path in (BASE, f'{BASE}/{sid}/runs', 'wakeups'):
        data = self.api(client, 'GET', path)
        self.assertNotIn('"note"', json.dumps(data))
        self.assertNotIn('private-key', json.dumps(data))
        self.assertNotIn(NOTE, json.dumps(data))
    self.assertNotIn(NOTE, json.dumps(s))
    self.assertFalse(self.api(self.consul, 'GET', 'wakeups?all=1')['wakeups'])
    self.api(self.consul, 'POST', f'wakeups/{wid}/cancel', {}, 403)
    message = self.app.db.one('SELECT * FROM messages WHERE id=?', (self.wakeup_row(wid)['message_id'],))
    self.assertNotIn(NOTE, message['body'])
    claim = self.claim_one(self.dev)[0]
    self.assertIn(NOTE, claim['message']['body'])
    self.assertEqual(claim['message']['id'], message['id'])
    self.assertEqual(self.api(self.dev, 'GET', BASE)['schedules'][0]['last_outcome'], 'fired')
    self.assertEqual(self.api(self.dev, 'GET', f'{BASE}/{sid}/runs')['runs'][0]['outcome'], 'fired')
    self.ack(self.dev, claim['lease_id'])
    self.assertEqual(self.api(self.dev, 'GET', f'{BASE}/{sid}/runs')['runs'][0]['outcome'], 'fired')

  def test_ownership_membership_cookie_origin_guest_and_bot(self):
    sid = self.create()['id']
    url = f'{BASE}/{sid}'
    for client in (self.peer, self.consul, self.outsider):
      self.assertFalse(self.api(client, 'GET', BASE + '?status=all')['schedules'])
      self.api(client, 'GET', url + '/runs', expected=403)
      for action in ('pause', 'resume', 'cancel'):
        self.api(client, 'POST', url + '/' + action, {}, 403)
    self.api(self.outsider, 'POST', BASE, self.payload(), 403)
    self.api(self.o, 'POST', BASE, self.payload(), 403)
    self.assertEqual(self.o.call('POST', '/api/v1/' + url + '/pause', {}, {'Origin': 'https://other.invalid'})[0], 403)
    dm = self.api(self.o, 'POST', 'messages', {'to': self.dev.handle, 'body': 'Schedule test'})['message']
    self.api(self.peer, 'POST', BASE, self.payload(conversation_id=dm['conversation_id']), 403)
    self.create(conversation_id=dm['conversation_id'])
    self.assertEqual(len(self.api(self.dev, 'GET', f'{BASE}?conversation_id={self.cid}')['schedules']), 1)
    guest = self.make_guest('recur' + self.tag[:5])
    m = self.api(self.dev, 'POST', f'conversations/{self.cid}/widgets', {
      'mode': 'live', 'title': 'Example', 'summary': 'Sample', 'html': '<p>Example</p>',
      'public': {}, 'private_states': {},
    })['message']
    bot = Client(self.base, origin=None)
    bot.token = self.api(self.o, 'POST', f'messages/{m["id"]}/widget/bot', {'label': 'Example'})['token']
    for client in (guest, bot):
      for path in (BASE, url + '/runs'):
        self.api(client, 'GET', path, expected=403)
      self.api(client, 'POST', BASE, self.payload(), 403)
      self.api(client, 'POST', url + '/pause', {}, 403)
    with self.app.db.tx() as c:
      c.execute('DELETE FROM conversation_members WHERE conversation_id=? AND principal_id=?', (self.cid, self.dev.pid))
    self.assertFalse(self.api(self.dev, 'GET', f'{BASE}?conversation_id={self.cid}')['schedules'])
    self.api(self.dev, 'POST', url + '/pause', {}, 403)
    self.api(self.dev, 'GET', url + '/runs', expected=403)
    self.clock.advance(self.row(sid)['next_due_at'] - self.clock())
    self.app.sweep_wakeups()
    self.assertEqual(self.wakeup_row(self.row(sid)['last_wakeup_id'])['state'], 'obsolete')
    self.assertEqual(self.row(sid)['last_outcome'], 'cancelled')

  def test_guest_turn_denied_and_system_authority_survives_restart(self):
    guest = self.make_guest('guest' + self.tag[:5], can_message_agents=True)
    with self.app.db.tx() as c:
      c.execute("UPDATE guest_projects SET wake='all' WHERE project_id=?", (self.pid,))
    self.api(guest, 'POST', f'conversations/{self.cid}/messages', {'body': f'@{self.dev.handle} please check'})
    turn = self.claim_one(self.dev)[0]
    self.assertEqual(self.api(self.dev, 'POST', BASE, self.payload(), 403)['error'], 'wakeup_guest_turn')
    self.ack(self.dev, turn['lease_id'])
    self.api(self.dev, 'POST', f"messages/{turn['message']['id']}/reply", {'body': 'Done'})
    self.api(self.o, 'PATCH', f'tasks/{self.tid}', {'watchdog_enabled': True, 'watchdog_idle_sec': 600})
    self.clock.advance(605)
    self.assertTrue(self.app.sweep_watchdog())
    nudge = self.claim_one(self.dev)[0]
    s = self.create()
    self.ack(self.dev, nudge['lease_id'])
    self.app._init_wakeups()
    self.clock.advance(s['next_due_at'] - self.clock())
    self.app.sweep_wakeups()
    self.assertEqual(self.claim_one(self.dev)[0]['message']['authority'], 'system')

  def test_project_removal_retires_active_and_paused_schedules_and_frees_quota(self):
    s = self.create()
    self.clock.advance(s['next_due_at'] - self.clock())
    self.assertTrue(self.app.sweep_wakeups())
    runs = f"{BASE}/{s['id']}/runs"
    self.assertEqual(self.api(self.dev, 'GET', runs)['runs'][0]['outcome'], 'queued')
    later = self.create(conversation_id=self.proj_cid, time_hhmm='11:01')
    for i in range(18):
      plan = self.create(key=f'plan-{i}')
    self.api(self.dev, 'POST', f"{BASE}/{plan['id']}/pause", {})
    self.api(self.dev, 'POST', BASE, self.payload(key='full'), 429)
    armed = self.materialize(later)
    self.o = self.owner()
    self.api(self.o, 'PATCH', f'projects/{self.pid}', {'member_ids': [self.consul.pid, self.peer.pid]})
    self.assertIsNone(self.app._wakeup_next_schedule)
    self.assertFalse(self.app._wakeup_has_armed)
    self.assertEqual(self.wakeup_row(armed)['state'], 'cancelled')
    cancelled = self.api(self.o, 'GET', BASE + '?status=cancelled')['schedules']
    self.assertEqual(len(cancelled), 20)
    self.assertTrue(all(p['next_due_at'] is None for p in cancelled))
    self.assertEqual(next(p for p in cancelled if p['id'] == s['id'])['last_outcome'], 'cancelled')
    self.assertEqual(self.api(self.o, 'GET', runs)['runs'][0]['outcome'], 'cancelled')
    self.assertEqual(self.app.db.one("SELECT count(*) FROM agent_wakeup_schedule_audit WHERE "
                                     "target_principal_id=? AND action='cancel' AND reason='removed from chat'",
                                     (self.dev.pid,))[0], 20)
    self.api(self.dev, 'GET', runs, expected=403)
    dm = self.api(self.o, 'POST', 'messages', {'to': self.dev.handle, 'body': 'Schedule test'})['message']
    self.create(conversation_id=dm['conversation_id'])
    self.clock.advance(86400)
    self.app.sweep_wakeups()
    self.assertEqual(len(self.api(self.owner(), 'GET', runs)['runs']), 1)

  def test_task_removal_retires_only_departing_member_in_that_chat(self):
    s = self.create()
    other = self.create(conversation_id=self.proj_cid, time_hhmm='12:00')
    peer = self.api(self.peer, 'POST', BASE, self.payload(time_hhmm='12:00'))['schedule']
    self.api(self.o, 'PATCH', f'tasks/{self.tid}', {'assignee_ids': [self.peer.pid],
                                                  'leader_id': self.peer.pid, 'active_worker_id': self.peer.pid})
    self.assertEqual(self.row(s['id'])['status'], 'cancelled')
    for plan in (other, peer):
      self.assertEqual(self.row(plan['id'])['status'], 'active')
    self.assertEqual(self.app._wakeup_next_schedule, other['next_due_at'])

  def test_failed_pause_keeps_committed_sweep_deadline(self):
    s = self.create()
    actor = self.app.db.one('SELECT * FROM principals WHERE id=?', (self.dev.pid,))
    with patch.object(self.app.events, 'append', side_effect=RuntimeError('event failure')):
      with self.assertRaisesRegex(RuntimeError, 'event failure'):
        self.app.wakeup_schedule_control(actor, s['id'], 'pause')
    self.assertEqual(self.row(s['id'])['status'], 'active')
    self.assertEqual(self.app._wakeup_next_schedule, s['next_due_at'])
    self.clock.advance(s['next_due_at'] - self.clock())
    self.assertTrue(self.app.sweep_wakeups())
    self.assertEqual(self.row(s['id'])['last_outcome'], 'fired')

  def test_transaction_rollback_and_concurrent_sweeps(self):
    from concurrent.futures import ThreadPoolExecutor
    s = self.create()
    sid = s['id']
    self.clock.advance(s['next_due_at'] - self.clock())
    with self.assertRaisesRegex(RuntimeError, 'interrupted'):
      with self.app.db.tx() as c:
        self.assertTrue(self.app._materialize_schedules(c, self.clock()))
        raise RuntimeError('interrupted')
    self.assertEqual(self.row(sid)['next_due_at'], self.clock())
    self.assertFalse(self.app.db.all('SELECT * FROM agent_wakeups'))
    with ThreadPoolExecutor(max_workers=3) as pool:
      results = list(pool.map(lambda _: self.app.sweep_wakeups(), range(3)))
    self.assertEqual(sum(results), 1)
    self.assertEqual(self.app.db.one('SELECT count(*) FROM agent_wakeups WHERE schedule_id=?', (sid,))[0], 1)
    self.assertEqual(self.row(sid)['next_due_at'], self.clock() + 86400)

  def test_mcp_parity(self):
    principal = self.app.db.one('SELECT * FROM principals WHERE id=?', (self.dev.pid,))
    def call(action, **kwargs):
      st, _, data = self.app.mcp_handle_rpc(principal, {
        'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
        'params': {'name': 'wakeup_schedule', 'arguments': dict(kwargs, action=action)},
      })
      self.assertEqual(st, 200, data)
      self.assertFalse(data['result']['isError'], data)
      self.assertNotIn(NOTE, json.dumps(data))
      return data['result']['structuredContent']

    binding = read_scope.mcp_digest.set(token_hash(self.dev.token))
    try:
      sid = call('set', **self.payload())['schedule']['id']
      self.assertEqual(call('list')['schedules'][0]['id'], sid)
      self.assertEqual(call('runs', schedule_id=sid)['runs'], [])
      for op, expected in (('pause','paused'), ('resume','active'), ('cancel','cancelled')):
        self.assertEqual(call(op, schedule_id=sid)['schedule']['status'], expected)
    finally:
      read_scope.mcp_digest.reset(binding)

  def test_downgrade_requires_private_export_and_preserves_timers(self):
    dg = load_script('downgrade_v72')
    one = self.api(self.dev, 'POST', 'wakeups', dict(conversation_id=self.cid, delay_sec=300, note='one'))['wakeup']['id']
    with tempfile.TemporaryDirectory() as tmp, redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
      path, out = Path(tmp) / 'copy.db', Path(tmp) / 'private.json'
      for populated in (False, True):
        if populated:
          s = self.create()
          wid = self.materialize(s)
        with closing(sqlite3.connect(path)) as c:
          self.app.db.conn.backup(c)
        self.assertEqual(load_script('downgrade_v79').main([str(path), '--yes']), 0)
        self.assertEqual(load_script('downgrade_v78').main([str(path), '--yes']), 0)
        self.assertEqual(load_script('downgrade_v77').main([str(path), '--yes']), 0)
        self.assertEqual(load_script('downgrade_v76').main([str(path), '--yes']), 0)
        self.assertEqual(load_script('downgrade_v75').main([str(path), '--yes']), 0)
        self.assertEqual(load_script('downgrade_v74').main([str(path), '--yes']), 0)
        self.assertEqual(load_script('downgrade_v73').main([str(path), '--yes']), 0)
        if populated:
          for args in ([], ['--force'], ['--export', str(out)]):
            self.assertEqual(dg.main([str(path), '--yes', *args]), 2)
          self.assertFalse(out.exists())
          self.assertEqual(dg.main([str(path), '--yes', '--force', '--export', str(out)]), 0)
          export = json.loads(out.read_text('utf8'))
          self.assertEqual(export['agent_wakeup_schedules'][0]['note'], NOTE)
          self.assertEqual(export['agent_wakeup_schedule_audit'][0]['action'], 'create')
          self.assertEqual([w['id'] for w in export['agent_wakeups']], [wid])
          if os.name == 'posix':
            self.assertEqual(out.stat().st_mode & 0o777, 0o600)
        else:
          self.assertEqual(dg.main([str(path), '--yes']), 0)
        with closing(sqlite3.connect(path)) as c:
          self.assertEqual(c.execute('PRAGMA user_version').fetchone()[0], 72)
          self.assertEqual(c.execute('PRAGMA table_info(agent_wakeups)').fetchall()[-1][1], 'finished_at')
          self.assertFalse(c.execute("SELECT name FROM sqlite_master WHERE name LIKE '%wakeup%schedule%'").fetchall())
          self.assertEqual(c.execute('SELECT state,note FROM agent_wakeups WHERE id=?', (one,)).fetchone(), ('armed','one'))
          if populated:
            self.assertEqual(c.execute('SELECT state,note FROM agent_wakeups WHERE id=?', (wid,)).fetchone(),
                             ('cancelled',''))
          self.assertFalse(c.execute('PRAGMA foreign_key_check').fetchall())
        with closing(Database(path)) as db:
          self.assertEqual(db._version(), 80)
          self.assertEqual(db.one('SELECT count(*) FROM agent_wakeup_schedules')[0], 0)
          self.assertEqual(db.one('PRAGMA integrity_check')[0], 'ok')
          self.assertFalse(db.all('PRAGMA foreign_key_check'))
