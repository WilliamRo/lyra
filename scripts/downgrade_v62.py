#!/usr/bin/env python3
"""Offline v63 -> v62. Stop Lyra before --yes. Existing threads, replies and grants stay intact.

Widget comment metadata (anchor_kind='widget', anchor_section, parent_body_sha) requires --force
and a private, exclusive --export file. Widget threads are converted to anchor_kind='body' so
threads and replies remain readable on v62 (shown as unanchored).
"""

import argparse
import json
import os
from pathlib import Path
import sqlite3
import sys

V62_COMMENT_THREADS_DDL = """
CREATE TABLE comment_threads_v62 (
  id INTEGER PRIMARY KEY,
  conversation_id INTEGER NOT NULL REFERENCES conversations(id),
  parent_message_id INTEGER NOT NULL REFERENCES messages(id),
  quote_text TEXT NOT NULL,
  anchor_kind TEXT NOT NULL DEFAULT 'body' CHECK (anchor_kind IN ('body', 'question_card')),
  created_by INTEGER NOT NULL REFERENCES principals(id),
  default_target_id INTEGER REFERENCES principals(id),
  dismissed_at REAL,
  dismissed_by INTEGER REFERENCES principals(id),
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL,
  highlight_color TEXT NOT NULL DEFAULT 'amber' CHECK (highlight_color IN ('amber','peach','rose','lilac','sky','mint')),
  quote_prefix TEXT CHECK (length(quote_prefix)<=32),
  quote_suffix TEXT CHECK (length(quote_suffix)<=32),
  quote_occurrence INTEGER CHECK (quote_occurrence>=0),
  parent_body_sha TEXT
)
"""

V62_COLS = (
  'id, conversation_id, parent_message_id, quote_text, anchor_kind, '
  'created_by, default_target_id, dismissed_at, dismissed_by, created_at, updated_at, '
  'highlight_color, quote_prefix, quote_suffix, quote_occurrence, parent_body_sha'
)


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
                      help='required with --yes when widget comment data exists')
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
    # Phase 1: check version, integrity, and widget comment rows with foreign keys ON.
    c.execute('PRAGMA foreign_keys=ON')
    c.execute('BEGIN')
    version = c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
    if not version or version[0] != '63' or c.execute('PRAGMA user_version').fetchone()[0] != 63:
      print('Expected schema 63', file=sys.stderr)
      return 2
    check(c)
    rows = [dict(r) for r in c.execute(
      "SELECT id, anchor_kind, anchor_section, parent_body_sha "
      "FROM comment_threads WHERE anchor_kind='widget' OR anchor_section IS NOT NULL ORDER BY id"
    )]
    print(f'Widget comment rows: {len(rows)}')
    if not args.yes:
      print('Dry run. Use --yes to downgrade to schema 62.')
      return 0
    if rows and not (args.force and args.export):
      print('Preserve non-empty widget comment metadata with --force --export <path>.', file=sys.stderr)
      return 2
    if args.export is not None:
      _export_private({'schema_version': 63, 'comment_threads': rows}, args.export)
    c.execute('ROLLBACK')

    # Phase 2: atomic rebuild with foreign keys OFF so DROP TABLE does not cascade-delete grants.
    c.execute('PRAGMA foreign_keys=OFF')
    c.execute('BEGIN IMMEDIATE')
    version2 = c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
    if not version2 or version2[0] != '63' or c.execute('PRAGMA user_version').fetchone()[0] != 63:
      print('Expected schema 63', file=sys.stderr)
      return 2
    c.execute(V62_COMMENT_THREADS_DDL)
    select_cols = V62_COLS.replace(
      'anchor_kind,',
      "CASE WHEN anchor_kind='widget' THEN 'body' ELSE anchor_kind END,",
      1,
    )
    c.execute(f'INSERT INTO comment_threads_v62({V62_COLS}) SELECT {select_cols} FROM comment_threads')
    c.execute('DROP TABLE comment_threads')
    c.execute('ALTER TABLE comment_threads_v62 RENAME TO comment_threads')
    c.execute('CREATE INDEX IF NOT EXISTS ix_comment_threads_parent ON comment_threads(parent_message_id, id)')
    c.execute('CREATE INDEX IF NOT EXISTS ix_comment_threads_conv ON comment_threads(conversation_id, parent_message_id, id)')
    c.execute("UPDATE meta SET value='62' WHERE key='schema_version'")
    c.execute('PRAGMA user_version=62')
    c.execute('COMMIT')

    # Phase 3: re-enable foreign keys and verify integrity.
    c.execute('PRAGMA foreign_keys=ON')
    check(c)
    print('Downgraded to schema 62.')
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
