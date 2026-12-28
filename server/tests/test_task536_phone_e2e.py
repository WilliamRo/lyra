"""Task #536. The Owner's Columns calendar under the conditions of a real phone: a notch, a slow or missing connection, quick fingers."""

from datetime import timedelta
import os
from pathlib import Path
import sys
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_task258_e2e as t258  # noqa: E402
import test_task526_mobile_header_bar_e2e as t526  # noqa: E402
import test_task536_calendar_e2e as t536  # noqa: E402  (module import: its TestCase does not run twice)
from test_task536_navigation import native  # noqa: E402

NAME, PATH, ROOT, node = t536.NAME, t536.PATH, t536.ROOT, t536.node
LISTED = "[...document.querySelectorAll('.cal-panel .er1')].map(e => [e.nextElementSibling.querySelector('.tx').firstChild.textContent, e.getAttribute('aria-checked') === 'true'])"
TOAST = "document.querySelector('.cal-toast')?.textContent"
# Every request for the calendar waits this long before it leaves, or never arrives.
LATER = """((ms) => { const real = window.__real ||= window.fetch; window.fetch = async function (path, o) {
  if (!String(path && path.url || path).includes('/api/v1/calendar')) return real.apply(window, arguments);
  await new Promise(go => setTimeout(go, ms < 0 ? 0 : ms)); if (ms < 0) throw new TypeError('Failed to fetch');
  return real.apply(window, arguments); }; return true; })"""


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class CalendarPhoneE2E(unittest.TestCase):
  setUpClass = classmethod(t526.Task526HeaderE2E.setUpClass.__func__)
  setUp, day, board, press, type_text, seed, entry, saved = (t536.CalendarChangesE2E.__dict__[k] for k in (
    'setUp', 'day', 'board', 'press', 'type_text', 'seed', 'entry', 'saved'))
  page, loaded, _ops = (getattr(t526.Task526HeaderE2E, k) for k in ('page', 'loaded', '_ops'))

  def errand(self, title, offset=0):
    return self.home.owner.call('POST', PATH, dict(kind='errand', title=title, timezone=self.zone,
                                                   day_date=(self.today + timedelta(days=offset)).isoformat()))['entry']['id']

  def test_nothing_lies_under_the_notch_or_the_home_bar(self):
    c = self.page('phone')
    c.send('Emulation.setSafeAreaInsetsOverride', {'insets': {'top': 59, 'bottom': 34}})
    c.eval('openCalendar(); true')
    c.wait_dialog_ready('dialog.calendar', '.cal-day.is-today .cal-head')
    top, foot, high = c.eval(f"""(() => {{ const seen = [...document.querySelectorAll({ROOT!r} + ' .cal-bar button')].filter(b => b.getClientRects().length);
      return [Math.min(...seen.map(b => b.getBoundingClientRect().top)), {node('.cal-day.is-today .cal-lane')}.getBoundingClientRect().bottom, innerHeight]; }})()""")
    self.assertGreaterEqual(top, 59)
    self.assertLessEqual(foot, high - 34)

  def test_nothing_looks_free_before_the_entries_are_here(self):
    c = self.page('phone')
    c.eval(f'{LATER}(-1)')
    c.eval('openCalendar(); true')
    c.wait_for(f'({TOAST} || "").includes("Retry")', timeout=8)
    lane = f"getComputedStyle({node(self.day(1) + ' .cal-lane')})"
    clear = 'rgba(0, 0, 0, 0)'
    self.assertEqual(c.eval(f'[{lane}.backgroundColor, {lane}.backgroundImage]'), [clear, 'none'])
    time.sleep(7.5)                                                            # longer than other messages stay
    self.assertIn('Retry', c.eval(TOAST) or '')
    c.eval(f'{LATER}(0)')
    c.eval("document.querySelector('.cal-toast button').click(); true")
    c.wait_for(f"!document.querySelector('.cal-toast') && {lane}.backgroundColor !== {clear!r}", timeout=8)

  def test_quick_ticks_on_a_slow_connection_all_arrive(self):
    names = ['Bring prints', 'Buy stamps', 'Call the bank', 'Pay the bill']
    ids = [self.errand(names[0], -9)] + [self.errand(n) for n in names[1:]]
    c = self.board(phone=True)
    self.press(c, '.cal-day.is-today .cal-head')
    c.wait_for(f'{LISTED}.length === 4', timeout=6)
    old = self.today - timedelta(days=9)
    self.assertEqual(c.eval(f"{node('.cal-panel .er-open small')}.textContent"), f'since {old.day} {old:%b}')
    points = c.eval("[...document.querySelectorAll('.cal-panel .er1')].map(e => { const r = e.getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; })")
    c.eval(f'{LATER}(300)')
    for n in (0, 1, 3):
      c.tap(*points[n])
      time.sleep(.18)
    want = [[names[0], True], [names[1], True], [names[2], False], [names[3], True]]
    self.assertEqual(c.eval(LISTED), want)                                     # at once, and no row has moved
    c.wait_for("!document.querySelector('dialog.calendar').hasAttribute('aria-busy') && __net.filter(([n]) => n.startsWith('PATCH')).length === 3", timeout=8)
    time.sleep(.9)
    self.assertEqual(c.eval(LISTED), want)                                     # also as the server tells it
    self.assertEqual([self.entry(i)['status'] for i in ids], ['done', 'done', 'open', 'done'])
    c.tap(*points[0])                                                          # an old errand can be taken back
    c.wait_for(f'{LISTED}[0][1] === false', timeout=6)
    c.wait_for("__net.filter(([n]) => n.startsWith('PATCH')).length === 4 && !document.querySelector('dialog.calendar').hasAttribute('aria-busy')", timeout=8)
    self.assertEqual(self.entry(ids[0])['status'], 'open')
    c.tap(*points[2]), c.tap(*points[0])                                       # two more, and the calendar is closed at once
    c.eval("document.querySelector('.cal-panel .x').click(), document.querySelector('[data-cal=close]').click(); true")
    c.wait_for("!document.querySelector('dialog.calendar')", timeout=5)
    end = time.time() + 6
    while time.time() < end and [self.entry(i)['status'] for i in ids] != ['done'] * 4:
      time.sleep(.1)
    self.assertEqual([self.entry(i)['status'] for i in ids], ['done'] * 4)
    self.assertEqual(c.eval('__errs'), [])

  def test_a_failed_save_says_so_and_keeps_the_text(self):
    c = self.board(phone=True)
    self.press(c, self.day(1) + ' .cal-gap')
    self.type_text(c, NAME, 'Dinner')
    c.eval(f'{LATER}(-1)')
    self.press(c, '.cal-save')
    c.wait_for(f'({TOAST} || "").startsWith("Not saved")', timeout=6)
    time.sleep(.5)
    self.assertTrue(c.eval(TOAST).startswith('Not saved'))
    self.assertEqual(c.eval(f'{node(NAME)}.value'), 'Dinner')
    c.eval(f'{LATER}(0)')
    self.press(c, '.cal-save')
    self.saved(c, 'Dinner')

  def test_a_far_day_is_kept_and_one_out_of_reach_is_said(self):
    c = self.board(phone=True)
    self.press(c, self.day(1) + ' .cal-gap')
    self.type_text(c, NAME, 'Conference')
    self.press(c, '.cal-write .cal-when')
    field = node('.cal-exact input[aria-label="Day"]')

    def choose(offset):
      c.eval(f"{field}.value = '{(self.today + timedelta(days=offset)).isoformat()}'; {field}.dispatchEvent(new Event('change', {{ bubbles: true }})); true")
      return c.eval(f"[{field}.value, {TOAST} || '']")

    last = (self.today + timedelta(days=330)).isoformat()
    self.assertEqual(choose(400)[0], last)
    self.assertIn('last day', c.eval(TOAST))
    self.assertEqual(choose(-3)[0], self.today.isoformat())
    self.assertIn('first day', c.eval(TOAST))
    self.assertEqual(choose(150)[0], (self.today + timedelta(days=150)).isoformat())
    self.press(c, '.cal-save')
    eid = self.saved(c, 'Conference')
    self.assertEqual(self.entry(eid)['day_date'], (self.today + timedelta(days=150)).isoformat())

  def test_the_phone_header_names_the_day(self):
    self._ops([native(header=True, mobile=True)])
    self.seed(title='Workshop', day_date=(self.today + timedelta(days=3)).isoformat(), start_minute=540, end_minute=600)
    c = self.page('phone')
    c.send('Emulation.setTimezoneOverride', {'timezoneId': self.zone})
    c.navigate(self.home.base + '/')
    self.loaded(c)
    c.wait_for("document.querySelector('[data-at-line=calendar]')?.textContent.trim()", timeout=8)
    day = (self.today + timedelta(days=3)).strftime('%a')
    self.assertEqual(c.eval("document.querySelector('[data-at-line=calendar]').textContent.trim()"), f'{day} 09:00')

  def test_arrows_lead_into_the_days_right_after_opening(self):
    c = self.board()
    self.assertTrue(c.eval("document.activeElement.matches('dialog.calendar, body')"))
    t258._key(c, 'ArrowDown', 'ArrowDown', 40)
    c.wait_for(f"!!document.activeElement.closest({(ROOT + ' .cal-day.is-today')!r})", timeout=5)
    t258._key(c, 'Escape', 'Escape', 27)
    c.wait_for("!document.querySelector('dialog.calendar')", timeout=5)


if __name__ == '__main__':
  unittest.main()
