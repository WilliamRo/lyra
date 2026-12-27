"""Local calendar rules for recurring wakeups. No database or host timezone dependencies."""

from datetime import datetime, timedelta, timezone
import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .events import ApiError


def zone(name):
  if (not isinstance(name, str) or not re.fullmatch(r'[A-Za-z0-9_+./-]{1,128}', name)
      or name in ('localtime', 'posixrules') or name.startswith(('right/', 'posix/'))):
    raise ApiError(422, 'bad_timezone', 'an IANA timezone is required')
  try:
    return ZoneInfo(name)
  except (ValueError, OSError, ZoneInfoNotFoundError):
    raise ApiError(422, 'bad_timezone', 'unknown IANA timezone') from None


def rule(data):
  kind, hhmm = data.get('kind'), data.get('time_hhmm')
  days, name = data.get('weekdays', []), data.get('timezone')
  policy, grace = data.get('misfire_policy', 'coalesce_latest'), data.get('grace_sec', 21600)
  if kind not in ('daily', 'weekly'):
    raise ApiError(422, 'bad_schedule', 'kind must be daily or weekly')
  if not isinstance(hhmm, str) or not re.fullmatch(r'(?:[01][0-9]|2[0-3]):[0-5][0-9]', hhmm):
    raise ApiError(422, 'bad_time', 'time_hhmm must be HH:MM')
  if (not isinstance(days, list) or len(days) > 7 or any(type(x) is not int or not 1 <= x <= 7 for x in days)
      or len(set(days)) != len(days) or bool(days) != (kind == 'weekly')):
    raise ApiError(422, 'bad_weekdays', 'provide distinct ISO weekdays (1–7) for weekly schedules only')
  zone(name)
  if policy not in ('coalesce_latest', 'skip') or type(grace) is not int or not 60 <= grace <= 86400:
    raise ApiError(422, 'bad_misfire', 'expected coalesce_latest or skip and grace_sec between 60 and 86400')
  return kind, hhmm, ','.join(map(str, sorted(days))), name, policy, grace


def local_wall(stamp, tz):
  # Windows' C runtime cannot round-trip pre-1970 dates or distant years.
  instant = datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(seconds=stamp)
  return instant.astimezone(tz).replace(tzinfo=None)


def _slot(wall, tz):
  # The first fold is canonical. A gap round-trips to a later wall time. Locate the
  # transition itself (even for half-hour jumps), rather than adding the jump to HH:MM.
  stamp = wall.replace(tzinfo=tz, fold=0).timestamp()
  if local_wall(stamp, tz) == wall:
    return stamp
  low = wall.replace(tzinfo=tz, fold=1).timestamp()
  while stamp - low > 1:
    mid = (stamp + low) // 2
    if local_wall(mid, tz) < wall:
      low = mid
    else:
      stamp = mid
  return stamp


def surrounding_slots(hhmm, weekdays, timezone, now):
  """Return latest <= now and next > now in bounded work, even after years offline."""
  tz = zone(timezone)
  hour, minute = map(int, hhmm.split(':'))
  today = datetime.fromtimestamp(now, tz).replace(hour=hour, minute=minute, second=0, microsecond=0, tzinfo=None)
  slots = []
  for offset in range(-8, 9):
    wall = today + timedelta(days=offset)
    if not weekdays or str(wall.isoweekday()) in weekdays:
      slots.append(_slot(wall, tz))
  return max(t for t in slots if t <= now), min(t for t in slots if t > now)
