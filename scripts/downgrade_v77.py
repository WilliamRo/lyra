#!/usr/bin/env python3
"""Offline v78 -> v77. Stop Lyra, back up the DB and attachment store first.

For nonempty public widget shares require a private export. Drops widget_shares,
widget_share_media, and meta.widget_share_secret. Export includes share and file
metadata, not file bytes. Previously pinned attachments unbound in chat become
eligible for orphan cleanup by the old server.
"""

import argparse
import json
import os
from pathlib import Path
import sqlite3
import stat
import sys


TABLES = ('widget_shares', 'widget_share_media')


def revert(c):
  c.execute('DROP TRIGGER IF EXISTS tr_widget_share_media_attachment_delete')
  c.execute('DROP TABLE IF EXISTS widget_share_media')
  c.execute('DROP TABLE IF EXISTS widget_shares')
  c.execute("DELETE FROM meta WHERE key='widget_share_secret'")
  c.execute("UPDATE meta SET value='77' WHERE key='schema_version'")
  c.execute('PRAGMA user_version=77')


def check(c, tables):
  # Match the upgrade's scope. Unrelated legacy references must not block rollback.
  if c.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
    raise RuntimeError('database integrity check failed')
  for table in tables:
    if c.execute(f'PRAGMA foreign_key_check({table})').fetchone():
      raise RuntimeError(f'widget shares downgrade failed foreign key check in {table}')


def _reject_existing_or_symlink(target):
  # Reject symlinks (including dangling symlinks on Windows where O_NOFOLLOW is absent)
  # and any existing destination before opening the export path.
  if os.path.islink(target):
    raise RuntimeError(f'export path must not be a symlink: {target}')
  try:
    st = os.lstat(target)
  except FileNotFoundError:
    return
  if stat.S_ISLNK(st.st_mode) or getattr(st, 'st_reparse_tag', 0):
    raise RuntimeError(f'export path must not be a symlink: {target}')
  raise FileExistsError(f'export path already exists: {target}')


def export_private(c, target):
  # Never replace an existing file or follow the final symlink. Complete the
  # export from the write transaction's snapshot before dropping either table.
  target = Path(target)
  _reject_existing_or_symlink(target)
  flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0)
  fd = os.open(str(target), flags, 0o600)
  try:
    with os.fdopen(fd, 'w', encoding='utf-8', newline='\n') as fh:
      if hasattr(os, 'fchmod'):
        os.fchmod(fh.fileno(), 0o600)
      shares = [dict(r) for r in c.execute('SELECT * FROM widget_shares ORDER BY id')]
      media = [dict(r) for r in c.execute('SELECT * FROM widget_share_media ORDER BY share_id, position, media_key')]
      files = [dict(r) for r in c.execute(
        'SELECT * FROM attachments WHERE id IN (SELECT attachment_id FROM widget_share_media) ORDER BY id'
      )]
      seq = dict(c.execute("SELECT name, seq FROM sqlite_sequence WHERE name='widget_shares'"))
      json.dump(
        {
          'schema_version': 78,
          'widget_shares': shares,
          'widget_share_media': media,
          'files': files,
          'sqlite_sequence': seq,
        },
        fh,
        ensure_ascii=False,
        allow_nan=False,
        indent=2,
      )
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
  parser.add_argument('--force', action='store_true', help='required with --yes for nonempty widget shares')
  parser.add_argument('--export', type=Path, help='new private JSON path (required with --force for share data)')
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
    c.execute('PRAGMA foreign_keys=OFF')
    c.execute('BEGIN IMMEDIATE' if args.yes else 'BEGIN')
    version = c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
    if not version or version[0] != '78' or c.execute('PRAGMA user_version').fetchone()[0] != 78:
      print('Expected schema 78', file=sys.stderr)
      return 2
    check(c, TABLES)
    counts = {t: c.execute(f'SELECT count(*) FROM {t}').fetchone()[0] for t in TABLES}
    print(counts)
    if not args.yes:
      print('Dry run. Use --yes to downgrade to schema 77.')
      return 0
    if any(counts.values()) and not (args.force and args.export):
      print('Preserve widget share data with --force --export <path>.', file=sys.stderr)
      return 2
    if args.export is not None:
      export_private(c, args.export)
    revert(c)
    check(c, ())
    c.execute('COMMIT')
    print('Downgraded to schema 77.')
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
