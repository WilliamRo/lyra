#!/usr/bin/env python3
"""Offline v76 -> v75. Stop Lyra, back up the DB and attachment store first.

For nonempty calendars require a private export. Retain events and errands,
flatten children (keeping private ancestors private), truncate notes at 2000,
and remove birthdays and link metadata. Export includes file metadata, not
file bytes. Unlinked uploads become eligible for cleanup by the old server.
"""

import argparse
import json
import os
from pathlib import Path
import sqlite3
import sys


TABLES = ('calendar_entries', 'calendar_entry_history')
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'server'))
from lyra_server.calendar_v74 import ENTRIES  # noqa: E402


def revert(c):
  # Foreign keys are disabled before BEGIN to keep existing history in place.
  seq = c.execute("SELECT seq FROM sqlite_sequence WHERE name='calendar_entries'").fetchone()
  c.execute('DROP TABLE calendar_entry_attachments')
  c.execute('DROP TRIGGER tr_calendar_history_no_delete')
  c.execute("DELETE FROM calendar_entry_history WHERE entry_id IN "
            "(SELECT id FROM calendar_entries WHERE kind='birthday')")
  c.execute('CREATE TEMP TABLE cal_copy AS SELECT * FROM calendar_entries')
  c.execute('DROP TABLE calendar_entries')
  for stmt in ENTRIES.split(';'):
    if stmt.strip():
      c.execute(stmt)
  fields = [r[1] for r in c.execute('PRAGMA table_info(calendar_entries)')]
  projection = {'notes': 'substr(notes,1,2000)',
                'locked': 'max(locked, EXISTS(SELECT 1 FROM cal_copy p WHERE p.id=x.parent_id AND p.locked=1))'}
  values = ','.join(projection.get(k, k) for k in fields)
  c.execute(f"INSERT INTO calendar_entries SELECT {values} FROM cal_copy x WHERE kind<>'birthday'")
  c.execute('DROP TABLE cal_copy')
  if seq:
    c.execute("UPDATE sqlite_sequence SET seq=? WHERE name='calendar_entries'", (seq[0],))
  c.execute("""CREATE TRIGGER IF NOT EXISTS tr_calendar_history_no_delete BEFORE DELETE ON calendar_entry_history
WHEN EXISTS (SELECT 1 FROM calendar_entries WHERE id=OLD.entry_id)
BEGIN
  SELECT RAISE(ABORT, 'calendar history is append-only');
END;""")
  c.execute("UPDATE meta SET value='75' WHERE key='schema_version'")
  c.execute('PRAGMA user_version=75')


def check(c, tables):
  # Match the upgrade's scope. Unrelated legacy references must not block rollback.
  if c.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
    raise RuntimeError('database integrity check failed')
  for table in tables:
    if c.execute(f'PRAGMA foreign_key_check({table})').fetchone():
      raise RuntimeError(f'calendar downgrade failed foreign key check in {table}')


def export_private(c, target):
  # Never replace an existing file or follow the final symlink. Complete the
  # export from the write transaction's snapshot before dropping either table.
  flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0)
  fd = os.open(str(target), flags, 0o600)
  try:
    with os.fdopen(fd, 'w', encoding='utf-8', newline='\n') as fh:
      if hasattr(os, 'fchmod'):
        os.fchmod(fh.fileno(), 0o600)
      data = {t: [dict(r) for r in c.execute(f'SELECT * FROM {t} ORDER BY id')] for t in TABLES}
      seq = dict(c.execute('SELECT name,seq FROM sqlite_sequence WHERE name IN (?,?)', TABLES))
      json.dump({'schema_version': 76, **data,
                 'calendar_entry_attachments': [dict(r) for r in c.execute('SELECT * FROM calendar_entry_attachments')],
                 'files': [dict(r) for r in c.execute('SELECT * FROM attachments WHERE id IN '
                                                       '(SELECT attachment_id FROM calendar_entry_attachments)')], 'sqlite_sequence': seq},
                fh, ensure_ascii=False, allow_nan=False, indent=2)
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
  parser.add_argument('--force', action='store_true', help='required with --yes for a nonempty calendar')
  parser.add_argument('--export', type=Path, help='new private JSON path (required with --force for calendar data)')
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
    if not version or version[0] != '76' or c.execute('PRAGMA user_version').fetchone()[0] != 76:
      print('Expected schema 76', file=sys.stderr)
      return 2
    check(c, TABLES + ('calendar_entry_attachments',))
    counts = {t: c.execute(f'SELECT count(*) FROM {t}').fetchone()[0] for t in TABLES}
    print(counts)
    if not args.yes:
      print('Dry run. Use --yes to downgrade to schema 75.')
      return 0
    if any(counts.values()) and not (args.force and args.export):
      print('Preserve calendar data with --force --export <path>.', file=sys.stderr)
      return 2
    if args.export is not None:
      export_private(c, args.export)
    revert(c)
    check(c, TABLES)
    c.execute('COMMIT')
    print('Downgraded to schema 75.')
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
