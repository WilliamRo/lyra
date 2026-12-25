#!/usr/bin/env python3
"""Offline v71 -> v70. Stop Lyra before --yes. Chats, widgets, Atrium pins, Guest Atrium, wakeups, header lines and local files stay intact.

Drops external storage tables (external_store, remote_files, store_deletes, Task #465 step 2) and empties the
external read cache (<data>/cache/external). First restores any missing live files whose verified copy is still in
<data>/backups/files/ without needing the external storage.

Refuses with "Bring the files back first" while any remote_files row is not 'lost' (unless --force --export FILE).
When only entries in store_deletes remain (for example right after "Bring files back"), --export FILE alone is enough.
"""

import argparse
import hashlib
import hmac
import json
import os
from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile
import time


COPY_CHUNK = 1024 * 1024


def check(c):
  if c.execute('PRAGMA foreign_key_check').fetchone() or c.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
    raise RuntimeError('database integrity check failed')


def is_v71(c):
  version = c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
  return bool(version) and version[0] == '71' and c.execute('PRAGMA user_version').fetchone()[0] == 71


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


def _object_name(folder_id_hex, sha256_hex):
  if not folder_id_hex or len(folder_id_hex) != 64:
    return ''
  try:
    key = bytes.fromhex(folder_id_hex)
  except ValueError:
    return ''
  return hmac.new(key, sha256_hex.encode('ascii'), hashlib.sha256).hexdigest()


def _hash_file(path):
  digest = hashlib.sha256()
  with open(path, 'rb') as fh:
    while chunk := fh.read(COPY_CHUNK):
      digest.update(chunk)
  return digest.hexdigest()


def _copy_checked(src, dst, sha):
  dst.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
  fd, tmp = tempfile.mkstemp(dir=dst.parent, prefix='.restore-')
  try:
    digest = hashlib.sha256()
    with os.fdopen(fd, 'wb') as out, open(src, 'rb') as fh:
      while chunk := fh.read(COPY_CHUNK):
        digest.update(chunk)
        out.write(chunk)
      out.flush()
      os.fsync(out.fileno())
    if digest.hexdigest() != sha:
      return False
    os.replace(tmp, dst)
    return True
  finally:
    if os.path.exists(tmp):
      os.unlink(tmp)


def _place_for_attachment(src, dst, sha):
  """Give an attachment its own verified file (copy, never hard-linking into backups/files)."""
  if dst.is_file():
    try:
      if _hash_file(dst) == sha:
        return True
    except OSError:
      pass
  return _copy_checked(src, dst, sha)


def _plan_restore_from_backups(c, data_dir):
  """Inspect remote_files against disk and <data>/backups/files/ without mutating anything.

  Returns (restorable, remaining_active, lost_rows) where each item in restorable is
  (row, source_path_or_None, missing_dsts).
  """
  att_root = data_dir / 'attachments'
  bk_files = data_dir / 'backups' / 'files'
  rows = [dict(r) for r in c.execute(
    'SELECT sha256, size_bytes, part_bytes, parts_done, state, checked_at, moved_at, read_back_at, damaged_at '
    'FROM remote_files ORDER BY sha256')]
  restorable = []
  remaining_active = []
  lost_rows = []
  for row in rows:
    sha = row['sha256']
    atts = c.execute(
      'SELECT id, storage_relpath FROM attachments WHERE sha256=? AND removed_at IS NULL ORDER BY id', (sha,)
    ).fetchall()
    source = None
    missing_dsts = []
    for att in atts:
      dst = att_root / att['storage_relpath']
      if dst.is_file() and dst.stat().st_size == row['size_bytes'] and _hash_file(dst) == sha:
        if source is None:
          source = dst
      else:
        missing_dsts.append(dst)
    if source is None and missing_dsts:
      blob = bk_files / sha[:2] / sha
      if blob.is_file() and blob.stat().st_size == row['size_bytes'] and _hash_file(blob) == sha:
        source = blob
    can_restore = bool(atts) and (not missing_dsts or source is not None)
    if can_restore:
      restorable.append((row, source, missing_dsts))
    elif row['state'] == 'lost':
      lost_rows.append(row)
    else:
      remaining_active.append(row)
  return restorable, remaining_active, lost_rows


def _apply_restore_from_backups(c, restorable, folder_id):
  """Write planned backup copies back onto disk and queue any remote objects for deletion."""
  restored = []
  failed = []
  for row, source, missing_dsts in restorable:
    sha = row['sha256']
    ok = True
    for dst in missing_dsts:
      if not _place_for_attachment(source, dst, sha):
        ok = False
        break
    if ok:
      if row['state'] != 'lost' and folder_id:
        obj = _object_name(folder_id, sha)
        if obj:
          c.execute('INSERT OR IGNORE INTO store_deletes(object_name, size_bytes, queued_at, tries) VALUES (?,?,?,0)',
                    (obj, row['size_bytes'], time.time()))
      c.execute('DELETE FROM remote_files WHERE sha256=?', (sha,))
      restored.append(sha)
    else:
      failed.append(row)
  return restored, failed


def _public_store(row):
  if not row:
    return None
  d = dict(row)
  d.pop('password_sealed', None)
  return d


def main(argv=None):
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument('db', type=Path)
  action = parser.add_mutually_exclusive_group()
  action.add_argument('--dry-run', action='store_true')
  action.add_argument('--yes', action='store_true')
  parser.add_argument('--force', action='store_true',
                      help='required with --yes when files still exist only on external storage')
  parser.add_argument('--export', type=Path, default=None,
                      help='private JSON export path (mode 0600, O_EXCL/O_NOFOLLOW); required when active files or pending deletes remain')
  args = parser.parse_args(argv)
  if not args.db.is_file():
    print('Expected a database file', file=sys.stderr)
    return 2
  data_dir = args.db.resolve().parent
  c = sqlite3.connect(args.db.resolve().as_uri() + '?mode=' + ('rw' if args.yes else 'ro'), uri=True,
                      isolation_level=None)
  c.row_factory = sqlite3.Row
  exported = None
  try:
    c.execute('PRAGMA temp_store=MEMORY')
    c.execute('PRAGMA foreign_keys=ON')
    c.execute('BEGIN IMMEDIATE' if args.yes else 'BEGIN')
    if not is_v71(c):
      print('Expected schema 71', file=sys.stderr)
      return 2
    check(c)
    store_row = c.execute('SELECT * FROM external_store WHERE id=1').fetchone()
    folder_id = store_row['folder_id'] if store_row else ''
    restorable, active, lost = _plan_restore_from_backups(c, data_dir)
    planned_new_deletes = sum(1 for row, _src, _dsts in restorable if row['state'] != 'lost' and folder_id)
    existing_deletes = [dict(r) for r in c.execute('SELECT object_name, size_bytes, queued_at, tries FROM store_deletes ORDER BY object_name')]
    print(f'files restored from backups: {len(restorable)}; files still on external storage: {len(active)}; '
          f'lost files: {len(lost)}; queued deletes: {len(existing_deletes) + planned_new_deletes}')
    if not args.yes:
      print('Dry run. Use --yes to downgrade to schema 70.')
      return 0
    if active and not (args.force and args.export):
      print('Bring the files back first (or pass --force --export <path> to record them and continue).', file=sys.stderr)
      return 2
    if (existing_deletes or planned_new_deletes) and not args.export:
      print('Pending external-storage deletes remain. Pass --export <path> to save the list and continue.', file=sys.stderr)
      return 2
    restored, failed_restore = _apply_restore_from_backups(c, restorable, folder_id)
    if failed_restore:
      active = active + [r for r in failed_restore if r['state'] != 'lost']
      lost = lost + [r for r in failed_restore if r['state'] == 'lost']
      if active and not (args.force and args.export):
        print('Bring the files back first (or pass --force --export <path> to record them and continue).', file=sys.stderr)
        return 2
    deletes = [dict(r) for r in c.execute('SELECT object_name, size_bytes, queued_at, tries FROM store_deletes ORDER BY object_name')]
    if args.export is not None:
      active_out = []
      for row in active:
        aids = [r[0] for r in c.execute('SELECT id FROM attachments WHERE sha256=? AND removed_at IS NULL ORDER BY id',
                                        (row['sha256'],))]
        active_out.append({**row, 'object_name': _object_name(folder_id, row['sha256']), 'attachment_ids': aids})
      export_private({
        'schema_version': 71,
        'external_store': _public_store(store_row),
        'restored_from_backups': restored,
        'remote_files': active_out,
        'lost_files': lost,
        'store_deletes': deletes,
      }, args.export)
      exported = args.export
    c.execute('DROP INDEX IF EXISTS ix_remote_files_state')
    c.execute('DROP TABLE store_deletes')
    c.execute('DROP TABLE remote_files')
    c.execute('DROP TABLE external_store')
    c.execute("UPDATE meta SET value='70' WHERE key='schema_version'")
    c.execute('PRAGMA user_version=70')
    check(c)
    c.execute('COMMIT')
    exported = None
    cache_dir = data_dir / 'cache' / 'external'
    if cache_dir.is_dir():
      shutil.rmtree(cache_dir, ignore_errors=True)
    print('Downgraded to schema 70.')
    return 0
  except (sqlite3.Error, OSError, RuntimeError) as exc:
    print(f'Downgrade aborted: {exc}', file=sys.stderr)
    return 2
  finally:
    if c.in_transaction:
      c.execute('ROLLBACK')
    c.close()
    if exported is not None:
      exported.unlink(missing_ok=True)


if __name__ == '__main__':
  raise SystemExit(main())
