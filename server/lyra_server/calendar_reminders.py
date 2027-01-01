"""Private Owner reminders. Entry changes and due transitions share the write lock."""

from datetime import date, datetime, timedelta

from . import wakeup_schedule
from .events import ApiError


LEADS = (0, 5, 10, 15, 30, 60, 1440, 10080)
GRACE = 3600
BATCH = 100
_OPEN = "e.status='open' AND (e.parent_id IS NULL OR p.status='open')"


def take(body, owner):
  if 'reminder_minutes' not in body:
    return body, None
  if not owner:
    raise ApiError(403, 'owner_only', 'Only the Owner can set a reminder')
  fields = body.copy()
  value = fields.pop('reminder_minutes')
  if value is not None and (type(value) is not int or value not in LEADS):
    raise ApiError(422, 'bad_calendar', 'Invalid reminder lead time')
  return fields, value


def minutes(c, eid):
  row = c.execute('SELECT reminder_minutes FROM calendar_reminders WHERE entry_id=?', (eid,)).fetchone()
  return row[0] if row else None


def _next(row, earliest):
  """Select a real occurrence in the entry zone. Carrying a task never moves its deadline."""
  lead = row['reminder_minutes'] * 60
  if row['kind'] == 'event':
    at = row['start_at'] - lead
    return at if at >= earliest else None
  zone = wakeup_schedule.zone(row['timezone'])
  day = date.fromisoformat(row['day_date'])
  minute = row['due_minute'] if row['due_minute'] is not None else 540
  if row['kind'] == 'birthday':
    year = wakeup_schedule.local_wall(earliest + lead, zone).year
    # A century year may leave eight years between two leap days.
    years = range(year, min(year + 9, 10000))
  else:
    years = (day.year,)
  for year in years:
    try:
      wall = datetime(year, day.month, day.day) + timedelta(minutes=minute)
    except ValueError:
      continue
    at = wakeup_schedule._slot(wall, zone) - lead
    if at >= earliest:
      return at
  return None


def schedule(c, eid, now, *, changed=False, lead=None):
  if changed:
    if lead is None:
      c.execute('DELETE FROM calendar_reminders WHERE entry_id=?', (eid,))
    else:
      c.execute('INSERT INTO calendar_reminders(entry_id,reminder_minutes) VALUES(?,?) '
                'ON CONFLICT(entry_id) DO UPDATE SET reminder_minutes=excluded.reminder_minutes', (eid, lead))
  # Recompute nested parts after all parent and child changes are committed
  # to this transaction. A displaced, still-open part keeps its own clock.
  rows = c.execute(f"""
    SELECT e.*, r.reminder_minutes, ({_OPEN}) AS eligible
    FROM calendar_entries e LEFT JOIN calendar_entries p ON p.id=e.parent_id
    LEFT JOIN calendar_reminders r ON r.entry_id=e.id
    WHERE e.id=? OR e.parent_id=?""", (eid, eid)).fetchall()
  for row in rows:
    entry = row['id']
    if row['reminder_minutes'] is None and not (changed and eid == entry):
      continue
    at = None
    if row['eligible'] and row['reminder_minutes'] is not None:
      at = _next(row, now - GRACE)
    # Invalidate stale unclaimed banners. Keep receipts for exact dedup
    # even after a schedule changes away and comes back (Put back).
    c.execute('DELETE FROM calendar_reminder_deliveries WHERE entry_id=? AND ack_at IS NULL '
              'AND (fire_at IS NOT ? OR occurrence_at IS NOT ?)',
              (entry, at, at + row['reminder_minutes'] * 60 if at is not None else None))
    c.execute('UPDATE calendar_reminders SET next_at=? WHERE entry_id=?', (at, entry))


def sweep(app, c, now):
  rows = c.execute(f"""
    SELECT r.next_at, r.reminder_minutes, e.*, ({_OPEN}) AS eligible
    FROM calendar_reminders r JOIN calendar_entries e ON e.id=r.entry_id
    LEFT JOIN calendar_entries p ON p.id=e.parent_id
    WHERE r.next_at<=? ORDER BY r.next_at LIMIT ?""", (now, BATCH)).fetchall()
  changed = False
  for row in rows:
    at = row['next_at']
    if row['eligible'] and row['kind'] == 'birthday' and at < now - GRACE:
      # A long outage can span more than one birthday. Seek directly
      # to the current grace window instead of replaying missed years.
      at = _next(row, now - GRACE)
    if row['eligible'] and at is not None and now - GRACE <= at <= now:
      inserted = c.execute(
        'INSERT INTO calendar_reminder_deliveries(entry_id,fire_at,occurrence_at) VALUES(?,?,?) '
        'ON CONFLICT DO NOTHING', (row['id'], at, at + row['reminder_minutes'] * 60))
      changed |= bool(inserted.rowcount)
    following = _next(row, now + 0.001) if row['eligible'] and row['kind'] == 'birthday' else None
    c.execute('UPDATE calendar_reminders SET next_at=? WHERE entry_id=?', (following, row['id']))
  if changed:
    app.events.append(c, 'calendar_reminder')
  return changed


def pending(c, now):
  rows = c.execute(f"""
    SELECT d.id, d.entry_id, d.fire_at, d.occurrence_at, e.kind, e.title, e.timezone, e.locked,
           p.locked AS parent_locked
    FROM calendar_reminder_deliveries d JOIN calendar_entries e ON e.id=d.entry_id
    JOIN calendar_reminders r ON r.entry_id=e.id
    LEFT JOIN calendar_entries p ON p.id=e.parent_id
    WHERE d.ack_at IS NULL AND d.fire_at BETWEEN ? AND ? AND {_OPEN}
    ORDER BY d.fire_at, d.id LIMIT ?""", (now - GRACE, now, BATCH))
  out = []
  for row in rows:
    item = dict(row)
    item['locked'] = max(item.pop('parent_locked') or 0, item['locked'])
    item['day_date'] = wakeup_schedule.local_wall(
        item['occurrence_at'], wakeup_schedule.zone(item['timezone'])).date().isoformat()
    out.append(item)
  return {'reminders': out}


def acknowledge(c, rid, now):
  # Tabs claim before displaying. Navigation, cancellation or a concurrent
  # winner can invalidate the id between GET and this transaction.
  claimed = c.execute('UPDATE calendar_reminder_deliveries SET ack_at=? '
                      'WHERE id=? AND ack_at IS NULL AND fire_at BETWEEN ? AND ?',
                      (now, rid, now - GRACE, now)).rowcount
  return {'ok': True, 'claimed': bool(claimed)}
