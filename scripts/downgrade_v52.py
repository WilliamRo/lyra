#!/usr/bin/env python3
"""Offline v53 to v52 rollback. Stop Lyra and retain a private backup before using --yes.

Drops the read-only connector_host_config table added in schema v53 and restores
meta.schema_version and PRAGMA user_version back to 52.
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
  c.execute('PRAGMA temp_store=MEMORY')
  try:
    c.execute('PRAGMA foreign_keys=ON')
    c.execute('BEGIN IMMEDIATE' if args.yes else 'BEGIN')
    version = c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
    if not version or version[0] != '53' or c.execute('PRAGMA user_version').fetchone()[0] != 53:
      print('Expected schema 53', file=sys.stderr)
      return 2
    check(c)
    count = 0
    if c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='connector_host_config'").fetchone():
      count = c.execute('SELECT count(*) FROM connector_host_config').fetchone()[0]
    print(f'connector_host_config rows to drop: {count}')
    if not args.yes:
      print('Dry run. Use --yes to downgrade to schema 52.')
      return 0
    c.execute('DROP TABLE IF EXISTS connector_host_config')
    c.execute("UPDATE meta SET value='52' WHERE key='schema_version'")
    c.execute('PRAGMA user_version=52')
    check(c)
    c.execute('COMMIT')
    print('Downgraded to schema 52.')
    return 0
  except Exception:
    if c.in_transaction:
      c.execute('ROLLBACK')
    raise
  finally:
    c.close()


if __name__ == '__main__':
  raise SystemExit(main())
