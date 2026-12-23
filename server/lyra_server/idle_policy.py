"""When idle agents may visit widgets (Task #437): the Owner's settings, and the record of past visits.

Settings and storage only. Nothing starts a visit yet; the scheduler decides when, using what this module returns.
"""

from datetime import timedelta
import json
import re

try:
  from zoneinfo import ZoneInfo
except ImportError:                  # pragma: no cover - Python 3.9+ ships zoneinfo
  ZoneInfo = None

from .events import ApiError

VISITS_BACK_SEC = int(timedelta(hours=25).total_seconds())   # a check also counts the time just before it
DAY = 86400
WINDOW_RE = re.compile(r'(?:[01][0-9]|2[0-3]):[0-5][0-9]-(?:[01][0-9]|2[0-3]):[0-5][0-9]')


def idle_timezone(name):
  """The zone for an IANA name. An unknown name is an error: falling back to UTC would open the wrong hours."""
  try:
    if not isinstance(name, str) or not 1 <= len(name) <= 64:
      raise ValueError
    return ZoneInfo(name)
  except Exception:
    raise ApiError(422, 'bad_timezone', 'timezone must be an IANA name such as Asia/Shanghai') from None


class IdlePolicyMixin:
  def _idle_policy_view(self, c):
    org = c.execute('SELECT * FROM idle_policy WHERE id=1').fetchone()
    agents = c.execute('SELECT i.*,p.handle,p.display_name FROM idle_policy i JOIN principals p ON p.id=i.principal_id '
                       'ORDER BY i.principal_id').fetchall()
    widgets = c.execute('SELECT i.*,w.title FROM idle_policy i JOIN widget_states w ON w.message_id=i.message_id '
                        'ORDER BY i.message_id').fetchall()
    return dict(
      enabled=bool(org['enabled']), timezone=org['timezone'], allowed_windows=json.loads(org['allowed_windows_json']),
      peak_rate=org['peak_rate'], max_per_day=org['max_per_day'], updated_at=org['updated_at'],
      agents=[dict(principal_id=r['principal_id'], handle=r['handle'], display_name=r['display_name'],
                   enabled=bool(r['enabled']), habit_peak=r['habit_peak']) for r in agents],
      widgets=[dict(message_id=r['message_id'], title=r['title'], enabled=bool(r['enabled'])) for r in widgets])

  def idle_policy(self, actor, data=None):
    """Read or change the settings. Owner only. A visit needs the org, the agent and the widget all switched on."""
    if actor['kind'] != 'owner':
      raise ApiError(403, 'owner_only', 'Only the Owner can do this')
    if data is None:
      with self.db.read() as c:
        return {'policy': self._idle_policy_view(c)}
    windows, rate, cap = (data.get(k) for k in ('allowed_windows', 'peak_rate', 'max_per_day'))
    if (not data or data.keys() - {'enabled', 'timezone', 'allowed_windows', 'peak_rate', 'max_per_day', 'agents', 'widgets'}
        or type(data.get('enabled', False)) is not bool
        or 'peak_rate' in data and (type(rate) not in (int, float) or not 0 <= rate <= 24)
        or 'max_per_day' in data and (type(cap) is not int or not 0 <= cap <= 3)
        or 'allowed_windows' in data and (
          not isinstance(windows, list) or len(windows) > 8
          or any(not isinstance(w, str) or not WINDOW_RE.fullmatch(w) or w[:5] == w[6:] for w in windows))
        or any(not isinstance(data.get(k, []), list) or len(data.get(k, [])) > 100 for k in ('agents', 'widgets'))):
      raise ApiError(422, 'bad_idle_policy', 'windows look like "11:30-13:30"; max_per_day is 0 to 3; peak_rate is 0 to 24')
    if 'timezone' in data:
      idle_timezone(data['timezone'])
    with self.db.tx() as c:
      now = self.now()
      sets = {k: data[k] for k in ('enabled', 'timezone', 'peak_rate', 'max_per_day') if k in data}
      if 'allowed_windows' in data:
        sets['allowed_windows_json'] = json.dumps(windows)
      if sets:
        c.execute('UPDATE idle_policy SET ' + ','.join(k + '=?' for k in sets) + ',updated_by=?,updated_at=? WHERE id=1',
                  (*sets.values(), actor['id'], now))
      org = c.execute('SELECT enabled,timezone FROM idle_policy WHERE id=1').fetchone()
      if org['enabled']:
        idle_timezone(org['timezone'])          # never switch on with a zone this server cannot read
      for col, field in (('principal_id', 'agents'), ('message_id', 'widgets')):
        for entry in data.get(field, ()):
          if (not isinstance(entry, dict) or entry.keys() != {col, 'enabled'} or type(entry['enabled']) is not bool
              or type(entry[col]) is not int or not 0 < entry[col] < 2**63):
            raise ApiError(422, 'bad_idle_policy', f'{field} entries need {col} and enabled')
          self._idle_target(c, actor, col, entry[col])
          c.execute(f'INSERT INTO idle_policy({col},enabled,timezone,allowed_windows_json,peak_rate,max_per_day,updated_by,'
                    f'updated_at) VALUES(?,?,NULL,NULL,NULL,NULL,?,?) ON CONFLICT({col}) DO UPDATE SET enabled=excluded.enabled,'
                    'updated_by=excluded.updated_by,updated_at=excluded.updated_at', (entry[col], entry['enabled'], actor['id'], now))
      return {'policy': self._idle_policy_view(c)}

  def _idle_target(self, c, actor, col, target):
    if col == 'message_id':
      self._records_scope(c, actor, target, include_all=True)      # refuses unknown and Guest-written widgets
    elif not c.execute("SELECT 1 FROM principals WHERE id=? AND kind='agent' AND status='admitted'", (target,)).fetchone():
      raise ApiError(404, 'no_principal', 'unknown agent')

  @staticmethod
  def idle_visit_starts(c, now):
    """{agent: start times}, oldest first, over the last 25 hours and across every widget.

    The cap covers any 24 hours, and the scheduler also scores the minutes before a check. With only 24 hours of history,
    a visit would drop out while those minutes still count, and the cap would lift one check too early.
    """
    out = {}
    for pid, at in c.execute('SELECT principal_id,started_at FROM idle_visits WHERE started_at>? ORDER BY started_at,id',
                             (now - VISITS_BACK_SEC,)):
      out.setdefault(pid, []).append(at)
    return {pid: tuple(times) for pid, times in out.items()}

  def idle_visit_start(self, c, pid, mid, now, *, lease_sec, pool_id=None, surplus=None, rate=None, gate=None):
    """Store a visit and return its id, or None once the agent has had its visits for the past 24 hours.

    The caller holds the write transaction, so two hosts can never both take the last place.
    """
    cap = c.execute('SELECT max_per_day FROM idle_policy WHERE id=1').fetchone()[0]
    if sum(at > now - DAY for at in self.idle_visit_starts(c, now).get(pid, ())) >= cap:
      return None
    return c.execute('INSERT INTO idle_visits(principal_id,message_id,pool_id,surplus,rate,gate_json,started_at,lease_until) '
                     'VALUES(?,?,?,?,?,?,?,?)',
                     (pid, mid, pool_id, surplus, rate, json.dumps(gate or {}), now, now + lease_sec)).lastrowid
