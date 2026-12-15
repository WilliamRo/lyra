"""Browser-managed Guest credentials & Guest Shell sessions. No agent seats, OAuth grants or cookies are minted here."""

import hashlib
import select
import socket
import sqlite3
import ssl
import threading
import time
from urllib.parse import urlsplit

from . import security
from .config import TRUSTED_ORIGIN_CAP, normalize_trusted_origin, parse_trusted_origins_csv
from .db import dumps, loads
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


def guest_shell_session_hash(origin, token):
  digest = hashlib.sha256(f'guest_shell:{origin}:{token}'.encode('utf-8')).hexdigest()
  return f'gs:{guest_shell_origin_hash(origin)}:{digest}'


def guest_identity(guest, *, org_name='Lyra', can_message_agents=False, capabilities=None, avatar=None, shell=False):
  return {
    'id': guest['id'],
    'name': guest['display_name'],
    'ceiling': 'read_post' if shell else guest['ceiling'],
    'org_name': org_name,
    'can_message_agents': bool(can_message_agents),
    'federation_version': 1,
    'capabilities': dict(capabilities or {}),
    'avatar': avatar,
  }


def _metadata(row, *, last_used_at=None):
  return {'enabled': bool(row['enabled']), 'ceiling': row['ceiling'],
          'has_token': row['token_hash'] is not None, 'prefix': row['token_prefix'],
          'rotated_at': row['rotated_at'], 'last_used_at': last_used_at}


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

  def _stored_trusted_origins(self, conn=None):
    sql = 'SELECT value FROM owner_prefs WHERE key=?'
    row = conn.execute(sql, (TRUSTED_ORIGINS_KEY,)).fetchone() if conn is not None else self.db.one(sql, (TRUSTED_ORIGINS_KEY,))
    if not row:
      return []
    parsed = loads(row['value'], [])
    if not isinstance(parsed, list):
      return []
    out = []
    seen = set()
    for item in parsed:
      try:
        origin = normalize_trusted_origin(item)
      except ValueError:
        continue
      if origin not in seen:
        seen.add(origin)
        out.append(origin)
    return sorted(out)

  def _trusted_origins_view(self, conn=None):
    db_origins = self._stored_trusted_origins(conn)
    env_origins = self._env_trusted_origins()
    origins = sorted(set(db_origins) | set(env_origins))[:TRUSTED_ORIGIN_CAP]
    return {'origins': origins, 'db_origins': db_origins, 'env_origins': env_origins}

  def trusted_guest_origins(self, conn=None):
    return self._trusted_origins_view(conn)['origins']

  def is_trusted_guest_origin(self, raw_origin, conn=None):
    if not raw_origin:
      return None
    try:
      canonical = normalize_trusted_origin(raw_origin, strict_header=True)
    except ValueError:
      return None
    if canonical in set(self.trusted_guest_origins(conn)):
      return canonical
    return None

  def list_trusted_guest_origins(self):
    return self._trusted_origins_view()

  def add_trusted_guest_origin(self, data):
    if not isinstance(data, dict) or set(data) != {'origin'}:
      raise ApiError(422, 'bad_origin', 'expected an origin field')
    try:
      origin = normalize_trusted_origin(data['origin'])
    except ValueError as exc:
      raise ApiError(422, 'bad_origin', str(exc)) from None
    now = self.now()
    with self.db.tx() as c:
      stored = self._stored_trusted_origins(c)
      env_origins = set(self._env_trusted_origins())
      if origin not in stored and origin not in env_origins:
        combined = set(stored) | env_origins | {origin}
        if len(combined) > TRUSTED_ORIGIN_CAP:
          raise ApiError(422, 'too_many_origins', f'at most {TRUSTED_ORIGIN_CAP} trusted origins allowed')
        stored = sorted(set(stored) | {origin})
        c.execute(
          'INSERT INTO owner_prefs(key, value, updated_at) VALUES (?, ?, ?) '
          'ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at',
          (TRUSTED_ORIGINS_KEY, dumps(stored), now),
        )
      view = self._trusted_origins_view(c)
    return {'origin': origin, **view}

  def remove_trusted_guest_origin(self, data):
    if not isinstance(data, dict) or set(data) != {'origin'}:
      raise ApiError(422, 'bad_origin', 'expected an origin field')
    try:
      origin = normalize_trusted_origin(data['origin'])
    except ValueError as exc:
      raise ApiError(422, 'bad_origin', str(exc)) from None
    if origin in set(self._env_trusted_origins()):
      raise ApiError(409, 'env_managed_origin',
                     'origin is configured via LYRA_GUEST_TRUSTED_ORIGINS and cannot be removed from the UI')
    prefix = f'gs:{guest_shell_origin_hash(origin)}:'
    now = self.now()
    with self.db.tx() as c:
      stored = [o for o in self._stored_trusted_origins(c) if o != origin]
      c.execute(
        'INSERT INTO owner_prefs(key, value, updated_at) VALUES (?, ?, ?) '
        'ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at',
        (TRUSTED_ORIGINS_KEY, dumps(stored), now),
      )
      c.execute('DELETE FROM web_sessions WHERE id_hash LIKE ?', (prefix + '%',))
      view = self._trusted_origins_view(c)
    with self._guest_limit_lock:
      for sid_hash in [k for k in self._shell_session_touches if k.startswith(prefix)]:
        self._shell_session_touches.pop(sid_hash, None)
    self.events.notify_sessions()
    return {'origin': origin, **view}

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

  def guest_shell_bearer(self, token, origin, ip, *, allowed=True):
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
    if not row:
      self._charge_guest_invalid(ip)
      raise invalid_guest_token()
    now = self.now()
    hard_cap = row['session_created_at'] + min(int(self.settings.guest_shell_remember_days), 90) * 86400
    eff_expires = min(row['session_expires_at'], hard_cap)
    with self._guest_limit_lock:
      touch = self._shell_session_touches.get(sid_hash)
      if touch is not None:
        eff_expires = max(eff_expires, min(touch[1], hard_cap))
    if eff_expires < now:
      self._charge_guest_invalid(ip)
      raise invalid_guest_token()
    if not allowed:
      raise invalid_guest_token()
    if not row['persistent']:
      with self._guest_limit_lock:
        touch = self._shell_session_touches.get(sid_hash)
        prev_seen = touch[0] if touch is not None else row['session_last_seen_at']
        if prev_seen is None or now - prev_seen >= GUEST_LAST_USED_STEP_SEC:
          new_exp = min(now + self.settings.session_idle_hours * 3600, hard_cap)
          first_dirty = touch[2] if touch is not None else now
          prev_db_exp = touch[3] if touch is not None else row['session_expires_at']
          self._shell_session_touches[sid_hash] = [now, new_exp, first_dirty, prev_db_exp]
          eff_expires = max(eff_expires, new_exp)
    principal = dict(row)
    principal['shell_session_hash'] = sid_hash
    principal['shell_origin'] = approved
    principal['shell_persistent'] = bool(row['persistent'])
    principal['shell_expires_at'] = eff_expires
    principal['ceiling'] = 'read_post'
    return principal

  def guest_shell_session_valid(self, c, guest):
    approved = self.is_trusted_guest_origin(guest.get('shell_origin'), c)
    if not approved:
      return False
    sid_hash = guest.get('shell_session_hash')
    if not sid_hash:
      return False
    row = c.execute(
      'SELECT s.persistent, s.created_at, s.expires_at '
      'FROM web_sessions s JOIN users u ON u.id=s.user_id JOIN principals p ON p.id=u.principal_id '
      "WHERE s.id_hash=? AND u.role='guest' AND u.status='active' AND p.kind='guest' AND p.status='admitted'",
      (sid_hash,),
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
    from .guests import guest_can_message_agents
    with self.db.lock:
      can_agents = guest_can_message_agents(self.db.conn, guest['id'])
      org = self.org_name(self.db.conn)
      row = self.db.conn.execute('SELECT avatar FROM principals WHERE id=?', (guest['id'],)).fetchone()
      avatar = loads(row['avatar']) if row else None
    return guest_identity(
      guest,
      org_name=org,
      can_message_agents=can_agents,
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
    c.execute('UPDATE guest_tokens SET ceiling=?, updated_at=?, updated_by_principal_id=? WHERE principal_id=?',
              (ceiling, self.now(), actor_id, gid))
    if ceiling == 'disabled':
      self._clear_guest_token(c, gid, actor_id)

  def _clear_guest_token(self, c, gid, actor_id):
    c.execute('UPDATE guest_tokens SET enabled=0, token_hash=NULL, token_prefix=NULL, updated_at=?, '
              'updated_by_principal_id=? WHERE principal_id=?', (self.now(), actor_id, gid))
    with self._guest_limit_lock:
      self._guest_last_used.pop(gid, None)

  def guest_token_control(self, actor, gid, action, data=None):
    with self.db.tx() as c:
      owner = actor['kind'] == 'owner'
      if not (owner or (actor['kind'] == 'guest' and actor['id'] == gid and action != 'revoke')):
        raise ApiError(403, 'forbidden', 'Guest account access denied')
      row = c.execute(
        "SELECT t.*, u.status AS user_status, p.status FROM guest_tokens t "
        "JOIN principals p ON p.id=t.principal_id JOIN users u ON u.principal_id=p.id "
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
      fresh = c.execute('SELECT * FROM guest_tokens WHERE principal_id=?', (gid,)).fetchone()
      view = _metadata(fresh, last_used_at=self.guest_last_used_at(gid, fresh['last_used_at'], fresh['token_hash']))
      if action == 'rotate':
        view['token'] = token
    self.events.notify_sessions()
    return view
