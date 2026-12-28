# =============================================================================
# security.py: Password hashing, opaque tokens, and login throttling.
# =============================================================================

import base64
import hashlib
import heapq
import hmac
import secrets
import threading
import time


SCRYPT_N, SCRYPT_R, SCRYPT_P = 2 ** 14, 8, 1


def hash_password(password):
  salt = secrets.token_bytes(16)
  dk = hashlib.scrypt(password.encode('utf-8'), salt=salt, n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P,
                      maxmem=64 * 1024 * 1024, dklen=32)
  b64 = lambda b: base64.b64encode(b).decode('ascii')  # noqa: E731
  return f'scrypt${SCRYPT_N}${SCRYPT_R}${SCRYPT_P}${b64(salt)}${b64(dk)}'


def verify_password(password, stored):
  try:
    algo, n, r, p, salt, dk = stored.split('$')
    if algo != 'scrypt':
      return False
    want = base64.b64decode(dk)
    got = hashlib.scrypt(password.encode('utf-8'), salt=base64.b64decode(salt), n=int(n),
                         r=int(r), p=int(p), maxmem=64 * 1024 * 1024, dklen=len(want))
    return hmac.compare_digest(got, want)
  except (ValueError, TypeError):
    return False


def new_token(prefix):
  return f'{prefix}_{secrets.token_urlsafe(32)}'


def token_hash(token):
  return hashlib.sha256(str(token).encode('utf-8')).hexdigest()


class LoginThrottle:
  """Bounded in-memory failure window per key (prunes expired entries, preserves active lockouts)."""

  def __init__(self, max_failures=5, window_sec=900, clock=time.time, max_keys=10000):
    self.max_failures = max_failures
    self.window = window_sec
    self.clock = clock
    self.max_keys = max(1, int(max_keys)) if max_keys is not None else None
    self._fails = {}
    self._last_prune = clock()
    self._lock = threading.Lock()

  def _recent(self, key, now):
    raw = self._fails.get(key)
    if not raw:
      return []
    vals = [t for t in raw if now - t < self.window]
    if vals:
      self._fails[key] = vals
    else:
      self._fails.pop(key, None)
    return vals

  def _prune_expired_locked(self, now):
    removed = 0
    for k in list(self._fails.keys()):
      vals = [t for t in self._fails[k] if now - t < self.window]
      if vals:
        self._fails[k] = vals
      else:
        del self._fails[k]
        removed += 1
    self._last_prune = now
    return removed

  def _enforce_cap_locked(self, now):
    if self.max_keys is None or len(self._fails) <= self.max_keys:
      return
    self._prune_expired_locked(now)
    excess = len(self._fails) - self.max_keys
    if excess <= 0:
      return
    # Prefer evicting non-locked-out buckets (fewest failures, then oldest activity) so active
    # lockouts and near-lockout targets survive floods of single-failure noise keys.
    # Only if every remaining slot is an active lockout, evict the lockout closest to expiry.
    victims = heapq.nsmallest(
      excess,
      self._fails.items(),
      key=lambda item: (
        len(item[1]) >= self.max_failures,
        item[1][0] if len(item[1]) >= self.max_failures else len(item[1]),
        item[1][-1],
      ),
    )
    for k, _ in victims:
      self._fails.pop(k, None)

  def prune(self):
    """Prune expired failure buckets and return the count removed."""
    now = self.clock()
    with self._lock:
      return self._prune_expired_locked(now)

  def retry_after(self, keys):
    """Seconds to wait if any key is over the limit, else 0."""
    now = self.clock()
    with self._lock:
      if self._fails and (now - self._last_prune >= self.window):
        self._prune_expired_locked(now)
      worst = 0
      for k in keys:
        vals = self._recent(k, now)
        if len(vals) >= self.max_failures:
          worst = max(worst, int(self.window - (now - vals[0])) + 1)
      return worst

  def fail(self, keys):
    now = self.clock()
    with self._lock:
      if self._fails and (now - self._last_prune >= self.window):
        self._prune_expired_locked(now)
      for k in keys:
        vals = self._recent(k, now)
        vals.append(now)
        if len(vals) > self.max_failures:
          vals = vals[-self.max_failures:]
        self._fails[k] = vals
      self._enforce_cap_locked(now)

  def clear(self, key):
    with self._lock:
      self._fails.pop(key, None)
