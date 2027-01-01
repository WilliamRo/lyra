"""Task #465 step 1: every attachment is backed up once. Snapshots, rotation, clean-up, restore, release checks, schema 67."""

from contextlib import closing
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import sqlite3
import stat
import subprocess
import sys
import threading
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from schema_fixtures import as_v66
from test_mcp_task253 import PNG
from test_task465_large_files import MP4, LargeFileCase
from lyra_server import backup, large_files
from lyra_server.backup import BackupBusy, backups_lock, shared_names
from lyra_server.db import SCHEMA_VERSION, Database

ROOT = Path(__file__).resolve().parents[2]


def load(name, path):
  spec = importlib.util.spec_from_file_location(name, path)
  mod = importlib.util.module_from_spec(spec)
  spec.loader.exec_module(mod)
  return mod


downgrade = load('downgrade_v66', ROOT / 'scripts' / 'downgrade_v66.py')
from_v71 = load('downgrade_v70', ROOT / 'scripts' / 'downgrade_v70.py')
from_v70 = load('downgrade_v69', ROOT / 'scripts' / 'downgrade_v69.py')
from_v69 = load('downgrade_v68', ROOT / 'scripts' / 'downgrade_v68.py')
from_v68 = load('downgrade_v67', ROOT / 'scripts' / 'downgrade_v67.py')
probe_source = load('release_target_465', ROOT / 'deploy' / 'release_target.py').DB_PROBE


def sha(data):
  return hashlib.sha256(data).hexdigest()


class BackupCase(LargeFileCase):
  def setUp(self):
    super().setUp()
    self.folder = Path(self.dir) / 'backups'
    shutil.rmtree(self.folder, ignore_errors=True)
    self.tmp = Path(self.dir) / 'scratch'
    shutil.rmtree(self.tmp, ignore_errors=True)
    self.tmp.mkdir()

  def tearDown(self):
    super().tearDown()
    with self.app.db.tx() as c:
      c.execute('DELETE FROM message_attachments')
      c.execute('DELETE FROM attachments')
    shutil.rmtree(self.settings.attachments_path, ignore_errors=True)

  def small(self, data=PNG, name='a.png', mime='image/png'):
    st, res = self.o.call('POST', '/api/v1/attachments', data, {'X-Filename': name, 'Content-Type': mime})
    self.assertEqual(st, 200, res)
    return res['attachment']

  def run_backup(self, name=None, **kw):
    if name is None:
      return backup.backup(self.settings.db_path, **kw)
    return backup.backup(self.settings.db_path, out=self.folder / name, **kw)

  def blobs(self):
    return {p.name for p in (self.folder / 'files').glob('??/*')}

  def blob(self, digest):
    return self.folder / 'files' / digest[:2] / digest

  def tables(self, path):
    with closing(sqlite3.connect(path)) as c:
      return {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}

  def old_format(self, path):
    """The same snapshot the way it was written before this task: every file inside the database."""
    with closing(sqlite3.connect(path)) as c, c:
      c.execute('DROP TABLE backup_shared_files')
      c.execute('DROP TABLE backup_missing_files')
      c.execute('CREATE TABLE backup_image_bytes (id INTEGER PRIMARY KEY, content BLOB NOT NULL)')
      for aid, rel in c.execute('SELECT id, storage_relpath FROM attachments').fetchall():
        c.execute('INSERT INTO backup_image_bytes VALUES (?,?)', (aid, (self.settings.attachments_path / rel).read_bytes()))
    return path

  def probe(self, path):
    run = subprocess.run([sys.executable, '-c', probe_source, 'check', str(path), str(SCHEMA_VERSION), str(Path(self.dir) / 'avatars')],
                         capture_output=True, text=True)
    out = json.loads(run.stdout)
    return out['result'] if out['ok'] else out['reason']


# =============================================================================
# Snapshots and the shared folder
# =============================================================================

class SnapshotTests(BackupCase):
  def test_each_file_is_copied_once_and_only_when_it_is_new(self):
    movie, image = self.upload(self.o), self.small()
    self.upload(self.o, name='again.mp4')                                 # the same bytes under another name
    first = self.run_backup('one.sqlite')
    self.assertEqual((first['files'], first['files_bytes'], first['files_added'], first['missing_files']),
                     (2, len(self.data) + len(PNG), 2, []))
    self.assertEqual(self.blobs(), {movie['sha256'], image['sha256']})
    self.assertEqual(self.blob(movie['sha256']).read_bytes(), self.data)
    self.assertNotEqual(self.blob(movie['sha256']).stat().st_ino, self.path(movie['id']).stat().st_ino)       # a copy, no link
    if os.name == 'posix':
      self.assertEqual(stat.S_IMODE(self.blob(movie['sha256']).stat().st_mode), 0o600)
    self.assertNotIn('backup_image_bytes', self.tables(first['backup']))
    self.assertNotIn(self.data[40:], Path(first['backup']).read_bytes())
    with mock.patch.object(backup, '_copy_checked', side_effect=AssertionError('read again')):
      self.assertEqual(self.run_backup('two.sqlite')['files_added'], 0)
    os.truncate(self.blob(movie['sha256']), 10)                           # a copy of the wrong size is replaced at once
    self.assertEqual(self.run_backup('three.sqlite')['files_added'], 1)
    self.assertEqual(self.blob(movie['sha256']).read_bytes(), self.data)

  def test_nothing_is_copied_under_a_database_lock(self):
    self.upload(self.o)
    real, writes = backup._copy_checked, []
    def copy(*args):
      with closing(sqlite3.connect(self.settings.db_path, timeout=0)) as c, c:       # raises if anybody holds the write lock
        c.execute("INSERT OR REPLACE INTO meta(key,value) VALUES ('t465','1')")
      self.assertTrue(self.app.db.lock.acquire(blocking=False))
      self.app.db.lock.release()
      writes.append(1)
      return real(*args)
    with mock.patch.object(backup, '_copy_checked', copy):
      self.run_backup('free.sqlite')
    self.assertEqual(writes, [1])

  def test_missing_and_damaged_files_are_written_down(self):
    gone, bad, good = self.upload(self.o), self.upload(self.o, MP4 + b'2' * 50), self.small()
    self.path(gone['id']).unlink()
    self.path(bad['id']).write_bytes(MP4 + b'3' * 50)
    res = self.run_backup('holes.sqlite')
    self.assertEqual(res['missing_files'], [{'attachment_id': gone['id'], 'reason': 'missing'}, {'attachment_id': bad['id'], 'reason': 'damaged'}])
    self.assertEqual((res['files'], self.blobs()), (1, {good['sha256']}))
    self.assertEqual(self.probe(res['backup'])['files_missing'], 2)
    out = backup.restore(res['backup'], self.tmp / 'lyra.sqlite')
    self.assertEqual(out['missing_files'], [gone['id'], bad['id']])

  def test_a_file_whose_move_is_not_finished_and_one_that_was_removed(self):
    movie, removed = self.upload(self.o), self.upload(self.o, MP4 + b'x')
    final = self.path(movie['id'])
    os.replace(final, self.settings.data_path / 'incoming' / (final.stem + '.part'))
    a = self.agent(self.o, 'bk-rm')
    self.send(self.o, a.pid, [removed['id']])
    self.api(self.o, 'DELETE', f'attachments/{removed["id"]}')
    res = self.run_backup('moving.sqlite')
    self.assertEqual((res['missing_files'], self.blobs()), ([], {movie['sha256']}))
    self.assertEqual(self.probe(res['backup'])['files_missing'], 0)
    self.app.sweep_uploads()

  def test_files_that_arrive_during_the_backup_are_included(self):
    self.upload(self.o)
    real, late = backup._snapshot, []
    def snapshot(*args):
      if not late:
        late.append(self.upload(self.o, MP4 + b'late'))
        real(*args)
        raise FileNotFoundError('a widget was deleted while it was read')          # and one more try is needed
      real(*args)
    with mock.patch.object(backup, '_snapshot', snapshot):
      res = self.run_backup('late.sqlite')
    self.assertIn(late[0]['sha256'], self.blobs())
    self.assertEqual((res['files'], res['missing_files']), (2, []))

  def test_a_copy_outside_the_folder_is_complete(self):
    movie = self.upload(self.o)
    target = self.tmp / 'usb' / 'copy.sqlite'
    stray = Path(str(target) + '.files') / 'ab' / ('ab' * 32)
    stray.parent.mkdir(parents=True)
    stray.write_bytes(b'from an earlier copy')
    res = backup.backup(self.settings.db_path, out=target)
    self.assertEqual(res['files_folder'], str(target) + '.files')
    self.assertEqual([p.name for p in Path(res['files_folder']).glob('??/*')], [movie['sha256']])
    self.assertFalse(self.folder.exists())
    self.assertEqual(self.probe(target)['files_missing'], 0)
    moved = self.tmp / 'elsewhere'
    shutil.move(self.tmp / 'usb', moved)
    backup.restore(moved / 'copy.sqlite', self.tmp / 'new' / 'lyra.sqlite')
    rel = self.app.db.one('SELECT storage_relpath FROM attachments WHERE id=?', (movie['id'],))[0]
    self.assertEqual((self.tmp / 'new' / 'attachments' / rel).read_bytes(), self.data)


# =============================================================================
# Rotation, clean-up, the lock and the weekly check
# =============================================================================

class HousekeepingTests(BackupCase):
  release = 'live-20261224-465-{}-' + 'a' * 40 + '-{}.sqlite'

  def test_nightly_and_release_backups_have_their_own_limits(self):
    old = self.upload(self.o)
    for i in range(3):
      self.run_backup(self.release.format(i, 1766000000000000000 + i), release_keep=0)
    self.run_backup('by-hand.sqlite')
    for i in range(3):
      shutil.copy(self.folder / 'by-hand.sqlite', self.folder / f'lyra-2026010{i}-000000.sqlite')
    self.app.db.conn.execute('DELETE FROM attachments WHERE id=?', (old['id'],))
    self.app.db.conn.commit()
    self.path_gone = old['sha256']
    res = self.run_backup(keep=2, release_keep=2)
    self.assertEqual(sorted(res['rotated']), sorted([self.release.format(0, 1766000000000000000), 'lyra-20260100-000000.sqlite', 'lyra-20260101-000000.sqlite']))
    names = {p.name for p in self.folder.glob('*.sqlite')}
    self.assertTrue({'by-hand.sqlite', self.release.format(1, 1766000000000000001), self.release.format(2, 1766000000000000002),
                     'lyra-20260102-000000.sqlite'} <= names)
    self.assertIn(old['sha256'], self.blobs())                            # older snapshots still need it
    for name in names - {Path(res['backup']).name}:
      (self.folder / name).unlink()
    self.assertEqual(self.run_backup('last.sqlite')['files_removed'], 1)
    self.assertEqual(self.blobs(), set())

  def test_a_snapshot_that_cannot_be_read_protects_every_file(self):
    movie = self.upload(self.o)
    self.run_backup('good.sqlite')
    (self.folder / 'good.sqlite').rename(self.folder / 'kept.sqlite')
    (self.folder / 'broken.sqlite').write_bytes(b'SQLite format 3\0' + b'garbage' * 300)
    with self.app.db.tx() as c:
      c.execute('DELETE FROM attachments')
    (self.folder / 'kept.sqlite').unlink()
    res = self.run_backup('next.sqlite')
    self.assertIn('broken.sqlite', res['files_kept'])
    self.assertEqual(self.blobs(), {movie['sha256']})
    (self.folder / 'broken.sqlite').unlink()
    self.assertEqual(self.run_backup('after.sqlite')['files_removed'], 1)

  def test_clean_up_in_senate(self):
    movie = self.upload(self.o)
    self.run_backup('old.sqlite')
    os.utime(self.folder / 'old.sqlite', (1, 1))
    with self.app.db.tx() as c:
      c.execute('DELETE FROM attachments')
    self.run_backup('new.sqlite')
    view = self.app.storage_view()
    self.assertEqual((view['backup_files_count'], view['backup_files_bytes'], view['backups_count']), (1, movie['size_bytes'], 2))
    self.assertGreaterEqual(view['backups_bytes'], movie['size_bytes'])
    out = self.app.cleanup_storage('prune_backups', keep_backups=1)['cleaned']
    self.assertEqual((out['backups_removed'], out['backup_files_removed'], self.blobs()), (1, 1, set()))
    with backups_lock(self.folder), mock.patch.object(self.app, 'cleanup_storage', self.app.cleanup_storage):
      real = backup.prune_backups
      with mock.patch('lyra_server.core.prune_backups', lambda folder, keep: real(folder, keep, wait=0)):
        with self.assertRaises(large_files.ApiError) as busy:
          self.app.cleanup_storage('prune_backups')
        self.assertEqual((busy.exception.status, busy.exception.code), (409, 'backup_running'))
        self.assertEqual(self.app.cleanup_storage('all')['cleaned']['backups_removed'], 0)        # the rest still runs

  def test_one_backup_at_a_time_also_across_processes(self):
    self.folder.mkdir()
    code = ('import sys,time; sys.path.insert(0, sys.argv[1]); from pathlib import Path; from lyra_server.backup import backups_lock\n'
            'with backups_lock(Path(sys.argv[2])): print("held", flush=True); time.sleep(60)')
    other = subprocess.Popen([sys.executable, '-c', code, str(ROOT / 'server'), str(self.folder)], stdout=subprocess.PIPE, text=True)
    try:
      self.assertEqual(other.stdout.readline(), 'held\n')
      with self.assertRaises(BackupBusy), backups_lock(self.folder, wait=0.2):
        pass
      with mock.patch('lyra_server.backup.backups_lock', lambda folder: backups_lock(folder, wait=0.2)), self.assertRaises(BackupBusy):
        self.run_backup()
      self.assertEqual(list(self.folder.glob('*.sqlite')), [])
      other.kill()                                                         # the lock goes away with its owner
      other.wait()
      with backups_lock(self.folder, wait=5):
        pass
    finally:
      other.kill()
      other.wait()
      other.stdout.close()

  def test_the_weekly_check_repairs_or_sets_aside(self):
    good, repair, lost = (self.upload(self.o, MP4 + bytes([i]) * 30) for i in range(1, 4))
    self.run_backup('one.sqlite')
    for att in (repair, lost):
      self.blob(att['sha256']).write_bytes(MP4 + b'?' * 30)                # same size, wrong bytes
    self.path(lost['id']).unlink()
    self.assertEqual(self.run_backup()['weekly_check'], {'checked': 0, 'repaired': [], 'damaged': [], 'left': 0})     # all read a moment ago
    week_ago = time.time() - 8 * 86400
    for att in (good, repair, lost):
      os.utime(self.blob(att['sha256']), (week_ago, week_ago))
    with mock.patch.object(backup, 'FULL_CHECK_BUDGET_SEC', -1):
      self.assertEqual(backup._weekly_check(self.folder, Path(self.dir), self.settings.db_path, budget=-1)['left'], 3)
    res = self.run_backup()['weekly_check']
    self.assertEqual((res['checked'], res['repaired'], res['damaged'], res['left']), (3, [repair['sha256']], [lost['sha256']], 0))
    self.assertEqual(self.blob(repair['sha256']).read_bytes(), MP4 + b'\x02' * 30)
    self.assertEqual(self.blobs(), {good['sha256'], repair['sha256'], lost['sha256'] + '.damaged'})
    self.assertEqual(self.run_backup()['weekly_check']['checked'], 0)      # next in a week
    self.assertEqual(self.run_backup('later.sqlite')['missing_files'], [{'attachment_id': lost['id'], 'reason': 'missing'}])

  def test_a_release_backup_never_runs_the_weekly_check(self):
    self.upload(self.o)
    with mock.patch.object(backup, '_weekly_check', side_effect=AssertionError('too slow for a release')):
      self.run_backup(self.release.format(1, 1766000000000000001))


# =============================================================================
# Restore and the release check
# =============================================================================

class RestoreTests(BackupCase):
  def test_new_and_old_snapshots_bring_every_file_back(self):
    movie, image = self.upload(self.o), self.small()
    up = self.start(self.o)
    self.put(self.o, up['id'], 0, self.data[:100])
    snap = Path(self.run_backup('new.sqlite')['backup'])
    old = self.old_format(shutil.copy(snap, self.tmp / 'old.sqlite'))
    for source, where in ((snap, 'a'), (old, 'b')):
      db = self.tmp / where / 'lyra.sqlite'
      backup.restore(source, db)
      for att, data in ((movie, self.data), (image, PNG)):
        rel = self.app.db.one('SELECT storage_relpath FROM attachments WHERE id=?', (att['id'],))[0]
        self.assertEqual((db.parent / 'attachments' / rel).read_bytes(), data)
      self.assertEqual({t for t in self.tables(db) if t.startswith('backup_')}, set())
      with closing(Database(db)) as restored:
        self.assertEqual((restored.one('SELECT count(*) FROM attachments')[0], restored.one('SELECT count(*) FROM attachment_uploads')[0]), (2, 0))

  def test_intact_live_files_stay_and_damaged_ones_are_replaced(self):
    movie, image = self.upload(self.o), self.small()
    snap = self.run_backup('one.sqlite')['backup']
    db = self.tmp / 'lyra.sqlite'
    backup.restore(snap, db)
    files = {k: self.tmp / 'attachments' / self.app.db.one('SELECT storage_relpath FROM attachments WHERE id=?', (a['id'],))[0]
             for k, a in (('movie', movie), ('image', image))}
    kept = files['image'].stat().st_ino
    files['movie'].write_bytes(b'?' * len(self.data))
    shutil.rmtree(self.blob(image['sha256']).parent)                       # not needed: the live file is intact
    backup.restore(snap, db, force=True)
    self.assertEqual((files['movie'].read_bytes(), files['image'].stat().st_ino), (self.data, kept))

  def test_a_snapshot_without_its_files_says_what_is_wrong(self):
    movie = self.upload(self.o)
    snap = Path(self.run_backup('one.sqlite')['backup'])
    alone = shutil.copy(snap, self.tmp / 'alone.sqlite')
    with self.assertRaisesRegex(ValueError, '"files" folder next to the snapshot'):
      backup.restore(alone, self.tmp / 'x' / 'lyra.sqlite')
    self.assertFalse((self.tmp / 'x' / 'lyra.sqlite').exists())
    self.assertEqual(backup.restore(alone, self.tmp / 'x' / 'lyra.sqlite', allow_missing=True)['missing_files'], [movie['id']])
    self.blob(movie['sha256']).write_bytes(b'?' * len(self.data))
    with self.assertRaisesRegex(ValueError, 'checksum mismatch'):
      backup.restore(snap, self.tmp / 'y' / 'lyra.sqlite')
    self.assertFalse(list((self.tmp / 'y').glob('attachments/??/*')))
    with mock.patch.object(backup.shutil, 'disk_usage', return_value=shutil._ntuple_diskusage(10, 9, 1)):
      with self.assertRaisesRegex(RuntimeError, 'free disk space'):
        backup.restore(snap, self.tmp / 'z' / 'lyra.sqlite')

  def test_the_release_check_reads_both_formats(self):
    movie = self.upload(self.o)
    self.small()
    snap = Path(self.run_backup('one.sqlite')['backup'])
    old = self.old_format(shutil.copy(snap, self.tmp / 'old.sqlite'))
    self.assertEqual((self.probe(snap)['attachments'], self.probe(snap)['files_missing'], self.probe(old)['attachments']), (2, 0, 2))
    def broken(sql, *args):
      with closing(sqlite3.connect(snap)) as c, c:
        c.execute(sql, args)
      return self.probe(snap)
    self.assertIn('unexpected attachment', broken('INSERT INTO backup_shared_files VALUES (?,1)', 'f' * 64))
    self.assertIn('missing from the backup list', broken('DELETE FROM backup_shared_files WHERE sha256 IN (?,?)', 'f' * 64, movie['sha256']))
    self.assertEqual(broken('INSERT INTO backup_shared_files VALUES (?,?)', movie['sha256'], movie['size_bytes'])['attachments'], 2)
    os.truncate(self.blob(movie['sha256']), 5)
    self.assertIn('missing or truncated', self.probe(snap))
    self.blob(movie['sha256']).unlink()
    self.assertIn('missing or truncated', self.probe(snap))


# =============================================================================
# Schema 67 and the way back
# =============================================================================

class SchemaTests(BackupCase):
  def script(self, *args):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
      code = downgrade.main([str(a) for a in args])
    return code, out.getvalue(), err.getvalue()

  def to_v67(self, path):
    with redirect_stdout(io.StringIO()):
      self.assertEqual(load('downgrade_v79', ROOT / 'scripts' / 'downgrade_v79.py').main([str(path), '--yes']), 0)
      self.assertEqual(load('downgrade_v78', ROOT / 'scripts' / 'downgrade_v78.py').main([str(path), '--yes']), 0)
      self.assertEqual(load('downgrade_v77', ROOT / 'scripts' / 'downgrade_v77.py').main([str(path), '--yes']), 0)
      self.assertEqual(load('downgrade_v76', ROOT / 'scripts' / 'downgrade_v76.py').main([str(path), '--yes']), 0)
      self.assertEqual(load('downgrade_v75', ROOT / 'scripts' / 'downgrade_v75.py').main([str(path), '--yes']), 0)
      self.assertEqual(load('downgrade_v74', ROOT / 'scripts' / 'downgrade_v74.py').main([str(path), '--yes']), 0)
      self.assertEqual(load('downgrade_v73', ROOT / 'scripts' / 'downgrade_v73.py').main([str(path), '--yes']), 0)
      self.assertEqual(load('downgrade_v72', ROOT / 'scripts' / 'downgrade_v72.py').main([str(path), '--yes']), 0)
      self.assertEqual(load('downgrade_v71', ROOT / 'scripts' / 'downgrade_v71.py').main([str(path), '--yes']), 0)
      self.assertEqual(from_v71.main([str(path), '--yes']), 0)
      self.assertEqual(from_v70.main([str(path), '--yes']), 0)
      self.assertEqual(from_v69.main([str(path), '--yes']), 0)
      self.assertEqual(from_v68.main([str(path), '--yes']), 0)

  def shape(self, conn):
    return sorted((r[0], r[1], ''.join((r[2] or '').split())) for r in conn.execute(
      "SELECT type, name, sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'"))

  def test_67_66_67_66_67_without_large_files(self):
    self.small()
    self.small(b'notes', 'n.txt', 'text/plain')
    snap = self.run_backup('one.sqlite')['backup']
    copy = self.tmp / 'lyra.sqlite'
    backup.restore(snap, copy)
    with closing(Database(copy)) as db:
      current = self.shape(db.conn)
    self.to_v67(copy)
    counts = backup.row_counts(copy)
    del counts['attachment_uploads']
    code, out, _ = self.script(copy, '--dry-run')
    self.assertEqual((code, 'cannot hold: 0' in out), (0, True))
    for again in range(2):
      if again:
        self.to_v67(copy)
      self.assertEqual(self.script(copy, '--yes')[0], 0)
      with closing(sqlite3.connect(copy)) as c:
        self.assertNotIn('removed_at', {r[1] for r in c.execute('PRAGMA table_info(attachments)')})
        self.assertEqual(c.execute('PRAGMA user_version').fetchone()[0], 66)
      self.assertEqual(backup.row_counts(copy), counts)
      self.assertEqual(self.script(copy, '--yes')[0], 2)                   # it is 66 already
      with closing(Database(copy)) as db:
        db._migrate_v67(), db._migrate_v68(), db._migrate_v69(), db._migrate_v70(), db._migrate_v71(), db._migrate_v72(), db._migrate_v73(), db._migrate_v74()
        db._migrate_v75()
        db._migrate_v76()
        db._migrate_v77()
        db._migrate_v78()
        db._migrate_v79()  # safe to run again
        db._migrate_v80()
        self.assertEqual((db._version(), self.shape(db.conn)), (80, current))
    as_v66(copy)
    with closing(Database(copy)) as db:
      self.assertEqual(self.shape(db.conn), current)

  def test_the_way_back_refuses_to_lose_files_silently(self):
    a = self.agent(self.o, 'down')
    movie, big_image, gone, small = self.upload(self.o), self.upload(self.o, PNG, 'scan.png'), self.upload(self.o, MP4 + b'9'), self.small()
    only_file = self.send(self.o, a.pid, [movie['id'], gone['id']])
    mixed = self.send(self.o, a.pid, [small['id'], big_image['id']])
    self.api(self.o, 'DELETE', f'attachments/{gone["id"]}')
    copy, export = self.tmp / 'lyra.sqlite', self.tmp / 'files.json'
    backup.restore(self.run_backup('one.sqlite')['backup'], copy)
    whole = backup.row_counts(copy)
    self.to_v67(copy)
    counts = backup.row_counts(copy)
    self.assertEqual({**counts, 'atrium_bar': 0, 'guest_atrium_items': 0, 'guest_atrium_state': 0,
                      'calendar_entries': 0, 'calendar_entry_history': 0, 'calendar_entry_attachments': 0,
                      'calendar_reminders': 0, 'calendar_reminder_deliveries': 0,
                      'screen_drafts': 0, 'screen_draft_audit': 0,
                      'screen_access_eligibility': 0, 'screen_access_audit': 0, 'screen_leases': 0,
                      'widget_shares': 0, 'widget_share_media': 0,
                      'agent_wakeups': 0, 'agent_wakeup_audit': 0,
                      'external_store': 0, 'remote_files': 0, 'store_deletes': 0, 'widget_code_revisions': 0,
                      'agent_wakeup_schedules': 0, 'agent_wakeup_schedule_audit': 0}, whole)  # prior steps touch no file
    for args in (('--yes',), ('--yes', '--force'), ('--yes', '--export', export)):
      self.assertEqual(self.script(copy, *args)[0], 2)
    self.assertEqual((export.exists(), backup.row_counts(copy)), (False, counts))
    export.write_text('mine')
    self.assertEqual(self.script(copy, '--yes', '--force', '--export', export)[0], 2)      # never overwrites
    self.assertEqual((export.read_text(), backup.row_counts(copy)), ('mine', counts))
    export.unlink()
    self.assertEqual(self.script(copy, '--yes', '--force', '--export', export)[0], 0)
    if os.name == 'posix':
      self.assertEqual(stat.S_IMODE(export.stat().st_mode), 0o600)
    saved = json.loads(export.read_text('utf-8'))
    self.assertEqual({f['id']: (f['sha256'], f['message_id']) for f in saved['large_files']},
                     {movie['id']: (movie['sha256'], only_file['id']), gone['id']: (gone['sha256'], only_file['id']),
                      big_image['id']: (big_image['sha256'], mixed['id'])})
    self.assertEqual(saved['messages_given_file_names'], [only_file['id']])
    with closing(sqlite3.connect(copy)) as c:
      self.assertEqual(c.execute('SELECT id FROM attachments').fetchall(), [(small['id'],)])
      self.assertEqual(c.execute('SELECT body FROM messages WHERE id=?', (only_file['id'],)).fetchone()[0], '[File] talk.mp4\n[File] talk.mp4 (removed)')
      self.assertEqual(c.execute('SELECT body FROM messages WHERE id=?', (mixed['id'],)).fetchone()[0], '')
      self.assertEqual(c.execute('PRAGMA foreign_key_check').fetchall(), [])
    self.assertTrue(list((self.tmp / 'attachments').glob('??/*.bin')))     # the files themselves stay
    with closing(Database(copy)) as db:
      self.assertEqual(db._version(), 80)


if __name__ == '__main__':
  unittest.main()
