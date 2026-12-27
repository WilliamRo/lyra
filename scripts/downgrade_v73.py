#!/usr/bin/env python3
"""Offline v74 -> v73. Stop Lyra and back up the database before --yes.

Calendar entries, their full history and the native Atrium preference are removed.
When present, these require --force --export FILE. Keep the export private: it
includes locked titles, notes, source references, and all historical snapshots.
"""

import argparse
import json
import os
from pathlib import Path
import sqlite3
import sys


TABLES = ('calendar_entries', 'calendar_entry_history')
PREF = 'atrium_native_calendar'


def check(c):
  if c.execute('PRAGMA foreign_key_check').fetchone() or c.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
    raise RuntimeError('database integrity check failed')


def export_private(c, prefs, target):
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
      json.dump({'schema_version': 74, **data, 'meta': prefs, 'sqlite_sequence': seq},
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
    c.execute('PRAGMA foreign_keys=ON')
    c.execute('BEGIN IMMEDIATE' if args.yes else 'BEGIN')
    version = c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
    if not version or version[0] != '74' or c.execute('PRAGMA user_version').fetchone()[0] != 74:
      print('Expected schema 74', file=sys.stderr)
      return 2
    check(c)
    counts = {t: c.execute(f'SELECT count(*) FROM {t}').fetchone()[0] for t in TABLES}
    prefs = dict(c.execute('SELECT key,value FROM meta WHERE key=?', (PREF,)))
    print({**counts, PREF: len(prefs)})
    if not args.yes:
      print('Dry run. Use --yes to downgrade to schema 73.')
      return 0
    if (any(counts.values()) or prefs) and not (args.force and args.export):
      print('Preserve calendar data with --force --export <path>.', file=sys.stderr)
      return 2
    if args.export is not None:
      export_private(c, prefs, args.export)
    c.execute('DROP TABLE calendar_entry_history')
    c.execute('DROP TABLE calendar_entries')
    c.execute('DELETE FROM meta WHERE key=?', (PREF,))
    c.execute("UPDATE meta SET value='73' WHERE key='schema_version'")
    c.execute('PRAGMA user_version=73')
    check(c)
    c.execute('COMMIT')
    print('Downgraded to schema 73.')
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
