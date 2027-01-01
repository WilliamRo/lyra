"""Calendar v80 contract, live Owner/agent API, clock-driven delivery and rollback."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, redirect_stderr, redirect_stdout
from datetime import datetime, timezone
import io
import json
import os
from pathlib import Path
import sqlite3
import sys
import unittest
from unittest.mock import patch

TESTS = Path(__file__).resolve().parent
sys.path[:0] = [str(TESTS), str(TESTS.parent), str(TESTS.parents[1] / 'scripts')]
import downgrade_v79
from lyra_server import backup, calendar_fields, db, guest_stream, web
from lyra_server.core import Lyra
from schema_fixtures import as_v79
import test_task536_calendar as api
import test_task536_calendar_storage as storage


def stamp(text):
  return datetime.fromisoformat(text).replace(tzinfo=timezone.utc).timestamp()


class Calendar80(api.ServerCase):
  create = api.CalendarTests.create
  patch = api.CalendarTests.patch
  history = api.CalendarTests.history
  restore = api.CalendarTests.restore

  def setUp(self):
    self.clock.t = stamp('2026-03-09T09:00')
    api.CalendarTests.setUp(self)
    with self.app.db.tx() as c:
      c.execute("DELETE FROM owner_prefs WHERE key='show_cn_holidays'")

  def get(self, entry, viewer=None):
    return self.api(viewer or self.admin, 'GET', f"calendar/entries/{entry['id']}")['entry']

  def waiting(self):
    result = self.api(self.admin, 'GET', 'calendar/reminders?passive=1')
    self.assertIn('no-store', self.admin.last_headers['Cache-Control'])
    return result['reminders']

  def ack(self, rid):
    return self.api(self.admin, 'POST', f'calendar/reminders/{rid}/ack', {})['claimed']

  def sweep(self):
    self.app.sweep_once(maintenance=False)

  def test_priority_compatibility_veto_and_no_implicit_upgrades(self):
    for value, level in [(False, 'normal'), (True, 'important')]:
      e = self.create(self.sen, important=value)
      self.assertEqual((e['important'], e['critical'], e['importance']), (value, 0, level))
    e = self.create(self.admin, importance='critical', scope='lyra')
    self.assertEqual((e['important'], e['critical'], e['reminder_minutes']), (1, 1, None))
    e = self.patch(self.sen, e, important=True, title='Rename', reason='Edit')['entry']
    self.assertEqual(e['importance'], 'critical')
    self.assertEqual(self.history(self.sen, e)[-1]['after']['importance'], 'critical')
    self.patch(self.admin, e, 422, importance='nonsense')
    self.patch(self.admin, e, 422, importance='normal', important=True)
    self.patch(self.admin, e, 422, critical=1)
    e = self.patch(self.admin, e, importance='important')['entry']
    self.assertEqual((e['important'], e['critical']), (1, 0))
    e = self.patch(self.admin, e, important=False)['entry']
    self.assertEqual(e['importance'], 'normal')
    for changes in (dict(importance='critical'), dict(important=True)):
      self.patch(self.consul, e, 403, reason='Raise', **changes)
    self.assertEqual(self.patch(self.admin, e, importance='critical')['entry']['critical'], 1)

  def test_location_validation_creator_and_hidden_metadata(self):
    for bad in ('javascript:alert(1)', 'data:text/html,test', 'file:///x', '//bad', 'https://',
                'https://a:b@invalid.example', 'https://@example.org', 'http://host:99999',
                'https://[oops', 'ht\ntps://host', 'https://a b', 'https:\\\\test', 'A'*513):
      self.api(self.admin, 'POST', api.ENTRIES, dict(api.EVENT, location=bad), 422)
    e = self.create(self.sen, location=' Room 102 ', notes='Bring water')
    self.assertEqual((e['location'], e['notes']), ('Room 102', 'Bring water'))
    e = self.patch(self.admin, e, location='https://meet.example.org/a?join=1', reminder_minutes=5)['entry']
    for viewer in (self.sen, self.consul, self.admin):
      detail = self.get(e, viewer)
      self.assertEqual(set(detail['creator']), {'id', 'name', 'handle'})
      self.assertEqual(detail['creator']['id'], self.sen.pid)
      self.assertNotEqual(detail['updated_by'], self.sen.pid)
      self.assertEqual('reminder_minutes' in detail, viewer == self.admin)
      self.assertNotIn('creator', self.api(viewer, 'GET', 'calendar')['entries'][0])
      conflict = self.api(viewer, 'POST', 'calendar/conflicts',
                          dict(day_date=api.DAY, start_minute=601, end_minute=620))['conflicts'][0]
      self.assertFalse(set(conflict) & {'creator', 'location', 'reminder_minutes'})
    part = self.create(self.admin, parent_id=e['id'], start_minute=610, end_minute=620, scope='lyra')
    e = self.patch(self.admin, e, locked=1, location='Hidden address')['entry']
    for entry in (e, part):
      self.assertNotIn('creator', self.get(entry))
      self.api(self.sen, 'GET', f"calendar/entries/{entry['id']}", expected=403)
    result = self.api(self.sen, 'GET', 'calendar')
    self.assertEqual([set(row) for row in result['entries']], [api.BUSY_KEYS])
    self.assertNotIn('Hidden address', json.dumps(result))
    self.patch(self.admin, e, locked=0, location='')
    self.assertNotIn('Hidden address', json.dumps(self.history(self.consul, e)))

  def test_holidays_are_bilingual_non_busy_and_preferences_are_private(self):
    window = 'calendar?from=2027-01-01&to=2027-12-31'
    view = self.api(self.admin, 'GET', window)
    self.assertTrue(view['show_cn_holidays'])
    days = {d['day_date']: d for d in view['holidays']}
    self.assertEqual(len(days), len(view['holidays']))
    self.assertEqual([d for d in days if days[d]['type'] == 'work'],
                     ['2027-01-31', '2027-02-14', '2027-05-08', '2027-09-26', '2027-10-09'])
    self.assertEqual(sum(h['type'] == 'off' for h in days.values()), 29)
    for day in range(5, 14):
      h = days[f'2027-02-{day:02d}']
      self.assertEqual((h['name'], h['name_en'], h['name_zh'], h['type']),
                       ('Spring Festival', 'Spring Festival', '春节', 'off'))
    self.assertEqual(days['2027-02-20']['type'], 'festival')
    self.assertEqual(view['entries'], [])
    self.assertNotIn('holidays', self.api(self.admin, 'GET', 'calendar/free-busy'))
    self.assertEqual(self.api(self.admin, 'GET', 'calendar?from=2035-01-01')['holidays'], [])
    self.assertEqual(len(self.api(self.admin, 'GET', 'calendar?from=2026-12-31&to=2027-01-03')['holidays']), 3)
    for value in (0, None, 'true'):
      self.api(self.admin, 'PATCH', 'calendar/preferences', dict(show_cn_holidays=value), 422)
    pref = dict(show_cn_holidays=False)
    self.assertEqual(self.api(self.admin, 'PATCH', 'calendar/preferences', pref), pref)
    self.assertFalse(self.api(self.admin, 'GET', window)['show_cn_holidays'])
    self.assertNotIn('show_cn_holidays', self.api(self.consul, 'GET', window))
    self.assertEqual(self.api(self.consul, 'GET', window)['holidays'], view['holidays'])
    self.api(self.sen, 'PATCH', 'calendar/preferences', pref, 403)

  def test_errand_deadlines_timezone_archive_carry_and_put_back(self):
    for n in (-1, 1440, True, 1.5):
      self.api(self.admin, 'POST', api.ENTRIES, dict(api.ERRAND, due_minute=n), 422)
    self.api(self.admin, 'POST', api.ENTRIES, dict(api.EVENT, due_minute=600), 422)
    gap = dict(api.ERRAND, day_date='2026-03-08', timezone='America/New_York', due_minute=135)
    self.api(self.admin, 'POST', api.ENTRIES, gap, 422)
    self.create(self.sen, api.ERRAND, day_date='2026-03-08', due_minute=480)
    old = self.create(self.sen, api.ERRAND, day_date='2026-03-08')
    self.assertEqual([v['id'] for v in self.api(self.sen, 'GET', 'calendar')['errands_today']], [old['id']])
    e = self.create(self.admin, api.ERRAND, scope='lyra', timezone='Asia/Shanghai',
                    due_minute=1025, reminder_minutes=5)
    later = self.patch(self.sen, e, due_minute=1120, reason='Later')['entry']
    self.sweep()
    self.assertEqual(self.waiting(), [])
    restored = self.restore(self.admin, later)['entry']
    self.assertEqual(restored['due_minute'], 1025)
    self.sweep()
    self.assertEqual(self.waiting()[0]['fire_at'], self.clock())

  def test_single_private_setting_no_history_escapes_or_shared_version_bump(self):
    e = self.create(self.sen)
    self.assertIsNone(self.get(e)['reminder_minutes'])
    before = self.history(self.sen, e)
    for m in (True, 7, 60.0, -1, 10081, '5'):
      self.patch(self.admin, e, 422, reminder_minutes=m)
    for m in (0, 5, 10, 15, 30, 60, 1440, 10080, None):
      changed = self.patch(self.admin, e, reminder_minutes=m)['entry']
      self.assertEqual(changed['version'], e['version'])
      self.assertEqual(self.get(e)['reminder_minutes'], m)
      self.assertNotIn('reminder_minutes', json.dumps(self.get(e, self.sen)))
    self.assertEqual(self.history(self.sen, e), before)
    self.assertEqual(self.app.db.one('SELECT COUNT(*) FROM calendar_reminders')[0], 0)
    for actor in (self.sen, self.consul):
      self.api(actor, 'POST', api.ENTRIES, dict(api.EVENT, reminder_minutes=0), 403)
      self.patch(actor, e, 403, reminder_minutes=5, reason='Test')
      self.api(actor, 'GET', 'calendar/reminders', expected=403)
      self.api(actor, 'POST', 'calendar/reminders/1/ack', {}, 403)
    self.api(api.Client(self.base), 'GET', 'calendar/reminders', expected=401)
    owner = self.owner()
    owner.origin = None
    self.api(owner, 'POST', 'calendar/reminders/1/ack', {}, 403)
    self.api(owner, 'PATCH', 'calendar/preferences', dict(show_cn_holidays=True), 403)

  def test_single_winner_owner_only_sse_and_replay(self):
    e = self.create(self.admin, reminder_minutes=60, title='Private alarm')
    last = self.app.events.latest_id()
    self.sweep()
    self.sweep()
    events = [v for v in self.app.events.since(last) if v['type'] == 'calendar_reminder']
    self.assertEqual([ev['payload'] for ev in events], [{}])
    self.assertNotIn('calendar_reminder', guest_stream.UPDATE_TYPES)
    for kind, role, status, ok in (('owner', None, 'admitted', True), ('owner', None, 'revoked', False),
                                    ('agent', 'senator', 'admitted', False), ('agent', 'consul', 'admitted', False),
                                    ('guest', None, 'admitted', False)):
      self.assertEqual(web.personal_layer_audience(events[0], dict(kind=kind, role=role, status=status)), ok)
    notice, = self.waiting()
    self.assertEqual((notice['entry_id'], notice['title'], notice['locked']), (e['id'], 'Private alarm', 1))
    other = self.owner()
    with ThreadPoolExecutor(2) as pool:
      futures = [pool.submit(self.api, user, 'POST', f"calendar/reminders/{notice['id']}/ack", {})
                 for user in (self.admin, other)]
      self.assertEqual(sorted(f.result()['claimed'] for f in futures), [False, True])
    self.patch(self.admin, e, reminder_minutes=None)
    self.patch(self.admin, e, reminder_minutes=60)
    self.sweep()
    self.assertFalse(self.ack(notice['id']))
    self.assertEqual(self.waiting(), [])

  def test_move_and_cancel_invalidate_unclaimed_parts(self):
    parent = self.create(self.admin)
    part = self.create(self.admin, parent_id=parent['id'], start_minute=610, end_minute=630, reminder_minutes=60)
    self.sweep()
    self.assertFalse(self.waiting())
    self.clock.t += 600
    self.sweep()
    first, = self.waiting()
    parent = self.patch(self.admin, parent, start_minute=660, end_minute=720)['entry']
    self.assertFalse(self.ack(first['id']))
    self.clock.t += 3600
    self.sweep()
    second, = self.waiting()
    self.assertEqual(second['entry_id'], part['id'])
    self.patch(self.admin, parent, action='cancel')
    self.assertFalse(self.ack(second['id']))
    self.assertEqual(self.waiting(), [])

  def test_date_only_nine_and_leap_day_in_entry_zone(self):
    self.create(self.admin, api.ERRAND, reminder_minutes=0)
    self.sweep()
    self.assertEqual(self.waiting()[0]['occurrence_at'], self.clock())
    self.create(self.admin, api.ERRAND, kind='birthday', day_date='2000-02-29', reminder_minutes=1440,
                timezone='Asia/Shanghai')
    self.clock.t = stamp('2027-02-28T01:00')
    self.admin = self.owner()
    self.sweep()
    self.assertFalse(self.waiting())
    self.clock.t = stamp('2028-02-28T01:00')
    self.admin = self.owner()
    self.sweep()
    self.assertEqual(self.waiting()[0]['day_date'], '2028-02-29')
    self.assertEqual(self.app.db.one('SELECT next_at FROM calendar_reminders WHERE next_at IS NOT NULL')[0],
                     stamp('2032-02-28T01:00'))


class Storage80(unittest.TestCase):
  setUp = storage.CalendarStorageTests.setUp
  shape = storage.CalendarStorageTests.shape
  populate = storage.CalendarStorageTests.populate
  assert_version = storage.CalendarStorageTests.assert_version

  def rollback(self, code, *args):
    text = io.StringIO()
    with redirect_stdout(text), redirect_stderr(text):
      self.assertEqual(downgrade_v79.main([str(self.path), *args]), code, text.getvalue())
    self.assertNotIn('Private address', text.getvalue())

  def test_legacy_priorities_private_export_backup_and_two_upgrades(self):
    self.populate()
    as_v79(self.path)
    with closing(sqlite3.connect(self.path)) as c, c:
      self.assert_version(c, 79)
      c.execute('UPDATE calendar_entries SET important=1 WHERE id=1')
      c.execute('UPDATE calendar_entries SET important_owner_vetoed=1 WHERE id=2')
      c.execute("UPDATE sqlite_sequence SET seq=42 WHERE name='calendar_entries'")
      before = self.shape(c)
    with closing(db.Database(self.path)) as store, store.tx() as c:
      self.assertEqual(self.shape(c), self.current)
      self.assert_version(c, 80)
      rows = c.execute('SELECT * FROM calendar_entries ORDER BY id').fetchall()
      self.assertEqual([calendar_fields.importance(r) for r in rows], ['important', 'normal'])
      self.assertEqual(rows[1]['important_owner_vetoed'], 1)
      self.assertEqual(c.execute('SELECT count(*) FROM calendar_reminders').fetchone()[0], 0)
      with self.assertRaises(sqlite3.IntegrityError):
        c.execute('UPDATE calendar_entries SET critical=1 WHERE id=2')
      c.execute("UPDATE calendar_entries SET critical=1, location='Private address' WHERE id=1")
      c.execute('UPDATE calendar_entries SET due_minute=540 WHERE id=2')
      c.execute('INSERT INTO calendar_reminders VALUES(1,15,500)')
      c.execute('INSERT INTO calendar_reminder_deliveries VALUES(1,1,500,1400,510)')
      c.execute("INSERT INTO owner_prefs VALUES('show_cn_holidays','false',1)")
      c.execute("INSERT INTO owner_prefs VALUES('unrelated','true',1)")
    snap, restored = self.folder / 'copy.sqlite', self.folder / 'restored' / 'lyra.db'
    counts = backup.backup(self.path, snap)['rows']
    self.assertEqual([counts[k] for k in downgrade_v79.PRIVATE], [1, 1])
    self.assertEqual(backup.restore(snap, restored)['rows'], counts)
    self.rollback(0, '--dry-run')
    self.rollback(2, '--yes')
    self.rollback(2, '--yes', '--force', '--export', str(snap))
    flags = ('--yes', '--force', '--export', str(self.out))
    with patch.object(downgrade_v79.os, 'fsync', side_effect=OSError('disk full')):
      self.rollback(2, *flags)
    self.assertFalse(self.out.exists())
    with closing(sqlite3.connect(self.path)) as c:
      self.assert_version(c, 80)
    self.rollback(0, *flags)
    payload = json.loads(self.out.read_text('utf-8'))
    self.assertEqual(payload['calendar_entries'][0]['location'], 'Private address')
    self.assertEqual(payload['calendar_entries'][1]['due_minute'], 540)
    self.assertEqual(payload['calendar_reminders'][0]['reminder_minutes'], 15)
    self.assertEqual(payload['calendar_reminder_deliveries'][0]['ack_at'], 510)
    self.assertEqual([r['key'] for r in payload['owner_prefs']], ['show_cn_holidays'])
    if os.name != 'nt':
      self.assertEqual(self.out.stat().st_mode & 0o777, 0o600)
    with closing(sqlite3.connect(self.path)) as c:
      self.assert_version(c, 79)
      self.assertEqual(self.shape(c), before)
      self.assertEqual(c.execute('SELECT key FROM owner_prefs').fetchall(), [('unrelated',)])
      self.assertEqual(c.execute('SELECT important,important_owner_vetoed FROM calendar_entries ORDER BY id').fetchall(),
                       [(1, 0), (0, 1)])
    with closing(db.Database(self.path)) as store:
      self.assert_version(store.conn, 80)
      self.assertEqual(self.shape(store.conn), self.current)
      self.assertEqual(store.one('SELECT count(*) FROM calendar_entry_history')[0], 2)
      self.assertEqual(store.one("SELECT seq FROM sqlite_sequence WHERE name='calendar_entries'")[0], 42)
      self.assertIsNone(store.one('SELECT 1 FROM calendar_reminders'))

  def test_aborted_migration_and_scoped_reference_checks(self):
    self.populate()
    as_v79(self.path)
    with closing(sqlite3.connect(self.path)) as c, c:
      c.execute("INSERT INTO task_history(task_id,kind,summary,created_at) VALUES(77,'created','Legacy',1)")
      before = self.shape(c)
    bad = db._schema_sql().replace('-- Calendar v80 end', 'INVALID; -- Calendar v80 end')
    with patch.object(db, '_schema_sql', return_value=bad), self.assertRaises(sqlite3.Error):
      db.Database(self.path)
    with closing(sqlite3.connect(self.path)) as c:
      self.assertEqual(self.shape(c), before)
      self.assertEqual(c.execute('PRAGMA user_version').fetchone()[0], 79)
    with closing(db.Database(self.path)) as store:
      self.assertEqual(store._version(), 80)
    with closing(sqlite3.connect(self.path)) as c, c:
      c.execute('INSERT INTO calendar_reminders VALUES(999,0,1)')
    self.rollback(2, '--yes', '--force', '--export', str(self.out))
    self.assertFalse(self.out.exists())
    with closing(sqlite3.connect(self.path)) as c, c:
      c.execute('DELETE FROM calendar_reminders')
    self.rollback(0, '--yes')

  def test_restart_catch_up_bound_and_stable_receipts(self):
    from lyra_server import config
    settings = config.validate(config.load(env={'LYRA_DATA_DIR': str(self.folder), 'LYRA_PORT': '0'}))
    now = stamp('2026-03-09T08:00')
    start = lambda: Lyra(settings, clock=lambda: now)
    app = start()
    try:
      app.init_admin('owner', api.PASSWORD, display_name='Owner')
      owner = dict(app.db.one("SELECT * FROM principals WHERE kind='owner'"))
      for lead in (0, 60):
        app.calendar_create(owner, dict(api.EVENT, reminder_minutes=lead))
      app.calendar_create(owner, dict(api.ERRAND, kind='birthday', reminder_minutes=0))
    finally:
      app.stop()
      app.db.close()
    now = stamp('2026-03-09T10:01')
    for iteration in range(3):
      app = start()
      try:
        app.sweep_once(maintenance=False)
        rows = app.calendar_reminders(owner)['reminders']
        if iteration == 0:
          notice, = rows
          self.assertEqual(notice['fire_at'], stamp('2026-03-09T10:00'))
        elif iteration == 1:
          self.assertEqual(rows, [notice])
          self.assertTrue(app.calendar_ack(owner, notice['id'])['claimed'])
        else:
          self.assertEqual(rows, [])
          self.assertFalse(app.calendar_ack(owner, notice['id'])['claimed'])
      finally:
        app.stop()
        app.db.close()
    now = stamp('2032-03-09T09:02')
    app = start()
    try:
      app.sweep_once(maintenance=False)
      notice, = app.calendar_reminders(owner)['reminders']
      self.assertEqual((notice['kind'], notice['day_date']), ('birthday', '2032-03-09'))
    finally:
      app.stop()
      app.db.close()


if __name__ == '__main__':
  unittest.main()
