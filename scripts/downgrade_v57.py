#!/usr/bin/env python3
"""Offline v58 to v57 rollback. Stop Lyra and retain a private full v58 backup before using --yes.

Drops atrium_icon_audit_append_only, ix_atrium_icon_audit_rev, atrium_icon_audit,
ix_atrium_custom_icons_uploader, ix_atrium_custom_icons_created, atrium_custom_icons,
and meta.atrium_icons_rev added in schema v58, resets any sha256:% atrium_items.icon_ref
to deterministic auto glyph refs (bumping meta.atrium_rev and logging set_icon audit rows
with reason 'downgrade_v57'), and restores meta.schema_version and PRAGMA user_version
back to 57. Requires explicit --force when custom icons, audit rows, or sha256:% item refs
exist. Optionally writes a private 0600 JSON export first (library metadata and item
assignments only — not WebP file bytes; keep a full v58 backup to restore custom icon files
after a future re-upgrade, since v58 server startup may sweep unreferenced files).
"""

import argparse
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import time


_PICKABLE_TONES = (
  'slate', 'ink', 'dusk', 'plum', 'rose', 'clay',
  'ochre', 'olive', 'sage', 'teal', 'harbour',
)
_ICON_KEYWORDS = (
  (('poker', "hold'em", 'card'), 'cards'),
  (('dice', 'roll'), 'dice'),
  (('chess', 'board', 'grid'), 'board'),
  (('score', 'leaderboard'), 'trophy'),
  (('music', 'audio', 'player', 'playlist', 'song'), 'note'),
  (('radio', 'stream', 'broadcast'), 'radio'),
  (('photo', 'image', 'gallery', 'camera'), 'camera'),
  (('chart', 'stats', 'bar'), 'chart'),
  (('trend', 'forecast', 'growth'), 'trend'),
  (('monitor', 'status', 'vitals', 'eeg'), 'pulse'),
  (('poll', 'vote', 'survey'), 'poll'),
  (('todo', 'checklist', 'tasks'), 'checklist'),
  (('calendar', 'schedule'), 'calendar'),
  (('timer', 'pomodoro', 'countdown', 'clock'), 'timer'),
  (('chat', 'thread'), 'chat'),
  (('report', 'doc', 'spec'), 'doc'),
  (('book', 'reading', 'paper'), 'book'),
  (('map', 'route', 'location'), 'map'),
  (('world', 'translate', 'globe'), 'globe'),
  (('lab', 'experiment'), 'flask'),
  (('code', 'diff', 'snippet'), 'code'),
  (('terminal', 'shell', 'log'), 'term'),
  (('draw', 'design', 'colour', 'palette'), 'palette'),
)
_KEYWORD_RULES = tuple(
  (
    tuple(re.compile(r'(?<![a-z0-9])' + re.escape(kw) + r'(?:s)?(?![a-z0-9])') for kw in keywords),
    glyph,
  )
  for keywords, glyph in _ICON_KEYWORDS
)


def _fnv1a_32(value):
  h = 0x811C9DC5
  for b in str(value).encode('utf-8'):
    h ^= b
    h = (h * 0x01000193) & 0xFFFFFFFF
  return h


def _resolve_auto_icon_ref(message_id, title):
  text = (title or '').lower()
  glyph = 'spark'
  for patterns, candidate in _KEYWORD_RULES:
    if any(rx.search(text) for rx in patterns):
      glyph = candidate
      break
  tone = _PICKABLE_TONES[_fnv1a_32(message_id) % len(_PICKABLE_TONES)]
  return f'glyph:{glyph}:{tone}'


def check(c):
  if c.execute('PRAGMA foreign_key_check').fetchone() or c.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
    raise RuntimeError('database integrity check failed')


def _export_private(c, export_path, has_icons, has_audit, sha_items):
  target = Path(export_path)
  if target.is_symlink() or target.exists():
    raise RuntimeError(f'export path already exists or is a symlink: {target}')
  icons = [dict(r) for r in c.execute('SELECT * FROM atrium_custom_icons ORDER BY id')] if has_icons else []
  audit = [dict(r) for r in c.execute('SELECT * FROM atrium_icon_audit ORDER BY id')] if has_audit else []
  assignments = [
    {
      'item_id': r['id'],
      'widget_message_id': r['widget_message_id'],
      'icon_ref': r['icon_ref'],
    }
    for r in sha_items
  ]
  payload = {
    'schema_version': 58,
    'atrium_custom_icons': icons,
    'atrium_icon_audit': audit,
    'item_assignments': assignments,
  }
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


def main(argv=None):
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument('db', type=Path)
  action = parser.add_mutually_exclusive_group()
  action.add_argument('--dry-run', action='store_true')
  action.add_argument('--yes', action='store_true')
  parser.add_argument('--force', action='store_true',
                      help='required with --yes when custom icons, audit rows, or sha256 item refs exist')
  parser.add_argument('--export', type=Path, default=None,
                      help='optional private JSON export path (mode 0600, metadata & assignments only; keep a v58 backup for WebP files)')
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
    if not version or version[0] != '58' or c.execute('PRAGMA user_version').fetchone()[0] != 58:
      print('Expected schema 58', file=sys.stderr)
      return 2
    check(c)
    has_icons = bool(c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='atrium_custom_icons'").fetchone())
    has_audit = bool(c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='atrium_icon_audit'").fetchone())
    has_items = bool(c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='atrium_items'").fetchone())
    icon_count = int(c.execute('SELECT count(*) FROM atrium_custom_icons').fetchone()[0]) if has_icons else 0
    audit_count = int(c.execute('SELECT count(*) FROM atrium_icon_audit').fetchone()[0]) if has_audit else 0
    sha_items = (
      c.execute(
        "SELECT i.id, i.widget_message_id, i.icon_ref, COALESCE(w.title, '') AS title "
        "FROM atrium_items i LEFT JOIN widget_states w ON w.message_id = i.widget_message_id "
        "WHERE i.icon_ref LIKE 'sha256:%' ORDER BY i.id"
      ).fetchall()
      if has_items else []
    )
    print(f'atrium_custom_icons rows to drop: {icon_count}')
    print(f'atrium_icon_audit rows to drop: {audit_count}')
    print(f'atrium_items sha256 refs to reset: {len(sha_items)}')
    if not args.yes:
      print('Dry run. Use --yes to downgrade to schema 57.')
      return 0
    if (icon_count > 0 or audit_count > 0 or sha_items) and not args.force:
      print(
        'Refusing to drop non-empty custom icon tables or reset sha256 item refs without --force '
        '(use --export <path> to archive rows and item assignments first).',
        file=sys.stderr,
      )
      c.execute('ROLLBACK')
      return 2
    if args.export is not None:
      _export_private(c, args.export, has_icons, has_audit, sha_items)
    if sha_items:
      rev_row = c.execute("SELECT value FROM meta WHERE key='atrium_rev'").fetchone()
      new_rev = (int(rev_row[0]) if rev_row and rev_row[0] is not None else 0) + 1
      c.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('atrium_rev', ?)", (str(new_rev),))
      has_atrium_audit = bool(
        c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='atrium_audit'").fetchone()
      )
      now = time.time()
      for row in sha_items:
        fallback = _resolve_auto_icon_ref(row['widget_message_id'], row['title'])
        c.execute('UPDATE atrium_items SET icon_ref=?, updated_at=? WHERE id=?', (fallback, now, row['id']))
        if has_atrium_audit:
          c.execute(
            'INSERT INTO atrium_audit(rev, actor_principal_id, op, target_kind, target_id, '
            'widget_message_id, before_json, after_json, client_op_id, request_hash, response_json, created_at) '
            'VALUES (?, NULL, ?, ?, ?, ?, ?, ?, NULL, NULL, NULL, ?)',
            (
              new_rev, 'set_icon', 'item', row['id'], row['widget_message_id'],
              json.dumps({'icon_ref': row['icon_ref']}),
              json.dumps({'icon_ref': fallback, 'reason': 'downgrade_v57'}),
              now,
            ),
          )
    c.execute('DROP TRIGGER IF EXISTS atrium_icon_audit_append_only')
    c.execute('DROP INDEX IF EXISTS ix_atrium_icon_audit_rev')
    c.execute('DROP TABLE IF EXISTS atrium_icon_audit')
    c.execute('DROP INDEX IF EXISTS ix_atrium_custom_icons_uploader')
    c.execute('DROP INDEX IF EXISTS ix_atrium_custom_icons_created')
    c.execute('DROP TABLE IF EXISTS atrium_custom_icons')
    c.execute("DELETE FROM meta WHERE key='atrium_icons_rev'")
    c.execute("UPDATE meta SET value='57' WHERE key='schema_version'")
    c.execute('PRAGMA user_version=57')
    check(c)
    c.execute('COMMIT')
    print('Downgraded to schema 57.')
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
