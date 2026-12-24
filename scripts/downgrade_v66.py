#!/usr/bin/env python3
"""Offline v67 -> v66. Stop Lyra before --yes. Chats, widgets, images and .txt, .patch and .bundle files stay intact.

Schema 66 cannot hold the files Task #465 added: it cannot back up a data folder that lists one. All of them, whatever
their type or size, are stored with a .bin name, and their rows go away here. If there are any, that needs --force and a
private, exclusive --export file, which lists each file with its place on the disk and its SHA-256. The files themselves
stay on the disk. A message that had nothing but such files gets their names as its text, so it does not end up empty.
Files that were still being uploaded are dropped.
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


def is_v67(c):
  version = c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
  return bool(version) and version[0] == '67' and c.execute('PRAGMA user_version').fetchone()[0] == 67


def export_private(payload, target):
  if target.is_symlink() or target.exists():
    raise RuntimeError(f'export path already exists or is a symlink: {target}')
  flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0)
  fd = os.open(str(target), flags, 0o600)
  try:
    with os.fdopen(fd, 'wb') as fh:
      if hasattr(os, 'fchmod'):
        os.fchmod(fh.fileno(), 0o600)
      fh.write(json.dumps(payload, ensure_ascii=False, indent=2).encode('utf-8'))
      fh.flush()
      os.fsync(fh.fileno())
  except BaseException:
    target.unlink(missing_ok=True)
    raise


def large_files(c):
  return [dict(r) for r in c.execute(
    'SELECT a.id, a.filename, a.mime_type, a.size_bytes, a.sha256, a.storage_relpath, a.uploader_id, a.created_at, '
    'a.removed_at, a.removed_by, ma.message_id, ma.position, m.conversation_id FROM attachments a '
    'LEFT JOIN message_attachments ma ON ma.attachment_id=a.id LEFT JOIN messages m ON m.id=ma.message_id '
    "WHERE a.storage_relpath LIKE '%.bin' OR a.removed_at IS NOT NULL ORDER BY a.id")]


def drop_files(c, files):
  """Take the rows out, and return the messages that got file names as their text."""
  names = {}
  for f in files:
    if f['message_id'] is not None:
      names.setdefault(f['message_id'], []).append(f['filename'] + (' (removed)' if f['removed_at'] is not None else ''))
    c.execute('DELETE FROM message_attachments WHERE attachment_id=?', (f['id'],))
    c.execute('DELETE FROM attachments WHERE id=?', (f['id'],))
  filled = []
  for mid, leaves in sorted(names.items()):
    if c.execute("UPDATE messages SET body=? WHERE id=? AND trim(body)='' "
                 'AND NOT EXISTS (SELECT 1 FROM message_attachments WHERE message_id=messages.id)',
                 ('\n'.join(f'[File] {leaf}' for leaf in leaves), mid)).rowcount:
      filled.append(mid)
  return filled


def main(argv=None):
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument('db', type=Path)
  action = parser.add_mutually_exclusive_group()
  action.add_argument('--dry-run', action='store_true')
  action.add_argument('--yes', action='store_true')
  parser.add_argument('--force', action='store_true', help='required with --yes when there is anything to lose')
  parser.add_argument('--export', type=Path, default=None,
                      help='private JSON export path (mode 0600, O_EXCL/O_NOFOLLOW); required when non-empty')
  args = parser.parse_args(argv)
  if not args.db.is_file():
    print('Expected a database file', file=sys.stderr)
    return 2
  c = sqlite3.connect(args.db.resolve().as_uri() + '?mode=' + ('rw' if args.yes else 'ro'), uri=True,
                      isolation_level=None)
  c.row_factory = sqlite3.Row
  exported = None
  try:
    c.execute('PRAGMA temp_store=MEMORY')
    c.execute('PRAGMA foreign_keys=ON')
    c.execute('BEGIN IMMEDIATE' if args.yes else 'BEGIN')
    if not is_v67(c):
      print('Expected schema 67', file=sys.stderr)
      return 2
    check(c)
    files = large_files(c)
    unfinished = c.execute('SELECT count(*) FROM attachment_uploads').fetchone()[0]
    print(f'files schema 66 cannot hold: {len(files)} ({sum(f["size_bytes"] for f in files)} bytes); '
          f'unfinished uploads: {unfinished}')
    if not args.yes:
      print('Dry run. Use --yes to downgrade to schema 66.')
      return 0
    if files and not (args.force and args.export):
      print('These files would disappear from their messages. Preserve the list with --force --export <path>.', file=sys.stderr)
      return 2
    filled = drop_files(c, files)
    if args.export is not None:
      export_private({'schema_version': 67, 'folder': 'attachments', 'large_files': files,
                      'messages_given_file_names': filled}, args.export)
      exported = args.export
    c.execute('DROP TABLE attachment_uploads')
    c.execute('ALTER TABLE attachments DROP COLUMN removed_at')
    c.execute('ALTER TABLE attachments DROP COLUMN removed_by')
    c.execute("UPDATE meta SET value='66' WHERE key='schema_version'")
    c.execute('PRAGMA user_version=66')
    check(c)
    c.execute('COMMIT')
    exported = None
    print('Downgraded to schema 66.')
    return 0
  except (sqlite3.Error, OSError, RuntimeError) as exc:
    print(f'Downgrade aborted: {exc}', file=sys.stderr)
    return 2
  finally:
    if c.in_transaction:
      c.execute('ROLLBACK')
    c.close()
    if exported is not None:
      exported.unlink(missing_ok=True)      # nothing changed, so a second try can use the same path


if __name__ == '__main__':
  raise SystemExit(main())
