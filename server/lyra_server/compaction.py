"""Owner/Consul requests and connector acknowledgements for context compaction."""

import re
import secrets

from .db import dumps, loads
from .events import ApiError


CANCELLABLE = ('queued', 'pending_turn_end')
ACTIVE = (*CANCELLABLE, 'applying')
RANK = {'queued': 0, 'pending_turn_end': 1, 'applying': 2, 'applied': 3, 'failed': 3}


def valid_percentage(value):
  return type(value) in (int, float) and 0 <= value <= 100


def _public_error(error):
  # Connector errors can include provider stderr, local paths, or host names.
  # Publish only diagnostics whose complete text is known to be safe.
  if error in ('The host restarted during compaction.', 'Compaction timed out.',
               'The provider does not support compaction.', 'The provider rejected compaction.',
               'The provider exited during compaction.', 'The provider failed to compact the context.'):
    return error
  if re.fullmatch(r'compact_failed: the provider command timed out after [0-9]{1,8} s', error or ''):
    return error
  return 'Compaction failed.'


class CompactionMixin:
  @staticmethod
  def _compact_row(c, pid):
    row = c.execute('SELECT * FROM agent_compact WHERE principal_id=?', (pid,)).fetchone()
    return dict(row) if row is not None else None

  def compact_view(self, pid):
    with self.db.read():        # Task #329: a read snapshot, not db.lock
      return self._compact_row(self.db.conn, pid)

  @staticmethod
  def compact_control(row):
    if row and row['status'] in ACTIVE:
      return {'request': {k: row[k] for k in ('request_id', 'origin', 'status', 'requested_at')}}
    return {'request': None}

  @staticmethod
  def _require_compact_capability(c, pid):
    agent = c.execute("SELECT p.kind,p.status,s.capabilities FROM principals p "
                      "LEFT JOIN presence s ON s.principal_id=p.id WHERE p.id=?", (pid,)).fetchone()
    if not agent or agent['kind'] != 'agent':
      raise ApiError(404, 'no_principal', 'unknown agent')
    if agent['status'] != 'admitted' or loads(agent['capabilities'], {}).get('compact') is not True:
      raise ApiError(422, 'unsupported_compact', 'the agent must be admitted and advertise compaction')

  def _compact_changed(self, c, pid):
    row = self._compact_row(c, pid)
    self.events.append(c, 'principal', id=pid, action='compact_updated',
                       request_id=row['request_id'], status=row['status'])
    return row

  def _start_compact(self, c, pid, status, now, *, requester=None, before=None):
    auto = requester is None
    rid = ('ca_' if auto else 'cp_') + secrets.token_hex(16)
    c.execute('INSERT OR REPLACE INTO agent_compact '
              '(principal_id,request_id,origin,status,requested_by_principal_id,requested_at,'
              'updated_at,acked_at,before_pct) VALUES (?,?,?,?,?,?,?,?,?)',
              (pid, rid, 'auto' if auto else 'manual', status, requester, now, now, now if auto else None, before))
    return self._compact_changed(c, pid)

  def request_compact(self, actor, pid, data, *, is_admin):
    with self.db.tx() as c:
      self._require_model_operator(c, actor, is_admin)
      if data != {}:
        raise ApiError(422, 'bad_compact_request', 'expected an empty object')
      self._require_compact_capability(c, pid)
      row = self._compact_row(c, pid)
      if row and row['status'] in ACTIVE:
        return {'compact': row, 'already_requested': True}
      pres = self.presence_view(pid)
      row = self._start_compact(c, pid, 'pending_turn_end' if self._in_turn(pres) else 'queued',
                                self.now(), requester=actor['id'])
    self.events.notify()
    return {'compact': row, 'already_requested': False}

  def cancel_compact(self, actor, pid, expected, *, is_admin):
    with self.db.tx() as c:
      self._require_model_operator(c, actor, is_admin)
      if (not is_admin or expected is not None) and not (expected or '').strip():
        raise ApiError(422, 'expected_request_id_required', 'provide expected_request_id in the query')
      row = self._compact_row(c, pid)
      if not row:
        raise ApiError(404, 'no_compact', 'no compaction was requested for this agent')
      if expected is not None and row['request_id'] != expected:
        raise ApiError(409, 'stale_request', 'the current request differs from the one inspected')
      if row['status'] not in CANCELLABLE:
        raise ApiError(409, 'compact_not_cancellable', 'compaction can no longer be cancelled')
      c.execute("UPDATE agent_compact SET status='cancelled',updated_at=? WHERE principal_id=?", (self.now(), pid))
      row = self._compact_changed(c, pid)
    self.events.notify()
    return {'compact': row}

  def _ack_compact(self, c, pid, ack, now):
    if not isinstance(ack, dict) or ack.get('status') not in ('pending_turn_end', 'applying', 'applied', 'failed'):
      raise ApiError(422, 'bad_compact_ack', 'expected a compaction acknowledgement status')
    status, rid = ack['status'], ack.get('request_id')
    before, after, error = ack.get('before_pct'), ack.get('after_pct'), ack.get('error')
    if any(v is not None and not valid_percentage(v) for v in (before, after)):
      raise ApiError(422, 'bad_compact_ack', 'percentages must be numbers from 0 to 100 or null')
    if error is not None and (not isinstance(error, str) or len(error) > 240):
      raise ApiError(422, 'bad_compact_ack', 'error must be at most 240 characters')
    row = self._compact_row(c, pid)
    if rid is None and ack.get('origin') == 'auto' and status == 'applying':
      if row and row['status'] in ACTIVE:
        if row['origin'] == 'manual':
          raise ApiError(409, 'manual_request_active', 'a manual compaction is active')
        return row
      self._require_compact_capability(c, pid)
      return self._start_compact(c, pid, status, now, before=before)
    if not isinstance(rid, str) or not rid:
      raise ApiError(422, 'bad_compact_ack', 'expected a request_id')
    if not row or row['request_id'] != rid:
      raise ApiError(409, 'stale_request', 'this request was replaced or never existed')
    current = row['status']
    if current == status:
      if status != 'applied' or row['after_pct'] is not None or after is None:
        return row
      c.execute('UPDATE agent_compact SET after_pct=?,updated_at=? WHERE principal_id=?', (after, now, pid))
    else:
      if current not in ACTIVE or RANK[status] < RANK[current]:
        raise ApiError(409, 'invalid_transition', f'a {current} request cannot move to {status}')
      c.execute('UPDATE agent_compact SET status=?,error=?,acked_at=?,updated_at=?,'
                'before_pct=COALESCE(before_pct,?),after_pct=? WHERE principal_id=?',
                (status, _public_error(error) if status == 'failed' else None, now, now, before,
                 after if status == 'applied' else None, pid))
    if status == 'applied':
      # A standalone ack can precede the heartbeat that clears the old usage.
      presence = c.execute('SELECT status FROM presence WHERE principal_id=?', (pid,)).fetchone()
      if presence:
        reported = loads(presence['status'], {})
        reported['context_pct'] = after
        c.execute('UPDATE presence SET status=? WHERE principal_id=?', (dumps(reported), pid))
    return self._compact_changed(c, pid)

  def ack_compact(self, principal, data):
    with self.db.tx() as c:
      row = self._ack_compact(c, principal['id'], data, self.now())
    self.events.notify()
    return {'compact': row, 'compact_control': self.compact_control(row)}
