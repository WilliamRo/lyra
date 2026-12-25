#!/usr/bin/env python3
"""Offline v70 -> v69. Stop Lyra before --yes. Messages already sent stay as ordinary messages.

Only the wakeup schedules and cancellation audit rows (agent_wakeups, agent_wakeup_audit, Task #472) go away.
If any wakeup is still open (state='armed'), that needs --force and a private, exclusive --export file (mode 0600)
because wakeups contain private notes.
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


def is_v70(c):
  version = c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
  return bool(version) and version[0] == '70' and c.execute('PRAGMA user_version').fetchone()[0] == 70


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
  parser.add_argument('--force', action='store_true', help='required with --yes when open wakeups exist')
  parser.add_argument('--export', type=Path, default=None,
                      help='private JSON export path (mode 0600, O_EXCL/O_NOFOLLOW); required when open wakeups exist')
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
    if not is_v70(c):
      print('Expected schema 70', file=sys.stderr)
      return 2
    check(c)
    wakeups = [dict(r) for r in c.execute('SELECT * FROM agent_wakeups ORDER BY id')]
    open_wakeups = [r for r in wakeups if r['state'] == 'armed']
    audits = [dict(r) for r in c.execute('SELECT * FROM agent_wakeup_audit ORDER BY id')]
    print(f'open wakeups: {len(open_wakeups)} (total rows: {len(wakeups)}, audit rows: {len(audits)})')
    if not args.yes:
      print('Dry run. Use --yes to downgrade to schema 69.')
      return 0
    if open_wakeups and not (args.force and args.export):
      print('Preserve open wakeups with --force --export <path>.', file=sys.stderr)
      return 2
    if args.export is not None:
      export_private({
        'schema_version': 70,
        'open_count': len(open_wakeups),
        'agent_wakeups': wakeups,
        'agent_wakeup_audit': audits,
      }, args.export)
    c.execute('DROP TABLE agent_wakeup_audit')
    c.execute('DROP TABLE agent_wakeups')
    c.execute("UPDATE meta SET value='69' WHERE key='schema_version'")
    c.execute('PRAGMA user_version=69')
    check(c)
    c.execute('COMMIT')
    print('Downgraded to schema 69.')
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
