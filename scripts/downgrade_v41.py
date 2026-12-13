#!/usr/bin/env python3
"""Offline only. Stop Lyra and back up the DB and assets first. Keep the export private.

A v40 server cannot present one-way chats. Export their rows and attachment metadata, leaving
the files in the asset backup. Preserve group posts, exporting their API provenance separately.
"""
import argparse
import json
import os
from pathlib import Path
import sqlite3
import sys


# Freeze all affected IDs before deleting links. Remove dependents before their parents.
BY_CHAT = 'conversation_id IN (SELECT id FROM dm_chats)'
BY_MSG = 'message_id IN (SELECT id FROM dm_messages)'
ROWS = {
  'conversation_reads': BY_CHAT,
  'conversation_members': BY_CHAT,
  'favorites': "item_type='message' AND item_id IN (SELECT id FROM dm_messages)",
  'message_mentions': BY_MSG,
  'message_attachments': BY_MSG,
  'message_progress': BY_MSG,
  'delivery_progress': BY_MSG,
  'delivery_attempts': BY_MSG,
  'message_deliveries': BY_MSG,
  'reactions': BY_MSG,
  'attachments': 'id IN (SELECT id FROM dm_files)',
  'messages': 'id IN (SELECT id FROM dm_messages)',
  'conversations': 'id IN (SELECT id FROM dm_chats)',
  'events': "json_extract(payload,'$.conversation_kind')='agent_guest'",
}


def export_data(c, path):
  queries = {'guest_tokens': 'SELECT * FROM guest_tokens',
             'message_sources': "SELECT id,source FROM messages WHERE source!='human'"}
  queries.update({table: f'SELECT * FROM {table} WHERE {where}' for table, where in ROWS.items()})
  with open(path, 'x', encoding='utf-8', opener=lambda p, flags: os.open(p, flags, 0o600)) as out:
    out.write('{"schema_version":41,"tables":{')
    for idx, (table, query) in enumerate(queries.items()):
      if idx:
        out.write(',')
      out.write(json.dumps(table) + ':[')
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
    if not version or version[0] != '41':
      print('Expected schema 41', file=sys.stderr)
      return 2
    if not args.yes:
      print('Dry run. Use --yes to export Guest credentials, one-way chats and message sources and revert to v40.')
      return 0
    c.execute("CREATE TEMP TABLE dm_chats AS SELECT id FROM conversations WHERE kind='agent_guest'")
    c.execute('CREATE TEMP TABLE dm_messages AS SELECT id FROM messages WHERE ' + BY_CHAT)
    c.execute('CREATE TEMP TABLE dm_files AS SELECT attachment_id AS id FROM message_attachments WHERE ' + BY_MSG)
    try:
      export_data(c, args.export)
    except FileExistsError:
      print('Choose a new export file', file=sys.stderr)
      return 2
    for table, where in ROWS.items():
      c.execute(f'DELETE FROM {table} WHERE {where}')
    c.execute('DROP TABLE guest_tokens')  # also removes ix_guest_tokens_hash
    c.execute('ALTER TABLE messages DROP COLUMN source')
    c.execute("UPDATE meta SET value='40' WHERE key='schema_version'")
    if c.execute('PRAGMA foreign_key_check').fetchone() or c.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
      raise RuntimeError('database integrity check failed')
    c.commit()
    return 0
  finally:
    c.close()


if __name__ == '__main__':
  sys.exit(main())
