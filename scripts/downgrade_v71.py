#!/usr/bin/env python3
"""Offline v72 -> v71. Stop Lyra before --yes. Live widget code and state are preserved.

History beyond a reconstructible v1 requires --force --export FILE. The export contains private
metadata and content addresses, not bundle files. Back up the widget bundle directory separately.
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


def is_v72(c):
  version = c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
  return bool(version) and version[0] == '72' and c.execute('PRAGMA user_version').fetchone()[0] == 72


def export_private(payload, target):
  if target.is_symlink() or target.exists():
    raise RuntimeError(f'export path already exists or is a symlink: {target}')
  flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0)
  fd = os.open(str(target), flags, 0o600)
  try:
    with os.fdopen(fd, 'wb') as fh:
      if hasattr(os, 'fchmod'):
        os.fchmod(fh.fileno(), 0o600)
      fh.write(json.dumps(payload, ensure_ascii=False, indent=2).encode('utf-8'))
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
  parser.add_argument('--force', action='store_true', help='required with --yes when non-baseline revisions exist')
  parser.add_argument('--export', type=Path, default=None,
                      help='private JSON export path (mode 0600, O_EXCL/O_NOFOLLOW); required when non-baseline revisions exist')
  args = parser.parse_args(argv)
  if not args.db.is_file():
    print('Expected a database file', file=sys.stderr)
    return 2
  c = sqlite3.connect(args.db.resolve().as_uri() + '?mode=' + ('rw' if args.yes else 'ro'), uri=True,
                      isolation_level=None)
  c.row_factory = sqlite3.Row
  try:
    c.execute('PRAGMA temp_store=MEMORY')
    c.execute('PRAGMA foreign_keys=ON')
    c.execute('BEGIN IMMEDIATE' if args.yes else 'BEGIN')
    if not is_v72(c):
      print('Expected schema 72', file=sys.stderr)
      return 2
    check(c)
    # A v1 inherited from a group can differ from a behind card's live code. Re-upgrading
    # can only reconstruct a v1 matching the current bundle of the same standalone card or group.
    total, extra = c.execute('''
      SELECT count(*), count(*) FILTER (WHERE r.seq>1 OR r.bundle_sha256 IS NOT COALESCE(w.bundle_sha256,g.bundle_sha256))
      FROM widget_code_revisions r
      LEFT JOIN widget_states w ON w.message_id=r.widget_message_id
      LEFT JOIN widget_code_groups g ON g.id=r.code_group_id
    ''').fetchone()
    print(f'Code snapshots: {total} ({extra} non-baseline)')
    if not args.yes:
      print('Dry run. Use --yes to downgrade to schema 71.')
      return 0
    if extra and not (args.force and args.export):
      print('Preserve history with --force --export <path>.', file=sys.stderr)
      return 2
    if args.export is not None:
      export_private({'schema_version': 72, 'widget_code_revisions': [
        dict(r) for r in c.execute('SELECT * FROM widget_code_revisions ORDER BY id')
      ]}, args.export)
    c.execute('DROP TRIGGER widget_code_history_unlink')
    c.execute('DROP TABLE widget_code_revisions')
    c.execute("UPDATE meta SET value='71' WHERE key='schema_version'")
    c.execute('PRAGMA user_version=71')
    check(c)
    c.execute('COMMIT')
    print('Downgraded to schema 71.')
    return 0
  except (sqlite3.Error, OSError, RuntimeError) as exc:
    print(f'Downgrade aborted: {exc}', file=sys.stderr)
    return 2
  finally:
    if c.in_transaction:
      c.execute('ROLLBACK')
    c.close()


if __name__ == '__main__':
  raise SystemExit(main())
