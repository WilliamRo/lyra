# =============================================================================
# events.py: API errors, the transition-only event log, and wake-ups.
# =============================================================================

from collections import deque
import threading
import time

from .db import dumps, loads


class ApiError(Exception):
  """An error with an HTTP status and a stable machine-readable code."""

  def __init__(self, status, code, message='', **extra):
    super().__init__(message or code)
    self.status = status
    self.code = code
    self.message = message or code
    self.extra = extra

  def body(self):
    return {'error': self.code, 'message': self.message, **self.extra}


RING_SIZE = 4096        # decoded recent events kept in memory for SSE readers (Task #259 B)
REFRESH_SEC = 1.0       # without a notify, readers look for new rows at most this often


class EventLog:
  """Append events inside caller transactions; wake SSE readers after commit.

  Task #259 B: SSE readers no longer query SQLite on every wake. A bounded ring holds the newest decoded events,
  and one reader at a time reads the rows after its top: after a notify, or at most once a second otherwise
  (some appends never notify). wait() compares in-memory ids; since() serves cursors the ring covers and falls
  back to SQL for older ones. Only the SSE loops read the ring (since(..., cached=True), right after their
  wait()); every other caller reads SQL and sees its own writes at once. Never call wait() while holding db.lock:
  the refresher needs it.
  """

  def __init__(self, db, clock, ring_size=RING_SIZE):
    self.db = db
    self.clock = clock
    self.cv = threading.Condition()
    self._closed = False
    self._session_seq = 0
    self._gen = 0                     # bumps on every notify, so a reader never sleeps through one
    self._ring = deque(maxlen=ring_size)
    self._ring_lock = threading.Lock()
    self._top = None                  # newest id read into memory (None until the first read)
    self._floor = None                # the ring holds every event with floor < id <= top
    self._dirty = True
    self._refreshing = False
    self._read_at = 0.0
    self.appended = 0                 # bumps on every append (Task #329: a check-in notifies only after one)

  @property
  def closed(self):
    return self._closed

  @property
  def session_seq(self):
    with self.cv:
      return self._session_seq

  def close(self):
    """Wake idle SSE readers during server shutdown."""
    with self.cv:
      self._closed = True
      self.cv.notify_all()

  def append(self, conn, type_, **payload):
    conn.execute(
      'INSERT INTO events(ts, type, payload) VALUES (?, ?, ?)',
      (self.clock(), type_, dumps(payload)),
    )
    self.appended += 1

  def notify(self):
    with self.cv:
      self._dirty = True
      self._gen += 1
      self.cv.notify_all()

  def notify_sessions(self):
    """Wake SSE readers immediately to re-check session validity without writing an event row."""
    with self.cv:
      self._session_seq += 1
      self._gen += 1
      self.cv.notify_all()

  def refresh(self, force=False):
    """Read new rows into the ring if a notify (or a second) has passed; return the newest id in memory.

    One reader reads while the others wait for it, so a burst of wakes costs one query.
    """
    with self.cv:
      while self._refreshing:
        self.cv.wait()
      now = time.monotonic()
      if not (force or self._top is None or self._dirty or now - self._read_at >= REFRESH_SEC):
        return self._top
      self._refreshing, self._dirty, self._read_at = True, False, now
      after = self._top
    rows, top = [], after
    try:
      if after is None:
        top = self.latest_id()
      else:
        rows = self.db.all('SELECT id, ts, type, payload FROM events WHERE id > ? ORDER BY id', (after,))
    finally:
      with self._ring_lock:
        if after is None:
          self._floor = top
        for r in rows:
          if len(self._ring) == self._ring.maxlen:
            self._floor = self._ring[0]['id']
          self._ring.append({'id': r['id'], 'ts': r['ts'], 'type': r['type'], 'payload': loads(r['payload'], {})})
        if rows:
          top = rows[-1]['id']
        self._top = top
      with self.cv:
        self._refreshing = False
        self.cv.notify_all()
    return top

  def after_prune(self):
    """Drop ring entries whose rows were pruned; with every row gone, the ring top falls back to the table.

    Otherwise a fully pruned table (latest_id() 0) under a stale ring top would wake readers for events that no
    longer exist, over and over.
    """
    with self.cv:                     # one refresher at a time: a refresh in flight cannot restore the old top
      while self._refreshing:
        self.cv.wait()
      self._refreshing = True
    try:
      oldest, latest = self.oldest_id(), self.latest_id()
      with self._ring_lock:
        while self._ring and (oldest is None or self._ring[0]['id'] < oldest):
          self._ring.popleft()
        if oldest is None:
          self._top = self._floor = latest
        elif self._floor is not None and self._floor < oldest - 1:
          self._floor = oldest - 1
    finally:
      with self.cv:
        self._refreshing, self._dirty = False, True
        self.cv.notify_all()

  def latest_id(self):
    row = self.db.one('SELECT MAX(id) FROM events')
    return int(row[0] or 0)

  def oldest_id(self):
    row = self.db.one('SELECT MIN(id) FROM events')
    return int(row[0]) if row and row[0] is not None else None

  def since(self, last_id, limit=200, max_id=None, *, cached=False):
    last_id, limit = int(last_id), int(limit)
    with self._ring_lock:
      if cached and self._floor is not None and last_id >= self._floor and (max_id is None or int(max_id) <= self._top):
        out = []
        for ev in reversed(self._ring):
          if ev['id'] <= last_id:
            break
          if max_id is None or ev['id'] <= int(max_id):
            out.append(ev)
        out.reverse()
        return [dict(ev, payload=dict(ev['payload'])) for ev in out[:limit]]
    if max_id is None:
      rows = self.db.all(
        'SELECT id, ts, type, payload FROM events WHERE id > ? ORDER BY id LIMIT ?',
        (int(last_id), int(limit)),
      )
    else:
      rows = self.db.all(
        'SELECT id, ts, type, payload FROM events WHERE id > ? AND id <= ? ORDER BY id LIMIT ?',
        (int(last_id), int(max_id), int(limit)),
      )
    return [{'id': r['id'], 'ts': r['ts'], 'type': r['type'], 'payload': loads(r['payload'], {})}
            for r in rows]

  def wait(self, last_id, timeout, *, session_seq=None):
    """Block until an event newer than last_id exists, session state changes, close() runs, or timeout passes.

    The check reads memory only; a timed-out wait still looks for rows appended without a notify.
    """
    deadline = time.monotonic() + max(0.0, timeout)
    while True:
      with self.cv:
        if self._closed:
          return False
        if session_seq is not None and self._session_seq != session_seq:
          return True
        gen = self._gen
      if self.refresh() > last_id:
        return True
      with self.cv:
        if self._closed:
          return False
        if session_seq is not None and self._session_seq != session_seq:
          return True
        if self._gen != gen:
          continue                    # a notify landed while we read: read again
        remaining = deadline - time.monotonic()
        if remaining <= 0:
          return False
        self.cv.wait(remaining)

  def prune(self, conn, before_ts, limit=1000):
    """Delete up to `limit` events older than before_ts, oldest first (ix_events_ts); return how many went."""
    return conn.execute(
      'DELETE FROM events WHERE id IN (SELECT id FROM events WHERE ts < ? ORDER BY ts LIMIT ?)',
      (before_ts, int(limit)),
    ).rowcount
