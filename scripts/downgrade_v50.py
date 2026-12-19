#!/usr/bin/env python3
"""Offline v51 to v50 rollback. Stop Lyra and retain a private backup before using --yes.

Remove all edit grants, attribution and history. Re-upgrading starts with collaboration off.
The optional private export excludes token hashes, widget bundles and private states.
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


def export_data(c, path):
  queries = (
    ('guest_invites', 'SELECT id, can_edit_widget_state FROM guest_invites ORDER BY id'),
    ('guest_tokens', 'SELECT principal_id, can_edit_widget_state FROM guest_tokens ORDER BY principal_id'),
    ('guest_projects', 'SELECT invite_id, project_id, edit_widget_state FROM guest_projects ORDER BY invite_id, project_id'),
    ('guest_tasks', 'SELECT invite_id, task_id, edit_widget_state FROM guest_tasks ORDER BY invite_id, task_id'),
    ('widget_states', 'SELECT message_id, last_edited_by_principal_id, last_edited_at FROM widget_states ORDER BY message_id'),
    ('widget_collaborators', 'SELECT * FROM widget_collaborators ORDER BY id'),
    ('widget_state_audit', 'SELECT * FROM widget_state_audit ORDER BY id'),
  )
  with open(path, 'x', encoding='utf-8', opener=lambda p, flags: os.open(p, flags, 0o600)) as out:
    out.write('{"schema_version":51,"tables":{')
    for tidx, (name, query) in enumerate(queries):
      if tidx:
        out.write(',')
      out.write(json.dumps(name) + ':[')
      for ridx, row in enumerate(c.execute(query)):
        if ridx:
          out.write(',')
        json.dump(dict(row), out, ensure_ascii=False)
      out.write(']')
    out.write('}}')
    out.flush()
    os.fsync(out.fileno())


def main(argv=None):
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument('db', type=Path)
  parser.add_argument('--export', type=Path)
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
  c.execute('PRAGMA temp_store=MEMORY')
  try:
    c.execute('PRAGMA foreign_keys=ON')
    c.execute('BEGIN IMMEDIATE' if args.yes else 'BEGIN')
    version = c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
    if not version or version[0] != '51' or c.execute('PRAGMA user_version').fetchone()[0] != 51:
      print('Expected schema 51', file=sys.stderr)
      return 2
    check(c)
    for table in ('widget_collaborators', 'widget_state_audit'):
      print(f'{table} rows to drop: {c.execute(f"SELECT count(*) FROM {table}").fetchone()[0]}')
    if not args.yes:
      print('Dry run. Use --yes to downgrade to schema 50.')
      return 0
    if args.export is not None:
      try:
        export_data(c, args.export)
      except FileExistsError:
        print('Choose a new export file', file=sys.stderr)
        return 2
    c.execute('DROP TRIGGER widget_state_audit_immutable')
    c.execute('DROP TABLE widget_state_audit')
    c.execute('DROP TABLE widget_collaborators')
    c.execute('ALTER TABLE widget_states DROP COLUMN last_edited_at')
    c.execute('ALTER TABLE widget_states DROP COLUMN last_edited_by_principal_id')
    c.execute('ALTER TABLE guest_tasks DROP COLUMN edit_widget_state')
    c.execute('ALTER TABLE guest_projects DROP COLUMN edit_widget_state')
    c.execute('ALTER TABLE guest_tokens DROP COLUMN can_edit_widget_state')
    c.execute('ALTER TABLE guest_invites DROP COLUMN can_edit_widget_state')
    c.execute("UPDATE meta SET value='50' WHERE key='schema_version'")
    c.execute('PRAGMA user_version=50')
    check(c)
    c.commit()
    return 0
  except (sqlite3.Error, OSError, RuntimeError) as exc:
    print(f'Downgrade aborted: {exc}', file=sys.stderr)
    return 2
  finally:
    c.close()


if __name__ == '__main__':
  sys.exit(main())
