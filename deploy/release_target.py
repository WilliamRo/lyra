"""Target-side release operations. The controller uses this same worker locally and over SSH."""

import base64
from contextlib import contextmanager
import gzip
import hashlib
import http.client
from urllib.parse import urlsplit
import io
import json
import os
from pathlib import Path, PurePosixPath
import queue
import re
import shlex
import shutil
import ssl
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import zlib

HEX = re.compile(r'[0-9a-f]{40}')
# A committed release keeps this many release attempts and package snapshots. Only names this tool gave out are its to
# delete: <tag>-<commit>-<nanoseconds> for an attempt, a mkdtemp name for a snapshot.
KEEP = 5
ATTEMPT = re.compile(r'.+-[0-9a-f]{40}-([0-9]+)')
SNAPSHOT = re.compile(r'tmp[a-z0-9_]{8}')
PATHS = (
  'target_python',
  'build_python',
  'venv_python',
  'server_cli',
  'server_config',
  'data_dir',
  'releases_dir',
  'manifest_path',
  'lock_path',
  'previous_dir',
)
MIGRATE = (
  "import sys;sys.path.insert(0,sys.argv[1]);from lyra_server.db import Database;"
  "Database(sys.argv[2]).conn.close()"
)
ENV_KEYS = (
  "import sys;from pathlib import Path;pid=str(int(sys.stdin.readline()));"
  "names={v.partition(b'=')[0] for v in (Path('/proc')/pid/'environ').read_bytes().split(b'\\0')};"
  "sys.exit(not all(k.encode() in names for k in sys.argv[1:]))"
)
SITE = "import sysconfig;print(sysconfig.get_path('purelib'))"
LEGACY_RESTORE_SHA256 = '4e84784d0a41d7d14b28b5c21faa29fbb55bcd4c9258584599aa56a597ee12ef'
COPY_IMAGES = """from pathlib import Path
import hashlib, json, shutil, sys, tempfile
package, name, source = sys.argv[1:]
package = Path(package).resolve(strict=True)
parts = name.split('/')
if package.name != 'lyra_server' or parts[0] != 'static' or len(parts) < 2 or any(
    part in ('', '.', '..') or '/' in part or chr(92) in part or ':' in part for part in parts):
  raise SystemExit('invalid overlay destination')
dest = package.joinpath(*parts)
if dest.resolve() != dest or (dest.exists() and not dest.is_dir()):
  raise SystemExit('unsafe overlay destination')
expected = json.load(sys.stdin)
dest.parent.mkdir(parents=True, exist_ok=True)
with tempfile.TemporaryDirectory(dir=dest.parent) as work:
  staged = Path(work) / 'images'
  shutil.copytree(source, staged, symlinks=True)
  hashes = {}
  for p in staged.rglob('*'):
    if p.is_symlink() or not (p.is_dir() or p.is_file()):
      raise SystemExit('unexpected overlay entry')
    if p.is_file():
      with p.open('rb') as f:
        hashes[p.relative_to(staged).as_posix()] = hashlib.file_digest(f, 'sha256').hexdigest()
  if hashes != expected:
    raise SystemExit('overlay changed during copy')
  # The installed images are public assets. Source directories can be private to the operator.
  staged.chmod(0o755)
  for p in staged.rglob('*'):
    p.chmod(0o755 if p.is_dir() else 0o644)
  if dest.exists():
    dest.rename(Path(work) / 'previous')
  try:
    staged.rename(dest)
  except OSError:
    if (Path(work) / 'previous').exists():
      (Path(work) / 'previous').rename(dest)
    raise
"""
RESTORE_FILES = """from pathlib import Path
import shutil
import sys

snapshot, site, entry = map(Path, sys.argv[1:4])
skip = {snapshot / 'lyra_server' / rel for rel in sys.argv[4:]}
def ignore_overlays(directory, names):
  return [name for name in names if Path(directory) / name in skip]
metadata = list(snapshot.glob('lyra_server-*.dist-info'))
if len(metadata) != 1 or not (snapshot / 'lyra_server').is_dir() or not (snapshot / 'entrypoint').is_file():
  raise SystemExit('previous snapshot is incomplete')
for path in [site / 'lyra_server', *site.glob('lyra_server-*.dist-info')]:
  if path.is_symlink():
    raise SystemExit('unexpected installed symlink')
  if path.exists():
    shutil.rmtree(path)
for path in [snapshot / 'lyra_server', metadata[0]]:
  shutil.copytree(path, site / path.name, ignore=ignore_overlays)
shutil.copy2(snapshot / 'entrypoint', entry)
"""


class Failure(ValueError):
  pass


def need(condition, message):
  if not condition:
    raise Failure(message)


def hashfile(path):
  with path.open('rb') as f:
    return hashlib.file_digest(f, 'sha256').hexdigest()


def sync_directory(directory):
  if hasattr(os, 'O_DIRECTORY'):
    fd = os.open(directory, os.O_DIRECTORY | os.O_RDONLY)
    try:
      os.fsync(fd)
    finally:
      os.close(fd)


def atomic_json(path, value):
  fd, tmp = tempfile.mkstemp(dir=path.parent)
  try:
    with os.fdopen(fd, 'w', encoding='utf-8') as f:
      json.dump(value, f, sort_keys=True)
      f.flush()
      os.fsync(f.fileno())
    os.replace(tmp, path)
    sync_directory(path.parent)
  finally:
    Path(tmp).unlink(missing_ok=True)


def read_json(path):
  if not path.exists():
    return None
  with path.open(encoding='utf-8') as f:
    value = json.load(f)
  need(isinstance(value, dict), 'invalid release state')
  return value


def warn(message):
  try:
    print('Warning: ' + message, file=sys.stderr)
  except (OSError, ValueError):
    pass


def discard(path):
  # Best effort: files that are already gone are fine, and leftovers never fail a release.
  try:
    shutil.rmtree(path, ignore_errors=True)
    left = os.path.lexists(path)
  except OSError:
    left = True
  if left:
    warn(f'could not remove {path}')


def own_folders(root, pattern):
  # Real folders directly inside root. Links, files and names from elsewhere are left alone.
  if not root.is_dir():
    return []
  with os.scandir(root) as entries:
    return [root / e.name for e in entries if pattern.fullmatch(e.name) and e.is_dir(follow_symlinks=False)]


@contextmanager
def target_lock(path):
  # Keep the inode: unlinking it after unlock lets two contenders lock different files.
  fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
  with os.fdopen(fd, 'r+b', buffering=0) as f:
    try:
      if os.name == 'nt':
        import msvcrt

        msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
      else:
        import fcntl

        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as e:
      try:
        f.seek(1)
        holder = f.read(20).strip().decode('ascii')
      except (OSError, UnicodeError):
        holder = ''
      raise Failure('target locked by worker PID ' + (holder if holder.isdigit() else 'unknown')) from e
    f.seek(0)
    f.write(f' {os.getpid()}\n'.encode())
    f.truncate()
    try:
      yield
    finally:
      if os.name == 'nt':
        f.seek(0)
        msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)


def argv(value, name, optional=False):
  need(
    isinstance(value, list)
    and (value or optional)
    and all(isinstance(x, str) and x and '\0' not in x and '\n' not in x for x in value),
    f'{name} must be a non-secret argument list',
  )
  return value


def absolute(value):
  need(isinstance(value, str) and Path(value).is_absolute(), 'target paths must be absolute')
  return Path(value)


def effective_user():
  if os.name == 'nt':
    import ctypes

    name = ctypes.create_unicode_buffer(257)
    length = ctypes.c_ulong(len(name))
    need(ctypes.windll.advapi32.GetUserNameW(name, ctypes.byref(length)), 'cannot identify worker account')
    return name.value
  import pwd

  return pwd.getpwuid(os.geteuid()).pw_name


def check_writable(label, path, directory, private=False):
  # mkdir(parents=True) can create missing release directories. State files need an existing parent.
  parent = path if directory else path.parent
  if directory:
    while not parent.exists() and parent != parent.parent:
      parent = parent.parent
  try:
    need(parent.is_dir(), f'{label} has no writable directory: {path}')
    if private and os.name == 'posix':
      resolved = parent.resolve(strict=True)
      need(
        any(
          st.st_uid == os.geteuid() and st.st_mode & 0o777 == 0o700
          for st in (p.stat() for p in (resolved, *resolved.parents))
        ),
        f'{label} must be under an operator-owned 0700 directory: {path}',
      )
    with tempfile.TemporaryFile(dir=parent):
      pass
    if not directory and path.exists():
      need(path.is_file() and os.access(path, os.W_OK), f'{label} is not writable: {path}')
  except OSError as exc:
    raise Failure(f'{label} is not writable by the worker: {path}') from exc


def relative(value):
  p = PurePosixPath(value)
  need(
    value
    and not p.is_absolute()
    and '\\' not in value
    and ':' not in value
    and all(x not in ('', '.', '..') for x in value.split('/')),
    'invalid relative package path',
  )
  return p


def url(value, public):
  u = urlsplit(value)
  need(
    u.scheme in (('https',) if public else ('https', 'http'))
    and u.hostname
    and not u.username
    and not u.password
    and not u.query
    and not u.fragment,
    'invalid health or public URL',
  )
  return value.rstrip('/')


def command(args, *, input_bytes=None, stdin_file=None):
  # Commands may read operational config. Never relay their stdout/stderr on an error.
  proc = subprocess.run(
    list(map(str, args)),
    input=input_bytes,
    stdin=stdin_file if stdin_file is not None else subprocess.DEVNULL if input_bytes is None else None,
    stdout=subprocess.PIPE,
    stderr=subprocess.PIPE,
    timeout=300,
  )
  need(proc.returncode == 0, f'{Path(args[0]).name} failed (exit {proc.returncode})')
  return proc.stdout


def package_hashes(root, overlays=()):
  result = {}
  for p in root.rglob('*'):
    name = p.relative_to(root).as_posix()
    need(not p.is_symlink(), 'symlink in installed package')
    if p.is_dir() or any(name == x or name.startswith(x + '/') for x in overlays):
      continue
    if (
      p.parent.name == '__pycache__'
      and p.suffix == '.pyc'
      and (p.parent.parent / (p.name.split('.')[0] + '.py')).is_file()
    ):
      continue
    need(p.is_file(), 'special file in installed package')
    result[name] = hashfile(p)
  return result


def verify_images(directory, *, inventory=False):
  need(directory.is_dir() and not directory.is_symlink(), 'invalid overlay directory')
  hashes = {}
  for p in directory.rglob('*'):
    need(not p.is_symlink(), 'overlay cannot contain symlinks')
    if p.is_dir():
      continue
    need(p.is_file(), 'overlay must contain regular images only')
    with p.open('rb') as f:
      head = f.read(16)
      if inventory:
        digest = hashlib.sha256(head)
        for chunk in iter(lambda: f.read(1 << 20), b''):
          digest.update(chunk)
        hashes[p.relative_to(directory).as_posix()] = digest.hexdigest()
    suffix = p.suffix.lower()
    ok = (
      (suffix == '.png' and head.startswith(b'\x89PNG\r\n\x1a\n'))
      or (suffix in ('.jpg', '.jpeg') and head.startswith(b'\xff\xd8\xff'))
      or (suffix == '.gif' and head[:6] in (b'GIF87a', b'GIF89a'))
      or (suffix == '.webp' and head[:4] == b'RIFF' and head[8:12] == b'WEBP')
    )
    need(ok, 'overlay contains a non-image or unsupported image format')
  return hashes


def validate_overlays(overlays, files, *, inventory=False):
  hashes = {}
  for name, src in overlays.items():
    rel = relative(name)
    need(rel.parts[0] == 'static' and len(rel.parts) > 1, 'overlay must be a static subdirectory')
    need(
      not any(p == name or p.startswith(name + '/') or name.startswith(p + '/') for p in files),
      'overlay collides with a tracked path',
    )
    need(not any(name.startswith(other + '/') for other in overlays if other != name), 'nested overlays')
    hashes[name] = verify_images(absolute(src), inventory=inventory)
  return hashes


MAX_UNPACK_BYTES = 128 * 1024 * 1024


def unpack(data, digest, root):
  need(hashlib.sha256(data).hexdigest() == digest, 'transferred archive hash mismatch')
  tar_buf = bytearray()
  total = 0
  try:
    with gzip.GzipFile(fileobj=io.BytesIO(data)) as gz:
      while chunk := gz.read(65536):
        need(len(tar_buf) + len(chunk) <= MAX_UNPACK_BYTES, 'release archive exceeds size limit')
        tar_buf.extend(chunk)
    need(bool(tar_buf), 'invalid release archive')
    with tarfile.open(fileobj=io.BytesIO(tar_buf), mode='r:') as archive:
      for member in archive:
        rel = relative(member.name.rstrip('/'))
        need(rel.parts[0] == 'server' and (member.isdir() or member.isreg()), 'unsafe release archive member')
        path = root.joinpath(*rel.parts)
        if member.isdir():
          path.mkdir(mode=0o700, parents=True, exist_ok=True)
        else:
          need(member.size >= 0 and total + member.size <= MAX_UNPACK_BYTES, 'release archive exceeds size limit')
          path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
          src = archive.extractfile(member)
          need(src is not None, 'invalid release archive')
          fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
          with src, os.fdopen(fd, 'wb') as dest:
            while chunk := src.read(65536):
              total += len(chunk)
              need(total <= MAX_UNPACK_BYTES, 'release archive exceeds size limit')
              dest.write(chunk)
  except Failure:
    raise
  except (tarfile.TarError, EOFError, OSError, zlib.error) as exc:
    raise Failure('invalid release archive') from exc


BACKUP_MODE = r"""import os, stat, sys
from pathlib import Path
path = Path(sys.argv[1])
for file in (path, Path(str(path) + '.widgets.zip')):
  try:
    fd = os.open(file, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0))
  except FileNotFoundError:
    if file == path:
      raise
    continue
  try:
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or file.is_symlink():
      raise ValueError('invalid backup file')
    os.chmod(fd if os.chmod in os.supports_fd else file, 0o640)
  finally:
    os.close(fd)
"""

# This fixed program runs with the service account's existing access. Only summaries use stdout.
DB_PROBE = r"""from contextlib import closing
import gzip, hashlib, io, json, os, re, shutil, sqlite3, sys, time, zipfile, zlib
from pathlib import Path

class Invalid(Exception):
  pass

def need(value, reason):
  if not value:
    raise Invalid(reason)

def image_digest(path):
  with path.open('rb') as stream:
    return hashlib.file_digest(stream, 'sha256').hexdigest()

def check_widgets(db, path, summary):
  # The release probe runs independently of the installed server. Verify the exact
  # content-addressed archive format here, even when the candidate has not yet installed.
  assets = {}
  if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='widget_bundles'").fetchone():
    for sha, rel, raw, gz in db.execute('SELECT sha256, storage_path, raw_bytes, gz_bytes FROM widget_bundles'):
      need(re.fullmatch('[0-9a-f]{64}', sha) and rel == f'widgets/{sha[:2]}/{sha}.html.gz'
           and rel not in assets, 'invalid widget path')
      need(type(raw) is int and 0 < raw <= 262144 and type(gz) is int and 0 < gz <= 131072,
           'invalid widget sizes')
      assets[rel] = (sha, raw, gz)
  else:
    need(summary['schema'] < 48, 'missing widget table')
  sidecar = Path(str(path) + '.widgets.zip')
  need(not sidecar.is_symlink(), 'invalid widget archive')
  if not sidecar.exists():
    need(not assets, 'missing widget archive')
    return
  need(sidecar.is_file(), 'invalid widget archive')
  with zipfile.ZipFile(sidecar) as archive:
    need(len(archive.infolist()) == len(assets) and set(archive.namelist()) == set(assets),
         'widget archive members mismatch')
    for info in archive.infolist():
      sha, raw, gz = assets[info.filename]
      need(info.orig_filename == info.filename and info.file_size == info.compress_size == gz
           and info.compress_type == zipfile.ZIP_STORED,
           'invalid widget archive member')
      with archive.open(info) as stream:
        data = stream.read(gz + 1)
      need(len(data) == gz, 'truncated widget archive member')
      with gzip.GzipFile(fileobj=io.BytesIO(data)) as stream:
        html = stream.read(raw + 1)
      need(len(html) == raw and hashlib.sha256(html).hexdigest() == sha, 'widget checksum mismatch')
      html.decode('utf-8')
  summary['widget_archive'] = str(sidecar)

def check_files(db, path, summary):
  # Task #465: the bytes are kept once, by SHA-256, next to the snapshots or in a folder of the copy's own.
  # They were hashed when they were stored and are hashed again every week, so a release only compares sizes.
  # Schema 71 adds backup_external_files; schema 67-70 backups lack that table and continue to pass.
  folders = [Path(str(path) + '.files'), path.parent / 'files']
  named = dict(db.execute('SELECT sha256, size_bytes FROM backup_shared_files'))
  missing = {r[0] for r in db.execute('SELECT attachment_id FROM backup_missing_files')}
  has_ext = bool(db.execute("SELECT 1 FROM sqlite_master WHERE name='backup_external_files'").fetchone())
  ext_by_aid = {}
  if has_ext:
    for aid, sha, state in db.execute('SELECT attachment_id, sha256, state FROM backup_external_files'):
      ext_by_aid[aid] = (sha, state)
  has_remote = bool(db.execute("SELECT 1 FROM sqlite_master WHERE name='remote_files'").fetchone())
  remote = dict(db.execute('SELECT sha256, state FROM remote_files')) if has_remote else {}
  removed = 'removed_at' in {r[1] for r in db.execute('PRAGMA table_info(attachments)')}
  used = set()
  seen_missing = set()
  seen_ext = set()
  ext_shas = set()
  summary.update(attachments=0, files_missing=len(missing))
  for aid, size, sha in db.execute(
    'SELECT id, size_bytes, sha256 FROM attachments' + (' WHERE removed_at IS NULL' if removed else '')
  ):
    summary['attachments'] += 1
    in_missing = aid in missing
    in_ext = aid in ext_by_aid
    need(not (in_missing and in_ext), 'attachment listed as both missing and external')
    if in_missing:
      need(sha not in named, 'missing attachment also listed in shared backup files')
      seen_missing.add(aid)
      continue
    if in_ext:
      e_sha, e_state = ext_by_aid[aid]
      need(e_sha == sha and re.fullmatch('[0-9a-f]{64}', sha), 'external backup attachment hash mismatch')
      need(e_state in ('checked', 'moved', 'lost') and remote.get(sha) in ('checked', 'moved', 'lost'),
           'external backup attachment lacks valid remote_files state')
      need(sha not in named, 'external attachment also listed in shared backup files')
      seen_ext.add(aid)
      ext_shas.add(sha)
      continue
    need(named.get(sha) == size and re.fullmatch('[0-9a-f]{64}', sha), 'attachment missing from the backup list')
    if sha not in used:
      files = [f / sha[:2] / sha for f in folders]
      need(any(f.is_file() and not f.is_symlink() and f.stat().st_size == size for f in files),
           'missing or truncated attachment in backup')
      used.add(sha)
  need(seen_missing == missing, 'unexpected entry in backup_missing_files')
  need(seen_ext == set(ext_by_aid), 'unexpected entry in backup_external_files')
  need(used == set(named), 'unexpected attachment in backup')
  if has_ext:
    summary['external_files'] = len(ext_shas)

def check_database(path, expected, avatar_dir=None):
  summary = dict(integrity=True, foreign_keys=True, schema=expected, attachments=None, avatars=None)
  with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True)) as db:
    need(db.execute('PRAGMA integrity_check').fetchall() == [('ok',)], 'database integrity check failed')
    need(not db.execute('PRAGMA foreign_key_check').fetchone(), 'foreign key check failed')
    row = db.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
    need(row and int(row[0]) == expected, 'database schema mismatch')
    if avatar_dir is None:
      return summary
    need(db.execute('PRAGMA journal_mode').fetchone()[0].lower() == 'delete', 'invalid backup journal mode')
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='backup_shared_files'").fetchone():
      check_files(db, path, summary)
    else:
      rows = db.execute(
        'SELECT a.id, a.size_bytes, a.sha256, length(b.content) FROM attachments a '
        'LEFT JOIN backup_image_bytes b ON b.id=a.id'
      )
      summary['attachments'] = 0
      for aid, size, digest, packed in rows:
        summary['attachments'] += 1
        need(packed == size, 'missing or truncated attachment in backup')
        with db.blobopen('backup_image_bytes', 'content', aid, readonly=True) as blob:
          checksum = hashlib.sha256()
          while chunk := blob.read(1024 * 1024):
            checksum.update(chunk)
          need(checksum.hexdigest() == digest, 'attachment checksum mismatch')
      need(
        not db.execute('SELECT id FROM backup_image_bytes EXCEPT SELECT id FROM attachments').fetchone(),
        'unexpected attachment in backup',
      )
    names = set()
    for table in ('principals', 'projects'):
      if 'avatar' not in {r[1] for r in db.execute('PRAGMA table_info(' + table + ')')}:
        continue
      for (raw,) in db.execute('SELECT avatar FROM ' + table + ' WHERE avatar IS NOT NULL'):
        image = (json.loads(raw) or {}).get('image', '')
        if isinstance(image, str) and image.startswith('/api/v1/avatars/'):
          name = image.removeprefix('/api/v1/avatars/')
          need(
            re.fullmatch(r'[A-Za-z0-9_-][A-Za-z0-9_.-]{0,63}', name) and '..' not in name,
            'invalid referenced avatar name',
          )
          names.add(name)
    packed = set()
    for name, data in db.execute('SELECT name, content FROM backup_avatar_bytes'):
      need(
        name in names
        and (avatar_dir / name).is_file()
        and image_digest(avatar_dir / name) == hashlib.sha256(data).hexdigest(),
        'avatar backup mismatch',
      )
      packed.add(name)
    need(packed == names, 'missing referenced avatar in backup')
    summary['avatars'] = len(packed)
    check_widgets(db, path, summary)
    return summary

def installed_schema(path):
  with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True)) as db:
    row = db.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
  need(row is not None, 'installed schema is missing')
  return int(row[0])

def probe(op, path, *args):
  if op == 'schema':
    return {'schema': installed_schema(path)}
  if op == 'check':
    return check_database(path, int(args[0]), Path(args[1]) if len(args) == 2 else None)
  if op == 'newest':
    try:
      backups = [p for p in path.iterdir() if p.suffix == '.sqlite' and p.is_file()]
    except FileNotFoundError:
      backups = []
    if not backups:
      return {'path': None, 'age_seconds': None}
    newest = max(backups, key=lambda p: p.stat().st_mtime)
    result = {'path': str(newest), 'age_seconds': max(0, int(time.time()-newest.stat().st_mtime))}
    sidecar = Path(str(newest) + '.widgets.zip')
    if sidecar.is_file():
      result['widget_archive'] = str(sidecar)
    return result
  if op == 'stage-backup':
    # FD 0 is a new file opened by the operator inside its private rehearsal directory.
    with path.open('rb') as source, os.fdopen(0, 'wb', closefd=False) as staged:
      shutil.copyfileobj(source, staged)
    return {'staged': True}
  raise Invalid('unknown database probe')

try:
  result = probe(sys.argv[1], Path(sys.argv[2]), *sys.argv[3:])
  print(json.dumps({'ok': True, 'result': result}))
except Invalid as error:
  print(json.dumps({'ok': False, 'reason': str(error)}))
except (OSError, sqlite3.Error, ValueError, TypeError, KeyError, AttributeError, OverflowError,
        zipfile.BadZipFile, EOFError, zlib.error, RuntimeError):
  print(json.dumps({'ok': False, 'reason': 'database probe failed'}))
"""


def probe_result(output):
  summary = json.loads(output)
  need(summary.get('ok') is True, summary.get('reason', 'invalid database probe summary'))
  return summary['result']


def static_hashes(state):
  return {name[7:]: digest for name, digest in state['files'].items() if name.startswith('static/')}


class Endpoint:
  def __init__(self, base_url, timeout, ca_bundle):
    self.base_url = base_url
    self.timeout = timeout
    self._ssl_context = ssl.create_default_context(cafile=ca_bundle)
    self._lock = threading.Lock()
    self._pools = {}
    self._connections = set()
    self._etags = {}
    self._closed = False

  def _acquire(self, key, *, fresh=False):
    with self._lock:
      q = self._pools.get(key)
      if q is None:
        q = queue.LifoQueue()
        self._pools[key] = q
    if not fresh:
      try:
        return q.get_nowait(), True
      except queue.Empty:
        pass
    scheme, host, port = key
    timeout = min(self.timeout, 10)
    if scheme == 'https':
      conn = http.client.HTTPSConnection(host, port, timeout=timeout, context=self._ssl_context)
    else:
      conn = http.client.HTTPConnection(host, port, timeout=timeout)
    with self._lock:
      if self._closed:
        conn.close()
        raise Failure('HTTP endpoint is closed')
      self._connections.add(conn)
    return conn, False

  def _release(self, key, conn):
    with self._lock:
      if self._closed:
        self._connections.discard(conn)
        close_now = True
      else:
        self._pools[key].put_nowait(conn)
        close_now = False
    if close_now:
      try:
        conn.close()
      except OSError:
        pass

  def _discard(self, conn):
    with self._lock:
      self._connections.discard(conn)
    try:
      conn.close()
    except OSError:
      pass

  def close(self):
    with self._lock:
      self._closed = True
      conns = list(self._connections)
      self._connections.clear()
      for q in self._pools.values():
        while True:
          try:
            q.get_nowait()
          except queue.Empty:
            break
    for conn in conns:
      try:
        conn.close()
      except OSError:
        pass

  def __enter__(self):
    return self

  def __exit__(self, *_exc):
    self.close()

  def request(self, address, headers=None):
    parsed = urlsplit(address)
    need(
      parsed.scheme in ('http', 'https')
      and parsed.hostname
      and parsed.username is None
      and parsed.password is None,
      'invalid HTTP check URL',
    )
    host = parsed.hostname
    port = parsed.port or (443 if parsed.scheme == 'https' else 80)
    target_path = parsed.path or '/'
    if parsed.query:
      target_path += '?' + parsed.query
    key = (parsed.scheme, host, port)
    req_headers = {'Connection': 'keep-alive', 'Accept-Encoding': 'identity'}
    if headers:
      req_headers.update(headers)
    for attempt in (0, 1):
      conn, reused = self._acquire(key, fresh=bool(attempt))
      try:
        conn.request('GET', target_path, headers=req_headers)
        response = conn.getresponse()
        body = response.read()
        status = response.status
        resp_headers = {k.lower(): v for k, v in response.getheaders()}
        if response.will_close:
          self._discard(conn)
        else:
          self._release(key, conn)
        return status, resp_headers, body
      except (http.client.HTTPException, OSError):
        self._discard(conn)
        if not reused or attempt == 1:
          raise

  def get(self, address):
    status, resp_headers, body = self.request(address)
    need(status == 200, 'HTTP check did not return 200')
    etag = resp_headers.get('etag')
    if etag:
      with self._lock:
        self._etags[address] = etag
    return body

  def check_not_modified(self, address, etag):
    status, _, body = self.request(address, headers={'If-None-Match': etag})
    need(status == 304 and not body, 'HTTP 304 ETag check failed for ' + urlsplit(address).path)

  def health(self):
    deadline = time.monotonic() + self.timeout
    while True:
      try:
        need(json.loads(self.get(self.base_url + '/healthz')).get('ok') is True, 'unhealthy')
        return
      except (http.client.HTTPException, OSError, ValueError):
        if time.monotonic() >= deadline:
          raise Failure('health check timed out') from None
        time.sleep(0.3)


class Host(Endpoint):
  def __init__(self, cfg):
    self.cfg = cfg
    accepted = set(PATHS) | {
      'local_url',
      'base_url',
      'restart_command',
      'pid_command',
      'privilege_prefix',
      'service_prefix',
      'install_prefix',
      'env_check',
      'env_keys_command',
      'logs_command',
      'stop_command',
      'overlays',
      'health_timeout',
      'ca_bundle',
      'port',
    }
    need(not set(cfg) - accepted, 'unknown target configuration key')
    for name in PATHS:
      setattr(self, name, absolute(cfg[name]))
    self.worker_user = effective_user()
    self.db = self.data_dir / 'lyra.sqlite'
    self.local_url = url(cfg['local_url'], False)
    if 'port' in cfg:
      port = cfg['port']
      need(type(port) is int and 0 < port < 65536, 'invalid local health port')
      local = urlsplit(self.local_url)
      host = local.hostname
      self.local_url = local._replace(netloc=(f'[{host}]' if ':' in host else host) + f':{port}').geturl()
    self.restart = argv(cfg['restart_command'], 'restart_command')
    self.pid_cmd = argv(cfg['pid_command'], 'pid_command')
    self.priv = argv(cfg.get('privilege_prefix', []), 'privilege_prefix', True)
    self.install_as = argv(cfg.get('install_prefix', []), 'install_prefix', True)
    self.service = argv(cfg.get('service_prefix', []), 'service_prefix', True)
    for prefix in (self.priv, self.install_as, self.service):
      if prefix and Path(prefix[0]).name in ('sudo', 'doas'):
        need('-n' in prefix or '--non-interactive' in prefix, 'privileged prefix must be non-interactive')
    for name in ('lock_path', 'manifest_path', 'releases_dir', 'previous_dir'):
      check_writable(name, getattr(self, name), name.endswith('_dir'), private=bool(self.service))
    self.env_keys = cfg.get('env_check', [])
    need(
      isinstance(self.env_keys, list) and all(re.fullmatch(r'[A-Za-z_]\w*', k) for k in self.env_keys),
      'env_check must list names',
    )
    self.env_probe = argv(cfg.get('env_keys_command', []), 'env_keys_command', True)
    self.logs = argv(cfg.get('logs_command', []), 'logs_command', True)
    self.stop = argv(cfg.get('stop_command', []), 'stop_command', True)
    self.check_cmd = self.service + [str(self.server_cli), 'check-config', '--config', str(self.server_config)]
    self.overlays = cfg.get('overlays', {})
    need(isinstance(self.overlays, dict), 'overlays must map package subpaths to external directories')
    self.timeout = int(cfg.get('health_timeout', 45))
    need(0 < self.timeout <= 600, 'invalid health_timeout')
    self.purelib = None
    self.pending = self.manifest_path.with_name(self.manifest_path.name + '.pending')
    self.active = self.previous_dir / 'active.json'
    need(
      len(
        {
          p.resolve()
          for p in (
            self.lock_path,
            self.manifest_path,
            self.pending,
            self.previous_dir,
            self.releases_dir,
            self.data_dir,
          )
        }
      )
      == 6,
      'release state paths must be distinct',
    )
    super().__init__(self.local_url, self.timeout, cfg.get('ca_bundle'))
    self.awaiting = None
    self.cutover = None

  def parity(self, state):
    files = state['files']
    need(package_hashes(self.package, self.overlays) == files, 'installed package differs from approved tree')
    for rel, hashes in validate_overlays(self.overlays, files, inventory=True).items():
      need(verify_images(self.package / rel, inventory=True) == hashes, 'installed overlay differs from source')
    return len(static_hashes(state))

  def current_pid(self):
    raw = command(self.priv + self.pid_cmd).strip()
    need(raw.isdigit() and int(raw) > 0, 'PID command did not return a positive PID')
    return int(raw)

  def env_command(self):
    if self.env_probe:
      return self.priv + self.env_probe + self.env_keys
    return self.priv + [str(self.target_python), '-I', '-c', ENV_KEYS, *self.env_keys]

  def restart_verify(self, state, *, restoring=False):
    try:
      old = self.current_pid()
    except Failure:
      if not restoring:
        raise
      # A failed candidate may have stopped the service entirely.
      old = 0
    command(self.priv + self.restart)
    return self.verify(state, previous_pid=old)

  def verify(self, state, previous_pid=None):
    self.health()
    self.probe('check', self.db, state['schema'])
    if previous_pid is not None or self.env_keys:
      pid = self.current_pid()
      need(pid != previous_pid, 'service PID did not change')
    if self.env_keys:
      command(self.env_command(), input_bytes=f'{pid}\n'.encode())
    return self.parity(state)

  def setup(self, check_config=True):
    if check_config:
      data = json.loads(command(self.check_cmd))
      need(
        data.get('ok') and Path(data['db']).resolve() == self.db.resolve(),
        'server config and database path disagree',
      )
    self.purelib = absolute(os.fsdecode(command([self.venv_python, '-I', '-c', SITE]).strip()))
    self.package = self.purelib / 'lyra_server'
    for path in (
      self.data_dir,
      self.releases_dir,
      self.previous_dir,
      self.manifest_path,
      self.lock_path,
      *map(Path, self.overlays.values()),
    ):
      need(
        not path.resolve().is_relative_to(self.package.resolve()),
        'release state and overlay sources must be outside the installed package',
      )

  def probe_argv(self, operation, path, *args):
    return self.service + [str(self.target_python), '-I', '-c', DB_PROBE, operation, str(path), *map(str, args)]

  def probe(self, operation, path, *args):
    return probe_result(command(self.probe_argv(operation, path, *args)))

  def pending_deploy(self):
    pending = read_json(self.pending)
    if pending and pending.get('operation') == 'deploy':
      return {key: pending[key] for key in ('commit', 'tree', 'tag')}
    return None

  def reconcile(self, candidate, tag, dry):
    pending = read_json(self.pending)
    need(
      pending
      and pending.get('operation') == 'deploy'
      and pending.get('tag') == tag
      and all(pending.get(key) == value for key, value in candidate.items()),
      'pending deployment differs from published Git data',
    )
    self.setup()
    dest, _ = self.saved(pending)
    count = self.verify(candidate)
    if not dry:
      installed = dict(
        candidate,
        tag=tag,
        backup=pending['backup'],
        **self.widget_receipt(pending),
        tier0_skip=pending['tier0_skip'],
        rollback_backup=pending['rollback_backup'],
      )
      self.awaiting = (pending, installed, {'snapshot': dest.name})
    result = dict(
      state='reconciliation-plan' if dry else 'reconciled',
      **self.widget_receipt(pending),
      dry_run=dry,
      commit=candidate['commit'],
      tree=candidate['tree'],
      tag=tag,
      static_files=count,
      worker_user=self.worker_user,
    )
    if dry:
      commands = [
        self.check_cmd,
        [str(self.venv_python), '-I', '-c', SITE],
        self.probe_argv('check', self.db, candidate['schema']),
      ]
      if self.env_keys:
        commands.extend([self.priv + self.pid_cmd, self.env_command()])
      result['commands'] = commands
    return result

  def plan(self, previous, candidate, tier0, tag, changed, dry):
    self.old = read_json(self.manifest_path)
    self.candidate = candidate
    self.tier0, self.tag = tier0, tag
    self.from_state = self.old or previous
    pending = read_json(self.pending)
    if pending:
      need(pending.get('operation') == 'deploy', 'unfinished cutover; inspect pending record and use rollback')
      return {
        'state': 'recover',
        **self.widget_receipt(pending),
        'pin': {key: pending[key] for key in ('commit', 'tree', 'tag')},
        'dry_run': dry,
        'worker_user': self.worker_user,
      }
    self.setup()
    if dry:
      self.health()
    validate_overlays(self.overlays, candidate['files'])
    installed = bool(self.old and self.old['commit'] == candidate['commit'])
    if installed:
      need(self.old['tree'] == candidate['tree'], 'installed manifest tree mismatch')
    retry = installed and self.old.get('tag') == tag
    if not changed and not retry:
      if not installed:
        if self.old and self.old['commit'] != previous['commit']:
          return {'state': 'different-live', 'commit': self.old['commit']}
        raise Failure(
          'empty diff without a verified manifest for the requested release; '
          'check the installed baseline and select a nonempty reviewed train'
        )
      self.state = 'empty'
    else:
      self.state = 'verify' if installed else 'install'
    if tier0 and self.state == 'install':
      need(
        self.old is not None,
        'Tier 0 needs an installed manifest matching remote main; use a full release',
      )
      if (self.old.get('commit'), self.old.get('tree')) != (previous['commit'], previous['tree']):
        return {
          'state': 'check-live',
          'commit': self.old.get('commit'),
          'tree': self.old.get('tree'),
        }
      need(previous['schema'] == candidate['schema'], 'Tier 0 cannot change schema')
    if self.state == 'install':
      observed = package_hashes(self.package, self.overlays)
      schema = self.probe('schema', self.db)['schema']
      if tier0:
        need(
          observed == previous['files'] and schema == previous['schema'],
          'installed baseline differs from remote main',
        )
        need(
          self.old['files'] == observed and self.old['schema'] == schema,
          'installed baseline differs from its manifest',
        )
      elif observed != self.from_state['files'] or schema != self.from_state['schema']:
        # First use on a host with drift: preserve the actual rollback point without
        # attributing unverified bytes to a Git commit. Only a full deploy can do this.
        self.from_state = {
          'commit': None,
          'tree': None,
          'schema': schema,
          'files': observed,
          'source': 'installed snapshot',
        }
    attempt = f"{tag}-{candidate['commit']}-{time.time_ns()}"
    self.work = self.releases_dir / attempt
    self.source = self.work / 'server'
    self.backup_path = self.data_dir / 'backups' / (attempt + '.sqlite')
    self.previous_backup = self.probe('newest', self.data_dir / 'backups')
    self.backup_cmd = self.service + [
      str(self.server_cli),
      'backup',
      '--config',
      str(self.server_config),
      '--out',
      str(self.backup_path),
    ]
    self.mode_cmd = self.priv + [
      str(self.target_python),
      '-I',
      '-c',
      BACKUP_MODE,
      str(self.backup_path),
    ]
    self.build_cmd = [
      str(self.build_python),
      '-I',
      '-m',
      'pip',
      'wheel',
      '--no-deps',
      '--no-build-isolation',
      '--no-index',
      '--wheel-dir',
      str(self.work / 'wheels'),
      str(self.source),
    ]
    # Installation selects the sole built wheel from this private wheel directory.
    self.install_cmd = self.install_as + [
      str(self.venv_python),
      '-I',
      '-m',
      'pip',
      'install',
      '--force-reinstall',
      '--no-index',
      '--no-deps',
      '--find-links',
      str(self.work / 'wheels'),
      'lyra-server',
    ]
    self.migrate_cmd = [
      str(self.build_python),
      '-I',
      '-c',
      MIGRATE,
      str(self.source),
      str(self.work / 'migration' / 'check.sqlite'),
    ]
    # The migration rehearsal is an operator-owned copy under the private release directory.
    self.check_rehearsal = [
      str(self.target_python),
      '-I',
      '-c',
      DB_PROBE,
      'check',
      self.migrate_cmd[-1],
      str(candidate['schema']),
    ]
    commands = [self.check_cmd, [str(self.venv_python), '-I', '-c', SITE]]
    if self.state == 'install':
      commands.append(self.probe_argv('schema', self.db))
    commands.append(self.probe_argv('newest', self.data_dir / 'backups'))
    if self.state == 'install':
      commands.append(self.probe_argv('check', self.db, self.from_state['schema']))
      if not tier0:
        commands.extend(
          [
            self.backup_cmd,
            self.mode_cmd,
            self.probe_argv('check', self.backup_path, self.from_state['schema'], self.data_dir / 'avatars'),
          ]
        )
      if self.from_state['schema'] != candidate['schema']:
        commands.extend(
          [self.probe_argv('stage-backup', self.backup_path), self.migrate_cmd, self.check_rehearsal]
        )
      commands.extend(
        [
          self.build_cmd,
          self.install_cmd,
          *self.overlay_commands().values(),
          self.check_cmd,
          self.priv + self.pid_cmd,
          self.priv + self.restart,
        ]
      )
    commands.append(self.probe_argv('check', self.db, candidate['schema']))
    if self.env_keys or self.state == 'install':
      commands.append(self.priv + self.pid_cmd)
    if self.env_keys:
      commands.append(self.env_command())
    if dry:
      self.probe('check', self.db, self.from_state['schema'])
      if self.state != 'install':
        self.parity(candidate)
    elif self.state == 'empty':
      self.verify(candidate)
    self.dry = dry
    return {
      'state': self.state,
      'dry_run': dry,
      'commit': candidate['commit'],
      'tree': candidate['tree'],
      'tag': tag,
      'rollback_backup': self.previous_backup,
      'commands': commands,
      'worker_user': self.worker_user,
      'public_files': static_hashes(self.from_state) if dry else None,
    }

  def snapshot(self):
    self.previous_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    dest = Path(tempfile.mkdtemp(dir=self.previous_dir))
    try:
      need(
        package_hashes(self.package, self.overlays) == self.from_state['files'],
        'installed baseline differs from its manifest or remote main',
      )
      metadata = list(self.purelib.glob('lyra_server-*.dist-info'))
      need(len(metadata) == 1, 'previous package metadata is missing or ambiguous')
      overlays = {self.package / rel for rel in self.overlays}

      def ignore_overlays(directory, names):
        return [name for name in names if Path(directory) / name in overlays]

      shutil.copytree(self.package, dest / self.package.name, ignore=ignore_overlays)
      shutil.copytree(metadata[0], dest / metadata[0].name)
      shutil.copy2(self.server_cli, dest / 'entrypoint')
      (dest / 'restore_package.py').write_text(RESTORE_FILES, encoding='utf-8')
      atomic_json(dest / 'manifest.json', self.from_state)
      return dest
    except BaseException:
      shutil.rmtree(dest)
      raise

  def saved(self, item):
    need(item and re.fullmatch(r'[A-Za-z0-9_-]+', item['snapshot']), 'no previous package snapshot')
    dest = self.previous_dir / item['snapshot']
    state = read_json(dest / 'manifest.json')
    need(
      state and package_hashes(dest / 'lyra_server', self.overlays) == state['files'],
      'previous snapshot parity failed',
    )
    return dest, state

  def prune(self):
    # The release is committed, so nothing here may fail it. Each folder is tried on its own.
    for step in (self.prune_attempts, self.prune_snapshots):
      try:
        step()
      except Exception as exc:
        warn(f'{step.__name__} stopped: {type(exc).__name__}')

  def prune_attempts(self):
    found = own_folders(self.releases_dir, ATTEMPT)
    found.sort(key=lambda p: int(ATTEMPT.fullmatch(p.name).group(1)), reverse=True)
    for path in found[KEEP:]:
      if path != getattr(self, 'work', None):
        discard(path)

  def prune_snapshots(self):
    # Rollback needs the snapshot of the active record, which failed releases can leave older than the newest ones.
    # An unreadable record raises here, before anything is deleted.
    pinned = set()
    for record in (read_json(self.active), read_json(self.pending)):
      while record:
        pinned.add(record.get('snapshot'))
        record = record.get('previous_active')

    def written(path):
      # The manifest is written last and never changes. Without it a snapshot is incomplete and goes first.
      try:
        return (path / 'manifest.json').lstat().st_mtime_ns
      except FileNotFoundError:
        return 0

    for path in sorted(own_folders(self.previous_dir, SNAPSHOT), key=written, reverse=True)[KEEP:]:
      if path.name not in pinned:
        discard(path)

  def restore_argv(self, dest):
    helper = dest / 'restore_package.py'
    script = helper.read_text(encoding='utf-8')
    need(
      script == RESTORE_FILES or hashlib.sha256(script.encode()).hexdigest() == LEGACY_RESTORE_SHA256,
      'previous package recovery helper differs from this release tool',
    )
    # Execute the controller-supplied implementation for both current and legacy snapshots.
    return self.install_as + [
      str(self.target_python),
      '-I',
      '-c',
      RESTORE_FILES,
      str(dest),
      str(self.purelib),
      str(self.server_cli),
      *self.overlays,
    ]

  @staticmethod
  def widget_receipt(record):
    # Preserve the service-account probe's result even if the operator cannot list backups.
    if record.get('widget_archive'):
      return {'widget_archive': record['widget_archive']}
    if record.get('backup'):
      sibling = Path(record['backup'] + '.widgets.zip')
      try:
        if sibling.is_file():
          return {'widget_archive': str(sibling)}
      except PermissionError:
        pass
    return {}

  def recovery_message(self, error, dest, current, previous):
    try:
      live_schema = self.probe('schema', self.db)['schema']
    except (OSError, ValueError, TypeError):
      live_schema = 'unreadable'
    backup = current.get('backup')
    archive = self.widget_receipt(current).get('widget_archive')
    sidecar = f'Keep the widget archive alongside the backup: {archive}. ' if archive else ''
    if backup:
      sidecar += f'Its attachments may be in {Path(backup).parent / "files"}: move or copy that folder with it. '
    steps = []
    if backup:
      steps.append(
        self.service + [str(self.server_cli), 'restore', backup, '--config', str(self.server_config), '--force']
      )
    if self.stop:
      steps.insert(0, self.stop)
    show = subprocess.list2cmdline if os.name == 'nt' else shlex.join
    return (
      f'{error}; database not restored. Live schema {live_schema}, '
      f"previous {previous['schema']}, candidate {current['schema']}. "
      f'Pending record location: {self.pending}. Release backup: {backup or "none recorded"}. '
      f'{sidecar}Operator restore only: stop the service, inspect the database and select a verified recovery point '
      'before running recovery commands on the target:\n'
      + '\n'.join(map(show, steps))
      + ('' if backup else '\nNo release backup is recorded. Select a verified database recovery point.')
      + f'\nSnapshot: {dest}. Once the live database passes the previous schema and integrity checks, '
      + 'resume from the controller with python deploy/release.py rollback using the original config. '
      + 'It reapplies current images and verifies the restored release before clearing the pending record.'
    )

  def overlay_commands(self):
    return {
      rel: self.install_as + [str(self.venv_python), '-I', '-c', COPY_IMAGES, str(self.package), rel, str(src)]
      for rel, src in self.overlays.items()
    }

  def apply_overlays(self, files):
    inventories = validate_overlays(self.overlays, files, inventory=True)
    for rel, args in self.overlay_commands().items():
      command(args, input_bytes=json.dumps(inventories[rel]).encode())

  def check_rollback(self, current, dest, previous):
    try:
      self.probe('check', self.db, previous['schema'])
    except (ValueError, OSError, TypeError) as exc:
      raise Failure(self.recovery_message(exc, dest, current, previous)) from exc
    validate_overlays(self.overlays, previous['files'])

  def restore(self, current, dest, previous):
    prior_record = read_json(self.pending)
    prior = current['previous_active'] if 'previous_active' in current else read_json(self.active)
    need(
      current.get('from_commit', current['commit']) == current['commit']
      and current.get('to_commit', previous['commit']) == previous['commit'],
      'rollback commit pins disagree with snapshot',
    )
    intent = dict(
      current,
      operation='rollback',
      from_commit=current['commit'],
      to_commit=previous['commit'],
      snapshot=dest.name,
      previous_active=prior,
    )
    # Preserve an interrupted cutover on refusal. A fresh explicit rollback needs its own marker.
    if prior_record is None:
      atomic_json(self.pending, intent)
      prior_record = intent
    self.check_rollback(current, dest, previous)
    if prior_record != intent:
      atomic_json(self.pending, intent)
    command(self.restore_argv(dest))
    self.apply_overlays(previous['files'])
    count = self.restart_verify(previous, restoring=True)
    self.awaiting = (intent, previous, prior)
    return count

  def commit(self, commit, tree):
    need(self.awaiting is not None, 'no locally verified transaction awaiting public checks')
    pending, manifest, active = self.awaiting
    need(
      (manifest['commit'], manifest['tree']) == (commit, tree) and read_json(self.pending) == pending,
      'commit pins or pending record changed',
    )
    atomic_json(self.manifest_path, manifest)
    need(read_json(self.manifest_path) == manifest, 'committed manifest verification failed')
    if active is None:
      self.active.unlink(missing_ok=True)
      sync_directory(self.active.parent)
    else:
      atomic_json(self.active, active)
    self.pending.unlink()
    sync_directory(self.pending.parent)
    self.awaiting = self.cutover = None
    self.prune()
    return True

  def abort(self):
    need(self.cutover is not None and read_json(self.pending) == self.cutover, 'no matching cutover to abort')
    self.awaiting = None
    return self.rollback(False)

  def verify_committed(self, state):
    count = self.verify(state)
    # A prior commit may have unlinked the pending file but failed to sync its directory.
    sync_directory(self.pending.parent)
    return count

  def rollback(self, dry):
    self.setup(check_config=False)
    pending = read_json(self.pending)
    current = pending or read_json(self.manifest_path)
    need(current, 'no installed or pending release to roll back')
    # Legacy pending records relied on active.json. New ones name the staged snapshot directly.
    dest, previous = self.saved(pending if pending and 'snapshot' in pending else read_json(self.active))
    replace = bool(pending) or current != previous
    if dry:
      self.check_rollback(current, dest, previous)
      check_db = self.probe_argv('check', self.db, previous['schema'])
      commands = [[str(self.venv_python), '-I', '-c', SITE], check_db]
      if replace:
        commands.extend(
          [
            self.restore_argv(dest),
            *self.overlay_commands().values(),
            self.priv + self.pid_cmd,
            self.priv + self.restart,
            check_db,
          ]
        )
      if replace or self.env_keys:
        commands.append(self.priv + self.pid_cmd)
      if self.env_keys:
        commands.append(self.env_command())
      return {
        'state': 'rollback-plan',
        **self.widget_receipt(current),
        'dry_run': True,
        'commit': previous['commit'],
        'tree': previous['tree'],
        'commands': commands,
        'worker_user': self.worker_user,
      }
    count = self.restore(current, dest, previous) if replace else self.verify_committed(previous)
    return {
      'state': 'rolled-back',
      **self.widget_receipt(current),
      'commit': previous['commit'],
      'tree': previous['tree'],
      'static_files': count,
      'commit_required': replace,
      'public_files': static_hashes(previous),
      'worker_user': self.worker_user,
    }

  def deploy(self, archive, digest):
    need(not self.dry and self.state in ('install', 'verify'), 'missing live deployment plan')
    candidate, backup, widgets = self.candidate, None, {}
    if self.state == 'verify':
      count = self.verify_committed(candidate)
      backup = self.old.get('backup')
      widgets = self.widget_receipt(self.old)
    else:
      self.releases_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
      self.work.mkdir(mode=0o700, exist_ok=False)
      unpack(base64.b64decode(archive, validate=True), digest, self.work)
      need(
        package_hashes(self.source / 'lyra_server') == candidate['files'],
        'archived package differs from Git blobs',
      )
      self.probe('check', self.db, self.from_state['schema'])
      if not self.tier0:
        command(self.backup_cmd)
        command(self.mode_cmd)
        checked = self.probe('check', self.backup_path, self.from_state['schema'], self.data_dir / 'avatars')
        widgets = self.widget_receipt(checked)
        if checked.get('files_missing'):
          widgets['backup_files_missing'] = checked['files_missing']
        if checked.get('external_files'):
          widgets['backup_external_files'] = checked['external_files']
        backup = str(self.backup_path)
      if candidate['schema'] != self.from_state['schema']:
        migrated = self.work / 'migration' / 'check.sqlite'
        migrated.parent.mkdir(mode=0o700)
        # The copy is as large as the database. It goes in either case: the verified backup it came from stays.
        try:
          with migrated.open('xb') as staged:
            probe_result(command(self.probe_argv('stage-backup', self.backup_path), stdin_file=staged))
          command(self.migrate_cmd)
          probe_result(command(self.check_rehearsal))
        finally:
          discard(migrated.parent)
      (self.work / 'wheels').mkdir(mode=0o700)
      command(self.build_cmd)
      need(len(list((self.work / 'wheels').glob('*.whl'))) == 1, 'build must produce exactly one wheel')
      dest = self.snapshot()
      installed = dict(
        candidate, tag=self.tag, backup=backup, tier0_skip=self.tier0, rollback_backup=self.previous_backup, **widgets
      )
      pending = dict(installed, operation='deploy', snapshot=dest.name, previous_active=read_json(self.active))
      atomic_json(self.pending, pending)
      self.cutover = pending
      try:
        command(self.install_cmd)
        self.apply_overlays(candidate['files'])
        need(
          package_hashes(self.package, self.overlays) == candidate['files'],
          'installed files differ from verified archive',
        )
        command(self.check_cmd)
        count = self.restart_verify(candidate)
      except Exception as exc:
        if self.logs:
          # Operator supplies a log formatter; emit severity counts only, never raw log fields.
          try:
            lines = command(self.logs).decode(errors='replace').splitlines()
            levels = {k: sum(k in line.upper() for line in lines) for k in ('ERROR', 'WARNING', 'CRITICAL')}
            print('Recent service log levels: ' + json.dumps(levels), file=sys.stderr)
          except Exception:
            pass
        return {'local_error': str(exc) if isinstance(exc, Failure) else type(exc).__name__ + ' during cutover'}
      self.awaiting = (pending, installed, {'snapshot': dest.name})
    return {
      'state': 'locally-verified',
      'commit': candidate['commit'],
      'tree': candidate['tree'],
      'tag': self.tag,
      'backup': backup,
      **widgets,
      'tier0_skip': self.old.get('tier0_skip', False) if self.state == 'verify' else self.tier0,
      'rollback_backup': self.previous_backup,
      'health': 'ok',
      'static_files': count,
      'worker_user': self.worker_user,
    }


def serve():
  host = lock = None
  try:
    for line in sys.stdin.buffer:
      try:
        req = json.loads(line)
        action = req.pop('action')
        if action == 'open' and host is None:
          host = Host(req['cfg'])
          guard = target_lock(host.lock_path)
          guard.__enter__()
          lock = guard
          result = True
        else:
          need(
            lock and action in ('plan', 'deploy', 'rollback', 'commit', 'abort', 'pending_deploy', 'reconcile'),
            'invalid worker operation',
          )
          result = getattr(host, action)(**req)
        print(json.dumps({'result': result}), flush=True)
      except Exception as e:
        # Do not forward subprocess output, URL credentials or config values.
        print(
          json.dumps({'error': str(e) if isinstance(e, Failure) else type(e).__name__ + ' in target operation'}),
          flush=True,
        )
        break
  finally:
    if host is not None:
      host.close()
    if lock is not None:
      lock.__exit__(None, None, None)


if __name__ == '__main__':
  serve()
