#!/usr/bin/env python3
"""Offline v59 to v58 rollback. Stop Lyra and retain a private full v59 backup before using --yes.

Drops ix_msg_compact_run, ix_msg_compact_conv_quiet, and message_compact_meta added in schema v59,
and restores meta.schema_version and PRAGMA user_version back to 58. Raw message rows in messages
remain intact and render as normal messages again. Requires explicit --force when
message_compact_meta contains rows. Optionally writes a private 0600 JSON export first.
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
  rows = [dict(r) for r in c.execute('SELECT * FROM message_compact_meta ORDER BY message_id')] if has_table else []
  payload = {
    'schema_version': 59,
    'message_compact_meta': rows,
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
                      help='required with --yes when message_compact_meta contains rows')
  parser.add_argument('--export', type=Path, default=None,
                      help='optional private JSON export path (mode 0600) for message_compact_meta rows')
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
    if not version or version[0] != '59' or c.execute('PRAGMA user_version').fetchone()[0] != 59:
      print('Expected schema 59', file=sys.stderr)
      return 2
    check(c)
    has_table = bool(c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='message_compact_meta'").fetchone())
    row_count = int(c.execute('SELECT count(*) FROM message_compact_meta').fetchone()[0]) if has_table else 0
    print(f'message_compact_meta rows to drop: {row_count}')
    print('Note: underlying messages rows are preserved and will appear as normal messages on schema 58.')
    if not args.yes:
      print('Dry run. Use --yes to downgrade to schema 58.')
      return 0
    if row_count > 0 and not args.force:
      print(
        'Refusing to drop non-empty message_compact_meta without --force '
        '(use --export <path> to archive metadata rows first).',
        file=sys.stderr,
      )
      c.execute('ROLLBACK')
      return 2
    if args.export is not None:
      _export_private(c, args.export, has_table)
    c.execute('DROP INDEX IF EXISTS ix_msg_compact_run')
    c.execute('DROP INDEX IF EXISTS ix_msg_compact_conv_quiet')
    c.execute('DROP TABLE IF EXISTS message_compact_meta')
    c.execute("UPDATE meta SET value='58' WHERE key='schema_version'")
    c.execute('PRAGMA user_version=58')
    check(c)
    c.execute('COMMIT')
    print('Downgraded to schema 58.')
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
