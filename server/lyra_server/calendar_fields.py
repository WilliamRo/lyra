"""Calendar metadata shared by web, CLI and MCP. No network lookups."""

from datetime import date, timedelta
from functools import lru_cache
from importlib import resources
import json
import re
import unicodedata
from urllib.parse import urlsplit

from .events import ApiError


@lru_cache(maxsize=1)
def _years():
  return json.loads(resources.files('lyra_server').joinpath('cn_holidays.json').read_text('utf-8'))


def holidays(first, last):
  rows = []
  for year in range(first.year, last.year + 1):
    for start, end, kind, en, zh in _years().get(str(year), {}).get('dates', ()):
      day = max(first, date.fromisoformat(f'{year}-{start}'))
      stop = min(last, date.fromisoformat(f'{year}-{end}'))
      while day <= stop:
        rows.append(dict(day_date=day.isoformat(), type=kind, name=en, name_en=en, name_zh=zh))
        day += timedelta(days=1)
  return rows


def show_holidays(c):
  row = c.execute("SELECT value FROM owner_prefs WHERE key='show_cn_holidays'").fetchone()
  return row is None or row[0] != 'false'


def location(text):
  # A plain address stays literal. A URL must be absolute, have a real
  # authority and survive parsing without credentials or slash ambiguity.
  if not any(unicodedata.category(ch) == 'Cf' for ch in text) and '\\' not in text and not text.startswith('//'):
    if not re.match(r'[A-Za-z][A-Za-z0-9+.-]*\s*:', text):
      return text
    try:
      url = urlsplit(text)
      if (url.scheme in ('http', 'https') and url.hostname and url.username is None
          and not re.search(r'\s', text) and '%' not in url.netloc and not url.netloc.endswith(':')
          and (url.port is None or url.port > 0)):
        host = url.hostname.encode('idna').decode('ascii')
        if (':' in host and url.netloc.startswith('[') and
            re.fullmatch(r'\[[0-9a-fA-F:.]+\](?::[0-9]+)?', url.netloc)):
          return text
        if '[' not in url.netloc and all(re.fullmatch(r'[a-zA-Z0-9](?:[a-zA-Z0-9-]*[a-zA-Z0-9])?', label)
                                          for label in host.rstrip('.').split('.')):
          return text
    except (ValueError, UnicodeError):
      pass
  raise ApiError(422, 'bad_calendar', 'Use a place name or an HTTP(S) URL without credentials')


def importance(row):
  return 'critical' if row['critical'] else 'important' if row['important'] else 'normal'


def set_importance(data, supplied, owner):
  if 'importance' in supplied:
    level = data.pop('importance')
    if level not in ('normal', 'important', 'critical') or 'important' in supplied:
      raise ApiError(422, 'bad_calendar', 'Use one priority field and choose normal, important or critical')
    data.update(important=int(level != 'normal'), critical=int(level == 'critical'))
  flag = data.get('important', 0)
  if type(flag) not in (bool, int) or flag not in (0, 1):
    raise ApiError(422, 'bad_calendar', 'important must be 0 or 1')
  if flag and data.get('important_owner_vetoed') and not owner:
    raise ApiError(403, 'important_vetoed', 'Only the Owner can mark this entry again')
  # Old clients round-trip important=true on Critical entries.
  data.update(important=int(flag), critical=int(flag and data.get('critical', 0)))
