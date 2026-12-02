# =============================================================================
# backup.py: Consistent online backups and verified restores (stdlib only).
# =============================================================================

from datetime import datetime
import hashlib
import json
import os
import re
import tempfile
from pathlib import Path
import shutil
import sqlite3


TABLES = ('users', 'principals', 'credentials', 'invites', 'pools', 'presence', 'conversations',
          'conversation_members', 'messages', 'message_deliveries', 'delivery_attempts', 'reactions',
          'events', 'attachments', 'message_attachments', 'conversation_reads', 'message_progress',
          'delivery_progress', 'projects', 'project_members', 'tasks', 'task_assignees',
          'host_aliases', 'agent_controls', 'infra_nodes', 'task_history', 'agent_model_config', 'role_badges',
          'guest_invites', 'guest_projects', 'guest_tasks', 'guest_reset_codes', 'guest_upload_chats', 'memories',
          'memory_notebooks', 'memory_reads')


def row_counts(path):
  conn = sqlite3.connect(f'file:{path}?mode=ro', uri=True)
  try:
    names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    return {t: conn.execute(f'SELECT COUNT(*) FROM {t}').fetchone()[0] for t in TABLES if t in names}
  finally:
    conn.close()


def _assets(conn):
  if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='attachments'").fetchone():
    return conn.execute('SELECT id, storage_relpath, sha256 FROM attachments')
  return ()


def _asset_path(root, rel):
  if not re.fullmatch(r'[0-9a-f]{2}/[0-9a-f]+\.(?:png|jpg|gif|webp)', rel):
    raise ValueError('invalid attachment storage path in backup')
  path = (root / rel).resolve()
  path.relative_to(root.resolve())
  return path


AVATAR_PREFIX = '/api/v1/avatars/'
AVATAR_NAME_RE = re.compile(r'[A-Za-z0-9_-][A-Za-z0-9_.-]{0,63}')
AVATAR_HASHED_RE = re.compile(r'([0-9a-f]{16})\.(?:png|jpg|webp)')


def _avatar_names(conn):
  """Leaf names of the <data_dir>/avatars/ files that principals and projects point at.

  Schemas before v5 have no principals.avatar column and schemas before v10 no projects.avatar
  column (Task #24); a table without one points at no avatar files.
  """
  names = set()
  for table in ('principals', 'projects'):
    if 'avatar' not in {r[1] for r in conn.execute(f'PRAGMA table_info({table})')}:
      continue
    for (raw,) in conn.execute(f'SELECT avatar FROM {table} WHERE avatar LIKE ?', (f'%{AVATAR_PREFIX}%',)):
      try:
        image = json.loads(raw).get('image')
      except (ValueError, AttributeError):
        continue
      name = image[len(AVATAR_PREFIX):] if isinstance(image, str) and image.startswith(AVATAR_PREFIX) else ''
      if AVATAR_NAME_RE.fullmatch(name) and '..' not in name:
        names.add(name)
  return sorted(names)


def _check_avatar(name, data):
  if not AVATAR_NAME_RE.fullmatch(name) or '..' in name:
    raise ValueError('invalid avatar name in backup')
  hashed = AVATAR_HASHED_RE.fullmatch(name)
  if hashed and hashlib.sha256(data).hexdigest()[:16] != hashed.group(1):
    raise ValueError('avatar backup checksum mismatch')


def _verify(data, digest):
  if hashlib.sha256(data).hexdigest() != digest:
    raise ValueError('attachment backup checksum mismatch')


def backup(db_path, out=None, keep=14):
  """Copy a live WAL database with the sqlite3 backup API, then rotate."""
  db_path = Path(db_path)
  if not db_path.exists():
    raise FileNotFoundError(f'no database at {db_path}')
  if out:
    target = Path(out)
    rotate_dir = None
  else:
    rotate_dir = db_path.parent / 'backups'
    rotate_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime('%Y%m%d-%H%M%S')
    target = rotate_dir / f'lyra-{stamp}.sqlite'
  target.parent.mkdir(parents=True, exist_ok=True)
  if target.resolve() == db_path.resolve():
    raise ValueError('backup target must differ from the live database')
  fd, temp = tempfile.mkstemp(dir=target.parent)
  os.close(fd)
  src = sqlite3.connect(str(db_path))
  dst = sqlite3.connect(temp)
  try:
    # Keep the orphan sweeper from removing files between the snapshot and the copy.
    guard = sqlite3.connect(str(db_path), timeout=30)
    try:
      guard.execute('BEGIN IMMEDIATE')
      src.backup(dst)
      dst.execute('PRAGMA journal_mode=DELETE')
      dst.execute('CREATE TABLE backup_image_bytes (id INTEGER PRIMARY KEY, content BLOB NOT NULL)')
      assets = list(_assets(dst))
      bound = {r[0] for r in dst.execute('SELECT attachment_id FROM message_attachments')} if assets else set()
      def pack(aid, rel, digest):
        data = _asset_path(db_path.parent / 'attachments', rel).read_bytes()
        _verify(data, digest)
        dst.execute('INSERT INTO backup_image_bytes VALUES (?, ?)', (aid, data))
      for asset in assets:
        if asset[0] not in bound:
          pack(*asset)
    finally:
      guard.close()
    # Bound images are immutable. Copy them without blocking live writers.
    for asset in assets:
      if asset[0] in bound:
        pack(*asset)
    # Uploaded avatars live next to the database; keep the ones principals and projects use (missing files
    # already 404 and are skipped).
    dst.execute('CREATE TABLE backup_avatar_bytes (name TEXT PRIMARY KEY, content BLOB NOT NULL)')
    for name in _avatar_names(dst):
      path = db_path.parent / 'avatars' / name
      if path.is_file():
        data = path.read_bytes()
        _check_avatar(name, data)
        dst.execute('INSERT INTO backup_avatar_bytes VALUES (?, ?)', (name, data))
    dst.commit()
    ok = dst.execute('PRAGMA integrity_check').fetchone()[0]
    if ok != 'ok':
      raise RuntimeError(f'backup integrity check failed: {ok}')
    dst.close()
    os.replace(temp, target)
  finally:
    dst.close()
    src.close()
    Path(temp).unlink(missing_ok=True)
  removed = []
  if rotate_dir and keep > 0:
    snaps = sorted(rotate_dir.glob('lyra-*.sqlite'))
    for old in snaps[:-keep]:
      old.unlink()
      removed.append(old.name)
  return {'backup': str(target), 'integrity': ok, 'rows': row_counts(target), 'rotated': removed}


def restore(src, db_path, force=False):
  """Restore into a data directory; refuses to overwrite unless forced."""
  src = Path(src)
  db_path = Path(db_path)
  conn = sqlite3.connect(f'file:{src}?mode=ro', uri=True)
  try:
    ok = conn.execute('PRAGMA integrity_check').fetchone()[0]
  finally:
    conn.close()
  if ok != 'ok':
    raise RuntimeError(f'source integrity check failed: {ok}')
  if db_path.exists() and not force:
    raise FileExistsError(f'{db_path} exists; pass --force to move it aside')
  if src.resolve() == db_path.resolve():
    raise ValueError('restore target must differ from the snapshot')
  db_path.parent.mkdir(parents=True, exist_ok=True)
  work = tempfile.mkdtemp(dir=db_path.parent)
  keep_work = False
  try:
    staged = Path(work) / 'restore.sqlite'
    # i. Stage through SQLite's backup API, not a file copy: a source in WAL mode (for example a
    #    displaced lyra.replaced-<stamp> with its -wal) keeps the rows committed in its WAL.
    reader = sqlite3.connect(f'file:{src}?mode=ro', uri=True)
    writer = sqlite3.connect(str(staged))
    try:
      reader.backup(writer)
      writer.execute('PRAGMA journal_mode=DELETE')
      writer.commit()
    finally:
      writer.close()
      reader.close()
    staged_db = sqlite3.connect(str(staged))
    try:
      packed = staged_db.execute("SELECT 1 FROM sqlite_master WHERE name='backup_image_bytes'").fetchone()
      root = db_path.parent / 'attachments'
      for aid, rel, digest in _assets(staged_db):
        target = _asset_path(root, rel)
        row = staged_db.execute('SELECT content FROM backup_image_bytes WHERE id=?', (aid,)).fetchone() if packed else None
        if row is None:
          raise ValueError(f'snapshot has no file for attachment {aid}')
        _verify(row[0], digest)
        root.mkdir(mode=0o700, exist_ok=True)
        target.parent.mkdir(mode=0o700, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=work, delete=False) as image:
          image.write(row[0])
        os.replace(image.name, target)
      avatars = staged_db.execute("SELECT 1 FROM sqlite_master WHERE name='backup_avatar_bytes'").fetchone()
      staged_avatars = []
      if avatars:
        # i. Stage and check every avatar first; nothing in <data_dir>/avatars/ changes until the
        #    database swap below, which rolls these files back if it fails.
        root = db_path.parent / 'avatars'
        for name, content in staged_db.execute('SELECT name, content FROM backup_avatar_bytes'):
          _check_avatar(name, content)
          with tempfile.NamedTemporaryFile(dir=work, delete=False) as image:
            image.write(content)
          staged_avatars.append((Path(image.name), root / name))
      if packed or avatars:
        for table, present in (('backup_image_bytes', packed), ('backup_avatar_bytes', avatars)):
          if present:
            staged_db.execute(f'DROP TABLE {table}')
        staged_db.commit()
        staged_db.execute('VACUUM')
    finally:
      staged_db.close()
    try:
      _install_with_avatars(staged, db_path, staged_avatars, Path(work))
    except RollbackIncomplete:
      keep_work = True                   # it holds the only copies of the files not put back
      raise
  finally:
    # Post-commit (or post-rollback) cleanup only: it never raises, so it can neither undo a
    # committed restore nor report one as failed.
    if not keep_work:
      try:
        shutil.rmtree(work, ignore_errors=True)
      except OSError:
        pass
  return {'restored': str(db_path), 'rows': row_counts(db_path)}


class RollbackIncomplete(RuntimeError):
  """A failed restore could not put every file back; the work directory keeps their copies."""


def _install_with_avatars(staged, db_path, avatars, work):
  """Install the restored avatar files, then the database, as one step.

  Until the database swap commits, any failure puts the avatar files back as they were
  (operator-named files are mutable; the replaced copies wait in `work`) and re-raises.
  Once it commits nothing here rolls back: the aside copies are left for the caller's cleanup.
  """
  undo = []
  try:
    for i, (src, target) in enumerate(avatars):
      target.parent.mkdir(mode=0o700, exist_ok=True)
      aside = None
      if target.exists():
        aside = work / f'avatar-aside-{i}'
        os.replace(target, aside)
      undo.append((target, aside))
      os.replace(src, target)
    _install_restored(staged, db_path)
  except BaseException as exc:
    stuck = []
    for target, aside in reversed(undo):
      try:
        if aside is not None:
          os.replace(aside, target)
        else:
          target.unlink(missing_ok=True)
      except OSError:
        stuck.append(str(target))
    if stuck:
      raise RollbackIncomplete(f'restore failed and could not put back {", ".join(stuck)}; '
                               f'their previous copies are kept in {work}') from exc
    raise


def _install_restored(staged, db_path):
  """Swap the staged database in.

  The current database and its -wal/-shm sidecars move aside together, so
  `<name>.replaced-<stamp>` stays a complete recovery copy that opens with its committed WAL
  data. Every move happens inside the rollback: until the swap commits, any failure (including a
  sidecar move) moves them all back to their original paths and re-raises.
  """
  exts = ('', '-wal', '-shm')
  moved = []
  try:
    if any(Path(str(db_path) + ext).exists() for ext in exts):
      stamp = datetime.now().strftime('%Y%m%d-%H%M%S')
      aside, n = db_path.with_suffix(f'.replaced-{stamp}'), 1
      while any(Path(str(aside) + ext).exists() for ext in exts):
        n += 1
        aside = db_path.with_suffix(f'.replaced-{stamp}-{n}')
      for ext in exts:
        src = Path(str(db_path) + ext)
        if src.exists():
          dst = Path(str(aside) + ext)
          shutil.move(str(src), str(dst))
          moved.append((src, dst))
    os.chmod(staged, 0o600)
    os.replace(staged, db_path)
  except BaseException:
    for src, dst in reversed(moved):
      shutil.move(str(dst), str(src))
    raise
