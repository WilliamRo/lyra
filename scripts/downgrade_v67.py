#!/usr/bin/env python3
"""Offline v68 -> v67. Stop Lyra before --yes. Chats, widgets, Atrium pins, state and images stay intact.

Only the header bar lines (atrium_bar, Task #461) go away: which widgets are on, their order, their latest line, its
figure (Task #514) and whether they show in narrow windows too (Task #526). If any widget is on, that needs --force
and a private, exclusive --export file.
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


def is_v68(c):
  version = c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
  return bool(version) and version[0] == '68' and c.execute('PRAGMA user_version').fetchone()[0] == 68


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
    if not is_v68(c):
      print('Expected schema 68', file=sys.stderr)
      return 2
    check(c)
    lines = [dict(r) for r in c.execute(
      'SELECT message_id, sort_key, doc_json, enabled_at, updated_at, '
      "(SELECT value FROM meta WHERE key='atrium_bar_runway:' || message_id) AS runway_json, "
      "EXISTS (SELECT 1 FROM meta WHERE key='atrium_bar_mobile:' || message_id) AS mobile "
      'FROM atrium_bar ORDER BY sort_key, message_id')]
    print(f'widgets in the header bar: {len(lines)}')
    if not args.yes:
      print('Dry run. Use --yes to downgrade to schema 67.')
      return 0
    if lines and not (args.force and args.export):
      print('Preserve the lines with --force --export <path>.', file=sys.stderr)
      return 2
    if args.export is not None:
      export_private({'schema_version': 68, 'atrium_bar': lines}, args.export)
    c.execute('DROP TRIGGER tr_atrium_bar_msg_cancelled')
    c.execute('DROP TABLE atrium_bar')
    c.execute("DELETE FROM meta WHERE key='atrium_bar_rev' OR key GLOB 'atrium_bar_runway:*' OR key GLOB 'atrium_bar_mobile:*'")
    c.execute("UPDATE meta SET value='67' WHERE key='schema_version'")
    c.execute('PRAGMA user_version=67')
    check(c)
    c.execute('COMMIT')
    print('Downgraded to schema 67.')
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
