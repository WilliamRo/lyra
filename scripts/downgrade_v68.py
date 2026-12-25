#!/usr/bin/env python3
"""Offline v69 -> v68. Stop Lyra before --yes. Chats, widgets, Owner Atrium, header bar and images stay intact.

Only per-Guest personal Atrium pins and revisions (guest_atrium_items, guest_atrium_state, Task #473) go away. If any
Guest has personal pins, downgrading requires --force and a private, exclusive --export file (mode 0600).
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


def is_v69(c):
  version = c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
  return bool(version) and version[0] == '69' and c.execute('PRAGMA user_version').fetchone()[0] == 69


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
  parser.add_argument('--force', action='store_true', help='required with --yes when there are Guest Atrium pins to lose')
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
    if not is_v69(c):
      print('Expected schema 69', file=sys.stderr)
      return 2
    check(c)
    items = [dict(r) for r in c.execute(
      'SELECT id, principal_id, widget_message_id, label, icon_ref, sort_key, pinned_at, updated_at '
      'FROM guest_atrium_items ORDER BY principal_id, sort_key, id')]
    states = [dict(r) for r in c.execute(
      'SELECT principal_id, rev, last_client_op_id, last_request_hash, updated_at '
      'FROM guest_atrium_state ORDER BY principal_id')]
    print(f'guest personal Atrium pins: {len(items)} (across {len({r["principal_id"] for r in items})} guest(s))')
    if not args.yes:
      print('Dry run. Use --yes to downgrade to schema 68.')
      return 0
    if items and not (args.force and args.export):
      print('Preserve Guest personal Atrium pins with --force --export <path>.', file=sys.stderr)
      return 2
    if args.export is not None:
      export_private({'schema_version': 69, 'guest_atrium_items': items, 'guest_atrium_state': states}, args.export)
    c.execute('DROP TRIGGER IF EXISTS tr_guest_atrium_msg_cancelled')
    c.execute('DROP TRIGGER IF EXISTS tr_guest_atrium_item_cascade_rev')
    c.execute('DROP INDEX IF EXISTS ix_guest_atrium_items_principal')
    c.execute('DROP INDEX IF EXISTS ix_guest_atrium_items_widget')
    c.execute('DROP TABLE guest_atrium_items')
    c.execute('DROP TABLE guest_atrium_state')
    c.execute("UPDATE meta SET value='68' WHERE key='schema_version'")
    c.execute('PRAGMA user_version=68')
    check(c)
    c.execute('COMMIT')
    print('Downgraded to schema 68.')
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
