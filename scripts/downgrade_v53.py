#!/usr/bin/env python3
"""Offline v54 to v53 rollback. Stop Lyra and retain a private backup before using --yes.

Drops widget_audio_assets and removes widget_bot_tokens.scope_audio_source and
widget_states.allow_guest_audio added in schema v54, restoring meta.schema_version
and PRAGMA user_version back to 53.
"""

import argparse
from pathlib import Path
import sqlite3
import sys


def check(c):
  if c.execute('PRAGMA foreign_key_check').fetchone() or c.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
    raise RuntimeError('database integrity check failed')


def _drop_cols(c, table, cols):
  present = {r[1] for r in c.execute(f'PRAGMA table_info({table})')}
  for col in cols:
    if col in present:
      c.execute(f'ALTER TABLE {table} DROP COLUMN {col}')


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
    if not version or version[0] != '54' or c.execute('PRAGMA user_version').fetchone()[0] != 54:
      print('Expected schema 54', file=sys.stderr)
      return 2
    check(c)
    count = 0
    if c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='widget_audio_assets'").fetchone():
      count = c.execute('SELECT count(*) FROM widget_audio_assets').fetchone()[0]
    print(f'widget_audio_assets rows to drop: {count}')
    if not args.yes:
      print('Dry run. Use --yes to downgrade to schema 53.')
      return 0
    c.execute('DROP TABLE IF EXISTS widget_audio_assets')
    c.execute('DROP INDEX IF EXISTS ix_widget_audio_assets_widget')
    _drop_cols(c, 'widget_bot_tokens', ('scope_audio_source',))
    _drop_cols(c, 'widget_states', ('allow_guest_audio',))
    c.execute("UPDATE meta SET value='53' WHERE key='schema_version'")
    c.execute('PRAGMA user_version=53')
    check(c)
    c.execute('COMMIT')
    print('Downgraded to schema 53.')
    return 0
  except (sqlite3.Error, OSError, RuntimeError) as exc:
    if c.in_transaction:
      c.execute('ROLLBACK')
    print(f'Downgrade aborted: {exc}', file=sys.stderr)
    return 2
  finally:
    c.close()


if __name__ == '__main__':
  raise SystemExit(main())
