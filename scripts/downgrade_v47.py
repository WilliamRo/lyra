#!/usr/bin/env python3
"""Offline rollback to v46. Stop Lyra first and keep a verified backup. Requires SQLite 3.35+.

Threads become inert ordinary task records (open or cancelled) for the duration of rollback.
The private v47_threads archive restores their exact state on upgrade. Do not edit these records
under v46. The upgrade stops if their versions have changed.
"""

import argparse
from pathlib import Path
import sqlite3
import sys


def check(c):
  if c.execute('PRAGMA foreign_key_check').fetchone() or c.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
    raise RuntimeError('database integrity check failed')


def main(argv=None):
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument('db', type=Path)
  action = parser.add_mutually_exclusive_group()
  action.add_argument('--dry-run', action='store_true')
  action.add_argument('--yes', action='store_true')
  args = parser.parse_args(argv)
  if not args.db.is_file():
    print('Expected a database file', file=sys.stderr)
    return 2
  mode = 'rw' if args.yes else 'ro'
  c = sqlite3.connect(args.db.resolve().as_uri() + '?mode=' + mode, uri=True, isolation_level=None)
  c.row_factory = sqlite3.Row
  c.execute('PRAGMA temp_store=MEMORY')       # the integrity checks never need a writable temp directory
  try:
    c.execute('PRAGMA foreign_keys=ON')
    c.execute('BEGIN IMMEDIATE' if args.yes else 'BEGIN')
    version = c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
    if not version or version[0] != '47':
      print('Expected schema 47', file=sys.stderr)
      return 2
    check(c)
    if sqlite3.sqlite_version_info < (3, 35, 0):
      print('SQLite 3.35 or newer is required', file=sys.stderr)
      return 2
    if c.execute("""SELECT 1 FROM task_restore_settings s JOIN tasks t ON s.task_id=t.id
                    WHERE t.kind!='thread'""").fetchone():
      raise RuntimeError('Unexpected restore settings on a regular task')
    if c.execute("""SELECT 1 FROM tasks WHERE kind='thread' AND (status NOT IN ('open','closed')
                    OR active_worker_principal_id IS NOT NULL OR watchdog_enabled!=0
                    OR blocked_reason IS NOT NULL OR priority!=0)""").fetchone():
      raise RuntimeError('Unexpected Thread state')
    count = c.execute("SELECT COUNT(*) FROM tasks WHERE kind='thread'").fetchone()[0]
    if not args.yes:
      print(f'Dry run. {count} Threads to archive and present as open/cancelled tasks. '
            'Keep a backup and avoid edits during rollback. Use --yes to revert to v46.')
      return 0
    if count:
      c.execute("""CREATE TABLE v47_threads AS
                   SELECT t.id AS task_id,t.project_id,t.version,t.status AS thread_status,
                          s.status,s.priority,s.blocked_reason,s.watchdog_enabled,s.watchdog_idle_sec,
                          s.started_at,s.completed_at
                   FROM tasks t LEFT JOIN task_restore_settings s ON s.task_id=t.id WHERE t.kind='thread'""")
      c.execute("CREATE UNIQUE INDEX ix_v47_threads_id ON v47_threads(task_id)")
      # v46 lacks the Thread-aware history projection. Mask blocked rows for the same audience
      # while preserving the exact text and status for a subsequent upgrade.
      c.execute("""CREATE TABLE v47_thread_history AS
                   SELECT id,task_id,status,summary,detail FROM task_history
                   WHERE task_id IN (SELECT task_id FROM v47_threads) AND (kind='blocked' OR status='closed')""")
      c.execute('CREATE UNIQUE INDEX ix_v47_thread_history_id ON v47_thread_history(id)')
      c.execute("""UPDATE task_history SET summary='Blocked',detail=NULL
                   WHERE kind='blocked' AND id IN (SELECT id FROM v47_thread_history)""")
      c.execute("""UPDATE task_history SET status='cancelled'
                   WHERE status='closed' AND id IN (SELECT id FROM v47_thread_history)""")
      c.execute("UPDATE tasks SET status='cancelled' WHERE kind='thread' AND status='closed'")
    c.execute('DROP TABLE task_restore_settings')
    c.execute('ALTER TABLE tasks DROP COLUMN kind')
    c.execute("UPDATE meta SET value='46' WHERE key='schema_version'")
    check(c)
    c.commit()
    return 0
  finally:
    c.close()


if __name__ == '__main__':
  sys.exit(main())
