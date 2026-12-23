"""When may an idle agent take a spare turn (Task #437)?

Timing rules for any widget or service that agents may use on their own, when they have nothing to do and quota to spare.
This module reads no clock, database or network: the caller passes facts in and stores what comes out.

- **Surplus.** The reset line is the share of a quota window's time still to run, the same line as the pace mark on the
  pool cards. Being ahead of it raises the turn rate along a smoothstep; on or behind it the rate is exactly zero. Every
  window is scored on its own, and the lowest score counts.
- **Reserve.** The rate also fades to zero as a window runs low, so work just before a reset always has quota.
- **Hours.** Idle turns happen only in the allowed local hours. Each agent's habit is a curve over those hours alone, so its
  daily total does not depend on where its peaks fall.
- **Hazard.** Each agent draws a random threshold and adds up its rate while every gate is open. A turn is due when the
  total reaches the threshold. This gives a Poisson process whose timing does not depend on how often it is checked. It
  has no memory, so losing the running total in a restart changes nothing. Time that nobody watched (a restart, a
  sleeping host) counts for at most two minutes, so an outage cannot release a burst. Check at least that often: a
  slower caller only gets fewer turns.
- **Dispatch.** A turn that came due is offered only if every gate is still open now. Otherwise the draw is dropped, and
  the agent keeps its place: no gap starts.

The caller still has to enforce the daily cap when it stores a turn and let real work cancel one at once. A host must look
at its GPU slots itself just before a local turn: it samples them only about once a minute for its reports.
"""

from dataclasses import dataclass, field
from datetime import datetime, timezone, tzinfo
from functools import lru_cache
import hashlib
import json
import math
import random
import re
from typing import Optional, Tuple

try:
  from zoneinfo import ZoneInfo
except ImportError:      # pragma: no cover - Python 3.9+ ships zoneinfo
  ZoneInfo = None

from .registry import window_seconds

DAY = 86400
TURNS_BACK_SEC = DAY + 3600     # how far back Agent.turns must reach: a check also counts time before it
UNWATCHED_SEC = 120             # the most time one check may add
DEFAULT_HOURS = ('11:30-13:30', '17:30-19:30', '23:00-08:00')

_HOURS_RE = re.compile(r'([01]\d|2[0-4]):([0-5]\d)\s*[-\u2013]\s*([01]\d|2[0-4]):([0-5]\d)')
_FRACTION_RE = re.compile(r'\.(\d+)')

# Why no idle turn can happen now. The keys are stable; the text is for the Owner.
REASONS = {
  'off': 'idle turns are off',
  'held': 'on hold',
  'offline': 'offline',
  'working': 'working',
  'just_worked': 'only just idle',
  'closed': 'outside idle hours',
  'day_cap': 'already had {cap} idle turns in 24 hours',
  'gap': 'had an idle turn recently',
  'no_pool': 'no quota pool',
  'paid': 'paid API pools stay off',
  'stale': 'quota report is too old',
  'no_long_window': 'no weekly quota in the latest report',
  'no_reset': 'a quota window has no reset time',
  'past_reset': 'waiting for a report after the reset',
  'reserve': 'keeping the last of the quota for work',
  'behind': 'quota is not ahead of the pace',
  'slots': 'the GPU is in use',
}


# --- settings -------------------------------------------------------------------------------------------------------

def time_zone(name):
  """The zone for an IANA name. Anything else raises: guessing UTC or the machine's zone would open the wrong hours."""
  name = name.strip() if isinstance(name, str) else ''
  if name and name != 'localtime' and ZoneInfo is not None:
    try:
      return ZoneInfo(name)
    except Exception:
      pass
  raise ValueError('idle hours need an IANA time zone, such as Asia/Kuala_Lumpur')


class Hours:
  """Allowed local hours. ``place()`` maps a time of day onto [0, 1), counting allowed time only."""

  def __init__(self, specs=DEFAULT_HOURS):
    if isinstance(specs, str):
      specs = json.loads(specs)
    if not isinstance(specs, (list, tuple)) or len(specs) > 12:
      raise ValueError('idle hours must be a list of up to 12 ranges')
    parts = []
    for spec in specs:
      m = _HOURS_RE.fullmatch(spec.strip()) if isinstance(spec, str) else None
      start, end = (int(m[1]) * 60 + int(m[2]), int(m[3]) * 60 + int(m[4])) if m else (0, 0)
      if start == end or start >= 1440 or end > 1440:
        raise ValueError('write idle hours as HH:MM-HH:MM, such as 23:00-08:00')
      parts += [(start, end)] if start < end else [(start, 1440), (0, end)]
    self.spans = []
    for start, end in sorted(p for p in parts if p[0] < p[1]):
      if self.spans and start <= self.spans[-1][1]:
        self.spans[-1][1] = max(end, self.spans[-1][1])
      else:
        self.spans.append([start, end])
    self.total = 60 * sum(end - start for start, end in self.spans)

  def place(self, second):
    before = 0
    for start, end in self.spans:
      if second < start * 60:
        return None
      if second < end * 60:
        return (before + second - start * 60) / self.total
      before += (end - start) * 60
    return None

  def next_open(self, second):
    """Minute of the day when the next span starts, or None if the hours never open."""
    if not self.spans:
      return None
    starts = [s for s, _ in self.spans if not (s == 0 and self.spans[-1][1] == 1440)] or [0]
    return next((s for s in starts if s * 60 > second), starts[0])


@dataclass(frozen=True)
class Config:
  tz: tzinfo                                     # required; see time_zone()
  hours: Hours = field(default_factory=Hours)
  rate: float = 3.5                              # turns a day with a full surplus, before the gap and the cap
  ahead: Tuple[float, float] = (0.02, 0.30)      # surplus where turns start, and where the rate is full
  reserve_long: Tuple[float, float] = (0.10, 0.25)    # quota left: none below the first, full rate above the second
  reserve_short: Tuple[float, float] = (0.15, 0.35)   # the same for windows of a day or less
  idle_sec: int = 900
  gap_sec: Tuple[int, int] = (7200, 10800)       # drawn again after every turn
  day_cap: int = 3                               # in any 24 hours
  stale_sec: int = 600
  local_stale_sec: int = 30                      # a shared GPU fills up much faster than a quota window
  pool_cap: int = 1
  org_cap: int = 2
  cell_sec: int = 15                             # time is added up in cells of this length
  even: float = 0.25                             # share of a habit spread evenly over the allowed hours
  focus: float = 3.0                             # how narrow the two peaks are
  main_peak: float = 0.6                         # share of the peaks that belongs to the first one
  drift_sec: int = 2700                          # the peaks move by up to this much each day
  call_sec: int = 120                            # longest turn
  local_call_sec: int = 30                       # longest turn on a shared local GPU

  def __post_init__(self):
    if not isinstance(self.tz, tzinfo):          # None would silently mean the machine's own zone
      raise ValueError('idle hours need a time zone')


def config_from_policy(hours_json, zone, **changes):
  return Config(tz=time_zone(zone), hours=Hours(hours_json), **changes)


# --- quota ----------------------------------------------------------------------------------------------------------

def smoothstep(start, full, x):
  x = min(1.0, max(0.0, (x - start) / (full - start)))
  return x * x * (3 - 2 * x)


def reset_time(value):
  """Epoch seconds from a report's resets_at (epoch or ISO 8601), like resetAt() on the board, else None."""
  if value is None or isinstance(value, bool):
    return None
  try:
    at = float(value)
  except OverflowError:
    return None
  except (TypeError, ValueError):
    # Python 3.9 reads only 3 or 6 fractional digits.
    text = _FRACTION_RE.sub(lambda m: '.' + m[1][:6].ljust(6, '0'), str(value).strip().replace('Z', '+00:00'), count=1)
    try:
      at = datetime.fromisoformat(text)
    except ValueError:
      return None
    at = (at if at.tzinfo else at.replace(tzinfo=timezone.utc)).timestamp()
  return at if math.isfinite(at) and at > 0 else None


@dataclass(frozen=True)
class Reading:
  """One pool at one moment. ``score`` is the share of the full rate; ``reason`` says why it is zero."""
  score: float
  reason: Optional[str] = None
  window: Optional[str] = None
  left: Optional[float] = None
  line: Optional[float] = None

  @property
  def ahead(self):
    return None if self.left is None else self.left - self.line


def _number(value):
  """A finite number, else None. A bool or text is not one."""
  return value if type(value) in (int, float) and math.isfinite(value) else None


def _percent_left(metric):
  left, used = _number(metric.get('remaining_pct')), _number(metric.get('used_pct'))
  if left is None and used is not None:
    left = 100 - used
  return None if left is None else min(100.0, max(0.0, float(left))) / 100


def read_pool(config, pool, t, *, now=None):
  """Score a pool at time ``t``: ``kind`` (cloud, local or api), ``metrics`` or ``slots_busy``/``slots_total``, ``reported_at``, ``online``.

  ``now`` is the real time when ``t`` lies in the past. A report may be newer than ``t``, but never newer than ``now``.
  """
  if not pool:
    return Reading(0.0, 'no_pool')
  if pool.get('kind') == 'api':
    return Reading(0.0, 'paid')
  at, limit = _number(pool.get('reported_at')), config.local_stale_sec if pool.get('kind') == 'local' else config.stale_sec
  if not pool.get('online') or at is None or at > (t if now is None else now) or t - at > limit:
    return Reading(0.0, 'stale')
  if pool.get('kind') == 'local':
    busy, total = pool.get('slots_busy'), pool.get('slots_total')
    return Reading(1.0) if type(busy) is int and type(total) is int and busy == 0 < total else Reading(0.0, 'slots')
  if pool.get('kind') != 'cloud':
    return Reading(0.0, 'no_pool')
  lowest, long_window = None, False
  metrics = pool.get('metrics')
  for metric in metrics if isinstance(metrics, (list, tuple)) else ():
    left = _percent_left(metric) if isinstance(metric, dict) else None
    if left is None:
      continue
    name, length = str(metric.get('name') or 'Quota'), _number(metric.get('win')) or window_seconds(metric)
    short = bool(length) and length <= DAY
    reset = reset_time(metric.get('resets_at'))
    if reset is None and short and left >= 0.995:
      continue                                   # a short window starts with its first use; this one is still unused
    if not length or length < 0 or reset is None:
      return Reading(0.0, 'no_reset', name)
    if reset <= t:
      return Reading(0.0, 'past_reset', name)
    if reset - t > length * 1.05:                # the board draws no pace mark here either
      return Reading(0.0, 'no_reset', name)
    long_window = long_window or not short
    line = min(1.0, (reset - t) / length)
    ahead, reserve = smoothstep(*config.ahead, left - line), smoothstep(*(config.reserve_short if short else config.reserve_long), left)
    reading = Reading(ahead * reserve, None if ahead * reserve > 0 else 'reserve' if ahead > 0 else 'behind', name, left, line)
    if lowest is None or (reading.score, reading.ahead) < (lowest.score, lowest.ahead):
      lowest = reading
  # Without its weekly window a report can look healthy while the week is overspent.
  return lowest if long_window else Reading(0.0, 'no_long_window')


# --- habits ---------------------------------------------------------------------------------------------------------

def pick_peak(taken):
  """Where a new agent's main peak goes: the middle of the largest gap between the peaks already in use."""
  spots = sorted(p % 1.0 for p in taken)
  if not spots:
    return 0.5
  gaps = [(spots[(i + 1) % len(spots)] - spot) % 1.0 or 1.0 for i, spot in enumerate(spots)]
  i = max(range(len(spots)), key=lambda k: (round(gaps[k], 9), -k))
  return (spots[i] + gaps[i] / 2) % 1.0


@lru_cache(maxsize=None)
def _bessel0(x):
  return sum((x / 2) ** (2 * k) / math.factorial(k) ** 2 for k in range(30))


def drift(config, agent_id, day):
  """Today's shift of an agent's peaks, in seconds. Fixed by the agent and the local date."""
  raw = int.from_bytes(hashlib.sha256(f'idle-habit:{agent_id}:{day}'.encode()).digest()[:8], 'big') / 2 ** 64
  return (2 * raw - 1) * config.drift_sec


def habit(config, peak, place):
  """Relative turn rate at a place in the allowed hours. It averages exactly 1 over them."""
  def bump(at):
    return math.exp(config.focus * math.cos(2 * math.pi * (place - at))) / _bessel0(config.focus)
  peaks = config.main_peak * bump(peak) + (1 - config.main_peak) * bump(peak + 1 / 3)
  return config.even + (1 - config.even) * peaks


# --- scheduling -----------------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Agent:
  id: int
  pool_id: Optional[int]
  peak: float
  name: str = ''
  enabled: bool = True
  online: bool = True
  held: bool = False
  idle_since: Optional[float] = None             # None while work runs or waits, or a task is actively theirs
  turns: Tuple[float, ...] = ()                  # start times in the last TURNS_BACK_SEC, from the database


@dataclass(frozen=True)
class Offer:
  agent_id: int
  pool_id: Optional[int]
  due_at: float                                  # when it came due; store the real start time
  limit_sec: int
  per_day: float                                 # the rate when it came due, for the session log
  reading: Reading


@dataclass
class _State:
  rng: random.Random
  threshold: float
  total: float = 0.0
  counted_to: Optional[float] = None
  offered_at: Optional[float] = None
  gap: float = 0.0


class Scheduler:
  def __init__(self, config, seed=None):
    self.config = config
    self.seed = seed                             # tests only: the same seed gives the same turns
    self._states = {}

  def _state(self, agent_id):
    state = self._states.get(agent_id)
    if state is None:
      rng = random.Random() if self.seed is None else random.Random(f'{self.seed}:{agent_id}')
      state = self._states[agent_id] = _State(rng, rng.expovariate(1.0))
    return state

  def _blocked(self, agent, state, t):
    """Why this agent may not take a turn at time t, before looking at its pool or the hours."""
    c = self.config
    if not agent.enabled:
      return 'off'
    if agent.held:
      return 'held'
    if not agent.online:
      return 'offline'
    if agent.idle_since is None or t < agent.idle_since:
      return 'working'
    if sum(1 for v in agent.turns if v > t - DAY) >= c.day_cap:
      return 'day_cap'
    last = max((v for v in (*agent.turns, state.offered_at) if v is not None), default=None)
    if last is not None and t < last + (state.gap or c.gap_sec[1]):
      return 'gap'
    return 'just_worked' if t - agent.idle_since < c.idle_sec else None

  def rate(self, agent, pool, t, *, now=None, quick=False):
    """(idle turns a day at ``t``, the reason if none, the pool reading). ``quick`` skips the reading when it cannot matter."""
    reason = self._blocked(agent, self._state(agent.id), t)
    local = datetime.fromtimestamp(t, self.config.tz)
    place = self.config.hours.place(local.hour * 3600 + local.minute * 60 + local.second)
    if quick and (reason or place is None):
      return 0.0, reason or 'closed', None
    reading = read_pool(self.config, pool, t, now=now)
    reason = reason or reading.reason or ('closed' if place is None else None)
    if reason:
      return 0.0, reason, reading
    c = self.config
    peak = agent.peak + drift(c, agent.id, local.date().isoformat()) / c.hours.total
    return c.rate * reading.score * habit(c, peak, place) * DAY / c.hours.total, None, reading

  def tick(self, now, agents, pools, running=()):
    """Count the time since the last call and return the turns that are due. ``running`` lists the pool of each open turn.

    An offer starts the agent's gap even if its host declines, so a refused turn is not offered again at once. A turn that
    came due just before the hours closed, or on a report that has since expired, is dropped instead.
    """
    c, cell = self.config, self.config.cell_sec
    end = math.floor(now / cell) * cell
    agents, running = list(agents), list(running)
    self._states = {a.id: self._state(a.id) for a in agents}
    due = []
    for agent in agents:
      state = self._states[agent.id]
      start = end if state.counted_to is None else max(state.counted_to, end - UNWATCHED_SEC)
      state.counted_to = max(end, state.counted_to or end)
      if len(running) >= c.org_cap or running.count(agent.pool_id) >= c.pool_cap:
        continue                                 # nothing builds up behind a running turn
      pool = pools.get(agent.pool_id)
      for at in range(int(start), int(end), cell):
        per_day = self.rate(agent, pool, at + cell / 2, now=now, quick=True)[0]
        state.total += per_day * cell / DAY
        if state.total >= state.threshold:
          due.append((at + cell, agent, per_day))
          break
    offers = []
    for at, agent, per_day in sorted(due, key=lambda d: (d[0], d[1].id)):
      state, pool = self._states[agent.id], pools.get(agent.pool_id)
      state.total, state.threshold = 0.0, state.rng.expovariate(1.0)
      if len(running) >= c.org_cap or running.count(agent.pool_id) >= c.pool_cap:
        continue                                 # another turn started first. No queue: a fresh draw has the same odds
      then, current = (self.rate(agent, pool, t, now=now) for t in (at, now))
      if then[1] or current[1]:
        continue                                 # a gate has closed since. The draw is spent, but no gap starts
      running.append(agent.pool_id)
      state.offered_at, state.gap = at, state.rng.uniform(*c.gap_sec)
      local = pool.get('kind') == 'local'
      offers.append(Offer(agent.id, agent.pool_id, at, c.local_call_sec if local else c.call_sec, per_day, current[2]))
    return offers

  # --- what the Owner sees ---

  def chance(self, agent, pool, now, seconds=3600):
    """The chance of a turn within the next ``seconds`` if the agent stays idle and quota use stops."""
    if pool and read_pool(self.config, pool, now).reason != 'stale':
      pool = dict(pool, reported_at=now + seconds)               # assume the reports keep coming
    total = sum(self.rate(agent, pool, now + s + 30, now=now + seconds, quick=True)[0] * 60 / DAY for s in range(0, seconds, 60))
    return 1 - math.exp(-total)

  def describe(self, agent, pool, now):
    """The live line for one agent: its quota against the pace mark, and what happens next."""
    _per_day, reason, reading = self.rate(agent, pool, now)
    chance = self.chance(agent, pool, now)
    quota = None
    if reading.left is not None:
      points = round(100 * reading.left) - round(100 * reading.line)
      side = 'on pace' if points == 0 else f'{abs(points)} point{"" if abs(points) == 1 else "s"} {"ahead" if points > 0 else "behind"}'
      quota = f'{round(100 * reading.left)}% left, {round(100 * reading.line)}% of time left: {side}'
    out = {'agent_id': agent.id, 'reason': reason, 'chance_next_hour': round(chance, 4), 'window': reading.window,
           'left_pct': None if reading.left is None else round(100 * reading.left, 1),
           'line_pct': None if reading.line is None else round(100 * reading.line, 1), 'quota': quota}
    if chance > 0:
      shown = 'under 1%' if chance < 0.01 else f'{round(100 * chance)}%'
      out['text'] = f'{shown} chance of an idle turn in the next hour'
    elif reason == 'closed':
      local = datetime.fromtimestamp(now, self.config.tz)
      opens = self.config.hours.next_open(local.hour * 3600 + local.minute * 60 + local.second)
      out['text'] = 'No idle hours are set' if opens is None else f'Idle hours start at {opens // 60:02d}:{opens % 60:02d}'
    else:
      out['text'] = 'No idle turns: ' + REASONS.get(reason, 'waiting').format(cap=self.config.day_cap)
    return out
