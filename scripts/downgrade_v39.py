#!/usr/bin/env python3
"""Stop Lyra and back up the database first. Export Gantt corrections before returning to schema 38."""

import argparse
import json
import os
from pathlib import Path
import sqlite3
import sys


def main(argv=None):
  ap = argparse.ArgumentParser(description=__doc__)
  ap.add_argument('db', type=Path)
  ap.add_argument('--export', type=Path, required=True, help='new JSON file for the full audit chain')
  ap.add_argument('--yes', action='store_true', help='export and downgrade (default is a dry run)')
  a = ap.parse_args(argv)
  if not a.db.is_file():
    print('Database does not exist', file=sys.stderr)
    return 2
  c = sqlite3.connect(str(a.db), isolation_level=None)
  c.row_factory = sqlite3.Row
  try:
    # Hold the write lock from snapshot to drop. A failed or incomplete export leaves the database untouched.
    c.execute('BEGIN IMMEDIATE' if a.yes else 'BEGIN')
    v = c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
    if not v or v[0] != '39':
      print('Expected schema 39', file=sys.stderr)
      return 2
    table = 'task_gantt_corrections'
    print('Corrections to export', c.execute('SELECT COUNT(*) FROM task_gantt_corrections').fetchone()[0])
    if not a.yes:
      return 0
    try:
      with a.export.open('x', encoding='utf-8') as f:
        rows = [dict(r) for r in c.execute('SELECT * FROM task_gantt_corrections ORDER BY id')]
        json.dump({'schema_version': 39, 'tables': {table: rows}}, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
    except FileExistsError:
      print('Choose a new export file', file=sys.stderr)
      return 2
    c.execute('DROP TABLE task_gantt_corrections')
    c.execute("UPDATE meta SET value='38' WHERE key='schema_version'")
    c.commit()
    return 0
  finally:
    c.close()


if __name__ == '__main__':
  sys.exit(main())
