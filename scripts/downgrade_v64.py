#!/usr/bin/env python3
"""Offline v65 -> v64. Stop Lyra before --yes. Chats, widgets, their state and images stay intact.

Widget records and reactions, and the idle-visit settings and history (Task #437), go away. Anything people or agents
added requires --force and a private, exclusive --export file; the untouched default idle policy does not.
"""

import argparse
import json
import os
from pathlib import Path
import sqlite3
import sys

# Children first, so each table can be dropped with foreign keys on.
TABLES = ('widget_reactions', 'widget_record_reads', 'widget_record_log', 'widget_records', 'widget_record_heads',
          'idle_visits', 'idle_policy')
# Rows that hold nothing anybody wrote.
BUILT_IN = {'idle_policy': 'id = 1 AND updated_at IS NULL', 'widget_record_heads': 'TRUE'}


def check(c):
  if c.execute('PRAGMA foreign_key_check').fetchone() or c.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
    raise RuntimeError('database integrity check failed')


def is_v65(c):
  version = c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
  return bool(version) and version[0] == '65' and c.execute('PRAGMA user_version').fetchone()[0] == 65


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
  parser.add_argument('--force', action='store_true', help='required with --yes when there is anything to lose')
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
    if not is_v65(c):
      print('Expected schema 65', file=sys.stderr)
      return 2
    check(c)
    added = {t: c.execute(f'SELECT COUNT(*) FROM {t}' + (f' WHERE NOT ({BUILT_IN[t]})' if t in BUILT_IN else ''))
             .fetchone()[0] for t in TABLES}
    print(', '.join(f'{t}: {n}' for t, n in added.items()))
    if not args.yes:
      print('Dry run. Use --yes to downgrade to schema 64.')
      return 0
    if any(added.values()) and not (args.force and args.export):
      print('Preserve the records with --force --export <path>.', file=sys.stderr)
      return 2
    if args.export is not None:
      export_private({'schema_version': 65, **{t: [dict(r) for r in c.execute(f'SELECT * FROM {t} ORDER BY 1')]
                                               for t in TABLES}}, args.export)
    for name in TABLES:
      c.execute(f'DROP TABLE {name}')
    c.execute("UPDATE meta SET value='64' WHERE key='schema_version'")
    c.execute('PRAGMA user_version=64')
    check(c)
    c.execute('COMMIT')
    print('Downgraded to schema 64.')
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
