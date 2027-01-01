"""Calendar storage, offline v73 compatibility and private export (Task #536)."""
from contextlib import closing, redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


TESTS = Path(__file__).resolve().parent
SCRIPTS = TESTS.parents[1] / 'scripts'
sys.path[:0] = [str(TESTS.parent), str(TESTS), str(SCRIPTS)]
import downgrade_v73 as downgrade  # noqa: E402
from lyra_server import backup, db  # noqa: E402
from schema_fixtures import as_v73, as_v74  # noqa: E402


class CalendarStorageTests(unittest.TestCase):
  def setUp(self):
    tmp = tempfile.TemporaryDirectory()
    self.addCleanup(tmp.cleanup)
    self.folder = Path(tmp.name)
    self.path = self.folder / 'example.sqlite'
    self.out = self.folder / 'private.json'
    with closing(db.Database(self.path)) as store:
      store.conn.execute("INSERT INTO principals(id,kind,display_name,status,created_at) "
                         "VALUES(1,'owner','Owner','admitted',1)")
      self.current = self.shape(store.conn)

  def shape(self, c):
    return {tuple(r) for r in c.execute("SELECT type,name,tbl_name,sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'")}

  def assert_version(self, c, version):
    self.assertEqual(c.execute('PRAGMA user_version').fetchone()[0], version)
    self.assertEqual(c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0], str(version))
    self.assertIsNone(c.execute('PRAGMA foreign_key_check').fetchone())
    self.assertEqual(c.execute('PRAGMA integrity_check').fetchone()[0], 'ok')

  def command(self, expected, *args):
    buf = io.StringIO()
    with redirect_stdout(buf), redirect_stderr(buf):
      code = downgrade.main([str(self.path), *args])
    self.assertEqual(code, expected, buf.getvalue())
    self.assertNotIn('Private fixture', buf.getvalue())

  def test_migration_fresh_parity_idempotence_and_offline_empty_round_trip(self):
    self.assertEqual(db.SCHEMA_VERSION, 80)
    as_v73(self.path)
    with closing(sqlite3.connect(self.path)) as c:
      before = self.shape(c)
      self.assert_version(c, 73)
    self.command(2, '--yes')
    for _ in range(2):
      with closing(db.Database(self.path)) as store:
        self.assertEqual(store.one('PRAGMA temp_store')[0], 2)
        self.assert_version(store.conn, 80)
        self.assertEqual(self.shape(store.conn), self.current)
        store._migrate_v74()
        store._migrate_v75()
        store._migrate_v76()
        store._migrate_v77()
        store._migrate_v78()
        store._migrate_v79()
        store._migrate_v80()
        self.assertEqual(self.shape(store.conn), self.current)
      as_v74(self.path)
      p = subprocess.run([sys.executable, '-B', str(SCRIPTS / 'downgrade_v73.py'), str(self.path), '--yes'],
                         capture_output=True, timeout=30)
      self.assertEqual(p.returncode, 0, p.stderr)
      with closing(sqlite3.connect(self.path)) as c:
        self.assert_version(c, 73)
        self.assertEqual(self.shape(c), before)
        self.assertEqual(c.execute('SELECT id FROM principals').fetchall(), [(1,)])

  def test_failed_ddl_leaves_no_partial_calendar(self):
    as_v73(self.path)
    ddl = db._schema_sql().replace('-- Calendar v74 end', 'SELECT * FROM missing_table;\n-- Calendar v74 end')
    with patch.object(db, '_schema_sql', return_value=ddl), self.assertRaises(sqlite3.OperationalError):
      db.Database(self.path)
    with closing(sqlite3.connect(self.path)) as c:
      self.assert_version(c, 73)
      self.assertFalse(c.execute("SELECT 1 FROM sqlite_master WHERE name LIKE '%calendar%'").fetchall())
    with closing(db.Database(self.path)) as store:
      self.assertEqual(self.shape(store.conn), self.current)

  def populate(self):
    with closing(db.Database(self.path)) as store, store.tx() as c:
      c.execute("INSERT INTO conversations(id,kind,dm_pair_key,created_at) VALUES(1,'owner_agent','fixture',1)")
      c.execute("INSERT INTO messages(id,conversation_id,sender_id,recipient_id,body,mode,priority,state,created_at) "
                "VALUES(1,1,1,1,'fixture','queue',0,'delivered',1)")
      c.execute("INSERT INTO projects(id,slug,name,created_at,updated_at) VALUES(1,'fixture','Fixture',1,1)")
      c.execute("INSERT INTO tasks(id,project_id,title,created_at,updated_at) VALUES(1,1,'Fixture',1,1)")
      c.execute("""INSERT INTO calendar_entries
                   (kind,scope,locked,title,notes,day_date,timezone,start_minute,end_minute,start_at,end_at,
                    created_by,updated_by,source_conversation_id,source_message_id,source_task_id,created_at,updated_at)
                   VALUES ('event','personal',1,'Private fixture','?','2028-02-29','UTC',0,1440,1835395200,1835481600,
                           1,1,1,1,1,1,1),
                          ('errand','lyra',0,'Shopping','','2028-02-29','Europe/Rome',NULL,NULL,NULL,NULL,1,1,1,1,1,1,1)
                """)
      c.execute("""INSERT INTO calendar_entry_history
                   (entry_id,actor_id,action,reason,before_json,after_json,source_conversation_id,
                    source_message_id,source_task_id,created_at)
                   VALUES (1,1,'create','',NULL,'{"title":"Private fixture"}',1,1,1,1),
                          (1,1,'update','note','{"notes":""}','{"notes":"?"}',1,1,1,2)""")
      return {t: [dict(r) for r in c.execute(f'SELECT * FROM {t} ORDER BY id')] for t in downgrade.TABLES}

  def test_event_errand_constraints_and_source_deletion(self):
    self.populate()
    with closing(db.Database(self.path)) as store, store.tx() as c:
      for col, value in [('day_date', '2028-02-30'), ('day_date', '2028-2-29'), ('timezone', ''),
                         ('kind', 'errand'), ('kind', 'todo'), ('scope', 'group'), ('locked', 2),
                         ('status', 'active'), ('title', ''), ('title', ' lead'), ('title', 'a\nb'),
                         ('title', 'a\x00b'), ('title', 'a'*161), ('notes', 'a'*16385), ('version', 0),
                         ('start_minute', -1), ('start_minute', 1.1), ('end_minute', 0),
                         ('start_minute', 1440), ('end_minute', 1441), ('end_at', 1835395200),
                         ('last_move_reason', 'x'*241), ('created_by', 9), ('source_message_id', 9)]:
        with self.subTest(col=col, value=str(value)[:15]), self.assertRaises(sqlite3.IntegrityError):
          c.execute(f'UPDATE calendar_entries SET {col}=? WHERE id=1', (value,))
      for col in ('start_minute', 'end_minute', 'start_at', 'end_at'):
        for eid, value in ((1, None), (2, 10)):
          with self.subTest(col=col, eid=eid), self.assertRaises(sqlite3.IntegrityError):
            c.execute(f'UPDATE calendar_entries SET {col}=? WHERE id=?', (value, eid))
      for table in ('messages', 'tasks', 'conversations'):
        c.execute(f'DELETE FROM {table} WHERE id=1')
      for table in downgrade.TABLES:
        rows = c.execute(f'SELECT source_message_id, source_conversation_id, source_task_id FROM {table}')
        self.assertEqual([tuple(r) for r in rows], [(None, None, None)] * 2)
      c.execute('DELETE FROM calendar_entries WHERE id=1')
      self.assertEqual(c.execute('SELECT count(*) FROM calendar_entry_history').fetchone()[0], 0)

  def test_history_is_append_only(self):
    self.populate()
    with closing(db.Database(self.path)) as store, store.tx() as c:
      for op in ("UPDATE calendar_entry_history SET reason='replacement'",
                 'UPDATE calendar_entry_history SET source_message_id=NULL',
                 'DELETE FROM calendar_entry_history'):
        with self.subTest(op=op), self.assertRaisesRegex(sqlite3.IntegrityError, 'append-only'):
          c.execute(op)
      self.assertEqual(c.execute('SELECT count(*) FROM calendar_entry_history').fetchone()[0], 2)

  def test_offline_export_preserves_every_column_and_private_backup(self):
    expected = self.populate()
    with self.assertRaises(AssertionError):
      as_v73(self.path)
    snap, dest = self.folder / 'snapshot.sqlite', self.folder / 'restored' / 'db.sqlite'
    counts = backup.backup(self.path, snap)['rows']
    self.assertEqual((counts['calendar_entries'], counts['calendar_entry_history']), (2, 2))
    self.assertEqual(backup.restore(snap, dest)['rows'], counts)
    with closing(db.Database(dest)) as store:
      for table, rows in expected.items():
        self.assertEqual([dict(r) for r in store.all(f'SELECT * FROM {table} ORDER BY id')], rows)
    as_v74(self.path)
    for entry in expected["calendar_entries"]:
      for k in ("important", "important_owner_vetoed", "parent_id", "parent_review",
                "critical", "location", "due_minute", "last_move_from_due_minute"):
        entry.pop(k)
    self.command(0, '--dry-run', '--force', '--export', str(self.out))
    for opts in ([], ['--force'], ['--export', str(self.out)]):
      self.command(2, '--yes', *opts)
    self.assertFalse(self.out.exists())
    self.command(2, '--yes', '--force', '--export', str(snap))
    with patch.object(downgrade.os, 'fsync', side_effect=OSError('simulated write failure')):
      self.command(2, '--yes', '--force', '--export', str(self.out))
    self.assertFalse(self.out.exists())
    with closing(sqlite3.connect(self.path)) as c:
      self.assert_version(c, 74)
    self.command(0, '--yes', '--force', '--export', str(self.out))
    export = json.loads(self.out.read_text(encoding='utf-8'))
    self.assertEqual(export, {'schema_version': 74, 'meta': {}, 'sqlite_sequence': dict.fromkeys(expected, 2), **expected})
    if os.name == 'posix':
      self.assertEqual(self.out.stat().st_mode & 0o777, 0o600)
    with closing(sqlite3.connect(self.path)) as c:
      self.assert_version(c, 73)
      self.assertFalse(c.execute("SELECT 1 FROM sqlite_master WHERE name LIKE '%calendar%'").fetchall())
      self.assertEqual(c.execute('SELECT body FROM messages').fetchone()[0], 'fixture')
    with closing(db.Database(self.path)) as store:
      self.assertEqual(self.shape(store.conn), self.current)
      for t in expected:
        self.assertEqual(store.one(f'SELECT count(*) FROM {t}')[0], 0)

  def test_native_pin_export_never_copies_other_metadata(self):
    pref = '{"pinned":true}'
    with closing(db.Database(self.path)) as store:
      store.conn.execute("INSERT INTO meta VALUES ('atrium_native_calendar', ?)", (pref,))
    as_v74(self.path)
    self.command(2, '--yes')
    self.command(0, '--yes', '--force', '--export', str(self.out))
    data = json.loads(self.out.read_text(encoding='utf-8'))
    self.assertEqual(data['meta'], {'atrium_native_calendar': pref})
    with closing(sqlite3.connect(self.path)) as c:
      self.assert_version(c, 73)
      self.assertIsNone(c.execute("SELECT 1 FROM meta WHERE key='atrium_native_calendar'").fetchone())
      self.assertIsNotNone(c.execute("SELECT 1 FROM meta WHERE key='account_secret'").fetchone())
