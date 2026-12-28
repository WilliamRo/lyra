"""Task #536. The Owner's Columns calendar in desktop and touch Chrome."""

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_task526_mobile_header_bar_e2e as t526  # noqa: E402
from test_task402_e2e import _dispatch_key as key  # noqa: E402


PATH = '/api/v1/calendar/entries'
GRID = "document.querySelector('dialog.calendar[open] > .cal .cal-grid')"
TOMORROW = '.cal-day.is-today + .cal-day'
GAP = TOMORROW + ' .cal-gap'
# Count fully visible days, ignoring the sticky axis and prefetched neighbours.
LAYOUT = """(() => {
  const g = %s, axis = g.querySelector('.cal-axis').getBoundingClientRect(), right = g.getBoundingClientRect().right;
  const days = [...g.querySelectorAll('.cal-day')].map(n => n.getBoundingClientRect())
    .filter(r => r.left >= axis.right - 1 && r.right <= right + 1);
  const css = getComputedStyle(g);
  return [days.length, +css.getPropertyValue('--h0'), +css.getPropertyValue('--hn'),
    g.scrollHeight - g.clientHeight, g.scrollTop];
})()""" % GRID


def box(c, selector):
  return c.eval("""(() => {
    const r = document.querySelector(%s).getBoundingClientRect();
    return [r.left + r.width / 2, r.top + r.height / 2, r.width, r.height];
  })()""" % json.dumps(selector))


def touch(c, *positions):
  """Each sample has one point per finger. Keep the pointer ids across frames."""
  for i, points in enumerate(positions):
    c.send('Input.dispatchTouchEvent', {
      'type': 'touchMove' if i else 'touchStart',
      'touchPoints': [dict(x=x, y=y, id=j + 1) for j, (x, y) in enumerate(points)],
    })
  c.send('Input.dispatchTouchEvent', {'type': 'touchEnd', 'touchPoints': []})


def drag(c, selector, dx, dy):
  x, y, _, _ = box(c, selector)
  touch(c, *[[(x + dx * t, y + dy * t)] for t in (0, .5, 1)])


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class CalendarColumnsE2E(unittest.TestCase):
  setUpClass = classmethod(t526.Task526HeaderE2E.setUpClass.__func__)
  page = t526.Task526HeaderE2E.page
  loaded = t526.Task526HeaderE2E.loaded
  resize = t526.Task526HeaderE2E.resize

  def setUp(self):
    t526.Task526HeaderE2E.setUp(self)
    # Keep both clocks well away from midnight and DST changes.
    now = datetime.now(timezone.utc)
    self.zone, shift = ('UTC', 0) if 1 <= now.hour < 23 else ('Asia/Shanghai', 8)
    self.today = (now + timedelta(hours=shift)).date()

  def event(self, offset, start, end, title, scope='personal'):
    self.home.owner.call('POST', PATH, {
      'kind': 'event', 'scope': scope, 'title': title, 'timezone': self.zone,
      'day_date': (self.today + timedelta(days=offset)).isoformat(),
      'start_minute': start, 'end_minute': end,
    })

  def single_entry(self, offset):
    day = (self.today + timedelta(days=offset)).isoformat()
    entry, = self.home.owner.call('GET', f'/api/v1/calendar?from={day}&to={day}&tz={self.zone}')['entries']
    return entry

  def board(self, phone=False, theme='light'):
    c = self.page('phone' if phone else 'desk', theme)
    if not phone:
      self.resize(c, 1440, 900, mobile=False)
    c.send('Emulation.setTimezoneOverride', {'timezoneId': self.zone})
    c.eval('openCalendar(); true')
    c.wait_dialog_ready('dialog.calendar', '.cal-day.is-today .cal-head')
    c.wait_for(f"!!{GRID} && document.fonts.status === 'loaded'", timeout=8)
    self.layout(c, 3 if phone else 7)
    self.assertEqual(c.eval('[innerWidth, innerHeight]'), [390, 844] if phone else [1440, 900])
    self.assertEqual(c.eval(f"getComputedStyle(document.querySelector('{TOMORROW} .cal-lane')).backgroundColor"),
                     'rgb(41, 43, 48)' if theme == 'dark' else 'rgb(255, 255, 255)')
    return c

  def layout(self, c, n, first=8, span=15):
    # Include the rendered scale after any transition, rather than its target.
    c.wait_for(f"JSON.stringify({LAYOUT}) === '[{n},{first},{span},0,0]'", timeout=6, diagnose=LAYOUT)

  def draft(self, c, start, end):
    labels = "[...document.querySelectorAll('.cal-draft .a, .cal-draft .e')].map(n => n.textContent).join('-')"
    c.wait_for(f"{labels} === '{start}-{end}'", timeout=5, diagnose=labels)

  def test_overlap_and_adjacent_event_in_both_themes(self):
    self.event(1, 540, 630, 'Workshop')
    self.event(1, 600, 690, 'Planning', 'lyra')
    self.event(1, 690, 780, 'Lunch')
    for phone in (False, True):
      for theme in ('light', 'dark'):
        with self.subTest(phone=phone, theme=theme):
          c = self.board(phone, theme)
          lane = TOMORROW + ' .cal-lane'
          c.wait_for(f"document.querySelectorAll('{lane} .cal-b').length === 3", timeout=6)
          blocks = c.eval("""(() => {
            const lane = document.querySelector('%s'), r = lane.getBoundingClientRect();
            return [...lane.querySelectorAll('.cal-b')].map(b => {
              const v = b.getBoundingClientRect();
              return [b.querySelector('.x').textContent, (v.left - r.left) / r.width, v.width / r.width,
                      getComputedStyle(b.querySelector('.in')).backgroundColor];
            });
          })()""" % lane)
          for (title, x, w, _), expected in zip(blocks, [('Workshop', 0, .5), ('Planning', .5, .5), ('Lunch', 0, 1)]):
            self.assertEqual(title, expected[0])
            self.assertAlmostEqual(x, expected[1], delta=.01)
            self.assertAlmostEqual(w, expected[2], delta=.01)
          self.assertNotEqual(blocks[0][3], blocks[1][3])
          self.assertEqual(blocks[0][3], blocks[2][3])
          self.assertEqual(c.eval("!!document.querySelector('.cal-rail .cal-mm')"), not phone)
          self.assertEqual(c.eval('__errs'), [])
          if os.environ.get('TASK536_SHOT_DIR'):
            c.screenshot(os.path.join(os.environ['TASK536_SHOT_DIR'], f'columns-{390 if phone else 1440}-{theme}.png'))
          c.close()

  def test_phone_switch_pinch_and_swipe(self):
    self.event(4, 390, 480, 'Early flight')
    self.event(4, 1380, 1440, 'Late arrival')
    c = self.board(phone=True, theme='dark')
    for n, first, hours in ((7, 6, 18), (3, 8, 15)):
      c.tap(*box(c, f'.cal-seg [data-n="{n}"]')[:2])
      self.layout(c, n, first, hours)
      self.assertEqual(c.eval("document.querySelector('.cal-seg [aria-checked=true]').dataset.n"), str(n))
    # Pinching together shows more days. Separating the fingers zooms back in.
    narrow, wide = [(175, 350), (245, 350)], [(100, 350), (320, 350)]
    touch(c, wide, narrow)
    self.layout(c, 7, 6, 18)
    touch(c, narrow, wide)
    self.layout(c, 3)
    # A swipe must pan the schedule, never start a draft.
    x = c.eval(f"{GRID}.scrollLeft")
    touch(c, *[[(xx, 420)] for xx in (328, 280, 230, 180, 130, 80)])
    c.wait_for(f"{GRID}.scrollLeft > {x + 65}", timeout=6)
    self.assertFalse(c.eval("!!document.querySelector('.cal-write')"))
    self.assertEqual(c.eval('__errs'), [])

  def test_phone_tap_drag_resize_and_save_across_keyboard_resize(self):
    c = self.board(phone=True)
    x, mid, _, h = box(c, GAP)
    hour = h / 15
    day_width = box(c, TOMORROW)[2]
    c.tap(x, mid - 3.25 * hour)
    self.draft(c, '12:00', '13:00')
    self.assertTrue(c.eval("document.activeElement.matches('.cal-write .name')"))
    c.send('Input.insertText', {'text': 'Lunch break'})
    # Emulate the space taken by a soft keyboard. The writing line covers
    # only the header, and the same pixel still means the same time.
    self.resize(c, 390, 560)
    c.wait_for(f"innerHeight === 560 && {GRID}.clientHeight < 560", timeout=5)
    c.wait_scroll_settled('.cal-grid')
    self.assertEqual(box(c, GAP)[1::2], [mid, h])
    _, cy, _, height = box(c, '.cal-write')
    _, center, _, page_height = box(c, 'dialog.calendar > .cal')
    self.assertAlmostEqual(cy - height / 2, center - page_height / 2, delta=1)
    self.assertLessEqual(cy + height / 2, mid - h / 2 + 1)
    drag(c, '.cal-draft', day_width, hour)
    self.draft(c, '13:00', '14:00')
    drag(c, '.cal-draft .up', 0, -.5 * hour)
    self.draft(c, '12:30', '14:00')
    drag(c, '.cal-draft .dn', 0, .75 * hour)
    self.draft(c, '12:30', '14:45')
    self.assertTrue(c.eval("document.activeElement.matches('.cal-write .name')"))
    self.resize(c, 390, 844)
    key(c, 'Enter', vk=13, text='\r')
    c.wait_for(f"!!document.querySelector('{TOMORROW} + .cal-day .cal-b') && !document.querySelector('.cal-write')", timeout=6)
    entry = self.single_entry(2)
    self.assertEqual((entry['title'], entry['start_minute'], entry['end_minute'], entry['locked']),
                     ('Lunch break', 750, 885, 1))
    self.assertEqual(c.eval('__errs'), [])

  def test_month_and_errands_in_the_rail_and_the_phone_panel(self):
    for phone in (True, False):
      with self.subTest(phone=phone):
        c = self.board(phone)
        pane = '.cal-panel' if phone else '.cal-rail'
        press = (lambda sel: c.tap(*box(c, sel)[:2])) if phone else c.click_in_place
        if phone:
          press('.cal-month')
        month = f"document.querySelector('{pane} .cal-mm')"
        c.wait_for(f"!!{month}?.querySelector('.td')", timeout=6)
        press(pane + ' [aria-label="Later month"]')
        c.wait_for(f"!{month}.querySelector('.td')", timeout=6)
        press(pane + ' [aria-label="Earlier month"]')
        c.wait_for(f"!!{month}.querySelector('.td')", timeout=6)
        if phone:
          press(pane + ' .cal-mm .td')
          c.wait_for("!document.querySelector('.cal-panel')", timeout=5)
        # Use different days so the first completed item cannot mask the second.
        target = TOMORROW if phone else TOMORROW + ' + .cal-day'
        press(target + ' .cal-head')
        c.wait_for(f"!!document.querySelector('{pane} .cal-list') && !document.querySelector('{pane} .er1')", timeout=5)
        press(pane + ' .add input')
        c.wait_for("document.activeElement.matches('.add input')", timeout=5)
        c.send('Input.insertText', {'text': 'Pick up parcel'})
        key(c, 'Enter', vk=13, text='\r')
        item = f"document.querySelector('{pane} .er1')"
        c.wait_for(f"{item}?.nextElementSibling.textContent.includes('Pick up parcel')", timeout=6)
        press(pane + ' .er1')
        c.wait_for(f"{item}?.getAttribute('aria-checked') === 'true'", timeout=6)
        if phone:
          key(c, 'Escape', vk=27)
          c.wait_for(f"!!{GRID} && !document.querySelector('.cal-panel')", timeout=5)
        entry = self.single_entry(1 if phone else 2)
        self.assertEqual((entry['title'], entry['kind'], entry['status'], entry['locked']),
                         ('Pick up parcel', 'errand', 'done', 1))
        self.assertEqual(c.eval('__errs'), [])
        c.close()

  def test_arrows_enter_and_escape(self):
    c = self.board(theme='dark')
    c.eval("document.querySelector('.cal-new').focus(); true")
    key(c, 'ArrowDown', vk=40)
    self.assertTrue(c.eval("!!document.activeElement.closest('.cal-day.is-today')"))
    key(c, 'ArrowRight', vk=39)
    if c.eval("document.activeElement.matches('.cal-head')"):
      key(c, 'ArrowDown', vk=40)
    self.assertTrue(c.eval(f"document.activeElement.matches('{GAP}')"))
    for modifiers in (0, 8):
      key(c, 'Tab', vk=9, modifiers=modifiers)
      self.assertTrue(c.eval(f"document.activeElement.matches('{GAP}')"))
    key(c, 'Enter', vk=13, text='\r')
    self.draft(c, '08:00', '09:00')
    x, _, width, _ = box(c, '.cal-draft')
    cx, _, card_width, _ = box(c, '.cal-write')
    self.assertGreater(abs(x - cx), (width + card_width) / 2, 'Desktop editor must sit beside the draft.')
    key(c, 'ArrowDown', vk=40)
    self.draft(c, '08:30', '09:30')
    key(c, 'ArrowDown', vk=40, modifiers=8)
    self.draft(c, '08:30', '10:00')
    key(c, 'Escape', vk=27)
    c.wait_for(f"!!{GRID} && !document.querySelector('.cal-draft, .cal-write')", timeout=5)
    self.assertEqual(c.eval('__errs'), [])
