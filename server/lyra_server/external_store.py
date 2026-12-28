"""External WebDAV attachment storage: settings, setup test, worker, streaming reads and cache (Task #465 step 2).

One optional WebDAV storage per Lyra server, switched off until the Owner tests and saves a connection.
Nothing here ever holds a whole file in memory, never sends credentials before IP/self-connect/TLS checks pass,
never touches the network while holding a database lock, and never exposes host, path or storage wording to
non-Owners.
"""

import collections
from contextlib import contextmanager
from datetime import datetime
import hashlib
import hmac
import json
import logging
import os
from pathlib import Path
import random
import re
import secrets
import shutil
import socket
import sqlite3
import threading
import time

from . import webdav
from .backup import BackupBusy, backups_lock, shared_files, shared_names
from .db import dumps
from .events import ApiError
from .mcp_events import SecretBox


log = logging.getLogger('lyra.external_store')

BLOCK_BYTES = 1024 * 1024                  # 1 MiB verified block
PART_BYTES = 64 * 1024 * 1024              # 64 MiB WebDAV part
MARKER_NAME = 'lyra-store.json'
MARKER_MAX_BYTES = 4096
MARKER_FORMAT = 1

DEFAULT_MOVE_OVER_BYTES = 10 * 1024 * 1024
MAX_DEFAULT_CACHE_BYTES = 5 * 1024 * 1024 * 1024

ENC_DOMAIN = b'lyra/external-store/enc/v1'
MAC_DOMAIN = b'lyra/external-store/mac/v1'

TEST_RATE_LIMIT = 10
TEST_RATE_WINDOW_SEC = 3600.0
TEST_QUESTION_TTL_SEC = 600.0
TEST_LOG_MAX = 50
RANGE_PROBE_BYTES = 65536

RATE_LIMIT_FIRST_SEC = 60.0
RATE_LIMIT_NEXT_SEC = 360.0
RATE_LIMIT_MAX_SEC = 3600.0

MOVE_GRACE_SEC = 86400.0
READ_BACK_FIRST_MAX_SEC = 10 * 86400.0
READ_BACK_INTERVAL_SEC = 30 * 86400.0
DELETE_SWEEP_INTERVAL_SEC = 3600.0
OFFLINE_PROBE_INTERVAL_SEC = 60.0
DOWN_FAST_FAIL_SEC = 10.0
MARKER_404_THROTTLE_SEC = 10.0
AUTH_PROVEN_SEC = 5.0
AUTH_RETRY_SEC = 600.0
READER_SLOT_WAIT_SEC = 10.0
CLIENT_STALL_TIMEOUT_SEC = 20.0
WORKER_YIELD_MAX_SEC = 300.0
FILE_BACKOFF_STEPS = (60.0, 300.0, 900.0, 3600.0)
MAX_READER_CONNS = 15
MAX_PER_PERSON_CONNS = 4
MAX_HEAD_WAIT_READERS = 3
STREAM_WRITE_CHUNK = 64 * 1024

BLOCKING_READ_PROBLEMS = frozenset(('password', 'certificate', 'network', 'key', 'answers', 'folder'))
BLOCKING_WRITE_PROBLEMS = frozenset(('password', 'certificate', 'network', 'key', 'answers', 'folder', 'writer', 'write_refused', 'full'))
BLOCKING_DELETE_PROBLEMS = frozenset(('password', 'certificate', 'network', 'key', 'answers', 'folder', 'writer', 'write_refused'))

PROBLEMS = frozenset((
  'password', 'certificate', 'network', 'key', 'answers',
  'folder', 'writer', 'write_refused', 'full',
))
MODES = frozenset(('on', 'paused', 'restored', 'returning'))

_HEX64 = re.compile(r'^[0-9a-f]{64}$')
_HEX32 = re.compile(r'^[0-9a-f]{32}$')
_TEST_ID_RE = re.compile(r'^[0-9a-f]{32}$')


class MarkerError(ValueError):
  """Raised when lyra-store.json is missing required fields, malformed, or over 4 KB."""


class KeyUnavailableError(RuntimeError):
  """Raised when the master sealing key is missing, unreadable, or changed."""


# --- 1. Naming, sealing AAD, and strict marker format ------------------------------------------------------------

def object_name(folder_id_hex, sha256_hex):
  """Deterministic per-folder object name: HMAC-SHA256(folder_id, sha256) as lowercase hex."""
  if not isinstance(folder_id_hex, str) or not _HEX64.fullmatch(folder_id_hex):
    raise ValueError('invalid folder_id')
  if not isinstance(sha256_hex, str) or not _HEX64.fullmatch(sha256_hex):
    raise ValueError('invalid sha256')
  return hmac.new(bytes.fromhex(folder_id_hex), sha256_hex.encode('ascii'), hashlib.sha256).hexdigest()


def store_aad(scheme, host, port, path, username, network, address, cert_sha256):
  """AAD binding the sealed WebDAV password to every identity and transport attribute."""
  return dumps([
    str(scheme), str(host), int(port), str(path), str(username),
    str(network), str(address or ''), str(cert_sha256 or ''),
  ])


def build_marker(folder_id, writer, part_bytes=None):
  """Serialize the strict lyra-store.json marker."""
  pb = PART_BYTES if part_bytes is None else int(part_bytes)
  if not _HEX64.fullmatch(folder_id or '') or not _HEX32.fullmatch(writer or ''):
    raise ValueError('invalid marker identifiers')
  raw = json.dumps(
    {'format': MARKER_FORMAT, 'folder_id': folder_id, 'part_bytes': pb, 'writer': writer},
    sort_keys=True, separators=(',', ':'), ensure_ascii=True,
  ).encode('ascii')
  if len(raw) > MARKER_MAX_BYTES:
    raise MarkerError('marker exceeds 4 KB')
  return raw


def parse_marker(raw, *, block_bytes=None):
  """Parse and strictly validate lyra-store.json (<= 4 KB, exact keys and types)."""
  if not isinstance(raw, (bytes, bytearray)) or not raw or len(raw) > MARKER_MAX_BYTES:
    raise MarkerError('marker is empty or exceeds 4 KB')
  try:
    text = raw.decode('utf-8')
    data = json.loads(text)
  except (UnicodeDecodeError, ValueError):
    raise MarkerError('marker is not valid UTF-8 JSON') from None
  if not isinstance(data, dict) or set(data.keys()) != {'format', 'folder_id', 'part_bytes', 'writer'}:
    raise MarkerError('marker has missing or unexpected fields')
  fmt = data['format']
  if type(fmt) is not int or fmt != MARKER_FORMAT:
    raise MarkerError('unsupported marker format')
  folder_id = data['folder_id']
  writer = data['writer']
  if not isinstance(folder_id, str) or not _HEX64.fullmatch(folder_id):
    raise MarkerError('invalid marker folder_id')
  if not isinstance(writer, str) or not _HEX32.fullmatch(writer):
    raise MarkerError('invalid marker writer')
  pb = data['part_bytes']
  blk = BLOCK_BYTES if block_bytes is None else int(block_bytes)
  if type(pb) is not int or pb < blk or pb % blk != 0 or pb > 512 * 1024 * 1024:
    raise MarkerError('invalid marker part_bytes')
  return {'format': fmt, 'folder_id': folder_id, 'part_bytes': pb, 'writer': writer}


def _block_hash(block_hashes, idx):
  start = idx * 32
  return block_hashes[start:start + 32]


def _num_blocks(size_bytes, block_bytes=None):
  blk = BLOCK_BYTES if block_bytes is None else int(block_bytes)
  return (int(size_bytes) + blk - 1) // blk


def _num_parts(size_bytes, part_bytes):
  return (int(size_bytes) + int(part_bytes) - 1) // int(part_bytes)


def _part_name(part_idx):
  return f'{int(part_idx):04d}'


def _clock_hhmm(ts):
  return datetime.fromtimestamp(ts).strftime('%H:%M')


def _clean_username(raw):
  if not isinstance(raw, str):
    raise ApiError(422, 'bad_username', 'Enter a username.')
  val = raw.strip()
  if not val or len(val) > 256 or ':' in val or any(ord(ch) < 32 or ord(ch) == 127 for ch in val):
    raise ApiError(422, 'bad_username', 'Username must be non-empty and cannot contain ":" or control characters.')
  return val


def _clean_password(raw):
  if raw is None:
    return ''
  if not isinstance(raw, str) or len(raw) > 1024 or any(ord(ch) < 32 or ord(ch) == 127 for ch in raw):
    raise ApiError(422, 'bad_password', 'Password contains unsupported characters or is too long.')
  return raw


def _clean_nonneg_int(raw, field, *, maximum=1024 * 1024 * 1024 * 1024):
  if type(raw) is not int or raw < 0 or raw > maximum:
    raise ApiError(422, f'bad_{field}', f'{field} must be a nonnegative integer')
  return raw


# --- 2. Setup test session state ---------------------------------------------------------------------------------

class _SetupTest:
  """One in-progress setup test. Password lives ONLY in memory here and is wiped as soon as it ends."""

  STEPS = (
    ('resolve', 'Found the server'),
    ('tls', 'Secure connection'),
    ('auth', 'Signed in, folder ready'),
    ('roundtrip', 'Saved a test file and read it back'),
    ('range', 'Read a part from the middle'),
    ('cleanup', 'Deleted the test file'),
  )

  def __init__(self, test_id, parsed_url, username, password, password_supplied,
               move_over_bytes, cache_bytes, existing_row, started_at):
    self.id = test_id
    self.url = parsed_url
    self.username = username
    self._password = password
    self.password_supplied = password_supplied
    self.move_over_bytes = move_over_bytes
    self.cache_bytes = cache_bytes
    self.existing = dict(existing_row) if existing_row else None
    self.started_at = started_at
    self.lock = threading.Lock()
    self.cond = threading.Condition(self.lock)
    self.state = 'running'          # running | question | passed | failed | cancelled
    self.steps = [{'id': sid, 'label': label, 'status': 'pending', 'detail': ''} for sid, label in self.STEPS]
    self.question = None
    self.question_at = None
    self._answer = None
    self.error = ''
    self.error_code = ''
    self.retry_at = None
    self.speed_up_bps = None
    self.speed_down_bps = None
    self.network = ''
    self.address = ''
    self.cert_sha256 = ''
    self.recovered_count = 0
    self.thread = None

  def wipe_secret(self):
    with self.lock:
      self._password = ''

  def set_step(self, step_id, status, label=None, detail=''):
    with self.lock:
      for s in self.steps:
        if s['id'] == step_id:
          s['status'] = status
          if label is not None:
            s['label'] = label
          s['detail'] = detail
          break

  def ask(self, question, now_fn, ttl_sec):
    """Pause the test thread for an Owner answer. Returns answer dict, or None if cancelled/expired."""
    with self.cond:
      if self.state == 'cancelled':
        return None
      self.state = 'question'
      self.question = question
      self.question_at = now_fn()
      self._answer = None
      deadline = time.monotonic() + ttl_sec
      while self._answer is None and self.state == 'question':
        left = deadline - time.monotonic()
        if left <= 0:
          self.state = 'cancelled'
          self.question = None
          self.error = 'Timed out waiting for your answer.'
          self.error_code = 'test_expired'
          self._password = ''
          return None
        self.cond.wait(min(left, 1.0))
      ans = self._answer
      self._answer = None
      self.question = None
      self.question_at = None
      if self.state == 'cancelled':
        self._password = ''
        return None
      self.state = 'running'
      return ans

  def submit_answer(self, accept, password=None):
    with self.cond:
      if self.state != 'question' or self.question is None:
        raise ApiError(409, 'no_question', 'This setup test is not waiting for an answer.')
      if not accept:
        self.state = 'cancelled'
        self.question = None
        self.error = 'Cancelled.'
        self.error_code = 'cancelled'
        self._password = ''
        self.cond.notify_all()
        return self.view_locked()
      if self.question.get('need_password'):
        pw = _clean_password(password)
        if not pw:
          raise ApiError(422, 'password_required', 'Enter the password to continue.')
        self._password = pw
        self.password_supplied = True
      self._answer = {'accept': True}
      self.cond.notify_all()
      return self.view_locked()

  def finish_ok(self):
    with self.cond:
      self.state = 'passed'
      self.question = None
      self._password = ''
      self.cond.notify_all()

  def finish_fail(self, code, message, *, retry_at=None):
    with self.cond:
      if self.state != 'cancelled':
        self.state = 'failed'
        self.error_code = code
        self.error = message
        self.retry_at = retry_at
      self.question = None
      self._password = ''
      self.cond.notify_all()

  def view_locked(self):
    return {
      'id': self.id,
      'state': self.state,
      'host': self.url.host,
      'port': self.url.port,
      'scheme': self.url.scheme,
      'path': self.url.path,
      'network': self.network,
      'steps': [dict(s) for s in self.steps],
      'question': dict(self.question) if self.question else None,
      'error': self.error,
      'error_code': self.error_code,
      'retry_at': self.retry_at,
      'speed_up_bps': self.speed_up_bps,
      'speed_down_bps': self.speed_down_bps,
      'recovered_count': self.recovered_count,
    }

  def view(self):
    with self.lock:
      return self.view_locked()


# --- 3. ExternalStoreMixin ---------------------------------------------------------------------------------------

class ExternalStoreMixin:
  """External WebDAV storage settings, setup test, worker, streaming reads and cache."""

  def _init_external_store(self):
    self._ext_box_lock = threading.Lock()
    self._ext_box_cache = None
    self._ext_test_lock = threading.Lock()
    self._ext_tests = {}
    self._ext_active_test_id = None
    self._ext_test_times = collections.deque()
    self._ext_test_log = collections.deque(maxlen=TEST_LOG_MAX)
    self._ext_resolver = None            # tests may inject a custom resolver
    self._ext_ssl_context = None         # tests may inject a custom CA ssl_context
    self._ext_part_bytes = PART_BYTES
    self._ext_block_bytes = BLOCK_BYTES
    self._ext_question_ttl = TEST_QUESTION_TTL_SEC

    # Shared runtime state (lockout, pool, cache, background worker)
    self._ext_state_lock = threading.Lock()
    self._ext_problem = ''
    self._ext_rate_limit_until = 0.0
    self._ext_rate_limit_strikes = 0
    self._ext_down_until = 0.0
    self._ext_offline_reason = ''
    self._ext_last_checked_at = None
    self._ext_auth_retry_at = 0.0
    self._ext_auth_failures = 0
    self._ext_last_marker_ok_mono = 0.0
    self._ext_last_offline_probe_mono = 0.0
    self._ext_last_delete_sweep = 0.0
    self._ext_file_backoff = {}          # sha256 -> (strikes, next_retry_ts)
    self._ext_snapshot_cache = {}        # filename -> (size, mtime_ns, frozenset(object_names))

    # Timing knobs (overridable in tests)
    self._ext_move_grace_sec = MOVE_GRACE_SEC
    self._ext_read_back_interval_sec = READ_BACK_INTERVAL_SEC
    self._ext_delete_sweep_interval_sec = DELETE_SWEEP_INTERVAL_SEC
    self._ext_offline_probe_interval_sec = OFFLINE_PROBE_INTERVAL_SEC
    self._ext_down_fast_fail_sec = DOWN_FAST_FAIL_SEC
    self._ext_auth_proven_sec = AUTH_PROVEN_SEC
    self._ext_auth_retry_sec = AUTH_RETRY_SEC
    self._ext_reader_slot_wait_sec = READER_SLOT_WAIT_SEC
    self._ext_client_stall_sec = CLIENT_STALL_TIMEOUT_SEC
    self._ext_worker_yield_max_sec = WORKER_YIELD_MAX_SEC

    # Connection pool (15 readers + 1 worker, max 4 per person)
    self._ext_pool_lock = threading.Lock()
    self._ext_pool_cond = threading.Condition(self._ext_pool_lock)
    self._ext_readers_active = 0
    self._ext_readers_by_pid = {}

    # Auth-proven & 401 settlement coordinator (single-flight when unproven, max 3 readers waiting for headers)
    self._ext_auth_lock = threading.Lock()
    self._ext_auth_cond = threading.Condition(self._ext_auth_lock)
    self._ext_auth_proven_until = 0.0
    self._ext_probing_auth = False
    self._ext_401_hold = False
    self._ext_inflight = 0
    self._ext_inflight_401s = 0
    self._ext_reader_head_waiting = 0

    # Background worker lifecycle
    self._ext_worker_stop = threading.Event()
    self._ext_worker_wake = threading.Event()
    self._ext_worker_thread = None
    self._ext_worker_op_lock = threading.Lock()
    self._ext_worker_status = {
      'activity': 'idle',
      'current_filename': '',
      'current_done_bytes': 0,
      'current_total_bytes': 0,
      'files_done': 0,
      'files_total': 0,
      'bytes_done': 0,
      'bytes_total': 0,
    }

  # --- paths & defaults ---

  @property
  def _ext_cache_dir(self):
    return self.settings.data_path / 'cache' / 'external'

  def default_external_cache_bytes(self):
    quota = max(1, int(float(self.settings.storage_quota_gb) * (1024 ** 3)))
    return min(MAX_DEFAULT_CACHE_BYTES, quota // 4)

  def external_cache_bytes(self):
    root = self._ext_cache_dir
    if not root.is_dir():
      return 0
    total = 0
    try:
      for sub in os.scandir(root):
        if not sub.is_dir(follow_symlinks=False):
          continue
        try:
          for entry in os.scandir(sub.path):
            if entry.is_file(follow_symlinks=False):
              try:
                total += entry.stat(follow_symlinks=False).st_size
              except FileNotFoundError:
                continue
        except FileNotFoundError:
          continue
    except FileNotFoundError:
      return 0
    return total

  def _clear_external_cache(self):
    root = self._ext_cache_dir
    if root.is_dir():
      shutil.rmtree(root, ignore_errors=True)

  def _trim_external_cache(self, max_bytes):
    """Evict least-recently-used blocks until cache size <= max_bytes."""
    root = self._ext_cache_dir
    if not root.is_dir():
      return 0
    entries = []
    total = 0
    try:
      for sub in os.scandir(root):
        if not sub.is_dir(follow_symlinks=False):
          continue
        try:
          for entry in os.scandir(sub.path):
            if entry.is_file(follow_symlinks=False) and not entry.name.startswith('.'):
              try:
                st = entry.stat(follow_symlinks=False)
                entries.append((st.st_atime, st.st_mtime, st.st_size, Path(entry.path)))
                total += st.st_size
              except FileNotFoundError:
                continue
        except FileNotFoundError:
          continue
    except FileNotFoundError:
      return 0
    if total <= max_bytes:
      return 0
    entries.sort(key=lambda item: (item[0], item[1]))
    freed = 0
    for _at, _mt, sz, p in entries:
      if total - freed <= max_bytes:
        break
      try:
        p.unlink(missing_ok=True)
        freed += sz
        try:
          p.parent.rmdir()
        except OSError:
          pass
      except OSError:
        continue
    return freed

  # --- sealing key (never creates a new key when reading) ---

  def _external_store_master_key(self, *, create=False):
    configured = (self.settings.mcp_events_key or '').strip()
    if configured:
      try:
        raw = bytes.fromhex(configured)
      except ValueError:
        raise KeyUnavailableError('LYRA_MCP_EVENTS_KEY must be hexadecimal') from None
      if len(raw) < 32:
        raise KeyUnavailableError('LYRA_MCP_EVENTS_KEY must be at least 64 hex characters')
      return raw
    path = self.settings.data_path / 'mcp_events.key'
    if not create and not path.exists():
      return None
    if create:
      self.settings.data_path.mkdir(mode=0o700, parents=True, exist_ok=True)
      try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
      except FileExistsError:
        pass
      else:
        with os.fdopen(fd, 'w') as fh:
          fh.write(secrets.token_hex(32) + '\n')
      try:
        os.chmod(path, 0o600)
      except OSError:
        pass
    try:
      raw = bytes.fromhex(path.read_text(encoding='utf-8').strip())
    except (OSError, ValueError):
      raise KeyUnavailableError('sealing key is missing or damaged') from None
    if len(raw) < 32:
      raise KeyUnavailableError('sealing key is damaged')
    return raw

  def _external_store_secret_box(self, *, create=False):
    with self._ext_box_lock:
      raw = self._external_store_master_key(create=create)
      if raw is None:
        self._ext_box_cache = None
        return None
      cached = self._ext_box_cache
      if cached is not None and cached[0] == raw:
        return cached[1]
      box = SecretBox(raw, enc_domain=ENC_DOMAIN, mac_domain=MAC_DOMAIN)
      self._ext_box_cache = (raw, box)
      return box

  def _seal_store_password(self, row, password):
    box = self._external_store_secret_box(create=True)
    aad = store_aad(row['scheme'], row['host'], row['port'], row['path'], row['username'],
                    row['network'], row.get('address', ''), row.get('cert_sha256', ''))
    return box.seal(password.encode('utf-8'), aad)

  def _open_store_password(self, row, *, mark_problem=True):
    try:
      box = self._external_store_secret_box(create=False)
    except KeyUnavailableError:
      box = None
    if box is None:
      if mark_problem:
        self._set_store_problem('key')
      raise KeyUnavailableError('sealing key is missing')
    aad = store_aad(row['scheme'], row['host'], row['port'], row['path'], row['username'],
                    row['network'], row['address'], row['cert_sha256'])
    try:
      return box.open(row['password_sealed'], aad).decode('utf-8')
    except (ValueError, UnicodeDecodeError):
      if mark_problem:
        self._set_store_problem('key')
      raise KeyUnavailableError('sealing key changed or password binding mismatch') from None

  def _set_store_problem(self, problem):
    if problem and problem not in PROBLEMS:
      raise ValueError(f'unknown store problem: {problem}')
    with self._ext_state_lock:
      self._ext_problem = problem or ''
    with self.db.tx() as c:
      c.execute('UPDATE external_store SET problem=?, updated_at=? WHERE id=1', (problem, self.now()))

  def _record_rate_limit(self, retry_after=None):
    now = self.now()
    with self._ext_state_lock:
      self._ext_rate_limit_strikes += 1
      if retry_after is not None:
        delay = max(1.0, min(RATE_LIMIT_MAX_SEC, float(retry_after)))
      else:
        delay = RATE_LIMIT_FIRST_SEC if self._ext_rate_limit_strikes == 1 else RATE_LIMIT_NEXT_SEC
      until = max(self._ext_rate_limit_until, now + delay)
      self._ext_rate_limit_until = until
      self._ext_offline_reason = 'rate_limited'
      return until

  def _clear_rate_limit_strikes(self):
    with self._ext_state_lock:
      self._ext_rate_limit_strikes = 0

  def _rate_limit_until(self):
    now = self.now()
    with self._ext_state_lock:
      return self._ext_rate_limit_until if self._ext_rate_limit_until > now else 0.0

  def external_store_down(self, *, c=None):
    """True when external storage is currently known to be unreachable, rate-limited, or stopped on a problem."""
    if c is not None:
      row = c.execute('SELECT mode, problem FROM external_store WHERE id=1').fetchone()
    else:
      row = self.db.one('SELECT mode, problem FROM external_store WHERE id=1')
    if row is None:
      return True
    if row['problem'] in BLOCKING_READ_PROBLEMS:
      return True
    now = self.now()
    with self._ext_state_lock:
      if self._ext_problem in BLOCKING_READ_PROBLEMS:
        return True
      if self._ext_rate_limit_until > now or self._ext_auth_retry_at > now or self._ext_down_until > now:
        return True
      if self._ext_offline_reason:
        return True
    return False

  def _wake_external_worker(self):
    self._ext_worker_wake.set()

  # --- Owner-only status & view ---

  def _store_row(self):
    return self.db.one('SELECT * FROM external_store WHERE id=1')

  def _store_stats(self, store_row):
    with self.db.read() as c:
      stored_files, stored_bytes = c.execute(
        "SELECT count(*), coalesce(sum(size_bytes), 0) FROM remote_files WHERE state IN ('checked', 'moved')"
      ).fetchone()
      lost_files = c.execute("SELECT count(*) FROM remote_files WHERE state='lost'").fetchone()[0]
      damaged_files = c.execute(
        "SELECT count(*) FROM remote_files WHERE state IN ('checked', 'moved') AND damaged_at IS NOT NULL"
      ).fetchone()[0]
      moved_shas = {r[0]: r[1] for r in c.execute(
        "SELECT sha256, size_bytes FROM remote_files WHERE state='moved'")}
      pending_deletes = c.execute('SELECT count(*) FROM store_deletes').fetchone()[0]
      move_over = store_row['move_over_bytes'] if store_row else DEFAULT_MOVE_OVER_BYTES
      waiting_rows = c.execute(
        'SELECT DISTINCT a.sha256, a.size_bytes FROM attachments a '
        'JOIN message_attachments ma ON ma.attachment_id=a.id '
        'LEFT JOIN remote_files rf ON rf.sha256=a.sha256 '
        "WHERE a.removed_at IS NULL AND a.storage_relpath LIKE '%.bin' AND a.size_bytes > ? "
        'AND NOT EXISTS (SELECT 1 FROM calendar_entry_attachments ca WHERE ca.attachment_id=a.id) '
        'AND NOT EXISTS (SELECT 1 FROM widget_attachments wa WHERE wa.attachment_id=a.id) '
        "AND (rf.state IS NULL OR rf.state = 'copying')",
        (move_over,),
      ).fetchall()
    att_root = self.settings.attachments_path
    waiting_files = waiting_bytes = 0
    if waiting_rows:
      with self.db.read() as c:
        for sha, sz in waiting_rows:
          rels = [r[0] for r in c.execute(
            'SELECT storage_relpath FROM attachments WHERE sha256=? AND removed_at IS NULL', (sha,))]
          if any((att_root / rel).is_file() for rel in rels):
            waiting_files += 1
            waiting_bytes += sz
    bk_copies = shared_files(self.settings.db_path.parent / 'backups')
    leaves_later_files = sum(1 for sha in moved_shas if sha in bk_copies)
    leaves_later_bytes = sum(bk_copies[sha][1] for sha in moved_shas if sha in bk_copies)
    # Fast existence/size counts for display & Panel 8 dialog (actual give-up re-verifies SHA-256).
    restore_local = 0
    give_up_lost = 0
    with self.db.read() as c:
      active_rows = c.execute(
        "SELECT sha256, size_bytes FROM remote_files WHERE state IN ('copying', 'checked', 'moved')"
      ).fetchall()
      for r in active_rows:
        sha = r['sha256']
        sz = r['size_bytes']
        rels = [x[0] for x in c.execute(
          'SELECT storage_relpath FROM attachments WHERE sha256=? AND removed_at IS NULL', (sha,))]
        if not rels:
          continue
        has_live = any((att_root / rel).is_file() for rel in rels)
        if has_live:
          continue
        has_bk = sha in bk_copies and bk_copies[sha][1] == sz
        if has_bk or self._has_complete_cache_fast(sha, sz):
          restore_local += 1
        else:
          give_up_lost += 1
    cache_used = self.external_cache_bytes()
    return {
      'stored_files': int(stored_files),
      'stored_bytes': int(stored_bytes),
      'waiting_files': int(waiting_files),
      'waiting_bytes': int(waiting_bytes),
      'cache_bytes': int(cache_used),
      'cache_limit_bytes': int(store_row['cache_bytes']) if store_row else self.default_external_cache_bytes(),
      'leaves_later_files': int(leaves_later_files),
      'leaves_later_bytes': int(leaves_later_bytes),
      'lost_files': int(lost_files),
      'damaged_files': int(damaged_files),
      'restore_from_backup_count': int(restore_local),
      'give_up_lost_count': int(give_up_lost),
      'pending_deletes_count': int(pending_deletes),
    }

  def _has_complete_cache_fast(self, sha, size_bytes):
    folder = self._ext_cache_dir / sha
    if not folder.is_dir():
      return False
    blk_sz = self._ext_block_bytes
    n = _num_blocks(size_bytes, blk_sz)
    for i in range(n):
      p = folder / str(i)
      try:
        st = p.stat()
      except OSError:
        return False
      want = min(blk_sz, size_bytes - i * blk_sz)
      if st.st_size != want:
        return False
    return True

  def _has_complete_cache(self, sha, size_bytes, block_hashes):
    folder = self._ext_cache_dir / sha
    if not folder.is_dir():
      return False
    n = _num_blocks(size_bytes, self._ext_block_bytes)
    for i in range(n):
      p = folder / str(i)
      if not p.is_file():
        return False
      try:
        if hashlib.sha256(p.read_bytes()).digest() != _block_hash(block_hashes, i):
          return False
      except OSError:
        return False
    return True

  def _derived_status(self, row):
    if row is None:
      return 'off', '', None
    if row['problem']:
      return 'needs_you', row['problem'], None
    if row['mode'] == 'returning':
      return 'returning', '', None
    if row['mode'] in ('paused', 'restored'):
      return 'paused', '', None
    now = self.now()
    with self._ext_state_lock:
      if self._ext_rate_limit_until > now:
        return 'offline', 'rate_limited', self._ext_rate_limit_until
      if self._ext_down_until > now or self._ext_offline_reason:
        return 'offline', self._ext_offline_reason or 'unreachable', None
    return 'connected', '', None

  def external_store_summary(self):
    """Compact Owner-only summary included inside storage_view()['external']."""
    row = self._store_row()
    status, offline_reason, retry_at = self._derived_status(row)
    if row is None:
      return {'configured': False, 'status': 'off', 'cache_bytes': self.external_cache_bytes()}
    return {
      'configured': True,
      'status': status,
      'mode': row['mode'],
      'problem': row['problem'],
      'offline_reason': offline_reason,
      'retry_at': retry_at,
      'host': row['host'],
      'cache_bytes': self.external_cache_bytes(),
    }

  def external_store_view(self):
    """Full Owner-only view for GET /api/v1/admin/external-store (never returns password)."""
    row = self._store_row()
    status, offline_reason, retry_at = self._derived_status(row)
    stats = self._store_stats(row)
    with self._ext_state_lock:
      last_checked = self._ext_last_checked_at
      worker = dict(self._ext_worker_status)
      if retry_at is None and self._ext_auth_retry_at > self.now():
        retry_at = self._ext_auth_retry_at
    with self._ext_test_lock:
      active_id = self._ext_active_test_id
      active_test = self._ext_tests.get(active_id).view() if active_id and active_id in self._ext_tests else None
      test_log = list(self._ext_test_log)
    store_pub = None
    if row is not None:
      default_port = 443 if row['scheme'] == 'https' else 80
      disp_host = f"[{row['host']}]" if ':' in row['host'] else row['host']
      port_part = '' if row['port'] == default_port else f":{row['port']}"
      store_pub = {
        'url': f"{row['scheme']}://{disp_host}{port_part}{row['path']}",
        'scheme': row['scheme'],
        'host': row['host'],
        'port': row['port'],
        'path': row['path'],
        'username': row['username'],
        'password_saved': bool(row['password_sealed']),
        'network': row['network'],
        'address': row['address'],
        'cert_sha256': row['cert_sha256'],
        'cert_fingerprint': webdav.format_fingerprint(row['cert_sha256']) if row['cert_sha256'] else '',
        'move_over_bytes': row['move_over_bytes'],
        'cache_bytes': row['cache_bytes'],
        'mode': row['mode'],
        'problem': row['problem'],
        'created_at': row['created_at'],
        'updated_at': row['updated_at'],
      }
    return {
      'configured': row is not None,
      'store': store_pub,
      'status': status,
      'problem': row['problem'] if row is not None else '',
      'offline_reason': offline_reason,
      'retry_at': retry_at,
      'last_checked_at': last_checked,
      'stats': stats,
      'worker': worker,
      'defaults': {
        'move_over_bytes': DEFAULT_MOVE_OVER_BYTES,
        'cache_bytes': self.default_external_cache_bytes(),
      },
      'active_test': active_test,
      'test_log': test_log,
    }

  # --- Setup test ---

  def _log_test_attempt(self, host, port, outcome):
    entry = {'ts': self.now(), 'host': host, 'port': int(port), 'outcome': outcome}
    with self._ext_test_lock:
      self._ext_test_log.append(entry)
    log.info('external store setup test host=%s port=%d outcome=%s', host, int(port), outcome)

  def _reap_stale_test_locked(self):
    tid = self._ext_active_test_id
    if not tid:
      return
    t = self._ext_tests.get(tid)
    if t is None:
      self._ext_active_test_id = None
      return
    with t.lock:
      if t.state in ('passed', 'failed', 'cancelled'):
        self._ext_active_test_id = None
      elif t.state == 'question' and t.question_at is not None and self.now() - t.question_at > self._ext_question_ttl:
        t.state = 'cancelled'
        t.question = None
        t.error = 'Timed out waiting for your answer.'
        t.error_code = 'test_expired'
        t._password = ''
        t.cond.notify_all()
        self._ext_active_test_id = None

  def _bound_fields_changed(self, existing, parsed_url, username):
    return (
      existing['scheme'] != parsed_url.scheme
      or existing['host'] != parsed_url.host
      or existing['port'] != parsed_url.port
      or existing['path'] != parsed_url.path
      or existing['username'] != username
    )

  def start_external_store_test(self, body):
    """POST /api/v1/admin/external-store/test: start the 6-step setup test in the background."""
    if not isinstance(body, dict):
      raise ApiError(422, 'bad_body', 'expected a JSON object')
    until = self._rate_limit_until()
    if until:
      raise ApiError(429, 'rate_limited',
                     f'The storage is refusing sign-ins for a few minutes. Try again at {_clock_hhmm(until)}.',
                     retry_at=until)
    try:
      parsed = webdav.parse_store_url(body.get('url'))
    except webdav.WebDavError as exc:
      raise ApiError(422, exc.reason, exc.message) from None
    username = _clean_username(body.get('username'))
    raw_password = _clean_password(body.get('password'))
    existing = self._store_row()
    move_over = (existing['move_over_bytes'] if existing else DEFAULT_MOVE_OVER_BYTES) if 'move_over_bytes' not in body else \
      _clean_nonneg_int(body.get('move_over_bytes'), 'move_over_bytes')
    cache_bytes = (existing['cache_bytes'] if existing else self.default_external_cache_bytes()) if 'cache_bytes' not in body else \
      _clean_nonneg_int(body.get('cache_bytes'), 'cache_bytes')

    password_supplied = bool(raw_password)
    if password_supplied:
      password = raw_password
    else:
      if existing is None:
        raise ApiError(422, 'password_required', 'Enter the password.')
      if self._bound_fields_changed(existing, parsed, username):
        raise ApiError(422, 'password_required', 'You changed the connection details, so enter the password again.')
      try:
        password = self._open_store_password(existing, mark_problem=False)
      except KeyUnavailableError:
        raise ApiError(422, 'password_required', 'Enter the password again.') from None

    now = self.now()
    with self._ext_test_lock:
      self._reap_stale_test_locked()
      if self._ext_active_test_id is not None:
        raise ApiError(409, 'test_in_progress', 'Another external storage test is already running.')
      while self._ext_test_times and now - self._ext_test_times[0] >= TEST_RATE_WINDOW_SEC:
        self._ext_test_times.popleft()
      if len(self._ext_test_times) >= TEST_RATE_LIMIT:
        raise ApiError(429, 'too_many_tests', 'Too many storage tests in the last hour. Try again later.')
      self._ext_test_times.append(now)
      tid = secrets.token_hex(16)
      test = _SetupTest(tid, parsed, username, password, password_supplied, move_over, cache_bytes, existing, now)
      self._ext_tests[tid] = test
      if len(self._ext_tests) > 20:
        for old_id in list(self._ext_tests)[:-20]:
          if old_id != tid:
            self._ext_tests.pop(old_id, None)
      self._ext_active_test_id = tid
      t = threading.Thread(target=self._run_setup_test, args=(test,), name='lyra-ext-test', daemon=True)
      test.thread = t
      t.start()
    self._log_test_attempt(parsed.host, parsed.port, 'started')
    return {'test_id': tid, 'test': test.view()}

  def get_external_store_test(self, tid):
    if not _TEST_ID_RE.fullmatch(tid or ''):
      raise ApiError(404, 'no_test', 'unknown storage test')
    with self._ext_test_lock:
      self._reap_stale_test_locked()
      test = self._ext_tests.get(tid)
    if test is None:
      raise ApiError(404, 'no_test', 'unknown storage test')
    return {'test': test.view()}

  def answer_external_store_test(self, tid, body):
    if not _TEST_ID_RE.fullmatch(tid or ''):
      raise ApiError(404, 'no_test', 'unknown storage test')
    if not isinstance(body, dict) or not isinstance(body.get('accept'), bool):
      raise ApiError(422, 'bad_answer', 'accept must be true or false')
    with self._ext_test_lock:
      self._reap_stale_test_locked()
      test = self._ext_tests.get(tid)
    if test is None:
      raise ApiError(404, 'no_test', 'unknown storage test')
    return {'test': test.submit_answer(body['accept'], body.get('password'))}

  def _dav_kwargs(self, *, network='', address='', cert_sha256='', allow_untrusted_probe=False):
    return {
      'expected_network': network,
      'confirmed_address': address,
      'cert_sha256': cert_sha256,
      'loopback_port': self.settings.external_store_loopback_port,
      'lyra_port': self.settings.port,
      'resolver': self._ext_resolver,
      'ssl_context': self._ext_ssl_context,
      'allow_untrusted_probe': allow_untrusted_probe,
    }

  def _verify_moved_sample(self, scheme, host, port, base_path, username, password, folder_id, dav_kw):
    """Claude Rule 1: sample up to 10 'moved' files; check last part exists and 1 random block matches."""
    rows = self.db.all(
      "SELECT sha256, size_bytes, part_bytes, block_hashes FROM remote_files WHERE state='moved' ORDER BY sha256"
    )
    if not rows:
      return 0, 0
    sample = list(rows) if len(rows) <= 10 else random.sample(list(rows), 10)
    found = 0
    blk_sz = self._ext_block_bytes
    for row in sample:
      sha = row['sha256']
      size = row['size_bytes']
      part_sz = row['part_bytes']
      hashes = bytes(row['block_hashes'])
      obj = object_name(folder_id, sha)
      n_parts = _num_parts(size, part_sz)
      n_blocks = _num_blocks(size, blk_sz)
      last_part_idx = n_parts - 1
      rand_blk = random.randrange(n_blocks)
      check_blocks = {rand_blk}
      last_blk = n_blocks - 1
      if (rand_blk * blk_sz) // part_sz != last_part_idx:
        check_blocks.add(last_blk)
      ok = True
      for bidx in sorted(check_blocks):
        b_start = bidx * blk_sz
        b_end = min(size, b_start + blk_sz) - 1
        p_idx = b_start // part_sz
        p_off = b_start - p_idx * part_sz
        p_end = b_end - p_idx * part_sz
        p_path = webdav.join_store_path(base_path, f'{obj}/{_part_name(p_idx)}')
        try:
          resp = webdav.request('GET', scheme, host, port, p_path, username=username, password=password,
                                byte_range=(p_off, p_end), max_response=blk_sz + 1, **dav_kw)
        except webdav.WebDavError as exc:
          if exc.reason in ('unauthorized', 'digest_auth', 'rate_limited', 'redirect',
                            'content_encoding', 'range_ignored', 'bad_content_range', 'certificate', 'network'):
            raise
          ok = False
          break
        if resp.status != 206 or hashlib.sha256(resp.body).digest() != _block_hash(hashes, bidx):
          ok = False
          break
      if ok:
        found += 1
    return found, len(sample)

  def _probe_existing_folder_files(self, scheme, host, port, base_path, username, password, marker, dav_kw):
    """Section 8 ('A folder with files from before'): find missing local .bin attachments by HMAC(folder_id, sha256)."""
    att_root = self.settings.attachments_path
    with self.db.read() as c:
      rows = c.execute(
        'SELECT a.sha256, a.size_bytes, a.storage_relpath FROM attachments a '
        'LEFT JOIN remote_files rf ON rf.sha256=a.sha256 '
        "WHERE a.removed_at IS NULL AND a.storage_relpath LIKE '%.bin' "
        "AND (rf.state IS NULL OR rf.state = 'lost') ORDER BY a.id"
      ).fetchall()
    by_sha = {}
    for r in rows:
      by_sha.setdefault(r['sha256'], {'size': r['size_bytes'], 'rels': []})['rels'].append(r['storage_relpath'])
    missing = [(sha, info['size']) for sha, info in by_sha.items()
               if not any((att_root / rel).is_file() for rel in info['rels'])]
    if not missing:
      return []
    found = []
    part_sz = marker['part_bytes']
    for sha, size in missing:
      obj = object_name(marker['folder_id'], sha)
      p0 = webdav.join_store_path(base_path, f'{obj}/{_part_name(0)}')
      resp = webdav.request('GET', scheme, host, port, p0, username=username, password=password,
                            byte_range=(0, 0), max_response=16, **dav_kw)
      if resp.status == 206 and len(resp.body) == 1:
        found.append((sha, size, obj, part_sz))
    return found

  def _read_and_verify_full_remote(self, scheme, host, port, base_path, username, password, sha, size, obj, part_sz, dav_kw):
    """Read an entire object from WebDAV, verifying SHA-256 and computing 1 MiB block_hashes."""
    blk_sz = self._ext_block_bytes
    n_parts = _num_parts(size, part_sz)
    whole = hashlib.sha256()
    blk_digests = bytearray()
    cur_blk = hashlib.sha256()
    cur_blk_len = 0
    total_read = 0
    for p_idx in range(n_parts):
      want_part = min(part_sz, size - p_idx * part_sz)
      p_path = webdav.join_store_path(base_path, f'{obj}/{_part_name(p_idx)}')
      stream, _k, _d = webdav.open_request('GET', scheme, host, port, p_path, username=username, password=password, **dav_kw)
      with stream:
        if stream.status != 200:
          return None
        part_read = 0
        while True:
          chunk = stream.read_chunk()
          if not chunk:
            break
          part_read += len(chunk)
          if part_read > want_part:
            return None
          whole.update(chunk)
          mv = memoryview(chunk)
          off = 0
          while off < len(mv):
            take = min(blk_sz - cur_blk_len, len(mv) - off)
            cur_blk.update(mv[off:off + take])
            cur_blk_len += take
            off += take
            if cur_blk_len == blk_sz:
              blk_digests.extend(cur_blk.digest())
              cur_blk = hashlib.sha256()
              cur_blk_len = 0
        if part_read != want_part:
          return None
        total_read += part_read
    if total_read != size:
      return None
    if cur_blk_len:
      blk_digests.extend(cur_blk.digest())
    if whole.hexdigest() != sha:
      return None
    return bytes(blk_digests)

  def _run_setup_test(self, test):
    u = test.url
    test_obj_path = ''
    password = ''
    fail_reason = ''
    try:
      # --- Step 1: resolve address ---
      test.set_step('resolve', 'running')
      kind, ips = webdav.resolve_store(
        u.host, u.port, scheme=u.scheme,
        loopback_port=self.settings.external_store_loopback_port,
        lyra_port=self.settings.port,
        resolver=self._ext_resolver,
      )
      test.network = kind
      confirmed_addr = ips[0] if u.scheme == 'http' else ''
      test.address = confirmed_addr
      already_same_net = bool(test.existing and test.existing['network'] == kind
                              and (u.scheme != 'http' or test.existing['address'] == confirmed_addr))
      if not test.password_supplied and test.existing:
        if test.existing['network'] != kind or (u.scheme == 'http' and test.existing['address'] != confirmed_addr):
          test.set_step('resolve', 'failed', detail='The network changed.')
          test.finish_fail('password_required', 'The address network changed, so enter the password again.')
          self._log_test_attempt(u.host, u.port, 'password_required')
          return
      if kind == 'private':
        label = 'Found the server, on your private network'
        test.set_step('resolve', 'done', label=label)
        if not already_same_net:
          q = {
            'kind': 'private_network',
            'network': kind,
            'address': ips[0],
            'plain_http': u.scheme == 'http',
            'tailscale': any(webdav.is_tailscale_address(ip) for ip in ips),
          }
          ans = test.ask(q, self.now, self._ext_question_ttl)
          if not ans:
            self._log_test_attempt(u.host, u.port, 'cancelled')
            return
      elif kind == 'loopback':
        test.set_step('resolve', 'done', label='Found the server, on this machine')
      else:
        test.set_step('resolve', 'done', label='Found the server')

      # --- Step 2: TLS & self-connect check ---
      test.set_step('tls', 'running', label='Plain connection' if u.scheme == 'http' else 'Secure connection')
      cert_sha = ''
      saved_cert = test.existing['cert_sha256'] if (test.existing and not self._bound_fields_changed(test.existing, u, test.username)) else ''
      try:
        sock, _k, dialed = webdav.open_connection(
          u.scheme, u.host, u.port,
          expected_network=kind, confirmed_address=confirmed_addr, cert_sha256=saved_cert,
          loopback_port=self.settings.external_store_loopback_port,
          lyra_port=self.settings.port,
          resolver=self._ext_resolver, ssl_context=self._ext_ssl_context,
          allow_untrusted_probe=(not saved_cert),
        )
        sock.close()
        cert_sha = saved_cert
      except webdav.WebDavError as exc:
        if exc.reason == 'cert_unknown_issuer' and exc.cert_sha256:
          need_pw = not test.password_supplied
          ans = test.ask({
            'kind': 'certificate',
            'sha256': exc.cert_sha256,
            'fingerprint': webdav.format_fingerprint(exc.cert_sha256),
            'changed': False,
            'need_password': need_pw,
          }, self.now, self._ext_question_ttl)
          if not ans:
            self._log_test_attempt(u.host, u.port, 'cancelled')
            return
          cert_sha = exc.cert_sha256
        elif exc.reason == 'certificate' and exc.cert_sha256 and saved_cert and kind in ('private', 'loopback'):
          need_pw = not test.password_supplied
          ans = test.ask({
            'kind': 'certificate',
            'sha256': exc.cert_sha256,
            'fingerprint': webdav.format_fingerprint(exc.cert_sha256),
            'changed': True,
            'need_password': need_pw,
          }, self.now, self._ext_question_ttl)
          if not ans:
            self._log_test_attempt(u.host, u.port, 'cancelled')
            return
          cert_sha = exc.cert_sha256
        else:
          raise
      test.cert_sha256 = cert_sha
      test.set_step('tls', 'done', label='Plain connection' if u.scheme == 'http' else 'Secure connection')

      # --- Step 3: Sign in, check marker & Claude Rule 1 / folder from before ---
      test.set_step('auth', 'running')
      with test.lock:
        password = test._password
      dav_kw = self._dav_kwargs(network=kind, address=confirmed_addr, cert_sha256=cert_sha)
      marker_path = webdav.join_store_path(u.path, MARKER_NAME)
      m_resp = webdav.request('GET', u.scheme, u.host, u.port, marker_path,
                              username=test.username, password=password,
                              max_response=MARKER_MAX_BYTES + 1, **dav_kw)
      remote_marker = None
      marker_corrupt = False
      if m_resp.status == 200:
        try:
          remote_marker = parse_marker(m_resp.body, block_bytes=self._ext_block_bytes)
        except MarkerError:
          marker_corrupt = True
      elif m_resp.status == 404:
        remote_marker = None
      elif m_resp.status == 403:
        raise webdav.WebDavError('write_refused', 'This account does not have permission to read the folder.', status=403)
      else:
        raise webdav.WebDavError('unexpected_status', f'The storage server answered HTTP {m_resp.status}.', status=m_resp.status)

      has_moved = bool(self.db.one("SELECT 1 FROM remote_files WHERE state='moved' LIMIT 1"))
      new_writer = secrets.token_hex(16)
      adopted_rows = []
      part_bytes = self._ext_part_bytes

      if has_moved:
        # Claude Rule 1: when DB has 'moved' files, MUST find Lyra's files BEFORE writing any marker!
        if not test.existing:
          raise webdav.WebDavError('folder', 'Moved files exist without a saved folder identity.')
        folder_id = test.existing['folder_id']
        if remote_marker is not None and remote_marker['folder_id'] != folder_id:
          raise webdav.WebDavError('folder', 'This folder belongs to another Lyra server.')
        found, checked = self._verify_moved_sample(u.scheme, u.host, u.port, u.path, test.username, password, folder_id, dav_kw)
        if found == 0:
          raise webdav.WebDavError('folder', "Lyra's files are not there. Is the disk mounted?")
        if found < checked:
          ans = test.ask({
            'kind': 'missing_files',
            'found': found,
            'checked': checked,
            'missing': checked - found,
          }, self.now, self._ext_question_ttl)
          if not ans:
            self._log_test_attempt(u.host, u.port, 'cancelled')
            return
        if remote_marker is not None:
          part_bytes = remote_marker['part_bytes']
        else:
          pr = self.db.one("SELECT part_bytes FROM remote_files WHERE state='moved' LIMIT 1")
          if pr:
            part_bytes = pr['part_bytes']
      elif remote_marker is not None:
        is_foreign = (not test.existing or remote_marker['folder_id'] != test.existing['folder_id'])
        candidates = self._probe_existing_folder_files(u.scheme, u.host, u.port, u.path, test.username, password, remote_marker, dav_kw)
        if is_foreign or candidates:
          first_verified = None
          for cand in candidates:
            hashes = self._read_and_verify_full_remote(u.scheme, u.host, u.port, u.path, test.username, password,
                                                       cand[0], cand[1], cand[2], cand[3], dav_kw)
            if hashes is not None:
              first_verified = (cand, hashes)
              break
          if first_verified is None:
            if is_foreign:
              raise webdav.WebDavError('folder', 'This folder belongs to another Lyra server.')
          else:
            ans = test.ask({
              'kind': 'existing_folder',
              'count': len(candidates),
              'folder_id': remote_marker['folder_id'],
            }, self.now, self._ext_question_ttl)
            if not ans:
              self._log_test_attempt(u.host, u.port, 'cancelled')
              return
            adopted_rows.append((first_verified[0][0], first_verified[0][1], first_verified[0][3], first_verified[1]))
            for cand in candidates:
              if cand[0] == first_verified[0][0]:
                continue
              hashes = self._read_and_verify_full_remote(u.scheme, u.host, u.port, u.path, test.username, password,
                                                         cand[0], cand[1], cand[2], cand[3], dav_kw)
              if hashes is not None:
                adopted_rows.append((cand[0], cand[1], cand[3], hashes))
            test.recovered_count = len(adopted_rows)
        folder_id = remote_marker['folder_id']
        part_bytes = remote_marker['part_bytes']
      else:
        if marker_corrupt:
          raise webdav.WebDavError('folder', 'The marker file in this folder is damaged.')
        folder_id = test.existing['folder_id'] if test.existing else secrets.token_hex(32)

      # Ensure base folder exists when creating a fresh folder (skip '/' root and already-populated folders).
      if u.path != '/' and remote_marker is None and not has_moved:
        mk_base = webdav.request('MKCOL', u.scheme, u.host, u.port, u.path, username=test.username, password=password, **dav_kw)
        if mk_base.status == 403:
          raise webdav.WebDavError('write_refused', 'This account is not allowed to write to the folder.', status=403)
        if mk_base.status == 507:
          raise webdav.WebDavError('full', 'The external storage is full.', status=507)
        if mk_base.status == 409:
          raise webdav.WebDavError('folder', 'The parent folder does not exist on the storage server.', status=409)
        if mk_base.status not in (200, 201, 204, 405):
          raise webdav.WebDavError('unexpected_status', f'Could not prepare the folder (HTTP {mk_base.status}).', status=mk_base.status)
      test.set_step('auth', 'done', label='Signed in')

      # --- Step 4: Save a full part (64 MiB default) of random bytes and read it back ---
      mb_label = max(1, round(part_bytes / (1024 * 1024)))
      test.set_step('roundtrip', 'running', label=f'Saving a {mb_label} MB test file and reading it back')
      probe_dir = f'_lyra_test_{secrets.token_hex(8)}/'
      test_obj_path = webdav.join_store_path(u.path, probe_dir)
      test_part_path = webdav.join_store_path(u.path, f'{probe_dir}0000')
      mk_t = webdav.request('MKCOL', u.scheme, u.host, u.port, test_obj_path, username=test.username, password=password, **dav_kw)
      if mk_t.status == 403:
        raise webdav.WebDavError('write_refused', 'This account is not allowed to create folders.', status=403)
      if mk_t.status == 507:
        raise webdav.WebDavError('full', 'The external storage is full.', status=507)
      if mk_t.status not in (200, 201, 204, 405):
        raise webdav.WebDavError('unexpected_status', f'Could not create the test folder (HTTP {mk_t.status}).', status=mk_t.status)

      # Stream random bytes deterministically from a fresh per-test seed so we never keep 64 MiB in RAM.
      seed = secrets.token_bytes(32)
      mid_start = part_bytes // 2
      mid_len = min(RANGE_PROBE_BYTES, part_bytes - mid_start)
      mid_end = mid_start + mid_len - 1
      expected_mid = bytearray()
      expected_sha = hashlib.sha256()

      def gen_chunks():
        pos = 0
        counter = 0
        while pos < part_bytes:
          take = min(webdav.SEND_CHUNK, part_bytes - pos)
          # Fast per-chunk PRNG stream from fresh seed (SHAKE-256).
          chunk = hashlib.shake_256(seed + counter.to_bytes(4, 'big')).digest(take)
          counter += 1
          expected_sha.update(chunk)
          # Capture exact slice for Step 5 middle range check.
          ov_start = max(pos, mid_start)
          ov_end = min(pos + take, mid_end + 1)
          if ov_start < ov_end:
            expected_mid.extend(chunk[ov_start - pos:ov_end - pos])
          pos += take
          yield chunk

      t0 = time.monotonic()
      put_t = webdav.request('PUT', u.scheme, u.host, u.port, test_part_path,
                             username=test.username, password=password,
                             body=gen_chunks(), body_len=part_bytes, **dav_kw)
      t1 = time.monotonic()
      if put_t.status == 413:
        raise webdav.WebDavError('too_large', f'The storage server rejected a {mb_label} MB upload (HTTP 413).', status=413)
      if put_t.status == 403:
        raise webdav.WebDavError('write_refused', 'This account is not allowed to upload files.', status=403)
      if put_t.status == 507:
        raise webdav.WebDavError('full', 'The external storage is full.', status=507)
      if put_t.status not in (200, 201, 204):
        raise webdav.WebDavError('unexpected_status', f'Test upload failed (HTTP {put_t.status}).', status=put_t.status)
      test.speed_up_bps = int(part_bytes * 8 / max(0.001, t1 - t0))

      t2 = time.monotonic()
      stream, _k, _d = webdav.open_request('GET', u.scheme, u.host, u.port, test_part_path,
                                           username=test.username, password=password, **dav_kw)
      got_sha = hashlib.sha256()
      got_len = 0
      with stream:
        if stream.status != 200:
          raise webdav.WebDavError('unexpected_status', f'Could not read the test file back (HTTP {stream.status}).', status=stream.status)
        while True:
          chunk = stream.read_chunk()
          if not chunk:
            break
          got_len += len(chunk)
          if got_len > part_bytes:
            raise webdav.WebDavError('answers', 'The storage returned more bytes than uploaded.')
          got_sha.update(chunk)
      t3 = time.monotonic()
      if got_len != part_bytes or got_sha.hexdigest() != expected_sha.hexdigest():
        raise webdav.WebDavError('answers', 'The test file came back with different bytes.')
      test.speed_down_bps = int(part_bytes * 8 / max(0.001, t3 - t2))
      test.set_step('roundtrip', 'done', label=f'Saved a {mb_label} MB test file and read it back')

      # --- Step 5: Read a part from the middle (strict 206 + Content-Range) ---
      test.set_step('range', 'running')
      r_resp = webdav.request('GET', u.scheme, u.host, u.port, test_part_path,
                              username=test.username, password=password,
                              byte_range=(mid_start, mid_end), max_response=mid_len + 1, **dav_kw)
      if r_resp.status != 206 or r_resp.body != bytes(expected_mid):
        raise webdav.WebDavError('answers', 'Range read from the middle of the test file did not match.')
      test.set_step('range', 'done')

      # --- Step 6: Delete the test file and write the marker right before saving ---
      test.set_step('cleanup', 'running')
      d_resp = webdav.request('DELETE', u.scheme, u.host, u.port, test_obj_path,
                              username=test.username, password=password, **dav_kw)
      if d_resp.status not in (200, 202, 204):
        raise webdav.WebDavError('unexpected_status', f'Could not delete the test file (HTTP {d_resp.status}).', status=d_resp.status)
      test_obj_path = ''

      marker_bytes = build_marker(folder_id, new_writer, part_bytes=part_bytes)
      put_m = webdav.request('PUT', u.scheme, u.host, u.port, marker_path,
                             username=test.username, password=password, body=marker_bytes, **dav_kw)
      if put_m.status == 403:
        raise webdav.WebDavError('write_refused', 'This account is not allowed to write to the folder.', status=403)
      if put_m.status == 507:
        raise webdav.WebDavError('full', 'The external storage is full.', status=507)
      if put_m.status not in (200, 201, 204):
        raise webdav.WebDavError('unexpected_status', f'Could not write the folder marker (HTTP {put_m.status}).', status=put_m.status)
      test.set_step('cleanup', 'done')

      # --- Save atomically ---
      now = self.now()
      row_data = {
        'scheme': u.scheme, 'host': u.host, 'port': u.port, 'path': u.path,
        'username': test.username, 'network': kind, 'address': confirmed_addr, 'cert_sha256': cert_sha,
      }
      sealed = self._seal_store_password(row_data, password)
      with self.db.tx() as c:
        created = test.existing['created_at'] if test.existing else now
        c.execute(
          'INSERT OR REPLACE INTO external_store(id, scheme, host, port, path, username, password_sealed, '
          'network, address, cert_sha256, folder_id, writer, move_over_bytes, cache_bytes, mode, problem, created_at, updated_at) '
          "VALUES (1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'on', '', ?, ?)",
          (u.scheme, u.host, u.port, u.path, test.username, sealed, kind, confirmed_addr, cert_sha,
           folder_id, new_writer, test.move_over_bytes, test.cache_bytes, created, now),
        )
        for sha, sz, pb, bhashes in adopted_rows:
          c.execute(
            'INSERT OR REPLACE INTO remote_files(sha256, size_bytes, part_bytes, parts_done, block_hashes, '
            "state, checked_at, moved_at, read_back_at, damaged_at) VALUES (?, ?, ?, ?, ?, 'moved', ?, ?, ?, NULL)",
            (sha, sz, pb, _num_parts(sz, pb), bhashes, now, now, now),
          )
      with self._ext_state_lock:
        self._ext_problem = ''
        self._ext_rate_limit_until = 0.0
        self._ext_rate_limit_strikes = 0
        self._ext_down_until = 0.0
        self._ext_offline_reason = ''
        self._ext_auth_retry_at = 0.0
        self._ext_auth_failures = 0
        self._ext_last_checked_at = now
      self._trim_external_cache(test.cache_bytes)
      self._wake_external_worker()
      test.finish_ok()
      self._log_test_attempt(u.host, u.port, 'passed')
    except webdav.WebDavError as exc:
      fail_reason = exc.reason
      retry_at = None
      msg = exc.message
      if exc.reason == 'rate_limited':
        retry_at = self._record_rate_limit(exc.retry_after)
        msg = f'The storage is refusing sign-ins for a few minutes. Try again at {_clock_hhmm(retry_at)}.'
      for s in test.steps:
        if s['status'] == 'running':
          test.set_step(s['id'], 'failed', detail=msg)
          break
      test.finish_fail(exc.reason, msg, retry_at=retry_at)
      self._log_test_attempt(u.host, u.port, exc.reason)
    except Exception:  # noqa: BLE001 - never leak raw internals or credentials
      fail_reason = 'internal'
      log.exception('unexpected failure in external store setup test')
      for s in test.steps:
        if s['status'] == 'running':
          test.set_step(s['id'], 'failed', detail='Unexpected error during storage test.')
          break
      test.finish_fail('internal', 'Unexpected error during storage test.')
      self._log_test_attempt(u.host, u.port, 'internal')
    finally:
      if test_obj_path and fail_reason not in ('unauthorized', 'rate_limited', 'digest_auth'):
        try:
          pw = password
          if not pw:
            with test.lock:
              pw = test._password
          if pw and test.network:
            dav_kw = self._dav_kwargs(network=test.network, address=test.address, cert_sha256=test.cert_sha256)
            webdav.request('DELETE', u.scheme, u.host, u.port, test_obj_path,
                           username=test.username, password=pw, **dav_kw)
        except Exception:  # noqa: BLE001
          pass
      password = ''
      test.wipe_secret()
      with self._ext_test_lock:
        if self._ext_active_test_id == test.id:
          self._ext_active_test_id = None

  # --- Settings PATCH, actions, and DELETE ---

  def patch_external_store(self, body):
    """PATCH /api/v1/admin/external-store: update move_over_bytes and/or cache_bytes only."""
    if not isinstance(body, dict):
      raise ApiError(422, 'bad_body', 'expected a JSON object')
    allowed = {'move_over_bytes', 'cache_bytes'}
    extra = set(body) - allowed
    if extra:
      raise ApiError(422, 'bad_fields', 'Only move_over_bytes and cache_bytes can be updated without testing.')
    row = self._store_row()
    if row is None:
      raise ApiError(404, 'no_external_store', 'External storage is not configured.')
    move_over = row['move_over_bytes'] if 'move_over_bytes' not in body else _clean_nonneg_int(body['move_over_bytes'], 'move_over_bytes')
    cache_bytes = row['cache_bytes'] if 'cache_bytes' not in body else _clean_nonneg_int(body['cache_bytes'], 'cache_bytes')
    with self.db.tx() as c:
      c.execute('UPDATE external_store SET move_over_bytes=?, cache_bytes=?, updated_at=? WHERE id=1',
                (move_over, cache_bytes, self.now()))
    self._trim_external_cache(cache_bytes)
    self._wake_external_worker()
    return self.external_store_view()

  def _require_room_for_return(self):
    rows = self.db.all("SELECT sha256, size_bytes FROM remote_files WHERE state IN ('copying', 'checked', 'moved')")
    att_root = self.settings.attachments_path
    need_files = 0
    need_bytes = 0
    for r in rows:
      rels = [x[0] for x in self.db.all('SELECT storage_relpath FROM attachments WHERE sha256=? AND removed_at IS NULL', (r['sha256'],))]
      if rels and not all((att_root / rel).is_file() for rel in rels):
        need_files += 1
        need_bytes += r['size_bytes']
    if need_bytes == 0:
      return 0, 0
    view = self.storage_view()
    cache = view.get('cache_bytes', 0)
    quota_room = view['quota_bytes'] - (view['total_bytes'] - cache)
    disk = view['host_disk']['free_bytes']
    room = quota_room
    if disk is not None:
      room = min(room, disk + cache - int(float(self.settings.storage_reserve_gb) * 1024 ** 3))
    needed = 2 * need_bytes
    if needed > room:
      raise ApiError(507, 'storage_full',
                     f'Not enough room to bring the files back. {need_files} files need {needed} bytes here, because backups keep a copy too.',
                     files_count=need_files, total_bytes=need_bytes, needed_bytes=needed, free_bytes=max(0, room))
    return need_files, need_bytes

  def _place_verified_local(self, src_path, dst_path, sha, aid):
    """Hard-link if possible, else copy checked, and apply Daniela's re-check rule."""
    dst_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if dst_path.is_file():
      try:
        h = hashlib.sha256()
        with open(dst_path, 'rb') as fh:
          while chunk := fh.read(1024 * 1024):
            h.update(chunk)
        if h.hexdigest() == sha:
          return True
      except OSError:
        pass
    tmp = dst_path.with_name(f'.put-{secrets.token_hex(6)}.tmp')
    try:
      linked = False
      # Never hard-link into backups/files/ or cache/external/: only between live attachment files.
      att_root = self.settings.attachments_path.resolve()
      try:
        src_path.resolve().relative_to(att_root)
        in_attachments = True
      except ValueError:
        in_attachments = False
      if in_attachments:
        try:
          os.link(src_path, tmp)
          linked = True
        except OSError:
          linked = False
      if not linked:
        h = hashlib.sha256()
        with open(src_path, 'rb') as a, open(tmp, 'wb') as b:
          if hasattr(os, 'fchmod'):
            os.fchmod(b.fileno(), 0o600)
          while chunk := a.read(1024 * 1024):
            h.update(chunk)
            b.write(chunk)
          b.flush()
          os.fsync(b.fileno())
        if h.hexdigest() != sha:
          tmp.unlink(missing_ok=True)
          return False
      os.replace(tmp, dst_path)
    finally:
      tmp.unlink(missing_ok=True)
    # Daniela's rule: re-read the attachment row; if removed in the meantime, delete the file.
    current = self.db.one('SELECT removed_at FROM attachments WHERE id=?', (aid,))
    if current is None or current['removed_at'] is not None:
      dst_path.unlink(missing_ok=True)
    return True

  def _restore_from_cache_to_path(self, sha, size_bytes, block_hashes, dst_path, aid):
    folder = self._ext_cache_dir / sha
    n = _num_blocks(size_bytes, self._ext_block_bytes)
    dst_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = dst_path.with_name(f'.cache-{secrets.token_hex(6)}.tmp')
    try:
      whole = hashlib.sha256()
      with open(tmp, 'wb') as out:
        if hasattr(os, 'fchmod'):
          os.fchmod(out.fileno(), 0o600)
        for i in range(n):
          p = folder / str(i)
          if not p.is_file():
            return False
          data = p.read_bytes()
          if hashlib.sha256(data).digest() != _block_hash(block_hashes, i):
            return False
          whole.update(data)
          out.write(data)
        out.flush()
        os.fsync(out.fileno())
      if whole.hexdigest() != sha:
        return False
      os.replace(tmp, dst_path)
    except OSError:
      return False
    finally:
      tmp.unlink(missing_ok=True)
    current = self.db.one('SELECT removed_at FROM attachments WHERE id=?', (aid,))
    if current is None or current['removed_at'] is not None:
      dst_path.unlink(missing_ok=True)
    return True

  def _give_up_candidates(self):
    """Classify non-'lost' remote_files into (recoverable_locally, truly_lost)."""
    att_root = self.settings.attachments_path
    bk_files = self.settings.db_path.parent / 'backups' / 'files'
    rows = self.db.all("SELECT sha256, size_bytes, block_hashes, state FROM remote_files WHERE state IN ('copying', 'checked', 'moved') ORDER BY sha256")
    recoverable = []
    truly_lost = []
    for r in rows:
      sha = r['sha256']
      atts = self.db.all('SELECT id, storage_relpath FROM attachments WHERE sha256=? AND removed_at IS NULL ORDER BY id', (sha,))
      if not atts:
        recoverable.append((r, 'none', None, []))
        continue
      live_src = None
      for a in atts:
        p = att_root / a['storage_relpath']
        if p.is_file() and p.stat().st_size == r['size_bytes']:
          h = hashlib.sha256()
          with open(p, 'rb') as fh:
            while chunk := fh.read(1024 * 1024):
              h.update(chunk)
          if h.hexdigest() == sha:
            live_src = p
            break
      if live_src is not None:
        recoverable.append((r, 'live', live_src, atts))
        continue
      bk = bk_files / sha[:2] / sha
      if bk.is_file() and bk.stat().st_size == r['size_bytes']:
        h = hashlib.sha256()
        with open(bk, 'rb') as fh:
          while chunk := fh.read(1024 * 1024):
            h.update(chunk)
        if h.hexdigest() == sha:
          recoverable.append((r, 'backup', bk, atts))
          continue
      if self._has_complete_cache(sha, r['size_bytes'], bytes(r['block_hashes'])):
        recoverable.append((r, 'cache', None, atts))
        continue
      truly_lost.append((r, atts))
    return recoverable, truly_lost

  def external_store_action(self, action, body=None):
    """POST /api/v1/admin/external-store/(pause|resume|retry|return|stop-return|give-up)."""
    body = body if isinstance(body, dict) else {}
    row = self._store_row()
    if row is None:
      raise ApiError(404, 'no_external_store', 'External storage is not configured.')
    now = self.now()
    if action == 'pause':
      with self.db.tx() as c:
        c.execute("UPDATE external_store SET mode='paused', updated_at=? WHERE id=1", (now,))
      return self.external_store_view()
    if action == 'stop-return':
      with self.db.tx() as c:
        c.execute("UPDATE external_store SET mode='paused', updated_at=? WHERE id=1", (now,))
      self._set_worker_status(activity='idle', current_filename='', current_done_bytes=0, current_total_bytes=0,
                              files_done=0, files_total=0, bytes_done=0, bytes_total=0)
      return self.external_store_view()
    if action == 'retry':
      until = self._rate_limit_until()
      if until:
        raise ApiError(429, 'rate_limited',
                       f'The storage is refusing sign-ins for a few minutes. Try again at {_clock_hhmm(until)}.',
                       retry_at=until)
      with self._ext_state_lock:
        self._ext_down_until = 0.0
        if self._ext_offline_reason != 'auth_retry':
          self._ext_offline_reason = ''
        self._ext_last_offline_probe_mono = 0.0
      self._wake_external_worker()
      return self.external_store_view()
    if action == 'resume':
      if row['problem'] in ('password', 'certificate', 'network', 'key', 'answers', 'folder'):
        raise ApiError(409, 'needs_setup', 'Update and test the storage settings to fix this problem.')
      until = self._rate_limit_until()
      if until:
        raise ApiError(429, 'rate_limited',
                       f'The storage is refusing sign-ins for a few minutes. Try again at {_clock_hhmm(until)}.',
                       retry_at=until)
      try:
        password = self._open_store_password(row)
      except KeyUnavailableError:
        raise ApiError(409, 'key', 'Enter the password again.') from None
      dav_kw = self._dav_kwargs(network=row['network'], address=row['address'], cert_sha256=row['cert_sha256'])
      # Claude Rule 1: verify up to 10 'moved' files BEFORE writing the marker!
      try:
        found, checked = self._verify_moved_sample(row['scheme'], row['host'], row['port'], row['path'],
                                                   row['username'], password, row['folder_id'], dav_kw)
      except webdav.WebDavError as exc:
        if exc.reason == 'rate_limited':
          u_ts = self._record_rate_limit(exc.retry_after)
          raise ApiError(429, 'rate_limited',
                         f'The storage is refusing sign-ins for a few minutes. Try again at {_clock_hhmm(u_ts)}.',
                         retry_at=u_ts) from None
        raise ApiError(502, exc.reason, exc.message) from None
      if checked > 0:
        if found == 0:
          raise ApiError(409, 'files_not_found', "Lyra's files are not there. Is the disk mounted?")
        if found < checked and not body.get('confirm_missing'):
          raise ApiError(409, 'partial_files_missing',
                         f'{checked - found} of {checked} checked files were not found on the storage.',
                         found=found, checked=checked, missing=checked - found)
      # Write a new writer into the marker (also repairs missing/cut-off marker).
      new_writer = secrets.token_hex(16)
      marker_path = webdav.join_store_path(row['path'], MARKER_NAME)
      part_row = self.db.one('SELECT part_bytes FROM remote_files LIMIT 1')
      pb = part_row['part_bytes'] if part_row else self._ext_part_bytes
      try:
        webdav.request('MKCOL', row['scheme'], row['host'], row['port'], row['path'],
                       username=row['username'], password=password, **dav_kw)
        put_m = webdav.request('PUT', row['scheme'], row['host'], row['port'], marker_path,
                               username=row['username'], password=password,
                               body=build_marker(row['folder_id'], new_writer, part_bytes=pb), **dav_kw)
      except webdav.WebDavError as exc:
        if exc.reason == 'rate_limited':
          u_ts = self._record_rate_limit(exc.retry_after)
          raise ApiError(429, 'rate_limited',
                         f'The storage is refusing sign-ins for a few minutes. Try again at {_clock_hhmm(u_ts)}.',
                         retry_at=u_ts) from None
        raise ApiError(502, exc.reason, exc.message) from None
      if put_m.status == 403:
        self._set_store_problem('write_refused')
        raise ApiError(403, 'write_refused', 'This account is not allowed to write to the folder.')
      if put_m.status == 507:
        self._set_store_problem('full')
        raise ApiError(507, 'full', 'The external storage is full.')
      if put_m.status not in (200, 201, 204):
        raise ApiError(502, 'marker_write_failed', f'Could not update the folder marker (HTTP {put_m.status}).')
      with self.db.tx() as c:
        c.execute("UPDATE external_store SET writer=?, mode='on', problem='', updated_at=? WHERE id=1", (new_writer, now))
      with self._ext_state_lock:
        self._ext_problem = ''
        self._ext_down_until = 0.0
        self._ext_offline_reason = ''
        self._ext_auth_retry_at = 0.0
        self._ext_auth_failures = 0
        self._ext_rate_limit_strikes = 0
        self._ext_last_checked_at = now
      self._wake_external_worker()
      return self.external_store_view()
    if action == 'return':
      if row['problem'] in ('password', 'certificate', 'network', 'key', 'answers', 'folder'):
        raise ApiError(409, 'needs_setup', 'Fix the connection problem before bringing files back.')
      self._require_room_for_return()
      all_rem = self.db.all("SELECT size_bytes FROM remote_files WHERE state != 'lost'")
      with self.db.tx() as c:
        c.execute("UPDATE external_store SET mode='returning', updated_at=? WHERE id=1", (now,))
      self._set_worker_status(
        activity='returning', current_filename='', current_done_bytes=0, current_total_bytes=0,
        files_done=0, files_total=len(all_rem), bytes_done=0, bytes_total=sum(r['size_bytes'] for r in all_rem),
      )
      self._wake_external_worker()
      return self.external_store_view()
    if action == 'give-up':
      recoverable, truly_lost = self._give_up_candidates()
      want = len(truly_lost)
      got = body.get('confirm_count')
      if type(got) is not int or got != want:
        raise ApiError(422, 'bad_confirm_count', f'Type {want} to confirm.', expected_count=want)
      att_root = self.settings.attachments_path
      recovered_shas = []
      for r, src_kind, src_path, atts in recoverable:
        sha = r['sha256']
        ok = True
        for a in atts:
          dst = att_root / a['storage_relpath']
          if src_kind in ('live', 'backup'):
            if not self._place_verified_local(src_path, dst, sha, a['id']):
              ok = False
              break
          elif src_kind == 'cache':
            if not self._restore_from_cache_to_path(sha, r['size_bytes'], bytes(r['block_hashes']), dst, a['id']):
              ok = False
              break
        if ok:
          recovered_shas.append(sha)
        else:
          truly_lost.append((r, atts))
      with self.db.tx() as c:
        for sha in recovered_shas:
          c.execute('DELETE FROM remote_files WHERE sha256=?', (sha,))
        for r, _atts in truly_lost:
          c.execute("UPDATE remote_files SET state='lost', damaged_at=NULL WHERE sha256=?", (r['sha256'],))
        c.execute("UPDATE external_store SET mode='paused', updated_at=? WHERE id=1", (now,))
      view = self.external_store_view()
      view['give_up'] = {'recovered_count': len(recovered_shas), 'lost_count': len(truly_lost)}
      return view
    raise ApiError(404, 'unknown_action', 'unknown external storage action')

  def delete_external_store(self):
    """DELETE /api/v1/admin/external-store: only when no non-'lost' file remains on the storage."""
    row = self._store_row()
    if row is None:
      raise ApiError(404, 'no_external_store', 'External storage is not configured.')
    active = self.db.one("SELECT count(*) FROM remote_files WHERE state != 'lost'")[0]
    if active:
      raise ApiError(409, 'files_still_remote',
                     f'Bring the {active} files back first, or mark the storage as lost.')
    with self.db.tx() as c:
      deletes = [dict(r) for r in c.execute('SELECT object_name, size_bytes, queued_at, tries FROM store_deletes ORDER BY object_name')]
      c.execute('DELETE FROM store_deletes')
      c.execute('DELETE FROM external_store WHERE id=1')
    self._clear_external_cache()
    with self._ext_state_lock:
      self._ext_problem = ''
      self._ext_down_until = 0.0
      self._ext_offline_reason = ''
      self._ext_auth_retry_at = 0.0
      self._ext_auth_failures = 0
      self._ext_rate_limit_strikes = 0
      self._ext_rate_limit_until = 0.0
      self._ext_last_checked_at = None
    with self._ext_auth_lock:
      self._ext_auth_proven_until = 0.0
    return {
      'removed': True,
      'objects_to_delete': deletes,
      'remaining_objects_count': len(deletes),
      'external_store': self.external_store_view(),
    }

  # --- 4. Lockout coordinator, connection pool & marker check (Commit 2) -----------------------------------------

  def _mark_down(self, reason='unreachable', *, fast_fail=True):
    now = self.now()
    with self._ext_state_lock:
      self._ext_offline_reason = reason
      if fast_fail:
        self._ext_down_until = max(self._ext_down_until, now + self._ext_down_fast_fail_sec)
      self._ext_last_checked_at = now

  def _mark_up(self):
    now = self.now()
    with self._ext_state_lock:
      self._ext_rate_limit_strikes = 0
      self._ext_auth_failures = 0
      self._ext_auth_retry_at = 0.0
      self._ext_down_until = 0.0
      if self._ext_offline_reason != 'marker_missing':
        self._ext_offline_reason = ''
      self._ext_last_checked_at = now

  def _handle_password_401(self):
    """Spec 3.5: stop everything on confirmed 401; retry once after 10 min, then Needs you ('password')."""
    now = self.now()
    escalate = False
    with self._ext_state_lock:
      self._ext_auth_failures += 1
      self._ext_last_checked_at = now
      if self._ext_auth_failures >= 2:
        escalate = True
        self._ext_problem = 'password'
        self._ext_auth_retry_at = 0.0
        self._ext_offline_reason = ''
      else:
        self._ext_auth_retry_at = now + self._ext_auth_retry_sec
        self._ext_offline_reason = 'auth_retry'
    if escalate:
      self._set_store_problem('password')

  def _record_file_backoff(self, sha):
    now = self.now()
    with self._ext_state_lock:
      strikes, _prev = self._ext_file_backoff.get(sha, (0, 0.0))
      delay = FILE_BACKOFF_STEPS[min(strikes, len(FILE_BACKOFF_STEPS) - 1)]
      self._ext_file_backoff[sha] = (strikes + 1, now + delay)

  def _clear_file_backoff(self, sha):
    with self._ext_state_lock:
      self._ext_file_backoff.pop(sha, None)

  def _file_in_backoff(self, sha, now):
    with self._ext_state_lock:
      entry = self._ext_file_backoff.get(sha)
      return bool(entry and entry[1] > now)

  def _set_worker_status(self, **kw):
    with self._ext_state_lock:
      self._ext_worker_status.update(kw)

  @contextmanager
  def _reader_storage_slot(self, pid):
    """15 concurrent reader connections total, max 4 per person; wait up to 10 s then 503."""
    deadline = time.monotonic() + self._ext_reader_slot_wait_sec
    with self._ext_pool_cond:
      while (self._ext_readers_active >= MAX_READER_CONNS
             or self._ext_readers_by_pid.get(pid, 0) >= MAX_PER_PERSON_CONNS):
        left = deadline - time.monotonic()
        if left <= 0:
          raise ApiError(503, 'attachment_unavailable', 'Temporarily unavailable')
        self._ext_pool_cond.wait(min(left, 0.5))
      self._ext_readers_active += 1
      self._ext_readers_by_pid[pid] = self._ext_readers_by_pid.get(pid, 0) + 1
    try:
      yield
    finally:
      with self._ext_pool_cond:
        self._ext_readers_active -= 1
        cur = self._ext_readers_by_pid.get(pid, 1) - 1
        if cur <= 0:
          self._ext_readers_by_pid.pop(pid, None)
        else:
          self._ext_readers_by_pid[pid] = cur
        self._ext_pool_cond.notify_all()

  def _yield_to_readers(self):
    """Spec 4: before each part, worker yields while any reader is reading from storage (up to 5 min)."""
    deadline = time.monotonic() + self._ext_worker_yield_max_sec
    with self._ext_pool_cond:
      while self._ext_readers_active > 0 and not self._ext_worker_stop.is_set():
        left = deadline - time.monotonic()
        if left <= 0:
          break
        self._ext_pool_cond.wait(min(left, 0.5))

  def _store_blocked_reason(self, row, *, is_worker=False, allow_auth_retry_due=False, is_write=False, is_delete=False):
    if row is None:
      return 'off'
    now = self.now()
    with self._ext_state_lock:
      eff_problem = self._ext_problem or row['problem']
      if eff_problem in BLOCKING_READ_PROBLEMS:
        return eff_problem
      if is_write and eff_problem in BLOCKING_WRITE_PROBLEMS:
        return eff_problem
      if is_delete and eff_problem in BLOCKING_DELETE_PROBLEMS:
        return eff_problem
      if self._ext_rate_limit_until > now:
        return 'rate_limited'
      if self._ext_auth_retry_at > now:
        return 'auth_retry'
      if not allow_auth_retry_due and self._ext_auth_retry_at > 0 and self._ext_auth_failures > 0 and not is_worker:
        # Let the probe run (either worker or single-flight reader) when retry_at has elapsed.
        pass
      if not is_worker and self._ext_down_until > now:
        return 'offline'
    return ''

  def _probe_marker_direct(self, row, password):
    """Single marker GET used inside the 401 settlement coordinator (caller holds _ext_401_hold)."""
    dav_kw = self._dav_kwargs(network=row['network'], address=row['address'], cert_sha256=row['cert_sha256'])
    marker_path = webdav.join_store_path(row['path'], MARKER_NAME)
    return webdav.request('GET', row['scheme'], row['host'], row['port'], marker_path,
                          username=row['username'], password=password,
                          max_response=MARKER_MAX_BYTES + 1, **dav_kw)

  def _ext_open(self, row, method, rel_path, *, body=None, body_len=None, byte_range=None,
                is_worker=False, is_marker=False):
    """Execute one WebDAV request through the auth-proven, max-3-header-wait, and 401/429/problem coordinator.

    Waiting for one of the 3 header-wait turns or single-flight probe happens AFTER _reader_storage_slot so it
    never counts toward the 10 s slot wait (Claude Smaller Point 1).
    Returns (WebDavStream, None) on HTTP response, or raises webdav.WebDavError.
    """
    is_write = method in ('MKCOL', 'PUT')
    is_delete = method == 'DELETE'
    blocked = self._store_blocked_reason(row, is_worker=is_worker, is_write=is_write, is_delete=is_delete)
    if blocked:
      raise webdav.WebDavError(blocked, 'External storage is currently unavailable.')
    try:
      password = self._open_store_password(row)
    except KeyUnavailableError:
      raise webdav.WebDavError('key', 'Sealing key unavailable.') from None

    # Acquire header-wait gate (single-flight when unproven, max 3 readers waiting for headers, halt on 401 hold).
    am_probe = False
    gate_held = False

    def _release_gate_locked(*, mark_proven=False):
      nonlocal gate_held
      if not gate_held:
        return
      gate_held = False
      self._ext_inflight -= 1
      if not is_worker:
        self._ext_reader_head_waiting -= 1
      if am_probe:
        self._ext_probing_auth = False
      if mark_proven:
        self._ext_auth_proven_until = time.monotonic() + self._ext_auth_proven_sec
      self._ext_auth_cond.notify_all()

    with self._ext_auth_cond:
      while True:
        blocked = self._store_blocked_reason(row, is_worker=is_worker, is_write=is_write, is_delete=is_delete)
        if blocked:
          raise webdav.WebDavError(blocked, 'External storage is currently unavailable.')
        proven = time.monotonic() < self._ext_auth_proven_until
        need_wait = (
          self._ext_401_hold
          or (not proven and (self._ext_probing_auth or self._ext_inflight > 0))
          or (not is_worker and self._ext_reader_head_waiting >= MAX_HEAD_WAIT_READERS)
        )
        if not need_wait:
          break
        self._ext_auth_cond.wait(0.25)
      if time.monotonic() >= self._ext_auth_proven_until:
        self._ext_probing_auth = True
        am_probe = True
      self._ext_inflight += 1
      if not is_worker:
        self._ext_reader_head_waiting += 1
      gate_held = True

    try:
      dav_kw = self._dav_kwargs(network=row['network'], address=row['address'], cert_sha256=row['cert_sha256'])
      full_path = webdav.join_store_path(row['path'], rel_path)
      stream = None
      exc_caught = None
      try:
        stream, _kind, _dialed = webdav.open_request(
          method, row['scheme'], row['host'], row['port'], full_path,
          username=row['username'], password=password,
          body=body, body_len=body_len, byte_range=byte_range, **dav_kw,
        )
      except webdav.WebDavError as exc:
        exc_caught = exc

      # Classify response / error BEFORE waking waiters so woken threads immediately see updated block state.
      if exc_caught is None:
        st = stream.status
        if st == 503:
          stream.close()
          self._mark_down('unreachable')
          with self._ext_auth_cond:
            _release_gate_locked(mark_proven=False)
          raise webdav.WebDavError('unreachable', 'Storage returned HTTP 503.', status=503)
        if st == 507:
          stream.close()
          self._set_store_problem('full')
          with self._ext_auth_cond:
            _release_gate_locked(mark_proven=False)
          raise webdav.WebDavError('full', 'Storage is full (HTTP 507).', status=507)
        if st == 403 and (is_write or is_delete):
          stream.close()
          self._set_store_problem('write_refused')
          with self._ext_auth_cond:
            _release_gate_locked(mark_proven=False)
          raise webdav.WebDavError('write_refused', 'Storage refused write (HTTP 403).', status=403)
        is_5xx = 500 <= st < 600
        if not is_5xx:
          self._mark_up()
        with self._ext_auth_cond:
          _release_gate_locked(mark_proven=(not is_5xx))
        return stream

      # Error path.
      reason = exc_caught.reason
      if reason == 'unauthorized':
        # Claude Rule 2b: start nothing new, wait for in-flight requests; if >=2 got 401 -> password; else probe marker once.
        coordinate = False
        with self._ext_auth_cond:
          self._ext_auth_proven_until = 0.0
          self._ext_inflight_401s += 1
          if not self._ext_401_hold:
            self._ext_401_hold = True
            coordinate = True
          _release_gate_locked(mark_proven=False)
          if coordinate:
            wait_deadline = time.monotonic() + max(5.0, float(webdav.HEAD_TIMEOUT))
            while self._ext_inflight > 0:
              left = wait_deadline - time.monotonic()
              if left <= 0:
                break
              self._ext_auth_cond.wait(min(left, 0.25))
            total_401 = self._ext_inflight_401s
        if coordinate:
          file_only = False
          try:
            if total_401 >= 2 or is_marker:
              self._handle_password_401()
            else:
              try:
                m_resp = self._probe_marker_direct(row, password)
              except webdav.WebDavError as m_exc:
                if m_exc.reason == 'unauthorized':
                  self._handle_password_401()
                elif m_exc.reason == 'rate_limited':
                  self._record_rate_limit(m_exc.retry_after)
                elif m_exc.reason == 'digest_auth':
                  self._set_store_problem('password')
                elif m_exc.reason in ('certificate', 'network'):
                  self._set_store_problem(m_exc.reason)
                elif m_exc.reason in ('redirect', 'content_encoding', 'range_ignored', 'bad_content_range'):
                  self._set_store_problem('answers')
                else:
                  self._mark_down('unreachable')
              else:
                if m_resp.status == 200:
                  file_only = True
                  self._mark_up()
                elif m_resp.status == 404:
                  self._mark_down('marker_missing', fast_fail=False)
                else:
                  self._mark_down('unreachable')
          finally:
            with self._ext_auth_cond:
              if file_only:
                self._ext_auth_proven_until = time.monotonic() + self._ext_auth_proven_sec
              self._ext_inflight_401s = 0
              self._ext_401_hold = False
              self._ext_auth_cond.notify_all()
          if file_only:
            raise webdav.WebDavError('file_401', 'File access refused by storage.', status=401)
          raise exc_caught
        else:
          with self._ext_auth_cond:
            while self._ext_401_hold:
              self._ext_auth_cond.wait(0.25)
          raise exc_caught

      # Non-401 WebDavError: classify before releasing gate so woken waiters see updated block state.
      if reason == 'rate_limited':
        self._record_rate_limit(exc_caught.retry_after)
      elif reason == 'digest_auth':
        self._set_store_problem('password')
      elif reason in ('certificate', 'network'):
        self._set_store_problem(reason)
      elif reason in ('redirect', 'content_encoding', 'range_ignored', 'bad_content_range'):
        self._set_store_problem('answers')
      elif reason in ('unreachable', 'timeout', 'dns', 'blocked_address'):
        self._mark_down('unreachable')
      with self._ext_auth_cond:
        _release_gate_locked(mark_proven=False)
      raise exc_caught
    finally:
      if gate_held:
        with self._ext_auth_cond:
          _release_gate_locked(mark_proven=False)

  def _ext_request(self, row, method, rel_path, *, max_response=65536, **kw):
    stream = self._ext_open(row, method, rel_path, **kw)
    with stream:
      data = stream.read_all(max_bytes=max_response) if method == 'GET' else b''
      return webdav.WebDavResponse(stream.status, stream.headers, data)

  def _check_marker(self, row, *, for_write=False, throttle_after_404=False, is_worker=False):
    """Read and validate lyra-store.json.

    Returns 'ok', 'marker_missing', 'folder', 'writer', or 'offline'.
    """
    if throttle_after_404:
      with self._ext_state_lock:
        if (not self._ext_offline_reason
            and time.monotonic() - self._ext_last_marker_ok_mono < MARKER_404_THROTTLE_SEC):
          return 'ok'
    try:
      resp = self._ext_request(row, 'GET', MARKER_NAME, max_response=MARKER_MAX_BYTES + 1,
                               is_worker=is_worker, is_marker=True)
    except webdav.WebDavError as exc:
      if exc.reason in ('folder', 'writer'):
        return exc.reason
      return 'offline'
    if resp.status == 404:
      self._mark_down('marker_missing', fast_fail=False)
      return 'marker_missing'
    if resp.status != 200:
      self._mark_down('unreachable')
      return 'offline'
    try:
      m = parse_marker(resp.body, block_bytes=self._ext_block_bytes)
    except MarkerError:
      self._mark_down('marker_missing', fast_fail=False)
      return 'marker_missing'
    if m['folder_id'] != row['folder_id']:
      self._set_store_problem('folder')
      return 'folder'
    if for_write and m['writer'] != row['writer']:
      self._set_store_problem('writer')
      return 'writer'
    with self._ext_state_lock:
      self._ext_last_marker_ok_mono = time.monotonic()
      if self._ext_offline_reason == 'marker_missing':
        self._ext_offline_reason = ''
      self._ext_last_checked_at = self.now()
    return 'ok'

  # --- 5. Block cache (0700 dirs, 0600 files, atomic rename in same dir) -----------------------------------------

  def _cache_block_path(self, sha, block_idx):
    if not _HEX64.fullmatch(sha or '') or type(block_idx) is not int or block_idx < 0:
      raise ValueError('invalid cache block coordinates')
    return self._ext_cache_dir / sha / str(block_idx)

  def _read_cache_block(self, sha, block_idx, want_hash, want_len):
    p = self._cache_block_path(sha, block_idx)
    try:
      data = p.read_bytes()
    except OSError:
      return None
    if len(data) != want_len or hashlib.sha256(data).digest() != want_hash:
      try:
        p.unlink(missing_ok=True)
      except OSError:
        pass
      return None
    try:
      os.utime(p, None)
    except OSError:
      pass
    return data

  def _write_cache_block(self, sha, block_idx, data, cache_limit):
    if cache_limit <= 0:
      return
    try:
      p = self._cache_block_path(sha, block_idx)
      self._ext_cache_dir.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
      self._ext_cache_dir.mkdir(mode=0o700, exist_ok=True)
      p.parent.mkdir(mode=0o700, exist_ok=True)
      tmp = p.parent / f'.b-{block_idx}-{secrets.token_hex(4)}.tmp'
      fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
      try:
        with os.fdopen(fd, 'wb') as fh:
          if hasattr(os, 'fchmod'):
            os.fchmod(fh.fileno(), 0o600)
          fh.write(data)
        os.replace(tmp, p)
      except BaseException:
        tmp.unlink(missing_ok=True)
        raise
      self._trim_external_cache(cache_limit)
    except OSError:
      # Spec 5: a full disk or write error never stops a read.
      return

  def evict_external_cache_bytes(self, need_bytes):
    """Free up to need_bytes from oldest-used cache blocks so uploads can use cache space first."""
    used = self.external_cache_bytes()
    if used <= 0 or need_bytes <= 0:
      return 0
    return self._trim_external_cache(max(0, used - int(need_bytes)))

  # --- 6. Streaming reads & metadata availability probe (Spec section 5) -----------------------------------------

  def _read_backup_block(self, sha, block_idx, want_hash, want_len):
    blk_sz = self._ext_block_bytes
    bk = self.settings.db_path.parent / 'backups' / 'files' / sha[:2] / sha
    try:
      with open(bk, 'rb') as fh:
        fh.seek(block_idx * blk_sz)
        data = fh.read(want_len)
    except OSError:
      return None
    if len(data) != want_len or hashlib.sha256(data).digest() != want_hash:
      return None
    return data

  def _read_remote_block_from_stream(self, stream, want_len):
    buf = bytearray()
    while len(buf) < want_len:
      chunk = stream.read_chunk(want_len - len(buf))
      if not chunk:
        raise webdav.WebDavError('unreachable', 'Unexpected EOF reading block from storage.')
      buf.extend(chunk)
    return bytes(buf)

  def _fetch_single_block_remote(self, row, rrow, bidx, want_hash, want_len, *, is_worker=False):
    blk_sz = self._ext_block_bytes
    part_sz = rrow['part_bytes']
    b_start = bidx * blk_sz
    p_idx = b_start // part_sz
    p_off = b_start - p_idx * part_sz
    p_end = p_off + want_len - 1
    obj = object_name(row['folder_id'], rrow['sha256'])
    rel = f'{obj}/{_part_name(p_idx)}'
    stream = self._ext_open(row, 'GET', rel, byte_range=(p_off, p_end), is_worker=is_worker)
    with stream:
      if stream.status == 404 or stream.status == 403:
        m_st = self._check_marker(row, throttle_after_404=(stream.status == 404), is_worker=is_worker)
        if m_st == 'ok':
          raise ApiError(502, 'attachment_damaged', "Can't be opened", cause='missing')
        raise ApiError(503, 'attachment_unavailable', 'Temporarily unavailable')
      if stream.status != 206:
        m_st = self._check_marker(row, is_worker=is_worker)
        if m_st == 'ok':
          raise ApiError(503, 'attachment_unavailable', 'Temporarily unavailable')
        raise ApiError(503, 'attachment_unavailable', 'Temporarily unavailable')
      data = self._read_remote_block_from_stream(stream, want_len)
      if hashlib.sha256(data).digest() != want_hash:
        return None
      return data

  def check_external_availability(self, row, pid=None):
    """Used by GET /api/v1/attachments/<id>?metadata=1 (and Owner 304) when local file is absent.

    Returns True or raises neutral ApiError (503 / 502 / 410) with zero storage/host wording.
    """
    if (self.settings.attachments_path / row['storage_relpath']).is_file():
      return True
    rrow = self.db.one('SELECT * FROM remote_files WHERE sha256=?', (row['sha256'],))
    if rrow is None:
      raise ApiError(410, 'attachment_gone', 'No longer available')
    if rrow['state'] == 'lost':
      raise ApiError(410, 'attachment_gone', 'No longer available', cause='lost')
    sha = rrow['sha256']
    blk_sz = self._ext_block_bytes
    hashes = bytes(rrow['block_hashes'])
    w0 = min(blk_sz, rrow['size_bytes'])
    h0 = _block_hash(hashes, 0)
    # Local backup copy or complete cache can serve even while external storage is offline!
    bk = self.settings.db_path.parent / 'backups' / 'files' / sha[:2] / sha
    if bk.is_file() and self._read_backup_block(sha, 0, h0, w0) is not None:
      return True
    if rrow['state'] not in ('checked', 'moved'):
      raise ApiError(410, 'attachment_gone', 'No longer available')
    if self._has_complete_cache_fast(sha, rrow['size_bytes']) and self._read_cache_block(sha, 0, h0, w0) is not None:
      return True
    store = self._store_row()
    if store is None or store['problem'] in BLOCKING_READ_PROBLEMS:
      raise ApiError(503, 'attachment_unavailable', 'Temporarily unavailable')
    now = self.now()
    with self._ext_state_lock:
      if self._ext_problem in BLOCKING_READ_PROBLEMS:
        raise ApiError(503, 'attachment_unavailable', 'Temporarily unavailable')
      if self._ext_rate_limit_until > now or self._ext_auth_retry_at > now or self._ext_down_until > now:
        raise ApiError(503, 'attachment_unavailable', 'Temporarily unavailable')
      was_offline = bool(self._ext_offline_reason)
    need_remote_block0 = self._read_cache_block(sha, 0, h0, w0) is None
    if was_offline or (rrow['damaged_at'] is None and need_remote_block0):
      with self._reader_storage_slot(0 if pid is None else pid):
        if was_offline:
          m_st = self._check_marker(store, throttle_after_404=False, is_worker=False)
          if m_st != 'ok':
            raise ApiError(503, 'attachment_unavailable', 'Temporarily unavailable')
        if rrow['damaged_at'] is not None:
          raise ApiError(502, 'attachment_damaged', "Can't be opened", cause='damaged')
        if need_remote_block0 and self._read_cache_block(sha, 0, h0, w0) is None:
          try:
            data = self._fetch_single_block_remote(store, rrow, 0, h0, w0, is_worker=False)
            if data is None:
              data = self._fetch_single_block_remote(store, rrow, 0, h0, w0, is_worker=False)
            if data is None:
              raise ApiError(502, 'attachment_damaged', "Can't be opened", cause='damaged')
            self._write_cache_block(sha, 0, data, store['cache_bytes'])
          except webdav.WebDavError as exc:
            if exc.reason == 'file_401':
              raise ApiError(502, 'attachment_damaged', "Can't be opened", cause='missing') from None
            raise ApiError(503, 'attachment_unavailable', 'Temporarily unavailable') from None
      return True
    if rrow['damaged_at'] is not None:
      raise ApiError(502, 'attachment_damaged', "Can't be opened", cause='damaged')
    return True

  def _resurrect_lost_on_send(self, c, sha, src_path):
    """Spec 4 + Claude Smaller Point 3: sending a 'lost' file again restores old cards even with no storage connected."""
    rrow = c.execute("SELECT size_bytes FROM remote_files WHERE sha256=? AND state='lost'", (sha,)).fetchone()
    if rrow is None:
      return
    att_root = self.settings.attachments_path
    old_atts = c.execute(
      'SELECT id, storage_relpath FROM attachments WHERE sha256=? AND removed_at IS NULL ORDER BY id', (sha,)
    ).fetchall()
    # Files first (hard-link when possible, else verified copy), then delete the 'lost' row in this same tx.
    for a in old_atts:
      dst = att_root / a['storage_relpath']
      if dst == src_path or dst.is_file():
        continue
      dst.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
      tmp = dst.with_name(f'.res-{secrets.token_hex(6)}.tmp')
      try:
        try:
          os.link(src_path, tmp)
        except OSError:
          with open(src_path, 'rb') as sf, open(tmp, 'wb') as df:
            if hasattr(os, 'fchmod'):
              os.fchmod(df.fileno(), 0o600)
            while chunk := sf.read(1024 * 1024):
              df.write(chunk)
            df.flush()
            os.fsync(df.fileno())
        os.replace(tmp, dst)
      finally:
        tmp.unlink(missing_ok=True)
    c.execute("DELETE FROM remote_files WHERE sha256=? AND state='lost'", (sha,))

  def _write_to_client_with_stall_release(self, h, data, on_stall):
    """Write block slice to browser socket in 64 KiB chunks using atomic sock.send().

    Spec 3.6: if browser takes nothing for CLIENT_STALL_TIMEOUT_SEC (20 s, e.g. paused video),
    invoke on_stall() immediately to release the WebDAV connection & pool slot, then finish writing
    the in-memory slice so unpausing resumes seamlessly at the next block with zero byte duplication.
    """
    sock = getattr(h, 'connection', None)
    if sock is None or not hasattr(sock, 'send'):
      h.wfile.write(data)
      return False
    h.wfile.flush()
    orig_timeout = sock.gettimeout()
    stalled = False
    mv = memoryview(data)
    pos = 0
    total = len(mv)
    try:
      while pos < total:
        chunk = mv[pos:pos + STREAM_WRITE_CHUNK]
        if not stalled:
          sock.settimeout(self._ext_client_stall_sec)
        try:
          n = sock.send(chunk)
          if n <= 0:
            raise OSError('client socket closed')
          pos += n
        except (socket.timeout, TimeoutError):
          if not stalled:
            stalled = True
            on_stall()
            sock.settimeout(orig_timeout)
          else:
            raise
    finally:
      try:
        sock.settimeout(orig_timeout)
      except OSError:
        pass
    return stalled

  def stream_external_file(self, ctx, row, first, last, on_first_ready, recheck_fn, recheck_sec):
    """Stream bytes [first..last] from backup -> cache -> external WebDAV with per-1MiB SHA-256 verification.

    First block is fetched and verified BEFORE calling on_first_ready() (headers).
    All API errors raised before headers are neutral (zero host/path/storage words).
    """
    rrow = self.db.one('SELECT * FROM remote_files WHERE sha256=?', (row['sha256'],))
    if rrow is None:
      raise ApiError(410, 'attachment_gone', 'No longer available')
    if rrow['state'] == 'lost':
      raise ApiError(410, 'attachment_gone', 'No longer available', cause='lost')
    sha = rrow['sha256']
    size = rrow['size_bytes']
    part_sz = rrow['part_bytes']
    hashes = bytes(rrow['block_hashes'])
    blk_sz = self._ext_block_bytes
    can_use_remote = rrow['state'] in ('checked', 'moved')
    store = self._store_row() if can_use_remote else None
    cache_limit = store['cache_bytes'] if store is not None else self.default_external_cache_bytes()

    b_first = first // blk_sz
    b_last = last // blk_sz
    headers_sent = False
    checked_at = time.monotonic()
    h = ctx.h
    pid = ctx.principal['id']

    # Group contiguous blocks that aren't locally available (backup/cache) inside the same WebDAV part
    # so we issue ONE continuous Range GET per run (Spec 1b & 5).
    bidx = b_first
    try:
      while bidx <= b_last:
        want_len = min(blk_sz, size - bidx * blk_sz)
        want_hash = _block_hash(hashes, bidx)

        # 1) Backup copy (block-verified) -> 2) Cache (block-verified)
        block_data = self._read_backup_block(sha, bidx, want_hash, want_len)
        if block_data is None:
          block_data = self._read_cache_block(sha, bidx, want_hash, want_len)

        if block_data is not None:
          if not headers_sent:
            on_first_ready()
            headers_sent = True
          s_off = max(first, bidx * blk_sz) - bidx * blk_sz
          e_off = min(last, bidx * blk_sz + want_len - 1) - bidx * blk_sz + 1
          h.wfile.write(block_data[s_off:e_off])
          bidx += 1
          if bidx <= b_last and time.monotonic() - checked_at >= recheck_sec:
            recheck_fn()
            checked_at = time.monotonic()
          continue

        # 3) External WebDAV storage: find contiguous run of missing blocks inside the same part.
        if not can_use_remote:
          if not headers_sent:
            raise ApiError(410, 'attachment_gone', 'No longer available')
          h.close_connection = True
          return
        if store is None:
          if not headers_sent:
            raise ApiError(503, 'attachment_unavailable', 'Temporarily unavailable')
          h.close_connection = True
          return

        cur_part = (bidx * blk_sz) // part_sz
        run_end = bidx
        while run_end + 1 <= b_last:
          nxt = run_end + 1
          if (nxt * blk_sz) // part_sz != cur_part:
            break
          # Stop the run if the next block is already cached locally.
          if self._cache_block_path(sha, nxt).is_file():
            break
          run_end = nxt

        bidx, headers_sent, checked_at, aborted = self._stream_remote_run(
          ctx, store, rrow, bidx, run_end, first, last,
          headers_sent, on_first_ready, recheck_fn, recheck_sec, checked_at, cache_limit, pid,
        )
        if aborted or h.close_connection:
          return
    except (OSError, ApiError) as exc:
      if not headers_sent:
        if isinstance(exc, ApiError):
          raise
        raise ApiError(503, 'attachment_unavailable', 'Temporarily unavailable') from None
      h.close_connection = True

  def _stream_remote_run(self, ctx, store, rrow, run_start, run_end, req_first, req_last,
                         headers_sent, on_first_ready, recheck_fn, recheck_sec, checked_at, cache_limit, pid):
    """Stream one contiguous run of blocks [run_start..run_end] within a single WebDAV part."""
    sha = rrow['sha256']
    size = rrow['size_bytes']
    part_sz = rrow['part_bytes']
    hashes = bytes(rrow['block_hashes'])
    blk_sz = self._ext_block_bytes
    obj = object_name(store['folder_id'], sha)
    h = ctx.h
    bidx = run_start
    reconnected_for_bidx = -1
    bad_hash_retried_for = -1

    while bidx <= run_end:
      p_idx = (bidx * blk_sz) // part_sz
      rel = f'{obj}/{_part_name(p_idx)}'
      r_start = bidx * blk_sz - p_idx * part_sz
      last_blk_len = min(blk_sz, size - run_end * blk_sz)
      r_end = run_end * blk_sz + last_blk_len - 1 - p_idx * part_sz

      slot_cm = self._reader_storage_slot(pid)
      slot_cm.__enter__()
      slot_held = True
      stream = None

      def release_storage():
        nonlocal stream, slot_held
        if stream is not None:
          try:
            stream.close()
          except OSError:
            pass
          stream = None
        if slot_held:
          slot_held = False
          slot_cm.__exit__(None, None, None)

      try:
        try:
          stream = self._ext_open(store, 'GET', rel, byte_range=(r_start, r_end), is_worker=False)
        except webdav.WebDavError as exc:
          release_storage()
          if not headers_sent:
            if exc.reason == 'file_401':
              raise ApiError(502, 'attachment_damaged', "Can't be opened", cause='missing') from None
            raise ApiError(503, 'attachment_unavailable', 'Temporarily unavailable') from None
          if reconnected_for_bidx != bidx and exc.reason in ('unreachable', 'timeout'):
            reconnected_for_bidx = bidx
            continue
          h.close_connection = True
          return run_end + 1, headers_sent, checked_at, True

        if stream.status in (404, 403):
          st_code = stream.status
          release_storage()
          m_st = self._check_marker(store, throttle_after_404=(st_code == 404), is_worker=False)
          if not headers_sent:
            if m_st == 'ok':
              raise ApiError(502, 'attachment_damaged', "Can't be opened", cause='missing')
            raise ApiError(503, 'attachment_unavailable', 'Temporarily unavailable')
          h.close_connection = True
          return run_end + 1, headers_sent, checked_at, True

        if stream.status != 206:
          release_storage()
          self._check_marker(store, is_worker=False)
          if not headers_sent:
            raise ApiError(503, 'attachment_unavailable', 'Temporarily unavailable')
          h.close_connection = True
          return run_end + 1, headers_sent, checked_at, True

        # Read, verify, cache, and forward each block in this continuous stream.
        req_last_blk = req_last // blk_sz
        while bidx <= run_end:
          want_len = min(blk_sz, size - bidx * blk_sz)
          want_hash = _block_hash(hashes, bidx)
          try:
            block_data = self._read_remote_block_from_stream(stream, want_len)
          except webdav.WebDavError:
            release_storage()
            if not headers_sent:
              self._mark_down('unreachable')
              raise ApiError(503, 'attachment_unavailable', 'Temporarily unavailable') from None
            # Spec 5: if storage drops mid-stream, reconnect ONCE at the next block, else hang up.
            if reconnected_for_bidx != bidx:
              reconnected_for_bidx = bidx
              break
            h.close_connection = True
            return run_end + 1, headers_sent, checked_at, True

          if hashlib.sha256(block_data).digest() != want_hash:
            release_storage()
            # Spec 5: block does not match twice -> 502 attachment_damaged (or hang up if headers out).
            if bad_hash_retried_for != bidx:
              bad_hash_retried_for = bidx
              break
            if not headers_sent:
              raise ApiError(502, 'attachment_damaged', "Can't be opened", cause='damaged')
            h.close_connection = True
            return run_end + 1, headers_sent, checked_at, True

          # Verified! Cache best-effort, emit headers before the very first byte.
          self._write_cache_block(sha, bidx, block_data, cache_limit)
          if not headers_sent:
            on_first_ready()
            headers_sent = True

          s_off = max(req_first, bidx * blk_sz) - bidx * blk_sz
          e_off = min(req_last, bidx * blk_sz + want_len - 1) - bidx * blk_sz + 1
          stalled = self._write_to_client_with_stall_release(h, block_data[s_off:e_off], release_storage)
          bidx += 1

          if bidx <= req_last_blk and time.monotonic() - checked_at >= recheck_sec:
            try:
              recheck_fn()
            except ApiError:
              release_storage()
              h.close_connection = True
              return run_end + 1, headers_sent, checked_at, True
            checked_at = time.monotonic()

          if stalled:
            # Storage socket & slot were already released on pause; break to reopen cleanly for next block!
            break
      finally:
        release_storage()

    return bidx, headers_sent, checked_at, False

  # --- 7. Single background worker (moving, bringing back, read-back, deleting) ----------------------------------

  def start_external_store_worker(self):
    self._ext_worker_stop.clear()
    if self._ext_worker_thread is not None and self._ext_worker_thread.is_alive():
      return
    t = threading.Thread(target=self._external_store_worker_loop, name='lyra-ext-worker', daemon=True)
    self._ext_worker_thread = t
    t.start()

  def stop_external_store_worker(self):
    self._ext_worker_stop.set()
    self._ext_worker_wake.set()
    with self._ext_pool_cond:
      self._ext_pool_cond.notify_all()
    t = self._ext_worker_thread
    if t is not None and t is not threading.current_thread():
      t.join(timeout=15)
    self._ext_worker_thread = None

  def _external_store_worker_loop(self):
    while not self._ext_worker_stop.is_set():
      wait = 5.0
      try:
        did_work = self.external_store_worker_step()
        wait = 0.05 if did_work else 5.0
      except Exception:  # noqa: BLE001 - worker must never die silently
        log.exception('external store worker step failed')
        wait = 10.0
      self._ext_worker_wake.wait(wait)
      self._ext_worker_wake.clear()

  def external_store_worker_step(self):
    """Execute one unit of external-store background work. Returns True if work was done."""
    with self._ext_worker_op_lock:
      return self._worker_step_locked()

  def _worker_step_locked(self):
    now = self.now()
    # Always run hourly orphan remote_files -> store_deletes sweep (even when paused/disconnected,
    # e.g. cleaning up 'lost' rows whose attachments were all removed).
    if now - self._ext_last_delete_sweep >= self._ext_delete_sweep_interval_sec:
      self._ext_last_delete_sweep = now
      self._sweep_removed_remote_files()

    row = self._store_row()
    if row is None:
      self._set_worker_status(activity='idle', current_filename='', current_done_bytes=0, current_total_bytes=0)
      return False
    mode = row['mode']
    if mode in ('paused', 'restored'):
      self._set_worker_status(activity='idle', current_filename='', current_done_bytes=0, current_total_bytes=0)
      return False
    if row['problem'] in BLOCKING_READ_PROBLEMS:
      self._set_worker_status(activity='idle', current_filename='', current_done_bytes=0, current_total_bytes=0)
      return False

    # Respect 429 rate-limit pause completely (send nothing at all until retry_at).
    with self._ext_state_lock:
      if self._ext_rate_limit_until > now:
        return False
      if self._ext_auth_retry_at > now:
        return False
      auth_retry_due = bool(self._ext_auth_retry_at > 0 and self._ext_auth_failures > 0 and now >= self._ext_auth_retry_at)
      need_offline_probe = bool(
        (self._ext_offline_reason or self._ext_down_until > 0)
        and (time.monotonic() - self._ext_last_offline_probe_mono >= self._ext_offline_probe_interval_sec
             or (self._ext_down_until == 0.0 and self._ext_offline_reason == ''))
      )

    if auth_retry_due or need_offline_probe:
      with self._ext_state_lock:
        self._ext_last_offline_probe_mono = time.monotonic()
      m_st = self._check_marker(row, for_write=(mode in ('on', 'returning')), is_worker=True)
      if m_st != 'ok':
        return False
      row = self._store_row()
      if row is None or row['problem'] in BLOCKING_READ_PROBLEMS:
        return False

    # If still offline (between 60 s probes), do nothing.
    with self._ext_state_lock:
      if self._ext_offline_reason or self._ext_down_until > now or self._ext_rate_limit_until > now or self._ext_auth_retry_at > now:
        return False

    # Priority 1: Bring files back (mode == 'returning').
    if mode == 'returning':
      return self._worker_bring_one_back(row)

    # Priority 2: Move files (mode == 'on', no write-blocking problem).
    if mode == 'on':
      if row['problem'] not in BLOCKING_WRITE_PROBLEMS:
        if self._worker_handle_moved_local_copies(row):
          return True
        if self._worker_promote_checked(row):
          return True
        if self._worker_copy_next(row):
          return True
      row = self._store_row()
      if row is None or row['problem'] in BLOCKING_READ_PROBLEMS:
        return False
      # Priority 3: Monthly read-back (read-only on storage, except optional repair if writable).
      if self._worker_read_back_next(row):
        return True
      row = self._store_row()
      if row is None:
        return False
      # Priority 4: Delete queued store_deletes (allowed even when 'full' / 507, stopped on writer/write_refused).
      if row['problem'] not in BLOCKING_DELETE_PROBLEMS:
        if self._worker_delete_one(row):
          return True

    self._set_worker_status(activity='idle', current_filename='', current_done_bytes=0, current_total_bytes=0)
    return False

  def _sweep_removed_remote_files(self):
    """Hourly sweep: move unreferenced remote_files rows to store_deletes (or just drop if 'lost')."""
    store = self._store_row()
    folder_id = store['folder_id'] if store else ''
    now = self.now()
    with self.db.tx() as c:
      dead = c.execute(
        'SELECT rf.sha256, rf.size_bytes, rf.state FROM remote_files rf '
        'WHERE NOT EXISTS (SELECT 1 FROM attachments a WHERE a.sha256=rf.sha256 AND a.removed_at IS NULL)'
      ).fetchall()
      for r in dead:
        c.execute('DELETE FROM remote_files WHERE sha256=?', (r['sha256'],))
        # Claude Smaller Point 3: a 'lost' row without attachments is deleted, never queued!
        if r['state'] != 'lost' and folder_id:
          obj = object_name(folder_id, r['sha256'])
          c.execute('INSERT OR IGNORE INTO store_deletes(object_name, size_bytes, queued_at, tries) VALUES (?,?,?,0)',
                    (obj, r['size_bytes'], now))

  def _hash_local_file_and_blocks(self, path, expected_sha):
    """Step (i): read server copy once, compute 1 MiB block_hashes and verify full SHA-256."""
    blk_sz = self._ext_block_bytes
    whole = hashlib.sha256()
    blk_hashes = bytearray()
    total = 0
    try:
      with open(path, 'rb') as fh:
        while True:
          data = fh.read(blk_sz)
          if not data:
            break
          total += len(data)
          whole.update(data)
          blk_hashes.extend(hashlib.sha256(data).digest())
    except OSError:
      return None, 0
    if whole.hexdigest() != expected_sha:
      return None, 0
    return bytes(blk_hashes), total

  def _download_verified_to_path(self, store, rrow, dst_path, aid):
    """Download all parts of rrow from WebDAV, verify every block + full SHA-256, place atomically + Daniela's rule."""
    sha = rrow['sha256']
    size = rrow['size_bytes']
    part_sz = rrow['part_bytes']
    hashes = bytes(rrow['block_hashes'])
    blk_sz = self._ext_block_bytes
    n_parts = _num_parts(size, part_sz)
    obj = object_name(store['folder_id'], sha)

    dst_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = dst_path.with_name(f'.ret-{secrets.token_hex(6)}.tmp')
    whole = hashlib.sha256()
    bidx = 0
    done = 0
    try:
      with open(tmp, 'wb') as out:
        if hasattr(os, 'fchmod'):
          os.fchmod(out.fileno(), 0o600)
        for p_idx in range(n_parts):
          if self._ext_worker_stop.is_set():
            return False
          self._yield_to_readers()
          want_part = min(part_sz, size - p_idx * part_sz)
          rel = f'{obj}/{_part_name(p_idx)}'
          stream = self._ext_open(store, 'GET', rel, is_worker=True)
          with stream:
            if stream.status != 200:
              if stream.status in (404, 403):
                self._check_marker(store, throttle_after_404=(stream.status == 404), is_worker=True)
              else:
                self._check_marker(store, is_worker=True)
              return False
            part_left = want_part
            while part_left > 0:
              want_blk = min(blk_sz, part_left)
              data = self._read_remote_block_from_stream(stream, want_blk)
              if hashlib.sha256(data).digest() != _block_hash(hashes, bidx):
                return False
              whole.update(data)
              out.write(data)
              part_left -= want_blk
              done += want_blk
              bidx += 1
              self._set_worker_status(current_done_bytes=done, current_total_bytes=size)
        out.flush()
        os.fsync(out.fileno())
      if whole.hexdigest() != sha:
        return False
      os.replace(tmp, dst_path)
    except (webdav.WebDavError, OSError):
      return False
    finally:
      tmp.unlink(missing_ok=True)
    # Daniela's rule: if removed while download was in flight, delete the placed file immediately!
    cur = self.db.one('SELECT removed_at FROM attachments WHERE id=?', (aid,))
    if cur is None or cur['removed_at'] is not None:
      dst_path.unlink(missing_ok=True)
    return True

  def _worker_bring_one_back(self, store):
    """Priority 1: bring one non-'lost' remote_files row back to disk, then delete row & queue store_deletes."""
    all_rem = self.db.all("SELECT sha256, size_bytes FROM remote_files WHERE state != 'lost' ORDER BY sha256")
    if not all_rem:
      with self.db.tx() as c:
        c.execute("UPDATE external_store SET mode='paused', updated_at=? WHERE id=1", (self.now(),))
      self._set_worker_status(activity='idle', current_filename='', current_done_bytes=0, current_total_bytes=0,
                              files_done=0, files_total=0, bytes_done=0, bytes_total=0)
      return False

    now = self.now()
    rrow = None
    for cand in all_rem:
      if not self._file_in_backoff(cand['sha256'], now):
        rrow = self.db.one('SELECT * FROM remote_files WHERE sha256=?', (cand['sha256'],))
        break
    if rrow is None:
      return False

    sha = rrow['sha256']
    att_root = self.settings.attachments_path
    bk_path = self.settings.db_path.parent / 'backups' / 'files' / sha[:2] / sha
    atts = self.db.all('SELECT id, filename, storage_relpath FROM attachments WHERE sha256=? AND removed_at IS NULL ORDER BY id', (sha,))
    fname = atts[0]['filename'] if atts else sha[:12]
    rem_count = len(all_rem)
    rem_bytes = sum(r['size_bytes'] for r in all_rem)
    with self._ext_state_lock:
      ws = self._ext_worker_status
      if ws.get('activity') != 'returning' or ws.get('files_total', 0) <= 0:
        ws['files_done'] = 0
        ws['bytes_done'] = 0
        ws['files_total'] = rem_count
        ws['bytes_total'] = rem_bytes
      else:
        ws['files_total'] = max(ws.get('files_total', 0), ws.get('files_done', 0) + rem_count)
        ws['bytes_total'] = max(ws.get('bytes_total', 0), ws.get('bytes_done', 0) + rem_bytes)
      ws['activity'] = 'returning'
      ws['current_filename'] = fname
      ws['current_done_bytes'] = 0
      ws['current_total_bytes'] = rrow['size_bytes']

    # Find an existing verified local copy (another attachment, backup, or complete cache), else download once.
    local_src = None
    for a in atts:
      p = att_root / a['storage_relpath']
      if p.is_file() and p.stat().st_size == rrow['size_bytes']:
        bh, _ = self._hash_local_file_and_blocks(p, sha)
        if bh is not None:
          local_src = p
          break
    if local_src is None and bk_path.is_file() and bk_path.stat().st_size == rrow['size_bytes']:
      bh, _ = self._hash_local_file_and_blocks(bk_path, sha)
      if bh is not None:
        local_src = bk_path

    for a in atts:
      dst = att_root / a['storage_relpath']
      if dst.is_file() and dst.stat().st_size == rrow['size_bytes']:
        bh, _ = self._hash_local_file_and_blocks(dst, sha)
        if bh is not None:
          if local_src is None:
            local_src = dst
          continue
      if local_src is not None:
        ok = self._place_verified_local(local_src, dst, sha, a['id'])
      elif self._has_complete_cache_fast(sha, rrow['size_bytes']):
        ok = self._restore_from_cache_to_path(sha, rrow['size_bytes'], bytes(rrow['block_hashes']), dst, a['id'])
        if ok and dst.is_file():
          local_src = dst
      else:
        ok = self._download_verified_to_path(store, rrow, dst, a['id'])
        if ok and dst.is_file():
          local_src = dst
      if not ok:
        self._record_file_backoff(sha)
        return False

    # Every non-removed attachment now has its own verified file on disk.
    # In ONE tx: delete remote_files row and queue object_name in store_deletes!
    obj = object_name(store['folder_id'], sha)
    with self.db.tx() as c:
      c.execute('DELETE FROM remote_files WHERE sha256=?', (sha,))
      c.execute('INSERT OR IGNORE INTO store_deletes(object_name, size_bytes, queued_at, tries) VALUES (?,?,?,0)',
                (obj, rrow['size_bytes'], self.now()))
    self._clear_file_backoff(sha)
    with self._ext_state_lock:
      ws = self._ext_worker_status
      ws['files_done'] = ws.get('files_done', 0) + 1
      ws['bytes_done'] = ws.get('bytes_done', 0) + rrow['size_bytes']
      ws['current_done_bytes'] = 0
      ws['current_total_bytes'] = 0
    # If that was the last non-'lost' file, switch mode to 'paused'.
    if not self.db.one("SELECT 1 FROM remote_files WHERE state != 'lost' LIMIT 1"):
      with self.db.tx() as c:
        c.execute("UPDATE external_store SET mode='paused', updated_at=? WHERE id=1", (self.now(),))
      self._set_worker_status(activity='idle', current_filename='', current_done_bytes=0, current_total_bytes=0,
                              files_done=0, files_total=0, bytes_done=0, bytes_total=0)
    return True

  def _verify_all_remote_parts(self, store, rrow, *, edges_only=False):
    """Verify remote parts against block_hashes.

    edges_only=False: read EVERY block of EVERY part (step iv / monthly read-back / re-upload check).
    edges_only=True:  read FIRST AND LAST block of EVERY part (step v, Spec 4 line 190).
    Returns ('ok', None) | ('bad_part', part_idx) | ('offline', None) | ('retry', None).
    """
    sha = rrow['sha256']
    size = rrow['size_bytes']
    part_sz = rrow['part_bytes']
    hashes = bytes(rrow['block_hashes'])
    blk_sz = self._ext_block_bytes
    n_parts = _num_parts(size, part_sz)
    obj = object_name(store['folder_id'], sha)

    for p_idx in range(n_parts):
      if self._ext_worker_stop.is_set():
        return 'retry', None
      self._yield_to_readers()
      p_start_byte = p_idx * part_sz
      want_part = min(part_sz, size - p_start_byte)
      first_bidx = p_start_byte // blk_sz
      last_bidx = (p_start_byte + want_part - 1) // blk_sz
      rel = f'{obj}/{_part_name(p_idx)}'

      if edges_only:
        check_indices = [first_bidx] if first_bidx == last_bidx else [first_bidx, last_bidx]
        for bidx in check_indices:
          b_off = bidx * blk_sz - p_start_byte
          b_len = min(blk_sz, size - bidx * blk_sz)
          try:
            stream = self._ext_open(store, 'GET', rel, byte_range=(b_off, b_off + b_len - 1), is_worker=True)
          except webdav.WebDavError as exc:
            if exc.reason == 'file_401':
              return 'bad_part', p_idx
            return 'offline', None
          with stream:
            if stream.status in (404, 403):
              m_st = self._check_marker(store, throttle_after_404=(stream.status == 404), is_worker=True)
              return ('bad_part', p_idx) if m_st == 'ok' else ('offline', None)
            if stream.status != 206:
              m_st = self._check_marker(store, is_worker=True)
              return ('retry', None) if m_st == 'ok' else ('offline', None)
            try:
              data = self._read_remote_block_from_stream(stream, b_len)
            except webdav.WebDavError:
              return 'offline', None
            if hashlib.sha256(data).digest() != _block_hash(hashes, bidx):
              return 'bad_part', p_idx
      else:
        try:
          stream = self._ext_open(store, 'GET', rel, is_worker=True)
        except webdav.WebDavError as exc:
          if exc.reason == 'file_401':
            return 'bad_part', p_idx
          return 'offline', None
        with stream:
          if stream.status in (404, 403):
            m_st = self._check_marker(store, throttle_after_404=(stream.status == 404), is_worker=True)
            return ('bad_part', p_idx) if m_st == 'ok' else ('offline', None)
          if stream.status != 200:
            m_st = self._check_marker(store, is_worker=True)
            return ('retry', None) if m_st == 'ok' else ('offline', None)
          part_left = want_part
          bidx = first_bidx
          while part_left > 0:
            b_len = min(blk_sz, part_left)
            try:
              data = self._read_remote_block_from_stream(stream, b_len)
            except webdav.WebDavError:
              return 'offline', None
            if hashlib.sha256(data).digest() != _block_hash(hashes, bidx):
              return 'bad_part', p_idx
            part_left -= b_len
            bidx += 1
          # Ensure there are no unexpected trailing bytes.
          if stream.read_chunk(1):
            return 'bad_part', p_idx
    return 'ok', None

  def _worker_handle_moved_local_copies(self, store):
    """Handle (a) leftover local copies from crash after setting 'moved', and (b) same file sent again while 'moved'."""
    now = self.now()
    att_root = self.settings.attachments_path
    rows = self.db.all(
      'SELECT a.id, a.sha256, a.storage_relpath, m.created_at AS sent_at, rf.moved_at, rf.read_back_at '
      'FROM attachments a '
      'JOIN message_attachments ma ON ma.attachment_id=a.id '
      'JOIN messages m ON m.id=ma.message_id '
      "JOIN remote_files rf ON rf.sha256=a.sha256 AND rf.state='moved' "
      "WHERE a.removed_at IS NULL AND a.storage_relpath LIKE '%.bin' "
      'AND NOT EXISTS (SELECT 1 FROM calendar_entry_attachments ca WHERE ca.attachment_id=a.id) '
      'AND NOT EXISTS (SELECT 1 FROM widget_attachments wa WHERE wa.attachment_id=a.id) '
      'ORDER BY m.created_at ASC, a.id ASC'
    )
    for a in rows:
      p = att_root / a['storage_relpath']
      if not p.is_file():
        continue
      sha = a['sha256']
      if self._file_in_backoff(sha, now):
        continue
      moved_at = a['moved_at'] or 0.0
      sent_at = a['sent_at']
      if sent_at < moved_at:
        # Leftover local copy from a crash right after setting state='moved' — safe to unlink now.
        try:
          p.unlink(missing_ok=True)
        except OSError:
          pass
        return True
      # Sent again while 'moved'!
      read_back_at = a['read_back_at']
      if read_back_at is not None and read_back_at >= sent_at:
        if now - sent_at >= self._ext_move_grace_sec:
          try:
            p.unlink(missing_ok=True)
          except OSError:
            pass
          return True
        continue
      # Verify stored copy on WebDAV IN FULL first!
      rrow = self.db.one('SELECT * FROM remote_files WHERE sha256=?', (sha,))
      status, _bad_p = self._verify_all_remote_parts(store, rrow, edges_only=False)
      if status == 'offline':
        return False
      if status == 'retry':
        self._record_file_backoff(sha)
        return False
      if status == 'ok':
        with self.db.tx() as c:
          c.execute('UPDATE remote_files SET read_back_at=?, damaged_at=NULL WHERE sha256=?', (now, sha))
        if now - sent_at >= self._ext_move_grace_sec:
          try:
            p.unlink(missing_ok=True)
          except OSError:
            pass
        return True
      # Stored copy is damaged or missing -> Claude Rule 5!
      # FIRST give EVERY non-removed attachment its own verified local file, THEN reset row to 'copying'!
      bh, _ = self._hash_local_file_and_blocks(p, sha)
      if bh is None:
        self._record_file_backoff(sha)
        return False
      all_atts = self.db.all('SELECT id, storage_relpath FROM attachments WHERE sha256=? AND removed_at IS NULL ORDER BY id', (sha,))
      for other in all_atts:
        dst = att_root / other['storage_relpath']
        if not self._place_verified_local(p, dst, sha, other['id']):
          self._record_file_backoff(sha)
          return False
      obj = object_name(store['folder_id'], sha)
      with self.db.tx() as c:
        c.execute(
          "UPDATE remote_files SET state='copying', parts_done=0, checked_at=NULL, moved_at=NULL, read_back_at=NULL, damaged_at=NULL WHERE sha256=?",
          (sha,),
        )
        c.execute('DELETE FROM store_deletes WHERE object_name=?', (obj,))
      self._clear_file_backoff(sha)
      return True
    return False

  def _worker_promote_checked(self, store):
    """Step (v): 1 day after 'checked', verify first & last block of every part, set 'moved', unlink sent copies."""
    now = self.now()
    cutoff = now - self._ext_move_grace_sec
    rows = self.db.all(
      "SELECT * FROM remote_files WHERE state='checked' AND checked_at IS NOT NULL AND checked_at <= ? ORDER BY checked_at ASC",
      (cutoff,),
    )
    for rrow in rows:
      sha = rrow['sha256']
      if self._file_in_backoff(sha, now):
        continue
      m_st = self._check_marker(store, for_write=True, is_worker=True)
      if m_st != 'ok':
        return False
      status, bad_part = self._verify_all_remote_parts(store, rrow, edges_only=True)
      if status == 'offline':
        return False
      if status == 'retry':
        self._record_file_backoff(sha)
        return False
      if status == 'bad_part':
        # Claude Rule 3a: reset to 'copying' with parts_done = bad_part!
        with self.db.tx() as c:
          c.execute(
            "UPDATE remote_files SET state='copying', parts_done=?, checked_at=NULL WHERE sha256=?",
            (int(bad_part), sha),
          )
        self._record_file_backoff(sha)
        return True
      moved_at = self.now()
      with self.db.tx() as c:
        c.execute("UPDATE remote_files SET state='moved', moved_at=?, damaged_at=NULL WHERE sha256=?", (moved_at, sha))
        # Only unlink eligible sent .bin attachments (NEVER unsent drafts or widget files!).
        sent_rels = [r[0] for r in c.execute(
          'SELECT a.storage_relpath FROM attachments a '
          'JOIN message_attachments ma ON ma.attachment_id=a.id '
          'JOIN messages m ON m.id=ma.message_id '
          "WHERE a.sha256=? AND a.removed_at IS NULL AND a.storage_relpath LIKE '%.bin' AND m.created_at <= ? "
          'AND NOT EXISTS (SELECT 1 FROM calendar_entry_attachments ca WHERE ca.attachment_id=a.id) '
          'AND NOT EXISTS (SELECT 1 FROM widget_attachments wa WHERE wa.attachment_id=a.id)',
          (sha, moved_at),
        )]
      att_root = self.settings.attachments_path
      for rel in sent_rels:
        try:
          (att_root / rel).unlink(missing_ok=True)
        except OSError:
          pass
      self._clear_file_backoff(sha)
      return True
    return False

  def _worker_copy_next(self, store):
    """Steps (i)–(iv): copy next eligible sent .bin file (oldest first) in 64 MiB parts and verify in full."""
    now = self.now()
    att_root = self.settings.attachments_path
    move_over = store['move_over_bytes']
    # Resume any 'copying' row first, then oldest eligible sent .bin > move_over_bytes.
    cands = self.db.all(
      'SELECT a.id, a.sha256, a.filename, a.size_bytes, a.storage_relpath, a.created_at, rf.state AS rf_state '
      'FROM attachments a '
      'JOIN message_attachments ma ON ma.attachment_id=a.id '
      'LEFT JOIN remote_files rf ON rf.sha256=a.sha256 '
      "WHERE a.removed_at IS NULL AND a.storage_relpath LIKE '%.bin' "
      'AND NOT EXISTS (SELECT 1 FROM calendar_entry_attachments ca WHERE ca.attachment_id=a.id) '
      'AND NOT EXISTS (SELECT 1 FROM widget_attachments wa WHERE wa.attachment_id=a.id) '
      "AND ((rf.state = 'copying') OR (rf.state IS NULL AND a.size_bytes > ?)) "
      "ORDER BY CASE WHEN rf.state='copying' THEN 0 ELSE 1 END, a.created_at ASC, a.id ASC",
      (move_over,),
    )
    seen_shas = set()
    for a in cands:
      sha = a['sha256']
      if sha in seen_shas or self._file_in_backoff(sha, now):
        continue
      seen_shas.add(sha)
      src = att_root / a['storage_relpath']
      if not src.is_file():
        continue

      # Marker comes first!
      m_st = self._check_marker(store, for_write=True, is_worker=True)
      if m_st != 'ok':
        return False

      # Step (i): read server copy once, compute block_hashes, verify full SHA-256.
      rrow = self.db.one('SELECT * FROM remote_files WHERE sha256=?', (sha,))
      if rrow is None:
        blk_hashes, got_size = self._hash_local_file_and_blocks(src, sha)
        if blk_hashes is None or got_size != a['size_bytes']:
          # Claude Rule 3b: per-file backoff; continue to other files in queue!
          self._record_file_backoff(sha)
          continue
        part_sz = self._ext_part_bytes
        obj = object_name(store['folder_id'], sha)
        # Step (ii): in ONE tx save row ('copying') and remove from store_deletes.
        with self.db.tx() as c:
          c.execute(
            'INSERT OR IGNORE INTO remote_files(sha256, size_bytes, part_bytes, parts_done, block_hashes, state) '
            "VALUES (?, ?, ?, 0, ?, 'copying')",
            (sha, got_size, part_sz, blk_hashes),
          )
          c.execute('DELETE FROM store_deletes WHERE object_name=?', (obj,))
        rrow = self.db.one('SELECT * FROM remote_files WHERE sha256=?', (sha,))
      else:
        # Ensure object_name is not in store_deletes while copying.
        obj = object_name(store['folder_id'], sha)
        with self.db.tx() as c:
          c.execute('DELETE FROM store_deletes WHERE object_name=?', (obj,))

      size = rrow['size_bytes']
      part_sz = rrow['part_bytes']
      n_parts = _num_parts(size, part_sz)
      parts_done = rrow['parts_done']
      self._set_worker_status(activity='moving', current_filename=a['filename'],
                              current_done_bytes=min(size, parts_done * part_sz), current_total_bytes=size)

      # Step (iii): MKCOL <obj>/ and PUT remaining parts sequentially.
      if parts_done < n_parts:
        try:
          mk = self._ext_request(store, 'MKCOL', f'{obj}/', is_worker=True)
        except webdav.WebDavError:
          return False
        if mk.status not in (200, 201, 204, 405):
          m_st = self._check_marker(store, for_write=True, is_worker=True)
          if m_st == 'ok':
            self._record_file_backoff(sha)
          return False

        local_err = False
        for p_idx in range(parts_done, n_parts):
          if self._ext_worker_stop.is_set():
            return False
          self._yield_to_readers()
          p_start = p_idx * part_sz
          p_len = min(part_sz, size - p_start)

          def _iter_part(path=src, off=p_start, length=p_len):
            with open(path, 'rb') as fh:
              fh.seek(off)
              left = length
              while left > 0:
                chunk = fh.read(min(webdav.SEND_CHUNK, left))
                if not chunk:
                  break
                left -= len(chunk)
                yield chunk

          try:
            put = self._ext_request(store, 'PUT', f'{obj}/{_part_name(p_idx)}',
                                    body=_iter_part(), body_len=p_len, is_worker=True)
          except webdav.WebDavError as exc:
            if exc.reason == 'file_401':
              self._record_file_backoff(sha)
              return True
            return False
          except OSError:
            self._record_file_backoff(sha)
            local_err = True
            break
          if put.status not in (200, 201, 204):
            m_st = self._check_marker(store, for_write=True, is_worker=True)
            if m_st == 'ok':
              self._record_file_backoff(sha)
            return False
          with self.db.tx() as c:
            c.execute('UPDATE remote_files SET parts_done=? WHERE sha256=?', (p_idx + 1, sha))
          self._set_worker_status(current_done_bytes=min(size, (p_idx + 1) * part_sz), current_total_bytes=size)
        if local_err:
          continue

      # Check marker AFTER the last part (Spec 4 line 176)!
      m_st = self._check_marker(store, for_write=True, is_worker=True)
      if m_st != 'ok':
        return False

      # Step (iv): read everything back and compare EVERY block!
      rrow = self.db.one('SELECT * FROM remote_files WHERE sha256=?', (sha,))
      status, bad_part = self._verify_all_remote_parts(store, rrow, edges_only=False)
      if status == 'offline':
        return False
      if status == 'retry':
        self._record_file_backoff(sha)
        return False
      if status == 'bad_part':
        # Claude Rule 3a: reset parts_done back to bad_part and backoff this file.
        with self.db.tx() as c:
          c.execute(
            "UPDATE remote_files SET state='copying', parts_done=?, checked_at=NULL WHERE sha256=?",
            (int(bad_part), sha),
          )
        self._record_file_backoff(sha)
        return True

      with self.db.tx() as c:
        c.execute(
          "UPDATE remote_files SET state='checked', parts_done=?, checked_at=?, damaged_at=NULL WHERE sha256=?",
          (n_parts, self.now(), sha),
        )
      self._clear_file_backoff(sha)
      return True
    return False

  def _worker_read_back_next(self, store):
    """Priority 3: first read-back within 10 days after moved_at, then monthly; repair bad blocks from local/backup."""
    now = self.now()
    due_cutoff = now - self._ext_read_back_interval_sec
    cands = self.db.all(
      "SELECT * FROM remote_files WHERE state='moved' AND moved_at IS NOT NULL "
      'AND (read_back_at IS NULL OR read_back_at < moved_at OR read_back_at <= ?) '
      'ORDER BY CASE WHEN read_back_at IS NULL OR read_back_at < moved_at THEN 0 ELSE 1 END, '
      'COALESCE(read_back_at, moved_at) ASC',
      (due_cutoff,),
    )
    rrow = None
    for cand in cands:
      if not self._file_in_backoff(cand['sha256'], now):
        rrow = cand
        break
    if rrow is None:
      return False
    sha = rrow['sha256']
    status, bad_part = self._verify_all_remote_parts(store, rrow, edges_only=False)
    if status == 'offline':
      return False
    if status == 'retry':
      self._record_file_backoff(sha)
      return False
    if status == 'ok':
      with self.db.tx() as c:
        c.execute('UPDATE remote_files SET read_back_at=?, damaged_at=NULL WHERE sha256=?', (self.now(), sha))
      self._clear_file_backoff(sha)
      return True
    # Bad part found during monthly read-back: try repairing from local or backup copy!
    repaired = False
    if store['problem'] not in BLOCKING_WRITE_PROBLEMS:
      src = None
      att_root = self.settings.attachments_path
      for r in self.db.all('SELECT storage_relpath FROM attachments WHERE sha256=? AND removed_at IS NULL', (sha,)):
        p = att_root / r['storage_relpath']
        try:
          if p.is_file() and p.stat().st_size == rrow['size_bytes']:
            bh, _ = self._hash_local_file_and_blocks(p, sha)
            if bh is not None:
              src = p
              break
        except OSError:
          continue
      if src is None:
        bk = self.settings.db_path.parent / 'backups' / 'files' / sha[:2] / sha
        try:
          if bk.is_file() and bk.stat().st_size == rrow['size_bytes']:
            bh, _ = self._hash_local_file_and_blocks(bk, sha)
            if bh is not None:
              src = bk
        except OSError:
          src = None
      if src is not None:
        part_sz = rrow['part_bytes']
        p_start = int(bad_part) * part_sz
        p_len = min(part_sz, rrow['size_bytes'] - p_start)
        obj = object_name(store['folder_id'], sha)

        def _iter_repair():
          with open(src, 'rb') as fh:
            fh.seek(p_start)
            left = p_len
            while left > 0:
              chunk = fh.read(min(webdav.SEND_CHUNK, left))
              if not chunk:
                break
              left -= len(chunk)
              yield chunk

        try:
          put = self._ext_request(store, 'PUT', f'{obj}/{_part_name(bad_part)}',
                                  body=_iter_repair(), body_len=p_len, is_worker=True)
          if put.status in (200, 201, 204):
            re_st, _ = self._verify_all_remote_parts(store, rrow, edges_only=False)
            if re_st == 'ok':
              with self.db.tx() as c:
                c.execute('UPDATE remote_files SET read_back_at=?, damaged_at=NULL WHERE sha256=?', (self.now(), sha))
              repaired = True
        except webdav.WebDavError:
          return False
        except OSError:
          repaired = False
    if not repaired:
      with self.db.tx() as c:
        c.execute('UPDATE remote_files SET damaged_at=? WHERE sha256=?', (self.now(), sha))
      self._record_file_backoff(sha)
    return True

  def _snapshot_referenced_objects(self, backups_dir, folder_id):
    """Collect object_names named by ANY snapshot in backups_dir (cached by name/size/mtime_ns).

    Spec 4: one unreadable snapshot means NOTHING is deleted (returns None).
    """
    if not backups_dir.is_dir():
      return set()
    referenced = set()
    seen_files = set()
    for path in sorted(backups_dir.glob('*.sqlite')):
      if not path.is_file():
        continue
      seen_files.add(path.name)
      try:
        st = path.stat()
      except OSError:
        return None
      cached = self._ext_snapshot_cache.get(path.name)
      if cached is not None and cached[0] == st.st_size and cached[1] == st.st_mtime_ns and cached[2] == folder_id:
        referenced.update(cached[3])
        continue
      objs = set()
      conn = None
      try:
        conn = sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True)
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        snap_fid = folder_id
        if 'external_store' in tables:
          er = conn.execute('SELECT folder_id FROM external_store WHERE id=1').fetchone()
          if er and er[0]:
            snap_fid = er[0]
        if 'backup_external_files' in tables and snap_fid:
          for (sha,) in conn.execute('SELECT DISTINCT sha256 FROM backup_external_files'):
            objs.add(object_name(snap_fid, sha))
        if 'remote_files' in tables and snap_fid:
          for (sha,) in conn.execute("SELECT DISTINCT sha256 FROM remote_files WHERE state != 'lost'"):
            objs.add(object_name(snap_fid, sha))
      except (sqlite3.Error, ValueError):
        return None
      finally:
        if conn is not None:
          conn.close()
      self._ext_snapshot_cache[path.name] = (st.st_size, st.st_mtime_ns, folder_id, frozenset(objs))
      referenced.update(objs)
    for stale in list(self._ext_snapshot_cache):
      if stale not in seen_files:
        self._ext_snapshot_cache.pop(stale, None)
    return referenced

  def _worker_delete_one(self, store):
    """Priority 4: delete one queued store_deletes object while holding backups_lock(wait=0) (Claude Rule 4b)."""
    queued = self.db.all('SELECT object_name, size_bytes, tries FROM store_deletes ORDER BY queued_at ASC, object_name ASC')
    if not queued:
      return False
    backups_dir = self.settings.db_path.parent / 'backups'
    folder_id = store['folder_id']
    now = self.now()

    try:
      with backups_lock(backups_dir, wait=0):
        snap_objs = self._snapshot_referenced_objects(backups_dir, folder_id)
        if snap_objs is None:
          return False
        live_objs = {object_name(folder_id, r[0]) for r in self.db.all("SELECT sha256 FROM remote_files WHERE state != 'lost'")}
        for item in queued:
          obj = item['object_name']
          if obj in live_objs:
            # File was sent again while queued: drop from store_deletes without deleting on storage!
            with self.db.tx() as c:
              c.execute('DELETE FROM store_deletes WHERE object_name=?', (obj,))
            return True
          if obj in snap_objs:
            continue
          if self._file_in_backoff(obj, now):
            continue
          # Marker MUST be checked before EVERY DELETE!
          m_st = self._check_marker(store, for_write=True, is_worker=True)
          if m_st != 'ok':
            return False
          try:
            resp = self._ext_request(store, 'DELETE', f'{obj}/', is_worker=True)
          except webdav.WebDavError as exc:
            if exc.reason == 'file_401':
              self._record_file_backoff(obj)
              return True
            return False
          if resp.status in (200, 202, 204):
            with self.db.tx() as c:
              c.execute('DELETE FROM store_deletes WHERE object_name=?', (obj,))
            self._clear_file_backoff(obj)
            return True
          if resp.status == 404:
            # Spec 4: 404 counts as done ONLY if the marker is still there!
            m2 = self._check_marker(store, for_write=True, is_worker=True)
            if m2 == 'ok':
              with self.db.tx() as c:
                c.execute('DELETE FROM store_deletes WHERE object_name=?', (obj,))
              self._clear_file_backoff(obj)
              return True
            return False
          if resp.status == 207:
            with self.db.tx() as c:
              c.execute('UPDATE store_deletes SET tries=tries+1 WHERE object_name=?', (obj,))
            self._record_file_backoff(obj)
            return True
          # Claude Rule 2a: unlisted status (e.g. 405 on DELETE) -> check marker!
          m3 = self._check_marker(store, for_write=True, is_worker=True)
          if m3 == 'ok':
            with self.db.tx() as c:
              c.execute('UPDATE store_deletes SET tries=tries+1 WHERE object_name=?', (obj,))
            self._record_file_backoff(obj)
            return True
          return False
    except BackupBusy:
      return False
    return False
