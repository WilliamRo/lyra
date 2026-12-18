#!/usr/bin/env python3
"""Offline v49 to v48 rollback. Stop Lyra first and keep a verified backup.

The chat tables stay in the database under reserved names until the next v49 upgrade.
"""
import argparse
from pathlib import Path
import sqlite3
import sys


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
    if not version or version[0] != '49':
      print('Expected schema 49', file=sys.stderr)
      return 2
    check(c)
    for table in ('widget_chat_messages', 'widget_chat_receipts'):
      count = c.execute(f'SELECT count(*) FROM {table}').fetchone()[0]
      print(f'{table} rows to archive: {count}')
      if c.execute("SELECT 1 FROM sqlite_master WHERE name=?", ('v49_' + table,)).fetchone():
        raise RuntimeError('v49 archive already exists')
    if not args.yes:
      print('Dry run. Use --yes to downgrade to schema 48.')
      return 0
    for table in ('widget_chat_messages', 'widget_chat_receipts'):
      c.execute(f'ALTER TABLE {table} RENAME TO v49_{table}')
    c.execute("UPDATE meta SET value='48' WHERE key='schema_version'")
    check(c)
    c.commit()
    return 0
  finally:
    c.close()


if __name__ == '__main__':
  sys.exit(main())
