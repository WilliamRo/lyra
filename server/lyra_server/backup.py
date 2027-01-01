# =============================================================================
# backup.py: Consistent online backups and verified restores (stdlib only).
# =============================================================================

from contextlib import closing, contextmanager, nullcontext
from datetime import datetime
import errno
import gzip
import hashlib
import json
import os
import re
import tempfile
from pathlib import Path
import shutil
import sqlite3
import stat
import time
import zipfile
import zlib

try:
  import fcntl
except ImportError:                     # Windows
  fcntl = None
  import msvcrt

from .memory import UnknownMemoryIdHigh, damaged_citation_read, memory_id_high
from .widgets import GZIP_LIMIT, HTML_LIMIT, bundle_path, checked_html


TABLES = ('users', 'principals', 'credentials', 'invites', 'pools', 'presence', 'connector_host_config', 'conversations',
          'conversation_members', 'messages', 'message_compact_meta', 'message_mentions', 'message_deliveries', 'delivery_attempts', 'reactions',
          'widget_bundles', 'widget_uploads', 'widget_states', 'widget_bot_tokens', 'widget_private_states',
          'widget_actions', 'widget_chat_messages', 'widget_chat_receipts', 'widget_collaborators',
          'widget_state_audit', 'widget_edit_leases', 'widget_lifecycle_audit', 'widget_bot_checkpoints', 'widget_bot_wakes', 'widget_bot_events',
          'widget_audio_assets', 'atrium_folders', 'atrium_items', 'atrium_audit',
          'atrium_custom_icons', 'atrium_icon_audit',
          'events', 'attachments', 'attachment_uploads', 'external_store', 'remote_files', 'store_deletes', 'message_attachments', 'widget_attachments', 'widget_names', 'conversation_reads', 'message_progress',
          'delivery_progress', 'projects', 'project_members', 'tasks', 'task_assignees', 'task_restore_settings',
          'host_aliases', 'agent_controls', 'infra_nodes', 'task_history', 'task_gantt_corrections', 'agent_model_config', 'role_badges',
          'guest_tokens', 'guest_shell_origins', 'guest_invites', 'guest_projects', 'guest_tasks',
          'guest_project_agents', 'guest_task_agents', 'guest_reset_codes', 'guest_upload_chats', 'memories',
          'memory_notebooks', 'memory_reads', 'charter_revisions', 'agent_memory_revisions', 'agent_diary',
          'question_withdrawals', 'comment_threads', 'comment_thread_participants', 'pinned_messages',
          'oauth_clients', 'oauth_pending_authorizations', 'oauth_auth_codes', 'oauth_refresh_tokens',
          'agent_steer', 'owner_work_detail', 'owner_prefs',
          'policy_hooks', 'policy_hook_audit', 'policy_wait_dismissals', 'mcp_read_all_audit',
          'mcp_event_subscriptions', 'mcp_event_outbox', 'ci_reporters', 'ci_runs',
          'usage_ledger', 'price_overrides', 'billing_reconciliations', 'pool_currencies', 'pool_caps',
          'rate_cards', 'billing_adjustments', 'skills', 'skill_revisions', 'skill_reads', 'saved_guest_orgs',
          'atrium_remote_items', 'atrium_bar', 'guest_atrium_items', 'guest_atrium_state',
          'agent_wakeups', 'agent_wakeup_audit', 'agent_wakeup_schedules', 'agent_wakeup_schedule_audit',
          'calendar_entries', 'calendar_entry_history', 'calendar_entry_attachments',
          'calendar_reminders', 'calendar_reminder_deliveries',
          'screen_drafts', 'screen_draft_audit',
          'screen_access_eligibility', 'screen_access_audit', 'screen_leases',
          'widget_shares', 'widget_share_media',
          'widget_code_groups', 'widget_code_links', 'widget_code_audit', 'widget_code_revisions',
          'widget_records', 'widget_reactions', 'widget_record_reads', 'widget_record_log', 'widget_record_heads',
          'idle_policy', 'idle_visits')


def row_counts(path):
  conn = sqlite3.connect(f'file:{path}?mode=ro', uri=True)
  try:
    names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    return {t: conn.execute(f'SELECT COUNT(*) FROM {t}').fetchone()[0] for t in TABLES if t in names}
  finally:
    conn.close()


def _asset_path(root, rel):
  if not re.fullmatch(r'[0-9a-f]{2}/[0-9a-f]+\.(?:png|jpg|gif|webp|bundle|patch|txt|bin)', rel):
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


ATRIUM_ICON_SHA_RE = re.compile(r'^[0-9a-f]{64}$')


def _atrium_icon_rows(conn):
  if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='atrium_custom_icons'").fetchone():
    return list(conn.execute('SELECT sha256, storage_relpath FROM atrium_custom_icons ORDER BY id'))
  return []


def _check_atrium_icon(sha, data):
  if not isinstance(sha, str) or not ATRIUM_ICON_SHA_RE.fullmatch(sha):
    raise ValueError('invalid atrium icon digest in backup')
  if not (isinstance(data, (bytes, bytearray)) and data[:4] == b'RIFF' and data[8:12] == b'WEBP'):
    raise ValueError('atrium icon backup is not a WebP image')
  if hashlib.sha256(data).hexdigest() != sha:
    raise ValueError('atrium icon backup checksum mismatch')


def _atrium_icon_path(root, sha, rel):
  expected = f'{sha[:2]}/{sha}.webp'
  if not ATRIUM_ICON_SHA_RE.fullmatch(sha or '') or rel != expected:
    raise ValueError('invalid atrium icon storage path in backup')
  path = (root / expected).resolve()
  path.relative_to(root.resolve())
  return path


def _widget_assets(conn):
  if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='widget_bundles'").fetchone():
    for digest, rel, raw, gz in conn.execute('SELECT sha256, storage_path, raw_bytes, gz_bytes FROM widget_bundles'):
      if not isinstance(digest, str) or rel != bundle_path(digest):
        raise ValueError('invalid widget storage path')
      if not (type(raw) is int and 0 < raw <= HTML_LIMIT and type(gz) is int and 0 < gz <= GZIP_LIMIT):
        raise ValueError('invalid widget sizes')
      yield rel, (digest, raw, gz)


def _widget_bytes(stream, digest, raw, gz):
  data = stream.read(GZIP_LIMIT + 1)
  if len(data) != gz or len(checked_html(data, digest).encode('utf-8')) != raw:
    raise ValueError('widget size mismatch')
  return data


def _pack_widgets(conn, root, path):
  # Keep executable bytes out of SQLite, even in snapshots. The archive contains only digest paths.
  assets = dict(_widget_assets(conn))
  if not assets:
    return
  with open(path, 'xb', opener=lambda name, flags: os.open(name, flags, 0o600)) as stream, zipfile.ZipFile(stream, 'w') as archive:
    for rel, metadata in assets.items():
      with (root / rel).open('rb') as f:
        archive.writestr(rel, _widget_bytes(f, *metadata))


def _restore_widgets(conn, root, src, work, *, packed):
  """Validate every entry into the private work directory before installing any live files."""
  assets = dict(_widget_assets(conn))
  sidecar = Path(str(src) + '.widgets.zip')
  if sidecar.is_symlink() or (packed and assets and not sidecar.is_file()):
    raise ValueError('missing or invalid widget archive')
  staged = []
  try:
    # Only a raw SQLite snapshot may rely on an intact attachment tree.
    with (zipfile.ZipFile(sidecar) if sidecar.exists() else nullcontext()) as archive:
      if archive is not None:
        if len(archive.infolist()) != len(assets) or set(archive.namelist()) != set(assets):
          raise ValueError('widget archive members mismatch')
      for rel, metadata in assets.items():
        dest = root / rel
        dest.resolve().relative_to(root.resolve())
        if archive is None:
          with dest.open('rb') as f:
            _widget_bytes(f, *metadata)
          continue
        info = archive.getinfo(rel)
        if (info.orig_filename != rel or info.file_size != metadata[2] or info.compress_size != info.file_size
            or info.compress_type != zipfile.ZIP_STORED):
          raise ValueError('invalid widget archive member')
        with archive.open(info) as f, tempfile.NamedTemporaryFile(dir=work, delete=False) as staged_file:
          staged_file.write(_widget_bytes(f, *metadata))
        staged.append((Path(staged_file.name), dest))
  except (zipfile.BadZipFile, gzip.BadGzipFile, EOFError, zlib.error, RuntimeError) as exc:
    raise ValueError('invalid widget archive') from exc
  return staged


# --- Shared files (Task #465) ------------------------------------------------
# A snapshot names the attachments it needs by SHA-256; the bytes are kept once, next to the snapshots, in
# files/<first two digits>/<sha256>. They are copies, never links to the live files. A file goes away with the last
# snapshot that names it.

_SHA = re.compile(r'[0-9a-f]{64}')
RELEASE_NAME = re.compile(r'.+-[0-9a-f]{40}-[0-9]{15,}\.sqlite')
COPY_CHUNK = 1024 * 1024
FULL_CHECK_SEC = 7 * 86400
FULL_CHECK_BUDGET_SEC = 900.0


class BackupBusy(RuntimeError):
  """Another backup or clean-up is using the backups folder."""


@contextmanager
def backups_lock(folder, wait=240.0):
  """One backup, rotation or clean-up at a time, across processes. The system frees the lock if its owner dies."""
  folder.mkdir(parents=True, exist_ok=True)
  with open(folder / '.lock', 'a+b') as f:
    deadline = time.monotonic() + wait
    while True:
      try:
        if fcntl:
          fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        else:
          f.seek(0)
          msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        break
      except OSError as exc:
        if exc.errno not in (errno.EAGAIN, errno.EACCES, errno.EWOULDBLOCK, errno.EDEADLK):
          raise
        if time.monotonic() >= deadline:
          raise BackupBusy('another backup or clean-up is running') from None
        time.sleep(0.1)
    try:
      yield
    finally:
      if fcntl:
        fcntl.flock(f, fcntl.LOCK_UN)
      else:
        f.seek(0)
        msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)


def _scan(files):
  """{sha256: (time of the last full check, size)} for one folder of shared files."""
  found = {}
  try:
    folders = [e.path for e in os.scandir(files) if e.is_dir(follow_symlinks=False)]
  except FileNotFoundError:
    return found
  for folder in folders:
    try:
      for e in os.scandir(folder):
        if _SHA.fullmatch(e.name) and e.is_file(follow_symlinks=False):
          info = e.stat(follow_symlinks=False)
          found[e.name] = (info.st_mtime, info.st_size)
    except FileNotFoundError:
      continue                          # a clean-up is running
  return found


def shared_files(backups_dir):
  return _scan(Path(backups_dir) / 'files')


def shared_names(backups_dir):
  return frozenset(shared_files(backups_dir))


def _blob(files, sha):
  return files / sha[:2] / sha


def _hash_file(path):
  digest = hashlib.sha256()
  with open(path, 'rb') as f:
    while data := f.read(COPY_CHUNK):
      digest.update(data)
  return digest.hexdigest()


def _copy_checked(src, dst, sha):
  """Copy while hashing. dst appears only when the bytes are right and on the disk; False when they are not."""
  dst.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
  fd, tmp = tempfile.mkstemp(dir=dst.parent, prefix='.copy-')
  try:
    digest = hashlib.sha256()
    with os.fdopen(fd, 'wb') as out, open(src, 'rb') as f:
      while data := f.read(COPY_CHUNK):
        digest.update(data)
        out.write(data)
      out.flush()
      os.fsync(out.fileno())
    if digest.hexdigest() != sha:
      return False
    os.replace(tmp, dst)
    return True
  finally:
    if os.path.exists(tmp):
      os.unlink(tmp)


def _live_paths(data_dir, rel):
  yield _asset_path(data_dir / 'attachments', rel)
  if rel.endswith('.bin'):              # its row is committed a moment before the finished upload is moved
    yield data_dir / 'incoming' / (rel[3:-4] + '.part')


def _remote_states(conn):
  """{sha256: state} from remote_files, or {} for schemas before v71."""
  if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='remote_files'").fetchone():
    return {}
  return {r[0]: r[1] for r in conn.execute('SELECT sha256, state FROM remote_files')}


def _protected_external_shas(db_path):
  """SHAs of moved files that have not yet completed one full read-back since moving (Claude Rule 4c).

  Returns None if the database cannot be read (protecting all backup copies safely).
  """
  if db_path is None:
    return set()
  p = Path(db_path)
  if not p.is_file():
    return set()
  try:
    with closing(sqlite3.connect(p.resolve().as_uri() + '?mode=ro', uri=True)) as c:
      if not c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='remote_files'").fetchone():
        return set()
      return {
        r[0] for r in c.execute(
          "SELECT sha256 FROM remote_files "
          "WHERE state='moved' AND (read_back_at IS NULL OR moved_at IS NULL OR read_back_at < moved_at)"
        )
      }
  except sqlite3.Error:
    return None


def _classify_files(rows, remote_states, data_dir, files, have):
  """Unified per-content backup classification (Spec section 7 + Claude Rule 4a).

  Decides ONCE per distinct sha256 across all its non-removed attachments:
    - Any good copy on the server's live disk -> backup_shared_files (for ALL attachments with this sha).
    - No good live copy AND remote_files.state in ('checked', 'moved', 'lost') -> backup_external_files.
    - No good live copy AND remote_files.state in (None, 'copying'):
        * already in `have` -> backup_shared_files
        * else -> backup_missing_files ('damaged' if a live file existed with bad hash, else 'missing')

  Returns (added_sizes, shared_entries, external_rows, missing_rows).
  """
  wanted = {}
  for aid, rel, sha, size in rows:
    wanted.setdefault(sha, []).append((aid, rel, size))
  added, shared, external, missing = [], [], [], []
  for sha, users in wanted.items():
    size = users[0][2]
    if not _SHA.fullmatch(sha or ''):
      missing += [(aid, sha, 'damaged') for aid, _rel, _sz in users]
      continue
    rstate = remote_states.get(sha)
    has_have = sha in have and have[sha][1] == size
    if rstate not in ('checked', 'moved', 'lost') and has_have:
      # Fast path for ordinary local files already present in the shared backup folder.
      shared.append((sha, size))
      continue

    # Check live disk across all attachments with this content hash.
    found_good = False
    saw_damaged = False
    for _aid, rel, _sz in users:
      for path in _live_paths(data_dir, rel):
        if not path.is_file():
          continue
        try:
          if has_have:
            if path.stat().st_size == size and _hash_file(path) == sha:
              found_good = True
              break
            saw_damaged = True
          else:
            if _copy_checked(path, _blob(files, sha), sha):
              info = _blob(files, sha).stat()
              have[sha] = (info.st_mtime, info.st_size)
              added.append(info.st_size)
              found_good = True
              break
            saw_damaged = True
        except FileNotFoundError:
          continue
      if found_good:
        break

    if found_good:
      shared.append((sha, size))
    elif rstate in ('checked', 'moved', 'lost'):
      external += [(aid, sha, rstate) for aid, _rel, _sz in users]
    else:
      reason = 'damaged' if saw_damaged else 'missing'
      missing += [(aid, sha, reason) for aid, _rel, _sz in users]
  return added, shared, external, missing


def _add_files(rows, data_dir, files, have, remote_states=None):
  """Backwards-compatible wrapper around _classify_files for Pass (i) pre-copying."""
  added, _shared, _ext, missing = _classify_files(rows, remote_states or {}, data_dir, files, have)
  return added, missing


def _has_table(conn, name):
  return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None


def _file_rows(conn):
  """(id, path, sha256, size) of every attachment that should have a file. Older schemas know no removed files."""
  if not _has_table(conn, 'attachments'):
    return []
  removed = 'removed_at' in {r[1] for r in conn.execute('PRAGMA table_info(attachments)')}
  return conn.execute('SELECT id, storage_relpath, sha256, size_bytes FROM attachments'
                      + (' WHERE removed_at IS NULL' if removed else '') + ' ORDER BY id').fetchall()


def _named_files(snapshot):
  """The shared files a snapshot needs. Snapshots from before Task #465 carry their files inside."""
  with closing(sqlite3.connect(snapshot.resolve().as_uri() + '?mode=ro', uri=True)) as c:
    if not c.execute("SELECT 1 FROM sqlite_master WHERE name='backup_shared_files'").fetchone():
      return set()
    return {r[0] for r in c.execute('SELECT sha256 FROM backup_shared_files')}


def _drop_unnamed(folder, db_path=None):
  """Delete shared files no snapshot names AND no unverified moved file still relies on. Caller holds the lock."""
  files, needed = folder / 'files', set()
  if not files.is_dir():
    return {'files_removed': 0, 'files_bytes_removed': 0}
  try:
    for snapshot in folder.glob('*.sqlite'):
      needed |= _named_files(snapshot)
  except sqlite3.Error as exc:
    return {'files_removed': 0, 'files_bytes_removed': 0, 'files_kept': f'{snapshot.name} cannot be read: {exc}'}
  check_db = db_path
  if check_db is None:
    for cand in (folder.parent / 'lyra.sqlite', folder.parent / 'lyra.db'):
      if cand.is_file():
        check_db = cand
        break
  protected = _protected_external_shas(check_db)
  if protected is None:
    return {'files_removed': 0, 'files_bytes_removed': 0, 'files_kept': 'live database cannot be read for read-back check'}
  needed |= protected
  count = size = 0
  for path in list(files.glob('??/*')):
    if path.name in needed or path.name.removesuffix('.damaged') in needed:
      continue
    try:                                # a name that is no hash is a copy that was cut off
      n = path.stat().st_size
      path.unlink()
      count, size = count + 1, size + n
    except OSError:
      continue
  return {'files_removed': count, 'files_bytes_removed': size}


def _delete_snapshot(path):
  path.unlink()
  Path(str(path) + '.widgets.zip').unlink(missing_ok=True)


def _rotate(folder, keep, release_keep):
  """Nightly backups and backups made by releases each have their own limit. Files with other names stay."""
  release = sorted((p for p in folder.glob('*.sqlite') if RELEASE_NAME.fullmatch(p.name)),
                   key=lambda p: int(p.stem.rpartition('-')[2]))
  nightly = sorted(p for p in folder.glob('lyra-*.sqlite') if not RELEASE_NAME.fullmatch(p.name))
  removed = []
  for old in (nightly[:-keep] if keep > 0 else []) + (release[:-release_keep] if release_keep > 0 else []):
    _delete_snapshot(old)
    removed.append(old.name)
  return removed


def prune_backups(folder, keep, *, wait=5.0, db_path=None):
  """Senate's clean-up: keep only the newest snapshots of any kind, and the files they or unverified moved files need."""
  folder = Path(folder)
  if not folder.is_dir():
    return {'removed': 0, 'files_removed': 0, 'files_bytes_removed': 0}
  with backups_lock(folder, wait):
    snaps = sorted((p for p in folder.glob('*.sqlite') if p.is_file()), key=lambda p: p.stat().st_mtime, reverse=True)
    removed = 0
    for old in snaps[max(1, int(keep)):]:
      try:
        _delete_snapshot(old)
        removed += 1
      except OSError:
        pass
    return {'removed': removed, **_drop_unnamed(folder, db_path=db_path)}


def _weekly_check(folder, data_dir, db_path, now=None, budget=FULL_CHECK_BUDGET_SEC):
  """Read every shared file again once a week, the longest unread first. A damaged one is replaced from the live file.

  Runs after the backup and without its lock, so a release never waits for it. What the time does not allow follows next night.
  """
  files, started = folder / 'files', time.monotonic()
  now = time.time() if now is None else now
  due = sorted((mtime, sha) for sha, (mtime, _size) in _scan(files).items() if mtime <= now - FULL_CHECK_SEC)
  live, checked, repaired, damaged = None, 0, [], []
  for _mtime, sha in due:
    if time.monotonic() - started > budget:
      break
    path = _blob(files, sha)
    try:
      good = _hash_file(path) == sha
      if good:
        os.utime(path, (now, now))
        checked += 1
        continue
    except FileNotFoundError:
      continue                          # a clean-up removed it
    if live is None:
      with closing(sqlite3.connect(db_path.resolve().as_uri() + '?mode=ro', uri=True)) as c:
        live = {}
        for _aid, rel, digest, _size in _file_rows(c):
          live.setdefault(digest, []).append(rel)
    checked += 1
    with backups_lock(folder):
      for rel in live.get(sha, ()):
        try:
          if _copy_checked(_asset_path(data_dir / 'attachments', rel), path, sha):
            repaired.append(sha)
            break
        except FileNotFoundError:
          continue
      else:
        try:
          os.replace(path, path.with_name(sha + '.damaged'))     # what is left of it, out of the way of the next backup
        except FileNotFoundError:
          continue
        damaged.append(sha)
  return {'checked': checked, 'repaired': repaired, 'damaged': damaged, 'left': max(0, len(due) - checked)}


def _snapshot(src, dst, db_path, widget_temp):
  """The database, and inside or next to it the small assets that can change or go away. Takes no database lock."""
  widget_temp.unlink(missing_ok=True)
  src.backup(dst)
  dst.execute('PRAGMA journal_mode=DELETE')
  _pack_widgets(dst, db_path.parent / 'attachments', widget_temp)
  icon_rows = _atrium_icon_rows(dst)
  if icon_rows:
    dst.execute('CREATE TABLE backup_atrium_icon_bytes (sha256 TEXT PRIMARY KEY, content BLOB NOT NULL)')
    icons_root = db_path.parent / 'atrium_icons'
    for sha, rel in icon_rows:
      path = _atrium_icon_path(icons_root, sha, rel)
      if path.is_file():
        data = path.read_bytes()
        _check_atrium_icon(sha, data)
        dst.execute('INSERT INTO backup_atrium_icon_bytes VALUES (?, ?)', (sha, data))
  # Uploaded avatars live next to the database; keep the ones principals and projects use (missing files
  # already 404 and are skipped).
  dst.execute('CREATE TABLE backup_avatar_bytes (name TEXT PRIMARY KEY, content BLOB NOT NULL)')
  for name in _avatar_names(dst):
    path = db_path.parent / 'avatars' / name
    if path.is_file():
      data = path.read_bytes()
      _check_avatar(name, data)
      dst.execute('INSERT INTO backup_avatar_bytes VALUES (?, ?)', (name, data))
  # Claude Smaller Point 5: write mode='restored' into the snapshot itself so opening a snapshot directly
  # never moves or deletes anything on external storage until the Owner explicitly resumes.
  if dst.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='external_store'").fetchone():
    dst.execute("UPDATE external_store SET mode='restored' WHERE id=1")


def backup(db_path, out=None, keep=14, release_keep=10):
  """Copy a live WAL database with the sqlite3 backup API, add the files it needs, then rotate.

  Inside <data>/backups the attachments go to the shared folder. A copy written anywhere else gets a folder of its own,
  <name>.files, so that it is complete without the others. No file is copied while a database lock is held.
  """
  db_path = Path(db_path)
  if not db_path.exists():
    raise FileNotFoundError(f'no database at {db_path}')
  folder = db_path.parent / 'backups'
  if out:
    target = Path(out)
  else:
    stamp = datetime.now().strftime('%Y%m%d-%H%M%S')
    target = folder / f'lyra-{stamp}.sqlite'
  target.parent.mkdir(parents=True, exist_ok=True)
  if target.resolve() == db_path.resolve():
    raise ValueError('backup target must differ from the live database')
  shared = target.parent.resolve() == folder.resolve()
  files = folder / 'files' if shared else Path(str(target) + '.files')
  with backups_lock(folder) if shared else nullcontext():
    result = _write_backup(db_path, target, files)
    result['rotated'] = _rotate(folder, 0 if out else keep, release_keep) if shared else []
    if shared:
      result.update(_drop_unnamed(folder, db_path=db_path))
    else:
      needed = _named_files(target)
      for path in list(files.glob('??/*')):       # left over from an earlier copy with the same name
        if path.name not in needed:
          path.unlink()
  if not out:
    result['weekly_check'] = _weekly_check(folder, db_path.parent, db_path)
  return result


def _write_backup(db_path, target, files):
  fd, temp = tempfile.mkstemp(dir=target.parent)
  os.close(fd)
  widget_temp = Path(temp + '.widgets.zip')
  widget_archive = Path(str(target) + '.widgets.zip')
  src = sqlite3.connect(str(db_path), timeout=30)
  dst = sqlite3.connect(temp)
  try:
    # i. Most files are copied before the snapshot, so that little can change between it and the end.
    have = _scan(files)
    added, _missing = _add_files(_file_rows(src), db_path.parent, files, have, remote_states=_remote_states(src))
    # ii. Small assets can be deleted while we read them. The next snapshot no longer asks for them.
    for left in (2, 1, 0):
      try:
        _snapshot(src, dst, db_path, widget_temp)
        break
      except FileNotFoundError:
        if not left:
          raise
        dst.rollback()
    # iii. Unified per-content classification on the consistent snapshot (Spec section 7 + Claude Rule 4a).
    rows = _file_rows(dst)
    more, shared_list, external_list, missing = _classify_files(rows, _remote_states(dst), db_path.parent, files, have)
    added += more
    dst.execute('CREATE TABLE backup_shared_files (sha256 TEXT PRIMARY KEY, size_bytes INTEGER NOT NULL)')
    dst.executemany('INSERT OR IGNORE INTO backup_shared_files VALUES (?, ?)', shared_list)
    dst.execute('CREATE TABLE backup_missing_files (attachment_id INTEGER PRIMARY KEY, sha256 TEXT, reason TEXT NOT NULL)')
    dst.executemany('INSERT INTO backup_missing_files VALUES (?, ?, ?)', missing)
    dst.execute('CREATE TABLE backup_external_files (attachment_id INTEGER PRIMARY KEY, sha256 TEXT NOT NULL, state TEXT NOT NULL)')
    dst.executemany('INSERT INTO backup_external_files VALUES (?, ?, ?)', external_list)
    dst.commit()
    ok = dst.execute('PRAGMA integrity_check').fetchone()[0]
    if ok != 'ok':
      raise RuntimeError(f'backup integrity check failed: {ok}')
    count, size = dst.execute('SELECT count(*), coalesce(sum(size_bytes), 0) FROM backup_shared_files').fetchone()
    if external_list and _has_table(dst, 'attachments'):
      ext_count, ext_bytes = dst.execute(
        'SELECT count(*), coalesce(sum(size_bytes), 0) FROM ('
        '  SELECT e.sha256, MAX(a.size_bytes) AS size_bytes '
        '  FROM backup_external_files e JOIN attachments a ON a.id=e.attachment_id GROUP BY e.sha256'
        ')'
      ).fetchone()
    else:
      ext_count, ext_bytes = 0, 0
    dst.close()
    has_widgets = widget_temp.exists()
    if has_widgets:
      os.replace(widget_temp, widget_archive)
    os.replace(temp, target)
    if not has_widgets:
      widget_archive.unlink(missing_ok=True)
  finally:
    widget_temp.unlink(missing_ok=True)
    dst.close()
    src.close()
    Path(temp).unlink(missing_ok=True)
    Path(temp + '-journal').unlink(missing_ok=True)
  result = {'backup': str(target), 'integrity': ok, 'rows': row_counts(target), 'files_folder': str(files),
            'files': count, 'files_bytes': size, 'files_added': len(added), 'files_added_bytes': sum(added),
            'external_files': int(ext_count), 'external_bytes': int(ext_bytes),
            'missing_files': [{'attachment_id': aid, 'reason': reason} for aid, _sha, reason in missing]}
  if result['rows'].get('widget_bundles'):
    result['widget_archive'] = str(widget_archive)
  return result


def _restored_memory_high(conn):
  # Only an actual pre-notebook schema without memory events can skip the evidence scan.
  # Such a database may still carry a citation reservation from an earlier restore.
  try:
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='memories'").fetchone():
      meta = dict(conn.execute("SELECT key, CAST(value AS BLOB) FROM meta "
                               "WHERE key IN ('schema_version','memory_id_high')"))
      version = (meta.get('schema_version') or b'').lstrip(b'0')
      saved = meta.get('memory_id_high', b'0') or b''
      if (version.isdigit() and len(version) <= 2 and 0 < int(version) < 17
          and saved.isdigit() and len(saved.lstrip(b'0')) <= 19
          and not conn.execute("SELECT 1 FROM events WHERE type='memory' LIMIT 1").fetchone()):
        high = int(saved.lstrip(b'0') or b'0')
        if high < 2**63:
          return high
  except sqlite3.DatabaseError as exc:
    if not damaged_citation_read(exc):
      raise
  return memory_id_high(conn, verify_events=True)


# Same boundaries and safe-integer range as static/markdown.js. Restore checks raw text
# (including code and links): a possible citation can prompt inspection, never allocate an ID.
_MEMORY_CITATION = re.compile(r'(?<![A-Za-z0-9_.@-])M([1-9][0-9]{0,15})(?![A-Za-z0-9_])')
_EMPHASIS_OPEN = re.compile(r'(?<![A-Za-z0-9])_+(?=\S)', re.ASCII)
_EMPHASIS_CLOSE = re.compile(r'(?<=[^\s\\])_+(?![A-Za-z0-9])', re.ASCII)


def _citation_text(line):
  # The board tokenizes the contents of emphasis separately. Allow plausible paired
  # underscore edges without interpreting Markdown or splitting ordinary snake_case.
  if '_' not in line:
    return line
  opens = list(_EMPHASIS_OPEN.finditer(line))
  closes = list(_EMPHASIS_CLOSE.finditer(line))
  if not opens or not closes:
    return line
  text = list(line)
  for edge in opens:
    if edge.end() < closes[-1].start():
      text[edge.start():edge.end()] = ' ' * len(edge[0])
  for edge in closes:
    if opens[0].end() < edge.start():
      text[edge.start():edge.end()] = ' ' * len(edge[0])
  return ''.join(text)


def _message_citation_ids(body):
  for line in body.split('\n'):
    for match in _MEMORY_CITATION.finditer(_citation_text(line)):
      ident = int(match[1])
      if ident <= 2**53 - 1:
        yield ident


def _check_message_citations(conn, high, floor, source):
  if floor is not None and floor >= high:
    return                            # the operator acknowledges any message-only evidence
  encoding = conn.execute('PRAGMA encoding').fetchone()[0]
  rows = conn.execute(
      "SELECT m.id, CAST(m.body AS BLOB) FROM messages m JOIN principals p ON p.id=m.sender_id "
      "WHERE (p.kind='owner' OR (p.kind='agent' AND p.status='admitted')) AND instr(m.body, 'M') > 0 "
      "ORDER BY m.id")
  conflicts = []
  for mid, raw in rows:
    ids = set(_message_citation_ids(raw.decode(encoding, errors='replace')))
    conflicts.extend((ident, mid) for ident in ids if ident > high)
  if conflicts:
    detail = ', '.join(f'M{ident} in #{mid}' for ident, mid in sorted(conflicts))
    raise RuntimeError(f'{source} has {len(conflicts)} message citation(s) above the recorded memory ID bound {high}: '
                       f'{detail}. Inspect the messages and retry with --memory-id-floor N '
                       f'(at least {high}) to acknowledge them.')


def _wal_stat(db_path):
  wal = Path(str(db_path) + '-wal')
  try:
    info = wal.lstat()
  except FileNotFoundError:
    return None
  if not stat.S_ISREG(info.st_mode):
    raise OSError(f'expected a regular WAL file: {wal}')
  with wal.open('rb') as f:
    f.read(1)                       # verify access even for an empty sidecar
  return info


def _offline_reader(db_path, work, name, wal_stat):
  # Opening even a read-only WAL database can change its shared-memory read marks. Preserve the
  # original files byte-for-byte for rollback. When committed rows may still be in the WAL,
  # inspect a private offline copy of the two files so SQLite creates its own index.
  wal = Path(str(db_path) + '-wal')
  if wal_stat is not None and wal_stat.st_size:
    read_path = Path(work) / name
    before = (db_path.stat(), wal_stat)
    shutil.copyfile(db_path, read_path)
    shutil.copyfile(wal, str(read_path) + '-wal')
    for path, first in zip((db_path, wal), before):
      last = path.stat()
      if (last.st_ino, last.st_size, last.st_mtime_ns) != (first.st_ino, first.st_size, first.st_mtime_ns):
        raise RuntimeError('Database changed while preparing restore. Stop the writer and retry.')
    query = '?mode=ro'
  else:
    read_path = db_path
    # A WAL-format database can create an empty WAL/SHM even when opened read-only.
    # Keep normal SQLite read locks for rollback-journal snapshots.
    with db_path.open('rb') as f:
      wal_format = f.read(20)[18:20] == b'\x02\x02'
    query = '?mode=ro&immutable=1' if wal_format else '?mode=ro'
  return sqlite3.connect(read_path.resolve().as_uri() + query, uri=True)


def _displaced_memory_high(db_path, work, checked_high, wal_stat):
  try:
    target = db_path.stat()
  except FileNotFoundError:
    raise UnknownMemoryIdHigh() from None       # SQLite sidecars survived without their database
  if not stat.S_ISREG(target.st_mode):
    raise OSError(f'expected a regular database file: {db_path}')
  if target.st_size == 0:
    raise UnknownMemoryIdHigh()
  with closing(_offline_reader(db_path, work, 'displaced.sqlite', wal_stat)) as displaced:
    return checked_high(displaced, 'Displaced database')


def _restore_files(conn, root, src, work, kinds, allow_missing):
  """Put every attachment back. An intact live file stays; everything is checked against its SHA-256 before it is used.

  External files listed in backup_external_files (or decided per-content when restoring a displaced live database
  without backup_* lists, Claude Rule 4d) are skipped without needing storage or being reported missing.
  """
  known = ({r[0] for r in conn.execute('SELECT attachment_id FROM backup_missing_files')}
           if 'backup_missing_files' in kinds else set())
  external = ({r[0] for r in conn.execute('SELECT attachment_id FROM backup_external_files')}
              if 'backup_external_files' in kinds else set())
  file_rows = _file_rows(conn)
  live_good_by_sha = {}
  # Pre-check existing live files so displaced-DB undo (Rule 4d) can decide per content.
  if not (kinds & {'backup_external_files', 'backup_shared_files', 'backup_image_bytes'}):
    rstates = _remote_states(conn)
    if rstates:
      by_sha = {}
      for aid, rel, sha, size in file_rows:
        by_sha.setdefault(sha, []).append((aid, rel, size))
      for sha, users in by_sha.items():
        if rstates.get(sha) not in ('checked', 'moved', 'lost'):
          continue
        good_live = None
        for _aid, rel, size in users:
          t = _asset_path(root, rel)
          if t.is_file() and t.stat().st_size == size and _hash_file(t) == sha:
            good_live = t
            break
        if good_live is None:
          external.update(aid for aid, _rel, _sz in users)
        else:
          live_good_by_sha[sha] = good_live

  folders = (Path(str(src) + '.files'), src.parent / 'files')
  lost, plan, need = [], [], 0
  for aid, rel, sha, size in file_rows:
    if aid in external:
      continue
    target = _asset_path(root, rel)
    if target.is_file() and target.stat().st_size == size and _hash_file(target) == sha:
      continue
    plan.append((aid, target, sha))
    need += size
  if plan and need > shutil.disk_usage(work).free:
    raise RuntimeError(f'the attachments in this backup need {need} bytes of free disk space')
  for aid, target, sha in plan:
    good = False
    if sha in live_good_by_sha:
      root.mkdir(mode=0o700, exist_ok=True)
      good = _copy_checked(live_good_by_sha[sha], target, sha)
    if not good and 'backup_image_bytes' in kinds:
      row = conn.execute('SELECT content FROM backup_image_bytes WHERE id=?', (aid,)).fetchone()
      if row is not None and hashlib.sha256(row[0]).hexdigest() != sha:
        raise ValueError('attachment backup checksum mismatch')
      if row is not None:
        root.mkdir(mode=0o700, exist_ok=True)
        target.parent.mkdir(mode=0o700, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=work, delete=False) as image:
          image.write(row[0])
        os.replace(image.name, target)
        good = True
    damaged = False
    for folder in folders if not good and _SHA.fullmatch(sha or '') else ():
      try:
        root.mkdir(mode=0o700, exist_ok=True)
        good = _copy_checked(_blob(folder, sha), target, sha)
        damaged = damaged or not good
      except FileNotFoundError:
        continue
      if good:
        break
    if good:
      continue
    if aid not in known and not allow_missing:
      raise ValueError(f'attachment backup checksum mismatch for attachment {aid}' if damaged else
                       f'snapshot has no file for attachment {aid}. Keep the "files" folder next to the snapshot, or pass '
                       '--allow-missing-files to restore without it')
    lost.append(aid)
  return lost


def restore(src, db_path, force=False, *, memory_id_floor=None, allow_missing=False):
  """Restore into a data directory; refuses to overwrite unless forced."""
  if memory_id_floor is not None and (type(memory_id_floor) is not int or not 0 <= memory_id_floor < 2**53 - 1):
    raise RuntimeError('--memory-id-floor must be a nonnegative integer below 9007199254740991')
  src = Path(src)
  db_path = Path(db_path)
  displaced_wal = _wal_stat(db_path)
  displaced_exists = displaced_wal is not None or db_path.exists() or Path(str(db_path) + '-shm').exists()
  if displaced_exists and not force:
    raise FileExistsError(f'{db_path} exists; pass --force to move it aside')
  if src.resolve() == db_path.resolve():
    raise ValueError('restore target must differ from the snapshot')
  snapshot_wal = _wal_stat(src)
  db_path.parent.mkdir(parents=True, exist_ok=True)
  work = tempfile.mkdtemp(dir=db_path.parent)
  keep_work = False
  recovery = {}
  try:
    staged = Path(work) / 'restore.sqlite'
    # i. Stage through SQLite's backup API, not a file copy: a source in WAL mode (for example a
    #    displaced lyra.replaced-<stamp> with its -wal) keeps the rows committed in its WAL.
    reader = _offline_reader(src, work, 'snapshot.sqlite', snapshot_wal)
    with closing(reader), closing(sqlite3.connect(str(staged))) as writer:
      ok = reader.execute('PRAGMA integrity_check').fetchone()[0]
      if ok != 'ok':
        raise RuntimeError(f'source integrity check failed: {ok}')
      reader.backup(writer)
      writer.execute('PRAGMA journal_mode=DELETE')
      writer.commit()
    staged_db = sqlite3.connect(str(staged))
    try:
      def trusted_bound(exc):
        if memory_id_floor is None:
          raise RuntimeError('Cannot read the previous highest memory citation ID. Keep the damaged files. '
                             'Retry with --force --memory-id-floor N using a trusted upper bound on all IDs '
                             'previously issued, including deleted notes.') from exc
        recovery['warning'] = 'Previous citation history is incomplete. The supplied upper bound was used.'
        return max(memory_id_floor, exc.observed if isinstance(exc, UnknownMemoryIdHigh) else 0)

      def checked_high(conn, source):
        try:
          bound = _restored_memory_high(conn)
        except UnknownMemoryIdHigh as exc:
          bound = trusted_bound(exc)
        try:
          _check_message_citations(conn, bound, memory_id_floor, source)
        except sqlite3.DatabaseError as exc:
          if not damaged_citation_read(exc) and str(exc) not in ('no such table: messages', 'no such table: principals'):
            raise
          raise RuntimeError(f'Cannot inspect message citations in {source}. Retry with --memory-id-floor N '
                             f'(at least {bound}) after verifying the bound.') from exc
        return bound

      high = max(checked_high(staged_db, 'Snapshot'), memory_id_floor or 0)
      if displaced_exists:
        try:
          high = max(high, _displaced_memory_high(db_path, work, checked_high, displaced_wal))
        except (UnknownMemoryIdHigh, sqlite3.DatabaseError) as exc:
          if isinstance(exc, sqlite3.DatabaseError) and not damaged_citation_read(exc):
            raise                   # locks, permissions and filesystem errors remain fatal
          high = max(high, trusted_bound(exc))
      if high:
        staged_db.execute("INSERT OR REPLACE INTO meta(key,value) VALUES ('memory_id_high',?)", (str(high),))
        staged_db.commit()
      if memory_id_floor is not None:
        recovery['memory_id_high'] = high
      kinds = {r[0] for r in staged_db.execute("SELECT name FROM sqlite_master WHERE name LIKE 'backup_%'")}
      packed = 'backup_image_bytes' in kinds                          # made before Task #465: the files are inside
      root = db_path.parent / 'attachments'
      widgets = _restore_widgets(staged_db, root, src, work, packed=packed or 'backup_shared_files' in kinds)
      lost = _restore_files(staged_db, root, src, Path(work), kinds, allow_missing)
      if lost:
        recovery['missing_files'] = lost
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
      atrium_icons_tbl = staged_db.execute("SELECT 1 FROM sqlite_master WHERE name='backup_atrium_icon_bytes'").fetchone()
      staged_atrium_icons = []
      icon_rows = _atrium_icon_rows(staged_db)
      packed_shas = set()
      if atrium_icons_tbl:
        icons_root = db_path.parent / 'atrium_icons'
        for sha, content in staged_db.execute('SELECT sha256, content FROM backup_atrium_icon_bytes'):
          _check_atrium_icon(sha, content)
          target = _atrium_icon_path(icons_root, sha, f'{sha[:2]}/{sha}.webp')
          with tempfile.NamedTemporaryFile(dir=work, delete=False) as image:
            image.write(content)
          staged_atrium_icons.append((Path(image.name), target))
          packed_shas.add(sha)
      if icon_rows:
        missing_icons = sorted(sha for sha, _rel in icon_rows if sha not in packed_shas)
        if missing_icons:
          recovery['missing_atrium_icons'] = missing_icons
      # Half-sent files are not part of a backup.
      unfinished = (staged_db.execute('DELETE FROM attachment_uploads').rowcount
                    if staged_db.execute("SELECT 1 FROM sqlite_master WHERE name='attachment_uploads'").fetchone() else 0)
      # Spec section 7: a restored database always starts with external storage in 'restored' mode
      # so it reads files safely but moves/deletes nothing until the Owner chooses "Resume".
      ext_reset = (staged_db.execute("UPDATE external_store SET mode='restored' WHERE id=1").rowcount
                   if staged_db.execute("SELECT 1 FROM sqlite_master WHERE name='external_store'").fetchone() else 0)
      ours = kinds & {'backup_image_bytes', 'backup_avatar_bytes', 'backup_atrium_icon_bytes', 'backup_shared_files',
                      'backup_missing_files', 'backup_external_files'}
      if ours or unfinished or ext_reset:
        for table in sorted(ours):
          staged_db.execute(f'DROP TABLE {table}')
        staged_db.commit()
        if ours or unfinished:
          staged_db.execute('VACUUM')
    finally:
      staged_db.close()
    try:
      _install_with_assets(staged, db_path, staged_avatars + staged_atrium_icons + widgets, Path(work))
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
  return {'restored': str(db_path), 'rows': row_counts(db_path), **recovery}


class RollbackIncomplete(RuntimeError):
  """A failed restore could not put every file back; the work directory keeps their copies."""


def _install_with_assets(staged, db_path, assets, work):
  """Install staged avatars and widget bundles, then the database, as one step.

  Until the database swap commits, any failure puts the files back as they were
  (operator-named files are mutable; the replaced copies wait in `work`) and re-raises.
  Once it commits nothing here rolls back: the aside copies are left for the caller's cleanup.
  """
  undo = []
  try:
    for i, (src, target) in enumerate(assets):
      target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
      aside = None
      if target.exists():
        aside = work / f'asset-aside-{i}'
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
