#!/usr/bin/env python3
"""Offline v60 to v59 rollback. Stop Lyra and retain a private full v60 backup before using --yes.

Drops atrium_item_cascade_local_rev, atrium_remote_item_cascade_audit,
ix_atrium_remote_items_container, ix_atrium_remote_items_org, atrium_remote_items, and
meta.atrium_local_rev added in schema v60, and restores meta.schema_version and
PRAGMA user_version back to 59. Local atrium_items, atrium_folders,
and append-only atrium_audit remain intact. Non-empty rollback requires both --force and a
private 0600 JSON --export path (created exclusively without following symlinks).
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


def _export_private(c, export_path, has_table):
  target = Path(export_path)
  if target.is_symlink() or target.exists():
    raise RuntimeError(f'export path already exists or is a symlink: {target}')
  rows = [dict(r) for r in c.execute('SELECT * FROM atrium_remote_items ORDER BY id')] if has_table else []
  payload = {
    'schema_version': 60,
    'atrium_remote_items': rows,
  }
  raw = json.dumps(payload, ensure_ascii=False, indent=2).encode('utf-8')
  flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
  if hasattr(os, 'O_NOFOLLOW'):
    flags |= os.O_NOFOLLOW
  fd = os.open(str(target), flags, 0o600)
  try:
    with os.fdopen(fd, 'wb') as fh:
      if hasattr(os, 'fchmod'):
        os.fchmod(fh.fileno(), 0o600)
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
  parser.add_argument('--force', action='store_true',
                      help='required with --yes when atrium_remote_items contains rows')
  parser.add_argument('--export', type=Path, default=None,
                      help='private JSON export path (mode 0600, O_EXCL/O_NOFOLLOW); required when non-empty')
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
    if not version or version[0] != '60' or c.execute('PRAGMA user_version').fetchone()[0] != 60:
      print('Expected schema 60', file=sys.stderr)
      return 2
    check(c)
    has_table = bool(c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='atrium_remote_items'").fetchone())
    row_count = int(c.execute('SELECT count(*) FROM atrium_remote_items').fetchone()[0]) if has_table else 0
    print(f'atrium_remote_items rows to drop: {row_count}')
    if not args.yes:
      print('Dry run. Use --yes to downgrade to schema 59.')
      return 0
    if row_count > 0 and (not args.force or args.export is None):
      print(
        'Refusing to drop non-empty atrium_remote_items without both --force and --export <path>.',
        file=sys.stderr,
      )
      c.execute('ROLLBACK')
      return 2
    if args.export is not None:
      _export_private(c, args.export, has_table)
    c.execute('DROP TRIGGER IF EXISTS atrium_item_cascade_local_rev')
    c.execute('DROP TRIGGER IF EXISTS atrium_remote_item_cascade_audit')
    c.execute('DROP INDEX IF EXISTS ix_atrium_remote_items_container')
    c.execute('DROP INDEX IF EXISTS ix_atrium_remote_items_org')
    c.execute('DROP TABLE IF EXISTS atrium_remote_items')
    c.execute("DELETE FROM meta WHERE key='atrium_local_rev'")
    c.execute("UPDATE meta SET value='59' WHERE key='schema_version'")
    c.execute('PRAGMA user_version=59')
    check(c)
    c.execute('COMMIT')
    print('Downgraded to schema 59.')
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
