#!/usr/bin/env python3
"""Offline v80 -> v79. Stop Lyra and back up the database first.

Keep all entries, history and attachments. Critical projects to Important.
Export private reminders, deliveries, holiday preference and new entry fields
before dropping them. Restore the full backup to recover the original v80 state.
"""
import argparse
import json
import os
from pathlib import Path
import sqlite3
import stat
import sys


KEEP = ('calendar_entries', 'calendar_entry_history', 'calendar_entry_attachments')
PRIVATE = ('calendar_reminders', 'calendar_reminder_deliveries')
TABLES = KEEP + PRIVATE
NEW_DATA = "critical=1 OR location<>'' OR due_minute IS NOT NULL OR last_move_from_due_minute IS NOT NULL"
PREF = "SELECT * FROM owner_prefs WHERE key='show_cn_holidays'"
V79 = """CREATE TABLE IF NOT EXISTS calendar_entries (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  kind TEXT NOT NULL CHECK (kind IN ('event','errand','birthday')),
  scope TEXT NOT NULL CHECK (scope IN ('personal','lyra')),
  locked INTEGER NOT NULL CHECK (locked IN (0,1)),
  title TEXT NOT NULL CHECK (length(title) BETWEEN 1 AND 160 AND trim(title)=title
    AND instr(title,char(0))=0 AND title NOT GLOB ('*[' || char(1) || '-' || char(31) || char(127) || '-' || char(159) || ']*')),
  notes TEXT NOT NULL DEFAULT '' CHECK (length(notes)<=16384),
  day_date TEXT NOT NULL CHECK (date(day_date,'+0 days') IS day_date),
  start_minute INTEGER,
  end_minute INTEGER,
  timezone TEXT NOT NULL CHECK (length(timezone)>0),
  start_at REAL,
  end_at REAL,
  status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open','done','cancelled')),
  done_at REAL,
  cancelled_at REAL,
  created_by INTEGER NOT NULL REFERENCES principals(id),
  updated_by INTEGER NOT NULL REFERENCES principals(id),
  source_conversation_id INTEGER REFERENCES conversations(id) ON DELETE SET NULL,
  source_message_id INTEGER REFERENCES messages(id) ON DELETE SET NULL,
  source_task_id INTEGER REFERENCES tasks(id) ON DELETE SET NULL,
  last_move_by INTEGER REFERENCES principals(id),
  last_move_from_day TEXT,
  last_move_from_start INTEGER,
  last_move_from_end INTEGER,
  last_move_from_timezone TEXT,
  last_move_reason TEXT NOT NULL DEFAULT '' CHECK (length(last_move_reason)<=240),
  last_move_at REAL,
  version INTEGER NOT NULL DEFAULT 1 CHECK (version>=1),
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL,
  important INTEGER NOT NULL DEFAULT 0 CHECK (important IN (0,1)),
  important_owner_vetoed INTEGER NOT NULL DEFAULT 0 CHECK (important_owner_vetoed IN (0,1)),
  parent_id INTEGER REFERENCES calendar_entries(id) ON DELETE SET NULL,
  parent_review INTEGER NOT NULL DEFAULT 0 CHECK (parent_review IN (0,1)),
  CHECK (important + important_owner_vetoed <= 1),
  CHECK (parent_id IS NULL OR (kind='event' AND parent_id<>id)),
  CHECK ((kind='event' AND typeof(start_minute)='integer' AND typeof(end_minute)='integer'
          AND start_minute BETWEEN 0 AND 1439 AND end_minute BETWEEN start_minute+1 AND 1440
          AND typeof(start_at)='real' AND typeof(end_at)='real' AND end_at>start_at)
      OR (kind IN ('errand','birthday') AND start_minute IS NULL AND end_minute IS NULL AND start_at IS NULL AND end_at IS NULL))
);
CREATE INDEX IF NOT EXISTS ix_calendar_day ON calendar_entries(day_date, start_minute, id);
CREATE INDEX IF NOT EXISTS ix_calendar_start ON calendar_entries(start_at, id);
CREATE INDEX IF NOT EXISTS ix_calendar_end ON calendar_entries(end_at);
CREATE INDEX IF NOT EXISTS ix_calendar_open_errands ON calendar_entries(day_date, id)
  WHERE kind='errand' AND status='open';

CREATE INDEX IF NOT EXISTS ix_calendar_parent ON calendar_entries(parent_id, status, start_at);
"""


def counts(c):
  return {**{name: c.execute(f'SELECT count(*) FROM {name}').fetchone()[0] for name in PRIVATE},
          'extended_entries': c.execute('SELECT count(*) FROM calendar_entries WHERE ' + NEW_DATA).fetchone()[0],
          'preferences': len(c.execute(PREF).fetchall())}


def revert(c):
  if c.execute('PRAGMA foreign_keys').fetchone()[0] or not c.in_transaction:
    raise RuntimeError('expected an offline transaction with foreign keys temporarily disabled')
  seq = c.execute("SELECT seq FROM sqlite_sequence WHERE name='calendar_entries'").fetchone()
  for name in PRIVATE:
    c.execute(f'DROP TABLE {name}')
  c.execute("DELETE FROM owner_prefs WHERE key='show_cn_holidays'")
  c.execute('CREATE TEMP TABLE old_entries AS SELECT * FROM calendar_entries')
  c.execute('DROP TABLE calendar_entries')
  for stmt in V79.split(';'):
    if stmt.strip():
      c.execute(stmt)
  columns = ','.join(row[1] for row in c.execute('PRAGMA table_info(calendar_entries)'))
  c.execute(f'INSERT INTO calendar_entries SELECT {columns} FROM old_entries')
  c.execute('DROP TABLE old_entries')
  if seq:
    c.execute("UPDATE sqlite_sequence SET seq=max(seq,?) WHERE name='calendar_entries'", (seq[0],))
  else:
    c.execute("DELETE FROM sqlite_sequence WHERE name='calendar_entries' AND seq=0")
  c.execute("UPDATE meta SET value='79' WHERE key='schema_version'")
  c.execute('PRAGMA user_version=79')


def check(c, tables):
  # Match the upgrade's scope. Unrelated legacy references must not block rollback.
  if c.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
    raise RuntimeError('database integrity check failed')
  for table in tables:
    if c.execute(f'PRAGMA foreign_key_check({table})').fetchone():
      raise RuntimeError(f'calendar downgrade failed foreign key check in {table}')


def _reject_existing_or_symlink(target):
  # Reject symlinks (including dangling symlinks on Windows where O_NOFOLLOW is absent)
  # and any existing destination before opening the export path.
  if os.path.islink(target):
    raise RuntimeError(f'export path must not be a symlink: {target}')
  try:
    st = os.lstat(target)
  except FileNotFoundError:
    return
  if stat.S_ISLNK(st.st_mode) or getattr(st, 'st_reparse_tag', 0):
    raise RuntimeError(f'export path must not be a symlink: {target}')
  raise FileExistsError(f'export path already exists: {target}')


def export_private(c, target):
  # Never replace an existing file or follow the final symlink. Complete the
  # export from the write transaction's snapshot before rebuilding entries.
  target = Path(target)
  _reject_existing_or_symlink(target)
  flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0)
  fd = os.open(str(target), flags, 0o600)
  try:
    with os.fdopen(fd, 'w', encoding='utf-8', newline='\n') as fh:
      if hasattr(os, 'fchmod'):
        os.fchmod(fh.fileno(), 0o600)
      payload = {'schema_version': 80,
                 'owner_prefs': [dict(r) for r in c.execute(PREF)],
                 'calendar_entries': [dict(r) for r in c.execute(
                   'SELECT id,version,critical,location,due_minute,last_move_from_due_minute '
                   'FROM calendar_entries WHERE ' + NEW_DATA + ' ORDER BY id')]}
      for name in PRIVATE:
        payload[name] = [dict(r) for r in c.execute(f'SELECT * FROM {name} ORDER BY rowid')]
      json.dump(payload, fh, ensure_ascii=False, allow_nan=False)
      fh.flush()
      os.fsync(fh.fileno())
  except BaseException:
    target.unlink(missing_ok=True)
    raise


def main(argv=None):
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument('db', type=Path)
  action = parser.add_mutually_exclusive_group()
  action.add_argument('--dry-run', action='store_true')
  action.add_argument('--yes', action='store_true')
  parser.add_argument('--force', action='store_true', help='required with --yes for v80 Calendar data')
  parser.add_argument('--export', type=Path, help='new private JSON path (required with --force for new data)')
  args = parser.parse_args(argv)
  if not args.db.is_file():
    print('Expected a database file', file=sys.stderr)
    return 2
  c = None
  try:
    uri = args.db.resolve().as_uri() + '?mode=' + ('rw' if args.yes else 'ro')
    c = sqlite3.connect(uri, uri=True, isolation_level=None)
    c.row_factory = sqlite3.Row
    c.execute('PRAGMA temp_store=MEMORY')
    c.execute('PRAGMA foreign_keys=OFF')
    c.execute('BEGIN IMMEDIATE' if args.yes else 'BEGIN')
    version = c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
    if not version or version[0] != '80' or c.execute('PRAGMA user_version').fetchone()[0] != 80:
      print('Expected schema 80', file=sys.stderr)
      return 2
    check(c, TABLES)
    pending = counts(c)
    print(pending)
    if not args.yes:
      print('Dry run. Use --yes to downgrade to schema 79.')
      return 0
    if any(pending.values()) and not (args.force and args.export):
      print('Preserve Calendar data with --force --export <path>.', file=sys.stderr)
      return 2
    if args.export is not None:
      export_private(c, args.export)
    revert(c)
    check(c, KEEP)
    c.execute('COMMIT')
    print('Downgraded to schema 79.')
    return 0
  except (sqlite3.Error, OSError, RuntimeError, TypeError, ValueError) as exc:
    print(f'Downgrade aborted: {exc}', file=sys.stderr)
    return 2
  finally:
    if c is not None:
      if c.in_transaction:
        c.execute('ROLLBACK')
      c.close()


if __name__ == '__main__':
  raise SystemExit(main())
