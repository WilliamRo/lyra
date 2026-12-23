"""Task #437: when an idle agent may take a spare turn. Synthetic pools and seeded draws; no server, clock or network."""

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
  sys.path.insert(0, str(ROOT))

from lyra_server import idle_quota_scheduler as L  # noqa: E402

DAY, WEEK, HOUR = 86400, 604800, 3600
ZONE = timezone(timedelta(hours=8))
MONDAY = datetime(2026, 12, 21, tzinfo=ZONE).timestamp()         # local midnight


def at(clock, day=0):
  h, m, s = (list(map(int, clock.split(':'))) + [0])[:3]
  return MONDAY + day * DAY + h * HOUR + m * 60 + s


def config(**changes):
  # A fixed offset needs no time zone data, which some hosts lack. Real settings go through config_from_policy().
  return L.Config(**{'tz': ZONE, 'hours': L.Hours(json.dumps(L.DEFAULT_HOURS)), **changes})


def named_zone(test, name):
  try:
    return L.time_zone(name)
  except ValueError:
    test.skipTest('no time zone data on this host')


def weekly(left, now, *, to_run=0.5, **extra):
  return {'name': 'Weekly', 'remaining_pct': 100 * left, 'resets_at': now + to_run * WEEK, 'win': WEEK, **extra}


def short(left, now, *, to_run=0.5):
  return {'name': '5-hour', 'remaining_pct': 100 * left, 'resets_at': now + to_run * 5 * HOUR, 'win': 5 * HOUR}


def cloud(now, *metrics, **extra):
  return {'kind': 'cloud', 'online': True, 'reported_at': now, 'metrics': list(metrics), **extra}


def idle(i=1, pool_id=1, peak=0.3, **extra):
  return L.Agent(i, pool_id, peak, **{'idle_since': MONDAY - DAY, **extra})


def simulate(c, count, *, days=7, pools=1, seed=1, step=60, ahead=0.2, busy_for=75, outage=None, caps=True):
  """A week of checks. Quota stays ``ahead`` of the line. Returns {agent: [turn times]}."""
  scheduler, peaks, reset = L.Scheduler(c, seed=seed), [], MONDAY + WEEK
  for _ in range(count):
    peaks.append(L.pick_peak(peaks))
  turns, running = {i: [] for i in range(count)}, []
  for k in range(int(days * DAY // step) + 1):
    now = MONDAY + k * step
    if outage and outage[0] <= (now - MONDAY) % DAY < outage[1]:
      continue
    running = [(p, end) for p, end in running if end > now]
    # Each report says what is left now; within one check the line keeps moving under it.
    left = min(1.0, max(0.0, (reset - now) / WEEK + ahead))
    usage = {p: cloud(now, {'name': 'Weekly', 'remaining_pct': 100 * left, 'resets_at': reset, 'win': WEEK}) for p in range(pools)}
    agents = [L.Agent(i, i % pools, peaks[i], idle_since=MONDAY - DAY, turns=tuple(v for v in turns[i] if v > now - L.TURNS_BACK_SEC))
              for i in range(count)]
    for offer in scheduler.tick(now, agents, usage, [p for p, _ in running] if caps else ()):
      turns[offer.agent_id].append(offer.due_at)
      running.append((offer.pool_id, offer.due_at + busy_for))
  return turns


def most_in_5_min(turns):
  starts = sorted(t for times in turns.values() for t in times)
  return max((sum(1 for t in starts[i:] if t - first < 300) for i, first in enumerate(starts)), default=0)


class CurveTests(unittest.TestCase):
  def test_the_surplus_curve_is_exactly_zero_and_one_at_its_ends_and_never_falls(self):
    curve = lambda x: L.smoothstep(*config().ahead, x)
    self.assertEqual([curve(x) for x in (-1, -0.05, 0, 0.02)], [0, 0, 0, 0])
    self.assertEqual([curve(x) for x in (0.30, 0.5, 1)], [1, 1, 1])
    self.assertAlmostEqual(curve(0.16), 0.5)
    values = [curve(x / 1000) for x in range(-100, 1001)]
    self.assertEqual(values, sorted(values))
    self.assertLess(max(b - a for a, b in zip(values, values[1:])), 0.006)      # no jump anywhere

  def test_a_low_window_fades_out_before_a_reset(self):
    c, now = config(), at('12:00')
    score = lambda *metrics: L.read_pool(c, cloud(now, *metrics), now)
    self.assertEqual(score(weekly(0.06, now, to_run=0.001)).score, 0)            # ahead of the line, but nearly empty
    self.assertEqual(score(weekly(0.06, now, to_run=0.001)).reason, 'reserve')
    self.assertEqual(score(weekly(0.10, now, to_run=0.001)).score, 0)
    self.assertTrue(0 < score(weekly(0.17, now, to_run=0.001)).score < 0.5)
    self.assertEqual(score(weekly(0.40, now, to_run=0.001)).score, 1)
    # A short window keeps more back: 15 to 35 percent.
    healthy = weekly(0.9, now)
    self.assertEqual(score(healthy, short(0.15, now, to_run=0.001)).reason, 'reserve')
    self.assertTrue(0 < score(healthy, short(0.25, now, to_run=0.001)).score < 1)
    self.assertEqual(score(healthy, short(0.35, now, to_run=0.001)).score, 1)

  def test_every_window_is_scored_alone_and_the_lowest_counts(self):
    c, now = config(), at('12:00')
    tight = L.read_pool(c, cloud(now, weekly(0.95, now), short(0.55, now)), now)
    self.assertEqual((tight.window, round(tight.ahead, 6)), ('5-hour', 0.05))
    self.assertEqual(tight, L.read_pool(c, cloud(now, short(0.55, now), weekly(0.95, now)), now))
    spent = L.read_pool(c, cloud(now, weekly(0.40, now), short(0.99, now)), now)
    self.assertEqual((spent.window, spent.score, spent.reason), ('Weekly', 0, 'behind'))

  def test_a_fresh_weekly_window_starts_quietly(self):
    c = config()
    score = lambda hours: L.read_pool(c, cloud(MONDAY, weekly(1.0, MONDAY, to_run=1 - hours * HOUR / WEEK)), MONDAY).score
    self.assertEqual(score(0), 0)
    self.assertLess(score(6), 0.02)
    self.assertTrue(0.3 < score(24) < 0.5)
    self.assertGreater(score(48), 0.97)


class QuotaGateTests(unittest.TestCase):
  def reason(self, pool, now=None):
    reading = L.read_pool(config(), pool, now or at('12:00'))
    self.assertTrue(reading.score == 0 or reading.reason is None)
    return reading.reason

  def test_a_report_must_be_fresh_and_its_reporter_online(self):
    now = at('12:00')
    good = cloud(now, weekly(0.9, now))
    self.assertIsNone(self.reason(good))
    self.assertIsNone(self.reason(good, now + 600))
    self.assertEqual(self.reason(good, now + 601), 'stale')
    self.assertEqual(self.reason(dict(good, reported_at=None)), 'stale')
    self.assertEqual(self.reason(dict(good, online=False)), 'stale')

  def test_a_missing_weekly_window_pauses_instead_of_looking_healthy(self):
    now = at('12:00')
    self.assertEqual(self.reason(cloud(now, short(1.0, now, to_run=0.2))), 'no_long_window')
    self.assertEqual(self.reason(cloud(now)), 'no_long_window')
    self.assertEqual(self.reason(cloud(now, {'name': 'Weekly', 'resets_at': now + DAY, 'win': WEEK})), 'no_long_window')

  def test_reset_times_that_are_missing_past_or_impossible_pause(self):
    now = at('12:00')
    self.assertEqual(self.reason(cloud(now, weekly(0.9, now, to_run=-0.001))), 'past_reset')
    self.assertEqual(self.reason(cloud(now, dict(weekly(0.9, now), resets_at=None))), 'no_reset')
    self.assertEqual(self.reason(cloud(now, dict(weekly(0.9, now), resets_at='soon'))), 'no_reset')
    self.assertEqual(self.reason(cloud(now, weekly(0.99, now, to_run=1.2))), 'no_reset')
    self.assertEqual(self.reason(cloud(now, weekly(0.9, now), {'name': 'Credits', 'remaining_pct': 80, 'resets_at': now + DAY})), 'no_reset')
    # A window that passes its reset between two reports closes at that moment.
    soon = cloud(now, weekly(0.9, now, to_run=60 / WEEK))
    self.assertIsNone(self.reason(soon, now + 59))
    self.assertEqual(self.reason(soon, now + 60), 'past_reset')

  def test_an_unused_short_window_has_no_reset_yet_and_is_ignored(self):
    now = at('12:00')
    unused = {'name': '5-hour', 'remaining_pct': 100.0, 'win': 5 * HOUR}
    self.assertEqual(L.read_pool(config(), cloud(now, weekly(0.9, now), unused), now).window, 'Weekly')
    self.assertEqual(self.reason(cloud(now, weekly(0.9, now), dict(unused, remaining_pct=80.0))), 'no_reset')

  def test_paid_unknown_and_missing_pools_stay_off(self):
    now = at('12:00')
    self.assertEqual(self.reason(dict(cloud(now, weekly(1.0, now)), kind='api')), 'paid')
    self.assertEqual(self.reason(dict(cloud(now, weekly(1.0, now)), kind=None)), 'no_pool')
    self.assertEqual(self.reason(None), 'no_pool')

  def test_a_local_gpu_needs_every_slot_free(self):
    now = at('12:00')
    gpu = {'kind': 'local', 'online': True, 'reported_at': now, 'slots_busy': 0, 'slots_total': 4}
    self.assertEqual(L.read_pool(config(), gpu, now), L.Reading(1.0))
    for change in ({'slots_busy': 1}, {'slots_busy': None}, {'slots_total': None}, {'slots_total': 0}):
      self.assertEqual(self.reason(dict(gpu, **change)), 'slots')
    self.assertIsNone(self.reason(gpu, now + 30))
    self.assertEqual(self.reason(gpu, now + 31), 'stale')

  def test_reset_times_read_like_the_board(self):
    for value in (1798000000, '1798000000', '2026-12-23T04:26:40Z', '2026-12-23T12:26:40+08:00', '2026-12-23T04:26:40.0000000Z'):
      self.assertEqual(L.reset_time(value), 1798000000, value)
    for value in (None, '', 0, -5, 'Dec 24', True, float('nan'), float('inf'), 10 ** 400, [], {}):
      self.assertIsNone(L.reset_time(value), str(value)[:20])

  def test_reset_fractions_of_any_length_read_on_every_python(self):
    for digits in range(1, 10):                                                      # 3.9 alone reads only 3 or 6
      fraction = '246813579'[:digits]
      for zone in ('Z', '+00:00', ''):
        self.assertAlmostEqual(L.reset_time(f'2026-12-23T04:26:40.{fraction}{zone}'), 1798000000 + float('0.' + fraction[:6]), places=5, msg=fraction + zone)

  def test_a_report_time_that_is_not_a_past_moment_is_stale(self):
    now = at('12:00')
    for value in (float('nan'), float('inf'), float('-inf'), 'soon', str(now), True, [], {}, now + 0.001, now + DAY):
      for pool in (cloud(now, weekly(0.9, now)), {'kind': 'local', 'online': True, 'slots_busy': 0, 'slots_total': 1}):
        pool = {1: dict(pool, reported_at=value)}
        self.assertEqual(self.reason(pool[1]), 'stale', value)
        scheduler = L.Scheduler(config(), seed=1)
        scheduler.tick(now - 60, [idle()], pool)
        scheduler._state(1).threshold = 1e-12
        self.assertEqual(scheduler.tick(now, [idle()], pool), [], value)

  def test_malformed_metrics_pause_without_raising(self):
    now = at('12:00')
    good = weekly(0.9, now)
    for metrics in (None, 5, 'x', {}, [None], ['x'], [[]], [dict(good, remaining_pct='90')], [dict(good, remaining_pct=None, used_pct='10')],
                    [dict(good, remaining_pct=float('nan'))], [dict(good, remaining_pct=True)]):
      self.assertEqual(self.reason(cloud(now, metrics=metrics)), 'no_long_window', str(metrics))
    for win in (-WEEK, float('nan'), 'week', []):
      self.assertIn(self.reason(cloud(now, dict(good, win=win))), ('no_reset', None), str(win))     # else the name says how long it is


class HoursTests(unittest.TestCase):
  def open(self, clock, c=None):
    return L.Scheduler(c or config()).rate(idle(), cloud(at(clock), weekly(0.9, at(clock))), at(clock))[1] is None

  def test_each_range_opens_and_closes_on_the_second(self):
    for start, last, end, before in (('11:30:00', '13:29:59', '13:30:00', '11:29:59'), ('17:30:00', '19:29:59', '19:30:00', '17:29:59'),
                                     ('23:00:00', '07:59:59', '08:00:00', '22:59:59')):
      self.assertEqual([self.open(x) for x in (before, start, last, end)], [False, True, True, False], start)

  def test_the_night_range_runs_through_midnight(self):
    self.assertTrue(all(self.open(x) for x in ('23:59:59', '00:00:00', '00:00:01', '03:00:00')))
    hours = L.Hours()
    self.assertEqual(hours.total, 13 * HOUR)
    self.assertEqual(hours.place(0), 0)
    self.assertAlmostEqual(hours.place(DAY - 1), 1 - 1 / hours.total)              # the circle closes at midnight
    self.assertIsNone(hours.place(12 * HOUR + 2 * HOUR))

  def test_ranges_merge_and_bad_ones_are_refused(self):
    self.assertEqual(L.Hours(['08:00-10:00', '09:00-12:00', '12:00-13:00']).spans, [[480, 780]])
    self.assertEqual(L.Hours(['00:00-24:00']).total, DAY)
    self.assertEqual(L.Hours('["22:00-24:00"]').spans, [[1320, 1440]])
    for bad in (['8-10'], ['08:00-08:00'], ['24:00-08:00'], ['08:00-24:30'], ['08:61-09:00'], [None], {'a': 1}, ['08:00-09:00'] * 13):
      with self.assertRaises(ValueError, msg=str(bad)):
        L.Hours(bad)

  def test_no_hours_means_no_turns(self):
    c = config(hours=L.Hours('[]'))
    self.assertFalse(self.open('12:00', c))
    self.assertEqual(L.Scheduler(c).describe(idle(), cloud(at('12:00'), weekly(0.9, at('12:00'))), at('12:00'))['text'], 'No idle hours are set')

  def test_hours_follow_the_zone(self):
    utc = config(tz=timezone.utc)
    self.assertEqual([self.open('14:00'), self.open('14:00', utc)], [False, True])   # 06:00 in UTC: guessing the zone would open work hours
    self.assertEqual([self.open('18:00'), self.open('18:00', utc)], [True, False])

  def test_only_a_named_zone_is_accepted_and_never_the_machine_zone(self):
    for zone in (None, '', ' ', 'Mars/Base', '+08:00', '-03:30', 'Z', 'UTC+8', 'localtime', '../UTC', '/etc/localtime', 'Asia', 8):
      with self.assertRaises(ValueError, msg=str(zone)):
        L.config_from_policy(list(L.DEFAULT_HOURS), zone)
    for zone in (None, 'Asia/Kuala_Lumpur', 8):
      with self.assertRaises(ValueError, msg=str(zone)):
        L.Config(tz=zone)
    with self.assertRaises(TypeError):
      L.Config()
    with patch.object(L, 'ZoneInfo', lambda name: timezone.utc):                      # many Linux hosts have a file called localtime
      self.assertIs(L.time_zone('Etc/UTC'), timezone.utc)
      with self.assertRaises(ValueError):
        L.time_zone('localtime')
    named_zone(self, 'Asia/Kuala_Lumpur')
    c = L.config_from_policy(json.dumps(L.DEFAULT_HOURS), ' Asia/Kuala_Lumpur ')
    self.assertEqual([self.open(x, c) for x in ('14:00', '18:00', '22:59:59', '23:00')], [False, True, False, True])

  def test_a_clock_change_keeps_local_hours(self):
    zone = named_zone(self, 'Europe/London')
    c = L.Config(tz=zone)
    for day in (datetime(2026, 3, 28), datetime(2026, 3, 30)):                       # before and after summer time starts
      noon = day.replace(hour=11, minute=30, tzinfo=zone).timestamp()
      pool = cloud(noon - 1, weekly(0.9, noon))
      agent = idle(idle_since=noon - DAY)
      self.assertEqual(L.Scheduler(c).rate(agent, pool, noon - 1)[1], 'closed')
      self.assertIsNone(L.Scheduler(c).rate(agent, pool, noon)[1])


class HabitTests(unittest.TestCase):
  def test_every_habit_gives_the_same_daily_total(self):
    c = config()
    scheduler = L.Scheduler(c)
    for i, peak in ((1, 0.0), (2, 0.31), (3, 0.77)):
      total = 0
      for minute in range(1440):
        t = MONDAY + minute * 60 + 30
        total += scheduler.rate(idle(i, peak=peak), cloud(t, weekly(0.95, t)), t)[0] / 1440
      self.assertAlmostEqual(total, c.rate, places=3)

  def test_new_agents_fill_the_largest_gap(self):
    peaks = []
    for _ in range(30):
      peaks.append(L.pick_peak(peaks))
    self.assertEqual(peaks[:4], [0.5, 0.0, 0.25, 0.75])
    spots = sorted(peaks)
    gaps = [b - a for a, b in zip(spots, spots[1:] + [spots[0] + 1])]
    self.assertGreaterEqual(min(gaps), 1 / 32)
    self.assertLessEqual(max(gaps), 1 / 16)

  def test_peaks_drift_by_up_to_45_minutes_and_repeat_for_a_date(self):
    c = config()
    values = [L.drift(c, i, f'2026-12-{d:02d}') for i in range(20) for d in range(1, 29)]
    self.assertTrue(all(abs(v) <= 2700 for v in values))
    self.assertEqual(len(set(values)), len(values))
    self.assertGreater(max(values), 2500)
    self.assertLess(min(values), -2500)
    self.assertEqual(L.drift(c, 7, '2026-12-23'), L.drift(c, 7, '2026-12-23'))


class AgentGateTests(unittest.TestCase):
  def reason(self, agent, clock='12:00'):
    return L.Scheduler(config()).rate(agent, cloud(at(clock), weekly(0.9, at(clock))), at(clock))[1]

  def test_work_holds_and_switches_stop_turns(self):
    noon = at('12:00')
    self.assertIsNone(self.reason(idle()))
    self.assertEqual(self.reason(idle(idle_since=None)), 'working')
    self.assertEqual(self.reason(idle(enabled=False)), 'off')
    self.assertEqual(self.reason(idle(held=True)), 'held')
    self.assertEqual(self.reason(idle(online=False)), 'offline')
    self.assertEqual(self.reason(idle(idle_since=noon - 899)), 'just_worked')
    self.assertIsNone(self.reason(idle(idle_since=noon - 900)))

  def test_three_turns_in_any_24_hours(self):
    noon = at('12:00')
    old = (noon - DAY + 1, noon - 20 * HOUR, noon - 10 * HOUR)
    self.assertEqual(self.reason(idle(turns=old)), 'day_cap')
    self.assertIsNone(self.reason(idle(turns=(noon - DAY,) + old[1:])))             # the oldest has just aged out

  def test_the_cap_still_holds_for_time_counted_just_before_a_check(self):
    # The oldest turn turns 24 hours old between two checks. Only time after that moment may count.
    noon = at('12:00')
    agent = idle(turns=(noon - DAY + 45, noon - 20 * HOUR, noon - 10 * HOUR))
    scheduler, pool = L.Scheduler(config(), seed=1), {1: cloud(noon, weekly(0.9, noon))}
    scheduler.tick(noon, [agent], pool)
    scheduler._state(1).threshold = 1e-12
    offer, = scheduler.tick(noon + 60, [agent], pool)
    self.assertEqual(offer.due_at, noon + 60)

  def test_a_new_process_waits_the_longest_gap(self):
    noon = at('12:00')
    self.assertEqual(self.reason(idle(turns=(noon - 3 * HOUR + 1,))), 'gap')
    self.assertIsNone(self.reason(idle(turns=(noon - 3 * HOUR,))))


class TimingTests(unittest.TestCase):
  def test_the_same_seed_gives_the_same_turns_at_any_check_interval_up_to_two_minutes(self):
    # An unused pool, so every interval sees the same reports. The line still moves inside each check.
    runs = {step: simulate(config(), 3, days=4, step=step, seed=1, caps=False, pools=3, ahead=1) for step in (15, 60, 120)}
    self.assertGreater(sum(map(len, runs[15].values())), 9)
    # The one exception: a turn due in the last moments before closing is dropped if the next check comes too late.
    self.assertTrue(all(t + 120 < at(end, day) or t > at(end, day) for v in runs[15].values() for t in v for day in range(4) for end in ('08:00', '13:30', '19:30')))
    self.assertEqual(runs[60], runs[15])
    self.assertEqual(runs[120], runs[15])

  def test_turns_are_a_poisson_process_at_the_set_rate(self):
    c = config(gap_sec=(1, 1), day_cap=10 ** 6, pool_cap=10 ** 6, org_cap=10 ** 6, cell_sec=60)
    turns = simulate(c, 40, ahead=0.5, seed=3)
    per_day = [sum(1 for t in v if MONDAY + 4 * DAY <= t) / 3 for v in turns.values()]     # the full rate, days 5 to 7
    self.assertAlmostEqual(sum(per_day) / 40, c.rate, delta=0.6)                             # 420 expected, so 3 sigma is 0.5

  def test_time_nobody_watched_counts_for_two_minutes_at_most(self):
    c, start = config(), at('00:30')
    scheduler, agent = L.Scheduler(c, seed=1), idle()
    scheduler._state(1).threshold = 1e9
    pool = lambda now: {1: cloud(now, weekly(0.95, now))}
    scheduler.tick(start, [agent], pool(start))
    self.assertEqual(scheduler._state(1).total, 0)                                   # the first check only starts the clock
    scheduler.tick(start + 60, [agent], pool(start + 60))
    one = scheduler._state(1).total
    self.assertGreater(one, 0)
    scheduler.tick(start + 60 + 6 * HOUR, [agent], pool(start + 60 + 6 * HOUR))
    later = start + 60 + 6 * HOUR
    two_minutes = scheduler.rate(agent, pool(later)[1], later)[0] * 120 / DAY
    self.assertAlmostEqual(scheduler._state(1).total - one, two_minutes, delta=two_minutes / 20)

  def test_no_check_interval_ever_counts_more_than_two_minutes(self):
    start = at('00:30')
    for step in (15, 60, 119, 120, 121, 300, 600, 6 * HOUR):
      scheduler, seen = L.Scheduler(config(), seed=1), []
      scheduler._state(1).threshold = 1e9
      scheduler.rate = lambda agent, pool, t, **_: (seen.append(t), (0.0, 'closed', None))[1]
      scheduler.tick(start, [idle()], {})
      scheduler.tick(start + step, [idle()], {})
      self.assertEqual(len(seen) * 15, min(step // 15 * 15, 120), step)

  def test_nothing_builds_up_behind_a_running_turn(self):
    start = at('00:30')
    pool = {1: cloud(start + 60, weekly(0.95, start)), 2: cloud(start + 60, weekly(0.95, start))}
    for running in ([1], [2, 3]):
      scheduler = L.Scheduler(config(), seed=1)
      scheduler.tick(start, [idle()], pool)
      scheduler._state(1).threshold = 1e-12
      self.assertEqual(scheduler.tick(start + 60, [idle()], pool, running), [])
      self.assertEqual(scheduler._state(1).total, 0)
    self.assertEqual(len(scheduler.tick(start + 120, [idle()], pool, [2])), 1)       # another pool's turn does not block it

  def test_two_agents_due_together_do_not_queue(self):
    start = at('00:30')
    scheduler = L.Scheduler(config(), seed=1)
    agents, pool = [idle(1), idle(2, peak=0.35)], {1: cloud(start, weekly(0.95, start))}
    scheduler.tick(start, agents, pool)
    for i in (1, 2):
      scheduler._state(i).threshold = 1e-12
    offers = scheduler.tick(start + 60, agents, pool)
    self.assertEqual([o.agent_id for o in offers], [1])
    self.assertEqual(scheduler._state(2).total, 0)
    self.assertGreater(scheduler._state(2).threshold, 1e-6)                          # drawn again, not waiting to fire
    self.assertIsNone(scheduler._state(2).offered_at)

  def test_an_offer_carries_its_time_limit_and_reading(self):
    start = at('00:30')
    gpu = {'kind': 'local', 'online': True, 'reported_at': start, 'slots_busy': 0, 'slots_total': 2}
    for pool, limit in ((gpu, 30), (cloud(start, weekly(0.74, start)), 120)):
      scheduler = L.Scheduler(config(), seed=1)
      scheduler.tick(start, [idle()], {1: pool})
      scheduler._state(1).threshold = 1e-12
      offer, = scheduler.tick(start + 60, [idle()], {1: dict(pool, reported_at=start + 60)})
      self.assertEqual((offer.pool_id, offer.limit_sec, offer.due_at), (1, limit, start + 15))
      self.assertGreater(offer.per_day, 0)
    self.assertAlmostEqual(offer.reading.ahead, 0.24, places=3)


class DispatchTests(unittest.TestCase):
  """A turn that came due is offered only if every gate is still open when it would start."""

  def due(self, before, now, pool, agent=None, **changes):
    """Offers at ``now`` for a turn that came due just after ``before``."""
    agent, scheduler = agent or idle(), L.Scheduler(config(**changes), seed=1)
    scheduler.tick(before, [agent], {1: dict(pool, reported_at=before)})
    scheduler._state(1).threshold = 1e-12
    offers = scheduler.tick(now, [agent], {1: pool})
    state = scheduler._state(1)
    self.assertEqual(state.total, 0)
    self.assertGreater(state.threshold, 1e-9)                                         # spent either way, never waiting to fire
    self.assertEqual((state.offered_at is not None, state.gap > 0), (bool(offers), bool(offers)))    # no offer, no gap
    return offers

  def test_nothing_is_offered_at_or_after_closing_time(self):
    for closing in ('08:00', '13:30', '19:30'):
      end = at(closing)
      for before, now in ((end - 60, end), (end - 60, end + 5), (end - 15, end), (end - 90, end + 29)):
        self.assertEqual(self.due(before, now, cloud(now, weekly(0.9, now))), [], (closing, now - end))
      offer, = self.due(end - 75, end - 1, cloud(end - 1, weekly(0.9, end)))           # the last second still counts
      self.assertLess(offer.due_at, end)

  def test_a_turn_due_in_a_short_break_is_dropped_even_if_the_hours_are_open_again(self):
    now, hours = at('08:01'), L.Hours(['07:00-08:00', '08:01-09:00'])
    pool = cloud(now, weekly(0.9, now))
    self.assertEqual(self.due(at('07:59:45'), now, pool, hours=hours), [])             # due at 08:00:00
    self.assertEqual(len(self.due(at('07:59:30'), now, pool, hours=hours)), 1)          # due at 07:59:45

  def test_nothing_is_offered_on_an_expired_report(self):
    start = at('00:30')
    now = start + 60
    gpu = {'kind': 'local', 'online': True, 'slots_busy': 0, 'slots_total': 2}
    for pool, limit in ((cloud(now, weekly(0.9, now)), 600), (gpu, 30)):
      self.assertEqual(len(self.due(start, now, dict(pool, reported_at=now - limit))), 1)
      self.assertEqual(self.due(start, now, dict(pool, reported_at=now - limit - 1)), [])

  def test_nothing_is_offered_once_the_window_has_reset(self):
    start = at('00:30')
    now = start + 60
    for reset, count in ((now + 1, 1), (now, 0), (now - 20, 0)):
      pool = cloud(now, dict(weekly(0.9, now), resets_at=reset))
      self.assertEqual(len(self.due(start, now, pool)), count, reset - now)

  def test_work_that_arrives_in_between_wins(self):
    start = at('00:30')
    now = start + 60
    scheduler, pool = L.Scheduler(config(), seed=1), {1: cloud(now, weekly(0.9, now))}
    scheduler.tick(start, [idle()], {1: cloud(start, weekly(0.9, start))})
    scheduler._state(1).threshold = 1e-12
    self.assertEqual(scheduler.tick(now, [idle(idle_since=None)], pool), [])
    self.assertEqual(len(scheduler.tick(now + 60, [idle()], {1: cloud(now + 60, weekly(0.9, now))})), 1)

  def test_a_report_newer_than_the_time_being_counted_is_fine(self):
    # Reports arrive between checks, so most of the time a check counts lies before the newest one.
    start = at('00:30')
    scheduler = L.Scheduler(config(), seed=1)
    scheduler._state(1).threshold = 1e9
    scheduler.tick(start, [idle()], {1: cloud(start, weekly(0.9, start))})
    scheduler.tick(start + 60, [idle()], {1: cloud(start + 59, weekly(0.9, start))})
    self.assertGreater(scheduler._state(1).total, 0)

  def test_a_dropped_draw_frees_the_slot_for_another_agent(self):
    start = at('00:30')
    now, scheduler = start + 60, L.Scheduler(config(org_cap=1), seed=1)
    agents = [idle(1, pool_id=1), idle(2, pool_id=2)]
    scheduler.tick(start, agents, {p: cloud(start, weekly(0.9, start)) for p in (1, 2)})
    for i in (1, 2):
      scheduler._state(i).threshold = 1e-12
    pools = {1: cloud(now, dict(weekly(0.9, now), resets_at=now)), 2: cloud(now, weekly(0.9, now))}
    self.assertEqual([o.agent_id for o in scheduler.tick(now, agents, pools)], [2])


class WeekTests(unittest.TestCase):
  def test_a_busy_week_has_no_turns(self):
    for ahead in (-0.03, 0.0, 0.02):
      self.assertEqual(sum(map(len, simulate(config(cell_sec=60), 30, ahead=ahead, pools=6).values())), 0, ahead)

  def test_a_quiet_week_has_natural_scattered_turns(self):
    c = config(cell_sec=60)
    for seed in (1, 2):
      turns = simulate(c, 30, ahead=0.2, pools=6, seed=seed)
      self.assertTrue(1.0 <= sum(map(len, turns.values())) / 30 / 7 <= 2.0)
      self.assertTrue(all(turns.values()))                                            # every habit gets some
      self.assertLessEqual(most_in_5_min(turns), 4)
      for times in turns.values():
        self.assertTrue(all(b - a >= 2 * HOUR for a, b in zip(times, times[1:])))
        self.assertTrue(all(d - a >= DAY for a, d in zip(times, times[3:])))
        self.assertTrue(all(c.hours.place((t - 30 - MONDAY) % DAY) is not None for t in times))

  def test_a_six_hour_outage_does_not_release_a_burst(self):
    outage = (1 * HOUR, 7 * HOUR)
    for seed in (1, 2, 3):
      turns = simulate(config(cell_sec=60), 30, ahead=0.5, pools=6, seed=seed, outage=outage)
      self.assertLessEqual(most_in_5_min(turns), 4)
      back = [sum(1 for v in turns.values() for t in v if 0 <= t - (MONDAY + d * DAY + outage[1]) < 300) for d in range(7)]
      self.assertLessEqual(max(back), 3)


class OwnerViewTests(unittest.TestCase):
  def text(self, agent, metric, clock='01:00'):
    now = at(clock)
    return L.Scheduler(config()).describe(agent, cloud(now, metric(now)), now)

  def test_the_line_matches_the_pace_mark(self):
    view = self.text(idle(), lambda now: weekly(0.64, now, to_run=0.4))
    self.assertEqual(view['quota'], '64% left, 40% of time left: 24 points ahead')
    self.assertEqual((view['left_pct'], view['line_pct'], view['reason']), (64.0, 40.0, None))
    self.assertRegex(view['text'], r'^\d+% chance of an idle turn in the next hour$')
    self.assertTrue(0.02 < view['chance_next_hour'] < 0.5)
    behind = self.text(idle(), lambda now: weekly(0.39, now, to_run=0.4))
    self.assertEqual((behind['quota'], behind['text']), ('39% left, 40% of time left: 1 point behind', 'No idle turns: quota is not ahead of the pace'))

  def test_a_pause_says_why(self):
    healthy = lambda now: weekly(0.9, now)
    self.assertEqual(self.text(idle(), healthy, '14:00')['text'], 'Idle hours start at 17:30')
    self.assertEqual(self.text(idle(), healthy, '20:00')['text'], 'Idle hours start at 23:00')
    self.assertEqual(self.text(idle(), healthy, '09:00')['text'], 'Idle hours start at 11:30')
    self.assertEqual(self.text(idle(idle_since=None), healthy)['text'], 'No idle turns: working')
    now = at('01:00')
    capped = idle(turns=(now - 5 * HOUR, now - 9 * HOUR, now - 12 * HOUR))
    self.assertEqual(self.text(capped, healthy)['text'], 'No idle turns: already had 3 idle turns in 24 hours')
    self.assertEqual(self.text(idle(), lambda n: short(1.0, n))['text'], 'No idle turns: no weekly quota in the latest report')

  def test_every_reason_has_words(self):
    self.assertTrue(all(L.REASONS[key].strip() for key in L.REASONS))


if __name__ == '__main__':
  unittest.main()
