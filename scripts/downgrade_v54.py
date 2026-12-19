#!/usr/bin/env python3
"""Offline v55 to v54 rollback. Stop Lyra and retain a private backup before using --yes.

Drops atrium_item_cascade_audit, atrium_audit_append_only, atrium_audit, atrium_items,
atrium_folders, and meta.atrium_rev added in schema v55, restoring meta.schema_version
and PRAGMA user_version back to 54. Optionally writes a private 0600 JSON export first.
"""

import argparse
import json
import os
from pathlib import Path
import sqlite3
import sys


def check(c):
  if c.execute('PRAGMA foreign_key_check').fetchone() or c.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
    raise RuntimeError('database integrity check failed')


def _export_private(c, export_path):
  target = Path(export_path)
  if target.is_symlink() or target.exists():
    raise RuntimeError(f'export path already exists or is a symlink: {target}')
  rev_row = c.execute("SELECT value FROM meta WHERE key='atrium_rev'").fetchone()
  payload = {
    'schema_version': 55,
    'atrium_rev': int(rev_row[0]) if rev_row and rev_row[0] is not None else 0,
    'atrium_folders': [dict(r) for r in c.execute('SELECT * FROM atrium_folders ORDER BY id')],
    'atrium_items': [dict(r) for r in c.execute('SELECT * FROM atrium_items ORDER BY id')],
    'atrium_audit': [dict(r) for r in c.execute('SELECT * FROM atrium_audit ORDER BY id')],
  }
  raw = json.dumps(payload, ensure_ascii=False, indent=2).encode('utf-8')
  flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
  if hasattr(os, 'O_NOFOLLOW'):
    flags |= os.O_NOFOLLOW
  fd = os.open(str(target), flags, 0o600)
  try:
    if hasattr(os, 'fchmod'):
      os.fchmod(fd, 0o600)
    with os.fdopen(fd, 'wb') as fh:
      fh.write(raw)
  except BaseException:
    try:
      target.unlink()
    except OSError:
      pass
    raise


def main(argv=None):
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument('db', type=Path)
  action = parser.add_mutually_exclusive_group()
  action.add_argument('--dry-run', action='store_true')
  action.add_argument('--yes', action='store_true')
  parser.add_argument('--export', type=Path, default=None,
                      help='optional private JSON export path (mode 0600, must not exist)')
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
    if not version or version[0] != '55' or c.execute('PRAGMA user_version').fetchone()[0] != 55:
      print('Expected schema 55', file=sys.stderr)
      return 2
    check(c)
    counts = {}
    for table in ('atrium_folders', 'atrium_items', 'atrium_audit'):
      if c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
        counts[table] = c.execute(f'SELECT count(*) FROM {table}').fetchone()[0]
      else:
        counts[table] = 0
    print(
      f"atrium_folders rows to drop: {counts['atrium_folders']}, "
      f"atrium_items rows to drop: {counts['atrium_items']}, "
      f"atrium_audit rows to drop: {counts['atrium_audit']}"
    )
    if not args.yes:
      print('Dry run. Use --yes to downgrade to schema 54.')
      return 0
    if args.export is not None:
      _export_private(c, args.export)
    c.execute('DROP TRIGGER IF EXISTS atrium_item_cascade_audit')
    c.execute('DROP TRIGGER IF EXISTS atrium_audit_append_only')
    c.execute('DROP INDEX IF EXISTS uq_atrium_audit_client_op')
    c.execute('DROP INDEX IF EXISTS ix_atrium_audit_rev')
    c.execute('DROP INDEX IF EXISTS ix_atrium_items_container')
    c.execute('DROP INDEX IF EXISTS ix_atrium_folders_sort')
    c.execute('DROP TABLE IF EXISTS atrium_audit')
    c.execute('DROP TABLE IF EXISTS atrium_items')
    c.execute('DROP TABLE IF EXISTS atrium_folders')
    c.execute("DELETE FROM meta WHERE key='atrium_rev'")
    c.execute("UPDATE meta SET value='54' WHERE key='schema_version'")
    c.execute('PRAGMA user_version=54')
    check(c)
    c.execute('COMMIT')
    print('Downgraded to schema 54.')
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
