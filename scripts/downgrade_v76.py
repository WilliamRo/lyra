#!/usr/bin/env python3
"""Offline v77 -> v76. Stop Lyra and back up the database before --yes.

Nonempty eligibility or audit records require --force --export FILE.
The export contains private access metadata. Protect it like a database backup.
"""

import argparse
import json
import os
from pathlib import Path
import sqlite3
import sys


TABLES = ('screen_access_eligibility', 'screen_access_audit')


def check(c, tables=()):
  if c.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
    raise RuntimeError('database integrity check failed')
  # Unrelated legacy references (e.g. task history) are outside this rollback.
  for table in tables:
    if c.execute(f'PRAGMA foreign_key_check({table})').fetchone():
      raise RuntimeError(f'foreign key check failed for {table}')


def export_private(c, target):
  # Never replace an existing file or follow the final symlink. Complete the
  # export from the write transaction's snapshot before dropping either table.
  flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0)
  fd = os.open(str(target), flags, 0o600)
  try:
    with os.fdopen(fd, 'w', encoding='utf-8', newline='\n') as fh:
      if hasattr(os, 'fchmod'):
        os.fchmod(fh.fileno(), 0o600)
      data = {t: [dict(r) for r in c.execute(f'SELECT * FROM {t} ORDER BY 1')] for t in TABLES}
      seq = dict(c.execute('SELECT name,seq FROM sqlite_sequence WHERE name IN (?,?)', TABLES))
      json.dump({'schema_version': 77, **data, 'sqlite_sequence': seq},
                fh, ensure_ascii=False, allow_nan=False, indent=2)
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
  parser.add_argument('--force', action='store_true', help='required with --yes for nonempty access records')
  parser.add_argument('--export', type=Path, help='new private JSON path (required with --force for access records)')
  args = parser.parse_args(argv)
  if not args.db.is_file():
    print('Expected a database file', file=sys.stderr)
    return 2
  c = None
  try:
    uri = args.db.resolve().as_uri() + '?mode=' + ('rw' if args.yes else 'ro')
    c = sqlite3.connect(uri, uri=True, isolation_level=None)
    c.row_factory = sqlite3.Row
    c.execute('PRAGMA temp_store=MEMORY')
    c.execute('PRAGMA foreign_keys=ON')
    c.execute('BEGIN IMMEDIATE' if args.yes else 'BEGIN')
    version = c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
    if not version or version[0] != '77' or c.execute('PRAGMA user_version').fetchone()[0] != 77:
      print('Expected schema 77', file=sys.stderr)
      return 2
    check(c, TABLES)
    counts = {t: c.execute(f'SELECT count(*) FROM {t}').fetchone()[0] for t in TABLES}
    print(counts)
    if not args.yes:
      print('Dry run. Use --yes to downgrade to schema 76.')
      return 0
    if any(counts.values()) and not (args.force and args.export):
      print('Preserve access records with --force --export <path>.', file=sys.stderr)
      return 2
    if args.export is not None:
      export_private(c, args.export)
    c.execute('DROP TRIGGER screen_access_role')
    c.execute('DROP TABLE screen_access_audit')
    c.execute('DROP TABLE screen_access_eligibility')
    c.execute("UPDATE meta SET value='76' WHERE key='schema_version'")
    c.execute('PRAGMA user_version=76')
    check(c)
    c.execute('COMMIT')
    print('Downgraded to schema 76.')
    return 0
  except (sqlite3.Error, OSError, RuntimeError, TypeError, ValueError) as exc:
    print(f'Downgrade aborted: {exc}', file=sys.stderr)
    return 2
  finally:
    if c is not None:
      if c.in_transaction:
        c.execute('ROLLBACK')
      c.close()


if __name__ == '__main__':
  raise SystemExit(main())
