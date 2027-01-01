"""Native calendar. Project every read using the actor in the same database snapshot."""

from datetime import date, datetime, timedelta
import re
import unicodedata

from .db import dumps, loads
from .events import ApiError
from .attachments import attachment_view
from . import calendar_fields as fields, calendar_reminders as reminders, read_scope, wakeup_schedule


_SOURCE = ('source_conversation_id', 'source_message_id', 'source_task_id')
_WHEN = ('day_date', 'start_minute', 'end_minute', 'timezone', 'due_minute')
_EDIT = frozenset((*_SOURCE, *_WHEN, 'scope', 'locked', 'title', 'notes', 'parent_id',
                   'important', 'importance', 'location', 'attachment_ids'))
_BUSY = ('day_date', 'start_minute', 'end_minute')
_WEEK = ('Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday')
_NO_MOVE = dict(last_move_by=None, last_move_from_day=None, last_move_from_start=None,
                last_move_from_end=None, last_move_from_timezone=None, last_move_from_due_minute=None,
                last_move_reason='', last_move_at=None)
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
  due = data.get('due_minute')
  if due is not None:
    if data['kind'] != 'errand' or type(due) is not int or not 0 <= due < 1440:
      _invalid('Only errands have a deadline in minutes 0 to 1439')
    _wall(d, due, zone)
  if data['kind'] in ('errand', 'birthday'):
    if start is not None or end is not None:
      _invalid('Date-only entries have no start or end time')
    data.update(start_minute=None, end_minute=None, start_at=None, end_at=None)
    return
  if data['kind'] != 'event':
    _invalid('kind must be event, errand or birthday')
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
  data['notes'] = _text(data['notes'], 'notes', 16384)
  data['location'] = fields.location(_text(data.get('location', ''), 'location', 512))
  fields.set_importance(data, supplied, owner)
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
  if not owner and (row['locked'] or row['parent_id'] and c.execute(
      'SELECT locked FROM calendar_entries WHERE id=?', (row['parent_id'],)).fetchone()[0]):
    raise ApiError(403, 'entry_locked', 'This entry is locked')
  return dict(row)


def _project(row, owner, *, conflict=False):
  if row['locked'] and not owner:
    if row['kind'] != 'event' or row['parent_id']:
      return None
    keys = _BUSY if conflict else (*_BUSY, 'kind', 'timezone', 'start_at', 'end_at')
    return dict(busy_only=True, **{key: row[key] for key in keys})
  entry = dict(row, importance=fields.importance(row), weekday=_WEEK[_day(row['day_date']).weekday()])
  if not owner:
    entry.pop('parent_review', None)
  if conflict:
    for key in ('notes', 'location', 'reminder_minutes'):
      entry.pop(key, None)
  return entry


def _preview(row, owner):
  entry = _project(row, owner)
  if entry and not entry.get('busy_only'):
    entry['has_notes'] = bool(entry['notes_preview'])
    entry['last_non_owner_change'] = None
    if entry.pop('editor_kind') != 'owner':
      entry['last_non_owner_change'] = {'actor_id': row['updated_by'], 'at': row['updated_at']}
  return entry


_SUMMARY = '''
  SELECT e.id, e.kind, e.scope, e.locked, e.title, substr(e.notes,1,120) AS notes_preview,
    e.day_date, e.start_minute, e.end_minute, e.timezone, e.start_at, e.end_at,
    e.status, e.done_at, e.cancelled_at, e.created_by, e.updated_by, e.source_conversation_id,
    e.source_message_id, e.source_task_id, e.last_move_by, e.last_move_from_day,
    e.last_move_from_start, e.last_move_from_end, e.last_move_from_timezone,
    e.last_move_reason, e.last_move_at, e.version, e.created_at, e.updated_at,
    e.critical, e.location, e.due_minute, e.last_move_from_due_minute,
    e.important, e.important_owner_vetoed, e.parent_id, e.parent_review, u.kind AS editor_kind,
    (SELECT COUNT(*) FROM calendar_entry_attachments a WHERE a.entry_id=e.id) AS attachment_count,
    (SELECT COUNT(*) FROM calendar_entries ch WHERE ch.parent_id=e.id
       AND ch.status='open' AND (ch.locked=0 OR :owner)) AS child_count
  FROM calendar_entries e JOIN principals u ON u.id=e.updated_by
  LEFT JOIN calendar_entries p ON p.id=e.parent_id
'''


def _parent(c, data, owner, old=None):
  pid = data.get('parent_id')
  if pid is None:
    return
  parent = _get(c, pid, owner)
  if data['kind'] != 'event' or parent['kind'] != 'event' or parent['parent_id'] or pid == data.get('id'):
    _invalid('Choose a top-level event for this part')
  if old and old['parent_id'] is None:
    # Don't allow probing for private children by trying to demote a root.
    if not owner:
      _forbidden()
    if c.execute('SELECT 1 FROM calendar_entries WHERE parent_id=?', (old['id'],)).fetchone():
      _invalid('An event with parts cannot become a part')
  if (old and pid == old['parent_id'] and (data['status'] != 'open' or old['status'] == 'open')
      and all(data[k] == old[k] for k in _WHEN)):
    return
  if (parent['status'] != 'open' or data['timezone'] != parent['timezone']
      or data['day_date'] != parent['day_date'] or data['start_minute'] < parent['start_minute']
      or data['end_minute'] > parent['end_minute']):
    _invalid('A part must fit inside its open event in the same timezone')


def _files(app, c, actor, entry, ids, now):
  if not isinstance(ids, list):
    _invalid('attachment_ids must be an array')
  wanted = app.validate_attachment_ids(ids)
  eid = entry['id']
  # Track links by ID even when multiple uploads have the same filename.
  # Save removed names in display order before the files can be collected.
  existing = dict(c.execute(
    'SELECT ca.attachment_id,a.filename FROM calendar_entry_attachments ca '
    'JOIN attachments a ON a.id=ca.attachment_id WHERE ca.entry_id=? ORDER BY ca.added_at,ca.rowid', (eid,)))
  added = []
  for aid in wanted:
    if aid in existing:
      del existing[aid]
      continue
    # Only fresh uploads and readable chat files. Spectator rights and
    # other Calendar links must never confer the right to redistribute.
    try:
      row = app._attachment_row(actor, aid, False)
    except ApiError:
      _forbidden()
    if row['removed_at'] is not None or row['widget_only']:
      _forbidden()
    if row['msg_id']:
      if (not app._can_chat(c, row['conversation_id'], actor)
          or row['conversation_kind'] == 'human_dm' and not entry['locked']):
        _forbidden()
    elif row['uploader_id'] != actor['id'] or c.execute(
        'SELECT 1 FROM calendar_entry_attachments WHERE attachment_id=?', (aid,)).fetchone():
      _forbidden()
    c.execute('INSERT INTO calendar_entry_attachments VALUES (?,?,?,?)', (eid, aid, actor['id'], now))
    added.append(row['filename'])
  for aid in existing:
    c.execute('DELETE FROM calendar_entry_attachments WHERE entry_id=? AND attachment_id=?', (eid, aid))
  if added or existing:
    return dict(files_added=added, files_removed=list(existing.values()))
  return {}


def _check_unlock(c, eid):
  if c.execute('SELECT 1 FROM calendar_entry_attachments a JOIN message_attachments ma USING(attachment_id) '
               'JOIN messages m ON m.id=ma.message_id JOIN conversations cv ON cv.id=m.conversation_id '
               "WHERE a.entry_id=? AND cv.kind='human_dm'", (eid,)).fetchone():
    _invalid('Remove private chat attachments before unlocking')


def _conflicts(c, data, owner):
  # A private part awaiting Owner review still occupies its original time.
  if data.get('parent_id') and not (owner and data.get('parent_review')):
    return []
  if data['kind'] != 'event' or data.get('status', 'open') != 'open':
    return []
  rows = c.execute("SELECT * FROM calendar_entries WHERE kind='event' AND status='open' "
                   "AND (parent_id IS NULL OR (? AND parent_review=1)) "
                   "AND start_at<? AND end_at>? AND id<>? ORDER BY start_at,id",
                   (owner, data['end_at'], data['start_at'], data.get('id', 0)))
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
    for snapshot in (before, after):
      if snapshot is not None:
        snapshot['importance'] = fields.importance({'important': snapshot.get('important'), 'critical': snapshot.get('critical')})
    if not owner:
      for snapshot in (before, after):
        if snapshot:
          snapshot.pop('parent_review', None)
          if snapshot.get('parent_id') and c.execute(
              'SELECT 1 FROM calendar_entries WHERE id=? AND locked=1', (snapshot['parent_id'],)).fetchone():
            snapshot.pop('parent_id')
    # File changes share the snapshots' privacy boundary, including on unlock.
    item['files_added'] = after.pop('files_added', [])
    item['files_removed'] = after.pop('files_removed', [])
    result.append(dict(item, before=before, after=after))
  return result


class CalendarMixin:

  def calendar_reminders(self, principal):
    with self.db.read() as c:
      if _actor(self, c, principal)['kind'] != 'owner':
        _forbidden()
      return reminders.pending(c, self.now())

  def calendar_ack(self, principal, rid):
    with self.db.tx() as c:
      if _actor(self, c, principal)['kind'] != 'owner':
        _forbidden()
      return reminders.acknowledge(c, _positive(rid, 'reminder_id'), self.now())

  def calendar_preferences(self, principal, body):
    with self.db.tx() as c:
      if _actor(self, c, principal)['kind'] != 'owner':
        _forbidden()
      if (not isinstance(body, dict) or set(body) != {'show_cn_holidays'}
          or type(body['show_cn_holidays']) is not bool):
        _invalid('Expected show_cn_holidays as a boolean')
      c.execute("INSERT INTO owner_prefs(key,value,updated_at) VALUES('show_cn_holidays',?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at",
                (dumps(body['show_cn_holidays']), self.now()))
      self.events.append(c, 'calendar_preferences')
    self.events.notify()
    return body

  @staticmethod
  def _calendar_next(c, now, owner):
    upcoming = c.execute(_SUMMARY + "WHERE e.kind='event' AND e.status='open' AND e.parent_id IS NULL "
                         "AND e.start_at>=:now ORDER BY e.start_at,e.id LIMIT 1",
                         dict(now=now, owner=owner)).fetchone()
    return _preview(upcoming, owner) if upcoming else None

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
      rows = c.execute(_SUMMARY + """
        WHERE (e.kind='event' AND e.start_at<:hi AND e.end_at>:lo
               AND (e.status='open' OR e.locked=0 OR :owner)
               AND (e.parent_id IS NULL
                    OR (:owner AND e.parent_review=1 AND e.status='open')
                    OR (p.status='open' AND (:owner OR (p.locked=0 AND e.locked=0)))))
           OR (e.kind='errand' AND (e.locked=0 OR :owner)
               AND (e.day_date BETWEEN :first AND :last OR (:carry AND e.due_minute IS NULL AND e.status='open' AND e.day_date<:today)))
           OR (e.kind='birthday' AND e.status='open' AND (e.locked=0 OR :owner))
        ORDER BY e.start_at,e.day_date,e.id""",
        dict(hi=hi, lo=lo, owner=owner, first=first.isoformat(), last=last.isoformat(),
             carry=has_today, today=today.isoformat()))
      for row in rows:
        entry = _preview(row, owner)
        if row['kind'] == 'birthday':
          # Retain the source date for edits. Leap day recurs in leap years only.
          for year in range(first.year, last.year + 1):
            try:
              birthday = _day(row['day_date']).replace(year=year)
            except ValueError:
              continue
            if first <= birthday <= last:
              entries.append(dict(entry, origin_day=row['day_date'], day_date=birthday.isoformat(),
                                  weekday=_WEEK[birthday.weekday()]))
          continue
        if (row['kind'] == 'errand' and row['status'] == 'open' and has_today
            and (row['day_date'] == today.isoformat() or row['due_minute'] is None and row['day_date'] < today.isoformat())):
          if row['day_date'] != today.isoformat():
            entry.update(origin_day=row['day_date'], day_date=today.isoformat(), weekday=_WEEK[today.weekday()])
          errands.append(entry)
        entries.append(entry)
      result = {'entries': entries, 'errands_today': errands, 'timezone': zone.key, 'today': today.isoformat(),
                'next_event': self._calendar_next(c, now, owner)}
      result['holidays'] = fields.holidays(first, last)
      if owner:
        result['show_cn_holidays'] = fields.show_holidays(c)
        result['review_parts'] = [r[0] for r in c.execute(
          "SELECT id FROM calendar_entries WHERE parent_review=1 AND status='open' ORDER BY id")]
      return result

  def calendar_free_busy(self, principal, **window):
    data = self.calendar_list(principal, **window)
    busy = [e for e in data['entries']
            if e['kind'] == 'event' and e.get('status', 'open') == 'open'
            and (not e.get('parent_id') or e.get('parent_review'))]
    return {'entries': busy, 'timezone': data['timezone'], 'today': data['today']}

  def calendar_get(self, principal, entry_id):
    with self.db.read() as c:
      owner = _actor(self, c, principal)['kind'] == 'owner'
      entry = _project(_get(c, entry_id, owner), owner)
      files = c.execute('SELECT a.*, rf.state AS remote_state FROM calendar_entry_attachments ca '
                        'JOIN attachments a ON a.id=ca.attachment_id LEFT JOIN remote_files rf ON rf.sha256=a.sha256 '
                        'WHERE ca.entry_id=? ORDER BY ca.added_at,ca.rowid', (entry_id,))
      entry['attachments'] = [attachment_view(f, self.settings.attachments_path) for f in files]
      entry['children'] = [_preview(r, owner) for r in c.execute(
        _SUMMARY + "WHERE e.parent_id=:id AND e.status='open' AND (:owner OR e.locked=0) ORDER BY e.start_at,e.id",
        dict(id=entry_id, owner=owner))]
      if owner:
        entry['reminder_minutes'] = reminders.minutes(c, entry_id)
      if not entry['locked'] and not (entry['parent_id'] and c.execute(
          'SELECT locked FROM calendar_entries WHERE id=?', (entry['parent_id'],)).fetchone()[0]):
        entry['creator'] = dict(c.execute('SELECT id,display_name AS name,handle FROM principals WHERE id=?',
                                         (entry['created_by'],)).fetchone())
      entry['history'] = _history(c, entry_id, owner)
      return {'entry': entry}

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
        prior = _get(c, data.pop('entry_id'), owner)
        data.update(id=prior['id'], parent_id=prior['parent_id'], parent_review=prior['parent_review'])
      _times(data)
      return {'conflicts': _conflicts(c, data, owner)}

  def _shift_parts(self, c, actor, old, data, action, reason, now):
    if old['kind'] != 'event' or old['parent_id'] or action not in ('move', 'put_back', 'cancel', 'complete'):
      return
    delta = data['start_minute'] - old['start_minute']
    # Dragging just the start edge resizes the event around its existing parts.
    if data['day_date'] == old['day_date'] and data['end_minute'] == old['end_minute']:
      delta = 0
    for row in c.execute("SELECT * FROM calendar_entries WHERE parent_id=? AND status='open'",
                         (old['id'],)).fetchall():
      part = dict(row)
      if actor['kind'] != 'owner' and part['locked']:
        # A private part cannot affect the outcome, history or response of
        # this write. Keep its absolute time and flag it on the Owner's list.
        c.execute('UPDATE calendar_entries SET parent_review=1 WHERE id=?', (part['id'],))
        continue
      if action in ('cancel', 'complete'):
        continue
      # A part left behind by a collaborator has its own time. An Owner
      # move, resize or Put back can bring it back into the meeting as-is.
      if part['parent_review']:
        if part['day_date'] == data['day_date'] and part['timezone'] == data['timezone'] and (
            data['start_minute'] <= part['start_minute'] < part['end_minute'] <= data['end_minute']):
          c.execute('UPDATE calendar_entries SET parent_review=0 WHERE id=?', (part['id'],))
        continue
      start, end = part['start_minute'] + delta, part['end_minute'] + delta
      if start < data['start_minute'] or end > data['end_minute']:
        _invalid('Move or shorten the visible parts first')
      moved = dict(part, start_minute=start, end_minute=end, day_date=data['day_date'], timezone=data['timezone'])
      _times(moved)
      if moved == part:
        continue
      c.execute('UPDATE calendar_entries SET start_minute=?,end_minute=?,day_date=?,timezone=?,'
                'start_at=?,end_at=?,parent_review=0,version=version+1,updated_by=?,updated_at=? WHERE id=?',
                (start, end, moved['day_date'], moved['timezone'], moved['start_at'], moved['end_at'],
                 actor['id'], now, part['id']))
      self._calendar_record(c, actor, part, part['id'], action, reason, now, nested=True)

  def _calendar_record(self, c, actor, old, eid, action, reason, now, *, nested=False, file_changes=None):
    owner = actor['kind'] == 'owner'
    entry = _get(c, eid, owner)
    before, after = (dict(old) if old else None), dict(entry)
    if file_changes:
      after.update(file_changes)
    if before and before['notes'] == after['notes']:
      before.pop('notes')
      after.pop('notes')
    for snap in (before, after):
      if snap and snap['parent_id'] and c.execute(
          'SELECT locked FROM calendar_entries WHERE id=?', (snap['parent_id'],)).fetchone()[0]:
        snap['locked'] = 1
    c.execute(
      'INSERT INTO calendar_entry_history(entry_id,actor_id,action,reason,before_json,after_json,'
      'source_conversation_id,source_message_id,source_task_id,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)',
      (eid, actor['id'], action, reason, dumps(before) if before else None, dumps(after),
       *(entry[key] for key in _SOURCE), now))
    if nested:
      return
    self.events.append(c, 'calendar')  # invalidation only, including while a private title changes
    return {'entry': _project(entry, owner), 'conflicts': _conflicts(c, entry, owner)}

  def calendar_create(self, principal, body):
    with self.db.tx() as c:
      actor = _actor(self, c, principal)
      owner = actor['kind'] == 'owner'
      if not isinstance(body, dict):
        _invalid('Expected a calendar entry')
      body, lead = reminders.take(body, owner)
      if body.keys() - _EDIT - {'kind', 'reason'}:
        _invalid('Unknown calendar field')
      data = dict(body)
      reason = _text(data.pop('reason', ''), 'reason', 240)
      data.setdefault('kind', 'event')
      data.setdefault('scope', 'personal' if owner else 'lyra')
      data.setdefault('locked', int(data['scope'] == 'personal' or owner and data['kind'] == 'birthday'))
      files = data.pop('attachment_ids', [])
      data.setdefault('notes', '')
      data.setdefault('timezone', 'UTC')
      _fields(c, data, actor, body)
      _parent(c, data, owner)
      now = self.now()
      data.update(created_by=actor['id'], updated_by=actor['id'], created_at=now, updated_at=now)
      # Only the allowlisted keys and derived fields above can reach this statement.
      columns = ','.join(data)
      params = ','.join('?' for _ in data)
      eid = c.execute(f'INSERT INTO calendar_entries({columns}) VALUES({params})', tuple(data.values())).lastrowid
      file_changes = _files(self, c, actor, dict(data, id=eid), files, now)
      if lead is not None:
        reminders.schedule(c, eid, now, changed=True, lead=lead)
      result = self._calendar_record(c, actor, None, eid, 'create', reason, now, file_changes=file_changes)
      if owner:
        result['entry']['reminder_minutes'] = lead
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
      set_lead = 'reminder_minutes' in body
      body, lead = reminders.take(body, owner)
      if set_lead and (put_back or body.get('action', 'update') != 'update' or 'status' in body):
        _invalid('Set the reminder in an update')
      if set_lead and not body.keys() - {'expected_version', 'reason', 'action'}:
        # Private preferences do not increment a shared version, reset an
        # outstanding Put back or leave a trace in shared history.
        reminders.schedule(c, entry_id, now, changed=True, lead=lead)
        self.events.append(c, 'calendar_preferences')
        result = {'entry': dict(_project(old, owner), reminder_minutes=lead), 'conflicts': _conflicts(c, old, owner)}
      else:
        result, notification = self._write_change(c, actor, old, body, put_back, now, set_lead, lead)
    if notification:
      self._finish_send(notification)
    else:
      self.events.notify()
    return result

  def _write_change(self, c, actor, old, body, put_back, now, set_lead, lead):
    owner, entry_id = actor['kind'] == 'owner', old['id']
    notification = None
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
                  end_minute=old['last_move_from_end'], timezone=old['last_move_from_timezone'],
                  due_minute=old['last_move_from_due_minute'])
      _times(data)
    else:
      data, action = _change(c, old, body, actor, now)
    reason = _text(body.get('reason', ''), 'reason', 240,
                   required=not owner and action in ('move', 'update', 'cancel'))
    if action == 'move' and not owner:
      if old['last_move_by'] is None:
        data.update(last_move_from_day=old['day_date'], last_move_from_start=old['start_minute'],
                    last_move_from_end=old['end_minute'], last_move_from_timezone=old['timezone'],
                    last_move_from_due_minute=old['due_minute'])
      data.update(last_move_by=actor['id'], last_move_reason=reason, last_move_at=now)
    _parent(c, data, owner, old)
    if old['parent_review'] and (action in ('move', 'put_back') or not data['locked'] or not data['parent_id']):
      if data['parent_id']:
        _parent(c, data, owner)
      data['parent_review'] = 0
    file_changes = None
    if 'attachment_ids' in data:
      file_changes = _files(self, c, actor, data, data.pop('attachment_ids'), now)
      if not file_changes and data == old:
        _invalid('No change to save')
    if not data['locked'] and old['locked']:
      _check_unlock(c, entry_id)
    self._shift_parts(c, actor, old, data, action, reason, now)
    data.update(updated_by=actor['id'], updated_at=now, version=old['version'] + 1)
    changes = {k: v for k, v in data.items() if old[k] != v}
    assignments = ','.join(f'{k}=?' for k in changes)
    c.execute(f'UPDATE calendar_entries SET {assignments} WHERE id=?', (*changes.values(), entry_id))
    if set_lead or action in ('move', 'complete', 'cancel', 'put_back', 'reopen') or 'parent_id' in changes:
      reminders.schedule(c, entry_id, now, changed=set_lead, lead=lead)
    result = self._calendar_record(c, actor, old, entry_id, action, reason, now, file_changes=file_changes)
    if owner:
      result['entry']['reminder_minutes'] = reminders.minutes(c, entry_id)
    if put_back:
      mover = c.execute("SELECT * FROM principals WHERE id=?", (old['last_move_by'],)).fetchone()
      if calendar_allowed(mover) and mover['kind'] == 'agent':
        private_parent = data['parent_id'] and c.execute(
          'SELECT locked FROM calendar_entries WHERE id=?', (data['parent_id'],)).fetchone()[0]
        text = 'Calendar: the Owner restored a private entry.' if private_parent else _notice(data)
        notification = self._send_in_tx(c, actor, to=mover['id'], body=text, mode='queue', now=now)
    return result, notification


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
  if owner and data['important'] != old['important']:
    data['important_owner_vetoed'] = 1 - data['important']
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
  if entry['locked'] and entry['kind'] != 'event':
    return 'Calendar: the Owner put back an errand you moved.'
  label = 'an event' if entry['locked'] else f'"{entry["title"]}"'
  when = entry['day_date']
  if entry['kind'] == 'event':
    start, end = entry['start_minute'], entry['end_minute']
    when += f" {start//60:02d}:{start%60:02d}-{end//60:02d}:{end%60:02d} {entry['timezone']}"
  return f'Calendar: the Owner put back {label} to {when}.'
