# =============================================================================
# backup.py: Consistent online backups and verified restores (stdlib only).
# =============================================================================

from contextlib import closing
from datetime import datetime
import hashlib
import json
import os
import re
import tempfile
from pathlib import Path
import shutil
import sqlite3
import stat

from .memory import UnknownMemoryIdHigh, damaged_citation_read, memory_id_high


TABLES = ('users', 'principals', 'credentials', 'invites', 'pools', 'presence', 'conversations',
          'conversation_members', 'messages', 'message_mentions', 'message_deliveries', 'delivery_attempts', 'reactions',
          'events', 'attachments', 'message_attachments', 'conversation_reads', 'message_progress',
          'delivery_progress', 'projects', 'project_members', 'tasks', 'task_assignees',
          'host_aliases', 'agent_controls', 'infra_nodes', 'task_history', 'task_gantt_corrections', 'agent_model_config', 'role_badges',
          'guest_tokens', 'guest_shell_origins', 'guest_invites', 'guest_projects', 'guest_tasks', 'guest_reset_codes', 'guest_upload_chats', 'memories',
          'memory_notebooks', 'memory_reads', 'charter_revisions', 'agent_memory_revisions', 'agent_diary',
          'question_withdrawals', 'comment_threads', 'pinned_messages',
          'oauth_clients', 'oauth_pending_authorizations', 'oauth_auth_codes', 'oauth_refresh_tokens',
          'agent_steer', 'owner_work_detail', 'owner_prefs',
          'policy_hooks', 'policy_hook_audit', 'policy_wait_dismissals', 'mcp_read_all_audit',
          'mcp_event_subscriptions', 'mcp_event_outbox', 'ci_reporters', 'ci_runs',
          'usage_ledger', 'price_overrides', 'billing_reconciliations', 'pool_currencies', 'pool_caps',
          'rate_cards', 'billing_adjustments', 'skills', 'skill_revisions', 'skill_reads', 'saved_guest_orgs')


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
  if not re.fullmatch(r'[0-9a-f]{2}/[0-9a-f]+\.(?:png|jpg|gif|webp|bundle|patch|txt)', rel):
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


def restore(src, db_path, force=False, *, memory_id_floor=None):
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
  return {'restored': str(db_path), 'rows': row_counts(db_path), **recovery}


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
