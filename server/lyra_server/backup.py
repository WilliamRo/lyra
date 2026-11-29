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
          'host_aliases', 'agent_controls', 'infra_nodes')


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
  """Leaf names of the <data_dir>/avatars/ files that principals point at.

  Schemas before v5 have no principals.avatar column, so they have no avatar files.
  """
  if 'avatar' not in {r[1] for r in conn.execute('PRAGMA table_info(principals)')}:
    return []
  names = set()
  for (raw,) in conn.execute("SELECT avatar FROM principals WHERE avatar LIKE ?", (f'%{AVATAR_PREFIX}%',)):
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
    # Uploaded avatars live next to the database; keep the ones principals use (missing files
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
  with tempfile.TemporaryDirectory(dir=db_path.parent) as work:
    staged = Path(work) / 'restore.sqlite'
    shutil.copy2(src, staged)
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
    _install_with_avatars(staged, db_path, staged_avatars, Path(work))
  return {'restored': str(db_path), 'rows': row_counts(db_path)}


def _install_with_avatars(staged, db_path, avatars, work):
  """Install the restored avatar files, then the database. If anything fails, the avatar files
  are put back as they were (operator-named files are mutable) and the error is raised."""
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
  except BaseException:
    for target, aside in reversed(undo):
      if aside is not None:
        os.replace(aside, target)
      else:
        target.unlink(missing_ok=True)
    raise


def _install_restored(staged, db_path):
  """Swap the staged database in; the current one moves aside, and back if the swap fails."""
  aside = None
  sides = []
  if db_path.exists():
    aside = db_path.with_suffix(f'.replaced-{datetime.now().strftime("%Y%m%d-%H%M%S")}')
    shutil.move(str(db_path), str(aside))
    for ext in ('-wal', '-shm'):
      side = Path(str(db_path) + ext)
      if side.exists():
        held = Path(str(aside) + ext)
        shutil.move(str(side), str(held))
        sides.append((side, held))
  try:
    os.chmod(staged, 0o600)
    os.replace(staged, db_path)
  except BaseException:
    if aside is not None:
      shutil.move(str(aside), str(db_path))
      for side, held in sides:
        shutil.move(str(held), str(side))
    raise
  for _side, held in sides:
    held.unlink()
