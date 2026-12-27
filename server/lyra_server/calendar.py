"""Native calendar. Project every read using the actor in the same database snapshot."""

from datetime import date, datetime, timedelta
import re
import unicodedata

from .db import dumps, loads
from .events import ApiError
from . import read_scope, wakeup_schedule


_SOURCE = ('source_conversation_id', 'source_message_id', 'source_task_id')
_WHEN = ('day_date', 'start_minute', 'end_minute', 'timezone')
_EDIT = frozenset((*_SOURCE, *_WHEN, 'scope', 'locked', 'title', 'notes'))
_BUSY = ('day_date', 'start_minute', 'end_minute')
_WEEK = ('Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday')
_NO_MOVE = dict(last_move_by=None, last_move_from_day=None, last_move_from_start=None,
                last_move_from_end=None, last_move_from_timezone=None, last_move_reason='', last_move_at=None)
_TRANSITIONS = {'complete': 'done', 'cancel': 'cancelled', 'reopen': 'open'}


def _invalid(message):
  raise ApiError(422, 'bad_calendar', message)


def _forbidden():
  raise ApiError(403, 'forbidden', 'Calendar access denied')


def calendar_allowed(principal):
  if not principal:
    return False
  p = dict(principal)
  return (p.get('status') == 'admitted' and
          (p.get('kind') == 'owner' or
           (p.get('kind') == 'agent' and p.get('role') in ('senator', 'consul'))))


def _actor(self, c, principal):
  read_scope.check_mcp_credential(self, principal)
  live = c.execute('SELECT * FROM principals WHERE id=?', (principal['id'],)).fetchone() if principal else None
  if not calendar_allowed(live):
    _forbidden()
  return live


def _positive(n, field):
  if type(n) is not int or not 0 < n < 2**63:
    _invalid(f'{field} must be a positive integer')
  return n


def _text(value, name, limit, required=False):
  if not isinstance(value, str):
    _invalid(f'{name} must be text')
  if any(unicodedata.category(ch) in ('Cc', 'Cs') for ch in value
         if name != 'notes' or ch not in '\r\n\t'):
    _invalid(f'{name} contains invalid characters')
  value = value.strip() if name != 'notes' else value
  if (required and not value) or len(value) > limit:
    _invalid(f'{name} must contain {int(required)} to {limit} characters')
  return value


def _day(s):
  if isinstance(s, str) and re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}', s):
    try:
      d = date.fromisoformat(s)
      if 1 < d.year < 9999:  # leave room for UTC offsets and the following midnight
        return d
    except ValueError:
      pass
  _invalid('Expected a valid date in YYYY-MM-DD format')


def _wall(d, minute, zone):
  local = datetime(d.year, d.month, d.day) + timedelta(minutes=minute)
  # The first occurrence is canonical at a fold. Never silently move a user
  # appointment out of a skipped hour. A date boundary may itself be skipped.
  if minute == 1440:
    return wakeup_schedule._slot(local, zone)
  stamp = local.replace(tzinfo=zone, fold=0).timestamp()
  if wakeup_schedule.local_wall(stamp, zone) != local:
    _invalid('That time does not exist in this timezone')
  return stamp


def _times(data):
  d = _day(data.get('day_date'))
  zone = wakeup_schedule.zone(data['timezone'])
  start, end = data.get('start_minute'), data.get('end_minute')
  if data['kind'] == 'errand':
    if start is not None or end is not None:
      _invalid('Errands have no start or end time')
    data.update(start_minute=None, end_minute=None, start_at=None, end_at=None)
    return
  if data['kind'] != 'event':
    _invalid('kind must be event or errand')
  if type(start) is not int or type(end) is not int or not 0 <= start < end <= 1440:
    _invalid('An event needs integer minutes with 0 <= start < end <= 1440')
  data.update(start_at=_wall(d, start, zone), end_at=_wall(d, end, zone))


def _fields(c, data, actor, supplied):
  owner = actor['kind'] == 'owner'
  if data['scope'] not in ('personal', 'lyra'):
    _invalid('scope must be personal or lyra')
  locked = data['locked']
  if type(locked) not in (int, bool) or locked not in (0, 1):
    _invalid('locked must be 0 or 1')
  if not owner and (locked or 'scope' in supplied and supplied['scope'] != 'lyra'):
    _forbidden()
  data['locked'] = int(locked)
  data['title'] = _text(data.get('title'), 'title', 160, True)
  data['notes'] = _text(data['notes'], 'notes', 2000)
  _times(data)
  # Linking a new source is a write. Remote MCP's read-all opt-in must
  # not grant the ability to cite an unjoined chat or project. Unrelated
  # edits to a shared entry can leave its existing references in place.
  member_only = read_scope.mcp_digest.get() is not None and any(k in supplied for k in _SOURCE)
  cid, mid, tid = (data.get(k) for k in _SOURCE)
  for key in _SOURCE:
    if data.get(key) is not None:
      _positive(data[key], key)
  if mid is not None:
    msg = c.execute('SELECT conversation_id FROM messages WHERE id=?', (mid,)).fetchone()
    if not msg or cid is not None and cid != msg['conversation_id']:
      _invalid('Invalid calendar source')
    cid = data['source_conversation_id'] = msg['conversation_id']
  if cid is not None:
    conv = c.execute('SELECT kind, task_id FROM conversations WHERE id=?', (cid,)).fetchone()
    if not conv or conv['kind'] == 'human_dm' and (not owner or not data['locked']):
      _invalid('Invalid calendar source')
    if (member_only or conv['kind'] == 'human_dm') and not c.execute(
        'SELECT 1 FROM conversation_members WHERE conversation_id=? AND principal_id=?', (cid, actor['id'])).fetchone():
      _invalid('Invalid calendar source')
    if tid is not None and conv['task_id'] is not None and conv['task_id'] != tid:
      _invalid('Source task and conversation do not agree')
  if tid is not None:
    task = c.execute('SELECT project_id FROM tasks WHERE id=?', (tid,)).fetchone()
    if not task or member_only and not c.execute(
        'SELECT 1 FROM project_members WHERE project_id=? AND principal_id=?',
        (task['project_id'], actor['id'])).fetchone():
      _invalid('Invalid calendar source')


def _get(c, eid, owner):
  row = c.execute('SELECT * FROM calendar_entries WHERE id=?', (_positive(eid, 'entry_id'),)).fetchone()
  if row is None:
    raise ApiError(404, 'no_calendar_entry', 'Calendar entry not found')
  if row['locked'] and not owner:
    raise ApiError(403, 'entry_locked', 'This entry is locked')
  return dict(row)


def _project(row, owner, *, conflict=False):
  if row['locked'] and not owner:
    if row['kind'] == 'errand':
      return None
    keys = _BUSY if conflict else (*_BUSY, 'kind', 'timezone', 'start_at', 'end_at')
    return dict(busy_only=True, **{key: row[key] for key in keys})
  return dict(row, weekday=_WEEK[_day(row['day_date']).weekday()])


def _conflicts(c, data, owner):
  if data['kind'] != 'event' or data.get('status', 'open') != 'open':
    return []
  rows = c.execute("SELECT * FROM calendar_entries WHERE kind='event' AND status='open' "
                   "AND start_at<? AND end_at>? AND id<>? ORDER BY start_at,id",
                   (data['end_at'], data['start_at'], data.get('id', 0)))
  return [_project(r, owner, conflict=True) for r in rows]


def _version(old, body, owner):
  if old['version'] != _positive(body.get('expected_version'), 'expected_version'):
    raise ApiError(409, 'version_conflict', 'This entry has changed', current=_project(old, owner))


def _history(c, eid, owner):
  result = []
  for row in c.execute('SELECT * FROM calendar_entry_history WHERE entry_id=? ORDER BY id', (eid,)):
    item = dict(row)
    before = loads(item.pop('before_json'))
    after = loads(item.pop('after_json'))
    # An unlock must not expose old titles, references or reasons from a private interval.
    if not owner and any(snapshot and snapshot['locked'] for snapshot in (before, after)):
      continue
    result.append(dict(item, before=before, after=after))
  return result


class CalendarMixin:

  @staticmethod
  def _calendar_next(c, now, owner):
    upcoming = c.execute("SELECT * FROM calendar_entries WHERE kind='event' AND status='open' AND start_at>=? "
                         "ORDER BY start_at,id LIMIT 1", (now,)).fetchone()
    return _project(upcoming, owner) if upcoming else None

  def calendar_next(self, principal):
    with self.db.read() as c:
      owner = _actor(self, c, principal)['kind'] == 'owner'
      entry = self._calendar_next(c, self.now(), owner)
      if entry and not entry.get('busy_only'):
        entry = {key: entry[key] for key in ('title', 'start_at')}
      return {'next_event': entry}

  def calendar_list(self, principal, *, start=None, end=None, tz=None):
    with self.db.read() as c:
      owner = _actor(self, c, principal)['kind'] == 'owner'
      now = self.now()
      zone = wakeup_schedule.zone('UTC' if tz is None else tz)
      today = datetime.fromtimestamp(now, zone).date()
      first = today if start is None else _day(start)
      last = first if end is None else _day(end)
      if not 0 <= (last - first).days < 366:
        _invalid('Choose an inclusive range of 1 to 366 days')
      has_today = first <= today <= last
      lo, hi = (wakeup_schedule._slot(datetime.combine(d, datetime.min.time()), zone)
                for d in (first, last + timedelta(days=1)))
      entries, errands = [], []
      rows = c.execute(
        "SELECT * FROM calendar_entries WHERE kind='event' AND start_at<? AND end_at>? "
        "AND (status='open' OR locked=0 OR ?) "
        "UNION ALL SELECT * FROM calendar_entries WHERE kind='errand' AND (locked=0 OR ?) "
        "AND (day_date BETWEEN ? AND ? OR (? AND status='open' AND day_date<?)) "
        "ORDER BY start_at,day_date,id",
        (hi, lo, owner, owner, first.isoformat(), last.isoformat(), has_today, today.isoformat()))
      for row in rows:
        entry = _project(row, owner)
        if (row['kind'] == 'errand' and row['status'] == 'open' and has_today
            and row['day_date'] <= today.isoformat()):
          if row['day_date'] != today.isoformat():
            entry.update(origin_day=row['day_date'], day_date=today.isoformat(), weekday=_WEEK[today.weekday()])
          errands.append(entry)
        entries.append(entry)
      return {'entries': entries, 'errands_today': errands, 'timezone': zone.key, 'today': today.isoformat(),
              'next_event': self._calendar_next(c, now, owner)}

  def calendar_free_busy(self, principal, **window):
    data = self.calendar_list(principal, **window)
    busy = [e for e in data['entries']
            if e['kind'] == 'event' and e.get('status', 'open') == 'open']
    return {'entries': busy, 'timezone': data['timezone'], 'today': data['today']}

  def calendar_get(self, principal, entry_id):
    with self.db.read() as c:
      owner = _actor(self, c, principal)['kind'] == 'owner'
      return {'entry': _project(_get(c, entry_id, owner), owner)}

  def calendar_history(self, principal, entry_id):
    with self.db.read() as c:
      owner = _actor(self, c, principal)['kind'] == 'owner'
      entry = _get(c, entry_id, owner)
      return {'history': _history(c, entry['id'], owner)}

  def calendar_conflicts(self, principal, body):
    with self.db.read() as c:
      owner = _actor(self, c, principal)['kind'] == 'owner'
      if not isinstance(body, dict) or set(body) - {*_WHEN, 'entry_id'}:
        _invalid('Expected event times and optional entry_id')
      data = dict({'timezone': 'UTC', 'kind': 'event'}, **body)
      if 'entry_id' in data:
        data['id'] = _get(c, data.pop('entry_id'), owner)['id']
      _times(data)
      return {'conflicts': _conflicts(c, data, owner)}

  def _calendar_record(self, c, actor, old, eid, action, reason, now):
    owner = actor['kind'] == 'owner'
    entry = _get(c, eid, owner)
    c.execute(
      'INSERT INTO calendar_entry_history(entry_id,actor_id,action,reason,before_json,after_json,'
      'source_conversation_id,source_message_id,source_task_id,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)',
      (eid, actor['id'], action, reason, dumps(old) if old else None, dumps(entry),
       *(entry[key] for key in _SOURCE), now))
    self.events.append(c, 'calendar')  # invalidation only, including while a private title changes
    return {'entry': _project(entry, owner), 'conflicts': _conflicts(c, entry, owner)}

  def calendar_create(self, principal, body):
    with self.db.tx() as c:
      actor = _actor(self, c, principal)
      owner = actor['kind'] == 'owner'
      if not isinstance(body, dict) or body.keys() - _EDIT - {'kind', 'reason'}:
        _invalid('Unknown calendar field')
      data = dict(body)
      reason = _text(data.pop('reason', ''), 'reason', 240)
      data.setdefault('kind', 'event')
      data.setdefault('scope', 'personal' if owner else 'lyra')
      data.setdefault('locked', int(data['scope'] == 'personal'))
      data.setdefault('notes', '')
      data.setdefault('timezone', 'UTC')
      _fields(c, data, actor, body)
      now = self.now()
      data.update(created_by=actor['id'], updated_by=actor['id'], created_at=now, updated_at=now)
      # Only the allowlisted keys and derived fields above can reach this statement.
      columns = ','.join(data)
      params = ','.join('?' for _ in data)
      eid = c.execute(f'INSERT INTO calendar_entries({columns}) VALUES({params})', tuple(data.values())).lastrowid
      result = self._calendar_record(c, actor, None, eid, 'create', reason, now)
    self.events.notify()
    return result

  def calendar_update(self, principal, entry_id, body):
    return self._calendar_change(principal, entry_id, body, put_back=False)

  def calendar_put_back(self, principal, entry_id, body):
    return self._calendar_change(principal, entry_id, body, put_back=True)

  def _calendar_change(self, principal, entry_id, body, *, put_back):
    notification = None
    with self.db.tx() as c:
      actor = _actor(self, c, principal)
      owner = actor['kind'] == 'owner'
      if put_back and not owner:
        _forbidden()
      old = _get(c, entry_id, owner)
      if not isinstance(body, dict):
        _invalid('Expected a calendar change')
      # Check the lock before any conflict echo, even for a stale expected_version.
      _version(old, body, owner)
      now = self.now()
      if put_back:
        if body.keys() - {'expected_version', 'reason'}:
          _invalid('Put back only accepts expected_version and reason')
        if old['status'] != 'open':
          raise ApiError(409, 'calendar_status', 'Reopen this entry before putting it back')
        if old['last_move_by'] is None:
          raise ApiError(409, 'no_calendar_move', 'No move to put back')
        action = 'put_back'
        data = dict(old, **_NO_MOVE)
        data.update(day_date=old['last_move_from_day'], start_minute=old['last_move_from_start'],
                    end_minute=old['last_move_from_end'], timezone=old['last_move_from_timezone'])
        _times(data)
      else:
        data, action = _change(c, old, body, actor, now)
      reason = _text(body.get('reason', ''), 'reason', 240,
                     required=not owner and action in ('move', 'update', 'cancel'))
      if action == 'move' and not owner:
        if old['last_move_by'] is None:
          data.update(last_move_from_day=old['day_date'], last_move_from_start=old['start_minute'],
                      last_move_from_end=old['end_minute'], last_move_from_timezone=old['timezone'])
        data.update(last_move_by=actor['id'], last_move_reason=reason, last_move_at=now)
      data.update(updated_by=actor['id'], updated_at=now, version=old['version'] + 1)
      changes = {k: v for k, v in data.items() if old[k] != v}
      assignments = ','.join(f'{k}=?' for k in changes)
      c.execute(f'UPDATE calendar_entries SET {assignments} WHERE id=?', (*changes.values(), entry_id))
      result = self._calendar_record(c, actor, old, entry_id, action, reason, now)
      if put_back:
        mover = c.execute("SELECT * FROM principals WHERE id=?", (old['last_move_by'],)).fetchone()
        if calendar_allowed(mover) and mover['kind'] == 'agent':
          notification = self._send_in_tx(c, actor, to=mover['id'], body=_notice(data), mode='queue', now=now)
    if notification:
      self._finish_send(notification)
    else:
      self.events.notify()
    return result


def _change(c, old, body, actor, now):
  owner = actor['kind'] == 'owner'
  data = old.copy()
  action = body.get('action', 'update')
  fields = body.keys() - {'action', 'expected_version', 'reason'}
  if 'status' in fields:
    actions = {v: k for k, v in _TRANSITIONS.items()}
    status = body['status']
    if not isinstance(status, str) or status not in actions or action not in ('update', actions[status]):
      _invalid('Invalid status or action')
    action = actions[status]
    fields = fields - {'status'}
  if not isinstance(action, str) or fields - _EDIT:
    _invalid('Unknown calendar change')
  if not owner and (fields & {'locked', 'scope'} or action in ('lock', 'unlock', 'confirm', 'put_back')):
    _forbidden()
  if action in _TRANSITIONS:
    if fields - set(_SOURCE):
      _invalid('Change the status separately from other fields')
    if (old['status'] == 'open') == (action == 'reopen'):
      raise ApiError(409, 'calendar_status', 'Reopen a closed entry before changing its status')
    data.update(status=_TRANSITIONS[action], done_at=now if action == 'complete' else None,
                cancelled_at=now if action == 'cancel' else None)
  elif action in ('lock', 'unlock'):
    if fields:
      _invalid('A lock action takes no additional fields')
    data['locked'] = int(action == 'lock')
  elif action == 'confirm':
    if fields or old['last_move_by'] is None:
      _invalid('Expected a pending move to confirm')
    data.update(_NO_MOVE)
    action = 'update'
  elif action in ('update', 'move'):
    if not fields or (action == 'move' and fields - set(_WHEN) - set(_SOURCE)):
      _invalid('Expected a calendar edit or a new time')
  else:
    _invalid('Unknown calendar action')
  data.update({k: body[k] for k in fields})
  _fields(c, data, actor, body)
  moved = any(data[k] != old[k] for k in _WHEN)
  if moved:
    if old['status'] != 'open':
      raise ApiError(409, 'calendar_status', 'Reopen this entry before moving it')
    action = 'move'
  elif action == 'move':
    _invalid('Choose a different time or date')
  elif data['locked'] != old['locked']:
    action = 'lock' if data['locked'] else 'unlock'
  if owner and action not in ('lock', 'unlock'):
    data.update(_NO_MOVE)
  if data == old:
    _invalid('No change to save')
  return data, action


def _notice(entry):
  if entry['locked'] and entry['kind'] == 'errand':
    return 'Calendar: the Owner put back an errand you moved.'
  label = 'an event' if entry['locked'] else f'"{entry["title"]}"'
  when = entry['day_date']
  if entry['kind'] == 'event':
    start, end = entry['start_minute'], entry['end_minute']
    when += f" {start//60:02d}:{start%60:02d}-{end//60:02d}:{end%60:02d} {entry['timezone']}"
  return f'Calendar: the Owner put back {label} to {when}.'
