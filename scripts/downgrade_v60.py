#!/usr/bin/env python3
"""Offline v61 to v60 rollback. Stop Lyra and retain a private full v61 backup before using --yes.

Drops widget_lifecycle_audit_immutable, ix_widget_lifecycle_audit_msg, ix_widget_edit_leases_expires,
widget_lifecycle_audit, and widget_edit_leases; rebuilds widget_collaborators without scope (preserving
all collaborator rows); clears and drops widget_states.ended_reason and ended_by_principal_id; and
restores meta.schema_version and PRAGMA user_version back to 60. Non-empty rollback requires both
--force and a private 0600 JSON --export path (created exclusively without following symlinks).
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


def _export_private(c, export_path, payload):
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
  except BaseException:
    try:
      target.unlink()
    except OSError:
      pass
    raise


def _table_exists(c, name):
  return bool(c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone())


def _cols(c, name):
  return {r[1] for r in c.execute(f'PRAGMA table_info({name})').fetchall()}


def main(argv=None):
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument('db', type=Path)
  action = parser.add_mutually_exclusive_group()
  action.add_argument('--dry-run', action='store_true')
  action.add_argument('--yes', action='store_true')
  parser.add_argument('--force', action='store_true',
                      help='required with --yes when v61 tables or columns contain data')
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
    if not version or version[0] != '61' or c.execute('PRAGMA user_version').fetchone()[0] != 61:
      print('Expected schema 61', file=sys.stderr)
      return 2
    check(c)
    has_leases = _table_exists(c, 'widget_edit_leases')
    has_audit = _table_exists(c, 'widget_lifecycle_audit')
    wc_cols = _cols(c, 'widget_collaborators')
    ws_cols = _cols(c, 'widget_states')
    has_scope = 'scope' in wc_cols
    has_reason = 'ended_reason' in ws_cols
    has_by = 'ended_by_principal_id' in ws_cols

    leases = [dict(r) for r in c.execute('SELECT * FROM widget_edit_leases ORDER BY message_id')] if has_leases else []
    audits = [dict(r) for r in c.execute('SELECT * FROM widget_lifecycle_audit ORDER BY id')] if has_audit else []
    code_collabs = ([dict(r) for r in c.execute("SELECT * FROM widget_collaborators WHERE scope != 'state' ORDER BY id")]
                    if has_scope else [])
    if has_reason or has_by:
      conds = []
      if has_reason:
        conds.append('ended_reason IS NOT NULL')
      if has_by:
        conds.append('ended_by_principal_id IS NOT NULL')
      sel_cols = ['message_id']
      if has_reason:
        sel_cols.append('ended_reason')
      if has_by:
        sel_cols.append('ended_by_principal_id')
      end_meta = [dict(r) for r in c.execute(
        f"SELECT {', '.join(sel_cols)} FROM widget_states WHERE {' OR '.join(conds)} ORDER BY message_id"
      )]
    else:
      end_meta = []

    total = len(leases) + len(audits) + len(code_collabs) + len(end_meta)
    print(f'v61 rows/fields to drop: leases={len(leases)} lifecycle_audit={len(audits)} '
          f'code_collaborators={len(code_collabs)} ended_meta={len(end_meta)}')
    if not args.yes:
      print('Dry run. Use --yes to downgrade to schema 60.')
      return 0
    if total > 0 and (not args.force or args.export is None):
      print('Refusing to drop non-empty v61 data without both --force and --export <path>.', file=sys.stderr)
      c.execute('ROLLBACK')
      return 2
    if args.export is not None:
      _export_private(c, args.export, {
        'schema_version': 61,
        'widget_edit_leases': leases,
        'widget_lifecycle_audit': audits,
        'code_collaborators': code_collabs,
        'widget_ended_meta': end_meta,
      })

    c.execute('DROP TRIGGER IF EXISTS widget_lifecycle_audit_immutable')
    c.execute('DROP INDEX IF EXISTS ix_widget_lifecycle_audit_msg')
    c.execute('DROP INDEX IF EXISTS ix_widget_edit_leases_expires')
    c.execute('DROP TABLE IF EXISTS widget_lifecycle_audit')
    c.execute('DROP TABLE IF EXISTS widget_edit_leases')

    if has_scope:
      c.execute(
        'CREATE TABLE widget_collaborators_v60 ('
        'id INTEGER PRIMARY KEY,'
        'message_id INTEGER NOT NULL REFERENCES widget_states(message_id) ON DELETE CASCADE,'
        'principal_id INTEGER REFERENCES principals(id) ON DELETE CASCADE,'
        "effect TEXT NOT NULL CHECK (effect IN ('allow','deny')),"
        'granted_by INTEGER NOT NULL REFERENCES principals(id),'
        'granted_at REAL NOT NULL)'
      )
      c.execute(
        'INSERT INTO widget_collaborators_v60(id,message_id,principal_id,effect,granted_by,granted_at) '
        'SELECT id,message_id,principal_id,effect,granted_by,granted_at FROM widget_collaborators'
      )
      c.execute('DROP TABLE widget_collaborators')
      c.execute('ALTER TABLE widget_collaborators_v60 RENAME TO widget_collaborators')
      c.execute(
        'CREATE UNIQUE INDEX IF NOT EXISTS ix_widget_collaborator_person '
        'ON widget_collaborators(message_id, principal_id) WHERE principal_id IS NOT NULL'
      )
      c.execute(
        'CREATE UNIQUE INDEX IF NOT EXISTS ix_widget_collaborator_everyone '
        'ON widget_collaborators(message_id) WHERE principal_id IS NULL'
      )

    if has_reason or has_by:
      sets = []
      if has_reason:
        sets.append('ended_reason=NULL')
      if has_by:
        sets.append('ended_by_principal_id=NULL')
      c.execute(f"UPDATE widget_states SET {', '.join(sets)}")
    if has_reason:
      c.execute('ALTER TABLE widget_states DROP COLUMN ended_reason')
    if has_by:
      c.execute('ALTER TABLE widget_states DROP COLUMN ended_by_principal_id')

    c.execute("UPDATE meta SET value='60' WHERE key='schema_version'")
    c.execute('PRAGMA user_version=60')
    check(c)
    c.execute('COMMIT')
    print('Downgraded to schema 60.')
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
