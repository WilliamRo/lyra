#!/usr/bin/env python3
"""Offline v79 -> v78. Stop Lyra and back up the database first.

Retain all compatible audit rows (including send receipts) and the sequence.
Require a new private export before discarding leases or v79-only metadata.
"""

import argparse
import json
import os
from pathlib import Path
import sqlite3
import stat
import sys


TABLES = ('screen_access_audit', 'screen_leases')
V78 = """CREATE TABLE IF NOT EXISTS screen_access_audit (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  session_ref TEXT,
  principal_id INTEGER NOT NULL REFERENCES principals(id),
  event_kind TEXT NOT NULL CHECK(event_kind IN ('allow','revoke','start','stop','pause','resume',
    'share','unshare','look','show','point','arrange','find','composer_read','composer_edit','undo','send')),
  conversation_id INTEGER REFERENCES conversations(id),
  revision INTEGER,
  outcome TEXT NOT NULL,
  reason TEXT NOT NULL DEFAULT '',
  created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_screen_access_age ON screen_access_audit(created_at);
CREATE INDEX IF NOT EXISTS ix_screen_access_ref ON screen_access_audit(session_ref,event_kind,conversation_id);
CREATE TRIGGER IF NOT EXISTS screen_access_immutable BEFORE UPDATE ON screen_access_audit
BEGIN SELECT RAISE(ABORT, 'screen access audit is append-only'); END;
CREATE TRIGGER IF NOT EXISTS screen_access_prune BEFORE DELETE ON screen_access_audit
WHEN NOT EXISTS(SELECT 1 FROM meta WHERE key='screen_access_prune_before' AND OLD.created_at<=CAST(value AS REAL))
BEGIN SELECT RAISE(ABORT, 'screen access audit is append-only'); END;
"""
NEW_EVENTS = """event_kind NOT IN ('allow','revoke','start','stop','pause','resume',
    'share','unshare','look','show','point','arrange','find','composer_read','composer_edit','undo','send')"""


def counts(c):
  return {'screen_leases': c.execute('SELECT count(*) FROM screen_leases').fetchone()[0],
          'new_events': c.execute('SELECT count(*) FROM screen_access_audit WHERE ' + NEW_EVENTS).fetchone()[0]}


def revert(c):
  seq = c.execute("SELECT seq FROM sqlite_sequence WHERE name='screen_access_audit'").fetchone()
  c.execute('DROP TABLE screen_leases')
  c.execute('CREATE TEMP TABLE old_events AS SELECT * FROM screen_access_audit WHERE NOT (' + NEW_EVENTS + ')')
  c.execute('DROP TABLE screen_access_audit')
  # executescript would commit the caller's transaction.
  buf = ''
  for line in V78.splitlines(True):
    buf += line
    if sqlite3.complete_statement(buf):
      c.execute(buf)
      buf = ''
  c.execute('INSERT INTO screen_access_audit SELECT * FROM old_events')
  c.execute('DROP TABLE old_events')
  if seq:
    c.execute("UPDATE sqlite_sequence SET seq=max(seq,?) WHERE name='screen_access_audit'", (seq[0],))
  else:
    # Keep a never-used audit table absent from sqlite_sequence.
    c.execute("DELETE FROM sqlite_sequence WHERE name='screen_access_audit' AND seq=0")
  c.execute("UPDATE meta SET value='78' WHERE key='schema_version'")
  c.execute('PRAGMA user_version=78')


def check(c, tables):
  # Match the upgrade's scope. Unrelated legacy references must not block rollback.
  if c.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
    raise RuntimeError('database integrity check failed')
  for table in tables:
    if c.execute(f'PRAGMA foreign_key_check({table})').fetchone():
      raise RuntimeError(f'screen downgrade failed foreign key check in {table}')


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
      payload = {'schema_version': 79, 'sqlite_sequence': dict(c.execute(
        "SELECT name,seq FROM sqlite_sequence WHERE name='screen_access_audit'"))}
      for name in TABLES:
        payload[name] = [dict(r) for r in c.execute(f'SELECT * FROM {name} ORDER BY rowid')]
      json.dump(payload, fh, ensure_ascii=False, allow_nan=False)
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
  parser.add_argument('--force', action='store_true', help='required with --yes for active leases or new audit events')
  parser.add_argument('--export', type=Path, help='new private JSON path (required with --force for new data)')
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
    if not version or version[0] != '79' or c.execute('PRAGMA user_version').fetchone()[0] != 79:
      print('Expected schema 79', file=sys.stderr)
      return 2
    check(c, TABLES)
    pending = counts(c)
    print(pending)
    if not args.yes:
      print('Dry run. Use --yes to downgrade to schema 78.')
      return 0
    if any(pending.values()) and not (args.force and args.export):
      print('Preserve lease and audit data with --force --export <path>.', file=sys.stderr)
      return 2
    if args.export is not None:
      export_private(c, args.export)
    revert(c)
    check(c, ('screen_access_audit',))
    c.execute('COMMIT')
    print('Downgraded to schema 78.')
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
