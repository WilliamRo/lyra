"""Calendar upgrades through REST with real permissions and storage."""
from contextlib import closing, redirect_stdout, redirect_stderr
import io
import json
from pathlib import Path
import sqlite3
import sys
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_task536_calendar as api  # noqa: E402
import test_task536_calendar_storage as storage  # noqa: E402
import downgrade_v75  # noqa: E402
from schema_fixtures import as_v75, as_v76  # noqa: E402
from lyra_server import backup, db  # noqa: E402


class CalendarUpgrades(api.ServerCase):
  setUp = api.CalendarTests.setUp
  create = api.CalendarTests.create
  patch = api.CalendarTests.patch
  restore = api.CalendarTests.restore
  history = api.CalendarTests.history

  def detail(self, row, actor=None, expected=200):
    return self.api(actor or self.admin, 'GET', f"calendar/entries/{row['id']}", expected=expected).get('entry')

  def part(self, parent, locked=0):
    return self.create(self.admin, parent_id=parent['id'], locked=locked, title='Part', notes='Separate',
                       start_minute=620, end_minute=630)

  def test_birthdays_repeat_privately_without_time_and_veto(self):
    b = self.create(self.admin, api.ERRAND, kind='birthday', day_date='2000-02-29', scope='lyra')
    self.assertEqual((b['locked'], b['start_at'], b['end_at']), (1, None, None))
    self.assertEqual(self.api(self.admin, 'GET', 'calendar?from=2027-02-28&to=2027-03-01')['entries'], [])
    leap = 'calendar?from=2028-02-29'
    self.assertEqual(self.api(self.admin, 'GET', leap)['entries'][0]['day_date'], '2028-02-29')
    self.assertEqual(self.api(self.sen, 'GET', leap)['entries'], [])
    self.detail(b, self.consul, 403)
    self.api(self.admin, 'POST', api.ENTRIES, dict(api.EVENT, kind='birthday'), 422)
    row = self.create(self.sen, api.ERRAND, important=True)
    row = self.patch(self.admin, row, important=0)['entry']
    self.assertEqual(row['important_owner_vetoed'], 1)
    for who in self.sen, self.consul:
      self.patch(who, row, 403, important=1, reason='Deadline')
      self.patch(who, row, 422, important_owner_vetoed=0, reason='Deadline')
    row = self.patch(self.admin, row, important=True)['entry']
    self.assertEqual(row['important_owner_vetoed'], 0)
    row = self.patch(self.consul, row, important=False, reason='Changed')['entry']
    self.assertEqual(self.patch(self.sen, row, important=True, reason='Deadline')['entry']['important'], 1)

  def test_hidden_parts_never_affect_visible_edit(self):
    p = self.create(self.admin, scope='lyra')
    before = self.api(self.sen, 'GET', 'calendar')
    prior = self.detail(p, self.sen)
    h = self.part(p, 1)
    self.assertEqual(self.api(self.sen, 'GET', 'calendar'), before)
    self.assertEqual(self.detail(p, self.sen), prior)
    self.detail(h, self.consul, 403)
    changed = self.patch(self.sen, p, end_minute=610, reason='Shorter')
    self.assertEqual(changed['conflicts'], [])
    self.assertEqual(self.detail(h)['start_minute'], 620)
    self.assertEqual(self.api(self.admin, 'GET', 'calendar')['review_parts'], [h['id']])
    self.assertNotIn('review_parts', self.api(self.sen, 'GET', 'calendar'))
    self.assertEqual(self.detail(p, self.sen)['children'], [])
    self.assertNotIn('Separate', json.dumps(self.history(self.sen, p)))
    self.restore(self.admin, changed['entry'])
    self.assertEqual(self.detail(h)['parent_review'], 0)

  def test_reopen_requires_an_open_parent_that_still_contains_the_part(self):
    for actor, change in [(self.sen, dict(start_minute=700, end_minute=760)),
                          (self.admin, dict(action='cancel')), (self.consul, dict(action='complete'))]:
      with self.subTest(change=change):
        parent = self.create(self.sen)
        part = self.part(parent)
        closed = self.patch(actor, part, action='complete')['entry']
        self.patch(self.admin, parent, **change)
        before = self.detail(closed)
        self.patch(actor, closed, 422, action='reopen')
        self.assertEqual(self.detail(closed), before)
        detached = self.patch(actor, closed, parent_id=None, reason='Separate appointment')['entry']
        self.assertEqual(self.patch(actor, detached, action='reopen')['entry']['status'], 'open')
    parent = self.create(self.sen)
    closed = self.patch(self.admin, self.part(parent), action='cancel')['entry']
    self.assertEqual(self.patch(self.sen, closed, action='reopen')['entry']['parent_id'], parent['id'])

  def test_owner_manual_move_rejoins_a_private_part_at_its_original_time(self):
    parent = self.create(self.sen, start_minute=810, end_minute=950)
    part = self.create(self.admin, parent_id=parent['id'], locked=1, start_minute=830, end_minute=850)
    before = self.detail(part)
    later = self.patch(self.sen, parent, start_minute=870, end_minute=1010, reason='Later slot')['entry']
    self.assertEqual(self.detail(part), dict(before, parent_review=1))
    result = self.patch(self.admin, later, action='move', start_minute=810, end_minute=950)
    self.assertEqual(result['conflicts'], [])
    self.assertEqual(self.detail(part), before)  # 13:50-14:10, no additional move or history
    self.assertEqual(self.api(self.admin, 'GET', 'calendar')['review_parts'], [])
    self.assertEqual(self.detail(parent, self.sen)['children'], [])

  def test_owner_expansion_resolves_review_without_moving_the_part(self):
    parent = self.create(self.sen)
    part = self.part(parent, locked=1)
    before = self.detail(part)
    short = self.patch(self.sen, parent, end_minute=610, reason='Shorter')['entry']
    pending = dict(before, parent_review=1)
    self.assertEqual(self.detail(part), pending)
    partial = self.patch(self.admin, short, end_minute=625)['entry']
    self.assertEqual(self.detail(part), pending)
    tomorrow = self.patch(self.admin, partial, day_date='2026-03-10', end_minute=630)['entry']
    self.assertEqual(self.detail(part), pending)
    self.assertEqual(self.api(self.admin, 'GET', 'calendar')['review_parts'], [part['id']])
    back = self.patch(self.admin, tomorrow, day_date=api.DAY, end_minute=625)['entry']
    self.assertEqual(self.detail(part), pending)
    self.patch(self.admin, back, end_minute=630)
    self.assertEqual(self.detail(part), before)  # includes version, original time and history
    self.assertEqual(self.api(self.admin, 'GET', 'calendar')['review_parts'], [])
    busy = self.api(self.admin, 'GET', 'calendar/free-busy')['entries']
    self.assertEqual([e['id'] for e in busy], [parent['id']])

  def test_review_part_reserves_time_only_for_owner(self):
    for day, change in [('2026-03-09', dict(end_minute=610)), ('2026-03-10', dict(action='cancel')),
                        ('2026-03-11', dict(action='complete')), ('2026-03-12', dict(day_date='2026-03-14'))]:
      with self.subTest(change=change):
        parent = self.create(self.sen, day_date=day)
        part = self.create(self.admin, day_date=day, parent_id=parent['id'], locked=1,
                           title='Private part', start_minute=620, end_minute=630)
        result = self.patch(self.sen, parent, reason='New plan', **change)
        self.assertEqual(result['conflicts'], [])
        probe = dict(day_date=day, start_minute=621, end_minute=629)
        for actor in (self.sen, self.consul, self.admin):
          owner = actor is self.admin
          listing = self.api(actor, 'GET', 'calendar?from='+day)
          busy = self.api(actor, 'GET', 'calendar/free-busy?from='+day)['entries']
          conflicts = self.api(actor, 'POST', 'calendar/conflicts', probe)['conflicts']
          self.assertEqual([e['id'] for e in conflicts], [part['id']] if owner else [])
          self.assertEqual([e['id'] for e in busy],
                           ([parent['id']] if 'end_minute' in change else []) + ([part['id']] if owner else []))
          parts = [e for e in listing['entries'] if e.get('parent_id')]
          if owner:
            self.assertEqual([(e['id'], e['parent_review']) for e in parts], [(part['id'], 1)])
            self.assertIn(part['id'], listing['review_parts'])
          else:
            self.assertFalse(parts)
            self.assertNotIn('review_parts', listing)
            self.assertNotIn('Private part', json.dumps(listing))
            self.assertFalse(any(e.get('busy_only') for e in listing['entries']))
            self.assertEqual(self.detail(parent, actor)['children'], [])
            self.detail(part, actor, 403)
        booked = self.api(self.admin, 'POST', api.ENTRIES, dict(api.EVENT, **probe), 201)
        self.assertEqual([e['id'] for e in booked['conflicts']], [part['id']])
        reverse = self.api(self.admin, 'POST', 'calendar/conflicts', dict(probe, entry_id=part['id']))
        self.assertEqual([e['id'] for e in reverse['conflicts']], [booked['entry']['id']])

  def test_start_edge_resize_and_put_back_leave_visible_parts_unchanged(self):
    parent = self.create(self.sen)
    part = self.part(parent)
    before = self.detail(part)
    earlier = self.patch(self.sen, parent, start_minute=570, reason='More setup time')['entry']
    self.assertEqual(self.detail(part), before)
    restored = self.restore(self.admin, earlier)['entry']
    self.assertEqual(self.detail(part), before)
    later = self.patch(self.admin, restored, start_minute=620)['entry']
    self.patch(self.consul, later, 422, start_minute=621, reason='Shorter')
    self.assertEqual(self.detail(later)['version'], later['version'])
    self.assertEqual(self.detail(part), before)  # no move, version bump or history

  def test_other_resizes_shift_parts_by_the_start_delta(self):
    parent = self.create(self.sen)
    part = self.part(parent)
    for change, day, start in [
        (dict(start_minute=610, end_minute=700), api.DAY, 630),
        (dict(end_minute=690), api.DAY, 630),
        (dict(day_date='2026-03-10', start_minute=600), '2026-03-10', 620)]:
      with self.subTest(change=change):
        parent = self.patch(self.admin, parent, **change)['entry']
        current = self.detail(part)
        self.assertEqual((current['day_date'], current['start_minute'], current['end_minute']),
                         (day, start, start + 10))

  def test_start_edge_can_cross_a_private_part_without_disclosing_it(self):
    parent = self.create(self.sen)
    part = self.part(parent, locked=1)
    changed = self.patch(self.sen, parent, start_minute=640, reason='Less setup time')
    self.assertEqual(changed['conflicts'], [])
    self.assertEqual(self.detail(parent, self.consul)['children'], [])
    self.assertNotIn('review_parts', self.api(self.sen, 'GET', 'calendar'))
    self.assertEqual(self.api(self.admin, 'GET', 'calendar')['review_parts'], [part['id']])
    child = self.detail(part)
    self.assertEqual((child['start_minute'], child['end_minute'], child['parent_review']), (620, 630, 1))
    self.patch(self.admin, changed['entry'], start_minute=600)
    self.assertEqual(self.detail(part)['parent_review'], 0)

  def test_parent_privacy_and_one_level_and_relative_delta(self):
    p = self.create(self.sen)
    h = self.part(p)
    for parent in (h, self.create(self.sen, api.ERRAND)):
      self.api(self.admin, 'POST', api.ENTRIES, dict(api.EVENT, parent_id=parent['id']), 422)
    self.patch(self.admin, p, 422, parent_id=h['id'])
    self.patch(self.admin, p, 422, end_minute=610)
    self.assertEqual(self.detail(p, self.sen)['children'][0]['id'], h['id'])
    changed = self.patch(self.consul, p, start_minute=700, end_minute=760,
                         day_date='2026-03-10', reason='Later')['entry']
    child = self.detail(h)
    self.assertEqual(child['start_minute'], 720)
    self.assertEqual(self.patch(self.admin, child, start_minute=722)['conflicts'], [])
    self.restore(self.admin, changed)
    child = self.detail(h)
    self.assertEqual((child['start_minute'], child['day_date']), (622, api.DAY))
    self.assertEqual(len(self.api(self.consul, 'GET', 'calendar/free-busy')['entries']), 1)
    conflicts = self.api(self.sen, 'POST', api.ENTRIES, dict(api.EVENT, title='Overlap'), 201)['conflicts']
    self.assertEqual([r['id'] for r in conflicts], [p['id']])
    self.patch(self.admin, self.detail(p), action='lock')
    self.detail(h, self.sen, 403)
    listed = self.api(self.sen, 'GET', 'calendar')
    self.assertNotIn('Separate', json.dumps(listed))
    self.assertEqual(sum(bool(r.get('busy_only')) for r in listed['entries']), 1)

  def upload(self, client, filename='chart.gif'):
    code, data = client.call('POST', '/api/v1/attachments', b'GIF89a', {'X-Filename': filename})
    self.assertEqual(code, 200, data)
    return data['attachment']['id']

  def test_file_history_records_only_actual_changes_and_hides_private_intervals(self):
    a, b, c = [self.upload(self.sen, name + '.gif') for name in ('first', 'kept', 'new')]
    row = self.create(self.sen, attachment_ids=[a, b])
    row = self.patch(self.sen, row, attachment_ids=[b, c], reason='Replace chart')['entry']
    self.patch(self.sen, row, 422, attachment_ids=[c, b], reason='Same files')
    row = self.patch(self.admin, row, title='Revised', attachment_ids=[b, c])['entry']
    shared = self.history(self.consul, row)
    self.assertEqual([(h['files_added'], h['files_removed']) for h in shared], [
      (['first.gif', 'kept.gif'], []), (['new.gif'], ['first.gif']), ([], [])])
    self.assertEqual(self.detail(row, self.sen)['history'], shared)
    locked = self.patch(self.admin, row, action='lock')['entry']
    private = self.upload(self.admin, 'private.gif')
    locked = self.patch(self.admin, locked, attachment_ids=[private])['entry']
    for actor in (self.sen, self.consul):
      self.api(actor, 'GET', f"{api.ENTRIES}/{row['id']}/history", expected=403)
    opened = self.patch(self.admin, locked, locked=0, attachment_ids=[])['entry']
    history = self.history(self.admin, opened)
    self.assertEqual(history[-2]['files_added'], ['private.gif'])
    self.assertEqual(history[-2]['files_removed'], ['kept.gif', 'new.gif'])
    self.assertEqual(history[-1]['files_removed'], ['private.gif'])
    for actor in (self.sen, self.consul):
      self.assertEqual(self.history(actor, opened), shared)
      self.assertEqual(self.detail(opened, actor)['history'], shared)

  def test_files_private_gc_relock_and_history(self):
    aid = self.upload(self.sen)
    entry = self.create(self.sen, attachment_ids=[aid], notes='x'*16384)
    for who, status in [(self.sen, 200), (self.consul, 200), (self.plain, 403), (self.admin, 200)]:
      self.assertEqual(who.call('GET', f'/api/v1/attachments/{aid}?metadata=1')[0], status)
    preview = self.api(self.sen, 'GET', 'calendar')['entries'][0]
    self.assertEqual((len(preview['notes_preview']), preview['attachment_count']), (120, 1))
    self.assertFalse({'notes','attachments','history'} & preview.keys())
    self.assertEqual(preview['last_non_owner_change']['actor_id'], self.sen.pid)
    moved = self.patch(self.admin, entry, start_minute=605)['entry']
    detail = self.detail(moved)
    self.assertNotIn('notes', detail['history'][-1]['before'])
    self.assertNotIn('notes', detail['history'][-1]['after'])
    self.assertEqual(len(detail['notes']), 16384)
    self.assertEqual(detail['attachments'][0]['id'], aid)
    locked = self.patch(self.admin, moved, action='lock')['entry']
    for who in (self.sen, self.consul, self.plain):
      for suffix in ('', '?thumb=1', '?metadata=1', '?view=1'):
        self.assertEqual(who.call('GET', f'/api/v1/attachments/{aid}'+suffix)[0], 403)
    self.api(self.sen, 'POST', api.ENTRIES, dict(api.EVENT, attachment_ids=[aid]), 403)
    with self.app.db.tx() as c:
      c.execute('UPDATE attachments SET created_at=1 WHERE id=?', (aid,))
      self.app.sweep_orphan_attachments(c, self.clock())
    self.app.cleanup_storage('sweep_orphans', orphan_grace_sec=0)
    self.assertEqual(self.admin.call('GET', f'/api/v1/attachments/{aid}')[0], 200)
    self.patch(self.admin, locked, attachment_ids=[])
    with self.app.db.tx() as c:
      self.app.sweep_orphan_attachments(c, self.clock())
      self.assertIsNone(c.execute('SELECT 1 FROM attachments WHERE id=?', (aid,)).fetchone())
    self.assertEqual(self.history(self.admin, locked)[-1]['files_removed'], ['chart.gif'])

  def test_independent_chat_binding_and_hidden_parent(self):
    aid = self.upload(self.admin)
    self.api(self.admin, 'POST', 'messages', dict(to=self.plain.pid, body='Chart', attachment_ids=[aid]), 200)
    entry = self.create(self.admin, attachment_ids=[aid])
    self.assertEqual(self.plain.call('GET', f'/api/v1/attachments/{aid}')[0], 200)
    self.detail(entry, self.plain, 403)
    p = self.create(self.admin)
    part = self.create(self.admin, parent_id=p['id'], locked=0, attachment_ids=[self.upload(self.admin)])
    fid = self.detail(part)['attachments'][0]['id']
    self.assertEqual(self.sen.call('GET', f'/api/v1/attachments/{fid}')[0], 403)
    self.patch(self.admin, p, locked=0)
    self.assertEqual(self.sen.call('GET', f'/api/v1/attachments/{fid}')[0], 200)
    self.assertEqual(self.history(self.admin, part)[0]['files_added'], ['chart.gif'])
    self.assertEqual(self.history(self.sen, part), [])


class UpgradeStorage(unittest.TestCase):
  setUp = storage.CalendarStorageTests.setUp
  shape = storage.CalendarStorageTests.shape
  populate = storage.CalendarStorageTests.populate
  assert_version = storage.CalendarStorageTests.assert_version

  def test_migration_checks_calendar_references_independently_of_legacy_history(self):
    self.populate()
    as_v75(self.path)
    with closing(sqlite3.connect(self.path)) as c, c:
      c.execute('PRAGMA foreign_keys=OFF')
      c.execute("INSERT INTO task_history(task_id,kind,summary,created_at) VALUES(77,'created','Legacy',1)")
      c.execute('UPDATE calendar_entries SET updated_by=77 WHERE id=1')
    with self.assertRaisesRegex(RuntimeError, 'foreign key check in calendar_entries'):
      db.Database(self.path)
    with closing(sqlite3.connect(self.path)) as c, c:
      self.assertEqual(c.execute('PRAGMA user_version').fetchone()[0], 75)
      self.assertNotIn('important', {r[1] for r in c.execute('PRAGMA table_info(calendar_entries)')})
      c.execute('UPDATE calendar_entries SET updated_by=1 WHERE id=1')
    with closing(db.Database(self.path)) as store:
      self.assertEqual(store._version(), 77)
      self.assertEqual(store.conn.execute('PRAGMA foreign_keys').fetchone()[0], 1)
      self.assertEqual(store.one('SELECT count(*) FROM calendar_entry_history')[0], 2)
      self.assertEqual([r[0] for r in store.all('PRAGMA foreign_key_check')], ['task_history'])

  def downgrade(self, expected, *args):
    output = io.StringIO()
    with redirect_stdout(output), redirect_stderr(output):
      code = downgrade_v75.main([str(self.path), *args])
    self.assertEqual(code, expected, output.getvalue())

  def test_downgrade_preserves_unrelated_legacy_history(self):
    self.populate()
    as_v75(self.path)
    with closing(sqlite3.connect(self.path)) as c, c:
      c.execute('PRAGMA foreign_keys=OFF')
      c.execute("INSERT INTO task_history(task_id,kind,summary,created_at) VALUES(77,'created','Legacy',1)")
      c.execute("INSERT INTO screen_drafts(conversation_id,author_id,text,status,created_at,updated_at,expires_at) "
                "VALUES(1,1,'Draft fixture','open',1,1,86401)")
      c.execute("INSERT INTO screen_draft_audit(actor_id,outcome,created_at) VALUES(1,'created',1)")
    with closing(db.Database(self.path)) as store:
      self.assertEqual(store._version(), 77)
    as_v76(self.path)
    self.downgrade(0, '--dry-run')
    self.downgrade(0, '--yes', '--force', '--export', str(self.out))
    export = json.loads(self.out.read_text('utf8'))
    self.assertEqual(export['schema_version'], 76)
    self.assertEqual(len(export['calendar_entries']), 2)
    self.assertNotIn('Draft fixture', json.dumps(export))
    with closing(sqlite3.connect(self.path)) as c:
      self.assertEqual(c.execute('PRAGMA user_version').fetchone()[0], 75)
      self.assertEqual(c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0], '75')
      self.assertEqual(c.execute('SELECT text FROM screen_drafts').fetchall(), [('Draft fixture',)])
      self.assertEqual(c.execute('SELECT outcome FROM screen_draft_audit').fetchall(), [('created',)])
      self.assertEqual(c.execute('SELECT task_id,summary FROM task_history').fetchall(), [(77, 'Legacy')])
      self.assertEqual([r[0] for r in c.execute('PRAGMA foreign_key_check')], ['task_history'])
      self.assertEqual(c.execute('SELECT count(*) FROM calendar_entry_history').fetchone()[0], 2)

  def test_downgrade_rejects_broken_calendar_references_before_export(self):
    self.populate()
    as_v76(self.path)
    for sql in ("UPDATE calendar_entries SET updated_by=77 WHERE id=1",
                "INSERT INTO calendar_entry_history(entry_id,actor_id,action,after_json,created_at) "
                "VALUES(77,1,'create','{}',1)",
                "INSERT INTO calendar_entry_attachments VALUES(1,77,1,1)"):
      with self.subTest(sql=sql):
        with closing(sqlite3.connect(self.path)) as c, c:
          c.execute('PRAGMA foreign_keys=OFF')
          c.execute(sql)
        self.downgrade(2, '--dry-run')
        self.downgrade(2, '--yes', '--force', '--export', str(self.out))
        self.assertFalse(self.out.exists())
        with closing(sqlite3.connect(self.path)) as c, c:
          self.assertEqual(c.execute('PRAGMA user_version').fetchone()[0], 76)
          self.assertEqual(len(c.execute('PRAGMA foreign_key_check').fetchall()), 1)
          c.execute('UPDATE calendar_entries SET updated_by=1 WHERE id=1')
          c.execute('DELETE FROM calendar_entry_history WHERE entry_id=77')
          c.execute('DELETE FROM calendar_entry_attachments WHERE attachment_id=77')

  def test_downgrade_rolls_back_on_broken_rebuilt_reference(self):
    self.populate()
    as_v76(self.path)
    with closing(sqlite3.connect(self.path)) as c:
      before = self.shape(c)
    revert = downgrade_v75.revert

    def broken(c):
      revert(c)
      c.execute('UPDATE calendar_entries SET updated_by=77 WHERE id=1')

    with mock.patch.object(downgrade_v75, 'revert', broken):
      self.downgrade(2, '--yes', '--force', '--export', str(self.out))
    with closing(sqlite3.connect(self.path)) as c:
      self.assert_version(c, 76)
      self.assertEqual(self.shape(c), before)
      self.assertEqual(c.execute('SELECT updated_by FROM calendar_entries WHERE id=1').fetchone()[0], 1)

  def test_roundtrip_private_export_and_atomic_failure(self):
    self.populate()
    (self.folder/'attachments'/'61').mkdir(parents=True, exist_ok=True)
    (self.folder/'attachments'/'61/0f5a.gif').write_bytes(b'GIF89a')
    with closing(db.Database(self.path)) as store, store.tx() as c:
      c.execute("UPDATE calendar_entries SET important=1, notes=? WHERE id=1", ('a'*16384,))
      c.execute("UPDATE calendar_entries SET kind='birthday' WHERE id=2")
      c.execute("INSERT INTO attachments(uploader_id,sha256,mime_type,filename,size_bytes,storage_relpath,created_at) "
                "VALUES(1,?,'image/gif','example.gif',6,'61/0f5a.gif',1)", ('610f5ae4d76e332636a17bd357fd6ce99029316a99d320280d4d77a746bf29e8',))
      c.execute('INSERT INTO calendar_entry_attachments VALUES(1,1,1,1)')
    snap = self.folder/'copy'
    self.assertEqual(backup.backup(self.path, snap)['rows']['calendar_entry_attachments'], 1)
    restored = self.folder/'restore'/'copy'
    self.assertEqual(backup.restore(snap, restored)['rows']['calendar_entry_attachments'], 1)
    as_v76(self.path)
    with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
      args = [str(self.path), '--yes']
      self.assertEqual(downgrade_v75.main(args), 2)
      self.assertEqual(downgrade_v75.main(args+['--force','--export',str(self.out)]), 0)
    data = json.loads(self.out.read_text('utf8'))
    self.assertEqual(data['calendar_entries'][1]['kind'], 'birthday')
    self.assertEqual(data['calendar_entries'][0]['notes'], 'a'*16384)
    self.assertEqual(data['calendar_entry_attachments'][0]['attachment_id'], 1)
    bad = db._schema_sql().replace('-- Calendar v76 end', 'SELECT * FROM missing_table;\n-- Calendar v76 end')
    with mock.patch.object(db, '_schema_sql', return_value=bad), self.assertRaises(sqlite3.OperationalError):
      db.Database(self.path)
    with closing(sqlite3.connect(self.path)) as c:
      self.assert_version(c, 75)
      self.assertEqual(c.execute('SELECT length(notes) FROM calendar_entries').fetchall(), [(2000,)])
    with closing(db.Database(self.path)) as store:
      self.assert_version(store.conn, 77)
      self.assertEqual(self.shape(store.conn), self.current)
      self.assertEqual(store.one("SELECT seq FROM sqlite_sequence WHERE name='calendar_entries'")[0], 2)
      self.assertEqual(store.one('SELECT count(*) FROM calendar_entry_history')[0], 2)


if __name__ == '__main__':
  unittest.main()
