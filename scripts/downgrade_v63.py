#!/usr/bin/env python3
"""Offline v64 -> v63. Stop Lyra before --yes. Every widget, image, state and chat line stays intact.

Shared widget code (Task #433) goes away: each linked widget keeps its current code and becomes an ordinary
independent widget. Any sharing rows require --force and a private, exclusive --export file.
"""

import argparse
import json
import os
from pathlib import Path
import sqlite3
import sys

TABLES = ('widget_code_groups', 'widget_code_links', 'widget_code_audit')
TRIGGERS = ('widget_code_msg_cancelled', 'widget_code_link_removed', 'widget_code_audit_immutable')


def check(c):
  if c.execute('PRAGMA foreign_key_check').fetchone() or c.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
    raise RuntimeError('database integrity check failed')


def is_v64(c):
  version = c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
  return bool(version) and version[0] == '64' and c.execute('PRAGMA user_version').fetchone()[0] == 64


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
  parser.add_argument('--force', action='store_true', help='required with --yes when widgets share code')
  parser.add_argument('--export', type=Path, default=None,
                      help='private JSON export path (mode 0600, O_EXCL/O_NOFOLLOW); required when non-empty')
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
    if not is_v64(c):
      print('Expected schema 64', file=sys.stderr)
      return 2
    check(c)
    rows = {t: [dict(r) for r in c.execute(f'SELECT * FROM {t} ORDER BY 1')] for t in TABLES}
    print(', '.join(f'{t}: {len(rows[t])}' for t in TABLES))
    if not args.yes:
      print('Dry run. Use --yes to downgrade to schema 63.')
      return 0
    if any(rows.values()) and not (args.force and args.export):
      print('Preserve shared widget code records with --force --export <path>.', file=sys.stderr)
      return 2
    if args.export is not None:
      export_private({'schema_version': 64, **rows}, args.export)
    # Links reference groups, so groups go last.
    for name in TRIGGERS:
      c.execute(f'DROP TRIGGER {name}')
    for name in ('widget_code_audit', 'widget_code_links', 'widget_code_groups'):
      c.execute(f'DROP TABLE {name}')
    c.execute("UPDATE meta SET value='63' WHERE key='schema_version'")
    c.execute('PRAGMA user_version=63')
    check(c)
    c.execute('COMMIT')
    print('Downgraded to schema 63.')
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
