#!/usr/bin/env python3
"""Offline v62 -> v61. Stop Lyra before --yes. Existing threads and messages stay intact.

Non-default v62 fields and grants require --force and a private, exclusive
--export file. Keep it with the v61 database. Never silently discard grants.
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


def _export_private(payload, export_path):
  target = Path(export_path)
  if target.is_symlink() or target.exists():
    raise RuntimeError(f'export path already exists or is a symlink: {target}')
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
      fh.flush()
      os.fsync(fh.fileno())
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
                      help='required with --yes when new comment data exists')
  parser.add_argument('--export', type=Path, default=None,
                      help='private JSON export path (mode 0600, O_EXCL/O_NOFOLLOW); required when non-empty')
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
    if not version or version[0] != '62' or c.execute('PRAGMA user_version').fetchone()[0] != 62:
      print('Expected schema 62', file=sys.stderr)
      return 2
    check(c)
    threads = [dict(r) for r in c.execute(
      "SELECT id, highlight_color, quote_prefix, quote_suffix, quote_occurrence, parent_body_sha "
      "FROM comment_threads WHERE highlight_color!='amber' OR quote_prefix IS NOT NULL OR quote_suffix IS NOT NULL "
      "OR quote_occurrence IS NOT NULL OR parent_body_sha IS NOT NULL ORDER BY id")]
    grants = [dict(r) for r in c.execute('SELECT * FROM comment_thread_participants ORDER BY thread_id, principal_id')]
    print(f'Comment metadata rows: {len(threads)}, grants: {len(grants)}')
    if not args.yes:
      print('Dry run. Use --yes to downgrade to schema 61.')
      return 0
    if (threads or grants) and not (args.force and args.export):
      print('Preserve non-empty comment metadata with --force --export <path>.', file=sys.stderr)
      return 2
    if args.export is not None:
      _export_private({'schema_version': 62, 'comment_threads': threads,
                       'comment_thread_participants': grants}, args.export)
    c.execute('DROP TABLE comment_thread_participants')
    for col in ('highlight_color', 'quote_prefix', 'quote_suffix', 'quote_occurrence', 'parent_body_sha'):
      c.execute('ALTER TABLE comment_threads DROP COLUMN ' + col)
    c.execute("UPDATE meta SET value='61' WHERE key='schema_version'")
    c.execute('PRAGMA user_version=61')
    check(c)
    c.execute('COMMIT')
    print('Downgraded to schema 61.')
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
