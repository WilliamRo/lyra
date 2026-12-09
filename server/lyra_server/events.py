# =============================================================================
# events.py: API errors, the transition-only event log, and wake-ups.
# =============================================================================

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


class EventLog:
  """Append events inside caller transactions; wake SSE readers after commit."""

  def __init__(self, db, clock):
    self.db = db
    self.clock = clock
    self.cv = threading.Condition()
    self._closed = False
    self._session_seq = 0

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

  def notify(self):
    with self.cv:
      self.cv.notify_all()

  def notify_sessions(self):
    """Wake SSE readers immediately to re-check session validity without writing an event row."""
    with self.cv:
      self._session_seq += 1
      self.cv.notify_all()

  def latest_id(self):
    row = self.db.one('SELECT MAX(id) FROM events')
    return int(row[0] or 0)

  def oldest_id(self):
    row = self.db.one('SELECT MIN(id) FROM events')
    return int(row[0]) if row and row[0] is not None else None

  def since(self, last_id, limit=200, max_id=None):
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
    """Block until an event newer than last_id exists, session state changes, close() runs, or timeout passes."""
    deadline = time.monotonic() + max(0.0, timeout)
    with self.cv:
      while not self._closed:
        if self.latest_id() > last_id:
          return True
        if session_seq is not None and self._session_seq != session_seq:
          return True
        remaining = deadline - time.monotonic()
        if remaining <= 0:
          return False
        self.cv.wait(remaining)
      return False

  def prune(self, conn, before_ts):
    conn.execute('DELETE FROM events WHERE ts < ?', (before_ts,))
