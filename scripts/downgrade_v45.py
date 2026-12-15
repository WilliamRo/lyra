#!/usr/bin/env python3
"""Offline rollback to v44. Stop Lyra first. Keep both the backup and the origin export private.

The old server cannot enforce per-guest bindings. Leave DB-managed federation off
rather than re-enable the historical global allowlist. Environment overrides still apply.
"""

import argparse
import json
import os
from pathlib import Path
import sqlite3
import sys


LEGACY_KEY = 'guest_trusted_origins'


def check(c):
  if c.execute('PRAGMA foreign_key_check').fetchone() or c.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
    raise RuntimeError('database integrity check failed')


def export_data(c, path):
  with open(path, 'x', encoding='utf-8', opener=lambda p, flags: os.open(p, flags, 0o600)) as out:
    json.dump({'schema_version': 45, 'tables': {
      'guest_shell_origins': [dict(r) for r in c.execute('SELECT * FROM guest_shell_origins ORDER BY principal_id')],
      'owner_prefs': [dict(r) for r in c.execute('SELECT * FROM owner_prefs WHERE key=?', (LEGACY_KEY,))],
    }}, out, ensure_ascii=False)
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
  if not args.db.is_file() or (args.yes and not args.export):
    print('Expected a database file and, for --yes, a new --export path', file=sys.stderr)
    return 2
  mode = 'rw' if args.yes else 'ro'
  c = sqlite3.connect(args.db.resolve().as_uri() + '?mode=' + mode, uri=True, isolation_level=None)
  c.row_factory = sqlite3.Row
  try:
    c.execute('PRAGMA foreign_keys=ON')
    c.execute('BEGIN IMMEDIATE' if args.yes else 'BEGIN')
    version = c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
    if not version or version[0] != '45':
      print('Expected schema 45', file=sys.stderr)
      return 2
    check(c)
    count = c.execute('SELECT count(*) FROM guest_shell_origins').fetchone()[0]
    if not args.yes:
      print(f'Dry run. {count} guest bindings. Use --yes --export PATH to export bindings and legacy origins, '
            'clear DB origin access, revoke shell sessions and revert to v44.')
      return 0
    try:
      export_data(c, args.export)
    except FileExistsError:
      print('Choose a new export file', file=sys.stderr)
      return 2
    c.execute("DELETE FROM web_sessions WHERE id_hash GLOB 'gs:*'")
    c.execute('DELETE FROM owner_prefs WHERE key=?', (LEGACY_KEY,))
    c.execute('DROP TABLE guest_shell_origins')
    c.execute('DROP INDEX ix_web_sessions_user_hash')
    c.execute("UPDATE meta SET value='44' WHERE key='schema_version'")
    check(c)
    c.commit()
    return 0
  finally:
    c.close()


if __name__ == '__main__':
  sys.exit(main())
