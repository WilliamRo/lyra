#!/usr/bin/env python3
"""Offline v73 -> v72. Stop Lyra before --yes. Export schedules and their runs privately.

Existing one-time wakeups survive. Cancel outstanding armed occurrences and scrub their private
notes on downgrade because the older server cannot distinguish schedule runs in its lists.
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


def is_v73(c):
  version = c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
  return bool(version) and version[0] == '73' and c.execute('PRAGMA user_version').fetchone()[0] == 73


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
  parser.add_argument('--force', action='store_true', help='required with --yes when recurring wakeups exist')
  parser.add_argument('--export', type=Path, default=None,
                      help='private JSON export path (mode 0600, O_EXCL/O_NOFOLLOW); required when recurring wakeups exist')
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
    if not is_v73(c):
      print('Expected schema 73', file=sys.stderr)
      return 2
    check(c)
    tables = {
      'agent_wakeup_schedules': '',
      'agent_wakeup_schedule_audit': '',
      'agent_wakeups': ' WHERE schedule_id IS NOT NULL OR scheduled_for IS NOT NULL',
    }
    counts = {t: c.execute(f'SELECT count(*) FROM {t}{where}').fetchone()[0] for t, where in tables.items()}
    print(counts)
    if not args.yes:
      print('Dry run. Use --yes to downgrade to schema 72.')
      return 0
    if any(counts.values()) and not (args.force and args.export):
      print('Preserve recurring wakeups with --force --export <path>.', file=sys.stderr)
      return 2
    if args.export is not None:
      data = {t: [dict(r) for r in c.execute(f'SELECT * FROM {t}{where} ORDER BY id')] for t, where in tables.items()}
      export_private({'schema_version': 73, **data}, args.export)
    c.execute("UPDATE agent_wakeups SET state='cancelled', reason='schedule removed on downgrade', "
              "finished_at=strftime('%s','now') WHERE schedule_id IS NOT NULL AND state='armed'")
    c.execute("UPDATE agent_wakeups SET note='' WHERE schedule_id IS NOT NULL")
    c.execute('DROP TRIGGER agent_wakeup_schedule_outcome')
    c.execute('DROP INDEX ix_agent_wakeups_schedule_recent')
    c.execute('DROP INDEX uq_agent_wakeups_schedule_slot')
    c.execute('DROP TABLE agent_wakeup_schedule_audit')
    c.execute('ALTER TABLE agent_wakeups DROP COLUMN scheduled_for')
    c.execute('ALTER TABLE agent_wakeups DROP COLUMN schedule_id')
    c.execute('DROP TABLE agent_wakeup_schedules')
    c.execute("UPDATE meta SET value='72' WHERE key='schema_version'")
    c.execute('PRAGMA user_version=72')
    check(c)
    c.execute('COMMIT')
    print('Downgraded to schema 72.')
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
