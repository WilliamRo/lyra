"""Browser-managed Guest credentials & Guest Shell sessions. No agent seats, OAuth grants or cookies are minted here."""

from contextlib import contextmanager
import hashlib
import re
import select
import socket
import sqlite3
import ssl
import threading
import time
from urllib.parse import urlsplit

from . import security
from .config import TRUSTED_ORIGIN_CAP, normalize_trusted_origin, parse_trusted_origins_csv
from .db import loads
from .events import ApiError

TRUSTED_ORIGINS_KEY = 'guest_trusted_origins'
GUEST_LAST_USED_STEP_SEC = 60


def invalid_guest_token():
  return ApiError(401, 'guest_token_invalid', 'invalid Guest credential')


def guest_not_found():
  return ApiError(404, 'not_found', 'resource not found')


def guest_api_error(exc):
  # Do not distinguish an invisible resource from a nonexistent one.
  if exc.status == 404 or exc.code in ('not_member', 'attachment_forbidden'):
    return guest_not_found()
  return exc


def guest_shell_origin_hash(origin):
  return hashlib.sha256(origin.encode('utf-8')).hexdigest()[:16]


def _session_origin_hash(sid):
  match = re.fullmatch(r'gs:([0-9a-f]{16}):[0-9a-f]{64}', sid)
  return match[1] if match else None


def guest_shell_session_hash(origin, token):
  digest = hashlib.sha256(f'guest_shell:{origin}:{token}'.encode('utf-8')).hexdigest()
  return f'gs:{guest_shell_origin_hash(origin)}:{digest}'


def guest_identity(guest, *, org_name='Lyra', can_message_agents=False, can_create_live_widget=False,
                   capabilities=None, avatar=None, shell=False, edit_flags=None):
  return {
    'id': guest['id'],
    'name': guest['display_name'],
    'ceiling': 'read_post' if shell else guest['ceiling'],
    'org_name': org_name,
    'can_message_agents': bool(can_message_agents),
    'can_create_live_widget': bool(can_create_live_widget),
    **(edit_flags or {}),
    'federation_version': 1,
    'capabilities': dict(capabilities or {}),
    'avatar': avatar,
  }


def _metadata(row, *, last_used_at=None, invite_can_create_live_widget=None):
  inv_live = bool(row['invite_can_create_live_widget'] if invite_can_create_live_widget is None
                  else invite_can_create_live_widget)
  tok_live = bool(row['can_create_live_widget'])
  invite_edit = bool(row['invite_can_edit_widget_state'])
  token_edit = bool(row['can_edit_widget_state'])
  effective_edit = invite_edit and token_edit and row['ceiling'] == 'read_post'
  return {'enabled': bool(row['enabled']), 'ceiling': row['ceiling'],
          'has_token': row['token_hash'] is not None, 'prefix': row['token_prefix'],
          'rotated_at': row['rotated_at'], 'last_used_at': last_used_at,
          'can_create_live_widget': tok_live,
          'can_edit_widget_state': token_edit, 'invite_can_edit_widget_state': invite_edit,
          'effective_can_edit_widget_state': effective_edit, 'token_can_edit_widget_state': token_edit,
          'effective_token_can_edit_widget_state': effective_edit,
          'invite_can_create_live_widget': inv_live,
          'effective_can_create_live_widget': bool(inv_live and tok_live and row['ceiling'] == 'read_post')}


def legacy_guest_origins(c):
  row = c.execute('SELECT value FROM owner_prefs WHERE key=?', (TRUSTED_ORIGINS_KEY,)).fetchone()
  parsed = loads(row['value'], []) if row else []
  origins = set()
  if isinstance(parsed, list):
    for item in parsed:
      try:
        origins.add(normalize_trusted_origin(item))
      except ValueError:
        continue
  return sorted(origins)


def migrate_guest_origins(c, now, shell_days):
  """Only a single live origin hash with one known legacy match proves a binding."""
  legacy = legacy_guest_origins(c)
  if not legacy or len(legacy) > TRUSTED_ORIGIN_CAP:
    return
  candidates = {}
  for origin in legacy:
    candidates.setdefault(guest_shell_origin_hash(origin), []).append(origin)
  live = {}
  for row in c.execute(
      "SELECT u.principal_id,s.id_hash FROM web_sessions s JOIN users u ON u.id=s.user_id "
      "JOIN principals p ON p.id=u.principal_id WHERE s.id_hash GLOB 'gs:*' "
      "AND u.role='guest' AND u.status='active' AND p.kind='guest' AND p.status='admitted' "
      "AND s.expires_at>=? AND s.created_at BETWEEN ? AND ?",
      (now, now - min(shell_days, 90) * 86400, now)):
    # Unknown or malformed live sessions cannot break a tie in favour of a known origin.
    live.setdefault(row['principal_id'], set()).add(_session_origin_hash(row['id_hash']))
  for gid, hashes in live.items():
    matches = candidates.get(next(iter(hashes)), ()) if len(hashes) == 1 else ()
    if len(matches) == 1:
      c.execute('INSERT OR IGNORE INTO guest_shell_origins VALUES (?,?,?)', (gid, matches[0], now))


class _GuestSseSlot:
  __slots__ = ('principal_id', 'sock', 'cancelled', 'released')

  def __init__(self, principal_id, sock):
    self.principal_id = principal_id
    self.sock = sock
    self.cancelled = threading.Event()
    self.released = threading.Event()


def guest_sse_slot_cancelled(slot):
  return isinstance(slot, _GuestSseSlot) and slot.cancelled.is_set()


class GuestTokensMixin:
  def _init_guest_limits(self):
    self._guest_limit_lock = threading.Lock()
    self._guest_invalid = security.LoginThrottle(10, 60, self.now)
    self._guest_reads = security.LoginThrottle(120, 60, self.now)
    self._guest_writes = security.LoginThrottle(20, 60, self.now)
    self._guest_sse_connects = security.LoginThrottle(10, 60, self.now)
    self._guest_sse_by_principal = {}
    self._guest_sse_slots = {}
    self._guest_sse_total = 0
    self._guest_last_used = {}
    self._shell_session_touches = {}
    self._env_origins = frozenset(self._env_trusted_origins())
    self._preflight_origins = self._active_guest_origins(self.db.conn)

  # --- org identity & trusted HTTPS origins --------------------------------

  def org_name(self, conn=None):
    custom = (getattr(self.settings, 'org_name', '') or '').strip()
    if custom:
      return custom
    pub = (getattr(self.settings, 'public_url', '') or '').strip()
    if pub:
      host = urlsplit(pub).hostname
      if host:
        return host
    sql = "SELECT display_name FROM principals WHERE kind='owner' LIMIT 1"
    row = conn.execute(sql).fetchone() if conn is not None else self.db.one(sql)
    return row['display_name'] if row and row['display_name'] else 'Lyra'

  def guest_capabilities(self, *, shell=False):
    return {
      'projects': True,
      'guest_sse': True,
      'avatars': True,
      'self_avatar': bool(shell),
      **({'attachment_upload_v1': True, 'widget_v1': True, 'widget_v2': True, 'comments_v1': True, 'comments_widget_v1': True, 'compact_runs_v1': True} if shell else {}),
      'shell_remember_days': int(self.settings.guest_shell_remember_days),
    }

  def _env_trusted_origins(self):
    raw = getattr(self.settings, 'guest_trusted_origins', '') or ''
    if not raw.strip():
      return []
    try:
      return parse_trusted_origins_csv(raw)
    except ValueError:
      return []

  def _active_guest_origins(self, c):
    # Unauthenticated OPTIONS reads this snapshot only. Each source (DB and env)
    # has a separate cap so changing environment overrides never evicts a binding.
    rows = c.execute(
      "SELECT DISTINCT o.origin FROM guest_shell_origins o JOIN users u ON u.principal_id=o.principal_id "
      "JOIN principals p ON p.id=o.principal_id WHERE u.role='guest' AND u.status='active' "
      "AND p.kind='guest' AND p.status='admitted' LIMIT ?", (TRUSTED_ORIGIN_CAP + 1,)).fetchall()
    if len(rows) > TRUSTED_ORIGIN_CAP:
      raise RuntimeError('too many guest shell origins')
    return self._env_origins.union(r[0] for r in rows)

  @contextmanager
  def guest_origin_transaction(self):
    # Publish only committed membership, in commit order. Never authorize a principal from this cache.
    with self.db.lock:
      with self.db.tx() as c:
        yield c
        origins = self._active_guest_origins(c)
      self._preflight_origins = origins

  def is_trusted_guest_origin(self, raw_origin):
    try:
      canonical = normalize_trusted_origin(raw_origin, strict_header=True)
    except ValueError:
      return None
    return canonical if canonical in self._preflight_origins else None

  def guest_origin_allowed(self, c, gid, origin):
    return origin in self._env_origins or c.execute(
      'SELECT 1 FROM guest_shell_origins WHERE principal_id=? AND origin=?', (gid, origin)).fetchone() is not None

  def list_trusted_guest_origins(self):
    with self.db.lock:
      stored = legacy_guest_origins(self.db.conn)
    return {'legacy': True, 'origins': sorted(self._env_origins.union(stored)),
            'db_origins': stored, 'env_origins': sorted(self._env_origins)}

  @staticmethod
  def _delete_guest_shell_sessions(c, gid):
    users = "SELECT id FROM users WHERE principal_id=? AND role='guest'"
    if not c.execute(users, (gid,)).fetchone():
      raise ApiError(404, 'no_guest', 'unknown guest')
    where = f"WHERE user_id IN ({users}) AND id_hash GLOB 'gs:*'"
    hashes = [r[0] for r in c.execute('SELECT id_hash FROM web_sessions ' + where, (gid,))]
    c.execute('DELETE FROM web_sessions ' + where, (gid,))
    c.execute('DELETE FROM widget_private_states WHERE principal_id=?', (gid,))
    return hashes

  def revoke_guest_shell_sessions(self, gid):
    with self.db.tx() as c:
      hashes = self._delete_guest_shell_sessions(c, gid)
    self._clear_shell_touches(hashes)
    self.events.notify_sessions()
    return {'revoked_count': len(hashes), 'shell_sessions': {'active_count': 0, 'last_used_at': None}}

  def _set_guest_origin(self, c, gid, raw):
    try:
      origin = normalize_trusted_origin(raw) if raw is not None else None
    except ValueError as exc:
      raise ApiError(422, 'bad_origin', str(exc)) from None
    prev = c.execute('SELECT origin FROM guest_shell_origins WHERE principal_id=?', (gid,)).fetchone()
    if (prev[0] if prev else None) == origin:
      return None
    c.execute('DELETE FROM guest_shell_origins WHERE principal_id=?', (gid,))
    if origin:
      # Count distinct stored origins including disabled guests so re-enabling never exceeds the bound.
      stored = {r[0] for r in c.execute('SELECT DISTINCT origin FROM guest_shell_origins')}
      if len(stored | {origin}) > TRUSTED_ORIGIN_CAP:
        raise ApiError(422, 'too_many_origins', f'at most {TRUSTED_ORIGIN_CAP} distinct guest origins allowed')
      c.execute('INSERT INTO guest_shell_origins VALUES (?,?,?)', (gid, origin, self.now()))
    return self._delete_guest_shell_sessions(c, gid)

  def _shell_activity(self, c, bindings):
    """Active sessions for just the requested page, including unflushed rolling touches."""
    result = {gid: {'active_count': 0, 'last_used_at': None} for gid in bindings}
    if not bindings:
      return result
    overrides = {guest_shell_origin_hash(o) for o in self._env_origins}
    allowed = {gid: guest_shell_origin_hash(o) for gid, o in bindings.items() if o}
    now = self.now()
    cutoff = now - min(int(self.settings.guest_shell_remember_days), 90) * 86400
    ids = ','.join('?' for _ in bindings)
    rows = c.execute(
      "SELECT u.principal_id,s.id_hash,s.last_seen_at,s.expires_at FROM users u "
      "JOIN principals p ON p.id=u.principal_id JOIN web_sessions s ON s.user_id=u.id "
      f"WHERE u.principal_id IN ({ids}) AND u.role='guest' AND u.status='active' "
      "AND p.kind='guest' AND p.status='admitted' AND s.id_hash GLOB 'gs:*' AND s.created_at>=?",
      (*bindings, cutoff))
    for gid, sid, seen, expires in rows:
      origin_hash = _session_origin_hash(sid)
      if not origin_hash or (origin_hash != allowed.get(gid) and origin_hash not in overrides):
        continue
      with self._guest_limit_lock:
        touch = self._shell_session_touches.get(sid)
        if touch:
          seen, expires = max(seen, touch[0]), max(expires, touch[1])
      if expires >= now:
        item = result[gid]
        item['active_count'] += 1
        item['last_used_at'] = max(item['last_used_at'] or 0, seen)
    return result

  # --- debounced guest activity & lock-free throttles/caps -----------------

  def guest_last_used_at(self, principal_id, db_value, token_digest=None):
    with self._guest_limit_lock:
      entry = self._guest_last_used.get(principal_id)
      mem_ts = entry[0] if entry is not None and (token_digest is None or entry[2] == token_digest) else None
    if db_value is None:
      return mem_ts
    if mem_ts is None:
      return db_value
    return max(db_value, mem_ts)

  def _note_guest_token_use(self, principal_id, token_digest, db_last_used_at, now):
    with self._guest_limit_lock:
      entry = self._guest_last_used.get(principal_id)
      same = entry is not None and entry[2] == token_digest
      cur = entry[0] if same else db_last_used_at
      if same and db_last_used_at is not None and db_last_used_at > (cur or 0):
        cur = db_last_used_at
      if cur is None or now - cur >= GUEST_LAST_USED_STEP_SEC:
        first_dirty = entry[1] if same else now
        self._guest_last_used[principal_id] = [now, first_dirty, token_digest]

  def _clear_shell_touches(self, hashes):
    if not hashes:
      return
    with self._guest_limit_lock:
      for h in hashes:
        self._shell_session_touches.pop(h, None)

  def _snapshot_guest_activity(self, *, force=False):
    now = self.now()
    interval = max(1, int(self.settings.guest_last_used_flush_sec))
    with self._guest_limit_lock:
      due_tokens = [
        (gid, entry[0], entry[2]) for gid, entry in self._guest_last_used.items()
        if force or (now - entry[1]) >= interval
      ]
      due_sessions = [
        (sid, entry[0], entry[1]) for sid, entry in self._shell_session_touches.items()
        if force or (now - entry[2]) >= interval or entry[3] <= now + GUEST_LAST_USED_STEP_SEC
      ]
    return due_tokens, due_sessions

  def stage_guest_activity_flush(self, c, *, force=False):
    due_tokens, due_sessions = self._snapshot_guest_activity(force=force)
    if not due_tokens and not due_sessions:
      return None
    self._apply_guest_activity_flush(c, due_tokens, due_sessions)
    return due_tokens, due_sessions

  def ack_guest_activity_flush(self, receipt):
    if not receipt:
      return 0
    due_tokens, due_sessions = receipt
    with self._guest_limit_lock:
      for gid, flushed_ts, flushed_digest in due_tokens:
        cur = self._guest_last_used.get(gid)
        if cur is not None and cur[2] == flushed_digest and cur[0] <= flushed_ts:
          self._guest_last_used.pop(gid, None)
      for sid, seen_ts, exp_ts in due_sessions:
        cur = self._shell_session_touches.get(sid)
        if cur is not None:
          if cur[0] <= seen_ts and cur[1] <= exp_ts:
            self._shell_session_touches.pop(sid, None)
          else:
            cur[3] = max(cur[3], exp_ts)
    return len(due_tokens) + len(due_sessions)

  def flush_guest_activity(self, *, force=False):
    receipt = self._snapshot_guest_activity(force=force)
    if not receipt[0] and not receipt[1]:
      return 0
    try:
      with self.db.tx() as c:
        self._apply_guest_activity_flush(c, receipt[0], receipt[1])
    except sqlite3.ProgrammingError:
      return 0
    return self.ack_guest_activity_flush(receipt)

  @staticmethod
  def _apply_guest_activity_flush(c, due_tokens, due_sessions):
    for gid, ts, digest in due_tokens:
      c.execute(
        'UPDATE guest_tokens SET last_used_at=? WHERE principal_id=? '
        'AND token_hash=? AND (last_used_at IS NULL OR last_used_at < ?)',
        (ts, gid, digest, ts),
      )
    for sid, seen_ts, exp_ts in due_sessions:
      c.execute(
        'UPDATE web_sessions SET last_seen_at=?, expires_at=? WHERE id_hash=? AND last_seen_at < ?',
        (seen_ts, exp_ts, sid, seen_ts),
      )

  def _charge_guest_invalid(self, ip):
    with self._guest_limit_lock:
      wait = self._guest_invalid.retry_after([ip])
      if wait:
        raise ApiError(429, 'rate_limited', 'too many attempts', retry_after=wait)
      self._guest_invalid.fail([ip])

  def guest_bearer(self, token, ip, *, allowed=True):
    # Shared with MCP. Dispatch checks again after reading a body, under the resource lock.
    with self.db.lock:
      row = self.db.conn.execute(
        "SELECT p.*, t.ceiling, t.last_used_at, t.token_hash AS guest_digest FROM guest_tokens t JOIN principals p ON p.id=t.principal_id "
        "JOIN users u ON u.principal_id=p.id AND u.role='guest' AND u.status='active' "
        "WHERE t.token_hash=? AND t.enabled=1 AND t.ceiling!='disabled' AND p.kind='guest' AND p.status='admitted'",
        (security.token_hash(token),)).fetchone()
    if not row:
      self._charge_guest_invalid(ip)
      raise invalid_guest_token()
    if not allowed:
      raise invalid_guest_token()
    self._note_guest_token_use(row['id'], row['guest_digest'], row['last_used_at'], self.now())
    return row

  def guest_shell_bearer(self, token, origin, ip, *, allowed=True, touch=True):
    approved = self.is_trusted_guest_origin(origin)
    if not approved:
      raise ApiError(403, 'origin_not_allowed', 'origin is not allowed for guest shell access')
    sid_hash = guest_shell_session_hash(approved, token)
    with self.db.lock:
      row = self.db.conn.execute(
        'SELECT p.*, s.persistent, s.created_at AS session_created_at, s.last_seen_at AS session_last_seen_at, '
        's.expires_at AS session_expires_at '
        'FROM web_sessions s JOIN users u ON u.id=s.user_id JOIN principals p ON p.id=u.principal_id '
        "WHERE s.id_hash=? AND u.role='guest' AND u.status='active' AND p.kind='guest' AND p.status='admitted'",
        (sid_hash,),
      ).fetchone()
      if not row or not self.guest_origin_allowed(self.db.conn, row['id'], approved):
        self._charge_guest_invalid(ip)
        raise invalid_guest_token()
      if not allowed:
        raise invalid_guest_token()
      now = self.now()
      hard_cap = row['session_created_at'] + min(int(self.settings.guest_shell_remember_days), 90) * 86400
      eff_expires = min(row['session_expires_at'], hard_cap)
      # Keep validation and touch under db.lock so a revocation cannot leave a late dirty entry.
      with self._guest_limit_lock:
        seen = self._shell_session_touches.get(sid_hash)
        if seen is not None:
          eff_expires = max(eff_expires, min(seen[1], hard_cap))
        prev_seen = seen[0] if seen is not None else row['session_last_seen_at']
        if touch and eff_expires >= now and now - prev_seen >= GUEST_LAST_USED_STEP_SEC:
          # Remembered sessions report activity too, but must never extend their expiry.
          if not row['persistent']:
            eff_expires = min(now + self.settings.session_idle_hours * 3600, hard_cap)
          first_dirty = seen[2] if seen is not None else now
          prev_db_exp = seen[3] if seen is not None else row['session_expires_at']
          self._shell_session_touches[sid_hash] = [now, eff_expires, first_dirty, prev_db_exp]
      if eff_expires < now:
        self._charge_guest_invalid(ip)
        raise invalid_guest_token()
    principal = dict(row)
    principal['shell_session_hash'] = sid_hash
    principal['shell_origin'] = approved
    principal['shell_persistent'] = bool(row['persistent'])
    principal['shell_expires_at'] = eff_expires
    principal['ceiling'] = 'read_post'
    return principal

  def guest_shell_session_valid(self, c, guest):
    approved = guest.get('shell_origin')
    sid_hash = guest.get('shell_session_hash')
    if not approved or not sid_hash or _session_origin_hash(sid_hash) != guest_shell_origin_hash(approved):
      return False
    if not self.guest_origin_allowed(c, guest['id'], approved):
      return False
    row = c.execute(
      'SELECT s.persistent, s.created_at, s.expires_at '
      'FROM web_sessions s JOIN users u ON u.id=s.user_id JOIN principals p ON p.id=u.principal_id '
      "WHERE s.id_hash=? AND p.id=? AND u.role='guest' AND u.status='active' AND p.kind='guest' AND p.status='admitted'",
      (sid_hash, guest['id']),
    ).fetchone()
    if not row:
      return False
    now = self.now()
    hard_cap = row['created_at'] + min(int(self.settings.guest_shell_remember_days), 90) * 86400
    eff_expires = min(row['expires_at'], hard_cap)
    with self._guest_limit_lock:
      touch = self._shell_session_touches.get(sid_hash)
      if touch is not None:
        eff_expires = max(eff_expires, min(touch[1], hard_cap))
    return eff_expires >= now

  def guest_shell_session_now(self, c, guest):
    if not self.guest_shell_session_valid(c, guest):
      raise invalid_guest_token()
    return True

  @staticmethod
  def guest_ceiling_now(c, guest):
    # The request body may have arrived after a rotation, pause or change of ceiling.
    row = c.execute("SELECT ceiling FROM guest_tokens t JOIN users u ON u.principal_id=t.principal_id "
                    "JOIN principals p ON p.id=t.principal_id WHERE t.principal_id=? AND token_hash=? "
                    "AND enabled=1 AND ceiling!='disabled' AND u.status='active' AND p.status='admitted'",
                    (guest['id'], guest['guest_digest'])).fetchone()
    if not row:
      raise invalid_guest_token()
    return row[0]

  def guest_me_view(self, guest, *, shell=False):
    from .guests import guest_can_message_agents, guest_live_widget_enabled, guest_widget_edit_flags
    with self.db.lock:
      can_agents = guest_can_message_agents(self.db.conn, guest['id'])
      can_live = guest_live_widget_enabled(self.db.conn, guest)
      edit_flags = guest_widget_edit_flags(self.db.conn, guest)
      org = self.org_name(self.db.conn)
      row = self.db.conn.execute('SELECT avatar FROM principals WHERE id=?', (guest['id'],)).fetchone()
      avatar = loads(row['avatar']) if row else None
    return guest_identity(
      guest,
      org_name=org,
      can_message_agents=can_agents,
      can_create_live_widget=can_live,
      edit_flags=edit_flags,
      capabilities=self.guest_capabilities(shell=shell),
      avatar=avatar,
      shell=shell,
    )

  def charge_guest_read(self, guest):
    with self._guest_limit_lock:
      key = [guest['id']]
      wait = self._guest_reads.retry_after(key)
      if wait:
        raise ApiError(429, 'rate_limited', 'too many reads', retry_after=wait)
      self._guest_reads.fail(key)

  def charge_guest_write(self, guest):
    with self._guest_limit_lock:
      key = [guest['id']]
      wait = self._guest_writes.retry_after(key)
      if wait:
        raise ApiError(429, 'rate_limited', 'too many writes', retry_after=wait)
      self._guest_writes.fail(key)

  def charge_guest_sse_connect(self, guest):
    with self._guest_limit_lock:
      key = [guest['id']]
      wait = self._guest_sse_connects.retry_after(key)
      if wait:
        raise ApiError(429, 'rate_limited', 'too many event stream connections', retry_after=wait)
      self._guest_sse_connects.fail(key)

  @staticmethod
  def _is_sse_peer_closed(sock):
    if sock is None or not isinstance(sock, socket.socket):
      return False
    try:
      if sock.fileno() < 0:
        return True
      readable, _, exceptional = select.select([sock], [], [sock], 0)
    except (OSError, ValueError):
      return True
    if exceptional:
      return True
    if not readable:
      return False
    old_timeout = None
    try:
      old_timeout = sock.gettimeout()
      sock.settimeout(0.0)
      if isinstance(sock, ssl.SSLSocket):
        chunk = sock.recv(1)
        return chunk == b''
      chunk = sock.recv(1, socket.MSG_PEEK)
      return chunk == b''
    except (BlockingIOError, TimeoutError, ssl.SSLWantReadError, ssl.SSLWantWriteError):
      return False
    except (OSError, ValueError, ssl.SSLError):
      return True
    finally:
      if old_timeout is not None:
        try:
          sock.settimeout(old_timeout)
        except OSError:
          pass

  def reap_dead_guest_sse_slots(self, *, wait_sec=0.0):
    with self._guest_limit_lock:
      slots = list(self._guest_sse_slots.values())
    newly_dead = [s for s in slots if not s.cancelled.is_set() and self._is_sse_peer_closed(s.sock)]
    already_dead = [s for s in slots if s.cancelled.is_set()]
    if newly_dead:
      for s in newly_dead:
        s.cancelled.set()
      self.events.notify_sessions()
    dead = newly_dead + already_dead
    if not dead:
      return 0
    if wait_sec > 0:
      deadline = time.monotonic() + wait_sec
      for s in dead:
        remaining = deadline - time.monotonic()
        if remaining > 0 and not s.released.is_set():
          s.released.wait(remaining)
      return sum(1 for s in dead if s.released.is_set())
    return len(newly_dead)

  def acquire_guest_sse_slot(self, principal_id, sock=None):
    for attempt in range(2):
      with self._guest_limit_lock:
        total_ok = self._guest_sse_total < int(self.settings.guest_max_sse_total)
        cur = self._guest_sse_by_principal.get(principal_id, 0)
        per_ok = cur < int(self.settings.guest_max_sse_per_principal)
        if total_ok and per_ok:
          slot = _GuestSseSlot(principal_id, sock)
          self._guest_sse_slots[slot] = slot
          self._guest_sse_by_principal[principal_id] = cur + 1
          self._guest_sse_total += 1
          return slot
      if attempt == 0:
        self.reap_dead_guest_sse_slots(wait_sec=0.25)
        continue
      return None
    return None

  def release_guest_sse_slot(self, slot):
    if not isinstance(slot, _GuestSseSlot):
      return
    with self._guest_limit_lock:
      entry = self._guest_sse_slots.pop(slot, None)
      if entry is not None:
        principal_id = entry.principal_id
        cur = self._guest_sse_by_principal.get(principal_id, 0)
        if cur <= 1:
          self._guest_sse_by_principal.pop(principal_id, None)
        else:
          self._guest_sse_by_principal[principal_id] = cur - 1
        if self._guest_sse_total > 0:
          self._guest_sse_total -= 1
    slot.released.set()

  def _guest_ceiling(self, c, gid, ceiling, actor_id):
    if ceiling not in ('disabled', 'read_only', 'read_post'):
      raise ApiError(422, 'bad_ceiling', 'invalid Guest API ceiling')
    prev = c.execute('SELECT ceiling FROM guest_tokens WHERE principal_id=?', (gid,)).fetchone()
    c.execute('UPDATE guest_tokens SET ceiling=?, updated_at=?, updated_by_principal_id=? WHERE principal_id=?',
              (ceiling, self.now(), actor_id, gid))
    if ceiling == 'disabled':
      self._clear_guest_token(c, gid, actor_id)
    elif prev and prev['ceiling'] == 'read_post' and ceiling != 'read_post':
      self._end_guest_live_widgets(c, gid, self.now(), token_only=True, reason='Guest API ceiling changed',
                                   ended_reason='guest_revoked', ended_by_principal_id=actor_id)

  def _clear_guest_token(self, c, gid, actor_id):
    now = self.now()
    self._end_guest_live_widgets(c, gid, now, token_only=True, reason='Guest token revoked',
                                 ended_reason='guest_revoked', ended_by_principal_id=actor_id)
    c.execute('DELETE FROM widget_private_states WHERE principal_id=?', (gid,))
    c.execute('UPDATE guest_tokens SET enabled=0, token_hash=NULL, token_prefix=NULL, '
              'can_create_live_widget=0, can_edit_widget_state=0, updated_at=?, updated_by_principal_id=? '
              'WHERE principal_id=?', (now, actor_id, gid))
    with self._guest_limit_lock:
      self._guest_last_used.pop(gid, None)

  def guest_token_control(self, actor, gid, action, data=None):
    with self.db.tx() as c:
      owner = actor['kind'] == 'owner'
      if not (owner or (actor['kind'] == 'guest' and actor['id'] == gid and action != 'revoke')):
        raise ApiError(403, 'forbidden', 'Guest account access denied')
      row = c.execute(
        "SELECT t.*, u.status AS user_status, p.status, "
        "COALESCE(i.can_edit_widget_state, 0) AS invite_can_edit_widget_state, "
        "COALESCE(i.can_create_live_widget, 0) AS invite_can_create_live_widget "
        "FROM guest_tokens t "
        "JOIN principals p ON p.id=t.principal_id JOIN users u ON u.principal_id=p.id "
        "LEFT JOIN guest_invites i ON i.guest_id=t.principal_id "
        "WHERE t.principal_id=? AND p.kind='guest' AND u.role='guest'", (gid,)).fetchone()
      if not row:
        raise ApiError(404, 'no_guest', 'unknown guest')
      if action == 'revoke':
        self._clear_guest_token(c, gid, actor['id'])
      else:
        if row['status'] != 'admitted' or row['user_status'] != 'active' or (
            action != 'get' and row['ceiling'] == 'disabled'):
          raise ApiError(409 if owner else 403, 'guest_token_disabled', 'Guest API access is disabled')
        if action == 'get':
          return _metadata(row, last_used_at=self.guest_last_used_at(gid, row['last_used_at'], row['token_hash']))
        if action == 'toggle':
          if set(data) != {'enabled'} or type(data['enabled']) is not bool:
            raise ApiError(422, 'bad_enabled', 'expected enabled boolean')
          if not data['enabled'] or row['token_hash']:
            c.execute('UPDATE guest_tokens SET enabled=?, updated_at=?, updated_by_principal_id=? WHERE principal_id=?',
                      (int(data['enabled']), self.now(), actor['id'], gid))
          else:
            action = 'rotate'
        if action == 'rotate':
          token = security.new_token('lyg')
          now = self.now()
          c.execute('UPDATE guest_tokens SET token_hash=?, token_prefix=?, enabled=1, rotated_at=?, '
                    'last_used_at=NULL, updated_at=?, updated_by_principal_id=? WHERE principal_id=?',
                    (security.token_hash(token), token[:10], now, now, actor['id'], gid))
          with self._guest_limit_lock:
            self._guest_last_used.pop(gid, None)
      fresh = c.execute(
        'SELECT t.*, COALESCE(i.can_edit_widget_state, 0) AS invite_can_edit_widget_state, '
        'COALESCE(i.can_create_live_widget, 0) AS invite_can_create_live_widget '
        'FROM guest_tokens t LEFT JOIN guest_invites i ON i.guest_id=t.principal_id '
        'WHERE t.principal_id=?', (gid,),
      ).fetchone()
      view = _metadata(fresh, last_used_at=self.guest_last_used_at(gid, fresh['last_used_at'], fresh['token_hash']))
      if action == 'rotate':
        view['token'] = token
    if action == 'revoke':
      self.events.notify()
    self.events.notify_sessions()
    return view
