#!/usr/bin/env python3
"""Offline rollback to v41. Stop Lyra first and keep the backup and skills export private."""

import argparse
import json
import os
from pathlib import Path
import sqlite3
import sys


TABLES = ('skills', 'skill_revisions', 'skill_reads')
SKILL_EVENTS = "type IN ('skill','skill_read')"


def export_data(c, path):
  with open(path, 'x', encoding='utf-8', opener=lambda p, flags: os.open(p, flags, 0o600)) as out:
    out.write('{"schema_version":42,"tables":{')
    for i, table in enumerate((*TABLES, 'events')):
      if i:
        out.write(',')
      out.write(json.dumps(table) + ':[')
      query = f'SELECT * FROM {table}' + (' WHERE ' + SKILL_EVENTS if table == 'events' else '')
      for n, row in enumerate(c.execute(query)):
        if n:
          out.write(',')
        json.dump(dict(row), out, ensure_ascii=False)
      out.write(']')
    out.write('}}')
    out.flush()
    os.fsync(out.fileno())


def main(argv=None):
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument('db', type=Path)
  parser.add_argument('--export', type=Path, required=True)
  parser.add_argument('--yes', action='store_true')
  args = parser.parse_args(argv)
  if not args.db.is_file():
    return 2
  c = sqlite3.connect(str(args.db), isolation_level=None)
  c.row_factory = sqlite3.Row
  try:
    c.execute('PRAGMA foreign_keys=ON')
    c.execute('BEGIN IMMEDIATE' if args.yes else 'BEGIN')
    version = c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
    if not version or version[0] != '42':
      print('Expected schema 42', file=sys.stderr)
      return 2
    if not args.yes:
      print('Dry run. Use --yes to export skills and revert to v41.')
      return 0
    try:
      export_data(c, args.export)
    except FileExistsError:
      print('Choose a new export file', file=sys.stderr)
      return 2
    c.execute('DROP TRIGGER IF EXISTS tr_project_skills_delete')
    c.execute('DROP TRIGGER IF EXISTS tr_agent_skills_delete')
    c.execute('DELETE FROM events WHERE ' + SKILL_EVENTS)
    for table in reversed(TABLES):
      c.execute(f'DROP TABLE {table}')
    c.execute("UPDATE meta SET value='41' WHERE key='schema_version'")
    if c.execute('PRAGMA foreign_key_check').fetchone() or c.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
      raise RuntimeError('database integrity check failed')
    c.commit()
    return 0
  finally:
    c.close()


if __name__ == '__main__':
  sys.exit(main())
