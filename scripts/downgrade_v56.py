#!/usr/bin/env python3
"""Offline v57 to v56 rollback. Stop Lyra and retain a private backup before using --yes.

Drops tr_widget_names_msg_cancelled, ix_messages_conv_widget, ix_widget_names_conv,
uq_widget_names_norm, and widget_names added in schema v57, restoring meta.schema_version
and PRAGMA user_version back to 56. Requires explicit --force when widget_names rows > 0.
Optionally writes a private 0600 JSON export first.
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
  names = [dict(r) for r in c.execute('SELECT * FROM widget_names ORDER BY message_id')]
  payload = {
    'schema_version': 57,
    'widget_names': names,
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
                      help='required with --yes when widget_names rows exist')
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
    if not version or version[0] != '57' or c.execute('PRAGMA user_version').fetchone()[0] != 57:
      print('Expected schema 57', file=sys.stderr)
      return 2
    check(c)
    has_table = c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='widget_names'").fetchone()
    wn_count = int(c.execute('SELECT count(*) FROM widget_names').fetchone()[0]) if has_table else 0
    print(f'widget_names rows to drop: {wn_count}')
    if not args.yes:
      print('Dry run. Use --yes to downgrade to schema 56.')
      return 0
    if wn_count > 0 and not args.force:
      print(
        'Refusing to drop non-empty widget_names without --force '
        '(use --export <path> to archive names first).',
        file=sys.stderr,
      )
      c.execute('ROLLBACK')
      return 2
    if args.export is not None:
      _export_private(c, args.export)
    c.execute('DROP TRIGGER IF EXISTS tr_widget_names_msg_cancelled')
    c.execute('DROP INDEX IF EXISTS ix_messages_conv_widget')
    c.execute('DROP INDEX IF EXISTS ix_widget_names_conv')
    c.execute('DROP INDEX IF EXISTS uq_widget_names_norm')
    c.execute('DROP TABLE IF EXISTS widget_names')
    c.execute("UPDATE meta SET value='56' WHERE key='schema_version'")
    c.execute('PRAGMA user_version=56')
    check(c)
    c.execute('COMMIT')
    print('Downgraded to schema 56.')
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
