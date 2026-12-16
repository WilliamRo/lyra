#!/usr/bin/env python3
"""Offline rollback to v45. Stop Lyra first, and keep a backup.

v46 (Task #329) only added three indexes, so the rollback drops them and reverts the schema version; no data
changes and nothing needs exporting. The v45 server prunes events in one statement again.
"""

import argparse
from pathlib import Path
import sqlite3
import sys


V46_INDEXES = ('ix_events_ts', 'ix_delivery_progress_done_updated', 'ix_message_progress_done_updated')


def check(c):
  if c.execute('PRAGMA foreign_key_check').fetchone() or c.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
    raise RuntimeError('database integrity check failed')


def main(argv=None):
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument('db', type=Path)
  action = parser.add_mutually_exclusive_group()
  action.add_argument('--dry-run', action='store_true')
  action.add_argument('--yes', action='store_true')
  args = parser.parse_args(argv)
  if not args.db.is_file():
    print('Expected a database file', file=sys.stderr)
    return 2
  mode = 'rw' if args.yes else 'ro'
  c = sqlite3.connect(args.db.resolve().as_uri() + '?mode=' + mode, uri=True, isolation_level=None)
  c.row_factory = sqlite3.Row
  c.execute('PRAGMA temp_store=MEMORY')       # the integrity checks never need a writable temp directory
  try:
    c.execute('PRAGMA foreign_keys=ON')
    c.execute('BEGIN IMMEDIATE' if args.yes else 'BEGIN')
    version = c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
    if not version or version[0] != '46':
      print('Expected schema 46', file=sys.stderr)
      return 2
    check(c)
    present = [r[0] for r in c.execute(
      "SELECT name FROM sqlite_master WHERE type='index' AND name IN (?, ?, ?) ORDER BY name", V46_INDEXES)]
    if not args.yes:
      print(f'Dry run. {len(present)} of {len(V46_INDEXES)} v46 indexes present. '
            'Use --yes to drop them and revert to v45.')
      return 0
    for name in V46_INDEXES:
      c.execute(f'DROP INDEX IF EXISTS {name}')
    c.execute("UPDATE meta SET value='45' WHERE key='schema_version'")
    check(c)
    c.commit()
    return 0
  finally:
    c.close()


if __name__ == '__main__':
  sys.exit(main())
